"""W4-B Chain 1 r1 regression coverage: WO-1, WO-2, WO-3, WO-4, WO-5, WO-7 and WO-8.

These tests ride the inert fixtures that the immutable W4-B acceptance files already own (``isolated``,
``legacy_inputs``, ``records``, ``snapshot``); they never fabricate a production module, never open the live
Manager Library or engine store, and every store lives under the runner's ext4 ``tmp_path``.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from engine.store import Store
import test_w4b_prog_schema_migrate as support
from test_w4b_prog_schema_migrate import isolated
import test_w4b_program_cards_wait as wait_support


P, Q, CORE, OTHER, T = support.P, support.Q, support.CORE, "OTHER1", support.T
SUFFIX = ".pre-w4b-migrated"


def _has_bytes(value) -> bool:
    if isinstance(value, bytes):
        return True
    if isinstance(value, dict):
        return any(_has_bytes(key) or _has_bytes(item) for key, item in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_bytes(item) for item in value)
    return False


def _migrator():
    return support.require_module("engine.prog.migrate", "W4-B Chain 1 r1 is missing engine.prog.migrate")


def test_wo1_room_prog_migrate_dry_run_json_with_populated_stores(isolated, capsys):
    """WO-1: the CLI dry run is 100% JSON-serializable, writes nothing and keeps archival byte-exact."""
    module = support.prog()
    migrator = _migrator()
    import oc_room
    card, history, queue = support.legacy_inputs(isolated)
    source_bytes = {path: path.read_bytes() for path in (isolated.cards / f"{CORE}.json", isolated.seals,
                                                        isolated.queue)}
    with Store.open(isolated.path) as store:
        module.ensure(store)
        before = support.snapshot(store)
        capsys.readouterr()
        assert oc_room.main(["prog", "migrate", "--dry-run", "--json"]) == 0
        lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
        assert lines, "the dry run printed no JSON envelope"
        answer = json.loads(lines[-1])
        assert answer["ok"] is True and answer["error"] is None, answer
        data = answer["data"]
        assert data["ok"] is True and data["dry_run"] is True
        assert data["cards"] == 1 and data["card_cores"] == [CORE]
        assert data["seals"] == 1 and data["seals_exists"] is True
        assert data["queue"] == 2 and data["queue_exists"] is True
        assert data["corrupt"] == 0
        assert support.snapshot(store) == before, "the dry run must perform zero SQLite writes"
        assert not module.ProgRecords.is_migrated(store)
        plan = migrator.plan_migration(store, isolated.settings)
        assert "payload_b64" in plan["cards"][CORE]
        assert not _has_bytes(plan), "plan_migration carries zero raw bytes"
        assert isinstance(json.dumps(plan), str)
        migrator.apply_migration(store, isolated.settings, plan=plan)
        assert module.ProgRecords.is_migrated(store)
        for path, content in source_bytes.items():
            assert Path(str(path) + SUFFIX).read_bytes() == content, f"{path.name} was not archived byte-exactly"
        assert not isolated.seals.exists() and not isolated.queue.exists()


def test_wo2_queue_mutate_rebinds_replaced_entries_and_rejects_invalid(isolated):
    """WO-2: a callback-replaced entries list reconciles (delete + event); an invalid one writes nothing."""
    module = support.prog()
    with support.records(isolated) as (store, owner, mail):
        support.seed_queue(owner, support.queue_entry(number=1), support.queue_entry(number=2),
                           support.queue_entry(number=3, state="done"))
        original = module.ProgRecords.seal_queue_status(store)["entries"]
        gone = original[0]["id"]
        kept = [entry["id"] for entry in original[1:]]

        def dismiss(data):
            data["entries"] = [entry for entry in data["entries"] if entry["id"] != gone]
            return True

        assert owner.queue_mutate(dismiss) is True
        remaining = module.ProgRecords.seal_queue_status(store)["entries"]
        assert [entry["id"] for entry in remaining] == kept
        rows = {row["id"] for row in store.read("SELECT id FROM prog_records WHERE kind = 'seal_request'")}
        assert gone not in rows and rows == set(kept)
        events = store.read("SELECT program FROM engine_events WHERE kind = 'prog.seal_request_changed'")
        assert any(row["program"] == f"[ap:{CORE}]" for row in events), "the deleted row's program was not announced"

        before = support.snapshot(store)
        for invalid in ("bad", [123]):
            def replace(data, value=invalid):
                data["entries"] = value
                return True

            with pytest.raises(module.ProgInvalidRecord):
                owner.queue_mutate(replace)
            assert support.snapshot(store) == before, "an invalid replacement must roll back wholly"


def test_wo3_migrate_preserves_absent_resumed_how_and_upgrades(isolated):
    """WO-3: legacy pre-U04 cards keep an absent resumed_how through import, parity, rules and upgrade."""
    module = support.prog()
    migrator = _migrator()
    from engine.meta import rules
    isolated.cards.mkdir(parents=True, exist_ok=True)
    halted = {"state": "halted", "at": 50.0, "text": "A halted legacy Result"}
    absent = dict(schemaVersion=1, core=CORE, root=P, result=halted, resumed_at=60.0)
    explicit_null = dict(schemaVersion=1, core=OTHER, root=Q, result=halted, resumed_at=60.0, resumed_how=None)
    (isolated.cards / f"{CORE}.json").write_text(json.dumps(absent), encoding="utf-8")
    (isolated.cards / f"{OTHER}.json").write_text(json.dumps(explicit_null), encoding="utf-8")
    with Store.open(isolated.path) as store:
        module.ensure(store)
        migrator.apply_migration(store, isolated.settings)
        assert module.ProgRecords.card_locals(store, P) == {"resumed_at": 60.0}
        assert module.ProgRecords.card_locals(store, Q) == {"resumed_at": 60.0}
        row = module.ProgRecords.get(store, P, "resume", "current")
        assert row.subkind is None and row.ending is None and row.body == {"resumed_at": 60.0}
        parity = migrator.verify_parity(store, isolated.settings)
        assert parity["ok"] is True, parity
        reading = rules.program_records(None, absent, [], {}, core=CORE, read_at=T)
        assert reading["waits"]["coverage"]["sources"]["card"] == "unknown"
        assert rules.PRE_U04_RESUME in json.dumps(reading["waits"]["coverage"])
        upgraded = module.ProgRecords(store, clock=lambda: T).record_resume(P, at=60.0, how="accepted")
        assert upgraded.body == {"resumed_at": 60.0, "resumed_how": "accepted"}


def test_wo4_room_holds_standing_empty_and_bound_w4a_tenure():
    """WO-4: standing holds decode W4-A rows; an empty table refuses without TypeError; program rows never leak."""
    from engine.meta import Meta, index
    from engine.room import Room
    from engine.seats import tenures

    store = Store.memory()
    index.ensure(store)
    tenures.ensure(store)
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T), clock=lambda: T)
    holder, successor = "cc-wo4-holder0001", "cc-wo4-holder0002"
    empty = room.holds("role:primary", session=holder, index_only=True)
    assert empty["data"]["ok"] is False and empty["data"]["ended_reason"] == "unheld", empty

    tenures.bind(store, room.seats.roles, scope="", role="primary", to=holder,
                 title="Manager-Session-400", now=T)
    current = room.holds("role:primary", session=holder, index_only=True)
    assert current["data"]["ok"] is True and current["data"]["holder_session"] == holder, current
    assert room.holds("role:primary", session=successor, index_only=True)["data"]["ended_reason"] == "not_holder"

    tenures.hand_over(store, room.seats.roles, "primary", to=successor, title="Manager-Session-401", now=T + 1)
    retired = room.holds("role:primary", session=holder, index_only=True)["data"]
    assert retired["ok"] is False and retired["ended_reason"] == "handover", retired
    assert room.holds("role:primary", session=successor, index_only=True)["data"]["ok"] is True

    tenures.bind(store, room.seats.roles, scope=f"program:{P}", role="conductor", to=successor,
                 title="Conductor -001", now=T + 2)
    standing = room._standing(session=successor)
    assert standing and all(row["scope"] == "" for row in standing), "a program tenure polluted the standing read"
    assert room.holds("role:primary", session=successor, index_only=True)["data"]["ok"] is True


def _closed_worker(store, mail, runtime):
    from engine.msg import MailWorker, WorkerWitness
    from engine.seats import Seats, load
    door = wait_support.Door(store)
    facts = wait_support.Facts(store)

    def session(sid, **kwargs):
        reading = wait_support.Facts.session(facts, sid, **kwargs)
        reading.lifecycle_state = "closed"
        return reading

    facts.session = session
    seats = Seats(store, load(), door=door)
    mail.seats, mail.meta, mail.door = seats, facts, door
    worker = MailWorker(store, runtime, door=door, mail=mail, clock=lambda: T + 1000,
                        witness=WorkerWitness("w4b-c1-boot", 123, 456, "w4b-c1-worker"))
    return worker, door


def test_wo5_mail_worker_blocks_unmigrated_wait_wake_before_take_and_resume(isolated):
    """WO-5: an unmigrated store skips wait wakes untouched and refuses delivery before any resume call."""
    module = support.prog()
    with support.records(isolated, migrated=False) as (store, owner, mail):
        worker, _door = _closed_worker(store, mail, "opencode")
        wake = support.send(mail, "wo5-wake", sender="engine", kind="wake", about="wait:sw-wo5abcd",
                            not_before=T, policy_kinds=("wake",))
        steer = support.send(mail, "wo5-steer")
        attempt = worker.take(now=T + 20)
        assert attempt is not None and attempt["message"] == steer["id"], "the non-wait steer was not taken"
        kept = dict(store.read("SELECT * FROM msg_messages WHERE id = ?", (wake["id"],))[0])
        assert kept["state"] == "pending" and kept["waiting_for"] is None
        assert store.read("SELECT COUNT(*) FROM msg_attempts WHERE message = ?", (wake["id"],))[0][0] == 0
        with store.write("msg") as tx:   # one sending attempt per session: retire the steer's own custody row
            tx.execute("DELETE FROM msg_attempts WHERE id = ?", (attempt["id"],))

        for runtime, resume in (("claude", "_resume_claude"), ("antigravity", "_resume_neon")):
            special, _ = _closed_worker(store, mail, runtime)
            calls = []
            setattr(special, resume, lambda attempt, _calls=calls: _calls.append(attempt) or (True, True))
            pending = wait_support.pending_attempt(store, special, wake)
            before = support.snapshot(store)
            with pytest.raises(module.ProgNotMigrated):
                special.deliver(pending, now=T + 10)
            assert calls == [], f"{runtime} resumed a holder before the cutover gate"
            assert support.snapshot(store) == before
            assert store.read("SELECT write_started_at FROM msg_attempts WHERE id = ?",
                              (pending["id"],))[0][0] is None
            with store.write("msg") as tx:   # one sending attempt per session: clear this runtime's probe
                tx.execute("DELETE FROM msg_attempts WHERE id = ?", (pending["id"],))

        source = (Path(__file__).resolve().parent / "engine" / "msg" / "worker.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append(("." * node.level) + (node.module or ""))
        assert not any(name == "engine.prog" or name.endswith(".prog") for name in imports), imports
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        assert "_locked" not in names and "_async_locked" not in names


def test_wo7_interrupted_retire_retry_and_non_vacuous_verify_parity(isolated, monkeypatch):
    """WO-7: a post-commit retirement failure is retried idempotently; parity is non-vacuous both ways."""
    module = support.prog()
    migrator = _migrator()
    card, history, queue = support.legacy_inputs(isolated)
    sources = (isolated.cards / f"{CORE}.json", isolated.seals, isolated.queue)
    source_bytes = {path: path.read_bytes() for path in sources}
    with Store.open(isolated.path) as store:
        module.ensure(store)

        def boom(plan):
            raise OSError("Injected retirement failure")

        with monkeypatch.context() as patch:
            patch.setattr(migrator, "_retire", boom)
            with pytest.raises(OSError, match="Injected retirement failure"):
                support.migration_call(migrator.apply_migration, store, isolated.settings)
        assert module.ProgRecords.is_migrated(store), "the SQLite commit must have landed before retirement"
        assert not list(isolated.root.rglob(f"*{SUFFIX}")), "the injected failure wrote an archive"
        assert all(path.read_bytes() == content for path, content in source_bytes.items())
        red = migrator.verify_parity(store, isolated.settings)
        assert red["ok"] is False and red["errors"], red
        text = " | ".join(red["errors"])
        assert "still holds local sections" in text
        assert "seal ledger" in text and "still exists" in text
        assert "seal queue" in text and "still exists" in text
        assert "card archives missing" in text
        assert "seal archive missing" in text
        assert "seal-queue archive missing" in text

        before = support.snapshot(store)
        retried = support.migration_call(migrator.apply_migration, store, isolated.settings)
        assert retried["already_migrated"] is True
        assert retried["retired"] == {"cards": 1, "seals": 1, "queue": 1}
        assert support.snapshot(store) == before, "the retirement retry must perform zero SQLite writes"
        for path, content in source_bytes.items():
            assert Path(str(path) + SUFFIX).read_bytes() == content
        green = migrator.verify_parity(store, isolated.settings)
        assert green["ok"] is True, green
        assert green["checked"]["cards"] == 1

        archives = {path: Path(str(path) + SUFFIX).read_bytes() for path in sources}
        before = support.snapshot(store)
        clean = support.migration_call(migrator.apply_migration, store, isolated.settings)
        assert clean["retired"] == {"cards": 0, "seals": 0, "queue": 0}
        assert support.snapshot(store) == before
        assert {path: Path(str(path) + SUFFIX).read_bytes() for path in sources} == archives

        partial = isolated.cards / f"{OTHER}.json"
        partial.write_text(json.dumps({"schemaVersion": 1, "core": OTHER, "resumed_at": 60.0}), encoding="utf-8")
        protected = Path(str(partial) + SUFFIX)
        protected.write_bytes(b'{"sentinel": "the original archive"}\n')
        support.migration_call(migrator.apply_migration, store, isolated.settings)
        assert protected.read_bytes() == b'{"sentinel": "the original archive"}\n', "an existing archive was overwritten"
        assert "resumed_at" not in json.loads(partial.read_text(encoding="utf-8"))

        for path in (isolated.cards / f"{CORE}.json", partial):
            Path(str(path) + SUFFIX).unlink()
        missing = migrator.verify_parity(store, isolated.settings)
        assert missing["ok"] is False and any("card archives missing" in error for error in missing["errors"])


def test_wo8_migrated_integer_milestone_deduplicates_on_restatement(isolated):
    """WO-8: an integer milestone at migrates to one float-keyed row that restatement cannot duplicate."""
    module = support.prog()
    migrator = _migrator()
    isolated.cards.mkdir(parents=True, exist_ok=True)
    milestone = {"name": "Accepted", "on": "Unit 1", "at": 10, "record": "[ap:PROOF1]", "by": "Manager",
                 "revision": None}
    card = dict(schemaVersion=1, core=CORE, root=P, milestones=[milestone])
    (isolated.cards / f"{CORE}.json").write_text(json.dumps(card), encoding="utf-8")
    with Store.open(isolated.path) as store:
        module.ensure(store)
        migrator.apply_migration(store, isolated.settings)
        owner = module.ProgRecords(store, clock=lambda: T)
        first = owner.record_milestone(P, name="Accepted", on="Unit 1", at=10.0, record="[ap:PROOF1]",
                                       by="Manager", revision=None)
        second = owner.record_milestone(P, name="Accepted", on="Unit 1", at=10, record="[ap:PROOF1]",
                                        by="Manager", revision=None)
        assert first.id == second.id
        assert len(module.ProgRecords.card_locals(store, P)["milestones"]) == 1
        assert store.read("SELECT COUNT(*) FROM prog_records WHERE kind = 'milestone'")[0][0] == 1
        assert migrator.verify_parity(store, isolated.settings)["ok"] is True
