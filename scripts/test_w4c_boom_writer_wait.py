"""Immutable W4-C rev 2 acceptance tests for typed writer failures and SQLite waiters."""
from __future__ import annotations

import ast
from contextlib import nullcontext
import copy
import hashlib
import io
import json
import os
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest

from test_engine_boom import (Clock, EFFORT, MODEL, P, U, boot, claim, cli, key, lab,
                              live_witness, publish, room, row, update)


def writer_module():
    import note_writer
    return note_writer


@pytest.mark.parametrize("case", [
    "cold success", "cold 404", "http 502", "transport", "empty text", "budget", "catalog exception",
    "catalog shape", "route mismatch", "gone", "invalid request", "claude spawn", "claude empty",
])
def test_note_writer_detail_code_preserves_cold_404_replay(lab, monkeypatch, case):
    native = writer_module()
    import claude_crunch
    import oc_client
    # Three-argument callers retain their exception, status and message unchanged.
    old = native.WriterError(502, "opencode", "An arbitrary old message.")
    assert old.detail_code is None
    assert (old.code, old.status, str(old)) == (502, "opencode", "An arbitrary old message.")
    monkeypatch.setattr(claude_crunch, "_read", lambda: {"sealed_opencode": True})
    cold = {"_tag": "ModelNotFoundError", "providerID": "openai", "modelID": "gpt-6.1-sol"}
    model = {"providerID": "openai", "id": "gpt-6.1-sol", "enabled": True}
    clock, calls, catalogs = Clock(0), [], []
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(lab.root / "base config"))
    monkeypatch.setattr(native.time, "sleep", clock.sleep)

    def request(method, path, body=None, timeout=60):
        assert method == "POST" and path == "/api/experimental/generate/text"
        assert 0 < timeout <= 2 - clock()
        calls.append((copy.deepcopy(body), timeout))
        if case == "transport":
            raise OSError("The fixture connection failed.")
        if case == "http 502":
            return 502, {"message": "An unrelated refusal."}
        if case == "empty text":
            return 200, {"text": " \n"}
        if case == "cold success" and len(calls) == 2:
            return 200, {"text": "The same account after readiness."}
        return 404, cold

    def models(directory=None, *, timeout=60):
        assert directory == str(lab.root / "base config")
        assert 0 < timeout <= 2 - clock()
        catalogs.append(timeout)
        if case == "catalog exception":
            raise OSError("The catalog fixture failed.")
        if case == "catalog shape":
            return {}
        if case == "budget":
            clock.now += timeout
            return [model]
        return [model] if len(catalogs) >= 2 else [dict(model, enabled=False)]

    monkeypatch.setattr(oc_client, "oc_request", request)
    monkeypatch.setattr(oc_client, "oc_models", models)
    route = native.OpenCodeRoute(MODEL)
    options = dict(route=route, clock=clock, limit=2)
    expected = {
        "cold 404": "opencode_model_not_ready_404", "http 502": "opencode_http_502",
        "transport": "opencode_transport_error", "empty text": "opencode_empty_text",
        "budget": "opencode_budget_exhausted", "catalog exception": "opencode_catalog_unreadable",
        "catalog shape": "opencode_catalog_unreadable", "route mismatch": "writer_route_mismatch",
        "gone": "writer_cancelled_gone", "invalid request": "writer_invalid_request",
        "claude spawn": "claude_cli_failed", "claude empty": "claude_empty_text",
    }
    if case == "route mismatch":
        options["route"] = native.OpenCodeRoute("another/model")
    if case == "gone":
        options["gone"] = lambda: True
    if case.startswith("claude"):
        options["route"] = native.WriterRoute(MappingProxyType({"label": "fixture", "config_dir": None}))
        options["gate"] = lambda **kwargs: nullcontext()
        options["workdir"] = lab.scratch / "claude"
        monkeypatch.setattr(native, "environment", lambda *args: {})
        if case == "claude spawn":
            def popen(*args, **kwargs):
                raise OSError("The fixture CLI is missing.")
        else:
            class Process:
                def __init__(self):
                    self.stdin = io.BytesIO()
                    frames = [
                        {"type": "system", "subtype": "init", "apiKeySource": "none", "tools": [], "mcp_servers": []},
                        {"type": "result", "subtype": "success", "is_error": False, "result": ""},
                    ]
                    self.stdout = io.BytesIO("".join(json.dumps(frame) + "\n" for frame in frames).encode())
                    self.returncode = 0
                    self.pid = 1

                def wait(self, **kwargs):
                    return 0

                def poll(self):
                    return 0

            popen = lambda *args, **kwargs: Process()
            monkeypatch.setattr(native, "stop", lambda process: None)
        monkeypatch.setattr(native.subprocess, "Popen", popen)
    selected_model = "claude-opus-5-5" if case.startswith("claude") else MODEL
    if case == "cold success":
        result = native.write("System instructions.", "The source material.", selected_model, EFFORT, **options)
        assert result["text"] == "The same account after readiness."
        assert len(calls) == len(catalogs) == 2
        assert calls[0][0] == calls[1][0]
        assert calls[1][1] < calls[0][1] and clock() == 0.25
        assert result["route"]["stateless"] and result["route"]["tools"] == 0
    else:
        with pytest.raises(native.WriterError) as caught:
            native.write("System instructions.", "" if case == "invalid request" else "The source material.",
                         selected_model, EFFORT, **options)
        assert caught.value.detail_code == expected[case]
        if case == "cold 404":
            assert len(calls) == 2 and calls[0][0] == calls[1][0]
        if case in ("http 502", "transport", "empty text"):
            assert len(calls) == 1 and catalogs == []
        if case == "budget":
            assert len(calls) == 1 and clock() == 2
    # Only detail_code expressions at WriterError sites may alter the preserved
    # cold-readiness loop. Ignore those additive arguments, not its control flow.
    source = ast.parse(Path(native.__file__).read_text(encoding="utf-8"))
    for call in ast.walk(source):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "WriterError":
            assert any(argument.arg == "detail_code" for argument in call.keywords), call.lineno
    definition = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                      and node.name == "_write_opencode")
    loops = [node for node in definition.body if isinstance(node, ast.For)]
    assert len(loops) == 1 and ast.unparse(loops[0].iter) == "range(2)"
    assert sum(isinstance(node, ast.While) and isinstance(node.test, ast.Constant) and node.test.value is True
               for node in ast.walk(loops[0])) == 1
    normalized = copy.deepcopy(loops[0])
    for node in ast.walk(normalized):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "WriterError":
            node.keywords = [argument for argument in node.keywords if argument.arg != "detail_code"]
    assert hashlib.sha256(ast.dump(normalized, include_attributes=False).encode()).hexdigest() == (
        "7d5f2cf98bf8ff44c77f16b1cb92154f900b9b5a8bbecfce6b314c0095c1aa52")


def test_summarize_one_returns_typed_error_code_no_prose_parse(lab, monkeypatch):
    native = writer_module()
    import oc_view_summary as summary
    error = native.WriterError(502, "opencode", "Arbitrary unrelated text.",
                               detail_code="opencode_model_not_ready_404")

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(native, "write", fail)
    monkeypatch.setattr(summary, "_writer", lambda: native)
    result = summary.summarize_one("Fixture material.", MODEL, EFFORT)
    assert result["error_code"] == "opencode_model_not_ready_404"
    assert result["error"] == "Arbitrary unrelated text." and result["status"] == "unavailable"
    error = native.WriterError(502, "opencode", "404 ModelNotFoundError is only prose here.")
    assert summary.summarize_one("Fixture material.", MODEL, EFFORT)["error_code"] == "writer_opencode"
    error = RuntimeError("404 ModelNotFoundError is still only prose.")
    result = summary.summarize_one("Fixture material.", MODEL, EFFORT)
    assert result["error_code"] == "writer_unexpected_error" and result["error"] == "The summary writer failed"


@pytest.mark.parametrize("ending", ["published", "not_needed", "superseded", "failed", "cancelled",
                                    "dead", "pending", "handed"])
def test_boom_wait_reads_room_registers_waiter_no_run_json(lab, monkeypatch, ending):
    boom = boot(lab)
    import oc_socket_wait as wait
    from engine.room import Room
    identifier = "1" * 32
    claim(lab, identifier)
    boom.attach_owner(identifier, *live_witness())
    marker = "```yaml\nboom_view_run:\n  schema_version: 1\n  run_id: " + identifier + (
        "\n  mode: summary\n  target: " + json.dumps(P) + "\n```\n")
    reads, witnessed = [], []
    real_query = Room.boom_run

    def query(self, target):
        reads.append(target)
        waiters = lab.store.read("SELECT * FROM prog_boom_waiters WHERE run_id=?", (identifier,))
        # The registration helper may resolve its run before it has inserted the
        # witness. The subsequent real polling read must see the durable row.
        if not waiters:
            return real_query(self, target)
        assert len(waiters) == 1
        witnessed.append(True)
        if len(witnessed) == 1:
            if ending == "published":
                publish(lab, identifier)
            elif ending == "not_needed":
                boom.finish_no_generation(identifier)
            elif ending == "superseded":
                update(lab, "prog_boom_runs", "run_id=?", (identifier,),
                       state="ready", publication_state="superseded")
            elif ending == "failed":
                boom.record_failure(identifier, failed_stage="writer", error_code="opencode_http_502",
                                    error_detail="The writer failed.")
            elif ending == "cancelled":
                update(lab, "prog_boom_runs", "run_id=?", (identifier,), state="cancelled")
            elif ending == "dead":
                update(lab, "prog_boom_runs", "run_id=?", (identifier,), owner_boot_id="a different boot")
        return real_query(self, target)

    monkeypatch.setattr(Room, "boom_run", query)
    real_open = Path.open

    def open_path(path, *args, **kwargs):
        assert path.name != "run.json", "The waiter opened retired JSON authority."
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    clock = Clock(0)
    result = wait.boom_wait("[ap:WAIT11]", 0, read=lambda: marker, out=lambda *args: None,
                            clock=clock, sleep=clock.sleep,
                            superseded=(lambda: "A new owner took over.") if ending == "handed" else None)
    assert result == (9 if ending == "handed" else 2 if ending == "pending"
                      else 4 if ending in ("failed", "cancelled", "dead") else 0)
    assert witnessed or ending == "handed"
    assert not lab.store.read("SELECT * FROM prog_boom_waiters")
    assert not list(lab.root.rglob("run.json")) and not list(lab.scratch.rglob("run.json"))


def test_oc_view_operation_id_and_pre_migration_exit_75(lab, monkeypatch, capsys):
    # The real CLI parser must accept the new flag; it is not a mock parser.
    import oc_view
    import oc_view_now
    from engine.room import Room
    boot(lab, migrated=False)
    calls = []

    async def now(args):
        calls.append(args.operation_id)
        with room(lab) as reader:
            answer = reader.boom(P)
        if not answer["ok"]:
            lab.boom.require_migrated()
        return 0

    with monkeypatch.context() as patch:
        patch.setattr(oc_view_now, "run_now", now)
        code = cli(oc_view.main, [P, "-v", "--json", "--operation-id", "operation-view-1"])
        assert code == 75 and calls == ["operation-view-1"]
        output = capsys.readouterr()
        assert "boom_migration_pending" in output.out + output.err
        assert cli(oc_view.main, [P, "-v", "--json", "--operation-id", "bad id"]) == 2
        assert calls == ["operation-view-1"]
    # Independently exercise run_now's real error propagation, without host reads.
    async def not_migrated(*args, **kwargs):
        lab.boom.require_migrated()
    monkeypatch.setattr(oc_view_now, "build_now", not_migrated)
    assert cli(oc_view.main, [P, "-v", "--json", "--operation-id", "operation-view-2"]) == 75
