"""WO-3 core forcing tests: scripts/oc_client.py and scripts/oc_preflight.py impose no unapproved HTTP/subprocess timeouts."""
from __future__ import annotations

import argparse
import ast
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_client
import oc_preflight
from _test_u3_host_fixture import open_union_engine_store
from engine.room import Room
from engine.state import programs as state_programs, sessions as state_sessions, start_write_modules


class _FakeHTTPResponse:
    def __init__(self, payload: object, status: int = 200) -> None:
        self._raw = json.dumps(payload).encode("utf-8") if payload is not None else b""
        self.status = status

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


def _patch_client_transport(monkeypatch: pytest.MonkeyPatch, responder):
    calls: list[tuple[str, str, dict]] = []

    def _fake_urlopen(req, **kwargs):
        calls.append((req.get_method(), req.full_url, dict(kwargs)))
        payload, status = responder(req)
        return _FakeHTTPResponse(payload, status=status)

    monkeypatch.setattr(oc_client, "_base_url", lambda *, base_url=None: base_url or "http://127.0.0.1:4096")
    monkeypatch.setattr(oc_client, "auth_header", lambda *, password=None: "Basic dGVzdDp0ZXN0")
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    return calls


def test_oc_client_shared_boundaries_and_wrappers_pass_no_timeout_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    def _responder(req):
        url = req.full_url
        if url.endswith("/api/session/active"):
            return {"data": {"ses_1": {"running": True}}}, 200
        if "/api/session/ses_1/inbox" in url:
            return {"data": [{"id": "msg_1"}]}, 200
        if url.endswith("/api/mcp") or "/api/model" in url:
            return {"data": []}, 200
        if "/api/session?" in url or "/message?" in url:
            return {"data": [{"id": "item_1"}], "cursor": {}}, 200
        if "/api/shell/" in url:
            return None, 204
        return {"data": {"id": "ses_1", "version": "2.4.5"}}, 200

    calls = _patch_client_transport(monkeypatch, _responder)

    assert oc_client.oc_raw("GET", "/api/info")[0] == 200
    assert oc_client.oc_request("GET", "/api/info")[0] == 200
    assert oc_client.oc_call("GET", "/api/info")["version"] == "2.4.5"
    assert oc_client.oc_get("/api/info")["version"] == "2.4.5"
    assert oc_client.oc_list("/api/session", {"limit": 10}) == [{"id": "item_1"}]
    assert oc_client.oc_create_session(title="t", model={"providerID": "openai", "id": "gpt-6"})[0] == 200
    assert oc_client.oc_update_session("ses_1", title="t2")[0] == 200
    assert oc_client.oc_prompt("ses_1", "hello", delivery="steer")[0] == 200
    assert oc_client.oc_interrupt("ses_1")[0] == 200
    assert oc_client.oc_delete_shell("sh_1", "/tmp")["deleted"] is True
    assert oc_client.oc_info()["version"] == "2.4.5"
    assert oc_client.oc_sessions() == [{"id": "item_1"}]
    assert oc_client.oc_session("ses_1")["id"] == "ses_1"
    assert oc_client.oc_status() == (True, {"ses_1": "busy"})
    assert oc_client.oc_messages("ses_1") == [{"id": "item_1"}]
    assert oc_client.oc_recent_messages("ses_1", n=5) == [{"id": "item_1"}]
    assert oc_client.oc_inbox("ses_1") == [{"id": "msg_1"}]
    assert oc_client.oc_fork("ses_1")[0] == 200
    assert oc_client.oc_delete("ses_1")[0] == 200
    assert oc_client.oc_switch_agent("ses_1", "quick")[0] == 200
    assert oc_client.oc_switch_model("ses_1", {"providerID": "openai", "id": "gpt-6"})[0] == 200
    assert oc_client.oc_mcp() == []
    assert oc_client.oc_models() == []

    assert len(calls) == 23
    for method, url, kwargs in calls:
        assert "timeout" not in kwargs, f"{method} {url} unexpectedly passed timeout={kwargs.get('timeout')!r}"


def test_oc_client_explicit_timeout_passthrough_and_none_compatibility(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_client_transport(monkeypatch, lambda _req: ({"data": []}, 200))

    oc_client.oc_raw("GET", "/api/info", timeout=None)
    oc_client.oc_request("GET", "/api/info", timeout=None)
    oc_client.oc_get("/api/info", timeout=None)
    oc_client.oc_interrupt("ses_1", timeout=None)
    oc_client.oc_delete_shell("sh_1", timeout=None)
    oc_client.oc_models(timeout=None)
    assert all("timeout" not in kwargs for _, _, kwargs in calls)

    calls.clear()
    oc_client.oc_raw("GET", "/api/info", timeout=12.5)
    oc_client.oc_request("GET", "/api/info", timeout=9.0)
    oc_client.oc_call("GET", "/api/info", timeout=7.5)
    oc_client.oc_get("/api/info", timeout=6.0)
    oc_client.oc_interrupt("ses_1", timeout=15.0)
    oc_client.oc_delete_shell("sh_1", timeout=8.0)
    oc_client.oc_models(timeout=11.0)
    assert [kwargs.get("timeout") for _, _, kwargs in calls] == [12.5, 9.0, 7.5, 6.0, 15.0, 8.0, 11.0]


def test_oc_list_handles_none_timeout_and_deadline_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    page_num = 0

    def _paged(req):
        nonlocal page_num
        page_num += 1
        if page_num == 1:
            return {"data": [{"id": "a"}, {"id": "b"}], "cursor": {"next": "cur2"}}, 200
        return {"data": [{"id": "c"}], "cursor": {}}, 200

    calls = _patch_client_transport(monkeypatch, _paged)
    rows = oc_client.oc_list("/api/session", {"limit": 2}, timeout=None, deadline=None)
    assert rows == [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert len(calls) == 2
    assert all("timeout" not in kwargs for _, _, kwargs in calls)

    # Deadline without explicit timeout passes remaining positive budget.
    calls.clear()
    page_num = 0
    rows_d = oc_client.oc_list("/api/session", {"limit": 2}, timeout=None, deadline=time.monotonic() + 30.0)
    assert rows_d == [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert all(isinstance(kwargs.get("timeout"), float) and kwargs["timeout"] > 0 for _, _, kwargs in calls)

    # Expired deadline or non-positive explicit timeout raises TimeoutError cleanly.
    with pytest.raises(TimeoutError, match="deadline exceeded"):
        oc_client.oc_list("/api/session", timeout=None, deadline=time.monotonic() - 1.0)
    with pytest.raises(TimeoutError, match="deadline exceeded"):
        oc_client.oc_list("/api/session", timeout=0, deadline=None)


def test_windows_password_and_preflight_wsl_subprocesses_omit_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    sub_calls: list[tuple[list[str], dict]] = []

    def _fake_run(cmd, **kwargs):
        sub_calls.append((list(cmd), dict(kwargs)))
        if "service.json" in " ".join(cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout=b'{"password":"win-pw"}', stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(subprocess, "run", _fake_run)

    assert oc_client._password() == "win-pw"
    status, detail = oc_preflight.check_file("/home/daniel347x/example.txt")
    assert status == "ok" and "exists in WSL" in detail
    assert len(sub_calls) == 2
    for cmd, kwargs in sub_calls:
        assert "timeout" not in kwargs, f"subprocess {cmd!r} unexpectedly passed timeout={kwargs.get('timeout')!r}"


def test_oc_preflight_run_calls_opencode_without_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    store = open_union_engine_store()
    with store.write(start_write_modules()) as tx:
        state_sessions.start(
            tx,
            core_row={
                "id": "ses_pf_mgr",
                "engine": "opencode",
                "program": None,
                "socket": None,
                "parent": None,
                "role": "manager",
                "model": None,
                "requested_model": "openai/gpt-6",
                "generation": None,
                "pid": None,
                "pid_start": None,
                "boot_id": None,
                "binding_sha256": None,
                "spool": None,
                "read_offset": None,
                "seat": "role:primary",
                "holds_seat": 0,
                "covered_seq": 0,
                "program_kind": "freestanding",
                "run_dir": None,
                "close_on_done": 0,
            },
        )
        state_programs.birth(
            tx,
            id="[ap:PF1001]",
            kind="full",
            title="Preflight timeout test",
            started_by="ses_pf_mgr",
            excluded_families=[],
            env={},
        )
    room = Room.over(store)

    def _responder(req):
        if req.full_url.endswith("/api/info"):
            return {"data": {"version": "2.4.5", "pid": 1234}}, 200
        if req.full_url.endswith("/api/mcp"):
            return {"data": [{"name": "workflowy", "status": {"status": "connected"}}]}, 200
        return {"data": {}}, 200

    calls = _patch_client_transport(monkeypatch, _responder)
    args = argparse.Namespace(
        program="[ap:PF1001]",
        tabs=None,
        estates=None,
        no_estates=True,
        worker_clauses=None,
        no_worker_clauses=True,
        conductor_clauses=None,
        no_conductor_clauses=True,
        no_seats=True,
        attachments=None,
        no_attachments=True,
        brief=None,
        authority=None,
        model=None,
        variant=None,
        no_workflowy=True,
        no_probe_modes=True,
    )
    try:
        rc = asyncio.run(oc_preflight.run(args, room=room))
    finally:
        store.close()
    assert rc == 0
    assert [url.rsplit("/", 1)[-1] for _, url, _ in calls] == ["info", "mcp"]
    assert all("timeout" not in kwargs for _, _, kwargs in calls)


def test_source_ast_has_no_unapproved_numeric_timeouts_in_oc_client_and_oc_preflight() -> None:
    def _numeric_timeout_sites(path: Path) -> list[tuple[str, int, object]]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        hits: list[tuple[str, int, object]] = []

        def _visit(node: ast.AST, fn_name: str) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_name = node.name
                all_args = list(node.args.posonlyargs) + list(node.args.args)
                offset = len(all_args) - len(node.args.defaults)
                for idx, default in enumerate(node.args.defaults):
                    arg = all_args[offset + idx]
                    if arg.arg == "timeout" and isinstance(default, ast.Constant) and isinstance(default.value, (int, float)):
                        hits.append((fn_name, default.lineno, default.value))
                for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults):
                    if arg.arg == "timeout" and isinstance(default, ast.Constant) and isinstance(default.value, (int, float)):
                        hits.append((fn_name, default.lineno, default.value))
            elif isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "timeout" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, (int, float)):
                        hits.append((fn_name, kw.value.lineno, kw.value.value))
            for child in ast.iter_child_nodes(node):
                _visit(child, fn_name)

        _visit(tree, "<module>")
        return hits

    client_hits = _numeric_timeout_sites(SCRIPTS / "oc_client.py")
    assert [(fn, val) for fn, _line, val in client_hits] == [("oc_wait", 3600)]

    preflight_hits = _numeric_timeout_sites(SCRIPTS / "oc_preflight.py")
    assert preflight_hits == []
