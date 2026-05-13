"""Main polling loop.

Responsibilities:

1. Periodically fetch the target trader's activity.
2. Diff against the SQLite ``source_trades`` table to identify new
   trades.
3. For each new trade, build a :class:`RiskSnapshot`, run the filter
   pipeline, and dispatch to the executor.
4. Handle REDEEM events: when the target redeems a market, redeem our
   own shares (or just record it in dry-run).
5. Send Telegram updates and emit a daily summary at UTC midnight.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from .config import BotConfig, Secrets
from .data_api import PolymarketDataAPI
from .db import DB, utc_start_of_day
from .executor import Executor
from .filters import RiskSnapshot, evaluate_trade
from .models import CopyResult, RedeemEvent, SourceTrade
from .notify import Notifier

log = logging.getLogger(__name__)


class Poller:
    """Glue object owning the bot's runtime state."""

    def __init__(
        self,
        *,
        cfg: BotConfig,
        secrets: Secrets,
        db: DB,
        data_api: PolymarketDataAPI,
        executor: Executor,
        notifier: Notifier,
    ):
        self.cfg = cfg
        self.secrets = secrets
        self.db = db
        self.data_api = data_api
        self.executor = executor
        self.notifier = notifier
        self._stop = asyncio.Event()
        self._last_daily_summary_day: int | None = None

    # ------------------------------------------------------------ run
    async def run(self) -> None:
        await self.notifier.startup(
            target_username=self.cfg.target.username, dry_run=self.executor.dry_run
        )

        log.info(
            "starting poller: target=%s wallet=%s interval=%.1fs dry_run=%s",
            self.cfg.target.username,
            self.cfg.target.wallet,
            self.cfg.polling.interval_seconds,
            self.executor.dry_run,
        )

        # Seed: mark every activity we can currently see as "already
        # observed" so we don't replay history on first start. We DO
        # record them, just without acting.
        try:
            await self._seed_initial_state()
        except Exception as e:
            log.exception("initial seed failed: %s", e)
            await self.notifier.error(f"initial seed failed: {e}")

        while not self._stop.is_set():
            iteration_started = time.monotonic()
            try:
                await self._tick()
                await self._maybe_emit_daily_summary()
            except Exception as e:
                log.exception("poller tick failed: %s", e)
                await self.notifier.error(f"poller tick failed: {e}")

            elapsed = time.monotonic() - iteration_started
            sleep_for = max(0.0, self.cfg.polling.interval_seconds - elapsed)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=sleep_for)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------- seeding
    async def _seed_initial_state(self) -> None:
        """Mark all currently-visible activity as already-observed.

        Without this, on first launch the bot would attempt to copy a
        backlog of stale trades up to 5 minutes old (or whatever
        ``max_age_seconds`` is set to).
        """
        trades, redeems = await self.data_api.get_activity(
            self.cfg.target.wallet,
            limit=self.cfg.polling.batch_size,
            types=self.cfg.polling.activity_types,
        )
        seeded = 0
        for t in trades:
            if self.db.upsert_source_trade(t):
                seeded += 1
        for r in redeems:
            self.db.record_redeem(r, "seed")
        log.info("seeded %d source trades + %d redeems", seeded, len(redeems))

    # ---------------------------------------------------------- tick
    async def _tick(self) -> None:
        trades, redeems = await self.data_api.get_activity(
            self.cfg.target.wallet,
            limit=self.cfg.polling.batch_size,
            types=self.cfg.polling.activity_types,
        )

        new_trades = [t for t in trades if self.db.upsert_source_trade(t)]
        # db.record_redeem internally dedupes by transaction_hash and
        # returns False for ones we've already seen, so we can hand it
        # the full list and let it filter.

        if not new_trades and not redeems:
            return

        if new_trades:
            log.info("found %d new trade(s)", len(new_trades))

        # Build the risk snapshot ONCE per tick. All decisions in this
        # tick share the same view of state — this keeps caps honest
        # even with many simultaneous events.
        snapshot = await self._build_snapshot()

        for trade in sorted(new_trades, key=lambda t: t.timestamp):
            await self._handle_source_trade(trade, snapshot)

        for redeem in redeems:
            await self._handle_redeem(redeem)

    # ---------------------------------------------------- handle TRADE
    async def _handle_source_trade(
        self, trade: SourceTrade, snapshot: RiskSnapshot
    ) -> None:
        # Fetch current best ask for slippage check (BUY-only path).
        current_ask: float | None = None
        try:
            current_ask = await self.data_api.get_midpoint(trade.asset_token_id)
        except Exception as e:
            log.debug("midpoint fetch failed for %s: %s", trade.asset_token_id[:12], e)

        decision = evaluate_trade(
            trade,
            filters=self.cfg.filters,
            sizing=self.cfg.sizing,
            risk=self.cfg.risk,
            snapshot=snapshot,
            current_best_ask=current_ask,
        )

        await self.notifier.trade_seen(trade)

        if decision.skipped:
            result = CopyResult(
                decision=decision, success=False, dry_run=self.executor.dry_run
            )
            self.db.record_copy_result(result)
            log.info("SKIP %s — %s", trade.title[:60], decision.reason)
            await self.notifier.copy_skipped(result)
            return

        result = await self.executor.execute(decision)
        self.db.record_copy_result(result)

        if result.success:
            self.db.record_open_position(
                asset_token_id=trade.asset_token_id,
                condition_id=trade.condition_id,
                title=trade.title,
                outcome=trade.outcome,
                shares=result.fill_size or decision.our_size_shares,
                usdc=decision.our_size_usdc,
                price=result.fill_price or decision.our_target_price,
                dry_run=result.dry_run,
            )
            # Update snapshot for subsequent trades in this same tick.
            snapshot.open_positions += 1
            snapshot.total_exposure_usdc += decision.our_size_usdc
            snapshot.spent_today_usdc += decision.our_size_usdc

        await self.notifier.copy_executed(result)

    # -------------------------------------------------- handle REDEEM
    async def _handle_redeem(self, redeem: RedeemEvent) -> None:
        # The bot mirrors the target's redemptions for outcomes we still
        # hold. In dry-run we simply mark the position closed.
        held = [
            p for p in self.db.open_positions()
            if p["condition_id"] == redeem.condition_id
        ]
        if not held:
            recorded = self.db.record_redeem(redeem, "no-position")
            if recorded:
                log.debug(
                    "redeem on %s — no position held",
                    redeem.condition_id[:12],
                )
            return

        if not self.cfg.redeem.enabled:
            self.db.record_redeem(redeem, "disabled")
            return

        await asyncio.sleep(self.cfg.redeem.delay_seconds)

        # Dry-run: just close in DB.
        if self.executor.dry_run:
            for p in held:
                self.db.close_position(p["asset_token_id"])
            self.db.record_redeem(redeem, f"dry-closed {len(held)}")
            await self.notifier.redeem_seen(
                condition_id=redeem.condition_id,
                our_action=f"dry-closed {len(held)} position(s)",
            )
            return

        # Live: SDK currently lacks a high-level redeem helper. We close
        # locally so accounting stays in sync, and surface a notification
        # so the operator can redeem on-chain via the UI. A future PR
        # can wire this to the gnosis-safe execTransaction directly.
        for p in held:
            self.db.close_position(p["asset_token_id"])
        self.db.record_redeem(redeem, f"closed-locally {len(held)}")
        await self.notifier.redeem_seen(
            condition_id=redeem.condition_id,
            our_action=(
                f"closed {len(held)} position(s) in DB — "
                "redeem on-chain via polymarket.com if not auto-redeemed"
            ),
        )

    # ------------------------------------------------- risk snapshot
    async def _build_snapshot(self) -> RiskSnapshot:
        # In live mode this hits the CLOB; in dry-run it returns None
        # (filters then skip the balance check).
        try:
            free_balance = await self.executor.get_free_balance_usdc()
        except Exception as e:
            log.warning("balance lookup failed: %s", e)
            free_balance = None

        return RiskSnapshot(
            open_positions=self.db.count_open_positions(),
            total_exposure_usdc=self.db.total_exposure_usdc(),
            spent_today_usdc=self.db.spent_usdc_since(utc_start_of_day()),
            free_balance_usdc=free_balance,
        )

    # ------------------------------------------------- daily summary
    async def _maybe_emit_daily_summary(self) -> None:
        now = datetime.now(tz=timezone.utc)
        today = now.toordinal()
        if self._last_daily_summary_day is None:
            self._last_daily_summary_day = today
            return
        if today == self._last_daily_summary_day:
            return
        # We crossed UTC midnight — emit summary for the *previous* day.
        yesterday_start = utc_start_of_day(int(now.timestamp()) - 86400)
        stats: dict[str, Any] = self.db.daily_stats(yesterday_start)
        log.info("daily summary: %s", stats)
        await self.notifier.daily_summary(stats)
        self._last_daily_summary_day = today
