"""F4 X14 extension filler: single writer for messages.{door, original_text, reply_segments_json, author_kind} (Design §3.14.4)."""
from __future__ import annotations

from collections.abc import Callable
import json
from typing import Any

from ..state import StateRefused
from .pairings import is_any_door, is_dan_door

_VALID_APP_AUTHOR_KINDS: frozenset[str] = frozenset({"dan_app", "app_notice", "author_not_recorded"})
_VALID_ALL_AUTHOR_KINDS: frozenset[str] = frozenset({"dan_app", "app_notice", "agent", "job", "author_not_recorded"})
_SYSTEM_JOB_SENDERS: frozenset[str] = frozenset({"engine", "claude-host"})


def _validate_reply_segments_json(raw: Any) -> str:
    if not isinstance(raw, str):
        raise StateRefused("invalid_argument", "reply_segments_json must be a JSON string or None")
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise StateRefused("invalid_argument", f"reply_segments_json must be valid JSON: {exc}") from None
    if not isinstance(parsed, list):
        raise StateRefused("invalid_argument", "reply_segments_json must decode to a JSON array")
    for idx, item in enumerate(parsed):
        if (
            not isinstance(item, dict)
            or set(item.keys()) != {"kind", "text"}
            or item.get("kind") not in ("quote", "dan")
            or not isinstance(item.get("text"), str)
        ):
            raise StateRefused(
                "invalid_argument",
                f"reply_segments_json[{idx}] must be {{\"kind\": \"quote\"|\"dan\", \"text\": <str>}}",
            )
    return raw


# @beacon[
#   id=engine.app.fillers@x14_record_door_and_provenance,
#   slice_labels=opc-data-map,opc-engine,opc-pane,
#   kind=ast,
#   comment=F4 X14 sole writer (phase='record' only; phase='wake' no-op): nulls all four F4 columns on kind='carry', enforces declared App door validation (invalid_door) and exclusive Dan-door provenance (dan_app, original_text, validated reply_segments_json), derives app_notice/job/agent/author_not_recorded strictly from attested (sender, kind, door), and refuses spoofed provenance with invalid_argument.,
# ]
def x14_record_door_and_provenance(
    tx: Any,
    *,
    phase: str,
    sender: str | None,
    to: str,
    kind: str,
    key: str,
    wake: str | None,
    door: str | None = None,
    message_id: int | None = None,
    now: float | None = None,
    original_text: str | None = None,
    reply_segments_json: str | None = None,
    author_kind: str | None = None,
) -> None:
    """Record `messages.{door, original_text, reply_segments_json, author_kind}` on `X14(phase='record')`."""
    del to, key, wake, now
    if phase != "record":
        return None
    if message_id is None or isinstance(message_id, bool) or not isinstance(message_id, int):
        raise StateRefused("invalid_argument", f"X14 record requires integer message_id, got {message_id!r}")

    eff_door: str | None
    eff_orig: str | None
    eff_segs: str | None
    eff_author_kind: str | None

    if kind == "carry":
        eff_door = None
        eff_orig = None
        eff_segs = None
        eff_author_kind = None
    elif isinstance(sender, str) and sender.startswith("app:"):
        if not is_any_door(door):
            raise StateRefused(
                "invalid_door",
                f"app sender {sender!r} requires a declared door ('cloudflare_access:*', 'paired:*', or 'loopback'), got {door!r}",
            )
        if author_kind is not None and (not isinstance(author_kind, str) or author_kind not in _VALID_APP_AUTHOR_KINDS):
            raise StateRefused(
                "invalid_argument",
                f"invalid author_kind for app sender {sender!r}: {author_kind!r}",
            )
        if kind == "notice" or author_kind == "app_notice":
            if kind == "notice" and author_kind == "dan_app":
                raise StateRefused("invalid_argument", "kind='notice' cannot carry author_kind='dan_app'")
            if original_text is not None or reply_segments_json is not None:
                raise StateRefused(
                    "invalid_argument",
                    "app_notice messages cannot carry original_text or reply_segments_json",
                )
            eff_author_kind = "app_notice"
            eff_orig = None
            eff_segs = None
        elif is_dan_door(door):
            if author_kind is not None and author_kind != "dan_app":
                raise StateRefused(
                    "invalid_argument",
                    f"Dan-door non-notice app send requires author_kind='dan_app' or None, got {author_kind!r}",
                )
            if original_text is not None and not isinstance(original_text, str):
                raise StateRefused("invalid_argument", "original_text must be a string or None")
            eff_segs = _validate_reply_segments_json(reply_segments_json) if reply_segments_json is not None else None
            eff_author_kind = "dan_app"
            eff_orig = original_text
        else:
            if author_kind == "dan_app" or original_text is not None or reply_segments_json is not None:
                raise StateRefused(
                    "invalid_argument",
                    "loopback app sends cannot carry author_kind='dan_app', original_text, or reply_segments_json",
                )
            eff_author_kind = "author_not_recorded"
            eff_orig = None
            eff_segs = None
        eff_door = door
    else:
        if (
            original_text is not None
            or reply_segments_json is not None
            or author_kind in ("dan_app", "app_notice")
        ):
            raise StateRefused(
                "invalid_argument",
                "original_text, reply_segments_json, and app author_kind are accepted exclusively from attested app senders",
            )
        if author_kind is not None and (not isinstance(author_kind, str) or author_kind not in _VALID_ALL_AUTHOR_KINDS):
            raise StateRefused("invalid_argument", f"invalid author_kind: {author_kind!r}")
        if sender is None:
            eff_author_kind = "author_not_recorded"
        elif sender.startswith("job:") or sender in _SYSTEM_JOB_SENDERS:
            eff_author_kind = "job"
        else:
            eff_author_kind = "agent"
        if author_kind is not None and author_kind != eff_author_kind:
            raise StateRefused(
                "invalid_argument",
                f"sender {sender!r} requires author_kind={eff_author_kind!r} or None, got {author_kind!r}",
            )
        eff_door = None
        eff_orig = None
        eff_segs = None

    tx.execute(
        """UPDATE messages
           SET door = ?, original_text = ?, reply_segments_json = ?, author_kind = ?
           WHERE id = ?""",
        (eff_door, eff_orig, eff_segs, eff_author_kind, message_id),
    )
    return None


def build_f4_fillers(ctx: Any) -> dict[str, Callable[..., Any]]:
    """Build F4's X14 filler mapping for config/field_ownership.toml."""
    del ctx
    return {"X14": x14_record_door_and_provenance}
