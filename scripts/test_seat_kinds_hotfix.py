"""Regression tests for W1-B A1 Fix 4: replacing the 4 dangling SEAT_KINDS references
in scripts/oc_sessions.py (lay_out workers & orphans loops) and scripts/oc_steer.py
(run_claude & run_agy) with canonical session_kinds.has_trait checks.

Completely offline: never contacts a live host, OpenCode server, or Workflowy daemon.
"""
from __future__ import annotations

import asyncio
import builtins
import io
from contextlib import redirect_stdout
from pathlib import Path
import symtable
from types import SimpleNamespace

import pytest

import oc_claude
import oc_sessions
import oc_steer
import session_kinds


ROOT = Path(__file__).resolve().parents[1]
PROG = "[ap:PROG42]"
SOCK = "[ap:SOCK42]"
UNKNOWN_WHO = {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"}

AF81EE8A_PYTHON_FILES = (
    "scripts/engine/meta/rules.py",
    "scripts/engine/meta/vocab.py",
    "scripts/oc_common.py",
    "scripts/oc_doorbell.py",
    "scripts/oc_launch.py",
    "scripts/oc_sessions.py",
    "scripts/oc_socket_wait.py",
    "scripts/oc_steer.py",
    "scripts/session_kinds.py",
)


def _session(sid: str, *, parent: str | None = None, minute: int = 1, **metadata) -> dict:
    s = {
        "id": sid,
        "title": sid,
        "time": {"created": 1_700_000_000_000 + minute * 60_000, "updated": 1_700_000_000_000 + minute * 60_000},
        "cost": 0.0,
        "metadata": metadata,
    }
    if parent is not None:
        s["parentID"] = parent
    return s


def _catalog_with_custom_seat(tmp_path: Path) -> Path:
    path = tmp_path / "session_kinds.toml"
    base = session_kinds.DEFAULT_PATH.read_text(encoding="utf-8")
    extra = (
        '\n[kinds.custom_seat]\n'
        'lifetime_class = "job"\n'
        'accounting_owner = "manager"\n'
        'default_row = "MGR_TOOL"\n'
        'description = "A synthetic kind carrying is_seat."\n'
        'is_work = true\n'
        'is_seat = true\n'
    )
    path.write_text(base + extra, encoding="utf-8")
    return path


# --------------------------------------------------------------------------- Path 1: oc_sessions.lay_out (workers loop)


@pytest.mark.parametrize("kind,expected", [
    ("seat", "seat"),
    ("helper", "helper"),
    ("seat_fork", "seat_fork"),
    ("warm", "warm"),
    ("fork", "worker"),
    ("conductor", "worker"),
    ("conductor_fork", "worker"),
    ("manager", "worker"),
    ("manager_fork", "worker"),
    ("desk", "worker"),
    ("", "worker"),
    (None, "worker"),
])
def test_lay_out_workers_loop_uses_session_kinds_traits_and_warm(kind, expected):
    p = oc_sessions.Program("PROG42")
    cond = _session("ses_c1", minute=1, program=PROG, kind="conductor", conductor_n=1)
    md = {"program": PROG} if kind is None else {"program": PROG, "kind": kind}
    child = _session("ses_child", parent="ses_c1", minute=2, **md)
    oc_sessions.lay_out(p, [cond, child], tenures=[{"number": 1, "session": "ses_c1"}])
    assert list(p.conductors) == [1]
    assert [(n.sid, n.kind) for n in p.conductors[1].children] == [("ses_child", expected)]
    assert p.orphans == []


def test_lay_out_workers_loop_honors_live_reloaded_is_seat_kind(tmp_path, monkeypatch):
    monkeypatch.setattr(session_kinds, "DEFAULT_PATH", _catalog_with_custom_seat(tmp_path))
    p = oc_sessions.Program("PROG42")
    cond = _session("ses_c1", minute=1, program=PROG, kind="conductor", conductor_n=1)
    child = _session("ses_custom", parent="ses_c1", minute=2, program=PROG, kind="custom_seat")
    oc_sessions.lay_out(p, [cond, child], tenures=[{"number": 1, "session": "ses_c1"}])
    assert [(n.sid, n.kind) for n in p.conductors[1].children] == [("ses_custom", "custom_seat")]


# --------------------------------------------------------------------------- Path 2: oc_sessions.lay_out (orphans loop)


@pytest.mark.parametrize("parent,kind,expected", [
    (None, "seat", "seat"),
    ("ses_missing", "seat", "seat"),
    (None, "helper", "helper"),
    ("ses_missing", "helper", "helper"),
    (None, "seat_fork", "seat_fork"),
    ("ses_missing", "seat_fork", "seat_fork"),
    (None, "warm", "warm"),
    ("ses_missing", "warm", "warm"),
    (None, "fork", "seat"),
    ("ses_missing", "fork", "worker"),
    (None, "conductor", "seat"),
    ("ses_missing", "conductor", "worker"),
    (None, "conductor_fork", "seat"),
    ("ses_missing", "conductor_fork", "worker"),
    (None, "manager", "seat"),
    ("ses_missing", "manager", "worker"),
    (None, "manager_fork", "seat"),
    ("ses_missing", "manager_fork", "worker"),
    (None, "", "seat"),
    ("ses_missing", "", "worker"),
    (None, None, "seat"),
    ("ses_missing", None, "worker"),
])
def test_lay_out_orphans_loop_uses_session_kinds_traits_and_warm(parent, kind, expected):
    p = oc_sessions.Program("PROG42")
    # Without metadata.program (or with a parentID absent from nodes), Step 3 & Step 4 skip it and Step 5 places it.
    md = {} if kind is None else {"kind": kind}
    orphan = _session("ses_orphan", parent=parent, minute=2, **md)
    oc_sessions.lay_out(p, [orphan], tenures=())
    assert p.conductors == {}
    assert [(n.sid, n.kind) for n in p.orphans] == [("ses_orphan", expected)]


def test_lay_out_orphans_loop_honors_live_reloaded_is_seat_kind(tmp_path, monkeypatch):
    monkeypatch.setattr(session_kinds, "DEFAULT_PATH", _catalog_with_custom_seat(tmp_path))
    p = oc_sessions.Program("PROG42")
    orphan = _session("ses_custom_orphan", parent="ses_missing", minute=2, kind="custom_seat")
    oc_sessions.lay_out(p, [orphan], tenures=())
    assert [(n.sid, n.kind) for n in p.orphans] == [("ses_custom_orphan", "custom_seat")]


# --------------------------------------------------------------------------- Path 3: oc_steer.run_claude


def _claude_args(*, force: bool = True, dry_run: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        program=PROG,
        rules=False,
        asks=True,
        under=None,
        allocator=False,
        relay=None,
        no_reminder=False,
        adds=None,
        record=False,
        socket=None,
        force=force,
        queue=False,
        max=60.0,
        dry_run=dry_run,
        deliver_wait=30.0,
        model=None,
        variant=None,
        live_recipient_only=False,
    )


def _stub_claude_offline(monkeypatch):
    digest_calls: list[str] = []
    monkeypatch.setattr(oc_claude, "host_steers", lambda host: True)
    monkeypatch.setattr(oc_claude, "host_records_escalations", lambda host: True)
    monkeypatch.setattr(oc_claude, "undelivered", lambda host, eid, rec, wait=True: [])
    monkeypatch.setattr(oc_steer, "claude_recovery", lambda host, eid, rec, wait=True: None)
    monkeypatch.setattr(oc_steer, "program_digest", lambda a, sid, msg, w: (digest_calls.append(sid) or msg, None))

    async def fake_home(program: str):
        return program, f"Working notes of {program}"

    monkeypatch.setattr(oc_steer, "program_record_home", fake_home)
    return digest_calls


def _claude_record(*, role: str, labels: dict) -> dict:
    return {
        "execution_id": "cc-11111111-2222-3333-4444-555555555555",
        "owner": "host",
        "state": "ready",
        "role": role,
        "program": PROG,
        "socket": SOCK,
        "labels": labels,
        "native_session_state": "idle",
        "primary_turn_open": False,
        "native_state_required": True,
        "setting_control_pending": False,
        "pending_message_uuids": [],
    }


@pytest.mark.parametrize("role,labels,manager,expected_worker", [
    ("?", {"kind": "seat"}, None, True),
    ("?", {"kind": "helper"}, None, True),
    ("?", {"kind": "seat_fork"}, None, True),
    ("?", {"kind": "fork"}, None, True),
    ("?", {"kind": "fork", "fork_source": "seat"}, None, True),
    ("?", {"kind": "fork", "fork_source": "conductor"}, None, False),
    ("conductor", {"kind": "conductor"}, None, False),
    ("conductor", {"kind": "conductor_fork", "fork_source": "conductor"}, None, False),
    ("?", {"kind": "warm"}, None, False),
    ("base", {"kind": "warm"}, None, True),
    ("?", {"kind": "manager"}, None, False),
    ("?", {"kind": "manager_fork", "fork_source": "manager"}, None, False),
    ("manager", {"kind": "manager"}, {"target": "380", "kind": "writes", "message": "Mgr ping"}, False),
    ("worker", {"kind": "seat"}, {"target": "380", "kind": "writes", "message": "Mgr ping"}, False),
])
def test_run_claude_classifies_worker_via_session_kinds_traits(monkeypatch, role, labels, manager, expected_worker):
    digest_calls = _stub_claude_offline(monkeypatch)
    rec = _claude_record(role=role, labels=labels)
    target = {"host": object(), "id": rec["execution_id"], "record": rec, "title": "Claude target"}
    row = {"number": 1} if role == "conductor" else None
    out = io.StringIO()
    with redirect_stdout(out):
        rc = asyncio.run(
            oc_steer.run_claude(
                _claude_args(force=True, dry_run=True),
                target,
                "cc-11111111",
                row,
                "Check status.",
                "380",
                manager=manager,
                who=dict(UNKNOWN_WHO),
            )
        )
    text = out.getvalue()
    assert rc == 0, text
    assert (oc_steer.WORKER_REMINDER in text) is expected_worker
    if manager:
        assert digest_calls == []
    else:
        assert bool(digest_calls) is (not expected_worker)
        if expected_worker:
            assert f"under socket {SOCK}" in text
        else:
            assert f"in Working notes of {PROG}" in text


def test_run_claude_idle_refusal_and_live_reloaded_is_seat_kind(tmp_path, monkeypatch):
    monkeypatch.setattr(session_kinds, "DEFAULT_PATH", _catalog_with_custom_seat(tmp_path))
    _stub_claude_offline(monkeypatch)
    rec = _claude_record(role="?", labels={"kind": "custom_seat"})
    target = {"host": object(), "id": rec["execution_id"], "record": rec, "title": "Custom seat"}
    out = io.StringIO()
    with redirect_stdout(out):
        rc = asyncio.run(
            oc_steer.run_claude(
                _claude_args(force=False, dry_run=True),
                target,
                "cc-11111111",
                None,
                "Check status.",
                "380",
                manager=None,
                who=dict(UNKNOWN_WHO),
            )
        )
    text = out.getvalue()
    assert rc == 1 and "REFUSED: the worker is idle" in text


# --------------------------------------------------------------------------- Path 4: oc_steer.run_agy


def _agy_record(*, role: str, labels: dict) -> dict:
    return {
        "execution_id": "agy-11111111-2222-3333-4444-555555555555",
        "owner": "owned",
        "state": "ready",
        "ready": True,
        "setup_complete": True,
        "choices": {"verified": True, "native_model_id": "gemini-4-neon-xhigh"},
        "durability": "verified",
        "role": role,
        "program": PROG,
        "socket": SOCK,
        "labels": labels,
        "own_turn": "idle",
        "active_response": None,
        "pending_inputs": [],
        "pending_message_uuids": [],
        "wake_pending": False,
        "native_retry_active": False,
        "tasks": {"coverage": "complete", "items": []},
        "fully_idle": True,
        "phase": "done",
    }


def _stub_agy_offline(monkeypatch):
    digest_calls: list[str] = []
    monkeypatch.setattr(oc_steer, "program_digest", lambda a, sid, msg, w: (digest_calls.append(sid) or msg, None))

    async def fake_home(program: str):
        return program, f"Working notes of {program}"

    monkeypatch.setattr(oc_steer, "program_record_home", fake_home)
    return digest_calls


@pytest.mark.parametrize("role,labels,manager,expected_worker", [
    ("?", {"kind": "seat"}, None, True),
    ("?", {"kind": "helper"}, None, True),
    ("?", {"kind": "seat_fork"}, None, True),
    ("?", {"kind": "fork"}, None, True),
    ("?", {"kind": "fork", "fork_source": "seat"}, None, True),
    ("?", {"kind": "fork", "fork_source": "conductor"}, None, False),
    ("?", {"kind": "conductor_fork", "fork_source": "conductor"}, None, False),
    ("?", {"kind": "warm"}, None, False),
    ("base", {"kind": "warm"}, None, True),
    ("worker", {"standing_role": "conductor", "kind": "conductor"}, None, False),
    ("?", {"kind": "conductor"}, None, False),
    ("?", {"kind": "manager"}, None, False),
    ("?", {"kind": "manager_fork", "fork_source": "manager"}, None, False),
    ("worker", {"kind": "manager"}, {"target": "380", "kind": "writes", "message": "Mgr ping"}, False),
    ("worker", {"kind": "seat"}, {"target": "380", "kind": "writes", "message": "Mgr ping"}, False),
])
def test_run_agy_classifies_worker_via_session_kinds_traits(monkeypatch, role, labels, manager, expected_worker):
    digest_calls = _stub_agy_offline(monkeypatch)
    rec = _agy_record(role=role, labels=labels)
    target = {"host": object(), "id": rec["execution_id"], "record": rec, "title": "Agy target"}
    out = io.StringIO()
    with redirect_stdout(out):
        rc = asyncio.run(
            oc_steer.run_agy(
                _claude_args(force=True, dry_run=True),
                target,
                "agy-11111111",
                None,
                "Check status.",
                "380",
                manager=manager,
                who=dict(UNKNOWN_WHO),
            )
        )
    text = out.getvalue()
    assert rc == 0, text
    assert (oc_steer.WORKER_REMINDER in text) is expected_worker
    if manager:
        assert digest_calls == []
    else:
        assert bool(digest_calls) is (not expected_worker)
        if expected_worker:
            assert f"under socket {SOCK}" in text
        else:
            assert f"in Working notes of {PROG}" in text


def test_run_agy_idle_refusal_and_live_reloaded_is_seat_kind(tmp_path, monkeypatch):
    monkeypatch.setattr(session_kinds, "DEFAULT_PATH", _catalog_with_custom_seat(tmp_path))
    _stub_agy_offline(monkeypatch)
    rec = _agy_record(role="?", labels={"kind": "custom_seat"})
    target = {"host": object(), "id": rec["execution_id"], "record": rec, "title": "Custom agy seat"}
    out = io.StringIO()
    with redirect_stdout(out):
        rc = asyncio.run(
            oc_steer.run_agy(
                _claude_args(force=False, dry_run=True),
                target,
                "agy-11111111",
                None,
                "Check status.",
                "380",
                manager=None,
                who=dict(UNKNOWN_WHO),
            )
        )
    text = out.getvalue()
    assert rc == 1 and "REFUSED: the worker is idle" in text


# --------------------------------------------------------------------------- Static AST guard over af81ee8a's 9 files


def test_af81ee8a_files_have_zero_undefined_symbols():
    builtin_names = set(dir(builtins)) | {
        "__file__", "__name__", "__doc__", "__package__", "__spec__", "__annotations__", "__class__",
    }
    undefined: list[str] = []

    def walk_scope(tbl: symtable.SymbolTable, rel: str, outer_bound: set[str]) -> None:
        local_bound = {
            sym.get_name()
            for sym in tbl.get_symbols()
            if sym.is_assigned() or sym.is_parameter() or sym.is_imported() or sym.is_namespace()
        }
        next_outer = outer_bound if tbl.get_type() == "class" else (outer_bound | local_bound)
        for sym in tbl.get_symbols():
            name = sym.get_name()
            if sym.is_referenced() and name not in local_bound and name not in outer_bound and name not in builtin_names:
                undefined.append(f"{rel}:{tbl.get_lineno()}:{tbl.get_name()}: undefined {name!r}")
        for child in tbl.get_children():
            walk_scope(child, rel, next_outer)

    for rel in AF81EE8A_PYTHON_FILES:
        src = (ROOT / rel).read_text(encoding="utf-8")
        tbl = symtable.symtable(src, rel, "exec")
        mod_bound = {
            sym.get_name()
            for sym in tbl.get_symbols()
            if sym.is_assigned() or sym.is_parameter() or sym.is_imported() or sym.is_namespace()
        }
        walk_scope(tbl, rel, mod_bound)

    assert not undefined, "\n".join(undefined)
    for rel in ("scripts/oc_sessions.py", "scripts/oc_steer.py"):
        assert "SEAT_KINDS" not in (ROOT / rel).read_text(encoding="utf-8"), rel
