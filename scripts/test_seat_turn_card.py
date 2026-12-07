"""P3 W1.1: stored card reads, currency and writer age; all stores and hosts are fixtures."""
import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import seat_turn as st
import session_card as sc
from engine.meta import index
from engine.store import Store

CC = "cc-11111111-1111-4111-8111-111111111111"
AGY = "agy-22222222-2222-4222-8222-222222222222"
OC = "ses_fixture"


def fixture_card(sid=OC, runtime="opencode", version=7):
    return sc.card(id=sid, runtime=runtime, native_id=sid, version=version,
                   process={"state": "none" if runtime == "opencode" else "alive", "ready": True},
                   turn={"state": "idle"}, episode={"state": "closed", "input": "input", "outcome": "succeeded"},
                   work={"coverage": "complete", "running": 0, "wake": "none", "native_idle": True},
                   schedule={"coverage": "complete"},
                   store={"kind": {"opencode": "engine", "claude": "host_claude", "neon": "host_neon"}[runtime],
                          "identity": "fixture"})


def engine_row(card=None, at=None):
    with Store.open() as store:
        index.ensure(store)
        with store.write("meta") as tx:
            index.put_sessions(tx, [{"id": OC, "backend": "opencode", "facts": {"card1": card or fixture_card()}}])
            index.set_cursor(tx, "opencode", 1, now=time.time() if at is None else at)


class Host:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def call(self, method, **params):
        self.calls.append((method, params))
        assert method != "state" and params.get("operation") != "state"
        return copy.deepcopy(self.answer)


def test_claude_passes_the_flat_row_unchanged(monkeypatch):
    row = {"id": CC, "card1": fixture_card(CC, "claude"), "version": 8, "record_rowid": 3,
           "session_rowid": 3, "resident": 1, "settled_at": None, "writer": {"tick_age_ms": 12, "stalled": False}}
    host = Host({"row": row, "store": "catalog"})
    monkeypatch.setattr(st, "_host_client", lambda: host, raising=False)
    observed = []
    real = sc.from_claude_row
    def spy(given, *, store_identity):
        observed.append((given, store_identity))
        return real(given, store_identity=store_identity)
    monkeypatch.setattr(sc, "from_claude_row", spy)
    got = st.card(CC)
    assert observed == [(row, "catalog")]
    assert host.calls == [("session", {"id": CC, "fields": "card"})]
    assert got["version"] == 8 and got["writer"]["tick_age_ms"] == 12
    assert got["store"] == {"kind": "host_claude", "identity": "catalog"} and sc.phase(got) == "done"


@pytest.mark.parametrize("age,phase", [(5, "done"), (10001, "unknown")])
def test_neon_reads_stored_card_and_keeps_writer_age(monkeypatch, age, phase):
    host = Host({"card": {"execution_id": AGY, "card1": fixture_card(AGY, "neon")},
                 "version": 8, "card_version": 8, "store": "neon", "writer": {"tick_age_ms": age}})
    monkeypatch.setattr(st, "_host_client", lambda: host, raising=False)
    got = st.card(AGY)
    assert host.calls == [("antigravity", {"operation": "card", "execution_id": AGY})]
    assert got["writer"]["tick_age_ms"] == age and sc.phase(got) == phase


@pytest.mark.parametrize("pending,card_version", [(False, 6), (True, None)])
def test_stale_reader_rows_project_unknown(monkeypatch, pending, card_version):
    host = Host({"card": {"execution_id": AGY, "card1": fixture_card(AGY, "neon")},
                 "version": 8, "card_version": card_version, "card_pending": pending,
                 "store": "neon", "writer": {"tick_age_ms": 1}})
    monkeypatch.setattr(st, "_host_client", lambda: host, raising=False)
    got = st.card(AGY)
    assert got["writer"]["behind"] and sc.phase(got) == "unknown"
    # Exercise Claude staleness through st.card on H2.1-wire's real flat Catalog row.
    stale = {"id": CC, "card1": fixture_card(CC, "claude"), "version": 8,
             "record_rowid": 2, "session_rowid": 3, "resident": 1, "settled_at": None,
             "writer": {"tick_age_ms": 1, "stalled": False}}
    claude_host = Host({"row": stale, "store": "catalog"})
    monkeypatch.setattr(st, "_host_client", lambda: claude_host, raising=False)
    claude_got = st.card(CC)
    assert claude_got["writer"]["behind"] and sc.phase(claude_got) == "unknown"


def test_opencode_stored_read_never_observes_live(monkeypatch):
    engine_row()
    monkeypatch.setattr(st, "_fresh_opencode", lambda *_: pytest.fail("A fresh indexed card must not observe"),
                        raising=False)
    got = st.card(OC)
    assert sc.phase(got) == "done" and got["store"]["identity"]


def test_stalled_engine_card_can_be_read_without_refresh(monkeypatch):
    engine_row(at=time.time() - 40)
    monkeypatch.setattr(st, "_fresh_opencode", lambda *_: pytest.fail("Refresh was disabled"), raising=False)
    got = st.card(OC, fresh_if_stale=False)
    assert got["writer"]["tick_age_ms"] >= 39000 and sc.phase(got) == "unknown"


def test_one_fresh_opencode_observation_shared_within_a_process(monkeypatch):
    engine_row(at=time.time() - 40)
    calls = []
    gate = threading.Event()
    def fresh(sid):
        calls.append(sid)
        gate.wait(1)
        return fixture_card(sid)
    monkeypatch.setattr(st, "_fresh_opencode", fresh, raising=False)
    monkeypatch.setattr(st, "_fresh_cards", {}, raising=False)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(st.card, OC) for _ in range(4)]
        gate.set()
        got = [job.result() for job in jobs]
    assert calls == [OC] and all(sc.phase(c) == "done" for c in got)
    assert st.card(OC)["id"] == got[0]["id"]
    got[0]["labels"]["test"] = True
    assert "test" not in st.card(OC)["labels"]
    with Store.reader() as reader:
        assert index.session(reader, OC)["facts"]["card1"]["version"] == 7


def test_unindexed_fresh_card_names_the_gap(monkeypatch):
    monkeypatch.setattr(st, "_fresh_opencode", lambda sid: fixture_card(sid), raising=False)
    monkeypatch.setattr(st, "_fresh_cards", {}, raising=False)
    got = st.card("ses_unindexed")
    assert "not_indexed" in got["unknown"] and got["id"] == "ses_unindexed"


@pytest.mark.parametrize("history", [None, {"at": 12.0, "decider": sc.decider("history", "trim:fixture")}])
def test_404_is_forgotten_with_its_recorded_decider(monkeypatch, history):
    from engine.meta.feeds import ServerOpenCode
    from oc_client import OpenCodeError
    def absent(self, sid):
        raise OpenCodeError(404, "missing", "No such fixture session")
    monkeypatch.setattr(ServerOpenCode, "card", absent, raising=False)
    monkeypatch.setattr(st, "_history_prune", lambda sid: history, raising=False)
    monkeypatch.setattr(st, "_fresh_cards", {}, raising=False)
    got = st.card("ses_missing")
    assert sc.phase(got) == "gone"
    assert got["forgotten"]["decider"]["kind"] == ("history" if history else "unknown")


def test_host_gap_is_an_unknown_card(monkeypatch):
    def offline():
        raise OSError("Fixture host is offline")
    monkeypatch.setattr(st, "_host_client", offline, raising=False)
    assert sc.phase(st.card(CC)) == "unknown"


def test_claude_real_catalog_flat_row_and_core_page_writer_round_trip(tmp_path, monkeypatch):
    """Real H2.1-wire Catalog CARD_FORMAT 3 flat row + real CorePage writer -> seat_turn.card -> done/unknown."""
    import copy as _copy
    import os
    from claude_headless import reader
    from claude_headless.host import Host as RealHost
    from test_card_writer import BASE
    from test_claude_catalog_v1 import auth, builder

    real_host = RealHost(tmp_path / "state", tmp_path / "card.sock", launch_builder=builder, auth_check=auth)
    page = reader.CorePage()
    try:
        rec = {**_copy.deepcopy(BASE), "native_uuid": CC[3:], "owner": "gone", "state": "exited"}
        real_host.store.put("sessions", CC[3:], rec)
        ans = real_host.catalog.answer("session", {"id": CC, "fields": "card"})
        page.write(tick_mono_ns=1_000_000_000, tick_wall_ms=1000)
        fresh = {**_copy.deepcopy(ans), "row": {**ans["row"], "writer": page.writer("host_claude", now_ns=1_005_000_000)}}
        monkeypatch.setattr(st, "_host_client", lambda: Host(fresh), raising=False)
        got = st.card(CC)
        assert sc.phase(got) == "done" and got["writer"]["tick_age_ms"] == 5.0 and not got["writer"]["stalled"]
        stalled = {**_copy.deepcopy(ans), "row": {**ans["row"], "writer": page.writer("host_claude", now_ns=12_000_000_000)}}
        monkeypatch.setattr(st, "_host_client", lambda: Host(stalled), raising=False)
        got_stalled = st.card(CC)
        assert sc.phase(got_stalled) == "unknown" and got_stalled["writer"]["stalled"]
    finally:
        page.close()
        real_host.store.db.close()
        os.close(real_host.host_lock)
