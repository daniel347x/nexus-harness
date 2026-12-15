#!/usr/bin/env python3
"""Offline checks for QUICK PROGRAM ([ap:XUWU84]) composition: no server, no Workflowy, no network.

    python3 -m pytest scripts/test_oc_quick.py -q

Covers the bytes oc_quick, oc_launch and oc_seat decide without I/O: the root note (its program_interface row adoptable
by oc_launch and bindable by its regex; its policy read back by quick_policy; all Project Maps (and legacy scalar map);
maps empty and map null when omitted; quick_state
with no support runs or history summary yet; a root promoted in place is no longer quick but keeps its registry and
Project Maps), the quick ignition (never INIT), main's launch order (fork and fresh start
the worker before the Conductor, scouted leaves it to the Conductor), the fork boundary (recorded, or derived when the Manager forks itself), the fork worker's restamp, the Board
row and the leading-JSON reader; and the job's SkyView line (read only where the template puts it, resolved before any
write, seeded as seed.skyview) reaching the boom's orientation frame.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_common  # noqa: E402
import oc_launch  # noqa: E402
import oc_quick  # noqa: E402
import oc_seat  # noqa: E402
import oc_view  # noqa: E402
from oc_pins import SessionPins


def registry_from_note(note, history=None):
    """Parse a root note's raw ``program_interface`` block (W4-A retired the compat reader; same return shape)."""
    block = oc_common.extract_yaml_block(note, "program_interface") or {}
    interface = block.get("program_interface") if isinstance(block, dict) else {}
    interface = interface if isinstance(interface, dict) else {}
    return interface, list(interface.get("sessions") or [])
import mark_files

import agent_catalog  # noqa: E402
from oc_client import parse_model_ref  # noqa: E402

AUTH = "Dan, Manager-Session-163, 2026-10-10 — 'go ahead, and don't overbuild it'"


@pytest.fixture(autouse=True)
def isolated_pins(tmp_path, monkeypatch):
    """Every CLI test uses a temporary migrated store, never Dan's real favorites."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        MarkStore(store, clock=lambda: 0.0).mark_migrated_for_test(ts=0.0)
    config = tmp_path / 'history-settings.json'
    config.write_text(json.dumps({'library_dir': str(tmp_path / 'library'), 'lock_dir': str(tmp_path / 'locks')}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    return SessionPins()


def note(**over) -> str:
    kw = dict(root="[ap:ROOT01]", job="[ap:JOB001]", parent="a4601724-2b0f-4806-b976-e36e3580b081", route="fresh",
              map_handles=["[ap:K8FSEV]"], worker="quick-sol61-high", fork_from=None, before=None,
              authority=AUTH, state="running", worker_sid="ses_abc123", record=None, now="2026-10-10 17:02",
              day="2026-10-10")
    kw.update(over)
    return oc_quick.root_note_text(**kw)


class RootNote(unittest.TestCase):
    def test_policy_reads_back_as_a_quick_profile(self):
        pol, state = oc_common.quick_policy(note())
        self.assertEqual(pol["profile"], "quick")
        self.assertEqual(pol["job"], "[ap:JOB001]")
        self.assertEqual(pol["map"], "[ap:K8FSEV]")
        self.assertEqual(pol["maps"], ["[ap:K8FSEV]"])
        self.assertEqual(pol["worker"], "quick-sol61-high")
        self.assertIsNone(pol["fork_from"])
        self.assertEqual(pol["authority"], AUTH)
        self.assertEqual(state["state"], "running")
        self.assertEqual(state["worker_sessions"], ["ses_abc123"])

    def test_no_map_is_yaml_null(self):
        pol, _ = oc_common.quick_policy(note(map_handles=[]))
        self.assertIsNone(pol["map"])
        self.assertEqual(pol["maps"], [])
        self.assertIn("  map: null\n", note(map_handles=[]))

    def test_fork_route_records_its_boundary(self):
        pol, _ = oc_common.quick_policy(note(route="fork", fork_from="ses_mgr", before="msg_123"))
        self.assertEqual(pol["fork_from"], {"session": "ses_mgr", "before": "msg_123"})

    def test_scouted_starts_seeded_with_no_worker(self):
        _, state = oc_common.quick_policy(note(route="scouted", state="seeded", worker_sid=None))
        self.assertEqual(state["state"], "seeded")
        self.assertEqual(state["worker_sessions"], [])

    def test_registry_row_is_an_adoptable_reservation(self):
        iface, rows = registry_from_note(note())
        self.assertEqual(iface["seed"]["kind"], "quick")
        self.assertEqual(iface["seed"]["stage_configuration"]["handle"], "[ap:ROOT01]")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["number"], r["opencode_session_id"], r["state"], r["entry_action"]),
                         (1, None, "registered", "seeded"))
        self.assertEqual(r["authority"], AUTH)          # oc_launch refuses unless this equals --authority exactly
        self.assertEqual(r["briefs"], [])

    def test_oc_launch_can_locate_and_bind_the_row(self):
        text = note()
        oc_launch._sessions_block(text)                 # must not raise
        bind = re.compile(r"- number: 1\n([ \t]*)opencode_session_id:[ \t]*null[^\n]*")
        self.assertEqual(len(bind.findall(text)), 1)

    def test_quick_state_starts_with_no_support_and_no_history_summary(self):
        for route in oc_quick.ROUTES:
            _, state = oc_common.quick_policy(note(route=route))
            self.assertEqual(state["support"], [])
            self.assertIsNone(state["history_summary"])

    def test_first_step_and_orienting_line_name_the_contract_and_its_support(self):
        text = note()
        iface, _ = registry_from_note(text)
        self.assertEqual(iface["seed"]["authorization"]["first_step"],
                         "prepare and run the bounded job with its useful support")
        first = text.splitlines()[0]
        self.assertIn(f"QUICK PROGRAM {oc_common.QUICK_PAGE} (not INIT)", first)
        self.assertIn("Its job is [ap:JOB001]: that note is the contract, first worker's prompt and result; the "
                      f"Conductor supplies useful support under {oc_common.QUICK_PAGE}.", first)

    def test_a_program_without_profile_quick_is_not_quick(self):
        other = "```yaml\npolicy:\n  profile: minimal\n  working_directory: /x\n```\n"
        self.assertIsNone(oc_common.quick_policy(other))
        self.assertIsNone(oc_common.quick_policy("no yaml at all"))

    def test_a_promoted_root_is_full_and_keeps_its_registry_and_map(self):
        # Promotion in place ([ap:XUWU84]): the policy fence becomes an ordinary StageConfiguration and quick_state
        # becomes quick_history; the program_interface fence is untouched.
        def promote(text):
            return text.replace("  profile: quick\n", "  profile: minimal\n").replace("quick_state:\n", "quick_history:\n")
        promoted = promote(note())
        self.assertIsNone(oc_common.quick_policy(promoted))           # every later launch composes INIT's ignition
        block = oc_common.extract_yaml_block(promoted, "policy")
        self.assertEqual(block["policy"]["profile"], "minimal")
        self.assertIn("quick_history", block)
        iface, rows = registry_from_note(promoted)
        self.assertEqual((iface["seed"]["kind"], len(rows)), ("quick", 1))
        oc_launch._sessions_block(promoted)                           # must not raise
        self.assertEqual(_policy_maps(promoted), ["[ap:K8FSEV]"])   # a fork keeps the map cross-check
        self.assertEqual(_policy_maps(promote(note(map_handles=[]))), [])
        self.assertEqual(_policy_maps("no yaml at all"), [])
        maps = ["[ap:K8FSEV]", "[ap:MAP002]"]
        self.assertEqual(_policy_maps(promote(note(map_handles=maps))), maps)


class Ignition(unittest.TestCase):
    def test_first_session_names_page_root_and_job(self):
        s = oc_launch.compose_quick_ignition("[ap:ROOT01]", "[ap:JOB001]", False, 1, False)
        self.assertEqual(s, f"You are the CONDUCTOR. Read {oc_common.QUICK_PAGE} and follow it. Quick program at "
                            "[ap:ROOT01]; its job is [ap:JOB001]. Read all three in full, in one parallel batch. "
                            "Registry session number 001. human_present: false.")

    def test_resume(self):
        s = oc_launch.compose_quick_ignition("[ap:ROOT01]", "[ap:JOB001]", True, 2, False)
        self.assertIn("Resuming quick program at [ap:ROOT01]; its job is [ap:JOB001].", s)
        self.assertIn("Registry session number 002.", s)

    def test_without_a_job_handle(self):
        s = oc_launch.compose_quick_ignition("[ap:ROOT01]", None, True, 3, False)
        self.assertIn("Resuming quick program at [ap:ROOT01]. Registry session number 003.", s)

    def test_names_the_quick_page_root_and_job_never_init(self):
        for resume in (False, True):
            s = oc_launch.compose_quick_ignition("[ap:ROOT01]", "[ap:JOB001]", resume, 1, False)
            for handle in (oc_common.QUICK_PAGE, "[ap:ROOT01]", "[ap:JOB001]"):
                self.assertIn(handle, s)
            self.assertNotIn(oc_common.IGNITION_ROOT, s)
            self.assertNotIn("INIT", s)

    def test_a_deepseek_conductor_carries_its_model_stamp(self):
        # QUICK PROGRAM's *Your model* section routes from this trailing sentence (Conductor -001's extension,
        # [desk:DR-20261205-184]): without it a quick DeepSeek Conductor never reaches its block.
        s = oc_launch.compose_quick_ignition("[ap:ROOT01]", "[ap:JOB001]", False, 1, False,
                                             "opendesign/deepseek-v4.1-flash", "max")
        self.assertTrue(s.endswith(" Your model: DeepSeek (opendesign/deepseek-v4.1-flash, max); harness: OpenCode."))

    def test_no_model_stamps_nothing_and_keeps_todays_bytes(self):
        bare = ("You are the CONDUCTOR. Read " + oc_common.QUICK_PAGE + " and follow it. Quick program at "
                "[ap:ROOT01]; its job is [ap:JOB001]. Read all three in full, in one parallel batch. "
                "Registry session number 001. human_present: false.")
        self.assertEqual(oc_launch.compose_quick_ignition("[ap:ROOT01]", "[ap:JOB001]", False, 1, False), bare)
        self.assertEqual(oc_launch.compose_quick_ignition("[ap:ROOT01]", "[ap:JOB001]", False, 1, False, None, None),
                         bare)


@pytest.mark.parametrize("brief", [None, "[ap:BRIEF1]"])
@pytest.mark.parametrize("maps", [[], ["[ap:K8FSEV]", "[ap:MAP002]"]])
def test_full_root_note_is_the_ready_job_seed_and_only_the_policy_stub(brief, maps):
    text = note(full=True, brief=brief, map_handles=maps, row="IMPL.primary", skyview="[ap:SKY001]",
                launcher={"conversation": "ses_fork", "kind": "session", "fork": True, "stamp": "335"})
    interface, rows = registry_from_note(text)
    seed = interface["seed"]
    assert text.splitlines()[0] == (
        "Job-seeded program: its Conductor writes this program's StageConfiguration from the job [ap:JOB001] "
        "(🌱 Seed module [ap:E4T3JZ], *At a seed acceptance*); INIT [ap:QE4RXD] governs.")
    assert seed == {
        "state": "ready", "kind": "job", "skyview": {"handle": "[ap:SKY001]", "revision": 1},
        **({"brief": {"handle": brief, "revision": 1}} if brief else {}),
        "stage_configuration": {"handle": "[ap:ROOT01]", "revision": 1},
        "launcher": {"session": "ses_fork", "kind": "fork"},
        "authorization": {"by": "Dan", "record": AUTH, "first_step": "write this program's StageConfiguration from "
                          "its job (Seed module, At a seed acceptance), then its first authorized step"},
        "acceptance_record": None}
    assert interface["seeded_by"] == "a4601724-2b0f-4806-b976-e36e3580b081"
    assert interface["seal"] is None
    assert "sessions_archive" not in interface and "sessions_archive_version" not in interface
    assert rows == [{"number": 1, "opencode_session_id": None, "entry_action": "seeded", "human_present": False,
                     "authority": AUTH, "state": "registered", "report": None, "briefs": [brief] if brief else []}]
    assert oc_common.extract_yaml_block(text, "policy") == {"policy": {
        "program": "[ap:ROOT01]", "profile": "minimal", "seed_stub": True, "fixtures": "root-note",
        "job": "[ap:JOB001]",
        "map": maps[0] if maps else None, "maps": maps, "row": "IMPL.primary", "demand": {"shape": "full"},
        "authority": AUTH, "accepted": None}}
    assert oc_common.quick_policy(text) is None
    assert text.count("```yaml") == 2 and "quick_state:" not in text and "continuations:" not in text
    oc_launch._sessions_block(text)


@pytest.mark.parametrize("who,kind", [
    ({}, "unknown"), ({"conversation": None, "kind": "manager"}, "unknown"),
    ({"conversation": "cc-caller", "kind": "session", "fork": True}, "fork"),
    *[({"conversation": "ses_caller", "kind": k}, k) for k in ("manager", "conductor", "session")],
    *[({"conversation": "ses_caller", "kind": k}, "worker") for k in ("worker", "lead seat", "helper")],
    ({"conversation": "ses_caller", "kind": "inbox"}, "session"),
])
def test_full_seed_records_only_the_callers_session_and_mapped_kind(who, kind):
    seed = registry_from_note(note(full=True, launcher=who))[0]["seed"]
    assert seed["launcher"] == {"session": who.get("conversation"), "kind": kind}
    assert "skyview" not in seed and "brief" not in seed


@pytest.fixture
def full_launch(tmp_path, monkeypatch):
    """Use real root/job/Brief/note/card ordering and root composition; fake only I/O and admission boundaries."""
    from types import SimpleNamespace
    import oc_allocator_queue
    import oc_managers
    import oc_seat_posture
    events, captures, notes, commands, runtime_calls = [], [], [], [], []
    job = tmp_path / "job.md"
    job.write_text("\n## Task\nKeep this job verbatim. $58 `words`\n\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text('\n## Dan\'s words\n"Show me the shape first." $58 `words`\n\n', encoding="utf-8")
    who = {"conversation": "ses_fork", "kind": "session", "fork": True}

    class WF:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass

    async def check(a, text):
        assert text == (job.read_text() if a.job != "-" else "job from stdin")
        return {"parent": {"uuid": "parent-uuid"}, "maps": ["[ap:K8FSEV]"], "skyview": "[ap:SKY001]"}

    async def call(wf, family, verb, params):
        if verb == "dock.create":
            events.append("root")
            assert params == {"name": "PROGRAM · full test", "parent_handle": "[ap:DOCK01]", "local": True,
                              "extra_tags": oc_quick.ROOT_TAGS}
            return {"detail": {"root_node_ids": ["root-uuid"]}}
        if verb == "point.assign_id":
            assert params["ap_id"] == "auto" and "record_kind" not in params
            events.append("ap")
            return {"ap_id": "[ap:ROOT01]"}
        if verb == "point.capture":
            captures.append(params)
            which = "job" if len(captures) == 1 else "brief"
            assert params["ap_id"] == "auto" and "record_kind" not in params
            events.append(which)
            return {"ap_id": "[ap:JOB001]" if which == "job" else "[ap:BRIEF1]"}
        assert (family, verb) == ("node", "edit")
        assert params["node_handle"] == "[ap:ROOT01]"
        events.append("root note")
        notes.append(params["note"])
        return {"success": True}

    async def card(wf, root, **kwargs):
        assert kwargs["kind"] == "full" and kwargs["purpose"] == "Why Dan wants it."
        events.append("card")

    async def queue(*args, **kwargs):
        events.append("queue")

    def caller():
        events.append("caller")
        return who

    def runtimes(*args, **kwargs):
        runtime_calls.append((args, kwargs))

    def conductor(cmd, **kwargs):
        events.append("conductor")
        commands.append(cmd)
        return result

    import oc_receipt
    _rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "ok", session="ses_conductor", agent="conductor", root="[ap:ROOT01]", row=1,
        allocation="created", ignited=True, bound=True))
    result = SimpleNamespace(returncode=0, stdout=f"sid: ses_conductor\n{_rec}\n", stderr="")
    monkeypatch.setattr(oc_quick, "Workflowy", WF)
    monkeypatch.setattr(oc_quick, "wf_call", call)
    monkeypatch.setattr(oc_quick, "write_birth", card)
    monkeypatch.setattr(oc_quick, "check", check)
    monkeypatch.setattr(oc_quick, "check_runtimes", runtimes)
    monkeypatch.setattr(oc_quick, "primary_manager_session", lambda: "335")
    monkeypatch.setattr(oc_managers, "caller_identity", caller)
    monkeypatch.setattr(oc_allocator_queue, "event", queue)
    monkeypatch.setattr(oc_seat_posture, "posture_lines", lambda *a, **k: [])
    monkeypatch.setattr(oc_quick.subprocess, "run", conductor)
    monkeypatch.setattr(oc_seat, "start_quick", lambda **kw: pytest.fail("a full launch starts no worker"))
    monkeypatch.setattr(oc_seat, "start_quick_fork", lambda **kw: pytest.fail("a full launch starts no fork worker"))
    argv = ["oc_quick.py", "--full", "--parent", "[ap:DOCK01]", "--title", "full test", "--job", str(job),
            "--authority", AUTH, "--purpose", "Why Dan wants it.", "--row", "IMPL.primary"]

    def run(*flags):
        monkeypatch.setattr(sys, "argv", argv + list(flags))
        return oc_quick.main()

    return SimpleNamespace(run=run, argv=argv, events=events, captures=captures, notes=notes, commands=commands,
                           runtimes=runtime_calls, job=job, brief=brief, who=who, result=result)


@pytest.mark.parametrize("with_brief", [False, True])
def test_full_launch_writes_records_in_order_and_starts_only_the_init_conductor(full_launch, capsys, with_brief):
    f = full_launch
    assert f.run(*(["--brief-file", str(f.brief)] if with_brief else []),
                 "--queue-note", "Dan wants it soon.") == 0
    assert f.events == ["caller", "root", "ap", "job"] + (
        ["brief"] if with_brief else []) + ["queue", "root note", "card", "conductor"]
    assert f.captures[0] == {"parent_handle": "root-uuid", "name": "📋 Job · full test", "content": f.job.read_text(),
                             "ap_id": "auto", "tags": ["prog-spec--expand"]}
    if with_brief:
        assert f.captures[1] == {"parent_handle": "root-uuid",
            "name": "📨 Brief · full test · shape · for -001 · rev 1", "content": f.brief.read_text(),
            "ap_id": "auto", "tags": ["prog-brief--expand"]}
    cmd = f.commands[0]
    assert cmd[cmd.index("--name") + 1] == "full test" and "--quick" not in cmd and "--seeded" in cmd
    assert ("--brief" in cmd) == with_brief
    if with_brief:
        assert cmd[cmd.index("--brief") + 1] == "[ap:BRIEF1]"
    seed, rows = registry_from_note(f.notes[0])
    assert seed["seed"]["launcher"] == {"session": "ses_fork", "kind": "fork"}
    assert rows[0]["briefs"] == (["[ap:BRIEF1]"] if with_brief else [])
    assert f.runtimes[0][0] == (None, oc_quick.DEFAULT_MODEL, oc_quick.DEFAULT_VARIANT)
    out = capsys.readouterr().out
    assert "FULL PROGRAM LAUNCHED · full test" in out
    assert "Board row: the Manager adds it (a full program)" in out
    assert out.rstrip().splitlines()[-1].startswith("🛎️")
    assert "=" * 40 not in out and "authority:" not in out and len(out.encode("utf-8")) < 800


@pytest.fixture
def birth_launch(tmp_path, monkeypatch, _private_engine_store):
    """Exercise the real launch and card writers with an in-memory Workflowy transport and migrated CardsStore."""
    from types import SimpleNamespace
    import oc_card
    import oc_managers
    import oc_receipt
    import oc_seat_posture
    import program_cards
    from engine.prog import ProgRecords, ensure as ensure_prog
    from engine.prog import cards as cards_mod, reports as reports_mod
    from engine.store import Store

    with Store.open() as store:
        ensure_prog(store)
        cards_mod.ensure(store)
        reports_mod.ReportsStore(store)
        ProgRecords(store).mark_migrated(at=1_796_000_000.0)
        with store.write("prog") as tx:
            tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)",
                       ("1796000000.0",))

    root_id = "01234567-89ab-cdef-0123-456789abcdef"
    root, children, events, warnings = {}, [], [], []
    failure = None
    cards = program_cards.ProgramCards(tmp_path / "cards", tmp_path / "locks", warn=warnings.append)
    monkeypatch.setattr(oc_card, "ProgramCards", lambda: cards)

    class Workflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def call(self, family, verb, params):
            if (family, verb) == ("anchor", "dock.create"):
                root.update(id=root_id, name=params["name"], note="")
                events.append("root")
                answer = {"detail": {"root_node_ids": [root_id]}}
            elif (family, verb) == ("anchor", "point.assign_id"):
                root["name"] = "[ap:ROOT01] " + root["name"]
                events.append("ap")
                answer = {"ap_id": "[ap:ROOT01]"}
            elif (family, verb) == ("node", "edit"):
                assert params["node_handle"] == "[ap:ROOT01]"
                events.append("root write")
                if failure == "root":
                    return json.dumps({"success": False, "error": {"code": "injected", "message": "root refused"}})
                root["note"] = params["note"]
                await asyncio.sleep(0)
                events.append("root acknowledged")
                answer = {"success": True}
            elif (family, verb) == ("node", "scry"):
                events.append("card read")
                answer = {"root": dict(root), "children": [dict(row) for row in children],
                          "export_root_children_status": "complete"}
            elif (family, verb) == ("anchor", "point.capture"):
                tags = [str(tag) for tag in params.get("tags") or ()]
                kind = ("card" if "prog-card" in tags else
                        "brief" if any(tag.startswith("prog-brief") for tag in tags) else "job")
                assert params["ap_id"] == "auto" and "record_kind" not in params
                events.append(kind)
                if kind == "card" and failure in ("card", "unknown card"):
                    code = "upstream_outcome_unknown" if failure == "unknown card" else "injected"
                    return json.dumps({"success": False, "error": {"code": code, "message": "card refused"}})
                core = {"card": "CARD01", "brief": "BRIEF1"}.get(kind, "JOB001")
                ident = {"card": "11111111", "brief": "22222222"}.get(kind, "33333333") + root_id[8:]
                children.append({"id": ident, "name": f"[ap:{core}] {params['name']}",
                                 "note": params["content"], "parent_id": root_id})
                answer = {"success": True, "ap_id": f"[ap:{core}]", "detail": {"root_node_ids": [ident]}}
            elif (family, verb) == ("node", "move"):
                assert params["parent_handle"] == root_id and params["position"] == "top"
                row = next(row for row in children if row["id"] == params["node_handle"])
                children.remove(row)
                children.insert(0, row)
                events.append("card first")
                answer = {"success": True}
            elif (family, verb) == ("node", "export"):
                answer = {"nodes": [dict(row) for row in children if row["id"] == params["node_handle"]]}
            else:
                raise AssertionError((family, verb, params))
            return json.dumps(answer)

    async def check(*args):
        return {"parent": {"uuid": "parent-uuid"}, "maps": [], "skyview": None}

    def worker(**kwargs):
        events.append("worker")
        return "ses_worker"

    def conductor(*args, **kwargs):
        events.append("conductor")
        receipt = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session="ses_conductor", agent="conductor", root="[ap:ROOT01]", row=1,
            allocation="created", ignited=True, bound=True))
        return SimpleNamespace(returncode=0, stdout=receipt + "\n", stderr="")

    monkeypatch.setattr(oc_quick, "Workflowy", Workflowy)
    monkeypatch.setattr(oc_quick, "check", check)
    monkeypatch.setattr(oc_quick, "check_runtimes", lambda *a, **k: None)
    monkeypatch.setattr(oc_quick, "primary_manager_session", lambda: "379")
    monkeypatch.setattr(oc_quick, "resolve_sid", lambda *a: "ses_manager")
    monkeypatch.setattr(oc_quick, "oc_messages", lambda *a: LaunchOrder.MSGS)
    monkeypatch.setattr(oc_seat, "session_of", lambda *a: {"model": {"providerID": "openai", "id": "gpt-6.1-sol"}})
    monkeypatch.setattr(oc_seat, "refuse_claude_fork", lambda *a: None)
    monkeypatch.setattr(oc_seat, "start_quick", worker)
    monkeypatch.setattr(oc_seat, "start_quick_fork", worker)
    monkeypatch.setattr(oc_managers, "caller_identity", lambda: {"conversation": "ses_manager", "kind": "manager"})
    monkeypatch.setattr(oc_seat_posture, "posture_lines", lambda *a, **k: [])
    monkeypatch.setattr(oc_quick.subprocess, "run", conductor)
    job = tmp_path / "job.md"
    job.write_text("## Task\nKeep the launch records in order.\n")
    brief = tmp_path / "brief.md"
    brief.write_text("Show me the shape first.")

    def run(shape, *, fail=None, dry=False):
        nonlocal failure
        failure = fail
        flags = ["--full"] if shape.startswith("full") else ["--route", shape]
        if shape == "full brief":
            flags += ["--brief-file", str(brief)]
        if shape == "fork":
            flags += ["--fork-from", "ses_manager"]
        argv = ["--parent", "[ap:PARENT]", "--title", "Birth order", "--job", str(job),
                "--authority", AUTH, "--purpose", "Why Dan wants it.", "--row", "IMPL.primary", "--no-map",
                "--json", *flags, *(["--dry-run"] if dry else [])]
        return oc_quick.main(argv)

    return SimpleNamespace(run=run, root=root, children=children, events=events, warnings=warnings, cards=cards)


@pytest.mark.parametrize("shape", ["fresh", "fork", "scouted", "full", "full brief"])
def test_birth_card_reads_the_acknowledged_canonical_root_and_stays_first(birth_launch, capsys, shape):
    f = birth_launch
    assert f.run(shape) == 0
    assert f.events.index("root acknowledged") < f.events.index("card read") < f.events.index("card")
    assert f.events.index("card first") < f.events.index("conductor")
    assert f.children[0]["name"].startswith("[ap:CARD01] 📇 Card")
    assert len(f.children) == (3 if shape == "full brief" else 2)
    interface, rows = registry_from_note(f.root["note"])
    assert interface["schema_version"] == 1 and rows[0]["state"] == "registered"
    assert interface["seed"]["kind"] == ("job" if shape.startswith("full") else "quick")
    assert (interface["seed"]["state"] == "ready") == shape.startswith("full")
    assert rows[0]["briefs"] == (["[ap:BRIEF1]"] if shape == "full brief" else [])
    assert f.cards.load("[ap:ROOT01]")["kind"] == ("full" if shape.startswith("full") else "quick")
    assert f.warnings == []
    out = capsys.readouterr().out
    assert "missing program_interface block" not in out
    receipt = json.loads(out.strip().splitlines()[-1])
    assert receipt["outcome"] == "ok" and receipt["session"] == "ses_conductor"
    assert receipt["bound"] is True and receipt["ignited"] is True


@pytest.mark.parametrize("shape", ["fresh", "fork", "scouted", "full", "full brief"])
def test_birth_order_dry_run_writes_nothing(birth_launch, capsys, shape):
    assert birth_launch.run(shape, dry=True) == 0
    assert birth_launch.events == [] and birth_launch.children == []
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "program_interface:" in out and "📇 Card" in out
    assert json.loads(out.strip().splitlines()[-1])["outcome"] == "dry_run"


@pytest.mark.parametrize("shape", ["fresh", "full brief"])
def test_root_write_failure_never_publishes_the_birth_card(birth_launch, capsys, shape):
    assert birth_launch.run(shape, fail="root") != 0
    assert "root write" in birth_launch.events
    assert "root acknowledged" not in birth_launch.events and "card read" not in birth_launch.events
    assert "card" not in birth_launch.events and "conductor" not in birth_launch.events
    assert birth_launch.cards.load("[ap:ROOT01]") is None
    receipt = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert receipt["outcome"] == "failed" and receipt["bound"] is None


@pytest.mark.parametrize("shape", ["fresh", "full brief"])
@pytest.mark.parametrize("failure", ["card", "unknown card"])
def test_birth_card_failure_keeps_root_job_and_conductor_and_existing_recovery(birth_launch, capsys, shape, failure):
    f = birth_launch
    assert f.run(shape, fail=failure) == 0
    assert registry_from_note(f.root["note"])[0]["schema_version"] == 1
    assert all(not row["name"].startswith("[ap:CARD01]") for row in f.children)
    assert any(row["name"].startswith("[ap:JOB001]") for row in f.children)
    assert f.events[-1] == "conductor"
    out = capsys.readouterr().out
    if failure == "card":
        assert "card write failed" in out and "Repair: oc.sh card" in out and "[ap:ROOT01]" in out
    else:
        assert "Read back the card before retrying its write." in out and "Repair:" not in out
    assert "missing program_interface block" not in out and f.warnings == []
    assert json.loads(out.strip().splitlines()[-1])["outcome"] == "ok"


def test_full_dry_run_prints_job_brief_card_stub_and_existing_ignition_without_writes(full_launch, capsys):
    f = full_launch
    assert f.run("--brief-file", str(f.brief), "--dry-run") == 0
    assert f.events == ["caller"] and not f.commands
    out = capsys.readouterr().out
    for text in ("📇 Card · full test", "📋 Job · full test (",
                 "📨 Brief · full test · shape · for -001 · rev 1 (", "    kind: job", "  profile: minimal",
                 "no worker starts at launch", "DRY RUN — nothing written"):
        assert text in out
    assert f.job.read_text() not in out and f.brief.read_text() not in out
    assert oc_launch.compose_ignition("[ap:‹ROOT›]", False, 1, False, ["[ap:‹BRIEF›]"],
                                      oc_quick.DEFAULT_MODEL, oc_quick.DEFAULT_VARIANT) in out


@pytest.mark.parametrize("flag,value", [
    ("--route", "fresh"), ("--fork-from", "ses_mgr"), ("--before", "msg_1"), ("--worker", "quick-sol61-high"),
    ("--worker-speed", "standard"), ("--worker-thinking", "high")])
def test_full_refuses_worker_and_route_flags_before_any_write(full_launch, flag, value, capsys):
    with pytest.raises(SystemExit) as e:
        full_launch.run(flag, value)
    assert e.value.code == 2 and flag in capsys.readouterr().err
    assert full_launch.events == [] and full_launch.runtimes == []


def test_brief_file_without_full_is_flag_misuse(full_launch, capsys):
    full_launch.argv.remove("--full")
    with pytest.raises(SystemExit) as e:
        full_launch.run("--route", "fresh", "--brief-file", str(full_launch.brief))
    assert e.value.code == 2 and "--brief-file" in capsys.readouterr().err
    assert full_launch.events == []


def test_quick_still_requires_route(full_launch, capsys):
    full_launch.argv.remove("--full")
    with pytest.raises(SystemExit) as e:
        full_launch.run()
    assert e.value.code == 2 and "--route" in capsys.readouterr().err


@pytest.mark.parametrize("contents", ["", " \n\t"])
def test_full_refuses_empty_brief_before_any_write(full_launch, contents):
    full_launch.brief.write_text(contents)
    with pytest.raises(SystemExit, match=r"❌ --brief-file .*empty.*nothing written"):
        full_launch.run("--brief-file", str(full_launch.brief))
    assert full_launch.events == [] and full_launch.runtimes == []


def test_full_refuses_unreadable_brief_before_any_write(full_launch):
    with pytest.raises(SystemExit, match=r"❌ --brief-file .*not found.*nothing written"):
        full_launch.run("--brief-file", str(full_launch.brief) + ".missing")
    assert full_launch.events == []


def test_full_refuses_job_and_brief_sharing_stdin(full_launch, capsys):
    full_launch.argv[full_launch.argv.index("--job") + 1] = "-"
    with pytest.raises(SystemExit) as e:
        full_launch.run("--brief-file", "-")
    assert e.value.code == 2 and "--job -" in capsys.readouterr().err and full_launch.events == []


def test_full_reads_brief_from_stdin_without_parsing_its_words(full_launch, monkeypatch):
    words = "\nnot YAML: [ or a template $58 `exact words`\n\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(words))
    assert full_launch.run("--brief-file", "-") == 0
    assert full_launch.captures[1]["content"] == words


def test_full_unconfirmed_conductor_prints_one_relaunch_with_brief_and_no_quick(full_launch, capsys):
    full_launch.result.returncode, full_launch.result.stdout = 1, ""
    assert full_launch.run("--brief-file", str(full_launch.brief)) == 1
    out = capsys.readouterr().out
    assert "FULL PROGRAM CREATED, CONDUCTOR NOT CONFIRMED · full test" in out
    again = oc_quick.relaunch_command("[ap:ROOT01]", oc_quick.DEFAULT_MODEL, oc_quick.DEFAULT_VARIANT,
                                      AUTH, "full test", full=True, brief="[ap:BRIEF1]")
    assert out.count(again) == 1 and "--quick" not in again and "--brief" in again


def test_full_runtime_admission_never_reads_a_worker(monkeypatch):
    monkeypatch.setattr(oc_seat, "agent_model", lambda *a: pytest.fail("no worker"))
    monkeypatch.setattr(oc_seat, "seat_backend", lambda *a: pytest.fail("no worker"))
    with patch.object(oc_quick, "validate_claude_conductor") as claude, \
         patch.object(oc_seat, "validate_quick_runtime") as native:
        assert oc_quick.check_runtimes(None, "anthropic/claude-opus-5-5", "xhigh") is None
        claude.assert_called_once_with("anthropic/claude-opus-5-5", "xhigh", dry_run=False)
        native.assert_not_called()
        oc_quick.check_runtimes(None, "openai/gpt-6.1-sol", "high")
        native.assert_called_once_with(parse_model_ref("openai/gpt-6.1-sol#high"))


@pytest.mark.parametrize("effort", ["xhigh", "high"])
def test_native_worker_runtime_admission_uses_the_host_not_an_installed_agent(monkeypatch, effort):
    import oc_agy
    seen = []
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: seen.append(kw) or object())
    monkeypatch.setattr(oc_seat, "agent_model", lambda *_a: pytest.fail("native alias has no agent file"))
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda *_a, **_k: pytest.fail("not an OpenCode worker"))
    monkeypatch.setattr(oc_quick, "validate_claude_conductor", lambda *_a, **_k: None)
    assert oc_quick.check_runtimes(f"quick-neon-{effort}", "anthropic/claude-opus-5-5", "xhigh") == "antigravity"
    assert seen == [{"wait": False}]


@pytest.mark.parametrize("effort", ["xhigh", "high"])
def test_antigravity_conductor_admission_probes_host_skips_opencode_catalog_and_refuses_bad_choice(
        monkeypatch, capsys, effort):
    import oc_agy
    import oc_backend
    seen = []
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: seen.append(kw) or object())
    opencode_calls = []
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: opencode_calls.append((ref, kw)))
    # Full program (no worker) with Neon Conductor: admits via agy_launch_choice + oc_agy.connect, zero OpenCode catalog calls
    assert oc_quick.check_runtimes(None, "antigravity/gemini-4-neon", effort) is None
    assert seen == [{"wait": False}] and opencode_calls == []
    # Quick program with OpenCode worker + Neon Conductor: only worker hits OpenCode catalog
    assert oc_quick.check_runtimes("quick-sol61-fast-high", "antigravity/gemini-4-neon", effort) == "opencode"
    assert len(opencode_calls) == 1 and opencode_calls[0][1]["agent"] == "quick-sol61-fast-high"
    # Unsupported variant is refused loudly before OpenCode catalog
    opencode_calls.clear()
    with pytest.raises(SystemExit) as refused:
        oc_quick.check_runtimes(None, "antigravity/gemini-4-neon", "low")
    assert refused.value.code == oc_backend.EXIT_ERROR and opencode_calls == []
    assert "gemini-4-neon" in capsys.readouterr().err
    # Failed host probe refuses loudly with EXIT_NO_HOST, never falls back to OpenCode
    def absent(**_kw):
        raise oc_backend.SeatError("❌ the running host does not expose the fresh Antigravity worker interface.",
                                   oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_agy, "connect", absent)
    with pytest.raises(SystemExit) as failed_probe:
        oc_quick.check_runtimes(None, "antigravity/gemini-4-neon", "xhigh")
    assert failed_probe.value.code == oc_backend.EXIT_NO_HOST and opencode_calls == []
    assert "Antigravity" in capsys.readouterr().err


def test_launch_result_recognises_every_conductor_id_and_rejects_prose():
    import oc_receipt
    agy = "agy-12345678-1234-4234-8234-1234567890ab"
    cc = "cc-12345678-1234-4234-8234-1234567890ab"
    for sid in (agy, cc, "ses_abc123"):
        confirmed = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session=sid, allocation="created", ignited=True, bound=True))
        got_confirmed, got_created, display, rec = oc_quick.launch_result(f"LAUNCHED · ⚡ test\n{confirmed}\n")
        assert got_confirmed == sid and got_created is None and display.strip() == "LAUNCHED · ⚡ test" and rec["session"] == sid
        unconfirmed = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "failed", session=sid, allocation="created", ignited=False, bound=False))
        got_confirmed, got_created, _, _ = oc_quick.launch_result(f"CREATED {sid}\n{unconfirmed}\n")
        assert got_confirmed is None and got_created == sid
    # Prose-only output without a Contract C receipt never confirms or claims creation.
    assert oc_quick.launch_result(f"LAUNCHED · ⚡ test\n  sid: {agy}\n")[:2] == (None, None)
    assert oc_quick.launch_result(f"CREATED {agy}  title: 't'\n")[:2] == (None, None)


def test_antigravity_conductor_dry_run_and_real_launch_invoke_oc_launch_and_confirm_agy_sid(tmp_path, monkeypatch):
    import oc_agy
    import oc_seat_posture
    agy = "agy-12345678-1234-4234-8234-1234567890ab"
    job = tmp_path / "job.md"
    job.write_text("## Task\nCheck Neon Conductor launch.\n", encoding="utf-8")
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: object())
    monkeypatch.setattr(oc_seat_posture, "posture_lines", lambda *a, **k: [])

    async def fake_check(a, text):
        return {"parent": {"uuid": "parent-uuid"}, "maps": [], "skyview": None}

    async def fake_home(a, text):
        return "[ap:ROOT01]", "root-uuid", "[ap:JOB001]"

    async def fake_write(root, text, **kw):
        return None

    seen_cmds = []

    def fake_run(cmd, **kw):
        import oc_receipt
        seen_cmds.append(cmd)
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session=agy, agent="conductor", root="[ap:ROOT01]", row=1,
            allocation="created", ignited=True, bound=True))
        return argparse.Namespace(returncode=0, stdout=f"LAUNCHED · neon-check\n  sid: {agy}\n{rec}\n", stderr="")

    monkeypatch.setattr(oc_quick, "check", fake_check)
    monkeypatch.setattr(oc_quick, "primary_manager_session", lambda: "362")
    monkeypatch.setattr(oc_quick, "create_home", fake_home)
    monkeypatch.setattr(oc_quick, "write_root", fake_write)
    monkeypatch.setattr(oc_quick.subprocess, "run", fake_run)

    base_argv = ["oc_quick.py", "--full", "--parent", "[ap:DOCK01]", "--title", "neon-check",
                 "--job", str(job), "--row", "IMPL.primary", "--authority", AUTH,
                 "--purpose", "Check Neon Conductor launch.", "--no-map",
                 "--model", "antigravity/gemini-4-neon", "--variant", "xhigh"]

    # Dry run succeeds after admitting via agy_launch_choice + prompt composition + oc_agy.connect
    out = io.StringIO()
    monkeypatch.setattr(sys, "argv", base_argv + ["--dry-run"])
    with contextlib.redirect_stdout(out):
        assert oc_quick.main() == 0
    assert "Conductor antigravity/gemini-4-neon#xhigh" in out.getvalue() and "DRY RUN" in out.getvalue()
    assert not seen_cmds

    # Non-dry-run invokes oc_launch.py with antigravity/gemini-4-neon and confirms the agy- sid
    out = io.StringIO()
    monkeypatch.setattr(sys, "argv", base_argv)
    with contextlib.redirect_stdout(out):
        assert oc_quick.main() == 0
    assert len(seen_cmds) == 1
    assert "--model" in seen_cmds[0] and "antigravity/gemini-4-neon" in seen_cmds[0]
    assert "--variant" in seen_cmds[0] and "xhigh" in seen_cmds[0]
    assert "--json" in seen_cmds[0]
    assert f"Conductor {agy}" in out.getvalue()
    assert "FULL PROGRAM LAUNCHED · neon-check" in out.getvalue()


class LaunchOrder(unittest.TestCase):
    """main's order of writes and starts: fork and fresh start the primary worker before the Conductor; scouted leaves
    it to the Conductor. Every Workflowy, session and subprocess step is stubbed."""
    CONDUCTOR = "cc-12345678-1234-1234-1234-123456789abc"
    MSGS = [{"type": "user", "id": "u1"}, {"type": "assistant", "id": "a1"}]

    def launch(self, route: str, title: str = "t", worker_agent: str | None = None) -> tuple[list[str], str, int]:
        events, notes = [], []

        async def check(a, job_text):
            return {"parent": {"uuid": "a4601724-2b0f-4806-b976-e36e3580b081"}, "board": None, "maps": []}

        async def create_home(a, job_text):
            self.assertEqual(a.title, title)
            events.append("home")
            return "[ap:ROOT01]", "root-uuid", "[ap:JOB001]"

        async def write_root(root, text, **kwargs):
            events.append("root_note")
            notes.append(text)
            return False

        def worker(**kw):
            self.assertEqual(kw["title"], title)
            events.append("worker")
            return "agy-12345678-1234-4234-8234-123456789abc" if worker_agent == "quick-neon-xhigh" else "ses_worker"

        def conductor(cmd, **kw):
            import oc_receipt
            self.assertEqual(cmd[cmd.index("--name") + 1], f"⚡ {title}")
            events.append("conductor")
            rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
                "ok", session=self.CONDUCTOR, agent="conductor", root="[ap:ROOT01]", row=1,
                allocation="created", ignited=True, bound=True))
            return argparse.Namespace(returncode=0, stdout=f"sid: {self.CONDUCTOR}\n{rec}\n", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / "job.md"
            job.write_text("## Task\nthree rows instead of two\n", encoding="utf-8")
            argv = ["oc_quick.py", "--parent", "[ap:DOCK01]", "--title", title, "--job", str(job), "--route", route,
                    "--authority", AUTH, "--purpose", "Why Dan wants it.", "--board", "", "--row", "RESEARCH.measure"] + (["--fork-from", "ses_mgr"] if route == "fork" else [])
            if worker_agent:
                argv += ["--worker", worker_agent]
            with patch.object(sys, "argv", argv), patch.object(oc_quick, "check_runtimes"), \
                 patch.object(oc_quick, "check", check), patch.object(oc_quick, "create_home", create_home), \
                 patch.object(oc_quick, "write_root", write_root), \
                 patch.object(oc_quick, "primary_manager_session", return_value="213"), \
                 patch.object(oc_quick, "resolve_sid", return_value="ses_mgr"), \
                 patch.object(oc_quick, "oc_messages", return_value=self.MSGS), \
                 patch.object(oc_seat, "session_of", return_value={"model": {"providerID": "openai", "id": "gpt-6.1-sol"}}), \
                 patch.object(oc_seat, "refuse_claude_fork"), \
                 patch.object(oc_seat, "start_quick", side_effect=worker), \
                 patch.object(oc_seat, "start_quick_fork", side_effect=worker), \
                 patch.object(oc_quick.subprocess, "run", side_effect=conductor), \
                 contextlib.redirect_stdout(io.StringIO()):
                rc = oc_quick.main()
        return events, notes[0], rc

    def test_fork_and_fresh_start_the_worker_before_the_conductor(self):
        for route in ("fork", "fresh"):
            with self.subTest(route=route):
                events, text, rc = self.launch(route)
                self.assertEqual(rc, 0)
                self.assertEqual(events, ["home", "worker", "root_note", "conductor"])
                _, state = oc_common.quick_policy(text)
                self.assertEqual((state["state"], state["worker_sessions"]), ("running", ["ses_worker"]))

    def test_native_fresh_worker_reaches_start_and_is_recorded_without_an_agent_file(self):
        events, text, rc = self.launch("fresh", worker_agent="quick-neon-xhigh")
        self.assertEqual(rc, 0)
        self.assertEqual(events, ["home", "worker", "root_note", "conductor"])
        _, state = oc_common.quick_policy(text)
        self.assertEqual(state["worker_sessions"], ["agy-12345678-1234-4234-8234-123456789abc"])

    def test_scouted_leaves_the_worker_to_the_conductor(self):
        events, text, rc = self.launch("scouted")
        self.assertEqual(rc, 0)
        self.assertEqual(events, ["home", "root_note", "conductor"])
        _, state = oc_common.quick_policy(text)
        self.assertEqual((state["state"], state["worker_sessions"]), ("seeded", []))

    def test_every_route_passes_the_complete_long_title_to_the_conductor(self):
        title = "Keep the entire program name through fresh, fork and scouted launches without cutting a word"
        for route in ("fresh", "fork", "scouted"):
            with self.subTest(route=route):
                self.assertEqual(self.launch(route, title=title)[2], 0)


class Fork(unittest.TestCase):
    def setUp(self):
        self.body = "\n  Do the one assignment.  \n\n"
        body = self.body

        class SocketNotes:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            async def read_note(self, handle):
                assert handle == "[ap:JOB001]"
                return "[name: not editable] Job", body

        patcher = patch.object(oc_seat, "Workflowy", SocketNotes)
        self.addCleanup(patcher.stop)
        patcher.start()

    def test_boundary_is_the_first_message_after_the_latest_user_message(self):
        msgs = [{"type": "user", "id": "u1"}, {"type": "assistant", "id": "a1"}, {"type": "idle", "id": "i1"},
                {"type": "user", "id": "u2"}, {"type": "assistant", "id": "a2"}, {"type": "assistant", "id": "a3"}]
        self.assertEqual(oc_seat.fork_boundary(msgs), "a2")

    def test_boundary_none_when_nothing_follows(self):
        self.assertIsNone(oc_seat.fork_boundary([{"type": "assistant", "id": "a0"}, {"type": "user", "id": "u1"}]))

    def test_boundary_needs_a_user_message(self):
        with self.assertRaises(ValueError):
            oc_seat.fork_boundary([{"type": "assistant", "id": "a0"}])

    def test_restamp_with_and_without_a_map(self):
        with_map = oc_seat.fork_prompt(sid="ses_f", socket="[ap:JOB001]", program="[ap:ROOT01]", map_handles=["[ap:K8FSEV]"])
        self.assertTrue(with_map.startswith("You are no longer the Manager. You are a QUICK WORKER (session ses_f)"))
        self.assertIn("Your job is the note of [ap:JOB001]", with_map)
        self.assertIn(f"--- your socket's note, as of your start ---\n{self.body}\n--- end of your socket's note ---\n"
                      "Read it again only if you have reason to think it has changed.", with_map)
        self.assertIn("render the current Project Map [ap:K8FSEV] in full", with_map)
        self.assertIn("this piece's own `## Result` in the assigned output", with_map)
        self.assertNotIn("↪ Leg", with_map)
        without = oc_seat.fork_prompt(sid="ses_f", socket="[ap:JOB001]", program="[ap:ROOT01]", map_handles=[])
        self.assertNotIn("Project Map", without)

    def test_restamp_cross_checks_every_map(self):
        maps = ["[ap:K8FSEV]", "[ap:MAP002]"]
        text = oc_seat.fork_prompt(sid="ses_f", socket="[ap:JOB001]", program="[ap:ROOT01]", map_handles=maps)
        for handle in maps:
            self.assertIn(f"render the current Project Map {handle} in full; cross-check its required and", text)


class ManagerFork(unittest.TestCase):
    """The Manager forking itself: `oc_seat quick --fork-from ‹own sid›` with no --before, no --program."""
    MSGS = [{"type": "user", "id": "u1"}, {"type": "assistant", "id": "a1"}, {"type": "idle", "id": "i1"},
            {"type": "user", "id": "u2"}, {"type": "assistant", "id": "a2"}, {"type": "assistant", "id": "a3"}]

    def test_boundary_derived_from_inside_the_running_turn(self):
        self.assertEqual(oc_seat.fork_before(self.MSGS, None, True), "a2")

    def test_no_derivation_when_the_source_is_idle_or_unknown(self):
        for busy in (False, None):
            with self.assertRaises(ValueError):
                oc_seat.fork_before(self.MSGS, None, busy)

    def test_a_given_boundary_is_kept_when_it_is_the_sources(self):
        self.assertEqual(oc_seat.fork_before(self.MSGS, "a1", False), "a1")   # a recorded boundary needs no running turn
        with self.assertRaises(ValueError):
            oc_seat.fork_before(self.MSGS, "msg_elsewhere", True)

    def test_no_stable_boundary_when_nothing_follows_the_request(self):
        with self.assertRaises(ValueError):
            oc_seat.fork_before(self.MSGS[:4], None, True)

    def test_restamp_without_a_program_still_carries_the_map(self):
        with patch.object(oc_seat, "Workflowy", side_effect=OSError("Socket unavailable")):
            p = oc_seat.fork_prompt(sid="ses_f", socket="[ap:JOB001]", program=None, map_handles=["[ap:K8FSEV]"])
        self.assertIn("You are no longer the Manager. You are a QUICK WORKER (session ses_f), forked", p)
        self.assertIn("Your job is the note of [ap:JOB001]: read it in full now. It is your assignment", p)
        self.assertNotIn("as of your start", p)
        self.assertNotIn("for program", p)
        self.assertIn("render the current Project Map [ap:K8FSEV] in full", p)

    def test_before_belongs_to_the_fork_route(self):
        a = argparse.Namespace(fork_from=None, before="a2", map=None, agent="quick-sol61-high", socket="[ap:S]")
        with self.assertRaisesRegex(SystemExit, "--before belongs to the fork route"):
            oc_seat.cmd_quick(a)          # refused before any server or Workflowy call


class Small(unittest.TestCase):
    def test_no_board_writer_remains(self):
        self.assertFalse(hasattr(oc_quick, 'board_row'))

    def test_leading_json_reads_a_report_with_a_diff_after_it(self):
        self.assertEqual(oc_quick.leading_json('{\n "success": true,\n "edits_applied": 1\n}\n\n--- note (before)\n+++'),
                         {"success": True, "edits_applied": 1})
        self.assertIsNone(oc_quick.leading_json("not json"))

    def test_as_ap(self):
        self.assertEqual(oc_quick.as_ap("[ap:K7M2QF]"), "[ap:K7M2QF]")
        self.assertEqual(oc_quick.as_ap("K7M2QF"), "[ap:K7M2QF]")
        self.assertIsNone(oc_quick.as_ap("no anchor point available"))


def _policy_maps(text):
    """The policy fence's maps (W1-F3: the root-note parser moved to oc_common.policy_maps)."""
    block = oc_common.extract_yaml_block(text, "policy") or {}
    return oc_common.policy_maps(block.get("policy") or {})


class ProjectMaps(unittest.TestCase):
    """Real argument parsers and map resolution, with only external I/O stubbed; no live writes or sessions."""
    A, B = "[ap:K8FSEV]", "[ap:MAP002]"
    UUID_A, UUID_B = "aaaaaaaa-1111-1111-1111-111111111111", "bbbbbbbb-2222-2222-2222-222222222222"
    FORMS = (["--map", A, "--map", B], ["--map", A, B], ["--map", f"{A},{B}"],
             ["--map", A, f"{B},{A}", "--map", B])

    def setUp(self):
        self.calls = []
        self.root_note = ""
        owner = self

        class FakeWorkflowy:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def call(self, family, verb, params):
                owner.assertEqual((family, verb), ("node", "resolve"))
                handle = params["node_handle"]
                owner.calls.append(handle)
                rows = {owner.A: (owner.UUID_A, owner.A), "aaaaaaaa": (owner.UUID_A, owner.A),
                        owner.UUID_A: (owner.UUID_A, owner.A), owner.B: (owner.UUID_B, owner.B),
                        "uuid-only": ("cccccccc-3333-3333-3333-333333333333", "no anchor point available"),
                        "[ap:PARENT]": ("parent-uuid", None)}
                if handle not in rows:
                    return json.dumps({"success": True, "match_count": 0})
                uuid, ap_id = rows[handle]
                return json.dumps({"success": True, "match_count": 1, "uuid": uuid, "ap_id": ap_id})

            async def read_note(self, program):
                return "root", owner.root_note

        for module in (oc_quick, oc_seat):
            p = patch.object(module, "Workflowy", FakeWorkflowy)
            p.start()
            self.addCleanup(p.stop)
        self.wf = FakeWorkflowy()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.job = Path(self.tmp.name) / "job.md"
        self.job.write_text("## Task\nchange it\n", encoding="utf-8")

    def quick(self, flags, *, dry=True, route="scouted"):
        argv = ["oc_quick.py", "--parent", "[ap:PARENT]", "--title", "maps", "--job", str(self.job),
                "--route", route, "--authority", AUTH, "--purpose", "Why Dan wants it.", "--board", "", "--row", "RESEARCH.measure"] + list(flags)
        if dry:
            argv.append("--dry-run")
        if route == "fork":
            argv += ["--fork-from", "ses_mgr", "--before", "msg_boundary"]
        out = io.StringIO()
        with patch.object(sys, "argv", argv), patch.object(oc_quick, "check_runtimes") as runtimes, \
             patch.object(oc_quick, "primary_manager_session", return_value=None), \
             patch.object(oc_quick, "create_home", return_value=("[ap:ROOT01]", "root-uuid", "[ap:JOB001]")) as home, \
              patch.object(oc_quick, "write_root", return_value=True) as write, \
             patch.object(oc_seat, "start_quick_fork", return_value="ses_fork") as fork, \
             patch.object(oc_seat, "start_quick") as fresh, \
             patch.object(oc_seat, "refuse_claude_fork"), patch.object(oc_quick, "resolve_sid", return_value="ses_mgr"), \
             patch.object(oc_quick, "oc_messages", return_value=[{"id": "msg_boundary"}]), \
             patch.object(oc_quick.subprocess, "run", return_value=argparse.Namespace(returncode=0,
                          stdout=f"sid: {LaunchOrder.CONDUCTOR}\n" + __import__("oc_receipt").format_receipt(
                              __import__("oc_receipt").build_receipt(
                                  "ok", session=LaunchOrder.CONDUCTOR, agent="conductor", root="[ap:ROOT01]",
                                  row=1, allocation="created", ignited=True, bound=True)) + "\n",
                          stderr="")) as conductor, \
             contextlib.redirect_stdout(out):
            if "missing" in flags:
                with self.assertRaisesRegex(SystemExit, "does not resolve.*nothing written"):
                    oc_quick.main()
                for step in (runtimes, home, write, fork, fresh, conductor):
                    step.assert_not_called()
            else:
                self.assertEqual(oc_quick.main(), 0)
                if dry:
                    for step in (home, write, fork, fresh, conductor):
                        step.assert_not_called()
        return out.getvalue(), write, fork

    def test_one_map_keeps_scalar_record_and_dry_run(self):
        out, _, _ = self.quick(["--map", self.A])
        policy, _ = oc_common.quick_policy(out)
        self.assertEqual((policy["map"], policy["maps"]), (self.A, [self.A]))
        self.assertIn(f"maps {self.A}\n", out)
        self.assertIn("DRY RUN — nothing written", out)

    def test_old_continuations_flag_is_accepted_ignored_and_never_recorded(self):
        out, _, _ = self.quick(["--map", self.A, "--continuations", "2"])
        self.assertIn("--continuations 2 ignored: quick programs have no worker-start cap", out)
        self.assertNotIn("continuations", oc_common.quick_policy(out)[0])
        self.assertIn("DRY RUN — nothing written", out)

    def test_all_accepted_forms_resolve_record_and_print_every_map(self):
        for flags in self.FORMS:
            with self.subTest(flags=flags):
                out, _, _ = self.quick(flags)
                policy, _ = oc_common.quick_policy(out)
                self.assertEqual(policy["map"], self.A)
                self.assertEqual(policy["maps"], [self.A, self.B])
                self.assertIn(f"maps {self.A}, {self.B}\n", out)

    def test_alias_duplicates_collapse_by_node_identity(self):
        out, _, _ = self.quick(["--map", self.A, "aaaaaaaa", self.UUID_A, self.B])
        self.assertEqual(oc_common.quick_policy(out)[0]["maps"], [self.A, self.B])
        self.assertEqual(oc_seat.resolve_maps([self.A, "aaaaaaaa", self.UUID_A, self.B]), [self.A, self.B])

    def test_unresolvable_later_map_prevents_every_write_even_quota_recovery(self):
        self.quick(["--map", self.A, "missing", self.B], dry=False)
        self.assertEqual(self.calls, ["[ap:PARENT]", self.A, "missing"])

    def test_uuid_without_ap_is_kept(self):
        out, _, _ = self.quick(["--map", "uuid-only"])
        uuid = "cccccccc-3333-3333-3333-333333333333"
        self.assertEqual(oc_common.quick_policy(out)[0]["maps"], [uuid])
        self.assertEqual(oc_seat.resolve_maps(["uuid-only"]), [uuid])

    def test_initial_fork_gets_all_resolved_maps_and_root_records_them(self):
        _, write, fork = self.quick(["--map", self.A, self.B, "aaaaaaaa"], dry=False, route="fork")
        self.assertEqual(fork.call_args.kwargs["map_handles"], [self.A, self.B])
        self.assertEqual(oc_common.quick_policy(write.call_args.args[1])[0]["maps"], [self.A, self.B])
        # The job's --row stamps the first worker and is recorded as policy.row for the Conductor's later starts.
        self.assertEqual(fork.call_args.kwargs["row"], "RESEARCH.measure")
        self.assertEqual(oc_common.quick_policy(write.call_args.args[1])[0]["row"], "RESEARCH.measure")

    def seat(self, flags, *, program=None):
        argv = ["oc_seat.py", "quick", "--fork-from", "ses_mgr", "--before", "msg_boundary",
                "--socket", "[ap:JOB001]", "--no-wait", "--row", "IMPL.primary"] + list(flags)
        if program:
            argv += ["--program", program]
        with patch.object(sys, "argv", argv), patch.object(oc_seat, "refuse_claude_fork"), \
             patch.object(oc_seat, "resolve_sid", return_value="ses_mgr"), \
             patch.object(oc_seat, "oc_status", return_value=(True, {})), \
             patch.object(oc_seat, "oc_messages", return_value=[{"id": "msg_boundary"}]), \
             patch.object(oc_seat, "claude_hints", return_value=contextlib.nullcontext()), \
             patch.object(oc_seat, "start_quick_fork", return_value="ses_fork") as start, \
             contextlib.redirect_stdout(io.StringIO()):
            if "missing" in flags:
                with self.assertRaisesRegex(SystemExit, "does not resolve: nothing started"):
                    oc_seat.main()
                start.assert_not_called()
            else:
                self.assertEqual(oc_seat.main(), 0)
        return start

    def test_seat_cli_accepts_each_form_and_resolves_all_before_start(self):
        for flags in self.FORMS:
            with self.subTest(flags=flags):
                start = self.seat(flags)
                self.assertEqual(start.call_args.kwargs["map_handles"], [self.A, self.B])
        self.seat(["--map", self.A, "missing"])

    def test_old_scalar_and_new_list_policy_reach_fork_and_boom(self):
        policies = [(f"  map: {json.dumps(self.A)}\n", [self.A]),
                    (f"  map: {json.dumps(self.A)}\n  maps: {json.dumps([self.A, self.B, self.A])}\n", [self.A, self.B]),
                    ("  map: null\n", []), (f"  map: {json.dumps(self.A)}\n  maps: []\n", [])]
        for body, maps in policies:
            with self.subTest(body=body):
                self.root_note = "```yaml\npolicy:\n  profile: quick\n" + body + "```\n"
                self.assertEqual(_policy_maps(self.root_note), maps)

    def test_policy_yaml_block_and_flow_lists_preserve_unquoted_ap_handles(self):
        for body in (f"  maps:\n    - {self.A}\n    - {self.B}\n", f"  maps: [{self.A}, {self.B}]\n"):
            with self.subTest(body=body):
                self.root_note = "```yaml\npolicy:\n  profile: quick\n" + body + "```\n"
                self.assertEqual(_policy_maps(self.root_note), [self.A, self.B])
        self.assertEqual(_policy_maps(f"```yaml\npolicy:\n  map: {self.A}\n```"), [self.A])

    def test_maps_only_string_and_null_fallback(self):
        for policy in ({"maps": [self.A, self.B]}, {"maps": self.A}, {"map": self.A, "maps": None}):
            with self.subTest(policy=policy):
                self.assertEqual(oc_common.policy_maps(policy), [self.A, self.B] if isinstance(policy["maps"], list)
                                 else [self.A])


class ModelSelection(unittest.TestCase):
    def test_defaults_and_independent_dimensions(self):
        self.assertEqual(oc_quick.SOL_MODELS,
                         {"standard": "openai/gpt-6.1-sol", "fast": "openai/gpt-6.1-sol-fast"})
        self.assertEqual(oc_quick.select_models(),
                         ("quick-sol61-fast-xhigh", "anthropic/claude-opus-5-5", "xhigh"))
        self.assertEqual(oc_quick.select_models(conductor_speed="fast"),
                         ("quick-sol61-fast-xhigh", "openai/gpt-6.1-sol-fast", "xhigh"))
        self.assertEqual(oc_quick.select_models(model="openai/gpt-6.1-sol")[1:], ("openai/gpt-6.1-sol", "xhigh"))
        for speed, model in oc_quick.SOL_MODELS.items():
            for level in oc_seat.VARIANTS:
                worker, conductor, thinking = oc_quick.select_models(worker_speed=speed, worker_thinking=level)
                self.assertEqual(oc_seat.agent_model(worker), model)
                self.assertEqual(oc_seat.agent_variant(worker), level)
                self.assertEqual((conductor, thinking), (oc_quick.DEFAULT_MODEL, "xhigh"))
                self.assertEqual(oc_quick.select_models(conductor_speed=speed, variant=level),
                                 (oc_quick.DEFAULT_WORKER, model, level))

    def test_legacy_explicit_selectors_are_unchanged(self):
        self.assertEqual(oc_quick.select_models(worker="quick-sol61-high", model="openai/gpt-6.1-sol", variant="xhigh"),
                         ("quick-sol61-high", "openai/gpt-6.1-sol", "xhigh"))
        self.assertEqual(oc_quick.select_models(worker="quick-ds41-flash")[0], "quick-ds41-flash")

    def test_conflicting_or_invalid_selectors_refuse(self):
        for kw in ({"worker": "quick-sol61-high", "worker_speed": "fast"},
                   {"worker": "quick-sol61-high", "worker_thinking": "high"},
                   {"model": "openai/gpt-6.1-sol", "conductor_speed": "fast"},
                   {"model": "openai/gpt-6.1-sol#high"}, {"model": "sol"}, {"worker": "sol61"},
                   {"worker_speed": "turbo"}, {"conductor_speed": "turbo"}, {"worker_thinking": "extreme"}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                oc_quick.select_models(**kw)

    def test_worker_selection_persists_for_scouted_and_continuation(self):
        worker, _, _ = oc_quick.select_models(worker_speed="standard", worker_thinking="max")
        self.assertEqual(worker, "quick-sol61-max")
        for route in oc_quick.ROUTES:
            pol, _ = oc_common.quick_policy(note(route=route, worker=worker))
            self.assertEqual(pol["worker"], "quick-sol61-max")

    def test_manager_direct_agent_pins_fast_xhigh_and_keeps_override_syntax(self):
        rendered = agent_catalog.render_opencode_agent_md("manager-quick").decode("utf-8")
        self.assertIn("model: openai/gpt-6.1-sol-fast#xhigh\n", rendered)
        self.assertIn("model openai/gpt-6.1-sol#medium", rendered)
        for spec in ("openai/gpt-6.1-sol#medium", "openai/gpt-6.1-sol-fast#max"):
            ref = parse_model_ref(spec)
            self.assertEqual(ref["providerID"], "openai")
            self.assertIn(ref["variant"], oc_seat.VARIANTS)
        body, _, _ = agent_catalog.agent_body_text("manager-quick")
        self.assertTrue(rendered.endswith(body))
        self.assertEqual(rendered, agent_catalog.render_opencode_agent_md("manager-quick").decode("utf-8"))

    def test_fast_ceiling_and_profile_do_not_fall_back(self):
        cfg = json.loads((oc_seat.REPO / "config/opencode.json").read_text())
        for model in ("gpt-6.1-sol-fast", "gpt-6.2-sol-fast"):      # the restored default and the retained replay alias
            self.assertEqual(cfg["providers"]["openai"]["models"][model]["limit"],
                             {"context": 872000, "input": 872000, "output": 128000})
        self.assertEqual(cfg["model"], "anthropic/claude-haiku-5-5#high")
        self.assertEqual(oc_common.context_profile("gpt-6.1-sol-fast"), oc_common.context_profile("gpt-6.1-sol"))
        self.assertEqual(oc_common.context_profile("gpt-6.2-sol-fast"), oc_common.context_profile("gpt-6.2-sol"))
        self.assertEqual(oc_common.context_profile("gpt-6.2-sol-fast")["window"], 872000)  # retained harness cap


class RuntimeAdmission(unittest.TestCase):
    def setUp(self):
        quick_home = tempfile.TemporaryDirectory()
        self.addCleanup(quick_home.cleanup)
        quick_dir = Path(quick_home.name)
        (quick_dir / "AGENTS.md").write_text("Offline quick-worker doctrine.\n", encoding="utf-8")
        doctrine = patch.object(oc_seat, "QUICK_DIR", quick_dir)
        doctrine.start()
        self.addCleanup(doctrine.stop)
        numbering = patch.object(oc_seat, "SocketRunNumber", return_value=None)  # no cosmetic live history reads
        numbering.start()
        self.addCleanup(numbering.stop)
        sleeping = patch.object(oc_seat.time, "sleep")
        self.sleep = sleeping.start()
        self.addCleanup(sleeping.stop)
        self.model = {"providerID": "openai", "id": "gpt-6.1-sol-fast", "modelID": "gpt-6.1-sol", "enabled": True,
                      "body": {"service_tier": "priority"}, "variants": [{"id": v} for v in oc_seat.VARIANTS]}
        self.ref = parse_model_ref("openai/gpt-6.1-sol-fast#high")

    def test_explicit_disabled_variant_and_priority_mismatches_still_refuse(self):
        for over in ({"enabled": False}, {"variants": []}, {"body": {"service_tier": "default"}},
                     {"modelID": "gpt-other"}):
            with self.subTest(over=over), patch.object(oc_seat, "oc_models", return_value=[self.model | over]) as read, \
                 self.assertRaises(SystemExit):
                oc_seat.validate_quick_runtime(self.ref)
            self.assertEqual(read.call_count, 4)
        with patch.object(oc_seat, "oc_models", return_value=[self.model]):
            oc_seat.validate_quick_runtime(self.ref)

    def test_6_2_fast_never_accepts_a_6_1_underlying_model(self):
        ref = parse_model_ref("openai/gpt-6.2-sol-fast#high")
        sol62 = {"providerID": "openai", "id": "gpt-6.2-sol-fast", "modelID": "gpt-6.2-sol", "enabled": True,
                 "body": {"service_tier": "priority"}, "variants": [{"id": v} for v in oc_seat.VARIANTS]}
        with patch.object(oc_seat, "oc_models", return_value=[sol62]) as read:
            oc_seat.validate_quick_runtime(ref)                       # the 6.2 alias against its own underlying model
        read.assert_called_once_with()
        with patch.object(oc_seat, "oc_models", return_value=[sol62 | {"modelID": "gpt-6.1-sol"}]) as read, \
             self.assertRaisesRegex(SystemExit, "not the live priority-tier alias"):
            oc_seat.validate_quick_runtime(ref)                       # a 6.1 underlying model is a definite refusal
        self.assertEqual(read.call_count, 4)

    def test_healthy_catalog_needs_one_read_and_variant_order_does_not_matter(self):
        with patch.object(oc_seat, "oc_models", return_value=[self.model | {"variants": self.model["variants"][::-1]}]) as read:
            oc_seat.validate_quick_runtime(self.ref)
        read.assert_called_once_with()
        self.sleep.assert_not_called()

    def test_cold_empty_or_partly_populated_catalog_retries_without_refusing(self):
        for first in ([], [self.model | {"id": "gpt-other"}], [self.model | {"body": {}}],
                      [self.model | {"variants": []}], [self.model | {"enabled": False}]):
            with self.subTest(first=first), patch.object(oc_seat, "oc_models", side_effect=[first, [self.model]]) as read, \
                 contextlib.redirect_stdout(io.StringIO()) as out:
                oc_seat.validate_quick_runtime(self.ref)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(out.getvalue(), "")

    def test_read_errors_retry_with_backoff_then_succeed(self):
        from oc_client import OpenCodeError
        with patch.object(oc_seat, "oc_models", side_effect=[TimeoutError("timed out"),
                          OpenCodeError(503, "ServiceUnavailable", "initializing"), [], [self.model]]) as read:
            oc_seat.validate_quick_runtime(self.ref)
        self.assertEqual(read.call_count, 4)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(0.5,), (1,), (2,)])

    def test_unreadable_or_incomplete_catalog_warns_with_reason_never_not_enabled(self):
        cases = [(None, "malformed"), ({"data": []}, "malformed"), ([None], "malformed"),
                 ([{"id": "incomplete"}], "malformed"), ([], "empty list"),
                 ([self.model | {"id": "gpt-other"}], "without the requested row"),
                 ([self.model, self.model | {"enabled": False}], "duplicate rows"),
                 ([self.model | {"enabled": None}], "boolean enabled"),
                 ([self.model | {"variants": None}], "thinking-level list"),
                 ([self.model | {"variants": [None]}], "thinking-level list"),
                 ([self.model | {"body": {}}], "metadata is incomplete"),
                 ([self.model | {"modelID": None}], "metadata is incomplete")]
        for value, reason in cases:
            with self.subTest(value=value), patch.object(oc_seat, "oc_models", return_value=value) as read, \
                 contextlib.redirect_stdout(io.StringIO()) as out:
                oc_seat.validate_quick_runtime(self.ref)
            self.assertEqual(read.call_count, 4)
            self.assertIn(reason, out.getvalue())
            self.assertIn("remains unknown", out.getvalue())
            self.assertIn("no fallback", out.getvalue())
            self.assertNotIn("not enabled", out.getvalue())

    def test_exhausted_read_error_is_not_a_stale_disabled_verdict(self):
        with patch.object(oc_seat, "oc_models", side_effect=[[self.model | {"enabled": False}],
                          TimeoutError("server busy"), TimeoutError("server busy"), TimeoutError("server busy")]), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            oc_seat.validate_quick_runtime(self.ref)
        self.assertIn("could not read GET /api/model: TimeoutError: server busy", out.getvalue())
        self.assertNotIn("disabled", out.getvalue())

    def test_catalog_unknown_still_launches_exact_requested_model_and_thinking(self):
        with patch.object(oc_seat, "guard_socket"), patch.object(oc_seat, "oc_models", side_effect=TimeoutError("busy")), \
             patch.object(oc_seat, "oc_get", return_value=[{"id": "quick-sol61-fast-xhigh"}]), \
             patch.object(oc_seat, "title_prefix", return_value="test"), \
             patch.object(oc_seat, "socket_title", return_value="fixture"), \
             patch.object(oc_seat, "manager_session", return_value="213"), patch.object(oc_seat, "wait_quick_mcp"), \
             patch.object(oc_seat, "oc_create_session", return_value=(200, {"id": "ses_fixture"})) as create, \
             patch.object(oc_seat, "new_session_id", return_value="ses_fixture"), \
             patch.object(oc_seat, "send"), contextlib.redirect_stdout(io.StringIO()) as out:
            sid = oc_seat.start_quick(agent="quick-sol61-fast-xhigh", socket="[ap:S]", lookup_conductor=False)
        self.assertEqual(sid, "ses_fixture")
        self.assertEqual(create.call_args.kwargs["agent"], "quick-sol61-fast-xhigh")
        self.assertEqual(create.call_args.kwargs["model"], parse_model_ref("openai/gpt-6.1-sol-fast#xhigh"))
        self.assertIn("TimeoutError: busy", out.getvalue())

    def test_missing_agent_refuses_but_dry_run_reports_pending_activation(self):
        with patch.object(oc_seat, "oc_models", return_value=[self.model]), \
             patch.object(oc_seat, "OC_AGENTS_DIR", Path("/nonexistent-oc-agents")), \
             patch.object(oc_seat.time, "sleep"), \
             patch.object(oc_seat, "oc_get", return_value=[]):
            with self.assertRaisesRegex(SystemExit, "not installed"):
                oc_seat.validate_quick_runtime(self.ref, agent=oc_quick.DEFAULT_WORKER)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                oc_seat.validate_quick_runtime(self.ref, agent=oc_quick.DEFAULT_WORKER, dry_run=True)
            self.assertIn("pending activation", out.getvalue())

    def test_fresh_start_refuses_before_session_creation_for_unavailable_agent(self):
        with patch.object(oc_seat, "guard_socket"), patch.object(oc_seat, "oc_models", return_value=[self.model]), \
             patch.object(oc_seat, "OC_AGENTS_DIR", Path("/nonexistent-oc-agents")), patch.object(oc_seat.time, "sleep"), \
             patch.object(oc_seat, "oc_get", return_value=[]), patch.object(oc_seat, "oc_create_session") as create:
            with self.assertRaisesRegex(SystemExit, "not installed"):
                oc_seat.start_quick(agent=oc_quick.DEFAULT_WORKER, socket="[ap:S]")
            create.assert_not_called()

    def test_agent_installed_survives_a_cold_or_partial_agent_list(self):
        # The 2026-10-27 04:38 case: an installed agent absent from a cold /api/agent list must not refuse.
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "quick-sol61-fast-max.md"
            f.write_text("x")
            os.utime(f, (1_000_000, 1_000_000))
            reads = iter([[], [], [{"name": "quick-sol61-fast-max"}]])
            with patch.object(oc_seat, "OC_AGENTS_DIR", Path(d)), patch.object(oc_seat.time, "sleep"), \
                 patch.object(oc_seat, "oc_get", side_effect=lambda p: next(reads)):
                self.assertTrue(oc_seat.agent_installed("quick-sol61-fast-max"))   # listed on the third read
            with patch.object(oc_seat, "OC_AGENTS_DIR", Path(d)), patch.object(oc_seat.time, "sleep"), \
                 patch.object(oc_seat, "oc_get", return_value=[]), \
                 patch.object(oc_seat, "_oc_service_started_at", return_value=2_000_000.0), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(oc_seat.agent_installed("quick-sol61-fast-max"))   # never listed, file predates service
            with patch.object(oc_seat, "OC_AGENTS_DIR", Path(d)), patch.object(oc_seat.time, "sleep"), \
                 patch.object(oc_seat, "oc_get", return_value=[]), \
                 patch.object(oc_seat, "_oc_service_started_at", return_value=500_000.0):
                self.assertFalse(oc_seat.agent_installed("quick-sol61-fast-max"))  # file newer: needs the restart
            with patch.object(oc_seat, "OC_AGENTS_DIR", Path(d)), patch.object(oc_seat.time, "sleep"), \
                 patch.object(oc_seat, "oc_get", return_value=[]):
                self.assertFalse(oc_seat.agent_installed("quick-no-such-agent"))   # no file: really missing

    def test_fork_does_not_apply_fresh_default_model_or_thinking(self):
        src = {"agent": "manager", "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"}}
        with patch.object(oc_seat, "resolve_sid", return_value="ses_mgr"), \
             patch.object(oc_seat, "session_of", return_value=src), \
             patch.object(oc_seat, "oc_messages", return_value=[{"id": "msg_boundary"}]), \
              patch.object(oc_seat, "guard_socket"), patch.object(oc_seat, "title_prefix", return_value="test"), \
              patch.object(oc_seat, "socket_name", return_value="Implementer · fixture task", create=True), \
             patch.object(oc_seat, "Workflowy", side_effect=OSError("Socket unavailable")), \
             patch.object(oc_seat, "manager_session", return_value="169"), \
             patch.object(oc_seat, "fork_session", return_value="ses_fork") as fork, \
             patch.object(oc_seat, "set_model") as switch, patch.object(oc_seat, "send"):
            oc_seat.start_quick_fork(source="ses_mgr", before="msg_boundary", socket="[ap:S]", lookup_conductor=False)
            switch.assert_not_called()
            self.assertEqual(fork.call_args.kwargs["metadata"]["model"], "openai/gpt-6.1-sol#xhigh")

    def test_quick_start_waits_for_the_mcp_then_sends_the_prompt_once(self):
        order = []
        actual_wait = oc_seat.wait_quick_mcp
        states = iter(["failed", "connected", "connected"])
        requests = []

        def request(method, path, body=None):
            requests.append((method, path, body))
            return ((204, None) if method == "POST" else
                    (200, [{"name": "workflowy", "status": {"status": next(states)}}]))

        def wait():
            order.append("wait")
            with patch.object(oc_seat, "oc_request", side_effect=request), \
                 patch.object(oc_seat.time, "time", return_value=1000), \
                 patch.object(oc_seat.time, "sleep") as settle:
                actual_wait()
            settle.assert_called_once_with(5.0)

        def created(**kwargs):
            order.append("create")
            return 200, {"id": "ses_fixture"}

        with patch.object(oc_seat, "guard_socket"), patch.object(oc_seat, "oc_models", return_value=[self.model]), \
             patch.object(oc_seat, "oc_get", return_value=[{"id": "quick-sol61-fast-xhigh"}]), \
             patch.object(oc_seat, "title_prefix", return_value="test"), \
             patch.object(oc_seat, "socket_title", return_value="fixture"), \
             patch.object(oc_seat, "manager_session", return_value="213"), \
              patch.object(oc_seat, "wait_quick_mcp", side_effect=wait), \
             patch.object(oc_seat, "oc_create_session", side_effect=created), \
             patch.object(oc_seat, "new_session_id", return_value="ses_fixture"), \
             patch.object(oc_seat, "send", side_effect=lambda *a, **k: order.append("send")) as send, \
             contextlib.redirect_stdout(io.StringIO()):
            oc_seat.start_quick(agent="quick-sol61-fast-xhigh", socket="[ap:S]", lookup_conductor=False)
        self.assertEqual(order, ["wait", "create", "send"], "the wait owns the one prompt, sent after it settles")
        self.assertEqual([method for method, _, _ in requests], ["GET", "POST", "GET", "GET"])
        send.assert_called_once()


class QuickMcpWait(unittest.TestCase):
    """H4: a failed first Workflowy connection is POSTed at most once per poll, and a reconnect settles and re-observes.

    Only the clock is faked; every request crosses the recorded ``oc_seat.oc_request`` boundary, so the recorded calls
    prove method, path, body and the absence of a busy loop, and the recorded sleeps prove the poll and the settle."""

    QUERY = urllib.parse.urlencode({"location[directory]": oc_seat.QUICK_DIR})
    LIST_PATH = "/api/mcp?" + QUERY
    CONNECT_PATH = "/api/experimental/mcp/workflowy/connect?" + QUERY

    def setUp(self):
        self.now = 1_000.0
        self.calls = []
        self.sleeps = []

    def _clock(self):
        return self.now

    def _sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def _wait(self, statuses, *, max_s=90, post=(204, None)):
        pending = list(statuses)

        def fake(method, path, body=None, timeout=60):
            self.calls.append((method, path, body))
            if method == "POST":
                return post
            return 200, [{"name": "workflowy", "status": {"status": pending.pop(0)}}]

        with patch.object(oc_seat, "oc_request", side_effect=fake), \
             patch.object(oc_seat.time, "time", self._clock), \
             patch.object(oc_seat.time, "sleep", self._sleep):
            oc_seat.wait_quick_mcp(max_s=max_s)

    def _post_calls(self):
        return [call for call in self.calls if call[0] == "POST"]

    def test_failed_first_connection_is_repaired_then_settled_and_reobserved(self):
        self._wait(["failed", "connected", "connected"])
        self.assertEqual(self.calls, [("GET", self.LIST_PATH, None), ("POST", self.CONNECT_PATH, None),
                                      ("GET", self.LIST_PATH, None), ("GET", self.LIST_PATH, None)])
        self.assertEqual(self.sleeps, [5.0], "five seconds settle, then the existing status is re-observed")

    def test_an_already_connected_folder_sends_nothing_and_settles_nothing(self):
        self._wait(["connected"])
        self.assertEqual(self.calls, [("GET", self.LIST_PATH, None)])
        self.assertEqual(self.sleeps, [])

    def test_connecting_and_pending_keep_todays_wait_without_a_connect(self):
        self._wait(["connecting", "pending", "connected"])
        self.assertEqual([call[0] for call in self.calls], ["GET", "GET", "GET"])
        self.assertEqual(self.sleeps, [2, 2])

    def test_a_still_failed_connection_posts_once_per_poll_and_honours_max(self):
        with self.assertRaises(SystemExit) as caught:
            self._wait(["failed"] * 7, max_s=5)
        self.assertIn("not connected after 5s", str(caught.exception))
        self.assertEqual(len(self._post_calls()), 3, "one POST per 2 s poll, never a busy loop")
        self.assertEqual({(call[1], call[2]) for call in self._post_calls()}, {(self.CONNECT_PATH, None)},
                         "every attempt is the same bodyless connect route for the same location")
        self.assertEqual(self.sleeps, [2, 2, 1])

    def test_the_settle_never_outlasts_the_existing_max(self):
        with self.assertRaisesRegex(SystemExit, "not connected after 4s.*nothing sent"):
            self._wait(["failed", "pending", "connected", "connected"], max_s=4)
        self.assertEqual(self.sleeps, [2, 2], "the poll sleep, then the settle clamped to the remaining budget")
        self.assertEqual(self.calls[-1], ("GET", self.LIST_PATH, None))

    def test_a_truncated_settle_never_admits_a_prompt(self):
        with self.assertRaisesRegex(SystemExit, "not connected after 1s.*nothing sent"):
            self._wait(["failed", "connected", "connected"], max_s=1)
        self.assertEqual(self.sleeps, [1])
        self.assertEqual(len(self._post_calls()), 1)

    def test_connect_requires_the_guarded_no_content_response(self):
        with self.assertRaisesRegex(SystemExit, "connect → 200: nothing sent"):
            self._wait(["failed"], post=(200, {}))

    def test_other_statuses_refuse_with_nothing_sent(self):
        with self.assertRaises(SystemExit) as caught:
            self._wait(["disabled"])
        self.assertIn("'disabled', not connected: nothing sent", str(caught.exception))
        self.assertEqual([call[0] for call in self.calls], ["GET"])
        self.assertEqual(self.sleeps, [])

    def test_a_failing_connect_route_refuses_with_nothing_sent(self):
        with self.assertRaises(SystemExit) as caught:
            self._wait(["failed"], post=(500, {"_tag": "UnknownError"}))
        self.assertIn("POST /api/experimental/mcp/workflowy/connect → 500: nothing sent", str(caught.exception))
        self.assertEqual([call[0] for call in self.calls], ["GET", "POST"])
        self.assertEqual(self.sleeps, [])


@pytest.mark.parametrize('route', oc_quick.ROUTES)
@pytest.mark.parametrize('mode', ['real', 'dry'])
def test_every_quick_route_leaves_new_programs_unstarred(
        tmp_path, monkeypatch, capsys, isolated_pins, route, mode):
    """Use the real create_home; only Workflowy/backend boundaries are fake.

    Forklifts use this same CLI, not a separate program-creation path.
    """
    from types import SimpleNamespace
    import oc_pins
    events = []
    pins = isolated_pins
    job = tmp_path / 'job.md'
    job.write_text('## Task\nnew program\n')
    argv = ['oc_quick.py', '--parent', '[ap:DOCK01]', '--title', 'birth', '--job', str(job),
            '--route', route, '--authority', AUTH, '--purpose', 'Why Dan wants it.', '--board', '[ap:IGNORED]', '--no-map', '--row', 'IMPL.primary']
    if route == 'fork':
        argv += ['--fork-from', 'ses_mgr']
    if mode == 'dry':
        argv += ['--dry-run']
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setattr(oc_quick, 'check_runtimes', lambda *a, **k: None)
    monkeypatch.setattr(oc_quick, 'primary_manager_session', lambda: None)
    monkeypatch.setattr(oc_quick, 'resolve_sid', lambda *a: 'ses_mgr')
    monkeypatch.setattr(oc_quick, 'oc_messages', lambda *a: LaunchOrder.MSGS)
    monkeypatch.setattr(oc_seat, 'refuse_claude_fork', lambda *a: None)

    class Workflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def check(*args):
        return {'parent': {'uuid': 'parent-uuid'}, 'board': None, 'maps': []}

    def check_star():
        assert pins.all() == {}

    async def call(wf, family, verb, params):
        if verb == 'dock.create':
            events.append('root')
            return {'detail': {'root_node_ids': ['root-uuid']}}
        if verb == 'point.assign_id':
            events.append('ap')
            assert pins.all() == {}
            return {'ap_id': '[ap:ROOT01]'}
        assert verb == 'point.capture'
        check_star()  # Program creation never writes Dan's star store.
        events.append('job')
        return {'ap_id': '[ap:JOB001]'}

    async def write(*args, **kwargs):
        check_star()
        events.append('root_note')
        await card(None, args[0], purpose=kwargs['purpose'], kind='quick')

    async def card(wf, root, **kwargs):
        check_star()
        assert root == '[ap:ROOT01]' and kwargs['purpose'] == 'Why Dan wants it.' and kwargs['kind'] == 'quick'
        events.append('card')

    def worker(**kwargs):
        check_star()
        events.append('worker')
        return 'ses_worker'

    def conductor(*args, **kwargs):
        check_star()
        events.append('conductor')
        import oc_receipt
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session=LaunchOrder.CONDUCTOR, agent="conductor", root="[ap:ROOT01]", row=1,
            allocation="created", ignited=True, bound=True))
        return SimpleNamespace(returncode=0, stdout=f'sid: {LaunchOrder.CONDUCTOR}\n{rec}\n', stderr='')

    monkeypatch.setattr(oc_quick, 'Workflowy', Workflowy)
    monkeypatch.setattr(oc_quick, 'check', check)
    monkeypatch.setattr(oc_quick, 'wf_call', call)
    monkeypatch.setattr(oc_quick, 'write_root', write)
    monkeypatch.setattr(oc_quick, 'write_birth', card)
    monkeypatch.setattr(oc_seat, 'start_quick', worker)
    monkeypatch.setattr(oc_seat, 'start_quick_fork', worker)
    monkeypatch.setattr(oc_quick.subprocess, 'run', conductor)
    assert oc_quick.main() == 0
    out = capsys.readouterr().out
    if mode == 'dry':
        assert '★ would star' not in out
        assert events == [] and pins.all() == {}
    else:
        assert events == ['root', 'ap', 'job'] + ([] if route == 'scouted' else ['worker']) + ['root_note', 'card', 'conductor']
        assert '★ starred' not in out and 'was not starred' not in out
        assert pins.all() == {}


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize('flags', [[], ['--purpose', ''], ['--purpose', 'x' * 1401],
                                  ['--purpose', 'ok', '--owed', 'Dan: prose rejected'],
                                  ['--purpose', 'ok', '--owed-item', 'x' * 1400],
                                  ['--purpose', 'ok', '--owed-item', 'ok', '--owed-owners', 'not_an_actor'],
                                  ['--purpose', 'ok', '--owed-json', '{"text": 123}']])
def test_bad_purpose_or_owed_refused_before_any_launch_write(tmp_path, monkeypatch, flags):
    job = tmp_path / 'job.md'
    job.write_text('Do it')
    monkeypatch.setattr(sys, 'argv', ['oc_quick.py', '--parent', '[ap:DOCK01]', '--title', 'test',
                                    '--job', str(job), '--route', 'fresh', '--authority', AUTH, '--row', 'IMPL.primary', *flags])
    with patch.object(oc_quick, 'check') as check, patch.object(oc_quick, 'check_runtimes') as runtimes:
        with pytest.raises(SystemExit):
            oc_quick.main()
        check.assert_not_called()
        runtimes.assert_not_called()


@pytest.mark.parametrize('route', ['fresh', 'scouted'])
@pytest.mark.parametrize('row,why', [(None, '--row is required here (`oc.sh quick`'),
                                     ('NOT.a_row', "--row 'NOT.a_row' refused: it is not a codebook row"),
                                     ('UNCLEAR', "--row 'UNCLEAR' refused: a reader-only row")])
def test_a_missing_or_unknown_row_is_refused_before_any_read_or_write(tmp_path, monkeypatch, route, row, why):
    job = tmp_path / 'job.md'
    job.write_text('Do it')
    monkeypatch.setattr(sys, 'argv', ['oc_quick.py', '--parent', '[ap:DOCK01]', '--title', 'test', '--job', str(job),
                                      '--route', route, '--authority', AUTH, '--purpose', 'Why Dan wants it.',
                                      *(['--row', row] if row else [])])
    with patch.object(oc_quick, 'check') as check, patch.object(oc_quick, 'check_runtimes') as runtimes:
        with pytest.raises(SystemExit) as refused:
            oc_quick.main()
        check.assert_not_called()
        runtimes.assert_not_called()
    assert why in str(refused.value) and 'Nothing written.' in str(refused.value)
    assert '\nRESEARCH: .measure,' in str(refused.value)        # compact options, by family


def test_write_root_never_reads_or_edits_the_board(monkeypatch):
    calls = []
    class WF:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            return '{"success": true}'
    monkeypatch.setattr(oc_quick, 'Workflowy', WF)
    async def card(wf, root, **kwargs):
        calls.append(('card', root, kwargs))
    monkeypatch.setattr(oc_quick, 'write_birth', card)
    asyncio.run(oc_quick.write_root('[ap:ROOT01]', 'root note', purpose='Why Dan wants it.'))
    assert calls == [('node', 'edit', {'node_handle': '[ap:ROOT01]', 'note': 'root note', 'return_diff': False}),
                     ('card', '[ap:ROOT01]', {'purpose': 'Why Dan wants it.', 'owed': None,
                                             'by': 'launcher', 'kind': 'quick'})]


def test_structured_owed_flags_pass_typed_records_to_birth_card(tmp_path, monkeypatch):
    job = tmp_path / 'job.md'
    job.write_text('Do it')
    captured = {}
    real_validate = oc_quick.validate_birth

    def record_validate(purpose, owed=None, **kw):
        captured['validated'] = owed
        return real_validate(purpose, owed, **kw)

    async def fake_check(*a, **kw):
        return {'parent': {'uuid': 'u-parent'}, 'maps': [], 'skyview': None}

    monkeypatch.setattr(oc_quick, 'validate_birth', record_validate)
    monkeypatch.setattr(oc_quick, 'check', fake_check)
    monkeypatch.setattr(oc_quick, 'check_runtimes', lambda *a, **kw: None)
    monkeypatch.setattr(oc_quick, 'primary_manager_session', lambda: '401')
    monkeypatch.setattr(sys, 'argv', [
        'oc_quick.py', '--parent', '[ap:DOCK01]', '--title', 'test', '--job', str(job),
        '--route', 'scouted', '--authority', AUTH, '--purpose', 'Why Dan wants it.',
        '--row', 'IMPL.primary',
        '--owed-item', 'Confirm rollout order', '--owed-owners', 'manager,dan',
        '--owed-kind', 'decision', '--owed-urgency', 'immediate', '--dry-run',
    ])
    assert oc_quick.main() == 0
    items = captured['validated']
    assert isinstance(items, list) and len(items) == 1
    assert items[0]['text'] == 'Confirm rollout order'
    assert items[0]['owners'] == ['dan', 'manager']
    assert items[0]['action_kind'] == 'decision'
    assert items[0]['urgency'] == 'immediate'
    assert items[0]['state'] == 'open'
    assert isinstance(items[0]['owed_id'], str) and items[0]['owed_id']


def test_owed_json_and_owed_none_at_birth(tmp_path, monkeypatch):
    job = tmp_path / 'job.md'
    job.write_text('Do it')
    captured = []
    real_validate = oc_quick.validate_birth

    def record_validate(purpose, owed=None, **kw):
        captured.append(owed)
        return real_validate(purpose, owed, **kw)

    async def fake_check(*a, **kw):
        return {'parent': {'uuid': 'u-parent'}, 'maps': [], 'skyview': None}

    monkeypatch.setattr(oc_quick, 'validate_birth', record_validate)
    monkeypatch.setattr(oc_quick, 'check', fake_check)
    monkeypatch.setattr(oc_quick, 'check_runtimes', lambda *a, **kw: None)
    monkeypatch.setattr(oc_quick, 'primary_manager_session', lambda: '401')

    payload = json.dumps([{'owed_id': 'ow-1', 'text': 'Review delta', 'owners': ['manager'], 'action_kind': 'review'}])
    monkeypatch.setattr(sys, 'argv', [
        'oc_quick.py', '--parent', '[ap:DOCK01]', '--title', 'test', '--job', str(job),
        '--route', 'scouted', '--authority', AUTH, '--purpose', 'Why Dan wants it.',
        '--row', 'IMPL.primary', '--owed-json', payload, '--dry-run',
    ])
    assert oc_quick.main() == 0
    assert captured[-1][0]['owed_id'] == 'ow-1'
    assert captured[-1][0]['owners'] == ['manager']
    assert captured[-1][0]['action_kind'] == 'review'

    monkeypatch.setattr(sys, 'argv', [
        'oc_quick.py', '--parent', '[ap:DOCK01]', '--title', 'test', '--job', str(job),
        '--route', 'scouted', '--authority', AUTH, '--purpose', 'Why Dan wants it.',
        '--row', 'IMPL.primary', '--owed', 'none', '--dry-run',
    ])
    assert oc_quick.main() == 0
    assert captured[-1] == []


def test_the_launch_output_keeps_todays_bytes_and_moves_the_inbox_agents_watch_line_last():
    import oc_quick as q
    today = "LAUNCHED · ⚡ x\n  sid: ses_c1\n🛎️ No doorbell: nothing will wake you when ses_c1 stops\n"
    assert q.launch_output(today) == ("LAUNCHED · ⚡ x\n  sid: ses_c1", None)
    line = ("📥 Inbox-001 watches [ap:ROOT01] (Conductor ses_c1): its stop rides the inbox's next batch to the "
            "Manager; arm no doorbell of your own.")
    assert q.launch_output(f"LAUNCHED · ⚡ x\n  sid: ses_c1\n{line}\n") == ("LAUNCHED · ⚡ x\n  sid: ses_c1", line)


# ----------------------------------------------------------------------------- K1: the job's SkyView reaches the seed

def template_job(skyview_line: str) -> str:
    """The QUICK PROGRAM job template ([ap:XUWU84], *The job*) as a Manager copies it, its SkyView line given."""
    return ("## Task\nWhat to do; what not to do; when to stop and report instead of widening the job.\n"
            "Code jobs that run tests: the test plan (what to run; which broad run, if any, to fire and collect\n"
            "before the push) and TEST CALLING [ap:6D81N6] as a read.\n"
            f"## Purpose\n{skyview_line}\n"
            "What Dan wants and what must not be lost: a sentence or two, a to-do handle that carries it,\n"
            "or (fork) \"as discussed above; this job governs\".\n"
            "## Materials\n- Project Map [ap:K8FSEV], one line per map where they exist\n"
            "- Repository /mnt/e/… · source-map folder ‹uuid› (code jobs)\n"
            "## Known\nWhat is already established: findings, suspects, decisions.\n"
            "## May change\nFiles, repositories, Workflowy nodes; commit and push or not.\n"
            "## Bring back\n## Result in this note; a \"🗣️ For the human · ‹what›\" child tagged prog-human: yes | no;\n"
            "for code, the symbols you added, changed or removed.\n")


PLACEHOLDER = "SkyView: [ap:‹SKYVIEW›]   (optional; only when one was written for this job)"
# A real job's Purpose (ULJ6H5's shape): a blank line, the SkyView with commentary naming other handles, then prose.
REAL_PURPOSE = ("## Task\nMeasure it.\n\n## Purpose\n\nSkyView: [ap:SKY001] (Dan's words on this job; read it right "
                "after this job). The broader direction: [ap:OTHER1] and the parallel program's SkyView [ap:OTHER2].\n\n"
                "Dan wants a picture he can refer back to.\n\n## Known\nSkyView: [ap:KNOWN1] was the old program's.\n")


class SkyViewDeclarations(unittest.TestCase):
    """The job's SkyView line, read only where the template puts it (pure: no Workflowy)."""
    def handles(self, text):
        return [d["handle"] for d in oc_quick.skyview_declarations(text)]

    def test_the_template_line_following_purpose_is_the_declaration(self):
        filled = template_job("SkyView: [ap:SKY001]   (optional; only when one was written for this job)")
        self.assertEqual(oc_quick.skyview_declarations(filled),
                         [{"line": 6, "value": "[ap:SKY001]   (optional; only when one was written for this job)",
                           "handle": "[ap:SKY001]"}])
        # A blank line before it, commentary after it: only the handle the value opens with; Known is never read.
        self.assertEqual(self.handles(REAL_PURPOSE), ["[ap:SKY001]"])

    def test_no_line_none_and_the_unfilled_placeholder_name_no_handle(self):
        self.assertEqual(self.handles(template_job("Dan's purpose, in a sentence.")), [])
        self.assertEqual(self.handles("Do it"), [])
        for line in (PLACEHOLDER, "SkyView: none.", "SkyView: none. Dan wants a picture [ap:TODO01] carries.",
                     "SkyView:", "SkyView: —", "SkyView: 3c3bbfe6-b17d (cut short)"):
            with self.subTest(line=line):
                self.assertEqual(self.handles(template_job(line)), [None])

    def test_examples_other_sections_and_the_report_body_are_never_read(self):
        fenced = "## Purpose\n```text\nSkyView: [ap:FENCED]\n```\nDan's purpose.\n~~~\nSkyView: [ap:TILDE1]\n~~~\n"
        other = "## Task\nSkyView: [ap:TASK01]\n## Materials\nSkyView: [ap:MATS01]\n## Known\nSkyView: [ap:KNOWN1]\n"
        report = ("## Purpose\nDan's purpose.\n## Result\nSkyView: [ap:REPORT]\n## Purpose\nSkyView: [ap:AFTER1]\n")
        indented = "## Purpose\n    SkyView: [ap:INDENT]\n- SkyView: [ap:BULLET]\n"
        for text in (fenced, other, report, indented):
            with self.subTest(text=text):
                self.assertEqual(self.handles(text), [])
        # The template's own Bring-back line opens with "## Result": nothing after it is read.
        self.assertEqual(self.handles(template_job("Purpose prose.") + "## Purpose\nSkyView: [ap:LATE01]\n"), [])

    def test_report_boundary_uses_the_shared_literal_heading_and_fence_rule(self):
        for marker in ("## Result", "## PARTIAL"):
            with self.subTest(marker=marker):
                self.assertEqual(self.handles(
                    f"## Purpose\nSkyView: [ap:FIRST1]\n{marker}\n"
                    "## Purpose\nSkyView: [ap:REPORT]\n## Result\n"), ["[ap:FIRST1]"])
        for not_marker in ("# Result", "### PARTIAL", "## result", "**PARTIAL**", "## Continuation"):
            with self.subTest(not_marker=not_marker):
                self.assertEqual(self.handles(
                    f"{not_marker}\n## Purpose\nSkyView: [ap:FIRST1]\n"), ["[ap:FIRST1]"])
        self.assertEqual(self.handles(
            "````markdown\n```\n## Result\n## Purpose\nSkyView: [ap:FENCED]\n````\n"
            "## Purpose\nSkyView: [ap:REAL01]\n"), ["[ap:REAL01]"])

    def test_the_header_line_and_purpose_variants_and_handle_forms(self):
        head = "SkyView: [ap:HEAD01] — read it first and reread it before the decisive changes.\n\n# Dan's problem\nFix it.\n"
        self.assertEqual(self.handles(head), ["[ap:HEAD01]"])
        cases = {"**SkyView:** [ap:sky001]": "[ap:sky001]", "Skyview: [ap:SKY001].": "[ap:SKY001]",
                 "SkyView: `3c3bbfe6`": "3c3bbfe6", "SkyView: 3c3bbfe6-b17d-4257-92b9-056a034a744d.":
                 "3c3bbfe6-b17d-4257-92b9-056a034a744d"}
        for line, handle in cases.items():
            with self.subTest(line=line):
                self.assertEqual(self.handles(f"## Purpose\n{line}\n"), [handle])
        for heading in ("## Purpose and done", "# 🎯 Purpose", "### purpose"):
            with self.subTest(heading=heading):
                self.assertEqual(self.handles(f"{heading}\n\nSkyView: [ap:SKY001]\n"), ["[ap:SKY001]"])
        self.assertEqual(self.handles("## Purposeful\nSkyView: [ap:SKY001]\n"), [])
        two = "SkyView: [ap:SKY001]\n## Purpose\nSkyView: [ap:SKY002]\nSkyView: none\n"
        self.assertEqual(self.handles(two), ["[ap:SKY001]", "[ap:SKY002]", None])


class SkyViewLaunch(unittest.TestCase):
    """main() with the real check() and root note; only Workflowy (node.resolve), sessions and the Conductor stubbed."""
    UUID_S, UUID_T = "aaaa1111-1111-1111-1111-111111111111", "bbbb2222-2222-2222-2222-222222222222"
    NAME = "[ap:SKY001] SkyView · Boom-fed prompt author · rev 1 #prog-skyview"
    SEED_LINE = '    skyview: {handle: "[ap:SKY001]", revision: 1}\n'

    def setUp(self):
        self.calls = []
        owner = self
        nodes = {"[ap:PARENT]": ("parent-uuid", None, "Manager-Session-999"),
                 "[ap:SKY001]": (self.UUID_S, "[ap:SKY001]", self.NAME), "[ap:sky001]": (self.UUID_S, "[ap:SKY001]", self.NAME),
                 "aaaa1111": (self.UUID_S, "[ap:SKY001]", self.NAME),
                 "[ap:SKY002]": (self.UUID_T, "[ap:SKY002]", "[ap:SKY002] SkyView · another program"),
                 "cccc3333": ("cccc3333-3333-3333-3333-333333333333", "no anchor point available", "A plain page")}

        class FakeWorkflowy:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def call(self, family, verb, params):
                owner.assertEqual((family, verb), ("node", "resolve"))
                owner.calls.append(params["node_handle"])
                if params["node_handle"] not in nodes:
                    return json.dumps({"success": True, "match_count": 0, "hint": "(no node carries this AP-ID)"})
                uuid, ap_id, name = nodes[params["node_handle"]]
                return json.dumps({"success": True, "match_count": 1, "uuid": uuid, "ap_id": ap_id, "name": name})

        p = patch.object(oc_quick, "Workflowy", FakeWorkflowy)
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def launch(self, job_text, *, dry=False, refused=None):
        job = Path(self.tmp.name) / "job.md"
        job.write_text(job_text, encoding="utf-8")
        argv = ["oc_quick.py", "--parent", "[ap:PARENT]", "--title", "skyview", "--job", str(job), "--route", "fresh",
                "--authority", AUTH, "--purpose", "Why Dan wants it.", "--no-map", "--row", "RESEARCH.design"]
        out = io.StringIO()
        with patch.object(sys, "argv", argv + (["--dry-run"] if dry else [])), \
             patch.object(oc_quick, "check_runtimes") as runtimes, patch.object(oc_quick, "primary_manager_session", return_value=None), \
             patch.object(oc_quick, "create_home", return_value=("[ap:ROOT01]", "root-uuid", "[ap:JOB001]")) as home, \
             patch.object(oc_quick, "write_root", return_value=True) as write, \
             patch.object(oc_seat, "start_quick", return_value="ses_worker") as fresh, \
             patch.object(oc_quick.subprocess, "run", return_value=argparse.Namespace(
                 returncode=0,
                 stdout=f"sid: {LaunchOrder.CONDUCTOR}\n" + __import__("oc_receipt").format_receipt(
                     __import__("oc_receipt").build_receipt(
                         "ok", session=LaunchOrder.CONDUCTOR, agent="conductor", root="[ap:ROOT01]",
                         row=1, allocation="created", ignited=True, bound=True)) + "\n",
                 stderr="")) as conductor, \
             contextlib.redirect_stdout(out):
            if refused:
                with self.assertRaisesRegex(SystemExit, refused):
                    oc_quick.main()
                for step in (runtimes, home, write, fresh, conductor):
                    step.assert_not_called()      # no write-first failure: refused before anything is written
                return out.getvalue(), None
            self.assertEqual(oc_quick.main(), 0)
            if dry:
                for step in (home, write, fresh, conductor):
                    step.assert_not_called()
                return out.getvalue(), out.getvalue()
            write.assert_called_once()
            return out.getvalue(), write.call_args.args[1]

    def seed(self, written):
        return registry_from_note(written, history=False)[0]["seed"]

    def test_the_template_skyview_is_resolved_before_writes_and_seeded_as_full_programs_seed_it(self):
        out, written = self.launch(template_job("SkyView: [ap:SKY001]   (optional; only when one was written for this job)"))
        self.assertEqual(self.calls, ["[ap:PARENT]", "[ap:SKY001]"])
        self.assertEqual(self.seed(written)["skyview"], {"handle": "[ap:SKY001]", "revision": 1})
        self.assertIn("    kind: quick\n" + self.SEED_LINE + '    stage_configuration: {handle: "[ap:ROOT01]"', written)
        self.assertEqual(oc_view._record_handle(self.seed(written)["skyview"]), "[ap:SKY001]")   # the boom's reader
        self.assertEqual(oc_view.program_records(written).split(" · ")[0], "records: SkyView [ap:SKY001]")
        self.assertIn(f"🧭 SkyView [ap:SKY001] recorded in the seed: {self.NAME}", out)
        # The dry run resolves the same way and prints the same seed line.
        dry, _ = self.launch(REAL_PURPOSE, dry=True)
        self.assertIn(self.SEED_LINE, dry)
        self.assertIn("DRY RUN — nothing written", dry)

    def test_aliases_of_one_node_collapse_and_record_its_ap_id_else_its_uuid(self):
        _, written = self.launch("SkyView: aaaa1111 — read it first\n\n## Purpose\nSkyView: [ap:sky001]\n")
        self.assertEqual(self.seed(written)["skyview"]["handle"], "[ap:SKY001]")
        _, written = self.launch("## Purpose\nSkyView: cccc3333\n")
        self.assertEqual(self.seed(written)["skyview"]["handle"], "cccc3333-3333-3333-3333-333333333333")
        self.assertEqual(oc_view._record_handle(self.seed(written)["skyview"]), "cccc3333")

    def test_a_job_with_no_skyview_writes_todays_root_note(self):
        for text in ("## Task\nthree rows instead of two\n", template_job("Dan's purpose, in a sentence.")):
            with self.subTest(text=text[:20]):
                self.calls.clear()
                out, written = self.launch(text)
                self.assertEqual(self.calls, ["[ap:PARENT]"])     # nothing extra resolved
                self.assertNotIn("skyview", written)
                self.assertNotIn("skyview", self.seed(written))
                self.assertNotIn("🧭", out)
        # The only bytes a SkyView adds are its one seed line.
        self.assertEqual(note(skyview="[ap:SKY001]").replace(self.SEED_LINE, ""), note())
        self.assertEqual(note(skyview=None), note())

    def test_a_placeholder_or_none_launches_as_before_and_says_so(self):
        for line, shown in ((PLACEHOLDER, "[ap:‹SKYVIEW›]"), ("SkyView: none.", "none."), ("SkyView:", "empty")):
            with self.subTest(line=line):
                self.calls.clear()
                out, written = self.launch(template_job(line))
                self.assertEqual(self.calls, ["[ap:PARENT]"])
                self.assertNotIn("skyview", written)
                self.assertIn("🧭 no SkyView recorded: the job's SkyView: line (line 6) names no handle (", out)
                self.assertIn(shown, out)
        # A line naming a handle outranks one naming none.
        _, written = self.launch("SkyView: none\n## Purpose\nSkyView: [ap:SKY001]\n")
        self.assertEqual(self.seed(written)["skyview"]["handle"], "[ap:SKY001]")

    def test_an_unknown_skyview_or_two_different_ones_are_refused_before_any_write(self):
        self.launch(template_job("SkyView: [ap:TYPO99]"), refused=r"❌ the job's SkyView \(line 6\): \[ap:TYPO99\] "
                                                                 r"does not resolve .*: nothing written")
        self.launch(template_job("SkyView: [ap:TYPO99]"), dry=True, refused="does not resolve")
        self.launch("SkyView: [ap:SKY001]\n\n## Purpose\nSkyView: [ap:SKY002]\n",
                    refused=r"❌ the job names 2 different SkyViews \(\[ap:SKY001\], \[ap:SKY002\]\); keep one "
                            r"SkyView: line .*: nothing written")


def story_row(number, core, title, note="", *, parent=1, tags=()):
    """An inventory row as the boom's fixtures build them (test_oc_view_story.node)."""
    import uuid
    now = 1_794_000_000
    return {"id": str(uuid.UUID(int=number)), "name": f"[ap:{core}] {title}" + "".join(" #" + tag for tag in tags),
            "parent_id": str(uuid.UUID(int=parent)) if parent is not None else None, "note": note,
            "created_at": now - 5000, "modified_at": now - 1000, "completed": False}


def test_the_launchers_root_note_puts_the_jobs_skyview_in_the_booms_frame():
    """The existing consumer, unchanged: oc_view_story.select_sources reads seed.skyview into the orientation frame
    every reader gets first. Before K1 the same SkyView, a root child only the job names, was soft history (priority 2,
    'unlinked historical orientation') that the selection target can drop, and an outside one was never read."""
    import oc_view_story as S
    job = template_job("SkyView: [ap:SKY001]   (optional; only when one was written for this job)")

    def rows(skyview):
        return [story_row(1, "ROOT01", "⚡ QUICK PROGRAM · boom-fed", note(map_handles=[], skyview=skyview), parent=None,
                          tags=["prog-root"]),
                story_row(2, "JOB001", "⚡ QUICK · boom-fed", job, tags=["prog-result"]),
                story_row(3, "SKY001", "SkyView · boom-fed · rev 1", "SKYVIEW BODY: Dan's purpose, in his words.",
                          tags=["prog-skyview"])]

    seeded, before = rows("[ap:SKY001]"), rows(None)
    after = S.select_sources(seeded, {})
    sky = [item for item in after["items"] if item["id"] == seeded[2]["id"]]
    assert [(item["class"], item["section"]) for item in sky] == [("skyview", "orientation")]
    assert "SKYVIEW BODY" in after["orientation"]
    assert seeded[2]["id"] in [source["id"] for source in after["purposeSources"]]
    interface = registry_from_note(seeded[0]["note"], history=False)[0]
    assert "[ap:SKY001]" in S._required_references(seeded, interface)   # read even when it lives outside the root

    old = S.select_sources(before, {})
    soft = [item for item in old["inventory"] if item["id"] == before[2]["id"]]
    assert [(item["class"], item["section"], item["attribution"]) for item in soft] == \
        [("skyview", "history", "unlinked historical orientation")]
    assert "SKYVIEW BODY" not in old["orientation"]
    assert "[ap:SKY001]" not in S._required_references(before, registry_from_note(before[0]["note"],
                                                                                              history=False)[0])
