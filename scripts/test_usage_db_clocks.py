"""Per-call clocks the ledger keeps for OpenCode calls (usage_db_sources.ingest_opencode): request start,
first output (time to first token), stream end and completion; an unknown first output stays NULL."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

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


if __name__ == "__main__":
    unittest.main()
