"""App routes against a REAL Room over this test's private engine store (conftest's OC_ENGINE_DIR), never a
Room double, so an App->Room call whose arguments drift from what Room requires fails here.

The case that started it (Manager-Session-438, 12-17): /api/claude/events called
room.messages(passed_to=sid, limit=200) with no state; Room requires one for passed_to, so every Claude
conversation read in the App answered 400 invalid_argument."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from test_v2_in_process_routes import _ensure_store, _transcript, _write

SID = "cc-abababab-abab-4bab-8bab-abababababab"


@pytest.fixture
def app():
    import server
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield httpd, f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(5)
        httpd.server_close()


def _get(base, path):
    try:
        with urllib.request.urlopen(base + path) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8"))


def _message(mid, state, native_id, sender):
    _write('INSERT INTO messages (id, key, kind, sender, "to", body, wake, delivery, created_at, state, '
           "passed_to, native_id, generation, claims, passed_at, passed_seq) "
           "VALUES (?, ?, 'steer', ?, ?, 'hi', 'now', 'steer', 1800000000.0, ?, ?, ?, 1, 1, 1800000001.0, ?)",
           (mid, f"k-{mid}", sender, SID, state, SID, native_id, mid))


def test_claude_events_read_the_recorded_senders_from_a_real_room(app, tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl")
    _write("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, "
           "transcript_path, engine_session_id, started_at, generation, live_state, last_activity_at) "
           "VALUES (?, 'claude', 'manager', 0, 0, 0, ?, ?, 1800000000.0, 1, 'running', 1800000000.0)",
           (SID, str(transcript), SID[3:]))
    _message(1, "passed", "u-1", "dan")
    _, base = app
    status, page = _get(base, f"/api/claude/events?session={SID}")
    assert status == 200, page
    assert page.get("status") != "invalid_argument"


def _real_room(tmp_path):
    """A real Room over a fresh store with every engine schema the Room reads."""
    import importlib
    import pkgutil

    import engine
    from engine.room import Room
    from engine.store import Store

    store = Store.open(tmp_path / "contract.sqlite3", create=True)
    modules = []
    for info in pkgutil.iter_modules(engine.__path__):
        try:
            modules.append(importlib.import_module(f"engine.{info.name}.schema"))
        except ImportError:
            continue
    pending = [m for m in modules if hasattr(m, "ensure")]
    for _ in range(len(pending) + 1):  # schemas that depend on another's tables retry after it
        failed = []
        for module in pending:
            try:
                module.ensure(store)
            except Exception:  # noqa: BLE001
                failed.append(module)
        if not failed or len(failed) == len(pending):
            break
        pending = failed
    return store, Room.over(store)


SID_X = "cc-cdcdcdcd-cdcd-4dcd-8dcd-cdcdcdcdcdcd"

#: Every App->Room call shape (transcription-pane, Manager-Session-438's audit), with the values the App
#: passes. Each must be accepted by the real Room: an answer, even an empty or not_found one, never a
#: ValueError/TypeError about the arguments themselves.
APP_ROOM_CALLS = [
    ("app_pairing_by_credential", ("cred-x",), {}),                                   # server.py
    ("card", ("[ap:ABC123]",), {}),                                                    # pane_program_cards._card
    ("desk_history", (), {"since_ms": 0, "ruling_id": None, "limit": 200, "cursor": None}),  # desk_history.py
    ("login_selection", (), {}),                                                       # claude_accounts.py
    ("marks", (), {"kind": "star", "limit": 500, "cursor": None,
                   "subject_prefix": "program:"}),                                     # universe.py / pane_program_cards
    ("marks", (), {"kind": "star", "limit": 500, "cursor": None,
                   "subject_prefix": "session:"}),                                     # universe.py
    ("marks", (), {"kind": "showcase", "limit": 500, "cursor": None,
                   "subject_prefix": "program:"}),                                     # universe.py
    ("marks", (), {"kind": "showcase", "limit": 500, "cursor": None,
                   "subject_prefix": "session:"}),                                     # universe.py
    ("marks", (), {"kind": "star", "subject": "program:[ap:ABC123]", "limit": 500,
                   "cursor": None}),                                                   # pane_program_cards.program_card
    ("messages", (), {"to": "role:inbox", "state": "waiting", "limit": 500, "cursor": None,
                      "created_after": 0.0}),                                          # standing_agents.py
    *[("messages", (), {"passed_to": SID_X, "state": state, "limit": 200})
      for state in ("passed", "not known", "returned")],                               # server.py events
    ("running_sessions", (), {"engine": "claude"}),                                    # server.py / claude_accounts.py (§2.2)
    ("running_sessions", (), {"engine": "antigravity"}),                               # server.py / claude_accounts.py (§2.2)
    ("running_sessions", (), {"engine": "opencode"}),                                  # native_status / server (§2.2)
    ("running_sessions", (), {"role": "manager", "live": False}),                      # claude_live.py (§2.2)
    ("running_sessions", (), {"socket": "[ap:ABC123]"}),                               # pane_room / view_writer (§2.2)
    ("running_sessions", (), {"program": "[ap:ABC123]"}),                              # pane_room.py (§2.2)
    ("stopped_sessions", (), {}),                                                      # server.py (§2.2)
    ("stopped_sessions", (), {"engine": "claude"}),                                    # server.py (§2.2)
    ("sessions", (), {"program": "[ap:ABC123]", "live_state": "stopped"}),             # manager-v2/reader.py (§2.2)
    ("owed", (), {"program": "[ap:ABC123]", "limit": 20}),                             # pane_program_cards -> ProgramCards.load
    ("program", ("[ap:ABC123]",), {}),                                                 # pane_room / cards
    ("program", ("[ap:ABC123]",), {"live": False}),                                    # pane_tokens / view_writer / ProgramCards.load
    ("program_kind", ("[ap:ABC123]",), {}),                                            # pane_tokens.py
    ("programs", (), {"limit": 200, "cursor": None}),                                  # pane_room.drain_programs
    ("programs", (), {"include_sealed": True}),                                        # server.py
    ("programs", (), {"limit": 200, "cursor": None, "lifecycle": "sealed",
                      "include_sealed": True}),                                        # cards / universe
    ("programs", (), {"limit": 200, "cursor": None, "mark": "star",
                      "include_sealed": True}),                                        # cards snapshot
    ("purge", (SID_X,), {}),                                                           # server.py
    ("reports", (), {"program": "[ap:ABC123]", "include_also": True,
                     "include_briefs": True, "limit": 20}),                            # pane_program_cards -> ProgramCards.load
    ("seat", ("role:primary",), {}),                                                   # standing / view_writer
    ("seat", ("program:[ap:ABC123]",), {}),                                            # view_writer.py
    ("seat_latest_number", ("role:primary",), {}),                                     # claude_launch.py
    ("session", (SID_X,), {}),                                                         # many
    ("session", (SID_X,), {"live": False}),                                            # view_writer.py
    ("sessions_overlapping", (), {"since": 0.0, "until": 1.0, "engine": "claude"}),    # server.py
]


@pytest.mark.parametrize("method,args,kwargs", APP_ROOM_CALLS,
                         ids=[f"{m}({','.join(map(str, a))}{';' if a and k else ''}{','.join(k)})"
                              for m, a, k in APP_ROOM_CALLS])
def test_every_app_room_call_shape_is_accepted_by_a_real_room(tmp_path, method, args, kwargs):
    store, room = _real_room(tmp_path)
    try:
        answer = getattr(room, method)(*args, **kwargs)
    finally:
        store.close()
    assert isinstance(answer, dict), answer
    if answer.get("ok") is not True:
        error = answer.get("error") if isinstance(answer.get("error"), dict) else answer
        assert (error.get("code") or answer.get("code")) not in ("invalid_argument", "schema"), answer
