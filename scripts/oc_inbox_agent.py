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
  Reading (anyone):
    oc.sh inbox_agent log [--since 24h] [--json] [--publish]   in · held · done · replied · ruled · batched · relayed …
    oc.sh inbox_agent queue                            the open items: what the next batch carries

While it covers (or is starting), a program's bare `oc.sh steer --manager` and the allocator's notices reach it
instead of the primary (oc_managers.current_target); each message arrives tagged 📥N. Every item needs a disposition
(hold, done, reply) within 20 minutes, and a due batch must go out within 10 minutes of its time, or the inbox reads
overdue and messages fall back to the primary as before. The primary answers a batch in its own chat, one line per
item (`B0007.2 → [ap:PROG]: …`, `B0007.3 (noted)`, `B0007 (hold)`); the tick reads that reply from the primary's
conversation and sends each line, verbatim, under the primary's own label with "via Inbox-NNN" (oc_steer.voice,
`relay`). A reply with no such line is asked about once, never guessed. State and history live only under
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
MODELS = {"grok": "quick-grok47sub-high", "kimi": "quick-kimi31-max", "gpt": "quick-sol62-xhigh"}
AGENT = MODELS["grok"]
ROW = "MGR_TOOL.inbox"
TARGET = "0.3"
OC_SH = Path(__file__).resolve().parent / "oc.sh"
TOKEN = "📥"
OPEN = ("new", "held", "urgent")   # an item still owed something: a disposition, or an answer from the primary
ARROW = r"(?:→|->|⟶|=>)"
REPLY_LINE = re.compile(
    rf"^[\s>*•`-]*(?P<batch>B\d{{4,}})(?:\.(?P<item>\d+))?[*`]*\s*(?:"
    rf"{ARROW}\s*(?P<target>\[ap:[A-Za-z0-9]+\])\s*"
    r"(?:\((?P<auth>rules,? under \[ap:[A-Za-z0-9]+\]|[Dd]an rules)\))?"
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
    if str(session).startswith("cc-"):
        try:
            import oc_claude
            record = oc_claude.status(session)["record"]
        except Exception as exc:  # noqa: BLE001 - an unreadable host is unknown, never dead
            return None, f"host unreadable ({' '.join(str(exc).split())[:120]})"
        owner, state = record.get("owner"), record.get("state")
        if owner == "host" and state in ("ready", "launching", "initializing"):
            return True, f"alive ({state})"
        if owner == "gone" and record.get("last_input_uuid"):
            return True, "its process ended; a message resumes it"
        return False, f"the host has no live session ({owner or 'no owner'} · {state or 'no state'})"
    try:
        from oc_client import OpenCodeError, oc_session
        session_record = oc_session(session)
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "status", None) == 404:
            return False, "its OpenCode session is gone"
        return None, f"OpenCode unreadable ({' '.join(str(exc).split())[:120]})"
    if ((session_record or {}).get("time") or {}).get("archived"):
        return False, "its OpenCode session is archived"
    return True, "alive (OpenCode)"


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


def open_items(state: dict, session: str | None = None) -> list[dict]:
    items = [i for i in (state.get("items") or {}).values() if i.get("state") in OPEN]
    if session:
        items = [i for i in items if i.get("session") == session]
    return sorted(items, key=lambda i: i["n"])


def waiting(state: dict, session: str | None = None) -> list[dict]:
    """Held and urgent items not yet in a batch that is out with the primary: what the next batch carries."""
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
#   comment=Who covers the programs' messages now: covering, starting (launched, nothing settled yet, within 30 minutes), overdue (an item waiting 20 minutes for its disposition, a due batch not out 10 minutes after its time with no live tick, a sent batch with no live collector, or the session gone) or stopped; exit 0 · 3 · 4 · 5. Routing sends to the inbox while covering or starting and falls back to the primary otherwise. The liveness read is skipped when check_host is False.,
# ]
def status(*, now: float | None = None, state: dict | None = None, check_host: bool = True, alive=None,
           timer_alive=None) -> dict:
    """The current inbox agent's status, from its state (and optionally its session's liveness)."""
    now = time.time() if now is None else now
    state = load() if state is None else state
    current = state.get("current")
    record = (state.get("sessions") or {}).get(current) if current else None
    out = {"status": "stopped", "session": current, "page": None, "title": None, "agent": None,
           "last_wake_at": None, "next_wake_at": None, "wakes": 0, "host": None,
           "reason": "no inbox agent has registered", "open": 0, "unhandled": 0, "due_at": None, "out": None}
    if not record:
        return out
    items = open_items(state, current)
    late = [i for i in items if i["state"] == "new" and now - i["at"] > HANDLE_WITHIN]
    due = due_at(state, current)
    sent = [b for b in (state.get("batches") or {}).values() if b.get("session") == current and b.get("state") == "sent"]
    out.update(page=record.get("page"), title=record.get("title"), agent=record.get("agent"),
               wakes=record.get("wakes", 0), last_wake_at=record.get("last_wake_at"), due_at=due,
               next_wake_at=due, open=len([i for i in items if i["state"] != "new"]),
               unhandled=len([i for i in items if i["state"] == "new"]),
               out=sent[0]["id"] if sent else None)
    if record.get("stopped_at"):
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
    if check_host and out["status"] in ("covering", "starting"):
        live, why = (alive or host_alive)(current)
        out["host"] = why
        if live is False:
            out.update(status="overdue", reason=f"{why}: the Manager restarts the inbox agent")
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


def launch(page: str, title: str, agent: str, target_fraction: str = TARGET) -> str:
    """One quick seat on the inbox's own row and session page (its note holds the launch prompt) → its id."""
    command = ["bash", str(OC_SH), "seat", "quick", "--agent", agent, "--socket", page, "--row", ROW,
               "--title", title, "--target", str(target_fraction), "--no-wait"]
    done = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False)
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
    key = {"grok47": "grok", "kimi31": "kimi", "kimi31-max": "kimi", "sol": "gpt", "sol62": "gpt",
           "sol62-xhigh": "gpt"}.get(key, key)
    if key in MODELS:
        return MODELS[key], None
    return AGENT, f"--model {model!r} is not grok, kimi or gpt: starting {AGENT} (pass --agent for any other seat)"


# @beacon[
#   id=oc-inbox-agent@start,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Launches the next inbox agent on its session page (an OpenCode quick seat: Grok 4.7 by default, Kimi or GPT by --model; row MGR_TOOL.inbox, target 0.3) and registers it as starting. Never two: refuses while another session covers or is starting unless --successor-of names it; an overdue or stopped inbox may be replaced.,
# ]
def start(page: str, *, successor_of: str | None = None, title: str | None = None, agent: str = AGENT,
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
    session = (launcher or launch)(page, title, agent, target_fraction)
    with transaction(state_dir) as state:
        state.setdefault("sessions", {})[session] = {"page": page, "title": title, "started_at": now, "agent": agent,
                                                     "successor_of": successor_of, "wakes": 0}
        if successor_of:
            # the open items move to the successor: it settles them and its batches carry them
            for item in open_items(state, successor_of):
                item["session"] = session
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
#   comment=The inbox's disposition for anything that needs a decision: item N joins the next batch with the inbox's one- or two-line summary and the sender's recommendation. The first item into an empty window opens it at 15 minutes, or an hour while oc.sh posture reads Claude hot or at its wall (--every overrides); --urgent sends at once (a critical program's HALT, a message for Dan, a runaway spike). Prints the background tick to arm.,
# ]
def hold(n: int, summary: str, *, recommends: str | None = None, urgent: bool = False, every: float | None = None,
         session: str | None = None, now: float | None = None, state_dir=None, band_reader=None) -> dict:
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
        _wake(state, owner, now)
        if not waiting(state) and not urgent:
            state["window"] = {"opened_at": now, "every": every or window_every(band),
                               "why": f"--every {int((every or 0) // 60)}m" if every else why}
        elif every and not urgent:
            state.setdefault("window", {"opened_at": now})["every"] = every
        item.update(state="urgent" if urgent else "held", summary=summary, recommends=recommends, held_at=now)
        due = due_at(state)
        record = state["sessions"][owner]
        ticking = _timer_alive(record.get("timer"))
    log_event("urgent" if urgent else "held", state_dir=state_dir, now=now, n=n, summary=summary,
              recommends=recommends, due=due)
    return {"n": n, "due": due, "urgent": urgent, "ticking": bool(ticking), "window": (load(state_dir).get("window"))}


# @beacon[
#   id=oc-inbox-agent@finding,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The hourly check-in's one way into the batch: a finding (a death, a stall, a HALT nobody asked about, a quota line) becomes a new item through admit and arrived, sender `Inbox-NNN check-in`, and is disposed through hold (--urgent only under the urgent rules). Its KEY is remembered in the shared state, so a finding already reported (or recorded --known at the baseline) is not held again by this inbox or its successor; --again holds a reminder.,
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
    title = ((state.get("sessions") or {}).get(owner) or {}).get("title") or "Inbox"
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
    """(program handle, session id) a reply to this item goes to: the sender's own reply route (`oc.sh steer "[ap:P]"
    [--sid S]`), else its program's current Conductor; (None, None) when it has none (the Seat allocator)."""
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
#   comment=One batch as the primary reads it: a head (📦 Batch or ⚡ Urgent, its id, item count, the inbox and the time), one line per item (its id B0007.N, the sender and program, 📥N and when, the inbox's summary, the sender's recommendation, how often it was asked before), and the reply format: one line per item, `B0007.N → [ap:PROG]: …` with (rules, under [ap:X]) or (Dan rules) for a ruling, `B0007.N (noted)`, `B0007 (hold)`; other text is ignored.,
# ]
def compose_batch(batch_id: str, items: list[dict], *, title: str, now: float, urgent: bool = False) -> str:
    head = (f"{'⚡ Urgent' if urgent else '📦 Batch'} {batch_id} · {len(items)} item{'' if len(items) == 1 else 's'} · "
            f"{title} · {hhmm(now)} UTC")
    lines = [head, ""]
    for k, item in enumerate(items, 1):
        who = item.get("sender") or "?"
        program = item.get("program")
        where = f" · {program}" if program and program not in who else ""
        again = f" · asked {item['asked']}× before" if item.get("asked") else ""
        rec = f" Recommends: {item['recommends']}" if item.get("recommends") else ""
        lines.append(f"{batch_id}.{k} · {who}{where} · {TOKEN}{item['n']} {hhmm(item['at'])}{again} · "
                     f"{item.get('summary') or ''}{rec}")
    lines += ["", f"Reply in your own chat, one line per item: `{batch_id}.N → [ap:PROG]: your words` (after the "
                  "handle, `(rules, under [ap:X])` for your ruling under that delegation, `(Dan rules)` for Dan's "
                  f"own), `{batch_id}.N (noted)` to settle it with no message, `{batch_id} (hold)` to keep them all. "
                  "I send only those lines, each under your own label; I ignore the rest."]
    return "\n".join(lines)


# @beacon[
#   id=oc-inbox-agent@parse_reply,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The guard on the primary's batch reply: only lines that echo this batch's id in the format count (`B0007.N → [ap:PROG] [(rules, under [ap:X]) | (Dan rules)]: text`, `B0007.N (noted)`, `B0007 (hold)`), each on its own line; every other line of the reply is ignored, and a line naming an item the batch does not have is reported, never sent.,
# ]
def parse_reply(text: str, batch_id: str, size: int) -> tuple[list[dict], list[str]]:
    """→ (the batch's answer lines, the ignored lines that looked like answers but did not fit)."""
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
        auth = m.group("auth")
        kind = "dan" if auth and auth.lower() == "dan rules" else "rules" if auth else "writes"
        under = re.search(r"\[ap:[A-Za-z0-9]+\]", auth).group(0) if kind == "rules" else None
        lines.append({"item": item, "target": m.group("target"), "kind": kind, "under": under,
                      "text": m.group("text").strip()})
    return lines, odd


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
               state_dir=None) -> tuple[int, str]:
    """One answer line to its program (or the asking worker), under the primary's own label: `Manager-Session-NNN
    writes:` / `rules, under [ap:X]:` / `Dan rules:`, its tail naming the inbox (`via Inbox-NNN`)."""
    argv = [target, "--record", "--file", str(_tmp(state_dir, "relay", text))] + (["--sid", sid] if sid else [])
    argv += ["--asks"] if kind == "writes" else ["--rules"] + (["--under", under] if under else [])
    return steer(argv, relay={"number": number, "via": via, "dan": kind == "dan", "under": under})


# @beacon[
#   id=oc-inbox-agent@settle,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Fans one batch's answer lines out: each line becomes its own steer under the primary's own label via the inbox (to the asking worker's session when the line names the item's own program, else that program's current Conductor), never sent twice; (noted) settles an item with no message, (hold) keeps the batch; an item with no line stays open and rides the next batch, its asked count raised.,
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
        key = f"{line['item'] or 0}:{hashlib.sha1(line['text'].encode('utf-8')).hexdigest()[:12]}"
        if key in done_keys:
            if n:
                answered.add(n)
            continue
        program, sid = route_of(item) if item else (None, None)
        sid = sid if program and ap_core(program) == ap_core(line["target"]) else None
        rc, out = (relay or relay_send)(target=line["target"], sid=sid, text=line["text"], kind=line["kind"],
                                       under=line.get("under"), number=batch["number"], via=via, state_dir=state_dir)
        entry = {"item": n, "target": line["target"], "sid": sid, "kind": line["kind"], "under": line.get("under"),
                 "text": line["text"], "rc": rc, "at": now, "record": record_handle(out)}
        log_event("relayed", state_dir=state_dir, now=now, batch=batch_id, **entry)
        with transaction(state_dir) as st:
            st["batches"][batch_id].setdefault("relays", {})[key] = entry
        if rc == 0:
            sent.append(entry)
            if n:
                answered.add(n)
        else:
            failed.append({**entry, "output": out[-1500:]})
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
                f"{' under ' + entry['under'] if entry['under'] else ''} · {entry['text'][:100]}"
                + (f" · {entry['record']}" if entry["record"] else ""))
        for entry in result["failed"]:
            out(f"   ❌ {entry['target']} (exit {entry['rc']}): {entry['output'][-300:]}")
        for raw in odd:
            out(f"   ⚠️ ignored (not an answer line for {batch_id}): {raw[:160]}")
        if result["left"]:
            out(f"   {len(result['left'])} item(s) still open ({', '.join(TOKEN + str(n) for n in result['left'])}): "
                "they ride the next batch; arm the tick again in the background (oc.sh inbox_agent tick)")
        try:
            (publisher or publish)(state_dir=state_dir)
        except Exception as exc:  # noqa: BLE001 - the Workflowy copy of the log is best effort
            out(f"   (the day's log was not published to Workflowy: {str(exc)[:120]})")
        return 4 if result["failed"] else 0
    finally:
        if not registered:
            _clear_timer(batch["session"], state_dir)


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
        return (f"{t} ➜ {e.get('batch')} → {e.get('target')} · {e.get('kind')}"
                f"{' under ' + e['under'] if e.get('under') else ''} · {clip(e.get('text'))}"
                + ("" if e.get("rc") == 0 else f" · FAILED (exit {e.get('rc')})"))
    if ev == "noted":
        return f"{t} ✓ {e.get('n')} noted by the primary ({e.get('batch')})"
    if ev in ("asked-again", "unanswered", "unsent"):
        return f"{t} ⚠️ {e.get('batch')} {ev}"
    if ev == "known":
        return f"{t} 🔭 known at the check-in's baseline, never batched · {e.get('key')} · {clip(e.get('text'))}"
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
    """Settled items and finished batches older than KEEP_DAYS leave state.json; log.jsonl keeps them."""
    old = now - KEEP_DAYS * 86400
    items = state.get("items") or {}
    for key in [k for k, i in items.items() if i.get("state") not in OPEN and (i.get("settled_at") or i["at"]) < old]:
        items.pop(key)
    batches = state.get("batches") or {}
    for key in [k for k, b in batches.items() if b.get("state") != "sent" and (b.get("created_at") or 0) < old]:
        batches.pop(key)
    findings = state.get("findings") or {}
    for key in [k for k, f in findings.items() if max(f.get("at") or 0, f.get("reminded_at") or 0) < old]:
        findings.pop(key)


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
    starts.add_argument("--model", help="grok (default, Grok 4.7) · kimi · gpt")
    starts.add_argument("--agent", help="any quick agent instead of --model")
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
                print(json.dumps({**report, **{k: iso(report[k]) for k in ("last_wake_at", "next_wake_at", "due_at")}},
                                 indent=1, ensure_ascii=False))
            else:
                print("Inbox: " + line(report))
            return EXIT[report["status"]]
        if args.verb == "start":
            agent, warning = agent_for(args.model, args.agent)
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
            return 0
        if args.verb == "hold":
            result = hold(args.n, args.text, recommends=args.recommends, urgent=args.urgent,
                          every=duration(args.every) if args.every else None, session=args.session)
            _print_hold(result)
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
                print(f"Already {'known' if seen.get('state') == 'known' else 'reported'} since {hhmm(seen['at'])} "
                      f"UTC{' (' + TOKEN + str(seen['n']) + ')' if seen.get('n') else ''}: not held again "
                      "(--again holds a reminder).")
            return 0
        if args.verb == "done":
            done(args.n, args.note, session=args.session)
            print(f"{TOKEN}{args.n} settled: no reply, no batch.")
            return 0
        if args.verb in ("reply", "rule"):
            text = args.text if args.text is not None else Path(args.file).read_text(encoding="utf-8")
            rules = args.verb == "rule"
            rc = reply(args.n, text, rules=rules, session=args.session)
            print(f"{TOKEN}{args.n} {'ruled' if rules else 'answered'} by the inbox." if rc == 0 else
                  f"{TOKEN}{args.n}: the {'ruling' if rules else 'reply'} was not sent (exit {rc}); the item stays "
                  "open.")
            return rc
        if args.verb == "tick":
            with transaction() as state:
                prune(state, time.time())
            return tick(now_flag=args.now, max_s=args.max, session=args.session)
        if args.verb == "collect":
            return collect(args.batch, max_s=args.max)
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
        if not items:
            print("No open items.")
            return 0
        due = due_at(state, state.get("current"))
        print(f"Open items (next batch {hhmm(due) + ' UTC' if due else 'not due'}):")
        for item in items:
            print(f"  {TOKEN}{item['n']} {item['state']:7} {hhmm(item['at'])} · {item.get('sender')} · "
                  f"{(item.get('summary') or ' '.join(str(item.get('text') or '').split()))[:120]}")
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"oc.sh inbox_agent {args.verb}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
