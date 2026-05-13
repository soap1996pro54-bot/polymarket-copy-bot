"""Filter / risk-snapshot tests.

We construct a fresh trade per test and tweak only the field under
scrutiny so failures point cleanly at the cause.
"""

import time

import pytest

from copybot.filters import RiskSnapshot, evaluate_trade
from copybot.models import Side


@pytest.fixture
def snap_empty() -> RiskSnapshot:
    return RiskSnapshot(
        open_positions=0,
        total_exposure_usdc=0.0,
        spent_today_usdc=0.0,
        free_balance_usdc=None,
    )


def test_happy_path_copies(cfg, trade_factory, snap_empty):
    t = trade_factory(usdc_size=2.0, price=0.4)
    d = evaluate_trade(t, filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap_empty)
    assert d.will_copy is True
    assert d.our_size_usdc == pytest.approx(2.0)
    assert d.our_target_price == pytest.approx(0.4)
    assert d.our_size_shares == pytest.approx(5.0)


def test_skip_below_min_trade(cfg, trade_factory, snap_empty):
    t = trade_factory(usdc_size=0.5)
    d = evaluate_trade(t, filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap_empty)
    assert d.will_copy is False
    assert "< min" in d.reason


def test_skip_sell_when_only_buy(cfg, trade_factory, snap_empty):
    t = trade_factory(side="SELL")
    d = evaluate_trade(t, filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap_empty)
    assert d.will_copy is False
    assert "SELL" in d.reason


def test_skip_too_old(cfg, trade_factory, snap_empty):
    t = trade_factory(timestamp=int(time.time()) - 9999)
    d = evaluate_trade(t, filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap_empty)
    assert d.will_copy is False
    assert "too old" in d.reason


def test_slippage_skip(cfg, trade_factory, snap_empty):
    # His price 0.40, market now 0.50 → slip 0.10 > max 0.05
    t = trade_factory(price=0.40)
    d = evaluate_trade(
        t,
        filters=cfg.filters,
        sizing=cfg.sizing,
        risk=cfg.risk,
        snapshot=snap_empty,
        current_best_ask=0.50,
    )
    assert d.will_copy is False
    assert "slippage" in d.reason


def test_slippage_within_tolerance(cfg, trade_factory, snap_empty):
    # His 0.40, market 0.42 → slip 0.02 ≤ 0.05
    t = trade_factory(price=0.40, usdc_size=2.0)
    d = evaluate_trade(
        t,
        filters=cfg.filters,
        sizing=cfg.sizing,
        risk=cfg.risk,
        snapshot=snap_empty,
        current_best_ask=0.42,
    )
    assert d.will_copy is True
    assert d.our_target_price == pytest.approx(0.42)


def test_open_position_cap(cfg, trade_factory):
    snap = RiskSnapshot(
        open_positions=cfg.risk.max_open_positions,
        total_exposure_usdc=0,
        spent_today_usdc=0,
        free_balance_usdc=None,
    )
    d = evaluate_trade(trade_factory(), filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap)
    assert d.will_copy is False
    assert "open positions" in d.reason


def test_daily_spend_cap(cfg, trade_factory):
    snap = RiskSnapshot(
        open_positions=0,
        total_exposure_usdc=0,
        spent_today_usdc=cfg.risk.max_daily_spend_usdc,
        free_balance_usdc=None,
    )
    d = evaluate_trade(trade_factory(), filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap)
    assert d.will_copy is False
    assert "daily cap" in d.reason


def test_daily_spend_clamps_target(cfg, trade_factory):
    """If only $1.50 of the daily budget remains, we should clamp to $1.50."""
    snap = RiskSnapshot(
        open_positions=0,
        total_exposure_usdc=0,
        spent_today_usdc=cfg.risk.max_daily_spend_usdc - 1.50,
        free_balance_usdc=None,
    )
    t = trade_factory(usdc_size=10.0, price=0.40)
    d = evaluate_trade(t, filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap)
    assert d.will_copy is True
    assert d.our_size_usdc == pytest.approx(1.50)


def test_max_trade_clamps(cfg, trade_factory, snap_empty):
    t = trade_factory(usdc_size=200.0, price=0.40)
    d = evaluate_trade(t, filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap_empty)
    assert d.will_copy is True
    assert d.our_size_usdc <= cfg.filters.max_trade_usdc + 1e-9


def test_total_exposure_cap(cfg, trade_factory):
    snap = RiskSnapshot(
        open_positions=0,
        total_exposure_usdc=cfg.risk.max_total_exposure_usdc,
        spent_today_usdc=0,
        free_balance_usdc=None,
    )
    d = evaluate_trade(trade_factory(), filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap)
    assert d.will_copy is False
    assert "total exposure" in d.reason


def test_balance_below_buffer(cfg, trade_factory):
    snap = RiskSnapshot(
        open_positions=0,
        total_exposure_usdc=0,
        spent_today_usdc=0,
        free_balance_usdc=cfg.risk.min_balance_buffer_usdc - 1.0,
    )
    d = evaluate_trade(trade_factory(), filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap)
    assert d.will_copy is False
    assert "balance" in d.reason


def test_scale_sizing(cfg, trade_factory, snap_empty):
    cfg.sizing.mode = "scale"
    cfg.sizing.scale_factor = 0.5
    t = trade_factory(usdc_size=20.0, price=0.40)
    d = evaluate_trade(t, filters=cfg.filters, sizing=cfg.sizing, risk=cfg.risk, snapshot=snap_empty)
    assert d.will_copy is True
    assert d.our_size_usdc == pytest.approx(10.0)
    assert d.our_size_shares == pytest.approx(25.0)


def test_side_enum_or_str(trade_factory):
    """Regression: factory accepts both ``side=Side.BUY`` and ``side='SELL'``."""
    assert trade_factory(side="BUY").side == Side.BUY
    assert trade_factory(side=Side.SELL).side == Side.SELL
