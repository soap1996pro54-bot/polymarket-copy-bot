"""Trade-filtering logic.

Given a source trade and the live state of the bot, decide whether we
should copy it (and at what size). Pure functions — no I/O — so they
are trivial to unit test.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import FiltersConfig, RiskConfig, SizingConfig
from .models import CopyDecision, Side, SourceTrade
from .sizing import compute_copy_size_usdc, shares_for_budget


@dataclass
class RiskSnapshot:
    """Read-only snapshot of risk state at decision time.

    Built once at the top of each polling iteration so all filter
    decisions in that iteration see consistent values.
    """

    open_positions: int
    total_exposure_usdc: float
    spent_today_usdc: float
    free_balance_usdc: float | None  # None if balance fetch failed / dry-run


def evaluate_trade(
    trade: SourceTrade,
    *,
    filters: FiltersConfig,
    sizing: SizingConfig,
    risk: RiskConfig,
    snapshot: RiskSnapshot,
    current_best_ask: float | None = None,
) -> CopyDecision:
    """Decide what to do with a single source trade.

    Returns a fully-populated :class:`CopyDecision`. ``will_copy=False``
    means we are skipping; ``reason`` carries the human-readable cause.

    ``current_best_ask`` is the *current* best ask on the relevant
    token (used to detect slippage). Pass ``None`` if we couldn't
    fetch the book — slippage check is then skipped (logged in caller).
    """

    # ---------- 1. side
    if trade.side.value not in filters.sides:
        return CopyDecision(source=trade, will_copy=False, reason=f"side {trade.side.value} not in {filters.sides}")

    # ---------- 2. size band
    if trade.usdc_size < filters.min_trade_usdc:
        return CopyDecision(
            source=trade,
            will_copy=False,
            reason=f"size ${trade.usdc_size:.2f} < min ${filters.min_trade_usdc:.2f}",
        )
    if trade.usdc_size > filters.max_trade_usdc:
        # Don't reject — clamp later in sizing.
        pass

    # ---------- 3. freshness
    age = trade.age_seconds
    if age > filters.max_age_seconds:
        return CopyDecision(
            source=trade,
            will_copy=False,
            reason=f"too old ({age:.0f}s > {filters.max_age_seconds:.0f}s)",
        )

    # ---------- 4. slippage
    if current_best_ask is not None and trade.side == Side.BUY:
        slip = current_best_ask - trade.price
        if slip > filters.max_slippage:
            return CopyDecision(
                source=trade,
                will_copy=False,
                reason=(
                    f"slippage {slip:.3f} > max {filters.max_slippage:.3f} "
                    f"(his {trade.price:.3f} → now {current_best_ask:.3f})"
                ),
            )
        target_price = current_best_ask
    else:
        target_price = trade.price

    # ---------- 5. position-count cap
    if snapshot.open_positions >= risk.max_open_positions:
        return CopyDecision(
            source=trade,
            will_copy=False,
            reason=f"open positions {snapshot.open_positions} >= cap {risk.max_open_positions}",
        )

    # ---------- 6. sizing
    target_usdc = compute_copy_size_usdc(trade, sizing)
    # clamp into [min, max]
    target_usdc = max(filters.min_trade_usdc, min(target_usdc, filters.max_trade_usdc))

    # ---------- 7. daily-spend cap
    remaining_daily = risk.max_daily_spend_usdc - snapshot.spent_today_usdc
    if remaining_daily <= 0:
        return CopyDecision(
            source=trade,
            will_copy=False,
            reason=f"daily cap reached (spent ${snapshot.spent_today_usdc:.2f} >= ${risk.max_daily_spend_usdc:.2f})",
        )
    target_usdc = min(target_usdc, remaining_daily)

    # ---------- 8. total-exposure cap
    remaining_exposure = risk.max_total_exposure_usdc - snapshot.total_exposure_usdc
    if remaining_exposure <= 0:
        return CopyDecision(
            source=trade,
            will_copy=False,
            reason=(
                f"total exposure ${snapshot.total_exposure_usdc:.0f} "
                f">= cap ${risk.max_total_exposure_usdc:.0f}"
            ),
        )
    target_usdc = min(target_usdc, remaining_exposure)

    # ---------- 9. balance cap (live only)
    if snapshot.free_balance_usdc is not None:
        usable = snapshot.free_balance_usdc - risk.min_balance_buffer_usdc
        if usable <= 0:
            return CopyDecision(
                source=trade,
                will_copy=False,
                reason=(
                    f"free balance ${snapshot.free_balance_usdc:.2f} below "
                    f"buffer ${risk.min_balance_buffer_usdc:.2f}"
                ),
            )
        target_usdc = min(target_usdc, usable)

    # ---------- 10. final sanity check
    if target_usdc < filters.min_trade_usdc:
        return CopyDecision(
            source=trade,
            will_copy=False,
            reason=f"after caps, target ${target_usdc:.2f} < min ${filters.min_trade_usdc:.2f}",
        )

    shares = shares_for_budget(target_usdc, target_price)
    return CopyDecision(
        source=trade,
        will_copy=True,
        our_size_usdc=target_usdc,
        our_size_shares=shares,
        our_target_price=target_price,
    )
