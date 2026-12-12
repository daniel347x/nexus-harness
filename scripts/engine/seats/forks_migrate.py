"""Quarantined one-time importer for pre-cutover Manager fork receipts (Tail Packet 3 · `T3-P3a`).

A Manager fork that reported before the seats fork lane landed carries its receipt only as prose in its committed
final assistant message. This module is the one place those legacy shapes are read: the receipt Anchor Point, the
``ROUTE:`` tokens, the ``RING: NOW | AT END`` preference and the ``Programs:`` bullets. It is quarantined on purpose —
no live path re-parses a receipt, and every read goes through the runtime's own committed store with zero model calls
and zero waits.

``import_inflight`` discovers the reachable Manager-fork cohort from an honest read of the session index (the same
one-time-migrator allowance ``tenures_backfill.py`` holds for its own backfill; it imports no engine package and
writes no table outside ``seats.forks``), classifies each fork into exactly one cohort — already imported, still
running, settled, crashed without a report, or unsettled — and imports the unsettled ones in ONE transaction, or
writes nothing at all. A second run is a clean no-op.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Mapping, Sequence

from ..store import Store
from .forks import SeatsForkError, ensure as ensure_forks
from anchor_ids import find_ap_citations, parse_handle
from manager_session_ids import parse_manager_session
from session_ids import parse_session_id
import seat_roles

_ATTENTION_PHASES = ("attention", "gone")
_FALLBACK_LIVE_PHASES = frozenset({"starting", "running", "waiting", "recovering"})
_CANONICAL_VERBS = ("engaged", "resumed", "created", "declined", "none")
_CREATED_VERBS = ("launched", "started", "opened")
_RESUMED_VERBS = ("reopened",)
_DECLINED_VERBS = ("refused", "rejected")

# The legacy prose grammar lives here alone; nothing outside this module may read a receipt as text.
_RING_LINE = re.compile(r"^\s*RING:\s*(NOW|AT\s+END)(?:\s*[·—–-]\s*(.*))?$", re.IGNORECASE)
_PROGRAMS_HEADER = re.compile(r"^Programs:[ \t]*$", re.IGNORECASE)
_PROGRAMS_BULLET = re.compile(r"^\s*[-*]\s+(.+)$")
_ROUTE_LINE = re.compile(r"^\s*ROUTE:\s*(.+)$", re.IGNORECASE)
_HUMAN_PAGE = re.compile(r"For the human\s*(?:→|->)\s*(\[ap:[A-Za-z0-9]+\])", re.IGNORECASE)
_WORKER_LINE = re.compile(r"^\s*Worker:\s*(.+)$", re.IGNORECASE)
_WORKER_SESSION = re.compile(r"\(\s*((?:cc-|ses_|agy-)[A-Za-z0-9:._/-]+)\s*\)")
_MANAGER_ORDINAL = re.compile(r"Manager-Session-(\d+)(?:-([a-z]))?")
_FORKLIFT_LINE = re.compile(r"forklift of", re.IGNORECASE)


class ForkStillRunning(SeatsForkError):
    """A discovered fork is still live: the cutover may not run while its doorbell is open; nothing was written."""


class UnparseableForkReceipt(SeatsForkError):
    """A settled-looking fork's final message cannot be mapped onto the schema; nothing was written."""


class ForkSourceUnavailable(SeatsForkError):
    """A fork's native store cannot be read, so its receipt cannot be established; nothing was written."""


def _json(value: Any) -> Any:
    """One stored JSON value, decoded when it is text; anything undecodable is None."""
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except ValueError:
        return None


def _facts(row: Mapping[str, Any]) -> dict[str, Any]:
    """A session row's stored facts table, or an empty one."""
    value = _json(row.get("facts"))
    return value if isinstance(value, dict) else {}


def _labels(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The launch labels a row carries: ``labels``, else ``metadata``, else the card's own labels."""
    for key in ("labels", "metadata"):
        value = facts.get(key)
        if isinstance(value, dict) and value:
            return value
    card = facts.get("card1")
    if isinstance(card, dict) and isinstance(card.get("labels"), dict):
        return card["labels"]
    return {}


def _card1(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """The row's card/1 document, or None."""
    value = facts.get("card1")
    return value if isinstance(value, dict) else None


def _session_rows(store: Store) -> list[dict[str, Any]]:
    """Every indexed session row, oldest first; a store without the index simply has no cohort."""
    if not store.table_exists("meta_sessions"):
        return []
    return [dict(row) for row in store.read("SELECT * FROM meta_sessions ORDER BY created ASC, id ASC")]


def _candidates(rows: Sequence[Mapping[str, Any]], fork_sessions: Sequence[str] | None,
                cutoff: float) -> tuple[list[dict[str, Any]], list[str]]:
    """The Manager-fork rows this run may import, and any explicitly named session that has no row."""
    if fork_sessions:
        by_id = {row.get("id"): row for row in rows if isinstance(row.get("id"), str)}
        ordered: list[dict[str, Any]] = []
        missing: list[str] = []
        for raw in fork_sessions:
            sid = str(raw)
            row = by_id.get(sid)
            if row is None:
                missing.append(sid)
            else:
                ordered.append(dict(row))
        return ordered, missing
    picked: list[dict[str, Any]] = []
    for row in rows:
        labels = _labels(_facts(row))
        kind = row.get("kind") or labels.get("kind")
        if not (kind == "manager_fork" or labels.get("fork_source") == "manager"
                or labels.get("kind") == "manager_fork"):
            continue
        created = row.get("created")
        if created is not None:
            try:
                if float(created) < cutoff:
                    continue
            except (TypeError, ValueError):
                pass
        picked.append(dict(row))
    return picked, []


def _live_phases() -> frozenset[str]:
    """The card phases that mean a session is live, read from the one card module (a safe fallback when absent)."""
    try:
        import session_card

        return frozenset(session_card.LIVE_PHASES)
    except Exception:
        return _FALLBACK_LIVE_PHASES


def _live_fork_ids(store: Store, candidates: Sequence[Mapping[str, Any]]) -> set[str]:
    """Ask the live Manager-fork reader once per reachable Manager for the forks it still counts; read-only."""
    try:
        import oc_seat
    except Exception:
        return set()
    managers: list[str] = []
    for row in candidates:
        labels = _labels(_facts(row))
        for value in (labels.get("forked_from"), row.get("parent")):
            if isinstance(value, str) and value.startswith(("cc-", "ses_", "agy-")) and value not in managers:
                managers.append(value)
    found: set[str] = set()
    for manager in managers:
        try:
            live = oc_seat.live_manager_forks(None, manager)
        except Exception:
            continue
        for item in live or ():
            if isinstance(item, str):
                found.add(item)
            elif isinstance(item, Mapping):
                sid = item.get("id") or item.get("session_id") or item.get("execution_id")
                if sid:
                    found.add(str(sid))
    return found


def _fork_ended_at(row: Mapping[str, Any], card: Mapping[str, Any] | None) -> float:
    """The fork's terminal turn time: ``ended_at`` only exists on an ended row, so ``phase_at`` is the honest anchor."""
    for key in ("ended_at", "phase_at", "recency"):
        value = row.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value:
            return float(value)
    if isinstance(card, Mapping):
        value = card.get("updated_at")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value:
            return float(value)
    return 0.0


def _outcome(card: Mapping[str, Any] | None) -> str | None:
    """The card's terminal episode outcome, or None."""
    if not isinstance(card, Mapping):
        return None
    episode = card.get("episode")
    return episode.get("outcome") if isinstance(episode, Mapping) else None


def _fork_doorbell(body: Any) -> bool:
    """Whether one watch row is a fork doorbell: a doorbell mirror that has not been handed over."""
    document = _json(body)
    return isinstance(document, dict) and document.get("doorbell") is True and not document.get("handed_over")


def _is_settled(store: Store, sid: str, labels: Mapping[str, Any], phase: str, ended: float) -> bool:
    """Whether a fork already settled: a finished foreground fork, or a fork doorbell rung at its end (Tower note 3)."""
    if str(labels.get("fork_mode") or "") == "foreground" and phase == "done":
        return True
    if not store.table_exists("sb_watches"):
        return False
    rows = [dict(row) for row in store.read(
        "SELECT state, closed_at, body, rule, mode FROM sb_watches WHERE target = ?", (sid,))]
    closed_after = False
    open_mirror = False
    open_claim = False
    for row in rows:
        state = row.get("state")
        document = _json(row.get("body"))
        if not isinstance(document, dict):
            document = {}
        mirror = row.get("rule") == "doorbell" and row.get("mode") == "mirror"
        if mirror and state != "closed":
            open_mirror = True
        if state != "closed":
            claim = document.get("claim")
            if isinstance(claim, Mapping) and claim.get("by") == "forklift":
                open_claim = True
            continue
        if not mirror or not _fork_doorbell(row.get("body")):
            continue
        closed_at = row.get("closed_at")
        if isinstance(closed_at, (int, float)) and not isinstance(closed_at, bool) and float(closed_at) >= ended:
            closed_after = True
    return closed_after and not open_mirror and not open_claim


def _message_role(message: Mapping[str, Any]) -> str | None:
    """One OpenCode message's role, from its info block or the message itself."""
    info = message.get("info")
    role = info.get("role") if isinstance(info, Mapping) else None
    return role or message.get("role")


def _message_text(message: Mapping[str, Any]) -> str:
    """One OpenCode message's text parts, joined; a plain string or list content is accepted too."""
    parts = message.get("parts")
    if isinstance(parts, list):
        text = "\n".join(str(part.get("text") or "") for part in parts
                         if isinstance(part, Mapping) and part.get("type") == "text")
        if text:
            return text
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(part.get("text") or "") for part in content
                         if isinstance(part, Mapping) and part.get("type") == "text")
    return ""


def _opencode_reply(messages: Sequence[Mapping[str, Any]] | None) -> str:
    """The last assistant message after the newest user input, exactly as the live wait reads it."""
    rows = [message for message in messages or () if isinstance(message, Mapping)]
    newest_user = -1
    for index, message in enumerate(rows):
        if _message_role(message) == "user":
            newest_user = index
    for message in reversed(rows[newest_user + 1:]):
        if _message_role(message) == "assistant":
            return _message_text(message)
    return ""


def _agy_reply(oc_agy: Any, sid: str) -> str:
    """The Antigravity fork's final reply text from the host's committed rows; host=None first, a live host after."""
    state: dict[str, Any] = {}
    if hasattr(oc_agy, "status"):
        try:
            state = oc_agy.status(sid) or {}
        except Exception as error:
            raise ForkSourceUnavailable(f"the Antigravity host cannot answer for {sid}: {error}") from error
    if not hasattr(oc_agy, "turn_reply"):
        return str((state or {}).get("last_words") or "") if isinstance(state, Mapping) else ""
    last_input = (state or {}).get("last_input_uuid") if isinstance(state, Mapping) else None
    try:
        reply = oc_agy.turn_reply(None, sid, last_input)
    except TypeError:
        # A host binding that insists on a live connection: acquire one, once, and read the same turn.
        try:
            reply = oc_agy.turn_reply(oc_agy.connect(wait=False), sid, last_input)
        except Exception as error:
            raise ForkSourceUnavailable(f"the Antigravity reply cannot be read for {sid}: {error}") from error
    except Exception as error:
        raise ForkSourceUnavailable(f"the Antigravity reply cannot be read for {sid}: {error}") from error
    if isinstance(reply, Mapping) and reply.get("text") is not None:
        return str(reply.get("text") or "")
    if isinstance(state, Mapping) and state.get("last_words") is not None:
        return str(state.get("last_words") or "")
    return ""


def _final_message(sid: str) -> str:
    """The fork's committed final assistant message, from its own runtime store; never a model call, never a wait."""
    try:
        ref = parse_session_id(sid)
    except (TypeError, ValueError) as error:
        raise UnparseableForkReceipt(f"{sid!r} is not a runtime session id") from error
    if ref.backend == "claude":
        try:
            import oc_claude
        except Exception as error:
            raise ForkSourceUnavailable(f"the Claude tools cannot be imported: {error}") from error
        try:
            record = oc_claude.status(sid) or {}
        except Exception as error:
            raise ForkSourceUnavailable(f"the Claude host cannot answer for {sid}: {error}") from error
        last = record.get("last_result") if isinstance(record, Mapping) else None
        result = last.get("result") if isinstance(last, Mapping) else None
        return str(result or "")
    if ref.backend == "opencode":
        try:
            import oc_seat
        except Exception as error:
            raise ForkSourceUnavailable(f"the OpenCode tools cannot be imported: {error}") from error
        try:
            messages = oc_seat.oc_messages(sid)
        except Exception as error:
            raise ForkSourceUnavailable(f"the OpenCode history cannot answer for {sid}: {error}") from error
        return _opencode_reply(messages)
    try:
        import oc_agy
    except Exception as error:
        raise ForkSourceUnavailable(f"the Antigravity tools cannot be imported: {error}") from error
    return _agy_reply(oc_agy, sid)


def _has_report_shape(message: str) -> bool:
    """Whether a final message carries any pre-cutover report header at all."""
    lines = message.splitlines()
    first = lines[0] if lines else ""
    if find_ap_citations(first):
        return True
    return any(_PROGRAMS_HEADER.match(line) or _ROUTE_LINE.match(line) for line in lines)


def _worker_line(message: str) -> str | None:
    """The receipt's ``Worker:`` line, when it has one."""
    for line in message.splitlines():
        match = _WORKER_LINE.match(line)
        if match:
            return match.group(1).strip()
    return None


def _next_non_empty(lines: Sequence[str], start: int) -> str | None:
    """The next non-empty line at or after ``start``."""
    for line in lines[start:]:
        if line.strip():
            return line.strip()
    return None


def _receipt_ap(first_line: str, labels: Mapping[str, Any]) -> str | None:
    """The receipt Anchor Point: the first on line 1, else the launch's own stored result label."""
    citations = find_ap_citations(first_line)
    if citations:
        return citations[0]
    value = labels.get("result")
    if isinstance(value, str):
        try:
            handle = parse_handle(value.strip())
        except (TypeError, ValueError):
            return None
        return handle.canonical if handle.kind == "ap" else None
    return None


def _human_page(message: str) -> str | None:
    """The ``For the human →`` Anchor Point, when the receipt carries one."""
    match = _HUMAN_PAGE.search(message)
    if match is None:
        return None
    try:
        handle = parse_handle(match.group(1))
    except (TypeError, ValueError):
        return None
    return handle.canonical if handle.kind == "ap" else None


def _ring(message: str) -> tuple[str, str | None]:
    """``RING:`` precedence: any NOW wins, else any AT END, else the pre-cutover default NOW."""
    now_reason: str | None = None
    end_reason: str | None = None
    seen_now = False
    seen_end = False
    for line in message.splitlines():
        match = _RING_LINE.match(line)
        if match is None:
            continue
        token = " ".join(match.group(1).split()).upper()
        reason = (match.group(2) or "").strip() or None
        if token == "NOW" and not seen_now:
            seen_now, now_reason = True, reason
        elif token == "AT END" and not seen_end:
            seen_end, end_reason = True, reason
    if seen_now:
        return "now", now_reason
    if seen_end:
        return "at_end", end_reason
    return "now", None


def _program_row(text: str) -> tuple[str | None, str, str]:
    """Map one ``Programs:`` bullet onto ``(program_ap, disposition, verbatim note)``."""
    cleaned = text.strip()
    word = re.match(r"[A-Za-z]+", cleaned.lstrip("*`_ ").strip())
    token = word.group(0).lower() if word else ""
    citations = find_ap_citations(cleaned)
    program_ap = citations[0] if citations else None
    if token in _CANONICAL_VERBS:
        return (None if token == "none" else program_ap), token, cleaned
    if program_ap is not None:
        if token in _CREATED_VERBS:
            return program_ap, "created", cleaned
        if token in _RESUMED_VERBS:
            return program_ap, "resumed", cleaned
        if token in _DECLINED_VERBS:
            return program_ap, "declined", cleaned
        return program_ap, "engaged", cleaned
    return None, "none", cleaned


def _program_rows(message: str) -> list[tuple[str | None, str, str]]:
    """Every bullet under the message's ``Programs:`` header; a missing or empty block fails loudly."""
    lines = message.splitlines()
    start = next((index for index, line in enumerate(lines) if _PROGRAMS_HEADER.match(line)), None)
    if start is None:
        raise UnparseableForkReceipt("the final message carries no Programs: block")
    rows: list[tuple[str | None, str, str]] = []
    for line in lines[start + 1:]:
        if not line.strip():
            continue
        match = _PROGRAMS_BULLET.match(line)
        if match is None:
            if rows:
                break
            continue
        rows.append(_program_row(match.group(1)))
    if not rows:
        raise UnparseableForkReceipt("the final message's Programs: block names no bullet")
    return rows


def _tail(text: str, token: str) -> str | None:
    """The remainder after a leading ``ROUTE:`` token, cleaned of the separator it may carry."""
    return text[len(token):].strip().strip(" ·→-—") or None


def _launched_or_boom_or_done(token: str, rows: Sequence[tuple[str | None, str, str]], ignited: bool,
                              human_page: str | None) -> str:
    """A ``PROCEED`` (or absent) route: launched when work was created, boom for a boom-only ask, else done."""
    if ignited or any(row[1] == "created" for row in rows):
        return "launched"
    if (token.startswith("PROCEED") and human_page is None and rows
            and all("asked the boom" in (row[2] or "").lower() for row in rows)):
        return "boom"
    return "done"


def _route(message: str, rows: Sequence[tuple[str | None, str, str]], ignited: bool,
           human_page: str | None) -> tuple[str, str | None, str | None, str | None]:
    """Map the receipt's ``ROUTE:`` line onto the six-value enum, its summary and its pending tail."""
    lines = message.splitlines()
    for index, line in enumerate(lines):
        match = _ROUTE_LINE.match(line)
        if match is None:
            continue
        rest = " ".join(match.group(1).split())
        upper = rest.upper()
        if upper.startswith("STEERED"):
            pending_ap: str | None = None
            pending_reason: str | None = None
            if "pending" in rest.lower():
                citations = find_ap_citations(rest)
                pending_ap = citations[0] if citations else None
                pending_reason = _next_non_empty(lines, index + 1)
            return "steered", _tail(rest, "STEERED"), pending_ap, pending_reason
        if upper.startswith("WAITING"):
            return "waiting", _tail(rest, "WAITING"), None, None
        if upper.startswith("ASK DAN"):
            return "ask_dan", _tail(rest, "ASK DAN"), None, None
        if upper.startswith("BOOM"):
            return "boom", _tail(rest, "BOOM"), None, None
        if upper.startswith("PROCEED"):
            token = "PROCEED+NOTE" if upper.startswith("PROCEED+NOTE") else "PROCEED"
            remainder = _tail(rest, token)
            summary = f"{token} · {remainder}" if remainder else token
            return (_launched_or_boom_or_done(token, rows, ignited, human_page), summary, None, None)
        raise UnparseableForkReceipt(f"unrecognised ROUTE: {rest!r}")
    return _launched_or_boom_or_done("", rows, ignited, human_page), None, None, None


def _manager_session_id(row: Mapping[str, Any], labels: Mapping[str, Any], message: str) -> str:
    """The Manager session a fork belongs to: birth metadata first, then the row's parent, then a Worker: tail."""
    for value in (labels.get("forked_from"), row.get("parent")):
        if isinstance(value, str) and value.strip():
            try:
                return parse_session_id(value.strip()).canonical_id
            except (TypeError, ValueError):
                continue
    worker = _worker_line(message)
    if worker:
        match = _WORKER_SESSION.search(worker)
        if match is not None:
            try:
                return parse_session_id(match.group(1).strip()).canonical_id
            except (TypeError, ValueError):
                pass
    raise UnparseableForkReceipt("the fork names no Manager session (no forked_from, no parent, no Worker: tail)")


def _parent_row(store: Store, manager_id: str) -> dict[str, Any] | None:
    """The parent Manager's indexed row, when the store still holds it."""
    if not store.table_exists("meta_sessions"):
        return None
    rows = store.read("SELECT * FROM meta_sessions WHERE id = ?", (manager_id,))
    return dict(rows[0]) if rows else None


def _manager_session_number(store: Store, row: Mapping[str, Any], labels: Mapping[str, Any],
                            message: str) -> tuple[int, str]:
    """The fork's Manager-Session ordinal and sub-ordinal: labels, then title/Worker:, then the parent Manager's."""
    value = labels.get("manager_session")
    if isinstance(value, str) and value.strip():
        try:
            parsed = parse_manager_session(value.strip())
            return parsed.ordinal, parsed.sub_ordinal
        except ValueError:
            pass
    for text in (row.get("title"), _worker_line(message)):
        if not isinstance(text, str):
            continue
        match = _MANAGER_ORDINAL.search(text)
        if match is not None:
            return int(match.group(1)), match.group(2) or ""
    try:
        manager_id = _manager_session_id(row, labels, message)
    except UnparseableForkReceipt:
        manager_id = ""
    parent = _parent_row(store, manager_id) if manager_id else None
    if parent is not None:
        parent_labels = _labels(_facts(parent))
        value = parent_labels.get("manager_session")
        if isinstance(value, str) and value.strip():
            try:
                parsed = parse_manager_session(value.strip())
                return parsed.ordinal, parsed.sub_ordinal
            except ValueError:
                pass
        title = parent.get("title")
        if isinstance(title, str):
            match = _MANAGER_ORDINAL.search(title)
            if match is not None:
                return int(match.group(1)), match.group(2) or ""
    raise UnparseableForkReceipt("the fork names no Manager-Session ordinal anywhere")


def _launched_conductors(sid: str) -> list[Mapping[str, Any]]:
    """The Conductors this fork launched, best-effort (an unreachable host corroborates nothing, never aborts)."""
    try:
        import oc_seat
    except Exception:
        return []
    try:
        outcome = oc_seat.launched_conductors(sid)
    except Exception:
        return []
    found = outcome[0] if isinstance(outcome, tuple) else outcome
    return [item for item in (found or ()) if isinstance(item, Mapping)]


def _fork_kind(labels: Mapping[str, Any], message: str, ignited: bool) -> str:
    """A forklift when the launch says so or ignited a Conductor; a quick fork otherwise."""
    if labels.get("forklift") or ignited:
        return "forklift"
    worker = _worker_line(message) or ""
    if _FORKLIFT_LINE.search(worker):
        return "forklift"
    return "quick_fork"


def _parse_receipt(store: Store, sid: str, row: Mapping[str, Any], labels: Mapping[str, Any], message: str,
                   ended: float, effective_now: float) -> dict[str, Any]:
    """Map one clean pre-cutover final message onto the two tables' columns, validating every value."""
    lines = message.splitlines()
    first = lines[0] if lines else ""
    receipt_ap = _receipt_ap(first, labels)
    human_page = _human_page(message)
    ring_mode, ring_reason = _ring(message)
    manager_id = _manager_session_id(row, labels, message)
    num, sub = _manager_session_number(store, row, labels, message)
    programs = _program_rows(message)
    ignited = any(bool(item.get("ignited")) for item in _launched_conductors(sid))
    fork_kind = _fork_kind(labels, message, ignited)
    route_kind, route_summary, pending_ap, pending_reason = _route(message, programs, ignited, human_page)
    if fork_kind not in seat_roles.fork_kinds():
        raise UnparseableForkReceipt(f"fork kind {fork_kind!r} is not declared")
    if route_kind not in seat_roles.route_kinds():
        raise UnparseableForkReceipt(f"route kind {route_kind!r} is not declared")
    return {
        "fork_session": sid,
        "manager_session_num": num,
        "manager_session_sub": sub,
        "manager_session_id": manager_id,
        "fork_kind": fork_kind,
        "route_kind": route_kind,
        "route_summary": route_summary,
        "ring_mode": ring_mode,
        "ring_reason": ring_reason,
        "receipt_ap": receipt_ap,
        "human_page_ap": human_page,
        "pending_program_ap": pending_ap,
        "pending_reason": pending_reason,
        "reported_at": float(ended or effective_now),
        "programs": programs,
    }


def _insert(tx: Any, record: Mapping[str, Any]) -> None:
    """Insert one parsed report, its programs and its journal fact inside the caller's one transaction."""
    session = record["fork_session"]
    tx.execute(
        "INSERT OR IGNORE INTO seats_fork_reports(fork_session, manager_session_num, manager_session_sub, "
        "manager_session_id, fork_kind, route_kind, route_summary, ring_mode, ring_reason, receipt_ap, "
        "human_page_ap, pending_program_ap, pending_reason, reported_at, version) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (session, record["manager_session_num"], record["manager_session_sub"], record["manager_session_id"],
         record["fork_kind"], record["route_kind"], record["route_summary"], record["ring_mode"],
         record["ring_reason"], record["receipt_ap"], record["human_page_ap"], record["pending_program_ap"],
         record["pending_reason"], record["reported_at"], 1),
    )
    tx.execute("DELETE FROM seats_fork_programs WHERE fork_session = ?", (session,))
    for seq, (program_ap, disposition, note) in enumerate(record["programs"], 1):
        tx.execute(
            "INSERT INTO seats_fork_programs(fork_session, seq, program_ap, disposition, note) "
            "VALUES (?,?,?,?,?)",
            (session, seq, program_ap, disposition, note),
        )
    tx.event(
        "fork.reported", at=record["reported_at"], session=session, subject=record["receipt_ap"] or session,
        body={"fork_session": session, "manager_session_num": record["manager_session_num"],
              "manager_session_sub": record["manager_session_sub"], "fork_kind": record["fork_kind"],
              "route_kind": record["route_kind"], "ring_mode": record["ring_mode"], "version": 1,
              "source": "pre_cutover_import"},
    )


# @beacon[
#   id=engine-seats@import_inflight,
#   slice_labels=opc-fork-lane,opc-engine,opc-claude-seats,
#   kind=ast,
#   comment=Quarantined one-time idempotent pre-cutover importer (5-way cohort classifier, real pre-cutover receipt mapping, and 3-runtime native final-message RING: AT END precedence).,
# ]
def import_inflight(store: Store, *, fork_sessions: Sequence[str] | None = None, since_hours: float = 24.0,
                    apply: bool = False, now: float | None = None) -> dict[str, Any]:
    """Classify the reachable pre-cutover Manager-fork cohort and import the unsettled ones in one transaction.

    Every candidate lands in exactly one cohort, in order: ``already_imported`` (a committed row exists),
    ``still_running`` (its card phase is live or a live host still counts it — refused with ``ForkStillRunning``),
    ``settled`` (a closed fork doorbell rang at or after its terminal turn with nothing open against it),
    ``crashed_unreported`` (an attention/gone/interrupted end or a final message with no report — never fatal), or
    ``unsettled`` (a clean report this run maps onto the schema). With ``apply=False`` nothing is written and every
    unsettled fork is reported as ``would_import``; with ``apply=True`` all unsettled rows parse BEFORE the one
    ``Store.write("seats")`` opens, so any refusal leaves zero rows behind, and a second run is a clean no-op.
    """
    effective_now = time.time() if now is None else float(now)
    cutoff = float("-inf") if since_hours is None else effective_now - float(since_hours) * 3600.0
    rows = _session_rows(store)
    candidates, missing = _candidates(rows, fork_sessions, cutoff)
    live_phases = _live_phases()
    live_ids = _live_fork_ids(store, candidates)
    explicit = {str(sid) for sid in (fork_sessions or ())}
    imported_exists = store.table_exists("seats_fork_reports")
    already_imported: list[str] = []
    settled: list[str] = []
    crashed: list[dict[str, Any]] = [{"fork_session": sid, "reason": "no session row for the named fork"}
                                     for sid in missing]
    parsed: list[dict[str, Any]] = []
    for row in candidates:
        sid = str(row.get("id") or "")
        try:
            parse_session_id(sid)
        except (TypeError, ValueError):
            crashed.append({"fork_session": sid, "reason": "not a runtime session id"})
            continue
        if imported_exists and store.read(
                "SELECT 1 FROM seats_fork_reports WHERE fork_session = ?", (sid,)):
            already_imported.append(sid)
            continue
        phase = str(row.get("phase") or "")
        if phase in live_phases or sid in live_ids:
            raise ForkStillRunning(
                f"{sid} is still live (phase {phase!r}); drain it before importing: nothing was written")
        facts = _facts(row)
        labels = _labels(facts)
        card = _card1(facts)
        ended = _fork_ended_at(row, card)
        if sid not in explicit and _is_settled(store, sid, labels, phase, ended):
            settled.append(sid)
            continue
        outcome = _outcome(card)
        if phase in _ATTENTION_PHASES or outcome == "interrupted":
            crashed.append({"fork_session": sid, "reason": f"ended without a report: phase {phase!r}, "
                                                           f"outcome {outcome!r}"})
            continue
        message = _final_message(sid)
        if not message.strip() or not _has_report_shape(message):
            crashed.append({"fork_session": sid, "reason": "the final assistant message carries no report"})
            continue
        parsed.append(_parse_receipt(store, sid, row, labels, message, ended, effective_now))
    summary: dict[str, Any] = {"applied": False, "imported": [], "already_imported": already_imported,
                               "settled": settled, "crashed_unreported": crashed}
    if not apply:
        summary["would_import"] = [item["fork_session"] for item in parsed]
        return summary
    imported: list[str] = []
    if parsed:
        ensure_forks(store)
        with store.write("seats") as tx:
            for record in parsed:
                if tx.execute("SELECT 1 FROM seats_fork_reports WHERE fork_session = ?",
                              (record["fork_session"],)).fetchone() is not None:
                    continue
                _insert(tx, record)
                imported.append(record["fork_session"])
    summary["applied"] = True
    summary["imported"] = imported
    return summary
