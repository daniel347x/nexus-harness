"""Desk's normalized ruling authority and indexed snapshot reads, live on the Desk's command paths since D-4.

Desk tables are written directly as module desk; dk and msg rows only through the injected Docket and Mail
seams inside the same declared transaction. A delivering ruling or a card notice commits its desk rows and its one
Mail outbox message together, and ``mirror_mail`` projects the settlement back onto ``desk_rulings``: no delivery
seam runs after that commit. Offer acceptance crosses the Seats ownership seam before, never inside,
a desk transaction. The sequence witness has no pruning here: import Phase 2 may rebuild it before
phase4_moving; thereafter it is append-only, including after the exact (1, live) protocol flip.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import time
from typing import Any, Callable, Mapping, Sequence

from ..store import Store, StoreError
from .schema import DESK_SCHEMA, PROTOCOL_VERSION, ensure

DAY_MS = 86_400_000
MAX_AUTO_RETRIES = 3
BACKOFF = (60_000, 300_000, 900_000)
RANKS = {"desk": 10, "manager": 20, "dan": 30, "legacy_fate": 20}
FATE_STATES = {"close": "answered", "confirm": "confirmed", "overrule": "overruled", "wipe": "wiped"}
TERMINAL_CHANGES = ("delivered", "logged", "failed", "uncertain", "superseded", "resolved_legacy")

# Shared verbatim partition for Range 2's claim and pre-dispatch CAS. Do not generalize the three kinds.
VALIDITY_SQL = """(
 (desk_deliveries.kind = 'ruling_to_program' AND EXISTS (
   SELECT 1 FROM desk_rulings r WHERE r.ruling_id = desk_deliveries.ruling_id
   AND r.state IN ('active','confirmed')))
 OR (desk_deliveries.kind = 'ruling_to_manager' AND EXISTS (
   SELECT 1 FROM desk_rulings r WHERE r.ruling_id = desk_deliveries.ruling_id AND r.state = 'active'))
 OR (desk_deliveries.kind = 'card_notice' AND desk_deliveries.ruling_id IS NULL
   AND EXISTS (SELECT 1 FROM desk_runs run WHERE run.run_id = desk_deliveries.run_id AND run.state = 'finished')
   AND EXISTS (SELECT 1 FROM desk_rulings r WHERE r.run_id = desk_deliveries.run_id AND (
     (r.outcome = 'to-dan' AND r.state = 'active')
     OR (r.show_dan = 1 AND r.outcome NOT IN ('to-dan','to-manager') AND r.state IN ('active','confirmed')))))
)"""
CARDS_OR_SHOWN_SQL = """SELECT 1 FROM desk_rulings WHERE run_id = ? AND (
    (outcome = 'to-dan' AND state = 'active') OR
    (show_dan = 1 AND outcome NOT IN ('to-dan','to-manager') AND state IN ('active','confirmed'))) LIMIT 1"""
PARENT_SQL = "SELECT r.* FROM desk_rulings r"
OPEN_CARDS_SQL = (PARENT_SQL + " INDEXED BY desk_rulings_open_cards"
                  " WHERE r.outcome IN ('to-dan','to-manager') AND r.state = 'active'"
                  " ORDER BY r.written_at_ms, r.ruling_id")
SETTLED_SQL = (PARENT_SQL + " INDEXED BY desk_rulings_settled"
               " WHERE r.outcome IN ('settled','going-ahead','decided') AND r.state != 'wiped'"
               " AND r.written_at_ms >= ? ORDER BY r.written_at_ms DESC, r.ruling_id DESC")
BY_ID_SQL = PARENT_SQL + " WHERE r.ruling_id = ?"
RUN_SQL = PARENT_SQL + " INDEXED BY desk_rulings_run WHERE r.run_id = ? ORDER BY r.item_ref"
CHANGES_SQL = PARENT_SQL + " WHERE r.updated_seq > ? ORDER BY r.updated_seq LIMIT ?"
ELIGIBLE_SQL = (PARENT_SQL + " INDEXED BY desk_rulings_updated_at WHERE r.updated_at_ms >= ?"
                " AND (r.updated_at_ms, r.ruling_id) > (?,?) ORDER BY r.updated_at_ms, r.ruling_id LIMIT ?")


class OfferWithdrawn(StoreError):
    """The run has no durable proof that its offered items still belong to the Desk."""


class DeliveryFenced(Exception):
    """The pre-dispatch attempt or per-kind validity CAS no longer owns this delivery."""


class CutoverNotLive(RuntimeError):
    """The exact Desk protocol is not live; CLI callers map this to TEMPFAIL (75)."""


class CutoverBlocked(RuntimeError):
    """The offline importer cannot proceed under its named cutover preconditions."""


def _now(now_ms=None) -> int:
    return int(time.time() * 1000) if now_ms is None else int(now_ms)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load(text, default=None):
    return json.loads(text) if text is not None else default


def _iso(ms):
    return (datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            if ms is not None else None)


def _ms(value):
    if value is None or isinstance(value, (int, float)):
        return int(value) if value is not None else None
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


_AP_RE = re.compile(r"^\[ap:[A-Z0-9]{4,}\]$")


def _program_of(*values) -> str | None:
    """The first bracketed [ap:CORE] program handle among the candidates, else None."""
    for value in values:
        text = str(value or "").strip()
        if _AP_RE.fullmatch(text):
            return text
    return None


def _canonical_asker(item) -> str:
    """One decision's asker from a batch item's reply address, a bare AP or session id, else its program or the Manager."""
    from ..msg.vocab import InvalidRecipient, parse_recipient
    for candidate in (item.get("reply_address"), item.get("reply")):
        text = str(candidate or "").strip()
        if not text:
            continue
        if _AP_RE.fullmatch(text):
            text = "program:" + text
        elif text.startswith(("cc-", "agy-", "ses_")):
            text = "session:" + text
        try:
            return parse_recipient(text)
        except InvalidRecipient:
            continue
    program = _program_of(item.get("program"), item.get("program_ap"))
    return "program:" + program if program else "manager"


def _canonical_recipient(address) -> str:
    """A Desk delivery target as a canonical Mail recipient (a bare AP handle names its program)."""
    from ..msg.vocab import parse_recipient
    text = str(address or "").strip()
    if _AP_RE.fullmatch(text):
        text = "program:" + text
    return parse_recipient(text)


def _delivery_text(delivery: dict, ruling_id: str) -> str:
    """The raw ruling body a delivery carries, composed with the allocated ruling id."""
    builder = delivery.get("message_builder")
    if callable(builder):
        return builder(ruling_id)
    text = delivery.get("message_text")
    if callable(text):
        return text(ruling_id)
    if not isinstance(text, str):
        raise ValueError("a delivery needs message_builder or message_text")
    return text


def _insert(tx, table: str, row: dict):
    keys = list(row)
    return tx.execute(f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
                      tuple(row[k] for k in keys))


def canonical_l5_payload_sha256(row, latest_fate=None) -> str:
    """Hash only the cleared L5 source fields, with deterministic UTF-8 JSON and the latest durable fate."""
    row = dict(row)
    payload = {k: row.get(k) for k in (
        "ruling_id", "outcome", "state", "authority_rev", "authority_actor", "delivery_state",
        "report_id", "report_folder", "report_error", "updated_at_ms")}
    payload["latest_fate"] = latest_fate
    return hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()


def seq_chain_hash(prev_chain_hash: str, seq: int, ruling_id: str, payload_sha256: str,
                   *, nonce: str | None = None) -> str:
    """The 128-bit random nonce distinguishes divergent restores even with identical visible source fields."""
    nonce = secrets.token_hex(16) if nonce is None else nonce
    return hashlib.sha256(f"{prev_chain_hash}|{seq}|{ruling_id}|{nonce}|{payload_sha256}".encode("utf-8")).hexdigest()


def process_alive(pid, start_ticks) -> bool:
    """Reuse the writer's PID plus Linux start-tick witness, including stopped processes."""
    from oc_export_git import proc_alive
    return proc_alive(int(pid or 0), str(start_ticks or ""))


def standing_call(store, verb, payload, at):
    """Use the standing queue owner locally; raising an item does not perform transport or wake a model."""
    from ..seats import watch
    if verb == "raise":
        for item in payload:
            watch.raise_item(store, item, source="census")
    else:
        for key in payload:
            reason = key.split(":", 2)[1].replace("-", "_")
            watch.clear_item(store, [key, 1, reason], at=at / 1000)
    return True


def delivery_alert(store, key, reason, detail, at, standing_fn=None, *, clear=False):
    """One durable cause per key. Alert bookkeeping never advances a ruling's source witness."""
    marker = "alert:" + key
    with store.read_snapshot() as snap:
        previous = snap.read("SELECT value FROM desk_counters WHERE key=?", (marker,))
    if not clear and previous and previous[0][0]:
        return
    verb = "clear" if clear else "raise"
    payload = [key] if clear else [{"key": [key, 1, reason], "reason": reason, "raised_at": at / 1000,
                                    "detail": detail}]
    sent = (standing_fn(verb, payload) if standing_fn is not None else standing_call(store, verb, payload, at))
    if sent is not False:
        with store.write("desk") as tx:
            tx.execute("INSERT INTO desk_counters VALUES (?,?,NULL,?) ON CONFLICT(key) DO UPDATE"
                       " SET value=excluded.value, updated_at_ms=excluded.updated_at_ms",
                       (marker, 0 if clear else 1, at))


# @beacon[
#   id=engine-desk@message_key,
#   slice_labels=opc-desk-delivery,opc-desk-rulings,opc-engine,
#   kind=ast,
#   comment=The one mailbox key for a Desk delivery key: exactly one 'desk:' prefix whatever the caller passes, so a ruling, a card notice and a wake each keep one idempotent Mail row.,
# ]
def message_key(delivery_key: str) -> str:
    """The Mail key for a Desk delivery key; never doubles the prefix."""
    text = str(delivery_key)
    return text if text.startswith("desk:") else f"desk:{text}"


# @beacon[
#   id=engine-desk@delivery_valid,
#   slice_labels=opc-desk-delivery,opc-desk-rulings,opc-engine,
#   kind=ast,
#   comment=The closed three-kind Desk identity partition, read inside a caller's transaction: a run:<id> needs a finished run and a card or shown ruling still live; a DR-… needs an active Manager pass-up, or an active-or-confirmed settled, going-ahead, decided or returned ruling; every other string, and every missing row, is False.,
# ]
def delivery_valid(tx, about: str) -> bool:
    """Whether a Desk ``about`` identity still admits delivery, in exactly three kinds."""
    if isinstance(about, str) and about.startswith("run:"):
        run_id = about[4:]
        if not tx.execute("SELECT 1 FROM desk_runs WHERE run_id=? AND state='finished'", (run_id,)).fetchone():
            return False
        return tx.execute(CARDS_OR_SHOWN_SQL, (run_id,)).fetchone() is not None
    if isinstance(about, str) and about.startswith("DR-"):
        row = tx.execute("SELECT outcome, state FROM desk_rulings WHERE ruling_id=?", (about,)).fetchone()
        if row is None:
            return False
        if row["outcome"] == "to-manager":
            return row["state"] == "active"
        if row["outcome"] in ("settled", "going-ahead", "decided", "returned"):
            return row["state"] in ("active", "confirmed")
    return False


# @beacon[
#   id=engine-desk@project_delivery_state,
#   slice_labels=opc-desk-delivery,opc-desk-rulings,opc-engine,
#   kind=ast,
#   comment=The one Mail-to-Desk projection: pending; a claim marked or not by the worker's write mark; delivered as logged, queued or delivered by positive consumption only; uncertain; a withdrawal as superseded; the Mail states held and returned; and the row's own state for anything else.,
# ]
def project_delivery_state(message: Mapping[str, Any], attempt: Mapping[str, Any] | None = None) -> str:
    """Project one Mail row (and its attempt) onto the Desk's delivery_state vocabulary."""
    state = message.get("state")
    if state == "pending":
        return "pending"
    if state in ("delivering", "sending"):
        return "dispatched" if (attempt and attempt.get("write_started_at") is not None) else "claimed"
    if state == "delivered":
        if message.get("why") == "log_only":
            return "logged"
        if message.get("consumed_state") == "consumed":
            return "delivered"
        return "queued"
    if state == "uncertain":
        return "uncertain"
    if state == "withdrawn":
        return "superseded"
    if state == "held":
        return "held"
    if state == "returned":
        return "returned"
    return str(state or "pending")


def _counter_tx(tx, key: str, at: int) -> int:
    tx.execute("INSERT INTO desk_counters VALUES (?,1,NULL,?) ON CONFLICT(key) DO UPDATE"
               " SET value=value+1, updated_at_ms=excluded.updated_at_ms", (key, at))
    return tx.execute("SELECT value FROM desk_counters WHERE key=?", (key,)).fetchone()[0]


def _advance_ruling_tx(tx, ruling_id: str, at: int) -> None:
    """Source mutation and its witness commit together. No UPDATE or DELETE of earlier witnesses."""
    seq = _counter_tx(tx, "ruling_seq", at)
    tx.execute("UPDATE desk_rulings SET updated_seq=?, updated_at_ms=MAX(updated_at_ms,?) WHERE ruling_id=?",
               (seq, at, ruling_id))
    row = tx.execute("SELECT * FROM desk_rulings WHERE ruling_id=?", (ruling_id,)).fetchone()
    fate = tx.execute("SELECT * FROM desk_ruling_fates WHERE ruling_id=? ORDER BY fate_seq DESC LIMIT 1",
                      (ruling_id,)).fetchone()
    prev = tx.execute("SELECT text_value FROM desk_counters WHERE key='ruling_chain_hash'").fetchone()[0]
    chain = seq_chain_hash(prev, seq, ruling_id, canonical_l5_payload_sha256(row, tuple(fate) if fate else None))
    tx.execute("INSERT INTO desk_seq_log VALUES (?,?)", (seq, chain))
    tx.execute("UPDATE desk_counters SET text_value=?, updated_at_ms=? WHERE key='ruling_chain_hash'", (chain, at))
    tx.execute("UPDATE desk_counters SET text_value=? WHERE key='ruling_seq'", (chain,))


# @beacon[
#   id=engine-desk@mirror_mail,
#   slice_labels=opc-desk-delivery,opc-desk-rulings,opc-engine,
#   kind=ast,
#   comment=The Desk's half of one Mail settlement, run inside Mail's own (msg, desk) transaction: a ruling row takes the projected Mail state, its witness advances in milliseconds converted from the settlement's seconds (settled_at, else delivered_at, else updated_at), and a card notice or any non-Desk message is a clean no-op.,
# ]
def mirror_mail(tx, message: Mapping[str, Any], attempt: Mapping[str, Any] | None = None) -> None:
    """Mirror one settled ruling message onto desk_rulings inside the settlement's own transaction."""
    about = message.get("about")
    if not (isinstance(about, str) and about.startswith("DR-")):
        return
    if tx.execute("SELECT 1 FROM desk_rulings WHERE ruling_id=?", (about,)).fetchone() is None:
        return
    projected = project_delivery_state(message, attempt)
    stamp = (message.get("settled_at") or message.get("delivered_at") or message.get("updated_at")
             or time.time())
    at_ms = round(float(stamp) * 1000)
    tx.execute("UPDATE desk_rulings SET delivery_state=? WHERE ruling_id=?", (projected, about))
    _advance_ruling_tx(tx, about, at_ms)


def _delivery_text(delivery: Mapping[str, Any], ruling_id: str) -> str:
    """Compose one Desk message, letting a builder see the allocated ruling id."""
    builder = delivery.get("message_builder")
    if callable(builder):
        return builder(ruling_id)
    text = delivery.get("message_text")
    return text(ruling_id) if callable(text) else text


# @beacon[
#   id=engine-desk@ruling_to_dict,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,
#   kind=ast,
#   comment=Projects normalized hot and cold rows into the legacy Desk history ruling shape: item and written identity; notes and evidence; current sent receipt and report; accumulated fate fields and preserved extra keys. No database reads or secondary authority.,
# ]
def ruling_to_dict(row, bodies, notes, evidence, fates, delivery) -> dict:
    """Legacy YAML/JSON shape consumed by desk history and the Manager App, without SQL metadata keys."""
    r, b = dict(row), dict(bodies or {})
    out = _load(b.get("extra_json"), {})
    out.update(id=r["ruling_id"], state=r["state"], outcome=r["outcome"])
    out.setdefault("level", 5)
    for key, col in (("title", "title"), ("question", "question"), ("ruling", "ruling_text"),
                     ("recommend", "recommend")):
        out[key] = b.get(col)
    for key, col, default in (("waiting", "waiting_json", {}), ("gate1", "gate1_json", {}),
                              ("grill", "grill_json", {}), ("see_also", "see_also_json", [])):
        out[key] = _load(b.get(col), default)
    out["item"] = _load(b.get("item_meta_json"), {
        "ref": r["item_ref"], "inbox_n": r.get("inbox_n"), "program": r.get("program_ap")})
    out["written"] = {"by": r.get("written_by"), "desk": r.get("desk_label"), "run": r["run_id"],
                      "at": _iso(r["written_at_ms"])}
    out["bar"] = _load(r.get("bar_json"), None)
    for key in ("bar_met", "undoable", "show_dan"):
        if r.get(key) is not None:
            out[key] = bool(r[key])
    if r.get("attention") is not None:
        out["attention"] = r["attention"]
    out["notes"] = []
    for raw in notes:
        n = dict(raw)
        note = {"n": n["note_n"], "basis": n["basis"], "load_bearing": bool(n["load_bearing"]),
                "q": n.get("q"), "a": n.get("a")}
        note.update({k: n[k] for k in ("level", "quote", "ref", "date_text", "pointer", "checked_at")
                     if n.get(k) is not None})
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
    fate = {"answered_by": None, "confirmed_by": None, "overruled_by": None, "wiped": None, "note": None,
            **out.get("fate", {})}
    for raw in fates:
        f = dict(raw)
        key = {"close": "answered_by", "confirm": "confirmed_by", "overrule": "overruled_by", "wipe": "wiped"}[f["command"]]
        fate[key] = f.get("by_turn") or _iso(f["at_ms"])
        fate["note"] = f.get("note")
    out["fate"] = fate
    sent = {"at": _iso(r["written_at_ms"]), "to": None, "label": None, "via": "desk-voice",
            **out.get("sent", {}), "state": r["delivery_state"]}
    if delivery is not None:
        d = dict(delivery)
        sent.update(state=d["state"], to=d["target_address"], label=d.get("voice_label"))
        if d.get("settled_at_ms") is not None:
            sent["at"] = _iso(d["settled_at_ms"])
        if d.get("receipt_text") is not None:
            sent["receipt"] = d["receipt_text"]
    out["sent"] = sent
    if any(r.get(k) is not None for k in ("report_id", "report_folder", "report_opened_at_ms", "report_writer", "report_error")):
        out["report"] = {"id": r.get("report_id"), "folder": r.get("report_folder"),
                         "opened_at": _iso(r.get("report_opened_at_ms")), "writer": r.get("report_writer"),
                         "error": r.get("report_error")}
    return out


# @beacon[
#   id=engine-desk@Desk,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,opc-data-map,
#   kind=ast,
#   comment=One Desk facade over module desk in the shared store: indexed parent reads and batched hydration inside one read_snapshot; durable offer transfer before atomic issuance or finish; existing-item retries before gates; caller-attested fate precedence and three-kind delivery supersession linearized against Door intent. A delivering ruling or a card notice requires a live Mail authority before any write and then commits its Desk rows and its one outbox message in a single (desk, msg) transaction, composed with the allocated ruling id inside that transaction when a caller supplies a builder, so no ruling exists without its message and no message without its ruling; run-state updates can be held monotonic to their current state; all-card reads exclude wiped cards. Finish is idempotent for an already-finished run (no offer check, gate or run rewrite) and its notice is idempotent by Mail key, never a second row; explicit legacy resolution can clear standing alerts through an injected hook after commit. Appends nonce-chained sequence witnesses for source changes, never for passive reconciliation and never prunes them. W3-A P3 binds accepted run items and new rulings to their Docket decisions inside the same literal write set (desk+dk, plus msg when a Mail is wired): an instructing ruling's Mail body carries the docket revision header, a fenced revision and superseded pending instructions are withdrawn and the docket's supersedes notice sent in that transaction, a card's decider is updated, and record_fate runs on a caller's outer dk+desk+msg transaction without narrowing it while mirroring direct fates through docket.on_desk_fate. Since the D-4 cutover the live Desk commands run on this module (`oc_desk.cmd_run`/`cmd_rule`/`cmd_finish`/`cmd_fate`/`cmd_mode`/`cmd_explain`, the card and history readers), and `cmd_sweep` reconciles offers without touching a delivery.,
# ]
class Desk:
    """Normalized Desk state. Reads return legacy ruling dictionaries; raw delivery rows retain SQL column names."""

    def __init__(self, store: Store, *, mail=None):
        self.store = store
        self.mail = mail
        ensure(store)

    def _mail(self):
        """The Mail this Desk writes through: the injected one, else the store's own, built on first use."""
        if self.mail is None:
            from ..msg import Mail
            from ..seats import Seats
            self.mail = Mail(self.store, Seats(self.store))
        return self.mail

    @classmethod
    def open(cls, path=None) -> "Desk":
        store = Store.open(path)
        try:
            return cls(store)
        except BaseException:
            store.close()
            raise

    @classmethod
    def reader(cls, path=None) -> "Desk":
        store = Store.reader(path)
        try:
            return cls(store)
        except BaseException:
            store.close()
            raise

    def close(self):
        self.store.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def cutover_status(self) -> tuple[int, str]:
        with self.store.read_snapshot() as snap:
            row = snap.read("SELECT value, text_value FROM desk_counters WHERE key='cutover_state'")[0]
            return row["value"], row["text_value"]

    def is_live(self) -> bool:
        return self.cutover_status() == (PROTOCOL_VERSION, "live")

    def require_live(self) -> None:
        if not self.is_live():
            raise CutoverNotLive("Desk protocol 1 is not live (temporary failure, exit 75)")

    def _hydrate(self, snap, rows) -> list[dict]:
        """All child PK lookups share the parent's snapshot; fixed-size IN batches avoid SQLite variable limits."""
        out = []
        for start in range(0, len(rows), 200):
            page = rows[start:start + 200]
            ids = [r["ruling_id"] for r in page]
            marks = ",".join("?" for _ in ids)
            children = {}
            for table, order in (("desk_ruling_bodies", "ruling_id"), ("desk_ruling_notes", "ruling_id, note_n"),
                                 ("desk_ruling_evidence", "ruling_id, seq"), ("desk_ruling_fates", "ruling_id, fate_seq"),
                                 ("desk_deliveries", "ruling_id")):
                grouped = defaultdict(list)
                for row in snap.read(f"SELECT * FROM {table} WHERE ruling_id IN ({marks}) ORDER BY {order}", ids):
                    grouped[row["ruling_id"]].append(dict(row))
                children[table] = grouped
            for row in page:
                rid = row["ruling_id"]
                body = children["desk_ruling_bodies"][rid]
                delivery = children["desk_deliveries"][rid]
                result = ruling_to_dict(row, body[0] if body else None, children["desk_ruling_notes"][rid],
                                        children["desk_ruling_evidence"][rid], children["desk_ruling_fates"][rid],
                                        delivery[0] if delivery else None)
                out.append(result)
        return out

    def _read(self, sql, args=()):
        with self.store.read_snapshot() as snap:
            return self._hydrate(snap, snap.read(sql, args))

    def open_cards(self, *, include_all_cards: bool = False) -> list[dict]:
        if include_all_cards:
            return self._read(PARENT_SQL + " WHERE r.outcome IN ('to-dan','to-manager') AND r.state != 'wiped'"
                              " ORDER BY r.written_at_ms, r.ruling_id")
        return self._read(OPEN_CARDS_SQL)

    def settled_since(self, since_ms: int) -> list[dict]:
        return self._read(SETTLED_SQL, (since_ms,))

    def history(self, *, since_ms: int | None = None, ruling_id: str | None = None) -> list[dict]:
        if ruling_id is not None:
            row = self.ruling_by_id(ruling_id)
            return [row] if row is not None else []
        sql = PARENT_SQL + " INDEXED BY desk_rulings_written_at"
        return self._read(sql + (" WHERE written_at_ms >= ?" if since_ms is not None else "")
                          + " ORDER BY written_at_ms DESC, ruling_id DESC", (since_ms,) if since_ms is not None else ())

    def ruling_by_id(self, ruling_id: str) -> dict | None:
        rows = self._read(BY_ID_SQL, (ruling_id,))
        return rows[0] if rows else None

    def run_rulings(self, run_id: str) -> list[dict]:
        return self._read(RUN_SQL, (run_id,))

    def fates_for(self, ruling_id: str) -> list[dict]:
        with self.store.read_snapshot() as snap:
            return [dict(r) for r in snap.read(
                "SELECT * FROM desk_ruling_fates WHERE ruling_id=? ORDER BY fate_seq", (ruling_id,))]

    def changes_since(self, after_seq: int, *, limit: int = 200) -> tuple[list[dict], int, str | None, str]:
        with self.store.read_snapshot() as snap:
            rows = snap.read(CHANGES_SQL, (after_seq, limit))
            counters = {r["key"]: r for r in snap.read(
                "SELECT * FROM desk_counters WHERE key IN ('ruling_seq','store_id')")}
            end = rows[-1]["updated_seq"] if rows else counters["ruling_seq"]["value"]
            witness = snap.read("SELECT chain_hash FROM desk_seq_log WHERE seq=?", (end,))
            chain = witness[0][0] if witness else ("0" * 64 if end == 0 else None)
            return self._hydrate(snap, rows), end, chain, counters["store_id"]["text_value"]

    def eligible_page(self, cutoff_ms: int, *, after_ms: int = 0, after_id: str = "", limit: int = 200) -> list[dict]:
        """Caller supplies the L5 cutoff (730 days in D-3); no local age policy and no witness pruning."""
        return self._read(ELIGIBLE_SQL, (cutoff_ms, after_ms, after_id, limit))

    def seq_witness(self, seq: int) -> tuple[str, int, str | None, str | None]:
        with self.store.read_snapshot() as snap:
            counters = {r["key"]: r for r in snap.read(
                "SELECT * FROM desk_counters WHERE key IN ('ruling_seq','ruling_chain_hash','store_id')")}
            row = snap.read("SELECT chain_hash FROM desk_seq_log WHERE seq=?", (seq,))
            return (counters["store_id"]["text_value"], counters["ruling_seq"]["value"],
                    row[0][0] if row else ("0" * 64 if seq == 0 else None),
                    counters["ruling_chain_hash"]["text_value"])

    def _counter(self, tx, key: str, at: int) -> int:
        return _counter_tx(tx, key, at)

    def _advance_ruling(self, tx, ruling_id: str, at: int) -> None:
        """Source mutation and its witness commit together. No UPDATE or DELETE of earlier witnesses."""
        _advance_ruling_tx(tx, ruling_id, at)

    def allocate_desk_label(self, now_ms: int | None = None) -> str:
        with self.store.write("desk") as tx:
            return f"Desk-{self._counter(tx, 'desk_label', _now(now_ms)):03d}"

    def create_run(self, run_id: str, desk_label: str | None = None, batch_id: str | None = None,
                   items: Sequence[dict] = (), *, state: str = "starting", desk_session: str | None = None,
                   proxy_session: str | None = None, proxy_round: int = 0, proxy_round_completed: int = 0,
                   offer: dict | None = None, offer_role: str | None = None, offer_batch: str | None = None,
                   offer_token: str | None = None, offer_accepted_at_ms: int | None = None,
                   first_input_uuid: str | None = None, creator_pid: int | None = None,
                   creator_start_ticks: str | None = None, mode_by_program: dict | None = None,
                   why: str | None = None, now_ms: int | None = None, docket=None) -> dict:
        at, offer = _now(now_ms), offer or {}

        @contextmanager
        def _tx():
            if docket is not None:
                with self.store.write(("desk", "dk")) as tx:
                    yield tx
            else:
                with self.store.write("desk") as tx:
                    yield tx

        with _tx() as tx:
            _insert(tx, "desk_runs", dict(run_id=run_id, desk_label=desk_label, batch_id=batch_id, state=state,
                desk_session=desk_session, proxy_session=proxy_session, proxy_round=proxy_round,
                proxy_round_completed=proxy_round_completed, offer_role=offer_role or offer.get("role"),
                offer_batch=offer_batch or offer.get("batch"), offer_token=offer_token or offer.get("token"),
                offer_accepted_at_ms=offer_accepted_at_ms, first_input_uuid=first_input_uuid,
                creator_pid=creator_pid, creator_start_ticks=creator_start_ticks, started_at_ms=at, why=why,
                mode_by_program_json=_json(mode_by_program) if mode_by_program is not None else None))
            for item in items:
                did = item.get("decision_id")
                if docket is not None and int(item.get("accepted", True)) == 1 and did is None:
                    item_ref = item.get("ref", item.get("item_ref"))
                    message_id = item.get("message_id")
                    message_id = message_id if isinstance(message_id, int) else None
                    opened = docket.open(
                        asker=_canonical_asker(item),
                        decider="desk",
                        program=_program_of(item.get("program"), item.get("program_ap")),
                        message=message_id,
                        key=f"run:{run_id}:{item_ref}" if message_id is None else None,
                        refs=[{"kind": "run", "ref": run_id}],
                        now=at / 1000.0,
                        tx=tx,
                    )
                    did = opened["id"]
                _insert(tx, "desk_run_items", dict(run_id=run_id, item_ref=item.get("ref", item.get("item_ref")),
                    inbox_n=item.get("inbox_n"), program_ap=item.get("program", item.get("program_ap")),
                    sender=item.get("sender", item.get("from")), reply_address=item.get("reply_address"),
                    asked_at_ms=_ms(item.get("at", item.get("asked_at_ms"))), decision_id=did,
                    accepted=int(item.get("accepted", True)),
                    unaccepted_why=item.get("unaccepted_why", item.get("why")),
                    item_payload_json=_json(item)))
            return dict(tx.execute("SELECT * FROM desk_runs WHERE run_id=?", (run_id,)).fetchone())

    def update_run_state(self, run_id: str, state: str, *, desk_session: str | None = None,
                         why: str | None = None, offer_accepted_at_ms: int | None = None,
                         only_from: Sequence[str] | None = None,
                         now_ms: int | None = None) -> dict:
        """Set a run's state; ``only_from`` makes that state transition monotonic (a late launcher receipt never reopens)."""
        with self.store.write("desk") as tx:
            if only_from is None:
                tx.execute("UPDATE desk_runs SET state=?, desk_session=COALESCE(?,desk_session), why=COALESCE(?,why),"
                           " offer_accepted_at_ms=COALESCE(offer_accepted_at_ms,?) WHERE run_id=?",
                           (state, desk_session, why, offer_accepted_at_ms, run_id))
            else:
                allowed = tuple(only_from)
                if allowed:
                    state_sql = "CASE WHEN state IN (" + ",".join("?" for _ in allowed) + ") THEN ? ELSE state END"
                    args = (*allowed, state, desk_session, why, offer_accepted_at_ms, run_id)
                else:
                    state_sql, args = "state", (desk_session, why, offer_accepted_at_ms, run_id)
                tx.execute(f"UPDATE desk_runs SET state={state_sql}, desk_session=COALESCE(?,desk_session),"
                           " why=COALESCE(?,why), offer_accepted_at_ms=COALESCE(offer_accepted_at_ms,?)"
                           " WHERE run_id=?", args)
            return self._run_row(tx, run_id)

    def _run_row(self, tx, run_id):
        row = tx.execute("SELECT * FROM desk_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"Desk run not found: {run_id}")
        return dict(row)

    def stamp_offer_accepted(self, run_id: str, *, now_ms: int | None = None) -> bool:
        with self.store.write("desk") as tx:
            return bool(tx.execute("UPDATE desk_runs SET offer_accepted_at_ms=COALESCE(offer_accepted_at_ms,?),"
                " state=CASE WHEN state='starting' THEN 'running' ELSE state END"
                " WHERE run_id=? AND state IN ('starting','running')",
                (_now(now_ms), run_id)).rowcount)

    def confirm_offer_for_run(self, run_id: str, *, confirm_fn: Callable | None = None,
                              now_ms: int | None = None) -> str:
        """Transfer Seats' exact offer proof durably; never nest seats inside a desk write."""
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM desk_runs WHERE run_id=?", (run_id,))
            if not rows:
                raise ValueError(f"Desk run not found: {run_id}")
            run = dict(rows[0])
        if run["state"] == "withdrawn":
            raise OfferWithdrawn(f"Desk offer withdrawn: {run_id}")
        if run["offer_token"] is None or run["offer_accepted_at_ms"] is not None:
            return "ok"
        if confirm_fn is None:
            from ..seats.batch import confirm_offer
            confirm_fn = confirm_offer
        result = confirm_fn(self.store, {"role": run["offer_role"], "batch": run["offer_batch"],
                                        "token": run["offer_token"], "run": run_id})
        if result == "ok":
            if not self.stamp_offer_accepted(run_id, now_ms=now_ms):
                with self.store.read_snapshot() as snap:
                    current = snap.read("SELECT state FROM desk_runs WHERE run_id=?", (run_id,))[0][0]
                if current == "withdrawn":
                    raise OfferWithdrawn(f"Desk offer withdrawn: {run_id}")
            return "ok"
        if result == "withdrawn":
            with self.store.write("desk") as tx:
                tx.execute("UPDATE desk_runs SET state='withdrawn' WHERE run_id=? AND state IN ('starting','running')",
                           (run_id,))
            raise OfferWithdrawn(f"Desk offer withdrawn: {run_id}")
        raise ValueError(f"unexpected offer confirmation outcome: {result!r}")

    def _issuance_gate(self, tx, run_id):
        run = self._run_row(tx, run_id)
        if run["state"] == "withdrawn" or (run["offer_token"] is not None and run["offer_accepted_at_ms"] is None):
            raise OfferWithdrawn(f"Desk offer has no durable acceptance: {run_id}")
        if run["state"] not in ("starting", "running"):
            raise ValueError(f"Desk run {run_id} is {run['state']}, not active")
        if run["state"] == "starting":
            tx.execute("UPDATE desk_runs SET state='running' WHERE run_id=?", (run_id,))
        return run

    def _existing(self, snap, run_id, item_ref):
        rows = snap.read("SELECT ruling_id FROM desk_run_items WHERE run_id=? AND item_ref=?", (run_id, item_ref))
        if not rows or rows[0][0] is None:
            return None
        rid = rows[0][0]
        ruling = self._hydrate(snap, snap.read(BY_ID_SQL, (rid,)))[0]
        deliveries = snap.read("SELECT * FROM desk_deliveries WHERE ruling_id=?", (rid,))
        return ruling, dict(deliveries[0]) if deliveries else None, False

    def commit_ruling(self, run_id: str, item_ref: str, ruling_payload: dict, *, delivery: dict | None = None,
                      confirm_fn: Callable | None = None, now_ms: int | None = None,
                      docket=None, mail=None) -> tuple[dict, dict | None, bool]:
        """Existing item wins before either offer or active-run gates, including a finished run's retry.

        A delivering outcome needs a live Mail authority before anything is written; the Desk rows and the one outbox
        message then commit together in a single ("desk","msg") transaction, so there is never a ruling without its
        message, nor a message without its ruling. With a docket wired the write set widens to ("desk","dk","msg"): a
        run item with no decision opens one inside the same transaction, an instructing ruling carries the docket
        revision header and binds ``about=decision_id``, a fenced revision withdraws as ``fenced``, superseded pending
        instructions are withdrawn with the supersedes notice in that transaction, and a card's decider is updated."""
        with self.store.read_snapshot() as snap:
            existing = self._existing(snap, run_id, item_ref)
            if existing is not None:
                return existing
        at = _now(now_ms)
        outcome = ruling_payload["outcome"]
        kind = ("ruling_to_program" if outcome in ("settled", "going-ahead", "decided", "returned")
                else "ruling_to_manager" if outcome == "to-manager" else None)
        if kind is not None and delivery is None:
            raise ValueError(f"{outcome} requires a delivery payload")
        mail = mail if mail is not None else (self._mail() if kind is not None else None)
        if mail is not None:
            mail.require_live()

        @contextmanager
        def _tx():
            if docket is not None and mail is not None:
                with self.store.write(("desk", "dk", "msg")) as opened:
                    yield opened
            elif docket is not None:
                with self.store.write(("desk", "dk")) as opened:
                    yield opened
            elif mail is not None:
                with self.store.write(("desk", "msg")) as opened:
                    yield opened
            else:
                with self.store.write("desk") as opened:
                    yield opened

        self.confirm_offer_for_run(run_id, confirm_fn=confirm_fn, now_ms=at)
        with _tx() as tx:
            with self.store.read_snapshot() as snap:
                existing = self._existing(snap, run_id, item_ref)
                if existing is not None:
                    return existing
            run = self._issuance_gate(tx, run_id)
            item = tx.execute("SELECT * FROM desk_run_items WHERE run_id=? AND item_ref=?", (run_id, item_ref)).fetchone()
            if item is None or item["accepted"] != 1:
                raise ValueError(f"accepted Desk item not found: {run_id} / {item_ref}")
            item_meta = _load(item["item_payload_json"], {})
            did = item["decision_id"]
            if docket is not None and did is None:
                message_id = item_meta.get("message_id")
                message_id = message_id if isinstance(message_id, int) else None
                asker_item = {**item_meta,
                              "reply_address": item["reply_address"] or item_meta.get("reply_address"),
                              "program": item["program_ap"] or item_meta.get("program"),
                              "program_ap": item["program_ap"] or item_meta.get("program_ap")}
                opened = docket.open(
                    asker=_canonical_asker(asker_item),
                    decider="desk",
                    program=_program_of(item["program_ap"], item_meta.get("program")),
                    message=message_id,
                    key=f"run:{run_id}:{item_ref}",
                    refs=[{"kind": "run", "ref": run_id}],
                    now=at / 1000.0,
                    tx=tx,
                )
                did = opened["id"]
                tx.execute("UPDATE desk_run_items SET decision_id=? WHERE run_id=? AND item_ref=?",
                           (did, run_id, item_ref))
            day = datetime.fromtimestamp(at / 1000, timezone.utc).strftime("%Y%m%d")
            rid = f"DR-{day}-{self._counter(tx, 'DR-' + day, at):03d}"
            seq = tx.execute("SELECT value FROM desk_counters WHERE key='ruling_seq'").fetchone()[0] + 1
            p = ruling_payload
            _insert(tx, "desk_rulings", dict(ruling_id=rid, run_id=run_id, item_ref=item_ref,
                inbox_n=item["inbox_n"], program_ap=item["program_ap"], outcome=outcome, state="active",
                bar_json=_json(p.get("bar")), bar_met=p.get("bar_met"), undoable=p.get("undoable"),
                show_dan=p.get("show_dan"), attention=p.get("attention"), desk_label=run["desk_label"],
                written_by=(p.get("written") or {}).get("by") or ("desk " + (run["desk_session"] or "")),
                written_at_ms=at, written_day=f"{day[:4]}-{day[4:6]}-{day[6:]}",
                decision_id=did, updated_seq=seq, updated_at_ms=at))
            known = {"id", "state", "outcome", "item", "written", "bar", "bar_met", "undoable", "show_dan", "attention",
                     "title", "question", "ruling", "recommend", "waiting", "gate1", "grill", "see_also", "notes", "rests_on"}
            canonical_item = {"ref": item_ref, "inbox_n": item["inbox_n"], "program": item["program_ap"],
                              "from": item["sender"], "asked_at": item_meta.get("at")}
            _insert(tx, "desk_ruling_bodies", dict(ruling_id=rid, title=p.get("title"), question=p.get("question"),
                ruling_text=p.get("ruling"), recommend=p.get("recommend"), waiting_json=_json(p.get("waiting", {})),
                gate1_json=_json(p.get("gate1", {})), grill_json=_json(p.get("grill", {})),
                see_also_json=_json(p.get("see_also", [])),
                item_meta_json=_json(p["item"] if isinstance(p.get("item"), dict) else canonical_item),
                extra_json=_json({k: v for k, v in p.items() if k not in known})))
            for index, note in enumerate(p.get("notes", []), 1):
                _insert(tx, "desk_ruling_notes", dict(ruling_id=rid, note_n=note.get("n", index),
                    basis=note["basis"], load_bearing=int(note.get("load_bearing", False)),
                    **{k: note.get(k) for k in ("level", "q", "a", "quote", "ref", "date_text", "pointer", "checked_at")}))
            for index, evidence in enumerate(p.get("rests_on", []), 1):
                _insert(tx, "desk_ruling_evidence", dict(ruling_id=rid, seq=index,
                    **{k: evidence.get(k) for k in ("ref", "level", "effective_level", "climbs_to", "said_at",
                                                   "age_days", "current", "verified")}))
            tx.execute("UPDATE desk_run_items SET ruling_id=? WHERE run_id=? AND item_ref=?", (rid, run_id, item_ref))
            msg = None
            if kind is not None:
                if docket is not None and outcome in ("settled", "going-ahead", "decided"):
                    prep = docket.on_desk_ruling(tx, did, ruling_id=rid, outcome=outcome, now=at / 1000.0)
                    dkey = "ruling:" + rid
                    program = _program_of(delivery.get("fallback_program"), item["program_ap"])
                    recipient = _canonical_recipient(delivery["target_address"])
                    msg = mail.send(
                        key=message_key(dkey), kind="ruling", when=delivery.get("when") or "now",
                        sender="desk", recipient=recipient, program=program,
                        body=prep["header"] + _delivery_text(delivery, rid), authority="desk",
                        sender_actor="desk", sender_class="standing_role", author_kind="desk_ruling",
                        about=did, about_rev=prep["about_rev"], policy_kinds=("ruling",),
                        wake_landed=False, tx=tx,
                    )
                    if prep["fenced"]:
                        mail.withdraw(msg["id"], by="engine", why="fenced", auto=True, tx=tx)
                        tx.execute("UPDATE desk_rulings SET delivery_key=?, delivery_state='superseded' "
                                   "WHERE ruling_id=?", (dkey, rid))
                    else:
                        for old_id in prep["withdraw_ids"]:
                            mail.withdraw(int(old_id), by="desk",
                                          why=f"superseded by {did} rev {prep['about_rev']}",
                                          auto=True, tx=tx)
                        if prep["emit_supersedes"]:
                            mail.send(
                                key=f"supersedes:{did}:r{prep['about_rev']}", kind="notice", when="now",
                                sender="desk", recipient=recipient, program=program,
                                body=(f"Decision {did}: revision {prep['about_rev']} from desk supersedes "
                                      f"earlier revision(s). Check `oc.sh room decision {did}` and act only on "
                                      f"revision {prep['about_rev']}."),
                                authority="desk", sender_actor="desk", sender_class="standing_role",
                                author_kind="system_notice", about=did, about_rev=prep["about_rev"],
                                policy_kinds=("ruling", "notice"), wake_landed=False, tx=tx,
                            )
                        tx.execute("UPDATE desk_rulings SET delivery_key=?, delivery_state='pending' "
                                   "WHERE ruling_id=?", (dkey, rid))
                else:
                    if docket is not None and outcome in ("to-dan", "to-manager"):
                        docket.on_desk_card(tx, did, outcome=outcome, now=at / 1000.0)
                    target = "role:primary" if kind == "ruling_to_manager" else delivery["target_address"]
                    msg = mail.send(key=message_key("ruling:" + rid), kind="ruling",
                                    when=delivery.get("when") or "now", sender="desk", recipient=target,
                                    program=delivery.get("fallback_program") or item["program_ap"],
                                    body=_delivery_text(delivery, rid), authority="desk", sender_actor="desk",
                                    sender_class="standing_role", author_kind="desk_ruling", about=rid,
                                    wake_landed=False, tx=tx)
                    tx.execute("UPDATE desk_rulings SET delivery_key=?, delivery_state='pending' WHERE ruling_id=?",
                               ("ruling:" + rid, rid))
            elif docket is not None and outcome in ("to-dan", "to-manager"):
                # W3-A: a card to Dan or the Manager names that decider on its decision (no delivery of its own here).
                docket.on_desk_card(tx, did, outcome=outcome, now=at / 1000.0)
            self._advance_ruling(tx, rid, at)
            with self.store.read_snapshot() as snap:
                return self._hydrate(snap, snap.read(BY_ID_SQL, (rid,)))[0], msg, True
    def record_fate(self, ruling_id: str, command: str, *, note: str | None = None, by_turn: str | None = None,
                    caller_details: Callable | None = None, actor_kind: str | None = None,
                    actor_ref: str | None = None, now_ms: int | None = None, tx=None, docket=None,
                    mail=None) -> dict:
        """Apply a caller-attested fate (primary verb; no prose-derived identity) and its delivery partition atomically."""
        new_state, at = FATE_STATES[command], _now(now_ms)
        if actor_kind is None:
            if caller_details is None:
                from memory.seats import caller_details as read_caller
                caller_details = read_caller
            caller = caller_details()
            actor_kind = {"desk": "desk", "manager": "manager", "terminal": "dan"}.get(caller.get("category"))
            identity = caller.get("identity") or {}
            actor_ref = actor_ref or identity.get("conversation") or identity.get("session")
        if actor_kind not in ("desk", "manager", "dan"):
            raise PermissionError("Desk fates require an attested desk, manager or terminal caller")
        active_mail = mail if mail is not None else getattr(self, "mail", None)

        @contextmanager
        def _tx():
            if tx is not None:
                yield tx
                return
            if docket is not None and active_mail is not None:
                with self.store.write(("desk", "dk", "msg")) as inner:
                    yield inner
                return
            if docket is not None:
                with self.store.write(("desk", "dk")) as inner:
                    yield inner
                return
            with self.store.write("desk") as inner:
                yield inner

        with _tx() as cur_tx:
            row = cur_tx.execute("SELECT * FROM desk_rulings WHERE ruling_id=?", (ruling_id,)).fetchone()
            if row is None:
                raise ValueError(f"ruling not found: {ruling_id}")
            if actor_kind == "desk" and row["authority_actor"] in ("manager", "dan", "legacy_fate"):
                raise PermissionError("the Desk cannot override a Manager, Dan or legacy fate")
            fate_seq = cur_tx.execute("SELECT COALESCE(MAX(fate_seq),0)+1 FROM desk_ruling_fates WHERE ruling_id=?",
                                      (ruling_id,)).fetchone()[0]
            _insert(cur_tx, "desk_ruling_fates", dict(ruling_id=ruling_id, fate_seq=fate_seq, command=command,
                new_state=new_state, actor_kind=actor_kind, actor_ref=actor_ref, by_turn=by_turn, note=note, at_ms=at))
            cur_tx.execute("UPDATE desk_rulings SET state=?, authority_rev=authority_rev+1, authority_actor=?"
                           " WHERE ruling_id=?", (new_state, actor_kind, ruling_id))
            for delivery in cur_tx.execute("SELECT * FROM desk_deliveries WHERE ruling_id=?", (ruling_id,)).fetchall():
                invalid = ((delivery["kind"] == "ruling_to_program" and new_state in ("answered", "overruled", "wiped"))
                           or (delivery["kind"] == "ruling_to_manager" and new_state != "active"))
                if not invalid or delivery["state"] not in ("pending", "claimed", "failed"):
                    continue
                d = dict(delivery)
                if d["route_kind"] == "direct_steer":
                    if d["dispatched_message_id"] is None:
                        self._supersede(cur_tx, d, new_state, at)
                else:
                    cur_tx.execute("UPDATE desk_deliveries SET attempt_seq=attempt_seq+1, updated_at_ms=?"
                                   " WHERE delivery_key=?", (at, d["delivery_key"]))
                    door = cur_tx.execute("SELECT key FROM engine_once WHERE key=? OR key LIKE ?",
                                          (d["door_key"], d["door_key"] + "@%")).fetchall()
                    young = d["first_claimed_at_ms"] is None or at - d["first_claimed_at_ms"] < 6 * DAY_MS
                    if not door and young:
                        self._supersede(cur_tx, d, new_state, at, bump=False)
                    elif d["state"] == "claimed":
                        cur_tx.execute("UPDATE desk_deliveries SET state='dispatched', updated_at_ms=?"
                                       " WHERE delivery_key=?", (at, d["delivery_key"]))
                        cur_tx.execute("UPDATE desk_rulings SET delivery_state='dispatched' WHERE ruling_id=?",
                                       (ruling_id,))
            if not cur_tx.execute(CARDS_OR_SHOWN_SQL, (row["run_id"],)).fetchall():
                cur_tx.execute("UPDATE desk_deliveries SET state='superseded', attempt_seq=attempt_seq+1,"
                    " last_error=?, updated_at_ms=? WHERE delivery_key=? AND kind='card_notice'"
                    " AND state IN ('pending','claimed','failed') AND dispatched_message_id IS NULL",
                    (f"superseded by {new_state}", at, "notice:" + row["run_id"]))
            if docket is not None and row["decision_id"] is not None:
                docket.on_desk_fate(cur_tx, row["decision_id"], ruling_id=ruling_id, command=command,
                                    new_state=new_state, actor_kind=actor_kind, now=at / 1000.0)
                if (command == "overrule" and active_mail is not None and "msg" in cur_tx.modules
                        and row["delivery_key"]):
                    for pending in cur_tx.execute(
                            "SELECT id FROM msg_messages WHERE key=? AND state='pending'",
                            ("desk:" + row["delivery_key"],)).fetchall():
                        active_mail.withdraw(int(pending["id"]), by=actor_kind or "desk",
                                             why=f"ruling {ruling_id} overruled", auto=True, tx=cur_tx)
            self._advance_ruling(cur_tx, ruling_id, at)
            with self.store.read_snapshot() as snap:
                return self._hydrate(snap, snap.read(BY_ID_SQL, (ruling_id,)))[0]

    def _supersede(self, tx, d, state, at, *, bump=True):
        tx.execute("UPDATE desk_deliveries SET state='superseded', attempt_seq=attempt_seq+?, last_error=?,"
                   " updated_at_ms=? WHERE delivery_key=?", (int(bump), f"superseded by {state}", at, d["delivery_key"]))
        tx.execute("UPDATE desk_rulings SET delivery_state='superseded' WHERE ruling_id=?", (d["ruling_id"],))

    def finish_run(self, run_id: str, *, enroll_explain: bool = False, card_notice_payload: dict | None = None,
                   confirm_fn: Callable | None = None, now_ms: int | None = None) -> tuple[dict, dict | None]:
        """Finish all accepted items and, while cards or shown information still hold, enqueue the one card notice.

        A notice needs a live Mail authority before anything is written, and the run's transition and that notice then
        commit in one ("desk","msg") transaction. An already-finished run is an idempotent retry: no offer check, no
        issuance gate, no run rewrite, and Mail.send's key returns the existing notice instead of a second row."""
        at = _now(now_ms)
        mail = None
        if card_notice_payload is not None:
            mail = self._mail()
            mail.require_live()
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT state FROM desk_runs WHERE run_id=?", (run_id,))
            already_finished = bool(rows and rows[0]["state"] == "finished")
        if not already_finished:
            self.confirm_offer_for_run(run_id, confirm_fn=confirm_fn, now_ms=at)
        with self.store.write(("desk", "msg")) as tx:
            run = self._run_row(tx, run_id)
            if run["state"] != "finished":
                self._issuance_gate(tx, run_id)
                if tx.execute("SELECT 1 FROM desk_run_items WHERE run_id=? AND accepted=1 AND ruling_id IS NULL LIMIT 1",
                              (run_id,)).fetchone():
                    raise ValueError(f"Desk run {run_id} still has accepted items without rulings")
                tx.execute("UPDATE desk_runs SET state='finished', finished_at_ms=?,"
                           " explain_enrolled_at_ms=CASE WHEN ? THEN COALESCE(explain_enrolled_at_ms,?)"
                           " ELSE explain_enrolled_at_ms END WHERE run_id=?", (at, enroll_explain, at, run_id))
            notice = None
            if card_notice_payload is not None and tx.execute(CARDS_OR_SHOWN_SQL, (run_id,)).fetchone():
                key = "notice:" + run_id
                notice = mail.send(key=message_key(key), kind="ruling",
                                   when=card_notice_payload.get("when") or "now", sender="desk",
                                   recipient=card_notice_payload.get("target_address") or "role:primary",
                                   program=None, body=card_notice_payload["message_text"],
                                   authority="desk", sender_actor="desk", sender_class="standing_role",
                                   author_kind="desk_ruling", about=f"run:{run_id}", wake_landed=False, tx=tx)
                tx.execute("UPDATE desk_runs SET card_notice_delivery_key=? WHERE run_id=?", (key, run_id))
            return self._run_row(tx, run_id), notice

    def update_report(self, ruling_id: str, *, report_id: str | None = None, report_folder: str | None = None,
                      report_opened_at_ms: int | None = None, report_writer: str | None = None,
                      report_error: str | None = None, mark_run_done: bool = False, now_ms: int | None = None) -> dict:
        at = _now(now_ms)
        with self.store.write("desk") as tx:
            if not tx.execute("SELECT 1 FROM desk_rulings WHERE ruling_id=?", (ruling_id,)).fetchone():
                raise ValueError(f"ruling not found: {ruling_id}")
            tx.execute("UPDATE desk_rulings SET report_id=COALESCE(?,report_id), report_folder=COALESCE(?,report_folder),"
                       " report_opened_at_ms=COALESCE(?,report_opened_at_ms), report_writer=COALESCE(?,report_writer),"
                       " report_error=? WHERE ruling_id=?",
                       (report_id, report_folder, report_opened_at_ms, report_writer, report_error, ruling_id))
            self._advance_ruling(tx, ruling_id, at)
            if mark_run_done:
                run_id = tx.execute("SELECT run_id FROM desk_rulings WHERE ruling_id=?", (ruling_id,)).fetchone()[0]
                pending = tx.execute("SELECT 1 FROM desk_rulings WHERE run_id=? AND outcome='to-dan' AND state='active'"
                                     " AND report_id IS NULL LIMIT 1", (run_id,)).fetchone()
                if pending is None:
                    tx.execute("UPDATE desk_runs SET explain_done_at_ms=? WHERE run_id=?", (at, run_id))
            with self.store.read_snapshot() as snap:
                return self._hydrate(snap, snap.read(BY_ID_SQL, (ruling_id,)))[0]

    def set_mode(self, scope: str, *, bar: Sequence[int], grill_mode: str, set_by: str | None = None,
                 now_ms: int | None = None) -> dict:
        with self.store.write("desk") as tx:
            tx.execute("INSERT INTO desk_modes VALUES (?,?,?,?,?) ON CONFLICT(scope) DO UPDATE SET"
                       " bar_json=excluded.bar_json, grill_mode=excluded.grill_mode, set_by=excluded.set_by,"
                       " updated_at_ms=excluded.updated_at_ms", (scope, _json(list(bar)), grill_mode, set_by, _now(now_ms)))
            return {"bar": list(bar), "grill": grill_mode}

    def get_modes(self) -> dict:
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM desk_modes")
            modes = {r["scope"]: {"bar": _load(r["bar_json"]), "grill": r["grill_mode"]} for r in rows}
            return {"default": modes.pop("default"), "programs": modes}

    def attach_decision(self, ruling_id: str, decision_id: str, *, now_ms: int | None = None, tx=None) -> bool:
        @contextmanager
        def _tx():
            if tx is not None:
                yield tx
                return
            with self.store.write("desk") as inner:
                yield inner

        with _tx() as cur_tx:
            row = cur_tx.execute("SELECT decision_id FROM desk_rulings WHERE ruling_id=?", (ruling_id,)).fetchone()
            if row is None:
                raise ValueError(f"ruling not found: {ruling_id}")
            if row[0] is not None and row[0] != decision_id:
                raise ValueError(f"ruling {ruling_id} is already bound to another decision")
            if row[0] == decision_id:
                return False
            cur_tx.execute("UPDATE desk_rulings SET decision_id=? WHERE ruling_id=?"
                           " AND (decision_id IS NULL OR decision_id=?)", (decision_id, ruling_id, decision_id))
            cur_tx.execute("UPDATE desk_run_items SET decision_id=? WHERE ruling_id=?", (decision_id, ruling_id))
            return True

    def record_standing_receipt(self, delivery_key: str, send_key: str, receipt: Any, *,
                                now_ms: int | None = None) -> dict:
        """Mirror Door's accepted intent even after fate bumped attempt_seq; never reject its actual outcome."""
        at = _now(now_ms)
        native = receipt.get("state") if isinstance(receipt, dict) else receipt.state
        detail = receipt.get("detail") if isinstance(receipt, dict) else getattr(receipt, "detail", "")
        with self.store.write("desk") as tx:
            rows = tx.execute("SELECT * FROM desk_deliveries WHERE delivery_key=?", (delivery_key,)).fetchall()
            if not rows:
                raise ValueError(f"delivery not found: {delivery_key}")
            d = dict(rows[0])
            if d["route_kind"] != "standing_role" or d["state"] not in ("claimed", "dispatched", "uncertain"):
                return d
            target = {"delivered": "delivered", "pending": "dispatched", "uncertain": "uncertain"}.get(native)
            retry, due, first = d["retry_count"], d["next_retry_at_ms"], d["first_claimed_at_ms"]
            if native == "refused":
                row = tx.execute("SELECT state FROM desk_rulings WHERE ruling_id=?", (d["ruling_id"],)).fetchone()
                if row["state"] in ("active", "confirmed"):
                    target, retry, first = "failed", retry + 1, None
                    due = at + BACKOFF[retry - 1] if retry < MAX_AUTO_RETRIES else None
                else:
                    target = "superseded"
            if target is None:
                raise ValueError(f"unexpected Door receipt state: {native!r}")
            tx.execute("UPDATE desk_deliveries SET state=?, delivery_native_state=?, receipt_text=?, last_error=?,"
                       " retry_count=?, next_retry_at_ms=?, first_claimed_at_ms=?,"
                       " settled_at_ms=CASE WHEN ?='delivered' THEN ? ELSE settled_at_ms END, updated_at_ms=?"
                       " WHERE delivery_key=? AND route_kind='standing_role' AND state IN ('claimed','dispatched','uncertain')",
                       (target, native, detail, detail if native == "refused" else d["last_error"], retry, due, first,
                        target, at, at, delivery_key))
            tx.execute("UPDATE desk_rulings SET delivery_state=? WHERE ruling_id=?", (target, d["ruling_id"]))
            if target in TERMINAL_CHANGES and target != d["state"]:
                self._advance_ruling(tx, d["ruling_id"], at)
            return dict(tx.execute("SELECT * FROM desk_deliveries WHERE delivery_key=?", (delivery_key,)).fetchone())

    def legacy_open_deliveries(self) -> list[dict]:
        with self.store.read_snapshot() as snap:
            return [dict(r) for r in snap.read("SELECT * FROM desk_deliveries INDEXED BY desk_deliveries_legacy_open"
                " WHERE legacy_imported=1 AND state IN ('pending','claimed','dispatched','uncertain','failed')"
                " ORDER BY state, created_at_ms")]

