"""Ledger role labels and phase stamps strictly from Room (schema v7).

A session's role is what Room's session record says: `usage_db_sources.classify_sessions(db, room)` copies
`sessions.role`, the program, the requested model and effort and the session's structural fields, and writes
'not recorded' where Room says nothing. A session's phase family is `usage_db_phases.family_of` over that role (a
launch row's `IMPL.` prefix decides first), and `usage_db_phases.stamp_phases(db, room=..., request=...)` stamps
phases and activity strictly from Room plus the rebuilt `oc_telemetry` over the engine decoders: zero `opencode.db`,
zero `host.sqlite3`, zero scalar cache, zero title heuristics.

The deleted role ladder (`usage_db_sources.role()`), the `oc_stamp` readers and the title/launch-row heuristics are
gone: a title never supplies a role, and a session Room does not know is left alone rather than guessed."""
from __future__ import annotations

import inspect
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import opencode_records  # noqa: E402
import usage_db_phases  # noqa: E402
from usage_db_phases import family_of, stamp_phases  # noqa: E402
from usage_db_sources import classify_sessions  # noqa: E402
from usage_db_store import connect  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
PROG = "[ap:PROG01]"
SID = "ses_5f0e1c2a9b3d4e6f8a0b1c2d3e4f5061"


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

    def __init__(self, sessions=None, *, kinds=None, error=None):
        self._sessions = sessions or {}
        self._kinds = kinds or {}
        self._error = error or {}

    def session(self, sid, *, live=False):
        del live
        if sid in self._error:
            return _answer(**self._error[sid])
        found = self._sessions.get(sid)
        return _answer(data=found) if found is not None else _answer(code="not_found",
                                                                    message=f"session not found: {sid}")

    def program_kind(self, handle):
        kind = self._kinds.get(handle)
        if kind:
            return _answer(data={"id": handle, "kind": kind})
        return _answer(code="not_recorded", message=f"no program kind for {handle}")


def record(**fields):
    """One Room session record's declared fields (the non-secret columns Room.session returns)."""
    base = {"id": SID, "engine": "opencode", "role": None, "program": None, "agent": "quick-ds41ollama-flash",
            "model": {"providerID": "ollama-cloud", "id": "deepseek-v4.1-flash", "variant": "max"},
             "requested_model": "ollama-cloud/deepseek-v4.1-flash", "effort": "high",
             "socket": "[ap:SOCK01]", "parent": None,
            "engine_session_id": "ses_engine_01", "login": None, "started_at": 1_796_000_000.0,
            "label": "▸ ⚡ quick worker · Leg 1", "row": None, "transcript_path": None}
    base.update(fields)
    return base


class Classification(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "ledger.sqlite")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def seed(self, *sids):
        for sid in sids:
            self.db.execute("INSERT OR IGNORE INTO ingest_sessions(session_id, engine, discovered_at) VALUES (?,?,?)",
                            (sid, "opencode", 1_796_000_000.0))
        self.db.commit()

    def row(self, sid):
        found = self.db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return dict(found) if found is not None else None

    def test_a_session_reads_its_role_program_and_model_from_room(self):
        self.seed(SID)
        receipt = classify_sessions(self.db, Room({SID: record(role="implementer", program=PROG)}))
        self.assertEqual(receipt["errors"], [])
        self.assertEqual((receipt["sessions"], receipt["updated"], receipt["programs"]), (1, 1, 1))
        row = self.row(SID)
        self.assertEqual((row["backend"], row["program_root"], row["seat_role"]), ("opencode", PROG, "implementer"))
        self.assertEqual((row["seat_role_id"], row["seat_role_source"], row["role_evidence"]),
                         ("implementer", "room", "Room session.role"))
        self.assertEqual((row["provider"], row["model"], row["thinking_level"]),
                         ("ollama-cloud", "deepseek-v4.1-flash", "high"))
        self.assertEqual((row["native_id"], row["socket"], row["agent"]),
                         ("ses_engine_01", "[ap:SOCK01]", "quick-ds41ollama-flash"))
        self.assertEqual((row["attribution_kind"], row["attribution_source"], row["attribution"]),
                         ("program", "room", "Room session record"))
        self.assertEqual(row["title"], "▸ ⚡ quick worker · Leg 1")
        program = dict(self.db.execute("SELECT * FROM programs WHERE id=?", (PROG,)).fetchone())
        self.assertEqual((program["unit_kind"], program["owner_ref"]), ("program", PROG))

    def test_a_role_room_does_not_record_is_not_recorded_and_never_read_from_a_title(self):
        self.seed(SID)
        classify_sessions(self.db, Room({SID: record(
            role=None, program=None, label="[ap:PROG01]-072 ▸ seat · IMPLEMENTER · WORKER · recon")}))
        row = self.row(SID)
        self.assertEqual(row["seat_role"], "not recorded")
        self.assertIsNone(row["seat_role_id"])
        self.assertIsNone(row["seat_role_source"])
        self.assertEqual(row["role_evidence"], "not recorded")
        self.assertEqual((row["attribution_kind"], row["attribution_source"]), ("unattributed", "unattributed"))
        self.assertIsNone(family_of(row["seat_role"]))

    def test_a_lane_program_names_its_kind_and_owner_from_room(self):
        self.seed("ses_lane", "ses_mgr")
        sessions = {
            "ses_lane": record(id="ses_lane", role="helper", program="lane:allocator"),
            "ses_mgr": record(id="ses_mgr", role="Manager", program="manager:mgr1", engine="claude",
                              model={"providerID": "anthropic", "id": "claude-opus-5-5", "variant": "high"}),
        }
        classify_sessions(self.db, Room(sessions))
        kinds = {r["id"]: r["attribution_kind"] for r in self.db.execute("SELECT id, attribution_kind FROM sessions")}
        self.assertEqual(kinds["ses_lane"], "lane")
        self.assertEqual(kinds["ses_mgr"], "manager")
        progs = {r["id"]: (r["unit_kind"], r["owner_ref"]) for r in self.db.execute("SELECT * FROM programs")}
        self.assertEqual(progs["lane:allocator"], ("lane", "allocator"))
        self.assertEqual(progs["manager:mgr1"], ("manager", "mgr1"))

    def test_requested_model_and_effort_ignore_readback_and_never_infer_a_level(self):
        self.seed("ses_claude", "ses_agy")
        sessions = {
            "ses_claude": record(id="ses_claude", engine="claude", model="anthropic/readback",
                                 requested_model="openai/gpt-6.2-sol#xhigh", effort=None),
            "ses_agy": record(id="ses_agy", engine="antigravity", model=None, requested_model=None, effort=None),
        }
        classify_sessions(self.db, Room(sessions))
        rows = {r["id"]: dict(r) for r in self.db.execute("SELECT id, provider, model, thinking_level FROM sessions")}
        self.assertEqual((rows["ses_claude"]["provider"], rows["ses_claude"]["model"]), ("openai", "gpt-6.2-sol"))
        self.assertIsNone(rows["ses_claude"]["thinking_level"])
        self.assertIsNone(rows["ses_agy"]["provider"])
        self.assertIsNone(rows["ses_agy"]["model"])
        self.assertIsNone(rows["ses_agy"]["thinking_level"])

    def test_a_session_room_does_not_know_is_skipped_and_a_bad_reply_is_named(self):
        self.seed("ses_gone", "ses_broken")
        receipt = classify_sessions(
            self.db,
            Room({}, error={"ses_broken": {"code": "internal", "message": "store unavailable"}}),
        )
        self.assertIsNone(self.row("ses_gone"))
        self.assertEqual([e["session_id"] for e in receipt["errors"]], ["ses_broken"])
        self.assertIn("internal", receipt["errors"][0]["error"])


@pytest.mark.parametrize("role,stamp_row,expected", [
    ("implementer", None, "implementer"),
    ("Conductor", None, "conductor"),
    ("findings auditor", None, "auditor"),
    ("adjudicator", None, "auditor"),
    ("adjudicator / verdict", None, "auditor"),
    ("recon", None, "recon"),
    ("pre-pass / base", None, "recon"),
    ("prompt author", None, "author"),
    ("spec author", None, "author"),
    ("pre-pass fork", None, "author"),
    ("helper", None, None),
    ("quick worker", None, None),
    ("not recorded", None, None),
    (None, None, None),
    ("unknown", None, None),
    ("quick worker", "IMPL.primary", "implementer"),
    ("quick worker", "IMPL.repair", "implementer"),
    ("quick worker", "HELPER.quick", None),
])
def test_the_room_role_decides_the_family_and_an_impl_launch_row_decides_first(role, stamp_row, expected):
    assert family_of(role, stamp_row) == expected


class Transport:
    """An OpenCode message API serving one fixed conversation (the transport the steps are read through)."""

    def __init__(self, messages):
        self.messages = messages
        self.paths: list[str] = []
        self.status = None

    def __call__(self, path):
        self.paths.append(path)
        if self.status is not None:
            return self.status, {"error": {"message": f"HTTP {self.status}"}}
        parsed = urlparse(path)
        parts = parsed.path.strip("/").split("/")
        if parts == ["api", "session", unquote(SID)]:
            return 200, {"data": {"id": SID, "fork": None, "time": {"created": self.messages[0]["time"]["created"]}}}
        if parts[:4] != ["api", "session", unquote(SID), "message"]:
            raise AssertionError(f"unexpected transport path {path}")
        query = parse_qs(parsed.query)
        limit = int(query.get("limit", [str(opencode_records.DEFAULT_PAGE_LIMIT)])[0])
        start = 0
        if "cursor" in query:
            after = query["cursor"][0]
            start = next((n + 1 for n, m in enumerate(self.messages) if m["id"] == after), len(self.messages))
        page = self.messages[start:start + limit]
        return 200, {"data": page, "cursor": {"next": page[-1]["id"] if page else None}}


def _assistant(mid, created, calls):
    parts = []
    for call_id, name, value in calls:
        parts.append({"type": "tool", "id": call_id, "name": name,
                      "state": {"status": "completed", "input": value,
                                "content": [{"type": "text", "text": "ok"}]},
                      "time": {"created": created + 10, "ran": created + 20, "completed": created + 30}})
    return {"id": mid, "type": "assistant", "finish": "tool-calls",
            "time": {"created": created, "streamed": created + 5, "completed": created + 40},
            "tokens": {"input": 1_000, "output": 10, "reasoning": 0, "cache": {"read": 9_000, "write": 0}},
            "content": parts}


class Stamping(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "ledger.sqlite")
        self.t0 = t0 = 1_796_000_000_000
        self.messages = [
            {"id": "m0", "type": "user", "time": {"created": t0}, "text": "You are a QUICK WORKER (session)."},
            _assistant("m1", t0 + 1_000, [("call_doc", "read", {"filePath": str(REPO / "docs" / "REFERENCE.md")})]),
            _assistant("m2", t0 + 2_000, [("call_src", "read",
                                           {"filePath": str(REPO / "scripts" / "oc_telemetry.py")})]),
            _assistant("m3", t0 + 3_000, [("call_edit", "edit",
                                          {"filePath": str(REPO / "scripts" / "oc_telemetry.py"),
                                           "oldString": "x", "newString": "y"})]),
            _assistant("m4", t0 + 4_000, [("call_src2", "read",
                                          {"filePath": str(REPO / "scripts" / "oc_usage_db.py")})]),
        ]
        self.transport = Transport(self.messages)
        self.db.execute(
            "INSERT INTO sessions(id, backend, seat_role, first_call, program_root) VALUES (?,?,?,?,?)",
            (SID, "opencode", "implementer", t0 / 1000, PROG),
        )
        for n, mid in enumerate(("m1", "m2", "m3", "m4"), 1):
            self.db.execute(
                "INSERT INTO calls(id, session_id, timestamp, source, message_id) VALUES (?,?,?,?,?)",
                (f"opencode:{mid}", SID, (t0 + n * 1_000) / 1000, "opencode", mid),
            )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def stamp(self, **record_fields):
        return stamp_phases(self.db, room=Room({SID: record(program=PROG, **record_fields)}), request=self.transport)

    def rows(self):
        return [tuple(r) for r in self.db.execute(
            "SELECT phase, phase_n, activity FROM calls WHERE session_id=? ORDER BY timestamp", (SID,))]

    def test_stamp_phases_reads_the_room_role_and_the_rebuilt_steps(self):
        receipt = self.stamp(role="implementer")
        self.assertEqual((receipt["sessions"], receipt["stamped"], receipt["unavailable"]), (1, 1, 0))
        self.assertEqual(receipt["calls_updated"], 4)
        self.assertEqual([(r[1], r[2]) for r in self.rows()],
                         [(1, "doc read"), (2, "source read"), (3, "edit"), (3, "source read")])
        self.assertEqual([r[0] for r in self.rows()],
                         ["loading", "recon", "implementation", "implementation"])
        # A second pass finds nothing left to stamp.
        self.assertEqual(self.stamp(role="implementer")["calls_updated"], 0)

    def test_a_session_room_cannot_read_is_unavailable_rather_than_guessed(self):
        receipt = stamp_phases(self.db, room=Room({}), request=self.transport)
        self.assertEqual((receipt["sessions"], receipt["unavailable"], receipt["stamped"]), (1, 1, 0))
        self.assertEqual(receipt["reasons"], {"session not in Room": 1})
        self.assertEqual(self.rows(), [(None, None, None)] * 4)

    def test_a_transport_failure_leaves_the_calls_unstamped_and_names_the_error(self):
        self.transport.status = 503
        receipt = self.stamp(role="implementer")
        self.assertEqual((receipt["sessions"], receipt["unavailable"]), (1, 1))
        self.assertIn("opencode_read_failed", next(iter(receipt["reasons"])))
        self.assertEqual(self.rows(), [(None, None, None)] * 4)

    def test_a_role_with_no_phase_reading_records_activity_but_no_phase(self):
        receipt = self.stamp(role="helper")
        self.assertEqual(receipt["stamped"], 1)
        self.assertEqual([r[0] for r in self.rows()], [None, None, None, None])
        self.assertEqual([r[2] for r in self.rows()], ["doc read", "source read", "edit", "source read"])

    def test_the_phase_reader_holds_no_legacy_store_doors(self):
        self.assertEqual(sorted(inspect.signature(stamp_phases).parameters),
                         ["db", "progress", "request", "room", "since", "until"])
        source = inspect.getsource(usage_db_phases)
        for gone in ("opencode_db", "host_db", "CACHE_DIR", "oc_stamp"):
            self.assertNotIn(gone, source, gone)


if __name__ == "__main__":
    unittest.main()
