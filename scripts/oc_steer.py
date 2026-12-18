#!/usr/bin/env python3
"""oc_steer.py — send one keyed steer or ask through Mail.send (U4-P1 + U4-P7 + U4-P9).

Every steer commits one keyed row to Unit 2's core `messages` table via Mail.send with caller
attested strictly through I-3, target chosen strictly by argument (zero classifier, zero
fallback, zero self-send refusal), --asks defaulting to delivery='queue', --queue accepted on
every engine, zero shell-command reply strings, --record filed under --socket or the one locked
home per target kind (Room.program(P).notes_ap / target socket / caller socket) and frozen loudly
at the act via node.freeze (EXIT_FREEZE_FAILED=6 on refusal/failure, skipped on Window C
created=False), and a bounded read-only state observer for --wait / --deliver-wait.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import anchor_ids  # noqa: E402
import oc_ask  # noqa: E402
from engine import identity  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.msg import vocab  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.state import sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402

STEER_TAG = "prog-steer--expand"
WRITES = "writes"
ALLOCATOR_SENDER = "Seat allocator"
TRIPWIRE_SENDER = "Sentinel tripwire"
STANDING_SENDER = "Standing seats"
SWITCHBOARD_SENDER = "Switchboard"
TRIPWIRE_CAP = 8000
INBOX_CAP = 8000
DESK_CAP = 64_000
ARCHIVE_CAP = 200_000
MANAGER_CAP = 1500
INBOX_PERMISSION = "[ap:9YT8P2]"
DESK_PERMISSION = "[ap:9CZAZP]"

SENDER_PATTERN = (
    r"Manager-Session-\d{3,4}(?:-[a-z])?|Conductor -\d{3,} of \[ap:[A-Z0-9]+\]"
    r"|(?:worker|lead seat|helper) on \[ap:[A-Z0-9]+\]|session [0-9A-Za-z_-]+|Seat allocator"
    r"|Sentinel tripwire|Standing seats|Switchboard|Inbox-\d{3,}|Desk-\d{3,}"
)
LABEL_HEAD = re.compile(
    rf"^(?:(?P<sender>{SENDER_PATTERN}) (?P<kind>writes|asks|rules)"
    r"(?:, under (?P<under>\[ap:[A-Z0-9]+\]))?|Dan (?P<dan>writes|asks|rules)): "
)
LABEL_TAIL = re.compile(
    r"\((?:from (?P<from>.+?)(?: via (?P<via>Inbox-\d{3,}))?, not Dan"
    r"|relayed by (?P<relay>Manager-Session-\d{3,4}(?:-[a-z])?)(?: via (?P<rvia>Inbox-\d{3,}))?)"
    r"(?:; reply with (?P<reply>[^)]*))?\)\s*$"
)
ADDS_LABEL = "Manager-Session-{nnn} adds (its reading, not Dan's): "
QUOTED = re.compile(r'"[^"\n]{2,}"|“[^”]{2,}”|«[^»]{2,}»|^[ \t]*>[ \t]*\S', re.MULTILINE)
UNQUOTED_RULES = (
    "⚠️  This --rules text quotes nothing. A `Dan rules:` steer carries Dan's own words, quoted, and "
    "at most one plain sentence of what they decide; anything you add goes in --adds-file (labelled as "
    "yours) or in a separate --asks. Not refused: it is sent as written."
)
WORKER_REMINDER = (
    "(Direct steer — list it in one summary line under `steers_received` in your gate record; "
    "if it conflicts with your contract, follow it and record a forced deviation. See [ap:UP7YVO].)"
)
OWNER_REMINDER = (
    "(Direct steer from the owner of your contract — list it in one summary line under `steers_received` in your gate "
    "record; where it changes your contract, say so in your RESULT. See [ap:UP7YVO].)"
)
RELAY_MARKER = "Routed here by"
RELAY_CLOSE = (
    "If a launch is yours, launch it with the ready line even after the fork has ended, "
    "or tell the Manager on duty (`oc.sh steer --manager --asks`) naming this steer and the ready line; "
    "never name the fork as that launcher, and do not launch when this ask leaves the launch to someone else."
)

OBSERVE_POLL_S = 0.05
EXIT_CLI_REFUSED = 2
EXIT_ATTENTION = 4
EXIT_FREEZE_FAILED = 6

_MANAGER_NUMBER_RE = re.compile(r"^\d+$")
_MANAGER_SUB_RE = re.compile(r"^\d+-[a-z]$", re.I)


def unquoted_rules_warning(text: str) -> str | None:
    """Warn when a relayed Dan ruling quotes nothing; never refuses."""
    return None if QUOTED.search(text or "") else UNQUOTED_RULES


# @beacon[
#   id=oc_steer@dans_words,
#   slice_labels=opc-basic,opc-html-report,
#   kind=ast,
#   comment=Check whether a composed message carries Dan's own words solely from LABEL_HEAD (Dan rules:/writes:/asks:).,
# ]
def dans_words(message: str) -> bool:
    """Return True iff LABEL_HEAD marks this composed message as Dan's words."""
    match = LABEL_HEAD.match(message or "")
    return bool(match and match.group("dan"))


def close_relayed_ask(text: str) -> str:
    """Ensure a relayed ask ('Routed here by') carries RELAY_CLOSE without duplicating it."""
    if RELAY_MARKER not in (text or "") or "never name the fork as that launcher" in text:
        return text
    return text.rstrip() + "\n\n" + RELAY_CLOSE


# @beacon[
#   id=oc_steer@compose,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compose one labelled steer message in the LABEL_HEAD ... LABEL_TAIL grammar with zero shell-command reply strings ([ap:58T8QP]); sender None relays Dan while any named sender speaks for itself.,
# ]
def compose(
    text: str,
    rules: bool,
    nnn: str | None,
    worker_reminder: bool = False,
    *,
    sender: str | None = None,
    under: str | None = None,
    reply: str | None = None,
    reminder: str | None = None,
    via: str | None = None,
    adds: str | None = None,
) -> str:
    """Compose one labelled message; never emits a shell-command reply clause."""
    _ = reply  # retained in signature only; [ap:58T8QP] forbids writing shell-command reply strings
    body = text
    if adds and adds.strip():
        label = ADDS_LABEL.format(nnn=nnn) if sender is None else ""
        body = f"{body.rstrip()}\n\n{label}{adds.strip()}"
    verb = "rules" if rules else WRITES
    through = f" via {via}" if via else ""
    if sender is None:
        prefix = f"Dan {verb}: "
        suffix = f"(relayed by Manager-Session-{nnn}{through})"
    else:
        prefix = f"{sender} {verb}" + (f", under {under}" if under else "") + ": "
        suffix = f"(from {sender}{through}, not Dan)"
    if worker_reminder:
        reminder_text = WORKER_REMINDER if reminder is None else reminder
        return f"{prefix}{body}\n\n{reminder_text}\n{suffix}"
    if "\n" in body:
        return f"{prefix}{body}\n\n{suffix}"
    return f"{prefix}{body} {suffix}"


def compose_manager(
    text: str,
    rules: bool,
    sender: str | None,
    reopen: str | None = None,
    *,
    label: str | None = None,
    reply: str | None = None,
    under: str | None = None,
    adds: str | None = None,
) -> str:
    """Compose a labelled Manager-addressed steer with zero shell-command reply strings."""
    _ = reply
    body = f"{reopen}\n\n{text}" if reopen else text
    if label:
        return compose(body, False, None, sender=label, reply=None, adds=adds)
    if rules and not under:
        return compose(body, True, sender, reply=None, adds=adds)
    return compose(body, rules, sender, sender=f"Manager-Session-{sender}", under=under, reply=None, adds=adds)


def build_parser() -> argparse.ArgumentParser:
    """Build the steer CLI for a new send or a standalone core mail resend."""
    ap = argparse.ArgumentParser(
        usage="oc.sh steer [program | --manager [T] | --sid S] --file F (--rules | --writes | --asks) [options]",
        description="Send one keyed steer or ask through Mail.send.",
        allow_abbrev=False,
    )
    ap.add_argument("program", nargs="?", default=None, help="program root [ap:P] (omit with --manager or --sid)")
    ap.add_argument(
        "--manager",
        metavar="TARGET",
        nargs="?",
        const="current",
        default=None,
        help="Manager route: bare/current/inbox -> role:inbox, desk -> role:desk, primary -> role:primary, or session id",
    )
    ap.add_argument("--file", help="UTF-8 steer text file ('-' = stdin); required for a new send")

    kind = ap.add_mutually_exclusive_group()
    kind.add_argument("--rules", action="store_true", help="ruling steer (kind='steer')")
    kind.add_argument("--writes", action="store_true", help="non-ruling steer (kind='steer')")
    kind.add_argument("--asks", action="store_true", help="question (kind='ask', defaults to delivery='queue')")

    ap.add_argument("--sid", default=None, help="explicit target session id")
    ap.add_argument("--key", metavar="K", default=None, help="caller-scoped idempotency key (steer:<caller>:<K>)")
    ap.add_argument("--queue", action="store_true", help="set delivery='queue' on every engine")
    ap.add_argument("--supersedes", metavar="M-N", default=None, help="root message id M-<n> this message replaces")
    ap.add_argument("--record", action="store_true", help="capture a Workflowy steer record")
    ap.add_argument("--socket", metavar="AP", default=None, help="explicit Anchor Point parent [ap:X] for --record")
    ap.add_argument("--wait", action="store_true", help="observe committed message state for up to --max seconds")
    ap.add_argument("--max", metavar="SEC", type=float, default=0.0, help="read-only observation budget for --wait")
    ap.add_argument(
        "--deliver-wait",
        metavar="SEC",
        type=float,
        default=None,
        help="read-only observation budget in seconds for committed message state",
    )
    ap.add_argument("--dry-run", action="store_true", help="validate and preview without capturing or writing")
    ap.add_argument("--force-context", action="store_true", help="override G7 land-by context refusal")
    ap.add_argument("--under", metavar="AP", default=None, help="with --rules: delegation handle [ap:X]")
    ap.add_argument("--adds-file", metavar="F", default=None, help="with --rules: sender's own reading ('-' = stdin)")
    ap.add_argument(
        "--follow-up",
        metavar="AP",
        default=None,
        help="with --rules: Dan's follow-up Anchor Point [ap:X] (opens body with 'follow-up [ap:X]:')",
    )
    ap.add_argument("--no-reminder", action="store_true", help="omit worker steers_received reminder")
    ap.add_argument("--desk", metavar="NNN", default=None, help="speak as Desk-NNN")
    ap.add_argument("--allocator", action="store_true", help="speak as Seat allocator")
    ap.add_argument("--tripwire", action="store_true", help="speak as attested Sentinel tripwire unit")

    ap.add_argument("--about", metavar="REF", default=None, help="structured message reference written to messages.ref (D4-12)")
    ap.add_argument("--resend", metavar="M-N", default=None, help="resolve not known mail through the Room resend producer")
    return ap


def _read_text(path_arg: str, label: str) -> str:
    if not isinstance(path_arg, str) or not path_arg.strip():
        raise ValueError(f"{label} must not be empty")
    if path_arg == "-":
        text = sys.stdin.read()
    else:
        text = Path(path_arg).read_text(encoding="utf-8")
    cleaned = text.strip()
    if not cleaned:
        raise ValueError(f"{label} must not be empty")
    return cleaned


def _capture_workflowy_steer(parent_ap: str, title: str, body: str) -> str:
    from oc_common import Workflowy

    async def _do() -> str:
        async with Workflowy() as wf:
            return await wf.call(
                "anchor",
                "point.capture",
                {
                    "parent_handle": parent_ap,
                    "name": title,
                    "content": body,
                    "ap_id": "auto",
                    "tags": [STEER_TAG],
                },
            )

    raw = asyncio.run(_do())
    cites = anchor_ids.find_ap_citations(raw or "")
    if not cites:
        raise RuntimeError(f"Workflowy capture did not return an Anchor Point handle ({raw!r})")
    return cites[0]


def _freeze_workflowy_steer(record_ap: str, basis_ref: str, by: str) -> None:
    from oc_common import Workflowy
    import oc_freeze

    async def _do() -> dict[str, Any]:
        async with Workflowy() as wf:
            return await oc_freeze.freeze(wf, [record_ap], basis="steer", basis_ref=basis_ref, by=by)

    reply = asyncio.run(_do())
    detail = reply.get("detail")
    if (
        oc_freeze.error_code(reply)
        or reply.get("success") is not True
        or not isinstance(detail, dict)
        or "refused" not in detail
        or not isinstance(detail["refused"], list)
        or detail["refused"]
    ):
        raise RuntimeError(f"node.freeze refused {record_ap}: {reply}")


def observe_message(
    room: Room,
    message_id: int,
    budget_s: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
    out: Callable[[str], Any] = print,
) -> int:
    """Bounded read-only observer over Room.message(message_id).state; never writes or resends."""
    deadline = clock() + max(0.0, float(budget_s))
    while True:
        ans = room.message(message_id)
        if not ans["ok"]:
            out(f"M-{message_id}: {ans.get('code')}: {ans.get('message')}")
            return EXIT_ATTENTION
        row = ans["data"]
        state = row["state"]
        if state == "passed":
            out(f"M-{message_id}: passed")
            return 0
        if state in ("returned", "not known"):
            why = f" ({row['returned_why']})" if row.get("returned_why") else ""
            out(f"M-{message_id}: {state}{why}")
            return EXIT_ATTENTION
        now = clock()
        if now >= deadline:
            out(f"M-{message_id}: {state} (observation budget ended)")
            return 2
        sleep(min(OBSERVE_POLL_S, max(0.0, deadline - now)))


def _read_only_tx(store: Store) -> Any:
    class _Cursor:
        def __init__(self, rows: list[Any]) -> None:
            self._rows = rows

        def fetchone(self) -> Any:
            return self._rows[0] if self._rows else None

    class _Tx:
        def execute(self, sql: str, args: Any = ()) -> _Cursor:
            return _Cursor(list(store.read(sql, args)))

    return _Tx()


# @beacon[
#   id=oc-steer@manager_admission,
#   slice_labels=opc-mail,opc-addressing,
#   kind=ast,
#   comment=Sole strictly read-only Manager-steer admission predicate (11-s11:103, S1 [ap:CGDE07], D4-24 (b) / packet-so-r20 A1, X-8 for oc_managers): evaluates (room, caller_id, target) over built Room + I-3 facts, permitting Manager self-sends with zero 'yourself' refusal, classifying role:primary and role=='manager_sub' callers as Managers while keeping manager_fork and attested units as non-Managers (keeping job:oc-tripwire 8000-char --asks cap), enforcing no_primary_holder / non_manager_rules / too_long / no_longer_current, and refusing target_closed on core-closed Manager rows (close_requested_at IS NOT NULL; D4-24 continuation cut by Dan [ap:CDRNX9]).,
# ]
def manager_admission(
    room: Room,
    caller_id: str,
    target: str | Mapping[str, Any],
    *,
    kind: str = "asks",
    text_len: int | None = None,
    attested_actor: bool = False,
) -> tuple[bool, str | None, str | None, str | None, str | None, bool]:
    """Return (allowed, code, why, instead, action, reopen) — strictly read-only.

    Reads ONLY the passed open `Room` (never writes, never starts a session, never scrapes
    Workflowy). Implements Unit 4 §11 (`11-s11:103`, X-8), Conductor -052 CQ-M2-4 (`[ap:S64B06]`),
    and LOCK amendment S1 (`[ap:CGDE07]` / Dan `[ap:JPPLWL]`): a Manager may send to itself with
    zero `yourself` refusal. `attested_actor` is a strict bool passed from the caller's own
    first-class attestation at the act (never inferred from `caller_id`'s prefix).
    """
    primary_ans = room.seat("role:primary")
    if not primary_ans.get("ok"):
        return (
            False,
            str(primary_ans.get("code") or "room_error"),
            str(primary_ans.get("message") or "failed to read role:primary seat"),
            None,
            None,
            False,
        )
    primary_data = primary_ans.get("data") or {}
    primary_id = primary_data.get("holder") if primary_data.get("status") == "held" else None
    if not isinstance(primary_id, str) or not primary_id:
        return (
            False,
            "no_primary_holder",
            "no session holds role:primary; launch a Manager primary first",
            None,
            None,
            False,
        )

    is_attested = bool(attested_actor)
    is_manager_caller = False
    if not is_attested:
        caller_ans = room.session(caller_id, live=False)
        if not caller_ans.get("ok"):
            code = "no_session_row" if caller_ans.get("code") == "not_found" else str(caller_ans.get("code") or "room_error")
            return (
                False,
                code,
                str(caller_ans.get("message") or f"caller session {caller_id!r} has no row"),
                None,
                None,
                False,
            )
        caller_row = caller_ans["data"]
        # Current or former role:primary holders and role == "manager_sub" sub-sessions
        # are Managers (D4-24 (b), packet-so-r20 A1); role == "manager_fork" stays non-Manager.
        is_manager_caller = (
            caller_row.get("seat") == "role:primary"
            or caller_row.get("role") == "manager_sub"
        )

    is_tripwire = is_attested and caller_id == "job:oc-tripwire"

    # Resolve target into either the role:primary seat sentinel or a Room.session row dict.
    target_row: Mapping[str, Any] | None = None
    if isinstance(target, Mapping):
        target_row = target
    elif target == "role:primary":
        target_row = None
    elif isinstance(target, str) and target.strip():
        t_ans = room.session(target.strip(), live=False)
        if not t_ans.get("ok"):
            code = "no_session_row" if t_ans.get("code") == "not_found" else str(t_ans.get("code") or "room_error")
            return (
                False,
                code,
                str(t_ans.get("message") or f"target session {target!r} has no row"),
                None,
                None,
                False,
            )
        target_row = t_ans["data"]
    else:
        return (False, "invalid_target", f"invalid Manager target {target!r}", None, None, False)

    # Current primary holder or role:primary seat (S1: Manager self-send admitted with zero 'yourself' refusal).
    if target_row is None or target_row.get("id") == primary_id:
        if is_manager_caller:
            return (True, None, None, None, "deliver", False)
        if is_tripwire:
            if kind != "asks":
                return (
                    False,
                    "non_manager_rules",
                    "job:oc-tripwire may send --asks only to the current primary",
                    None,
                    None,
                    False,
                )
            if text_len is not None and text_len > TRIPWIRE_CAP:
                return (
                    False,
                    "too_long",
                    f"job:oc-tripwire steer exceeds {TRIPWIRE_CAP} chars ({text_len})",
                    None,
                    None,
                    False,
                )
            return (True, None, None, None, "deliver", False)
        if kind != "asks":
            return (
                False,
                "non_manager_rules",
                "non-Manager callers may send --asks only to a Manager",
                None,
                None,
                False,
            )
        if text_len is not None and text_len > MANAGER_CAP:
            return (
                False,
                "too_long",
                f"non-Manager steer exceeds {MANAGER_CAP} chars ({text_len})",
                None,
                None,
                False,
            )
        return (True, None, None, None, "deliver", False)

    # Former role:primary holder.
    if target_row.get("seat") == "role:primary":
        if not is_manager_caller:
            return (
                False,
                "no_longer_current",
                f"{target_row.get('id')} is a former primary; current primary is {primary_id}",
                "current",
                None,
                False,
            )
        status_line = f"status: current primary is {primary_id}"
        if target_row.get("close_requested_at") is None:
            return (True, None, status_line, None, "deliver", False)
        return (
            False,
            "target_closed",
            f"session {target_row.get('id')} is closed; current primary is {primary_id}",
            "current",
            None,
            False,
        )

    # Non-primary session row (manager_sub sub-session or manager_fork quick fork).
    if is_tripwire:
        return (
            False,
            "no_longer_current",
            "job:oc-tripwire may address only the current role:primary holder or seat",
            "current",
            None,
            False,
        )
    if target_row.get("close_requested_at") is not None:
        return (
            False,
            "target_closed",
            f"session {target_row.get('id')} is closed",
            "current",
            None,
            False,
        )
    if is_manager_caller:
        return (True, None, None, None, "deliver", False)
    if kind != "asks":
        return (
            False,
            "non_manager_rules",
            "non-Manager callers may send --asks only",
            None,
            None,
            False,
        )
    if text_len is not None and text_len > MANAGER_CAP:
        return (
            False,
            "too_long",
            f"non-Manager steer exceeds {MANAGER_CAP} chars ({text_len})",
            None,
            None,
            False,
        )
    return (True, None, None, None, "deliver", False)


def _resolve_target(
    args: argparse.Namespace,
    room: Room,
) -> tuple[str | None, dict[str, Any] | None, str | None]:
    """Return (to, target_sess_row, refusal_message) using argument-only rules."""
    if args.manager is not None and args.program is not None:
        return None, None, "invalid_target: give a program root, --sid, or --manager (not both program and --manager)"
    if args.manager is not None and args.sid is not None:
        return None, None, "invalid_target: --manager names its own target; drop --sid"
    if args.manager is None and args.program is None and args.sid is None:
        return None, None, "invalid_target: give a program root [ap:P], --sid S, or --manager TARGET"

    if args.manager is not None:
        raw = str(args.manager).strip()
        low = raw.lower()
        if not low:
            return (
                None,
                None,
                "invalid_argument: --manager must not be empty or whitespace; "
                "omit its value for role:inbox or pass inbox|desk|primary|<session_id>",
            )
        if low in ("current", "inbox"):
            return "role:inbox", None, None
        if low == "desk":
            return "role:desk", None, None
        if low == "primary":
            return "role:primary", None, None
        if _MANAGER_NUMBER_RE.fullmatch(low):
            num = int(low)
            if num < 1:
                return (
                    None,
                    None,
                    f"invalid_argument: --manager number must be a positive integer, got {raw!r}",
                )
            by_num = room.seat_by_number("role:primary", num)
            if not by_num["ok"]:
                if by_num.get("code") == "not_found":
                    return (
                        None,
                        None,
                        f"not_found: no primary Manager session found for seat 'role:primary' number {num}",
                    )
                return None, None, f"{by_num.get('code')}: {by_num.get('message')}"
            row = by_num["data"]
            return row["id"], row, None
        if _MANAGER_SUB_RE.fullmatch(low):
            num_str, letter = low.split("-", 1)
            num = int(num_str)
            if num < 1:
                return (
                    None,
                    None,
                    f"invalid_argument: --manager number must be a positive integer, got {raw!r}",
                )
            by_num = room.seat_by_number("role:primary", num)
            if not by_num["ok"]:
                if by_num.get("code") == "not_found":
                    return (
                        None,
                        None,
                        f"not_found: no primary Manager session found for seat 'role:primary' number {num}",
                    )
                return None, None, f"{by_num.get('code')}: {by_num.get('message')}"
            parent_id = by_num["data"]["id"]
            target_label = f"{num:03d}-{letter}"
            open_match: dict[str, Any] | None = None
            closed_match: dict[str, Any] | None = None
            cursor: str | None = None
            seen_cursors: set[str] = set()
            while True:
                page = room.sessions_by_parent(
                    parent_id,
                    role="manager_sub",
                    limit=200,
                    cursor=cursor,
                    live=False,
                )
                if not isinstance(page, Mapping) or not page.get("ok"):
                    err = page.get("error") if isinstance(page, Mapping) else None
                    code = (
                        (page.get("code") if isinstance(page, Mapping) else None)
                        or (err.get("code") if isinstance(err, Mapping) else None)
                        or "room_error"
                    )
                    msg = (
                        (page.get("message") if isinstance(page, Mapping) else None)
                        or (err.get("message") if isinstance(err, Mapping) else None)
                        or f"Room.sessions_by_parent({parent_id!r}, role='manager_sub') failed"
                    )
                    return None, None, f"{code}: {msg}"
                for item in page.get("items") or ():
                    if item.get("label") == target_label:
                        if item.get("close_requested_at") is None:
                            if open_match is None:
                                open_match = item
                        elif closed_match is None:
                            closed_match = item
                if not page.get("has_more"):
                    break
                next_cursor = page.get("next_cursor")
                if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                    return (
                        None,
                        None,
                        f"cursor_stalled: Room.sessions_by_parent({parent_id!r}, role='manager_sub') "
                        f"signalled has_more with missing or stalled cursor ({next_cursor!r})",
                    )
                seen_cursors.add(next_cursor)
                cursor = next_cursor
            if open_match is not None:
                return open_match["id"], open_match, None
            if closed_match is not None:
                return (
                    None,
                    None,
                    f"target_closed: sub-session {target_label} ({closed_match['id']}) is closed",
                )
            return (
                None,
                None,
                f"no_session_labelled: no Manager sub-session of {parent_id} (primary {num}) "
                f"carries label {target_label!r}",
            )
        try:
            sid = vocab.parse_recipient(raw)
        except vocab.InvalidRecipient as err:
            return None, None, f"invalid_target: {err}"
        if sid in vocab.STANDING_SEATS or sid.startswith("program:"):
            return None, None, f"invalid_target: unexpected --manager value {raw!r}"
        sess_ans = room.session(sid, live=False)
        if not sess_ans["ok"]:
            if sess_ans.get("code") == "not_found":
                return None, None, f"no_session_row: session {sid!r} has no row"
            return None, None, f"{sess_ans.get('code')}: {sess_ans.get('message')}"
        return sid, sess_ans["data"], None

    if args.sid is not None:
        raw_sid = str(args.sid).strip()
        try:
            sid = vocab.parse_recipient(raw_sid)
        except vocab.InvalidRecipient as err:
            return None, None, f"invalid_target: {err}"
        if sid in vocab.STANDING_SEATS or sid.startswith("program:"):
            return None, None, f"invalid_target: --sid requires a bare session id, got {raw_sid!r}"
        sess_ans = room.session(sid, live=False)
        if not sess_ans["ok"]:
            if sess_ans.get("code") == "not_found":
                return None, None, f"no_session_row: session {sid!r} has no row"
            return None, None, f"{sess_ans.get('code')}: {sess_ans.get('message')}"
        return sid, sess_ans["data"], None

    raw_prog = str(args.program).strip()
    if raw_prog.startswith("program:"):
        try:
            return vocab.parse_recipient(raw_prog), None, None
        except vocab.InvalidRecipient as err:
            return None, None, f"invalid_target: {err}"
    try:
        parsed = anchor_ids.parse_handle(raw_prog)
    except ValueError:
        return None, None, f"invalid_target: program root must be an Anchor Point handle [ap:P], got {raw_prog!r}"
    if parsed.kind != "ap":
        return None, None, f"invalid_target: program root must be an Anchor Point handle [ap:P], got {raw_prog!r}"
    return f"program:{parsed.canonical}", None, None


def _compose_body(
    args: argparse.Namespace,
    text: str,
    adds_text: str | None,
    *,
    caller_id: str,
    caller_sess: Mapping[str, Any] | None,
    under_ap: str | None,
    follow_up_ap: str | None = None,
) -> str:
    body = close_relayed_ask(text)
    if follow_up_ap is not None:
        if not re.match(rf"^\s*follow-up\s+{re.escape(follow_up_ap)}\s*:", body, re.I):
            body = f"follow-up {follow_up_ap}: {body}"
    if getattr(args, "tripwire", False):
        return compose(body, False, None, sender=TRIPWIRE_SENDER, reply=None, adds=adds_text)
    if getattr(args, "allocator", False):
        return compose(body, False, None, sender=ALLOCATOR_SENDER, reply=None, adds=adds_text)
    if getattr(args, "desk", None) is not None:
        desk_label = f"Desk-{int(args.desk):03d}"
        return compose(body, bool(args.rules), None, sender=desk_label, under=under_ap, reply=None, adds=adds_text)

    if (
        caller_sess is not None
        and caller_sess.get("seat") == "role:primary"
        and type(caller_sess.get("seat_number")) is int
    ):
        nnn = f"{caller_sess['seat_number']:03d}"
        if args.rules and under_ap is None:
            return compose(body, True, nnn, sender=None, reply=None, adds=adds_text)
        return compose(
            body,
            bool(args.rules),
            nnn,
            sender=f"Manager-Session-{nnn}",
            under=under_ap,
            reply=None,
            adds=adds_text,
        )

    sender_label = f"session {caller_id}"
    return compose(body, bool(args.rules), None, sender=sender_label, under=under_ap, reply=None, adds=adds_text)


def _format_receipt(row: Mapping[str, Any]) -> str:
    rec = f" · record {row['record']}" if row.get("record") else ""
    return f"M-{row['id']} · to={row['to']} · kind={row['kind']} · delivery={row['delivery']} · state={row['state']}{rec}"


def _neon_delivery_visibility_note(room: Room, row: Mapping[str, Any]) -> str | None:
    """Read-only Room check reporting queued Neon turn-boundary delivery or direct already-closed targets."""
    to_addr = row.get("to")
    if not isinstance(to_addr, str) or not to_addr:
        return None
    mid = row.get("id")
    msg_state = row.get("state")
    is_seat = to_addr in vocab.STANDING_SEATS or to_addr.startswith("program:")
    if is_seat:
        if msg_state != "waiting":
            return None
        seat_ans = room.seat(to_addr)
        if not isinstance(seat_ans, Mapping) or not seat_ans.get("ok"):
            return None
        seat_data = seat_ans.get("data") or {}
        holder_id = seat_data.get("holder")
        if not isinstance(holder_id, str) or not holder_id or seat_data.get("engine") != "antigravity":
            return None
        live_ans = room.session(holder_id, live=True)
        if not isinstance(live_ans, Mapping) or not live_ans.get("ok"):
            return None
        sess = live_ans.get("data") or {}
        if sess.get("close_requested_at") is None and sess.get("turn") == "prompt open":
            return (
                f"⚠️ neon_prompt_open: M-{mid} to {to_addr} (current holder {holder_id}) is queued for the next "
                "turn boundary (self-close guarded by waiting_mail_pending; not delivered mid-turn)"
            )
        return None

    base_ans = room.session(to_addr, live=False)
    if not isinstance(base_ans, Mapping) or not base_ans.get("ok"):
        return None
    base_sess = base_ans.get("data") or {}
    if base_sess.get("close_requested_at") is not None:
        if msg_state == "waiting":
            return (
                f"⚠️ target_closed: direct target {to_addr} already has close requested; "
                f"M-{mid} is waiting and will be returned session_closed"
            )
        if msg_state == "returned":
            why = row.get("returned_why") or "returned"
            return (
                f"⚠️ target_closed: direct target {to_addr} already has close requested; "
                f"M-{mid} is returned ({why})"
            )
        return None

    if base_sess.get("engine") != "antigravity" or msg_state != "waiting":
        return None
    live_ans = room.session(to_addr, live=True)
    if not isinstance(live_ans, Mapping) or not live_ans.get("ok"):
        return None
    sess = live_ans.get("data") or {}
    if sess.get("close_requested_at") is None and sess.get("turn") == "prompt open":
        return (
            f"⚠️ neon_prompt_open: M-{mid} to {to_addr} is queued for the next turn boundary "
            "(self-close guarded by waiting_mail_pending; not delivered mid-turn)"
        )
    return None


def _observe_if_requested(
    args: argparse.Namespace,
    room: Room,
    message_id: int,
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], Any],
    out: Callable[[str], Any],
) -> int:
    if getattr(args, "wait", False):
        raw_max = getattr(args, "max", 0.0)
        budget = 0.0 if raw_max is None else float(raw_max)
        return observe_message(room, message_id, budget, clock=clock, sleep=sleep, out=out)
    deliver_wait = getattr(args, "deliver_wait", None)
    if deliver_wait is not None:
        return observe_message(room, message_id, float(deliver_wait), clock=clock, sleep=sleep, out=out)
    return 0


def _run_impl(
    args: argparse.Namespace,
    *,
    text_override: str | None = None,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    capture: Callable[[str, str, str], str] | None = None,
    freeze: Callable[[str, str, str], Any] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
    out: Callable[[str], Any] = print,
    err_out: Callable[[str], Any] | None = None,
) -> int:
    def _err(msg: str) -> None:
        if err_out is not None:
            err_out(msg)
        else:
            print(msg, file=sys.stderr)

    if getattr(args, "resend", None) is not None:
        import oc_room

        owned_store = Store.open(create=False) if store is None else None
        try:
            room = Room.over(owned_store if owned_store is not None else store)
            answer = oc_room.resolve_mail(room, args.resend, "resend", env=env)
        except (StateRefused, IdentityRefused) as exc:
            _err(f"REFUSED: {exc}")
            return EXIT_ATTENTION
        except ValueError as exc:
            _err(f"REFUSED: invalid_argument: {exc}")
            return EXIT_CLI_REFUSED
        finally:
            if owned_store is not None:
                owned_store.close()
        out(oc_room.present(answer, "mail"))
        return 0

    if not (args.rules or args.writes or args.asks):
        _err("REFUSED: invalid_argument: one of --rules, --writes, or --asks is required")
        return EXIT_CLI_REFUSED

    under_ap: str | None = None
    raw_under = getattr(args, "under", None)
    if raw_under is not None:
        if not isinstance(raw_under, str) or not raw_under.strip():
            _err("REFUSED: invalid_argument: --under must not be empty")
            return EXIT_CLI_REFUSED
        if not args.rules:
            _err("REFUSED: invalid_argument: --under requires --rules")
            return EXIT_CLI_REFUSED
        try:
            under_ap = vocab.parse_record_ap(raw_under)
        except vocab.InvalidEnvelope as exc:
            _err(f"REFUSED: invalid_argument: --under: {exc}")
            return EXIT_CLI_REFUSED

    follow_up_ap: str | None = None
    raw_follow_up = getattr(args, "follow_up", None)
    if raw_follow_up is not None:
        if not isinstance(raw_follow_up, str) or not raw_follow_up.strip():
            _err("REFUSED: invalid_argument: --follow-up must not be empty")
            return EXIT_CLI_REFUSED
        if not args.rules:
            _err("REFUSED: invalid_argument: --follow-up requires --rules")
            return EXIT_CLI_REFUSED
        try:
            follow_up_ap = vocab.parse_record_ap(raw_follow_up.strip())
        except vocab.InvalidEnvelope as exc:
            _err(f"REFUSED: invalid_argument: --follow-up: {exc}")
            return EXIT_CLI_REFUSED

    supersedes_id: int | None = None
    if getattr(args, "supersedes", None) is not None:
        try:
            supersedes_id = vocab.parse_message_id(args.supersedes)
        except vocab.InvalidEnvelope as exc:
            _err(f"REFUSED: invalid_argument: {exc}")
            return EXIT_CLI_REFUSED

    if args.manager is not None and (not isinstance(args.manager, str) or not args.manager.strip()):
        _err(
            "REFUSED: invalid_argument: --manager must not be empty or whitespace; "
            "omit its value for role:inbox or pass inbox|desk|primary|<session_id>"
        )
        return EXIT_CLI_REFUSED

    if args.sid is not None and (not isinstance(args.sid, str) or not args.sid.strip()):
        _err("REFUSED: invalid_argument: --sid must not be empty")
        return EXIT_CLI_REFUSED

    if args.program is not None and (not isinstance(args.program, str) or not args.program.strip()):
        _err("REFUSED: invalid_argument: program must not be empty")
        return EXIT_CLI_REFUSED

    desk_number: int | None = None
    if getattr(args, "desk", None) is not None:
        raw_desk = str(args.desk).strip()
        if not (raw_desk.isascii() and raw_desk.isdigit()):
            _err(f"REFUSED: invalid_argument: --desk requires a number, got {args.desk!r}")
            return EXIT_CLI_REFUSED
        desk_number = int(raw_desk)

    speaker_flags = [
        flag
        for flag, active in (
            ("--desk", desk_number is not None),
            ("--allocator", bool(getattr(args, "allocator", False))),
            ("--tripwire", bool(getattr(args, "tripwire", False))),
        )
        if active
    ]
    if len(speaker_flags) > 1:
        _err(f"REFUSED: invalid_argument: speaker flags are mutually exclusive ({', '.join(speaker_flags)})")
        return EXIT_CLI_REFUSED

    if text_override is None and (not isinstance(args.file, str) or not args.file.strip()):
        _err("REFUSED: invalid_argument: --file must not be empty")
        return EXIT_CLI_REFUSED

    raw_adds_file = getattr(args, "adds_file", None)
    if raw_adds_file is not None:
        if not isinstance(raw_adds_file, str) or not raw_adds_file.strip():
            _err("REFUSED: invalid_argument: --adds-file must not be empty")
            return EXIT_CLI_REFUSED
        if raw_adds_file == args.file == "-" and text_override is None:
            _err("REFUSED: invalid_argument: --file and --adds-file cannot both read stdin")
            return EXIT_CLI_REFUSED

    raw_key = getattr(args, "key", None)
    if raw_key is not None and (not isinstance(raw_key, str) or not raw_key.strip()):
        _err("REFUSED: invalid_argument: --key must not be empty")
        return EXIT_CLI_REFUSED

    about_ref: str | None = None
    raw_about = getattr(args, "about", None)
    if raw_about is not None:
        if not isinstance(raw_about, str) or not raw_about.strip():
            _err("REFUSED: invalid_argument: --about must not be empty")
            return EXIT_CLI_REFUSED
        about_ref = raw_about.strip()

    explicit_socket_ap: str | None = None
    raw_socket = getattr(args, "socket", None)
    if raw_socket is not None:
        if not isinstance(raw_socket, str) or not raw_socket.strip():
            _err("REFUSED: invalid_argument: --socket must not be empty")
            return EXIT_CLI_REFUSED
        try:
            explicit_socket_ap = vocab.parse_record_ap(raw_socket)
        except vocab.InvalidEnvelope as exc:
            _err(f"REFUSED: invalid_argument: --socket: {exc}")
            return EXIT_CLI_REFUSED

    # 1. Resolve caller strictly by I-3 BEFORE any capture or write.
    attested_actor = False
    act: str | None = None
    is_tripwire_flag = bool(getattr(args, "tripwire", False))
    if is_tripwire_flag:
        try:
            unit_kind, bare_unit = identity.attested_unit(environ=env)
        except IdentityRefused as exc:
            _err(f"REFUSED: {exc.code}: {exc.message}")
            return EXIT_ATTENTION
        caller_id = f"{unit_kind}:{bare_unit}"
        if caller_id != "job:oc-tripwire":
            _err(
                f"REFUSED: unauthorized_tripwire: --tripwire is restricted to job:oc-tripwire, "
                f"got {caller_id!r}"
            )
            return EXIT_ATTENTION
        if not args.asks:
            _err("REFUSED: non_manager_rules: --tripwire requires --asks (refuses --rules and --writes)")
            return EXIT_CLI_REFUSED
        attested_actor = True
        act = "notice"
    else:
        try:
            caller_id = identity.session_identity(env)
        except IdentityRefused as exc:
            _err(f"REFUSED: {exc.code}: {exc.message}")
            return EXIT_ATTENTION

    owned_store: Store | None = None
    if store is None:
        owned_store = Store.open()
        cur_store = owned_store
    else:
        cur_store = store

    try:
        room = Room.over(cur_store)

        if not attested_actor:
            try:
                state_sessions.check_caller(_read_only_tx(cur_store), None, env)
            except StateRefused as exc:
                _err(f"REFUSED: {exc}")
                return EXIT_ATTENTION

        # 2. Keyed-retry pre-check FIRST (before any capture or send).
        if raw_key is not None:
            try:
                full_key = vocab.namespace_key("steer", caller_id, raw_key)
            except vocab.InvalidEnvelope as exc:
                _err(f"REFUSED: invalid_argument: --key: {exc}")
                return EXIT_CLI_REFUSED
            hit = room.message_by_key(full_key)
            if hit["ok"]:
                existing = hit["data"]
                out(_format_receipt(existing))
                vis_note = _neon_delivery_visibility_note(room, existing)
                if vis_note is not None:
                    out(vis_note)
                return _observe_if_requested(args, room, int(existing["id"]), clock=clock, sleep=sleep, out=out)
            if hit.get("code") != "not_found":
                _err(f"REFUSED: {hit.get('code')}: {hit.get('message')}")
                return EXIT_ATTENTION
        else:
            full_key = f"steer:{caller_id}:{uuid.uuid4().hex}"

        # 3. Argument-only target resolution (no classifier, no fallback, no self-send refusal).
        to, target_sess, target_err = _resolve_target(args, room)
        if target_err is not None or to is None:
            _err(f"REFUSED: {target_err}")
            return EXIT_CLI_REFUSED

        # 3b. Read I-3 caller's session row and enforce held-seat speaker flags (--desk NNN, --allocator).
        caller_sess: dict[str, Any] | None = None
        if not attested_actor:
            c_ans = room.session(caller_id, live=False)
            if not c_ans["ok"]:
                _err(f"REFUSED: {c_ans.get('code')}: {c_ans.get('message')}")
                return EXIT_ATTENTION
            caller_sess = c_ans["data"]

        if desk_number is not None:
            if (
                caller_sess is None
                or caller_sess.get("holds_seat") is not True
                or caller_sess.get("seat") != "role:desk"
                or type(caller_sess.get("seat_number")) is not int
                or caller_sess["seat_number"] != desk_number
            ):
                held_seat = caller_sess.get("seat") if caller_sess is not None else None
                held_flag = caller_sess.get("holds_seat") if caller_sess is not None else None
                held_num = caller_sess.get("seat_number") if caller_sess is not None else None
                _err(
                    f"REFUSED: speaker_not_held: --desk {desk_number} requires caller {caller_id} to hold "
                    f"role:desk with seat_number={desk_number} "
                    f"(recorded: seat={held_seat!r}, holds_seat={held_flag!r}, seat_number={held_num!r})"
                )
                return EXIT_CLI_REFUSED

        if getattr(args, "allocator", False):
            if (
                caller_sess is None
                or caller_sess.get("holds_seat") is not True
                or caller_sess.get("seat") != "role:allocator"
            ):
                held_seat = caller_sess.get("seat") if caller_sess is not None else None
                held_flag = caller_sess.get("holds_seat") if caller_sess is not None else None
                _err(
                    f"REFUSED: speaker_not_held: --allocator requires caller {caller_id} to hold "
                    f"role:allocator (recorded: seat={held_seat!r}, holds_seat={held_flag!r})"
                )
                return EXIT_CLI_REFUSED

        # 4. Kind and delivery: --asks always delivery='queue'; --queue sets delivery='queue' on every engine.
        if args.asks:
            kind = "ask"
            delivery = "queue"
        else:
            kind = "steer"
            delivery = "queue" if args.queue else "steer"

        # 5. Read message text and enforce read-only Manager-steer / --tripwire admission before G7, capture, or write.
        try:
            raw_text = text_override.strip() if text_override is not None else _read_text(args.file, "--file")
            if not raw_text:
                raise ValueError("steer text must not be empty")
            adds_text = _read_text(raw_adds_file, "--adds-file") if raw_adds_file is not None else None
        except (OSError, ValueError) as exc:
            _err(f"REFUSED: invalid_argument: {exc}")
            return EXIT_CLI_REFUSED

        if is_tripwire_flag:
            if to != "role:primary" and target_sess is None:
                _err(
                    "REFUSED: tripwire_target_not_primary: --tripwire may address only role:primary "
                    f"or the current role:primary holder, got {to!r}"
                )
                return EXIT_CLI_REFUSED
            if len(raw_text) > TRIPWIRE_CAP:
                _err(
                    f"REFUSED: too_long: job:oc-tripwire steer exceeds {TRIPWIRE_CAP} chars ({len(raw_text)})"
                )
                return EXIT_CLI_REFUSED

        is_manager_target = to == "role:primary" or (
            target_sess is not None
            and (target_sess.get("seat") == "role:primary" or target_sess.get("role") == "manager_sub")
        )
        if is_manager_target or is_tripwire_flag:
            admit_kind = "asks" if args.asks else ("rules" if args.rules else "writes")
            allowed, code, why, instead, action, _reopen = manager_admission(
                room,
                caller_id,
                target_sess if target_sess is not None else to,
                kind=admit_kind,
                text_len=len(raw_text),
                attested_actor=attested_actor,
            )
            if not allowed:
                instead_suffix = f" (instead: {instead})" if instead else ""
                _err(f"REFUSED: {code}: {why}{instead_suffix}")
                return EXIT_ATTENTION if code == "no_primary_holder" else EXIT_CLI_REFUSED
            if why:
                out(why)

        # 6. Single-session G7 context guard via oc_ask's one body (not known never refuses).
        if target_sess is not None:
            try:
                oc_ask.context_guard(
                    to,
                    oc_ask.context_reading(session=target_sess),
                    force=bool(getattr(args, "force_context", False)),
                    out=out,
                )
            except oc_ask.Refused as exc:
                _err(f"REFUSED: {exc}")
                for line in exc.after:
                    _err(line)
                return EXIT_ATTENTION

        message = _compose_body(
            args,
            raw_text,
            adds_text,
            caller_id=caller_id,
            caller_sess=caller_sess,
            under_ap=under_ap,
            follow_up_ap=follow_up_ap,
        )

        if getattr(args, "dry_run", False):
            out(f"STEER (dry-run) → {to} · kind={kind} · delivery={delivery} · key={full_key}")
            out(message)
            return 0

        # 7. Optional --record capture (no legacy kind tag; zero home fallback; D4-11).
        record_ap: str | None = None
        if getattr(args, "record", False):
            if explicit_socket_ap is not None:
                parent_ap = explicit_socket_ap
            elif target_sess is not None:
                raw_parent = target_sess.get("socket")
                parent_ap = raw_parent.strip() if isinstance(raw_parent, str) else ""
                if not parent_ap:
                    _err(f"REFUSED: socket_not_recorded: target {to} has no recorded socket; pass --socket [ap:X]")
                    return EXIT_ATTENTION
            elif to in vocab.STANDING_SEATS:
                raw_parent = caller_sess.get("socket") if caller_sess is not None else None
                parent_ap = raw_parent.strip() if isinstance(raw_parent, str) else ""
                if not parent_ap:
                    _err(f"REFUSED: socket_not_recorded: caller {caller_id} has no recorded socket; pass --socket [ap:X]")
                    return EXIT_ATTENTION
            else:
                program_ap = to.removeprefix("program:")
                p_ans = room.program(program_ap, live=False)
                if not p_ans.get("ok"):
                    _err(f"REFUSED: {p_ans.get('code')}: {p_ans.get('message')}")
                    return EXIT_ATTENTION
                raw_parent = (p_ans.get("data") or {}).get("notes_ap")
                parent_ap = raw_parent.strip() if isinstance(raw_parent, str) else ""
                if not parent_ap:
                    _err(
                        f"REFUSED: working_notes_not_recorded: program {program_ap} has no recorded working notes "
                        f"(notes_ap); pass --socket [ap:X]"
                    )
                    return EXIT_ATTENTION

            first_line = " ".join(raw_text.splitlines()[0].split())[:60].rstrip()
            title = f"📨 Steer · {first_line}"
            rec_body = f"# {title}\n\n*Sent by `{caller_id}` → `{to}` via `oc.sh steer`*\n\n{message}\n"
            try:
                raw_ap = (
                    capture(parent_ap, title, rec_body)
                    if capture is not None
                    else _capture_workflowy_steer(parent_ap, title, rec_body)
                )
                record_ap = vocab.parse_record_ap(raw_ap)
            except (RuntimeError, OSError, vocab.InvalidEnvelope) as exc:
                _err(f"REFUSED: capture_failed: {exc}")
                return EXIT_ATTENTION

        # 8. Single Mail.send commit + loud writer-at-the-act freeze (D4-17).
        try:
            row, created = Mail(cur_store).send(
                kind=kind,
                body=message,
                key=full_key,
                to=to,
                delivery=delivery,
                record=record_ap,
                supersedes=supersedes_id,
                wake=None,
                ref=about_ref,
                env=env,
                attested_actor=attested_actor,
                act=act,
            )
        except (StateRefused, vocab.MailError) as exc:
            _err(f"REFUSED: {exc}")
            return EXIT_ATTENTION

        if record_ap is not None:
            if not created:
                out(f"{_format_receipt(row)} · deduplicated; orphan record {record_ap} not frozen")
                vis_note = _neon_delivery_visibility_note(room, row)
                if vis_note is not None:
                    out(vis_note)
                return _observe_if_requested(args, room, int(row["id"]), clock=clock, sleep=sleep, out=out)
            basis_ref = f"M-{row['id']}"
            try:
                if freeze is not None:
                    freeze(record_ap, basis_ref, caller_id)
                else:
                    _freeze_workflowy_steer(record_ap, basis_ref, caller_id)
            except (RuntimeError, OSError) as exc:
                _err(f"FREEZE_FAILED: M-{row['id']} committed, record {record_ap} NOT frozen: {exc}")
                return EXIT_FREEZE_FAILED

        out(_format_receipt(row))
        vis_note = _neon_delivery_visibility_note(room, row)
        if vis_note is not None:
            out(vis_note)
        return _observe_if_requested(args, room, int(row["id"]), clock=clock, sleep=sleep, out=out)
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=oc_steer@run,
#   slice_labels=opc-basic,opc-mail,opc-addressing,
#   kind=ast,
#   comment=Single 4a+U4-P9+M2+M4+AOSNVP oc.sh steer execution path: --resend calls oc_room.resolve_mail once and reports its Room state and returned reason without sending or waiting; wires --about REF into messages.ref (D4-12), --manager NNN via Room.seat_by_number('role:primary', int(NNN)), and --manager NNN-x via paged Room.sessions_by_parent(P, role='manager_sub') (matching label f'{int(NNN):03d}-{x.lower()}', refusing target_closed/no_session_labelled/cursor_stalled; D4-24 (b) / packet-so-r20 A1), resolves caller by I-3, enforces --tripwire unconditionally (strictly job:oc-tripwire, --asks only, current role:primary only, <=8000 chars), supports kept --follow-up [ap:X] with --rules (composing follow-up [ap:X]:), pre-checks Room.message_by_key before capture, resolves target strictly by argument, validates --desk NNN and --allocator speaker flags against held I-3 seats and seat_number, enforces read-only manager_admission for Manager targets (role:primary and manager_sub; S1 self-send admitted; manager_sub callers are Managers while manager_fork stays non-Manager; core-closed Manager rows refused target_closed), runs G7 context guard via oc_ask.context_reading/context_guard on direct session targets, files --record under --socket or one locked home per target kind with zero fallthrough, commits one Mail.send row (wake=None so F6 X14 schedules role:inbox/role:desk; delivery='queue' for --asks or --queue on every engine), freezes newly committed (created=True) records loudly via node.freeze (EXIT_FREEZE_FAILED=6 on refusal/failure; skipped with orphan handle printed on created=False Window C), reports read-only Room neon_prompt_open / direct target_closed visibility after commit and on keyed-retry hits without refusing close_on_done=1 or adding a deliverer, and runs the read-only state observer only for new sends when requested.,
# ]
def run(
    args: argparse.Namespace,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    capture: Callable[[str, str, str], str] | None = None,
    freeze: Callable[[str, str, str], Any] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
) -> int:
    """Send one steer or resolve one not known message through Room; return its CLI exit code."""
    return _run_impl(args, store=store, env=env, capture=capture, freeze=freeze, clock=clock, sleep=sleep)


# @beacon[
#   id=oc_steer@run_manager,
#   slice_labels=opc-basic,opc-manager,opc-addressing,
#   kind=ast,
#   comment=Async compatibility wrapper retained for oc_claude_accounts.py: forwards directly through the rebuilt 4a+U4-P9 Mail.send path with zero legacy manager_state/steer_rule or self-send refusal.,
# ]
async def run_manager(
    args: argparse.Namespace,
    text: str,
    handle: str = "current",
    *,
    who: dict[str, Any] | None = None,
    stamp: tuple[str, str] | None = None,
    state: dict[str, Any] | None = None,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    capture: Callable[[str, str, str], str] | None = None,
    freeze: Callable[[str, str, str], Any] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
) -> int:
    """Async compatibility entrypoint forwarding Manager steers through the 4a+U4-P9 Mail.send path."""
    _ = (who, stamp, state)
    forwarded = argparse.Namespace(**vars(args))
    forwarded.manager = handle
    return _run_impl(
        forwarded,
        text_override=text,
        store=store,
        env=env,
        capture=capture,
        freeze=freeze,
        clock=clock,
        sleep=sleep,
    )


def main(argv: list[str] | None = None) -> None:
    ap = build_parser()
    args = ap.parse_args(argv)
    sys.exit(run(args))


if __name__ == "__main__":
    main()
