"""W1-F2b P2: real App readers consume the real Room, not host-role guesses."""
import scratch_settings  # noqa: F401 -- isolate the Library before App imports

import ast
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from test_w1e_guard7_and_cards import PROGRAM, T0, execution, room_app  # noqa: F401
from test_w1e_room_readers import claude_record, neon_record
from test_claude_list import full
from test_universe_inventory import FakeOpenCode
from engine.meta import index, rules
from fixtures.w1_fixtures import make_card1, make_meta_store
from opencode_programs import OpenCodePrograms, Unavailable, opencode_row, program_rows
import pane_room


ROOT = Path(__file__).resolve().parents[2]


def seed_session(rig, sid, *, number=72, kind=None, role="worker", parent=None,
                 labels=None, phase="running", created=None):
    """Use the same Store/index/card factories as the sibling Room acceptance rig."""
    created = rig.now - 60 if created is None else created
    labels = {"program": PROGRAM, **(labels or {})}
    if kind is not None:
        labels.setdefault("kind", kind)
    if number is not None:
        labels.setdefault("conductor_n", number)
    card = make_card1(
        sid, program=PROGRAM, parent=parent, role=role, labels=labels, phase=phase,
        lifetime_class="conductor" if kind == "conductor" or labels.get("standing_role") == "conductor"
        else "job", updated_at=rig.now,
    )
    seed = make_meta_store(sessions=[{
        "id": sid, "backend": rules.backend_of(sid), "program": PROGRAM, "parent": parent,
        "conductor": parent, "kind": kind, "role": role, "title": "Fixture session",
        "created": created, "recency": created,
        "facts": {"card1": card, "labels": labels, "metadata": labels},
    }], now=rig.now)
    try:
        row = index.session(seed, sid)
        with rig.writer.write("meta") as tx:
            index.put_sessions(tx, [row])
    finally:
        seed.close()


def bind_conductors(rig, *pairs):
    """W4-A: the one tenure authority is ``seats_tenures``, never the retired meta copy."""
    from engine.seats import tenures as seated
    from fixtures.w1_fixtures import put_tenures
    seated.ensure(rig.writer)
    with rig.writer.write("seats") as tx:
        put_tenures(tx, PROGRAM, [
            {"number": number, "session": sid, "state": "running"}
            for number, sid in pairs
        ])


def native_opencode(sid, *, created=T0 - 60, metadata=None):
    """Deliberately no agent and no metadata.kind unless the caller supplies them."""
    return {
        "id": sid, "title": "Fixture OpenCode session",
        "time": {"created": created * 1000, "updated": created * 1000},
        **({"metadata": metadata} if metadata is not None else {}),
    }


def field_errors(actual, expected, label):
    errors = []
    for key, value in expected.items():
        if key not in actual:
            errors.append(f"{label}: missing {key}")
        elif actual[key] != value:
            errors.append(f"{label}: {key} is {actual[key]!r}; expected {value!r}")
    return errors


def observation_errors(answer, status, backends, label):
    observation = answer.get("observation")
    if not isinstance(observation, dict):
        return [f"{label}: missing observation"]
    errors = field_errors(observation, {"status": status}, label)
    if not isinstance(observation.get("asOf"), (float, int)) or isinstance(observation.get("asOf"), bool):
        errors.append(f"{label}: asOf is not an observation timestamp")
    coverage = observation.get("coverage")
    if not isinstance(coverage, dict) or not set(backends) <= coverage.keys():
        errors.append(f"{label}: missing backend coverage")
    elif status == "current" and any(coverage[backend] != "ok" for backend in backends):
        errors.append(f"{label}: current observation has degraded coverage")
    reasons = observation.get("reasons")
    if status == "current":
        if reasons != []:
            errors.append(f"{label}: current observation must have reasons == []")
    elif not isinstance(reasons, list) or not reasons or not all(isinstance(r, str) and r.strip() for r in reasons):
        errors.append(f"{label}: degraded observation lost its concrete reasons")
    return errors


def test_neon_and_claude_conductors_project_slot_and_display_role_from_room(room_app):
    rig = room_app
    rig.program()
    neon, opus, oc, fork = (
        execution("antigravity", 72), execution("claude", 69),
        execution("opencode", 12), execution("opencode", 13),
    )
    seed_session(rig, neon, labels={"standing_role": "conductor", "row": "CONDUCTOR", "registry_n": 72})
    bind_conductors(rig, (72, neon))
    wire = neon_record(neon, role="worker")
    wire["labels"].pop("kind", None)
    wire["labels"].update(standing_role="conductor", row="CONDUCTOR", registry_n=72)
    assert wire["role"] == "worker" and "kind" not in wire["labels"]
    wire_before = deepcopy(wire)
    facade, host = rig.facade(neon_rows=[wire])
    follower = facade.claude_list
    follower.request_view("all")
    follower.follow()  # Real _fill, Room sessions, native enrichment and publication.
    assert follower.snapshot is not None and follower.last_error is None
    assert follower._places_complete is True
    before_ids = set(follower.rows)

    # The Opus Conductor is born after _fill, with no native record at all.
    seed_session(rig, opus, number=69, kind="conductor", role="conductor",
                 labels={"row": "CONDUCTOR"})
    seed_session(rig, oc, number=12, role="CONDUCTOR", labels={"row": "CONDUCTOR"})
    seed_session(rig, fork, number=12, kind="fork", role="worker", parent=oc,
                 labels={"fork_source": "conductor", "fork": True})
    bind_conductors(rig, (12, oc), (69, opus), (72, neon))
    rig.event(opus)
    assert opus not in before_ids and opus not in host.rows
    rig.clear_calls()
    follower.follow()
    assert follower.last_error is None
    assert rig.calls["changes"] and any(
        event.get("session") == opus for _, _, answer in rig.calls["changes"] for event in answer["items"]
    ), "Opus must arrive through the actual post-fill Room changes boundary"
    assert not [kw for _, kw, _ in rig.calls["sessions"] if kw.get("backend")], (
        "This witness must use an incremental arrival, not a second full inventory fill"
    )
    rows, _ = full(facade, view="all")
    by_execution = {row["executionId"]: row for row in rows}
    assert {neon, opus} <= by_execution.keys()
    errors = []
    for sid, number in ((neon, 72), (opus, 69)):
        row = by_execution[sid]
        errors.extend(field_errors(row, {"displayRole": "conductor"}, sid))
        errors.extend(field_errors(row.get("lineage") or {}, {"kind": "conductor", "conductorN": number}, sid))
    assert wire == wire_before, "The App must not mutate the native wire record"

    native = [native_opencode(oc), native_opencode(fork, metadata={
        "program": PROGRAM, "kind": "fork", "fork_source": "conductor", "conductor_n": 12,
    })]
    assert "agent" not in native[0] and "metadata" not in native[0]
    room = rig.room()
    try:
        places = {sid: room.session(sid, index_only=True)["data"] for sid in (oc, fork)}
    finally:
        room.store.close()
    # Exercise the sole row builder as well as both real callers of that builder.
    direct = opencode_row(native[0], {row["id"]: row for row in native}, places[oc])
    built = program_rows(native, set(), places=places)
    reader = OpenCodePrograms(request=FakeOpenCode(native), clock=lambda: rig.now,
                              spawn=lambda work: work(), universe_state=rig.evidence)
    snapshot = reader._read_snapshot(5.0)
    assert snapshot["room_error"] is None and snapshot["result"] is not None
    for label, browser_rows in (
        ("opencode_row", [direct]), ("program_rows", built),
        ("OpenCodePrograms._read_snapshot", snapshot["result"]["sessions"]),
    ):
        by_id = {row["id"]: row for row in browser_rows}
        assert oc in by_id
        errors.extend(field_errors(by_id[oc], {"kind": "conductor", "conductorN": 12}, label))
        if fork in by_id:
            errors.extend(field_errors(by_id[fork], {"conductorFork": True, "conductorN": 12}, f"{label} fork"))
            if by_id[fork].get("kind") == "conductor":
                errors.append(f"{label}: a Conductor fork was promoted")
    assert not errors, "\n".join(errors)


def test_codebook_workers_and_conductor_forks_keep_non_conductor_roles(room_app):
    rig = room_app
    rig.program()
    base = execution("antigravity", 172)
    seed_session(rig, base, labels={"standing_role": "conductor", "registry_n": 72})
    bind_conductors(rig, (72, base))
    cases = []
    for n, stamp in enumerate(("RECON_FALLBACK", "IMPL.code", "MGR_TOOL.desk_report")):
        sid = execution("antigravity", 200 + n)
        kind = "desk_report" if stamp == "MGR_TOOL.desk_report" else "seat"
        seed_session(rig, sid, kind=kind, role=stamp, parent=base, labels={"row": stamp})
        native = neon_record(sid)
        native["labels"].pop("conductor_n", None)
        cases.append((sid, native, "worker"))
    fork = execution("antigravity", 210)
    seed_session(rig, fork, kind="fork", parent=base, labels={"fork_source": "conductor", "fork": True})
    native_fork = neon_record(fork)
    native_fork["labels"].update(kind="fork", fork_source="conductor", fork=True)
    native_fork["labels"].pop("conductor_n", None)
    cases.append((fork, native_fork, "conductor-fork"))
    facade, _ = rig.facade()
    errors = []
    room = rig.room()
    try:
        for sid, native, expected_role in cases:
            item = room.session(sid, index_only=True)["data"]
            place = facade.claude_list._room_place(item)
            synthesized = facade.claude_list._room_to_record(item)
            merged = facade.claude_list._merge_room_host(item, native)
            for label, record in (
                (("merged fork" if sid == fork else "merged worker"), merged),
                *([("Room-only worker", synthesized)] if sid != fork else []),
            ):
                assert record["role"] != "conductor", f"{label}: the codebook worker guard regressed"
                assert facade._display_role(record) == expected_role
                lineage = facade._lineage(record, place)
                assert lineage and lineage["kind"] != "conductor"
                errors.extend(field_errors(lineage, {"conductorN": 72}, f"{label} {sid}"))
                if sid == fork:
                    errors.extend(field_errors(lineage, {"kind": "seat", "conductorFork": True}, label))
    finally:
        room.store.close()
    assert not errors, "\n".join(errors)


def test_server_envelopes_expose_explicit_observation_status_and_coverage(room_app):
    rig = room_app
    rig.program()
    neon, oc = execution("antigravity", 372), execution("opencode", 312)
    seed_session(rig, neon, labels={"standing_role": "conductor"})
    seed_session(rig, oc, kind="conductor", role="conductor", number=12)
    bind_conductors(rig, (12, oc), (72, neon))
    facade, _ = rig.facade(neon_rows=[neon_record(neon)])
    follower = facade.claude_list
    follower.request_view("all")
    follower.follow()
    assert follower.snapshot is not None and follower.last_error is None
    reader = OpenCodePrograms(request=FakeOpenCode([native_opencode(oc)]), clock=lambda: rig.now,
                              spawn=lambda work: work(), universe_state=rig.evidence)
    healthy = reader._read_snapshot(5.0)
    assert healthy["room_error"] is None
    errors = observation_errors(follower._envelope(follower.snapshot, "all"), "current",
                                ("claude", "antigravity"), "healthy Claude envelope")
    errors.extend(observation_errors(healthy["result"], "current", ("opencode",), "healthy OpenCode snapshot"))

    # A source can become silent without producing any session event.
    with rig.writer.write("meta") as tx:
        index.set_silent(tx, "antigravity", "Fixture Antigravity feed is silent", now=rig.now)
    follower.follow()
    assert follower.snapshot.records.get(neon) is not None
    errors.extend(observation_errors(follower._envelope(follower.snapshot, "all"), "stale",
                                     ("claude", "antigravity"), "retained silent-backend rows"))

    def http_error(path, timeout):
        raise Unavailable("Fixture OpenCode HTTP returned 503")

    reader.request = http_error
    degraded = reader._read_snapshot(5.0)
    assert degraded["result"]["sessions"], "Room rows must remain available during native HTTP failure"
    errors.extend(observation_errors(degraded["result"], "stale", ("opencode",), "degraded OpenCode HTTP"))

    # No cached rows and no readable native inventory is unknown, never a quiet success.
    for sid in (neon, oc):
        rig.remove_session(sid)
    with rig.writer.write("meta") as tx:
        for backend in ("claude", "antigravity", "opencode"):
            index.set_silent(tx, backend, "Fixture backend has no current observation", now=rig.now)
    empty_facade, _ = rig.facade()
    empty_facade.claude_list.request_view("all")
    empty_facade.claude_list.follow()
    empty_follower = empty_facade.claude_list
    assert empty_follower.snapshot is not None and not empty_follower.rows
    errors.extend(observation_errors(empty_follower._envelope(empty_follower.snapshot, "all"), "unknown",
                                     ("claude", "antigravity"), "initial silent Room"))
    empty_reader = OpenCodePrograms(request=http_error, clock=lambda: rig.now,
                                    spawn=lambda work: work(), universe_state=rig.evidence)
    unknown = empty_reader._read_snapshot(5.0)
    assert unknown["result"] is not None and unknown["result"]["sessions"] == []
    errors.extend(observation_errors(unknown["result"], "unknown", ("opencode",), "empty silent OpenCode Room"))
    assert not errors, "\n".join(errors)


def test_view_week_includes_running_program_conductor_older_than_window(room_app):
    rig = room_app
    rig.program()
    rig.evidence.settings = replace(rig.settings, view_window_days=7, idle_unsealed_days=1)
    old = rig.now - 14 * 86400
    claude, oc, active = execution("claude", 469), execution("opencode", 412), execution("opencode", 413)
    seed_session(rig, claude, number=69, kind="conductor", role="conductor", phase="done", created=old)
    seed_session(rig, oc, number=72, kind="conductor", role="conductor", phase="done", created=old)
    # An active program need not have its Conductor's own turn open or a recent creation stamp.
    seed_session(rig, active, number=72, kind="worker", role="worker", parent=oc,
                 phase="recovering", created=old)
    bind_conductors(rig, (69, claude), (72, oc))
    room = rig.room()
    try:
        running = room.programs(running=True)
        assert any(item["program"] == PROGRAM for item in running["items"])
    finally:
        room.store.close()
    facade, _ = rig.facade([claude_record(claude, role="conductor", age=14 * 86400)])
    follower = facade.claude_list
    follower.request_view("week")
    follower.follow()
    assert follower.last_error is None and follower.snapshot is not None
    rows, _ = full(facade, view="week")
    errors = [] if claude in {row["executionId"] for row in rows} else [
        "ClaudeList._membership: the running program's 14-day-old Conductor is absent from week"
    ]
    rig.clear_calls()
    reader = OpenCodePrograms(
        request=FakeOpenCode([native_opencode(sid, created=old) for sid in (oc, active)]),
        clock=lambda: rig.now, spawn=lambda work: work(), universe_state=rig.evidence,
    )
    snapshot = reader._read_snapshot(5.0)
    assert snapshot["result"] is not None and snapshot["room_error"] is None
    assert oc in {row["id"] for row in snapshot["result"]["sessions"]}
    if not any(kwargs.get("running") is True for _, kwargs, _ in rig.calls["programs"]):
        errors.append("OpenCodePrograms._read_snapshot: never reads Room.programs(running=True)")
    if not any(args == (PROGRAM,) and kwargs.get("sessions") is True
               for args, kwargs, _ in rig.calls["program"]):
        errors.append("OpenCodePrograms._read_snapshot: did not drain this active pre-window program's members")
    tree = ast.parse((ROOT / "transcription-pane" / "opencode_programs.py").read_text(encoding="utf-8"))
    if any(isinstance(node, ast.Tuple) and all(isinstance(v, ast.Constant) for v in node.elts)
           and tuple(v.value for v in node.elts) == ("starting", "running", "waiting") for node in ast.walk(tree)):
        errors.append("opencode_programs.py: literal ('starting', 'running', 'waiting') remains")
    assert not errors, "\n".join(errors)


def test_pane_room_drain_programs_pages_and_discards_partial_on_error(room_app):
    drain = getattr(pane_room, "drain_programs", None)
    assert callable(drain), "W1-F2b requires pane_room.drain_programs; the public paged reader is absent"
    rig = room_app
    for n in range(3):
        core = f"PAGE{n:02d}"
        rig.program(core)
        sid = execution("opencode", 500 + n)
        rig.session(sid, program=f"[ap:{core}]", phase="running")
    room = rig.room()
    try:
        first = room.programs(running=True, limit=2)
        assert first["has_more"] and first["next_cursor"]
        last = room.programs(running=True, limit=2, cursor=first["next_cursor"])
        assert not last["has_more"]
        items, answer = drain(room, running=True, page_size=2)
        assert items == first["items"] + last["items"] and answer == last
    finally:
        room.store.close()

    failure = {**last, "ok": False, "items": None, "error": {"code": "unreadable", "message": "Page 2 unreadable"}}
    duplicate = {**last, "has_more": True, "next_cursor": first["next_cursor"]}

    class Pages:
        def __init__(self, second):
            self.second, self.calls = second, []

        def programs(self, **kwargs):
            self.calls.append(kwargs)
            if len(self.calls) > 2:
                pytest.fail("drain_programs followed a repeated cursor instead of discarding partial results")
            return first if len(self.calls) == 1 else self.second

    for second in (failure, duplicate):
        pages = Pages(second)
        items, answer = drain(pages, running=True, page_size=2)
        assert items == [] and answer == second
        assert pages.calls == [
            {"running": True, "limit": 2, "cursor": None},
            {"running": True, "limit": 2, "cursor": first["next_cursor"]},
        ]
