"""Immutable W4-C rev 2 migration, archival and permanent-question acceptance tests."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import importlib
import json
import os
from pathlib import Path

import pytest

from engine.store import Store
from test_engine_boom import (DAY, EFFORT, MODEL, P, U, U2, blob, boot, claim, cli, key, lab,
                              mappings, publish, questions, room, row, update, values)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def legacy(lab):
    """Today's Cache wire shapes, written directly so no retired API is required later."""
    saved = {}
    for program_uuid, handle in ((U, P), (U2, "[ap:SECOND]")):
        directory = lab.root / program_uuid
        meta = {"program": program_uuid, "handle": handle, "aliases": [handle, program_uuid, "alpha-" + program_uuid[:8]],
                "registry": [], "lastUseAt": lab.clock() - 8 * DAY}
        write_json(directory / "program.json", meta)
        for n, question in enumerate((None, "Which records changed?"), 1):
            identifier = f"{n if program_uuid == U else n + 10:032x}"
            account_key = lab.cache_module.account_key(program_uuid, question, tools=question is not None)
            configuration = {"model": MODEL, "effort": EFFORT, "policy": lab.cache_module.POLICY}
            account = {"status": "ready", "text": f"The whole retained answer for {identifier}.\n",
                       "at": lab.clock() - 9 * DAY, "model": MODEL, "effort": EFFORT,
                       "seconds": 1.5, "usage": {}, "runId": identifier}
            entry = {"program": program_uuid, "mode": "tools" if question else "summary", "hint": question,
                     "configuration": configuration, "account": account, "deltaCount": 0,
                     "lastFullAt": account["at"], "lastUseAt": account["at"],
                     "cut": {"nodes": {"one": {"hash": "fixture"}}},
                     "build": {"runId": identifier}, "coverage": {"status": "complete"}, "isPartial": False}
            run = {"schema_version": 1, "runId": identifier, "program": program_uuid, "target": handle,
                   "key": account_key, "hint": question, "mode": entry["mode"], "configuration": configuration,
                   "kind": "full", "route": "direct", "state": "ready", "localPublished": True,
                   "startedAt": account["at"] - 5, "finishedAt": account["at"],
                   "ownerPid": None, "ownerStart": None, "markers": [], "json": True,
                   "scratch": str(lab.scratch / identifier)}
            write_json(directory / "accounts" / account_key / "entry.json", entry)
            write_json(directory / "runs" / identifier / "run.json", run)
            saved[identifier] = (account_key, entry, run)
        pending_id = f"{20 if program_uuid == U else 21:032x}"
        pending_key = lab.cache_module.account_key(program_uuid, "A pending question.", tools=True)
        pending = {**run, "runId": pending_id, "key": pending_key, "hint": "A pending question.",
                   "state": "publishing", "localPublished": False,
                   "scratch": str(lab.scratch / pending_id), "finishedAt": None,
                   "startedAt": lab.clock() - 30}
        write_json(directory / "runs" / pending_id / "run.json", pending)
        write_json(lab.scratch / pending_id / "generation.json",
                   {"account": {**account, "runId": pending_id, "text": "A generated but unpublished answer."},
                    "bundle": {"program": program_uuid, "text": "The gathered sources.", "cut": entry["cut"],
                               "coverage": {"status": "complete"}}, "packet": None, "base": None})
    sources = {path: path.read_bytes() for path in lab.root.rglob("*.json")}
    sources.update({path: path.read_bytes() for path in lab.scratch.rglob("generation.json")})
    return saved, sources


def migrate_main():
    # Both modules must exist, and main drives the real public CLI, not an invented
    # test hook or an assumed plan_migration signature.
    importlib.import_module("engine.prog.boom_migrate")
    return importlib.import_module("oc_boom").main


def migration(lab, main, *extra):
    return cli(main, ["migrate", "--root", str(lab.root), "--scratch", str(lab.scratch),
                      "--drain", "5", "--json", *extra])


def counts(lab):
    return {name: len(lab.store.read(f"SELECT * FROM {name}"))
            for name in ("prog_boom_programs", "prog_boom_accounts", "prog_boom_runs",
                         "prog_boom_aliases", "prog_boom_operations", "prog_boom_meta")}


def test_boom_migrate_single_tx_idempotent_and_crash_safe(lab, monkeypatch, capsys):
    boot(lab, migrated=False)
    main = migrate_main()
    saved, sources = legacy(lab)
    empty = counts(lab)
    with Store.reader(lab.store.path) as witness:
        version = witness.read("PRAGMA data_version")[0][0]
        assert migration(lab, main, "--dry-run") == 0
        assert witness.read("PRAGMA data_version")[0][0] == version
    assert counts(lab) == empty and all(path.read_bytes() == data for path, data in sources.items())
    capsys.readouterr()
    transactions, fsynced, durable_bytes = [], [], set()
    real_write, real_fsync = Store.write, os.fsync

    @contextmanager
    def traced_write(store, module):
        outer = module == "prog" and store._tx is None
        with real_write(store, module) as tx:
            yield tx
            if outer:
                assert all(path.exists() for path in sources)
                for account in store.read("SELECT * FROM prog_boom_accounts"):
                    for field in ("body_path", "cut_path"):
                        if account[field]:
                            data = Path(account[field]).read_bytes()
                            assert hashlib.sha256(data).hexdigest() in durable_bytes
                for path in lab.root.glob("*/questions/*.json"):
                    assert hashlib.sha256(path.read_bytes()).hexdigest() in durable_bytes
                transactions.append("The complete cutover transaction.")

    def fsync(fd):
        try:
            path = Path(os.readlink(f"/proc/self/fd/{fd}"))
            fsynced.append(path)
            if path.is_file():
                durable_bytes.add(hashlib.sha256(path.read_bytes()).hexdigest())
        except OSError:
            pass
        return real_fsync(fd)

    # Crash after the cutover commit and before the first legacy archive rename.
    real_rename, real_replace, real_path_rename = os.rename, os.replace, Path.rename
    archived = []

    def crash_rename(src, dst, *args, **kwargs):
        if str(dst).endswith(".pre-w4c-migrated"):
            archived.append(str(dst))
            assert lab.boom.is_migrated()
            raise OSError("Injected post-commit archival crash.")
        return real_rename(src, dst, *args, **kwargs)

    def crash_replace(src, dst, *args, **kwargs):
        if str(dst).endswith(".pre-w4c-migrated"):
            return crash_rename(src, dst, *args, **kwargs)
        return real_replace(src, dst, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "write", traced_write)
        patch.setattr(os, "fsync", fsync)
        patch.setattr(os, "rename", crash_rename)
        patch.setattr(os, "replace", crash_replace)
        assert migration(lab, main) == 1
    assert archived and len(transactions) == 1 and lab.boom.is_migrated()
    healthy = counts(lab)
    assert healthy["prog_boom_programs"] == 2 and healthy["prog_boom_runs"] == 6
    assert healthy["prog_boom_accounts"] >= 4
    assert fsynced and all(path.read_bytes() == data for path, data in sources.items())
    for identifier, (account_key, entry, _) in saved.items():
        account = row(lab, "prog_boom_accounts", "account_key=?", (account_key,))
        body_path = Path(account["body_path"])
        assert body_path.name == identifier + ".md" and body_path.parent.name == "blobs"
        assert body_path.read_text(encoding="utf-8") == entry["account"]["text"]
        assert account["cut_path"] and Path(account["cut_path"]).is_file()
    for program_uuid, number in ((U, 2), (U2, 12)):
        assert (lab.root / program_uuid / "questions" / f"{number:032x}.json").is_file()
    assert migration(lab, main) == 0
    assert counts(lab) == healthy
    for path in sources:
        if path.name in ("entry.json", "run.json", "program.json"):
            assert not path.exists() and Path(str(path) + ".pre-w4c-migrated").is_file()
    assert migration(lab, main) == 0 and counts(lab) == healthy


@pytest.mark.exclusive
def test_boom_migrate_aborts_on_held_lock_and_pre_commit_crash(lab, monkeypatch, capsys):
    boot(lab, migrated=False)
    main = migrate_main()
    _, sources = legacy(lab)
    empty = counts(lab)
    lock = lab.root / U / ".locks" / ("run-" + "1" * 32 + ".lock")
    lock.parent.mkdir(parents=True)
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert cli(main, ["migrate", "--root", str(lab.root), "--scratch", str(lab.scratch),
                          "--drain", "0.2", "--json"]) == 1
    assert counts(lab) == empty and not lab.boom.is_migrated()
    assert all(path.read_bytes() == data for path, data in sources.items())
    capsys.readouterr()
    real_write = Store.write
    injected = []

    @contextmanager
    def fail_before_commit(store, module):
        outer = module == "prog" and store._tx is None
        with real_write(store, module) as tx:
            yield tx
            if outer:
                injected.append(True)
                raise OSError("Injected failure before COMMIT.")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "write", fail_before_commit)
        assert migration(lab, main) == 1
    assert injected and counts(lab) == empty and not lab.boom.is_migrated()
    assert all(path.read_bytes() == data for path, data in sources.items())
    assert not list(lab.root.rglob("*.pre-w4c-migrated"))
    assert migration(lab, main) == 0 and lab.boom.is_migrated()
    assert counts(lab)["prog_boom_programs"] == 2


def test_program_json_identity_alias_roundtrip_offline(lab, monkeypatch):
    boot(lab, migrated=False)
    main = migrate_main()
    legacy(lab)
    assert migration(lab, main) == 0
    import oc_view_run
    assert (lab.root / U / "program.json.pre-w4c-migrated").is_file()

    def offline(*args, **kwargs):
        pytest.fail("A migrated identity tried to resolve through Workflowy.")

    monkeypatch.setattr(oc_view_run, "_resolve", offline)
    expected = row(lab, "prog_boom_accounts", "program_uuid=? AND is_standing=1", (U,))
    assert expected["account_key"] == key(lab)
    for handle in (P, U, U[:8], "alpha-" + U[:8]):
        assert oc_view_run.canonical_program(handle, root=lab.root, resolve=offline) == U
        with room(lab) as reader:
            answer = reader.boom(handle, body=True)
            assert answer["ok"] and expected["body_path"] in list(values(answer))
            assert Path(expected["body_path"]).read_text(encoding="utf-8") in list(values(answer))


def test_boom_reclaim_fsyncs_permanent_questions_before_delete(lab, monkeypatch, capsys):
    boom = boot(lab)
    main = migrate_main()
    question = "Which result survives idle reclamation?"
    identifier = "2" * 32
    question_key = key(lab, question, tools=True)
    old = lab.clock() - 40 * DAY
    claim(lab, "1" * 32, at=old)
    publish(lab, "1" * 32, "The standing account is never reclaimed.")
    claim(lab, identifier, at=old, account_key=question_key, is_standing=False, mode="tools",
          hint=question, record_id=identifier,
          detail={"asker": {"kind": "manager"}, "tools": lab.cache_module.tool_numbers("small")})
    answer = "The complete permanent answer.\nIts Unicode and spacing survive: café."
    record = {"v": 1, "runId": identifier, "program": U, "key": question_key, "question": question,
              "answer": answer, "askedAt": old, "answeredAt": old + 1, "asker": {"kind": "manager"},
              "nodes": [], "size": len(answer), "partial": False}
    # Publication callers already write permanent history. Removing that one
    # fixture copy exercises reclaim's required repair-before-delete branch.
    lab.cache.save_question(record)
    publish(lab, identifier, answer, record_id=identifier, account_detail_patch={"thread_record": record})
    question_path = lab.root / U / "questions" / f"{identifier}.json"
    question_path.unlink()
    update(lab, "prog_boom_accounts", "account_key=?", (question_key,), last_used_at=old, published_at=old + 1)
    update(lab, "prog_boom_runs", "run_id=?", (identifier,), finished_at=old + 1)
    update(lab, "prog_boom_accounts", "is_standing=1", last_used_at=old)
    boom.sweep_idle_blobs(lab.clock())
    assert lab.store.read("SELECT * FROM prog_boom_reclaim WHERE kind='account_idle' AND account_key=?", (question_key,))
    outside = lab.root.parent.parent / "outside.txt"
    outside.write_text("This is outside either confined root.", encoding="utf-8")
    disposable = lab.scratch / "disposable"
    disposable.mkdir()
    (disposable / "draft.md").write_text("Disposable scratch.", encoding="utf-8")
    with lab.store.write("prog") as tx:
        for path in (outside, disposable):
            tx.execute("INSERT INTO prog_boom_reclaim(path,kind,queued_at) VALUES(?,?,?)",
                       (str(path), "scratch", lab.clock()))
    body = Path(row(lab, "prog_boom_accounts", "account_key=?", (question_key,))["body_path"])
    real_fsync = os.fsync
    attempted = []

    def fail_fsync(fd):
        attempted.append(fd)
        raise OSError("Injected failure while making permanent history durable.")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_fsync)
        cli(main, ["reclaim", "--root", str(lab.root), "--scratch", str(lab.scratch),
                   "--limit", "32", "--budget-s", "10", "--json"])
    assert attempted and body.is_file()
    assert row(lab, "prog_boom_accounts", "account_key=?", (question_key,))["body_path"] == str(body)
    fsync_before_delete = []
    real_unlink = Path.unlink

    def synced(fd):
        result = real_fsync(fd)
        fsync_before_delete.append(True)
        return result

    def unlink(path, *args, **kwargs):
        if path == body:
            assert fsync_before_delete and question_path.is_file()
            stored = json.loads(question_path.read_text(encoding="utf-8"))
            assert stored["answer"] == answer
            assert lab.store.read("SELECT * FROM prog_boom_accounts WHERE account_key=?", (question_key,))
        return real_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", synced)
        patch.setattr(Path, "unlink", unlink)
        cli(main, ["reclaim", "--root", str(lab.root), "--scratch", str(lab.scratch),
                   "--limit", "32", "--budget-s", "10", "--json"])
    assert fsync_before_delete and question_path.is_file() and not body.exists()
    assert not lab.store.read("SELECT * FROM prog_boom_accounts WHERE account_key=?", (question_key,))
    assert not lab.store.read("SELECT * FROM prog_boom_reclaim WHERE account_key=?", (question_key,))
    assert outside.is_file() and not disposable.exists()
    assert row(lab, "prog_boom_accounts", "is_standing=1")["published_run_id"] == "1" * 32
    # Pruning the historical run must not remove the only question index.
    boom.prune_runs_step(lab.clock())
    assert not lab.store.read("SELECT * FROM prog_boom_runs WHERE run_id=?", (identifier,))
    with room(lab) as reader:
        found = questions(reader.boom(P, include_questions=True))
        assert any(item["runId"] == identifier for item in found)
    assert any(item["runId"] == identifier for item in lab.cache.questions())
    import boom_bridge
    calls = []

    def no_child(*args, **kwargs):
        calls.append(args)
        pytest.fail("Reading permanent question history spawned a child.")

    bridge = boom_bridge.BoomBridge(runner=no_child, clock=lab.clock)
    code, payload = bridge.answer({"schemaVersion": 1, "mode": "questions", "handle": P})
    assert code == 200 and any(item["runId"] == identifier for item in payload["questions"])
    code, payload = bridge.answer({"schemaVersion": 1, "mode": "answer", "handle": P, "run": identifier})
    assert code == 200 and payload["record"]["answer"] == answer and calls == []
    import oc_view_run
    capsys.readouterr()
    assert oc_view_run.show_answer(identifier, root=lab.root, json_mode=True) == 0
    assert json.loads(capsys.readouterr().out)["answer"] == answer
    # No surviving account row may reference a removed content blob.
    for account in lab.store.read("SELECT * FROM prog_boom_accounts"):
        assert not account["body_path"] or Path(account["body_path"]).is_file()
