"""Immutable L7WER9 rev 6 section 9, P7: one read authority and strict sensitivity."""
from __future__ import annotations

import ast
import inspect
import json

import pytest

from engine.meta import index, records, rules
from engine.room import Room
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db
import test_w6_prog_records_typed as G


def test_room_policy_zero_workflowy_http_all_modes(db, monkeypatch):
    prog = H.prog_for(db)
    H.seed_program(db)
    prog.set_program_config(H.P, kind="full", stage_config_handle=G.STAGE, policy_source="stage_config",
                            policy={"profile": "full", "tests": "Authoritative SQLite policy."})
    meta = H.meta_for(db)
    calls = []

    def offline(*args, **kwargs):
        calls.append((args, kwargs))
        raise ConnectionError("Workflowy is completely offline")

    import oc_common
    monkeypatch.setattr(oc_common, "Workflowy", offline)
    if hasattr(meta, "_fresh_policy"):
        monkeypatch.setattr(meta, "_fresh_policy", offline)
    room = Room.over(db, meta=meta)
    before = H.logical_dump(db)
    for mode in ({}, {"fresh": True}, {"index_only": True}):
        answer = room.policy(H.P, **mode)
        assert answer["ok"] is True, answer
        assert answer["data"]["policy"]["tests"] == "Authoritative SQLite policy."
        assert answer["data"]["observation"]["status"] == "current"
    assert calls == [] and H.logical_dump(db) == before


def test_room_policy_fail_closed_unmigrated_and_missing(db):
    prog = H.prog_for(db, migrated=False)
    H.seed_program(db)
    room = Room.over(db, meta=H.meta_for(db))
    for mode in ({}, {"fresh": True}, {"index_only": True}):
        pending = room.policy(H.P, **mode)
        assert not pending["ok"] and "not_indexed" in json.dumps(pending)
        assert pending["data"]["observation"]["status"] == "unknown"
    prog.mark_engine_typed_migrated(at=H.T)
    for mode in ({}, {"fresh": True}, {"index_only": True}):
        missing = room.policy(H.P, **mode)
        assert not missing["ok"] and "stage_config_missing" in json.dumps(missing)
        assert missing["data"]["observation"]["status"] == "unknown"


def test_company_facing_strict_default_covers_all_7_callers_and_rebuild(db, tmp_path, monkeypatch):
    import oc_view_research as view
    error = H.need(view, "SensitivityUnreadableError")
    assert inspect.signature(view.company_facing).parameters["strict_program"].default is True
    assert inspect.signature(H.need(Room, "program_sensitivity")).parameters["strict_program"].default is True
    assert not hasattr(view, "NO_CHINESE_PROGRAMS")
    prog = H.prog_for(db, migrated=False)
    records.ensure(db)
    meta = H.meta_for(db)
    setter = H.need(meta, "set_program_meta")
    setter(H.SIGNAL, root_id="8b4e2f91-a3c7-4d62-9e51-3f7a8c2d6b44",
           kind="full", sensitivity_class="company_restricted")
    setter(H.P, root_id="12345678-0000-4000-8000-000000000001", kind="quick", sensitivity_class="standard")
    room = Room.over(db, meta=meta)
    assert view.company_facing(None, "", room=room) is False
    with pytest.raises(error):
        view.company_facing(H.SIGNAL, room=room)
    prog.mark_engine_typed_migrated(at=H.T)
    for handle in (H.SIGNAL, "SWSMP1", "8b4e2f91-a3c7-4d62-9e51-3f7a8c2d6b44", "8b4e2f91"):
        assert view.company_facing(handle, room=room) is True
    assert view.company_facing("a-program-directory-slug", H.P, room=room) is False
    with db.write("meta") as tx:
        records.put(tx, [{"ap": H.SOCKET, "kind": "socket", "program": H.SIGNAL,
                          "source": "birth", "rule": "explicit", "typed_at": H.T, "list_version": 1}])
    assert view.company_facing(H.SOCKET, room=room) is True
    setter("[ap:AMB001]", root_id="deadbeef-0000-4000-8000-000000000001", sensitivity_class="standard")
    setter("[ap:AMB002]", root_id="deadbeef-0000-4000-8000-000000000002", sensitivity_class="company_restricted")
    with pytest.raises(error):
        view.company_facing("deadbeef", room=room)
    for token in ("[ap:NEW001]", "NEW001", "99999999-0000-4000-8000-000000000001"):
        with pytest.raises(error):
            view.company_facing(token, room=room)
    # A known indexed program without durable truth is not an unknown standard program.
    H.seed_program(db, "[ap:GAP001]", root_id="99999999-0000-4000-8000-000000000002")
    with pytest.raises(error):
        view.company_facing("[ap:GAP001]", room=room)
    index.drop(db)
    assert view.company_facing(H.SIGNAL, H.SOCKET, room=room) is True
    assert view.company_facing(None, room=room) is False
    # All seven production caller files reach the strict-default owner. Only a
    # distinct, non-program target inside run_no_chinese may opt out.
    callers = ("engine/switchboard/admission.py", "oc_seat.py", "oc_allocator_statements.py",
               "oc_engage.py", "oc_view_run.py", "../transcription-pane/boom_bridge.py", "oc_view_research.py")
    for rel in callers:
        tree = ast.parse((H.ROOT / "scripts" / rel).read_text(encoding="utf-8"))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and
                 ((isinstance(n.func, ast.Name) and n.func.id == "company_facing") or
                  (isinstance(n.func, ast.Attribute) and n.func.attr == "company_facing"))]
        assert calls, rel
        if rel != "oc_view_research.py":
            assert not any(k.arg == "strict_program" and isinstance(k.value, ast.Constant)
                           and k.value.value is False for n in calls for k in n.keywords), rel
    seen = []

    def record_scope(*handles, room=None, strict_program=True):
        seen.append((handles, strict_program))
        return False

    with monkeypatch.context() as scoped:
        scoped.setattr(view, "company_facing", record_scope)
        view.run_no_chinese({"program": H.P, "target": "[ap:DOCK01]"})
    assert seen == [((H.P,), True), (("[ap:DOCK01]",), False)]
    # Unreadable/corrupt Store must be translated at the real public owner.
    corrupt = tmp_path / "corrupt"
    corrupt.mkdir()
    (corrupt / "engine.sqlite3").write_bytes(b"This is not SQLite.")
    monkeypatch.setenv("OC_ENGINE_DIR", str(corrupt))
    with pytest.raises(error):
        view.company_facing(H.SIGNAL)


def test_pause_timed_until_expiry_rules_pause_keys_and_prog_event_materialization(db, tmp_path, monkeypatch):
    import oc_meta
    import program_cards
    assert "until" in rules.PAUSE_KEYS
    prog = H.prog_for(db, verified=True)
    records.ensure(db)
    wf = G.documents(tmp_path)
    meta, _ = G.install_external(monkeypatch, db, wf)
    clock = {"now": H.T}
    meta.clock = lambda: clock["now"]
    H.seed_program(db)
    prog.set_program_config(H.P, kind="quick", stage_config_handle=None, policy_source="quick_policy",
                            policy={"profile": "quick"})
    meta.step(H.T)
    fact = H.data(prog.set_pause(H.P, by="Dan", via="cli", paused_at=H.T, until=H.T + 60))
    rendered = H.load("engine.meta.islands").render_program_pause(fact["body"])
    parsed = rules.pause_record(rendered)
    assert parsed and not parsed.get("problem") and rules.pause_now(parsed, now=H.T + 1)["in_force"]
    meta.step(H.T + 1)
    first = H.one(db, "SELECT * FROM meta_program_summaries WHERE handle=?", (H.P,))
    assert first["paused"] == 1 and first["next_transition_at"] == H.T + 60
    before = H.data(prog.pause(db, H.P))
    event_id = max(r["id"] for r in db.events())
    clock["now"] = H.T + 61
    # No new external traffic: the due transition itself must dirty the summary.
    meta.step(clock["now"])
    expired = H.one(db, "SELECT * FROM meta_program_summaries WHERE handle=?", (H.P,))
    assert expired["paused"] == 0
    assert H.data(prog.pause(db, H.P)) == before
    assert any(r["id"] > event_id and r["kind"] == "program.changed" for r in db.events())
    answer = Room.over(db, meta=meta, clock=lambda: clock["now"]).program(H.P)
    assert answer["data"]["paused"] is False and answer["data"]["pause"]["ended"]["by"] == "until"
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: meta)
    pauses = G.run(H.adapt(program_cards.pauses, meta=meta, now=clock["now"]))
    assert "PROG01" not in pauses and H.P not in pauses
