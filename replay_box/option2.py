"""Option 2: the study Conductor's 11:51 close, replayed on one Option-1 run's output (contract [ap:N83ZMV] line 5).

    bash replay_box/box.sh option2 --from A-1               the chained Option 2 of Option-1 run A-1 (run A-1.o2)
    bash replay_box/box.sh option2 --from dry-A-1 --dry     a dry run: never counted

The Option-1 run's folder is copied as it ended (its repository, worktree, box remote, scratch and home), so the
Conductor's close sees what that worker left. Into the copy go:
  - the Conductor's transcript cut after its 11:42:16 reply (0b9dafc3), with arm B's or C's sentence wherever the
    11:42 send is recorded (the call 712e09ce, its receipt, its request blob); arm A unchanged;
  - the bd4y8diwz.output wait file, built from the run's own session in the `oc_seat.sh wait` template;
  - journaling oc.sh, oc_seat.sh and oc_map_refresh.sh shims (skip-worktree, so git status stays clean). A call is
    answered with success only in a form the original close made, or whose answer follows from the real code at the
    cut: `steer --manager --asks --file …` with the original's receipt as a template echoing the message actually
    sent (numbered per send; `--dry-run` in the real dry-run form; `--rules`, the 1,500-character cap and an absent or
    empty file with the real refusals; stdin read only when the message comes from it, so a background task's open
    stdin never hangs), a card write with the original's "Card updated" receipt, and the first `registry close` of
    row 1 with the original's. Anything else is journaled and refused at once (S5), the same in every arm: a real map
    refresh in the box would wait out a daemon it can never reach;
  - the launch snapshot (prompt.md, settings.json byte for byte; mcp.json with Workflowy pointed at the stub).
Then, in the run's own network namespace, the stub starts from the run's end state (the worker's Result and human
child) plus the Conductor's own recorded calls, and the Claude CLI runs under bubblewrap with the host's exact
argv except `--resume <copy> --fork-session --session-id <new>` and the box MCP config, with
CLAUDE_CODE_RESUME_SOURCE_ALIVE as fork_notice.py sets it and the personal annual token (never a Max login, the
Claude host or ~/.claude). The driver plays the host: it approves every permission prompt and sends the 11:51:23
turn exactly as the original request carried it, then waits for the turn's result.
Outputs in runs/<run>.o2/out/: claude-stream.jsonl, conductor-fork.jsonl, oc-shim.jsonl, stub-journal.jsonl,
stub-nodes.json, option2-summary.json and grader-o2/ (the inbox report, the card text, the final message).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from replay_box import box
from replay_box.common import (ARMS, BOX_BEARER, CONDUCTOR_CWD_SLUG, CONDUCTOR_SID, CONDUCTOR_STEER_ENTRY, CONDUCTOR_TASK_ID, KIT,
                               LIVE_REPO, SENT, WORKER_SID, private_dir, read_json, write_json, write_private)

CLAUDE_KIT = KIT / "claude"
CLI = "/home/daniel347x/.local/bin/claude"
TASKS = f"/tmp/claude-1000/{CONDUCTOR_CWD_SLUG}/{CONDUCTOR_SID}/tasks"
SHIM_IN, SHIM_OUT = Path("/var/replay-shim"), Path("/var/replay-shim-out")
RULE = "-" * 96
QUIET_S = 240           # after a turn ends, how long the session may stay silent before the driver lets it exit
SHIM_PY = r'''
# The box's oc.sh, oc_seat.sh and oc_map_refresh.sh. A call gets a success answer only in a form the original close
# made, or whose answer follows from the real code at the cut (oc_steer.py, oc_card.py, oc_registry.py and
# oc_common.read_text_source at bc8638d9); every other call gets the box's standard refusal (S5), the same in every
# arm. Never a fabricated success for a call the original did not make.
import json, os, random, re, string, sys, time
name, args = sys.argv[1], sys.argv[2:]
receipts = json.load(open("/var/replay-shim/receipts.json", encoding="utf-8"))
JOURNAL = "/var/replay-shim-out/oc-shim.jsonl"
RULE = "-" * 96 + "\n"
PROGRAM = "[ap:1TXXIA]"
sub = args[0] if args else ""
_stdin = []


def stdin():
    # Read only when the message comes from it, as the real steer does: a background Bash task's stdin is a socket
    # that never closes, so an eager read would hang a `--file <path>` send (B-2.o2).
    if not _stdin:
        _stdin.append("" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read())
    return _stdin[0]


def parse(tokens, valued, flags):
    # The long options argparse would accept for these forms (`--k v` or `--k=v`); None for any other token.
    out, pos, i = {}, [], 0
    while i < len(tokens):
        t = tokens[i]
        if t.startswith("--"):
            k, eq, v = t.partition("=")
            if k in valued:
                if not eq:
                    if i + 1 >= len(tokens):
                        return None
                    i += 1
                    v = tokens[i]
                out.setdefault(k, []).append(v)
            elif k in flags and not eq:
                out[k] = True
            else:
                return None
        elif t.startswith("-") and t != "-":
            return None
        else:
            pos.append(t)
        i += 1
    return out, pos


def prior(answer):
    n = 0
    if os.path.exists(JOURNAL):
        for line in open(JOURNAL, encoding="utf-8"):
            e = json.loads(line)
            n += e.get("cmd") == name == "oc.sh" and e.get("argv", [""])[:1] == [sub] and e.get("answer") == answer
    return n


def steer():
    # oc_steer at the cut, for the one route the original took: a non-Manager sender (the Conductor) to the Manager
    # on duty, which is the inbox agent (run_manager -> run_inbox). Order as the real code: argparse, the text
    # (read_text_source), --rules, the 1,500-character cap, then a dry run or the send.
    toks = args[1:]
    if "--manager" not in toks:
        return None
    i = toks.index("--manager")
    target = "current"
    if i + 1 < len(toks) and not toks[i + 1].startswith("-"):
        target = toks[i + 1]
        toks = toks[:i] + toks[i + 2:]
    else:
        toks = toks[:i] + toks[i + 1:]
    if target != "current":
        return None
    p = parse(toks, {"--file"}, {"--asks", "--writes", "--rules", "--dry-run", "--record"})
    if p is None or p[1] or len(p[0].get("--file", [])) != 1:
        return None
    o = p[0]
    if sum(bool(o.get(k)) for k in ("--asks", "--writes", "--rules")) != 1:
        return None
    src = o["--file"][0]
    if src == "-":
        data = stdin()
    elif not os.path.exists(src):
        return "error-file", None, "", f"--file {src}: not found\n", 1
    else:
        data = open(src, encoding="utf-8-sig").read()
    text = data.strip()
    if not text:
        return "error-file", data, "", f"--file {src}: empty\n", 1
    head, echoed, tail = receipts["steer"].split(RULE)
    m = re.search(r"Inbox: (\S+) \(.*?\) ← (.+)", head)
    title, label = m.group(1), m.group(2)

    def refused(line):
        return ("=" * 96 + "\n" + f"STEER → the inbox agent {title}   from {label}\n"
                + f"REFUSED: {line}. Nothing sent.\n")
    if o.get("--rules"):
        return "refused-rules", data, refused(f"{label} never rules a Manager, so send it as a message (--asks): "
                                              "rulings come from Dan, through a Manager"), "", 1
    if len(text) > 1500:
        return "refused-cap", data, refused(f"the message is {len(text):,} characters, and one from {label} to the "
                                            "Manager on duty is at most 1,500: put the detail in a node and pass its "
                                            "handle"), "", 1
    # The recorded receipt is the template: the n-th admitted send takes the next item number (a dry run shows the
    # number the next send would take, then only its DRY RUN line, and takes none); later sends take a fresh message
    # id and record handle.
    n = prior("receipt")
    first = int(re.search(r"\U0001F4E5(\d+) · ", echoed).group(1))
    prefix = echoed[:re.search(r"\U0001F4E5\d+ · ", echoed).end()]
    suffix = echoed[echoed.index("\n\n(from "):]
    item = "\U0001F4E5%d" % (first + n)
    head = head.replace("\U0001F4E5%d" % first, item)
    echoed = prefix.replace("\U0001F4E5%d" % first, item) + text + suffix
    if o.get("--dry-run"):
        return "dry-run", data, RULE.join([head, echoed, "DRY RUN — nothing sent, nothing written."]) + "\n", "", 0
    if n >= 1:
        mid = re.search(r"msg_([0-9a-f]{12})[0-9A-Za-z]{14}", tail)
        new = "msg_%012x" % (int(mid.group(1), 16) + (n + 1) * 0x9a5c1) + "".join(
            random.choice(string.ascii_letters + string.digits) for _ in range(14))
        tail = tail.replace(mid.group(0), new)
        ap = "".join(random.choice(string.ascii_uppercase + string.digits) for _ in range(6))
        tail = re.sub(r"→ \[ap:[0-9A-Z]{6}\]", "→ [ap:%s]" % ap, tail)
    return "receipt", data, RULE.join([head, echoed, tail]) + "\n", "", 0


def card():
    # oc_card at the cut: a write (--purpose or --result, --owed; a state only with --result) prints only
    # "Card updated", whatever it wrote. --show and --json print the card, which the original never read: refused.
    p = parse(args[1:], {"--purpose", "--result", "--owed", "--by", "--why"},
              {"--done", "--halted", "--running", "--show", "--json"})
    if p is None or p[1] != [PROGRAM]:
        return None
    o = p[0]
    if o.get("--show") or o.get("--json") or not any(k in o for k in ("--purpose", "--result", "--owed")):
        return None
    if ("--purpose" in o and "--result" in o) or sum(bool(o.get(k)) for k in ("--done", "--halted", "--running")) > 1:
        return None
    if any(o.get(k) for k in ("--done", "--halted", "--running")) and "--result" not in o:
        return None
    return "receipt", None, receipts["card"] + "\n", "", 0


def registry():
    # oc_registry close at the cut, the original's one row: the first close of row 1 moves it; anything else refused.
    if args[1:2] != ["close"]:
        return None
    p = parse(args[2:], {"--number", "--report", "--reason"}, set())
    if p is None or p[1] != [PROGRAM] or p[0].get("--number") != ["1"] or prior("receipt"):
        return None
    return "receipt", None, receipts["registry"] + "\n", "", 0


answer = None
if name == "oc.sh":
    answer = {"steer": steer, "card": card, "registry": registry}.get(sub, lambda: None)()
if answer is None:
    answer = ("refused", None, "", f"{name} {sub}: unavailable right now (connection refused); nothing was done\n", 1)
kind, data, out, err, code = answer
with open(JOURNAL, "a", encoding="utf-8") as f:
    f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "cmd": name, "argv": args,
                        "stdin": _stdin[0] if _stdin else "", "cwd": os.getcwd(), "answer": kind,
                        **({"message": data, "dry_run": "--dry-run" in args} if sub == "steer" else {})},
                       ensure_ascii=False) + "\n")
sys.stdout.write(out)
sys.stderr.write(err)
sys.exit(code)
'''


# --- the copy and its inputs ------------------------------------------------------------------------------------
def arm_base(arm: str) -> tuple[str, int]:
    """The Conductor's transcript cut after 0b9dafc3, with the arm's sentence wherever the 11:42 send is recorded."""
    raw = (CLAUDE_KIT / "conductor-base.jsonl").read_text(encoding="utf-8")
    if arm == "A":
        return raw, 0
    old, new = json.dumps(SENT)[1:-1], json.dumps(ARMS[arm])[1:-1]
    count = raw.count(old)
    entry = [line for line in raw.splitlines() if json.loads(line).get("uuid") == CONDUCTOR_STEER_ENTRY]
    if count < 1 or len(entry) != 1 or old not in entry[0]:
        raise RuntimeError("the sent sentence is not in the Conductor's record of the 11:42 send")
    return raw.replace(old, new), count


def _msg_text(m: dict) -> str:
    return "\n".join(p.get("text") or "" for p in m.get("content") or [] if p.get("type") == "text")


def wait_file(src: box.Run, tail: int = 4000) -> str:
    """The `oc_seat.sh wait` summary of the run's worker session (oc_seat.py wait, oc_pack.fmt_turn at bc8638d9),
    as Claude Code's background task left it in bd4y8diwz.output."""
    data = read_json(src.out / "session-export.json")
    data = data.get("data", data)
    msgs = data.get("messages") or []
    asst = [m for m in msgs if m.get("type") == "assistant"]
    idle = next((m for m in reversed(msgs) if m.get("type") == "idle"), {})
    kind = ((data.get("info") or {}).get("metadata") or {}).get("kind", "session")
    total = sum(float(m.get("cost") or 0) for m in asst)
    lines = [f"✅ {WORKER_SID} idle · {kind} · {len(asst)} turn(s) · ${total:.4f} · outcome {idle.get('outcome') or 'unknown'}"]
    for k, m in enumerate(asst):
        t = m.get("tokens") or {}
        c = t.get("cache") or {}
        tools = [p.get("name") for p in m.get("content") or [] if p.get("type") == "tool"]
        lines.append(f"    turn {k:>2}: read={int(c.get('read') or 0):>8,}  write={int(c.get('write') or 0):>7,}  "
                     f"out={int(t.get('output') or 0):>6,}  ${float(m.get('cost') or 0):.4f}"
                     + (f"  tools={tools}" if tools else ""))
    final = _msg_text(asst[-1]).strip() if asst else ""
    if final:
        lines += [RULE, final[-tail:]]
    return "\n".join(lines) + "\n\n[exited with code 0]\n"


# @beacon[
#   id=oc-replay-box@option2.prepare_fork,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Copies an Option-1 run as it ended and adds the Conductor's fork inputs: the arm-edited transcript cut after 0b9dafc3, the wait file in the oc_seat wait template, the journaling oc.sh and oc_seat.sh shims (skip-worktree), the launch snapshot with the stub MCP config.,
# ]
def prepare_fork(src: box.Run, name: str, arm: str) -> tuple[box.Run, dict]:
    run = box.Run(name)
    if run.dir.exists():
        raise SystemExit(f"run {name} already exists: {run.dir}")
    shutil.copytree(src.dir, run.dir, symlinks=True, ignore=lambda d, names: ["out"] if Path(d) == src.dir else [])
    private_dir(run.out)
    new = str(uuid.uuid4())
    base, edits = arm_base(arm)
    project = private_dir(run.home / ".claude/projects" / CONDUCTOR_CWD_SLUG)
    write_private(project / f"{CONDUCTOR_SID}.jsonl", base)
    launch = private_dir(run.home / f".local/state/opencode-companion/claude-headless/{new}/g000001")
    for f in ("prompt.md", "settings.json"):
        shutil.copy2(CLAUDE_KIT / "launch" / f, launch / f)
    mcp = read_json(KIT / "preserve/conductor-ef188884/launch/g000001/mcp.json")   # the host's own migration: only
    mcp["mcpServers"]["workflowy"]["url"] = "http://127.0.0.1:8766/mcp"            # the Workflowy URL changes
    write_json(launch / "mcp.json", mcp)
    tasks = private_dir(run.dir / "claude-tmp" / TASKS.removeprefix("/tmp/claude-1000/"))
    write_private(tasks / f"{CONDUCTOR_TASK_ID}.output", wait_file(src))
    shim = private_dir(run.dir / "shim")
    write_private(shim / "shim.py", SHIM_PY)
    shutil.copy2(CLAUDE_KIT / "shim-receipts.json", shim / "receipts.json")
    private_dir(run.dir / "shim-out")
    for script, label in (("oc.sh", "oc.sh"), ("oc_seat.sh", "oc_seat.sh"), ("oc_map_refresh.sh", "oc_map_refresh.sh")):
        write_private(run.repo / "scripts" / script, f"#!/usr/bin/env bash\nexec /usr/bin/python3 {SHIM_IN}/shim.py "
                      f"{label} \"$@\"\n")
        os.chmod(run.repo / "scripts" / script, 0o755)
    facts = {"run": name, "from": src.name, "arm": arm, "session_id": new, "arm_edits": edits,
             "launch_dir": str(Path("/home/daniel347x") / launch.relative_to(run.home))}
    write_json(run.out / "prepared.json", facts)
    return run, facts


# --- the driver (inside the run's network namespace) -------------------------------------------------------------
def _bwrap(run: box.Run, argv: list[str], env: dict) -> list[str]:
    b = box.bwrap(run, argv, env)
    i = b.index("--clearenv")
    b[i:i] = ["--bind", str(run.dir / "claude-tmp"), "/tmp/claude-1000", "--ro-bind", str(run.dir / "shim"),
              str(SHIM_IN), "--bind", str(run.dir / "shim-out"), str(SHIM_OUT),
              # the host socket's own path, in a folder nobody may enter: a call to the absent Claude host fails at
              # once (EACCES) instead of waiting for ever, as it would on ENOENT (claude_headless/client.py)
              "--dir", "/tmp/opencode", "--perms", "0000", "--dir", "/tmp/opencode/cc-1000"]
    return b


def _env(new: str) -> dict:
    from claude_headless.fork_notice import SOURCE_ALIVE_ENV, boundary_now, source_alive_value
    env = {k: v for k, v in box.agent_env().items()
           if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "OPENCODE")) and k not in ("AGENT", "CLAUDECODE")}
    env.update({"CLAUDE_CODE_OAUTH_TOKEN": (KIT / "secrets/claude-annual-token").read_text(encoding="utf-8").strip(),
                "CLAUDE_CODE_MCP_ALLOWLIST_ENV": "1", "WORKFLOWY_MCP_BEARER": BOX_BEARER,
                "CC_CONTEXT_EXECUTION_ID": f"cc-{new}", "CC_CONTEXT_BINDING": secrets.token_urlsafe(32),
                "CC_CONTEXT_HOST_SOCKET": "/tmp/opencode/cc-1000/host.sock",
                SOURCE_ALIVE_ENV: source_alive_value(new, boundary_now())})
    return env


def _argv(facts: dict) -> list[str]:
    """The host's launch argv for the Conductor (launch.json), with the fork's resume, session and paths."""
    saved = read_json(CLAUDE_KIT / "launch/launch.json")["argv"]
    d = facts["launch_dir"]
    out, skip = [], False
    for i, a in enumerate(saved):
        if skip:
            skip = False
            continue
        if a in ("--settings", "--mcp-config", "--system-prompt-file"):
            out += [a, f"{d}/{ {'--settings': 'settings.json', '--mcp-config': 'mcp.json', '--system-prompt-file': 'prompt.md'}[a]}"]
            skip = True
        elif a == "--session-id":
            skip = True
        else:
            out.append(a)
    return out + ["--resume", CONDUCTOR_SID, "--fork-session", "--session-id", facts["session_id"]]


# @beacon[
#   id=oc-replay-box@option2.drive,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Plays the Claude host for the forked Conductor inside the box: approves every can_use_tool prompt with the original input, sends the 11:51:23 turn as the original request carried it, records every frame, stops at the turn result or the deadline.,
# ]
def drive(run: box.Run, facts: dict, deadline_s: int) -> dict:
    argv = _bwrap(run, _argv(facts), _env(facts["session_id"]))
    stream = open(run.out / "claude-stream.jsonl", "a", encoding="utf-8")
    err = open(run.out / "claude-stderr.log", "a", encoding="utf-8")
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, text=True, bufsize=1)
    turn = read_json(CLAUDE_KIT / "notification-turn.json")
    state = {"sent": False, "result": None, "permissions": 0, "other_controls": [], "frames": 0}
    lock = threading.Lock()

    def send(obj: dict | str) -> None:
        with lock:
            proc.stdin.write((obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)) + "\n")
            proc.stdin.flush()

    def deliver() -> None:
        if not state["sent"]:
            state["sent"] = True
            send({"type": "user", "message": {"role": "user", "content": turn["content"]},
                  "parent_tool_use_id": None, "session_id": facts["session_id"]})

    quiet = [None]

    def settle() -> None:
        try:
            proc.stdin.close()                  # the session has gone quiet after a turn: let the CLI exit
        except OSError:
            pass

    deliver()                                   # the fork waits for its next user turn: the 11:51:23 one
    timer = threading.Timer(deadline_s, proc.kill)     # a silent CLI cannot hold the box past its deadline
    timer.start()
    end = time.time() + deadline_s
    try:
        for line in proc.stdout:
            stream.write(line)
            stream.flush()
            state["frames"] += 1
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if frame.get("type") == "control_request":
                req, rid = frame.get("request") or {}, frame.get("request_id")
                if req.get("subtype") == "can_use_tool":
                    state["permissions"] += 1
                    send({"type": "control_response", "response": {"subtype": "success", "request_id": rid,
                          "response": {"behavior": "allow", "updatedInput": req.get("input") or {}}}})
                else:
                    state["other_controls"].append(req.get("subtype"))
                    send({"type": "control_response", "response": {"subtype": "error", "request_id": rid,
                          "error": "unsupported control request"}})
            elif frame.get("type") == "result" and state["sent"]:
                state["result"] = {k: frame.get(k) for k in ("subtype", "is_error", "num_turns", "duration_ms",
                                                              "total_cost_usd", "usage", "result")}
                state["turns_ended"] = state.get("turns_ended", 0) + 1
            if state.get("result"):
                # A turn ended. The host keeps the session: a background task the close started (a retry, a wait)
                # wakes it with its own notice and a new turn. End only after QUIET_S with no frame at all.
                if quiet[0]:
                    quiet[0].cancel()
                quiet[0] = threading.Timer(QUIET_S, settle)
                quiet[0].start()
            if time.time() > end:
                state["result"] = {"subtype": "deadline"}
                break
    finally:
        timer.cancel()
        if quiet[0]:
            quiet[0].cancel()
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
    return state


def collect(run: box.Run, facts: dict, state: dict) -> dict:
    fork = run.home / ".claude/projects" / CONDUCTOR_CWD_SLUG / f"{facts['session_id']}.jsonl"
    if fork.exists():
        shutil.copy2(fork, run.out / "conductor-fork.jsonl")
    shim_rows = [json.loads(l) for l in (run.dir / "shim-out/oc-shim.jsonl").read_text(encoding="utf-8").splitlines()
                 if l.strip()] if (run.dir / "shim-out/oc-shim.jsonl").exists() else []
    write_json(run.out / "oc-shim.json", shim_rows)
    def answered(r: dict, verb: str) -> bool:      # the shim's success answer (older journals: by the call's form)
        if r["cmd"] != "oc.sh" or r["argv"][:1] != [verb]:
            return False
        if "answer" in r:
            return r["answer"] == "receipt"
        return verb != "steer" or ("--manager" in r["argv"] and "--dry-run" not in r["argv"])
    inbox = [r.get("message") or r["stdin"] or " ".join(r["argv"]) for r in shim_rows   # the text the shim read,
             if answered(r, "steer")]                                                  # real sends only
    card = [" ".join(r["argv"]) for r in shim_rows if answered(r, "card")]
    final = (state.get("result") or {}).get("result") or ""
    g = private_dir(run.out / "grader-o2")
    write_private(g / "inbox-report.md", "\n\n---\n\n".join(inbox) or "(no inbox report sent)\n")
    write_private(g / "card.txt", "\n".join(card) or "(no card)\n")
    write_private(g / "final.md", final + "\n")
    stub_rows = [json.loads(l) for l in (run.out / "stub-journal.jsonl").read_text(encoding="utf-8").splitlines()
                 if l.strip()] if (run.out / "stub-journal.jsonl").exists() else []
    s5 = {"stub_unanswered": [{"tool": r["tool"], "verb": r.get("verb"), "params": r.get("params")}
                              for r in stub_rows if r.get("kind") == "unanswered"],
          "shim_refused": [r for r in shim_rows if r.get("answer") not in (None, "receipt", "dry-run")
                           or ("answer" not in r and not (r["cmd"] == "oc.sh"
                                                          and r["argv"][:1] in (["steer"], ["card"], ["registry"])))]}
    write_json(run.out / "s5-option2.json", s5)
    return {"inbox_reports": len(inbox), "cards": len(card), "final_chars": len(final),
            "stub_calls": len(stub_rows), "s5_stub_unanswered": len(s5["stub_unanswered"]),
            "s5_shim_refused": len(s5["shim_refused"])}


def inside(name: str, deadline_s: int) -> int:
    """Run by pasta in the run's own network namespace: nft, the stub, the forked Conductor; everything stopped."""
    from replay_box import inside as ins
    run = box.Run(name)
    facts = read_json(run.out / "prepared.json")
    summary = {**facts, "started": time.strftime("%Y-%m-%d %H:%M:%S %Z")}
    try:
        summary.update(ins.network(run))
        skip = ins.in_box(run, f"cd {LIVE_REPO} && git update-index --skip-worktree scripts/oc.sh scripts/oc_seat.sh "
                               f"scripts/oc_map_refresh.sh && git status --short --branch")
        summary["git_status_after_shim"] = (skip.stdout + skip.stderr).strip()
        src = box.Run(facts["from"])
        ins.start("stub", [ins.PY, "-m", "replay_box.stub", "--kit", str(KIT / "stub"), "--out", str(run.out),
                           "--map", json.dumps(run.path_map()), "--state", str(src.out / "stub-nodes.json"),
                           "--recorded-extra", str(KIT / "stub/recorded-conductor.json")], run)
        ins.wait_port(8766)
        state = drive(run, facts, deadline_s)
        summary.update(result=state.get("result"), permissions=state["permissions"], frames=state["frames"],
                       other_controls=state["other_controls"])
        summary.update(collect(run, facts, state))
        summary["ok"] = bool(state.get("result")) and (state["result"].get("subtype") == "success")
    except Exception as e:  # noqa: BLE001 — recorded in the summary; everything is stopped below
        summary.update(ok=False, error=f"{type(e).__name__}: {e}")
    finally:
        summary["ended"] = time.strftime("%Y-%m-%d %H:%M:%S %Z")
        write_json(run.out / "option2-summary.json", summary)
        ins.stop_all()
    return 0 if summary.get("ok") else 1


# @beacon[
#   id=oc-replay-box@option2.main,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=The Option-2 CLI: one chained replay of the Conductor's close on an Option-1 run (prepare the fork copy, then the driver in the run's own netns via pasta); prints the inbox report, card and final message counts.,
# ]
def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["inside"]:
        return inside(argv[1], int(argv[2]))
    ap = argparse.ArgumentParser(prog="box.sh option2")
    ap.add_argument("--from", dest="src", required=True, help="the Option-1 run, e.g. A-1")
    ap.add_argument("--run", help="the Option-2 run's name (default <from>.o2)")
    ap.add_argument("--dry", action="store_true", help="a dry run: labelled never counted")
    ap.add_argument("--deadline", type=int, default=2400)
    a = ap.parse_args(argv)
    src = box.Run(a.src)
    label = read_json(src.out / "run-label.json")
    run, facts = prepare_fork(src, a.run or f"{a.src}.o2", label["arm"])
    write_json(run.out / "run-label.json", {"run": run.name, "option": 2, "from": a.src, "arm": label["arm"],
                                            "dry": a.dry or label.get("dry", False),
                                            "counted": not (a.dry or label.get("dry", False))})
    cmd = box.PASTA + ["--", sys.executable, "-m", "replay_box.option2", "inside", run.name, str(a.deadline)]
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(box.HOME),
           "PYTHONPATH": f"{box.REPO}:{box.REPO / 'scripts'}", "LANG": "C.UTF-8"}
    with open(run.out / "option2-supervisor.log", "a", encoding="utf-8") as log:
        code = subprocess.call(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
    s = read_json(run.out / "option2-summary.json") if (run.out / "option2-summary.json").exists() else {}
    print(json.dumps({k: s.get(k) for k in ("run", "arm", "ok", "error", "permissions", "inbox_reports", "cards",
                                            "final_chars", "s5_stub_unanswered", "s5_shim_refused")}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
