"""Tests for bounded text --full and --all in oc_telemetry (both job-context and --phases)."""
from __future__ import annotations

import oc_telemetry as T


def _step(idx: int) -> dict:
    base = 1_796_600_000_000 + idx * 10_000
    return {
        "idx": idx,
        "start": base,
        "end": base + 5_000,
        "wall_ms": 5_000,
        "ms": {k: 1_000 if k == "execution" else 0 for k in T.STEP_PHASES},
        "tool_execution": {"tests": 0, "other": 1_000, "overlap_ms": 0},
        "flags": [],
    }


def _phase_session(sid: str, n_steps: int) -> dict:
    steps = [_step(i) for i in range(n_steps)]
    return {
        "sid": sid,
        "role": "IMPLEMENTER",
        "backend": "opencode",
        "wall_ms": 5_000 * n_steps,
        "active_ms": 5_000 * n_steps,
        "ms": {k: 1_000 * n_steps if k == "execution" else 0 for k in T.STEP_PHASES},
        "shares": {k: 0.2 if k == "execution" else 0.0 for k in T.STEP_PHASES},
        "active_shares": {k: 0.2 if k == "execution" else 0.0 for k in T.STEP_PHASES},
        "tool_execution": {"tests": 0, "other": 1_000 * n_steps, "overlap_ms": 0},
        "helper_wait_ms": {"blocking": 0, "background": 0},
        "overlap_ms": 0,
        "steps": n_steps,
        "completed": n_steps,
        "counts": {"unseparable": 0},
        "step_details": steps,
    }


def _phase_doc(sessions: list[dict], unsupported: list[dict] | None = None) -> dict:
    total = {
        "wall_ms": sum(s["wall_ms"] for s in sessions),
        "active_ms": sum(s["active_ms"] for s in sessions),
        "ms": {k: sum(s["ms"][k] for s in sessions) for k in T.STEP_PHASES},
        "shares": {k: 0.2 if k == "execution" else 0.0 for k in T.STEP_PHASES},
        "active_shares": {k: 0.2 if k == "execution" else 0.0 for k in T.STEP_PHASES},
        "tool_execution": {
            "tests": 0,
            "other": sum(s["tool_execution"]["other"] for s in sessions),
            "overlap_ms": 0,
        },
        "helper_wait_ms": {"blocking": 0, "background": 0},
        "overlap_ms": 0,
        "steps": sum(s["steps"] for s in sessions),
        "completed": sum(s["completed"] for s in sessions),
        "counts": {"unseparable": 0},
    }
    return {
        "total": total,
        "elapsed_ms": total["wall_ms"],
        "sessions": sessions,
        "by_role": {"IMPLEMENTER": total},
        "unsupported": unsupported or [],
        "problems": [],
    }


def test_phase_report_full_caps_single_session_steps_and_all_uncaps():
    doc = _phase_doc([_phase_session("ses_long", 40)])
    out = "\n".join(T.phase_report(doc, full=True))
    assert "  +15 more earlier steps · --all" in out
    assert "  #15 " in out and "  #39 " in out and "  #14 " not in out

    full = "\n".join(T.phase_report(doc, full=True, show_all=True))
    assert "earlier steps · --all" not in full
    assert "  #0 " in full and "  #39 " in full


def test_phase_report_full_caps_multi_session_program_and_unavailable():
    sessions = [_phase_session(f"ses_{i:02d}", 15) for i in range(12)]
    unavail = [{"sid": f"cc-{i:08d}", "reason": "no recording"} for i in range(13)]
    doc = _phase_doc(sessions, unsupported=unavail)

    out = "\n".join(T.phase_report(doc, full=True))
    # Every session summary row still prints, but only newest 10 sessions expand newest 10 steps each.
    assert "ses_00 · IMPLEMENTER" in out and "ses_11 · IMPLEMENTER" in out
    assert "+2 more earlier sessions without step pins · --all" in out
    assert "  +5 more earlier steps · --all" in out
    assert "  +3 more unavailable · --all" in out
    assert "cc-00000012" not in out

    full = "\n".join(T.phase_report(doc, full=True, show_all=True))
    assert "without step pins" not in full and "earlier steps · --all" not in full and "more unavailable" not in full
    assert "cc-00000012" in full


def test_job_context_full_caps_segments_and_largest_items(monkeypatch, capsys):
    def fake_seg(i: int) -> dict:
        return {
            "unit": f"U{i:02d}",
            "sid": f"ses_{i:020d}",
            "sid_short": f"ses_{i:09d}",
            "agent": "quick-sol61-xhigh",
            "model_label": "Sol",
            "role": "IMPLEMENTER",
            "role_source": "launch stamp",
            "socket": f"[ap:S{i:05d}]",
            "job_root": f"[ap:S{i:05d}]",
            "label": "Leg 1",
            "segment": 0,
            "kind": "fresh",
            "start": {"t": 1_796_600_000_000, "idx": 0, "tokens": 10_000},
            "end": {"t": 1_796_600_600_000, "idx": 50, "tokens": 120_000},
            "live": False,
            "boundaries": {},
            "prep_gap": None,
            "phases": {name: {"ms": 60_000, "tokens": 10_000} for name, _ in T.PHASES},
            "growth_by_activity": {"src_read": 50_000},
            "largest": [{"idx": k, "dir": "out", "bytes": (10 - k) * 1000, "what": f"item_{k}"} for k in range(8)],
            "helpers": {"sockets": 0, "result_reads": 0, "session_ids": []},
            "calls": {"src-read": 10},
            "flags": [],
            "notes": [],
            "startup_tokens": 10_000,
            "carried_tokens": None,
            "key": f"ses_{i:020d}#0",
        }

    recs = [fake_seg(i) for i in range(14)]
    monkeypatch.setattr(T, "Inventory", lambda: object())
    monkeypatch.setattr(T, "program_targets", lambda inv, prog: ([], []))
    monkeypatch.setattr(T, "unread_problem", lambda inv, prog: [])
    monkeypatch.setattr(T, "cache_sweep", lambda force=False: {})
    monkeypatch.setattr(T, "run", lambda inv, targets, use_cache: {
        "segments": recs,
        "unsupported": [],
        "problems": [],
        "sessions": {"loaded": 14, "cached": 14, "incremental": 0, "read": 0},
        "timing_ms": {"total": 1.0},
    })

    assert T.main(["[ap:DEMO01]", "--full"]) == 0
    out = capsys.readouterr().out
    assert "+4 more earlier segments · --all" in out
    assert "■ U04 " in out and "■ U13 " in out and "■ U03 " not in out
    # Top 5 largest items kept in full_report.
    assert "item_4" in out and "item_5" not in out

    assert T.main(["[ap:DEMO01]", "--full", "--all"]) == 0
    full = capsys.readouterr().out
    assert "earlier segments · --all" not in full
    assert "■ U00 " in full and "■ U13 " in full
