"""Immutable H19 P5 acceptance tests for the Stage 2 structured-reason track.

The single-advisory seed test checks the actual readback effect, not merely a
False return or the presence of a new helper. Broad planted static guards stay
with P6; only the explicitly contracted seed-path anti-shim check lives here.
"""
from __future__ import annotations

import ast
import copy
from concurrent.futures import Future
import inspect
import json
import textwrap
from types import SimpleNamespace as NS

import pytest


SID = "cc-264034ef-5869-4883-96a3-67129eb9dfbe"
OTHER = "cc-364034ef-5869-4883-96a3-67129eb9dfbe"
PROGRAM = "[ap:PROG01]"
SOCKET = "[ap:SOCK01]"
END = ("fresh_socket_gone", "force_closed", "trimmed", "forgotten", "archived", "launch_failed", "no_native_id")
PROBLEMS = ("conflicting_programs", "invalid_socket_handle", "invalid_program_handle", "duplicate_session_id",
            "missing_card", "card_unreadable", "registry_mismatch", "stale_source", "unknown_backend")
ROOM_ERRORS = ("invalid_argument", "not_found", "unknown_coverage", "copy_unavailable", "operation_failed",
               "mark_migration_pending", "mail_not_live", "conflict", "unauthorized", "invalid_transition")
HOLD_REFUSALS = ("unknown_coverage", "sealed", "retired", "not_live", "unheld", "not_holder")
POLICY_ERRORS = ("not_indexed", "workflowy_unreadable", "stage_config_missing", "stage_config_unparseable",
                 "root_policy_unparseable", "stale_workflowy_unreadable")


def wire_reason(code, subtype=None, detail=None):
    """An input fixture for the published wire shape, not a second production validator."""
    return {"code": code, "subtype": subtype, "detail": detail}


def watch_item(code, subtype=None, *, subject=SID, detail=None):
    return {"key": [subject, 1, {"code": code, "subtype": subtype}],
            "reason": wire_reason(code, subtype), "raised_at": 100.0,
            "detail": detail or {"class": "job"}, "disposed": None}


def assert_seed_has_no_colon_reason_shim():
    """Inspect the seed and its local helper closure, permitting unrelated memo-key colons."""
    from engine.meta import closes
    pending, seen = [closes.Close._seed], set()
    while pending:
        function = pending.pop()
        if function in seen:
            continue
        seen.add(function)
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
        body = tree.body[0].body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            body.pop(0)  # A historical explanation in a docstring is not an executable shim.
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "advisory:background_level_unknown" not in node.value
            if isinstance(node, ast.Call):
                called = node.func
                name = called.id if isinstance(called, ast.Name) else called.attr if isinstance(called, ast.Attribute) else ""
                assert name not in ("normalize_legacy_reason", "normalize_legacy_item")
                if isinstance(called, ast.Attribute) and called.attr in ("split", "partition", "rsplit", "rpartition"):
                    assert not any(isinstance(arg, ast.Constant) and arg.value == ":" for arg in node.args)
                if (isinstance(called, ast.Attribute) and called.attr == "join"
                        and isinstance(called.value, ast.Constant) and called.value.value == ":"):
                    fields = {value.slice.value for value in ast.walk(node) if isinstance(value, ast.Subscript)
                              and isinstance(value.slice, ast.Constant) and isinstance(value.slice.value, str)}
                    assert not {"code", "subtype"} <= fields, "The seed path must not join a colon-packed reason"
                if isinstance(called, ast.Name):
                    helper = getattr(closes, name, None)
                    if inspect.isfunction(helper) and helper.__module__ == closes.__name__:
                        pending.append(helper)
            if isinstance(node, (ast.JoinedStr, ast.BinOp)):
                constants = [value.value for value in ast.walk(node)
                             if isinstance(value, ast.Constant) and isinstance(value.value, str)]
                fields = {value.slice.value for value in ast.walk(node) if isinstance(value, ast.Subscript)
                          and isinstance(value.slice, ast.Constant) and isinstance(value.slice.value, str)}
                assert not ({"code", "subtype"} <= fields and any(":" in value for value in constants)), (
                    "The seed path must not rebuild a colon-packed reason")


@pytest.mark.parametrize("transport", ["synchronous", "future"])
def test_seed_starts_one_readback_for_one_structured_advisory_without_a_legacy_shim(monkeypatch, transport):
    import session_card
    from engine.meta import closes, index
    from engine.store import Store

    calls = []
    future = Future()
    if transport == "future":
        def begin(sid, **kwargs):
            calls.append((sid, kwargs))
            return future
        door = NS(begin_seed_readback=begin)
    else:
        def begin(sid, **kwargs):
            calls.append((sid, kwargs))
            return {"ok": True}
        door = NS(seed_readback=begin)

    def archive_only(*args, **kwargs):
        raise AssertionError("A seed readback must not normalize a legacy colon string")

    monkeypatch.setattr(session_card, "normalize_legacy_reason", archive_only, raising=False)
    monkeypatch.setattr(session_card, "normalize_legacy_item", archive_only, raising=False)
    card = {"id": SID, "runtime": "claude", "generation": 1, "version": 3,
            "work_revision": 7, "episode": {"state": "none"},
            "work": {"advisories": ["background_level_unknown"]}}
    assessment = {"work": {"settlement_blockers": [
        wire_reason("advisory", "background_level_unknown", {"message": "背景工作尚未读回"})]}}
    with Store.memory() as store:
        index.ensure(store)
        close = closes.Close(store, door=door)
        assert close._seed({"id": SID}, card, assessment, 100.0) is True
        assert calls == [(SID, {"generation": 1})], "The structured advisory must actually start the readback"
        if transport == "future":
            assert close._seed_pending[(SID, 1)] is future
        assert close._seed({"id": SID}, card, assessment, 101.0) is False
        assert len(calls) == 1
        card["work_revision"] = 8
        assert close._seed({"id": SID}, card, assessment, 102.0) is True
        assert len(calls) == 2
        # The existing seed guards still require exactly that one advisory.
        for blockers in (
            [], [wire_reason("advisory", "another_advisory")],
            [wire_reason("advisory", "background_level_unknown"), wire_reason("work_unknown")],
        ):
            card["work_revision"] += 1
            assert close._seed({"id": SID}, card, {"work": {"settlement_blockers": blockers}}, 103.0) is False
        assert len(calls) == 2
    assert_seed_has_no_colon_reason_shim()


def test_close_projection_raises_and_clears_a_structured_collection_blocked_item(monkeypatch):
    from engine.meta import closes, items
    from engine.seats import watch
    from fixtures.w1_fixtures import make_card1, make_meta_store

    with make_meta_store(sessions=[make_card1(SID)]) as store:
        monkeypatch.setattr(items, "detail_of", lambda meta, row: {"class": "job"})
        meta = NS(store=store)
        blocked = {"generation": 1, "code": "own_turn", "raised_at": 100.0}
        closes._remember(store, "blocked:" + SID, blocked, 100.0)
        items.project_closes(meta, [SID], host_health={}, now=101.0)
        found = watch.indexed(store, source="program_core")
        assert len(found) == 1
        entry = found[0]["item"]
        assert entry["reason"] == wire_reason("collection_blocked", "own_turn")
        assert entry["key"] == [SID, 1, {"code": "collection_blocked", "subtype": "own_turn"}]
        number = found[0]["n"]
        items.project_closes(meta, [SID], host_health={}, now=102.0)
        assert [row["n"] for row in watch.indexed(store, source="program_core")] == [number]
        closes._remember(store, "blocked:" + SID, {}, 103.0)
        items.project_closes(meta, [SID], host_health={}, now=104.0)
        assert watch.indexed(store, source="program_core") == []


@pytest.mark.parametrize("code,subtype,detail,expected", [
    ("stalled", "advisory", {"class": "job"}, {"how": "close", "force": False}),
    ("stalled", "own_turn", {"class": "job"}, {"how": "close", "force": True}),
    ("work_unknown", None, {"class": "job", "program": PROGRAM}, {"how": "owner"}),
    ("work_unknown", None, {"class": "manager"}, {"how": "dan"}),
    ("close_stuck", None, {"class": "job"}, {"how": "dan"}),
    ("hold_orphaned", None, {"class": "job"}, {"how": "release"}),
])
def test_watch_default_routes_by_reason_code_and_subtype(code, subtype, detail, expected):
    from engine.seats import watch
    entry = watch_item(code, subtype, detail=detail)
    assert watch.default_for(entry, source="program_core") == expected


def test_watch_key_serialization_canonicalizes_the_dict_in_slot_two_without_adding_a_slot():
    from engine.seats import watch
    a = [SID, 1, {"code": "collection_blocked", "subtype": "own_turn"}]
    b = [SID, 1, {"subtype": "own_turn", "code": "collection_blocked"}]
    assert watch.key_text(a) == watch.key_text(b)
    assert json.loads(watch.key_text(a)) == a
    assert len(json.loads(watch.key_text(a))) == 3


def test_watch_reopen_and_stuck_consume_structured_reasons():
    import session_card
    from engine.seats import watch
    from engine.store import Store

    with Store.memory() as store:
        first = watch.raise_item(store, watch_item("stalled", "own_turn"), source="program_core")
        second = watch.raise_item(store, watch_item("close_stuck", subject=OTHER), source="program_core")
        assert watch.stuck(store) == {SID}
        for number in (first, second):
            watch.dispose(store, number, by=session_card.decider("watch_seat", "item"), how="dan", at=101.0)
        assert watch.reopen(store, {}, at=102.0 + watch.TERM) == [first]


def test_watch_work_unknown_deadline_and_owner_card_use_the_dict_key_slot():
    from engine.seats import watch
    entry = {"n": 4, "item": watch_item("work_unknown", detail={"class": "job", "program": PROGRAM}),
             "source": "program_core", "default": {"how": "owner"}}
    assert watch.deadline(entry) is None
    words = watch._owner_words(entry, {"to": "manager", "program": PROGRAM, "session": None}, by="the keeper")
    assert "observation fault" in words
    assert "seat cancel" not in words and "seat close" not in words
    other = {**entry, "item": watch_item("stalled", "own_turn")}
    assert watch.deadline(other) == 100.0 + watch.FINAL_S


def test_meta_reason_and_problem_vocabularies_are_closed_structured_exports():
    from engine.meta import views
    assert getattr(views, "END_REASONS", None) == END
    assert getattr(views, "PROBLEM_CODES", None) == PROBLEMS
    value = views.problem_obj("conflicting_programs", {"message": "两个程序", "programs": [PROGRAM, "[ap:PROG02]"]})
    assert value["code"] == "conflicting_programs"
    assert value["detail"]["message"] == "两个程序"
    json.dumps(value)


def test_meta_socket_conflict_is_a_problem_object_at_its_source():
    from engine.meta import Meta
    from fixtures.w1_fixtures import make_card1, make_meta_store
    with make_meta_store(sessions=[
        make_card1(SID, socket=SOCKET, program=PROGRAM),
        make_card1(OTHER, socket=SOCKET, program="[ap:PROG02]"),
    ]) as store:
        view = Meta(store, feeds={}).socket(SOCKET, index_only=True)
        assert view.problems
        assert all(isinstance(value, dict) and value.get("code") in PROBLEMS for value in view.problems)
        assert "conflicting_programs" in {value["code"] for value in view.problems}


def test_room_error_hold_and_policy_codes_are_the_exact_closed_exports():
    from engine import room
    assert getattr(room, "ROOM_ERROR_CODES", None) == ROOM_ERRORS
    assert getattr(room, "HOLD_REFUSAL_CODES", None) == HOLD_REFUSALS
    assert getattr(room, "POLICY_ERROR_CODES", None) == POLICY_ERRORS


def test_room_answer_rejects_an_unregistered_error_code():
    from engine.room import Room
    from engine.store import Store
    with Store.memory() as store:
        room = Room.over(store, meta=NS(_coverage=lambda: {}), clock=lambda: 100.0)
        with pytest.raises(ValueError):
            room._answer(error=("unregistered_code", "An arbitrary display message"))


@pytest.mark.parametrize("refusal", HOLD_REFUSALS)
def test_room_holds_emits_the_closed_refusal_code_independently_of_display_prose(monkeypatch, refusal):
    from engine.meta import rules
    from engine.room import Room
    from engine.store import Store

    current = {"session": OTHER, "number": 2}
    statuses = {
        "unknown_coverage": rules.ConductorStatus.UNKNOWN,
        "sealed": rules.ConductorStatus.SEALED,
        "retired": rules.ConductorStatus.LIVE,
        "not_live": rules.ConductorStatus.NOT_LIVE,
        "unheld": rules.ConductorStatus.NO_ROW,
        "not_holder": rules.ConductorStatus.LIVE,
    }
    holder = current if refusal in ("retired", "not_holder") else None
    reading = NS(status=statuses[refusal], tenure=holder, why="当前权限无法确认")
    tenures = [{"session": SID, "number": 1}, current] if refusal == "retired" else [current] if holder else []
    view = NS(coverage={}, tenures=tenures)
    # The typed tenure reader, not ProgramView.tenures, now owns the retired-holder lookup.
    meta = NS(_coverage=lambda: {}, program=lambda *args, **kwargs: view,
              _read_seats_tenures=lambda **kwargs: [row for row in tenures if row["session"] == kwargs["session"]])
    monkeypatch.setattr(rules, "acting_conductor", lambda program: reading)
    with Store.memory() as store:
        answer = Room.over(store, meta=meta, clock=lambda: 100.0).holds(PROGRAM, session=SID, index_only=True)
        assert answer["data"]["ok"] is (None if refusal == "unknown_coverage" else False)
        assert answer["data"].get("refusal_code") == refusal
        assert isinstance(answer["data"]["refusal"], str)


@pytest.mark.parametrize("code", POLICY_ERRORS)
def test_room_policy_exposes_the_closed_policy_error_code_not_a_parsed_sentence(code):
    from engine.room import Room
    from engine.store import Store

    record = {
        "kind": "full", "policy": None, "policy_json": None, "policy_coverage": code,
        "policy_last_error": "策略读取不可用", "policy_as_of": 99.0, "policy_source": "stage_config",
        "stage_config_handle": "[ap:STAGE1]", "policy_revision": "fixture revision", "superseded_root_policy": 0,
    }
    if code == "stale_workflowy_unreadable":
        record.update(policy={"model": "fixture"}, policy_json={"model": "fixture"})
    # W6-Engine-Typed keeps the closed presentation vocabulary but retires the live Workflowy policy read.
    # Exercise every code at that presentation seam, and exercise the reachable typed reads separately below.
    status = "stale" if code == "stale_workflowy_unreadable" else "unknown"
    with Store.memory() as store:
        answer = Room.over(store, meta=NS(_coverage=lambda: {}), clock=lambda: 100.0)._typed_policy_answer(
            record, status=status, coverage={"index": code}, reason=record["policy_last_error"])
        assert answer["data"].get("policy_error_code") == code
        assert answer["data"]["observation"]["status"] == status
        if status == "unknown":
            assert answer["error"] == {"code": "unknown_coverage", "message": record["policy_last_error"]}
        else:
            assert answer["ok"] is True


@pytest.mark.parametrize("code", ("not_indexed", "workflowy_unreadable", "stage_config_missing", None))
def test_room_policy_reads_typed_authority_without_legacy_fallback(monkeypatch, code):
    from engine.meta import index
    from engine.prog import ProgRecords
    from engine.room import Room
    from engine.store import Store, StoreError

    calls = []

    def legacy(*args, **kwargs):
        raise AssertionError("Room.policy must not read a retired Workflowy or Meta policy source")

    def program_config(store, program):
        calls.append(program)
        if code == "workflowy_unreadable":
            raise StoreError("策略读取不可用")
        if code == "stage_config_missing":
            return None
        return NS(body={"kind": "full", "policy": {"model": "fixture"}, "policy_source": "stage_config",
                        "stage_config_handle": "[ap:STAGE1]", "policy_revision": "fixture revision"},
                  updated_at=99.0, version=1)

    monkeypatch.setattr(index, "program", legacy)
    monkeypatch.setattr(ProgRecords, "engine_typed_migrated_at",
                        staticmethod(lambda store: None if code == "not_indexed" else 99.0))
    monkeypatch.setattr(ProgRecords, "program_config", staticmethod(program_config))
    with Store.memory() as store:
        room = Room.over(store, meta=NS(_coverage=lambda: {}, _fresh_policy=legacy), clock=lambda: 100.0)
        answer = room.policy(PROGRAM, fresh=code != "not_indexed", index_only=code == "not_indexed")
        assert answer["data"]["policy_error_code"] == code
        assert calls == ([] if code == "not_indexed" else [PROGRAM])
        if code is None:
            assert answer["ok"] is True
            assert answer["data"]["policy"] == {"model": "fixture"}
            assert answer["data"]["observation"]["source"] == "prog_records"
        else:
            assert answer["ok"] is False
            assert answer["error"]["code"] == "unknown_coverage"
            assert answer["error"]["message"]


def test_room_resolve_carries_a_machine_reason_for_an_unheld_role():
    from engine.room import Room
    from engine.store import Store
    with Store.memory() as store:
        answer = Room.over(store, meta=NS(_coverage=lambda: {})).resolve("role:allocator", index_only=True)
        assert answer["data"]["status"] == "unheld"
        assert answer["data"].get("reason_code") == "unheld"


def test_turn_end_preserves_display_reasons_from_the_structured_phase_producer(monkeypatch):
    import seat_turn
    import session_card as sc
    assert hasattr(sc, "phase_reason_codes"), "H19 requires the structured producer behind phase_reasons"
    card = sc.card(id=SID, runtime="claude", generation=1,
                   process={"state": "alive", "ready": True}, turn={"state": "in_progress"},
                   episode={"state": "open"},
                   work={"coverage": "complete", "wake": "none", "native_idle": True},
                   schedule={"coverage": "complete"})
    monkeypatch.setattr(seat_turn, "_stored_evidence", lambda *args, **kwargs: {})
    monkeypatch.setattr(seat_turn, "_watched", lambda sid: 0)
    before = copy.deepcopy(card)
    result = seat_turn.turn_end(SID, record=card)
    assert result.reasons == tuple(sc.phase_reasons(card))
    assert result.reasons and all(isinstance(line, str) for line in result.reasons)
    codes = sc.phase_reason_codes(card)
    assert all(isinstance(value, dict) and value["code"] in sc.DIAG_CODES for value in codes)
    assert card == before
