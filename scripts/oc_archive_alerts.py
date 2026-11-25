#!/usr/bin/env python3
"""What the daily archive holds, why, how big, and whether archiving is working at all.

Helpers for `oc_archive_daily` (one program: its size in Workflowy and the exact reason it is held),
`oc_archive_schedule` (one run: which holds alert the Manager on duty) and `status()` (is the timer installed, did
its last slot run, what is piling up), which `oc.sh archive_schedule --status` prints and `oc.sh managers` shows as
its Archive line. Everything here only reads: a program's records are never edited; a hold says what its
Conductor must fix.

Alert classes: an **error** hold (records that do not parse, a keep handle no node carries, a parent cycle, an
exception) alerts on every scheduled run; a **record** hold (no keep list, a list read only from history, an
override) alerts only when the program is large (LARGE_BYTES) and has been held about a day (STANDING_SECONDS).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import html
import json
import os
from pathlib import Path
import re
import subprocess

MIB = 1024 * 1024
LARGE_BYTES = 4 * MIB
STANDING_SECONDS = 20 * 3600     # a hold first seen at yesterday's slot counts at today's
SLOT_UTC = time(19, tzinfo=timezone.utc)
SLOT_GRACE = timedelta(hours=3)  # a slot not claimed this long after 19:00 UTC was missed
UNIT = "oc-archive-daily"
# Real record errors only: a missing ConductorState (or keep list) is a record hold, and a quick program is never
# planned as a full one, so it can never show as a ConductorState failure.
ERROR_HOLDS = ("ConductorState [", "ConductorState does not parse", "quick program records",
               "keep handles that do not resolve", "parent-pointer cycle")
FENCE = re.compile(r"```(?:yaml|yml)?\s*\n(.*?)```", re.S)
AP_SHAPE = re.compile(r"[A-Za-z0-9]{6}")
UUID_SHAPE = re.compile(r"[a-f0-9]{8,32}", re.I)
HANDLE_BEFORE = re.compile(r"\[ap:[A-Za-z0-9]+\]|(?<![\w-])[a-f0-9]{8}(?:-[a-f0-9-]+)?(?![\w-])", re.I)
COMPACT = re.compile(r"\s*[A-Z0-9]{3,}(?:[\s,;]+[A-Z0-9]{3,})*\s*")


def mib(n):
    return f"{(n or 0) / MIB:.1f} MiB"


def yaml_errors(note, key):
    """The blocks holding `key:` that do not parse, as one line: the first problem with its note line, then every
    further line the same repair round must fix (oc_records_check, the one parse helper)."""
    import oc_records_check as records
    text = records.summary(records.check_note(note, keys=[key]))
    return [text] if text else []


def quick_records_error(interface, root_note):
    """A quick program whose root policy/quick_state block does not parse reads as a full program: say why."""
    text = html.unescape(root_note or "")
    seed = (interface or {}).get("seed") if isinstance(interface, dict) else None
    marked = str((seed or {}).get("kind") or "") == "quick" or re.search(r"^\s*profile\s*:\s*quick\b", text, re.M)
    if not marked:
        return None
    from oc_common import quick_policy
    if quick_policy(text):
        return None
    errors = yaml_errors(text, "policy")
    if not errors:
        return None  # no policy block that fails to parse (a promoted program, say): only a real parse error holds
    return f"quick program records do not parse (root note policy/quick_state: {errors[0]})"


def state_parse_reason(rows, root_id):
    """Why ConductorState does not decode: the state MasterSpec §9.2 names (the root's program_interface.state
    pointer, else the one root child titled `⚙️ ConductorState ·`) and its YAML error, or why none is named."""
    from oc_archive_inventory import leading_ap
    from oc_registry import state_record
    root = next((r for r in rows if (r.get("id") or r.get("uuid")) == root_id), {"id": root_id})
    record = state_record(root, rows)
    node = record["node"]
    if node is None:
        return f"ConductorState: {record['error']}" if record["error"] else "no ConductorState record under the root"
    ap = leading_ap(node.get("name") or "")
    handle = f"[ap:{ap[1]}]" if ap else str(node.get("id") or node.get("uuid") or "")[:8]
    errors = yaml_errors(node.get("note") or "", "conductor_state")
    if errors:
        return f"ConductorState {handle} does not parse: {errors[0]}"
    return f"ConductorState {handle} does not parse"


def _prose_in(entry, token):
    """True when `token` is a description word in this keep entry, never a handle the Conductor meant."""
    if re.search(rf"(?:\[ap:|ap:|\[){re.escape(token)}\]?", entry, re.I) or COMPACT.fullmatch(entry):
        return False
    first = re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", entry)
    if first is None or re.fullmatch(r"\s*(?:subtree\(\s*)?", entry[:first.start()]):
        return False  # absent, or the entry's leading atom
    if not (AP_SHAPE.fullmatch(token) or UUID_SHAPE.fullmatch(token)):
        return True   # cannot name any node: not six base36 characters, not a UUID prefix (a git hash, a word)
    return token.isalpha() and token.isupper() and bool(HANDLE_BEFORE.search(entry[:first.start()]))


# @beacon[
#   id=oc-archive-alerts@prose_keep_tokens,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Keep-list tokens the daily reads as description words, never a hold: no node anywhere carries them, and in every entry they appear in they are bare (no [ap:] spelling), not the entry's leading atom, not in a compact handle list, and either cannot be a handle at all (a 7-character git hash) or are an all-letters UPPERCASE word after the entry's handle (RESULT, PREFIX, LOCKED). A typo in a handle still holds.,
# ]
def prose_keep_tokens(keep_nodes, placed):
    """{token} from `placed` (oc_archive_daily.place_unfound_keeps) that are words in the keep entries."""
    words = set()
    for token, where in (placed or {}).items():
        if (where or {}).get("where") != "nowhere":
            continue
        entries = [e for e in keep_nodes or () if isinstance(e, str)
                   and re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", e)]
        if entries and all(_prose_in(entry, token) for entry in entries):
            words.add(token)
    return words


async def tree_bytes(wf, handle):
    """The Workflowy `tree:` metric of a node (title + note bytes of it and every descendant), or None."""
    try:
        reply = json.loads(await wf.call("node", "ancestors", {"node_handle": handle, "detail": "full",
                                                                "metrics": True, "markers": False}))
        return int((((reply.get("rows") or [{}])[-1]).get("metrics") or {})["subtree_bytes"])
    except Exception:  # noqa: BLE001 — a size is evidence for the report, never a reason to fail the run
        return None


_OPENCODE = {}


def _opencode_ids():
    if "ids" not in _OPENCODE:
        try:
            import oc_steer
            _OPENCODE["ids"] = {s.get("id") for s in oc_steer.oc_sessions()}
        except Exception:  # noqa: BLE001 — unknown, never 'gone'
            _OPENCODE["ids"] = None
    return _OPENCODE["ids"]


# @beacon[
#   id=oc-archive-alerts@owner_probe,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Who must repair a held program's records and whether a steer reaches it now: the newest bound registry row (its current Conductor) and the Claude host's own Send gate (oc_steer.claude_gate: open, steer, wait, resume when its process ended, refuse) or OpenCode's session list. Read-only, no wait on a host restart; unknown is never 'gone'.,
# ]
def owner_probe(interface):
    """{'conductor': '-NNN', 'backend', 'session', 'reach': open|steer|wait|resume|refuse|gone|none|unknown, 'why'}."""
    from oc_common import row_backend, row_binding, row_session_id
    rows = [r for r in ((interface or {}).get("sessions") or []) if isinstance(r, dict) and row_binding(r)]
    if not rows:
        return {"conductor": None, "reach": "none", "why": "no Conductor is bound in its registry"}
    row = max(rows, key=lambda r: int(r.get("number") or 0))
    sid, backend = row_session_id(row), row_backend(row)
    out = {"conductor": f"-{int(row.get('number') or 0):03d}", "backend": backend, "session": sid}
    try:
        if backend == "claude":
            import oc_backend
            import oc_claude
            from oc_steer import claude_gate
            host = oc_claude.connect(require_seats=False, wait=False)
            record = host.call("state", execution_id=oc_backend.resolve_claude_id(sid, host), wait=False)
            out["reach"], out["why"] = claude_gate(record)
        else:
            ids = _opencode_ids()
            out["reach"], out["why"] = (("unknown", "OpenCode did not answer") if ids is None else
                                        ("open", "its OpenCode session exists") if sid in ids else
                                        ("gone", "its OpenCode session no longer exists"))
    except Exception as error:  # noqa: BLE001
        out["reach"], out["why"] = "unknown", f"could not ask: {' '.join(str(error).split())[:120]}"
    return out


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
    holds = row.get("holds") or []
    program, size = row.get("program"), mib(row.get("tree_bytes")) if row.get("tree_bytes") is not None else "?"
    lines = [f"The daily archive holds your program {row.get('title') or ''} {program} ({size} in Workflowy): "
             "its records need a repair only you, its Conductor, should make."]
    for hold in holds:
        lines.append(f"What is wrong: {hold}.")
        if "not parse" in hold:
            lines.append(f'Repair: run oc.sh records_check "{program}" (read-only). It prints every error with its '
                         "note line and the exact replacement text; make each as one targeted node.edit (search → "
                         "replace), change nothing else, and run it again until it says the records parse.")
        elif "do not resolve" in hold:
            lines.append("Repair: in ConductorState keep_writable, correct each handle named (or remove the entry): "
                         "no node carries it, so the daily cannot place it.")
        elif "no keep list" in hold or "read from history" in hold or "no ConductorState" in hold:
            lines.append("Repair: record keep_writable in your live ConductorState (written: the time, nodes: the "
                         "existing nodes your next wave still writes to). If the program is finished, tell the "
                         "Manager instead: it is cut with archive_cut --finished, or leaves with its session.")
    lines.append(f'Check (read-only): oc.sh archive_daily --program "{program}" must no longer show this hold. The '
                 "next daily run (19:00 UTC) then archives what is finished.")
    return "\n".join(lines)


def hold_class(row):
    """'error' (needs a fix, alerts every run), 'record' (alerts only large and standing) or None (not held)."""
    if row.get("outcome") == "error":
        return "error"
    if row.get("outcome") != "held":
        return None
    return "error" if any(str(h).startswith(ERROR_HOLDS) for h in row.get("holds") or ()) else "record"


def clears(row):
    """What would clear this hold, in a few words."""
    text = " ".join(row.get("holds") or ()) or row.get("error") or ""
    if row.get("outcome") == "error":
        return "read the receipt; the next slot retries"
    if "not parse" in text:
        return f'its Conductor makes the repairs oc.sh records_check "{row.get("program")}" prints'
    if "do not resolve" in text:
        return "its Conductor corrects those keep_writable entries"
    if "read from history" in text:
        return "its Conductor records a live keep_writable"
    if "no keep list" in text or "no ConductorState" in text:
        return "its Conductor records keep_writable; finished: archive_cut --finished, or it leaves with its session"
    if still_large(row):
        return ("read its plan (oc.sh archive_cut HANDLE, a dry run): a keep list naming whole folders, or finished "
                "pieces without close evidence, keeps it whole")
    return "read this program's log in the receipt"


def surfaced(report):
    """Every program the Manager must hear about by name: held, failed or still large, errors first, then by size."""
    rows = [r for r in report.get("programs") or () if hold_class(r) or still_large(r)]
    return sorted(rows, key=lambda r: (hold_class(r) != "error", not hold_class(r), -(r.get("tree_bytes") or 0)))


HINT = "This is a hint. It might not be correct."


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
#   comment=One named line per program the daily must surface (held, failed or still large): its title and handle, archived and remaining Workflowy size, its cause or 'cause unknown', the owner, then the fix as a hint labelled 'This is a hint. It might not be correct.' unless it is certain (a parse error, whose exact verified repairs oc.sh records_check prints).,
# ]
def program_issue(row, extra=""):
    """The Manager's line for one program: what, how big (archived · remaining), why, owner, then the hint."""
    title = (row.get("title") or "").split(" · ", 1)[-1]
    title = title if len(title) <= 60 else title[:59] + "…"
    remaining = size_text(row)
    archived = mib(row.get("moved_bytes"))
    why = "; ".join(row.get("holds") or ()) or row.get("error") or ""
    if not why and still_large(row):
        why = (f"still large after this run ({row.get('outcome', '').replace('_', ' ')}, "
               f"{mib(row.get('eligible'))} eligible)")
    why = why or f"{row.get('outcome', 'not archived').replace('_', ' ')}: cause unknown"
    owner = owner_short(row.get("owner"))
    hint = clears(row)
    certain = "not parse" in why and "records_check" in hint  # the helper's repairs are re-parsed, so certain
    return (f"{title} {row.get('program')} · archived {archived} · remaining {remaining}{extra} · {why}"
            + (f" · {owner}" if owner else "") + f" · Fix: {hint}" + ("" if certain else f" ({HINT})"))


def held_rows(report):
    rows = [r for r in report.get("programs") or () if hold_class(r)]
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
    """The kind of fix a held program needs, in two or three words."""
    text = " ".join(row.get("holds") or ())
    if row.get("outcome") == "error":
        return "failed run"
    return ("parse error" if "not parse" in text else "unresolved keep handle" if "do not resolve" in text else
            "parent cycle" if "cycle" in text else "record hold" if hold_class(row) else "still large")


def fix_lines(report):
    """One line per program that needs a fix (error class), never cropped: title, handle, size, cause class."""
    return [f"{(r.get('title') or '').split(' · ', 1)[-1][:60]} {r.get('program')} · {size_text(r)} · {cause_class(r)}"
            for r in held_rows(report) if hold_class(r) == "error"]


# @beacon[
#   id=oc-archive-alerts@held_summary,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The pile-up headline of a receipt: the held total with its program count and how many need a fix, then programs still large. A size the receipt does not carry is said plainly ('size not recorded in this receipt', 'at least'), never summed as 0.0 MiB.,
# ]
def held_summary(report):
    """'held 63.2 MiB in 13 programs (5 need a fix)' from a receipt's program rows; '' when nothing is held."""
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
#   slice_labels=opc-basic,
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
    notices = [p for p in (folder / "notices").glob("*.json")
               if not (p.with_suffix(".admitted").exists() or p.with_suffix(".seen").exists())]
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
