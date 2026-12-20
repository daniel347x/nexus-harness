"""Close stream 3 for spec [ap:8A9S5O] rev 14: the Manager App's readers for idle and everyday parks.

The App reads the park only through Room: its open views stay on the logical-open `Room.open_sessions`
(idle rows included and badged), its parked view is `Room.parked_sessions`, and its close semantics are
`Room.session_is_closed` (flag set or everyday; idle is open). Resuming stays gated on the terminal flag
alone, so an everyday-closed session stays resumable from the App. No new turn read. The Close button and
`POST /api/send` belong to stream 2 and are not exercised here.

`conftest._private_engine_store` points OC_ENGINE_DIR at this test's tmp_path; nothing reads a live store.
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


def _row(sid: str, *, engine: str = "claude", parked: str | None = None, flag: float | None = None,
         process: str = "gone", role: str = "manager") -> dict:
    return {"id": sid, "engine": engine, "role": role, "close_requested_at": flag, "parked_reason": parked,
            "parked_at": 5.0 if parked else None, "process": process, "generation": 2, "label": sid}


def test_session_meta_projects_core_close_semantics_and_the_stored_park_reason():
    reader = importlib.import_module("manager-v2.reader")
    every = reader.session_meta(_row("s-every", parked="everyday"))
    idle = reader.session_meta(_row("s-idle", parked="idle"))
    flag = reader.session_meta(_row("s-flag", flag=9.0))
    live = reader.session_meta(_row("s-live", process="alive"))
    assert (every["state"], every["parked_reason"], every["close_requested_at"]) == ("closed", "everyday", None)
    assert (idle["state"], idle["parked_reason"]) == ("open", "idle")
    assert (flag["state"], flag["parked_reason"]) == ("closed", None)
    assert (live["state"], live["parked_reason"]) == ("open", None)
    assert every["parked_at"] == 5.0 and live["parked_at"] is None


def test_claude_live_capabilities_close_routing_on_everyday_but_keep_it_resumable():
    from claude_live import ClaudeFacade

    def caps(**kw):
        return ClaudeFacade._capabilities({**_row("s", **kw), "role": "Manager"})

    every_gone = caps(parked="everyday")
    assert every_gone["reconnect"] is True and every_gone["nativeInput"] is False
    every_alive = caps(parked="everyday", process="alive")  # stop still owed: routing-closed, no controls
    assert every_alive["controls"] is False and every_alive["nativeInput"] is False and every_alive["reconnect"] is False
    idle_gone = caps(parked="idle")
    assert idle_gone["reconnect"] is True
    flagged = caps(flag=9.0)
    assert flagged["reconnect"] is False and flagged["controls"] is False
    live = caps(process="alive")
    assert live["controls"] is True and live["nativeInput"] is True


def test_standing_agents_badge_idle_parked_and_everyday_holders():
    import standing_agents

    class _Room:
        def __init__(self, session):
            self._session = session

        def seat(self, name):
            return {"ok": True, "data": {"status": "held", "holder": "ses_h", "seat_number": 7}}

        def session(self, sid):
            return {"ok": True, "data": self._session}

    idle = standing_agents._role_reading(_Room(_row("ses_h", engine="antigravity", parked="idle", role="inbox")), "inbox")
    assert (idle["status"], idle["reason"]) == ("parked", "its holder is idle-parked; a message wakes it")
    every = standing_agents._role_reading(_Room(_row("ses_h", engine="antigravity", parked="everyday", role="inbox")), "inbox")
    assert (every["status"], every["reason"]) == ("stopped", "its holder is closing")
    live = standing_agents._role_reading(_Room(_row("ses_h", engine="antigravity", process="alive", role="inbox")), "inbox")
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
            for sid, engine, gen, reason, flag in (
                ("agy-idle", "antigravity", 1, "idle", None),
                ("cc-every", "claude", 3, "everyday", None),
                ("ses-every", "opencode", None, "everyday", None),
                ("ses-flagged", "opencode", None, "everyday", 4.0),
                ("ses-live", "opencode", None, None, None),
            ):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, generation, "
                    "close_requested_at, parked_reason, parked_generation, parked_at) "
                    "VALUES (?, ?, 'worker', 0, 0, 0, ?, ?, ?, ?, ?)",
                    (sid, engine, gen, flag, reason, gen if (reason and engine != "opencode") else None,
                     2.0 if reason else None),
                )


def _get(base: str, path: str) -> dict:
    with urllib.request.urlopen(base + path) as response:
        return json.loads(response.read().decode("utf-8"))


def test_parked_view_reads_room_parked_sessions_by_reason_and_engine(app):
    _store_rows()
    _httpd, base = app
    every = _get(base, "/api/sessions/parked?reason=everyday")
    assert every["schemaVersion"] == 1 and every["reason"] == "everyday"
    assert [r["id"] for r in every["sessions"]] == ["cc-every", "ses-every", "ses-flagged"]
    assert every["count"] == 3
    assert {r["id"]: r["closed"] for r in every["sessions"]} == {"cc-every": True, "ses-every": True, "ses-flagged": True}
    assert {r["id"]: r["close_requested_at"] for r in every["sessions"]} == {"cc-every": None, "ses-every": None, "ses-flagged": 4.0}
    idle = _get(base, "/api/sessions/parked?reason=idle&engine=antigravity")
    assert [(r["id"], r["closed"], r["parked_reason"]) for r in idle["sessions"]] == [("agy-idle", False, "idle")]
    both = _get(base, "/api/sessions/parked")
    assert both["reason"] is None and both["count"] == 4
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(base, "/api/sessions/parked?reason=asleep")
    assert exc.value.code == 400


def test_open_claude_view_keeps_idle_rows_and_drops_everyday(app):
    _store_rows()
    _httpd, base = app
    rows = _get(base, "/api/claude/open-sessions")["sessions"]
    assert [r["id"] for r in rows] == []  # cc-every is everyday: closed for routing, absent from the open view
    from engine.store import Store, default_path

    with Store.open(default_path()) as store:
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET parked_reason = 'idle' WHERE id = 'cc-every'")
    rows = _get(base, "/api/claude/open-sessions")["sessions"]
    assert [(r["id"], r["parked_reason"]) for r in rows] == [("cc-every", "idle")]


def test_ui_reads_resumability_from_the_flag_and_badges_both_parks():
    app_js = (REPO / "transcription-pane/static/app.js").read_text(encoding="utf-8")
    sessions_js = (REPO / "transcription-pane/static/sessions.js").read_text(encoding="utf-8")
    m_js = (REPO / "transcription-pane/static/m.js").read_text(encoding="utf-8")
    index = (REPO / "transcription-pane/static/index.html").read_text(encoding="utf-8")
    for source in (app_js, sessions_js, m_js):
        assert "parkBadge(" in source
        assert "'idle · parked'" in source and "'closed · parked, resumable'" in source
    # Resuming (reconnect) is gated on the terminal flag alone, never on routing-closed.
    assert "const canReconnect = !archived && isMgr && meta.close_requested_at == null && processGone;" in app_js
    assert "reconnect: canTarget && meta.close_requested_at == null && processGone," in sessions_js
    assert "/api/sessions/parked" in app_js and 'id="parked-session-list"' in index
