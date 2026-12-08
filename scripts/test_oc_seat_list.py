"""Offline tests for concise `oc_seat list` (live bases by default; gone count behind --all)."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace

import oc_seat


def _live_session(sid: str, program: str) -> dict:
    return {
        "id": sid,
        "time": {"created": int(datetime.now().timestamp() * 1000)},
        "metadata": {
            "role": "lead",
            "agent": "sol61-xhigh",
            "model": "openai/gpt-6.1",
            "program": program,
            "maps": "[ap:K8FSEV]",
            "skyview": "[ap:SKY001]",
        },
    }


def test_seat_list_shows_live_bases_and_collapses_gone_with_cap_line(monkeypatch, capsys):
    mapping = {
        "sb-live1": "ses_live1",
        "sb-gone1": "ses_gone1",
        "sb-gone2": "ses_gone2",
        "sb-gone3": "ses_gone3",
    }
    monkeypatch.setattr(oc_seat, "map_lock", lambda: nullcontext())
    monkeypatch.setattr(oc_seat, "read_map", lambda: dict(mapping))
    monkeypatch.setattr(oc_seat, "session_of",
                        lambda sid: _live_session(sid, "[ap:PROG01]") if sid == "ses_live1" else None)

    assert oc_seat.cmd_list(SimpleNamespace(program=None, all=False)) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("sb-live1 · lead · sol61-xhigh|openai/gpt-6.1 · [ap:PROG01]")
    assert "GONE" not in out and "sb-gone1" not in out
    assert lines[-1] == "+3 more gone · --all"

    # --all reveals the gone rows with no cap line
    assert oc_seat.cmd_list(SimpleNamespace(program=None, all=True)) == 0
    out_all = capsys.readouterr().out
    assert "sb-live1 · lead" in out_all
    assert "sb-gone1 · GONE (parked session ses_gone1 no longer exists)" in out_all
    assert "sb-gone3 · GONE (parked session ses_gone3 no longer exists)" in out_all
    assert "+3 more gone" not in out_all


def test_seat_list_all_gone_prints_zero_live_and_cap_line(monkeypatch, capsys):
    mapping = {f"sb-gone{i:03d}": f"ses_gone{i:03d}" for i in range(100)}
    monkeypatch.setattr(oc_seat, "map_lock", lambda: nullcontext())
    monkeypatch.setattr(oc_seat, "read_map", lambda: dict(mapping))
    monkeypatch.setattr(oc_seat, "session_of", lambda sid: None)

    assert oc_seat.cmd_list(SimpleNamespace(program=None, all=False)) == 0
    out = capsys.readouterr().out
    assert out == "no live seat bases\n+100 more gone · --all\n"

    # --program filter with only gone bases still stays concise
    assert oc_seat.cmd_list(SimpleNamespace(program="[ap:PROG99]", all=False)) == 0
    out_prog = capsys.readouterr().out
    assert out_prog == "no live seat bases for [ap:PROG99]\n+100 more gone · --all\n"
