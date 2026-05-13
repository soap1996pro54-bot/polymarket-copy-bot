"""Tests for sizing helpers — pure functions, no fixtures needed."""

import pytest

from copybot.config import SizingConfig
from copybot.sizing import compute_copy_size_usdc, shares_for_budget


def test_match_returns_source_size(trade_factory):
    cfg = SizingConfig(mode="match")
    t = trade_factory(usdc_size=12.5)
    assert compute_copy_size_usdc(t, cfg) == pytest.approx(12.5)


def test_scale_multiplies(trade_factory):
    cfg = SizingConfig(mode="scale", scale_factor=0.25)
    t = trade_factory(usdc_size=10.0)
    assert compute_copy_size_usdc(t, cfg) == pytest.approx(2.5)


def test_fixed_returns_constant(trade_factory):
    cfg = SizingConfig(mode="fixed", fixed_usdc=7.0)
    t = trade_factory(usdc_size=100.0)
    assert compute_copy_size_usdc(t, cfg) == pytest.approx(7.0)


def test_unknown_mode_raises(trade_factory):
    cfg = SizingConfig.model_construct(mode="bogus", scale_factor=1.0, fixed_usdc=1.0)
    with pytest.raises(ValueError, match="unknown sizing mode"):
        compute_copy_size_usdc(trade_factory(), cfg)


def test_shares_for_budget_basic():
    assert shares_for_budget(10.0, 0.50) == pytest.approx(20.0)
    assert shares_for_budget(1.0, 0.05) == pytest.approx(20.0)


def test_shares_for_budget_invalid_price():
    with pytest.raises(ValueError):
        shares_for_budget(10.0, 0.0)
    with pytest.raises(ValueError):
        shares_for_budget(10.0, -0.1)
