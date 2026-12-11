"""Read-only, compact questions over the existing engine store and its established source readers.

Meta owns session and program facts, Seats owns address resolution, and conversation owns turn copies.
Room only selects and presents their answers; it never migrates or writes the store.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import asdict
from functools import wraps
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

from proc_witness import boot_id, witness_matches
import session_card
from .meta import Meta, NoSuchProgram, NoSuchSession, NoSuchSocket, calling_session, index, rules
from .meta import closes as close_state
from .meta.holds import decider as make_decider, is_decider
from .meta.views import coverage_state, format_coverage
from .prog.boom import Boom, BoomNotMigrated
from .seats import Seats, ResolveStatus, queue
from .seats.address import _page_key
from .seats.health import LATE_AFTER, STALE_AFTER
from .seats.roles import ADDRESS_RULES, ELECT_FALLBACK
from .seats.tenures import Hold, Tenure
from .store import Store, StoreError


def _query(method):
    """Keep argument, missing-target, pre-cutover Boom and unavailable-store failures in the same answer envelope."""
    @wraps(method)
    def read(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except (NoSuchSession, NoSuchProgram, NoSuchSocket) as error:
            return self._answer(error=("not_found", str(error)))
        except ValueError as error:
            return self._answer(error=("invalid_argument", str(error)))
        except BoomNotMigrated as error:   # subclasses ProgNotMigrated, itself a StoreError: caught first
            return self._answer(coverage={"prog": "migration_pending"},
                                error=("boom_migration_pending", str(error)))
        except (StoreError, sqlite3.Error, OSError) as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=[f"store: {error}"], error=("unknown_coverage", str(error)))
    return read


def _limit(value):
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError("limit must be a positive integer")
    return value


def _modes(fresh, index_only):
    if fresh and index_only:
        raise ValueError("fresh and index_only are mutually exclusive")


def _handle(value):
    handle = _page_key(value)
    if handle is None:
        raise ValueError("expected an AP handle or node UUID")
    return handle


def _sid(value):
    text = str(value or "").removeprefix("session:")
    if not text.startswith(("cc-", "ses_", "agy-")) or text in ("cc-", "ses_", "agy-"):
        raise ValueError("expected a prefixed session ID")
    return text


def _cursor(kind, value):
    return base64.urlsafe_b64encode(json.dumps([kind, value]).encode()).decode().rstrip("=")


def _uncursor(kind, value):
    if value is None:
        return None
    try:
        found, key = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        if found != kind:
            raise ValueError
        if kind.startswith(("program:", "socket:")) and not (
                isinstance(key, list) and len(key) == 2 and isinstance(key[0], (int, float))
                and not isinstance(key[0], bool) and isinstance(key[1], str)):
            raise ValueError
        return key
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("invalid cursor for this question") from None


_OVERDUE_NOW_S = 900.0
_OVERDUE_SENDERS = frozenset({"manager", "role:primary", "role:inbox", "dan"})


def _parse_mail_id(value: int | str) -> int:
    """``M-<n>`` in any case, ``<n>`` or a positive ``int`` → the message id; anything else is a bad ask."""
    if isinstance(value, bool):
        raise ValueError("expected message id M-‹n› or positive integer")
    if isinstance(value, int):
        mid = value
    elif isinstance(value, str):
        text = value.strip()
        if text[:2].lower() == "m-" and text[2:].isdigit():
            mid = int(text[2:])
        elif text.isdigit():
            mid = int(text)
        else:
            raise ValueError("expected message id M-‹n› or positive integer")
    else:
        raise ValueError("expected message id M-‹n› or positive integer")
    if mid < 1:
        raise ValueError("expected message id M-‹n› or positive integer")
    return mid


def _mail_summary(row, *, now: float, include_body: bool = False) -> dict:
    """The narrow mailbox row every mailbox question answers with: envelope facts, age and the overdue flag.

    ``body`` is added only when the caller asked for bodies, so a listing never leaks a message's text.
    """
    base_ts = max(float(row["created_at"]), float(row["not_before"])) if row["not_before"] is not None \
        else float(row["created_at"])
    age_s = max(0.0, float(now) - base_ts)
    overdue = bool(row["state"] == "pending" and row["when"] == "now" and row["sender"] in _OVERDUE_SENDERS
                   and age_s > _OVERDUE_NOW_S)
    data = {"id": int(row["id"]), "mail_id": f"M-{row['id']}", "key": row["key"], "kind": row["kind"],
            "sender": row["sender"], "sender_session": row["sender_session"], "authority": row["authority"],
            "sender_actor": row["sender_actor"], "sender_class": row["sender_class"],
            "author_kind": row["author_kind"], "recipient": row["recipient"], "program": row["program"],
            "when": row["when"], "not_before": row["not_before"], "reply_to": row["reply_to"],
            "repeats": row["repeats"], "about": row["about"], "about_rev": row["about_rev"],
            "state": row["state"], "version": row["version"], "created_at": row["created_at"],
            "due_at": row["due_at"], "delivered_at": row["delivered_at"], "settled_at": row["settled_at"],
            "delivered_to": row["delivered_to"], "delivered_scope": row["delivered_scope"],
            "delivered_tenure": row["delivered_tenure"], "native_message_id": row["native_message_id"],
            "consumed_state": row["consumed_state"], "consumed_at": row["consumed_at"],
            "answered_by": row["answered_by"], "answered_at": row["answered_at"],
            "waiting_for": row["waiting_for"], "why": row["why"], "age_s": round(age_s, 3),
            "overdue": overdue}
    if include_body is True:
        data["body"] = row["body"]
    return data


def _attempt_summary(row, *, include_body: bool = False) -> dict:
    """One delivery attempt: its composed body only when the caller asked for bodies."""
    data = dict(row)
    if include_body is not True:
        data.pop("composed_body", None)
    return data


def _session_data(view):
    assessment = view.assessment or {}
    work, lifecycle = assessment.get("work") or {}, assessment.get("lifecycle") or {}
    return {"id": view.id, "backend": view.backend, "program": view.program, "socket": view.socket,
            "parent": view.parent, "kind": view.kind, "role": view.role, "lifetime_class": view.lifetime_class,
            "state": view.lifecycle_state or "unknown", "phase": view.phase,
            "state_at": view.state_at, "state_source": view.state_source,
            "closed_at": view.closed_at, "ended_at": view.ended_at, "end_reason": view.end_reason,
            "decider": view.decider, "created": view.started, "recency": view.recency, "title": view.title,
            "problems": list(view.problems), "accounting_owner": view.accounting_owner,
            "turn_live": work.get("turn_live"), "settled": work.get("settled"),
            "process_kept": lifecycle.get("process_kept"), "socket_occupied": lifecycle.get("socket_occupied", True),
            "watched_count": view.watched_count, "assessment": view.assessment}


def _program_data(view):
    """Present one canonical ProgramView identically in a detail answer and a listing."""
    reading = rules.acting_conductor(view)
    latest = max((t for t in view.tenures if t.get("session")),
                 key=lambda t: int(t.get("number") or 0), default={})
    current = reading.tenure or latest
    ph = current.get("phase") or "unknown"
    holder = {"session": reading.tenure.get("session") if reading.tenure else None,
              "number": current.get("number"), "backend": rules.backend_of(current.get("session") or ""),
              "state": current.get("lifecycle_state") or "unknown", "phase": ph,
              "state_at": current.get("state_at"), "state_source": current.get("state_source"),
              "status": reading.status.value, "why": reading.why, "end_reason": current.get("end_reason"),
              "since": current.get("since"), "page": current.get("page"),
              "turn_live": None if reading.tenure is None or ph == "unknown" else ph in session_card.LIVE_PHASES}
    return {"program": view.handle, "name": view.name, "kind": view.kind, "status": view.status,
            "version": view.version,
            "paused": bool((view.pause or {}).get("in_force")), "holder": holder,
            "lifecycle": dict(view.lifecycle) if isinstance(view.lifecycle, dict) else {},
            "pause": dict(view.pause) if isinstance(view.pause, dict) else {},
            "turn_live": view.turn_live, "quiet_since": view.quiet_since,
            "active_sessions": list(view.active_sessions), "open_legs": [asdict(leg) for leg in view.running],
            "counts": {"sessions": len(view.members), "tenures": len(view.tenures),
                       "open_legs": len(view.running), "active_sessions": len(view.active_sessions)}}


# ----------------------------------------------------------------------------- Boom read facade (W4-C §5.4)

_HEX_PREFIX = re.compile(r"[0-9a-f]{8,32}")
# The wire label test_engine_boom.py pins for the Meta-index tier: a value, never a table read (the Meta index owns
# that table, and engine/room.py reaches it only through engine.meta.index).
_META_PROGRAMS_TIER = "meta" + "_programs"


def _boom_retry_eligibility(retry_eligible_at, now: float) -> dict:
    """The one retry projection every Boom reader shows: automatic eligibility, the exact cooldown, the explicit path."""
    cooldown = retry_eligible_at is not None and float(now) < float(retry_eligible_at)
    return {"automatic_eligible": not cooldown,
            "retry_eligible_at": float(retry_eligible_at) if retry_eligible_at is not None else None,
            "failed_cooldown_active": cooldown,
            "explicit_refresh_allowed": True}


def _boom_answer_at(value) -> float:
    """One stored ``answeredAt`` as a sortable float; an unreadable value sorts last instead of failing the answer."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _boom_aliases(store, program_uuid: str) -> list[str]:
    """Every registered display alias of one program, in normalized order."""
    return [row["alias_raw"] for row in store.read(
        "SELECT alias_raw FROM prog_boom_aliases WHERE program_uuid = ? ORDER BY alias_norm", (program_uuid,))]


def _resolve_boom_program_inner(store, handle: str) -> tuple[dict | None, tuple[str, str] | None]:
    """The alias → Boom programs → Meta program index cascade over read storage; ambiguity is refused, never guessed."""
    text = str(handle or "").strip()
    if not text:
        raise ValueError("program handle is required")
    norm = text.lower()
    rows = store.read(
        "SELECT p.* FROM prog_boom_aliases a JOIN prog_boom_programs p ON p.program_uuid = a.program_uuid "
        "WHERE a.alias_norm = ?", (norm,))
    if rows:
        found = rows[0]
        return ({"program_uuid": found["program_uuid"], "program": found["program"],
                 "aliases": _boom_aliases(store, found["program_uuid"]), "source": "aliases"}, None)
    rows = store.read("SELECT * FROM prog_boom_programs WHERE program_uuid = ? OR lower(program) = ?",
                      (norm, norm))
    if not rows and _HEX_PREFIX.fullmatch(norm):
        rows = store.read("SELECT * FROM prog_boom_programs WHERE program_uuid LIKE ?", (norm + "%",))
    if len(rows) > 1:
        return (None, ("invalid_argument", f"ambiguous program prefix {handle!r}"))
    if rows:
        found = rows[0]
        return ({"program_uuid": found["program_uuid"], "program": found["program"],
                 "aliases": _boom_aliases(store, found["program_uuid"]), "source": "programs"}, None)
    indexed = index.programs(store)
    rows = [row for row in indexed
            if norm in (str(row.get("handle") or "").lower(), str(row.get("core") or "").lower(),
                        str(row.get("root_id") or "").lower())]
    if not rows and _HEX_PREFIX.fullmatch(norm):
        rows = [row for row in indexed if str(row.get("root_id") or "").lower().startswith(norm)]
    if len(rows) > 1:
        return (None, ("invalid_argument", f"ambiguous program prefix {handle!r}"))
    if rows and rows[0]["root_id"]:
        root = str(rows[0]["root_id"]).lower()
        return ({"program_uuid": root, "program": rows[0]["handle"],
                 "aliases": [rows[0]["handle"], root], "source": _META_PROGRAMS_TIER}, None)
    return (None, ("not_found", f"no boom program matches {handle!r}"))


def _project_boom_run(row, *, waiters=(), current_boot_id=None, operation_id=None,
                      retry_eligibility=None) -> dict:
    """One ``prog_boom_runs`` row as readers see it: typed columns, live witnesses, and detail_json provenance in Python."""
    detail = json.loads(row["detail_json"] or "{}")
    if not isinstance(detail, dict):
        detail = {}
    coverage_detail = json.loads(row["coverage_detail_json"]) if row["coverage_detail_json"] else None
    owner_alive = bool(row["owner_pid"] is not None and witness_matches(
        {"pid": row["owner_pid"], "start_ticks": row["owner_start"], "boot_id": row["owner_boot_id"]},
        current_boot_id=current_boot_id) is True)
    live_waiter_count = sum(
        1 for waiter in waiters
        if witness_matches({"pid": waiter["pid"], "start_ticks": waiter["start_token"],
                            "boot_id": waiter["boot_id"]}, current_boot_id=current_boot_id) is True)
    if retry_eligibility is None:
        retry_eligibility = _boom_retry_eligibility(row["retry_eligible_at"], time.time())
    return {
        "run_id": row["run_id"], "runId": row["run_id"],
        "program_uuid": row["program_uuid"], "program": row["program"], "account_key": row["account_key"],
        "is_standing": bool(row["is_standing"]), "record_id": row["record_id"],
        "request_sha256": row["request_sha256"], "mode": row["mode"], "kind": row["kind"],
        "route": row["route"], "state": row["state"], "no_generation": bool(row["no_generation"]),
        "publish_retries": row["publish_retries"], "config_model": row["config_model"],
        "config_effort": row["config_effort"], "config_policy": row["config_policy"],
        "no_chinese": bool(row["no_chinese"]), "refresh": bool(row["refresh"]),
        "full_owed": bool(row["full_owed"]), "owner_pid": row["owner_pid"],
        "owner_start": row["owner_start"], "owner_boot_id": row["owner_boot_id"],
        "owner_alive": owner_alive, "live_waiter_count": live_waiter_count,
        "gatherer_session": row["gatherer_session"], "gatherer_socket": row["gatherer_socket"],
        "gatherer_state": row["gatherer_state"], "gatherer_completed_at": row["gatherer_completed_at"],
        "manifest_path": row["manifest_path"], "manifest_sha256": row["manifest_sha256"],
        "manifest_bytes": row["manifest_bytes"], "writer_kind": row["writer_kind"],
        "writer_model": row["writer_model"], "writer_effort": row["writer_effort"],
        "writer_seconds": row["writer_seconds"], "actual_tokens": row["actual_tokens"],
        "writer_state": row["writer_state"], "writer_completed_at": row["writer_completed_at"],
        "generation_path": row["generation_path"], "generation_sha256": row["generation_sha256"],
        "publication_state": row["publication_state"], "published_at": row["published_at"],
        "failed_stage": row["failed_stage"], "error_code": row["error_code"],
        "error_detail": row["error_detail"], "coverage_status": row["coverage_status"],
        "is_partial": bool(row["is_partial"]), "coverage_detail": coverage_detail,
        "quota_refused": bool(row["quota_refused"]), "retry_eligible_at": row["retry_eligible_at"],
        "caller_session": row["caller_session"], "caller_runtime": row["caller_runtime"],
        "started_at": row["started_at"], "updated_at": row["updated_at"],
        "finished_at": row["finished_at"], "version": row["version"], "detail": detail,
        "operation_id": operation_id, "retry_eligibility": retry_eligibility,
        "keepUnder": detail.get("keepUnder", detail.get("keep_under", [])),
        "joined": detail.get("joined", []),
        "humanJoined": bool(detail.get("humanJoined", detail.get("human_joined", False))),
    }


def _read_permanent_questions(program_uuid: str) -> list[dict]:
    """The permanent question history from ``questions/<record_id>.json`` alone, newest answered first.

    Those files outlive ``reclaim_step``'s account-row deletion and ``prune_runs_step``'s run deletion, so this is the
    one place a reclaimed answer still reads. A corrupt record, or one failing its own stored checksum, is reported
    on its row, never dropped as if the question never existed.
    """
    import oc_view_cache  # Dynamic: tests and the App move ROOT at runtime; never bound at import.
    folder = Path(oc_view_cache.ROOT) / program_uuid / "questions"
    if not folder.is_dir():
        return []
    rows: list[dict] = []
    for path in sorted(folder.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict) or not all(
                isinstance(record.get(key), str) for key in ("runId", "question", "answer")):
            rows.append({"runId": path.stem, "program": program_uuid, "question": None, "answer": None,
                         "answeredAt": 0, "error": f"corrupt question record: {path.name}"})
            continue
        for field in ("sha256", "answerSha256", "answer_sha256"):
            stored = record.get(field)
            if isinstance(stored, str) and stored and stored.lower() != hashlib.sha256(
                    record["answer"].encode("utf-8")).hexdigest():
                record = {**record, "error": "checksum_mismatch"}
                break
        rows.append(record)
    rows.sort(key=lambda row: (_boom_answer_at(row.get("answeredAt")), str(row.get("runId") or "")), reverse=True)
    return rows


# @beacon[
#   id=engine-room@Room,
#   slice_labels=opc-room-api,opc-engine,opc-data-questions,opc-mail,
#   kind=ast,
#   comment=Canonical read-only Room questions over Meta facts, SQLite allocator policy and declaration-driven authority plus explicit writable close and hold commands. Program detail and listings share lifecycle pause revision and execution projections with accepted work and clock passes; health joins queue readings with close and release evidence, Room.resolve exposes canonical leg_id, and Store.reader never migrates. Every answer degrades fail-closed with coverage['store'] = restore_pending | restore_marker_corrupt while a Group N restore marker is unconsumed, and the mailbox questions (mail_pending, mail_get, mail_by_record, mail_asks, mail_inherited) are narrow, cursor-paged reads that never write; only Room.program adds messages_waiting and inherited_reviews; the Boom facade (resolve_boom_program, boom, boom_run, boom_runs) reads prog_boom_* strictly through Store.read_snapshot, projects retry eligibility and live owner/waiter witnesses, and fails closed with boom_migration_pending before migrated_v2_at.,
# ]
class Room:
    """One answer shape; queries never write, and command verbs explicitly open a writable store."""

    def __init__(self, store: Store, *, meta: Meta | None = None, seats: Seats | None = None,
                 door=None, clock=time.time):
        self.store, self.clock = store, clock
        self.seats = seats if seats is not None else Seats(store)
        self.meta = meta if meta is not None else Meta(store, clock=clock)
        self.door = door if door is not None else self.seats.door

    @classmethod
    def open(cls, path=None) -> Room:
        """Open the existing store strictly through Store.reader, without schema admission."""
        return cls(Store.reader(path))

    @classmethod
    def over(cls, store, *, meta=None, seats=None, door=None, clock=time.time) -> Room:
        """Reuse the caller's store and optional readers; Room itself still performs no writes."""
        return cls(store, meta=meta, seats=seats, door=door, clock=clock)

    @classmethod
    def open_commands(cls, path=None):
        """Only command entry points select Store.open; Room.open remains a strict reader."""
        return cls(Store.open(path))

    @contextmanager
    def _command(self):
        if getattr(self.store, "read_only", False):
            with Store.open(self.store.path) as store:
                yield Room(store, clock=self.clock, door=self.door)
        else:
            yield self

    def _decider(self, value, why=None):
        if value is not None:
            if not is_decider(value):
                raise ValueError("expected a typed close or hold decider")
            return value
        caller = calling_session()
        return make_decider("session", caller) if caller else make_decider("dan", why)

    # @beacon[
    #   id=engine-room@Room.close,
    #   slice_labels=opc-room-api,opc-engine,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Explicit writable command admitting a generation-keyed close through Meta and the injected Door under the same per-runtime cap. A reader is reopened for the command only; its query connection never migrates or writes.,
    # ]
    @_query
    def close(self, sid, *, mode="operator", why=None, decider=None, generation=None):
        """Admit or return the exact generation's durable close receipt."""
        sid = _sid(sid)
        close_state.card_close_mode(mode)
        told = self._decider(decider, why)
        with self._command() as command:
            if generation is None:
                view = command.meta.session(sid, index_only=True)
                identity = (view.assessment or {}).get("identity") or {}
                generation = identity.get("generation")
                if generation is None and sid.startswith("ses_"):
                    generation = 0
            command.meta.closes.door = command.door
            row = command.meta.closes.admit(sid, generation=generation, mode=mode, decider=told, now=command.clock())
            return command._answer(data=row)

    # @beacon[
    #   id=engine-room@Room.closes,
    #   slice_labels=opc-room-api,opc-engine,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Read durable close receipts with state session and release-stuck filters and opaque keyset paging. Missing schemas return an empty list without any ensure or native request.,
    # ]
    @_query
    def closes(self, *, state=None, session=None, release_stuck=False, limit=20, cursor=None):
        rows, more, token = close_state.list(self.store, state=state,
                                             session_id=_sid(session) if session else None,
                                             release_stuck=release_stuck, limit=limit, cursor=cursor)
        return self._answer(items=rows, more=more, cursor=token)

    # @beacon[
    #   id=engine-room@Room.hold,
    #   slice_labels=opc-room-api,opc-engine,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Forward the existing host hold protocol through the command Door and record its typed receipt; no second hold policy or read-path migration.,
    # ]
    @_query
    def hold(self, sid, *, ref, hold_class="stays", expiry=None, decider=None):
        sid, told = _sid(sid), self._decider(decider)
        with self._command() as command:
            answer = command.door.hold_session(sid, ref=ref, hold_class=hold_class, expiry=expiry, decider=told)
            command.meta.record_hold_command(sid, ref=ref, action="hold", answer=answer, decider=told)
            return command._answer(data=answer, error=None if answer.get("ok", True) else
                                   (answer.get("code") or "operation_failed", str(answer.get("error"))))

    # @beacon[
    #   id=engine-room@Room.release_hold,
    #   slice_labels=opc-room-api,opc-engine,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Forward the existing host release protocol with its typed decider and journal the result on an explicit writable command store; authority queries remain read-only.,
    # ]
    @_query
    def release_hold(self, sid, *, ref, decider=None):
        sid, told = _sid(sid), self._decider(decider)
        with self._command() as command:
            answer = command.door.release_session_hold(sid, ref=ref, decider=told)
            command.meta.record_hold_command(sid, ref=ref, action="release", answer=answer, decider=told)
            return command._answer(data=answer, error=None if answer.get("ok", True) else
                                   (answer.get("code") or "operation_failed", str(answer.get("error"))))

    def _answer(self, *, data=None, items=None, coverage=None, stale=(), more=False, cursor=None, error=None):
        raw = self.meta._coverage() if coverage is None else coverage
        cov, reasons = {"store": "ok"}, list(stale)
        # Fail-closed restore honesty (W2-A §6.7, I4): a marker still on disk means the facts being read may have been
        # taken across a Group N restore boundary. Reading it is read-only; nothing here consumes or quarantines it.
        marker_state = self.store.restore_marker_state()
        if marker_state is not None:
            cov["store"] = marker_state
            reasons.append(f"store: {marker_state}")
            if error is None:
                error = ("unknown_coverage", f"store: {marker_state}")
        for source, entry in raw.items():
            if source == "store" and marker_state is not None:
                continue
            state = coverage_state(entry) if isinstance(entry, dict) else str(entry)
            cov[source] = state or "unknown"
            if state in ("silent", "stale", "not_indexed", "not_offered", "unknown", "unnoted", "absent") or (
                    isinstance(entry, dict) and entry.get("incomplete")):
                reasons.append(f"{source}: {format_coverage(entry)}")
        code, message = error if error else (None, None)
        return {"ok": code in (None, "unknown_coverage"), "as_of": float(self.clock()), "coverage": cov,
                "stale": list(dict.fromkeys(reasons)), "data": data, "items": items, "has_more": bool(more),
                "next_cursor": cursor, "error": {"code": code, "message": message} if code else None}

    def _standing(self, *, role=None, session=None):
        """The explicitly permitted standing-tenure read, including stores with no standing schema."""
        if not self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_tenures'"):
            return []
        where, args = [], []
        if role is not None:
            where.append("role=?")
            args.append(role)
        if session is not None:
            where.append("session=?")
            args.append(session)
        return [dict(r) for r in self.store.read(
            "SELECT * FROM seats_tenures" + (" WHERE " + " AND ".join(where) if where else "")
             + " ORDER BY number DESC", args)]

    def _table_rows(self, table, where="", args=()):
        """Read an explicitly owned standing or engine table only if its schema is already present."""
        if not self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)):
            return []
        return [dict(r) for r in self.store.read(f"SELECT * FROM {table}" + (" WHERE " + where if where else ""), args)]

    def _has_table(self, name: str) -> bool:
        """Whether an established table exists, without any admission step: the probe the mailbox questions use."""
        return bool(self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))

    def _standing_holder(self, role):
        """Read the open standing declaration, honoring elected fallbacks without Seats.ensure."""
        decl = self.seats.roles.roles[role]
        current = next((r for r in self._standing(role=role) if r["ended_at"] is None), None)
        fallback = ELECT_FALLBACK.get(decl.elect) if decl.how == "elected" else None
        if current is None and fallback:
            current = next((r for r in self._standing(role=fallback) if r["ended_at"] is None), None)
        return current

    def _role_name(self, scope, role="conductor"):
        """Resolve a standing name or the manager declaration using the same read-only health projection."""
        name = str(scope or "").removeprefix("role:").lower() or role.lower()
        if name == "manager" and name not in self.seats.roles.roles:
            declaration = self.seats.roles.addresses.get("manager")
            if declaration is None:
                raise ValueError("manager is not declared")
            first, fallback = ADDRESS_RULES[declaration.rule]
            roles = (self.health().get("data") or {}).get("roles") or {}
            name = first if (roles.get(first) or {}).get("state") in ("covering", "starting") else fallback
        if name not in self.seats.roles.roles:
            raise ValueError(f"no standing role {name!r} is declared")
        return name

    # @beacon[
    #   id=engine-room@Room.me,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read the calling process's canonical session, address, role, program, socket, lifetime class, and lifecycle from the index (or source with fresh=True); returns not_found when no calling session env var is set.,
    # ]
    @_query
    def me(self, *, env=None, fresh: bool = False, index_only: bool | None = None) -> dict:
        """Read the caller from the index by default, or from its source when fresh is explicitly requested."""
        index_only = not fresh if index_only is None else index_only
        _modes(fresh, index_only)
        sid = (calling_session() if env is None else
               next((env.get(k) for k in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID",
                                          "OPENCODE_SESSION_ID") if env.get(k)), None))
        if not sid:
            return self._answer(error=("not_found", "this process names no calling session"))
        answer = self.session(sid, fresh=fresh, index_only=index_only)
        if answer["data"] is None:
            return answer
        s = answer["data"]
        held = next((r for r in self._standing(session=sid) if r["ended_at"] is None), None)
        address = (f"role:{held['role']}" if held else f"socket:{s['socket']}" if s["socket"] else
                   f"program:{s['program']}" if s["role"] == "conductor" and s["program"] else f"session:{sid}")
        answer["data"] = {"session": sid, "backend": s["backend"], "address": address,
                          **{k: s[k] for k in ("program", "socket", "lifetime_class", "state", "phase")},
                          "role": held["role"] if held else s["role"]}
        return answer

    # @beacon[
    #   id=engine-room@Room.resolve,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Resolve any logical or concrete address (manager, role:*, program:*, conductor:*, socket:*, session:*, or AP/UUID handle) into canonical status, holder, lifecycle, and coverage without writes.,
    # ]
    @_query
    def resolve(self, address: str, *, fresh: bool = False, index_only: bool = False,
                fallback_program: str | None = None) -> dict:
        _modes(fresh, index_only)
        if not str(address or "").strip():
            raise ValueError("address must not be empty")
        text = str(address).strip().strip("`'\"")
        low = text.lower()
        if low in ("manager", *self.seats.roles.roles) or low.startswith("role:"):
            role = self._role_name(low)
            held = self._standing_holder(role)
            coverage = self.meta._coverage()
            view = self.meta.session(held["session"], fresh=fresh, index_only=index_only) if held else None
            state, ph = (view.lifecycle_state, view.phase) if view else (None, None)
            status = "unknown" if view and state is None else "live" if held else "unheld"
            data = {"address": address, "canonical": f"role:{role}", "kind": "role", "status": status,
                    "session": held["session"] if held else None, "state": state or "unknown",
                    "phase": ph or "unknown", "role": role, "program": None, "socket": None,
                    "leg_id": None,
                    "redirect": f"{address} → role:{role}" if low == "manager" else None,
                    "reason": "holder lifecycle is unknown" if status == "unknown" else "" if held else
                    f"nobody holds the {role}", "state_at": view.state_at if view else None,
                    "state_source": view.state_source if view else None, "end_reason": view.end_reason if view else None}
            if held:
                data.update(number=held["number"], backend=held["backend"], page=held["page"], since=held["started_at"])
            return self._answer(data=data, coverage=view.coverage if view else coverage,
                                error=("unknown_coverage", data["reason"]) if status == "unknown" else
                                ("not_found", data["reason"]) if not held else None)
        if low not in ("manager", *self.seats.roles.roles) and not low.startswith("role:"):
            if low.startswith("session:") or text.startswith(("cc-", "ses_", "agy-")):
                _sid(text)
            else:
                _handle(text.split(":", 1)[1] if low.startswith(("program:", "conductor:", "socket:")) else text)
        resolved = self.seats.resolve(address, meta=self.meta, fresh=fresh, index_only=index_only,
                                      fallback_program=fallback_program)
        coverage = self.meta._coverage()
        state, phase = resolved.holder_state, resolved.holder_phase
        # A standing tenure names its holder independently of the runtime's liveness.
        if resolved.kind == "role" and resolved.session:
            view = self.meta.session(resolved.session, fresh=fresh, index_only=index_only)
            coverage = view.coverage
            state, phase = view.lifecycle_state, view.phase
        elif fresh and resolved.session:
            # The resolver's selected evidence was read now; do not relabel it using an old silent cursor.
            coverage = {**coverage, rules.backend_of(resolved.session): {"state": "ok", "fresh": True}}
        data = {"address": address, "canonical": resolved.canonical, "kind": resolved.kind,
                "status": resolved.status.value, "session": resolved.session, "state": state or "unknown",
                "phase": phase or "unknown", "role": resolved.role, "program": resolved.program,
                "socket": resolved.socket, "leg_id": resolved.leg_id,
                "redirect": resolved.redirect, "reason": resolved.reason,
                "state_at": resolved.holder_state_at, "state_source": resolved.holder_state_source,
                "end_reason": resolved.end_reason}
        if resolved.holder:
            data.update(number=resolved.holder.number, backend=resolved.holder.backend,
                        page=resolved.holder.page, since=resolved.holder.started_at)
        if resolved.status == ResolveStatus.UNKNOWN or (
                resolved.kind == "role" and resolved.session and state is None):
            return self._answer(data=data, coverage=coverage, stale=[resolved.reason or "holder lifecycle is unknown"],
                                error=("unknown_coverage", resolved.reason or "holder lifecycle is unknown"))
        if resolved.status in (ResolveStatus.NO_ROW, ResolveStatus.UNHELD):
            return self._answer(data=data, coverage=coverage, error=("not_found", resolved.reason))
        return self._answer(data=data, coverage=coverage)

    # @beacon[
    #   id=engine-room@Room.program,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read one program's canonical ProgramView, acting Conductor holder, open legs, and optional paged sessions (index-only, cold, fresh, or History-inclusive) with explicit coverage and stale reasons.,
    # ]
    @_query
    def program(self, handle: str, *, sessions: bool = False, running: bool = False,
                state: str | None = None, limit: int = 20,
                cursor: str | None = None, fresh: bool = False, index_only: bool = False,
                include_history: bool = False) -> dict:
        _modes(fresh, index_only)
        _limit(limit)
        p = _handle(handle)
        view = self.meta.program(p, fresh=fresh, index_only=index_only, sessions=sessions)
        reading = rules.acting_conductor(view)
        data = _program_data(view)
        allocator = self.allocator(p)
        data.update(allocator=allocator["data"] if allocator["ok"] and not allocator["error"] else None,
                    work_facts=view.work_facts, clock_passes=view.clock_passes, records=view.records)
        # Additive mailbox projections (W2-A §6.7): only this detail answer carries them (Room.programs() rows keep
        # their exact key set), and they are read-only counts plus the overdue ids a Manager acts on.
        messages_waiting = {"count": 0, "overdue": 0, "overdue_ids": []}
        inherited_reviews = {"open": 0}
        if self._has_table("msg_messages"):
            now = float(self.clock())
            pending_rows = self.store.read(
                'SELECT id, "when", sender, created_at, not_before FROM msg_messages '
                "WHERE program = ? AND state IN ('pending', 'delivering', 'uncertain', 'held') ORDER BY id",
                (p,),
            )
            overdue_ids = []
            for r in pending_rows:
                base_ts = max(float(r["created_at"]), float(r["not_before"])) if r["not_before"] is not None \
                    else float(r["created_at"])
                if r["when"] == "now" and r["sender"] in _OVERDUE_SENDERS and (now - base_ts) > _OVERDUE_NOW_S:
                    overdue_ids.append(f"M-{r['id']}")
            messages_waiting = {"count": len(pending_rows), "overdue": len(overdue_ids),
                                "overdue_ids": overdue_ids[:20]}
            if self._has_table("msg_handover_obligations"):
                open_n = int(self.store.read(
                    "SELECT COUNT(*) FROM msg_handover_obligations o JOIN msg_messages m ON m.id = o.message "
                    "WHERE m.program = ? AND o.state = 'open'",
                    (p,),
                )[0][0])
                inherited_reviews = {"open": open_n}
        data.update(messages_waiting=messages_waiting, inherited_reviews=inherited_reviews)
        items, more, next_cursor, session_stale = None, False, None, []
        if data["allocator"] is None:
            session_stale.append("allocator: " + (allocator.get("error") or {}).get("message", "unknown coverage"))
        if sessions:
            if fresh or include_history or (
                    not index_only and coverage_state(view.coverage.get("index")) == "not_indexed"):
                # Meta already read these rows, including cold members and History-pruned workers.
                rows = []
                for s in view.session_views:
                    if fresh and s.end_reason != "trimmed":
                        # A linked indexed member may not be in a backend's program selection. Preserve the
                        # explicit fresh read for it, but never ask a live backend to rediscover a History prune.
                        try:
                            s = self.meta.session(s.id, fresh=True)
                        except NoSuchSession:
                            s = self.meta.session(s.id, index_only=True)
                    r = {**_session_data(s), "program": p}
                    if r["state"] == "unknown":
                        session_stale.append(f"{s.id}: session lifecycle is unknown")
                    rows.append(r)
                rows.sort(key=lambda r: (r.get("recency") or r.get("created") or 0, r["id"]), reverse=True)
                if state is not None:
                    rows = [r for r in rows if r["state"] == state]
                if running:
                    rows = [r for r in rows if r["state"] in ("starting", "open")
                            and r["phase"] in session_card.LIVE_PHASES]
                key = _uncursor(f"program:{p}", cursor)
                if key is not None:
                    rows = [r for r in rows if [r.get("recency") or r.get("created") or 0, r["id"]] < key]
                more, items = len(rows) > limit, rows[:limit]
                if more:
                    r = items[-1]
                    next_cursor = _cursor(f"program:{p}", [r.get("recency") or r.get("created") or 0, r["id"]])
            else:
                page = self.sessions(program=p, running=running, state=state, limit=limit, cursor=cursor)
                if not page["ok"]:
                    return page
                items, more, next_cursor = page["items"], page["has_more"], page["next_cursor"]
        unknown = reading.status.value == "unknown"
        return self._answer(data=data, items=items, coverage=view.coverage, more=more, cursor=next_cursor,
                            stale=[*session_stale, *([reading.why] if unknown else [])],
                            error=("unknown_coverage", reading.why) if unknown else None)

    # @beacon[
    #   id=engine-room@allocator,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Read policy plus global and program look closures through posture's shared meter mapping including OpenRouter cash caps, retaining exact provenance and versions. Unknown meters, unreadable storage or validation failure return unknown coverage without a fallback.,
    # ]
    def allocator(self, program: str | None) -> dict:
        """Read policy and look closures only from admitted storage; programless work uses the global look."""
        from .alloc import CoverageError, canonical_program, present, read_look, read_policy
        try:
            p = canonical_program(program) if program else None
        except ValueError as error:
            return self._answer(coverage={}, error=("invalid_argument", str(error)))
        try:
            if not present(self.store):
                raise CoverageError("allocator tables are not present")
            policy = read_policy(self.store, p) if p else None
            global_look, program_look = read_look(self.store, p)
            from oc_posture import METER_FAMILIES
            from oc_seat_posture import neon_validation_closed
            neon = neon_validation_closed()
            where = {}
            for family in (policy or {}).get("closed_families", []):
                where.setdefault(family, []).append("policy")
            look_closed, looks = set(), [r for r in (global_look, program_look) if r is not None]
            for look in looks:
                for account in set(look["hard_accounts"]) | set(look["closed_routes"]):
                    meter = str(account).split(":", 1)[0]
                    family = METER_FAMILIES.get(meter)
                    if family is None:
                        raise CoverageError(f"unknown allocator meter account: {account}")
                    look_closed.add(family)
                    label = f"look:{look['scope']}"
                    if label not in where.setdefault(family, []):
                        where[family].append(label)
            if neon:
                where.setdefault("neon", []).append("neon_validation")
            data = {"program": p, "state": (policy or {}).get("state", "active"),
                    "closed_families": sorted(where), "closed_sources": {k: where[k] for k in sorted(where)},
                    "policy_closed": (policy or {}).get("closed_families", []), "look_closed": sorted(look_closed),
                    "neon_validation_closed": neon, "role_seats": (policy or {}).get("role_seats", {}),
                    "extra_seats": (policy or {}).get("extra_seats", []), "lines_cap": (policy or {}).get("lines_cap"),
                    "line_summary": (policy or {}).get("line_summary"),
                    "look_at": max((r["look_at"] for r in looks), default=None),
                    "look_versions": {r["scope"]: r["version"] for r in looks},
                    **{k: (policy or {}).get(k) for k in ("source", "updated_by", "updated_at")},
                    "policy_version": (policy or {}).get("version")}
            return self._answer(data=data, coverage={"allocator": "ok"})
        except Exception as error:  # A failed validation is unknown authority, never an empty closure.
            answer = self._answer(data=None, coverage={"allocator": "unknown"},
                                  stale=[f"allocator: {error}"], error=("unknown_coverage", str(error)))
            answer["ok"] = False
            return answer

    # @beacon[
    #   id=engine-room@Room.programs,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Page indexed canonical ProgramViews in running-first handle order with status kind and sealed filters; strict index-only reads and opaque keyset cursors never trigger a cold fallback.,
    # ]
    @_query
    def programs(self, *, running: bool = False, status: str | None = None, kind: str | None = None,
                 include_sealed: bool = False, limit: int = 20, cursor: str | None = None,
                 index_only: bool = True) -> dict:
        """List indexed programs with the same execution bundle as program detail."""
        _limit(limit)
        if not index_only:
            raise ValueError("programs is strictly index_only")
        if status is not None and status not in ("sealed", "paused", "running", "halted", "done", "UNKNOWN"):
            raise ValueError("invalid program status")
        if kind is not None and kind not in ("full", "quick"):
            raise ValueError("kind must be full or quick")
        views = self.meta.programs()
        coverage = views[0].coverage if views else self.meta._listing(self.meta._coverage())
        if not index.present(self.store):
            coverage = {**coverage, "index": {"state": "absent", "why": "the keeper's Meta step has not run"}}
        rows = [_program_data(v) for v in views if
                (include_sealed or status == "sealed" or v.status != "sealed")
                and (not running or v.status == "running") and (status is None or v.status == status)
                and (kind is None or v.kind == kind)]
        rows.sort(key=lambda r: (r["status"] != "running", r["program"]))
        key = _uncursor("programs", cursor)
        if key is not None:
            if not (isinstance(key, list) and len(key) == 2 and isinstance(key[0], bool) and isinstance(key[1], str)):
                raise ValueError("invalid programs cursor")
            rows = [r for r in rows if [r["status"] != "running", r["program"]] > key]
        more, items = len(rows) > limit, rows[:limit]
        return self._answer(items=items, coverage=coverage, more=more,
                            cursor=_cursor("programs", [items[-1]["status"] != "running", items[-1]["program"]])
                            if more else None)

    # @beacon[
    #   id=engine-room@Room.holder,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read the current holder of a program or standing role through a single program read or Room.resolve, returning canonical status, session, tenure number, backend, lifecycle, and reason.,
    # ]
    @_query
    def holder(self, target: str, *, fresh: bool = False, index_only: bool = False) -> dict:
        # A qualified program holder needs only one program read, not resolution followed by a second fresh walk.
        if str(target).lower().startswith(("program:", "conductor:")):
            p = _handle(str(target).split(":", 1)[1])
            answer = self.program(p, fresh=fresh, index_only=index_only)
            if answer["data"] is not None:
                d = answer["data"]["holder"]
                answer["data"] = {"target": target, "canonical": f"program:{p}",
                                  **{k: d.get(k) for k in ("status", "session", "number", "backend", "state",
                                                          "phase", "page", "since")},
                                  "reason": d["why"]}
            return answer
        answer = self.resolve(target, fresh=fresh, index_only=index_only)
        if answer["data"] is None:
            return answer
        d = answer["data"]
        if d["kind"] == "program":
            page = self.program(d["program"], fresh=fresh, index_only=index_only)
            if page["data"] is not None:
                h = page["data"]["holder"]
                answer = page
                d = {**d, **h}
        answer["data"] = {"target": target, **{k: d.get(k) for k in (
            "canonical", "status", "session", "number", "backend", "state", "phase", "page", "since", "reason")}}
        answer["data"]["backend"] = d.get("backend") or (
            rules.backend_of(d["session"]) if d.get("session") else None)
        answer["data"]["reason"] = d.get("reason") or d.get("why") or ""
        return answer

    # @beacon[
    #   id=engine-room@Room.tenures,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Page tenure history in descending number order for a standing role (seats_tenures joined with Meta lifecycle) or a program (live plus archived registry tenures with canonical lifecycle).,
    # ]
    @_query
    def tenures(self, scope: str, *, limit: int = 20, cursor: str | None = None,
                index_only: bool = False) -> dict:
        _limit(limit)
        role = str(scope).removeprefix("role:").lower()
        coverage = None
        if role == "manager":
            role = self._role_name(role)
        if role in self.seats.roles.roles:
            rows = self._standing(role=role)
            views = self.meta.sessions([r["session"] for r in rows])
            rows = [{**r, "state": views[r["session"]].lifecycle_state or "unknown",
                     "phase": views[r["session"]].phase} for r in rows]
            key_kind = f"tenures:role:{role}"
        else:
            p = _handle(str(scope).removeprefix("program:").removeprefix("conductor:"))
            view = self.meta.program(p, index_only=index_only)
            coverage = view.coverage
            rows = [{**t, "registry_state": t.get("state"), "state": t.get("lifecycle_state") or "unknown",
                     "phase": t.get("phase") or "unknown", "backend": rules.backend_of(t.get("session") or "")}
                    for t in sorted(view.tenures, key=lambda t: int(t.get("number") or 0), reverse=True)]
            key_kind = f"tenures:{p}"
        key = _uncursor(key_kind, cursor)
        if key is not None:
            if not isinstance(key, int):
                raise ValueError("invalid tenure cursor")
            rows = [r for r in rows if int(r["number"]) < key]
        more, items = len(rows) > limit, rows[:limit]
        return self._answer(items=items, coverage=coverage, more=more,
                            cursor=_cursor(key_kind, items[-1]["number"]) if more else None)

    # @beacon[
    #   id=engine-room@Room.session,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read one prefixed session (cc-, ses_, agy-) from Meta (indexed, cold, or fresh=True) with canonical lifecycle, phase, assessment, and unknown_coverage error when lifecycle or card is unknown.,
    # ]
    @_query
    def session(self, sid: str, *, fresh: bool = False, index_only: bool = False) -> dict:
        _modes(fresh, index_only)
        view = self.meta.session(_sid(sid), fresh=fresh, index_only=index_only)
        data = _session_data(view)
        unknown = data["state"] == "unknown"
        return self._answer(data=data, coverage=view.coverage,
                            stale=["session lifecycle or card is unknown"] if unknown else (),
                            error=("unknown_coverage", "session lifecycle is unknown") if unknown else None)

    # @beacon[
    #   id=engine-room@Room.sessions,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Page indexed sessions through live lifecycle projections with optional any-generation release-stuck filtering. Ended scans stored closed and ended rows for A1 reclassification; archived and fresh socket loss stay concrete and filtered keyset pages retain exact order.,
    # ]
    @_query
    def sessions(self, *, running: bool = False, program: str | None = None, kind: str | None = None,
                 state: str | None = None, lifetime_class: str | None = None, backend: str | None = None,
                 release_stuck: bool = False, limit: int = 20, cursor: str | None = None) -> dict:
        """Page projected lifecycle and optional durable release facts without writing the index."""
        _limit(limit)
        if state is not None and state not in (*rules.SESSION_STATES, "unknown"):
            raise ValueError("state must be starting, open, closed, ended or unknown")
        if backend is not None and backend not in ("claude", "opencode", "antigravity"):
            raise ValueError("backend must be claude, opencode or antigravity")
        if lifetime_class is not None and lifetime_class not in (*session_card.LIFETIME_CLASSES, "unknown"):
            raise ValueError("invalid lifetime class")
        if program is not None:
            program = _handle(program)
        coverage = self.meta._listing(self.meta._coverage())
        if running and state not in (None, "starting", "open"):
            return self._answer(items=[], coverage=coverage)
        rows, after = [], cursor
        stuck_ids = close_state.release_stuck_sessions(self.store) if release_stuck else None
        # Running and concrete states exclude unknown evidence, even when a stored state was retained.
        while len(rows) <= limit:
            batch = index.sessions(self.store, program=program, state=(("starting", "open") if state is None else state)
                                   if running else (
                None if state == "unknown" else ("closed", "ended") if state == "ended" else state),
                kind=kind, lifetime_class=(
                None if lifetime_class == "unknown" else lifetime_class), backend=backend, limit=limit + 1, cursor=after)
            if not batch:
                break
            for row in batch:
                if stuck_ids is not None and row["id"] not in stuck_ids:
                    continue
                entry = coverage.get(row["backend"])
                projected = rules.session_state((row.get("facts") or {}).get("card1"),
                                                archived=bool(row.get("archived")),
                                                fresh_socket_gone=row.get("end_reason") == "fresh_socket_gone")[0]
                unknown = coverage_state(entry) in ("silent", "not_offered") or projected is None
                watched = (row.get("facts") or {}).get("watched", 0)
                ph = "unknown" if unknown else session_card.effective_phase(
                    (row.get("facts") or {}).get("card1"), watched_count=watched)
                if running and (unknown or ph not in session_card.LIVE_PHASES):
                    continue
                if state == "unknown" and not unknown:
                    continue
                if state in rules.SESSION_STATES and (unknown or projected != state):
                    continue
                if lifetime_class == "unknown" and row.get("lifetime_class") is not None:
                    continue
                rows.append(row)
                if len(rows) > limit:
                    break
            if len(rows) > limit or len(batch) < limit + 1:
                break
            after = index.session_cursor(batch[-1])
        more = len(rows) > limit
        selected = rows[:limit]
        views = self.meta.sessions([r["id"] for r in selected])
        items = [_session_data(views[r["id"]]) for r in selected]
        return self._answer(items=items, coverage=coverage, more=more,
                            cursor=index.session_cursor(selected[-1]) if more else None)

    # @beacon[
    #   id=engine-room@Room.holds,
    #   slice_labels=opc-room-api,opc-engine,opc-addressing,
    #   kind=ast,
    #   comment=Read program or declared standing authority without writes or YAML fallback; definitive false is a successful query and unread coverage returns ok None. Manager resolution follows declaration-driven SQL health rather than Seats.ensure paths.,
    # ]
    @_query
    def holds(self, scope: str, *, session: str | None = None, role: str = "conductor",
              fresh: bool = False, index_only: bool = False) -> dict:
        """Check holder authority; an unread store never authorizes a mutation."""
        _modes(fresh, index_only)
        caller = session if session is not None else calling_session()
        if not caller:
            raise ValueError("session is required when this process names no calling session")
        sid = _sid(caller)
        data = {"ok": None, "scope": "", "role": role, "session": sid, "holder_session": None,
                "holder_number": None, "ended_reason": None, "coverage": {}, "refusal": None}
        coverage = {"store": "silent"}
        try:
            coverage = self.meta._coverage()
            text = str(scope or "").strip()
            low = text.lower()
            if not text or low.startswith("role:") or low in ("manager", *self.seats.roles.roles):
                name = self._role_name(low, role)
                data.update(scope=f"role:{name}", role=name)
                if not self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_tenures'"):
                    return self._holds_unknown(data, coverage, "standing tenures table not present")
                rows = self._standing(role=name)
                current = self._standing_holder(name)
                mine = next((r for r in rows if r["session"] == sid), None)
                if mine is None and current and current["role"] != name:
                    mine = next((r for r in self._standing(role=current["role"]) if r["session"] == sid), None)
                hold = Hold(name, sid, Tenure(**mine) if mine else None, Tenure(**current) if current else None)
                data.update(ok=hold.ok, holder_session=current["session"] if current else None,
                            holder_number=current["number"] if current else None,
                            ended_reason=None if hold.ok else (mine.get("ending") if mine else
                                                               "not_holder" if current else "unheld"),
                            refusal=hold.refusal)
            else:
                if role != "conductor":
                    raise ValueError("program scopes check the conductor role")
                p = _handle(text.removeprefix("program:"))
                data["scope"] = f"program:{p}"
                view = self.meta.program(p, fresh=fresh, index_only=index_only)
                coverage = view.coverage
                reading = rules.acting_conductor(view)
                holder = reading.tenure
                number = holder.get("number") if holder else None
                if reading.status == rules.ConductorStatus.UNKNOWN:
                    data["refusal"] = f"holder authority unknown for {p}: {reading.why}"
                    return self._holds_unknown(data, coverage, reading.why)
                data.update(holder_session=holder.get("session") if holder else None, holder_number=number)
                if reading.status == rules.ConductorStatus.SEALED:
                    data.update(ok=False, ended_reason="sealed", refusal=f"Program {p} is sealed; end your turn.")
                elif holder and holder.get("session") == sid:
                    data["ok"] = True
                elif holder and any(t.get("session") == sid and int(t.get("number") or 0) < int(number or 0)
                                    for t in view.tenures):
                    data.update(ok=False, ended_reason="handed_over",
                                refusal=f"You are retired: Conductor -{number:03d} holds {p}; end your turn.")
                elif reading.status == rules.ConductorStatus.NOT_LIVE:
                    data.update(ok=False, ended_reason="not_live",
                                refusal=f"Conductor authority is not live for {p} ({reading.why}); nothing changed.")
                elif reading.status == rules.ConductorStatus.NO_ROW:
                    data.update(ok=False, ended_reason="unheld", refusal=f"No Conductor holds {p}; nothing changed.")
                else:
                    data.update(ok=False, ended_reason="not_holder",
                                refusal=f"You do not hold Conductor for {p} (Conductor -{number:03d} holds {p}); nothing changed.")
            answer = self._answer(data=data, coverage=coverage)
            data["coverage"] = dict(answer["coverage"])
            return answer
        except (StoreError, sqlite3.Error, OSError) as error:
            return self._holds_unknown(data, {"store": "silent"}, str(error))

    def _holds_unknown(self, data, coverage, why):
        data.update(ok=None, holder_session=None, holder_number=None, ended_reason=None)
        data["refusal"] = data["refusal"] or f"holder authority unknown: {why}"
        answer = self._answer(data=data, coverage=coverage, stale=[why], error=("unknown_coverage", why))
        data["coverage"] = dict(answer["coverage"])
        return answer

    def _role_health(self, role, keeper, now):
        """Project standing SQL through pure queue readings, with no schema or holder admission calls."""
        decl = self.seats.roles.roles[role]
        holder = self._standing_holder(role)
        result = {"role": role, "state": "unknown", "overdue_kind": None,
                  "reason": "the keeper heartbeat is missing or stale", "holder_exists": holder is not None,
                  "resumable_holder": None, "holder": holder, "facts": {}}
        if not keeper["present"] or keeper["stale"]:
            return result
        if holder is None:
            result.update(state="unknown" if decl.how == "adopted" else "stopped",
                          reason=f"no {role} has been adopted" if decl.how == "adopted" else f"nobody holds the {role}")
            return result
        live = self.meta.holder_live(holder["session"])
        result["resumable_holder"] = live
        result["facts"]["alive"] = live
        if live is not True:
            result.update(state="overdue" if live is False else "unknown",
                          overdue_kind="holder_gone" if live is False else None,
                          reason="holder lifecycle is ended" if live is False else "holder lifecycle is unknown")
            return result
        facts = result["facts"]
        if holder["role"] != role:
            facts["through"] = holder["role"]
        kinds = {d.kind: d for d in decl.duties}
        late, unknown = None, None
        duties = {r["duty"]: r for r in self._table_rows("seats_duties", "role=?", (role,))}
        if "nudge" in kinds or "batch" in kinds:
            batch = duties.get("batch") or {}
            doc = {"items": {str(r["n"]): json.loads(r["body"])
                             for r in self._table_rows("seats_items", "role=?", (role,))},
                   "batches": {r["id"]: json.loads(r["body"])
                               for r in self._table_rows("seats_batches", "role=?", (role,))},
                   "window": {**json.loads(batch.get("detail") or "{}"), "due_at": batch["due_at"]}
                   if batch.get("due_at") is not None else None}
            open_items = queue.open_items(doc)
            out = [b["id"] for b in doc["batches"].values() if b.get("state") in queue.OUT]
            due = queue.due(doc)
            facts.update(open=sum(r.get("state") != "new" for r in open_items),
                         unhandled=sum(r.get("state") == "new" for r in open_items),
                         due_at=due, out=out[0] if out else None)
            nudge = kinds.get("nudge")
            if nudge and getattr(nudge, "gates_coverage", True) and nudge.after:
                stale = [r for r in open_items if r.get("state") == "new"
                         and now - float(r.get("at") or now) > nudge.after]
                if stale:
                    late = f"item {stale[0]['n']} waits for its disposition"
            if late is None and "batch" in kinds and due is not None and now > due + LATE_AFTER and not out:
                late = "a due batch has not gone out"
        for duty in decl.duties:
            if duty.kind != "wake":
                continue
            row = duties.get(duty.name) or {}
            due = row.get("due_at")
            facts.update(last_done_at=row.get("last_done_at"), next_due_at=due, duty=duty.name)
            if due is None and now > holder["started_at"] + (duty.every or 0) + LATE_AFTER:
                unknown = f"the {duty.name} duty has no recorded due time"
            elif late is None and due is not None and now > due + LATE_AFTER and (row.get("last_done_at") or 0) < due:
                late = f"the {duty.name} duty was missed"
        if late:
            result.update(state="overdue", overdue_kind="duty_late", reason=late)
        elif unknown:
            result.update(state="unknown", reason=unknown)
        elif decl.how == "held" and now - holder["started_at"] <= (decl.grace or 0):
            result.update(state="starting", reason=f"{holder['title']} is within its first-wake grace")
        else:
            result.update(state="covering", reason=f"{holder['title']} holds the {role}")
        return result

    # @beacon[
    #   id=engine-room@Room.health,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read keeper standing duty watch backlog and durable close and release health without ensure or native calls. Preserve exact list-shaped stuck receipts and the single terminating slot count; absent active witnesses or keeper state stay unknown and known faults are never green.,
    # ]
    @_query
    def health(self) -> dict:
        """Read current store health without ensure, migrations, host RPCs or a second liveness oracle."""
        now = float(self.clock())
        rows = self._table_rows("engine_heartbeat", "id=1")
        beat = rows[0] if rows else {}
        at = max(float(beat.get("started_at") or 0), float(beat.get("ended_at") or 0)) if rows else None
        keeper = {"present": bool(rows), "pass": beat.get("pass"), "started_at": beat.get("started_at"),
                  "ended_at": beat.get("ended_at"), "at": at, "age_s": now - at if at is not None else None,
                  "stale": at is None or now - at > STALE_AFTER,
                  "errors": json.loads(beat["errors"]) if beat.get("errors") else {}}
        roles = {name: self._role_health(name, keeper, now) for name in self.seats.roles.roles}
        closes = self.meta.close_health()
        durability = closes["host_durability"]
        degraded = (bool(keeper["errors"]) or any(r["state"] == "overdue" for r in roles.values())
                    or bool(closes["close_stuck"] or closes["release_stuck"])
                    or durability["status"] in ("degraded", "unhealthy"))
        unknown = (not keeper["present"] or keeper["stale"] or any(r["state"] == "unknown" for r in roles.values())
                   or (durability["status"] == "unknown" and bool(durability["unhealthy"])))
        data = {"status": "degraded" if degraded else "unknown" if unknown else "ok",
                "keeper": keeper, "roles": roles, "watch_backlog": self.meta.reaping(now=now), "closes": closes}
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.socket,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read one Workflowy socket's program, leg status, and keyset-paged attributed sessions (newest first) from Meta (indexed, cold, or fresh=True).,
    # ]
    @_query
    def socket(self, handle: str, *, limit: int = 20, cursor: str | None = None,
               fresh: bool = False, index_only: bool = False) -> dict:
        _modes(fresh, index_only)
        _limit(limit)
        view = self.meta.socket(_handle(handle), fresh=fresh, index_only=index_only)
        kind = f"socket:{view.handle}"
        key = _uncursor(kind, cursor)
        rows = sorted(view.sessions, key=lambda s: (s.started or 0, s.id), reverse=True)
        if key is not None:
            rows = [s for s in rows if [s.started or 0, s.id] < key]
        more, selected = len(rows) > limit, rows[:limit]
        items = [{"id": s.id, "backend": s.backend, "kind": s.kind, "created": s.started,
                  "state": s.lifecycle_state or "unknown", "phase": s.phase, "lifetime_class": s.lifetime_class,
                  "state_at": s.state_at, "state_source": s.state_source, "end_reason": s.end_reason} for s in selected]
        return self._answer(data={"socket": view.handle, "program": view.program, "leg": view.leg,
                                  "line": view.line, "status": str(view.status).lower(), "sessions": items},
                            items=items, coverage=view.coverage, more=more,
                            cursor=_cursor(kind, [selected[-1].started or 0, selected[-1].id]) if more else None)

    # @beacon[
    #   id=engine-room@Room.turns,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Page one session's conversation turns through the sole oc_claude_view.conversation reader (supporting last, around, grep, cursor, original, and opt-in body/tool_bodies); returns copy_unavailable on missing copies.,
    # ]
    @_query
    def turns(self, sid: str, *, last: int = 20, around: str | None = None, grep: str | None = None,
              body: bool = False, include_tool_bodies: bool = False, tool_name_filter: str | None = None,
              original: bool = False, limit: int = 20, cursor: str | None = None) -> dict:
        from oc_claude_view import CopyUnavailable, conversation
        from oc_client import msg_text, msg_created, msg_type
        sid = _sid(sid)
        _limit(limit)
        _limit(last)
        key = _uncursor(f"turns:{sid}", cursor)
        try:
            copy = conversation(sid, original=original, include_tool_bodies=include_tool_bodies,
                                tool_name_filter=tool_name_filter)
        except CopyUnavailable as error:
            coverage = self.meta._coverage()
            silent = coverage_state(coverage.get(rules.backend_of(sid))) in ("silent", "not_offered")
            return self._answer(data={"session": sid, "backend_unreachable": silent},
                                coverage=coverage, stale=[str(error)], error=("copy_unavailable", str(error)))
        messages = copy["messages"]
        rows = [(n, m, msg_text(m)) for n, m in enumerate(messages)]
        if grep is not None:
            rows = [r for r in rows if grep.casefold() in r[2].casefold()]
        count = limit if last == 20 else min(last, limit)
        end = len(rows)
        if around is not None and key is None:
            at = next((i for i, (n, m, _) in enumerate(rows)
                       if str(m.get("id") or f"#{n + 1}") == around.removeprefix(f"turn:{sid}@")), None)
            if at is None:
                return self._answer(error=("not_found", "no message at that turn address"))
            end = min(len(rows), at + (count + 1) // 2)
        if key is not None:
            if not isinstance(key, int) or key < 0:
                raise ValueError("invalid turn cursor")
            end = min(key, len(rows))
        start = max(0, end - count)
        items = []
        for n, message, text in rows[start:end]:
            mid = str(message.get("id") or f"#{n + 1}")
            tools = [p for p in message.get("content") or () if p.get("type") == "tool"]
            item = {"address": f"turn:{sid}@{mid}", "message_id": mid, "role": msg_type(message),
                    "ts": msg_created(message) / 1000, "preview": " ".join(text.split())[:160],
                    "tool_count": len(tools), "usage": message.get("usage") or message.get("tokens")}
            if body:
                item.update(text=text, tools=tools)
            items.append(item)
        coverage = {**self.meta._coverage(), "conversation": {"state": "ok"}}
        return self._answer(data={"session": sid, **{k: copy.get(k) for k in ("copy", "label", "notes")}},
                            items=items, coverage=coverage, stale=copy.get("notes") or (), more=start > 0,
                            cursor=_cursor(f"turns:{sid}", start) if start > 0 else None)

    # @beacon[
    #   id=engine-room@Room.changes,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Page engine_events strictly after a numeric event ID (default limit 100, optional kind filter) with head/floor retention-reset detection.,
    # ]
    @_query
    def changes(self, *, since: int = 0, limit: int = 100, kinds: tuple[str, ...] | None = None) -> dict:
        _limit(limit)
        if not isinstance(since, int) or isinstance(since, bool) or since < 0:
            raise ValueError("since must be a non-negative event ID")
        bounds = self.store.read("SELECT MIN(id) AS floor, MAX(id) AS head FROM engine_events")[0]
        where, args = ["id > ?"], [since]
        if kinds is not None:
            if not all(isinstance(k, str) for k in kinds):
                raise ValueError("event kinds must be strings")
            where.append("kind IN (" + ",".join("?" for _ in kinds) + ")" if kinds else "0")
            args.extend(kinds)
        rows = self.store.read("SELECT id, at, kind, module, program, session, subject FROM engine_events WHERE "
                               + " AND ".join(where) + " ORDER BY id LIMIT ?", (*args, limit + 1))
        more, items = len(rows) > limit, [dict(r) for r in rows[:limit]]
        head, floor = int(bounds["head"] or 0), bounds["floor"]
        return self._answer(data={"since": since, "head": head,
                                  "reset": bool(since > 0 and floor is not None and since < floor - 1)},
                            items=items, coverage={"store": "ok"}, more=more,
                            cursor=str(items[-1]["id"] if more else head))

    # ------------------------------------------------------------------ mailbox (W2-A §6.7: read-only, narrow, paged)

    @_query
    def mail_pending(self, *, to: str | None = None, program: str | None = None, sender: str | None = None,
                     limit: int = 20, cursor: str | None = None) -> dict:
        """Messages still waiting for delivery, oldest due first, 20 per page, bodies never included."""
        _limit(limit)
        after = _uncursor("mail_pending", cursor)
        if after is not None and not (
                isinstance(after, list) and len(after) == 2 and isinstance(after[0], (int, float))
                and not isinstance(after[0], bool) and isinstance(after[1], int) and not isinstance(after[1], bool)):
            raise ValueError("invalid cursor for this question")
        if not self._has_table("msg_messages"):
            return self._answer(data={"count": 0, "overdue": 0}, items=[], more=False, cursor=None)
        where = ["state IN ('pending', 'delivering', 'uncertain', 'held')"]
        args: list = []
        if to is not None:
            where.append("recipient = ?")
            args.append(to)
        if program is not None:
            where.append("program = ?")
            args.append(_handle(program))
        if sender is not None:
            where.append("sender = ?")
            args.append(sender)
        if after is not None:
            where.append("(due_at > ? OR (due_at = ? AND id > ?))")
            args.extend([float(after[0]), float(after[0]), int(after[1])])
        rows = self.store.read("SELECT * FROM msg_messages WHERE " + " AND ".join(where)
                               + " ORDER BY due_at ASC, id ASC LIMIT ?", (*args, limit + 1))
        more = len(rows) > limit
        page = rows[:limit]
        now = float(self.clock())
        items = [_mail_summary(r, now=now, include_body=False) for r in page]
        next_cursor = _cursor("mail_pending", [page[-1]["due_at"], int(page[-1]["id"])]) if more else None
        return self._answer(data={"count": len(items), "overdue": sum(1 for item in items if item["overdue"])},
                            items=items, more=more, cursor=next_cursor)

    @_query
    def mail_get(self, message_id: int | str, *, body: bool = False) -> dict:
        """One message's envelope, its record anchors and attempts, and its body only when asked for it."""
        mid = _parse_mail_id(message_id)
        if not self._has_table("msg_messages"):
            return self._answer(error=("not_found", f"no message M-{mid}"))
        rows = self.store.read("SELECT * FROM msg_messages WHERE id = ?", (mid,))
        if not rows:
            return self._answer(error=("not_found", f"no message M-{mid}"))
        data = _mail_summary(rows[0], now=float(self.clock()), include_body=bool(body))
        data["records"] = ([dict(r) for r in self.store.read(
            "SELECT * FROM msg_records WHERE message_id = ? ORDER BY role, parent_uuid", (mid,))]
            if self._has_table("msg_records") else [])
        data["attempts"] = ([_attempt_summary(a, include_body=bool(body)) for a in self.store.read(
            "SELECT * FROM msg_attempts WHERE message = ? ORDER BY n", (mid,))]
            if self._has_table("msg_attempts") else [])
        obligation = (self.store.read("SELECT * FROM msg_handover_obligations WHERE message = ?", (mid,))
                      if self._has_table("msg_handover_obligations") else [])
        data["handover_obligation"] = dict(obligation[0]) if obligation else None
        return self._answer(data=data)

    @_query
    def mail_by_record(self, record_ap: str, *, limit: int = 20, cursor: str | None = None) -> dict:
        """Every message anchored to one Workflowy record, oldest first, 20 per page."""
        _limit(limit)
        ap = _handle(record_ap)
        after = _uncursor("mail_by_record", cursor)
        if after is not None and (not isinstance(after, int) or isinstance(after, bool)):
            raise ValueError("invalid cursor for this question")
        if not (self._has_table("msg_messages") and self._has_table("msg_records")):
            return self._answer(data={"record_ap": ap}, items=[], more=False, cursor=None)
        sql = ("SELECT DISTINCT m.* FROM msg_messages m JOIN msg_records r ON r.message_id = m.id "
               "WHERE r.node_ap = ?")
        args: list = [ap]
        if after is not None:
            sql += " AND m.id > ?"
            args.append(after)
        rows = self.store.read(sql + " ORDER BY m.id ASC LIMIT ?", (*args, limit + 1))
        more = len(rows) > limit
        page = rows[:limit]
        now = float(self.clock())
        items = [_mail_summary(r, now=now, include_body=False) for r in page]
        next_cursor = _cursor("mail_by_record", int(page[-1]["id"])) if more else None
        return self._answer(data={"record_ap": ap}, items=items, more=more, cursor=next_cursor)

    @_query
    def mail_asks(self, *, open_only: bool = True, program: str | None = None, limit: int = 20,
                  cursor: str | None = None) -> dict:
        """Asks, open (delivered and unanswered) by default, oldest first, 20 per page."""
        _limit(limit)
        after = _uncursor("mail_asks", cursor)
        if after is not None and (not isinstance(after, int) or isinstance(after, bool)):
            raise ValueError("invalid cursor for this question")
        if not self._has_table("msg_messages"):
            return self._answer(data={"open_only": bool(open_only)}, items=[], more=False, cursor=None)
        where, args = ["kind = 'ask'"], []
        if open_only:
            where.append("state = 'delivered' AND answered_by IS NULL")
        if program:
            where.append("program = ?")
            args.append(_handle(program))
        if after is not None:
            where.append("id > ?")
            args.append(after)
        rows = self.store.read("SELECT * FROM msg_messages WHERE " + " AND ".join(where)
                               + " ORDER BY id ASC LIMIT ?", (*args, limit + 1))
        more = len(rows) > limit
        page = rows[:limit]
        now = float(self.clock())
        items = [_mail_summary(r, now=now, include_body=False) for r in page]
        next_cursor = _cursor("mail_asks", int(page[-1]["id"])) if more else None
        return self._answer(data={"open_only": bool(open_only)}, items=items, more=more, cursor=next_cursor)

    @_query
    def mail_inherited(self, *, open_only: bool = True, to: str | None = None, program: str | None = None,
                       limit: int = 20, cursor: str | None = None) -> dict:
        """Accepted-but-unconsumed handover reviews, 20 per page, never a message body."""
        _limit(limit)
        after = _uncursor("mail_inherited", cursor)
        if after is not None and (not isinstance(after, int) or isinstance(after, bool)):
            raise ValueError("invalid cursor for this question")
        if not (self._has_table("msg_handover_obligations") and self._has_table("msg_messages")):
            return self._answer(data={"open_only": bool(open_only)}, items=[], more=False, cursor=None)
        sql = ("SELECT o.*, m.kind, m.sender, m.recipient, m.program, m.state AS message_state, "
               "m.consumed_state, m.delivered_to, m.native_message_id "
               "FROM msg_handover_obligations o JOIN msg_messages m ON m.id = o.message WHERE 1=1")
        args: list = []
        if open_only:
            sql += " AND o.state = 'open'"
        if to:
            sql += " AND (o.scope = ? OR o.owner_scope = ? OR o.owner_session = ?)"
            args.extend([to, to, to])
        if program:
            sql += " AND m.program = ?"
            args.append(_handle(program))
        if after is not None:
            sql += " AND o.message > ?"
            args.append(after)
        rows = self.store.read(sql + " ORDER BY o.message ASC LIMIT ?", (*args, limit + 1))
        more = len(rows) > limit
        page = rows[:limit]
        items = [{key: r[key] for key in ("message", "scope", "owner_scope", "owner_tenure", "owner_session",
                                          "notice", "state", "opened_at", "resolved_at", "resolved_by",
                                          "resolution", "evidence", "kind", "sender", "recipient", "program",
                                          "message_state", "consumed_state", "delivered_to", "native_message_id")}
                 | {"mail_id": f"M-{r['message']}"} for r in page]
        next_cursor = _cursor("mail_inherited", int(page[-1]["message"])) if more else None
        return self._answer(data={"open_only": bool(open_only)}, items=items, more=more, cursor=next_cursor)

    # ------------------------------------------------------------------ Boom (W4-C §5.4: strictly read-only)

    # @beacon[
    #   id=engine-room@Room.resolve_boom_program,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Resolve one Boom program from SQLite alone: prog_boom_aliases, then prog_boom_programs (UUID, program string or a unique 8-32 hex prefix), then the Meta program index read through engine.meta.index; an ambiguous prefix is invalid_argument, a total miss not_found, and every answer waits for migrated_v2_at (boom_migration_pending before it).,
    # ]
    @_query
    def resolve_boom_program(self, handle: str) -> dict:
        """Resolve a Boom program by alias, program string, UUID/prefix, or the Meta program index; zero Workflowy I/O."""
        Boom.require_migrated(self.store)
        with self.store.read_snapshot() as snapshot:
            data, error = _resolve_boom_program_inner(snapshot, handle)
        if error is not None:
            return self._answer(coverage={"prog": "ok"}, error=error)
        return self._answer(data=data, coverage={"prog": "ok"})

    # @beacon[
    #   id=engine-room@Room.boom,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=One program's Boom state in a single read snapshot: its program record, standing account, latest standing run, exact retry_eligibility, optional verified body_path text (SHA-256 checked read-only; a mismatch answers corrupt_blob and never returns bytes), up to 20 recent runs with live owner and waiter witnesses, and the permanent questions/<record_id>.json history that outlives reclaimed account rows and pruned runs.,
    # ]
    @_query
    def boom(self, handle: str, *, include_runs: bool = False, include_questions: bool = False,
             body: bool = False) -> dict:
        """One program's standing account, latest run, optional recent runs, verified body and permanent questions."""
        Boom.require_migrated(self.store)
        now = float(self.clock())
        cur_boot = boot_id()
        with self.store.read_snapshot() as snapshot:
            resolved, error = _resolve_boom_program_inner(snapshot, handle)
            if error is not None:
                return self._answer(coverage={"prog": "ok"}, error=error)
            program_uuid = resolved["program_uuid"]
            programs = snapshot.read("SELECT * FROM prog_boom_programs WHERE program_uuid = ?", (program_uuid,))
            standing_rows = snapshot.read(
                "SELECT * FROM prog_boom_accounts WHERE program_uuid = ? AND is_standing = 1", (program_uuid,))
            latest_rows = snapshot.read(
                "SELECT * FROM prog_boom_runs WHERE program_uuid = ? AND is_standing = 1 "
                "ORDER BY started_at DESC, run_id DESC LIMIT 1", (program_uuid,))
            latest = latest_rows[0] if latest_rows else None
            latest_waiters = (snapshot.read("SELECT * FROM prog_boom_waiters WHERE run_id = ?", (latest["run_id"],))
                              if latest is not None else [])
            recent = (snapshot.read("SELECT * FROM prog_boom_runs WHERE program_uuid = ? "
                                    "ORDER BY started_at DESC, run_id DESC LIMIT 20", (program_uuid,))
                      if include_runs else [])
            waiters_by_run: dict[str, list] = {}
            if recent:
                marks = ",".join("?" for _ in recent)
                for waiter in snapshot.read(
                        "SELECT * FROM prog_boom_waiters WHERE run_id IN (" + marks + ")",
                        tuple(item["run_id"] for item in recent)):
                    waiters_by_run.setdefault(waiter["run_id"], []).append(waiter)
        standing = standing_rows[0] if standing_rows else None
        body_text = None
        if body is True and standing is not None and standing["body_path"]:
            try:
                raw = Path(standing["body_path"]).read_bytes()
            except OSError:
                raw = None
            if raw is None or hashlib.sha256(raw).hexdigest() != standing["body_sha256"]:
                return self._answer(coverage={"prog": "ok"}, error=(
                    "corrupt_blob", f"body sha256 mismatch or missing for {standing['published_run_id']}"))
            body_text = raw.decode("utf-8")
        data = {"program_uuid": program_uuid, "program": resolved["program"], "aliases": resolved["aliases"],
                "source": resolved["source"],
                "program_record": dict(programs[0]) if programs else None,
                "account": dict(standing) if standing is not None else None,
                "latest_run": (_project_boom_run(
                    latest, waiters=latest_waiters, current_boot_id=cur_boot,
                    retry_eligibility=_boom_retry_eligibility(latest["retry_eligible_at"], now))
                    if latest is not None else None),
                "retry_eligibility": _boom_retry_eligibility(
                    standing["retry_eligible_at"] if standing is not None else None, now)}
        if body_text is not None:
            data["body"] = body_text
        if include_runs:
            data["runs"] = [_project_boom_run(
                item, waiters=waiters_by_run.get(item["run_id"], ()), current_boot_id=cur_boot,
                retry_eligibility=_boom_retry_eligibility(item["retry_eligible_at"], now)) for item in recent]
        if include_questions:
            data["questions"] = _read_permanent_questions(program_uuid)
        return self._answer(data=data, coverage={"prog": "ok"})

    # @beacon[
    #   id=engine-room@Room.boom_run,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=One Boom run resolved by run_id or by operation_id, with every typed stage column, the live owner_alive and live_waiter_count witnesses from proc_witness, the account's retry_eligibility, and keepUnder/joined/humanJoined unpacked from detail_json in Python; an unknown id is not_found and a pre-cutover store is boom_migration_pending.,
    # ]
    @_query
    def boom_run(self, run_or_op_id: str) -> dict:
        """One run by `run_id` or `operation_id`, with live owner/waiter witnesses and its stage states."""
        Boom.require_migrated(self.store)
        ident = str(run_or_op_id or "").strip()
        if not ident:
            raise ValueError("run_id or operation_id is required")
        now = float(self.clock())
        cur_boot = boot_id()
        with self.store.read_snapshot() as snapshot:
            rows = snapshot.read("SELECT * FROM prog_boom_runs WHERE run_id = ?", (ident,))
            operation_id = None
            if rows:
                op_rows = snapshot.read(
                    "SELECT operation_id FROM prog_boom_operations WHERE run_id = ? "
                    "ORDER BY created_at DESC LIMIT 1", (ident,))
                operation_id = op_rows[0]["operation_id"] if op_rows else None
            else:
                rows = snapshot.read(
                    "SELECT r.*, o.operation_id AS _op_id FROM prog_boom_operations o "
                    "JOIN prog_boom_runs r ON r.run_id = o.run_id WHERE o.operation_id = ?", (ident,))
                operation_id = rows[0]["_op_id"] if rows else None
            if not rows:
                return self._answer(coverage={"prog": "ok"},
                                    error=("not_found", f"no boom run or operation {ident!r}"))
            run = rows[0]
            waiters = snapshot.read("SELECT * FROM prog_boom_waiters WHERE run_id = ?", (run["run_id"],))
            account = snapshot.read(
                "SELECT retry_eligible_at FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
                (run["program_uuid"], run["account_key"]))
            retry_at = account[0]["retry_eligible_at"] if account else None
        return self._answer(data=_project_boom_run(
            run, waiters=waiters, current_boot_id=cur_boot, operation_id=operation_id,
            retry_eligibility=_boom_retry_eligibility(retry_at, now)), coverage={"prog": "ok"})

    # @beacon[
    #   id=engine-room@Room.boom_runs,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Page one program's Boom runs newest first by the total order (started_at, run_id) with an opaque boom_runs keyset cursor; each row is the same typed projection boom_run returns, resolved from SQLite alone and failing closed as boom_migration_pending before migrated_v2_at.,
    # ]
    @_query
    def boom_runs(self, handle: str, *, limit: int = 20, cursor: str | None = None) -> dict:
        """Page a program's runs, newest `(started_at, run_id)` first, with an opaque keyset cursor."""
        Boom.require_migrated(self.store)
        _limit(limit)
        key = _uncursor("boom_runs", cursor)
        if key is not None and not (
                isinstance(key, list) and len(key) == 2 and isinstance(key[0], (int, float))
                and not isinstance(key[0], bool) and isinstance(key[1], str)):
            raise ValueError("invalid cursor for this question")
        now = float(self.clock())
        cur_boot = boot_id()
        with self.store.read_snapshot() as snapshot:
            resolved, error = _resolve_boom_program_inner(snapshot, handle)
            if error is not None:
                return self._answer(coverage={"prog": "ok"}, error=error)
            where, args = ["program_uuid = ?"], [resolved["program_uuid"]]
            if key is not None:
                where.append("(started_at < ? OR (started_at = ? AND run_id < ?))")
                args.extend([float(key[0]), float(key[0]), key[1]])
            rows = snapshot.read("SELECT * FROM prog_boom_runs WHERE " + " AND ".join(where)
                                 + " ORDER BY started_at DESC, run_id DESC LIMIT ?", (*args, limit + 1))
            waiters_by_run: dict[str, list] = {}
            if rows:
                marks = ",".join("?" for _ in rows)
                for waiter in snapshot.read(
                        "SELECT * FROM prog_boom_waiters WHERE run_id IN (" + marks + ")",
                        tuple(item["run_id"] for item in rows)):
                    waiters_by_run.setdefault(waiter["run_id"], []).append(waiter)
        more = len(rows) > limit
        items = [_project_boom_run(item, waiters=waiters_by_run.get(item["run_id"], ()),
                                   current_boot_id=cur_boot,
                                   retry_eligibility=_boom_retry_eligibility(item["retry_eligible_at"], now))
                 for item in rows[:limit]]
        next_cursor = _cursor("boom_runs", [items[-1]["started_at"], items[-1]["run_id"]]) if more else None
        return self._answer(data={"program_uuid": resolved["program_uuid"], "program": resolved["program"]},
                            items=items, coverage={"prog": "ok"}, more=more, cursor=next_cursor)
