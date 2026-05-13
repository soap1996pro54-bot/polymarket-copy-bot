"""SQLite persistence tests.

The DB is small enough that we exercise it end-to-end rather than
mocking out sqlite3.
"""

import time

import pytest

from copybot.db import DB, utc_start_of_day
from copybot.models import CopyDecision, CopyResult, RedeemEvent


def test_upsert_dedupes_by_tx_hash(db: DB, trade_factory):
    t = trade_factory()
    assert db.upsert_source_trade(t) is True
    assert db.upsert_source_trade(t) is False
    assert db.has_source_trade(t.transaction_hash)


def test_record_copy_result_round_trip(db: DB, trade_factory):
    t = trade_factory()
    db.upsert_source_trade(t)
    decision = CopyDecision(
        source=t,
        will_copy=True,
        our_size_usdc=2.0,
        our_size_shares=5.0,
        our_target_price=0.4,
    )
    result = CopyResult(
        decision=decision,
        success=True,
        order_id="ord-123",
        fill_price=0.41,
        fill_size=4.88,
        dry_run=True,
    )
    row_id = db.record_copy_result(result)
    assert row_id > 0


def test_open_position_lifecycle(db: DB, trade_factory):
    t = trade_factory()
    db.record_open_position(
        asset_token_id=t.asset_token_id,
        condition_id=t.condition_id,
        title=t.title,
        outcome=t.outcome,
        shares=5.0,
        usdc=2.0,
        price=0.40,
        dry_run=True,
    )
    assert db.count_open_positions() == 1
    assert db.total_exposure_usdc() == pytest.approx(2.0)

    # Adding to the same position averages prices.
    db.record_open_position(
        asset_token_id=t.asset_token_id,
        condition_id=t.condition_id,
        title=t.title,
        outcome=t.outcome,
        shares=5.0,
        usdc=3.0,
        price=0.60,
        dry_run=True,
    )
    pos = db.open_positions()[0]
    assert pos["shares_held"] == pytest.approx(10.0)
    assert pos["usdc_invested"] == pytest.approx(5.0)
    assert pos["avg_entry_price"] == pytest.approx(0.5)

    db.close_position(t.asset_token_id)
    assert db.count_open_positions() == 0


def test_spent_today_isolation(db: DB, trade_factory):
    t = trade_factory()
    db.upsert_source_trade(t)
    decision = CopyDecision(
        source=t, will_copy=True, our_size_usdc=5.0, our_size_shares=10, our_target_price=0.5
    )
    db.record_copy_result(
        CopyResult(decision=decision, success=True, dry_run=True)
    )
    assert db.spent_usdc_since(utc_start_of_day()) == pytest.approx(5.0)
    # An earlier-day query (yesterday) should also see it because the
    # row was just inserted with "now" timestamp.
    yesterday = utc_start_of_day() - 86400
    assert db.spent_usdc_since(yesterday) == pytest.approx(5.0)


def test_redeem_dedupes(db: DB):
    e = RedeemEvent(transaction_hash="0xabc", timestamp=int(time.time()), condition_id="0x" + "11" * 32)
    assert db.record_redeem(e, "test") is True
    assert db.record_redeem(e, "test") is False


def test_daily_stats(db: DB, trade_factory):
    # Two attempts: one copied, one skipped.
    t1 = trade_factory(transaction_hash="0x" + "aa" * 32)
    t2 = trade_factory(transaction_hash="0x" + "bb" * 32)
    db.upsert_source_trade(t1)
    db.upsert_source_trade(t2)

    db.record_copy_result(CopyResult(
        decision=CopyDecision(source=t1, will_copy=True, our_size_usdc=2.0, our_size_shares=5.0, our_target_price=0.4),
        success=True,
        dry_run=True,
    ))
    db.record_copy_result(CopyResult(
        decision=CopyDecision(source=t2, will_copy=False, reason="too old"),
        success=False,
        dry_run=True,
    ))

    stats = db.daily_stats(utc_start_of_day())
    assert stats["total"] == 2
    assert stats["copied"] == 1
    assert stats["skipped"] == 1
    assert stats["spent_usdc"] == pytest.approx(2.0)


def test_utc_start_of_day_is_midnight():
    ts = utc_start_of_day(1700000000)  # arbitrary fixed point
    import datetime as dt
    d = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)
    assert d.hour == 0 and d.minute == 0 and d.second == 0
