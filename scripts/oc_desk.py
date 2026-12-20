"""Dan's Desk CLI: fresh run sessions via U2-P5, committed v4 rulings, custody relays, and Room reads.

Commands accept (args, cfg) and return exit codes. External boundaries (Workflowy reads/captures,
U2-P5 dispatch/host/catalog, foreground L5 ingest, memory index, conversation feed, env, clock)
are keyword-injectable for offline tmp_path tests. Zero legacy Docket/Seats/sweep/proxy tables,
zero catalog-table probes, zero detached spawns, zero timeouts.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Callable
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import anchor_ids
from memory import config, desk_records as records, formats, ids as memory_ids, store as mem_store
from engine.desk import Desk, DeskError, DeskMigrationBlocked
from engine.desk.fillers import _exhaust_relays_for_message, _parse_msg_id
from engine.desk.store import VALID_DELIVERS, VALID_GRILL_MODES
from engine.msg.store import Mail
from engine.msg.vocab import InvalidEnvelope, InvalidRecipient, parse_recipient
from engine.room import Room
from engine import identity
from engine.state import StateRefused
from engine.store import StaleBuildError, StoreError

REPO = Path(__file__).resolve().parent.parent
DESK_PERMISSION = "[ap:9CZAZP]"
PROXY_AGENT_DOC = "agents/memory/proxy.md"
DESK_M1_MAX_BYTES = 176_000
DESK_ITEM_PREVIEW_BYTES = 2_000
DESK_SOURCE_PREVIEW_BYTES = 1_500
DESK_MIN_ITEMS_RESERVE_BYTES = 24_000

FEED_HEAD = (
    "# Context for your judgment\n"
    "Text only: Dan's words and the Manager's replies, no tool calls; other messages show only who sent "
    "them. Read it for what is in flight and how Dan wants things handled today, his mood included. It is "
    "context, not evidence: a quotation you cite still comes through `oc.sh mem` (search or verify). More: "
    "`oc.sh desk conversation --chars 200000 --sessions 3`, or `--program \"[ap:X]\"`."
)


def emit(value: Any, args: Any) -> None:
    if getattr(args, "json", False) or isinstance(value, (dict, list)):
        print(json.dumps(value, ensure_ascii=False))
    else:
        print(value)


def _emit_refusal(
    code: str,
    message: str,
    args: Any,
    *,
    details: Mapping[str, Any] | None = None,
) -> int:
    if getattr(args, "json", False):
        err_obj: dict[str, Any] = {"code": code, "message": message}
        if details:
            err_obj["details"] = dict(details)
        print(json.dumps({"ok": False, "error": err_obj}, ensure_ascii=False))
    else:
        print(f"REFUSED: {code}: {message}", file=sys.stderr)
        if code == "ask_sender_closed" and details:
            parts: list[str] = []
            if details.get("sender"):
                parts.append(f"sender={details['sender']}")
            if details.get("sender_program"):
                parts.append(f"program={details['sender_program']}")
            if details.get("sender_seat"):
                parts.append(f"seat={details['sender_seat']}")
            if parts:
                print(f"  context: {' · '.join(parts)}", file=sys.stderr)
            print(
                "  choices: --deliver to-program (live program seat) | "
                "--deliver to-manager (role:primary) | "
                "--deliver recorded (resolved/moot, omit --answer-found)",
                file=sys.stderr,
            )
    return 1


def git(nexus: str | Path, *args: str, check: bool = True, binary: bool = False, input_bytes: bytes | None = None):
    result = subprocess.run(
        ["git", "-C", str(nexus), "-c", "core.quotepath=false", *args],
        input=input_bytes,
        capture_output=True,
        text=not binary,
    )
    if check and result.returncode:
        stderr = result.stderr.decode("utf-8", "replace") if binary else result.stderr
        raise RuntimeError(stderr.strip() or "nexus-data Git read failed")
    return result.stdout


def run_dir(cfg: Mapping[str, Any], run: str) -> Path:
    return Path(cfg["state_dir"]) / "desk/runs" / run


def _parse_tokens(values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for raw in values or ():
        if raw is None:
            continue
        for part in str(raw).split(","):
            text = part.strip()
            if text:
                out.append(text)
    return out


@contextlib.contextmanager
def _open_desk(
    cfg: Mapping[str, Any],
    *,
    read_only: bool = False,
    desk: Desk | None = None,
    engine_store: Any = None,
):
    """Open Desk over engine.sqlite3 (writable or read-only); caller-supplied instances stay open."""
    if desk is not None:
        yield desk
        return
    if engine_store is not None:
        yield Desk(engine_store, ensure_schema=not read_only)
        return
    path = cfg.get("engine_store_path")
    d = Desk.reader(path) if read_only else Desk.open(path)
    try:
        yield d
    finally:
        d.close()


def _room_ok(res: Mapping[str, Any]) -> dict[str, Any]:
    if not res.get("ok"):
        raise StateRefused(str(res.get("code") or "room_error"), str(res.get("message") or "Room read failed"))
    return dict(res)


def _exhaust_room_pages(fn: Callable[..., dict[str, Any]], *args: Any, limit: int = 200, **kwargs: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        res = _room_ok(fn(*args, limit=limit, cursor=cursor, **kwargs))
        items.extend(res.get("items") or [])
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    return items


def _resolve_seat_spec(
    seat_cfg: Mapping[str, Any] | str | None,
    *,
    engine_override: str | None = None,
    default_engine: str = "opencode",
) -> dict[str, Any]:
    """Resolve U2-P5 dispatch kwargs from config/memory.json seat settings without reading engine from an id prefix."""
    import oc_backend

    if isinstance(seat_cfg, str):
        agent = seat_cfg.strip() or None
        model = None
        effort = None
        target = None
    elif isinstance(seat_cfg, Mapping):
        agent = seat_cfg.get("agent")
        model = seat_cfg.get("model")
        effort = seat_cfg.get("effort")
        target = seat_cfg.get("context_target")
    else:
        agent = model = effort = target = None

    eff_engine = engine_override
    if eff_engine is None:
        spec = model or agent
        if spec:
            eff_engine = oc_backend.backend_for(spec, announce=False)
        else:
            eff_engine = default_engine
    return {
        "engine": eff_engine,
        "requested_model": model,
        "variant": effort,
        "agent": agent,
        "target": float(target) if target is not None else None,
    }


def _selection_matches_ruling(ruling: Mapping[str, Any], selection: Sequence[str]) -> bool:
    if not selection:
        return False
    outcome = ruling.get("outcome")
    if outcome in selection:
        return True
    if "show_dan" in selection and bool(ruling.get("show_dan")):
        return True
    return False


def conversation_feed(cfg: Mapping[str, Any], programs: Sequence[str]) -> str:
    """The Desk's default run input (manager_turns.desk_feed); never raises."""
    from memory import manager_turns

    return manager_turns.desk_feed(list(programs), cfg=cfg)


def _parse_json_envelope(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _read_text_file_or_stdin(path: str, *, strip: bool = True, allow_empty: bool = False) -> str:
    if path == "-":
        raw = sys.stdin.read()
    else:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"--file {path}: not found")
        raw = p.read_text(encoding="utf-8-sig")
    if not allow_empty and not raw.strip():
        raise ValueError(f"--file {path}: empty")
    return raw.strip() if strip else raw


def desk_page_text(
    cfg: Mapping[str, Any],
    *,
    read_desk_page: Callable[[str], str] | None = None,
) -> str:
    """Read the Desk page's note verbatim; refuse loudly (`desk_page_unreadable`) on any failure or empty body."""
    handle = (cfg.get("workflowy") or {}).get("desk_page")
    if not isinstance(handle, str) or not handle.strip():
        raise DeskError("workflowy.desk_page is not configured", code="desk_page_unreadable")
    handle = handle.strip()

    if read_desk_page is not None:
        try:
            text = read_desk_page(handle)
        except DeskError:
            raise
        except Exception as err:  # noqa: BLE001 — translated to explicit desk_page_unreadable refusal
            raise DeskError(f"Desk page {handle} could not be read: {err}", code="desk_page_unreadable") from None
    else:
        import oc_common

        async def _work() -> Any:
            async with oc_common.WorkflowyHTTP() as wf:
                return await wf.call("node", "read", {"node_handle": handle, "max_lines": 0})

        try:
            text = asyncio.run(_work())
        except Exception as err:  # noqa: BLE001 — translated to explicit desk_page_unreadable refusal
            raise DeskError(f"Desk page {handle} could not be read: {err}", code="desk_page_unreadable") from None

    if not isinstance(text, str):
        raise DeskError(f"Desk page {handle} read returned non-text response", code="desk_page_unreadable")
    envelope = _parse_json_envelope(text)
    if isinstance(envelope, Mapping) and (envelope.get("error") or envelope.get("success") is False):
        raise DeskError(
            f"Desk page {handle} read failed: {envelope.get('error') or envelope}",
            code="desk_page_unreadable",
        )
    body = text.partition("\n")[2].strip() if text.lstrip().startswith("[name:") else text.strip()
    if not body:
        raise DeskError(f"Desk page {handle} note is empty", code="desk_page_unreadable")
    return body


def _utf8_head_preview(text: str, max_bytes: int) -> str:
    """Return the longest valid UTF-8 prefix of text within max_bytes (zero fake prose appended)."""
    if max_bytes <= 0 or not text:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _fit_serialized_preview(
    render_with_preview: Callable[[str], str],
    text: str,
    max_raw_bytes: int,
    budget_left: int,
) -> tuple[str, str, int]:
    """Select the longest UTF-8-safe prefix whose actual serialized UTF-8 item-block delta fits budget_left."""
    base_block = render_with_preview("")
    base_bytes = len(base_block.encode("utf-8"))
    if budget_left <= 0 or max_raw_bytes <= 0 or not text:
        return "", base_block, 0
    raw_len = len(text.encode("utf-8"))
    hi = min(raw_len, max_raw_bytes, budget_left)
    lo = 0
    best: tuple[str, str, int] = ("", base_block, 0)
    while lo <= hi:
        mid = (lo + hi) // 2
        preview = _utf8_head_preview(text, mid)
        cand_block = render_with_preview(preview)
        delta = len(cand_block.encode("utf-8")) - base_bytes
        if delta <= budget_left:
            best = (preview, cand_block, delta)
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _omitted_feed_line(feed_bytes: int, items: Sequence[Mapping[str, Any]]) -> str:
    """Canonical non-silent feed retrieval pointer (separate --program alternative matching cmd_conversation)."""
    line = (
        f"Manager conversation feed omitted from M1 ({feed_bytes:,} UTF-8 bytes exceeded remaining M1 budget). "
        "Read directly: oc.sh desk conversation --chars 60000 --sessions 2"
    )
    batch_programs: list[str] = []
    for item in items:
        prog = item.get("program")
        if isinstance(prog, str) and prog.strip() and prog not in batch_programs:
            batch_programs.append(prog)
    if batch_programs:
        flags = " ".join(f'--program "{prog}"' for prog in batch_programs)
        line += f"; for program-specific turns: oc.sh desk conversation {flags}"
    return line


def _prepare_item_spec(item: Mapping[str, Any], modes: Mapping[str, Any]) -> dict[str, Any]:
    root_id = item["root_message_id"]
    src_id = item["source_message_id"]
    prior_rel = item.get("prior_released_run_id")
    root_msg = item.get("root_message") or {}
    prog = item.get("program")
    mode = records.mode_for(modes, prog)

    raw_root_body = root_msg.get("body")
    has_nonempty_root = isinstance(raw_root_body, str) and raw_root_body != ""
    root_body_bytes = len(raw_root_body.encode("utf-8")) if isinstance(raw_root_body, str) else 0
    root_body_chars = len(raw_root_body) if isinstance(raw_root_body, str) else 0

    src_msg = item.get("source_message")
    has_nonempty_source = (
        src_id != root_id
        and isinstance(src_msg, Mapping)
        and isinstance(src_msg.get("body"), str)
        and src_msg["body"] != ""
    )
    raw_src_body = src_msg["body"] if has_nonempty_source else None
    src_body_bytes = len(raw_src_body.encode("utf-8")) if has_nonempty_source and isinstance(raw_src_body, str) else 0

    return {
        "root_id": root_id,
        "src_id": src_id,
        "prior_rel": prior_rel,
        "root_msg": root_msg,
        "prog": prog,
        "mode": mode,
        "raw_root_body": raw_root_body,
        "has_nonempty_root": has_nonempty_root,
        "root_body_bytes": root_body_bytes,
        "root_body_chars": root_body_chars,
        "raw_src_body": raw_src_body,
        "has_nonempty_source": has_nonempty_source,
        "src_body_bytes": src_body_bytes,
    }


def _render_desk_item(
    spec: Mapping[str, Any],
    *,
    root_inline: bool,
    root_preview: str,
    src_inline: bool,
    src_preview: str,
) -> str:
    root_id = spec["root_id"]
    src_id = spec["src_id"]
    prior_rel = spec["prior_rel"]
    root_msg = spec["root_msg"]
    prog = spec["prog"]
    mode = spec["mode"]
    has_nonempty_root = spec["has_nonempty_root"]
    root_body_bytes = spec["root_body_bytes"]
    root_body_chars = spec["root_body_chars"]
    has_nonempty_source = spec["has_nonempty_source"]
    src_body_bytes = spec["src_body_bytes"]

    lines = [
        f"## M-{root_id} · source M-{src_id} · {root_msg.get('kind') or 'unknown'} · sender {root_msg.get('sender') or 'not known'}"
    ]
    if prior_rel:
        lines.append(
            f"Prior released run: {prior_rel} — this item was released from an earlier uncompleted run; "
            "consult Room.session before repeating any close-before-ruling act."
        )
    lines.append(f"Program: {prog or 'none'}")
    lines.append(f"Bar: {','.join(map(str, mode['bar']))} · Grill Me: {mode['grill']}")
    lines.append("Pass this bar explicitly as --bar in every decision search.")

    if has_nonempty_root and not root_inline:
        lines.append(
            f"Root body M-{root_id} is NOT inlined in full ({root_body_bytes:,} UTF-8 bytes / "
            f"{root_body_chars:,} chars; preview only). Read the complete original before ruling: "
            f"oc.sh room mail M-{root_id} --body"
        )
    if has_nonempty_source and not src_inline:
        lines.append(
            f"Source relay body M-{src_id} is NOT inlined in full ({src_body_bytes:,} UTF-8 bytes; "
            f"preview only). Read the complete original before ruling: "
            f"oc.sh room mail M-{src_id} --body"
        )

    payload: dict[str, Any] = {
        "root_message_id": root_id,
        "source_message_id": src_id,
        "prior_released_run_id": prior_rel,
        "kind": root_msg.get("kind"),
        "sender": root_msg.get("sender"),
        "to": root_msg.get("to"),
    }
    if not has_nonempty_root or root_inline:
        payload["body"] = spec["raw_root_body"]
        payload["body_complete"] = True
        payload["body_bytes"] = root_body_bytes
        payload["body_chars"] = root_body_chars
    else:
        preview_bytes = len(root_preview.encode("utf-8"))
        payload["body"] = None
        payload["body_complete"] = False
        payload["body_bytes"] = root_body_bytes
        payload["body_chars"] = root_body_chars
        payload["body_preview"] = root_preview
        payload["body_omitted_bytes"] = root_body_bytes - preview_bytes
        payload["retrieve_body"] = f"oc.sh room mail M-{root_id} --body"

    if has_nonempty_source:
        if src_inline:
            payload["source_body"] = spec["raw_src_body"]
            payload["source_body_complete"] = True
            payload["source_body_bytes"] = src_body_bytes
        else:
            src_preview_bytes = len(src_preview.encode("utf-8"))
            payload["source_body"] = None
            payload["source_body_complete"] = False
            payload["source_body_bytes"] = src_body_bytes
            payload["source_body_preview"] = src_preview
            payload["source_body_omitted_bytes"] = src_body_bytes - src_preview_bytes
            payload["retrieve_source_body"] = f"oc.sh room mail M-{src_id} --body"

    payload["created_at"] = root_msg.get("created_at")
    lines.append(json.dumps(payload, ensure_ascii=False))
    return "\n".join(lines)


def _m1_prefix_lines(
    run_id: str,
    desk_label: str,
    desk_session: str,
    items: Sequence[Mapping[str, Any]],
    cfg: Mapping[str, Any],
    *,
    desk_page: str,
    path: Path | None = None,
) -> list[str]:
    page_handle = (cfg.get("workflowy") or {}).get("desk_page")
    nexus_data = cfg.get("nexus_data")
    horizon = Path(nexus_data) / "memory/horizon.md" if nexus_data else None
    horizon_line = (
        f"Horizon: {horizon}"
        if (horizon is not None and horizon.exists())
        else "Horizon is not present yet; omit it."
    )
    lines = [
        f"You are the Desk (session {desk_session}), working one batch.",
        f"Run: {run_id} · label: {desk_label}" + (f" · folder: {path}" if path is not None else ""),
        f"Your own id for helper --parent-seat: {desk_session}",
        f"Working pages for helper sockets: {(cfg.get('workflowy') or {}).get('working_parent')}",
        f"Permission page: {(cfg.get('workflowy') or {}).get('permission_page')}",
        f"Desk page: {page_handle} · Dan's standing instructions; read it before you decide anything",
        f"Desk doctrine: {REPO / 'agents/memory/desk.md'}",
        "Open cards first: oc.sh desk cards --open --json",
        f"Rule: oc.sh desk rule --run {run_id} --root M-<id> --deliver answer|to-program|to-manager|recorded --file drafts/1.yaml",
        f"Grill Me: oc.sh desk ask-proxy --run {run_id} --round-file rounds/round-1.yaml",
        f"Finish: oc.sh desk finish --run {run_id}",
        "",
        f"## THE DESK PAGE {page_handle}, verbatim: Dan's standing instructions. Read all of it before you decide anything.",
        "",
        desk_page,
        "",
        "## End of the Desk page",
        "",
        horizon_line,
    ]
    if items:
        batch_ids = ", ".join(f"M-{item['root_message_id']}" for item in items)
        lines += ["", f"Batch items ({len(items)}): {batch_ids}"]
    return lines


def _join_m1(prefix_lines: Sequence[str], item_blocks: Sequence[str], feed_text: str | None) -> str:
    parts = ["\n".join(prefix_lines)]
    if item_blocks:
        parts.append("\n\n".join(item_blocks))
    if feed_text is not None:
        parts.append(f"{FEED_HEAD}\n\n{feed_text}")
    return "\n\n".join(parts)


def _select_desk_feed(
    run_id: str,
    desk_label: str,
    desk_session: str,
    items: Sequence[Mapping[str, Any]],
    cfg: Mapping[str, Any],
    modes: Mapping[str, Any],
    programs: Sequence[str],
    *,
    desk_page: str,
    path: Path | None = None,
    conversation: Callable[[Mapping[str, Any], Sequence[str]], str] | None = None,
    max_bytes: int = DESK_M1_MAX_BYTES,
) -> str:
    """Shared feed-sizing pass for live _compose_m1 and --dry-run (exact UTF-8 enforcement stays in first_message)."""
    if conversation is not None:
        return conversation(cfg, programs)

    default_feed = conversation_feed(cfg, programs)
    if not default_feed:
        return default_feed

    specs = [_prepare_item_spec(item, modes) for item in items]
    prefix_lines = _m1_prefix_lines(run_id, desk_label, desk_session, items, cfg, desk_page=desk_page, path=path)
    minimal_blocks = [
        _render_desk_item(
            spec,
            root_inline=not spec["has_nonempty_root"],
            root_preview="",
            src_inline=False,
            src_preview="",
        )
        for spec in specs
    ]
    minimal_without_feed_bytes = len(_join_m1(prefix_lines, minimal_blocks, None).encode("utf-8"))
    if minimal_without_feed_bytes > max_bytes:
        # Mandatory frame already exceeds max_bytes; let first_message Step 2 refuse cleanly without a second feed query.
        return default_feed

    sum_item_body_bytes = sum(spec["root_body_bytes"] + spec["src_body_bytes"] for spec in specs)
    item_floor = min(sum_item_body_bytes, DESK_MIN_ITEMS_RESERVE_BYTES)
    feed_section_utf8 = (
        len(_join_m1(prefix_lines, minimal_blocks, default_feed).encode("utf-8")) - minimal_without_feed_bytes
    )
    if minimal_without_feed_bytes + item_floor + feed_section_utf8 <= max_bytes:
        return default_feed

    from memory import manager_turns

    avail_chars = max(
        0,
        max_bytes - minimal_without_feed_bytes - item_floor - len(FEED_HEAD.encode("utf-8")) - 2048,
    )
    cfg_settings = manager_turns.settings(cfg)
    base_recent = max(0, int(cfg_settings.get("recent_chars", 60_000)))
    base_programs = max(0, int(cfg_settings.get("programs_chars", 48_000)))
    base_per_program = max(0, int(cfg_settings.get("program_chars", 12_000)))
    if not programs or base_programs <= 0:
        target_recent = avail_chars
        target_programs = 0
        target_per_program = 0
    else:
        total_weight = max(1, base_recent + base_programs)
        target_recent = (avail_chars * base_recent + total_weight - 1) // total_weight
        target_programs = max(0, avail_chars - target_recent)
        target_per_program = min(base_per_program, target_programs)

    return manager_turns.desk_feed(
        list(programs),
        cfg=cfg,
        recent_chars=target_recent,
        programs_chars=target_programs,
        program_chars=target_per_program,
    )


# @beacon[
#   id=opc-memory@desk_first_message,
#   slice_labels=opc-memory,opc-desk-delivery,
#   kind=ast,
#   comment=Composes every Desk v4 run's M1 within DESK_M1_MAX_BYTES (176,000 UTF-8 B, grounded in Neon's 192,000-byte converter cap) in order Header -> verbatim Desk Page -> Horizon -> Batch Items -> Feed: reserves complete minimal serialized frame for every root AND distinct non-empty source_message (omission metadata, warnings, oc.sh room mail retrieval pointers, actual JSON escaping) before admitting feed and smallest-first exact-UTF-8-delta root/source bodies and binary-searched previews, emits explicit non-silent feed pointer fallback (separate --program command), and fails closed m1_budget_exceeded on mandatory-frame overflow.,
# ]
def first_message(
    run_id: str,
    desk_label: str,
    desk_session: str,
    items: Sequence[Mapping[str, Any]],
    cfg: Mapping[str, Any],
    modes: Mapping[str, Any],
    *,
    desk_page: str,
    feed: str | None = None,
    path: Path | None = None,
    max_bytes: int = DESK_M1_MAX_BYTES,
) -> str:
    """Compose one bounded Desk v4 M1 prompt within max_bytes actual UTF-8 bytes."""
    page_handle = (cfg.get("workflowy") or {}).get("desk_page")
    specs = [_prepare_item_spec(item, modes) for item in items]
    prefix_lines = _m1_prefix_lines(run_id, desk_label, desk_session, items, cfg, desk_page=desk_page, path=path)

    # Step 1: render & measure the COMPLETE mandatory minimal serialized frame (root + distinct source omission skeletons).
    root_inline_state = [not spec["has_nonempty_root"] for spec in specs]
    src_inline_state = [False for _ in specs]
    root_previews = ["" for _ in specs]
    current_blocks = [
        _render_desk_item(
            spec,
            root_inline=root_inline_state[i],
            root_preview="",
            src_inline=False,
            src_preview="",
        )
        for i, spec in enumerate(specs)
    ]

    omitted_feed_text = _omitted_feed_line(len(feed.encode("utf-8")), items) if feed else None
    minimal_m1 = _join_m1(prefix_lines, current_blocks, omitted_feed_text)
    base_bytes = len(minimal_m1.encode("utf-8"))

    # Step 2: fail-closed mandatory-frame check (never silently cut desk_page, Horizon, items, or retrieval skeletons).
    if base_bytes > max_bytes:
        raise DeskError(
            f"Desk M1 mandatory frame ({base_bytes} bytes) exceeds {max_bytes}-byte transport budget; "
            f"split --from-messages into smaller batches or shorten Desk page {page_handle}",
            code="m1_budget_exceeded",
        )

    # Step 3: exact UTF-8 feed admission (verbatim if it fits, else explicit canonical pointer; never mid-string slice).
    if feed:
        with_feed_bytes = len(_join_m1(prefix_lines, current_blocks, feed).encode("utf-8"))
        if with_feed_bytes <= max_bytes:
            chosen_feed: str | None = feed
            remaining = max_bytes - with_feed_bytes
        else:
            chosen_feed = omitted_feed_text
            remaining = max_bytes - base_bytes
    else:
        chosen_feed = None
        remaining = max_bytes - base_bytes

    # Step 4a: smallest-first (water-filling) root-body inlining by exact serialized UTF-8 delta.
    root_candidates: list[tuple[int, int, str]] = []
    for i, spec in enumerate(specs):
        if not spec["has_nonempty_root"]:
            continue
        cand_block = _render_desk_item(
            spec,
            root_inline=True,
            root_preview="",
            src_inline=False,
            src_preview="",
        )
        delta_root = len(cand_block.encode("utf-8")) - len(current_blocks[i].encode("utf-8"))
        root_candidates.append((delta_root, i, cand_block))
    root_candidates.sort(key=lambda entry: (entry[0], entry[1]))

    non_empty_root_count = len(root_candidates)
    if non_empty_root_count > 0:
        if remaining >= non_empty_root_count * (DESK_ITEM_PREVIEW_BYTES + 64):
            p_reserve = DESK_ITEM_PREVIEW_BYTES
        else:
            p_reserve = max(0, (remaining // non_empty_root_count) - 64)
        remaining_omitted = non_empty_root_count
        for delta_root, i, cand_block in root_candidates:
            other_omitted = remaining_omitted - 1
            if delta_root <= 0 or (delta_root + other_omitted * (p_reserve + 64) <= remaining):
                root_inline_state[i] = True
                current_blocks[i] = cand_block
                remaining -= delta_root
                remaining_omitted -= 1

    # Step 4b: smallest-first distinct source_body inlining (raw <= DESK_SOURCE_PREVIEW_BYTES) against actual root state.
    src_candidates: list[tuple[int, int, str]] = []
    for i, spec in enumerate(specs):
        if not spec["has_nonempty_source"] or spec["src_body_bytes"] > DESK_SOURCE_PREVIEW_BYTES:
            continue
        cand_block = _render_desk_item(
            spec,
            root_inline=root_inline_state[i],
            root_preview="",
            src_inline=True,
            src_preview="",
        )
        delta_src = len(cand_block.encode("utf-8")) - len(current_blocks[i].encode("utf-8"))
        src_candidates.append((delta_src, i, cand_block))
    src_candidates.sort(key=lambda entry: (entry[0], entry[1]))

    for delta_src, i, cand_block in src_candidates:
        if delta_src <= remaining:
            src_inline_state[i] = True
            current_blocks[i] = cand_block
            remaining -= delta_src

    # Step 4c: bounded exact-serialized UTF-8 preview fill (omitted root previews first, then omitted source previews).
    omitted_roots = [i for i, spec in enumerate(specs) if spec["has_nonempty_root"] and not root_inline_state[i]]
    for pos, i in enumerate(omitted_roots):
        slots_left = len(omitted_roots) - pos
        share = remaining // slots_left
        spec = specs[i]
        preview, new_block, delta = _fit_serialized_preview(
            lambda p, sp=spec, si=src_inline_state[i]: _render_desk_item(
                sp,
                root_inline=False,
                root_preview=p,
                src_inline=si,
                src_preview="",
            ),
            str(spec["raw_root_body"]),
            DESK_ITEM_PREVIEW_BYTES,
            share,
        )
        root_previews[i] = preview
        current_blocks[i] = new_block
        remaining -= delta

    omitted_sources = [i for i, spec in enumerate(specs) if spec["has_nonempty_source"] and not src_inline_state[i]]
    for pos, i in enumerate(omitted_sources):
        slots_left = len(omitted_sources) - pos
        share = remaining // slots_left
        spec = specs[i]
        _, new_block, delta = _fit_serialized_preview(
            lambda p, sp=spec, ri=root_inline_state[i], rp=root_previews[i]: _render_desk_item(
                sp,
                root_inline=ri,
                root_preview=rp,
                src_inline=False,
                src_preview=p,
            ),
            str(spec["raw_src_body"]),
            DESK_SOURCE_PREVIEW_BYTES,
            share,
        )
        current_blocks[i] = new_block
        remaining -= delta

    # Step 4d: hard invariant assert (guaranteed by construction from exact serialized UTF-8 deltas).
    rendered = _join_m1(prefix_lines, current_blocks, chosen_feed)
    rendered_bytes = len(rendered.encode("utf-8"))
    assert rendered_bytes <= max_bytes, f"Desk M1 serialized bytes ({rendered_bytes}) exceeded max_bytes ({max_bytes})"
    return rendered


def _program_from_message(msg: Mapping[str, Any] | None) -> str | None:
    if not isinstance(msg, Mapping):
        return None
    for field in ("to", "sender"):
        val = msg.get(field)
        if isinstance(val, str) and val.startswith("program:"):
            return val[len("program:") :]
    return None


def _preview_batch_items(room: Room, store: Any, from_messages: Sequence[int]) -> list[dict[str, Any]]:
    """Read-only Room preview of expanded unclaimed items for `--dry-run`."""
    with store.read_snapshot() as snap:
        expanded: list[tuple[int, int]] = []
        seen: dict[int, int] = {}
        for mid in from_messages:
            m_row = _room_ok(room.message(mid, tx=snap))["data"]
            if m_row["to"] != "role:desk" or m_row["state"] != "passed":
                raise StateRefused(
                    "invalid_batch_item",
                    f"message M-{mid} has to={m_row['to']!r}, state={m_row['state']!r}; expected to='role:desk', state='passed'",
                )
            carry_of = m_row.get("carry_of")
            r_row = _room_ok(room.message(int(carry_of), tx=snap))["data"] if carry_of is not None else m_row
            if r_row["kind"] == "ring":
                raise StateRefused(
                    "ring_not_batch_item",
                    f"message M-{mid} (root M-{r_row['id']}) is ring-rooted and cannot enter a Desk batch",
                )
            src_id = int(r_row["id"])
            relays = _exhaust_relays_for_message(room, src_id, tx=snap)
            pairs = [(int(rel["root_message_id"]), src_id) for rel in relays] if relays else [(src_id, src_id)]
            for root_id, s_id in pairs:
                if root_id in seen:
                    if seen[root_id] != s_id:
                        raise StateRefused("duplicate_root", f"root M-{root_id} expanded from multiple sources")
                    continue
                seen[root_id] = s_id
                expanded.append((root_id, s_id))

        out: list[dict[str, Any]] = []
        for root_id, src_id in expanded:
            status = _room_ok(room.desk_item_status(root_id, src_id, tx=snap))["data"]
            if status["done"]:
                continue
            if status["open_run_id"] is not None:
                raise StateRefused("item_claimed", f"root M-{root_id} is already open in Desk run {status['open_run_id']}")
            root_msg = _room_ok(room.message(root_id, tx=snap))["data"]
            source_msg = _room_ok(room.message(src_id, tx=snap))["data"] if src_id != root_id else None
            out.append({
                "root_message_id": root_id,
                "source_message_id": src_id,
                "prior_released_run_id": status["prior_released_run_id"],
                "root_message": root_msg,
                "source_message": source_msg,
                "program": _program_from_message(root_msg),
            })
        return out


# @beacon[
#   id=opc-memory@desk_run,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Starts one Desk v4 batch run from explicit --from-messages M-ids: reads workflowy.desk_page verbatim first (refusing desk_page_unreadable with zero writes/spawns), uses fail-closed _room_ok Room.message reads for both root_message and distinct source_message (src_id != root_id), shares _select_desk_feed over manager_turns.desk_feed across --dry-run and live _compose_m1, and delegates Pre-Tx1 validation + U2-P5 X8 dispatch to Desk.start_run.,
# ]
def cmd_run(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    caller: str | None = None,
    read_desk_page: Callable[[str], str] | None = None,
    conversation: Callable[[Mapping[str, Any], Sequence[str]], str] | None = None,
    engine: str | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Read Desk page verbatim (refusing desk_page_unreadable), compose bounded M1 over fail-closed Room reads, and start one Desk v4 run via Desk.start_run."""
    try:
        desk_page = desk_page_text(cfg, read_desk_page=read_desk_page)
    except DeskError as err:
        return _emit_refusal(err.code, err.message, args)

    raw_ids = _parse_tokens(getattr(args, "from_messages", None))
    if not raw_ids:
        return _emit_refusal("invalid_argument", "--from-messages requires at least one message id", args)
    try:
        msg_ids = [_parse_msg_id(token) for token in raw_ids]
    except StateRefused as err:
        return _emit_refusal(err.code, err.message, args)

    try:
        with _open_desk(cfg, read_only=bool(getattr(args, "dry_run", False)), desk=desk, engine_store=engine_store) as d:
            room = Room.over(d.store)
            modes = d.get_modes()

            if getattr(args, "dry_run", False):
                preview_items = _preview_batch_items(room, d.store, msg_ids)
                programs = list(dict.fromkeys(it["program"] for it in preview_items if it.get("program")))
                feed = _select_desk_feed(
                    "DK-dry-run",
                    "Desk-dry-run",
                    "dry-run-session",
                    preview_items,
                    cfg,
                    modes,
                    programs,
                    desk_page=desk_page,
                    path=None,
                    conversation=conversation,
                )
                text = first_message(
                    "DK-dry-run",
                    "Desk-dry-run",
                    "dry-run-session",
                    preview_items,
                    cfg,
                    modes,
                    desk_page=desk_page,
                    feed=feed,
                )
                if getattr(args, "json", False):
                    emit({"dry_run": True, "items": preview_items, "message": text}, args)
                else:
                    print(text)
                return 0

            seat_spec = _resolve_seat_spec((cfg.get("seats") or {}).get("desk"), engine_override=engine)

            def _compose_m1(
                *,
                run_id: str,
                desk_label: str,
                desk_session: str,
                items: Sequence[Mapping[str, Any]],
            ) -> str:
                enriched: list[dict[str, Any]] = []
                programs: list[str] = []
                for it in items:
                    root_id = int(it["root_message_id"])
                    src_id = int(it["source_message_id"])
                    root_msg = _room_ok(room.message(root_id))["data"]
                    source_msg = _room_ok(room.message(src_id))["data"] if src_id != root_id else None
                    prog = _program_from_message(root_msg)
                    if prog and prog not in programs:
                        programs.append(prog)
                    enriched.append({
                        **dict(it),
                        "root_message": root_msg,
                        "source_message": source_msg,
                        "program": prog,
                    })
                rdir = run_dir(cfg, run_id) if cfg.get("state_dir") else None
                feed = _select_desk_feed(
                    run_id,
                    desk_label,
                    desk_session,
                    enriched,
                    cfg,
                    modes,
                    programs,
                    desk_page=desk_page,
                    path=rdir,
                    conversation=conversation,
                )
                return first_message(
                    run_id,
                    desk_label,
                    desk_session,
                    enriched,
                    cfg,
                    modes,
                    desk_page=desk_page,
                    feed=feed,
                    path=rdir,
                )

            result = d.start_run(
                caller,
                msg_ids,
                run_id=getattr(args, "run_id", None),
                mode_by_program=modes,
                engine=seat_spec["engine"],
                socket=(cfg.get("workflowy") or {}).get("desk_page"),
                requested_model=seat_spec["requested_model"],
                variant=seat_spec["variant"],
                agent=seat_spec["agent"],
                target=seat_spec["target"],
                compose_m1_fn=_compose_m1,
                host=host,
                catalog=catalog,
                env=env,
                now=now,
            )
    except (StateRefused, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "desk_error"), getattr(err, "message", str(err)), args)

    if getattr(args, "json", False):
        emit(result, args)
    else:
        if result["status"] == "all_items_already_done":
            print(f"all_items_already_done · skipped {len(result['skipped_done'])}")
        else:
            print(
                f"{result['run_id']} · {result['desk_label']} · session {result['desk_session']} · "
                f"M-{result['m1_message_id']} · {len(result['items'])} item(s)"
            )
    return 0


def _run_foreground_l5_ingest(
    cfg: Mapping[str, Any],
    *,
    ingest: Callable[[Mapping[str, Any]], Any] | None = None,
) -> tuple[bool, Any]:
    """Run level-5 memory ingest synchronously in the foreground (zero detached spawn, zero swallow)."""
    if ingest is not None:
        try:
            out = ingest(cfg)
        except Exception as err:  # noqa: BLE001 — foreground failure must exit non-zero naming ingest_failed
            return False, str(err)
        if isinstance(out, Mapping) and (out.get("ok") is False or out.get("returncode", 0) not in (0, None)):
            return False, out.get("error") or out.get("stderr") or str(out)
        return True, out

    cmd = ["bash", str(REPO / "scripts/oc.sh"), "mem", "ingest", "--levels", "5", "--no-embed"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(REPO))
    except OSError as err:
        return False, str(err)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        return False, detail
    return True, {"returncode": 0, "stdout": proc.stdout.strip()}


# @beacon[
#   id=opc-memory@desk_rule,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Commits one Desk v4 ruling atomically via Desk.commit_ruling with explicit --deliver (answer|to-program|to-manager|recorded), --root (or draft root_message_id), --answer-found, and --revises (failing closed with desk_modes_unreadable when default mode is absent; surfacing ask_sender_closed details plainly, sender_closed on closed-sender recorded exits, and read-only recipient_disposition on to-program), then runs foreground oc.sh mem ingest --levels 5 --no-embed exiting non-zero naming ingest_failed and ruling_id on ingest failure while the committed ruling stands.,
# ]
def cmd_rule(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    caller: str | None = None,
    ingest: Callable[[Mapping[str, Any]], Any] | None = None,
    db: Any = None,
    attention: Callable[..., int | None] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Commit one Desk v4 ruling via Desk.commit_ruling and run foreground L5 ingest on new commits."""
    deliver = getattr(args, "deliver", None)
    if deliver not in VALID_DELIVERS:
        return _emit_refusal(
            "invalid_argument",
            f"--deliver is required and must be one of {sorted(VALID_DELIVERS)}, got {deliver!r}",
            args,
        )

    draft = formats._load(Path(args.file).read_text(encoding="utf-8"))
    if not isinstance(draft, dict):
        return _emit_refusal("invalid_argument", "draft must be a YAML mapping", args)

    raw_root = getattr(args, "root", None)
    if raw_root is None:
        raw_root = draft.get("root_message_id")
    if raw_root is None:
        return _emit_refusal("invalid_argument", "--root M-<id> or draft root_message_id is required", args)
    try:
        root_id = _parse_msg_id(raw_root)
    except StateRefused as err:
        return _emit_refusal(err.code, err.message, args)

    effective_draft = dict(draft)
    effective_draft.setdefault("item", f"M-{root_id}")
    reasons = records.validate_draft(effective_draft)
    if reasons:
        return _emit_refusal("invalid_draft", "; ".join(reasons), args)

    try:
        with _open_desk(cfg, read_only=bool(getattr(args, "dry_run", False)), desk=desk, engine_store=engine_store) as d:
            room = Room.over(d.store)
            run_row = _room_ok(room.desk_run(args.run))["data"]
            if run_row is None:
                return _emit_refusal("run_not_found", f"Desk run not found: {args.run}", args)
            root_msg = _room_ok(room.message(root_id))["data"]

            modes = d.get_modes()
            modes["fresh_days"] = cfg.get("fresh_days", 30)
            if now is not None:
                modes["now_ms"] = int(round(float(now) * 1000))

            prog = effective_draft.get("program") or effective_draft.get("program_ap") or _program_from_message(root_msg)
            if prog is not None:
                effective_draft["program"] = prog

            item_meta = {
                "ref": effective_draft["item"] if isinstance(effective_draft["item"], str) else f"M-{root_id}",
                "root_message_id": root_id,
                "program": prog,
                "sender": root_msg.get("sender"),
                "at": records.iso(float(root_msg["created_at"]) * 1000) if root_msg.get("created_at") is not None else None,
            }

            needs_index = any(
                isinstance(n, Mapping) and n.get("basis") == "quoted"
                for n in (effective_draft.get("notes") or ())
            )
            index = db
            opened_index = False
            if index is None and needs_index:
                index = mem_store.open_reader(cfg)
                opened_index = True
            try:
                evaluation = records.evaluate(effective_draft, index, modes)
            finally:
                if opened_index and index is not None:
                    index.close()
            if not evaluation.allowed:
                return _emit_refusal("evaluation_refused", "; ".join(evaluation.reasons), args)

            outcome = effective_draft["outcome"]
            day = datetime.fromtimestamp(time.time() if now is None else float(now), timezone.utc).strftime("%Y%m%d")
            placeholder_id = f"DR-{day}-NNN" if getattr(args, "dry_run", False) else None
            ruling_payload = records.build_ruling(
                effective_draft,
                evaluation,
                item_meta,
                ruling_id=placeholder_id,
                desk=run_row.get("desk_label"),
                run=run_row["run_id"],
                session=run_row.get("desk_session") or "",
                now=int(round(float(now) * 1000)) if now is not None else None,
                to=prog if deliver == "to-program" else ("role:primary" if deliver == "to-manager" else root_msg.get("sender")),
                label=f"{run_row.get('desk_label') or 'Desk'} rules, under {DESK_PERMISSION}",
            )
            ruling_payload.pop("level", None)
            if prog is not None:
                ruling_payload["program_ap"] = prog
            priority = (attention or records.desk_attention)(effective_draft, item_meta, evaluation)
            if priority is None:
                ruling_payload.pop("attention", None)
            else:
                ruling_payload["attention"] = priority

            def _compose(rid: str) -> str:
                body = records.compose_message({**ruling_payload, "id": rid})
                if deliver == "to-program" and root_msg.get("kind") == "ask":
                    body += f"\nRoot ask: M-{root_id} · answer with: oc.sh room answer M-{root_id} --file F"
                return body

            if getattr(args, "dry_run", False):
                emit(
                    {
                        "ruling": placeholder_id,
                        "root_message_id": root_id,
                        "outcome": outcome,
                        "deliver": deliver,
                        "bar_met": evaluation.bar_met,
                        "dry_run": True,
                        "message": None if deliver == "recorded" else _compose(placeholder_id),
                    },
                    args,
                )
                return 0

            ruling_dict, sent_msg, created_new = d.commit_ruling(
                run_row["run_id"],
                root_id,
                ruling_payload,
                deliver=deliver,
                answer_found=getattr(args, "answer_found", None),
                revises=getattr(args, "revises", None),
                grill=ruling_payload.get("grill"),
                message_builder=_compose,
                caller=caller,
                env=env,
                now=now,
            )
    except records.DeskModesUnreadable as err:
        return _emit_refusal("desk_modes_unreadable", str(err), args)
    except (StateRefused, DeskError) as err:
        return _emit_refusal(
            getattr(err, "code", "desk_error"),
            getattr(err, "message", str(err)),
            args,
            details=getattr(err, "details", None) or None,
        )

    l5_result: Any = None
    if created_new:
        ok, l5_result = _run_foreground_l5_ingest(cfg, ingest=ingest)
        if not ok:
            payload: dict[str, Any] = {
                "ok": False,
                "error": {
                    "code": "ingest_failed",
                    "message": f"ingest_failed for committed ruling {ruling_dict['id']}: {l5_result}",
                },
                "ruling": ruling_dict["id"],
                "outcome": ruling_dict["outcome"],
                "deliver": ruling_dict["deliver"],
                "committed": True,
                "message_id": sent_msg["id"] if sent_msg is not None else None,
            }
            if ruling_dict.get("sender_closed"):
                payload["sender_closed"] = True
            if ruling_dict.get("recipient_disposition") is not None:
                payload["recipient_disposition"] = ruling_dict["recipient_disposition"]
            if getattr(args, "json", False):
                emit(payload, args)
            else:
                print(
                    f"ERROR: ingest_failed for committed ruling {ruling_dict['id']}: {l5_result}",
                    file=sys.stderr,
                )
            return 1

    out_payload: dict[str, Any] = {
        "ruling": ruling_dict["id"],
        "root_message_id": root_id,
        "outcome": ruling_dict["outcome"],
        "deliver": ruling_dict["deliver"],
        "bar_met": ruling_dict.get("bar_met"),
        "message_id": sent_msg["id"] if sent_msg is not None else None,
        "created": created_new,
        "level5_ingest": l5_result,
    }
    if ruling_dict.get("sender_closed"):
        out_payload["sender_closed"] = True
    if ruling_dict.get("recipient_disposition") is not None:
        out_payload["recipient_disposition"] = ruling_dict["recipient_disposition"]
    emit(out_payload, args)
    return 0


def _compose_cards_notice_for_run(run_row: Mapping[str, Any], rulings: Sequence[Mapping[str, Any]]) -> tuple[str | None, int, int]:
    cards = [r for r in rulings if r["outcome"] == "to-dan" and r["state"] == "active"]
    shown = [
        r for r in rulings
        if r.get("show_dan") is True and r["outcome"] not in records.CARDS and r["state"] in ("active", "confirmed")
    ]
    without_dan = sum(1 for r in rulings if r["outcome"] in records.WITHOUT_DAN and r["state"] != "wiped")
    if not (cards or shown):
        return None, 0, 0
    run_view = {"run": run_row["run_id"], "desk": run_row.get("desk_label"), "batch": run_row["run_id"]}
    return records.card_notice(run_view, cards, without_dan, shown), len(cards), len(shown)


def _has_owed_explanations(rulings: Sequence[Mapping[str, Any]], cfg: Mapping[str, Any]) -> bool:
    reports_cfg = cfg.get("desk_reports") or {}
    if not reports_cfg.get("dock"):
        return False
    selection = reports_cfg.get("for") or []
    return any(r.get("report_ap") is None and _selection_matches_ruling(r, selection) for r in rulings)


def _invoke_foreground_explain(
    cfg: Mapping[str, Any],
    desk: Desk,
    *,
    explain_fn: Callable[..., Any] | None = None,
    capture_page: Callable[..., str] | None = None,
    dispatch_fn: Callable[..., dict[str, Any]] | None = None,
    engine: str | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    quiet: bool = False,
) -> int:
    if explain_fn is not None:
        res = explain_fn(cfg, desk=desk, env=env, now=now)
        return int(res) if isinstance(res, int) else 0
    ns = argparse.Namespace(
        rulings=[],
        write_report=True,
        start=False,
        owed=True,
        again=False,
        json=False,
    )
    if quiet:
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            return cmd_explain(
                ns,
                cfg,
                capture_page=capture_page,
                dispatch_fn=dispatch_fn,
                engine=engine,
                host=host,
                catalog=catalog,
                env=env,
                now=now,
                desk=desk,
            )
    return cmd_explain(
        ns,
        cfg,
        capture_page=capture_page,
        dispatch_fn=dispatch_fn,
        engine=engine,
        host=host,
        catalog=catalog,
        env=env,
        now=now,
        desk=desk,
    )


# @beacon[
#   id=opc-memory@desk_finish,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Finishes one Desk v4 run atomically via Desk.finish_run (escalate + desk_relays, unexited_items fence, done, desk-cards notice) and on fresh finish invokes foreground explain --write-report when owed rulings exist (zero retry re-enrollment, zero detached spawn, zero crunch pause gate).,
# ]
def cmd_finish(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    caller: str | None = None,
    explain_fn: Callable[..., Any] | None = None,
    capture_page: Callable[..., str] | None = None,
    dispatch_fn: Callable[..., dict[str, Any]] | None = None,
    engine: str | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Finish one Desk v4 run atomically, then run foreground explain --write-report on fresh finish when owed."""
    esc_tokens = _parse_tokens(getattr(args, "escalate", None))
    for_dan_tokens = _parse_tokens(getattr(args, "for_dan", None))

    try:
        with _open_desk(cfg, read_only=False, desk=desk, engine_store=engine_store) as d:
            room = Room.over(d.store)
            run_row = _room_ok(room.desk_run(args.run))["data"]
            if run_row is None:
                return _emit_refusal("run_not_found", f"Desk run not found: {args.run}", args)
            rulings = d.run_rulings(args.run)
            card_notice_text, card_count, shown_count = _compose_cards_notice_for_run(run_row, rulings)
            finished_run, esc_msg, card_msg, created = d.finish_run(
                args.run,
                escalate=esc_tokens,
                for_dan=for_dan_tokens,
                card_notice_text=card_notice_text,
                caller=caller,
                env=env,
                now=now,
            )
            explain_rc: int | None = None
            if created and _has_owed_explanations(rulings, cfg):
                explain_rc = _invoke_foreground_explain(
                    cfg,
                    d,
                    explain_fn=explain_fn,
                    capture_page=capture_page,
                    dispatch_fn=dispatch_fn,
                    engine=engine,
                    host=host,
                    catalog=catalog,
                    env=env,
                    now=now,
                    quiet=bool(getattr(args, "json", False)),
                )
    except (StateRefused, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "desk_error"), getattr(err, "message", str(err)), args)

    payload = {
        "run": finished_run,
        "escalate_message_id": esc_msg["id"] if esc_msg is not None else None,
        "card_notice_message_id": card_msg["id"] if card_msg is not None else None,
        "created": created,
        "cards": card_count,
        "shown": shown_count,
        "explain_rc": explain_rc,
    }
    if getattr(args, "json", False):
        emit(payload, args)
    else:
        parts = [f"{finished_run['run_id']} finished"]
        if card_count:
            parts.append(f"{card_count} card(s)")
        if shown_count:
            parts.append(f"{shown_count} for Dan")
        if esc_msg is not None:
            parts.append(f"escalated M-{esc_msg['id']}")
        if not created:
            parts.append("idempotent retry")
        print(" · ".join(parts))
    return 0


# @beacon[
#   id=opc-memory@desk_run_close,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Closes an open Desk v4 run as superseded via Desk.close_run (preserving ruled items and surviving desk-cards notice, releasing unexited items, requesting I-8 close of W, sending desk-run-timeout on timed_out) and invokes foreground explain --write-report when surviving rulings owe a report.,
# ]
def cmd_run_close(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    caller: str | None = None,
    explain_fn: Callable[..., Any] | None = None,
    capture_page: Callable[..., str] | None = None,
    dispatch_fn: Callable[..., dict[str, Any]] | None = None,
    engine: str | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Close an open Desk v4 run (`timed_out` or `superseded`) and start owed surviving explanations in foreground."""
    try:
        with _open_desk(cfg, read_only=False, desk=desk, engine_store=engine_store) as d:
            room = Room.over(d.store)
            run_row = _room_ok(room.desk_run(args.run_id))["data"]
            if run_row is None:
                return _emit_refusal("run_not_found", f"Desk run not found: {args.run_id}", args)
            rulings = d.run_rulings(args.run_id)
            card_notice_text, _, _ = _compose_cards_notice_for_run(run_row, rulings)
            res = d.close_run(
                args.run_id,
                reason=args.reason,
                card_notice_text=card_notice_text,
                caller=caller,
                env=env,
                now=now,
            )
            explain_rc: int | None = None
            if _has_owed_explanations(rulings, cfg):
                explain_rc = _invoke_foreground_explain(
                    cfg,
                    d,
                    explain_fn=explain_fn,
                    capture_page=capture_page,
                    dispatch_fn=dispatch_fn,
                    engine=engine,
                    host=host,
                    catalog=catalog,
                    env=env,
                    now=now,
                    quiet=bool(getattr(args, "json", False)),
                )
    except (StateRefused, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "desk_error"), getattr(err, "message", str(err)), args)

    payload = {
        "run": res["run"],
        "done_count": res["done_count"],
        "released_roots": res["released_roots"],
        "card_notice_message_id": res["card_notice"]["id"] if res["card_notice"] is not None else None,
        "timeout_notice_message_id": res["timeout_notice"]["id"] if res["timeout_notice"] is not None else None,
        "explain_rc": explain_rc,
    }
    if getattr(args, "json", False):
        emit(payload, args)
    else:
        print(
            f"{args.run_id} closed ({args.reason}) · {res['done_count']} done · "
            f"{len(res['released_roots'])} released"
        )
    return 0


# @beacon[
#   id=opc-memory@desk_relay,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Relays primary-owned items or --revises Desk revisions to role:desk atomically via Desk.relay_from_primary (desk_relays custody transfer + X14 scheduled wake).,
# ]
def cmd_relay(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Relay items from role:primary to role:desk via Desk.relay_from_primary."""
    items = _parse_tokens(getattr(args, "items", None))
    if not items:
        return _emit_refusal("invalid_argument", "--items requires at least one message id", args)
    body: str | None = None
    if getattr(args, "file", None):
        body = _read_text_file_or_stdin(args.file, strip=False, allow_empty=False)
    try:
        with _open_desk(cfg, read_only=False, desk=desk, engine_store=engine_store) as d:
            res = d.relay_from_primary(
                items,
                key=args.key,
                revises=getattr(args, "revises", None),
                body=body,
                caller=caller,
                env=env,
                now=now,
            )
    except (StateRefused, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "desk_error"), getattr(err, "message", str(err)), args)

    if getattr(args, "json", False):
        emit(res, args)
    else:
        print(
            f"relayed M-{res['relay_message_id']} · roots {', '.join(f'M-{r}' for r in res['roots'])} · "
            f"{'created' if res['created'] else 'idempotent'}"
        )
    return 0


def _capture_explain_page(
    dock: str,
    name: str,
    brief: str,
    *,
    capture_page: Callable[[str, str, str], str] | None = None,
) -> str:
    """Capture one explanation page under desk_reports.dock via NEXUS anchor.point.capture (zero extra metadata fields)."""
    if capture_page is not None:
        handle = capture_page(dock, name, brief)
        parsed = anchor_ids.parse_handle(handle)
        if parsed.kind != "ap":
            raise DeskError(f"explain capture returned non-AP handle {handle!r}", code="capture_unacknowledged")
        return parsed.canonical

    import oc_common

    async def _do() -> Any:
        async with oc_common.WorkflowyHTTP() as wf:
            return await wf.call(
                "anchor",
                "point.capture",
                {
                    "parent_handle": dock,
                    "name": name,
                    "content": brief,
                    "ap_id": "auto",
                },
            )

    reply = asyncio.run(_do())
    data = oc_common.note_json(reply) if isinstance(reply, str) else None
    if not isinstance(data, Mapping) or data.get("success") is not True:
        raise DeskError(
            f"point.capture under {dock} did not acknowledge success: {str(reply)[:200]}",
            code="capture_unacknowledged",
        )
    detail = data.get("detail")
    ap_id = detail.get("ap_id") if isinstance(detail, Mapping) else None
    if not isinstance(ap_id, str) or not ap_id.strip():
        raise DeskError(
            f"point.capture under {dock} returned no detail.ap_id",
            code="capture_unacknowledged",
        )
    parsed = anchor_ids.parse_handle(ap_id)
    if parsed.kind != "ap":
        raise DeskError(f"point.capture returned invalid ap_id {ap_id!r}", code="capture_unacknowledged")
    return parsed.canonical


def _explain_brief(rid: str, ruling: Mapping[str, Any]) -> tuple[str, str]:
    title = " ".join(str(ruling.get("title") or ruling.get("question") or "").split())
    name = f"Desk explanation · {rid}" + (f" · {title}" if title else "")
    if len(name) > 80:
        name = name[:79] + "…"
    reach = (
        "a card for Dan: it asks him to decide" if ruling.get("outcome") == "to-dan"
        else "a pass-up to the Manager" if ruling.get("outcome") == "to-manager"
        else "decided by the Desk and marked for Dan's eyes" if ruling.get("show_dan") is True
        else "asked for on demand"
    )
    prog = (ruling.get("item") or {}).get("program") or "none"
    brief = (
        f"Desk ruling {rid}\n"
        f"Title: {title}\n"
        f"Program: {prog}\n"
        f"How it reached Dan: {reach}\n"
        f"Read the full ruling with: oc.sh desk explain {rid} --json\n"
        "Write the explanation page clearly for someone who sees only the interface.\n"
    )
    return name, brief


# @beacon[
#   id=opc-memory@desk_explain,
#   slice_labels=opc-memory,opc-desk-rulings,opc-desk-delivery,
#   kind=ast,
#   comment=Read-only ruling lookup by default (Room.desk_history + render_ruling_record; zero caller gate, config check, writer start, or DB write; --again alone starts nothing); --write-report / --start / --owed opts in, enforcing background_seat_policy.check_launch (row='MGR_TOOL.desk_report', launcher='oc_desk.explain'), resolving bare-string/dict writer specs and composing mode='quick' (never desk.md/proxy.md) through oc_seat.prepare_launch_inputs before page capture or dispatch, exhausting Room.desk_explanations_active, capturing one page via NEXUS point.capture when report_ap IS NULL, recording report_ap via Desk.record_report_ap, and starting one role='desk-explain' worker via U2-P5 with row='MGR_TOOL.desk_report' (never writing pre_c7_report).,
# ]
def cmd_explain(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    capture_page: Callable[[str, str, str], str] | None = None,
    dispatch_fn: Callable[..., dict[str, Any]] | None = None,
    engine: str | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Print stored rulings read-only by default, or capture/start explanation workers with --write-report/--start/--owed."""
    ids = list(dict.fromkeys(rid.strip().upper() for rid in (getattr(args, "rulings", None) or ())))
    write_report = bool(getattr(args, "write_report", False))
    start_flag = bool(getattr(args, "start", False))
    owed_flag = bool(getattr(args, "owed", False))
    again_flag = bool(getattr(args, "again", False))
    write_mode = write_report or start_flag or owed_flag

    if not write_mode:
        if not ids:
            print("Name ruling ids (DR-YYYYMMDD-NNN) to read them; --write-report starts their reports.")
            return 0
        with _open_desk(cfg, read_only=True, desk=desk, engine_store=engine_store) as d:
            room = Room.over(d.store)
            found: list[dict[str, Any] | None] = []
            for rid in ids:
                res = _room_ok(room.desk_history(ruling_id=rid))
                items = res.get("items") or []
                found.append(items[0] if items else None)
        missing = [rid for rid, r in zip(ids, found) if r is None]
        rulings = [r for r in found if r is not None]
        if getattr(args, "json", False):
            payload: dict[str, Any] = {"schemaVersion": 1}
            if len(ids) == 1:
                payload.update(since="one", id=ids[0])
            payload.update(count=len(rulings), unreadable=[], rulings=rulings)
            emit(payload, args)
        else:
            blocks = [records.render_ruling_record(r) for r in rulings]
            blocks += [f"{rid} · no such ruling" for rid in missing]
            print("\n\n".join(blocks))
        return 1 if missing else 0

    if again_flag and not ids:
        raise ValueError("--again requires explicit ruling ids")
    if owed_flag and ids:
        raise ValueError("--owed cannot be combined with explicit ruling ids")

    reports_cfg = cfg.get("desk_reports") or {}
    dock = reports_cfg.get("dock")
    if not isinstance(dock, str) or not dock.strip():
        return _emit_refusal("explain_unconfigured", "desk_reports.dock is not configured", args)
    dock = dock.strip()
    selection = list(reports_cfg.get("for") or ())
    seat_spec = _resolve_seat_spec(reports_cfg.get("writer"), engine_override=engine)
    import background_seat_policy
    from background_seat_policy import BackgroundSeatError, Classification

    try:
        background_seat_policy.check_launch(
            backend=seat_spec["engine"],
            own=Classification(row="MGR_TOOL.desk_report", launcher="oc_desk.explain"),
        )
    except BackgroundSeatError as err:
        return _emit_refusal(err.code, str(err), args)

    import oc_backend
    import oc_seat

    try:
        launch_inputs = oc_seat.prepare_launch_inputs(
            seat_spec["engine"],
            mode="quick",
            agent=seat_spec["agent"],
            model=seat_spec["requested_model"],
            variant=seat_spec["variant"],
        )
    except oc_backend.SeatError as err:
        return _emit_refusal(err.code or "invalid_argument", str(err), args)
    ts = time.time() if now is None else float(now)

    results: list[dict[str, Any]] = []
    with _open_desk(cfg, read_only=False, desk=desk, engine_store=engine_store) as d:
        room = Room.over(d.store)
        targets: list[tuple[str, dict[str, Any] | None, str | None]] = []
        if ids:
            for rid in ids:
                if not memory_ids.is_valid(rid, expected_kind="DR"):
                    targets.append((rid, None, "not a ruling id (DR-YYYYMMDD-NNN)"))
                else:
                    r_data = _room_ok(room.desk_ruling(rid))["data"]
                    if r_data is None:
                        targets.append((rid, None, "no such ruling"))
                    else:
                        targets.append((rid, r_data, None))
        else:
            owed_rows = _exhaust_room_pages(room.desk_explanations_active, limit=200)
            for raw_row in owed_rows:
                if _selection_matches_ruling(raw_row, selection):
                    rid = raw_row["ruling_id"]
                    r_data = _room_ok(room.desk_ruling(rid))["data"]
                    if r_data is not None:
                        targets.append((rid, r_data, None))

        for rid, ruling, err_msg in targets:
            if err_msg is not None or ruling is None:
                results.append({
                    "id": rid,
                    "result": "not started",
                    "report_ap": None,
                    "session": None,
                    "message_id": None,
                    "reason": err_msg or "no such ruling",
                })
                continue
            try:
                report_ap = ruling.get("report_ap")
                page_name, brief = _explain_brief(rid, ruling)
                if report_ap is None:
                    report_ap = _capture_explain_page(dock, page_name, brief, capture_page=capture_page)
                    d.record_report_ap(rid, report_ap, now_ms=int(round(ts * 1000)))

                m1_key = f"desk-explain:{rid}:again:{int(round(ts))}" if again_flag else f"desk-explain:{rid}"
                worker_body = (
                    f"Write the Desk explanation page {report_ap} for ruling {rid}.\n"
                    f"Read the ruling with: oc.sh desk explain {rid} --json\n\n"
                    f"{brief}"
                )
                dispatch_kwargs = {
                    "store": d.store,
                    "room": room,
                    "engine": seat_spec["engine"],
                    "role": "desk-explain",
                    "program": None,
                    "socket": report_ap,
                    "body": worker_body,
                    "m1_key": m1_key,
                    "delivery": "steer",
                    "model": launch_inputs["model"],
                    "requested_model": launch_inputs["requested_model"],
                    "variant": launch_inputs["variant"],
                    "title": page_name,
                    "agent": launch_inputs["agent"],
                    "row": "MGR_TOOL.desk_report",
                    "target": seat_spec["target"],
                    "no_wait": True,
                    "env": env,
                    "catalog": catalog,
                    "host": host,
                    "cwd": launch_inputs["cwd"],
                    "system_prompt": launch_inputs["system_prompt"],
                    "now": ts,
                }
                disp = (dispatch_fn or oc_seat.dispatch_two_tx)(**dispatch_kwargs)
                results.append({
                    "id": rid,
                    "result": "already" if disp.get("deduped") else "started",
                    "report_ap": report_ap,
                    "session": disp.get("session"),
                    "message_id": disp.get("message_id"),
                    "reason": None,
                })
            except Exception as err:  # noqa: BLE001 — per-ruling failure reported explicitly and sets exit 1
                results.append({
                    "id": rid,
                    "result": "not started",
                    "report_ap": ruling.get("report_ap"),
                    "session": None,
                    "message_id": None,
                    "reason": str(err),
                })

    if getattr(args, "json", False):
        emit({"schemaVersion": 1, "results": results}, args)
    else:
        for row in results:
            tail = row["reason"] or f"{row['report_ap']} · writer {row['session']}"
            print(f"{row['id']} · {row['result']} · {tail}")
    return 1 if any(row["result"] == "not started" for row in results) else 0


# @beacon[
#   id=opc-memory@desk_wake,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Schedules one Desk wake timer through core Mail.send (kind='ring', wake='at:<epoch>') under the caller's attested session identity (I-3), writing zero shell files and zero systemd user units (U8-P11).,
# ]
def cmd_wake(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Send an I-10 timer (`wake = at:<epoch>`) through Mail.send as the caller's attested session."""
    dt = datetime.fromisoformat(args.at.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    epoch = int(round(dt.timestamp()))
    body = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    recipient = f"program:{args.target}" if args.target.startswith("[ap:") else parse_recipient(args.target)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    key = f"desk:wake:{recipient}:{epoch}:{digest}"
    try:
        with _open_desk(cfg, read_only=False, desk=desk, engine_store=engine_store) as d:
            mail = Mail(d.store)
            msg, created = mail.send(
                kind="ring",
                key=key,
                to=recipient,
                delivery="steer",
                wake=f"at:{epoch}",
                body=body,
                env=env,
                now=now,
            )
    except (StateRefused, InvalidEnvelope, InvalidRecipient, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "wake_failed"), getattr(err, "message", str(err)), args)

    payload = {
        "message_id": msg["id"],
        "key": msg["key"],
        "to": msg["to"],
        "wake": msg["wake"],
        "created": created,
    }
    if getattr(args, "json", False):
        emit(payload, args)
    else:
        print(f"wake M-{msg['id']} → {msg['to']} ({msg['wake']})")
    return 0


def cmd_status(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    desk_session: str | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Read Desk v4 open runs, item states, uncovered non-ring-rooted items, released roots, and active explanations via Room only."""
    try:
        with _open_desk(cfg, read_only=True, desk=desk, engine_store=engine_store) as d:
            room = Room.over(d.store)
            if getattr(args, "run", None):
                run_row = _room_ok(room.desk_run(args.run))["data"]
                if run_row is None:
                    return _emit_refusal("run_not_found", f"Desk run not found: {args.run}", args)
                items = _exhaust_room_pages(room.desk_run_items, args.run, limit=200)
                rulings = d.run_rulings(args.run)
                payload = {
                    "run": run_row,
                    "items": items,
                    "rulings": [
                        {
                            "ruling_id": r["id"],
                            "outcome": r["outcome"],
                            "state": r["state"],
                            "deliver": r.get("deliver"),
                            "report_ap": r.get("report_ap"),
                        }
                        for r in rulings
                    ],
                }
                if getattr(args, "json", False):
                    emit(payload, args)
                else:
                    print(
                        f"{run_row['run_id']} · state={run_row['state']} · session={run_row.get('desk_session')} · "
                        f"{len(items)} item(s) · {len(rulings)} ruling(s)"
                    )
                return 0

            open_runs = _exhaust_room_pages(room.desk_open_runs, limit=200)
            runs_view = []
            for run in open_runs:
                r_items = _exhaust_room_pages(room.desk_run_items, run["run_id"], limit=200)
                runs_view.append({**run, "items": r_items})

            reports_cfg = cfg.get("desk_reports") or {}
            selection = list(reports_cfg.get("for") or ())
            owed_all = _exhaust_room_pages(room.desk_explanations_active, limit=200)
            owed = [row for row in owed_all if _selection_matches_ruling(row, selection)]

            holder = desk_session
            if holder is None:
                seat_res = room.seat("role:desk")
                if seat_res.get("ok") and isinstance(seat_res.get("data"), Mapping):
                    holder = seat_res["data"].get("holder")

            uncovered_items: list[dict[str, Any]] = []
            cover_bound: int | None = None
            released_roots: list[dict[str, Any]] = []
            covered_seq = 0
            if holder:
                s_res = room.session(holder, live=False)
                if s_res.get("ok") and isinstance(s_res.get("data"), Mapping):
                    covered_seq = int(s_res["data"].get("covered_seq") or 0)
            released_limit = 200 if args.released_limit is None else args.released_limit
            released_cursor = args.released_cursor

            with d.store.read_snapshot() as snap:
                if holder:
                    cover_bound = d.dispatcher_cover_bound(holder, tx=snap)
                    passed_msgs = _exhaust_room_pages(
                        room.messages,
                        passed_to=holder,
                        state="passed",
                        after_seq=covered_seq,
                        limit=100,
                        tx=snap,
                    )
                    for m_row in passed_msgs:
                        if m_row.get("to") != "role:desk":
                            continue
                        carry_of = m_row.get("carry_of")
                        r_row = (
                            _room_ok(room.message(int(carry_of), tx=snap))["data"]
                            if carry_of is not None
                            else m_row
                        )
                        if r_row["kind"] == "ring":
                            continue
                        src_id = int(r_row["id"])
                        relays = _exhaust_relays_for_message(room, src_id, tx=snap)
                        pairs = (
                            [(int(rel["root_message_id"]), src_id) for rel in relays]
                            if relays
                            else [(src_id, src_id)]
                        )
                        for root_id, s_id in pairs:
                            item_status = _room_ok(room.desk_item_status(root_id, s_id, tx=snap))["data"]
                            if not item_status["done"] and not item_status["open_for_source"]:
                                uncovered_items.append({
                                    "message_id": int(m_row["id"]),
                                    "root_message_id": root_id,
                                    "source_message_id": s_id,
                                    "passed_seq": m_row.get("passed_seq"),
                                })

                rel_page = _room_ok(
                    room.desk_released_roots(limit=released_limit, cursor=released_cursor, tx=snap)
                )
                released_roots = rel_page["items"]
                released_has_more = bool(rel_page["has_more"])
                released_next_cursor = rel_page["next_cursor"]
    except (StateRefused, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "desk_error"), getattr(err, "message", str(err)), args)

    payload = {
        "desk_holder": holder,
        "cover_bound": cover_bound,
        "open_runs": runs_view,
        "uncovered_items": uncovered_items,
        "released_roots": released_roots,
        "released_has_more": released_has_more,
        "released_next_cursor": released_next_cursor,
        "explanations_owed": [
            {"ruling_id": r["ruling_id"], "outcome": r["outcome"], "written_at_ms": r["written_at_ms"]}
            for r in owed
        ],
    }
    if getattr(args, "json", False):
        emit(payload, args)
    else:
        print(
            f"Desk status · holder={holder or 'none'} · open_runs={len(runs_view)} · "
            f"uncovered={len(uncovered_items)} · released={len(released_roots)}"
            + ("+" if released_has_more else "")
            + f" · explanations_owed={len(owed)}"
        )
    return 0


# @beacon[
#   id=opc-memory@desk_cards,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Read-only Desk cards on Desk v4: --open lists active to-dan/to-manager cards; without --open lists all non-wiped cards; emits JSON or formatted card_text.,
# ]
def cmd_cards(args: Any, cfg: Mapping[str, Any], *, engine_store: Any = None, desk: Desk | None = None) -> int:
    with _open_desk(cfg, read_only=True, desk=desk, engine_store=engine_store) as d:
        cards = d.open_cards(include_all_cards=not getattr(args, "open", False))
    if getattr(args, "json", False):
        emit(cards, args)
    elif getattr(args, "open", False):
        print("\n\n".join(records.card_text(r) for r in cards) or "No open cards.")
    else:
        print("\n\n".join(records.card_text(r) for r in cards) or "No cards.")
    return 0


def since_cutoff(since: str, *, everything: bool = False) -> float | None:
    """--since as an epoch-millisecond cutoff: a duration such as 24h, 7d or 1w; with everything, 0 or all is None."""
    if everything and since in ("0", "all"):
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([hdw])", since)
    if not match:
        raise ValueError(
            "--since must be a duration such as 24h, 7d or 1w"
            + (", or 0 for everything" if everything else "")
        )
    return time.time() * 1000 - float(match[1]) * {"h": 3600, "d": 86400, "w": 604800}[match[2]] * 1000


def written_ms(ruling: Mapping[str, Any]) -> int | None:
    try:
        return records.millis(ruling["written"]["at"])
    except (KeyError, TypeError, ValueError):
        return None


# @beacon[
#   id=opc-memory@desk_settled,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Read-only Desk settled [--since] through bounded Room.desk_settled_since: rulings settled, going-ahead, or decided without Dan (excluding wiped) at or after the cutoff.,
# ]
def cmd_settled(args: Any, cfg: Mapping[str, Any], *, engine_store: Any = None, desk: Desk | None = None) -> int:
    cutoff = int(since_cutoff(args.since))
    with _open_desk(cfg, read_only=True, desk=desk, engine_store=engine_store) as d:
        room = Room.over(d.store)
        rulings = _exhaust_room_pages(room.desk_settled_since, cutoff, limit=200)
    if getattr(args, "json", False):
        emit(rulings, args)
    else:
        lines = []
        for r in rulings:
            words = "; ".join(
                f'{n.get("date_text")}: "{n["quote"]}"'
                for n in r["notes"]
                if n["basis"] == "quoted" and n["load_bearing"]
            ) or (
                "the Desk's own call, as the Manager: " + " ".join(str(r.get("ruling") or "").split())[:240]
                if r["outcome"] == "decided"
                else "no words of his cited"
            )
            lines.append(
                f"{r['id']} · {r['item'].get('program')} · {r['question']} · {r['outcome']} · {words}\n"
                f"overrule: oc.sh desk overrule {r['id']}"
            )
        print("\n".join(lines) or "No proxy rulings in this window.")
    return 0


# @beacon[
#   id=opc-memory@desk_history,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Read-only Desk history by window or exact DR id through bounded Room.desk_history, newest first; emits schemaVersion 1 JSON envelope (unreadable always empty, zero sidecar lead.json reads) or concise text lines.,
# ]
def cmd_history(args: Any, cfg: Mapping[str, Any], *, engine_store: Any = None, desk: Desk | None = None) -> int:
    ruling_id = getattr(args, "id", None)
    if ruling_id is not None:
        ruling_id = ruling_id.strip().upper()
    cutoff = None if ruling_id is not None else since_cutoff(args.since, everything=True)
    with _open_desk(cfg, read_only=True, desk=desk, engine_store=engine_store) as d:
        room = Room.over(d.store)
        if ruling_id is not None:
            rulings = _room_ok(room.desk_history(ruling_id=ruling_id)).get("items") or []
        else:
            rulings = _exhaust_room_pages(
                room.desk_history,
                since_ms=None if cutoff is None else int(cutoff),
                limit=200,
            )
    rulings.sort(key=lambda r: (written_ms(r) or 0, str(r.get("id") or "")), reverse=True)
    if getattr(args, "json", False):
        emit(
            {
                "schemaVersion": 1,
                "since": "one" if ruling_id is not None else args.since,
                **({"id": ruling_id} if ruling_id is not None else {}),
                "count": len(rulings),
                "rulings": rulings,
                "unreadable": [],
            },
            args,
        )
        return 0
    lines = []
    for r in rulings:
        item = r.get("item") or {}
        lines.append(
            f"{r.get('id')} · {r.get('outcome')} · {r.get('state')} · {item.get('program') or 'none'} · "
            f"{r.get('question') or r.get('title') or ''}"
        )
        if r.get("outcome") != "returned" and r.get("state") not in ("overruled", "wiped"):
            lines.append(f"  overrule: oc.sh desk overrule {r.get('id')}")
    print("\n".join(lines) or "No Desk rulings in this window.")
    return 0


# @beacon[
#   id=opc-memory@desk_conversation,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Read-only desk conversation, any caller: Dan's recent conversation with the Manager as text (no tool calls) within --chars across --sessions, optionally scoped to --program handles.,
# ]
def cmd_conversation(args: Any, cfg: Mapping[str, Any], *, select: Callable[..., dict[str, Any]] | None = None) -> int:
    from memory import manager_turns

    programs = args.program or []
    overrides: dict[str, Any] = {"per_turn": args.per_turn}
    if programs:
        overrides.update(
            program_chars=args.chars,
            program_sessions=args.sessions,
            programs_chars=None if args.chars is None else args.chars * len(programs),
        )
    else:
        overrides.update(recent_chars=args.chars, recent_sessions=args.sessions)
    selection = (select or manager_turns.select)(programs, include_recent=not programs, cfg=cfg, **overrides)
    if getattr(args, "json", False):
        emit(manager_turns.as_json(selection), args)
    else:
        print(manager_turns.render(selection))
    return 0


def parse_bar(text: str) -> list[int]:
    try:
        result = [int(n) for n in text.split(",")]
    except ValueError:
        raise ValueError("bar must name levels 1 through 6, comma separated") from None
    if not result or any(n not in range(1, 7) for n in result):
        raise ValueError("bar must name levels 1 through 6, comma separated")
    return result


# @beacon[
#   id=opc-memory@cmd_mode,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Shows or updates per-program Desk level bar and Grill Me mode in Desk v4: --show reads modes (handling default: None cleanly); when both --bar and --grill are supplied explicitly writes directly via Desk.set_mode (I-3) without pre-reading records.mode_for so an empty v4 desk_modes table can initialize default; partial updates merge via records.mode_for and fail closed with desk_modes_unreadable when default is absent.,
# ]
def cmd_mode(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now_ms: int | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    read_only = bool(args.show and not args.bar and not args.grill)
    try:
        with _open_desk(cfg, read_only=read_only, desk=desk, engine_store=engine_store) as d:
            if args.show:
                modes = d.get_modes()
                print(json.dumps(modes, ensure_ascii=False) if getattr(args, "json", False) else formats.write_modes(modes), end="\n")
                return 0
            if not args.program or not (args.bar or args.grill):
                raise ValueError("mode requires a program and --bar or --grill; use --show to read")
            if args.grill and args.grill not in VALID_GRILL_MODES:
                raise ValueError(f"grill must be one of {sorted(VALID_GRILL_MODES)}, got {args.grill!r}")
            if args.bar and args.grill:
                bar = parse_bar(args.bar)
                grill = args.grill
            else:
                selected = records.mode_for(d.get_modes(), None if args.program == "default" else args.program)
                bar = parse_bar(args.bar) if args.bar else selected["bar"]
                grill = args.grill or selected["grill"]
            res = d.set_mode(args.program, bar=bar, grill_mode=grill, caller=caller, env=env, now_ms=now_ms)
            emit(res, args)
            return 0
    except records.DeskModesUnreadable as err:
        return _emit_refusal("desk_modes_unreadable", str(err), args)
    except (StateRefused, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "desk_error"), getattr(err, "message", str(err)), args)


# @beacon[
#   id=opc-memory@desk_fate,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Explicit dispatch handler for desk close, confirm, overrule, and wipe on Desk v4: validates DR id and delegates I-3 attested fate transition to Desk.record_fate (close/confirm preserve ruling message force per [ap:CRWY2E]; overrule/wipe supersede ruling_message_id via core Mail).,
# ]
def cmd_fate(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    caller: str | None = None,
    actor_kind: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Record close, confirm, overrule, or wipe through Desk.record_fate under I-3 attestation."""
    if not memory_ids.is_valid(args.ruling, expected_kind="DR"):
        raise ValueError("ruling not found: " + args.ruling)
    try:
        with _open_desk(cfg, read_only=False, desk=desk, engine_store=engine_store) as d:
            updated = d.record_fate(
                args.ruling,
                args.command,
                note=getattr(args, "note", None),
                by_turn=getattr(args, "by_turn", None),
                caller=caller,
                actor_kind=actor_kind,
                env=env,
                now=now,
            )
    except (StateRefused, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "desk_error"), getattr(err, "message", str(err)), args)
    emit({"ruling": updated["id"], "state": updated["state"], "fate": updated["fate"]}, args)
    return 0


def validate_round(round_: Any) -> dict[str, Any]:
    if not isinstance(round_, dict):
        raise ValueError("a Grill Me round must be a YAML mapping")
    missing = [key for key in ("round", "bar", "program", "context", "questions") if key not in round_]
    if missing:
        raise ValueError("missing round fields: " + ", ".join(missing))
    if not isinstance(round_["questions"], list):
        raise ValueError("round questions must be a list")
    for question in round_["questions"]:
        if not isinstance(question, dict) or any(key not in question for key in ("n", "q", "recommended")):
            raise ValueError("each round question requires n, q and recommended")
    return round_


# @beacon[
#   id=opc-memory@desk_proxy_context,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Builds Grill Me stand-in opening context from horizon.md, last-24h L1 turns (index + live), and the program CARD.md selected by the root manifest's unit entry (card_path), with no git ls-files or path scan.,
# ]
def proxy_context(
    cfg: Mapping[str, Any],
    db: Any,
    round_: Mapping[str, Any],
    *,
    live_turns: Callable[..., list[dict[str, Any]]] | None = None,
    now_ms: int | None = None,
) -> str:
    """Horizon, recent chat words and a committed card, with explicit omissions."""
    now_ms = now_ms or int(time.time() * 1000)
    nexus_data = cfg.get("nexus_data")
    horizon = Path(nexus_data) / "memory/horizon.md" if nexus_data else None
    lines = [
        "# Orientation only, never evidence",
        horizon.read_text(encoding="utf-8") if (horizon is not None and horizon.exists()) else "Horizon is not present yet; omitted.",
        "# Dan's own turns from the last 24 hours (newest first)",
    ]
    cutoff = now_ms - 86400000
    words = [
        dict(row)
        for row in db.execute(
            mem_store.JOINED
            + " WHERE d.level=1 AND d.event_ts>=? AND c.class IN ('said','relayed') ORDER BY d.event_ts DESC, c.seq",
            (cutoff,),
        )
    ]
    from memory import l1_history

    live = (live_turns or l1_history.live_turns)(db, hours=24)
    for doc in live:
        if doc["event_ts"] >= cutoff:
            for pos, chunk in enumerate(doc["chunks"]):
                if chunk["class"] in ("said", "relayed"):
                    words.append({**doc, **chunk, "doc_key": doc["key"], "seq": chunk.get("seq", pos)})
    seen, recent, size = set(), [], 0
    for row in sorted(words, key=lambda r: (-r["event_ts"], r["seq"])):
        ref = row["doc_key"] + "¶" + str(row["seq"])
        if ref in seen:
            continue
        seen.add(ref)
        block = f"[L1·{row['class']}] {records.date_text(row['event_ts'], row.get('session'), ref)} · ref {ref}\n{row['text']}\n"
        if size + len(block) > 40000:
            remaining = 40000 - size
            if remaining > 0:
                recent.append(block[:remaining])
            break
        recent.append(block)
        size += len(block)
    lines += recent or ["No indexed or live words in this window."]
    if not (getattr(db, "live_info", {}) or {}).get("on", False) and live_turns is None:
        lines.append("Live read: " + str(getattr(db, "live_info", {}).get("reason") or "off"))
    program = round_.get("program")
    core = str(program or "").removeprefix("[ap:").removesuffix("]")
    card_path = None
    if core and nexus_data:
        import oc_export_manifest as export_manifest

        index = export_manifest.load_index_manifest(nexus_data)
        card_path = (index.get("units") or {}).get(core, {}).get("card_path")
    lines += [
        "# Program card",
        git(nexus_data, "show", "HEAD:" + card_path) if (card_path and nexus_data)
        else "Program CARD.md is not present at HEAD; omitted.",
    ]
    lines += [
        f"# Round {round_['round']}",
        "Use this round's explicit bar in searches (--bar " + ",".join(map(str, round_["bar"])) + ").",
        formats._dump(round_),
    ]
    return "\n\n".join(lines)


def proxy_answers(
    reply: str,
    round_: Mapping[str, Any],
    db: Any,
    *,
    fresh_days: int = 30,
    now_ms: int | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Parse proxy answers through memory.formats.parse_proxy_answers and verify quoted evidence against the bar."""
    data = formats.parse_proxy_answers(reply)
    answers = {str(a["n"]): a for a in data["answers"] if isinstance(a, dict) and "n" in a}
    view, verified = [], []
    for question in round_["questions"]:
        n = question["n"]
        answer = answers.get(str(n), {"n": n, "status": "none", "leads": []})
        evidence = None
        if answer.get("status") == "answered" and answer.get("ref") and answer.get("quote") and db is not None:
            evidence = records.resolve_quote(
                answer,
                db,
                round_["bar"],
                now_ms=now_ms or int(time.time() * 1000),
                fresh_days=fresh_days,
            )
        if evidence and not evidence.get("error") and evidence["at_bar"] and evidence["current"]:
            level = evidence["effective_level"]
            cls = "said" if level == 1 else evidence["class"]
            view += [
                f"{n} · AT THE BAR · L{level}·{cls} · {evidence['date_text']} · quote verified · {answer.get('answer', '')}",
                f'   "{answer["quote"]}"   ref {evidence["citation"]}',
            ]
            verified.append({**answer, "verified": True, "effective_level": level, "ref": evidence["citation"]})
        elif answer.get("status") == "answered":
            why = (evidence or {}).get("error") or (
                "the evidence is stale" if evidence and not evidence["current"]
                else "the quotation is below the bar" if evidence
                else "the quotation or ref is missing"
            )
            lead = (evidence or {}).get("lead")
            view.append(
                f"{n} · NOT AT THE BAR · {why}" + (f" (nearest lead: {lead})" if lead else "") + " · treat as unanswered"
            )
            verified.append({**answer, "verified": False, "why": why})
        else:
            leads = ", ".join(str(lead) for lead in answer.get("leads", [])) or "none"
            line = f"{n} · NO ANSWER AT THE BAR · leads: {leads}"
            if answer.get("needs_fact"):
                line += " · needs fact: " + answer["needs_fact"]
            view.append(line)
            verified.append({**answer, "verified": False})
    return "\n".join(view), verified


def _find_grill_rounds(room: Room, run_id: str) -> list[tuple[int, dict[str, Any]]]:
    """Enumerate committed Grill Me round asks via bounded keyed Room.message_by_key lookups."""
    found: list[tuple[int, dict[str, Any]]] = []
    n = 1
    while True:
        res = room.message_by_key(f"grill:{run_id}:{n}")
        if not res.get("ok"):
            if res.get("code") == "not_found":
                break
            raise StateRefused(str(res.get("code")), str(res.get("message")))
        found.append((n, res["data"]))
        n += 1
    return found


# @beacon[
#   id=opc-memory@desk_ask_proxy,
#   slice_labels=opc-memory,opc-desk-rulings,opc-desk-delivery,
#   kind=ast,
#   comment=Runs Grill Me rounds on U2-P5 (role='desk-grill', row='MGR_TOOL.desk') enforcing background_seat_policy.check_launch (row='MGR_TOOL.desk', launcher='oc_desk.grill', one-hop parent seat/row from Room.session), composing mode='desk-grill' (claude_desk_grill/agy_desk_grill carrying agents/memory/proxy.md, or None on OpenCode with published REPO/agents/memory/proxy.md M1 path) via oc_seat.prepare_launch_inputs before dispatch, correlated core Mail asks using its steering default (key='grill:<run_id>:<round>'), covered:<ask_id> rings, and bounded Room.answers_for collection (O26) with zero proxy tables and zero polling.,
# ]
def cmd_ask_proxy(
    args: Any,
    cfg: Mapping[str, Any],
    *,
    caller: str | None = None,
    dispatch_fn: Callable[..., dict[str, Any]] | None = None,
    engine: str | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    db: Any = None,
    live_turns: Callable[..., list[dict[str, Any]]] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    engine_store: Any = None,
    desk: Desk | None = None,
) -> int:
    """Start Grill Me stand-in via U2-P5, send round ask + covered ring, or collect answers via Room.answers_for."""
    ts = time.time() if now is None else float(now)
    try:
        with _open_desk(cfg, read_only=False, desk=desk, engine_store=engine_store) as d:
            room = Room.over(d.store)
            run_row = _room_ok(room.desk_run(args.run))["data"]
            if run_row is None:
                return _emit_refusal("run_not_found", f"Desk run not found: {args.run}", args)
            if run_row["state"] != "open":
                return _emit_refusal("run_not_open", f"Desk run {args.run} is {run_row['state']!r}, not 'open'", args)

            if caller is not None:
                caller_id = caller
            else:
                try:
                    caller_id = identity.session_identity(env)
                except identity.IdentityRefused as err:
                    return _emit_refusal(err.code, err.message, args)
            if run_row["desk_session"] != caller_id:
                return _emit_refusal(
                    "not_run_session",
                    f"caller {caller_id!r} is not desk_session {run_row['desk_session']!r} for run {args.run}",
                    args,
                )

            run_id = run_row["run_id"]
            if getattr(args, "collect", False):
                target_round = getattr(args, "round", None)
                if target_round is not None:
                    ask_res = room.message_by_key(f"grill:{run_id}:{int(target_round)}")
                    if not ask_res.get("ok"):
                        raise ValueError(f"no grill round {target_round} for run {run_id}")
                    round_num = int(target_round)
                    ask_msg = ask_res["data"]
                    max_round = max(round_num, len(_find_grill_rounds(room, run_id)))
                else:
                    rounds = _find_grill_rounds(room, run_id)
                    if not rounds:
                        raise ValueError(f"no grill round to collect for run {run_id}")
                    round_num, ask_msg = rounds[-1]
                    max_round = round_num

                proxy_session = ask_msg["to"]
                ans_items = _exhaust_room_pages(room.answers_for, int(ask_msg["id"]), limit=100)
                grill_meta = {"used": True, "proxy_session": proxy_session, "rounds": max_round}
                if not ans_items:
                    payload = {
                        "run_id": run_id,
                        "round": round_num,
                        "proxy_session": proxy_session,
                        "ask_message_id": int(ask_msg["id"]),
                        "answered": False,
                        "answer_messages": [],
                        "answers": [],
                        "grill": grill_meta,
                    }
                    if getattr(args, "json", False):
                        emit(payload, args)
                    else:
                        print(f"Grill Me round {round_num} (M-{ask_msg['id']}) has no recorded answer yet.")
                    return 2

                latest_ans = ans_items[-1]
                view = latest_ans.get("body") or ""
                verified: list[dict[str, Any]] = []
                rpath = run_dir(cfg, run_id) / "rounds" / f"round-{round_num}.yaml" if cfg.get("state_dir") else None
                round_doc = None
                if rpath is not None and rpath.is_file():
                    loaded = formats._load(rpath.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        round_doc = loaded
                if round_doc is not None:
                    index = db
                    opened_index = False
                    if index is None and cfg.get("index_path") and Path(cfg["index_path"]).expanduser().is_file():
                        index = mem_store.open_reader(cfg)
                        opened_index = True
                    try:
                        view, verified = proxy_answers(
                            latest_ans.get("body") or "",
                            round_doc,
                            index,
                            fresh_days=cfg.get("fresh_days", 30),
                            now_ms=int(round(ts * 1000)),
                        )
                    except ValueError:
                        verified = []
                    finally:
                        if opened_index and index is not None:
                            index.close()

                payload = {
                    "run_id": run_id,
                    "round": round_num,
                    "proxy_session": proxy_session,
                    "ask_message_id": int(ask_msg["id"]),
                    "answered": True,
                    "answer_messages": ans_items,
                    "answers": verified,
                    "view": view,
                    "grill": grill_meta,
                }
                if getattr(args, "json", False):
                    emit(payload, args)
                else:
                    print(view)
                return 0

            round_ = validate_round(formats._load(Path(args.round_file).read_text(encoding="utf-8")))
            round_num = int(round_["round"])
            if cfg.get("state_dir"):
                rdir = run_dir(cfg, run_id) / "rounds"
                rdir.mkdir(parents=True, exist_ok=True)
                (rdir / f"round-{round_num}.yaml").write_text(formats._dump(round_), encoding="utf-8")

            proxy_session = getattr(args, "proxy_session", None)
            if not proxy_session:
                r1 = room.message_by_key(f"grill:{run_id}:1")
                if r1.get("ok") and isinstance(r1.get("data"), Mapping):
                    proxy_session = r1["data"]["to"]
                else:
                    m1_grill = room.message_by_key(f"desk-grill:{run_id}")
                    if m1_grill.get("ok") and isinstance(m1_grill.get("data"), Mapping):
                        proxy_session = m1_grill["data"]["to"]

            if not proxy_session:
                import background_seat_policy
                from background_seat_policy import BackgroundSeatError, Classification
                import oc_seat

                seat_spec = _resolve_seat_spec((cfg.get("seats") or {}).get("proxy"), engine_override=engine)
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
                        backend=seat_spec["engine"],
                        own=Classification(row="MGR_TOOL.desk", launcher="oc_desk.grill"),
                        parent_seat=parent_seat,
                        parent_row=parent_row,
                    )
                except BackgroundSeatError as err:
                    raise StateRefused(err.code, str(err)) from None

                import oc_backend

                try:
                    launch_inputs = oc_seat.prepare_launch_inputs(
                        seat_spec["engine"],
                        mode="desk-grill",
                        agent=seat_spec["agent"],
                        model=seat_spec["requested_model"],
                        variant=seat_spec["variant"],
                    )
                except oc_backend.SeatError as err:
                    raise StateRefused(err.code or "invalid_argument", str(err)) from None

                m1_body = (
                    f"You are the Grill Me stand-in for Desk run {run_id} ({run_row.get('desk_label')}).\n"
                    f"Follow {REPO / PROXY_AGENT_DOC}. Answer each round ask with `oc.sh room answer M-<id> --file F` "
                    "and close cleanly when finished."
                )
                try:
                    disp = (dispatch_fn or oc_seat.dispatch_two_tx)(
                        store=d.store,
                        room=room,
                        engine=seat_spec["engine"],
                        role="desk-grill",
                        program=None,
                        socket=None,
                        body=m1_body,
                        m1_key=f"desk-grill:{run_id}",
                        delivery="steer",
                        parent=caller_id,
                        model=launch_inputs["model"],
                        requested_model=launch_inputs["requested_model"],
                        variant=launch_inputs["variant"],
                        title=f"Grill Me · {run_id}",
                        agent=launch_inputs["agent"],
                        row="MGR_TOOL.desk",
                        target=seat_spec["target"],
                        no_wait=True,
                        env=env,
                        catalog=catalog,
                        host=host,
                        cwd=launch_inputs["cwd"],
                        system_prompt=launch_inputs["system_prompt"],
                        now=ts,
                    )
                except oc_backend.SeatError as err:
                    raise StateRefused(err.code or "dispatch_failed", str(err)) from None
                proxy_session = disp["session"]

            round_body = formats._dump(round_)
            if round_num == 1:
                index = db
                opened_index = False
                if index is None and cfg.get("index_path") and Path(cfg["index_path"]).expanduser().is_file():
                    index = mem_store.open_reader(cfg)
                    opened_index = True
                try:
                    if index is not None:
                        round_body = proxy_context(
                            cfg,
                            index,
                            round_,
                            live_turns=live_turns,
                            now_ms=int(round(ts * 1000)),
                        )
                finally:
                    if opened_index and index is not None:
                        index.close()

            mail = Mail(d.store)
            ask_msg, _ = mail.send(
                kind="ask",
                key=f"grill:{run_id}:{round_num}",
                to=proxy_session,
                body=round_body,
                env=env,
                now=ts,
            )
            ring_msg, _ = mail.send(
                kind="ring",
                key=f"grill-ring:{run_id}:{round_num}",
                to=caller_id,
                delivery="steer",
                wake=f"covered:{ask_msg['id']}",
                body=f"Grill Me round {round_num} ask M-{ask_msg['id']} on {run_id}",
                env=env,
                now=ts,
            )
    except (StateRefused, InvalidEnvelope, InvalidRecipient, DeskError) as err:
        return _emit_refusal(getattr(err, "code", "desk_error"), getattr(err, "message", str(err)), args)

    payload = {
        "run_id": run_id,
        "round": round_num,
        "proxy_session": proxy_session,
        "ask_message_id": int(ask_msg["id"]),
        "ring_message_id": int(ring_msg["id"]),
        "grill": {"used": True, "proxy_session": proxy_session, "rounds": round_num},
    }
    if getattr(args, "json", False):
        emit(payload, args)
    else:
        print(
            f"Grill Me round {round_num} → {proxy_session} · ask M-{ask_msg['id']} · ring M-{ring_msg['id']}"
        )
    return 0


COMMANDS: dict[str, Callable[..., int]] = {
    "run": cmd_run,
    "rule": cmd_rule,
    "finish": cmd_finish,
    "run-close": cmd_run_close,
    "relay": cmd_relay,
    "explain": cmd_explain,
    "ask-proxy": cmd_ask_proxy,
    "wake": cmd_wake,
    "status": cmd_status,
    "cards": cmd_cards,
    "settled": cmd_settled,
    "history": cmd_history,
    "conversation": cmd_conversation,
    "mode": cmd_mode,
    "close": cmd_fate,
    "confirm": cmd_fate,
    "overrule": cmd_fate,
    "wipe": cmd_fate,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run")
    run.add_argument("--from-messages", nargs="+", required=True, help="passed role:desk message ids (M-<id>)")
    run.add_argument("--run-id", default=None)
    run.add_argument("--dry-run", action="store_true")

    rule = commands.add_parser("rule")
    rule.add_argument("--run", required=True)
    rule.add_argument("--root", default=None, help="root message id M-<id> (or root_message_id in draft YAML)")
    rule.add_argument("--file", required=True)
    rule.add_argument(
        "--deliver",
        choices=sorted(VALID_DELIVERS),
        required=True,
        help="explicit delivery route (answer refuses ask_sender_closed; recorded admits closed-sender ask with no active answer; to-program reports recipient_disposition)",
    )
    rule.add_argument(
        "--answer-found",
        default=None,
        help="active answer M-<id> for --deliver recorded on an ask (omit when no active answer exists and the ask sender is closed)",
    )
    rule.add_argument("--revises", default=None, help="prior DR-YYYYMMDD-NNN ruling id on the same root")
    rule.add_argument("--dry-run", action="store_true")

    finish = commands.add_parser("finish")
    finish.add_argument("--run", required=True)
    finish.add_argument("--escalate", nargs="*", action="extend", default=[], help="root M-<id> items to escalate")
    finish.add_argument("--for-dan", nargs="*", action="extend", default=[], help="declared ruling/card ids for Dan")

    run_close = commands.add_parser("run-close")
    run_close.add_argument("run_id")
    run_close.add_argument("--reason", choices=("timed_out", "superseded"), required=True)

    relay = commands.add_parser("relay")
    relay.add_argument("--items", nargs="+", required=True, help="message ids M-<id> (space or comma separated)")
    relay.add_argument("--revises", default=None, help="prior DR-YYYYMMDD-NNN ruling id for primary_revision")
    relay.add_argument("--file", default=None, help="relay body file (or - for stdin)")
    relay.add_argument("--key", required=True, help="idempotency key suffix for primary-relay:role:desk:<K>")

    explain = commands.add_parser("explain")
    explain.add_argument("rulings", nargs="*")
    explain.add_argument("--write-report", action="store_true", help="capture page if needed and start desk-explain worker")
    explain.add_argument("--start", action="store_true", help="alias of --write-report for named ruling ids")
    explain.add_argument("--owed", action="store_true", help="run the automatic backlog over Room.desk_explanations_active")
    explain.add_argument("--again", action="store_true", help="start another writer on named ruling ids (requires --write-report/--start)")

    proxy = commands.add_parser("ask-proxy")
    proxy.add_argument("--run", required=True)
    round_source = proxy.add_mutually_exclusive_group(required=True)
    round_source.add_argument("--round-file")
    round_source.add_argument("--collect", action="store_true")
    proxy.add_argument("--round", type=int, default=None, help="round number to collect (defaults to latest sent)")
    proxy.add_argument("--proxy-session", default=None, help="existing desk-grill session id")

    wake = commands.add_parser("wake")
    wake.add_argument("target")
    wake.add_argument("--at", required=True, help="ISO-8601 UTC instant the wake becomes due")
    wake.add_argument("--file", required=True, help="wake body: a UTF-8 file, or - for stdin")

    status = commands.add_parser("status")
    status.add_argument("--run", default=None)
    status.add_argument("--released-limit", type=int, default=200)
    status.add_argument("--released-cursor", default=None)

    cards = commands.add_parser("cards")
    cards.add_argument("--open", action="store_true")

    settled = commands.add_parser("settled")
    settled.add_argument("--since", default="24h")

    history = commands.add_parser("history")
    history_source = history.add_mutually_exclusive_group()
    history_source.add_argument("--since", default="24h", help="duration such as 1h, 24h or 7d; 0 for every ruling")
    history_source.add_argument("--id", help="read only this DR-YYYYMMDD-NNN ruling")

    talk = commands.add_parser("conversation", help="Dan's recent conversation with the Manager, text only")
    talk.add_argument("--program", action="append", help="only recent Manager turns naming this program (repeatable)")
    talk.add_argument("--chars", type=int, help="character budget")
    talk.add_argument("--sessions", type=int, help="number of newest Manager conversations to read")
    talk.add_argument("--per-turn", type=int, help="cap each turn at this many characters; 0 keeps turns whole")

    mode = commands.add_parser("mode")
    mode.add_argument("program", nargs="?")
    mode.add_argument("--show", action="store_true")
    mode.add_argument("--bar")
    mode.add_argument("--grill", choices=("off", "auto", "required"))

    def _note_from_file(path: str) -> str:
        try:
            return _read_text_file_or_stdin(path, strip=True, allow_empty=False)
        except (OSError, UnicodeError, ValueError) as error:
            parser.exit(2, f"{parser.prog}: error: --note-file {path!r}: {error}\n")

    for command in ("close", "confirm", "overrule", "wipe"):
        fate = commands.add_parser(command)
        fate.add_argument("ruling")
        fate.add_argument("--by-turn")
        note_group = fate.add_mutually_exclusive_group()
        note_group.add_argument("--note", default=None)
        note_group.add_argument("--note-file", dest="note", default=argparse.SUPPRESS, metavar="PATH", type=_note_from_file)

    for sub in commands.choices.values():
        sub.add_argument("--json", action="store_true")
    return parser


# @beacon[
#   id=opc-memory@desk_main,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Explicit command dispatch table for all 15 Desk v4 verb groups (retiring import-legacy and sweep, zero fallback catch-all), mapping StaleBuildError to exit 75, bad input to exit 2, and domain/store errors to exit 1.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = config.load()
        fn = COMMANDS[args.command]
        return fn(args, cfg)
    except StaleBuildError as error:
        print(json.dumps({"ok": False, "error": {"code": "stale_build", "message": str(error)}}))
        return 75
    except DeskMigrationBlocked as error:
        print("BLOCKED: " + str(error), file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, yaml.YAMLError, FileNotFoundError) as error:
        print("BAD INPUT: " + str(error), file=sys.stderr)
        return 2
    except (StateRefused, StoreError, Exception) as error:  # noqa: BLE001 — top-level CLI exit boundary
        print("FAILED: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
