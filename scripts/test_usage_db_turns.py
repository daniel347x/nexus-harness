"""The ledger's turns and tool_calls (usage_db_turns): kinds from stamps, receipts, the runtime and wording; the leg
agreement rule; tool-call intervals, background runs and their notices; tt0.4 classes; unknown values stored and
counted; incremental ingest; sessions.stamp_* and calls.model_start / model_end."""
from datetime import datetime, timezone
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_turns as T  # noqa: E402
from usage_db_store import connect  # noqa: E402

S0 = 1_794_000_000.0
NATIVE = "33333333-3333-4333-8333-333333333333"
SID = "cc-" + NATIVE


def iso(at):
    return datetime.fromtimestamp(S0 + at, timezone.utc).isoformat().replace("+00:00", "Z")


def user(at, text, uuid, **extra):
    return {"type": "user", "timestamp": iso(at), "uuid": uuid, "message": {"role": "user", "content": text}, **extra}


def assistant(at, mid, tools=(), stop="tool_use"):
    content = [{"type": "tool_use", "id": tid, "name": name, "input": inp} for tid, name, inp in tools]
    return {"type": "assistant", "timestamp": iso(at), "uuid": mid + "-u",
            "message": {"id": mid, "model": "claude-opus-5-5", "stop_reason": stop, "content": content}}


def result(at, tid, text="ok", error=False, **extra):
    return {"type": "user", "timestamp": iso(at), "uuid": f"r-{tid}-{at}",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text,
                                                     "is_error": error}]}, **extra}


def queued(at, text, uuid, source, mode=None):
    attachment = {"type": "queued_command", "prompt": text, "source_uuid": source}
    if mode:
        attachment.update(commandMode=mode, origin={"kind": mode})
    return {"type": "attachment", "timestamp": iso(at), "uuid": uuid, "attachment": attachment}


def lines(*records):
    return [json.dumps(r).encode() + b"\n" for r in records]


class FakeStamp:
    """oc_stamp's reader contract (§3): flat stamp dicts, warnings for unknown values, never raising."""
    KINDS = ("launch", "follow-up", "steer", "relay", "question", "recovery", "restart", "quota", "human", "notice")

    @staticmethod
    def read_send_stamp(source):
        stamp = source.get("stamp") if "stamp" in source else (source.get("metadata") or {}).get("stamp")
        if not isinstance(stamp, dict) or "kind" not in stamp:
            return None
        return {"v": stamp.get("v"), "kind": stamp["kind"], "sender": stamp.get("sender"),
                "sender_kind": stamp.get("sender_kind"), "leg": stamp.get("leg"), "socket": stamp.get("socket"),
                "row": stamp.get("row"), "warnings": [] if stamp["kind"] in FakeStamp.KINDS else ["unknown kind"]}

    @staticmethod
    def read_launch_stamp(source):
        labels = source.get("labels") if isinstance(source.get("labels"), dict) else source.get("metadata", source)
        if not isinstance(labels, dict) or "stamp_v" not in labels:
            return None
        return {"v": labels["stamp_v"], **{k: labels.get(k) for k in ("row", "row_by", "leg", "socket", "launcher",
                                                                      "program")}, "warnings": []}

    @staticmethod
    def check_kind(kind):
        return (kind, None) if kind in FakeStamp.KINDS else (kind, f"unknown kind {kind!r}")


def stamped(kind, **extra):
    return {"stamp": {"v": 1, "kind": kind, "sender": "cc-sender", "sender_kind": "conductor", **extra}}


class Kinds(unittest.TestCase):
    def facts(self, records, receipts=None, record=None):
        with mock.patch.object(T, "oc_stamp", FakeStamp):
            return T.claude_facts(lines(*records), SID, record or {}, receipts)

    def test_wording_draws_every_kind_for_an_unstamped_session(self):
        texts = ["You are a QUICK WORKER (session x). Read it.", "Conductor -003 of [ap:ABCDEF] writes: carry on",
                 "Manager-Session-285 rules: stop here", "Question from worker on [ap:ABCDEF] (not Dan). Which?",
                 "Dan's question (relayed by Manager-Session-285). Why?",
                 "continue\nThe previous native turn ended or its process exited.", "something else"]
        recs = []
        for n, text in enumerate(texts):
            recs += [user(n * 10, text, f"u{n}"), assistant(n * 10 + 1, f"m{n}", stop="end_turn")]
        rows = self.facts(recs)["turns"]
        self.assertEqual([(r["kind"], r["kind_source"]) for r in rows],
                         [("launch", "wording"), ("steer", "wording"), ("relay", "wording"), ("question", "wording"),
                          ("relay", "wording"), ("recovery", "wording"), ("unknown", "wording")])
        self.assertEqual((rows[1]["sender"], rows[1]["sender_kind"]), ("Conductor -003 of [ap:ABCDEF]", "unknown"))
        self.assertEqual(self.facts(recs)["warnings"]["unknown_sender_kind"], 3)
        self.assertEqual([r["absorbed"] for r in rows[:2]], ["first", "after-turn"])

    def test_a_manager_conversation_s_plain_input_is_human_and_unknowns_are_counted(self):
        recs = [user(0, "hello", "a"), assistant(1, "m1", stop="end_turn"), user(5, "next thing", "b")]
        manager = self.facts(recs, record={"role": "Manager"})
        self.assertEqual(manager["turns"][1]["kind"], "human")
        worker = self.facts(recs)
        self.assertEqual(worker["turns"][1]["kind"], "unknown")
        self.assertEqual(worker["warnings"]["unknown_kind"], 1)

    def test_allocator_wording_is_never_human_in_a_manager_conversation(self):
        message = "Seat allocator writes: carry on (from Seat allocator, not Dan)"
        recs = [user(0, "hello", "a"), assistant(1, "m1", stop="end_turn"),
                user(5, message, "b"), queued(6, message, "q", "c")]
        facts = self.facts(recs, record={"role": "Manager"})
        # Unstamped wording leaves sender_kind unknown (and logged), never guessed from sender words.
        self.assertEqual([(r["kind"], r["sender"], r["sender_kind"]) for r in facts["turns"][1:]],
                         [("steer", "Seat allocator", "unknown")] * 2)
        self.assertEqual(facts["warnings"], {"unknown_sender_kind": 2})
        # Stamped allocator steer carries typed sender_kind directly even when reworded.
        stamped_facts = self.facts(recs, receipts={"b": stamped("steer", sender="Seat allocator", sender_kind="allocator"),
                                                   "c": stamped("steer", sender="Seat allocator", sender_kind="allocator")},
                                   record={"role": "Manager"})
        self.assertEqual([(r["kind"], r["sender"], r["sender_kind"]) for r in stamped_facts["turns"][1:]],
                         [("steer", "Seat allocator", "allocator")] * 2)
        self.assertEqual(stamped_facts["warnings"], {})

    def test_stamps_win_over_wording_and_receipt_facts_over_wording(self):
        recs = [user(0, "Conductor -003 of [ap:ABCDEF] writes: go", "a"), assistant(1, "m1", stop="end_turn"),
                user(5, "Dan rules: no", "b"), assistant(6, "m2", stop="end_turn"),
                user(9, "continue", "c")]
        receipts = {"a": stamped("launch", leg=1, row="IMPL.primary"), "b": stamped("steer"),
                    "c": {"recovery_id": "r1"}}
        rows = self.facts(recs, receipts)["turns"]
        self.assertEqual([(r["kind"], r["kind_source"]) for r in rows],
                         [("launch", "stamp"), ("steer", "stamp"), ("recovery", "receipt")])
        self.assertEqual(rows[0]["stamp_row"], "IMPL.primary")
        self.assertEqual((rows[1]["sender"], rows[1]["sender_kind"]), ("cc-sender", "conductor"))

    def test_an_unknown_stamped_kind_is_stored_as_given_and_counted(self):
        facts = self.facts([user(0, "x", "a")], {"a": stamped("wave")})
        self.assertEqual(facts["turns"][0]["kind"], "wave")
        self.assertEqual(facts["warnings"]["unknown_kind"], 1)

    def test_task_notifications_are_runtime_notices_mid_turn_and_after_turn(self):
        note = "<task-notification>\n<task-id>bx</task-id>\n<tool-use-id>t1</tool-use-id>\n<status>completed</status>"
        recs = [user(0, "go", "a"), assistant(1, "m1", [("t1", "Bash", {"command": "pytest -q", "run_in_background": True})]),
                result(2, "t1", "Command running in background with ID: bx.", toolUseResult={"backgroundTaskId": "bx"}),
                queued(3, note, "q1", "src1", mode="task-notification"),
                user(9, note, "n2", origin={"kind": "task-notification"})]
        rows = self.facts(recs)["turns"]
        self.assertEqual([(r["kind"], r["kind_source"], r["absorbed"]) for r in rows[1:]],
                         [("notice", "runtime", "mid-turn"), ("notice", "runtime", "after-turn")])
        self.assertEqual(rows[1]["input_id"], "src1")


class RealStampModule(unittest.TestCase):
    """The same rows through Piece A's own writer and reader (oc_stamp), not the fake."""

    def test_a_stamped_follow_up_and_launch_read_back_through_oc_stamp(self):
        import oc_stamp
        follow, _ = oc_stamp.send_stamp(kind="follow-up", sender="cc-c", sender_kind="conductor", leg=2,
                                        socket="[ap:ABCDEF]", row="IMPL.repair")
        launch, _ = oc_stamp.launch_stamp(launcher="oc_seat.quick", row="ANALYST.test_runner", row_by="override",
                                          program="[ap:PROG01]", socket="[ap:SOCK01]")
        recs = [user(0, "You are a QUICK WORKER", "a"), assistant(1, "m1", stop="end_turn"),
                user(5, "FOLLOW-UP from your conductor", "b")]
        facts = T.claude_facts(lines(*recs), SID, {"labels": oc_stamp.claude_labels(launch)}, {"b": {"stamp": follow}})
        row = facts["turns"][1]
        self.assertEqual((row["kind"], row["kind_source"], row["sender_kind"], row["leg"], row["leg_source"],
                          row["leg_check"], row["stamp_row"]),
                         ("follow-up", "stamp", "conductor", 2, "both", "agree", "IMPL.repair"))
        self.assertEqual((facts["stamp"]["row"], facts["stamp"]["launcher"], facts["stamp"]["program"]),
                         ("ANALYST.test_runner", "oc_seat.quick", "[ap:PROG01]"))
        self.assertEqual(facts["warnings"], {})

    def test_a_follow_up_keeps_the_socket_and_line_its_stamp_names(self):
        """M2 (spec [ap:VXED27] §25): a session resumed onto another socket keeps that socket and its line on the
        follow-up's turn row, in the facts and the ledger, a ledger built before the columns included."""
        import oc_stamp
        launch, _ = oc_stamp.send_stamp(kind="launch", sender="cc-c", sender_kind="conductor", leg=1,
                                        socket="[ap:LEG001]", line="M2 the write side")
        follow, _ = oc_stamp.send_stamp(kind="follow-up", sender="cc-c", sender_kind="conductor", leg=2,
                                        socket="[ap:LEG002]", line="M3 the shape")
        recs = [user(0, "You are a QUICK WORKER", "a"), assistant(1, "m1", stop="end_turn"),
                user(5, "FOLLOW-UP from your conductor", "b")]
        facts = T.claude_facts(lines(*recs), SID, {}, {"a": {"stamp": launch}, "b": {"stamp": follow}})
        self.assertEqual([(t.get("socket"), t.get("line")) for t in facts["turns"]],
                         [("[ap:LEG001]", "M2 the write side"), ("[ap:LEG002]", "M3 the shape")])
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE turns (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, at REAL NOT NULL, input_id TEXT, "
                   "kind TEXT NOT NULL, kind_source TEXT NOT NULL, sender TEXT, sender_kind TEXT, absorbed TEXT NOT NULL, "
                   "leg INTEGER, leg_source TEXT, leg_check TEXT, stamp_row TEXT, source TEXT)")   # before M2
        T.ensure_tables(db)
        T.write_rows(db, SID, facts, "live")
        self.assertEqual(db.execute("SELECT kind, leg, socket, line FROM turns ORDER BY at").fetchall(),
                         [("launch", 1, "[ap:LEG001]", "M2 the write side"),
                          ("follow-up", 2, "[ap:LEG002]", "M3 the shape")])


class Legs(unittest.TestCase):
    def facts(self, records, receipts=None, record=None):
        with mock.patch.object(T, "oc_stamp", FakeStamp):
            return T.claude_facts(lines(*records), SID, record or {}, receipts)

    def test_unstamped_legs_are_segment_bounds_exactly(self):
        recs = [user(0, "You are a QUICK WORKER (session x)", "a"), assistant(1, "m1", stop="end_turn"),
                user(5, "Conductor -003 of [ap:ABCDEF] writes: hi", "b"), assistant(6, "m2", stop="end_turn"),
                user(9, "FOLLOW-UP from your conductor (session x): leg two", "c"), assistant(10, "m3", stop="end_turn")]
        rows = self.facts(recs)["turns"]
        self.assertEqual([r["leg"] for r in rows], [1, 1, 2])
        self.assertEqual([r["leg_source"] for r in rows], ["wording"] * 3)
        self.assertEqual([r["leg_check"] for r in rows], [None, None, None])
        self.assertEqual(rows[2]["kind"], "follow-up")

    def test_the_agreement_rule_flags_each_side_and_keeps_both_starts(self):
        recs = [user(0, "You are a QUICK WORKER", "a"), assistant(1, "m1", stop="end_turn"),
                user(5, "FOLLOW-UP from your conductor: leg two", "b"), assistant(6, "m2", stop="end_turn"),
                user(9, "the next job, read your socket", "c"), assistant(10, "m3", stop="end_turn"),
                user(14, "Conductor -003 of [ap:ABCDEF] writes: this is a new job", "d"), assistant(15, "m4", stop="end_turn")]
        receipts = {"a": stamped("launch", leg=1), "b": stamped("follow-up", leg=2), "c": stamped("follow-up", leg=3),
                    "d": stamped("steer")}
        facts = self.facts(recs, receipts)
        rows = facts["turns"]
        self.assertEqual([r["leg"] for r in rows], [1, 2, 3, 4])
        self.assertEqual([r["leg_check"] for r in rows], ["agree", "agree", "stamp-only", "wording-only"])
        self.assertEqual([r["leg_source"] for r in rows], ["both", "both", "stamp", "wording"])
        self.assertEqual(rows[3]["kind"], "steer")   # a steer is never relabelled a follow-up
        self.assertEqual((facts["warnings"]["leg_stamp_only"], facts["warnings"]["leg_wording_only"]), (1, 1))

    def test_a_fork_drops_its_copied_base_history(self):
        recs = [user(0, "base prompt", "a"), assistant(1, "m0", [("t0", "Read", {"file_path": "/x"})]),
                result(2, "t0"), user(5, "Reworded fork prompt.", "b"),
                assistant(6, "m1", [("t1", "Read", {"file_path": "/y"})]), result(7, "t1")]
        facts = self.facts(recs, record={"forked_from": f"cc-{NATIVE[:-1]}4", "first_launched_at": S0 + 5})
        self.assertEqual([r["input_id"] for r in facts["turns"]], ["b"])
        self.assertEqual([c["call_id"] for c in facts["tool_calls"]], ["t1"])
        self.assertEqual(facts["turns"][0]["kind"], "launch")


class ToolCalls(unittest.TestCase):
    def test_claude_intervals_background_runs_notices_and_exits(self):
        note = ("<task-notification>\n<task-id>bx</task-id>\n<tool-use-id>t2</tool-use-id>\n<status>completed</status>\n"
                "<summary>Background command \"tests\" completed (exit code 3)</summary>\n</task-notification>")
        recs = [user(0, "go", "a"),
                assistant(1, "m1", [("t1", "Edit", {"file_path": "/r/a.py", "old_string": "x", "new_string": "y"}),
                                    ("t2", "Bash", {"command": "cd /r && pytest -q", "run_in_background": True})]),
                result(2, "t1"), result(3, "t2", "Command running in background with ID: bx.",
                                        toolUseResult={"backgroundTaskId": "bx"}),
                assistant(4, "m2", [("t3", "Bash", {"command": "false"})]), result(6, "t3", "Exit code 1\n", error=True),
                queued(30, note, "q", "s", mode="task-notification")]
        calls = {c["call_id"]: c for c in T.claude_facts(lines(*recs), SID)["tool_calls"]}
        edit, bg, failed = calls["t1"], calls["t2"], calls["t3"]
        self.assertEqual((edit["started_at"], edit["ended_at"]), (int((S0 + 1) * 1000), int((S0 + 2) * 1000)))
        self.assertEqual(json.loads(edit["edited_paths"]), ["/r/a.py"])
        self.assertEqual((edit["call_row"], edit["exit_status"], edit["background"]), ("claude:m1", "ok", 0))
        self.assertEqual((bg["background"], bg["run_id"], bg["notice_at"]), (1, "bx", int((S0 + 30) * 1000)))
        self.assertEqual((bg["exit_status"], bg["exit_code"], bg["class"], bg["class_rules"]), ("error", 3, "tests", T.TT_VERSION))
        self.assertEqual(json.loads(bg["input"])["command"], "cd /r && pytest -q")
        self.assertEqual((failed["exit_status"], failed["exit_code"]), ("error", 1))

    def test_opencode_tool_clocks_background_shell_and_synthetic_notice(self):
        t0 = int(S0 * 1000)
        messages = [
            {"id": "msg_1", "type": "user", "time": {"created": t0}, "text": "You are a QUICK WORKER"},
            {"id": "msg_2", "type": "assistant", "finish": "tool-calls",
             "time": {"created": t0 + 10, "streamed": t0 + 500, "completed": t0 + 900},
             "content": [{"type": "tool", "id": "call_a", "name": "edit",
                          "state": {"status": "completed", "input": {"filePath": "/r/b.py"},
                                    "time": {"created": t0 + 400, "ran": t0 + 450, "completed": t0 + 800}}},
                         {"type": "tool", "id": "call_b", "name": "shell",
                          "state": {"status": "completed", "input": {"command": "pytest -q", "background": True},
                                    "metadata": {"shellID": "sh_1"}, "time": None}}]},
            {"id": "msg_3", "type": "synthetic", "time": {"created": t0 + 60_000},
             "metadata": {"source": "shell", "shellID": "sh_1", "state": "completed", "exit": 0},
             "text": '<shell id="sh_1" state="completed" command="pytest -q">'},
            {"id": "msg_4", "type": "idle", "time": {"created": t0 + 61_000}, "outcome": "succeeded"},
            {"id": "msg_5", "type": "user", "time": {"created": t0 + 70_000}, "text": "FOLLOW-UP from your conductor"},
        ]
        facts = T.opencode_facts("ses_x", {"metadata": {}, "time": {"created": t0}}, messages)
        calls = {c["call_id"]: c for c in facts["tool_calls"]}
        self.assertEqual((calls["call_a"]["started_at"], calls["call_a"]["ended_at"]), (t0 + 450, t0 + 800))
        self.assertEqual(calls["call_a"]["edited_paths"], json.dumps(["/r/b.py"]))
        bg = calls["call_b"]
        self.assertEqual((bg["background"], bg["run_id"], bg["notice_at"], bg["exit_code"], bg["exit_status"]),
                         (1, "sh_1", t0 + 60_000, 0, "ok"))
        self.assertEqual((bg["started_at"], bg["ended_at"]), (t0 + 500, t0 + 900))
        # The notice text alone names the run, in both OpenCode shapes (2.4 wraps it as a background-result).
        for text in ('<shell id="sh_1" state="completed" command="pytest -q">',
                     '<background-result kind="shell" id="sh_1" state="completed" command="pytest -q">'):
            self.assertEqual(T.OC_NOTICE_ID.match(text).groups(), ("sh_1", "completed"))
        self.assertIsNone(T.OC_NOTICE_ID.match('<background-result kind="subagent" sessionID="ses_C" state="x">'))
        rows = facts["turns"]
        self.assertEqual([(r["kind"], r["absorbed"], r["leg"]) for r in rows],
                         [("launch", "first", 1), ("notice", "mid-turn", 1), ("follow-up", "after-turn", 2)])

    def test_tt06_classes_strip_wrappers_and_keep_work_classes_first(self):
        classify = T.tool_classes().classify   # the one taxonomy: config/tool_taxonomy.toml
        self.assertEqual(classify("Bash", "bash /x/oc_seat.sh wait cc-1 --max 540"), "waiting_agent")
        self.assertEqual(classify("Bash", "cd /r && python3 -m pytest scripts/test_x.py -q"), "tests")
        self.assertEqual(classify("Bash", "OMP_NUM_THREADS=1 taskset -c 1 python3 score_run.py"), "replays_experiments")
        self.assertEqual(classify("Bash", "cd /r && git push origin main"), "builds_deploys")
        self.assertEqual(classify("Bash", "git status"), "git")
        self.assertEqual(classify("Bash", "ls -la"), "other")
        self.assertEqual(classify("Agent", "{}"), "waiting_agent")
        self.assertEqual(classify("Read", "pytest"), "code_read")
        self.assertEqual(classify("Edit", "{}"), "code_edit")

    def test_a_long_non_command_string_is_cut_in_the_middle_and_a_command_never(self):
        command = "echo " + "x" * 20_000
        kept = json.loads(T.capped({"command": command, "content": "y" * 20_000}))
        self.assertEqual(kept["command"], command)
        self.assertLess(len(kept["content"]), 9_000)
        self.assertIn("chars cut", kept["content"])


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = connect(self.root / "ledger.sqlite")
        self.projects = self.root / "projects" / "slug"
        self.projects.mkdir(parents=True)
        self.path = self.projects / f"{NATIVE}.jsonl"

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def write(self, *records, mode="ab"):
        with self.path.open(mode) as stream:
            stream.writelines(lines(*records))

    def ingest(self, since=S0 - 60):
        return T.ingest_turns(self.db, None, {}, self.root / "projects", None, since, S0 + 3600)

    def test_rows_are_written_once_and_rebuilt_only_when_the_source_changes(self):
        self.write(user(0, "go", "a"), assistant(1, "m1", [("t1", "Bash", {"command": "ls"})]), result(2, "t1"))
        first = self.ingest()
        self.assertEqual((first["claude_sessions"], first["turns"], first["tool_calls"]), (1, 1, 1))
        self.assertEqual(self.ingest(), {})
        self.write(user(10, "FOLLOW-UP from your conductor", "b"))
        again = self.ingest()
        self.assertEqual((again["claude_sessions"], again["turns"]), (1, 2))
        rows = self.db.execute("SELECT id, kind, leg, source FROM turns ORDER BY at").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(f"{SID}:a", "launch", 1, "live"), (f"{SID}:b", "follow-up", 2, "live")])
        call = self.db.execute("SELECT id, call_row, started_at, ended_at, class FROM tool_calls").fetchone()
        self.assertEqual(tuple(call), (f"{SID}:t1", "claude:m1", S0 + 1, S0 + 2, "other"))

    def test_a_never_seen_source_older_than_the_window_waits_for_the_backfill(self):
        self.write(user(0, "go", "a"))
        # Incremental admission uses the file's mtime, not its transcript timestamps or today's clock.
        os.utime(self.path, (S0, S0))
        self.assertEqual(self.ingest(since=S0 + 10 * 86400), {})
        self.assertEqual(T.ingest_turns(self.db, None, {}, self.root / "projects", None, 0, S0 + 3600,
                                        everything=True)["turns"], 1)

    def test_a_damaged_transcript_line_is_skipped_and_the_build_continues(self):
        self.write(user(0, "go", "a"))
        with self.path.open("ab") as stream:
            stream.write(b"{not json\n")
        self.write(user(5, "FOLLOW-UP from your conductor", "b"))
        self.assertEqual(self.ingest()["turns"], 2)

    def test_an_old_ledger_gains_the_new_tables_and_columns_and_keeps_its_rows(self):
        path = self.root / "old.sqlite"
        from usage_db_store import CALL_COLUMNS, SESSION_COLUMNS
        old = sqlite3.connect(path)
        for table, columns in (("calls", CALL_COLUMNS), ("sessions", SESSION_COLUMNS)):
            kept = {k: v for k, v in columns.items() if k not in ("model_start", "model_end") and not k.startswith("stamp_")}
            old.execute(f"CREATE TABLE {table} (" + ",".join(f"{k} {v}" for k, v in kept.items()) + ")")
        old.execute("INSERT INTO calls(id, session_id, timestamp) VALUES ('claude:x', 'cc-x', 1.0)")
        old.commit()
        old.close()
        db = connect(path)
        try:
            self.assertEqual(tuple(db.execute("SELECT id, model_start, model_end FROM calls").fetchone()), ("claude:x", None, None))
            have = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
            self.assertTrue({"stamp_v", "stamp_row", "stamp_row_by", "stamp_launcher", "stamp_program", "stamp_socket"} <= have)
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM tool_calls").fetchone()[0], 0)
        finally:
            db.close()

    def test_past_model_clocks_are_filled_from_what_the_ledger_holds(self):
        self.db.execute("INSERT INTO calls(id, session_id, timestamp, source, streamed_duration_ms, duration_ms) "
                        "VALUES ('opencode:a', 'ses_a', 100.0, 'opencode', 2500, 4000)")
        self.db.execute("INSERT INTO calls(id, session_id, timestamp, source) VALUES ('claude:m', 'cc-a', 105.0, 'claude')")
        self.db.execute("CREATE TABLE IF NOT EXISTS claude_ingest_timings (mid TEXT PRIMARY KEY, sid TEXT, generation INTEGER,"
                        " requested_at REAL, started_at REAL, ttft_ms REAL, first_output_at REAL, stopped_at REAL,"
                        " applied INTEGER NOT NULL DEFAULT 0)")
        self.db.execute("INSERT INTO claude_ingest_timings VALUES ('m', 'a', 1, 100.0, 101.0, NULL, 101.5, 107.0, 1)")
        self.assertEqual(T.fill_model_clocks(self.db), 2)
        rows = dict(self.db.execute("SELECT id, model_start || '-' || model_end FROM calls").fetchall())
        self.assertEqual(rows, {"opencode:a": "100.0-102.5", "claude:m": "100.0-107.0"})


class RulesSwap(unittest.TestCase):
    """A class is a pure function of the stored row and a rules file loaded by name; a swap re-classes stored rows."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "ledger.sqlite")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_the_stored_input_alone_gives_the_class_the_build_gave(self):
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [
            ("t1", "Bash", {"command": "cd /r && pytest -q " + "x" * 9000}), ("t2", "Agent", {"prompt": "y" * 9000}),
            ("t3", "Write", {"file_path": "/r/a", "content": "pytest " * 3000})])), SID)
        for call in facts["tool_calls"]:
            self.assertEqual(T.class_of(call["tool"], call["input"]), call["class"])
        self.assertEqual([c["class"] for c in facts["tool_calls"]], ["tests", "waiting_agent", "code_edit"])

    def test_tt06_is_current_and_splits_waiting(self):
        self.assertEqual(T.TT_VERSION, "tt0.6")
        cases = {   # command → the tt0.6 class, waiting split included
            f"bash /x/oc_seat.sh wait {CC_ID} --max 540": "waiting_agent",
            "sleep 600": "waiting_agent",
            "while kill -0 $PID 2>/dev/null; do sleep 5; done": "waiting_process",
            "until [ -f /r/run.done ]; do sleep 9; done; python3 -m pytest -q": "tests",
            "bash scripts/watch_fits.sh /r/out": "waiting_process",
            f"bash scripts/watch_seat.sh {CC_ID}": "waiting_agent",
            "cd /r && python3 -m pytest scripts -q": "tests",
        }
        for command, expected in cases.items():
            self.assertEqual(T.class_of("Bash", json.dumps({"command": command})), expected, command)
        self.assertEqual(T.class_of("Agent", "{}"), "waiting_agent")

    def test_rows_stored_under_the_retired_rules_are_re_derived_to_the_current_ones(self):
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [
            ("t1", "Bash", {"command": "sleep 60"})])), SID)
        T.write_rows(self.db, SID, facts, "live")
        self.db.execute("UPDATE tool_calls SET class='waiting', class_rules='tt0.4'")
        self.assertEqual(T.reclass(self.db), 1)
        self.assertEqual(tuple(self.db.execute("SELECT class, class_rules FROM tool_calls").fetchone()),
                         ("waiting_agent", T.TT_VERSION))

    def test_a_swap_reclasses_stored_rows_in_bounded_batches_then_costs_nothing(self):
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [
            (f"t{n}", "Bash", {"command": "pytest -q"}) for n in range(5)])), SID)
        T.write_rows(self.db, SID, facts, "live")
        self.db.execute("UPDATE tool_calls SET class='old', class_rules='tt0.3'")
        self.assertEqual(T.reclass(self.db, "tt9", limit=3), 3)
        self.assertEqual(T.reclass(self.db, "tt9", limit=3), 2)
        self.assertEqual(T.reclass(self.db, "tt9", limit=3), 0)
        rows = {tuple(r) for r in self.db.execute("SELECT class, class_rules FROM tool_calls")}
        self.assertEqual(rows, {("tests", "tt9")})

    def test_a_copy_classed_under_older_rules_is_reclassed_as_it_loads(self):
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [("t1", "Bash", {"command": "pytest"})])), SID)
        facts["tool_calls"][0].update({"class": "old", "class_rules": "tt0.3"})
        _turns, calls = T.ledger_rows(SID, facts, "history")
        self.assertEqual((calls[0]["class"], calls[0]["class_rules"]), ("tests", T.TT_VERSION))

    def test_custom_toml_version_names_its_tool_classes(self):
        path = Path(self.tmp.name) / "tool_taxonomy.toml"
        path.write_text(T.TOOL_TAXONOMY_PATH.read_text().replace('rules_version = "tt0.6"',
                                                              'rules_version = "tt0.7"'), encoding="utf-8")
        self.assertEqual(T.ToolClasses(path=path).version, "tt0.7")
        self.assertEqual(T.ToolClasses("explicit", path=path).version, "explicit")

    def test_toml_version_drives_default_reclass_and_ledger_rows(self):
        from usage_db_store import state_get, state_put

        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [
            ("t1", "Bash", {"command": "pytest"})])), SID)
        T.write_rows(self.db, SID, facts, "live")
        self.db.execute("UPDATE tool_calls SET class='old', class_rules='tt0.6'")
        state_put(self.db, "tool_calls_derivation", {"rules": "tt0.6", "waits": T.WAITS_VERSION, "done": True})
        path = Path(self.tmp.name) / "tool_taxonomy.toml"
        path.write_text(T.TOOL_TAXONOMY_PATH.read_text().replace('rules_version = "tt0.6"',
                                                              'rules_version = "tt0.7"'), encoding="utf-8")
        with mock.patch.object(T, "TOOL_TAXONOMY_PATH", path), mock.patch.object(T, "_CLASSES", {}):
            self.assertEqual(T.reclass(self.db), 1)
            self.assertEqual(tuple(self.db.execute("SELECT class, class_rules FROM tool_calls").fetchone()),
                             ("tests", "tt0.7"))
            self.assertEqual(state_get(self.db, "tool_calls_derivation")["rules"], "tt0.7")
            self.assertEqual(T.reclass(self.db), 0)
            self.assertIs(T.tool_classes(), T.tool_classes("tt0.7"))
            self.assertEqual(T.class_of("Bash", '{"command":"pytest"}'), "tests")
            facts["tool_calls"][0].update({"class": "old", "class_rules": "tt0.6"})
            _turns, calls = T.ledger_rows(SID, facts, "history")
            self.assertEqual((calls[0]["class"], calls[0]["class_rules"]), ("tests", "tt0.7"))
            self.assertEqual(facts["tool_calls"][0]["class_rules"], "tt0.6")  # the source copy stays immutable

    def test_reclass_cli_reports_the_loaded_taxonomy_version(self):
        import contextlib
        import io
        import oc_usage_db

        self.db.commit()
        path = Path(self.tmp.name) / "tool_taxonomy.toml"
        path.write_text(T.TOOL_TAXONOMY_PATH.read_text().replace('rules_version = "tt0.6"',
                                                              'rules_version = "tt0.7"'), encoding="utf-8")
        output = io.StringIO()
        with mock.patch.object(T, "TOOL_TAXONOMY_PATH", path), mock.patch.object(T, "_CLASSES", {}):
            with contextlib.redirect_stdout(output):
                self.assertEqual(oc_usage_db.main(["--db", str(Path(self.tmp.name) / "ledger.sqlite"),
                                                  "reclass", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["rules"], "tt0.7")

    def test_embedded_scratch_fragments_are_neutral_but_worktree_source_is_product(self):
        import oc_telemetry as tel

        for path in ("/home/daniel347x/.local/share/opencode/tool-output/capture.json",
                     "/home/daniel347x/.cache/result.json",
                     "/mnt/e/repos/quick-worker/capture.json"):
            self.assertIsNone(tel.test_side_of([{"tool": "read", "path": path}]), path)
        worktree_source = str(Path(T.__file__).parent / "oc_seat.py")
        self.assertFalse(tel._repo_path_kinds()["is_scratch_path"](worktree_source))
        self.assertEqual(tel.test_side_of([{"tool": "edit", "path": worktree_source}]), "product")


CC_ID = "cc-0de487ed-aff1-4858-ac45-24ed5ac06140"
OC_ID = "ses_e2b25d3e6ffeuHxeDnZ6WOjcnt"


class WaitsOn(unittest.TestCase):
    """What a wait waits on, only as the command itself names it."""

    def waits(self, command, tool="Bash"):
        return T.waits_of(tool, json.dumps({"command": command}))

    def test_each_kind_from_a_real_shaped_command(self):
        cases = {
            f"bash /mnt/e/x/scripts/oc_seat.sh wait {CC_ID} --max 3000 2>&1 | tail -40": ("session", CC_ID),
            f"cd /r && bash scripts/oc.sh seat wait {OC_ID} {CC_ID} --max 540": ("session", f"{OC_ID},{CC_ID}"),
            f'bash scripts/oc.sh ask "[ap:JZL9NG]" --max 540 --wait-on {CC_ID}': ("session", CC_ID),
            'bash scripts/oc_seat.sh wait --socket "[ap:ABCDEF]" --max 540': ("session", "[ap:ABCDEF]"),
            f'bash scripts/oc_seat.sh resume {CC_ID} --socket "[ap:ABCDEF]"': ("session", CC_ID),
            "python3 run.py > log 2>&1 & pid=$!; wait $pid; echo done": ("pid", "$pid"),
            "while kill -0 12345 2>/dev/null; do sleep 30; done": ("pid", "12345"),
            "until [ -f /mnt/c/tmp/run/done.json ]; do sleep 10; done; cat /mnt/c/tmp/run/done.json":
                ("path", "/mnt/c/tmp/run/done.json"),
            "while ! ls /tmp/out/*.ok >/dev/null 2>&1; do sleep 5; done": ("path", "/tmp/out/*.ok"),
            "ssh -i ~/.ssh/k -p 22 ubuntu@gpu-host-01 'tail -5 /home/ubuntu/run.log'": ("host", "ubuntu@gpu-host-01"),
            "tmux capture-pane -p -t train:0 | tail -20": ("tmux", "train:0"),
        }
        for command, expected in cases.items():
            self.assertEqual(self.waits(command), expected, command)

    def test_wrappers_are_stripped_and_a_command_that_names_nothing_is_null(self):
        self.assertEqual(self.waits("cd /r && timeout 600 bash -c 'tmux wait-for done-chan'"), ("tmux", "done-chan"))
        self.assertEqual(self.waits(f"OMP_NUM_THREADS=1 env -u X bash oc_seat.sh wait {CC_ID}"), ("session", CC_ID))
        for nothing in ("sleep 300", f"bash oc_seat.sh resume {CC_ID} --no-wait", "pytest -q",
                        "cat <<'EOF'\nwait 5\nssh nowhere\nEOF"):
            self.assertEqual(self.waits(nothing), (None, None), nothing)
        self.assertEqual(T.waits_of("Read", json.dumps({"file_path": "/x"})), (None, None))

    def test_rows_carry_it_and_a_derivation_bump_re_derives_stored_rows(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = connect(Path(tmp.name) / "ledger.sqlite")
        self.addCleanup(db.close)
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [
            ("t1", "Bash", {"command": f"bash oc_seat.sh wait {CC_ID}"}), ("t2", "Bash", {"command": "ls"})])), SID)
        self.assertEqual((facts["waits_rules"], facts["tool_calls"][0]["waits_on_kind"]), (T.WAITS_VERSION, "session"))
        T.write_rows(db, SID, facts, "live")
        stored = lambda: {tuple(r) for r in db.execute("SELECT call_id, waits_on_kind, waits_on FROM tool_calls")}  # noqa: E731
        self.assertEqual(stored(), {("t1", "session", CC_ID), ("t2", None, None)})
        db.execute("UPDATE tool_calls SET waits_on_kind=NULL, waits_on=NULL")
        self.assertEqual(T.reclass(db), 2)            # the first derivation pass on this ledger
        self.assertEqual(T.reclass(db), 0)            # then free
        db.execute("UPDATE tool_calls SET waits_on_kind=NULL, waits_on=NULL")
        self.assertEqual(T.reclass(db, waits="w9", limit=1), 1)
        self.assertEqual(T.reclass(db, waits="w9", limit=1), 1)
        self.assertEqual(T.reclass(db, waits="w9", limit=1), 0)
        self.assertEqual(stored(), {("t1", "session", CC_ID), ("t2", None, None)})

    def test_facts_with_and_without_the_fields_load_alike(self):
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [
            ("t1", "Bash", {"command": "ssh gpu1 nvidia-smi"})])), SID)
        new = T.ledger_rows(SID, facts, "history")[1][0]
        old = {**facts, "tool_calls": [{k: v for k, v in c.items() if not k.startswith("waits_on")}
                                       for c in facts["tool_calls"]]}
        old.pop("waits_rules")
        self.assertEqual(T.ledger_rows(SID, old, "history")[1][0], new)
        self.assertEqual((new["waits_on_kind"], new["waits_on"]), ("host", "gpu1"))

    def test_an_old_tool_calls_table_gains_the_columns(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "ledger.sqlite"
        db = connect(path)
        db.close()
        raw = sqlite3.connect(path)
        raw.execute("DROP TABLE tool_calls")
        raw.execute("CREATE TABLE tool_calls (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, call_id TEXT NOT NULL,"
                    " call_row TEXT, tool TEXT NOT NULL, input TEXT, started_at REAL, ended_at REAL, background INTEGER,"
                    " run_id TEXT, notice_at REAL, class TEXT, class_rules TEXT, edited_paths TEXT, exit_status TEXT,"
                    " exit_code INTEGER, source TEXT)")   # Leg 1's shape
        raw.execute("INSERT INTO tool_calls(id, session_id, call_id, tool) VALUES ('s:t', 's', 't', 'Bash')")
        raw.commit()
        raw.close()
        db = connect(path)
        self.addCleanup(db.close)
        self.assertEqual(tuple(db.execute("SELECT id, waits_on_kind, waits_on FROM tool_calls").fetchone()),
                         ("s:t", None, None))


class ReadRows(unittest.TestCase):
    """The taxonomy's read rows beside the launch stamps, and the one view over both."""

    def setUp(self):
        from usage_db_store import READ_COLUMNS
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        self.source = root / "taxonomy.sqlite"
        src = sqlite3.connect(self.source)
        src.execute("CREATE TABLE session_rows_t3 (session_id primary key, " + ", ".join(READ_COLUMNS) + ", extra_col)")
        for sid, family, code, sub in (("cc-stamped", "Implementers", "IMPL", "primary"),
                                       ("ses_readonly", "Conductor", "CONDUCTOR", "-"),
                                       ("ses_family", "Helpers", "HELPER", "Implementer"),
                                       ("ses_gone", "Reviews", "WEIRD", "x")):
            src.execute("INSERT INTO session_rows_t3(session_id, family, row_code, sub_code, source, confidence, first_call)"
                        " VALUES (?,?,?,?,?,?,?)", (sid, family, code, sub, "area3", "high", 1.5))
        src.commit()
        src.close()
        for sid, row in (("cc-stamped", "AUDIT_IMPL.single"), ("ses_readonly", None), ("ses_family", None),
                         ("ses_none", None)):
            self.db.execute("INSERT INTO sessions(id, backend, stamp_v, stamp_row) VALUES (?,?,?,?)",
                            (sid, "claude" if sid.startswith("cc-") else "opencode", 1 if row else None, row))

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_the_import_is_idempotent_and_never_touches_a_stamp(self):
        with mock.patch.object(T, "oc_stamp", mock.Mock(ROWS={"IMPL.primary": "", "CONDUCTOR": "", "HELPER": ""})):
            first = T.import_read_rows(self.db, self.source)
            again = T.import_read_rows(self.db, self.source)
        self.assertEqual((first["rows"], first["inserted"], first["matched"], first["unmatched"]), (4, 4, 3, 1))
        self.assertEqual(first["code_basis"], {"exact": 2, "family": 1, "unmapped": 1})
        self.assertEqual(first["columns"], {"missing": [], "not_kept": ["extra_col"]})
        self.assertEqual((again["unchanged"], again.get("inserted", 0), again.get("updated", 0)), (4, 0, 0))
        self.assertEqual(tuple(self.db.execute("SELECT stamp_row FROM sessions WHERE id='cc-stamped'").fetchone()),
                         ("AUDIT_IMPL.single",))
        codes = dict(self.db.execute("SELECT session_id, code FROM session_rows_read").fetchall())
        self.assertEqual(codes, {"cc-stamped": "IMPL.primary", "ses_readonly": "CONDUCTOR", "ses_family": "HELPER",
                                 "ses_gone": "WEIRD.x"})

    def test_helpers_by_parent_row_and_usage_tap_normalize_exactly_and_a_rerun_changes_nothing(self):
        src = sqlite3.connect(self.source)
        src.execute("INSERT INTO session_rows_t3(session_id, row_code, sub_code) VALUES ('ses_tap', 'NO_NODE', 'usage_tap')")
        src.execute("UPDATE session_rows_t3 SET sub_code='Auditor of an implementation' WHERE session_id='ses_family'")
        src.commit()
        src.close()
        old = mock.Mock(ROWS={"IMPL.primary": "", "CONDUCTOR": "", "HELPER": "", "NO_NODE": ""})
        new = mock.Mock(ROWS={**old.ROWS, "NO_NODE.tap": "", "HELPER.Auditor of an implementation": ""})
        with mock.patch.object(T, "oc_stamp", old):
            before = T.import_read_rows(self.db, self.source)
        with mock.patch.object(T, "oc_stamp", new):
            after = T.import_read_rows(self.db, self.source)
            again = T.import_read_rows(self.db, self.source)
        self.assertEqual(before["code_basis"], {"exact": 2, "family": 2, "unmapped": 1})
        self.assertEqual((after["code_basis"], after["updated"], after["unchanged"]),
                         ({"exact": 4, "unmapped": 1}, 2, 3))
        self.assertEqual((again["unchanged"], again.get("updated", 0)), (5, 0))
        rows = {r[0]: tuple(r)[1:] for r in self.db.execute(
            "SELECT session_id, code, code_basis, t3_row_code, t3_sub_code FROM session_rows_read")}
        self.assertEqual(rows["ses_tap"], ("NO_NODE.tap", "exact", "NO_NODE", "usage_tap"))
        self.assertEqual(rows["ses_family"], ("HELPER.Auditor of an implementation", "exact", "HELPER",
                                              "Auditor of an implementation"))
        self.assertEqual(tuple(self.db.execute("SELECT stamp_row FROM sessions WHERE id='cc-stamped'").fetchone()),
                         ("AUDIT_IMPL.single",))

    def test_the_view_prefers_the_stamp_then_the_read_row_and_says_which(self):
        with mock.patch.object(T, "oc_stamp", mock.Mock(ROWS={"IMPL.primary": "", "CONDUCTOR": "", "HELPER": ""})):
            T.import_read_rows(self.db, self.source)
        rows = {r[0]: tuple(r)[1:] for r in self.db.execute(
            "SELECT session_id, row_code, row_source, stamp_row, read_code, read_codebook FROM session_rows")}
        self.assertEqual(rows["cc-stamped"], ("AUDIT_IMPL.single", "stamp", "AUDIT_IMPL.single", "IMPL.primary", "t3"))
        self.assertEqual(rows["ses_readonly"], ("CONDUCTOR", "read", None, "CONDUCTOR", "t3"))
        self.assertEqual(rows["ses_none"], (None, None, None, None, None))
        self.assertEqual(rows["ses_gone"], ("WEIRD.x", "read", None, "WEIRD.x", "t3"))   # not in the ledger's sessions
        self.assertEqual(len(rows), 5)


class Stamps(unittest.TestCase):
    def test_classify_sessions_copies_launch_stamps_from_labels_and_metadata(self):
        from usage_db_sources import classify_sessions
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = connect(Path(tmp.name) / "ledger.sqlite")
        self.addCleanup(db.close)
        src = sqlite3.connect(":memory:")
        src.row_factory = sqlite3.Row
        src.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, agent TEXT, model TEXT, metadata TEXT,"
                    " time_created INTEGER, time_updated INTEGER, fork_session_id TEXT, fork_boundary TEXT)")
        md = {"quick": True, "socket": "[ap:SOCKET]", "stamp_v": 1, "row": "MGR_TOOL.boom", "row_by": "default",
              "leg": 1, "socket_": None, "launcher": "oc_view.research", "program": None}
        src.execute("INSERT INTO session_v2 VALUES ('ses_a', NULL, 't', 'quick-x', '{}', ?, 1, 2, NULL, NULL)",
                    (json.dumps(md),))
        record = {"execution_id": SID, "native_uuid": NATIVE, "role": "worker", "program": "[ap:PROG01]",
                  "labels": {"title": "x", "stamp_v": 1, "row": "IMPL.primary", "row_by": "role",
                             "launcher": "oc_seat.dispatch", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]", "leg": 1}}
        with mock.patch.object(T, "oc_stamp", FakeStamp):
            receipt = classify_sessions(db, src, {NATIVE: record})
        self.assertEqual(receipt["stamped_sessions"], 2)
        rows = {r[0]: tuple(r)[1:] for r in db.execute(
            "SELECT id, stamp_v, stamp_row, stamp_row_by, stamp_launcher, stamp_program, stamp_socket FROM sessions")}
        self.assertEqual(rows["ses_a"], (1, "MGR_TOOL.boom", "default", "oc_view.research", None, "[ap:SOCKET]"))
        self.assertEqual(rows[SID], (1, "IMPL.primary", "role", "oc_seat.dispatch", "[ap:PROG01]", "[ap:SOCK01]"))



class ManagerTest(unittest.TestCase):
    def test_an_opencode_session_is_a_manager_by_the_one_test(self):
        """Spec [ap:VXED27] §5 "is it a Manager", ruled in [ap:XIQ2GU]: the ledger's OpenCode half is
        oc_running.is_manager_session (a root Manager agent with no ownership stamp), no longer "a Manager agent not
        quick"; a Claude record stays the host's role, a Claude session's authority."""
        root = {"id": "ses_m", "agent": "manager", "metadata": None}
        self.assertTrue(T.is_manager("opencode", root))
        self.assertFalse(T.is_manager("opencode", {**root, "parentID": "ses_m0"}))         # a Manager's subagent
        self.assertFalse(T.is_manager("opencode", {**root, "metadata": {"program": "[ap:PROG01]"}}))   # a seat
        self.assertFalse(T.is_manager("opencode", {**root, "metadata": {"quick": True}}))
        self.assertTrue(T.is_manager("claude", {"role": "Manager"}))
        self.assertFalse(T.is_manager("claude", {"role": "worker", "agent": "manager"}))


class HostReceipts(unittest.TestCase):
    """host_receipts reads the current 11-column host.sqlite3 receipts schema (post-4b8caf967)."""

    SCHEMA_11 = """
        CREATE TABLE receipts(
            sid TEXT NOT NULL,
            mid TEXT NOT NULL,
            body TEXT NOT NULL,
            body_sha256 TEXT NOT NULL,
            queued INTEGER NOT NULL DEFAULT 0 CHECK(queued IN (0,1)),
            accepted_seq INTEGER,
            created_at REAL NOT NULL,
            generation INTEGER,
            delivered_kind TEXT,
            is_primary INTEGER,
            delivered_seq INTEGER,
            PRIMARY KEY(sid, mid)
        );
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.host_db = self.root / "host.sqlite3"
        import oc_stamp

        self.launch, _ = oc_stamp.send_stamp(
            kind="launch", sender="cc-c", sender_kind="conductor", leg=1,
            socket="[ap:LEG001]", row="IMPL.primary", line="narrow repair",
        )
        self.follow, _ = oc_stamp.send_stamp(
            kind="follow-up", sender="cc-c", sender_kind="conductor", leg=2,
            socket="[ap:LEG002]", row="IMPL.repair", line="leg two",
        )
        other = "44444444-4444-4444-8444-444444444444"
        con = sqlite3.connect(self.host_db)
        con.executescript(self.SCHEMA_11)
        con.executemany(
            "INSERT INTO receipts(sid, mid, body, body_sha256, queued, accepted_seq, created_at, "
            "generation, delivered_kind, is_primary, delivered_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [
                (NATIVE, "a", json.dumps({"original": "go", "stamp": self.launch}), "sha-a", 0, None, S0, 1, "launch", 1, 1),
                (NATIVE, "b", json.dumps({"original": "leg 2", "stamp": self.follow}), "sha-b", 1, 2, S0 + 5, 1, "steer", 1, 2),
                (NATIVE, "c", json.dumps({"original": "plain"}), "sha-c", 0, None, S0 + 10, 1, "steer", 0, 3),
                (NATIVE, "d", "{not-json", "sha-d", 0, None, S0 + 12, 1, None, 0, None),
                (other, "z", json.dumps({"original": "other", "stamp": self.launch}), "sha-z", 0, None, S0, 1, "launch", 1, 1),
            ],
        )
        con.commit()
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_host_receipts_reads_current_11_column_schema_and_body_stamps(self):
        got = T.host_receipts(self.host_db, [NATIVE])
        self.assertEqual(set(got.keys()), {NATIVE})
        self.assertEqual(got[NATIVE]["a"], {"stamp": self.launch})
        self.assertEqual(got[NATIVE]["b"], {"stamp": self.follow})
        self.assertEqual(got[NATIVE]["c"], {})
        self.assertEqual(got[NATIVE]["d"], {})
        for mid in ("a", "b", "c", "d"):
            for dropped in ("mail_id", "mail_kind", "mail_origin", "author_kind", "stamp_row", "recovery_id"):
                self.assertNotIn(dropped, got[NATIVE][mid])

    def test_ingest_turns_and_compact_facts_succeed_against_11_column_host_receipts(self):
        from types import SimpleNamespace
        import oc_history

        projects = self.root / "projects" / "slug"
        projects.mkdir(parents=True)
        transcript = projects / f"{NATIVE}.jsonl"
        recs = [
            user(0, "You are a QUICK WORKER", "a"),
            assistant(1, "m1", stop="end_turn"),
            user(5, "FOLLOW-UP from your conductor", "b"),
            assistant(6, "m2", stop="end_turn"),
            user(10, "Conductor -021 of [ap:T9Z3NQ] writes: check", "c"),
            assistant(11, "m3", stop="end_turn"),
        ]
        transcript.write_bytes(b"".join(lines(*recs)))

        db = connect(self.root / "ledger.sqlite")
        try:
            receipt = T.ingest_turns(
                db, None, {}, self.root / "projects", self.host_db, S0 - 60, S0 + 3600, cutover_flipped_at=None,
            )
            self.assertEqual((receipt["claude_sessions"], receipt["turns"]), (1, 3))
            rows = [
                tuple(r) for r in db.execute(
                    "SELECT input_id, kind, kind_source, stamp_row, socket, line FROM turns ORDER BY at"
                )
            ]
            self.assertEqual(rows, [
                ("a", "launch", "stamp", "IMPL.primary", "[ap:LEG001]", "narrow repair"),
                ("b", "follow-up", "stamp", "IMPL.repair", "[ap:LEG002]", "leg two"),
                ("c", "steer", "wording", None, None, None),
            ])
        finally:
            db.close()

        facts = oc_history.compact_facts(
            "claude", f"claude:{SID}", path=transcript, record={}, sources=SimpleNamespace(host_db=self.host_db),
        )
        self.assertIsNotNone(facts)
        self.assertEqual(
            [(t["input_id"], t["kind"], t["kind_source"], t["stamp_row"]) for t in facts["turns"]],
            [
                ("a", "launch", "stamp", "IMPL.primary"),
                ("b", "follow-up", "stamp", "IMPL.repair"),
                ("c", "steer", "wording", None),
            ],
        )


if __name__ == "__main__":
    unittest.main()
