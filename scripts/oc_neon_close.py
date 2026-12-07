#!/usr/bin/env python3
"""oc.sh neon_close — close idle Neon (Antigravity) sessions by hand, without loading the host it relieves.

Design rev 2.1 [ap:E7O4O0] §9 proposal 2 (with §4.2 and §4.6): until a Neon collector exists, an operator closes the
settled seats of finished jobs by hand with the existing idle-guarded close (`oc_agy.close`). A close ends the
generation's processes, deletes nothing and leaves the conversation resumable; its residual risk (ticket [ap:HN2K34]:
work the runtime starts during the close) is accepted for a finished seat. Nothing here runs on a timer.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh neon_close           # dry run
    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh neon_close --apply   # close them
    bash …/oc.sh neon_close --apply --max 20                                                             # a first batch

Host-light by construction:
  * Candidates come from the host's stored, paged `changes` feed: stored cards, no transcript read, no reconciliation,
    no write, a page at a time. Never `oc_agy.records()` or an unfiltered `list`, which runs `state` for every stored
    execution on the host's one loop and answered with replies up to ~14 MB (design §6.1).
  * Program facts are local files only: the seal ledger and the 📇 program cards.
  * Closes go one at a time, by exact id and generation, `only_if_idle`, 2 s apart, each after a fresh stored card of
    that one session. Host `health` is read before, every ten closes and after; the run stops when
    `load.loop_lag_ms_max_60s` passes 2 s (or health cannot be read), and on a timed-out or uncertain close.

Eligible (anything in doubt is skipped, with its reason in the table):
  * a job session (quick worker, helper, dispatched seat or fork) idle 3 h or more since its last input, or
  * any job or Conductor session whose program is done (its card's current Result) or sealed (the seal ledger),
and in either case settled now: phase done, native state ready, socket not occupied (turn, inputs, tasks and wake
positively empty) and no record write for 15 minutes (the design's job grace; a write means it just finished or
someone is reading it). Never a Manager, a Conductor of a program that is not done or sealed, a standing seat, a
parked base, or a session with no lifetime class or kind stamped. Sessions the host does not own (legacy pipe
transport, uncertain ownership) are listed apart: `oc_agy.close` refuses them by design.

Every run writes one JSONL log under ~/.local/state/opencode-companion/neon-close/.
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

IDLE_HOURS = 3.0          # a finished job's idle time since its last input (the RECON's reading of design §9)
QUIET_MINUTES = 15.0      # no record write for the design's job grace (§4.2)
GAP_SECONDS = 2.0         # between closes
LAG_STOP_MS = 2000.0      # stop when the host's loop lag passes 2 s
HEALTH_EVERY = 10         # closes between health reads
PAGE_SIZE = 10            # stored cards per `changes` page
PAGE_PAUSE = 0.3          # seconds between census pages
MAX_PAGES = 5000          # a runaway-cursor guard, far above any real store
STATE_DIR = (Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
             / "opencode-companion" / "neon-close")
CONDUCTOR_LAUNCHERS = ("oc_seat.fork_self_conductor", "oc_seat.fork_return_conductor")  # engine.meta.vocab's
NEVER = {"manager": "a Manager: never closed here",
         "standing": "a standing seat: held by its tenure",
         "base": "a parked warm base: held by its claim",
         "unknown": "no lifetime class or kind stamped: held (design §3.1)"}


class Stop(Exception):
    """A reason to end the run now (host lag, an unreadable health, a timed-out or uncertain close)."""


def utc(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def short(eid: str) -> str:
    return str(eid)[:12]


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
    """The session's program core (`ABC123`) from its record or a Conductor's `program_core` label; None for none."""
    labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
    for value in (card.get("program"), labels.get("program"), labels.get("program_core")):
        if isinstance(value, str):
            match = re.fullmatch(r"\s*(?:\[ap:)?([A-Za-z0-9]{6})\]?\s*", value)
            if match:
                return match.group(1).upper()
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


# @beacon[
#   id=oc-neon-close@classify,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=The by-hand close rule over one stored Neon card: never a Manager, a Conductor of a program not done or sealed, a standing seat, a base or an unstamped class; a job idle 3 h since its last input, or any job or Conductor of a done or sealed program, and only when settled now (phase done, state ready, socket not occupied, no record write for 15 min). Owners the host does not hold are listed apart; anything in doubt is skipped with its reason.,
# ]
def classify(card: dict, *, now: float, programs: dict, pipe_ids=(), idle_hours: float = IDLE_HOURS,
             quiet_minutes: float = QUIET_MINUTES) -> dict:
    """One row of the table: verdict close · skip · gone · unattached, with the reason."""
    eid = card.get("execution_id") or card.get("id")
    core = program_core(card)
    started = card.get("last_input_at") or card.get("created") or card.get("first_launched_at")
    updated = card.get("updated_at")
    row = {"execution_id": eid, "generation": card.get("generation"), "class": lifetime(card),
           "program": f"[ap:{core}]" if core else None, "program_state": programs.get(core) if core else None,
           "phase": card.get("phase"), "owner": card.get("owner"), "agent": card.get("agent"),
           "idle_hours": round((now - started) / 3600, 1) if type(started) in (int, float) else None,
           "quiet_minutes": round((now - updated) / 60, 1) if type(updated) in (int, float) else None}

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
    program_over = state in ("done", "sealed")
    if klass == "conductor" and not program_over:
        return verdict("skip", f"a Conductor of a program that is not done or sealed ({state or 'no program'})")
    if program_over:
        rule = f"program {state}"
    elif row["idle_hours"] is None:
        return verdict("skip", "no input or launch time stored")
    elif row["idle_hours"] < idle_hours:
        return verdict("skip", f"last input {row['idle_hours']} h ago (< {idle_hours:g} h)")
    else:
        rule = f"finished job, idle {row['idle_hours']} h"
    if row["phase"] != "done":
        return verdict("skip", f"phase {row['phase']}, not done")
    if card.get("state") != "ready":
        return verdict("skip", f"native state {card.get('state')}, not ready")
    if card.get("occupied") is not False:
        return verdict("skip", "turn, inputs, tasks or wake not positively empty (socket occupied)")
    if row["quiet_minutes"] is None or row["quiet_minutes"] < quiet_minutes:
        return verdict("skip", f"record written {row['quiet_minutes']} min ago (< {quiet_minutes:g} min: "
                               "just finished, or someone is reading it)")
    return verdict("close", rule)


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
#   comment=Walk the host's stored changes feed a small page at a time (cards only: no transcript read, reconciliation or write) and keep each execution's newest card; never the unfiltered list or oc_agy.records, which run state for every stored execution on the host loop.,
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
    log.write("census", pages=pages, executions=len(cards))
    return cards


def fresh_card(host, eid: str) -> dict | None:
    """One session's stored card again, by exact id (indexed select; no transcript read)."""
    answer = oc_agy.call(host, "select", by="execution_id", value=eid)
    rows = answer.get("rows") if isinstance(answer, dict) else None
    return rows[0] if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) else None


def close_all(host, rows: list[dict], log, *, programs: dict, pipe_ids, now=time.time, sleep=time.sleep,
              gap: float = GAP_SECONDS, lag_stop_ms: float = LAG_STOP_MS, idle_hours: float = IDLE_HOURS,
              quiet_minutes: float = QUIET_MINUTES) -> tuple[list[dict], str | None]:
    """Close each row in turn by exact id and generation, only_if_idle; returns (outcomes, stop reason or None)."""
    outcomes, failures = [], 0
    try:
        for n, row in enumerate(rows):
            if n and n % HEALTH_EVERY == 0:
                check_lag(host, log, f"after {n} closes", lag_stop_ms)
            eid, generation = row["execution_id"], row["generation"]
            outcome = {"execution_id": eid, "generation": generation, "class": row["class"], "rule": row["reason"]}
            try:
                card = fresh_card(host, eid)
                again = classify(card, now=now(), programs=programs, pipe_ids=pipe_ids, idle_hours=idle_hours,
                                 quiet_minutes=quiet_minutes) if card else None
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
    head = f"  {'verdict':<10} {'id':<12}  {'class':<9} {'program':<11} {'prog':<8} {'phase':<9} " \
           f"{'idle h':>6} {'quiet m':>7}  reason"
    lines = [head]
    for r in rows:
        lines.append(f"  {r['verdict']:<10} {short(r['execution_id']):<12}  {r['class']:<9} "
                     f"{(r['program'] or '-'):<11} {(r['program_state'] or '-'):<8} {str(r['phase']):<9} "
                     f"{('-' if r['idle_hours'] is None else r['idle_hours']):>6} "
                     f"{('-' if r['quiet_minutes'] is None else round(r['quiet_minutes'])):>7}  {r['reason']}")
    return lines


# @beacon[
#   id=oc-neon-close@main,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=oc.sh neon_close, the by-hand interim relief of design §9 proposal 2: dry run by default, --apply closes eligible idle Neon sessions one at a time by exact id and generation with only_if_idle, 2 s apart; candidates from the stored paged changes feed only; host health before, every ten closes and after, stopping past 2 s loop lag; one run at a time; a JSONL log per run.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh neon_close", description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="close the eligible sessions (default: dry run)")
    parser.add_argument("--max", type=int, default=None, help="close at most N this run")
    parser.add_argument("--idle-hours", type=float, default=IDLE_HOURS, help="a job's idle hours since its last input")
    parser.add_argument("--quiet-minutes", type=float, default=QUIET_MINUTES, help="minutes with no record write")
    parser.add_argument("--lag-stop-ms", type=float, default=LAG_STOP_MS, help="stop past this host loop lag")
    parser.add_argument("--page-size", type=int, default=PAGE_SIZE, help="stored cards per census page")
    parser.add_argument("--all", action="store_true", help="also list the sessions already closed")
    args = parser.parse_args(argv)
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
    log.write("start", apply=args.apply, max=args.max, idle_hours=args.idle_hours, quiet_minutes=args.quiet_minutes,
              lag_stop_ms=args.lag_stop_ms, page_size=args.page_size)
    try:
        host = oc_agy.connect(wait=False)
    except oc_backend.SeatError as error:
        print(f"{error}", file=sys.stderr)
        log.write("end", stop=str(error))
        return 3
    if not all(oc_agy.supports_operation(host, op) for op in ("changes", "select", "close")):
        print("❌ the running host does not offer the stored changes feed, select and close; nothing done",
              file=sys.stderr)
        log.write("end", stop="host lacks changes, select or close")
        return 3
    try:
        lag, answer = health(host)
        log.write("health", when="before", loop_lag_ms_max_60s=lag)
        if lag is None or lag > args.lag_stop_ms:
            raise Stop(f"host loop lag {'unreadable' if lag is None else f'{lag:.0f} ms'} before the census "
                       f"(stop above {args.lag_stop_ms:.0f} ms): nothing done")
        warm = answer.get("antigravity_warm") or {}
        pipe_ids = set(warm.get("pipe") or ())
        print(f"host health before: loop lag {lag:.0f} ms (max over 60 s)", flush=True)
        cards = census(host, log, page_size=args.page_size, lag_stop_ms=args.lag_stop_ms)
        lag = check_lag(host, log, "after the census", args.lag_stop_ms)
    except Stop as stop:
        print(f"⛔ {stop}", file=sys.stderr)
        log.write("end", stop=str(stop))
        return 4
    except oc_backend.SeatError as error:
        print(f"⛔ census failed: {error}", file=sys.stderr)
        log.write("end", stop=f"census failed: {error}")
        return 4

    now = time.time()
    live = [c for c in cards.values() if c.get("owner") != "gone"]
    programs, problems = program_states(filter(None, (program_core(c) for c in live)))
    for problem in problems:
        print(f"⚠️ {problem}: program facts read as unknown (nothing is eligible by program)", flush=True)
    rows = [classify(c, now=now, programs=programs, pipe_ids=pipe_ids, idle_hours=args.idle_hours,
                     quiet_minutes=args.quiet_minutes) for c in cards.values()]
    for row in rows:
        log.write("candidate", **row)
    order = {"close": 0, "skip": 1, "unattached": 2, "gone": 3}
    rows.sort(key=lambda r: (order[r["verdict"]], r["reason"] if r["verdict"] == "skip" else "",
                             -(r["idle_hours"] or 0)))
    eligible = [r for r in rows if r["verdict"] == "close"]
    skipped = [r for r in rows if r["verdict"] == "skip"]
    unattached = [r for r in rows if r["verdict"] == "unattached"]
    gone = [r for r in rows if r["verdict"] == "gone"]

    print(f"\nNeon sessions in the host's store: {len(rows)} · live {len(live)} · eligible {len(eligible)} · "
          f"skipped {len(skipped)} · not attached {len(unattached)} · already closed {len(gone)}", flush=True)
    print("\nCandidates and skips (live sessions):")
    print("\n".join(table(eligible + skipped)))
    if unattached:
        piped = sum(r["execution_id"] in pipe_ids for r in unattached)
        print(f"\nNot attached to this host ({len(unattached)}; legacy pipe {piped}): oc_agy.close refuses these; "
              "they need a by-hand look, never a forced close here")
        print("\n".join(table(unattached)))
    if args.all and gone:
        print(f"\nAlready closed ({len(gone)}):")
        print("\n".join(table(gone)))
    reasons = {}
    for r in skipped:
        key = re.sub(r"[\d.]+", "N", r["reason"])
        reasons[key] = reasons.get(key, 0) + 1
    if reasons:
        print("\nSkips by reason: " + " · ".join(f"{n} {why}" for why, n in sorted(reasons.items(), key=lambda i: -i[1])))

    if not args.apply:
        print(f"\nDry run: nothing closed. Log: {log.path}")
        log.write("end", eligible=len(eligible), closed=0)
        return 0

    batch = eligible[:args.max] if args.max else eligible
    print(f"\nClosing {len(batch)} of {len(eligible)}, one at a time, {GAP_SECONDS:g} s apart:", flush=True)
    outcomes, stop = close_all(host, batch, log, programs=programs, pipe_ids=pipe_ids,
                               lag_stop_ms=args.lag_stop_ms, idle_hours=args.idle_hours,
                               quiet_minutes=args.quiet_minutes)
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
