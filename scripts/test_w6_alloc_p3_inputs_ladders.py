"""Immutable W6A-P3: SQLite-first inputs and caller-scoped ladder semantics."""
from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path

import pytest

from test_w6_alloc_p1_store import NOW, P, Q, R, api, call, database, hold, insert, need, queue, rows
from test_w6_alloc_p2_room_cli import Mirror, finish, items, unwrap


class QueueMirror(Mirror):
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, *a, **kw):
        raise AssertionError("Queue mutations must not read a Workflowy YAML authority")


@pytest.mark.parametrize("offline", [False, True])
def test_queue_edit_commits_SQLite_before_any_mirror_and_survives_mirror_failure(tmp_path, monkeypatch, offline):
    import oc_allocator_queue as adapter
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        class CommitWitness(QueueMirror):
            async def edit_note(self, *a, **kw):
                assert rows(store, "alloc_queue")[0]["note"] == "Dan changes the queue note."
                return await super().edit_note(*a, **kw)
        wf = CommitWitness(store, fail=offline)
        finish(adapter.edit(wf, P, {"note": "Dan changes the queue note.", "class": "critical"}))
        row = rows(store, "alloc_queue")[0]
        assert row["note"] == "Dan changes the queue note." and row["class"] == "critical"
        assert row["version"] == 2
        assert bool(wf.notes) is (not offline)


def test_retired_conductor_queue_CLI_exits_five_without_a_SQLite_write(tmp_path, monkeypatch):
    import conductor_fence
    import oc_allocator_queue as adapter
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        wf = QueueMirror(store)
        monkeypatch.setattr(adapter, "WorkflowyHTTP", lambda: wf)
        monkeypatch.setattr(conductor_fence, "conductor_hold_refusal",
                            lambda *a, **kw: "Retired Conductor: the successor holds this program.")
        before = rows(store, "alloc_queue")
        assert adapter.main(["set", P, "--class", "background"]) == 5
        assert rows(store, "alloc_queue") == before and wf.notes == []


def test_queue_check_reads_committed_note_not_the_supplied_stale_entry(tmp_path, monkeypatch):
    import oc_allocator_queue as adapter
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store, note="Dan, 500: the durable queue instruction.")
        class Rules(QueueMirror):
            async def call(self, family, verb, params):
                assert verb == "search"
                return "Dan rules: Manager-Session-450"
        findings = finish(adapter.check(Rules(store), [{"program": P, "note": "Manager-Session-001"}]))
        assert not findings, "A stale caller's note must not make a healthy SQLite note read red"
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_queue SET note='Manager-Session-400' WHERE queue_key=?", (P,))
        findings = finish(adapter.check(Rules(store), [{"program": P, "note": "Manager-Session-999"}]))
        assert findings and P in str(findings)


@pytest.mark.parametrize("resumed,expected", [(100.001, False), (100.999, False), (101.0, True)])
def test_hold_release_uses_whole_seconds_not_fractional_order(resumed, expected):
    import oc_posture
    entry = {"held": True, "hold": "A deliberate hold", "held_at": 100.0,
             "release": "resume", "release_kind": "resume"}
    assert oc_posture.hold_release(entry, {"resumed_at": resumed}, set(), 200)[0] is expected


@pytest.mark.parametrize("legacy", [False, True], ids=["typed manual", "legacy dan"])
def test_manual_hold_never_releases_from_resume_or_time(legacy):
    import oc_posture
    entry = {"held": True, "hold": "Dan lifts this hold", "held_at": 10,
             "release_kind": "manual", "owner_kind": "dan"}
    if legacy:
        entry["release"] = "dan"
    assert oc_posture.hold_release(entry, {"resumed_at": 999999}, {P, Q, R}, 999999)[0] is False


@pytest.mark.parametrize("sealed,expected", [({Q}, False), ({R}, False), ({Q, R}, True)])
def test_sealed_hold_requires_every_normalized_blocker(sealed, expected):
    import oc_posture
    entry = {"held": True, "hold": "Do not parse AP mentions in this prose.",
             "held_at": 10, "release_kind": "sealed", "blockers": [Q, R],
             "blocker_programs": [Q, R]}
    assert oc_posture.hold_release(entry, {}, sealed, NOW)[0] is expected


@pytest.mark.parametrize("now,first,expected", [
    (NOW-1, None, "pending"), (NOW, None, "late"), (NOW+100, None, "expired"),
    (NOW-1, NOW-7200, "started"), (NOW+100, NOW-1, "started"),
])
def test_spike_states_preserve_exact_boundaries(now, first, expected):
    import oc_posture
    spike = {"starts_at": NOW, "release_by": NOW+100, "pace": .5, "families": [], "programs": [P]}
    assert oc_posture.spike_state(spike, now, first) == expected


def test_empty_spike_families_means_every_family_and_mark_started_is_durable(tmp_path):
    import oc_posture
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        insert(store, "alloc_spikes", spike_id="spike", label="Every family", starts_at=NOW,
               release_by=NOW+100, pace=.4, updated_at=NOW, updated_by="fixture")
        insert(store, "alloc_spike_programs", spike_id="spike", program=P)
        spike = {**rows(store, "alloc_spikes")[0], "families": [], "state": "pending"}
        for family in ("chatgpt", "claude", "go", "future family"):
            assert oc_posture.spike_factor(family, NOW+10, [spike]) == .4
        assert oc_posture.spike_factor("go", NOW, [spike]) == 1.0
        call(writer, "mark_spike_started", spike_id="spike", first_spend_at=NOW-7200,
             expected_version=1, updated_by="fixture", now=NOW)
        row = rows(store, "alloc_spikes")[0]
        assert row["state"] == "started" and row["first_spend_at"] == NOW-7200


def ladder(store, ident, scope_kind, scope_key, agent, *, company=None, no_chinese=False):
    insert(store, "alloc_ladders", ladder_id=ident, scope_kind=scope_kind, scope_key=scope_key,
           ladder_name="implementers", roles_json='["implementer","quick worker"]', no_chinese=int(no_chinese),
           updated_at=NOW, updated_by="fixture", source="dan")
    insert(store, "alloc_ladder_rungs", ladder_id=ident, tier="preferred", ordinal=0, agent=agent)
    if company:
        insert(store, "alloc_ladder_rungs", ladder_id=ident, tier="company_facing", ordinal=0, agent=company)
    insert(store, "alloc_ladder_rungs", ladder_id=ident, tier="last_resort", ordinal=0,
           agent="sol61-openrouter", route_pool="openrouter", cash_route_ok=1)


def resolved_ladder(room, **kwargs):
    """The envelope may expose a mapping or normalized resolved records."""
    return unwrap(need(room, "allocator_ladders")(resolved=True, **kwargs))


def named_values(value, key):
    if isinstance(value, dict):
        return ([value[key]] if key in value else []) + [
            result for nested in value.values() for result in named_values(nested, key)]
    if isinstance(value, list):
        return [result for nested in value for result in named_values(nested, key)]
    return []


def test_boom_overlay_is_caller_scoped_and_preserves_company_roles_rules_and_cash(tmp_path):
    from engine.room import Room
    with database(tmp_path / "engine.sqlite3") as (store, _):
        ladder(store, "global", "global", "*", "sol61-xhigh", company="grok47sub-xhigh", no_chinese=True)
        ladder(store, "boom", "crunch_overlay", "boom", "ds41go-flash", company="must-not-replace-company")
        room = Room.over(store)
        ordinary = resolved_ladder(room, overlay_scope=None)
        boom = resolved_ladder(room, overlay_scope="boom")
        assert "sol61-xhigh" in json.dumps(ordinary) and "ds41go-flash" not in json.dumps(ordinary)
        assert "ds41go-flash" in json.dumps(boom)
        assert "grok47sub-xhigh" in json.dumps(boom) and "must-not-replace-company" not in json.dumps(boom)
        assert "implementer" in json.dumps(boom) and "quick worker" in json.dumps(boom)
        assert named_values(boom, "no_chinese") == named_values(ordinary, "no_chinese")
        assert any(named_values(boom, "no_chinese")), "The company-facing exclusion must remain effective"
        assert "sol61-openrouter" in json.dumps(boom)
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET openrouter_dollars_a_day=0 WHERE scope='*'")
        no_cash = resolved_ladder(room, overlay_scope="boom")
        # A cash rung may remain visible, but must no longer be an allowed cash route.
        assert "sol61-openrouter" not in json.dumps(
            no_cash.get("cash_routes", []) if isinstance(no_cash, dict) else no_cash)
        ladder(store, "program", "program", P, "program-specific")
        own = resolved_ladder(room, overlay_scope="boom", program=P)
        assert "program-specific" in json.dumps(own)
        assert "ds41go-flash" not in json.dumps(own)


def test_ordinary_ladder_reader_requests_no_overlay_and_crunch_requests_boom(tmp_path, monkeypatch, capsys):
    import claude_crunch
    import oc_common
    import oc_seat_posture
    from engine.room import Room
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with database(tmp_path / "engine.sqlite3") as (store, _):
        ladder(store, "global", "global", "*", "sol61-xhigh", company="grok47sub-xhigh")
        ladder(store, "boom", "crunch_overlay", "boom", "ds41go-flash")
        calls = []
        actual = need(Room, "allocator_ladders")
        def observed(self, **kwargs):
            calls.append(kwargs)
            return actual(self, **kwargs)
        monkeypatch.setattr(Room, "allocator_ladders", observed)
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **kw: pytest.fail("No YAML ladder read"))
        monkeypatch.setattr(claude_crunch, "_read", lambda: {
            "seat_ladders": {"implementers": {"preferred": ["deprecated-file-rung"]}}})
        ordinary, _ = oc_seat_posture.read_ladder_policy()
        boom = claude_crunch.ladders({})
        assert ordinary and boom
        assert any(c.get("overlay_scope") is None and c.get("resolved") for c in calls)
        assert any(c.get("overlay_scope") == "boom" and c.get("resolved") for c in calls)
        assert "deprecated-file-rung" not in json.dumps(boom)
        warning = capsys.readouterr().err.lower()
        assert "seat_ladders" in warning and ("deprecated" in warning or "deprecat" in warning)


def test_crunch_file_deletes_only_allocator_key_and_preserves_four_switches():
    import claude_crunch
    path = Path(__file__).resolve().parents[1] / "config" / "claude-crunch.json"
    current = json.loads(path.read_text())
    assert "seat_ladders" not in current
    expected = {
        "desk_reports_auto": False,
        "memory_seats": {"desk": {"agent": "quick-grok47sub-xhigh", "effort": "xhigh"},
                         "proxy": {"agent": "quick-grok47sub-high", "effort": "high"}},
        "sealed_opencode": True,
        "sealed_models": {"standing": "openai/gpt-6.1-sol:xhigh", "selector": "openai/gpt-6.1-sol:xhigh",
                          "checker": "openai/gpt-6.1-sol:high"},
    }
    assert {k: current[k] for k in expected} == expected
    assert "oc.sh room allocator ladders" in current["_note"]


def test_preserved_queue_adapter_signatures():
    import oc_allocator_queue as q
    expected = {
        "event": ("program", "args", "kwargs"),
        "queue_flags": ("parser", "keep"),
        "card_done": ("program",),
        "lifecycle": ("wf", "program", "args", "words", "ensure", "resume", "remove", "fact", "page", "show_rules"),
        "edit": ("wf", "program", "changes", "page", "key", "remove", "before", "after", "raw_entry",
                 "out", "stamp_hold", "resume_only"),
    }
    for name, parameters in expected.items():
        assert tuple(inspect.signature(getattr(q, name)).parameters) == parameters
