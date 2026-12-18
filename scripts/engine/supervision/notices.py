"""Single-head unit outage notice admissions (`UnitNotices`, F5, Unit 4 4c-f5, Design §3.15.4).

Writes `unit_notices` paired atomically with one `messages` (`kind='notice'`, `delivery='steer'`,
`to='role:primary'`, `wake='now'`) row inside `Store.write(("state", "supervision"))`:
- `stopped`: unconditional non-success stop publish (zero equal-cause dedup, zero `boot_id`).
- `completed_run` / `completed_pass`: all-clear strictly when a fault is open, else no-op.
- `observe`: recurring watch comparison over exact canonical fault identity (`invocation_id` is
  NEVER part of fault identity), plus positive recovery all-clear for non-watchdog units/timers.
- `final_failure`: independent `unit-final:` escalation that NEVER reads, writes, or reopens
  `unit_notices`, deduplicating across `oc.sh engine alert` and `oc-infra-watch`.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import math
import time
from typing import Any

from ..state import StateRefused
from ..state import messages as state_messages

VALID_MEANINGS: frozenset[str] = frozenset({"fault", "all_clear"})
VALID_SOURCES: frozenset[str] = frozenset({"stop", "watch", "completed_run", "completed_pass"})
VALID_FAULT_REASONS: frozenset[str] = frozenset({
    "execution_failed",
    "unit_missing",
    "unit_masked",
    "continuous_inactive",
    "timer_inactive",
    "read_unavailable",
    "infrastructure_failed",
})
VALID_ALL_CLEAR_REASONS: frozenset[str] = frozenset({
    "completed_run",
    "completed_pass",
    "active",
    "recovered",
})
_VOLATILE_NATIVE_KEYS: frozenset[str] = frozenset({
    "invocation_id",
    "boot_id",
    "last_run_time",
    "LastRunTime",
})


def _req_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StateRefused("invalid_argument", f"unit notice {name} must be a non-empty string, got {value!r}")
    return value.strip()


def _opt_str(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise StateRefused("invalid_argument", f"unit notice {name} must be a string or None, got {value!r}")
    cleaned = value.strip()
    return cleaned if cleaned else None


def _opt_int(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise StateRefused("invalid_argument", f"unit notice {name} must be an integer or None, got {value!r}")
    return value


def _req_observed_at(value: Any) -> float:
    if value is None:
        return time.time()
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise StateRefused("invalid_argument", f"unit notice observed_at must be a finite number, got {value!r}")
    return float(value)


def _strip_volatile_native(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _strip_volatile_native(v)
            for k, v in value.items()
            if k not in _VOLATILE_NATIVE_KEYS
        }
    if isinstance(value, list):
        return [_strip_volatile_native(item) for item in value]
    return value


def _canonical_native_facts(raw_json: str | None) -> str | None:
    if raw_json is None:
        return None
    if not isinstance(raw_json, str):
        raise StateRefused("invalid_argument", "native_facts_json must be a JSON string or None")
    try:
        parsed = json.loads(raw_json)
    except ValueError as err:
        raise StateRefused("invalid_argument", f"invalid native_facts_json: {err}") from None
    stripped = _strip_volatile_native(parsed)
    return json.dumps(stripped, sort_keys=True, separators=(",", ":"))


def _validate_fact(
    fact: Any,
    *,
    expected_meaning: str | None = None,
    expected_source: str | None = None,
    default_reason: str | None = None,
) -> dict[str, Any]:
    if not isinstance(fact, Mapping):
        raise StateRefused("invalid_argument", "unit notice fact must be a mapping")
    manager = _req_str(fact.get("manager"), "manager")
    unit = _req_str(fact.get("unit"), "unit")
    sender = _req_str(fact.get("sender"), "sender")

    raw_meaning = fact.get("meaning")
    meaning = expected_meaning if (raw_meaning is None and expected_meaning is not None) else raw_meaning
    if not isinstance(meaning, str) or meaning not in VALID_MEANINGS:
        raise StateRefused("invalid_argument", f"invalid unit notice meaning: {meaning!r}")
    if expected_meaning is not None and meaning != expected_meaning:
        raise StateRefused(
            "invalid_argument",
            f"expected unit notice meaning {expected_meaning!r}, got {meaning!r}",
        )

    raw_source = fact.get("source")
    source = expected_source if (raw_source is None and expected_source is not None) else raw_source
    if not isinstance(source, str) or source not in VALID_SOURCES:
        raise StateRefused("invalid_argument", f"invalid unit notice source: {source!r}")
    if expected_source is not None and source != expected_source:
        raise StateRefused(
            "invalid_argument",
            f"expected unit notice source {expected_source!r}, got {source!r}",
        )

    raw_reason = fact.get("reason")
    reason = default_reason if (raw_reason is None and default_reason is not None) else raw_reason
    allowed_reasons = VALID_FAULT_REASONS if meaning == "fault" else VALID_ALL_CLEAR_REASONS
    if not isinstance(reason, str) or reason not in allowed_reasons:
        raise StateRefused(
            "invalid_argument",
            f"invalid unit notice reason {reason!r} for meaning {meaning!r}",
        )

    native_facts_json = _opt_str(fact.get("native_facts_json"), "native_facts_json")
    if native_facts_json is not None:
        # Validate JSON structure eagerly on write so invalid payloads fail loudly.
        _canonical_native_facts(native_facts_json)

    return {
        "manager": manager,
        "unit": unit,
        "sender": sender,
        "meaning": meaning,
        "reason": reason,
        "source": source,
        "invocation_id": _opt_str(fact.get("invocation_id"), "invocation_id"),
        "service_result": _opt_str(fact.get("service_result"), "service_result"),
        "exit_code": _opt_str(fact.get("exit_code"), "exit_code"),
        "exit_status": _opt_int(fact.get("exit_status"), "exit_status"),
        "active_state": _opt_str(fact.get("active_state"), "active_state"),
        "sub_state": _opt_str(fact.get("sub_state"), "sub_state"),
        "error_code": _opt_str(fact.get("error_code"), "error_code"),
        "native_facts_json": native_facts_json,
        "observed_at": _req_observed_at(fact.get("observed_at")),
        "detail": _opt_str(fact.get("detail"), "detail"),
    }


def _fault_identity(row_or_fact: Mapping[str, Any]) -> tuple[Any, ...]:
    """Canonical fault identity strictly per Design §3.15.4:66 (`invocation_id` is NEVER included)."""
    reason = row_or_fact["reason"]
    if reason == "execution_failed":
        return (
            "execution_failed",
            row_or_fact.get("service_result"),
            row_or_fact.get("exit_code"),
            row_or_fact.get("exit_status"),
        )
    if reason in ("unit_missing", "unit_masked", "continuous_inactive", "timer_inactive"):
        return (
            reason,
            row_or_fact.get("active_state"),
            row_or_fact.get("sub_state"),
        )
    if reason == "read_unavailable":
        return ("read_unavailable", row_or_fact.get("error_code"))
    if reason == "infrastructure_failed":
        return ("infrastructure_failed", _canonical_native_facts(row_or_fact.get("native_facts_json")))
    raise StateRefused("invalid_argument", f"unrecognized fault reason: {reason!r}")


def _format_notice_body(norm: Mapping[str, Any], *, prior_id: int | None = None) -> str:
    parts = [
        f"Unit notice ({norm['meaning']}, reason={norm['reason']}, source={norm['source']}): "
        f"{norm['unit']} (manager={norm['manager']})",
    ]
    if norm["service_result"] is not None:
        parts.append(f"service_result={norm['service_result']}")
    if norm["exit_code"] is not None:
        parts.append(f"exit_code={norm['exit_code']}")
    if norm["exit_status"] is not None:
        parts.append(f"exit_status={norm['exit_status']}")
    if norm["active_state"] is not None:
        parts.append(f"active_state={norm['active_state']}")
    if norm["sub_state"] is not None:
        parts.append(f"sub_state={norm['sub_state']}")
    if norm["error_code"] is not None:
        parts.append(f"error_code={norm['error_code']}")
    if norm["invocation_id"] is not None:
        parts.append(f"invocation_id={norm['invocation_id']}")
    if norm["detail"] is not None:
        parts.append(f"detail={norm['detail']}")
    if prior_id is not None:
        parts.append(f"supersedes=M-{prior_id}")
    return "; ".join(parts) + "."


def _read_head(tx: Any, manager: str, unit: str) -> dict[str, Any] | None:
    row = tx.execute(
        "SELECT manager, unit, message_id, meaning, reason, source, "
        "invocation_id, service_result, exit_code, exit_status, "
        "active_state, sub_state, error_code, native_facts_json, observed_at "
        "FROM unit_notices WHERE manager = ? AND unit = ?",
        (manager, unit),
    ).fetchone()
    return dict(row) if row is not None else None


def _upsert_head(tx: Any, norm: Mapping[str, Any], message_id: int) -> None:
    tx.execute(
        """INSERT INTO unit_notices (
            manager, unit, message_id, meaning, reason, source,
            invocation_id, service_result, exit_code, exit_status,
            active_state, sub_state, error_code, native_facts_json, observed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(manager, unit) DO UPDATE SET
            message_id = excluded.message_id,
            meaning = excluded.meaning,
            reason = excluded.reason,
            source = excluded.source,
            invocation_id = excluded.invocation_id,
            service_result = excluded.service_result,
            exit_code = excluded.exit_code,
            exit_status = excluded.exit_status,
            active_state = excluded.active_state,
            sub_state = excluded.sub_state,
            error_code = excluded.error_code,
            native_facts_json = excluded.native_facts_json,
            observed_at = excluded.observed_at""",
        (
            norm["manager"],
            norm["unit"],
            int(message_id),
            norm["meaning"],
            norm["reason"],
            norm["source"],
            norm["invocation_id"],
            norm["service_result"],
            norm["exit_code"],
            norm["exit_status"],
            norm["active_state"],
            norm["sub_state"],
            norm["error_code"],
            norm["native_facts_json"],
            norm["observed_at"],
        ),
    )


def _clear_open_fault(tx: Any, norm: Mapping[str, Any]) -> dict[str, Any]:
    prior = _read_head(tx, norm["manager"], norm["unit"])
    if prior is None or prior["meaning"] != "fault":
        return {"published": False, "message_id": None, "action": "noop"}
    prior_id = int(prior["message_id"])
    key = f"unit-notice:{norm['manager']}:{norm['unit']}:clear:{prior_id}"
    msg, created = state_messages.insert_message(
        tx,
        key=key,
        kind="notice",
        sender=norm["sender"],
        to="role:primary",
        body=_format_notice_body(norm, prior_id=prior_id),
        delivery="steer",
        supersedes=prior_id,
        wake="now",
        now=norm["observed_at"],
    )
    msg_id = int(msg["id"])
    _upsert_head(tx, norm, msg_id)
    return {
        "published": True,
        "created": bool(created),
        "message_id": msg_id,
        "key": msg["key"],
        "supersedes": prior_id,
        "meaning": "all_clear",
    }


# @beacon[
#   id=engine.supervision.notices@UnitNotices,
#   slice_labels=opc-engine,opc-engine-check,opc-mail,
#   kind=ast,
#   comment=Single-head unit outage notice owner (F5, Design §3.15.4): unconditional stopped() publish, open-fault-only all-clears, canonical same_fault/observe comparison shared with first-fault evidence callers (invocation_id excluded), and independent final_failure() deduplicated on unit-final:<mgr>:<unit>:<inv|fault_msg_id>.,
# ]
class UnitNotices:
    """Single-owner writer of `unit_notices` and unit-outage `messages` rows (`supervision` + `state`)."""

    @staticmethod
    def same_fault(prior: Mapping[str, Any] | None, fact: Mapping[str, Any]) -> bool:
        """Use the core identity for first-fault evidence as well as recurring notice admission."""
        return (
            prior is not None and prior["meaning"] == "fault" and fact["meaning"] == "fault"
            and _fault_identity(prior) == _fault_identity(fact)
        )

    @staticmethod
    def stopped(tx: Any, fact: Mapping[str, Any]) -> dict[str, Any]:
        """Publish a non-success stop fault unconditionally (Design §3.15.4:68; zero equal-cause dedup)."""
        norm = _validate_fact(fact, expected_meaning="fault", expected_source="stop")
        prior = _read_head(tx, norm["manager"], norm["unit"])
        prior_id = int(prior["message_id"]) if prior is not None else None
        inv = norm["invocation_id"]
        if inv is not None:
            key = f"unit-notice:{norm['manager']}:{norm['unit']}:{inv}"
        else:
            key = f"unit-notice:{norm['manager']}:{norm['unit']}:stop:{prior_id or 0}"
        msg, created = state_messages.insert_message(
            tx,
            key=key,
            kind="notice",
            sender=norm["sender"],
            to="role:primary",
            body=_format_notice_body(norm, prior_id=prior_id),
            delivery="steer",
            supersedes=prior_id,
            wake="now",
            now=norm["observed_at"],
        )
        msg_id = int(msg["id"])
        if created or prior_id != msg_id:
            _upsert_head(tx, norm, msg_id)
        return {
            "published": True,
            "created": bool(created),
            "message_id": msg_id,
            "key": msg["key"],
            "supersedes": prior_id,
            "meaning": "fault",
        }

    @staticmethod
    def completed_run(tx: Any, fact: Mapping[str, Any]) -> dict[str, Any]:
        """Publish one all-clear for a timer job's clean exit-0 run strictly when a fault is open."""
        norm = _validate_fact(
            fact,
            expected_meaning="all_clear",
            expected_source="completed_run",
            default_reason="completed_run",
        )
        return _clear_open_fault(tx, norm)

    @staticmethod
    def completed_pass(tx: Any, fact: Mapping[str, Any]) -> dict[str, Any]:
        """Publish one all-clear for a watchdog daemon's first clean pass strictly when a fault is open."""
        norm = _validate_fact(
            fact,
            expected_meaning="all_clear",
            expected_source="completed_pass",
            default_reason="completed_pass",
        )
        return _clear_open_fault(tx, norm)

    @staticmethod
    def observe(tx: Any, fact: Mapping[str, Any]) -> dict[str, Any]:
        """Admit a recurring watch observation: compare canonical fault identity or clear an open fault."""
        norm = _validate_fact(fact, expected_source="watch")
        if norm["meaning"] == "all_clear":
            return _clear_open_fault(tx, norm)

        prior = _read_head(tx, norm["manager"], norm["unit"])
        new_ident = _fault_identity(norm)
        if UnitNotices.same_fault(prior, norm):
            return {
                "published": False,
                "message_id": int(prior["message_id"]),
                "action": "unchanged_fault",
            }

        prior_id = int(prior["message_id"]) if prior is not None else None
        inv = norm["invocation_id"]
        key: str | None = None
        if inv is not None:
            candidate = f"unit-notice:{norm['manager']}:{norm['unit']}:{inv}"
            existing = tx.execute("SELECT id FROM messages WHERE key = ?", (candidate,)).fetchone()
            if existing is None:
                key = candidate
        if key is None:
            digest_payload = json.dumps(
                {
                    "manager": norm["manager"],
                    "unit": norm["unit"],
                    "prior_id": prior_id,
                    "identity": list(new_ident),
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            digest = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()[:12]
            key = f"unit-notice:{norm['manager']}:{norm['unit']}:watch:{prior_id or 0}:{digest}"

        msg, created = state_messages.insert_message(
            tx,
            key=key,
            kind="notice",
            sender=norm["sender"],
            to="role:primary",
            body=_format_notice_body(norm, prior_id=prior_id),
            delivery="steer",
            supersedes=prior_id,
            wake="now",
            now=norm["observed_at"],
        )
        msg_id = int(msg["id"])
        _upsert_head(tx, norm, msg_id)
        return {
            "published": True,
            "created": bool(created),
            "message_id": msg_id,
            "key": msg["key"],
            "supersedes": prior_id,
            "meaning": "fault",
        }

    @staticmethod
    def final_failure(tx: Any, fact: Mapping[str, Any]) -> dict[str, Any]:
        """Publish an independent `unit-final:` notice to `role:primary`; NEVER reads or mutates `unit_notices`."""
        if not isinstance(fact, Mapping):
            raise StateRefused("invalid_argument", "final_failure fact must be a mapping")
        manager = _req_str(fact.get("manager"), "manager")
        unit = _req_str(fact.get("unit"), "unit")
        sender = _req_str(fact.get("sender"), "sender")
        inv = _opt_str(fact.get("invocation_id"), "invocation_id")
        fault_message_id = _opt_int(fact.get("fault_message_id"), "fault_message_id")
        if fault_message_id is not None and fault_message_id < 1:
            raise StateRefused("invalid_argument", f"fault_message_id must be >= 1, got {fault_message_id!r}")
        service_result = _opt_str(fact.get("service_result"), "service_result")
        exit_code = _opt_str(fact.get("exit_code"), "exit_code")
        exit_status = _opt_int(fact.get("exit_status"), "exit_status")
        active_state = _opt_str(fact.get("active_state"), "active_state")
        sub_state = _opt_str(fact.get("sub_state"), "sub_state")
        observed_at = _req_observed_at(fact.get("observed_at"))

        if inv is not None:
            key = f"unit-final:{manager}:{unit}:{inv}"
        elif fault_message_id is not None:
            key = f"unit-final:{manager}:{unit}:{fault_message_id}"
        else:
            raise StateRefused(
                "invalid_argument",
                "final_failure requires non-empty invocation_id or integer fault_message_id",
            )

        body = (
            f"Final failure escalation for {unit} (manager={manager}): "
            f"invocation_id={inv or 'not known'}, "
            f"service_result={service_result or 'not known'}, "
            f"exit_code={exit_code or 'not known'}, "
            f"exit_status={exit_status if exit_status is not None else 'not known'}, "
            f"active_state={active_state or 'not known'}, "
            f"sub_state={sub_state or 'not known'}."
        )
        msg, created = state_messages.insert_message(
            tx,
            key=key,
            kind="notice",
            sender=sender,
            to="role:primary",
            body=body,
            delivery="steer",
            supersedes=None,
            wake="now",
            now=observed_at,
        )
        return {
            "published": bool(created),
            "created": bool(created),
            "message_id": int(msg["id"]),
            "key": msg["key"],
        }
