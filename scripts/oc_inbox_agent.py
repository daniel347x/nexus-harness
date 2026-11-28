#!/usr/bin/env python3
"""oc.sh inbox_agent: Dan's inbox agent (Inbox-001, -002, …): one cheap standing session that takes the programs'
messages to the Manager, settles bookkeeping itself and batches everything else to the primary.

    oc.sh inbox_agent status [--json] [--no-host]     covering · starting · overdue · stopped (exit 0 · 3 · 4 · 5)
    oc.sh inbox_agent start --page "[ap:P]" [--model grok|kimi|gpt | --agent quick-…] [--successor-of ID]
                                                       [--title Inbox-NNN] [--target 0.3]
    oc.sh inbox_agent stop --session ID                a stand-down, recorded; it never stops a process
    oc.sh inbox_agent beat [--session ID] [--page P]   one completed wake (adopts a hand-launched inbox)
  The inbox's own verbs (run from its session; each one counts as a wake):
    oc.sh inbox_agent hold N --text "…" [--recommends "…"] [--urgent] [--every 30m]
    oc.sh inbox_agent done N [--note "…"]              item N settled with no reply and no batch
    oc.sh inbox_agent reply N (--text "…" | --file F)  its own bookkeeping answer to item N's sender
    oc.sh inbox_agent finding KEY --text "…" [--program "[ap:P]"] [--recommends "…"] [--urgent] [--again | --known]
                                                       its hourly check-in's finding, held for the batch once per KEY
                                                       (it is the watch while no #mgr-watch page is open:
                                                       oc.sh timer 50m --watch --inbox, [ap:Z08PJ3])
    oc.sh inbox_agent rule N (--text "…" | --file F)   its own ruling on a halt the halt bar clearly answers:
                                                       `Inbox-NNN rules, under [ap:9YT8P2]:` (Dan's standing permission)
    oc.sh inbox_agent tick [--now] [--max S]           (background) at the batch's due time: send it to the primary
                                                       once its turn is closed, read the reply, fan the answers out
    oc.sh inbox_agent collect BATCH [--max S]          (background) the same, for a batch already sent
    oc.sh inbox_agent bell [--max S]                   (background) its one doorbell: a `seat wait` per watched program;
                                                        a stop rides the next batch unless settled as a repeat;
                                                        it ends, waking the inbox, only for a HALT (the halt bar)
                                                        or a held ring with no tick running
  Doorbells (the Manager's launches register themselves while it covers; by hand too):
    oc.sh inbox_agent watch (SESSION | "[ap:PROG]") [--program "[ap:PROG]"] [--by WHO]
    oc.sh inbox_agent unwatch (SESSION | "[ap:PROG]")  oc.sh inbox_agent watches [--json]
  Reading (anyone):
    oc.sh inbox_agent log [--since 24h] [--json] [--publish]   in · held · done · replied · ruled · batched · relayed …
    oc.sh inbox_agent queue                            the open items: what the next batch carries

While it covers (or is starting), a program's `oc.sh steer --manager` (bare or naming the current primary by number)
and the allocator's notices reach it instead of the primary; each message arrives tagged 📥N. Every item needs a disposition
(hold, done, reply) within 20 minutes, and a due batch must go out within 10 minutes of its time, or the inbox reads
overdue and messages fall back to the primary as before. The primary answers a batch in its own chat, one line per
item (`B0007.2 → [ap:PROG]: …`, `B0007.3 (noted)`, `B0007 (hold)`); the tick reads that reply from the primary's
conversation and sends each line, verbatim, under the primary's own label with "via Inbox-NNN" (oc_steer.voice,
`relay`). A reply with no such line is asked about once, never guessed. While it covers, the programs the Manager
launches are watched by its bell instead of the Manager's own doorbells. It logs each ring and holds it unless it is
a repeat finish with no new information and the primary already answered the earlier ring. A fork's doorbell
waiting for its quick program's end claims that stop (claim): the bell records it as `claimed` (never batched), the
doorbell takes it (`delivering`) and prints it with the fork's report, and the stop is settled done only on a
Manager-side receipt, that call's own notice in the Manager's conversation (settle_claims, oc_call_receipt); a
claimant gone first, or a notice that cannot reach the Manager, leaves the stop to the batch. State and history live under
~/.local/state/opencode-companion/inbox-agent/ (state.json, log.jsonl). Design: [ap:4URETJ]; build [ap:257TAC].
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

STATE_DIR = (Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
             / "opencode-companion" / "inbox-agent")
STARTING_GRACE = 30 * 60    # a started session has this long to settle its first item or beat
OVERDUE_AFTER = 10 * 60     # a due batch not sent (or a sent one not being collected) this long after its time
HANDLE_WITHIN = 20 * 60     # every delivered item gets a disposition within this long
EVERY, HOT_EVERY = 15 * 60, 60 * 60   # the batch window: 15 minutes, an hour while Claude reads hot
TICK_MAX = 3000             # seconds after the due time a tick waits for the primary's turn and its reply
KEEP_DAYS = 7               # settled items and finished batches leave state.json after this (the log keeps them)
EXIT = {"covering": 0, "starting": 3, "overdue": 4, "stopped": 5}
MODELS = {"grok": "quick-grok47sub-high", "kimi": "quick-kimi31-max", "gpt": "quick-sol61-xhigh"}
AGENT = MODELS["grok"]
ROW = "MGR_TOOL.inbox"
TARGET = "0.3"
OC_SH = Path(__file__).resolve().parent / "oc.sh"
TOKEN = "📥"
OPEN = ("new", "held", "urgent")   # an item still owed something: a disposition, or an answer from the primary
CLAIMED, DELIVERING = "claimed", "delivering"   # a stop held for a fork's doorbell; taken by it, awaiting receipt
FOR_CALL = (CLAIMED, DELIVERING)   # outside OPEN, so no batch (and no older inbox code) ever takes one
RECEIPTS = 2                # a bell's capability: it holds claimed stops and settles them on the stop's own text (2)
RECEIPT_WAIT = 2 * 3600.0   # a delivery still pending or unreadable this long after its call ended rides the batch
ARROW = r"(?:→|->|⟶|=>)"
REPLY_LINE = re.compile(
    rf"^[\s>*•`-]*(?P<batch>B\d{{4,}})(?:\.(?P<item>\d+))?[*`]*\s*(?:"
    rf"{ARROW}\s*(?P<target>\[ap:[A-Za-z0-9]+\])\s*"
    r"(?:\((?P<auth>rules,? under \[ap:[A-Za-z0-9]+\]|[Dd]an rules|[Aa]dds)\))?"
    r"\s*:\s*(?P<text>\S.*?)|\((?P<settle>noted|no reply|done|hold)\))[\s`*]*$")


def iso(ts) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def hhmm(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M")


def duration(text: str) -> float:
    """'15m', '1h', '1h30m', '90s' or bare minutes → seconds (the allocator agent's own reader)."""
    from oc_allocator_agent import duration as read
    return read(text)


# ----------------------------------------------------------------------------- state and log

def _dir(state_dir) -> Path:
    return STATE_DIR if state_dir is None else Path(state_dir)


def load(state_dir=None) -> dict:
    try:
        data = json.loads((_dir(state_dir) / "state.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(state: dict, state_dir=None) -> None:
    d = _dir(state_dir)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "state.json.tmp"
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "state.json")


@contextlib.contextmanager
def transaction(state_dir=None):
    """One read-modify-write of state.json under an exclusive lock (oc_steer, the inbox's verbs and its tick all write
    it); saved on a clean exit only."""
    d = _dir(state_dir)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "lock", "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        state = load(d)
        yield state
        save(state, d)


def log_event(event: str, *, state_dir=None, now=None, **fields) -> dict:
    """Append one history line to log.jsonl (never rewritten): what came in, what became of it, what went out."""
    entry = {"at": time.time() if now is None else now, "event": event, **fields}
    d = _dir(state_dir)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "log.jsonl", "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    return entry


def read_log(state_dir=None, since: float | None = None) -> list[dict]:
    try:
        lines = (_dir(state_dir) / "log.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and (since is None or (entry.get("at") or 0) >= since):
            out.append(entry)
    return out


def _tmp(state_dir, stem: str, text: str) -> Path:
    d = _dir(state_dir) / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{stem}-{os.getpid()}-{int(time.time() * 1000)}.md"
    path.write_text(text, encoding="utf-8")
    return path


# ----------------------------------------------------------------------------- who it is, and whether it covers

def registered(conversation: str | None, state: dict | None = None) -> dict | None:
    """The registered inbox session this conversation is, current or past → {session, title, page, current, stopped};
    None for any other conversation. oc_managers.caller_identity labels such a caller `Inbox-NNN` (kind inbox); only
    the current, not stood-down one may rule under Dan's standing permission (oc_steer.rules_refusal)."""
    if not conversation:
        return None
    state = load() if state is None else state
    record = (state.get("sessions") or {}).get(conversation)
    if not record:
        return None
    return {"session": conversation, "title": record.get("title") or "Inbox", "page": record.get("page"),
            "current": state.get("current") == conversation, "stopped": bool(record.get("stopped_at"))}


def host_alive(session: str) -> tuple[bool | None, str]:
    """(alive, why) from the Claude host's record or the OpenCode session; (None, why) when it cannot be read."""
    from oc_standing import read_session

    seen = read_session(session, resumable=True)
    return seen.alive, seen.reason


def _timer_alive(timer: dict | None) -> bool | None:
    """Whether a registered tick or collect process still runs (its pid with the same start, claude_headless.host
    witness); None when it cannot be told."""
    if not timer or not timer.get("pid"):
        return False
    try:
        from claude_headless.host import witness
        seen = witness(timer["pid"])
    except Exception:  # noqa: BLE001
        return None
    if timer.get("witness") is None:
        return seen is not None
    return seen == timer["witness"]


def _claim_alive(claim: dict | None) -> bool | None:
    """Whether a fork doorbell's claim or delivery still has its process, by pid and start witness as a tick's:
    False when it is gone or there is none; None when it cannot be told, which counts as alive (nothing it may still
    deliver is settled or batched)."""
    return _timer_alive(claim) if claim else False


def open_items(state: dict, session: str | None = None) -> list[dict]:
    items = [i for i in (state.get("items") or {}).values() if i.get("state") in OPEN]
    if session:
        items = [i for i in items if i.get("session") == session]
    return sorted(items, key=lambda i: i["n"])


def waiting(state: dict, session: str | None = None) -> list[dict]:
    """Held and urgent items not yet in a batch that is out with the primary: what the next batch carries (a stop
    claimed by a fork's doorbell is neither until settle_claims returns it)."""
    out_now = {n for b in (state.get("batches") or {}).values() if b.get("state") == "sent" for n in b.get("items", [])}
    return [i for i in open_items(state, session) if i["state"] in ("held", "urgent") and i["n"] not in out_now]


def due_at(state: dict, session: str | None = None) -> float | None:
    """When the next batch goes out: at once for an urgent item, else when the window opened plus its cadence."""
    items = waiting(state, session)
    if not items:
        return None
    if any(i["state"] == "urgent" for i in items):
        return min(i.get("held_at") or i["at"] for i in items if i["state"] == "urgent")
    window = state.get("window") or {}
    opened = window.get("opened_at") or min(i.get("held_at") or i["at"] for i in items)
    return opened + float(window.get("every") or EVERY)


# @beacon[
#   id=oc-inbox-agent@status,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Who covers the programs' messages now: covering, starting (first 30 minutes), overdue (late item, batch without its timer, or missing session) or stopped; exit 0 · 3 · 4 · 5. Routes to the inbox while covering or starting. Reports the start and stand-down stamps, program watches, bell and session liveness, including for overdue sessions. No backend read with check_host=False.,
# ]
def status(*, now: float | None = None, state: dict | None = None, check_host: bool = True, alive=None,
           timer_alive=None) -> dict:
    """The current inbox agent's status, from its state (and optionally its session's liveness)."""
    now = time.time() if now is None else now
    state = load() if state is None else state
    current = state.get("current")
    record = (state.get("sessions") or {}).get(current) if current else None
    out = {"status": "stopped", "session": current, "page": None, "title": None, "agent": None,
           "started_at": None, "stopped_at": None, "last_wake_at": None, "next_wake_at": None,
           "wakes": 0, "host": None, "alive": None,
           "reason": "no inbox agent has registered", "open": 0, "unhandled": 0, "due_at": None, "out": None,
           "watching": 0, "bell": None}
    if not record:
        return out
    mine = [w for w in (state.get("watches") or {}).values()
            if w.get("session") == current and w.get("state") in WATCHED]
    rung = (timer_alive or _timer_alive)(record.get("bell")) if record.get("bell") else False
    out.update(watching=len(mine), bell=("live" if rung else "unknown" if rung is None else "down")
               if mine or record.get("bell") else None)
    items = open_items(state, current)
    late = [i for i in items if i["state"] == "new" and now - i["at"] > HANDLE_WITHIN]
    due = due_at(state, current)
    sent = [b for b in (state.get("batches") or {}).values() if b.get("session") == current and b.get("state") == "sent"]
    out.update(page=record.get("page"), title=record.get("title"), agent=record.get("agent"),
               started_at=record.get("started_at"), stopped_at=record.get("stopped_at"),
               wakes=record.get("wakes", 0), last_wake_at=record.get("last_wake_at"), due_at=due,
               next_wake_at=due, open=len([i for i in items if i["state"] != "new"]),
               unhandled=len([i for i in items if i["state"] == "new"]),
               out=sent[0]["id"] if sent else None)
    if record.get("stopped_at") is not None:
        out.update(status="stopped", reason=f"stood down {iso(record['stopped_at'])}")
        return out
    ticking = (timer_alive or _timer_alive)(record.get("timer"))
    if late:
        first = late[0]
        out.update(status="overdue", reason=f"item {first['n']} from {first.get('sender') or '?'} waits for its "
                                            f"disposition since {hhmm(first['at'])} UTC")
    elif sent and ticking is False and now - (sent[0].get("sent_at") or now) > OVERDUE_AFTER:
        out.update(status="overdue", reason=f"batch {sent[0]['id']} went to the primary at "
                                            f"{hhmm(sent[0].get('sent_at') or now)} UTC and nothing collects its reply")
    elif due is not None and now > due + OVERDUE_AFTER and ticking is False:
        out.update(status="overdue", reason=f"a batch due {hhmm(due)} UTC has not gone out (no tick runs)")
    elif record.get("last_wake_at") is None:
        started = record.get("started_at") or 0
        if now - started <= STARTING_GRACE:
            out.update(status="starting", reason=f"started {iso(started)}; nothing settled yet")
        else:
            out.update(status="overdue", reason=f"started {iso(started)} and never settled an item or beat")
    else:
        bits = [f"last wake {iso(record['last_wake_at'])}"]
        if due is not None:
            bits.append(f"{out['open']} waiting, batch due {hhmm(due)} UTC")
        if sent:
            bits.append(f"batch {sent[0]['id']} out with the primary")
        out.update(status="covering", reason="; ".join(bits))
    if check_host:
        live, why = (alive or host_alive)(current)
        out.update(host=why, alive=live)
        if live is False and out["status"] != "overdue":
            out.update(status="overdue", reason=f"{why}: run oc.sh standing ensure")
    return out


def line(report: dict) -> str:
    """One line: the `oc.sh managers` Inbox: line and the text form of `status`."""
    who = " ".join(x for x in (report.get("title"), report.get("session")) if x) or "none"
    bits = [report["status"], who]
    if report.get("page"):
        bits.append(f"page {report['page']}")
    bits.append(report["reason"])
    if report.get("host"):
        bits.append(f"host: {report['host']}")
    if report.get("watching"):
        bits.append(f"watching {report['watching']}, bell {report.get('bell') or 'down'}"
                    + ("" if report["status"] in ("covering", "starting") else
                       ": their stops ring no one now (oc.sh inbox_agent watches)"))
    return " · ".join(bits)


def target(*, state: dict | None = None, check_host: bool = True, now: float | None = None) -> dict | None:
    """The inbox agent as a steer target while it covers or is starting → {session, title, page, backend, status,
    reason}; None otherwise (programs then reach the Manager on duty as before)."""
    report = status(state=state, check_host=check_host, now=now)
    if report["status"] not in ("covering", "starting") or not report.get("session"):
        return None
    return {"session": report["session"], "title": report.get("title") or "Inbox",
            "page": report.get("page"), "status": report["status"], "reason": report["reason"],
            "backend": "claude" if str(report["session"]).startswith("cc-") else "opencode"}


# ----------------------------------------------------------------------------- lifecycle

def _wake(state: dict, session: str, now: float, page: str | None = None) -> dict:
    """Count one completed wake of `session` (a disposition, a tick, or `beat`); the first one with nobody covering
    adopts it as the current inbox. → the session's record."""
    sessions = state.setdefault("sessions", {})
    if session not in sessions:   # a hand-launched inbox: it takes the next Inbox-NNN, so its label parses
        sessions[session] = {"started_at": now, "title": next_title(state, None), "successor_of": None, "agent": None}
    record = sessions[session]
    if page:
        record["page"] = page
    record.update(last_wake_at=now, wakes=int(record.get("wakes", 0)) + 1)
    record.pop("stopped_at", None)
    current = state.get("current")
    if current != session:
        covering = status(now=now, state=state, check_host=False)["status"] in ("covering", "starting")
        if not (current and covering):
            state["current"] = session
    return record


# @beacon[
#   id=oc-inbox-agent@beat,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Registers one completed wake of the inbox (every disposition and tick also counts as one): the first wake with nobody covering adopts the session as the current inbox, so a hand-launched Inbox-001 turns covering; a wake from another session while one covers is recorded but never takes coverage.,
# ]
def beat(session: str, page: str | None = None, *, now: float | None = None, state_dir=None) -> tuple[dict, str | None]:
    now = time.time() if now is None else now
    with transaction(state_dir) as state:
        current = state.get("current")
        _wake(state, session, now, page)
        warning = None
        if state.get("current") != session:
            warning = (f"{current} is the current inbox agent; this wake is recorded but coverage stays with it. Two "
                       "inbox agents must never run: if you are not its successor, stop and tell the Manager.")
        report = status(now=now, state=state, check_host=False)
    return report, warning


# @beacon[
#   id=oc-inbox-agent@stop,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Records one inbox session's stand-down (the handoff's last act, or the Manager's); it never signals or ends a process. Stopping the current inbox makes status read stopped, and programs' messages fall back to the Manager on duty at once.,
# ]
def stop(session: str, *, now: float | None = None, state_dir=None) -> dict:
    now = time.time() if now is None else now
    with transaction(state_dir) as state:
        record = (state.get("sessions") or {}).get(session)
        if record is None:
            raise ValueError(f"{session} is not a registered inbox session")
        record["stopped_at"] = now
        report = status(now=now, state=state, check_host=False)
    log_event("stop", state_dir=state_dir, now=now, session=session)
    return report


def next_title(state: dict, successor_of: str | None) -> str:
    sessions = list((state.get("sessions") or {}).values())
    numbers = [int(m.group(1)) for r in sessions for m in [re.match(r"Inbox-(\d+)", str(r.get("title") or ""))] if m]
    return f"Inbox-{max(numbers + [len(sessions), 1 if successor_of else 0]) + 1:03d}"


def launch(page: str, title: str, agent: str, target_fraction: str = TARGET, *, posture_check: bool = True) -> str:
    """One quick seat on the inbox's own row and session page (its note holds the launch prompt) → its id."""
    command = ["bash", str(OC_SH), "seat", "quick", "--agent", agent, "--socket", page, "--row", ROW,
               "--title", title, "--target", str(target_fraction), "--no-wait"]
    env = None if posture_check else {**os.environ, "OC_SEAT_POSTURE": "off"}
    done = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False, env=env)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    found = re.search(r"QUICK WORKER (cc-[0-9a-f-]{36}|ses_[0-9A-Za-z]+)", done.stdout)
    if done.returncode != 0 or not found:
        raise RuntimeError(f"the seat launch failed (exit {done.returncode}); nothing was registered")
    return found.group(1)


def agent_for(model: str | None, agent: str | None) -> tuple[str, str | None]:
    """--model (grok · kimi · gpt) or --agent → (the quick agent, a warning). An unknown model name warns and keeps
    the default; --agent is passed through as given (the seat launch checks it)."""
    if agent:
        return agent, None
    if not model:
        return AGENT, None
    key = model.strip().lower()
    key = {"grok47": "grok", "kimi31": "kimi", "kimi31-max": "kimi", "sol": "gpt", "sol61": "gpt",
           "sol61-xhigh": "gpt"}.get(key, key)
    if key in MODELS:
        return MODELS[key], None
    return AGENT, f"--model {model!r} is not grok, kimi or gpt: starting {AGENT} (pass --agent for any other seat)"


# @beacon[
#   id=oc-inbox-agent@start,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Launches the next inbox agent on its session page from its standing ladder unless an agent or model is named (fallback quick-grok47sub-high). Registers it as starting on row MGR_TOOL.inbox, target 0.3. Covering or starting requires an exact predecessor; its open items, watches and any sent batch without a collector move to the successor.,
# ]
def start(page: str, *, successor_of: str | None = None, title: str | None = None, agent: str | None = None,
          target_fraction: str = TARGET, now: float | None = None, state_dir=None, launcher=None,
          check_host: bool = True, alive=None) -> dict:
    now = time.time() if now is None else now
    state = load(state_dir)
    current = status(now=now, state=state, check_host=check_host, alive=alive)
    if successor_of and successor_of != current["session"]:
        raise ValueError(f"--successor-of {successor_of}: the current inbox agent is {current['session'] or 'none'}")
    if current["status"] in ("covering", "starting") and successor_of != current["session"]:
        raise ValueError(f"{current['session']} is {current['status']}: never two inbox agents. Hand over with "
                         f"--successor-of {current['session']}, or stop it first.")
    title = title or next_title(state, successor_of)
    explicit = agent is not None
    if not explicit:
        from oc_seat_posture import standing_seat

        pick = standing_seat("inbox_agent", AGENT)
        agent = pick.agent
        print(f"🎛️ inbox agent: {agent} · {pick.detail}", flush=True)
    session = (launcher(page, title, agent, target_fraction) if launcher
               else launch(page, title, agent, target_fraction, posture_check=explicit))
    with transaction(state_dir) as state:
        state.setdefault("sessions", {})[session] = {"page": page, "title": title, "started_at": now, "agent": agent,
                                                     "successor_of": successor_of, "wakes": 0}
        if successor_of:
            # the open items and the watches move to the successor: it settles them, its batches carry them, and
            # its bell rings for them
            for item in (state.get("items") or {}).values():
                if item.get("session") == successor_of and item.get("state") in OPEN + FOR_CALL:
                    item["session"] = session
            for w in (state.get("watches") or {}).values():
                if w.get("session") == successor_of and w.get("state") in WATCHED:
                    w.update(session=session, waiter=None)
            predecessor = state["sessions"].get(successor_of) or {}
            if _timer_alive(predecessor.get("timer")) is False:
                for batch in (state.get("batches") or {}).values():
                    if batch.get("session") == successor_of and batch.get("state") == "sent":
                        batch["session"] = session
        state["current"] = session
        report = status(now=now, state=state, check_host=False)
    log_event("start", state_dir=state_dir, now=now, session=session, title=title, page=page, agent=agent,
              successor_of=successor_of)
    return report


# ----------------------------------------------------------------------------- items: what came in

# @beacon[
#   id=oc-inbox-agent@admit,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=oc_steer's half of every message to the inbox: admit allocates item N before the send (the message carries 📥N), and arrived marks it delivered and logs it (sender, program, how to reply, the text) once the send is confirmed; an item never confirmed stays out of the inbox's queue and its overdue check.,
# ]
def admit(*, session: str, sender: str, sender_kind: str, program: str | None, reply: str | None, sid: str | None,
          verb: str, under: str | None, text: str, now: float | None = None, state_dir=None) -> int:
    now = time.time() if now is None else now
    with transaction(state_dir) as state:
        n = int(state.get("next_item") or 1)
        state["next_item"] = n + 1
        state.setdefault("items", {})[str(n)] = {
            "n": n, "session": session, "at": now, "state": "sending", "sender": sender, "sender_kind": sender_kind,
            "program": program, "reply": reply, "sid": sid, "verb": verb, "under": under, "text": text}
    return n


def arrived(n: int, *, message_id: str | None = None, conversation: str | None = None, record: str | None = None,
            now: float | None = None, state_dir=None) -> None:
    now = time.time() if now is None else now
    with transaction(state_dir) as state:
        item = (state.get("items") or {}).get(str(n))
        if item is None:
            return
        item.update(state="new", at=now, message_id=message_id)
        fields = {k: item.get(k) for k in ("session", "sender", "sender_kind", "program", "reply", "verb", "under",
                                           "text")}
    log_event("in", state_dir=state_dir, now=now, n=n, message_id=message_id, conversation=conversation, **fields)


def tagged(n: int, text: str) -> str:
    """The message body as the inbox reads it: its item number first, so its dispositions can name it."""
    return f"{TOKEN}{n} · {text}"


def _item(state: dict, n) -> dict:
    item = (state.get("items") or {}).get(str(int(n)))
    if item is None or item.get("state") == "sending":
        raise ValueError(f"no inbox item {n} (`oc.sh inbox_agent queue` lists the open ones)")
    if item.get("state") in FOR_CALL:
        who = (item.get("claim") or item.get("delivery") or {}).get("fork") or "a fork"
        raise ValueError(f"item {n} is {item['state']} for {who}'s doorbell, which brings it to the Manager; if that "
                         "call ends first it returns to the batch by itself: leave it")
    return item


def claude_band(posture=None) -> tuple[str | None, str]:
    """Claude's band from `oc.sh posture --json` → (band, why); (None, why) when it cannot be read."""
    try:
        if posture is None:
            done = subprocess.run(["bash", str(OC_SH), "posture", "--json", "--no-view"], capture_output=True,
                                  text=True, timeout=90, check=False)
            posture = json.loads(done.stdout)
        row = next((f for f in posture.get("families") or [] if f.get("family") == "claude"), None)
        band = (row or {}).get("band")
        return band, f"Claude {band or 'unbanded'}"
    except Exception as exc:  # noqa: BLE001 - an unreadable posture warns and keeps 15 minutes
        return None, f"posture unreadable ({str(exc)[:80]})"


def window_every(band: str | None) -> float:
    return HOT_EVERY if band in ("hot", "wall") else EVERY


# @beacon[
#   id=oc-inbox-agent@hold,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The inbox's disposition for anything that needs a decision: item N joins the next batch with the inbox's one- or two-line summary and the sender's recommendation. The first item into an empty window opens it at 15 minutes, or an hour while oc.sh posture reads Claude hot or at its wall (--every overrides); --urgent sends at once (a critical program's HALT, a message for Dan, a runaway spike). Prints the background tick to arm. The bell holds a program's stop itself (wake=False): a script's disposition, not a wake of the inbox.,
# ]
def hold(n: int, summary: str, *, recommends: str | None = None, urgent: bool = False, every: float | None = None,
         session: str | None = None, now: float | None = None, state_dir=None, band_reader=None,
         wake: bool = True) -> dict:
    """`wake` False: the bell holds a ring itself (a script, not a wake of the inbox model)."""
    now = time.time() if now is None else now
    summary = " ".join(str(summary or "").split())
    if not summary:
        raise ValueError("--text: one or two lines saying what the item asks")
    probe = load(state_dir)
    opening = not waiting(probe) and not urgent and every is None
    band, why = (band_reader or claude_band)() if opening else (None, "")
    with transaction(state_dir) as state:
        item = _item(state, n)
        if item["state"] not in ("new", "held", "urgent"):
            raise ValueError(f"item {n} is already {item['state']}")
        owner = session or item.get("session") or state.get("current")
        if wake:
            _wake(state, owner, now)
        if not waiting(state) and not urgent:
            state["window"] = {"opened_at": now, "every": every or window_every(band),
                               "why": f"--every {int((every or 0) // 60)}m" if every else why}
        elif every and not urgent:
            state.setdefault("window", {"opened_at": now})["every"] = every
        item.update(state="urgent" if urgent else "held", summary=summary, recommends=recommends, held_at=now)
        due = due_at(state)
        record = (state.get("sessions") or {}).get(owner) or {}
        ticking = _timer_alive(record.get("timer"))
    log_event("urgent" if urgent else "held", state_dir=state_dir, now=now, n=n, summary=summary,
              recommends=recommends, due=due)
    return {"n": n, "due": due, "urgent": urgent, "ticking": bool(ticking), "window": (load(state_dir).get("window"))}


# @beacon[
#   id=oc-inbox-agent@finding,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Hold the hourly check-in's finding as an inbox item, or record it as known. Remember its KEY across successors; --again holds a reminder. A stop the bell already rang is one item, but a repeat finish settled by the bell never stands in for a new finding.,
# ]
def finding(key: str, text: str, *, program: str | None = None, recommends: str | None = None, urgent: bool = False,
            again: bool = False, known: bool = False, session: str | None = None, now: float | None = None,
            state_dir=None, band_reader=None) -> dict:
    now = time.time() if now is None else now
    key, text = " ".join(str(key or "").split()), " ".join(str(text or "").split())
    if not key or not text:
        raise ValueError("a finding needs its KEY and --text")
    state = load(state_dir)
    owner = _session_of(state, session)
    if not owner:
        raise ValueError("no inbox agent is registered")
    seen = (state.get("findings") or {}).get(key)
    if seen and not again:
        return {"key": key, "held": False, "seen": seen}
    if known:
        with transaction(state_dir) as st:
            st.setdefault("findings", {})[key] = {"at": now, "state": "known", "session": owner}
        log_event("known", state_dir=state_dir, now=now, key=key, text=text)
        return {"key": key, "held": False, "known": True}
    rung = next((w for w in (state.get("watches") or {}).values() if program and not again and w.get("state") == "rang"
                  and not w.get("repeat_of") and ap_core(w.get("program")) == ap_core(program)), None)
    if rung:   # the bell already rang for this program's stop, and the program has taken no input since: one item
        seen = {"at": rung.get("rang_at") or now, "state": "rung", "n": rung.get("last_item"), "session": owner}
        with transaction(state_dir) as st:
            st.setdefault("findings", {})[key] = seen
        log_event("merged", state_dir=state_dir, now=now, n=seen["n"], key=key, program=program, by="check-in")
        return {"key": key, "held": False, "seen": seen}
    title =((state.get("sessions") or {}).get(owner) or {}).get("title") or "Inbox"
    summary = f"Reminder (first reported {hhmm(seen['at'])} UTC): {text}" if seen else text
    n = admit(session=owner, sender=f"{title} check-in", sender_kind="checkin", program=program, reply=None, sid=None,
              verb="writes", under=None, text=summary, now=now, state_dir=state_dir)
    arrived(n, now=now, state_dir=state_dir)
    result = hold(n, summary, recommends=recommends, urgent=urgent, session=owner, now=now, state_dir=state_dir,
                  band_reader=band_reader)
    with transaction(state_dir) as st:
        st.setdefault("findings", {})[key] = {"at": (seen or {}).get("at", now), "state": "reported", "n": n,
                                               "session": owner, "reminded_at": now if seen else None}
    return {**result, "key": key, "held": True, "reminder": bool(seen)}


# @beacon[
#   id=oc-inbox-agent@pending_relay,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=A fork that ended STEERED pending leaves one held batch item while the inbox covers or is starting, so an unlaunched relay comes back to the Manager in a batch. Deduped by receipt. Not covering, or no inbox: nothing filed. Does not arm the tick; when the result says none runs, the caller wakes the inbox to arm its own.,
# ]
def pending_relay(receipt: str, text: str, *, program: str | None = None, recommends: str | None = None,
                  now: float | None = None, state_dir=None, band_reader=None) -> dict:
    """File one pending-relay item for the batch, or filed=False when no covering inbox can hold it.

    The doorbell calls this after a fork's STEERED pending report. A second call for the same
    receipt does not file again. wake=False: a script's item, not a wake of the inbox model."""
    now = time.time() if now is None else now
    receipt = " ".join(str(receipt or "").split())
    text = " ".join(str(text or "").split())
    if not receipt or not text:
        return {"filed": False, "why": "missing"}
    report = status(now=now, state=load(state_dir), check_host=False)
    if report.get("status") not in ("covering", "starting") or not report.get("session"):
        return {"filed": False, "why": report.get("status") or "stopped"}
    key = f"pending relay {receipt}"
    seen = (load(state_dir).get("findings") or {}).get(key)
    if seen:
        return {"filed": False, "why": "already", "seen": seen, "key": key}
    owner = report["session"]
    # sender "forklift" is the stored value for any fork's pending relay (kept: items already filed read the same).
    n = admit(session=owner, sender="forklift", sender_kind="pending-relay", program=program, reply=None,
              sid=None, verb="writes", under=None, text=text, now=now, state_dir=state_dir)
    arrived(n, now=now, state_dir=state_dir)
    held = hold(n, text, recommends=recommends, session=owner, now=now, state_dir=state_dir,
                band_reader=band_reader or (lambda: ("cold", "forklift pending relay")), wake=False)
    with transaction(state_dir) as st:
        st.setdefault("findings", {})[key] = {"at": now, "state": "reported", "n": n, "session": owner}
    return {"filed": True, "n": n, "ticking": held["ticking"], "due": held["due"], "key": key}


# @beacon[
#   id=oc-inbox-agent@done,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The inbox's disposition for pure bookkeeping (an acknowledgement, a report that needs no reply, a progress note, a record-only receipt): item N is settled with an optional note, sends nothing and never reaches the primary.,
# ]
def done(n: int, note: str | None = None, *, session: str | None = None, now: float | None = None,
         state_dir=None) -> dict:
    now = time.time() if now is None else now
    with transaction(state_dir) as state:
        item = _item(state, n)
        _wake(state, session or item.get("session") or state.get("current"), now)
        item.update(state="done", note=note, settled_at=now)
    log_event("done", state_dir=state_dir, now=now, n=n, note=note)
    return item


def route_of(item: dict) -> tuple[str | None, str | None]:
    """(target handle, session id) from the sender's steer route, else its program, else (None, None)."""
    route = item.get("reply") or ""
    m = re.search(r'oc\.sh steer "(\[ap:[A-Za-z0-9]+\])"(?:\s+--sid\s+(\S+))?', route)
    if m:
        return m.group(1), m.group(2)
    return (item.get("program"), None) if item.get("program") else (None, None)


# @beacon[
#   id=oc-inbox-agent@reply,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The inbox's own answer to item N's sender, one recorded steer to the sender's own reply route: bookkeeping as `Inbox-NNN writes:` (where a record is, a queue confirmation), or with rules=True (`inbox_agent rule N`) its ruling on a halt the halt bar clearly answers, `Inbox-NNN rules, under [ap:9YT8P2]:`, its own under Dan's standing permission and never Dan's or the primary's (logged ruled). Everything else goes to the primary in a batch.,
# ]
def reply(n: int, text: str, *, rules: bool = False, session: str | None = None, now: float | None = None,
          state_dir=None, send=None) -> int:
    now = time.time() if now is None else now
    state = load(state_dir)
    item = _item(state, n)
    program, sid = route_of(item)
    if not program:
        raise ValueError(f"item {n} from {item.get('sender')} takes no {'ruling' if rules else 'reply'} (no reply "
                         "route): settle it with done, or hold it for the batch")
    import oc_steer
    verb = ["--rules", "--under", oc_steer.INBOX_PERMISSION] if rules else ["--asks"]
    argv = [program] + verb + ["--record", "--file", str(_tmp(state_dir, "rule" if rules else "reply", text))] \
        + (["--sid", sid] if sid else [])
    rc, out = (send or steer)(argv)
    with transaction(state_dir) as state:
        item = _item(state, n)
        _wake(state, session or item.get("session") or state.get("current"), now)
        if rc == 0:
            item.update(state="ruled" if rules else "answered", note=text, settled_at=now)
    log_event("ruled" if rules else "replied", state_dir=state_dir, now=now, n=n, to=program, sid=sid, text=text,
              rc=rc, **({"under": oc_steer.INBOX_PERMISSION, "record": record_handle(out)} if rules else {}))
    if rc != 0:
        print(out[-2000:])
    return rc


# ----------------------------------------------------------------------------- one steer, in this process

def steer(argv: list[str], *, relay: dict | None = None, on_delivered=None, quiet: bool = True) -> tuple[int, str]:
    """One `oc.sh steer` in this process, so the label and route come from oc_steer itself and the caller's identity
    is this session's own → (exit code, its printed output). `relay` (the primary's number, authority and this inbox's
    title) and `on_delivered` (the delivered conversation and message id) are reachable from code only."""
    import oc_steer
    buf = io.StringIO()
    stream = buf if quiet else sys.stdout
    with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
        try:
            ns = oc_steer.build_parser().parse_args(argv)
            ns.relay, ns.on_delivered = relay, on_delivered
            rc = asyncio.run(oc_steer.run(ns))
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
            if not isinstance(e.code, int) and e.code:
                print(e.code)
    return (0 if rc is None else int(rc)), buf.getvalue()


def record_handle(output: str) -> str | None:
    m = re.search(r"📨 recorded under .*? → (\[ap:[A-Z0-9]+\])", output or "")
    return m.group(1) if m else None


# ----------------------------------------------------------------------------- batches

def next_batch_id(state: dict) -> str:
    n = int(state.get("next_batch") or 1)
    state["next_batch"] = n + 1
    return f"B{n:04d}"


# @beacon[
#   id=oc-inbox-agent@compose_batch,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Compose the primary's batch: each item's sender, route, summary and recommendation. Show optional repeat-stop details and the clean finish's (noted) hint only in room left under the existing send cap, never at the expense of a batch item or the reply format.,
# ]
def compose_batch(batch_id: str, items: list[dict], *, title: str, now: float, urgent: bool = False) -> str:
    """Compose the required batch first so finish annotations cannot make it too long to send."""
    head = (f"{'⚡ Urgent' if urgent else '📦 Batch'} {batch_id} · {len(items)} item{'' if len(items) == 1 else 's'} · "
            f"{title} · {hhmm(now)} UTC")
    lines = [head, ""]
    details, hints = [], []
    for k, item in enumerate(items, 1):
        who = item.get("sender") or "?"
        target = item.get("program") or route_of(item)[0]
        where = f" · {target}" if target and target not in who else ""
        again = f" · asked {item['asked']}× before" if item.get("asked") else ""
        rec = f" Recommends: {item['recommends']}" if item.get("recommends") else ""
        if item.get("sender_kind") == "doorbell":
            if detail := item.get("stop_detail"):
                details.append((len(lines), detail))
            if item.get("clean_finish"):
                hints.append((len(lines), " · `(noted)` if no reply is needed; a reply wakes the Conductor."))
        lines.append(f"{batch_id}.{k} · {who}{where} · {TOKEN}{item['n']} {hhmm(item['at'])}{again} · "
                     f"{item.get('summary') or ''}{rec}")
    lines += ["", f"Reply in your own chat, one line per item: `{batch_id}.N → [ap:TARGET]: your words` (use the program "
                  "root or standing agent's current page; after the "
                  "handle, `(rules, under [ap:X])` for your ruling under that delegation, `(Dan rules)` for Dan's "
                  "own: his words, quoted, and at most one plain sentence of what they decide; anything you add goes "
                  "on a second line for the item with `(adds)`, sent in the same message as yours), "
                  f"`{batch_id}.N (noted)` to settle it with no message, `{batch_id} (hold)` to keep them all. "
                  "I send only those lines, each under your own label; I ignore the rest."]
    if details or hints:
        from oc_steer import INBOX_CAP

        spare = INBOX_CAP - sum(map(len, lines)) - len(lines) + 1  # include the newline separators
        for index, extra in details + hints:
            if len(extra) <= spare:
                lines[index] += extra
                spare -= len(extra)
    return "\n".join(lines)


# @beacon[
#   id=oc-inbox-agent@parse_reply,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The guard on the primary's batch reply: only lines that echo this batch's id in the format count (`B0007.N → [ap:PROG] [(rules, under [ap:X]) | (Dan rules) | (adds)]: text`, `B0007.N (noted)`, `B0007 (hold)`), each on its own line; every other line of the reply is ignored, and a line naming an item the batch does not have is reported, never sent. An (adds) line joins the (Dan rules) line of its item and target as the primary's own reading; with none it is the primary's own message.,
# ]
def parse_reply(text: str, batch_id: str, size: int) -> tuple[list[dict], list[str]]:
    """→ (the batch's answer lines, the ignored lines that looked like answers but did not fit). An `(adds)` line is
    the primary's own reading of Dan's ruling: it rides the `(Dan rules)` line of the same item and target as its
    `adds` (sent below his words in one message, oc_steer --adds-file), and with no such line it is sent as the
    primary's own words."""
    lines, odd = [], []
    for raw in (text or "").splitlines():
        m = REPLY_LINE.match(raw)
        if not m:
            if re.search(rf"\b{re.escape(batch_id)}\b", raw) and re.search(ARROW, raw):
                odd.append(raw.strip())
            continue
        if m.group("batch") != batch_id:
            continue
        item = int(m.group("item")) if m.group("item") else None
        if item is not None and not 1 <= item <= size:
            odd.append(raw.strip())
            continue
        if m.group("settle"):
            if item is None and m.group("settle") != "hold":
                odd.append(raw.strip())
                continue
            lines.append({"item": item, "settle": "hold" if m.group("settle") == "hold" else "noted"})
            continue
        auth = (m.group("auth") or "").lower()
        kind = "dan" if auth == "dan rules" else "adds" if auth == "adds" else "rules" if auth else "writes"
        under = re.search(r"\[ap:[A-Za-z0-9]+\]", m.group("auth")).group(0) if kind == "rules" else None
        lines.append({"item": item, "target": m.group("target"), "kind": kind, "under": under,
                      "text": m.group("text").strip()})
    rulings = {(line["item"], ap_core(line["target"])): line for line in lines if line.get("kind") == "dan"}
    kept = []
    for line in lines:
        if line.get("kind") != "adds":
            kept.append(line)
        elif (ruling := rulings.get((line["item"], ap_core(line["target"])))) is not None:
            ruling["adds"] = f"{ruling['adds']}\n\n{line['text']}" if ruling.get("adds") else line["text"]
        else:
            kept.append({**line, "kind": "writes"})
    return kept, odd


def ap_core(handle) -> str | None:
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return m.group(1).upper() if m else None


def send_to_primary(text: str, *, urgent: bool, max_s: float, state_dir=None) -> dict:
    """The batch (or a follow-up) to the current primary itself, as this inbox's own words: when its turn is closed
    (--queue: never into Dan's turn) unless urgent → {rc, conversation, message_id, number, record, output}."""
    got: dict = {}
    argv = ["--manager", "primary", "--asks", "--record", "--file", str(_tmp(state_dir, "batch", text))]
    if not urgent:
        argv += ["--queue", "--max", str(int(max(60, max_s)))]
    rc, out = steer(argv, on_delivered=got.update)
    return {"rc": rc, "conversation": got.get("conversation"), "message_id": got.get("message_id"),
            "number": got.get("target"), "record": record_handle(out), "output": out}


def wait_reply(conversation: str, message_id: str, *, deadline: float) -> tuple[str, str]:
    """The primary's reply to one message, read from its own conversation (oc_ask's answer window: the turn it
    opened, or the rest of the turn it landed in) → ("answered", text) · ("not yet" | "attention" | "unknown", why)."""
    import oc_ask
    if str(conversation).startswith("cc-"):
        import oc_claude
        host = oc_claude.connect(require_seats=False, wait=True)
        return oc_ask.wait_claude(host, conversation, message_id, deadline=deadline, out=lambda *_: None)
    verdict, text, _ = oc_ask.wait_opencode(conversation, message_id, deadline=deadline, out=lambda *_: None)
    return verdict, text


def relay_send(*, target: str, sid: str | None, text: str, kind: str, under: str | None, number: str, via: str,
               state_dir=None, adds: str | None = None) -> tuple[int, str]:
    """One answer line to its program (or the asking worker), under the primary's own label: `Manager-Session-NNN
    writes:` / `rules, under [ap:X]:` / `Dan rules:`, its tail naming the inbox (`via Inbox-NNN`). `adds` (a `Dan rules`
    line's `(adds)` lines) goes below his words in the same message, labelled as the primary's own reading."""
    argv = [target, "--record", "--file", str(_tmp(state_dir, "relay", text))] + (["--sid", sid] if sid else [])
    argv += ["--asks"] if kind == "writes" else ["--rules"] + (["--under", under] if under else [])
    if adds and kind == "dan":
        argv += ["--adds-file", str(_tmp(state_dir, "adds", adds))]
    return steer(argv, relay={"number": number, "via": via, "dan": kind == "dan", "under": under})


# @beacon[
#   id=oc-inbox-agent@settle,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Fans out the primary's lines through steer by program, explicit worker route or standing agent page; a Dan rules line carries its (adds) lines below his words in the same message. Logs delivery diagnostics on failed relays. Noted settles an item without sending; unanswered items ride the next batch.,
# ]
def settle(batch_id: str, lines: list[dict], *, relay=None, now: float | None = None, state_dir=None) -> dict:
    now = time.time() if now is None else now
    state = load(state_dir)
    batch = (state.get("batches") or {})[batch_id]
    numbers = batch["items"]
    items = {n: (state.get("items") or {}).get(str(n)) or {} for n in numbers}
    via = (state.get("sessions") or {}).get(batch["session"], {}).get("title") or "Inbox"
    hold_all = any(line.get("settle") == "hold" and line.get("item") is None for line in lines)
    sent, failed, noted, answered = [], [], [], set()
    done_keys = set((batch.get("relays") or {}).keys())
    for line in lines:
        if line.get("settle"):
            if line["item"] is not None and line["settle"] == "noted":
                noted.append(numbers[line["item"] - 1])
            continue
        n = numbers[line["item"] - 1] if line["item"] else None
        item = items.get(n) or {}
        adds = {"adds": line["adds"]} if line.get("adds") else {}
        sent_text = line["text"] + (f"\n\n{adds['adds']}" if adds else "")
        key = f"{line['item'] or 0}:{hashlib.sha1(sent_text.encode('utf-8')).hexdigest()[:12]}"
        if key in done_keys:
            if n:
                answered.add(n)
            continue
        program, sid = route_of(item) if item else (None, None)
        sid = sid if program and ap_core(program) == ap_core(line["target"]) else None
        rc, out = (relay or relay_send)(target=line["target"], sid=sid, text=line["text"], kind=line["kind"],
                                       under=line.get("under"), number=batch["number"], via=via, state_dir=state_dir,
                                       **adds)
        entry = {"item": n, "target": line["target"], "sid": sid, "kind": line["kind"], "under": line.get("under"),
                 "text": line["text"], **adds, "rc": rc, "at": now, "record": record_handle(out)}
        if rc != 0:
            entry["output"] = out[-1500:].strip()
        log_event("relayed", state_dir=state_dir, now=now, batch=batch_id, **entry)
        with transaction(state_dir) as st:
            st["batches"][batch_id].setdefault("relays", {})[key] = entry
        if rc == 0:
            sent.append(entry)
            if n:
                answered.add(n)
        else:
            failed.append(entry)
    with transaction(state_dir) as st:
        b = st["batches"][batch_id]
        left = []
        for n in numbers:
            item = (st.get("items") or {}).get(str(n))
            if not item or item.get("state") not in OPEN:
                continue
            if n in answered:
                item.update(state="relayed", batch=batch_id, settled_at=now)
            elif n in noted:
                item.update(state="noted", batch=batch_id, settled_at=now)
            else:
                item["asked"] = int(item.get("asked") or 0) + (0 if hold_all else 1)
                left.append(n)
        b.update(state="answered", answered_at=now, left=left)
        if left and not st.get("window"):
            st["window"] = {"opened_at": now, "every": EVERY, "why": f"carried over from {batch_id}"}
    for n in noted:
        log_event("noted", state_dir=state_dir, now=now, batch=batch_id, n=n)
    return {"sent": sent, "failed": failed, "noted": noted, "left": left, "hold": hold_all}


def _register_timer(session: str, kind: str, due: float | None, batch: str | None, state_dir=None) -> None:
    try:
        from claude_headless.host import witness
        seen = witness(os.getpid())
    except Exception:  # noqa: BLE001
        seen = None
    with transaction(state_dir) as state:
        record = state.setdefault("sessions", {}).setdefault(session, {"started_at": time.time()})
        record["timer"] = {"pid": os.getpid(), "witness": seen, "kind": kind, "due": due, "batch": batch}


def _clear_timer(session: str, state_dir=None) -> None:
    with transaction(state_dir) as state:
        record = (state.get("sessions") or {}).get(session)
        if record and (record.get("timer") or {}).get("pid") == os.getpid():
            record["timer"] = None


def _session_of(state: dict, session: str | None) -> str | None:
    if session:
        return session
    own = os.environ.get("OPENCODE_SESSION_ID") or os.environ.get("CC_CONTEXT_EXECUTION_ID")
    if own and own in (state.get("sessions") or {}):
        return own
    return state.get("current")


# @beacon[
#   id=oc-inbox-agent@tick,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The batch timer, run in the inbox's own background shell: registers itself, sleeps to the batch's due time, composes one batch of everything waiting, sends it to the current primary once the primary's turn is closed (urgent: at once), then collects and fans out the reply (collect). Nothing waiting sends nothing. A primary still mid-turn at --max keeps the items for the next tick (exit 2).,
# ]
def tick(*, now_flag: bool = False, max_s: float = TICK_MAX, session: str | None = None, state_dir=None,
         sleep=time.sleep, clock=time.time, sender=None, waiter=None, relay=None, publisher=None, out=print) -> int:
    state = load(state_dir)
    session = _session_of(state, session)
    if not session:
        out("No inbox agent is registered: nothing to tick.")
        return 2
    due = clock() if now_flag else due_at(state, session)
    _register_timer(session, "tick", due, None, state_dir)
    try:
        if due is not None and due > clock():
            out(f"⏳ batch due {hhmm(due)} UTC: sleeping {int(due - clock())} s")
            sleep(max(0.0, due - clock()))
        with contextlib.suppress(Exception):   # a fork-claimed stop that cannot reach the Manager rides this batch
            settle_claims(state_dir=state_dir, now=clock())
        with transaction(state_dir) as st:
            st.setdefault("sessions", {}).setdefault(session, {})
            items = waiting(st, session)
            if not items:
                _wake(st, session, clock())
                batch = None
            else:
                now = clock()
                urgent = now_flag or any(i["state"] == "urgent" for i in items)
                batch_id = next_batch_id(st)
                title = st["sessions"][session].get("title") or "Inbox"
                text = compose_batch(batch_id, items, title=title, now=now, urgent=urgent)
                batch = {"id": batch_id, "session": session, "items": [i["n"] for i in items], "created_at": now,
                         "urgent": urgent, "text": text, "state": "composed"}
                st.setdefault("batches", {})[batch_id] = batch
                st["window"] = None
                _wake(st, session, now)
        if batch is None:
            out("Nothing waits: no batch sent.")
            return 0
        got = (sender or send_to_primary)(batch["text"], urgent=batch["urgent"], max_s=max_s, state_dir=state_dir)
        if got["rc"] != 0 or not got.get("message_id"):
            with transaction(state_dir) as st:
                st["batches"][batch["id"]]["state"] = "unsent"
                st["window"] = st.get("window") or {"opened_at": clock(), "every": EVERY,
                                                    "why": f"{batch['id']} not sent"}
            log_event("unsent", state_dir=state_dir, batch=batch["id"], rc=got["rc"], output=got["output"][-1500:])
            out(f"⏳ {batch['id']} not sent (exit {got['rc']}): the primary stayed mid-turn or could not be reached. "
                f"Its items wait; arm the tick again in the background.\n{got['output'][-800:]}")
            return 2
        with transaction(state_dir) as st:
            b = st["batches"][batch["id"]]
            b.update(state="sent", sent_at=clock(), conversation=got["conversation"], message_id=got["message_id"],
                     number=got.get("number"), record=got.get("record"))
        log_event("batched", state_dir=state_dir, batch=batch["id"], items=batch["items"], urgent=batch["urgent"],
                  to=f"Manager-Session-{got.get('number')}", conversation=got["conversation"],
                  message_id=got["message_id"], record=got.get("record"), text=batch["text"])
        out(f"📦 {batch['id']} sent to Manager-Session-{got.get('number')} ({len(batch['items'])} item(s)"
            f"{', urgent' if batch['urgent'] else ''}); waiting for its reply")
        return collect(batch["id"], max_s=max_s, state_dir=state_dir, clock=clock, sender=sender, waiter=waiter,
                       relay=relay, publisher=publisher, out=out, registered=True)
    finally:
        _clear_timer(session, state_dir)


# @beacon[
#   id=oc-inbox-agent@collect,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Reads the primary's reply to a sent batch from the primary's own conversation and fans it out (settle). A reply with no line for this batch is asked about once, in one short message, and never guessed; a second reply without one keeps the items for the next batch (exit 4). No reply yet at --max: exit 2, collect again.,
# ]
def collect(batch_id: str, *, max_s: float = TICK_MAX, state_dir=None, clock=time.time, sender=None, waiter=None,
            relay=None, publisher=None, out=print, registered: bool = False) -> int:
    state = load(state_dir)
    batch = (state.get("batches") or {}).get(batch_id)
    if not batch:
        raise ValueError(f"no batch {batch_id}")
    if batch.get("state") != "sent":
        out(f"{batch_id} is {batch.get('state')}: nothing to collect.")
        return 0
    if not registered:
        _register_timer(batch["session"], "collect", None, batch_id, state_dir)
    try:
        deadline = time.monotonic() + max_s
        verdict, text = (waiter or wait_reply)(batch["conversation"], batch["message_id"], deadline=deadline)
        if verdict != "answered":
            out(f"⏳ {batch_id}: {verdict}: {text}. Collect it again in the background: "
                f"oc.sh inbox_agent collect {batch_id}")
            return 2 if verdict == "not yet" else 4
        lines, odd = parse_reply(text, batch_id, len(batch["items"]))
        log_event("answered", state_dir=state_dir, batch=batch_id, lines=len(lines), ignored=odd, text=text)
        if not lines and not batch.get("asked_again"):
            follow = (f"{TOKEN} {batch_id}: your reply had no answer line for it. Answer each item on its own line: "
                      f"`{batch_id}.N → [ap:PROG]: …` (with `(rules, under [ap:X])` or `(Dan rules)` after the "
                      f"handle for a ruling), `{batch_id}.N (noted)`, or `{batch_id} (hold)`.")
            got = (sender or send_to_primary)(follow, urgent=False, max_s=max_s, state_dir=state_dir)
            with transaction(state_dir) as st:
                st["batches"][batch_id]["asked_again"] = {"at": clock(), "message_id": got.get("message_id"),
                                                          "rc": got["rc"]}
            log_event("asked-again", state_dir=state_dir, batch=batch_id, rc=got["rc"],
                      message_id=got.get("message_id"))
            if got["rc"] == 0 and got.get("message_id"):
                verdict, text = (waiter or wait_reply)(got["conversation"] or batch["conversation"],
                                                       got["message_id"], deadline=time.monotonic() + max_s)
                if verdict == "answered":
                    lines, odd = parse_reply(text, batch_id, len(batch["items"]))
                    log_event("answered", state_dir=state_dir, batch=batch_id, lines=len(lines), ignored=odd,
                              text=text, again=True)
        if not lines:
            with transaction(state_dir) as st:
                st["batches"][batch_id].update(state="unanswered", answered_at=clock())
                for n in st["batches"][batch_id]["items"]:
                    item = (st.get("items") or {}).get(str(n))
                    if item and item.get("state") in OPEN:
                        item["asked"] = int(item.get("asked") or 0) + 1
                if not st.get("window"):
                    st["window"] = {"opened_at": clock(), "every": EVERY, "why": f"{batch_id} unanswered"}
            log_event("unanswered", state_dir=state_dir, batch=batch_id)
            out(f"⚠️ {batch_id}: the primary's reply had no answer line for it, asked once: its items wait for the "
                "next batch. Nothing was guessed or sent.")
            return 4
        result = settle(batch_id, lines, relay=relay, state_dir=state_dir, now=clock())
        out(f"✅ {batch_id} answered: {len(result['sent'])} sent, {len(result['noted'])} noted, "
            f"{len(result['failed'])} failed, {len(result['left'])} still open"
            + (" (held by the primary)" if result["hold"] else ""))
        for entry in result["sent"]:
            out(f"   ➜ {entry['target']}{' (' + entry['sid'] + ')' if entry['sid'] else ''} · {entry['kind']}"
                f"{' under ' + entry['under'] if entry['under'] else ''}{' + adds' if entry.get('adds') else ''}"
                f" · {entry['text'][:100]}"
                + (f" · {entry['record']}" if entry["record"] else ""))
        for entry in result["failed"]:
            out(f"   ❌ {entry['target']} (exit {entry['rc']}): {entry['output'][-300:]}")
        for raw in odd:
            out(f"   ⚠️ ignored (not an answer line for {batch_id}): {raw[:160]}")
        if result["left"]:
            out(f"   {len(result['left'])} item(s) still open ({', '.join(TOKEN + str(n) for n in result['left'])}): "
                "they ride the next batch; arm the tick again in the background (oc.sh inbox_agent tick)")
        else:
            later = [i["n"] for i in waiting(load(state_dir), batch["session"])]   # held while this batch was out
            if later:
                out(f"   {len(later)} item(s) held since ({', '.join(TOKEN + str(n) for n in later)}) ride the next "
                    "batch: arm the tick again in the background (oc.sh inbox_agent tick)")
        try:
            (publisher or publish)(state_dir=state_dir)
        except Exception as exc:  # noqa: BLE001 - the Workflowy copy of the log is best effort
            out(f"   (the day's log was not published to Workflowy: {str(exc)[:120]})")
        return 4 if result["failed"] else 0
    finally:
        if not registered:
            _clear_timer(batch["session"], state_dir)


# ----------------------------------------------------------------------------- doorbells: the programs' stops

WATCHED = ("open", "rang")   # a watch waiting for its target to stop (open), or for its program to move again (rang)
BELL_LAP = 15.0              # seconds between the bell's looks at its waits
WAIT_MAX = 3000              # one `seat wait` child's --max: a child still running there is re-armed by the bell itself
WAIT_TAIL = 3000             # characters of final text requested from the wait
EXIT_STILL, EXIT_UNSURE = 2, 5   # `seat wait`'s still running and UNKNOWN (oc_backend.EXIT_RUNNING / EXIT_UNKNOWN)
MARK_EVERY = 60.0            # seconds between looks at a rang watch's newest input (a new input re-opens the watch)
MARK_LATER = 600.0           # the same, once its ring is an hour old
RESOLVE_EVERY = 300.0        # seconds between looks for the live Conductor of a program watch that has none
HANDOVER_GRACE = 30.0        # a stopped Conductor's registry is read again this long after its stop (a self-resume)
LAST_WORDS = 600             # raw last words retained in the ring record
LAST_WORDS_EXCERPT = 160     # maximum characters in the batch teaser, including any omission marks
NEEDS_LOOK = ("halt",)       # ring kinds the inbox model reads itself (the halt bar)
_RULE_LINE = re.compile(r"^\s*[-─━]{20,}\s*$")
_QUICK_PIN = re.compile(r"📌 (?:result \S+|no result yet) · quick_state \S+ · program \S+")
_HUMAN_POINTER = re.compile(r"\bFor the human[ \t]+→[ \t]+(\[ap:[A-Za-z0-9]{4,}\])")
_SENTENCE_TOKEN = re.compile(r"""`+[^`]+`+|(?P<end>[.!?]+["'”’)\]*_]*)(?=\s|$)""")
_ABBREVIATION = re.compile(r"(?:\b(?:e\.g|i\.e|mr|mrs|ms|dr|prof|vs)|\b(?:[a-z]\.)+[a-z])\.$", re.I)
# Whole final replies only. A closing phrase followed by any new words is not a receipt.
_CLOSING_WORDS = re.compile(
    r"(?:(?:Acknowledged(?: via the Manager channel| to Manager Session [0-9]{1,4}| through Inbox-[0-9]{1,4})?"
    r"|Noted|Thanks(?: for relaying it)?)\.(?: |$))?"
    r"(?:The program (?:is|remains) closed\.|No further work is pending\.|Nothing remains to do\.)?",
    re.IGNORECASE)


def _is_session(handle) -> bool:
    return str(handle or "").strip().startswith(("cc-", "ses_"))


def _ap(handle) -> str | None:
    core = ap_core(handle)
    return f"[ap:{core}]" if core and re.fullmatch(r"[A-Z0-9]{4,}", core) else None


def _sent(state: dict) -> set:
    """The item numbers out with the primary in a sent batch."""
    return {n for b in (state.get("batches") or {}).values() if b.get("state") == "sent" for n in b.get("items", [])}


def _ever_out(state: dict, n: int) -> bool:
    """Item N is or was in a batch composed for the primary (any but an unsent one): never claimed or delivered."""
    return any(n in (b.get("items") or []) for b in (state.get("batches") or {}).values() if b.get("state") != "unsent")


def program_conductor(program: str) -> str | None:
    """A program's current Conductor session (oc_common.current_conductor: its newest live registry row), or None."""
    from oc_common import WorkflowyHTTP, current_conductor
    found = asyncio.run(asyncio.wait_for(current_conductor(program, workflowy=WorkflowyHTTP), 90))
    return str(found[0]) if found else None


def describe_target(handle: str) -> dict:
    """Resolve a program root to its current Conductor, or read a session's own program, socket and role."""
    h = str(handle or "").strip().strip("`'\"")
    if not _is_session(h):
        program = _ap(h)
        if not program:
            raise ValueError(f"{handle!r} is neither a session id (cc-…, ses_…) nor a program root ([ap:PROG])")
        try:
            return {"target": program_conductor(program), "program": program, "conductor": True, "why": None}
        except Exception as exc:  # noqa: BLE001 - the bell looks for its Conductor again
            return {"target": None, "program": program, "conductor": True,
                    "why": f"its Conductor could not be read now ({' '.join(str(exc).split())[:120]})"}
    try:
        from oc_stamp import ap_handle

        if h.startswith("cc-"):
            import oc_claude
            host = oc_claude.connect(require_seats=False, wait=False)
            eid = oc_claude.exact_id(h, host)
            record = host.call("state", execution_id=eid, wait=False) or {}
            labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
            program = _ap(record.get("program") or labels.get("program_core"))
            socket = record.get("socket")
            return {"target": eid, "program": program, "socket": ap_handle(socket) or socket,
                    "conductor": "conductor" in (record.get("role"), labels.get("kind")), "why": None}
        from oc_client import oc_get
        session = oc_get(f"/api/session/{h}", timeout=20) or {}
        md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
        socket = md.get("socket")
        return {"target": session.get("id") or h, "program": _ap(md.get("program")),
                "socket": ap_handle(socket) or socket, "conductor": md.get("kind") == "conductor", "why": None}
    except Exception as exc:  # noqa: BLE001 - watched as given: its stop still rings
        return {"target": h, "program": None, "conductor": False,
                "why": f"its own record could not be read ({' '.join(str(exc).split())[:120]})"}


def _find_watch(state: dict, handle) -> dict | None:
    """A watch by its key, its target, or its program (a root handle or core)."""
    h = str(handle or "").strip().strip("`'\"")
    watches = list((state.get("watches") or {}).values())
    core = None if _is_session(h) else ap_core(h)
    return (next((w for w in watches if w.get("key") == h), None)
            or next((w for w in watches if w.get("target") == h), None)
            or next((w for w in watches if core and ap_core(w.get("program")) == core and w.get("state") in WATCHED),
                    None))


# @beacon[
#   id=oc-inbox-agent@watch,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Registers one program or session while the inbox covers or is starting, storing a watched seat's known socket for its stop notice. A launcher that supplies the Conductor and program needs no record read. Reuse open watches, reopen rang or closed watches, and retarget a program's watch on a new Conductor id. Not covering: the caller arms its own doorbell as before.,
# ]
def watch(handle: str, *, program: str | None = None, conductor: bool | None = None, by: str | None = None,
          now: float | None = None, state_dir=None, describe=None, check_host: bool = True, alive=None) -> dict:
    """Register or reuse a watch, keeping the socket read from a seat's launch record."""
    now = time.time() if now is None else now
    report = status(state=load(state_dir), check_host=check_host, now=now, alive=alive)
    if report["status"] not in ("covering", "starting") or not report.get("session"):
        return {"registered": False, "status": report["status"], "why": report["reason"], "title": report["title"]}
    h = str(handle or "").strip().strip("`'\"")
    if _is_session(h) and _ap(program) and conductor is not None:
        found = {"target": h, "program": _ap(program), "conductor": bool(conductor), "why": None}   # nothing to read
    else:
        found = (describe or describe_target)(h)
    target, prog = found.get("target"), _ap(program) or found.get("program")
    is_conductor = bool(found.get("conductor") if conductor is None else conductor)
    socket = found.get("socket")
    key = target if _is_session(h) else ap_core(prog)
    with transaction(state_dir) as state:
        watches = state.setdefault("watches", {})
        same = next((w for w in watches.values() if w.get("key") == key or (target and w.get("target") == target)
                     or (is_conductor and w.get("conductor") and prog and ap_core(w.get("program")) == ap_core(prog))),
                    None)
        if same and same.get("state") == "open" and same.get("session") == report["session"] \
                and (not target or same.get("target") == target):
            if socket:
                same["socket"] = socket
            entry, already, reopened = dict(same), True, False
        else:
            entry = same if same is not None else {"key": key, "added_at": now, "rings": 0}
            if target and target != entry.get("target"):
                entry.pop("socket", None)
            if socket:
                entry["socket"] = socket
            entry.update(target=target or entry.get("target"), program=prog or entry.get("program"),
                         conductor=is_conductor or bool(entry.get("conductor")), session=report["session"],
                         by=by or entry.get("by"), state="open", opened_at=now, waiter=None, mark=None)
            watches[entry["key"]] = entry
            already, reopened = False, same is not None
            entry = dict(entry)
    if not already:
        log_event("watch", state_dir=state_dir, now=now, key=entry["key"], program=entry.get("program"),
                  target=entry.get("target"), by=by, reopened=reopened, session=report["session"])
    return {"registered": True, "already": already, "reopened": reopened, "watch": entry, "title": report["title"],
            "status": report["status"], "why": found.get("why")}


def unwatch(handle: str, *, now: float | None = None, state_dir=None) -> dict:
    """Closes one watch (by key, target or program): the bell stops waiting on it; nothing else changes."""
    now = time.time() if now is None else now
    with transaction(state_dir) as state:
        w = _find_watch(state, handle)
        if w is None:
            raise ValueError(f"no watch {handle} (`oc.sh inbox_agent watches` lists them)")
        w.update(state="closed", closed_at=now, waiter=None)
        entry = dict(w)
    log_event("unwatch", state_dir=state_dir, now=now, key=entry["key"], program=entry.get("program"),
              target=entry.get("target"))
    return entry


def watching(target: str, *, state: dict | None = None) -> dict | None:
    """The open watch the covering inbox keeps on this session or program, or None (a fork's doorbell then
    waits on its program itself, as before)."""
    state = load() if state is None else state
    if status(state=state, check_host=False)["status"] not in ("covering", "starting"):
        return None
    w = _find_watch(state, target)
    return w if w and w.get("state") == "open" and w.get("session") == state.get("current") else None


def watch_report(state: dict | None = None, *, alive=None) -> dict:
    """The inbox's waits, for `watches` and `oc.sh doorbells`: its bell (pid, live) and each open or rang watch, with
    whether a live wait holds it now."""
    state = load() if state is None else state
    current = state.get("current")
    record = (state.get("sessions") or {}).get(current) or {}
    bell_entry = record.get("bell")
    live = (alive or _timer_alive)(bell_entry) if bell_entry else False
    rows = []
    for w in sorted((state.get("watches") or {}).values(), key=lambda w: w.get("added_at") or 0):
        if w.get("state") not in WATCHED:
            continue
        held = w.get("state") == "open" and bool(live) and bool(w.get("waiter")) \
            and (alive or _timer_alive)(w.get("waiter")) is not False
        rows.append({**{k: w.get(k) for k in ("key", "program", "target", "state", "session", "rings", "rang_at",
                                               "last_item", "added_at", "by", "conductor", "kind")}, "waiting": held,
                     "claimed_by": (w["claim"].get("fork") if _claim_alive(w.get("claim")) is not False else None)})
    return {"session": current, "title": record.get("title"), "bell": {"pid": (bell_entry or {}).get("pid"),
                                                                       "live": bool(live)}, "watches": rows}


def _last_words(output: str) -> str:
    """Final text as `seat wait` printed it: after its opening divider, without its closing quick result line."""
    lines = (output or "").splitlines()
    divider = next((i for i, line in enumerate(lines) if _RULE_LINE.match(line)), None)
    words = lines[divider + 1:] if divider is not None else []
    while words and not words[-1].strip():
        words.pop()
    if words and _QUICK_PIN.fullmatch(words[-1]):
        words.pop()
    return "\n".join(words)


def _sentence_excerpt(text: str, budget: int, *, leading_cut: bool = False) -> str:
    """Fit whole sentences from the visible reply; a wait tail at its cap may start inside a sentence."""
    flat = " ".join(text.split())
    if not flat or budget < 1:
        return ""
    start, end = (None if leading_cut else 0), None
    for token in _SENTENCE_TOKEN.finditer(flat):
        if token["end"] is None:
            continue
        cut = token.end()
        if cut < len(flat) and _ABBREVIATION.search(flat, 0, cut):
            continue
        if start is None:
            start = cut + 1
            continue
        if cut - start + 2 * (bool(start) + (cut < len(flat))) > budget:
            break
        end = cut
    if end is None:
        return "…"
    return ("… " if start else "") + flat[start:end] + (" …" if end < len(flat) else "")


def _read_note(handle: str) -> str:
    from oc_common import WorkflowyHTTP

    async def read() -> str:
        async with WorkflowyHTTP() as wf:
            return (await wf.read_note(handle))[1]
    return asyncio.run(asyncio.wait_for(read(), 60))


def _result_human(note: str, marker: tuple[str, int] | None) -> str | None:
    """Use the current Result section, not a prompt example, older Result or fenced record."""
    if not marker or marker[0] != "Result":
        return None
    lines = note.splitlines()
    heading = lines[marker[1]]
    level = len(heading) - len(heading.lstrip("#"))
    fenced = False
    for line in lines[marker[1] + 1:]:
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced:
            if re.match(rf"^#{{1,{level}}}[ \t]", line):
                break
            if pointer := _HUMAN_POINTER.fullmatch(line.strip()):
                return _ap(pointer[1])
    return None


def program_facts(program: str, *, since: float | None = None, read_note=None, read_card=None) -> dict:
    """What a script can say about a program whose Conductor stopped: one read of its root (a quick program's
    quick_state: state, result, question; else full), its Result socket's newest marker (Result or PARTIAL,
    oc_socket_wait.landed), note digest and human pointer, and its local 📇 card. A card Result predating a resume or
    `since` is stale for stop classification. Its recorded Result, Owed and resume stamp still witness changes between
    stops. A full program's current card Result may supply the human pointer directly. Read failures are named in `why`."""
    facts = {"kind": None, "state": None, "result": None, "question": None, "landed": None, "card": None, "why": []}
    read = read_note or _read_note
    try:
        note = read(program)
    except Exception as exc:  # noqa: BLE001 - a ring with fewer facts still rides the batch
        facts["why"].append(f"its root could not be read ({' '.join(str(exc).split())[:100]})")
        note = None
    if note is not None:
        from oc_common import quick_policy
        quick = quick_policy(note)
        if quick:
            st = quick[1]
            facts.update(kind="quick", state=st.get("state"), result=_ap(st.get("result")), question=st.get("question"))
            if facts["result"]:
                try:
                    import oc_socket_wait
                    result_note = read(facts["result"])
                    marker = oc_socket_wait.landed(result_note)
                    facts["landed"] = marker[0] if marker else "none"
                    facts["result_digest"] = hashlib.sha256(result_note.encode("utf-8")).hexdigest()
                    if human := _result_human(result_note, marker):
                        facts["human"] = human
                except Exception as exc:  # noqa: BLE001
                    facts["why"].append(f"its Result socket could not be read ({' '.join(str(exc).split())[:100]})")
        else:
            facts["kind"] = "full"
    try:
        if read_card is not None:
            card = read_card(program)
        else:
            from program_cards import ProgramCards
            card = ProgramCards().load(program)
        result = (card or {}).get("result") if isinstance(card, dict) else None
        if isinstance(result, dict):
            at, resumed = result.get("at") or 0, (card or {}).get("resumed_at")
            stale = (resumed is not None and at < resumed) or (since is not None and at < since)
            owed = card.get("owed")
            digest = hashlib.sha256(json.dumps([result, owed, resumed], sort_keys=True).encode("utf-8")).hexdigest()
            facts["card"] = {"state": None if stale else result.get("state"), "stale": stale,
                             "text": " ".join(str(result.get("text") or "").split()),
                             "done_digest": digest if result.get("state") == "done" else None,
                             "owed": (owed or {}).get("items") if isinstance(owed, dict) else None}
            if facts["kind"] != "quick" and not stale and (pointer := _HUMAN_POINTER.search(facts["card"]["text"])):
                facts["human"] = _ap(pointer[1])
    except Exception as exc:  # noqa: BLE001
        facts["why"].append(f"its card could not be read ({' '.join(str(exc).split())[:100]})")
    return facts


# @beacon[
#   id=oc-inbox-agent@ring_facts,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Build the inbox doorbell summary from stop facts, the watched seat's own socket and the Result's explicit human pointer. Fit its last words at sentence boundaries after the handles. Only a verified quick Result and card with a whole closing receipt can witness a repeat finish.,
# ]
def ring_facts(watch_entry: dict, code: int, output: str, *, facts_reader=None) -> dict:
    """Read the stop and build its compact notice, putting the source handles before any last-words excerpt.
    Only a verified quick Result and card can witness a repeat finish with a whole closing receipt."""
    target, program = watch_entry.get("target") or "?", watch_entry.get("program")
    short = target[:11] if str(target).startswith("cc-") else target
    observed_final = _last_words(output)
    final = observed_final.strip()
    leading_cut = len(observed_final) >= WAIT_TAIL
    clip = lambda s, k: (lambda t: t if len(t) <= k else t[:k - 1] + "…")(" ".join(str(s or "").split()))  # noqa: E731
    reasons = [line.strip()[2:] for line in (output or "").splitlines() if line.startswith("   - ")]
    gone = code not in (0, 4) and re.search(r"no longer has this session|no Claude session|deleted\?", output or "")
    conductor = bool(program and watch_entry.get("conductor"))
    seat = target
    if conductor:
        facts = (facts_reader or program_facts)(program, since=watch_entry.get("reopened_at"))
    else:
        facts = {"kind": None, "state": None, "result": None, "question": None, "landed": None, "card": None, "why": []}
        socket = watch_entry.get("socket")
        if not socket and _is_session(target):   # watches registered before sockets were saved, or without a record then
            socket = describe_target(target).get("socket")
        if socket:
            facts["socket"] = socket
            seat += f" (socket {socket})"
            with contextlib.suppress(Exception):  # the stop still rings if the socket note cannot be read
                from oc_socket_wait import landed as note_landed

                note = _read_note(socket)
                if human := _result_human(note, note_landed(note)):
                    facts["human"] = human
    card = facts.get("card") or {}
    quick, state, landed = facts.get("kind") == "quick", facts.get("state"), facts.get("landed")
    found = []
    if quick:
        found.append(f"quick_state {state or '?'}"
                     + (f", result {facts['result']}" + (f" ({landed})" if landed else "") if facts.get("result")
                        else ", no result"))
    if card.get("stale"):
        found.append("its card's Result predates this run")
    elif card.get("state"):
        found.append(f"card {card['state']}")
    found += facts.get("why") or []
    who = program or short
    show_last = False
    if gone:
        missing = f"{who}: its session {short}" if conductor else seat
        kind, summary = "gone", f"{missing} is gone ({clip(output.strip().splitlines()[-1], 120)})"
    elif state == "halted" or card.get("state") == "halted":
        kind = "halt"
        question = facts.get("question") or card.get("text")
        summary = f"{who} halted: " + (clip(question, 200) if question else
                                       _sentence_excerpt(final, 200, leading_cut=leading_cut))
    elif landed == "PARTIAL":
        kind = "partial"
        summary = f"{who} stopped with a PARTIAL in {facts['result']} ({'; '.join(found)})"
    elif (quick and state == "done" and landed in ("Result", None) and not facts.get("why")) or (
            not quick and card.get("state") == "done"):
        kind = "finished"
        card_text = card.get("text") or ""
        if facts.get("human"):
            card_text = _HUMAN_POINTER.sub("", card_text).strip(" ·;")
        summary = (f"{who} finished, Result ready: {facts['result']}" if facts.get("result") else
                   f"{who} finished (quick_state done, no result handle)" if quick else
                   f"{who} finished, Result ready" + (f" (card: {clip(card_text, 140)})" if card_text else ""))
    elif not conductor:
        kind = "stopped"
        summary = f"{seat} stopped" + (f" needing attention: {clip(reasons[0], 120)}" if code == 4 and reasons else "")
        show_last = True
    else:
        kind = "stuck"
        summary = (f"{who}'s Conductor {short} stopped without a Result or HALT"
                   + (f" ({'; '.join(found)})" if found else "")
                   + (f"; needs attention: {clip(reasons[0], 120)}" if code == 4 and reasons else ""))
        show_last = True
    human_link = f" · For the human → {facts['human']}" if facts.get("human") else ""
    summary = clip(summary, 300 - len(human_link)) + human_link
    if show_last:
        label = "; last words: "
        budget = min(LAST_WORDS_EXCERPT, 300 - len(summary) - len(label))
        if excerpt := _sentence_excerpt(final, budget, leading_cut=leading_cut):
            summary += label + excerpt
    details = [f"- wait: exit {code}" + (" (needs attention)" if code == 4 else "")] + [f"- {f}" for f in found] \
         + [f"- attention: {r}" for r in reasons[:3]]
    if owed := card.get("owed"):
        details += [f"- Owed: {row}" for row in owed]
    text = (summary + "\n\n" + "\n".join(details)
            + (f"\n\nIts last words:\n{final[-LAST_WORDS:]}" if final else ""))
    clean_finish = (kind == "finished" and code == 0 and not reasons and not facts.get("why")
                    and not facts.get("question") and (not quick or landed == "Result"))
    completion = ([target, state, facts["result"], facts["result_digest"], card["done_digest"]]
                  if clean_finish and quick and landed == "Result" and facts.get("result")
                  and facts.get("result_digest") and card.get("done_digest") else None)
    lines = (output or "").splitlines()
    successful = any(line.startswith(f"✅ {target} ") and
                     (not target.startswith("ses_") or line.endswith(" · outcome succeeded")) for line in lines)
    pin = f"📌 result {facts.get('result')} · quick_state done · program {program}"
    closing_only = (bool(completion and successful and lines[-1] == pin and final and not leading_cut)
                    and bool(_CLOSING_WORDS.fullmatch(final)))
    signature = hashlib.sha256(json.dumps([kind, code, facts, final], sort_keys=True).encode("utf-8")).hexdigest()
    return {"kind": kind, "summary": summary, "text": text, "facts": facts, "signature": signature,
            "clean_finish": clean_finish, "completion": completion, "closing_only": closing_only,
            "last_words": final, "leading_cut": leading_cut}


def activity_mark(target: str) -> str | None:
    """A session's newest-input mark (Claude: generation and last input; OpenCode: its last update), or None when it
    cannot be read: a rang watch whose mark moves is re-opened (its program got new input: a ruling, an answer, a
    resume)."""
    try:
        if str(target).startswith("cc-"):
            import oc_claude
            record = oc_claude.connect(require_seats=False, wait=False).call("state", execution_id=target,
                                                                             wait=False) or {}
            return f"{record.get('generation')}:{record.get('last_input_uuid')}"
        from oc_client import oc_get
        session = oc_get(f"/api/session/{target}", timeout=20) or {}
        return str((session.get("time") or {}).get("updated"))
    except Exception:  # noqa: BLE001
        return None


class SeatWait:
    """One `oc.sh seat wait ‹target›` child of the bell (the existing wait, with its own exit codes; the inbox is no
    Manager caller, so they are raw): its output goes to a file the bell reads when the child ends."""

    def __init__(self, target: str, path: Path, max_s: int = WAIT_MAX):
        self.target, self.path = target, path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(["bash", str(OC_SH), "seat", "wait", target, "--max", str(int(max_s)),
                                      "--tail", str(WAIT_TAIL)], stdout=self._fh, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL)
        self.pid = self.proc.pid

    def poll(self) -> int | None:
        return self.proc.poll()

    def output(self) -> str:
        self._fh.close()
        try:
            return self.path.read_text(encoding="utf-8", errors="replace")
        finally:
            with contextlib.suppress(OSError):
                self.path.unlink()

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self._fh.close()
        with contextlib.suppress(OSError):
            self.path.unlink()


def _witness(pid: int):
    try:
        from claude_headless.host import witness
        return witness(pid)
    except Exception:  # noqa: BLE001
        return None


def _update_watch(key: str, state_dir=None, **fields) -> dict | None:
    with transaction(state_dir) as state:
        w = (state.get("watches") or {}).get(key)
        if w is None:
            return None
        w.update(fields)
        return dict(w)


def _claim_bell(session: str, state_dir=None, now: float | None = None) -> dict | None:
    """Registers this process as the session's bell → None; or the live bell already holding it (never two)."""
    with transaction(state_dir) as state:
        record = state.setdefault("sessions", {}).setdefault(session, {"started_at": now or time.time()})
        held = record.get("bell")
        if held and held.get("pid") != os.getpid() and _timer_alive(held):
            return dict(held)
        record["bell"] = {"pid": os.getpid(), "witness": _witness(os.getpid()), "at": now or time.time(),
                          "receipts": RECEIPTS}   # this code holds claimed stops (claim refuses a bell without it)
    return None


def _release_bell(session: str, state_dir=None) -> None:
    with transaction(state_dir) as state:
        record = (state.get("sessions") or {}).get(session)
        if record and (record.get("bell") or {}).get("pid") == os.getpid():
            record["bell"] = None
        for w in (state.get("watches") or {}).values():
            if w.get("session") == session and (w.get("waiter") or {}).get("bell") == os.getpid():
                w["waiter"] = None


def _reopen(w: dict, now: float, state_dir=None) -> int | None:
    """A rang watch whose target took new input watches again. Its ring's item, when still only held (no batch has
    carried it), is superseded: the program moved on, so no batch carries a stop that is over. → that item's number."""
    superseded = None
    with transaction(state_dir) as st:
        entry = (st.get("watches") or {}).get(w["key"])
        if entry is None:
            return None
        entry.update(state="open", mark=None, waiter=None, reopened_at=now)
        n = entry.get("last_item")
        item = (st.get("items") or {}).get(str(n)) if n else None
        if (item and item.get("sender_kind") == "doorbell" and item.get("state") in ("held", CLAIMED)
                and n not in _sent(st)):
            item.update(state="done", note="superseded: its program took new input before a batch carried it",
                        settled_at=now)
            superseded = n
    log_event("rewatch", state_dir=state_dir, now=now, key=w["key"], program=w.get("program"), target=w.get("target"),
              superseded=superseded)
    return superseded


def _handover(w: dict, successor: str, now: float, state_dir=None) -> None:
    _update_watch(w["key"], state_dir, target=successor, waiter=None,
                  handovers=list(w.get("handovers") or []) + [[w.get("target"), successor, now]])
    log_event("handover", state_dir=state_dir, now=now, key=w["key"], program=w.get("program"), target=successor,
              previous=w.get("target"))


# @beacon[
#   id=oc-inbox-agent@ring,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Hold a stop with its source links unless it is a closing receipt for the same verified quick Result and card already answered by the primary. A changed finish can add Owed and whole-sentence last words. Preserve check-in merging, atomic fork-doorbell claims for stops other than HALT, and the receipt pointer when a claimant is gone.,
# ]
def ring(watch_entry: dict, facts: dict, code: int, *, now: float, state_dir=None, band_reader=None,
         mark: str | None = None) -> tuple[int, bool, int | None]:
    """File the stop and any whole-sentence repeat detail; return its number, merge flag and prior answered item."""
    program = watch_entry.get("program")
    folded = prior = None
    key = watch_entry["key"]
    claimable = facts["kind"] not in NEEDS_LOOK      # a HALT stays the inbox's: its halt bar decides who answers
    fresh = (load(state_dir).get("watches") or {}).get(key) or {}
    alive = _claim_alive(fresh.get("claim"))          # False when the watch has no claim
    claimed = claimable and alive is not False
    gone = None if alive is not False else (fresh.get("claim") or fresh.get("claim_lapsed"))
    if program and facts["kind"] != "finished" and not claimed:
        state = load(state_dir)
        sent = _sent(state)
        folded = next((i for i in open_items(state) if i.get("sender_kind") == "checkin" and i["n"] not in sent
                       and ap_core(i.get("program")) == ap_core(program)), None)
    if folded:
        n = folded["n"]
        with transaction(state_dir) as st:
            item = st["items"][str(n)]
            item["summary"] = f"{item.get('summary') or ''} · Doorbell: {facts['summary']}".strip(" ·")
            item["text"] = f"{item.get('text') or ''}\n\nDoorbell: {facts['text']}".strip()
        log_event("merged", state_dir=state_dir, now=now, n=n, program=program, by="doorbell",
                  summary=facts["summary"])
    else:
        n = admit(session=watch_entry["session"], sender="doorbell", sender_kind="doorbell", program=program,
                   reply=f'oc.sh steer "{program}"' if program else None, sid=None, verb="rings", under=None,
                   text=facts["text"], now=now, state_dir=state_dir)
        arrived(n, conversation=watch_entry.get("target"), now=now, state_dir=state_dir)
        if facts["kind"] == "finished":
            with transaction(state_dir) as state:
                item = _item(state, n)
                item.update(clean_finish=facts["clean_finish"], completion=facts["completion"])
                items = state["items"]
                last = items.get(str(watch_entry.get("last_item"))) or {}
                prior = _answered_finish(state, last, item, now) if facts["closing_only"] else None
                if prior:
                    note = f"repeat finish {program}; the primary already answered {TOKEN}{prior['n']} in {prior['batch']}"
                    item.update(state="done", note=note, settled_at=now, repeat_of=prior["n"])
                elif last and watch_entry.get("kind") == "finished":
                    owed = (facts["facts"].get("card") or {}).get("owed") or []
                    extra = " · Owed: " + "; ".join(owed) if owed else ""
                    if len(extra) > 250:
                        extra = extra[:233].rstrip() + "… (see inbox log)"
                    elif not facts["closing_only"]:
                        label = " · Last words: "
                        budget = min(LAST_WORDS_EXCERPT, 250 - len(extra) - len(label))
                        excerpt = _sentence_excerpt(facts["last_words"], budget, leading_cut=facts.get("leading_cut", False))
                        if excerpt:
                            extra += label + excerpt
                    if extra:
                        item["stop_detail"] = extra
        if prior:
            log_event("done", state_dir=state_dir, now=now, n=n, note=note, repeat_of=prior["n"], batch=prior["batch"])
        else:
            summary = " ".join(str(facts["summary"] or "").split())
            if claimable and (gone or {}).get("receipt"):   # its fork's report never reached the Manager
                summary += f" · its fork's receipt {gone['receipt']} (that doorbell ended before this stop)"
            taken = False
            if claimed:   # one transaction: the item is never `held` (batchable) while its claimant lives
                with transaction(state_dir) as state:
                    claim = ((state.get("watches") or {}).get(key) or {}).get("claim")
                    if claim and _claim_alive(claim) is not False:
                        _item(state, n).update(state=CLAIMED, summary=summary, held_at=now, claim=dict(claim))
                        taken = True
                if taken:
                    log_event(CLAIMED, state_dir=state_dir, now=now, n=n, summary=summary, fork=claim.get("fork"))
            if not taken:
                hold(n, summary, now=now, state_dir=state_dir, band_reader=band_reader, wake=False)
    with transaction(state_dir) as state:
        w = state["watches"][key]
        w.update(state="rang", rang_at=now, rings=int(w.get("rings") or 0) + 1, last_item=n, kind=facts["kind"],
                 stop_signature=facts["signature"], repeat_of=prior and prior["n"], mark=mark, waiter=None)
        w.pop("claim_lapsed", None)
        item = (state.get("items") or {}).get(str(n)) or {}
        late = w.get("claim") if claimable and not folded and not prior else None
        if (late and item.get("state") == "held" and item.get("sender_kind") == "doorbell"
                and _claim_alive(late) is not False and not _ever_out(state, n)):
            item.update(state=CLAIMED, claim=dict(late))   # claimed while this stop was being written: never batched
    log_event("rang", state_dir=state_dir, now=now, n=n, key=key, program=program,
              target=watch_entry.get("target"), kind=facts["kind"], code=code, summary=facts["summary"],
              merged=bool(folded))
    return n, bool(folded), prior and prior["n"]


def _answered_finish(state: dict, last: dict, item: dict, now: float) -> dict | None:
    """Use only the last stop's receipt (or its recorded original), not any older finish for this program."""
    completion = item["completion"]
    if not completion or last.get("completion") != completion or last.get("program") != item["program"]:
        return None
    prior = state["items"].get(str(last.get("repeat_of", last["n"]))) or {}
    if (prior.get("sender_kind") != "doorbell" or prior.get("program") != item["program"]
            or prior.get("completion") != completion or not prior.get("settled_at") or prior["settled_at"] > now):
        return None
    batch = (state.get("batches") or {}).get(prior.get("batch")) or {}
    if batch.get("state") != "answered" or prior["n"] not in (batch.get("items") or []):
        return None
    if prior["state"] == "noted" or (prior["state"] == "relayed" and any(
            r.get("item") == prior["n"] and r.get("rc") == 0 for r in (batch.get("relays") or {}).values())):
        return prior
    return None


# @beacon[
#   id=oc-inbox-agent@claim,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=A fork's doorbell (oc_seat.fork_wait waiting for the one quick program it launched) claims a watched program's next stop while the inbox covers or is starting and its live bell runs this code (RECEIPTS); the claim records the doorbell's process and its own call (oc_call_receipt.own_call). The bell still detects the stop and writes it `claimed`, which no batch takes. A rung stop still held and never batched is claimed at once; a newer claim replaces an older one (a re-armed doorbell). A HALT is never claimed: the halt bar stays the inbox's. A refused claim says why: the doorbell then rings as before.,
# ]
def claim(handle: str, *, fork: str, call: dict | None = None, program: str | None = None,
          receipt: str | None = None, pid: int | None = None, now: float | None = None, state_dir=None) -> dict:
    """→ {claimed, key, title, item (a rung stop claimed for it now), previous (the claim it replaced), why}."""
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    state = load(state_dir)
    report = status(state=state, check_host=False, now=now)
    if report["status"] not in ("covering", "starting") or not report.get("session"):
        return {"claimed": False, "why": f"no inbox covers ({report['status']})", "title": report.get("title")}
    bell_entry = ((state.get("sessions") or {}).get(report["session"]) or {}).get("bell") or {}
    if int(bell_entry.get("receipts") or 0) < RECEIPTS or _timer_alive(bell_entry) is False:
        return {"claimed": False, "title": report.get("title"),
                "why": "the inbox's bell does not hold claimed stops yet (none runs, or it started before this code)"}
    # "by": "forklift" is the stored claim value (any fork's doorbell since F1); kept so in-flight claims read as before.
    mine = {"by": "forklift", "fork": fork, "receipt": receipt, "pid": pid, "witness": _witness(pid), "at": now,
            "call": call}
    with transaction(state_dir) as state:
        w = _find_watch(state, handle) or (_find_watch(state, program) if program else None)
        if w is None or w.get("state") not in WATCHED or w.get("session") != report["session"]:
            return {"claimed": False, "why": "the inbox keeps no watch on it", "title": report.get("title")}
        previous = w.get("claim")
        w["claim"] = mine
        w.pop("claim_lapsed", None)
        item = (state.get("items") or {}).get(str(w.get("last_item"))) if w["state"] == "rang" else None
        held = None
        if (item and w.get("kind") not in NEEDS_LOOK and item.get("sender_kind") == "doorbell"
                and item.get("state") in ("held", CLAIMED) and not _ever_out(state, item["n"])):
            item.update(state=CLAIMED, claim=dict(mine))
            held = item["n"]
        key, where = w["key"], {k: w.get(k) for k in ("program", "target")}
    log_event("claim", state_dir=state_dir, now=now, key=key, fork=fork, receipt=receipt, item=held,
              replaced=(previous or {}).get("fork"), call=call, **where)
    return {"claimed": True, "key": key, "title": report.get("title"), "item": held, "previous": previous}


def claimed(key: str, *, pid: int | None = None, state_dir=None) -> dict:
    """The claimant's look at its watch (a read, no lock) → {state, watch, item}: waiting (open, or a HALT the inbox
    holds), ready (its stop, claimed for this claimant: take it), lost (a newer doorbell claimed it), gone (the watch
    closed), or theirs (its stop is already the inbox's: batched, folded, a repeat, or rung before any claim)."""
    pid = os.getpid() if pid is None else pid
    state = load(state_dir)
    w = (state.get("watches") or {}).get(key)
    if not w or w.get("state") not in WATCHED:
        return {"state": "gone", "watch": w, "item": None}
    if (w.get("claim") or {}).get("pid") != pid:
        return {"state": "lost", "watch": w, "item": None}
    if w["state"] == "open":
        return {"state": "waiting", "watch": w, "item": None}
    item = (state.get("items") or {}).get(str(w.get("last_item")))
    if item and (item.get("claim") or {}).get("pid") == pid and item.get("state") == CLAIMED:
        return {"state": "ready", "watch": w, "item": item}
    return {"state": "waiting" if w.get("kind") in NEEDS_LOOK else "theirs", "watch": w, "item": item}


# @beacon[
#   id=oc-inbox-agent@begin_delivery,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The claimant takes its stop to print it: item N, still claimed by this very process and never in a batch, becomes `delivering` with the claim (its call identity) and the watch's claim ends. Not done: only settle_claims settles it, on the call's Manager-side receipt; delivered_printed records that the whole report was written to the call's output first.,
# ]
def begin_delivery(key: str, n: int, *, fork: str, pid: int | None = None, now: float | None = None,
                   state_dir=None) -> dict | None:
    """→ the item, now `delivering`; None when it is no longer this claimant's to take."""
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    with transaction(state_dir) as state:
        item = (state.get("items") or {}).get(str(n))
        if (not item or item.get("state") != CLAIMED or (item.get("claim") or {}).get("pid") != pid
                or _ever_out(state, n)):
            return None
        item.update(state=DELIVERING, delivery={**item.pop("claim"), "fork": fork, "started_at": now})
        w = (state.get("watches") or {}).get(key)
        if w and (w.get("claim") or {}).get("pid") == pid:
            w.pop("claim", None)
        out = dict(item)
    log_event(DELIVERING, state_dir=state_dir, now=now, n=n, key=key, fork=fork, program=out.get("program"),
              call=out["delivery"].get("call"))
    return out


def delivered_printed(n: int, *, pid: int | None = None, now: float | None = None, state_dir=None) -> bool:
    """The claimant has written its whole report (the stop included) to its own output, flushed: recorded, so a
    receipt for its call settles the stop. False when item N is not this process's delivery."""
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    with transaction(state_dir) as state:
        item = (state.get("items") or {}).get(str(n))
        if not item or item.get("state") != DELIVERING or (item.get("delivery") or {}).get("pid") != pid:
            return False
        item["delivery"]["printed_at"] = now
    log_event("printed", state_dir=state_dir, now=now, n=n)
    return True


def _to_batch(state: dict, item: dict, now: float, why: str) -> None:
    """A stop held for a fork's doorbell returns to the batch: `held` again, under the current inbox when its own
    stood down, its summary naming the fork's receipt and why the doorbell did not bring it."""
    gone = item.pop("claim", None) or item.get("delivery") or {}
    item.update(state="held", returned_at=now, returned_why=why, held_at=item.get("held_at") or now)
    record = (state.get("sessions") or {}).get(item.get("session")) or {}
    if state.get("current") and (record.get("stopped_at") or not record):
        item["session"] = state["current"]
    if gone.get("receipt"):
        item["summary"] = (f"{item.get('summary') or ''} · its fork's receipt {gone['receipt']} ({why})").strip(" ·")


def release(key: str, *, pid: int | None = None, now: float | None = None, state_dir=None) -> dict:
    """The claimant ends without taking its stop (its --max, a handover, not the primary, an error): its claim leaves
    the watch, and a stop it had claimed returns to the batch → {released, item, ticking}. A stop it already took
    (`delivering`) is settle_claims' to settle or return."""
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    with transaction(state_dir) as state:
        w = (state.get("watches") or {}).get(key) or {}
        released = (w.get("claim") or {}).get("pid") == pid
        if released:
            w.pop("claim", None)
        item = (state.get("items") or {}).get(str(w.get("last_item"))) or {}
        held = None
        if (item.get("claim") or {}).get("pid") == pid and item.get("state") == CLAIMED:
            _to_batch(state, item, now, "its doorbell let go of it")
            held = item["n"]
        session = item.get("session") or w.get("session") or state.get("current")
        ticking = _timer_alive(((state.get("sessions") or {}).get(session) or {}).get("timer"))
    if released or held:
        log_event("unclaim", state_dir=state_dir, now=now, key=key, item=held)
    return {"released": released, "item": held, "ticking": ticking}


def _receipt(call: dict, **kw) -> dict:
    import oc_call_receipt
    return oc_call_receipt.receipt(call, **kw)


def stop_marker(n: int) -> str:
    """The text that opens and closes a fork doorbell's report of stop N (oc_seat.inbox_claim_wait): its
    receipt is this text in the Manager's conversation, never a bare completion notice."""
    return f"its program stopped ({TOKEN}{n})"


# @beacon[
#   id=oc-inbox-agent@settle_claims,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The delivery contract's settler, run by the bell every lap and by the tick: a claimed stop whose doorbell is gone returns to the batch; a delivering stop is settled done only on its call's Manager-side receipt (oc_call_receipt) after the whole report was printed, returned to the batch when the receipt is lost (or arrived without the printed report), and otherwise left waiting; while its call still runs nothing is settled or returned; pending or unreadable past RECEIPT_WAIT after the call ended rides the batch (a late notice can then duplicate it, never lose it). Session-agnostic, so an inbox successor settles its predecessor's.,
# ]
def settle_claims(*, state_dir=None, now: float | None = None, receipt=None, alive=None) -> dict:
    """→ {lapsed, settled, returned, waiting}: item numbers returned to the batch from `claimed`, settled done on a
    receipt, returned from `delivering`, and still waiting on a receipt. `receipt`(call, ended_for=, now=) and
    `alive`(process entry) replace oc_call_receipt.receipt and the pid-and-witness check (tests)."""
    now = time.time() if now is None else now
    reader, alive = receipt or _receipt, alive or _claim_alive
    state = load(state_dir)
    items = state.get("items") or {}
    lapse = [i["n"] for i in items.values() if i.get("state") == CLAIMED and alive(i.get("claim")) is False]
    stale = [k for k, w in (state.get("watches") or {}).items() if w.get("claim") and alive(w["claim"]) is False]
    verdicts = {}
    for i in items.values():
        d = i.get("delivery") or {}
        if i.get("state") != DELIVERING or alive(d) is not False:
            continue      # its call still runs (or cannot be told): never settled, never returned
        ended = d.get("ended_seen_at") or now
        verdicts[i["n"]] = (reader(d.get("call") or {}, ended_for=now - ended, now=now, marker=stop_marker(i["n"])),
                            ended)
    out = {"lapsed": [], "settled": [], "returned": [], "waiting": []}
    if not (lapse or stale or verdicts):
        return out
    with transaction(state_dir) as st:
        for n in lapse:
            item = (st.get("items") or {}).get(str(n)) or {}
            if item.get("state") == CLAIMED and alive(item.get("claim")) is False:
                _to_batch(st, item, now, "that doorbell ended before this stop")
                out["lapsed"].append(n)
        for key in stale:
            w = (st.get("watches") or {}).get(key) or {}
            if w.get("claim") and alive(w["claim"]) is False:
                w["claim_lapsed"] = w.pop("claim")
        for n, (seen, ended) in verdicts.items():
            item = (st.get("items") or {}).get(str(n)) or {}
            d = item.get("delivery") or {}
            if item.get("state") != DELIVERING or alive(d) is not False:
                continue
            d.setdefault("ended_seen_at", ended)
            d["last_look"] = {"at": now, "verdict": seen["verdict"], "why": seen["why"]}
            if seen["verdict"] == "received" and d.get("printed_at"):
                item.update(state="done", settled_at=now, delivered_by=d.get("fork"), receipt=seen.get("evidence"),
                            note=f"delivered with its fork's report by {d.get('fork')}'s doorbell; its notice "
                                 "is in the Manager's conversation")
                out["settled"].append(n)
            elif seen["verdict"] in ("received", "lost") or now - ended >= RECEIPT_WAIT:
                why = ("its report reached the Manager unfinished" if seen["verdict"] == "received"
                       else f"its doorbell's notice never reached the Manager: {seen['why']}"
                       if seen["verdict"] == "lost" else f"no receipt {int(RECEIPT_WAIT // 60)} min after its "
                       f"doorbell ended: {seen['why']}")
                _to_batch(st, item, now, why)
                out["returned"].append(n)
            else:
                out["waiting"].append(n)
    for n in out["lapsed"]:
        log_event("claim lapsed", state_dir=state_dir, now=now, n=n)
    for n in out["settled"]:
        item = (load(state_dir).get("items") or {}).get(str(n)) or {}
        log_event("delivered", state_dir=state_dir, now=now, n=n, fork=item.get("delivered_by"),
                  receipt=item.get("receipt"), program=item.get("program"))
    for n in out["returned"]:
        item = (load(state_dir).get("items") or {}).get(str(n)) or {}
        log_event("returned", state_dir=state_dir, now=now, n=n, why=item.get("returned_why"))
    return out


def _successor(conductor_of, w: dict) -> str | None:
    """The program's current Conductor when it is not the watched one (a self-resume), else None."""
    try:
        found = conductor_of(w["program"])
    except Exception:  # noqa: BLE001 - its registry unread: the stop rings, with what is known
        return None
    return found if found and found != w.get("target") else None


# @beacon[
#   id=oc-inbox-agent@bell,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One background seat wait per open watch. Re-arm still running or UNKNOWN waits and follow a newer Conductor after the handover grace. Rewatch on new input. A changed stop rings even if the final words match; a verified repeat finish is logged and settled by ring without waking the inbox. A stop a fork's doorbell claims is written claimed and left to it; every lap settle_claims settles deliveries on their Manager-side receipt and returns to the batch a claimed stop whose doorbell is gone or a delivery whose notice cannot reach the Manager. Its registration advertises RECEIPTS, the capability claim requires. Wake it only for a HALT or when items need a tick. Never two bells per inbox session.,
# ]
def bell(*, session: str | None = None, max_s: float = 0, state_dir=None, clock=time.time, sleep=time.sleep,
         spawn=None, conductor_of=None, mark_of=None, facts_of=None, band_reader=None, ticking=None,
         out=print) -> int:
    """Exit 0 when the inbox model has something to do (a HALT rang, or a ring waits with no tick running), when
    another bell holds the session, or when the session stood down; 2 at --max (0, the default: none). Every other
    ring is held or logged as a settled repeat while the bell keeps watching. No watches is not an exit."""
    state = load(state_dir)
    session = _session_of(state, session)
    if not session:
        out("No inbox agent is registered: no bell to arm.")
        return 2
    held = _claim_bell(session, state_dir, clock())
    if held:
        out(f"🔔 a bell already runs for {session} (pid {held.get('pid')}): nothing armed.")
        return 0
    spawn = spawn or (lambda target, path: SeatWait(target, path))
    conductor_of = conductor_of or program_conductor
    mark_of = mark_of or activity_mark
    facts_of = facts_of or ring_facts
    ticking = ticking or _timer_alive
    folder = _dir(state_dir) / "bell"
    children: dict[str, object] = {}
    looked: dict[str, float] = {}
    stopped: dict[str, tuple] = {}   # a Conductor's stop awaiting its second registry read: key → (code, output, at)
    t0 = clock()

    def one_ring(w: dict, code: int, output: str, now: float):
        facts = facts_of(w, code, output)
        if facts["kind"] != "finished" and facts["last_words"] and facts["signature"] == w.get("stop_signature"):
            # Keep the old re-read rule for other stops, but compare facts as well as final words.
            _update_watch(w["key"], state_dir, state="rang", mark=mark_of(w["target"]), waiter=None)
            return None
        n, folded, repeat = ring(w, facts, code, now=now, state_dir=state_dir, band_reader=band_reader,
                                  mark=mark_of(w["target"]))
        if repeat:
            return None    # logged by ring; no held item and no reason to wake the inbox model
        return n, facts, folded

    try:
        while True:
            state = load(state_dir)
            record = (state.get("sessions") or {}).get(session) or {}
            mine = [w for w in (state.get("watches") or {}).values()
                    if w.get("session") == session and w.get("state") in WATCHED]
            if record.get("stopped_at") or (state.get("current") != session and not mine):
                out(f"🔕 {record.get('title') or session} stood down"
                    + (f"; {state.get('current')} holds the watches now" if state.get("current") != session else "")
                    + ": no bell re-armed.")
                return 0
            now = clock()
            waited = {w["key"] for w in mine if w["state"] == "open"}
            for key in [k for k in children if k not in waited]:
                children.pop(key).stop()                      # unwatched, moved or rang elsewhere: its wait ends
            rung = []
            for w in mine:
                key = w["key"]
                if w["state"] == "rang":
                    every = MARK_EVERY if now - (w.get("rang_at") or 0) < 3600 else MARK_LATER
                    if w.get("target") and now - looked.get(key, 0) >= every:
                        looked[key] = now
                        mark = mark_of(w["target"])
                        if mark and not w.get("mark"):
                            _update_watch(key, state_dir, mark=mark)
                        elif mark and mark != w["mark"]:
                            _reopen(w, now, state_dir)
                    continue
                if not w.get("target"):
                    if w.get("program") and now - looked.get(key, 0) >= RESOLVE_EVERY:
                        looked[key] = now
                        with contextlib.suppress(Exception):
                            sid = conductor_of(w["program"])
                            if sid:
                                _update_watch(key, state_dir, target=sid)
                    continue
                if key in stopped:
                    code, output, at = stopped[key]
                    if now - at < HANDOVER_GRACE:
                        continue
                    del stopped[key]
                    successor = _successor(conductor_of, w)
                    if successor:
                        _handover(w, successor, now, state_dir)
                    else:
                        rung.append(one_ring(w, code, output, now))
                    continue
                child = children.get(key)
                if child is not None and child.target != w["target"]:
                    children.pop(key).stop()
                    child = None
                if child is None:
                    children[key] = spawn(w["target"], folder / f"{re.sub(r'[^A-Za-z0-9_-]', '_', key)}.log")
                    _update_watch(key, state_dir, waiter={"pid": children[key].pid, "bell": os.getpid(),
                                                          "witness": _witness(children[key].pid)})
                    continue
                code = child.poll()
                if code is None:
                    continue
                output = children.pop(key).output()
                if code in (EXIT_STILL, EXIT_UNSURE):   # still running, or UNKNOWN: re-armed here, never a wake
                    _update_watch(key, state_dir, rearms=int(w.get("rearms") or 0) + 1, waiter=None)
                    continue
                if w.get("conductor") and w.get("program"):
                    successor = _successor(conductor_of, w)
                    if successor:
                        _handover(w, successor, now, state_dir)
                    else:                               # read its registry once more after the grace
                        stopped[key] = (code, output, now)
                        _update_watch(key, state_dir, waiter=None)
                    continue
                rung.append(one_ring(w, code, output, now))
            rung = [r for r in rung if r]
            try:      # claimed stops whose doorbell is gone, and deliveries settled or returned on their receipt
                moved = settle_claims(state_dir=state_dir, now=clock())
            except Exception as exc:  # noqa: BLE001 — nothing is settled or returned on an error; the next lap retries
                moved = {"lapsed": [], "settled": [], "returned": []}
                out(f"   (the claimed stops could not be settled this lap: {str(exc)[:160]})")
            for n in moved["settled"]:
                out(f"🔔 {TOKEN}{n}: settled · its fork's doorbell brought it to the Manager (receipt in the log)")
            back = moved["lapsed"] + moved["returned"]
            if rung or back:
                after = load(state_dir)
                due = due_at(after, session)
                tick_live = ticking(((after.get("sessions") or {}).get(session) or {}).get("timer"))
                halts = [(n, facts) for n, facts, _ in rung if facts["kind"] in NEEDS_LOOK]
                claims = {i["n"]: (i.get("claim") or {}).get("fork")
                          for i in (after.get("items") or {}).values() if i.get("state") == CLAIMED}
                for n, facts, folded in rung:
                    out(f"🔔 {TOKEN}{n} {facts['summary']}"
                        + (" · folded into the check-in's item for it" if folded else "")
                        + ("" if facts["kind"] in NEEDS_LOOK else
                           f" · claimed by fork {claims[n]}'s doorbell, which brings it to the Manager"
                           if n in claims else f" · held for the batch{' due ' + hhmm(due) + ' UTC' if due else ''}"))
                for n in back:
                    why = (((after.get("items") or {}).get(str(n)) or {}).get("returned_why") or "its doorbell ended")
                    out(f"🔔 {TOKEN}{n}: a fork doorbell's claimed stop returns to the batch ({why})"
                        + (f" · due {hhmm(due)} UTC" if due else ""))
                no_tick = bool(waiting(after, session)) and tick_live is not True
                if halts or no_tick:
                    for n, facts in halts:
                        out(f"   {TOKEN}{n} is a HALT: apply the halt bar ([ap:Z08PJ3]). Clearly answered: "
                            f"`bash {OC_SH} inbox_agent rule {n} --text \"…\"`. A critical program's: "
                            f"`bash {OC_SH} inbox_agent hold {n} --urgent --text \"…\"`. Otherwise leave it held: it "
                            "rides the batch.")
                    if no_tick:
                        out(f"No tick runs: arm one in the background: bash {OC_SH} inbox_agent tick")
                    out(f"Re-arm the bell in the background: bash {OC_SH} inbox_agent bell")
                    return 0
            if max_s and clock() - t0 >= max_s:
                out(f"⏳ the bell reached its --max ({int(max_s)} s): re-arm it in the background: "
                    f"bash {OC_SH} inbox_agent bell")
                return 2
            sleep(BELL_LAP)
    finally:
        for child in children.values():
            with contextlib.suppress(Exception):
                child.stop()
        _release_bell(session, state_dir)


def bell_nudge(state: dict | None = None, *, alive=None) -> str | None:
    """One line for the inbox's own verbs: its current session keeps open watches and no bell runs (it ended for a
    ring, or a restart took it), so rings wait until it is armed again; None otherwise."""
    state = load() if state is None else state
    current = state.get("current")
    record = (state.get("sessions") or {}).get(current) or {}
    if not current or record.get("stopped_at"):
        return None
    mine = [w for w in (state.get("watches") or {}).values()
            if w.get("session") == current and w.get("state") in WATCHED]
    if not mine or (alive or _timer_alive)(record.get("bell")) is not False:
        return None
    return (f"🔔 {len(mine)} program watch{'es' if len(mine) > 1 else ''} and no bell running: arm it in the "
            f"background: bash {OC_SH} inbox_agent bell")


# ----------------------------------------------------------------------------- reading the history

def since_of(text: str | None) -> float | None:
    if not text:
        return None
    return time.time() - duration(text)


def render_event(e: dict) -> str:
    t = hhmm(e.get("at") or 0)
    ev = e.get("event")
    clip = lambda s, k=140: (" ".join(str(s or "").split()))[:k]  # noqa: E731
    if ev == "in":
        return f"{t} {TOKEN}{e.get('n')} in · {e.get('sender')} · {clip(e.get('text'))}"
    if ev == "held":
        return f"{t} ⏸ {e.get('n')} held for the next batch · {clip(e.get('summary'))}"
    if ev == "urgent":
        return f"{t} ⚡ {e.get('n')} straight to the primary · {clip(e.get('summary'))}"
    if ev == "done":
        return f"{t} ✓ {e.get('n')} settled, no reply · {clip(e.get('note'))}"
    if ev == "replied":
        return f"{t} ↩ {e.get('n')} answered by the inbox → {e.get('to')} · {clip(e.get('text'))}"
    if ev == "ruled":
        return (f"{t} ⚖️ {e.get('n')} ruled by the inbox, under {e.get('under')} → {e.get('to')} · {clip(e.get('text'))}"
                + ("" if e.get("rc") == 0 else f" · FAILED (exit {e.get('rc')})"))
    if ev == "batched":
        return f"{t} 📦 {e.get('batch')} → {e.get('to')} · items {', '.join(map(str, e.get('items') or []))}"
    if ev == "answered":
        return f"{t} 💬 {e.get('batch')} answered by the primary · {e.get('lines')} line(s)"
    if ev == "relayed":
        failure = ""
        if e.get("rc") != 0:
            failure = f" · FAILED (exit {e.get('rc')})"
            if e.get("output"):
                failure += f" · {clip(e['output'].splitlines()[-1], 320)}"
        return (f"{t} ➜ {e.get('batch')} → {e.get('target')} · {e.get('kind')}"
                f"{' under ' + e['under'] if e.get('under') else ''} · {clip(e.get('text'))}"
                f"{' · the primary adds: ' + clip(e['adds']) if e.get('adds') else ''}{failure}")
    if ev == "noted":
        return f"{t} ✓ {e.get('n')} noted by the primary ({e.get('batch')})"
    if ev in ("asked-again", "unanswered", "unsent"):
        return f"{t} ⚠️ {e.get('batch')} {ev}"
    if ev == "known":
        return f"{t} 🔭 known at the check-in's baseline, never batched · {e.get('key')} · {clip(e.get('text'))}"
    if ev == "watch":
        return (f"{t} 🔔 watching {e.get('program') or e.get('target')}"
                f"{' (' + str(e.get('target')) + ')' if e.get('program') and e.get('target') else ''}"
                f"{' · by ' + str(e.get('by')) if e.get('by') else ''}{' · again' if e.get('reopened') else ''}")
    if ev == "unwatch":
        return f"{t} 🔕 no longer watching {e.get('program') or e.get('target')}"
    if ev == "rang":
        return (f"{t} 🔔 {e.get('n')} rang · {e.get('kind')} · {clip(e.get('summary'))}"
                + (" · folded into the check-in's item" if e.get("merged") else ""))
    if ev == "rewatch":
        return (f"{t} 🔔 watching {e.get('program') or e.get('target')} again: new input"
                + (f" · {e.get('superseded')} superseded" if e.get("superseded") else ""))
    if ev == "handover":
        return f"{t} 🔁 {e.get('program')} handed over · {e.get('previous')} → {e.get('target')}"
    if ev == "claim":
        return (f"{t} 🚜 fork {e.get('fork')}'s doorbell claims the stop of {e.get('program') or e.get('target')}"
                + (f" · {TOKEN}{e['item']} already rung" if e.get("item") else "")
                + (f" · replacing {e['replaced']}'s" if e.get("replaced") else ""))
    if ev == CLAIMED:
        return f"{t} 🚜 {e.get('n')} claimed for fork {e.get('fork')}'s doorbell · {clip(e.get('summary'))}"
    if ev == DELIVERING:
        return f"{t} 🚜 {e.get('n')} taken by fork {e.get('fork')}'s doorbell · settled on its Manager-side receipt"
    if ev == "printed":
        return f"{t} 🚜 {e.get('n')}: the doorbell's whole report is in its output"
    if ev == "delivered":
        evidence = e.get("receipt") or {}
        return (f"{t} 🚜 {e.get('n')} delivered to the Manager by fork {e.get('fork')}'s doorbell"
                + (f" · receipt {evidence.get('record') or 'message'} {evidence.get('uuid') or evidence.get('message')}"
                   if evidence else ""))
    if ev == "returned":
        return f"{t} 🚜 {e.get('n')} returns to the batch · {clip(e.get('why'))}"
    if ev == "unclaim":
        return f"{t} 🚜 a fork's doorbell let go of {e.get('key')}" + (
            f" · {TOKEN}{e['item']} waits for the batch" if e.get("item") else "")
    if ev == "claim lapsed":
        return f"{t} 🚜 {e.get('n')}: the fork's doorbell that claimed it is gone · it waits for the batch"
    if ev == "merged":
        return (f"{t} 🔗 {e.get('n')} one stop, one item · "
                + (f"check-in finding {e.get('key')} is the doorbell's item" if e.get("by") == "check-in" else
                   f"the doorbell's ring folded into the check-in's item · {clip(e.get('summary'))}"))
    return f"{t} · {ev} · {clip(json.dumps({k: v for k, v in e.items() if k not in ('at', 'event')}))}"


def render_log(events: list[dict]) -> str:
    out, day = [], None
    for e in events:
        d = datetime.fromtimestamp(e.get("at") or 0, timezone.utc).strftime("%Y-%m-%d")
        if d != day:
            out.append(f"## {d} (UTC)")
            day = d
        out.append(render_event(e))
    return "\n".join(out) if out else "(no inbox history yet)"


# @beacon[
#   id=oc-inbox-agent@publish,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Copies one day's inbox history into Workflowy as `📜 Inbox log · YYYY-MM-DD`, a child of the current inbox session's page, created once and rewritten after each batch, so Dan can read it in the Manager App's View with no App change. Best effort: log.jsonl stays the record.,
# ]
def publish(day: str | None = None, *, state_dir=None) -> str | None:
    state = load(state_dir)
    session = state.get("current")
    page = ((state.get("sessions") or {}).get(session) or {}).get("page")
    if not page:
        return None
    day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    events = [e for e in read_log(state_dir, since=start) if (e.get("at") or 0) < start + 86400]
    body = (f"*Written by `oc.sh inbox_agent log --publish` from log.jsonl after each batch; "
            f"`oc.sh inbox_agent log` reads the same.*\n\n{render_log(events)}\n")
    from oc_common import Workflowy, note_json, find_yaml_key

    async def write() -> str | None:
        handle = ((state.get("published") or {}).get(day) or {}).get(page)
        async with Workflowy() as wf:
            if handle:
                reply_text = await wf.call("node", "edit", {"node_handle": handle, "note": body, "diff": "none"})
                j = note_json(reply_text)
                if not (j and j.get("success") is False):
                    return handle
            reply_text = await wf.call("anchor", "point.capture", {"parent_handle": page, "name": f"📜 Inbox log · {day}",
                                                                  "content": body, "ap_id": "auto"})
            j = note_json(reply_text)
            found = (find_yaml_key(j, "uuid") or find_yaml_key(j, "node_id") or find_yaml_key(j, "ap_id")) if j else None
            if isinstance(found, str) and re.fullmatch(r"[A-Z0-9]{4,8}", found):
                found = f"[ap:{found}]"
            return found if isinstance(found, str) else None

    handle = asyncio.run(asyncio.wait_for(write(), 60))
    if handle:
        with transaction(state_dir) as st:
            st.setdefault("published", {}).setdefault(day, {})[page] = handle
    return handle


def prune(state: dict, now: float) -> None:
    """Settled items, finished batches, closed watches and watches rang longer ago than KEEP_DAYS leave state.json;
    log.jsonl keeps them."""
    old = now - KEEP_DAYS * 86400
    items = state.get("items") or {}
    for key in [k for k, i in items.items()
                if i.get("state") not in OPEN + FOR_CALL and (i.get("settled_at") or i["at"]) < old]:
        items.pop(key)
    batches = state.get("batches") or {}
    for key in [k for k, b in batches.items() if b.get("state") != "sent" and (b.get("created_at") or 0) < old]:
        batches.pop(key)
    findings = state.get("findings") or {}
    for key in [k for k, f in findings.items() if max(f.get("at") or 0, f.get("reminded_at") or 0) < old]:
        findings.pop(key)
    watches = state.get("watches") or {}
    for key in [k for k, w in watches.items() if (w.get("state") == "closed" and (w.get("closed_at") or 0) < old)
                or (w.get("state") == "rang" and (w.get("rang_at") or 0) < old)]:
        watches.pop(key)


# ----------------------------------------------------------------------------- the command

def _print_hold(result: dict) -> None:
    due = result["due"]
    when = "now" if result["urgent"] else f"{hhmm(due)} UTC" if due else "?"
    print(f"{TOKEN}{result['n']} {'straight to the primary' if result['urgent'] else 'held'}: the batch goes out {when}.")
    if result["urgent"]:
        print("Run now, in the background: bash " + str(OC_SH) + " inbox_agent tick --now")
    elif not result["ticking"]:
        print("No tick runs: arm one in the background now: bash " + str(OC_SH) + " inbox_agent tick")
    else:
        print("A tick is already armed: nothing to arm.")


def _nudge() -> None:
    """After each of the inbox's own verbs: its watches wait for a bell that is not running."""
    with contextlib.suppress(Exception):
        said = bell_nudge()
        if said:
            print(said)


def watch_line(result: dict) -> str:
    """The one line a registration prints: the watch verb, `oc.sh quick` and a fork's program doorbell."""
    w = result.get("watch") or {}
    if not result.get("registered"):
        return (f"🔔 not watched by the inbox agent ({result.get('status')}: {result.get('why')}): the caller arms its "
                "own doorbell")
    return (f"📥 {result.get('title') or 'The inbox agent'} {'already watches' if result.get('already') else 'watches'} "
            f"{w.get('program') or w.get('target')}"
            + (f" (Conductor {w.get('target')})" if w.get("program") and w.get("target") else "")
            + ": its stop rides the inbox's next batch to the Manager; arm no doorbell of your own."
            + (f" Note: {result['why']}." if result.get("why") else ""))


def render_watches(report: dict) -> str:
    bell_entry = report.get("bell") or {}
    lines = [f"Bell: {'live' if bell_entry.get('live') else 'down'}"
             + (f" · pid {bell_entry['pid']}" if bell_entry.get("pid") else "")
             + f" · {report.get('title') or report.get('session') or 'no inbox agent'}"]
    for w in report.get("watches") or []:
        lines.append(f"  {'⏳' if w['state'] == 'open' else '🔔'} {w.get('program') or '-'} · "
                     f"{w.get('target') or 'its Conductor not known yet'} · {w['state']}"
                     + (" · a wait holds it" if w.get("waiting") else " · no wait holds it" if w["state"] == "open"
                        else "")
                     + (f" · rang {hhmm(w['rang_at'])} UTC ({w.get('kind')}, {TOKEN}{w.get('last_item')})"
                        if w.get("rang_at") else "")
                     + (f" · by {w['by']}" if w.get("by") else "")
                     + (f" · its stop goes to fork {w['claimed_by']}'s doorbell" if w.get("claimed_by") else ""))
    if not report.get("watches"):
        lines.append("  no program watched")
    return "\n".join(lines)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="oc.sh inbox_agent", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    shown = verbs.add_parser("status", help="who covers: covering · starting · overdue · stopped (exit 0·3·4·5)")
    shown.add_argument("--json", action="store_true")
    shown.add_argument("--no-host", action="store_true", help="skip the session's liveness check")
    starts = verbs.add_parser("start", help="launch the next inbox agent on its session page")
    starts.add_argument("--page", required=True, help="the new session page (its note holds the launch prompt)")
    starts.add_argument("--model", help="override the inbox ladder with grok · kimi · gpt")
    starts.add_argument("--agent", help="override the inbox ladder and --model with a named quick agent")
    starts.add_argument("--successor-of", help="the covering inbox agent handing over")
    starts.add_argument("--title", help="default Inbox-NNN, the next number")
    starts.add_argument("--target", default=TARGET, help="context target, a fraction of the window (default 0.3)")
    stops = verbs.add_parser("stop", help="record a stand-down (never ends a process)")
    stops.add_argument("--session", required=True)
    beats = verbs.add_parser("beat", help="register one completed wake")
    beats.add_argument("--session")
    beats.add_argument("--page")
    holds = verbs.add_parser("hold", help="item N into the next batch to the primary")
    holds.add_argument("n", type=int)
    holds.add_argument("--text", required=True, help="one or two lines: what it asks, for the primary")
    holds.add_argument("--recommends", help="what the sender recommends, if it said")
    holds.add_argument("--urgent", action="store_true", help="straight to the primary, now")
    holds.add_argument("--every", help="this window's cadence instead of posture's (e.g. 30m)")
    holds.add_argument("--session")
    finds = verbs.add_parser("finding", help="a check-in finding into the next batch, once per KEY")
    finds.add_argument("key", help="the problem's identity, e.g. '[ap:P] -003 stuck since 13:50'")
    finds.add_argument("--text", required=True, help="one or two lines for the primary: what, since when, what you checked")
    finds.add_argument("--program", help="the program it concerns, [ap:P]")
    finds.add_argument("--recommends", help="the act you think is needed (the primary acts)")
    finds.add_argument("--urgent", action="store_true", help="straight to the primary (the urgent rules only)")
    finds.add_argument("--again", action="store_true", help="hold a KEY already reported once more, as a reminder")
    finds.add_argument("--known", action="store_true", help="record KEY as known (the baseline): never batched")
    finds.add_argument("--session")
    dones = verbs.add_parser("done", help="item N settled: no reply, no batch")
    dones.add_argument("n", type=int)
    dones.add_argument("--note")
    dones.add_argument("--session")
    for verb, says in (("reply", "the inbox's own bookkeeping answer to item N's sender"),
                       ("rule", "its own ruling on item N under Dan's standing permission [ap:9YT8P2] (the halt bar)")):
        replies = verbs.add_parser(verb, help=says)
        replies.add_argument("n", type=int)
        body = replies.add_mutually_exclusive_group(required=True)
        body.add_argument("--text")
        body.add_argument("--file")
        replies.add_argument("--session")
    ticks = verbs.add_parser("tick", help="(background) at the due time: send the batch, collect, fan out")
    ticks.add_argument("--now", action="store_true", help="send what waits now, as urgent")
    ticks.add_argument("--max", type=float, default=TICK_MAX, help="seconds for the primary's turn and its reply")
    ticks.add_argument("--session")
    collects = verbs.add_parser("collect", help="(background) the primary's reply to a sent batch, fanned out")
    collects.add_argument("batch")
    collects.add_argument("--max", type=float, default=TICK_MAX)
    bells = verbs.add_parser("bell", help="(background) the inbox's one doorbell: a seat wait per watched program; "
                                          "ends only for a HALT or a held ring with no tick running")
    bells.add_argument("--max", type=float, default=0, help="seconds before it ends with nothing rung (0: never)")
    bells.add_argument("--session")
    watches_p = verbs.add_parser("watch", help="register one program or session with the inbox's bell (while it "
                                               "covers): its stop rides the next batch instead of waking the Manager")
    watches_p.add_argument("handle", help="a program root [ap:PROG] (its current Conductor) or a session id")
    watches_p.add_argument("--program", help="with a session id: the program it is the Conductor of")
    watches_p.add_argument("--by", help="who registers it (default: the caller)")
    unwatches = verbs.add_parser("unwatch", help="stop watching one program or session")
    unwatches.add_argument("handle")
    lists = verbs.add_parser("watches", help="the bell and every watched program, and whether a wait holds it")
    lists.add_argument("--json", action="store_true")
    logs = verbs.add_parser("log", help="the history: in, held, settled, answered, ruled, batched, relayed")
    logs.add_argument("--since", default="24h", help="how far back (default 24h; 0 = everything)")
    logs.add_argument("--json", action="store_true")
    logs.add_argument("--publish", action="store_true", help="also copy today's history into Workflowy")
    verbs.add_parser("queue", help="the open items: what the next batch carries")
    args = parser.parse_args(argv)
    try:
        if args.verb == "status":
            report = status(check_host=not args.no_host)
            if args.json:
                print(json.dumps({**report, **{k: iso(report[k]) for k in (
                    "started_at", "stopped_at", "last_wake_at", "next_wake_at", "due_at")}}, indent=1, ensure_ascii=False))
            else:
                print("Inbox: " + line(report))
            return EXIT[report["status"]]
        if args.verb == "start":
            agent = args.agent
            if args.model is not None:
                agent, warning = agent_for(args.model, agent)
                if warning:
                    print(f"⚠️  {warning}", file=sys.stderr)
            report = start(args.page, successor_of=args.successor_of, title=args.title, agent=agent,
                           target_fraction=args.target)
            print("Inbox: " + line(report))
            return 0
        if args.verb == "stop":
            report = stop(args.session)
            print(f"Inbox: {args.session} stood down · now {line(report)}")
            return 0
        if args.verb == "beat":
            session = _session_of(load(), args.session)
            if not session:
                raise ValueError("--session: which inbox session is beating")
            report, warning = beat(session, args.page)
            if warning:
                print(f"⚠️  {warning}", file=sys.stderr)
            print("Inbox: " + line(report))
            _nudge()
            return 0
        if args.verb == "hold":
            result = hold(args.n, args.text, recommends=args.recommends, urgent=args.urgent,
                          every=duration(args.every) if args.every else None, session=args.session)
            _print_hold(result)
            _nudge()
            return 0
        if args.verb == "finding":
            result = finding(args.key, args.text, program=args.program, recommends=args.recommends,
                             urgent=args.urgent, again=args.again, known=args.known, session=args.session)
            if result.get("held"):
                _print_hold(result)
            elif result.get("known"):
                print(f"Known: {result['key']} (the baseline): never batched.")
            else:
                seen = result["seen"]
                said = {"known": "known", "rung": "rung by the doorbell"}.get(seen.get("state"), "reported")
                print(f"Already {said} since {hhmm(seen['at'])} "
                      f"UTC{' (' + TOKEN + str(seen['n']) + ')' if seen.get('n') else ''}: not held again "
                      "(--again holds a reminder).")
            _nudge()
            return 0
        if args.verb == "done":
            done(args.n, args.note, session=args.session)
            print(f"{TOKEN}{args.n} settled: no reply, no batch.")
            _nudge()
            return 0
        if args.verb in ("reply", "rule"):
            text = args.text if args.text is not None else Path(args.file).read_text(encoding="utf-8")
            rules = args.verb == "rule"
            rc = reply(args.n, text, rules=rules, session=args.session)
            print(f"{TOKEN}{args.n} {'ruled' if rules else 'answered'} by the inbox." if rc == 0 else
                  f"{TOKEN}{args.n}: the {'ruling' if rules else 'reply'} was not sent (exit {rc}); the item stays "
                  "open.")
            _nudge()
            return rc
        if args.verb == "tick":
            with transaction() as state:
                prune(state, time.time())
            rc = tick(now_flag=args.now, max_s=args.max, session=args.session)
            _nudge()
            return rc
        if args.verb == "collect":
            rc = collect(args.batch, max_s=args.max)
            _nudge()
            return rc
        if args.verb == "bell":
            return bell(session=args.session, max_s=args.max)
        if args.verb == "watch":
            from oc_managers import caller_identity
            by = args.by
            if not by:
                with contextlib.suppress(Exception):
                    by = caller_identity().get("label")
            result = watch(args.handle, program=args.program, by=by,
                           conductor=True if args.program and _is_session(args.handle) else None)
            print(watch_line(result))
            return 0 if result["registered"] else 3
        if args.verb == "unwatch":
            entry = unwatch(args.handle)
            print(f"🔕 no longer watching {entry.get('program') or entry.get('target')}: its stop rings no one.")
            return 0
        if args.verb == "watches":
            report = watch_report()
            print(json.dumps(report, indent=1, ensure_ascii=False) if args.json else render_watches(report))
            return 0
        if args.verb == "log":
            since = None if str(args.since).strip() in ("0", "all") else since_of(args.since)
            events = read_log(since=since)
            print(json.dumps(events, indent=1, ensure_ascii=False) if args.json else render_log(events))
            if args.publish:
                handle = publish()
                print(f"published: {handle}" if handle else "not published (no inbox page, or Workflowy refused)")
            return 0
        state = load()
        items = open_items(state, state.get("current"))
        held = sorted((i for i in (state.get("items") or {}).values() if i.get("state") in FOR_CALL),
                      key=lambda i: i["n"])
        if not items and not held:
            print("No open items.")
            return 0
        due = due_at(state, state.get("current"))
        if items:
            print(f"Open items (next batch {hhmm(due) + ' UTC' if due else 'not due'}):")
        for item in items:
            print(f"  {TOKEN}{item['n']} {item['state']:7} {hhmm(item['at'])} · {item.get('sender')} · "
                  f"{(item.get('summary') or ' '.join(str(item.get('text') or '').split()))[:120]}")
        if held:   # a fork's doorbell brings these; each returns to the batch by itself if it cannot
            print("Held for a fork's doorbell (settled on its receipt, else back to the batch):")
        for item in held:
            who = (item.get("claim") or item.get("delivery") or {}).get("fork") or "?"
            print(f"  {TOKEN}{item['n']} {item['state']} · fork {who} · "
                  f"{' '.join(str(item.get('summary') or '').split())[:120]}")
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"oc.sh inbox_agent {args.verb}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
