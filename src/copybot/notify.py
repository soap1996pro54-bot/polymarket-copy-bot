"""Telegram notifications (best-effort, non-blocking).

If no token / chat-id is configured, all notifier calls become no-ops —
the bot is fully usable without Telegram. Failures to deliver are
logged but never crash the main loop.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .models import CopyResult, SourceTrade

log = logging.getLogger(__name__)


class Notifier:
    """Tiny async Telegram client.

    A single instance is created at startup and reused. Methods accept
    domain objects so call-sites read naturally
    (``notifier.trade_opened(result)``) instead of formatting strings
    everywhere.
    """

    def __init__(self, *, bot_token: str = "", chat_id: str = "", timeout: float = 10.0):
        self.enabled = bool(bot_token and chat_id)
        self._bot_token = bot_token
        self._chat_id = chat_id
        self._client = httpx.AsyncClient(timeout=timeout) if self.enabled else None

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    # ------------------------------------------------------------ core
    async def send(self, text: str, *, parse_mode: str = "HTML") -> None:
        if not self.enabled or self._client is None:
            return
        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        try:
            r = await self._client.post(url, json=payload)
            if r.status_code >= 400:
                log.warning("telegram send failed %s: %s", r.status_code, r.text[:200])
        except Exception as e:
            log.warning("telegram send error: %s", e)

    # ----------------------------------------------------- convenience
    async def startup(self, *, target_username: str, dry_run: bool) -> None:
        mode = "DRY-RUN (no real trades)" if dry_run else "LIVE TRADING"
        await self.send(
            f"<b>Polymarket Copy-Bot online</b>\n"
            f"target: <code>@{target_username}</code>\n"
            f"mode: <b>{mode}</b>"
        )

    async def trade_seen(self, trade: SourceTrade) -> None:
        await self.send(
            f"<b>Source trade seen</b>\n"
            f"{html_escape(trade.title[:120])}\n"
            f"<i>{trade.outcome}</i> {trade.side.value} {trade.size:.2f} sh "
            f"@ ${trade.price:.3f}  (${trade.usdc_size:.2f})"
        )

    async def copy_executed(self, result: CopyResult) -> None:
        d = result.decision
        prefix = "DRY" if result.dry_run else "LIVE"
        if result.success:
            await self.send(
                f"<b>[{prefix}] Copy OK</b>\n"
                f"{html_escape(d.source.title[:120])}\n"
                f"{d.source.outcome} BUY {d.our_size_shares:.2f} sh @ "
                f"${result.fill_price or d.our_target_price:.3f}  "
                f"(${d.our_size_usdc:.2f})"
            )
        else:
            await self.send(
                f"<b>[{prefix}] Copy FAILED</b>\n"
                f"{html_escape(d.source.title[:120])}\n"
                f"error: <code>{html_escape((result.error or '')[:300])}</code>"
            )

    async def copy_skipped(self, result: CopyResult) -> None:
        # Skips are noisy in dry-run; only ping for "interesting" reasons.
        # We avoid spamming when min-size or freshness rejects half his
        # trades; surface caps/balance reasons because they signal
        # configuration problems.
        d = result.decision
        interesting = any(k in d.reason for k in ("cap", "balance", "exposure", "slippage"))
        if not interesting:
            return
        await self.send(
            f"<b>Skipped:</b> <i>{html_escape(d.reason)}</i>\n"
            f"{html_escape(d.source.title[:100])}"
        )

    async def redeem_seen(self, *, condition_id: str, our_action: str) -> None:
        await self.send(
            f"<b>Source REDEEM</b>\n"
            f"market <code>{condition_id[:14]}…</code> resolved\n"
            f"our action: <i>{html_escape(our_action)}</i>"
        )

    async def daily_summary(self, stats: dict[str, Any]) -> None:
        await self.send(
            "<b>Daily summary</b>\n"
            f"copies: <b>{stats.get('copied') or 0}</b> / "
            f"skipped: {stats.get('skipped') or 0}\n"
            f"spent: ${float(stats.get('spent_usdc') or 0):.2f}"
        )

    async def error(self, message: str) -> None:
        await self.send(f"⚠️ <b>Error</b>\n<code>{html_escape(message[:500])}</code>")


def html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# Fire-and-forget helper for use inside tight loops.
def schedule(coro: Any) -> None:
    """Schedule a notifier coroutine without awaiting it.

    Use when we don't want a slow Telegram POST to block the trade
    decision path.
    """
    asyncio.get_event_loop().create_task(coro)
