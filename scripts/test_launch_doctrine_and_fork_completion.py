"""Real-owner launch and current last-stop regressions for [ap:X7XMQ5] revision 3.

Private Store, Room, dispatch, memory and installer owners; transport leaves only.
Phase A evidence is retained in its accepted Result, not asserted as current Phase B behavior.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_catalog  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
import engine.store as engine_store  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_permission_preflight  # noqa: E402
import oc_seat  # noqa: E402
import opencode_server as s  # noqa: E402
import prompt_composer  # noqa: E402


@pytest.fixture
def launch_world(tmp_path, monkeypatch):
    """Real private Store and Room; only OpenCode's HTTP leaf is replaced."""
    import oc_client
    from test_u2_k2_start_client_and_births import _make_full_store, _seed_primary_and_programs

    store, room = _make_full_store()
    env = _seed_primary_and_programs(store)
    calls = []

    def request(method, path, body=None, **kwargs):
        calls.append((method, path, body))
        if path == "/api/session":
            return 200, {"id": f"ses_launch_{len(calls)}"}
        if path.endswith("/fork"):
            return 200, {"id": f"ses_fork_{len(calls)}"}
        if "/instructions/entries/" in path:
            sid = path.split("/")[4]
            assert room.session(sid, live=False)["code"] == "not_found"
            assert not store.read("SELECT id FROM messages WHERE key LIKE 'memory:%'")
            return 204, None
        raise AssertionError(f"Unexpected native request: {method} {path}")

    monkeypatch.setattr(oc_client, "oc_request", request)
    yield store, room, env, calls
    store.close()


class TestPhaseB:
    def test_instruction_entry_wire_and_upgrade_contract(self, monkeypatch):
        import copy
        import oc_client
        import oc_upgrade_checks as checks
        calls = []
        monkeypatch.setattr(oc_client, "oc_request", lambda *a, **kw: (calls.append((a, kw)) or (204, None)))
        assert oc_client.oc_put_instruction_entry("ses_1", "memory-doctrine", "Exact doctrine.") == (204, None)
        assert calls[0][0][:3] == (
            "PUT", "/api/experimental/session/ses_1/instructions/entries/memory-doctrine",
            {"value": "Exact doctrine."},
        )
        for sid, key in [("", "key"), ("ses_1", ""), ("ses_1", "bad/key")]:
            with pytest.raises(ValueError):
                oc_client.oc_put_instruction_entry(sid, key, "Unused.")
        path = "/api/experimental/session/{sessionID}/instructions/entries/{key}"
        operation = {
            "operationId": "experimental.session.instructions.entry.put",
            "parameters": [{"name": name, "in": "path", "required": True} for name in ("sessionID", "key")],
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object", "properties": {"value": {}}, "required": ["value"],
            }}}},
            "responses": {"204": {}, "404": {}, "413": {}},
        }
        for mutation in ("none", "route", "value", "204", "413"):
            op = copy.deepcopy(operation)
            doc = {"paths": {path: {"put": op}}}
            if mutation == "route":
                doc["paths"].clear()
            elif mutation == "value":
                op["requestBody"]["content"]["application/json"]["schema"]["required"] = []
            elif mutation in ("204", "413"):
                del op["responses"][mutation]
            report = checks.Report()
            checks.check_instruction_entries(report, checks.Spec(doc))
            assert bool(report.rows[0].problems) == (mutation != "none")

    @pytest.mark.parametrize("helper", [False, True])
    @pytest.mark.parametrize("keep_open", [False, True])
    def test_opencode_quick_worker_and_helper_forward_quick_dir_and_no_parent_id(
        self, launch_world, helper, keep_open, capsys
    ):
        store, room, env, calls = launch_world
        argv = ["quick", "--agent", "quick-sol61-xhigh", "--socket", "[ap:TESTB1]", "--no-wait"]
        if helper:
            argv += ["--helper", "--parent-seat", "ses_primary"]
        if keep_open:
            argv += ["--keep-open"]
        args = oc_seat.build_parser().parse_args(argv)
        assert oc_seat.cmd_quick(args, store=store, room=room, env=env) == 0
        sid, mid = capsys.readouterr().out.strip().split()
        method, path, body = calls[0]
        assert (method, path) == ("POST", "/api/session")
        assert body["location"] == {"directory": str(agent_catalog.QUICK_WORKER_DIR)}
        assert "parentID" not in body
        child = room.session(sid, live=False)["data"]
        assert child["parent"] == "ses_primary"
        assert child["cwd"] is None and child["prompt_source"] is None
        assert child["close_on_done"] is not keep_open
        m1 = room.message(mid)["data"]["body"]
        assert "oc.sh card --done --covers M-" in m1
        assert ("without --close" in m1) if keep_open else ("--close" in m1)

    def test_opencode_memory_seat_forwards_run_dir_and_puts_instruction_entry(
        self, launch_world, tmp_path
    ):
        from memory.seats import start_seat
        store, room, env, calls = launch_world
        out = start_seat(
            "claim-writer", tmp_path, "Read the run inventory.",
            model="openai/gpt-6.1-sol", effort="xhigh",
            store=store, room=room, env=env, repo_root=REPO_ROOT,
        )
        assert calls[0][2]["location"] == {"directory": str(tmp_path)}
        assert "parentID" not in calls[0][2]
        assert calls[1][:2] == (
            "PUT", f"/api/experimental/session/{out['session']}/instructions/entries/memory-doctrine"
        )
        value = calls[1][2]["value"]
        assert value.startswith("This is a memory seat")
        assert (REPO_ROOT / "agents/memory/claim-writer.md").read_text() in value
        assert value not in room.message(out["message_id"])["data"]["body"]

    @pytest.mark.parametrize("failure", [413, 404, 500, 200, "transport"])
    def test_opencode_instruction_entry_413_fails_closed_before_tx1_and_m1(
        self, launch_world, tmp_path, monkeypatch, failure
    ):
        import oc_backend
        import oc_client
        from memory.seats import start_seat
        store, room, env, calls = launch_world
        original = oc_client.oc_request

        def request(method, path, body=None, **kwargs):
            if "/instructions/entries/" in path:
                calls.append((method, path, body))
                if failure == "transport":
                    raise OSError("Private transport failure")
                return failure, {"error": "ValueTooLargeError"}
            if path.endswith("/interrupt"):
                calls.append((method, path, body))
                return 200, {}
            return original(method, path, body, **kwargs)

        monkeypatch.setattr(oc_client, "oc_request", request)
        with pytest.raises(oc_backend.SeatError) as caught:
            start_seat(
                "claim-writer", tmp_path, "Never sent.", model="openai/gpt-6.1-sol",
                effort="xhigh", store=store, room=room, env=env, repo_root=REPO_ROOT,
            )
        assert caught.value.code == "opencode_instruction_entry_failed"
        assert calls[-1][1].endswith("/interrupt")
        assert not store.read("SELECT id FROM sessions WHERE id LIKE 'ses_launch_%'")
        assert not store.read("SELECT id FROM messages WHERE key LIKE 'memory:%'")

    @pytest.mark.parametrize("prompt", ["", "   ", 42])
    def test_empty_instruction_entry_refused_before_native_create(
        self, launch_world, tmp_path, prompt
    ):
        import oc_backend
        store, room, env, calls = launch_world
        with pytest.raises(oc_backend.SeatError) as caught:
            oc_seat.dispatch_two_tx(
                store=store, room=room, engine="opencode", role="worker",
                program=None, socket=None, body="Not sent.", m1_key="empty-system",
                requested_model="openai/gpt-6.1-sol", system_prompt=prompt,
                cwd=str(tmp_path), no_wait=True, env=env,
            )
        assert caught.value.code == "empty_system_prompt"
        assert calls == []

    @pytest.mark.parametrize("cwd", ["relative/path", 42])
    def test_invalid_directory_refused_before_native_create(self, launch_world, cwd):
        import oc_backend
        store, room, env, calls = launch_world
        with pytest.raises(oc_backend.SeatError) as caught:
            oc_seat.dispatch_two_tx(
                store=store, room=room, engine="opencode", role="worker", program=None,
                socket=None, body="Not sent.", m1_key="invalid-directory",
                requested_model="openai/gpt-6.1-sol", cwd=cwd, no_wait=True, env=env,
            )
        assert caught.value.code == "invalid_argument"
        assert calls == []

    def test_opencode_conductor_launch_forwards_home_and_no_parent_id(self, launch_world):
        import oc_launch
        _, _, _, calls = launch_world
        oc_launch._start_conductor_no_input(
            engine="opencode", choice={}, canonical_model="openai/gpt-6.1-sol",
            variant="xhigh", program="[ap:K2OPEN]", title="Private conductor",
            parent="ses_primary", target=None, excluded_families=[],
        )
        assert calls[0][2]["location"] == {"directory": str(Path.home())}
        assert "parentID" not in calls[0][2]

    @pytest.mark.parametrize("mode, expected", [
        ("quick", "QUICK_DIR"), ("cast", "CAST_CWD"), ("desk-run", "REPO"), ("desk-grill", "REPO"),
    ])
    def test_opencode_launch_inputs_preserve_mode_directory(self, mode, expected, tmp_path):
        values = oc_seat.prepare_launch_inputs(
            "opencode", mode=mode, agent="quick-sol61-xhigh",
        )
        assert values["cwd"] == str(getattr(oc_seat, expected))
        assert values["system_prompt"] is None
        explicit = oc_seat.prepare_launch_inputs(
            "opencode", mode=mode, agent="quick-sol61-xhigh", cwd=str(tmp_path),
        )
        assert explicit["cwd"] == str(tmp_path)

    def test_opencode_manager_launch_preserves_manager_cwd(self, launch_world, tmp_path, monkeypatch):
        from claude_headless.manager import MANAGER_CWD
        from test_so20_sub_session_birth import _setup_env_and_ownership, DAN_DOOR
        store, room, env, calls = launch_world
        _setup_env_and_ownership(tmp_path, monkeypatch)
        out = oc_seat.launch_manager_sub_session(
            store=store, room=room, engine="opencode", body="Private manager work.",
            m1_key="phase-b-manager", model="openai/gpt-6.1-sol", variant="xhigh",
            no_wait=True, env={}, parent_number=1, door=DAN_DOOR,
        )
        assert calls[0][2]["location"] == {"directory": str(MANAGER_CWD)}
        assert "parentID" not in calls[0][2]
        assert room.session(out["session"], live=False)["data"]["parent"] == "ses_primary"

    @pytest.mark.parametrize("engine", ["claude", "antigravity", "opencode"])
    @pytest.mark.parametrize("fork_role", ["manager_fork", "conductor_fork"])
    def test_manager_and_conductor_self_fork_m1_contains_covering_stop_all_three_engines(
        self, launch_world, tmp_path, monkeypatch, engine, fork_role
    ):
        import oc_backend
        import oc_client
        from engine.neon_gate import set_gate
        from test_u2_k2_start_client_and_births import _RealStartHost
        store, room, _, calls = launch_world
        cfg = tmp_path / "config.json"
        cfg.write_text(json.dumps({
            "max_live_manager_forks": 12, "fork_context_limit": 0.70,
            "claude_max_seats": 50, "claude_quota_seven_day": 0.97,
        }))
        monkeypatch.setattr(oc_backend, "CONFIG_PATH", cfg)
        set_gate(store, state="open", expected_version=0, caller="ses_primary",
                 env={"OPENCODE_SESSION_ID": "ses_primary"})
        sid = {"claude": "cc-parent", "antigravity": "agy-parent", "opencode": "ses_parent"}[engine]
        model = {
            "claude": "anthropic/claude-opus-5-5", "antigravity": "antigravity/gemini-4-neon",
            "opencode": "openai/gpt-6.1-sol",
        }[engine]
        role = "manager" if fork_role == "manager_fork" else "conductor"
        secret = "private-parent-binding"
        with store.write("state") as tx:
            _insert_minimal_session(
                tx, sid, engine=engine, role=role, requested_model=model, model=model if engine != "opencode" else None,
                pool="chatgpt" if engine == "opencode" else None,
                generation=1 if engine != "opencode" else None,
                binding_sha256=hashlib.sha256(secret.encode()).hexdigest() if engine != "opencode" else None,
                boot_id="boot-k2" if engine != "opencode" else None,
                cwd=str(tmp_path) if engine != "opencode" else None,
                effort="xhigh" if engine != "opencode" else None,
                run_dir=str(tmp_path) if engine != "opencode" else None,
                context_tokens=100 if engine != "opencode" else None,
                context_window=100000 if engine != "opencode" else None,
                program="[ap:K2OPEN]" if role == "conductor" else None,
                program_kind="program" if role == "conductor" else "freestanding",
            )
        prefix = "CC" if engine == "claude" else "AGY"
        env = {"OPENCODE_SESSION_ID": sid} if engine == "opencode" else {
            f"{prefix}_CONTEXT_EXECUTION_ID": sid, f"{prefix}_CONTEXT_GENERATION": "1",
            f"{prefix}_CONTEXT_BINDING": secret,
        }

        def native_read(method, path, body=None, *args, **kwargs):
            if "/message" in path:
                return 200, {"data": [{
                    "id": "msg_previous", "time": {"completed": 1000},
                    "model": {"providerID": "openai", "id": "gpt-6.1-sol"},
                    "tokens": {"input": 100, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                }]}
            if path == "/api/model":
                return 200, {"data": [{
                    "providerID": "openai", "id": "gpt-6.1-sol", "limit": {"context": 872000},
                }]}
            raise AssertionError(path)

        monkeypatch.setattr(oc_client, "oc_raw", native_read)
        host = _RealStartHost(store, config_path=cfg, run_dir=tmp_path, cwd=tmp_path)
        out = oc_seat._start_self_fork(
            fork_role=fork_role, title="Private fork", before="msg_cut", no_wait=True,
            env=env, store=store, room=room, host=host, config_path=cfg,
        )
        body = room.message(out["message_id"])["data"]["body"]
        assert "oc.sh card --done --covers M-" in body and "without --close" in body
        if fork_role == "manager_fork":
            assert body.index("oc.sh seat report") < body.index("oc.sh card")
        child = room.session(out["session"], live=False)["data"]
        assert child["parent"] == sid and child["close_on_done"] is False
        assert child["covered_seq"] == 0 and child["stop_kind"] is None
        if engine == "opencode":
            assert calls[-1] == ("POST", f"/api/session/{sid}/fork", {"before": "msg_cut"})

    def test_opencode_quick_program_fresh_worker_forwards_quick_dir_and_stop_m1(
        self, launch_world, tmp_path, monkeypatch
    ):
        import oc_quick
        from test_oc_quick import _patch_quick_workflowy
        store, room, env, calls = launch_world
        _patch_quick_workflowy(monkeypatch, root="[ap:BQUICK]", job="[ap:BQJOB]")
        job = tmp_path / "job.md"
        job.write_text("Private quick program assignment.")
        parser = oc_quick.build_parser()
        args = parser.parse_args([
            "--parent", "[ap:PARENT]", "--title", "Private quick program",
            "--job", str(job), "--route", "fresh", "--worker", "quick-sol61-xhigh",
            "--row", "IMPL.primary", "--authority", "[ap:AUTH01]",
            "--model", "openai/gpt-6.1-sol", "--variant", "xhigh", "--no-wait", "--exclusions", "none",
        ])
        # Runtime availability is an IPC observation leaf, not the dispatch owner.
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda *a, **kw: {"ok": True})
        rc, out = oc_quick._run_quick(parser, args, store=store, room=room, env=env)
        assert rc == 0
        assert calls[-1][2]["location"] == {"directory": str(agent_catalog.QUICK_WORKER_DIR)}
        assert "parentID" not in calls[-1][2]
        worker = out["worker"]
        body = room.message(worker["message_id"])["data"]["body"]
        assert "oc.sh card --done --covers M-" in body and "--close" in body

    def test_opencode_native_context_fork_preserved_without_parent_id(self, launch_world):
        store, room, env, calls = launch_world
        out = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker",
            program=None, socket="[ap:TESTB2]", body="Native context fork.",
            m1_key="phase-b-native-fork", requested_model="openai/gpt-6.1-sol",
            fork_base="ses_primary", before="msg_cut", close_on_done=0,
            no_wait=True, env=env,
        )
        assert calls == [("POST", "/api/session/ses_primary/fork", {"before": "msg_cut"})]
        child = room.session(out["session"], live=False)["data"]
        assert child["parent"] == "ses_primary" and child["close_on_done"] is False

    def test_claims_first_message_and_extract_prompt_have_no_retired_wait_and_have_closing_stop(self, tmp_path):
        from memory.claims import _first_message
        text = _first_message(
            {"run": "test-run", "since": 0, "until": 1000, "digests": []}, tmp_path, {}, "ses_writer"
        )
        assert " wait " not in text and "seat wait" not in text
        assert "Room ring" in text and "card --waiting --covers" in text
        extract = (REPO_ROOT / "agents/memory/claim-extract.md").read_text()
        assert "oc.sh card --done --covers M-" in extract and "--close" in extract

    def test_non_lead_worker_failed_stop_persists_stop_note_and_survives_self_close(
        self, tmp_path, capsys
    ):
        import argparse
        import asyncio
        import oc_card
        from test_oc_card_stop_verb import _open_store, _seed_passed_message, _seed_session
        store = _open_store(tmp_path)
        try:
            env = _seed_session(store, "ses_note_worker", program=None)
            mid = _seed_passed_message(store, to="ses_note_worker", passed_to="ses_note_worker")
            note = "The native launch could not load its tools."
            args = argparse.Namespace(
                stop_kind="failed", covers=f"M-{mid}", until=None, note=note,
                close=True, json=True, db=None,
            )
            seen = []

            def terminate(sid, generation):
                data = Room.over(store).session(sid, live=False)["data"]
                assert data["stop_note"] == note
                # [ap:40QKKD] rev 5 §2.2/§4.3: the closing card commits an act-stop before its actuator.
                assert data["covered_seq"] == 1 and data["live_state"] == "stopped"
                assert data["ended_by_act"] is True
                assert data["engine"] == "opencode" and data["stop_act_generation"] is None
                assert data["generation"] == generation
                assert data["last_activity_at"] is not None
                seen.append(sid)
                raise RuntimeError("Simulated immediate self termination after commit")

            with pytest.raises(RuntimeError, match="Simulated immediate"):
                asyncio.run(oc_card.run_stop(args, store=store, env=env, engine_stop=terminate))
            assert seen == ["ses_note_worker"]
            data = Room.over(store).session("ses_note_worker", live=False)["data"]
            assert data["last_stop"]["stop_note"] == note
            capsys.readouterr()
            info = oc_seat.build_parser().parse_args(["info", "ses_note_worker", "--json"])
            assert oc_seat.cmd_info(info, store=store, room=Room.over(store), live=False) == 0
            assert json.loads(capsys.readouterr().out)["stop_note"] == note
        finally:
            store.close()

    def test_stop_note_clears_on_unannotated_stop_and_retry_is_total_no_op(self, tmp_path):
        from engine.state import sessions
        from test_oc_card_stop_verb import _open_store, _seed_passed_message, _seed_session
        store = _open_store(tmp_path)
        try:
            env = _seed_session(store, "ses_note", program=None)
            mid = _seed_passed_message(store, to="ses_note", passed_to="ses_note")
            sessions.stop(store, caller="ses_note", covers=mid, kind="failed", stance_note="  Explanation.  ", env=env)
            assert Room.over(store).session("ses_note", live=False)["data"]["stop_note"] == "Explanation."
            snapshot = dict(store.read("SELECT * FROM sessions WHERE id = 'ses_note'")[0])
            retry = sessions.stop(store, caller="ses_note", covers=mid, kind="done", env=env)
            assert retry["changed"] is False
            assert dict(store.read("SELECT * FROM sessions WHERE id = 'ses_note'")[0]) == snapshot
            mid2 = _seed_passed_message(store, to="ses_note", passed_to="ses_note", passed_seq=2)
            sessions.stop(store, caller="ses_note", covers=mid2, kind="done", env=env)
            assert Room.over(store).session("ses_note", live=False)["data"]["stop_note"] is None
        finally:
            store.close()

    def test_claimed_ring_freezes_current_stop_note_before_native_delivery(
        self, launch_world, tmp_path
    ):
        from engine.msg.worker import pass_one
        from engine.state import sessions
        from test_oc_card_stop_verb import _seed_passed_message
        store, room, _, _ = launch_world
        with store.write("state") as tx:
            _insert_minimal_session(tx, "ses_ring_child", engine="opencode", role="worker",
                                    requested_model="openai/gpt-6.1-sol", program_kind="freestanding")
        env = {"OPENCODE_SESSION_ID": "ses_ring_child"}
        mid = _seed_passed_message(store, to="ses_ring_child", passed_to="ses_ring_child")
        sessions.stop(store, caller="ses_ring_child", covers=mid, kind="failed", stance_note="Claim-time note.", env=env)
        next_mid = _seed_passed_message(store, to="ses_ring_child", passed_to="ses_ring_child", passed_seq=2)
        primary_mid = _seed_passed_message(store, to="role:primary", passed_to="ses_primary")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'ses_primary'", (primary_mid,))
            cur = tx.execute(
                """INSERT INTO messages(key, kind, sender, "to", body, wake, delivery, state, created_at, claims)
                   VALUES ('phase-b-ring', 'ring', 'ses_ring_child', 'ses_primary', 'Worker stopped.', ?,
                           'steer', 'waiting', 100, 0)""", (f"covered:{mid}",),
            )
            ring_id = int(cur.lastrowid)
        texts = []

        def native_prompt(sid, text, **kw):
            texts.append(text)
            assert sid == "ses_primary"
            sessions.stop(store, caller="ses_ring_child", covers=next_mid, kind="partial",
                          stance_note="Later warm stop.", env=env)
            assert "stop_note: Claim-time note." in text
            return 200, {"id": kw["id"]}

        out = pass_one(store, ring_id, halt_lock_path=tmp_path / "absent-halt-lock",
                       opencode_prompt=native_prompt)
        assert out["outcome"] == "passed" and len(texts) == 1, out
        assert room.session("ses_ring_child", live=False)["data"]["stop_note"] == "Later warm stop."

    @pytest.mark.parametrize("rang_on", ["covered:failed", "gone", "closed", "returned", "time"])
    def test_covered_ring_delivers_stop_note_while_gone_and_unannotated_stops_omit_it(
        self, tmp_path, rang_on
    ):
        from engine.msg.worker import compose_delivered_text
        from engine.state import sessions
        from test_oc_card_stop_verb import _open_store, _seed_passed_message, _seed_session
        store = _open_store(tmp_path)
        try:
            env = _seed_session(store, "ses_ring_note", program=None)
            mid = _seed_passed_message(store, to="ses_ring_note", passed_to="ses_ring_note")
            sessions.stop(store, caller="ses_ring_note", covers=mid, kind="failed", stance_note="Last stop.", env=env)
            ring = {"id": 999, "kind": "ring", "body": "Worker returned.", "wake": f"covered:{mid}"}
            with store.write("state") as tx:
                text = compose_delivered_text(ring, ring, rang_on=rang_on, tx=tx)
            assert ("stop_note: Last stop." in text) == rang_on.startswith("covered:")
            mid2 = _seed_passed_message(store, to="ses_ring_note", passed_to="ses_ring_note", passed_seq=2)
            sessions.stop(store, caller="ses_ring_note", covers=mid2, kind="done", env=env)
            with store.write("state") as tx:
                text = compose_delivered_text(ring, ring, rang_on="covered:done", tx=tx)
            assert "stop_note:" not in text
        finally:
            store.close()


def _fixture_agent(name: str, body: str = "fixture body") -> bytes:
    return (
        agent_catalog.MANAGED_AGENT_HEADER
        + f"description: '{name} fixture'\nmode: subagent\n---\n{body}\n"
    ).encode("utf-8")


def _stage_install_world(tmp_path: Path) -> tuple[Path, Path, Path, dict[Path, bytes]]:
    """Build private literal temp repo/config/home directories with sentinel files."""
    repo = tmp_path / "repo"
    cfg_home = tmp_path / "cfg"
    user_home = tmp_path / "home"
    (repo / "config").mkdir(parents=True)
    (repo / "plugins").mkdir(parents=True)
    (cfg_home / "agents").mkdir(parents=True)
    (cfg_home / "plugins").mkdir(parents=True)
    legacy_dir = user_home / ".local" / "share" / "opencode-companion" / "quick-worker"
    legacy_dir.mkdir(parents=True)

    (repo / "config" / "opencode.json").write_text('{"new": true}\n', encoding="utf-8")
    (repo / "plugins" / "index.ts").write_text("export default {}\n", encoding="utf-8")

    sentinels: dict[Path, bytes] = {
        cfg_home / "opencode.json": b'{"sentinel_old": true}\n',
        user_home / "AGENTS.md": b"sentinel-home-agents\n",
        legacy_dir / "AGENTS.md": b"sentinel-legacy-quick-agents\n",
        cfg_home / "agents" / "existing.md": b"sentinel-agent\n",
        cfg_home / "AGENTS.md": b"sentinel-global-agents\n",
    }
    for path, content in sentinels.items():
        path.write_bytes(content)
    return repo, cfg_home, user_home, sentinels


def _assert_sentinels_unchanged(
    cfg_home: Path,
    sentinels: dict[Path, bytes],
) -> None:
    for path, expected in sentinels.items():
        assert path.is_file(), f"sentinel disappeared: {path}"
        assert path.read_bytes() == expected, f"sentinel mutated on failed preflight: {path}"
    assert not (cfg_home / "opencode.json.bak-prev-sync").exists()
    assert not (cfg_home / "companion-install.json").exists()


def _insert_minimal_session(tx, session_id: str, **overrides) -> None:
    row = {
        "id": session_id,
        "engine": "claude",
        "role": "worker",
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
    }
    row.update(overrides)
    cols = ", ".join(row.keys())
    placeholders = ", ".join("?" for _ in row)
    tx.execute(f"INSERT INTO sessions({cols}) VALUES ({placeholders})", tuple(row.values()))


def test_quick_worker_dir_is_outside_home_and_install_files_fails_loud_if_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gate G1b: agent_catalog.QUICK_WORKER_DIR sits outside $HOME, launchers share it,
    and opencode_server.install_files() preflights existence/writability before any mutation."""
    # Confirm imports resolve inside this worktree, never another checkout.
    assert Path(agent_catalog.__file__).resolve().parent == SCRIPTS_DIR
    assert Path(s.__file__).resolve().parent == SCRIPTS_DIR

    quick_dir = getattr(agent_catalog, "QUICK_WORKER_DIR", None)
    assert quick_dir == Path("/var/lib/opencode-companion/quick-worker")
    assert Path.home() not in quick_dir.parents
    assert quick_dir != Path.home()

    assert oc_seat.QUICK_DIR == quick_dir
    assert agent_catalog.MANAGED_QUICK_WORKER_DOCTRINE == str(quick_dir / "AGENTS.md")
    assert oc_permission_preflight.QUICK_LOCATION == str(quick_dir)

    remedy = (
        "sudo install -d -o daniel347x -g daniel347x -m 0755 "
        "/var/lib/opencode-companion/quick-worker"
    )

    # 1. Missing directory -> fails loud before mutating any sentinel; never auto-creates or falls back.
    repo, cfg_home, user_home, sentinels = _stage_install_world(tmp_path / "missing_case")
    missing_dir = tmp_path / "missing_case" / "absent-quick-worker"
    assert not missing_dir.exists()
    monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", missing_dir)
    with patch.object(s, "REPO", repo), patch.object(s, "CONFIG_HOME", cfg_home), patch.object(
        s, "HOME", user_home
    ), patch.object(s, "rendered_agent_bytes", return_value={"a1.md": _fixture_agent("a1")}):
        with pytest.raises((OSError, RuntimeError)) as missing_exc:
            s.install_files()
    assert remedy in str(missing_exc.value)
    assert not missing_dir.exists(), "install_files() must never auto-create missing QUICK_WORKER_DIR"
    _assert_sentinels_unchanged(cfg_home, sentinels)

    # 2. Non-directory file at target path -> fails loud before mutating any sentinel.
    repo2, cfg_home2, user_home2, sentinels2 = _stage_install_world(tmp_path / "not_dir_case")
    not_a_dir = tmp_path / "not_dir_case" / "regular-file"
    not_a_dir.write_text("not a directory\n", encoding="utf-8")
    monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", not_a_dir)
    with patch.object(s, "REPO", repo2), patch.object(s, "CONFIG_HOME", cfg_home2), patch.object(
        s, "HOME", user_home2
    ), patch.object(s, "rendered_agent_bytes", return_value={"a1.md": _fixture_agent("a1")}):
        with pytest.raises((OSError, RuntimeError)) as not_dir_exc:
            s.install_files()
    assert remedy in str(not_dir_exc.value)
    _assert_sentinels_unchanged(cfg_home2, sentinels2)

    # 3. Unwritable directory (0555) -> fails loud before mutating any sentinel and leaves zero remnants.
    if os.geteuid() != 0:
        repo3, cfg_home3, user_home3, sentinels3 = _stage_install_world(tmp_path / "unwritable_case")
        unwritable_dir = tmp_path / "unwritable_case" / "ro-quick-worker"
        unwritable_dir.mkdir(mode=0o755)
        unwritable_dir.chmod(0o555)
        try:
            monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", unwritable_dir)
            with patch.object(s, "REPO", repo3), patch.object(
                s, "CONFIG_HOME", cfg_home3
            ), patch.object(s, "HOME", user_home3), patch.object(
                s, "rendered_agent_bytes", return_value={"a1.md": _fixture_agent("a1")}
            ):
                with pytest.raises((OSError, RuntimeError)) as ro_exc:
                    s.install_files()
            assert remedy in str(ro_exc.value)
            _assert_sentinels_unchanged(cfg_home3, sentinels3)
            assert list(unwritable_dir.iterdir()) == []
        finally:
            unwritable_dir.chmod(0o755)


def test_phase_b_carrier_writes_exact_sha256_and_leaves_legacy_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The existing installer writes exact strict bytes to the new carrier, never the legacy file."""
    repo, cfg_home, user_home, _ = _stage_install_world(tmp_path)
    new_quick_dir = tmp_path / "staged-quick-worker"
    new_quick_dir.mkdir(mode=0o755)

    composed_worker = prompt_composer.compose("opencode_worker_doctrine", strict=True)
    composed_quick = prompt_composer.compose("opencode_quick_doctrine", strict=True)
    expected_worker_bytes = composed_worker["text"].encode("utf-8")
    expected_quick_bytes = composed_quick["text"].encode("utf-8")
    assert len(expected_quick_bytes) == composed_quick["bytes"]
    assert hashlib.sha256(expected_quick_bytes).hexdigest() == composed_quick["prompt_sha256"]

    monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", new_quick_dir)
    with patch.object(s, "REPO", repo), patch.object(s, "CONFIG_HOME", cfg_home), patch.object(
        s, "HOME", user_home
    ), patch.object(s, "rendered_agent_bytes", return_value={"a1.md": _fixture_agent("a1")}):
        assert s.install_files() is True
        assert s.install_files() is False  # idempotent second activation

    new_file = new_quick_dir / "AGENTS.md"
    legacy_file = user_home / ".local" / "share" / "opencode-companion" / "quick-worker" / "AGENTS.md"
    home_file = user_home / "AGENTS.md"

    assert new_file.is_file()
    assert legacy_file.is_file()
    assert home_file.is_file()

    new_bytes = new_file.read_bytes()
    legacy_bytes = legacy_file.read_bytes()
    home_bytes = home_file.read_bytes()

    assert new_bytes == expected_quick_bytes
    assert legacy_bytes == b"sentinel-legacy-quick-agents\n"
    assert len(new_bytes) == composed_quick["bytes"]
    assert hashlib.sha256(new_bytes).hexdigest() == composed_quick["prompt_sha256"]
    assert home_bytes == expected_worker_bytes
    assert hashlib.sha256(home_bytes).hexdigest() == composed_worker["prompt_sha256"]

    # Zero leaked markers, zero sidecar manifest, zero hidden temp remnants.
    for text in (new_bytes.decode("utf-8"), legacy_bytes.decode("utf-8"), home_bytes.decode("utf-8")):
        assert "<!-- @slot:" not in text
        assert "<!-- @end:" not in text
    assert not (cfg_home / "companion-install.json").exists()
    for folder in (new_quick_dir, legacy_file.parent, cfg_home / "agents"):
        assert [p.name for p in folder.iterdir() if p.name.startswith(".")] == [], (
            f"temporary remnant left in {folder}"
        )
    assert [p.name for p in user_home.iterdir() if p.name.startswith(".") and p.name != ".local"] == [], (
        f"temporary remnant left in {user_home}"
    )

    # Config backup preserved and plugin directory bundle written properly.
    installed_cfg = json.loads((cfg_home / "opencode.json").read_text(encoding="utf-8"))
    assert installed_cfg["new"] is True
    assert installed_cfg["plugins"] == [str((repo / "plugins").resolve())]


def test_phase_a_prompt_and_manager_overlay_contracts_preserve_newer_additions() -> None:
    """Gate G1a: repo prompts and Manager runtime overlays teach auto-armed canonical Room rings,
    fork seat report + covering stop without --close, and explicit Manager fork close while
    preserving all 16 strict composer profiles and newer overlay additions."""
    assert prompt_composer.check_all_profiles() == []

    qwd = prompt_composer.compose("opencode_quick_doctrine", strict=True)["text"]
    cond = prompt_composer.compose("opencode_conductor", strict=True)["text"]
    oc_mgr = prompt_composer.compose("opencode_manager", strict=True)["text"]
    cc_mgr = prompt_composer.compose("claude_manager", strict=True)["text"]
    agy_mgr = prompt_composer.compose("agy_manager", strict=True)["text"]

    for label, text in (
        ("opencode_quick_doctrine", qwd),
        ("opencode_conductor", cond),
        ("opencode_manager", oc_mgr),
        ("claude_manager", cc_mgr),
        ("agy_manager", agy_mgr),
    ):
        assert "auto-arm" in text.lower(), f"{label} must explain auto-armed canonical Room rings"
        assert "custom `--key`" in text, f"{label} must warn against passing a custom --key on top"
        assert "RING: NOW" not in text and "RING: AT END" not in text

    for label, text in (
        ("opencode_manager", oc_mgr),
        ("claude_manager", cc_mgr),
        ("agy_manager", agy_mgr),
    ):
        assert "oc.sh seat report" in text, f"{label} must name fork oc.sh seat report"
        assert "oc.sh card --done --covers M-" in text, f"{label} must name fork covering stop"
        assert "oc.sh seat close" in text, f"{label} must name explicit fork close"

    # Preserve recent e4bd4fc7a overlay additions verbatim.
    claude_overlay = (REPO_ROOT / "agents" / "prompts" / "overlays" / "claude_manager_runtime.md").read_text(
        encoding="utf-8"
    )
    agy_overlay = (REPO_ROOT / "agents" / "prompts" / "overlays" / "agy_manager_runtime.md").read_text(
        encoding="utf-8"
    )
    assert 'oc.sh seat quick --socket "[ap:JOB]" --helper --no-wait' in claude_overlay
    assert 'oc.sh seat quick --agent AGENT --socket "[ap:JOB]"' in agy_overlay


def test_state_next_step_stop_note_additive_floors_keep_prior_readers_compatible(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserve additive Step 11 and app_act through lifecycle steps 14–16."""
    assert Path(state_schema.__file__).resolve().parents[2] == SCRIPTS_DIR
    assert Path(engine_store.__file__).resolve().parents[1] == SCRIPTS_DIR

    # Step 10 (app_act) stays verbatim at index 9; Step 11 appends stop_note TEXT.
    # [ap:40QKKD] rev 5 §2.1: lifecycle appends SQL/rebuild/SQL after carrier step 13.
    assert len(state_schema.STATE_SCHEMA) == 16
    assert state_schema.STATE_SCHEMA[9] == ("ALTER TABLE sessions ADD COLUMN app_act TEXT",)
    assert state_schema.STATE_SCHEMA[10] == ("ALTER TABLE sessions ADD COLUMN stop_note TEXT",)
    assert engine_store.SCHEMA_CODE_VERSIONS["state"] == (16, "kept")

    db_path = tmp_path / "phase_a_upgrade.sqlite3"
    with Store.open(db_path, create=True) as store:
        # 1. Start at Step 10 (unmigrated T1 state: Phase A code pushed, before Manager Act 1 ensure).
        assert store.schema("state", state_schema.STATE_SCHEMA[:10], min_writer_version=9, min_reader_version=9) == 10
        with store.write("state") as tx:
            _insert_minimal_session(tx, "pre-note-writer", app_act="note_writer")
            _insert_minimal_session(tx, "pre-ordinary", app_act=None)

        pre_cols = [r["name"] for r in store.read("PRAGMA table_info(sessions)")]
        assert "app_act" in pre_cols
        assert "stop_note" not in pre_cols

        # [ap:40QKKD] rev 5 §2.1: all lifecycle steps and final floors commit together.
        assert state_schema.ensure(store) == 16
        assert state_schema.ensure(store) == 16  # idempotent
        row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'state'"
        )[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (16, 16, 16)

        # Verify stop_note column metadata (nullable TEXT, zero SQL default, zero new index).
        info = {r["name"]: r for r in store.read("PRAGMA table_info(sessions)")}
        # [ap:40QKKD] rev 5 §2.1: three additive lifecycle columns, no dropped columns.
        assert len(info) == 59
        sn = info["stop_note"]
        assert sn["type"] == "TEXT" and sn["notnull"] == 0 and sn["dflt_value"] is None and sn["pk"] == 0
        sess_indexes = {r["name"] for r in store.read("PRAGMA index_list(sessions)") if r["origin"] == "c"}
        assert all("stop_note" not in idx for idx in sess_indexes)

        # Pre-existing rows keep app_act intact and read stop_note=None with zero guessed backfill.
        rows = store.read("SELECT id, app_act, stop_note FROM sessions ORDER BY id")
        assert [(r["id"], r["app_act"], r["stop_note"]) for r in rows] == [
            ("pre-note-writer", "note_writer", None),
            ("pre-ordinary", None, None),
        ]

        # Post-migration explicit insert (simulating Phase A sessions._insert_row without stop_note) lands NULL.
        with store.write("state") as tx:
            _insert_minimal_session(tx, "post-phase-a")
        assert store.read("SELECT stop_note FROM sessions WHERE id = 'post-phase-a'")[0]["stop_note"] is None

    # [ap:40QKKD] rev 5 §2.1: lifecycle floors also fence the carrier's prior reader.
    for prior_ver in (13, 12, 11, 10, 9):
        monkeypatch.setitem(engine_store.SCHEMA_CODE_VERSIONS, "state", (prior_ver, "kept"))
        with pytest.raises(engine_store.StaleBuildError):
            with Store.reader(db_path, raise_on_stale=True) as reader:
                reader.check_reader_floors()

    # 4. Monotonic floor preservation: ensure() never lowers recorded floors.
    # Only the current writer performs the supported migration.
    # [ap:40QKKD] rev 5 §2.1: only the lifecycle writer performs this migration.
    monkeypatch.setitem(engine_store.SCHEMA_CODE_VERSIONS, "state", (16, "kept"))
    with Store.memory() as mem:
        mem.schema("state", state_schema.STATE_SCHEMA[:11], min_writer_version=11, min_reader_version=11)
        assert state_schema.ensure(mem) == 16
        floor_row = mem.read(
            "SELECT min_writer_version, min_reader_version FROM engine_schema WHERE name = 'state'"
        )[0]
        assert (floor_row["min_writer_version"], floor_row["min_reader_version"]) == (16, 16)
