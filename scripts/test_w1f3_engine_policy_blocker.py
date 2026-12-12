"""Immutable W1-F3 rev 2 §9.1, P3a/P3b: one SQLite-backed Room authority.

Only external Workflowy and host feeds are synthetic. Policy resolution, SQLite
transactions, holder selection, Room envelopes, event coalescing and checks run as
production code. The 36-cell adapter supplies orthogonal query snapshots, including
cells a single native card cannot produce; it never replaces the blocker predicate.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
import itertools
import json
from types import SimpleNamespace

import pytest

import engine.meta as meta_module
from engine.meta import Meta, index, rules
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.room import Room
from engine.store import META_KINDS, WRITERS, StoreError
from fixtures.w1_fixtures import T0, make_card1, make_meta_store
import session_card


P, SC, STATE = "[ap:PROG01]", "[ap:STAGE1]", "[ap:STATE1]"
CC = "cc-00000000-0000-4000-8000-000000000001"
OLD = "cc-00000000-0000-4000-8000-000000000002"
AGY = "agy-00000000-0000-4000-8000-000000000003"
ROOT_NOTE = (
    "Program prose, preserved exactly.\n\n```yaml\nprogram_interface:\n"
    "  schema_version: 1\n  state: \"[ap:STATE1]\"\n"
    "  seed:\n    stage_configuration: {handle: \"[ap:PROG01]\", revision: 1}\n"
    "  sessions: []\n```\n\n```yaml\npolicy:\n  profile: minimal\n"
    "  seed_stub: true\n  accepted: null\n  fixtures: root-note\n"
    "  tests: stale root tests\n  hold_lines: 99\n  max_lines: 100\n```\n\n"
    "```yaml\nprogram_pause:\n  why: preserved pause\n```\n"
)
STAGE_NOTE = (
    "```yaml\nstage_configuration:\n  program: \"[ap:PROG01]\"\n  profile: full\n"
    "  tests: live tests\n  references: [\"[ap:REF001]\"]\n"
    "  demand: {shape: live}\n  hold_lines: 2\n  max_lines: 3\n```\n"
)


def room_over(store, *, meta=None):
    return Room.over(store, meta=meta or Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


def assert_read_only(store, operation):
    statements = []
    before = store.db.total_changes
    store.db.set_trace_callback(statements.append)
    try:
        result = operation()
    finally:
        store.db.set_trace_callback(None)
    assert store.db.total_changes == before
    assert not any(s.lstrip().upper().startswith(
        ("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "REPLACE", "BEGIN IMMEDIATE"))
        for s in statements), statements
    return result


class Documents(MemoryRecords):
    """External Workflowy documents, also usable by the existing Workflowy client seam."""

    def __init__(self):
        super().__init__()
        self.failed = False
        self.writes = []
        self.set_state(None)
        self.roots[P] = {"id": "root-uuid", "name": P + " Program", "note": ROOT_NOTE, "registry": []}
        self.roots[SC] = {"id": "stage-uuid", "name": SC + " StageConfiguration", "note": STAGE_NOTE}

    def set_state(self, stage):
        note = "```yaml\nconductor_state:\n  program: \"[ap:PROG01]\"\n"
        note += "  stage_configuration: " + (json.dumps(stage) if stage else "null") + "\n```\n"
        self.roots[STATE] = {"id": "state-uuid", "name": STATE + " ⚙️ ConductorState · fixture",
                             "parent_id": "root-uuid", "note": note}

    def root(self, handle, **kwargs):
        self.reads += 1
        if self.failed:
            raise ConnectionError("Workflowy fixture is temporarily unreachable")
        value = self.roots.get(handle)
        if isinstance(value, Exception):
            raise value
        return deepcopy(value)

    def socket(self, handle):
        return self.root(handle)

    def children(self, handle):
        self.reads += 1
        return [deepcopy(self.roots[STATE])] if handle == P else []

    async def read_note(self, handle):
        record = self.root(handle)
        if record is None:
            raise LookupError("Workflowy fixture node is missing")
        return record["name"], record["note"]

    async def read_note_text(self, handle):
        name, note = await self.read_note(handle)
        return name + "\n" + note

    async def call(self, family, verb, params):
        handle = params.get("node_handle") or params.get("root_handle")
        if (family, verb) == ("node", "resolve"):
            record = self.root(handle)
            return json.dumps({"uuid": record["id"]} if record else {"error": {"code": "not_found"}})
        if verb in ("scry", "export"):
            return json.dumps({"nodes": list(self.roots.values())})
        if (family, verb) == ("node", "edit"):
            target = self.roots[handle]
            old, new = params["note_search"], params["note_replace"]
            assert target["note"].count(old) == 1
            target["note"] = target["note"].replace(old, new, 1)
            self.writes.append(deepcopy(params))
            return json.dumps({"success": True})
        raise AssertionError(f"Unexpected Workflowy boundary: {family}.{verb}")


def install_documents(monkeypatch, docs):
    import oc_common

    class Client:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return docs
        async def __aexit__(self, *args):
            return False
    monkeypatch.setattr(oc_common, "Workflowy", Client)


def test_room_policy_three_modes_seed_and_stale_resilience(monkeypatch):
    """§6.1: real migration, pure precedence, read-only queries and keeper writes."""
    docs = Documents()
    install_documents(monkeypatch, docs)
    store = make_meta_store(programs=[{"handle": P, "core": "PROG01", "root_id": "root-uuid", "kind": "full"}])
    journal = MemoryJournal()
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(),
             "records": docs, "journal": journal}
    meta = Meta(store, feeds=feeds, clock=lambda: T0)
    room = room_over(store, meta=meta)
    try:
        method = getattr(room, "policy", None)
        assert callable(method), "W1-F3 requires Room.policy and meta.index migration 8"
        columns = {row["name"] for row in store.read("PRAGMA table_info(meta_programs)")}
        assert {"stage_config_handle", "policy_source", "policy_json", "policy_coverage", "policy_revision",
                "superseded_root_policy", "policy_as_of", "policy_last_error"} <= columns
        assert "profile" not in columns
        missing = assert_read_only(store, lambda: room.policy(P, index_only=True))
        assert not missing["ok"] and missing["data"]["policy_coverage"] == "not_indexed"
        assert missing["data"]["observation"]["status"] == "unknown" and docs.reads == 0
        meta.seed_program_policy(P, kind="full", root_note=ROOT_NOTE, now=T0)
        reads = docs.reads
        seeded = assert_read_only(store, lambda: room.policy(P, index_only=True))
        assert seeded["ok"] and seeded["data"]["kind"] == "full"
        assert seeded["data"]["policy_source"] == "seed_stub" and docs.reads == reads
        assert_read_only(store, lambda: room.policy(P))
        assert docs.reads == reads
        assert not {"hold_lines", "max_lines"} & seeded["data"]["policy"].keys()
        with pytest.raises(ValueError):
            room.policy(P, fresh=True, index_only=True)

        from engine.meta import policy
        def resolve(**extra):
            return policy.resolve_policy_docs(
                program_handle=P, root_note=ROOT_NOTE, kind_hint="full",
                conductor_state_doc={"stage_configuration": SC},
                stage_config_handle=SC, stage_config_note=STAGE_NOTE, stage_config_error=None, **extra)
        live = resolve()
        assert live["policy_source"] == "stage_config" and live["policy"]["tests"] == "live tests"
        assert not {"hold_lines", "max_lines"} & live["policy"].keys()
        for note, error, coverage in ((None, "node is missing", "stage_config_missing"),
                                       ("not a YAML mapping", None, "stage_config_unparseable")):
            found = policy.resolve_policy_docs(
                program_handle=P, root_note=ROOT_NOTE, kind_hint="full",
                conductor_state_doc={"stage_configuration": SC}, stage_config_handle=SC,
                stage_config_note=note, stage_config_error=error)
            assert found["policy"] is None and found["policy_coverage"] == coverage
        quick = policy.resolve_policy_docs(
            program_handle=P, root_note="```yaml\npolicy:\n  profile: quick\n  tests: quick tests\n```\n",
            kind_hint="quick", conductor_state_doc={"stage_configuration": SC},
            stage_config_handle=SC, stage_config_note=STAGE_NOTE, stage_config_error=None)
        assert quick["policy_source"] == "quick_policy" and quick["stage_config_handle"] is None

        docs.set_state(SC)
        fresh = assert_read_only(store, lambda: room.policy(P, fresh=True))
        assert fresh["ok"] and fresh["data"]["policy"]["tests"] == "live tests"
        assert fresh["data"]["stage_config_handle"] == SC
        assert fresh["data"]["superseded_root_policy_present"] is True
        assert room.policy(P, index_only=True)["data"]["policy_source"] == "seed_stub"
        # Direct MCP edits are represented at the transport boundary, not as a policy answer.
        journal.append({"target": "state-uuid", "ancestors": ["root-uuid"], "kind": "edit", "outcome": "accepted"})
        meta.step(T0 + 5)
        cached = room.policy(P, index_only=True)["data"]
        assert cached["policy"]["tests"] == "live tests"
        assert cached["superseded_root_policy_present"] is True and docs.writes == []
        docs.failed = True
        journal.append({"target": "root-uuid", "kind": "edit", "outcome": "accepted"})
        meta.step(T0 + 10)
        stale = assert_read_only(store, lambda: room.policy(P, index_only=True))
        assert stale["ok"] and stale["data"]["observation"]["status"] == "stale"
        assert stale["data"]["policy_coverage"] == "stale_workflowy_unreadable"
        for field in ("policy", "stage_config_handle", "policy_source", "policy_revision", "policy_as_of"):
            assert stale["data"][field] == cached[field]
        assert_read_only(store, lambda: room.policy(P))
        unavailable = assert_read_only(store, lambda: room.policy(P, fresh=True))
        assert unavailable["ok"] is False and unavailable["data"]["policy"] is None
        assert unavailable["data"]["observation"]["status"] == "unknown"
        docs.failed = False
        docs.roots[SC]["note"] = "not a YAML mapping"
        corrupt = assert_read_only(store, lambda: room.policy(P, fresh=True))
        assert not corrupt["ok"] and corrupt["data"]["policy_coverage"] == "stage_config_unparseable"
        docs.roots[SC]["note"] = STAGE_NOTE

        # The CLI parser and dispatcher call this same Room, not a private YAML reader.
        import oc_room
        args = oc_room.parser().parse_args(["policy", P, "--index-only", "--json"])
        assert oc_room.dispatch(room, args)["data"]["policy"] == room.policy(P, index_only=True)["data"]["policy"]
        args = oc_room.parser().parse_args(["policy", "set", P, "--stage-config", SC, "--json"])
        assert getattr(args, "stage_config", None) == SC
        # The adoption effect and all three caller paths are exercised in the P5 file.
        other = "[ap:PROG02]"
        docs.roots[other] = {"id": "other-uuid", "name": other, "note": ROOT_NOTE.replace(P, other), "registry": []}
        unindexed = assert_read_only(store, lambda: room.policy(other))
        assert unindexed["data"] is not None
        assert index.program(store, other) is None, "Cold policy reads must not seed SQLite"
    finally:
        store.close()


@pytest.mark.parametrize("state,turn_live,occupied", itertools.product(
    ("starting", "open", "closed", "ended"), (True, False, None), (True, False, None)))
def test_active_conductor_blocker_36_cell_matrix(state, turn_live, occupied):
    """§6.2.1: total guard over real holder/tenure selection and explicit query snapshots."""
    store = make_meta_store(
        sessions=[make_card1(CC, program=P, lifetime_class="conductor"),
                  make_card1(OLD, program=P, lifetime_class="conductor", phase="waiting")],
        programs=[{"handle": P, "kind": "full"}],
        tenures=[{"program": P, "number": 1, "session": OLD},
                 {"program": P, "number": 2, "session": CC}])

    observation = ["current"]
    class SnapshotMeta(Meta):
        # Only the session query's input facts vary. The program query still sees a
        # real open holder, as it can immediately before a concurrent session end.
        def _session_view(self, row, *args, **kwargs):
            view = super()._session_view(row, *args, **kwargs)
            if row["id"] != CC:
                return view
            assessment = deepcopy(view.assessment)
            assessment["observation"]["status"] = observation[0]
            assessment["work"]["turn_live"] = turn_live
            assessment["lifecycle"]["socket_occupied"] = occupied
            return replace(view, lifecycle_state=state, assessment=assessment)
    room = room_over(store, meta=SnapshotMeta(store, feeds={}, clock=lambda: T0))
    try:
        method = getattr(room, "active_conductor_blocker", None)
        assert callable(method), "W1-F3 requires the single active Conductor blocker"
        answer = assert_read_only(store, lambda: method(P, index_only=True, fresh=False))
        if state == "ended":
            blocked, code = False, "holder_ended"
        elif turn_live is None or occupied is None:
            blocked, code = None, "holder_observation_unknown"
        elif turn_live or occupied:
            blocked, code = True, "holder_turn_live" if turn_live else "holder_socket_occupied"
        else:
            blocked, code = False, "holder_idle"
        assert answer["data"]["blocked"] is blocked and answer["data"]["code"] == code
        assert answer["ok"] is (blocked is not None)
        if blocked is None:
            assert answer["error"]["code"] == "unknown_coverage"
        assert room.holds("program:" + P, session=OLD, index_only=True)["data"]["ok"] is False
        assert OLD in {row["session"] for row in answer["data"]["retired_draining"]}
        self_resume = method(P, caller_session=CC, fresh=False, index_only=True)
        assert self_resume["data"]["blocked"] is False and self_resume["data"]["code"] == "caller_is_holder"
        observation[0] = "stale"
        stale = method(P, fresh=False, index_only=True)
        assert stale["data"]["blocked"] is None and stale["data"]["code"] == "holder_observation_unknown"
        observation[0] = "current"
        with store.write("meta") as tx:
            index.set_silent(tx, "claude", "fixture backend is unreadable", now=T0)
        unknown = method(P, fresh=False, index_only=True)
        assert unknown["data"]["blocked"] is None and unknown["data"]["code"] == "unknown_coverage"
        with store.write("meta") as tx:
            index.set_cursor(tx, "claude", "0", now=T0)
        with store.write("seats") as tx:
            tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{P}",))
        absent = method(P, fresh=False, index_only=True)
        assert absent["data"]["blocked"] is False and absent["data"]["code"] == "no_open_holder"
        records = MemoryRecords()
        records.seals[P] = {"state": "sealed", "outcome": "completed", "at": T0}
        room.meta.feeds["records"] = records
        sealed = method(P, fresh=False, index_only=True)
        assert sealed["data"]["blocked"] is False and sealed["data"]["code"] == "sealed"
    finally:
        store.close()


def test_room_session_alive_unknown_work_returns_open():
    card = make_card1(AGY)
    card["work"]["coverage"] = "unknown"
    card["unknown"] = ["observation"]
    store = make_meta_store(sessions=[card])
    try:
        answer = assert_read_only(store, lambda: room_over(store).session(AGY, index_only=True))
        assert answer["ok"] is True and answer["error"] is None
        assert (answer["data"]["state"], answer["data"]["phase"], answer["data"]["turn_live"]) == (
            "open", "unknown", None)
        assert "observation" in answer["data"]["assessment"]["observation"]["unknown_codes"]
    finally:
        store.close()


def test_conductor_now_four_typed_unknown_reasons():
    reasons = {
        "backend_unreadable": "backend, which cannot be read now",
        "session_not_indexed": "is not yet indexed in meta_sessions",
        "card_missing": "has no stored card/1 in meta_sessions",
        "lifecycle_unknown": "has unknown lifecycle state",
    }
    for reason, sentence in reasons.items():
        card = make_card1(AGY, program=P)
        if reason == "lifecycle_unknown":
            card["process"]["state"] = "unknown"
        sessions = [] if reason == "session_not_indexed" else (
            [{"id": AGY, "program": P, "facts": {}}] if reason == "card_missing" else [card])
        store = make_meta_store(
            sessions=sessions, programs=[{"handle": P, "kind": "full"}],
            tenures=[{"program": P, "number": 1, "session": AGY}],
            silent_feeds=["antigravity"] if reason == "backend_unreadable" else [])
        try:
            room = room_over(store)
            view = room.meta.program(P, index_only=True)
            reading = rules.conductor_now(view.tenures)
            tenure, why = reading
            assert tenure is None and sentence in why
            assert getattr(reading, "unknown_reason", None) == reason
            assert view.tenures[0]["unknown_reason"] == reason
            assert room.program(P, index_only=True)["data"]["holder"]["unknown_reason"] == reason
        finally:
            store.close()


def facts_card(sid=CC, **changes):
    card = make_card1(sid, program=P, phase="running", lifetime_class="conductor", role="conductor",
                      labels={"kind": "conductor", "manager_session": "[ap:MGR001]",
                              "prompt_drift": "override skipped, worker-only marker, override skipped"})
    card.update(generation=1, account={"label": "work", "identity": "u@x", "epoch": 3},
                display={"cwd": "/fixture", "actual_model": "fixture model",
                         "actual_effort": "high", "workflowy_ready": True},
                context={"state": "measured", "generation": 1, "occupancy_tokens": 100,
                         "window_tokens": 200000, "measured_at": T0, "model": "fixture model",
                         "message_id": "message-1", "source": "claude_host", "reason": None,
                         "planning_reference": {"tokens": 150000},
                         "advisory": {"target_fraction": .8, "fraction_used": .0005}},
                **changes)
    return card


def test_session_data_promotions_preserve_f2b_fields():
    cards = [facts_card(CC), facts_card(AGY)]
    store = make_meta_store(
        sessions=cards, programs=[{"handle": P, "kind": "full"}],
        tenures=[{"program": P, "number": 1, "session": CC}, {"program": P, "number": 2, "session": AGY}])
    try:
        room = room_over(store)
        for card in cards:
            detail = room.session(card["id"], index_only=True)["data"]
            listed = next(row for row in room.sessions(limit=100)["items"] if row["id"] == card["id"])
            for data in (detail, listed):
                assert data.get("generation") == 1 and data.get("account") == card["account"]
                assert data.get("manager_session") == "[ap:MGR001]" and data.get("display") == {
                    **card["display"], "quota_halt": None}
                assert data.get("prompt_drift") == ["override skipped", "worker-only marker"]
                assert data.get("context") == card["context"]
                assert all(key in data for key in ("tenure", "conductor_n", "is_conductor"))
                assert data["is_conductor"] is True
            detail["context"]["occupancy_tokens"] = 999
            assert room.session(card["id"], index_only=True)["data"]["context"]["occupancy_tokens"] == 100
        oc = make_card1("ses_w1f3")
        with store.write("meta") as tx:
            index.put_sessions(tx, [{"id": oc["id"], "backend": "opencode", "facts": {"card1": oc}}])
        assert room.session(oc["id"], index_only=True)["data"]["context"] is None
    finally:
        store.close()


class CardFeed(MemoryClaude):
    """A host transport fixture carrying the exact already-written card/1."""
    def _row(self, card):
        out = super()._row(card)
        out["card1"] = deepcopy(card["card1"])
        out["card"] = {**out["card"], "card1": deepcopy(card["card1"])}
        return out


def test_session_context_meta_kind_record_only_fingerprint_and_switchboard_checks(tmp_path, monkeypatch):
    """§6.6.3: twelve independent event causes, atomic end figures, no second reader."""
    import oc_inbox_agent
    import oc_claude
    from engine.switchboard import checks
    from oc_ask import context_reading

    assert "session.context" in META_KINDS and WRITERS.get("session.context") == ("meta",)
    assert "session.context" in oc_inbox_agent.RECORD_ONLY
    assert oc_inbox_agent._log_events([{"event": "session.context", "journal": True}]) == []
    assert "context" not in meta_module.AGY_FACTS
    store = make_meta_store(programs=[{"handle": P, "kind": "full"}])
    feed = CardFeed()
    docs = MemoryRecords()
    docs.roots[P] = {"id": "root-uuid", "name": P + " Program", "note": ROOT_NOTE, "registry": []}
    feeds = {"claude": feed, "opencode": MemoryOpenCode(), "journal": MemoryJournal(), "records": docs}
    now = [T0]
    meta = Meta(store, feeds=feeds, clock=lambda: now[0])
    card = facts_card()
    def publish():
        feed.put({"id": CC, "program": P, "created": T0 - 10, "recency": now[0],
                  "role": "conductor", "labels": card["labels"], "busy": card["turn"]["state"] == "in_progress",
                  "generation": 1, "owner": "host", "card1": deepcopy(card)})
        meta.step(now[0])
    try:
        with store.write("meta") as tx:
            tx.event("session.context", at=T0, session=CC)
        with pytest.raises(StoreError):
            with store.write("seats") as tx:
                tx.event("session.context", at=T0, session=CC)
        publish()
        fingerprint = getattr(meta_module, "_card_context_fingerprint", None)
        assert callable(fingerprint)
        assert fingerprint(card) == (
            "measured", 1, 100, 200000, T0, "fixture model", "message-1", "claude_host", None,
            150000, .8, .0005)
        paths = [
            ("state", "unknown"), ("generation", 2), ("occupancy_tokens", 200),
            ("window_tokens", 300000), ("measured_at", T0 + 1), ("model", "another model"),
            ("message_id", "message-2"), ("source", "neon_host"), ("reason", "fixture reason"),
            ("planning_reference.tokens", 160000), ("advisory.target_fraction", .85),
            ("advisory.fraction_used", .001),
        ]
        for path, value in paths:
            before = store.read("SELECT COALESCE(MAX(id),0) AS n FROM engine_events")[0]["n"]
            ctx = card["context"]
            group, dot, field = path.partition(".")
            (ctx[group] if dot else ctx)[field if dot else group] = value
            now[0] += 1
            publish()
            events = [e for e in store.read("SELECT kind,session FROM engine_events WHERE id>?", (before,))
                      if e["session"] == CC]
            assert [e["kind"] for e in events] == ["session.context"], (path, events)
            assert room_over(store).session(CC, index_only=True)["data"]["context"] == card["context"]
            before = store.read("SELECT COALESCE(MAX(id),0) AS n FROM engine_events")[0]["n"]
            now[0] += 1
            publish()
        assert not store.read("SELECT id FROM engine_events WHERE id>? AND kind='session.context'", (before,))
        before = store.read("SELECT COALESCE(MAX(id),0) AS n FROM engine_events")[0]["n"]
        card["turn"]["state"], card["episode"]["state"] = "idle", "closed"
        card["context"].update(state="measured", occupancy_tokens=250, measured_at=T0 + 50)
        now[0] += 1
        publish()
        kinds = [r["kind"] for r in store.read("SELECT kind FROM engine_events WHERE id>? AND session=?", (before, CC))]
        assert "seat.ended" in kinds and "session.context" not in kinds
        assert room_over(store).session(CC, index_only=True)["data"]["context"]["occupancy_tokens"] == 250

        def no_host(*args, **kwargs):
            pytest.fail("An ordinary context query reached a native host")
        monkeypatch.setattr(oc_claude, "connect", no_host)
        for sid, source in ((CC, "claude_host"), (AGY, "neon_host")):
            projected = facts_card(sid)
            projected["context"].update(state="measured", source=source)
            with store.write("meta") as tx:
                index.put_sessions(tx, [{"id": sid, "backend": rules.backend_of(sid),
                                        "facts": {"card1": projected, "context": {"ok": True, "occupancy": 999999}}}])
            actual = checks.stored_card(sid, store=store)
            assert actual["context"] == projected["context"], "The legacy sibling must never override card/1"
            expected = context_reading(report=projected["context"], session={"execution_id": sid, "role": "conductor"})
            assert expected is not None
            fraction, target = checks.context_of(sid, card=actual)
            assert fraction == expected["used"] / expected["window"] and target == expected["handoff"]
            # The in-transaction watchdog must reuse its supplied Store for
            # Claude as well as Neon. No extra reader or host observation is due.
            def no_extra_reader(*args, **kwargs):
                pytest.fail("The watchdog opened another SQLite reader")
            from engine.store import Store
            with monkeypatch.context() as scoped:
                scoped.setattr(Store, "reader", no_extra_reader)
                checks.context_past_target(SimpleNamespace(
                    event={"session": sid}, world={}, store=store))
        raw_neon = {"id": AGY, "generation": 1, "owner": "owned", "role": "conductor",
                    "labels": {"kind": "conductor", "program": P}, "created": T0, "recency": T0,
                    "version": 1, "card_version": 1, "card_pending": False, "card1": facts_card(AGY),
                    "context": {"ok": True, "occupancy": 999999}}
        ingested = meta_module._antigravity_row(raw_neon)
        assert "context" not in ingested["facts"] and ingested["facts"]["card1"]["context"] == raw_neon["card1"]["context"]
        cardless = make_card1(AGY)
        with store.write("meta") as tx:
            index.put_sessions(tx, [{"id": AGY, "backend": "antigravity",
                                    "facts": {"card1": cardless, "context": {"ok": True, "occupancy": 99}}}])
        assert checks.stored_card(AGY, store=store).get("context") is None
    finally:
        store.close()
