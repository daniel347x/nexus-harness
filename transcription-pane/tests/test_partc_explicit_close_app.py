"""C06 App close proof through the actual HTTP adapter and private Core owner."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scratch_settings  # noqa: E402, F401
import server  # noqa: E402
from engine.room import Room  # noqa: E402
from test_engine_state_writers import _setup_cgroup  # noqa: E402
from test_lifecycle_core import _seed  # noqa: E402
from test_u23_c2b_stop_and_room import _open_store, _stop_reply  # noqa: E402


@pytest.mark.parametrize("door,attested", [("paired:proof-device", True), (None, True), ("paired:proof-device", False)])
def test_c06_app_close_retains_real_admission_and_commits_only_explicit_intent(tmp_path, monkeypatch, door, attested):
    import engine.room as room_module

    _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app" if attested else "unlisted-unit")
    monkeypatch.setattr(room_module, "_session_process", lambda row: "gone")
    with _open_store() as store:
        with store.write("state") as tx:
            _seed(tx, "cc-app-sub", role="manager_sub")

        class Host:
            def call(self, method, **kwargs):
                return _stop_reply()

        handler = server.Handler.__new__(server.Handler)
        handler.server = SimpleNamespace(store=store, room=Room.over(store), host=Host(), attestation_env={})
        handler._admit_write = lambda path: door
        handler._json_args = lambda query: {"targetRef": "cc-app-sub"}
        handler._json = lambda status, payload: (status, payload)
        if door and attested:
            code, receipt = handler._close_press({})
            assert code == 200 and receipt["explicit_closed"] == 1
            assert receipt["explicit_close_recorded"] is True
        else:
            with pytest.raises(server.ReaderError) as error:
                handler._close_press({})
            assert error.value.code in (400, 403, 409)
        marker = store.read("SELECT explicit_closed FROM sessions WHERE id = 'cc-app-sub'")[0][0]
        assert marker == (1 if door and attested else None)
