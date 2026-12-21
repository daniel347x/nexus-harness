"""Unit 2 checkpoint 2i (`U2-P11`) acceptance tests for small keyed `scripts/oc_step.py`.

Locked test IDs (`09-s9-32K09H.md:698`):
- `::test_reads_no_page`
- `::test_dispatch_once_by_key`
- `::test_no_journal_no_wait`

All tests run on private `Store.memory()` and `tmp_path`, with zero fake `sys.modules` entries
and zero live store or Workflowy contact.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

import oc_client
import oc_step
from engine.alloc import schema as alloc_schema
from engine.login import schema as login_schema
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
from engine.state import programs, schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "openai/gpt-6-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
    "providers": {
        "openai": {"family": "openai"},
        "deepseek": {"family": "deepseek"},
        "anthropic": {"family": "claude"},
        "antigravity": {"family": "gemini"},
    },
    "families": {
        "openai": {"pool": "openai"},
        "deepseek": {"pool": "deepseek"},
        "claude": {"pool": "claude"},
        "gemini": {"pool": "gemini"},
    },
}

_FORBIDDEN_IMPORTS = {
    "conductor_bookkeeping",
    "oc_seal",
    "oc_view",
    "oc_common",
    "workflowy_endpoint",
    "workflowy_invocation",
    "engine.prog",
}


def _setup_store(*, holder_id: str = "ses_cond_1", holds_seat: int = 1, excluded: list[str] | None = None):
    store = Store.memory()
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    alloc_schema.ensure(store)
    refusals_schema.ensure(store)
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (id, engine, role, program, program_kind, seat, seat_number,
                                     holds_seat, close_on_done, covered_seq, started_at)
               VALUES (?, 'opencode', 'conductor', '[ap:PRG1]', 'program', 'program:[ap:PRG1]', 1,
                       ?, 0, 0, 100.0)""",
            (holder_id, holds_seat),
        )
        tx.execute(
            """INSERT INTO sessions (id, engine, role, program, program_kind,
                                     holds_seat, close_on_done, covered_seq, started_at)
               VALUES ('ses_other', 'opencode', 'worker', '[ap:PRG1]', 'program',
                       0, 1, 0, 100.0)"""
        )
        programs.birth(
            tx,
            id="[ap:PRG1]",
            kind="full",
            title="Step test program",
            started_by=holder_id,
            excluded_families=[] if excluded is None else excluded,
            env={"OPENCODE_SESSION_ID": holder_id},
            now=100.0,
        )
    return store, Room.over(store)


def _write_jobs(tmp_path: Path, jobs: object, name: str = "jobs.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(jobs), encoding="utf-8")
    return path


def _stub_opencode_create(monkeypatch):
    calls: list[dict] = []

    def fake_create(**kwargs):
        calls.append(dict(kwargs))
        return {"id": f"ses_worker_{len(calls)}"}

    monkeypatch.setattr(oc_client, "oc_create_session", fake_create)
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
    return calls


# ---------------------------------------------------------------------------
# Locked U2-P11 acceptance test IDs (`09-s9-32K09H.md:698`)
# ---------------------------------------------------------------------------

def test_reads_no_page(tmp_path, monkeypatch, capsys):
    """AST proof of zero Workflowy/bookkeeping/prog imports + runtime proof that --return is never read."""
    src_path = Path(oc_step.__file__)
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            imported.add(mod)
            for alias in node.names:
                imported.add(f"{mod}.{alias.name}" if mod else alias.name)
                imported.add(alias.name)
    for bad in _FORBIDDEN_IMPORTS:
        assert not any(name == bad or name.startswith(f"{bad}.") for name in imported), (
            f"oc_step.py imports forbidden module {bad!r}: {sorted(imported)}"
        )

    store, room = _setup_store()
    try:
        calls = _stub_opencode_create(monkeypatch)
        jobs_file = _write_jobs(tmp_path, [
            {"key": "impl-a", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK1]"},
        ])
        rc = oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET1]", "--jobs-file", str(jobs_file), "--json"],
            store=store,
            room=room,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_cond_1"},
            now=200.0,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["program"] == "[ap:PRG1]"
        assert out["return"] == "[ap:RET1]"
        assert len(calls) == 1
        job_row = out["jobs"][0]
        assert job_row["status"] == "started"
        assert job_row["m1_key"] == "step:[ap:RET1]:impl-a"

        m1 = room.message_by_key("step:[ap:RET1]:impl-a")
        assert m1["ok"] is True
        assert "[ap:RET1]" in m1["data"]["body"]
        assert m1["data"]["to"] == job_row["session"]
    finally:
        store.close()


def test_dispatch_once_by_key(tmp_path, monkeypatch, capsys):
    """Running oc_step twice with the same --return and --jobs-file dispatches once and dedupes on rerun."""
    store, room = _setup_store()
    try:
        calls = _stub_opencode_create(monkeypatch)
        jobs_file = _write_jobs(tmp_path, [
            {"key": "unit-1", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK2]"},
        ])
        argv = ["[ap:PRG1]", "--return", "[ap:RET2]", "--jobs-file", str(jobs_file), "--json"]
        env = {"OPENCODE_SESSION_ID": "ses_cond_1"}

        assert oc_step.main(argv, store=store, room=room, catalog=_CATALOG, env=env, now=200.0) == 0
        first = json.loads(capsys.readouterr().out)["jobs"][0]
        assert first["status"] == "started"
        assert first["ring_id"] is not None

        # Verify I-10 ring targets program:[ap:PRG1] with wake=covered:<m1_id>.
        ring = room.message(first["ring_id"])
        assert ring["ok"] is True
        assert ring["data"]["kind"] == "ring"
        assert ring["data"]["to"] == "program:[ap:PRG1]"
        assert ring["data"]["wake"] == f"covered:{first['message_id']}"

        sess_count_1 = store.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"]
        msg_count_1 = store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"]

        assert oc_step.main(argv, store=store, room=room, catalog=_CATALOG, env=env, now=205.0) == 0
        second = json.loads(capsys.readouterr().out)["jobs"][0]
        assert second["status"] == "already_started"
        assert second["message_id"] == first["message_id"]
        assert second["session"] == first["session"]
        assert len(calls) == 1
        assert store.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"] == sess_count_1
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == msg_count_1
    finally:
        store.close()


def test_no_journal_no_wait(tmp_path, monkeypatch, capsys):
    """Writes zero journal files, never awaits M1 delivery (no_wait=True), and rejects --pack/--max."""
    store, room = _setup_store()
    try:
        _stub_opencode_create(monkeypatch)

        def fail_if_waited(*_args, **_kwargs):
            raise AssertionError("oc_step must pass no_wait=True and never await delivery")

        import oc_seat
        monkeypatch.setattr(oc_seat, "await_first_input_delivery", fail_if_waited)

        work_dir = tmp_path / "run_root"
        work_dir.mkdir()
        jobs_file = _write_jobs(work_dir, [
            {"key": "no-wait-1", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK3]"},
        ])
        before_entries = sorted(p.name for p in work_dir.iterdir())
        assert before_entries == ["jobs.json"]

        rc = oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET3]", "--jobs-file", str(jobs_file), "--json"],
            store=store,
            room=room,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_cond_1"},
            now=200.0,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert sorted(p.name for p in work_dir.iterdir()) == ["jobs.json"]

        # M1 remains 'waiting' because oc_step returns immediately without waiting for pass delivery.
        m1 = room.message(out["jobs"][0]["message_id"])
        assert m1["ok"] is True
        assert m1["data"]["state"] == "waiting"

        # Deleted legacy flags --pack and --max exit 2.
        for retired in (["--pack"], ["[ap:PRG1]", "--return", "[ap:RET3]", "--jobs-file", str(jobs_file), "--max", "60"]):
            with pytest.raises(SystemExit) as exc:
                oc_step.main(retired)
            assert exc.value.code == 2
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Additional boundary proofs: seat hold, identity, dry-run, validation, fan-out
# ---------------------------------------------------------------------------

def test_caller_seat_hold_and_identity_refusals(tmp_path, monkeypatch, capsys):
    """Refuses missing/multiple identities, non-holder callers, and mid-batch seat loss with zero stray starts."""
    store, room = _setup_store()
    try:
        calls = _stub_opencode_create(monkeypatch)
        jobs_file = _write_jobs(tmp_path, [
            {"key": "k1", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK4]"},
        ])
        base_argv = ["[ap:PRG1]", "--return", "[ap:RET4]", "--jobs-file", str(jobs_file), "--json"]

        # 1. Non-holder caller refuses not_holder with zero starts.
        assert oc_step.main(
            base_argv, store=store, room=room, catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_other"}, now=200.0,
        ) == 1
        err_not_holder = json.loads(capsys.readouterr().err)
        assert err_not_holder["code"] == "not_holder"
        assert calls == []

        # 2. Missing identity refuses no_identity.
        assert oc_step.main(base_argv, store=store, room=room, catalog=_CATALOG, env={}, now=200.0) == 1
        err_no_id = json.loads(capsys.readouterr().err)
        assert err_no_id["code"] == "no_identity"
        assert calls == []

        # 3. Multiple identities refuse several_identities.
        assert oc_step.main(
            base_argv, store=store, room=room, catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_cond_1", "CC_CONTEXT_EXECUTION_ID": "cc-other"},
            now=200.0,
        ) == 1
        err_multi = json.loads(capsys.readouterr().err)
        assert err_multi["code"] == "several_identities"
        assert calls == []

        # 4a. Revoking holds_seat during oc_create_session refuses job 0 atomically in Tx 1 (require_seat)
        # with zero session row and zero M1 row written, and refuses job 1 with zero second create call.
        two_jobs = _write_jobs(tmp_path, [
            {"key": "m1", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK4A]"},
            {"key": "m2", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK4B]"},
        ], name="two_jobs.json")

        def revoke_during_first_create(**kwargs):
            calls.append(dict(kwargs))
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_cond_1'")
            return {"id": f"ses_worker_{len(calls)}"}

        monkeypatch.setattr(oc_client, "oc_create_session", revoke_during_first_create)
        rc = oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET4]", "--jobs-file", str(two_jobs), "--json"],
            store=store, room=room, catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_cond_1"}, now=200.0,
        )
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["jobs"][0]["status"] == "refused"
        assert out["jobs"][0]["code"] == "not_holder"
        assert out["jobs"][1]["status"] == "refused"
        assert out["jobs"][1]["code"] == "not_holder"
        assert len(calls) == 1
        assert store.read("SELECT id FROM sessions WHERE id = 'ses_worker_1'") == []
        assert store.read("SELECT id FROM messages WHERE key = 'step:[ap:RET4]:m1'") == []

        # 4b. Revoking holds_seat AFTER job 0 commits leaves job 0 started and stops job 1 immediately.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'ses_cond_1'")
        calls_b = _stub_opencode_create(monkeypatch)
        orig_dispatch = oc_step.oc_seat.dispatch_two_tx
        dispatched = []

        def dispatch_then_revoke(**kwargs):
            res = orig_dispatch(**kwargs)
            dispatched.append(res)
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_cond_1'")
            return res

        monkeypatch.setattr(oc_step.oc_seat, "dispatch_two_tx", dispatch_then_revoke)
        rc_b = oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET4]", "--jobs-file", str(two_jobs), "--json"],
            store=store, room=room, catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_cond_1"}, now=200.0,
        )
        assert rc_b == 1
        out_b = json.loads(capsys.readouterr().out)
        assert out_b["jobs"][0]["status"] == "started"
        assert out_b["jobs"][1]["status"] == "refused"
        assert out_b["jobs"][1]["code"] == "not_holder"
        assert len(calls_b) == 1
        assert len(dispatched) == 1
    finally:
        store.close()


def test_dry_run_reports_would_start_and_already_started_without_writes(tmp_path, monkeypatch, capsys):
    """--dry-run checks keys and reports would_start / already_started without starting anything."""
    store, room = _setup_store()
    try:
        calls = _stub_opencode_create(monkeypatch)
        env = {"OPENCODE_SESSION_ID": "ses_cond_1"}
        first_file = _write_jobs(tmp_path, [
            {"key": "done-job", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK5A]"},
        ], name="one.json")
        assert oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET5]", "--jobs-file", str(first_file), "--json"],
            store=store, room=room, catalog=_CATALOG, env=env, now=200.0,
        ) == 0
        first_out = json.loads(capsys.readouterr().out)["jobs"][0]
        sess_before = store.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"]
        msg_before = store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"]

        dry_file = _write_jobs(tmp_path, [
            {"key": "done-job", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK5A]"},
            {"key": "new-lead", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK5B]", "lead": True},
        ], name="two.json")
        assert oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET5]", "--jobs-file", str(dry_file), "--dry-run", "--json"],
            store=store, room=room, catalog=_CATALOG, env=env, now=205.0,
        ) == 0
        dry_out = json.loads(capsys.readouterr().out)
        assert dry_out["dry_run"] is True
        assert dry_out["jobs"][0]["status"] == "already_started"
        assert dry_out["jobs"][0]["message_id"] == first_out["message_id"]
        assert dry_out["jobs"][1]["status"] == "would_start"
        assert dry_out["jobs"][1]["role"] == "seat"
        assert len(calls) == 1
        assert store.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"] == sess_before
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == msg_before
    finally:
        store.close()


def test_jobs_file_validation_refuses_before_starting_job_zero(tmp_path, monkeypatch, capsys):
    """Duplicate keys, unknown fields, bad handles, and non-list files all exit 2 with zero starts."""
    store, room = _setup_store()
    try:
        calls = _stub_opencode_create(monkeypatch)
        env = {"OPENCODE_SESSION_ID": "ses_cond_1"}

        dup_file = _write_jobs(tmp_path, [
            {"key": "dup", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK6A]"},
            {"key": "dup", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK6B]"},
        ], name="dup.json")
        assert oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET6]", "--jobs-file", str(dup_file), "--json"],
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 2
        assert json.loads(capsys.readouterr().err)["code"] == "duplicate_job_key"

        unk_file = _write_jobs(tmp_path, [
            {"key": "ok", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK6A]"},
            {"key": "bad", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK6B]", "bogus": 1},
        ], name="unk.json")
        assert oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET6]", "--jobs-file", str(unk_file), "--json"],
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 2
        assert json.loads(capsys.readouterr().err)["code"] == "invalid_argument"

        # Bare core without [ap:...] wrapper must be refused.
        good_file = _write_jobs(tmp_path, [
            {"key": "ok", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK6A]"},
        ], name="good.json")
        assert oc_step.main(
            ["PRG1", "--return", "[ap:RET6]", "--jobs-file", str(good_file), "--json"],
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 2
        assert json.loads(capsys.readouterr().err)["code"] == "invalid_argument"

        obj_file = _write_jobs(tmp_path, {"not": "a list"}, name="obj.json")
        assert oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET6]", "--jobs-file", str(obj_file), "--json"],
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 2
        assert json.loads(capsys.readouterr().err)["code"] == "invalid_jobs_file"
        assert calls == []
    finally:
        store.close()


def test_multi_job_fanout_and_per_job_admission_refusal(tmp_path, monkeypatch, capsys):
    """Multi-job fan-out starts admitted jobs, reports per-job exclusion refusal cleanly, and renders text output."""
    store, room = _setup_store(excluded=["rule:no_chinese"])
    try:
        calls = _stub_opencode_create(monkeypatch)
        env = {"OPENCODE_SESSION_ID": "ses_cond_1"}
        jobs_file = _write_jobs(tmp_path, [
            {
                "key": "admitted-1",
                "agent": "sol61",
                "model": "openai/gpt-6-sol",
                "socket": "[ap:SCK7A]",
                "body": "Run targeted checks.",
            },
            {
                "key": "excluded-2",
                "agent": "ds41-flash",
                "model": "deepseek/deepseek-4.1",
                "socket": "[ap:SCK7B]",
            },
            {
                "key": "admitted-3",
                "agent": "sol61",
                "model": "openai/gpt-6-sol",
                "socket": "[ap:SCK7C]",
                "lead": True,
                "body": "Return [ap:RET7]: custom lead instructions.",
            },
        ])
        rc = oc_step.main(
            ["[ap:PRG1]", "--return", "[ap:RET7]", "--jobs-file", str(jobs_file)],
            store=store, room=room, catalog=_CATALOG, env=env, now=200.0,
        )
        assert rc == 1
        rendered = capsys.readouterr().out
        assert "admitted-1: started M-" in rendered
        assert "excluded-2: refused (" in rendered
        assert "admitted-3: started M-" in rendered
        assert len(calls) == 2

        m1_first = room.message_by_key("step:[ap:RET7]:admitted-1")["data"]
        assert m1_first["body"].startswith("Return: [ap:RET7]\nRun targeted checks.")
        m1_third = room.message_by_key("step:[ap:RET7]:admitted-3")["data"]
        assert m1_third["body"] == "Return [ap:RET7]: custom lead instructions."
        assert room.message_by_key("step:[ap:RET7]:excluded-2")["ok"] is False
    finally:
        store.close()
