#!/usr/bin/env python3
"""Run-on alert publisher: validate repair_status, admit declared writers, subject fence, capture, notify, receipt.

Run through `oc.sh runon_alert --parent HANDLE [--key K] [--no-notify]`; JSON arrives on stdin.
Admits ONLY declared writers per Unit 4 U4-P15 / O21 (Desk D-899 rev 1, packet-so-r22):
  1. I-3 calling session (`engine.identity.session_identity` + `state_sessions.check_caller`,
     covering both a session's own run and OpenCode `plugins/runon-safeguard.ts` forwarding the
     hooked `event.sessionID` in a clean `OPENCODE_SESSION_ID` child env; deliberate same-user
     forging stays on Design §6.5's same-user Tolerated line), or
  2. Kernel-attested `job:oc-upgrade-watch` (`engine.identity.attested_unit`).

Checks subject `Room.session(subject_session, live=False).close_requested_at IS NULL` before capture
and again before `Mail.send` (skipping late side effects on closed sessions, never treating an
unknown or missing subject as open). Zero broad exception swallows, zero receipt delivery status,
zero env-based state-dir overrides, and zero birth-metadata arguments on Workflowy captures.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sys
import uuid
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import identity  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.msg import vocab  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.state import sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402

VALID_REPAIR_STATUSES: frozenset[str] = frozenset({"repaired", "refused", "failed", "none"})
ADMITTED_ATTESTED_UNITS: frozenset[tuple[str, str]] = frozenset({("job", "oc-upgrade-watch")})
RECEIPT_KEYS: frozenset[str] = frozenset(
    {"alert_id", "detected_at", "source", "repair_status", "parent", "anchor", "message_id"}
)
NOTICE_BYTE_LIMIT = 4096


class AlertRefused(RuntimeError):
    """Typed refusal for invalid payloads, unadmitted writers, or Room lookup errors."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def default_receipt_root() -> Path:
    """Fixed diagnostic receipt directory; computed at call time and ignores env overrides."""
    return Path.home() / ".local" / "state" / "opencode-companion" / "runon-alerts"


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


def _notice_value(value: Any, limit: int = 120) -> str:
    if value is None:
        return "not recorded"
    cleaned = " ".join(str(value).replace("\r", " ").replace("\n", " ").split())
    if not cleaned:
        return "not recorded"
    return cleaned[:limit]


def _bounded_notice(text: str, *, footer: str = "", limit: int = NOTICE_BYTE_LIMIT) -> str:
    suffix = f"\n\n{footer.strip()}" if footer and footer.strip() else ""
    combined = f"{text.rstrip()}{suffix}"
    if len(combined.encode("utf-8")) <= limit:
        return combined
    suffix_bytes = len(suffix.encode("utf-8"))
    ellipsis = "\n[truncated]"
    budget = max(0, limit - suffix_bytes - len(ellipsis.encode("utf-8")))
    encoded = text.rstrip().encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip()
    return f"{encoded}{ellipsis}{suffix}"


def _validate_repair_status(payload: Mapping[str, Any]) -> str:
    raw = payload.get("repair_status")
    if not isinstance(raw, str) or raw not in VALID_REPAIR_STATUSES:
        allowed = ", ".join(sorted(VALID_REPAIR_STATUSES))
        raise AlertRefused(
            "invalid_repair_status",
            f"payload repair_status must be one of {{{allowed}}}, got {raw!r}",
        )
    return raw


def short_joins_only(payload: Mapping[str, Any]) -> bool:
    """True only when every flagged field triggered on the join path alone (glue is False)."""
    hits = payload.get("hits") or []
    return bool(hits) and all(isinstance(hit, dict) and hit.get("glue") is False for hit in hits)


def alert_text(payload: Mapping[str, Any], *, repair_status: str | None = None) -> str:
    """Format one bounded alert body carrying repair_status verbatim."""
    status = repair_status if repair_status is not None else _validate_repair_status(payload)
    if status not in VALID_REPAIR_STATUSES:
        raise AlertRefused("invalid_repair_status", f"unsupported repair_status {status!r}")
    label = "TEST" if payload.get("label") == "TEST" else "DETECTION"
    model = payload.get("model")
    if isinstance(model, dict):
        model = f"{model.get('providerID', 'not recorded')}/{model.get('id', 'not recorded')}"
    lines = [
        f"RUN-ON TAP {label} — automated observation, not a new instruction from Dan.",
        f"Repair status: {status}",
        f"Session: {_notice_value(payload.get('session'), 120)}",
        f"Model: {_notice_value(model, 160)}",
        f"Tool: {_notice_value(payload.get('tool'))}; operation: {_notice_value(payload.get('verb'))}",
        f"Target: {_notice_value(payload.get('target'))}",
        f"Call: {_notice_value(payload.get('call'), 160)}; message: {_notice_value(payload.get('message'), 160)}",
    ]
    for hit in (payload.get("hits") or [])[:3]:
        if isinstance(hit, Mapping):
            lines.extend(
                [
                    f"Field: {_notice_value(hit.get('field'))}",
                    "Excerpt (verbatim):",
                    "```text",
                    str(hit.get("excerpt") or "")[:280],
                    "```",
                ]
            )
    lines.append(
        "This is the labelled installation proof; no incident response is needed."
        if label == "TEST"
        else "Inspect this write and tell Dan if glue recurred. Do not repeat or repair the write automatically."
    )
    return _bounded_notice("\n".join(lines))


def _resolve_writer(
    env: Mapping[str, Any] | None,
    store: Store,
) -> tuple[str, bool, str | None]:
    """Return (caller_id, attested_actor, act) strictly for declared writers, else refuse loudly."""
    try:
        sid = identity.session_identity(env)
    except IdentityRefused as exc:
        if exc.code != "no_identity":
            raise AlertRefused(exc.code, exc.message) from exc
    else:
        try:
            state_sessions.check_caller(_read_only_tx(store), None, env)
        except StateRefused as exc:
            raise AlertRefused(exc.code, exc.message) from exc
        return sid, False, None

    try:
        unit_kind, bare_unit = identity.attested_unit(environ=env)
    except IdentityRefused as exc:
        raise AlertRefused(
            "writer_not_admitted",
            f"no declared run-on alert writer attested ({exc.code}: {exc.message})",
        ) from exc

    if (unit_kind, bare_unit) not in ADMITTED_ATTESTED_UNITS:
        raise AlertRefused(
            "writer_not_admitted",
            f"attested unit {unit_kind}:{bare_unit} is not an admitted run-on alert writer",
        )
    return f"{unit_kind}:{bare_unit}", True, "notice"


async def capture(
    parent: str,
    text: str,
    label: str,
    *,
    wf_factory: Callable[[], Any] | None = None,
) -> str:
    """Capture one Anchor Point under --parent via oc_common.WorkflowyHTTP (zero birth metadata)."""
    from oc_common import WorkflowyHTTP

    factory = wf_factory or WorkflowyHTTP
    async with factory() as wf:
        raw = await wf.call(
            "anchor",
            "point.capture",
            {
                "parent_handle": parent,
                "name": f"🚨 Run-on tap {label.lower()}",
                "content": text,
                "ap_id": "auto",
            },
        )
    try:
        response = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise RuntimeError(f"run-on alert capture returned non-JSON reply: {raw!r}") from exc
    if not isinstance(response, dict) or response.get("success") is not True:
        raise RuntimeError(f"run-on alert capture was not acknowledged: {response!r}")
    detail = response.get("detail") if isinstance(response.get("detail"), dict) else response
    handle = detail.get("ap_id") or detail.get("uuid") or response.get("ap_id") or response.get("uuid")
    if not isinstance(handle, str) or not handle.strip():
        raise RuntimeError(f"run-on alert capture returned no handle: {response!r}")
    return handle.strip()


def notify_manager(
    text: str,
    *,
    key: str | None = None,
    record: str | None = None,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Send ONE keyed Mail.send notice to role:primary strictly as an admitted declared writer."""
    owned_store: Store | None = None
    if store is None:
        owned_store = Store.open()
        cur_store = owned_store
    else:
        cur_store = store
    try:
        caller_id, attested_actor, act = _resolve_writer(env, cur_store)
        full_key = (
            vocab.namespace_key("runon", caller_id, key)
            if key is not None
            else f"runon:{caller_id}:{uuid.uuid4().hex}"
        )
        norm_record = (
            record
            if isinstance(record, str) and record.lower().startswith("[ap:") and record.endswith("]")
            else None
        )
        return Mail(cur_store).send(
            kind="notice",
            body=text,
            key=full_key,
            to="role:primary",
            delivery="steer",
            record=norm_record,
            wake="now",
            env=env,
            attested_actor=attested_actor,
            act=act,
        )
    finally:
        if owned_store is not None:
            owned_store.close()


def _check_subject_open(
    store: Store,
    payload: Mapping[str, Any],
) -> tuple[str, Any]:
    """Read subject session's close_requested_at strictly through Room (never treating unknown as open).

    Returns (subject_session, close_requested_at):
      - close_requested_at is None -> subject is positively known open.
      - close_requested_at is not None -> subject is positively known closed (fence skips late effects).
    Raises AlertRefused on missing/blank session id, missing session row (not_found), or Room error.
    """
    raw_subject = payload.get("session")
    if not isinstance(raw_subject, str) or not raw_subject.strip():
        raise AlertRefused(
            "subject_session_unknown",
            "payload.session must be a non-empty session id to check close_requested_at",
        )
    subject_session = raw_subject.strip()
    ans = Room.over(store).session(subject_session, live=False)
    if not ans.get("ok") or not isinstance(ans.get("data"), Mapping):
        code = str(ans.get("code") or "room_error")
        message = str(ans.get("message") or "Room.session failed")
        raise AlertRefused(
            "subject_not_found" if code == "not_found" else code,
            f"subject session {subject_session!r}: {message}",
        )
    return subject_session, ans["data"].get("close_requested_at")


# @beacon[
#   id=opc-runon@publish_alert,
#   slice_labels=opc-basic,opc-mail,
#   kind=ast,
#   comment=Locked run-on alert publisher (U4-P15 / O21 Desk D-899 rev 1): validates repair_status verbatim, admits ONLY declared writers (I-3 session including OpenCode clean OPENCODE_SESSION_ID forwarding, or attested job:oc-upgrade-watch) before capture unless --no-notify or short joins only, checks subject Room.session(..., live=False).close_requested_at IS NULL before capture and again before Mail.send (skipping late effects on closed subjects and refusing unknown/missing subjects), pre-checks Room.message_by_key for Window B deduplication on --key, captures via WorkflowyHTTP with zero birth metadata, sends one keyed Mail.send notice to role:primary, and writes a fixed-path 7-key diagnostic receipt with zero delivery status or swallows.,
# ]
async def publish_alert(
    payload: Mapping[str, Any],
    parent: str,
    root: Path | None = None,
    *,
    key: str | None = None,
    no_notify: bool = False,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    capture_fn: Callable[[str, str, str], Any] = capture,
    notify_fn: Callable[..., tuple[dict[str, Any], bool]] | None = None,
) -> dict[str, Any]:
    """Execute the locked run-on alert contract (common-base-r22 11-s11:100, O21 Desk D-899 rev 1)."""
    if not isinstance(payload, Mapping):
        raise AlertRefused("invalid_payload", "payload must be a JSON object")

    # (1) Validate repair_status verbatim.
    repair_status = _validate_repair_status(payload)

    # (2) Decide whether notice is required and check writer admission BEFORE any capture.
    needs_notice = (not no_notify) and (payload.get("label") == "TEST" or not short_joins_only(payload))

    owned_store: Store | None = None
    cur_store: Store | None = store
    caller_id: str | None = None
    attested_actor = False
    act: str | None = None
    full_key: str | None = None

    try:
        if cur_store is None:
            owned_store = Store.open() if needs_notice else Store.reader()
            cur_store = owned_store

        if needs_notice:
            caller_id, attested_actor, act = _resolve_writer(env, cur_store)
        elif key is not None:
            try:
                caller_id, attested_actor, act = _resolve_writer(env, cur_store)
            except AlertRefused:
                caller_id = None

        # (3) Pre-capture subject close fence through the ONE Room path (never decide unknown as open).
        subject_session, close_requested_at = _check_subject_open(cur_store, payload)
        if close_requested_at is not None:
            return {
                "skipped": True,
                "skip_reason": "subject_close_requested",
                "stage": "before_capture",
                "subject_session": subject_session,
                "close_requested_at": close_requested_at,
                "alert_id": None,
                "detected_at": None,
                "source": dict(payload),
                "repair_status": repair_status,
                "parent": parent,
                "anchor": None,
                "message_id": None,
                "receipt_path": None,
            }

        # (4) Window B pre-check on --key K BEFORE capturing.
        if key is not None and caller_id is not None:
            full_key = vocab.namespace_key("runon", caller_id, key)
            hit = Room.over(cur_store).message_by_key(full_key)
            if hit["ok"]:
                existing = hit["data"]
                return {
                    "deduplicated": True,
                    "alert_id": None,
                    "detected_at": None,
                    "source": dict(payload),
                    "repair_status": repair_status,
                    "parent": parent,
                    "anchor": existing.get("record"),
                    "message_id": existing["id"],
                    "receipt_path": None,
                }
            if hit.get("code") != "not_found":
                raise AlertRefused(
                    str(hit.get("code") or "room_error"),
                    str(hit.get("message") or "Room.message_by_key failed"),
                )
        elif needs_notice and caller_id is not None:
            full_key = f"runon:{caller_id}:{uuid.uuid4().hex}"

        # (5) Capture Anchor Point under --parent (fails loudly, zero swallow).
        text = alert_text(payload, repair_status=repair_status)
        label = "test" if payload.get("label") == "TEST" else "detection"
        anchor = await capture_fn(parent, text, label)

        alert_id = str(uuid.uuid4())
        receipt_root = default_receipt_root() if root is None else Path(root)
        receipt_path = receipt_root / f"{alert_id}.json"

        # (6) Re-check subject close fence immediately before Mail.send, then send notice when required.
        message_id: int | None = None
        if needs_notice:
            subject_session, close_requested_at = _check_subject_open(cur_store, payload)
            if close_requested_at is not None:
                return {
                    "skipped": True,
                    "skip_reason": "subject_close_requested",
                    "stage": "before_mail",
                    "subject_session": subject_session,
                    "close_requested_at": close_requested_at,
                    "alert_id": None,
                    "detected_at": None,
                    "source": dict(payload),
                    "repair_status": repair_status,
                    "parent": parent,
                    "anchor": anchor,
                    "message_id": None,
                    "receipt_path": None,
                }
            notice_body = _bounded_notice(text, footer=f"Anchor: {anchor}\nLocal alert receipt: {receipt_path}")
            if notify_fn is not None:
                row, _created = notify_fn(notice_body, key=key, record=anchor, store=cur_store, env=env)
            else:
                assert full_key is not None
                norm_record = (
                    anchor
                    if isinstance(anchor, str) and anchor.lower().startswith("[ap:") and anchor.endswith("]")
                    else None
                )
                row, _created = Mail(cur_store).send(
                    kind="notice",
                    body=notice_body,
                    key=full_key,
                    to="role:primary",
                    delivery="steer",
                    record=norm_record,
                    wake="now",
                    env=env,
                    attested_actor=attested_actor,
                    act=act,
                )
            message_id = int(row["id"])

        # (7) Write diagnostic receipt under fixed path with exact 7 keys (zero "status" key).
        receipt: dict[str, Any] = {
            "alert_id": alert_id,
            "detected_at": datetime.now(timezone.utc).isoformat(),
            "source": dict(payload),
            "repair_status": repair_status,
            "parent": parent,
            "anchor": anchor,
            "message_id": message_id,
        }
        receipt_root.mkdir(parents=True, exist_ok=True)
        temporary = receipt_path.with_name(f".{receipt_path.name}.{secrets.token_hex(8)}.tmp")
        try:
            temporary.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(receipt_path)
        finally:
            temporary.unlink(missing_ok=True)

        return {"receipt_path": str(receipt_path), **receipt}
    finally:
        if owned_store is not None:
            owned_store.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", required=True, help="Workflowy Anchor Point handle [ap:X] for capture")
    parser.add_argument("--key", default=None, help="optional idempotency key (runon:<caller>:<K>)")
    parser.add_argument("--no-notify", action="store_true", help="local operator escape: capture without Mail notice")
    return parser


def main(
    argv: list[str] | None = None,
    *,
    stdin: Any = None,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    root: Path | None = None,
    capture_fn: Callable[[str, str, str], Any] = capture,
) -> int:
    args = build_parser().parse_args(argv)
    stream = sys.stdin if stdin is None else stdin
    try:
        payload = json.load(stream)
    except (json.JSONDecodeError, ValueError) as exc:
        print(f"REFUSED: invalid_json: {exc}", file=sys.stderr)
        return 2
    try:
        result = asyncio.run(
            publish_alert(
                payload,
                args.parent,
                root,
                key=args.key,
                no_notify=args.no_notify,
                store=store,
                env=env,
                capture_fn=capture_fn,
            )
        )
    except (AlertRefused, IdentityRefused, StateRefused, vocab.MailError, RuntimeError, OSError, ValueError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                key_name: result.get(key_name)
                for key_name in (
                    "alert_id",
                    "repair_status",
                    "anchor",
                    "message_id",
                    "receipt_path",
                    "deduplicated",
                    "skipped",
                    "skip_reason",
                    "stage",
                )
                if key_name in result
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
