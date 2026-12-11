"""Immutable L7WER9 rev 6 section 9, P7: typed purpose, durable episodes and projections."""
from __future__ import annotations

import copy

import pytest

import engine.meta as meta_module
from engine.meta import index, records, rules
from engine.room import Room
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db
import test_w6_prog_records_typed as G


def test_optimizer_primary_reason_uses_assignment_purpose_not_support_title():
    import oc_optimizer as optimizer
    assert not hasattr(optimizer, "_is_support_title")
    result = f"{H.SOCKET} SUPPORT · An implementation with an old misleading title #prog-result"
    ordinary = f"{H.SOCKET} Implementation-looking title #prog-result"
    for purpose in ("implementation", "support", "audit", "spec", "conductor", "manager",
                    "helper", "housekeeping", "experiment", "research", "prose", None):
        session = {"sid": H.E, "socket": H.SOCKET, "assignment_purpose": purpose,
                   "row": "IMPL.primary" if purpose != "implementation" else "AUDIT",
                   "socket_title": result if purpose == "implementation" else ordinary}
        expected = purpose in ("implementation", "research", "prose", None)
        assert optimizer.primary_reason(session, None)[0] is expected, purpose
        assert optimizer.primary_reason(session, "cc-parent")[0] is False
        if purpose in ("research", "prose", None):
            session["socket_title"] = ordinary.replace("#prog-result", "#prog-recon")
            assert optimizer.primary_reason(session, None)[0] is False


def test_qualifying_optimizer_work_preserved():
    """Pure preservation case: deliberately green at the pre-W6 pin."""
    session = {"id": H.E, "program": H.P, "kind": "seat", "socket": H.SOCKET, "role": "IMPLEMENTER",
               "facts": {"metadata": {"program": H.P, "kind": "seat", "row": "IMPL.primary"},
                         "qualifying_assignments": [
                             {"input": H.I, "kind": "launch", "at": H.T, "socket": H.SOCKET},
                             {"input": H.I, "kind": "launch", "at": H.T, "socket": H.SOCKET}]}}
    legs = {H.SOCKET: {"socket": H.SOCKET, "program": H.P, "line": "build", "title": "Implementation"}}
    expected = [{"id": H.E + ":" + H.I, "session": H.E, "input": H.I, "kind": "launch",
                 "at": H.T, "socket": H.SOCKET}]
    assert rules.qualifying_optimizer_work(session, legs, H.P) == expected
    for updates in ({"parent": "cc-parent"}, {"place": "MANAGER"}):
        assert rules.qualifying_optimizer_work({**session, **updates}, legs, H.P) == []
    for kind in ("manager", "conductor", "helper"):
        excluded = copy.deepcopy(session)
        excluded["kind"] = excluded["facts"]["metadata"]["kind"] = kind
        assert rules.qualifying_optimizer_work(excluded, legs, H.P) == []
    support = {H.SOCKET: {**legs[H.SOCKET], "support": True}}
    assert rules.qualifying_optimizer_work(session, support, H.P) == []


def test_leg_reopen_fences_omitted_seq_absent_index_and_same_episode_continuation(db, tmp_path, monkeypatch):
    H.prog_for(db)
    records.ensure(db)
    wf = G.documents(tmp_path)
    wf.add(H.SOCKET, "Implementation socket #prog-result",
           f"## Result\nResult execution: {H.E} · first input {H.I}\nDone.\n", H.P)
    meta, feed = G.install_external(monkeypatch, db, wf)
    H.seed_program(db, root_id=G.node_uuid(H.P))
    land, reopen = H.need(meta, "land_leg"), H.need(meta, "reopen_leg")
    conflict, stale = H.need(meta_module, "MetaLegConflict"), H.need(meta_module, "MetaLegStaleEpisode")
    r1 = land(H.SOCKET, status="done", outcome="done", result_execution_id=H.E,
              result_input_uuid=H.I, landing_heading_line=1)
    assert r1["landing_seq"] == 1 and r1["status"] == "done"
    r2 = reopen(H.SOCKET, expected_seq=1)
    assert r2["landing_seq"] == 2 and r2["status"] == "running"
    for seq in (None, 1):
        before = H.logical_dump(db)
        with pytest.raises(conflict):
            land(H.SOCKET, status="done", outcome="done", result_execution_id=H.E,
                 result_input_uuid=H.I, expected_seq=seq)
        assert H.logical_dump(db) == before
    index.drop(db)
    assert not db.read("SELECT * FROM meta_sessions")
    before = H.logical_dump(db)
    with pytest.raises(stale):
        land(H.SOCKET, status="done", outcome="done", result_execution_id=H.E,
             result_input_uuid=H.I, expected_seq=2)
    assert H.logical_dump(db) == before
    second_input = "msg_000000000002abcdefghijklmn"
    r3 = land(H.SOCKET, status="done", outcome="done", result_execution_id=H.E,
              result_input_uuid=second_input, expected_seq=2, landing_heading_line=1)
    assert r3["landing_seq"] == 3 and r3["landing_source"] == "typed_api"
    assert Room.over(db, meta=meta).leg(H.SOCKET)["data"]["status"] == "done"
    # An ordinary note without Result headings is not an explicit reopen.
    wf.change(H.SOCKET, "A note without a Continuation heading.\n")
    meta.step(H.T + 1)
    assert H.one(db, "SELECT * FROM meta_leg_landings")["status"] == "done"
    wf.change(H.SOCKET, f"## Result\nResult execution: {H.E} · first input {second_input}\nDone.\n"
              "\n## Continuation\nThe same execution has more authorized work.\n")
    # Observe through the real socket reader and commit through the real Part B.
    original = meta._read_socket
    reads = []

    def observed(*args, **kwargs):
        reads.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(meta, "_read_socket", observed)
    meta.feeds["journal"].append({"kind": "edit", "target": H.SOCKET, "outcome": "accepted",
                                  "ancestors": [H.P]})
    meta.step(H.T + 2)
    assert H.SOCKET in reads
    r4 = H.one(db, "SELECT * FROM meta_leg_landings")
    assert (r4["status"], r4["outcome"], r4["landing_seq"]) == ("running", None, 4)
    assert (r4["reopened_from_execution_id"], r4["reopened_from_input_uuid"]) == (H.E, second_input)
    # A new boundary landing must persist, rather than only change the projection.
    next_input = "msg_000000000003abcdefghijklmn"
    wf.change(H.SOCKET, f"## Result\nResult execution: {H.E} · first input {next_input}\nDone again.\n")
    with db.write("meta") as tx:
        index.put_sessions(tx, [{"id": H.E, "backend": "opencode", "program": H.P, "socket": H.SOCKET,
                                  "last_input": next_input, "assignment": next_input,
                                  "last_input_at": H.T + 3, "created": H.T}])
    meta.feeds["journal"].append({"kind": "edit", "target": H.SOCKET, "outcome": "accepted", "ancestors": [H.P]})
    meta.step(H.T + 3)
    latest = H.one(db, "SELECT * FROM meta_leg_landings")
    assert latest["status"] == "done" and latest["landing_source"] == "socket_boundary"
    assert latest["result_input_uuid"] == next_input


def test_room_session_projects_7_typed_columns_and_program_projects_8(db):
    from fixtures.w1_fixtures import make_card1
    H.prog_for(db)
    records.ensure(db)
    meta = H.meta_for(db)
    H.seed_program(db)
    fields = {"sensitivity_class": "company_restricted", "job_ap": "[ap:JOB001]",
              "card_node_uuid": "aaaaaaaa-0000-4000-8000-000000000001",
              "working_notes_uuid": "bbbbbbbb-0000-4000-8000-000000000001",
              "skyview_ap": "[ap:SKY001]", "brief_ap": "[ap:BRF001]", "project_map_ap": "[ap:MAP001]",
              "source_commit": "a" * 40}
    H.need(meta, "set_program_meta")(H.P, **fields)
    session_fields = {"has_card1": 1, "job_root_ap": "[ap:JOB001]", "worktree_path": "/tmp/opencode/work",
                      "repo_root": "/tmp/opencode/repo", "record_dock_uuid": "cccccccc-0000-4000-8000-000000000001",
                      "assignment_purpose": "implementation"}
    stamp = H.load("oc_stamp")
    seat_role = H.need(stamp, "seat_role_id")("IMPL.primary")
    assert seat_role
    session_fields["seat_role_id"] = seat_role
    with db.write("meta") as tx:
        index.put_sessions(tx, [{"id": H.E, "backend": "opencode", "program": H.P,
                                 "socket": H.SOCKET, "kind": "seat", "facts": {"card1": make_card1(H.E)},
                                 **session_fields}])
    room = Room.over(db, meta=meta)
    session = room.session(H.E, index_only=True)["data"]
    for key, value in session_fields.items():
        assert session[key] == value, key
    program = room.program(H.P, index_only=True)["data"]
    for key, value in fields.items():
        assert program[key] == value, key
