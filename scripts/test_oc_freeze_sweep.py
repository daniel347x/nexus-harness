"""The sweep (MasterSpec [ap:NMAS6N] §7.3, rev 4's per-program dry run) and the live-session reader (§8.3, rev 3)."""
import asyncio
import json
from types import SimpleNamespace

import pytest

import oc_freeze as F
import oc_freeze_sweep as S
import oc_registry
from oc_archive_inventory import inventory_row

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
    }                                                # [ap:CONT01] (titled as continuing) never matches
    assert sorted(S.handle_of(m["row"]) for m in data["would_freeze"]) == \
        ["[ap:DECIDE]", "[ap:QANDA1]", "[ap:REPORT]", "[ap:SOCK01]", "[ap:UNIT01]"]
    assert data["applied"] == []


def test_a_program_with_no_work_day_lists_its_matches_with_that_gate(monkeypatch):
    data = run_sweep(monkeypatch, [])
    held = verdicts(data)
    assert held["[ap:UNIT01]"] == ("S1", "no work day") and held["[ap:SOCK01]"] == ("S3", "no work day")
    assert held["[ap:PINNED]"] == ("S4", "pin") and data["would_freeze"] == []
    one = run_sweep(monkeypatch, ["2026-11-24"])
    assert verdicts(one)["[ap:SOCK01]"] == ("S3", "window 1/2 work days")
    assert verdicts(one)["[ap:QANDA1]"] == ("S2", None)


def test_unclear_sessions_hold_every_match(monkeypatch):
    unclear = {"readable": False, "notes": ["the Claude host does not answer"], "sessions": []}
    data = run_sweep(monkeypatch, ["2026-11-21", "2026-11-23"], live=unclear)
    assert {gate for _rule, gate in verdicts(data).values()} >= {"live socket (unclear: the sessions could not be read)"}
    assert data["would_freeze"] == []


def test_apply_freezes_only_the_ungated_outermost_matches_with_their_rule_as_basis(monkeypatch, capsys):
    daemon = Daemon()
    data = run_sweep(monkeypatch, ["2026-11-21", "2026-11-23", "2026-11-24"], apply=True, daemon=daemon)
    sent = [(p["handles"], p["basis"], p["basis_ref"]) for _f, verb, p in daemon.calls if verb == "freeze"]
    assert sorted(sent) == [(["[ap:DECIDE]"], "sweep_S4", "[ap:DECIDE]"), (["[ap:QANDA1]"], "sweep_S2", "[ap:QANDA1]"),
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


def test_live_sessions_reads_the_programs_claude_and_opencode_sessions_with_their_sockets(monkeypatch):
    import oc_claude
    import oc_view_now
    from claude_headless import client
    records = [
        {"execution_id": "cc-cond", "role": "conductor", "program": "[ap:PROGRM]", "socket": None,
         "state": "ready", "owner": "host", "native_session_state": "idle", "primary_turn_open": False},
        {"execution_id": "cc-help", "role": "helper", "parent": "cc-cond", "socket": "[ap:HELP01]",
         "state": "exited", "owner": "gone", "pending_message_uuids": ["m1"]},
        {"execution_id": "cc-other", "role": "worker", "program": "[ap:OTHERP]", "socket": "[ap:X]",
         "state": "ready", "owner": "host", "native_session_state": "running"}]
    monkeypatch.setattr(oc_claude, "connect", lambda **k: SimpleNamespace(call=lambda method, **p: None))
    monkeypatch.setattr(client, "list_all", lambda call, **k: records)
    window = oc_view_now.Window(
        sessions=[{"id": "ses_a", "title": "worker", "metadata": json.dumps({"program": "[ap:PROGRM]", "socket": "[ap:OC0001]",
                                                                             "kind": "seat"})},
                  {"id": "ses_b", "title": "[ap:PROGRM] helper", "metadata": {"socket": "[ap:OC0002]", "kind": "helper"}}],
        status={"ses_a": "busy"}, status_ok=True, source_status={"opencode": "ok", "claude": "ok"})
    monkeypatch.setattr(oc_view_now, "window_inventory", lambda cut, programs=(): window)
    got = F.live_sessions("[ap:PROGRM]")
    assert got["readable"] is True
    assert {(s["id"], s["socket"], s["live"], s["why"]) for s in got["sessions"]} == {
        ("cc-cond", None, False, "landed, nothing pending"),
        ("cc-help", "[ap:HELP01]", True, "input unanswered"),
        ("ses_a", "[ap:OC0001]", True, "turn running"),
        ("ses_b", "[ap:OC0002]", False, "landed, nothing pending")}
    window.source_status["opencode"] = "unavailable"
    assert {s["why"] for s in F.live_sessions("[ap:PROGRM]")["sessions"] if s["backend"] == "opencode"} == {"unclear"}
