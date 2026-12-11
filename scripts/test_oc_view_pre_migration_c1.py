"""W4-C Chain 1 Track B: every oc_view CLI Boom read route fails closed before cutover.

`--asked`/`--answer` (route_history) and `--wait-on` (find_run) run through oc_view_run, whose Boom reads raise
BoomNotMigrated while the SQLite state is not migrated. The first test stands in for Track A at exactly that seam:
each target is monkeypatched to raise, and the CLI must answer exit 75 with the typed `boom_migration_pending`
envelope under --json and the plain words on stderr otherwise. Self-contained: no store, no OC_ENGINE_DIR, no host read.

The second test is the unpatched end-to-end proof over a real unmigrated SQLite store, with a real permanent question
file on disk: real `oc_view.main` on all four routes, no seam substituted, and the disk answer must never be printed.
"""
from __future__ import annotations

import json

import pytest

import oc_view
import oc_view_run
from test_engine_boom import P, U, boot, lab  # noqa: F401 — `lab` is a pytest fixture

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


def test_oc_view_main_pre_migration_real_store_end_to_end(lab, capsys):
    """WO-10 Track A + Track B together: the real CLI over a real unmigrated store, no seam patched.

    `boot(lab, migrated=False)` admits the contract's package into a real ext4 SQLite store and leaves the cutover
    stamp unset. A genuine permanent question record for RUN is written under the program's own `questions/` folder,
    so the `--answer` routes have a readable answer waiting on disk: pre-migration they must refuse at the gate with
    exit 75 and the typed envelope, never fall through to the file and never print its text.
    """
    boot(lab, migrated=False)
    run = "9" * 32
    disk_answer = "PERMANENT QUESTION FILE ANSWER: this must never reach stdout before cutover"
    folder = lab.root / U / "questions"
    folder.mkdir(parents=True)
    (folder / f"{run}.json").write_text(json.dumps({
        "runId": run,
        "question": "Does --answer read the permanent question file before the Boom cutover?",
        "answer": disk_answer,
        "answeredAt": lab.clock(),
        "nodes": [],
    }), encoding="utf-8")

    routes = [
        ([P, "--asked", "--json"], "asked-json"),
        (["--answer", run, "--json"], "answer-json"),
        ([P, "--answer", run, "--json"], "answer-with-program-json"),
        (["--wait-on", run, "--json"], "wait-on-json"),
    ]
    for argv, name in routes:
        with pytest.raises(SystemExit) as raised:
            oc_view.main(list(argv))
        assert raised.value.code == 75, name
        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        assert payload["schemaVersion"] == 1, name
        assert payload["status"] == "error", name
        assert payload["code"] == "boom_migration_pending", name
        assert payload["error"], name
        assert disk_answer not in captured.out, name
        assert disk_answer not in captured.err, name
