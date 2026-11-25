"""Archiving now: suffixed Working notes, write-once closures, per-run keep overrides and the daily runner.

Pure planner checks plus a mocked Workflowy; never touches Workflowy or the live cut ledger.
"""
import asyncio
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import oc_archive_cut as A
import oc_archive_daily as D
from oc_archive_inventory import inventory_row
from oc_freeze import is_working_notes


def row(n, name, parent="root", ap=None, **kw):
    return {"uuid": f"{n:08x}-1111-2222-3333-444444444444", "parent_id": parent,
            "name": name, "ap_id": ap, "tags": [], "self_bytes": 10, "created_at": 1,
            "modified_at": 1, "note": "", **kw}


ROOT = {"uuid": "root", "ap_id": "[ap:ROOT]", "name": "[ap:ROOT] Program — long title"}
NAVIGATOR_DONE = ("SkyView: [ap:SKY]\nsession_role: NAVIGATOR\n\nWrite a concise account. Steer no / review_audit / "
                  "ask_human as your manual.\n\nFor the human → [ap:CHILD]\n\nresolved_dispatch: |\n  read all\n\n"
                  "Steer: no — nothing needs steering.")


def state(nodes=None, written="1970-01-01T00:01:40Z", **kw):
    keep = {"written": written, "nodes": nodes or []} if nodes is not None else None
    return {"active_scopes": [], "keep_writable": keep, **kw}


def ids(entries):
    return [e["row"]["uuid"] for e in entries]


class WorkingNotesFixture(unittest.TestCase):
    def test_canonical_and_suffixed_titles_match_near_misses_do_not(self):
        for name in ("📁 Working notes", "📁 Working notes · Sample Swarm", "[ap:ABCDEF] 📁 Working notes · x #prog-x"):
            self.assertTrue(is_working_notes(inventory_row(row(1, name)), "root"), name)
        for name in ("📁 Working notes2", "📁 Working notesX", "📁 Working notes ·", "Working notes", "📁 Working notes ·  "):
            self.assertFalse(is_working_notes(inventory_row(row(1, name)), "root"), name)
        self.assertFalse(is_working_notes(inventory_row(row(1, "📁 Working notes", parent="other")), "root"))

    def test_suffixed_working_notes_children_use_the_working_notes_lane(self):
        working = row(1, "📁 Working notes · Sample Swarm")
        socket = row(2, "⚡ QUICK · done", working["uuid"], note="## Result\ndone")
        plan = A.plan_cut(ROOT, [working, socket], {}, state([]))
        self.assertEqual(ids(plan["working"]), [socket["uuid"]])
        self.assertEqual(plan["program"], [])
        self.assertIn("placement_fixture", {e["row"]["uuid"]: e for e in plan["stays"]}[working["uuid"]]["reasons"])

    def test_two_working_notes_warn(self):
        plan = A.plan_cut(ROOT, [row(1, "📁 Working notes"), row(2, "📁 Working notes · old")], {}, state([]))
        self.assertTrue(any(w.startswith("working_notes_duplicate") for w in plan["warnings"]))


class WriteOnceClosures(unittest.TestCase):
    def setUp(self):
        self.working = row(1, "📁 Working notes")

    def plan(self, *rows, keep=None):
        return A.plan_cut(ROOT, [self.working, *rows], {}, state(keep if keep is not None else []))

    def test_steers_and_qas_close_by_their_tag_at_any_depth(self):
        steer = row(2, "📨 Steer · for the Manager #prog-steer--expand", self.working["uuid"], note="message")
        root_steer = row(3, "📨 Steer · root-level #prog-steer", note="message")
        holder = row(4, "living page", self.working["uuid"])
        deep_qa = row(5, "💬 Q&A · deep #prog-steer--expand", holder["uuid"], note="**Question:** q\n**Answer:** a")
        plan = self.plan(steer, root_steer, holder, deep_qa)
        self.assertEqual(ids(plan["working"]), [steer["uuid"], deep_qa["uuid"]])
        self.assertEqual(ids(plan["program"]), [root_steer["uuid"]])
        self.assertEqual(plan["closures"][steer["uuid"]]["kind"], "exchange_record")

    def test_title_only_and_near_miss_tags_do_not_close(self):
        rows = [row(2, "📨 Steer · no tag", self.working["uuid"]),
                row(3, "💬 Q&A · no tag", self.working["uuid"]),
                row(4, "x #prog-steering", self.working["uuid"]),
                row(5, "y #prog-steer-x", self.working["uuid"]),
                row(6, "z", self.working["uuid"], note="prog-steer in prose")]
        plan = self.plan(*rows)
        self.assertEqual(plan["working"], [])

    def test_declared_closed_tag_closes(self):
        page = row(2, "🗄️ ConductorState archive · v83 #prog-closed", self.working["uuid"], note="conductor_state_v83: {}")
        self.assertEqual(ids(self.plan(page)["working"]), [page["uuid"]])

    def test_missing_record_time_gives_no_closure_and_a_warning(self):
        steer = row(2, "📨 Steer #prog-steer--expand", self.working["uuid"], created_at=None, modified_at=None)
        plan = self.plan(steer)
        self.assertEqual(plan["working"], [])
        self.assertTrue(any(w.startswith("record_time_missing") for w in plan["warnings"]))

    def test_keeps_still_win_over_write_once_closures(self):
        steer = row(2, "📨 Steer #prog-steer--expand", self.working["uuid"], ap="[ap:STEER1]")
        plan = self.plan(steer, keep=["[ap:STEER1]"])
        self.assertEqual(plan["working"], [])
        flight = A.plan_cut(ROOT, [self.working, steer], {}, {**state([]), "in_flight": [{"socket": "[ap:STEER1]"}]})
        self.assertEqual(flight["working"], [])

    def test_finished_navigator_socket_closes_unfinished_does_not(self):
        done = row(2, "Navigator · U01 #prog-navigator--expand", self.working["uuid"], note=NAVIGATOR_DONE)
        child = row(3, "🧭 🗣️ For the human · Navigator · U01 #prog-human", done["uuid"], note="account")
        prompt_only = row(4, "Navigator · U02 #prog-navigator--expand", self.working["uuid"],
                          note="Write an account.\nSteer: no | review_audit | ask_human as your manual\nThen stop.")
        untagged = row(5, "Navigator · U03", self.working["uuid"], note=NAVIGATOR_DONE)
        plan = self.plan(done, child, prompt_only, untagged)
        self.assertEqual(ids(plan["working"]), [done["uuid"]])
        self.assertEqual(plan["closures"][done["uuid"]]["kind"], "navigator_account")
        self.assertEqual(plan["working"][0]["nodes"], 2)


class KeepOverrides(unittest.TestCase):
    def setUp(self):
        self.working = row(1, "📁 Working notes · P")
        self.done = row(2, "⚡ QUICK · done", self.working["uuid"], note="## Result\ndone")
        self.living = row(3, "Resource coordination", self.working["uuid"], note="still written")
        self.named = row(4, "⚡ QUICK · revised in place", self.working["uuid"], ap="[ap:NAMED1]", note="## Result\nv1")
        self.rows = [self.working, self.done, self.living, self.named]

    def test_a_keep_naming_the_whole_working_notes_holds_everything_and_warns(self):
        plan = A.plan_cut(ROOT, self.rows, {}, state([self.working["uuid"][:8], "[ap:NAMED1]"]))
        self.assertEqual(plan["working"], [])
        folder = [w for w in plan["warnings"] if w.startswith("keep_writable_names_folder")]
        self.assertEqual(len(folder), 1)
        self.assertIn("Working notes", folder[0])
        self.assertIn("--narrow-keep " + self.working["uuid"][:8], folder[0])

    def test_a_kept_dock_with_nothing_finished_beneath_it_does_not_warn(self):
        dock = row(5, "📁 Audit Dock", is_dock=True)
        plan = A.plan_cut(ROOT, [*self.rows, dock, row(6, "open finding", dock["uuid"])], {}, state([dock["uuid"][:8]]))
        self.assertFalse([w for w in plan["warnings"] if w.startswith("keep_writable_names_folder")])
        empty_working = A.plan_cut(ROOT, [self.working], {}, state([self.working["uuid"][:8]]))
        self.assertTrue([w for w in empty_working["warnings"] if w.startswith("keep_writable_names_folder")])

    def test_narrow_keep_judges_children_one_by_one_and_hard_keeps_still_win(self):
        handle = self.working["uuid"][:8]
        plan = A.plan_cut(ROOT, self.rows, {}, state([handle + " Working notes", "[ap:NAMED1]"]), narrow=[handle])
        self.assertEqual(ids(plan["working"]), [self.done["uuid"]])
        stays = {e["row"]["uuid"]: e for e in plan["stays"]}
        self.assertIn("keep_writable", stays[self.named["uuid"]]["reasons"])
        self.assertIn("keep_writable_narrowed", stays[self.working["uuid"]]["reasons"])
        self.assertEqual([o["override"] for o in plan["keep_overrides"]], ["--narrow-keep"])
        self.assertTrue(A.override_lines(plan)[0].startswith("KEEP OVERRIDE (--narrow-keep " + handle))

    def test_narrow_keep_refuses_a_handle_the_list_does_not_name(self):
        with self.assertRaisesRegex(ValueError, "does not name"):
            A.plan_cut(ROOT, self.rows, {}, state(["[ap:NAMED1]"]), narrow=[self.working["uuid"][:8]])
        with self.assertRaisesRegex(ValueError, "not a node of this program"):
            A.plan_cut(ROOT, self.rows, {}, state(["[ap:NAMED1]"]), narrow=["[ap:NOWHERE]"])

    def test_narrowing_the_root_exposes_its_finished_children(self):
        plan = A.plan_cut(ROOT, self.rows, {}, state(["[ap:ROOT] append records"]), narrow=["[ap:ROOT]"])
        self.assertEqual(ids(plan["working"]), [self.done["uuid"], self.named["uuid"]])

    def test_empty_keep_only_when_no_list_is_recorded(self):
        unlisted = A.plan_cut(ROOT, self.rows, {}, state(None))
        self.assertEqual(unlisted["working"], [])
        self.assertIsNone(unlisted["keep_source"])
        empty = A.plan_cut(ROOT, self.rows, {}, state(None), empty_keep=True)
        self.assertEqual(empty["keep_source"], "--empty-keep")
        self.assertEqual(ids(empty["working"]), [self.done["uuid"], self.named["uuid"]])
        malformed = A.plan_cut(ROOT, self.rows, {}, state(["[ap:NAMED1]"], written="after U07 · prose, no timestamp"), empty_keep=True)
        self.assertEqual(malformed["working"], [])
        self.assertTrue(any(w.startswith("empty_keep_refused: a recorded list") for w in malformed["warnings"]))
        unreadable = A.plan_cut(ROOT, self.rows, {}, None, empty_keep=True)
        self.assertEqual(unreadable["working"], [])
        self.assertTrue(any(w.startswith("empty_keep_refused: ConductorState unreadable") for w in unreadable["warnings"]))


class DailyRunner(unittest.TestCase):
    def test_plan_holds(self):
        clean = {"warnings": ["in_flight[0].target: X not found"], "keep_source": "live", "keep_overrides": []}
        self.assertEqual(D.plan_holds(clean), [])
        held = D.plan_holds({"warnings": ["conductor_state_missing_or_malformed", "keep_writable: [ap:X] not found (outside)"],
                             "keep_source": None, "keep_overrides": [{"override": "--empty-keep"}]})
        self.assertEqual(len(held), 4)
        history = D.plan_holds({"warnings": [], "keep_source": "abc:conductor_state_v9:keep_writable_7"})
        self.assertIn("keep list read from history", history[0])

    def test_a_keep_handle_outside_the_program_warns_every_other_unfound_one_holds(self):
        unfound = "keep_writable: {} not found (outside the inventory or a typo)"
        warnings = [unfound.format(h) for h in ("[ap:EXT1]", "[ap:IN1]", "[ap:ARC1]", "[ap:TYPO1]", "[ap:ERR1]")]
        plan = {"warnings": [*warnings, "keep_writable: [ap:TWO] ambiguous: a, b"], "keep_source": "live"}
        placed = {"[ap:EXT1]": {"where": "outside", "title": "Manager App"}, "[ap:IN1]": {"where": "inside", "title": "x"},
                  "[ap:ARC1]": {"where": "archived", "title": "y"}, "[ap:TYPO1]": {"where": "nowhere"},
                  "[ap:ERR1]": {"where": "unknown"}}
        holds = D.plan_holds(plan, placed)
        self.assertEqual(len(holds), 1)
        self.assertNotIn("EXT1", holds[0])
        for text in ("[ap:IN1] is under the program root", "[ap:ARC1] is only in an export archive",
                     "[ap:TYPO1] not found", "[ap:ERR1] not found", "[ap:TWO] ambiguous"):
            self.assertIn(text, holds[0])
        self.assertEqual(D.plan_holds({"warnings": warnings[:1], "keep_source": "live"}, placed), [])
        self.assertEqual(len(D.plan_holds({"warnings": warnings[:1], "keep_source": "live"})), 1)  # unplaced: held

    def test_place_unfound_keeps_asks_the_daemon_once_per_unfound_handle(self):
        wf = AncestorsWorkflowy()
        warnings = ["keep_writable: [ap:EXT1] not found (outside the inventory or a typo)",
                    "keep_writable: 3FAH7A not found (outside the inventory or a typo)",
                    "keep_writable: [ap:IN1] not found (outside the inventory or a typo)",
                    "keep_writable: [ap:ARC1] not found (outside the inventory or a typo)",
                    "keep_writable: [ap:TYPO1] not found (outside the inventory or a typo)",
                    "keep_writable: [ap:ERR1] not found (outside the inventory or a typo)",
                    "keep_writable: [ap:TWO] ambiguous: a, b", "fixture: [ap:FIX1] not found (outside the inventory or a typo)"]
        placed = asyncio.run(D.place_unfound_keeps(wf, ROOT, warnings + warnings[:1]))
        self.assertEqual({h: p["where"] for h, p in placed.items()},
                         {"[ap:EXT1]": "outside", "3FAH7A": "outside", "[ap:IN1]": "inside", "[ap:ARC1]": "archived",
                          "[ap:TYPO1]": "nowhere", "[ap:ERR1]": "unknown"})
        self.assertEqual([p["node_handle"] for _, _, p in wf.calls],
                         ["[ap:EXT1]", "[ap:3FAH7A]", "[ap:IN1]", "[ap:ARC1]", "[ap:TYPO1]", "[ap:ERR1]"])
        self.assertEqual(placed["[ap:EXT1]"]["title"], "🎙️ MANAGER APP — docs")
        self.assertEqual(D.daemon_handle("146c03a6"), "146c03a6")

    def test_one_program_cuts_past_an_outside_keep_and_prints_it(self):
        working = row(1, "📁 Working notes")
        done = row(2, "⚡ QUICK · done", working["uuid"], note="## Result\ndone")

        async def read_program(wf, program):
            return dict(ROOT), {"id": "parent"}, [working, done], {}, state(["[ap:EXT1]"])
        args = type("Args", (), {"min_mib": 0, "apply": False})()
        with patch.object(D.cut, "read_program", read_program):
            result = asyncio.run(D.one_program(AncestorsWorkflowy(), "[ap:ROOT]", args))
        self.assertEqual((result["outcome"], result["holds"]), ("would_cut", []))
        self.assertIn("⚠️ keep list names a node outside the program (never in the cut): [ap:EXT1] 🎙️ MANAGER APP",
                      D.line_for(result))
        with patch.object(D.cut, "read_program", read_program):
            typo = AncestorsWorkflowy(chains={})
            self.assertEqual(asyncio.run(D.one_program(typo, "[ap:ROOT]", args))["outcome"], "held")

    def test_archive_target_never_reuses_a_taken_file(self):
        library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library"
        (library / "workflowy").mkdir(parents=True)
        with patch.object(A.oc_history_settings, "load", return_value=type("S", (), {"library_dir": str(library)})()):
            name, _, local = A.archive_target(ROOT, 7)
            self.assertEqual(name, "Program · earlier record, cut at -007")
            local.write_text("{}")
            name2, _, local2 = A.archive_target(ROOT, 7)
            self.assertRegex(name2, r"cut at -007 · \d{4}-\d{2}-\d{2}$")
            self.assertNotEqual(local, local2)

    def test_archive_file_slug_is_capped_and_the_dock_count_wins(self):
        library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library"
        root = {**ROOT, "name": "[ap:ROOT] " + "very long program title " * 8 + "— tail"}
        with patch.object(A.oc_history_settings, "load", return_value=type("S", (), {"library_dir": str(library)})()):
            name, path, _ = A.archive_target(root, 7)
        self.assertTrue(name.startswith("very long program title"))
        self.assertLessEqual(len(path.name), 60 + len("-ROOT-earlier-record-007.json"))
        pending = D.pending_cuts([{"event": "cut", "dock": "d", "nodes": 3, "moved": 1, "bytes": 1, "working_lane": 0},
                                  {"event": "cut", "dock": "d", "nodes": 2, "moved": 1, "bytes": 1, "working_lane": 0,
                                   "dock_nodes": 9}])
        self.assertEqual(D.expected_nodes(pending[0]), 9)

    def test_pending_cuts_merge_per_dock_and_drop_archived(self):
        events = [{"event": "cut", "dock": "d1", "nodes": 3, "moved": 1, "bytes": 30, "working_lane": 0, "file": "f1"},
                  {"event": "cut", "dock": "d1", "nodes": 2, "moved": 1, "bytes": 20, "working_lane": 1, "file": "f1"},
                  {"event": "cut", "dock": "d2", "nodes": 1, "moved": 1, "bytes": 10, "working_lane": 0, "file": "f2"},
                  {"event": "deleted", "dock": "d2"}]
        pending = D.pending_cuts(events)
        self.assertEqual([(p["dock"], p["nodes"], p["working_lane"]) for p in pending], [("d1", 5, 1)])


class FakeWorkflowy:
    def __init__(self, export_count, refresh_ok=True):
        self.calls, self.export_count, self.refresh_ok = [], export_count, refresh_ok

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        if verb == "cache.refresh":
            return json.dumps({"success": self.refresh_ok, **({} if self.refresh_ok else {"error": "boom"})})
        if verb == "export":
            return json.dumps({"success": True, "verified": True, "node_count": self.export_count, "bytes_written": 99})
        if verb == "delete":
            return json.dumps({"success": True})
        if verb == "archives.list":
            return "📦 Archive folder\nprog-ROOT-earlier-record-003.json · dormant · dormant · name: x"
        raise AssertionError(verb)


def chain(*names):
    rows = [{"id": "wf-root", "name": "Workflowy Root", "title": "Workflowy Root", "parent_id": None}]
    for n, name in enumerate(names):
        rows.append({"id": name if name == "root" else f"n{n}", "name": name, "title": name, "parent_id": rows[-1]["id"]})
    return rows


EXTERNAL = chain("Runbook", "[ap:EXT1] 🎙️ MANAGER APP — docs #wfy-ns--fav")


class AncestorsWorkflowy:
    """node.ancestors only: a live chain, an archived answer, an unresolved handle or another failure."""
    def __init__(self, chains=None):
        self.calls = []
        self.chains = chains if chains is not None else {"[ap:EXT1]": EXTERNAL, "[ap:3FAH7A]": EXTERNAL,
                                                         "[ap:IN1]": chain("Program", "root", "lost page")}

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        assert verb == "ancestors", verb
        handle = params["node_handle"]
        if handle in self.chains:
            return json.dumps({"success": True, "rows": self.chains[handle]})
        if handle == "[ap:ARC1]":
            return json.dumps({"success": True, "rows": EXTERNAL, "archive_warning": "⚠️ ARCHIVED NODE", "archived": [{}]})
        if handle == "[ap:ERR1]":
            return json.dumps({"success": False, "error": {"message": "handle is ambiguous"}})
        return json.dumps({"success": False, "error": {"message": f"handle '{handle}' did not resolve to a Workflowy node"}})


class ExportStep(unittest.TestCase):
    def setUp(self):
        self.library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library"
        (self.library / "workflowy").mkdir(parents=True)
        self.settings = patch.object(A.oc_history_settings, "load",
                                     return_value=type("S", (), {"library_dir": str(self.library)})())
        self.settings.start()
        self.addCleanup(self.settings.stop)
        A.ledger_append({"event": "cut", "dock": "dock-1", "dock_ap": "[ap:DOCK1]", "program": "[ap:ROOT]",
                         "name": "Program · earlier record, cut at -003", "nodes": 4, "moved": 2, "bytes": 40,
                         "working_lane": 1, "file": "E:\\lib\\workflowy\\prog-ROOT-earlier-record-003.json"})

    def run_step(self, wf, apply=True):
        return asyncio.run(D.export_pending(wf, apply))

    def test_dry_run_lists_pending_and_calls_nothing(self):
        wf = FakeWorkflowy(6)
        rows, _ = self.run_step(wf, apply=False)
        self.assertEqual([r["outcome"] for r in rows], ["pending"])
        self.assertEqual(wf.calls, [])

    def test_one_refresh_export_verified_count_then_delete(self):
        wf = FakeWorkflowy(6)  # Dock + 4 moved nodes + the Working-notes · earlier node
        rows, states = self.run_step(wf)
        self.assertEqual([v for _, v, _ in wf.calls], ["cache.refresh", "export", "delete", "archives.list"])
        self.assertEqual(rows[0]["outcome"], "archived")
        self.assertEqual(rows[0]["state"], "dormant")
        self.assertEqual(D.pending_cuts(A.ledger_read()), [])
        self.assertEqual(self.run_step(FakeWorkflowy(6))[0], [])  # nothing pending: no refresh at all

    def test_short_export_is_held_and_its_file_removed(self):
        target = self.library / "workflowy" / "prog-ROOT-earlier-record-003.json"
        wf = FakeWorkflowy(3)
        original = wf.call

        async def call(family, verb, params=None):
            if verb == "export":
                target.write_text("{}")
            return await original(family, verb, params)
        wf.call = call
        rows, _ = self.run_step(wf)
        self.assertEqual(rows[0]["outcome"], "held")
        self.assertNotIn("delete", [v for _, v, _ in wf.calls])
        self.assertFalse(target.exists())
        self.assertEqual(len(D.pending_cuts(A.ledger_read())), 1)

    def test_a_failed_refresh_stops_the_step(self):
        wf = FakeWorkflowy(6, refresh_ok=False)
        rows, _ = self.run_step(wf)
        self.assertEqual(rows[0]["outcome"], "refresh_failed")
        self.assertEqual([v for _, v, _ in wf.calls], ["cache.refresh"])

    def test_an_existing_file_is_never_overwritten(self):
        (self.library / "workflowy" / "prog-ROOT-earlier-record-003.json").write_text("{}")
        wf = FakeWorkflowy(6)
        rows, _ = self.run_step(wf)
        self.assertEqual(rows[0]["outcome"], "held")
        self.assertNotIn("export", [v for _, v, _ in wf.calls])


if __name__ == "__main__":
    unittest.main()
