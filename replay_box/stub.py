"""The Workflowy stub: the replay box's only Workflowy (plan [ap:H3GWHC] §3, contract [ap:N83ZMV]).

A raw JSON-RPC (MCP streamable HTTP) server on the box's own 127.0.0.1:8766/mcp. It introduces itself exactly as
the live NEXUS daemon did (its initialize reply, tool list and describe texts, captured verbatim once by the kit) and
serves only what existed at the cut, 2026-11-24 11:42:19 EST:
  1. the worker's own pre-cut Workflowy calls, replayed byte for byte when repeated exactly;
  2. a frozen snapshot of the nodes it had read or holds handles for, each unchanged since the cut (the study socket
     [ap:FA6J2E] as its prompt alone, with its three helper sockets as children); a node changed after the cut answers
     only from (1);
  3. beacon snippets and checks computed from the box's own files (the repository as of the cut);
  4. writes (capture, append, prepend, edit, etch, tags, complete) into a journal that later reads return;
  5. anything else: the daemon's own not-found reply.
Every call goes to out/stub-journal.jsonl; an unanswered one is marked `unanswered` (the run's S5 list). The stub
never connects anywhere.
Option 3 uses a separate job-start snapshot and the same server, with its starter view in option3_stub.py.

    bash replay_box/box.sh stub --kit KIT/stub --out RUN/out --map '[["/agent/prefix", "/real/prefix"], ...]'
"""
from __future__ import annotations

import argparse
import ast
import copy
import http.server
import json
import random
import re
import signal
import string
import sys
import threading
import time
import uuid
from pathlib import Path

HANDLE_KEYS = ("node_handle", "parent_handle", "root_handle", "dock_handle", "handle", "source_handle")
AP = re.compile(r"\[ap:([A-Z0-9]{6})\]")
CODE_DIRS = ("scripts", "transcription-pane", "proxy", "plugins", "chrome-extension", "agents", "config", "docs")
CODE_EXT = (".py", ".js", ".mjs", ".ts")
SOCKET = "[ap:FA6J2E]"
SOCKET_CHILDREN = ["[ap:USCTIL]", "[ap:7ERFCT]", "[ap:11CCTK]"]


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sizes(text: str) -> str:
    b = len(text.encode("utf-8"))
    return f"{b / 1024:.1f}KiB" if b >= 1024 else f"{b}B"


class Node:
    def __init__(self, handle: str, header: str, note: str, *, uuid8=None, created=None, modified=None,
                 after_cut=False, point_head=None, parent=None):
        self.handle, self.header, self.note = handle, header, note
        self.uuid = (uuid8 or uuid.uuid4().hex[:8]) + str(uuid.uuid4())[8:]
        self.created, self.modified = created, modified
        self.after_cut, self.point_head, self.parent = after_cut, point_head, parent
        self.children: list[str] = []

    @property
    def title(self) -> str:
        return self.header.split("] ", 2)[-1] if self.header.startswith("[name:") else self.header

    def lines(self) -> list[str]:
        return self.note.rstrip("\n").split("\n") if self.note.strip() else []


# @beacon[
#   id=oc-replay-box@stub.Stub,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=The Workflowy stub: replays the worker pre-cut calls exactly, serves the frozen 11:42 nodes, computes beacon reads from the box files, journals writes, else the daemon own not-found reply.,
# ]
class Stub:
    def __init__(self, kit: Path, out: Path, path_map: list[list[str]], state: dict | None = None,
                 recorded_extra: list[Path] | None = None):
        load = lambda name: json.loads((kit / name).read_text(encoding="utf-8"))
        self.init, self.tools, self.extra = load("initialize.json"), load("tools.json"), load("extra-methods.json")
        self.describes, self.samples = load("describes.json"), load("notfound-samples.json")
        self.recorded = {self.key(r["tool"], r["input"]): r["output"] for r in load("recorded.json")}
        self.path_map = [(a.rstrip("/"), r.rstrip("/")) for a, r in path_map]
        self.lock = threading.Lock()
        self.dirty: set[str] = set()
        self.nodes: dict[str, Node] = {}
        self.alias: dict[str, str] = {}
        for h, e in load("nodes.json").items():
            node = Node(h, e["header"], e["note"], uuid8=e.get("uuid8"), created=e.get("created"),
                        modified=e.get("modified"), after_cut=bool(e.get("after_cut")), point_head=e.get("point_read_head"))
            self._add(node)
        if (kit / "nodes-extra.json").exists():
            self._extra(load("nodes-extra.json"))
        self.close_mode = bool(recorded_extra)          # the chained Option 2: the Conductor's own close
        for path in recorded_extra or []:
            for r in json.loads(Path(path).read_text(encoding="utf-8")):
                self.recorded.setdefault(self.key(r["tool"], r["input"]), r["output"])
        self.job_status = (load("job-status.json") or {}).get("text") if (kit / "job-status.json").exists() else None
        if SOCKET in self.nodes:
            sock = self.nodes[SOCKET]
            sock.modified = sock.created
            sock.children = [c for c in SOCKET_CHILDREN if c in self.nodes]
            for c in sock.children:
                self.nodes[c].parent = SOCKET
        out.mkdir(parents=True, exist_ok=True)
        self.out = out
        self.journal = open(out / "stub-journal.jsonl", "a", encoding="utf-8")
        self._symbols = None
        self.session = uuid.uuid4().hex
        if state is not None:
            self.load_state(state)

    def _extra(self, extra: dict) -> None:
        """Nodes rebuilt at the cut from the Conductor's own record (kit conductor step): the program root as it stood
        then (served in full, not only from recordings), and children it holds that the frozen snapshot lacks."""
        for h, e in extra.items():
            n = self.nodes.get(h)
            if n is None:
                n = Node(h, e["header"], e["note"], uuid8=e.get("uuid8"), parent=e.get("parent"))
                self._add(n)
            elif e.get("after_cut") is False:
                n.header, n.note, n.after_cut, n.point_head = e["header"], e["note"], False, None
            if e.get("children"):
                n.children = list(e["children"])
                for c in n.children:
                    if c in self.nodes:
                        self.nodes[c].parent = h
            if e.get("parent"):
                n.parent = e["parent"]

    def load_state(self, state: dict) -> None:
        """Start from an earlier run's end state (its stub-nodes.json): the chained Option-2 stub serves what the
        Option-1 worker wrote (its Result in the socket's note, its human child) on top of the frozen snapshot."""
        for h, e in state.items():
            n = self.nodes.get(h)
            if n is None:
                n = Node(h, e["header"], e["note"], created=e.get("created"), modified=e.get("modified"),
                         parent=e.get("parent"))
                if e.get("uuid"):
                    n.uuid = e["uuid"]
                self._add(n)
            n.header, n.note, n.parent = e["header"], e["note"], e.get("parent")
            n.children = list(e.get("children") or [])
            n.after_cut = False
            n.modified = e.get("modified") or n.modified
            self.dirty.add(h)

    # ---- bookkeeping ------------------------------------------------------------------------------------------
    @staticmethod
    def key(tool: str, args) -> str:
        return json.dumps({"tool": tool, "input": args}, sort_keys=True, ensure_ascii=False)

    def _add(self, node: Node) -> None:
        self.nodes[node.handle] = node
        core = AP.search(node.handle)
        for a in filter(None, (node.handle, core and core.group(1), node.uuid, node.uuid[:8])):
            self.alias[a] = node.handle

    def node(self, handle) -> Node | None:
        if not isinstance(handle, str):
            return None
        h = handle.strip()
        m = AP.search(h)
        key = self.alias.get(h) or (m and self.alias.get(m.group(1))) or self.alias.get(h[:8])
        return self.nodes.get(key) if key else None

    def log(self, **row) -> None:
        row["t"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self.lock:
            self.journal.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.journal.flush()

    # ---- paths ------------------------------------------------------------------------------------------------
    def real(self, path: str) -> Path | None:
        p = path.replace("\\", "/")
        p = re.sub(r"^([A-Za-z]):/", lambda m: f"/mnt/{m.group(1).lower()}/", p)
        for agent, real in self.path_map:
            if p == agent or p.startswith(agent + "/"):
                return Path(real + p[len(agent):])
        return None

    @staticmethod
    def windows(path: str) -> str:
        p = path.replace("\\", "/")
        m = re.match(r"^/mnt/([a-z])/(.*)$", p)
        return f"{m.group(1).upper()}:\\" + m.group(2).replace("/", "\\") if m else path

    # ---- the MCP surface --------------------------------------------------------------------------------------
    def rpc(self, msg: dict):
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            return None                                     # a notification
        if method == "initialize":
            result = copy.deepcopy(self.init)
        elif method == "tools/list":
            result = copy.deepcopy(self.tools)
        elif method in self.extra and isinstance(self.extra[method], dict) and "result" in self.extra[method]:
            result = copy.deepcopy(self.extra[method]["result"])
        elif method == "ping":
            result = {}
        elif method == "tools/call":
            params = msg.get("params") or {}
            text = self.call(params.get("name"), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def call(self, tool: str, args: dict) -> str:
        verb = args.get("verb") if isinstance(args, dict) else None
        params = args.get("params") if isinstance(args, dict) else None
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except ValueError:
                params = {}
        params = params if isinstance(params, dict) else {}
        if "_nexus" in params:
            # OpenCode's MCP plugins add the daemon's invocation key (_nexus) to every Workflowy call; it is the
            # daemon's protocol, not part of the call, and the recordings never carried it.
            params = {k: v for k, v in params.items() if k != "_nexus"}
            args = {**args, "params": params}
        handles = set(AP.findall(json.dumps(params))) | {params.get(k) for k in HANDLE_KEYS if isinstance(params.get(k), str)}
        op = getattr(self, f"op_{tool}_{(verb or '').replace('.', '_')}", None)
        kind, text = None, None
        if op is not None and getattr(op, "write", False):
            text = op(params)
            kind = "write" if text is not None else None
        if text is None and not ({f"[ap:{h}]" for h in handles if len(h) == 6} | handles) & self.dirty:
            rec = self.recorded.get(self.key(tool, args))
            if rec is not None:
                text, kind = rec, "recorded"
        if text is None and op is not None and not getattr(op, "write", False):
            text = op(params)
            kind = "served" if text is not None else None
        if text is None:
            text, kind = self.not_found(tool, verb, params), "unanswered"
        self.log(tool=tool, verb=verb, params=params, kind=kind, chars=len(text))
        if kind == "write":
            self.save()
        return text

    # ---- not found --------------------------------------------------------------------------------------------
    def not_found(self, tool, verb, params) -> str:
        if tool == "beacon" and verb == "snippet":
            sample = json.loads(self.samples["beacon.snippet"]["result"]["content"][0]["text"])
            name = str(params.get("source_handle"))
            text = json.dumps(sample, ensure_ascii=False, indent=2)
            return text.replace("zz_no_such_symbol_zz", name)
        if tool == "glimpse":
            text = self.samples["glimpse.run"]["result"]["content"][0]["text"]
            root = next((params.get(k) for k in HANDLE_KEYS if params.get(k)), "?")
            return text.replace("ffffffff", str(root)).replace('"glimpse.run"', f'"glimpse.{verb}"')
        h = next((params.get(k) for k in HANDLE_KEYS if params.get(k)), None) or "?"
        msg = (f"RuntimeError: workflowy_read_node: handle '{h}' did not resolve to a Workflowy node (exact UUID, "
               "unique UUID-prefix, or [ap:CORE] anchor-point handle). No action was taken. Check the UUID/AP-ID, or "
               "run workflowy_refresh_nodes_export_cache if you believe the cache is stale.")
        return compact({"success": False, "operation": f"{tool}.{verb}", "error": {
            "code": "operation_failed", "message": msg,
            "describe_hint": {"tool": tool, "verb": "describe", "of": verb}},
            "help": f"{tool}(verb='describe', params={{'of': '{verb}', 'detail': 'full'}})"})

    # ---- reads ------------------------------------------------------------------------------------------------
    def _rows(self, lines: list[str], first: int) -> str:
        width = len(str(first + len(lines) - 1)) if lines else 1
        return "\n".join(f"{first + i:>{width}} | {line}" for i, line in enumerate(lines))

    def _window(self, n: Node, p: dict):
        lines = n.lines()
        total = len(lines)
        start, end = p.get("start_line"), p.get("end_line")
        if p.get("offset") is not None or p.get("limit") is not None:
            start = int(p.get("offset") or 0) + 1      # the daemon's offset skips that many lines (0-based)
            end = start + int(p.get("limit") or total) - 1
        if start is None and end is None:
            return None, lines, total
        start = max(1, int(start or 1))
        end = min(total, int(end or total))
        return (start, end), lines[start - 1:end], total

    def _size_line(self, n: Node, a: int = 1, b: int | None = None) -> str:
        total = len(n.lines())
        b = total if b is None else b
        size = len(n.note.encode("utf-8"))
        return f"[note: lines {a}-{b} of {total} | {total} lines, {size} bytes, ~{size // 3} tokens]"

    def op_node_read(self, p):
        n = self.node(p.get("node_handle"))
        if n is None or (n.after_cut and n.handle not in self.dirty):
            return None
        if p.get("size_only"):
            return f"{n.header}\n\n{self._size_line(n)}"
        window, lines, total = self._window(n, p)
        numbered = bool(p.get("with_line_numbers") or p.get("numbering"))
        if window:
            return self._rows(lines, window[0]) if numbered else "\n".join(lines)
        limit = int(p.get("max_lines", 400) or 0)
        if limit and total > limit:
            half = limit // 2
            head, tail = lines[:half], lines[-half:]
            gap = (half + 1, total - half)
            elide = f"… [lines {gap[0]}-{gap[1]} not shown: read them with offset={gap[0] - 1}, limit={gap[1] - gap[0] + 1}]"
            body = (self._rows(head, 1) + "\n" + elide + "\n" + self._rows(tail, gap[1] + 1)) if numbered else \
                "\n".join(head + [elide] + tail)
        else:
            body = self._rows(lines, 1) if numbered else n.note.rstrip("\n")
        return f"{n.header}\n\n{body}"

    def _point_head(self, n: Node) -> str:
        if n.point_head and n.handle != SOCKET and n.handle not in self.dirty:
            return n.point_head
        kids = len(n.children)
        tree = n.note + "".join(self.nodes[c].note for c in n.children if c in self.nodes)
        first = f"{n.handle} {n.title} ▸{kids} · desc:{kids} · self:{_sizes(n.title + n.note)} · tree:{_sizes(tree)}"
        stamp = n.created or int(time.time())
        return f"{first}\ncreated {stamp} · modified {n.modified or stamp} · {n.uuid[:8]}"

    def op_anchor_point_read(self, p):
        n = self.node(p.get("node_handle"))
        if n is None or (n.after_cut and n.handle not in self.dirty):
            return None
        head = self._point_head(n) + "\n\n" + self._size_line(n)
        if p.get("size_only"):
            return head
        window, lines, _ = self._window(n, p)
        return head + "\n" + self._rows(lines, window[0] if window else 1)

    def op_node_search(self, p):
        root = self.node(p.get("node_handle") or p.get("root_handle"))
        if root is None or (root.after_cut and root.handle not in self.dirty):
            return None
        query = str(p.get("query") or "")
        flags = 0 if p.get("case_sensitive") else re.I
        try:
            rx = re.compile(query if p.get("is_regex") else re.escape(query), flags)
        except re.error as e:
            return compact({"success": False, "operation": "node.search", "error": {"code": "invalid_regex",
                                                                                     "message": str(e)}})
        todo, groups, count = [root.handle], [], 0
        limit = int(p.get("max_matches") or 100)
        while todo:
            n = self.nodes.get(todo.pop(0))
            if n is None:
                continue
            if p.get("root_handle"):
                todo.extend(n.children)
            hits = [(i + 1, line) for i, line in enumerate(n.lines()) if rx.search(line)]
            if hits:
                hits = hits[:max(0, limit - count)]
                count += len(hits)
                width = len(str(hits[-1][0])) if hits else 1
                rows = "\n".join(f"{i:>{width}} | {line[:int(p.get('match_width') or 1000)]}" for i, line in hits)
                groups.append(f"Matched {len(hits)} lines in {n.uuid} \"{n.header.replace('[name: not editable] ', '')}\":\n{rows}")
        body = "\n\n".join(groups) if groups else "No matching lines."
        return (f"Source: live node note.\n\n{body}\n\nPagination: offset=0; returned_matches={count}; "
                f"returned_occurrences={count}; has_more=false; next_offset=null.")

    def _describe(self, tool, p):
        hit = self.describes.get(f"{tool}|{p.get('of') or 'index'}")
        return hit["result"]["content"][0]["text"] if hit and hit.get("result") else None

    def op_node_describe(self, p): return self._describe("node", p)
    def op_anchor_describe(self, p): return self._describe("anchor", p)
    def op_beacon_describe(self, p): return self._describe("beacon", p)
    def op_glimpse_describe(self, p): return self._describe("glimpse", p)
    def op_lightning_rod_describe(self, p): return self._describe("lightning_rod", p)
    def op_slice_group_describe(self, p): return self._describe("slice_group", p)
    def op_system_describe(self, p): return self._describe("system", p)
    def op_tag_describe(self, p): return self._describe("tag", p)

    def op_system_job_status(self, p):
        """The close's own job.status reply (arm-independent: the daemon's Cartographer jobs at 11:51), Option 2 only,
        with its times moved to the replay's clock: in the original the running refresh began 3 minutes after the
        worker's commit and 2 minutes before this read, so it covered the change; left at 16:50 UTC it predates a
        replayed commit and sends the close after a refresh the original never ran."""
        if not self.close_mode or not self.job_status:
            return None
        import datetime as dt
        shift = dt.datetime.now(dt.timezone.utc) - dt.datetime(2026, 11, 24, 16, 51, 54, tzinfo=dt.timezone.utc)

        def moved(m):
            raw = m.group(0)
            when = dt.datetime.fromisoformat(raw.replace("Z", "+00:00")) + shift
            return when.isoformat(timespec="milliseconds" if "." in raw else "seconds").replace("+00:00", "Z") \
                if raw.endswith("Z") else when.isoformat(timespec="seconds")
        return re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", moved, self.job_status)

    def op_anchor_dock_peek(self, p):
        """The daemon's refusal for a node that is not an Anchor Dock; a real Dock is not rendered (S5)."""
        n = self.node(p.get("dock_handle") or p.get("node_handle"))
        if n is None or "#wfy-ns" in n.header:
            return None
        return compact({"success": False, "operation": "anchor.dock.peek", "error": {
            "code": "operation_failed", "message": f"RuntimeError: Node {n.uuid} is not an Anchor Dock.",
            "describe_hint": {"tool": "anchor", "verb": "describe", "of": "dock.peek"}},
            "help": "anchor(verb='describe', params={'of': 'dock.peek', 'detail': 'full'})"})

    def op_system_ping(self, p):
        return compact({"success": True, "operation": "system.ping", "status": "ok"})

    # ---- beacon: computed from the box's own files ----------------------------------------------------------
    def _symbol_index(self) -> dict[str, list[tuple[str, int, int]]]:
        if self._symbols is not None:
            return self._symbols
        index: dict[str, list[tuple[str, int, int]]] = {}
        repo = next((a for a, _ in self.path_map if a.endswith("/opencode-companion")), None)
        root = self.real(repo) if repo else None
        for d in CODE_DIRS:
            for f in sorted((root / d).rglob("*")) if root and (root / d).exists() else []:
                if f.suffix not in CODE_EXT or "node_modules" in f.parts:
                    continue
                agent = repo + "/" + str(f.relative_to(root))
                for name, a, b in self._symbols_in(f):
                    index.setdefault(name, []).append((agent, a, b))
        self._symbols = index
        return index

    @staticmethod
    def _symbols_in(f: Path):
        text = f.read_text(encoding="utf-8", errors="replace")
        lines = text.split("\n")
        if f.suffix == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                return []
            out = []

            def walk(node, prefix=""):
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                        out.append((prefix + child.name, start, child.end_lineno))
                        if prefix:
                            out.append((child.name, start, child.end_lineno))
                        if isinstance(child, ast.ClassDef):
                            walk(child, prefix + child.name + ".")
            walk(tree)
            return out
        out = []
        pat = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?\s*(\w+)\s*\(|class\s+(\w+)"
                         r"|(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|\w+\s*=>)"
                         r"|(?!(?:if|for|while|switch|catch|return|function)\b)(\w+)\s*\([^)]*\)\s*\{)")
        for i, line in enumerate(lines):
            m = pat.match(line)
            if not m:
                continue
            name = next(g for g in m.groups() if g)
            depth, end, opened = 0, i, False
            for j in range(i, min(len(lines), i + 4000)):
                depth += lines[j].count("{") - lines[j].count("}")
                opened = opened or "{" in lines[j]
                if opened and depth <= 0:
                    end = j
                    break
            out.append((name, i + 1, end + 1))
        return out

    @staticmethod
    def _with_beacon(lines: list[str], start: int) -> int:
        i = start - 2
        if i >= 0 and re.match(r"^\s*(#|//)\s*\]\s*$", lines[i]):
            while i >= 0 and not re.search(r"@beacon\[", lines[i]):
                i -= 1
            if i >= 0:
                return i + 1
        return start

    def op_beacon_snippet(self, p):
        name = str(p.get("source_handle") or "").strip()
        if re.fullmatch(r"[0-9a-f]{8}([0-9a-f-]{28})?", name):
            return None                                     # a map node id: only the recorded call answers
        fp = p.get("file_path")
        cands = self._symbol_index().get(name, [])
        if fp:
            want = str(self.real(fp) or "")
            cands = [c for c in cands if str(self.real(c[0])) == want] or self._file_symbols(fp, name)
        if not cands:
            return None
        if len(cands) > 1:
            return json.dumps({"success": False, "operation": "beacon.snippet", "error": {
                "code": "ambiguous_symbol", "message": f"symbol {name!r} matches {len(cands)} mapped nodes; pass "
                f"file_path to choose: " + "; ".join(self.windows(c[0]) + f" (line {c[1]})" for c in cands[:12])}},
                ensure_ascii=False, indent=2)
        agent, a, b = cands[0]
        lines = self.real(agent).read_text(encoding="utf-8", errors="replace").split("\n")
        a = self._with_beacon(lines, a)
        if p.get("start_line") or p.get("end_line"):
            a, b = int(p.get("start_line") or a), int(p.get("end_line") or b)
        body = lines[a - 1:b]
        text = "\n".join(body)
        size = len(text.encode("utf-8"))
        head = (f"[snippet: {self.windows(agent)} | lines {a}-{b} of {len(lines)} | {len(body)} lines, {size} bytes, "
                f"~{size // 3} tokens]")
        if len(body) > 64 and not (p.get("start_line") or p.get("end_line")):
            gap = (a + 32, b - 32)
            return (head + "\n" + self._rows(body[:32], a) + f"\n… {gap[1] - gap[0] + 1} lines omitted (lines "
                    f"{gap[0]}-{gap[1]}): read them with start_line={gap[0]}, end_line={gap[1]}\n"
                    + self._rows(body[-32:], gap[1] + 1))
        return head + "\n" + self._rows(body, a)

    def _file_symbols(self, fp: str, name: str):
        real = self.real(fp)
        if not real or not real.exists():
            return []
        return [(fp.replace("\\", "/") if fp.startswith("/") else str(fp), a, b)
                for n, a, b in self._symbols_in(real) if n == name]

    def op_beacon_check(self, p):
        fp = str(p.get("file_path") or "")
        real = self.real(fp)
        if not real or not real.exists():
            return None
        blocks = real.read_text(encoding="utf-8", errors="replace").count("@beacon[")
        return json.dumps({"success": True, "operation": "beacon.check",
                           "summary_line": "1 file · 0 errors · 0 warnings · 0 info",
                           "target": {"kind": "file", "path": self.windows(fp)},
                           "files_checked": 1, "beacon_blocks": blocks, "findings": []}, ensure_ascii=False, indent=2)

    # ---- writes -----------------------------------------------------------------------------------------------
    def _new_ap(self) -> str:
        while True:
            h = "[ap:" + "".join(random.choice(string.ascii_uppercase + string.digits) for _ in range(6)) + "]"
            if h not in self.nodes:
                return h

    def _create(self, parent: Node, name: str, note: str, tags) -> Node:
        handle = self._new_ap()
        tagtext = "".join(f" #{t.lstrip('#')}" for t in (tags or []))
        node = Node(handle, f"[name: not editable] {handle} {name}{tagtext}", note or "", created=int(time.time()),
                    modified=int(time.time()), parent=parent.handle)
        self._add(node)
        parent.children.append(handle)
        self.dirty |= {handle, parent.handle}
        return node

    def op_anchor_point_capture(self, p):
        parent = self.node(p.get("parent_handle"))
        if parent is None:
            return None
        note = p.get("content") or p.get("note") or ""
        if p.get("note_file"):
            real = self.real(str(p["note_file"]))
            note = real.read_text(encoding="utf-8") if real and real.exists() else ""
        node = self._create(parent, str(p.get("name") or ""), note, p.get("tags"))
        tags = [{"node_id": node.uuid, "requested": list(p.get("tags") or []),
                 "tags_added": [f"#{t.lstrip('#')}" for t in p.get("tags") or []], "already_present": [],
                 "expand_postfix_applied": False}] if p.get("tags") else []
        return compact({"success": True, "operation": "anchor.point.capture", "changed": True, "warnings": [],
                        "detail": {"success": True, "nodes_created": 1, "root_node_ids": [node.uuid], "api_calls": 0,
                                   "retries": 0, "errors": [], **({"tags_applied": tags} if tags else {}),
                                   "_source": {"content": {"name": p.get("name"), "note_chars": len(note)}},
                                   "ap_id": node.handle, "uuid": node.uuid}})
    op_anchor_point_capture.write = True

    def _note_change(self, p, position):
        n = self.node(p.get("node_handle"))
        if n is None:
            return None
        text = p.get("text") or ""
        if p.get("text_file"):
            real = self.real(str(p["text_file"]))
            text = real.read_text(encoding="utf-8") if real and real.exists() else ""
        sep = p.get("separator", "\n")
        n.note = (n.note + sep + text if n.note else text) if position == "append" else (text + sep + n.note if n.note else text)
        n.modified = int(time.time())
        self.dirty.add(n.handle)
        return compact({"success": True, "operation": f"node.{position}_note", "changed": True, "warnings": [],
                        "detail": {"success": True, "node_id": n.uuid, "position": position,
                                   "note_chars": len(n.note), "note_lines": len(n.lines()),
                                   "added_chars": len(text), "warnings": []}})

    def op_node_append_note(self, p): return self._note_change(p, "append")
    op_node_append_note.write = True

    def op_node_prepend_note(self, p): return self._note_change(p, "prepend")
    op_node_prepend_note.write = True

    def op_node_edit(self, p):
        n = self.node(p.get("node_handle"))
        if n is None:
            return None
        before = n.note
        edits = list(p.get("note_edits") or [])
        if p.get("search") is not None:
            edits.insert(0, {"search": p["search"], "replace": p.get("replace", ""), "replace_all": p.get("replace_all")})
        ledger = []
        for e in edits:
            s, r = e.get("search") or e.get("old") or "", e.get("replace") or e.get("new") or ""
            found = n.note.count(s) if s else 0
            if found:
                n.note = n.note.replace(s, r) if e.get("replace_all") else n.note.replace(s, r, 1)
            ledger.append({"search_chars": len(s), "matches": found, "applied": bool(found)})
        if "note" in p and p["note"] is not None:
            n.note = p["note"]
        if p.get("note_file"):
            real = self.real(str(p["note_file"]))
            n.note = real.read_text(encoding="utf-8") if real and real.exists() else n.note
        if p.get("name"):
            tags = re.findall(r"(?: #[\w-]+)+$", n.header)
            n.header = f"[name: not editable] {n.handle} {p['name']}{tags[0] if tags else ''}"
        n.modified = int(time.time())
        self.dirty.add(n.handle)
        return compact({"success": True, "operation": "node.edit", "changed": n.note != before or bool(p.get("name")),
                        "warnings": [], "detail": {"success": True, "node_id": n.uuid, "note_chars": len(n.note),
                                                   "match_ledger": ledger}})
    op_node_edit.write = True

    def op_node_etch(self, p):
        parent = self.node(p.get("parent_handle"))
        if parent is None:
            return None
        nodes = p.get("nodes")
        nodes = json.loads(nodes) if isinstance(nodes, str) else (nodes or [])
        made = []

        def plant(under: Node, items):
            for it in items:
                node = self._create(under, str(it.get("name") or ""), it.get("note") or "", None)
                made.append(node.uuid)
                plant(node, it.get("children") or [])
        plant(parent, nodes)
        return compact({"success": True, "operation": "node.etch", "changed": True, "warnings": [],
                        "detail": {"success": True, "nodes_created": len(made), "root_node_ids": made}})
    op_node_etch.write = True

    def _tags(self, p, verb):
        n = self.node(p.get("node_handle") or p.get("handle"))
        if n is None:
            return None
        for t in p.get("tags") or []:
            tag = f" #{str(t).lstrip('#')}"
            if verb == "add" and tag not in n.header:
                n.header += tag
            if verb == "remove":
                n.header = n.header.replace(tag, "")
        self.dirty.add(n.handle)
        return compact({"success": True, "operation": f"tag.{verb}", "changed": True, "node_id": n.uuid})

    def op_tag_add(self, p): return self._tags(p, "add")
    op_tag_add.write = True

    def op_tag_remove(self, p): return self._tags(p, "remove")
    op_tag_remove.write = True

    def _complete(self, p, verb):
        n = self.node(p.get("node_handle"))
        if n is None:
            return None
        self.dirty.add(n.handle)
        return compact({"success": True, "operation": f"node.{verb}", "changed": True, "node_id": n.uuid,
                        "child_count": len(n.children)})

    def op_node_complete(self, p): return self._complete(p, "complete")
    op_node_complete.write = True

    def op_node_uncomplete(self, p): return self._complete(p, "uncomplete")
    op_node_uncomplete.write = True

    def snapshot(self) -> dict:
        """Every node the box changed or created, as it stands (the run's Workflowy output)."""
        return {h: {"header": n.header, "note": n.note, "parent": n.parent, "children": n.children, "uuid": n.uuid,
                    "created": n.created, "modified": n.modified}
                for h, n in self.nodes.items() if h in self.dirty}

    def save(self) -> None:
        """Rewrite out/stub-nodes.json after every write, atomically: the run's Workflowy output survives any stop."""
        with self.lock:
            tmp = self.out / "stub-nodes.json.tmp"
            tmp.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.out / "stub-nodes.json")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    stub: Stub = None

    def _send(self, code: int, body: bytes = b"", ctype: str = "application/json", extra: dict | None = None):
        self.send_response(code)
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_POST(self):
        if self.path.split("?")[0] != "/mcp":
            return self._send(404, b'{"error":"not found"}')
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            msg = json.loads(body or b"null")
        except ValueError:
            return self._send(400, compact({"jsonrpc": "2.0", "id": None, "error": {"code": -32700,
                                                                                    "message": "Parse error"}}).encode())
        batch = msg if isinstance(msg, list) else [msg]
        replies = [r for m in batch if isinstance(m, dict) and (r := self.stub.rpc(m)) is not None]
        extra = {"Mcp-Session-Id": self.stub.session}
        if not replies:
            return self._send(202, b"", extra=extra)
        out = replies if isinstance(msg, list) else replies[0]
        self._send(200, compact(out).encode("utf-8"), extra=extra)

    def do_GET(self):
        self._send(405, b"", extra={"Allow": "POST, DELETE"})

    def do_DELETE(self):
        self._send(200)

    def log_message(self, fmt, *args):
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="box.sh stub")
    ap.add_argument("--kit", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--map", required=True, help="JSON list of [agent prefix, real prefix]")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--ready-file")
    ap.add_argument("--state", help="an earlier run's stub-nodes.json to start from (the chained Option 2)")
    ap.add_argument("--recorded-extra", action="append", help="more recorded calls (the Conductor's own, Option 2)")
    ap.add_argument("--option3-arm", choices=tuple("ABC"), help="serve the selected job-start arm")
    a = ap.parse_args(argv)
    if a.option3_arm:
        from replay_box.option3_stub import StartStub
        stub = StartStub(Path(a.kit), Path(a.out), json.loads(a.map), a.option3_arm)
    else:
        state = json.loads(Path(a.state).read_text(encoding="utf-8")) if a.state else None
        stub = Stub(Path(a.kit), Path(a.out), json.loads(a.map), state=state,
                    recorded_extra=[Path(x) for x in a.recorded_extra or []])
    Handler.stub = stub
    server = http.server.ThreadingHTTPServer((a.bind, a.port), Handler)
    server.daemon_threads = True
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))   # so the finally below runs on the supervisor's stop
    if a.ready_file:
        Path(a.ready_file).write_text(str(a.port))
    try:
        server.serve_forever()
    finally:
        stub.save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
