"""P4 rev 2.8 §11c S10.4 survives the P2 cutover; S10.3's Git read path is retired.

The scoped Git reads this file once pinned (read_rulings, day-folder ls-tree, cat-file batches,
open-cards.json bootstrap) are deleted with Store 3. The database contract for them lives in
scripts/test_desk_d2_acceptance.py; what remains here is the detached level-5 ingest that
oc_desk.cmd_rule still starts, and a guard that the retired read path stays gone.
"""
from pathlib import Path
from types import SimpleNamespace

import oc_desk
from test_mem_desk import DESK_ENV, db, cfg, desk, seed_run  # noqa: F401

NOW = 1796211000000
RUN = "DK-20261202-110000"


def draft_file(tmp_path):
    draft = {
        "item": "B1.1", "program": "[ap:PROGAA]", "outcome": "decided", "title": "One database authority",
        "question": "Use the database state?", "waiting": {"what": "the ruling", "critical": False},
        "gate1": {"hard_to_reverse": False, "surprising_without_context": False,
                  "real_tradeoff": False, "why": "A bounded reversible decision."},
        "undoable": True, "ruling": "Use the database state.", "recommend": "Use the database state.",
        "show_dan": False,
        "notes": [{"n": 1, "basis": "fact", "load_bearing": True, "q": "Which authority?",
                   "a": "One database state."}],
        "grill": {"used": False, "rounds": 0}, "see_also": ["[ap:PROGAA]"],
    }
    path = tmp_path / "draft.yaml"
    path.write_text(oc_desk.formats._dump(draft), encoding="utf-8")
    return path


def run_rule(tmp_path, cfg, db, desk, root_id):
    return oc_desk.cmd_rule(
        oc_desk.build_parser().parse_args([
            "rule", "--run", RUN, "--root", f"M-{root_id}", "--deliver", "to-program",
            "--file", str(draft_file(tmp_path)), "--json",
        ]),
        cfg,
        desk=desk,
        db=db,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
    )


def test_cmd_rule_starts_one_detached_ingest_in_its_own_unit(tmp_path, cfg, db, desk, monkeypatch):
    """D2 Unit 8 replaced detached systemd-run ingest with synchronous foreground oc.sh mem ingest --levels 5."""
    items = seed_run(desk)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(oc_desk.subprocess, "run", fake_run)
    assert run_rule(tmp_path, cfg, db, desk, items[0]["root_message_id"]) == 0
    assert len(calls) == 1
    argv, _kwargs = calls[0]
    assert argv[:4] == ["bash", str(Path(oc_desk.REPO) / "scripts/oc.sh"), "mem", "ingest"]
    assert "--levels" in argv and "5" in argv and "--no-embed" in argv
    assert desk.store.read("SELECT COUNT(*) FROM desk_rulings")[0][0] == 1


def test_cmd_rule_survives_a_failed_ingest_spawn(tmp_path, cfg, db, desk, monkeypatch, capsys):
    """On foreground L5 ingest failure, D2 exits 1 naming ingest_failed while the committed ruling and message stand."""
    items = seed_run(desk)

    def fail_run(argv, **kwargs):
        raise OSError("no systemd bus here")

    monkeypatch.setattr(oc_desk.subprocess, "run", fail_run)
    assert run_rule(tmp_path, cfg, db, desk, items[0]["root_message_id"]) == 1
    import json
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False and payload["error"]["code"] == "ingest_failed" and payload["committed"] is True
    assert desk.store.read("SELECT COUNT(*) FROM desk_rulings")[0][0] == 1
    ruling = desk.store.read("SELECT ruling_message_id FROM desk_rulings")[0]
    assert ruling["ruling_message_id"] is not None


def test_s10_3_git_read_helpers_are_deleted_from_the_cli():
    for name in ("read_rulings", "_read_rulings_cached", "ruling_files", "allocate", "sync_receipts",
                 "steer", "send_state", "deliver_rule_request"):
        assert not hasattr(oc_desk, name), name
    source = Path(oc_desk.__file__).read_text(encoding="utf-8")
    assert "l45_files" not in source and "cat-file" not in source and "ls-tree" not in source
