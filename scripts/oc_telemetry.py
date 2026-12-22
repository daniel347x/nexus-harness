#!/usr/bin/env python3
"""oc_telemetry.py — job-context phases and OpenCode/Antigravity stream/tool windows.

Built strictly on Room + claude_records + agy_records + opencode_records:
- Session inventory, membership, role, program_kind, and live status come solely from Room.
- Conversations come solely from the three engine decoders (zero local caches, zero legacy DBs,
  zero folder scans, zero prefix guesses).
- Missing facts read honestly as "not recorded" / "copy unavailable" or fail loudly by name.
"""
from __future__ import annotations

import argparse
import ast
import functools
import json
import os
import posixpath
import re
import shlex
import stat
import statistics
import sys
import time
import tomllib
import warnings
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agy_records  # noqa: E402
import claude_records  # noqa: E402
import model_catalog  # noqa: E402
import opencode_records  # noqa: E402

SCHEMA = "oc-telemetry/1"     # the --json schema; additive changes keep the name
CMD_CAP = 64_000              # shell command characters kept (classification parses the whole command)
SUPPORTED_TELEMETRY_ROLES = frozenset({"IMPLEMENTER"})

# ---------------------------------------------------------------------------------------------- formatting


def kt(tokens: int | None, sign: bool = False) -> str:
    """Kilo-tokens, always with the unit: 50.3 KT under 100 KT, 431 KT above."""
    if tokens is None:
        return "—"
    v = tokens / 1000
    body = f"{abs(v):.1f}" if abs(v) < 100 else f"{abs(v):.0f}"
    return f"{'-' if v < 0 else ('+' if sign else '')}{body} KT"


def kb(nbytes: int) -> str:
    return f"{nbytes / 1000:.1f} KB"


def minutes(ms: int | None, digits: int = 0) -> str:
    if ms is None:
        return "—"
    v = ms / 60000
    return f"{int(v + 0.5)}" if digits == 0 else f"{v:.{digits}f}"


def hms(ms: int | None) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ms / 1000)) if ms else "—"


def ms_to_iso(ms: int) -> str:
    """Epoch ms → local ISO with milliseconds and offset, exact (integer arithmetic): what --since/--until take back."""
    return (datetime.fromtimestamp(ms // 1000).astimezone() + timedelta(milliseconds=ms % 1000)).isoformat(
        timespec="milliseconds")


def iso_to_ms(text: str) -> int:
    """An ISO timestamp → epoch ms, rounded (never truncated: 0.057 s * 1000 is 56.99… in floating point)."""
    return round(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def short_sid(sid: str) -> str:
    """Short display form of a session id (syntax formatting only; never used to infer engine)."""
    if len(sid) > 11 and sid[3:4] == "_":
        return sid[:13]
    return sid[:11]


MODEL_LABELS = ((r"sol\d*-fast", "Sol Fast"), (r"sol", "Sol"), (r"astra", "Astra"), (r"opus", "Opus"),
                (r"fable", "Fable"), (r"sonnet", "Sonnet"), (r"haiku", "Haiku"), (r"ds\d*-flash|deepseek", "DS Flash"),
                (r"grok", "Grok"), (r"gemini", "Gemini"), (r"kimi", "Kimi"))


def model_label(agent: str) -> str:
    for rx, label in MODEL_LABELS:
        if re.search(rx, agent or "", re.I):
            return label
    return agent or "?"


# ---------------------------------------------------------------------------------------------- one tool call
#
# A session is reduced once, when its messages are first read, to compact steps: one per message, an assistant step
# carrying its occupancy and its tool calls. A call keeps what the rules read (tool, verb, target handles, path or
# command) plus a few facts from its output (a node's title line, the job root a socket names, created ids), never the
# output itself. The rules then run over these steps on every call (milliseconds), so a rule change needs no re-read.

WF_PREFIXES = ("mcp__workflowy__", "workflowy_", "workflowy-")
HANDLE_KEYS = ("node_handle", "parent_handle", "handle", "root_handle", "source_handle", "dock_handle")
RENDER_VERBS = {"estate", "run", "render", "sift", "render_tags", "render_search", "render_symbols", "render_nodes"}
WF_MUT_VERBS = {"edit", "append_note", "prepend_note", "etch", "move", "complete", "uncomplete", "delete",
                "point.capture", "point.extract", "point.assign_id", "point.remove_id", "point.promote",
                "point.touch", "add", "remove", "rename", "batch", "update_emoji", "prepend_emoji",
                "append_emoji", "dock.create", "dock.update", "dock.promote", "dock.demote", "tags.ensure",
                "tags.remove", "sync_node", "purge.apply", "merge.persist", "archives.mount"}
FILE_READ = {"read", "grep", "glob", "list", "ls", "view"}
FILE_LIST = {"glob", "list", "ls"}   # names, not source contents, even when the names end in .py
FILE_EDIT = {"edit", "write", "patch", "apply_patch", "multiedit", "notebookedit"}
SHELL = {"shell", "bash"}
SID_RX = re.compile(r"\b(ses_[0-9A-Za-z]{20,40}|(?:cc|agy)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b")
# An optional job-root reference in a socket's first paragraph. Every flat leg has its own socket;
# unit and leg labels come from its title. Its role is the session_role line.
JOB_ROOT_RX = re.compile(r"\bof job (\[ap:[0-9A-Z]+\]|[0-9a-f]{8})")
SESSION_ROLE_RX = re.compile(r"\bsession_role:\s*[*`]*([A-Za-z][A-Za-z_]*(?: [A-Za-z][A-Za-z_]*){0,2})")
WORKTREE_FIELD_RX = re.compile(
    r"(?im)^[ \t]*(?:\d+\s*\|[ \t]*)?(?:[-*][ \t]+)?\*{0,2}(?:worktree(?: path)?|working_directory)"
    r"\*{0,2}(?:[ \t]*:\*{0,2})?[ \t]+(?:`([^`\n]+)`|\"([^\"\n]+)\"|'([^'\n]+)'|([^\s]+))"
)
SHELL_PATH_LITERAL_RX = re.compile(r"""['"]((?:/|~/|(?:\.\.?/)*tmp/|[A-Za-z]:[\\/])[^'"\n]+)['"]""")


def norm_tool(name: str | None) -> str:
    """mcp__workflowy__node / workflowy_node → wf.node; the context tool → context_status; Claude's Read → read."""
    n = name or "?"
    for pre in WF_PREFIXES:
        if n.startswith(pre):
            return "wf." + n[len(pre):]
    if n.startswith("mcp__context__") or n.startswith("context_"):
        return "context_status"
    return n.lower()


def norm_handle(h) -> str:
    """'[ap:X]' stays; a full UUID or any hex prefix → its first 8 hex characters (the house handle)."""
    s = str(h or "").strip().strip("`'\"")
    if re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F-]+)?", s):
        return s[:8].lower()
    m = re.fullmatch(r"\[?ap:([0-9A-Z]+)\]?", s)
    return f"[ap:{m.group(1)}]" if m else s


def params_of(inp: dict) -> dict:
    p = inp.get("params")
    if isinstance(p, str):
        try:
            p = json.loads(p)
        except ValueError:
            p = {}
    return p if isinstance(p, dict) else {}


def _json_head(out: str) -> dict:
    try:
        d = json.loads(out)
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def compact_call(name: str | None, inp) -> dict:
    """Keep path and working-directory inputs, execution facts and join identities; finish_call adds output facts."""
    tool = norm_tool(name)
    inp = inp if isinstance(inp, dict) else {}
    raw = json.dumps(inp, ensure_ascii=False, default=str)
    try:
        in_len = len(raw.encode())
    except UnicodeEncodeError:
        in_len = len(raw.encode("utf-8", "surrogatepass"))
    c: dict = {"tool": tool, "in_len": in_len}
    if tool in FILE_READ or tool in FILE_EDIT or tool in SHELL:
        wd = inp.get("workdir") or inp.get("cwd") or inp.get("working_directory")
        if isinstance(wd, str) and wd:
            c["wd"] = wd
    if tool.startswith("wf."):
        p = params_of(inp)
        c["verb"] = str(inp.get("verb") or "")
        hs = {k: norm_handle(p[k]) for k in HANDLE_KEYS if isinstance(p.get(k), str) and p.get(k)}
        if hs:
            c["h"] = hs
        if c["verb"] in RENDER_VERBS:
            c["spec"] = json.dumps(p, ensure_ascii=False, default=str)[:2000]
        if c["verb"] == "point.capture":
            c["cname"] = str(p.get("name") or "")[:200]
            c["chead"] = str(p.get("content") or "")[:200]
        if c["verb"] in ("point.capture", "etch") and "prog-report--expand" in json.dumps(p, ensure_ascii=False, default=str):
            c["report_capture"] = True
        if tool == "wf.beacon" and c["verb"] == "map.refresh":
            c["refresh_work"] = "pure"
            c["refresh_launch"] = True
        if tool == "wf.system" and c["verb"] == "job.status" and isinstance(p.get("job_id"), str):
            c["refresh_poll"] = p["job_id"]
            if p["job_id"].startswith("carto-refresh-"):
                c["refresh_work"] = "pure"
        first = next(iter(hs.values()), "")
        c["desc"] = f"{tool[3:]}.{c['verb']} {first}".strip()
    elif tool in FILE_READ or tool in FILE_EDIT:
        path = str(inp.get("filePath") or inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or "")
        if path:
            c["path"] = path
        if tool == "grep" and (inp.get("output_mode") or name == "Grep"):
            c["mode"] = inp.get("output_mode") or "files_with_matches"  # Claude's default, unlike OpenCode's grep
        pt = inp.get("patchText") or inp.get("patch_text") or inp.get("patch") or ""
        files = re.findall(r"\*\*\* (?:Add|Update|Delete) File: (.+)", str(pt))
        if files:
            c["files"] = [f.strip() for f in files[:20]]
        target = path or (files[0] if files else "") or str(inp.get("pattern") or "")
        c["desc"] = f"{tool} {target[-70:]}"
    elif tool in SHELL:
        cmd = str(inp.get("command") or "")
        c["cmd"] = cmd[:CMD_CAP]
        wait_kind = helper_wait_kind(cmd)
        if wait_kind:
            c["helper_wait"] = wait_kind
        test_kind = test_work_kind(cmd)
        if test_kind:
            c["test_work"] = test_kind
            if shell_background(cmd):
                c["background_test"] = "detached_shell"
            elif inp.get("background") or inp.get("run_in_background"):
                c["background_test"] = True
        refresh = refresh_work_kind(cmd)
        if refresh:
            c["refresh_work"] = refresh
            if inp.get("background") or inp.get("run_in_background") or shell_background(cmd):
                c["background_refresh"] = "detached_shell" if shell_background(cmd) else True
        join = shell_join(cmd)
        if join:
            c.update(join)
        c["desc"] = "$ " + re.sub(r"\s+", " ", cmd)[:80]
    elif tool == "taskoutput":
        c["desc"] = tool
        if inp.get("block", True) and isinstance(inp.get("task_id"), str):
            c["wait_job"] = inp["task_id"]
    else:
        c["desc"] = tool
    return c


def finish_call(c: dict, out: str, ok: bool) -> None:
    """Keep output facts, including explicit worktree fields on note reads and exact background job links."""
    out = out or ""
    try:
        c["out_len"] = len(out.encode())
    except UnicodeEncodeError:
        c["out_len"] = len(out.encode("utf-8", "surrogatepass"))
    c["ok"] = bool(ok)
    tool, verb = c["tool"], c.get("verb", "")
    if tool in SHELL and re.search(r"\bbackground\b", out, re.I):
        path = re.search(r"(/[^\s<>\"']+/tasks/[A-Za-z0-9_-]+\.output)\b", out)
        if path:
            c["background_output"] = path[1]
    # A wrapper's task output can name the detached daemon job that outlives its poller's own timeout.
    # The task filename/TaskOutput identity is the link; its read timestamp is never a finish clock.
    jobs = set(re.findall(r"\bcarto-refresh-[A-Za-z0-9_-]+", out))
    if tool in SHELL and c.get("refresh_work") == "pure" and len(jobs) == 1 and re.search(r"\blaunched\s+carto-refresh-", out):
        c["refresh_wrapper_job"] = next(iter(jobs))
        if "still running detached" in out:
            c["refresh_detached"] = True
    paths = [c.get("path", "")] if tool in FILE_READ else []
    if tool in SHELL:
        for words in shell_commands(c.get("cmd", ""))[0]:
            if words[0].rsplit("/", 1)[-1] in ("cat", "tail", "head"):
                paths += words[1:]
    tasks = {m[1] for path in paths if (m := re.search(r"/tasks/([A-Za-z0-9_-]+)\.output$", path))}
    if c.get("wait_job"):
        tasks.add(c["wait_job"])
    if len(jobs) == len(tasks) == 1:
        c["refresh_link"] = {"task": next(iter(tasks)), "job": next(iter(jobs))}
    if tool == "wf.beacon" and verb == "map.refresh" or tool == "wf.system" and verb == "job.status" and c.get("refresh_poll"):
        receipt = refresh_receipt(_json_head(out))
        if receipt:
            c["refresh_receipt"] = receipt
            c["refresh_work"] = "pure"
    if tool in FILE_READ or tool in SHELL:
        text = out.strip()
        if not text or re.fullmatch(r"(?:No (?:files|matches)(?: found)?[.!]?|Found 0 (?:files|matches)|\(no output\))", text, re.I):
            c["read_result"] = "empty"
        elif tool in FILE_LIST or re.search(r"^Read directory\b|<type>directory</type>", text):
            c["read_result"] = "listing"
        elif tool in ("read", "view") and re.search(r"^Read file\b|<type>file</type>", text):
            c["read_result"] = "content"
        elif tool == "grep":
            # A native Claude Grep result can be names or counts. OpenCode's grep returns numbered matching lines.
            if c.get("mode") in ("files_with_matches", "count") or re.match(r"Found \d+ files?\b", text):
                c["read_result"] = "listing"
            else:
                c["read_result"] = "content"
        if tool in SHELL:
            # git grep REV -- . / recursive grep have no source filename in argv. Keep ONLY the paths of observed
            # numbered code hits / diff headers, not the output text. Reader/mode checks still happen in shell_kind.
            paths = re.findall(r"(?m)^(?:[^:\n ]+:)?([^:\n]+\.\w+):\d+[:-]", out)
            paths += [b for _a, b in re.findall(r"(?m)^diff --git a/(.+?) b/(.+)$", out)]
            kinds = _repo_path_kinds()
            paths = sorted({p for p in paths if kinds["is_source"](p) or kinds["is_doc"](p)})
            if paths:
                c["shown_paths"] = paths
    if tool == "wf.node" and verb == "read" and out.startswith("[name:"):
        # a read from the note's head: '[name: not editable] [ap:X] TITLE …' (a windowed read starts mid-note)
        c["head"] = out[:300]
        m = JOB_ROOT_RX.search(out[:1500])
        if m:
            c["job"] = norm_handle(next(g for g in m.groups() if g))
        m = SESSION_ROLE_RX.search(out[:2500])
        if m:
            c["srole"] = m.group(1).strip()
    if ok and ((tool == "wf.node" and verb == "read") or (tool == "wf.anchor" and verb == "point.read")):
        roots = sorted({next(x for x in m.groups() if x) for m in WORKTREE_FIELD_RX.finditer(out)})
        if roots:
            c["worktrees"] = roots  # analysis uses these only from the session's own socket
    if tool.startswith("wf.") and verb in WF_MUT_VERBS:
        d = _json_head(out) if out[:1] == "{" else {}
        det = d.get("detail") if isinstance(d.get("detail"), dict) else {}
        if verb == "point.capture":
            ids = [norm_handle(x) for x in (det.get("ap_id"), det.get("uuid")) if x]
            ids += [norm_handle(x) for x in (det.get("root_node_ids") or [])[:1] if isinstance(x, str)]
            if ids:
                c["created"] = sorted(set(ids))
        if isinstance(det.get("name"), str):
            c["dname"] = "] " + det["name"][:200] if not det["name"].startswith("[") else det["name"][:200]
    if tool in SHELL and re.search(r"oc_seat\.sh|oc\.sh\s+seat", c.get("cmd", "")):
        ids = SID_RX.findall(c.get("cmd", "") + "\n" + out[:4000])
        if ids:
            c["sids"] = sorted(set(ids))


def tool_output(state: dict) -> str:
    """OpenCode's stored tool output text (the same reading as oc_search)."""
    out = "".join(x.get("text", "") for x in state.get("content") or [] if isinstance(x, dict))
    return out or str((state.get("metadata") or {}).get("output") or "")


# ---------------------------------------------------------------------------------------------- loading: OpenCode


def oc_step(pos: int, mid: str, mtype: str, created: int, data: dict) -> dict:
    """Compact stream clocks, tool results and shell exits, background launches and receipts, not bodies."""
    if mtype != "assistant":
        text = data.get("text") if isinstance(data.get("text"), str) else ""
        rec = {"i": pos, "id": mid, "k": mtype, "t": created or 0, "text": text[:2000]}
        meta = data.get("metadata") or {}
        if mtype == "synthetic" and meta.get("source") == "shell" and meta.get("shellID"):
            rec["wake"] = {k: meta.get(k) for k in ("shellID", "state", "exit")}
            if meta.get("timeout"):
                rec["wake"]["timeout"] = True
        return rec
    tk = data.get("tokens") or {}
    cache = tk.get("cache") or {}
    calls = []
    for part in data.get("content") or []:
        if not isinstance(part, dict) or part.get("type") != "tool":
            continue
        st = part.get("state") or {}
        c = compact_call(part.get("name"), st.get("input"))
        meta = st.get("metadata") or {}
        if c["tool"] in SHELL and isinstance(meta.get("exit"), int) and meta["exit"] != 0:
            # Some grep/diff commands deliberately use nonzero to mean no matches or differences.
            # Keep that separate from the general tool-result status.
            c["shell_exit"] = meta["exit"]
        finish_call(c, tool_output(st), not st.get("error") and st.get("status") not in ("pending", "running", "error"))
        job = meta.get("shellID")
        if c["tool"] in SHELL and job:
            c["background_job"] = job
        calls.append(c)
    clock = {**(data.get("time") or {}),
             "parts": [{"type": p.get("type"), **(p.get("time") or {})}
                       for p in data.get("content") or [] if isinstance(p, dict)
                       and p.get("type") in ("reasoning", "tool", "text")]}
    for part, call in zip((p for p in clock["parts"] if p["type"] == "tool"), calls):
        part.update(part_facts(call))
    return {"i": pos, "id": mid, "k": "assistant", "t": created or 0,
            "occ": (tk.get("input") or 0) + (cache.get("read") or 0) + (cache.get("write") or 0),
            "calls": calls, "clock": clock}


PART_KEYS = ("refresh_work", "refresh_poll", "refresh_receipt", "refresh_link", "refresh_launch", "refresh_wrapper_job",
             "refresh_detached", "background_refresh", "background_output", "wait_job", "wait_kind")


def part_facts(call: dict) -> dict:
    """What a step clock's tool part carries from its compact call (helper waits, tests, refreshes, background jobs):
    the facts phase_step and background_work read, the same for every backend that builds OpenCode-shaped clocks."""
    out = {key: call[key] for key in ("helper_wait", "background_job", "test_work", "background_test") if call.get(key)}
    out.update({key: call[key] for key in PART_KEYS if key in call})
    return out


# ---------------------------------------------------------------------------------------------- loading: engine decoders


def stamp_ms(stamp) -> int:
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        return int(stamp * 1000) if abs(stamp) < 1e11 else int(stamp)
    if not isinstance(stamp, str):
        return 0
    try:
        return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return 0


def result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return ""


AGY_TOOLS = {"run_command": "bash", "read_file": "read", "view_file": "read", "write_file": "write",
             "edit_file": "edit", "list_dir": "list", "grep_search": "grep", "find_by_name": "glob"}
AGY_RESULT_DATA = "BEGIN TOOL RESULT DATA"
AGY_EXIT_RX = re.compile(r"Command exited with code (-?\d+)")
AGY_PHASE_FLAGS = {
    "agy_model_unsplit": "Antigravity transcript rows carry creation timestamps without split wait/thinking/writing clocks: model time stays in other",
    "agy_usage_unavailable": "Antigravity planner rows lacked integer token usage: context growth stays unknown",
}
AGY_PHASE_NOTE = ("Antigravity: steps are decoded from transcript_full.jsonl via agy_records; "
                  "model wait, thinking, writing and missing completion clocks are never guessed.")


def agy_call(tool_call: dict) -> tuple[str, dict]:
    """Normalize a native Antigravity tool call (name, args) into compact_call shape."""
    name = str(tool_call.get("name") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    args = {k: v for k, v in args.items() if k != "toolSummary"}
    if name == "call_mcp_tool":
        inner = args.get("Arguments")
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except ValueError:
                inner = {}
        name = f"mcp__{args.get('ServerName') or '?'}__{args.get('ToolName') or '?'}"
        args = inner if isinstance(inner, dict) else {}
    else:
        m = re.match(r"mcp_(workflowy|context)_(.+)$", name)
        if m:
            name = f"mcp__{m.group(1)}__{m.group(2)}"
    mapped = AGY_TOOLS.get(name)
    if mapped == "bash":
        return mapped, {"command": str(args.get("CommandLine") or ""), "cwd": args.get("Cwd")}
    if mapped:
        return mapped, {"file_path": str(args.get("Path") or args.get("AbsolutePath") or args.get("DirectoryPath") or "")}
    return name, args


def _opencode_messages_to_steps(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for pos, msg in enumerate(messages):
        clock = msg.get("time") if isinstance(msg.get("time"), dict) else {}
        created = clock.get("created") or 0
        steps.append(oc_step(pos, str(msg.get("id") or pos), str(msg.get("type") or ""), int(created), msg))
    return steps


def _claude_items_to_steps(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project claude_records.read_conversation items into compact telemetry steps."""
    steps: list[dict[str, Any]] = []
    for item in items:
        kind = item.get("kind")
        at = stamp_ms(item.get("timestamp"))
        item_id = str(item.get("id") or len(steps))
        if kind == "assistant":
            calls = []
            for tc in item.get("tool_calls") or ():
                if not isinstance(tc, dict):
                    continue
                call = compact_call(tc.get("name"), tc.get("input"))
                if tc.get("status") in ("completed", "error"):
                    finish_call(call, str(tc.get("result") or ""), not tc.get("is_error"))
                else:
                    call.update(out_len=0, ok=call["tool"] not in FILE_EDIT and call["tool"] not in SHELL)
                calls.append(call)
            usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}
            occ = sum(
                v
                for v in (
                    usage.get("input_tokens"),
                    usage.get("cache_read_input_tokens"),
                    usage.get("cache_creation_input_tokens"),
                )
                if isinstance(v, int) and not isinstance(v, bool)
            )
            steps.append({"i": len(steps), "id": item_id, "k": "assistant", "t": at, "occ": occ, "calls": calls})
        elif kind in ("user", "task-notification", "synthetic"):
            step_kind = "synthetic" if kind in ("task-notification", "synthetic") else "user"
            text = str(item.get("text") or "")
            steps.append({"i": len(steps), "id": item_id, "k": step_kind, "t": at, "text": text[:2000]})
    return steps


def _agy_rows_to_steps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project agy_records.read_conversation rows into compact telemetry steps."""
    generic_by_call_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        if (row.get("native_type"), row.get("native_source")) == ("GENERIC", "MODEL"):
            bodies = row.get("_tool_bodies") or ()
            calls = row.get("calls") or ()
            for idx, gcall in enumerate(calls):
                if not isinstance(gcall, dict):
                    continue
                cid = gcall.get("nativeCallId")
                if not isinstance(cid, str) or not cid:
                    continue
                body = bodies[idx] if idx < len(bodies) and isinstance(bodies[idx], dict) else {}
                generic_by_call_id[cid] = {"call": gcall, "body": body}

    steps: list[dict[str, Any]] = []
    checkpoints = 0
    for row in rows:
        ntype = row.get("native_type")
        nsource = row.get("native_source")
        at = row.get("created_at_ms") or 0
        row_id = str(row.get("uuid") or row.get("step_index") or len(steps))
        if ntype == "CHECKPOINT":
            checkpoints += 1
            continue
        if row.get("kind") == "user" and not row.get("result_frame"):
            text = str(row.get("text") or "")
            if text and not text.startswith(AGY_RESULT_DATA):
                steps.append({"i": len(steps), "id": row_id, "k": "user", "t": at, "text": text[:2000]})
            continue
        if (ntype, nsource) == ("PLANNER_RESPONSE", "MODEL"):
            usage = row.get("usage") if isinstance(row.get("usage"), dict) else None
            occ = None
            if (
                usage is not None
                and type(usage.get("input_tokens")) is int
                and type(usage.get("cache_read_tokens")) is int
            ):
                occ = usage["input_tokens"] + usage["cache_read_tokens"]
            calls = []
            parts = []
            for tc in row.get("tool_calls") or ():
                if not isinstance(tc, dict):
                    continue
                name, inp = agy_call(tc)
                call = compact_call(name, inp)
                matched = generic_by_call_id.get(str(tc.get("id") or ""))
                if matched is not None:
                    gcall = matched["call"]
                    body = matched["body"]
                    out_text = str(body.get("output") or gcall.get("outputPreview") or "")
                    exit_code = AGY_EXIT_RX.search(out_text[:2000]) if call["tool"] in SHELL else None
                    if exit_code:
                        code_num = int(exit_code.group(1))
                        if code_num != 0:
                            call["shell_exit"] = code_num
                    finish_call(call, out_text, not gcall.get("isError"))
                    out_bytes = gcall.get("outputBytes")
                    if type(out_bytes) is int and out_bytes > (call.get("out_len") or 0):
                        call["out_len"] = out_bytes
                else:
                    call.update(out_len=0, ok=call["tool"] not in FILE_EDIT and call["tool"] not in SHELL)
                calls.append(call)
                part = {"type": "tool", "ran": at, "completed": None}
                part.update(part_facts(call))
                parts.append(part)
            clock: dict[str, Any] = {
                "backend": "antigravity",
                "created": at or None,
                "completed": None,
                "checkpoints": checkpoints,
                "parts": parts,
            }
            if occ is None:
                clock["flags"] = ["agy_usage_unavailable"]
            steps.append(
                {
                    "i": len(steps),
                    "id": row_id,
                    "k": "assistant",
                    "t": at,
                    "occ": occ,
                    "calls": calls,
                    "clock": clock,
                }
            )
    return steps


# ---------------------------------------------------------------------------------------------- Room inventory

_ROW_CODE_ROLES = {
    "IMPL": "IMPLEMENTER",
    "CONDUCTOR": "CONDUCTOR",
    "MANAGER": "MANAGER",
    "HELPER": "HELPER",
    "PROMPT_AUTHOR": "PROMPT AUTHOR",
    "SPEC_AUTHOR": "SPEC AUTHOR",
    "AUDITOR": "AUDITOR",
    "ADJUDICATOR": "ADJUDICATOR",
    "RECON": "RECON",
    "OPTIMIZER": "WALL-CLOCK OPTIMIZER",
}


def normalize_role(value: str | None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    cleaned = value.strip()
    if cleaned.lower() in ("not recorded", "not known", "unknown"):
        return None
    return cleaned.upper().replace("_", " ").replace("-", " ")


def _row_code_to_role(row_code: str | None) -> str | None:
    if not isinstance(row_code, str) or not row_code.strip():
        return None
    head = row_code.strip().split(".", 1)[0].upper()
    return _ROW_CODE_ROLES.get(head)


def session_is_live(s: dict[str, Any]) -> bool:
    """Keep recorded running state distinct from the native process and turn observations."""
    if s.get("live_state") != "running" or s.get("purge_state") == "purged":
        return False
    proc = s.get("process")
    if proc == "gone":
        return False
    if proc == "alive":
        return True
    if s.get("turn") == "running" or s.get("shows") == "running":
        return True
    return False


def _open_room():
    from engine.room import Room

    return Room.open()


def _close_room(room: Any) -> None:
    if room is None:
        return
    if hasattr(room, "close"):
        room.close()
    elif hasattr(room, "store") and hasattr(room.store, "close"):
        room.store.close()


def _room_error(resp: Any, op: str) -> RuntimeError:
    if isinstance(resp, dict):
        err = resp.get("error")
        if isinstance(err, dict):
            return RuntimeError(f"{op}: {err.get('code')}: {err.get('message')}")
        return RuntimeError(f"{op}: {err or resp}")
    return RuntimeError(f"{op}: unexpected reply {resp!r}")


def _unwrap_room_items(resp: Any, op: str) -> list[dict[str, Any]]:
    if not isinstance(resp, dict):
        raise RuntimeError(f"{op}: unexpected reply {resp!r}")
    if not resp.get("ok"):
        raise _room_error(resp, op)
    items = resp["items"]
    if not isinstance(items, list):
        raise RuntimeError(f"{op}: malformed items {type(items).__name__}")
    return list(items)


def _unwrap_room_page(resp: Any, op: str) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not isinstance(resp, dict):
        raise RuntimeError(f"{op}: unexpected reply {resp!r}")
    if not resp.get("ok"):
        raise _room_error(resp, op)
    items = resp["items"]
    if not isinstance(items, list):
        raise RuntimeError(f"{op}: malformed items {type(items).__name__}")
    has_more = resp["has_more"]
    next_cursor = resp["next_cursor"]
    return list(items), bool(has_more), next_cursor


# @beacon[
#   id=oc-telemetry@Inventory,
#   slice_labels=opc-basic,opc-room-api,opc-usage-store,
#   kind=ast,
#   comment=Stateless Room-only session inventory for oc_telemetry and usage_db_phases: reads sessions, programs, program_kind, and messages solely via Room with zero legacy DBs, metadata sidecars, or prefix guessing.,
# ]
class Inventory:
    """First-class Room-backed session inventory across Claude, OpenCode, and Antigravity."""

    def __init__(self, room=None, *, request=None):
        self._owns_room = room is None
        self.room = _open_room() if room is None else room
        self.request = request
        self.unread: set[str] = set()

    def close(self) -> None:
        if self._owns_room and self.room is not None:
            _close_room(self.room)
            self.room = None

    def __enter__(self) -> "Inventory":
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.close()

    def _session_row(self, data: dict[str, Any], *, program_kind: str | None = None) -> dict[str, Any]:
        sid = data["id"]
        engine = data.get("engine")
        started_at = data.get("started_at")
        stopped_at = data.get("stopped_at")
        created_ms = int(float(started_at) * 1000) if isinstance(started_at, (int, float)) else 0
        updated_ms = int(float(stopped_at) * 1000) if isinstance(stopped_at, (int, float)) else created_ms
        role = data.get("role")
        prog = data.get("program")
        resolved_kind = program_kind if program_kind is not None else data.get("program_kind")
        if resolved_kind is None and prog:
            resolved_kind = self.program_kind(prog)
        return {
            "sid": sid,
            "id": sid,
            "engine": engine,
            "backend": engine,
            "title": data.get("label") or sid,
            "agent": data.get("agent") or "",
            "model": data.get("model") or data.get("requested_model") or "",
            "requested_model": data.get("requested_model") or "",
            "program": prog,
            "program_kind": resolved_kind or "not recorded",
            "socket": data.get("socket"),
            "role": role,
            "seat_role": role,
            "row": data.get("row"),
            "parent": data.get("parent"),
            "created": created_ms,
            "updated": updated_ms,
            "cwd": "",
            "transcript_path": data.get("transcript_path"),
            "engine_session_id": data.get("engine_session_id"),
            "run_dir": data.get("run_dir"),
            "live_state": data.get("live_state"),
            "last_activity_at": data.get("last_activity_at"),
            "stop_kind": data.get("stop_kind"),
            "stop_note": data.get("stop_note"),
            "purge_state": data.get("purge_state"),
            "process": data.get("process"),
            "shows": data.get("shows"),
            "turn": data.get("turn"),
            "live": session_is_live(data),
        }

    def program_kind(self, prog: str) -> str:
        """Read programs.kind strictly via Room.program_kind; returns 'not recorded' when absent."""
        if not prog or not hasattr(self.room, "program_kind"):
            return "not recorded"
        handle = f"[ap:{prog}]" if re.fullmatch(r"[0-9A-Z]{6}", prog.strip()) else norm_handle(prog)
        resp = self.room.program_kind(handle)
        if not isinstance(resp, dict):
            raise RuntimeError(f"Room.program_kind({handle}): unexpected reply {resp!r}")
        if resp.get("ok"):
            data = resp["data"]
            if not isinstance(data, dict):
                raise RuntimeError(f"Room.program_kind({handle}): malformed data {type(data).__name__}")
            return data.get("kind") or "not recorded"
        err = resp.get("error") or {}
        if isinstance(err, dict) and err.get("code") in ("not_recorded", "no_program", "not_found"):
            return "not recorded"
        raise _room_error(resp, f"Room.program_kind({handle})")

    def programs(self) -> list[dict[str, Any]]:
        """Page all programs through Room.programs."""
        out: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            items, has_more, next_cursor = _unwrap_room_page(
                self.room.programs(include_sealed=True, limit=200, cursor=cursor),
                "Room.programs",
            )
            out.extend(items)
            if not has_more:
                break
            if not next_cursor:
                raise RuntimeError("Room.programs: has_more=True without next_cursor")
            cursor = next_cursor
        return out

    def all_sessions(self, *, since: float = 0.0, until: float | None = None) -> list[dict[str, Any]]:
        """Page sessions strictly via Room.sessions_born using Room._answer's has_more/next_cursor."""
        end_ts = float(time.time() + 86400.0) if until is None else float(until)
        out: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            items, has_more, next_cursor = _unwrap_room_page(
                self.room.sessions_born(float(since), end_ts, limit=200, cursor=cursor),
                "Room.sessions_born",
            )
            out.extend(items)
            if not has_more:
                break
            if not next_cursor:
                raise RuntimeError("Room.sessions_born: has_more=True without next_cursor")
            cursor = next_cursor
        return out

    def messages_for(self, sid: str) -> list[dict[str, Any]]:
        """Read passed and in-flight Room messages for one session via Room.messages(passed_to=sid, state=...)."""
        if not hasattr(self.room, "messages"):
            return []
        out: list[dict[str, Any]] = []
        for state in ("passed", "passing"):
            cursor: str | None = None
            while True:
                items, has_more, next_cursor = _unwrap_room_page(
                    self.room.messages(passed_to=sid, state=state, limit=200, cursor=cursor),
                    f"Room.messages(passed_to={sid}, state={state})",
                )
                out.extend(items)
                if not has_more:
                    break
                if not next_cursor:
                    raise RuntimeError(
                        f"Room.messages(passed_to={sid}, state={state}): has_more=True without next_cursor"
                    )
                cursor = next_cursor
        return out

    # @beacon[
    #   id=oc-telemetry@Inventory.get,
    #   slice_labels=opc-room-api,opc-basic,
    #   kind=ast,
    #   comment=Read one session strictly via Room.session(sid, live=live) with zero prefix guessing or fallback stores; not_found returns None and Room errors raise loudly.,
    # ]
    def get(self, sid: str, *, live: bool = True) -> dict[str, Any] | None:
        resp = self.room.session(sid, live=live)
        if not isinstance(resp, dict):
            raise RuntimeError(f"Room.session({sid}): unexpected reply {resp!r}")
        if resp.get("ok"):
            return self._session_row(resp["data"])
        err = resp.get("error") or {}
        if isinstance(err, dict) and err.get("code") == "not_found":
            return None
        raise _room_error(resp, f"Room.session({sid})")

    def resolve(self, handle: str) -> dict[str, Any]:
        h = handle.strip().strip("`'\"")
        found = self.get(h, live=True)
        if found is not None:
            return found
        if hasattr(self.room, "session_by_prefix"):
            resp = self.room.session_by_prefix(h)
            if not isinstance(resp, dict):
                raise RuntimeError(f"Room.session_by_prefix({h}): unexpected reply {resp!r}")
            if resp.get("ok"):
                sid = resp["data"]["id"]
                full = self.get(sid, live=True)
                return full if full is not None else self._session_row(resp["data"])
            err = resp.get("error") or {}
            if isinstance(err, dict) and err.get("code") in ("not_found", "ambiguous_prefix"):
                raise SystemExit(f"❌ {handle!r}: {err.get('message') or err.get('code')}")
            raise _room_error(resp, f"Room.session_by_prefix({h})")
        raise SystemExit(f"❌ {handle!r}: no session found in Room")

    # @beacon[
    #   id=oc-telemetry@Inventory.program,
    #   slice_labels=opc-basic,opc-room-api,
    #   kind=ast,
    #   comment=List a program's sessions through Room running inventory and birth windows, enriched by its recorded program kind; no legacy database or sidecar reads.,
    # ]
    def program(self, prog: str) -> list[dict[str, Any]]:
        handle = f"[ap:{prog}]" if re.fullmatch(r"[0-9A-Z]{6}", prog.strip()) else norm_handle(prog)
        pkind = self.program_kind(handle)
        by_id: dict[str, dict[str, Any]] = {}
        if hasattr(self.room, "running_sessions"):
            for item in _unwrap_room_items(
                self.room.running_sessions(program=handle, live=True),
                f"Room.running_sessions(program={handle})",
            ):
                by_id[item["id"]] = self._session_row(item, program_kind=pkind)
        if hasattr(self.room, "sessions_born"):
            for item in self.all_sessions():
                if norm_handle(item.get("program")) == handle and item["id"] not in by_id:
                    by_id[item["id"]] = self._session_row(item, program_kind=pkind)
        return sorted(by_id.values(), key=lambda s: (s["created"], s["sid"]))

    # @beacon[
    #   id=oc-telemetry@Inventory.by_socket,
    #   slice_labels=opc-basic,opc-room-api,
    #   kind=ast,
    #   comment=List socket sessions through Room running inventory and birth windows, with no sidecar or fallback scans.,
    # ]
    def by_socket(self, sockets: set[str]) -> list[dict[str, Any]]:
        wanted = {norm_handle(sock) for sock in sockets if sock}
        if not wanted:
            return []
        by_id: dict[str, dict[str, Any]] = {}
        if hasattr(self.room, "running_sessions"):
            for sock in sorted(wanted):
                if not sock.startswith("[ap:"):
                    continue
                for item in _unwrap_room_items(
                    self.room.running_sessions(socket=sock, live=True),
                    f"Room.running_sessions(socket={sock})",
                ):
                    by_id[item["id"]] = self._session_row(item)
        if hasattr(self.room, "sessions_born"):
            for item in self.all_sessions():
                if norm_handle(item.get("socket")) in wanted and item["id"] not in by_id:
                    by_id[item["id"]] = self._session_row(item)
        return sorted(by_id.values(), key=lambda s: (s["created"], s["sid"]))


# @beacon[
#   id=oc-telemetry@load_steps,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Stateless conversation loader dispatching strictly on Room engine to claude_records, agy_records, or opencode_records (zero local cache, zero legacy DBs, zero prefix guessing, refusing missing Neon engine_session_id with CopyUnavailableError).,
# ]
def load_steps(inv: Inventory, s: dict, use_cache: bool = False) -> tuple[list[dict], str]:
    """Read compact steps strictly from the session's engine decoder; never caches and never guesses engine."""
    del use_cache
    engine = s.get("engine") or s.get("backend")
    if engine == "opencode":
        conv = opencode_records.read_conversation(s["sid"], request=getattr(inv, "request", None))
        return _opencode_messages_to_steps(conv["messages"]), "read"
    if engine == "claude":
        tp = s.get("transcript_path")
        if not tp:
            raise claude_records.CopyUnavailableError(f"copy unavailable: {s['sid']} has no transcript_path")
        conv = claude_records.read_conversation(tp)
        return _claude_items_to_steps(conv["items"]), "read"
    if engine == "antigravity":
        tp = s.get("transcript_path")
        if not tp:
            raise agy_records.CopyUnavailableError(f"copy unavailable: {s['sid']} has no transcript_path")
        engine_sid = s.get("engine_session_id")
        if not isinstance(engine_sid, str) or not engine_sid.strip():
            raise agy_records.CopyUnavailableError(
                f"copy unavailable: {s['sid']} has no recorded engine_session_id"
            )
        conv = agy_records.read_conversation(
            tp,
            engine_session_id=engine_sid.strip(),
            host_session_id=s["sid"],
            retained=s.get("run_dir"),
            include_tool_bodies=True,
        )
        return _agy_rows_to_steps(conv["rows"]), "read"
    raise ValueError(f"{s.get('sid')}: unknown session engine {engine!r}")


# ---------------------------------------------------------------------------------------------- the rules
#
# Checkout evidence can put source under a scratch umbrella; it does not turn neighboring output into source.
# Checkout-local tmp paths, test receipts, caches and tool-output spills remain scratch. Docs are not source reads.

REPOS = "/mnt/e/__daniel347x/__Dan_Root/__repos/"
REPO_PATH_KINDS_PATH = Path(__file__).resolve().parent.parent / "config" / "repo_path_kinds.toml"
REPO_PATH_KIND_KEYS = ("scratch_prefixes", "test_dir_names", "test_file_suffixes", "doc_extensions",
                       "source_extensions", "code_extensions")


def _path_segments(path: str) -> list[str]:
    return [part.lower() for part in re.split(r"[/\\]", path) if part]


@functools.lru_cache(maxsize=4)
def _repo_path_kinds(path: Path | None = None) -> dict:
    """The path vocabulary from `config/repo_path_kinds.toml`, validated fail-closed (schema version 1 and every
    required key), with its matchers compiled once beside it: is_doc, is_source, is_test_path, is_code_path,
    is_scratch_path (anchored prefixes and embedded spill fragments), the shell path token regex and the ambient
    scratch roots. Never a fallback list."""
    source = Path(path) if path is not None else REPO_PATH_KINDS_PATH
    rules = tomllib.loads(source.read_text(encoding="utf-8"))
    problems = [f"{source}: schema_version is not 1"] if rules.get("schema_version") != 1 else []
    problems += [f"{source}: missing {key}" for key in REPO_PATH_KIND_KEYS if not rules.get(key)]
    if problems:
        raise ValueError("; ".join(problems))
    lowered = lambda values: tuple(str(value).lower() for value in values or ())  # noqa: E731
    doc_extensions, source_extensions = lowered(rules["doc_extensions"]), lowered(rules["source_extensions"])
    code_extensions, test_suffixes = lowered(rules["code_extensions"]), lowered(rules["test_file_suffixes"])
    doc_dirs, test_dirs = lowered(rules.get("doc_dir_names")), lowered(rules["test_dir_names"])
    test_prefixes = lowered(rules.get("test_file_prefixes"))
    test_names = set(lowered(rules.get("test_exact_names")))
    scratch_prefixes = tuple(str(prefix) for prefix in rules["scratch_prefixes"])
    scratch_substrings = tuple(str(fragment) for fragment in rules.get("scratch_substrings") or ())
    extensions = "|".join(re.escape(extension.lstrip(".")) for extension in code_extensions)
    directories = "|".join(re.escape(name) for name in test_dirs)
    shell_path_token_rx = re.compile(
        rf"[\w.~/\\-]*[\w-]\.(?:{extensions})\b|[\w.~/\\-]*(?:{directories})/[\w.~/\\-]*", re.I)

    def is_doc(p: str) -> bool:
        return p.lower().endswith(doc_extensions) or any(part in doc_dirs for part in _path_segments(p))

    def is_source(p: str) -> bool:
        return p.lower().endswith(source_extensions)

    def is_code_path(p: str) -> bool:
        return p.lower().endswith(code_extensions)

    def is_test_path(p: str) -> bool:
        parts = _path_segments(p)
        if any(part in test_dirs for part in parts):
            return True
        name = parts[-1] if parts else ""
        return (name in test_names
                or (name.endswith(".py") and any(name.startswith(prefix) for prefix in test_prefixes))
                or any(name.endswith(suffix) for suffix in test_suffixes))

    def is_scratch_path(p: str) -> bool:
        # Embedded spills are scratch; an oc-scratch checkout is not an embedded spill fragment.
        return (any(p.startswith(prefix) for prefix in scratch_prefixes)
                or any(fragment in p for fragment in scratch_substrings))

    ambient = tuple(str(root) for root in rules.get("ambient_scratch_roots") or ())
    return {"is_doc": is_doc, "is_source": is_source, "is_test_path": is_test_path,
            "is_code_path": is_code_path, "is_scratch_path": is_scratch_path,
            "shell_path_token_rx": shell_path_token_rx,
            "ambient_scratch_roots": ambient + (REPOS + "oc-scratch", REPOS + "quick-worker")}


AMBIENT_SCRATCH = _repo_path_kinds()["ambient_scratch_roots"]
NON_CHECKOUT_RX = re.compile(r"^(/home/[^/]+/(?:\.local/share/opencode/tool-output|\.cache)|/root)(?:/|$)"
                             r"|/tests/\.runs(?:/|$)|\.last_run\.json$|/\.pytest_cache(?:/|$)|/__pycache__(?:/|$)")
CHECKOUT_TMP_RX = re.compile(r"/tmp(?:/|$)|/tmp_")
WORKTREE_ROOT_RX = re.compile(
    rf"^(?:(?:/home/[^/]+/|{re.escape(REPOS)})oc-worktrees/[^/]+|/mnt/c/tmp/(?:[^/]+/)*?wt)(?=/|$)"
)


def job_path(path: str, cwd: str = "") -> str:
    """Normalize a literal WSL/Windows path, using recorded cwd, never the classifier's cwd."""
    p = (path or "").replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", p):
        p = "/mnt/" + p[0].lower() + p[2:]
    if p.startswith("~/"):
        p = Path.home().as_posix() + p[1:]
    elif p.startswith(("$", "~")):
        return ""  # no environment or shell expansion
    if p and cwd and not p.startswith("/"):
        p = posixpath.join(cwd, p)
    return posixpath.normpath(p) if p else ""


def inside_path(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


class CheckoutPaths:
    """Nearest witnessed or on-disk Git root; memoize ancestor stats only for this analysis."""

    def __init__(self, witnessed=()):
        self.witnessed = frozenset(witnessed)
        self.roots: dict[str, str] = {}

    def root(self, path: str) -> str:
        pending = []
        for folder in (path, *map(str, PurePosixPath(path).parents)):
            if folder in self.roots:
                root = self.roots[folder]
                break
            if folder == "/":
                root = ""
                break
            if folder in self.witnessed:
                root = folder
                break
            pending.append(folder)
            try:
                mode = os.stat(folder + "/.git").st_mode
            except (OSError, ValueError):
                continue
            if stat.S_ISREG(mode) or stat.S_ISDIR(mode):
                root = folder
                break
        else:
            root = ""
        self.roots.update(dict.fromkeys(pending, root))
        return root


# @beacon[
#   id=oc-telemetry@path_kind,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Classifies a path as repo-src, repo-doc, scratch, or other against checkouts, reading the doc/source vocabulary from config/repo_path_kinds.toml through the one cached loader (a root-level tmp path stays scratch, a checkout's docs are not source reads).,
# ]
def path_kind(path: str, checkouts: CheckoutPaths | None = None) -> str:
    """repo-src | repo-doc | scratch | other, including Git checkouts outside the primary repository prefix."""
    p = job_path(path)
    if not p.startswith("/"):
        return "other"
    if NON_CHECKOUT_RX.search(p) or inside_path(p, REPOS + "quick-worker"):
        return "scratch"
    ambient_scratch = any(inside_path(p, root) for root in AMBIENT_SCRATCH)
    if m := WORKTREE_ROOT_RX.match(p):
        root = m[0]
    elif p.startswith(REPOS) and not ambient_scratch:
        root = REPOS + p[len(REPOS):].split("/", 1)[0]
    else:
        root = (checkouts if checkouts is not None else CheckoutPaths()).root(p)
    if root:
        relative = p[len(root):]
        if CHECKOUT_TMP_RX.search(relative):
            return "scratch"
        return "repo-doc" if _repo_path_kinds()["is_doc"](relative) else "repo-src"
    return "scratch" if ambient_scratch or "/tmp/" in p else "other"


# Shell commands remain heuristic, always flagged at B1. Write parsing blanks quotes/heredocs so awk comparisons
# aren't redirects. Read parsing keeps quoted file arguments and inspects Python -c/heredoc bodies without running
# them: paths must feed a file-content read and that content must reach print/stdout (not just a count/hash/listing).
SH_WRITE_RX = re.compile(r"(?:^|[;&|(]\s*)(?:perl\s+-pi|git\s+(?:apply|checkout\s+--|restore|am)\b|patch\s+-p)"
                         r"|\bwrite_text\(|\.write\(|open\([^)]*['\"][wa]b?\+?['\"]")
SH_REDIRECT_RX = re.compile(r"(?<![0-9&])>>?\s*([^\s;&|<>]+)")
SH_COPY_RX = re.compile(r"(?:^|[;&|]\s*)(?:cp|mv|install|rsync)\s+(?:-\S+\s+)*\S+\s+(\S+)")
SH_TEE_RX = re.compile(r"\btee\s+(?:-a\s+)?(\S+)")
SH_TEST_RX = re.compile(r"run_tests\.py|pytest|py_compile|npm\s+(?:run\s+)?test|node\s+--test|build_agent_kit\.py\s+--check")
SH_DELEGATE_RX = re.compile(r"oc_seat\.sh|oc\.sh\s+seat")
SH_PROBE_RX = re.compile(r"^\s*(?:cd\s+\S+\s*&&\s*)?(?:pwd|git\s+(?:status|rev-parse|branch|log|ls-remote|remote)|ls)\b")
SH_GIT_COMMIT_RX = re.compile(r"\bgit\s+(?:add|commit)\b")
PYTHON_RX = re.compile(r"(?:.*/)?python(?:3(?:\.\d+)?)?(?:\.exe)?$")
HEREDOC_RX = re.compile(r"(?m)^([^\n]*?)<<-?\s*(['\"]?)(\w+)\2([^\n]*)\n(.*?)^\t*\3[ \t]*$", re.S)


def shell_argv(words: list[str]) -> list[str]:
    """Unwrap timeout/env/command prefixes, without interpreting assignments or executing anything."""
    words = words[:]
    while words:
        name = words[0].rsplit("/", 1)[-1]
        if name == "timeout":
            words.pop(0)
            while words and words[0].startswith("-"):
                option = words.pop(0)
                if option in ("-k", "--kill-after", "-s", "--signal") and words:
                    words.pop(0)
            if words:
                words.pop(0)  # duration
        elif name == "env":
            words.pop(0)
            while words and (words[0].startswith("-") or "=" in words[0]):
                option = words.pop(0)
                if option in ("-u", "--unset", "-C", "--chdir") and words:
                    words.pop(0)
        elif name == "command":
            words.pop(0)
        else:
            break
    return words


def shell_commands(cmd: str, include_summaries: bool = False) -> tuple[list[list[str]], list[str]]:
    """Executed argv and inline Python bodies, never eval; source-read mode omits summary-only pipelines."""
    scripts = []
    bodies = {}
    summaries = {"cmp", "wc", "stat", "ls", "sha256sum", "md5sum"}

    def heredoc(m):
        marker = f"__OC_HEREDOC_{len(bodies)}__"
        bodies[marker] = m[5]
        return m[1] + " " + marker + m[4]  # retain the header's pipe/redirect; its body is not shell argv

    bare = HEREDOC_RX.sub(heredoc, cmd)
    try:
        lex = shlex.shlex(bare, posix=True, punctuation_chars=";&|()\n")
        lex.whitespace = " \t\r"
        lex.whitespace_split = True
        commands, pipeline, words = [], [], []
        hidden = 0

        def flush():
            if words:
                pipeline.append(words[:])
                words.clear()
            # A source stream consumed by a checksum/comparison/count never reaches the model as source.
            consumer = shell_argv(pipeline[-1]) if pipeline else []
            if consumer and (include_summaries or consumer[0].rsplit("/", 1)[-1] not in summaries):
                commands.extend(pipeline)
            pipeline.clear()

        for word in lex:
            if hidden:
                hidden += word.count("(") - word.count(")") if all(ch in "()" for ch in word) else 0
                continue
            consumer = shell_argv(words) if word == "(" else []
            if consumer and consumer[0].rsplit("/", 1)[-1] in summaries:
                hidden = 1  # cmp <(git diff ...) exposes comparison results, not the nested diff
                continue
            if word and all(ch in ";&|()\n" for ch in word):
                if word == "|":
                    if words:
                        pipeline.append(words[:])
                        words.clear()
                else:
                    flush()
            else:
                words.append(word)
        flush()
    except ValueError:
        return [], scripts
    commands = [shell_argv(w) for w in commands]
    commands = [w for w in commands if w]
    for words in commands:
        if PYTHON_RX.fullmatch(words[0]):
            scripts.extend(bodies[w] for w in words if w in bodies)
            if "-c" in words:
                n = words.index("-c")
                if n + 1 < len(words):
                    scripts.append(words[n + 1])
    return commands, scripts


def cd_target(words: list[str], cwd: str) -> str:
    args = words[2:] if words[:2] == ["cd", "--"] else words[1:]
    return job_path(args[0], cwd) if words[0] == "cd" and len(args) == 1 and args[0] != "-" else ""


def git_directory(args: list[str], cwd: str) -> tuple[list[str], str]:
    """Git's literal -C is relative to the shell cwd, or to the previous -C."""
    while args[:1] == ["-C"] and len(args) > 1:
        cwd, args = job_path(args[1], cwd), args[2:]
    return args, cwd


def worktree_add_path(args: list[str]) -> str:
    """The worktree add destination, not a branch name, option value or starting ref."""
    options = iter(args)
    for arg in options:
        if arg in ("-b", "-B", "--reason"):
            next(options, None)
        elif arg == "--":
            return next(options, "")
        elif not arg.startswith("-"):
            return arg
    return ""


def session_checkouts(steps: list[dict], socket: str, cwd: str) -> CheckoutPaths:
    """Recover roots from the own socket or recorded Git commands, even after the checkout is removed."""
    roots = set()

    def remember(path):
        if path and path.startswith("/") and path != "/" and path not in AMBIENT_SCRATCH:
            roots.add(path)

    for step in steps:
        for call in step.get("calls", ()):
            if socket and call.get("ok") and (call.get("h") or {}).get("node_handle") == socket:
                for path in call.get("worktrees", ()):
                    remember(job_path(path))  # a named root must be absolute
            cmd = call.get("cmd", "")
            if call["tool"] not in SHELL or not call.get("ok") or call.get("shell_exit") or "git" not in cmd:
                continue
            pwd = job_path(call.get("wd", ""), cwd) or cwd
            commands, _ = shell_commands(cmd)
            # For Git-use evidence, don't infer success from a sequence that can mask a failed probe.
            simple = not re.search(r"[|;&\n]", cmd.replace("&&", "").strip()) and all(
                w[0].rsplit("/", 1)[-1] in ("cd", "git", "pwd") for w in commands)
            for words in commands:
                if words[0] == "cd":
                    pwd = cd_target(words, pwd)
                elif words[0].rsplit("/", 1)[-1] == "git":
                    args, folder = git_directory(words[1:], pwd)
                    if args[:2] == ["worktree", "add"] and not {"--help", "-h"} & set(args[2:]):
                        remember(job_path(worktree_add_path(args[2:]), folder))
                    elif simple and (args[:1] == ["status"] or args[:2] == ["worktree", "list"]
                                     or (args[:1] == ["rev-parse"] and
                                         ("--show-toplevel" in args or "HEAD" in args))):
                        remember(folder)
    return CheckoutPaths(roots)


# @beacon[
#   id=oc-telemetry@python_source_read,
#   slice_labels=opc-basic,opc-history,opc-usage-store,
#   kind=ast,
#   comment=Trace printed Python source reads without executing commands. Keep literal path alternatives only where a caller can use them as paths; output and opaque calls propagate source provenance without expanding unrelated SQL or diagnostic strings.,
# ]
def python_source_read(script: str, resolve, kind_of=path_kind) -> tuple[str, str]:
    """Conservative literal/data-flow trace for printed Python file windows (Path.read_text, open().read/readlines).

    Values carry literal path candidates separately from source text. Loops/containers, line slices, joins and f-strings
    preserve text; len/hash/AST summaries don't become source. Unsupported output transforms or dynamic read paths
    produce an uncertain candidate, not a guessed B1. Dynamic conditional output is uncertain too; literal false
    branches don't expose source. Literal alternatives are evaluated only where
    they can supply a path, not inside arbitrary output or opaque call arguments.
    This is deliberately not a Python interpreter.
    """
    if not re.search(r"\.(?:read_text|read|readlines)\s*\(", script) or not re.search(r"\bprint\s*\(|stdout|stderr", script):
        return "", ""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)   # the parsed script's own escapes: not ours to print
            tree = ast.parse(script)
    except (SyntaxError, ValueError, RecursionError):
        if re.search(r"read_text\(|\.read(?:lines)?\(", script) and re.search(r"print\(|stdout", script):
            return "src-read-unknown", "unparsed Python file read/output"
        return "", ""
    env = {}
    shown = set()
    conditional = 0
    empty = (set(), set())

    def merge(values):
        vals = list(values)
        return (set().union(*(v[0] for v in vals)), set().union(*(v[1] for v in vals))) if vals else empty

    def bind(target, value):
        if conditional:
            value = set(), ({"?"} if value[1] else set())
        for name in ast.walk(target):
            if isinstance(name, ast.Name):
                env[name.id] = value

    def value(node, literals=True):
        if isinstance(node, ast.Constant):
            return ({node.value}, set()) if literals and isinstance(node.value, str) else empty
        if isinstance(node, ast.Name):
            paths, sources = env.get(node.id, empty)
            return (paths if literals else set()), sources
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
            left, right = value(node.left, literals), value(node.right, literals)
            if left[1] or right[1]:
                return set(), left[1] | right[1]  # source-derived text isn't a literal filename
            literals = {(a.rstrip("/") + "/" + b.lstrip("/")) if isinstance(node.op, ast.Div) else a + b
                        for a in left[0] for b in right[0]}
            return literals, left[1] | right[1]
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for gen in node.generators:
                bind(gen.target, value(gen.iter))
            return value(node.value if isinstance(node, ast.DictComp) else node.elt, literals)
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            passthrough = name in ("splitlines", "split", "join", "strip", "rstrip", "lstrip", "items", "keys", "values",
                                   "enumerate", "list", "tuple", "sorted", "str", "format")
            paths = literals and (passthrough or name in ("Path", "open"))
            receiver = value(node.func.value, paths or name in ("read_text", "read", "readlines")) \
                if isinstance(node.func, ast.Attribute) else empty
            args = merge(value(a, paths) for a in node.args)
            if name in ("Path", "open"):
                return args[0], set()
            if name == "cwd" and isinstance(node.func, ast.Attribute) and ast.unparse(node.func.value) == "Path":
                return {resolve(".")}, set()
            if name in ("read_text", "read", "readlines"):
                paths = receiver[0]
                src = {resolved for p in paths if _repo_path_kinds()["is_source"](p)
                       and kind_of(resolved := resolve(p)) == "repo-src"}
                return set(), src or ({"?"} if not paths else set())
            if name in ("len", "hash", "sum", "any", "all", "index", "rindex", "find", "rfind", "count") or name.startswith(("sha", "md5")) \
                    or name in ("digest", "hexdigest", "stat", "exists", "parse"):
                return empty
            combined = merge((receiver, args))
            if name == "print" or (name == "write" and isinstance(node.func, ast.Attribute)
                                   and ast.unparse(node.func.value) in ("sys.stdout", "sys.stderr")):
                shown.update({"?"} if conditional and args[1] else args[1])
                return empty
            if passthrough:
                return combined
            return set(), ({"?"} if combined[1] else set())  # an unknown call's string arguments aren't its return path
        if isinstance(node, ast.Attribute):
            return empty  # .name/.suffix etc. are metadata, not file contents
        if isinstance(node, (ast.Compare, ast.BoolOp, ast.UnaryOp)):
            return empty  # booleans/comparisons of text are not that text
        return merge(value(child, literals) for child in ast.iter_child_nodes(node))

    def walk(nodes):
        nonlocal conditional
        for node in nodes:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                v = value(node.value)
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    bind(target, v)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                bind(node.target, value(node.iter))
                walk(node.body)
                walk(node.orelse)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    v = value(item.context_expr)
                    if item.optional_vars:
                        bind(item.optional_vars, v)
                walk(node.body)
            elif isinstance(node, ast.If):
                if isinstance(node.test, ast.Constant):
                    walk(node.body if node.test.value else node.orelse)
                else:
                    conditional += 1
                    walk(node.body)
                    walk(node.orelse)
                    conditional -= 1
            elif isinstance(node, ast.Expr):
                value(node.value)

    walk(tree.body)
    sources = shown - {"?"}
    if sources:
        return "src-read?", f"Python prints source {sorted(sources)[0][-60:]}"
    return ("src-read-unknown", "Python file output has a dynamic path, condition or unsupported transform") if shown else ("", "")


def shell_source_read(commands: list[list[str]], resolve, shown_paths: tuple[str, ...], kind_of=path_kind) -> tuple[str, str]:
    """Content readers with explicit source arguments or observed code-hit/diff paths; never listing/count modes."""
    uncertain = ("", "")
    for words in commands:
        if not words:
            continue
        name = words[0].rsplit("/", 1)[-1].removesuffix(".exe")
        args = words[1:]
        if name == "git":
            if args[:1] == ["-C"]:
                args, folder = git_directory(args, resolve("."))
                local_resolve = partial(job_path, cwd=folder)
            else:
                local_resolve = resolve
            if not args or args[0] not in ("show", "diff", "grep", "blame", "log"):
                continue
            name, args = args[0], args[1:]
            if name == "log" and "-p" not in args:
                continue
            if any(a.split("=", 1)[0] in ("--stat", "--shortstat", "--numstat", "--name-only", "--name-status",
                                          "--summary", "--check", "--exit-code", "--quiet", "-s") for a in args):
                continue
        else:
            local_resolve = resolve
            if name not in ("cat", "sed", "grep", "rg", "awk", "nl", "less", "head", "tail"):
                continue
        if name in ("grep", "rg") and any(a in ("--files", "--files-with-matches", "--files-without-match", "--count",
                                               "--count-matches", "--quiet") or re.fullmatch(r"-[^-]*[lLcq][^-]*", a)
                                               for a in args):
            continue
        # sed/awk/grep's program/pattern is not a filename. Quoted paths remain intact after shlex.
        candidates = [a for a in args if not a.startswith("-")]
        if name in ("sed", "awk", "grep", "rg") and candidates:
            candidates = candidates[1:]
        for arg in candidates + list(shown_paths):
            if name == "show" and ":" in arg and not re.match(r"^[A-Za-z]:[/\\]", arg):
                arg = arg.split(":", 1)[1]  # git show REV:path
            p = local_resolve(arg)
            if kind_of(p) == "repo-src" and _repo_path_kinds()["is_source"](p):
                return "src-read?", f"shell read {p[-60:]}"
        if name in ("grep", "rg") and not shown_paths and any(
                kind_of(local_resolve(p)) == "repo-src" and not _repo_path_kinds()["is_source"](p) for p in candidates):
            uncertain = "src-read-unknown", "shell content search has no observed or explicit source-file path"
    return uncertain


# @beacon[
#   id=oc-telemetry@shell_kind,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Classifies shell source reads and writes without execution, resolving literal paths in the recorded cwd or leading cd and using the same checkout rules as file tools. Listings, docs and scratch are not source reads; shell boundaries stay heuristic.,
# ]
def shell_kind(cmd: str, workdir: str, shown_paths: tuple[str, ...] = (), checkouts=None) -> tuple[str, str]:
    """(category, note) for a shell command; source reads/writes are heuristic, opaque Python output is uncertain."""
    c = cmd or ""
    if SH_DELEGATE_RX.search(c):
        return "delegate", "helper seat command"
    commands, scripts = shell_commands(c)
    cwd = job_path(workdir)
    if commands and commands[0][0] == "cd":
        cwd = cd_target(commands[0], cwd)
    resolve = partial(job_path, cwd=cwd)
    kind_of = partial(path_kind, checkouts=checkouts)
    bare = re.sub(r"<<-?\s*'?(\w+)'?\n.*?\n\1\b", " HEREDOC ", c, flags=re.S)
    quotes = {}

    def mask(match):
        key = f"__OC_QUOTE_{len(quotes)}__"
        quotes[key] = match[0][1:-1]
        return key

    bare = re.sub(r"'[^']*'|\"[^\"]*\"", mask, bare)
    targets = [resolve(quotes.get(t, t))
               for t in SH_REDIRECT_RX.findall(bare) + SH_COPY_RX.findall(bare) + SH_TEE_RX.findall(bare)]
    targets = [t for t in targets if not t.startswith("/dev/") and t not in ("&1", "&2")]
    repo_writes = [t for t in targets if kind_of(t) in ("repo-src", "repo-doc")]
    if repo_writes:
        return "src-edit?", f"shell write → {repo_writes[0][-70:]}"
    in_place = []
    for words in commands:
        if words[0].rsplit("/", 1)[-1] != "sed" or not any(
                arg.startswith(("-i", "--in-place")) for arg in words[1:]):
            continue
        args = iter(words[1:])
        script_seen = False
        for arg in args:
            if arg in ("-e", "-f", "--expression", "--file"):
                next(args, None)
                script_seen = True
            elif arg.startswith(("-e", "-f", "--expression=", "--file=")):
                script_seen = True
            elif not arg.startswith("-"):
                if script_seen:
                    in_place.append(resolve(arg))
                script_seen = True
    if any(kind_of(p) in ("repo-src", "repo-doc") for p in in_place):
        return "src-edit?", "shell in-place edit"
    if not in_place and (SH_WRITE_RX.search(bare) or re.search(r"write_text\(|open\([^)]*['\"][wa]", c)):
        # Keep opaque write heuristics, but test actual scratch paths rather than banning a checkout under tmp.
        literals = [arg for words in commands for arg in words[1:] if arg.startswith(("/", "~/"))]
        literals.extend(SHELL_PATH_LITERAL_RX.findall(c))
        if (cwd and kind_of(resolve("x.py")) == "repo-src"
                and not any(kind_of(resolve(p)) == "scratch" for p in literals)
                and not any(kind_of(p) == "scratch" for p in targets)):
            return "src-edit?", "shell write (sed -i / python write) in a repository folder"
    heredoc_cat = re.search(r"cat\s+>>?\s*(\S+)\s*<<", c)
    if heredoc_cat and kind_of(resolve(heredoc_cat.group(1))) == "scratch":
        return "scratch", "scratch script written"
    if any((PYTHON_RX.fullmatch(words[0]) or words[0].rsplit("/", 1)[-1] in ("pytest", "npm", "node")
            or words[0].endswith("run_tests.py")) and SH_TEST_RX.search(" ".join(words)) for words in commands):
        # Numbered test diagnostics can look like grep hits. A runner plus tail/cat of its log isn't source recon.
        return "test", ""
    uncertain = ("", "")
    for script in scripts:
        kind, note = python_source_read(script, resolve, kind_of)
        if kind == "src-read?":
            return kind, note
        if kind:
            uncertain = kind, note
    kind, note = shell_source_read(commands, resolve, shown_paths, kind_of)
    if kind:
        return kind, note
    if uncertain[0]:
        return uncertain
    if SH_TEST_RX.search(c):
        return "test", ""
    if SH_PROBE_RX.search(c) or SH_GIT_COMMIT_RX.search(c):
        return "probe", ""
    return "other", ""


def base_category(c: dict, checkouts=None, cwd: str = "") -> tuple[str, str]:
    """One call before Workflowy target attribution: src-read · src-read? · src-read-unknown · src-edit · src-edit? · doc-read · wf-read ·
    wf-mut (resolved by exact handle match in call_category) · test · probe · scratch · delegate · ctx · other."""
    tool = c["tool"]
    if tool == "context_status":
        return "ctx", ""
    if tool.startswith("wf."):
        fam, verb = tool[3:], c.get("verb", "")
        if verb == "describe":
            return "ctx", ""
        if fam == "beacon" and verb in ("snippet", "resolve"):
            return "src-read", f"beacon.{verb}"
        if fam == "lightning_rod" and verb in ("render_symbols", "render_nodes"):
            return "src-read", f"lightning_rod.{verb}"
        if fam in ("glimpse", "slice_group", "lightning_rod") and verb in RENDER_VERBS:
            spec = c.get("spec", "")
            if '"tags"' in spec or '"symbols"' in spec:
                return "src-read", f"{fam}.{verb} beacon slice"
            return "wf-read", ""
        if fam == "beacon" and verb in ("tags.ensure", "tags.remove", "sync_node"):
            return "src-edit", f"beacon.{verb}"
        if verb in WF_MUT_VERBS:
            return "wf-mut", ""
        return "wf-read", ""
    wd = job_path(c.get("wd", ""), cwd) or cwd
    if tool in FILE_READ:
        if not c.get("ok", True) or c.get("read_result") in ("empty", "listing") or tool in FILE_LIST:
            return "probe", "no source contents (failed/empty read or names only)"
        path = job_path(c.get("path", "") or ("." if tool == "grep" else ""), wd)
        k = path_kind(path, checkouts)
        if tool in ("read", "view") and k == "repo-src" and c.get("read_result") != "content" \
                and not _repo_path_kinds()["is_source"](path):
            return "probe", "directory or unrecognised file type (no source-content evidence)"
        return {"repo-src": ("src-read", path[-60:]), "repo-doc": ("doc-read", path[-60:]),
                "scratch": ("scratch", "")}.get(k, ("other", path[-60:]))
    if tool in FILE_EDIT:
        paths = [c["path"]] if c.get("path") else c.get("files", [])
        if not c.get("ok", True):
            return "other", "failed edit"
        for path in paths:
            path = job_path(path, wd)
            if path_kind(path, checkouts) in ("repo-src", "repo-doc"):
                return "src-edit", path[-60:]
        return "scratch", "scratch write"
    if tool in SHELL:
        kind, note = shell_kind(c.get("cmd", ""), wd, tuple(c.get("shown_paths", [])), checkouts)
        if kind == "src-edit?" and (not c.get("ok", True) or c.get("shell_exit")):
            return "other", "failed shell write"
        if kind in ("src-read?", "src-read-unknown") and (not c.get("ok", True) or c.get("read_result") == "empty"):
            return "probe", "no source contents returned"
        return kind, note
    return "other", tool


def call_category(c: dict, ctx: dict, checkouts=None, cwd: str = "") -> tuple[str, str]:
    """Deterministic tool categorization using exact socket/own handles only (zero title or prose heuristics)."""
    cat, note = base_category(c, checkouts, cwd)
    h = c.get("h", {})
    if c["tool"].startswith("wf.") and c.get("verb") in ("read", "point.read", "search") \
            and h.get("node_handle") in ctx["helpers"]:
        return "helper-read", f"helper result {h['node_handle']}"
    if cat != "wf-mut":
        return cat, note
    verb = c["verb"]
    handle = h.get("node_handle") or h.get("parent_handle") or h.get("handle") or ""
    where = f"{c['tool'][3:]}.{verb} {handle}".strip()
    if handle in ctx["helpers"]:
        return "delegate", "helper socket"
    if handle and handle in ctx["own"]:
        return "report", f"{where} (own)"
    return "wf-work", where


def _record_own_capture(c: dict, ctx: dict) -> None:
    """Track handles explicitly captured directly beneath an already-known own socket handle."""
    if c["tool"] == "wf.anchor" and c.get("verb") == "point.capture":
        parent = (c.get("h") or {}).get("parent_handle") or ""
        if parent and parent in ctx["own"]:
            for hh in c.get("created", []):
                ctx["own"].add(hh)


# ---------------------------------------------------------------------------------------------- segments

# @beacon[
#   id=oc-telemetry@own_steps,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Exclude copied fork history before segmenting using explicit fork_created_at or typed forked_from+created timestamps only (zero prompt parsing or legacy metadata); preserve full-transcript message indexes.,
# ]
def own_steps(s: dict, steps: list[dict]) -> list[dict]:
    """Only this session's work, preserving original message indexes, strictly from explicit fork fields."""
    fork_at = s.get("fork_created_at")
    if isinstance(fork_at, (int, float)) and not isinstance(fork_at, bool) and fork_at > 0:
        cutoff = int(fork_at * 1000) if fork_at < 1e11 else int(fork_at)
        return [step for step in steps if not step.get("t") or step["t"] >= cutoff]
    if s.get("forked_from"):
        created = s.get("created") or 0
        if created > 0:
            return [step for step in steps if not step.get("t") or step["t"] >= created]
    return steps


GROUP = {"wf-read": "workflowy_reads", "doc-read": "workflowy_reads", "ctx": "workflowy_reads",
         "src-read": "source_reads", "src-read?": "source_reads", "src-edit": "edits", "src-edit?": "edits",
         "wf-work": "edits", "test": "tests_shell", "probe": "tests_shell", "scratch": "tests_shell",
         "other": "tests_shell", "report": "report_writing", "delegate": "helpers", "helper-read": "helpers"}
GROUP_NAMES = {"workflowy_reads": "Workflowy & doc reads", "source_reads": "source reads", "tests_shell": "tests/shell",
               "edits": "edits", "report_writing": "report writing", "helpers": "helpers", "prose": "prose only"}
PHASES = (("loading", "start"), ("recon", "first_source_read"), ("implementation", "first_edit"),
          ("finalization", "first_report_write"))
BOUNDARY_LABEL = {"first_source_read": "first source read", "first_edit": "first edit",
                  "first_report_write": "first report write", "prep_start": "report prep from"}
REVIEW = "flag"   # a boundary resting on a heuristic or the finalization gray zone: counted in ⚑
NOTE = "note"     # a fact worth knowing about the segment; never changes a boundary


def segment_bounds(steps: list[dict], messages: Iterable[dict[str, Any]] | None = None) -> list[tuple[int, int]]:
    """[(start, end)) positions of job segments strictly from Room messages and session boundaries (zero prose regex)."""
    if not steps:
        return []
    boundary_ids: set[str] = set()
    if messages:
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            native_id = msg.get("native_id")
            if isinstance(native_id, str) and native_id and (msg.get("kind") == "carry" or msg.get("segment_boundary")):
                boundary_ids.add(native_id)
    starts = [0]
    if boundary_ids:
        for n, st in enumerate(steps):
            if n > 0 and st.get("k") == "user" and st.get("id") in boundary_ids:
                starts.append(n)
    return list(zip(starts, starts[1:] + [len(steps)]))


def point(call: tuple | None, how: str = "") -> dict | None:
    """A boundary record from a call tuple (idx, t, occ, cat, note, desc, call)."""
    if call is None:
        return None
    return {"idx": call[0], "t": call[1], "tokens": call[2] or None, "category": call[3],
            "what": call[4] or call[5], "via": how or call[3]}


# @beacon[
#   id=oc-telemetry@analyze_segment,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Places job boundaries on classified calls in the primary checkout or a worktree: first source contents, first real edit, first own write after the last file edit; uncertain reads only flag.,
# ]
def analyze_segment(steps: list[dict], a: int, b: int, ctx: dict, sid: str, checkouts=None, cwd: str = "") -> dict:
    """Place boundaries from classified calls, retaining uncertain earlier source candidates as review flags."""
    seg = {"index": None, "start_idx": steps[a]["i"], "end_idx": steps[b - 1]["i"], "follow_up": a > 0,
           "t_start": steps[a]["t"], "t_end": max(s["t"] for s in steps[a:b]) or steps[a]["t"],
           "flags": [], "categories": {}, "placed": []}
    occs = [s for s in steps[a:b] if s["k"] == "assistant" and s.get("occ")]
    seg["tokens_start"] = occs[0]["occ"] if occs else None
    seg["tokens_end"] = occs[-1]["occ"] if occs else None
    calls, weights = [], {}
    seen_agy_flags: set[str] = set()
    for s in steps[a:b]:
        if s["k"] == "assistant":
            for agy_flag in (s.get("clock") or {}).get("flags") or ():
                if agy_flag in ("agy_events_unavailable", "agy_usage_not_offered", "agy_usage_unavailable",
                                "agy_usage_partial", "agy_usage_unmatched") and agy_flag not in seen_agy_flags:
                    seen_agy_flags.add(agy_flag)
                    seg["flags"].append((NOTE, agy_flag, AGY_PHASE_FLAGS[agy_flag]))
        if s["k"] == "user" and s is not steps[a]:
            seg["flags"].append((NOTE, "steer", f"user message inside the job at #{s['i']} (a steer, not a new job)"))
        for c in s.get("calls", []):
            cat, note = call_category(c, ctx, checkouts, cwd)
            _record_own_capture(c, ctx)
            seg["categories"][cat] = seg["categories"].get(cat, 0) + 1
            rec = (s["i"], s["t"], s.get("occ") or 0, cat, note, c.get("desc", c["tool"]), c)
            calls.append(rec)
            handle = (c.get("h") or {}).get("node_handle") or (c.get("h") or {}).get("parent_handle") or ""
            seg["placed"].append({"idx": s["i"], "id": s.get("id"), "cat": cat,
                                  "weight": (c.get("out_len") or 0) + (c.get("in_len") or 0),
                                  "own": bool(handle) and handle in ctx["own"]})
            weights.setdefault(s["i"], []).append((GROUP.get(cat, "tests_shell"), c.get("out_len", 0) + c["in_len"]))
            if cat == "delegate":
                ctx["helper_sids"].update(x for x in c.get("sids", []) if x != sid)
    # growth by activity, boundary-free: each response's growth to the next is split across its calls by size
    growth: dict[str, int] = {}
    for s0, s1 in zip(occs, occs[1:]):
        grow = max(0, s1["occ"] - s0["occ"])
        ws = weights.get(s0["i"], [])
        tot = sum(w for _, w in ws) or 1
        if not ws:
            growth["prose"] = growth.get("prose", 0) + grow
        for g, w in ws:
            growth[g] = growth.get(g, 0) + grow * w // tot
    seg["growth"] = growth
    flags = seg["flags"]
    hard = next((c for c in calls if c[3] in ("src-edit", "wf-work")), None)
    soft = next((c for c in calls if c[3] == "src-edit?"), None)
    b2 = b2_how = None
    if hard:
        b2, b2_how = hard, "tool edit" if hard[3] == "src-edit" else "Workflowy work"
        if soft and soft[0] < hard[0]:
            flags.append((REVIEW, "earlier_shell_edit", f"possible earlier shell edit at #{soft[0]} ({soft[4]}); the "
                                                        f"first edit is kept at the first tool edit #{hard[0]}"))
    elif soft:
        b2, b2_how = soft, "shell (parsed)"
        flags.append((REVIEW, "b2_shell", f"the first edit rests on shell parsing at #{soft[0]} ({soft[4]})"))
    b2i = b2[0] if b2 else 10 ** 9
    read = next((c for c in calls if c[3] in ("src-read", "src-read?") and c[0] <= b2i), None)
    b1 = b1_how = None
    if read:
        b1, b1_how = read, "shell (parsed)" if read[3] == "src-read?" else "tool read"
        if read[3] == "src-read?":
            flags.append((REVIEW, "b1_shell", f"the first source read rests on shell parsing at #{read[0]} ({read[4]})"))
    elif b2:
        b1, b1_how = b2, "= first edit"
        flags.append((NOTE, "no_read_before_edit", "no source read before the first edit (source recon phase empty)"))
    for candidate in calls:
        if candidate[3] == "src-read-unknown" and candidate[0] <= (b1[0] if b1 else b2i):
            flags.append((REVIEW, "b1_uncertain", f"possible earlier source output at #{candidate[0]} ({candidate[4]}); "
                                                "B1 is not guessed from an opaque command"))
    reports = [c for c in calls if c[3] == "report"]
    file_edits = [c for c in calls if c[3] in ("src-edit", "src-edit?")]
    last_edit = file_edits[-1][0] if file_edits else (b2[0] if b2 else -1)
    b3 = prep = None
    if b2:
        b3 = next((c for c in reports if c[0] > last_edit), None)
        if b3:
            work = [c for c in calls if b2[0] <= c[0] < b3[0] and c[3] in ("src-edit", "src-edit?", "wf-work", "test")]
            after = [c for c in calls if work and work[-1][0] < c[0] <= b3[0]]
            if after and after[0][0] < b3[0]:
                prep = after[0]
        early = [c for c in reports if b2[0] < c[0] < (b3[0] if b3 else 10 ** 9)]
        if early:
            flags.append((REVIEW, "report_before_last_edit",
                          f"{len(early)} report write(s) before the last file edit (first #{early[0][0]}: {early[0][4]}); "
                          f"finalization is placed at the first own write after the last file edit #{last_edit}"))
        pre = [c for c in reports if c[0] < b2[0]]
        if pre:
            flags.append((NOTE, "own_write_before_edit", f"own-socket write at #{pre[0][0]} before the first edit "
                                                         "(a working note or acknowledgement; not a boundary)"))
        if not b3:
            flags.append((NOTE, "no_report", "no own-socket write after the last file edit (yet)"))
    elif reports:
        b3 = reports[0]
        flags.append((NOTE, "no_edit", f"no edit in this job; report at #{b3[0]} (a STOP or PARTIAL before any edit: "
                                       "implementation n/a)"))
    hr = [c for c in calls if c[3] == "helper-read"]
    if hr and b2 and hr[0][0] < b2[0]:
        flags.append((NOTE, "helper_read_before_edit", f"helper result read before the first edit (#{hr[0][0]}): "
                                                       "source recon partly by proxy"))
    sockets = [c for c in calls if c[3] == "delegate" and c[6].get("verb") in ("point.capture", "etch")]
    if sockets:
        where = "recon" if not b2 or sockets[0][0] < b2[0] else "implementation"
        flags.append((NOTE, "helpers", f"{len(sockets)} helper socket(s); first in the {where} phase (#{sockets[0][0]})"))
    seg["boundaries"] = {"first_source_read": point(b1, b1_how), "first_edit": point(b2, b2_how),
                         "first_report_write": point(b3, "own write after the last file edit" if b2 else "own write"),
                         "prep_start": point(prep, "after the last edit/test")}
    seg["helpers"] = {"sockets": len(sockets), "result_reads": len(hr)}
    seg["largest"] = sorted(({"idx": s["i"], "dir": "out", "bytes": c.get("out_len", 0), "what": c.get("desc", "")}
                             for s in steps[a:b] for c in s.get("calls", [])), key=lambda x: -x["bytes"])[:6]
    seg["largest"] += sorted(({"idx": s["i"], "dir": "in", "bytes": c["in_len"], "what": c.get("desc", "")}
                              for s in steps[a:b] for c in s.get("calls", [])), key=lambda x: -x["bytes"])[:3]
    return seg


def phases(seg: dict) -> dict:
    """Wall clock (ms) and context growth (tokens) per phase, between consecutive present boundaries; a phase whose
    boundary is absent is None (n/a), and its time falls to the phase before it."""
    bd = seg["boundaries"]
    pts = [("start", seg["t_start"], seg["tokens_start"])]
    for _name, key in PHASES[1:]:
        if bd.get(key):
            pts.append((key, bd[key]["t"], bd[key]["tokens"]))
    pts.append(("end", seg["t_end"], seg["tokens_end"]))
    out = {name: None for name, _ in PHASES}
    names = {key: name for name, key in PHASES}
    for (k0, t0, o0), (_k1, t1, o1) in zip(pts, pts[1:]):
        out[names[k0]] = {"ms": max(0, (t1 or 0) - (t0 or 0)) if t0 and t1 else None,
                          "tokens": (o1 - o0) if o0 is not None and o1 is not None else None}
    return out


# ---------------------------------------------------------------------------------------------- sessions → records


def new_ctx(socket: str) -> dict:
    s = norm_handle(socket) if socket else ""
    return {"socket": s, "own": {s} if s else set(), "titles": {}, "helpers": set(), "helper_sids": set()}


def socket_of(steps: list[dict], meta_socket: str | None) -> str:
    """Typed session socket handle from metadata/host record only (never parsed from prompt prose)."""
    return norm_handle(meta_socket) if meta_socket else ""


def analyze_session(s: dict, steps: list[dict], shared: dict | None = None) -> dict:
    """Analyze own history using session-local checkout facts and shared exact handles."""
    steps = own_steps(s, steps)
    ctx = new_ctx(socket_of(steps, s.get("socket")))
    cwd = job_path(s.get("cwd") or "")
    checkouts = session_checkouts(steps, ctx["socket"], cwd)
    if shared:
        ctx["own"] |= shared["own"]
        ctx["helpers"] |= shared["helpers"]
    segs = []
    for n, (a, b) in enumerate(segment_bounds(steps, s.get("messages"))):
        seg = analyze_segment(steps, a, b, ctx, s["sid"], checkouts, cwd)
        seg["index"] = n
        seg["phases"] = phases(seg)
        segs.append(seg)
    if shared is not None:
        shared["own"] |= ctx["own"]
        shared["helpers"] |= ctx["helpers"]
    return {"ctx": ctx, "segments": segs}


def session_role(s: dict, ctx: dict | None = None) -> tuple[str | None, str]:
    """(role, source) strictly from Room sessions.role / sessions.row (never title or prose)."""
    del ctx
    raw_role = s.get("role") or s.get("seat_role")
    role = normalize_role(raw_role)
    if role and role not in ("WORKER", "SEAT"):
        return role, "room"
    if s.get("row"):
        mapped = _row_code_to_role(s["row"])
        if mapped:
            return mapped, "room row"
    if role:
        return role, "room"
    return None, ""


def job_label(leg: int | None = None) -> str:
    """A session's first job from its typed leg number (`Leg N`), else `'fresh'`."""
    if isinstance(leg, int) and not isinstance(leg, bool) and leg >= 1:
        return f"Leg {leg}"
    return "fresh"


def records(s: dict, analysis: dict, role: str, role_src: str, unit: str | None, now_ms: int | None = None) -> list[dict]:
    """The JSON records (one per job segment) for one analysed session; live comes strictly from Room."""
    del now_ms
    ctx = analysis["ctx"]
    label = job_label(s.get("leg"))
    out = []
    is_live = session_is_live(s)
    for seg in analysis["segments"]:
        bd = seg["boundaries"]
        b1, b2, b3, prep = (bd["first_source_read"], bd["first_edit"], bd["first_report_write"], bd["prep_start"])
        flags = [{"code": code, "text": text} for kind, code, text in seg["flags"] if kind == REVIEW]
        notes = [{"code": code, "text": text} for kind, code, text in seg["flags"] if kind == NOTE]
        live = seg is analysis["segments"][-1] and is_live
        rec = {
            "key": f"{s['sid']}#{seg['index']}", "sid": s["sid"], "sid_short": short_sid(s["sid"]),
            "backend": s.get("engine") or s.get("backend"), "program": s.get("program"),
            "program_kind": s.get("program_kind") or "not recorded",
            "unit": unit, "role": role, "role_source": role_src,
            "agent": s.get("agent"), "model": s.get("model"), "model_label": model_label(s.get("agent") or s.get("model") or ""),
            "title": s.get("title"), "socket": ctx["socket"] or None, "job_root": ctx.get("job_root") or ctx["socket"] or None,
            "segment": seg["index"], "kind": "follow_up" if seg["follow_up"] else "fresh",
            "label": f"+{seg['index']} follow-up" if seg["follow_up"] else label, "live": live,
            "start": {"idx": seg["start_idx"], "t": seg["t_start"], "tokens": seg["tokens_start"]},
            "end": {"idx": seg["end_idx"], "t": seg["t_end"], "tokens": seg["tokens_end"]},
            "carried_tokens": seg["tokens_start"] if seg["follow_up"] else None,
            "startup_tokens": (b1 or {}).get("tokens") if not seg["follow_up"] else None,
            "boundaries": bd, "phases": seg["phases"],
            "prep_gap": ({"ms": (b3["t"] - prep["t"]) if b3["t"] and prep["t"] else None,
                          "tokens": (b3["tokens"] - prep["tokens"]) if b3["tokens"] and prep["tokens"] else None}
                         if b3 and prep else None),
            "growth_by_activity": seg["growth"], "calls": seg["categories"],
            "helpers": {**seg["helpers"], "session_ids": sorted(ctx["helper_sids"])},
            "largest": seg["largest"], "flags": flags, "notes": notes,
        }
        rec["line"] = cut_line(rec)
        out.append(rec)
    return out


# ---------------------------------------------------------------------------------------------- program / family


def family_key(analysis: dict) -> str:
    ctx = analysis["ctx"]
    return ctx.get("job_root") or ctx["socket"]


def classify_all(loaded: list[tuple[dict, list[dict]]], target_ids: set[str], now_ms: int | None = None) -> dict:
    """Classify the target sessions strictly from Room roles and exact handles."""
    supported = SUPPORTED_TELEMETRY_ROLES
    solo = {s["sid"]: analyze_session(s, steps) for s, steps in loaded}
    families: dict[str, list] = {}
    for s, steps in loaded:
        families.setdefault(family_key(solo[s["sid"]]), []).append((s, steps))
    recs, unsupported = [], []
    for members in families.values():
        if not any(s["sid"] in target_ids for s, _ in members):
            continue
        shared = {"own": set(), "helpers": set()}
        family_unit = None
        for s, steps in members:
            analysis = analyze_session(s, steps, shared)
            role, src = session_role(s, analysis["ctx"])
            unit = s.get("line") or family_unit
            family_unit = family_unit or unit
            if s["sid"] not in target_ids:
                continue
            forced = s.get("force_role")
            if role not in supported and not forced:
                unsupported.append({"sid": s["sid"], "sid_short": short_sid(s["sid"]), "role": role or "not recorded",
                                    "role_source": src or None, "title": s.get("title")})
                continue
            if forced and role not in supported:
                role, src = forced, f"--role (recorded: {role or 'not recorded'})"
            recs.extend(records(s, analysis, role, src, unit, now_ms))
    recs.sort(key=lambda r: (r["start"]["t"] or 0, r["sid"], r["segment"]))
    return {"segments": recs, "unsupported": unsupported}


def run(inv: Inventory, targets: list[dict], use_cache: bool = False, extra: list[dict] | None = None,
        preloaded: dict | None = None) -> dict:
    """Load the targets (and `extra` sessions) via engine decoders, then classify_all."""
    t0 = time.perf_counter()
    loaded, how, problems = [], {"cached": 0, "read": 0, "incremental": 0}, []
    read_errors = (
        RuntimeError, OSError, ValueError,
        claude_records.ClaudeRecordError, agy_records.AgyRecordError, opencode_records.OpenCodeReadError,
    )
    for s in sorted(targets + (extra or []), key=lambda x: (x["created"], x["sid"])):
        try:
            steps, h = (preloaded or {}).get(s["sid"]) or load_steps(inv, s, use_cache)
        except read_errors as e:
            if s in targets:
                problems.append({"sid": s["sid"], "error": str(e)[:200]})
            continue
        how["cached" if h == "cached" else "read" if h == "read" else "incremental"] += 1
        loaded.append((s, steps))
    t1 = time.perf_counter()
    res = classify_all(loaded, {s["sid"] for s in targets})
    t2 = time.perf_counter()
    return {**res, "problems": problems,
            "timing_ms": {"load": round(1000 * (t1 - t0), 1), "classify": round(1000 * (t2 - t1), 1)},
            "sessions": {"loaded": len(loaded), **how}}


def sid_run(inv: Inventory, s: dict, use_cache: bool = False, first: tuple | None = None) -> dict:
    """run() for one session with earlier sessions on the same Room socket."""
    first = first or load_steps(inv, s, use_cache)
    ctx = analyze_session(s, first[0])["ctx"]
    sockets = {x for x in (ctx["socket"], ctx.get("job_root")) if x}
    extra = [x for x in inv.by_socket(sockets) if x["sid"] != s["sid"] and x["created"] < s["created"]]
    return run(inv, [s], use_cache, extra, preloaded={s["sid"]: first})


def rollup(recs: list[dict]) -> dict:
    fresh = [r["startup_tokens"] for r in recs if r["kind"] == "fresh" and r["startup_tokens"]]
    stats = ({"count": len(fresh), "median": int(statistics.median(fresh)), "mean": int(statistics.mean(fresh)),
              "min": min(fresh), "max": max(fresh)} if fresh else {"count": 0})
    return {"segments": len(recs), "sessions": len({r["sid"] for r in recs}),
            "fresh": sum(1 for r in recs if r["kind"] == "fresh"),
            "follow_ups": sum(1 for r in recs if r["kind"] == "follow_up"),
            "flagged": sum(1 for r in recs if r["flags"]), "live": sum(1 for r in recs if r["live"]),
            "startup_tokens_fresh": stats,
            "by_unit": {u: [r["key"] for r in recs if r["unit"] == u] for u in sorted({r["unit"] or "—" for r in recs})}}


# ---------------------------------------------------------------------------------------------- rendering


def cut_fields(r: dict) -> list[str]:
    """The measured fields of a cut-down line, shared by the CLI and the pane's rows: the first boundary (start-up, or
    carried + src@ on a follow-up), edit@, report@, end and the four phase minutes."""
    bd, ph = r["boundaries"], r["phases"]

    def at(key):
        return kt((bd.get(key) or {}).get("tokens"))
    if r["kind"] == "follow_up":
        first = f"carried {kt(r['carried_tokens'])} · src@{at('first_source_read')}"
    else:
        first = f"start-up {at('first_source_read')}"
    mins = "/".join(minutes((ph[name] or {}).get("ms")) for name, _ in PHASES)
    return [first, f"edit@{at('first_edit')}", f"report@{at('first_report_write')}", f"end {kt(r['end']['tokens'])}",
            f"{mins} min"]


def flag_tail(r: dict) -> str:
    """⚑n, plus '(no edit)' for a job that reported without editing."""
    bd = r["boundaries"]
    return f"⚑{len(r['flags'])}" + (" (no edit)" if not bd.get("first_edit") and bd.get("first_report_write") else "")


def cut_line(r: dict, widths: dict | None = None) -> str:
    w = widths or {}
    return " · ".join([(r["unit"] or "—").ljust(w.get("unit", 0)), r["sid_short"].ljust(w.get("sid", 0)),
                       r["model_label"].ljust(w.get("model", 0)), r["label"].ljust(w.get("label", 0)),
                       *cut_fields(r), flag_tail(r) + (" · so far" if r["live"] else "")])


def table(recs: list[dict]) -> list[str]:
    widths = {"unit": max((len(r["unit"] or "—") for r in recs), default=0),
              "sid": max((len(r["sid_short"]) for r in recs), default=0),
              "model": max((len(r["model_label"]) for r in recs), default=0),
              "label": max((len(r["label"]) for r in recs), default=0)}
    return [cut_line(r, widths) for r in recs]


DEFAULT_FULL_SEGMENTS = 10
DEFAULT_FULL_STEPS = 25
DEFAULT_PROGRAM_FULL_SESSIONS = 10
DEFAULT_PROGRAM_FULL_STEPS = 10
DEFAULT_FULL_UNAVAILABLE = 10


def full_report(r: dict) -> list[str]:
    bd, ph = r["boundaries"], r["phases"]
    lines = [f"■ {r['unit'] or '—'} · {r['sid']} · {r['agent']} ({r['model_label']}) · {r['role']} ({r['role_source']}) · "
             f"socket {r['socket'] or '—'} · job {r['job_root'] or '—'} · {r['label']}"]
    dur = (r["end"]["t"] - r["start"]["t"]) if r["end"]["t"] and r["start"]["t"] else None
    lines.append(f"  job segment {r['segment'] + 1} · {'follow-up (carried context, never start-up)' if r['kind'] == 'follow_up' else 'fresh start'}"
                 f" · {hms(r['start']['t'])}–{hms(r['end']['t'])} ({minutes(dur, 1)} min) · #{r['start']['idx']}–#{r['end']['idx']}"
                 f" · {kt(r['start']['tokens'])} → {kt(r['end']['tokens'])}{' · may still be running' if r['live'] else ''}")
    lines.append(f"  boundaries (check one: oc.sh peek --sid {r['sid']} --at N)")
    for key in ("first_source_read", "first_edit", "first_report_write", "prep_start"):
        p = bd.get(key)
        if not p:
            if key != "prep_start":
                lines.append(f"    {BOUNDARY_LABEL[key]:<19} —")
            continue
        lines.append(f"    {BOUNDARY_LABEL[key]:<19} #{p['idx']:<5} {hms(p['t'])}  {kt(p['tokens']):>8}  [{p['via']}] {p['what']}")
    if r["prep_gap"]:
        lines.append(f"    gap: last edit/test → first report write = {kt(r['prep_gap']['tokens'])}, "
                     f"{minutes(r['prep_gap']['ms'], 1)} min (finalization's gray zone)")
    lines.append(f"  {'phase':<16} {'wall clock':>10}  {'context growth':>14}")
    for n, (name, _key) in enumerate(PHASES, 1):
        p = ph[name]
        lines.append(f"    {n} {name:<13} {(minutes(p['ms'], 1) + ' min') if p else 'n/a':>10}  "
                     f"{kt(p['tokens'], sign=True) if p else 'n/a':>14}")
    g = r["growth_by_activity"]
    tot = sum(g.values()) or 1
    lines.append("  growth by activity  " + " · ".join(f"{GROUP_NAMES.get(k, k)} {kt(v)} ({100 * v // tot}%)"
                                                     for k, v in sorted(g.items(), key=lambda x: -x[1]) if v))
    lines.append("  largest items  " + " · ".join(f"#{x['idx']} {x['dir']} {kb(x['bytes'])} {x['what']}"
                                                for x in r["largest"][:5] if x["bytes"]))
    hp = r["helpers"]
    if hp["sockets"] or hp["result_reads"] or hp["session_ids"]:
        lines.append(f"  helpers  {hp['sockets']} socket(s) · {hp['result_reads']} result read(s) · sessions "
                     + (", ".join(hp["session_ids"]) or "—"))
    lines.append("  calls  " + " · ".join(f"{k} {v}" for k, v in sorted(r["calls"].items(), key=lambda x: -x[1])))
    for f in r["flags"]:
        lines.append(f"  ⚑ {f['text']}")
    for f in r["notes"]:
        lines.append(f"  · {f['text']}")
    return lines


def unsupported_lines(items: list[dict]) -> list[str]:
    if not items:
        return []
    by: dict[str, int] = {}
    for x in items:
        by[x["role"]] = by.get(x["role"], 0) + 1
    return ["not classified (role not supported yet; this build classifies implementers only): "
            + " · ".join(f"{k} {v}" for k, v in sorted(by.items(), key=lambda kv: (-kv[1], kv[0])))]


# ---------------------------------------------------------------------------------------------- the pane's program views
#
# Per-request program views over Room + engine decoders (zero cache, zero activity heuristic, zero swallows).


def segment_checkpoints(steps: list[dict], a: int, b: int) -> tuple[int, list[dict]]:
    """(native CHECKPOINTs inside steps[a:b], model responses before the first of them)."""
    def counter(position: int) -> int | None:
        step = steps[position]
        value = step.get("clock").get("checkpoints") if step["k"] == "assistant" and isinstance(step.get("clock"), dict) else None
        return value if type(value) is int else None
    before = next((v for v in map(counter, range(a - 1, -1, -1)) if v is not None), None)
    counts = [v for v in map(counter, range(a, b)) if v is not None]
    base = before if before is not None else min(counts, default=0)
    pre = []
    for position in range(a, b):
        step = steps[position]
        if step["k"] != "assistant" or not step.get("occ"):
            continue
        at = counter(position)
        if at is not None and at > base:
            break
        pre.append(step)
    return (max(0, counts[-1] - base) if counts else 0), pre


def basic_records(s: dict, steps: list[dict]) -> list[dict]:
    """Role-free facts per job segment, strictly from Room messages and engine records."""
    steps = own_steps(s, steps)
    out = []
    label = job_label(s.get("leg"))
    for n, (a, b) in enumerate(segment_bounds(steps, s.get("messages")) if steps else []):
        occs = [x for x in steps[a:b] if x["k"] == "assistant" and x.get("occ")]
        t0 = steps[a]["t"]
        compactions, pre = segment_checkpoints(steps, a, b)
        peak = max(pre, key=lambda x: x["occ"]) if pre else None
        out.append({"key": f"{s['sid']}#{n}", "segment": n, "kind": "follow_up" if n else "fresh",
                    "label": f"+{n} follow-up" if n else label,
                    "start": {"idx": steps[a]["i"], "t": t0, "tokens": occs[0]["occ"] if occs else None},
                    "end": {"idx": steps[b - 1]["i"], "t": max(x["t"] for x in steps[a:b]) or t0,
                            "tokens": occs[-1]["occ"] if occs else None},
                    "peak": {"idx": peak["i"], "t": peak["t"], "tokens": peak["occ"]} if peak else None,
                    "compactions": compactions})
    return out


def pane_chain(r: dict, live: bool = False) -> str:
    """An implementer run's row text: start-up → edit → report → end (KT) with phase minutes."""
    def n(tokens):
        return kt(tokens).removesuffix(" KT")
    bd, ph = r["boundaries"], r["phases"]
    moments = ("first_source_read", "first_edit", "first_report_write", "end")
    values = [f"{n(r['end']['tokens'])} KT" if m == "end" else n((bd.get(m) or {}).get("tokens")) for m in moments]
    brackets = []
    for name, _start in PHASES:
        ms = ((ph or {}).get(name) or {}).get("ms")
        brackets.append(minutes(ms) if ms is not None else None)
    if live:
        running = 1 + max((i for i, m in enumerate(moments[:3]) if bd.get(m)), default=-1)
        so_far = f"{n(r['end']['tokens'])} KT" + (f", {brackets[running]} min" if brackets[running] is not None else "")
        parts = [v + (f" ({b})" if b is not None else "") for v, b in zip(values[:running], brackets[:running])]
        parts += [f"({so_far})"] + ["—"] * (len(moments) - running - 1)
        return f"{' → '.join(parts)} ⚑{len(r['flags'])}"
    last = max((i for i, b in enumerate(brackets) if b is not None), default=None)
    parts = [v + (f" ({b}{' min' if i == last else ''})" if b is not None else "")
             for i, (v, b) in enumerate(zip(values, brackets))]
    return f"{' → '.join(parts)} ⚑{len(r['flags'])}"


PEAK_PERCENT = 115


def pane_texts(r: dict) -> tuple[str | None, str | None]:
    """(full, short) text of one run (job segment)."""
    def n(tokens):
        return kt(tokens).removesuffix(" KT")
    if "boundaries" in r:
        return " · ".join(cut_fields(r) + [flag_tail(r)]), pane_chain(r)
    if r["start"]["tokens"] is None and r["end"]["tokens"] is None:
        return None, None
    dur = (r["end"]["t"] - r["start"]["t"]) if r["end"]["t"] and r["start"]["t"] else None
    peak, compactions = (r.get("peak") or {}).get("tokens"), r.get("compactions") or 0
    middle = ""
    if peak is not None and peak > r["start"]["tokens"]:
        if compactions:
            middle = f" → peak {n(peak)} ⚡"
        elif r["end"]["tokens"] is not None and peak * 100 > r["end"]["tokens"] * PEAK_PERCENT:
            middle = f" → peak {n(peak)}"
    elif compactions:
        middle = " → ⚡"
    text = f"context {n(r['start']['tokens'])}{middle} → {n(r['end']['tokens'])} KT · {minutes(dur)} min"
    return text, text


def pane_entry(s: dict, role: str | None, role_src: str | None, recs: list[dict], phases: bool,
               steps: list[dict] | None = None) -> dict:
    """One session for the pane; roster, process and shows facts come strictly from Room."""
    engine = s.get("engine") or s.get("backend")
    stream = pane_stream_phases(s, steps) if steps is not None and (
        is_gpt(s) or engine == "claude" or role == "HELPER" or listed_role(s) == "HELPER") else None
    is_live = session_is_live(s)
    segs = []
    for idx, r in enumerate(recs):
        full, short = pane_texts(r)
        short_live = pane_chain(r, live=True) if "boundaries" in r and short is not None else short
        seg_live = is_live and idx == len(recs) - 1
        shown_short = short_live if seg_live and short_live else short
        segs.append({"key": r["key"], "segment": r["segment"], "kind": r["kind"], "label": r["label"],
                     "tStart": r["start"]["t"] or None, "tEnd": r["end"]["t"] or None,
                     "startTokens": r["start"]["tokens"], "endTokens": r["end"]["tokens"], "full": full,
                     "short": shown_short,
                     "peakTokens": (r.get("peak") or {}).get("tokens"), "compactions": r.get("compactions") or 0,
                     "shortLive": short_live, "shortDone": short,
                     "line": None if full is None else full if full.startswith(r["label"]) else f"{r['label']} · {full}",
                     "flags": [f["text"] for f in r.get("flags", [])], "notes": [f["text"] for f in r.get("notes", [])],
                     "live": seg_live})
        if stream is not None:
            segs[-1]["stream"] = stream.get(r["segment"])
    return {"sid": s["sid"], "backend": engine, "role": role or "not recorded", "roleSource": role_src or None,
            "program_kind": s.get("program_kind") or "not recorded",
            "phases": phases, "streamPhases": stream is not None, "unit": recs[0].get("unit") if recs else None,
            "lastT": max((x["tEnd"] or 0 for x in segs), default=0) or None, "live": is_live, "segments": segs}


def entries_of(res: dict, sessions: dict[str, dict], steps: dict[str, list[dict]]) -> dict[str, dict]:
    """run()'s outcome → pane entries: implementer records as classified; other roles get role-free facts."""
    out: dict[str, list] = {}
    for r in res["segments"]:
        out.setdefault(r["sid"], []).append(r)
    entries = {sid: pane_entry(sessions[sid], recs[0]["role"], recs[0]["role_source"], recs, True, steps.get(sid))
               for sid, recs in out.items() if sid in sessions}
    for u in res["unsupported"]:
        if u["sid"] in sessions and u["sid"] in steps and u["sid"] not in entries:
            s = sessions[u["sid"]]
            entries[u["sid"]] = pane_entry(s, u["role"], u.get("role_source"), basic_records(s, steps[u["sid"]]), False,
                                           steps[u["sid"]])
    return entries


def unread_problem(inv: Inventory, prog: str) -> list[dict]:
    if prog not in getattr(inv, "unread", ()):
        return []
    return [{"sid": prog, "error": "Room could not answer this program whole"}]


# @beacon[
#   id=oc-telemetry@pane_program,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Stateless per-request program telemetry view strictly over Room members and engine decoders (zero cache, zero memo, zero activity heuristic).,
# ]
def pane_program(inv: Inventory, prog: str, use_cache: bool = False, memo: dict | None = None) -> dict:
    """Every session of a program strictly from Room + engine decoders."""
    del use_cache, memo
    t0 = time.perf_counter()
    members = inv.program(prog)
    supported = SUPPORTED_TELEMETRY_ROLES
    targets = [s for s in members if listed_role(s) in (None, *supported)]
    pre, problems = {}, unread_problem(inv, prog)
    read_errors = (
        RuntimeError, OSError, ValueError,
        claude_records.ClaudeRecordError, agy_records.AgyRecordError, opencode_records.OpenCodeReadError,
    )
    for s in targets:
        try:
            pre[s["sid"]] = load_steps(inv, s, False)
        except read_errors as e:
            problems.append({"sid": s["sid"], "error": str(e)[:200]})
    res = run(inv, [s for s in targets if s["sid"] in pre], False, preloaded=pre)
    entries = entries_of(res, {s["sid"]: s for s in targets}, {sid: st for sid, (st, _how) in pre.items()})
    for s in members:
        if s["sid"] in entries or s["sid"] in pre:
            continue
        try:
            steps, _how = load_steps(inv, s, False)
        except read_errors as e:
            problems.append({"sid": s["sid"], "error": str(e)[:200]})
            continue
        entries[s["sid"]] = pane_entry(s, listed_role(s), "room", basic_records(s, steps), False, steps)
    return {"program": prog, "sessions": entries, "rollup": rollup(res["segments"]), "problems": problems,
            "timing_ms": round(1000 * (time.perf_counter() - t0), 1)}


def pane_session(inv: Inventory, sid: str, use_cache: bool = False) -> dict | None:
    """One session strictly from Room + engine decoders; None when Room has no row."""
    del use_cache
    s = inv.get(sid, live=True)
    if s is None:
        return None
    first = load_steps(inv, s, False)
    role = listed_role(s)
    if role is not None and role not in SUPPORTED_TELEMETRY_ROLES:
        return pane_entry(s, role, "room", basic_records(s, first[0]), False, first[0])
    return entries_of(sid_run(inv, s, False, first), {sid: s}, {sid: first[0]}).get(sid)


# @beacon[
#   id=oc-telemetry@pane_batch,
#   slice_labels=opc-pane,opc-host-callers,
#   kind=ast,
#   comment=Stateless JSON-lines batch entry over one Room Inventory per request with zero local cache, zero memo signatures, and explicit per-session read errors.,
# ]
def pane_batch(requests: list[dict], *, room=None, request=None) -> int:
    """Process telemetry batch requests directly over Room without caches or silent swallows."""
    inv = Inventory(room=room, request=request)
    read_errors = (
        RuntimeError, OSError, ValueError,
        claude_records.ClaudeRecordError, agy_records.AgyRecordError, opencode_records.OpenCodeReadError,
    )

    def emit(row):
        print(json.dumps(row, ensure_ascii=False), flush=True)

    try:
        for req in requests:
            key = req["key"]
            kind, name = key
            if kind == "p":
                result = pane_program(inv, name, False)
                answer = {"sessions": result["sessions"], "rollup": result["rollup"],
                          "problems": result["problems"], "computedAt": time.time()}
            elif kind == "s":
                sessions, problems = {}, []
                for sid in name:
                    try:
                        entry = pane_session(inv, sid, False)
                        if entry is not None:
                            sessions[sid] = entry
                    except read_errors as error:
                        problems.append({"sid": sid, "error": str(error) or type(error).__name__})
                answer = {"sessions": sessions, "problems": problems, "computedAt": time.time()}
            else:
                raise ValueError(f"Unknown telemetry batch key: {kind!r}")
            emit({"key": key, "answer": answer})
    finally:
        inv.close()
    return 0


# ---------------------------------------------------------------------------------------------- stream/tool phases

STEP_PHASES = {"wait": "wait for first output", "thinking": "thinking", "writing": "writing tool calls",
               "execution": "tool execution", "helpers": "helper waits", "idle": "idle gaps", "other": "other"}
PHASE_FLAGS = {
    "incomplete": "step has not completed; no duration extrapolated",
    "missing_step_time": "missing/invalid request start or completion; no duration guessed",
    "missing_first_output": "first output item has no stored start (text often has none); unknown time stays in other",
    "missing_reasoning_time": "reasoning item lacks a valid span; unknown thinking/writing stays in other",
    "missing_tool_time": "tool lacks valid created/ran/completed timestamps; unknown time stays in other",
    "interleaved_reasoning": "last reasoning ends after the last tool input; writing cannot be separated",
    "unseparable": "multiple tool calls without reasoning: observed wait may hide buffered writing; writing is unknown",
    "mixed_helper_wait": "shell mixes a seat wait with other work; its execution cannot be split from stored clocks",
    "mixed_test_work": "shell mixes a test runner with other work; its whole elapsed call stays in other tools",
    "unmatched_background_test": "background test has no matching terminal completion in this window; no duration extrapolated",
    "mixed_background_test": "background launch mixes tests with other work; background test duration cannot be separated",
    "mixed_refresh_work": "shell mixes a map refresh with other work; its whole call stays in other tools",
    "unmatched_background_refresh": "background refresh has no matched terminal completion in this window; no duration extrapolated",
    "mixed_background_wait": "shell polls an identified background job but mixes in other work; its elapsed call stays other tools",
}


def merge_spans(spans: list) -> list[list[int]]:
    """Union of half-open intervals: concurrent tools/reasoning are wall time, never summed seat time."""
    out = []
    for a, b in sorted(spans):
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def span_ms(spans: list) -> int:
    return sum(b - a for a, b in merge_spans(spans))


def subtract_spans(spans: list, cuts: list) -> list[list[int]]:
    """Interval difference, used so helper waits never replace concurrent own work or multiply parallel waits."""
    out = []
    cuts = merge_spans(cuts)
    for a, b in merge_spans(spans):
        for x, y in cuts:
            if y <= a:
                continue
            if x >= b:
                break
            if x > a:
                out.append([a, x])
            a = max(a, y)
            if a >= b:
                break
        if a < b:
            out.append([a, b])
    return out


def helper_wait_kind(cmd: str) -> str:
    """Recognize executed seat-wait argv, not quoted mentions/heredocs; mixed work stays unsplit and flagged.

    Output/exit-code plumbing and PID joins are bookkeeping, not another unit of work. No shell is executed.
    """
    # The general source-read lexer splits '&', including the one in 2>&1. FD duplication is only plumbing.
    bare = re.sub(r"(?<!\S)\d*[<>]&(?:\d+|-)(?=\s|[;|]|$)", "", cmd)
    commands, _ = shell_commands(bare)
    kinds = []
    for words in commands:
        if words[0] == "for" and len(words) >= 3 and words[2] == "in":
            continue  # literal iteration list; substitutions are refused below
        if words[0] == "do":
            words = words[1:]
        if not words or words == ["done"]:
            continue
        name = words[0].rsplit("/", 1)[-1]
        if name in ("bash", "sh", "zsh"):
            if len(words) >= 3 and words[1] in ("-c", "-lc"):
                kinds.append(helper_wait_kind(words[2]) or "work")
                continue
            words = words[1:]
        elif PYTHON_RX.fullmatch(name):
            words = words[1:]
        if not words:
            kinds.append("work")
            continue
        name = words[0].rsplit("/", 1)[-1]
        args = words[1:]
        if name in ("oc.sh", "oc") and args[:1] in (["seat"], ["claude"]):
            args = args[1:]
            name = "oc_seat"
        if name in ("oc_seat.sh", "oc_seat.py", "oc_seat", "oc_claude.py") and args[:1] == ["wait"]:
            kinds.append("wait")
        elif name not in ("set", "cd", "tail", "tee", "wait", "echo", "printf", "exit") \
                and not all(re.fullmatch(r"\w+=(?:\$[!?]|\d+|\$\{?\w+\}?)", w) for w in words):
            kinds.append("work")
    if not any(k in ("wait", "pure", "mixed") for k in kinds):
        return ""
    return "pure" if all(k in ("wait", "pure") for k in kinds) and "$(" not in cmd and "`" not in cmd else "mixed"


EXTRA_RUNNERS = {"run_tests.sh", "run_browser_checks.py", "playwright", "jest", "vitest"}
# Test-side paths, product code and scratch umbrellas: config/repo_path_kinds.toml (see _repo_path_kinds).
TEST_TITLE_RX = re.compile(r"\b(?:tests?|fixtures?|receipts?|assertions?|checks)\b", re.I)
MESSAGE_SEND_RX = re.compile(r"oc\.sh\s+(?:steer|ask|handoff)\b|oc_seat\.sh\s+(?:quick|resume|dispatch|fork)\b")
FIXTURE_PROSE_RX = re.compile(r"\b(?:fixtures?|assertions?)\b", re.I)
HARNESS_SCRIPT_RX = re.compile(r"(?:^|/)(?:oc|oc_seat|oc_map_refresh|oc_self_resume|claude_host)\.sh$")


# @beacon[
#   id=oc-telemetry@test_side_of,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=The wall-clock optimizer's blind spot closed: which side of the code one model step worked on, from the paths its tools touched (file tools' paths, shell path tokens except a steer's, ask's or seat start's (whose prose counts only when it negotiates fixtures or assertions) and the harness launchers, a test runner, a Workflowy capture titled as tests/fixtures/receipts; the path vocabulary is config/repo_path_kinds.toml) — test, product, mixed, or None. A proxy from tool inputs, not hidden thought; scratch paths are neutral. Summed per session by phase_measure as test_side.,
# ]
def test_side_of(calls: list[dict]) -> str | None:
    """'test' | 'product' | 'mixed' | None for one step's compact calls (the wall-clock study's proxy, generalized)."""
    kinds, test, product = _repo_path_kinds(), False, False
    for c in calls or []:
        paths = [c.get("path") or ""] + list(c.get("files") or [])
        if c.get("cname") and TEST_TITLE_RX.search(c["cname"]):
            test = True   # an evidence page about tests is test work, though Workflowy carries no path
        if c.get("tool") in SHELL:
            cmd = c.get("cmd") or ""
            test = test or bool(c.get("test_work"))
            if not MESSAGE_SEND_RX.search(cmd):   # a steer, ask or seat start sends prose; it works on no file
                paths += kinds["shell_path_token_rx"].findall(cmd)
            elif FIXTURE_PROSE_RX.search(cmd):   # but negotiating fixtures and assertions is test work
                test = True
        for p in paths:
            if not p or HARNESS_SCRIPT_RX.search(p):   # the harness's launchers are run, not worked on
                continue
            if kinds["is_test_path"](p):
                test = True
            elif kinds["is_code_path"](p) and not kinds["is_scratch_path"](p):
                product = True
    return "mixed" if test and product else "test" if test else "product" if product else None


def test_side_totals(steps: list[dict], measured: list[dict]) -> dict:
    """Each side's summed step wall time and step count over the selected steps (whole steps, never split)."""
    out = {f"{k}_{u}": 0 for k in ("test", "mixed", "product") for u in ("ms", "steps")}
    for step, rec in zip(steps, measured):
        side = test_side_of(step.get("calls") or [])
        rec["test_side"] = side
        if side and rec.get("wall_ms") is not None:
            out[f"{side}_ms"] += rec["wall_ms"]
            out[f"{side}_steps"] += 1
    return out


# @beacon[
#   id=oc-telemetry@test_work_kind,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Classifies executed test-runner argv including nohup/disown launch plumbing using the shared lexer and runner vocabulary (plus EXTRA_RUNNERS: run_tests.sh, the pane's run_browser_checks.py, playwright/jest/vitest, go/cargo test), never quoted mentions/heredoc text; tests mixed with productive work stay other tools with a flag.,
# ]
def test_work_kind(cmd: str) -> str:
    """pure | mixed | empty: the test subset of tool elapsed time, without executing shell or Python.

    A runner's full call is the measurable unit; no guessed split of tests plus edits/git/builds in one shell.
    """
    commands, _scripts = shell_commands(re.sub(r"(?<!\S)\d*[<>]&(?:\d+|-)(?=\s|[;|]|$)", "", cmd))
    # Reading/filtering this call's own redirected runner log is result plumbing, not another work unit.
    # A source-file cat/grep still makes the call mixed. No log content or shell expression is executed.
    logs = set(SH_REDIRECT_RX.findall(re.sub(r"\d*[<>]&\d+", "", cmd)))
    kinds = []
    for words in commands:
        words = list(words)
        if words[:1] == ["for"] and len(words) >= 3 and words[2] == "in":
            continue
        if words[:1] == ["do"]:
            words = words[1:]
        while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
            words.pop(0)
        words = shell_argv(words)
        if words and words[0].rsplit("/", 1)[-1] == "nohup":
            words = shell_argv(words[1:])
        if not words or words == ["done"]:
            continue
        name, args = words[0].rsplit("/", 1)[-1], words[1:]
        if name in ("bash", "sh", "zsh") and len(args) >= 2 and args[0] in ("-c", "-lc"):
            kinds.append(test_work_kind(args[1]) or "work")
            continue
        if name == "uv" and args[:1] == ["run"]:
            args = args[1:]
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("--project", "--directory", "--python", "--with") and args:
                    args.pop(0)
            if args:
                name, args = args[0].rsplit("/", 1)[-1], args[1:]
        runner = name == "pytest" or name == "run_tests.py"
        # Runners the maintained vocabulary misses: the companion's run_tests.sh, the pane's browser wrapper, the
        # common JS/Go/Rust runners. Recognised only by the argv that actually runs them, never by a mention.
        extra = name in EXTRA_RUNNERS or (name in ("bash", "sh", "zsh") and args[:1] != ["-c"]
                                         and bool(args) and args[0].rsplit("/", 1)[-1] in EXTRA_RUNNERS) \
            or (name == "npx" and args[:1] and args[0] in ("playwright", "jest", "vitest")) \
            or (name in ("go", "cargo") and args[:1] == ["test"])
        if PYTHON_RX.fullmatch(name):
            rest = list(args)
            while rest and rest[0].startswith("-") and rest[0] not in ("-m", "-c", "-"):
                flag = rest.pop(0)
                if flag in ("-X", "-W") and rest:
                    rest.pop(0)
            runner = bool(rest and (rest[0].rsplit("/", 1)[-1] == "run_tests.py" or
                rest[:2] in (["-m", "pytest"], ["-m", "py_compile"]) or
                rest[0].rsplit("/", 1)[-1] == "build_agent_kit.py" and "--check" in rest[1:]))
            extra = bool(rest and rest[0].rsplit("/", 1)[-1] in EXTRA_RUNNERS)
        elif name == "node":
            runner = "--test" in args and "-e" not in args and "--eval" not in args
        elif name == "npm":
            runner = bool(args and (args[0] == "test" or args[0] == "run" and len(args) > 1
                                   and (args[1] == "test" or args[1].startswith("test:"))))
        elif name == "build_agent_kit.py":
            runner = "--check" in args
        # Reuse the maintained runner vocabulary, but only after validating which argv actually runs it.
        vocabulary = "node --test" if runner and name == "node" else "npm test" if runner and name == "npm" \
            else " ".join([name, *args])
        if extra or runner and SH_TEST_RX.search(vocabulary):
            kinds.append("pure")
        elif name in ("tail", "cat", "grep", "rg"):
            rest = list(args)
            while rest and rest[0].startswith("-"):
                flag = rest.pop(0)
                if name == "tail" and flag in ("-n", "-c", "--lines", "--bytes") and rest:
                    rest.pop(0)
                elif name in ("grep", "rg") and flag in ("-e", "--regexp", "-f", "--file"):
                    kinds.append("work")  # extra pattern sources/complex grep forms stay other, not inferred
                    rest = []
                    break
            if name in ("grep", "rg") and rest:
                rest.pop(0)  # the one literal pattern; all remaining argv must be this call's logs
            if rest and not all(p in logs for p in rest):
                kinds.append("work")
        elif name not in ("set", "cd", "tee", "echo", "printf", "exit", "wait", "true", ":", "disown"):
            kinds.append("work")
    if "pure" not in kinds and "mixed" not in kinds:
        return ""
    return "pure" if all(k == "pure" for k in kinds) and "$(" not in cmd and "`" not in cmd else "mixed"


def shell_background(cmd: str) -> bool:
    """Unquoted shell '&', including nohup launches, not &&, FD duplication, quoted prose or heredoc bodies.

    Nohup alone changes signal handling, not scheduling: without '&' or a backend job it remains foreground.
    """
    bare = HEREDOC_RX.sub(lambda m: m[1] + " __OC_HEREDOC__ " + m[4], cmd)
    bare = re.sub(r"\d*[<>]&(?:\d+|-)", "", bare)
    # Keep quotes: a quoted '&' must not turn into a control operator.
    try:
        lex = shlex.shlex(bare, posix=False, punctuation_chars=";&|()\n")
        lex.whitespace_split = True
        if any(w == "&" for w in lex):
            return True
    except ValueError:
        pass
    commands, _ = shell_commands(cmd)
    for words in commands:
        if words[0].rsplit("/", 1)[-1] in ("bash", "sh", "zsh") and len(words) >= 3 \
                and words[1] in ("-c", "-lc") and shell_background(words[2]):
            return True
    return False


# @beacon[
#   id=oc-telemetry@refresh_work_kind,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Recognizes executed map-refresh wrapper argv through literal shell/env/timeout wrappers; setup/output plumbing stays with refreshes while mixed work remains other tools with a flag. Quoted mentions and dry runs never claim refresh runtime.,
# ]
def refresh_work_kind(cmd: str) -> str:
    """Executed map-refresh wrapper argv only; setup/output plumbing is not productive work."""
    commands, _ = shell_commands(re.sub(r"(?<!\S)\d*[<>]&(?:\d+|-)(?=\s|[;|]|$)", "", cmd))
    logs = set(SH_REDIRECT_RX.findall(re.sub(r"\d*[<>]&\d+", "", cmd)))
    kinds = []
    for words in commands:
        words = list(words)
        while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
            words.pop(0)
        words = shell_argv(words)
        if words and words[0].rsplit("/", 1)[-1] == "nohup":
            words = shell_argv(words[1:])
        if not words:
            continue
        name, args = words[0].rsplit("/", 1)[-1], words[1:]
        if name in ("bash", "sh", "zsh") and len(args) >= 2 and args[0] in ("-c", "-lc"):
            kinds.append(refresh_work_kind(args[1]) or "work")
            continue
        if name in ("bash", "sh", "zsh") or PYTHON_RX.fullmatch(name):
            if args:
                name, args = args[0].rsplit("/", 1)[-1], args[1:]
        if name in ("oc_map_refresh.sh", "oc_map_refresh.py") and "--dry-run" not in args:
            kinds.append("pure")
        elif name == "tail":
            files = [a for a in args if not a.startswith("-") and not a.isdigit()]
            if any(a not in logs for a in files):
                kinds.append("work")
        elif name not in ("set", "cd", "echo", "printf", "exit", "tee", "wait", "true", ":", "disown"):
            kinds.append("work")
    if not any(k in ("pure", "mixed") for k in kinds):
        return ""
    return "pure" if all(k == "pure" for k in kinds) and "$(" not in cmd and "`" not in cmd else "mixed"


# @beacon[
#   id=oc-telemetry@shell_join,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Recognizes literal foreground polling of an exact backend task/shell output identity, including sleep plus result reads; productive mixtures are flagged and never split, and arbitrary PID/log guesses never identify a test or refresh join.,
# ]
def shell_join(cmd: str) -> dict | None:
    """Pure output polling of an exact backend job identity; arbitrary PID/log guesses never identify a join."""
    commands, _ = shell_commands(cmd, include_summaries=True)
    jobs, mixed = set(), False
    for words in commands:
        name, args = words[0].rsplit("/", 1)[-1], words[1:]
        if name in ("cat", "tail", "head", "wc"):
            files = [w for w in args if not w.startswith("-") and not w.isdigit()]
            for path in files:
                found = re.search(r"/(?:tasks/([A-Za-z0-9_-]+)\.output|(sh_[A-Za-z0-9]+)\.out)$", path)
                if found:
                    jobs.add(next(g for g in found.groups() if g))
                else:
                    mixed = True
        elif name not in ("sleep", "cd", "echo", "printf", "set", "exit", "true", ":"):
            mixed = True
    if len(jobs) != 1:
        return None
    return {"wait_job": next(iter(jobs)), "wait_kind": "mixed" if mixed or "$(" in cmd or "`" in cmd else "pure"}


def task_refresh_link(part: dict) -> dict | None:
    """Read only a witnessed refresh task's retained stdout identity, never file times or arbitrary log paths."""
    path = part.get("background_output")
    if not path or part.get("refresh_work") != "pure":
        return None
    task = re.search(r"/tasks/([A-Za-z0-9_-]+)\.output$", path)
    if not task:
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as output:
            jobs = {m for line in output for m in re.findall(r"\bcarto-refresh-[A-Za-z0-9_-]+", line)}
    except OSError:
        return None
    return {"task": task[1], "job": next(iter(jobs))} if len(jobs) == 1 else None


# @beacon[
#   id=oc-telemetry@refresh_receipt,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Extracts daemon refresh identity and explicit lifetime timestamps from retained tool results; terminal updated_at is the daemon UTC terminal-payload clock, never a poll timestamp, and refused launches cannot adopt a conflicting job.,
# ]
def refresh_receipt(obj) -> dict | None:
    """Compact job identity and explicit daemon lifetime timestamps; never infer a finish from a poll's arrival."""
    if not isinstance(obj, dict):
        return None
    if obj.get("operation") == "beacon.map.refresh" and obj.get("success") is False:
        return None  # a refused launch can cite somebody else's conflicting job
    key = obj.get("job_id") or obj.get("id")
    if isinstance(key, str) and (key.startswith("carto-refresh-") or obj.get("kind") == "CARTO_REFRESH"):
        def at(*names):
            value = next((obj[n] for n in names if obj.get(n) is not None), None)
            if type(value) in (int, float) and 0 < value < float("inf"):
                return round(value if value > 100_000_000_000 else value * 1000)
            if isinstance(value, str):
                try:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    # NEXUS _carto_task_terminal_payload uses datetime.utcnow().isoformat().
                    return round((parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp() * 1000)
                except ValueError:
                    pass
            return None
        status = obj.get("status") or obj.get("state")
        terminal = status in ("completed", "completed_with_warnings", "succeeded", "failed", "cancelled", "error", "done")
        return {"job": key, "status": status, "start": at("started_at", "created_at"),
                "end": at("finished_at", "completed_at", "ended_at", *(["updated_at"] if terminal else []))}
    for value in obj.values():
        if isinstance(value, dict):
            found = refresh_receipt(value)
            if found:
                return found
    return None


def tool_execution_split(spans: dict) -> dict:
    """Exclusive tests/refresh/other of the tool union; tests then refresh own overlap, disclosed separately."""
    tests, other = span_ms(spans["tests"]), span_ms(spans["other"])
    refresh = spans.get("refresh", [])
    execution = span_ms(spans["tests"] + spans["other"] + refresh)
    refresh_ms = span_ms(subtract_spans(refresh, spans["tests"]))
    return {"tests": tests, "other": execution - tests - refresh_ms,
            "overlap_ms": tests + other + span_ms(refresh) - execution,
            **({"refresh": refresh_ms} if refresh else {})}


def tool_bucket(part: dict) -> str:
    return "tests" if part.get("test_work") == "pure" else "refresh" if part.get("refresh_work") == "pure" else "other"


# @beacon[
#   id=oc-telemetry@phase_step,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared OpenCode/Antigravity step measurement: tools retain their elapsed union and split executed tests, map refreshes and other tools (mixed shells flagged); pure seat waits become helpers only without concurrent own work. Buffered or missing clocks remain explicit.,
# ]
def phase_step(step: dict) -> dict:
    """[ap:H8JUSO] §2: created=request, reasoning=endpoints, tool ran=arguments complete, completed=tool finish.

    Own-tool/model intervals can overlap; helper-only waits never replace concurrent own work.
    Missing clocks are unknown (None), not zero. The remainder includes text, tails and unknown inside-step time.
    """
    c = step.get("clock") or {}
    if c.get("backend") == "antigravity":
        return agy_phase_step(step)
    start, end = c.get("created"), c.get("completed")
    flags = []
    spans = {key: [] for key in STEP_PHASES if key != "other"}
    tool_spans = {"tests": [], "refresh": [], "other": []}
    rec = {"idx": step["i"], "id": step.get("id"), "start": start, "end": end, "wall_ms": None,
           "ms": dict.fromkeys(STEP_PHASES), "shares": dict.fromkeys(STEP_PHASES), "flags": flags, "_spans": spans,
           "_tool_spans": tool_spans, "tool_execution": dict.fromkeys(("tests", "other", "overlap_ms"))}

    def stamp(t):
        return isinstance(t, (int, float)) and not isinstance(t, bool) and 0 < t < float("inf")

    if not stamp(start) or (end is not None and (not stamp(end) or end < start)):
        rec["start"] = start if stamp(start) else None
        rec["end"] = end if stamp(end) else None
        flags.append("missing_step_time")
        return rec
    if end is None:
        flags.append("incomplete")
        return rec
    rec["wall_ms"] = end - start
    parts = c.get("parts") or []
    reasoning = [p for p in parts if p["type"] == "reasoning"]
    tools = [p for p in parts if p["type"] == "tool"]

    def valid(p, a, b):
        x, y = p.get(a), p.get(b)
        return stamp(x) and stamp(y) and start <= x <= y <= end

    # Text parts commonly carry no time: streamed is NOT their first byte, so do not substitute it.
    first = parts[0].get("created") if parts else None
    if stamp(first) and start <= first <= end:
        spans["wait"] = [[start, first]]
    else:
        flags.append("missing_first_output")
    spans["thinking"] = [[p["created"], p["completed"]] for p in reasoning if valid(p, "created", "completed")]
    if any(not valid(p, "created", "completed") for p in reasoning):
        flags.append("missing_reasoning_time")
    spans["execution"] = [[p["ran"], p["completed"]] for p in tools if valid(p, "ran", "completed")
                          and not (p.get("helper_wait") == "pure" and not p.get("background_job"))]
    for part in tools:
        if valid(part, "ran", "completed") and not (part.get("helper_wait") == "pure" and not part.get("background_job")):
            tool_spans[tool_bucket(part)].append([part["ran"], part["completed"]])
    if any(part.get("test_work") == "mixed" for part in tools):
        flags.append("mixed_test_work")
    if any(part.get("refresh_work") == "mixed" for part in tools):
        flags.append("mixed_refresh_work")
    rec["tool_execution"] = tool_execution_split(tool_spans)
    helper_spans = [[p["ran"], p["completed"]] for p in tools if valid(p, "ran", "completed")
                    and p.get("helper_wait") == "pure" and not p.get("background_job")]
    if any(p.get("helper_wait") == "mixed" for p in tools):
        flags.append("mixed_helper_wait")
    tool_inputs_ok = all(valid(p, "created", "ran") for p in tools)
    if not tool_inputs_ok or any(not valid(p, "ran", "completed") for p in tools):
        flags.append("missing_tool_time")
    if len(tools) > 1 and not reasoning:
        flags.append("unseparable")
    elif tools and tool_inputs_ok and "missing_reasoning_time" not in flags:
        a = max(p["completed"] for p in reasoning) if reasoning else min(p["created"] for p in tools)
        b = max(p["ran"] for p in tools)
        if b >= a:
            spans["writing"] = [[a, b]]
        else:
            flags.append("interleaved_reasoning")
    spans["helpers"] = subtract_spans(helper_spans, [x for xs in spans.values() for x in xs])
    rec["ms"] = {key: span_ms(xs) for key, xs in spans.items()}
    covered = span_ms([x for xs in spans.values() for x in xs])
    rec["ms"]["other"] = end - start - covered
    rec["overlap_ms"] = sum(rec["ms"].values()) - rec["wall_ms"]
    for key, unknown in (("wait", "missing_first_output" in flags),
                         ("thinking", "missing_reasoning_time" in flags),
                         ("writing", any(f in flags for f in ("unseparable", "missing_reasoning_time",
                                                              "interleaved_reasoning")) or not tool_inputs_ok),
                         ("execution", "missing_tool_time" in flags)):
        if unknown:
            rec["ms"][key] = None
    rec["shares"] = {key: v / rec["wall_ms"] if v is not None and rec["wall_ms"] else None
                     for key, v in rec["ms"].items()}
    return rec


# @beacon[
#   id=oc-telemetry@agy_phase_step,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Measures one Antigravity model invocation from the host's hook clocks: wall = PreInvocation→PostInvocation, tools PreToolUse→PostToolUse split into tests/refresh/other with pure seat waits as helpers (never over own work); wait, thinking and writing stay unsplit. Copy counted hooks.bin coverage and partial flags into the measured record without discarding readable evidence. Backgrounded native commands remain in background_work; missing Post or step end stays incomplete, never extrapolated.,
# ]
def agy_phase_step(step: dict) -> dict:
    """Keep hook coverage and partial flags beside the unchanged invocation and tool arithmetic."""
    c = step.get("clock") or {}
    start, end = c.get("created"), c.get("completed")
    flags = list(dict.fromkeys(["agy_model_unsplit", *c.get("flags", [])]))
    spans = {key: [] for key in STEP_PHASES if key != "other"}
    tool_spans = {"tests": [], "refresh": [], "other": []}
    rec = {"idx": step["i"], "id": step.get("id"), "backend": "antigravity", "generation": c.get("generation"),
           "start": start, "end": end, "wall_ms": None, "ms": dict.fromkeys(STEP_PHASES),
            "shares": dict.fromkeys(STEP_PHASES), "flags": flags, "_spans": spans, "_tool_spans": tool_spans,
            **({"hook_coverage": c["hook_coverage"]} if "hook_coverage" in c else {}),
           "tool_execution": dict.fromkeys(("tests", "other", "overlap_ms"))}

    def stamp(t):
        return type(t) in (int, float) and 0 < t < float("inf")

    if not stamp(start) or (end is not None and (not stamp(end) or end < start)):
        rec.update(start=start if stamp(start) else None, end=end if stamp(end) else None)
        flags.append("missing_step_time")
        return rec
    if end is None:
        flags.append("incomplete")
        return rec
    rec["wall_ms"] = end - start
    helper_spans = []
    for part in (p for p in c.get("parts") or [] if p.get("type") == "tool"):
        a, b = part.get("ran"), part.get("completed")
        if stamp(a) and stamp(b) and start <= a <= b <= end:
            if part.get("helper_wait") == "pure" and not part.get("background_job"):
                helper_spans.append([a, b])
            else:
                spans["execution"].append([a, b])
                tool_spans[tool_bucket(part)].append([a, b])
        elif part.get("background_job") and stamp(a) and start <= a <= end and b is None:
            continue
        elif "missing_tool_time" not in flags:
            flags.append("missing_tool_time")
        for key, flag in (("helper_wait", "mixed_helper_wait"), ("test_work", "mixed_test_work"),
                          ("refresh_work", "mixed_refresh_work")):
            if part.get(key) == "mixed" and flag not in flags:
                flags.append(flag)
    rec["tool_execution"] = tool_execution_split(tool_spans)
    spans["helpers"] = subtract_spans(helper_spans, spans["execution"])
    rec["ms"] = {key: span_ms(xs) for key, xs in spans.items()}
    rec["ms"]["other"] = end - start - span_ms([x for xs in spans.values() for x in xs])
    rec["overlap_ms"] = sum(rec["ms"].values()) - rec["wall_ms"]
    for key in ("wait", "thinking", "writing"):
        rec["ms"][key] = None
    if "missing_tool_time" in flags:
        rec["ms"]["execution"] = None
    rec["shares"] = {k: v / rec["wall_ms"] if v is not None and rec["wall_ms"] else None for k, v in rec["ms"].items()}
    return rec


def phase_flag_names(steps_or_counts) -> dict:
    """The flag table a total counts: OpenCode's, plus Antigravity's when such a step (or a session row whose counts
    hold one of its flags) is in it."""
    names = dict(PHASE_FLAGS)
    items = list(steps_or_counts)
    if any(r.get("backend") == "antigravity" or any(f in (r.get("counts") or {}) for f in AGY_PHASE_FLAGS)
           for r in items):
        names.update(AGY_PHASE_FLAGS)
    return names


def phase_totals(steps: list[dict], background: list | None = None, occupied: list | None = None) -> dict:
    """Elapsed unions: blocking helper-only time plus matched background waits in gaps; unmatched gaps stay idle.

    Active = wall minus helpers and idle, including inside-step unknown/text/tails. Model/tool overlap stays explicit.
    A matched completion can extend the observed wall past the last step, but never past a requested window.
    """
    done = [r for r in steps if r["wall_ms"] is not None]
    start = min((r["start"] for r in done), default=None)
    end = max((r["end"] for r in done), default=None)
    if end is not None and background:
        end = max(end, max(b for _a, b in background))
    wall = end - start if start is not None else 0
    spans = {key: [x for r in done for x in r["_spans"].get(key, [])] for key in STEP_PHASES if key != "other"}
    own_work = [x for k in ("wait", "thinking", "writing", "execution") for x in spans.get(k, [])]
    spans["helpers"] = subtract_spans(spans["helpers"], own_work)
    blocking = span_ms(spans["helpers"])
    occupied = occupied if occupied is not None else [[r["start"], r["end"]] for r in done]
    gaps = subtract_spans([[start, end]], occupied) if start is not None else []
    bg = subtract_spans(gaps, subtract_spans(gaps, background or []))
    spans["helpers"] += bg
    spans["idle"] = subtract_spans(gaps, bg)
    ms = {key: span_ms(xs) for key, xs in spans.items()}
    ms["other"] = wall - span_ms([x for xs in spans.values() for x in xs])
    flag_names = phase_flag_names(steps)
    counts = {flag: sum(flag in r["flags"] for r in steps) for flag in flag_names
              if flag not in ("unmatched_background_test", "mixed_background_test", "mixed_refresh_work", "unmatched_background_refresh", "mixed_background_wait")
              or any(flag in r["flags"] for r in steps)}
    active = wall - ms["helpers"] - ms["idle"]
    tool_spans = {k: [x for r in done for x in r.get("_tool_spans", {}).get(k, [])] for k in ("tests", "refresh", "other")}
    return {"start": start, "end": end, "wall_ms": wall, "ms": ms,
            "tool_execution": tool_execution_split(tool_spans),
            "shares": {key: v / wall if wall else None for key, v in ms.items()},
            "active_ms": active, "active_shares": {k: v / active if active and k not in ("helpers", "idle") else None
                                                    for k, v in ms.items()},
            "helper_wait_ms": {"blocking": blocking, "background": span_ms(bg)},
            "overlap_ms": sum(ms.values()) - wall, "steps": len(steps), "completed": len(done), "counts": counts}


def phase_window(own: list[dict], since: int | None = None, until: int | None = None) -> list[dict]:
    """The assistant steps whose request started in [since, until) (request start = its created clock, else the
    message time): the one selection behind --phases --since/--until and the pane's per-run phase lines."""
    def at(step):
        c = step.get("clock") or {}
        return c.get("request_started") or c.get("created") or step["t"]
    return [step for step in own if step["k"] == "assistant"
             and (since is None or at(step) >= since) and (until is None or at(step) < until)]


# @beacon[
#   id=oc-telemetry@phase_measure,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=CLI/pane funnel: blocking tools split tests/refresh/other, explicit joins and refresh polls split from separate concurrent job clocks, and incomplete/mixed/unmatched runs stay flagged. Each step's test_side (test_side_of) is stamped and summed per side as total.test_side. Existing model/wall/helper accounting is retained; pure successful seat waits still claim only no-step gaps.,
# ]
def phase_measure(own: list[dict], since: int | None = None, until: int | None = None) -> tuple[list[dict], dict]:
    """One CLI/pane funnel: test/refresh lifetimes split blocking joins from separate concurrent clocks.

    Seat waits retain their successful-receipt/gaps-only rule. Tests include red exits and require an observed
    terminal receipt (an unknown exit code stays unknown). Dispatch→notification is elapsed time, not CPU time.
    Launch and wake must be in this window; no completion timestamp is inferred from polling or current time.
    """
    selected = phase_window(own, since, until)
    jobs = {}
    for step in selected:
        for part in (step.get("clock") or {}).get("parts") or []:
            if part.get("helper_wait") == "pure" and part.get("background_job") and part.get("completed"):
                jobs[part["background_job"]] = part["completed"]
    bg = []
    for step in own:
        wake = step.get("wake") or {}
        a, b = jobs.get(wake.get("shellID")), step["t"]
        if a and b >= a and wake.get("state") == "completed" and wake.get("exit") == 0 \
                and (until is None or b < until):
            bg.append([a, b])
    measured = [phase_step(step) for step in selected]
    horizon = max([r["end"] for r in measured if r["wall_ms"] is not None] + [b for _a, b in bg], default=0)
    occupied = [[r["start"], r["end"] or horizon] for r in measured if r["start"] is not None]
    work = background_work(own, selected, measured, until)
    total = phase_totals(measured, bg, occupied)
    total.update(work)
    total["test_side"] = test_side_totals(selected, measured)
    return measured, total


# @beacon[
#   id=oc-telemetry@background_work,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Pairs background tests/refreshes to shell/native or timestamped daemon receipts; explicit task joins and refresh polls split blocking intervals from concurrent runtime without changing execution totals. Unioned clocks retain per-run witnesses; unmatched/mixed/unfinished launches stay flagged, never extrapolated.,
# ]
def background_work(own: list[dict], selected: list[dict], measured: list[dict], until: int | None) -> dict:
    """Witnessed lifetimes, minus blocking launch/join/poll intervals belonging to that same job.

    Raw '&' identifies no child finish. A daemon job needs an explicit terminal timestamp, not the poll's time.
    Helpers' suites remain on their own session, never charged again to their parent's helper wait.
    """
    receipts, daemon, links = {}, {}, []
    for step in own:
        wake = step.get("wake") or {}
        key, at = wake.get("shellID"), step.get("t")
        if key and type(at) in (int, float) and 0 < at < float("inf") and (until is None or at < until) \
                and wake.get("state") in ("completed", "failed"):
            receipts.setdefault(key, []).append((at, wake.get("exit") if type(wake.get("exit")) is int else None))
        for part in (step.get("clock") or {}).get("parts") or []:
            job = part.get("refresh_receipt") or {}
            end, observed = job.get("end"), part.get("completed")
            if part.get("refresh_link") and observed and (until is None or observed < until):
                links.append(((step.get("clock") or {}).get("generation"), part["refresh_link"]))
            if job.get("job") and observed and (until is None or observed < until):
                daemon[job["job"]] = job
            if job.get("job") and end and observed and end <= observed and (until is None or observed < until) \
                    and job.get("status") in ("completed", "completed_with_warnings", "succeeded", "failed", "cancelled", "error", "done"):
                receipts.setdefault(job["job"], []).append((end, None))
    launches = []
    for step in selected:
        for part in (step.get("clock") or {}).get("parts") or []:
            category = "tests" if part.get("test_work") else "refresh" if part.get("refresh_work") else None
            if not category:
                continue
            marker = part.get("background_test" if category == "tests" else "background_refresh")
            key, start = part.get("background_job"), part.get("ran")
            job = part.get("refresh_receipt") or {}
            shell_key = key
            if category == "refresh" and part.get("refresh_detached") and part.get("refresh_wrapper_job"):
                key = part["refresh_wrapper_job"]
                start = (daemon.get(key) or {}).get("start")
                marker = True
            if category == "refresh" and key:
                linked = {link["job"] for gen, link in links if key == link["task"] or key.startswith(f"{gen}:{link['task']}:")}
                if not linked and part.get("background_output") and key in receipts:
                    # Retained task stdout identifies the daemon job even when an agent only tailed its last lines.
                    # No file mtime or poll time enters the clock. Missing output means identity remains unknown.
                    link = task_refresh_link(part)
                    if link:
                        linked.add(link["job"])
                if len(linked) == 1:
                    key = next(iter(linked))
                    start = (daemon.get(key) or {}).get("start")
            if part.get("refresh_launch") and job.get("job"):
                key = job["job"]
                start = (daemon.get(key) or job).get("start")
                marker = True
            if marker or key:
                launches.append((step, part, category, key, start, marker, shell_key))
    out = {}
    for category, field in (("tests", "background_tests"), ("refresh", "background_refreshes")):
        runs, spans, blocked, elapsed = [], [], [], []
        for step, part, cat, key, start, marker, shell_key in launches:
            if cat != category:
                continue
            ends = sorted(set(receipts.get(key, [])), key=lambda x: (x[0], x[1] is None, str(x[1]))) if key else []
            ends = [(at, code) for at, code in ends if type(start) in (int, float) and start > 0 and at >= start
                    and (until is None or at < until) and not (cat == "refresh" and key == shell_key and code in (3, 5))]
            mixed = part.get("test_work" if cat == "tests" else "refresh_work") != "pure"
            unique = key and sum(k == key for _s, _p, _c, k, _a, _m, _sh in launches) == 1
            matched = not mixed and marker != "detached_shell" and unique and bool(ends)
            end = ends[0][0] if matched else None
            run = {"idx": step["i"], "job": key, "start": start, "end": end,
                   "exit": ends[0][1] if matched else None, "ms": None,
                   "status": "matched" if matched else "mixed" if mixed else "unmatched"}
            if cat == "refresh":
                run["clock"] = "daemon_terminal_timestamp" if key in daemon else "wrapper_notification"
                if shell_key and shell_key != key:
                    shell_end = min(receipts.get(shell_key, []), default=(None, None), key=lambda p: p[0])
                    run.update(shell_job=shell_key, shell_end=shell_end[0], shell_exit=shell_end[1])
            runs.append(run)
            if not matched:
                flag = "mixed_background_test" if cat == "tests" and mixed else \
                    "unmatched_background_test" if cat == "tests" else "unmatched_background_refresh"
                rec = next(r for s, r in zip(selected, measured) if s is step)
                if flag not in rec["flags"]:
                    rec["flags"].append(flag)
            full, joins = [[start, end]] if matched else [], []
            for s, rec in zip(selected, measured):
                if rec["wall_ms"] is None:
                    continue
                for p in (s.get("clock") or {}).get("parts") or []:
                    wait = p.get("wait_job")
                    task_match = wait and shell_key and shell_key.startswith(f"{p.get('wait_generation')}:{wait}:")
                    same = p is part or p.get("refresh_poll") == key or task_match or wait == key
                    a, b = p.get("ran"), p.get("completed")
                    if not same or type(a) not in (int, float) or type(b) not in (int, float):
                        continue
                    if p.get("wait_kind") == "mixed":
                        if "mixed_background_wait" not in rec["flags"]:
                            rec["flags"].append("mixed_background_wait")
                        continue
                    interval = subtract_spans(full, subtract_spans(full, [[a, b]]))
                    joins += interval
                    if wait and not mixed and unique and marker != "detached_shell":
                        call_span = subtract_spans([[a, b]], subtract_spans([[a, b]], rec["_spans"]["execution"]))
                        rec["_tool_spans"]["other"] = subtract_spans(rec["_tool_spans"]["other"], call_span)
                        rec["_tool_spans"][category] += call_span
                        rec["tool_execution"] = tool_execution_split(rec["_tool_spans"])
            if not matched:
                continue
            concurrent = subtract_spans(full, joins)
            spans += concurrent
            blocked += joins
            elapsed += full
            run.update(ms=span_ms(concurrent), blocking_ms=span_ms(joins), elapsed_ms=end - start)
        if runs:
            ms = span_ms(spans)
            steps = [[r["start"], r["end"]] for r in measured if r["wall_ms"] is not None]
            tools = [s for r in measured for s in r["_spans"].get("execution", [])]
            out[field] = {"ms": ms, "blocking_ms": span_ms(blocked), "elapsed_ms": span_ms(elapsed),
                "matched": sum(r["status"] == "matched" for r in runs), "unmatched": sum(r["status"] != "matched" for r in runs),
                "overlap_with_steps_ms": ms - span_ms(subtract_spans(spans, steps)),
                "overlap_with_tools_ms": ms - span_ms(subtract_spans(spans, tools)), "runs": runs}
    return out


def phase_sum(rows: list[dict]) -> dict:
    """Summed session time (NOT program elapsed); concurrent test clocks stay separate from blocking phases."""
    wall = sum(r["wall_ms"] for r in rows)
    keys = STEP_PHASES
    ms = {key: sum(r["ms"].get(key, 0) for r in rows) for key in keys}
    active = sum(r["active_ms"] for r in rows)
    background = {field: [r[field] for r in rows if field in r] for field in ("background_tests", "background_refreshes")}
    return {**{field: {k: sum(r[k] for r in values) for k in (
                "ms", "blocking_ms", "elapsed_ms", "matched", "unmatched", "overlap_with_steps_ms", "overlap_with_tools_ms")}
               for field, values in background.items() if values},
            "wall_ms": wall, "ms": ms, "shares": {key: v / wall if wall else None for key, v in ms.items()},
            "tool_execution": {k: sum((r.get("tool_execution") or {}).get(k, 0) for r in rows)
                               for k in ("tests", "other", "overlap_ms", "refresh")
                               if k != "refresh" or any("refresh" in r.get("tool_execution", {}) for r in rows)},
            "active_ms": active, "active_shares": {k: v / active if active and k not in ("helpers", "idle") else None
                                                    for k, v in ms.items()},
            "helper_wait_ms": {k: sum(r["helper_wait_ms"][k] for r in rows) for k in ("blocking", "background")},
            "test_side": {k: sum((r.get("test_side") or {}).get(k, 0) for r in rows)
                          for k in (f"{s}_{u}" for s in ("test", "mixed", "product") for u in ("ms", "steps"))},
            "overlap_ms": sum(r["overlap_ms"] for r in rows), "steps": sum(r["steps"] for r in rows),
            "completed": sum(r["completed"] for r in rows),
            "counts": {key: sum(r["counts"].get(key, 0) for r in rows)
                       for key in phase_flag_names(rows)
                       if key not in ("unmatched_background_test", "mixed_background_test", "mixed_refresh_work", "unmatched_background_refresh", "mixed_background_wait")
                       or any(key in r["counts"] for r in rows)}}


# @beacon[
#   id=oc-telemetry@phase_program_targets,
#   slice_labels=opc-basic,opc-room-api,
#   kind=ast,
#   comment=Select one program's sessions strictly by sessions.program via Room.sessions_overlapping union Room.running_sessions when since/until is supplied (else inv.program), raising Room errors via _unwrap_room_items/_unwrap_room_page with zero hasattr guards, empty fallbacks, or parent walks.,
# ]
def phase_program_targets(
    inv: Inventory,
    prog: str,
    *,
    since: int | None = None,
    until: int | None = None,
) -> list[dict]:
    """Program members strictly by sessions.program (windowed via Room.sessions_overlapping union Room.running_sessions when bounded)."""
    handle = f"[ap:{prog}]" if re.fullmatch(r"[0-9A-Z]{6}", prog.strip()) else norm_handle(prog)
    if since is None and until is None:
        return sorted(inv.program(handle), key=lambda s: (s["created"], s["sid"]))
    room = inv.room
    if room is None:
        raise RuntimeError(f"phase_program_targets({handle}): Inventory has no Room reader")
    until_s = float(until) / 1000.0 if until is not None else float(time.time())
    if since is not None:
        since_s = float(since) / 1000.0
    else:
        p_ans = room.program(handle, live=False)
        if not isinstance(p_ans, dict) or not p_ans.get("ok") or not isinstance(p_ans.get("data"), dict):
            raise _room_error(p_ans, f"Room.program({handle})")
        st_at = p_ans["data"].get("started_at")
        since_s = float(st_at) if isinstance(st_at, (int, float)) and not isinstance(st_at, bool) else 0.0
    if since_s > until_s:
        since_s = until_s
    pkind = inv.program_kind(handle)
    by_id: dict[str, dict[str, Any]] = {}
    for item in _unwrap_room_items(
        room.running_sessions(program=handle, live=False),
        f"Room.running_sessions(program={handle})",
    ):
        st_at = item.get("started_at")
        if until is None or not isinstance(st_at, (int, float)) or float(st_at) <= until_s:
            by_id[item["id"]] = inv._session_row(item, program_kind=pkind)
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        items, has_more, next_cursor = _unwrap_room_page(
            room.sessions_overlapping(since_s, until_s, program=handle, limit=200, cursor=cursor),
            f"Room.sessions_overlapping(program={handle})",
        )
        for item in items:
            if item["id"] not in by_id:
                by_id[item["id"]] = inv._session_row(item, program_kind=pkind)
        if not has_more:
            break
        if not next_cursor or next_cursor in seen_cursors:
            raise RuntimeError(f"Room.sessions_overlapping(program={handle}): has_more=True without valid next_cursor")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return sorted(by_id.values(), key=lambda s: (s["created"], s["sid"]))


# @beacon[
#   id=oc-telemetry@phase_run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Role-independent CLI phase_measure totals over Room targets and engine decoders (opencode_records, agy_records; Claude reports phases unavailable). Roles and program_kind come strictly from Room (not recorded when absent); calls=True preserves step_calls for oc_optimizer.digest.,
# ]
def phase_run(inv: Inventory, targets: list[dict], use_cache: bool = False, since: int | None = None,
              until: int | None = None, role: str | None = None, calls: bool = False) -> dict:
    """Every role, read-only over Room + engine decoders; Claude reports phases unavailable."""
    sessions, unsupported, problems = [], [], []
    read_errors = (
        RuntimeError, OSError, ValueError, TypeError, AttributeError, KeyError,
        claude_records.ClaudeRecordError, agy_records.AgyRecordError, opencode_records.OpenCodeReadError,
    )
    for s in targets:
        engine = s.get("engine") or s.get("backend")
        if engine == "claude":
            unsupported.append({"sid": s["sid"], "reason": "phases unavailable"})
            continue
        try:
            loaded, _how = load_steps(inv, s, use_cache)
            own = own_steps(s, loaded)
        except (claude_records.CopyUnavailableError, agy_records.CopyUnavailableError) as e:
            unsupported.append({"sid": s["sid"], "reason": str(e)[:200]})
            continue
        except read_errors as e:
            problems.append({"sid": s["sid"], "error": str(e)[:200]})
            continue
        ctx = analyze_session(s, loaded)["ctx"]
        found_role, source = session_role(s, ctx)
        found_role = found_role or "not recorded"
        if role and found_role != role:
            continue
        selected = phase_window(own, since, until)
        if not selected:
            continue
        measured, summary = phase_measure(own, since, until)
        sessions.append({"sid": s["sid"], "title": s.get("title") or s["sid"], "role": found_role,
                         "role_source": source or None,
                         "program_kind": s.get("program_kind") or "not recorded",
                         "row": s.get("row"), "socket": ctx.get("socket") or None,
                         "socket_title": None,
                         **({"backend": "antigravity", "method": AGY_PHASE_NOTE}
                             if engine == "antigravity" else {}),
                         **summary, "step_details": [{k: v for k, v in r.items() if not k.startswith("_")} for r in measured],
                         **({"step_calls": [step.get("calls") or [] for step in phase_window(own, since, until)]} if calls else {})})
    starts = [r["start"] for r in sessions if r["start"] is not None]
    ends = [r["end"] for r in sessions if r["end"] is not None]
    return {"sessions": sessions, "total": phase_sum(sessions),
            "elapsed_ms": max(ends) - min(starts) if starts else None,
            "by_role": {r: phase_sum([s for s in sessions if s["role"] == r]) for r in sorted({s["role"] for s in sessions})},
            "unsupported": unsupported, "problems": problems}


def _cap_line(omitted: int, *, flag: str = "--all", noun: str = "") -> str | None:
    if isinstance(omitted, bool):
        raise ValueError(f"omitted must be an int, not bool (got {omitted!r})")
    if omitted <= 0:
        return None
    noun_text = (noun or "").strip()
    flag_text = (flag or "").strip()
    head = f"+{omitted} more {noun_text}" if noun_text else f"+{omitted} more"
    return f"{head} · {flag_text}" if flag_text else head


def _cap_list(
    items: Iterable[Any],
    limit: int | None,
    *,
    flag: str = "--all",
    noun: str = "",
    tail: bool = False,
) -> tuple[list[Any], str | None]:
    rows = list(items)
    if limit is None:
        return rows, None
    if isinstance(limit, bool) or limit < 0:
        raise ValueError(f"limit must be >= 0 or None (got {limit!r})")
    if len(rows) <= limit:
        return rows, None
    shown = [] if limit == 0 else (rows[-limit:] if tail else rows[:limit])
    return shown, _cap_line(len(rows) - len(shown), flag=flag, noun=noun)


# @beacon[
#   id=oc-telemetry@phase_report,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Format --phases text report: phase table, session/role rows, and optional --full step pins bounded via local cap helpers (newest 25 steps for one session; newest 10 steps across newest 10 sessions for a program; newest 10 unavailable; --all uncaps).,
# ]
def phase_report(res: dict, full: bool = False, *, show_all: bool = False) -> list[str]:
    """Blocking phases and separate concurrent background test clocks; session/role rows and optional step pins."""
    total = res["total"]
    labels = STEP_PHASES

    def values(r):
        parts = []
        for k in labels:
            value = f"{minutes(r['ms'].get(k, 0), 1)} ({100 * r['ms'].get(k, 0) / r['wall_ms']:.1f}%)" \
                if r["wall_ms"] and r["ms"].get(k, 0) is not None else "—"
            if k == "execution" and "tool_execution" in r:
                value += f" [tests {minutes(r['tool_execution']['tests'], 1)}; " + (
                    f"refresh {minutes(r['tool_execution']['refresh'], 1)}; " if "refresh" in r["tool_execution"] else "") \
                    + f"other {minutes(r['tool_execution']['other'], 1)}]"
            parts.append(value)
        if "background_tests" in r:
            parts.append(background_test_text(r["background_tests"]))
        if "background_refreshes" in r:
            parts.append(background_test_text(r["background_refreshes"], "refreshes"))
        return " · ".join(parts)

    def counts(r):
        c = r["counts"]
        missing = ", ".join(f"{k}={v}" for k, v in c.items() if v and k != "unseparable")
        return f"{r['completed']}/{r['steps']} complete · unseparable={c['unseparable']}" + (f" · {missing}" if missing else "")

    lines = ["Stream/tool phases · whole steps selected by request start [since, until); no clock extrapolation",
             f"Wall: {minutes(total['wall_ms'], 1)} min summed session time · elapsed: {minutes(res['elapsed_ms'], 1)} min",
             f"Active: {minutes(total['active_ms'], 1)} min (wall minus helper waits and idle gaps; includes inside-step other)",
             f"{'phase':<25} {'minutes':>8} {'share of wall':>14} {'share of active':>16}"]
    for key, name in labels.items():
        share = total["shares"][key]
        active_share = total["active_shares"][key]
        lines.append(f"{name:<25} {minutes(total['ms'][key], 1):>8} {f'{100 * share:.1f}%' if share is not None else '—':>14} "
                     f"{f'{100 * active_share:.1f}%' if active_share is not None else '—':>16}")
        if key == "execution":
            for k, label in (("tests", "  tests"), ("refresh", "  map refreshes"), ("other", "  other tools")):
                if k not in total["tool_execution"]:
                    continue
                v = total["tool_execution"][k]
                wall_share = f"{100 * v / total['wall_ms']:.1f}%" if total["wall_ms"] else "—"
                active_share = f"{100 * v / total['active_ms']:.1f}%" if total["active_ms"] else "—"
                lines.append(f"{label:<25} {minutes(v, 1):>8} {wall_share:>14} {active_share:>16}")
    side = total.get("test_side") or {}
    if side:
        lines.append(f"Test & fixture work (model steps by the paths their tools touched; a proxy): test-side "
                     f"{minutes(side['test_ms'], 1)} min in {side['test_steps']} steps · mixed product+test "
                     f"{minutes(side['mixed_ms'], 1)} min in {side['mixed_steps']} · product only "
                     f"{minutes(side['product_ms'], 1)} min in {side['product_steps']}")
    lines += [counts(total),
              f"Helpers: blocking {minutes(total['helper_wait_ms']['blocking'], 1)} min · "
              f"background idle {minutes(total['helper_wait_ms']['background'], 1)} min (matched successful shellID wakeups only).",
              f"Overlap: {minutes(total['overlap_ms'], 2)} min (tools may run while later calls stream; shares are non-exclusive).",
              "Idle = unmatched inter-step gaps. Other = inside-step tails, text and unknown time. Missing totals are lower bounds.",
              "Helpers exclude concurrent own work; mixed wait/work shells remain tools and are flagged, never guessed.",
              "Unseparable = multiple calls without reasoning: observed wait may include buffered writing; no split guessed.",
              "Session / role · wall / active min · wait / thinking / writing / execution / helpers / idle / other min (wall share)"]
    if any(s.get("backend") == "antigravity" for s in res["sessions"]):
        lines.append(AGY_PHASE_NOTE)
    lines.append(f"Tools split: pure executed test runners vs other tools; mixed test/work shells stay other and are flagged. "
                 f"Tests own concurrent test/other tool wall time ({minutes(total['tool_execution']['overlap_ms'], 2)} min overlap); "
                 + ("tests + refresh + other = tool elapsed union, not summed process/CPU time."
                    if "refresh" in total["tool_execution"] else "tests + other = tool elapsed union, not summed process/CPU time."))
    if "refresh" in total["tool_execution"] or "background_tests" in total or "background_refreshes" in total:
        lines.append("Tests/refresh inside tools are blocking call time; explicit joins and job-status polls count there. "
                     "Background clocks exclude those matched waited intervals and never add to blocking/active time.")
    if "background_tests" in total:
        lines.append(background_test_text(total["background_tests"]))
    if "background_refreshes" in total:
        lines.append(background_test_text(total["background_refreshes"], "refreshes"))
    expanded_sids: set[str] | None = None
    omitted_step_sessions = 0
    step_cap: int | None = None
    if full:
        multi = len(res["sessions"]) > 1
        if not show_all and multi and len(res["sessions"]) > DEFAULT_PROGRAM_FULL_SESSIONS:
            expanded_sids = {s["sid"] for s in res["sessions"][-DEFAULT_PROGRAM_FULL_SESSIONS:]}
            omitted_step_sessions = len(res["sessions"]) - len(expanded_sids)
        step_cap = None if show_all else (DEFAULT_PROGRAM_FULL_STEPS if multi else DEFAULT_FULL_STEPS)
    for s in res["sessions"]:
        lines.append(f"{s['sid']} · {s['role']} · {minutes(s['wall_ms'], 1)} / {minutes(s['active_ms'], 1)} · {values(s)} · {counts(s)}")
        if full and (expanded_sids is None or s["sid"] in expanded_sids):
            shown_steps, more_steps = _cap_list(
                s["step_details"], step_cap, flag="--all", noun="earlier steps", tail=True
            )
            if more_steps:
                lines.append(f"  {more_steps}")
            for step in shown_steps:
                pin = f"#{step['idx']}"
                lines.append(f"  {pin} {hms(step['start'])}–{hms(step['end'])} · "
                             f"{minutes(step['wall_ms'], 2)} min · {values(step)}"
                             + (" · ⚑ " + ", ".join(step["flags"]) if step["flags"] else ""))
    if full and omitted_step_sessions:
        more_sess = _cap_line(omitted_step_sessions, flag="--all", noun="earlier sessions without step pins")
        if more_sess:
            lines.append(more_sess)
    lines.append("By role (summed session time):")
    for role, r in res["by_role"].items():
        lines.append(f"  {role} · {minutes(r['wall_ms'], 1)} / {minutes(r['active_ms'], 1)} · {values(r)} · {counts(r)}")
    for flag, n in total["counts"].items():
        if n:
            lines.append(f"⚑ {flag} ({n} steps): {({**PHASE_FLAGS, **AGY_PHASE_FLAGS}).get(flag, flag)}")
    if res["unsupported"]:
        lines.append(f"Unavailable: {len(res['unsupported'])} session(s) report phases unavailable (--full lists them).")
        if full:
            shown_unavail, more_unavail = _cap_list(
                res["unsupported"], None if show_all else DEFAULT_FULL_UNAVAILABLE,
                flag="--all", noun="unavailable",
            )
            for r in shown_unavail:
                lines.append(f"  unavailable · {r['sid']} · {r['reason']}")
            if more_unavail:
                lines.append(f"  {more_unavail}")
    if not total["steps"]:
        lines.append("(no recorded steps in this selection)" if res["unsupported"] else "(no OpenCode steps in this selection)")
    for r in res["problems"]:
        lines.append(f"unreadable · {r['sid']} · {r['error']}")
    return lines


def background_test_text(bg: dict, kind: str = "tests") -> str:
    """The same concurrent clock wording for CLI and both pane backends; never a blocking-time share."""
    return (f"{kind} in background {minutes(bg['ms'], 1)}m concurrent · {bg['matched']} matched, {bg['unmatched']} unmatched"
            f" · waited {minutes(bg['blocking_ms'], 1)}m (already in blocking tools)"
            f" · overlaps steps {minutes(bg['overlap_with_steps_ms'], 1)}m/tools {minutes(bg['overlap_with_tools_ms'], 1)}m"
            " · witnessed elapsed, not CPU time; background excludes matched blocking launch/join/polls")


def pane_tool_split(total: dict) -> str:
    tools = total["tool_execution"]
    return (f" (tests {pane_minutes(tools['tests'])}m; "
            + (f"refresh {pane_minutes(tools['refresh'])}m; " if "refresh" in tools else "")
            + f"other {pane_minutes(tools['other'])}m)")


def pane_background_parts(total: dict) -> list[str]:
    return [f"{kind} in background {pane_minutes(total[field]['ms'])}m concurrent"
            + (f" ({total[field]['unmatched']} unmatched)" if total[field]['unmatched'] else "")
            for kind, field in (("tests", "background_tests"), ("refreshes", "background_refreshes")) if field in total]


def pane_background_full(total: dict) -> str:
    return "".join(f" · {background_test_text(total[field], kind)}" for kind, field in (
        ("tests", "background_tests"), ("refreshes", "background_refreshes")) if field in total) \
        + (f" · blocking map refreshes {minutes(total['tool_execution']['refresh'], 1)} min" if "refresh" in total["tool_execution"] else "")


# ---------------------------------------------------------------------------------------------- the pane's phase lines
#
# The Transcription Pane's program views show, for GPT and Claude sessions, one more line under each run's: that run's
# --phases totals. A run's window is its job segment's: from its follow-up message (none for the first run) to the
# next run's message (none for the last), so `oc.sh telemetry --sid SID --phases --since … --until …` over that window
# gives the same numbers (phase_window is the one selection; the window's own command travels with the numbers).

PANE_PHASE_LABELS = (("wait", "wait"), ("thinking", "think"), ("writing", "write"), ("execution", "tools"))
PANE_OTHER_SHOWN = 0.05      # idle/other join the row's phase line only from this share of the run's wall clock


def is_gpt(s: dict) -> bool:
    """An OpenCode session on a GPT model, decided strictly from model_catalog (no heuristics or allocator_providers)."""
    if (s.get("engine") or s.get("backend")) != "opencode":
        return False
    raw = str(s.get("model") or s.get("requested_model") or "").strip()
    if not raw:
        return False
    base = raw.split("#", 1)[0].strip()
    rules = model_catalog.gpt_readable_prose_match()
    provider_id = str(rules.get("provider_id") or "openai")
    allowed = set(rules.get("model_ids") or ()) | set(model_catalog.chatgpt_public_models())
    if base.startswith(provider_id + "/"):
        bare = base[len(provider_id) + 1 :]
        return bare in allowed
    return base in allowed


def pane_minutes(ms: int) -> str:
    v = ms / 60000
    return f"{v:.1f}" if v < 10 else f"{v:.0f}"


# @beacon[
#   id=oc-telemetry@pane_stream_phases,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=GPT/helper run lines through the CLI phase_measure funnel: blocking tests/refresh/other plus separate concurrent test/refresh clocks, exact windows and join/receipt caveats. Claude run lines report phases unavailable without a host-stream read.,
# ]
def pane_stream_phases(s: dict, steps: list[dict]) -> dict[int, dict | None]:
    """{segment index: the run's --phases totals, row line (`line`), long form (`full`) and CLI command (`cli`)}; a run
    with no completed step yet is None. Incomplete steps are never extrapolated, so a live run's numbers are so far."""
    if s.get("backend") == "claude":
        return claude_pane_phases(s, steps)
    own = own_steps(s, steps)
    out: dict[int, dict | None] = {}
    for n, (a, b) in enumerate(segment_bounds(own, s.get("messages"))):
        since = (own[a]["t"] or None) if n else None
        until = (own[b]["t"] or None) if b < len(own) else None
        _measured, tot = phase_measure(own, since, until)
        if not tot["completed"] or not tot["wall_ms"]:
            out[n] = None
            continue
        ms, shares = tot["ms"], tot["shares"]
        parts = [f"{label} {pane_minutes(ms[key])}m {round(100 * shares[key])}%" + (
            pane_tool_split(tot) if key == "execution" else "") for key, label in PANE_PHASE_LABELS]
        if ms["helpers"]:
            parts.append(f"helpers {pane_minutes(ms['helpers'])}m {round(100 * shares['helpers'])}%")
        for key in ("idle", "other"):
            if shares[key] >= PANE_OTHER_SHOWN:
                parts.append(f"{key} {pane_minutes(ms[key])}m {round(100 * shares[key])}%")
        parts += pane_background_parts(tot)
        cli = f"oc.sh telemetry --sid {s['sid']} --phases" + (f" --since {ms_to_iso(since)}" if since else "") \
            + (f" --until {ms_to_iso(until)}" if until else "")
        c = tot["counts"]
        unknown = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in c.items() if v and k != "incomplete")
        full = (f"phases · wall {minutes(tot['wall_ms'], 1)} min · "
                + " · ".join(f"{STEP_PHASES[k]} {minutes(ms[k], 1)} min ({100 * shares[k]:.1f}% wall)" for k in STEP_PHASES)
                + f" · helpers: blocking {minutes(tot['helper_wait_ms']['blocking'], 1)} min, "
                  f"matched background idle {minutes(tot['helper_wait_ms']['background'], 1)} min"
                + f" · active {minutes(tot['active_ms'], 1)} min (excludes helpers and idle gaps; includes inside-step other): "
                + ", ".join(f"{label} {100 * tot['active_shares'][k]:.1f}%" for k, label in PANE_PHASE_LABELS
                            if tot['active_shares'][k] is not None)
                 + f" · {tot['completed']}/{tot['steps']} steps complete" + (f" · {unknown}" if unknown else "")
                 + f" · tools split: tests {minutes(tot['tool_execution']['tests'], 1)} min, other tools "
                   f"{minutes(tot['tool_execution']['other'], 1)} min; tests own test/other overlap "
                   f"{minutes(tot['tool_execution']['overlap_ms'], 2)} min; mixed test/work shells stay other tools"
                 + pane_background_full(tot)
                 + f" · = {cli}")
        out[n] = {"since": since, "until": until, "wall_ms": tot["wall_ms"], "ms": ms, "shares": shares,
                  "overlap_ms": tot["overlap_ms"], "steps": tot["steps"], "completed": tot["completed"], "counts": c,
                  "active_ms": tot["active_ms"], "active_shares": tot["active_shares"], "helper_wait_ms": tot["helper_wait_ms"],
                  "tool_execution": tot["tool_execution"],
                  **({"background_tests": tot["background_tests"]} if "background_tests" in tot else {}),
                  **({"background_refreshes": tot["background_refreshes"]} if "background_refreshes" in tot else {}),
                  "line": "wall · " + " · ".join(parts), "full": full, "cli": cli}
    return out


# @beacon[
#   id=oc-telemetry@claude_pane_phases,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Reports every Claude run segment as unavailable with the exact prose phases unavailable and its CLI command; no host-stream or transcript clock is read, so a run never gets a guessed start, a false zero phase total or a native claim.,
# ]
def claude_pane_phases(s: dict, steps: list[dict]) -> dict[int, dict | None]:
    """Every Claude run segment is explicitly unavailable; native host-stream phases are retired, never guessed."""
    bounds = segment_bounds(own_steps(s, steps), s.get("messages"))
    if not bounds:
        return {}
    missing = {"available": False, "backend": "claude", "line": "phases unavailable", "full": "phases unavailable",
               "cli": f"oc.sh telemetry --sid {s['sid']} --phases"}
    return {n: dict(missing) for n in range(len(bounds))}


# ---------------------------------------------------------------------------------------------- main


def listed_role(s: dict) -> str | None:
    """The role strictly from Room session fields (sessions.role / sessions.row; never titles)."""
    role = normalize_role(s.get("role") or s.get("seat_role"))
    if role and role not in ("WORKER", "SEAT"):
        return role
    if s.get("row"):
        mapped = _row_code_to_role(s["row"])
        if mapped:
            return mapped
    return role


def program_targets(inv: Inventory, prog: str) -> tuple[list[dict], list[dict]]:
    """(targets, skipped): Room program sessions eligible for implementer classification."""
    supported = SUPPORTED_TELEMETRY_ROLES
    targets, skipped = [], []
    for s in inv.program(prog):
        role = listed_role(s)
        if role is None or role in supported:
            targets.append(s)
        else:
            skipped.append({"sid": s["sid"], "sid_short": short_sid(s["sid"]), "role": role,
                            "role_source": "room", "title": s.get("title")})
    return targets, skipped


def view_lines(prog: str, limit: int = 6, *, room=None, request=None) -> list[str]:
    """The newest implementer rows of a program strictly from Room + engine decoders."""
    prog = f"[ap:{prog}]" if re.fullmatch(r"[0-9A-Z]{6}", prog.strip()) else prog.strip()
    with Inventory(room=room, request=request) as inv:
        recs = run(inv, program_targets(inv, prog)[0], False)["segments"]
    if not recs:
        return []
    shown = recs[-limit:]
    head = f"  telemetry · implementer jobs, newest {len(shown)} of {len(recs)} · context in KT · min = loading/recon/" \
           f"implementation/finalization · oc.sh telemetry \"{prog}\" [--full]"
    return [head] + ["    " + line for line in table(shown)]


# @beacon[
#   id=oc-telemetry@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=CLI entry for implementer job-context telemetry, every-role --phases, and --pane-batch --json strictly over Room and claude_records/agy_records/opencode_records with zero local cache and zero swallows.,
# ]
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh telemetry", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("program", nargs="?", help='program root handle, e.g. "[ap:Z362II]"')
    ap.add_argument("--sid", help="one session id or unique Room prefix")
    ap.add_argument("--phases", action="store_true", help="stream/tool windows for any role on OpenCode or Antigravity; Claude reports phases unavailable (not job-context phases)")
    ap.add_argument("--since", help="with --phases: ISO timestamp, request start >= this (offset recommended)")
    ap.add_argument("--until", help="with --phases: ISO timestamp, request start < this; whole steps retained")
    ap.add_argument("--role", help="IMPLEMENTER (default; the only role classified). With --sid it also asserts the role "
                                   "when the records name none or another. With --phases: filter any recorded role, no assertion")
    out = ap.add_mutually_exclusive_group()
    out.add_argument("--full", action="store_true", help="the full report per job segment (or step pins with --phases; bounded by default, --all uncaps)")
    out.add_argument("--json", action="store_true", help="machine-readable records")
    ap.add_argument("--all", action="store_true", help="with --full: show every segment/step without capping")
    ap.add_argument("--no-cache", action="store_true", help="accepted for compatibility (telemetry is always live and uncached)")
    ap.add_argument("--pane-batch", action="store_true", help="the App's batch child; JSON requests on stdin and JSON lines on stdout")
    args = ap.parse_args(argv)
    if args.pane_batch and (not args.json or args.program or args.sid or args.phases or args.role
                            or args.no_cache or args.all):
        ap.error("--pane-batch is used with --json alone")
    if not args.pane_batch and bool(args.program) == bool(args.sid):
        ap.error("give a program handle or --sid (one of them)")
    if not args.phases and (args.since or args.until):
        ap.error("--since/--until require --phases")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.pane_batch:
        return pane_batch(json.load(sys.stdin)["requests"])
    if args.phases:
        try:
            since = iso_to_ms(args.since) if args.since else None
            until = iso_to_ms(args.until) if args.until else None
        except (ValueError, OverflowError):
            ap.error("--since/--until must be ISO timestamps (e.g. 2026-10-21T18:01:25-04:00)")
        if since is not None and until is not None and until <= since:
            ap.error("--until must be after --since")
        inv = Inventory()
        try:
            prog = norm_handle(args.program) if args.program else None
            if prog and re.fullmatch(r"[0-9A-Z]{6}", prog):
                prog = f"[ap:{prog}]"
            targets = [inv.resolve(args.sid)] if args.sid else phase_program_targets(inv, prog, since=since, until=until)
            role_filter = args.role.strip().upper().replace("_", " ") if args.role else None
            res = phase_run(inv, targets, False, since, until, role_filter)
        finally:
            if hasattr(inv, "close"):
                inv.close()
        scope = {"sid": targets[0]["sid"] if args.sid else None, "program": prog, "role": role_filter,
                 "since": since, "until": until, "selection": "request start >= since and < until; whole steps"}
        if args.json:
            print(json.dumps({"schema": "oc-telemetry-phases/2", "generated_at": int(time.time() * 1000),
                              "units": {"ms": "milliseconds", "shares": "fraction of wall; non-exclusive",
                                        "active_shares": "fraction of wall minus helpers and idle; includes inside-step other; non-exclusive"},
                              "scope": scope, **res}, ensure_ascii=False))
        else:
            print("\n".join(phase_report(res, args.full, show_all=args.all)))
        return 0 if res["total"]["completed"] and not res["problems"] else 1
    role = (args.role or "IMPLEMENTER").strip().upper()
    if role not in SUPPORTED_TELEMETRY_ROLES:
        print(f"role {role}: not supported yet (this build classifies implementers only)")
        return 2
    t0 = time.perf_counter()
    inv = Inventory()
    try:
        if args.sid:
            s = inv.resolve(args.sid)
            if args.role:
                s["force_role"] = role
            res = sid_run(inv, s, False)
            scope = {"sid": s["sid"], "program": s.get("program"), "role": role}
            skipped = []
        else:
            prog = args.program.strip()
            if re.fullmatch(r"[0-9A-Z]{6}", prog):
                prog = f"[ap:{prog}]"
            targets, skipped = program_targets(inv, prog)
            res = run(inv, targets, False)
            res["problems"] = unread_problem(inv, prog) + list(res.get("problems") or [])
            scope = {"sid": None, "program": prog, "role": role}
    finally:
        if hasattr(inv, "close"):
            inv.close()
    res["unsupported"] = skipped + res["unsupported"]
    res["timing_ms"]["total"] = round(1000 * (time.perf_counter() - t0), 1)
    recs = res["segments"]
    if args.json:
        print(json.dumps({"schema": SCHEMA, "generated_at": int(time.time() * 1000),
                          "units": {"tokens": "tokens (text output shows KT = 1,000 tokens)", "t": "epoch ms",
                                    "ms": "milliseconds", "bytes": "bytes"},
                          "scope": scope, "segments": recs, "rollup": rollup(recs),
                          "unsupported": res["unsupported"], "problems": res["problems"],
                          "sessions": res["sessions"], "timing_ms": res["timing_ms"]}, ensure_ascii=False, default=str))
        return 0
    if args.sid and not recs:
        for x in res["unsupported"]:
            print(f"{x['sid_short']} · {x['role']} · role not supported yet (this build classifies implementers only; "
                  f"--role IMPLEMENTER asserts it)")
        for p in res["problems"]:
            print(f"{short_sid(p['sid'])} · unreadable: {p['error']}")
        return 1
    if args.full:
        shown_recs, more_recs = _cap_list(
            recs, None if args.all else DEFAULT_FULL_SEGMENTS,
            flag="--all", noun="earlier segments", tail=True,
        )
        if more_recs:
            print(more_recs)
            print()
        for r in shown_recs:
            print("\n".join(full_report(r)))
            print()
    else:
        if scope["program"] and not args.sid:
            print(f"{scope['program']} · implementer jobs · context in KT · minutes = loading/recon/implementation/"
                  f"finalization · ⚑ = review flags (--full)")
        print("\n".join(table(recs)) if recs else "(no implementer job found)")
    for line in unsupported_lines(res["unsupported"] if not args.sid else []):
        print(line)
    for p in res["problems"]:
        print(f"⚠ {short_sid(p['sid'])}: {p['error']}")
    sess = res["sessions"]
    print(f"({len(recs)} job segment(s) from {sess['loaded']} session(s): {sess['cached']} cached, "
          f"{sess['incremental']} updated, {sess['read']} read · {res['timing_ms']['total']:.0f} ms)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
