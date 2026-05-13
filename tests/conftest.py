"""Shared fixtures.

Tests run entirely offline — no Polymarket / Telegram traffic.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from copybot.config import (
    BotConfig,
    DatabaseConfig,
    FiltersConfig,
    HostsConfig,
    PollingConfig,
    RedeemConfig,
    RiskConfig,
    SizingConfig,
    TargetConfig,
)
from copybot.db import DB
from copybot.models import Side, SourceTrade


@pytest.fixture
def cfg(tmp_path: Path) -> BotConfig:
    return BotConfig(
        target=TargetConfig(
            username="climatologist",
            wallet="0xd06f9b9147113082f59289e8c0354a08fa306719",
        ),
        polling=PollingConfig(interval_seconds=1.0, batch_size=10),
        filters=FiltersConfig(
            min_trade_usdc=1.0,
            max_trade_usdc=50.0,
            sides=["BUY"],
            max_slippage=0.05,
            max_age_seconds=300.0,
        ),
        sizing=SizingConfig(mode="match", scale_factor=1.0, fixed_usdc=2.0),
        risk=RiskConfig(
            max_open_positions=50,
            max_daily_spend_usdc=200.0,
            max_total_exposure_usdc=1500.0,
            min_balance_buffer_usdc=50.0,
        ),
        redeem=RedeemConfig(enabled=True, delay_seconds=0.0),
        hosts=HostsConfig(),
        database=DatabaseConfig(path=str(tmp_path / "test.sqlite")),
    )


@pytest.fixture
def db(cfg: BotConfig) -> DB:
    db = DB(cfg.database.path)
    yield db
    db.close()


@pytest.fixture
def trade_factory():
    """Build a fresh SourceTrade with overridable fields.

    Default trade is BUY 5 shares @ $0.40 (= $2.00 notional), 10s old.
    """

    def _make(**overrides) -> SourceTrade:
        defaults = dict(
            transaction_hash="0x" + "ab" * 32,
            timestamp=int(time.time()) - 10,
            proxy_wallet="0xd06f9b9147113082f59289e8c0354a08fa306719",
            condition_id="0x" + "11" * 32,
            asset_token_id="123456789",
            title="Will the highest temperature in London be 14°C on May 14?",
            slug="lon-14c-may-14",
            event_slug="london-may-14-2026",
            outcome="Yes",
            outcome_index=0,
            side=Side.BUY,
            price=0.40,
            size=5.0,
            usdc_size=2.00,
        )
        defaults.update(overrides)
        # Allow `side="BUY"` shorthand
        if isinstance(defaults["side"], str):
            defaults["side"] = Side(defaults["side"])
        return SourceTrade(**defaults)

    return _make
