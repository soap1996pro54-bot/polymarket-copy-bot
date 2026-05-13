"""Position sizing — translate a source trade into our copy size."""

from __future__ import annotations

from .config import SizingConfig
from .models import SourceTrade


def compute_copy_size_usdc(trade: SourceTrade, cfg: SizingConfig) -> float:
    """Return the USDC notional we want to spend mirroring ``trade``.

    The three modes map to the YAML config:

    * ``match`` — copy his exact USDC amount.
    * ``scale`` — multiply by ``scale_factor``.
    * ``fixed`` — always spend ``fixed_usdc`` per copied trade.
    """
    if cfg.mode == "match":
        return float(trade.usdc_size)
    if cfg.mode == "scale":
        return float(trade.usdc_size) * cfg.scale_factor
    if cfg.mode == "fixed":
        return float(cfg.fixed_usdc)
    raise ValueError(f"unknown sizing mode: {cfg.mode}")


def shares_for_budget(usdc_budget: float, price: float) -> float:
    """Return the maximum shares purchasable for ``usdc_budget`` at ``price``.

    Polymarket's order size is denominated in shares (outcome tokens),
    not USDC, so we always need this conversion when placing limit
    orders. ``price`` is in the 0-1 range.
    """
    if price <= 0:
        raise ValueError(f"price must be > 0, got {price}")
    return usdc_budget / price
