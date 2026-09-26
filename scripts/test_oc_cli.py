#!/usr/bin/env python3
"""Offline checks for the Manager CLI's pure composition helpers (no server, no Workflowy, no network).

    python scripts/test_oc_cli.py -v

Covers the parts of oc_launch / oc_steer / oc_preflight / oc_common / oc_peek that decide bytes without I/O:
registry-block location and row composition, the fixed ignition sentence, the relay prefix/suffix,
tab-mode inference from a Workflowy URL, model-spec parsing, the program short name, and grep marking.
The live paths (--dry-run against the server, real runs) are exercised by hand and shown in the RESULT.
"""
from __future__ import annotations

import argparse
import contextlib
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


class RegistryBlock(unittest.TestCase):
    def test_locates_existing_list_and_row_indent(self):
        to_replace, indent, existing = oc_launch._sessions_block(ROOT_NOTE)
        self.assertTrue(to_replace.startswith("  sessions:"))
        self.assertTrue(to_replace.rstrip().endswith('briefs: ["[ap:SBDNUT]"]'))
        self.assertEqual(indent, "    ")
        self.assertIn("- number: 1", existing)
        self.assertEqual(ROOT_NOTE.count(to_replace), 1)   # the note_search must be unique

    def test_empty_list(self):
        to_replace, indent, existing = oc_launch._sessions_block(EMPTY_NOTE)
        self.assertEqual(to_replace, "  sessions: []")
        self.assertEqual(indent, "    ")
        self.assertEqual(existing, "")

    def test_row_is_canonical_shape_in_order(self):
        row = oc_launch.compose_row(2, "resume", False, "[ap:BECYMO]", ["[ap:X]", "[ap:Y]"], "    ")
        keys = [ln.strip().split(":")[0].lstrip("- ") for ln in row.splitlines()]
        self.assertEqual(keys, ["number", "opencode_session_id", "entry_action", "human_present",
                                "authority", "state", "report", "briefs"])
        self.assertIn("state: registered", row)
        self.assertIn('briefs: ["[ap:X]", "[ap:Y]"]', row)
        self.assertIn("opencode_session_id: null", row)

    def test_appended_note_parses_with_two_rows(self):
        to_replace, indent, _ = oc_launch._sessions_block(ROOT_NOTE)
        row = oc_launch.compose_row(2, "resume", True, "[ap:BECYMO]", ["[ap:SBDNUT]"], indent)
        note = ROOT_NOTE.replace(to_replace, to_replace + "\n" + row.rstrip("\n"))
        _, rows = oc_common.registry_from_note(note)
        self.assertEqual([r["number"] for r in rows], [1, 2])
        self.assertEqual(rows[1]["state"], "registered")
        self.assertIsNone(rows[1]["opencode_session_id"])
        self.assertTrue(rows[1]["human_present"])
        # the bind search string targets OUR row only
        bind = f"- number: 2\n{indent}  opencode_session_id: null"
        self.assertEqual(note.count(bind), 1)

    def test_empty_note_gains_first_row(self):
        to_replace, indent, existing = oc_launch._sessions_block(EMPTY_NOTE)
        row = oc_launch.compose_row(1, "seeded", False, "[ap:A]", [], indent)
        note = EMPTY_NOTE.replace(to_replace, "  sessions:\n" + row.rstrip("\n"))
        _, rows = oc_common.registry_from_note(note)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["briefs"], [])


class Ignition(unittest.TestCase):
    def test_seeded_one_brief(self):
        s = oc_launch.compose_ignition("[ap:PROG]", False, 1, False, ["[ap:X]"])
        self.assertEqual(s, "Read [ap:48KFN1] first, by itself, and finish it before anything else. You are the CONDUCTOR. "
                            "Then read [ap:QE4RXD] and follow it. "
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
        self.assertTrue(s.startswith("Dan asks: a\nb"))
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

    def test_missing_permanent_clauses(self):
        self.assertEqual(oc_preflight.missing_permanent_clauses(["[ap:ABC123]", "[ap:H7FOFB]"]), [])
        self.assertEqual(oc_preflight.missing_permanent_clauses([]), ["[ap:H7FOFB]"])
        self.assertEqual(oc_preflight.missing_permanent_clauses(["[ap:ABC123]", ""]), ["[ap:H7FOFB]"])


class Common(unittest.TestCase):
    def test_parse_model_first_slash(self):
        self.assertEqual(oc_common.parse_model("openrouter/deepseek/deepseek-v4.1-flash"), ("openrouter", "deepseek/deepseek-v4.1-flash"))
        self.assertEqual(oc_common.parse_model("anthropic/claude-fable-5-1"), ("anthropic", "claude-fable-5-1"))
        with self.assertRaises(SystemExit):
            oc_common.parse_model("nomodel")

    def test_program_short_name(self):
        line = "[name: not editable] [ap:Y3DWY2] 🧰 PROGRAM: Manager CLI (boom functionality enhancements) — oc_steer · oc_launch #wfy-ns--local #prog-root"
        self.assertEqual(oc_common.program_short_name(line, "[ap:Y3DWY2]"), "Manager CLI (boom functionality enhancements)")
        self.assertEqual(oc_common.program_short_name("", "[ap:ZZZ]"), "ZZZ")

    def test_newest_live_row(self):
        rows = [{"number": 1, "opencode_session_id": "a"}, {"number": 2, "opencode_session_id": "b"}, {"number": 3, "opencode_session_id": None}]
        self.assertEqual(oc_common.newest_live_row(rows, {"a": {}, "b": {}})["number"], 2)
        self.assertEqual(oc_common.newest_live_row(rows, {"a": {}})["number"], 1)
        self.assertIsNone(oc_common.newest_live_row(rows, {}))

    def test_pick_workers(self):
        sessions = [
            {"id": "c", "time": {"updated": 1}},
            {"id": "w1", "parentID": "c", "time": {"updated": 10}},
            {"id": "w2", "parentID": "c", "time": {"updated": 20}},
            {"id": "w3", "parentID": "c", "time": {"updated": 30}},
        ]
        status = {"w1": "busy"}
        self.assertEqual([w["id"] for w in oc_common.pick_workers("c", sessions, "current", status)], ["w1"])   # busy beats newest
        self.assertEqual([w["id"] for w in oc_common.pick_workers("c", sessions, "current", {})], ["w3"])
        self.assertEqual([w["id"] for w in oc_common.pick_workers("c", sessions, "2", {})], ["w3", "w2"])
        self.assertEqual(len(oc_common.pick_workers("c", sessions, "all", {})), 3)

    def test_resolve_sid_prefix(self):
        sessions = [{"id": "ses_abc123"}, {"id": "ses_abd999"}]
        self.assertEqual(oc_common.resolve_sid_prefix("ses_abc", sessions)["id"], "ses_abc123")
        with self.assertRaises(SystemExit):
            oc_common.resolve_sid_prefix("ses_ab", sessions)
        with self.assertRaises(SystemExit):
            oc_common.resolve_sid_prefix("ses_zzz", sessions)


class Peek(unittest.TestCase):
    def test_part_kinds_and_first_words(self):
        parts = [{"type": "step-start"}, {"type": "reasoning", "text": "  thinking  hard\n"},
                 {"type": "tool", "tool": "bash", "state": {"input": {"command": "ls"}, "output": "x"}},
                 {"type": "text", "text": "Hello   world"}]
        self.assertEqual(oc_peek.part_kinds(parts), ["thinking", "tool:bash", "text"])
        self.assertEqual(oc_peek.first_words(parts), "Hello world")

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

    def _run(self, nnn, source, newest, config=None):
        """→ (verdict, nnn to act as, printed output, the config file afterwards). The config file is a TEMP file:
        the real scripts/.oc_config.json is never touched."""
        import asyncio
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout

        async def fake(_wf=None):
            if isinstance(newest, Exception):
                raise newest
            return newest

        orig, orig_path = oc_common.newest_manager_session, oc_common.CONFIG_PATH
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
            tmp.cleanup()
        return verdict, eff, buf.getvalue(), saved

    def test_newest_index_ignores_non_session_rows(self):
        self.assertEqual(oc_common.newest_session_index(self.ROOT_NAMES), 55)
        self.assertIsNone(oc_common.newest_session_index(["ARCHIVES", "[ap:X] 📌 RESIDUE"]))
        self.assertEqual(oc_common.newest_session_index(["[ap:ABC123] Manager-Session-101"]), 101)

    def test_match_passes_silently(self):
        verdict, eff, out, _ = self._run("055", oc_common.CONFIG_SOURCE, 55)
        self.assertEqual((verdict, eff, out), ("ok", "055", ""))

    def test_stale_config_is_synced_not_refused(self):
        verdict, eff, out, saved = self._run("054", oc_common.CONFIG_SOURCE, 55,
                                             config={"manager_session": "054", "other": 1})
        self.assertEqual((verdict, eff), ("stale", "055"))
        self.assertEqual(saved, {"manager_session": "055", "other": 1})   # rewritten; other keys kept
        self.assertIn("054", out)
        self.assertIn("acting as Manager-Session-055", out)
        self.assertNotIn("REFUSED", out)

    def test_config_ahead_of_newest_dock_is_synced_down(self):
        verdict, eff, _, saved = self._run("058", oc_common.CONFIG_SOURCE, 55, config={"manager_session": "058"})
        self.assertEqual((verdict, eff, saved["manager_session"]), ("stale", "055", "055"))

    def test_explicit_override_warns_and_writes_nothing(self):
        verdict, eff, out, saved = self._run("053", "--session", 55)
        self.assertEqual((verdict, eff), ("override", "053"))
        self.assertIn("explicit --session", out)
        self.assertNotIn("manager_session", saved)

    def test_no_session_docks_is_unchecked(self):
        verdict, eff, out, _ = self._run("054", oc_common.CONFIG_SOURCE, None)
        self.assertEqual((verdict, eff), ("unchecked", "054"))
        self.assertIn("not checked", out)

    def test_unreachable_daemon_is_unchecked_not_fatal(self):
        verdict, eff, out, _ = self._run("054", oc_common.CONFIG_SOURCE, RuntimeError("connection refused"))
        self.assertEqual((verdict, eff), ("unchecked", "054"))
        self.assertIn("unreadable", out)

    def test_steer_reports_the_source(self):
        import argparse
        ns = argparse.Namespace(session="55", remember=False)
        self.assertEqual(oc_steer.manager_session_and_source(ns), ("055", "--session"))


class SeatBaseIdentity(unittest.TestCase):
    """oc_seat.py (Manager-Session-066): a seat base is a HANDLE the conductor holds, hashed from the exact snapshot
    bytes + agent|model; snapshot init clauses are chosen per base; no leases, no keeper, no hard-coded method clauses."""

    def setUp(self):
        import oc_seat
        self.S = oc_seat

    def test_handle_is_the_hash_of_the_snapshot_and_agent(self):
        h = self.S.base_id("snapshot text", "opus55", "m")
        self.assertTrue(h.startswith("sb-"))
        self.assertEqual(h, self.S.base_id("snapshot text", "opus55", "m"))
        self.assertNotEqual(h, self.S.base_id("snapshot text.", "opus55", "m"))      # any byte of the snapshot
        self.assertNotEqual(h, self.S.base_id("snapshot text", "fable51", "m"))
        self.assertNotEqual(h, self.S.base_id("snapshot text", "opus55", "m2"))

    def test_init_clauses_are_explicit_ordered_and_checked(self):
        self.assertEqual(self.S.canon_init_clauses(["[ap:bbbbbb]", "[ap:AAAAAA]"]), ["[ap:BBBBBB]", "[ap:AAAAAA]"])
        with self.assertRaisesRegex(SystemExit, "required"):
            self.S.canon_init_clauses([])
        with self.assertRaisesRegex(SystemExit, "more than once"):
            self.S.canon_init_clauses(["[ap:AAAAAA]", "[ap:aaaaaa]"])

    def test_json_forms_key_and_tag_order(self):
        x = self.S.canon_item("estate", '{"root": "[ap:r00t01]", "tags": ["b", "a"]}')
        y = self.S.canon_item("estate", '{"tags": ["a", "b"], "root": "[ap:R00T01]"}')
        self.assertEqual(x, y)
        self.assertEqual(self.S.canon_item("ap", "3E2CEA40-DE8C-4AE8-BB91-6FAF9FED61B9"),
                         "ap 3e2cea40-de8c-4ae8-bb91-6faf9fed61b9")
        self.assertNotEqual(self.S.canon_item("dock", "[ap:X1]"), self.S.canon_item("dock", "[ap:X1] descend"))

    def test_unknown_kind_is_loud(self):
        with self.assertRaises(ValueError):
            self.S.canon_item("tab", "Load GLIMPSE")

    def test_opening_wording_names_exactly_the_chosen_pages(self):
        t = self.S.seat_base_opening("lead", ["[ap:AAAAAA]", "[ap:BBBBBB]"])
        self.assertIn("[ap:AAAAAA], [ap:BBBBBB]", t)
        self.assertIn("LEAD SEATS", t)
        self.assertIn("HELPER SEATS", self.S.seat_base_opening("helper", ["[ap:AAAAAA]"]))

    def test_prompts_name_what_is_held_and_keep_the_socket_phrase(self):
        p = self.S.lead_prompt(sid="ses_x", base="sb-1", program="[ap:P]", socket="[ap:SOCK]",
                               init_clauses=["[ap:48KFN1]", "[ap:6EKDRI]", "[ap:METH01]"], helper_agents=[])
        self.assertIn("Read [ap:6EKDRI], then read [ap:SOCK]", p)   # oc_sessions finds the socket by this phrase
        self.assertIn("[ap:METH01]", p)
        self.assertIn("NO helpers", p)
        self.assertNotIn("first, by itself", p)                      # the essentials page is held, not fetched
        q = self.S.lead_prompt(sid="ses_x", base="sb-1", program="[ap:P]", socket="[ap:SOCK]",
                               init_clauses=["[ap:METH01]"], helper_agents=["ds41-flash"])
        self.assertIn("Read [ap:48KFN1] first, by itself", q)         # not held: loaded live
        self.assertIn("ds41-flash", q)
        h = self.S.HELPER_PROMPT.format(sid="ses_h", parent="ses_x", program="[ap:P]", socket="[ap:H1]")
        self.assertIn("Read [ap:6EKDRI], then read [ap:H1]", h)
        f = self.S.helper_fork_prompt(sid="ses_h", parent="ses_x", program="[ap:P]", socket="[ap:H1]", base="sb-h",
                                      init_clauses=["[ap:HELP01]"])
        self.assertIn("Read [ap:6EKDRI], then read [ap:H1]", f)
        self.assertIn("[ap:HELP01]", f)

    def test_no_leases_keeper_or_method_clauses_in_the_seat_scripts(self):
        root = Path(self.S.__file__).resolve().parent
        for name in ("oc_seat.py", "oc_seat.sh", "oc_measure.py", "oc_seatbases.py", "oc_pack.py"):
            text = (root / name).read_text(encoding="utf-8")
            for handle in ("1ZGEO8", "FQBBE9", "GAU75C"):
                self.assertNotIn(handle, text, f"{name} names method clause {handle}: the conductor chooses those")
            self.assertIsNone(re.search(r"\blease|keeper|keepalive|KEEP_EVERY|IDLE_S|ensure_warm|TTL_BELIEF|warm_state|last_hit_at",
                                        text), f"{name} still carries lease/keep-warm machinery")
        for gone in ("oc_ask.py", "oc_ask.sh", "oc_pack.sh"):
            self.assertFalse((root / gone).exists(), f"{gone} was removed in Manager-Session-066")

    def test_create_warms_once_and_every_input_changes_the_handle(self):
        import tempfile
        S = self.S
        reg = {"packages": {}, "seat_bases": {}}

        async def fake_render(items, wf=None):
            return [(k, a, f"body of {a}", (n if len(it) > 2 else "")) for it in items for k, a, n in [it + ("",) * (3 - len(it))]]

        warms = []

        def fake_warm(r, pid, agent, model, **kw):
            warms.append(pid)
            return {"sid": f"ses_{pid}", "prefix_tokens": 1000}

        with tempfile.TemporaryDirectory() as tmp, patch.object(S, "PKG_DIR", Path(tmp)), \
             patch.object(S, "render_items", fake_render), patch.object(S, "do_warm", fake_warm), \
             patch.object(S, "reg_lock", contextlib.nullcontext), patch.object(S, "load_registry", lambda: reg), \
             patch.object(S, "save_registry", lambda r: None), patch.object(S, "manager_session", lambda: "066"):
            base = dict(program="[ap:P]", agent="opus55", model="m", kind="lead", init_clauses=["[ap:AAAAAA]"],
                        lines=[("ap [ap:R00001]", "the design")], preface="", preface_ap=None, purpose="",
                        label="x", manifest=None, parent=None)
            h1, b1 = S.create_base(**base)
            h2, _ = S.create_base(**base)
            self.assertEqual(h1, h2)
            self.assertEqual(len(warms), 1)                         # byte-identical: reused, not warmed twice
            self.assertEqual(b1["init_clauses"], ["[ap:AAAAAA]"])
            self.assertEqual(b1["sid"], f"ses_{warms[0]}")
            variants = [dict(init_clauses=["[ap:BBBBBB]"]), dict(lines=[("ap [ap:R00001]", "another note")]),
                        dict(purpose="why"), dict(label="y"), dict(preface="read first"), dict(kind="helper"),
                        dict(agent="fable51"), dict(model="m2")]
            handles = {h1}
            for v in variants:
                h, _ = S.create_base(**{**base, **v})
                self.assertNotIn(h, handles, f"changing {v} did not change the handle")
                handles.add(h)
            self.assertEqual(len(warms), 1 + len(variants))

    def test_run_requires_a_helper_choice_and_refuses_unknown_handles(self):
        ns = argparse.Namespace(base="sb-gone", socket="[ap:S]", prompt=None, title=None, no_wait=True, timeout=1,
                                no_helpers=False, helper_agent=None, helper_init_clauses=None)
        with self.assertRaisesRegex(SystemExit, "Nothing is defaulted"):
            self.S.cmd_run(ns)
        ns.no_helpers = True
        with patch.object(self.S, "reg_lock", contextlib.nullcontext), \
             patch.object(self.S, "load_registry", lambda: {"packages": {}, "seat_bases": {}}), \
             patch.object(self.S, "fork_session") as fork, self.assertRaisesRegex(SystemExit, "Create a new one"):
            self.S.cmd_run(ns)
        fork.assert_not_called()


class HelperDispatch(unittest.TestCase):
    """oc_seat.build_helper_dispatch ([ap:OS5834] §3): a helper's dispatch mirrors its lead's, never pastes it."""

    # The trial's real RECON dispatch ([ap:XB1L0U], Manager-Session-057), trimmed.
    LEAD_NOTE = '''```yaml
dispatch:
  role: RECON
  agent: opus55
  inputs: ["[ap:P9AXOT]"]
  estates: []
  worker_clauses: [{handle: "[ap:1ZGEO8]", load: before}, {handle: "[ap:GLAT7W]", load: before, for: both}, {handle: "[ap:GAU75C]", load: before, for: lead}, {handle: "[ap:FUQ5BQ]", load: before, for: helpers}, {handle: "[ap:OLDONE]", load: before}]
  attachments:
    - {ref: "[ap:AOHAS5]", kind: node, read: optional, load: before, how: note, note: "in your seat base sb-328f4acf2162: the snapshot counts as reading it"}
    - {ref: "[ap:C1AZJS]", kind: dock, read: optional, load: before, descend: false, note: "read only the table"}
  reads_forbidden: ["[ap:SECRET]"]
  placement: "this socket"
  writes:
    - {where: "this socket", how: fill}
    - {where: "this socket", how: capture_child}
  working_directory: null
  model: "anthropic/claude-opus-5-5"
```

Reminder: ...
'''

    HELPER_INIT_CLAUSES = ["[ap:48KFN1]", "[ap:6EKDRI]", "[ap:FQBBE9]"]

    def setUp(self):
        import oc_seat
        self.S = oc_seat
        lead = oc_common.extract_yaml_block(self.LEAD_NOTE, "dispatch")["dispatch"]
        self.d = oc_seat.build_helper_dispatch(lead, lead_sid="ses_LEAD", lead_socket="[ap:XB1L0U]",
                                               program="[ap:P9AXOT]", agent="ds41-flash",
                                               model="openrouter/deepseek/deepseek-v4.1-flash",
                                               helper_init_clauses=self.HELPER_INIT_CLAUSES)

    def test_identity_and_role(self):
        d = self.d
        self.assertEqual((d["role"], d["agent"]), ("HELPER", "ds41-flash"))
        self.assertEqual(d["helper_of"], {"seat": "ses_LEAD", "socket": "[ap:XB1L0U]", "role": "RECON",
                                          "program": "[ap:P9AXOT]"})
        self.assertIsNone(d["role_manual"])
        self.assertIn("## Task", d["contract"])

    def test_clauses_are_the_chosen_helper_pages_then_those_marked_for_helpers(self):
        hs = [c["handle"] for c in self.d["worker_clauses"]]
        self.assertEqual(hs, ["[ap:FQBBE9]", "[ap:GLAT7W]", "[ap:FUQ5BQ]"])   # universal two named by the prompt; lead-only stay
        self.assertEqual(self.S._clause_for({"handle": "[ap:X]"}), "lead")        # default audience: the lead
        other = self.S.build_helper_dispatch(None, lead_sid="s", lead_socket="[ap:L]", program="[ap:P]",
                                             agent="a", model="m", helper_init_clauses=["[ap:OTHER1]"])
        self.assertEqual(other["worker_clauses"], [{"handle": "[ap:OTHER1]", "load": "before"}])

    def test_blindness_and_inputs_are_inherited(self):
        self.assertEqual(self.d["reads_forbidden"], ["[ap:SECRET]"])
        self.assertEqual(self.d["inputs"], ["[ap:P9AXOT]"])

    def test_seat_base_notes_are_dropped_and_become_required(self):
        a0, a1 = self.d["attachments"]
        self.assertNotIn("note", a0)                       # true only for the lead
        self.assertEqual(a0["read"], "required")
        self.assertEqual(a1["note"], "read only the table")   # an ordinary note survives
        self.assertEqual(a1["read"], "optional")

    def test_writes_are_the_helper_socket_and_the_ceiling_names_the_lead_socket(self):
        self.assertEqual(self.d["writes"][0], {"where": "this socket", "how": "fill"})
        ceiling = " ".join(w["where"] for w in self.d["writes_ceiling"])
        self.assertNotIn("this socket", ceiling)
        self.assertIn("[ap:XB1L0U]", ceiling)

    def test_context_regime_is_the_helper_model(self):
        self.assertEqual(self.d["context_regime"]["window"], 1_048_576)
        self.assertEqual(self.S.helper_context_regime("xai/grok-4.7")["land_by"], 0.90)

    def test_socket_note_round_trips_and_gates_the_task(self):
        note = self.S.helper_socket_note(self.d, when="now")
        back = oc_common.extract_yaml_block(note, "dispatch")["dispatch"]
        self.assertEqual(back["helper_of"]["seat"], "ses_LEAD")
        self.assertEqual(back["worker_clauses"][0]["handle"], "[ap:FQBBE9]")
        self.assertFalse(self.S.task_ready(note))           # placeholder: --fire refuses
        self.assertEqual(self.S.resources_of(note), [])      # the skeleton is all comments: nothing selected yet
        filled = note.replace(self.S.TASK_PLACEHOLDER, "Write a joke about caches.")
        self.assertTrue(self.S.task_ready(filled))
        self.assertEqual(self.S.task_of(filled), "Write a joke about caches.")

    def test_resources_section_parses_in_order_with_notes_and_clauses(self):
        note = self.S.helper_socket_note(self.d, when="now")
        filled = note.replace(self.S.RESOURCES_SKELETON,
                              "```\nnote the spec under review\nap [ap:SPEC01]\nclause [ap:FUQ5BQ]\n"
                              "dock [ap:D0CK01] descend\n```")
        items = self.S.resources_of(filled)
        self.assertEqual(items, [("ap", "[ap:SPEC01]", "the spec under review"), ("clause", "[ap:FUQ5BQ]", ""),
                                 ("dock", "[ap:D0CK01] descend", "")])
        after = self.S.helper_socket_note(self.d, when="later", task="do it", resources_received=["ap [ap:SPEC01] — the spec"],
                                          result="pending")
        self.assertIn("## Resources (as received)", after)
        self.assertNotIn("# note What this is", after)         # the skeleton is gone once fired
        self.assertEqual(self.S.task_of(after), "do it")
        self.assertEqual(self.S.resources_of(after), [])        # a plain list is not a manifest

    def test_forked_helper_keeps_seat_base_material_optional(self):
        lead = oc_common.extract_yaml_block(self.LEAD_NOTE, "dispatch")["dispatch"]
        d = self.S.build_helper_dispatch(lead, lead_sid="s", lead_socket="[ap:L]", program="[ap:P]", agent="ds41-flash",
                                         model="m", helper_init_clauses=self.HELPER_INIT_CLAUSES, helper_base="sb-helperbase01")
        self.assertEqual(d["helper_base"], "sb-helperbase01")
        a0 = d["attachments"][0]
        self.assertEqual(a0["read"], "optional")
        self.assertIn("sb-helperbase01", a0["note"])

    def test_helper_base_forwards_clauses_affirmatively(self):
        # A manifest clause reaches helpers ONLY if the lead's dispatch marks it for helpers/both. A clause the dispatch
        # never mentions (the SEED clause here) must not leak into a helper hired to run tests.
        lb = {"resources": ["clause [ap:GAU75C]", "clause [ap:GLAT7W]", "clause [ap:FUQ5BQ]", "clause [ap:LEADX1]",
                            "ap [ap:LEADX1]", "ap [ap:AOHAS5]", "symbol reconcile_tree"],
              "notes": ["seed", "large outputs", "beacon reads", "angle", "angle again", "design", ""]}
        lead_only, forwarded = {"[ap:LEADX1]"}, {"[ap:GLAT7W]", "[ap:FUQ5BQ]"}
        canon, notes = self.S._helper_lines(lb, lead_only, forwarded)
        self.assertEqual(canon, ["clause [ap:GLAT7W]", "clause [ap:FUQ5BQ]", "ap [ap:AOHAS5]", "symbol reconcile_tree"])
        self.assertEqual(notes, ["large outputs", "beacon reads", "design", ""])
        self.assertEqual(self.S._helper_lines(lb, set(), set())[0], ["ap [ap:LEADX1]", "ap [ap:AOHAS5]",
                                                                     "symbol reconcile_tree"])  # unparsed lead: no clauses

    def test_unparsed_lead_points_at_its_socket(self):
        d = self.S.build_helper_dispatch(None, lead_sid="s", lead_socket="[ap:L]", program="[ap:P]",
                                         agent="ds41-flash", model="m", helper_init_clauses=self.HELPER_INIT_CLAUSES)
        self.assertEqual(d["inputs"], ["[ap:L]"])
        self.assertIn("UNPARSED", d["lead_dispatch"])
        self.assertEqual(d["worker_clauses"], [{"handle": "[ap:FQBBE9]", "load": "before"}])


class SessionsView(unittest.TestCase):
    """oc_sessions.py ([ap:HXRRRB]): the title grammar and the unattributed name grouping."""

    def test_title_grammar(self):
        import oc_sessions as S
        self.assertEqual(S.CONDUCTOR_TITLE_RE.match("[ap:B6900D]-001 · Export/Import").groups(), ("B6900D", "001"))
        self.assertIsNone(S.CONDUCTOR_TITLE_RE.match("[ap:B6900D]-001 ▸ seat · ask"))      # a seat is not a conductor
        self.assertEqual(S.SEAT_TITLE_RE.match("[ap:B6900D]-002 ▸ seat · ask · x").groups(), ("B6900D", "002", "seat"))
        self.assertEqual(S.SEAT_TITLE_RE.match("[ap:B6900D]-001 ▸ warm · pkg").group(3), "warm")
        self.assertIsNone(S.SEAT_TITLE_RE.match("[ap:B6900D] ▸ seat · no conductor"))       # metadata carries these
        self.assertEqual(S.SEAT_TITLE_RE.match("[ap:P9AXOT]-002 ▸ helper · joke").group(3), "helper")

    def test_helper_result_is_the_result_section(self):
        import oc_sessions as S
        note = "```yaml\ndispatch:\n  role: HELPER\n```\n\n## Task\n\nWrite a joke.\n\n## Result\n\nDone. A joke.\n"
        self.assertEqual(S.helper_result(note), "Done. A joke.")
        self.assertEqual(S.helper_result("no sections"), "no sections")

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

    def test_socket_of_worker_prompt(self):
        import oc_sessions as S
        self.assertEqual(S.socket_of("Load GLIMPSE. Read [ap:6EKDRI], then read [ap:VHJ5V1] and follow it exactly."), "VHJ5V1")
        self.assertEqual(S.socket_of("Read [ap:48KFN1] first, by itself, and finish it before anything else. "
                                     "Then: Read [ap:6EKDRI], then read [ap:VHJ5V1] and follow it exactly."), "VHJ5V1")
        uuid = "83987e2a-66ec-4faa-98af-a9efdb990939"
        self.assertEqual(S.socket_of(f"Load GLIMPSE. Read [ap:6EKDRI], then read {uuid} and follow it exactly."), uuid)
        self.assertIsNone(S.socket_of("Read [ap:48KFN1] first. Read [ap:6EKDRI]."))

    def test_workers_note_toc_and_seat_paths(self):
        import oc_sessions as S
        p = S.Program("PROGRM")
        mk = lambda sid, title, kind, t: S.Node({"id": sid, "title": title, "agent": "opus55", "cost": 0.5,  # noqa: E731
                                                "time": {"created": t, "updated": t}}, kind)
        w = mk("ses_worker0001", "RECON (@ds41 subagent)", "worker", 1); w.socket = "SOCKW1"
        s1 = mk("ses_seatsock01", "[ap:PROGRM]-001 ▸ seat · audit", "seat", 2); s1.socket = "SOCKS1"
        s2 = mk("ses_seatansw01", "[ap:PROGRM]-001 ▸ seat · question", "seat", 3); s2.direct = "[ap:ANSWR1]"
        s3 = mk("ses_seatold001", "ask · exportimport", "seat", 4)
        p.socket_index = {"SOCKW1": [{"uuid": "u-w", "ap": "HUMW01", "name": "🗣️ For the human · recon"}],
                          "SOCKS1": [{"uuid": "u-s", "ap": "HUMS01", "name": "🗣️ For the human · audit"}]}
        p.texts = {"u-w": "# Recon\nbody W", "u-s": "body S", "[ap:ANSWR1]": "the answer"}
        p.names = {"[ap:ANSWR1]": "🎯 question"}
        note, console = S.workers_note(p, "🧾 Workers & seats · -001", [w, s1, s2, s3], {}, 6000)
        self.assertIn("## Contents", note)
        self.assertLess(note.index("## Contents"), note.index("## 1 ·"))            # TOC comes first
        self.assertEqual(sum(1 for l in note.splitlines() if l.startswith("| ") and l[2].isdigit()), 4)  # one row each
        self.assertIn("body W", note); self.assertIn("### Recon", note)              # report shown, headings demoted
        self.assertIn("body S", note)                                                 # seat via stamped socket
        self.assertIn("the answer", note); self.assertIn("🎯 question", note)        # seat via stamped answer
        self.assertIn("created before seats were stamped", note)                      # the unstamped seat says so
        self.assertEqual([c.split()[1] for c in console], ["🗣️", "🗣️", "🗣️", "—"])

    def test_index_human_reports_maps_every_ancestor_socket(self):
        import oc_sessions as S
        u = lambda n: f"{n:08x}-0000-0000-0000-000000000000"  # noqa: E731
        md = "\n".join([
            f"# [{u(1)}] [ap:PROGRM] 📦 Program #prog-root ▸2",
            f"## [{u(2)}] [ap:DOCKAA] 📁 Spec-set audit #wfy-ns--local ▸1",
            f"### [{u(3)}] [ap:VERDCT] ⚖️ AMEND #prog-verdict--expand ▸1",
            f"#### [{u(4)}] [ap:HUMAN1] 🗣️ For the human · audit #prog-human ▸0",
            f"## [{u(5)}] Candidate 1 of 6 ▸1",
            f"### [{u(6)}] [ap:HUMAN2] 🗣️ For the human · candidate 1 #prog-human ▸0",
        ])
        idx = S.index_human_reports(md)
        self.assertEqual([r["ap"] for r in idx["DOCKAA"]], ["HUMAN1"])     # a socket two levels above its report
        self.assertEqual([r["ap"] for r in idx["VERDCT"]], ["HUMAN1"])
        self.assertEqual([r["ap"] for r in idx[u(5)]], ["HUMAN2"])        # a UUID-only socket (fan-out candidate)
        self.assertNotIn("PROGRM", idx)                                     # the program root is never a socket
        self.assertEqual(idx["DOCKAA"][0]["name"], "🗣️ For the human · audit")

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

    def test_split_sealed_newest_seal_first(self):
        import oc_sessions as S
        day = 86400_000
        ps = [self._sealed_prog(S, f"P0000{i}", i * day, i * day) for i in range(1, 6)]
        shown, collapsed = S.split_sealed(ps, 3)
        self.assertEqual([p.core for p in shown], ["P00005", "P00004", "P00003"])
        self.assertEqual([p.core for p in collapsed], ["P00002", "P00001"])
        self.assertEqual(S.split_sealed(ps, 0)[0], [])
        unknown = self._sealed_prog(S, "PUNKNW", 0, 10 * day)           # no seal node: falls back to last activity
        self.assertEqual(S.split_sealed(ps + [unknown], 1)[0][0].core, "PUNKNW")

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

    def test_parse_age(self):
        import oc_sessions as S
        p = self._sealed_prog(S, "PTOT01", 1, 1, n_workers=2)               # $1.00 + 2 × $0.50
        self.assertAlmostEqual(S.total_tracked([p], [{"id": "x", "cost": 0.25}, {"id": "y"}]), 2.25)
        self.assertEqual(S.parse_age("7d"), 7 * 86400)
        self.assertEqual(S.parse_age("7"), 7 * 86400)
        self.assertEqual(S.parse_age("36h"), 36 * 3600)
        self.assertEqual(S.parse_age("2w"), 14 * 86400)
        with self.assertRaises(Exception):
            S.parse_age("soon")

    def test_prune_plan_guards(self):
        import oc_sessions as S
        day = 86400_000
        now = 100 * day
        old = self._sealed_prog(S, "POLD01", now - 10 * day, now - 11 * day, n_workers=2)
        young = self._sealed_prog(S, "PYNG01", now - 2 * day, now - 3 * day)
        unknown = self._sealed_prog(S, "PUNK01", 0, now - 30 * day)
        busy = self._sealed_prog(S, "PBSY01", now - 20 * day, now - 20 * day)
        live = self._sealed_prog(S, "PLIV01", 0, now - 50 * day); live.sealed = False
        targets, skipped = S.prune_plan([old, young, unknown, busy, live], {"ses_PBSY01_w0": "busy"}, 7 * 86400, now)
        self.assertEqual([p.core for p, _ in targets], ["POLD01"])
        ids = [n.sid for n in targets[0][1]]
        self.assertEqual(ids[-1], "ses_POLD01_c")                          # children first, conductor last
        self.assertEqual(len(ids), 3)
        self.assertEqual(sorted(p.core for p, _ in skipped), ["PBSY01", "PUNK01", "PYNG01"])  # live never listed

    def test_persisted_never_pruned_and_tag_detected(self):
        import oc_sessions as S
        day = 86400_000
        p = self._sealed_prog(S, "PPER01", day, day)
        p.persisted = True
        targets, skipped = S.prune_plan([p], {}, 7 * 86400, 100 * day)
        self.assertEqual(targets, [])
        self.assertIn("persisted", skipped[0][1])
        self.assertTrue(S.PERSIST_RE.search("[ap:Y3DWY2] 🧰 PROGRAM: Manager CLI #prog-root #oc-persist"))
        self.assertTrue(S.PERSIST_RE.search("x #oc-persist #curated--suppress"))
        self.assertFalse(S.PERSIST_RE.search("x #oc-persist--old"))

    def test_show_and_persisted_pick_sealed(self):
        import oc_sessions as S
        day = 86400_000
        ps = [self._sealed_prog(S, f"P0000{i}", i * day, i * day) for i in range(1, 7)]
        ps[0].persisted = True                                             # P00001, the oldest
        shown, collapsed = S.pick_sealed(ps, 3)
        self.assertEqual(len(shown), 3)
        shown, collapsed = S.pick_sealed(ps, 3, show={"P00002"}, show_persisted=True)
        self.assertEqual([p.core for p in shown], ["P00006", "P00005", "P00004", "P00002", "P00001"])
        self.assertEqual([p.core for p in collapsed], ["P00003"])

    def test_resolve_handles(self):
        import oc_sessions as S
        p = self._sealed_prog(S, "PRES01", 1, 1, n_workers=1)
        rest = [{"id": "ses_unattrib_1", "time": {}}]
        self.assertEqual(S.split_handles(["`ses_PRES01_c`, [ap:PRES01]", "ses_unattrib"]),
                         ["ses_PRES01_c", "[ap:PRES01]", "ses_unattrib"])
        cores, sids, bad = S.resolve_handles(["ses_PRES01_w", "[ap:NOPE00]", "ses_unattrib", "ses_"], [p], rest)
        self.assertEqual(cores, {"PRES01"})                               # a worker's sid finds its program
        self.assertEqual(sids, {"ses_unattrib_1"})
        self.assertEqual(bad, ["[ap:NOPE00]", "ses_"])                    # too-short prefixes never match

    def test_unattributed_plan(self):
        import oc_sessions as S
        day = 86400_000
        now = 100 * day
        prog = self._sealed_prog(S, "PPRG01", now, now)
        mk = lambda sid, upd, parent=None: {"id": sid, "title": "cache-test-S1", "cost": 0.1,  # noqa: E731
                                             "time": {"updated": upd}, **({"parentID": parent} if parent else {})}
        rest = [mk("old_parent", now - 20 * day), mk("old_child", now - 19 * day, "old_parent"),
                mk("mixed_parent", now - 20 * day), mk("young_child", now - 1 * day, "mixed_parent"),
                mk("busy_one", now - 30 * day), mk("under_prog", now - 30 * day, "ses_PPRG01_c")]
        groups, kept = S.unattributed_plan(rest, [prog], {"busy_one": "busy"}, 7 * 86400, now)
        self.assertEqual([[s["id"] for s in g] for g in groups], [["old_child", "old_parent"]])  # child first
        self.assertEqual(kept["active within the threshold"], 2)            # a family goes whole or not at all
        self.assertEqual(kept["busy"], 1)
        self.assertEqual(kept["hangs under a program's session"], 1)

    def test_delete_plan_guards(self):
        import oc_sessions as S
        live = self._sealed_prog(S, "PLIVE1", 0, 5, n_workers=1); live.sealed = False
        pers = self._sealed_prog(S, "PPERS1", 1, 5); pers.persisted = True
        mk = lambda sid, parent=None: {"id": sid, "title": sid, "cost": 0.25, "time": {},  # noqa: E731
                                      **({"parentID": parent} if parent else {})}
        sessions = [mk("ses_PLIVE1_c"), mk("ses_PLIVE1_w0", "ses_PLIVE1_c"), mk("ses_PPERS1_c"),
                    mk("ses_PPERS1_w0", "ses_PPERS1_c"), mk("ses_junkparent"), mk("ses_junkchild1", "ses_junkparent"),
                    mk("ses_busy00001"), mk("ses_twin_aaaa"), mk("ses_twin_bbbb")]
        status = {"ses_busy00001": "busy"}
        plans, refused = S.delete_plan(
            ["ses_junkparent", "ses_PLIVE1_w0", "ses_PLIVE1_c", "ses_PPERS1_c", "ses_busy00001", "ses_twin",
             "ses_", "ses_nothere"], sessions, [live, pers], status)
        self.assertEqual([(sid, order) for sid, order, _ in plans],
                         [("ses_junkparent", ["ses_junkchild1", "ses_junkparent"]),     # children first
                          ("ses_PLIVE1_w0", ["ses_PLIVE1_w0"])])                      # a live program's worker is fine
        self.assertIn("+ 1 child session", plans[0][2])
        why = dict(refused)
        self.assertIn("conductor of live program", why["ses_PLIVE1_c"])
        self.assertIn("persisted", why["ses_PPERS1_c"])
        self.assertIn("busy", why["ses_busy00001"])
        self.assertIn("ambiguous", why["ses_twin"])
        self.assertIn("too short", why["ses_"])
        self.assertIn("no session", why["ses_nothere"])
        plans, refused = S.delete_plan(["ses_PLIVE1_c", "ses_PPERS1_c"], sessions, [live, pers], status, force=True)
        self.assertEqual([len(o) for _, o, _ in plans], [2, 2])                          # --force: conductor + its worker
        self.assertEqual(refused, [])


if __name__ == "__main__":
    unittest.main()
