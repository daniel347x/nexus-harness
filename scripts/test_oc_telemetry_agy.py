"""oc_telemetry reads Neon (Antigravity) sessions the way it reads Claude and OpenCode ones: which sessions belong to a
program or socket is Program Core's member list (oc_meta.members / on_sockets), each listed session's launch facts are
its stored card through Program Core's own Antigravity reader (Meta.feeds['antigravity'], MemoryAntigravity behind
HostAntigravity here), and its step timeline is each generation's hooks.bin, indexed by native-hook event pointers
in a synthetic host database, read by agy_steps and measured by phase_run, phase_report and the wall-clock
optimizer's digest."""
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import oc_optimizer as O
import oc_telemetry as T
from engine.meta.feeds import HostAntigravity, MemoryAntigravity


@pytest.fixture(autouse=True)
def _no_live_brain(monkeypatch, tmp_path):
    """agy_steps reads transcripts only from scratch roots here, never Dan's real Antigravity brain."""
    monkeypatch.setenv("OC_AGY_BRAIN_ROOT", str(tmp_path / "no-brain"))
    monkeypatch.setenv("OC_CLAUDE_STATE_ROOT", str(tmp_path / "no-state"))

HOST = "6c50ccaa-ed05-4d9c-a81c-c4bb22493693"
SID = "agy-" + HOST
HELPER_HOST = "5e27f3bb-fd96-41c6-9f30-a5b7db27927f"
HELPER = "agy-" + HELPER_HOST
ORPHAN_HOST = "0d9e8f7a-1b2c-4d3e-8f4a-5b6c7d8e9f01"   # names [ap:PROGAA] in the host database; Program Core: not listed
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


def card(host, **kw):
    """The stored card the host builds from that execution (Runtime.card's launch keys), as Program Core reads it."""
    e = execution(host, **kw)
    return {**{k: e[k] for k in ("role", "agent", "model", "program", "socket", "parent", "labels", "host_uuid")},
            "created": e["first_launched_at"], "recency": T0 + 211, "effort": "xhigh"}


HELPER_CARD = dict(parent=SID, row="HELPER.Implementer", kind="helper",
                   title="[ap:PROGAA]-006 ▸ ⚡ quick helper · [ap:HELPAA] · helper")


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


CONTROL_SCHEMA = """
        CREATE TABLE agy_sessions(
          host_uuid TEXT PRIMARY KEY, execution_id TEXT NOT NULL, native_session_id TEXT,
          native_tier_name TEXT, role TEXT, state TEXT NOT NULL, owner TEXT, model TEXT, effort TEXT,
          agent TEXT, program TEXT, socket TEXT, parent TEXT, run_dir TEXT,
          forgotten INTEGER NOT NULL DEFAULT 0, first_launched_at REAL,
          labels_json TEXT NOT NULL DEFAULT '{}', body_json TEXT NOT NULL);
        CREATE TABLE agy_sends(
          host_uuid TEXT NOT NULL, message_uuid TEXT NOT NULL, generation INTEGER NOT NULL,
          accepted_at REAL NOT NULL, status TEXT NOT NULL, write_intent INTEGER NOT NULL DEFAULT 0,
          original TEXT NOT NULL, submitted TEXT NULL, body_sha256 TEXT NOT NULL,
          stamp_sender_kind TEXT, consumption_step INTEGER,
          consumed INTEGER NOT NULL DEFAULT 0, completed INTEGER NOT NULL DEFAULT 0,
          body_json TEXT NOT NULL, PRIMARY KEY(host_uuid,message_uuid));
        CREATE TABLE agy_sources(
          host_uuid TEXT NOT NULL, generation INTEGER NOT NULL, native_session_id TEXT,
          path TEXT, artifact_root TEXT, offset INTEGER NOT NULL DEFAULT 0,
          prefix_sha256 TEXT, tail_sha256 TEXT, last_step INTEGER, file_identity TEXT,
          pending INTEGER NOT NULL DEFAULT 0, prefix_ok INTEGER NOT NULL DEFAULT 1,
          reconciled INTEGER NOT NULL DEFAULT 0, continuity_lost INTEGER NOT NULL DEFAULT 0,
          reason TEXT, attached_prior_offset INTEGER, attached_prior_last_step INTEGER,
          last_model_invocation_json TEXT, body_json TEXT NOT NULL,
          PRIMARY KEY(host_uuid,generation));
        CREATE TABLE agy_delivery(
          host_uuid TEXT NOT NULL, result_id TEXT NOT NULL, generation INTEGER NOT NULL,
          native_session_id TEXT, step_index INTEGER, tool_call_id TEXT, route TEXT, state TEXT,
          completion_cursor TEXT, artifact_path TEXT, source_bytes INTEGER, source_sha256 TEXT,
          observation_pending INTEGER NOT NULL DEFAULT 0, body_json TEXT NOT NULL,
          PRIMARY KEY(host_uuid,result_id));
        CREATE TABLE agy_live(
          host_uuid TEXT NOT NULL, generation INTEGER NOT NULL, kind TEXT NOT NULL,
          record_key TEXT NOT NULL, body_json TEXT NOT NULL,
          PRIMARY KEY(host_uuid,generation,kind,record_key));
        CREATE TABLE agy_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, host_uuid TEXT NOT NULL,
          generation INTEGER NOT NULL, time REAL NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL);
"""


def add_execution(con, host, record):
    """One typed execution row written through the production codec (real column packing)."""
    from claude_headless import agy_control
    item = agy_control.encode('execution', host, '', record)
    columns = agy_control.COLUMNS['execution']
    con.execute(f"INSERT OR REPLACE INTO agy_sessions ({','.join(columns)}) "
                f"VALUES ({','.join('?' for _ in columns)})", [item.cols[column] for column in columns])


def read_execution(con, host):
    """The one execution's public dictionary, rehydrated through its codec."""
    from claude_headless import agy_control
    row = con.execute("SELECT * FROM agy_sessions WHERE host_uuid=?", (host,)).fetchone()
    return agy_control.decode('execution', row) if row else {}


def append_hook(con, root, host, generation, at, event, payload, callback):
    """The real write order: raw payload bytes, event pointer, then a redundant working hook row."""
    folder = root / host / f'generation-{generation}'
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / 'hooks.bin'
    raw_payload = {"hookEventName": event, "conversationId": "7ab29230", **payload}
    raw = (json.dumps(raw_payload) + '\n').encode()
    with file.open('ab') as out:
        offset = out.tell()
        out.write(raw)
    con.execute("INSERT INTO agy_events(host_uuid, generation, time, kind, body) VALUES (?, ?, ?, 'native hook', ?)",
                (host, generation, T0 + at, json.dumps(
                    {"event": event, "callback_id": callback, "offset": offset, "bytes": len(raw)})))
    body = {"callback_id": callback, "generation": generation, "event": event, "emitted_at": T0 + at + .25,
            "payload": raw_payload}
    from claude_headless import agy_control
    item = agy_control.encode('hook', host, callback, body, generation=generation)
    con.execute("INSERT INTO agy_live(host_uuid, generation, kind, record_key, body_json) VALUES (?, ?, 'hook', ?, ?)",
                (host, item.cols['generation'], callback, item.cols['body_json']))


def write_host_db(path, executions=()):
    """A host database with only the store's Antigravity tables (claude_headless.store's schema), as a host that ran
    only Neon workers would have: these execution records, and HOOKS on HOST; read-only from here on."""
    con = sqlite3.connect(path)
    con.executescript(CONTROL_SCHEMA)
    root = path.parent / 'antigravity'
    records = {r["host_uuid"]: r for r in executions}
    records.setdefault(HOST, execution(HOST))
    for record in records.values():
        record = {**record, 'run_dir': str(root / record['host_uuid'] / 'generation-1')}
        add_execution(con, record["host_uuid"], record)
    for n, (at, event, payload) in enumerate(HOOKS):
        callback = f"cb{n:03d}"
        append_hook(con, root, HOST, 1, at, event, payload, callback)
        con.execute("INSERT INTO agy_events(host_uuid, generation, time, kind, body) VALUES (?, 1, ?, 'ACP frame', '{}')",
                    (HOST, T0 + at))
    con.commit()
    con.close()
    return path


@pytest.fixture
def host_db(tmp_path):
    """The host's database as it is: the listed executions, and one more naming [ap:PROGAA] and [ap:SOCKAA] that
    Program Core does not list (the telemetry must not find it by its labels)."""
    return write_host_db(tmp_path / "host.sqlite3", (execution(HOST), execution(HELPER_HOST, **HELPER_CARD),
                                                     execution(ORPHAN_HOST)))


@pytest.fixture
def program_core(monkeypatch):
    """Program Core as the telemetry asks it: its member list (oc_meta.members / on_sockets: the session and its
    helper, the helper by its parent link) and its own Antigravity reader holding each one's stored card."""
    import oc_meta
    host = MemoryAntigravity()
    host.put(SID, **card(HOST))
    host.put(HELPER, **card(HELPER_HOST, **HELPER_CARD))
    listed = {"[ap:PROGAA]": {SID, HELPER}, "[ap:SOCKAA]": {SID, HELPER}}

    def ask(handles, meta=None):
        return set().union(*(listed.get(h, set()) for h in handles)), []
    monkeypatch.setattr(oc_meta, "members", ask)
    monkeypatch.setattr(oc_meta, "on_sockets", ask)
    return SimpleNamespace(feeds={"antigravity": HostAntigravity(host)}, host=host, listed=listed)


@pytest.fixture
def inv(host_db, program_core, tmp_path, monkeypatch):
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    inventory = T.Inventory(tmp_path / "no-opencode.db", host_db)
    inventory.meta = program_core
    return inventory


def ms(seconds):
    return int((T0 + seconds) * 1000)


def test_the_inventory_reads_neon_sessions_through_program_core(inv, program_core):
    s = inv.get(SID)
    assert (s["backend"], s["row"], s["program"], s["socket"], s["parent"], s["title"]) == (
        "antigravity", "IMPL.primary", "[ap:PROGAA]", "[ap:SOCKAA]", None, execution(HOST)["labels"]["title"])
    assert s["created"] == ms(0) and s["updated"] == ms(211)            # the card's own recency
    # the orphan execution names the program and the socket in the host database, but Program Core does not list it
    assert [x["sid"] for x in inv.program("[ap:PROGAA]")] == sorted([SID, HELPER])
    assert [x["sid"] for x in inv.by_socket({"[ap:SOCKAA]"})] == sorted([SID, HELPER])
    assert {r["sid"]: r.get("parent") for r in T.phase_program_targets(inv, "[ap:PROGAA]")} == {SID: None, HELPER: SID}
    assert inv.unread == set() and inv.get("agy-" + ORPHAN_HOST) is None
    assert set(program_core.host.calls) == {"select"}                  # stored cards only: no changes page, no inputs


def test_launch_facts_are_program_cores_never_the_host_databases(tmp_path, program_core, monkeypatch):
    """A host database holding only the hook timeline: the launch facts still come whole, from Program Core."""
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    inventory = T.Inventory(tmp_path / "no-opencode.db", write_host_db(tmp_path / "hooks-only.sqlite3"))
    inventory.meta = program_core
    s = inventory.get(SID)
    assert (s["row"], s["kind"], s["host_role"], s["agent"], s["model"], s["leg"]) == (
        "IMPL.primary", "seat", "worker", "quick-neon-xhigh", "gemini-4-neon", 1)
    helper = inventory.get(HELPER)
    assert (helper["parent"], helper["row"], helper["kind"]) == (SID, "HELPER.Implementer", "helper")
    assert T.agy_steps(s, use_cache=False)[1] is None                  # its hooks: the host database's own records


def test_an_unreadable_card_leaves_the_session_out_and_says_unread(inv, program_core):
    program_core.host.down = True                                       # the host does not answer
    assert inv.program("[ap:PROGAA]") == [] and inv.unread == {"[ap:PROGAA]"}
    assert inv.by_socket({"[ap:SOCKAA]"}) == [] and inv.unread == {"[ap:PROGAA]", "[ap:SOCKAA]"}
    bare = inv.get(SID)                                                 # asked by its exact id: its hooks still read
    assert (bare["sid"], bare["backend"], bare["row"], bare["program"], bare["parent"]) == (
        SID, "antigravity", None, None, None)
    assert T.agy_steps(bare, use_cache=False)[1] is None


def test_a_host_that_predates_the_feed_is_unread_too(inv, program_core):
    del program_core.host.health["antigravity_feed"]
    assert inv.program("[ap:PROGAA]") == [] and inv.unread == {"[ap:PROGAA]"}


def test_a_neon_prefix_resolves_through_the_hosts_resolver(inv, monkeypatch):
    import oc_agy
    import oc_backend
    asked = []
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: "host")

    def resolve_id(handle, host):
        asked.append((handle, host))
        if handle == "agy-0d9e8f7a":
            raise oc_agy.SeatError("❌ no Antigravity host session matches 'agy-0d9e8f7a'")
        return SID
    monkeypatch.setattr(oc_agy, "resolve_id", resolve_id)
    assert inv.resolve("agy-6c50ccaa")["row"] == "IMPL.primary" and asked == [("agy-6c50ccaa", "host")]
    assert inv.resolve(SID)["sid"] == SID and len(asked) == 1          # an exact id asks no resolver
    with pytest.raises(SystemExit, match="no Antigravity host session"):
        inv.resolve("agy-0d9e8f7a")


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
    first, _ = T.agy_steps(s, events_reader=lambda _sid: {"rows": []}, usage_state="usage")
    assert T.cache_get(SID + "-agy-steps")["steps"] == first
    assert T.agy_steps(s, events_reader=lambda _sid: {"rows": []}, usage_state="usage")[0] == first
    assert T.probe(inv, s)[1:3] == (len(HOOKS) * 2 - 1, len(HOOKS))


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
    con.executescript(CONTROL_SCHEMA)
    root = path.parent / 'antigravity'
    rec = {**execution(HOST), 'run_dir': str(root / HOST / 'generation-1')}
    add_execution(con, HOST, rec)
    for n, (at, event, payload) in enumerate(bg_hooks):
        cb = f"bgcb{n:03d}"
        append_hook(con, root, HOST, 1, at, event, payload, cb)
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


def two_generations(inv):
    path = Path(inv.get(SID)['host_db'])
    root = path.parent / 'antigravity'
    with sqlite3.connect(path) as con:
        record = read_execution(con, HOST)
        record.update(generation=2, run_dir=str(root / HOST / 'generation-2'))
        add_execution(con, HOST, record)
        append_hook(con, root, HOST, 2, 300, 'PreInvocation',
                    {'invocationNum': 0, 'lastUserInput': 'A later generation'}, 'gen2-pre')
        append_hook(con, root, HOST, 2, 310, 'PostInvocation', {'invocationNum': 0}, 'gen2-post')
    return path, root / HOST


def test_every_generation_reads_its_own_file_after_hook_rows_are_retired(inv):
    path, root = two_generations(inv)
    s = inv.get(SID)
    before, reason = T.agy_steps(s, use_cache=False)
    assert reason is None
    with sqlite3.connect(path) as con:
        con.execute("DELETE FROM agy_live WHERE kind='hook' AND host_uuid=?", (HOST,))
    after, reason = T.agy_steps(s, use_cache=False)
    assert reason is None and after == before
    assert [st['clock']['generation'] for st in after if st['k'] == 'assistant'] == [1, 1, 1, 2]
    assert after[-1]['clock']['created'] == ms(300) and after[-1]['clock']['completed'] == ms(310)


@pytest.mark.parametrize('fault', ['missing', 'short', 'mismatch'])
def test_bad_hook_bytes_are_counted_and_a_readable_timeline_stays_partial(inv, fault):
    path, root = two_generations(inv)
    file = root / 'generation-1/hooks.bin'
    data = file.read_bytes()
    if fault == 'missing':
        file.unlink()
    elif fault == 'short':
        file.write_bytes(data[:-1])
    else:
        with sqlite3.connect(path) as con:
            pointer = json.loads(con.execute(
                "SELECT body FROM agy_events WHERE host_uuid=? AND kind='native hook' ORDER BY seq LIMIT 1",
                (HOST,)).fetchone()[0])
        wrong = json.dumps({'hookEventName': 'WrongHook'}).encode()
        replacement = wrong + b' ' * (pointer['bytes'] - len(wrong) - 1) + b'\n'
        file.write_bytes(replacement + data[pointer['bytes']:])
    steps, reason = T.agy_steps(inv.get(SID), use_cache=False)
    assert steps and reason is None
    clocks = [st['clock'] for st in steps if st['k'] == 'assistant']
    assert clocks and all('agy_hooks_partial' in clock['flags'] for clock in clocks)
    coverage = clocks[0]['hook_coverage']
    assert coverage['state'] == 'partial' and coverage[fault] > 0
    assert coverage['expected'] == len(HOOKS) + 2 and coverage['read'] < coverage['expected']
    result = T.phase_run(inv, [inv.get(SID)], use_cache=False)
    assert result['sessions'] and not result['unsupported']
    assert result['sessions'][0]['counts']['agy_hooks_partial'] > 0
    assert all(step['hook_coverage'] == coverage for step in result['sessions'][0]['step_details'])


def test_no_readable_hook_bytes_are_unavailable_not_an_empty_timeline(inv):
    path, root = two_generations(inv)
    for file in root.glob('generation-*/hooks.bin'):
        file.unlink()
    steps, reason = T.agy_steps(inv.get(SID), use_cache=False)
    assert steps == [] and reason and 'hooks.bin' in reason and 'unavailable' in reason
    result = T.phase_run(inv, [inv.get(SID)], use_cache=False)
    assert not result['sessions'] and 'unavailable' in result['unsupported'][0]['reason']


def test_probe_and_cache_notice_file_damage_without_a_new_event(inv):
    path, root = two_generations(inv)
    s = inv.get(SID)
    before = T.probe(inv, s)
    T.agy_steps(s)
    file = root / 'generation-1/hooks.bin'
    file.write_bytes(file.read_bytes()[:-1])
    assert T.probe(inv, s) != before
    steps, reason = T.agy_steps(s)
    assert reason is None and any('agy_hooks_partial' in st.get('clock', {}).get('flags', []) for st in steps)


def test_telemetry_reports_a_trimmed_tombstone_and_reads_again_after_reinstate(inv):
    path, root = two_generations(inv)
    s = inv.get(SID)
    before, reason = T.agy_steps(s)
    assert reason is None
    with sqlite3.connect(path) as con:
        record = read_execution(con, HOST)
        record['forgotten'] = {'at': T0 + 400, 'pending': False}
        add_execution(con, HOST, record)
    steps, reason = T.agy_steps(s)
    assert steps == [] and reason and 'conversation was trimmed' in reason
    with sqlite3.connect(path) as con:
        record.pop('forgotten')
        add_execution(con, HOST, record)
    assert T.agy_steps(s) == (before, None)


def test_u06_l5_a1_exact_pairing_and_retained_output_bytes(tmp_path, monkeypatch):
    """U06-L5 A1: exact 4-tuple GENERIC outputBytes upgrades retained-original (276 KB) in largest items &
    growth_by_activity; interval-based planner pairing handles parallel tools, pure-text, and refuses ambiguous
    retries, checkpoints, non-DONE planner rows, or missing usage (occ stays None, never 0)."""
    nat = "nat-a1-conv"
    path = tmp_path / "a1.sqlite3"
    con = sqlite3.connect(path)
    con.executescript(CONTROL_SCHEMA + """
        CREATE TABLE agy_backfill(host_uuid TEXT PRIMARY KEY, order_epoch INTEGER NOT NULL);
        CREATE TABLE agy_versions(host_uuid TEXT PRIMARY KEY, version INTEGER NOT NULL,
          records_version INTEGER NOT NULL DEFAULT 0);
    """)
    root = tmp_path / "antigravity"
    rec = {**execution(HOST), "run_dir": str(root / HOST / "generation-1")}
    add_execution(con, HOST, rec)
    con.execute("INSERT INTO agy_backfill VALUES (?, 1)", (HOST,))
    con.execute("INSERT INTO agy_versions(host_uuid, version) VALUES (?, 10)", (HOST,))

    # 4 invocations:
    #   inv0 (initialNumSteps=1): 2 parallel tools at stepIdx 3 & 4 (call_1 = 276_500 retained-original; call_2 mismatched id)
    #   inv1 (initialNumSteps=5): pure-text invocation -> planner at step 6
    #   inv2 (initialNumSteps=7): ambiguous retry (2 planners at 8 & 9 before tool at 10) -> occ=None
    #   inv3 (initialNumSteps=11): CHECKPOINT collision at 12 before planner at 13 -> occ=None
    seq_hooks = [
        (0.0, "SessionStart", {"conversationId": nat, "lastUserInput": LAUNCH}),
        (1.0, "PreInvocation", {"conversationId": nat, "invocationNum": 0, "initialNumSteps": 1, "lastUserInput": LAUNCH}),
        (2.0, "PreToolUse", {"conversationId": nat, "stepIdx": 3, "toolCall": tool("mcp_workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:SOCKAA]"}}, "call_1")}),
        (3.0, "PostToolUse", {"conversationId": nat, "stepIdx": 3, "toolCall": tool("mcp_workflowy_node", {"verb": "read"}, "call_1"), "result": SOCKET_HEAD, "error": ""}),
        (3.5, "PreToolUse", {"conversationId": nat, "stepIdx": 4, "toolCall": tool("read_file", {"Path": "/repo/a.py"}, "call_2_wrong")}),
        (4.0, "PostToolUse", {"conversationId": nat, "stepIdx": 4, "toolCall": tool("read_file", {"Path": "/repo/a.py"}, "call_2_wrong"), "result": "tiny", "error": ""}),
        (5.0, "PostInvocation", {"conversationId": nat, "invocationNum": 0}),
        (6.0, "PreInvocation", {"conversationId": nat, "invocationNum": 1, "initialNumSteps": 5}),
        (8.0, "PostInvocation", {"conversationId": nat, "invocationNum": 1}),
        (9.0, "PreInvocation", {"conversationId": nat, "invocationNum": 2, "initialNumSteps": 7}),
        (10.0, "PreToolUse", {"conversationId": nat, "stepIdx": 10, "toolCall": tool("edit_file", {"Path": "/repo/a.py"}, "call_3")}),
        (11.0, "PostToolUse", {"conversationId": nat, "stepIdx": 10, "toolCall": tool("edit_file", {"Path": "/repo/a.py"}, "call_3"), "result": "ok", "error": ""}),
        (12.0, "PostInvocation", {"conversationId": nat, "invocationNum": 2}),
        (13.0, "PreInvocation", {"conversationId": nat, "invocationNum": 3, "initialNumSteps": 11}),
        (15.0, "PostInvocation", {"conversationId": nat, "invocationNum": 3}),
    ]
    for n, (at, ev, pl) in enumerate(seq_hooks):
        append_hook(con, root, HOST, 1, at, ev, pl, f"a1cb{n:02d}")
    con.commit()
    con.close()

    ev_rows = [
        {"seq": 0, "generation": 1, "native_session_id": nat, "step_index": 2, "native_type": "PLANNER_RESPONSE",
         "native_source": "MODEL", "native_status": "DONE", "text": "", "calls": [],
         "usage": {"input_tokens": 20_000, "cache_read_tokens": 10_000, "output_tokens": 200}},
        {"seq": 1, "generation": 1, "native_session_id": nat, "step_index": 3, "native_type": "GENERIC",
         "native_source": "MODEL", "native_status": "DONE", "text": "",
         "calls": [{"nativeCallId": "call_1", "outputBytes": 276_500, "outputSource": "retained-original"}]},
        {"seq": 2, "generation": 1, "native_session_id": nat, "step_index": 4, "native_type": "GENERIC",
         "native_source": "MODEL", "native_status": "DONE", "text": "",
         "calls": [{"nativeCallId": "call_2_real", "outputBytes": 99_999, "outputSource": "retained-original"}]},
        {"seq": 3, "generation": 1, "native_session_id": nat, "step_index": 6, "native_type": "PLANNER_RESPONSE",
         "native_source": "MODEL", "native_status": "DONE", "text": "Pure text.", "calls": [],
         "usage": {"input_tokens": 5_000, "cache_read_tokens": 105_000, "output_tokens": 100}},
        # inv2: 2 competing planners in [7, 10) -> must stay None
        {"seq": 4, "generation": 1, "native_session_id": nat, "step_index": 8, "native_type": "PLANNER_RESPONSE",
         "native_source": "MODEL", "native_status": "DONE", "text": "", "calls": [],
         "usage": {"input_tokens": 1000, "cache_read_tokens": 120_000, "output_tokens": 50}},
        {"seq": 5, "generation": 1, "native_session_id": nat, "step_index": 9, "native_type": "PLANNER_RESPONSE",
         "native_source": "MODEL", "native_status": "DONE", "text": "", "calls": [],
         "usage": {"input_tokens": 1000, "cache_read_tokens": 121_000, "output_tokens": 50}},
        {"seq": 6, "generation": 1, "native_session_id": nat, "step_index": 10, "native_type": "GENERIC",
         "native_source": "MODEL", "native_status": "DONE", "text": "",
         "calls": [{"nativeCallId": "call_3", "outputBytes": 42, "outputSource": "committed-step"}]},
        # inv3: CHECKPOINT collision at 12 -> must stay None
        {"seq": 7, "generation": 1, "native_session_id": nat, "step_index": 12, "native_type": "CHECKPOINT",
         "native_source": "SYSTEM", "native_status": "DONE", "text": "", "calls": []},
        {"seq": 8, "generation": 1, "native_session_id": nat, "step_index": 13, "native_type": "PLANNER_RESPONSE",
         "native_source": "MODEL", "native_status": "DONE", "text": "After checkpoint", "calls": [],
         "usage": {"input_tokens": 500, "cache_read_tokens": 130_000, "output_tokens": 20}},
    ]

    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    s = {"sid": SID, "backend": "antigravity", "host_db": str(path), "socket": "[ap:SOCKAA]", "cwd": "/repo"}
    steps, reason = T.agy_steps(s, use_cache=False, events_reader=lambda _sid: {"rows": ev_rows}, usage_state="usage")
    assert reason is None
    assts = [st for st in steps if st["k"] == "assistant"]
    assert len(assts) == 4
    # inv0 & inv1 paired cleanly; inv2 & inv3 stay None with agy_usage_partial flag
    assert assts[0]["occ"] == 30_000
    assert assts[1]["occ"] == 110_000
    assert assts[2].get("occ") is None and "agy_usage_partial" in assts[2]["clock"]["flags"]
    assert assts[3].get("occ") is None and "agy_usage_partial" in assts[3]["clock"]["flags"]
    # Exact 4-tuple upgraded call_1 to 276_500; mismatched call_2_wrong stayed at hook length len("tiny")==4
    assert assts[0]["calls"][0]["out_len"] == 276_500
    assert assts[0]["calls"][1]["out_len"] == len("tiny")
    # analyze_segment produces real context growth (30K -> 110K) and 276.5 KB largest item
    analysis = T.analyze_session(s, steps)
    seg = analysis["segments"][0]
    assert seg["tokens_start"] == 30_000 and seg["tokens_end"] == 110_000
    assert seg["largest"][0]["bytes"] == 276_500
    assert sum(seg["growth"].values()) > 0


def test_u06_l5_phase4a_steps_enrich_from_the_shared_transcript_adapter(tmp_path, monkeypatch):
    """Phase 4a: agy_steps takes retained output sizes and planner occupancy from the shared pure on-disk
    transcript adapter, with no host events IPC and no stored body copies."""
    nat = execution(HOST)["native_session_id"]
    path = tmp_path / "adapter.sqlite3"
    con = sqlite3.connect(path)
    con.executescript(CONTROL_SCHEMA)
    root = tmp_path / "antigravity"
    rec = {**execution(HOST), "run_dir": str(root / HOST / "generation-1")}
    add_execution(con, HOST, rec)
    generic = "[result-r1] retained (20000 B); auto-injecting next step."
    hooks = [
        (0.0, "SessionStart", {"conversationId": nat, "lastUserInput": LAUNCH}),
        (1.0, "PreInvocation", {"conversationId": nat, "invocationNum": 0, "initialNumSteps": 1,
                                "lastUserInput": LAUNCH}),
        (2.0, "PreToolUse", {"conversationId": nat, "stepIdx": 2,
                             "toolCall": tool("mcp_workflowy_node", {"verb": "read"}, "c1")}),
        (3.0, "PostToolUse", {"conversationId": nat, "stepIdx": 2,
                              "toolCall": tool("mcp_workflowy_node", {"verb": "read"}, "c1"),
                              "result": "ok", "error": ""}),
        (4.0, "PostInvocation", {"conversationId": nat, "invocationNum": 0}),
    ]
    for n, (at, event, payload) in enumerate(hooks):
        append_hook(con, root, HOST, 1, at, event, payload, f"p4cb{n:02d}")
    con.commit()
    con.close()

    brain = tmp_path / "brain"
    tpath = brain / nat / ".system_generated" / "logs" / "transcript_full.jsonl"
    tpath.parent.mkdir(parents=True)
    rows = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "<USER_REQUEST>\n" + LAUNCH + "\n</USER_REQUEST>", "created_at": "2026-12-12T00:00:00Z"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
         "content": "", "input_tokens": 300, "cache_read_tokens": 700, "output_tokens": 20,
         "created_at": "2026-12-12T00:00:01Z", "model": "gemini-4-neon"},
        {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": generic,
         "created_at": "2026-12-12T00:00:02Z"},
    ]
    tpath.write_text("".join(json.dumps(row) + "\n" for row in rows))
    monkeypatch.setenv("OC_AGY_BRAIN_ROOT", str(brain))
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    s = {"sid": SID, "backend": "antigravity", "host_db": str(path), "socket": "[ap:SOCKAA]", "cwd": "/repo",
         "record": {}}
    steps, reason = T.agy_steps(s, use_cache=False)
    assert reason is None
    assistant = [st for st in steps if st["k"] == "assistant"]
    assert [st.get("occ") for st in assistant] == [1_000]          # 300 input + 700 cache read, from the transcript
    assert assistant[0]["calls"][0]["out_len"] == len(generic.encode("utf-8"))
    assert not assistant[0]["clock"].get("flags")


def test_phase4a_a_native_append_invalidates_the_cached_timeline_without_a_host_write(tmp_path, monkeypatch):
    """A transcript append alone (no control-table/agy_events/card write) must invalidate both the agy_steps disk
    cache and the pane probe signature: both key on the native transcript's own file identity and prefix frontier."""
    from claude_headless.agy_result_codec import partition_utf8, render_chunks
    nat = execution(HOST)["native_session_id"]
    path = tmp_path / "append.sqlite3"
    con = sqlite3.connect(path)
    con.executescript(CONTROL_SCHEMA)
    root = tmp_path / "antigravity"
    rec = {**execution(HOST), "run_dir": str(root / HOST / "generation-1")}
    add_execution(con, HOST, rec)
    generic = "[result-r1] retained (20000 B); auto-injecting next step."
    hooks = [
        (0.0, "SessionStart", {"conversationId": nat, "lastUserInput": LAUNCH}),
        (1.0, "PreInvocation", {"conversationId": nat, "invocationNum": 0, "initialNumSteps": 1,
                                "lastUserInput": LAUNCH}),
        (2.0, "PreToolUse", {"conversationId": nat, "stepIdx": 2,
                             "toolCall": tool("mcp_workflowy_node", {"verb": "read"}, "c1")}),
        (3.0, "PostToolUse", {"conversationId": nat, "stepIdx": 2,
                              "toolCall": tool("mcp_workflowy_node", {"verb": "read"}, "c1"),
                              "result": "ok", "error": ""}),
        (4.0, "PostInvocation", {"conversationId": nat, "invocationNum": 0}),
    ]
    for n, (at, event, payload) in enumerate(hooks):
        append_hook(con, root, HOST, 1, at, event, payload, f"p4ap{n:02d}")
    con.commit()
    host_rows = (list(con.execute("SELECT * FROM agy_sessions")),
                 list(con.execute("SELECT * FROM agy_sends")),
                 list(con.execute("SELECT * FROM agy_sources")),
                 list(con.execute("SELECT * FROM agy_delivery")),
                 list(con.execute("SELECT * FROM agy_live")),
                 list(con.execute("SELECT seq, host_uuid, generation, time, kind, body FROM agy_events")))
    con.close()

    brain = tmp_path / "brain"
    tpath = brain / nat / ".system_generated" / "logs" / "transcript_full.jsonl"
    tpath.parent.mkdir(parents=True)

    def append(*rows):
        with tpath.open("a", encoding="utf-8") as out:
            for row in rows:
                out.write(json.dumps(row) + "\n")

    append({"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
            "content": "<USER_REQUEST>\n" + LAUNCH + "\n</USER_REQUEST>", "created_at": "2026-12-12T00:00:00Z"},
           {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": generic,
            "created_at": "2026-12-12T00:00:02Z"})
    monkeypatch.setenv("OC_AGY_BRAIN_ROOT", str(brain))
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    s = {"sid": SID, "backend": "antigravity", "host_db": str(path), "socket": "[ap:SOCKAA]", "cwd": "/repo",
         "record": {}}
    inventory = T.Inventory(tmp_path / "no-opencode.db", path)

    before, reason = T.agy_steps(s, use_cache=True)
    assert reason is None
    first = [st for st in before if st["k"] == "assistant"][0]
    assert first.get("occ") is None and "agy_usage_unmatched" in first["clock"]["flags"]
    assert T.cache_get(SID + "-agy-steps") is not None
    probe_before = T.probe(inventory, s)
    assert probe_before is not None

    raw = "reconstructed rows\n".encode()
    chunk = render_chunks({"native_session_id": nat, "tool_call_id": "c1", "result_id": "result-r1",
                           "tool_name": "mcp_workflowy_node",
                           "original_error": {"state": "not_error", "native_error": None},
                           "source_bytes": len(raw), "source_sha256": hashlib.sha256(raw).hexdigest(),
                           "context_epoch": 0},
                          partition_utf8(raw, budget=len(raw)), version=2)[0]
    append({"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "",
            "input_tokens": 300, "cache_read_tokens": 700, "output_tokens": 20,
            "created_at": "2026-12-12T00:00:01Z"},
           {"step_index": 3, "type": "USER_INPUT", "source": "SYSTEM_SDK", "status": "DONE",
            "content": "<USER_REQUEST>\n" + chunk + "\n</USER_REQUEST>", "created_at": "2026-12-12T00:00:03Z"})

    after, reason = T.agy_steps(s, use_cache=True)
    assert reason is None
    second = [st for st in after if st["k"] == "assistant"][0]
    assert second["occ"] == 1_000
    assert second["calls"][0]["out_len"] == len(raw)      # the size-only transcript-chunk summary, no body materialized
    assert second != first
    assert T.probe(inventory, s) != probe_before
    with sqlite3.connect(path) as db:
        assert (list(db.execute("SELECT * FROM agy_sessions")),
                list(db.execute("SELECT * FROM agy_sends")),
                list(db.execute("SELECT * FROM agy_sources")),
                list(db.execute("SELECT * FROM agy_delivery")),
                list(db.execute("SELECT * FROM agy_live")),
                list(db.execute("SELECT seq, host_uuid, generation, time, kind, body FROM agy_events"))) == host_rows


def test_phase4a_enrich_accepts_transcript_chunk_output_sizes():
    """A complete transcript-chunk reconstruction is authoritative for a tool's output size, exactly like a retained
    original: _enrich_agy_steps upgrades the hook-derived size on the exact 4-tuple."""
    call = {"tool": "bash", "out_len": 2}
    steps = [{"k": "assistant", "calls": [call],
              "clock": {"backend": "antigravity", "flags": [], "parts": []},
              "_agy_hook": {"generation": 1, "native_session_id": "n1", "initial_num_steps": 1,
                            "calls": [{"call": call, "step_idx": 2, "call_id": "c1", "native_session_id": "n1"}]}}]
    rows = [{"generation": 1, "native_session_id": "n1", "step_index": 2, "native_type": "GENERIC",
             "native_source": "MODEL", "native_status": "DONE",
             "calls": [{"nativeCallId": "c1", "outputBytes": 19, "outputSource": "transcript-chunks"}]}]
    T._enrich_agy_steps(steps, rows, usage_offered=True)
    assert steps[0]["calls"][0]["out_len"] == 19


def test_phase4a_a_hook_only_append_invalidates_the_cached_timeline(tmp_path, monkeypatch):
    """A hooks.bin append with an unchanged native transcript must rebuild the timeline: the torn-tail reuse path may
    not serve a cache whose hook head or hook-file identity changed."""
    nat = execution(HOST)["native_session_id"]
    path = tmp_path / "hooks.sqlite3"
    con = sqlite3.connect(path)
    con.executescript(CONTROL_SCHEMA)
    root = tmp_path / "antigravity"
    rec = {**execution(HOST), "run_dir": str(root / HOST / "generation-1")}
    add_execution(con, HOST, rec)
    hooks = [
        (0.0, "SessionStart", {"conversationId": nat, "lastUserInput": LAUNCH}),
        (1.0, "PreInvocation", {"conversationId": nat, "invocationNum": 0, "initialNumSteps": 1,
                                "lastUserInput": LAUNCH}),
        (2.0, "PreToolUse", {"conversationId": nat, "stepIdx": 2,
                             "toolCall": tool("mcp_workflowy_node", {"verb": "read"}, "c1")}),
        (3.0, "PostToolUse", {"conversationId": nat, "stepIdx": 2,
                              "toolCall": tool("mcp_workflowy_node", {"verb": "read"}, "c1"),
                              "result": "ok", "error": ""}),
        (4.0, "PostInvocation", {"conversationId": nat, "invocationNum": 0}),
    ]
    for n, (at, event, payload) in enumerate(hooks):
        append_hook(con, root, HOST, 1, at, event, payload, f"p4hk{n:02d}")
    con.commit()
    con.close()

    brain = tmp_path / "brain"
    tpath = brain / nat / ".system_generated" / "logs" / "transcript_full.jsonl"
    tpath.parent.mkdir(parents=True)
    tpath.write_text("".join(json.dumps(row) + "\n" for row in (
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "<USER_REQUEST>\n" + LAUNCH + "\n</USER_REQUEST>", "created_at": "2026-12-12T00:00:00Z"},
        {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE",
         "content": "[result-r1] retained (20000 B); auto-injecting next step.",
         "created_at": "2026-12-12T00:00:02Z"},
    )))
    monkeypatch.setenv("OC_AGY_BRAIN_ROOT", str(brain))
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    s = {"sid": SID, "backend": "antigravity", "host_db": str(path), "socket": "[ap:SOCKAA]", "cwd": "/repo",
         "record": {}}

    before, reason = T.agy_steps(s, use_cache=True)
    assert reason is None
    assert len([st for st in before if st["k"] == "assistant"]) == 1
    assert T.cache_get(SID + "-agy-steps") is not None

    # The host appends one hook (and its pointer); the native transcript is untouched.
    with sqlite3.connect(path) as db:
        append_hook(db, root, HOST, 1, 10.0, "PreToolUse",
                    {"conversationId": nat, "stepIdx": 5,
                     "toolCall": tool("mcp_workflowy_node", {"verb": "read"}, "c2")}, "p4hk_new")
        db.commit()

    after, reason = T.agy_steps(s, use_cache=True)
    assert reason is None
    assistants = [st for st in after if st["k"] == "assistant"]
    assert len(assistants) == 2
    assert assistants[1]["clock"]["created"] == ms(10)


def test_u06_l5_a5_dual_cache_invalidation_and_transient_no_poison(inv, monkeypatch):
    """U06-L5 A5: probe() / pane_batch signature flips on no_usage -> usage with unchanged hooks.bin & agy_events;
    disk cache invalidates on capability flip and never persists transiently degraded (offline / order_pending) reads."""
    import oc_agy
    from oc_backend import SeatError

    s = inv.get(SID)
    # 1. probe() signature flips when host capability moves no_usage -> usage
    inv._agy_usage_state = "no_usage"
    sig_before = T.probe(inv, s)
    inv._agy_usage_state = "usage"
    sig_after = T.probe(inv, s)
    assert sig_before is not None and sig_after is not None and sig_before != sig_after

    # 2. Disk cache caches under no_usage; native usage now comes from the shared transcript adapter itself,
    #    so a host capability flip no longer invalidates it.
    calls = []
    def reader(sid):
        calls.append(sid)
        return {"rows": []}
    steps_no, _ = T.agy_steps(s, use_cache=True, events_reader=reader, usage_state="no_usage")
    assert len(calls) == 1 and T.cache_get(SID + "-agy-steps") is not None
    assert any("agy_usage_not_offered" in st["clock"].get("flags", []) for st in steps_no if st["k"] == "assistant")
    # Same usage_state hits cache
    T.agy_steps(s, use_cache=True, events_reader=reader, usage_state="no_usage")
    assert len(calls) == 1
    # A capability flip is not a cache identity term: the adapter's own rows carry usage
    T.agy_steps(s, use_cache=True, events_reader=reader, usage_state="usage")
    assert len(calls) == 1

    # 3. Transiently degraded reads (offline or order_pending) NEVER overwrite disk cache
    before_cache = T.cache_get(SID + "-agy-steps")
    def fail_pending(_sid):
        raise SeatError("order still building", code="order_pending")
    degraded, reason = T.agy_steps(s, use_cache=True, events_reader=fail_pending, usage_state="usage")
    # Cache still holds prior entry untouched; clearing cache and hitting order_pending leaves cache empty
    assert T.cache_get(SID + "-agy-steps") == before_cache
    T.cache_path(SID + "-agy-steps").unlink()
    degraded2, reason2 = T.agy_steps(s, use_cache=True, events_reader=fail_pending, usage_state="usage")
    assert reason2 is None and T.cache_get(SID + "-agy-steps") is None
    assert any("agy_events_unavailable" in st["clock"].get("flags", []) for st in degraded2 if st["k"] == "assistant")
    # Offline host probe also does not persist cache
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: (_ for _ in ()).throw(SeatError("offline")))
    degraded3, _ = T.agy_steps(s, use_cache=True)
    assert T.cache_get(SID + "-agy-steps") is None
    assert any("agy_events_unavailable" in st["clock"].get("flags", []) for st in degraded3 if st["k"] == "assistant")
