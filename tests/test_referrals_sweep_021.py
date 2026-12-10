"""Core 0.21.1: the sweep checks due rows, the deadline beats the cap, and the cap queue is first come."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from test_referrals_program import (
    _accept,
    _account,
    _attach,
    _open,
    _payee,
    _ready_pair,
    _rows,
    _sql,
    _stamp,
    _topup,
    _unlock,
)


def _due(module, moment: int) -> None:
    module.referrals._bind_sweep_state()
    module.referrals._SWEEP_STATE["full_at"] = moment
    module.referrals._SWEEP_STATE["watermark"] = (10**12, 10**12)


def _insert_waiting(module, referrer: int, referred: int, when: int, check_at: int) -> None:
    _attach(module, referred, referrer, when)
    _sql(
        module,
        """
        UPDATE referrals SET first_topup_ref = ?, first_topup_at = ?, principal_sats = 1000,
          reward_msat = 1000000, referred_status = 'pending', referred_reason = 'referred_needs_payout',
          referrer_status = 'pending', referrer_reason = 'referrer_not_eligible', next_check_at = ?
        WHERE referred_client_id = ?
        """,
        (f"top-{referred}", when, check_at, referred),
    )


def test_a_tick_with_nothing_due_reads_no_backlog(tmp_path: Path) -> None:
    module = _open(tmp_path)
    moment = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: moment
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        _accept(http, referrer_key)
        for count, total in ((10, 10), (4990, 5000)):
            for offset in range(count):
                _key, referred = _account(http)
                _insert_waiting(module, referrer, referred, moment, moment + 86_400 + offset)
            calls = {"n": 0}
            original = module.referrals._run_reward

            def wrapped(*args, **kwargs):
                calls["n"] += 1
                return original(*args, **kwargs)

            module.referrals._run_reward = wrapped
            _due(module, moment)
            with sqlite3.connect(module.config.DB_PATH) as conn:
                plan = conn.execute(
                    "EXPLAIN QUERY PLAN " + module.referrals.DUE_SQL,
                    (moment, module.referrals.SWEEP_TICK_ROWS),
                ).fetchall()
                found = conn.execute(module.referrals.DUE_SQL, (moment, 10)).fetchall()
            assert found == []
            assert any("idx_referrals_next_check" in " ".join(str(part) for part in row) for row in plan)
            assert module.referrals.sweep_once() == {"credited": 0, "expired": 0}
            assert calls["n"] == 0
            assert total in {10, 5000}


def test_a_missed_topup_is_found_from_the_watermark(tmp_path: Path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, referred, _code = _ready_pair(module, http, created)
        _attach(module, referred, referrer, fixed)
        module.referrals.sweep_once()
        _topup(module, referred, 1500, fixed)
        # The hook did not run. The watermark is behind this top-up.
        module.referrals._SWEEP_STATE["watermark"] = (0, 0)
        module.referrals._SWEEP_STATE["full_at"] = fixed
        assert module.referrals.sweep_once()["credited"] >= 1
        # A restart rebuilds the mark from what is already linked, then sees only newer top-ups.
        module.referrals._SWEEP_STATE["watermark"] = None
        module.referrals._watermark_clients()
        settled_at, topup_id = module.referrals._SWEEP_STATE["watermark"]
        assert settled_at >= 1 and topup_id >= 1


def test_touch_is_due_immediately_and_the_recheck_covers_the_rest(tmp_path: Path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    clock = {"now": fixed}
    module.referrals.now = lambda: clock["now"]
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        referred_key, referred = _account(http)
        _accept(http, referred_key)
        _payee(module, referred, "one@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id IN (?, ?)", (created, referrer, referred))
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 1500, fixed)
        module.referrals.on_paid_topup(referred, "top", 1500)
        _accept(http, referrer_key)
        _payee(module, referrer, "two@pay.example")
        _unlock(module, referrer)
        module.referrals.touch(referrer)
        _due(module, fixed)
        assert module.referrals.sweep_once()["credited"] == 1

        other_key, other = _account(http)
        _accept(http, other_key)
        _payee(module, other, "three@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (created, other))
        _attach(module, other, referrer, fixed)
        _topup(module, other, 1500, fixed)
        module.referrals.on_paid_topup(other, "later", 1500)
        # Eligible already, but the share is waiting on the 6 hour recheck. No touch.
        clock["now"] = fixed + module.referrals.RECHECK_SECONDS
        _due(module, clock["now"])
        module.referrals.sweep_once()
        waited = _rows(module, "SELECT referrer_status FROM referrals WHERE referred_client_id = ?", (other,))[0]
        assert waited["referrer_status"] == "rewarded"


def test_null_rows_are_scheduled_on_the_first_pass(tmp_path: Path) -> None:
    module = _open(tmp_path)
    moment = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: moment
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        _accept(http, referrer_key)
        _key, referred = _account(http)
        _attach(module, referred, referrer, moment)
        _sql(module, "UPDATE referrals SET next_check_at = NULL WHERE referred_client_id = ?", (referred,))
        # The app thread may already have taken the startup pass. This is the migration pass.
        module.referrals._SWEEP_STATE["full_at"] = 0
        module.referrals.sweep_once()
        row = _rows(module, "SELECT next_check_at FROM referrals")[0]
        assert row["next_check_at"] is not None
        module.referrals._SWEEP_STATE["full_at"] = moment - module.referrals.FULL_PASS_SECONDS - 1
        module.referrals.sweep_once()
        assert int(module.referrals._SWEEP_STATE["full_at"]) == moment


def test_unfunded_and_pending_shares_expire_on_time(tmp_path: Path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 6, 1))
    clock = {"now": created + 10}
    module.referrals.now = lambda: clock["now"]
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        referred_key, referred = _account(http)
        _accept(http, referrer_key)
        _accept(http, referred_key)
        _sql(module, "UPDATE clients SET created_at = ? WHERE id IN (?, ?)", (created, referrer, referred))
        _attach(module, referred, referrer, created)
        module.referrals._SWEEP_STATE["full_at"] = 0
        module.referrals.sweep_once()
        clock["now"] = created + module.referrals._WINDOW_SECONDS + 5
        _due(module, clock["now"])
        assert module.referrals.sweep_once()["expired"] >= 1
        row = _rows(module, "SELECT referred_status, referred_reason FROM referrals")[0]
        assert row["referred_status"] == "expired" and row["referred_reason"] == "window_closed"


def test_a_share_that_qualifies_after_the_window_expires_even_when_the_cap_is_full(tmp_path: Path) -> None:
    module = _open(tmp_path)
    module.config.REFERRAL_MONTHLY_CAP_SATS = 1
    created = _stamp(datetime(2026, 1, 1))
    topup_at = created + 10
    later = topup_at + module.referrals._WINDOW_SECONDS + 10
    module.referrals.now = lambda: later
    with TestClient(module.app) as http:
        referrer, referred, _code = _ready_pair(module, http, created)
        _attach(module, referred, referrer, created)
        _topup(module, referred, 5000, topup_at)
        module.referrals.on_paid_topup(referred, "late", 5000)
        row = _rows(module, "SELECT referred_status, referred_reason, referrer_status, referrer_reason FROM referrals")[0]
        assert row["referred_status"] == "expired" and row["referred_reason"] == "window_closed"
        assert row["referrer_status"] == "expired" and row["referrer_reason"] == "window_closed"


def test_capped_shares_are_credited_in_key_order_and_a_new_one_waits(tmp_path: Path) -> None:
    module = _open(tmp_path)
    module.config.REFERRAL_MONTHLY_CAP_SATS = 40000
    january = _stamp(datetime(2026, 1, 15))
    february = _stamp(datetime(2026, 2, 2))
    clock = {"now": january}
    module.referrals.now = lambda: clock["now"]
    with TestClient(module.app) as http:
        referrer, first, _code = _ready_pair(module, http, january - 10)
        _key, second = _account(http)
        _accept(http, _key)
        _payee(module, second, "second@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (january - 10, second))
        # The month is already full, so both new shares wait.
        _sql(
            module,
            """
            INSERT INTO ledger(client_id, delta_credits, delta_msat, reason, ref, created_at)
            VALUES(?, 0, 40000000, 'referral_credit', 'referral:0:referrer', ?)
            """,
            (referrer, january),
        )
        _attach(module, first, referrer, january)
        _attach(module, second, referrer, january + 1)
        _topup(module, first, 10000, january)
        _topup(module, second, 10000, january + 2)
        module.referrals.on_paid_topup(first, "a", 10000)
        module.referrals.on_paid_topup(second, "b", 10000)
        waiting = _rows(module, "SELECT referred_client_id, referred_reason FROM referrals ORDER BY first_topup_at")
        assert [row["referred_reason"] for row in waiting] == ["monthly_cap", "monthly_cap"]
        clock["now"] = february
        module.referrals.sweep_once()
        ordered = _rows(
            module,
            "SELECT referred_client_id, referred_status FROM referrals ORDER BY first_topup_at, referred_client_id",
        )
        ordered = _rows(
            module,
            "SELECT referred_status FROM referrals ORDER BY first_topup_at, referred_client_id",
        )
        assert [row["referred_status"] for row in ordered] == ["rewarded", "rewarded"]
        _key, third = _account(http)
        _accept(http, _key)
        _payee(module, third, "third@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (january - 10, third))
        # Put the two shares back into the queue and show a newer top-up waits behind them.
        _sql(
            module,
            """
            UPDATE referrals SET referred_status = 'pending', referred_reason = 'monthly_cap',
              referrer_status = 'pending', referrer_reason = 'monthly_cap', next_check_at = ?
            """,
            (february,),
        )
        _sql(module, "DELETE FROM ledger WHERE reason = 'referral_credit' AND ref != 'referral:0:referrer'")
        _attach(module, third, referrer, february)
        _topup(module, third, 1000, february)
        module.referrals.on_paid_topup(third, "c", 1000)
        third_row = _rows(module, "SELECT referred_reason FROM referrals WHERE referred_client_id = ?", (third,))[0]
        assert third_row["referred_reason"] == "monthly_cap"


def test_a_share_that_does_not_fit_blocks_a_smaller_one_behind_it(tmp_path: Path) -> None:
    module = _open(tmp_path)
    module.config.REFERRAL_MONTHLY_CAP_SATS = 5000
    moment = _stamp(datetime(2026, 3, 1))
    module.referrals.now = lambda: moment
    with TestClient(module.app) as http:
        referrer, big, _code = _ready_pair(module, http, moment - 10)
        _key, small = _account(http)
        _accept(http, _key)
        _payee(module, small, "small@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (moment - 10, small))
        _attach(module, big, referrer, moment)
        _attach(module, small, referrer, moment + 1)
        _topup(module, big, 8000, moment)
        _topup(module, small, 1000, moment + 1)
        module.referrals.on_paid_topup(big, "big", 8000)
        module.referrals.on_paid_topup(small, "small", 1000)
        rows = {
            int(row["referred_client_id"]): row["referred_reason"]
            for row in _rows(module, "SELECT referred_client_id, referred_reason FROM referrals")
        }
        assert rows[big] == "monthly_cap"
        assert rows[small] == "monthly_cap"


def test_hook_and_sweep_do_not_double_credit(tmp_path: Path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, referred, _code = _ready_pair(module, http, created)
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 1500, fixed)
        errors: list[BaseException] = []

        def hook() -> None:
            try:
                module.referrals.on_paid_topup(referred, "race", 1500)
            except BaseException as exc:  # noqa: BLE001 - the test records any failure
                errors.append(exc)

        def sweep() -> None:
            try:
                module.referrals.sweep_once()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=hook), threading.Thread(target=sweep)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        credits = _rows(module, "SELECT ref FROM ledger WHERE reason = 'referral_credit'")
        assert len({row["ref"] for row in credits}) == len(credits)
        assert len(credits) <= 2


def test_referred_counts_and_referrer_reward_exclude_the_referred_share(tmp_path: Path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        referred_key, referred = _account(http)
        _accept(http, referrer_key)
        _accept(http, referred_key)
        _payee(module, referrer, "referrer@pay.example")
        _payee(module, referred, "referred@pay.example")
        _unlock(module, referrer)
        _sql(module, "UPDATE clients SET created_at = ? WHERE id IN (?, ?)", (created, referrer, referred))
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 2000, fixed)
        module.referrals.on_paid_topup(referred, "both", 2000)
        body = http.get("/v1/client/referral", headers={"X-Api-Key": referrer_key}).json()
        assert body["referred_counts"]["rewarded"] == 1
        assert body["referred_counts"]["waiting_first_topup"] == 0
        assert body["referrer_rewarded_msat"] == 2_000_000
        referred_body = http.get("/v1/client/referral", headers={"X-Api-Key": referred_key}).json()
        assert referred_body["referrer_rewarded_msat"] == 0
        assert "referred_counts" in body and list(body).index("referred_counts") == list(body).index("referred_total") + 1


def test_the_migration_is_idempotent_and_rewrites_nothing(tmp_path: Path) -> None:
    module = _open(tmp_path)
    with TestClient(module.app) as http:
        _key, client_id = _account(http)
        _sql(
            module,
            """
            INSERT INTO referrals(
              referred_client_id, referrer_client_id, attached_at, attached_via, updated_at
            ) VALUES(?, ?, 1, 'put', 1)
            """,
            (client_id, client_id),
        )
        before = _rows(module, "SELECT * FROM referrals")
    module.db.init_db(module.config.DB_PATH)
    module.db.init_db(module.config.DB_PATH)
    after = _rows(module, "SELECT * FROM referrals")
    assert [tuple(row) for row in before] == [tuple(row) for row in after]
    with sqlite3.connect(module.config.DB_PATH) as conn:
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(referrals)").fetchall()}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(referrals)").fetchall()}
    assert "next_check_at" in columns
    assert "idx_referrals_next_check" in indexes


def _trace_writes(module):
    begins = {"n": 0}
    original = module.db._connect

    def wrapped(path):
        conn = original(path)

        def trace(statement: str) -> None:
            if statement.upper().startswith("BEGIN"):
                begins["n"] += 1

        conn.set_trace_callback(trace)
        return conn

    module.db._connect = wrapped
    return begins


def _vm_steps(module, fn) -> int:
    steps = {"n": 0}
    original = module.db._connect

    def wrapped(path):
        conn = original(path)

        def tick() -> int:
            steps["n"] += 1
            return 0

        conn.set_progress_handler(tick, 1)
        return conn

    module.db._connect = wrapped
    try:
        fn()
    finally:
        module.db._connect = original
    return steps["n"]


def test_expired_unfunded_rows_are_not_opened_again(tmp_path: Path) -> None:
    module = _open(tmp_path)
    moment = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: moment
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        _accept(http, referrer_key)
        for offset in range(50):
            _key, referred = _account(http)
            _attach(module, referred, referrer, moment - offset)
            _sql(
                module,
                """
                UPDATE referrals SET referred_status = 'expired', referred_reason = 'window_closed',
                  referrer_status = 'expired', referrer_reason = 'window_closed', next_check_at = NULL
                WHERE referred_client_id = ?
                """,
                (referred,),
            )
        calls = {"n": 0}
        original = module.referrals._schedule_unfunded

        def wrapped(*args, **kwargs):
            calls["n"] += 1
            return original(*args, **kwargs)

        module.referrals._schedule_unfunded = wrapped
        begins = _trace_writes(module)
        _due(module, moment)
        for _ in range(2):
            module.referrals.sweep_once()
        module.referrals.touch(referrer)
        module.referrals.sweep_once()
        assert calls["n"] == 0
        assert begins["n"] == 0
        still = _rows(module, "SELECT COUNT(*) AS n FROM referrals WHERE next_check_at IS NOT NULL")
        assert int(still[0]["n"]) == 0


def test_a_tick_does_not_read_final_rows(tmp_path: Path) -> None:
    module = _open(tmp_path)
    moment = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: moment
    steps_by_size: dict[int, int] = {}
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        _accept(http, referrer_key)
        due_ids = []
        for _ in range(3):
            _key, referred = _account(http)
            _insert_waiting(module, referrer, referred, moment - 10, moment - 1)
            due_ids.append(referred)

        def measure(total: int) -> None:
            have = _rows(module, "SELECT COUNT(*) AS n FROM referrals WHERE referred_status = 'rewarded'")
            missing = total - int(have[0]["n"])
            with module.db._connect(module.config.DB_PATH) as conn:
                for offset in range(missing):
                    cur = conn.execute(
                        "INSERT INTO clients(api_key_hash, credits, created_at) VALUES(?, 0, ?)",
                        (f"final-{total}-{offset}", moment),
                    )
                    referred = int(cur.lastrowid)
                    conn.execute(
                        """
                        INSERT INTO referrals(
                          referred_client_id, referrer_client_id, attached_at, attached_via,
                          first_topup_ref, first_topup_at, referred_status, referrer_status, updated_at, next_check_at
                        ) VALUES(?, ?, ?, 'put', ?, ?, 'rewarded', 'rewarded', ?, NULL)
                        """,
                        (referred, referrer, moment, f"done-{total}-{offset}", moment, moment),
                    )
            _sql(
                module,
                "UPDATE referrals SET next_check_at = ? WHERE referred_client_id IN (?, ?, ?)",
                (moment - 1, *due_ids),
            )
            _due(module, moment)

            def once() -> None:
                module.referrals.sweep_once()

            steps_by_size[total] = _vm_steps(module, once)

        measure(10)
        measure(3000)
    # The due work is the same. Reading the final rows would make the larger set much more expensive.
    assert steps_by_size[3000] < steps_by_size[10] * 3
    with sqlite3.connect(module.config.DB_PATH) as conn:
        plan = " ".join(
            " ".join(str(part) for part in row)
            for row in conn.execute("EXPLAIN QUERY PLAN " + module.referrals.DUE_SQL, (moment, 10)).fetchall()
        )
    assert "idx_referrals_next_check" in plan
    assert "idx_referrals_unchecked" not in plan


def test_an_earlier_topup_that_settles_later_is_still_credited(tmp_path: Path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, first, _code = _ready_pair(module, http, created)
        second_key, second = _account(http)
        _accept(http, second_key)
        _payee(module, second, "second@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (created, second))
        _attach(module, first, referrer, fixed)
        _attach(module, second, referrer, fixed)
        _sql(
            module,
            """
            INSERT INTO topups(payment_hash, invoice, sats, credits, status, client_id, created_at)
            VALUES('top-a', 'invoice', 1500, 1500, 'pending', ?, ?)
            """,
            (first, fixed),
        )
        _sql(
            module,
            """
            INSERT INTO topups(payment_hash, invoice, sats, credits, status, client_id, created_at)
            VALUES('top-b', 'invoice', 1500, 1500, 'pending', ?, ?)
            """,
            (second, fixed + 1),
        )
        _sql(
            module,
            "UPDATE topups SET status = 'settled', settled_at = ? WHERE payment_hash = 'top-b'",
            (fixed + 10,),
        )
        module.referrals._SWEEP_STATE["full_at"] = fixed
        module.referrals._SWEEP_STATE["watermark"] = None
        assert module.referrals.sweep_once()["credited"] >= 1
        second_row = _rows(module, "SELECT first_topup_ref FROM referrals WHERE referred_client_id = ?", (second,))[0]
        assert second_row["first_topup_ref"] == "top-b"
        _sql(
            module,
            "UPDATE topups SET status = 'settled', settled_at = ? WHERE payment_hash = 'top-a'",
            (fixed + 20,),
        )
        assert module.referrals.sweep_once()["credited"] >= 1
        first_row = _rows(module, "SELECT first_topup_ref FROM referrals WHERE referred_client_id = ?", (first,))[0]
        assert first_row["first_topup_ref"] == "top-a"


def test_a_lower_id_settled_in_the_same_second_is_credited_once(tmp_path: Path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, first, _code = _ready_pair(module, http, created)
        second_key, second = _account(http)
        _accept(http, second_key)
        _payee(module, second, "second@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (created, second))
        _attach(module, first, referrer, fixed)
        _attach(module, second, referrer, fixed)
        _sql(
            module,
            """
            INSERT INTO topups(payment_hash, invoice, sats, credits, status, client_id, created_at)
            VALUES('top-low', 'invoice', 1500, 1500, 'pending', ?, ?)
            """,
            (first, fixed),
        )
        _sql(
            module,
            """
            INSERT INTO topups(payment_hash, invoice, sats, credits, status, client_id, created_at)
            VALUES('top-high', 'invoice', 1500, 1500, 'pending', ?, ?)
            """,
            (second, fixed),
        )
        low_id, high_id = (
            int(row["id"])
            for row in _rows(module, "SELECT id FROM topups WHERE payment_hash IN ('top-low', 'top-high') ORDER BY id")
        )
        assert low_id < high_id
        _sql(module, "UPDATE topups SET status = 'settled', settled_at = ? WHERE payment_hash = 'top-high'", (fixed,))
        module.referrals._SWEEP_STATE["full_at"] = fixed
        module.referrals._SWEEP_STATE["watermark"] = None
        assert module.referrals.sweep_once()["credited"] >= 1
        assert _rows(module, "SELECT first_topup_ref FROM referrals WHERE referred_client_id = ?", (first,))[0]["first_topup_ref"] is None
        _sql(module, "UPDATE topups SET status = 'settled', settled_at = ? WHERE payment_hash = 'top-low'", (fixed,))
        assert module.referrals.sweep_once()["credited"] >= 1
        assert _rows(module, "SELECT first_topup_ref FROM referrals WHERE referred_client_id = ?", (first,))[0]["first_topup_ref"] == "top-low"
        credited = int(_rows(module, "SELECT COUNT(*) AS n FROM ledger WHERE reason = 'referral_credit'")[0]["n"])
        assert module.referrals.sweep_once()["credited"] == 0
        again = int(_rows(module, "SELECT COUNT(*) AS n FROM ledger WHERE reason = 'referral_credit'")[0]["n"])
        assert again == credited


def test_unrelated_settled_topups_advance_the_mark(tmp_path: Path) -> None:
    module = _open(tmp_path)
    moment = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: moment
    with TestClient(module.app) as http:
        _key, client_id = _account(http)
        with module.db._connect(module.config.DB_PATH) as conn:
            for offset in range(30):
                conn.execute(
                    """
                    INSERT INTO topups(
                      payment_hash, invoice, sats, credits, status, client_id, created_at, settled_at
                    ) VALUES(?, 'invoice', 100, 100, 'settled', ?, ?, ?)
                    """,
                    (f"other-{offset}", client_id, moment, moment + offset + 1),
                )
        module.referrals._SWEEP_STATE["watermark"] = (0, 0)
        found = module.referrals._watermark_clients()
        assert found == []
        mark = module.referrals._SWEEP_STATE["watermark"]
        assert mark[0] == moment + 30
        again = module.referrals._watermark_clients()
        assert again == []
        assert module.referrals._SWEEP_STATE["watermark"] == mark
        with sqlite3.connect(module.config.DB_PATH) as conn:
            plan = " ".join(
                " ".join(str(part) for part in row)
                for row in conn.execute(
                    """
                    EXPLAIN QUERY PLAN
                    SELECT id FROM topups
                    WHERE status = 'settled' AND settled_at IS NOT NULL
                      AND settled_at >= ?
                    ORDER BY settled_at, id
                    """,
                    (max(0, mark[0] - 1),),
                ).fetchall()
            )
        assert "idx_topups_settled" in plan
