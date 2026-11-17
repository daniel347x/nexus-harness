"""Per-call clocks the ledger keeps for OpenCode calls (usage_db_sources.ingest_opencode) and native Claude
calls (usage_db_claude, from the host's call-timing sidecar): request start, first output (time to first
token), stream end and completion; an unknown clock stays NULL."""
from datetime import datetime, timezone
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from usage_db_claude import ingest_claude  # noqa: E402
from usage_db_sources import ingest_opencode  # noqa: E402
from usage_db_store import CALL_COLUMNS, connect  # noqa: E402

T0 = 1_794_000_000_000  # ms


def message(created, parts, streamed=None, completed=None):
    return {"model": {"providerID": "kimi-code-plan-global", "id": "k3.1-pro", "variant": "max"},
            "tokens": {"input": 10, "output": 400, "reasoning": 100, "cache": {"read": 500_000, "write": 0}},
            "time": {"created": created, "streamed": streamed, "completed": completed},
            "finish": "tool-calls", "content": parts}


class OpenCodeClocks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        src = sqlite3.connect(root / "oc.sqlite")
        src.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, seq INTEGER, time_created INTEGER,"
                    " time_updated INTEGER, type TEXT, data TEXT)")
        rows = [
            ("msg_reasoning", message(T0, [{"type": "reasoning", "time": {"created": T0 + 12_100, "completed": T0 + 30_000}},
                                           {"type": "tool", "name": "read", "time": {"created": T0 + 30_100}}],
                                      streamed=T0 + 31_000, completed=T0 + 32_500)),
            ("msg_text", message(T0 + 60_000, [{"type": "text", "text": "done"}],
                                 streamed=T0 + 64_000, completed=T0 + 64_100)),
            ("msg_other", message(T0 + 90_000, [{"type": "step-start", "time": {"created": T0 + 90_001}},
                                                {"type": "tool", "name": "bash", "time": {"created": T0 + 92_000}}],
                                  streamed=T0 + 95_000, completed=T0 + 99_000)),
            ("msg_open", message(T0 + 120_000, [{"type": "reasoning", "time": {"created": T0 + 121_500}}])),
        ]
        for seq, (mid, data) in enumerate(rows):
            created = data["time"]["created"]
            src.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                        (mid, "ses_test", seq, created, created, "assistant", json.dumps(data)))
        src.commit()
        src.row_factory = sqlite3.Row
        self.src = src

    def tearDown(self):
        self.db.close()
        self.src.close()
        self.tmp.cleanup()

    def clocks(self):
        ingest_opencode(self.db, self.src, T0 / 1000 - 1, T0 / 1000 + 3600)
        return {r[0].removeprefix("opencode:"): tuple(r)[1:] for r in self.db.execute(
            "SELECT id, first_output_ms, streamed_duration_ms, duration_ms FROM calls")}

    def test_first_output_is_the_first_item_start(self):
        self.assertEqual(self.clocks()["msg_reasoning"], (12_100, 31_000, 32_500))

    def test_a_text_first_call_keeps_null(self):
        self.assertEqual(self.clocks()["msg_text"], (None, 4_000, 4_100))

    def test_items_other_than_reasoning_tool_text_are_skipped(self):
        self.assertEqual(self.clocks()["msg_other"][0], 2_000)

    def test_an_unsettled_call_records_its_first_output(self):
        self.assertEqual(self.clocks()["msg_open"], (1_500, None, None))

    def test_pending_call_settles_even_after_the_requested_lookback_has_passed_it(self):
        self.clocks()
        finished = message(T0 + 120_000, [{"type": "reasoning", "time": {"created": T0 + 121_500}}],
                           streamed=T0 + 130_000, completed=T0 + 140_000)
        self.src.execute("UPDATE session_message SET data=? WHERE id='msg_open'", (json.dumps(finished),))
        self.src.commit()
        ingest_opencode(self.db, self.src, T0 / 1000 + 3 * 3600, T0 / 1000 + 5 * 3600)
        row = self.db.execute("SELECT duration_ms,streamed_duration_ms FROM calls WHERE id='opencode:msg_open'").fetchone()
        self.assertEqual(tuple(row), (20_000, 10_000))

    def test_source_cursor_catches_calls_inside_a_gap_longer_than_the_lookback(self):
        self.clocks()
        created = T0 + 4000_000
        data = message(created, [], streamed=created + 500, completed=created + 600)
        self.src.execute("INSERT INTO session_message VALUES ('msg_gap','ses_test',9,?,?, 'assistant',?)",
                         (created, created, json.dumps(data)))
        self.src.commit()
        ingest_opencode(self.db, self.src, T0 / 1000 + 10_000, T0 / 1000 + 17_200)
        self.assertEqual(self.db.execute("SELECT count(*) FROM calls WHERE id='opencode:msg_gap'").fetchone()[0], 1)

    def test_a_ledger_without_the_column_gains_it_and_keeps_its_rows(self):
        path = Path(self.tmp.name) / "old.sqlite"
        old = sqlite3.connect(path)
        before = {k: v for k, v in CALL_COLUMNS.items() if k != "first_output_ms"}
        old.execute("CREATE TABLE calls (" + ",".join(f"{k} {v}" for k, v in before.items()) + ")")
        old.execute("INSERT INTO calls(id, session_id, timestamp) VALUES ('opencode:old', 'ses_old', 1.0)")
        old.commit()
        old.close()
        db = connect(path)
        try:
            self.assertEqual(tuple(db.execute("SELECT id, first_output_ms FROM calls").fetchone()), ("opencode:old", None))
        finally:
            db.close()


S0 = 1_794_000_000.0  # s
BASE, FORK = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def assistant(sid, mid, at):
    stamp = datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")
    return {"type": "assistant", "sessionId": sid, "timestamp": stamp, "uuid": mid + sid[:4],
            "message": {"id": mid, "model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [],
                        "usage": {"input_tokens": 2, "cache_read_input_tokens": 90_000,
                                  "cache_creation_input_tokens": 100, "output_tokens": 600}}}


def timing(mid, requested_at, first=1.5, stop=21.5, ttft_ms=None, started=1.4):
    return {"mid": mid, "sid": BASE, "generation": 1, "requested_at": requested_at,
            "started_at": S0 + started, "ttft_ms": ttft_ms, "first_output_at": S0 + first, "stopped_at": S0 + stop}


class ClaudeClocks(unittest.TestCase):
    """Native Claude calls take their clocks from the host's call-timing sidecar (claude_headless/call_timing.py)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        self.projects, self.timings = root / "projects", root / "call-timings"
        (self.projects / "slug").mkdir(parents=True)
        self.timings.mkdir()
        self.day = self.timings / (datetime.fromtimestamp(S0, timezone.utc).strftime("%Y-%m-%d") + ".jsonl")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def transcript(self, sid, rows):
        with (self.projects / "slug" / f"{sid}.jsonl").open("a") as stream:
            stream.writelines(json.dumps(row) + "\n" for row in rows)

    def sidecar(self, *lines, tail=""):
        with self.day.open("a") as stream:
            stream.writelines(json.dumps(line) + "\n" for line in lines)
            stream.write(tail)

    def build(self, records=None):
        receipt = ingest_claude(self.db, self.projects, records or {}, S0 - 60, S0 + 3600, self.timings)
        rows = {r[0].removeprefix("claude:"): tuple(r)[1:] for r in self.db.execute(
            "SELECT id, session_id, first_output_ms, streamed_duration_ms, duration_ms FROM calls")}
        return rows, receipt

    def test_a_timed_call_gets_all_three_clocks_and_an_untimed_one_stays_null(self):
        self.transcript(BASE, [assistant(BASE, "msg_timed", S0 + 2), assistant(BASE, "msg_old", S0 + 30)])
        self.sidecar(timing("msg_timed", S0))
        rows, receipt = self.build()
        self.assertEqual(rows["msg_timed"], ("cc-" + BASE, 1_500, 21_500, 21_500))
        self.assertEqual(rows["msg_old"], ("cc-" + BASE, None, None, None))
        self.assertEqual((receipt["timing_lines"], receipt["timed_calls"]), (1, 1))

    def test_without_a_requesting_frame_the_start_is_message_start_less_native_ttft(self):
        self.transcript(BASE, [assistant(BASE, "msg_retry", S0 + 2)])
        self.sidecar(timing("msg_retry", None, ttft_ms=400))
        self.assertEqual(self.build()[0]["msg_retry"][1:], (500, 20_500, 20_500))

    def test_no_start_or_an_inconsistent_line_keeps_null(self):
        self.transcript(BASE, [assistant(BASE, "msg_nostart", S0 + 2), assistant(BASE, "msg_backwards", S0 + 3)])
        self.sidecar(timing("msg_nostart", None), timing("msg_backwards", S0 + 30))
        rows, _ = self.build()
        self.assertEqual(rows["msg_nostart"][1:], (None, None, None))
        self.assertEqual(rows["msg_backwards"][1:], (None, None, None))

    def test_a_late_line_fills_an_emitted_call_and_an_unfinished_line_waits(self):
        self.transcript(BASE, [assistant(BASE, "msg_late", S0 + 2)])
        partial = json.dumps(timing("msg_late", S0))
        self.sidecar(tail=partial[:20])
        self.assertEqual(self.build()[0]["msg_late"][1:], (None, None, None))
        self.sidecar(tail=partial[20:] + "\n")
        rows, receipt = self.build()
        self.assertEqual(rows["msg_late"][1:], (1_500, 21_500, 21_500))
        self.assertEqual(receipt["timing_lines"], 1)
        self.assertNotIn("malformed_timing_lines", receipt)
        self.assertEqual(self.build()[1].get("timed_calls"), None)  # applied once; an unchanged file is skipped

    def test_a_line_before_its_transcript_row_waits_for_it(self):
        self.sidecar(timing("msg_early", S0))
        self.assertNotIn("msg_early", self.build()[0])
        self.transcript(BASE, [assistant(BASE, "msg_early", S0 + 2)])
        self.assertEqual(self.build()[0]["msg_early"][1:], (1_500, 21_500, 21_500))

    def test_the_first_line_for_a_message_wins_and_malformed_lines_are_counted(self):
        self.transcript(BASE, [assistant(BASE, "msg_twice", S0 + 2)])
        self.day.write_text("not json\n" + json.dumps({"sid": BASE}) + "\n")
        self.sidecar(timing("msg_twice", S0), timing("msg_twice", S0 - 100))
        rows, receipt = self.build()
        self.assertEqual(rows["msg_twice"][1:], (1_500, 21_500, 21_500))
        self.assertEqual(receipt["malformed_timing_lines"], 2)

    def test_copied_fork_history_keeps_its_one_base_row_and_its_clocks(self):
        launched = S0 + 10
        self.transcript(BASE, [assistant(BASE, "msg_base", S0 + 2)])
        self.transcript(FORK, [assistant(FORK, "msg_base", S0 + 2), assistant(FORK, "msg_fork", S0 + 12)])
        self.sidecar(timing("msg_base", S0), timing("msg_fork", S0 + 11, first=11.5, stop=13.0))
        rows, _ = self.build({FORK: {"forked_from": "cc-" + BASE, "first_launched_at": launched}})
        self.assertEqual(rows["msg_base"], ("cc-" + BASE, 1_500, 21_500, 21_500))
        self.assertEqual(rows["msg_fork"], ("cc-" + FORK, 500, 2_000, 2_000))
        self.assertEqual(sorted(rows), ["msg_base", "msg_fork"])

    def test_no_sidecar_folder_changes_nothing(self):
        self.transcript(BASE, [assistant(BASE, "msg_timed", S0 + 2)])
        receipt = ingest_claude(self.db, self.projects, {}, S0 - 60, S0 + 3600)
        self.assertEqual(receipt["calls_upserted"], 1)
        self.assertNotIn("timing_lines", receipt)

    def test_source_interval_catches_a_native_response_after_a_timer_gap(self):
        ingest_claude(self.db, self.projects, {}, S0 - 60, S0 + 60)
        self.transcript(BASE, [assistant(BASE, "msg_gap", S0 + 120)])
        receipt = ingest_claude(self.db, self.projects, {}, S0 + 4 * 3600, S0 + 6 * 3600)
        self.assertEqual(receipt["calls_upserted"], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM calls WHERE id='claude:msg_gap'").fetchone()[0], 1)
        again = ingest_claude(self.db, self.projects, {}, S0 + 4 * 3600, S0 + 6 * 3600)
        self.assertEqual(again.get("calls_upserted", 0), 0)


if __name__ == "__main__":
    unittest.main()
