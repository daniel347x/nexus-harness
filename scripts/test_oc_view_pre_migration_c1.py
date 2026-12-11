"""W4-C Chain 1 Track B: every oc_view CLI Boom read route fails closed before cutover.

`--asked`/`--answer` (route_history) and `--wait-on` (find_run) run through oc_view_run, whose Boom reads raise
BoomNotMigrated while the SQLite state is not migrated. These tests stand in for Track A at exactly that seam: each
target is monkeypatched to raise, and the CLI must answer exit 75 with the typed `boom_migration_pending` envelope
under --json and the plain words on stderr otherwise. Self-contained: no store, no OC_ENGINE_DIR, no host read.
"""
from __future__ import annotations

import json

import pytest

import oc_view
import oc_view_run

MESSAGE = "Boom SQLite migration pending"
RUN = "1" * 32
ENVELOPE = {"schemaVersion": 1, "status": "error", "code": "boom_migration_pending"}


@pytest.mark.parametrize("argv, target, json_mode", [
    pytest.param(["[ap:AAA111]", "--asked", "--json"], "show_asked", True, id="asked-json"),
    pytest.param(["[ap:AAA111]", "--asked"], "show_asked", False, id="asked-text"),
    pytest.param(["--answer", RUN, "--json"], "show_answer", True, id="answer-json"),
    pytest.param(["--answer", RUN], "show_answer", False, id="answer-text"),
    pytest.param(["--wait-on", RUN, "--json"], "find_run", True, id="wait-on-json"),
    pytest.param(["--wait-on", RUN], "find_run", False, id="wait-on-text"),
])
def test_oc_view_boom_read_routes_exit_75_before_migration(monkeypatch, capsys, argv, target, json_mode):
    from engine.prog.boom import BoomNotMigrated

    def refuse(*args, **kwargs):
        raise BoomNotMigrated(MESSAGE)

    monkeypatch.setattr(oc_view_run, target, refuse)
    with pytest.raises(SystemExit) as raised:
        oc_view.main(list(argv))
    assert raised.value.code == 75
    captured = capsys.readouterr()
    if json_mode:
        payload = json.loads(captured.out)
        assert ENVELOPE.items() <= payload.items()
        assert payload["error"] and MESSAGE in payload["error"]
        assert "boom_migration_pending" not in captured.err
    else:
        assert f"boom_migration_pending: {MESSAGE}" in captured.err
        assert captured.out == ""
