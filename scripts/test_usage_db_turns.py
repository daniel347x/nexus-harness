"""The ledger's turns and tool_calls (usage_db_turns) on schema v7.

Kinds are structural: the first input is a launch, a runtime notice is a notice, a Manager's plain input is human
input and anything else stays an unknown that is counted. Nothing is read from prose, receipts or host tables: the
deleted `host_receipts`, `wording_kind`, `is_manager`, `ingest_turns`, `backfill_turns` and `engine.meta` readers are
gone, and `claude_facts`/`opencode_facts` build facts strictly from engine-native records.

What stays here: tool-call intervals, background runs and their notices, the tt0.6 classes and their re-derivation,
what a command waits on, the read-row import and the view that prefers a stamp to it."""
from datetime import datetime, timezone
import json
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


class Kinds(unittest.TestCase):
    """Structural turn kinds: no word of a prompt ever makes a kind."""

    def test_the_first_input_is_a_launch_and_a_plain_one_stays_unknown_and_counted(self):
        recs = [user(0, "You are a QUICK WORKER (session x). Read it.", "a"), assistant(1, "m1", stop="end_turn"),
                user(5, "Conductor -003 of [ap:ABCDEF] writes: carry on", "b"), assistant(6, "m2", stop="end_turn")]
        rows = T.claude_facts(lines(*recs), SID)["turns"]
        self.assertEqual([(r["kind"], r["kind_source"]) for r in rows],
                         [("launch", "structural"), ("unknown", "structural")])
        self.assertEqual([r["absorbed"] for r in rows], ["first", "after-turn"])
        self.assertEqual(T.claude_facts(lines(*recs), SID)["warnings"], {"unknown_kind": 1})

    def test_a_manager_conversation_s_plain_input_is_human_and_no_kind_is_ever_wording(self):
        recs = [user(0, "hello", "a"), assistant(1, "m1", stop="end_turn"), user(5, "next thing", "b")]
        manager = T.claude_facts(lines(*recs), SID, {"role": "Manager"})["turns"]
        self.assertEqual((manager[1]["kind"], manager[1]["kind_source"]), ("user", "structural"))
        worker = T.claude_facts(lines(*recs), SID)["turns"]
        self.assertEqual((worker[1]["kind"], worker[1]["kind_source"]), ("unknown", "structural"))
        self.assertEqual(T.claude_facts(lines(*recs), SID)["warnings"], {"unknown_kind": 1})

    def test_task_notifications_are_runtime_notices_mid_turn_and_after_turn(self):
        note = "<task-notification>\n<task-id>bx</task-id>\n<tool-use-id>t1</tool-use-id>\n<status>completed</status>"
        recs = [user(0, "go", "a"), assistant(1, "m1", [("t1", "Bash", {"command": "pytest -q", "run_in_background": True})]),
                result(2, "t1", "Command running in background with ID: bx.", toolUseResult={"backgroundTaskId": "bx"}),
                queued(3, note, "q1", "src1", mode="task-notification"),
                user(9, note, "n2", origin={"kind": "task-notification"})]
        rows = T.claude_facts(lines(*recs), SID)["turns"]
        self.assertEqual([(r["kind"], r["kind_source"], r["absorbed"]) for r in rows[1:]],
                         [("notice", "runtime", "mid-turn"), ("notice", "runtime", "after-turn")])
        self.assertEqual(rows[1]["input_id"], "src1")
        self.assertEqual(T.claude_facts(lines(*recs), SID)["warnings"], {})

    def test_a_fork_drops_its_copied_base_history(self):
        recs = [user(0, "base prompt", "a"), assistant(1, "m0", [("t0", "Read", {"file_path": "/x"})]),
                result(2, "t0"), user(5, "Reworded fork prompt.", "b"),
                assistant(6, "m1", [("t1", "Read", {"file_path": "/y"})]), result(7, "t1")]
        facts = T.claude_facts(lines(*recs), SID, {"forked_from": f"cc-{NATIVE[:-1]}4", "first_launched_at": S0 + 5})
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
        self.assertEqual([(r["kind"], r["absorbed"]) for r in rows],
                         [("launch", "first"), ("notice", "mid-turn"), ("unknown", "after-turn")])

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
    """Facts are written once and are idempotent: the v7 tables are the only destination."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "ledger.sqlite")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def facts(self):
        return T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [("t1", "Bash", {"command": "ls"})]),
                                    result(2, "t1")), SID)

    def test_rows_are_written_once_and_a_second_write_changes_nothing(self):
        first = T.write_rows(self.db, SID, self.facts(), "live")
        self.assertEqual((first["turns"], first["tool_calls"]), (1, 1))
        self.assertEqual(T.write_rows(self.db, SID, self.facts(), "live")["changed"], 0)
        rows = [tuple(r) for r in self.db.execute("SELECT id, kind, leg, source FROM turns ORDER BY at")]
        self.assertEqual(rows, [(f"{SID}:turn:0", "launch", 1, "live")])
        call = self.db.execute("SELECT id, call_row, started_at, ended_at, class FROM tool_calls").fetchone()
        self.assertEqual(tuple(call), (f"{SID}:tool:t1", "claude:m1", S0 + 1, S0 + 2, "other"))

    def test_rows_stored_under_the_retired_rules_are_re_derived_to_the_current_ones(self):
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [
            ("t1", "Bash", {"command": "sleep 60"})])), SID)
        T.write_rows(self.db, SID, facts, "live")
        self.db.execute("UPDATE tool_calls SET class='waiting', class_rules='tt0.4'")
        self.assertEqual(T.reclass(self.db), 1)
        self.assertEqual(tuple(self.db.execute("SELECT class, class_rules FROM tool_calls").fetchone()),
                         ("waiting_agent", T.TT_VERSION))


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

    def test_a_copy_is_written_as_stored_and_the_ledger_reclass_is_its_own_pass(self):
        """A copy's stored class travels with it unchanged; the ledger re-derives with `reclass`, never on the way in."""
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [("t1", "Bash", {"command": "pytest"})])), SID)
        facts["tool_calls"][0].update({"class": "old", "class_rules": "tt0.3"})
        _turns, calls = T.ledger_rows(SID, facts, "history")
        self.assertEqual((calls[0]["class"], calls[0]["class_rules"]), ("old", "tt0.3"))
        T.write_rows(self.db, SID, facts, "history")
        self.assertEqual(T.reclass(self.db), 1)
        self.assertEqual(tuple(self.db.execute("SELECT class, class_rules FROM tool_calls").fetchone()),
                         ("tests", T.TT_VERSION))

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
            self.assertEqual((calls[0]["class"], calls[0]["class_rules"]), ("old", "tt0.6"))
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

    def test_a_copy_without_the_wait_fields_keeps_nulls_and_the_derivation_pass_fills_them(self):
        """A copy travels exactly as stored; the ledger's one derivation pass re-derives an older copy's fields."""
        facts = T.claude_facts(lines(user(0, "go", "a"), assistant(1, "m1", [
            ("t1", "Bash", {"command": "ssh gpu1 nvidia-smi"})])), SID)
        new = T.ledger_rows(SID, facts, "history")[1][0]
        self.assertEqual((new["waits_on_kind"], new["waits_on"]), ("host", "gpu1"))
        old = {**facts, "tool_calls": [{k: v for k, v in c.items() if not k.startswith("waits_on")}
                                       for c in facts["tool_calls"]]}
        old.pop("waits_rules")
        stale = T.ledger_rows(SID, old, "history")[1][0]
        self.assertEqual((stale["waits_on_kind"], stale["waits_on"]), (None, None))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = connect(Path(tmp.name) / "ledger.sqlite")
        self.addCleanup(db.close)
        T.write_rows(db, SID, old, "history")
        self.assertEqual(T.reclass(db), 1)
        self.assertEqual(tuple(db.execute("SELECT waits_on_kind, waits_on FROM tool_calls").fetchone()),
                         ("host", "gpu1"))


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
                                       ("ses_readonly", "Conductor", "CONDUCTOR", None),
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
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_the_import_is_idempotent_and_never_touches_a_stamp(self):
        first = T.import_read_rows(self.db, self.source)
        again = T.import_read_rows(self.db, self.source)
        self.assertEqual((first["imported"], first["codebook"]), (4, "t3"))
        self.assertEqual(again["imported"], 4)
        self.assertEqual(tuple(self.db.execute("SELECT stamp_row FROM sessions WHERE id='cc-stamped'").fetchone()),
                         ("AUDIT_IMPL.single",))
        codes = dict(self.db.execute("SELECT session_id, code FROM session_rows_read").fetchall())
        self.assertEqual(codes, {"cc-stamped": "IMPL.primary", "ses_readonly": "CONDUCTOR",
                                 "ses_family": "HELPER.Implementer", "ses_gone": "WEIRD.x"})
        self.assertEqual(dict(self.db.execute("SELECT session_id, code_basis FROM session_rows_read").fetchall()),
                         {sid: None for sid in codes})

    def test_the_view_prefers_the_stamp_then_the_read_row_and_says_which(self):
        T.import_read_rows(self.db, self.source)
        rows = {r[0]: tuple(r)[1:] for r in self.db.execute(
            "SELECT session_id, row_code, row_source, stamp_row, read_code, read_codebook FROM session_rows")}
        self.assertEqual(rows["cc-stamped"], ("AUDIT_IMPL.single", "stamp", "AUDIT_IMPL.single", "IMPL.primary", "t3"))
        self.assertEqual(rows["ses_readonly"], ("CONDUCTOR", "read", None, "CONDUCTOR", "t3"))
        self.assertEqual(rows["ses_none"], (None, None, None, None, None))
        self.assertEqual(rows["ses_gone"], ("WEIRD.x", "read", None, "WEIRD.x", "t3"))   # not in the ledger's sessions
        self.assertEqual(len(rows), 5)

    def test_a_rerun_after_a_source_correction_rewrites_only_the_changed_rows(self):
        T.import_read_rows(self.db, self.source)
        src = sqlite3.connect(self.source)
        src.execute("UPDATE session_rows_t3 SET sub_code='Auditor of an implementation' WHERE session_id='ses_family'")
        src.commit()
        src.close()
        again = T.import_read_rows(self.db, self.source)
        self.assertEqual(again["imported"], 4)
        self.assertEqual(dict(self.db.execute("SELECT session_id, code FROM session_rows_read").fetchall())["ses_family"],
                         "HELPER.Auditor of an implementation")


if __name__ == "__main__":
    unittest.main()
