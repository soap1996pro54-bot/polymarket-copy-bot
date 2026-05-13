"""Read-only client for the Polymarket Data API.

The bot uses three endpoints, all unauthenticated:

* ``GET /activity`` — paginated stream of TRADE / REDEEM / etc. events
  for a wallet. Polled on a tight loop to catch new trades.
* ``GET /trades``   — same data filtered to TRADE rows. Used during
  back-fill / debugging.
* ``GET /positions``— current open positions of a wallet. Used to seed
  state and to detect divergence.

All HTTP errors are retried with exponential backoff via :mod:`tenacity`.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from .models import ActivityType, RedeemEvent, Side, SourceTrade

log = logging.getLogger(__name__)


_USER_AGENT = "polymarket-copy-bot/0.1 (+https://github.com/soap1996pro54/polymarket-copy-bot)"


class DataAPIError(Exception):
    """Wraps non-2xx responses and network errors from the Data API."""


class PolymarketDataAPI:
    """Thin async wrapper around the Polymarket Data API."""

    def __init__(self, base_url: str = "https://data-api.polymarket.com", timeout: float = 15.0):
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base,
            timeout=timeout,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> PolymarketDataAPI:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # -------------------------------------------------------------- internals
    @retry(
        retry=retry_if_exception_type((httpx.HTTPError, DataAPIError)),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(5),
        reraise=True,
    )
    async def _get(self, path: str, params: dict[str, Any]) -> Any:
        resp = await self._client.get(path, params=params)
        if resp.status_code >= 500:
            # transient — retry
            raise DataAPIError(f"{resp.status_code} {path}: {resp.text[:200]}")
        if resp.status_code >= 400:
            # don't retry on 4xx (bad request / rate-limit responses we
            # want to surface immediately)
            raise DataAPIError(f"{resp.status_code} {path}: {resp.text[:200]}")
        return resp.json()

    # ---------------------------------------------------------------- public
    async def get_activity_raw(
        self,
        user: str,
        *,
        limit: int = 100,
        offset: int = 0,
        types: list[str] | None = None,
        start: int | None = None,
        end: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch raw /activity records for ``user`` (proxy wallet address)."""
        params: dict[str, Any] = {"user": user, "limit": limit, "offset": offset}
        if types:
            params["type"] = ",".join(types)
        if start is not None:
            params["start"] = start
        if end is not None:
            params["end"] = end

        data = await self._get("/activity", params)
        if not isinstance(data, list):
            raise DataAPIError(f"unexpected /activity response: {type(data).__name__}")
        return data

    async def get_activity(
        self,
        user: str,
        *,
        limit: int = 100,
        types: list[str] | None = None,
    ) -> tuple[list[SourceTrade], list[RedeemEvent]]:
        """Return parsed (trades, redeems) for the most recent ``limit`` events."""
        raw = await self.get_activity_raw(user, limit=limit, types=types)
        trades: list[SourceTrade] = []
        redeems: list[RedeemEvent] = []
        for row in raw:
            t = row.get("type")
            if t == ActivityType.TRADE.value:
                trades.append(parse_trade(row))
            elif t == ActivityType.REDEEM.value:
                redeems.append(parse_redeem(row))
            # other types ignored
        return trades, redeems

    async def get_order_book(self, token_id: str) -> dict[str, Any]:
        """Fetch the order-book summary for an outcome token (best bid/ask + depth)."""
        return await self._get("/book", {"token_id": token_id})

    async def get_midpoint(self, token_id: str) -> float | None:
        """Return current midpoint price for a token, or None if missing."""
        try:
            data = await self._get("/midpoint", {"token_id": token_id})
            mid = data.get("mid") if isinstance(data, dict) else None
            return float(mid) if mid is not None else None
        except DataAPIError as e:
            log.debug("midpoint fetch failed for %s: %s", token_id, e)
            return None

    async def get_positions(self, user: str) -> list[dict[str, Any]]:
        """Return the current open positions of ``user``."""
        params = {"user": user, "limit": 500, "sizeThreshold": 0.0}
        data = await self._get("/positions", params)
        if not isinstance(data, list):
            raise DataAPIError(f"unexpected /positions response: {type(data).__name__}")
        return data


# -------------------------------------------------------------------- parsing
def parse_trade(row: dict[str, Any]) -> SourceTrade:
    """Convert a raw ``/activity`` TRADE row into a :class:`SourceTrade`."""
    return SourceTrade(
        transaction_hash=str(row["transactionHash"]),
        timestamp=int(row["timestamp"]),
        proxy_wallet=str(row["proxyWallet"]),
        condition_id=str(row["conditionId"]),
        asset_token_id=str(row["asset"]),
        title=str(row.get("title", "")),
        slug=str(row.get("slug", "")),
        event_slug=str(row.get("eventSlug", "")),
        outcome=str(row.get("outcome", "")),
        outcome_index=int(row.get("outcomeIndex", 0)),
        side=Side(row["side"]),
        price=float(row["price"]),
        size=float(row["size"]),
        usdc_size=float(row["usdcSize"]),
    )


def parse_redeem(row: dict[str, Any]) -> RedeemEvent:
    """Convert a raw ``/activity`` REDEEM row into a :class:`RedeemEvent`."""
    return RedeemEvent(
        transaction_hash=str(row.get("transactionHash", "")),
        timestamp=int(row["timestamp"]),
        condition_id=str(row["conditionId"]),
    )
