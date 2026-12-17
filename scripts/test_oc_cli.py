#!/usr/bin/env python3
"""Offline checks for the Manager CLI's pure composition helpers (no server, no Workflowy, no network).

    python scripts/test_oc_cli.py -v

Covers the parts of oc_launch / oc_steer / oc_preflight / oc_common / oc_peek that decide bytes without I/O:
registry-block location and row composition, the fixed ignition sentence, the relay prefix/suffix,
tab-mode inference from a Workflowy URL, model-spec parsing, the program short name, the shared
estates/attachments entry grammar ([ap:NQEQ1Y]), and grep marking.
The live paths (--dry-run against the server, real runs) are exercised by hand and shown in the RESULT.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_common  # noqa: E402
import oc_launch  # noqa: E402
import oc_peek  # noqa: E402
import oc_preflight  # noqa: E402
import oc_steer  # noqa: E402

ROOT_NOTE = """# 🧰 PROGRAM: Example

Prose above.

```yaml
program_interface:
  schema_version: 1
  seeded_by: "c126aa0b"
  seed:
    state: accepted
    stage_configuration: {handle: "[ap:AGWJPZ]", revision: 1}
  seal: null
  sessions:
    - number: 1
      opencode_session_id: "ses_aaa"   # created + title verified
      entry_action: seeded
      human_present: false
      authority: "[ap:BECYMO]"
      state: running
      report: null
      briefs: ["[ap:SBDNUT]"]
```

Prose below mentioning sessions: nothing.
"""

EMPTY_NOTE = """```yaml
program_interface:
  schema_version: 1
  sessions: []
  seal: null
```
"""


class Ignition(unittest.TestCase):
    def test_seeded_one_brief(self):
        s = oc_launch.compose_ignition("[ap:PROG]", False, 1, False, ["[ap:X]"])
        self.assertEqual(s, "You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. "
                            "Seeded program at [ap:PROG]. Registry session number 001. human_present: false. Brief: [ap:X].")

    def test_resume_two_briefs_human_present(self):
        s = oc_launch.compose_ignition("[ap:PROG]", True, 12, True, ["[ap:X]", "[ap:Y]"])
        self.assertIn("Resuming from [ap:PROG]. Registry session number 012. human_present: true. Briefs: [ap:X], [ap:Y].", s)

    def test_no_brief_omits_sentence(self):
        s = oc_launch.compose_ignition("[ap:PROG]", False, 3, False, [])
        self.assertTrue(s.endswith("human_present: false."))

class Steer(unittest.TestCase):
    def test_single_line(self):
        self.assertEqual(oc_steer.compose("Do X.", True, "028"), "Dan rules: Do X. (relayed by Manager-Session-028)")

    def test_multi_line_puts_suffix_on_own_line(self):
        s = oc_steer.compose("a\nb", False, "029")
        self.assertTrue(s.startswith("Dan writes: a\nb"))
        self.assertTrue(s.endswith("\n\n(relayed by Manager-Session-029)"))


class Preflight(unittest.TestCase):
    def test_infer_mode(self):
        self.assertEqual(oc_preflight.infer_mode("https://workflowy.com/#?q=%23nexus"), "modal")
        self.assertEqual(oc_preflight.infer_mode("https://workflowy.com/#/ad9b881285e2"), "live")
        self.assertEqual(oc_preflight.infer_mode("https://workflowy.com/#/f0926ff8444e?q=%23x"), "live")
        self.assertEqual(oc_preflight.infer_mode("https://workflowy.com/"), "?")
        self.assertEqual(oc_preflight.infer_mode(""), "?")

    def test_parse_expected_tabs(self):
        self.assertEqual(oc_preflight.parse_expected_tabs(["Load GLIMPSE:modal", "X:live"]),
                         [("Load GLIMPSE", "modal"), ("X", "live")])

    def test_standing_tabs_nested(self):
        note = "```yaml\nStageConfiguration:\n  standing_tabs:\n    - {alias: \"A\", mode: modal, roles: [all]}\n    - {alias: \"B\", mode: live}\n```"
        self.assertEqual(oc_preflight.standing_tabs_from_note(note), [("A", "modal"), ("B", "live")])

    def test_conductor_clauses_from_note(self):
        note = ("```yaml\nstage_configuration:\n  required_conductor_worker_clauses:\n"
                "    - {handle: \"[ap:H7FOFB]\", note: \"permanent\"}\n    - \"[ap:ABC123]\"\n    - [ap:DEF456]\n```")
        self.assertEqual(oc_preflight.conductor_clauses_from_note(note), ["[ap:H7FOFB]", "[ap:ABC123]", "[ap:DEF456]"])
        absent = "```yaml\nstage_configuration:\n  standing_worker_clauses: []\n```"
        self.assertIsNone(oc_preflight.conductor_clauses_from_note(absent))
        empty = "```yaml\nstage_configuration:\n  required_conductor_worker_clauses: null\n```"
        self.assertEqual(oc_preflight.conductor_clauses_from_note(empty), [])
        with self.assertRaises(ValueError):
            oc_preflight.conductor_clauses_from_note("```yaml\nrequired_conductor_worker_clauses: [\n```")

    def test_seats_from_note(self):
        U = oc_preflight.HELPERS_UNSET
        # the earlier one-clause form (before Manager-Session-095): a one-entry list with a GLOBAL helpers block
        note = ("```yaml\nstage_configuration:\n  seats:\n    seat_clause: \"[ap:1ZGEO8]\"\n"
                "    helpers: {agent: ds41-flash, worker_clauses: [\"[ap:FQBBE9]\", {handle: \"[ap:GLAT7W]\", load: before}]}\n```")
        self.assertEqual(oc_preflight.seats_from_note(note),
                         {"form": "single",
                          "helpers": {"agent": "ds41-flash", "variant": "", "worker_clauses": ["[ap:FQBBE9]", "[ap:GLAT7W]"]},
                          "seat_clauses": [{"handle": "[ap:1ZGEO8]", "note": "", "helpers": U}]})
        none_helpers = "```yaml\nstage_configuration:\n  seats:\n    seat_clause: [ap:1ZGEO8]\n    helpers: none\n```"
        self.assertEqual(oc_preflight.seats_from_note(none_helpers),
                         {"form": "single", "helpers": None,
                          "seat_clauses": [{"handle": "[ap:1ZGEO8]", "note": "", "helpers": U}]})
        no_helpers = "```yaml\nseats:\n  seat_clause: \"[ap:1ZGEO8]\"\n```"
        self.assertEqual(oc_preflight.seats_from_note(no_helpers)["helpers"], U)   # ABSENT, not `none`
        absent = "```yaml\nstage_configuration:\n  standing_worker_clauses: []  # lead seats: none\n```"
        self.assertIsNone(oc_preflight.seats_from_note(absent))
        empty = "```yaml\nstage_configuration:\n  seats: null\n```"
        self.assertEqual(oc_preflight.seats_from_note(empty), {})
        with self.assertRaises(ValueError):
            oc_preflight.seats_from_note("```yaml\nstage_configuration:\n  seats:\n    seat_clause: x\n    helpers: 3\n```")
        with self.assertRaises(ValueError):
            oc_preflight.seats_from_note("```yaml\nseats: [\n```")

    def test_seats_list_form(self):
        # Manager-Session-095 ([ap:A1KZVR]): one entry per kind of lead seat, each with its own helpers, plus a global block
        U = oc_preflight.HELPERS_UNSET
        note = ("```yaml\nstage_configuration:\n  seats:\n    seat_clauses:\n"
                "      - {handle: \"[ap:TQPZKC]\", note: \"the PRISM\", helpers: {agent: ds41-flash, variant: high, worker_clauses: [\"[ap:FQBBE9]\"]}}\n"
                "      - {handle: [ap:1ZGEO8], note: \"the planners\", helpers: none}\n"
                "      - \"[ap:ABC123]\"\n"
                "    helpers: {agent: glm53-flashx, worker_clauses: [{handle: \"[ap:FQBBE9]\", load: before}]}\n```")
        cfg = oc_preflight.seats_from_note(note)
        self.assertEqual(cfg["form"], "list")
        self.assertEqual([e["handle"] for e in cfg["seat_clauses"]], ["[ap:TQPZKC]", "[ap:1ZGEO8]", "[ap:ABC123]"])
        self.assertEqual([e["note"] for e in cfg["seat_clauses"]], ["the PRISM", "the planners", ""])
        own, none, unset = (e["helpers"] for e in cfg["seat_clauses"])
        self.assertEqual(own, {"agent": "ds41-flash", "variant": "high", "worker_clauses": ["[ap:FQBBE9]"]})
        self.assertIsNone(none)
        self.assertEqual(unset, U)
        glob = cfg["helpers"]
        self.assertEqual(glob, {"agent": "glm53-flashx", "variant": "", "worker_clauses": ["[ap:FQBBE9]"]})
        # each seat's default helpers: its own block (`none` included) wins, else the global block, else unset
        self.assertEqual(oc_preflight.seat_helpers(cfg["seat_clauses"][0], glob)["agent"], "ds41-flash")
        self.assertIsNone(oc_preflight.seat_helpers(cfg["seat_clauses"][1], glob))
        self.assertEqual(oc_preflight.seat_helpers(cfg["seat_clauses"][2], glob), glob)
        self.assertEqual(oc_preflight.seat_helpers(cfg["seat_clauses"][2], U), U)
        only_global = oc_preflight.seats_from_note("```yaml\nseats:\n  helpers: none\n```")
        self.assertEqual(only_global, {"form": "list", "seat_clauses": [], "helpers": None})

    def test_seats_loud_on_bad_shapes(self):
        bad = [
            "seats:\n  seat_clauses:\n    - {handle: \"[ap:X]\", load: before}",                                # unknown entry key
            "seats:\n  seat_clauses:\n    - {handle: \"[ap:X]\", helpers: {agent: a, worker_clauses: [], note: x}}",  # unknown helpers key
            "seats:\n  seat_clause: \"[ap:X]\"\n  seat_clauses: [\"[ap:Y]\"]",                                   # both forms
            "seats:\n  seat_clauses: {handle: \"[ap:X]\"}",                                                     # not a list
            "seats:\n  seat_clauses: [\"[ap:X]\"]\n  roles: [all]",                                              # unknown seats key
            "seats:\n  seat_clauses:\n    - 3",                                                                # not an entry
            "seats:\n  seat_clauses:\n    - {handle: \"[ap:X]\", helpers: lots}",                              # helpers not none/block
        ]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(ValueError):
                oc_preflight.seats_from_note(f"```yaml\n{body}\n```")

    def _run_check_seats(self, cfg: dict) -> tuple[int, str]:
        async def fake_resolve(wf, h):
            return h != "[ap:BADBAD]", "title"
        out, r = io.StringIO(), oc_preflight.Report()
        with patch.object(oc_preflight, "resolve_handle", fake_resolve), \
                patch.object(oc_preflight, "agent_file_variant", lambda agent: (True, "high")), \
                contextlib.redirect_stdout(out):
            asyncio.run(oc_preflight.check_seats(None, r, cfg))
        return r.fail, out.getvalue()

    def test_check_seats_list(self):
        note = ("```yaml\nseats:\n  seat_clauses:\n"
                "    - {handle: \"[ap:TQPZKC]\", note: \"the PRISM\", helpers: {agent: ds41-flash, variant: high, worker_clauses: [\"[ap:FQBBE9]\"]}}\n"
                "    - {handle: \"[ap:1ZGEO8]\", note: \"the planners\", helpers: none}\n"
                "    - {handle: \"[ap:BADBAD]\"}\n```")
        fail, text = self._run_check_seats(oc_preflight.seats_from_note(note))
        self.assertEqual(fail, 1, text)                                  # only the clause that does not resolve
        self.assertIn("seats lists 3 seat clauses", text)                # the Brief must route them: a note
        self.assertIn("seats.seat_clauses[2].helpers — none", text)
        self.assertIn("seats.seat_clauses[3] helpers not settled", text)  # a note, never a ❌
        self.assertIn("❌ seats.seat_clauses[3] [ap:BADBAD] resolves", text)
        fail, text = self._run_check_seats(oc_preflight.seats_from_note("```yaml\nseats:\n  helpers: none\n```"))
        self.assertEqual(fail, 1)                                        # declared, but no seat clause listed
        self.assertIn("❌ seats.seat_clauses given", text)

    def test_selection_from_note(self):
        note = "```yaml\nstage_configuration:\n  prompt_author: [spec_author, implementer]\n```"
        self.assertEqual(oc_preflight.selection_from_note(note, "prompt_author"), ["spec_author", "implementer"])
        self.assertEqual(oc_preflight.selection_from_note("```yaml\nprompt_author: []\n```", "prompt_author"), [])
        self.assertEqual(oc_preflight.selection_from_note("```yaml\nprompt_author:\n```", "prompt_author"), [])
        self.assertIsNone(oc_preflight.selection_from_note("```yaml\ncast: []\n```", "prompt_author"))

    def _shape_notes(self, briefs, prompt_author, cast_rows, sc_read=True) -> tuple[int, str]:
        out, r = io.StringIO(), oc_preflight.Report()
        with contextlib.redirect_stdout(out):
            oc_preflight.shape_notes(r, briefs, prompt_author, cast_rows, sc_read)
        return r.fail, out.getvalue()

    def test_shape_notes(self):
        analyst = [{"role": "test_analyst", "agent": "quick-ds41-flash", "model": "", "variant": "max"}]
        fail, text = self._shape_notes(["Run three designers."], [], [])
        self.assertEqual(fail, 0)                                         # notes only, never a ❌
        self.assertIn("no Brief cites the Universal Brief Template", text)
        self.assertIn("prompt_author empty", text)
        self.assertIn("no test_analyst cast row", text)
        fail, text = self._shape_notes(["[ap:CDRDBM]\n- Implementers: three"], [], [])
        self.assertEqual(fail, 0)                                         # a plain spine: the Conductor completes it
        self.assertIn("the Conductor supplies prompt authors", text)
        self.assertNotIn("planner", text)                                 # no planner line is asked for
        brief = ("Brief Template [ap:CDRDBM] (Universal Brief Template).\n\nPieces (Universal Brief Template):\n"
                 "- Prompt author: none (one-line fix; the Conductor writes the prompt)\n"
                 "- **Test analyst**: off (one implementer)\n")
        fail, text = self._shape_notes([brief], [], [])
        self.assertEqual(text, "")                                        # every piece left out is explained
        for line in ("- Spine planner: first", "- **Spine planner:** check", "- Support planner: check"):
            fail, text = self._shape_notes([f"[ap:CDRDBM]\n{line}"], None, [])
            self.assertEqual(text, "", line)                              # the planner's DECISION sets them later
        fail, text = self._shape_notes(["[ap:CDRDBM]"], ["implementer"], analyst)
        self.assertEqual(text, "")
        fail, text = self._shape_notes(["no template here"], [], [], sc_read=False)
        self.assertIn("no Brief cites", text)
        self.assertNotIn("prompt_author", text)                           # no StageConfiguration read: no selection notes

    def test_check_seats_earlier_form(self):
        fail, text = self._run_check_seats(oc_preflight.seats_from_note("```yaml\nseats:\n  seat_clause: [ap:1ZGEO8]\n```"))
        self.assertEqual(fail, 0, text)
        self.assertIn("earlier one-clause form", text)
        self.assertIn("seats.helpers not given", text)
        note = ("```yaml\nseats:\n  seat_clause: \"[ap:1ZGEO8]\"\n"
                "  helpers: {agent: ds41-flash, variant: high, worker_clauses: [\"[ap:FQBBE9]\"]}\n```")
        fail, text = self._run_check_seats(oc_preflight.seats_from_note(note))
        self.assertEqual(fail, 0, text)
        self.assertIn("seats.helpers worker clause [ap:FQBBE9] resolves", text)

    def test_missing_permanent_clauses(self):
        self.assertEqual(oc_preflight.missing_permanent_clauses(["[ap:ABC123]", "[ap:H7FOFB]"]), [])
        self.assertEqual(oc_preflight.missing_permanent_clauses([]), ["[ap:H7FOFB]"])
        self.assertEqual(oc_preflight.missing_permanent_clauses(["[ap:ABC123]", ""]), ["[ap:H7FOFB]"])

    # ---- the shared entry grammar ([ap:NQEQ1Y]): estates and attachments, one parser, one rule set

    def test_estate_entry_forms(self):
        # one test per form of the grammar, estates field: the parcel keeps its keys, the settings never leak into it
        def f(e):
            return oc_preflight.split_view_entry(e, "standing_estates")

        v = f("CARTOGRAPHER DOCS")
        self.assertEqual((v["kind"], v["parcel"], v["display"]), ("estate", "CARTOGRAPHER DOCS", "CARTOGRAPHER DOCS"))
        self.assertEqual(f("[ap:AB12CD34]")["parcel"], "[ap:AB12CD34]")
        v = f({"handle": "[ap:X]", "note": "n", "read": "required", "view": "headings_only", "load": "before"})
        self.assertEqual((v["kind"], v["parcel"]), ("estate", "[ap:X]"))
        self.assertEqual(v["settings"], {"note": "n", "read": "required", "view": "headings_only", "load": "before"})
        self.assertEqual(f({"group": "Onboarding", "note": "the crew"})["parcel"], {"group": "Onboarding"})
        v = f({"dock": "[ap:D]", "descend": True, "view": "headings_only"})
        self.assertEqual(v["parcel"], {"dock": "[ap:D]", "descend": True})   # descend is parcel-side ({dock} form)
        self.assertEqual(v["settings"], {"view": "headings_only"})
        self.assertEqual(f({"node": "[ap:N]"})["parcel"], {"node": "[ap:N]"})
        self.assertEqual(f({"subtree": "3f3754e2"})["parcel"], {"subtree": "3f3754e2"})
        v = f({"tags": ["x"], "root": "7834ca3d", "entries": ["A"]})
        self.assertEqual((v["parcel"], v["entries"]), ({"tags": ["x"], "root": "7834ca3d"}, ["A"]))
        self.assertEqual(f({"symbols": ["fn_a"], "root": "[ap:R]"})["parcel"], {"symbols": ["fn_a"], "root": "[ap:R]"})
        v = f({"ref": "[ap:D]", "kind": "dock"})
        self.assertEqual((v["kind"], v["parcel"], v["display"]), ("dock", {"ref": "[ap:D]", "kind": "dock"}, "[ap:D]"))
        v = f({"ref": "[ap:N]", "kind": "node", "how": "subtree"})
        self.assertEqual(v["parcel"], {"ref": "[ap:N]", "kind": "node"})   # `how` is a setting, never part of the parcel
        self.assertEqual(v["settings"], {"how": "subtree"})
        self.assertEqual(f(["[ap:X]"])["parcel"], "[ap:X]")   # an unquoted [ap:X] parses as a one-item list

    def test_estate_entry_loud(self):
        # unknown keys and attachment-only kinds are loud in the estates field, never stripped or forwarded
        with self.assertRaisesRegex(ValueError, "banana"):
            oc_preflight.estate_entry({"group": "X", "banana": 1})
        with self.assertRaisesRegex(ValueError, "attachments only"):
            oc_preflight.estate_entry({"ref": "E:\\dir\\f.md", "kind": "file"})
        with self.assertRaisesRegex(ValueError, "attachments only"):
            oc_preflight.estate_entry({"ref": "https://example.com/x", "kind": "uri"})
        with self.assertRaisesRegex(ValueError, "needs `kind`"):
            oc_preflight.estate_entry({"ref": "[ap:X]"})
        with self.assertRaisesRegex(ValueError, "no parcel"):
            oc_preflight.estate_entry({"read": "required", "note": "n"})
        with self.assertRaisesRegex(ValueError, "empty"):
            oc_preflight.estate_entry("   ")
        self.assertIsNone(oc_preflight.estate_entry(3))
        # standing_estates_from_note reports a bad entry instead of skipping it
        ests = oc_preflight.standing_estates_from_note(
            "```yaml\nstanding_estates:\n  - \"CARTOGRAPHER DOCS\"\n  - {group: X, banana: 1}\n```")
        self.assertEqual([e["handle"] for e in ests], ["CARTOGRAPHER DOCS", None])
        self.assertIn("banana", ests[1]["error"])

    def test_attachment_entry_forms(self):
        def f(e):
            return oc_preflight.attachment_entry(e)

        v = f("CARTOGRAPHER DOCS")   # a bare slice-group name: tried as an estate, then as a file
        self.assertEqual((v["kind"], v["parcel"], v["ref"]),
                         ("estate_or_file", "CARTOGRAPHER DOCS", "CARTOGRAPHER DOCS"))
        self.assertEqual(f("[ap:AB12CD34]")["kind"], "node")
        self.assertEqual(f("0cc8c557")["kind"], "node")
        self.assertEqual(f("https://example.com/x.md")["kind"], "uri")
        self.assertEqual(f("E:\\dir\\f.md")["kind"], "estate_or_file")
        self.assertEqual(f("/mnt/e/dir/f.md")["kind"], "estate_or_file")
        v = f({"node": "[ap:N]", "note": "the RECON"})
        self.assertEqual((v["kind"], v["parcel"]), ("estate", {"node": "[ap:N]"}))
        self.assertEqual(v["settings"], {"note": "the RECON"})
        self.assertEqual(f({"subtree": "3f3754e2"})["kind"], "estate")
        self.assertEqual(f({"tags": ["x"], "root": "7834ca3d"})["kind"], "estate")
        self.assertEqual(f({"symbols": ["fn"], "root": "[ap:R]"})["kind"], "estate")
        v = f({"dock": "[ap:D]", "descend": True})
        self.assertEqual((v["kind"], v["parcel"]), ("estate", {"dock": "[ap:D]", "descend": True}))
        self.assertEqual(f({"handle": "[ap:X]"})["parcel"], "[ap:X]")
        self.assertEqual(f({"ref": "E:\\dir\\f.md", "kind": "file"})["kind"], "file")
        self.assertEqual(f({"ref": "https://x", "kind": "uri"})["kind"], "uri")
        v = f({"ref": "[ap:D]", "kind": "dock", "descend": True})
        self.assertEqual((v["kind"], v["ref"], v["descend"]), ("dock", "[ap:D]", True))
        self.assertEqual(f({"ref": "slices", "kind": "slice_group"})["kind"], "slice_group")
        self.assertEqual(f({"ref": "CARTOGRAPHER DOCS"})["kind"], "estate_or_file")   # {ref} without kind: inferred
        self.assertEqual(f(["[ap:X]"])["kind"], "node")
        with self.assertRaisesRegex(ValueError, "banana"):
            f({"node": "[ap:N]", "banana": 1})

    def test_attachments_from_note_keeps_strings(self):
        note = ("```yaml\nstanding_attachments:\n"
                "  - \"CARTOGRAPHER DOCS\"\n"
                "  - {node: \"[ap:N]\", note: the RECON, read: required}\n"
                "  - {ref: \"[ap:D]\", kind: dock}\n"
                "  - {banana: 1}\n"
                "  - \"https://example.com/x.md\"\n```")
        ats = oc_preflight.attachments_from_note(note)
        self.assertEqual([a["kind"] for a in ats], ["estate_or_file", "estate", "dock", None, "uri"])
        self.assertEqual(ats[1]["parcel"], {"node": "[ap:N]"})
        self.assertEqual(ats[1]["settings"], {"note": "the RECON", "read": "required"})
        self.assertIn("banana", ats[3]["error"])
        self.assertIsNone(oc_preflight.attachments_from_note("```yaml\nstanding_tabs: []\n```"))
        self.assertEqual(oc_preflight.attachments_from_note("```yaml\nstanding_attachments: null\n```"), [])
        with self.assertRaises(ValueError):
            oc_preflight.attachments_from_note("```yaml\nstanding_attachments: [\n```")

    def test_infer_and_parse_attachment_arg(self):
        self.assertEqual(oc_preflight.infer_kind("[ap:AB12CD34]"), "node")
        self.assertEqual(oc_preflight.infer_kind("0cc8c557"), "node")
        self.assertEqual(oc_preflight.infer_kind("https://example.com/x.md"), "uri")
        self.assertEqual(oc_preflight.infer_kind("E:\\dir\\f.md"), "estate_or_file")
        self.assertEqual(oc_preflight.infer_kind("docs/x.md"), "estate_or_file")
        self.assertEqual(oc_preflight.parse_attachment_arg("node:[ap:X]"), {"ref": "[ap:X]", "kind": "node"})
        self.assertEqual(oc_preflight.parse_attachment_arg("file:E:\\dir\\f.md"),
                         {"ref": "E:\\dir\\f.md", "kind": "file"})
        self.assertEqual(oc_preflight.parse_attachment_arg("https://example.com/x.md"), "https://example.com/x.md")
        self.assertEqual(oc_preflight.parse_attachment_arg('{"node": "[ap:N]"}'), {"node": "[ap:N]"})

    def test_check_attachment_estate_and_fallback(self):
        captured = {}

        def run(a: dict, estate_ok: bool) -> tuple[str, str]:
            async def fake_estate(wf, handle, entries, display=None, error=None):
                captured["args"] = (handle, entries, display)
                return estate_ok, "RENDERS" if estate_ok else "refused: No slice group matched"

            with patch.object(oc_preflight, "check_estate", fake_estate):
                return asyncio.run(oc_preflight.check_attachment(None, a))

        # a parcel attachment is validated exactly as an estate: the same call, entries included
        verdict, detail = run(oc_preflight.attachment_entry({"node": "[ap:N]", "entries": ["A"]}), True)
        self.assertEqual((verdict, detail), ("ok", "RENDERS"))
        self.assertEqual(captured["args"], ({"node": "[ap:N]"}, ["A"], '{"node":"[ap:N]"}'))
        # a bare group name that renders as an estate → ok
        self.assertEqual(run(oc_preflight.attachment_entry("CARTOGRAPHER DOCS"), True)[0], "ok")
        # the estate call cannot match it → the bare-string fallback: a relative path fails the file check offline
        verdict, detail = run(oc_preflight.attachment_entry("docs/relative/x.md"), False)
        self.assertEqual((verdict, "not an absolute path" in detail), ("bad", True))
        # …and an existing absolute file passes it
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".md", delete=False) as t:
            tmp_path = t.name
        try:
            verdict, detail = run(oc_preflight.attachment_entry(tmp_path), False)
            self.assertEqual((verdict, detail.startswith("exists")), ("ok", True))
        finally:
            Path(tmp_path).unlink()
        # a grammar error marker is loud, never skipped
        verdict, detail = run({"kind": None, "ref": None, "parcel": None, "descend": False, "entries": None,
                               "settings": {}, "display": "junk", "error": "unknown key(s) banana"}, False)
        self.assertEqual((verdict, detail), ("bad", "unknown key(s) banana"))
        # a uri attachment is never fetched — a · line, not a ✅
        verdict, detail = asyncio.run(
            oc_preflight.check_attachment(None, oc_preflight.attachment_entry({"ref": "https://x", "kind": "uri"})))
        self.assertEqual((verdict, detail.startswith("not fetched")), ("note", True))


class Common(unittest.TestCase):
    def test_parse_model_first_slash(self):
        self.assertEqual(oc_common.parse_model("openrouter/deepseek/deepseek-v4.1-flash"), ("openrouter", "deepseek/deepseek-v4.1-flash"))
        self.assertEqual(oc_common.parse_model("anthropic/claude-fable-5-1"), ("anthropic", "claude-fable-5-1"))
        self.assertEqual(oc_common.parse_model("anthropic/claude-fable-5-2"), ("anthropic", "claude-fable-5-2"))
        with self.assertRaises(SystemExit):
            oc_common.parse_model("nomodel")

    def test_program_short_name(self):
        line = "[name: not editable] [ap:Y3DWY2] 🧰 PROGRAM: Manager CLI (boom functionality enhancements) — oc_steer · oc_launch #wfy-ns--local #prog-root"
        self.assertEqual(oc_common.program_short_name(line, "[ap:Y3DWY2]"), "Manager CLI (boom functionality enhancements)")
        self.assertEqual(oc_common.program_short_name("", "[ap:ZZZ]"), "ZZZ")

    def test_program_short_name_keeps_complete_long_label(self):
        label = "PROGRAM · Millions of events: keep the Claude host and the Manager App fast as the stores grow"
        self.assertGreater(len(label), 60)
        line = f"[name: not editable] [ap:5CKYAT] 📦 {label} #prog-root #wfy-ns--local"
        self.assertEqual(oc_common.program_short_name(line, "[ap:5CKYAT]"), label)
        # Cleanup still applies before the natural boundary, not an arbitrary word/character budget.
        long_name = "Keep every meaningful word in this long program label, including its final café"
        for dash in ("—", "–", "-", "--"):
            with self.subTest(dash=dash):
                line = f"[ap:NAME01] 🧰 PROGRAM: {long_name} {dash} implementation details #prog-root"
                self.assertEqual(oc_common.program_short_name(line, "[ap:NAME01]"), long_name)

    def test_program_short_name_preserves_natural_mci_boundary(self):
        for dash in ("—", "–"):
            with self.subTest(dash=dash):
                line = f"[ap:Z362II] 🧱 MCI · single server {dash} re-specify and build the one-daemon topology"
                self.assertEqual(oc_common.program_short_name(line, "[ap:Z362II]"), "MCI · single server")
        self.assertEqual(oc_common.program_short_name("[ap:NAME01] 🧰 word-with-en–dash—inside #prog-root",
                                                    "[ap:NAME01]"), "word-with-en–dash—inside")
        self.assertEqual(oc_common.program_short_name("[ap:NAME01] 🧰 #prog-root", "[ap:NAME01]"), "NAME01")

class Peek(unittest.TestCase):
    def test_parse_since(self):
        self.assertEqual(oc_peek.parse_since("10m"), 600)
        self.assertEqual(oc_peek.parse_since("2h"), 7200)
        self.assertEqual(oc_peek.parse_since("90s"), 90)
        with self.assertRaises(SystemExit):
            oc_peek.parse_since("soon")

    def test_crop(self):
        self.assertEqual(oc_peek.crop("abc", None), "abc")
        self.assertTrue(oc_peek.crop("abcdef", 3).startswith("abc\n…[+3 chars"))


class ManagerSessionStamp(unittest.TestCase):
    """[ap:HTOWLO]: the stamp is checked against the newest Manager-Session-NNN Dock (daemon faked)."""

    ROOT_NAMES = [
        "[ap:3J7T4A] 📌 RESIDUE — what accompanies the next conversation",
        "[ap:8Z49BK] 🎼 CANONICAL — MANAGING PROGRAMS FROM HERE — mentions Manager-Session-099 in prose",
        "ARCHIVES #meta-meta--suppress #wfy-ns--local",
        "Manager-Session-053 #wfy-ns--local",
        "Manager-Session-055 #wfy-ns--local",
        "Manager-Session-054 #wfy-ns--local",
    ]

    def _run(self, nnn, source, newest, config=None, live_subs=(), caller_manager=None):
        """→ (verdict, nnn to act as, printed output, the config file afterwards). The config file is a TEMP file:
        the real scripts/.oc_config.json is never touched. `caller_manager` fakes caller_is_manager (None: not known)."""
        import asyncio
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout

        async def fake(_wf=None):
            if isinstance(newest, Exception):
                raise newest
            return newest

        async def fake_subs(_wf=None):
            return list(live_subs)

        async def fake_caller(env=None):
            return caller_manager

        orig, orig_path, orig_subs = oc_common.newest_manager_session, oc_common.CONFIG_PATH, oc_common.live_sub_sessions
        orig_caller = oc_common.caller_is_manager
        oc_common.live_sub_sessions = fake_subs
        oc_common.caller_is_manager = fake_caller
        tmp = tempfile.TemporaryDirectory()
        oc_common.CONFIG_PATH = Path(tmp.name) / ".oc_config.json"
        if config is not None:
            oc_common.CONFIG_PATH.write_text(json.dumps(config), encoding="utf-8")
        oc_common.newest_manager_session = fake
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                verdict, eff = asyncio.run(oc_common.verify_manager_session(nnn, source))
            saved = oc_common.load_config()
        finally:
            oc_common.newest_manager_session = orig
            oc_common.CONFIG_PATH = orig_path
            oc_common.live_sub_sessions = orig_subs
            oc_common.caller_is_manager = orig_caller
            tmp.cleanup()
        return verdict, eff, buf.getvalue(), saved

    # the sub-session guard (Manager-Session-086-a)
    def test_newest_index_ignores_non_session_rows(self):
        self.assertEqual(oc_common.newest_session_index(self.ROOT_NAMES), 55)
        self.assertIsNone(oc_common.newest_session_index(["ARCHIVES", "[ap:X] 📌 RESIDUE"]))
        self.assertEqual(oc_common.newest_session_index(["[ap:ABC123] Manager-Session-101"]), 101)

class SeatBaseIdentity(unittest.TestCase):
    """oc_seat.py (Manager-Sessions 066–069): a seat base is a HANDLE the conductor holds, hashed from the exact snapshot
    bytes + agent|model; the snapshot opens with the snapshot map, then the SkyView, then the material; no worker clause
    is rendered into a snapshot or passed on the command line; no leases, no keeper."""

    def setUp(self):
        import oc_seat
        self.S = oc_seat
        # Never touch live servers: fork titles now read the program header, not only socket_name.
        for name, fake in (("busy_seats_on_socket", lambda socket: (True, [])), ("resolve_sid", lambda h, *a, **k: h),
                           ("resolve_session_id", lambda h, *a, **k: {"id": h, "metadata": {}}),
                           ("SocketRunNumber", lambda socket: None),
                           ("program_title_source", lambda socket: ("Implementer · fixture task", "", "")),
                           ("socket_name", lambda socket: "Implementer · fixture task")):
            p = patch.object(oc_seat, name, side_effect=fake, create=True)
            p.start()
            self.addCleanup(p.stop)

    def test_manifest_map_first_skyview_named_retired_lines_loud(self):
        import oc_pack as P
        mf = P.parse_manifest("# comment\nmap [ap:MAP001]\nnote before the SkyView\nskyview [ap:SKY001]\n"
                              "note the design\nap [ap:R00001]\nsymbol foo\n", full=True)
        self.assertEqual(mf["maps"], ["[ap:MAP001]"])
        self.assertEqual((mf["skyview"], mf["skyview_note"]), ("[ap:SKY001]", "before the SkyView"))
        self.assertEqual(mf["items"], [("ap", "[ap:R00001]", "the design"), ("symbol", "foo", "")])
        for bad, msg in (("preface hello\nap [ap:R00001]", "retired"), ("purpose x\nap [ap:R00001]", "retired"),
                         ("preface-ap [ap:P00001]\nap [ap:R00001]", "retired"),
                         ("map [ap:M00001]\nskyview [ap:S00001]\nskyview [ap:S00002]", "more than one"),
                         ("map [ap:M00001]\nskyview [ap:S00001]\nap [ap:s00001]", "skyview` line only"),
                         ("note hi\nmap [ap:M00001]", "cannot introduce")):
            with self.assertRaisesRegex(SystemExit, msg):
                P.parse_manifest(bad, full=True)
        self.assertEqual(P.parse_manifest("symbol foo", full=True)["maps"], [])      # a RECON's proposed lines: no map

    def test_a_bare_symbol_line_is_the_ordinary_guarded_snippet_and_its_flags_override_it(self):
        """Manager-Session-291 (Dan): a bare `symbol NAME` is beacon.snippet's own ordinary call (its header, file line
        numbers, head and tail past 64 lines); every flag passes through verbatim; the pre-291 shape is asked for."""
        import oc_pack as P
        self.assertEqual(P.symbol_params("foo"), {"source_handle": "foo"})
        self.assertEqual(P.symbol_params("foo max_lines=0 numbering=none context=20"),
                         {"source_handle": "foo", "max_lines": 0, "numbering": "none", "context": 20})
        self.assertEqual(P.symbol_params("foo start_line=3 end_line=9 file_path=/mnt/e/r/a.py"),
                         {"source_handle": "foo", "start_line": 3, "end_line": 9, "file_path": "/mnt/e/r/a.py"})
        for bad in ("", "foo lines=3", "foo max_lines=x", "foo numbering"):
            with self.assertRaises(SystemExit):
                P.symbol_params(bad)

        class WF:
            def __init__(self):
                self.calls = []

            async def call(self, family, verb, params):
                self.calls.append((family, verb, params))
                return "[snippet: E:\\r\\a.py | lines 1-2 of 9 | 2 lines, 9 bytes, ~3 tokens]\n1 | def foo():\n2 |     pass"

        wf = WF()
        out = asyncio.run(P.render_items([("symbol", "foo", "")], wf=wf))
        self.assertEqual(wf.calls, [("beacon", "snippet", {"source_handle": "foo"})])
        self.assertTrue(out[0][2].startswith("[snippet: E:\\r\\a.py | lines 1-2"))

    def _map_in(self, tmp):
        S = self.S
        return (patch.object(S, "PKG_DIR", Path(tmp)), patch.object(S, "MAP", Path(tmp) / "seatbases.json"),
                patch.object(S, "MAP_LOCK", Path(tmp) / "seatbases.lock"))

class SessionsView(unittest.TestCase):
    """oc_sessions.py ([ap:HXRRRB]): the title grammar and the unattributed name grouping."""

    def test_title_grammar(self):
        import oc_sessions as S
        # L5 removed title-based Conductor/seat classification; typed metadata and registry rows govern.
        self.assertFalse(hasattr(S, "CONDUCTOR_TITLE_RE"))
        self.assertFalse(hasattr(S, "SEAT_TITLE_RE"))

    def test_prefix_key(self):
        import oc_sessions as S
        self.assertEqual(S._prefix_key("cache-test-S3"), "cache-test")
        self.assertEqual(S._prefix_key("cache-test-T4-use-opus55"), "cache-test")
        self.assertEqual(S._prefix_key("pkg-warm · exportimport · d286f6d91530"), "pkg-warm")
        self.assertEqual(S._prefix_key("D-use  real split x3 + delta"), "D-use")
        self.assertEqual(S._prefix_key(""), "(untitled)")

    def test_clean_title_drops_subagent_suffix(self):
        import oc_sessions as S
        self.assertEqual(S._clean_title("COMPARATOR A vs B (@astra subagent)"), "COMPARATOR A vs B")

    # --- Manager-Session-056: recent sealed programs in full, older ones collapsed; --prune

    @staticmethod
    def _sealed_prog(S, core, sealed_at_ms, last_ms, n_workers=1):
        p = S.Program(core)
        p.sealed, p.sealed_at = True, sealed_at_ms
        c = S.Node({"id": f"ses_{core}_c", "title": f"[ap:{core}]-001", "cost": 1.0,
                    "time": {"created": last_ms, "updated": last_ms}}, "conductor")
        for i in range(n_workers):
            w = S.Node({"id": f"ses_{core}_w{i}", "title": "w", "cost": 0.5,
                        "time": {"created": last_ms, "updated": last_ms}}, "worker")
            c.children.append(w)
        p.conductors[1] = c
        return p

    def test_forest_recent_sealed_in_full_rest_in_one_table(self):
        import oc_sessions as S
        day = 86400_000
        ps = [self._sealed_prog(S, f"P0000{i}", i * day, i * day) for i in range(1, 6)]
        out = S.forest(ps, [], {}, sealed_detail=False, recent_sealed=3)
        self.assertEqual(len(out), 4)                                     # 3 program trees + 1 collapsed node
        self.assertTrue(out[3]["name"].startswith("🔒 Older sealed programs · 2 · 4 sessions"))
        self.assertIn("**Total · 2 programs**", out[3]["note"])
        self.assertIn("$3.00", out[3]["name"])                            # 2 × ($1.00 conductor + $0.50 worker)
        self.assertEqual(len(S.forest(ps, [], {}, sealed_detail=True)), 5)  # --sealed-detail: all in full

    def test_resolve_handles(self):
        import oc_sessions as S
        p = self._sealed_prog(S, "PRES01", 1, 1, n_workers=1)
        rest = [{"id": "ses_unattrib_1", "time": {}}]
        self.assertEqual(S.split_handles(["`ses_PRES01_c`, [ap:PRES01]", "ses_unattrib"]),
                         ["ses_PRES01_c", "[ap:PRES01]", "ses_unattrib"])
        cores, sids, bad = S.resolve_handles(["ses_PRES01_w0", "[ap:NOPE00]", "ses_unattrib_1", "ses_PRES01_w", "ses_"],
                                             [p], rest)
        self.assertEqual(cores, {"PRES01"})                               # a worker's exact sid finds its program
        self.assertEqual(sids, {"ses_unattrib_1"})
        self.assertEqual(bad, ["[ap:NOPE00]", "ses_PRES01_w", "ses_"])    # prefixes never match

    def test_unattributed_plan(self):
        import oc_sessions as S
        self.assertFalse(hasattr(S, 'unattributed_plan'))

class ReadNoteGuardOptOut(unittest.TestCase):
    """read_note_text passes the read-guard opt-out and falls back plain on a pre-guard daemon (G1-2a)."""

    def _wf(self, script):
        import oc_view

        wf = oc_view.Workflowy.__new__(oc_view.Workflowy)
        calls = []

        async def fake_call(family, verb, params=None):
            calls.append(dict(params or {}))
            return script.pop(0)

        wf.call = fake_call
        return wf, calls

    def test_optout_read_succeeds_on_a_guarded_daemon(self):
        wf, calls = self._wf(["[name: not editable] N\n\nbody"])
        self.assertEqual(asyncio.run(wf.read_note_text("h")), "[name: not editable] N\n\nbody")
        self.assertEqual(calls, [{"node_handle": "h", "max_lines": 0}])

    def test_falls_back_to_the_plain_read_when_the_daemon_rejects_the_optout(self):
        err = '{"error": {"code": "forbidden_parameter", "message": "unknown parameter max_lines"}}'
        wf, calls = self._wf([err, "[name: not editable] N\n\nbody"])
        self.assertEqual(asyncio.run(wf.read_note_text("h")), "[name: not editable] N\n\nbody")
        self.assertEqual(calls[0], {"node_handle": "h", "max_lines": 0})
        self.assertEqual(calls[1], {"node_handle": "h"})

    def test_other_errors_are_not_masked_by_the_fallback(self):
        err = '{"error": {"code": "not_found", "message": "no such node"}}'
        wf, calls = self._wf([err])
        self.assertEqual(asyncio.run(wf.read_note_text("h")), err)
        self.assertEqual(calls, [{"node_handle": "h", "max_lines": 0}])

    def test_read_note_splits_banner_and_body(self):
        wf, _ = self._wf(["[name: not editable] N\n\nbody"])
        first, rest = asyncio.run(wf.read_note("h"))
        self.assertEqual((first, rest), ("[name: not editable] N", "\nbody"))

    def test_read_note_splits_archived_banner_name_and_body(self):
        wf, _ = self._wf(["⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY. Served read-only from export file example.json. Tell the human.\n"
                           "[name: not editable] 📦 [ap:NOTE01] N\n\nbody"])
        first, rest = asyncio.run(wf.read_note("h"))
        self.assertEqual((first, rest), ("[name: not editable] 📦 [ap:NOTE01] N", "\nbody"))


if __name__ == "__main__":
    unittest.main()
