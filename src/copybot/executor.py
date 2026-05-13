"""Order execution.

Encapsulates the two execution modes:

* **DryRunExecutor** — records what we *would* have done. Uses the
  current best ask (when available) as a simulated fill price.
* **LiveExecutor** — wraps :class:`PolymarketCLOB` to actually place
  market orders.

Both expose the same async ``execute(decision)`` method returning a
:class:`CopyResult`. The poller doesn't need to know which one it's
talking to.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from .clob import CLOBError, PolymarketCLOB
from .data_api import PolymarketDataAPI
from .models import CopyDecision, CopyResult

log = logging.getLogger(__name__)


class Executor(Protocol):
    dry_run: bool

    async def execute(self, decision: CopyDecision) -> CopyResult: ...
    async def get_free_balance_usdc(self) -> float | None: ...
    async def aclose(self) -> None: ...


class DryRunExecutor:
    """Pretends to execute orders. Uses the live order book for a
    realistic simulated fill price.
    """

    dry_run: bool = True

    def __init__(self, data_api: PolymarketDataAPI):
        self._data_api = data_api

    async def execute(self, decision: CopyDecision) -> CopyResult:
        # Try to get a realistic fill price from the current book; fall
        # back to the target price (the cleaned, slippage-checked price
        # from the filter).
        fill_price = decision.our_target_price
        token_id = decision.source.asset_token_id
        try:
            mid = await self._data_api.get_midpoint(token_id)
            if mid is not None and mid > 0:
                # For a BUY we'd actually pay the ask; midpoint is a
                # conservative-enough approximation for a dry-run.
                fill_price = mid
        except Exception as e:
            log.debug("dry-run midpoint fetch failed: %s", e)

        # Re-derive shares at the (possibly different) simulated fill price.
        if fill_price <= 0:
            return CopyResult(
                decision=decision,
                success=False,
                error=f"non-positive simulated fill price {fill_price}",
                dry_run=True,
            )
        sim_shares = decision.our_size_usdc / fill_price
        log.info(
            "[DRY] %s BUY %.2f sh @ $%.3f (~$%.2f) — %s",
            decision.source.outcome,
            sim_shares,
            fill_price,
            decision.our_size_usdc,
            decision.source.title[:80],
        )
        return CopyResult(
            decision=decision,
            success=True,
            order_id=None,
            fill_price=fill_price,
            fill_size=sim_shares,
            dry_run=True,
        )

    async def get_free_balance_usdc(self) -> float | None:
        # No real wallet in dry-run.
        return None

    async def aclose(self) -> None:
        return None


class LiveExecutor:
    """Real CLOB execution. Each ``execute`` call places one FOK BUY."""

    dry_run: bool = False

    def __init__(self, clob: PolymarketCLOB):
        self._clob = clob
        # Serialise live order submissions across the asyncio loop to
        # avoid nonces / API-rate collisions inside the SDK.
        self._lock = asyncio.Lock()

    async def execute(self, decision: CopyDecision) -> CopyResult:
        async with self._lock:
            try:
                resp = await self._clob.place_market_buy(decision)
            except CLOBError as e:
                log.error("live execution failed: %s", e)
                return CopyResult(
                    decision=decision,
                    success=False,
                    error=str(e),
                    dry_run=False,
                )

        order_id = str(resp.get("order_id") or resp.get("orderID") or resp.get("id") or "")
        # The SDK returns the order_id; actual fill metadata may arrive
        # via a separate /trades call. For now we record the target
        # price/size as the fill, and let an out-of-band reconciler
        # update them later if desired.
        log.info(
            "[LIVE] order_id=%s %s %s sh @ ~$%.3f (~$%.2f)",
            order_id or "?",
            decision.source.outcome,
            f"{decision.our_size_shares:.2f}",
            decision.our_target_price,
            decision.our_size_usdc,
        )
        return CopyResult(
            decision=decision,
            success=True,
            order_id=order_id,
            fill_price=decision.our_target_price,
            fill_size=decision.our_size_shares,
            dry_run=False,
        )

    async def get_free_balance_usdc(self) -> float | None:
        return await self._clob.get_usdc_balance()

    async def aclose(self) -> None:
        return None
