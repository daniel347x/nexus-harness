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


def test_deduplicates_blocks_and_parallel_tools_uses_final_output(tmp_path):
    write(tmp_path, "project/manager.jsonl", [row(output=8), row(), row(),
        {"type": "cost-state", "modelUsage": {"output_tokens": 999999}},
        row(mid="old", at="2026-10-14T11:59:59Z"), row(mid="end", at="2026-10-17T12:00:00Z")])
    result = usage.analyze(tmp_path, {"manager": host()}, START, END)
    assert result["total"] == {"sessions": 1, "round_trips": 1,
        "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20,
        "input_tokens": 2, "output_tokens": 40, "total_tokens": 162}
    assert result["manager_share_percent"] == 100
    assert "DO-NOT-PRINT" not in json.dumps(result) + usage.render(result)


def test_categories_children_auth_and_top_titles(tmp_path):
    records = {"manager": host(), "cond": host("conductor", program="[ap:PROG]",
               labels={"title": "Conductor\nshort title"}), "worker": host("worker"),
               "helper": host("helper"), "base": host("base"),
               "api": {"role": "Manager", "auth": {"apiKey": True}}}
    for sid in [*records, "unknown"]:
        write(tmp_path, f"project/{sid}.jsonl", [row(mid=sid, sid=sid)])
    child = write(tmp_path, "project/manager/subagents/agent-child.jsonl",
                  [row(mid="child", sid="manager", agent="child")])
    child.with_suffix(".meta.json").write_text(json.dumps({"agentType": "manager-quick-high",
                                                           "description": "Bounded job"}))
    write(tmp_path, "project/manager/subagents/agent-other.jsonl",
          [row(mid="other", sid="manager", agent="other")])
    result = usage.analyze(tmp_path, records, START, END)
    assert [r["sessions"] for r in result["categories"]] == [1, 1, 1, 3, 2]
    assert result["total"]["round_trips"] == 8
    assert result["excluded"]["total_tokens"] == 162
    assert result["auth_unverified"]["total_tokens"] == 162
    assert result["manager_share_percent"] == 12.5
    assert result["manager_confirmed_max_share_percent"] == pytest.approx(100 / 7)
    cond = next(s for s in result["top_sessions"] if s["role"] == "conductor")
    assert cond["title"] == "Conductor short title"
    assert cond["program"] == "[ap:PROG]"
    confirmed = usage.analyze(tmp_path, records, START, END, confirmed_only=True)
    assert confirmed["total"]["sessions"] == 7
    assert confirmed["manager_share_percent"] == pytest.approx(100 / 7)


def test_boundary_earliest_response_timestamp_and_global_copied_history(tmp_path):
    write(tmp_path, "project/manager.jsonl", [row(at="2026-10-14T11:59:59Z", output=8),
          row(at="2026-10-14T12:00:01Z"), row(mid="start", at="2026-10-14T12:00:00Z")])
    write(tmp_path, "copy/manager.jsonl", [row(mid="start", at="2026-10-14T12:00:00Z")])
    result = usage.analyze(tmp_path, {"manager": host()}, START, END)
    assert result["total"]["round_trips"] == 1
    assert result["total"]["output_tokens"] == 40


def test_synthetic_missing_usage_and_truncated_tail_visible(tmp_path):
    synthetic = row(mid="synthetic")
    synthetic["message"]["model"] = "<synthetic>"
    missing = row(mid="missing")
    missing["message"].pop("usage")
    p = write(tmp_path, "p/manager.jsonl", [synthetic, row(), missing])
    with p.open("a") as f:
        f.write('{"unfinished":')
    result = usage.analyze(tmp_path, {"manager": host()}, START, END)
    assert result["total"]["round_trips"] == 2
    assert result["total"]["total_tokens"] == 162
    assert result["diagnostics"]["responses_without_valid_usage_in_window"] == 1
    assert result["diagnostics"]["malformed_json_lines"] == 1
    assert result["diagnostics"]["non_claude_assistant_lines"] == 1


def test_read_host_is_read_only_and_does_not_create_missing_db(tmp_path):
    p = tmp_path / "host.sqlite3"
    with pytest.raises(sqlite3.OperationalError):
        usage.read_host(p)
    assert not p.exists()
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE sessions(sid TEXT, record TEXT)")
    db.execute("INSERT INTO sessions VALUES (?, ?)", ("cc-manager", json.dumps(host())))
    db.commit()
    db.close()
    before = p.read_bytes()
    assert usage.read_host(p)["manager"]["role"] == "Manager"
    assert p.read_bytes() == before


@pytest.mark.parametrize("args", [["--hours", "0"], ["--hours", "nan"], ["--hours", "inf"],
    ["--since", "2026-10-14"], ["--until", "bad"],
    ["--since", "2026-10-17T13:00:00Z", "--until", "2026-10-17T12:00:00Z"]])
def test_cli_rejects_invalid_window(args):
    with pytest.raises(SystemExit) as exc:
        usage.main(args)
    assert exc.value.code == 2


def test_cli_json_offline(tmp_path, capsys):
    p = tmp_path / "host.sqlite3"
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE sessions(sid TEXT, record TEXT)")
        db.execute("INSERT INTO sessions VALUES (?, ?)", ("cc-manager", json.dumps(host())))
    root = tmp_path / "projects"
    write(root, "p/manager.jsonl", [row()])
    assert usage.main(["--projects-root", str(root), "--host-db", str(p),
                       "--since", START.isoformat(), "--until", END.isoformat(), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total"]["total_tokens"] == 162
