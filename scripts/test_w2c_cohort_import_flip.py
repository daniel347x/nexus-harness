"""Immutable W2-C P2 cohort, interruption and CLI acceptance, 8VYPIQ rev 2.

A1/F-14 is observed from a second Store connection inside timer_disabler: an
uncommitted live row is not enough. A2 uses the actual {version, entries, wakes}
ledger, including original native ids, grouped jobs, bodies and millisecond
clocks. No fixture implements an importer or fakes a missing production module.
"""
from __future__ import annotations

import builtins
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import subprocess

import pytest

from engine.msg import Mail, MailNotLive, MailWorker
from engine.store import Store, StoreError
from test_w2c_census_witness import (
    SCRIPTS, TARGET, census_kwargs, closed_census, cutover_api, cutover_world, data,
    flip_kwargs, flip_pair,
)
from test_w2c_store_retirement import (
    InterruptedCutover, PROGRAM, RETIRED, SESSIONS, T0, foreign_keys, rows,
    seed_delivery, snapshot, tables,
)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def message_rows(store):
    return rows(store, "SELECT * FROM msg_messages ORDER BY id")


def no_workflowy(monkeypatch):
    import oc_common

    def forbidden(*args, **kwargs):
        pytest.fail("The one-time cohort importer must not read or mutate Workflowy")

    monkeypatch.setattr(oc_common, "Workflowy", forbidden)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", forbidden)


def seed_five_cohorts(world):
    desk = seed_delivery(world.store, "all-five", state="pending")
    write_json(world.dirs["ask_dir"] / "open.json", {
        "mid": "msg_open_ask", "sid": SESSIONS["claude"], "question": "Keep this open question.",
        "sent_at": T0 - 90, "state": "delivered",
    })
    stem = "W2C001-future"
    script = world.dirs["desk_wakes_dir"] / f"{stem}.sh"
    body = script.with_suffix(".txt")
    body.write_text("An armed future wake, imported exactly once.", encoding="utf-8")
    script.write_text(f'#!/bin/bash\nbash "{world.launcher}" steer "{PROGRAM}" --file "{body}"\n',
                      encoding="utf-8")
    elapsed = world.dirs["desk_wakes_dir"] / "W2C001-elapsed.sh"
    elapsed.with_suffix(".txt").write_text("A historical wake must not fire again.", encoding="utf-8")
    elapsed.write_text(f'#!/bin/bash\nbash "{world.launcher}" steer "{PROGRAM}" '
                       f'--file "{elapsed.with_suffix(".txt")}"\n', encoding="utf-8")
    future = {
        "unit": f"desk-wake-{stem}.timer", "active": "active", "sub": "waiting",
        "enabled": True, "paused": True, "next_elapse": T0 + 3600,
        "on_calendar": datetime.fromtimestamp(T0 + 3600, timezone.utc).isoformat(),
        "script": str(script), "program": PROGRAM,
    }
    past = {
        "unit": "desk-wake-W2C001-elapsed.timer", "active": "inactive", "sub": "dead",
        "enabled": False, "paused": True, "next_elapse": None, "last_elapse": T0 - 86400,
        "script": str(elapsed), "program": PROGRAM,
    }
    world.units.scopes["user"]["timers"] = [future, past]
    with world.store.write("sb") as tx:
        for at, text, held, taken, source in (
            (T0 - 80, "The oldest untaken note.", 0, None, "source-a"),
            (T0 - 70, "A held untaken note.", 1, None, "source-b"),
            (T0 - 70, "An unkeyed untaken note.", 0, None, None),
            (T0 - 60, "An already taken note.", 0, "old-delivery", "source-taken"),
        ):
            tx.execute("INSERT INTO sb_digest(program,at,text,held,taken_key,source_key)"
                       " VALUES (?,?,?,?,?,?)", (PROGRAM, at, text, held, taken, source))
    ledger = {
        "version": 1,
        "entries": {
            "job-found-a": {"at": int((T0 - 50) * 1000), "noted": int((T0 - 40) * 1000),
                            "cause": "lost_shell", "session": SESSIONS["opencode"],
                            "status": "found", "wake": "msg_fixture"},
            "job-found-b": {"at": int((T0 - 49) * 1000), "noted": int((T0 - 40) * 1000),
                            "cause": "lost_shell", "session": SESSIONS["opencode"],
                            "status": "found", "wake": "msg_fixture"},
            "job-uncertain": {"at": int((T0 - 30) * 1000), "noted": int((T0 - 20) * 1000),
                              "cause": "lost_job", "session": SESSIONS["opencode"],
                              "status": "pending", "wake": "msg_uncertain"},
            "job-woken": {"at": T0 - 100, "noted": T0 - 90, "cause": "lost_job",
                          "session": SESSIONS["opencode"], "status": "woken", "wake": "msg_finished"},
        },
        "wakes": {
            "msg_fixture": {"text": "The real pending Strand notice body, not an invented summary.",
                            "sent": False, "status": "pending", "session": SESSIONS["opencode"],
                            "keys": ["job-found-a", "job-found-b"]},
            "msg_uncertain": {"text": "A notice that may already have reached OpenCode.",
                              "sent": T0 - 20, "status": "pending", "session": SESSIONS["opencode"],
                              "keys": ["job-uncertain"]},
            "msg_finished": {"text": "This notice was already delivered.", "sent": T0 - 90,
                             "status": "delivered", "session": SESSIONS["opencode"], "keys": ["job-woken"]},
        },
    }
    write_json(world.dirs["strands_dir"] / "ledger.json", ledger)
    last = world.dirs["strands_dir"] / "last.json"
    last.write_bytes(b'{"detector": "Keep this exact report"}\n')
    return dict(desk=desk, future=future, elapsed=past, ledger=ledger,
                last_bytes=last.read_bytes(), last_mtime=last.stat().st_mtime_ns)


def committed_timer_disabler(world, disabled):
    def disable(unit):
        assert not world.store.db.in_transaction, "A1: disabling a timer is strictly post-commit"
        with Store.reader(world.store.path) as observer:
            assert flip_pair(observer) == (1, "live"), "A second connection must see the committed live pair"
            assert not (RETIRED & tables(observer))
        disabled.append(unit)
    return disable


@contextmanager
def record_lock_order(monkeypatch, world):
    """Observe real flock and SQLite acquisition; do not replace either lock."""
    names, events = {}, []
    original_open, original_io_open = builtins.open, io.open
    original_flock = fcntl.flock
    lock_paths = {str(world.dirs["strands_dir"] / "ledger.lock"): "strand lock",
                  str(world.dirs["inbox_dir"] / "lock"): "inbox lock"}

    def opening(function):
        def opened(path, *args, **kwargs):
            handle = function(path, *args, **kwargs)
            if not isinstance(path, int) and os.fsdecode(path) in lock_paths:
                names[handle.fileno()] = lock_paths[os.fsdecode(path)]
            return handle
        return opened

    def flock(fd, operation):
        number = fd if isinstance(fd, int) else fd.fileno()
        result = original_flock(fd, operation)
        if operation & fcntl.LOCK_EX and number in names:
            events.append(names[number])
        return result

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "open", opening(original_open))
        patch.setattr(io, "open", opening(original_io_open))
        patch.setattr(fcntl, "flock", flock)
        world.store.db.set_trace_callback(
            lambda sql: events.append("SQLite writer") if sql.upper().startswith("BEGIN IMMEDIATE") else None
        )
        try:
            yield events
        finally:
            world.store.db.set_trace_callback(None)


def test_desk_deliveries_partition_mapping_and_fk_clean_drop(tmp_path, monkeypatch):
    with cutover_world(tmp_path, monkeypatch) as world:
        cases = (
            ("delivered", dict(state="delivered", bound=True), "delivered", 0, "queued"),
            ("queued", dict(state="queued", bound=True), "delivered", 0, "queued"),
            ("logged", dict(state="logged", bound=True), "delivered", 0, "logged"),
            ("superseded", dict(state="superseded"), "withdrawn", 0, "superseded"),
            ("pending", dict(state="pending"), "pending", 0, "pending"),
            ("failed-unsent", dict(state="failed"), "pending", 0, "pending"),
            ("invalid", dict(state="pending", valid=False), "withdrawn", 0, "superseded"),
            ("dispatched", dict(state="dispatched", bound=True), "uncertain", 0, "uncertain"),
            ("claimed", dict(state="claimed", bound=True), "uncertain", 0, "uncertain"),
            ("uncertain", dict(state="uncertain", bound=True), "uncertain", 0, "uncertain"),
            ("failed-bound", dict(state="failed", bound=True), "uncertain", 0, "uncertain"),
            ("failed-session", dict(state="failed", session=SESSIONS["opencode"]), "uncertain", 0, "uncertain"),
            ("legacy-bound", dict(state="pending", legacy=1, bound=True), "uncertain", 1, "uncertain"),
            ("legacy-unbound", dict(state="failed", legacy=1), "held", 1, "held"),
            ("resolved-confirmed", dict(state="resolved_legacy", legacy=1, bound=True,
                                        receipt={"confirmed": True, "state": "delivered"}),
             "delivered", 1, "queued"),
            ("resolved-withdrawn", dict(state="resolved_legacy", legacy=1,
                                        receipt={"confirmed": False, "state": "withdrawn"}),
             "withdrawn", 1, "superseded"),
        )
        seeded = [(seed_delivery(world.store, label, **options), expected, legacy, projected)
                  for label, options, expected, legacy, projected in cases]
        notice = seed_delivery(world.store, "notice", state="pending", kind="card_notice")
        old_keys = rows(world.store, "SELECT ruling_id,delivery_key FROM desk_rulings ORDER BY ruling_id")
        api = cutover_api()
        import engine.desk as desk_api
        assert callable(desk_api.message_key) and callable(desk_api.delivery_valid)
        assert callable(desk_api.project_delivery_state) and callable(desk_api.mirror_mail)
        result = data(api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world)))
        imported = {row["key"]: row for row in message_rows(world.store)}
        assert len(imported) == len(seeded) + 1
        for old, expected, legacy, projected in seeded:
            message = imported[desk_api.message_key(old.key)]
            assert (message["state"], message["legacy"]) == (expected, legacy), old.key
            assert (message["kind"], message["about"], message["sender"], message["authority"]) == (
                "ruling", old.ruling, "desk", "desk",
            )
            assert message["created_at"] == old.created
            assert message["wake_landed"] == message["no_redirect"] == 0
            assert message["recipient"] == f"session:{SESSIONS['opencode']}"
            assert message["program"] == PROGRAM and message["when"] == "now"
            if expected == "delivered":
                assert message["consumed_state"] == "unknown", "Old delivery is not proof of consumption"
                assert message["native_message_id"] == old.native_id
                assert message["delivered_to"] == old.session and message["delivered_at"] == old.settled
            attempts = rows(world.store, "SELECT * FROM msg_attempts WHERE message=? ORDER BY n", (message["id"],))
            if expected == "uncertain" and old.native_id:
                assert len(attempts) == 1 and attempts[0]["state"] == "uncertain"
                assert attempts[0]["native_message_id"] == old.native_id
                assert attempts[0]["session"] == old.session and attempts[0]["write_started_at"] is not None
            if old.key.endswith("legacy-unbound"):
                assert message["why"] == "legacy" and not attempts
            if old.key.endswith("invalid"):
                assert message["why"] == "invalid"
            if old.key.endswith("superseded"):
                assert message["why"] == "superseded"
            mirrored = rows(world.store, "SELECT delivery_state FROM desk_rulings WHERE ruling_id=?",
                            (old.ruling,))[0]["delivery_state"]
            assert mirrored == projected
            assert desk_api.project_delivery_state(message, attempts[-1] if attempts else None) == projected
        assert imported[f"desk:{notice.key}"]["about"] == f"run:{notice.run}"
        assert imported[f"desk:{notice.key}"]["kind"] == "notice"
        assert rows(world.store, "SELECT ruling_id,delivery_key FROM desk_rulings ORDER BY ruling_id") == old_keys
        assert rows(world.store, "SELECT * FROM desk_seq_log")
        assert result["tables_dropped"] == sorted(RETIRED) and foreign_keys(world.store) == []
        assert not (RETIRED & tables(world.store))

        # Legacy bound OpenCode uncertainty stays look-only, even though the
        # adapter supports once-per-id. An absent receipt is not permission.
        from test_w2a_worker_crash import Facts
        from test_w2b_mail_gate_lock_order import PreparedEndpoint
        native = PreparedEndpoint(world.store)
        mail = Mail(world.store, world.seats, meta=Facts("opencode", sid=SESSIONS["opencode"]),
                    door=native, clock=world.clock, desk_mirror=desk_api.mirror_mail)
        worker = MailWorker(world.store, "opencode", mail=mail, door=native, clock=world.clock)
        legacy_message = imported["desk:delivery:legacy-bound"]
        attempt = rows(world.store, "SELECT * FROM msg_attempts WHERE message=?", (legacy_message["id"],))[0]
        worker.look(attempt)
        assert native.calls == []
        assert rows(world.store, "SELECT state,legacy FROM msg_messages WHERE id=?", (legacy_message["id"],))[0] == {
            "state": "uncertain", "legacy": 1,
        }


def test_asks_import_preserves_msg_records_without_workflowy_mutation(tmp_path, monkeypatch):
    with cutover_world(tmp_path, monkeypatch) as world:
        parent = "11111111-2222-4333-8444-555555555555"
        records = {"qa": "[ap:W2CQA1]", "qa_pointer": "22222222-2222-4333-8444-555555555555",
                   "asker_pointer": "[ap:W2CP01]"}
        write_json(world.dirs["ask_dir"] / "one.json", {
            "mid": "msg_ask_one", "sid": SESSIONS["claude"], "question": "An unanswered historical question.",
            "sent_at": T0 - 20, "state": "delivered", "parent": parent, **records,
        })
        second = world.dirs["ask_dir"] / "two.json"
        write_json(second, {"mid": "msg_ask_two", "sid": SESSIONS["opencode"], "question": ""})
        os.utime(second, (T0 - 10, T0 - 10))
        for name, evidence in (("answer", {"answer": "An explicit answer"}),
                               ("answered", {"answered": True}), ("done", {"state": "done"}),
                               ("closed", {"state": "closed"}), ("state", {"state": "answered"})):
            write_json(world.dirs["ask_dir"] / f"answered-{name}.json",
                       {"mid": f"msg_answered_{name}", "sid": SESSIONS["claude"], **evidence})
        malformed = world.dirs["ask_dir"] / "malformed.json"
        malformed.write_text("{ This is not JSON", encoding="utf-8")
        api = cutover_api()
        no_workflowy(monkeypatch)
        before = snapshot(world.store)
        with pytest.raises(importlib.import_module("engine.msg").CutoverBlocked) as error:
            api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world))
        assert str(malformed) in str(error.value)
        assert snapshot(world.store) == before and not world.timers_disabled
        malformed.unlink()
        result = data(api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world)))
        messages = message_rows(world.store)
        assert {row["key"] for row in messages} == {"legacy:ask:msg_ask_one", "legacy:ask:msg_ask_two"}
        assert result["cohorts"]["asks"]["skipped_answered"] == 5
        for row in messages:
            assert (row["kind"], row["when"], row["state"], row["legacy"]) == ("ask", "now", "delivered", 1)
            assert row["answered_by"] is row["answered_at"] is None
            assert row["consumed_state"] == "unknown"
            assert (row["sender"], row["authority"], row["sender_actor"], row["sender_class"], row["author_kind"]) == (
                "system", "conductor", "unknown_legacy", "agent", "unknown_legacy",
            )
            assert row["delivered_to"] in SESSIONS.values()
        first = next(row for row in messages if row["native_message_id"] == "msg_ask_one")
        kept = rows(world.store, "SELECT * FROM msg_records WHERE message_id=?", (first["id"],))
        assert {row["role"] for row in kept} == set(records)
        for row in kept:
            assert records[row["role"]] in (row["node_uuid"], row["node_ap"])
        assert first["body"] == "An unanswered historical question."
        assert first["created_at"] == first["delivered_at"] == T0 - 20
        other = next(row for row in messages if row["native_message_id"] == "msg_ask_two")
        assert other["created_at"] == other["delivered_at"] == T0 - 10 and other["body"] == ""


def test_import_all_five_cohorts_idempotent_and_flip_live(tmp_path, monkeypatch):
    with cutover_world(tmp_path, monkeypatch) as world:
        source = seed_five_cohorts(world)
        api = cutover_api()
        no_workflowy(monkeypatch)
        disabled = []
        kwargs = {**flip_kwargs(api, world), "timer_disabler": committed_timer_disabler(world, disabled)}
        before, changes = snapshot(world.store), world.store.db.total_changes
        dry = data(api.import_and_flip(world.store, dry_run=True, **kwargs))
        assert dry["dry_run"] is True and dry["timers_to_disable"] == [source["future"]["unit"]]
        assert dry["timers_disabled"] == dry["tables_dropped"] == [] and disabled == []
        assert snapshot(world.store) == before and world.store.db.total_changes == changes

        # A2/F-10: validate every pending wake reference before any cohort write.
        ledger_path = world.dirs["strands_dir"] / "ledger.json"
        exception = importlib.import_module("engine.msg").CutoverBlocked
        for fault in ("missing wake", "missing wake object", "malformed JSON"):
            ledger = deepcopy(source["ledger"])
            if fault == "missing wake":
                del ledger["entries"]["job-found-a"]["wake"]
            elif fault == "missing wake object":
                del ledger["wakes"]["msg_fixture"]
            if fault == "malformed JSON":
                ledger_path.write_text("{ Bad Strand JSON", encoding="utf-8")
            else:
                write_json(ledger_path, ledger)
            with pytest.raises(exception):
                api.import_and_flip(world.store, dry_run=False, **kwargs)
            assert snapshot(world.store) == before and disabled == [], fault
            assert flip_pair(world.store) == (0, "pre_cutover"), fault
        write_json(ledger_path, source["ledger"])
        transactions = []
        original_write = world.store.write

        @contextmanager
        def observe_write(module):
            with original_write(module) as tx:
                if tx.modules == frozenset({"strand", "msg"}):
                    transactions.append(tx.modules)
                yield tx

        with monkeypatch.context() as patch:
            patch.setattr(world.store, "write", observe_write)
            # No hidden early systemctl calls are permitted in cohort import.
            run, popen = subprocess.run, subprocess.Popen

            def external(function):
                def call(argv, *args, **options):
                    assert "systemctl" not in " ".join(map(str, argv)), "A1: use post-commit timer_disabler only"
                    return function(argv, *args, **options)
                return call

            patch.setattr(subprocess, "run", external(run))
            patch.setattr(subprocess, "Popen", external(popen))
            with record_lock_order(patch, world) as locks:
                result = data(api.import_and_flip(world.store, dry_run=False, **kwargs))
        assert locks[:3] == ["strand lock", "inbox lock", "SQLite writer"], locks
        assert transactions, "Cohort 5 must use a declared Strand and Mail outbox transaction"
        assert result["timers_to_disable"] == result["timers_disabled"] == disabled == [source["future"]["unit"]]
        assert result["phase"] == "live" and not result["already_live"]
        assert result["tables_dropped"] == sorted(RETIRED)
        assert flip_pair(world.store) == (1, "live")
        world.mail.require_live()
        assert not (RETIRED & tables(world.store)) and foreign_keys(world.store) == []
        messages = {row["key"]: row for row in message_rows(world.store)}
        assert len(messages) == 8  # Desk + ask + future wake + three digest lines + two grouped Strand notices.
        wake = messages["legacy:desk-wake:W2C001-future"]
        assert (wake["kind"], wake["state"], wake["when"], wake["legacy"]) == ("wake", "pending", "now", 0)
        assert wake["not_before"] == wake["due_at"] == T0 + 3600
        assert not any("elapsed" in key or "source-taken" in key for key in messages)
        assert result["cohorts"]["desk_wakes"]["already_elapsed"]
        digest = [row for row in messages.values() if row["key"].startswith("legacy:digest:")]
        assert [row["body"] for row in digest] == [
            "The oldest untaken note.", "A held untaken note.", "An unkeyed untaken note.",
        ]
        assert all((row["kind"], row["when"], row["state"], row["recipient"], row["program"]) ==
                   ("note", "with_next", "pending", f"program:{PROGRAM}", PROGRAM) for row in digest)
        assert digest[1]["why"] == "held"
        pending = messages[f"legacy:strand:{SESSIONS['opencode']}:msg_fixture"]
        assert pending["native_message_id"] == "msg_fixture"
        assert pending["body"] == source["ledger"]["wakes"]["msg_fixture"]["text"]
        assert (pending["state"], pending["legacy"], pending["no_redirect"]) == ("pending", 0, 1)
        uncertain = messages[f"legacy:strand:{SESSIONS['opencode']}:msg_uncertain"]
        assert (uncertain["state"], uncertain["legacy"], uncertain["native_message_id"]) == (
            "uncertain", 1, "msg_uncertain",
        )
        attempt = rows(world.store, "SELECT * FROM msg_attempts WHERE message=?", (uncertain["id"],))[0]
        assert (attempt["adapter"], attempt["native_message_id"], attempt["state"], attempt["write_started_at"]) == (
            "opencode", "msg_uncertain", "uncertain", T0 - 20,
        )
        losses = {row["job"]: row for row in rows(world.store, "SELECT * FROM strand_losses ORDER BY job")}
        assert set(losses) == set(source["ledger"]["entries"])
        assert losses["job-found-a"]["lost_at"] == T0 - 50
        assert losses["job-found-a"]["noted_at"] == T0 - 40
        assert losses["job-found-a"]["message"] == losses["job-found-b"]["message"] == pending["id"]
        assert losses["job-woken"]["message"] is None and losses["job-woken"]["status"] == "woken"
        assert not any(row["native_message_id"] == "msg_finished" for row in messages.values())
        last = world.dirs["strands_dir"] / "last.json"
        assert last.read_bytes() == source["last_bytes"] and last.stat().st_mtime_ns == source["last_mtime"]
        assert not ledger_path.exists()
        counters = {row["key"]: row for row in rows(world.store, "SELECT * FROM msg_counters")}
        assert counters["cutover_phase"]["value"] == 4 and counters["cutover_phase"]["text_value"] == "live"
        assert counters["cutover_run_id"]["text_value"] == result["cutover_run_id"]
        assert counters["cutover_census_sha256"]["text_value"] == result["census_sha256"]
        before, changes = snapshot(world.store), world.store.db.total_changes
        repeated = data(api.import_and_flip(world.store, dry_run=False, **kwargs))
        assert repeated["already_live"] is True and snapshot(world.store) == before
        assert world.store.db.total_changes == changes


def test_cutover_import_crash_retry_idempotent_zero_blind_resend(tmp_path, monkeypatch):
    with cutover_world(tmp_path, monkeypatch) as world:
        source = seed_five_cohorts(world)
        api = cutover_api()
        disabled = []
        kwargs = {**flip_kwargs(api, world), "timer_disabler": committed_timer_disabler(world, disabled)}
        original = world.store._run
        reached = []

        def interrupted_drop(sql, args=()):
            words = sql.upper().replace('"', "").split()
            if words[:2] == ["DROP", "TABLE"] and any(
                re.search(rf"\b{table}\b", sql, re.IGNORECASE) for table in RETIRED
            ):
                reached.append(True)
                raise InterruptedCutover("F-2 and F-14: cohorts reached, final drop and flip not committed")
            return original(sql, args)

        with monkeypatch.context() as patch:
            patch.setattr(world.store, "_run", interrupted_drop)
            with pytest.raises(InterruptedCutover):
                api.import_and_flip(world.store, dry_run=False, **kwargs)
        assert reached and disabled == []
        assert flip_pair(world.store) == (0, "pre_cutover") and RETIRED <= tables(world.store)
        partial = {row["key"]: row for row in message_rows(world.store)}
        # A single larger atomic transaction may roll all cohort rows back.
        # Durable partial imports, when present, must retain their ids on retry.
        result = data(api.import_and_flip(world.store, dry_run=False, **kwargs))
        complete = {row["key"]: row for row in message_rows(world.store)}
        assert len(complete) == 8 and all(complete[key]["id"] == row["id"] for key, row in partial.items())
        assert disabled == result["timers_disabled"] == [source["future"]["unit"]]
        before = snapshot(world.store)
        assert data(api.import_and_flip(world.store, dry_run=False, **kwargs))["already_live"] is True
        assert snapshot(world.store) == before

    # F-3 uses a real foreign-key violation, so drop and live flip must roll back
    # together rather than merely catching an injected Python exception.
    with cutover_world(tmp_path, monkeypatch, "fk-fault") as world:
        seed_five_cohorts(world)
        world.store.schema("msg.cutover_fault", (
            "CREATE TABLE msg_cutover_fault(parent INTEGER REFERENCES seats_deliveries(id))",
        ))
        with world.store.write("seats") as tx:
            tx.execute("INSERT INTO seats_deliveries(key,address,class,text,created_at,state)"
                       " VALUES ('old','role:primary','record','Old history',?,'delivered')", (T0,))
        with world.store.write("msg") as tx:
            tx.execute("INSERT INTO msg_cutover_fault VALUES (1)")
        with pytest.raises(StoreError, match="foreign.key|foreign_key"):
            api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world))
        assert flip_pair(world.store) == (0, "pre_cutover") and RETIRED <= tables(world.store)
        assert not world.timers_disabled

    # F-4: interruption in the first post-commit action is not a reason to
    # duplicate SQLite imports. The retry still finishes external retirement.
    with cutover_world(tmp_path, monkeypatch, "post-commit-fault") as world:
        source = seed_five_cohorts(world)
        disabled = []
        kwargs = flip_kwargs(api, world)

        def crash_after_commit(unit):
            committed_timer_disabler(world, [])(unit)
            raise InterruptedCutover("F-4: interrupted after the live transaction committed")

        with pytest.raises(InterruptedCutover):
            api.import_and_flip(world.store, dry_run=False, **{**kwargs, "timer_disabler": crash_after_commit})
        assert flip_pair(world.store) == (1, "live") and not (RETIRED & tables(world.store))
        before, changes = snapshot(world.store), world.store.db.total_changes
        result = data(api.import_and_flip(world.store, dry_run=False, **{
            **kwargs, "timer_disabler": committed_timer_disabler(world, disabled),
        }))
        assert result["already_live"] is True and disabled == [source["future"]["unit"]]
        assert snapshot(world.store) == before and world.store.db.total_changes == changes
        assert not (world.dirs["strands_dir"] / "ledger.json").exists()


def test_engine_once_f6_rows_never_bulk_resent(tmp_path, monkeypatch):
    with cutover_world(tmp_path, monkeypatch) as world:
        for number in range(10):
            with world.store.once(f"historical-message:{number}") as act:
                act.intend({"session": SESSIONS["opencode"], "message_id": f"msg_old_{number}",
                            "text": "A stored pending transport outcome is not a Mail obligation."},
                           owner_module="msg", intent_kind="send", target_key=f"historical-message:{number}")
                act.done("pending", {"native_state": "pending"})
        before = rows(world.store, "SELECT * FROM engine_once ORDER BY key")
        api = cutover_api()
        result = data(api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world)))
        assert message_rows(world.store) == []
        assert rows(world.store, "SELECT * FROM engine_once ORDER BY key") == before
        assert "engine_once_preserved" in result["cohorts"]
        assert flip_pair(world.store) == (1, "live")


def invoke(call):
    try:
        return call()
    except SystemExit as error:
        return error.code


def test_oc_room_mail_census_import_and_status_cli(tmp_path, monkeypatch, capsys):
    import oc_room

    with cutover_world(tmp_path, monkeypatch) as world:
        # This first call reports a missing CLI verb at the unchanged base,
        # independently of the lazy missing-cutover assertions in other tests.
        code = invoke(lambda: oc_room.main(["mail-cutover-status", "--json"]))
        output = capsys.readouterr().out
        assert code == 0, f"W2-C P2 must add the mail-cutover-status CLI verb: {output}"
        api = cutover_api()
        originals = {name: getattr(api, name) for name in ("run_cutover_census", "import_and_flip")}

        def inject(name):
            def call(store, **kwargs):
                supplied = census_kwargs(world)
                if name == "import_and_flip":
                    supplied.update(world.dirs)
                    supplied["timer_disabler"] = world.timers_disabled.append
                supplied.update(kwargs)
                return originals[name](store, **supplied)
            return call

        # The real CLI parser, reader/command Store selection, Room, cutover
        # functions and error handling all run. Only OS observation is injected.
        for name in originals:
            wrapped = inject(name)
            monkeypatch.setattr(api, name, wrapped)
            if getattr(oc_room, name, None) is originals[name]:
                monkeypatch.setattr(oc_room, name, wrapped)
        flags = ["--target-commit", TARGET, "--opencode-proof-file", world.proof["receipt"],
                 "--guard-receipt-file", world.guard["receipt"]]
        assert invoke(lambda: oc_room.main(["mail-census", "--json"])) == 0
        assert data(json.loads(capsys.readouterr().out)).get("ok") is True
        before = snapshot(world.store)
        assert invoke(lambda: oc_room.main(["mail-import-cutover", "--json", *flags])) == 0
        assert "dry_run" in capsys.readouterr().out and snapshot(world.store) == before
        out_file = world.state / "cli-import-dryrun.json"
        assert invoke(lambda: oc_room.main(
            ["mail-import-cutover", "--dry-run", "--out", str(out_file), "--json", *flags]
        )) == 0
        capsys.readouterr()
        assert out_file.exists() and json.loads(out_file.read_text(encoding="utf-8"))
        assert snapshot(world.store) == before

        # F-13: a real producer invoked before the commit cannot queue a row.
        body = world.state / "message.txt"
        body.write_text("A sender invoked before the flip.", encoding="utf-8")
        assert invoke(lambda: oc_room.main(["send", "--to", f"session:{SESSIONS['claude']}",
                                           "--kind", "steer", "--file", str(body), "--json"])) == 75
        capsys.readouterr()
        assert not message_rows(world.store)
        assert invoke(lambda: oc_room.main(["mail-import-cutover", "--apply", "--json",
                                           "--target-commit", TARGET])) == 4
        assert "cutover_blocked" in capsys.readouterr().out
        assert snapshot(world.store) == before
        assert invoke(lambda: oc_room.main(["mail-import-cutover", "--apply", "--json", *flags])) == 0
        assert "live" in capsys.readouterr().out and flip_pair(world.store) == (1, "live")
        assert invoke(lambda: oc_room.main(["mail-cutover-status"])) == 0
        text = capsys.readouterr().out.strip().splitlines()
        assert 3 <= len(text) <= 8, text
        assert invoke(lambda: oc_room.main(["mail-import-cutover", "--dry-run", "--apply", "--json"])) == 2
        capsys.readouterr()
        args = oc_room.parser().parse_args(["resolve", f"session:{SESSIONS['claude']}", "--fresh"])
        assert args.verb == "resolve" and args.fresh is True
        # WO-5's address resolution still reaches the real Room, not the mail
        # mutation namespace. The native inventory is an injected Meta fact.
        from test_w2a_worker_crash import Facts
        room = room_for_cli(world, Facts("claude", sid=SESSIONS["claude"], store=world.store))
        answer = oc_room.dispatch(room, args)
        assert answer["data"]["canonical"] == f"session:{SESSIONS['claude']}"


def room_for_cli(world, facts):
    from engine.room import Room
    return Room.over(world.store, meta=facts, seats=world.seats, clock=world.clock)
