"""The replay box's Workflowy stub (replay_box/stub.py), driven through a tiny synthetic kit in tmp_path.

The real kit lives in oc-scratch and holds credentials, so every test here builds its own seven-file kit and a fake
repository tree: the JSON-RPC surface, the frozen and recorded reads, the writes, the journal and the beacon reads are
all exercised without touching the real snapshot or any live service.
"""
from __future__ import annotations

import http.server
import json
import re
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from replay_box.stub import Handler, Node, Stub  # noqa: E402

AGENT = "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion"
WINDOWS_AGENT = "E:\\__daniel347x\\__Dan_Root\\__repos\\opencode-companion"
SOCKET = "[ap:FA6J2E]"
SOCKET_CHILD = "[ap:USCTIL]"
FROZEN = "[ap:PAAA01]"
POINT_HEAD = "[ap:HEAD01]"
WRITABLE = "[ap:WRITE1]"
AFTER_CUT = "[ap:CUTTD1]"
REPLAY_ONLY = "[ap:RECRD2]"
UNKNOWN = "[ap:NOSUCH]"
JOURNAL = "stub-journal.jsonl"

INITIALIZE = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": False}},
              "serverInfo": {"name": "workflowy-nexus-mcp-tools", "version": "0.0.0-kit"},
              "instructions": "the frozen initialize instructions"}
TOOLS = {"tools": [{"name": "node", "description": "Read and edit nodes.",
                    "inputSchema": {"type": "object", "properties": {}}}]}
EXTRA = {"resources/list": {"jsonrpc": "2.0", "id": 2, "result": {"resources": [{"uri": "workflowy://nodes"}]}}}
DESCRIBES = {"node|read": {"result": {"content": [{"type": "text", "text": "the node.read describe text"}]}}}
SAMPLES = {
    "beacon.snippet": {"result": {"content": [{"type": "text", "text": json.dumps(
        {"success": False, "operation": "beacon.snippet",
         "error": {"code": "symbol_not_found", "message": "no mapped symbol 'zz_no_such_symbol_zz'"}})}]}},
    "glimpse.run": {"result": {"content": [{"type": "text", "text": json.dumps(
        {"success": False, "operation": "glimpse.run",
         "error": {"code": "root_not_mapped", "message": "handle ffffffff is not mapped"}})}]}},
}


def _node(handle: str, title: str, note: str, **extra) -> dict:
    return {"header": f"[name: not editable] {handle} {title}", "note": note, **extra}


NODES = {
    SOCKET: _node(SOCKET, "⚡ the study socket", "the socket prompt\nline two",
                  uuid8="fa6b2e01", created=1700000000, modified=1700000005),
    SOCKET_CHILD: _node(SOCKET_CHILD, "⚡ helper one", "the first helper prompt",
                        uuid8="0a1b2c3d", created=1700000010, modified=1700000011),
    FROZEN: _node(FROZEN, "Frozen topic", "one\ntwo\nthree\nfour\nfive\nsix",
                  uuid8="aaa11111", created=1700000001, modified=1700000002),
    POINT_HEAD: _node(POINT_HEAD, "Frozen head", "the frozen head topic", uuid8="c0ffee00",
                      point_read_head="[ap:HEAD01] Frozen head ▸0 · desc:0 · self:1.0KiB · tree:1.0KiB\n"
                                      "created 1 · modified 2 · c0ffee00"),
    WRITABLE: _node(WRITABLE, "Writable topic", "original note",
                    uuid8="b1b1b1b1", created=1700000020, modified=1700000021),
    AFTER_CUT: _node(AFTER_CUT, "Changed after the cut", "post-cut text nobody may read",
                     uuid8="deadbee1", created=1700000030, modified=1700000031, after_cut=True),
}
RECORDED = [
    {"tool": "node", "input": {"verb": "read", "params": {"node_handle": REPLAY_ONLY}},
     "output": "RECORDED-ONLY\nsecond line\n\n"},
    {"tool": "node", "input": {"verb": "read", "params": {"node_handle": AFTER_CUT}},
     "output": "the recorded after-cut text"},
    {"tool": "node", "input": {"verb": "read", "params": {"node_handle": WRITABLE}}, "output": "STALE RECORDED"},
]
ALPHA_PY = '''# a tiny fake file for the stub's beacon reads
def unique_name(value):
    return value


# @beacon[
#   id=demo@load_rows,
#   slice_labels=demo,
#   kind=ast,
#   comment=Loads rows from one path.,
# ]
def load_rows(path):
    rows = path.split(",")
    return rows
'''
BETA_PY = '''def load_rows(path):
    return [path]


# @beacon[
#   id=demo@two_files_only,
#   slice_labels=demo,
#   kind=ast,
# ]
def two_files_only():
    return "beta"


# @beacon[
#   id=demo@two_files_second,
#   slice_labels=demo,
#   kind=ast,
# ]
def two_files_second():
    return 2
'''


def make_kit(tmp_path: Path) -> SimpleNamespace:
    kit = tmp_path / "kit"
    kit.mkdir()
    repo = tmp_path / "repo" / "opencode-companion"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "alpha.py").write_text(ALPHA_PY, encoding="utf-8")
    (scripts / "beta.py").write_text(BETA_PY, encoding="utf-8")
    for name, payload in (("initialize.json", INITIALIZE), ("tools.json", TOOLS),
                          ("extra-methods.json", EXTRA), ("describes.json", DESCRIBES),
                          ("notfound-samples.json", SAMPLES), ("recorded.json", RECORDED),
                          ("nodes.json", NODES)):
        (kit / name).write_text(json.dumps(payload), encoding="utf-8")
    return SimpleNamespace(kit=kit, out=tmp_path / "out", repo=repo, path_map=[[AGENT, str(repo)]])


@pytest.fixture()
def box(tmp_path):
    made = make_kit(tmp_path)
    made.stub = Stub(made.kit, made.out, made.path_map)
    return made


def journal(out: Path) -> list[dict]:
    return [json.loads(line) for line in
            (out / JOURNAL).read_text(encoding="utf-8").splitlines() if line.strip()]


def numbered(body: str) -> dict[int, str]:
    pairs = [line.split(" | ", 1) for line in body.split("\n")]
    return {int(number): text for number, text in pairs}


def _post(port: int, payload: dict):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp", data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, response.headers, response.read()


def test_initialize_tools_ping_and_unknown_method(box):
    init = box.stub.rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init == {"jsonrpc": "2.0", "id": 1, "result": INITIALIZE}
    assert box.stub.rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) == {
        "jsonrpc": "2.0", "id": 2, "result": TOOLS}
    assert box.stub.rpc({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})["result"] == \
        EXTRA["resources/list"]["result"]
    assert box.stub.rpc({"jsonrpc": "2.0", "id": 4, "method": "ping"}) == {"jsonrpc": "2.0", "id": 4, "result": {}}
    missing = box.stub.rpc({"jsonrpc": "2.0", "id": 5, "method": "no/such"})
    assert missing["error"]["code"] == -32601
    assert box.stub.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    init["result"]["instructions"] = "mutated by the caller"
    assert box.stub.rpc({"jsonrpc": "2.0", "id": 6, "method": "initialize"})["result"] == INITIALIZE
    assert box.stub.call("node", {"verb": "describe", "params": {"of": "read"}}) == \
        DESCRIBES["node|read"]["result"]["content"][0]["text"]


def test_recorded_call_replays_byte_for_byte(box):
    text = box.stub.call("node", {"verb": "read", "params": {"node_handle": REPLAY_ONLY}})
    assert text == "RECORDED-ONLY\nsecond line\n\n"
    row = journal(box.out)[-1]
    assert row["kind"] == "recorded"
    assert (row["tool"], row["verb"], row["chars"]) == ("node", "read", len(text))


def test_the_invocation_key_is_protocol_not_part_of_the_call(box):
    # OpenCode's MCP plugins add the daemon's _nexus invocation key; a recorded call still replays exactly.
    key = {"protocol": 1, "invocation_id": "nxi1-test", "intent": "invoke"}
    text = box.stub.call("node", {"verb": "read", "params": {"node_handle": REPLAY_ONLY, "_nexus": key}})
    assert text == "RECORDED-ONLY\nsecond line\n\n"
    row = journal(box.out)[-1]
    assert row["kind"] == "recorded" and "_nexus" not in row["params"]


def test_frozen_node_reads_and_the_anchor_point_header(box):
    note, header = NODES[FROZEN]["note"], NODES[FROZEN]["header"]
    size = len(note.encode("utf-8"))
    assert isinstance(box.stub.nodes[FROZEN], Node)

    def read(**params):
        return box.stub.call("node", {"verb": "read", "params": {"node_handle": FROZEN, **params}})

    assert read() == f"{header}\n\n{note}"
    assert read(offset=1, limit=2) == "two\nthree"      # offset skips lines (0-based); the rows alone, as the daemon does
    assert read(offset=1, limit=2, with_line_numbers=True) == "2 | two\n3 | three"
    assert read(with_line_numbers=True) == \
        f"{header}\n\n1 | one\n2 | two\n3 | three\n4 | four\n5 | five\n6 | six"
    assert read(max_lines=4) == (f"{header}\n\none\ntwo\n"
                                 "… [lines 3-4 not shown: read them with offset=2, limit=2]\nfive\nsix")
    assert read(size_only=True) == f"{header}\n\n[note: lines 1-6 of 6 | 6 lines, {size} bytes, ~{size // 3} tokens]"

    point = box.stub.call("anchor", {"verb": "point.read", "params": {"node_handle": FROZEN}})
    head, rest = point.split("\n\n", 1)
    size_line, body = rest.split("\n", 1)
    first, second = head.split("\n")
    assert re.fullmatch(r"\[ap:PAAA01\] Frozen topic ▸0 · desc:0 · self:\d+(\.\dKiB|B) · tree:\d+(\.\dKiB|B)",
                        first), first
    assert second == "created 1700000001 · modified 1700000002 · aaa11111"
    assert size_line == f"[note: lines 1-6 of 6 | 6 lines, {size} bytes, ~{size // 3} tokens]"
    assert numbered(body) == {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}
    frozen_head = box.stub.call("anchor", {"verb": "point.read", "params": {"node_handle": POINT_HEAD}})
    assert frozen_head.split("\n\n")[0] == NODES[POINT_HEAD]["point_read_head"]


def test_after_cut_node_answers_only_from_the_recording(box):
    assert box.stub.call("node", {"verb": "read", "params": {"node_handle": AFTER_CUT}}) == \
        "the recorded after-cut text"
    assert journal(box.out)[-1]["kind"] == "recorded"
    other = box.stub.call("node", {"verb": "read", "params": {"node_handle": AFTER_CUT, "max_lines": 10}})
    assert "post-cut text nobody may read" not in other
    assert json.loads(other)["success"] is False and "did not resolve" in other
    assert journal(box.out)[-1]["kind"] == "unanswered"
    point = box.stub.call("anchor", {"verb": "point.read", "params": {"node_handle": AFTER_CUT}})
    assert json.loads(point)["success"] is False and "did not resolve" in point
    assert journal(box.out)[-1]["kind"] == "unanswered"


def test_unknown_handle_gets_the_daemons_not_found_reply(box):
    reply = json.loads(box.stub.call("node", {"verb": "read", "params": {"node_handle": UNKNOWN}}))
    assert reply["success"] is False
    assert reply["operation"] == "node.read"
    assert reply["error"]["code"] == "operation_failed"
    assert UNKNOWN in reply["error"]["message"] and "did not resolve" in reply["error"]["message"]
    assert reply["help"] == "node(verb='describe', params={'of': 'read', 'detail': 'full'})"
    assert journal(box.out)[-1]["kind"] == "unanswered"


def test_writes_capture_append_edit_and_their_reads(box):
    captured = json.loads(box.stub.call("anchor", {"verb": "point.capture", "params": {
        "parent_handle": SOCKET, "name": "the human child", "content": "the human note", "tags": ["prog-human"]}}))
    assert captured["success"] is True
    ap_id = captured["detail"]["ap_id"]
    assert captured["detail"]["nodes_created"] == 1
    assert captured["detail"]["tags_applied"][0]["tags_added"] == ["#prog-human"]
    child = box.stub.nodes[ap_id]
    assert child.header.endswith(" #prog-human") and "the human child" in child.header
    assert child.parent == SOCKET and ap_id in box.stub.nodes[SOCKET].children

    appended = json.loads(box.stub.call("node", {"verb": "append_note",
                                                 "params": {"node_handle": ap_id, "text": "a second line"}}))
    assert appended["success"] is True
    assert child.note == "the human note\na second line"
    edited = json.loads(box.stub.call("node", {"verb": "edit", "params": {
        "node_handle": ap_id, "note_edits": [{"search": "human", "replace": "HUMAN"}]}}))
    assert edited["detail"]["match_ledger"] == [{"search_chars": 5, "matches": 1, "applied": True}]
    assert child.note == "the HUMAN note\na second line"
    assert box.stub.call("node", {"verb": "read", "params": {"node_handle": ap_id}}) == \
        f"{child.header}\n\n{child.note}"

    assert box.stub.call("node", {"verb": "read", "params": {"node_handle": WRITABLE}}) == "STALE RECORDED"
    box.stub.call("node", {"verb": "append_note", "params": {"node_handle": WRITABLE, "text": "more"}})
    live = box.stub.call("node", {"verb": "read", "params": {"node_handle": WRITABLE}})
    assert "STALE RECORDED" not in live and live == f"{NODES[WRITABLE]['header']}\n\noriginal note\nmore"
    assert [row["kind"] for row in journal(box.out)] == \
        ["write", "write", "write", "served", "recorded", "write", "served"]


def test_writes_persist_and_a_chained_stub_serves_them(box):
    captured = json.loads(box.stub.call("anchor", {"verb": "point.capture", "params": {
        "parent_handle": SOCKET, "name": "the human child", "content": "the human note", "tags": ["prog-human"]}}))
    ap_id = captured["detail"]["ap_id"]
    box.stub.call("node", {"verb": "append_note", "params": {"node_handle": ap_id, "text": "a second line"}})
    state = json.loads((box.out / "stub-nodes.json").read_text(encoding="utf-8"))
    assert state[ap_id]["note"] == "the human note\na second line"
    assert state[ap_id]["parent"] == SOCKET and ap_id in state[SOCKET]["children"]

    chained = Stub(box.kit, box.out.parent / "out-chained", box.path_map, state=state)
    assert chained.call("node", {"verb": "read", "params": {"node_handle": ap_id}}) == \
        f"{state[ap_id]['header']}\n\n{state[ap_id]['note']}"
    assert ap_id in chained.nodes[SOCKET].children
    assert "▸2 · desc:2" in chained.call("anchor", {"verb": "point.read", "params": {"node_handle": SOCKET}})


def test_beacon_snippet_from_the_box_files(box):
    ambiguous = json.loads(box.stub.call("beacon", {"verb": "snippet", "params": {"source_handle": "load_rows"}}))
    assert ambiguous["error"]["code"] == "ambiguous_symbol"
    assert "matches 2 mapped nodes" in ambiguous["error"]["message"]
    assert WINDOWS_AGENT + "\\scripts\\alpha.py (line 12)" in ambiguous["error"]["message"]
    assert WINDOWS_AGENT + "\\scripts\\beta.py (line 1)" in ambiguous["error"]["message"]
    assert journal(box.out)[-1]["kind"] == "served"

    alpha = box.stub.call("beacon", {"verb": "snippet",
                                     "params": {"source_handle": "load_rows",
                                                "file_path": f"{AGENT}/scripts/alpha.py"}})
    head, body = alpha.split("\n", 1)
    assert head.startswith(f"[snippet: {WINDOWS_AGENT}\\scripts\\alpha.py | lines 6-14 of ")
    assert "| 9 lines," in head and head.endswith("tokens]")
    rows = numbered(body)
    assert (rows[6], rows[12], rows[14]) == ("# @beacon[", "def load_rows(path):", "    return rows")
    assert sorted(rows) == list(range(6, 15))

    unique = box.stub.call("beacon", {"verb": "snippet", "params": {"source_handle": "unique_name"}})
    head, body = unique.split("\n", 1)
    assert head.startswith(f"[snippet: {WINDOWS_AGENT}\\scripts\\alpha.py | lines 2-3 of ")
    assert numbered(body) == {2: "def unique_name(value):", 3: "    return value"}

    picked = box.stub.call("beacon", {"verb": "snippet",
                                      "params": {"source_handle": "load_rows",
                                                 "file_path": f"{AGENT}/scripts/beta.py"}})
    head, body = picked.split("\n", 1)
    assert head.startswith(f"[snippet: {WINDOWS_AGENT}\\scripts\\beta.py | lines 1-2 of ")
    assert numbered(body)[1] == "def load_rows(path):"

    hexed = box.stub.call("beacon", {"verb": "snippet", "params": {"source_handle": "abcdef12"}})
    assert "abcdef12" in hexed and "zz_no_such_symbol_zz" not in hexed
    assert json.loads(hexed)["error"]["code"] == "symbol_not_found"
    assert journal(box.out)[-1]["kind"] == "unanswered"


def test_beacon_check_counts_blocks(box):
    alpha = json.loads(box.stub.call("beacon", {"verb": "check",
                                                "params": {"file_path": f"{AGENT}/scripts/alpha.py"}}))
    assert alpha["success"] is True and alpha["beacon_blocks"] == 1 and alpha["files_checked"] == 1
    assert alpha["target"] == {"kind": "file", "path": f"{WINDOWS_AGENT}\\scripts\\alpha.py"}
    beta = json.loads(box.stub.call("beacon", {"verb": "check",
                                               "params": {"file_path": f"{AGENT}/scripts/beta.py"}}))
    assert beta["beacon_blocks"] == 2
    missing = box.stub.call("beacon", {"verb": "check", "params": {"file_path": f"{AGENT}/scripts/nope.py"}})
    assert json.loads(missing)["success"] is False
    assert journal(box.out)[-1]["kind"] == "unanswered"


def test_every_call_writes_one_journal_row(box):
    box.stub.call("node", {"verb": "read", "params": {"node_handle": REPLAY_ONLY}})
    box.stub.call("node", {"verb": "read", "params": {"node_handle": FROZEN}})
    box.stub.call("node", {"verb": "append_note", "params": {"node_handle": FROZEN, "text": "seven"}})
    box.stub.call("node", {"verb": "read", "params": {"node_handle": UNKNOWN}})
    rows = journal(box.out)
    assert [row["kind"] for row in rows] == ["recorded", "served", "write", "unanswered"]
    assert [(row["tool"], row["verb"]) for row in rows] == \
        [("node", "read"), ("node", "read"), ("node", "append_note"), ("node", "read")]
    for row in rows:
        assert isinstance(row["t"], str) and isinstance(row["params"], dict) and row["chars"] > 0
    assert rows[0]["params"] == {"node_handle": REPLAY_ONLY}


def test_http_round_trip(box):
    Handler.stub = box.stub
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        status, headers, body = _post(port, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert status == 200
        assert headers.get("Mcp-Session-Id") == box.stub.session
        assert json.loads(body) == {"jsonrpc": "2.0", "id": 1, "result": INITIALIZE}
        status, headers, body = _post(port, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert status == 202 and body == b""
        assert headers.get("Mcp-Session-Id") == box.stub.session
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/mcp", timeout=10)
        assert refused.value.code == 405
        assert refused.value.headers.get("Allow") == "POST, DELETE"
        refused.value.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        Handler.stub = None
    assert not thread.is_alive()
