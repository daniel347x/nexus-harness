"""The sweep (MasterSpec [ap:NMAS6N] §7.3, rev 4's per-program dry run) and the live-session reader (§8.3, rev 3).

The second half is the sweep's close-evidence readers (A-2): the cases that assert them moved here from the retired
cut-planner tests, rewritten against `close_evidence` and `matches`, never the removed planner's keeps or scopes.
"""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

import oc_freeze as F
import oc_freeze_sweep as S
import oc_registry
from oc_archive_inventory import HandleIndex, inventory_row

ROOT, VAULT = "a0000000-0000-4000-8000-000000000000", "f0000000-0000-4000-8000-000000000000"
T0 = F._epoch("2026-11-20T15:00:00Z")
NOW = F._epoch("2026-11-25T18:00:00Z")
FINAL = "```yaml\ngate_record:\n  artifact: Consolidation\n  kind: FINAL\n  status: accepted\n  covers: {scope: '[ap:UNIT01]'}\n```"
DECISION = "```yaml\ngate_record:\n  artifact: Decision\n  status: accepted\n```"


def row(identifier, name, parent, note=""):
    return inventory_row({"id": identifier, "name": name, "note": note, "parent_id": parent,
                          "createdAt": T0, "modifiedAt": T0})


def program():
    return [row(ROOT, "[ap:PROGRM] 🧊 PROGRAM · P #prog-root", VAULT),
            row("state", "[ap:STATE1] ⚙️ ConductorState · v3", ROOT, "```yaml\nconductor_state:\n  stage: x\n```"),
            row("ledger", "[ap:LEDGER] 📒 Ledger · P #prog-ledger", ROOT),
            row("ledres", "[ap:LEDRES] ⚡ a page in the Ledger", "ledger", "## Result\ndone"),
            row("unit", "[ap:UNIT01] 📁 Unit A", ROOT),
            row("final", "[ap:FINAL1] ⚖️ CONSOLIDATION · accepted · FINAL", "unit", FINAL),
            row("wn", "[ap:WNOTES] 📁 Working notes · P", ROOT),
            row("sock", "[ap:SOCK01] ⚡ job · RESULT", "wn", "prompt\n\n## Result\ndone"),
            row("cont", "[ap:CONT01] ⚖️ RESULT · Leg 1 · continues", "wn", "prompt\n\n## Result\nround 1"),
            row("live", "[ap:LIVE01] ⚡ a worker still on its leg", "wn", "prompt\n\n## Result\nround 1"),
            row("qa", "[ap:QANDA1] 💬 Q&A · a question #prog-steer--expand", "wn", "**Question:** x"),
            row("report", "[ap:REPORT] Conductor Report · 001 #prog-report--expand", ROOT, "the report"),
            row("dec", "[ap:DECIDE] ⚖️ DECISION · done", ROOT, DECISION),
            row("pinned", "[ap:PINNED] ⚖️ DECISION · the halt #pinned", ROOT, DECISION)]


def facts(days):
    return {"readable": True, "problems": [], "work": {"days": days, "counted": len(days), "excluded": {}, "lines": 9},
            "roots": [], "pins": [], "release": None, "settings": {"window_work_days": 2, "day_zone": "America/New_York",
                                                                   "release_grace_days": 2, "idle_release_after_days": 0}}


LIVE = {"readable": True, "notes": [], "sessions": [
    {"id": "cc-worker", "backend": "claude", "role": "worker", "socket": "[ap:LIVE01]", "live": True, "why": "turn running"},
    {"id": "cc-done", "backend": "claude", "role": "worker", "socket": "[ap:SOCK01]", "live": False,
     "why": "landed, nothing pending"}]}


class Daemon:
    def __init__(self, live=True):
        self.calls, self.live = [], live

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if not self.live:
            return json.dumps({"success": False, "operation": None, "error": {"code": "unknown_operation",
                                                                              "message": "Unknown node operation"}})
        return json.dumps({"success": True, "operation": "node.freeze", "changed": True, "warnings": [],
                           "detail": {"success": True, "refused": [], "frozen": [
                               {"handle": h, "root": h, "already": False, "frozen_at": "t", "registered": True}
                               for h in params["handles"]]}})


def run_sweep(monkeypatch, days, *, apply=False, daemon=None, live=LIVE):
    rows = program()

    async def read_rows(wf, handle):
        return rows[0], rows

    async def program_facts(wf, handle, rows_, root_id, *, journal="frozen"):
        assert journal == "all"
        return facts(days)

    async def read_registry(wf, note, **kw):
        return None, []
    monkeypatch.setattr(F, "read_rows", read_rows)
    monkeypatch.setattr(F, "program_facts", program_facts)
    monkeypatch.setattr(F, "live_sessions", lambda program, registry=(): live)
    monkeypatch.setattr(oc_registry, "read_registry", read_registry)
    return asyncio.run(S.sweep(daemon or Daemon(), "[ap:PROGRM]", apply=apply, now=NOW))


def verdicts(data):
    return {S.handle_of(m["row"]): (m["rule"], m["gate"]) for m in data["matches"]}


def test_each_rule_matches_and_every_gate_holds_what_it_must(monkeypatch):
    data = run_sweep(monkeypatch, ["2026-11-21", "2026-11-23", "2026-11-24"])
    assert verdicts(data) == {
        "[ap:UNIT01]": ("S1", None),                 # an accepted FINAL's scope
        "[ap:SOCK01]": ("S3", None),                 # a page ending in a Result, its session landed
        "[ap:QANDA1]": ("S2", None),                 # a prog-steer record
        "[ap:REPORT]": ("S2", None),                 # a Conductor Report: S2 names it
        "[ap:DECIDE]": ("S4", None),                 # a typed record beneath the root
        "[ap:PINNED]": ("S4", "pin"),                # a pinned page is never frozen
        "[ap:LEDRES]": ("S3", "control record"),     # never inside a control record
        "[ap:LIVE01]": ("S3", "live socket"),        # a live session's socket
        "[ap:CONT01]": ("S3", None),                 # the finished leg's heading wins over its continuing title
    }
    assert sorted(S.handle_of(m["row"]) for m in data["would_freeze"]) == \
        ["[ap:CONT01]", "[ap:DECIDE]", "[ap:QANDA1]", "[ap:REPORT]", "[ap:SOCK01]", "[ap:UNIT01]"]
    assert data["applied"] == []


def test_a_program_with_no_work_day_lists_its_matches_with_that_gate(monkeypatch):
    data = run_sweep(monkeypatch, [])
    held = verdicts(data)
    assert held["[ap:UNIT01]"] == ("S1", "no work day") and held["[ap:SOCK01]"] == ("S3", "no work day")
    assert held["[ap:PINNED]"] == ("S4", "pin") and data["would_freeze"] == []
    one = run_sweep(monkeypatch, ["2026-11-24"])
    assert verdicts(one)["[ap:SOCK01]"] == ("S3", "window 1/2 work days")
    assert verdicts(one)["[ap:QANDA1]"] == ("S2", None)


@pytest.mark.parametrize("days, release, work_extra, problems, unblocked", [
    ([], {"released": True, "at": "2026-11-22T12:00:00Z"}, {}, [], True),
    (["2026-11-24"], {"released": True, "at": "2026-11-22T12:00:00Z"}, {}, [], True),  # partial window (1/2) too
    ([], {"released": False, "at": "2026-11-22T12:00:00Z"}, {}, [], False),           # revoked
    ([], {"released": True, "at": "2026-11-19T12:00:00Z"}, {}, [], False),            # match written after release
    ([], {"released": True, "at": "2026-11-22T12:00:00Z"}, {"last": F._epoch("2026-11-23T12:00:00Z")}, [], False),
    ([], {"released": True, "at": "2026-11-22T12:00:00Z"}, {"last_unknown": F._epoch("2026-11-23T12:00:00Z")}, [], False),
    ([], {"released": True, "at": "2026-11-22T12:00:00Z"}, {"untimed": 1}, [], False),
    ([], {"released": True, "at": "2026-11-22T12:00:00Z"}, {}, ["journal truncated"], False),
])
def test_standing_release_unblocks_only_work_day_gate_for_confirmed_pre_release_matches(
        monkeypatch, days, release, work_extra, problems, unblocked):
    rows = program()

    async def read_rows(wf, handle):
        return rows[0], rows

    async def program_facts(wf, handle, rows_, root_id, *, journal="frozen"):
        f = facts(days)
        f["release"] = release
        f["problems"] = list(problems)
        f["work"].update(work_extra)
        return f

    async def read_registry(wf, note, **kw):
        return None, []
    monkeypatch.setattr(F, "read_rows", read_rows)
    monkeypatch.setattr(F, "program_facts", program_facts)
    monkeypatch.setattr(F, "live_sessions", lambda program, registry=(): LIVE)
    monkeypatch.setattr(oc_registry, "read_registry", read_registry)
    data = asyncio.run(S.sweep(Daemon(), "[ap:PROGRM]", apply=False, now=NOW))
    got = verdicts(data)
    assert got["[ap:PINNED]"] == ("S4", "pin")
    assert got["[ap:LEDRES]"] == ("S3", "control record")
    assert got["[ap:LIVE01]"] == ("S3", "live socket")
    if unblocked:
        for h in ("[ap:UNIT01]", "[ap:SOCK01]", "[ap:CONT01]", "[ap:QANDA1]", "[ap:REPORT]", "[ap:DECIDE]"):
            assert got[h][1] is None
    else:
        assert got["[ap:SOCK01]"][1] in ("no work day", "window 1/2 work days")


def test_unclear_sessions_hold_every_match(monkeypatch):
    unclear = {"readable": False, "notes": ["the Claude host does not answer"], "sessions": []}
    data = run_sweep(monkeypatch, ["2026-11-21", "2026-11-23"], live=unclear)
    assert {gate for _rule, gate in verdicts(data).values()} >= {"live socket (unclear: the sessions could not be read)"}
    assert data["would_freeze"] == []


def test_apply_freezes_only_the_ungated_outermost_matches_with_their_rule_as_basis(monkeypatch, capsys):
    daemon = Daemon()
    data = run_sweep(monkeypatch, ["2026-11-21", "2026-11-23", "2026-11-24"], apply=True, daemon=daemon)
    sent = [(p["handles"], p["basis"], p["basis_ref"]) for _f, verb, p in daemon.calls if verb == "freeze"]
    assert sorted(sent) == [(["[ap:CONT01]"], "sweep_S3", "[ap:CONT01]"),
                            (["[ap:DECIDE]"], "sweep_S4", "[ap:DECIDE]"), (["[ap:QANDA1]"], "sweep_S2", "[ap:QANDA1]"),
                            (["[ap:REPORT]"], "sweep_S2", "[ap:REPORT]"), (["[ap:SOCK01]"], "sweep_S3", "[ap:SOCK01]"),
                            (["[ap:UNIT01]"], "sweep_S1", "[ap:FINAL1]")]
    S.print_sweep(data)
    out = capsys.readouterr().out
    assert "S4 [ap:PINNED] ⚖️ DECISION · the halt · ref [ap:PINNED] · held: pin" in out
    assert "cc-worker worker · socket [ap:LIVE01] · live: turn running" in out
    assert "❄️ frozen [ap:UNIT01]" in out


def test_apply_on_a_daemon_without_node_freeze_freezes_nothing(monkeypatch):
    with pytest.raises(F.FreezeUnavailable):
        run_sweep(monkeypatch, ["2026-11-21", "2026-11-23", "2026-11-24"], apply=True, daemon=Daemon(live=False))


@pytest.mark.parametrize("record, why", [
    ({"state": "ready", "owner": "host", "native_session_state": "running", "primary_turn_open": True}, "turn running"),
    ({"state": "ready", "owner": "host", "native_session_state": "running", "primary_turn_open": False,
      "background_tasks": {"t1": {}}}, "background work pending"),
    ({"state": "exited", "owner": "gone", "pending_message_uuids": ["m1"]}, "input unanswered"),
    ({"state": "ready", "owner": "host", "native_session_state": "idle", "native_wake_pending": True},
     "background work pending"),
    ({"state": "exited", "owner": "gone", "pending_recovery": "2026-11-25T19:00Z"}, "background work pending"),
    ({"state": "ownership_unknown", "owner": "unknown"}, "unclear"),
    ({"state": "exited", "owner": "gone", "native_session_state": "idle"}, None),       # collected, landed
    ({"state": "ready", "owner": "host", "native_session_state": "idle", "primary_turn_open": False}, None),
])
def test_the_claude_reader_takes_the_host_fields_never_engages_word(record, why):
    assert F.claude_in_flight(record) == why


def _claude_card(record):
    """One host record as the Claude feed's stored card (its id, relationships and native facts kept)."""
    return {"id": record["execution_id"], "role": record.get("role"), "program": record.get("program"),
            "socket": record.get("socket"), "parent": record.get("parent"), "agent": record.get("agent"),
            "model": record.get("requested_model"), "effort": record.get("requested_effort"),
            "labels": record.get("labels") or {},
            "created": record.get("first_launched_at"),
            "recency": record.get("last_activity_at") or record.get("first_launched_at"),
            "state": record.get("state"), "owner": record.get("owner"),
            "native_session_state": record.get("native_session_state"),
            "primary_turn_open": record.get("primary_turn_open"),
            "pending_message_uuids": record.get("pending_message_uuids") or []}


def _room_of(monkeypatch, *, roots=None, claude=(), opencode=(), busy=()):
    """The genuine in-memory Meta/Room ``live_sessions`` now reads (Wave 1 D; test_oc_view_now.meta_of's shape):
    these feeds stepped into the index, every feed's cursor read, and an owned reader for each ``open_room()`` the
    production code opens, so the fixture store survives it."""
    import oc_meta
    from engine.meta import Meta, feeds as meta_feeds, index as meta_index
    from engine.store import Store
    feeds = {"claude": meta_feeds.MemoryClaude(list(claude)),
             "opencode": meta_feeds.MemoryOpenCode(list(opencode)),
             "journal": meta_feeds.MemoryJournal(), "records": meta_feeds.MemoryRecords()}
    feeds["opencode"].busy = set(busy)
    for handle, root in (roots or {}).items():
        feeds["records"].roots[handle] = {"id": f"root-{handle}", "children": [], **root}
    meta = Meta(Store.memory(), None, feeds=feeds, clock=time.time)
    for _ in range(len(roots or {}) + 1):
        assert meta.step(time.time())["errors"] == []
    with meta.store.write("meta") as tx:
        for backend in ("claude", "opencode", "workflowy", "antigravity", "opencode.history"):
            meta_index.set_cursor(tx, backend, "0", now=time.time())

    def open_meta(**kwargs):
        store = Store.memory()
        meta.store.db.backup(store.db)
        return Meta(store, meta.seats, feeds=meta.feeds, clock=meta.clock)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    return meta


def test_live_sessions_reads_the_programs_claude_and_opencode_sessions_with_their_sockets(monkeypatch):
    import oc_claude
    from claude_headless import client
    records = [
        {"execution_id": "cc-cond", "role": "conductor", "program": "[ap:PROGRM]", "socket": None,
         "state": "ready", "owner": "host", "native_session_state": "idle", "primary_turn_open": False},
        {"execution_id": "cc-help", "role": "helper", "parent": "cc-cond", "socket": "[ap:HELP01]",
         "state": "exited", "owner": "gone", "pending_message_uuids": ["m1"]},
        {"execution_id": "cc-other", "role": "worker", "program": "[ap:OTHERP]", "socket": "[ap:X]",
         "state": "ready", "owner": "host", "native_session_state": "running"}]
    def old_host(method, **p):   # the question verbs, as an older host answers them (items 55-56)
        if method in ("session", "live", "inventory", "changes", "quota", "seat_facts"):
            from claude_headless.client import HostError
            raise HostError("ValueError: unknown method", code="unknown_method")  # a current host answers the question verbs with a TYPED unknown_method (L3a); the old-host fallback keys on the code, no longer on this text
    monkeypatch.setattr(oc_claude, "connect", lambda **k: SimpleNamespace(call=old_host, health={}))
    monkeypatch.setattr(client, "list_all", lambda call, **k: records)
    meta = _room_of(
        monkeypatch, roots={"[ap:PROGRM]": {"name": "[ap:PROGRM] fixture", "note": "", "registry": []}},
        claude=[_claude_card(r) for r in records],
        opencode=[{"id": "ses_a", "title": "worker",
                   "time": {"created": 1_000, "updated": 1_000},
                   "metadata": {"program": "[ap:PROGRM]", "socket": "[ap:OC0001]", "kind": "seat"}},
                  {"id": "ses_b", "title": "[ap:PROGRM] helper",
                   "time": {"created": 1_000, "updated": 1_000},
                   "metadata": {"program": "[ap:PROGRM]", "socket": "[ap:OC0002]", "kind": "helper"}}],
        busy={"ses_a"})
    got = F.live_sessions("[ap:PROGRM]")
    assert got["readable"] is True
    assert {(s["id"], s["socket"], s["live"], s["why"]) for s in got["sessions"]} == {
        ("cc-cond", None, False, "landed, nothing pending"),
        ("cc-help", "[ap:HELP01]", True, "input unanswered"),
        ("ses_a", "[ap:OC0001]", True, "turn running"),
        ("ses_b", "[ap:OC0002]", False, "landed, nothing pending")}
    from engine.meta import index as meta_index
    with meta.store.write("meta") as tx:   # Room's OpenCode feed unreadable: that backend's sessions are unclear
        meta_index.set_silent(tx, "opencode", "fixture: OpenCode is down", now=time.time())
    assert {s["why"] for s in F.live_sessions("[ap:PROGRM]")["sessions"] if s["backend"] == "opencode"} == {
        "unclear (Room state unknown — cannot verify)"}


# Ledger CF-20: KBPGUM's Claude host records as the host's list(summary=True) answered them on 2026-11-26, in the
# fields that bear on §8.3. Its four workers exited, owner gone, idle with nothing pending, with a durability failure
# never cleared and its infrastructure_error escalation (one incident key on each) still pending.
ESCALATION = "6b5dfabbac69cfeb43fc4637d8db709a19a9973190c62365a2ebfff43c58b1ab"
LOST = {"role": "worker", "program": "[ap:KBPGUM]", "generation": 1, "state": "exited", "owner": "gone",
        "exit_code": None, "native_session_state": "idle", "primary_turn_open": False, "pending_message_uuids": [],
        "background_tasks": {}, "background_unsettled": False, "native_wake_pending": False, "pending_recovery": None,
        "native_queued_turns": 0, "pending_native_requests": {}, "native_retry_active": False,
        "infrastructure_error": "FileNotFoundError", "incident_unpersisted": None,
        "state_before_infrastructure_error": "ready", "protocol_attention": True, "pending_escalations": [ESCALATION],
        "parent": None, "summary": True}
CONDUCTOR_001 = "cc-1d9c1c2e-20cd-442f-a5b1-97d80084641f"
KBPGUM_LOST = [dict(LOST, execution_id=eid, socket=socket, owning_conductor=owner, infrastructure_error_at=at)
               for eid, socket, owner, at in (
                   ("cc-0a98a697-a320-4dc1-811d-9523f4a44b6e", "[ap:626D0F]", None, 1795443745.438803),
                   ("cc-4a291201-4c58-4173-baa4-269ac53f5038", "[ap:RALZ6U]", CONDUCTOR_001, 1795447639.3638487),
                   ("cc-4535d837-b095-40ae-818f-702a4b5c66ad", "[ap:K8LV20]", CONDUCTOR_001, 1795444115.5491076),
                   ("cc-e8448977-e6de-462b-bd6e-07af2dee670f", "[ap:Y5V2V9]", CONDUCTOR_001, 1795442270.7508986))]
# Its Conductor -001 (CF-15: its turn still reads open) and the fifth worker, whose launch failed (a launch_failure
# escalation, never an infrastructure_error one).
KBPGUM_CONDUCTOR = dict(LOST, execution_id=CONDUCTOR_001, role="conductor", socket=None, owning_conductor=None,
                        native_session_state="running", primary_turn_open=True, pending_recovery="background-lost-1",
                        infrastructure_error_at=1795436923.448148)
LAUNCH_ESCALATION = "6ccef0a18299ff1c80d7e7c7af970f32edc8786f7221faf8e2ca07288bc0d665"
KBPGUM_LAUNCH_FAILED = {"execution_id": "cc-f2bed9f9-8f0d-4d78-91c1-478731bea3b9", "role": "worker", "generation": 0,
                        "state": "launch_failed", "owner": "gone", "initialized": False, "program": "[ap:KBPGUM]",
                        "socket": "[ap:9OV06W]", "parent": None, "owning_conductor": CONDUCTOR_001,
                        "pending_escalations": [LAUNCH_ESCALATION], "summary": True}
# The host's incident records for those two escalations (its `incident` answers, in their deciding fields).
INCIDENTS = {ESCALATION: {"incident_id": ESCALATION, "generation": 1, "category": "infrastructure_error",
                          "handler": "escalate", "detail": {"failure": "FileNotFoundError",
                                                            "durable_acceptance": "withheld"}},
             LAUNCH_ESCALATION: {"incident_id": LAUNCH_ESCALATION, "generation": 0, "category": "launch_failure",
                                 "handler": "alert_no_retry", "detail": {"failure": "FileNotFoundError",
                                                                         "automatic_respawn": False}}}


def test_a_session_the_host_lost_reads_unclear_whatever_its_state_and_owner_say(monkeypatch):
    """CF-20 (MasterSpec §8.3, A-3): the four KBPGUM workers read `landed, nothing pending` before the fix. Their
    durability failure makes each live and unclear, on its own socket, with no incident read; the Conductor's open
    turn still wins; the failed launch's other escalation is read once and changes nothing."""
    import oc_claude
    from claude_headless import client
    reads = []

    def call(method, **params):
        if method in ("session", "live", "inventory", "changes", "quota", "seat_facts"):   # the question verbs, as an older host answers them (items 55-56)
            from claude_headless.client import HostError
            raise HostError("ValueError: unknown method", code="unknown_method")  # a current host answers the question verbs with a TYPED unknown_method (L3a); the old-host fallback keys on the code, no longer on this text
        reads.append((method, params))
        return INCIDENTS.get(params.get("incident_id"))

    records = KBPGUM_LOST + [KBPGUM_CONDUCTOR, KBPGUM_LAUNCH_FAILED]
    monkeypatch.setattr(oc_claude, "connect", lambda **k: SimpleNamespace(call=call, health={}))
    monkeypatch.setattr(client, "list_all", lambda call_, **k: [dict(r) for r in records])
    _room_of(monkeypatch, roots={"[ap:KBPGUM]": {"name": "[ap:KBPGUM] fixture", "note": "", "registry": []}},
             claude=[_claude_card(r) for r in records])
    got = F.live_sessions("[ap:KBPGUM]")
    assert got["readable"] is True
    assert {(s["id"][:11], s["socket"], s["live"], s["why"]) for s in got["sessions"]} == {
        ("cc-0a98a697", "[ap:626D0F]", True, "unclear"), ("cc-4a291201", "[ap:RALZ6U]", True, "unclear"),
        ("cc-4535d837", "[ap:K8LV20]", True, "unclear"), ("cc-e8448977", "[ap:Y5V2V9]", True, "unclear"),
        ("cc-1d9c1c2e", None, True, "turn running"), ("cc-f2bed9f9", "[ap:9OV06W]", False, "landed, nothing pending")}
    assert reads == [("incident", {"execution_id": "cc-f2bed9f9-8f0d-4d78-91c1-478731bea3b9",
                                   "incident_id": LAUNCH_ESCALATION, "wait": False})]


def _host_does_not_answer(incident_id):
    raise ConnectionError("the Claude host does not answer")


# cc-0a98a697 after an operator's `--clear-infrastructure` (Host.clear_infrastructure_error drops the fields and
# records a retention gap) with its escalation left undecided.
CLEARED = dict(KBPGUM_LOST[0], infrastructure_error=None, infrastructure_error_at=None,
               state_before_infrastructure_error=None, retention_gap={"disposition": "storage works again"})


@pytest.mark.parametrize("record, incident, why", [
    (CLEARED, INCIDENTS.get, "unclear"),                                   # the escalation outlives the clear
    (CLEARED, _host_does_not_answer, "unclear"),                           # an incident the host cannot answer for
    (CLEARED, {}.get, None),                                               # the host has no incident by that id
    (dict(CLEARED, pending_escalations=[LAUNCH_ESCALATION]), INCIDENTS.get, None),   # another category
    (CLEARED, None, None),                                                 # no reader: no escalation is read
    (dict(CLEARED, incident_unpersisted=True, pending_escalations=[]), None, "unclear"),  # the store kept no incident
    (dict(KBPGUM_LOST[0], pending_message_uuids=["m1"]), INCIDENTS.get, "input unanswered"),   # live reasons win
    (dict(KBPGUM_LOST[0], background_tasks={"t1": {}}), INCIDENTS.get, "background work pending"),
])
def test_an_infrastructure_error_escalation_or_an_unreadable_one_reads_unclear(record, incident, why):
    assert F.claude_in_flight(record, incident=incident) == why


# ---------------------------------------------------------------------------------------------------------------
# The close-evidence readers, moved here from the cut (MasterSpec §7.3, A-2): the sweep is the one place that reads
# headings and gate records. Every case asserts the same recognition through S.close_evidence (the closure and its
# kind, or its absence) or S.matches (the rule), never the removed planner's lanes, keeps or scopes.
# ---------------------------------------------------------------------------------------------------------------

_UNSET = object()
NAVIGATOR_FINISHED = ("SkyView: [ap:SKY]\nsession_role: NAVIGATOR\n\nWrite a concise account. Steer no / review_audit / "
                      "ask_human as your manual.\n\nFor the human → [ap:CHILD]\n\nresolved_dispatch: |\n  read all\n\n"
                      "Steer: no — nothing needs steering.")


def ev_row(identifier, *, parent=ROOT, name=None, note="", modified=T0, created=_UNSET, is_dock=False):
    """An inventory row for the readers: parent defaults to the program root, both times to `modified`."""
    return inventory_row({"id": identifier, "name": name if name is not None else f"[ap:{identifier.upper()}] record",
                          "note": note, "parent_id": parent, "is_dock": is_dock,
                          "modifiedAt": modified, "createdAt": modified if created is _UNSET else created})


def gate(**fields):
    return "```yaml\ngate_record: " + json.dumps(fields) + "\n```"


def evidence(rows, warnings=None):
    """(closures, final_scopes) as the sweep reads them, beneath the program root."""
    return S.close_evidence(rows, HandleIndex(rows), S._subtrees(rows), root_id=ROOT, warnings=warnings)


def swept_rules(rows, window=2):
    """{handle: rule} for every match, so a case says which S-rule now carries the behaviour."""
    return {S.handle_of(m["row"]): m["rule"] for m in S.matches(rows, ROOT, window=window)}


# --- C1: typed root records, settled audit Docks and the notes that close nothing (test_oc_archive_c1) -----------

@pytest.mark.parametrize("artifact", ["Decision", "Verdict", "Handoff"])
def test_each_root_gate_record_kind_closes_without_title_or_written_cutoff(artifact):
    record = ev_row("record", name="[ap:RECORD] arbitrary words", note=gate(artifact=artifact), modified=200)
    human = ev_row("human", parent="record", modified=300)
    closures, _finals = evidence([record, human])
    assert closures["record"]["kind"] == "typed_gate_record"
    assert closures["record"]["close_at"] == 300
    assert closures["record"]["lineage"] == ["human", "record"]
    assert swept_rules([record, human]) == {"[ap:RECORD]": "S4"}


@pytest.mark.parametrize("artifact", ["Result", "Consolidation"])
def test_a_root_typed_result_or_consolidation_alone_is_no_s4_record(artifact):
    """DECISION [ap:TZBKKU] item 1, at the root as below it: a typed Result is S3's to judge (its real ending)
    and a Consolidation S1's (an accepted FINAL); the gate record alone closes nothing. These two kinds were
    the former [Result] and [Consolidation] cases of the test above."""
    record = ev_row("record", name="[ap:RECORD] arbitrary words", note=gate(artifact=artifact), modified=200)
    human = ev_row("human", parent="record", modified=300)
    closures, _finals = evidence([record, human])
    assert "record" not in closures
    assert swept_rules([record, human]) == {}


@pytest.mark.parametrize("key", ["conductor_report", "program_seal"])
def test_other_typed_root_blocks_close_and_children_mean_subtrees(key):
    record = ev_row("record", note=f"```yaml\n{key}: {{version: 1}}\n```", modified=100)
    child = ev_row("child", parent="record", modified=101)
    grandchild = ev_row("grandchild", parent="child", modified=103)
    closures, _finals = evidence([record, child, grandchild])
    assert closures["record"]["kind"] == key
    assert closures["record"]["close_at"] == 103
    assert closures["record"]["lineage"] == ["child", "grandchild", "record"]


@pytest.mark.parametrize("verdict", ["GO", "AMEND", "NO-GO", "REVISE", "UPHOLD"])
def test_root_dock_closes_from_one_settled_verdict_child(verdict):
    dock = ev_row("dock", is_dock=True, modified=1)
    result = ev_row("verdict", parent="dock", note=gate(artifact="Verdict", verdict=verdict), modified=10)
    human = ev_row("human", parent="verdict", modified=12)
    other = ev_row("other", parent="dock", modified=9)
    closures, _finals = evidence([dock, result, human, other])
    assert closures["dock"]["kind"] == "closed_audit_dock"
    assert closures["dock"]["close_at"] == 12
    assert closures["dock"]["lineage"] == ["human", "verdict"]
    assert swept_rules([dock, result, human, other]) == {"[ap:DOCK]": "S4"}


@pytest.mark.parametrize("count", [0, 2])
def test_root_audit_dock_with_no_or_two_verdicts_is_not_closed(count):
    rows = [ev_row("dock", is_dock=True)]
    rows.extend(ev_row(f"verdict{n}", parent="dock", note=gate(artifact="Verdict", verdict="GO"), modified=10)
                for n in range(count))
    assert evidence(rows)[0] == {}
    assert S.matches(rows, ROOT, window=2) == []


def test_a_later_edit_inside_a_settled_audit_dock_is_the_last_write_not_a_lineage_member():
    """The planner's `later_edit_after_close` hard hold is gone with the cut's reader: a later sibling edit is not
    lineage (close_at stays the verdict's time) and only makes the page's last write later, which the W window measures."""
    dock = ev_row("dock", is_dock=True, modified=1)
    verdict = ev_row("verdict", parent="dock", note=gate(artifact="Verdict", verdict="GO"), modified=10)
    other = ev_row("other", parent="dock", modified=11)
    closures, _finals = evidence([dock, verdict, other])
    assert closures["dock"]["kind"] == "closed_audit_dock"
    assert closures["dock"]["close_at"] == 10 and closures["dock"]["lineage"] == ["verdict"]
    [match] = S.matches([dock, verdict, other], ROOT, window=2)
    assert (match["rule"], match["kind"], match["last"]) == ("S4", "closed_audit_dock", 11)


@pytest.mark.parametrize("note", ["authorization granted", "steer this", "old brief", "plain note",
    "```yaml\ndispatch: {artifact: Decision}\n```", "> ```yaml\n> gate_record: {artifact: Decision}\n> ```",
    "Example:\n```yaml\ngate_record: {artifact: Decision}\n```", "Example:\ngate_record:\n  artifact: Decision\n",
    pytest.param("```markdown\ngate_record:\n  artifact: Decision\n```", id="markdown-quote"),
    pytest.param("````markdown\n```yaml\ngate_record: {artifact: Decision}\n```\n````", id="nested-quote")])
def test_untyped_dispatch_and_quoted_examples_close_nothing(note):
    record = ev_row("record", name="[ap:RECORD] DECISION GO closed", note=note)
    closures, finals = evidence([record])
    assert closures == {} and finals == {}
    assert S.matches([record], ROOT, window=2) == []


def test_a_typed_record_below_the_root_level_is_s4_evidence():
    """Rev 5's S4 anywhere beneath the root (CF-13; Q&A [ap:57Q74R]) supersedes the former
    test_a_typed_record_below_the_root_level_is_not_swept_evidence: the same nested Decision is now S4."""
    container = ev_row("container")
    record = ev_row("record", parent="container", note=gate(artifact="Decision"))
    assert {i: c["kind"] for i, c in evidence([container, record])[0].items()} == {"record": "typed_gate_record"}
    assert swept_rules([container, record]) == {"[ap:RECORD]": "S4"}


def test_multitick_actual_yaml_record_is_not_a_markdown_example():
    record = ev_row("record", note="````yaml\ngate_record: {artifact: Decision}\n````")
    closures, _finals = evidence([record])
    assert closures["record"]["kind"] == "typed_gate_record" and closures["record"]["close_at"] == T0


# --- fence grammar: a fenced example is never an actual Result or gate record (test_oc_archive_hardening) --------

def test_tilde_fenced_result_is_not_an_actual_result():
    candidate = ev_row("socket", note="Still writing; example:\n~~~markdown\n## Result\nnot written yet\n~~~\n")
    assert evidence([candidate])[0] == {}
    assert S.matches([candidate], ROOT, window=2) == []


def test_tilde_fenced_partial_does_not_cancel_the_actual_result():
    candidate = ev_row("socket", note="## Result\nDelivered.\n~~~markdown\n## PARTIAL\nexample only\n~~~\n")
    closures, _finals = evidence([candidate])
    assert closures["socket"]["kind"] == "completed_result"


def test_tilde_markdown_gate_is_not_authority_but_yaml_gate_still_is():
    note = "~~~markdown\ngate_record:\n  artifact: Decision\n~~~\n"
    assert evidence([ev_row("decision", note=note)])[0] == {}
    closures, _finals = evidence([ev_row("decision", note=note.replace("~~~markdown", "~~~yaml"))])
    assert closures["decision"]["kind"] == "typed_gate_record"


@pytest.mark.parametrize("fence", ["```", "~~~"])
@pytest.mark.parametrize("prefix", ["   ", "\t", "inline "])
def test_indented_or_inline_fenced_result_is_not_completion_and_yaml_own_records_survive(fence, prefix):
    note = f"{prefix}{fence}markdown\n## Result\nexample\n{prefix}{fence}\n"
    assert evidence([ev_row("socket", note=note)])[0] == {}
    # YAML own records still count before the shared bare-fallback stripper;
    # only actual line-leading whitespace, not an inline prose label, is a fence.
    indent = prefix if not prefix.strip() else ""
    yaml_note = f"{indent}{fence}yaml\ngate_record:\n  artifact: Decision\n{indent}{fence}\n"
    closures, _finals = evidence([ev_row("decision", note=yaml_note)])
    assert closures["decision"]["kind"] == "typed_gate_record"


@pytest.mark.parametrize("fence", ["```", "~~~"])
@pytest.mark.parametrize("prefix", ["   ", "\t", "inline "])
def test_indented_or_inline_fenced_partial_cannot_cancel_the_actual_result(fence, prefix):
    note = f"## Result\nDelivered.\n{prefix}{fence}markdown\n## PARTIAL\nexample\n{prefix}{fence}\n"
    closures, _finals = evidence([ev_row("socket", note=note)])
    assert closures["socket"]["kind"] == "completed_result"


# --- the actual Result section, the FINAL's lineage and its decoys (test_oc_archive_scopes) ---------------------

@pytest.mark.parametrize("note,closed", [("## Result\ndone", True), ("## Result\ndone\n## PARTIAL\nunfinished", False),
    ("## PARTIAL\nold\n## Result\ndone", True), ("## Result\ndone\n## Continuation\nresumed", False),
    ("## Continuation\nresumed\n## Result\ndone", True), ("## Result\ndone\n```md\n## Continuation\n```", True),
    ("## Result\ndone\n> ## Continuation\nexample", True), ("```md\n## Result\n```", False), ("done label", False)])
def test_socket_completion_is_the_actual_section_not_the_title(note, closed):
    socket = ev_row("socket", name="[ap:SOCKET] RESULT · done", note=note)
    closures, _finals = evidence([socket])
    assert ("socket" in closures) == closed
    if closed:
        assert closures["socket"]["kind"] == "completed_result"
        assert swept_rules([socket]) == {"[ap:SOCKET]": "S3"}
    else:
        assert S.matches([socket], ROOT, window=2) == []


def test_final_dispatch_decoy_prefix_and_quoted_example_do_not_close_scope():
    notes = ["```yaml\ndispatch: {artifact: Consolidation, kind: FINAL, status: accepted, scope: '[ap:UNIT]'}\n```",
             gate(artifact="Consolidation", kind="PREFIX", status="accepted", scope="[ap:UNIT]"),
             "> ```yaml\n> gate_record: {artifact: Consolidation, kind: FINAL, status: accepted, scope: '[ap:UNIT]'}\n> ```"]
    for note in notes:
        unit, record = ev_row("unit"), ev_row("f", parent="unit", note=note)
        closures, finals = evidence([unit, record])
        assert closures == {} and finals == {}
        assert S.matches([unit, record], ROOT, window=2) == []


def test_n02_prime_decision_lineage_is_what_the_finals_closure_records():
    scope = ev_row("n02", name="[ap:TU079L] record", modified=1792864300)
    certification = ev_row("1e1f9c06-1111-2222-3333-444444444444", parent="n02", name="[ap:PSEVN4] record",
                           note=gate(artifact="Decision"), modified=1792864433)
    human = ev_row("7045b18d-1111-2222-3333-444444444444", parent=certification["id"], name="[ap:ZBKLBJ] record",
                   modified=1792864419)
    verdict = ev_row("v", parent="n02", name="[ap:DAH6TT] record", note=gate(artifact="Verdict"), modified=1792864360)
    result = ev_row("r", parent="n02", name="[ap:BZGCML] record", note=gate(artifact="Result"), modified=1792864360)
    audit = ev_row("ba658cef-1111-2222-3333-444444444444", parent="n02", name="[ap:AUDIT] record", modified=1792864361)
    terminal = ev_row("ae39137b-1111-2222-3333-444444444444", parent="n02", name="[ap:E45JKZ] record", modified=1792864425,
                      note=gate(artifact="Consolidation", kind="FINAL", status="accepted",
                                covers={"scope": "[ap:TU079L] and [ap:DAH6TT]",
                                        "rows": ["[ap:PSEVN4]", "[ap:DAH6TT]", "[ap:BZGCML]", "ba658cef"]},
                                accepted={"decision": "none (SELECT)"}, sources=["[ap:PSEVN4]"],
                                evidence=["[ap:PSEVN4]"]))
    rows = [scope, terminal, certification, human, verdict, result, audit]
    closures, _finals = evidence(rows)
    assert set(closures) == {"n02"}  # later scope tokens are references, not closures
    assert closures["n02"]["kind"] == "accepted_final"
    assert closures["n02"]["close_at"] == 1792864433
    assert set(closures["n02"]["lineage"]) == {terminal["id"], certification["id"], human["id"]}
    assert swept_rules(rows) == {"[ap:TU079L]": "S1"}


# --- write-once records: the tag families at any depth and the finished Navigator socket (test_oc_archive_now) ---

def test_steers_and_qas_close_by_their_tag_at_any_depth():
    working = ev_row("working", name="📁 Working notes")
    steer = ev_row("steer", parent="working", name="[ap:STEER] 📨 Steer · for the Manager #prog-steer--expand",
                   note="message")
    root_steer = ev_row("rootsteer", name="[ap:ROOTSTEER] 📨 Steer · root-level #prog-steer", note="message")
    holder = ev_row("holder", parent="working", name="living page")
    deep_qa = ev_row("qadeep", parent="holder", name="[ap:QADEEP] 💬 Q&A · deep #prog-steer--expand",
                     note="**Question:** q\n**Answer:** a")
    rows = [working, steer, root_steer, holder, deep_qa]
    closures, _finals = evidence(rows)
    assert {i: c["kind"] for i, c in closures.items()} == {
        "steer": "exchange_record", "rootsteer": "exchange_record", "qadeep": "exchange_record"}
    assert closures["steer"]["close_at"] == T0 and closures["steer"]["lineage"] == ["steer"]
    # rev 5: the untagged "living page" directly in Working notes is S5 (five work days), never S2
    assert swept_rules(rows) == {"[ap:STEER]": "S2", "[ap:ROOTSTEER]": "S2", "[ap:QADEEP]": "S2", "holder": "S5"}


def test_title_only_and_near_miss_tags_do_not_close():
    working = ev_row("working", name="📁 Working notes")
    rows = [working,
            ev_row("t1", parent="working", name="📨 Steer · no tag"),
            ev_row("t2", parent="working", name="💬 Q&A · no tag"),
            ev_row("t3", parent="working", name="x #prog-steering"),
            ev_row("t4", parent="working", name="y #prog-steer-x"),
            ev_row("t5", parent="working", name="z", note="prog-steer in prose")]
    assert evidence(rows)[0] == {}
    # no S2 from a title or a near-miss tag; each page sits directly in Working notes, so rev 5's S5 lists it
    assert swept_rules(rows) == dict.fromkeys(["t1", "t2", "t3", "t4", "t5"], "S5")


def test_declared_closed_tag_closes():
    page = ev_row("page", name="[ap:PAGE] 🗄️ ConductorState archive · v83 #prog-closed",
                  note="conductor_state_v83: {}")
    closures, _finals = evidence([page])
    assert closures["page"]["kind"] == "declared_closed"
    assert swept_rules([page]) == {"[ap:PAGE]": "S2"}


def test_missing_record_time_gives_no_closure_and_a_warning():
    steer = ev_row("steer", name="📨 Steer #prog-steer--expand", created=None, modified=None)
    warnings = []
    closures, _finals = evidence([steer], warnings=warnings)
    assert closures == {}
    assert [w for w in warnings if w.startswith("record_time_missing") and "steer (exchange_record)" in w]


def test_finished_navigator_socket_closes_unfinished_prompt_only_and_untagged_do_not():
    working = ev_row("working", name="📁 Working notes")
    done = ev_row("navdone", parent="working", name="[ap:NAVD1] Navigator · U01 #prog-navigator--expand",
                  note=NAVIGATOR_FINISHED)
    child = ev_row("navchild", parent="navdone", name="[ap:NAVC1] 🧭 🗣️ For the human · Navigator · U01 #prog-human",
                   note="account")
    prompt_only = ev_row("navprompt", parent="working", name="[ap:NAVP1] Navigator · U02 #prog-navigator--expand",
                         note="Write an account.\nSteer: no | review_audit | ask_human as your manual\nThen stop.")
    untagged = ev_row("navuntagged", parent="working", name="[ap:NAVU1] Navigator · U03", note=NAVIGATOR_FINISHED)
    rows = [working, done, child, prompt_only, untagged]
    closures, _finals = evidence(rows)
    assert list(closures) == ["navdone"] and closures["navdone"]["kind"] == "navigator_account"
    assert closures["navdone"]["lineage"] == ["navchild", "navdone"]
    # the unfinished prompt and the untagged socket are never S2; directly in Working notes, rev 5's S5 lists them
    assert swept_rules(rows) == {"[ap:NAVD1]": "S2", "[ap:NAVP1]": "S5", "[ap:NAVU1]": "S5"}


def test_print_sweep_summarizes_held_caps_candidates_and_hides_ended_sessions():
    def m(i, rule, gate):
        return {"row": {"id": f"id{i}", "ap_id": f"[ap:M{i:05d}]", "name": f"Page {i}", "order": i},
                "rule": rule, "ref": f"[ap:M{i:05d}]", "kind": "completed_result", "needs": 2, "gate": gate}

    wf = [m(i, "S3", None) for i in range(30)]
    held = [m(100, "S4", "pin"), m(101, "S3", "live socket")] + [m(200 + i, "S2", "already frozen") for i in range(5)] \
        + [m(300 + i, "S3", "window 1/2 work days") for i in range(3)]
    data = {
        "program": "[ap:PROGRM]", "title": "P", "root": "r", "apply": False,
        "matches": wf + held, "would_freeze": wf, "applied": [],
        "live": {"readable": True, "notes": [], "sessions": [
            {"id": "cc-live", "role": "worker", "socket": "[ap:LIVE01]", "live": True, "why": "turn running"},
            {"id": "ses-dead", "role": "helper", "socket": "[ap:DEAD01]", "live": False, "why": "landed, nothing pending"},
        ]},
        "work": {"days": ["2026-12-06", "2026-12-07"]}, "problems": [], "settings": {"window_work_days": 2},
    }
    lines = []
    S.print_sweep(data, out=lines.append)
    out = "\n".join(lines)
    assert "30 would freeze (S3 30)" in out and "10 held (5 already frozen, 3 window, 1 live socket, 1 pin)" in out
    assert "[ap:M00000]" in out and "[ap:M00024]" in out and "[ap:M00025]" not in out
    assert "+5 more candidates · --all" in out
    assert "held: pin" in out and "held: live socket" in out
    assert "+8 more held matches · --all" in out
    assert "already frozen" in out and "[ap:M00200]" not in out
    assert "cc-live worker · socket [ap:LIVE01] · live: turn running" in out
    assert "ses-dead" not in out and "1 ended" in out

    all_lines = []
    S.print_sweep(data, out=all_lines.append, show_all=True)
    all_out = "\n".join(all_lines)
    assert "[ap:M00029]" in all_out and "[ap:M00204]" in all_out and "[ap:M00302]" in all_out
    assert "+5 more candidates" not in all_out and "ses-dead" not in all_out

