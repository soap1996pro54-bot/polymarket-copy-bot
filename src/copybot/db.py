"""SQLite persistence layer.

The bot keeps a single SQLite file on disk so that it can:

* dedupe source trades across restarts (by transaction hash)
* track every mirror order we attempted (success or skip)
* know which of our open positions correspond to which source trades
* recover after crashes without re-copying old trades

We deliberately use the stdlib ``sqlite3`` module instead of an ORM —
the schema is small and the hot path runs from an asyncio loop, so any
extra abstraction would cost more than it would save.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import CopyResult, RedeemEvent, SourceTrade

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_trades (
    transaction_hash    TEXT PRIMARY KEY,
    timestamp           INTEGER NOT NULL,
    proxy_wallet        TEXT NOT NULL,
    condition_id        TEXT NOT NULL,
    asset_token_id      TEXT NOT NULL,
    title               TEXT,
    slug                TEXT,
    event_slug          TEXT,
    outcome             TEXT,
    outcome_index       INTEGER,
    side                TEXT NOT NULL,
    price               REAL NOT NULL,
    size                REAL NOT NULL,
    usdc_size           REAL NOT NULL,
    seen_at             INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_source_trades_ts  ON source_trades(timestamp);
CREATE INDEX IF NOT EXISTS idx_source_trades_cid ON source_trades(condition_id);

CREATE TABLE IF NOT EXISTS copy_attempts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source_tx_hash      TEXT NOT NULL,
    decided_at          INTEGER NOT NULL,
    will_copy           INTEGER NOT NULL,
    skip_reason         TEXT,
    target_usdc         REAL,
    target_shares       REAL,
    target_price        REAL,
    executed            INTEGER NOT NULL DEFAULT 0,
    success             INTEGER NOT NULL DEFAULT 0,
    dry_run             INTEGER NOT NULL DEFAULT 0,
    order_id            TEXT,
    fill_price          REAL,
    fill_size           REAL,
    error               TEXT,
    FOREIGN KEY (source_tx_hash) REFERENCES source_trades(transaction_hash)
);
CREATE INDEX IF NOT EXISTS idx_copy_attempts_src ON copy_attempts(source_tx_hash);
CREATE INDEX IF NOT EXISTS idx_copy_attempts_day ON copy_attempts(decided_at);

CREATE TABLE IF NOT EXISTS positions (
    asset_token_id      TEXT PRIMARY KEY,
    condition_id        TEXT NOT NULL,
    title               TEXT,
    outcome             TEXT,
    shares_held         REAL NOT NULL DEFAULT 0,
    usdc_invested       REAL NOT NULL DEFAULT 0,
    avg_entry_price     REAL NOT NULL DEFAULT 0,
    opened_at           INTEGER NOT NULL,
    closed_at           INTEGER,
    dry_run             INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_positions_open ON positions(closed_at);

CREATE TABLE IF NOT EXISTS redeems (
    transaction_hash    TEXT PRIMARY KEY,
    timestamp           INTEGER NOT NULL,
    condition_id        TEXT NOT NULL,
    our_action          TEXT,
    seen_at             INTEGER NOT NULL
);
"""


def _utc_now() -> int:
    return int(datetime.now(tz=timezone.utc).timestamp())


class DB:
    """Thread-safe wrapper over a single SQLite connection.

    The bot uses asyncio, but SQLite calls themselves are synchronous and
    fast (single-digit milliseconds). We serialise access with a Lock so
    that operations from different async tasks (poller, executor,
    notifier) cannot interleave.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # `check_same_thread=False` is safe because we serialise through
        # our own lock — asyncio runs callbacks on a single thread anyway.
        self._conn = sqlite3.connect(
            str(self.path),
            check_same_thread=False,
            isolation_level=None,  # autocommit; we still BEGIN/COMMIT manually
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._initialize()

    def _initialize(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------ helpers
    @contextmanager
    def _txn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # ---------------------------------------------------- source trades
    def upsert_source_trade(self, trade: SourceTrade) -> bool:
        """Insert a source trade, returning True if it was new."""
        seen_at = _utc_now()
        with self._txn() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO source_trades
                       (transaction_hash, timestamp, proxy_wallet, condition_id,
                        asset_token_id, title, slug, event_slug, outcome,
                        outcome_index, side, price, size, usdc_size, seen_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    trade.transaction_hash,
                    trade.timestamp,
                    trade.proxy_wallet,
                    trade.condition_id,
                    trade.asset_token_id,
                    trade.title,
                    trade.slug,
                    trade.event_slug,
                    trade.outcome,
                    trade.outcome_index,
                    trade.side.value,
                    trade.price,
                    trade.size,
                    trade.usdc_size,
                    seen_at,
                ),
            )
            return cur.rowcount > 0

    def has_source_trade(self, transaction_hash: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM source_trades WHERE transaction_hash = ?",
                (transaction_hash,),
            ).fetchone()
            return row is not None

    def latest_source_timestamp(self) -> int | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(timestamp) AS ts FROM source_trades"
            ).fetchone()
            return int(row["ts"]) if row and row["ts"] is not None else None

    # ----------------------------------------------------- copy attempts
    def record_copy_result(self, result: CopyResult) -> int:
        d = result.decision
        with self._txn() as conn:
            cur = conn.execute(
                """INSERT INTO copy_attempts
                       (source_tx_hash, decided_at, will_copy, skip_reason,
                        target_usdc, target_shares, target_price,
                        executed, success, dry_run, order_id, fill_price,
                        fill_size, error)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    d.source.transaction_hash,
                    result.timestamp,
                    1 if d.will_copy else 0,
                    d.reason if not d.will_copy else None,
                    d.our_size_usdc,
                    d.our_size_shares,
                    d.our_target_price,
                    1 if d.will_copy else 0,
                    1 if result.success else 0,
                    1 if result.dry_run else 0,
                    result.order_id,
                    result.fill_price,
                    result.fill_size,
                    result.error,
                ),
            )
            return int(cur.lastrowid or 0)

    def spent_usdc_since(self, since_ts: int, *, only_success: bool = True) -> float:
        """Total USDC committed by successful (or attempted) copies since ``since_ts``."""
        clause = "AND success = 1" if only_success else ""
        with self._lock:
            row = self._conn.execute(
                f"""SELECT COALESCE(SUM(target_usdc), 0) AS spent
                    FROM copy_attempts
                    WHERE decided_at >= ?
                      AND will_copy = 1
                      {clause}""",
                (since_ts,),
            ).fetchone()
            return float(row["spent"]) if row else 0.0

    # ----------------------------------------------------------- positions
    def record_open_position(
        self,
        *,
        asset_token_id: str,
        condition_id: str,
        title: str,
        outcome: str,
        shares: float,
        usdc: float,
        price: float,
        dry_run: bool,
    ) -> None:
        ts = _utc_now()
        with self._txn() as conn:
            row = conn.execute(
                "SELECT shares_held, usdc_invested FROM positions WHERE asset_token_id = ? AND closed_at IS NULL",
                (asset_token_id,),
            ).fetchone()
            if row is None:
                conn.execute(
                    """INSERT INTO positions
                           (asset_token_id, condition_id, title, outcome,
                            shares_held, usdc_invested, avg_entry_price,
                            opened_at, dry_run)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        asset_token_id,
                        condition_id,
                        title,
                        outcome,
                        shares,
                        usdc,
                        price,
                        ts,
                        1 if dry_run else 0,
                    ),
                )
            else:
                new_shares = row["shares_held"] + shares
                new_usdc = row["usdc_invested"] + usdc
                avg_price = new_usdc / new_shares if new_shares > 0 else 0.0
                conn.execute(
                    """UPDATE positions
                          SET shares_held = ?, usdc_invested = ?, avg_entry_price = ?
                        WHERE asset_token_id = ? AND closed_at IS NULL""",
                    (new_shares, new_usdc, avg_price, asset_token_id),
                )

    def close_position(self, asset_token_id: str) -> None:
        ts = _utc_now()
        with self._txn() as conn:
            conn.execute(
                """UPDATE positions
                      SET closed_at = ?, shares_held = 0
                    WHERE asset_token_id = ? AND closed_at IS NULL""",
                (ts, asset_token_id),
            )

    def open_positions(self, *, include_dry_run: bool = True) -> list[dict[str, Any]]:
        clause = "" if include_dry_run else "AND dry_run = 0"
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT * FROM positions
                    WHERE closed_at IS NULL AND shares_held > 0 {clause}
                    ORDER BY opened_at DESC"""
            ).fetchall()
            return [dict(r) for r in rows]

    def total_exposure_usdc(self, *, include_dry_run: bool = True) -> float:
        clause = "" if include_dry_run else "AND dry_run = 0"
        with self._lock:
            row = self._conn.execute(
                f"""SELECT COALESCE(SUM(usdc_invested), 0) AS exp
                    FROM positions
                    WHERE closed_at IS NULL AND shares_held > 0 {clause}"""
            ).fetchone()
            return float(row["exp"]) if row else 0.0

    def count_open_positions(self, *, include_dry_run: bool = True) -> int:
        clause = "" if include_dry_run else "AND dry_run = 0"
        with self._lock:
            row = self._conn.execute(
                f"""SELECT COUNT(*) AS c FROM positions
                    WHERE closed_at IS NULL AND shares_held > 0 {clause}"""
            ).fetchone()
            return int(row["c"]) if row else 0

    # ------------------------------------------------------------ redeems
    def record_redeem(self, event: RedeemEvent, our_action: str) -> bool:
        seen_at = _utc_now()
        with self._txn() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO redeems
                       (transaction_hash, timestamp, condition_id, our_action, seen_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    event.transaction_hash or f"unknown-{event.timestamp}-{event.condition_id[:8]}",
                    event.timestamp,
                    event.condition_id,
                    our_action,
                    seen_at,
                ),
            )
            return cur.rowcount > 0

    # ----------------------------------------------------------- stats
    def daily_stats(self, since_ts: int) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT
                       COUNT(*) AS total,
                       SUM(CASE WHEN will_copy = 1 THEN 1 ELSE 0 END) AS copied,
                       SUM(CASE WHEN will_copy = 0 THEN 1 ELSE 0 END) AS skipped,
                       COALESCE(SUM(CASE WHEN success = 1 THEN target_usdc ELSE 0 END), 0) AS spent_usdc
                   FROM copy_attempts
                   WHERE decided_at >= ?""",
                (since_ts,),
            ).fetchone()
            return dict(rows) if rows else {}


def utc_start_of_day(now: int | None = None) -> int:
    """Return the unix timestamp for 00:00 UTC of the given (or current) day."""
    now = now if now is not None else int(time.time())
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp())
