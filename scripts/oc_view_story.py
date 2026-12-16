"""Read-only, hint-independent story evidence and the boom's live message appendix.

``gather_program`` is a background collector, not an instant cache probe. It uses
one complete live-only cached scry of the root (archived subtrees under it named,
never read back in full) and the existing inventory adapter,
then follows durable references absent from that inventory. ``select_sources``
is its pure, fixtureable selection/measurement/cut owner. Bodies are self notes,
never implicit report subtrees; selected windows do not overlap.
``probe_program`` supplies archive-inclusive identities without AP body reads;
clock-only changes and growing-assignment purpose changes remain qualified.
Unrelated outside sources remain context, not program-record triggers. Logical
registry-report and actual-job ownership is separate from discovery location;
orientation fingerprints independently retain the purpose/contract exceptions.

All clocks in this module are Unix seconds. Native message clocks are converted
from milliseconds at the reader boundary. Selection scales are soft targets:
primary reports, decisions, the whole Ledger and the current tip survive core
excess. There is no final prompt crop, model call, refresh or target mutation.

``recent_messages`` reads the native hour set without AP reads or a newest-N
scan. Its 64 KiB UTF-8 display heuristic includes framing; it is deliberately
separate from the unbounded current material used for account generation.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import inspect
import json
import math
import re
import sqlite3
import time

from oc_archive_inventory import HandleIndex, inventory_from_scry, inventory_row
from oc_view import (_record_briefs, _record_handle, _record_number, extract_yaml_block, registry_pointer)
from workflowy_read import split_node_read


POLICY = "boom-story-v3-4"
SMALL_TOKENS = 32_000
STORY_TOKENS = 100_000
LARGE_TOKENS = 300_000
RECENT_BYTES = 65_536
LEAD_ROWS = 400  # the most native rows read back before the hour to show a round that began earlier
AP = re.compile(r"\[ap:[a-z0-9]+\]", re.I)
REFERENCE = re.compile(r"\[ap:[a-z0-9]+\]|(?<![\w-])[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}(?![\w-])", re.I)
_HANDLE_TOKEN = r"(?:\[ap:[a-z0-9]+\]|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})"
IGNITION_BRIEFS = re.compile(
    rf"(?:^|[\s.])Briefs?\s*:\s*({_HANDLE_TOKEN}(?:\s*,\s*{_HANDLE_TOKEN})*)(?=\s*(?:\.|$|\n))",
    re.I | re.M,
)
HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)\s*#*\s*$", re.M)
RESULT = re.compile(r"^#{1,3}\s+(?:Result|PARTIAL)\b", re.I | re.M)
PLAN_HEADING = re.compile(r"\b(?:purpose|contract|scope|waves?|units?|chains?|plan|dependencies|ordering|remaining|disposition|outcome)\b", re.I)
OLD_HEADING = re.compile(r"\b(?:original prompt|revision history|changelog|superseded|old prompt|previous revisions)\b", re.I)
UNIT_TITLE = re.compile(r"^\W*(?:Unit|Wave|Chain|Phase|Stage|Scope)\b", re.I)
LEG_TITLE = re.compile(r"\bLeg\s*(\d+)\b", re.I)
# A consolidator's record (the Toolkit's CONSOLIDATION block): `⚖️ CONSOLIDATION · status · FINAL|PREFIX … ·
# SELECT|SYNTHESIZE`. A `⚖️ DISPATCHED · CONSOLIDATION` socket is still only its prompt.
CONSOLIDATION_TITLE = re.compile(r"^\W*CONSOLIDATION\b", re.I)
CONSOLIDATION_KIND = re.compile(r"\b(FINAL|PREFIX)\b")
CONSOLIDATION_FORM = re.compile(r"\b(SELECT|SYNTHESIZE)\b")
CONSOLIDATION_STATUS = re.compile(r"\b(accepted|DRAFT|PARTIAL|HOLD)\b")
COVERS = re.compile(r"\bcovers\s+(.+?)\s+·\s+rev\b", re.I)
# Dan's Authorization of a program, by its title: `✅ Authorization ·`, `🔏 AUTHORIZATION —`, `📜 Authorization ·`.
AUTHORIZATION_TITLE = re.compile(r"^\W*authori[sz]ation\b", re.I)
STATE_TITLE = re.compile(r"^\W*ConductorState(?:\s*·|\s*$)")  # `⚙️ ConductorState · …`; the emoji is optional
CLASSES = ("purpose", "skyview", "brief", "assignment", "report", "decision", "plan", "scope",
           "ledger", "state", "human", "working", "quick_leg", "leg", "consolidation", "program", "messages", "card",
           "stage", "authorization")
# A block's id in the packet file (B0001 …, the changes file C0001 …): the first field of its own `###` heading.
BLOCK_HEADING = re.compile(r"^### ([BC]\d{4}) · ", re.M)


def _get(value, key, default=None):
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


def _seconds(value, *, native=False):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) / 1000 if native or abs(value) >= 100_000_000_000 else float(value)
    try:
        date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (date.replace(tzinfo=timezone.utc) if date.tzinfo is None else date).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _clock(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else "unknown"


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _measure(text):
    return {"characters": len(text), "bytes": len(text.encode("utf-8")), "estimatedTokens": math.ceil(len(text) / 4)}


def _tags(row):
    return {str(tag).lstrip("#").split("--", 1)[0] for tag in row.get("tags") or []}


def _references(value):
    if isinstance(value, dict):
        return list(dict.fromkeys(h for part in value.values() for h in _references(part)))
    if isinstance(value, (list, tuple)):
        return list(dict.fromkeys(h for part in value for h in _references(part)))
    if not isinstance(value, str):
        return []
    return list(dict.fromkeys(f"[ap:{m[0][4:-1].upper()}]" if m[0].lower().startswith("[ap:") else m[0].lower()
                              for m in REFERENCE.finditer(value)))


def _block(note, key):
    parsed = extract_yaml_block(note or "", key) or {}
    return parsed.get(key) if isinstance(parsed.get(key), dict) else {}


def _row_binding(source):
    """Extract (engine, session_id) directly from a Room tenure or registry row."""
    if not isinstance(source, dict):
        return None
    execution = source.get("execution") if isinstance(source.get("execution"), dict) else {}
    engine = source.get("engine") or source.get("backend") or execution.get("engine") or execution.get("backend")
    norm_engine = str(engine).strip().lower() if isinstance(engine, str) and engine.strip() else None
    for key in ("session_id", "sessionId", "session", "holder", "opencode_session_id", "claude_session_id"):
        sid = source.get(key)
        if isinstance(sid, str) and sid.strip():
            return (norm_engine, sid.strip())
    exec_id = execution.get("id")
    if isinstance(exec_id, str) and exec_id.strip():
        return (norm_engine, exec_id.strip())
    return None


def _normal_registry(interface):
    rows = []
    for source in interface.get("sessions") or []:
        if not isinstance(source, dict):
            continue
        binding = _row_binding(source)
        rows.append({**source, "number": _record_number(source), "briefs": _record_briefs(source),
                     "report": _record_handle(source.get("report")) or None,
                     "backend": binding[0] if binding else None,
                     "engine": binding[0] if binding else None,
                     "sessionId": binding[1] if binding else None,
                     "reservation": binding is None})
    return sorted(rows, key=lambda row: (row["number"], row.get("sessionId") or ""))


def _registry_fixture(row):
    """True for the untagged Conductor sessions archive fixture child (bare `conductor_sessions_archive:` note).

    Its rows are superseded by Room's sessions and messages; rendered as a story working note it would duplicate every
    Conductor row and make each compaction a packet change, so selection drops it. Pure and import-free:
    a skip classifier only, never a reader."""
    note = row.get("note")
    return isinstance(note, str) and note.lstrip().startswith("conductor_sessions_archive:")


def _answer_node(row):
    """A boom answer node (`🧾 Answer · ‹run› · …`, oc_view_run.keep_answer): an asker's kept copy of an answer, never
    a program record ([ap:NO3P6I] §1.3)."""
    from oc_view_cache import ANSWER_TITLE
    return _plain_title((row or {}).get("title") or (row or {}).get("name")).startswith(ANSWER_TITLE)


# The boom's own sockets (oc_view_answer, oc_view_research): each holds its agent's brief, never a program record. E2
# [ap:X2YFT0] found a 🧰 Boom answer socket's 11,775-character brief among a delta's changes.
BOOM_SOCKETS = ("🧰 Boom answer ·", "🔬 Boom research ·")


def _boom_socket(row):
    return _plain_title((row or {}).get("title") or (row or {}).get("name")).startswith(BOOM_SOCKETS)


def without_answers(rows):
    """`rows` without the boom's answer nodes and anything under them, and without the boom's own sockets (`🧰 Boom
    answer ·`, `🔬 Boom research ·`: an agent's brief), order kept: the packet, its changes and the metadata probe
    leave them out, so a kept answer or a brief is never read back as a program record or counted as a change. A
    socket's children (the 💬 Q&As its agent asked) stay: they are the program's agents' own answers."""
    dropped, kept = set(), []
    for row in rows:
        if _answer_node(row) or (row.get("parent_id") or row.get("parent")) in dropped:
            dropped.add(row.get("id") or row.get("uuid"))
        elif not _boom_socket(row):
            kept.append(row)
    return kept


# @beacon[
#   id=oc-view-story@all_room_tenures,
#   slice_labels=opc-basic,opc-room-api,
#   kind=ast,
#   comment=Delegate to oc_view._all_room_tenures to read one program's Conductor/report rows strictly from Room (Room.seat, Room.reports, Room.open_sessions), failing visibly on Room error.,
# ]
def _all_room_tenures(program: str, *, room=None) -> list[dict]:
    """Read one program's Conductor/report rows strictly from Room (delegates to oc_view._all_room_tenures)."""
    from oc_view import _all_room_tenures as _read_tenures

    return _read_tenures(program, room=room)


def _room_error_code(answer) -> str | None:
    if not isinstance(answer, dict):
        return None
    err = answer.get("error")
    if isinstance(err, dict):
        code = err.get("code")
        return str(code) if code else None
    return None


def _require_room_ok(answer, verb: str) -> dict:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        raise RuntimeError(f"{verb} failed: {err}")
    return answer


def _ignition_brief_handles(message) -> list[str]:
    """Explicit `Brief: [ap:X].` / `Briefs: [ap:X], [ap:Y].` handles from oc_launch.compose_ignition's fixed clause."""
    if not isinstance(message, dict):
        return []
    body = message.get("body")
    if not isinstance(body, str) or not body:
        return []
    out: list[str] = []
    for match in IGNITION_BRIEFS.finditer(body):
        out.extend(_references(match.group(1)))
    return list(dict.fromkeys(out))


def _message_ref_handles(message) -> list[str]:
    """Explicit AP/UUID handle(s) carried in a Room message's `ref` (`--about`) column."""
    if not isinstance(message, dict):
        return []
    ref = message.get("ref")
    if not isinstance(ref, str) or not ref.strip():
        return []
    found = _references(ref)
    if found:
        return found
    handle = _record_handle(ref)
    return [handle] if handle else []


def _message_body_record_handles(message) -> list[str]:
    """AP/UUID handles referenced in a Room message's `body` or `record` columns."""
    if not isinstance(message, dict):
        return []
    out: list[str] = []
    out.extend(_references(message.get("body")))
    rec = message.get("record")
    if isinstance(rec, str) and rec.strip():
        rec_refs = _references(rec)
        if rec_refs:
            out.extend(rec_refs)
        elif handle := _record_handle(rec):
            out.append(handle)
    return list(dict.fromkeys(out))


# @beacon[
#   id=oc-view-story@room_brief_tenures,
#   slice_labels=opc-basic,opc-room-api,opc-boom,
#   kind=ast,
#   comment=Read one program's Conductor tenure rows strictly through Room (oc_view._all_room_tenures plus Room.seat/Room.seat_latest_number/Room.seat_by_number for historical seat holders); backfilled state prints only Room's holds_seat, stopped_at, stop_kind and close_requested_at facts, with null facts not known and no inferred lifecycle; clear any programs.brief fallback and attach each tenure's two first-class Brief homes: sessions.seat_input (Room.session + Room.message) and bounded seat messages (Room.messages passed/passing and active-holder waiting/passing, excluding rings/notices/seat_input), failing loudly on any unexpected Room error.,
# ]
def _room_brief_tenures(program: str, *, room) -> list[dict]:
    """Build Room-backed Conductor rows with both Brief homes and direct facts for backfilled state.

    Holding a seat, a recorded stop and a close request remain separate Room facts;
    none is interpreted as a session lifecycle label. Null facts read `not known`.
    """
    seat_name = f"program:{program}"
    raw_tenures = [
        dict(row)
        for row in _all_room_tenures(program, room=room)
        if isinstance(row, dict)
        and not (
            not row.get("number")
            and not row.get("session")
            and not row.get("session_id")
            and not row.get("report")
        )
    ]

    seat_ans = _require_room_ok(room.seat(seat_name), f"Room.seat({seat_name})")
    seat_data = seat_ans.get("data") if isinstance(seat_ans.get("data"), dict) else {}
    active_holder = seat_data.get("holder") if seat_data.get("status") == "held" else None

    latest_ans = _require_room_ok(room.seat_latest_number(seat_name), f"Room.seat_latest_number({seat_name})")
    latest_data = latest_ans.get("data") if isinstance(latest_ans.get("data"), dict) else {}
    latest_num = latest_data.get("seat_number")

    by_sid: dict[str, dict] = {}
    by_num: dict[int, dict] = {}
    for row in raw_tenures:
        sid = row.get("session") or row.get("session_id")
        if isinstance(sid, str) and sid:
            by_sid[sid] = row
        num = row.get("number")
        if isinstance(num, int) and num > 0 and num not in by_num:
            by_num[num] = row

    if isinstance(latest_num, int) and not isinstance(latest_num, bool) and latest_num >= 1:
        for num in range(1, latest_num + 1):
            existing = by_num.get(num)
            if existing is not None and (existing.get("session") or existing.get("session_id")):
                continue
            sb_ans = room.seat_by_number(seat_name, num)
            if _room_error_code(sb_ans) == "not_found":
                continue
            _require_room_ok(sb_ans, f"Room.seat_by_number({seat_name}, {num})")
            sdata = sb_ans.get("data") if isinstance(sb_ans.get("data"), dict) else {}
            sid = sdata.get("id")
            if not isinstance(sid, str) or not sid:
                continue
            if sid in by_sid:
                if not by_sid[sid].get("number"):
                    by_sid[sid]["number"] = num
                continue
            holds_seat = sdata.get("holds_seat")
            state = f"holds seat: {'not known' if holds_seat is None else 'yes' if holds_seat else 'no'}"
            for field, label in (("stopped_at", "stopped at"), ("stop_kind", "stop kind"),
                                 ("close_requested_at", "close requested at")):
                value = sdata.get(field)
                state += f" · {label}: {value if value is not None else 'not known'}"
            execution = {"engine": sdata.get("engine"), "id": sid, "model": sdata.get("model")}
            if existing is not None:
                existing["session"] = sid
                existing["session_id"] = sid
                existing["execution"] = execution
                existing["state"] = state
                by_sid[sid] = existing
            else:
                added = {
                    "number": num,
                    "session": sid,
                    "session_id": sid,
                    "report": None,
                    "briefs": [],
                    "authority": None,
                    "entry_action": None,
                    "human_present": None,
                    "state": state,
                    "execution": execution,
                }
                raw_tenures.append(added)
                by_sid[sid] = added
                by_num[num] = added

    ordered = sorted(
        raw_tenures,
        key=lambda row: (int(row.get("number") or 0), str(row.get("session") or row.get("session_id") or "")),
    )

    enriched: list[dict] = []
    for row in ordered:
        entry = {
            **row,
            "briefs": [],
            "briefs_source": "room",
            "seat_input_message": None,
            "seat_messages": [],
        }
        sid = entry.get("session") or entry.get("session_id")
        if not isinstance(sid, str) or not sid.strip():
            enriched.append(entry)
            continue
        sid = sid.strip()

        # Home 1: sessions.seat_input -> Room.session + Room.message.
        seat_input_id: int | None = None
        sess_ans = room.session(sid, live=False)
        if _room_error_code(sess_ans) != "not_found":
            _require_room_ok(sess_ans, f"Room.session({sid})")
            sdata = sess_ans.get("data") if isinstance(sess_ans.get("data"), dict) else {}
            raw_input = sdata.get("seat_input")
            if isinstance(raw_input, int) and not isinstance(raw_input, bool):
                seat_input_id = raw_input
                msg_ans = room.message(seat_input_id)
                if _room_error_code(msg_ans) != "not_found":
                    _require_room_ok(msg_ans, f"Room.message({seat_input_id})")
                    mdata = msg_ans.get("data")
                    if isinstance(mdata, dict):
                        entry["seat_input_message"] = dict(mdata)

        # Home 2: bounded seat messages (passed/passing to sid, plus waiting/passing to seat for active holder).
        collected: dict[int, dict] = {}
        queries = [
            (f"Room.messages(passed_to={sid}, state=passed)",
             room.messages(passed_to=sid, state="passed", limit=200, newest=True)),
            (f"Room.messages(passed_to={sid}, state=passing)",
             room.messages(passed_to=sid, state="passing", limit=200, newest=True)),
        ]
        if active_holder == sid:
            queries.extend([
                (f"Room.messages(to={seat_name}, state=waiting)",
                 room.messages(to=seat_name, state="waiting", limit=200)),
                (f"Room.messages(to={seat_name}, state=passing)",
                 room.messages(to=seat_name, state="passing", limit=200)),
            ])
        for verb, ans in queries:
            _require_room_ok(ans, verb)
            for msg in ans.get("items") or ():
                if not isinstance(msg, dict):
                    continue
                if msg.get("kind") in ("ring", "notice"):
                    continue
                mid = msg.get("id")
                if not isinstance(mid, int) or isinstance(mid, bool):
                    continue
                if seat_input_id is not None and mid == seat_input_id:
                    continue
                if mid not in collected:
                    collected[mid] = dict(msg)
        entry["seat_messages"] = [collected[mid] for mid in sorted(collected)]
        enriched.append(entry)

    return enriched


def _resolve_room_entry_briefs(entry: dict, index: HandleIndex, classes: dict[str, str]) -> tuple[list[str], bool]:
    """Resolve one Room-backed tenure row's Briefs strictly from Home 1 (`seat_input_message`) and Home 2 (`seat_messages`)."""
    ordered: list[str] = []
    seen_handles: set[str] = set()
    seen_ids: set[str] = set()

    def _add(handle: str, hit: dict | None) -> None:
        canonical = (hit.get("ap_id") if isinstance(hit, dict) and hit.get("ap_id") else handle)
        if isinstance(hit, dict) and hit.get("id") in seen_ids:
            return
        if canonical in seen_handles:
            return
        ordered.append(canonical)
        seen_handles.add(canonical)
        if isinstance(hit, dict) and hit.get("id"):
            seen_ids.add(hit["id"])

    seat_input_msg = entry.get("seat_input_message")
    if isinstance(seat_input_msg, dict):
        # 1. Explicit compose_ignition Brief:/Briefs: clause (works even for external Briefs outside program root).
        for handle in _ignition_brief_handles(seat_input_msg):
            _add(handle, index.resolve(handle))
        # 2. Explicit ref (--about) carrying a #prog-brief node.
        for handle in _message_ref_handles(seat_input_msg):
            hit = index.resolve(handle)
            if hit is not None and classes.get(hit["id"]) == "brief":
                _add(handle, hit)
        # 3. AP/UUID handles in body or record resolving to a #prog-brief node (e.g. handoff M1 citing Briefs).
        for handle in _message_body_record_handles(seat_input_msg):
            hit = index.resolve(handle)
            if hit is not None and classes.get(hit["id"]) == "brief":
                _add(handle, hit)

    for msg in entry.get("seat_messages") or ():
        if not isinstance(msg, dict) or msg.get("kind") in ("ring", "notice"):
            continue
        for handle in _message_ref_handles(msg):
            hit = index.resolve(handle)
            if hit is not None and classes.get(hit["id"]) == "brief":
                _add(handle, hit)
        for handle in _message_body_record_handles(msg):
            hit = index.resolve(handle)
            if hit is not None and classes.get(hit["id"]) == "brief":
                _add(handle, hit)

    return ordered, bool(ordered)


# @beacon[
#   id=oc-view-story@state-record,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read the program's one ConductorState without the retired registry authority: the root's program_interface.state pointer or the single exact titled root child, decoded; ambiguous identity or unreadable YAML is an error rather than another state page or a native session verdict.,
# ]
def _state_record(root, rows):
    """{'node', 'state', 'pointer', 'source', 'error'}: the program's one ConductorState, decoded (§9.2).

    The pointer is the root's program_interface.state; with no pointer it is the one root child titled
    `⚙️ ConductorState ·`. Ambiguous identity is an error, never a fall through to another page."""
    from oc_archive_inventory import HandleIndex, decode_record, title
    interface = ((extract_yaml_block((root or {}).get("note") or "", "program_interface") or {})
                 .get("program_interface") or {})
    pointer = interface.get("state") or None
    node, source, error = None, None, None
    if pointer:
        index = HandleIndex(rows)
        found = index.candidates(str(pointer))
        if len(found) != 1:
            source = "pointer"
            error = (f"the state pointer {pointer} resolves to "
                     + (f"{len(found)} nodes" if found else "no node") + " of the program")
        else:
            node, source = index.rows[found[0]], "pointer"
    else:
        named = [row for row in rows
                 if row.get("parent_id") == (root or {}).get("id") and STATE_TITLE.match(title(row))]
        if len(named) > 1:
            source = "title"
            error = ("two root children are titled ⚙️ ConductorState ·: "
                     + ", ".join(row.get("ap_id") or str(row.get("id") or row.get("uuid") or "")[:8]
                                 for row in named))
        elif named:
            node, source = named[0], "title"
    state = None
    if node is not None:
        state = decode_record(node.get("note"), "conductor_state")
        if state is None:
            error = ("the ConductorState "
                     + (node.get("ap_id") or str(node.get("id") or node.get("uuid") or "")[:8])
                     + " does not parse")
    return {"node": node, "state": state, "pointer": pointer, "source": source, "error": error}


def _sessions(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [row for row in value if isinstance(row, dict)]
    return _sessions(_get(value, "sessions", []))


def _archived(row):
    return bool(row.get("archived") or row.get("is_archived") or row.get("archive") or row.get("_archive")
                or row.get("archive_origin") or row.get("archive_file") or row.get("_archive_banner")
                or any(value for key, value in row.items() if key.lstrip("_").startswith("archive_") and key != "archive_policy")
                or str(row.get("source") or "").lower() in {"archive", "archived"}
                or isinstance(row.get("provenance"), dict) and row["provenance"].get("kind") in {"archive", "archived"})


def _provenance(row):
    return {"kind": "archive" if _archived(row) else "live-cache",
            **{key: row[key] for key in ("archive", "_archive", "archive_origin", "archive_file", "archive_path", "archive_source", "_archive_banner")
               if row.get(key)}}


def _version(row):
    note = row.get("note")
    return {"createdAt": _seconds(row.get("created_at")), "modifiedAt": _seconds(row.get("modified_at")),
            "fingerprint": _hash([row.get("name") or "", note]) if isinstance(note, str) else None,
            "nameFingerprint": _hash(row.get("name") or ""), "selfBytes": row.get("self_bytes"),
            "name": row.get("name") or "", "handle": row.get("ap_id") or row["id"],
            "parent": row.get("parent_id"), "inProgram": row.get("in_program", True),
            "completed": row.get("completed"), "observed": True, "incorporated": False,
            "pending": not isinstance(note, str), "ranges": [], "omissions": []}


def _different(before, after):
    """Clocks are witnesses, not progress: moving unchanged content is not new work."""
    if not isinstance(before, dict):
        return True
    if before.get("fingerprint") is not None and after.get("fingerprint") is not None:
        return (before["fingerprint"] != after["fingerprint"] or before.get("completed") != after.get("completed"))
    if before.get("fingerprint") != after.get("fingerprint"):
        return True
    return any(before.get(key) != after.get(key) for key in ("createdAt", "modifiedAt", "completed"))


def _contract_text(item):
    """The text a purpose fingerprint covers. A quick assignment is its prefix before the
    first Result/PARTIAL heading, without trailing blank lines: appending the first Result
    (and its blank separator) to a growing socket is not a changed contract."""
    text = item.get("text") or ""
    return text.rstrip() if item.get("class") == "assignment" else text


def _windows(note, *, plan=False):
    """Actual plan/purpose sections of long specs, with exact inclusive line windows.

    Economical notes stay whole. When no useful heading exists the whole note
    remains preferable to pretending that a one-line title is its plan.
    """
    lines = note.splitlines(keepends=True)
    if not plan or len(note) <= STORY_TOKENS:  # economical versus the ordinary full-input scale, not a cap
        return [(1, len(lines))] if lines else [(1, 0)]
    headings = [(match.start(), len(match[1]), match[2]) for match in HEADING.finditer(note)]
    selected = []
    for offset, level, title in headings:
        if not PLAN_HEADING.search(title) or OLD_HEADING.search(title):
            continue
        # A plan-looking subheading inside an explicitly old prompt is still old.
        ancestors = []
        for earlier, depth, name in headings:
            if earlier >= offset:
                break
            while ancestors and ancestors[-1][0] >= depth:
                ancestors.pop()
            ancestors.append((depth, name))
        if any(OLD_HEADING.search(name) for _, name in ancestors):
            continue
        end = next((position for position, depth, _ in headings if position > offset and depth <= level), len(note))
        start_line = note.count("\n", 0, offset) + 1
        end_line = note.count("\n", 0, end) + (1 if end == len(note) and note and not note.endswith("\n") else 0)
        selected.append((start_line, end_line))
    return _merge_ranges(selected) or [(1, len(lines))]


def _merge_ranges(ranges):
    result = []
    for start, end in sorted(ranges):
        if result and start <= result[-1][1] + 1:
            result[-1] = (result[-1][0], max(end, result[-1][1]))
        else:
            result.append((start, end))
    return result


def _missing_ranges(ranges, line_count):
    missing, start = [], 1
    for low, high in _merge_ranges(ranges):
        if low > start:
            missing.append([start, low - 1])
        start = max(start, high + 1)
    if start <= line_count:
        missing.append([start, line_count])
    return missing


def _body(note, ranges):
    lines = note.splitlines(keepends=True)
    return "\n".join("".join(lines[start - 1:end]) for start, end in ranges)


def _origin(row):
    """Where a block's node came from (the table of contents' group headings): the program's own tree ("live"), one
    of its earlier-record Docks (gather_program's `earlier_record` mark: its handle, archived or not), or outside the
    program, read by reference."""
    earlier = row.get("earlier_record")
    if isinstance(earlier, dict):
        return {"kind": "earlier", "handle": earlier.get("handle"), "archived": bool(earlier.get("archived"))}
    return {"kind": "live" if row.get("in_program", True) else "outside"}


def _item(row, kind, section, *, ranges=None, number=None, attribution=None, priority=0, eligible=True, reason=None):
    note = row.get("note")
    line_count = len(note.splitlines()) if isinstance(note, str) else 0
    ranges = ranges if ranges is not None else [(1, line_count)]
    ranges = _merge_ranges(ranges)
    return {"id": row["id"], "handle": row.get("ap_id") or row["id"], "title": row.get("title") or row.get("name") or "",
            "class": kind, "section": section, "parent": row.get("parent_id"), "order": row.get("order", 0),
            "createdAt": _seconds(row.get("created_at")), "modifiedAt": _seconds(row.get("modified_at")),
            "completed": row.get("completed"), "provenance": _provenance(row), "conductor": number,
            "attribution": attribution, "ranges": [list(window) for window in ranges], "lineCount": line_count,
            "full": ranges == [(1, line_count)], "original": _measure(note or ""),
            "fingerprint": _version(row)["fingerprint"], "text": _body(note, ranges) if isinstance(note, str) else None,
            "priority": priority, "eligible": eligible, "reason": reason, "inProgram": row.get("in_program", True),
            "origin": _origin(row)}


def _render(item):
    """One packet block: `### ‹block id› · ‹class› · ‹handle› · ‹title› …` (the id, select_sources' B0001 …, first
    when the item has one), its Source line, then its note text or windows."""
    archive = " (archived)" if item["provenance"]["kind"] == "archive" else ""
    lines = ", ".join(f"{a}–{b}" for a, b in item["ranges"])
    where = ("its head and tail here, the middle elided" if item.get("cropped") else
             "whole self note" if item["full"] else f"selected self-note lines {lines} of {item['lineCount']}")
    author = (f" · Conductor -{item['conductor']:03d}" if item.get("conductor") is not None else "")
    if item.get("attribution"):
        author += f" · {item['attribution']}"
    block = f"{item['block']} · " if item.get("block") else ""
    return (f"### {block}{item['class']} · {item['handle']} · {item['title']}{archive}{author}\n"
            f"Source: {item['id']} · parent: {item.get('parent') or 'none'} · {where} · "
            f"created: {_clock(item['createdAt'])} · modified: {_clock(item['modifiedAt'])} · "
            f"completed: {item.get('completed')}\n\n{item['text'] or ''}")


def _decision_owner(row, registry, index, sessions, report_references):
    note = row.get("note") or ""
    number_match = re.search(r"\b(?:session_number|conductor_number)\s*:\s*['\"]?(\d+)|\bConductor\s*-(\d+)\b", note, re.I)
    if number_match:
        return int(next(group for group in number_match.groups() if group)), "explicit session number"
    explicit = [entry["number"] for entry in registry if entry.get("sessionId") and entry["sessionId"] in note]
    if len(set(explicit)) == 1:
        return explicit[0], "explicit session identity"
    referenced = {hit["id"] for handle in _references(note) if (hit := index.resolve(handle))}
    by_report = [entry["number"] for entry in registry if entry.get("report") and
                 (report := index.resolve(entry["report"])) and report["id"] in referenced]
    by_report += report_references.get(row["id"], [])
    if len(set(by_report)) == 1:
        return by_report[0], "report evidence reference"
    return _interval_owner(row, registry, sessions)


def _interval_owner(row, registry, sessions):
    by_id = {session.get("id"): session for session in _sessions(sessions)}
    intervals = [(entry["number"], _seconds((by_id.get(entry.get("sessionId"), {}).get("time") or {}).get("created"), native=True))
                 for entry in registry]
    known = [(number, started) for number, started in intervals if started is not None]
    created = _seconds(row.get("created_at"))
    for position, (number, started) in enumerate(known):
        end = known[position + 1][1] if position + 1 < len(known) else math.inf
        if created is not None and started <= created < end:
            return number, "observed session interval; authorship uncertain"
    return None, "unassigned chronological record; authorship uncertain"


def _leg_owner(row, registry, sessions, report_references):
    """The Conductor a leg belongs to: its title's conductor number, else the one registry report citing it, else
    the session interval its socket was written in; never a number its prompt merely mentions."""
    title = re.search(r"\bconductor\s*-?\s*(\d{1,4})\b", row.get("title") or row.get("name") or "", re.I)
    if title:
        return int(title[1]), "the leg title's Conductor"
    by_report = set(report_references.get(row["id"], []))
    if len(by_report) == 1:
        return by_report.pop(), "report evidence reference"
    return _interval_owner(row, registry, sessions)


def _leg_place(row, index, classes, root):
    """(unit row or None, leg label) for one leg socket: the nearest Unit/Wave/Chain/Phase/Stage/scope container
    above it, else its topmost container below the root; the leg's own "Leg N" when its title names one."""
    unit, top = None, None
    parent = index.rows.get(row.get("parent_id"))
    while parent and not (root and parent["id"] == root["id"]):
        if classes.get(parent["id"]) == "scope" or UNIT_TITLE.search(parent.get("title") or ""):
            unit = parent
            break
        top = parent
        parent = index.rows.get(parent.get("parent_id"))
    match = LEG_TITLE.search(row.get("title") or "")
    return unit or top, f"Leg {match[1]}" if match else None


def _consolidation(row):
    """A consolidator's record, or None: its kind (FINAL or PREFIX), form, status and declared scope, read from the
    Toolkit's title (`⚖️ CONSOLIDATION · accepted · FINAL · covers U47 · rev 1 · SYNTHESIZE`) or, without that title,
    from its own gate record (`artifact: Consolidation`); what the title omits comes from the gate record, else the
    consolidator's dispatch. A record whose kind cannot be read counts as a FINAL, so it is never lost."""
    title, note = row.get("title") or row.get("name") or "", row.get("note") or ""
    gate = (_block(note, "gate_record") if "gate_record" in note
            and re.search(r"\bartifact\s*:\s*['\"]?consolidation\b", note, re.I) else {})
    if not CONSOLIDATION_TITLE.search(title) and str(gate.get("artifact") or "").lower() != "consolidation":
        return None
    record = gate or (_block(note, "dispatch") if "dispatch" in note else {})
    covers = record.get("covers") if isinstance(record.get("covers"), dict) else {}
    scope = covers.get("scope")
    scope = scope[0] if isinstance(scope, list) and scope else scope
    kind = CONSOLIDATION_KIND.search(title)
    kind = kind[1] if kind else str(record.get("kind") or "").upper()
    form, status = CONSOLIDATION_FORM.search(title), CONSOLIDATION_STATUS.search(title)
    return {"kind": kind if kind in ("FINAL", "PREFIX") else "FINAL",
            "form": form[1] if form else str(record.get("form") or "").upper() or None,
            "status": status[1] if status else str(record.get("status") or "") or None,
            "scope": str(scope) if isinstance(scope, str) and scope.strip() else None}


def _consolidations(rows, index, classes, root, quick=None):
    """Every consolidator's record that is primary evidence: each FINAL, and the current PREFIX of each scope that has
    no FINAL yet (the newest at its scope; it absorbs the earlier ones). A PREFIX inside a scope whose FINAL exists, at
    that scope or any enclosing one, or behind a newer PREFIX at its scope, is superseded: {id: reason}.
    A scope is the declared `covers.scope`, else the nearest unit-like container, else the program for a record
    directly under the root; a record whose parent lies outside the inventory (an archived one read by reference) has
    an unknown scope, never the program's, and is matched by its title's `covers ‹…›` words instead.
    Returns ({id: record with kind, form, status, scope row, scopeKnown}, {id: superseded reason})."""
    root_id = (root or {}).get("id")
    records = {}
    for row in rows:
        if classes.get(row["id"]) != "consolidation" or not (info := _consolidation(row)):
            continue
        declared = index.resolve(info["scope"]) if info["scope"] else None
        scope = declared or _leg_place(row, index, classes, root)[0]
        program = scope is None and row.get("parent_id") == root_id
        covers = COVERS.search(row.get("title") or row.get("name") or "")
        keys = {("row", scope["id"]) if scope else ("row", root_id) if program else ("self", row["id"])}
        if covers:
            keys.add(("covers", " ".join(covers[1].split()).lower()))
        records[row["id"]] = {**info, "scope": None if scope and scope["id"] == root_id else scope,
                              "scopeKnown": scope is not None or program, "keys": keys}
    summary = _record_handle((quick or {}).get("history_summary"))
    summary = index.resolve(summary) if summary else None
    if summary and classes.get(summary["id"]) in ("working", "consolidation"):
        records.setdefault(summary["id"], {"kind": "history summary", "form": None, "status": None, "scope": None,
                                           "scopeKnown": True, "keys": {("self", summary["id"])}})

    def group(record):  # the scope a PREFIX's newer sibling replaces it within
        return next((key for key in sorted(record["keys"]) if key[0] == "row"),
                    next((key for key in sorted(record["keys"]) if key[0] == "covers"), min(record["keys"])))

    closed = set().union(*(record["keys"] for record in records.values() if record["kind"] == "FINAL"))
    superseded, newest = {}, {}
    for identifier, record in records.items():
        if record["kind"] != "PREFIX":
            continue
        row, ancestors = index.rows[identifier], set()
        parent = index.rows.get(row.get("parent_id"))
        while parent and parent["id"] not in ancestors:
            ancestors.add(parent["id"])
            parent = index.rows.get(parent.get("parent_id"))
        if (record["keys"] | {("row", ancestor) for ancestor in ancestors}) & closed:
            superseded[identifier] = "A PREFIX whose scope has its FINAL: the FINAL carries it forward"
            continue
        clock = (_seconds(row.get("created_at")) or 0, row.get("order", 0), identifier)
        if group(record) not in newest or clock > newest[group(record)][0]:
            newest[group(record)] = (clock, identifier)
    current = {identifier for _, identifier in newest.values()}
    for identifier, record in records.items():
        if record["kind"] == "PREFIX" and identifier not in superseded and identifier not in current:
            superseded[identifier] = "An earlier PREFIX: a later PREFIX at its scope carries it forward"
    return {identifier: record for identifier, record in records.items() if identifier not in superseded}, superseded


def _class(row):
    tags, title, note = _tags(row), row.get("title") or row.get("name") or "", row.get("note") or ""
    for tag, kind in (("prog-skyview", "skyview"), ("prog-brief", "brief"), ("prog-report", "report"),
                      ("prog-decision", "decision"), ("prog-human", "human"), ("prog-result", "quick_leg"),
                      ("prog-card", "card"), ("prog-ledger", "ledger")):
        if tag in tags:
            return kind
    if _consolidation(row):
        return "consolidation"
    if re.search(r"\bSkyView\b", title, re.I):
        return "skyview"
    if AUTHORIZATION_TITLE.search(title):
        return "authorization"  # Dan's Authorization: guaranteed history (select_sources), never a soft working note
    if _block(note, "conductor_state") or re.search(r"^\W*ConductorState\b", title, re.I):
        return "state"
    if re.search(r"^\W*(?:program\s+)?Ledger\b", title, re.I):
        return "ledger"
    if re.search(r"^\W*Master\s*Spec\b|^\W*MasterSpec\b", title, re.I) or "prog-spec" in tags:
        return "plan"
    if tags.intersection({"prog-wave", "prog-unit", "prog-chain", "prog-scope"}) or re.search(r"\b(?:Wave|Unit|Chain)\s+\d", title, re.I):
        return "scope"
    return "working"


CARD_PURPOSE_HEAD = "### Card Purpose"
CARD_SNAPSHOT_HEAD = "### Card Result/Owed (dated snapshot)"


# @beacon[
#   id=oc-view-story@card_text,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The one renderer of the 📇 card's parts for every boom reader (the packet's frame and build_prompt's fallback alike): each present part as `Key · ‹UTC clock› · ‹by›:` then its text; Owed (the card's items list) one `- item` line each, or `none` when the card owes nothing.,
# ]
def card_text(card, keys):
    """The card's parts in `keys` order (Room card projection: Purpose and Result carry `text`, Owed a list
    of `items`). A part the card lacks is left out; an Owed with no items says `none`, as the card's note does."""
    out = []
    for key in keys:
        part = (card or {}).get(key)
        if not part:
            continue
        if not isinstance(part, dict):
            text = str(part)
        elif key == "owed" and "items" in part:
            text = "\n".join(f"- {item}" for item in part.get("items") or []) or "none"
        else:
            text = part.get("text")
        if text:
            stamp = f" · {_clock(_seconds(part.get('at')))} · {part.get('by') or 'unknown author'}" if isinstance(part, dict) else ""
            out.append(f"{key.title()}{stamp}:\n{text}")
    return "\n\n".join(out)


def card_frame(card, keys=("purpose", "result", "owed")) -> str:
    """The card's head of the frame: its Purpose under CARD_PURPOSE_HEAD, then its Result and Owed under
    CARD_SNAPSHOT_HEAD (the dated snapshot the writer's rules qualify); each section only when the card has it."""
    sections = []
    if "purpose" in keys and (purpose := card_text(card, ("purpose",))):
        sections.append(f"{CARD_PURPOSE_HEAD}\n\n{purpose}")
    if snapshot := card_text(card, tuple(key for key in ("result", "owed") if key in keys)):
        sections.append(f"{CARD_SNAPSHOT_HEAD}\n\n{snapshot}")
    return "\n\n".join(sections)


def _frame_item(item):
    """One orientation item as the frame shows it: whole (_render), cropped head and tail (fit_frame's crop), or a
    current Brief by reference (fit_frame's first step)."""
    if not item.get("byReference"):
        return _render(item)
    rev = re.search(r"\brev\s*(\d+)\b", str(item.get("title") or ""), re.I)
    facts = [str(item["handle"])]
    if item.get("conductor") is not None:
        facts.append(f"for -{item['conductor']:03d}")
    if rev:
        facts.append(f"rev {rev.group(1)}")
    facts.append(f"{len(item.get('text') or ''):,} characters")
    block = f"{item['block']} · " if item.get("block") else ""
    return (f"### {block}{item['class']} · {item['handle']} · {item['title']} · by reference here\n"
            f"- {' · '.join(facts)}: a current Brief, not inline because the frame was over its limit; read it with "
            "node.read offset/limit.")


# @beacon[
#   id=oc-view-story@frame_text,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The one frame builder: the orientation every boom reader gets first (the direct and gathered writer through build_prompt, the standing and delta gatherer and the tool gatherer inline in their first message, the answering agent), the 📇 card whole (its Purpose, then its Result and Owed as a dated snapshot, card_frame) and then the SkyView, the current Briefs and a quick program's assignment whole; tool mode appends its other-sources index after it, and fit_frame is its long-frame fallback.,
# ]
def frame_text(card, items) -> str:
    """The packet's `orientation`: card_frame(card), then each orientation item (select_sources' selected SkyView,
    current Briefs and quick assignment, in their selected order) whole, or as fit_frame shaped it."""
    return "\n\n".join(part for part in (card_frame(card), *(_frame_item(item) for item in items)) if part)


FRAME_FLOOR = 4_000  # the least fit_frame keeps of a cropped Brief or SkyView, head and tail


# @beacon[
#   id=oc-view-story@fit_frame,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Long-frame fallback when card, SkyView, current Briefs and quick assignment exceed the caller's limit (half its ceiling): turns older Briefs into reference lines, then head/tail crops the newest Brief and SkyView around a handle pointer while keeping the card, assignment and appended index whole.,
# ]
def fit_frame(packet, card, limit_characters):
    """→ (orientation, record): the packet's orientation within `limit_characters` where §4 can bring it there, and
    what it did ({"limitCharacters", "beforeCharacters", "afterCharacters", "byReference", "cropped"}), or the
    orientation untouched and None. The packet's items and its file keep every text whole; only the frame changes."""
    orientation = str((packet or {}).get("orientation") or "")
    if len(orientation) <= limit_characters:
        return orientation, None
    items = [dict(item) for item in (packet or {}).get("items") or [] if item.get("section") == "orientation"]
    briefs = [item for item in items if item.get("class") == "brief"]
    newest = max(briefs, key=lambda item: (item.get("createdAt") or 0, item.get("order") or 0)) if briefs else None
    record = {"limitCharacters": limit_characters, "beforeCharacters": len(orientation), "byReference": [], "cropped": []}
    for item in briefs:
        if item is not newest:
            item["byReference"] = True
            record["byReference"].append(item["handle"])
    text = frame_text(card, items)
    for item in [newest, *(item for item in items if item.get("class") == "skyview")]:
        body = str((item or {}).get("text") or "")
        if item is None or len(text) <= limit_characters or len(body) <= FRAME_FLOOR:
            continue
        keep = max(FRAME_FLOOR, len(body) - (len(text) - limit_characters) - 200)
        if keep >= len(body):
            continue
        head = keep * 2 // 3
        line = (f"\n… [{len(body) - keep:,} characters elided: the whole text is {item['handle']}; read it with "
                "node.read offset/limit] …\n")
        item.update(text=body[:head] + line + body[len(body) - (keep - head):], cropped=True)
        record["cropped"].append({"handle": item["handle"], "class": item["class"], "elidedCharacters": len(body) - keep})
        text = frame_text(card, items)
    record["afterCharacters"] = len(text)
    return text, record


def _leg_list(sockets, candidates, selected, index, classes, root, *, ordered=False):
    """Every leg of the program, in history order, for the gatherer's brief: handle, title, unit, leg, status
    ("result", "no Result yet" or "unread"), Conductor, rendered size and whether the packet carries it. A leg
    whose title names no "Leg N" is numbered by its place among its unit's legs. `ordered` keeps the given order
    (a quick program's legs, already in the packet's order)."""
    items = {item["id"]: item for item in candidates if item["class"] in ("leg", "quick_leg")}
    chosen = {id(item) for item in selected}
    out = []
    for row, status in sockets:
        item = items.get(row["id"])
        unit, label = _leg_place(row, index, classes, root)
        out.append({"id": row["id"], "handle": row.get("ap_id") or row["id"], "title": row.get("title") or row.get("name") or "",
                    "class": (item or {}).get("class"),
                    "unit": {"handle": unit.get("ap_id") or unit["id"], "title": unit.get("title") or ""} if unit else None,
                    "leg": label, "status": status, "conductor": (item or {}).get("conductor"),
                    "createdAt": _seconds(row.get("created_at")), "order": row.get("order", 0),
                    "lines": [item["ranges"][0][0], item["ranges"][-1][1]] if item and item["ranges"] else None,
                    "lineCount": (item or {}).get("lineCount"),
                    "characters": len(_render(item)) if item and item["text"] is not None else 0,
                    "inPacket": bool(item) and id(item) in chosen})
    by_unit = defaultdict(list)
    for entry in out:
        by_unit[(entry["unit"] or {}).get("handle")].append(entry)
    for group in by_unit.values():
        group.sort(key=lambda entry: (entry["createdAt"] if entry["createdAt"] is not None else math.inf, entry["order"]))
        for number, entry in enumerate(group, 1):
            entry["leg"] = entry["leg"] or f"leg {number} of {len(group)}"
    if not ordered:
        out.sort(key=lambda entry: (entry["conductor"] if entry["conductor"] is not None else math.inf,
                                    entry["createdAt"] if entry["createdAt"] is not None else math.inf, entry["order"]))
    return out


def _crop(text, width):
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"


def _consolidation_list(records, candidates, selected):
    """Every consolidator's record the packet guarantees (_consolidations), in history order, for the gatherer's brief:
    handle, title, kind (FINAL, PREFIX or a quick program's history summary), form, state, scope, Conductor, rendered
    size and whether the packet carries it (an unread note is listed, not carried)."""
    chosen = {id(item) for item in selected}
    out = []
    for item in candidates:
        if item["class"] != "consolidation" or item["id"] not in records:
            continue
        record, scope = records[item["id"]], records[item["id"]]["scope"]
        out.append({"id": item["id"], "handle": item["handle"], "title": item["title"], "kind": record["kind"],
                    "form": record["form"], "state": record["status"],
                    "scope": {"handle": scope.get("ap_id") or scope["id"][:8], "title": scope.get("title") or ""} if scope else None,
                    "scopeKnown": record["scopeKnown"],
                    "conductor": item["conductor"], "createdAt": item["createdAt"], "order": item["order"],
                    "lineCount": item["lineCount"], "read": item["text"] is not None,
                    "characters": len(_render(item)) if item["text"] is not None else 0, "inPacket": id(item) in chosen})
    out.sort(key=lambda entry: (entry["conductor"] if entry["conductor"] is not None else math.inf,
                                entry["createdAt"] if entry["createdAt"] is not None else math.inf, entry["order"]))
    return out


# @beacon[
#   id=oc-view-story@select_sources,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Selects whole reports Ledger decisions actual quick legs, the consolidators' records (every FINAL and each open scope's current PREFIX, whole and guaranteed, in history order beside its scope; a superseded PREFIX is left out with its reason) and a full program's leg Results (every in-program prog-result socket's Result section, whole and guaranteed like a report, in history order beside its Conductor; the prompt above it stays a soft working note) with measured coverage and the consolidations and legs lists the table of contents describes; for Room-backed tenure rows resolves current and historical Briefs strictly from sessions.seat_input and seat messages (disclosing honest not known on a full program when neither home names a Brief, preserving pure fixture briefs when briefs_source is absent); the current overlays are the live plan, scope, Ledger, ConductorState (the root's direct child carrying that record) and the live StageConfiguration (Room's stage_config_handle when the caller passes policy_data, else the live ConductorState's record), guaranteed; an earlier-record, archived, outside or completed plan/scope/Ledger is guaranteed history labelled not current, every other ConductorState copy soft history, Dan's Authorization (by title) guaranteed history; each selected block gets its id (B0001 …, the changes file C…), the first field of its heading; its orientation is the one frame every reader gets first (frame_text: the 📇 card whole, its Result and Owed a dated snapshot, then the SkyView, current Briefs and a quick assignment); a delta carries only records changed since the base cut (orientation and overlays only when they changed, the card always) and re-offers changes a gathered delta skipped; program inventory membership or explicit registry and actual-job ownership permits cadence while unrelated outside context and orientation exceptions remain distinct; the untagged Conductor sessions archive fixture is never selected as a soft working note, since the interface it backs already carries every row; the boom's 🧾 Answer nodes and anything under them are never selected or counted as changes (without_answers).,
# ]
def select_sources(rows, interface, *, card=None, previous_cut=None, delta=False, sessions=None, block_prefix="B",
                   program_kind=None, policy_data=None):
    """Select an ordinary full/delta bundle from complete normalized self-note rows.

    This is the public fixture seam. No hint, clock, I/O, native-session survival
    filter or rendered subtree parser participates in ordinary selection.
    All changed sources can supply delta context, but ``changed`` means program
    records only; the independent purpose fingerprint covers outside contracts.
    ``inProgram`` records discovery; ``programRecord`` also recognizes this
    program's registered reports and actual policy.job, even on direct recovery.
    A full program's leg Results and every consolidator's FINAL (or an open scope's
    current PREFIX) are priority 0 like its reports: never dropped by the soft
    target, and counted in the measured packet. ``legs`` lists every leg and
    ``consolidations`` every FINAL and current PREFIX.

    The current record overlays are the program's live ones: a plan, scope, Ledger or ConductorState from an
    earlier-record Dock, an archive or outside the program (or a completed plan or scope) is history, labelled not
    current; the one live ConductorState is the root's direct child carrying that record, every other copy soft
    history. The live StageConfiguration is a guaranteed overlay (Room's stage_config_handle when the caller passes
    policy_data; else the live ConductorState's record), Dan's Authorization guaranteed history. Each selected item
    gets its block id (``block_prefix`` B, the changes file's C, then 0001 … in packet order), the first field of
    its heading.
    """
    rows = [row for row in without_answers(rows) if not _registry_fixture(row)]
    rows = [inventory_row(dict(row), order) for order, row in enumerate(rows)]
    interface = interface.get("program_interface", interface) if isinstance(interface, dict) else {}
    pointer = registry_pointer(interface)
    archive_ids = HandleIndex(rows).candidates(pointer) if pointer else set()
    rows = [row for row in rows if row["id"] not in archive_ids]
    row_ids = {row["id"] for row in rows}
    root = next((row for row in rows if row.get("parent_id") not in row_ids), rows[0] if rows else None)
    root_note = (root or {}).get("note") or ""
    if not interface:
        # The caller passes Room's complete registry as interface["sessions"]; a bare row list cannot
        # read the root mirror's own rows, and a selection must never start I/O of its own.
        interface = (extract_yaml_block(root_note, "program_interface") or {}).get("program_interface") or {}
    registry = _normal_registry(interface)
    policy, quick = _block(root_note, "policy"), {}
    index, candidates, represented, missing = HandleIndex(rows), [], set(), []
    classes = {row["id"]: _class(row) for row in rows}
    if program_kind in ("full", "quick"):
        kind = program_kind
    elif isinstance(policy_data, dict) and policy_data.get("kind") in ("full", "quick"):
        kind = policy_data["kind"]
    else:
        kind = "quick" if policy.get("profile") == "quick" else "full"
    full_program = (kind == "full")
    if full_program:
        # A full program's worker sockets carry prog-result: each in-program one is a leg whose Result section is
        # guaranteed history, never an invented quick-leg history before -001. One outside the program is context.
        classes = {identifier: ("leg" if index.rows[identifier].get("in_program", True) else "working")
                   if kind == "quick_leg" else kind for identifier, kind in classes.items()}
    for entry in registry:
        if entry.get("briefs_source") == "room":
            resolved_briefs, briefs_known = _resolve_room_entry_briefs(entry, index, classes)
            entry["briefs"] = resolved_briefs
            entry["briefs_known"] = briefs_known
    newest = registry[-1] if registry else {}
    seed = interface.get("seed") if isinstance(interface.get("seed"), dict) else {}
    current_briefs = set(newest.get("briefs") or [])
    current_brief_ids = {hit["id"] for handle in current_briefs if (hit := index.resolve(handle))}
    skyview = _record_handle(seed.get("skyview"))
    seed_ids = {hit["id"] for key in ("master_spec", "masterspec", "ledger", "conductor_state")
                if (handle := _record_handle(seed.get(key))) and (hit := index.resolve(handle))}
    # The one live ConductorState (MasterSpec §9.2, `_state_record`): the root's program_interface.state
    # pointer, else the one root child titled ⚙️ ConductorState ·. Every other one is a copy.
    live_state = ((_state_record(root, rows)["node"] or {}).get("id")) if root else None
    # Read by reference, a record is current only when the seed or the live ConductorState declares it.
    live_record = _block(index.rows[live_state].get("note"), "conductor_state") if live_state in index.rows else {}
    # Room's stage_config_handle is the live authority; without it the live ConductorState names it. The root's
    # program_interface seed is history and is never re-promoted to the active StageConfiguration.
    stage_handle = (_record_handle(policy_data.get("stage_config_handle")) if isinstance(policy_data, dict)
                    else _record_handle(live_record.get("stage_configuration")))
    declared = seed_ids | {hit["id"] for key in ("master_spec", "ledger") for handle in _references(live_record.get(key))
                           if (hit := index.resolve(handle))}

    def not_current(row):
        """Why a plan, scope, Ledger or ConductorState row is not a current record overlay, or None when it is."""
        kind = classes[row["id"]]
        if kind == "state" and row["id"] != live_state:
            return "ConductorState copy (not current)"
        if row.get("earlier_record") or _archived(row) or not row.get("in_program", True) and row["id"] not in declared:
            return f"earlier {'Ledger' if kind == 'ledger' else kind} (not current)"
        if kind in ("plan", "scope") and row.get("completed"):
            return f"completed {kind} (not current)"
        return None
    report_ids, brief_numbers, report_references = {}, defaultdict(list), defaultdict(list)
    for entry in registry:
        for handle in entry["briefs"]:
            if brief := index.resolve(handle):
                brief_numbers[brief["id"]].append(entry["number"])
        if entry.get("report") and (report := index.resolve(entry["report"])):
            report_ids[report["id"]] = entry["number"]
            classes[report["id"]] = "report"
            for handle in _references(report.get("note")):
                if referred := index.resolve(handle):
                    report_references[referred["id"]].append(entry["number"])

    def add(row, kind, section, **kwargs):
        item = _item(row, kind, section, **kwargs)
        # Identity plus disjoint note windows, never title-based body duplication.
        used = [window for other in candidates if other["id"] == row["id"] for window in other["ranges"]]
        ranges = []
        for low, high in item["ranges"]:
            remaining = [(low, high)]
            for a, b in used:
                remaining = [(x, y) for start, end in remaining
                             for x, y in ((start, min(end, a - 1)), (max(start, b + 1), end)) if x <= y]
            ranges.extend(remaining)
        if not ranges and (used or item["text"]):
            return
        if not ranges and item["lineCount"] == 0:
            ranges = [(1, 0)]
        item["ranges"] = [list(window) for window in _merge_ranges(ranges)]
        item["text"] = _body(row["note"], item["ranges"]) if isinstance(row.get("note"), str) else None
        item["full"] = item["ranges"] == [[1, item["lineCount"]]]
        candidates.append(item)
        represented.add(row["id"])

    def reference(handle, kind, section, **kwargs):
        row = index.resolve(handle)
        if row:
            classes[row["id"]] = kind
            add(row, kind, section, **kwargs)
        elif handle:
            missing.append({"handle": handle, "class": kind, "reason": "Referenced source is absent from the observed inventory", "pending": True})
        return row

    if skyview:
        reference(skyview, "skyview", "orientation")
    for handle in newest.get("briefs") or []:
        reference(handle, "brief", "orientation", number=newest["number"], attribution="current Brief")
    job_handle = (_record_handle(((policy_data or {}).get("policy") or policy).get("job"))
                  if not full_program else "")
    job = index.resolve(job_handle) if job_handle else None
    if job:
        split = RESULT.search(job.get("note") or "")
        line = (job["note"].count("\n", 0, split.start()) + 1) if split else len((job.get("note") or "").splitlines()) + 1
        add(job, "assignment", "orientation", ranges=[(1, line - 1)], attribution="original quick assignment")
        classes[job["id"]] = "quick_leg"
    elif job_handle:
        reference(job_handle, "assignment", "orientation")
    # The program's StageConfiguration, by the seed's identity (as Part A and oc_preflight find it): a guaranteed
    # overlay, never orientation, so the frame does not grow. A quick program's seed names its own root: skipped.
    stage_row = index.resolve(stage_handle) if stage_handle else None
    if stage_handle and not (root and stage_row and stage_row["id"] == root["id"]):
        reference(stage_handle, "stage", "overlays",
                  attribution="the program's StageConfiguration: its configuration and the references it names")

    # Historical Briefs are deduplicated across the complete numeric registry.
    for entry in registry:
        for handle in entry["briefs"]:
            hit = index.resolve(handle)
            if handle not in current_briefs and not (hit and hit["id"] in current_brief_ids):
                reference(handle, "brief", "history", number=entry["number"], attribution="historical Brief, not current instructions")
        if entry.get("report"):
            reference(entry["report"], "report", "history", number=entry["number"])
    for row in rows:
        if classes[row["id"]] == "report" and row["id"] not in represented:
            report = _block(row.get("note"), "conductor_report")
            number = report.get("session_number")
            add(row, "report", "history", number=int(number) if str(number).isdigit() else None,
                attribution="report not linked in the registry")
        elif classes[row["id"]] == "decision":
            number, attribution = _decision_owner(row, registry, index, sessions, report_references)
            add(row, "decision", "history", number=number, attribution=attribution)
        elif classes[row["id"]] == "authorization":
            number, attribution = _decision_owner(row, registry, index, sessions, report_references)
            add(row, "authorization", "history", number=number, attribution="Dan's Authorization · " + attribution)

    # Existing quick legs are a history before promotion too. PARTIAL and its
    # resumed Result are one self note, not an invented extra leg or wave.
    legs = [row for row in rows if classes[row["id"]] == "quick_leg"]
    if job and job not in legs:
        legs.insert(0, job)
    for row in sorted(legs, key=lambda row: (0 if job and row["id"] == job["id"] else 1, row.get("order", 0), row["id"])):
        add(row, "quick_leg", "history", attribution="actual ordered Result leg; PARTIAL resumes in place")
    # A full program's leg Results: each worker socket's Result section (from its first Result or PARTIAL heading
    # to the end), whole, at the guaranteed priority, in history order beside its Conductor's reports and decisions.
    # Only the Result is guaranteed: the prompt above it, and a socket with no Result yet, stay soft working notes.
    sockets = []
    for row in rows:
        if classes[row["id"]] != "leg":
            continue
        note = row.get("note")
        split = RESULT.search(note) if isinstance(note, str) else None
        sockets.append((row, "result" if split else "no Result yet" if isinstance(note, str) else "unread"))
        if isinstance(note, str) and not split:
            continue
        number, attribution = _leg_owner(row, registry, sessions, report_references)
        line = note.count("\n", 0, split.start()) + 1 if split else 1
        add(row, "leg", "history", ranges=[(line, len(note.splitlines()))] if split else None, number=number,
            attribution="leg Result, its socket's Result section · " + attribution)
    # The consolidators' records: every FINAL, and each open scope's current PREFIX (a quick program's current history
    # summary too), whole at the guaranteed priority, in history order beside its scope's legs and decisions. A
    # superseded PREFIX (its scope's FINAL, or a later PREFIX, carries it forward) is left out, with its reason.
    consolidations, superseded = _consolidations(rows, index, classes, root, quick)
    for identifier in superseded:
        classes[identifier] = "working"
    for row in rows:
        if not (record := consolidations.get(row["id"])):
            continue
        classes[row["id"]] = "consolidation"
        number, attribution = _leg_owner(row, registry, sessions, report_references)
        if number is None and (citing := report_references.get(row["id"])):
            # Later reports cite a FINAL as standing history: the first one citing it is where it landed.
            number, attribution = min(citing), "the first report citing it"
        scope = record["scope"]
        where = (f"{_crop(scope.get('title'), 90)} {scope.get('ap_id') or scope['id'][:8]}" if scope else
                 "the program" if record["scopeKnown"] else "as its title names it")
        what = {"FINAL": "the consolidator's FINAL", "PREFIX": "the consolidator's current PREFIX (no FINAL yet)",
                "history summary": "the quick program's current history summary"}[record["kind"]]
        add(row, "consolidation", "history", number=number, attribution=f"{what} · scope: {where} · {attribution}")

    primary_rows = [row for row in rows if classes[row["id"]] in {"report", "decision", "plan", "scope", "quick_leg",
                                                                   "consolidation", "stage", "authorization"}
                    or row["id"] == live_state or root and row["id"] == root["id"]]
    referenced = {hit["id"] for row in primary_rows for handle in _references(row.get("note")) if (hit := index.resolve(handle))}
    # Explicit human accounts, including cited Navigator accounts, have meaning
    # ordinary worker children need not have. Keep only one newest unlinked
    # major-scope overview, not every worker's human child.
    overviews = {}
    for row in rows:
        parent = index.rows.get(row.get("parent_id"), {})
        if classes[row["id"]] == "human" and classes.get(parent.get("id")) == "scope":
            key = parent["id"]
            if key not in overviews or (row.get("created_at") or 0, row.get("order", 0)) > (overviews[key].get("created_at") or 0, overviews[key].get("order", 0)):
                overviews[key] = row
    for row in rows:
        identifier, kind = row["id"], classes[row["id"]]
        if identifier in represented and kind != "leg":
            continue
        if kind == "leg":
            # A leg's prompt above its Result (add() keeps only the lines its Result left) or a socket with no
            # Result yet: the ordinary soft working-note fallback, as before.
            add(row, "working", "history", priority=2 if identifier in referenced else 3,
                reason="A leg socket's prompt above its Result" if identifier in represented else
                "A leg socket with no Result section yet")
        elif identifier in superseded:
            add(row, "working", "history", priority=3, eligible=False, reason=superseded[identifier])
        elif root and identifier == root["id"]:
            add(row, "program", "overlays")
        elif kind in {"plan", "scope", "ledger", "state"} and (why := not_current(row)):
            # Not a current record: history, in its Conductor's interval. A ConductorState copy (verbatim, pruned
            # history, an earlier record's) is soft, kept when there is room; an earlier plan, scope or Ledger stays
            # guaranteed, labelled not current.
            number, interval = _interval_owner(row, registry, sessions)
            why = f"{why} · {interval}" if number is not None else why
            if kind == "state":
                add(row, kind, "history", number=number, attribution=why, priority=2 if identifier in referenced else 3,
                    reason="A ConductorState copy: the live one is the root's direct child carrying that record")
            else:
                add(row, kind, "history", ranges=_windows(row.get("note") or "", plan=kind in {"plan", "scope"}),
                    number=number, attribution=why)
        elif kind in {"plan", "scope", "ledger", "state"}:
            add(row, kind, "overlays", ranges=_windows(row.get("note") or "", plan=kind in {"plan", "scope"}),
                attribution="current plan/scope overlay" if kind in {"plan", "scope"} else None)
        elif kind == "human":
            parent_kind = classes.get(row.get("parent_id"))
            parent = index.rows.get(row.get("parent_id"), {})
            explicit = identifier in referenced
            linked = parent_kind in {"report", "decision"}
            overview = row in overviews.values()
            eligible = explicit or linked or overview
            duplicate = bool((row.get("note") or "").strip()) and (row.get("note") or "").strip() in (parent.get("note") or "")
            if duplicate:
                eligible = False
            numbers = report_references.get(identifier) or ([report_ids[row["parent_id"]]] if row.get("parent_id") in report_ids else [])
            add(row, kind, "history", number=min(numbers) if numbers else None,
                priority=1 if explicit or linked else 2, eligible=eligible,
                reason=None if eligible else "Exact explanatory body already present in its report/decision" if duplicate else
                "Unreferenced worker human account; not part of the ordinary explanatory selection")
        elif kind == "card":
            # A supplied local card is rendered once below; its AP still belongs
            # to the observed cut and fresh identities-only inventory.
            add(row, kind, "overlays", eligible=not bool(card),
                reason="The supplied card projection is rendered once" if card else None)
        elif kind in {"brief", "skyview"}:
            add(row, kind, "history", priority=2, attribution="unlinked historical orientation")
        else:
            add(row, "working", "history", priority=2 if identifier in referenced else 3,
                reason="Referenced working self note" if identifier in referenced else "Least-covering unreferenced working-note fallback")

    # Referenced selected explanations may themselves point to useful Navigator
    # accounts or working notes already present in the complete cached inventory.
    explanation_refs = {hit["id"] for item in candidates if item["class"] == "human" and item["eligible"]
                        for handle in _references(item["text"]) if (hit := index.resolve(handle))}
    for item in candidates:
        if item["id"] in explanation_refs and item["class"] in {"human", "working"}:
            item.update(eligible=True, priority=min(item["priority"], 2), reason="Referenced by a selected explanatory account")

    versions = {row["id"]: {**_version(row), "class": "program" if root and row["id"] == root["id"] else classes[row["id"]]} for row in rows}
    primary_records = set(report_ids)
    if job:
        primary_records.add(job["id"])
    for identifier, version in versions.items():
        # Location cannot revoke explicit ownership. Conversely, a report/result
        # tag or an arbitrary outside link does not establish primary ownership.
        version["programRecord"] = bool(version["inProgram"] or identifier in primary_records)
    for item in candidates:
        item["programRecord"] = versions[item["id"]]["programRecord"]
    old_nodes = (previous_cut or {}).get("nodes") or {}
    changed_ids = {identifier for identifier, version in versions.items() if _different(old_nodes.get(identifier), version)}
    # A change a gathered delta was offered but did not incorporate stays a change:
    # it is offered again until an account actually incorporates it. It never makes
    # an update due on its own (only real record changes do).
    offered_ids = changed_ids | {identifier for identifier in versions
                                 if (old_nodes.get(identifier) or {}).get("pendingChange")}
    # Disappearing from one discovery scope is not proof of new work: archive
    # relocation or a moved container can change discovery without changing a
    # source. Direct registry references above still recover those reports.
    # Do not spend a generation on an outside explanation alone. Keep those
    # changed identities for selection/cuts when a build is otherwise due.
    changed = None if previous_cut is None else any(versions[identifier]["programRecord"] for identifier in changed_ids)
    changed_reports = {item["conductor"] for item in candidates if item["class"] == "report" and item["id"] in changed_ids}
    all_size = sum(len(_render(item)) for item in candidates if item["eligible"] and item["text"] is not None)
    clocks = [clock for version in versions.values() for clock in [version["createdAt"], version["modifiedAt"]]]
    clocks = [clock for clock in clocks if clock is not None]
    complex_program = (clocks and max(clocks) - min(clocks) >= 7 * 86400) or sum(item["class"] in {"decision", "scope", "consolidation"} for item in candidates) >= 100
    target = SMALL_TOKENS if all_size <= SMALL_TOKENS * 4 else LARGE_TOKENS if complex_program else STORY_TOKENS
    selected, omitted = [], []
    total = 0
    for item in sorted(candidates, key=lambda item: (item["priority"], item["order"], item["id"], item["ranges"])):
        reason = None
        if item["text"] is None:
            missing.append({"id": item["id"], "handle": item["handle"], "class": item["class"],
                            "reason": "Self note was not read", "pending": True})
            continue
        if not item["eligible"]:
            reason = item["reason"]
        elif delta and previous_cut is not None and item["id"] not in offered_ids:
            # A delta carries changed records only: orientation and overlays (plans,
            # scopes, Ledger, ConductorState, the root) too, only when they changed.
            if item["section"] != "history" or not (item["class"] in {"brief", "decision", "human"}
                                                    and item.get("conductor") in changed_reports):
                reason = "Unchanged since the base account; the base retains this evidence"
        size = len(_render(item))
        if reason is None and item["priority"] >= 2 and total + size > target * 4:
            reason = "Secondary explanation/working-note fallback omitted before the primary chronological spine at the soft input target"
        if reason:
            omitted.append({"id": item["id"], "handle": item["handle"], "class": item["class"], "ranges": item["ranges"],
                            "reason": reason, **_measure(_render(item))})
        else:
            selected.append(item)
            total += size

    section_order = {"orientation": 0, "history": 1, "overlays": 2}
    type_order = {"brief": 0, "report": 1, "decision": 2, "authorization": 2, "leg": 2, "consolidation": 2, "human": 3,
                  "working": 4}
    selected.sort(key=lambda item: (section_order[item["section"]],
                                   -2 if item["class"] == "quick_leg" else item["conductor"] if item["conductor"] is not None else (math.inf if registry and item["section"] == "history" else -1),
                                   type_order.get(item["class"], 0), item["createdAt"] if item["createdAt"] is not None else math.inf,
                                   item["order"], item["id"], item["ranges"]))
    leg_positions = [position for position, item in enumerate(selected) if item["class"] == "quick_leg"]
    ordered_legs = sorted((selected[position] for position in leg_positions), key=lambda item: (item["order"], item["id"]))
    for position, item in zip(leg_positions, ordered_legs):
        selected[position] = item
    # Block ids in packet order, the first field of each block's heading (_render): the table of contents (packet_toc)
    # and `rg -n '^### B[0-9]{4} · '` find every block by it. The changes file's are C… (block_prefix).
    for number, item in enumerate(selected, 1):
        item["block"] = f"{block_prefix}{number:04d}"
    # Preserve an incorporated unchanged version on a delta; metadata alone does
    # not magically incorporate unread or deliberately omitted sources.
    for identifier, version in versions.items():
        if delta and identifier not in changed_ids and identifier in old_nodes:
            for field in ("incorporated", "pending", "ranges", "omissions", "pendingChange"):
                if field in old_nodes[identifier]:
                    version[field] = old_nodes[identifier][field]
        own = [item for item in selected if item["id"] == identifier]
        if own:
            version["ranges"] = [list(window) for window in _merge_ranges([tuple(window) for item in own for window in item["ranges"]])]
            version["incorporated"], version["pending"] = True, False
            version.pop("pendingChange", None)
            count = own[0]["lineCount"]
            version["omissions"] = _missing_ranges(version["ranges"], count)
        elif any(item["id"] == identifier for item in omitted):
            version["deliberatelyOmitted"] = [item["reason"] for item in omitted if item["id"] == identifier]
    legs = _leg_list(sockets if full_program else
                     [(index.rows[item["id"]], "result") for item in candidates if item["class"] == "quick_leg"],
                     candidates, selected, index, classes, root, ordered=not full_program)
    finals = _consolidation_list(consolidations, candidates, selected)

    purpose_card = (card or {}).get("purpose") or {}
    purpose_card = purpose_card.get("text") if isinstance(purpose_card, dict) else purpose_card
    # The purpose fingerprint covers every orientation source, selected or not: a delta
    # (which carries orientation only when it changed) fingerprints the same purpose.
    orientation = [item for item in candidates if item["section"] == "orientation" and item["eligible"]
                   and item["text"] is not None]
    purpose_fingerprint = _hash([purpose_card, [(item["id"], item["class"], _contract_text(item)) for item in orientation]])
    sections = {name: "\n\n".join(_render(item) for item in selected if item["section"] == name)
                for name in section_order}
    # The frame every reader gets first (frame_text): the card whole, its Result and Owed a dated snapshot, then the
    # SkyView, the current Briefs and a quick assignment. A delta's frame is the card and its changed orientation.
    briefs_unknown_notice = (
        "Current Briefs: not known (neither sessions.seat_input nor seat messages named a Brief)."
        if full_program and newest.get("briefs_known") is False
        else None
    )
    sections["orientation"] = frame_text(card, [item for item in selected if item["section"] == "orientation"])
    if briefs_unknown_notice and not delta:
        sections["orientation"] = (
            f"{sections['orientation']}\n\n{briefs_unknown_notice}"
            if sections["orientation"] else briefs_unknown_notice
        )
    card_overlay = card_text(card, ("result", "owed"))
    reported = [entry for entry in registry if entry.get("report")]
    highest = max(reported, key=lambda entry: entry["number"], default=None)
    report_versions = {}
    for entry in reported:
        report = index.resolve(entry["report"])
        report_versions[str(entry["number"])] = {"report": entry["report"], "id": report["id"] if report else None,
                                                **(versions[report["id"]] if report else {"modifiedAt": None, "fingerprint": None, "incorporated": False, "pending": True})}
    watermark = {"conductor": highest["number"] if highest else None, "report": highest["report"] if highest else None,
                 "modifiedAt": report_versions.get(str(highest["number"]), {}).get("modifiedAt") if highest else None}
    measurements = {kind: {"candidate": {"items": 0, "characters": 0, "bytes": 0, "estimatedTokens": 0},
                           "selected": {"items": 0, "characters": 0, "bytes": 0, "estimatedTokens": 0}} for kind in CLASSES}
    for key, items in (("candidate", candidates), ("selected", selected)):
        for item in items:
            measured = measurements[item["class"]][key]
            measured["items"] += 1
            for field, value in _measure(_render(item)).items():
                measured[field] += value
    inventory = [{key: value for key, value in item.items() if key not in {"text", "priority", "eligible"}}
                 | {"selected": item in selected, "pending": item["text"] is None} for item in candidates]
    qualifications = []
    if not registry:
        qualifications.append("No numeric Conductor registry; legacy/quick history is reconstructed from the observed records.")
    elif not reported and full_program:
        qualifications.append("No registry report pointers; available scopes, decisions and results provide the historical fallback.")
    if briefs_unknown_notice:
        qualifications.append(briefs_unknown_notice)
    result = {"program": (root or {}).get("id"), "handle": (root or {}).get("ap_id") or (root or {}).get("id"),
            "title": (root or {}).get("title") or "", "items": selected, "inventory": inventory,
            "cut": {"nodes": versions, "messages": {}}, "purposeFingerprint": purpose_fingerprint,
            "watermark": watermark, "reportVersions": report_versions, "measurements": measurements,
            "coverage": {"status": "partial" if missing else "complete", "trimmed": bool(omitted or any(not item["full"] for item in selected)),
                         "missing": missing, "omissions": omitted}, "registry": registry, "quick": quick if not full_program else None,
            "changed": changed, "selectionTargetTokens": target, "policy": POLICY, "qualifications": qualifications,
            "legs": legs, "consolidations": finals, **sections}
    result["measurements"]["purpose"] = {key: {"items": int(bool(purpose_card)), **_measure(card_text(card, ("purpose",)))}
                                             for key in ("candidate", "selected")}
    if card:
        for key in ("candidate", "selected"):
            measured = result["measurements"]["card"][key]
            measured["items"] += int(bool(card_overlay))
            for field, value in _measure(card_overlay).items():
                measured[field] += value
    result = _finalize(result)
    result["purposeSources"] = [{"id": item["id"], "handle": item["handle"], "class": item["class"],
                                  "ranges": item["ranges"], "contractFingerprint": _hash(_contract_text(item)),
                                  **{key: versions[item["id"]].get(key) for key in ("createdAt", "modifiedAt", "nameFingerprint", "selfBytes")}}
                                 for item in orientation]
    full = (select_sources(rows, interface, card=card, sessions=sessions, program_kind=program_kind,
                           policy_data=policy_data) if delta and previous_cut is not None else result)
    result["fullSelection"] = {key: full["coverage"][key] for key in ("characters", "bytes", "estimatedTokens")}
    result["fullEstimatedTokens"] = result["fullSelection"]["estimatedTokens"]
    return result


def _json_reply(reply):
    parsed = json.loads(reply) if isinstance(reply, str) else reply
    if isinstance(parsed, dict) and (parsed.get("error") or parsed.get("success") is False):
        raise RuntimeError(json.dumps(parsed.get("error") or parsed, ensure_ascii=False))
    return parsed


# @beacon[
#   id=oc-view-story@required_references,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Follows only the program's own records outside its inventory, by explicit ownership: Room/seed records, Room seat_input explicit Brief:/Briefs: and message ref handles (never arbitrary steer prose APs), registry Briefs and reports, policy.job, and conductor_state pointers (active_socket, result, results, record, master_spec, ledger).,
# ]
def _required_references(rows, interface):
    """The program's own records outside its observed inventory, by explicit ownership only."""
    seed = interface.get("seed") if isinstance(interface.get("seed"), dict) else {}
    out = []
    for key in ("skyview", "brief", "master_spec", "masterspec", "ledger", "conductor_state", "stage_configuration"):
        if handle := _record_handle(seed.get(key)):
            out.append(handle)
    for entry in _normal_registry(interface):
        if entry.get("briefs_source") == "room":
            out.extend(_ignition_brief_handles(entry.get("seat_input_message")))
            out.extend(_message_ref_handles(entry.get("seat_input_message")))
            for msg in entry.get("seat_messages") or ():
                if isinstance(msg, dict) and msg.get("kind") not in ("ring", "notice"):
                    out.extend(_message_ref_handles(msg))
        else:
            out.extend(entry["briefs"])
        if entry.get("report"):
            out.append(entry["report"])
    root_note = rows[0].get("note") or "" if rows else ""
    root_policy = _block(root_note, "policy")
    if job := _record_handle(root_policy.get("job")):
        out.append(job)
    index = HandleIndex(rows)
    primary_ids = {match for handle in out for match in index.candidates(handle)}
    for row in rows:
        if row.get("in_program", True) is False and row["id"] not in primary_ids:
            continue
        note = row.get("note") or ""
        policy = _block(note, "policy")
        if handle := _record_handle(policy.get("job")):
            out.append(handle)
        state = _block(note, "conductor_state")
        for key in ("active_socket", "result", "results", "record", "master_spec", "ledger"):
            out.extend(_references(state.get(key)))
    return list(dict.fromkeys(out))


def _guarded(note):
    return bool(re.search(r"^\s*(?:\d+\s*[|:]\s*)?[.…].*?(?:\d+\s+lines?\s+(?:elided|omitted)|\belision\b.*?\boffset\b)",
                          note, re.I | re.M))


# @beacon[
#   id=oc-view-story@read_reference,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reads a canonical whole cached self note with archive provenance and cheap ancestry metadata; the supported fallback shares node.read banner splitting so archive and elision disclosures never enter the note.,
# ]
async def _read_reference(wf, handle, order):
    """Read a durable source from cache, retaining the shared banner-aware whole-note fallback.

    This location witness is not ownership: selection recognizes registered
    reports and the actual policy.job separately from unrelated linked context.
    A shallow scry retains the root's entire note even at size_limit 1; its
    intentionally truncated child list is not a claim about a source subtree.
    """
    metadata, warning = {}, None
    try:
        ancestry = _json_reply(await wf.call("node", "ancestors", {"node_handle": handle, "detail": "full", "metrics": False, "markers": False}))
        metadata = ancestry["rows"][-1]
    except Exception as error:  # a useful body can remain qualified when metadata is unavailable
        warning = f"Source metadata unavailable for {handle}: {error}"
    banner = None
    try:
        reply = _json_reply(await wf.call("node", "scry", {"root_handle": handle, "depth": 0, "size_limit": 1,
                                                         "allow_anchor_dock": True}))
        root = reply.get("root") or {}
        identifier = root.get("id")
        expected = metadata.get("id") or metadata.get("uuid")
        if (not isinstance(identifier, str) or not isinstance(root.get("note"), str) or
                expected and identifier != expected or not expected and not HandleIndex([root]).candidates(handle) or
                _guarded(root["note"])):
            raise RuntimeError("Canonical whole cached self note unavailable")
        name, note = root.get("name") or "", root["note"]
        metadata = {**root, **metadata}
        banner = reply.get("archive_warning")
        if banner:
            metadata["archive_origin"] = reply.get("archived")
    except Exception:
        # Older adapters or an unavailable cached note can still provide the
        # supported live/archive read. Never refresh or treat a guard as a body.
        if hasattr(wf, "read_note_text"):
            text = await wf.read_note_text(handle)
            _json_reply_if_object(text)
            archived, name, note = split_node_read(text)
            if archived:
                banner = text.partition("\n")[0]
            note = re.sub(r"^\[note:[^\n]*\]\s*\n?", "", note.lstrip(), count=1)
        else:
            name, note = await wf.read_note(handle)
    if not isinstance(note, str) or _guarded(note) or name.startswith("⚠") and not banner:
        raise RuntimeError("Whole source note unavailable or guarded; not an evidence body")
    identifier = metadata.get("id") or metadata.get("uuid")
    if not identifier and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", handle, re.I):
        identifier = handle.lower()
    if not identifier:
        raise RuntimeError(warning or "Canonical source identity unavailable")
    raw = {**metadata, "id": identifier, "name": metadata.get("name") or name, "note": note, "order": order, "in_program": False}
    if banner:
        raw["_archive_banner"] = banner
    row = inventory_row(raw, order)
    if warning:
        row["metadataWarning"] = warning
    return row


def _json_reply_if_object(text):
    if isinstance(text, str) and text.lstrip().startswith("{"):
        try:
            value = _json_reply(text)
        except json.JSONDecodeError:
            return
        if isinstance(value, dict) and (value.get("mode") == "file" or value.get("output_file") or value.get("path_record")):
            raise RuntimeError("Artifact acknowledgement is not an evidence body")


def _plain_title(text):
    """A title without its leading AP-ID, the archives' 📦 marks and trailing tags (peek rows keep the AP-ID)."""
    text = re.sub(r"^\s*\[ap:[^\]]+\]\s*", "", str(text or ""))
    return re.sub(r"^(?:📦\s*)+", "", re.sub(r"(?:\s+#[\w-]+)+\s*$", "", text)).strip()


def _archive_rows(node, served=False):
    """An archive reports a note-less node's note as None: it is empty, not unread. `served`: the whole reply came
    from an archive file (every node in it, marked or not)."""
    if isinstance(node, dict):
        if (served or node.get("_nexus_archive")) and node.get("note") is None:
            node["note"] = ""
        for child in node.get("children") or []:
            _archive_rows(child, served)


async def _cut_ledger_earlier_records(wf, root, known=(), *, ledger_path=None):
    """Read the program's earlier-record Docks strictly from Unit 7's cut ledger (oc_archive_cut.ledger_read),
    loudly surfacing ledger_malformed, ledger_torn_tail, and every repair receipt, never dropping a cut,
    and treating delete/delete-attested strictly as Dock-to-file pairing (never current state)."""
    from oc_archive_cut import (
        LedgerMalformedError,
        LedgerTornTailError,
        inspect_ledger,
        ledger_read,
    )

    docks: list[tuple[str, str]] = []
    notes: list[str] = []
    missing: list[dict] = []
    file_pairings: dict[str, str] = {}
    seen = lambda handle: any(d == handle for d, _ in docks)

    try:
        events = ledger_read(ledger_path)
    except (LedgerMalformedError, LedgerTornTailError) as err:
        code = getattr(err, "code", type(err).__name__)
        notes.append(f"Earlier records cut ledger {code}: {err}")
        missing.append({"handle": str(ledger_path or "cuts.jsonl"), "class": "earlier record",
                        "pending": True, "reason": f"{code}: {err}"})
        # Preserve already-parsed valid events so no cut receipt is dropped while the damage stays visible.
        events = list((inspect_ledger(ledger_path) or {}).get("events") or [])

    for event in events:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("event") or "").strip().lower()
        if kind == "repair":
            at = event.get("at") or "not recorded"
            detail = event.get("reason") or event.get("detail") or event.get("dropped") or "cut ledger repaired"
            notes.append(f"Earlier records cut ledger repair ({at}): {detail}")
            continue
        if kind in ("delete", "delete-attested"):
            dock_id = event.get("dock")
            archive_file = event.get("archive") or event.get("archive_file") or event.get("file")
            if isinstance(dock_id, str) and dock_id.strip() and isinstance(archive_file, str) and archive_file.strip():
                file_pairings[dock_id.strip()] = archive_file.strip()
            continue
        if (kind == "cut" and event.get("dock")
                and (event.get("root") == root["id"] or (root.get("ap_id") and event.get("program") == root["ap_id"]))
                and not seen(event["dock"])):
            docks.append((event["dock"], "the cut ledger"))

    rows, records = [], []
    for dock, source in docks:
        try:
            reply = _json_reply(await wf.call("node", "scry", {"root_handle": dock, "size_limit": 0,
                                                              "allow_anchor_dock": True, "include_archives": True}))
            archived = bool(reply.get("archive_warning"))
            _archive_rows(reply.get("root"), archived)
            for child in reply.get("children") or []:
                _archive_rows(child, archived)
            inventory = inventory_from_scry(reply)
        except Exception as error:
            missing.append({"handle": dock, "class": "earlier record", "pending": True,
                            "reason": f"Earlier-record Dock named by {source} unavailable ({type(error).__name__}: {error})"})
            continue
        dock_row = inventory["root"]
        if dock_row["id"] == root["id"] or dock_row["id"] in known or any(record["dock"] == dock_row["id"] for record in records):
            continue
        archive_file = file_pairings.get(dock) or file_pairings.get(dock_row["id"]) or file_pairings.get(dock_row.get("ap_id") or "")
        mark = {"dock": dock_row["id"], "handle": dock_row.get("ap_id") or dock_row["id"], "archived": archived}
        if archive_file:
            mark["archiveFile"] = archive_file
        for row in inventory["rows"]:
            if archived or row.get("_nexus_archive"):
                row["archived"] = True
            row["earlier_record"] = mark
        rows.extend(inventory["rows"])
        rec = {"dock": dock_row["id"], "handle": dock_row.get("ap_id") or dock_row["id"],
               "title": _plain_title(dock_row.get("title")), "source": source,
               "nodes": len(inventory["rows"]), "archived": archived}
        if archive_file:
            rec["archiveFile"] = archive_file
        records.append(rec)
    return rows, records, notes, missing


def _left_out_archives(reply, live):
    """The archived subtrees a live-only read of the program left out, each one deliberate omission
    {id, handle, class, reason}: from one metadata-only, archive-inclusive peek of the root (`reply`; no note is read,
    so nothing archived for size comes back in full), an archived node (its 📦 mark) whose parent is live. An archived
    root's read is archive-served whole, so it leaves nothing out."""
    omissions = []
    for row in reply.get("rows") or [] if isinstance(reply, dict) else []:
        identifier = row.get("uuid") or row.get("id")
        if not identifier or identifier in live or row.get("parent_id") not in live:
            continue
        normalized = inventory_row({**row, "id": identifier, "note": None})
        if not normalized["title"].startswith("📦"):
            continue
        nodes = int(row.get("descendant_count") or 0) + 1
        size = row.get("subtree_bytes")
        omissions.append({"id": identifier, "handle": normalized.get("ap_id") or identifier, "class": "archived subtree",
                          "reason": f"{normalized['title']}: archived under the program ({nodes} node{'s' if nodes != 1 else ''}"
                                    + (f", {_toc_size(size)} bytes" if isinstance(size, int) else "")
                                    + "), so left out of this packet as it is out of Workflowy; read it by handle (an "
                                      "archived handle answers from its archive)"})
    return omissions


def _packet_items(packet):
    if not isinstance(packet, dict):
        return []
    if isinstance(packet.get("bundle"), dict):
        return _packet_items(packet["bundle"])
    return [item for item in packet.get("items") or [] if isinstance(item, dict) and isinstance(item.get("text"), str)]


def _apply_packet(result, packet, regather):
    """Reuse only exactly versioned covered windows; supplement everything else."""
    previous = _packet_items(packet)
    if regather or not previous or isinstance(packet, dict) and packet.get("policy", POLICY) != POLICY:
        return "regather"
    reused = 0
    for item in result["items"]:
        same = next((old for old in previous if old.get("id") == item["id"] and old.get("fingerprint") == item["fingerprint"]
                     and old.get("ranges") == item["ranges"] and old.get("text") == item["text"]), None)
        if same:
            # Item text is self-contained; no scratch pointers survive publication.
            item["text"] = same["text"]
            reused += 1
    return "reuse" if reused == len(result["items"]) else "supplement"


def _finalize(result, current=None):
    result["measurements"].pop("framing", None)
    old_render = _measure(result.get("text") or "")
    current = current or {"text": "", "messages": [], "errors": []}
    current_text = current.get("text") or ""
    if current_text:
        result["current"] = current_text
    for message in current.get("messages") or []:
        key = message.get("id") or _hash([message.get("sessionId"), message.get("at"), message.get("text")])
        result["cut"]["messages"][key] = {"sessionId": message.get("sessionId"), "at": message.get("at"),
                                               "fingerprint": _hash(message.get("text") or ""), "incorporated": True}
    for error in current.get("errors") or []:
        result["coverage"]["missing"].append({"class": "messages", "reason": str(error), "pending": True})
    heading = f"# Program evidence · {result.get('handle') or 'unknown'} · {result.get('title') or 'unknown title'}\n"
    mapping = ("Source order: the card (its Purpose, then its Result/Owed as a dated snapshot)/SkyView/current Briefs; "
               "oldest-first registry reports, decisions, the consolidators' "
               "FINALs (and an open scope's current PREFIX) and leg Results; "
               "current plan/state/whole Ledger; current Conductor/primary-worker material, in whole rounds. "
               "Source order is not authority: newer evidence and later Ledger dispositions can supersede stale snapshots.")
    registry_lines = [
        f"Conductor -{entry['number']:03d} · {entry.get('sessionId') or 'unbound reservation'} · "
        f"report: {entry.get('report') or 'none'} · Briefs: "
        f"{', '.join(entry['briefs']) if entry['briefs'] else ('not known' if entry.get('briefs_known') is False else 'none')}"
        for entry in result["registry"]
    ]
    parts = [heading, mapping]
    if registry_lines:
        parts.append("## Registry spine\n\n" + "\n".join(registry_lines))
    for name, title in (("orientation", "Orientation"), ("history", "Chronological history"), ("overlays", "Plan and current record overlays")):
        if result.get(name):
            parts.append(f"## {title}\n\n{result[name]}")
    if current_text:
        parts.append("## Current Conductor/primary-worker material\n\n" + current_text)
    notices = list(result.get("qualifications") or [])
    notices.extend(f"Pending unread: {item.get('handle') or item.get('id') or item.get('class')} · {item['reason']}"
                   for item in result["coverage"]["missing"])
    notices.extend(f"Deliberate omission: {item['handle']} · {item['class']} · {item['reason']}" for item in result["coverage"]["omissions"])
    for item in result["items"]:
        if not item["full"]:
            notices.append(f"Selected windows: {item['handle']} · {item['ranges']} of {item['lineCount']} lines; "
                           f"omitted ranges: {_missing_ranges(item['ranges'], item['lineCount'])}")
    if notices:
        parts.append("## Source qualifications\n\n" + "\n".join(notices))
    result["text"] = "\n\n".join(parts)
    result["coverage"].update(_measure(result["text"]), status="partial" if result["coverage"]["missing"] else "complete")
    result["estimatedTokens"] = result["coverage"]["estimatedTokens"]
    if "fullSelection" in result:
        for field in ("characters", "bytes"):
            result["fullSelection"][field] += result["coverage"][field] - old_render[field]
        result["fullSelection"]["estimatedTokens"] = math.ceil(result["fullSelection"]["characters"] / 4)
        result["fullEstimatedTokens"] = result["fullSelection"]["estimatedTokens"]
    result["measurements"]["messages"] = {key: {"items": len(current.get("messages") or []), **_measure(current_text)} for key in ("candidate", "selected")}
    selected_characters = sum(value["selected"]["characters"] for value in result["measurements"].values())
    selected_bytes = sum(value["selected"]["bytes"] for value in result["measurements"].values())
    result["measurements"]["framing"] = {"characters": result["coverage"]["characters"] - selected_characters,
                                            "bytes": result["coverage"]["bytes"] - selected_bytes,
                                            "estimatedTokens": math.ceil((result["coverage"]["characters"] - selected_characters) / 4)}
    return result


TOC_BUDGET = 132_000        # the table's characters inline in a gatherer's first message (about 60K Opus tokens)
TOC_TITLE = 128             # a block's title is cropped here in the table,
TOC_DECISION_TITLE = 256    # a DECISION's here (most DECISION titles run past 128)
# @beacon[
#   id=oc-view-story@TOC_LAST,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The kinds whose table lines packet_toc's walk-back folds last, the oldest first by creation time: the DECISIONs (Dan, 2026-11-16: recency decides which go) and the consolidators' records, FINAL, current PREFIX and history summary (the Conductor's ruling, Leg 2: the select brief works FINALs first); ("DECISION",) alone is the Manager's first reading, a one-line change.,
# ]
TOC_LAST = ("DECISION", "FINAL", "current PREFIX", "history summary")
TOC_CONVENTIONS = (
    "The table of contents (after the frame in your first message; whole, every line, in packet-toc.md beside the "
    "packet) lists every block of the packet file, one line each: `‹id› L‹first›-‹last› ‹size› ‹kind› ‹handle› "
    "‹title›`, under one heading per section and Conductor saying where its blocks came from (live: the program's tree; "
    "an earlier-record Dock, 📦 when archived; by reference: a record of the program's own outside its tree); a size is "
    "in characters, a 📦 before the title an archived node, "
    "`DECISION+` a DECISION the DECISIONs list names. An id (B0001 …) is this run's packet file's block id, the first "
    "field of the block's own `### B0001 · ` heading: use it to find a block, never as a manifest locator (a manifest "
    "keeps `ap HANDLE` and `render node read` windows) and never outside this run. Lines are 1-based, as `sed -n` and "
    "`rg -n` print them (OpenCode's read tool counts its offset differently). Over its inline budget the table "
    "shortens, never touching the frame or the current plan and record overlays (the live plan, scopes, Ledger, "
    "ConductorState, StageConfiguration and program root): soft lines (human accounts, working notes) fold first, then the largest "
    "groups collapse but keep their DECISION and FINAL/PREFIX lines, and those fold last, the oldest first by creation "
    "time, a group's into one line such as `(folded: 3 DECISION, 1 FINAL, B0412–B0420, created 2026-10-28 – "
    "2026-10-30: …)`; every folded or collapsed line is in packet-toc.md, the file the table's head names. "
    "`rg -n '^### B[0-9]{4} · '` lists exactly the blocks.")


def _lf(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _toc_size(characters):
    return str(characters) if characters < 1000 else f"{characters / 1000:.1f}K" if characters < 1_000_000 else \
        f"{characters / 1_000_000:.2f}M"


def _toc_kind(item, finals):
    """The table's kind word for one block, from its class, section and attribution."""
    kind, attribution = item["class"], str(item.get("attribution") or "")
    if "(not current)" in attribution:
        word = attribution.split(" (not current)", 1)[0]
    elif kind == "consolidation":
        word = {"PREFIX": "current PREFIX", "history summary": "history summary"}.get(
            (finals.get(item["id"]) or {}).get("kind"), "FINAL")
    elif kind == "working":
        word = "leg prompt" if str(item.get("reason") or "").startswith("A leg socket") else "working note"
    else:
        word = {"skyview": "SkyView", "brief": "current Brief", "assignment": "quick assignment", "decision": "DECISION",
                "authorization": "Authorization", "leg": "leg Result", "quick_leg": "quick leg", "human": "human account",
                "ledger": "Ledger", "state": "ConductorState", "program": "program root", "stage": "StageConfiguration"
                }.get(kind, kind)
        if kind in ("brief", "skyview") and item["section"] != "orientation":
            word = "old " + ("Brief" if kind == "brief" else "SkyView")
    return word + (" (windows)" if not item.get("full") and kind != "leg" else "")


def _toc_facts(item, finals, legs):
    """What the table adds after a block's title: a FINAL's or PREFIX's scope, a leg Result's leg, unit and note lines,
    and for the StageConfiguration and the program root the configuration they carry (item 10, Dan, 2026-11-16)."""
    kind, out = item["class"], []
    if kind == "consolidation" and (final := finals.get(item["id"])):
        scope = final.get("scope") or {}
        out.append(f'scope "{_crop(scope.get("title"), 60)}" {scope.get("handle")}' if scope else
                   "the whole program" if final.get("scopeKnown", True) else "its scope as its title names it")
    elif kind in ("leg", "quick_leg") and (leg := legs.get(item["id"])):
        unit = leg.get("unit") or {}
        out.append(" · ".join(part for part in (
            leg.get("leg"), f'unit "{_crop(unit.get("title"), 60)}" {unit.get("handle")}' if unit else None) if part))
        if kind == "leg" and leg.get("lines"):
            out.append(f"note lines {leg['lines'][0]}–{leg['lines'][1]} of {leg.get('lineCount')}")
    elif kind == "stage":
        out.append("the program's configuration and the references it names")
    elif kind == "program":
        blocks = [key for key in ("program_interface", "policy")
                  if re.search(rf"^\s*{key}\s*:", item.get("text") or "", re.M)]
        if "policy" in blocks:
            out.append("the quick program's configuration and its references: " + ", ".join(blocks))
        elif blocks:
            out.append("program_interface: the seed and the Conductor registry")
    return " · ".join(part for part in out if part)


def _toc_origin(origin):
    if origin.get("kind") == "earlier":
        return f"{origin.get('handle')}{' 📦' if origin.get('archived') else ''}"
    return "live" if origin.get("kind") == "live" else "by reference"


# @beacon[
#   id=oc-view-story@packet_toc,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The gatherer's table of contents of the packet file (and a question's delta's, of its changes file: frame=False), built from exactly the text written to it (line feeds as the file has them) and its selected items in one pass: one line per block (id, 1-based line range, size in characters, kind, handle, title cropped at 128 or a DECISION's at 256; a FINAL's scope, a leg Result's leg, unit and note lines, the StageConfiguration's and the program root's configuration), under one heading per section and Conductor (no Conductor named split by origin: live, an earlier-record Dock with 📦 when archived, or by reference), one line each for the registry spine, the current material and the Source qualifications; the inline form walks back to the budget in three steps, never the orientation or the current overlays, which stay whole even past the budget (soft lines folded into their group's heading, the group with the most first; then the largest groups collapsed, all but their DECISION and FINAL/PREFIX lines; those last, TOC_LAST's kinds, oldest first by creation time, each group's folded ones one line with their counts, ids and dates), the full form lists everything; a block it cannot find, or a note line that looks like a block heading, is named.,
# ]
def packet_toc(bundle, *, text=None, path=None, toc_path=None, budget=TOC_BUDGET, listed=(), frame=True) -> dict:
    """→ {"text" (the whole table, for packet-toc.md), "inline" (within `budget` characters unless what is never
    moved passes it alone), "entries", "measure"}.

    `text` is exactly what the packet file holds (default: the bundle's text with its line feeds normalized, as
    oc_view_research._write writes it); `path` and `toc_path` are named in the table's head; `listed` holds the ids
    of the DECISIONs the curated DECISION list names (their kind reads `DECISION+`). `frame` False (a question's
    delta: the changes file's table, its C blocks) names the orientation group as the changed orientation, which is
    not inline in that reader's first message.

    A table within `budget` goes inline whole. Over it, the walk-back (Dan, 2026-11-16: recency decides which
    DECISIONs go) takes one step at a time until it fits, never touching the orientation or the current overlays
    (the live plan, scopes, Ledger, ConductorState, StageConfiguration, program root): when nothing else is left to
    fold and the table is still over, it stops, and those two groups stay whole past the budget. (1) the soft lines (human
    accounts, working notes, every soft block) of the group with the most fold into one `(folded: …)` line; (2) when
    no soft line is left, the group whose other lines still shown are the largest collapses into one `(collapsed: …)`
    line, its lines of TOC_LAST's kinds (DECISION, FINAL, current PREFIX, history summary) staying; (3) when nothing
    else is left, the oldest of those still inline folds (creation time, then block id; an unknown time counts as
    newest), a group's folded ones one `(folded: ‹counts by kind›, ‹first id›[–‹last id›], created ‹date›[ – ‹date›]:
    …)` line above the ones it keeps. measure["foldedLast"] counts them."""
    text = _lf(str(bundle.get("text") or "")) if text is None else text
    finals = {final.get("id"): final for final in bundle.get("consolidations") or []}
    legs = {leg.get("id"): leg for leg in bundle.get("legs") or []}
    listed, registry = set(listed or ()), bool(bundle.get("registry"))
    seen = {"position": 0, "line": 1}

    def line_at(position):  # positions only grow: one pass over the text in all
        seen["line"] += text.count("\n", seen["position"], position)
        seen["position"] = position
        return seen["line"]

    entries, missing, cursor = [], [], 0
    spine = text.find("\n## Registry spine\n")
    spine_line = line_at(spine + 1) if spine >= 0 else None
    for item in bundle.get("items") or []:
        if not item.get("block") or not isinstance(item.get("text"), str):
            continue
        rendered = _lf(_render(item))
        position = text.find(rendered, cursor)
        if position < 0:
            missing.append(item["block"])
            continue
        first = line_at(position)
        last = first + rendered.count("\n") - (1 if rendered.endswith("\n") else 0)
        cursor = position + len(rendered)
        if item["class"] == "decision":
            width = TOC_DECISION_TITLE
        else:
            width = TOC_TITLE
        handle = item["handle"] if str(item["handle"]).startswith("[ap:") else str(item["id"])[:8]
        kind = _toc_kind(item, finals) + ("+" if item["class"] == "decision" and item["id"] in listed else "")
        archived = "📦 " if item["provenance"]["kind"] == "archive" else ""
        facts = _toc_facts(item, finals, legs)
        line = (f"{item['block']} L{first}-{last} {_toc_size(len(rendered))} {kind} {handle} {archived}"
                f"{_crop(item['title'], width)}" + (f" · {facts}" if facts else ""))
        section, number = item["section"], item.get("conductor")
        group = (("orientation",) if section == "orientation" else ("overlays",) if section == "overlays" else
                 ("history", number) if number is not None else ("history", None, _toc_origin(item["origin"])))
        entries.append({"block": item["block"], "first": first, "last": last, "characters": len(rendered),
                        "kind": kind.rstrip("+").replace(" (windows)", ""), "handle": handle, "line": line,
                        "group": group, "origin": _toc_origin(item["origin"]),
                        "soft": item["class"] in ("human", "working") or item.get("priority", 0) >= 2,
                        "created": item.get("createdAt")})
    end = line_at(len(text)) - (1 if text.endswith("\n") else 0)
    head = [f"# The packet's table of contents · {len(entries)} blocks · {end:,} lines · {len(text):,} characters"
            + (f" · {path}" if path else "")]
    if toc_path:
        head.append(f"The whole table, every line (folded and collapsed groups included): {toc_path}")
    if spine_line is not None:
        stop = text.find("\n\n## ", spine + 1)
        rows = len(bundle.get("registry") or [])
        head.append(f"## Registry spine · L{spine_line}-{text.count(chr(10), 0, stop) + 1 if stop >= 0 else spine_line}"
                    f" · {rows} Conductor{'s' if rows != 1 else ''}")
    # One group per key, in first-appearance order: a Conductor's blocks are contiguous; the no-Conductor history is
    # one group per origin, whose blocks may interleave (a long program's earlier-record Docks share its clock).
    groups, by_key = [], {}
    for entry in entries:
        if entry["group"] not in by_key:
            by_key[entry["group"]] = {"key": entry["group"], "entries": []}
            groups.append(by_key[entry["group"]])
        by_key[entry["group"]]["entries"].append(entry)
    for group in groups:
        rows, key = group["entries"], group["key"]
        kinds, origins = defaultdict(int), defaultdict(int)
        for entry in rows:
            kinds[entry["kind"]] += 1
            origins[entry["origin"]] += 1
        name = (("Orientation · the frame, inline in your first message" if frame else
                 "Orientation · changed since the earlier answer (the card is always at the file's head)")
                if key[0] == "orientation" else
                "Current plan and record overlays" if key[0] == "overlays" else
                f"History · Conductor -{key[1]:03d}" if key[1] is not None else
                "History · no Conductor named" if registry else "History")
        where = (next(iter(origins)) if len(origins) == 1 else
                 ", ".join(f"{origin} ×{count}" for origin, count in sorted(origins.items(), key=lambda pair: -pair[1])))
        span = rows[0]["block"] + (f"–{rows[-1]['block']}" if len(rows) > 1 else "")
        if int(rows[-1]["block"][1:]) - int(rows[0]["block"][1:]) + 1 != len(rows):
            span += " (interleaved with the other origins' blocks)"
        group["heading"] = (f"## {name} · {span} · L{rows[0]['first']}-{rows[-1]['last']} · {len(rows)} block"
                            f"{'s' if len(rows) != 1 else ''} · {_toc_size(sum(entry['characters'] for entry in rows))} · "
                            + ", ".join(f"{count} {kind}" for kind, count in
                                        sorted(kinds.items(), key=lambda pair: (-pair[1], pair[0])))
                            + f" · from {where}")
    tail = []
    current = text.find("\n\n## Current Conductor/primary-worker material\n\n", cursor)
    qualifications = text.rfind("\n\n## Source qualifications\n\n")
    if current >= 0:
        stop = qualifications if qualifications > current else len(text)
        tail.append(f"## Current Conductor/primary-worker material · L{text.count(chr(10), 0, current) + 3}-"
                    f"{text.count(chr(10), 0, stop) + 1} · {_toc_size(stop - current)}")
    if qualifications >= cursor and qualifications > current:
        start = text.count("\n", 0, qualifications) + 3
        tail.append(f"## Source qualifications · L{start}-{end} · {end - start:,} lines: omissions, windows and pending "
                    "reads, one line each")
    strays = []
    if entries:
        firsts = {entry["first"] for entry in entries}
        pattern = re.compile(rf"^### {re.escape(entries[0]['block'][0])}\d{{4}} · ", re.M)
        strays = [line for match in pattern.finditer(text) if (line := text.count("\n", 0, match.start()) + 1) not in firsts]
    if missing:
        tail.append(f"⚠ {len(missing)} block(s) not found in the file as rendered: {', '.join(missing[:20])}")
    if strays:
        tail.append(f"⚠ {len(strays)} line(s) inside notes begin like a block heading (they are not blocks): "
                    + ", ".join(f"L{line}" for line in strays[:20]))

    def counts(rows):  # "3 DECISION, 1 FINAL": by count, then kind
        tally = defaultdict(int)
        for entry in rows:
            tally[entry["kind"]] += 1
        return ", ".join(f"{count} {kind}" for kind, count in sorted(tally.items(), key=lambda pair: (-pair[1], pair[0])))

    def compose(fold=(), collapse=(), retired=()):
        out = list(head)
        for position, group in enumerate(groups):
            out.append(group["heading"])
            if position in collapse:  # every line but those of TOC_LAST's kinds, which fold last (retired)
                kept = [entry for entry in group["entries"] if entry["kind"] in TOC_LAST]
                others = len(group["entries"]) - len(kept)
                out.append(f"(collapsed: its {others} {'other ' if kept else ''}line{'s are' if others != 1 else ' is'}"
                           " in the table file)")
            else:
                folded = [entry for entry in group["entries"] if position in fold and entry["soft"]]
                if folded:
                    out.append(f"(folded: {counts(folded)}: their lines are in the table file)")
                kept = [entry for entry in group["entries"] if not (position in fold and entry["soft"])]
            gone = [entry for entry in kept if entry["block"] in retired]
            if gone:
                days = sorted({datetime.fromtimestamp(entry["created"], timezone.utc).strftime("%Y-%m-%d")
                               for entry in gone if entry["created"] is not None})
                out.append(f"(folded: {counts(gone)}, {gone[0]['block']}"
                           + (f"–{gone[-1]['block']}" if len(gone) > 1 else "")
                           + (f", created {days[0]}" + (f" – {days[-1]}" if len(days) > 1 else "") if days else
                              ", creation time unknown")
                           + f": {'their lines are' if len(gone) > 1 else 'its line is'} in the table file)")
            out.extend(entry["line"] for entry in kept if entry["block"] not in retired)
        return "\n".join(out + tail) + "\n"

    full = compose()
    inline, fold, collapse, retired = full, set(), set(), set()
    # Never moved: the orientation (the frame) and the current overlays (the live plan, scopes, Ledger, ConductorState,
    # the StageConfiguration and the program root; Dan's item 10: the gatherer sees the program's configuration).
    movable = [position for position, group in enumerate(groups) if group["key"][0] not in ("orientation", "overlays")]
    last = sorted((entry for position in movable for entry in groups[position]["entries"] if entry["kind"] in TOC_LAST),
                  key=lambda entry: (entry["created"] is None, entry["created"] or 0, entry["block"]))
    while len(inline) > budget:
        # 1. The soft lines (human accounts, working notes and every soft block) of the group with the most.
        sizes = {position: sum(len(entry["line"]) + 1 for entry in groups[position]["entries"] if entry["soft"])
                 for position in movable if position not in fold}
        sizes = {position: size for position, size in sizes.items() if size}
        if sizes:
            fold.add(max(sizes, key=lambda position: (sizes[position], -position)))
            inline = compose(fold, collapse, retired)
            continue
        # 2. The group whose other lines still shown (neither soft nor of TOC_LAST's kinds) are the largest.
        sizes = {position: sum(len(entry["line"]) + 1 for entry in groups[position]["entries"]
                               if not entry["soft"] and entry["kind"] not in TOC_LAST)
                 for position in movable if position not in collapse}
        sizes = {position: size for position, size in sizes.items() if size}
        if sizes:
            collapse.add(max(sizes, key=lambda position: (sizes[position], -position)))
        elif len(retired) < len(last):
            retired.add(last[len(retired)]["block"])  # 3. TOC_LAST's lines last, the oldest first
        else:
            break
        inline = compose(fold, collapse, retired)
    for entry in entries:
        entry.pop("soft", None)
        entry.pop("created", None)
    return {"text": full, "inline": inline, "entries": entries,
            "measure": {"blocks": len(entries), "characters": len(full), "inlineCharacters": len(inline),
                        "folded": len(fold), "collapsed": len(collapse), "foldedLast": len(retired),
                        "missing": missing, "strays": strays}}


# @beacon[
#   id=oc-view-story@gather_program,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Gather one program's live-only scry, Room.program/Room.program_kind plus Room-backed Conductor tenures whose Briefs come strictly from sessions.seat_input and bounded seat messages (failing visibly on Room error; optional injectable room for offline Store.memory tests), and earlier-record Docks strictly from Unit 7's cut ledger (oc_archive_cut.ledger_read(), surfacing ledger_malformed/ledger_torn_tail/repair visibly; zero YAML/regex/sibling heuristics).,
# ]
async def gather_program(program, *, wf=None, card=None, sessions=None, previous_cut=None, packet=None,
                         regather=False, delta=False, current=None, changes_cut=None, earlier_records=False,
                         room=None):
    """Gather one program with whole large responses; never print on success.

    ``current`` may be the owner's already-read current_material dictionary. A
    packet is a prior self-contained bundle with ``items``; ordinary matching
    checks identities, versions and windows, never its old hint or model prose.
    Owned connections use the existing fresh-socket stdlib client, not the SDK's
    size-limited SSE decoder; injected clients must support complete source replies.
    ``changes_cut`` (a base account's cut) adds ``result["changes"]``: the delta
    selection against that cut from the same rows, without current material.
    ``earlier_records`` (tool mode, specification [ap:GMOCN3] §5.4) adds the
    earlier-record Docks `oc.sh archive_cut` left beside the root, as the
    program's own records placed after the root and before its live rows, with
    ``result["earlierRecords"]`` and one source-qualification line naming them.
    The registry is Room's complete tenure history (every cursor page, oldest number
    first), so historical reports, Briefs and Conductor numbers stay whole even when
    the root mirror's own `sessions:` list is empty.
    The root's scry is live-only: an archive planted under a live root (a unit
    "archived whole for size") is not read back in full on every gather. One
    metadata-only, archive-inclusive peek finds each such subtree, and the packet
    names it as a deliberate omission the gatherer can read by handle; a program
    with none gets the same packet as before. An archived root (a sealed program)
    is archive-served whole by the same live-only scry.
    """
    if wf is None:
        from oc_seal import SealClient
        async with SealClient() as client:
            return await gather_program(program, wf=client, card=card, sessions=sessions, previous_cut=previous_cut,
                                        packet=packet, regather=regather, delta=delta, current=current,
                                        changes_cut=changes_cut, earlier_records=earlier_records, room=room)
    missing, rows, left_out, archive_notes = [], [], [], []
    try:
        reply = _json_reply(await wf.call("node", "scry", {"root_handle": program, "size_limit": 0,
                                                          "allow_anchor_dock": True, "include_archives": False}))
        inventory = inventory_from_scry(reply)
        rows = without_answers(inventory["rows"])  # the boom's 🧾 Answer nodes are never program records
        try:
            peek = _json_reply(await wf.call("anchor", "dock.peek", {"dock_handle": program, "recursive": True,
                                "descend_policy": "all", "include_completed": True, "include_archives": True,
                                "detail": "full"}))
            if not isinstance(peek, dict) or not isinstance(peek.get("rows"), list):
                raise RuntimeError("no structured rows")
            left_out = _left_out_archives(peek, {row["id"] for row in inventory["rows"]})
        except Exception as error:  # noqa: BLE001 — the live packet stands; only the naming is unknown
            archive_notes.append(f"Archived subtrees under the program: not checked ({error}); any there are left out "
                                 "of this packet unnamed.")
    except Exception as error:
        missing.append({"handle": program, "class": "program", "reason": f"Complete cached program inventory unavailable: {error}", "pending": True})
        # A useful root/card/current view can survive a source gap. It is not
        # promoted into a claim of complete program history.
        try:
            root = await _read_reference(wf, program, 0)
            root["in_program"] = True
            rows = [root]
        except Exception as root_error:
            missing.append({"handle": program, "class": "program", "reason": str(root_error), "pending": True})
    def read_room_facts():
        from engine.room import Room

        owned = room is None
        active_room = Room.open() if owned else room
        try:
            p_ans = _require_room_ok(active_room.program(program, live=False), f"Room.program({program})")
            pdata = p_ans.get("data") if isinstance(p_ans.get("data"), dict) else {}
            k_ans = active_room.program_kind(program)
            k_err = _room_error_code(k_ans)
            if k_err in ("not_recorded", "no_program"):
                kind = pdata.get("kind")
            else:
                _require_room_ok(k_ans, f"Room.program_kind({program})")
                kdata = k_ans.get("data")
                kind = kdata.get("kind") if isinstance(kdata, dict) else (kdata if isinstance(kdata, str) else pdata.get("kind"))
            canonical_program = pdata.get("id") if isinstance(pdata.get("id"), str) and pdata.get("id") else program
            tenures = _room_brief_tenures(canonical_program, room=active_room)
            return kind, pdata, tenures
        finally:
            if owned:
                active_room.store.close()

    program_kind, pdata, tenures = await asyncio.to_thread(read_room_facts)
    seed = {k: pdata[k] for k in ("skyview", "ledger", "notes_ap") if pdata.get(k)}
    interface = {"sessions": tenures, "seed": seed}
    earlier, earlier_notes = [], []
    if earlier_records and rows:
        known_ids = {row["id"] for row in rows}
        found, earlier, earlier_notes, gaps = await _cut_ledger_earlier_records(wf, rows[0], known_ids)
        missing.extend(gaps)
        added = [row for row in found if row["id"] not in known_ids and not known_ids.add(row["id"])]
        if added:
            rows = [rows[0], *added, *rows[1:]]
            for order, row in enumerate(rows):
                row["order"] = order
    index = HandleIndex(rows)
    async def read(handle, order):
        try:
            return await _read_reference(wf, handle, order)
        except Exception as error:
            missing.append({"handle": handle, "class": "reference", "reason": str(error), "pending": True})
            return None

    seen = {row["id"] for row in rows}
    attempted = set()
    while True:
        requested = _required_references(rows, interface)
        absent = [handle for handle in requested if handle not in attempted and not index.candidates(handle)]
        if not absent:
            break
        attempted.update(absent)
        extras = await asyncio.gather(*(read(handle, len(rows) + position) for position, handle in enumerate(absent)))
        for extra in extras:
            if extra and extra["id"] not in seen:
                rows.append(extra)
                seen.add(extra["id"])
        index = HandleIndex(rows)
    result = select_sources(rows, interface, card=card, previous_cut=previous_cut, delta=delta, sessions=sessions,
                            program_kind=program_kind)
    result["handle"] = result.get("handle") or program
    result["coverage"]["missing"].extend(missing)
    if left_out:  # the archived subtrees the live-only read left out, named (Source qualifications: Deliberate omission)
        result["coverage"]["omissions"].extend(left_out)
        result["coverage"]["trimmed"] = True
    result["qualifications"].extend(archive_notes)
    result["gatheringAction"] = _apply_packet(result, packet, regather)
    if earlier_records:
        result["earlierRecords"] = earlier
        if earlier:
            result["qualifications"].append(
                "Earlier records read into this packet as the program's own history (its earlier-record Docks, "
                "archive-inclusive): " + "; ".join(f"{record['handle']} {record['title'].rsplit(' · earlier record, ', 1)[-1]}"
                                                   f" ({record['nodes']} nodes{', archived' if record['archived'] else ''},"
                                                   f" from {record['source']})" for record in earlier) + ".")
        result["qualifications"].extend(earlier_notes)
    if changes_cut is not None:
        changes = select_sources(rows, interface, card=card, previous_cut=changes_cut, delta=True, sessions=sessions,
                                 block_prefix="C", program_kind=program_kind)
        changes["handle"] = result["handle"]
        changes["coverage"]["missing"].extend(missing)
        result["changes"] = _finalize(changes)
    if current is None:
        registry = result["registry"]
        native = _sessions(sessions)
        current_row = {"registry": registry, "quick": result["quick"], "sessions": native,
                       "card": card, "handle": result["handle"]}
        current = await asyncio.to_thread(current_material, current_row)
    return _finalize(result, current)


def _purpose_sources(value):
    if isinstance(value, dict):
        value = value.get("purposeSources", value.get("sources", []))
    return [source for source in value or [] if isinstance(source, dict) and source.get("id")]


def _metadata_change(before, after):
    """True for a changed metadata witness, None when clocks alone moved.

    A clock-only touch may be archive movement. Bodies/fingerprints, gathered
    later, decide whether that candidate is progress. Equal metadata is an
    observed cache hit, not a proof against same-size coarse-clock edits.
    """
    if before is None:
        return True
    known = False
    for field in ("nameFingerprint", "selfBytes", "completed"):
        if before.get(field) is not None and after.get(field) is not None:
            known = True
            if before[field] != after[field]:
                return True
    before_clock, after_clock = before.get("modifiedAt"), after.get("modifiedAt")
    if before_clock is not None and after_clock is not None:
        if before_clock != after_clock:
            return None
        known = True
    return False if known else None


# @beacon[
#   id=oc-view-story@probe_program,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Metadata-only archive-inclusive inventory retains discovery location and known logical program ownership on sources and missing locators; unrelated context cannot become progress and unread evidence stays pending while purpose uncertainty remains independent.,
# ]
async def probe_program(program, *, wf, previous_cut=None, purpose_sources=None):
    """Cheap identities-only inventory; no node.read, scry, body or refresh calls.

    ``purpose_sources`` is a full bundle's ``purposeSources`` list (a bundle is
    also accepted). ``changed`` and ``purposeChanged`` are bool or None. None
    means metadata cannot settle the question, notably clock-only movement or
    a changed growing quick assignment: only its prefix fingerprint can prove
    a contract edit. The owner can retain the known account with that explicit
    qualification, or verify sources in an eligible background gather.

    The returned inventory deliberately includes lower-priority candidates and
    known archived locators missing discovery. A research gatherer corresponds
    these identities to its packet's full/partial windows rather than assuming
    the previous focus selected every body. Metadata sizes are labelled bytes;
    no note bodies (including peek's incidental Dock description) are returned.
    Unrelated outside changes remain in the inventory, not ``changedSources``;
    an undiscovered source stays uncertain until a qualified background gather.
    Known logical primary ownership survives metadata projection independently
    of discovery location; seeing metadata still does not incorporate its body.
    """
    errors, metadata = [], []
    root = {}
    try:
        reply = _json_reply(await wf.call("anchor", "dock.peek", {"dock_handle": program, "recursive": True,
                            "descend_policy": "all", "include_completed": True, "include_archives": True, "detail": "full"}))
        if not isinstance(reply, dict) or not isinstance(reply.get("rows"), list):
            raise RuntimeError("Metadata inventory has no structured rows")
        if reply.get("recursive") is False or reply.get("descend_policy", "all") != "all":
            raise RuntimeError("Metadata inventory did not traverse child Docks")
        selection = reply.get("selection") or {}
        if selection.get("completed_excluded", 0) or selection.get("recent"):
            raise RuntimeError("Metadata inventory excluded completed or older records")
        if reply.get("count") is not None and reply["count"] != len(reply["rows"]):
            raise RuntimeError("Metadata inventory count mismatch")
        metadata = reply["rows"]
        if isinstance(reply.get("root"), dict):
            root = reply["root"]
        else:
            ancestry = _json_reply(await wf.call("node", "ancestors", {"node_handle": program, "detail": "full", "metrics": False, "markers": False}))
            root = ancestry["rows"][-1]
        root = {**root, "self_bytes": (reply.get("root_metrics") or {}).get("self_bytes", root.get("self_bytes"))}
        metadata = [root, *without_answers(metadata)]  # a kept 🧾 Answer node is never a change
    except Exception as error:
        errors.append(f"Program metadata inventory unavailable: {error}")

    old_nodes = (previous_cut or {}).get("nodes") or {}
    purpose = _purpose_sources(purpose_sources)
    purpose_by_id = {source["id"]: source for source in purpose}
    inventory, versions, changes, uncertain = [], {}, [], []
    seen = set()
    for order, source in enumerate(metadata):
        identifier = source.get("id") or source.get("uuid")
        if not identifier or identifier in seen:
            if identifier in seen:
                errors.append(f"Duplicate metadata identity: {identifier}")
            else:
                errors.append("Metadata record has no canonical identity")
            continue
        seen.add(identifier)
        # Project the existing metadata row; never retain a note/description or
        # re-derive self size from an unread note through inventory_row.
        normalized = inventory_row({**source, "id": identifier, "note": None}, order)
        normalized["self_bytes"] = source.get("self_bytes")
        version = _version(normalized)
        version.update(pending=True, incorporated=False,
                       programRecord=bool(version["inProgram"] or old_nodes.get(identifier, {}).get("programRecord")))
        versions[identifier] = version
        kind = "program" if identifier == (root.get("id") or root.get("uuid")) else purpose_by_id.get(identifier, {}).get("class") or _class(normalized)
        if kind == "quick_leg" and previous_cut is not None and not any(source.get("class") == "assignment" for source in purpose):
            kind = old_nodes.get(identifier, {}).get("class") or "working"
        change = _metadata_change(old_nodes.get(identifier), version) if previous_cut is not None else None
        if change is True and version["programRecord"]:
            changes.append(identifier)
        elif change is None:
            uncertain.append(identifier)
        inventory.append({"id": identifier, "handle": normalized.get("ap_id") or identifier,
                          "title": normalized.get("title") or normalized.get("name"), "class": kind,
                          "parent": normalized.get("parent_id"), "order": order, "completed": normalized.get("completed"),
                          "createdAt": version["createdAt"], "modifiedAt": version["modifiedAt"],
                          "selfBytes": source.get("self_bytes"), "sizeBasis": "metadata UTF-8 title plus note bytes",
                           "nameFingerprint": version["nameFingerprint"], "fingerprint": None,
                           "ranges": None, "full": None, "pending": True, "observed": True,
                           "inProgram": version["inProgram"], "programRecord": version["programRecord"],
                           "provenance": _provenance(source), "change": change})
    for identifier, before in old_nodes.items():
        if identifier not in versions:
            # Keep direct locators visible when an archive parent/mount gap
            # prevents subtree discovery. Absence does not become progress.
            inventory.append({"id": identifier, "handle": before.get("handle") or identifier,
                              "title": before.get("name") or "Previously observed source", "class": purpose_by_id.get(identifier, {}).get("class") or before.get("class") or "unknown",
                              "parent": before.get("parent"), "createdAt": before.get("createdAt"), "modifiedAt": before.get("modifiedAt"),
                               "selfBytes": before.get("selfBytes"), "fingerprint": None, "ranges": None, "full": None,
                               "pending": True, "observed": False, "change": None, "inProgram": before.get("inProgram", True),
                               "programRecord": before.get("programRecord", before.get("inProgram", True)),
                              "reason": "Known source absent from metadata discovery; direct handle remains available"})
            uncertain.append(identifier)
    purpose_changes, purpose_unknown = [], []
    for identifier, before in purpose_by_id.items():
        after = versions.get(identifier)
        difference = _metadata_change(before, after) if after else None
        if before.get("class") == "assignment" and difference is not False:
            purpose_unknown.append(identifier)
        elif difference is True:
            purpose_changes.append(identifier)
        elif difference is None:
            purpose_unknown.append(identifier)
    for item in inventory:
        if item["observed"] and item["id"] not in old_nodes and item["id"] not in purpose_by_id and item["class"] in {"skyview", "brief", "assignment"}:
            purpose_changes.append(item["id"])
    changed = True if changes else None if errors or uncertain or previous_cut is None else False
    purpose_changed = True if purpose_changes else None if errors or purpose_unknown or not purpose else False
    return {"program": root.get("id") or root.get("uuid"), "handle": program,
            "title": root.get("title") or root.get("name") or "", "inventory": inventory,
            "changed": changed, "purposeChanged": purpose_changed,
            "changedSources": changes, "uncertainSources": uncertain,
            "purposeChangedSources": purpose_changes, "purposeUncertainSources": purpose_unknown,
            "purposeSources": purpose, "cut": {"nodes": versions, "messages": {}},
            "coverage": {"status": "partial" if errors or any(not item["observed"] for item in inventory) else "complete",
                         "missing": [*errors, *(item for item in inventory if not item["observed"])],
                         "freshness": "metadata-only", "fingerprintsObserved": False}, "errors": errors}


def _message(message, sid, number=None):
    from oc_client import msg_text
    kind = message.get("type") or message.get("role")
    if kind != "assistant":
        return None
    text = msg_text(message) or (message.get("text") if isinstance(message.get("text"), str) else "")
    if not text.strip():
        return None
    created = (message.get("time") or {}).get("created")
    at = _seconds(created, native=True) if created is not None else _seconds(message.get("at"))
    identifier = message.get("id") or _hash([sid, at, text])
    return {"id": identifier, "sessionId": sid, "conductor": number, "at": at, "text": text, "cropped": False}


def _native_messages(sid, *, since=None, room=None, session=None):
    """Read complete conversation messages strictly via Room.session(sid).engine (opencode_records, claude_records,
    or agy_records) with zero prefix guessing."""
    from oc_view_reports import report_messages

    msgs = report_messages(sid, room=room, session=session)
    if since is None or not msgs:
        return msgs
    from oc_view_reports import rounds
    first = next((i for i, m in enumerate(msgs)
                  if (_seconds((m.get("time") or {}).get("created"), native=True) or -math.inf) >= since), None)
    if first is None:
        return []
    start = next((g["positions"][0] for g in rounds(msgs) if first in g["positions"]), first)
    return msgs[start:]


def _starts_mid_round(native, since):
    """An hour-limited read (nothing before `since`) whose first message is no prompt or steer may begin inside a round."""
    if not native or any((_seconds((message.get("time") or {}).get("created"), native=True) or math.inf) < since
                         for message in native):
        return False
    return str(native[0].get("type") or native[0].get("role") or "") != "user"


def _read_messages(reader, sid, since=None):
    if reader is None:
        return _native_messages(sid, since=since)
    try:
        inspect.signature(reader).bind(sid, since=since)
    except (TypeError, ValueError):
        value = reader(sid)
    else:
        value = reader(sid, since=since)
    if isinstance(value, dict):
        if value.get("error"):
            raise RuntimeError(value["error"])
        return value.get("messages") or []
    return value or []


def _session_targets(row, registry=None, *, current=False):
    entry = _get(row, "entry")
    registry = registry if registry is not None else _get(row, "registry", None)
    if registry is None:
        registry = _get(entry, "registry", [])
    registry = _normal_registry({"sessions": registry or []})
    members = _sessions(_get(row, "sessions", [])) + list(_get(entry, "members", []) or [])
    members += list(_get(entry, "conductors", []) or [])
    lead = _get(row, "lead")
    if isinstance(lead, dict):
        members.append(lead)
    by_id = {session["id"]: session for session in members if session.get("id")}
    targets = [(entry["sessionId"], entry["number"]) for entry in registry if entry.get("sessionId")]
    numbers = _get(entry, "numbers", {}) or {}
    for session in _get(entry, "conductors", []) or []:
        if session.get("id"):
            targets.append((session["id"], numbers.get(session["id"])))
    if lead and lead.get("id"):
        targets.append((lead["id"], _get(row, "number")))
    if current and targets:
        # Numeric registry order, not which historical native session survived.
        targets = [max(targets, key=lambda target: (target[1] if isinstance(target[1], int) else -1,
                                                   (by_id.get(target[0], {}).get("time") or {}).get("created") or 0))]
    raw_quick = _get(row, "quick")
    quick = raw_quick if isinstance(raw_quick, dict) else {}
    is_quick = isinstance(raw_quick, dict) or (_get(row, "card", {}) or {}).get("kind") == "quick"
    worker_ids = []
    for value in quick.get("worker_sessions") or []:
        sid = value.get("id") or value.get("session_id") if isinstance(value, dict) else value
        if isinstance(sid, str):
            worker_ids.append(sid)
    conductor_ids = {target[0] for target in targets} | {entry["sessionId"] for entry in registry if entry.get("sessionId")}
    active_socket = _record_handle(quick.get("active_socket"))
    workers = []
    for session in by_id.values():
        metadata = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
        if session["id"] in conductor_ids or metadata.get("kind") in {"warm", "helper", "lead", "conductor"}:
            continue
        if session["id"] in worker_ids or (is_quick and (not session.get("parentID") or metadata.get("kind") == "seat")):
            workers.append(session)
    if workers:
        matching = [session for session in workers if active_socket and _record_handle((session.get("metadata") or {}).get("socket")) == active_socket]
        worker = max(matching or workers, key=lambda session: ((session.get("time") or {}).get("updated") or 0, session["id"]))
        targets.append((worker["id"], None))
    elif worker_ids:
        targets.append((worker_ids[-1], None))
    unique = {}
    for sid, number in targets:
        if sid not in unique or unique[sid] is None:
            unique[sid] = number
    return list(unique.items())


def _message_block(message):
    label = f"Conductor -{message['conductor']:03d}" if isinstance(message.get("conductor"), int) else "primary worker"
    turn = {"final": " · its round's final reply", "along": " · written along the way"}.get(message.get("turn"), "")
    return f"[{_clock(message['at'])} · {label} · {message['sessionId']} · message {message['id']}{turn}]\n{message['text']}"


def _session_rounds(native, sid, number, birth):
    """One session's rounds (oc_view_reports.rounds) with their own assistant texts as boom messages, oldest first;
    copied fork history before the session's birth is not its own."""
    from oc_view_reports import rounds
    out = []
    for group in rounds(native):
        texts = []
        for position in group["positions"]:
            message = _message(native[position], sid, number)
            if message and not (birth is not None and message["at"] is not None and message["at"] < birth):
                texts.append((position, message))
        out.append({**group, "texts": texts})
    return out


def _turns(group, texts=None):
    """A round's texts (all of them, or the given subset), each marked: the last text of a closed round is its final
    reply; every other text was written along the way."""
    last = group["texts"][-1][1]["id"] if group["closed"] and group["texts"] else None
    return [{**message, "turn": "final" if message["id"] == last else "along"}
            for _, message in (group["texts"] if texts is None else texts)]


def _session_birth(row, sid, window=None):
    entry = _get(row, "entry")
    native = _sessions(window) + _sessions(_get(row, "sessions", [])) + list(_get(entry, "members", []) or [])
    if lead := _get(row, "lead"):
        native.append(lead)
    session = next((source for source in native if source.get("id") == sid), {})
    return _seconds((session.get("time") or {}).get("created"), native=True)


# @beacon[
#   id=oc-view-story@current_material,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Collects the current registry Conductor and quick primary worker across OpenCode, Claude and Antigravity/Neon in whole rounds (oc_view_reports.rounds), without a generation byte cap: every assistant text of its newest round with text and of each round with a text in the native hour, oldest first, each marked written along the way or its round's final reply, so an answer written beside a tool call is never lost to a one-line final; excludes known copied fork history and retains source clocks identities and failures independently of the fast display.,
# ]
def current_material(row, window=None):
    """Uncropped generation context, not the response-time 64 KiB appendix.

    A fixture can supply ``row.read_messages``/``window.read_messages`` and an
    epoch-second ``now``. Each session contributes whole rounds: its newest round
    with text, even when that predates the live hour, and every round with a text
    in the hour. A background notification mid-round does not split a round.
    """
    reader = _get(window, "read_messages") or _get(row, "read_messages")
    now = _get(window, "now", None) or _get(row, "now", None) or time.time()
    messages, errors, seen = [], [], set()
    for sid, number in _session_targets(row, current=True):
        try:
            native = list(_read_messages(reader, sid))
            groups = [group for group in _session_rounds(native, sid, number, _session_birth(row, sid, window))
                      if group["texts"]]
            keep = [group for position, group in enumerate(groups) if position == len(groups) - 1 or any(
                message["at"] is not None and message["at"] >= now - 3600 for _, message in group["texts"])]
            for group in keep:
                for message in _turns(group):
                    if message["id"] not in seen:
                        messages.append(message)
                        seen.add(message["id"])
        except Exception as error:
            errors.append(f"Current native messages unavailable for {sid}: {error}")
    messages.sort(key=lambda message: (message["at"] if message["at"] is not None else math.inf, message["sessionId"], message["id"]))
    text = "\n\n".join(_message_block(message) for message in messages)
    if errors:
        text += ("\n\n" if text else "") + "\n".join(errors)
    return {"text": text, "messages": messages, "errors": errors}


def _utf8_head(text, budget):
    return text.encode("utf-8")[:max(0, budget)].decode("utf-8", "ignore")


def _crop_message(text, budget):
    data = text.encode("utf-8")
    if len(data) <= budget:
        return text, 0
    marker = f"\n… [omitted {len(data)} UTF-8 bytes from the middle] …\n"
    if budget < len(marker.encode("utf-8")) + 2:
        return "", len(data)
    for _ in range(4):  # only the notice's decimal width can change
        room = max(0, budget - len(marker.encode("utf-8")))
        head = data[:room // 2].decode("utf-8", "ignore")
        tail = data[-(room - room // 2):].decode("utf-8", "ignore") if room - room // 2 else ""
        omitted = len(data) - len((head + tail).encode("utf-8"))
        new_marker = f"\n… [omitted {omitted} UTF-8 bytes from the middle] …\n"
        if new_marker == marker:
            return head + marker + tail, omitted
        marker = new_marker
    return head + marker + tail, omitted


# @beacon[
#   id=oc-view-story@recent_messages,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reads registry Conductor and quick primary worker native hour sets via Room-routed engine readers (opencode_records, claude_records, agy_records) with zero prefix guessing, completing each round the hour touches and reporting named source gaps.,
# ]
def recent_messages(row, *, registry=None, now=None, since_account=None, read_messages=None, budget=RECENT_BYTES):
    """Fresh deterministic appendix only; never store it as a model conclusion. A round with a text in the hour is
    shown whole: its texts before the hour (positionally before its first one in the hour) come with it."""
    now = time.time() if now is None else float(now)
    since, all_messages, errors, seen, earlier = now - 3600, [], [], set(), 0
    for sid, number in _session_targets(row, registry):
        try:
            native = list(_read_messages(read_messages, sid, since))
            for group in _session_rounds(native, sid, number, _session_birth(row, sid)):
                for _, message in group["texts"]:
                    if message["at"] is None:
                        errors.append(f"Native message {message['id']} in {sid} has no creation clock; it is not labelled within the hour")
                hour = [(position, message) for position, message in group["texts"]
                        if message["at"] is not None and since <= message["at"] <= now]
                if not hour:
                    continue
                lead_in = [(position, message) for position, message in group["texts"]
                           if position < hour[0][0] and message["at"] is not None and message["at"] < since]
                for message in _turns(group, lead_in + hour):
                    if message["id"] not in seen:
                        all_messages.append(message)
                        seen.add(message["id"])
                        earlier += message["at"] < since
        except Exception as error:
            errors.append(f"Native messages unavailable for {sid}: {error}")
    all_messages.sort(key=lambda message: (message["at"], message["sessionId"], message["id"]))
    heading = "Within the last hour, here are the most recent messages from the Conductor."
    if earlier:
        heading += (f"\n{earlier} of them came before the hour: a round that began earlier is shown from its start, "
                    "every message of it.")
    if not all_messages:
        heading += "\nNo recent assistant messages were observed." if not errors else "\nRecent native message coverage is unavailable or incomplete."
    if since_account is not None:
        before = sum(message["at"] <= since_account for message in all_messages)
        if before:
            heading += f"\n{before} hour message(s) predate the displayed account's cut."
    if errors:
        heading += "\n" + "\n".join(errors)
    full = heading + ("\n\n" + "\n\n".join(_message_block(message) for message in all_messages) if all_messages else "")
    selected, omitted_bytes, cropped_bytes = list(all_messages), 0, {}
    if len(full.encode("utf-8")) > budget:
        selected = []
        source_bytes = sum(len(message["text"].encode("utf-8")) for message in all_messages)
        reserve = f"\n\nOmitted {len(all_messages)} older message(s) and {source_bytes} UTF-8 source bytes (including cropped middles)."
        available = max(0, budget - len((heading + reserve).encode("utf-8")))
        for original in reversed(all_messages):
            frame_bytes = len(("\n\n" + _message_block({**original, "text": ""})).encode("utf-8"))
            body_budget = available - frame_bytes
            text, removed = _crop_message(original["text"], body_budget)
            if not text:
                break
            message = {**original, "text": text, "cropped": bool(removed)}
            cropped_bytes[message["id"]] = removed
            selected.insert(0, message)
            available -= len(("\n\n" + _message_block(message)).encode("utf-8"))
            if removed:
                break
        retained = {message["id"] for message in selected}
        omitted_bytes = sum(len(message["text"].encode("utf-8")) for message in all_messages if message["id"] not in retained)
        omitted_bytes += sum(cropped_bytes.values())
    omitted_messages = len(all_messages) - len(selected)
    notice = (f"\n\nOmitted {omitted_messages} older message(s) and {omitted_bytes} UTF-8 source bytes (including cropped middles)."
              if omitted_messages or omitted_bytes else "")
    text = heading + notice + ("\n\n" + "\n\n".join(_message_block(message) for message in selected) if selected else "")
    # Very small fixture budgets or a large unavailable-source notice can have
    # no room for a message. The same display budget applies to that framing.
    if len(text.encode("utf-8")) > budget:
        text = _utf8_head(text, budget)
    return {"asOf": now, "since": since, "text": text, "messages": selected,
            "omittedMessages": omitted_messages, "omittedBytes": omitted_bytes, "errors": errors}
