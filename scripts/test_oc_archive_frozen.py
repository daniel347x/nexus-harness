"""C2, the cut (MasterSpec [ap:NMAS6N] §6): only ripe frozen roots move, read from the freeze facts (A-2, A-3).

Fakes only: the freeze verbs are Unit N's ([ap:ERJE99] interfaces); nothing here touches Workflowy or the ledger.
`ripe_facts` and `FreezeDaemon` are shared with the other archive tests.
"""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import pytest

import oc_archive_cut as A
import oc_archive_daily as D
import oc_freeze as F
from oc_archive_inventory import inventory_row

ROOT_ID = "00000000-0000-4000-8000-000000000000"
NOW = 1795600000.0  # 2026-11-25 04:46 America/New_York: today, never a complete work day
FROZEN_AT = "2026-11-20T12:00:00Z"
DAYS = ["2026-11-21", "2026-11-23", "2026-11-24"]  # complete work days after the freeze day
SETTINGS = {"window_work_days": 2, "day_zone": "America/New_York", "release_grace_days": 2,
            "idle_release_after_days": 0}


def uid(n):
    return f"{n:08x}-1111-4111-8111-111111111111"


def node(n, name, parent=ROOT_ID, note="", **kw):
    return {"id": uid(n), "uuid": uid(n), "name": name, "note": note, "parent_id": parent, "created_at": 1,
            "modified_at": 1, **kw}


ROOT = {"id": ROOT_ID, "uuid": ROOT_ID, "name": "[ap:PROGRM] 🧊 PROGRAM · Test — long title #prog-root", "note": "",
        "parent_id": "vault"}


def ripe_facts(frozen, *, at=FROZEN_AT, days=DAYS, pins=(), release=None, live=(), unresolved=(), verified=None,
               problems=(), malformed=0, **entry):
    """A readable facts bundle (cut.read_facts' shape) in which every id in `frozen` is registered, marked,
    uncontested, frozen at `at`, has waited out W=2 work days by NOW and verifies equal, unless told otherwise."""
    roots = [{"root": i, "handle": i[:8], "status": "frozen", "registered": True, "marked": True, "contested": False,
              "frozen_at": at, "basis": "accepted_final", "by": "test", **entry} for i in frozen]
    return {"freeze": {"readable": True, "problems": list(problems),
                       "status": {"success": True, "register": {"readable": True, "malformed": malformed},
                                  "settings": {"freeze_tag": "frozen", "pin_tag": "pinned"},
                                  "enclosing_frozen_roots": []},
                       "roots": roots, "pins": [{"node": p} for p in pins], "release": release,
                       "work": {"days": list(days), "counted": len(days), "excluded": {}, "lines": len(days),
                                "last": None, "last_unknown": None, "untimed": 0},
                       "settings": dict(SETTINGS)},
            "unavailable": None, "live": {"readable": True, "sessions": list(live), "notes": []},
            "sockets": {"ids": {s["node"]: [s] for s in live}, "unresolved": list(unresolved)},
            "verified": {i: "equal" for i in frozen} if verified is None else verified, "verify_problem": None}


def moved_ids(plan):
    return [e["row"]["id"] for e in plan["program"] + plan["working"]]


def stays(plan):
    return {e["row"]["id"]: e["reasons"] for e in plan["stays"]}


class FreezeDaemon:
    """Unit N's node verbs as [ap:ERJE99] states them, over an in-memory register; `known=False` is a daemon before
    the restart (unknown_operation for every freeze verb, forbidden_parameter for verified_export)."""

    def __init__(self, *, known=True, roots=(), answers=None, pins=(), release=None, lines=(), delete_reply=None):
        self.known, self.roots, self.answers = known, list(roots), dict(answers or {})
        self.pins, self.release, self.lines, self.calls = list(pins), release, list(lines), []
        self.delete_reply = delete_reply

    @staticmethod
    def unknown(verb):
        return json.dumps({"success": False, "operation": None,
                           "error": {"code": "unknown_operation", "message": f"Unknown node operation {verb!r}."}})

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        if verb.startswith("freeze") or verb == "activity":
            if not self.known:
                return self.unknown(verb)
            if verb == "freeze.status":
                return json.dumps({"success": True, "settings": {"freeze_tag": "frozen", "pin_tag": "pinned"},
                                   "register": {"path": "r", "readable": True, "events": 1, "malformed": 0},
                                   "journal": {"path": "j", "exists": True}, "frozen_roots": self.roots,
                                   "registered_without_mark": [], "enclosing_frozen_roots": [],
                                   "pins": [{"node": p} for p in self.pins], "release": self.release})
            if verb == "freeze.verify":
                return json.dumps({"success": True, "results": [
                    {"handle": h, "root": h, "answer": self.answers.get(h, "equal")} for h in params["handles"]]})
            if verb == "activity":
                return json.dumps({"success": True, "journal": "state", "lines": self.lines, "count": len(self.lines),
                                   "truncated": 0, "malformed": 0})
        if verb == "delete":
            if "verified_export" in params and not self.known:
                return json.dumps({"success": False, "error": {"code": "forbidden_parameter",
                                                               "message": "forbidden parameter 'verified_export'"}})
            return json.dumps(self.delete_reply or {"success": True, "detail": {"deleted_id": params["node_handle"]}})
        raise AssertionError((family, verb, params))


# ---------------------------------------------------------------------------------------------------------------
# §6.2: candidates, one test per condition, and the holds (A-3)
# ---------------------------------------------------------------------------------------------------------------

def program(*extra):
    """A program with a ripe frozen root (with a nested frozen root and a child), a finished page that is not
    frozen, and a frozen root inside the Working notes."""
    return [node(1, "⚡ RESULT · unit A #frozen", note="## Result\ndone"),
            node(2, "nested record #frozen", parent=uid(1)), node(3, "child", parent=uid(2)),
            node(4, "⚡ RESULT · unit B, not frozen", note="## Result\ndone"),
            node(5, "📁 Working notes"), node(6, "⚡ QUICK · done #frozen", parent=uid(5)), *extra]


def test_a_plan_lists_only_frozen_roots_and_moves_each_ripe_one_whole():
    plan = A.plan_cut(ROOT, program(), ripe_facts([uid(1), uid(2), uid(6)]), now=NOW)
    assert plan["candidates"] == [uid(1), uid(6)]  # the nested frozen root moves with its outer root; the page
    assert [e["row"]["id"] for e in plan["program"]] == [uid(1)]  # titled RESULT but not frozen is no candidate
    assert [e["row"]["id"] for e in plan["working"]] == [uid(6)]  # the Working-notes lane, as before
    assert plan["program"][0]["member_ids"] == sorted([uid(1), uid(2), uid(3)])
    assert (plan["program"][0]["ripe"], plan["stays"], plan["holds"]) == ("window", [], [])
    kept = plan["summary"]["kept"]["by_reason"]
    assert kept["not frozen"]["nodes"] == 3 and plan["summary"]["eligible"]["nodes"] == 4  # root, unit B, Working notes


@pytest.mark.parametrize("entry, reason", [
    ({"missing": True}, "marked, but the register holds no freeze"),
    ({"status": "thawed"}, "marked, but the register holds it thawed"),
    ({"unmarked": True}, "the register holds it frozen, but its mark is not on the page"),
    ({"contested": True, "contest": {"event": "refused", "at": "t", "verb": "node.edit"}}, "contested (refused t, node.edit)"),
])
def test_condition_1_register_frozen_uncontested_and_marked(entry, reason):
    rows = [node(1, "⚡ done #frozen")]
    if entry.pop("missing", False):
        facts = ripe_facts([])
        facts["verified"] = {uid(1): "unknown"}
    else:
        facts = ripe_facts([uid(1)], **entry)
    plan = A.plan_cut(ROOT, rows, facts, now=NOW)
    assert moved_ids(plan) == [] and stays(plan)[uid(1)][0].startswith(reason)


def test_condition_1_a_root_the_register_holds_but_the_page_does_not_mark_is_a_candidate_that_stays():
    plan = A.plan_cut(ROOT, [node(1, "⚡ done, mark deleted by hand")], ripe_facts([uid(1)], marked=False), now=NOW)
    assert plan["candidates"] == [uid(1)] and moved_ids(plan) == []
    assert stays(plan)[uid(1)] == ["the register holds it frozen, but its mark is not on the page"]


def test_condition_2_the_window_counts_only_complete_work_days_after_the_freeze_day():
    rows = [node(1, "⚡ done #frozen")]
    one = A.plan_cut(ROOT, rows, ripe_facts([uid(1)], days=["2026-11-20", "2026-11-24", "2026-11-25"]), now=NOW)
    assert moved_ids(one) == [] and stays(one)[uid(1)] == ["window 1/2 work days"]  # the freeze day and today never
    idle = A.plan_cut(ROOT, rows, ripe_facts([uid(1)], days=[]), now=NOW)  # a vacation: no work day, nothing ripens
    assert stays(idle)[uid(1)] == ["window 0/2 work days"]


RELEASE = {"released": True, "at": "2026-11-22T12:00:00Z", "by": "Dan", "reason": "stopped for good"}


@pytest.mark.parametrize("release, work, ripe, why", [
    (RELEASE, {}, True, "released 2026-11-22 07:00 by Dan"),
    ({**RELEASE, "at": "2026-11-24T12:00:00Z"}, {}, False, "its grace of 2 days ends 2026-11-26"),
    (RELEASE, {"last": F._epoch("2026-11-23T15:00:00Z")}, False, "ended at a work write on 2026-11-23"),
    (RELEASE, {"last_unknown": F._epoch("2026-11-23T15:00:00Z")}, False, "is unconfirmed"),
    (RELEASE, {"untimed": 1}, False, "is unconfirmed"),
    ({**RELEASE, "released": False, "event": "release_revoked"}, {}, False, None),
    ({**RELEASE, "at": "2026-11-19T12:00:00Z"}, {}, True, "released 2026-11-19 07:00 by Dan"),
])
def test_condition_2_a_recorded_release_ripens_after_its_grace_and_ends_at_a_work_write(release, work, ripe, why):
    facts = ripe_facts([uid(1)], days=[], release=release)
    facts["freeze"]["work"].update(work)
    plan = A.plan_cut(ROOT, [node(1, "⚡ done #frozen")], facts, now=NOW)
    if ripe:
        assert plan["program"][0]["ripe"] == "release" and why in plan["program"][0]["why"]
    else:
        assert moved_ids(plan) == []
        assert stays(plan)[uid(1)][0].startswith("window 0/2 work days")
        assert why is None or why in stays(plan)[uid(1)][0]


def test_paused_released_program_with_unfrozen_matches_sweeps_waits_grace_and_archives(monkeypatch):
    """Regression: a paused, released program whose finished pages were never frozen sweeps them under the standing
    release, waits out the full grace from their freeze time (even if the release is older than the grace), and
    archives them once the grace passes; a work write after the release still ends it."""
    import oc_freeze_sweep as S
    import oc_registry

    rel_at = "2026-12-01T20:00:00Z"
    sweep_at = "2026-12-05T19:00:00Z"  # four days after release: older than the 2-day grace
    rel = {"released": True, "at": rel_at, "by": "Dan", "reason": "paused and released"}
    t_before = F._epoch("2026-11-28T15:00:00Z")
    t_after = F._epoch("2026-12-02T15:00:00Z")
    rows = [
        inventory_row({**ROOT, "created_at": t_before, "modified_at": t_before}),
        inventory_row(node(1, "[ap:SOCK01] ⚡ worker · done", note="prompt\n\n## Result\ndone",
                           created_at=t_before, modified_at=t_before)),
        inventory_row(node(2, "[ap:DEC001] ⚖️ DECISION · done", note="```yaml\ngate_record:\n  artifact: Decision\n```",
                           created_at=t_before, modified_at=t_before)),
        inventory_row(node(3, "[ap:WNOTES] 📁 Working notes", created_at=t_before, modified_at=t_before)),
        inventory_row(node(4, "[ap:NOTE01] scratch note", parent=uid(3), note="finished scratch",
                           created_at=t_before, modified_at=t_before)),
        inventory_row(node(5, "[ap:PIN001] ⚡ pinned · done #pinned", note="## Result\ndone",
                           created_at=t_before, modified_at=t_before)),
        inventory_row(node(6, "[ap:EDITED] ⚡ edited after release", note="## Result\ndone",
                           created_at=t_before, modified_at=t_after)),
    ]
    sweep_facts = {
        "readable": True, "problems": [], "roots": [], "pins": [], "release": rel,
        "work": {"days": [], "counted": 0, "excluded": {}, "lines": 0, "last": None, "last_unknown": None, "untimed": 0},
        "settings": dict(SETTINGS),
    }

    async def fake_program_facts(wf, program, rows_, root_id, *, journal="frozen"):
        return sweep_facts

    async def fake_registry(wf, note, **kw):
        return None, []

    monkeypatch.setattr(F, "program_facts", fake_program_facts)
    monkeypatch.setattr(F, "live_sessions", lambda program, registry=(): {"readable": True, "notes": [], "sessions": []})
    monkeypatch.setattr(oc_registry, "read_registry", fake_registry)
    swept = asyncio.run(S.sweep(FreezeDaemon(), "[ap:PROGRM]", apply=False, now=F._epoch(sweep_at),
                                inventory=(rows[0], rows)))
    assert sorted(S.handle_of(m["row"]) for m in swept["would_freeze"]) == ["[ap:DEC001]", "[ap:NOTE01]", "[ap:SOCK01]"]
    gates = {S.handle_of(m["row"]): m["gate"] for m in swept["matches"]}
    assert gates["[ap:PIN001]"] == "pin" and gates["[ap:EDITED]"] == "no work day"

    # Once frozen at sweep_at, the cut holds them for the full 2-day grace from sweep_at, then ripens them.
    frozen_ids = [uid(1), uid(2), uid(4)]
    cut_rows = [node(1, "[ap:SOCK01] ⚡ worker · done #frozen"),
                node(2, "[ap:DEC001] ⚖️ DECISION · done #frozen"),
                node(3, "[ap:WNOTES] 📁 Working notes"),
                node(4, "[ap:NOTE01] scratch note #frozen", parent=uid(3))]
    cut_facts = ripe_facts(frozen_ids, at=sweep_at, days=[], release=rel)
    mid_grace = A.plan_cut(ROOT, cut_rows, cut_facts, now=F._epoch("2026-12-06T19:00:00Z"))
    assert moved_ids(mid_grace) == []
    assert all("its grace of 2 days ends 2026-12-07" in reasons[0] for reasons in stays(mid_grace).values())

    after_grace = A.plan_cut(ROOT, cut_rows, cut_facts, now=F._epoch("2026-12-07T19:00:00Z"))
    assert sorted(moved_ids(after_grace)) == sorted(frozen_ids)
    assert all(e["ripe"] == "release" for e in after_grace["program"] + after_grace["working"])

    # A work write after the release still ends it even for roots frozen after the release.
    resumed_facts = ripe_facts(frozen_ids, at=sweep_at, days=[], release=rel)
    resumed_facts["freeze"]["work"]["last"] = F._epoch("2026-12-03T12:00:00Z")
    resumed = A.plan_cut(ROOT, cut_rows, resumed_facts, now=F._epoch("2026-12-07T19:00:00Z"))
    assert moved_ids(resumed) == []
    assert all("ended at a work write on 2026-12-03" in reasons[0] for reasons in stays(resumed).values())


@pytest.mark.parametrize("answer", ["changed", "unknown", None])
def test_condition_3_verify_must_answer_equal(answer):
    verified = {uid(1): answer} if answer else {}
    plan = A.plan_cut(ROOT, [node(1, "⚡ done #frozen")], ripe_facts([uid(1)], verified=verified), now=NOW)
    assert moved_ids(plan) == [] and stays(plan)[uid(1)] == [f"verify: {answer or 'not verified'}"]


def test_condition_4_no_pin_and_no_live_socket_inside():
    rows = [node(1, "⚡ done #frozen"), node(2, "parked page", parent=uid(1)), node(3, "⚡ other #frozen"),
            node(4, "page", parent=uid(3)), node(5, "⚡ third #frozen"), node(6, "a pinned page #pinned", parent=uid(5))]
    live = [{"node": uid(4), "id": "cc-live", "socket": "[ap:SOCK04]", "live": True, "why": "turn running"}]
    plan = A.plan_cut(ROOT, rows, ripe_facts([uid(1), uid(3), uid(5)], pins=[uid(2)], live=live), now=NOW)
    assert moved_ids(plan) == []
    assert stays(plan)[uid(1)] == [f"pinned: {uid(2)[:8]}"]
    assert stays(plan)[uid(3)] == ["live session cc-live (turn running) writes [ap:SOCK04]"]
    assert stays(plan)[uid(5)] == [f"pinned: {uid(6)[:8]}"]  # the #pinned mark on the page counts too


@pytest.mark.parametrize("change, hold", [
    ({"unavailable": "the daemon has no node.freeze.status yet"},
     "the daemon has no node.freeze.status yet (Unit N is not live)"),
    ({"freeze": {"readable": False, "problems": ["register unreadable: r"]}}, "the freeze facts cannot be read: register unreadable"),
    ({"malformed": 2}, "the freeze register has 2 malformed lines"),
    ({"live": {"readable": False, "sessions": [], "notes": ["the Claude host does not answer"]}}, "live sessions unclear"),
    ({"unresolved": [{"session": "cc-x", "socket": "[ap:GONE01]", "why": "resolves to no node (x)"}]}, "live session cc-x's socket"),
    ({"verify_problem": "freeze.verify failed: {}"}, "freeze.verify failed"),
    (None, "offline snapshot"),
])
def test_a_fact_that_cannot_be_read_holds_the_program_and_moves_nothing(change, hold):
    rows = [node(1, "⚡ done #frozen")]
    if change is None:
        facts = None
    else:
        facts = ripe_facts([uid(1)], malformed=change.pop("malformed", 0), unresolved=change.pop("unresolved", ()))
        facts.update(change)
    plan = A.plan_cut(ROOT, rows, facts, now=NOW)
    assert moved_ids(plan) == [] and plan["holds"][0].startswith(hold)
    assert D.plan_holds(plan) == plan["holds"] and stays(plan)[uid(1)][-1].startswith("the program is held: ")


def test_a_program_root_inside_a_frozen_page_has_no_candidate():
    facts = ripe_facts([uid(1)])
    facts["freeze"]["status"]["enclosing_frozen_roots"] = ["session-dock"]
    plan = A.plan_cut(ROOT, [node(1, "⚡ done #frozen")], facts, now=NOW)
    assert plan["candidates"] == [] and moved_ids(plan) == [] and any("leave with that page" in w for w in plan["warnings"])


def test_idle_release_is_named_and_never_applied():
    facts = ripe_facts([uid(1)], days=[])
    facts["freeze"]["settings"]["idle_release_after_days"] = 3
    plan = A.plan_cut(ROOT, [node(1, "⚡ done #frozen")], facts, now=NOW)
    assert moved_ids(plan) == [] and any(w.startswith("idle_release_after_days = 3 is set") for w in plan["warnings"])


@pytest.mark.parametrize("snapshot, program", [("demo", "[ap:TESTAA]"), ("demo2", "[ap:TESTBB]")])
def test_the_two_demo_programs_move_nothing(snapshot, program):
    """§10 C2's proof ([ap:5SWUPK]): neither demo program carries a frozen root, so neither has a candidate; offline
    the facts are not read either, so the program is held (A-3). Nothing moves."""
    data = json.loads((Path(__file__).parent / f"fixtures/safe_archiving/{snapshot}.snapshot.json").read_text("utf-8"))
    plan = A.plan_from_snapshot(data, program, A.DOCK_TAGS)
    assert (plan["candidates"], plan["program"], plan["working"], plan["stays"]) == ([], [], [], [])
    assert plan["holds"] == [A.OFFLINE] and plan["summary"]["eligible"]["bytes"] == 0


def test_the_cut_path_reads_no_prose():
    """A-2: the cut's path names none of the old planner's readers (the search the Result quotes)."""
    import re
    pattern = re.compile(r"conductor_state|state_record|state_node|keep_writable|active_scopes|in_flight|"
                         r"decode_cut_state|scope_entry_handles|close_evidence|gate_record")
    for name in ("oc_archive_cut.py", "oc_archive_daily.py"):
        hits = [line for line in (Path(__file__).parent / name).read_text("utf-8").splitlines() if pattern.search(line)]
        assert hits == [], (name, hits)


# ---------------------------------------------------------------------------------------------------------------
# Rule 2: the facts on a daemon without the verbs, and the shared socket reading
# ---------------------------------------------------------------------------------------------------------------

LIVE_NONE = {"readable": True, "sessions": [], "notes": []}


def test_read_facts_on_a_daemon_without_the_verbs_holds_the_program_with_the_reason():
    wf = FreezeDaemon(known=False)
    with patch.object(F, "live_sessions", side_effect=AssertionError("never read: the program is held")):
        bundle = asyncio.run(A.read_facts(wf, "[ap:PROGRM]", ROOT, [inventory_row(ROOT), inventory_row(node(1, "x #frozen"))]))
    assert bundle["unavailable"] == "the daemon has no node.freeze.status yet"
    assert [c[1] for c in wf.calls] == ["freeze.status"]
    plan = A.plan_cut(ROOT, [node(1, "x #frozen")], bundle, now=NOW)
    assert moved_ids(plan) == [] and "Unit N is not live" in plan["holds"][0]


def test_read_facts_verifies_every_candidate_on_a_daemon_with_the_verbs():
    rows = [inventory_row(r) for r in (ROOT, node(1, "⚡ done #frozen"), node(2, "inner #frozen", parent=uid(1)))]
    roots = [{"root": uid(1), "status": "frozen", "registered": True, "marked": True, "contested": False,
              "frozen_at": FROZEN_AT}]
    lines = [{"t": f"{d}T15:00:00Z", "verb": "node.edit", "kind": "edit", "outcome": "accepted", "target": uid(9),
              "ancestors": ["vault", ROOT_ID, uid(9)], "tags": []} for d in DAYS]
    wf = FreezeDaemon(roots=roots, lines=lines)
    with patch.object(F, "live_sessions", return_value=LIVE_NONE):
        bundle = asyncio.run(A.read_facts(wf, "[ap:PROGRM]", ROOT, rows))
    assert [c[1] for c in wf.calls] == ["freeze.status", "activity", "freeze.verify"]
    assert wf.calls[-1][2] == {"handles": [uid(1)]} and bundle["verified"] == {uid(1): "equal"}
    assert bundle["freeze"]["work"]["days"] == DAYS
    with patch.object(time, "time", return_value=NOW):
        plan = A.plan_cut(ROOT, rows, bundle, now=NOW)
    assert moved_ids(plan) == [uid(1)]


class Ancestors:
    def __init__(self, known):
        self.known, self.calls = known, []

    async def call(self, family, verb, params):
        self.calls.append(params["node_handle"])
        if params["node_handle"] in self.known:
            return json.dumps({"success": True, "rows": [{"id": "vault"}, {"id": self.known[params["node_handle"]]}]})
        return json.dumps({"success": False, "error": {"message": "did not resolve"}})


@pytest.mark.parametrize("socket", ["[ap:SOCK01]", "[ap:sock01]", "ap:SOCK01", "`[ap:SOCK01]`", uid(1)[:8], uid(1)])
def test_a_live_socket_resolves_to_its_node_in_every_recorded_form(socket):
    rows = [inventory_row(ROOT), inventory_row(node(1, "[ap:SOCK01] ⚡ QUICK · running"))]
    live = {"readable": True, "notes": [], "sessions": [{"id": "cc-1", "socket": socket, "live": True, "why": "turn running"}]}
    got = asyncio.run(F.live_sockets(Ancestors({}), live, rows))
    assert list(got["ids"]) == [uid(1)] and got["unresolved"] == []


def test_a_socket_outside_the_inventory_asks_the_daemon_and_one_resolving_nowhere_is_unclear():
    live = {"readable": True, "notes": [], "sessions": [
        {"id": "cc-1", "socket": "[ap:ELSEWH]", "live": True, "why": "turn running"},
        {"id": "cc-2", "socket": "[ap:GONE01]", "live": True, "why": "unclear"},
        {"id": "cc-3", "socket": "[ap:LANDED]", "live": False, "why": "landed, nothing pending"}]}
    wf = Ancestors({"[ap:ELSEWH]": "outside-node"})
    got = asyncio.run(F.live_sockets(wf, live, [inventory_row(ROOT)]))
    assert list(got["ids"]) == ["outside-node"] and wf.calls == ["[ap:ELSEWH]", "[ap:GONE01]"]
    assert [(u["session"], u["socket"]) for u in got["unresolved"]] == [("cc-2", "[ap:GONE01]")]
