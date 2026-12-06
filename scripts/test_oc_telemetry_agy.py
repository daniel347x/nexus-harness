"""oc_telemetry reads Neon (Antigravity) sessions from the host's own records: a small synthetic host database with the
store's two Antigravity tables, one execution and its native hooks, read the way the Claude and OpenCode sessions are
(Inventory, agy_steps, phase_run, phase_report) and fed to the wall-clock optimizer's digest."""
import json
import sqlite3

import pytest

import oc_optimizer as O
import oc_telemetry as T

HOST = "6c50ccaa-ed05-4d9c-a81c-c4bb22493693"
SID = "agy-" + HOST
HELPER_HOST = "5e27f3bb-fd96-41c6-9f30-a5b7db27927f"
T0 = 1_796_469_285.0          # 2026-12-05 11:14:45 UTC, seconds (the host's clock unit)
SOCKET_HEAD = ("[name: not editable] [ap:SOCKAA] ⚖️ DISPATCHED · RESULT · Build the core · Leg 4 · quick-neon-xhigh "
               "#prog-result\n\nsession_role: IMPLEMENTER")
LAUNCH = f"You are a QUICK WORKER (session {SID}) in program [ap:PROGAA]. Your socket is [ap:SOCKAA]: its note is your prompt."


def execution(host, *, parent=None, row="IMPL.primary", title=None, kind="seat"):
    labels = {"kind": kind, "quick": True, "program": "[ap:PROGAA]", "socket": "[ap:SOCKAA]", "stamp_v": 1, "row": row,
              "row_by": "role", "leg": 1, "launcher": "oc_seat.quick",
              "title": title or "[ap:PROGAA]-006 ▸ ⚡ quick worker · [ap:SOCKAA] · IMPLEMENTER · Build the core · Leg 4"}
    return {"model": "gemini-4-neon", "agent": "quick-neon-xhigh", "program": "[ap:PROGAA]", "socket": "[ap:SOCKAA]",
            "parent": parent, "labels": labels, "backend": "antigravity", "host_uuid": host, "execution_id": "agy-" + host,
            "native_session_id": "7ab29230-d1b4-43d0-b016-2fd0cc434618", "role": "worker", "generation": 1,
            "cwd": f"/home/x/antigravity/{host}/workspace", "first_launched_at": T0, "system_prompt": "x" * 2000}


def tool(name, args, call_id):
    return {"name": name, "args": {**args, "toolSummary": "what the agent says it does"}, "id": call_id}


# (seconds after T0, event, payload) — three invocations: a socket read; a test run, a product read and a test edit; a
# lazy Workflowy capture, then a call whose PostToolUse never came. A large result's next part arrives as user-role data.
HOOKS = [
    (0.0, "SessionStart", {"lastUserInput": LAUNCH}),
    (0.5, "PreInvocation", {"invocationNum": 0, "lastUserInput": LAUNCH}),
    (9.0, "PreToolUse", {"toolCall": tool("mcp_workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:SOCKAA]"}}, "c1")}),
    (10.5, "PostToolUse", {"toolCall": tool("mcp_workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:SOCKAA]"}}, "c1"),
                           "result": SOCKET_HEAD, "error": ""}),
    (12.5, "PostInvocation", {"invocationNum": 0}),
    (13.0, "PreInvocation", {"invocationNum": 1, "lastUserInput": "BEGIN TOOL RESULT DATA\nchunk: 2 of 2\n…"}),
    (60.0, "PreToolUse", {"toolCall": tool("run_command", {"CommandLine": "cd /repo && bash scripts/run_tests.sh scripts/test_core.py",
                                                            "WaitMsBeforeAsync": 5000}, "c2")}),
    (180.0, "PostToolUse", {"toolCall": tool("run_command", {"CommandLine": "cd /repo && bash scripts/run_tests.sh scripts/test_core.py"}, "c2"),
                            "result": "Duration: 2m0s\nCommand exited with code 1.\n\nCommand output:\n1 failed", "error": ""}),
    (181.0, "PreToolUse", {"toolCall": tool("read_file", {"Path": "/repo/static/composer-core.js", "StartLine": 1}, "c3")}),
    (182.0, "PostToolUse", {"toolCall": tool("read_file", {"Path": "/repo/static/composer-core.js"}, "c3"),
                            "result": "1: export const core = {}", "error": ""}),
    (183.0, "PreToolUse", {"toolCall": tool("edit_file", {"Path": "/repo/tests/core.test.cjs", "Target": "a", "Replacement": "b"}, "c4")}),
    (184.0, "PostToolUse", {"toolCall": tool("edit_file", {"Path": "/repo/tests/core.test.cjs"}, "c4"), "result": "ok", "error": ""}),
    (190.0, "PostInvocation", {"invocationNum": 1}),
    (191.0, "PreInvocation", {"invocationNum": 2, "lastUserInput": "BEGIN TOOL RESULT DATA\nchunk: 2 of 2\n…"}),
    (200.0, "PreToolUse", {"toolCall": tool("call_mcp_tool", {"ServerName": "workflowy", "ToolName": "anchor", "Arguments": json.dumps(
        {"verb": "point.capture", "params": {"parent_handle": "[ap:SOCKAA]", "name": "Test receipts"}})}, "c5")}),
    (202.0, "PostToolUse", {"toolCall": tool("call_mcp_tool", {"ServerName": "workflowy", "ToolName": "anchor"}, "c5"),
                            "result": "{}", "error": ""}),
    (203.0, "PreToolUse", {"toolCall": tool("run_command", {"CommandLine": "sleep 600"}, "c6")}),   # interrupted: no Post
    (210.0, "PostInvocation", {"invocationNum": 2}),
    (211.0, "Stop", {"terminationReason": "NO_TOOL_CALL"}),
]


@pytest.fixture
def host_db(tmp_path):
    """A host database with only the store's Antigravity tables (claude_headless.store's schema), as a host that ran
    only Neon workers would have; read-only from here on."""
    path = tmp_path / "host.sqlite3"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE agy_records(kind TEXT NOT NULL, host_uuid TEXT NOT NULL, record_key TEXT NOT NULL,
          body TEXT NOT NULL, PRIMARY KEY(kind,host_uuid,record_key));
        CREATE TABLE agy_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, host_uuid TEXT NOT NULL,
          generation INTEGER NOT NULL, time REAL NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL);""")
    con.execute("INSERT INTO agy_records VALUES ('execution', ?, '', ?)", (HOST, json.dumps(execution(HOST))))
    con.execute("INSERT INTO agy_records VALUES ('execution', ?, '', ?)",
                (HELPER_HOST, json.dumps(execution(HELPER_HOST, parent=SID, row="HELPER.Implementer", kind="helper",
                                                   title="[ap:PROGAA]-006 ▸ ⚡ quick helper · [ap:HELPAA] · helper"))))
    for n, (at, event, payload) in enumerate(HOOKS):
        callback = f"cb{n:03d}"
        body = {"callback_id": callback, "generation": 1, "event": event, "emitted_at": T0 + at + 0.25,
                "payload": {"hookEventName": event, "conversationId": "7ab29230", **payload}}
        con.execute("INSERT INTO agy_records VALUES ('hook', ?, ?, ?)", (HOST, callback, json.dumps(body)))
        con.execute("INSERT INTO agy_events(host_uuid, generation, time, kind, body) VALUES (?, 1, ?, 'native hook', ?)",
                    (HOST, T0 + at, json.dumps({"event": event, "callback_id": callback})))
        con.execute("INSERT INTO agy_events(host_uuid, generation, time, kind, body) VALUES (?, 1, ?, 'ACP frame', '{}')",
                    (HOST, T0 + at))
    con.commit()
    con.close()
    return path


@pytest.fixture
def inv(host_db, tmp_path, monkeypatch):
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    import oc_meta
    monkeypatch.setattr(oc_meta, "members", lambda handles, meta=None: (set(), []))   # Meta lists no agy- session yet
    monkeypatch.setattr(oc_meta, "on_sockets", lambda handles, meta=None: (set(), []))
    return T.Inventory(tmp_path / "no-opencode.db", host_db)


def ms(seconds):
    return int((T0 + seconds) * 1000)


def test_the_inventory_knows_neon_sessions_from_the_hosts_own_records(inv):
    s = inv.get(SID)
    assert (s["backend"], s["row"], s["program"], s["socket"], s["parent"]) == (
        "antigravity", "IMPL.primary", "[ap:PROGAA]", "[ap:SOCKAA]", None)
    assert s["created"] == ms(0) and s["updated"] == ms(211)
    assert [x["sid"] for x in inv.program("[ap:PROGAA]")] == sorted([SID, "agy-" + HELPER_HOST])
    assert [x["sid"] for x in inv.by_socket({"[ap:SOCKAA]"})] == sorted([SID, "agy-" + HELPER_HOST])
    assert inv.resolve("agy-6c50ccaa")["sid"] == SID
    assert {r["sid"]: r.get("parent") for r in T.phase_program_targets(inv, "[ap:PROGAA]")} == {
        SID: None, "agy-" + HELPER_HOST: SID}


def test_hooks_become_steps_with_the_calls_the_rules_read(inv):
    steps, reason = T.agy_steps(inv.get(SID), use_cache=False)
    assert reason is None
    assert [x["k"] for x in steps] == ["user", "assistant", "assistant", "assistant"]   # result data is not a turn
    first, tests, last = steps[1:]
    assert first["clock"]["created"] == ms(0.5) and first["clock"]["completed"] == ms(12.5)
    assert [c["tool"] for c in first["calls"]] == ["wf.node"] and first["calls"][0]["head"].startswith("[name:")
    run, read, edit = tests["calls"]
    assert (run["tool"], run["test_work"], run["shell_exit"]) == ("bash", "pure", 1)
    assert (read["tool"], read["path"], edit["tool"], edit["path"]) == (
        "read", "/repo/static/composer-core.js", "edit", "/repo/tests/core.test.cjs")
    assert tests["clock"]["parts"][0] == {"type": "tool", "ran": ms(60), "completed": ms(180), "test_work": "pure"}
    assert [c["tool"] for c in last["calls"]] == ["wf.anchor", "bash"]   # the lazy MCP route, then the interrupted call
    assert last["calls"][0]["cname"] == "Test receipts" and last["clock"]["parts"][1]["completed"] is None


def test_phase_run_measures_a_neon_session_like_the_other_backends(inv):
    res = T.phase_run(inv, [inv.get(SID)], use_cache=False, calls=True)
    r = res["sessions"][0]
    assert (r["backend"], r["role"], r["row"], r["socket"]) == ("antigravity", "IMPLEMENTER", "IMPL.primary", "[ap:SOCKAA]")
    assert r["socket_title"].endswith("#prog-result") and r["method"] == T.AGY_PHASE_NOTE
    assert r["wall_ms"] == 209_500 and r["steps"] == 3 and r["completed"] == 3
    assert r["ms"]["idle"] == 1_500 and r["active_ms"] == 208_000          # two short gaps between invocations
    assert r["tool_execution"]["tests"] == 120_000                         # the runner, PreToolUse → PostToolUse
    assert r["ms"]["execution"] == 1_500 + 120_000 + 1_000 + 1_000 + 2_000
    assert r["test_side"]["mixed_ms"] == 177_000 and r["test_side"]["test_ms"] == 19_000   # receipts capture is test-side
    assert r["counts"]["agy_model_unsplit"] == 3 and r["counts"]["missing_tool_time"] == 1
    step = r["step_details"][0]
    assert step["ms"]["wait"] is None and step["ms"]["thinking"] is None and step["ms"]["other"] == 12_000 - 1_500
    assert [len(c) for c in r["step_calls"]] == [1, 3, 2]
    report = "\n".join(T.phase_report(res))
    assert T.AGY_PHASE_NOTE in report and "agy_model_unsplit (3 steps)" in report


def test_a_neon_session_with_no_hooks_is_unavailable_never_empty(inv):
    res = T.phase_run(inv, [inv.get("agy-" + HELPER_HOST)], use_cache=False)
    assert res["sessions"] == [] and res["unsupported"] == [
        {"sid": "agy-" + HELPER_HOST, "reason": "no native hook records for this session"}]


def test_steps_are_cached_by_the_event_head(inv):
    s = inv.get(SID)
    first, _ = T.agy_steps(s)
    assert T.cache_get(SID + "-agy-steps")["steps"] == first
    assert T.agy_steps(s)[0] == first and T.probe(inv, s)[1:] == (len(HOOKS) * 2 - 1, len(HOOKS))


def test_the_digest_counts_the_neon_leg_as_a_primary(inv):
    res = T.phase_run(inv, T.phase_program_targets(inv, "[ap:PROGAA]"), use_cache=False, calls=True)
    d = O.build_digest(res, "[ap:PROGAA]", None, None, {SID: None}, "")
    row = next(r for r in d["sessions"] if r["sid"] == SID)
    assert (row["primary"], row["primary_by"], row["backend"]) == (True, "row IMPL.primary", "antigravity")
    assert row["active_min"] == 3.5 and d["critical_path"]["primary_sessions"] == [SID]
    assert d["primary_test_side"]["mixed_ms"] == 177_000


def test_background_run_command_tests_are_counted_in_telemetry_and_digest(tmp_path, monkeypatch):
    """Native Antigravity run_command tasks outlive their launching invocation (PostToolUse fires after PostInvocation);
    telemetry pairs them into background_tests (including red exits, unioning overlaps, flagging unfinished runs, and
    ignoring non-test background commands and daemons) so wallclock-digest/1 no longer reports null / 0.0."""
    bg_hooks = [
        (0.0, "SessionStart", {"lastUserInput": LAUNCH}),
        (1.0, "PreInvocation", {"invocationNum": 0, "lastUserInput": LAUNCH}),
        (2.0, "PreToolUse", {"toolCall": tool("mcp_workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:SOCKAA]"}}, "r1")}),
        (3.0, "PostToolUse", {"toolCall": tool("mcp_workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:SOCKAA]"}}, "r1"),
                              "result": SOCKET_HEAD, "error": ""}),
        (10.0, "PreToolUse", {"toolCall": tool("run_command", {"CommandLine": "bash scripts/run_tests.sh scripts/test_a.py",
                                                               "WaitMsBeforeAsync": 500}, "bg1")}),
        (25.0, "PreToolUse", {"toolCall": tool("run_command", {"CommandLine": "bash scripts/run_tests.sh scripts/test_b.py",
                                                               "WaitMsBeforeAsync": 500}, "bg2")}),
        (30.0, "PreToolUse", {"toolCall": tool("run_command", {"CommandLine": "bash scripts/run_tests.sh scripts/test_c.py",
                                                               "WaitMsBeforeAsync": 500}, "bg_unfin")}),
        (35.0, "PreToolUse", {"toolCall": tool("run_command", {"CommandLine": "git fetch origin",
                                                               "WaitMsBeforeAsync": 500}, "bg_git")}),
        (36.0, "PreToolUse", {"toolCall": tool("run_command", {"CommandLine": "bash scripts/run_tests.sh scripts/test_daemon.py",
                                                               "WaitMsBeforeAsync": 500, "IsDaemon": True}, "bg_daemon")}),
        (45.0, "PostInvocation", {"invocationNum": 0}),
        (50.0, "PreInvocation", {"invocationNum": 1, "lastUserInput": LAUNCH}),
        (65.0, "PostToolUse", {"toolCall": tool("run_command", {"CommandLine": "git fetch origin"}, "bg_git"),
                               "result": "Duration: 30s\nCommand exited with code 0.\n", "error": ""}),
        (130.0, "PostToolUse", {"toolCall": tool("run_command", {"CommandLine": "bash scripts/run_tests.sh scripts/test_a.py"}, "bg1"),
                                "result": "Duration: 2m0s\nCommand exited with code 0.\n", "error": ""}),
        (155.0, "PostToolUse", {"toolCall": tool("run_command", {"CommandLine": "bash scripts/run_tests.sh scripts/test_b.py"}, "bg2"),
                                "result": "Duration: 2m10s\nCommand exited with code 1.\n", "error": ""}),
        (160.0, "PostInvocation", {"invocationNum": 1}),
    ]
    path = tmp_path / "bg.sqlite3"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE agy_records(kind TEXT NOT NULL, host_uuid TEXT NOT NULL, record_key TEXT NOT NULL,
          body TEXT NOT NULL, PRIMARY KEY(kind,host_uuid,record_key));
        CREATE TABLE agy_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, host_uuid TEXT NOT NULL,
          generation INTEGER NOT NULL, time REAL NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL);""")
    con.execute("INSERT INTO agy_records VALUES ('execution', ?, '', ?)", (HOST, json.dumps(execution(HOST))))
    for n, (at, event, payload) in enumerate(bg_hooks):
        cb = f"bgcb{n:03d}"
        body = {"callback_id": cb, "generation": 1, "event": event, "emitted_at": T0 + at,
                "payload": {"hookEventName": event, "conversationId": "7ab29230", **payload}}
        con.execute("INSERT INTO agy_records VALUES ('hook', ?, ?, ?)", (HOST, cb, json.dumps(body)))
        con.execute("INSERT INTO agy_events(host_uuid, generation, time, kind, body) VALUES (?, 1, ?, 'native hook', ?)",
                    (HOST, T0 + at, json.dumps({"event": event, "callback_id": cb})))
    con.commit()
    con.close()

    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    import oc_meta
    monkeypatch.setattr(oc_meta, "members", lambda handles, meta=None: (set(), []))
    monkeypatch.setattr(oc_meta, "on_sockets", lambda handles, meta=None: (set(), []))
    local_inv = T.Inventory(tmp_path / "no-opencode.db", path)

    assert T.AGY_STEPS_VERSION >= 2
    res = T.phase_run(local_inv, [local_inv.get(SID)], use_cache=False, calls=True)
    r = res["sessions"][0]
    bg = r["background_tests"]
    assert bg["matched"] == 2 and bg["unmatched"] == 1
    assert bg["elapsed_ms"] == 145_000 and bg["ms"] == 145_000
    assert [(run["job"], run["status"], run["exit"]) for run in bg["runs"]] == [
        ("1:bg1", "matched", 0), ("1:bg2", "matched", 1), ("1:bg_unfin", "unmatched", None)]
    assert r["counts"]["unmatched_background_test"] == 1
    assert r["tool_execution"]["tests"] == 0

    d = O.build_digest(res, "[ap:PROGAA]", None, None, {SID: None}, "")
    assert d["tests"]["background"] == {"matched": 2, "unmatched": 1, "elapsed_min": 2.4}
    srow = next(row for row in d["sessions"] if row["sid"] == SID)
    assert srow["background_tests"] == {"matched": 2, "unmatched": 1, "elapsed_min": 2.4}
    assert "none matched" not in O.render(d)
