"""Read-only, compact questions over the existing engine store and its established source readers.

Meta owns session and program facts, Seats owns address resolution, and conversation owns turn copies.
Room only selects and presents their answers; it never migrates or writes the store.
"""
from __future__ import annotations

import base64
import copy
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from functools import wraps
import hashlib
import heapq
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Sequence
import uuid

from proc_witness import boot_id, witness_matches
import session_card
import session_ids
from anchor_ids import ap_core
from .meta import (Meta, NoSuchProgram, NoSuchSession, NoSuchSocket, _SEALS_FAILED, _history_session_row,
                   calling_session, index,
                   program_data, records as record_kinds, rules, semantic_coverage_fingerprint,
                   sensitivity_program)
from .meta import closes as close_state
from .meta.holds import decider as make_decider, is_decider
from .meta.references import _canon_ap, read_active_session_references
from .meta.views import coverage_entry, coverage_state, format_coverage
from .mark import MarkAddressError, MarkMigrationPendingError, MarkNotFoundError
from .prog.boom import Boom, BoomAnswerError, BoomNotMigrated, verify_question_record
from .prog.cards import CARD_KINDS, CardsNotMigrated, CardsStore, program_handle
from .prog.reports import ReportsStore
from .prog.rows import RowsStore
from .prog.bookkeeping import (Bookkeeping, BookkeepingConflict, BookkeepingInvalid, BookkeepingNotFound,
                               normalize_outcome)
from .seats import Seats, ResolveStatus, queue
from .seats.address import _page_key
from .seats.health import LATE_AFTER, STALE_AFTER
from .seats.roles import ADDRESS_RULES, ELECT_FALLBACK
from .seats.forks import ForkReports
from .relay.schema import canon_ap
from .relay.store import RelayNotMigrated, RelayStore
from .seats.tenures import Hold, _tenure
from .prog import ProgConflict, ProgInvalidRecord, ProgNotFound, ProgRecords
from .store import ProgNotMigrated, StaleBuildError, Store, StoreError
from .seats.tenures import Hold, Tenure
from .store import PROG_KINDS, SEATS_KINDS, ProgNotMigrated, Store, StoreError


# W4-E (Rev 2 A2): the canonical program-card and session event-kind tuples. Owned here, module-level, importable by
# parallel P3/P4 directly from engine.room; P3/P4 never define them, and SESSION_EVENT_KINDS is filtered at each use to
# the kinds the store's EVENT_KINDS knows.
PROGRAM_CARD_EVENT_KINDS: tuple[str, ...] = (
    "program.changed",
    "prog.record_changed",
    "prog.wait_changed",
    "prog.sealed",
    "prog.reopened",
    "prog.seal_request_changed",
    "tenure.changed",
)
SESSION_EVENT_KINDS: tuple[str, ...] = (
    "seat.started",
    "seat.ended",
    "leg.changed",
    "conductor.seated",
    "conductor.gone",
    "session.closed",
    "session.captured",
    "session.forgotten",
    "session.context",
    "steer.arrived",
    "session.changed",
    "tenure.changed",
    "program.changed",
)


# H19 P5: Room's closed machine vocabularies. An error code, a hold refusal and a policy error are one of these
# codes on every failure path; the answer's display prose is never the machine identity.
ROOM_ERROR_CODES: tuple[str, ...] = (
    "invalid_argument", "not_found", "unknown_coverage", "copy_unavailable", "operation_failed",
    "mark_migration_pending", "mail_not_live", "conflict", "unauthorized", "invalid_transition",
)
HOLD_REFUSAL_CODES: tuple[str, ...] = (
    "unknown_coverage", "sealed", "retired", "not_live", "unheld", "not_holder",
)
POLICY_ERROR_CODES: tuple[str, ...] = (
    "not_indexed", "workflowy_unreadable", "stage_config_missing", "stage_config_unparseable",
    "root_policy_unparseable", "stale_workflowy_unreadable",
)
# Internal migration and verified-answer failures extend the envelope without changing H19's public vocabulary.
_INTERNAL_ERROR_CODES = frozenset({
    "prog_migration_pending", "boom_migration_pending",
    "cards_migration_pending", "relay_migration_pending",
    "boom_not_migrated", "boom_answer_not_found", "ambiguous_boom_answer_key",
    "blob_missing", "blob_corrupt", "question_sha_mismatch", "store_unavailable",
})


def _query(method):
    """Envelope argument, target, card and store failures; relay migration failures propagate to callers."""
    @wraps(method)
    def read(self, *args, **kwargs):
        try:
            # holds owns its three-valued refusal body, including unavailable-store failures.
            # Its identical floor check runs inside that method's existing error boundary.
            if method.__name__ != "holds":
                self.store.check_reader_floors()
            return method(self, *args, **kwargs)
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        except MarkMigrationPendingError as error:
            return self._answer(error=("mark_migration_pending", str(error)))
        except MarkNotFoundError as error:
            return self._answer(error=("not_found", str(error)))
        except BoomNotMigrated as error:   # subclasses ProgNotMigrated, itself a StoreError: caught first
            return self._answer(coverage={"prog": "migration_pending"},
                                error=("boom_migration_pending", str(error)))
        except BoomAnswerError as error:
            return self._answer(coverage={"prog": "ok"}, error=(error.code, str(error)))
        except CardsNotMigrated as error:
            return self._answer(coverage={"prog": "migration_pending"},
                                error=("cards_migration_pending", str(error)))
        except RelayNotMigrated:
            # Return-lane and bookkeeping callers must distinguish pre-cutover from an absent series.
            raise
        except ProgNotMigrated as error:
            # Fail closed before the store clause: a prog answer that is not migrated is never "unknown coverage".
            return self._answer(
                coverage={**self.meta._coverage(), "prog": "migration_pending"},
                error=("prog_migration_pending", str(error)))
        except BookkeepingInvalid as error:   # also a ValueError: the bookkeeping code is the precise one
            return self._answer(error=("invalid_argument", str(error)))
        except BookkeepingNotFound as error:
            return self._answer(error=("not_found", str(error)))
        except BookkeepingConflict as error:
            return self._answer(error=("conflict", str(error)))
        except ProgNotFound as error:
            return self._answer(error=("not_found", str(error)))
        except ProgConflict as error:
            return self._answer(error=("conflict", str(error)))
        except ProgInvalidRecord as error:
            return self._answer(error=("invalid_argument", str(error)))
        except (NoSuchSession, NoSuchProgram, NoSuchSocket) as error:
            return self._answer(error=("not_found", str(error)))
        except ValueError as error:
            return self._answer(error=("invalid_argument", str(error)))
        except (StoreError, sqlite3.Error, OSError) as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=[f"store: {error}"], error=("unknown_coverage", str(error)))
    return read


def _listing(method):
    """One read-only table census for a single-entity or listing read: every schema probe inside it shares one
    ``sqlite_master`` read, and the read opens NO transaction of its own.

    Only ``Room.programs()`` holds the explicit ``with self.store.read_snapshot():`` its one consistent page requires
    (W4-E §6.3 #1); the other reads must stay plain read-only SELECT sequences on ``Store.reader()`` (W4-A).
    """
    @wraps(method)
    def read(self, *args, **kwargs):
        census = self.store.table_census() if getattr(self.store, "read_only", False) else nullcontext()
        with census:
            return method(self, *args, **kwargs)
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
    """One prefixed runtime session id (H19): the shared codec is the sole parser, so a malformed ``cc-``/``agy-``
    string and a bare UUID are refused with ``ValueError`` exactly as the codec refuses them (no prefix fallback)."""
    text = str(value or "").removeprefix("session:")
    return session_ids.parse_session_id(text, min_opencode_len=1).canonical_id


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


# @beacon[
#   id=engine-room@_session_data,
#   slice_labels=opc-room-api,opc-engine,
#   kind=ast,
#   comment=Serialize the same SessionView for detail and listings, projecting source-owned native_session_id, W5-B.6 launched_by/archived/forgotten display facts, and W5-B.8 typed model/provider/agent without new storage or private caller SQL; preserve lifecycle, context and attribution fields.,
# ]
def _session_data(view):
    """The common read-only session projection, including native conversation identity and typed stored model, provider and agent facts."""
    assessment = view.assessment or {}
    work, lifecycle = assessment.get("work") or {}, assessment.get("lifecycle") or {}
    tenure = getattr(view, "tenure", None)
    return {"id": view.id, "backend": view.backend, "program": view.program, "socket": view.socket,
            "parent": view.parent, "kind": view.kind, "role": view.role, "lifetime_class": view.lifetime_class,
            "state": view.lifecycle_state or "unknown", "phase": view.phase,
            "state_at": view.state_at, "state_source": view.state_source,
            "closed_at": view.closed_at, "ended_at": view.ended_at, "end_reason": view.end_reason,
            "decider": view.decider, "created": view.started, "recency": view.recency, "title": view.title,
            "launched_by": view.launcher, "archived": bool(getattr(view, "archived", False)),
            "forgotten": bool(getattr(view, "forgotten", False)),
            "problems": list(view.problems), "accounting_owner": view.accounting_owner,
            "turn_live": work.get("turn_live"), "settled": work.get("settled"),
            "process_kept": lifecycle.get("process_kept"), "socket_occupied": lifecycle.get("socket_occupied", True),
            "watched_count": view.watched_count, "assessment": view.assessment,
            # W1-F2b: its own Conductor tenure row (None unless the registry binds it), the typed identity, and its
            # typed fork source ("conductor" for a Conductor's self-fork, never promoted).
            "tenure": dict(view.tenure) if isinstance(view.tenure, dict) else None,
            "conductor_n": view.conductor_n, "is_conductor": bool(view.is_conductor),
            "fork_source": view.fork_source,
            # P3b: the card's projected display facts, strictly additive. ``context`` is deep-copied so a caller that
            # mutates its answer never touches the cached SessionView; an OpenCode row has no card context (None).
            "generation": view.generation,
            "native_session_id": view.native_session_id,
            "account": dict(view.account) if isinstance(view.account, dict) else None,
            "manager_session": view.manager_session,
            "display": dict(view.display) if isinstance(view.display, dict) else None,
            "prompt_drift": list(view.prompt_drift) if isinstance(view.prompt_drift, (list, tuple)) else None,
            "context": copy.deepcopy(view.context) if isinstance(view.context, dict) else None,
            "fork_at": getattr(view, "fork_at", None),
            # W6-Engine-Typed (§6.3): the seven typed session columns every reader projects
            "has_card1": int(getattr(view, "has_card1", 0) or 0),
            "job_root_ap": getattr(view, "job_root_ap", None),
            "worktree_path": getattr(view, "worktree_path", None),
            "repo_root": getattr(view, "repo_root", None),
            "seat_role_id": getattr(view, "seat_role_id", None),
            "record_dock_uuid": getattr(view, "record_dock_uuid", None),
            "assignment_purpose": getattr(view, "assignment_purpose", None),
            "model": dict(view.model) if isinstance(getattr(view, "model", None), dict) else None,
            "provider": getattr(view, "provider", None), "agent": getattr(view, "agent", None)}


def _program_data(view):
    """Present one canonical ProgramView identically in a detail answer and a listing.

    The one serializer lives in ``engine.meta.program_data`` (``"problems"`` included), which also fills
    ``meta_program_summaries.summary_json``, so listing, detail and the materialized cache can never drift apart.
    Its optional ``scheduled_wait`` stays out of this program-summary row exactly as before: a listing row carries
    Meta's dual-boundary projection, while ``Room.program`` overlays its own typed wait body from ``prog_records``
    and owns that key itself.
    """
    data = program_data(view)
    data.pop("scheduled_wait", None)
    return data


def _program_typed_data(view) -> dict:
    """W6-Engine-Typed (§6.2): the eight typed program columns and the typed policy body, detail answers only.

    ``Room.programs`` listing rows keep their exact W4-E key set (a materialized summary is not the detail answer);
    ``Room.program(P)`` adds these beside its canonical projection.
    """
    return {"sensitivity_class": getattr(view, "sensitivity_class", "standard") or "standard",
            "job_ap": getattr(view, "job_ap", None), "card_node_uuid": getattr(view, "card_node_uuid", None),
            "working_notes_uuid": getattr(view, "working_notes_uuid", None),
            "skyview_ap": getattr(view, "skyview_ap", None), "brief_ap": getattr(view, "brief_ap", None),
            "project_map_ap": getattr(view, "project_map_ap", None),
            "source_commit": getattr(view, "source_commit", None),
            "config": copy.deepcopy(getattr(view, "config", None))}


def _policy_record(row: dict) -> dict:
    """The cached policy columns of one program row in their resolved (non-SQL) vocabulary."""
    return {"kind": row.get("kind"), "stage_config_handle": row.get("stage_config_handle"),
            "policy_source": row.get("policy_source"), "policy": row.get("policy_json"),
            "superseded_root_policy": int(bool(row.get("superseded_root_policy"))),
            "policy_revision": row.get("policy_revision"), "policy_as_of": row.get("policy_as_of"),
            "policy_coverage": row.get("policy_coverage"), "policy_last_error": row.get("policy_last_error")}


def _policy_data(program: str, record: dict, *, status: str, coverage: dict) -> dict:
    """The stable §5.2 Room.policy data shape, identical from the cache and a live read."""
    error = record.get("policy_last_error")
    if status == "stale" and error:
        coverage = {**coverage, "workflowy": coverage_entry("stale", why=error)}
    return {"program": program, "kind": record.get("kind"),
            "stage_config_handle": record.get("stage_config_handle"),
            "policy_source": record.get("policy_source"), "policy": record.get("policy"),
            "superseded_root_policy_present": bool(record.get("superseded_root_policy")),
            "policy_revision": record.get("policy_revision"), "policy_as_of": record.get("policy_as_of"),
            "policy_coverage": record.get("policy_coverage"), "policy_last_error": error,
            "policy_error_code": (cov if (cov := record.get("policy_coverage")) in POLICY_ERROR_CODES else None),
            "observation": {"status": status, "as_of": record.get("policy_as_of"), "coverage": coverage}}

# W6-Engine-Typed: the handle shapes a company-facing question may carry (`[ap:CORE]`, a bare 6-char core, a 36-char
# UUID or an 8–32 hex root_id prefix). Every other string — a directory slug, prose — names no program and is ignored.
# The shapes are read through the shared codecs and the stdlib's own UUID parser, never a local id regex (H19, C23).
_HEX = frozenset("0123456789abcdef")


def _sensitivity_kind(token: str) -> str | None:
    """One token's handle shape (``ap`` · ``uuid`` · ``prefix`` · ``core``), or None for a non-handle."""
    if token[:4].lower() == "[ap:" and token.endswith("]") and ap_core(token) == token[4:-1].upper():
        return "ap"
    if len(token) == 36 and token[8] == token[13] == token[18] == token[23] == "-":
        try:
            uuid.UUID(token)
        except ValueError:
            pass
        else:
            return "uuid"
    if 8 <= len(token) <= 32 and all(character in _HEX for character in token.lower()):
        return "prefix"
    if len(token) == 6 and token.isascii() and token.isalnum():
        return "core"
    return None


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
        except (OSError, UnicodeError, ValueError):
            record = None
        try:
            verify_question_record(record)
        except BoomAnswerError as error:
            if error.code == "question_sha_mismatch":
                record = {**record, "error": "checksum_mismatch"}
            else:
                record = {"runId": path.stem, "program": program_uuid, "question": None, "answer": None,
                          "answeredAt": 0, "error": f"corrupt question record: {path.name}"}
        rows.append(record)
    rows.sort(key=lambda row: (_boom_answer_at(row.get("answeredAt")), str(row.get("runId") or "")), reverse=True)
    return rows



# @beacon[
#   id=engine-room@Room,
#   slice_labels=opc-room-api,opc-engine,opc-data-questions,opc-mail,
#   kind=ast,
#   comment=Canonical read-only Room questions over Meta facts, seats_tenures, allocator policy, typed program records, Marks, Mail, Decisions, Boom, fork reports, program cards, Owed, reports, bookkeeping/ledger rows and relay series. Shared serializers preserve listing/detail projections; changes is the one paged feed. Resolve exposes canonical leg_id and reason_code, errors use closed H19 code registries plus migration gates (program, Boom, cards, relay), and breaking reader floors are checked before domain SQL. Tail Packet 3 adds O(1) batched fork reports, cards/owed/reports/rows/ledger and relay readers (desk_cards preserves Desk compatibility; zero SQL JSON extraction or prose fallback). Store.reader never migrates; restore markers degrade coverage explicitly.,
# ]
class Room:
    """One answer shape over engine facts, including batched fork, card, report, row and relay reads.

    Queries never write; migration gates fail closed and only command verbs explicitly open a writable store.
    """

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

    # @beacon[
    #   id=engine-room@Room.coverage,
    #   slice_labels=opc-room-api,opc-engine,opc-addressing,
    #   kind=ast,
    #   comment=Expose Meta's typed source observation through Room without reading session membership: preserve reasons, clocks, never-read evidence, optional listing backfill floors and linked-index coverage. Consumers no longer reach into room.meta or reconstruct completeness from display prose.,
    # ]
    @_query
    @_listing
    def coverage(self, *, listing: bool = False, linked: bool = False) -> dict:
        """The public boundary for typed provenance, delegated to its existing Meta owner."""
        rich = self.meta._coverage()
        sources = self.meta._listing(dict(rich)) if listing else dict(rich)
        if linked:
            sources["linked"] = self.meta._linked(rich)
        return self._answer(data={"sources": copy.deepcopy(sources), "index_present": index.present(self.store)},
                            coverage=sources)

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
    @_listing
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
                                   (answer.get("code") if answer.get("code") in ROOM_ERROR_CODES
                                    else "operation_failed", str(answer.get("error"))))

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
                                   (answer.get("code") if answer.get("code") in ROOM_ERROR_CODES
                                    else "operation_failed", str(answer.get("error"))))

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
        if code is not None and code not in ROOM_ERROR_CODES and code not in _INTERNAL_ERROR_CODES:
            raise ValueError(f"unregistered Room error code: {code!r}")
        return {"ok": code in (None, "unknown_coverage"), "as_of": float(self.clock()), "coverage": cov,
                "stale": list(dict.fromkeys(reasons)), "data": data, "items": items, "has_more": bool(more),
                "next_cursor": cursor, "error": {"code": code, "message": message} if code else None}

    def _standing(self, *, role=None, session=None, root_only: bool = False):
        """The explicitly permitted standing-tenure read, optionally excluding primary sub-sessions from root authority.

        The store's one per-snapshot table census gives the CREATE statement, so no ``PRAGMA table_info`` runs per
        call and a store without the table still answers []."""
        ddl = self.store.table_sql("seats_tenures")
        if not ddl:
            return []
        low = ddl.lower()
        where, args = [], []
        if re.search(r"\bscope\b", low):
            where.append("scope=''")
        if root_only and re.search(r"\bsub_ordinal\b", low):
            where.append("sub_ordinal=''")

        if role is not None:
            where.append("role=?")
            args.append(role)
        if session is not None:
            where.append("session=?")
            args.append(session)
        order = "number DESC, sub_ordinal DESC" if re.search(r"\bsub_ordinal\b", low) else "number DESC"
        return [dict(r) for r in self.store.read(
            "SELECT * FROM seats_tenures" + (" WHERE " + " AND ".join(where) if where else "")
            + f" ORDER BY {order}", args)]

    def _standing_open(self, row) -> bool:
        """Openness is the explicit state (W4-A §6.1), with the older timestamp rule only for a store without it."""
        return row["state"] == "open" if "state" in row else row.get("ended_at") is None


    def _table_rows(self, table, where="", args=()):
        """Read an explicitly owned standing or engine table only if its schema is already present."""
        if not self.store.table_exists(table):
            return []
        return [dict(r) for r in self.store.read(f"SELECT * FROM {table}" + (" WHERE " + where if where else ""), args)]

    def _has_table(self, name: str) -> bool:
        """Whether an established table exists, without any admission step: the probe the mailbox questions use."""
        return self.store.table_exists(name)

    def _standing_holder(self, role):
        """Read root standing authority, honoring elected fallbacks without adopting primary sub-sessions."""
        decl = self.seats.roles.roles[role]
        current = next((r for r in self._standing(role=role, root_only=(role == "primary"))
                        if self._standing_open(r)), None)
        fallback = ELECT_FALLBACK.get(decl.elect) if decl.how == "elected" else None
        if current is None and fallback:
            current = next((r for r in self._standing(role=fallback, root_only=(fallback == "primary"))
                            if self._standing_open(r)), None)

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
    #   comment=Read caller identity from Meta and standing authority from the one tenure store. Only an open root primary or inbox gets its role address; has_primary_tenure includes open sub-sessions and ended primary rows so bootstrap Manager authority cannot revive them. CLI settlement consumes this projection without private reads. Returns not_found when the process names no calling session.,
    # ]
    @_query
    def me(self, *, env=None, fresh: bool = False, index_only: bool | None = None) -> dict:
        """Project root standing authority and whether this caller has any primary tenure, including ended rows.

        ``tenure`` remains Meta's Conductor identity, not standing authority. ``has_primary_tenure`` distinguishes
        an un-adopted Manager from a primary sub-session or retired Manager without another caller-side query.
        """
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
        standing = self._standing(session=sid)
        held = next((r for r in standing if self._standing_open(r) and r.get("ended_at") is None
                      and (r.get("role") != "primary" or (r.get("sub_ordinal") or "") == "")), None)
        address = (f"role:{held['role']}" if held else f"socket:{s['socket']}" if s["socket"] else
                   f"program:{s['program']}" if s["role"] == "conductor" and s["program"] else f"session:{sid}")
        answer["data"] = {"session": sid, "backend": s["backend"], "address": address,
                          **{k: s[k] for k in ("program", "socket", "lifetime_class", "state", "phase")},
                           "kind": s.get("kind"), "tenure": s.get("tenure"),
                           "has_primary_tenure": any(r.get("role") == "primary" for r in standing),
                           "role": held["role"] if held else s["role"]}
        return answer

    # @beacon[
    #   id=engine-room@Room.resolve,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Resolve logical or concrete addresses without writes; program targets use the canonical five-status holder projection shared with program and holder, retaining only open-tenure metadata for not_live or unknown and clean null identity on no_row or sealed.,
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
            status = ("unknown" if view and state is None else
                      "live" if held and state in ("starting", "open", "closed") else
                      "not_live" if held else "unheld")
            data = {"address": address, "canonical": f"role:{role}", "kind": "role", "status": status,
                    "session": held["session"] if held else None, "state": state or "unknown",
                    "phase": ph or "unknown", "role": role, "program": None, "socket": None,
                    "leg_id": None,
                    "reason_code": ("holder_unknown" if status == "unknown" else
                                    "holder_not_live" if status == "not_live" else None if held else "unheld"),
                    "redirect": f"{address} → role:{role}" if low == "manager" else None,
                    "reason": ("holder lifecycle is unknown" if status == "unknown" else
                               "holder session is not live" if status == "not_live" else "" if held else
                               f"nobody holds the {role}"), "state_at": view.state_at if view else None,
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
        if resolved.kind == "program" and resolved.program:
            view = self.meta.program(resolved.program, fresh=fresh, index_only=index_only, sessions=False)
            holder = program_data(view)["holder"]
            data = {"address": address, "canonical": resolved.canonical, "kind": "program",
                    "role": "conductor", "program": resolved.program, "socket": None,
                    "leg_id": None, "redirect": resolved.redirect, **holder,
                    "reason": holder["why"], "reason_code": resolved.reason_code}
            unknown = holder["status"] == "unknown"
            missing = holder["status"] == "no_row"
            return self._answer(data=data, coverage=view.coverage,
                stale=[holder["why"]] if unknown else [],
                error=("unknown_coverage", holder["why"]) if unknown else (
                    ("not_found", holder["why"]) if missing else None))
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
                "reason_code": resolved.reason_code,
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
    #   comment=Read one canonical ProgramView with acting Conductor, optional paged sessions, coverage and typed scheduled wait. Adds mailbox, decision and migrated Owed summaries without writes; pre-cutover Owed is empty. Projects the bounded Conductor history Dock and optional bookkeeping baton with handoff_stuck; baton reads fail closed before cutover.,
    # ]
    @_query
    @_listing
    def program(self, handle: str, *, sessions: bool = False, running: bool = False,
                state: str | None = None, limit: int = 20,
                cursor: str | None = None, fresh: bool = False, index_only: bool = False,
                include_history: bool = False, baton: bool = False) -> dict:
        _modes(fresh, index_only)
        _limit(limit)
        p = _handle(handle)
        if baton:
            # The baton is authoritative only after cutover: fail closed before any Workflowy or native read.
            Bookkeeping.require_migrated(self.store)
        view = self.meta.program(p, fresh=fresh, index_only=index_only,
                                 sessions=sessions and (fresh or include_history or not index_only))
        reading = rules.acting_conductor(view)
        data = _program_data(view)
        data.update(_program_typed_data(view))
        allocator = self.allocator(p)
        data.update(allocator=allocator["data"] if allocator["ok"] and not allocator["error"] else None,
                    work_facts=view.work_facts, clock_passes=view.clock_passes, records=view.records,
                    scheduled_wait=None)
        # The typed scheduled wait is a program record (W4-B): a store with no prog_meta, or one still awaiting its
        # cutover gate, projects no wait here — never a guessed one from a retired file.
        if self._has_table("prog_meta") and ProgRecords.is_migrated(self.store):
            wait = ProgRecords.open_scheduled_wait(self.store, p)
            data["scheduled_wait"] = wait.body if wait is not None else None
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
        # The docket's decision facts (W3-A §6.2): only this detail answer carries them, read-only and fail-closed when
        # the table is absent (a store predating W3-A keeps its shape, with zero open decisions and no resume debt).
        open_decisions, resume_owed = 0, []
        if self._has_table("dk_decisions"):
            open_decisions = int(self.store.read(
                "SELECT COUNT(*) FROM dk_decisions WHERE program = ? AND state = 'open'", (p,))[0][0])
            resume_owed = [row["id"] for row in self.store.read(
                "SELECT id FROM dk_decisions WHERE program = ? AND state = 'applied' AND resume_owed = 1 "
                "AND resume_paid_at IS NULL ORDER BY seq ASC", (p,))]
        data.update(open_decisions=open_decisions, resume_owed=resume_owed)
        open_owed = []
        if (self._has_table("prog_owed") and self._has_table("prog_owed_owners")
                and CardsStore.is_migrated(self.store)):
            open_owed = CardsStore.list_owed(self.store, program=p, state="open", limit=100)
        data["owed"] = {
            "open": len(open_owed),
            "dan_open": sum(1 for item in open_owed if "dan" in item["owners"]),
            "seal_only": sum(1 for item in open_owed if item["action_kind"] == "seal_only"),
            "items": open_owed,
        }
        # The bounded history Dock is a plain projection of the bookkeeping state: None before cutover, never a write.
        data["conductor_history_dock"] = Bookkeeping.history_dock(self.store, p)
        if baton:
            baton_data = Bookkeeping.get_baton(self.store, p)
            if baton_data is not None:
                baton_data["handoff_stuck"] = self._handoff_stuck(p, baton_data)
            data["baton"] = baton_data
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
    #   id=engine-room@Room.policy,
    #   slice_labels=opc-room-api,opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=W6-Engine-Typed: the one authoritative program policy read over typed prog_records(kind='program_config') ALONE — strictly read-only with ZERO live Workflowy HTTP in every mode (default, fresh and index_only read the same typed row); fail-closed in Room's stable policy shape with policy_error_code not_indexed while prog_meta['engine_typed_migrated_at'] is unset and stage_config_missing when the migrated store holds no config row.,
    # ]
    def policy(self, program: str, *, fresh: bool = False, index_only: bool = False) -> dict:
        """Read the typed policy authority; fresh/index_only stay accepted and never change the reading."""
        try:
            self.store.check_reader_floors()
            return self._policy(program, fresh=fresh, index_only=index_only)
        except ValueError:
            raise
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        except (StoreError, sqlite3.Error, OSError) as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=[f"store: {error}"], error=("unknown_coverage", str(error)))

    def _policy(self, program: str, *, fresh: bool, index_only: bool) -> dict:
        _modes(fresh, index_only)
        p = _handle(program)
        missing = {"program": p, "kind": None, "stage_config_handle": None, "policy_source": None, "policy": None,
                   "superseded_root_policy": 0, "policy_revision": None, "policy_as_of": None}
        try:
            migrated = ProgRecords.engine_typed_migrated_at(self.store)
            record = ProgRecords.program_config(self.store, p) if migrated is not None else None
        except (sqlite3.Error, StoreError) as error:
            return self._typed_policy_answer(
                {**missing, "policy_coverage": "workflowy_unreadable",
                 "policy_last_error": f"{type(error).__name__}: {error}"},
                status="unknown", coverage={"index": coverage_entry("silent")}, reason=str(error))
        if migrated is None:
            return self._typed_policy_answer(
                {**missing, "policy_coverage": "not_indexed", "policy_last_error": "engine_typed migration pending"},
                status="unknown", coverage={"index": coverage_entry("not_indexed")},
                reason="engine_typed migration pending")
        if record is None:
            return self._typed_policy_answer(
                {**missing, "policy_coverage": "stage_config_missing",
                 "policy_last_error": "stage configuration missing"},
                status="unknown", coverage={"index": coverage_entry("ok")},
                reason="stage configuration missing")
        return self._typed_policy_answer(
            {**record.body, "program": p, "policy_coverage": "ok", "policy_last_error": None,
             "policy_as_of": record.updated_at, "version": record.version},
            status="current", coverage={"index": coverage_entry("ok")})

    def _typed_policy_answer(self, record: dict, *, status: str, coverage: dict,
                             reason: str | None = None) -> dict:
        """Room.policy's stable data shape over the one typed authority (or its fail-closed absence)."""
        data = {"program": (record.get("program") or ""), "kind": record.get("kind"),
                "stage_config_handle": record.get("stage_config_handle"),
                "policy_source": record.get("policy_source"),
                "policy": copy.deepcopy(record.get("policy")),
                "policy_revision": record.get("policy_revision"),
                "superseded_root_policy": int(bool(record.get("superseded_root_policy"))),
                "policy_error_code": (code if (code := record.get("policy_coverage")) in POLICY_ERROR_CODES else None),
                "observation": {"status": status, "source": "prog_records" if status == "current" else "none",
                                "version": record.get("version"),
                                "as_of": record.get("policy_as_of") or record.get("updated_at"),
                                "coverage": coverage}}
        stale = [reason] if status == "unknown" and reason else []
        answer = self._answer(data=data, coverage=coverage, stale=stale,
                              error=("unknown_coverage", reason) if status == "unknown" else None)
        answer["ok"] = status in ("current", "stale") and record.get("policy") is not None
        return answer

    # @beacon[
    #   id=engine-room@program_sensitivity,
    #   slice_labels=opc-room-api,opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=W6-Engine-Typed fail-closed company-facing answer over the DURABLE meta_program_truth (never a projected default): after the reader floor check empty/None handles answer False without domain SQL; a handle-shaped token ([ap:CORE], 6-char core, UUID, 8–32 hex root_id prefix) resolves exactly or by ONE prefix, else through a durable record kind or a leg's program; an unmigrated gate, an ambiguous prefix, a known indexed program without truth and (under the default strict_program=True) any unresolved handle are typed unknown_coverage errors, and only a distinct non-program target may opt out with strict_program=False.,
    # ]
    def program_sensitivity(self, *handles: str, strict_program: bool = True) -> dict:
        """Check the reader floor, then read whether any handle names a company-facing program in durable truth."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        tokens = [(str(handle).strip(),) for handle in handles if handle is not None and str(handle).strip()]
        shaped = [(token, kind) for (token,) in tokens if (kind := _sensitivity_kind(token)) is not None]
        empty = {"company_facing": False, "sensitivity_class": "standard", "matched": []}
        if not shaped:
            return self._answer(data=dict(empty))
        failed = {"company_facing": None, "sensitivity_class": None, "matched": []}
        try:
            migrated = ProgRecords.engine_typed_migrated_at(self.store)
        except (sqlite3.Error, StoreError) as error:
            return self._answer(data=dict(failed),
                                error=("unknown_coverage", f"engine_typed migration pending: {error}"))
        if migrated is None:
            return self._answer(data=dict(failed), error=("unknown_coverage", "engine_typed migration pending"))
        matched: list[str] = []
        for token, kind in shaped:
            try:
                state, program = sensitivity_program(self.store, token, kind)
            except (sqlite3.Error, StoreError) as error:
                return self._answer(data=dict(failed), error=("unknown_coverage", str(error)))
            if state == "ambiguous":
                return self._answer(data=dict(failed),
                                    error=("unknown_coverage", f"ambiguous UUID prefix: {token}"))
            if state == "unseeded":
                return self._answer(data=dict(failed), error=(
                    "unknown_coverage", f"unknown or unseeded program handle: {token}"))
            if state == "unknown":
                if strict_program:
                    return self._answer(data=dict(failed), error=(
                        "unknown_coverage", f"unknown or unseeded program handle: {token}"))
                continue
            if program not in matched:
                matched.append(program)
        restricted = []
        for program in matched:
            truth = record_kinds.program_truth(self.store, program) or {}
            if truth.get("sensitivity_class") == "company_restricted":
                restricted.append(program)
        data = {"company_facing": bool(restricted),
                "sensitivity_class": "company_restricted" if restricted else "standard",
                "matched": matched}
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@leg,
    #   slice_labels=opc-room-api,opc-program-core,
    #   kind=ast,
    #   comment=Check the reader floor before reading one socket's DURABLE meta_leg_landings row (status, outcome, landing source and sequence, heading, episode ids, the reopened episode, note revision, landed time) overlaid onto the rebuildable leg projection, so a rebuild's empty index answers the same truth; not_found when neither holds the socket.,
    # ]
    def leg(self, socket: str) -> dict:
        """Check the reader floor before reading one socket's durable landing truth over its index projection."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        canonical = index.socket_handle(socket)
        if not canonical:
            raise ValueError("expected a socket handle ([ap:CORE])")
        durable = record_kinds.leg_landing(self.store, canonical)
        projected = index.leg(self.store, canonical)
        if durable is None and projected is None:
            return self._answer(error=("not_found", f"no leg holds the socket {canonical}"))
        data = {key: None for key in ("socket", "program", "status", "outcome", "landing_source", "landing_seq",
                                      "landing_heading_line", "landing_heading_text", "human_ap",
                                      "result_execution_id", "result_input_uuid", "reopened_from_execution_id",
                                      "reopened_from_input_uuid", "reopened_at", "note_revision", "landed_at")}
        data.update(projected or {})
        data.update(durable or {})
        data["socket"] = canonical
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.prog_records,
    #   slice_labels=opc-room-api,opc-engine,opc-program-core,
    #   kind=ast,
    #   comment=One program's program records as a narrow keyset page (default limit 20, opaque cursor carrying the last row's program kind and id), read strictly from the store Room was opened with and never written; an unmigrated store answers prog_migration_pending instead of an empty list.,
    # ]
    @_query
    def prog_records(self, program: str, *, kind: str | None = None, open_only: bool = False,
                     limit: int = 20, cursor: str | None = None) -> dict:
        """One program's records, oldest key first, paged by an opaque keyset cursor."""
        p = _handle(program)
        limit = _limit(limit)
        after = _uncursor("prog_records", cursor)
        if after is not None:
            if not (isinstance(after, list) and len(after) == 3 and all(isinstance(value, str) for value in after)):
                raise ValueError("invalid cursor for this question")
            after = tuple(after)
        rows, more = ProgRecords.list_records(self.store, p, kind=kind, open_only=open_only,
                                              limit=limit, after=after)
        return self._answer(items=[row.to_dict() for row in rows], more=more,
                            cursor=_cursor("prog_records", [rows[-1].program, rows[-1].kind, rows[-1].id])
                            if more and rows else None)

    # @beacon[
    #   id=engine-room@Room.seal,
    #   slice_labels=opc-room-api,opc-engine,opc-program-core,
    #   kind=ast,
    #   comment=One program's current seal record read by primary key: whether it is sealed or reopened, its outcome via oc_seal_ledger.outcome, its seal handle and original sealed_at, and the whole record; a pre-cutover store answers prog_migration_pending, never sealed=False.,
    # ]
    @_query
    def seal(self, program: str) -> dict:
        """The program's current seal record, its state and its one outcome rule."""
        import oc_seal_ledger
        p = _handle(program)
        entry = ProgRecords.seal_get(self.store, p)
        state = (entry or {}).get("state")
        return self._answer(data={"program": p, "sealed": bool(entry and state != "reopened"),
                                  "reopened": bool(entry and state == "reopened"), "state": state,
                                  "outcome": oc_seal_ledger.outcome(entry),
                                  "seal_ap": (entry or {}).get("seal"),
                                  "sealed_at": (entry or {}).get("sealed_at"), "entry": entry})

    # @beacon[
    #   id=engine-room@Room.seals,
    #   slice_labels=opc-room-api,opc-engine,opc-program-core,
    #   kind=ast,
    #   comment=Every program's current seal record as a core-ordered keyset page (default limit 20), active only unless include_reopened; one store query per page and an unmigrated store answers prog_migration_pending instead of an empty list.,
    # ]
    @_query
    def seals(self, *, include_reopened: bool = False, limit: int = 20, cursor: str | None = None) -> dict:
        """Every current seal record, core-ordered and paged; reopened programs only when asked for."""
        limit = _limit(limit)
        since = _uncursor("seals", cursor)
        if since is not None and not isinstance(since, str):
            raise ValueError("invalid cursor for this question")
        entries = (ProgRecords.seals_latest(self.store) if include_reopened
                   else ProgRecords.seals_active(self.store))
        rows = [{"core": core, "program": f"[ap:{core}]", **entry}
                for core, entry in sorted(entries.items()) if since is None or core > since]
        return self._answer(items=rows[:limit], more=len(rows) > limit,
                            cursor=_cursor("seals", rows[limit - 1]["core"]) if len(rows) > limit else None)

    # @beacon[
    #   id=engine-room@Room.seal_preview,
    #   slice_labels=opc-room-api,opc-engine,opc-program-core,
    #   kind=ast,
    #   comment=Everything sealing this program now would settle, read-only inside one snapshot: the current seal, open typed waits, the open conductor tenure, pending messages and wakes, in-flight messages, open Docket decisions and their active Desk cards; an unmigrated store answers prog_migration_pending.,
    # ]
    @_query
    def seal_preview(self, program: str) -> dict:
        """What sealing would settle now; never a write."""
        p = _handle(program)
        return self._answer(data=ProgRecords.preview_seal(self.store, p).to_dict())

    # @beacon[
    #   id=engine-room@Room.seal_queue,
    #   slice_labels=opc-room-api,opc-engine,opc-program-core,
    #   kind=ast,
    #   comment=The Manager App's Seal Queue as a narrow keyset page: the global pause and counters plus queued/running entries when active_only (default limit 20, cursor by queued_at and id); consumed by oc_carry_forward.seal_all_busy, and an unmigrated or unreadable store answers an error, never an idle queue.,
    # ]
    @_query
    def seal_queue(self, *, active_only: bool = False, limit: int = 20, cursor: str | None = None) -> dict:
        """The Seal Queue's global facts and its entry page."""
        limit = _limit(limit)
        after = _uncursor("seal_queue", cursor)
        if after is not None:
            if not (isinstance(after, list) and len(after) == 2 and isinstance(after[0], (int, float))
                    and not isinstance(after[0], bool) and isinstance(after[1], str)):
                raise ValueError("invalid cursor for this question")
            after = (float(after[0]), after[1])
        result = ProgRecords.seal_queue_status(self.store, active_only=active_only, limit=limit, after=after)
        entries, more = result["entries"], bool(result["has_more"])
        token = None
        if more and entries:
            last = entries[-1]
            token = _cursor("seal_queue", [float(last.get("queued_at") or 0.0), str(last.get("id") or "")])
        return self._answer(data={"paused": result["paused"], "deadlines": result["deadlines"],
                                  "docks": result["docks"], "entries": entries},
                            items=entries, more=more, cursor=token)

    # @beacon[
    #   id=engine-room@Room.bookkeeping_journals,
    #   slice_labels=opc-room-api,opc-program-core,
    #   kind=ast,
    #   comment=Page one program's operation journals newest-first through opaque keyset cursors strictly on the read-only store, fail-closed prog_migration_pending before cutover; never opens a writer store or writes SQLite.,
    # ]
    @_query
    def bookkeeping_journals(self, program: str, *, outcome: str | None = None, limit: int = 20,
                             cursor: str | None = None) -> dict:
        """Page one program's operation journals from the authoritative SQLite ledger, 20 per page."""
        _limit(limit)
        p = _handle(program)
        Bookkeeping.require_migrated(self.store)
        wanted = normalize_outcome(outcome) if outcome is not None else None
        items, more, next_cursor = Bookkeeping.list_journals(self.store, p, outcome=wanted, limit=limit,
                                                             cursor=cursor)
        return self._answer(data={"program": p, "outcome": wanted}, items=items, coverage={"prog": "ok"},
                            more=more, cursor=next_cursor)

    def _open_program_tenure(self, program: str) -> dict | None:
        """The program's open Conductor tenure, read from the one authority without admission or any write."""
        if not self._has_table("seats_tenures"):
            return None
        rows = self.store.read(
            "SELECT number, session FROM seats_tenures "
            "WHERE scope = ? AND role = 'conductor' AND state = 'open' "
            "ORDER BY number DESC, sub_ordinal DESC LIMIT 1", (f"program:{program}",))
        return dict(rows[0]) if rows else None

    def _session_live(self, session: str | None) -> bool:
        """Whether a tenure's session is still live: closed is resumable, absent or unknown is not live."""
        if not session:
            return False
        try:
            view = self.meta.session(session, index_only=True)
        except (NoSuchSession, NoSuchProgram, NoSuchSocket):
            return False
        return getattr(view, "lifecycle_state", None) in ("starting", "open", "closed")

    def _handoff_stuck(self, program: str, baton: dict) -> bool:
        """A live baton nobody will take: no open Conductor, another number, or a dead successor."""
        if not baton.get("handoff_active"):
            return False
        successor = baton.get("handoff_successor_n")
        holder = self._open_program_tenure(program)
        if holder is None:
            return True
        if successor is not None and int(holder.get("number") or 0) != int(successor):
            return True
        return not self._session_live(holder.get("session"))

    # @beacon[
    #   id=engine-room@allocator,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Check the reader floor before reading alloc_program_policy plus global and program alloc_look_state closures through allocator_providers.meter_families(), and also fold in oc_seat_posture.neon_validation_closed() (which reads private api-key-usage/neon-native-quota.json and antigravity.login_account()), retaining provenance and versions; unknown meters, unreadable storage or validation failure return unknown coverage without fallback.,
    # ]
    def allocator(self, program: str | None) -> dict:
        """Check the reader floor, then read policy and look closures; programless work uses the global look."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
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
            from allocator_providers import meter_families
            from oc_seat_posture import neon_validation_closed
            neon = neon_validation_closed()
            meters = meter_families()
            where = {}
            for family in (policy or {}).get("closed_families", []):
                where.setdefault(family, []).append("policy")
            look_closed, looks = set(), [r for r in (global_look, program_look) if r is not None]
            for look in looks:
                for account in set(look["hard_accounts"]) | set(look["closed_routes"]):
                    meter = str(account).split(":", 1)[0]
                    family = meters.get(meter)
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

    # ------------------------------------------------------------------ allocator extended reads

    def _allocator_extended(self) -> None:
        """Admit the 15-table generation inside the caller's own snapshot; a doubt is a typed failure, never an empty read."""
        from .alloc import CoverageError, present_extended
        if not present_extended(self.store):
            raise CoverageError("allocator extended tables are not present")
        rows = self.store.read("SELECT imported_w6_at FROM alloc_look_state WHERE scope='*'")
        if not rows or rows[0]["imported_w6_at"] is None:
            raise CoverageError("w6_cutover_import_required")

    @staticmethod
    def _alloc_json(row) -> dict:
        """One raw row with its bounded whole-row JSON columns decoded in Python; zero SQL JSON selection."""
        from .alloc import CoverageError
        data = dict(row)
        for key in ("start_cmd_json", "window_ledger_json", "demand_exposure_json", "roles_json",
                    "acting_on_json", "spend_seen_json", "login_stands_json", "closed_families_json",
                    "credit_at_change_json", "line_credit_at_change_json", "detail_json"):
            if isinstance(data.get(key), str):
                try:
                    data[key.removesuffix("_json")] = json.loads(data[key])
                except (TypeError, ValueError) as error:
                    raise CoverageError(f"invalid allocator row: {key}: {error}") from error
        return data

    @staticmethod
    def _where(parts) -> tuple[str, tuple]:
        """Assemble WHERE clauses: a None value omits its clause, a False value adds a bare predicate with no argument."""
        clauses, args = [], []
        for clause, value, *extra in parts:
            if value is None:
                continue
            clauses.append(clause)
            if value is not False:
                args.append(value)
                args.extend(extra)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), tuple(args)

    # @beacon[
    #   id=engine-room@allocator_queue,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Check the reader floor before reading the typed program queue from one read-only WAL snapshot: filters by canonical program and exact class, hides removed rows unless asked, orders by sort_order then queue_key, and decodes the bounded JSON ledgers in Python. Extended storage absent or not yet imported fails closed with CoverageError; an ordinary empty queue is a successful empty answer.,
    # ]
    def allocator_queue(self, *, program: str | None = None, class_name: str | None = None,
                        include_removed: bool = False) -> dict:
        """Check the reader floor, then list the queue; an empty table is a success, never a coverage failure."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        from .alloc import canonical_program
        with self.store.read_snapshot():
            self._allocator_extended()
            where, args = self._where((
                ("program=?", canonical_program(program) if program is not None else None),
                ("state!='removed'", False if not include_removed else None),
                ("class=?", str(class_name) if class_name is not None else None),
            ))
            rows = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_queue" + where + " ORDER BY sort_order, queue_key", args)]
        return self._answer(items=rows, data={"count": len(rows), "items": rows}, coverage={"allocator": "ok"})

    # @beacon[
    #   id=engine-room@allocator_holds,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Check the reader floor before reading program holds from one read-only WAL snapshot with their normalized [ap:CORE] blockers. Active-only reads omit lifted and released holds; all-hold reads include them. Absent extended storage fails closed, an empty hold set is a successful empty answer.,
    # ]
    def allocator_holds(self, *, program: str | None = None, active_only: bool = True) -> dict:
        """Check the reader floor, then list active holds (or all history) with blockers inside one snapshot."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        from .alloc import canonical_program
        with self.store.read_snapshot():
            self._allocator_extended()
            where, args = self._where((
                ("program=?", canonical_program(program) if program is not None else None),
                ("state='active'", False if active_only else None),
            ))
            rows = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_holds" + where + " ORDER BY held_at DESC, hold_id", args)]
            blockers: dict[str, list[str]] = {}
            for row in self.store.read("SELECT hold_id, blocker_program FROM alloc_hold_blockers"):
                blockers.setdefault(row["hold_id"], []).append(row["blocker_program"])
        rows = [{**row, "blockers": blockers.get(row["hold_id"], [])} for row in rows]
        return self._answer(items=rows, data={"count": len(rows), "items": rows}, coverage={"allocator": "ok"})

    def allocator_spikes(self, *, active_only: bool = False, family: str | None = None) -> dict:
        """Check the reader floor, then list spikes; an empty family set means every family."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        with self.store.read_snapshot():
            self._allocator_extended()
            where, args = self._where((("state IN ('pending','late','started')", False if active_only else None),))
            spikes = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_spikes" + where + " ORDER BY starts_at, spike_id", args)]
            programs: dict[str, list[str]] = {}
            families: dict[str, list[str]] = {}
            for row in self.store.read("SELECT spike_id, program FROM alloc_spike_programs"):
                programs.setdefault(row["spike_id"], []).append(row["program"])
            for row in self.store.read("SELECT spike_id, family FROM alloc_spike_families"):
                families.setdefault(row["spike_id"], []).append(row["family"])
        rows = [{**spike, "programs": programs.get(spike["spike_id"], []),
                 "families": families.get(spike["spike_id"], [])} for spike in spikes]
        if family is not None:
            rows = [spike for spike in rows if not spike["families"] or family in spike["families"]]
        return self._answer(items=rows, data={"count": len(rows), "items": rows}, coverage={"allocator": "ok"})

    # @beacon[
    #   id=engine-room@allocator_ladders,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Check the reader floor before reading ladders from one read-only WAL snapshot: raw scoped ladders with their ordered rungs, or the resolved caller-scoped view per §6.2 #4 — overlay_scope None composes program over global only and never applies boom, a non-resolved read filters to exactly the named program and/or crunch overlay, banned rungs are never returned, a crunch overlay replaces only preferred/acceptable/last_resort while preserving company_facing, roles, no_chinese and cash routes, a program override with no roles keeps the inherited global roles, and effective cash excludes cash_route_ok rungs only while the global dollar budget is closed.,
    # ]
    def allocator_ladders(self, *, program: str | None = None, overlay_scope: str | None = None,
                         resolved: bool = False) -> dict:
        """Check the reader floor, then read ladders; resolution never applies an overlay the caller did not name."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        from .alloc import canonical_program
        prog = canonical_program(program) if program is not None else None
        with self.store.read_snapshot():
            self._allocator_extended()
            ladders = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_ladders ORDER BY ladder_id")]
            rungs = [dict(r) for r in self.store.read(
                "SELECT * FROM alloc_ladder_rungs ORDER BY ladder_id, tier, ordinal")]
            budget_rows = self.store.read("SELECT openrouter_dollars_a_day FROM alloc_look_state WHERE scope='*'")
        if not resolved:
            selected = [row for row in ladders
                        if (prog is None or (row["scope_kind"] == "program" and row["scope_key"] == prog))
                        and (overlay_scope is None or (row["scope_kind"] == "crunch_overlay"
                                                       and row["scope_key"] == overlay_scope))]
            ids = {row["ladder_id"] for row in selected}
            items = [{**row, "rungs": [rung for rung in rungs if rung["ladder_id"] == row["ladder_id"]]}
                     for row in selected]
            return self._answer(items=items, data={"count": len(items), "items": items}, coverage={"allocator": "ok"})
        budget = budget_rows[0]["openrouter_dollars_a_day"] if budget_rows else None
        cash_open = budget is None or (isinstance(budget, (int, float)) and not isinstance(budget, bool)
                                       and budget > 0)
        tiers = ("preferred", "acceptable", "last_resort", "company_facing")
        empty = {"preferred": [], "acceptable": [], "last_resort": [], "company_facing": []}
        views: dict[str, dict] = {}
        cash_routes: set[str] = set()
        for scope in (("global", "*"), ("crunch_overlay", overlay_scope), ("program", prog)):
            kind, key = scope
            if key is None:
                continue
            for row in ladders:
                if row["scope_kind"] != kind or row["scope_key"] != key or not row["enabled"]:
                    continue
                name = row["ladder_name"]
                entry = views.setdefault(name, {"ladder_name": name, "roles": [], "no_chinese": 0,
                                                **{tier: [] for tier in tiers}})
                found = {tier: [] for tier in tiers}
                for rung in rungs:
                    if rung["ladder_id"] != row["ladder_id"]:
                        continue
                    if rung.get("banned"):
                        continue
                    if rung["cash_route_ok"] and not cash_open:
                        continue
                    if rung["cash_route_ok"]:
                        cash_routes.add(rung["agent"])
                    found.setdefault(rung["tier"], []).append(rung["agent"])
                if kind == "crunch_overlay":
                    for tier in ("preferred", "acceptable", "last_resort"):
                        entry[tier] = found[tier]
                else:
                    row_roles = list(row.get("roles") or [])
                    entry.update({"no_chinese": int(row["no_chinese"]), **found})
                    if kind == "global" or row_roles:
                        entry["roles"] = row_roles
        roles: dict[str, str] = {}
        for name, entry in views.items():
            for role in entry["roles"]:
                roles.setdefault(role, name)
        items = list(views.values())
        return self._answer(items=items, data={"ladders": views, "roles": roles, "items": items,
                                                "no_chinese": int(any(entry["no_chinese"]
                                                                      for entry in views.values())),
                                                "cash_routes": sorted(cash_routes)},
                            coverage={"allocator": "ok"})

    def allocator_directives(self, *, program: str | None = None, look_id: str | None = None,
                             disposition: str | None = None, limit: int = 20) -> dict:
        """Check the reader floor, then list directive revisions with normalized seat rungs, newest first."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        from .alloc import canonical_program
        _limit(limit)
        with self.store.read_snapshot():
            self._allocator_extended()
            where, args = self._where((
                ("program=?", canonical_program(program) if program is not None else None),
                ("look_id=?", look_id), ("disposition=?", disposition),
            ))
            rows = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_directives" + where + " ORDER BY created_at DESC LIMIT ?",
                (*args, limit))]
            seats: dict[str, list[dict]] = {}
            for row in self.store.read("SELECT * FROM alloc_directive_seats "
                                       "ORDER BY directive_id, rank_order"):
                seats.setdefault(row["directive_id"], []).append(dict(row))
        rows = [{**row, "seats": seats.get(row["directive_id"], [])} for row in rows]
        return self._answer(items=rows, data={"count": len(rows), "items": rows}, coverage={"allocator": "ok"})

    def allocator_actuations(self, *, program: str | None = None, directive_id: str | None = None,
                             kind: str | None = None, limit: int = 20) -> dict:
        """Check the reader floor, then list actuations; a program matches its subject or the root a start produced."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        from .alloc import canonical_program
        _limit(limit)
        where, args = [], []
        if program is not None:
            key = canonical_program(program)
            where.append("(subject=? OR started_root=?)")
            args.extend((key, key))
        if directive_id is not None:
            where.append("directive_id=?")
            args.append(directive_id)
        if kind is not None:
            where.append("kind=?")
            args.append(kind)
        with self.store.read_snapshot():
            self._allocator_extended()
            rows = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_actuations" + (" WHERE " + " AND ".join(where) if where else "")
                + " ORDER BY at DESC, actuation_id LIMIT ?", (*args, limit))]
        return self._answer(items=rows, data={"count": len(rows), "items": rows}, coverage={"allocator": "ok"})

    def allocator_loop_state(self) -> dict:
        """Check the reader floor, then read global loop state and every program's ledger in one snapshot."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        with self.store.read_snapshot():
            self._allocator_extended()
            look_rows = self.store.read("SELECT * FROM alloc_look_state WHERE scope='*'")
            queue = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_queue ORDER BY sort_order, queue_key")]
        look = self._alloc_json(look_rows[0]) if look_rows else None
        programs = {row["program"] or row["queue_key"]: {
            "queue_key": row["queue_key"], "program": row["program"], "state": row["state"],
            "version": row["version"], "pinned_until": row["pinned_until"],
            "pinned_directive_id": row["pinned_directive_id"], "start_attempted": row["start_attempted"],
            "started_root": row["started_root"], "window_ledger": row.get("window_ledger", {}),
            "demand_exposure": row.get("demand_exposure", []),
            "stand_since": row.get("stand_since"), "last_steer_at": row.get("last_steer_at"),
            "line_change_at": row.get("line_change_at"),
            "line_credit_initialized": row.get("line_credit_initialized"),
        } for row in queue}
        return self._answer(data={"look": look, "programs": programs}, coverage={"allocator": "ok"})

    def allocator_price_runs(self, *, program: str | None = None, run_id: str | None = None,
                             include_cells: bool = False, limit: int = 20) -> dict:
        """Check the reader floor, then list price runs with every typed cell column when asked."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        from .alloc import canonical_program
        _limit(limit)
        with self.store.read_snapshot():
            self._allocator_extended()
            where, args = self._where((
                ("program=?", canonical_program(program) if program is not None else None),
                ("run_id=?", run_id),
            ))
            runs = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_price_runs" + where + " ORDER BY created_at DESC LIMIT ?",
                (*args, limit))]
            cells: dict[str, list[dict]] = {}
            if include_cells:
                for row in self.store.read("SELECT * FROM alloc_price_cells ORDER BY run_id, cell_id"):
                    cells.setdefault(row["run_id"], []).append(dict(row))
        if include_cells:
            runs = [{**run, "cells": cells.get(run["run_id"], [])} for run in runs]
        return self._answer(items=runs, data={"count": len(runs), "items": runs}, coverage={"allocator": "ok"})

    def allocator_artifacts(self, *, look_id: str | None = None, artifact_kind: str | None = None,
                            limit: int = 20) -> dict:
        """Check the reader floor, then list artifacts; each file must be present with its matching SHA-256."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        from .alloc import CoverageError
        _limit(limit)
        with self.store.read_snapshot():
            self._allocator_extended()
            where, args = self._where((("look_id=?", look_id), ("artifact_kind=?", artifact_kind)))
            rows = [dict(r) for r in self.store.read(
                "SELECT * FROM alloc_artifacts" + where + " ORDER BY created_at DESC LIMIT ?",
                (*args, limit))]
        for row in rows:
            path = Path(row["path"])
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as error:
                raise CoverageError(f"artifact integrity failed for {row['artifact_id']}: {error}") from error
            if digest != row["sha256"]:
                raise CoverageError(f"artifact integrity failed for {row['artifact_id']}: sha256 mismatch")
        return self._answer(items=rows, data={"count": len(rows), "items": rows}, coverage={"allocator": "ok"})

    def allocator_notices(self, *, scope: str | None = None, state: str | None = None,
                          limit: int = 50) -> dict:
        """Check the reader floor before listing typed notices newest-seen first."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        _limit(limit)
        with self.store.read_snapshot():
            self._allocator_extended()
            where, args = self._where((("scope=?", scope), ("state=?", state)))
            rows = [self._alloc_json(r) for r in self.store.read(
                "SELECT * FROM alloc_notices" + where + " ORDER BY last_seen_at DESC, notice_id LIMIT ?",
                (*args, limit))]
        return self._answer(items=rows, data={"count": len(rows), "items": rows}, coverage={"allocator": "ok"})

    # @beacon[
    #   id=engine-room@allocator_report,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Check the reader floor before building the typed allocator_report/1 cockpit envelope from exactly one read-only WAL snapshot: look state, every queue row with only its active hold and that hold's blockers, program policies, spikes with programs and families, ladders with rungs, notices and artifacts, plus the generation map (look_version, ladders_revision, budget_revision, queue_versions, hold_versions, policy_versions). The snapshot is bound by its first read, so an interleaved commit yields one whole generation, never a mix.,
    # ]
    def allocator_report(self, *, look_id: str | None = None) -> dict:
        """Check the reader floor, then return one generation in one snapshot and one typed envelope."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        from .alloc import render
        with self.store.read_snapshot():
            self._allocator_extended()
            look_rows = self.store.read("SELECT * FROM alloc_look_state WHERE scope='*'")
            spike_programs: dict[str, list[str]] = {}
            for row in self.store.read("SELECT spike_id, program FROM alloc_spike_programs"):
                spike_programs.setdefault(row["spike_id"], []).append(row["program"])
            spike_families: dict[str, list[str]] = {}
            for row in self.store.read("SELECT spike_id, family FROM alloc_spike_families"):
                spike_families.setdefault(row["spike_id"], []).append(row["family"])
            snapshot = {
                "as_of": float(self.clock()),
                "look": self._alloc_json(look_rows[0]) if look_rows else None,
                "queue": [self._alloc_json(r) for r in self.store.read(
                    "SELECT * FROM alloc_queue ORDER BY sort_order, queue_key")],
                "holds": [self._alloc_json(r) for r in self.store.read(
                    "SELECT * FROM alloc_holds ORDER BY held_at DESC, hold_id")],
                "blockers": [dict(r) for r in self.store.read(
                    "SELECT hold_id, blocker_program FROM alloc_hold_blockers")],
                "policies": [self._alloc_json(r) for r in self.store.read(
                    "SELECT * FROM alloc_program_policy ORDER BY program")],
                "spikes": [self._alloc_json(r) for r in self.store.read(
                    "SELECT * FROM alloc_spikes ORDER BY starts_at, spike_id")],
                "spike_programs": spike_programs,
                "spike_families": spike_families,
                "ladders": [self._alloc_json(r) for r in self.store.read(
                    "SELECT * FROM alloc_ladders ORDER BY ladder_id")],
                "rungs": [dict(r) for r in self.store.read(
                    "SELECT * FROM alloc_ladder_rungs ORDER BY ladder_id, tier, ordinal")],
                "notices": [self._alloc_json(r) for r in self.store.read(
                    "SELECT * FROM alloc_notices ORDER BY last_seen_at DESC, notice_id")],
                "artifacts": [dict(r) for r in self.store.read(
                    "SELECT * FROM alloc_artifacts ORDER BY created_at DESC, artifact_id")],
            }
        return self._answer(data=render.build_report(snapshot, look_id=look_id),
                            coverage={"allocator": "ok"})

    # @beacon[
    #   id=engine-room@Room.programs,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read-only O(page) program listing with scoped seals threaded through Meta and WorkflowyRecords on this SAME Store inside ONE read_snapshot. Coverage fingerprints and event bounds choose canonical re-projection or keyset summaries with dirty and due overlays; never serves stale positive lifecycle or holder facts, preserves filters and opaque cursors, and fails closed on migration.,
    # ]
    @_query
    def programs(self, *, running: bool = False, status: str | None = None, kind: str | None = None,
                 include_sealed: bool = False, handles: Sequence[str] | None = None, limit: int = 20,
                 cursor: str | None = None, index_only: bool = True) -> dict:
        """List indexed programs with the same execution bundle as program detail (W4-E single-snapshot protocol)."""
        _limit(limit)
        if not index_only:
            raise ValueError("programs is strictly index_only")
        if status is not None and status not in ("sealed", "paused", "running", "waiting", "halted", "done", "UNKNOWN"):
            raise ValueError("invalid program status")
        if kind is not None and kind not in ("full", "quick"):
            raise ValueError("kind must be full or quick")
        wanted = None if handles is None else [_handle(handle) for handle in dict.fromkeys(handles)]
        key = _uncursor("programs", cursor)
        if key is not None:
            if not (isinstance(key, list) and len(key) == 2 and isinstance(key[0], bool) and isinstance(key[1], str)):
                raise ValueError("invalid programs cursor")
        if wanted == []:
            return self._answer(items=[], coverage=self.meta._listing(self.meta._coverage(now=float(self.clock()))))
        now = float(self.clock())
        try:
            # Seals and program summaries share this exact connection and WAL generation.
            with self.store.read_snapshot():
                seals = self.meta._seals(handles=wanted, store=self.store)
                index_present = index.present(self.store)
                coverage = self.meta._listing(self.meta._coverage(now=now))
                if not index_present:
                    coverage = {**coverage, "index": coverage_entry(
                        "absent", why="the keeper's Meta step has not run")}
                records_state = "silent" if seals is _SEALS_FAILED else "ok"
                if seals is _SEALS_FAILED:
                    coverage = {**coverage, "records": coverage_entry(
                        "silent", since=now, why="seals_batch_failed")}
                fingerprint = semantic_coverage_fingerprint(coverage, records_state=records_state,
                                                           index_present=index_present)
                cur = index.program_summary_cursor(self.store)
                bounds = self.store.read("SELECT MIN(id) AS floor, MAX(id) AS head FROM engine_events")[0]
                floor_id, head_id = bounds["floor"], bounds["head"]
                cur_event_id = int(cur.get("event_id", 0)) if cur is not None else 0
                unmaterialized = (
                    not index_present or cur is None
                    or cur.get("schema_version") != index.PROGRAM_SUMMARIES_SCHEMA_VERSION
                    or (floor_id is not None and cur_event_id < int(floor_id) - 1)
                    or cur_event_id > int(head_id or 0))
                if unmaterialized:
                    views = self.meta.programs(handles=wanted, include_work_facts=False, coverage=coverage,
                                               now=now, seals=seals)
                    return self._program_page([program_data(view) for view in views], running=running, status=status,
                                              kind=kind, include_sealed=include_sealed, limit=limit, key=key,
                                              coverage=coverage)
                mismatched = index.summary_coverage_mismatches(self.store, fingerprint, handles=wanted)
                if cur.get("coverage_fingerprint") != fingerprint or mismatched:
                    # Never serve a cached positive turn_live/holder/lifecycle from a mismatched fingerprint.
                    fresh = None
                    if wanted is not None:
                        fresh = list(wanted)
                    elif len(mismatched) <= 64:
                        combined = list(dict.fromkeys([*mismatched, *index.missing_summary_handles(self.store)]))
                        if len(combined) <= 64:
                            fresh = combined
                    if fresh is not None:
                        views = self.meta.programs(handles=fresh, include_work_facts=False, coverage=coverage,
                                                   now=now, seals=seals)
                        overlay = {view.handle: program_data(view) for view in views}
                        return self._program_overlay(overlay, set(fresh), wanted=wanted, running=running,
                                                     status=status, kind=kind, include_sealed=include_sealed,
                                                     limit=limit, key=key, coverage=coverage)
                    views = self.meta.programs(handles=None, include_work_facts=False, coverage=coverage,
                                               now=now, seals=seals)
                    return self._program_page([program_data(view) for view in views], running=running, status=status,
                                              kind=kind, include_sealed=include_sealed, limit=limit, key=key,
                                              coverage=coverage)
                dirty = index.dirty_program_summary_handles(
                    self.store, since_event_id=int(cur["event_id"]), kinds=(*PROG_KINDS, *SEATS_KINDS),
                    now=now, handles=wanted)
                if not dirty:
                    if wanted is not None:
                        stored = index.program_summaries_by_handles(self.store, wanted)
                        return self._program_page([entry["summary"] for entry in stored.values()],
                                                  running=running, status=status, kind=kind,
                                                  include_sealed=include_sealed, limit=limit, key=key,
                                                  coverage=coverage)
                    page = index.program_summaries_page(
                        self.store, running=running, status=status, kind=kind, include_sealed=include_sealed,
                        limit=limit, after=key)
                    items = [entry["summary"] for entry in page[:limit]]
                    more = len(page) > limit
                    return self._answer(
                        items=items, coverage=coverage, more=more,
                        cursor=_cursor("programs", [items[-1]["status"] != "running", items[-1]["program"]])
                        if more else None)
                if len(dirty) <= 64:
                    views = self.meta.programs(handles=sorted(dirty), include_work_facts=False,
                                               coverage=coverage, now=now, seals=seals)
                    overlay = {view.handle: program_data(view) for view in views}
                    return self._program_overlay(overlay, set(dirty), wanted=wanted, running=running,
                                                 status=status, kind=kind, include_sealed=include_sealed,
                                                 limit=limit, key=key, coverage=coverage)
                views = self.meta.programs(handles=wanted, include_work_facts=False, coverage=coverage,
                                           now=now, seals=seals)
                return self._program_page([program_data(view) for view in views], running=running, status=status,
                                          kind=kind, include_sealed=include_sealed, limit=limit, key=key,
                                          coverage=coverage)
        except ProgNotMigrated as error:
            return self._answer(error=("prog_migration_pending", str(error)))

    @staticmethod
    def _program_kept(data: dict, *, running: bool, status: str | None, kind: str | None,
                      include_sealed: bool) -> bool:
        if not include_sealed and status != "sealed" and data["status"] == "sealed":
            return False
        if running and data["status"] != "running":
            return False
        if status is not None and data["status"] != status:
            return False
        if kind is not None and data["kind"] != kind:
            return False
        return True

    def _program_page(self, rows, *, running: bool, status: str | None, kind: str | None, include_sealed: bool,
                      limit: int, key, coverage: dict) -> dict:
        """Filter, keyset-page and answer a list of canonical program data dicts (W4-E parity helper)."""
        rows = [data for data in rows
                if self._program_kept(data, running=running, status=status, kind=kind, include_sealed=include_sealed)]
        rows.sort(key=lambda data: (data["status"] != "running", data["program"]))
        if key is not None:
            rows = [data for data in rows if [data["status"] != "running", data["program"]] > key]
        more, items = len(rows) > limit, rows[:limit]
        return self._answer(items=items, coverage=coverage, more=more,
                            cursor=_cursor("programs", [items[-1]["status"] != "running", items[-1]["program"]])
                            if more else None)

    def _program_overlay(self, overlay: dict, dirty: set, *, wanted, running: bool, status: str | None,
                         kind: str | None, include_sealed: bool, limit: int, key, coverage: dict) -> dict:
        """Replace the dirty handles of an indexed page with fresh read-only data and answer in canonical order."""
        if wanted is not None:
            clean = [handle for handle in wanted if handle not in dirty]
            stored = index.program_summaries_by_handles(self.store, clean)
            rows = [entry["summary"] for entry in stored.values()]
        else:
            page = index.program_summaries_page(
                self.store, running=running, status=status, kind=kind, include_sealed=include_sealed,
                limit=limit + len(dirty) + 1, after=key)
            rows = [entry["summary"] for entry in page]
        rows = [data for data in rows if data["program"] not in dirty]
        rows.extend(overlay.values())
        return self._program_page(rows, running=running, status=status, kind=kind,
                                  include_sealed=include_sealed, limit=limit, key=key, coverage=coverage)

    # @beacon[
    #   id=engine-room@Room.holder,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read a program or standing holder with the canonical five-status program projection: no_row and sealed have null identity and state, while not_live and unknown retain open-tenure metadata only. Standing holders preserve root-tenure title, sub-ordinal, Dock identity and version.,
    # ]
    @_query
    def holder(self, target: str, *, fresh: bool = False, index_only: bool = False) -> dict:
        # A qualified program holder needs only one program read, not resolution followed by a second fresh walk.
        fields = ("canonical", "status", "session", "number", "backend", "state", "phase", "page", "since",
                  "title", "sub_ordinal", "dock_ap", "record_dock_uuid", "version", "reason", "why",
                  "tenure_state", "state_at", "state_source", "end_reason", "unknown_reason", "turn_live")
        if str(target).lower().startswith(("program:", "conductor:")):
            p = _handle(str(target).split(":", 1)[1])
            answer = self.program(p, fresh=fresh, index_only=index_only)
            if answer["data"] is not None:
                d = answer["data"]["holder"]
                answer["data"] = {"target": target, "canonical": f"program:{p}",
                                  **{k: d.get(k) for k in fields if k != "canonical"},
                                  "reason": d["why"]}
            return answer
        answer = self.resolve(target, fresh=fresh, index_only=index_only)
        if answer["data"] is None:
            return answer
        d = answer["data"]
        if d.get("kind") == "role" and d.get("role") in self.seats.roles.roles:
            held = self._standing_holder(d["role"])
            if held is not None:
                d = {**d, "title": held.get("title"), "sub_ordinal": held.get("sub_ordinal"),
                     "dock_ap": held.get("dock_ap"), "record_dock_uuid": held.get("record_dock_uuid"),
                     "version": held.get("version"), "page": held.get("page"),
                     "since": d.get("since") or held.get("started_at")}
        answer["data"] = {"target": target, **{k: d.get(k) for k in fields}}
        answer["data"]["backend"] = d.get("backend") or (
            rules.backend_of(d["session"]) if d.get("session") else None)
        answer["data"]["reason"] = d.get("reason") or d.get("why") or ""
        return answer

    def _tenure_item(self, row, views):
        """One tenure row with the 27-field projection every tenure answer shares."""
        sid = row.get("session")
        view = views.get(sid) if sid else None
        briefs = row.get("briefs")
        if not isinstance(briefs, list):
            try:
                briefs = json.loads(row.get("briefs_json") or "[]")
            except (TypeError, ValueError):
                briefs = []
        human = row.get("human_present")
        return {"scope": row.get("scope") or "", "role": row.get("role"),
                "number": int(row.get("number") or 0), "sub_ordinal": row.get("sub_ordinal") or "",
                "session": sid, "backend": row.get("backend"), "title": row.get("title"),
                "page": row.get("page"), "dock_ap": row.get("dock_ap"),
                "record_dock_uuid": row.get("record_dock_uuid"),
                "tenure_state": row.get("tenure_state") or row.get("state"),
                "state": (view.lifecycle_state if view and view.lifecycle_state else "unknown"),
                "phase": (view.phase if view and view.phase else "unknown"),
                "started_at": row.get("started_at"), "ended_at": row.get("ended_at"),
                "ending": row.get("ending"), "successor_of": row.get("successor_of"),
                "agent": row.get("agent"), "source": row.get("source"), "version": row.get("version"),
                "report_ap": row.get("report_ap"), "briefs": list(briefs),
                "authority": row.get("authority"), "entry_action": row.get("entry_action"),
                "human_present": None if human is None else bool(human),
                "model": row.get("model"), "variant": row.get("variant")}

    # @beacon[
    #   id=engine-room@Room.tenures,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Page tenure history in strict number DESC and sub_ordinal DESC order, explicitly disabling Meta's holder-first sort so older open sub-sessions cannot skip newer ended rows at a composite keyset boundary; joins session lifecycle and phase read-only.,
    # ]
    @_query
    @_listing
    def tenures(self, scope: str, *, limit: int = 20, cursor: str | None = None,
                index_only: bool = False) -> dict:
        """Page every root and sub-session row in the same strict composite order as its cursor."""
        _limit(limit)
        text = str(scope or "").strip()
        role = text.removeprefix("role:").lower()
        if role == "manager":
            role = self._role_name(role)
        if role in self.seats.roles.roles:
            rows = self.meta._read_seats_tenures(scope="", role=role, order_open_first=False)
            key_kind = f"tenures:role:{role}"
        else:
            p = _handle(text.removeprefix("program:").removeprefix("conductor:"))
            rows = self.meta._read_seats_tenures(scope=f"program:{p}", role="conductor", order_open_first=False)
            key_kind = f"tenures:{p}"
        key = _uncursor(key_kind, cursor)
        if key is not None:
            want = key if isinstance(key, list) and len(key) == 2 else [key, ""]
            try:
                floor = (int(want[0]), str(want[1] or ""))
            except (TypeError, ValueError):
                raise ValueError("invalid tenure cursor") from None
            rows = [r for r in rows if (int(r.get("number") or 0), str(r.get("sub_ordinal") or "")) < floor]
        more, page = len(rows) > limit, rows[:limit]
        views = self.meta.sessions([r["session"] for r in page if r.get("session")])
        items = [self._tenure_item(r, views) for r in page]
        return self._answer(items=items, more=more,
                            cursor=_cursor(key_kind, [items[-1]["number"], items[-1]["sub_ordinal"]])
                            if more else None)

    # @beacon[
    #   id=engine-room@Room.tenure,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read one exact seats_tenures tenure by canonical scope, number and sub_ordinal (role defaulting to conductor for a program and to the named standing role), joined to its session lifecycle; strictly read-only and not_found when the row is absent.,
    # ]
    @_query
    def tenure(self, scope: str, number: int, *, sub_ordinal: str = "", role: str | None = None,
               index_only: bool = False) -> dict:
        text = str(scope or "").strip()
        low = text.lower()
        if low.startswith(("program:", "conductor:")) or (role is None and _page_key(text) is not None):
            p = _handle(text.removeprefix("program:").removeprefix("conductor:"))
            canon_scope, canon_role = f"program:{p}", "conductor"
        else:
            name = str(role or text.removeprefix("role:") or "primary").lower()
            if name == "manager":
                name = self._role_name(name)
            if name not in self.seats.roles.roles:
                raise ValueError(f"no standing role {name!r} is declared")
            canon_scope, canon_role = "", name
        rows = self.meta._read_seats_tenures(scope=canon_scope, role=canon_role)
        row = next((r for r in rows if int(r.get("number") or 0) == int(number)
                    and str(r.get("sub_ordinal") or "") == str(sub_ordinal or "")), None)
        if row is None:
            return self._answer(error=("not_found", f"tenure {scope} #{number}{sub_ordinal} not found"))
        views = self.meta.sessions([row["session"]]) if row.get("session") else {}
        return self._answer(data=self._tenure_item(row, views))

    # @beacon[
    #   id=engine-room@Room.session,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read one prefixed session under the read-only table census so repeated schema probes share one catalog read; Meta supplies canonical lifecycle, phase and assessment, session_card alone decides lifecycle and unknown remains unknown_coverage. No pre-W1-F3 orthogonal-lifecycle bridge or private fallback rewrites the state.,
    # ]
    @_query
    @_listing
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
    #   comment=Page indexed session cohorts by since, programs, launcher IDs, literal SQL ID-prefix and case-insensitive typed-provider filters through batched canonical lifecycle projection. All 500-value partitions share one global recency and ID cursor; optional History-pruned members are deduplicated against live IDs and merged exactly in one read snapshot. No stored phase filter or per-session reconstruction.,
    # ]
    @_query
    @_listing
    def sessions(self, *, running: bool = False, program: str | None = None, kind: str | None = None,
                 state: str | None = None, lifetime_class: str | None = None, backend: str | None = None,
                 release_stuck: bool = False, limit: int = 20, cursor: str | None = None,
                 since: float | None = None, programs: Sequence[str] | None = None,
                 launched_by: Sequence[str] | None = None, include_history: bool = False,
                 provider: str | None = None, prefix: str | None = None) -> dict:
        """One exact live plus optional History page, with indexed cohort, typed provider and literal ID-prefix filters and no source writes."""
        from .meta.views import session_model
        _limit(limit)
        if program is not None and programs is not None:
            raise ValueError("program and programs are mutually exclusive")
        if include_history and program is None and programs is None:
            raise ValueError("include_history requires program or programs")
        if since is not None:
            since = float(since)
            if not math.isfinite(since):
                raise ValueError("since must be a finite epoch timestamp")
        if provider is not None and not isinstance(provider, str):
            raise ValueError("provider must be a string")
        if prefix is not None and not isinstance(prefix, str):
            raise ValueError("prefix must be a string")
        after_key = index.session_after(cursor)
        if state is not None and state not in (*rules.SESSION_STATES, "unknown"):
            raise ValueError("state must be starting, open, closed, ended or unknown")
        if backend is not None and backend not in ("claude", "opencode", "antigravity"):
            raise ValueError("backend must be claude, opencode or antigravity")
        if lifetime_class is not None and lifetime_class not in (*session_card.LIFETIME_CLASSES, "unknown"):
            raise ValueError("invalid lifetime class")
        if program is not None:
            program = _handle(program)
        if programs is not None:
            programs = list(dict.fromkeys(_handle(p) for p in programs))
        if launched_by is not None:
            launched_by = list(dict.fromkeys(_sid(sid) for sid in launched_by))
        snapshot = (include_history or len(programs or ()) > 500 or len(launched_by or ()) > 500)
        with (self.store.read_snapshot() if snapshot else nullcontext()):
            coverage = self.meta._listing(self.meta._coverage())
            if programs == [] or launched_by == [] or (running and state not in (None, "starting", "open")):
                return self._answer(items=[], coverage=coverage)
            rows, after = [], cursor
            stuck_ids = close_state.release_stuck_sessions(self.store) if release_stuck else None
            # Running and concrete states exclude unknown evidence, even when a stored state was retained.
            while len(rows) <= limit:
                batch = index.sessions(
                    self.store, program=program, programs=programs, since=since, launched_by=launched_by,
                    state=(("starting", "open") if state is None else state) if running else (
                        None if state == "unknown" else ("closed", "ended") if state == "ended" else state),
                    kind=kind, lifetime_class=None if lifetime_class == "unknown" else lifetime_class,
                    backend=backend, limit=limit + 1, cursor=after, prefix=prefix)
                if not batch:
                    break
                for row in batch:
                    if provider is not None:
                        facts = row.get("facts") or {}
                        card = facts.get("card1") if isinstance(facts.get("card1"), dict) else {}
                        display = card.get("display") if isinstance(card.get("display"), dict) else {}
                        labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
                        model = session_model(
                            facts.get("model") or display.get("actual_model") or labels.get("model"))
                        if not model or not model["provider"] or model["provider"].casefold() != provider.casefold():
                            continue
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
            if include_history:
                handles = [program] if program is not None else programs
                port = self.meta.feeds.get("history")
                try:
                    if port is None:
                        raise StoreError("History's batched archive reader is unavailable")
                    pruned = port.pruned_for_programs(handles)
                except Exception as error:
                    return self._answer(data={"state": "unknown"},
                        coverage={**coverage, "history": coverage_entry("silent", why=str(error))},
                        error=("unknown_coverage", f"History members are unreadable: {error}"))
                coverage = {**coverage, "history": coverage_entry("ok")}
                history_rows = {r["id"]: _history_session_row(r, p, now=self.clock())
                                for p, members in pruned.items() for r in members if r.get("id")}
                # Only History candidates are checked against live identity. A live row wins even
                # if it is outside this page or does not satisfy the optional display filters.
                for sid in index.existing_program_session_ids(self.store, handles, history_rows):
                    history_rows.pop(sid, None)
                history = []
                for row in history_rows.values():
                    if running or (state not in (None, "ended")) or launched_by is not None or release_stuck:
                        continue
                    if kind is not None and row.get("kind") != kind:
                        continue
                    if backend is not None and row.get("backend") != backend:
                        continue
                    if lifetime_class not in (None, "unknown"):
                        continue
                    if prefix is not None and not str(row.get("id") or "").startswith(prefix):
                        continue
                    if provider is not None:
                        model = session_model((row.get("facts") or {}).get("model"))
                        if not model or not model["provider"] or model["provider"].casefold() != provider.casefold():
                            continue
                    key = index.session_sort_key(row)
                    if (after_key is not None and key >= after_key) or (since is not None and key[0] < since):
                        continue
                    history.append(row)
                history.sort(key=index.session_sort_key, reverse=True)
                rows = list(heapq.merge(rows, history[:limit + 1], key=index.session_sort_key, reverse=True))[:limit + 1]
            more = len(rows) > limit
            selected = rows[:limit]
            views = self.meta.sessions([r["id"] for r in selected], rows={r["id"]: r for r in selected},
                                       coverage=coverage)
            items = [_session_data(views[r["id"]]) for r in selected]
            return self._answer(items=items, coverage=coverage, more=more,
                                cursor=index.session_cursor(selected[-1]) if more else None)

    # @beacon[
    #   id=engine-room@Room.program_reach,
    #   slice_labels=opc-room-api,opc-engine,opc-history,
    #   kind=ast,
    #   comment=Read non-warm live member ID sets and program kinds in one snapshot, then union with one batched read-only History archive summary. Exact identity union prevents double counts and retains members aged out of the live index; unavailable history fails closed.,
    # ]
    @_query
    @_listing
    def program_reach(self, handles: Sequence[str], *, include_history: bool = True) -> dict:
        """Exact per-program session reach without projecting or draining every session."""
        wanted = list(dict.fromkeys(_handle(handle) for handle in handles))
        with self.store.read_snapshot():
            live = index.program_session_ids(self.store, wanted)
            kinds = index.program_kinds(self.store, wanted)
            coverage = {"store": "ok"}
            archive = {}
            if include_history and wanted:
                try:
                    port = self.meta.feeds.get("history")
                    if port is None:
                        raise StoreError("History's batched archive reader is unavailable")
                    archive = port.program_members_summary(wanted)
                except Exception as error:
                    return self._answer(data={"state": "unknown"},
                        coverage={**coverage, "history": coverage_entry("silent", why=str(error))},
                        error=("unknown_coverage", f"History reach is unreadable: {error}"))
                coverage["history"] = coverage_entry("ok")
            programs = {}
            for handle in wanted:
                member = live.get(handle) or {}
                old = archive.get(handle) or {}
                live_ids, archive_ids = set(member.get("ids") or ()), set(old.get("ids") or ())
                times = [at for at in (member.get("first_created_at"), old.get("first_created_at")) if at is not None]
                programs[handle] = {"session_count": len(live_ids | archive_ids),
                    "first_created_at": min(times) if times else None, "kind": kinds.get(handle),
                    "history_count": len(archive_ids), "history_first_at": old.get("first_created_at")}
            return self._answer(data={"programs": programs}, coverage=coverage)

    # @beacon[
    #   id=engine-room@Room.sessions_by_id,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read many exact session IDs in one batched view read, with the same canonical data as index-only session reads and absence only for IDs the index lacks. Check the live reader floor before touching rows; this dict-shaped API raises StaleBuildError for its caller's existing coverage boundary rather than changing its return shape.,
    # ]
    @_listing
    def sessions_by_id(self, ids) -> dict:
        """``session(id, index_only=True)`` data for each of ``ids`` at once: ``{id: data}`` in one batched read, and
        only ids the index holds (an absent id is the caller's to answer for). A store failure raises
         ``StoreError``/``sqlite3.Error``: the caller's coverage decision, as ``_query``'s."""
        self.store.check_reader_floors()
        wanted = [sid for sid in dict.fromkeys(ids or ()) if isinstance(sid, str) and sid]
        if not wanted:
            return {}
        rows = {}
        for at in range(0, len(wanted), 500):
            chunk = wanted[at:at + 500]
            rows.update((r["id"], r) for r in index.sessions(self.store, ids=chunk))
        views = self.meta.sessions(list(rows), rows=rows)
        return {sid: _session_data(views[sid]) for sid in rows}

    # @beacon[
    #   id=engine-room@Room.session_evidence,
    #   slice_labels=opc-room-api,opc-host-callers,opc-programs,
    #   kind=ast,
    #   comment=The App Hub's stored card evidence for exact session IDs on its existing Store: batched keeper-owned Meta rows plus the OpenCode feed writer age and the typed singleton's index identity. Feed cursors stay cohort-scoped; no native observation, second reader, schema write or lifecycle re-projection occurs, and seat_turn consumes the published rows through its canonical card adapter.,
    # ]
    @_query
    @_listing
    def session_evidence(self, ids) -> dict:
        """Stored inputs for seat_turn's existing card projection, on the caller's read snapshot."""
        wanted = list(dict.fromkeys(ids or ()))
        rows = {}
        for at in range(0, len(wanted), 500):
            rows.update((row["id"], row) for row in index.sessions(self.store, ids=wanted[at:at + 500]))
        cursors = index.cursors(self.store, feeds=("opencode",))
        at = (cursors.get("opencode") or {}).get("at")
        age = max(0.0, (self.clock() - at) * 1000) if isinstance(at, (float, int)) else None
        writer = {"tick_age_ms": age, "stalled": age is None or age > session_card.WRITER_STALL_MS["engine"]}
        identity = (index.index_meta(self.store) or {}).get("index_identity")
        return self._answer(data={"rows": rows, "writer": writer,
                                  "identity": identity})

    # @beacon[
    #   id=engine-room@Room.active_conductor_blocker,
    #   slice_labels=opc-room-api,opc-engine,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=The single active-Conductor launch guard: a total 7-rule predicate over the current open holder only, retired tenures reported as non-blocking diagnostics, unknown or non-current evidence failing closed, and an explicit block for a closed-but-socket-occupied holder.,
    # ]
    @_query
    def active_conductor_blocker(self, program: str, caller_session: str | None = None, *,
                                 fresh: bool = True, index_only: bool = False) -> dict:
        """Whether another open Conductor currently blocks a launch: True, False, or fail-closed None."""
        _modes(fresh, index_only)
        p = _handle(program)
        caller = _sid(caller_session) if caller_session is not None else None
        prog = self.program(p, fresh=fresh, index_only=index_only)
        holder = (prog.get("data") or {}).get("holder") or {}
        try:
            view = self.meta.program(p, index_only=True)
        except NoSuchProgram:
            view = None
        retired = []
        for tenure in (getattr(view, "tenures", None) or ()):
            sid = tenure.get("session")
            if not sid or sid == holder.get("session") or tenure.get("lifecycle_state") not in ("starting", "open"):
                continue
            try:
                mine = self.holds(f"program:{p}", session=sid, index_only=True)
            except (ValueError, NoSuchSession):
                continue
            if ((mine.get("data") or {}).get("ok")) is False:
                retired.append({"session": sid, "number": tenure.get("number"),
                                "state": tenure.get("lifecycle_state"), "phase": tenure.get("phase")})

        blocked, code, reason = None, None, ""
        sdata = None
        if (prog.get("ok") is False or prog.get("error") is not None
                or holder.get("status") == "unknown"):
            blocked, code = None, "unknown_coverage"
            reason = (holder.get("why") or (prog.get("error") or {}).get("message")
                      or "program holder coverage is unknown")
        elif holder.get("status") in ("no_row", "not_live", "sealed") or not holder.get("session"):
            blocked = False
            code = "sealed" if holder.get("status") == "sealed" else "no_open_holder"
            reason = holder.get("why") or "no open Conductor holder"
        elif caller is not None and holder["session"] == caller:
            blocked, code = False, "caller_is_holder"
            reason = f"caller {caller} is the current open Conductor holder"
        else:
            sess = self.session(holder["session"], fresh=fresh, index_only=index_only)
            sdata = sess.get("data") or {}
            assessment = sdata.get("assessment") or {}
            obs = assessment.get("observation") or {}
            obs_status = obs.get("status")
            state = sdata.get("state")
            turn_live = sdata.get("turn_live")
            occupied = sdata.get("socket_occupied")
            if (not sdata or obs_status != "current" or state not in ("starting", "open", "closed", "ended")
                    or (state != "ended" and (turn_live is None or occupied is None))):
                blocked, code = None, "holder_observation_unknown"
                reason = (f"holder {holder['session']} observation is {obs_status or 'unknown'}"
                          + (f": {obs['why']}" if isinstance(obs, dict) and obs.get("why") else ""))
            elif state == "ended":
                blocked, code = False, "holder_ended"
                reason = f"the current holder {holder['session']} has ended"
            elif turn_live is True or occupied is True:
                blocked = True
                code = "holder_turn_live" if turn_live is True else "holder_socket_occupied"
                reason = (f"the current holder {holder['session']} is "
                          + ("mid-turn" if turn_live is True else "holding its socket"))
            else:
                blocked, code = False, "holder_idle"
                reason = f"the current holder {holder['session']} is idle and unoccupied"
        answer = self._answer(data={"program": p, "blocked": blocked, "code": code, "reason": reason,
                                    "holder": holder or None,
                                    "session": sdata,
                                    "retired_draining": retired},
                              coverage={"index": coverage_entry("ok")},
                              stale=[reason] if blocked is None else (),
                              error=("unknown_coverage", reason) if blocked is None else None)
        answer["ok"] = blocked is not None
        return answer

    # @beacon[
    #   id=engine-room@Room.holds,
    #   slice_labels=opc-room-api,opc-engine,opc-addressing,
    #   kind=ast,
    #   comment=Read program or standing authority without writes or YAML fallback; primary authority filters to root sub_ordinal='', so concurrent sub-sessions never hold role:primary. Definitive false is a successful query and unread coverage returns ok None; elected fallbacks and typed Hold decoding remain shared.,

    # ]
    @_query
    def holds(self, scope: str, *, session: str | None = None, role: str = "conductor",
              fresh: bool = False, index_only: bool = False) -> dict:
        """Check root holder authority, excluding primary sub-sessions and failing closed on unread coverage."""
        _modes(fresh, index_only)
        caller = session if session is not None else calling_session()
        if not caller:
            raise ValueError("session is required when this process names no calling session")
        sid = _sid(caller)
        data = {"ok": None, "scope": "", "role": role, "session": sid, "holder_session": None,
                "holder_number": None, "ended_reason": None, "coverage": {}, "refusal": None,
                "refusal_code": None}
        coverage = {"store": "silent"}
        try:
            self.store.check_reader_floors()
            coverage = self.meta._coverage()
            text = str(scope or "").strip()
            low = text.lower()
            if not text or low.startswith("role:") or low in ("manager", *self.seats.roles.roles):
                name = self._role_name(low, role)
                data.update(scope=f"role:{name}", role=name)
                if not self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_tenures'"):
                    return self._holds_unknown(data, coverage, "standing tenures table not present")
                rows = self._standing(role=name, root_only=(name == "primary"))
                current = self._standing_holder(name)
                mine = next((r for r in rows if r["session"] == sid), None)
                if mine is None and current and current["role"] != name:
                    mine = next((r for r in self._standing(role=current["role"],
                                                          root_only=(current["role"] == "primary"))
                                 if r["session"] == sid), None)
                hold = Hold("", name, sid, _tenure(mine) if mine else None, _tenure(current) if current else None)

                data.update(ok=hold.ok, holder_session=current["session"] if current else None,
                            holder_number=current["number"] if current else None,
                            ended_reason=None if hold.ok else (mine.get("ending") if mine else
                                                               "not_holder" if current else "unheld"),
                            refusal=hold.refusal)
                if hold.ok:
                    data["refusal_code"] = None
                elif mine is not None and current is not None and (
                        mine.get("session") != current.get("session") or mine.get("ending")):
                    data["refusal_code"] = "retired"
                elif current is not None:
                    data["refusal_code"] = "not_holder"
                else:
                    data["refusal_code"] = "unheld"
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
                    data.update(ok=False, ended_reason="sealed", refusal_code="sealed",
                                refusal=f"Program {p} is sealed; end your turn.")
                elif holder and holder.get("session") == sid:
                    data["ok"] = True
                elif holder and any(t.get("session") == sid and int(t.get("number") or 0) < int(number or 0)
                                    for t in view.tenures):
                    data.update(ok=False, ended_reason="handed_over", refusal_code="retired",
                                refusal=f"You are retired: Conductor -{number:03d} holds {p}; end your turn.")
                elif reading.status == rules.ConductorStatus.NOT_LIVE:
                    data.update(ok=False, ended_reason="not_live", refusal_code="not_live",
                                refusal=f"Conductor authority is not live for {p} ({reading.why}); nothing changed.")
                elif reading.status == rules.ConductorStatus.NO_ROW:
                    data.update(ok=False, ended_reason="unheld", refusal_code="unheld",
                                refusal=f"No Conductor holds {p}; nothing changed.")
                else:
                    data.update(ok=False, ended_reason="not_holder", refusal_code="not_holder",
                                refusal=f"You do not hold Conductor for {p} (Conductor -{number:03d} holds {p}); nothing changed.")
            answer = self._answer(data=data, coverage=coverage)
            data["coverage"] = dict(answer["coverage"])
            return answer
        except StaleBuildError as error:
            return self._holds_unknown(data, {"store": "stale_build"}, str(error))
        except (StoreError, sqlite3.Error, OSError) as error:
            return self._holds_unknown(data, {"store": "silent"}, str(error))

    def _holds_unknown(self, data, coverage, why):
        data.update(ok=None, holder_session=None, holder_number=None, ended_reason=None,
                    refusal_code="unknown_coverage")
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
    #   comment=Read keeper standing duty watch backlog and durable close and release health without ensure or native calls. Preserve exact list-shaped stuck receipts and the single terminating slot count; absent active witnesses or keeper state stay unknown and known faults are never green. Also project the read-only 13-key host view from memoized closes.health with read-time wall-clock staleness, keeper age and restore-marker gating: zero host RPCs and zero SQL writes, and a stale observation never reads observer or lifecycle activity as live.,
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
        host = close_state.host_health_view(
            self.store, now=now, keeper_stale=keeper["stale"],
            store_restore_marker=self.store.restore_marker_state())
        data = {"status": "degraded" if degraded else "unknown" if unknown else "ok",
                "keeper": keeper, "roles": roles, "watch_backlog": self.meta.reaping(now=now),
                "closes": closes, "host": host}
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.socket,
    #   slice_labels=opc-room-api,opc-engine,
    #   kind=ast,
    #   comment=Read one Workflowy socket's program, leg status, and keyset-paged attributed sessions (newest first) from Meta (indexed, cold, or fresh=True).,
    # ]
    @_query
    @_listing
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
    #   comment=Page one conversation through the sole complete-copy reader with last/around/grep/cursor/original and optional bodies. Always project normalized tool_states without body payloads; missing copies remain copy_unavailable.,
    # ]
    @_query
    def turns(self, sid: str, *, last: int = 20, around: str | None = None, grep: str | None = None,
              body: bool = False, include_tool_bodies: bool = False, tool_name_filter: str | None = None,
              original: bool = False, limit: int = 20, cursor: str | None = None) -> dict:
        """Read one copy's turns with compact tool states independently of opt-in tool bodies."""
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
                    "tool_count": len(tools),
                    "tool_states": [{"name": str(p.get("name") or "?"),
                                     "state": str((p.get("state") or {}).get("status", "?"))} for p in tools],
                    "usage": message.get("usage") or message.get("tokens")}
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

    # @beacon[
    #   id=engine-room@Room.keeper,
    #   slice_labels=opc-room-api,opc-engine,opc-programs,
    #   kind=ast,
    #   comment=Keeper heartbeat freshness and the typed meta_index_meta index identity from primary-key rows only, so AppRoomHub detects index rebuilds and store replacement without a retired cursor row, second reader or PRAGMA side channel; absent, stale and silent remain explicit.,
    # ]
    @_query
    def keeper(self, *, now: float | None = None) -> dict:
        """Keeper heartbeat freshness at ``now`` and the typed index identity used by the Hub's store witness."""
        now = float(self.clock() if now is None else now)
        rows = self.store.read("SELECT started_at, ended_at FROM engine_heartbeat WHERE id=1")
        beat = rows[0] if rows else {}
        at = (max(float(beat["started_at"] or 0), float(beat["ended_at"] or 0)) if rows else None)
        age = None if at is None else now - at
        state = "silent" if at is None else "stale" if age > STALE_AFTER else "ok"
        why = None if state == "ok" else (
            "the keeper has recorded no heartbeat yet" if at is None else f"the keeper heartbeat is {age:.0f} s old")
        identity = (index.index_meta(self.store) or {}).get("index_identity")
        return self._answer(data={"present": bool(rows), "last_at": at, "age_s": age, "state": state,
                                  "store_identity": identity,
                                  "stale": state != "ok", "why": why}, coverage={"store": "ok"})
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
    def mail_get(self, message_id: int | str | None = None, *, key: str | None = None, body: bool = False) -> dict:
        """Read one envelope, records and attempts by id OR retained unique key, never migrating or sending."""
        if (message_id is None) == (key is None):
            raise ValueError("mail_get requires exactly one message id or key")
        mid = _parse_mail_id(message_id) if message_id is not None else None
        label = f"M-{mid}" if mid is not None else f"with key {key!r}"
        if not self._has_table("msg_messages"):
            return self._answer(error=("not_found", f"no message {label}"))
        rows = (self.store.read("SELECT * FROM msg_messages WHERE key = ?", (key,)) if key is not None else
                self.store.read("SELECT * FROM msg_messages WHERE id = ?", (mid,)))
        if not rows:
            return self._answer(error=("not_found", f"no message {label}"))
        mid = int(rows[0]["id"])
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

    # @beacon[
    #   id=engine-room@Room.mail_health,
    #   slice_labels=opc-room-api,opc-engine-check,
    #   kind=ast,
    #   comment=The sole Mail and Desk delivery-health oracle in one read snapshot, scoped by sender and kinds and excluding legacy mail. Resolve holders once per recipient and program; halted programs with no tenure and sealed returns are informational, while live or dead holders, unheld roles and non-sealed returns remain explicit alarms. Unreadable holder coverage fails closed.,
    # ]
    @_query
    def mail_health(self, *, now=None, sender: str | None = None, kinds: Sequence[str] | None = None,
                    overdue_pending_s=900.0, stuck_sending_s=600.0,
                    unresolved_uncertain_s=600.0) -> dict:
        """Read mailbox liveness in one snapshot; durable uncertainty alone is not a fault.

        Recipient resolution reuses Room's canonical index-only reader (including open seats_tenures), rather than
        inventing a second routing predicate. Lists contain envelope/attempt facts, never message bodies.
        """
        at = float(self.clock() if now is None else now)
        empty = {"available": False, "overdue_pending": [], "stuck_sending": [], "actionable_uncertain": [],
                 "returned": [], "active_work_count": 0, "waiting_no_holder_count": 0,
                 "durable_uncertain_count": 0, "sealed_returned_count": 0}
        with self.store.read_snapshot() as snap:
            if not self._has_table("msg_messages"):
                return self._answer(data=empty, coverage={})
            conditions, scope_args = ["m.legacy = 0"], []
            if sender is not None:
                conditions.append("m.sender = ?")
                scope_args.append(sender)
            if kinds is not None:
                kinds = list(dict.fromkeys(kinds))
                if not kinds:
                    return self._answer(data={**empty, "available": True}, coverage={})
                conditions.append("m.kind IN (" + ",".join("?" * len(kinds)) + ")")
                scope_args.extend(kinds)
            scope = " AND ".join(conditions)
            overdue, waiting = [], 0
            holders = {}
            candidates = snap.read(
                'SELECT m.id, m.recipient, m.program, m.created_at, m.not_before FROM msg_messages m WHERE '
                + scope + ' AND m.state = \'pending\' AND m."when" = \'now\' '
                'AND COALESCE(m.not_before, m.created_at) < ? ORDER BY m.id',
                (*scope_args, at - overdue_pending_s))
            for row in candidates:
                recipient = row["recipient"]
                key = (recipient, row["program"])
                if key not in holders:
                    resolved = self.resolve(recipient, index_only=True, fallback_program=row["program"])
                    if ((resolved.get("error") or {}).get("code") == "unknown_coverage"
                            or (resolved.get("data") or {}).get("status") == "unknown"):
                        return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                            error=("unknown_coverage", "mail recipient holder is unreadable"))
                    holders[key] = resolved.get("data") or {}
                held = holders[key]
                status = held.get("status")
                canonical = str(held.get("canonical") or recipient)
                is_program = canonical.lower().startswith(("program:", "conductor:"))
                is_role = canonical.lower().startswith("role:") or canonical.lower() == "manager"
                if is_program and status == "no_row":
                    waiting += 1
                elif ((status == "live" and held.get("session") and held.get("state") in ("starting", "open", "closed"))
                      or status == "not_live" or (is_role and status == "unheld")):
                    overdue.append({"id": int(row["id"]), "mail_id": f"M-{row['id']}", "recipient": recipient,
                                    "age_s": at - float(row["not_before"] if row["not_before"] is not None
                                                        else row["created_at"]), "holder_status": status})
            sending, uncertain, durable = [], [], 0
            if self._has_table("msg_attempts"):
                sending = [dict(row) for row in snap.read(
                    "SELECT a.id, a.message, a.session, a.adapter, a.taken_at, a.write_started_at "
                    "FROM msg_attempts a JOIN msg_messages m ON m.id = a.message WHERE " + scope
                    + " AND a.state = 'sending' AND COALESCE(a.write_started_at, a.taken_at) < ? ORDER BY a.id",
                    (*scope_args, at - stuck_sending_s))]
                uncertain = [dict(row) for row in snap.read(
                    "SELECT a.id, a.message, a.session, a.adapter, a.next_look_at "
                    "FROM msg_attempts a JOIN msg_messages m ON m.id = a.message WHERE " + scope
                    + " AND a.state = 'uncertain' AND a.next_look_at IS NOT NULL "
                    "AND a.next_look_at + ? < ? ORDER BY a.id", (*scope_args, unresolved_uncertain_s, at))]
            # Count messages, not both the message and its attempt. An uncertain envelope with no uncertain
            # attempt is also parked; a due probe inside its grace window is neither overdue nor future.
                durable = int(snap.read(
                    "SELECT COUNT(*) FROM (SELECT a.message FROM msg_attempts a "
                    "JOIN msg_messages m ON m.id = a.message WHERE " + scope
                    + " AND a.state = 'uncertain' AND (a.next_look_at IS NULL OR a.next_look_at > ?) "
                    "UNION SELECT m.id FROM msg_messages m WHERE " + scope + " AND m.state = 'uncertain' "
                    "AND NOT EXISTS (SELECT 1 FROM msg_attempts a WHERE a.message = m.id AND a.state = 'uncertain'))",
                    (*scope_args, at, *scope_args))[0][0])
            counts = snap.read(
                "SELECT SUM(state IN ('pending','delivering','uncertain')) AS active, "
                "SUM(state = 'returned' AND why = 'program_sealed') AS sealed FROM msg_messages m WHERE " + scope,
                scope_args)[0]
            returned = [dict(row) for row in snap.read(
                "SELECT id, recipient, program, kind, about, why, settled_at FROM msg_messages m WHERE " + scope
                + " AND state = 'returned' AND COALESCE(why, '') != 'program_sealed' ORDER BY id", scope_args)]
            return self._answer(
                data={"available": True, "overdue_pending": overdue, "stuck_sending": sending,
                      "actionable_uncertain": uncertain, "returned": returned,
                      "active_work_count": int(counts["active"] or 0), "waiting_no_holder_count": waiting,
                      "durable_uncertain_count": durable, "sealed_returned_count": int(counts["sealed"] or 0)},
                coverage={})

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
    # ------------------------------------------------------------------ marks, notes and views (read-only)

    def _require_marks_migrated(self) -> None:
        """Fail closed until the one-time JSON import recorded mark_meta.migrated_at."""
        if not self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mark_meta'"):
            raise MarkMigrationPendingError("mark migration pending; run oc.sh room mark import-legacy")
        rows = self.store.read("SELECT value FROM mark_meta WHERE key='migrated_at'")
        if not rows or not rows[0]["value"]:
            raise MarkMigrationPendingError("mark migration pending; run oc.sh room mark import-legacy")

    @staticmethod
    def _mark_item(row) -> dict:
        return {"id": int(row["id"]), "subject": row["subject"], "kind": row["kind"],
                "value": row["value"], "meta": json.loads(row["meta_json"]),
                "set_at": float(row["set_at"]),
                "cleared_at": float(row["cleared_at"]) if row["cleared_at"] is not None else None,
                "version": int(row["version"])}

    @staticmethod
    def _note_item(row) -> dict:
        raw_meta = row["capture_meta_json"] if "capture_meta_json" in row.keys() else None
        return {"id": int(row["id"]), "subject": row["subject"], "subject_kind": row["subject_kind"],
                "subject_id": row["subject_id"], "text": row["text"],
                "capture_meta": json.loads(raw_meta) if raw_meta else None,
                "captured_sha256": row["captured_sha256"], "created_at": float(row["created_at"]),
                "updated_at": float(row["updated_at"]),
                "noted_at": float(row["noted_at"]) if row["noted_at"] is not None else None,
                "state": row["state"], "version": int(row["version"])}

    @staticmethod
    def _part_item(row) -> dict:
        return {"seq": int(row["seq"]), "kind": row["kind"],
                "authorship_source": row["authorship_source"], "text": row["text"],
                "source_refs": json.loads(row["source_refs_json"])}

    @staticmethod
    def _view_item(row) -> dict:
        return {"view_id": row["view_id"], "root_kind": row["root_kind"], "root_ref": row["root_ref"],
                "render_spec": json.loads(row["render_spec_json"]), "root_title": row["root_title"],
                "root_description": row["root_description"], "saved": bool(row["saved"]),
                "saved_at": float(row["saved_at"]) if row["saved_at"] is not None else None,
                "saved_device": row["saved_device"],
                "last_opened_at": float(row["last_opened_at"]) if row["last_opened_at"] is not None else None,
                "last_device": row["last_device"], "created_at": float(row["created_at"]),
                "updated_at": float(row["updated_at"]),
                "cleared_at": float(row["cleared_at"]) if row["cleared_at"] is not None else None,
                "version": int(row["version"])}

    @staticmethod
    def _id_cursor(kind, cursor):
        value = _uncursor(kind, cursor)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise ValueError("invalid cursor for this question")
        return value

    @staticmethod
    def _text_cursor(kind, cursor):
        value = _uncursor(kind, cursor)
        if value is not None and not isinstance(value, str):
            raise ValueError("invalid cursor for this question")
        return value

    # @beacon[
    #   id=engine-room@Room.marks,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read mark rows read-only and narrow by default with the standard limit, id keyset, kind, exact subject and literal prefix filters. include_cleared applies to marks and optional tag definitions, allowing Room-only writers to reserve retired tag IDs. Fail closed before migrated_at.,
    # ]
    @_query
    def marks(self, *, kind=None, subject=None, subject_prefix=None, include_cleared=False,
              include_tag_defs=False, limit=20, cursor=None) -> dict:
        """Mark rows by kind, exact subject or subject prefix, one deterministic page at a time."""
        self._require_marks_migrated()
        limit = _limit(limit)
        after = self._id_cursor("marks", cursor)
        where, args = [], []
        if kind is not None:
            if not isinstance(kind, str) or not kind:
                raise ValueError("kind must be a non-empty string")
            where.append("kind=?")
            args.append(kind)
        if subject is not None:
            where.append("subject=?")
            args.append(subject)
        if subject_prefix is not None:
            if not isinstance(subject_prefix, str) or not subject_prefix:
                raise ValueError("subject_prefix must be a non-empty string")
            where.append("substr(subject, 1, ?)=?")
            args.extend((len(subject_prefix), subject_prefix))
        if not include_cleared:
            where.append("cleared_at IS NULL")
        if after is not None:
            where.append("id > ?")
            args.append(after)
        sql = "SELECT * FROM mark_marks" + (f" WHERE {' AND '.join(where)}" if where else "")
        rows = self.store.read(sql + " ORDER BY id ASC LIMIT ?", (*args, limit + 1))
        more, selected = len(rows) > limit, rows[:limit]
        items = [self._mark_item(row) for row in selected]
        data = None
        if include_tag_defs:
            data = {"tag_defs": [
                {"tag_id": row["tag_id"], "name": row["name"], "color": row["color"],
                 "created_at": float(row["created_at"]), "updated_at": float(row["updated_at"]),
                 "cleared_at": float(row["cleared_at"]) if row["cleared_at"] is not None else None,
                 "version": int(row["version"])}
                for row in self.store.read("SELECT * FROM mark_tag_defs"
                                           + ("" if include_cleared else " WHERE cleared_at IS NULL")
                                           + " ORDER BY tag_id")]}
        return self._answer(data=data, items=items, coverage={"store": "ok"}, more=more,
                            cursor=_cursor("marks", items[-1]["id"]) if (more and items) else None)

    # @beacon[
    #   id=engine-room@Room.mark_revisions,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read the global marks revision witness and round_reads_since through Room only, with optional round-reads session shard. Missing revisions are zero; every read fails closed before migrated_at and never opens a writer.,
    # ]
    @_query
    def mark_revisions(self, kinds=None, *, shard=None) -> dict:
        """The read-only mark_meta witness, including rev:round-reads:<shard> when requested."""
        self._require_marks_migrated()
        if kinds is None:
            kinds = ("stars", "item-favorites", "turn", "showcase", "bookmarks", "item-tags",
                     "session-names", "round-reads")
        elif isinstance(kinds, (str, bytes)):
            raise ValueError("kinds must be an iterable of non-empty strings")
        try:
            kinds = tuple(kinds)
        except TypeError as error:
            raise ValueError("kinds must be an iterable of non-empty strings") from error
        if any(not isinstance(kind, str) or not kind for kind in kinds):
            raise ValueError("kinds must be an iterable of non-empty strings")
        if shard is not None and (not isinstance(shard, str) or not shard):
            raise ValueError("shard must be a non-empty string")
        keys = [f"rev:{kind}" for kind in kinds]
        if shard is not None:
            keys.append(f"rev:round-reads:{shard}")
        wanted = ["round_reads_since", *keys]
        values = {row["key"]: row["value"] for row in self.store.read(
            f"SELECT key, value FROM mark_meta WHERE key IN ({','.join('?' for _ in wanted)})", tuple(wanted))}
        since = values.get("round_reads_since")
        since = float(since) if since not in (None, "") else None
        revisions = {kind: int(values.get(f"rev:{kind}", "0")) for kind in kinds}
        if shard is not None:
            revisions[f"round-reads:{shard}"] = int(values.get(f"rev:round-reads:{shard}", "0"))
        return self._answer(data={"round_reads_since": since, "revisions": revisions}, coverage={"store": "ok"})

    # @beacon[
    #   id=engine-room@Room.notes,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read notes through the standard page limit and id keyset with literal subject-prefix, exact subject, kind and state filters. Compact capture metadata and optional parts are included; full captured bodies are never selected. Deleted tombstones remain visible.,
    # ]
    @_query
    def notes(self, *, subject=None, subject_kind=None, state="live", include_empty=False,
              include_parts=False, subject_prefix: str | None = None, limit=20, cursor=None) -> dict:
        """Notes by state, subject, literal prefix or kind; full captured bodies stay off the list."""
        self._require_marks_migrated()
        limit = _limit(limit)
        if state not in ("live", "deleted", "all"):
            raise ValueError("state must be live, deleted or all")
        after = self._id_cursor("notes", cursor)
        where, args = [], []
        if state != "all":
            where.append("state=?")
            args.append(state)
        if subject is not None:
            where.append("subject=?")
            args.append(subject)
        if subject_kind is not None:
            where.append("subject_kind=?")
            args.append(subject_kind)
        if subject_prefix is not None:
            if not isinstance(subject_prefix, str) or not subject_prefix:
                raise ValueError("subject_prefix must be a non-empty string")
            where.append("substr(subject, 1, ?)=?")
            args.extend((len(subject_prefix), subject_prefix))
        if not include_empty:
            # A deleted note is a tombstone: its deletion contract empties the text, so the empty-note
            # filter hides wordless live notes only and never the row `--state deleted` exists to show.
            where.append("(state='deleted' OR length(trim(text)) > 0)")
        if after is not None:
            where.append("id > ?")
            args.append(after)
        columns = [row["name"] for row in self.store.read("PRAGMA table_info(mark_notes)")
                   if row["name"] != "captured"]
        sql = "SELECT " + ", ".join(columns) + " FROM mark_notes" + (f" WHERE {' AND '.join(where)}" if where else "")
        rows = self.store.read(sql + " ORDER BY id ASC LIMIT ?", (*args, limit + 1))
        more, selected = len(rows) > limit, rows[:limit]
        items = [self._note_item(row) for row in selected]
        if include_parts and items:
            ids = [item["id"] for item in items]
            parts = {}
            for row in self.store.read(
                    f"SELECT * FROM mark_note_parts WHERE note_id IN ({','.join('?' for _ in ids)}) "
                    "ORDER BY note_id, seq", tuple(ids)):
                parts.setdefault(int(row["note_id"]), []).append(self._part_item(row))
            for item in items:
                item["parts"] = parts.get(item["id"], [])
        return self._answer(items=items, coverage={"store": "ok"}, more=more,
                            cursor=_cursor("notes", items[-1]["id"]) if (more and items) else None)

    @_query
    def note(self, subject_kind: str, subject_id: str, *, include_parts: bool = True,
             include_captured: bool = False) -> dict:
        """One note by kind and id; the captured body only on an explicit request."""
        self._require_marks_migrated()
        if not isinstance(subject_kind, str) or not subject_kind:
            raise ValueError("subject_kind must be a non-empty string")
        if not isinstance(subject_id, str) or not subject_id:
            raise ValueError("subject_id must be a non-empty string")
        rows = self.store.read("SELECT * FROM mark_notes WHERE subject_kind=? AND subject_id=?",
                               (subject_kind, subject_id))
        if not rows:
            raise MarkNotFoundError(f"no note for {subject_kind}:{subject_id}")
        row = rows[0]
        data = self._note_item(row)
        if include_captured:
            data["captured"] = row["captured"]
        if include_parts:
            data["parts"] = [self._part_item(part) for part in self.store.read(
                "SELECT * FROM mark_note_parts WHERE note_id=? ORDER BY seq", (row["id"],))]
        return self._answer(data=data, coverage={"store": "ok"})

    # @beacon[
    #   id=engine-room@Room.note_versions,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read the exact C8 note versions and evidence through the one shared read_note_versions helper used by MarkStore too. Fail closed before marks migration; the entire projection is read-only in one snapshot.,
    # ]
    @_query
    def note_versions(self, subject_kind: str, subject_id: str) -> dict:
        """The exact C8 ?versions=1 shape with no MarkStore read bypass."""
        from .mark.store import read_note_versions
        self._require_marks_migrated()
        return self._answer(data=read_note_versions(self.store, subject_kind, subject_id), coverage={"store": "ok"})

    # @beacon[
    #   id=engine-room@Room.views,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read saved and recent view rows read-only and narrow by default (20 per page, cleared rows excluded, view_id keyset) with optional saved and recently-opened filters; never migrates and never touches Workflowy.,
    # ]
    @_query
    def views(self, *, saved=None, recent=False, limit=20, cursor=None) -> dict:
        """View rows, saved and/or recently opened, one deterministic page."""
        self._require_marks_migrated()
        limit = _limit(limit)
        after = self._text_cursor("views", cursor)
        where, args = ["cleared_at IS NULL"], []
        if saved is not None:
            where.append("saved=?")
            args.append(1 if saved else 0)
        if recent:
            where.append("last_opened_at IS NOT NULL")
        if after is not None:
            where.append("view_id > ?")
            args.append(after)
        rows = self.store.read("SELECT * FROM mark_views WHERE " + " AND ".join(where)
                               + " ORDER BY view_id ASC LIMIT ?", (*args, limit + 1))
        more, selected = len(rows) > limit, rows[:limit]
        items = [self._view_item(row) for row in selected]
        return self._answer(items=items, coverage={"store": "ok"}, more=more,
                            cursor=_cursor("views", items[-1]["view_id"]) if (more and items) else None)

    @_query
    def view(self, view_id: str) -> dict:
        """One view by its opaque id."""
        self._require_marks_migrated()
        if not isinstance(view_id, str) or not view_id:
            raise ValueError("view_id must be a non-empty string")
        rows = self.store.read("SELECT * FROM mark_views WHERE view_id=?", (view_id,))
        if not rows:
            raise MarkNotFoundError(f"no view {view_id}")
        return self._answer(data=self._view_item(rows[0]), coverage={"store": "ok"})

    @_query
    def mark_history(self, *, entity_kind=None, entity_id=None, limit=20, cursor=None) -> dict:
        """The newest mark_history evidence first, filtered by entity."""
        self._require_marks_migrated()
        limit = _limit(limit)
        after = self._id_cursor("mark_history", cursor)
        where, args = [], []
        if entity_kind is not None:
            where.append("entity_kind=?")
            args.append(entity_kind)
        if entity_id is not None:
            where.append("entity_id=?")
            args.append(entity_id)
        if after is not None:
            where.append("id < ?")
            args.append(after)
        sql = "SELECT * FROM mark_history" + (f" WHERE {' AND '.join(where)}" if where else "")
        rows = self.store.read(sql + " ORDER BY id DESC LIMIT ?", (*args, limit + 1))
        more, selected = len(rows) > limit, rows[:limit]
        items = [{"id": int(row["id"]), "entity_kind": row["entity_kind"],
                  "entity_id": row["entity_id"], "action": row["action"],
                  "version": int(row["version"]), "operation_id": row["operation_id"],
                  "payload": json.loads(row["payload_json"]), "recorded_at": float(row["recorded_at"])}
                 for row in selected]
        return self._answer(items=items, coverage={"store": "ok"}, more=more,
                            cursor=_cursor("mark_history", items[-1]["id"]) if (more and items) else None)

    # ------------------------------------------------------------------ decisions (W3-A §6.2–6.3: read-only)

    # @beacon[
    #   id=engine-room@Room.decisions,
    #   slice_labels=opc-room-api,opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Read decisions in seq order, 20 per page, with open, owing-resume, program and decider filters and each row's freshly computed effective revision and authority; a store without the docket's table answers unknown coverage with zero writes.,
    # ]
    @_query
    def decisions(self, *, open_only: bool = False, owing_resume: bool = False, program: str | None = None,
                  decider: str | None = None, limit: int = 20, cursor: str | None = None) -> dict:
        """Decisions as facts, oldest first, 20 per page; the effective instruction is computed, never stored."""
        from .dk.store import compute_effective
        _limit(limit)
        after_seq = _uncursor("decisions", cursor)
        if after_seq is not None and (not isinstance(after_seq, int) or isinstance(after_seq, bool)):
            raise ValueError("invalid cursor for this question")
        if not self._has_table("dk_decisions"):
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=["dk_decisions table not present"],
                                error=("unknown_coverage", "dk_decisions table not present"))
        where: list[str] = []
        args: list = []
        if open_only:
            where.append("state = 'open'")
        if owing_resume:
            where.append("state = 'applied' AND resume_owed = 1 AND resume_paid_at IS NULL")
        if program is not None:
            where.append("program = ?")
            args.append(_handle(program))
        if decider is not None:
            where.append("decider = ?")
            args.append(decider)
        if after_seq is not None:
            where.append("seq > ?")
            args.append(after_seq)
        sql = "SELECT * FROM dk_decisions" + (" WHERE " + " AND ".join(where) if where else "") \
              + " ORDER BY seq ASC LIMIT ?"
        with self.store.read_snapshot() as snap:
            rows = snap.read(sql, (*args, limit + 1))
            more = len(rows) > limit
            page = rows[:limit]
            items = []
            for row in page:
                effective = compute_effective(snap, row["id"])
                items.append({
                    "id": row["id"], "seq": int(row["seq"]), "program": row["program"], "asker": row["asker"],
                    "decider": row["decider"], "state": row["state"], "closing": row["closing"],
                    "effective_rev": effective["about_rev"] if effective else None,
                    "effective_authority": effective["authority"] if effective else None,
                    "applied_rev": row["applied_rev"], "resume_owed": bool(row["resume_owed"]),
                    "resume_paid_at": row["resume_paid_at"], "opened_at": row["opened_at"],
                    "closed_at": row["closed_at"], "refs": json.loads(row["refs_json"] or "[]"),
                })
        next_cursor = _cursor("decisions", int(page[-1]["seq"])) if more else None
        return self._answer(data={"count": len(items), "open_only": bool(open_only),
                                  "owing_resume": bool(owing_resume)},
                            items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.decision,
    #   slice_labels=opc-room-api,opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Read one decision by D-N or one Desk ruling by DR-…, with its rulings, fates, instruction messages, card-open flag and freshly computed effective instruction; a bound DR-… answers exactly its D-N data and a historical unbound ruling answers decision null.,
    # ]
    @_query
    def decision(self, target: str) -> dict:
        """One decision or one Desk ruling by ``D-N`` (any case) or ``DR-YYYYMMDD-NNN``."""
        text = str(target or "").strip().upper()
        if re.fullmatch(r"D-\d+", text):
            return self._decision_by_id(text)
        if re.fullmatch(r"DR-\d{8}-\d+", text):
            return self._decision_by_ruling(text)
        raise ValueError("expected decision id D-<n> or ruling id DR-YYYYMMDD-NNN")

    def _decision_by_id(self, did: str) -> dict:
        from .dk.store import compute_effective
        if not self._has_table("dk_decisions"):
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=["dk_decisions table not present"],
                                error=("unknown_coverage", "dk_decisions table not present"))
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM dk_decisions WHERE id = ?", (did,))
            if not rows:
                return self._answer(error=("not_found", f"decision {did} not found"))
            row = dict(rows[0])
            rulings: list[dict] = []
            if self._has_table("desk_rulings"):
                from .desk.store import Desk
                rulings = [card for card in Desk(self.store)._read(
                    "SELECT r.* FROM desk_rulings r WHERE r.decision_id = ? "
                    "ORDER BY r.written_at_ms, r.ruling_id", (did,))]
                fates: list[dict] = []
                if rulings and self._has_table("desk_ruling_fates"):
                    rids = [card["id"] for card in rulings]
                    marks = ",".join("?" for _ in rids)
                    fates = [dict(item) for item in snap.read(
                        f"SELECT * FROM desk_ruling_fates WHERE ruling_id IN ({marks}) "
                        "ORDER BY ruling_id, fate_seq", rids)]
            else:
                fates = []
            instructions = ([dict(item) for item in snap.read(
                "SELECT * FROM msg_messages WHERE about = ? AND kind = 'ruling' ORDER BY id", (did,))]
                if self._has_table("msg_messages") else [])
            effective = compute_effective(snap, did)
        return self._answer(data={
            "decision": row,
            "card_open": any(card["outcome"] in ("to-dan", "to-manager") and card["state"] == "active"
                             for card in rulings),
            "effective": effective,
            "instructions": instructions,
            "rulings": rulings,
            "fates": fates,
            "resume_owed": bool(row["resume_owed"] and row["resume_paid_at"] is None),
            "resume_paid_at": row["resume_paid_at"],
        })

    def _decision_by_ruling(self, ruling_id: str) -> dict:
        if not self._has_table("desk_rulings"):
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=["desk_rulings table not present"],
                                error=("unknown_coverage", "desk_rulings table not present"))
        rows = self.store.read("SELECT decision_id FROM desk_rulings WHERE ruling_id = ?", (ruling_id,))
        if not rows:
            return self._answer(error=("not_found", f"ruling {ruling_id} not found"))
        bound = rows[0]["decision_id"]
        if bound is not None:
            return self._decision_by_id(bound)
        from .desk.store import Desk
        desk = Desk(self.store)
        card = desk.ruling_by_id(ruling_id)
        return self._answer(data={
            "decision": None,
            "card_open": bool(card and card["outcome"] in ("to-dan", "to-manager") and card["state"] == "active"),
            "effective": None,
            "instructions": [],
            "rulings": [card] if card is not None else [],
            "fates": desk.fates_for(ruling_id),
            "resume_owed": False,
            "resume_paid_at": None,
        })

    # @beacon[
    #   id=engine-room@Room.desk_cards,
    #   slice_labels=opc-room-api,opc-desk-rulings,opc-engine,
    #   kind=ast,
    #   comment=Read open Desk cards exactly as Desk.open_cards() hydrates them, oldest first, 20 per page with a (written_at_ms, ruling_id) keyset and an optional program; each row gains only its bound decision_id and decider, and a store without the Desk tables answers unknown coverage with zero writes.,
    # ]
    @_query
    def desk_cards(self, *, program: str | None = None, limit: int = 20, cursor: str | None = None) -> dict:
        """Open cards (to-dan/to-manager, active) as ``Desk.open_cards()`` reads them, oldest first, 20 per page."""
        from .desk.store import Desk
        _limit(limit)
        after = _uncursor("cards", cursor)
        if after is not None and not (
                isinstance(after, list) and len(after) == 2 and isinstance(after[0], (int, float))
                and not isinstance(after[0], bool) and isinstance(after[1], str)):
            raise ValueError("invalid cursor for this question")
        if not self._has_table("desk_rulings"):
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=["desk_rulings table not present"],
                                error=("unknown_coverage", "desk_rulings table not present"))
        where = ["r.outcome IN ('to-dan','to-manager')", "r.state = 'active'"]
        args: list = []
        page_key = _handle(program) if program is not None else None
        if page_key is not None:
            where.append("r.program_ap = ?")
            args.append(page_key)
        if after is not None:
            where.append("(r.written_at_ms > ? OR (r.written_at_ms = ? AND r.ruling_id > ?))")
            args.extend([int(after[0]), int(after[0]), after[1]])
        sql = ("SELECT r.* FROM desk_rulings r INDEXED BY desk_rulings_open_cards WHERE "
               + " AND ".join(where) + " ORDER BY r.written_at_ms, r.ruling_id LIMIT ?")
        deciders = ({row["id"]: row["decider"] for row in self.store.read("SELECT id, decider FROM dk_decisions")}
                    if self._has_table("dk_decisions") else {})
        desk = Desk(self.store)   # the schema is already present (probed above): its ensure is a version no-op
        with self.store.read_snapshot() as snap:
            rows = snap.read(sql, (*args, limit + 1))
            more = len(rows) > limit
            page = rows[:limit]
            items = desk._hydrate(snap, page)
        for card, raw in zip(items, page):
            decision_id = raw["decision_id"]
            card["decision_id"] = decision_id
            card["decider"] = deciders.get(decision_id) if decision_id in deciders else (
                "dan" if raw["outcome"] == "to-dan" else "primary")
        next_cursor = (_cursor("cards", [int(page[-1]["written_at_ms"]), page[-1]["ruling_id"]]) if more else None)
        return self._answer(data={"count": len(items), "program": page_key}, items=items, more=more,
                            cursor=next_cursor)


    # @beacon[
    #   id=engine-room@Room.rulings,
    #   slice_labels=opc-room-api,opc-desk-rulings,
    #   kind=ast,
    #   comment=Read Desk rulings newest-first through one snapshot and shared Desk hydration, with since/program/outcome/state filters and a composite timestamp/id cursor. Slim sent receipts to receiptChars; missing Desk tables fail closed with unknown_coverage and never initialize schema.,
    # ]
    @_query
    def rulings(self, *, since: float | None = None, program: str | None = None,
                outcome: str | None = None, state: str | None = None,
                limit: int = 20, cursor: str | None = None) -> dict:
        """Cursor-paged Desk history; large sent receipt strings stay off list responses."""
        from .desk.store import Desk
        limit = _limit(limit)
        after = _uncursor("rulings", cursor)
        if after is not None and not (
                isinstance(after, list) and len(after) == 2 and type(after[0]) is int
                and isinstance(after[1], str)):
            raise ValueError("invalid cursor for this question")
        if not self._has_table("desk_rulings"):
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=["desk_rulings table not present"],
                                error=("unknown_coverage", "desk_rulings table not present"))
        where, args = [], []
        page_key = _handle(program) if program is not None else None
        if since is not None:
            value = float(since)
            where.append("r.written_at_ms >= ?")
            args.append(int(value * 1000) if value < 1e11 else int(value))
        if page_key is not None:
            where.append("r.program_ap = ?")
            args.append(page_key)
        if outcome is not None:
            where.append("r.outcome = ?")
            args.append(outcome)
        if state is not None:
            where.append("r.state = ?")
            args.append(state)
        if after is not None:
            where.append("(r.written_at_ms < ? OR (r.written_at_ms = ? AND r.ruling_id < ?))")
            args.extend((after[0], after[0], after[1]))
        sql = "SELECT r.* FROM desk_rulings r" + (f" WHERE {' AND '.join(where)}" if where else "")
        sql += " ORDER BY r.written_at_ms DESC, r.ruling_id DESC LIMIT ?"
        desk = Desk(self.store)
        with self.store.read_snapshot() as snap:
            rows = snap.read(sql, (*args, limit + 1))
            more, page = len(rows) > limit, rows[:limit]
            items = desk._hydrate(snap, page)
        for item in items:
            sent = item.get("sent")
            if isinstance(sent, dict) and "receipt" in sent:
                receipt = sent.pop("receipt")
                sent["receiptChars"] = len(receipt) if isinstance(receipt, str) else 0
        return self._answer(
            data={"count": len(items), "since": since, "program": page_key, "outcome": outcome, "state": state},
            items=items, more=more,
            cursor=_cursor("rulings", [int(page[-1]["written_at_ms"]), page[-1]["ruling_id"]]) if more else None)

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
    #   comment=One program's Boom metadata in a single read snapshot, including standing account, latest run, retry eligibility and recent run witnesses. Optional standing body and cut use indexed answer metadata followed by off-snapshot SHA-256 verification with typed blob errors; permanent question history reads questions JSON files on disk via a dynamic reverse import of oc_view_cache.ROOT (_read_permanent_questions) using the shared shape/checksum verifier and per-row error reporting.,
    # ]
    @_query
    def boom(self, handle: str, *, include_runs: bool = False, include_questions: bool = False,
             body: bool = False) -> dict:
        """One program's standing state; optional answer verification and permanent history run off-snapshot."""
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
            answer_meta = None
            if body and standing_rows and standing_rows[0]["published_run_id"]:
                answer_meta = Boom.read_account_meta(snapshot, program_uuid, standing_rows[0]["published_run_id"])
        standing = standing_rows[0] if standing_rows else None
        body_text = None
        if answer_meta is not None:
            try:
                body_text = Boom.verify_and_load_answer(answer_meta)["body"]
            except BoomAnswerError as error:
                return self._answer(coverage={"prog": "ok"}, error=(error.code, str(error)))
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

    # @beacon[
    #   id=engine-room@Room.boom_answer,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Check the reader floor before resolving one standing or question answer by record_id, published_run_id or run_id through SQLite-only Boom metadata in one read snapshot, then release the snapshot before any body/cut or permanent-question SHA-256 read. Migration, ambiguity, missing/corrupt content and store failure retain typed errors; no disk scan or fallback exists.,
    # ]
    def boom_answer(self, program: str | None, key: str, *, root: Path | None = None) -> dict:
        """Check the reader floor, then resolve an answer with every blob read outside the SQLite snapshot."""
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "stale_build"},
                                stale=[str(error)], error=("unknown_coverage", str(error)))
        try:
            with self.store.read_snapshot() as snapshot:
                meta = Boom.read_account_meta(snapshot, program, key)
        except BoomNotMigrated as error:
            return self._answer(coverage={"prog": "migration_pending"}, error=("boom_not_migrated", str(error)))
        except BoomAnswerError as error:
            return self._answer(coverage={"prog": "ok"}, error=(error.code, str(error)))
        except (StoreError, sqlite3.Error) as error:
            return self._answer(coverage={"store": "silent"}, error=("store_unavailable", str(error)))
        try:
            verified = Boom.verify_and_load_answer(meta, root=root)
        except BoomAnswerError as error:
            return self._answer(coverage={"prog": "ok"}, error=(error.code, str(error)))
        return self._answer(data=verified, coverage={"prog": "ok"})

    # @beacon[
    #   id=engine-room@Room.active_session_references,
    #   slice_labels=opc-room-api,opc-history,
    #   kind=ast,
    #   comment=Present Meta's complete active session reference union on one Store snapshot without naming or reading Meta tables here; preserve canonical socket joins and return unknown_coverage for missing or unreadable required tables.,
    # ]
    @_query
    def active_session_references(self) -> dict:
        """Present the Meta-owned reference reading in the unchanged fail-closed Room envelope."""
        with self.store.read_snapshot() as snap:
            missing, data = read_active_session_references(snap)
            if missing:
                detail = ", ".join(missing)
                return self._answer(
                    data=data,
                    coverage={"store": "silent"}, stale=[f"missing tables: {detail}"],
                    error=("unknown_coverage", f"missing required tables: {detail}"))
            return self._answer(data=data, coverage={"store": "ok"})

    # ------------------------------------------------------------------ Tail Packet 3 (batched, strictly read-only)

    @_query
    @_listing
    def fork_report(self, fork_session: str) -> dict:
        """One committed fork report and its programs, never a prose receipt fallback."""
        if not isinstance(fork_session, str) or not fork_session.strip():
            raise ValueError("fork_session must be a non-empty string")
        report = ForkReports.get(self.store, fork_session)
        if report is None:
            return self._answer(error=("not_found", f"fork report not found: {fork_session}"))
        return self._answer(data=report)

    # @beacon[
    #   id=engine-room@Room.fork_reports,
    #   slice_labels=opc-room-api,opc-engine,opc-fork-lane,
    #   kind=ast,
    #   comment=Read fork reports and all reported programs in two batched SELECTs, independent of page size, with no schema admission or prose fallback.,
    # ]
    @_query
    @_listing
    def fork_reports(self, *, manager_session_num: int | None = None, program_ap: str | None = None,
                     limit: int = 20) -> dict:
        """Newest fork reports, with one batched child-row read rather than an N+1 reader."""
        _limit(limit)
        items = []
        if self._has_table("seats_fork_reports"):
            where, args = [], []
            if manager_session_num is not None:
                where.append("r.manager_session_num = ?")
                args.append(manager_session_num)
            if program_ap is not None:
                where.append("r.fork_session IN (SELECT fork_session FROM seats_fork_programs WHERE program_ap = ?)")
                args.append(canon_ap(program_ap))
            clause = " WHERE " + " AND ".join(where) if where else ""
            items = [dict(row) for row in self.store.read(
                "SELECT r.* FROM seats_fork_reports r" + clause
                + " ORDER BY r.manager_session_num DESC, r.manager_session_sub ASC, r.reported_at DESC LIMIT ?",
                (*args, limit))]
            by_session = {item["fork_session"]: [] for item in items}
            if items:
                marks = ",".join("?" for _ in items)
                for row in self.store.read(
                        "SELECT fork_session, seq, program_ap, disposition, note FROM seats_fork_programs "
                        "WHERE fork_session IN (" + marks + ") ORDER BY fork_session, seq",
                        tuple(by_session)):
                    by_session[row["fork_session"]].append(
                        {key: row[key] for key in ("seq", "program_ap", "disposition", "note")})
            for item in items:
                item["programs"] = by_session[item["fork_session"]]
        return self._answer(data={"count": len(items), "items": items}, items=items)

    @_query
    @_listing
    def card(self, program: str) -> dict:
        """A migrated card with Seal, Owed owners, and its ten newest home or also_program reports."""
        card = CardsStore.get_card(self.store, program)
        if card is None:
            return self._answer(error=("not_found", f"program card not found: {program}"))
        card = CardsStore.project_card(card)
        owed = CardsStore.list_owed(self.store, program=card["program"], limit=100)
        reports = (ReportsStore.list_reports(self.store, home_program=card["program"], include_also=True, limit=10)
                   if self._has_table("prog_reports") else [])
        return self._answer(data={**card, "owed": {"items": owed}, "reports": reports})

    # @beacon[
    #   id=engine-room@Room.program_cards,
    #   slice_labels=opc-room-api,opc-engine,opc-cards-reports,
    #   kind=ast,
    #   comment=Read migrated program cards with pure passive Seal projection and optional kind or batched program filters; projection adds zero SQL and explicit limits have no ceiling.,
    # ]
    @_query
    @_listing
    def program_cards(self, *, kind: str | None = None, programs: Sequence[str] | None = None,
                      limit: int = 20) -> dict:
        """Typed program cards with passive Seal projection, newest first, separate from Desk ruling cards."""
        _limit(limit)
        CardsStore.require_migrated(self.store)
        where, args = [], []
        if kind is not None:
            if kind not in CARD_KINDS:
                raise ValueError(f"kind must be one of {', '.join(CARD_KINDS)}")
            where.append("kind = ?")
            args.append(kind)
        if programs is not None:
            handles = [program_handle(program) for program in programs]
            where.append("program IN (" + ",".join("?" for _ in handles) + ")" if handles else "0")
            args.extend(handles)
        clause = " WHERE " + " AND ".join(where) if where else ""
        items = [CardsStore.project_card(row) for row in self.store.read(
            "SELECT * FROM prog_cards" + clause + " ORDER BY updated_at DESC, program ASC LIMIT ?", (*args, limit))]
        return self._answer(data={"count": len(items), "items": items, "kind": kind}, items=items)

    # @beacon[
    #   id=engine-room@Room.cards,
    #   slice_labels=opc-room-api,opc-engine,opc-cards-reports,opc-desk-rulings,
    #   kind=ast,
    #   comment=Select migrated program cards with zero-query passive Seal projection through program_cards while retaining explicit program and cursor Desk reads; unmigrated program-only stores fail closed.,
    # ]
    @_query
    @_listing
    def cards(self, *, kind: str | None = None, program: str | None = None,
              programs: Sequence[str] | None = None, limit: int = 20, cursor: str | None = None) -> dict:
        """Projected program cards after cutover; the established program/cursor Desk interface remains available."""
        _limit(limit)
        if kind is not None or programs is not None:
            return self.program_cards(kind=kind, programs=programs, limit=limit)
        if cursor is not None:
            return self.desk_cards(program=program, limit=limit, cursor=cursor)
        if program is None and self._has_table("prog_cards") and CardsStore.is_migrated(self.store):
            return self.program_cards(limit=limit)
        if self._has_table("desk_rulings"):
            return self.desk_cards(program=program, limit=limit, cursor=cursor)
        if self._has_table("prog_cards"):
            return self.program_cards(limit=limit)
        return self.desk_cards(program=program, limit=limit, cursor=cursor)

    @_query
    @_listing
    def owed(self, *, program: str | None = None, state: str | None = None, actor: str | None = None,
             exclude_action_kinds: Sequence[str] = (), limit: int = 20) -> dict:
        """Typed Owed items and owners, including Dan-only archival blocker selection."""
        _limit(limit)
        items = CardsStore.list_owed(self.store, program=program, state=state, actor=actor,
                                     exclude_action_kinds=exclude_action_kinds, limit=limit)
        return self._answer(data={"count": len(items), "items": items}, items=items)

    # @beacon[
    #   id=engine-room@Room.report,
    #   slice_labels=opc-room-api,opc-engine,opc-cards-reports,opc-html-report,
    #   kind=ast,
    #   comment=Read one migrated report with its links and ordered brief history through fixed indexed queries on the strict reader; an absent report answers not_found.,
    # ]
    @_query
    @_listing
    def report(self, report_ap: str) -> dict:
        """One migrated report, its links, and ordered brief history; zero writes."""
        CardsStore.require_migrated(self.store)
        row = ReportsStore.get_report(self.store, report_ap, include_briefs=True)
        if row is None:
            return self._answer(error=("not_found", f"report not found: {report_ap}"))
        return self._answer(data=row)

    @_query
    @_listing
    def reports(self, *, home_program: str | None = None, program: str | None = None,
                include_also: bool = False, include_briefs: bool = False,
                state: str | None = None, limit: int = 20) -> dict:
        """Reports with optional also-program membership and batched links / briefs; constant SQL count."""
        CardsStore.require_migrated(self.store)
        _limit(limit)
        target = home_program if home_program is not None else program
        items = ReportsStore.list_reports(
            self.store, home_program=target, include_also=include_also, state=state, limit=limit)
        if items and self._has_table("prog_report_links"):
            by_report = {item["report_ap"]: [] for item in items}
            marks = ",".join("?" for _ in items)
            for row in self.store.read(
                    "SELECT report_ap, target_ap, link_kind FROM prog_report_links WHERE report_ap IN ("
                    + marks + ") ORDER BY report_ap, link_kind, target_ap", tuple(by_report)):
                by_report[row["report_ap"]].append(
                    {"target_ap": row["target_ap"], "link_kind": row["link_kind"]})
            for item in items:
                item["links"] = by_report[item["report_ap"]]
        if items and include_briefs:
            by_report = {item["report_ap"]: [] for item in items}
            marks = ",".join("?" for _ in items)
            for row in self.store.read(
                    "SELECT report_ap, seq, opened_at, opened_by, words_since_at, brief_text, writer_result_text "
                    "FROM prog_report_briefs WHERE report_ap IN (" + marks +
                    ") ORDER BY report_ap ASC, seq ASC", tuple(by_report)):
                by_report[row["report_ap"]].append(dict(row))
            for item in items:
                item["briefs"] = by_report[item["report_ap"]]
        return self._answer(data={"count": len(items), "items": items}, items=items)

    @_query
    @_listing
    def bookkeeping_rows(self, program: str, *, row_kind: str | None = None, status: str | None = None,
                         limit: int = 20) -> dict:
        """A program's typed bookkeeping rows, newest first."""
        _limit(limit)
        canonical = canon_ap(program)
        items = RowsStore.list_rows(self.store, canonical, row_kind=row_kind, status=status, limit=limit)
        return self._answer(data={"program": canonical, "count": len(items), "items": items}, items=items)

    @_query
    @_listing
    def ledger_items(self, program: str, *, status: str | None = None, item_kind: str | None = None,
                     limit: int = 20) -> dict:
        """A program's typed ledger items, newest first."""
        _limit(limit)
        canonical = canon_ap(program)
        items = RowsStore.list_ledger_items(self.store, canonical, status=status, item_kind=item_kind, limit=limit)
        return self._answer(data={"program": canonical, "count": len(items), "items": items}, items=items)

    @_query
    @_listing
    def relay_series(self, *, series_ap: str | None = None, program_ap: str | None = None,
                     state: str | None = None, limit: int = 20) -> dict:
        """Migrated relay series, either one exact series or a newest-first filtered page."""
        _limit(limit)
        RelayStore.require_migrated(self.store)
        if series_ap is not None:
            row = RelayStore.get_series(self.store, series_ap)
            items = [row] if row is not None else []
        else:
            items = RelayStore.list_series(self.store, program_ap=program_ap, state=state, limit=limit)
        return self._answer(data={"count": len(items), "items": items}, items=items, coverage={"relay": "ok"})

    # @beacon[
    #   id=engine-room@Room.relay_status,
    #   slice_labels=opc-room-api,opc-engine,opc-relay-series,
    #   kind=ast,
    #   comment=Project migrated relay outcomes, cancel and ruling state, audit status, distinct evaluated and credited heads, UTC stop identity and live proc_witness ownership without legacy JSON fallback.,
    # ]
    @_query
    def relay_status(self, series_ap: str) -> dict:
        """The relay return-lane projection, strictly from SQLite and the live process witness."""
        RelayStore.require_migrated(self.store)
        row = RelayStore.get_series(self.store, series_ap)
        if row is None:
            return self._answer(coverage={"relay": "ok"},
                                error=("not_found", f"relay series not found: {canon_ap(series_ap)}"))
        ended = (datetime.fromtimestamp(float(row["finished_at"]), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                 if row["finished_at"] is not None else None)
        outcome = ({
            "code": row["outcome_code"], "reason": row["outcome_reason"], "detail": row["outcome_detail"] or "",
            **({"landing_stop": row["outcome_landing_stop"]} if row["outcome_landing_stop"] else {}),
        } if row["outcome_reason"] is not None else None)
        interim = ({
            "outcome": {"code": 0, "reason": row["interim_outcome_reason"],
                        "detail": "The clean series audit is running"},
            "report": row["interim_report_ap"], "consumed": bool(row["interim_consumed"]),
        } if row["interim_outcome_reason"] is not None or row["interim_report_ap"] is not None else None)
        owner_alive = bool(row["owner_pid"] is not None and witness_matches(
            {"pid": row["owner_pid"], "start_ticks": row["owner_start"], "boot_id": row["owner_boot_id"]},
            current_boot_id=boot_id()) is True)
        data = {key: row[key] for key in (
            "program_ap", "state", "stop_reason", "worktree_path", "scratch_path", "branch", "base_sha", "head_sha",
            "report_ap", "report_error", "started_at", "updated_at", "finished_at", "cancel_requested", "ruling_ap",
            "audit_status", "credited_head_sha",
            "owner_pid", "owner_start", "owner_boot_id", "version")}
        data.update(series=row["series_ap"], ended=ended,
                    stop_generation=ended if ended is not None else f"v{row['version']}",
                    outcome=outcome, interim_return=interim, owner_alive=owner_alive,
                    cancel_requested=bool(row["cancel_requested"]))
        return self._answer(data=data, coverage={"relay": "ok"})

    @_query
    def relay_legs(self, series_ap: str) -> dict:
        """All legs of a migrated series, with owned sessions decoded in Python."""
        canonical = canon_ap(series_ap)
        RelayStore.require_migrated(self.store)
        items = RelayStore.list_legs(self.store, canonical)
        for item in items:
            item["own_sessions"] = json.loads(item["own_sessions_json"] or "[]")
        return self._answer(data={"series": canonical, "count": len(items), "items": items}, items=items,
                            coverage={"relay": "ok"})

    @_query
    def relay_audit(self, series_ap: str) -> dict:
        """All audits of a migrated series, in their stored order."""
        canonical = canon_ap(series_ap)
        RelayStore.require_migrated(self.store)
        items = RelayStore.list_audits(self.store, canonical)
        return self._answer(data={"series": canonical, "count": len(items), "items": items}, items=items,
                            coverage={"relay": "ok"})

    # @beacon[
    #   id=engine-room@Room.relay_roots,
    #   slice_labels=opc-room-api,opc-engine,opc-relay-series,
    #   kind=ast,
    #   comment=Require the relay migration gate before resolving session roots with an indexed join or one fallback whole-column session scan; nullable scratch and ambiguous or missing matches remain explicit.,
    # ]
    @_query
    def relay_roots(self, session_id: str) -> dict:
        """Gate migration, then one indexed session lookup or one fallback whole-column owned-session scan."""
        RelayStore.require_migrated(self.store)
        sid = str(session_id or "").strip()
        if not sid:
            raise ValueError("session_id must be a non-empty string")
        matches = self.store.read(
            "SELECT DISTINCT s.series_ap, s.worktree_path, s.scratch_path "
            "FROM relay_legs l JOIN relay_series s ON s.series_ap = l.series_ap WHERE l.session_id = ?", (sid,))
        if not matches:
            by_series = {}
            for row in self.store.read(
                    "SELECT l.series_ap, l.own_sessions_json, s.worktree_path, s.scratch_path "
                    "FROM relay_legs l JOIN relay_series s ON s.series_ap = l.series_ap"):
                sessions = json.loads(row["own_sessions_json"] or "[]")
                if sid in sessions:
                    by_series[row["series_ap"]] = row
            matches = list(by_series.values())
        if len(matches) == 1:
            row = matches[0]
            data = {"found": True, "series_ap": row["series_ap"],
                    "worktree": row["worktree_path"], "scratch": row["scratch_path"]}
        else:
            data = {"found": False, "reason": "ambiguous" if matches else "not_found"}
        return self._answer(data=data, coverage={"relay": "ok"})

    @_query
    def relay_pieces(self, series_ap: str) -> dict:
        """All typed plan rows, including retired pieces, in one ordered query."""
        RelayStore.require_migrated(self.store)
        canonical = canon_ap(series_ap)
        items = RelayStore.list_pieces(self.store, canonical)
        return self._answer(data={"series": canonical, "count": len(items), "items": items},
                            items=items, coverage={"relay": "ok"})

    @_query
    def relay_standing_lines(self, series_ap: str) -> dict:
        """Standing policy lines in stored ordinal order."""
        RelayStore.require_migrated(self.store)
        canonical = canon_ap(series_ap)
        items = RelayStore.list_standing_lines(self.store, canonical)
        return self._answer(data={"series": canonical, "count": len(items), "items": items},
                            items=items, coverage={"relay": "ok"})

    @_query
    def relay_handups(self, series_ap: str, *, leg_num: int | None = None) -> dict:
        """Structured hand-ups and attached references, read in two batched queries."""
        RelayStore.require_migrated(self.store)
        canonical = canon_ap(series_ap)
        items = RelayStore.list_handups(self.store, canonical, leg_num=leg_num)
        return self._answer(data={"series": canonical, "count": len(items), "items": items},
                            items=items, coverage={"relay": "ok"})

    @_query
    def relay_evaluations(self, series_ap: str, *, leg_num: int | None = None) -> dict:
        """Compact typed evaluation metadata and immutable publication locators."""
        RelayStore.require_migrated(self.store)
        canonical = canon_ap(series_ap)
        items = RelayStore.list_evaluations(self.store, canonical, leg_num=leg_num)
        return self._answer(data={"series": canonical, "count": len(items), "items": items},
                            items=items, coverage={"relay": "ok"})

    @_query
    def relay_piece_checks(self, series_ap: str, *, piece_id: str | None = None, leg_num: int | None = None) -> dict:
        """Delegated phase and filtered checks, always two batched queries."""
        RelayStore.require_migrated(self.store)
        canonical = canon_ap(series_ap)
        phase = RelayStore.get_piece_check_phase(self.store, canonical)
        items = RelayStore.list_piece_checks(self.store, canonical, piece_id=piece_id, leg_num=leg_num)
        return self._answer(data={"series": canonical, "phase": phase, "count": len(items), "items": items},
                            items=items, coverage={"relay": "ok"})

    @_query
    def relay_test_runs(self, series_ap: str, *, leg_num: int | None = None, scope_kind: str | None = None,
                        limit: int = 20) -> dict:
        """Recent structured test runs, filtered by leg and scope in one query."""
        RelayStore.require_migrated(self.store)
        _limit(limit)
        canonical = canon_ap(series_ap)
        items = RelayStore.list_test_runs(self.store, canonical, leg_num=leg_num, scope_kind=scope_kind, limit=limit)
        return self._answer(data={"series": canonical, "count": len(items), "items": items},
                            items=items, coverage={"relay": "ok"})

    # @beacon[
    #   id=engine-room@Room.relay_snapshot,
    #   slice_labels=opc-room-api,opc-engine,opc-relay-series,
    #   kind=ast,
    #   comment=Read the complete normalized relay graph through one consistent fixed-query snapshot with an optional 1-CTE lump chain; migration is mandatory and retired pieces remain visible.,
    # ]
    @_query
    def relay_snapshot(self, series_ap: str, *, include_lumped: bool = False) -> dict:
        """One authoritative typed domain graph; active-plan filtering belongs to the caller."""
        RelayStore.require_migrated(self.store)
        data = RelayStore.load_series_snapshot(self.store, series_ap, include_lumped=include_lumped)
        if data["series"] is None:
            return self._answer(coverage={"relay": "ok"},
                                error=("not_found", f"relay series not found: {canon_ap(series_ap)}"))
        return self._answer(data=data, coverage={"relay": "ok"})
