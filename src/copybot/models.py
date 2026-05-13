"""Core domain types for the copy bot.

Kept as plain dataclasses (no pydantic) so they are cheap to construct
from raw API responses inside the hot polling loop. The pydantic schemas
live in :mod:`copybot.config` for user-facing configuration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


class Side(str, Enum):
    """Trade side — BUY = entering the position, SELL = exiting it."""

    BUY = "BUY"
    SELL = "SELL"


class ActivityType(str, Enum):
    """Subset of Polymarket Data-API activity types we care about."""

    TRADE = "TRADE"
    REDEEM = "REDEEM"
    SPLIT = "SPLIT"
    MERGE = "MERGE"
    REWARD = "REWARD"
    MAKER_REBATE = "MAKER_REBATE"
    CONVERSION = "CONVERSION"
    REFERRAL_REWARD = "REFERRAL_REWARD"


@dataclass(frozen=True)
class SourceTrade:
    """A single trade observed on the target trader's wallet.

    All numeric fields are in their natural units:
      * ``size``      — number of outcome shares (1 share pays $1 on win).
      * ``usdc_size`` — USDC notional (price × size, rounded by Polymarket).
      * ``price``     — fill price as a fraction of $1 (i.e. 0.05 == 5¢).
    """

    transaction_hash: str
    timestamp: int  # unix seconds
    proxy_wallet: str
    condition_id: str
    asset_token_id: str  # the ERC-1155 token id of the outcome bought
    title: str
    slug: str
    event_slug: str
    outcome: str
    outcome_index: int
    side: Side
    price: float
    size: float
    usdc_size: float

    @property
    def datetime_utc(self) -> datetime:
        return datetime.fromtimestamp(self.timestamp, tz=timezone.utc)

    @property
    def age_seconds(self) -> float:
        return (datetime.now(tz=timezone.utc) - self.datetime_utc).total_seconds()


@dataclass(frozen=True)
class RedeemEvent:
    """A REDEEM event — the target collected payout for a resolved market.

    When we see one of these, we should check whether *we* still hold any
    shares of the corresponding outcome and, if so, redeem them too.
    """

    transaction_hash: str
    timestamp: int
    condition_id: str


@dataclass
class CopyDecision:
    """The bot's decision about a single source trade.

    Created by the filter / sizing pipeline, then either executed by the
    live executor or recorded by the dry-run simulator.
    """

    source: SourceTrade
    will_copy: bool
    reason: str = ""
    our_size_shares: float = 0.0
    our_size_usdc: float = 0.0
    our_target_price: float = 0.0

    @property
    def skipped(self) -> bool:
        return not self.will_copy


@dataclass
class CopyResult:
    """Outcome of attempting to execute a CopyDecision."""

    decision: CopyDecision
    success: bool
    order_id: str | None = None
    fill_price: float | None = None
    fill_size: float | None = None
    error: str | None = None
    dry_run: bool = False
    timestamp: int = field(default_factory=lambda: int(datetime.now(tz=timezone.utc).timestamp()))
