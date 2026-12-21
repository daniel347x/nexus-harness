"""First-class refusal ledger ingest from F4 Room.refusals and R11 Room.proxy_exchanges.

Local start/admission/dispatch refusals arrive via keyset-paged Room.refusals(since_id=..., limit=200)
over F4 refusals_events. Upstream proxied HTTP/stream refusals arrive strictly from R11
Room.proxy_exchanges(session) for unsettled sessions. No log files, timestamp match windows,
default account guesses, or derived seat-failure heuristics exist here.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any, Iterable

import allocator_providers as provider_table
import transport_routes
from usage_db_store import state_get, state_put, upsert_refusal

REFUSALS_CURSOR_KEY = "refusals:last_id"
REFUSALS_UNTIL_KEY = "refusals:until"
UPSTREAM_REFUSAL_STATUSES = frozenset({401, 402, 403, 429, 502, 503, 529})

# The proxy's route names -> the provider id stored on calls, and back, from the one transport route table.
ROUTE_PROVIDER = transport_routes.route_providers()
PROVIDER_ROUTE = {v: k for k, v in ROUTE_PROVIDER.items()}


# @beacon[
#   id=usage-db-refusals@classify_refusal,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Delegates refusal classification to the unified provider table in config/allocator-providers.json (allocator_providers.classify_refusal): provider code first, table text when no decisive code exists, proxy coarse kind, then HTTP status; unknowns are other.,
# ]
def classify_refusal(provider, status=None, code=None, text="", coarse=None):
    """The refusal kind for one refusal event, read from the unified provider refusal table."""
    return provider_table.classify_refusal(provider, status=status, code=code, text=text, coarse=coarse)


def is_refusal_error(error_type, status, body, provider=None):
    """Whether an OpenCode error part is a provider refusal according to the unified provider table."""
    return provider_table.is_refusal_error(error_type, status, body, provider=provider)


def provider_code_of(body, provider=None):
    """The provider's own code in a stored response body, via the shared provider code extractor."""
    return provider_table.extract_provider_code(body, provider=provider)


def _parse_epoch(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num / 1000.0 if abs(num) > 1e11 else num
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        except ValueError:
            try:
                num = float(text)
                return num / 1000.0 if abs(num) > 1e11 else num
            except ValueError:
                return None
    return None


def _unwrap_room_page(resp: Any, op: str) -> tuple[list[dict[str, Any]], bool]:
    if not isinstance(resp, dict):
        raise RuntimeError(f"{op}: unexpected reply {resp!r}")
    if resp.get("ok"):
        items = resp["items"]
        if not isinstance(items, list):
            raise RuntimeError(f"{op}: malformed items {type(items).__name__}")
        has_more = resp["has_more"]
        _ = resp["next_cursor"]
        return list(items), bool(has_more)
    err = resp.get("error") or {}
    if isinstance(err, dict) and err.get("code") in ("not_found", "unknown_coverage"):
        return [], False
    if isinstance(err, dict):
        raise RuntimeError(f"{op}: {err.get('code')}: {err.get('message')}")
    raise RuntimeError(f"{op}: {err or resp}")


def _ingest_room_refusals(db, room, *, limit: int = 200) -> dict[str, Any]:
    if room is None or not hasattr(room, "refusals"):
        return {"status": "Room.refusals unavailable (pending Unit 2 2f4)", "events": 0, "pages": 0}
    cursor_id = int(state_get(db, REFUSALS_CURSOR_KEY, 0) or 0)
    max_id = cursor_id
    counts = Counter()
    while True:
        items, more = _unwrap_room_page(room.refusals(since_id=max_id, limit=limit), "Room.refusals")
        counts["pages"] += 1
        page_max = max_id
        for row in items:
            eid = int(row["id"])
            if eid <= max_id:
                continue
            at = _parse_epoch(row.get("at"))
            if at is None:
                continue
            provider = row.get("provider") or row.get("pool") or row.get("engine")
            code = row.get("code")
            act = row.get("act")
            detail = str(row.get("detail") or code or "")[:300]
            upsert_refusal(
                db,
                {
                    "id": f"room:{eid}",
                    "timestamp": at,
                    "provider": provider,
                    "account": row.get("login"),
                    "route": None,
                    "http_status": None,
                    "provider_code": code,
                    "kind": code or act or "refusal",
                    "session_id": row.get("session"),
                    "model": row.get("model"),
                    "retried": None,
                    "retry_attempts": None,
                    "retry_wait_s": None,
                    "seat_failed": None,
                    "source": "room_refusals",
                    "reason": act,
                    "detail": detail,
                },
            )
            counts["events"] += 1
            if eid > page_max:
                page_max = eid
        max_id = page_max
        if not more or not items:
            break
    if max_id > cursor_id:
        state_put(db, REFUSALS_CURSOR_KEY, max_id)
    return {"events": counts["events"], "pages": counts["pages"], "since_id": max_id}


def _ingest_proxy_exchanges_refusals(db, room, sessions: Iterable[str]) -> dict[str, Any]:
    """Classify only the existing HTTP-status-or-failed candidates selected by Room."""
    if room is None or not hasattr(room, "proxy_exchanges"):
        return {"status": "Room.proxy_exchanges unavailable (pending Unit 3/2 F3)", "events": 0}
    counts = Counter()
    for sid in sessions:
        items, _more = _unwrap_room_page(
            room.proxy_exchanges(sid, refusal_statuses=UPSTREAM_REFUSAL_STATUSES),
            f"Room.proxy_exchanges({sid})")
        for row in items:
            eid = row.get("exchange_id")
            if not eid:
                continue
            status = row.get("http_status")
            state = row.get("state")
            is_http_refusal = isinstance(status, int) and not isinstance(status, bool) and status in UPSTREAM_REFUSAL_STATUSES
            if not is_http_refusal and state != "failed":
                continue
            at = _parse_epoch(row.get("ended_at"))
            if at is None:
                at = _parse_epoch(row.get("forwarded_at"))
            if at is None:
                continue
            route = row.get("route")
            provider = ROUTE_PROVIDER.get(route, route)
            err_type = row.get("error_type")
            if is_http_refusal and status in (401, 402, 403, 429):
                kind = classify_refusal(provider, status, err_type, "")
            elif is_http_refusal:
                kind = f"http_{status}"
            else:
                kind = err_type or "failed"
            account = row.get("wire_account_id") if isinstance(row.get("wire_account_id"), str) and row.get("wire_account_id") else None
            model = row.get("response_model") or row.get("requested_model")
            reason = err_type or row.get("stream_outcome") or (f"http_{status}" if is_http_refusal else state)
            detail_parts = [str(route or "unknown route")]
            if state:
                detail_parts.append(str(state))
            if is_http_refusal:
                detail_parts.append(f"status={status}")
            if err_type:
                detail_parts.append(str(err_type))
            upsert_refusal(
                db,
                {
                    "id": f"proxy:{eid}",
                    "timestamp": at,
                    "provider": provider,
                    "account": account,
                    "route": route or None,
                    "http_status": status if isinstance(status, int) and not isinstance(status, bool) else None,
                    "provider_code": err_type,
                    "kind": kind,
                    "session_id": row.get("session_id") or sid,
                    "model": model,
                    "retried": None,
                    "retry_attempts": None,
                    "retry_wait_s": None,
                    "seat_failed": None,
                    "source": "proxy_exchanges",
                    "reason": reason,
                    "detail": " ".join(detail_parts)[:300],
                },
            )
            counts["events"] += 1
    return {"events": counts["events"]}


# @beacon[
#   id=usage-db-refusals@ingest_refusals,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Ingests local start/admission/dispatch refusals via keyset-paged Room.refusals(since_id=...) and upstream proxied HTTP/stream refusals via R11 Room.proxy_exchanges(session) for unsettled sessions, advancing since_id and refusals:until only in the committing transaction with zero log scans, match windows, or default accounts.,
# ]
def ingest_refusals(
    db,
    room,
    sessions: Iterable[str] = (),
    *,
    until: float | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Ingest structured Room.refusals and R11 proxy_exchanges refusal rows into the ledger."""
    room_receipt = _ingest_room_refusals(db, room, limit=limit)
    proxy_receipt = _ingest_proxy_exchanges_refusals(db, room, sessions)
    if until is not None:
        prev = state_get(db, REFUSALS_UNTIL_KEY, 0.0)
        prev_val = float(prev) if isinstance(prev, (int, float)) else 0.0
        state_put(db, REFUSALS_UNTIL_KEY, max(float(until), prev_val))
    total = int(room_receipt.get("events", 0)) + int(proxy_receipt.get("events", 0))
    return {"room": room_receipt, "proxy": proxy_receipt, "events": total}
