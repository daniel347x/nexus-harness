"""Regression and static guard for canonical launcher paths (`published_source.stable_entry`, U06-L4).

Contract: UnitSpec [ap:C7MJ6Y] rev 4 · LOCKED (§2.7, §6.4, §9, §14).
Every reusable prompt, socket, message, or printed command emitted by the 15 writers and `oc_ask.OC_SH`
must resolve via `published_source.stable_entry(..., origin=__file__)` rather than embedding a runtime
snapshot path (`/var/lib/opencode-companion/runtime/…`) or hardcoded checkout path, while internal
same-snapshot child subprocess calls stay pinned to `HERE`/`REPO`/`Path(__file__)`.
"""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import re
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _make_bound_snapshot(tmp_path: Path, *, commit: str = "a" * 40, checkout_name: str = "canonical-checkout") -> tuple[Path, Path]:
    """Create a real bound runtime snapshot with `.published-source.json` pointing at a distinct checkout."""
    snap = tmp_path / "var" / "lib" / "opencode-companion" / "runtime" / "opencode-companion" / commit
    (snap / "scripts").mkdir(parents=True)
    checkout = tmp_path / checkout_name / "opencode-companion"
    (checkout / "scripts").mkdir(parents=True)
    (snap / ".published-source.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "repository": "opencode-companion",
                "remote": "origin",
                "branch": "main",
                "commit": commit,
                "tree": "b" * 40,
                "root": str(snap),
                "checkout": str(checkout),
            }
        ),
        encoding="utf-8",
    )
    return snap, checkout


def _load_from_snapshot(snap: Path, rel_script: str, module_name: str):
    """Copy a script into the bound snapshot and import it with `__file__` inside the snapshot."""
    src = SCRIPTS_DIR / rel_script
    dst = snap / "scripts" / rel_script
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    spec = importlib.util.spec_from_file_location(module_name, dst)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _bind_file(monkeypatch, module, snap: Path, rel_script: str) -> Path:
    """Point an already-imported module's `__file__` at the bound snapshot path."""
    target = snap / "scripts" / rel_script
    target.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(module, "__file__", str(target))
    return target


# ---------------------------------------------------------------------------
# 1. Failing-at-base snapshot-path regression + internal subprocess pin guard
# ---------------------------------------------------------------------------

def test_bound_snapshot_optimizer_emits_canonical_and_keeps_internal_subprocesses_pinned(tmp_path, monkeypatch):
    """From a bound runtime snapshot, oc_optimizer's reusable prompts/commands use stable_entry,
    while its internal child subprocesses (_meta_now, start_seat) stay pinned to the snapshot."""
    snap, checkout = _make_bound_snapshot(tmp_path)
    mod = _load_from_snapshot(snap, "oc_optimizer.py", "_test_snap_oc_optimizer")

    expected_oc = checkout / "scripts" / "oc.sh"
    expected_seat = checkout / "scripts" / "oc_seat.sh"
    snap_oc = snap / "scripts" / "oc.sh"
    snap_seat = snap / "scripts" / "oc_seat.sh"

    assert mod.LAUNCHER == f"bash {expected_oc}"
    assert mod.SEAT_SCRIPT == expected_seat
    assert str(snap) not in mod.LAUNCHER
    assert str(snap) not in str(mod.SEAT_SCRIPT)

    records = {"name": "[ap:PROG01] Demo", "quick": True, "plan": "[ap:JOB001]", "maps": ["[ap:MAP001]"]}
    tower_prompt = mod.compose_prompt(
        program="[ap:PROG01]", records=records, blocks=[], line_error=None, closed=set(), note="check", mode="tower",
    )
    clock_prompt = mod.compose_prompt(
        program="[ap:PROG01]", records=records, since=1700000000.0, until=1700003600.0,
        digest_path="/tmp/digest.md", previous=None, blocks=[], line_error=None, closed=set(), note=None, mode="clock",
    )
    wait_cmd = mod.wait_line("cc-12345678-1234-1234-1234-123456789abc")
    printed_seat_cmd = mod.seat_command("quick-sol61-xhigh", "[ap:SOCK01]", "[ap:PROG01]")
    ring = mod.ring_text("[ap:PROG01]", "Demo", {})
    fleet = mod.fleet_brief("FO-1", tmp_path / "fleet", 1700000000.0, [], None)

    for label, text in (
        ("tower", tower_prompt),
        ("clock", clock_prompt),
        ("ring_text", ring),
        ("fleet_brief", fleet),
    ):
        assert f"bash {expected_oc}" in text, f"{label} did not emit canonical oc.sh"
        assert str(snap) not in text, f"{label} leaked runtime snapshot path"

    assert f"bash {expected_seat} wait cc-12345678-1234-1234-1234-123456789abc" in wait_cmd
    assert str(snap) not in wait_cmd
    assert printed_seat_cmd[:2] == ["bash", str(expected_seat)]

    # Over-correction counterweight (§6.4 / §14): internal subprocesses stay same-snapshot.
    seen_calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        seen_calls.append(list(argv))
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    mod._meta_now("[ap:PROG01]")
    assert seen_calls[-1][:2] == ["bash", str(snap_oc)]

    mod.start_seat("quick-sol61-xhigh", "[ap:SOCK01]", "[ap:PROG01]")
    assert seen_calls[-1][:2] == ["bash", str(snap_seat)]


# ---------------------------------------------------------------------------
# 2. Multi-path daily_brief (including 95a5d8ae/ed20f3b4 systemd path) & CLI
# ---------------------------------------------------------------------------

def test_bound_snapshot_engine_daily_brief_and_cli_emit_canonical_paths(tmp_path, monkeypatch, capsys):
    """oc_engine.daily_brief (all repo/scripts/systemd/status paths) and `daily` CLI wait/dry-run lines
    never embed runtime snapshot paths when running from a bound snapshot."""
    snap, checkout = _make_bound_snapshot(tmp_path)
    mod = _load_from_snapshot(snap, "oc_engine.py", "_test_snap_oc_engine")

    expected_oc = checkout / "scripts" / "oc.sh"
    expected_seat = checkout / "scripts" / "oc_seat.sh"

    assert mod.LAUNCHER == f"bash {expected_oc}"

    brief = mod.daily_brief("DP-20261207-113000", tmp_path / "run", 1700000000.0, {}, None, None)
    for expected in (
        f"bash {expected_oc}",
        str(checkout / "scripts" / "oc_engine.py"),
        f"bash {checkout / 'proxy' / 'oc_payload_proxy.sh'} status.",
        f"bash {checkout / 'transcription-pane' / 'start.sh'} status.",
        f"bash {checkout / 'scripts' / 'claude_host.sh'} call health.",
        str(checkout / "docs"),
        f"5. The scripts and their units: {checkout / 'scripts'} (the unit templates in {checkout / 'scripts' / 'systemd'})",
        f"8. Git: {checkout} and nexus-data:",
        f"against {checkout / 'scripts' / 'systemd'} ",
    ):
        assert expected in brief, f"missing canonical path in daily_brief: {expected}"
    assert str(snap) not in brief
    assert "/var/lib/opencode-companion/runtime" not in brief

    monkeypatch.setattr(mod, "daily", lambda dry_run=False: (
        {"state": "dry run", "code": 0, "brief": brief, "reason": "nothing started"}
        if dry_run else
        {"state": "started", "code": 0, "run": "DP-1", "session": "cc-11111111-2222-3333-4444-555555555555",
         "reason": "fresh", "folder": str(tmp_path / "run")}
    ))

    assert mod.main(["daily", "--dry-run"]) == 0
    dry_out = capsys.readouterr().out
    assert str(checkout / "agents" / "memory" / "engine-daily.md") in dry_out
    assert str(snap) not in dry_out

    assert mod.main(["daily"]) == 0
    start_out = capsys.readouterr().out
    assert f"Wait: bash {expected_seat} wait cc-11111111-2222-3333-4444-555555555555 --max 540" in start_out
    assert str(snap) not in start_out


# ---------------------------------------------------------------------------
# 3. Targeted dynamic checks for materially distinct emitter constructions
# ---------------------------------------------------------------------------

def test_bound_snapshot_oc_ask_constant_and_claims_emit_canonical_while_ingest_stays_pinned(tmp_path, monkeypatch):
    """Hardcoded checkout literal cleanup in oc_ask.OC_SH and memory/claims._first_message,
    preserving memory/claims._ingest's internal same-snapshot subprocess call."""
    snap, checkout = _make_bound_snapshot(tmp_path)
    expected_oc = checkout / "scripts" / "oc.sh"
    expected_seat = checkout / "scripts" / "oc_seat.sh"

    ask_mod = _load_from_snapshot(snap, "oc_ask.py", "_test_snap_oc_ask")
    assert ask_mod.OC_SH == f"bash {expected_oc}"
    assert str(snap) not in ask_mod.OC_SH
    assert "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion" not in ask_mod.OC_SH

    claims_mod = _load_from_snapshot(snap, "memory/claims.py", "_test_snap_memory_claims")
    msg = claims_mod._first_message(
        {"run": "CW-20261207-120000", "since": 1700000000000, "until": 1700086400000, "digests": []},
        tmp_path / "cw",
        {"seats": {}, "workflowy": {"working_parent": "[ap:WORK01]"}},
        "cc-aaaaaaaa-1111-2222-3333-444444444444",
    )
    assert f"bash {shlex.quote(str(expected_oc))}" in msg
    assert f"bash {shlex.quote(str(expected_seat))}" in msg
    assert str(snap) not in msg
    assert "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion" not in msg

    # Internal subprocess in claims._ingest remains same-snapshot (snap/scripts/oc.sh).
    seen: list[list[str]] = []
    monkeypatch.setattr(
        claims_mod.subprocess,
        "run",
        lambda cmd, **kw: seen.append(list(cmd)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    claims_mod._ingest("1,2")
    assert seen == [["bash", str(snap / "scripts" / "oc.sh"), "mem", "ingest", "--levels", "1,2", "--no-embed"]]

    # engine/seats/batch.LAUNCHER resolves canonical scripts/oc.sh (Desk-411 Cause 1, EW9074).
    import engine.seats.batch as real_batch
    snap_batch = snap / "scripts" / "engine" / "seats" / "batch.py"
    snap_batch.parent.mkdir(parents=True, exist_ok=True)
    snap_batch.write_text((SCRIPTS_DIR / "engine" / "seats" / "batch.py").read_text(encoding="utf-8"), encoding="utf-8")
    from published_source import stable_entry
    assert str(stable_entry("scripts/oc.sh", origin=snap_batch)) == str(expected_oc)
    assert str(snap) not in str(stable_entry("scripts/oc.sh", origin=snap_batch))
    assert real_batch.LAUNCHER.endswith("/scripts/oc.sh")


def test_bound_snapshot_shlex_quote_and_join_writers_emit_canonical_paths(tmp_path, monkeypatch, capsys):
    """Covers shlex.quote prompt builders, shlex.join command builders, receipt start_argv, and rearm writers."""
    snap, checkout = _make_bound_snapshot(tmp_path, checkout_name="canonical checkout")
    expected_oc = checkout / "scripts" / "oc.sh"
    expected_seat = checkout / "scripts" / "oc_seat.sh"
    quoted_oc = shlex.quote(str(expected_oc))

    import conductor_bookkeeping
    import oc_allocator_plan
    import oc_archive_cut
    import oc_html
    import oc_launch
    import oc_quick
    import oc_relay
    import oc_view
    import oc_view_answer
    import oc_view_find
    import oc_view_now
    import oc_view_research

    for mod, rel in (
        (oc_view_answer, "oc_view_answer.py"),
        (oc_view_research, "oc_view_research.py"),
        (oc_view_find, "oc_view_find.py"),
        (oc_view_now, "oc_view_now.py"),
        (oc_view, "oc_view.py"),
        (oc_html, "oc_html.py"),
        (oc_launch, "oc_launch.py"),
        (oc_quick, "oc_quick.py"),
        (oc_relay, "oc_relay.py"),
        (oc_allocator_plan, "oc_allocator_plan.py"),
        (oc_archive_cut, "oc_archive_cut.py"),
        (conductor_bookkeeping, "conductor_bookkeeping.py"),
    ):
        _bind_file(monkeypatch, mod, snap, rel)

    # shlex.quote prompt writers: oc_view_answer, oc_view_research (sealed + tool), oc_allocator_plan
    ans_scratch = tmp_path / "ans"
    ans = oc_view_answer.prepare_answer(
        {"runId": "r1", "target": "[ap:PROG01]", "title": "Demo", "scratch": str(ans_scratch)},
        "Prompt body",
        clauses=[],
    )
    assert f"bash {quoted_oc}" in ans["brief"] and str(snap) not in ans["brief"]

    res_scratch = tmp_path / "res"
    sealed = oc_view_research.prepare_research(
        {"runId": "r2", "target": "[ap:PROG01]", "title": "Demo", "scratch": str(res_scratch)},
        {"text": "Packet", "inventory": [], "orientation": "Frame", "toc": ""},
    )
    assert f"bash {quoted_oc}" in sealed["prompt"] and str(snap) not in sealed["prompt"]

    tool_res = oc_view_research.prepare_research(
        {"runId": "r3", "target": "[ap:PROG01]", "title": "Demo", "scratch": str(tmp_path / "res2")},
        {"text": "Packet", "inventory": [], "orientation": "Frame", "toc": ""},
        tools={"ceiling": 200_000, "selection": 100_000, "route": "gathered", "job": "select"},
    )
    assert f"bash {quoted_oc}" in tool_res["prompt"] and str(snap) not in tool_res["prompt"]

    # oc_allocator_plan.efficient_set (unavailable branch needs no solver)
    monkeypatch.setattr(oc_allocator_plan, "solve", lambda *a, **k: {})
    problem = {
        "language": {
            "classes": {"urgent": {"patience_hours": 1, "share": 1.0}},
            "care": {"strict": {"importance": 9}, "open": {"importance": 5}},
            "defaults": {"solve_seconds": 1},
            "tiers": {},
        },
        "programs": [
            {"key": "[ap:PROG01]", "class": "urgent", "care": "open", "share": 1.0, "patience_hours": 1,
             "ladders": {}, "role_overrides": {}, "audit_levels": []},
        ],
    }
    rows = oc_allocator_plan.efficient_set(problem, "[ap:PROG01]")
    assert rows and f"bash {quoted_oc} allocator set" in rows[0]["command"] and str(snap) not in rows[0]["command"]

    # shlex.join command builders: oc_launch, oc_quick, oc_archive_cut
    rerun = oc_launch.rerun_command(
        SimpleNamespace(
            program="[ap:PROG01]", self_resume=False, resume=False, authority="Dan",
            model="anthropic/claude-opus-5-5", variant="xhigh", brief=[], name=None,
            target=None, quick=True, human_present=False, force=False,
        )
    )
    assert shlex.split(rerun)[:2] == ["bash", str(expected_oc)] and str(snap) not in rerun

    relaunch = oc_quick.relaunch_command(
        "[ap:PROG01]", "anthropic/claude-opus-5-5", "xhigh", "Dan", "Demo"
    )
    assert shlex.split(relaunch)[:2] == ["bash", str(expected_oc)] and str(snap) not in relaunch

    oc_archive_cut.print_next_calls(
        {"title": "Demo", "ap_id": "[ap:PROG01]", "uuid": "u" * 36},
        "dock-1", "cut-001", 1, path="/mnt/c/tmp/a.json", frozen=["f1"],
    )
    cut_out = capsys.readouterr().out
    assert shlex.join(["bash", str(expected_oc), "export", "now", "dock-1", "--reason", "cut-001"]) in cut_out
    assert str(snap) not in cut_out

    # oc_view_find, oc_view_now, oc_relay, conductor_bookkeeping
    fp = oc_view_find.find_prompt("where is it?", index_path="/tmp/i", answer_path="/tmp/a", programs=1, recent=0)
    assert str(expected_oc) in fp and str(snap) not in fp
    find_wait = oc_view_find.wait_on_line({"runId": "find-1"}, 30)
    assert str(expected_oc) in find_wait and str(snap) not in find_wait

    now_wait = oc_view_now.wait_on_line([("[ap:PROG01]", "run-1")], 30)
    assert str(expected_oc) in now_wait and str(snap) not in now_wait

    relay_rearm = oc_relay.rearm_line("series-1", 6900)
    assert str(expected_oc) in relay_rearm and str(snap) not in relay_rearm

    fake_journal = SimpleNamespace(data={"starts": {"j1": {"kind": "seat", "target": "cc-1"}}})
    wt = conductor_bookkeeping._wait_target(fake_journal, {"key": "j1", "compiled_start": {}}, 3000)
    assert shlex.split(wt["rearm"])[:2] == ["bash", str(expected_oc)] and str(snap) not in wt["rearm"]
    rt = conductor_bookkeeping.BookkeepingRuntime(None)
    assert rt.launcher == str(expected_oc) and str(snap) not in rt.launcher

    # oc_html.open_report (seat line, structured receipt start_argv, land line)
    async def fake_find_home(_wf, _about):
        return {"state": "live", "core": "PROG01", "subject": "[ap:PROG01]", "root": {"id": "root-1"}, "children": []}

    async def fake_programs(_wf, _home, _also):
        return [], []

    async def fake_call(_wf, family, verb, _params):
        if (family, verb) == ("anchor", "point.capture"):
            return {"ap_id": "[ap:RPT001]"}
        return {"success": True}

    async def fake_gather_words(_wf, _home, _ident):
        return ""

    async def fake_card_lines(_wf, _programs, _item):
        return []

    class FakeExporter:
        repo = SimpleNamespace(path=tmp_path / "nexus")

        async def folder_for(self, _about, *, token):
            p = tmp_path / "nexus" / "artifacts" / token
            p.mkdir(parents=True, exist_ok=True)
            return p

    monkeypatch.setattr(oc_html, "find_home", fake_find_home)
    monkeypatch.setattr(oc_html, "_programs", fake_programs)
    monkeypatch.setattr(oc_html, "_exporter", lambda _wf, _clock: FakeExporter())
    monkeypatch.setattr(oc_html.phone_links_server, "address", lambda ident: f"https://example/{ident}")
    monkeypatch.setattr(oc_html, "_call", fake_call)
    monkeypatch.setattr(oc_html, "gather_words", fake_gather_words)
    monkeypatch.setattr(oc_html, "_card_lines", fake_card_lines)

    receipt: dict = {}
    html_lines = asyncio.run(
        oc_html.open_report(
            None, about="[ap:PROG01]", name="Demo", trigger="stop", brief="Brief", by="cc-1",
            clock=lambda: 1700000000.0, receipt_out=receipt,
        )
    )
    joined_html = "\n".join(html_lines)
    assert f"bash {expected_seat} quick" in joined_html
    assert f"bash {expected_oc} html land" in joined_html
    assert receipt["report"]["start"][:2] == ["bash", str(expected_seat)]
    assert str(snap) not in joined_html

    # oc_view.run_result_pages fork-question command hint
    class FakeWF:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def read_note(self, _handle):
            return ("[ap:FRK001] 🍴 Result · Demo", "ROUTE: DIRECT\n")

    import oc_view_find as vf_mod
    monkeypatch.setattr(oc_view, "Workflowy", FakeWF)
    monkeypatch.setattr(vf_mod, "read_fork_dates", lambda _forks: {})
    monkeypatch.setattr(vf_mod, "page_facts", lambda _note: {"fork": "ses_fork1", "ms": "374", "route": "DIRECT",
                                                             "reported": True, "programs": [], "humanHandle": None})
    monkeypatch.setattr(oc_view, "last_words", lambda _fork: (None, None))
    rc = asyncio.run(oc_view.run_result_pages(SimpleNamespace(hint="Why?", json=False), ["[ap:FRK001]"]))
    assert rc == 0
    view_out = capsys.readouterr().out
    assert f"bash {expected_oc} ask ses_fork1 --max 540" in view_out
    assert str(snap) not in view_out


# ---------------------------------------------------------------------------
# 4. Static AST + source guard across all 15 writers, oc_ask.OC_SH & allowlist
# ---------------------------------------------------------------------------

# The 15 reusable writers + oc_ask.OC_SH from UnitSpec [ap:C7MJ6Y] §6.4.
REQUIRED_STABLE_WRITERS: dict[str, tuple[str, ...]] = {
    "oc_optimizer.py": ("<module>", "compose_prompt", "ring_text", "fleet_brief"),
    "oc_engine.py": ("daily_brief", "main"),
    "oc_view_answer.py": ("prepare_answer",),
    "oc_view_research.py": ("prepare_research", "_prepare_tool_research", "trim_research"),
    "oc_view_find.py": ("find_prompt", "wait_on_line"),
    "oc_view_now.py": ("wait_on_line",),
    "oc_view.py": ("run_result_pages",),
    "oc_html.py": ("open_report",),
    "memory/claims.py": ("_first_message",),
    "oc_launch.py": ("rerun_command",),
    "oc_quick.py": ("relaunch_command",),
    "oc_relay.py": ("start", "rearm_line"),
    "oc_allocator_plan.py": ("efficient_set",),
    "oc_archive_cut.py": ("print_next_calls",),
    "conductor_bookkeeping.py": ("_wait_target", "BookkeepingRuntime.__init__"),
    "oc_ask.py": ("<module>",),
    "engine/seats/batch.py": ("<module>",),  # Desk offer launcher (EW9074)
}

# Explicit same-snapshot internal child subprocess allowlist (§6.4 / §14 Over-correction counterweight).
# Keyed by (relative_path, enclosing_function_or_<module>) -> expected substring proving it stays pinned.
INTERNAL_SUBPROCESS_ALLOWLIST: dict[tuple[str, str], str] = {
    ("oc_optimizer.py", "_meta_now"): 'HERE / "oc.sh"',
    ("oc_optimizer.py", "start_seat"): 'HERE / "oc_seat.sh"',
    ("oc_desk.py", "ingest_level5"): 'REPO / "scripts/oc.sh"',
    ("oc_desk.py", "cmd_finish"): 'REPO / "scripts/oc.sh"',
    ("oc_desk.py", "explain_door"): 'REPO / "scripts/oc.sh"',
    ("oc_switchboard.py", "run_verb"): 'Path(__file__).with_name("oc.sh")',
    ("memory/claims.py", "_ingest"): 'REPO / "scripts/oc.sh"',
    ("oc_relay.py", "spawn_owner"): 'Path(__file__).with_name("oc.sh")',
    ("oc_relay.py", "Runtime.ledger"): 'Path(__file__).with_name("oc.sh")',
}

# All production files/scopes legitimately permitted to build same-snapshot oc.sh/oc_seat.sh
# paths for immediate internal subprocess execution (never reusable prompts or printed commands).
REPO_INTERNAL_PIN_SCOPES: set[tuple[str, str]] = {
    *INTERNAL_SUBPROCESS_ALLOWLIST.keys(),
    ("claude_headless/login_warnings.py", "<module>"),
    ("engine/keeper.py", "<module>"),
    ("engine/seats/handover.py", "RealStarter.start"),
    ("engine/switchboard/actions.py", "<module>"),
    ("engine/switchboard/conductor_forks.py", "<module>"),
    ("engine/switchboard/return_actions.py", "<module>"),
    ("history_restore_proof.py", "Proof.cli"),
    ("history_restore_proof.py", "Proof.two_terminal_runs"),
    ("oc_allocator.py", "<module>"),
    ("oc_allocator_queue.py", "card_done"),
    ("oc_census.py", "_vitals"),
    ("oc_census.py", "intake_available"),
    ("oc_census.py", "publish_items"),
    ("oc_feature_smoke.py", "<module>"),
    ("oc_fork_packet.py", "<module>"),
    ("oc_inbox_agent.py", "<module>"),
    ("oc_meter_check.py", "after_build"),
    ("oc_seal.py", "start_archive_child"),
    ("oc_view_run.py", "spawn_owner"),
    ("oc_wfsize.py", "<module>"),
    ("usage_db_quota.py", "<module>"),
}

_PINNED_LAUNCHER_RE = re.compile(
    r"(?:HERE|REPO|SCRIPT_DIR|__file__|with_name|dirname|abspath)[^\n]*(?:oc\.sh|oc_seat\.sh)"
)
_HARDCODED_CHECKOUT_RE = re.compile(
    r"/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/(?:oc\.sh|oc_seat\.sh)"
)


def _enclosing_map(tree: ast.AST) -> dict[int, str]:
    mapping: dict[int, str] = {}

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.stack: list[str] = []

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.stack.append(node.name)
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                mapping[ln] = ".".join(self.stack)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

    Visitor().visit(tree)
    return mapping


def _find_node(tree: ast.AST, qualname: str) -> ast.AST:
    if qualname == "<module>":
        return tree
    parts = qualname.split(".")
    cur: ast.AST = tree
    for part in parts:
        found = None
        for child in ast.iter_child_nodes(cur):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == part:
                found = child
                break
        assert found is not None, f"missing AST node {qualname}"
        cur = found
    return cur


def _calls_stable_entry(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            fn = sub.func
            if isinstance(fn, ast.Name) and fn.id == "stable_entry":
                return True
            if isinstance(fn, ast.Attribute) and fn.attr == "stable_entry":
                return True
    return False


def test_static_inventory_of_15_writers_oc_ask_and_subprocess_allowlist():
    """Verify every one of the 15 writers + oc_ask.OC_SH calls stable_entry with zero pinned/hardcoded
    reusable paths, internal subprocesses remain pinned, and no unallowlisted pinned writer exists in scripts/."""
    # (A) Every required writer target uses stable_entry and contains no snapshot-pinned launcher expression.
    for rel, scopes in REQUIRED_STABLE_WRITERS.items():
        path = SCRIPTS_DIR / rel
        src = path.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src, filename=rel)
        fmap = _enclosing_map(tree)

        for scope in scopes:
            node = _find_node(tree, scope)
            assert _calls_stable_entry(node), f"{rel}:{scope} does not call stable_entry()"

            if scope == "<module>":
                # Check top-level lines (not inside functions/classes, and skipping docstrings/comments)
                doc_end = 0
                if (isinstance(tree, ast.Module) and tree.body and isinstance(tree.body[0], ast.Expr)
                        and isinstance(tree.body[0].value, ast.Constant) and isinstance(tree.body[0].value.value, str)):
                    doc_end = tree.body[0].end_lineno or 0
                check_lines = [
                    (ln, lines[ln - 1])
                    for ln in range(doc_end + 1, len(lines) + 1)
                    if ln not in fmap and not lines[ln - 1].lstrip().startswith("#")
                ]
            else:
                start_ln = getattr(node, "lineno", 1)
                end_ln = getattr(node, "end_lineno", start_ln)
                check_lines = [
                    (ln, lines[ln - 1])
                    for ln in range(start_ln, end_ln + 1)
                    if not lines[ln - 1].lstrip().startswith("#")
                ]

            for ln, line in check_lines:
                if "stable_entry" in line:
                    continue
                assert not _PINNED_LAUNCHER_RE.search(line), (
                    f"{rel}:{ln} ({scope}) still constructs a snapshot-pinned launcher path: {line.strip()}"
                )
                if rel == "oc_ask.py" and line.lstrip().startswith("OC_SH"):
                    assert not _HARDCODED_CHECKOUT_RE.search(line), (
                        f"oc_ask.py:{ln} OC_SH still uses a hardcoded checkout path: {line.strip()}"
                    )
                elif rel != "oc_ask.py":
                    assert not _HARDCODED_CHECKOUT_RE.search(line), (
                        f"{rel}:{ln} ({scope}) still uses a hardcoded checkout path: {line.strip()}"
                    )

        # Extra check for oc_engine.daily_brief: no HERE / REPO paths remain in the daily brief body.
        if rel == "oc_engine.py":
            db_node = _find_node(tree, "daily_brief")
            for sub in ast.walk(db_node):
                if isinstance(sub, ast.Name) and sub.id in ("HERE", "REPO"):
                    raise AssertionError(
                        f"oc_engine.py:{sub.lineno} daily_brief still references snapshot-pinned {sub.id}"
                    )

    # (B) Internal same-snapshot subprocess allowlist must remain pinned (anti-over-correction guard).
    for (rel, scope), expected_pin in INTERNAL_SUBPROCESS_ALLOWLIST.items():
        path = SCRIPTS_DIR / rel
        src = path.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src, filename=rel)
        node = _find_node(tree, scope)
        if scope == "<module>":
            segment = src
        else:
            segment = "\n".join(lines[node.lineno - 1 : node.end_lineno])
            assert not _calls_stable_entry(node), (
                f"Over-correction: internal subprocess {rel}:{scope} must stay same-snapshot, not call stable_entry"
            )
        assert expected_pin in segment, (
            f"Internal subprocess {rel}:{scope} lost expected same-snapshot pin {expected_pin!r}"
        )

    # (C) Repository-wide sweep: no unallowlisted production Python file under scripts/ constructs
    # a non-stable_entry HERE/REPO/__file__ path to oc.sh or oc_seat.sh.
    skip_files = {"published_source.py", "prose_shell_test_support.py"}
    unexpected: list[str] = []
    for path in sorted(SCRIPTS_DIR.rglob("*.py")):
        rel = path.relative_to(SCRIPTS_DIR).as_posix()
        if path.name.startswith("test_") or "/test_" in rel or rel.startswith("preload_rewrite/") or rel in skip_files:
            continue
        src = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
        fmap = _enclosing_map(tree)
        for ln, line in enumerate(src.splitlines(), 1):
            stripped = line.lstrip()
            if stripped.startswith("#") or "stable_entry" in line:
                continue
            if _PINNED_LAUNCHER_RE.search(line):
                scope = fmap.get(ln, "<module>")
                if (rel, scope) not in REPO_INTERNAL_PIN_SCOPES:
                    unexpected.append(f"{rel}:{ln} [{scope}] {stripped}")
    assert not unexpected, "Unallowlisted snapshot-pinned oc.sh/oc_seat.sh paths found:\n" + "\n".join(unexpected)
