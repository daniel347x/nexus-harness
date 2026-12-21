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
        self.computed, self.inventories, self.closed, self.fail, self.t_end = [], 0, 0, False, 1_000 * MIN

    def Inventory(self):
        outer = self

        class Inventory:
            def get(self, sid):
                return {"sid": sid} if sid == "cc-x" else None

            def close(self):
                outer.closed += 1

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
    assert reader.closed == 2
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
    source = Path(pane_telemetry.__file__).read_text(encoding="utf-8")
    assert "mark_live" not in source, "no live marker is derived here"
    assert ".con" not in source, "Inventory exposes .close() over .room, never removed .con"


def test_real_oc_telemetry_inventory_closes_room_without_attribute_error(tmp_path, monkeypatch):
    """WO-7: pane_telemetry.program and .sessions close a real oc_telemetry.Inventory cleanly."""
    import json
    import engine.room
    from engine.purge import schema as purge_schema
    from engine.state import schema as state_schema
    from engine.store import Store, default_path
    import oc_telemetry

    monkeypatch.setattr(engine.room, "_read_opencode_active", lambda: None)
    monkeypatch.setattr(
        engine.room,
        "_read_opencode_live_state",
        lambda _sid, **_kw: {"idle_since": None, "tokens": None, "live_context": None, "last_turn_outcome": None},
    )

    transcript = tmp_path / "claude.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "uuid": "u-1", "timestamp": "2026-12-15T10:00:00.000Z",
                    "message": {"role": "user", "content": "hi"}}) + "\n"
        + json.dumps({"type": "assistant", "uuid": "a-1", "timestamp": "2026-12-15T10:00:01.000Z",
                      "message": {"id": "msg_1", "model": "claude-sonnet-4-6",
                                  "usage": {"input_tokens": 10, "output_tokens": 5},
                                  "content": [{"type": "text", "text": "hello"}]}}) + "\n",
        encoding="utf-8",
    )
    sid = "cc-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    with Store.open(default_path(), create=True) as store:
        state_schema.ensure(store)
        purge_schema.ensure(store)  # Room.session reads Room.purge ([ap:40QKKD] rev 4 §2.2).
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs (id, title, lifecycle) VALUES ('[ap:TELE01]', 'Telemetry', 'open')")
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, program, "
                "transcript_path, engine_session_id, started_at, live_state) "
                "VALUES (?, 'claude', 'worker', 0, 0, 0, '[ap:TELE01]', ?, ?, 1800000000.0, 'running')",
                (sid, str(transcript), sid[3:]),
            )

    created = []
    real_inventory_cls = oc_telemetry.Inventory

    def tracking_inventory(*args, **kwargs):
        inv = real_inventory_cls(*args, **kwargs)
        created.append(inv)
        return inv

    monkeypatch.setattr(oc_telemetry, "Inventory", tracking_inventory)

    prog_answer = pane_telemetry.program("TELE01", clock=lambda: 1800000100.0)
    assert prog_answer["status"] == "complete"
    assert prog_answer["program"] == "[ap:TELE01]"
    assert prog_answer["backend"] == "telemetry"
    assert len(created) == 1
    assert not hasattr(created[0], "con")
    assert created[0].room is None

    sess_answer = pane_telemetry.sessions([sid], clock=lambda: 1800000101.0)
    assert sess_answer["status"] == "complete"
    assert sess_answer["program"] is None
    assert sess_answer["backend"] == "telemetry"
    assert len(created) == 2
    assert not hasattr(created[1], "con")
    assert created[1].room is None
