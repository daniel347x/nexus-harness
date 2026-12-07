"""OpenCode steering deadlines, with blocked clients in disposable processes, never live sends."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

import oc_steer as S


def probe(mode):
    """A blocked client must not keep either the caller or Python's shutdown waiting."""
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), mode],
                                capture_output=True, text=True, timeout=3)
    except subprocess.TimeoutExpired:
        pytest.fail(f"OpenCode {mode} held the caller past its scaled deadline, including process shutdown")
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(next(line.removeprefix("PROBE: ") for line in result.stdout.splitlines()
                           if line.startswith("PROBE: ")))
    return data, result.stdout


def test_opencode_default_cap_is_sixty_seconds_and_claude_keeps_its_default():
    assert S.OPENCODE_STEER_WAIT == 60.0
    args = S.build_parser().parse_args(["[ap:PROG01]", "--writes", "--file", "-"])
    assert args.deliver_wait == S.CLAUDE_DELIVER_WAIT == 120.0


@pytest.mark.parametrize("mode", ["send", "delivery", "shared"])
def test_opencode_send_and_delivery_cannot_hold_the_caller(mode):
    data, out = probe(mode)
    assert data["elapsed"] < 0.42, out
    assert data["sends"] == 1 and "✅ delivered:" not in out
    if mode == "send":
        assert data["code"] == 1 and "NOT confirmed" in out
        assert data["confirmations"] == 0 and data["receipts"] == []
    else:
        assert data["code"] == 0 and "pending:" in out and "msg_cap" in out
        assert "delivery not confirmed" in out
        assert data["confirmations"] == 1
        assert [r["message_id"] for r in data["receipts"]] == ["msg_cap"]


def test_opencode_explicit_delivery_wait_keeps_its_requested_window():
    data, out = probe("explicit")
    assert 0.55 <= data["elapsed"] < 1.2, out
    assert data["wait_s"] == 0.6 and data["code"] == 0 and data["sends"] == 1
    assert "pending:" in out and "✅ delivered:" not in out


def test_opencode_zero_delivery_wait_still_sends_without_waiting_for_delivery():
    data, out = probe("no_wait")
    assert data["elapsed"] < 0.3 and data["code"] == 0 and data["sends"] == 1, out
    assert "pending:" in out and "✅ delivered:" not in out


@pytest.mark.parametrize("mode, code, words", [
    ("delivered", 0, "✅ delivered:"),
    ("rejected", 1, "NOT confirmed"),
    ("missing", 1, "❌ NOT confirmed:"),
])
def test_opencode_existing_delivery_and_refusal_outcomes_stay_truthful(mode, code, words):
    data, out = probe(mode)
    assert data["code"] == code and data["sends"] == 1 and words in out, out
    if mode == "delivered":
        assert data["wait_s"] == 4.0
    else:
        assert data["receipts"] == []


def _probe(mode):
    """Only the isolated child calls this; every possible network or record edge here is a stub."""
    S.OPENCODE_STEER_WAIT = 0.3
    flags = ["--deliver-wait", "0.6"] if mode == "explicit" else (
        ["--deliver-wait", "0"] if mode == "no_wait" else [])
    args = S.build_parser().parse_args(["[ap:PROG01]", "--writes", "--file", "-", *flags])
    receipts, seen = [], {"sends": 0, "confirmations": 0, "wait_s": None}
    args.on_delivered = receipts.append
    sid = "ses_cap"
    target = {"id": sid, "metadata": {"kind": "seat", "socket": "[ap:SOCK01]"}}
    who = {"kind": "session", "conversation": "ses_caller", "label": "session ses_caller", "reply": None}
    S.oc_status = lambda: (True, {sid: "busy"})

    def send(*a, **kw):
        seen["sends"] += 1
        if mode == "send":
            threading.Event().wait()  # never answers, not merely slower than the cap
        if mode == "shared":
            time.sleep(0.22)          # delivery gets only the remaining part of the same 0.3 s
        return (503, {"message": "not admitted"}) if mode == "rejected" else (200, {"id": "msg_cap"})

    def confirm(sid, mid, wait_s=4.0):
        seen.update(confirmations=seen["confirmations"] + 1, wait_s=wait_s)
        if mode in ("delivery", "shared", "explicit", "no_wait"):
            threading.Event().wait()
        return ("missing", f"{mid} is absent") if mode == "missing" else ("delivered", f"{mid} is in history")

    S.oc_prompt, S.confirm_prompt = send, confirm
    began = time.monotonic()
    code = asyncio.run(S.run_opencode(args, target, "fixture", None, "Keep the existing plan.", None, who=who))
    print("PROBE: " + json.dumps({**seen, "code": code, "elapsed": time.monotonic() - began, "receipts": receipts}))


if __name__ == "__main__":
    _probe(sys.argv[1])
