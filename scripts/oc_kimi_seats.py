"""Kimi Code launch admission: active seats plus idle Conductors of running programs.

Native model identity, foreground status and own background shells come from the
boom's readers. Only idle Conductors need Workflowy: their non-stopped LIVE
registry row, the current card/quick state and the seal state. Retained idle
workers, helpers and parked bases are not open seats; resuming one is gated.
Unknown evidence warns and admits. There is no override of a known full count.
"""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import time
from session_kinds import has_trait

PROVIDER = "kimi-code-plan-global"
LIMIT_EXIT = 10
READ_SECONDS = 20
LOCK_PATH = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / \
    "opencode-companion/kimi-seats.lock"


class SeatLimit(SystemExit):
    """A known full Kimi account, distinct from an ordinary failed worker start."""

    def __init__(self):
        super().__init__(LIMIT_EXIT)


def model_ref(model) -> str:
    if isinstance(model, dict):
        provider, name = model.get("providerID"), model.get("id")
        return f"{provider}/{name}" if provider and name else ""
    return model.split("#", 1)[0] if isinstance(model, str) and "/" in model else ""


def is_kimi(model) -> bool:
    return model_ref(model).split("/", 1)[0] == PROVIDER


def concurrency_limit() -> int:
    """The same capability the subscription snapshot publishes; no quota or credential read."""
    try:
        import oc_usage_kimi  # noqa: F401 — registers the provider's public capabilities
        from oc_usage_api import PROVIDERS
        value = PROVIDERS["kimi"]["capabilities"]["concurrency_limit"]
        return value if type(value) is int and value > 0 else 4
    except (ImportError, KeyError, TypeError):
        return 4


# @beacon[
#   id=oc-kimi-seats@conductor,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Classify Kimi Conductor holders without promoting registered or legacy forks through an inherited agent; preserve the existing worker exclusions and unlabelled title fallback. No admission policy or cap changes.,
# ]
def conductor(session: dict) -> bool:
    """Existing holder classification, excluding registered and legacy forks before inherited-agent fallback."""
    from oc_running import CONDUCTOR_RE, metadata
    md = metadata(session)
    if md.get("kind") in ("seat", "worker", "helper", "warm", "fork") or has_trait(md.get("kind"), "is_fork"):
        return False  # a fork can inherit the native Conductor agent, not its role
    return (md.get("kind") == "conductor" or
            (not session.get("parentID") and
             (session.get("agent") == "conductor" or
              (not md.get("kind") and bool(CONDUCTOR_RE.match(session.get("title") or ""))))))


def role(session: dict) -> str:
    from oc_running import metadata
    md = metadata(session)
    if conductor(session):
        number = md.get("conductor_n")
        try:
            return f"Conductor -{int(number):03d}" if number else "Conductor"
        except (TypeError, ValueError):
            return "Conductor"
    if md.get("kind") == "helper":
        return "helper"
    if md.get("kind") == "warm":
        return "parked base"
    if md.get("seat_role") == "lead" or md.get("role") == "lead":
        return "lead seat"
    return "quick worker" if md.get("quick") else "worker"


# @beacon[
#   id=oc-kimi-seats@count_open,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Deduplicate exact native Kimi Code identities: active or pending input and own background waits count everywhere; idle Conductors count only on non-stopped live registry rows of unsealed nonterminal programs. Idle workers helpers and bases do not count; missing evidence makes the count unknown.,
# ]
def count_open(sessions: list[dict], status: dict, programs: dict, *, exclude=(), notes=()) -> dict:
    """Pure snapshot projection. programs maps a handle to the reader's {rows, running, name, error} facts."""
    from oc_binding import row_session_id
    from engine.meta.rules import RunningOwners
    by_id = {s["id"]: s for s in sessions}
    owners = RunningOwners(list(by_id.values()))
    excluded, problems, seats = set(exclude), list(notes), {}
    for sid, session in by_id.items():
        if sid in excluded:
            continue
        owner = owners.owner(sid)
        program = owner.identity if owner.kind == "program" else None
        facts = programs.get(program) or {}
        binding = next((r for r in facts.get("rows", []) if row_session_id(r) == sid), None)
        native = model_ref(session.get("model"))
        # Native settings win over launch-time metadata or a registry's older model.
        ref = native or model_ref((binding or {}).get("execution", {}).get("model"))
        active = status.get(sid) not in (None, "", "idle")
        if not ref:
            if active or conductor(session):
                problems.append(f"model unreadable for {sid}")
            continue
        if not is_kimi(ref):
            continue
        reason = status[sid] if active else None
        if not active and conductor(session):
            if not program or facts.get("error"):
                problems.append(f"program state unreadable for {sid}")
                continue
            if facts.get("running") is None:
                problems.append(f"program state unknown for {program}")
                continue
            if facts["running"] and binding and str(binding.get("state") or "").lower() not in (
                    "stopped", "done", "halted"):
                reason = "idle Conductor on a live registry row"
        if reason:
            seats[sid] = {"id": sid, "program": program, "name": facts.get("name") or program or "no program",
                          "role": role(session), "reason": reason}
    ordered = sorted(seats.values(), key=lambda s: (s["program"] or "", s["role"], s["id"]))
    problems = list(dict.fromkeys(problems))
    return {"known": not problems, "count": None if problems else len(ordered), "seats": ordered, "notes": problems}


async def _programs(handles) -> dict:
    from oc_common import WorkflowyHTTP
    from oc_seal_status import card_verdict, parse_root, read_root, sealed_now
    from program_cards import ProgramCards, core_of
    cards, facts = ProgramCards(), {}
    if not handles:
        return facts
    async with WorkflowyHTTP() as wf:
        for handle in sorted(handles):
            root = await read_root(wf, handle)
            if root["error"]:
                facts[handle] = {"error": root["detail"]}
                continue
            parsed = parse_root(root["note"])
            core = core_of(handle)
            card = cards.load(core)
            if card is None and (cards.folder / f"{core}.json").exists():
                facts[handle] = {"error": "program card unreadable"}
                continue
            sealed, _ = await sealed_now(core, root["note"], wf.read_note)
            if sealed == "unknown" or not parsed["program"]:
                running = None
            else:
                state = str((parsed["quick_state"] or {}).get("state") or "").lower()
                running = not (root["archived"] or sealed == "sealed" or card_verdict(card) or
                               state in ("done", "halted"))
            facts[handle] = {"name": (card or {}).get("title") or handle, "rows": parsed["rows"],
                             "running": running}
    return facts


async def _read_count() -> dict:
    from oc_client import oc_get, oc_list, oc_running_shells, oc_status
    from engine.meta.rules import RunningOwners
    from oc_view_now import db_sessions
    sessions = db_sessions("1", ())
    if sessions is None:
        sessions = oc_list("/api/session", timeout=10, deadline=time.monotonic() + READ_SECONDS)
    # oc_status has its own diagnostic; the admission prints ONE unknown line instead.
    with contextlib.redirect_stdout(io.StringIO()):
        ok, status = oc_status()
    if not ok:
        raise RuntimeError("OpenCode status unavailable")
    for sid in oc_running_shells():
        status.setdefault(sid, "bg-wait")
    by_id = {s["id"]: s for s in sessions}
    for sid in status.keys() - by_id.keys():
        by_id[sid] = oc_get(f"/api/session/{sid}", timeout=5)
    sessions = list(by_id.values())
    owners = RunningOwners(sessions)
    handles = set()
    for session in sessions:
        ref = model_ref(session.get("model"))
        if ref and not is_kimi(ref):
            continue
        sid = session["id"]
        # An accepted input awaiting its first step is open too. This closes the
        # count/create/send race without persistent seat reservations or a TTL.
        if is_kimi(ref) and sid not in status:
            pending = oc_get(f"/api/session/{sid}/inbox", timeout=5)
            if not isinstance(pending, list):
                raise RuntimeError("OpenCode pending input unreadable")
            # Synthetic shell notices can remain held for an explicitly idle
            # session; only accepted USER work closes the launch/send seam.
            if any(item.get("type") == "user" for item in pending):
                status[sid] = "pending input"
        if conductor(session) and sid not in status:
            owner = owners.owner(sid)
            if owner.kind == "program":
                handles.add(owner.identity)
    programs = await _programs(handles)
    return count_open(sessions, status, programs)


def read_count() -> dict:
    """One bounded observation, usable from synchronous seats and an async Conductor launcher."""
    from oc_common import run_bounded
    try:
        return run_bounded(_read_count, READ_SECONDS)
    except Exception as error:  # noqa: BLE001 — unknown always admits, including a missing daemon
        return {"known": False, "count": None, "seats": [], "notes": [type(error).__name__]}


def fallback(agent=None, variant=None) -> str:
    level = variant if variant in ("low", "medium", "high", "xhigh", "max") else (
        "high" if str(agent or "").endswith("-high") else "max")
    quick = "quick-" if str(agent or "").startswith("quick-") else ""
    return f"{quick}sol61-{level} (--model openai/gpt-6.1-sol --variant {level})"


def require_room(model, *, agent=None, variant=None, exclude=(), dry_run=False, snapshot=None) -> None:
    """The read-only preflight; each actual start also holds launch_gate through create/send."""
    if not is_kimi(model):
        return
    report = read_count() if snapshot is None else snapshot
    if not report["known"]:
        print("⚠️ Kimi Code open count unknown; launch proceeds.", flush=True)
        return
    excluded = set(exclude)
    seats = [seat for seat in report["seats"] if seat["id"] not in excluded]
    limit = concurrency_limit()
    if len(seats) < limit:
        return
    listed = "; ".join(f"{s['program'] or 'no program'} · {s['role']} · {s['id']}" for s in seats)
    print(f"❌ Kimi Code launch refused: {len(seats)} open seats, limit {limit}"
          + f" · {listed}. Use {fallback(agent, variant)} instead. "
          + ("A real launch would refuse; dry run only." if dry_run else "Nothing started."), flush=True)
    if not dry_run:
        raise SeatLimit()


# @beacon[
#   id=oc-kimi-seats@launch_gate,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Serialize Kimi Code count and start through the existing create/send owners; refuse known full accounts with exit 10 and the same-level Sol fallback, excluding a replaced predecessor. Unknown count or lock evidence warns once and admits; non-Kimi launches do no I/O.,
# ]
@contextlib.contextmanager
def launch_gate(model, **options):
    """Hold only a Kimi launch's admission through its create/send (the caller owns those effects)."""
    if not is_kimi(model):
        yield
        return
    fd = None
    try:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        if fd is not None:
            os.close(fd)
        fd = None
        print("⚠️ Kimi Code open count unknown; launch proceeds.", flush=True)
    try:
        if fd is not None:
            require_room(model, **options)
        yield
    finally:
        if fd is not None:
            os.close(fd)


if __name__ == "__main__":
    report = read_count()
    report["limit"] = concurrency_limit()
    print(json.dumps(report, ensure_ascii=False))
