"""Configuration loading.

The strategy / risk parameters live in ``config.yaml`` (versioned, safe
to commit). Secrets (private key, Telegram token) live in ``.env`` and
are loaded via ``pydantic-settings``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# ----------------------------------------------------------------- config.yaml
class TargetConfig(BaseModel):
    username: str
    wallet: str = Field(..., pattern=r"^0x[a-fA-F0-9]{40}$")


class PollingConfig(BaseModel):
    interval_seconds: float = Field(8.0, gt=0)
    batch_size: int = Field(100, ge=1, le=500)
    activity_types: list[str] = Field(default_factory=lambda: ["TRADE", "REDEEM"])


class FiltersConfig(BaseModel):
    min_trade_usdc: float = Field(1.0, ge=0)
    max_trade_usdc: float = Field(50.0, gt=0)
    sides: list[Literal["BUY", "SELL"]] = Field(default_factory=lambda: ["BUY"])
    max_slippage: float = Field(0.05, ge=0, le=1)
    max_age_seconds: float = Field(300.0, gt=0)

    @model_validator(mode="after")
    def _check_min_max(self) -> FiltersConfig:
        if self.min_trade_usdc > self.max_trade_usdc:
            raise ValueError(
                f"filters.min_trade_usdc ({self.min_trade_usdc}) > "
                f"filters.max_trade_usdc ({self.max_trade_usdc})"
            )
        return self


class SizingConfig(BaseModel):
    mode: Literal["match", "scale", "fixed"] = "match"
    scale_factor: float = Field(1.0, gt=0)
    fixed_usdc: float = Field(2.0, gt=0)


class RiskConfig(BaseModel):
    max_open_positions: int = Field(50, ge=1)
    max_daily_spend_usdc: float = Field(200.0, gt=0)
    max_total_exposure_usdc: float = Field(1500.0, gt=0)
    min_balance_buffer_usdc: float = Field(50.0, ge=0)


class RedeemConfig(BaseModel):
    enabled: bool = True
    delay_seconds: float = Field(60.0, ge=0)


class HostsConfig(BaseModel):
    data_api: str = "https://data-api.polymarket.com"
    clob_api: str = "https://clob.polymarket.com"
    gamma_api: str = "https://gamma-api.polymarket.com"


class DatabaseConfig(BaseModel):
    path: str = "data/copybot.sqlite"


class BotConfig(BaseModel):
    """Top-level structure of ``config.yaml``."""

    target: TargetConfig
    polling: PollingConfig = Field(default_factory=PollingConfig)
    filters: FiltersConfig = Field(default_factory=FiltersConfig)
    sizing: SizingConfig = Field(default_factory=SizingConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    redeem: RedeemConfig = Field(default_factory=RedeemConfig)
    hosts: HostsConfig = Field(default_factory=HostsConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)

    @classmethod
    def from_yaml(cls, path: str | Path) -> BotConfig:
        text = Path(path).read_text(encoding="utf-8")
        data = yaml.safe_load(text) or {}
        return cls.model_validate(data)


# --------------------------------------------------------------------- .env
class Secrets(BaseSettings):
    """Sensitive runtime parameters loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    private_key: str = ""
    funder_address: str = ""
    signature_type: int = 1
    chain_id: int = 137

    live_trading: bool = False

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    log_level: str = "INFO"

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    def require_live_creds(self) -> None:
        """Raise if live trading is requested but secrets are missing."""
        if not self.live_trading:
            return
        missing = []
        if not self.private_key:
            missing.append("PRIVATE_KEY")
        if not self.funder_address:
            missing.append("FUNDER_ADDRESS")
        if missing:
            raise RuntimeError(
                "LIVE_TRADING=true but missing required secrets: "
                + ", ".join(missing)
                + ". Add them to your .env file."
            )
