"""MemoryReceiptStore keeps a use count through the verification leeway."""

from __future__ import annotations

import sqlite3

import pytest

from satsgate_sdk.receipts import (
    RECEIPT_STORE_RETAIN_SECONDS,
    MemoryReceiptStore,
    ReceiptError,
    SqliteReceiptStore,
)


def test_memory_store_keeps_the_use_count_after_exp_within_leeway(monkeypatch) -> None:
    clock = {"now": 1_000}
    monkeypatch.setattr("satsgate_sdk.receipts.time.time", lambda: clock["now"])
    store = MemoryReceiptStore()
    exp = 1_000
    reservation = store.reserve("rcp_keep", 1, exp)
    store.commit(reservation)
    for offset in range(1, 31):
        clock["now"] = exp + offset
        with pytest.raises(ReceiptError) as caught:
            store.reserve("rcp_keep", 1, exp)
        assert caught.value.args[0] == "receipt_used_up"


def test_memory_store_drops_rows_after_the_retention(monkeypatch) -> None:
    clock = {"now": 1_000}
    monkeypatch.setattr("satsgate_sdk.receipts.time.time", lambda: clock["now"])
    store = MemoryReceiptStore()
    exp = 1_000
    reservation = store.reserve("rcp_drop", 1, exp)
    store.commit(reservation)
    clock["now"] = exp + RECEIPT_STORE_RETAIN_SECONDS
    fresh = store.reserve("rcp_drop", 1, exp + RECEIPT_STORE_RETAIN_SECONDS)
    assert fresh.jti == "rcp_drop"


def test_sqlite_store_unchanged(tmp_path, monkeypatch) -> None:
    clock = {"now": 1_000}
    monkeypatch.setattr("satsgate_sdk.receipts.time.time", lambda: clock["now"])
    store = SqliteReceiptStore(str(tmp_path / "uses.sqlite3"))
    exp = 1_000
    reservation = store.reserve("rcp_sql", 1, exp)
    store.commit(reservation)
    clock["now"] = exp + 30
    with pytest.raises(ReceiptError) as caught:
        store.reserve("rcp_sql", 1, exp)
    assert caught.value.args[0] == "receipt_used_up"
    with sqlite3.connect(store.path) as conn:
        row = conn.execute("SELECT committed, uses FROM receipt_uses WHERE jti = 'rcp_sql'").fetchone()
    assert row == (1, 1)
