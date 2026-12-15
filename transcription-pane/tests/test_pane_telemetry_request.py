"""Telemetry is computed at the request: one ledger read per request, no child, no worker, no memo.

The CLI's own pane computation is a test-named double of the one reader; nothing opens a live ledger, host store or
socket.
"""
import scratch_settings  # noqa: F401
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import pane_telemetry

MIN = 60_000


def entry(sid, t_end):
    return {"sid": sid, "backend": "claude", "role": "CONDUCTOR", "roleSource": "listed", "phases": False, "unit": None,
            "lastT": t_end, "segments": [{"key": sid + "#0", "segment": 0, "kind": "fresh", "label": "fresh", "tStart": 1,
                                          "tEnd": t_end, "full": "context 35.6 → 522 KT · 126 min", "live": False,
                                          "short": "short", "shortDone": "short"}]}


class Telemetry:
    """The one reader's pane functions, doubled: one inventory per request, the program's and each session's entry.

    It deliberately has no ``mark_live``: the App must carry the reader's recorded entries through untouched."""


    def __init__(self):
        self.computed, self.inventories, self.fail, self.t_end = [], 0, False, 1_000 * MIN

    def Inventory(self):
        outer = self

        class Inventory:
            con = None

            def get(self, sid):
                return {"sid": sid} if sid == "cc-x" else None

        self.inventories += 1
        return Inventory()

    def pane_program(self, inv, prog, use_cache, memo):
        assert use_cache is True and memo == {}
        self.computed.append(prog)
        if self.fail:
            raise RuntimeError("database is locked")
        return {"sessions": {"cc-a": entry("cc-a", self.t_end)}, "rollup": {"segments": 0}, "problems": []}

    def pane_session(self, inv, sid, use_cache=True):
        self.computed.append(sid)
        if self.fail:
            raise RuntimeError("database is locked")
        return entry(sid, self.t_end) if inv.get(sid) else None


@pytest.fixture
def reader(monkeypatch):
    reader = Telemetry()
    monkeypatch.setattr(pane_telemetry, "_telemetry", lambda: reader)
    return reader


def test_a_program_is_read_and_computed_at_every_request_never_kept(reader):
    now = [1_000 * 60.0 + 30]
    answer = pane_telemetry.program("PROGAA", clock=lambda: now[0])
    assert (answer["status"], answer["program"], answer["backend"]) == ("complete", "[ap:PROGAA]", "telemetry")
    assert isinstance(answer["computedAt"], float) and answer["rollup"] == {"segments": 0}
    assert reader.computed == ["[ap:PROGAA]"] and reader.inventories == 1
    assert answer["sessions"]["cc-a"] == entry("cc-a", reader.t_end), "the reader's recorded entry, untouched"
    now[0] += 20 * 60
    again = pane_telemetry.program("PROGAA", clock=lambda: now[0])
    assert reader.computed == ["[ap:PROGAA]"] * 2, "no kept answer: every request reads the ledger again"
    assert reader.inventories == 2
    assert again["sessions"] == answer["sessions"], "no state is reclassified from timestamps and this clock"


def test_sessions_outside_a_program_answer_only_known_ids_and_name_one_problem_each(reader, monkeypatch):
    real = reader.pane_session

    def boom(inv, sid, use_cache=True):
        if sid == "cc-boom":
            raise RuntimeError("database is locked")
        return real(inv, sid, use_cache)

    monkeypatch.setattr(reader, "pane_session", boom)
    answer = pane_telemetry.sessions(["cc-unknown", "cc-x", "cc-boom"])
    assert answer["status"] == "complete" and answer["program"] is None
    assert list(answer["sessions"]) == ["cc-x"]
    assert answer["problems"] == [{"sid": "cc-boom", "error": "database is locked"}]
    assert answer["sessions"]["cc-x"] == entry("cc-x", reader.t_end)


def test_a_failed_ledger_read_is_a_typed_503_naming_the_failure(reader):
    reader.fail = True
    for call in (lambda: pane_telemetry.program("PROGAA"), lambda: pane_telemetry.sessions(["cc-x"])):
        with pytest.raises(Exception) as error:
            call()
        assert getattr(error.value, "code", None) == 503
        assert "telemetry" in str(error.value)


def test_a_missing_reader_is_the_same_typed_503(monkeypatch):
    def missing():
        raise pane_telemetry.ReaderError(503, "telemetry_unavailable", "the telemetry ledger reader is unavailable")

    monkeypatch.setattr(pane_telemetry, "_telemetry", missing)
    with pytest.raises(pane_telemetry.ReaderError) as error:
        pane_telemetry.program("PROGAA")
    assert error.value.code == 503


def test_the_request_path_owns_no_child_worker_or_memo():
    """The deleted design's names never come back: one request, one read, no child and no kept state."""
    for name in ("PaneTelemetry", "RUN_SECONDS", "DEMAND_SECONDS", "CHILD_SECONDS", "subprocess", "threading", "OC_SH"):
        assert not hasattr(pane_telemetry, name), name
    assert "mark_live" not in Path(pane_telemetry.__file__).read_text(), "no live marker is derived here"
