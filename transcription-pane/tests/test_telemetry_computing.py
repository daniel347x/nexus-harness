"""The telemetry request never waits for a cold or refreshing computation."""
import scratch_settings  # noqa: F401
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from pane_telemetry import PaneTelemetry


def test_cold_program_answers_computing_at_once():
    pending = []
    pane = PaneTelemetry(start=pending.append)
    before = time.perf_counter()
    answer = pane.program("PROGAA")
    elapsed = time.perf_counter() - before
    assert elapsed <= 0.100
    assert answer["status"] == "computing"
    assert answer["sessions"] == {}
    assert len(pending) == 1


def test_last_memo_answers_at_once_while_a_refresh_is_pending():
    pending = []
    pane = PaneTelemetry(clock=lambda: 1_000.0, start=pending.append)
    stored = {"computedAt": 900.0, "rollup": {"segments": 1}, "problems": [],
              "sessions": {"cc-a": {"sid": "cc-a", "lastT": 990_000,
                                    "segments": [{"shortDone": "finished", "shortLive": "so far"}]}}}
    pane.memo[("p", "[ap:PROGAA]")] = (["old signature"], stored)
    before = time.perf_counter()
    answer = pane.program("PROGAA")
    elapsed = time.perf_counter() - before
    assert elapsed <= 0.100
    assert answer["status"] == "complete"
    assert answer["computedAt"] == 900.0
    assert answer["sessions"]["cc-a"]["segments"][0]["short"] == "so far"
    assert "live" not in stored["sessions"]["cc-a"]["segments"][0]
    assert len(pending) == 1


def test_cold_session_group_answers_computing_at_once():
    pane = PaneTelemetry(start=lambda work: None)
    ids = [f"ses_{n:08d}" for n in range(40)]
    before = time.perf_counter()
    answer = pane.sessions(ids)
    elapsed = time.perf_counter() - before
    assert elapsed <= 0.100
    assert answer["status"] == "computing"
    assert answer["computing"] == ids
