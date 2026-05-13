"""Wrapper around the official ``py-clob-client-v2`` SDK.

Two responsibilities:

1. Place market orders mirroring a target trader's BUY trades.
2. Provide a single tick-size / midpoint / best-ask lookup so the rest
   of the bot doesn't depend on the SDK's API surface.

The SDK is *synchronous*. We wrap each blocking call with
``asyncio.to_thread`` so the main poller loop never stalls.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .models import CopyDecision

log = logging.getLogger(__name__)


class CLOBError(Exception):
    """Raised when the CLOB rejects our order or the SDK can't reach it."""


class PolymarketCLOB:
    """Lazy wrapper around ``ClobClient``.

    We import the SDK on demand because some users will run the bot in
    dry-run mode without ever needing live trading dependencies to be
    importable. The class also keeps a tick-size cache so we don't
    re-query the API for every order on the same market.
    """

    def __init__(
        self,
        *,
        host: str,
        chain_id: int,
        private_key: str,
        funder_address: str,
        signature_type: int = 1,
    ):
        if not private_key:
            raise CLOBError("CLOB client requires a non-empty PRIVATE_KEY")
        self._host = host
        self._chain_id = chain_id
        self._private_key = private_key
        self._funder_address = funder_address
        self._signature_type = signature_type
        self._client: Any | None = None  # py_clob_client_v2.ClobClient
        self._tick_size_cache: dict[str, str] = {}

    # ------------------------------------------------------------ setup
    def _build_sync(self) -> Any:
        # Imported here so the module loads in dry-run without the SDK.
        from py_clob_client_v2 import ApiCreds, ClobClient  # type: ignore

        log.info("CLOB: deriving API credentials (L1 auth)…")
        client = ClobClient(
            host=self._host,
            chain_id=self._chain_id,
            key=self._private_key,
            signature_type=self._signature_type,
            funder=self._funder_address,
        )
        creds: ApiCreds = client.create_or_derive_api_key()
        # Re-build with L2 creds for trading.
        client = ClobClient(
            host=self._host,
            chain_id=self._chain_id,
            key=self._private_key,
            signature_type=self._signature_type,
            funder=self._funder_address,
            creds=creds,
        )
        log.info("CLOB: L2 client ready (funder=%s…)", self._funder_address[:10])
        return client

    async def ensure_ready(self) -> Any:
        if self._client is None:
            self._client = await asyncio.to_thread(self._build_sync)
        return self._client

    # -------------------------------------------------- tick-size cache
    async def get_tick_size(self, token_id: str) -> str:
        """Return the tick-size string for a market (e.g. ``"0.01"``)."""
        if token_id in self._tick_size_cache:
            return self._tick_size_cache[token_id]
        client = await self.ensure_ready()
        ts = await asyncio.to_thread(client.get_tick_size, token_id)
        ts = str(ts)
        self._tick_size_cache[token_id] = ts
        return ts

    # -------------------------------------------------- order placement
    async def place_market_buy(self, decision: CopyDecision) -> dict[str, Any]:
        """Submit a FOK market BUY for ``decision``.

        Returns the raw SDK response dict (which contains the order id
        and fill information). Raises :class:`CLOBError` on rejection.
        """
        if not decision.will_copy:
            raise CLOBError("place_market_buy called on a skipped decision")

        # Import inside the method so dry-run users don't need the SDK
        # at all.
        from py_clob_client_v2 import (  # type: ignore
            MarketOrderArgs,
            OrderType,
            PartialCreateOrderOptions,
            Side,
        )

        client = await self.ensure_ready()
        token_id = decision.source.asset_token_id
        tick = await self.get_tick_size(token_id)

        args = MarketOrderArgs(
            token_id=token_id,
            amount=round(decision.our_size_usdc, 2),
            side=Side.BUY,
            order_type=OrderType.FOK,
        )
        opts = PartialCreateOrderOptions(tick_size=tick)

        log.info(
            "CLOB place_market_buy token=%s amount=$%.2f tick=%s",
            token_id[:12], decision.our_size_usdc, tick,
        )
        try:
            resp = await asyncio.to_thread(
                client.create_and_post_market_order,
                args,
                opts,
                OrderType.FOK,
            )
        except Exception as e:
            raise CLOBError(f"market BUY failed: {e}") from e

        if not isinstance(resp, dict):
            return {"raw": resp}
        return resp

    # --------------------------------------------------------- balance
    async def get_usdc_balance(self) -> float | None:
        """Return free USDC balance of the funder wallet (None on failure).

        Polymarket USDC is the "collateral" asset; the SDK exposes it
        via :meth:`get_balance_allowance` with ``AssetType.COLLATERAL``.
        Raw values are returned as 1e6-scaled integers (USDC has 6
        decimals).
        """
        try:
            client = await self.ensure_ready()
        except Exception as e:
            log.warning("CLOB ensure_ready failed: %s", e)
            return None

        from py_clob_client_v2 import AssetType, BalanceAllowanceParams  # type: ignore

        params = BalanceAllowanceParams(
            asset_type=AssetType.COLLATERAL,
            signature_type=self._signature_type,
        )
        try:
            data = await asyncio.to_thread(client.get_balance_allowance, params)
        except Exception as e:
            log.debug("get_balance_allowance failed: %s", e)
            return None

        if not isinstance(data, dict):
            return None
        raw = data.get("balance")
        if raw is None:
            return None
        try:
            # USDC has 6 decimals on Polygon.
            return float(raw) / 1_000_000.0
        except (TypeError, ValueError):
            return None
