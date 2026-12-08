#!/usr/bin/env python3
"""oc.sh neon_close — a native Neon process census and a by-hand idle-close stop-gap.

Design rev 2.1 [ap:E7O4O0] §9 proposal 2 (with §4.2 and §4.6): until automatic Neon closing exists, an operator
closes the settled seats of finished work by hand with the existing idle-guarded close (`oc_agy.close`). A close ends
the generation's processes, deletes nothing and leaves the conversation resumable; its residual risk (ticket
[ap:HN2K34]: work the runtime starts during the close) is accepted for a finished seat. Nothing here runs on a timer,
and it is not the fix: the collector of design §4.2 is.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh neon_close           # dry run
    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh neon_close --apply   # close them
    bash …/oc.sh neon_close --apply --max 20                                                             # a first batch
    bash …/oc.sh neon_close --open --json                    # distinct live sessions plus agy process detail; never closes

Host-light by construction:
  * Candidates come from the host's stored, paged `changes` feed: stored cards, no transcript read, no reconciliation,
    no write, a page at a time. Never `oc_agy.records()` or an unfiltered `list`, which runs `state` for every stored
    execution on the host's one loop and answered with replies up to ~14 MB (design §6.1). The end of a candidate's
    last turn is one keyed stored read (`receipt`: its ACP response time, which ends the episode, §2.2).
  * Owner and waiter facts are local, read-only: the seal ledger and the 📇 program cards; the engine store's live
    Switchboard watches, commitments, Dan's wait marks and busy sessions (`Store.reader`); process command lines.
  * Closes go one at a time, by exact id and generation, `only_if_idle`, 2 s apart, each after a fresh look at that
    one session. Host `health` is read before, after the census, after every ten closes and at the end; the run stops
    when `load.loop_lag_ms_max_60s` passes 2 s (or health cannot be read), and on a timed-out or uncertain close.

Eligible (Desk-355's limits, DR-20261207-002 [ap:LSZJ7J]; anything in doubt is skipped with its reason):
  * a job (quick worker, helper, dispatched seat, fork) or Conductor session whose program is done (its card's current
    Result) or sealed (the seal ledger): no live owner. A session of a running, halted or unknown program, or with no
    program, is held;
  * no live waiter: no live Switchboard watch on it, no live watch or commitment on its socket, no Dan's wait mark on
    its program, no busy session on its socket, no process command line naming it or its socket, and for a Conductor
    no armed wait of its own;
  * settled now: phase done, native state ready, socket not occupied (turn, inputs, tasks and wake positively empty),
    and its last turn's response recorded at least 15 minutes ago (the design's job grace).
Never a Manager, a standing seat, a parked base, or a session with no lifetime class or kind stamped. Sessions the
host does not own (legacy pipe transport, uncertain ownership) are listed apart: `oc_agy.close` refuses them by design.
A plain `oc_seat.sh wait` run in a background shell is stored nowhere; only its process command line can show it.

Close dry runs and apply runs write one JSONL log under ~/.local/state/opencode-companion/neon-close/.
The read-only --open census writes no log and does not enter the close path.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_agy  # noqa: E402
import oc_backend  # noqa: E402
from oc_common import cap_line, cap_list  # noqa: E402

GRACE_MINUTES = 15.0      # the last turn ended at least this long ago (the design's job grace, §4.2)
GAP_SECONDS = 2.0         # between closes
LAG_STOP_MS = 2000.0      # stop when the host's loop lag passes 2 s
HEALTH_EVERY = 10         # closes between health reads: the first falls at the end of the first batch of ten
PAGE_SIZE = 10            # stored cards per `changes` page
PAGE_PAUSE = 0.3          # seconds between census pages and between receipt reads (x 1/3)
MAX_PAGES = 5000          # a runaway-cursor guard, far above any real store
STATE_DIR = (Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
             / "opencode-companion" / "neon-close")
CONDUCTOR_LAUNCHERS = ("oc_seat.fork_self_conductor", "oc_seat.fork_return_conductor")  # engine.meta.vocab's
NEVER = {"manager": "a Manager: never closed here",
         "standing": "a standing seat: held by its tenure",
         "base": "a parked warm base: held by its claim",
         "unknown": "no lifetime class or kind stamped: held (design §3.1)"}
PENDING = object()        # classify: the last turn's end is not read yet


class Stop(Exception):
    """A reason to end the run now (host lag, an unreadable health, a timed-out or uncertain close)."""


def utc(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def short(eid: str) -> str:
    return str(eid)[:12]


def core_of(value) -> str | None:
    """`ABC123` from `[ap:ABC123]` or a bare core; None otherwise."""
    if isinstance(value, str):
        match = re.fullmatch(r"\s*(?:\[ap:)?([A-Za-z0-9]{6})\]?\s*", value)
        if match:
            return match.group(1).upper()
    return None


# ------------------------------------------------------------------------------------------------ stored facts

def lifetime(card: dict) -> str:
    """The session's lifetime class from typed launch facts only (role, labels), the protective class first:
    manager · conductor · standing · base · job · unknown. Mirrors engine.meta.vocab.lifetime_class's derivation."""
    labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
    stamped, kind, standing = labels.get("lifetime_class"), labels.get("kind"), labels.get("standing_role")
    if card.get("role") == "Manager" or stamped == "manager":
        return "manager"
    if (stamped == "conductor" or kind == "conductor" or standing == "conductor"
            or labels.get("launcher") in CONDUCTOR_LAUNCHERS):
        return "conductor"
    if stamped == "standing" or standing:
        return "standing"
    if stamped == "base" or kind == "warm":
        return "base"
    if stamped == "job" or kind in ("seat", "helper", "fork"):
        return "job"
    return "unknown"


def program_core(card: dict) -> str | None:
    """The session's program core from its record or a Conductor's `program_core` label; None for none."""
    labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
    for value in (card.get("program"), labels.get("program"), labels.get("program_core")):
        if core := core_of(value):
            return core
    return None


def program_states(cores) -> tuple[dict, list[str]]:
    """{core: sealed · done · halted · running · no card · unknown} from local files only (the seal ledger and the
    📇 cards), with the problems met. An unreadable source makes its programs `unknown`, never done."""
    states, problems = {}, []
    try:
        import oc_seal_ledger
        sealed = set(oc_seal_ledger.read())
    except Exception as error:   # noqa: BLE001 - any failure means "not known sealed"
        sealed, problems = None, [f"seal ledger unreadable ({type(error).__name__}: {error})"]
    try:
        from program_cards import ProgramCards
        from engine.meta import rules
        cards = ProgramCards()
    except Exception as error:   # noqa: BLE001
        cards, problems = None, problems + [f"program cards unreadable ({type(error).__name__}: {error})"]
    for core in sorted(set(cores)):
        if sealed is not None and core in sealed:
            states[core] = "sealed"
            continue
        if cards is None:
            states[core] = "unknown"
            continue
        try:
            card = cards.load(core)
        except Exception:   # noqa: BLE001
            states[core] = "unknown"
            continue
        if card is None:
            states[core] = "no card"
            continue
        states[core] = rules.result_now(rules.card_records(card)) or "running"
        if sealed is None and states[core] != "done":
            states[core] = "unknown"
    return states, problems


def stored_waiters(path=None) -> tuple[dict | None, str | None]:
    """Who still waits on or works beside a session, from the engine store read-only (`Store.reader`):
    {targets: {session: owner}, sockets: {core: what}, conductor_waits: {program core}, dan_waits: {program core},
    busy: {socket core: [session ids]}}, or (None, why) when the store cannot be read (then nothing is eligible)."""
    try:
        from engine.store import Store
        store = Store.reader(path)
    except Exception as error:   # noqa: BLE001
        return None, f"engine store unreadable ({type(error).__name__}: {error})"
    facts = {"targets": {}, "sockets": {}, "conductor_waits": set(), "dan_waits": set(), "busy": {}}
    try:
        for row in store.read("SELECT target, socket, program, owner FROM sb_watches WHERE state <> 'closed'"):
            if row["target"]:
                facts["targets"].setdefault(row["target"], row["owner"])
            if core := core_of(row["socket"]):
                facts["sockets"].setdefault(core, f"a live {row['owner']} watch")
            if str(row["owner"] or "").startswith("conductor:") and (core := core_of(row["owner"][10:])):
                facts["conductor_waits"].add(core)
        for row in store.read("SELECT socket FROM sb_commitments WHERE state IN ('armed','held','suspended')"):
            if core := core_of(row["socket"]):
                facts["sockets"].setdefault(core, "a live Switchboard commitment")
        for row in store.read("SELECT program FROM seats_waits WHERE cleared_at IS NULL"):
            if core := core_of(row["program"]):
                facts["dan_waits"].add(core)
        for row in store.read("SELECT id, socket FROM meta_sessions WHERE busy=1 AND socket IS NOT NULL"):
            if core := core_of(row["socket"]):
                facts["busy"].setdefault(core, []).append(row["id"])
    except Exception as error:   # noqa: BLE001 - a missing table or a locked file: not known, so nothing is eligible
        return None, f"engine store unreadable ({type(error).__name__}: {error})"
    finally:
        store.close()
    return facts, None


# @beacon[
#   id=oc-neon-close@process_rows,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=Read the machine's process argv once for both the by-hand close's waiter lines and the login button's exact agy executable count. Ignore vanished processes and empty kernel or zombie command lines; an unreadable process table is an error, never a zero.,
# ]
def process_rows(proc: Path = Path("/proc")) -> list[dict]:
    """One process-table reading; argv[0], not a loose command-line match, identifies a Neon process."""
    rows = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue
        argv = [part.decode("utf-8", "replace") for part in raw.rstrip(b"\0").split(b"\0")]
        if argv[0]:
            rows.append({"pid": int(entry.name), "argv": argv})
    return sorted(rows, key=lambda row: row["pid"])


def process_lines(proc: Path = Path("/proc")) -> list[str]:
    """The shared process reading filtered to companion waiter command lines, never this process."""
    lines = []
    for row in process_rows(proc):
        if row["pid"] == os.getpid():
            continue
        text = " ".join(row["argv"])
        if ("oc_" in text or "oc.sh" in text) and "oc_neon_close" not in text and "neon_close" not in text:
            lines.append(text)
    return lines


def session_name(card: dict, programs) -> tuple[str | None, str]:
    """A program handle and phrase, else an explicitly known standing role, else quick session."""
    if core := program_core(card):
        program = f"[ap:{core}]"
        try:
            saved = programs.load(core) if programs is not None else None
        except (OSError, ValueError):
            saved = None
        return program, (saved or {}).get("title") or card.get("program_title") or "program title unavailable"
    labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
    roles = {"inbox": "inbox", "desk": "Desk", "allocator": "allocator", "engine": "engine",
             "wallclock_optimizer": "wall-clock once-over", "wall_clock_optimizer": "wall-clock once-over",
             "wallclock_once_over": "wall-clock once-over", "optimizer": "optimizer"}
    for value in (labels.get("standing_role"), labels.get("session_role"), labels.get("seat_role"),
                  labels.get("memory_role"), labels.get("kind"), card.get("role")):
        key = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
        if key in roles:
            return None, roles[key]
    # These are the launcher's typed rows, not a guess from a title or socket note.
    for row, label in (("MGR_TOOL.inbox", "inbox"), ("MGR_TOOL.allocator", "allocator"),
                       ("ANALYST.wallclock", "wall-clock once-over")):
        if labels.get("row") == row:
            return None, label
    return None, "quick session"


# @beacon[
#   id=oc-neon-close@open_sessions,
#   slice_labels=opc-neon-host,opc-pane,
#   kind=ast,
#   comment=Count every exact live agy executable independently of host records; sessionCount groups readable execution ids and counts each unidentified process separately, while count remains the native process figure for sign-in and quiescence. Optional keyed host names never decide either count; no history walk close launch cache or login access and unreadable process evidence never becomes zero.,
# ]
def open_sessions(*, proc: Path = Path("/proc"), connect=None, programs=None, clock=time.time,
                  with_names: bool = True) -> dict:
    """Count native processes and distinct session identities; every unidentified process is one session."""
    try:
        live = [row for row in process_rows(proc)
                if row["argv"][0] == "agy" or row["argv"][0].endswith("/agy")]
    except OSError as error:
        return {"schemaVersion": 1, "ok": False, "error": f"Neon process count unavailable ({type(error).__name__})"}
    result = {"schemaVersion": 1, "ok": True, "count": len(live), "readAt": int(clock() * 1000), "sessions": []}
    host, host_error, names = None, None, {}
    for row in live:
        eid = None
        try:
            # Whitelist one public identity. Never return the environment, private binding, or argv.
            for item in (proc / str(row["pid"]) / "environ").read_bytes().split(b"\0"):
                if item.startswith(b"AGY_CONTEXT_EXECUTION_ID="):
                    value = item.split(b"=", 1)[1].decode("ascii", "replace")
                    if re.fullmatch(r"agy-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
                        eid = value
                    break
        except OSError:
            pass  # The process is counted even when its naming metadata cannot be read.
        entry = {"pid": row["pid"], "execution_id": eid, "program": None,
                 "label": "quick session", "onHostList": False if eid is None else None}
        if eid and with_names:
            if host is None and host_error is None:
                try:
                    host = (connect or oc_agy.connect)(wait=False)
                except Exception as error:  # Naming is optional; a completed process count must survive it.
                    host_error = f"Host names unavailable ({type(error).__name__})"
            if host is not None:
                try:
                    if eid not in names:
                        names[eid] = fresh_card(host, eid)
                    card = names[eid]
                    entry["onHostList"] = card is not None
                    if card is not None:
                        core = program_core(card)
                        if core:
                            entry["program"], entry["label"] = f"[ap:{core}]", "program title unavailable"
                        if programs is None and core:
                            from program_cards import ProgramCards
                            programs = ProgramCards()
                        entry["program"], entry["label"] = session_name(card, programs)
                except Exception as error:  # The host/store can fail to name a process without hiding it.
                    entry["namingError"] = f"Session name unavailable ({type(error).__name__})"
        if host_error and eid:
            entry["namingError"] = host_error
        result["sessions"].append(entry)
    result["sessionCount"] = len({row["execution_id"] or row["pid"] for row in result["sessions"]})
    return result


def local_facts() -> dict:
    """The waiter facts that change between closes, read again before each one."""
    waiters, problem = stored_waiters()
    try:
        processes = process_lines()
    except OSError as error:
        processes, problem = None, problem or f"process table unreadable ({error})"
    return {"waiters": waiters, "processes": processes, "problem": problem}


# @beacon[
#   id=oc-neon-close@classify,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=The by-hand stop-gap's close rule over one stored Neon card (Desk-355 limits): never a Manager, a standing seat, a base or an unstamped class; only a job or Conductor of a done or sealed program (no live owner); no live waiter (a Switchboard watch on it, a watch or commitment on its socket, Dan's wait mark, a busy session on its socket, a process naming it, a Conductor's own armed waits); settled now (phase done, state ready, socket not occupied) and its last turn's response at least 15 min old. Owners the host does not hold are listed apart; anything in doubt is skipped with its reason.,
# ]
def classify(card: dict, *, now: float, programs: dict, facts: dict, pipe_ids=(), ended_at=PENDING,
             grace_minutes: float = GRACE_MINUTES) -> dict:
    """One row of the table: verdict close · skip · gone · unattached, or `pending` while only the last turn's end
    (`ended_at`, its receipt's response time) is still to read."""
    eid = card.get("execution_id") or card.get("id")
    core, socket = program_core(card), core_of(card.get("socket"))
    last_input = card.get("last_input_at")
    row = {"execution_id": eid, "generation": card.get("generation"), "class": lifetime(card),
           "program": f"[ap:{core}]" if core else None, "program_state": programs.get(core) if core else None,
           "socket": f"[ap:{socket}]" if socket else None, "phase": card.get("phase"), "owner": card.get("owner"),
           "agent": card.get("agent"), "last_input_uuid": card.get("last_input_uuid"),
           "input_hours": round((now - last_input) / 3600, 1) if type(last_input) in (int, float) else None,
           "ended_hours": (round((now - ended_at) / 3600, 2) if type(ended_at) in (int, float) else None)}

    def verdict(kind, reason):
        return {**row, "verdict": kind, "reason": reason}

    if row["owner"] == "gone":
        return verdict("gone", "already closed")
    if row["owner"] != "owned":
        what = "legacy pipe transport" if eid in pipe_ids else f"owner {row['owner']}"
        return verdict("unattached", f"{what}: not attached to this host, so oc_agy.close refuses it "
                                     "(it never replaces an unknown owner)")
    klass, state = row["class"], row["program_state"]
    if klass in NEVER:
        return verdict("skip", NEVER[klass])
    # no live owner: only a done or sealed program's sessions
    if core is None:
        return verdict("skip", "no program recorded: its owner cannot be established")
    if state not in ("done", "sealed"):
        who = "a Conductor of a program" if klass == "conductor" else "its program"
        return verdict("skip", f"{who} is {state or 'unknown'}, not done or sealed: a live owner")
    # settled now
    if row["phase"] != "done":
        return verdict("skip", f"phase {row['phase']}, not done")
    if card.get("state") != "ready":
        return verdict("skip", f"native state {card.get('state')}, not ready")
    if card.get("occupied") is not False:
        return verdict("skip", "turn, inputs, tasks or wake not positively empty (socket occupied)")
    # no live waiter
    waiters, processes = facts.get("waiters"), facts.get("processes")
    if waiters is None or processes is None:
        return verdict("skip", f"waiter facts unknown ({facts.get('problem') or 'unread'}): not closed")
    if eid in waiters["targets"]:
        return verdict("skip", f"a live {waiters['targets'][eid]} watch waits on it")
    if socket and socket in waiters["sockets"]:
        return verdict("skip", f"{waiters['sockets'][socket]} on its socket")
    if socket and [s for s in waiters["busy"].get(socket, ()) if s != eid]:
        return verdict("skip", f"another session is busy on its socket ({short(waiters['busy'][socket][0])})")
    if core in waiters["dan_waits"]:
        return verdict("skip", "Dan's wait mark stands on its program")
    if klass == "conductor" and core in waiters["conductor_waits"]:
        return verdict("skip", "a Conductor with armed waits of its own")
    names = [n for n in (eid, str(eid)[4:], f"[ap:{socket}]" if socket else None) if n]
    if any(n in line for line in processes for n in names):
        return verdict("skip", "a running process names it or its socket (a wait or a steer)")
    # its last turn ended long enough ago
    if ended_at is PENDING:
        return verdict("pending", "its last turn's end is still to read")
    if ended_at is None:
        return verdict("skip", "no recorded response to its last input")
    if now - ended_at < grace_minutes * 60:
        return verdict("skip", f"its last turn ended {round((now - ended_at) / 60, 1)} min ago "
                               f"(< {grace_minutes:g} min job grace)")
    return verdict("close", f"program {state}; last turn ended {row['ended_hours']} h ago")


# ------------------------------------------------------------------------------------------------ host calls

def health(host) -> tuple[float | None, dict]:
    """(loop_lag_ms_max_60s or None, the health answer); any failure reads as None."""
    try:
        answer = host.call("health")
    except (oc_backend.SeatError, OSError):
        return None, {}
    lag = ((answer or {}).get("load") or {}).get("loop_lag_ms_max_60s") if isinstance(answer, dict) else None
    return (float(lag) if type(lag) in (int, float) else None), (answer if isinstance(answer, dict) else {})


def check_lag(host, log, when: str, lag_stop_ms: float) -> float:
    lag, _ = health(host)
    if log is not None:
        log.write("health", when=when, loop_lag_ms_max_60s=lag)
    if lag is None:
        raise Stop(f"host health unreadable ({when}): stopping")
    if lag > lag_stop_ms:
        raise Stop(f"host loop lag {lag:.0f} ms > {lag_stop_ms:.0f} ms ({when}): stopping")
    return lag


# @beacon[
#   id=oc-neon-close@census,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=Walk every host execution through stored paged changes including programless standing and unknown-owner records; keep each newest card without transcript reads reconciliation writes or program filters. Optional log None supports the read-only machine-wide quiesce report; never use the unfiltered list or oc_agy.records.,
# ]
def census(host, log, *, page_size: int = PAGE_SIZE, pause: float = PAGE_PAUSE, sleep=time.sleep,
           lag_stop_ms: float = LAG_STOP_MS) -> dict:
    """{execution_id: newest stored card} from paged `changes`; health is checked every ten pages."""
    cards, since, pages = {}, 0, 0
    while True:
        page = oc_agy.call(host, "changes", since=since, limit=page_size)
        if not isinstance(page, dict) or not isinstance(page.get("rows"), list) or type(page.get("version")) is not int:
            raise Stop("the host's changes page is malformed: stopping before any close")
        for card in page["rows"]:
            if isinstance(card, dict) and card.get("execution_id"):
                cards[card["execution_id"]] = card
        pages += 1
        if not page.get("has_more"):
            break
        if page["version"] <= since or pages >= MAX_PAGES:
            raise Stop("the changes cursor does not advance: stopping before any close")
        since = page["version"]
        if pages % 10 == 0:
            check_lag(host, log, f"census page {pages}", lag_stop_ms)
        sleep(pause)
    if log is not None:
        log.write("census", pages=pages, executions=len(cards))
    return cards


# @beacon[
#   id=oc-neon-close@quiescence,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=Report an all-machine Neon quiet snapshot from every stored host execution and the independent exact agy process counter. Programless standing and unknown-owner records count; detached or unlabelled processes count even when the host has no record. Quiet requires both complete counts to be zero; unreadable evidence never becomes zero. No close signal resume login access or state-file write.,
# ]
def quiescence(*, cards=None, processes=None, host=None, proc: Path = Path("/proc"), clock=time.time) -> dict:
    """Combine existing readers without turning close eligibility or program ownership into quietness."""
    errors = []
    if processes is None:
        processes = open_sessions(proc=proc, clock=clock, with_names=False)
    native = processes.get("count") if processes.get("ok") is True else None
    if type(native) is not int or native < 0:
        native = None
        errors.append(processes.get("error") or "Native process count unavailable")
    if cards is None:
        try:
            host = host or oc_agy.connect(wait=False)
            cards = census(host, None)
        except (Stop, oc_backend.SeatError, OSError, ValueError) as error:
            errors.append(f"Host census unavailable ({type(error).__name__}: {error})")
    live = None if cards is None else [
        card for card in cards.values() if card.get("owner") != "gone" or card.get("occupied") is True]
    host_open = len(live) if live is not None else None
    complete = native is not None and host_open is not None
    quiet = (native == 0 and host_open == 0) if complete else (
        False if (native or 0) > 0 or (host_open or 0) > 0 else None)
    return {
        "schemaVersion": 1, "ok": complete, "quiet": quiet, "readAt": int(clock() * 1000),
        "hostOpen": host_open, "nativeProcesses": native,
        "programless": sum(program_core(card) is None for card in live) if live is not None else None,
        "standing": sum(lifetime(card) == "standing" for card in live) if live is not None else None,
        "hostSessions": [{"execution_id": card.get("execution_id"), "class": lifetime(card),
                          "program": program_core(card), "agent": card.get("agent"),
                          "owner": card.get("owner"), "state": card.get("state"), "phase": card.get("phase"),
                          "socket": card.get("socket"), "last_input_uuid": card.get("last_input_uuid")}
                         for card in live or []],
        "processes": processes.get("sessions") or [], "errors": errors,
    }


def turn_ended(host, card: dict) -> float | None:
    """When the last input's ACP response arrived (one keyed stored read of its receipt); None when not recorded."""
    uuid = card.get("last_input_uuid")
    if not uuid:
        return None
    receipt = oc_agy.call(host, "receipt", execution_id=card["execution_id"], message_uuid=uuid)
    if not isinstance(receipt, dict) or not receipt.get("responded"):
        return None
    at = receipt.get("response_at")
    return float(at) if type(at) in (int, float) else None


def fresh_card(host, eid: str) -> dict | None:
    """One session's stored card again, by exact id (indexed select; no transcript read)."""
    rows = oc_agy.select(host, "execution_id", eid)
    return rows[0] if len(rows) == 1 else None


def judge(host, cards, log, *, now, programs, facts, pipe_ids, grace_minutes, lag_stop_ms, sleep=time.sleep):
    """Every card's row; a row that only waits on its last turn's end gets its receipt read (paced)."""
    rows, reads = [], 0
    for card in cards:
        row = classify(card, now=now, programs=programs, facts=facts, pipe_ids=pipe_ids, grace_minutes=grace_minutes)
        if row["verdict"] == "pending":
            if reads and reads % 25 == 0:
                check_lag(host, log, f"after {reads} receipt reads", lag_stop_ms)
            reads += 1
            try:
                ended = turn_ended(host, card)
            except oc_backend.SeatError:
                ended = None
            row = classify(card, now=now, programs=programs, facts=facts, pipe_ids=pipe_ids, ended_at=ended,
                           grace_minutes=grace_minutes)
            sleep(PAGE_PAUSE / 3)
        rows.append(row)
    return rows


def close_all(host, rows: list[dict], log, *, programs: dict, pipe_ids, now=time.time, sleep=time.sleep,
              gap: float = GAP_SECONDS, lag_stop_ms: float = LAG_STOP_MS, grace_minutes: float = GRACE_MINUTES,
              facts=local_facts) -> tuple[list[dict], str | None]:
    """Close each row in turn by exact id and generation, only_if_idle, after a fresh look at its card, its last
    turn's end and the waiter facts; returns (outcomes, stop reason or None)."""
    outcomes, failures = [], 0
    try:
        for n, row in enumerate(rows):
            if n and n % HEALTH_EVERY == 0:
                check_lag(host, log, f"after {n} closes", lag_stop_ms)
            eid, generation = row["execution_id"], row["generation"]
            outcome = {"execution_id": eid, "generation": generation, "class": row["class"], "rule": row["reason"]}
            try:
                card = fresh_card(host, eid)
                again = None if card is None else classify(
                    card, now=now(), programs=programs, facts=facts(), pipe_ids=pipe_ids,
                    ended_at=turn_ended(host, card), grace_minutes=grace_minutes)
                if again is None or again["verdict"] != "close" or card.get("generation") != generation:
                    why = ("no stored card" if again is None else
                           "a new generation" if card.get("generation") != generation else again["reason"])
                    outcome.update(outcome="skipped", detail=f"changed since the census: {why}")
                else:
                    answer = oc_agy.close(host, eid, generation=generation, only_if_idle=True)
                    answer = answer if isinstance(answer, dict) else {}
                    if answer.get("timed_out"):
                        outcome.update(outcome="timed_out", detail="the close timed out; the record reads closing")
                    elif answer.get("closed") is True:
                        outcome.update(outcome="closed", detail="frontend absent and owner lock free")
                    else:
                        outcome.update(outcome="not_closed", detail=f"owner {answer.get('owner')}, closed false")
            except oc_backend.SeatError as error:
                text = str(error).splitlines()[0][:300]
                outcome.update(outcome="uncertain" if getattr(error, "lost", False) else "refused", detail=text)
            except OSError as error:
                outcome.update(outcome="uncertain", detail=f"{type(error).__name__}: {error}"[:300])
            outcomes.append(outcome)
            log.write("close", **outcome)
            print(f"  {outcome['outcome']:<10} {short(eid)}  {outcome.get('detail', '')}", flush=True)
            if outcome["outcome"] in ("timed_out", "uncertain"):
                raise Stop(f"{short(eid)}: {outcome['outcome']}: stopping; inspect it by hand "
                           "(never repeat an uncertain close)")
            failures = failures + 1 if outcome["outcome"] in ("refused", "not_closed") else 0
            if failures >= 3:
                raise Stop("three closes in a row were refused or did not close: stopping")
            if n + 1 < len(rows):
                sleep(gap)
    except Stop as stop:
        return outcomes, str(stop)
    return outcomes, None


# ------------------------------------------------------------------------------------------------ output

class Log:
    """One JSONL file per run under the companion's state directory."""

    def __init__(self, folder: Path, mode: str):
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / f"neon-close-{utc().replace(':', '')}-{mode}.jsonl"
        self.run = self.path.stem

    def write(self, event: str, **fields):
        with self.path.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"at": utc(), "run": self.run, "event": event, **fields},
                                 ensure_ascii=False, default=str) + "\n")


def table(rows: list[dict]) -> list[str]:
    lines = [f"  {'verdict':<10} {'id':<12}  {'class':<9} {'program':<11} {'prog':<8} {'phase':<9} "
             f"{'input h':>7} {'ended h':>7}  reason"]
    for r in rows:
        lines.append(f"  {r['verdict']:<10} {short(r['execution_id']):<12}  {r['class']:<9} "
                     f"{(r['program'] or '-'):<11} {(r['program_state'] or '-'):<8} {str(r['phase']):<9} "
                     f"{('-' if r['input_hours'] is None else r['input_hours']):>7} "
                     f"{('-' if r['ended_hours'] is None else r['ended_hours']):>7}  {r['reason']}")
    return lines


# @beacon[
#   id=oc-neon-close@main,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=oc.sh neon_close: --quiesce reports every host record plus independent machine processes and never writes or closes; --open keeps the login button's native-only count and keyed names unchanged. The normal census prints a one-line census summary, any unattributed PIDs or warnings, eligible-to-close rows, unattached rows, skip-reason counts and a shared cap_line (--all adds skipped and already-closed tables); apply retains exact idle-only paced closes, health checks, one-run locking and its JSONL log.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh neon_close", description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="close the eligible sessions (default: dry run)")
    parser.add_argument("--open", action="store_true", help="count live agy processes and name them; never close anything")
    parser.add_argument("--quiesce", action="store_true",
                        help="read-only all-machine quiet snapshot: host records and live agy processes")
    parser.add_argument("--json", action="store_true", help="JSON output for --open or --quiesce")
    parser.add_argument("--max", type=int, default=None, help="close at most N this run")
    parser.add_argument("--grace-minutes", type=float, default=GRACE_MINUTES,
                        help="minutes since the last turn's response (default 15, the design's job grace)")
    parser.add_argument("--lag-stop-ms", type=float, default=LAG_STOP_MS, help="stop past this host loop lag")
    parser.add_argument("--page-size", type=int, default=PAGE_SIZE, help="stored cards per census page")
    parser.add_argument("--all", action="store_true", help="also list skipped, not-attached and already-closed sessions")
    args = parser.parse_args(argv)
    if args.quiesce:
        if args.apply or args.open:
            parser.error("--quiesce is read-only and cannot be combined with --apply or --open")
        reading = quiescence()
        if args.json:
            print(json.dumps(reading, ensure_ascii=False))
        else:
            state = "quiet" if reading["quiet"] is True else "not quiet" if reading["quiet"] is False else "unknown"
            print(f"Neon {state}: host open {reading['hostOpen'] if reading['hostOpen'] is not None else 'unknown'}"
                  f" · native processes {reading['nativeProcesses'] if reading['nativeProcesses'] is not None else 'unknown'}"
                  f" · programless {reading['programless']} · standing {reading['standing']}")
            for card in reading["hostSessions"]:
                print(f"  {card['execution_id']} · {card['class']} · {card['program'] or 'no program'}"
                      f" · owner {card['owner']}")
            for row in reading["processes"]:
                print(f"  PID {row['pid']} · {row.get('execution_id') or 'no host identity'}")
            for error in reading["errors"]:
                print(f"⚠️ {error}")
        return 0 if reading["quiet"] is True else 1 if reading["quiet"] is False else 3
    if args.open:
        if args.apply:
            parser.error("--open never closes sessions; it cannot be combined with --apply")
        reading = open_sessions()
        if args.json:
            print(json.dumps(reading, ensure_ascii=False))
        elif not reading["ok"]:
            print(reading["error"])
        else:
            count = reading["count"]
            print(f"{count} Neon sessions open: " + ("safe to sign in" if count == 0 else "not safe to sign in"))
            for row in reading["sessions"]:
                name = f"{row['program']} · {row['label']}" if row["program"] else row["label"]
                suffix = " · not on the host's list" if row["onHostList"] is False else ""
                print(f"  {name} · PID {row['pid']}{suffix}")
        return 0 if reading["ok"] else 1
    if args.json:
        parser.error("--json requires --open or --quiesce")
    if args.max is not None and args.max < 1 or args.page_size < 1:
        parser.error("--max and --page-size are positive")

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = os.open(STATE_DIR / "run.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("❌ another neon_close run holds the lock; nothing done", file=sys.stderr)
        return 2
    log = Log(STATE_DIR, "apply" if args.apply else "dry")
    log.write("start", apply=args.apply, max=args.max, grace_minutes=args.grace_minutes,
              lag_stop_ms=args.lag_stop_ms, page_size=args.page_size)
    try:
        host = oc_agy.connect(wait=False)
    except oc_backend.SeatError as error:
        print(f"{error}", file=sys.stderr)
        log.write("end", stop=str(error))
        return 3
    if not all(oc_agy.supports_operation(host, op) for op in ("changes", "select", "receipt", "close")):
        print("❌ the running host does not offer the stored changes feed, select, receipt and close; nothing done",
              file=sys.stderr)
        log.write("end", stop="host lacks changes, select, receipt or close")
        return 3
    try:
        lag_before, answer = health(host)
        log.write("health", when="before", loop_lag_ms_max_60s=lag_before)
        if lag_before is None or lag_before > args.lag_stop_ms:
            raise Stop(f"host loop lag {'unreadable' if lag_before is None else f'{lag_before:.0f} ms'} before the census "
                       f"(stop above {args.lag_stop_ms:.0f} ms): nothing done")
        warm = answer.get("antigravity_warm") or {}
        pipe_ids = set(warm.get("pipe") or ())
        cards = census(host, log, page_size=args.page_size, lag_stop_ms=args.lag_stop_ms)
        quiet = quiescence(cards=cards, host=host)
        log.write("quiescence", **quiet)
        check_lag(host, log, "after the census", args.lag_stop_ms)
        now = time.time()
        live = [c for c in cards.values() if c.get("owner") != "gone"]
        programs, problems = program_states(filter(None, (program_core(c) for c in live)))
        facts = local_facts()
        if facts["problem"]:
            problems.append(facts["problem"])
        rows = judge(host, cards.values(), log, now=now, programs=programs, facts=facts, pipe_ids=pipe_ids,
                     grace_minutes=args.grace_minutes, lag_stop_ms=args.lag_stop_ms)
        lag = check_lag(host, log, "after the receipt reads", args.lag_stop_ms)
    except Stop as stop:
        print(f"⛔ {stop}", file=sys.stderr)
        log.write("end", stop=str(stop))
        return 4
    except oc_backend.SeatError as error:
        print(f"⛔ census failed: {error}", file=sys.stderr)
        log.write("end", stop=f"census failed: {error}")
        return 4

    for row in rows:
        log.write("candidate", **row)
    order = {"close": 0, "skip": 1, "unattached": 2, "gone": 3}
    rows.sort(key=lambda r: (order[r["verdict"]], r["reason"] if r["verdict"] == "skip" else "",
                             -(r["ended_hours"] or r["input_hours"] or 0)))
    eligible = [r for r in rows if r["verdict"] == "close"]
    skipped = [r for r in rows if r["verdict"] == "skip"]
    unattached = [r for r in rows if r["verdict"] == "unattached"]
    gone = [r for r in rows if r["verdict"] == "gone"]
    unattributed = [row["pid"] for row in quiet["processes"] if not row.get("execution_id")]

    native_count = quiet["nativeProcesses"] if quiet["nativeProcesses"] is not None else "unknown"
    quiet_text = "yes" if quiet["quiet"] is True else "no" if quiet["quiet"] is False else "unknown"
    print(f"Neon census: host open {quiet['hostOpen']} "
          f"(eligible {len(eligible)} · skipped {len(skipped)} · not attached {len(unattached)} · closed {len(gone)})"
          f" · native agy PIDs {native_count}"
          f" (programless {quiet['programless']} · standing {quiet['standing']} · quiet {quiet_text})"
          f" · lag {lag_before:.0f}→{lag:.0f} ms", flush=True)
    if unattributed:
        shown_pids, pid_cap = cap_list(unattributed, None if args.all else 10, flag="--all", noun="unattributed PIDs")
        print(f"⚠️ unattributed native agy PIDs ({len(unattributed)}): "
              + ", ".join(str(pid) for pid in shown_pids)
              + (f" ({pid_cap})" if pid_cap else ""), flush=True)
    for error in quiet.get("errors") or ():
        print(f"⚠️ {error}", flush=True)
    for problem in problems:
        print(f"⚠️ {problem}: the facts it holds read as unknown, so nothing they decide is eligible", flush=True)

    if eligible:
        print(f"Eligible to close ({len(eligible)}):")
        print("\n".join(table(eligible)))
    else:
        print("No eligible sessions to close.")
    if unattached:
        piped = sum(r["execution_id"] in pipe_ids for r in unattached)
        shown_unattached, unattached_cap = cap_list(unattached, None if args.all else 10,
                                                    flag="--all", noun="not attached")
        print(f"Not attached ({len(unattached)}; legacy pipe {piped}): oc_agy.close refuses these; inspect by hand")
        print("\n".join(table(shown_unattached)))
        if unattached_cap:
            print(unattached_cap)
    reasons = {}
    for r in skipped:
        key = re.sub(r"\([^)]*\)|[\d.]+", "N", r["reason"])
        reasons[key] = reasons.get(key, 0) + 1
    if reasons:
        print("Skips by reason: " + " · ".join(f"{n} {why}" for why, n in sorted(reasons.items(), key=lambda i: -i[1])))
    if args.all:
        if skipped:
            print(f"Skipped ({len(skipped)}):")
            print("\n".join(table(skipped)))
        if gone:
            print(f"Already closed ({len(gone)}):")
            print("\n".join(table(gone)))
    else:
        hidden = len(skipped) + len(gone)
        if hidden:
            noun = ("skipped" if skipped and not gone else
                    "closed" if gone and not skipped else "skipped/closed")
            print(cap_line(hidden, flag="--all", noun=noun))

    if not args.apply:
        print(f"Dry run: nothing closed · log {log.path}")
        log.write("end", eligible=len(eligible), closed=0)
        return 0

    batch = eligible[:args.max] if args.max else eligible
    print(f"\nClosing {len(batch)} of {len(eligible)}, one at a time, {GAP_SECONDS:g} s apart:", flush=True)
    outcomes, stop = close_all(host, batch, log, programs=programs, pipe_ids=pipe_ids,
                               lag_stop_ms=args.lag_stop_ms, grace_minutes=args.grace_minutes)
    lag, _ = health(host)
    log.write("health", when="after", loop_lag_ms_max_60s=lag)
    counts = {}
    for o in outcomes:
        counts[o["outcome"]] = counts.get(o["outcome"], 0) + 1
    others = " · ".join(f"{n} {k}" for k, n in counts.items() if k != "closed")
    print(f"\nClosed {counts.get('closed', 0)} · attempted {len(outcomes)} of {len(batch)}"
          + (f" · {others}" if others else "")
          + f" · host loop lag after: {'unreadable' if lag is None else f'{lag:.0f} ms'}")
    if stop:
        print(f"⛔ {stop}")
    print(f"Log: {log.path}")
    log.write("end", eligible=len(eligible), attempted=len(outcomes), outcomes=counts, stop=stop)
    return 4 if stop else 0


if __name__ == "__main__":
    sys.exit(main())
