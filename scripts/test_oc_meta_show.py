"""U04 ([ap:06TT8A] §6.6): ``oc.sh meta program`` prints a program's stop, its open waits and its milestones right
after its status line, each list with its coverage (unknown is never printed as none), from Program Core's readings
(``rules.open_waits`` for what it waits on); ``--json`` carries them inside ``records`` with no other change."""
from __future__ import annotations

import json

import oc_meta
from engine.meta import as_json, rules
from test_engine_meta_waits import CORE, FULL_NOTE, P, T0, build, card, milestone, step, stop, typed


def test_show_program_prints_stop_waits_and_milestones():
    key = rules.wait_key(CORE, "card", int(T0 + 10), None)
    episode = stop(T0 + 10, identity=[key], since=T0 + 10, stops=3, last_at=T0 + 50)
    meta, feeds, _ = build(FULL_NOTE, card("halted", text="Waiting on Dan.", stop=episode, waits=[typed()],
                                           milestones=[milestone(), milestone(at=T0 + 35, revision=2)]))
    step(meta, T0 + 60)
    view = meta.program(P)
    lines = oc_meta.show_program(view).splitlines()
    assert lines[1:4] == [f"  Stop: since {oc_meta._at(T0 + 10)} · 3 stop(s) · last {oc_meta._at(T0 + 50)} · "
                          "waiting on 2 open wait(s)",
                          "  Waits: 2 open · coverage ok",
                          "  Milestones: 2 · coverage ok"]
    shown = json.loads(json.dumps(as_json(view), default=str))["records"]   # --json: inside records, as the view holds
    assert shown["stop"] == view.records["stop"] and shown["waits"]["items"] == view.records["waits"]["items"]
    assert shown["milestones"]["coverage"]["state"] == "ok"

    quiet, _, _ = build(FULL_NOTE, card("running", text="At work."))          # no stop recorded, nothing waited on
    step(quiet, T0 + 60)
    assert oc_meta.show_program(quiet.program(P)).splitlines()[1:4] == [
        "  Stop: none recorded", "  Waits: 0 open · coverage ok", "  Milestones: 0 · coverage ok"]

    unread, _, _ = build(FULL_NOTE, OSError("the Library is not mounted"))   # unknown is never printed as none
    step(unread, T0 + 60)
    lines = oc_meta.show_program(unread.program(P)).splitlines()[1:4]
    assert lines[0] == "  Stop: unknown · coverage unknown" and lines[1].startswith("  Waits: unknown open · coverage unknown: ")
    assert lines[2] == "  Milestones: unknown · coverage unknown"
