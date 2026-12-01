"""The speed report (usage_db_report.make_speed_report): effective tokens a second, context bands,
Eastern-time blocks and the running-seats view."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_db  # noqa: E402
from usage_db_report import context_band, eastern_block, make_speed_report, render_speed  # noqa: E402
from usage_db_store import connect, upsert_call, upsert_session  # noqa: E402

T0 = datetime(2026, 11, 14, 4, 0, tzinfo=timezone.utc).timestamp()         # Fri 23:00 ET, block 21–24
TWEEKEND = datetime(2026, 11, 14, 14, 30, tzinfo=timezone.utc).timestamp()  # Sat 09:30 ET, block 09–12


def call(name, session, **fields):
    row = {"id": "opencode:" + name, "session_id": session, "timestamp": T0, "provider": "openai",
           "model": "gpt-6.1-sol", "thinking_level": "xhigh", "output": 400, "reasoning": 100,
           "context_tokens": 50_000}
    row.update(fields)
    return row


class SpeedReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "ledger.sqlite"
        self.db = connect(self.path)
        for session, extra in (("ses_a", {"program_root": "[ap:TEST]", "seat_role": "implementer",
                                          "agent": "quick-sol61-xhigh"}),
                               ("ses_b", {"seat_role": "helper"}),
                               ("ses_slow", {"seat_role": "implementer"}),
                               ("ses_fast", {"seat_role": "implementer"}),
                               ("ses_claude", {"backend": "claude", "seat_role": "Conductor",
                                               "agent": "opus55-xhigh"})):
            upsert_session(self.db, {"id": session, "backend": "opencode", **extra})
        rows = [
            # The ordinarySol baseline: 500 tokens over 25_000 ms of stream time.
            call("c1", "ses_a", streamed_duration_ms=30_000, first_output_ms=5_000),
            # Mid band, reasoning unknown: 600 tokens over 30_000 ms.
            call("c2", "ses_a", context_tokens=150_000, output=600, reasoning=None,
                 streamed_duration_ms=40_000, first_output_ms=10_000),
            # Over 250K with no stream timing: excluded from rates, counted.
            call("c3", "ses_b", context_tokens=300_000, output=900, reasoning=0,
                 streamed_duration_ms=None, first_output_ms=None, timestamp=T0 - 600),
            # Unknown band (context not recorded): streams from 20_000-10_000 ms.
            call("c4", "ses_a", context_tokens=None, streamed_duration_ms=20_000, first_output_ms=10_000,
                 timestamp=T0 + 10),
            # Kimi with no recorded first output: the full stream counts, 1_000 tokens over 40_000 ms.
            call("c5", "ses_b", provider="kimi-code-plan-global", model="k3.1-pro", thinking_level="max",
                 context_tokens=480_000, output=800, reasoning=200, streamed_duration_ms=40_000,
                 first_output_ms=None),
            # The same sol cohort on a weekend morning ET: 600 tokens over 20_000 ms.
            call("c6", "ses_a", timestamp=TWEEKEND, context_tokens=150_000, output=600, reasoning=None,
                 streamed_duration_ms=40_000, first_output_ms=20_000),
            # A slow seat against a fast one, same model family and band.
            call("slow", "ses_slow", model="gpt-6.1-sol-fast", context_tokens=150_000, output=100,
                 reasoning=0, streamed_duration_ms=50_000, first_output_ms=5_000),
            call("fast2", "ses_fast", model="gpt-6.1-sol-fast", context_tokens=150_000, output=500,
                 reasoning=0, streamed_duration_ms=10_000, first_output_ms=1_000, timestamp=T0 - 1200),
            # A native Claude call: no timing at all.
            call("claude", "ses_claude", provider="anthropic", model="claude-opus-5-5",
                 thinking_level="max", context_tokens=120_000, output=500, reasoning=None,
                 streamed_duration_ms=None),
        ]
        for row in rows:
            upsert_call(self.db, row)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def report(self, **kwargs):
        kwargs.setdefault("since", T0 - 3600)
        kwargs.setdefault("until", TWEEKEND + 3600)
        return make_speed_report(self.db, kwargs.pop("since"), kwargs.pop("until"), **kwargs)

    def row(self, report, model="gpt-6.1-sol", band="under 100K", level="xhigh"):
        return next(r for r in report["rows"]
                    if r["model"] == model and r["context_band"] == band and r["thinking_level"] == level)

    def test_tokens_per_second_sum_over_timed_calls(self):
        under = self.row(self.report())
        self.assertEqual(under["calls"], 1)
        self.assertAlmostEqual(under["tokens_per_second"], 500 * 1000 / 25_000)  # (400+100) over 30_000-5_000 ms
        mid = self.row(self.report(), band="100–250K")
        # c2 (600 over 30_000 ms) plus weekend c6 (600 over 20_000 ms), summed over calls.
        self.assertAlmostEqual(mid["tokens_per_second"], 1200 * 1000 / 50_000)
        self.assertEqual(mid["calls"], 2)
        self.assertEqual(mid["no_timing_calls"], 0)

    def test_no_timing_rows_are_excluded_and_counted(self):
        report = self.report()
        over = self.row(report, band="over 250K")
        self.assertEqual(over["calls"], 1)
        self.assertEqual(over["no_timing_calls"], 1)
        self.assertIsNone(over["tokens_per_second"])
        self.assertEqual(report["totals"]["no_timing_calls"], 2)  # c3 and the native Claude call
        self.assertEqual(report["totals"]["timed_calls"], 7)

    def test_unknown_context_band_when_context_is_not_recorded(self):
        unknown = next(r for r in self.report()["rows"] if r["context_band"] == "unknown")
        self.assertEqual(unknown["calls"], 1)
        self.assertAlmostEqual(unknown["tokens_per_second"], 500 * 1000 / 10_000)  # c4: 20_000-10_000 ms

    def test_null_first_output_streams_from_request_start(self):
        kimi = self.row(self.report(), model="k3.1-pro", band="over 250K", level="max")
        self.assertAlmostEqual(kimi["tokens_per_second"], 1000 * 1000 / 40_000)  # (800+200) over the full stream
        self.assertEqual(kimi["first_output"]["n"], 0)
        self.assertIsNone(kimi["first_output"]["median"])

    def test_first_output_median_and_p90(self):
        mid = self.row(self.report(), band="100–250K")
        self.assertEqual(mid["first_output"]["n"], 2)          # c2 and c6; c4 is in the unknown band
        self.assertEqual(mid["first_output"]["median"], 15_000)
        self.assertEqual(mid["first_output"]["p90"], 20_000)

    def test_context_bands(self):
        self.assertEqual(context_band(None), "unknown")
        self.assertEqual(context_band(99_999), "under 100K")
        self.assertEqual(context_band(100_000), "100–250K")
        self.assertEqual(context_band(250_000), "100–250K")
        self.assertEqual(context_band(250_001), "over 250K")

    def test_eastern_blocks_and_weekend(self):
        self.assertEqual(eastern_block(T0), ("21–24 ET", "weekday"))
        self.assertEqual(eastern_block(TWEEKEND), ("09–12 ET", "weekend"))

    def test_by_hour_splits_et_blocks_and_weekend(self):
        hour_rows = self.report(by_hour=True)["by_hour"]
        blocks = {(r["eastern_block"], r["day_kind"]) for r in hour_rows}
        self.assertIn(("21–24 ET", "weekday"), blocks)
        self.assertIn(("09–12 ET", "weekend"), blocks)
        weekday = next(r for r in hour_rows if r["day_kind"] == "weekday" and r["context_band"] == "100–250K"
                       and r["model"] == "gpt-6.1-sol")
        self.assertAlmostEqual(weekday["tokens_per_second"], 600 * 1000 / 30_000)
        weekend = next(r for r in hour_rows if r["day_kind"] == "weekend")
        self.assertAlmostEqual(weekend["tokens_per_second"], 600 * 1000 / 20_000)

    def test_running_flags_against_model_band_median(self):
        rows = {r["session_id"]: r for r in self.report(running=True, until=T0 + 1800)["running"]}
        # ses_a's hour: 1_600 tokens over 65_000 ms of stream time; its band is the largest context, 150_000.
        self.assertAlmostEqual(rows["ses_a"]["tokens_per_second"], 1600 * 1000 / 65_000)
        # Reference: the median per-call tokens/s of sol × 100–250K inside this window (c2 only) = 20.0.
        self.assertAlmostEqual(rows["ses_a"]["reference_tokens_per_second"], 20.0)
        self.assertEqual(rows["ses_a"]["flag"], "ok")
        self.assertEqual(rows["ses_a"]["context_band"], "100–250K")
        self.assertEqual(rows["ses_a"]["calls_last_hour"], 3)
        # ses_slow: 100 tokens over 45_000 ms; the sol-fast baseline is the median of its own and ses_fast's
        # per-call rates (2.22 and 55.56), 28.89 — well over half of that is slow.
        self.assertEqual(rows["ses_slow"]["flag"], "slow_today")
        self.assertAlmostEqual(rows["ses_slow"]["minutes_since_last_call"], 30.0)
        self.assertAlmostEqual(rows["ses_b"]["tokens_per_second"], 25.0)
        self.assertEqual(rows["ses_b"]["flag"], "ok")
        self.assertEqual(rows["ses_fast"]["flag"], "ok")
        # Native Claude row: no timing in the hour, so no speed and no flag.
        self.assertIsNone(rows["ses_claude"]["tokens_per_second"])
        self.assertIsNone(rows["ses_claude"]["flag"])
        self.assertEqual(rows["ses_claude"]["calls_last_hour"], 1)
        self.assertAlmostEqual(rows["ses_claude"]["minutes_since_last_call"], 30.0)
        # slow_today rows come first.
        ordered = [r["session_id"] for r in self.report(running=True, until=T0 + 1800)["running"]]
        self.assertEqual(ordered[0], "ses_slow")

    def test_running_reference_spans_the_whole_window(self):
        # With the wide window the last hour holds only c6 (ses_a), and the sol × mid baseline
        # is the median of c2 and c6's per-call rates across the whole window: 25.0.
        rows = {r["session_id"]: r for r in self.report(running=True)["running"]}
        self.assertEqual([r["session_id"] for r in self.report(running=True)["running"]], ["ses_a"])
        self.assertAlmostEqual(rows["ses_a"]["tokens_per_second"], 30.0)
        self.assertAlmostEqual(rows["ses_a"]["reference_tokens_per_second"], 25.0)
        self.assertEqual(rows["ses_a"]["flag"], "ok")

    def test_running_labels_each_session_by_the_reports_one_program_rule(self):
        """Leg 3's point 6, ruled in [ap:XIQ2GU]: the running table names a session's program as every other table
        of the report does (usage_db_report.row_program, Meta's program_of_row): its launch stamp's program first, then
        a real root; a session with neither keeps its own root (here none: "unknown")."""
        upsert_session(self.db, {"id": "ses_fast", "backend": "opencode", "seat_role": "implementer",
                                 "program_root": "Manager-Session-341", "stamp_program": "[ap:STAMP1]"})
        self.db.commit()
        rows = {r["session_id"]: r for r in self.report(running=True, until=T0 + 1800)["running"]}
        self.assertEqual(rows["ses_fast"]["program"], "[ap:STAMP1]")
        self.assertEqual(rows["ses_a"]["program"], "[ap:TEST]")
        self.assertEqual(rows["ses_b"]["program"], "unknown")

    def test_running_excludes_sessions_without_a_call_in_the_last_hour(self):
        upsert_call(self.db, call("old", "ses_old", timestamp=T0 - 7200,
                                  streamed_duration_ms=10_000, first_output_ms=1_000))
        self.db.commit()
        running = self.report(running=True, until=T0 + 1800)["running"]
        self.assertNotIn("ses_old", {r["session_id"] for r in running})

    def test_render_speed_sections(self):
        text = render_speed(self.report(by_hour=True, running=True, until=T0 + 1800))
        self.assertIn("## Tokens a second by model and context band", text)
        self.assertIn("## Tokens a second by Eastern-time block", text)
        self.assertIn("## Running seats, last hour", text)
        self.assertIn("slow_today", text)

    def test_cli_speed_json(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = oc_usage_db.main(["speed", "--db", str(self.path),
                                     "--since", "2026-11-14T03:00:00+00:00",
                                     "--until", "2026-11-14T15:30:00+00:00",
                                     "--by-hour", "--running", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["schema"], "usage-db-speed/1")
        self.assertEqual(payload["totals"]["calls"], 9)
        self.assertEqual(payload["totals"]["no_timing_calls"], 2)
        self.assertTrue(payload["by_hour"])
        self.assertTrue(payload["running"])


if __name__ == "__main__":
    unittest.main()
