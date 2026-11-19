#!/usr/bin/env python3
"""oc.sh standing ensure: recover Dan's inbox and allocator after a reboot, a missed wake or a wall."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
DOCKS = {"inbox_agent": "5d596123", "allocator_agent": "[ap:5HJ140]"}
NAMES = {"inbox_agent": "Inbox", "allocator_agent": "Allocator"}
PAGE_SLOT = "{{new session page}}"
AP = r"\[ap:[A-Za-z0-9]+\]"
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


@dataclass(frozen=True)
class SessionReading:
    alive: bool | None
    reason: str
    agent: str | None = None
    model: str | None = None
    can_resume: bool = False


def one_line(value, limit=240) -> str:
    return " ".join(str(value).split())[:limit] or type(value).__name__


def read_session(session: str, *, resumable: bool = False) -> SessionReading:
    """One backend read for liveness and the seat actually in use, including pre-ladder registrations."""
    if session.startswith("cc-"):
        from oc_backend import connect

        try:
            host = connect(require_seats=False, wait=False)
            record = host.call("state", execution_id=session, wait=False)
        except Exception as exc:  # noqa: BLE001 — a failed observation is not a missing session
            if "unknown exact execution ID" in str(exc):
                return SessionReading(False, "its Claude session is gone")
            return SessionReading(None, f"host unreadable ({one_line(exc)})")
        if not isinstance(record, dict):
            return SessionReading(None, "host returned an unreadable session record")
        owner, state = record.get("owner"), record.get("state")
        model = record.get("actual_model") or record.get("requested_model")
        model = model if isinstance(model, str) else None
        if model and "/" not in model:
            model = f"anthropic/{model}"
        agent = record.get("agent")
        if owner == "host" and state in ("ready", "launching", "initializing"):
            return SessionReading(True, f"alive ({state})", agent, model)
        if record.get("archived"):
            return SessionReading(False, "its Claude session is archived", agent, model)
        if owner == "gone" and record.get("last_input_uuid") and state not in ("launch_failed", "launch_blocked"):
            return SessionReading(resumable, "its process ended; a message resumes it", agent, model, can_resume=True)
        if owner in (None, "unknown", "draining") or state == "ownership_unknown":
            return SessionReading(None, f"host session liveness unknown ({owner or 'no owner'} · {state or 'no state'})",
                                  agent, model)
        return SessionReading(False, f"the host has no live session ({owner} · {state})", agent, model)

    from oc_client import oc_request

    try:
        code, record = oc_request("GET", f"/api/session/{session}", timeout=5)
    except Exception as exc:  # noqa: BLE001 — a failed observation is not a missing session
        return SessionReading(None, f"OpenCode unreadable ({one_line(exc)})")
    if code == 404:
        return SessionReading(False, "its OpenCode session is gone")
    if code != 200 or not isinstance(record, dict) or not record.get("id"):
        return SessionReading(None, f"OpenCode session unreadable (HTTP {code})")
    meta = record["metadata"] if isinstance(record.get("metadata"), dict) else {}
    identities = record.get("model")
    model = identities if isinstance(identities, str) and "/" in identities else None
    if isinstance(identities, dict):
        provider, identifier = identities.get("providerID"), identities.get("id") or identities.get("modelID")
        if provider and identifier:
            model = f"{provider}/{identifier}"
    if not model and isinstance(meta.get("model"), str):
        model = meta["model"]
    agent = meta.get("agent") or record.get("agent")
    if isinstance(record.get("time"), dict) and record["time"].get("archived"):
        return SessionReading(False, "its OpenCode session is archived", agent, model)
    return SessionReading(True, "alive (OpenCode)", agent, model)


def boot_time() -> int | None:
    """Linux boot time: a surviving OpenCode conversation does not mean its pre-reboot timers survived."""
    try:
        with open("/proc/stat", encoding="ascii") as stat:
            return next(int(row.split()[1]) for row in stat if row.startswith("btime "))
    except (OSError, ValueError, StopIteration):
        return None


def plan(role: str, status: dict, *, family: str | None, band: str | None, boot_at: int | None,
         can_resume: bool = False) -> dict:
    """Decide from status evidence and the current family band. A deliberate stop wins over every recovery."""
    sid, state = status.get("session"), status["status"]
    last = status.get("last_wake_at") or status.get("started_at")
    if status.get("stopped_at") is not None:
        action, reason = "leave", f"deliberately stood down ({status['reason']})"
    elif not sid:
        action, reason = "leave", status["reason"]
    elif band == "wall" or (status.get("alive") is False and not can_resume):
        action = "successor"
        reason = f"{family} is at its wall" if band == "wall" else status.get("host") or "session is gone"
    elif boot_at is not None and last is not None and last < boot_at:
        action, reason = "wake", "the conversation survived, but its last wake or start predates this boot"
    elif can_resume or state in ("overdue", "stopped"):
        action, reason = "wake", status["reason"]
    else:
        action, reason = "leave", status["reason"]
    if sid and status.get("alive") is None and status.get("stopped_at") is None:
        reason += f"; {status.get('host') or 'session liveness unknown'}"
    return {"role": role, "title": status.get("title") or NAMES[role], "session": sid, "page": status.get("page"),
            "family": family, "band": band, "status": state, "action": action, "reason": reason}


def successor_prompt(note: str, name: str, old_page: str, next_title: str) -> tuple[str, str]:
    """Take the launch prompt, not the mutable state above it. Keep the predecessor's current allocator mode."""
    m = re.search(rf"^You are \*\*({name}-\d+)\*\*, (Dan's [^:\n]+): .*?(?= Your page is )", note, re.M)
    if not m:
        raise ValueError(f"{old_page}: no {name} launch prompt found")
    old_title, role = m.groups()
    state, prompt = note[:m.start()], note[m.end():].lstrip()
    prompt, count = re.subn(rf"^Your page is (?:{AP}|{UUID})(?=[;.])", f"Your page is {PAGE_SLOT}", prompt, count=1)
    if not count:
        raise ValueError(f"{old_page}: launch prompt has no session page field")
    prompt = f"You are **{next_title}**, {role}: a standing session, alone in this job. {prompt}"
    previous = f"Your predecessor is {old_title} (page {old_page})."
    if name == "Allocator":
        previous = previous[:-1] + ": its handoff is the state block at the top of its page; read it and its last " \
                                   "three wake records, then run your first wake."
    prompt, count = re.subn(
        rf"\bYour predecessor is {name}-\d+ \(page (?:{AP}|{UUID})\)(?:: [^.\n]+)?\.|You have no predecessor[^.\n]*\.",
        previous, prompt, count=1)
    if not count:
        first, sep, rest = prompt.partition("\n")
        prompt = f"{first} {previous}{sep}{rest}"

    if name == "Allocator":
        mode = re.search(r"^\s*-\s+\*\*mode:\*\*\s*(live|dry(?: run)?)\b", state, re.M | re.I)
        old_mode = re.search(r"You are in \*\*(live|dry(?: run)?)\*\* mode", prompt, re.I)
        if mode and (not old_mode or mode[1].casefold().split()[0] != old_mode[1].casefold().split()[0]):
            mode_name = "live" if mode[1].casefold() == "live" else "dry run"
            instruction = f"You are in **{mode_name}** mode per your predecessor's state; only Dan's word relayed " \
                          "by the Manager changes the mode."
            if old_mode:
                # Match the authority sentence through "changes the mode", not any periods in an authority citation.
                prompt, replaced = re.subn(r"You are in \*\*(?:live|dry(?: run)?)\*\* mode[^\n]*?changes the mode\.",
                                            instruction, prompt, count=1, flags=re.I)
                if not replaced:
                    prompt = prompt[:old_mode.start()] + instruction + " " + prompt[old_mode.end():].lstrip(". ")
            else:
                prompt = f"{prompt.rstrip()}\n\n{instruction}"
    return old_title, prompt.strip()


async def successor_spec(wf, item: dict, next_title: str) -> tuple[str, str]:
    """Read the actual predecessor prompt and number past both the registry and the pages already in the Dock."""
    from oc_common import note_json

    role, old_page = item["role"], item["page"]
    if not old_page:
        raise ValueError("no predecessor page is registered")
    name = NAMES[role]
    _, note = await wf.read_note(old_page)
    old_title, _ = successor_prompt(note, name, old_page, next_title)
    raw = await wf.call("anchor", "dock.peek", {"dock_handle": DOCKS[role], "detail": "full",
                                              "include_completed": True})
    peek = note_json(raw) or {}
    if not peek.get("success") or not isinstance(peek.get("rows"), list):
        raise RuntimeError(f"could not read the {name} Dock ({one_line(raw)})")
    pattern = rf"^(?:{AP}\s+)?{name}-(\d+)(?:\s|$)"
    numbers = [int(m[1]) for row in peek["rows"] if (m := re.match(pattern, row.get("name") or ""))]
    number = max([int(next_title.rsplit("-", 1)[-1]), int(old_title.rsplit("-", 1)[-1]) + 1,
                  *(n + 1 for n in numbers)])
    title = f"{name}-{number:03d}"
    return title, successor_prompt(note, name, old_page, title)[1]


async def create_successor(wf, item: dict, prompt: str) -> None:
    """Create once, fill the new page's own handle by exact edit, and only then make it ready to launch."""
    from oc_common import find_yaml_key, note_json

    raw = await wf.call("anchor", "point.capture", {"parent_handle": DOCKS[item["role"]],
                                                   "name": item["next_title"], "content": prompt, "ap_id": "auto"})
    result = note_json(raw) or {}
    if not result.get("success"):
        raise RuntimeError(f"page creation not acknowledged ({one_line(raw)})")
    ap_id = find_yaml_key(result, "ap_id")
    page = f"[ap:{ap_id}]" if isinstance(ap_id, str) and re.fullmatch(r"[A-Za-z0-9]{4,8}", ap_id) else ap_id
    if not isinstance(page, str) or not re.fullmatch(AP, page):
        page = find_yaml_key(result, "uuid") or find_yaml_key(result, "node_id")
    if not isinstance(page, str) or not re.fullmatch(rf"{AP}|{UUID}", page):
        raise RuntimeError(f"could not confirm the new page's handle ({one_line(raw)})")
    item["next_page"] = page
    raw = await wf.call("node", "edit", {"node_handle": page, "note_search": f"Your page is {PAGE_SLOT}",
                                        "note_replace": f"Your page is {page}", "diff": "none"})
    edit = note_json(raw) or {}
    if not edit.get("success") or edit.get("edits_applied") != 1:
        raise RuntimeError(f"the self reference on {page} was not written ({one_line(raw)})")


def command(argv: list[str], *, text: str | None = None, selected: bool = False) -> None:
    """Use the existing CLI paths; keep their multi-line receipts off the two-line ensure output."""
    env = {**os.environ, "OC_SEAT_POSTURE": "off"} if selected else None
    result = subprocess.run(["bash", str(HERE / "oc.sh"), *argv], input=text,
                            stdin=None if text is not None else subprocess.DEVNULL, capture_output=True,
                            encoding="utf-8", errors="replace", env=env)
    if result.returncode:
        lines = (result.stderr.strip() or result.stdout.strip()).splitlines()
        raise RuntimeError(f"{' '.join(argv[:2])} exit {result.returncode}: {one_line(' '.join(lines[-2:]))}")


def wake(item: dict) -> None:
    from oc_common import newest_manager_session
    from oc_managers import caller_identity

    if item["session"].startswith("ses_"):
        # The OpenCode service may have come up before the daemon. Use the same quick-folder MCP
        # connect and settle step a fresh standing seat gets; a failed check warns, not blocks delivery.
        from oc_seat import wait_quick_mcp

        try:
            wait_quick_mcp(max_s=30)
        except (Exception, SystemExit) as exc:
            item["warning"] = f"OpenCode's Workflowy connection is unconfirmed ({one_line(exc)})"

    if item["role"] == "inbox_agent":
        route = ["--manager", "inbox"]
        text = ("Standing agent recovery: settle this message and the open queue. If no collector runs for an "
                "outstanding batch, reattach; if a batch waits with no tick, re-arm it. Re-arm your bell if down "
                "and resume the hourly check-in if it is not already armed and the inbox owns it.")
    else:
        if not item["page"]:
            raise ValueError("no allocator session page is registered")
        route = [item["page"], "--sid", item["session"], "--socket", item["page"], "--force", "--no-reminder"]
        text = "Standing agent recovery: run one allocator wake now and re-arm your timer if it is not already armed."
    caller = caller_identity()
    if caller.get("manager") and caller.get("stamp"):
        route += ["--session", caller["stamp"]]
    elif not caller.get("conversation"):
        # The boot script acts for the current Manager without requiring a prior interactive --remember.
        nnn = asyncio.run(newest_manager_session())
        if nnn is not None:
            route += ["--session", f"{nnn:03d}"]
    command(["steer", *route, "--asks", "--file", "-"], text=text)


def readiness() -> str | None:
    from oc_backend import connect
    from oc_client import oc_request
    from oc_common import WorkflowyHTTP, note_json, run_bounded

    try:
        code, info = oc_request("GET", "/api/info", timeout=3)
        if code != 200 or not isinstance(info, dict) or not info.get("version"):
            return "OpenCode is not answering"
    except Exception:  # noqa: BLE001 — try again during startup
        return "OpenCode is not answering"
    try:
        connect(require_seats=False, wait=False)
    except Exception:  # noqa: BLE001 — try again during startup
        return "the Claude host is not answering"

    async def broker():
        async with WorkflowyHTTP() as wf:
            return note_json(await wf.call("system", "broker.status", {}))

    try:
        status = run_bounded(broker, 4) or {}
    except Exception:  # noqa: BLE001 — try again during startup
        status = {}
    if not status.get("success"):
        return "the Workflowy daemon is not answering"
    if not status.get("endpoints"):
        return "no Workflowy tab is connected"
    return None


def wait_ready(probe=readiness, *, seconds=90, clock=time.monotonic, sleep=time.sleep) -> str | None:
    deadline = clock() + seconds
    while (why := probe()) is not None:
        remaining = deadline - clock()
        if remaining <= 0:
            return why
        sleep(min(5, remaining))
    return None


def ensure(dry_run: bool) -> list[dict]:
    import oc_allocator_agent
    import oc_inbox_agent
    import oc_seat_posture as posture
    from oc_common import WorkflowyHTTP

    reading = (None, None, "posture check off") if posture.disabled() else posture.read_bands()
    bands = reading[0] or {}
    families, boot_at = posture.call_families(), boot_time()
    ladder_read = None
    items = []
    for role, module in (("inbox_agent", oc_inbox_agent), ("allocator_agent", oc_allocator_agent)):
        state = module.load()
        seen = SessionReading(None, "session not read")

        def alive(sid):
            nonlocal seen
            seen = read_session(sid, resumable=(role == "inbox_agent"))
            return seen.alive, seen.reason

        report = module.status(state=state, alive=alive)
        try:
            model = seen.model or posture.model_of_agent(seen.agent or report["agent"])
        except (OSError, UnicodeError):
            model = None
        family = posture.family_of(model, families)
        item = plan(role, report, family=family, band=bands.get(family), boot_at=boot_at, can_resume=seen.can_resume)
        if not bands and reading[2]:
            item["posture"] = reading[2]
            if item["action"] != "successor":
                item["reason"] += f"; posture: {reading[2]}"
        item["outcome"] = "unchanged" if item["action"] == "leave" else "planned"
        items.append(item)
        try:
            if item["action"] == "wake" and not dry_run:
                wake(item)
                item["outcome"] = "woken"
            elif item["action"] == "successor":
                if ladder_read is None and bands:
                    ladder_read = posture.read_ladders()
                pick = posture.standing_seat(role, module.AGENT, reading=reading, ladder_read=ladder_read)
                item.update(next_agent=pick.agent, pick=pick.detail)

                async def prepare():
                    async with WorkflowyHTTP() as wf:
                        item["next_title"], prompt = await successor_spec(wf, item, module.next_title(state, item["session"]))
                        if not dry_run:
                            await create_successor(wf, item, prompt)

                asyncio.run(prepare())
                if not dry_run:
                    command([role, "start", "--page", item["next_page"], "--title", item["next_title"],
                             "--successor-of", item["session"], "--agent", item["next_agent"]], selected=True)
                    item["outcome"] = "started"
                    command([role, "stop", "--session", item["session"]])
        except Exception as exc:  # noqa: BLE001 — a problem with one role must not strand the other
            item["error"] = one_line(exc)
            if item["outcome"] != "started":
                item["outcome"] = "error"
    return items


def line(item: dict) -> str:
    action, outcome = item["action"], item["outcome"]
    if action == "successor":
        verb = "started" if outcome == "started" else "would start" if outcome == "planned" else "could not start"
        effect = f"{verb} {item.get('next_title') or 'successor'}"
        if item.get("next_page"):
            effect += f" {item['next_page']}"
        effect += f" on {item['next_agent']} ({item['pick']})" if item.get("next_agent") else ""
    elif action == "wake":
        effect = {"woken": "woke", "planned": "would wake", "error": "could not wake"}[outcome]
    else:
        effect = "left alone" if outcome == "unchanged" else "waiting"
    family, band = item.get("family"), item.get("band")
    meter = f"{family} {band or 'band unknown'}" if family else "family unknown"
    warning = f" · {item['warning']}" if "warning" in item else ""
    error = f" · {item['error']}" if "error" in item else ""
    return " ".join(f"{item['title']}: {effect} · {meter} · {item['reason']}{warning}{error}".split())


# @beacon[
#   id=oc-standing@main,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=oc.sh standing ensure: takes one posture reading and the inbox and allocator statuses; leaves healthy or stood-down sessions alone, wakes overdue survivors or starts a ladder-picked successor on a new page with the old launch prompt. Reboot readiness waits for OpenCode, the Claude host and a Workflowy tab. Dry run reads only; text is one line per role or JSON.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh standing", description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    repair = verbs.add_parser("ensure", help="wake surviving standing sessions or start successors")
    repair.add_argument("--dry-run", action="store_true", help="show the same plan without writing or sending")
    repair.add_argument("--json", action="store_true", help="emit the plan and outcomes as JSON")
    repair.add_argument("--wait-ready", action="store_true", help="at boot, give the services and Workflowy tab time")
    args = parser.parse_args(argv)
    pending = wait_ready() if args.wait_ready else None
    if pending:
        items = [{"role": role, "title": title, "action": "wait", "outcome": "pending",
                  "reason": f"{pending}; run oc.sh standing ensure when ready"} for role, title in NAMES.items()]
    else:
        items = ensure(args.dry_run)
    if args.json:
        print(json.dumps({"dry_run": args.dry_run, "agents": items}, ensure_ascii=False, indent=2))
    else:
        for item in items:
            print(line(item))
    return 2 if any("error" in item for item in items) else 0


if __name__ == "__main__":
    sys.exit(main())
