#!/usr/bin/env python3
"""What the daily archive holds, why, how big, and whether archiving is working at all.

Helpers for `oc_archive_daily` (one program: its size in Workflowy and the exact reason it is held),
`oc_archive_schedule` (one run: which holds alert the Manager on duty) and `status()` (is the timer installed, did
its last slot run, what is piling up), which `oc.sh archive_schedule --status` prints and `oc.sh managers` shows as
its Archive line. Everything here only reads: a program's records are never edited; a hold says what its
Conductor must fix.

Alert classes: an **error** hold (quick records that do not parse, a parent cycle, a freeze register or journal
the daemon cannot read, a failed freeze.verify, an exception) alerts on every scheduled run; a **record** hold (a
daemon without the freeze verbs before Dan's attended restart, live sessions that cannot be read) alerts only when
the program is large (LARGE_BYTES) and has been held about a day (STANDING_SECONDS). The cut holds a program only for
a fact it cannot read (MasterSpec [ap:NMAS6N] §6.3, A-3), never for a note.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import json
import os
import subprocess

MIB = 1024 * 1024
LARGE_BYTES = 4 * MIB
STANDING_SECONDS = 20 * 3600     # a hold first seen at yesterday's slot counts at today's
SLOT_UTC = time(19, tzinfo=timezone.utc)
SLOT_GRACE = timedelta(hours=3)  # a slot not claimed this long after 19:00 UTC was missed
UNIT = "oc-archive-daily"
# Typed hold kinds and their alert class: 'error' holds need a fix (alert every run); 'record' holds wait until large
# and standing. Producers attach hold_records = [{"kind", "class", "detail"}] alongside human-readable holds. The set
# is closed: a hold code is a contract, so an unregistered one is refused at the producer, never guessed at here.
HOLD_CODES = frozenset({
    "parse_error", "parent_cycle", "freeze_register_malformed", "freeze_facts_unread",
    "verify_failed", "freeze_unavailable", "host_unreachable", "live_sessions_unclear",
    "live_socket_unclear", "offline", "recheck_kept_all",
})
HOLD_CLASSES = {
    "parse_error": "error",
    "parent_cycle": "error",
    "freeze_register_malformed": "error",
    "freeze_facts_unread": "error",
    "verify_failed": "error",
    "freeze_unavailable": "record",
    "host_unreachable": "record",
    "live_sessions_unclear": "record",
    "live_socket_unclear": "record",
    "offline": "record",
    "recheck_kept_all": "record",
}


def hold_record(kind: str, detail: str, *, hold_class_: str | None = None) -> dict:
    """One typed hold record emitted alongside the human-readable hold sentence; the code must be registered."""
    if kind not in HOLD_CODES:
        raise ValueError(f"unregistered hold code: {kind!r}")
    cls = hold_class_ or HOLD_CLASSES[kind]
    return {"kind": kind, "class": cls, "detail": detail}


def _hold_records(row) -> list[dict]:
    return [r for r in (row.get("hold_records") or ()) if isinstance(r, dict)]


def _hold_kinds(row) -> set[str]:
    return {str(r.get("kind")) for r in _hold_records(row) if r.get("kind")}


def mib(n):
    return f"{(n or 0) / MIB:.1f} MiB"


def yaml_errors(note, key):
    """The blocks holding `key:` that do not parse, as one line: the first problem with its note line, then every
    further line the same repair round must fix (oc_records_check, the one parse helper)."""
    import oc_records_check as records
    text = records.summary(records.check_note(note, keys=[key]))
    return [text] if text else []


def program_core(target):
    """The canonical AP core of a program handle or a row that names one, else None."""
    from anchor_ids import ap_core
    value = target.get("program") if isinstance(target, dict) else target
    return ap_core(value)


def _policy_parse_code(room, program):
    """Room.policy's typed parse verdict for one program: (code, message), or (None, None) when it reads."""
    policy = room.policy(program, fresh=True)
    data = policy.get("data") or {}
    error = policy.get("error") or {}
    code = data.get("policy_coverage") or data.get("policy_error_code") or error.get("code")
    message = data.get("policy_last_error") or error.get("message")
    return code, message


# @beacon[
#   id=oc-archive-alerts@quick_records_error,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=A quick program whose root policy Room cannot parse reads as a full program: say why from Room.policy's typed root_policy_unparseable or stage_config_unparseable verdict and its last error, never from an English parse guess.,
# ]
def quick_records_error(target, root_note=None, *, room=None):
    """Why Room says this program's policy does not parse; None when it parses or the target names no program."""
    core = program_core(target)
    if not core:
        return None
    program = f"[ap:{core}]"
    if room is not None:
        code, message = _policy_parse_code(room, program)
    else:
        import oc_meta
        with oc_meta.open_room() as opened:
            code, message = _policy_parse_code(opened, program)
    if code not in ("root_policy_unparseable", "stage_config_unparseable"):
        return None
    return f"quick program records do not parse ({code}: {message or 'malformed policy'})"


async def tree_bytes(wf, handle):
    """The Workflowy `tree:` metric of a node (title + note bytes of it and every descendant), or None."""
    try:
        reply = json.loads(await wf.call("node", "ancestors", {"node_handle": handle, "detail": "full",
                                                                "metrics": True, "markers": False}))
        return int((((reply.get("rows") or [{}])[-1]).get("metrics") or {})["subtree_bytes"])
    except Exception:  # noqa: BLE001 — a size is evidence for the report, never a reason to fail the run
        return None


def _reach_sentence(send, lifecycle, row, why=""):
    """The eight reach states in their one precedence order; unknown is never reported as gone."""
    code = send.get("code")
    status = str(send.get("status") or "")
    if (code in ("operator_force_closed", "closing", "account_unknown")
            or (send.get("ok") is False and (status == "refused" or status.startswith("refused:"))
                and code not in ("not_ready", "forgotten", "unknown"))):
        return "refuse", why or (send.get("message") or "its session refuses a send")
    if (lifecycle.get("state") == "ended" or row.get("phase") == "gone" or code == "forgotten"):
        return "gone", why or "its session ended"
    if row.get("phase") == "attention":
        return "refuse", why or (send.get("message") or "its session refuses a send")
    if send.get("ok") is True and send.get("resume") is True:
        return "resume", why or "its process ended: a steer resumes it first"
    if send.get("ok") is True:
        return "open", why or "its session is live and idle"
    if code == "own_turn" or row.get("phase") == "running":
        return "steer", why or "its session is in its own turn"
    if code in ("not_ready", "pending_input", "wake_due", "retry", "bg_rpc_open", "episode_open") or row.get(
            "phase") in ("starting", "waiting", "recovering"):
        return "wait", why or "its session is starting or waiting"
    return "unknown", why or "its reach is unknown"


def _owner_reach(room, core):
    """Who must repair this program and whether a steer reaches it now, from Room.holder and Room.session only."""
    program = f"program:{core}"
    holder = room.holder(program)
    data = holder.get("data") if isinstance(holder, dict) and holder.get("ok") else None
    if not isinstance(data, dict):
        error = (holder.get("error") or {}).get("message") if isinstance(holder, dict) else None
        return {"conductor": None, "reach": "unknown", "why": f"the holder cannot be read ({error or 'no answer'})"}
    if data.get("status") == "no_row" or not data.get("session"):
        return {"conductor": None, "reach": "none", "why": "no Conductor is bound"}
    sid, number, backend = data["session"], data.get("number"), data.get("backend")
    out = {"conductor": f"-{int(number):03d}" if isinstance(number, int) else None, "backend": backend, "session": sid}
    answer = room.session(sid)
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        error = (answer.get("error") or {}).get("message") if isinstance(answer, dict) else None
        out.update(reach="unknown", why=f"its session cannot be read ({error or 'no answer'})")
        return out
    coverage = answer.get("coverage") or {}
    row = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    name = row.get("backend") or backend
    observation = (row.get("assessment") or {}).get("observation") or {}
    lifecycle = (row.get("assessment") or {}).get("lifecycle") or {}
    send = (((row.get("assessment") or {}).get("work") or {}).get("can_receive_now") or {})
    if (coverage.get("store") != "ok" or (name and coverage.get(name) not in (None, "ok"))
            or observation.get("status") != "current" or row.get("state") == "unknown"
            or row.get("phase") == "unknown"):
        out.update(reach="unknown", why="its session's coverage or observation is not current")
        return out
    reach, why = _reach_sentence(send, lifecycle, row)
    out.update(reach=reach, why=why)
    return out


# @beacon[
#   id=oc-archive-alerts@owner_probe,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Who must repair a held program's records and whether a steer reaches it now, from Room only: Room.holder(program:CORE) names the bound Conductor and its session, Room.session reads that session's lifecycle and Send gate, and the eight reach states (open, steer, wait, resume, refuse, gone, none, unknown) follow one precedence order where unknown is never reported as gone. Read-only; the Room may be injected.,
# ]
def owner_probe(target, *, room=None):
    """{'conductor': '-NNN', 'backend', 'session', 'reach': open|steer|wait|resume|refuse|gone|none|unknown, 'why'}."""
    core = program_core(target)
    if not core:
        return {"conductor": None, "reach": "unknown", "why": "the program handle cannot be read"}
    if room is not None:
        return _owner_reach(room, core)
    import oc_meta
    with oc_meta.open_room() as opened:
        return _owner_reach(opened, core)


def owner_short(owner):
    """'owner -234 · alive' / 'owner -234 · process ended: a steer resumes it' / 'owner -234 · NOT REACHABLE …'."""
    if not owner:
        return ""
    if not owner.get("conductor"):
        return "owner: no Conductor bound"
    reach = owner.get("reach")
    state = ("alive" if reach in ("open", "steer", "wait") else
             "process ended: a steer resumes it first" if reach == "resume" else
             "reach unknown" if reach == "unknown" else "NOT REACHABLE: seat a successor")
    return f"owner {owner['conductor']} · {state}"


def repair_text(row):
    """The ready-to-send instruction for the program's own Conductor: what is wrong, where, the repair, the check."""
    records = _hold_records(row)
    items = ([(r.get("kind"), str(r.get("detail") or "")) for r in records] if records
             else [(None, str(h)) for h in (row.get("holds") or ())])
    program, size = row.get("program"), mib(row.get("tree_bytes")) if row.get("tree_bytes") is not None else "?"
    lines = [f"The daily archive holds your program {row.get('title') or ''} {program} ({size} in Workflowy): "
             "its records need a repair only you, its Conductor, should make."]
    for kind, hold in items:
        lines.append(f"What is wrong: {hold}.")
        if kind == "parse_error":
            lines.append(f'Repair: run oc.sh records_check "{program}" (read-only). It prints every error with its '
                         "note line and the exact replacement text; make each as one targeted node.edit (search → "
                         "replace), change nothing else, and run it again until it says the records parse.")
        elif kind == "parent_cycle":
            lines.append("Repair: the program's tree has a node whose parent chain loops; read the plan's log in the "
                         "receipt and tell the Manager, who reports it to the NEXUS daemon's owner.")
        else:
            lines.append("Repair: nothing in your records. The cut could not read a freeze fact (the daemon's register, "
                         "journal, freeze.verify, or who is live); the Manager checks the daemon (oc.sh frozen "
                         f'"{program}"), and the next run retries.')
    lines.append(f'Check (read-only): oc.sh archive_daily --program "{program}" must no longer show this hold. The '
                 "next daily run (19:00 UTC) then archives what is finished.")
    return "\n".join(lines)


def hold_class(row):
    """'error' (needs a fix, alerts every run), 'record' (alerts only large and standing) or None (not held)."""
    if row.get("outcome") in ("error", "exported_not_deleted"):
        return "error"
    if row.get("outcome") != "held":
        return None
    for rec in _hold_records(row):
        cls = rec.get("class") or HOLD_CLASSES.get(rec.get("kind"))
        if cls == "error":
            return "error"
    return "record"


def clears(row):
    """What would clear this hold, in a few words, decided from typed hold kinds (never hold prose)."""
    if row.get("outcome") == "error":
        return "read the receipt; the next slot retries"
    kinds = _hold_kinds(row)
    if "parse_error" in kinds:
        return f'its Conductor makes the repairs oc.sh records_check "{row.get("program")}" prints'
    if "freeze_unavailable" in kinds:
        return "Dan's attended daemon restart makes the freeze verbs live; until then nothing ripens"
    if kinds & {"live_sessions_unclear", "live_socket_unclear"}:
        return "the next slot reads the live sessions again (the Claude host and OpenCode must answer)"
    if "parent_cycle" in kinds:
        return "the Manager reads the plan's log in the receipt; the program's tree has a parent loop"
    if kinds or row.get("holds") or row.get("error"):
        return f'the Manager checks the daemon\'s freeze facts (oc.sh frozen "{row.get("program")}"); the next slot retries'
    if still_large(row):
        return ("read its plan (oc.sh archive_cut HANDLE, a dry run): its finished pages are not frozen yet (the sweep's "
                "dry run lists what it would freeze: oc.sh freeze_sweep HANDLE), or its frozen pages have not waited "
                "out their window")
    return "read this program's log in the receipt"


def surfaced(report):
    """Every program the Manager must hear about by name: held, failed or still large, errors first, then by size."""
    rows = [r for r in report.get("programs") or () if hold_class(r) or still_large(r)]
    return sorted(rows, key=lambda r: (hold_class(r) != "error", not hold_class(r), -(r.get("tree_bytes") or 0)))


HINT = "This is a hint. It might not be correct."


# @beacon[
#   id=oc-archive-alerts@host_unreachable,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=True when a hold or a kept recheck was caused only by a session host that did not answer, decided from typed hold codes alone (host_unreachable and nothing else), never from English hold prose.,
# ]
def host_unreachable(row):
    """True only for a typed host_unreachable hold or recheck; every other, mixed or prose hold is not one."""
    codes = [str(code) for code in (row.get("recheck_kept_codes") or ()) if code]
    return _hold_kinds(row) == {"host_unreachable"} or (bool(codes) and set(codes) == {"host_unreachable"})


# @beacon[
#   id=oc-archive-alerts@notice_class,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Classify retained material for the daily notice without changing archive eligibility: specific faults need a fix, Keep, ordinary protection waits, keeps caused only by an unreachable session host (retries at the next run) and a run whose sweep just froze pages are held on purpose, and a full program with known empty work days and no live work or release waits on Dan's word. Dan's pause (U03 2UPBBM §6.5, A4) is his own mark, never a question back to him: a quick seal held with hold_kind paused is silent like the age hold, and a full program's row carrying paused is held on purpose, never waiting on Dan (a fault in it still needs a fix). Unknown or mixed faulty evidence never becomes a deliberate hold.,
# ]
def notice_class(row, section="programs"):
    """needs_a_fix, held_on_purpose, waiting_on_dan, or None for the ordinary quick age or pause hold.

    Only structured facts from the plan establish inactivity. Old receipts without them remain unclassified faults,
    not a guessed release request. A keep caused only by an unreachable session host reads as retrying at the next
    run (held_on_purpose), while standing_holds still escalates a large hold persisting past a day. Dan's pause is
    his own word, so a program it holds is never asked about again: silent as a quick seal's hold, held on purpose as
    a full program (unless a fault needs a fix whatever the pause). These labels neither authorize nor perform a
    release, seal, freeze or delete.
    """
    outcome = row.get("outcome")
    if section == "quick_seals" and outcome == "held":
        if row.get("hold_kind") in ("age", "paused"):
            return None
        if row.get("hold_kind") == "keep" or str(row.get("why") or "").startswith("explicit Keep mark"):
            return "held_on_purpose"
    if section != "programs":
        return "needs_a_fix"
    if hold_class(row):
        return "held_on_purpose" if host_unreachable(row) else "needs_a_fix"
    if outcome == "quick" or row.get("paused"):
        return "held_on_purpose"
    facts, wait = row.get("freeze_facts") or {}, row.get("waiting") or {}
    if not facts:
        return "needs_a_fix"
    by = set((wait.get("by") or {}).keys())
    ordinary = {"window", "pinned", "live socket"}
    if by - ordinary:
        return "needs_a_fix"  # contested, missing marks or unreadable verification still need attention
    if (facts.get("work_days") == [] and "live" in facts
            and not any(s.get("live") for s in facts["live"])
            and not (facts.get("release") or {}).get("released")):
        return "waiting_on_dan"
    if (wait.get("roots") and by and by <= ordinary) or (
            not (row.get("sweep") or {}).get("error") and (row.get("sweep") or {}).get("frozen")):
        return "held_on_purpose"
    return "needs_a_fix"


def still_large(row):
    """A program the run left large: nothing cut, or a cut that moved little (under a tenth, or under 1 MiB), while
    LARGE_BYTES or more remains in Workflowy. A dry run's would_cut counts what it would move (its eligible bytes) and
    what would then remain. Dan counts it as a failure to archive ([ap:32YZXP])."""
    remaining, moved = row.get("tree_bytes"), row.get("moved_bytes") or 0
    if row.get("outcome") == "would_cut" and remaining is not None:
        moved = row.get("eligible") or 0
        remaining -= moved
    return (row.get("outcome") in ("cut", "nothing_to_cut", "quick", "would_cut") and remaining is not None
            and remaining >= LARGE_BYTES and moved < max(MIB, remaining / 10))


# @beacon[
#   id=oc-archive-alerts@program_issue,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Name every retained program with archived and remaining size and its cause. Held-on-purpose lines name ripe material under the 1 MiB cut line, keeps caused only by an unreachable host (retries at the next run), fresh sweep freezes and ordinary protection waits. Only needs-a-fix lines carry repair hints; ordinary waits and programs waiting on Dan's word never request a repair or authorize a release. A program Dan has paused reads paused by Dan since …, its Release his choice, no seal offered; an unpaused one waiting on Dan offers leave it as it is, ⏸ Pause, Release or Seal, none inferred.,
# ]
def program_issue(row, extra=""):
    """A named sized line; a repair hint only for a fault, never for a deliberate or inactive-program wait; never a
    Seal choice for a program Dan has paused (U03 A4)."""
    title = (row.get("title") or "").split(" · ", 1)[-1]
    title = title if len(title) <= 60 else title[:59] + "…"
    program = row.get("program") or "program discovery"
    remaining = size_text(row)
    archived = mib(row.get("moved_bytes"))
    why = "; ".join(row.get("holds") or ()) or row.get("error") or ""
    if not why and still_large(row):
        why = (f"still large after this run ({row.get('outcome', '').replace('_', ' ')}, "
               f"{mib(row.get('eligible'))} eligible)")
    why = why or f"{row.get('outcome', 'not archived').replace('_', ' ')}: cause unknown"
    owner = owner_short(row.get("owner"))
    category = notice_class(row)
    if category == "waiting_on_dan":
        why = "no work days recorded and no work in flight; the program stays live"
        hint = ("leave it as it is, or ask Dan whether to ⏸ Pause it, Release its already-frozen pages or Seal the "
                "program; no pause, release or seal is inferred")
        return f"{title} {program} · archived {archived} · remaining {remaining}{extra} · {why} · Choice: {hint}"
    if category == "held_on_purpose" and hold_class(row) and host_unreachable(row):
        return (f"{title} {program} · archived {archived} · remaining {remaining}{extra} · "
                "kept while a host did not answer · retries at the next run")
    if category == "held_on_purpose" and row.get("paused"):
        from program_cards import since_day
        pause = row["paused"] if isinstance(row["paused"], dict) else {}
        if pause.get("confirmed") is True:
            who = pause.get("by") or "Dan"
            day = since_day(pause.get("since"))
            said = f"paused by {who} since {day}"
        else:
            said = str(pause.get("why") or "paused as far as can be told")
        return (f"{title} {program} · archived {archived} · remaining {remaining}{extra} · "
                f"{said} · Release of its already-frozen pages stays his choice · no seal is offered")
    if category == "held_on_purpose":
        if row.get("outcome") == "quick":
            why = "a quick program leaves whole when sealed, never by a cut"
        elif not (row.get("waiting") or {}).get("by") and (row.get("sweep") or {}).get("frozen"):
            why = f"sweep froze {row['sweep']['frozen']} pages this run; waiting out their window"
        else:
            why = "frozen pages are waiting on " + ", ".join(sorted((row.get("waiting") or {}).get("by") or {}))
        if row.get("outcome") == "nothing_to_cut" and 0 < (row.get("eligible") or 0) < MIB:
            why += f"; {mib(row['eligible'])} ripe, under the 1 MiB cut line"
        return (f"{title} {program} · archived {archived} · remaining {remaining}{extra} · {why}"
                " · no repair or release is requested")
    hint = clears(row)
    certain = "parse_error" in _hold_kinds(row)  # the helper's repairs are re-parsed, so certain
    return (f"{title} {program} · archived {archived} · remaining {remaining}{extra} · {why}"
            + (f" · {owner}" if owner else "") + f" · Fix: {hint}" + ("" if certain else f" ({HINT})"))


def held_rows(report):
    """Held cut rows and exported sealed roots still live after a failed delete, with receipt sizes."""
    rows = [r for r in report.get("programs") or () if hold_class(r)]
    rows += [{**r, "tree_bytes": r.get("bytes")} for r in report.get("sealed_programs") or ()
             if r.get("outcome") == "exported_not_deleted"]
    return sorted(rows, key=lambda r: (hold_class(r) != "error", -(r.get("tree_bytes") or 0)))


def size_text(row):
    """A program's remaining Workflowy size, or plainly that the receipt does not carry it: never a made-up 0.0 MiB."""
    size = row.get("tree_bytes")
    return mib(size) if isinstance(size, int) and not isinstance(size, bool) else "size not recorded"


def _sized(rows, what):
    """'held 63.2 MiB in 14 programs' · '14 programs held, size not recorded in this receipt' · 'held at least …'."""
    known = [r["tree_bytes"] for r in rows if size_text(r) != "size not recorded"]
    if len(known) == len(rows):
        return f"{what} {mib(sum(known))} in {len(rows)} programs"
    if not known:
        return f"{len(rows)} programs {what}, size not recorded in this receipt"
    missing = len(rows) - len(known)
    return f"{what} at least {mib(sum(known))} in {len(rows)} programs ({missing} size{'s' if missing > 1 else ''} not recorded)"


def cause_class(row):
    """The kind of fix a held program needs, in two or three words, decided from typed hold kinds."""
    if row.get("outcome") == "exported_not_deleted":
        return "exported, delete failed"
    if row.get("outcome") == "error":
        return "failed run"
    kinds = _hold_kinds(row)
    return ("parse error" if "parse_error" in kinds else "parent cycle" if "parent_cycle" in kinds else
            "freeze facts unread" if hold_class(row) == "error" else "record hold" if hold_class(row) else "still large")


def fix_lines(report):
    """One line per program that needs a fix (error class), never cropped: title, handle, size, cause class."""
    return [f"{(r.get('title') or '').split(' · ', 1)[-1][:60]} {r.get('program')} · {size_text(r)} · {cause_class(r)}"
            for r in held_rows(report) if hold_class(r) == "error"]


# @beacon[
#   id=oc-archive-alerts@held_summary,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The pile-up headline of a receipt: held cut programs plus exported sealed roots whose delete failed, with their recorded sizes, program count and how many need a fix, then programs still large. A size the receipt does not carry is said plainly ('size not recorded in this receipt', 'at least'), never summed as 0.0 MiB.,
# ]
def held_summary(report):
    """'held 63.2 MiB in 13 programs (5 need a fix)' from cut and sealed-root rows; '' when nothing is held."""
    rows = held_rows(report)
    large = [r for r in report.get("programs") or () if not hold_class(r) and still_large(r)]
    if not rows and not large:
        return ""
    errors = sum(hold_class(r) == "error" for r in rows)
    text = (_sized(rows, "held") + (f" ({errors} need a fix)" if errors else "")) if rows else ""
    if large:
        text += ("; " if text else "") + (f"{len(large)} more still large "
                                          f"({mib(sum(r['tree_bytes'] for r in large))})")
    return text


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    temporary.replace(path)


# @beacon[
#   id=oc-archive-alerts@standing_holds,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Per scheduled run: rewrites schedule/holds.json with exactly the currently held programs (first seen, class, Workflowy size, reason; bounded, never a log) for --status. Every held program is named in the notice itself (report_issues, Dan's ruling [ap:32YZXP]), so this adds only the 'held N days' line for a large record hold standing a day or more.,
# ]
def standing_holds(report, folder, now):
    """'held N days' lines for large programs held about a day; keeps schedule/holds.json current."""
    path = folder / "holds.json"
    try:
        previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        previous = {}
    current, issues = {}, []
    for row in held_rows(report):
        first = (previous.get(row["program"]) or {}).get("first_held") or now.isoformat()
        current[row["program"]] = {"first_held": first, "class": hold_class(row), "tree_bytes": row.get("tree_bytes"),
                                   "title": row.get("title"), "why": "; ".join(row.get("holds") or ()) or row.get("error")}
        held_for = now - datetime.fromisoformat(first)
        if (hold_class(row) == "record" and (row.get("tree_bytes") or 0) >= LARGE_BYTES
                and held_for.total_seconds() >= STANDING_SECONDS):
            days = held_for.days or 1
            issues.append(f"{row['program']} has been held since {first[:10]} ({days} day{'s' if days > 1 else ''}), "
                          f"{mib(row.get('tree_bytes'))} still in Workflowy")
    write_json(path, current)
    return issues


def _systemctl(*args):
    try:
        done = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=20,
                              stdin=subprocess.DEVNULL)
        return done.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def last_due(now):
    """The newest 19:00 UTC slot whose grace has passed: by then the timer must have claimed it."""
    slot = datetime.combine(now.date(), SLOT_UTC)
    return slot if now >= slot + SLOT_GRACE else slot - timedelta(days=1)


def newest_receipt(daily_dir, apply=None, limit=30):
    """The newest whole-run daily-*.json receipt (an apply one when apply=True; never a --program run), reading at
    most `limit` files."""
    names = sorted((p for p in daily_dir.glob("daily-*Z.json")), reverse=True)[:limit]
    for path in names:
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        legacy_narrow = "selected" not in report and not report.get("apply") and len(report.get("programs") or []) < 10
        if report.get("selected") or legacy_narrow:
            continue  # a run on chosen programs says nothing about the pile-up (older receipts: under 10 programs)
        if apply is None or report.get("apply") is apply:
            return path, report
    return None, None


# @beacon[
#   id=oc-archive-alerts@status,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Is archiving working? Read-only, from systemd and local files: the system timer installed and enabled, its next run, the last service result, whether the newest due 19:00 UTC slot was claimed (slot.json), notices still waiting, and the pile-up held in the newest whole-run receipt (apply or dry run) with its real sizes or 'size not recorded'. One plain line (oc.sh managers' Archive line), the programs that need a fix named beneath it (fixes), details; ok False on any problem.,
# ]
def status(folder, now=None, *, systemctl=_systemctl):
    """{'ok', 'line', 'problems', 'details'} for `oc.sh archive_schedule --status` and `oc.sh managers`."""
    now = now or datetime.now(timezone.utc)
    problems, details = [], []
    enabled = systemctl("is-enabled", f"{UNIT}.timer")
    if enabled is None:
        problems.append("systemd did not answer about the archive timer")
    elif enabled != "enabled":
        problems.append(f"the archive timer is {enabled or 'not installed'}: oc.sh archive_schedule --install")
    shown = systemctl("show", f"{UNIT}.timer", "-p", "NextElapseUSecRealtime") or ""
    following = shown.partition("=")[2].strip()
    if following:
        details.append(f"next run {following}")
    service = dict(line.split("=", 1) for line in (systemctl("show", f"{UNIT}.service", "-p", "Result", "-p",
                   "ExecMainStatus", "-p", "ExecMainExitTimestamp") or "").splitlines() if "=" in line)
    if service.get("ExecMainExitTimestamp") and service.get("Result") not in (None, "success"):
        problems.append(f"the last run failed ({service.get('Result')}, exit {service.get('ExecMainStatus')}, "
                        f"{service['ExecMainExitTimestamp']}): journalctl -u {UNIT}.service")
    slot_path = folder / "slot.json"
    try:
        slot = json.loads(slot_path.read_text(encoding="utf-8"))
        due = date.fromisoformat(slot["next_due"])
    except (OSError, ValueError, KeyError, TypeError):
        slot, due = None, None
        problems.append(f"no slot state ({slot_path}): the timer was never installed here or its state was lost")
    expected = last_due(now)
    if due is not None and due <= expected.date():
        problems.append(f"the {expected:%Y-%m-%d} 19:00 UTC slot did not run (next due {due}): the timer did not "
                        f"fire or failed before starting")
    if slot and slot.get("running"):
        if systemctl("is-active", f"{UNIT}.service") in ("active", "activating"):
            details.append(f"the {slot['running']} slot is running now")
        else:
            problems.append(f"the {slot['running']} slot ended without a recorded result")
    import oc_archive_schedule
    notices = [p for p in (folder / "notices").glob("*.json") if oc_archive_schedule.pending(p)]
    if notices:
        problems.append(f"{len(notices)} archive notice(s) never reached a Manager: oc.sh archive_schedule --pending")
    receipt, report = newest_receipt(folder.parent)  # the newest whole run, apply or dry run
    summary = held_summary(report) if report else ""
    if report:
        details.append(f"newest receipt {receipt.name} ({'apply' if report.get('apply') else 'dry run'}): "
                       + (summary or "nothing held"))
    head = "⚠️ " + "; ".join(problems) if problems else "✅ daily timer on, the newest due slot ran"
    line = " · ".join([head] + [d for d in details if d.startswith("next run")] + ([summary] if summary else []))
    return {"ok": not problems, "line": line, "problems": problems, "details": details,
            "fixes": fix_lines(report) if report else [], "receipt": str(receipt) if receipt else None}
