"""Pane memo and batch-entry regressions, migrated under the rev 2.4 grant [ap:AX9VRB]."""
import scratch_settings  # noqa: F401
from collections import OrderedDict
import io
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import oc_telemetry as T
from pane_telemetry import PaneTelemetry

MIN = 60_000
PROGRAM = ("p", "[ap:PROGAA]")


def entry(sid, t_end):
    return {"sid": sid, "backend": "claude", "role": "CONDUCTOR", "roleSource": "listed", "phases": False, "unit": None,
            "lastT": t_end, "segments": [{"key": sid + "#0", "segment": 0, "kind": "fresh", "label": "fresh", "tStart": 1,
                                          "tEnd": t_end, "full": "context 35.6 → 522 KT · 126 min", "live": False}]}


class BatchSources:
    """Fixture sources behind the CLI batch entry, never injected into the App."""
    def __init__(self):
        self.sig = {"[ap:PROGAA]": ("a",)}
        self.known = {"cc-x"}
        self.computed, self.events, self.inventories = [], [], 0
        self.fail, self.t_end = False, 1_000 * MIN

    def inventory(self):
        self.inventories += 1
        return type("Inventory", (), {"con": None, "get": lambda inv, sid: (
            {"sid": sid} if sid in self.known else None)})()

    def program_signature(self, inv, prog):
        return self.sig.get(prog)

    def probe(self, inv, session):
        return "probe", self.sig.get(session["sid"])

    def program(self, inv, prog, use_cache, memo):
        self.computed.append(prog)
        self.events.append("compute")
        if self.fail:
            raise RuntimeError("database is locked")
        return {"sessions": {"cc-a": entry("cc-a", self.t_end)}, "rollup": {"segments": 0}, "problems": []}

    def session(self, inv, sid, use_cache=True):
        if inv.get(sid) is None:
            return None
        self.computed.append(sid)
        self.events.append("compute")
        return entry(sid, self.t_end)

    def sweep(self):
        self.events.append("sweep")


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_TELEMETRY_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")


@pytest.fixture
def sources(monkeypatch):
    sources = BatchSources()
    for name, value in (("Inventory", sources.inventory), ("program_signature", sources.program_signature),
                        ("probe", sources.probe), ("pane_program", sources.program),
                        ("pane_session", sources.session), ("cache_sweep", sources.sweep)):
        monkeypatch.setattr(T, name, value)
    return sources


def batch(pane, keys):
    """Exercise the CLI's stdin/stdout seam, then publish exactly its completed JSON lines."""
    requests = [{"key": key, "signature": pane.memo[key][0] if key in pane.memo else None} for key in keys]
    output = io.StringIO()
    with patch.object(sys, "stdin", io.StringIO(json.dumps({"requests": requests}))), patch.object(sys, "stdout", output):
        assert T.main(["--pane-batch", "--json"]) == 0
    pending = OrderedDict((key, None) for key in keys)
    for line in output.getvalue().splitlines():
        pane._accept(line, pending)
    assert not pending
    return output.getvalue()


def test_a_program_is_recomputed_only_when_a_probe_moved_and_live_is_decided_on_every_answer(sources):
    now = [1_000 * 60.0 + 30]
    pane = PaneTelemetry(clock=lambda: now[0], start=lambda work: None)
    assert pane.program("PROGAA")["status"] == "computing"
    batch(pane, [PROGRAM])
    first = pane.program("PROGAA")
    assert (first["status"], first["program"], sources.computed) == ("complete", "[ap:PROGAA]", ["[ap:PROGAA]"])
    assert first["sessions"]["cc-a"]["segments"][0]["live"]
    now[0] += 20 * 60
    batch(pane, [PROGRAM])
    again = pane.program("PROGAA")
    assert sources.computed == ["[ap:PROGAA]"]
    assert again["computedAt"] == first["computedAt"]
    assert not again["sessions"]["cc-a"]["segments"][0]["live"]
    sources.sig["[ap:PROGAA]"] = ("b",)
    batch(pane, [PROGRAM])
    assert sources.computed == ["[ap:PROGAA]"] * 2


def test_a_failure_marks_the_old_memo_and_recovery_replaces_it(sources):
    pane = PaneTelemetry(start=lambda work: None)
    sources.fail = True
    batch(pane, [PROGRAM])
    cold = pane.program("PROGAA")
    assert (cold["status"], cold["sessions"]) == ("computing", {})
    assert cold["failure"]["error"] == "database is locked"
    sources.fail = False
    batch(pane, [PROGRAM])
    first = pane.program("PROGAA")
    assert first["status"] == "complete"
    sources.sig["[ap:PROGAA]"] = ("changed",)
    sources.fail = True
    batch(pane, [PROGRAM])
    failed = pane.program("PROGAA")
    assert failed["sessions"] == first["sessions"]
    assert failed["computedAt"] == first["computedAt"]
    assert failed["failure"]["error"] == "database is locked"
    sources.fail = False
    batch(pane, [PROGRAM])
    assert "failure" not in pane.program("PROGAA")
    assert len(sources.computed) == 4


def test_the_batch_collects_after_answers_without_invalidating_a_hot_memo(sources):
    pane = PaneTelemetry(start=lambda work: None)
    batch(pane, [PROGRAM])
    assert sources.events == ["compute", "sweep"]
    first = pane.program("PROGAA")
    batch(pane, [PROGRAM])
    assert sources.events == ["compute", "sweep", "sweep"]
    assert pane.program("PROGAA")["computedAt"] == first["computedAt"]


def test_a_housekeeping_failure_cannot_discard_the_batch_answers(sources, monkeypatch):
    def broken():
        raise AttributeError("bad optional source metadata")

    monkeypatch.setattr(T, "cache_sweep", broken)
    pane = PaneTelemetry(start=lambda work: None)
    batch(pane, [PROGRAM])
    assert pane.program("PROGAA")["status"] == "complete"
    sources.sig["[ap:PROGAA]"] = ("changed",)
    batch(pane, [PROGRAM])
    assert pane.program("PROGAA")["status"] == "complete"
    assert sources.computed == ["[ap:PROGAA]"] * 2


def test_a_slow_computation_answers_computing_and_demand_is_deduplicated(sources):
    pending = []
    pane = PaneTelemetry(start=pending.append)
    assert pane.program("PROGAA")["status"] == "computing"
    assert pane.program("PROGAA")["status"] == "computing"
    assert len(pending) == 1
    assert list(pane.requested) == [PROGRAM]
    assert sources.computed == [], "requests never compute or probe"
    batch(pane, [PROGRAM])
    assert pane.program("PROGAA")["status"] == "complete"
    assert sources.computed == ["[ap:PROGAA]"]


def test_sessions_outside_a_program_reuse_their_groups_source_signature(sources):
    pane = PaneTelemetry(clock=lambda: 1_000 * 60.0 + 30, start=lambda work: None)
    ids = ["cc-unknown", "cc-x"]
    key = ("s", tuple(ids))
    assert pane.sessions(ids)["status"] == "computing"
    batch(pane, [key])
    answer = pane.sessions(ids)
    assert (answer["status"], list(answer["sessions"]), answer["computing"]) == ("complete", ["cc-x"], [])
    batch(pane, [key])
    assert sources.computed == ["cc-x"]
    sources.sig["cc-x"] = ("moved",)
    batch(pane, [key])
    assert sources.computed == ["cc-x", "cc-x"]


def test_one_inventory_is_read_per_batch_and_none_is_read_by_requests(sources):
    pane = PaneTelemetry(start=lambda work: None)
    pane.program("PROGAA")
    pane.sessions(["cc-x"])
    assert sources.inventories == 0
    keys = [PROGRAM, ("s", ("cc-x",))]
    batch(pane, keys)
    assert sources.inventories == 1
    pane.program("PROGAA")
    assert sources.inventories == 1
    batch(pane, keys)
    assert sources.inventories == 2


def test_fork_numbers_reach_the_pane_without_copied_prepass_or_extra_runs(monkeypatch):
    sid = "cc-fork"
    session = {"sid": sid, "backend": "claude", "kind": "fork", "title": "PROMPT AUTHOR", "seat_role": "PROMPT AUTHOR",
               "created": 200 * MIN}
    steps = [{"i": 0, "k": "user", "t": 65 * MIN, "text": "base prompt"},
             {"i": 1, "k": "assistant", "t": 66 * MIN, "occ": 38_010},
             {"i": 2, "k": "user", "t": 200 * MIN, "text": f"You are a FORK (session {sid}) of cc-base"},
             {"i": 3, "k": "assistant", "t": 200 * MIN + 1000, "occ": 336_499},
             {"i": 4, "k": "assistant", "t": 211 * MIN, "occ": 621_558}]

    class Inventory:
        con = None

        def get(self, exact):
            return session if exact == sid else None

    monkeypatch.setattr(T, "Inventory", Inventory)
    monkeypatch.setattr(T, "probe", lambda *args, **kwargs: (1, 1000))
    monkeypatch.setattr(T, "load_steps", lambda *args, **kwargs: (steps, "cached"))
    monkeypatch.setattr(T, "cache_sweep", lambda: None)
    pane = PaneTelemetry(clock=lambda: 250 * 60, start=lambda work: None)
    batch(pane, [("s", (sid,))])
    first = pane.sessions([sid])
    batch(pane, [("s", (sid,))])
    again = pane.sessions([sid])
    assert first["status"] == "complete"
    assert not first["problems"]
    segment, = first["sessions"][sid]["segments"]
    assert segment["short"] == "context 336 → 622 KT · 11 min"
    assert (segment["tStart"], segment["startTokens"], segment["endTokens"]) == (200 * MIN, 336_499, 621_558)
    assert not segment["live"]
    assert again["sessions"] == first["sessions"]
