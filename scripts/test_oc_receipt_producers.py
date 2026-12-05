"""Focused per-producer Contract C (§3) receipt tests across all L4 producers."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import oc_receipt

SCRIPTS = Path(__file__).resolve().parent


def test_producer_opencode_server_emits_not_run_degraded_dry_run_ok_and_failed(capsys, monkeypatch, tmp_path):
    import opencode_server as s

    # Lock held -> not_run, exit 1
    with patch.object(s.fcntl, "flock", side_effect=BlockingIOError):
        rc = s.cli_main(["--json"])
    assert rc == 1
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "not_run"
    assert rec["error"]["code"] == "operation_failed"

    # --check -> dry_run, exit 0
    fake_bin = tmp_path / "opencode"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    with patch.object(s, "BINARY", fake_bin), \
            patch.object(s, "repo_config", return_value={}), \
            patch.object(s, "probe_candidate_config", return_value=None), \
            patch.object(s, "repo_agents", return_value=["a"]), \
            patch.object(s.fcntl, "flock"):
        rc = s.cli_main(["--check", "--json"])
    assert rc == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "dry_run" and rec["error"] is None

    # Generic failure -> failed, exit 1
    with patch.object(s, "BINARY", tmp_path / "missing"), patch.object(s.fcntl, "flock"):
        rc = s.cli_main(["--json"])
    assert rc == 1
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "failed" and rec["error"]["code"] == "operation_failed"

    # Degraded (no Workflowy MCP when daemon unreachable before restart) -> degraded, exit 0
    with patch.object(s, "BINARY", fake_bin), \
            patch.object(s, "repo_config", return_value={}), \
            patch.object(s, "workflowy_gate", return_value=("127.0.0.1", 9999, "127.0.0.1:9999", False)), \
            patch.object(s, "probe_candidate_config", return_value=None), \
            patch.object(s, "repo_agents", return_value=["a"]), \
            patch.object(s, "service_pid", return_value=None), \
            patch.object(s, "install_files", return_value=False), \
            patch.object(s, "replace_service", return_value=(1234, None)), \
            patch.object(s, "oc_info", return_value={"version": "2.3.0"}), \
            patch.object(s, "oc_get", return_value=[{"name": "workflowy", "status": {"status": "failed"}}]), \
            patch.object(s, "sweep_strands"), \
            patch.object(s.time, "monotonic", side_effect=[0.0, 200.0]), \
            patch.object(s.fcntl, "flock"):
        rc = s.cli_main(["--json"])
    assert rc == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "degraded" and rec["error"] is None


def test_producer_oc_upgrade_check_emits_checks_failed_and_ok(tmp_path):
    home = tmp_path / "home"
    bin_dir = home / ".opencode" / "bin"
    bin_dir.mkdir(parents=True)
    fake_bin = bin_dir / "opencode"
    fake_bin.write_text("#!/usr/bin/env bash\necho 'opencode v2.3.0'\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    # Create a minimal fake clone directory with required sources so --check runs offline.
    src = home / "diagnostics" / "opencode-src" / "opencode-v2.3.1"
    for rel in (
        "packages/ai/src",
        "packages/schema/src",
        "packages/core/src",
        "packages/protocol",
        "packages/server/src",
    ):
        (src / rel).mkdir(parents=True, exist_ok=True)
    (src / "packages/protocol/openapi.json").write_text("{}", encoding="utf-8")
    (src / "packages/server/src/process.ts").write_text("", encoding="utf-8")

    env = dict(os.environ, HOME=str(home))
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "oc_upgrade.sh"), "--check", "--json", "v2.3.1"],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert proc.returncode == 4
    rec = oc_receipt.read_receipt(proc.stdout)
    assert rec is not None
    assert rec["outcome"] == "failed"
    assert isinstance(rec["checks_failed"], int) and rec["checks_failed"] > 0
    assert rec["error"]["code"] == "operation_failed"


def test_producer_oc_archive_daily_emits_report_path_and_lock_not_run(capsys, monkeypatch, tmp_path):
    import oc_archive_daily as d

    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(tmp_path / "archive" / "cuts.jsonl"))

    class FakeWF:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *exc):
            return False

    async def fake_archive_batch(wf, args, export_pending):
        return {"archives": [], "sealed_programs": [], "quick_seals": [], "sealed_summary": "0 sealed"}

    async def fake_discover(wf, failures):
        return []

    monkeypatch.setattr(d, "Workflowy", FakeWF)
    monkeypatch.setattr(d, "archive_batch", fake_archive_batch)
    monkeypatch.setattr(d, "discover", fake_discover)
    rc = d.main(["--json"])
    assert rc == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "dry_run"
    assert rec["report"] and Path(rec["report"]["path"]).is_file()

    import fcntl
    with patch.object(fcntl, "flock", side_effect=BlockingIOError):
        rc = d.main(["--apply", "--json"])
    assert rc == 2
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "not_run"


def test_producer_oc_peek_emits_window_tools_empty_vs_null(capsys, monkeypatch):
    import oc_peek

    session = {"id": "ses_peek1", "title": "t", "agent": "sol61-xhigh"}
    msgs_with_tools = [{
        "id": "m1", "type": "assistant", "time": {"created": 1000},
        "content": [
            {"type": "tool", "name": "shell", "state": {"status": "running"}},
            {"type": "tool", "name": "read", "state": {"status": "completed"}},
        ],
    }]
    msgs_no_tools = [{"id": "m1", "type": "assistant", "time": {"created": 1000}, "content": [{"type": "text", "text": "hi"}]}]

    monkeypatch.setattr(oc_peek, "oc_sessions", lambda: [session])
    monkeypatch.setattr(oc_peek, "oc_status", lambda: (True, {"ses_peek1": "busy"}))
    monkeypatch.setattr(oc_peek, "conversation", lambda sid, original=False: {"messages": msgs_with_tools, "copy": "live", "label": "live"})

    with pytest.raises(SystemExit) as exc:
        oc_peek.main(["--sid", "ses_peek1", "--turns", "1", "--json"])
    assert exc.value.code == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "ok" and rec["session"] == "ses_peek1"
    assert rec["tools"] == [{"name": "shell", "state": "running"}, {"name": "read", "state": "completed"}]

    monkeypatch.setattr(oc_peek, "conversation", lambda sid, original=False: {"messages": msgs_no_tools, "copy": "live", "label": "live"})
    with pytest.raises(SystemExit) as exc:
        oc_peek.main(["--sid", "ses_peek1", "--turns", "1", "--json"])
    assert exc.value.code == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["tools"] == []

    # Index mode -> tools is null (not a window mode)
    with pytest.raises(SystemExit) as exc:
        oc_peek.main(["--sid", "ses_peek1", "--index", "--json"])
    assert exc.value.code == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["tools"] is None


def test_producer_oc_html_open_emits_report_id_folder_start_argv(capsys, monkeypatch, tmp_path):
    import oc_html

    async def fake_run(args, receipt_out=None):
        if receipt_out is not None:
            receipt_out.update(
                root="[ap:PROG01]",
                socket="[ap:RPT123]",
                report={
                    "id": "[ap:RPT123]",
                    "folder": str(tmp_path / "report-RPT123"),
                    "start": ["bash", str(SCRIPTS / "oc_seat.sh"), "quick", "--agent", "quick-opus55-xhigh",
                              "--socket", "[ap:RPT123]", "--row", "RESEARCH.explain", "--no-wait"],
                },
            )
        return ["🖼️ report [ap:RPT123] · Demo · being written"]

    monkeypatch.setattr(oc_html, "_run", fake_run)
    rc = oc_html.main(["open", "--about", "[ap:PROG01]", "--name", "Demo", "--trigger", "stop", "--json"])
    assert rc == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "ok" and rec["root"] == "[ap:PROG01]"
    assert rec["report"]["id"] == "[ap:RPT123]"
    assert rec["report"]["folder"] == str(tmp_path / "report-RPT123")
    assert isinstance(rec["report"]["start"], list) and rec["report"]["start"][2] == "quick"


def test_producer_oc_seat_quick_dispatch_and_fork_retag_failure_emit_receipts(capsys, monkeypatch):
    import oc_seat

    # quick --no-wait --json reuses start_quick's allocated callback
    def fake_start_quick(**kw):
        kw["allocated"](session="cc-11111111-2222-3333-4444-555555555555",
                        socket=kw["socket"], agent=kw["agent"])
        return "cc-11111111-2222-3333-4444-555555555555"

    monkeypatch.setattr(oc_seat, "start_quick", fake_start_quick)
    monkeypatch.setattr(oc_seat, "seal_warning", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "then_start", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "no_doorbell", lambda sid: 0)
    rc = oc_seat.main(["quick", "--agent", "quick-opus55-high", "--socket", "[ap:SOCK01]",
                       "--program", "[ap:PROG01]", "--no-map", "--no-wait", "--json"])
    assert rc == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "ok"
    assert rec["session"] == "cc-11111111-2222-3333-4444-555555555555"
    assert rec["socket"] == "[ap:SOCK01]" and rec["agent"] == "quick-opus55-high"
    assert rec["root"] == "[ap:PROG01]" and rec["allocation"] == "created" and rec["ignited"] is True

    # dispatch --no-wait --json
    def fake_start_dispatch(**kw):
        kw["allocated"](session="ses_disp1", socket=kw["socket"], agent=kw["agent"])
        return "ses_disp1"

    monkeypatch.setattr(oc_seat, "start_dispatch", fake_start_dispatch)
    rc = oc_seat.main(["dispatch", "--agent", "sol61-xhigh", "--socket", "[ap:SOCK02]",
                       "--program", "[ap:PROG01]", "--no-wait", "--json"])
    assert rc == 0
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "ok" and rec["session"] == "ses_disp1"
    assert rec["socket"] == "[ap:SOCK02]" and rec["allocation"] == "created" and rec["ignited"] is True

    # fork failure during re-tagging retains allocated session + allocation='created' + outcome='failed'
    import oc_pack
    monkeypatch.setattr(oc_pack, "oc_fork", lambda src, before=None: (200, {"id": "ses_fork_retag", "metadata": {}}))
    monkeypatch.setattr(oc_pack, "oc_update_session", lambda sid, **k: (500, "boom"))
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "base_session", lambda b: {
        "id": "ses_base1", "agent": "sol61-xhigh",
        "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"},
        "metadata": {"program": "[ap:PROG01]", "socket": "[ap:BASE01]"},
    })
    monkeypatch.setattr(oc_seat, "_turn_end", lambda b: SimpleNamespace(phase="done", word="done", reasons=[]))
    monkeypatch.setattr(oc_seat, "conductor_of", lambda p: None)
    monkeypatch.setattr(oc_seat, "socket_title", lambda *a, **k: "job")
    monkeypatch.setattr(oc_seat, "SocketRunNumber", lambda s: None)
    monkeypatch.setattr(oc_seat, "parked_day", lambda s: None)
    rc = oc_seat.main(["fork", "--base", "ses_base1", "--socket", "[ap:FORK01]", "--no-wait", "--json"])
    assert rc == 1
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "failed"
    assert rec["session"] == "ses_fork_retag" and rec["socket"] == "[ap:FORK01]"
    assert rec["allocation"] == "created" and rec["ignited"] is False


def test_producer_oc_launch_dry_run_and_failure_emit_receipts(capsys, monkeypatch):
    import oc_launch

    args = SimpleNamespace(
        program="[ap:BAD", seeded=True, resume=False, self_resume=False,
        authority="Dan", model="openai/gpt-6.1-sol", variant="xhigh",
        brief=[], quick=False, human_present=False, name=None, force=False,
        dry_run=True, target=None, allow_gpt62=False, json=True,
    )
    rc = asyncio.run(oc_launch.run(args))
    assert rc == 1
    rec = oc_receipt.read_receipt(capsys.readouterr().out)
    assert rec is not None and rec["outcome"] == "failed" and rec["error"]["code"] == "operation_failed"


def test_producer_oc_quick_consumes_child_receipt_and_carries_root_through(capsys, monkeypatch, tmp_path):
    import oc_quick

    job_file = tmp_path / "job.md"
    job_file.write_text("# Job\nDo it.\n", encoding="utf-8")
    child_receipt = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "ok", session="cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", agent="conductor",
        root="[ap:NEW999]", row=1, allocation="created", ignited=True, bound=True,
    ))
    monkeypatch.setattr(oc_quick, "check", lambda a, j: asyncio.sleep(0, result={
        "parent": {"uuid": "parent-uuid"}, "maps": [], "skyview": None}))
    monkeypatch.setattr(oc_quick, "check_runtimes", lambda *a, **k: "claude")
    monkeypatch.setattr(oc_quick, "create_home", lambda a, j: asyncio.sleep(0, result=("[ap:NEW999]", "root-uuid", "[ap:JOB111]")))
    monkeypatch.setattr(oc_quick, "write_root", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(oc_quick.oc_seat, "start_quick", lambda **k: "ses_worker1")
    monkeypatch.setattr(oc_quick.subprocess, "run", lambda cmd, **k: SimpleNamespace(
        returncode=0, stdout="LAUNCHED · test\n" + child_receipt + "\n", stderr="",
    ))

    rc = oc_quick.main([
        "--parent", "[ap:PAR001]", "--title", "Demo", "--job", str(job_file),
        "--route", "fresh", "--authority", "Dan", "--purpose", "Test", "--owed", "none",
        "--row", "IMPL.primary", "--no-map", "--json",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    # Only ONE trailing receipt line (the child's receipt was consumed, not leaked)
    assert out.count('"receipt":1') == 1
    rec = oc_receipt.read_receipt(out)
    assert rec is not None and rec["outcome"] == "ok"
    assert rec["root"] == "[ap:NEW999]"
    assert rec["session"] == "cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"  # Conductor, NOT worker ses_worker1
    assert rec["row"] == 1 and rec["bound"] is True and rec["ignited"] is True


def test_consumer_handover_realstarter_reads_receipt_and_rejects_prose(monkeypatch):
    from engine.seats import handover
    seen = []
    role = SimpleNamespace(name="inbox", row="MGR_TOOL.inbox", target=0.5)
    rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "ok", session="cc-11111111-2222-4333-8444-555555555555", socket="[ap:SOCK01]",
        agent="quick-opus55-xhigh", allocation="created", ignited=True))
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: (
        seen.append(cmd), SimpleNamespace(returncode=0, stdout=f"started\n{rec}\n", stderr=""))[1])
    sid = handover.RealStarter().start(role, "[ap:SOCK01]", "Inbox-1", "quick-opus55-xhigh", explicit=True)
    assert sid == "cc-11111111-2222-4333-8444-555555555555" and "--json" in seen[0]
    # Prose-only output without a Contract C receipt raises instead of falling back to regex parsing.
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: SimpleNamespace(
        returncode=0, stdout="⚡ QUICK WORKER cc-11111111-2222-4333-8444-555555555555\n", stderr=""))
    with pytest.raises(RuntimeError, match="the seat start failed"):
        handover.RealStarter().start(role, "[ap:SOCK01]", "Inbox-1", "quick-opus55-xhigh", explicit=True)


def test_consumer_conductor_bookkeeping_native_id_reads_receipt_only():
    import conductor_bookkeeping as cb
    compiled = {"owner": "seat", "verb": "quick", "parsed": {}}
    rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "ok", session="ses_abc123", socket="[ap:SOCK02]", allocation="created", ignited=True))
    assert cb._native_id(f"🚀 SEAT ses_abc123\n{rec}\n", compiled) == "ses_abc123"
    assert cb._native_id("🚀 SEAT ses_abc123\n", compiled) is None


def test_consumer_wake_peek_tools_distinguishes_observed_active_and_unobserved(tmp_path):
    cases = [
        (oc_receipt.format_receipt(oc_receipt.build_receipt("ok", tools=[])), "1", "0", ""),
        (oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", tools=[{"name": "bash", "state": "completed"}])), "1", "0", "bash [completed]"),
        (oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", tools=[{"name": "bash", "state": "running"}])), "1", "1", "bash [running]"),
        (oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", tools=[{"name": "read", "state": "pending"}])), "1", "1", "read [pending]"),
        (oc_receipt.format_receipt(oc_receipt.build_receipt("ok", tools=None)), "0", "0", ""),
        ("prose tool[bash] completed without receipt", "0", "0", ""),
    ]
    for i, (text, exp_obs, exp_active, exp_summary) in enumerate(cases):
        f = tmp_path / f"peek_{i}.txt"
        f.write_text(f"▶ title\n{text}\n", encoding="utf-8")
        res = subprocess.run(
            ["bash", "-c",
             f'IFS=$\'\\t\' read -r OBS ACT SUM < <(python3 "{SCRIPTS}/oc_receipt.py" peek-tools --file "{f}" --tsv); '
             'printf "%s|%s|%s" "$OBS" "$ACT" "$SUM"'],
            capture_output=True, text=True, check=True,
        )
        assert res.stdout == f"{exp_obs}|{exp_active}|{exp_summary}"
