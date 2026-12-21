"""9d attribution witnesses on the rebuilt v7 usage ledger.

Attribution is declared, never inferred. A session's program root, standing seat and role are Room's:
`usage_db_sources` copies them, `usage_db_lines` labels one line from that program's kind (a helper inherits its parent's line),
`usage_db_report` totals by program, and `usage_db_claude` reads a transcript only at the path Room records. A
pre-cutover row keeps the values it already carried.

The retired role ladder and `engine.meta.vocab` are not attribution sources. The standing-seat witness also
checks the real CLI and pane usage projections against the classified private ledger."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_lines as db_lines  # noqa: E402
from usage_db_claude import ingest_claude  # noqa: E402
from usage_db_report import make_report  # noqa: E402
from usage_db_sources import (  # noqa: E402
    birth_lane_owner,
    classify_sessions,
    lane_display_name,
    normalize_lane_key,
)
from usage_db_store import connect, upsert_call, upsert_session  # noqa: E402

END = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc).timestamp()
START = END - 7200
PROG = "[ap:PROG01]"
PROG2 = "[ap:PROG02]"


def _answer(**kw):
    """Room._answer's two shapes: a data reply and an error reply."""
    if kw.get("data") is not None:
        return {"ok": True, "as_of": 1_800_000_000.0, "data": kw["data"], "error": None}
    code, message = kw["code"], kw["message"]
    return {"ok": False, "code": code, "message": message, "as_of": 1_800_000_000.0, "data": None,
            "items": None, "has_more": False, "next_cursor": None,
            "error": {"code": code, "message": message}}


class Room:
    """A Room serving session and program_kind reads in Room._answer's strict shape."""

    def __init__(self, sessions=None, *, kinds=None):
        self._sessions = sessions or {}
        self._kinds = kinds or {}
        self.session_reads: list[str] = []

    def session(self, sid, *, live=False):
        del live
        self.session_reads.append(sid)
        found = self._sessions.get(sid)
        return _answer(data=found) if found is not None else _answer(code="not_found",
                                                                    message=f"session not found: {sid}")

    def program_kind(self, handle):
        kind = self._kinds.get(handle)
        if kind:
            return _answer(data={"id": handle, "kind": kind})
        return _answer(code="not_recorded", message=f"no program kind for {handle}")


def record(sid, *, role="quick worker", program=None, **fields):
    """One Room session record's declared fields."""
    base = {"id": sid, "engine": "opencode", "role": role, "program": program, "agent": "quick-ds41ollama-flash",
            "model": {"providerID": "ollama-cloud", "id": "deepseek-v4.1-flash", "variant": "max"},
            "requested_model": None, "socket": None, "parent": None, "engine_session_id": f"native-{sid}",
            "login": None, "started_at": START + 5, "label": sid, "row": None, "transcript_path": None}
    base.update(fields)
    return base


def _add_call(db, sid, idx, *, provider="anthropic", usd=1.0, at=START + 30, tokens=1000):
    upsert_call(db, {
        "id": f"{sid}/c{idx}",
        "session_id": sid,
        "timestamp": at,
        "provider": provider,
        "model": "claude-opus-5-5" if provider == "anthropic" else "gpt-6.2-sol",
        "api_proxy_usd": usd,
        "usage_known": 1,
        "input_uncached": 100,
        "cache_read": 900,
        "cache_write": 0,
        "output": 50,
        "context_tokens": tokens,
        "billing_account": "personal" if provider == "anthropic" else "main",
    })


def _seed_claude_meter(db):
    db.executemany(
        "INSERT INTO quota_readings(id, observed_at, sampled_at, provider, account, window, unit, "
        "limit_value, used_percent, resets_at, status, raw, meter_kind, rollup_kind, budget_period_kind) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(f"claude:{at}", at, at, "claude", "personal", "weekly", "percent", 100, pct, END + 36000, "ok", "{}",
          "window", "general", "weekly") for at, pct in ((END - 21600, 10), (END, 20))],
    )


class Lanes(unittest.TestCase):
    """The named-lane helpers: a lane key is a lane, never a handle or a generic owner."""

    def test_a_birth_stamped_owner_is_a_lane_and_a_generic_owner_is_not(self):
        for lane in ("memory", "engine", "finder", "desk", "probe"):
            self.assertEqual(birth_lane_owner(lane), lane)
            self.assertEqual(normalize_lane_key(lane), lane)
            # The title reader takes the declared roles it is given (`roles=`), never a global sidecar.
            self.assertEqual(lane_display_name(lane, roles={}), lane.capitalize())
        for nothing in ("[ap:TE5SN4]", "program", "manager", "standing", "", None):
            self.assertIsNone(birth_lane_owner(nothing), nothing)
        self.assertEqual(birth_lane_owner("standing:inbox"), "standing:inbox")
        self.assertEqual(normalize_lane_key("standing:inbox"), "inbox")
        self.assertEqual(normalize_lane_key("lane:memory"), "memory")
        # A standing lane says whose seat it is: the declared title when there is one, its own words otherwise.
        self.assertEqual(lane_display_name("standing:inbox", roles={"inbox": {"title": "Inbox"}}), "Inbox agent")
        self.assertEqual(lane_display_name("standing:triage", roles={}), "Triage agent")
        self.assertEqual(lane_display_name("managers", roles={}), "Manager conversations")
        self.assertEqual(lane_display_name("forks", roles={}), "Forks and forklifts")
        self.assertEqual(lane_display_name("unattributed", roles={}), "Unattributed")

    def test_the_standing_role_reader_reads_a_role_table_of_held_roles_only(self):
        from usage_db_sources import STANDING_ROLES_PATH, standing_roles, standing_seat_role

        # Real config/standing_roles.toml declares [role.*] and resolves default lane_display_name without error.
        shipped = standing_roles()
        self.assertIn("inbox", shipped)
        self.assertIn("allocator", shipped)
        self.assertNotIn("primary", shipped)
        self.assertNotIn("watch", shipped)
        self.assertEqual(lane_display_name("standing:inbox"), "Inbox agent")
        self.assertEqual(lane_display_name("standing:allocator"), "Allocator agent")

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "standing_roles.toml"
        # The owner's current schema requires all four roles and their complete launch metadata.
        path.write_text(STANDING_ROLES_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(sorted(standing_roles(path=path)), ["allocator", "desk", "inbox"])
        self.assertEqual(standing_seat_role("inbox"), "inbox agent")
        self.assertEqual(standing_seat_role("allocator"), "allocator")


class Reporting(unittest.TestCase):
    """One ledger of lanes: classify from Room, label one line each, report by program."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "usage.sqlite")
        self.sessions = {
            "ses-desk": record("ses-desk", role="desk", program="lane:desk", label="Desk-425"),
            "ses-report": record("ses-report", role="desk report", program="lane:desk"),
            "ses-engine": record("ses-engine", role="engine", program="lane:engine"),
            "ses-cw": record("ses-cw", role="memory", program="lane:memory"),
            "ses-helper": record("ses-helper", role="helper", program="lane:memory", parent="ses-cw"),
            "ses-boom": record("ses-boom", role="boom", program="lane:boom"),
        }
        for sid in self.sessions:
            self.db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES (?,?,?)",
                            (sid, "opencode", START))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def rows(self):
        return {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM sessions")}

    def test_every_room_program_lands_on_its_own_line_and_the_report_totals_by_it(self):
        receipt = classify_sessions(self.db, Room(self.sessions))
        self.assertEqual(receipt["errors"], [])
        for sid, meta in self.sessions.items():
            row = self.rows()[sid]
            self.assertEqual(row["program_root"], meta["program"], sid)
            self.assertEqual(row["seat_role"], meta["role"], sid)
        for n, sid in enumerate(self.sessions, 1):
            _add_call(self.db, sid, n)
        _seed_claude_meter(self.db)

        labelled = db_lines.label_lines(self.db)
        self.assertEqual((labelled["sessions"], labelled["changed"], labelled["removed"]),
                         (len(self.sessions), len(self.sessions), 0))
        lines = {r["session_id"]: dict(r) for r in self.db.execute("SELECT * FROM session_lines")}
        self.assertEqual(lines["ses-desk"]["line"], "lane:desk")
        self.assertEqual(lines["ses-desk"]["line_basis"], "room:program_kind=lane")
        self.assertEqual(lines["ses-desk"]["kind"], "desk")
        self.assertEqual(lines["ses-desk"]["kind_basis"], "room:role")
        self.assertEqual(lines["ses-helper"]["line"], "lane:memory")
        self.assertEqual(db_lines.label_lines(self.db)["changed"], 0)

        rep = make_report(self.db, START, END)
        programs = {r["program"]: r["sessions"] for r in rep["programs"]}
        self.assertEqual(programs, {"lane:desk": 2, "lane:engine": 1, "lane:memory": 2, "lane:boom": 1})
        self.assertEqual(rep["coverage"]["unknown_role_calls"], 0)

        cov = db_lines.coverage(self.db)
        self.assertEqual(cov["rules"], db_lines.LINES_VERSION)
        self.assertEqual(cov["tokens"], 6 * 1050)                     # every call's tokens, one line each
        self.assertEqual({r["program_kind"] for r in cov["program_kinds"]}, {"lane"})
        self.assertEqual(cov["line_basis"], [{"line_basis": "room:program_kind=lane", "sessions": 6, "tokens": 6300,
                                              "share": 1.0}])

    def test_a_helpers_line_is_the_program_line_its_parent_holds(self):
        """A one-line program gives its own line; a program-kind a `[ap:]` program reports has no line of its own, so a
        helper inherits its parent's, and a helper whose parent sits elsewhere has none."""
        sessions = {
            "cc-lead": record("cc-lead", role="conductor", program=PROG, engine="claude"),
            "cc-help": record("cc-help", role="helper", program=PROG, engine="claude", parent="cc-lead"),
            "cc-stray": record("cc-stray", role="helper", program=PROG2, engine="claude", parent="cc-lead"),
        }
        for sid in sessions:
            self.db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES (?,?,?)",
                            (sid, "claude", START))
        self.db.commit()
        classify_sessions(self.db, Room(sessions, kinds={PROG: "program", PROG2: "program"}))
        db_lines.label_lines(self.db, room=Room(sessions, kinds={PROG: "program", PROG2: "program"}))
        lines = {r["session_id"]: dict(r) for r in self.db.execute("SELECT * FROM session_lines")}
        self.assertEqual((lines["cc-lead"]["line"], lines["cc-lead"]["line_basis"]), ("*", "room:conductor"))
        self.assertEqual((lines["cc-help"]["line"], lines["cc-help"]["line_basis"]), ("*", "room:parent"))
        self.assertEqual((lines["cc-stray"]["line"], lines["cc-stray"]["line_basis"]), (None, "not recorded"))
        self.assertEqual(lines["cc-help"]["kind"], "helper")

    def test_a_session_with_no_room_program_is_labelled_not_recorded_and_never_guessed(self):
        self.sessions["ses-boom"] = record("ses-boom", role=None, program=None, label="Boom-001")
        classify_sessions(self.db, Room(self.sessions))
        db_lines.label_lines(self.db)
        line = dict(self.db.execute("SELECT * FROM session_lines WHERE session_id='ses-boom'").fetchone())
        self.assertEqual((line["line"], line["line_basis"]), (None, "no program"))
        self.assertEqual((line["kind"], line["kind_basis"]), ("not recorded", "not recorded"))


def test_real_room_standing_seats_file_spend_under_their_declared_lanes(tmp_path, monkeypatch):
    """WO-6: program-less standing births, not synthetic lane programs, reach both spend readers."""
    from engine.purge import schema as purge_schema
    from engine.room import Room as EngineRoom
    from engine.state import start_write_modules
    from engine.state import schema as state_schema, sessions as state_sessions
    from engine.store import Store
    from engine.supervision import schema as supervision_schema
    import oc_view_usage

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "transcription-pane"))
    import pane_tokens

    with Store.memory() as private:
        state_schema.ensure(private)
        supervision_schema.ensure(private)
        # [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state with one primary-key read on purges.
        purge_schema.ensure(private)
        room = EngineRoom.over(private)
        db = connect(tmp_path / "usage.sqlite")
        try:
            for number, name in enumerate(("desk", "inbox", "allocator"), 1):
                sid = f"ses-private-standing-{number}"
                with private.write(start_write_modules()) as tx:
                    state_sessions.start(tx, core_row={
                        "id": sid, "engine": "opencode", "program": None, "program_kind": "freestanding",
                        "seat": f"role:{name}", "role": "standing", "close_on_done": 0,
                        "excluded_families": [], "label": f"Unrelated label {number}",
                    }, attested_peer="job:oc-standing-recover", now=START + 5)
                born = room.session(sid, live=False)
                assert born["ok"] is True
                assert born["data"]["program"] is None
                assert born["data"]["seat"] == f"role:{name}"
                db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES (?,?,?)",
                           (sid, "opencode", START))
                _add_call(db, sid, number)
            result = classify_sessions(db, room)
            assert result["errors"] == []
            db.commit()
            rows = {r["id"]: dict(r) for r in db.execute("SELECT * FROM sessions")}
            for number, name in enumerate(("desk", "inbox", "allocator"), 1):
                row = rows[f"ses-private-standing-{number}"]
                assert (row["program_root"], row["attribution_kind"], row["attribution_source"],
                        row["attribution"], row["seat_role"]) == (
                            f"lane:{name}", "lane", "room", "Room session.seat", "standing")
                program = dict(db.execute("SELECT * FROM programs WHERE id=?", (f"lane:{name}",)).fetchone())
                assert program["unit_kind"] == "lane"
                assert program["name"] == f"{name.capitalize()} agent"

            cli = oc_view_usage.build_usage(db, START, END, room=room)
            lanes = {r["lane"]: r for r in cli["rows"]}
            assert set(lanes) == {"desk", "inbox", "allocator"}
            assert lanes["desk"]["title"] == "Desk agent"
            assert all(r["total"]["api_proxy_usd"] == 1.0 for r in lanes.values())

            pane = pane_tokens.compute(db, pane_tokens.plan({
                "schemaVersion": 1, "from": START, "to": END, "bucket": 300,
            }), clock=lambda: END)
            pane_rows = {r["key"]: r for r in pane["rows"]}
            assert set(pane_rows) == {"lane:desk", "lane:inbox", "lane:allocator"}
            assert pane_rows["lane:desk"]["label"] == "Desk agent"
            assert all(r["tokens"] == 1050 and r["trips"] == 1 for r in pane_rows.values())
        finally:
            db.close()


def test_standing_lane_never_comes_from_a_title_role_or_id_prefix(tmp_path):
    """Only an exact recoverable seat counts; a recorded program always keeps ownership."""
    sessions = {
        "desk-looking-id": record("desk-looking-id", role="desk", label="Desk agent"),
        "ses-primary": record("ses-primary", role="standing", seat="role:primary", label="Desk-001"),
        "ses-unknown": record("ses-unknown", role="standing", seat="role:desk-old", label="Desk-002"),
        "ses-case": record("ses-case", role="standing", seat="role:Desk", label="Desk-003"),
        "ses-program": record("ses-program", program=PROG, seat="role:desk"),
    }
    db = connect(tmp_path / "usage.sqlite")
    try:
        for sid in sessions:
            db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES (?,?,?)",
                       (sid, "opencode", START))
        assert classify_sessions(db, Room(sessions))["errors"] == []
        rows = {r["id"]: dict(r) for r in db.execute("SELECT * FROM sessions")}
        for sid in set(sessions) - {"ses-program"}:
            assert rows[sid]["program_root"] is None
            assert rows[sid]["attribution_kind"] == rows[sid]["attribution_source"] == "unattributed"
        assert rows["ses-program"]["program_root"] == PROG
        assert rows["ses-program"]["attribution"] == "Room session record"
    finally:
        db.close()


class ClaudeTranscripts(unittest.TestCase):
    """usage_db_claude reads a transcript only at the path Room records, and ingests its subagent files once."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = connect(self.root / "usage.sqlite")
        self.sid = "11111111-2222-3333-4444-555555555555"
        self.projects = self.root / "projects" / "-tmp-test"
        self.projects.mkdir(parents=True)
        self.transcript = self.projects / f"{self.sid}.jsonl"
        ts = datetime.fromtimestamp(START + 20, timezone.utc).isoformat().replace("+00:00", "Z")
        self.transcript.write_text(json.dumps({
            "type": "assistant", "uuid": "u1", "timestamp": ts, "sessionId": self.sid,
            "message": {"id": "msg_01", "role": "assistant", "model": "claude-haiku-5-5",
                        "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0,
                                  "cache_creation_input_tokens": 0},
                        "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/r/a"}}],
                        "stop_reason": "tool_use"},
        }) + "\n", encoding="utf-8")
        sub_dir = self.projects / self.sid / "subagents"
        sub_dir.mkdir(parents=True)
        (sub_dir / "agent-sub1.jsonl").write_text(json.dumps({
            "type": "assistant", "uuid": "u2", "timestamp": ts, "sessionId": self.sid, "agentId": "sub1",
            "message": {"id": "msg_02", "role": "assistant", "model": "claude-haiku-5-5",
                        "usage": {"input_tokens": 8, "output_tokens": 4, "cache_read_input_tokens": 0,
                                  "cache_creation_input_tokens": 0},
                        "content": [], "stop_reason": "end_turn"},
        }) + "\n", encoding="utf-8")
        self.db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at, transcript_path) "
                        "VALUES (?,?,?,?)", (self.sid, "claude", START, str(self.transcript)))
        self.db.commit()
        self.room = Room({self.sid: record(self.sid, role="implementer", program=PROG, engine="claude",
                                          login=None, transcript_path=str(self.transcript))})

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_the_rooms_transcript_and_its_subagent_file_ingest_once(self):
        receipt = ingest_claude(self.db, self.room)
        self.assertEqual((receipt["sessions"], receipt["files"], receipt["calls"]), (1, 2, 2))
        self.assertEqual(receipt["errors"], [])
        calls = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM calls ORDER BY timestamp")}
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM tool_calls WHERE tool='Read'").fetchone()[0], 1)
        files = {r["path"]: dict(r) for r in self.db.execute("SELECT * FROM ingest_files")}
        self.assertEqual(files[str(self.transcript)]["is_subagent"], 0)
        sub = next(v for k, v in files.items() if k.endswith("agent-sub1.jsonl"))
        self.assertEqual((sub["is_subagent"], sub["agent_id"]), (1, "sub1"))

        # A second pass re-reads from the byte cursor and writes nothing new.
        again = ingest_claude(self.db, self.room)
        self.assertEqual((again["calls"], again["calls_changed"]), (0, 0))


class Witness4(unittest.TestCase):
    """Pre-cutover rows keep their values through a classify and a labelling pass, and so does a daily fold."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "usage.sqlite")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_a_pre_cutover_row_and_a_daily_fold_are_not_rewritten(self):
        for sid, program, role in (("cc-old-mgr", "manager:cc-old-mgr", "Manager"),
                                   ("cc-old-job", "job:manager-label:310:[ap:OLDJOB]", "quick worker"),
                                   ("ses_old_bare", "session:ses_old_bare", "unknown")):
            upsert_session(self.db, {"id": sid, "backend": "claude" if sid.startswith("cc-") else "opencode",
                                     "program_root": program, "seat_role": role})
            self.db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES (?,?,?)",
                            (sid, "claude" if sid.startswith("cc-") else "opencode", START))
        self.db.execute(
            "INSERT INTO daily(day, provider, model, program_root, seat_role, billing_account, calls, api_proxy_usd) "
            "VALUES (?, 'anthropic', 'claude-opus-5-5', 'job:manager-label:300:[ap:FOLDED]', 'quick worker', "
            "'personal', 5, 12.5)", (START - 86400,))
        for n, sid in enumerate(("cc-old-mgr", "cc-old-job", "ses_old_bare"), 1):
            _add_call(self.db, sid, n)
        self.db.commit()
        before = {r["id"]: dict(r) for r in self.db.execute(
            "SELECT id, program_root, seat_role FROM sessions")}
        before_daily = [dict(r) for r in self.db.execute("SELECT * FROM daily")]

        # A brand-new post-cutover session is classified; nothing pre-cutover moves.
        new = record("ses-new", role="desk", program="lane:desk")
        self.db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES (?,?,?)",
                        ("ses-new", "opencode", START))
        self.db.commit()
        classify_sessions(self.db, Room({"ses-new": new}))
        after = {r["id"]: dict(r) for r in self.db.execute(
            "SELECT id, program_root, seat_role FROM sessions WHERE id!='ses-new'")}
        self.assertEqual(after, before)
        self.assertEqual([dict(r) for r in self.db.execute("SELECT * FROM daily")], before_daily)
        self.assertEqual(self.db.execute("SELECT program_root FROM sessions WHERE id='ses-new'").fetchone()[0],
                         "lane:desk")

        db_lines.label_lines(self.db)
        lines = {r["session_id"]: dict(r) for r in self.db.execute("SELECT * FROM session_lines")}
        self.assertEqual((lines["cc-old-mgr"]["line"], lines["cc-old-mgr"]["line_basis"]),
                         ("manager:cc-old-mgr", "room:program_kind=manager"))
        self.assertEqual(lines["cc-old-job"]["line"], "job:manager-label:310:[ap:OLDJOB]")
        self.assertEqual(lines["ses_old_bare"]["line"], "session:ses_old_bare")
        self.assertEqual(lines["ses-new"]["line"], "lane:desk")


def test_the_deleted_role_ladder_and_meta_vocabulary_are_unreachable():
    """Attribution has one source in v7: there is no role ladder left to consult and no meta vocabulary to read."""
    import usage_db_report
    import usage_db_sources

    assert not hasattr(usage_db_sources, "role")
    assert not hasattr(usage_db_report, "role")
    assert importlib.util.find_spec("engine.meta") is None, "engine.meta must not exist in the v7 tree"


if __name__ == "__main__":
    unittest.main()
