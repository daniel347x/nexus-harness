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
