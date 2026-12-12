"""L7WER9 rev 6 P7b: real SQLite settlement, CLI boundaries, watch routing and registry ownership."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from engine.meta import MetaLegConflict, MetaLegStaleEpisode, _Plan, index, records, rules
from engine.room import Room
from engine.seats import queue, watch
from fixtures.w1_fixtures import make_card1
import session_card
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db
import test_w6_meta_schema_migrate as M
import test_w6_prog_records_typed as G


def complete_sessions(store):
    """Publish real complete feed bookmarks, without replacing Meta's coverage judgment."""
    index.ensure(store)
    with store.write("meta") as tx:
        for backend in ("claude", "opencode", "antigravity"):
            index.set_cursor(tx, backend, 1, now=H.T)
        index.set_cursor(tx, "opencode.history", 0, now=H.T)


def session_row(socket=H.SOCKET, *, sid=H.E, state="closed", mid=None, **extra):
    return {"id": sid, "backend": "opencode", "socket": socket, "program": H.P,
            "state": state, "created": H.T - 100, "last_input_at": H.T - 50,
            "assignment": mid, "last_input": mid, **extra}


def put_sessions(store, *rows):
    with store.write("meta") as tx:
        index.put_sessions(tx, list(rows))


def settled_meta(store, *, mid=None):
    H.prog_for(store)
    records.ensure(store)
    H.seed_program(store)
    complete_sessions(store)
    put_sessions(store, session_row(mid=mid))
    meta = H.meta_for(store)
    meta.feeds["records"].sockets[H.SOCKET] = {
        "name": H.SOCKET + " Historical socket #prog-result",
        "note": "## Result\nAn old report without attribution.\n", "id": G.node_uuid(H.SOCKET)}
    meta.land_leg(H.SOCKET, status="done", outcome="done", settle_historical=True,
                  landing_heading_line=1, landing_heading_text="## Result")
    return meta


def apply_landing_plan(store, planned):
    """The production-generated row through the same durable writer and projection used by Part B."""
    with store.write("meta") as tx:
        saved = records.put_leg_landing(tx, planned["row"])
        index.put_leg(tx, index.leg(store, saved["socket"]) or {"socket": saved["socket"]})
    return saved


def test_records_step3_episode_settled_sole_column_and_30_closed_vs_9_open_cutover(db, tmp_path, monkeypatch):
    assert records.SCHEMA_NAME == "meta.records" and len(records.SCHEMA) == 3
    db.schema(records.SCHEMA_NAME, records.SCHEMA[:2])
    with db.write("meta") as tx:
        tx.execute("INSERT INTO meta_leg_landings(socket,status,landing_source,updated_at) "
                   "VALUES ('[ap:BEFORE]','done','legacy_heading',?)", (H.T - 1,))
    records.ensure(db)
    assert H.one(db, "SELECT episode_settled FROM meta_leg_landings")["episode_settled"] == 0
    index.ensure(db)
    assert "episode_settled" not in H.columns(db, "meta_legs")
    assert [row["name"] for row in db.read("PRAGMA table_info(meta_leg_landings)")].count("episode_settled") == 1
    with pytest.raises(sqlite3.IntegrityError), db.write("meta") as tx:
        tx.execute("UPDATE meta_leg_landings SET episode_settled=2")
    H.prog_for(db, migrated=False)
    H.seed_program(db)
    complete_sessions(db)
    wf = G.documents(tmp_path)
    migration = M.Migration(db, wf, monkeypatch, tmp_path / "proc")
    closed, opened = [], []
    with db.write("meta") as tx:
        for n in range(39):
            socket = f"[ap:COHORT{n:02d}]"
            (closed if n < 30 else opened).append(socket)
            index.put_leg(tx, {"socket": socket, "program": H.P, "status": "running",
                               "marker": "0:## Result", "heading": "## Result", "noted": H.T - 10})
            # The newest session is closed even for open cohorts: every row, not just the newest, must qualify.
            index.put_sessions(tx, [
                session_row(socket, sid=f"ses_cohort_{n}_older", state="closed" if n < 30 else "open"),
                session_row(socket, sid=f"ses_cohort_{n}_newer", state="ended", created=H.T - 90)])
        for socket, status, marker in (
                ("[ap:EMPTY1]", "running", "0:## Result"),
                ("[ap:NOMARK]", "running", None),
                ("[ap:DISPAT]", "dispatched", "0:## Result")):
            index.put_leg(tx, {"socket": socket, "program": H.P, "status": status, "marker": marker})
        index.put_sessions(tx, [session_row("[ap:NOMARK]", sid="ses_no_marker"),
                                session_row("[ap:DISPAT]", sid="ses_dispatched")])
    # A silent or incomplete source is not a complete cohort, even though every matched row is closed.
    for feed, state, cursor in (("claude", "silent", 1), ("opencode.history", "ok", 123)):
        with db.write("meta") as tx:
            index.set_cursor(tx, feed, cursor, state=state, now=H.T)
        candidates = migration.module._closed_legs(db, H.P, meta=migration.meta, now=H.T)
        assert not any(row.get("episode_settled") for row in candidates)
        complete_sessions(db)
    plan = migration.plan()
    assert sum(row.get("episode_settled", 0) for row in plan["programs"][H.P]["legs"]) == 30
    migration.apply(plan)
    held = {row["socket"]: dict(row) for row in db.read("SELECT * FROM meta_leg_landings")}
    assert len([row for row in held.values() if row["episode_settled"]]) == 30
    room = Room.over(db, meta=migration.meta)
    for socket in closed:
        assert held[socket]["status"] == "done" and held[socket]["episode_settled"] == 1
        assert held[socket]["landing_source"] == "legacy_heading" and held[socket]["result_input_uuid"] is None
        assert room.leg(socket)["data"]["episode_settled"] == 1
        assert index.leg(db, socket)["status"] == "done"
    for socket in opened + ["[ap:EMPTY1]", "[ap:NOMARK]"]:
        assert socket not in held and index.leg(db, socket)["status"] == "running"
    assert index.leg(db, "[ap:DISPAT]")["status"] == "dispatched"
    before = H.logical_dump(db)
    assert migration.apply()["already_migrated"]
    assert H.logical_dump(db) == before
    index.drop(db)
    assert room.leg(closed[0])["data"]["episode_settled"] == 1


def test_land_leg_argparse_optional_live_strict_and_settle_historical_legacy_heading(db, monkeypatch, capsys):
    import oc_room
    args = oc_room.parser().parse_args([
        "leg", "land", H.SOCKET, "--status", "done", "--outcome", "done", "--settle-historical",
        "--confirm-frozen"])
    assert args.execution is None and args.input is None and args.settle_historical and args.confirm_frozen
    H.prog_for(db)
    records.ensure(db)
    index.ensure(db)
    meta = H.meta_for(db)
    for supplied in ({}, {"result_execution_id": H.E}, {"result_input_uuid": H.I},
                     {"result_execution_id": "", "result_input_uuid": H.I},
                     {"result_execution_id": "not a session", "result_input_uuid": H.I},
                     {"result_execution_id": H.E, "result_input_uuid": " "}):
        before = H.logical_dump(db)
        with pytest.raises(ValueError):
            meta.land_leg(H.SOCKET, status="done", outcome="done", **supplied)
        assert H.logical_dump(db) == before
    # Run the actual parser, dispatcher and exit translation, keeping the fixture store open after main returns.
    room = Room.over(db, meta=meta)
    monkeypatch.setattr(oc_room.Room, "open_commands", lambda *a: room)
    before = H.logical_dump(db)
    with monkeypatch.context() as patch:
        patch.setattr(db, "close", lambda: None)
        assert oc_room.main(["leg", "land", H.SOCKET, "--status", "done", "--outcome", "done", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"
    assert H.logical_dump(db) == before
    # Empty cohorts never qualify. Non-empty closed cohorts still require complete coverage.
    for rows in ([], [session_row()]):
        put_sessions(db, *rows)
        before = H.logical_dump(db)
        with pytest.raises(MetaLegConflict):
            meta.land_leg(H.SOCKET, status="done", outcome="done", settle_historical=True)
        assert H.logical_dump(db) == before
    complete_sessions(db)
    saved = meta.land_leg(H.SOCKET, status="done", outcome="done", settle_historical=True)
    assert (saved["result_execution_id"], saved["result_input_uuid"], saved["episode_settled"]) == (H.E, None, 1)
    assert saved["landing_source"] == "legacy_heading" and saved["landed_at"] == H.T
    for seq in (None, 0):
        before = H.logical_dump(db)
        with pytest.raises(MetaLegConflict):
            meta.land_leg(H.SOCKET, status="done", outcome="done", settle_historical=True, expected_seq=seq)
        assert H.logical_dump(db) == before
    meta.reopen_leg(H.SOCKET, expected_seq=1)
    with pytest.raises(MetaLegStaleEpisode):
        meta.land_leg(H.SOCKET, status="done", outcome="done", settle_historical=True, expected_seq=2)
    saved = meta.land_leg(H.SOCKET, status="done", outcome="done", settle_historical=True,
                          expected_seq=2, allow_same_episode=True)
    assert saved["landing_seq"] == 3 and saved["result_input_uuid"] is None
    # The alternate gate uses live ancestry readback, not meta_records.closure_state.
    socket = "[ap:FROZEN]"
    put_sessions(db, session_row(socket, state="open", mid=H.I))
    port = meta.feeds["opencode"]
    port.sessions[H.E] = {"id": H.E, "metadata": {"kind": "seat", "socket": socket}, "time": {"created": 1}}

    class Ancestry:
        frozen = False

        async def call(self, family, verb, params):
            assert (family, verb, params["node_handle"]) == ("node", "ancestors", socket)
            return json.dumps({"success": True, "rows": [{"name": "Parent", "tags": ["frozen"] if self.frozen else []},
                                                          {"name": socket}]})

    ancestry = Ancestry()
    monkeypatch.setattr(meta.feeds["records"], "_run", lambda fn: asyncio.run(fn(ancestry)), raising=False)
    before = H.logical_dump(db)
    with pytest.raises(MetaLegConflict):
        meta.land_leg(socket, status="done", outcome="done", settle_historical=True, confirm_frozen=True)
    assert H.logical_dump(db) == before
    ancestry.frozen = True
    port.busy.add(H.E)
    with pytest.raises(MetaLegConflict):
        meta.land_leg(socket, status="done", outcome="done", settle_historical=True, confirm_frozen=True)
    assert H.logical_dump(db) == before
    port.busy.clear()
    frozen = meta.land_leg(socket, status="done", outcome="done", settle_historical=True, confirm_frozen=True)
    assert frozen["landing_source"] == "legacy_heading" and frozen["episode_settled"] == 1
    assert frozen["result_input_uuid"] == H.I


def test_reopen_clears_episode_settled_all_three_paths_and_plan_landing_change_preserves_settled_legacy(db):
    meta = settled_meta(db)
    initial = records.leg_landing(db, H.SOCKET)
    # A pre-settlement input learned later is not a new episode just because the legacy durable input was NULL.
    put_sessions(db, session_row(mid=H.I))
    on = meta._on_socket(H.SOCKET)
    assert records.is_episode_settled(initial, rules.current_episode(on), on)
    found = meta.feeds["records"].socket(H.SOCKET)
    leg = index.leg(db, H.SOCKET)
    judged = meta._judge_landing(found, on, leg)
    assert judged["status"] == "done" and judged["message_uuid"] is None
    assert meta._plan_landing_change(H.SOCKET, found, judged, leg, H.T + 1) is None
    plan = _Plan()
    meta._read_socket(H.SOCKET, plan, H.T + 1)
    assert plan.legs[H.SOCKET]["status"] == "done" and not plan.landings
    assert plan.legs[H.SOCKET]["landed_at"] == H.T
    plan = _Plan()
    plan.sessions[H.E] = on[0]
    meta._reattribute(plan, H.T + 2)
    assert not plan.legs and not plan.landings
    assert records.leg_landing(db, H.SOCKET) == initial
    # Exact NULL-safe clocks and all three distinct reopen writers.
    assert not records.is_episode_settled(None, rules.current_episode(on), on)
    assert not records.is_episode_settled({**initial, "episode_settled": 0}, rules.current_episode(on), on)
    assert not records.is_episode_settled({**initial, "status": "running"}, rules.current_episode(on), on)
    assert records.is_episode_settled(initial, None, [])
    later = [session_row(mid="msg_next", last_input_at=H.T + 1)]
    assert not records.is_episode_settled(initial, rules.current_episode(later), later)
    known = {**initial, "result_input_uuid": H.I}
    assert records.is_episode_settled(known, (H.E, "msg_next"), on)
    assert not records.is_episode_settled(known, rules.current_episode(later), later)
    newer_session = [session_row(sid="ses_new", mid=H.I, created=H.T + 1)]
    assert not records.is_episode_settled(initial, rules.current_episode(newer_session), newer_session)
    assert meta.reopen_leg(H.SOCKET, expected_seq=1)["episode_settled"] == 0
    with db.write("meta") as tx:
        records.put_leg_landing(tx, initial)
    continued = {**found, "note": found["note"] + "\n## Continuation\nMore work.\n"}
    meta.feeds["records"].sockets[H.SOCKET] = continued
    plan = _Plan()
    meta._read_socket(H.SOCKET, plan, H.T + 3)
    assert plan.legs[H.SOCKET]["status"] == "running"
    reopen = plan.landings[H.SOCKET]
    assert reopen["event"] == "reopen" and reopen["row"]["episode_settled"] == 0
    assert apply_landing_plan(db, reopen)["episode_settled"] == 0
    with db.write("meta") as tx:
        records.put_leg_landing(tx, initial)
        index.put_leg(tx, {"socket": H.SOCKET, "program": H.P, "marker": "0:## Result", "attributed": "historical"})
    put_sessions(db, later[0])
    plan = _Plan()
    plan.sessions[H.E] = later[0]
    meta._reattribute(plan, H.T + 4)
    assert plan.legs[H.SOCKET]["status"] == "running"
    assert apply_landing_plan(db, plan.landings[H.SOCKET])["episode_settled"] == 0
    # Socket-read planning, not only reattribution, also notices a genuinely later NULL-input episode.
    with db.write("meta") as tx:
        records.put_leg_landing(tx, initial)
    judged = meta._judge_landing(found, later, leg)
    reopen = meta._plan_landing_change(H.SOCKET, found, judged, leg, H.T + 5)
    assert reopen["event"] == "reopen" and reopen["row"]["episode_settled"] == 0
    # A current attributed Result observed with the later input lands directly, rather than getting stuck open.
    found = {**found, "note": f"## Result\nResult execution: {H.E} · first input msg_next\nNew report.\n"}
    judged = meta._judge_landing(found, later, leg)
    assert judged["status"] == "done"
    landed = meta._plan_landing_change(H.SOCKET, found, judged, leg, H.T + 6)
    assert landed["event"] == "land" and landed["row"]["landing_source"] == "socket_boundary"
    assert apply_landing_plan(db, landed)["episode_settled"] == 0


def test_watch_collection_blocked_work_unknown_judge_deadline_none_and_advisory_non_dan(db):
    assert "collection_blocked" in watch.STUCK and "collection_blocked" not in watch.FORCED
    assert "stalled" not in watch.FORCED
    ids = ("cc-00000000-0000-4000-8000-000000000001",
           "agy-00000000-0000-4000-8000-000000000002", H.E)
    for sid in ids:
        for cls in ("job", "manager", "conductor", "standing", "unknown", None):
            for program, status in ((H.P, "running"), (H.P, "done"), (H.P, "sealed"), (None, None)):
                detail = {"class": cls, "program": program, "program_status": status, "version": 1,
                          "held": False, "boundary_at": H.T - 100}
                for subtype in ("work_unknown", "advisory", "other"):
                    reason = {"code": "collection_blocked", "subtype": subtype}
                    item = session_card.item(sid, 1, reason, raised_at=H.T - 3 * watch.DAY, detail=detail)
                    default = watch.default_for(item, source="card")
                    if subtype == "work_unknown":
                        expected = "dan" if cls == "manager" or (not program and cls in (None, "unknown")) else "owner"
                        assert default == {"how": expected}
                        n = watch.raise_item(db, item, source="card")
                        assert watch.judge(db, {n: detail}, at=H.T) == [n]
                        entry = next(row for row in watch.indexed(db) if row["n"] == n)
                        assert entry["judged"]["deadline"] is None and watch.deadline(entry) is None
                        with queue.edit(db, watch.ROLE) as doc:
                            doc["items"][str(n)]["judged"]["deadline"] = H.T - 1
                        entry = next(row for row in watch.indexed(db) if row["n"] == n)
                        assert watch.deadline(entry) is None
                        words = watch._owner_words(entry, {"to": "manager", "program": program}, by="fixture")
                        assert "observation fault" in words and "room session" in words
                        assert not any(token in words for token in ("--force", "48 h", "seat cancel", "terminal act"))
                        assert watch.final_abort(SimpleNamespace(store=db), at=H.T + 100 * watch.DAY) == []
                        watch.clear_item(db, item["key"], at=H.T)
                    elif subtype == "advisory":
                        expected = ({"how": "close", "force": False}
                                    if cls == "job" and (not program or status in ("done", "sealed")) else
                                    {"how": "dan"} if cls == "manager" else {"how": "owner"})
                        assert default == expected
                    else:
                        assert default == {"how": "owner"}
    # Historical labels remain displayable, without reintroducing a live forced-intake route.
    assert watch._reason_label({"code": "stalled", "subtype": "advisory"}) == "stalled (advisory)"
    assert watch._is_work_unknown("work_unknown")
    non_session = session_card.item(H.E, 1, {"code": "collection_blocked", "subtype": "work_unknown"},
                                    raised_at=H.T, detail={"class": "job", "program": H.P})
    non_session["key"][0] = "not a session"
    assert watch.default_for(non_session, source="card") == {"how": "dan"}


def test_stamp_rows_lg233_resolve_word_row_and_canonical_label_role_no_private_dicts(tmp_path, monkeypatch):
    import oc_stamp
    raw = json.loads(Path(oc_stamp.DEFAULT_ROLE_CODES_PATH).read_text(encoding="utf-8"))
    assert raw["audit_position_rows"] == ["AUDIT.findings", "AUDIT.adjudicator"]
    assert len(raw["declared_role_labels"]) == 24
    assert all("row_code" in alias for alias in raw["seat_role_aliases"].values())
    assert not hasattr(rules, "LEDGER_ROWS") and not hasattr(rules, "ROLE_NAMES")
    expected = {
        "conductor": "CONDUCTOR", "conductor fork": "CONDUCTOR.fork", "manager": "MANAGER",
        "helper": "HELPER", "quick helper": "HELPER", "subagent": "HELPER",
        "allocator": "MGR_TOOL.allocator", "allocator agent": "MGR_TOOL.allocator", "inbox agent": "MGR_TOOL.inbox",
        "fork / forklift": "FORKLIFT", "pre-pass / base": "PREPASS.base", "pre-pass fork": "PREPASS",
        "quick worker": "IMPL", "spike": "IMPL", "repair": "IMPL.repair", "repair leg": "IMPL.repair_chain",
        "spine planner": "READER.planner", "support planner": "READER.planner", "sidecar": "SURVEY.support",
        "parallelization sidecar": "SURVEY.support", "strictness pass": "AUDIT_SPEC.strictness",
        "audit shard": "AUDIT_WAVE.fill_shard", "whole-wave finder": "AUDIT_WAVE",
        "finder": "AUDIT.findings", "reviewer": "AUDIT.findings",
        "adjudicator / verdict": "AUDIT.adjudicator", "verdict": "AUDIT.adjudicator",
        "verdict author": "AUDIT.adjudicator", "fleet optimizer": "ANALYST.wallclock",
        "base": "PREPASS.base", "verdict writer": "AUDIT_WAVE.verdict_writer",
        "implementer": "IMPL.primary", "findings auditor": "AUDIT.findings",
        "whole_unit_auditor": "AUDIT_IMPL.single",
    }
    for word, code in expected.items():
        assert oc_stamp.resolve_word_row(word) == rules.word_row(word) == code
    for label, canonical in raw["declared_role_labels"].items():
        assert oc_stamp.canonical_label_role(label.lower() + " trailing words") == canonical
        assert rules.label_role(label.replace(" ", "_")) == canonical
    for unknown in ("", None, "unknown", "unregistered role"):
        assert oc_stamp.resolve_word_row(unknown) is None
        assert oc_stamp.canonical_label_role(unknown) is None
    before_projection = oc_stamp.descriptor_dict()
    path = tmp_path / "stamp_rows.json"
    changed = deepcopy(raw)
    changed["seat_role_aliases"]["fleet optimizer"]["row_code"] = "ANALYST.test_runner"
    changed["declared_role_labels"]["NEW LABEL"] = "IMPLEMENTER"
    path.write_text(json.dumps(changed), encoding="utf-8")
    monkeypatch.setattr(oc_stamp, "DEFAULT_ROLE_CODES_PATH", path)
    assert rules.word_row("fleet optimizer") == "ANALYST.test_runner"
    assert rules.label_role("new label with details") == "IMPLEMENTER"
    assert oc_stamp.descriptor_dict() == before_projection  # Tail Pkt 3's read-only projection is unchanged.
    changed["seat_role_aliases"]["fleet optimizer"]["row_code"] = "not a registered row"
    path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(oc_stamp.InvalidRoleCodesConfig, match="row_code"):
        oc_stamp.resolve_word_row("fleet optimizer")
