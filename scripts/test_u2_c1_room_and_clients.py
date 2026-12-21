"""Unit 2 C1 real-boundary proofs: MZAGJ0 displays, seat bind, export-mirrors, oc_seat/oc_launch forwarding, and _stop_session_engine."""
from __future__ import annotations

import ast
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import oc_backend
import oc_client
import oc_launch
import oc_room
import oc_seat
import published_source
from engine.alloc import schema as alloc_schema
from engine.desk import schema as desk_schema
from engine.prog import cards as prog_cards
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


def _seed_store(tmp_path: Path, name: str = "u2c1.sqlite3") -> Path:
    db_path = tmp_path / name
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        purge_schema.ensure(store)
        supervision_schema.ensure(store)
        desk_schema.ensure(store)
        alloc_schema.ensure(store)
        prog_cards.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:PRG200]', NULL, 'Tree Program', 'open', '[]', 100.0, 'engine')"
            )
            # [ap:40QKKD] rev 5 §2.1/§2.2: seed live_state='running'/'stopped' instead of retired close_requested_at/by.
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at, live_state
                ) VALUES (
                    'ses_mgr', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0, 'running'
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, parent, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at, live_state
                ) VALUES (
                    'ses_cond', 'opencode', 'conductor', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, '[ap:PRG200]', 'ses_mgr', 'program:[ap:PRG200]', 1, 1, 0, 'program', 0, 101.0, 'running'
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, parent, holds_seat, covered_seq, program_kind, close_on_done, started_at, live_state
                ) VALUES (
                    'ses_lead', 'opencode', 'worker', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, '[ap:PRG200]', 'ses_cond', 0, 0, 'program', 1, 102.0, 'running'
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, parent, holds_seat, covered_seq, program_kind, close_on_done, started_at, live_state
                ) VALUES (
                    'ses_helper_closed', 'opencode', 'helper', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, '[ap:PRG200]', 'ses_lead', 0, 0, 'program', 1, 103.0, 'stopped'
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, parent, holds_seat, covered_seq, program_kind, close_on_done, started_at, live_state
                ) VALUES (
                    'ses_helper_open', 'opencode', 'helper', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, '[ap:PRG200]', 'ses_lead', 0, 0, 'program', 1, 104.0, 'running'
                )"""
            )
    return db_path


def test_mzagj0_sessions_by_parent_and_program_tree(tmp_path: Path, capsys):
    db_path = _seed_store(tmp_path)

    # 1. `sessions --parent` returns open AND closed children over Room.sessions_by_parent.
    rc = oc_room.main(["sessions", "--parent", "ses_lead", "--index-only", "--db", str(db_path), "--json"])
    assert rc == 0
    ids = [r["id"] for r in json.loads(capsys.readouterr().out)["items"]]
    assert ids == ["ses_helper_closed", "ses_helper_open"]

    # Role filter works with --parent.
    rc_role = oc_room.main(
        ["sessions", "--parent", "ses_lead", "--role", "helper", "--index-only", "--db", str(db_path), "--json"]
    )
    assert rc_role == 0 and len(json.loads(capsys.readouterr().out)["items"]) == 2

    # 2. `sessions --program` open vs --closed.
    rc_open = oc_room.main(["sessions", "--program", "[ap:PRG200]", "--index-only", "--db", str(db_path), "--json"])
    assert rc_open == 0
    assert sorted(r["id"] for r in json.loads(capsys.readouterr().out)["items"]) == [
        "ses_cond", "ses_helper_open", "ses_lead",
    ]

    rc_closed = oc_room.main(
        ["sessions", "--program", "[ap:PRG200]", "--closed", "--index-only", "--db", str(db_path), "--json"]
    )
    assert rc_closed == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)["items"]] == ["ses_helper_closed"]

    # Neither --parent nor --program refuses invalid_argument (exit 2).
    assert oc_room.main(["sessions", "--db", str(db_path), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # 3. `program [ap:PRG200] --tree` builds nested parent->children tree (open + closed).
    rc_plain = oc_room.main(["program", "[ap:PRG200]", "--index-only", "--db", str(db_path), "--json"])
    assert rc_plain == 0 and "agents_tree" not in json.loads(capsys.readouterr().out)["data"]

    rc_tree = oc_room.main(["program", "[ap:PRG200]", "--tree", "--index-only", "--db", str(db_path), "--json"])
    assert rc_tree == 0
    tree = json.loads(capsys.readouterr().out)["data"]["agents_tree"]
    assert len(tree) == 1 and tree[0]["session"]["id"] == "ses_cond"
    lead_node = tree[0]["children"][0]
    assert lead_node["session"]["id"] == "ses_lead"
    assert [c["session"]["id"] for c in lead_node["children"]] == ["ses_helper_closed", "ses_helper_open"]

    # Text rendering shows indented hierarchy cleanly.
    rc_txt = oc_room.main(["program", "[ap:PRG200]", "--tree", "--index-only", "--db", str(db_path)])
    txt = capsys.readouterr().out
    assert rc_txt == 0 and "agents:" in txt and "ses_cond" in txt and "ses_helper_closed" in txt

    # Cycle safety: even if a corrupt cycle exists in parent pointers, --tree terminates cleanly.
    with Store.open(db_path, create=False) as store:
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET parent = 'ses_lead' WHERE id = 'ses_cond'")
    rc_cyc = oc_room.main(["program", "[ap:PRG200]", "--tree", "--index-only", "--db", str(db_path), "--json"])
    assert rc_cyc == 0 and json.loads(capsys.readouterr().out)["data"]["agents_tree"]


def test_seat_bind_expect_holder_and_default_notice(tmp_path: Path, capsys):
    db_path = _seed_store(tmp_path)
    with Store.open(db_path, create=False) as store:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, holds_seat, covered_seq, program_kind, close_on_done, started_at, live_state
                ) VALUES (
                    'ses_inbox_1', 'opencode', 'standing', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 0, 0, 'freestanding', 0, 105.0, 'running'
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, holds_seat, covered_seq, program_kind, close_on_done, started_at, live_state
                ) VALUES (
                    'ses_inbox_2', 'opencode', 'standing', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 0, 0, 'freestanding', 0, 106.0, 'running'
                )"""
            )

    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}

    # 1. Bind vacant seat with default factual notice and explicit first --number 1.
    rc1 = oc_room.main(
        ["seat", "bind", "role:inbox", "--session", "ses_inbox_1", "--number", "1", "--db", str(db_path), "--json"],
        env=mgr_env,
    )
    assert rc1 == 0
    d1 = json.loads(capsys.readouterr().out)["data"]
    assert d1["seat_number"] == 1 and d1["seat_input"] is not None

    # Verify M1 key `bind:role:inbox:1` and plain default factual notice.
    with Store.open(db_path, create=False) as store:
        msg = store.read("SELECT key, kind, body FROM messages WHERE id = ?", (d1["seat_input"],))[0]
        assert msg["key"] == "bind:role:inbox:1"
        assert msg["kind"] == "notice"
        assert "ses_inbox_1" in msg["body"] and "role:inbox" in msg["body"]

    # 2. Binding held seat without --expect-holder refuses seat_occupied (CQ-3).
    rc_occ = oc_room.main(
        ["seat", "bind", "role:inbox", "--session", "ses_inbox_2", "--db", str(db_path), "--json"],
        env=mgr_env,
    )
    assert rc_occ == 4 and json.loads(capsys.readouterr().out)["error"]["code"] == "seat_occupied"

    # 3. Binding with wrong --expect-holder refuses holder_changed.
    rc_wrong = oc_room.main(
        ["seat", "bind", "role:inbox", "--session", "ses_inbox_2", "--expect-holder", "ses_other", "--db", str(db_path), "--json"],
        env=mgr_env,
    )
    assert rc_wrong == 4 and json.loads(capsys.readouterr().out)["error"]["code"] == "holder_changed"

    # 4. Binding with matching --expect-holder and custom --file succeeds and bumps seat_number to 2.
    notice_file = tmp_path / "bind_notice.txt"
    notice_file.write_text("Custom handover notice.", encoding="utf-8")
    rc2 = oc_room.main(
        [
            "seat", "bind", "role:inbox", "--session", "ses_inbox_2",
            "--expect-holder", "ses_inbox_1", "--file", str(notice_file),
            "--db", str(db_path), "--json",
        ],
        env=mgr_env,
    )
    assert rc2 == 0
    d2 = json.loads(capsys.readouterr().out)["data"]
    assert d2["seat_number"] == 2 and d2["previous"] == "ses_inbox_1"

    # Seat read reflects new holder.
    rc_read = oc_room.main(["seat", "role:inbox", "--db", str(db_path), "--json"])
    assert rc_read == 0 and json.loads(capsys.readouterr().out)["data"]["holder"] == "ses_inbox_2"


def test_policy_not_recorded_and_card_without_kind(tmp_path: Path, capsys):
    db_path = _seed_store(tmp_path)
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}

    # Policy on NULL kind reports not recorded.
    rc_pol = oc_room.main(["policy", "[ap:PRG200]", "--db", str(db_path)])
    pol_txt = capsys.readouterr().out
    assert rc_pol != 0 and "not recorded" in pol_txt.lower()

    # Card set and list work without --kind.
    rc_set = oc_room.main(
        ["card", "set", "[ap:PRG200]", "--purpose-text", "Ship C1", "--db", str(db_path), "--json"],
        env=mgr_env,
    )
    assert rc_set == 0 and json.loads(capsys.readouterr().out)["data"]["purpose_text"] == "Ship C1"

    rc_list = oc_room.main(["card", "list", "--db", str(db_path), "--json"])
    assert rc_list == 0 and json.loads(capsys.readouterr().out)["items"][0]["program"] == "[ap:PRG200]"


def test_allocator_export_mirrors_dry_run_and_fake_wf_failure(tmp_path: Path, capsys):
    db_path = _seed_store(tmp_path)
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}
    assert oc_room.main(
        ["allocator", "queue", "set", "[ap:PRG200]", "--class", "important", "--care", "careful", "--db", str(db_path), "--json"],
        env=mgr_env,
    ) == 0
    capsys.readouterr()

    # 1. --dry-run renders queue and ladders mirrors with zero Workflowy I/O.
    rc_dry = oc_room.main(["allocator", "export-mirrors", "--dry-run", "--page", "both", "--db", str(db_path), "--json"])
    assert rc_dry == 0
    dry_data = json.loads(capsys.readouterr().out)["data"]
    assert dry_data["dry_run"] is True and set(dry_data["texts"]) == {"queue", "ladders"}
    assert "[ap:PRG200]" in dry_data["texts"]["queue"]

    # 2. Publishing with fake Workflowy client succeeds when both pages succeed.
    writes: list[tuple[str, str]] = []

    class _OkWF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def edit_note(self, handle, *, note):
            writes.append((handle, note))
            return {"success": True}

    rc_ok = oc_room.main(
        ["allocator", "export-mirrors", "--page", "both", "--db", str(db_path), "--json"],
        wf_factory=_OkWF,
    )
    assert rc_ok == 0
    ok_data = json.loads(capsys.readouterr().out)["data"]
    assert ok_data["pushed"]["queue"]["mirror_synced"] is True
    assert ok_data["pushed"]["ladders"]["mirror_synced"] is True
    assert [h for h, _ in writes] == ["[ap:153CP4]", "[ap:UM3CSW]"]

    # 3. Failure on one page is reported by name and exits non-zero (CQ-2b, zero silent swallow).
    class _PartialFailWF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def edit_note(self, handle, *, note):
            if handle == "[ap:UM3CSW]":
                raise RuntimeError("ladders page offline")
            return {"success": True}

    rc_fail = oc_room.main(
        ["allocator", "export-mirrors", "--page", "both", "--db", str(db_path), "--json"],
        wf_factory=_PartialFailWF,
    )
    assert rc_fail != 0
    fail_out = json.loads(capsys.readouterr().out)
    assert fail_out["ok"] is False
    assert "ladders" in fail_out["error"]["message"]
    assert fail_out["data"]["failed"] == ["ladders"]
    assert fail_out["data"]["pushed"]["queue"]["mirror_synced"] is True
    assert fail_out["data"]["pushed"]["ladders"]["mirror_synced"] is False


def test_oc_seat_attested_job_start_and_prompt_source_forwarding(monkeypatch):
    calls: list[tuple[str, dict]] = []

    class _FakeHost:
        def call(self, verb: str, **params):
            calls.append((verb, dict(params)))
            return {"session": "cc-new-1"}

    monkeypatch.setattr(published_source, "identity_from_file", lambda _p: {"commit": "abc123def456"})

    # Fresh Claude launch with attested_job_start=True and system_prompt forwards both attested_job_start and prompt_source.
    sid = oc_seat._start_engine_session(
        store=None,  # type: ignore[arg-type]
        engine="claude",
        role="worker",
        program="[ap:PRG200]",
        socket="[ap:SCK1]",
        parent=None,
        model="anthropic/claude-opus-5-5",
        requested_model="anthropic/claude-opus-5-5",
        requested_ladder=None,
        requested_rung=None,
        variant="high",
        title="t",
        agent="opus55-high",
        row=None,
        target=None,
        seat=None,
        excluded_families=None,
        auto_resume_on_mail=1,
        close_on_done=1,
        caller_id=None,
        env={},
        attested_job_start=True,
        catalog=None,
        host=_FakeHost(),
        system_prompt="SYS PROMPT",
    )
    assert sid == "cc-new-1"
    assert calls[-1][0] == "launch"
    assert calls[-1][1]["attested_job_start"] is True
    assert calls[-1][1]["prompt_source"] == "abc123def456"

    # Fresh Neon launch when unpublished (identity_from_file returns None) omits prompt_source honestly.
    monkeypatch.setattr(published_source, "identity_from_file", lambda _p: None)
    oc_seat._start_engine_session(
        store=None,  # type: ignore[arg-type]
        engine="antigravity",
        role="worker",
        program="[ap:PRG200]",
        socket="[ap:SCK2]",
        parent=None,
        model="antigravity/gemini-4-neon",
        requested_model="antigravity/gemini-4-neon",
        requested_ladder=None,
        requested_rung=None,
        variant="xhigh",
        title="t",
        agent="quick-neon-xhigh",
        row=None,
        target=None,
        seat=None,
        excluded_families=None,
        auto_resume_on_mail=1,
        close_on_done=1,
        caller_id=None,
        env={},
        attested_job_start=True,
        catalog=None,
        host=_FakeHost(),
        system_prompt="NEON PROMPT",
    )
    assert calls[-1][0] == "antigravity" and calls[-1][1]["operation"] == "launch"
    assert calls[-1][1]["attested_job_start"] is True
    assert "prompt_source" not in calls[-1][1]

    # Fork NEVER overwrites inherited prompt_source when prompt_source is None, and refuses attested_job_start=True.
    monkeypatch.setattr(published_source, "identity_from_file", lambda _p: {"commit": "abc123def456"})
    oc_seat._start_engine_session(
        store=None,  # type: ignore[arg-type]
        engine="claude",
        role="worker",
        program="[ap:PRG200]",
        socket="[ap:SCK3]",
        parent="cc-base-1",
        model="anthropic/claude-opus-5-5",
        requested_model="anthropic/claude-opus-5-5",
        requested_ladder=None,
        requested_rung=None,
        variant="high",
        title="t",
        agent="opus55-high",
        row=None,
        target=None,
        seat=None,
        excluded_families=None,
        auto_resume_on_mail=1,
        close_on_done=1,
        caller_id="cc-base-1",
        env={},
        attested_job_start=False,
        catalog=None,
        host=_FakeHost(),
        fork_base="cc-base-1",
        system_prompt="IGNORED_ON_FORK_PS",
    )
    assert calls[-1][0] == "fork"
    assert "prompt_source" not in calls[-1][1]
    assert "attested_job_start" not in calls[-1][1]

    with pytest.raises(oc_backend.SeatError) as exc:
        oc_seat._start_engine_session(
            store=None,  # type: ignore[arg-type]
            engine="claude",
            role="worker",
            program="[ap:PRG200]",
            socket="[ap:SCK4]",
            parent="cc-base-1",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            requested_ladder=None,
            requested_rung=None,
            variant="high",
            title="t",
            agent="opus55-high",
            row=None,
            target=None,
            seat=None,
            excluded_families=None,
            auto_resume_on_mail=1,
            close_on_done=1,
            caller_id=None,
            env={},
            attested_job_start=True,
            catalog=None,
            host=_FakeHost(),
            fork_base="cc-base-1",
        )
    assert exc.value.code == "invalid_argument"


def test_oc_launch_prompt_source_forwarding(monkeypatch):
    from claude_headless import seat_prompt

    monkeypatch.setattr(seat_prompt, "compose_conductor_prompt", lambda: {"text": "CLAUDE COND"})
    monkeypatch.setattr(seat_prompt, "compose_agy_conductor_prompt", lambda: {"text": "AGY COND"})

    calls: list[tuple[str, dict]] = []

    class _FakeHost:
        def call(self, verb: str, **params):
            calls.append((verb, dict(params)))
            return {"session": "cc-cond-1"}

    monkeypatch.setattr(published_source, "identity_from_file", lambda _p: {"commit": "deadbeef1234"})
    sid_c, _ = oc_launch._start_conductor_no_input(
        engine="claude",
        choice={"model": "claude-opus-5-5", "effort": "xhigh"},
        canonical_model="anthropic/claude-opus-5-5",
        variant="xhigh",
        program="[ap:PRG200]",
        title="Cond",
        parent="cc-mgr-1",
        target=None,
        excluded_families=[],
        host=_FakeHost(),
    )
    assert sid_c == "cc-cond-1" and calls[-1][1]["prompt_source"] == "deadbeef1234"

    sid_a, _ = oc_launch._start_conductor_no_input(
        engine="antigravity",
        choice={"model": "gemini-4-neon", "effort": "xhigh"},
        canonical_model="antigravity/gemini-4-neon",
        variant="xhigh",
        program="[ap:PRG200]",
        title="Cond",
        parent="cc-mgr-1",
        target=None,
        excluded_families=[],
        host=_FakeHost(),
    )
    assert sid_a == "cc-cond-1" and calls[-1][1]["prompt_source"] == "deadbeef1234"

    # Unpublished tree omits prompt_source (never fabricates).
    monkeypatch.setattr(published_source, "identity_from_file", lambda _p: None)
    oc_launch._start_conductor_no_input(
        engine="claude",
        choice={"model": "claude-opus-5-5", "effort": "xhigh"},
        canonical_model="anthropic/claude-opus-5-5",
        variant="xhigh",
        program="[ap:PRG200]",
        title="Cond",
        parent="cc-mgr-1",
        target=None,
        excluded_families=[],
        host=_FakeHost(),
    )
    assert "prompt_source" not in calls[-1][1]


def test_oc_seat_main_receipt_session_non_null(monkeypatch, capsys):
    def fake_quick(args, *, receipt=None):
        if receipt is not None:
            receipt.update({
                "session": "cc-receipt-42",
                "socket": "[ap:SCK9]",
                "agent": "quick-sol61-high",
                "allocation": "created",
                "ignited": True,
            })
        return 0

    monkeypatch.setattr(oc_seat, "cmd_quick", fake_quick)
    rc = oc_seat.main(["quick", "--agent", "quick-sol61-high", "--socket", "[ap:SCK9]", "--no-wait", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["outcome"] == "ok"
    assert payload["session"] == "cc-receipt-42"


def test_oc_seat_stop_session_engine_opencode_failure_and_unknown_engine(tmp_path: Path, monkeypatch, capsys):
    # [ap:40QKKD] rev 5 §2.1/§4.1: oc_seat.close_session deleted -> oc_seat.stop_session;
    # OpenCode interrupt returning non-2xx raises RuntimeError matching oc_seal wording,
    # keeping live_state='stopped' (ended_by_act=True) durable, and cmd_close exits non-zero reporting it loudly.
    db_path = _seed_store(tmp_path, name="stop_err.sqlite3")
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (503, {"error": "down"}))

    with Store.open(db_path, create=False) as store:
        room = Room.over(store)
        with pytest.raises(RuntimeError, match=r"OpenCode engine stop failed for ses_helper_open \(HTTP 503\)"):
            oc_seat.stop_session(
                "ses_helper_open",
                store=store,
                room=room,
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
            )
        # live_state='stopped' / ended_by_act=True stayed durable despite engine stop failure.
        helper_row = room.session("ses_helper_open", live=False)["data"]
        assert (helper_row["live_state"], helper_row["ended_by_act"]) == ("stopped", True)

        # cmd_close reports the stop failure to stderr and exits non-zero.
        rc = oc_seat.cmd_close(
            SimpleNamespace(sid="ses_lead"),
            store=store,
            room=room,
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
        )
        captured = capsys.readouterr()
        assert rc != 0
        assert "OpenCode engine stop failed for ses_lead (HTTP 503)" in captured.err
        assert "stopped ses_lead" not in captured.out
        lead_row = room.session("ses_lead", live=False)["data"]
        assert (lead_row["live_state"], lead_row["ended_by_act"]) == ("stopped", True)

    # 1b. OpenCode interrupt raising an exception also raises RuntimeError (never swallowed).
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (_ for _ in ()).throw(OSError("conn refused")))
    with pytest.raises(RuntimeError, match=r"OpenCode engine stop failed for ses_x.*conn refused"):
        oc_seat._stop_session_engine("opencode", "ses_x", 1)

    # 2. Unknown engine raises RuntimeError naming it (never silently succeeds).
    with pytest.raises(RuntimeError, match=r"bogus_engine"):
        oc_seat._stop_session_engine("bogus_engine", "ses_x", 1)


def test_oc_room_ast_zero_broken_imports_and_no_open_commands():
    room_path = Path(oc_room.__file__)
    src = room_path.read_text(encoding="utf-8")
    assert "open_commands" not in src
    tree = ast.parse(src)
    broken = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                try:
                    importlib.import_module(alias.name)
                except Exception as exc:
                    broken.append((node.lineno, alias.name, repr(exc)))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            try:
                m = importlib.import_module(mod)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    if not hasattr(m, alias.name):
                        try:
                            importlib.import_module(f"{mod}.{alias.name}")
                        except Exception as exc:
                            broken.append((node.lineno, f"{mod}.{alias.name}", repr(exc)))
            except Exception as exc:
                broken.append((node.lineno, mod, repr(exc)))
    assert broken == []


def test_oc_room_seat_bind_program_from_active_desk_run(tmp_path: Path, capsys):
    """Test #9 ([ap:5PS34L] Piece 2): oc.sh room seat bind program:[ap:P] admits active desk-run, refuses finished & role:inbox."""
    db_path = _seed_store(tmp_path, name="seat_bind_dr.sqlite3")
    with Store.open(db_path, create=False) as store:
        with store.write("state") as tx:
            for sid, role, prog in (
                ("ses_dr_open", "desk-run", None),
                ("ses_dr_fin", "desk-run", None),
                ("ses_cond_next", "conductor", "[ap:PRG200]"),
                ("ses_inbox_cand", "inbox", None),
            ):
                # [ap:40QKKD] rev 5 §2.1/§2.2: sessions.active_desk_run requires live_state='running'.
                tx.execute(
                    "INSERT INTO sessions (id, engine, program, role, holds_seat, covered_seq, program_kind, close_on_done, started_at, live_state) "
                    "VALUES (?, 'opencode', ?, ?, 0, 0, ?, 0, 105.0, 'running')",
                    (sid, prog, role, "program" if prog else "freestanding"),
                )
        with store.write("desk") as dtx:
            dtx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
                "VALUES ('DK-RB-1', 'Desk-1', 'ses_dr_open', 'ses_mgr', 'open', 1, 105.0, 0)"
            )
            dtx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
                "VALUES ('DK-RB-2', 'Desk-2', 'ses_dr_fin', 'ses_mgr', 'finished', 2, 105.0, 0)"
            )

    # 1. Finished desk-run refused exit 3 (no_authority).
    rc_fin = oc_room.main(
        ["seat", "bind", "program:[ap:PRG200]", "--session", "ses_cond_next", "--expect-holder", "ses_cond", "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_dr_fin"},
    )
    out_fin = json.loads(capsys.readouterr().out)
    assert rc_fin == 3 and out_fin["error"]["code"] == "no_authority"

    # 2. Active desk-run refused exit 3 on standing role:inbox.
    rc_stand = oc_room.main(
        ["seat", "bind", "role:inbox", "--session", "ses_inbox_cand", "--number", "1", "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_dr_open"},
    )
    out_stand = json.loads(capsys.readouterr().out)
    assert rc_stand == 3 and out_stand["error"]["code"] == "no_authority"

    # 3. Active desk-run succeeds on program:[ap:PRG200].
    rc_ok = oc_room.main(
        ["seat", "bind", "program:[ap:PRG200]", "--session", "ses_cond_next", "--expect-holder", "ses_cond", "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_dr_open"},
    )
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0 and out_ok["data"]["seat_number"] == 2 and out_ok["data"]["session"] == "ses_cond_next"


def test_oc_room_card_set_and_owed_put_close_refuse_unseated_worker(tmp_path: Path, capsys):
    """Test #10 ([ap:5PS34L] Piece 3): oc.sh room card set / owed put|close refuse unseated worker (exit 3, zero writes)."""
    db_path = _seed_store(tmp_path, name="card_bypass.sqlite3")
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}
    worker_env = {"OPENCODE_SESSION_ID": "ses_lead"}  # open unseated worker (holds_seat=0)

    # Seed valid card and Owed item as role:primary first.
    assert oc_room.main(
        ["card", "set", "[ap:PRG200]", "--purpose-text", "Original purpose", "--db", str(db_path), "--json"],
        env=mgr_env,
    ) == 0
    capsys.readouterr()
    assert oc_room.main(
        [
            "owed", "put", "[ap:PRG200]", "ow-1",
            "--action-kind", "action", "--owners", "manager", "--urgency", "batch",
            "--text", "Verify activation", "--db", str(db_path), "--json",
        ],
        env=mgr_env,
    ) == 0
    capsys.readouterr()

    # Unseated worker MUST be refused exit 3 (no_authority) on all three writes with zero DB mutation.
    for argv in (
        ["card", "set", "[ap:PRG200]", "--purpose-text", "hijack"],
        ["owed", "put", "[ap:PRG200]", "ow-2", "--action-kind", "action", "--owners", "manager", "--urgency", "batch", "--text", "hijack"],
        ["owed", "close", "[ap:PRG200]", "ow-1"],
    ):
        rc = oc_room.main([*argv, "--db", str(db_path), "--json"], env=worker_env)
        out = json.loads(capsys.readouterr().out)
        assert rc == 3 and out["ok"] is False and out["error"]["code"] == "no_authority", (argv, rc, out)

    with Store.reader(db_path) as reader:
        room = Room.over(reader)
        cards_items = room.program_cards(programs=["[ap:PRG200]"])["items"]
        assert len(cards_items) == 1 and cards_items[0]["purpose_text"] == "Original purpose"
        owed_items = room.owed(program="[ap:PRG200]")["items"]
        assert len(owed_items) == 1 and owed_items[0]["owed_id"] == "ow-1" and owed_items[0]["state"] == "open"


def test_oc_room_owed_list_23_items_capped_page_and_continuation(tmp_path: Path, capsys):
    """Primary intake proof ([ap:SM6VH0] / [ap:VDRP6D]): default 20-item Owed page reports has_more + next_cursor."""
    db_path = tmp_path / "owed_23.sqlite3"
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        prog_cards.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:TST001]', 'full', 'Owed Paging Proof', 'open', '[]', 100.0, 'engine')"
            )
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_cards (program, purpose_text, updated_at) "
                "VALUES ('[ap:TST001]', 'Verify capped Owed pagination', 1000.0)"
            )
            for idx in range(1, 24):
                owed_id = f"ow-{idx:02d}"
                # Tie created_at across the 20/21 page boundary (ow-19, ow-20, ow-21).
                if idx in (19, 20, 21):
                    created_at = 2000.0
                elif idx < 19:
                    created_at = 1000.0 + float(idx)
                else:
                    created_at = 2000.0 + float(idx - 20)
                tx.execute(
                    "INSERT INTO prog_owed "
                    "(program, owed_id, action_kind, text, state, urgency, created_at, updated_at) "
                    "VALUES ('[ap:TST001]', ?, 'action', ?, 'open', 'batch', ?, ?)",
                    (owed_id, f"Obligation {idx}", created_at, created_at),
                )
                owners = ("dan", "manager") if idx in (1, 20, 21) else ("conductor",)
                for actor in owners:
                    tx.execute(
                        "INSERT INTO prog_owed_owners (program, owed_id, actor) VALUES ('[ap:TST001]', ?, ?)",
                        (owed_id, actor),
                    )

    # Full list via --limit 500 establishes the 23-item baseline.
    rc_full = oc_room.main(
        ["owed", "list", "--program", "[ap:TST001]", "--state", "open", "--limit", "500", "--db", str(db_path), "--json"]
    )
    full = json.loads(capsys.readouterr().out)
    assert rc_full == 0 and full["ok"] is True
    assert len(full["items"]) == 23
    assert full["has_more"] is False and full["next_cursor"] is None
    expected_ids = [item["owed_id"] for item in full["items"]]

    # Default page (limit=20) must report has_more=True and a non-null next_cursor.
    rc_p1 = oc_room.main(
        ["owed", "list", "--program", "[ap:TST001]", "--state", "open", "--db", str(db_path), "--json"]
    )
    p1 = json.loads(capsys.readouterr().out)
    assert rc_p1 == 0 and p1["ok"] is True
    assert len(p1["items"]) == 20
    assert p1["has_more"] is True
    assert isinstance(p1["next_cursor"], str) and p1["next_cursor"]

    # Page 2 via --cursor drains the remaining 3 items cleanly.
    rc_p2 = oc_room.main(
        [
            "owed", "list", "--program", "[ap:TST001]", "--state", "open",
            "--cursor", p1["next_cursor"], "--db", str(db_path), "--json",
        ]
    )
    p2 = json.loads(capsys.readouterr().out)
    assert rc_p2 == 0 and p2["ok"] is True
    assert len(p2["items"]) == 3
    assert p2["has_more"] is False and p2["next_cursor"] is None

    combined = p1["items"] + p2["items"]
    combined_ids = [item["owed_id"] for item in combined]
    assert combined_ids == expected_ids
    assert len(set(combined_ids)) == 23
    by_id = {item["owed_id"]: item for item in combined}
    assert by_id["ow-01"]["owners"] == ["dan", "manager"]
    assert by_id["ow-20"]["owners"] == ["dan", "manager"]
    assert by_id["ow-21"]["owners"] == ["dan", "manager"]

    # Text mode shows next cursor on page 1 and omits it on final page 2.
    rc_txt1 = oc_room.main(["owed", "list", "--program", "[ap:TST001]", "--state", "open", "--db", str(db_path)])
    txt1 = capsys.readouterr().out
    assert rc_txt1 == 0 and f"next cursor: {p1['next_cursor']}" in txt1

    rc_txt2 = oc_room.main(
        ["owed", "list", "--program", "[ap:TST001]", "--state", "open", "--cursor", p1["next_cursor"], "--db", str(db_path)]
    )
    txt2 = capsys.readouterr().out
    assert rc_txt2 == 0 and "next cursor:" not in txt2

    # Invalid cursor refuses invalid_argument (exit 2).
    rc_bad = oc_room.main(
        ["owed", "list", "--program", "[ap:TST001]", "--cursor", "bad-cursor", "--db", str(db_path), "--json"]
    )
    bad = json.loads(capsys.readouterr().out)
    assert rc_bad == 2 and bad["ok"] is False and bad["error"]["code"] == "invalid_argument"


def test_oc_room_sibling_list_readers_cursor_paging_and_validation(tmp_path: Path, capsys):
    """All 6 sibling CLI list readers forward --cursor, report truthful has_more/next_cursor, and validate --limit 0."""
    from engine.prog import reports as prog_reports
    from engine.relay import schema as relay_schema
    from engine.seats import forks as seats_forks

    db_path = tmp_path / "sibling_paging.sqlite3"
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        prog_cards.ensure(store)
        prog_reports.ensure(store)
        seats_forks.ensure(store)
        alloc_schema.ensure(store)
        relay_schema.ensure(store)

        with store.write("state") as tx:
            for idx in range(1, 6):
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                    "VALUES (?, 'full', ?, 'open', '[]', 100.0, 'engine')",
                    (f"[ap:CRD00{idx}]", f"Program {idx}"),
                )

        # 5 prog_cards + 5 prog_reports (with timestamp ties across the 2/3 page boundary: 500, 400, 400, 300, 200).
        stamps = (500.0, 400.0, 400.0, 300.0, 200.0)
        with store.write("prog") as tx:
            for idx, ts in enumerate(stamps, 1):
                tx.execute(
                    "INSERT INTO prog_cards (program, purpose_text, updated_at) VALUES (?, ?, ?)",
                    (f"[ap:CRD00{idx}]", f"Card {idx}", ts),
                )
                tx.execute(
                    "INSERT INTO prog_reports (report_ap, title, home_program, trigger_kind, state, created_at) "
                    "VALUES (?, ?, '[ap:CRD001]', 'stop', 'open', ?)",
                    (f"[ap:RPT00{idx}]", f"Report {idx}", ts),
                )
            tx.execute(
                "INSERT INTO prog_report_links (report_ap, target_ap, link_kind) "
                "VALUES ('[ap:RPT002]', '[ap:CRD002]', 'also_program')"
            )

        # 5 seats_fork_reports (reported_at tie across page boundary: manager 500 sub '' ts 400 on fk2 & fk3).
        fork_specs = (
            ("ses_fk1", 500, "", 500.0),
            ("ses_fk2", 500, "", 400.0),
            ("ses_fk3", 500, "", 400.0),
            ("ses_fk4", 500, "a", 600.0),
            ("ses_fk5", 499, "", 900.0),
        )
        with store.write("seats") as tx:
            for sid, mnum, msub, ts in fork_specs:
                tx.execute(
                    "INSERT INTO seats_fork_reports "
                    "(fork_session, manager_session_num, manager_session_sub, manager_session_id, "
                    "fork_kind, route_kind, reported_at) "
                    "VALUES (?, ?, ?, 'ses_mgr', 'quick_fork', 'done', ?)",
                    (sid, mnum, msub, ts),
                )
                tx.execute(
                    "INSERT INTO seats_fork_programs (fork_session, seq, program_ap, disposition) "
                    "VALUES (?, 1, '[ap:CRD001]', 'engaged')",
                    (sid,),
                )

        # 5 alloc_directives (created_at tie across page boundary: 500, 400, 400, 300, 200).
        with store.write("alloc") as tx:
            for idx, ts in enumerate(stamps, 1):
                did = f"dir-{idx}"
                tx.execute(
                    "INSERT INTO alloc_directives "
                    "(directive_id, directive_version, program, verb, disposition, supersedes_directive_id, "
                    "message_id, has_lines, lines, lines_held_by_dan, has_audit_level, audit_level, has_seats, "
                    "has_closed_families, closed_families_json, has_wait, wait_until, wait_reason, wait_account, "
                    "why, has_line_summary, line_summary, has_message_body, message_body, created_at, created_by) "
                    "VALUES (?, ?, '[ap:CRD001]', 'run', 'superseded', NULL, ?, 0, NULL, 0, 0, NULL, 1, "
                    "0, NULL, 0, NULL, '', '', 'why', 0, NULL, 0, NULL, ?, 'ses_mgr')",
                    (did, idx, f"M-{idx}", ts),
                )
                tx.execute(
                    "INSERT INTO alloc_directive_seats "
                    "(directive_id, role_or_ladder, rank_order, agent, account, slot_count) "
                    "VALUES (?, 'worker', 0, 'quick-neon-xhigh', '', 1)",
                    (did,),
                )

        # 5 relay_series + 5 relay_test_runs (both with timestamp ties across page boundary).
        with store.write("relay") as tx:
            for idx, ts in enumerate(stamps, 1):
                tx.execute(
                    "INSERT INTO relay_series "
                    "(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, worktree_path, "
                    "record_format, state, started_at, updated_at) "
                    "VALUES (?, '[ap:CRD001]', '[ap:PRM001]', 'sha', '/tmp/wt', 3, 'running', ?, ?)",
                    (f"[ap:SER00{idx}]", ts, ts),
                )
            for idx, ts in enumerate(stamps, 1):
                tx.execute(
                    "INSERT INTO relay_test_runs "
                    "(run_id, series_ap, leg_num, scope_kind, test_selector, exit_code, "
                    "passed, failed, errors, duration_s, recorded_at) "
                    "VALUES (?, '[ap:SER001]', 1, 'landing', 'pytest', 0, 1, 0, 0, 1.0, ?)",
                    (f"run-{idx}", ts),
                )

    def _drain_cli(base_argv: list[str], id_key: str, expected_order: list[str]) -> None:
        rc_all = oc_room.main([*base_argv, "--limit", "50", "--db", str(db_path), "--json"])
        all_out = json.loads(capsys.readouterr().out)
        assert rc_all == 0 and all_out["ok"] is True, (base_argv, all_out)
        assert all_out["has_more"] is False and all_out["next_cursor"] is None
        assert [row[id_key] for row in all_out["items"]] == expected_order

        collected: list[str] = []
        cursor: str | None = None
        pages = 0
        first_cursor: str | None = None
        last_cursor_in: str | None = None
        while True:
            argv = [*base_argv, "--limit", "2", "--db", str(db_path), "--json"]
            if cursor is not None:
                argv.extend(["--cursor", cursor])
            rc = oc_room.main(argv)
            out = json.loads(capsys.readouterr().out)
            assert rc == 0 and out["ok"] is True, (base_argv, pages, out)
            pages += 1
            collected.extend(row[id_key] for row in out["items"])
            if pages < 3:
                assert len(out["items"]) == 2
                assert out["has_more"] is True
                assert isinstance(out["next_cursor"], str) and out["next_cursor"]
                if pages == 1:
                    first_cursor = out["next_cursor"]
                last_cursor_in = out["next_cursor"]
                cursor = out["next_cursor"]
            else:
                assert len(out["items"]) == 1
                assert out["has_more"] is False and out["next_cursor"] is None
                break
        assert collected == expected_order

        # Text output includes next cursor on page 1 and omits it on final page 3.
        rc_t1 = oc_room.main([*base_argv, "--limit", "2", "--db", str(db_path)])
        t1 = capsys.readouterr().out
        assert rc_t1 == 0 and f"next cursor: {first_cursor}" in t1
        rc_t3 = oc_room.main([*base_argv, "--limit", "2", "--cursor", str(last_cursor_in), "--db", str(db_path)])
        t3 = capsys.readouterr().out
        assert rc_t3 == 0 and "next cursor:" not in t3

        # Invalid cursor refuses invalid_argument (exit 2).
        rc_bad = oc_room.main([*base_argv, "--cursor", "bad-cursor", "--db", str(db_path), "--json"])
        bad = json.loads(capsys.readouterr().out)
        assert rc_bad == 2 and bad["ok"] is False and bad["error"]["code"] == "invalid_argument"

    _drain_cli(["reports", "list"], "report_ap", [f"[ap:RPT00{i}]" for i in range(1, 6)])
    _drain_cli(["card", "list"], "program", [f"[ap:CRD00{i}]" for i in range(1, 6)])
    _drain_cli(["cards"], "program", [f"[ap:CRD00{i}]" for i in range(1, 6)])
    _drain_cli(["fork", "list"], "fork_session", ["ses_fk1", "ses_fk2", "ses_fk3", "ses_fk4", "ses_fk5"])
    _drain_cli(["allocator", "directive", "list"], "directive_id", [f"dir-{i}" for i in range(1, 6)])
    _drain_cli(["relay", "series"], "series_ap", [f"[ap:SER00{i}]" for i in range(1, 6)])
    _drain_cli(["relay", "test-runs", "[ap:SER001]"], "run_id", [f"run-{i}" for i in range(1, 6)])

    # allocator directive list --limit 0 refuses invalid_argument instead of silently coercing to 20.
    rc_zero = oc_room.main(["allocator", "directive", "list", "--limit", "0", "--db", str(db_path), "--json"])
    zero = json.loads(capsys.readouterr().out)
    assert rc_zero == 2 and zero["ok"] is False and zero["error"]["code"] == "invalid_argument"
