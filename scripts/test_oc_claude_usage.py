"""Offline usage accounting; no host, credentials, network or inference."""
import json
from pathlib import Path
import sqlite3

import pytest

import oc_claude_usage as usage


START = usage.timestamp("2026-10-14T12:00:00Z")
END = usage.timestamp("2026-10-17T12:00:00Z")


def row(mid="msg-one", sid="manager", agent="", at="2026-10-16T12:00:00Z", output=40, **extra):
    return {"type": "assistant", "sessionId": sid, "agentId": agent,
            "isSidechain": bool(agent), "timestamp": at, "requestId": "req-" + mid,
            "message": {"id": mid, "model": "claude-opus-5-5", "content": [
                {"type": "tool_use", "name": "PRIVATE", "input": {"secret": "DO-NOT-PRINT"}},
                {"type": "tool_use", "name": "PRIVATE2", "input": {}}],
                "usage": {"input_tokens": 2, "cache_read_input_tokens": 100,
                          "cache_creation_input_tokens": 20, "output_tokens": output,
                          "output_tokens_details": {"thinking_tokens": 30},
                          "cache_creation": {"ephemeral_1h_input_tokens": 20}}}, **extra}


def write(root, relative, rows):
    p = root / relative
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return p


def host(role="Manager", **extra):
    return {"role": role, "auth": {"loggedIn": True, "authMethod": "claude.ai",
            "apiProvider": "firstParty", "subscriptionType": "max"}, **extra}


def annual_host(label="third", epoch=21, **extra):
    account = {"label": label, "epoch": epoch, "config_dir": f"/accounts/{label}", "identity": label + "-id"}
    facts = {"native_identity": "unknown", "max_plan": "unconfirmed"}
    return host("worker", account=account, auth={
        "loggedIn": True, "authMethod": "oauth_token", "apiProvider": "firstParty",
        "apiKey": False, "expected_identity": "enrolled-email-id", **facts},
        credential_binding={"mode": "annual_oauth", "label": label, "config_dir": account["config_dir"],
                            "revision": "a" * 32, "identity": None},
        annual_initialize={"accepted": True, **facts}, **extra)


@pytest.mark.parametrize("args", [["--hours", "0"], ["--hours", "nan"], ["--hours", "inf"],
    ["--since", "2026-10-14"], ["--until", "bad"],
    ["--since", "2026-10-17T13:00:00Z", "--until", "2026-10-17T12:00:00Z"]])
def test_cli_rejects_invalid_window(args):
    with pytest.raises(SystemExit) as exc:
        usage.main(args)
    assert exc.value.code == 2


# --------------------------------------------------------------------------------- forked sessions (copied history)

BASE = "04dff790-ee47-42b2-a075-c140690b7089"
FORK = "3305a2e3-03e1-424d-9136-747f40d0f4ab"


def ask(sid, mid, at, *, output=40, read=100, write=20, inp=2):
    """One assistant response of `sid` with explicit usage counters, as the transcripts record them."""
    r = row(mid=mid, sid=sid, at=at, output=output)
    r["message"]["usage"] = {"input_tokens": inp, "cache_read_input_tokens": read,
                             "cache_creation_input_tokens": write, "output_tokens": output}
    return r


def copy_of(r, sid):
    """The same record as a fork's transcript holds it: every field as the base wrote it, sessionId rewritten."""
    return {**r, "sessionId": sid}


def fork_prompt(sid=FORK, base=BASE):
    """The one message a native fork receives (oc_seat.fork_claude_prompt)."""
    return {"type": "user", "sessionId": sid, "timestamp": "2026-10-16T12:00:00Z",
            "message": {"content": f"You are a FORK (session cc-{sid}) of cc-{base} in program [ap:Z362II]. "
                                   f"Everything above this message is cc-{base}'s conversation: its reading and "
                                   "its work, carried into this session."}}
