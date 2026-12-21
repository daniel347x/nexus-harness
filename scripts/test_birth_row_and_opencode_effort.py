"""Phase A real-owner regressions for codebook/validator parity, Class A programmatic rows,
OpenCode effort persistence, inherited fork facts, and executed fork --base --variant overrides.

Every test uses real private SQLite stores, real Room, real F1 X1, real background_seat_policy,
real allocator_providers, and a strict loopback OpenCode HTTP server returning genuine empty 204
No Content on valid Model.Ref POST /api/session/<id>/model. Zero live services, zero live store.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import types
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PANE = REPO / "transcription-pane"
for _p in (str(SCRIPTS), str(PANE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import allocator_providers  # noqa: E402
import background_seat_policy  # noqa: E402
import model_catalog  # noqa: E402
import oc_backend  # noqa: E402
import oc_client  # noqa: E402
import oc_engine  # noqa: E402
import oc_handoff  # noqa: E402
import oc_launch  # noqa: E402
import oc_relay  # noqa: E402
import oc_seat  # noqa: E402
import oc_usage_grok  # noqa: E402
import transport_routes  # noqa: E402
from engine import identity  # noqa: E402
from engine.alloc.store import Allocator  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.neon_gate import store as neon_gate_store  # noqa: E402
from engine.operations import schema as operations_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, programs as state_programs, schema as state_schema, sessions as state_sessions, start_write_modules  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
        "openai/gpt-6.1-sol": {"family": "openai"},
        "openai/gpt-6-sol": {"family": "openai"},
        "openrouter/zai-org/glm-5.3": {"family": "glm"},
        "openrouter/anthropic/claude-opus-5.5": {"family": "claude"},
        "xai/grok-4.8": {"family": "grok"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


def _open_store(tmp_path: Path | None = None) -> tuple[Store, Room]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True) if tmp_path is not None else Store.memory()
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    refusals_schema.ensure(store)
    app_schema.ensure(store)
    operations_schema.ensure(store)
    neon_gate_store.ensure(store)
    Allocator(store)
    return store, Room.over(store)


def _seed_caller_and_program(store: Store, *, prog_id: str = "[ap:PRG901]") -> None:
    b_hash = hashlib.sha256(b"bind-phase-a").hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, requested_model, program_kind, close_on_done,
                seat, seat_number, holds_seat, covered_seq, started_at
            ) VALUES (
                'ses_mgr_root', 'opencode', 'manager', 'openai/gpt-6.1-sol', 'freestanding', 0,
                'role:primary', 1, 1, 0, 100.0
            )"""
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, requested_model, generation, boot_id, binding_sha256,
                run_dir, cwd, effort, program_kind, close_on_done, holds_seat, covered_seq, started_at
            ) VALUES (
                'agy-11111111-1111-4111-8111-111111111111', 'antigravity', 'worker', 'antigravity/gemini-4-neon',
                'antigravity/gemini-4-neon', 1, 'boot-1', ?, '/tmp/r', '/tmp/cwd', 'high',
                'freestanding', 0, 0, 0, 100.0
            )""",
            (b_hash,),
        )
        state_programs.birth(
            tx,
            id=prog_id,
            kind="full",
            title="Phase A Test Program",
            started_by="ses_mgr_root",
            excluded_families=[],
            env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
            now=100.0,
        )
    neon_gate_store.set_gate(
        store,
        state="open",
        expected_version=0,
        caller="ses_mgr_root",
        env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
        now=100.0,
    )


class _StrictLoopbackOpenCode:
    """Strict loopback OpenCode v2.5.1 server accepting Model.Ref and answering genuine 204 No Content."""

    def __init__(self, *, password: str = "phase-a-secret", switch_status: int = 204, models_body: Any = None):
        self.password = password
        self.switch_status = switch_status
        self.models_body = models_body if models_body is not None else {"data": []}
        self.requests: list[tuple[str, str, Any]] = []
        self.expected_auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                pass

            def _check_auth(self) -> bool:
                if self.headers.get("Authorization") != parent.expected_auth:
                    self.send_response(401)
                    self.end_headers()
                    return False
                return True

            def do_GET(self):
                if not self._check_auth():
                    return
                parent.requests.append(("GET", self.path, None))
                if self.path.startswith("/api/model"):
                    if isinstance(parent.models_body, bytes):
                        raw = parent.models_body
                    else:
                        raw = json.dumps(parent.models_body).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if not self._check_auth():
                    return
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                parsed = json.loads(raw.decode("utf-8")) if raw else None
                parent.requests.append(("POST", self.path, parsed))
                if self.path.startswith("/api/session/") and self.path.endswith("/model"):
                    model_obj = parsed.get("model") if isinstance(parsed, dict) else None
                    valid = (
                        isinstance(model_obj, dict)
                        and isinstance(model_obj.get("providerID"), str) and bool(model_obj["providerID"].strip())
                        and isinstance(model_obj.get("id"), str) and bool(model_obj["id"].strip())
                        and ("variant" not in model_obj or (isinstance(model_obj["variant"], str) and bool(model_obj["variant"].strip())))
                    )
                    if not valid:
                        err = json.dumps({"_tag": "InvalidRequestError", "message": "model must be Model.Ref object"}).encode()
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err)))
                        self.end_headers()
                        self.wfile.write(err)
                        return
                    if parent.switch_status == 204:
                        self.send_response(204)
                        self.end_headers()
                        return
                    err = json.dumps({"_tag": "InternalError", "message": f"forced {parent.switch_status}"}).encode()
                    self.send_response(parent.switch_status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                self.send_response(404)
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address
        return f"http://{host}:{port}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


# --------------------------------------------------------------------------- provenance + codebook + validator


def test_imports_resolve_inside_worktree():
    repo_root = str(REPO.resolve())
    for mod in (
        allocator_providers, background_seat_policy, oc_client, oc_seat,
        oc_launch, oc_handoff, oc_engine, oc_usage_grok, oc_relay, state_sessions,
    ):
        resolved = str(Path(mod.__file__).resolve())
        assert resolved.startswith(repo_root), f"{mod.__name__} imported outside worktree: {resolved}"


def test_codebook_has_three_new_foreground_rows_and_shared_validator():
    rows = allocator_providers.declared_rows()
    for code in ("PROMPT_AUTHOR", "MANAGER.sub", "MGR_TOOL.note_writer"):
        assert code in rows, f"missing codebook code {code}"
        assert rows[code] is False, f"{code} must be foreground (False)"
        assert allocator_providers.validate_row(code) is False

    assert allocator_providers.validate_row("MGR_TOOL") is True
    for bad in (None, "", "BUILD.fake", 123, " PROMPT_AUTHOR "):
        with pytest.raises(ValueError):
            allocator_providers.validate_row(bad)

    # background_seat_policy delegates to allocator_providers.validate_row preserving code + bool.
    assert background_seat_policy._validate_row("PROMPT_AUTHOR", rows) is False
    assert background_seat_policy._validate_row("MGR_TOOL", rows) is True
    with pytest.raises(background_seat_policy.BackgroundSeatError) as exc:
        background_seat_policy._validate_row("BUILD.fake", rows)
    assert exc.value.code == "undeclared_background_row"

    # Foreground codes admit Neon including as one-hop parent/source; MGR_TOOL refuses Neon.
    for fg in ("PROMPT_AUTHOR", "MANAGER.sub", "MGR_TOOL.note_writer", "CONDUCTOR", "PREPASS.base", "CONDUCTOR.fork"):
        assert background_seat_policy.check_launch(
            backend="antigravity",
            own=background_seat_policy.Classification(row=fg, launcher="oc_seat.quick"),
            parent_row=fg,
            source_row=fg,
        ) == "foreground"
    with pytest.raises(background_seat_policy.BackgroundSeatError) as bg_exc:
        background_seat_policy.check_launch(
            backend="antigravity",
            own=background_seat_policy.Classification(row="HELPER.quick", launcher="oc_seat.quick"),
            parent_row="MGR_TOOL",
        )
    assert bg_exc.value.code == "neon_forbidden_for_background"


def test_oc_seat_cmd_rows_lists_exact_codebook_rows(capsys):
    ap = oc_seat.build_parser()
    parsed = ap.parse_args(["rows", "--json"])
    assert oc_seat.cmd_rows(parsed) == 0
    out = json.loads(capsys.readouterr().out)
    expected = allocator_providers.background_work()["rows"]
    assert out["ok"] is True
    assert out["rows"] == {k: expected[k] for k in sorted(expected)}

    parsed_txt = ap.parse_args(["rows"])
    assert oc_seat.cmd_rows(parsed_txt) == 0
    txt = capsys.readouterr().out
    assert "PROMPT_AUTHOR" in txt
    assert "MANAGER.sub" in txt
    assert "MGR_TOOL.note_writer" in txt


# --------------------------------------------------------------------------- oc_client contract


def test_oc_client_parse_model_ref_and_oc_models_fail_closed(monkeypatch):
    assert oc_client.parse_model_ref("openrouter/anthropic/claude-opus-5.5#xhigh") == {
        "providerID": "openrouter",
        "id": "anthropic/claude-opus-5.5",
        "variant": "xhigh",
    }
    for bad in ("provider/model#", "provider/model#a#b", "prov#x/model", "bare", "/model", "prov/"):
        with pytest.raises(ValueError):
            oc_client.parse_model_ref(bad)

    # oc_models fails closed on non-list or non-dict payloads (never masquerades as []).
    for bad_payload in (None, {}, "oops", [123], [{"id": "a"}, "bad"]):
        monkeypatch.setattr(oc_client, "oc_get", lambda _path, timeout=None, p=bad_payload: p)
        with pytest.raises(oc_client.OpenCodeError) as exc:
            oc_client.oc_models()
        assert exc.value.status == 502

    # Legitimate empty list passes cleanly.
    monkeypatch.setattr(oc_client, "oc_get", lambda _path, timeout=None: [])
    assert oc_client.oc_models() == []


def test_oc_client_switch_model_quotes_sid_and_accepts_204(monkeypatch):
    srv = _StrictLoopbackOpenCode(switch_status=204)
    try:
        monkeypatch.setattr(transport_routes, "opencode_base", lambda: srv.base_url)
        monkeypatch.setattr(oc_client, "_password", lambda *, password=None: srv.password)
        status, reply = oc_client.oc_switch_model(
            "ses_a/b",
            {"providerID": "openrouter", "id": "anthropic/claude-opus-5.5", "variant": "high"},
        )
        assert (status, reply) == (204, None)
        assert srv.requests == [
            (
                "POST",
                "/api/session/ses_a%2Fb/model",
                {"model": {"providerID": "openrouter", "id": "anthropic/claude-opus-5.5", "variant": "high"}},
            )
        ]
    finally:
        srv.close()


# --------------------------------------------------------------------------- core sessions.py OpenCode effort


def test_sessions_start_and_model_switch_persist_opencode_effort_and_preserve_null_resume():
    store, room = _open_store()
    try:
        _seed_caller_and_program(store)
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row={
                    "id": "ses_oc_eff_1",
                    "engine": "opencode",
                    "role": "worker",
                    "program": "[ap:PRG901]",
                    "program_kind": "program",
                    "requested_model": "openai/gpt-6.1-sol",
                    "effort": "xhigh",
                    "close_on_done": 1,
                },
                caller_check={"caller": "ses_mgr_root", "env": {"OPENCODE_SESSION_ID": "ses_mgr_root"}},
                start_args={"role": "worker", "row": "IMPL.primary"},
                catalog=_CATALOG,
                env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
                now=200.0,
            )
            # Agent with no effort (variantless model) honestly stores NULL.
            state_sessions.start(
                tx,
                core_row={
                    "id": "ses_oc_eff_none",
                    "engine": "opencode",
                    "role": "worker",
                    "program": "[ap:PRG901]",
                    "program_kind": "program",
                    "requested_model": "xai/grok-4.8",
                    "effort": None,
                    "close_on_done": 1,
                },
                caller_check={"caller": "ses_mgr_root", "env": {"OPENCODE_SESSION_ID": "ses_mgr_root"}},
                start_args={"role": "worker", "row": "IMPL.primary"},
                catalog=_CATALOG,
                env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
                now=201.0,
            )

        assert room.session("ses_oc_eff_1", live=False)["data"]["effort"] == "xhigh"
        assert room.session("ses_oc_eff_none", live=False)["data"]["effort"] is None

        # Non-canonical effort refuses invalid_argument.
        with pytest.raises(StateRefused) as bad_eff:
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_oc_eff_bad",
                        "engine": "opencode",
                        "role": "worker",
                        "program": "[ap:PRG901]",
                        "program_kind": "program",
                        "requested_model": "openai/gpt-6.1-sol",
                        "effort": "turbo",
                        "close_on_done": 1,
                    },
                    caller_check={"caller": "ses_mgr_root", "env": {"OPENCODE_SESSION_ID": "ses_mgr_root"}},
                    start_args={"role": "worker", "row": "IMPL.primary"},
                    catalog=_CATALOG,
                    env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
                    now=202.0,
                )
        assert bad_eff.value.code == "invalid_argument"

        # Two-tx switch clears effort in Tx1, writes canonical effort strictly on succeeded=True, keeps NULL on False.
        with store.write("state") as tx:
            state_sessions.begin_opencode_model_switch(
                tx, session="ses_oc_eff_1", requested_model="openai/gpt-6.1-sol", catalog=_CATALOG,
            )
        mid = room.session("ses_oc_eff_1", live=False)["data"]
        assert mid["requested_model"] is None and mid["effort"] is None

        with pytest.raises(StateRefused) as bad_sw:
            with store.write("state") as tx:
                state_sessions.complete_opencode_model_switch(
                    tx, session="ses_oc_eff_1", succeeded=True,
                    requested_model="openai/gpt-6.1-sol", effort="turbo",
                )
        assert bad_sw.value.code == "invalid_argument"

        with store.write("state") as tx:
            state_sessions.complete_opencode_model_switch(
                tx, session="ses_oc_eff_1", succeeded=False,
                requested_model="openai/gpt-6.1-sol", effort="high",
            )
        after_fail = room.session("ses_oc_eff_1", live=False)["data"]
        assert after_fail["requested_model"] is None and after_fail["effort"] is None

        with store.write("state") as tx:
            state_sessions.complete_opencode_model_switch(
                tx, session="ses_oc_eff_1", succeeded=True,
                requested_model="openai/gpt-6.1-sol", effort="medium",
            )
        after_ok = room.session("ses_oc_eff_1", live=False)["data"]
        assert after_ok["requested_model"] == "openai/gpt-6.1-sol"
        assert after_ok["effort"] == "medium"

        # Historical row IS NULL session remains resumable through next_generation.
        with store.write(start_write_modules()) as tx:
            res = state_sessions.next_generation(
                tx,
                session="agy-11111111-1111-4111-8111-111111111111",
                expected_generation=1,
                boot_id="boot-2",
                binding_sha256=hashlib.sha256(b"bind-2").hexdigest(),
                requested_model="antigravity/gemini-4-neon",
                effort="high",
                catalog=_CATALOG,
                now=300.0,
            )
        assert res["generation"] == 2
        resumed = room.session("agy-11111111-1111-4111-8111-111111111111", live=False)["data"]
        assert resumed["row"] is None
    finally:
        store.close()


# --------------------------------------------------------------------------- Class A programmatic rows + OpenCode effort


def test_class_a_launch_and_handoff_record_conductor_row_and_opencode_effort(monkeypatch):
    store, room = _open_store()
    try:
        _seed_caller_and_program(store, prog_id="[ap:PRG902]")
        created_ids = iter(["ses_cond_birth_1", "ses_cond_handoff_2"])
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: (200, {"id": next(created_ids)}))

        birth_res = oc_launch.birth_program(
            program="[ap:PRG909]",
            kind="full",
            title="New Phase A Program",
            exclusions="none",
            model="openai/gpt-6.1-sol",
            variant="xhigh",
            store=store,
            room=room,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
            no_wait=True,
            now=400.0,
        )
        cond_row = room.session(birth_res["session"], live=False)["data"]
        assert cond_row["row"] == "CONDUCTOR"
        assert cond_row["effort"] == "xhigh"

        # Handoff from that OpenCode Conductor to successor OpenCode Conductor records CONDUCTOR + variant.
        birth_mid = int(birth_res["message_id"])
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = ?, passed_seq = 1 WHERE id = ?",
                (birth_res["session"], birth_mid),
            )
        ho_res = oc_handoff.execute_handoff(
            program="[ap:PRG909]",
            covers=birth_mid,
            model="openai/gpt-6.1-sol",
            variant="high",
            store=store,
            room=room,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": birth_res["session"]},
            no_wait=True,
            now=410.0,
        )
        succ_row = room.session(ho_res["successor"], live=False)["data"]
        assert succ_row["row"] == "CONDUCTOR"
        assert succ_row["effort"] == "high"
    finally:
        store.close()


def test_class_a_seat_managers_base_self_fork_daily_grok_relay_and_note_writer(tmp_path, monkeypatch):
    store, room = _open_store(tmp_path)
    try:
        _seed_caller_and_program(store, prog_id="[ap:PRG903]")
        ids = iter([
            "ses_mgr_new_1",
            "ses_mgr_sub_1",
            "ses_base_1",
            "ses_daily_1",
            "ses_grok_1",
        ])
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: (200, {"id": next(ids)}))
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
        monkeypatch.setattr(oc_seat, "_attest_app_dan_door", lambda *_a, **_kw: "app:oc-manager-app")
        monkeypatch.setattr(identity, "attested_unit", lambda *_a, **_kw: ("app", "oc-manager-app"))
        monkeypatch.setattr(oc_seat, "_validate_engine_launch_choice", lambda eng, **kw: {
            "canonical_model": kw.get("model") or "openai/gpt-6.1-sol",
            "effort": kw.get("variant") or "high",
            "agent": kw.get("agent"),
        })

        # A3: launch_manager_session -> MANAGER + OpenCode effort
        m_res = oc_seat.launch_manager_session(
            store=store,
            room=room,
            engine="opencode",
            body="hello manager",
            m1_key="mgr:phase-a:1",
            model="openai/gpt-6.1-sol",
            requested_model="openai/gpt-6.1-sol",
            variant="high",
            attested_app_start=True,
            door="cloudflare_access:dan@example.test",
            no_wait=True,
            catalog=_CATALOG,
            now=500.0,
        )
        m_row = room.session(m_res["session"], live=False)["data"]
        assert m_row["row"] == "MANAGER"
        assert m_row["effort"] == "high"

        # A4: launch_manager_sub_session -> MANAGER.sub + OpenCode effort
        sub_res = oc_seat.launch_manager_sub_session(
            store=store,
            room=room,
            engine="opencode",
            parent_number=m_res["seat_number"],
            body="hello sub",
            m1_key="mgr-sub:phase-a:1",
            model="openai/gpt-6.1-sol",
            requested_model="openai/gpt-6.1-sol",
            variant="medium",
            door="cloudflare_access:dan@example.test",
            no_wait=True,
            catalog=_CATALOG,
            now=510.0,
        )
        sub_row = room.session(sub_res["session"], live=False)["data"]
        assert sub_row["row"] == "MANAGER.sub"
        assert sub_row["effort"] == "medium"

        # A15: cmd_create -> PREPASS.base + OpenCode effort
        monkeypatch.setattr(oc_seat, "_walk_choose_seat_and_start", lambda **kw: (
            types.SimpleNamespace(agent="sol61-high", model="openai/gpt-6.1-sol", variant="high", ladder=None, rung=None, pool=None),
            kw["start_fn"](
                types.SimpleNamespace(agent="sol61-high", model="openai/gpt-6.1-sol", variant="high", ladder=None, rung=None, pool=None),
                None,
                True,
            ),
        ))
        rec: dict[str, Any] = {}
        rc = oc_seat.cmd_create(
            argparse.Namespace(
                program="[ap:PRG903]",
                agent="sol61-high",
                model="openai/gpt-6.1-sol",
                variant="high",
                role="lead",
                manifest_ap="[ap:MAN903]",
                cwd=None,
                after_refusal=None,
                allow_gpt62=False,
                row=None,
            ),
            store=store,
            room=room,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
            manifest_text="## Manifest\n- test",
            receipt=rec,
        )
        assert rc == 0
        base_row = room.session(rec["session"], live=False)["data"]
        assert base_row["row"] == "PREPASS.base"
        assert base_row["effort"] == "high"

        # A12: oc_engine._default_start_daily_seat -> MGR_TOOL
        import oc_seat_posture
        monkeypatch.setattr(oc_seat_posture, "choose_seat", lambda **_kw: types.SimpleNamespace(
            agent="quick-sol61-high", model="openai/gpt-6.1-sol", variant="high", ladder=None, rung=None, pool=None,
        ))
        monkeypatch.setattr(identity, "attested_unit", lambda *_a, **_kw: ("job", "oc-engine-daily"))
        daily_res = oc_engine._default_start_daily_seat(
            store=store,
            run_id="run-phase-a-1",
            folder=tmp_path,
            brief_text="daily brief",
            env={},
            catalog=_CATALOG,
        )
        assert room.session(daily_res["session"], live=False)["data"]["row"] == "MGR_TOOL"

        # A13: oc_usage_grok.refresh -> MGR_TOOL
        seen_grok: dict[str, Any] = {}
        orig_dispatch = oc_seat.dispatch_two_tx

        def capture_grok_dispatch(**kw):
            seen_grok.update(kw)
            return {"session": "ses_grok_1", "message_id": 1}

        oc_usage_grok.refresh(
            model="xai/grok-4.8",
            store=store,
            room=room,
            dispatch=capture_grok_dispatch,
            fetch=lambda *_a, **_kw: {"ok": True},
            credential_get=lambda *_a, **_kw: None,
            env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
        )
        assert seen_grok["row"] == "MGR_TOOL"

        # A16: start_conductor_self_fork -> defaults to CONDUCTOR.fork + inherits effort on OpenCode
        captured_sf: dict[str, Any] = {}
        monkeypatch.setattr(oc_seat, "_start_self_fork", lambda **kw: captured_sf.update(kw) or {"session": "ses_cf", "message_id": 1})
        oc_seat.start_conductor_self_fork(note="check")
        assert captured_sf["row"] == "CONDUCTOR.fork"
        captured_sf.clear()
        oc_seat.start_conductor_self_fork(note="check", row="RESEARCH.scouting")
        assert captured_sf["row"] == "RESEARCH.scouting"

        # A14: note_writer.admitted_start -> MGR_TOOL.note_writer while preserving app_act='note_writer'
        import note_writer
        seen_nw: dict[str, Any] = {}

        def fake_nw_dispatch(**kw):
            seen_nw.update(kw)
            return {
                "session": "cc-nw",
                "generation": 1,
                "writer_result": {
                    "text": "refined",
                    "model": "anthropic/claude-opus-5-5",
                    "account": "acct",
                    "duration_ms": 12,
                    "usage": {},
                },
            }

        monkeypatch.setattr(oc_seat, "dispatch_two_tx", fake_nw_dispatch)
        try:
            note_writer.admitted_start(
                system="sys",
                user="usr",
                model="claude-opus-5-5",
                effort="high",
                door="cloudflare_access:dan@example.test",
                store=store,
                room=room,
            )
            assert seen_nw["row"] == "MGR_TOOL.note_writer"
            assert seen_nw["app_act"] == "note_writer"
            assert seen_nw["attested_app_start"] is True

            seen_nw.clear()
            note_writer.admitted_start(
                system="sys",
                user="usr",
                model="claude-opus-5-5",
                effort="high",
                door=None,
                store=store,
                room=room,
            )
            assert seen_nw["row"] == "MGR_TOOL.note_writer"
            assert seen_nw["app_act"] == "note_writer"
            assert seen_nw["attested_app_start"] is False
        finally:
            monkeypatch.setattr(oc_seat, "dispatch_two_tx", orig_dispatch)
    finally:
        store.close()


def test_class_a_oc_relay_stage_row_mapping(monkeypatch):
    """A17: oc_relay.Runtime.start_stage supplies exact deterministic codebook row per stage kind."""
    seen_rows: list[str | None] = []

    class _DummyRun:
        def __init__(self, legs):
            self._legs = legs
            self.writer = types.SimpleNamespace(
                attach_stage_session=lambda *a, **kw: ({"session_id": kw["session_id"], "m1_message_id": kw["m1_message_id"], "agent": kw["agent"]}, True)
            )

        def read(self):
            return {"legs": self._legs}

    class _DummyRoom:
        def message_by_key(self, _key):
            if not seen_rows:
                return {"ok": False}
            return {"ok": True, "data": {"id": 99, "to": "ses_relay_1"}}

    # Build a thin Runtime with real start_stage and mocked seat/dispatch boundary to capture exact row passed.
    rt = oc_relay.Runtime.__new__(oc_relay.Runtime)
    rt.env = {}
    rt.host = None
    dummy_store = object()

    import oc_seat_posture
    monkeypatch.setattr(oc_seat_posture, "choose_seat", lambda **_kw: types.SimpleNamespace(
        agent="sol61-high", model="openai/gpt-6.1-sol", variant="high", ladder=None, rung=None,
    ))

    def fake_dispatch(**kw):
        seen_rows.append(kw.get("row"))
        return {"session": "ses_relay_1", "message_id": 99, "deduped": False}

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", fake_dispatch)

    cases = [
        ("leg", 1, "leg1", "relay-leg", [{"leg": 1, "header": {"role": "implementer"}}], "IMPL.primary"),
        ("leg", 2, "leg2", "relay-leg", [{"leg": 2, "header": {"role": "step-up implementer"}}], "IMPL.step_up"),
        ("piece_check", "pc1", "piece_check:pc1", "relay-auditor", [], "AUDIT_IMPL.piece_check"),
        ("audit", "finder", "audit:finder:finder", "relay-auditor", [], "AUDIT_IMPL.findings"),
        ("audit", "adjudicator", "audit:adjudicator:adjudicator", "relay-auditor", [], "AUDIT_IMPL.adjudicator"),
    ]
    for stage_kind, stage_key, stage_name, role, legs, expected_row in cases:
        seen_rows.clear()
        calls = {"n": 0}

        class _RoomPerCase:
            def message_by_key(self, _key):
                calls["n"] += 1
                if calls["n"] == 1:
                    return {"ok": False}
                return {"ok": True, "data": {"id": 99, "to": "ses_relay_1"}}

        rt._store_and_room = lambda _run, r=_RoomPerCase(): (dummy_store, r)
        rt.start_stage(
            run=_DummyRun(legs),
            series="s1",
            program="[ap:PRG904]",
            stage_kind=stage_kind,
            stage_key=stage_key,
            stage_name=stage_name,
            attempt_num=1,
            role=role,
            socket="[ap:SCK904]",
            body="go",
            agent="sol61-high",
        )
        assert seen_rows == [expected_row], f"{stage_kind}/{stage_name} expected {expected_row}, got {seen_rows}"


# --------------------------------------------------------------------------- OpenCode fork inheritance & executed --variant


def test_opencode_fork_inherits_effort_and_executes_variant_override_over_strict_204(monkeypatch):
    store, room = _open_store()
    srv = _StrictLoopbackOpenCode(switch_status=204)
    try:
        _seed_caller_and_program(store, prog_id="[ap:PRG905]")
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, program, program_kind, socket, requested_model, effort,
                    close_on_done, holds_seat, covered_seq, started_at
                ) VALUES (
                    'ses_base_xhigh', 'opencode', 'base', '[ap:PRG905]', 'program', '[ap:BASE01]',
                    'openai/gpt-6.1-sol', 'xhigh', 0, 0, 0, 150.0
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, program, program_kind, socket, requested_model, effort,
                    close_on_done, holds_seat, covered_seq, started_at
                ) VALUES (
                    'ses_base_null_model', 'opencode', 'base', '[ap:PRG905]', 'program', '[ap:BASE02]',
                    NULL, NULL, 0, 0, 0, 151.0
                )"""
            )

        monkeypatch.setattr(transport_routes, "opencode_base", lambda: srv.base_url)
        monkeypatch.setattr(oc_client, "_password", lambda *, password=None: srv.password)
        fork_ids = iter(["ses_child_inherit", "ses_child_same", "ses_child_override", "ses_child_null_ok", "ses_child_qfork"])
        fork_calls: list[tuple[str, Any]] = []
        monkeypatch.setattr(oc_client, "oc_fork", lambda base, before=None: (fork_calls.append((base, before)), (200, {"id": next(fork_ids)}))[1])
        env = {"OPENCODE_SESSION_ID": "ses_mgr_root"}

        # 1. Omitting --variant inherits base_row["effort"] with ZERO switch call.
        assert oc_seat.cmd_fork(
            argparse.Namespace(
                fork_self=False, base="ses_base_xhigh", socket="[ap:JOB101]", parent_seat=None,
                model=None, variant=None, title=None, target=None, row="IMPL.primary",
                no_wait=True, no_auto_resume=False, keep_open=False, queue=False, key="fork:inherit", cwd=None,
            ),
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 0
        assert room.session("ses_child_inherit", live=False)["data"]["effort"] == "xhigh"
        assert srv.requests == []

        # 2. Explicit --variant equal to base_row["effort"] inherits with ZERO switch call.
        assert oc_seat.cmd_fork(
            argparse.Namespace(
                fork_self=False, base="ses_base_xhigh", socket="[ap:JOB102]", parent_seat=None,
                model=None, variant="xhigh", title=None, target=None, row="IMPL.primary",
                no_wait=True, no_auto_resume=False, keep_open=False, queue=False, key="fork:same", cwd=None,
            ),
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 0
        assert room.session("ses_child_same", live=False)["data"]["effort"] == "xhigh"
        assert srv.requests == []

        # 3. Explicit --variant != base_row["effort"] executes real oc_switch_model (Model.Ref + 204) before M1!
        assert oc_seat.cmd_fork(
            argparse.Namespace(
                fork_self=False, base="ses_base_xhigh", socket="[ap:JOB103]", parent_seat=None,
                model=None, variant="high", title=None, target=None, row="IMPL.primary",
                no_wait=True, no_auto_resume=False, keep_open=False, queue=False, key="fork:override", cwd=None,
            ),
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 0
        child_ov = room.session("ses_child_override", live=False)["data"]
        assert child_ov["effort"] == "high"
        assert child_ov["requested_model"] == "openai/gpt-6.1-sol"
        assert srv.requests == [
            (
                "POST",
                "/api/session/ses_child_override/model",
                {"model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"}},
            )
        ]

        # 4. --variant on base with NULL requested_model refuses model_not_known PRE-EFFECT (zero oc_fork, zero DB row).
        before_forks = len(fork_calls)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.cmd_fork(
                argparse.Namespace(
                    fork_self=False, base="ses_base_null_model", socket="[ap:JOB104]", parent_seat=None,
                    model=None, variant="high", title=None, target=None, row="IMPL.primary",
                    no_wait=True, no_auto_resume=False, keep_open=False, queue=False, key="fork:null_fail", cwd=None,
                ),
                store=store, room=room, catalog=_CATALOG, env=env,
            )
        assert exc.value.code == "model_not_known"
        assert len(fork_calls) == before_forks

        # Omitting --variant on that same NULL-model base still succeeds with honest effort=None.
        assert oc_seat.cmd_fork(
            argparse.Namespace(
                fork_self=False, base="ses_base_null_model", socket="[ap:JOB105]", parent_seat=None,
                model=None, variant=None, title=None, target=None, row="IMPL.primary",
                no_wait=True, no_auto_resume=False, keep_open=False, queue=False, key="fork:null_ok", cwd=None,
            ),
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 0
        assert room.session("ses_child_null_ok", live=False)["data"]["effort"] is None

        # 5. cmd_quick --fork-from inherits src_row["effort"] strictly.
        assert oc_seat.cmd_quick(
            argparse.Namespace(
                fork_self=False, fork_from="ses_base_xhigh", before="msg_001", socket="[ap:JOB106]",
                program="[ap:PRG905]", parent_seat=None, helper=False, standing_role=None,
                no_chinese=False, title=None, row="IMPL.primary", target=None, no_auto_resume=False,
                keep_open=False, no_wait=True, queue=False, key="qfork:inherit", variant="low",
            ),
            store=store, room=room, catalog=_CATALOG, env=env,
        ) == 0
        # Untransmitted --variant="low" must NOT overwrite inherited "xhigh" on --fork-from!
        assert room.session("ses_child_qfork", live=False)["data"]["effort"] == "xhigh"
    finally:
        srv.close()
        store.close()


def test_opencode_fork_variant_switch_failure_closes_interrupts_and_delivers_zero_m1(monkeypatch):
    store, room = _open_store()
    srv = _StrictLoopbackOpenCode(switch_status=500)
    try:
        _seed_caller_and_program(store, prog_id="[ap:PRG906]")
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, program, program_kind, socket, requested_model, effort,
                    close_on_done, holds_seat, covered_seq, started_at
                ) VALUES (
                    'ses_base_fail', 'opencode', 'base', '[ap:PRG906]', 'program', '[ap:BASE09]',
                    'openai/gpt-6.1-sol', 'xhigh', 0, 0, 0, 150.0
                )"""
            )
        monkeypatch.setattr(transport_routes, "opencode_base", lambda: srv.base_url)
        monkeypatch.setattr(oc_client, "_password", lambda *, password=None: srv.password)
        monkeypatch.setattr(oc_client, "oc_fork", lambda base, before=None: (200, {"id": "ses_child_swfail"}))
        interrupted: list[str] = []
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (interrupted.append(sid), (200, None))[1])

        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.cmd_fork(
                argparse.Namespace(
                    fork_self=False, base="ses_base_fail", socket="[ap:JOB109]", parent_seat=None,
                    model=None, variant="medium", title=None, target=None, row="IMPL.primary",
                    no_wait=True, no_auto_resume=False, keep_open=False, queue=False, key="fork:swfail", cwd=None,
                ),
                store=store, room=room, catalog=_CATALOG, env={"OPENCODE_SESSION_ID": "ses_mgr_root"},
            )
        assert exc.value.code == "opencode_variant_switch_failed"

        child = room.session("ses_child_swfail", live=False)["data"]
        assert child["requested_model"] is None
        assert child["effort"] is None
        assert child["live_state"] == "stopped" and child["ended_by_act"] is True  # Lifecycle §4.1; M-26560.
        assert interrupted == ["ses_child_swfail"]
        # ZERO M1 message written for the failed child!
        m1_rows = store.read('SELECT * FROM messages WHERE "to" = ?', ("ses_child_swfail",))
        assert m1_rows == []
    finally:
        srv.close()
        store.close()
