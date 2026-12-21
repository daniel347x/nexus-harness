"""First-class ChatGPT login observations from R11 proxy_exchanges and OpenCode message API."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

from model_catalog import chatgpt_public_models

BUILD_KEY = "chatgpt-login-evidence-v1"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS chatgpt_login_observations (
         call_id TEXT PRIMARY KEY, credential_id TEXT, category TEXT NOT NULL,
         observed_at REAL NOT NULL, model TEXT)""",
    """CREATE INDEX IF NOT EXISTS chatgpt_login_latest
         ON chatgpt_login_observations(category, credential_id, observed_at DESC, call_id DESC)""",
)
UNSCOPED_AUTH_CATEGORY = "authorization_provider_unknown"
CATEGORY_NOT_KNOWN = "not known"


def public_models() -> frozenset[str]:
    """The live ChatGPT public-model set from the one models catalog."""
    return chatgpt_public_models()


def _public_model(value: Any, allowed: frozenset[str] | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.startswith("openai/"):
        text = text.removeprefix("openai/")
    valid = chatgpt_public_models() if allowed is None else allowed
    return text if text in valid else None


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


def _record(db, call_id: str, credential_id: str | None, category: str, at: float, model: str | None) -> int:
    valid_model = _public_model(model)
    cur = db.execute(
        """INSERT INTO chatgpt_login_observations VALUES (?,?,?,?,?)
        ON CONFLICT(call_id) DO UPDATE SET credential_id=excluded.credential_id, category=excluded.category,
        observed_at=excluded.observed_at, model=excluded.model
        WHERE chatgpt_login_observations.observed_at <= excluded.observed_at
        AND (chatgpt_login_observations.credential_id IS NOT excluded.credential_id
             OR chatgpt_login_observations.category IS NOT excluded.category
             OR chatgpt_login_observations.observed_at IS NOT excluded.observed_at
             OR chatgpt_login_observations.model IS NOT excluded.model)""",
        (call_id, credential_id, category, at, valid_model),
    )
    return int(cur.rowcount or 0)


def _proxy_category(row: dict[str, Any]) -> str | None:
    """Map an R11 proxy_exchanges row's typed fields to a login observation category without prose regexes."""
    state = row.get("state")
    if state == "forwarded":
        return None
    if state == "completed":
        status = row.get("http_status")
        outcome = row.get("stream_outcome")
        if isinstance(status, int) and not isinstance(status, bool):
            if 200 <= status < 300:
                if outcome == "normal_end":
                    return "success"
                if isinstance(outcome, str) and outcome and outcome != "unknown":
                    return outcome
                return CATEGORY_NOT_KNOWN
            if status >= 400:
                return f"http_{status}"
        return CATEGORY_NOT_KNOWN
    if state == "failed":
        err_type = row.get("error_type")
        if isinstance(err_type, str) and err_type.strip() and err_type.strip().lower() != "unknown":
            return err_type.strip()
        return CATEGORY_NOT_KNOWN
    return CATEGORY_NOT_KNOWN


def _unwrap_room_items(resp: Any, op: str) -> list[dict[str, Any]]:
    if not isinstance(resp, dict):
        raise RuntimeError(f"{op}: unexpected reply {resp!r}")
    if resp.get("ok"):
        items = resp["items"]
        if not isinstance(items, list):
            raise RuntimeError(f"{op}: malformed items {type(items).__name__}")
        return list(items)
    err = resp.get("error") or {}
    if isinstance(err, dict) and err.get("code") in ("not_found", "unknown_coverage"):
        return []
    if isinstance(err, dict):
        raise RuntimeError(f"{op}: {err.get('code')}: {err.get('message')}")
    raise RuntimeError(f"{op}: {err or resp}")


# @beacon[
#   id=usage-db-login@ingest_proxy_login_observations,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Fold Room-selected ChatGPT wire exchanges in completed or failed states, exhausting account keysets before the existing typed category/model fold. Keep unknown categories, recorded clocks and transaction-owned BUILD_KEY without prose matching or forwarded-row hydration.,
# ]
def ingest_proxy_login_observations(
    db,
    room,
    sessions: Iterable[str] = (),
    *,
    accounts: Iterable[str] = (),
    until: float | None = None,
) -> dict[str, Any]:
    """Fold every selected ChatGPT exchange from declared wire fields, including all account pages."""
    from usage_db_store import state_get, state_put

    if room is None:
        return {"rows": 0, "changed": 0, "status": "Room unavailable"}

    has_by_session = hasattr(room, "proxy_exchanges")
    has_by_account = hasattr(room, "proxy_exchanges_by_account")
    if not has_by_session and not has_by_account:
        return {"rows": 0, "changed": 0, "status": "Room.proxy_exchanges unavailable (pending Unit 3/2 F3)"}

    collected: dict[str, dict[str, Any]] = {}
    if has_by_session:
        for sid in sessions:
            for row in _unwrap_room_items(
                room.proxy_exchanges(sid, wire_account_kind="chatgpt_account_id", states=("completed", "failed")),
                f"Room.proxy_exchanges({sid})",
            ):
                eid = row.get("exchange_id")
                if eid:
                    collected[str(eid)] = row
    if has_by_account:
        for acct in accounts:
            cursor, seen_cursors = None, set()
            while True:
                answer = room.proxy_exchanges_by_account(
                    acct, wire_account_kind="chatgpt_account_id", states=("completed", "failed"),
                    cursor=cursor,
                )
                for row in _unwrap_room_items(answer, f"Room.proxy_exchanges_by_account({acct})"):
                    eid = row.get("exchange_id")
                    if eid:
                        collected[str(eid)] = row
                if not answer.get("has_more"):
                    break
                cursor = answer.get("next_cursor")
                if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                    raise RuntimeError("Room.proxy_exchanges_by_account cursor did not advance")
                seen_cursors.add(cursor)

    allowed_models = chatgpt_public_models()
    changed = 0
    seen = 0
    max_at: float | None = None
    for eid in sorted(collected):
        row = collected[eid]
        if row.get("wire_account_kind") != "chatgpt_account_id":
            continue
        wire_account_id = row.get("wire_account_id")
        if not isinstance(wire_account_id, str) or not wire_account_id.strip():
            continue
        category = _proxy_category(row)
        if category is None:
            continue
        observed_at = _parse_epoch(row.get("ended_at"))
        if observed_at is None:
            observed_at = _parse_epoch(row.get("forwarded_at"))
        if observed_at is None:
            continue
        model = _public_model(row.get("response_model"), allowed_models)
        if model is None:
            model = _public_model(row.get("requested_model"), allowed_models)
        seen += 1
        changed += _record(db, "proxy:" + eid, wire_account_id.strip(), category, observed_at, model)
        max_at = observed_at if max_at is None else max(max_at, observed_at)

    mark = float(until) if until is not None else max_at
    if mark is not None:
        prev = state_get(db, BUILD_KEY, 0.0)
        prev_val = float(prev) if isinstance(prev, (int, float)) else 0.0
        state_put(db, BUILD_KEY, max(mark, prev_val))

    return {"rows": seen, "changed": changed}


# @beacon[
#   id=usage-db-login@record_unscoped_authorizations,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Records pre-HTTP OpenCode provider.auth failures (error.type=='provider.auth' with error.status IS NULL) from OpenCode message API records under credential_id=None (credential not known) with zero SQLite reads.,
# ]
def record_unscoped_authorizations(db, messages: Iterable[dict[str, Any]]) -> int:
    """Record pre-HTTP provider.auth failures from OpenCode message API assistant/idle records."""
    allowed_models = chatgpt_public_models()
    changed = 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        msg_type = msg.get("type")
        if msg_type not in ("assistant", "idle"):
            continue
        if msg_type == "idle" and msg.get("outcome") is not None and msg.get("outcome") != "failed":
            continue
        err = msg.get("error")
        if not isinstance(err, dict):
            continue
        if err.get("type") != "provider.auth" or err.get("status") is not None:
            continue
        msg_id = msg.get("id")
        if not msg_id:
            continue
        time_obj = msg.get("time") if isinstance(msg.get("time"), dict) else {}
        at = _parse_epoch(time_obj.get("created") if time_obj.get("created") is not None else msg.get("created_at"))
        if at is None:
            continue
        model_obj = msg.get("model")
        raw_model = model_obj.get("id") if isinstance(model_obj, dict) else model_obj
        model = _public_model(raw_model, allowed_models)
        changed += _record(db, "opencode:" + str(msg_id), None, UNSCOPED_AUTH_CATEGORY, at, model)
    return changed
