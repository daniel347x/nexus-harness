"""Desk v4 ruling, run, and custody authority over engine.sqlite3 (Destination 2, F6 rev 37c / U8-P8).

Every Desk state mutation runs inside one Store.write transaction using core state.sessions,
state.messages, bounded Room readers, and U2-P5 oc_seat.dispatch_two_tx. Run close combines
desk with the core's registered close-filler modules; other mutations use ("desk", "state") or "desk".
Zero legacy Mail mirroring, zero Docket/Seats imports, zero table-census probes, zero timeouts.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import time
from typing import Any, Callable, Mapping, Sequence

from anchor_ids import parse_handle as parse_ap_handle
from memory import ids  # the one Desk/Memory id codec (stdlib-only)

from .. import identity, state
from ..state import StateRefused, messages as state_messages, sessions as state_sessions
from ..store import Store, StoreError
from .fillers import (
    _exhaust_relays_for_message,
    _is_ring_root,
    _parse_msg_id,
    x18_answer_custodian,
)
from .schema import DESK_SCHEMA, DeskMigrationBlocked, ensure

FATE_STATES: dict[str, str] = {
    "close": "answered",
    "confirm": "confirmed",
    "overrule": "overruled",
    "wipe": "wiped",
}
VALID_DELIVERS: frozenset[str] = frozenset({"answer", "to-program", "to-manager", "recorded"})
VALID_OUTCOMES: frozenset[str] = frozenset({
    "settled",
    "going-ahead",
    "decided",
    "to-dan",
    "to-manager",
    "parked",
    "returned",
})
VALID_GRILL_MODES: frozenset[str] = frozenset({"auto", "required", "off"})

CARDS_OR_SHOWN_SQL = """SELECT 1 FROM desk_rulings WHERE run_id = ? AND (
    (outcome = 'to-dan' AND state = 'active') OR
    (show_dan = 1 AND outcome NOT IN ('to-dan','to-manager') AND state IN ('active','confirmed'))) LIMIT 1"""
PARENT_SQL = "SELECT r.* FROM desk_rulings r"
OPEN_CARDS_SQL = (
    PARENT_SQL
    + " INDEXED BY desk_rulings_open_cards"
    + " WHERE r.outcome IN ('to-dan','to-manager') AND r.state = 'active'"
    + " ORDER BY r.written_at_ms, r.ruling_id"
)
SETTLED_SQL = (
    PARENT_SQL
    + " INDEXED BY desk_rulings_settled"
    + " WHERE r.outcome IN ('settled','going-ahead','decided') AND r.state != 'wiped'"
    + " AND r.written_at_ms >= ? ORDER BY r.written_at_ms DESC, r.ruling_id DESC"
)
BY_ID_SQL = PARENT_SQL + " WHERE r.ruling_id = ?"
RUN_SQL = PARENT_SQL + " INDEXED BY desk_rulings_run WHERE r.run_id = ? ORDER BY r.item_ref"
CHANGES_SQL = PARENT_SQL + " INDEXED BY desk_rulings_updated_seq WHERE r.updated_seq > ? ORDER BY r.updated_seq LIMIT ?"
ELIGIBLE_SQL = (
    PARENT_SQL
    + " INDEXED BY desk_rulings_updated_at WHERE r.updated_at_ms >= ?"
    + " AND (r.updated_at_ms, r.ruling_id) > (?,?) ORDER BY r.updated_at_ms, r.ruling_id LIMIT ?"
)

_AP_RE = re.compile(r"^\[ap:[A-Z0-9]{4,}\]$")


class DeskError(StoreError):
    """Base domain error for Desk operations."""

    def __init__(self, message: str, *, code: str = "desk_error") -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def _now_s(now: float | None = None) -> float:
    return time.time() if now is None else float(now)


def _now_ms(now_ms: int | None = None, *, now: float | None = None) -> int:
    if now_ms is not None:
        return int(now_ms)
    if now is not None:
        return int(round(float(now) * 1000))
    return int(time.time() * 1000)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load(text: str | None, default: Any = None) -> Any:
    return json.loads(text) if text is not None else default


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return (
        datetime.fromtimestamp(ms / 1000, timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _insert(tx: Any, table: str, row: Mapping[str, Any]) -> Any:
    keys = list(row)
    return tx.execute(
        f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
        tuple(row[k] for k in keys),
    )


def _query_rows(reader: Any, sql: str, args: Sequence[Any] = ()) -> list[Any]:
    if hasattr(reader, "read"):
        return list(reader.read(sql, args))
    return list(reader.execute(sql, args).fetchall())


def _counter_tx(tx: Any, key: str, at_ms: int) -> int:
    tx.execute(
        "INSERT INTO desk_counters VALUES (?,1,NULL,?) ON CONFLICT(key) DO UPDATE"
        " SET value=value+1, updated_at_ms=excluded.updated_at_ms",
        (key, at_ms),
    )
    return int(tx.execute("SELECT value FROM desk_counters WHERE key=?", (key,)).fetchone()[0])


def canonical_l5_payload_sha256(row: Mapping[str, Any], latest_fate: Any = None) -> str:
    """Hash only the cleared v4 L5 source fields, with deterministic UTF-8 JSON and the latest durable fate."""
    row_dict = dict(row)
    payload = {
        k: row_dict.get(k)
        for k in (
            "ruling_id",
            "outcome",
            "state",
            "authority_rev",
            "authority_actor",
            "root_message_id",
            "deliver",
            "answer_message_id",
            "found_answer_id",
            "revises",
            "ruling_message_id",
            "report_ap",
            "updated_at_ms",
        )
    }
    payload["latest_fate"] = latest_fate
    return hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()


def seq_chain_hash(
    prev_chain_hash: str,
    seq: int,
    ruling_id: str,
    payload_sha256: str,
    *,
    nonce: str | None = None,
) -> str:
    """128-bit random nonce distinguishes divergent restores even with identical visible source fields."""
    nonce = secrets.token_hex(16) if nonce is None else nonce
    return hashlib.sha256(
        f"{prev_chain_hash}|{seq}|{ruling_id}|{nonce}|{payload_sha256}".encode("utf-8")
    ).hexdigest()


def _advance_ruling_tx(tx: Any, ruling_id: str, at_ms: int) -> int:
    """Source mutation and its witness commit together. No UPDATE or DELETE of earlier witnesses."""
    seq = _counter_tx(tx, "ruling_seq", at_ms)
    tx.execute(
        "UPDATE desk_rulings SET updated_seq=?, updated_at_ms=MAX(updated_at_ms,?) WHERE ruling_id=?",
        (seq, at_ms, ruling_id),
    )
    row = tx.execute("SELECT * FROM desk_rulings WHERE ruling_id=?", (ruling_id,)).fetchone()
    fate = tx.execute(
        "SELECT * FROM desk_ruling_fates WHERE ruling_id=? ORDER BY fate_seq DESC LIMIT 1",
        (ruling_id,),
    ).fetchone()
    prev_row = tx.execute(
        "SELECT text_value FROM desk_counters WHERE key='ruling_chain_hash'"
    ).fetchone()
    prev = prev_row[0] if prev_row is not None and prev_row[0] is not None else ("0" * 64)
    chain = seq_chain_hash(
        prev,
        seq,
        ruling_id,
        canonical_l5_payload_sha256(row, tuple(fate) if fate else None),
    )
    tx.execute("INSERT INTO desk_seq_log VALUES (?,?)", (seq, chain))
    tx.execute(
        "UPDATE desk_counters SET text_value=?, updated_at_ms=? WHERE key='ruling_chain_hash'",
        (chain, at_ms),
    )
    tx.execute("UPDATE desk_counters SET text_value=? WHERE key='ruling_seq'", (chain,))
    return seq


def _next_relay_seq(tx: Any, root_id: int) -> int:
    row = tx.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM desk_relays WHERE root_message_id = ?",
        (root_id,),
    ).fetchone()
    return int(row[0])


def _insert_relay(
    tx: Any,
    *,
    root_id: int,
    source_id: int,
    relay_msg_id: int,
    from_seat: str,
    to_seat: str,
    transfer_kind: str,
    relayed_by: str,
    relayed_at: float,
    run_id: str | None = None,
) -> dict[str, Any]:
    seq = _next_relay_seq(tx, root_id)
    cur = tx.execute(
        """INSERT INTO desk_relays (
            root_message_id, source_message_id, relay_message_id,
            from_seat, to_seat, transfer_kind, relayed_by, relayed_at, run_id, seq
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            root_id,
            source_id,
            relay_msg_id,
            from_seat,
            to_seat,
            transfer_kind,
            relayed_by,
            relayed_at,
            run_id,
            seq,
        ),
    )
    return {
        "id": int(cur.lastrowid),
        "root_message_id": root_id,
        "source_message_id": source_id,
        "relay_message_id": relay_msg_id,
        "from_seat": from_seat,
        "to_seat": to_seat,
        "transfer_kind": transfer_kind,
        "relayed_by": relayed_by,
        "relayed_at": relayed_at,
        "run_id": run_id,
        "seq": seq,
    }


def _room_ok(res: Mapping[str, Any]) -> dict[str, Any]:
    if not res.get("ok"):
        raise StateRefused(str(res.get("code") or "room_error"), str(res.get("message") or "Room read failed"))
    return dict(res)


def _room_over(store: Store) -> Any:
    from ..room import Room

    return Room.over(store)


def _room_data_or_none(res: Mapping[str, Any]) -> dict[str, Any] | None:
    if res.get("ok"):
        return res.get("data")
    if res.get("code") == "not_found":
        return None
    raise StateRefused(str(res.get("code") or "room_error"), str(res.get("message") or "Room read failed"))


def _sender_session_in_tx(room: Any, sender: Any, *, tx: Any) -> dict[str, Any] | None:
    """Read an ask sender's session row strictly via Room.session(tx=tx, live=False); None if absent or non-session."""
    if not isinstance(sender, str) or not sender.strip():
        return None
    return _room_data_or_none(room.session(sender, tx=tx, live=False))


def _root_row_via_room(room: Any, mid: int, *, reader: Any) -> dict[str, Any]:
    """Return root message row for `mid` using bounded Room.message lookups (follows carry_of at most once)."""
    m_row = _room_ok(room.message(mid, tx=reader))["data"]
    carry_of = m_row.get("carry_of")
    if carry_of is None:
        return m_row
    return _room_ok(room.message(int(carry_of), tx=reader))["data"]


def _normalize_ruling_components(
    payload: Mapping[str, Any],
    *,
    root_id: int,
    item_ref: str,
    deliver: str,
    found_answer_id: int | None,
    revises: str | None,
    grill: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Build normalized persisted ruling fields for canonical insert and exact-match idempotency checks."""
    p = dict(payload)
    item_meta_in = p.get("item") if isinstance(p.get("item"), Mapping) else {}
    raw_prog = p.get("program_ap")
    if raw_prog is None:
        raw_prog = item_meta_in.get("program")
    if raw_prog is None:
        raw_prog = p.get("program")
    program_ap = str(raw_prog).strip() if isinstance(raw_prog, str) and raw_prog.strip() else None
    inbox_n = p.get("inbox_n")
    if inbox_n is None:
        inbox_n = item_meta_in.get("inbox_n")

    show_dan = None if p.get("show_dan") is None else int(bool(p["show_dan"]))
    undoable = None if p.get("undoable") is None else int(bool(p["undoable"]))
    bar_met = None if p.get("bar_met") is None else int(bool(p["bar_met"]))
    attention = p.get("attention")
    if attention is not None:
        if isinstance(attention, bool) or not isinstance(attention, int) or attention not in (1, 2, 3):
            raise StateRefused("invalid_argument", f"attention must be 1, 2, or 3, got {attention!r}")
    bar_json = _json(p["bar"]) if p.get("bar") is not None else None

    eff_grill = dict(grill) if grill is not None else (
        dict(p["grill"]) if isinstance(p.get("grill"), Mapping) else None
    )
    grill_json = _json(eff_grill) if eff_grill is not None else None

    waiting_json = _json(p.get("waiting") if p.get("waiting") is not None else {})
    gate1_json = _json(p.get("gate1") if p.get("gate1") is not None else {})
    see_also_json = _json(p.get("see_also") if p.get("see_also") is not None else [])
    canonical_item = dict(item_meta_in) if item_meta_in else {
        "ref": item_ref,
        "root_message_id": root_id,
        "inbox_n": inbox_n,
        "program": program_ap,
    }
    item_meta_json = _json(canonical_item)

    known = {
        "id",
        "state",
        "outcome",
        "item",
        "written",
        "bar",
        "bar_met",
        "undoable",
        "show_dan",
        "attention",
        "title",
        "question",
        "ruling",
        "recommend",
        "waiting",
        "gate1",
        "grill",
        "see_also",
        "notes",
        "rests_on",
        "program",
        "program_ap",
        "inbox_n",
        "root_message_id",
        "deliver",
        "answer_message_id",
        "found_answer_id",
        "revises",
        "ruling_message_id",
        "report_ap",
        "pre_c7_report",
        "legacy_imported",
        "sent",
        "fate",
    }
    extra = {k: v for k, v in p.items() if k not in known}
    extra_json = _json(extra)

    notes_rows: list[dict[str, Any]] = []
    for index, raw_note in enumerate(p.get("notes") or (), 1):
        n = dict(raw_note)
        notes_rows.append({
            "note_n": int(n.get("n", index)),
            "basis": str(n["basis"]),
            "load_bearing": int(bool(n.get("load_bearing", False))),
            "level": n.get("level"),
            "q": n.get("q"),
            "a": n.get("a"),
            "quote": n.get("quote"),
            "ref": n.get("ref"),
            "date_text": n.get("date_text"),
            "pointer": n.get("pointer"),
            "checked_at": n.get("checked_at"),
        })

    evidence_rows: list[dict[str, Any]] = []
    for index, raw_ev in enumerate(p.get("rests_on") or (), 1):
        e = dict(raw_ev)
        evidence_rows.append({
            "seq": index,
            "ref": e.get("ref"),
            "level": e.get("level"),
            "effective_level": e.get("effective_level"),
            "climbs_to": e.get("climbs_to"),
            "said_at": e.get("said_at"),
            "age_days": e.get("age_days"),
            "current": None if e.get("current") is None else int(bool(e["current"])),
            "verified": None if e.get("verified") is None else int(bool(e["verified"])),
        })

    return {
        "item_ref": item_ref,
        "inbox_n": inbox_n,
        "program_ap": program_ap,
        "outcome": p["outcome"],
        "deliver": deliver,
        "bar_json": bar_json,
        "bar_met": bar_met,
        "undoable": undoable,
        "show_dan": show_dan,
        "attention": attention,
        "found_answer_id": found_answer_id,
        "revises": revises,
        "grill_json": grill_json,
        "title": p.get("title"),
        "question": p.get("question"),
        "ruling_text": p.get("ruling"),
        "recommend": p.get("recommend"),
        "waiting_json": waiting_json,
        "gate1_json": gate1_json,
        "see_also_json": see_also_json,
        "item_meta_json": item_meta_json,
        "extra_json": extra_json,
        "notes": notes_rows,
        "evidence": evidence_rows,
    }


def _ruling_canonical_fingerprint(
    row: Mapping[str, Any],
    body: Mapping[str, Any] | None,
    notes: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    msg_body: str | None,
) -> dict[str, Any]:
    b = dict(body or {})
    return {
        "deliver": row.get("deliver"),
        "outcome": row.get("outcome"),
        "program_ap": row.get("program_ap"),
        "show_dan": row.get("show_dan"),
        "attention": row.get("attention"),
        "undoable": row.get("undoable"),
        "bar_json": row.get("bar_json"),
        "bar_met": row.get("bar_met"),
        "revises": row.get("revises"),
        "found_answer_id": row.get("found_answer_id"),
        "grill_json": row.get("grill_json"),
        "title": b.get("title"),
        "question": b.get("question"),
        "ruling_text": b.get("ruling_text"),
        "recommend": b.get("recommend"),
        "waiting_json": b.get("waiting_json"),
        "gate1_json": b.get("gate1_json"),
        "see_also_json": b.get("see_also_json"),
        "notes": [
            {k: n.get(k) for k in ("note_n", "basis", "load_bearing", "level", "q", "a", "quote", "ref", "date_text", "pointer", "checked_at")}
            for n in notes
        ],
        "evidence": [
            {k: e.get(k) for k in ("seq", "ref", "level", "effective_level", "climbs_to", "said_at", "age_days", "current", "verified")}
            for e in evidence
        ],
        "msg_body": msg_body,
    }


# @beacon[
#   id=engine-desk@ruling_to_dict,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,
#   kind=ast,
#   comment=Projects normalized Desk v4 ruling rows, child tables, and optional linked core message row into the ruling dictionary (root_message_id, deliver, answer/found/ruling message ids, revises, report_ap, grill, read-only pre_c7_report, plus real sent state, passed_at-derived at, and returned_why; zero delivery_state, manufactured delivered flag, or level default). No database reads or secondary authority.,
# ]
def ruling_to_dict(
    row: Mapping[str, Any],
    bodies: Mapping[str, Any] | None,
    notes: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    fates: Sequence[Mapping[str, Any]],
    message: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Desk v4 ruling dictionary projected strictly from stored rows and optional linked message row."""
    r, b = dict(row), dict(bodies or {})
    out = _load(b.get("extra_json"), {})
    out.update(id=r["ruling_id"], state=r["state"], outcome=r["outcome"])
    for key, col in (
        ("title", "title"),
        ("question", "question"),
        ("ruling", "ruling_text"),
        ("recommend", "recommend"),
    ):
        out[key] = b.get(col)
    for key, col, default in (
        ("waiting", "waiting_json", {}),
        ("gate1", "gate1_json", {}),
        ("see_also", "see_also_json", []),
    ):
        out[key] = _load(b.get(col), default)
    grill_raw = r.get("grill_json") if r.get("grill_json") is not None else b.get("grill_json")
    out["grill"] = _load(grill_raw, {})
    out["item"] = _load(
        b.get("item_meta_json"),
        {"ref": r["item_ref"], "inbox_n": r.get("inbox_n"), "program": r.get("program_ap")},
    )
    out["written"] = {
        "by": r.get("written_by"),
        "desk": r.get("desk_label"),
        "run": r["run_id"],
        "at": _iso(r["written_at_ms"]),
    }
    out["bar"] = _load(r.get("bar_json"), None)
    for key in ("bar_met", "undoable", "show_dan"):
        if r.get(key) is not None:
            out[key] = bool(r[key])
    if r.get("attention") is not None:
        out["attention"] = r["attention"]
    out["root_message_id"] = r.get("root_message_id")
    out["deliver"] = r.get("deliver")
    out["answer_message_id"] = r.get("answer_message_id")
    out["found_answer_id"] = r.get("found_answer_id")
    out["revises"] = r.get("revises")
    out["ruling_message_id"] = r.get("ruling_message_id")
    out["report_ap"] = r.get("report_ap")
    out["legacy_imported"] = bool(r.get("legacy_imported"))
    if r.get("pre_c7_report") is not None:
        out["pre_c7_report"] = _load(r.get("pre_c7_report"), None)
    out["notes"] = []
    for raw in notes:
        n = dict(raw)
        note = {
            "n": n["note_n"],
            "basis": n["basis"],
            "load_bearing": bool(n["load_bearing"]),
            "q": n.get("q"),
            "a": n.get("a"),
        }
        note.update({
            k: n[k]
            for k in ("level", "quote", "ref", "date_text", "pointer", "checked_at")
            if n.get(k) is not None
        })
        out["notes"].append(note)
    out["rests_on"] = []
    for raw in evidence:
        e = dict(raw)
        piece = {k: v for k, v in e.items() if k not in ("ruling_id", "seq") and v is not None}
        if e.get("said_at") is not None and "climbs_to" not in piece:
            piece["climbs_to"] = None
        for key in ("current", "verified"):
            if key in piece:
                piece[key] = bool(piece[key])
        out["rests_on"].append(piece)
    fate = {
        "answered_by": None,
        "confirmed_by": None,
        "overruled_by": None,
        "wiped": None,
        "note": None,
        **out.get("fate", {}),
    }
    for raw in fates:
        f = dict(raw)
        key = {
            "close": "answered_by",
            "confirm": "confirmed_by",
            "overrule": "overruled_by",
            "wipe": "wiped",
        }[f["command"]]
        fate[key] = f.get("by_turn") or _iso(f["at_ms"])
        fate["note"] = f.get("note")
    out["fate"] = fate
    if message is not None:
        m = dict(message)
        sent: dict[str, Any] = {
            "message_id": m.get("id"),
            "key": m.get("key"),
            "kind": m.get("kind"),
            "to": m.get("to"),
            "state": m.get("state"),
        }
        if m.get("passed_at") is not None:
            sent["at"] = _iso(int(round(float(m["passed_at"]) * 1000)))
        if m.get("returned_why") is not None:
            sent["returned_why"] = m["returned_why"]
        out["sent"] = sent
    return out


# @beacon[
#   id=engine-desk@hydrate_rulings,
#   slice_labels=opc-desk-rulings,opc-room-api,opc-memory,
#   kind=ast,
#   comment=Single owner-backed Desk ruling hydrator shared by Desk._hydrate and Room._hydrate_desk_rulings: chunks child-table reads and executes one bounded PK batch query on messages for non-null answer_message_id/ruling_message_id (zero messages queries when all NULL, honest state='not known' on missing rows, real SQL errors propagate).,
# ]
def hydrate_rulings(reader: Any, rows: Sequence[Any]) -> list[dict[str, Any]]:
    """Hydrate Desk v4 ruling rows with child tables and batched linked messages (shared by Desk and Room)."""
    out: list[dict[str, Any]] = []
    for start in range(0, len(rows), 200):
        page = rows[start : start + 200]
        rids = [r["ruling_id"] for r in page]
        marks = ",".join("?" for _ in rids)
        children: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for table, order in (
            ("desk_ruling_bodies", "ruling_id"),
            ("desk_ruling_notes", "ruling_id, note_n"),
            ("desk_ruling_evidence", "ruling_id, seq"),
            ("desk_ruling_fates", "ruling_id, fate_seq"),
        ):
            grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for crow in _query_rows(
                reader,
                f"SELECT * FROM {table} WHERE ruling_id IN ({marks}) ORDER BY {order}",
                rids,
            ):
                grouped[crow["ruling_id"]].append(dict(crow))
            children[table] = grouped

        needed_msg_ids = sorted(
            {
                int(mid)
                for r in page
                for mid in (
                    r["answer_message_id"]
                    if r["answer_message_id"] is not None
                    else r["ruling_message_id"],
                )
                if mid is not None
            }
        )
        msg_by_id: dict[int, dict[str, Any]] = {}
        if needed_msg_ids:
            msg_marks = ",".join("?" for _ in needed_msg_ids)
            for mrow in _query_rows(
                reader,
                f'SELECT id, key, kind, "to", state, passed_at, returned_why FROM messages WHERE id IN ({msg_marks})',
                needed_msg_ids,
            ):
                msg_by_id[int(mrow["id"])] = dict(mrow)

        for row in page:
            rid = row["ruling_id"]
            body_list = children["desk_ruling_bodies"][rid]
            body_row = body_list[0] if body_list else None
            msg_id = (
                row["answer_message_id"]
                if row["answer_message_id"] is not None
                else row["ruling_message_id"]
            )
            if msg_id is None:
                linked_msg = None
            elif int(msg_id) in msg_by_id:
                linked_msg = msg_by_id[int(msg_id)]
            else:
                linked_msg = {
                    "id": int(msg_id),
                    "key": None,
                    "kind": None,
                    "to": None,
                    "state": "not known",
                    "passed_at": None,
                    "returned_why": None,
                }
            out.append(
                ruling_to_dict(
                    row,
                    body_row,
                    children["desk_ruling_notes"][rid],
                    children["desk_ruling_evidence"][rid],
                    children["desk_ruling_fates"][rid],
                    linked_msg,
                )
            )
    return out


# @beacon[
#   id=engine-desk@desk_close_write_modules,
#   slice_labels=opc-desk-rulings,opc-engine,opc-data-map,
#   kind=ast,
#   comment=Derive the Desk run-stop transaction by adding desk to Core park_write_modules, the bound X22 act-stop selector; no private filler list or unused purge authority.,
# ]
def desk_close_write_modules() -> tuple[str, ...]:
    """Return the sorted Store.write tuple combining desk with the core's bound close-filler modules."""
    modules = state.park_write_modules()
    core_modules = (modules,) if isinstance(modules, str) else modules
    return tuple(sorted({"desk", *core_modules}))


# @beacon[
#   id=engine-desk@Desk,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,opc-data-map,
#   kind=ast,
#   comment=Desk v4 facade over desk/state and core-derived close-filler modules in engine.sqlite3: starts runs strictly via U2-P5 oc_seat.dispatch_two_tx (X8), commits rulings atomically with declared delivery/X18/desk_relays custody transfer and CQ-2 steer revisions, finishes/closes runs with surviving card notices and I-8 session closes, records attested fates preserving [ap:CRWY2E] card-close independence, manages primary/inbox relays and report_ap, computes _is_ring_root dispatcher cover bounds, and serves kept indexed readers.,
# ]
class Desk:
    """Desk v4 state authority over engine.sqlite3 with atomic core-derived run close, Room, and U2-P5."""

    def __init__(self, store: Store, *, ensure_schema: bool = True) -> None:
        self.store = store
        if ensure_schema:
            ensure(store)

    @classmethod
    def open(cls, path: Any = None) -> "Desk":
        store = Store.open(path)
        try:
            return cls(store, ensure_schema=True)
        except BaseException:
            store.close()
            raise

    @classmethod
    def reader(cls, path: Any = None) -> "Desk":
        store = Store.reader(path)
        try:
            return cls(store, ensure_schema=False)
        except BaseException:
            store.close()
            raise

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> "Desk":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _hydrate(self, reader: Any, rows: Sequence[Any]) -> list[dict[str, Any]]:
        """Hydrate ruling rows via the single owner-backed hydrate_rulings helper."""
        return hydrate_rulings(reader, rows)

    def _read(self, sql: str, args: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self.store.read_snapshot() as snap:
            return self._hydrate(snap, snap.read(sql, args))

    # ------------------------------------------------------------------ Kept Desk readers

    def open_cards(self, *, include_all_cards: bool = False) -> list[dict[str, Any]]:
        if include_all_cards:
            return self._read(
                PARENT_SQL
                + " WHERE r.outcome IN ('to-dan','to-manager') AND r.state != 'wiped'"
                + " ORDER BY r.written_at_ms, r.ruling_id"
            )
        return self._read(OPEN_CARDS_SQL)

    def settled_since(self, since_ms: int) -> list[dict[str, Any]]:
        return self._read(SETTLED_SQL, (since_ms,))

    def history(self, *, since_ms: int | None = None, ruling_id: str | None = None) -> list[dict[str, Any]]:
        if ruling_id is not None:
            row = self.ruling_by_id(ruling_id)
            return [row] if row is not None else []
        sql = PARENT_SQL + " INDEXED BY desk_rulings_written_at"
        return self._read(
            sql
            + (" WHERE written_at_ms >= ?" if since_ms is not None else "")
            + " ORDER BY written_at_ms DESC, ruling_id DESC",
            (since_ms,) if since_ms is not None else (),
        )

    def ruling_by_id(self, ruling_id: str) -> dict[str, Any] | None:
        rows = self._read(BY_ID_SQL, (ruling_id,))
        return rows[0] if rows else None

    def run_rulings(self, run_id: str) -> list[dict[str, Any]]:
        return self._read(RUN_SQL, (run_id,))

    def fates_for(self, ruling_id: str) -> list[dict[str, Any]]:
        with self.store.read_snapshot() as snap:
            return [
                dict(r)
                for r in snap.read(
                    "SELECT * FROM desk_ruling_fates WHERE ruling_id=? ORDER BY fate_seq",
                    (ruling_id,),
                )
            ]

    def changes_since(
        self,
        after_seq: int,
        *,
        limit: int = 200,
    ) -> tuple[list[dict[str, Any]], int, str | None, str]:
        with self.store.read_snapshot() as snap:
            rows = snap.read(CHANGES_SQL, (after_seq, limit))
            counters = {
                r["key"]: r
                for r in snap.read(
                    "SELECT * FROM desk_counters WHERE key IN ('ruling_seq','store_id')"
                )
            }
            end = int(rows[-1]["updated_seq"]) if rows else int(counters["ruling_seq"]["value"])
            witness = snap.read("SELECT chain_hash FROM desk_seq_log WHERE seq=?", (end,))
            chain = witness[0][0] if witness else ("0" * 64 if end == 0 else None)
            return self._hydrate(snap, rows), end, chain, str(counters["store_id"]["text_value"])

    def eligible_page(
        self,
        cutoff_ms: int,
        *,
        after_ms: int = 0,
        after_id: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Caller supplies the L5 cutoff (730 days in D-3); no local age policy and no witness pruning."""
        return self._read(ELIGIBLE_SQL, (cutoff_ms, after_ms, after_id, limit))

    def seq_witness(self, seq: int) -> tuple[str, int, str | None, str | None]:
        with self.store.read_snapshot() as snap:
            counters = {
                r["key"]: r
                for r in snap.read(
                    "SELECT * FROM desk_counters WHERE key IN ('ruling_seq','ruling_chain_hash','store_id')"
                )
            }
            row = snap.read("SELECT chain_hash FROM desk_seq_log WHERE seq=?", (seq,))
            return (
                str(counters["store_id"]["text_value"]),
                int(counters["ruling_seq"]["value"]),
                row[0][0] if row else ("0" * 64 if seq == 0 else None),
                counters["ruling_chain_hash"]["text_value"],
            )

    def allocate_desk_label(self, now_ms: int | None = None) -> str:
        with self.store.write("desk") as tx:
            return f"Desk-{_counter_tx(tx, 'desk_label', _now_ms(now_ms)):03d}"

    def get_modes(self) -> dict[str, Any]:
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT scope, bar_json, grill_mode, set_by, set_at_ms FROM desk_modes ORDER BY scope")
            modes = {
                r["scope"]: {"bar": _load(r["bar_json"]), "grill": r["grill_mode"]}
                for r in rows
            }
            return {"default": modes.pop("default", None), "programs": modes}

    def set_mode(
        self,
        scope: str,
        *,
        bar: Sequence[int],
        grill_mode: str,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(scope, str) or not scope.strip():
            raise StateRefused("invalid_argument", "mode scope must be non-empty")
        bar_list = [int(n) for n in bar]
        if not bar_list or any(n < 1 or n > 6 for n in bar_list):
            raise StateRefused("invalid_argument", f"bar must contain levels 1..6, got {bar!r}")
        if grill_mode not in VALID_GRILL_MODES:
            raise StateRefused(
                "invalid_argument",
                f"grill_mode must be one of {sorted(VALID_GRILL_MODES)}, got {grill_mode!r}",
            )
        at_ms = _now_ms(now_ms)
        with self.store.write(("desk", "state")) as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            cid = caller_row["id"]
            if not (
                state_sessions.holds(tx, cid, "role:primary")
                or state_sessions.holds(tx, cid, "role:desk")
            ):
                raise StateRefused(
                    "no_authority",
                    f"caller {cid!r} holds neither role:primary nor role:desk for set_mode",
                )
            tx.execute(
                """INSERT INTO desk_modes (scope, bar_json, grill_mode, set_by, set_at_ms)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(scope) DO UPDATE SET
                     bar_json = excluded.bar_json,
                     grill_mode = excluded.grill_mode,
                     set_by = excluded.set_by,
                     set_at_ms = excluded.set_at_ms""",
                (scope.strip(), _json(bar_list), grill_mode, cid, at_ms),
            )
            return {"scope": scope.strip(), "bar": bar_list, "grill": grill_mode, "set_by": cid, "set_at_ms": at_ms}

    # ------------------------------------------------------------------ Run start via U2-P5 (CQ-3 / X8)

    # @beacon[
    #   id=engine-desk@Desk.start_run,
    #   slice_labels=opc-desk-rulings,opc-engine,opc-data-map,opc-desk-delivery,
    #   kind=ast,
    #   comment=Starts one Desk batch run strictly through U2-P5 oc_seat.dispatch_two_tx (zero Desk-local Tx1/Tx2): Pre-Tx1 validates passed role:desk messages rejecting ring roots (_is_ring_root), exhausts desk_relays, skips done pairs (returning all_items_already_done), checks item_claimed, collects prior_released_run_id, enforces declarative background_seat_policy.check_launch (row='MGR_TOOL.desk', launcher='oc_desk.run', one-hop parent seat/row from Room.session), prepares per-engine launch inputs and composes mode='desk-run' (agy_desk_run/claude_desk_run carrying agents/memory/desk.md, or None on OpenCode) via oc_seat.prepare_launch_inputs so fresh native runs receive Desk doctrine and record published sessions.prompt_source, and delegates Tx1+Tx2 (row='MGR_TOOL.desk', M1, covered:M1 ring to role:desk, F6 X8 hook) to dispatch_two_tx.,
    # ]
    def start_run(
        self,
        caller: str | None,
        from_messages: Sequence[int | str],
        *,
        run_id: str | None = None,
        desk_label: str | None = None,
        mode_by_program: Mapping[str, Any] | None = None,
        engine: str = "opencode",
        socket: str | None = None,
        requested_model: str | None = None,
        requested_ladder: str | None = None,
        requested_rung: str | None = None,
        variant: str | None = None,
        title: str | None = None,
        agent: str | None = None,
        target: float | None = None,
        compose_m1_fn: Callable[..., str] | None = None,
        m1_body: str | None = None,
        host: Any = None,
        catalog: Mapping[str, Any] | None = None,
        no_wait: bool = True,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Validate batch items via Room, then start one fresh `desk-run` session via U2-P5 `dispatch_two_tx`."""
        if not from_messages:
            raise StateRefused("invalid_argument", "from_messages must be non-empty")

        ts = _now_s(now)
        room = _room_over(self.store)

        if caller is not None:
            caller_id = caller
        else:
            try:
                caller_id = identity.session_identity(env)
            except identity.IdentityRefused as err:
                raise StateRefused(err.code, err.message) from None

        # Pre-Tx1 Room check (Design §5.4.4).
        with self.store.read_snapshot() as snap:
            expanded_by_root: dict[int, int] = {}
            expanded_order: list[tuple[int, int]] = []
            for raw_mid in from_messages:
                mid = _parse_msg_id(raw_mid)
                m_row = _room_ok(room.message(mid, tx=snap))["data"]
                if m_row["to"] != "role:desk" or m_row["state"] != "passed":
                    raise StateRefused(
                        "invalid_batch_item",
                        f"message M-{mid} has to={m_row['to']!r}, state={m_row['state']!r}; expected to='role:desk', state='passed'",
                    )
                r_row = _root_row_via_room(room, mid, reader=snap)
                if r_row["kind"] == "ring":
                    raise StateRefused(
                        "ring_not_batch_item",
                        f"message M-{mid} (root M-{r_row['id']}) is ring-rooted and cannot enter a Desk batch",
                    )
                source_id = int(r_row["id"])
                relays = _exhaust_relays_for_message(room, source_id, tx=snap)
                pairs = (
                    [(int(rel["root_message_id"]), source_id) for rel in relays]
                    if relays
                    else [(source_id, source_id)]
                )
                for root_id, src_id in pairs:
                    prev_src = expanded_by_root.get(root_id)
                    if prev_src is not None:
                        if prev_src != src_id:
                            raise StateRefused(
                                "duplicate_root",
                                f"root M-{root_id} expanded from multiple sources: M-{prev_src} and M-{src_id}",
                            )
                        continue
                    expanded_by_root[root_id] = src_id
                    expanded_order.append((root_id, src_id))

            unclaimed: list[tuple[int, int]] = []
            skipped_done: list[tuple[int, int]] = []
            for root_id, src_id in expanded_order:
                done_rows = snap.read(
                    "SELECT 1 FROM desk_run_items INDEXED BY desk_run_items_root_source "
                    "WHERE root_message_id = ? AND source_message_id = ? AND state = 'done' LIMIT 1",
                    (root_id, src_id),
                )
                if done_rows:
                    skipped_done.append((root_id, src_id))
                else:
                    unclaimed.append((root_id, src_id))

            if not unclaimed:
                return {
                    "status": "all_items_already_done",
                    "run_id": None,
                    "desk_label": None,
                    "desk_session": None,
                    "m1_message_id": None,
                    "ring_message_id": None,
                    "items": [],
                    "skipped_done": [
                        {"root_message_id": r, "source_message_id": s} for r, s in skipped_done
                    ],
                    "deduped": False,
                }

            expected_items: list[tuple[int, int, str | None]] = []
            item_dicts: list[dict[str, Any]] = []
            for root_id, src_id in unclaimed:
                open_item = _room_ok(room.desk_open_item_for_root(root_id, tx=snap))["data"]
                if open_item is not None:
                    raise StateRefused(
                        "item_claimed",
                        f"root M-{root_id} is already open in Desk run {open_item['run_id']}",
                        details={"root_message_id": root_id, "run_id": open_item["run_id"]},
                    )
                rel_rows = snap.read(
                    "SELECT run_id FROM desk_run_items INDEXED BY desk_run_items_root_released "
                    "WHERE root_message_id = ? AND state = 'released' ORDER BY run_id DESC LIMIT 1",
                    (root_id,),
                )
                prior_released = rel_rows[0]["run_id"] if rel_rows else None
                expected_items.append((root_id, src_id, prior_released))
                item_dicts.append({
                    "root_message_id": root_id,
                    "source_message_id": src_id,
                    "prior_released_run_id": prior_released,
                })

            if run_id is None:
                candidate = ids.format_run_id("DK", datetime.fromtimestamp(ts, timezone.utc))
                while snap.read("SELECT 1 FROM desk_runs WHERE run_id = ?", (candidate,)):
                    minted = ids.parse_id(candidate, expected_kind="DK")
                    bumped = (
                        datetime.strptime(minted.day + minted.seq_str, "%Y%m%d%H%M%S")
                        .replace(tzinfo=timezone.utc)
                        .timestamp()
                        + 1
                    )
                    candidate = ids.format_run_id("DK", datetime.fromtimestamp(bumped, timezone.utc))
                eff_run_id = candidate
            else:
                eff_run_id = str(run_id).strip()
                if not eff_run_id:
                    raise StateRefused("invalid_argument", "run_id must be non-empty")

        import background_seat_policy
        from background_seat_policy import BackgroundSeatError, Classification

        parent_res = room.session(caller_id, live=False)
        if parent_res.get("ok"):
            parent_data = parent_res.get("data") or {}
            parent_seat = parent_data.get("seat")
            parent_row = parent_data.get("row")
        elif parent_res.get("code") == "not_found":
            parent_seat = None
            parent_row = None
        else:
            raise StateRefused(
                str(parent_res.get("code") or "room_error"),
                str(parent_res.get("message") or f"Room.session({caller_id}) failed"),
            )
        try:
            background_seat_policy.check_launch(
                backend=engine,
                own=Classification(row="MGR_TOOL.desk", launcher="oc_desk.run"),
                parent_seat=parent_seat,
                parent_row=parent_row,
            )
        except BackgroundSeatError as err:
            raise StateRefused(err.code, str(err)) from None

        import oc_backend
        import oc_seat

        try:
            launch_inputs = oc_seat.prepare_launch_inputs(
                engine,
                mode="desk-run",
                agent=agent,
                model=requested_model,
                variant=variant,
            )
        except oc_backend.SeatError as err:
            raise StateRefused(err.code or "dispatch_failed", str(err)) from None

        eff_label = desk_label if desk_label is not None else self.allocate_desk_label(int(round(ts * 1000)))

        if compose_m1_fn is not None:
            def _build_m1(sid: str) -> str:
                return compose_m1_fn(
                    run_id=eff_run_id,
                    desk_label=eff_label,
                    desk_session=sid,
                    items=item_dicts,
                )
            body_arg: str | Callable[[str], str] = _build_m1
        elif m1_body is not None:
            body_arg = m1_body
        else:
            lines = [f"Desk run {eff_run_id} ({eff_label})"]
            for it in item_dicts:
                line = f"- root M-{it['root_message_id']} (source M-{it['source_message_id']})"
                if it["prior_released_run_id"] is not None:
                    line += f" [prior_released_run_id={it['prior_released_run_id']}]"
                lines.append(line)
            body_arg = "\n".join(lines)

        try:
            disp = oc_seat.dispatch_two_tx(
                store=self.store,
                room=room,
                engine=engine,
                role="desk-run",
                program=None,
                socket=socket,
                body=body_arg,
                m1_key=f"desk-run:{eff_run_id}",
                delivery="steer",
                parent=caller_id,
                model=launch_inputs["model"],
                requested_model=launch_inputs["requested_model"],
                requested_ladder=requested_ladder,
                requested_rung=requested_rung,
                variant=launch_inputs["variant"],
                title=title or f"{eff_label} {eff_run_id}",
                agent=launch_inputs["agent"],
                row="MGR_TOOL.desk",
                target=target,
                no_wait=no_wait,
                env=env,
                catalog=catalog,
                host=host,
                cwd=launch_inputs["cwd"],
                system_prompt=launch_inputs["system_prompt"],
                ring_to="role:desk",
                ring_key=f"desk-run-ring:{eff_run_id}",
                dispatch_args={
                    "run_id": eff_run_id,
                    "from_messages": list(from_messages),
                    "expected_items": expected_items,
                    "desk_label": eff_label,
                    "mode_by_program": dict(mode_by_program) if mode_by_program is not None else None,
                },
                now=ts,
            )
        except oc_backend.SeatError as err:
            raise StateRefused(err.code or "dispatch_failed", str(err)) from None

        return {
            "status": "deduped" if disp.get("deduped") else "started",
            "run_id": eff_run_id,
            "desk_label": eff_label,
            "desk_session": disp["session"],
            "m1_message_id": disp["message_id"],
            "ring_message_id": disp.get("ring_id"),
            "items": item_dicts,
            "skipped_done": [
                {"root_message_id": r, "source_message_id": s} for r, s in skipped_done
            ],
            "deduped": bool(disp.get("deduped")),
        }

    # ------------------------------------------------------------------ Ruling commit

    # @beacon[
    #   id=engine-desk@Desk.commit_ruling,
    #   slice_labels=opc-desk-rulings,opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=Commits ruling and declared delivery atomically with exact retry and Room-owned answer chains. Running and stopped askers accept answers; purged askers refuse ask_sender_deleted. Recorded delivery without an active answer admits purged or non-session senders without a fake answer. Initial answers and CQ-2 revisions route through state_messages.resolve_answer_target while keeping ask_sender_deleted on purged senders. Preserve X18 custody, CQ-2 revisions, recipient disposition, ruling children and the sequence witness.,
    # ]
    def commit_ruling(
        self,
        run_id: str,
        root_message_id: int | str,
        ruling_payload: Mapping[str, Any],
        *,
        deliver: str,
        answer_found: int | str | None = None,
        revises: str | None = None,
        grill: Mapping[str, Any] | None = None,
        message_text: str | None = None,
        message_builder: Callable[[str], str] | None = None,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
        """Commit one ruling and delivery atomically; recorded asks without an answer need a purged or non-session sender."""
        root_id = _parse_msg_id(root_message_id)
        if deliver not in VALID_DELIVERS:
            raise StateRefused(
                "invalid_argument",
                f"deliver must be one of {sorted(VALID_DELIVERS)}, got {deliver!r}",
            )
        outcome = ruling_payload.get("outcome")
        if outcome not in VALID_OUTCOMES:
            raise StateRefused(
                "invalid_argument",
                f"outcome must be one of {sorted(VALID_OUTCOMES)}, got {outcome!r}",
            )
        found_ans_id = _parse_msg_id(answer_found) if answer_found is not None else None
        eff_revises = revises.strip().upper() if isinstance(revises, str) and revises.strip() else None
        raw_item_ref = ruling_payload.get("item")
        if isinstance(raw_item_ref, Mapping):
            item_ref = str(raw_item_ref.get("ref") or f"M-{root_id}")
        elif isinstance(raw_item_ref, str) and raw_item_ref.strip():
            item_ref = raw_item_ref.strip()
        else:
            item_ref = f"M-{root_id}"

        norm = _normalize_ruling_components(
            ruling_payload,
            root_id=root_id,
            item_ref=item_ref,
            deliver=deliver,
            found_answer_id=found_ans_id,
            revises=eff_revises,
            grill=grill,
        )

        ts = _now_s(now)
        at_ms = _now_ms(now=ts)
        room = _room_over(self.store)

        with self.store.write(("desk", "state")) as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            caller_id = caller_row["id"]

            run_row = tx.execute("SELECT * FROM desk_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run_row is None:
                raise StateRefused("run_not_found", f"Desk run not found: {run_id}")
            if run_row["desk_session"] != caller_id:
                raise StateRefused(
                    "not_run_session",
                    f"caller {caller_id!r} is not desk_session {run_row['desk_session']!r} for run {run_id}",
                )

            # Idempotent retry check FIRST (Design §5.4.4).
            existing = tx.execute(
                "SELECT * FROM desk_rulings WHERE run_id = ? AND root_message_id = ? AND legacy_imported = 0",
                (run_id, root_id),
            ).fetchone()
            if existing is not None:
                if existing["written_by"] != caller_id:
                    raise StateRefused(
                        "ruling_payload_mismatch",
                        f"existing ruling {existing['ruling_id']} was written by {existing['written_by']!r}, not {caller_id!r}",
                    )
                ex_rid = existing["ruling_id"]
                ex_body = tx.execute("SELECT * FROM desk_ruling_bodies WHERE ruling_id = ?", (ex_rid,)).fetchone()
                ex_notes = tx.execute(
                    "SELECT * FROM desk_ruling_notes WHERE ruling_id = ? ORDER BY note_n",
                    (ex_rid,),
                ).fetchall()
                ex_ev = tx.execute(
                    "SELECT * FROM desk_ruling_evidence WHERE ruling_id = ? ORDER BY seq",
                    (ex_rid,),
                ).fetchall()
                linked_mid = (
                    existing["answer_message_id"]
                    if existing["answer_message_id"] is not None
                    else existing["ruling_message_id"]
                )
                ex_msg = _room_ok(room.message(int(linked_mid), tx=tx))["data"] if linked_mid is not None else None
                ex_msg_body = ex_msg["body"] if ex_msg is not None else None

                if deliver == "recorded":
                    expected_msg_body = None
                elif callable(message_builder):
                    expected_msg_body = message_builder(ex_rid)
                elif message_text is not None:
                    expected_msg_body = message_text
                else:
                    expected_msg_body = str(norm["ruling_text"] or "")

                stored_fp = _ruling_canonical_fingerprint(
                    dict(existing),
                    dict(ex_body) if ex_body is not None else None,
                    [dict(n) for n in ex_notes],
                    [dict(e) for e in ex_ev],
                    ex_msg_body,
                )
                req_fp = {
                    "deliver": norm["deliver"],
                    "outcome": norm["outcome"],
                    "program_ap": norm["program_ap"],
                    "show_dan": norm["show_dan"],
                    "attention": norm["attention"],
                    "undoable": norm["undoable"],
                    "bar_json": norm["bar_json"],
                    "bar_met": norm["bar_met"],
                    "revises": norm["revises"],
                    "found_answer_id": norm["found_answer_id"],
                    "grill_json": norm["grill_json"],
                    "title": norm["title"],
                    "question": norm["question"],
                    "ruling_text": norm["ruling_text"],
                    "recommend": norm["recommend"],
                    "waiting_json": norm["waiting_json"],
                    "gate1_json": norm["gate1_json"],
                    "see_also_json": norm["see_also_json"],
                    "notes": norm["notes"],
                    "evidence": norm["evidence"],
                    "msg_body": expected_msg_body,
                }
                if stored_fp != req_fp:
                    raise StateRefused(
                        "ruling_payload_mismatch",
                        f"retry payload for ({run_id}, M-{root_id}) differs from committed ruling {ex_rid}",
                    )
                hydrated = self._hydrate(tx, [existing])[0]
                if existing["deliver"] == "recorded" and existing["found_answer_id"] is None:
                    retry_root = _room_ok(room.message(root_id, tx=tx))["data"]
                    if retry_root["kind"] == "ask":
                        retry_sender = _sender_session_in_tx(room, retry_root.get("sender"), tx=tx)
                        if retry_sender is not None and retry_sender.get("purge_state") == "purged":
                            hydrated["sender_deleted"] = True
                elif existing["deliver"] == "to-program" and existing["program_ap"] and ex_msg is not None:
                    hydrated["recipient_disposition"] = _room_ok(
                        room.recipient_disposition(
                            f"program:{existing['program_ap']}",
                            delivery=ex_msg["delivery"],
                            live=False,
                            tx=tx,
                        )
                    )["data"]
                return hydrated, ex_msg, False

            if run_row["state"] != "open":
                raise StateRefused("run_not_open", f"Desk run {run_id} is {run_row['state']!r}, not 'open'")

            item = tx.execute(
                "SELECT * FROM desk_run_items WHERE run_id = ? AND root_message_id = ?",
                (run_id, root_id),
            ).fetchone()
            if item is None:
                raise StateRefused("item_not_in_run", f"root M-{root_id} is not an item of run {run_id}")
            if item["state"] != "open" or item["exit"] is not None:
                raise StateRefused(
                    "item_already_exited",
                    f"root M-{root_id} in run {run_id} already has state={item['state']!r}, exit={item['exit']!r}",
                )

            root = _room_ok(room.message(root_id, tx=tx))["data"]

            prior_ruling = None
            if eff_revises is not None:
                prior_ruling = tx.execute(
                    "SELECT * FROM desk_rulings WHERE ruling_id = ?",
                    (eff_revises,),
                ).fetchone()
                if prior_ruling is None:
                    raise StateRefused("revises_not_found", f"prior ruling {eff_revises} not found")
                if prior_ruling["root_message_id"] != root_id:
                    raise StateRefused(
                        "revises_root_mismatch",
                        f"prior ruling {eff_revises} is for root M-{prior_ruling['root_message_id']}, not M-{root_id}",
                    )

            # Validate deliver preconditions BEFORE allocating ruling_id / ruling_seq.
            is_cq2_answer_revision = False
            recorded_sender_deleted = False
            if deliver == "answer":
                if root["kind"] != "ask":
                    raise StateRefused(
                        "not_an_ask",
                        f"deliver='answer' requires an ask root; M-{root_id} has kind {root['kind']!r}",
                    )
                sender_data = _sender_session_in_tx(room, root.get("sender"), tx=tx)
                if sender_data is not None and sender_data.get("purge_state") == "purged":
                    raise StateRefused(
                        "ask_sender_deleted",
                        f"ask M-{root_id} sender {root['sender']} is purged; "
                        "cannot deliver kind='answer' to a deleted session. "
                        "Use --deliver to-program or --deliver to-manager if a live seat still needs the ruling, "
                        "or --deliver recorded if resolved/moot.",
                        details={
                            "root_message_id": root_id,
                            "sender": root["sender"],
                            "sender_purge_state": sender_data["purge_state"],
                            "sender_program": sender_data.get("program"),
                            "sender_seat": sender_data.get("seat"),
                        },
                    )
                active_ans = _room_data_or_none(room.active_answer_for(root_id, tx=tx))
                if eff_revises is None:
                    if active_ans is not None:
                        raise StateRefused(
                            "already_answered",
                            f"ask M-{root_id} already has active answer M-{active_ans['id']}",
                            details={"active_answer_id": int(active_ans["id"])},
                        )
                else:
                    if prior_ruling["answer_message_id"] is None:
                        if active_ans is not None:
                            raise StateRefused(
                                "already_answered",
                                f"ask M-{root_id} already has active answer M-{active_ans['id']}",
                                details={"active_answer_id": int(active_ans["id"])},
                            )
                    else:
                        if active_ans is None or int(active_ans["id"]) != int(prior_ruling["answer_message_id"]):
                            raise StateRefused(
                                "not_own_answer",
                                f"active answer for M-{root_id} does not match prior ruling {eff_revises} answer M-{prior_ruling['answer_message_id']}",
                            )
                        is_cq2_answer_revision = True
            elif deliver == "recorded":
                if root["kind"] == "ask":
                    active_ans = _room_data_or_none(room.active_answer_for(root_id, tx=tx))
                    if active_ans is not None:
                        if found_ans_id is None:
                            raise StateRefused(
                                "answer_found_required",
                                f"deliver='recorded' on ask M-{root_id} requires answer_found=M-{active_ans['id']}",
                                details={"active_answer_id": int(active_ans["id"])},
                            )
                        if found_ans_id != int(active_ans["id"]):
                            raise StateRefused(
                                "answer_mismatch",
                                f"answer_found M-{found_ans_id} does not match active answer M-{active_ans['id']}",
                                details={"active_answer_id": int(active_ans["id"])},
                            )
                    else:
                        sender_data = _sender_session_in_tx(room, root.get("sender"), tx=tx)
                        sender_deleted = (
                            sender_data is not None and sender_data.get("purge_state") == "purged"
                        )
                        if found_ans_id is None and (sender_data is None or sender_deleted):
                            recorded_sender_deleted = sender_deleted
                        elif sender_deleted:
                            raise StateRefused(
                                "answer_not_found",
                                f"deliver='recorded' on ask M-{root_id} found no active answer in Room; "
                                "omit --answer-found to record a deleted-sender ask without an answer",
                            )
                        else:
                            raise StateRefused(
                                "answer_not_found",
                                f"deliver='recorded' on ask M-{root_id} requires an active answer in Room",
                            )
            elif deliver == "to-program":
                prog_ap = norm["program_ap"]
                if not prog_ap or _AP_RE.fullmatch(prog_ap) is None:
                    raise StateRefused(
                        "invalid_argument",
                        f"deliver='to-program' requires a valid [ap:...] program_ap, got {prog_ap!r}",
                    )
                prog_res = _room_ok(room.program(prog_ap, tx=tx))["data"]
                if prog_res.get("lifecycle") == "sealed":
                    raise StateRefused(
                        "target_program_sealed",
                        f"cannot deliver ruling to sealed program {prog_ap}",
                    )

            day = datetime.fromtimestamp(at_ms / 1000, timezone.utc).strftime("%Y%m%d")
            rid = ids.format_id("DR", day, _counter_tx(tx, "DR-" + day, at_ms))

            if deliver == "recorded":
                msg_body = None
            elif callable(message_builder):
                msg_body = message_builder(rid)
            elif message_text is not None:
                msg_body = message_text
            else:
                msg_body = str(norm["ruling_text"] or "")

            sent_msg: dict[str, Any] | None = None
            answer_message_id: int | None = None
            ruling_message_id: int | None = None
            stored_found_answer_id: int | None = found_ans_id if (deliver == "recorded" and root["kind"] == "ask") else None
            to_program_disposition: dict[str, Any] | None = None

            if deliver == "answer":
                if is_cq2_answer_revision:
                    # Enforce X18 custody before sending CQ-2 superseding revision steer.
                    x18_answer_custodian(tx, caller=caller_id, root=root, reply_to_id=root_id)
                    sent_msg, _created = state_messages.send_message(
                        tx,
                        kind="steer",
                        key=f"desk:ruling:{rid}",
                        to=state_messages.resolve_answer_target(tx, root["sender"]),
                        delivery="steer",
                        reply_to=root_id,
                        supersedes=int(prior_ruling["answer_message_id"]),
                        body=msg_body,
                        sender=caller_id,
                        env=env,
                        now=ts,
                    )
                    answer_message_id = int(sent_msg["id"])
                else:
                    sent_msg, created = state_messages.send_message(
                        tx,
                        kind="answer",
                        reply_to=root_id,
                        body=msg_body,
                        delivery="steer",
                        sender=caller_id,
                        env=env,
                        now=ts,
                    )
                    if not created:
                        raise StateRefused(
                            "already_answered",
                            f"ask M-{root_id} already has active answer M-{sent_msg['id']}",
                            details={"active_answer_id": int(sent_msg["id"])},
                        )
                    answer_message_id = int(sent_msg["id"])
            elif deliver == "to-manager":
                sup_id = (
                    int(prior_ruling["ruling_message_id"])
                    if (prior_ruling is not None and prior_ruling["ruling_message_id"] is not None)
                    else None
                )
                sent_msg, _created = state_messages.send_message(
                    tx,
                    kind="notice",
                    key=f"desk:ruling:{rid}",
                    to="role:primary",
                    delivery="steer",
                    supersedes=sup_id,
                    body=msg_body,
                    sender=caller_id,
                    env=env,
                    now=ts,
                )
                ruling_message_id = int(sent_msg["id"])
                if root["kind"] == "ask":
                    _insert_relay(
                        tx,
                        root_id=root_id,
                        source_id=int(item["source_message_id"]),
                        relay_msg_id=ruling_message_id,
                        from_seat="role:desk",
                        to_seat="role:primary",
                        transfer_kind="ruling_to_manager",
                        relayed_by=caller_id,
                        relayed_at=ts,
                        run_id=run_id,
                    )
            elif deliver == "to-program":
                sup_id = (
                    int(prior_ruling["ruling_message_id"])
                    if (prior_ruling is not None and prior_ruling["ruling_message_id"] is not None)
                    else None
                )
                target_seat = f"program:{norm['program_ap']}"
                sent_msg, _created = state_messages.send_message(
                    tx,
                    kind="steer",
                    key=f"desk:ruling:{rid}",
                    to=target_seat,
                    delivery="steer",
                    supersedes=sup_id,
                    body=msg_body,
                    sender=caller_id,
                    env=env,
                    now=ts,
                )
                ruling_message_id = int(sent_msg["id"])
                if root["kind"] == "ask":
                    _insert_relay(
                        tx,
                        root_id=root_id,
                        source_id=int(item["source_message_id"]),
                        relay_msg_id=ruling_message_id,
                        from_seat="role:desk",
                        to_seat=target_seat,
                        transfer_kind="ruling_to_program",
                        relayed_by=caller_id,
                        relayed_at=ts,
                        run_id=run_id,
                    )
                to_program_disposition = _room_ok(
                    room.recipient_disposition(
                        target_seat,
                        delivery=sent_msg["delivery"],
                        live=False,
                        tx=tx,
                    )
                )["data"]

            provisional_seq = (
                int(tx.execute("SELECT value FROM desk_counters WHERE key='ruling_seq'").fetchone()[0]) + 1
            )
            _insert(
                tx,
                "desk_rulings",
                {
                    "ruling_id": rid,
                    "run_id": run_id,
                    "item_ref": norm["item_ref"],
                    "inbox_n": norm["inbox_n"],
                    "program_ap": norm["program_ap"],
                    "outcome": norm["outcome"],
                    "state": "active",
                    "authority_rev": 1,
                    "authority_actor": "desk",
                    "bar_json": norm["bar_json"],
                    "bar_met": norm["bar_met"],
                    "undoable": norm["undoable"],
                    "show_dan": norm["show_dan"],
                    "attention": norm["attention"],
                    "desk_label": run_row["desk_label"],
                    "written_by": caller_id,
                    "written_at_ms": at_ms,
                    "written_day": f"{day[:4]}-{day[4:6]}-{day[6:]}",
                    "root_message_id": root_id,
                    "deliver": deliver,
                    "answer_message_id": answer_message_id,
                    "found_answer_id": stored_found_answer_id,
                    "revises": eff_revises,
                    "ruling_message_id": ruling_message_id,
                    "report_ap": None,
                    "grill_json": norm["grill_json"],
                    "pre_c7_report": None,
                    "legacy_imported": 0,
                    "updated_seq": provisional_seq,
                    "updated_at_ms": at_ms,
                },
            )
            _insert(
                tx,
                "desk_ruling_bodies",
                {
                    "ruling_id": rid,
                    "title": norm["title"],
                    "question": norm["question"],
                    "ruling_text": norm["ruling_text"],
                    "recommend": norm["recommend"],
                    "waiting_json": norm["waiting_json"],
                    "gate1_json": norm["gate1_json"],
                    "grill_json": norm["grill_json"] or "{}",
                    "see_also_json": norm["see_also_json"],
                    "item_meta_json": norm["item_meta_json"],
                    "extra_json": norm["extra_json"],
                },
            )
            for note in norm["notes"]:
                _insert(tx, "desk_ruling_notes", {"ruling_id": rid, **note})
            for ev in norm["evidence"]:
                _insert(tx, "desk_ruling_evidence", {"ruling_id": rid, **ev})

            tx.execute(
                "UPDATE desk_run_items SET exit = 'ruled', ruling_id = ? WHERE run_id = ? AND root_message_id = ?",
                (rid, run_id, root_id),
            )
            _advance_ruling_tx(tx, rid, at_ms)
            inserted = tx.execute(BY_ID_SQL, (rid,)).fetchall()
            hydrated = self._hydrate(tx, inserted)[0]
            if recorded_sender_deleted:
                hydrated["sender_deleted"] = True
            if to_program_disposition is not None:
                hydrated["recipient_disposition"] = to_program_disposition
            return hydrated, sent_msg, True

    # ------------------------------------------------------------------ Run finish & close

    def finish_run(
        self,
        run_id: str,
        *,
        escalate: Sequence[int | str] = (),
        for_dan: Sequence[str] = (),
        card_notice_text: str | None = None,
        escalate_body: str | None = None,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, bool]:
        """Finish one Desk run atomically in `("desk", "state")`: escalations + relays, unexited check, done, cards notice."""
        esc_ids = sorted({_parse_msg_id(m) for m in escalate})
        for_dan_list = [str(x).strip() for x in for_dan if str(x).strip()]
        ts = _now_s(now)
        room = _room_over(self.store)

        with self.store.write(("desk", "state")) as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            caller_id = caller_row["id"]

            run_row = tx.execute("SELECT * FROM desk_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run_row is None:
                raise StateRefused("run_not_found", f"Desk run not found: {run_id}")
            if run_row["desk_session"] != caller_id:
                raise StateRefused(
                    "not_run_session",
                    f"caller {caller_id!r} is not desk_session {run_row['desk_session']!r} for run {run_id}",
                )

            if run_row["state"] == "finished":
                recorded_esc = [
                    int(r["root_message_id"])
                    for r in tx.execute(
                        "SELECT root_message_id FROM desk_run_items "
                        "WHERE run_id = ? AND exit = 'escalated' ORDER BY root_message_id",
                        (run_id,),
                    ).fetchall()
                ]
                recorded_for_dan = _load(run_row["for_dan_json"], [])
                if recorded_esc != esc_ids or recorded_for_dan != for_dan_list:
                    raise StateRefused(
                        "finish_payload_mismatch",
                        f"retry finish_run for {run_id} disagrees with recorded finish",
                    )
                esc_msg = (
                    _room_ok(room.message(int(run_row["escalate_message_id"]), tx=tx))["data"]
                    if run_row["escalate_message_id"] is not None
                    else None
                )
                card_msg = (
                    _room_ok(room.message(int(run_row["card_notice_message_id"]), tx=tx))["data"]
                    if run_row["card_notice_message_id"] is not None
                    else None
                )
                return dict(run_row), esc_msg, card_msg, False

            if run_row["state"] != "open":
                raise StateRefused("run_not_open", f"Desk run {run_id} is {run_row['state']!r}, not 'open'")

            # Step (1): mark escalated items and send escalation steer + desk_relays(transfer_kind='escalate').
            esc_msg: dict[str, Any] | None = None
            esc_items: list[Any] = []
            for eid in esc_ids:
                item = tx.execute(
                    "SELECT * FROM desk_run_items WHERE run_id = ? AND root_message_id = ?",
                    (run_id, eid),
                ).fetchone()
                if item is None or item["state"] != "open" or item["exit"] is not None:
                    raise StateRefused(
                        "not_open",
                        f"escalate root M-{eid} is not an open unexited item of run {run_id}",
                    )
                tx.execute(
                    "UPDATE desk_run_items SET exit = 'escalated' WHERE run_id = ? AND root_message_id = ?",
                    (run_id, eid),
                )
                esc_items.append(item)

            if esc_ids:
                if escalate_body is not None:
                    esc_text = escalate_body
                else:
                    parts = [
                        f"Desk run {run_id} escalated roots: {', '.join(f'M-{eid}' for eid in esc_ids)}"
                    ]
                    if for_dan_list:
                        parts.append(f"For Dan: {', '.join(for_dan_list)}")
                    esc_text = "\n".join(parts)
                esc_msg, _ = state_messages.send_message(
                    tx,
                    kind="steer",
                    key=f"desk-escalate:{run_id}",
                    to="role:primary",
                    delivery="steer",
                    wake="now",
                    body=esc_text,
                    sender=caller_id,
                    env=env,
                    now=ts,
                )
                for item in esc_items:
                    _insert_relay(
                        tx,
                        root_id=int(item["root_message_id"]),
                        source_id=int(item["source_message_id"]),
                        relay_msg_id=int(esc_msg["id"]),
                        from_seat="role:desk",
                        to_seat="role:primary",
                        transfer_kind="escalate",
                        relayed_by=caller_id,
                        relayed_at=ts,
                        run_id=run_id,
                    )

            # Step (2): refuse unexited_items and roll back everything (including step 1).
            unexited = tx.execute(
                "SELECT root_message_id FROM desk_run_items WHERE run_id = ? AND exit IS NULL ORDER BY root_message_id",
                (run_id,),
            ).fetchall()
            if unexited:
                roots = [int(r["root_message_id"]) for r in unexited]
                raise StateRefused(
                    "unexited_items",
                    f"Desk run {run_id} still has unexited items: {', '.join(f'M-{r}' for r in roots)}",
                    details={"roots": roots},
                )

            # Step (3): mark run finished and all items done.
            for_dan_json = _json(for_dan_list) if for_dan_list else None
            tx.execute(
                """UPDATE desk_runs
                   SET state = 'finished', finished_at = ?, escalate_message_id = ?, for_dan_json = ?
                   WHERE run_id = ?""",
                (ts, int(esc_msg["id"]) if esc_msg is not None else None, for_dan_json, run_id),
            )
            tx.execute("UPDATE desk_run_items SET state = 'done' WHERE run_id = ?", (run_id,))

            # Step (4): send desk-cards:<run_id> notice to role:primary when CARDS_OR_SHOWN_SQL matches.
            card_msg: dict[str, Any] | None = None
            if tx.execute(CARDS_OR_SHOWN_SQL, (run_id,)).fetchone() is not None:
                c_body = (
                    card_notice_text
                    if card_notice_text is not None
                    else f"Desk run {run_id} has cards or show_dan rulings for Dan."
                )
                card_msg, _ = state_messages.send_message(
                    tx,
                    kind="notice",
                    key=f"desk-cards:{run_id}",
                    to="role:primary",
                    delivery="steer",
                    wake="now",
                    body=c_body,
                    sender=caller_id,
                    env=env,
                    now=ts,
                )
                tx.execute(
                    "UPDATE desk_runs SET card_notice_message_id = ? WHERE run_id = ?",
                    (int(card_msg["id"]), run_id),
                )

            updated = dict(tx.execute("SELECT * FROM desk_runs WHERE run_id = ?", (run_id,)).fetchone())
            return updated, esc_msg, card_msg, True

    # @beacon[
    #   id=engine-desk@Desk.close_run,
    #   slice_labels=opc-desk-rulings,opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=Supersede an open Desk run in one Core-derived X22 transaction: preserve ruled items and surviving cards, release unexited items, mark the run session stopped by our act, and retain the keyed timeout notice. Desk or primary authority is attested before the domain writes.,
    # ]
    def close_run(
        self,
        run_id: str,
        *,
        reason: str,
        card_notice_text: str | None = None,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Close a run in one core-derived filler transaction, preserving ruled items/cards and releasing unexited items."""
        if not isinstance(reason, str) or not reason.strip():
            raise StateRefused("invalid_argument", "close_run requires a non-empty reason")
        eff_reason = reason.strip()
        ts = _now_s(now)

        with self.store.write(desk_close_write_modules()) as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            caller_id = caller_row["id"]
            if not (
                state_sessions.holds(tx, caller_id, "role:desk")
                or state_sessions.holds(tx, caller_id, "role:primary")
            ):
                raise StateRefused(
                    "no_authority",
                    f"caller {caller_id!r} holds neither role:desk nor role:primary for close_run",
                )

            run_row = tx.execute("SELECT * FROM desk_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run_row is None:
                raise StateRefused("run_not_found", f"Desk run not found: {run_id}")
            if run_row["state"] != "open":
                raise StateRefused("run_not_open", f"Desk run {run_id} is {run_row['state']!r}, not 'open'")

            tx.execute(
                "UPDATE desk_runs SET state = 'superseded', finished_at = ?, why = ? WHERE run_id = ?",
                (ts, eff_reason, run_id),
            )
            tx.execute(
                """UPDATE desk_run_items
                   SET state = CASE WHEN exit IS NOT NULL THEN 'done' ELSE 'released' END
                   WHERE run_id = ?""",
                (run_id,),
            )

            done_count = int(
                tx.execute(
                    "SELECT COUNT(*) FROM desk_run_items WHERE run_id = ? AND state = 'done'",
                    (run_id,),
                ).fetchone()[0]
            )
            released_roots = [
                int(r["root_message_id"])
                for r in tx.execute(
                    "SELECT root_message_id FROM desk_run_items WHERE run_id = ? AND state = 'released' "
                    "ORDER BY root_message_id",
                    (run_id,),
                ).fetchall()
            ]

            # Surviving cards notice (T37-4).
            card_msg: dict[str, Any] | None = None
            if tx.execute(CARDS_OR_SHOWN_SQL, (run_id,)).fetchone() is not None:
                c_body = (
                    card_notice_text
                    if card_notice_text is not None
                    else f"Desk run {run_id} (closed: {eff_reason}) has surviving cards or show_dan rulings for Dan."
                )
                card_msg, _ = state_messages.send_message(
                    tx,
                    kind="notice",
                    key=f"desk-cards:{run_id}",
                    to="role:primary",
                    delivery="steer",
                    wake="now",
                    body=c_body,
                    sender=caller_id,
                    env=env,
                    now=ts,
                )
                tx.execute(
                    "UPDATE desk_runs SET card_notice_message_id = ? WHERE run_id = ?",
                    (int(card_msg["id"]), run_id),
                )

            # Stop the run's session through the Core act writer in this transaction.
            if run_row["desk_session"]:
                state_sessions.mark_stopped(
                    tx,
                    session=run_row["desk_session"],
                    cause="act",
                    by=caller_id,
                    expect_seat=None,
                    env=env,
                    now=ts,
                )

            # Timeout disposition notice to role:primary.
            timeout_msg: dict[str, Any] | None = None
            if eff_reason == "timed_out":
                rel_str = ", ".join(f"M-{r}" for r in released_roots) if released_roots else "none"
                t_body = (
                    f"Desk run {run_id} (session {run_row['desk_session']}) timed_out: "
                    f"{done_count} done, released roots: {rel_str}"
                )
                timeout_msg, _ = state_messages.send_message(
                    tx,
                    kind="notice",
                    key=f"desk-run-timeout:{run_id}",
                    to="role:primary",
                    delivery="steer",
                    wake="now",
                    body=t_body,
                    sender=caller_id,
                    env=env,
                    now=ts,
                )

            updated = dict(tx.execute("SELECT * FROM desk_runs WHERE run_id = ?", (run_id,)).fetchone())
            return {
                "run": updated,
                "done_count": done_count,
                "released_roots": released_roots,
                "card_notice": card_msg,
                "timeout_notice": timeout_msg,
            }

    # ------------------------------------------------------------------ Fate recording ([ap:CRWY2E])

    def record_fate(
        self,
        ruling_id: str,
        command: str,
        *,
        note: str | None = None,
        by_turn: str | None = None,
        caller: str | None = None,
        actor_kind: str | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Record an attested ruling fate in one `("desk", "state")` tx; `close`/`confirm` never touch messages."""
        if command not in FATE_STATES:
            raise StateRefused(
                "invalid_argument",
                f"fate command must be one of {sorted(FATE_STATES)}, got {command!r}",
            )
        new_state = FATE_STATES[command]
        ts = _now_s(now)
        at_ms = _now_ms(now=ts)
        room = _room_over(self.store)

        with self.store.write(("desk", "state")) as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            caller_id = caller_row["id"]

            row = tx.execute("SELECT * FROM desk_rulings WHERE ruling_id = ?", (ruling_id,)).fetchone()
            if row is None:
                raise StateRefused("not_found", f"ruling not found: {ruling_id}")
            run_row = tx.execute("SELECT * FROM desk_runs WHERE run_id = ?", (row["run_id"],)).fetchone()

            if state_sessions.holds(tx, caller_id, "role:primary"):
                if actor_kind is not None and actor_kind not in ("manager", "dan"):
                    raise StateRefused("no_authority", f"role:primary cannot record fate as actor_kind={actor_kind!r}")
                eff_actor = actor_kind or "manager"
            elif state_sessions.holds(tx, caller_id, "role:desk") or (
                run_row is not None
                and run_row["state"] == "open"
                and run_row["desk_session"] == caller_id
            ):
                if actor_kind is not None and actor_kind != "desk":
                    raise StateRefused("no_authority", f"Desk caller cannot record fate as actor_kind={actor_kind!r}")
                eff_actor = "desk"
            else:
                raise StateRefused(
                    "no_authority",
                    f"caller {caller_id!r} holds neither role:primary, role:desk, nor open run session for {ruling_id}",
                )

            # Hierarchy check.
            if eff_actor == "desk" and row["authority_actor"] in ("manager", "dan", "legacy_fate"):
                raise StateRefused(
                    "no_authority",
                    f"Desk cannot override {row['authority_actor']!r} authority on {ruling_id}",
                )
            if eff_actor == "manager" and row["authority_actor"] == "dan":
                raise StateRefused(
                    "no_authority",
                    f"Manager cannot override Dan authority on {ruling_id}",
                )

            # Exact-repeat idempotence.
            latest_fate = tx.execute(
                "SELECT * FROM desk_ruling_fates WHERE ruling_id = ? ORDER BY fate_seq DESC LIMIT 1",
                (ruling_id,),
            ).fetchone()
            if (
                latest_fate is not None
                and row["state"] == new_state
                and latest_fate["command"] == command
                and latest_fate["actor_kind"] == eff_actor
                and latest_fate["note"] == note
                and latest_fate["by_turn"] == by_turn
            ):
                return self._hydrate(tx, [row])[0]

            fate_seq = int(
                tx.execute(
                    "SELECT COALESCE(MAX(fate_seq), 0) + 1 FROM desk_ruling_fates WHERE ruling_id = ?",
                    (ruling_id,),
                ).fetchone()[0]
            )
            new_rev = int(row["authority_rev"]) + 1
            _insert(
                tx,
                "desk_ruling_fates",
                {
                    "ruling_id": ruling_id,
                    "fate_seq": fate_seq,
                    "command": command,
                    "new_state": new_state,
                    "actor_kind": eff_actor,
                    "actor_ref": caller_id,
                    "by_turn": by_turn,
                    "note": note,
                    "at_ms": at_ms,
                },
            )
            tx.execute(
                "UPDATE desk_rulings SET state = ?, authority_rev = ?, authority_actor = ? WHERE ruling_id = ?",
                (new_state, new_rev, eff_actor, ruling_id),
            )

            # [ap:CRWY2E]: close/confirm NEVER withdraw or supersede ruling_message_id / answer_message_id.
            # overrule/wipe carrying ruling_message_id send a superseding notice via core messages.send_message (§5.7).
            if command in ("overrule", "wipe") and row["ruling_message_id"] is not None:
                prior_mid = int(row["ruling_message_id"])
                prior_msg = _room_ok(room.message(prior_mid, tx=tx))["data"]
                fate_body = f"Ruling {ruling_id} {new_state} by {eff_actor}" + (f": {note}" if note else "")
                state_messages.send_message(
                    tx,
                    kind="notice",
                    key=f"desk:fate:{ruling_id}:{new_rev}",
                    to=prior_msg["to"],
                    delivery="steer",
                    supersedes=prior_mid,
                    body=fate_body,
                    sender=caller_id,
                    env=env,
                    now=ts,
                )

            _advance_ruling_tx(tx, ruling_id, at_ms)
            updated = tx.execute(BY_ID_SQL, (ruling_id,)).fetchall()
            return self._hydrate(tx, updated)[0]

    # ------------------------------------------------------------------ Cross-seat relays

    def relay_from_primary(
        self,
        items: Sequence[int | str],
        *,
        key: str,
        revises: str | None = None,
        body: str | None = None,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Primary-to-Desk relay / revision transfer in one `("desk", "state")` tx (Design §5.4.3)."""
        if not isinstance(key, str) or not key.strip():
            raise StateRefused("invalid_argument", "relay key must be non-empty")
        if not items:
            raise StateRefused("invalid_argument", "relay items must be non-empty")
        norm_key = key.strip()
        full_key = f"primary-relay:role:desk:{norm_key}"
        eff_revises = revises.strip().upper() if isinstance(revises, str) and revises.strip() else None
        ts = _now_s(now)
        room = _room_over(self.store)

        with self.store.write(("desk", "state")) as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            caller_id = caller_row["id"]
            if not state_sessions.holds(tx, caller_id, "role:primary"):
                raise StateRefused("not_primary_holder", f"caller {caller_id!r} does not hold role:primary")

            # Resolve inputs -> (root_id, source_id) pairs.
            expanded_by_root: dict[int, int] = {}
            pairs: list[tuple[int, int]] = []
            for raw_mid in items:
                mid = _parse_msg_id(raw_mid)
                _room_ok(room.message(mid, tx=tx))
                m_root = state_messages.root_of(tx, mid)
                if _is_ring_root(tx, m_root):
                    raise StateRefused(
                        "ring_not_relayable",
                        f"message M-{mid} (root M-{m_root['id']}) is ring-rooted and cannot be relayed",
                    )
                src_id = int(m_root["id"])
                relays = (
                    _exhaust_relays_for_message(room, src_id, tx=tx)
                    if m_root["to"] == "role:primary"
                    else []
                )
                sub_pairs = (
                    [(int(rel["root_message_id"]), src_id) for rel in relays]
                    if relays
                    else [(src_id, src_id)]
                )
                for root_id, source_id in sub_pairs:
                    prev = expanded_by_root.get(root_id)
                    if prev is not None:
                        if prev != source_id:
                            raise StateRefused(
                                "duplicate_root",
                                f"root M-{root_id} resolved from multiple sources M-{prev} and M-{source_id}",
                            )
                        continue
                    expanded_by_root[root_id] = source_id
                    pairs.append((root_id, source_id))

            if eff_revises is not None and len(pairs) != 1:
                raise StateRefused(
                    "revises_requires_single_root",
                    f"--revises {eff_revises} requires exactly one unique root, got {len(pairs)}",
                )

            eff_body = (
                body
                if body is not None
                else f"Primary relay to role:desk: {', '.join(f'M-{r}' for r, _ in pairs)}"
                + (f" (revises {eff_revises})" if eff_revises else "")
            )
            sorted_pairs = sorted(pairs)
            req_kind = "primary_revision" if eff_revises is not None else "primary_relay"

            # Key-first idempotence check BEFORE custody mutations.
            existing_res = room.message_by_key(full_key, tx=tx)
            if existing_res["ok"]:
                existing_msg = existing_res["data"]
                ex_relays = _exhaust_relays_for_message(room, int(existing_msg["id"]), tx=tx)
                ex_pairs = sorted((int(r["root_message_id"]), int(r["source_message_id"])) for r in ex_relays)
                expected_kind_set = {r["transfer_kind"] for r in ex_relays}
                if (
                    existing_msg["to"] != "role:desk"
                    or existing_msg["body"] != eff_body
                    or ex_pairs != sorted_pairs
                    or expected_kind_set != {req_kind}
                ):
                    raise StateRefused(
                        "relay_key_mismatch",
                        f"key {full_key!r} already committed with different targets, transfer_kind, or body",
                    )
                return {
                    "relay_message_id": int(existing_msg["id"]),
                    "roots": [r for r, _ in pairs],
                    "created": False,
                }
            if existing_res.get("code") != "not_found":
                raise StateRefused(str(existing_res["code"]), str(existing_res["message"]))

            # Validate ownership, open claims, and current custody per root.
            prior_ruling = None
            if eff_revises is not None:
                prior_ruling = tx.execute(
                    "SELECT * FROM desk_rulings WHERE ruling_id = ?",
                    (eff_revises,),
                ).fetchone()
                if prior_ruling is None:
                    raise StateRefused("revises_not_found", f"prior ruling {eff_revises} not found")

            validated: list[tuple[int, int, str, str]] = []
            for root_id, source_id in pairs:
                root = _room_ok(room.message(root_id, tx=tx))["data"]
                open_item = _room_ok(room.desk_open_item_for_root(root_id, tx=tx))["data"]
                if open_item is not None:
                    raise StateRefused(
                        "item_claimed",
                        f"root M-{root_id} is currently open in Desk run {open_item['run_id']}",
                        details={"root_message_id": root_id, "run_id": open_item["run_id"]},
                    )
                latest = _room_ok(room.desk_relay_for_root(root_id, tx=tx))["data"]
                custodian = root["to"] if latest is None else latest["to_seat"]

                if custodian == "role:primary":
                    if latest is None and not (root["to"] == "role:primary" and root["state"] == "passed"):
                        raise StateRefused(
                            "not_relayable_by_primary",
                            f"root M-{root_id} at role:primary has state={root['state']!r}, expected 'passed'",
                        )
                    if prior_ruling is not None and prior_ruling["root_message_id"] != root_id:
                        raise StateRefused(
                            "revises_root_mismatch",
                            f"prior ruling {eff_revises} is for M-{prior_ruling['root_message_id']}, not M-{root_id}",
                        )
                    validated.append((root_id, source_id, "role:primary", req_kind))
                elif custodian == "role:desk" and prior_ruling is not None:
                    if prior_ruling["root_message_id"] != root_id:
                        raise StateRefused(
                            "revises_root_mismatch",
                            f"prior ruling {eff_revises} is for M-{prior_ruling['root_message_id']}, not M-{root_id}",
                        )
                    prior_run = _room_ok(room.desk_run(prior_ruling["run_id"], tx=tx))["data"]
                    if prior_run is None or prior_run["state"] == "open":
                        raise StateRefused(
                            "not_relayable_by_primary",
                            f"prior ruling {eff_revises} run {prior_ruling['run_id']} is still open",
                        )
                    validated.append((root_id, source_id, "role:desk", "primary_revision"))
                else:
                    raise StateRefused(
                        "not_relayable_by_primary",
                        f"root M-{root_id} has custodian {custodian!r} and cannot be relayed by role:primary",
                    )

            relay_msg, _ = state_messages.send_message(
                tx,
                kind="steer",
                key=full_key,
                to="role:desk",
                wake=None,
                body=eff_body,
                sender=caller_id,
                env=env,
                now=ts,
            )
            relay_mid = int(relay_msg["id"])
            for root_id, source_id, from_seat, transfer_kind in validated:
                _insert_relay(
                    tx,
                    root_id=root_id,
                    source_id=source_id,
                    relay_msg_id=relay_mid,
                    from_seat=from_seat,
                    to_seat="role:desk",
                    transfer_kind=transfer_kind,
                    relayed_by=caller_id,
                    relayed_at=ts,
                    run_id=None,
                )
            return {
                "relay_message_id": relay_mid,
                "roots": [r for r, _, _, _ in validated],
                "created": True,
            }

    # @beacon[
    #   id=engine.desk.store@Desk.record_inbox_relay,
    #   slice_labels=opc-desk-delivery,opc-mail,opc-away,
    #   kind=ast,
    #   comment=Relay Inbox roots and preserve X18 custody in one desk/state transaction. Explicit emergencies precheck emergency_key with the actual Inbox holder and use the shared send_message mint with wake now; ring roots remain refused.,
    # ]
    def record_inbox_relay(
        self,
        to_seat: str,
        items: Sequence[int | str],
        *,
        key: str,
        body: str | None = None,
        emergency: bool = False,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Inbox-to-Desk/Primary relay in one `("desk", "state")` tx (Design §5.4.3)."""
        if to_seat not in ("role:desk", "role:primary"):
            raise StateRefused(
                "invalid_argument",
                f"inbox relay target must be 'role:desk' or 'role:primary', got {to_seat!r}",
            )
        if not isinstance(key, str) or not key.strip():
            raise StateRefused("invalid_argument", "relay key must be non-empty")
        if not items:
            raise StateRefused("invalid_argument", "relay items must be non-empty")
        full_key = f"inbox-relay:{to_seat}:{key.strip()}"
        ts = _now_s(now)
        room = _room_over(self.store)

        with self.store.write(("desk", "state")) as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            caller_id = caller_row["id"]
            if not state_sessions.holds(tx, caller_id, "role:inbox"):
                raise StateRefused("not_inbox_holder", f"caller {caller_id!r} does not hold role:inbox")

            resolved: list[tuple[int, int]] = []
            seen_roots: dict[int, int] = {}
            for raw_mid in items:
                mid = _parse_msg_id(raw_mid)
                m_row = _room_ok(room.message(mid, tx=tx))["data"]
                if m_row["to"] != "role:inbox" or m_row["state"] != "passed" or m_row["passed_to"] != caller_id:
                    raise StateRefused(
                        "invalid_relay_item",
                        f"message M-{mid} must be passed to role:inbox holder {caller_id!r}",
                    )
                root = state_messages.root_of(tx, mid)
                if _is_ring_root(tx, root):
                    raise StateRefused(
                        "ring_not_relayable",
                        f"message M-{mid} (root M-{root['id']}) is ring-rooted and cannot be relayed",
                    )
                rid = int(root["id"])
                if rid in seen_roots:
                    if seen_roots[rid] != mid:
                        raise StateRefused("duplicate_root", f"root M-{rid} listed twice with different sources")
                    continue
                seen_roots[rid] = mid
                resolved.append((rid, mid))

            eff_body = (
                body
                if body is not None
                else f"Inbox relay to {to_seat}: {', '.join(f'M-{r}' for r, _ in resolved)}"
            )

            # Key-first idempotence check.
            lookup_key = state_messages.emergency_key(caller_id, full_key) if emergency else full_key
            existing_res = room.message_by_key(lookup_key, tx=tx)
            if existing_res["ok"]:
                existing_msg = existing_res["data"]
                ex_relays = _exhaust_relays_for_message(room, int(existing_msg["id"]), tx=tx)
                ex_pairs = sorted((int(r["root_message_id"]), int(r["source_message_id"])) for r in ex_relays)
                if (
                    existing_msg["to"] != to_seat
                    or existing_msg["body"] != eff_body
                    or ex_pairs != sorted(resolved)
                ):
                    raise StateRefused(
                        "relay_key_mismatch",
                        f"key {full_key!r} already committed with different targets or body",
                    )
                return {
                    "relay_message_id": int(existing_msg["id"]),
                    "roots": [r for r, _ in resolved],
                    "created": False,
                }
            if existing_res.get("code") != "not_found":
                raise StateRefused(str(existing_res["code"]), str(existing_res["message"]))

            for root_id, _src_id in resolved:
                active_ans = _room_data_or_none(room.active_answer_for(root_id, tx=tx))
                if active_ans is not None:
                    raise StateRefused(
                        "already_answered",
                        f"root M-{root_id} already answered by M-{active_ans['id']}",
                        details={"active_answer_id": int(active_ans["id"])},
                    )
                existing_rel = _room_ok(room.desk_relay_for_root(root_id, tx=tx))["data"]
                if existing_rel is not None:
                    raise StateRefused(
                        "already_relayed",
                        f"root M-{root_id} already relayed by M-{existing_rel['relay_message_id']}",
                        details={"relay_message_id": int(existing_rel["relay_message_id"])},
                    )

            relay_msg, _ = state_messages.send_message(
                tx,
                kind="steer",
                key=full_key,
                to=to_seat,
                wake="now" if emergency else None,
                emergency=emergency,
                body=eff_body,
                sender=caller_id,
                env=env,
                now=ts,
            )
            relay_mid = int(relay_msg["id"])
            for root_id, src_id in resolved:
                _insert_relay(
                    tx,
                    root_id=root_id,
                    source_id=src_id,
                    relay_msg_id=relay_mid,
                    from_seat="role:inbox",
                    to_seat=to_seat,
                    transfer_kind="inbox_relay",
                    relayed_by=caller_id,
                    relayed_at=ts,
                    run_id=None,
                )
            return {
                "relay_message_id": relay_mid,
                "roots": [r for r, _ in resolved],
                "created": True,
            }

    # ------------------------------------------------------------------ Report AP & Dispatcher cover bound

    def record_report_ap(
        self,
        ruling_id: str,
        report_ap: str,
        *,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        """Sole writer of `desk_rulings.report_ap`; never touches `pre_c7_report`, advances `ruling_seq`."""
        try:
            parsed = parse_ap_handle(report_ap)
        except Exception as err:
            raise StateRefused("invalid_argument", f"invalid report_ap handle {report_ap!r}: {err}") from None
        if parsed.kind != "ap":
            raise StateRefused(
                "invalid_argument",
                f"report_ap must be an Anchor Point handle, got {report_ap!r} ({parsed.kind})",
            )
        norm_ap = parsed.canonical
        at_ms = _now_ms(now_ms)
        with self.store.write("desk") as tx:
            row = tx.execute("SELECT * FROM desk_rulings WHERE ruling_id = ?", (ruling_id,)).fetchone()
            if row is None:
                raise StateRefused("not_found", f"ruling not found: {ruling_id}")
            if row["report_ap"] is not None:
                if row["report_ap"] == norm_ap:
                    return self._hydrate(tx, [row])[0]
                raise StateRefused(
                    "report_ap_already_set",
                    f"ruling {ruling_id} already has report_ap {row['report_ap']!r}",
                )
            tx.execute(
                "UPDATE desk_rulings SET report_ap = ? WHERE ruling_id = ?",
                (norm_ap, ruling_id),
            )
            _advance_ruling_tx(tx, ruling_id, at_ms)
            updated = tx.execute(BY_ID_SQL, (ruling_id,)).fetchall()
            return self._hydrate(tx, updated)[0]

    def dispatcher_cover_bound(self, desk_session: str, *, tx: Any = None) -> int:
        """Newest passed_seq below which every non-ring-rooted role:desk message has all expanded items done (R37b-5)."""
        room = _room_over(self.store)

        def _compute(reader: Any) -> int:
            rows = _query_rows(
                reader,
                "SELECT * FROM messages WHERE passed_to = ? AND state = 'passed' "
                "AND passed_seq IS NOT NULL ORDER BY passed_seq ASC",
                (desk_session,),
            )
            bound = 0
            for row in rows:
                root = _root_row_via_room(room, int(row["id"]), reader=reader)
                if root["kind"] == "ring":
                    bound = int(row["passed_seq"])
                    continue
                source_id = int(root["id"])
                relays = _exhaust_relays_for_message(room, source_id, tx=reader)
                pairs = (
                    [(int(rel["root_message_id"]), source_id) for rel in relays]
                    if relays
                    else [(source_id, source_id)]
                )
                all_done = True
                for root_id, src_id in pairs:
                    done_rows = _query_rows(
                        reader,
                        "SELECT 1 FROM desk_run_items INDEXED BY desk_run_items_root_source "
                        "WHERE root_message_id = ? AND source_message_id = ? AND state = 'done' LIMIT 1",
                        (root_id, src_id),
                    )
                    if not done_rows:
                        all_done = False
                        break
                if not all_done:
                    break
                bound = int(row["passed_seq"])
            return bound

        if tx is not None:
            return _compute(tx)
        with self.store.read_snapshot() as snap:
            return _compute(snap)
