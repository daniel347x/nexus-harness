"""Lifecycle L4 App surface proofs for LOCKED spec [ap:40QKKD] rev 3 (replacing retired park/flag stream 3).

The App reads lifecycle facts only through Room: running views read ``Room.running_sessions``,
the stopped view reads ``Room.stopped_sessions`` (``GET /api/sessions/stopped``), and capabilities
follow ``live_state``, ``ended_by_act`` and ``purge_state`` (§2.2, §4.3, §5.1, §6.2, §8.2).

``conftest._private_engine_store`` points OC_ENGINE_DIR at this test's tmp_path; nothing reads a live store.
"""
from __future__ import annotations

import importlib
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scratch_settings  # noqa: E402,F401  (a scratch Library before any pane import)

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))  # the App imports its V2 reader as the top-level package manager-v2


def _row(sid: str, *, engine: str = "claude", live_state: str = "running",
         stop_act_generation: int | None = None, ended_by_act: bool = False,
         purge_state: str | None = None, process: str = "gone", role: str = "manager",
         seat: str | None = None, seat_number: int | None = None, holds_seat: bool = False) -> dict:
    return {"id": sid, "engine": engine, "role": role, "live_state": live_state,
            "last_activity_at": 5.0, "stop_act_generation": stop_act_generation,
            "ended_by_act": ended_by_act, "purge_state": purge_state,
            "process": process, "generation": 2, "label": sid,
            "seat": seat, "seat_number": seat_number, "holds_seat": holds_seat}


def test_session_meta_projects_live_state_cause_and_purge_without_retired_park_fields():
    """§2.2 / DECISION [ap:4RDVUA]: session_meta projects live_state, ended_by_act, purge_state and omits retired keys."""
    reader = importlib.import_module("manager-v2.reader")
    stopped = reader.session_meta(_row("s-stop", live_state="stopped", stop_act_generation=2, ended_by_act=True))
    purged = reader.session_meta(_row("s-purged", live_state="stopped", stop_act_generation=2, ended_by_act=True, purge_state="purged"))
    live = reader.session_meta(_row("s-live", live_state="running", process="alive"))
    assert (stopped["state"], stopped["live_state"], stopped["ended_by_act"], stopped["purge_state"]) == ("closed", "stopped", True, None)
    assert (purged["state"], purged["live_state"], purged["purge_state"]) == ("closed", "stopped", "purged")
    assert (live["state"], live["live_state"], live["ended_by_act"]) == ("open", "running", False)
    for meta in (stopped, purged, live):
        for retired in ("close_requested_at", "parked_reason", "parked_at"):
            assert retired not in meta


def test_claude_live_capabilities_follow_live_state_ended_by_act_and_purge():
    """§2.2 / §4.3 / §6.2 / §8.2: controls/nativeInput require running+alive+!ended_by_act; reconnect allows any non-purged gone Manager."""
    from claude_live import ClaudeFacade

    def caps(**kw):
        return ClaudeFacade._capabilities({**_row("s", **kw), "role": "Manager"})

    stopped_gone = caps(live_state="stopped", stop_act_generation=2, ended_by_act=True, process="gone")
    assert stopped_gone["reconnect"] is True and stopped_gone["nativeInput"] is False
    stopped_alive = caps(live_state="stopped", stop_act_generation=2, ended_by_act=True, process="alive")
    assert stopped_alive["controls"] is False and stopped_alive["nativeInput"] is False and stopped_alive["reconnect"] is False
    draining = caps(live_state="running", stop_act_generation=2, ended_by_act=True, process="alive")
    assert draining["controls"] is False and draining["nativeInput"] is False and draining["reconnect"] is False
    crashed_gone = caps(live_state="stopped", stop_act_generation=None, ended_by_act=False, process="gone")
    assert crashed_gone["reconnect"] is True
    purged = caps(live_state="stopped", stop_act_generation=2, ended_by_act=True, purge_state="purged", process="gone")
    assert purged["reconnect"] is False and purged["controls"] is False
    live = caps(live_state="running", process="alive")
    assert live["controls"] is True and live["nativeInput"] is True


def test_standing_agents_readings_follow_live_state_ended_by_act_stood_down_and_purge():
    """§2.2 / §5.1 / §9 P11: _role_reading uses Room.stood_down, ended_by_act, live_state and purge_state."""
    import standing_agents

    class _Room:
        def __init__(self, session, *, stood_down: bool = False):
            self._session = session
            self._stood_down = stood_down

        def seat(self, name):
            return {"ok": True, "data": {"status": "held", "holder": "ses_h", "seat_number": 7}}

        def session(self, sid):
            return {"ok": True, "data": self._session}

        def stood_down(self, row, tx=None):
            return self._stood_down

    waking = standing_agents._role_reading(
        _Room(_row("ses_h", engine="antigravity", live_state="stopped", stop_act_generation=2, ended_by_act=True, role="standing")),
        "inbox",
    )
    assert waking["status"] == "stopped" and "wake" in (waking["reason"] or "").lower()
    stood = standing_agents._role_reading(
        _Room(_row("ses_h", engine="antigravity", live_state="stopped", stop_act_generation=2, ended_by_act=True, role="standing"),
              stood_down=True),
        "inbox",
    )
    assert stood["status"] == "stopped" and "stood down" in (stood["reason"] or "").lower()
    live = standing_agents._role_reading(
        _Room(_row("ses_h", engine="antigravity", live_state="running", process="alive", role="standing")),
        "inbox",
    )
    assert live["status"] == "covering"


@pytest.fixture
def app():
    import server

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.daemon_threads = True
    httpd.antigravity_processes = lambda: []
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield httpd, f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(5)
        httpd.server_close()


def _store_rows() -> None:
    from engine.purge import schema as purge_schema
    from engine.state import schema as state_schema
    from engine.store import Store, default_path

    with Store.open(default_path(), create=True) as store:
        state_schema.ensure(store)
        purge_schema.ensure(store)
        with store.write("state") as tx:
            for sid, engine, gen, live_state, sag, act_at in (
                ("agy-stop", "antigravity", 1, "stopped", 1, 10.0),
                ("cc-stop", "claude", 3, "stopped", 3, 20.0),
                ("ses-stop", "opencode", None, "stopped", None, 30.0),
                ("ses-live", "opencode", None, "running", None, 40.0),
            ):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, generation, "
                    "live_state, last_activity_at, stop_act_generation) "
                    "VALUES (?, ?, 'worker', 0, 0, 0, ?, ?, ?, ?)",
                    (sid, engine, gen, live_state, act_at, sag),
                )


def _get(base: str, path: str) -> dict:
    with urllib.request.urlopen(base + path) as response:
        return json.loads(response.read().decode("utf-8"))


def test_stopped_view_reads_room_stopped_sessions_and_removes_parked_route(app):
    """§1.3 / §2.2 / DECISION [ap:4RDVUA]: GET /api/sessions/stopped drains Room.stopped_sessions; /api/sessions/parked is 404."""
    _store_rows()
    _httpd, base = app
    all_stopped = _get(base, "/api/sessions/stopped")
    assert all_stopped["schemaVersion"] == 1 and all_stopped["engine"] is None
    assert [r["id"] for r in all_stopped["sessions"]] == ["agy-stop", "cc-stop", "ses-stop"]
    assert all_stopped["count"] == 3
    for row in all_stopped["sessions"]:
        assert row["live_state"] == "stopped" and "closed" not in row and "parked_reason" not in row
    agy_only = _get(base, "/api/sessions/stopped?engine=antigravity")
    assert agy_only["engine"] == "antigravity" and [r["id"] for r in agy_only["sessions"]] == ["agy-stop"]
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(base, "/api/sessions/stopped?engine=bogus")
    assert exc.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as exc_old:
        _get(base, "/api/sessions/parked")
    assert exc_old.value.code == 404


def test_open_claude_view_reads_running_sessions_only(app):
    """§2.2 / §8.2: /api/claude/open-sessions reads Room.running_sessions(engine='claude')."""
    _store_rows()
    _httpd, base = app
    rows = _get(base, "/api/claude/open-sessions")["sessions"]
    assert [r["id"] for r in rows] == []
    from engine.store import Store, default_path

    with Store.open(default_path()) as store:
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'running' WHERE id = 'cc-stop'")
    rows = _get(base, "/api/claude/open-sessions")["sessions"]
    assert [(r["id"], r["live_state"]) for r in rows] == [("cc-stop", "running")]


def test_ui_reads_live_state_and_purge_state_and_stopped_view():
    """§8.2 / DECISION [ap:4RDVUA]: app.js, m.js, sessions.js, and index.html drop retired park/flag fields for Stopped view."""
    app_js = (REPO / "transcription-pane/static/app.js").read_text(encoding="utf-8")
    sessions_js = (REPO / "transcription-pane/static/sessions.js").read_text(encoding="utf-8")
    m_js = (REPO / "transcription-pane/static/m.js").read_text(encoding="utf-8")
    index = (REPO / "transcription-pane/static/index.html").read_text(encoding="utf-8")
    for source in (app_js, sessions_js, m_js):
        assert "parkBadge(" not in source
        assert "close_requested_at" not in source and "parked_reason" not in source
        assert "live_state" in source and "purge_state" in source
    assert "const canReconnect = !archived && isMgr && !purged && processGone;" in app_js
    assert "reconnect: canTarget && !purged && processGone," in sessions_js
    assert "/api/sessions/stopped" in app_js and 'id="stopped-session-list"' in index
    assert 'id="parked-session-list"' not in index
