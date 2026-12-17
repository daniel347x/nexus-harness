"""Unit 3 · 3l · Host verbs, peer-attested interrupt_all, claude_host allowlist, and AST route-coverage check."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import claude_host
from claude_headless import host as host_mod
from claude_headless.errors import UNKNOWN_METHOD, error_code
from engine import identity as engine_identity
from engine.store import Store


REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"


def _make_host(tmp_path: Path) -> host_mod.Host:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    from engine.state import schema as state_schema

    state_schema.ensure(store)
    h = host_mod.Host(
        root=tmp_path / "host-root",
        socket_path=tmp_path / "host.sock",
        engine_store=store,
    )
    return h


def _close_host(h: host_mod.Host) -> None:
    if getattr(h, "host_lock", None) is not None:
        import os

        os.close(h.host_lock)
        h.host_lock = None
    h.store.db.close()
    if h.engine_store is not None:
        h.engine_store.close()


def test_cut_verbs_answer_unknown_method(tmp_path: Path) -> None:
    """Every cut host verb (and deleted set_model control) answers UNKNOWN_METHOD."""
    h = _make_host(tmp_path)
    try:
        cut_verbs = (
            "sync_switch",
            "state",
            "list",
            "program_activity",
            "receipt",
            "control_receipt",
            "inputs",
            "background_task_input",
            "raw",
            "raw_frames",
            "steer",
            "close_input",
            "hold",
            "release",
            "seed_readback",
            "settle_for_restart",
            "reconnect",
            "forget",
            "forget_neon",
            "reinstate",
            "admit_account",
            "release_account_admission",
            "stop_task",
            "incident",
            "resolve_incident",
            "recoveries",
            "resolve_recovery",
            "release_input",
            "clear_infrastructure_error",
            "quota",
            "quota_checks",
            "quota_check_control",
            "observer_inventory",
            "reader_switch",
            "set_model",
        )
        for verb in cut_verbs:
            with pytest.raises(ValueError) as exc_info:
                asyncio.run(h.dispatch({"method": verb, "params": {}}))
            assert error_code(exc_info.value) == UNKNOWN_METHOD, f"verb {verb!r} did not return UNKNOWN_METHOD"
    finally:
        _close_host(h)


def test_health_reads_no_dropped_table_and_matches_dispatch(tmp_path: Path) -> None:
    """Host.health matches IMPLEMENTED_VERBS (incl. interrupt_all/use_account/account_status) and drops stale ads."""
    h = _make_host(tmp_path)
    try:
        health = h.health()
        verbs = tuple(health["implemented"])
        assert verbs == host_mod.IMPLEMENTED_VERBS
        for expected in ("health", "launch", "resume", "send", "close_session", "interrupt", "interrupt_all",
                         "use_account", "account_status", "antigravity", "drain"):
            assert expected in verbs
        for forbidden_verb in ("quota", "sync_switch", "state", "list", "receipt", "steer", "reconnect", "reader_switch"):
            assert forbidden_verb not in verbs
        for stale_key in ("reader", "catalog", "catalog_state", "open_escalations", "supervision",
                          "collection_scope", "native_surface", "mcp_status", "forget", "forget_neon"):
            assert stale_key not in health
        # host.sqlite3 holds zero legacy tables.
        tables = {
            r[0]
            for r in h.store.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "meta" not in tables
        assert "sessions" not in tables
        assert "recoveries" not in tables
        assert "quota_frames" not in tables
    finally:
        _close_host(h)


def test_controls_answered_in_the_act(tmp_path: Path) -> None:
    """Surviving control verbs forward directly to NativeSession.run_control with no controls table; set_model cut."""
    h = _make_host(tmp_path)
    try:
        calls: list[tuple[str, dict[str, Any]]] = []

        class _FakeSession:
            execution_id = "cc-11111111-1111-1111-1111-111111111111"
            generation = 1

            async def run_control(self, subtype: str, request: dict[str, Any]) -> dict[str, Any]:
                calls.append((subtype, dict(request)))
                return {"ok": True, "subtype": subtype}

        key = "11111111-1111-1111-1111-111111111111"
        h.sessions[key] = _FakeSession()  # type: ignore[assignment]

        for verb in sorted(host_mod.CONTROL_VERBS):
            res = asyncio.run(
                h.dispatch(
                    {
                        "method": verb,
                        "params": {"execution_id": f"cc-{key}", "generation": 1, "cancel_queued": True},
                    }
                )
            )
            assert res == {"ok": True, "subtype": verb}
        assert [c[0] for c in calls] == sorted(host_mod.CONTROL_VERBS)

        # set_model is cut.
        with pytest.raises(ValueError) as exc_info:
            asyncio.run(
                h.dispatch({"method": "set_model", "params": {"execution_id": f"cc-{key}", "generation": 1}})
            )
        assert error_code(exc_info.value) == UNKNOWN_METHOD
    finally:
        _close_host(h)


def test_claude_host_call_refuses_direct_start_routes() -> None:
    """claude_host.cmd_call admits operator verbs (incl. interrupt_all, excl. quota) and refuses direct session routes."""
    forwarded: list[tuple[str, dict[str, Any]]] = []

    class _FakeClient:
        def __init__(self, _path: Any) -> None:
            pass

        def call(self, method: str, **params: Any) -> dict[str, Any]:
            forwarded.append((method, params))
            return {"ok": True, "method": method}

    for allowed in ("health", "interrupt", "interrupt_all", "apply_effort", "apply_flag_settings",
                    "get_settings", "get_context_usage", "use_account", "account_status", "neon_gate",
                    "drain", "quota_read"):
        res = claude_host.cmd_call(allowed, {}, client_factory=_FakeClient)
        assert res["ok"] is True

    for allowed_neon in ("neon_gate", "drain", "quota_read"):
        res = claude_host.cmd_call("antigravity", {"operation": allowed_neon}, client_factory=_FakeClient)
        assert res["ok"] is True

    for refused in ("launch", "resume", "send", "close_session", "sync_switch", "quota", "state", "list"):
        with pytest.raises(ValueError) as exc_info:
            claude_host.cmd_call(refused, {}, client_factory=_FakeClient)
        assert error_code(exc_info.value) == "direct_route_refused"

    for refused_neon in ("launch", "fork", "resume", "load", "send", "close"):
        with pytest.raises(ValueError) as exc_info:
            claude_host.cmd_call("antigravity", {"operation": refused_neon}, client_factory=_FakeClient)
        assert error_code(exc_info.value) == "direct_route_refused"


def test_interrupt_all_requires_attested_tripwire(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Host.interrupt_all refuses missing socket, failed attestation, wrong unit, or authority param; interrupts live handles."""
    h = _make_host(tmp_path)
    try:
        # 1. Missing peer_sock -> caller_refused.
        with pytest.raises(host_mod.SendBusy) as exc_info:
            asyncio.run(h.dispatch({"method": "interrupt_all", "params": {"reason": "trip"}}))
        assert exc_info.value.code == "caller_refused"

        # 2. Unexpected authority string is rejected (zero authority parameter exists).
        with pytest.raises(host_mod.SendBusy, match="unexpected keyword argument 'authority'"):
            asyncio.run(
                h.dispatch(
                    {"method": "interrupt_all", "params": {"reason": "trip", "authority": "manual"}},
                    peer_sock=object(),
                )
            )

        # 3. Wrong peer unit (e.g. job:oc-login-watch) -> caller_refused.
        monkeypatch.setattr(
            engine_identity,
            "attested_peer_unit",
            lambda _sock, *, required_act=None, config_path=None: ("job", "oc-login-watch"),
        )
        with pytest.raises(host_mod.SendBusy) as exc_info:
            asyncio.run(
                h.dispatch({"method": "interrupt_all", "params": {"reason": "trip"}}, peer_sock=object())
            )
        assert exc_info.value.code == "caller_refused"

        # 4. Attestation refusal -> caller_refused.
        def _deny(_sock, *, required_act=None, config_path=None):
            raise engine_identity.IdentityRefused("act_not_listed", "not permitted")

        monkeypatch.setattr(engine_identity, "attested_peer_unit", _deny)
        with pytest.raises(host_mod.SendBusy) as exc_info:
            asyncio.run(
                h.dispatch({"method": "interrupt_all", "params": {"reason": "trip"}}, peer_sock=object())
            )
        assert exc_info.value.code == "caller_refused"

        # 5. Attested job:oc-tripwire (required_act='interrupt_all') interrupts live open sessions & is idempotent.
        seen_acts: list[str | None] = []

        def _allow(_sock, *, required_act=None, config_path=None):
            seen_acts.append(required_act)
            return ("job", "oc-tripwire")

        monkeypatch.setattr(engine_identity, "attested_peer_unit", _allow)

        sent_controls: list[tuple[str, str, dict[str, Any]]] = []

        class _LiveSession:
            def __init__(self, eid: str, *, alive: bool = True, known_stream: bool = True) -> None:
                self.execution_id = eid
                self.generation = 1
                self.process = SimpleNamespace(returncode=None if alive else 0)
                self.input_stream_known = known_stream

            async def run_control(self, subtype: str, req: dict[str, Any]) -> dict[str, Any]:
                sent_controls.append((self.execution_id, subtype, dict(req)))
                return {"ok": True}

        h.sessions["a"] = _LiveSession("cc-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")  # type: ignore[assignment]
        h.sessions["b"] = _LiveSession("cc-bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", alive=False)  # type: ignore[assignment]
        h.sessions["c"] = _LiveSession("cc-cccccccc-cccc-cccc-cccc-cccccccccccc", known_stream=False)  # type: ignore[assignment]

        res = asyncio.run(
            h.dispatch({"method": "interrupt_all", "params": {"reason": "sentinel tripped"}}, peer_sock=object())
        )
        assert seen_acts == ["interrupt_all"]
        assert res["ok"] is False  # session c had input_stream_not_known
        assert res["interrupted"] == ["cc-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"]
        assert len(res["errors"]) == 1
        assert res["errors"][0]["execution_id"] == "cc-cccccccc-cccc-cccc-cccc-cccccccccccc"
        assert res["errors"][0]["code"] == "input_stream_not_known"
        assert sent_controls == [
            ("cc-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "interrupt", {"cancel_queued": True})
        ]

        # Idempotent clean case when all live sessions have known input streams.
        del h.sessions["c"]
        res2 = asyncio.run(
            h.dispatch({"method": "interrupt_all", "params": {"reason": "retry"}}, peer_sock=object())
        )
        assert res2 == {
            "ok": True,
            "interrupted": ["cc-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"],
            "errors": [],
        }
    finally:
        _close_host(h)


def test_interrupt_all_peer_pidfd_only_no_peercred_fallback() -> None:
    """Host.interrupt_all delegates strictly to engine.identity.attested_peer_unit (SO_PEERPIDFD, zero SO_PEERCRED)."""
    import inspect

    src = inspect.getsource(host_mod.Host.interrupt_all)
    assert "attested_peer_unit" in src
    assert 'required_act="interrupt_all"' in src
    assert "SO_PEERCRED" not in src
    assert "attested_unit(" not in src


def test_interrupt_all_reply_and_refusals_match_unit8(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reply shape is strictly {ok, interrupted, errors} and refusal code is caller_refused."""
    h = _make_host(tmp_path)
    try:
        monkeypatch.setattr(
            engine_identity,
            "attested_peer_unit",
            lambda _sock, *, required_act=None, config_path=None: ("job", "oc-tripwire"),
        )
        reply = asyncio.run(
            h.dispatch({"method": "interrupt_all", "params": {"reason": "drill"}}, peer_sock=object())
        )
        assert set(reply.keys()) == {"ok", "interrupted", "errors"}
        assert reply == {"ok": True, "interrupted": [], "errors": []}
    finally:
        _close_host(h)


def test_route_coverage_ast_caller_registry() -> None:
    """AST scan over all production scripts/*.py proves ONLY the declared caller allowlist invokes direct start/resume routes.

    Allowlist (`10-s10:101-107, 379`, `SE-D2D3-19/-20`):
    - Unit 2 U2-P5: `scripts/oc_seat.py`, `scripts/oc_launch.py`
    - Unit 3 U3-P10 cold bootstrap: `scripts/claude_manager_headless.py`
    - Unit 3 U3-P17 crash recovery: `scripts/oc_session_recover.py`
    - Private internal host adapters (called strictly by U2-P5): `scripts/oc_claude.py::_host_launch`,
      `scripts/oc_agy.py::_host_resume_frontend`
    - Host core implementation itself: `scripts/claude_headless/host.py`, `scripts/claude_headless/antigravity.py`
    """
    allowed_production_files = {
        "scripts/oc_seat.py",
        "scripts/oc_launch.py",
        "scripts/claude_manager_headless.py",
        "scripts/oc_session_recover.py",
        "scripts/claude_headless/host.py",
        "scripts/claude_headless/antigravity.py",
        "scripts/oc_claude.py",  # checked below: ONLY inside private _host_launch
        "scripts/oc_agy.py",  # checked below: ONLY inside private _host_resume_frontend
    }

    direct_host_verbs = {"launch", "resume"}
    direct_neon_ops = {"launch", "fork", "resume", "load"}
    direct_private_adapters = {"_host_launch", "_host_resume_frontend"}

    violations: list[str] = []

    for path in sorted(SCRIPTS.rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        name = path.name
        if name.startswith("test_") or name == "conftest.py" or "/tests/" in rel:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)

        def _visit_fn_or_module(node: ast.AST, enclosing_fn: str | None) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _visit_fn_or_module(child, child.name)
                    continue
                if isinstance(child, ast.Call):
                    hit_reason: str | None = None
                    func = child.func
                    func_name = (
                        func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
                    )
                    if func_name in direct_private_adapters:
                        hit_reason = f"calls private adapter {func_name}"
                    elif func_name in ("call", "acall", "request"):
                        if child.args and isinstance(child.args[0], ast.Constant):
                            verb = child.args[0].value
                            if verb in direct_host_verbs:
                                hit_reason = f"calls host {verb!r}"
                            elif verb == "antigravity":
                                for kw in child.keywords:
                                    if (
                                        kw.arg == "operation"
                                        and isinstance(kw.value, ast.Constant)
                                        and kw.value.value in direct_neon_ops
                                    ):
                                        hit_reason = f"calls host antigravity operation={kw.value.value!r}"
                    if hit_reason is not None:
                        if rel not in allowed_production_files:
                            violations.append(f"{rel}:{getattr(child, 'lineno', '?')} ({enclosing_fn}): {hit_reason}")
                        elif rel == "scripts/oc_claude.py" and enclosing_fn != "_host_launch":
                            violations.append(
                                f"{rel}:{getattr(child, 'lineno', '?')} ({enclosing_fn}): direct host call outside _host_launch"
                            )
                        elif rel == "scripts/oc_agy.py" and enclosing_fn != "_host_resume_frontend":
                            violations.append(
                                f"{rel}:{getattr(child, 'lineno', '?')} ({enclosing_fn}): direct host call outside _host_resume_frontend"
                            )
                _visit_fn_or_module(child, enclosing_fn)

        _visit_fn_or_module(tree, None)

    assert violations == [], "Unregistered direct start/resume/fork/load callers found:\n" + "\n".join(violations)
