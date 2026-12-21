#!/usr/bin/env python3
"""Recorded native Claude token usage by role (default: last 72 hours), strictly from Room.

Run: bash scripts/oc.sh claude_usage [--hours 72] [--json]
Reproduce a window with --since/--until ISO timestamps (timezone required).

Reads Claude sessions strictly from Room (`Room.running_sessions(engine='claude')` and
`Room.sessions_overlapping(since, until)` / `Room.sessions_born(since, until)`), opening
each session's recorded `transcript_path` through `claude_records` plus that one session's
own sibling subagent transcripts (`<transcript without .jsonl>/subagents/agent-*.jsonl`
and `.meta.json`, naming unreadable metadata `label not known`).
Login comes strictly from `Room.session(S).login` (`not recorded` when null).
Model family comes strictly from `allocator_providers.model_entry`.
Zero directory scans, zero legacy host database reads, zero meta-rule imports,
zero auth derivation, and zero swallows.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sys
from typing import Any, Iterable, Mapping

from allocator_providers import model_entry
import claude_records

UTC = timezone.utc
FIELDS: tuple[str, ...] = (
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "input_tokens",
    "output_tokens",
)
CATEGORIES: tuple[str, ...] = (
    "Manager sessions",
    "Manager native subagents",
    "Conductors",
    "Workers / seats / helpers",
    "Unattributed",
)


def timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo is not None else None
    except ValueError:
        return None


def short_title(value: Any) -> str:
    return " ".join(str(value or "").split())[:120]


def empty_totals() -> dict[str, int]:
    return {"sessions": 0, "round_trips": 0, **dict.fromkeys(FIELDS, 0), "total_tokens": 0}


def is_claude_model(model: Any) -> bool:
    """Exact catalog lookup via `allocator_providers.model_entry` (no substring/prefix matching)."""
    if not isinstance(model, str) or not model.strip():
        return False
    clean = model.strip()
    entry = model_entry(clean)
    if entry is None and "/" not in clean:
        entry = model_entry(f"anthropic/{clean}")
    return isinstance(entry, dict) and entry.get("family") == "claude"


def classify(session: Mapping[str, Any], agent_id: str | None, agent_type: str | None) -> str:
    role = str(session.get("role") or "").lower()
    if agent_id:
        if role == "manager" and isinstance(agent_type, str) and agent_type.startswith("manager-quick"):
            return CATEGORIES[1]
        if role == "manager":
            return CATEGORIES[1]
        return CATEGORIES[4]
    if role == "manager":
        return CATEGORIES[0]
    if role == "conductor":
        return CATEGORIES[2]
    if role in ("worker", "helper", "base", "seat", "quick_worker", "manager_fork"):
        return CATEGORIES[3]
    return CATEGORIES[4]


def _collect_room_claude_sessions(room: Any, since: datetime, until: datetime) -> list[dict[str, Any]]:
    """Read engine-selected Claude overlap or retained birth-window members strictly from Room."""
    by_id: dict[str, dict[str, Any]] = {}

    ans_open = room.running_sessions(engine="claude", live=False)
    if not isinstance(ans_open, dict) or ans_open.get("ok") is False or ans_open.get("error"):
        raise RuntimeError(f"Room.running_sessions(engine='claude') failed: {(ans_open or {}).get('error')}")
    for row in ans_open.get("items") or ():
        if isinstance(row, Mapping) and row.get("id"):
            by_id[str(row["id"])] = dict(row)

    since_ts, until_ts = since.timestamp(), until.timestamp()
    if hasattr(room, "sessions_overlapping"):
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            page = room.sessions_overlapping(since_ts, until_ts, engine="claude", limit=200, cursor=cursor)
            if not isinstance(page, dict) or page.get("ok") is False or page.get("error"):
                raise RuntimeError(f"Room.sessions_overlapping failed: {(page or {}).get('error')}")
            for row in page.get("items") or ():
                if isinstance(row, Mapping) and row.get("id") and row.get("engine") == "claude":
                    by_id.setdefault(str(row["id"]), dict(row))
            if not page.get("has_more"):
                break
            nxt = page.get("next_cursor")
            if not isinstance(nxt, str) or not nxt or nxt in seen:
                raise RuntimeError("Room.sessions_overlapping cursor did not advance")
            seen.add(nxt)
            cursor = nxt
    else:
        cursor = None
        seen = set()
        while True:
            page = room.sessions_born(since_ts, until_ts, engine="claude", limit=200, cursor=cursor)
            if not isinstance(page, dict) or page.get("ok") is False or page.get("error"):
                raise RuntimeError(f"Room.sessions_born failed: {(page or {}).get('error')}")
            for row in page.get("items") or ():
                if isinstance(row, Mapping) and row.get("id") and row.get("engine") == "claude":
                    by_id.setdefault(str(row["id"]), dict(row))
            if not page.get("has_more"):
                break
            nxt = page.get("next_cursor")
            if not isinstance(nxt, str) or not nxt or nxt in seen:
                raise RuntimeError("Room.sessions_born cursor did not advance")
            seen.add(nxt)
            cursor = nxt

    return [by_id[sid] for sid in sorted(by_id)]


def _extract_item_usage(item: Mapping[str, Any]) -> dict[str, int] | None:
    usage = item.get("usage")
    if not isinstance(usage, Mapping):
        return None
    out: dict[str, int] = {}
    for k in FIELDS:
        v = usage.get(k)
        if type(v) is not int or v < 0:
            return None
        out[k] = v
    return out


# @beacon[
#   id=oc-claude-usage@analyze,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Per-response Claude usage over Room sessions at each session's recorded transcript_path and its sibling subagents folder through claude_records, using Room.session.login and allocator_providers.model_entry.,
# ]
def analyze(
    room_sessions: Iterable[Mapping[str, Any]],
    since: datetime,
    until: datetime,
) -> dict[str, Any]:
    """Analyze native Claude usage for supplied Room session rows over [since, until)."""
    diagnostics: Counter[str] = Counter()
    responses: dict[tuple[str, str], dict[str, Any]] = {}
    session_meta: dict[str, Mapping[str, Any]] = {}
    agent_labels: dict[tuple[str, str], dict[str, Any]] = {}
    unreadable_agent_labels: list[str] = []

    def _ingest_items(
        sid: str,
        session_row: Mapping[str, Any],
        items: list[dict[str, Any]],
        *,
        is_subagent: bool,
        subagent_meta: Mapping[str, Any] | None = None,
    ) -> None:
        for item in items:
            if item.get("kind") != "assistant":
                continue
            model = item.get("model")
            if not is_claude_model(model):
                diagnostics["non_claude_assistant_items"] += 1
                continue
            at = timestamp(item.get("timestamp"))
            if at is None:
                diagnostics["assistant_items_without_timestamp"] += 1
                continue
            if not (since <= at < until):
                continue
            agent_id = item.get("agent_id") if is_subagent else None
            if is_subagent and not agent_id:
                agent_id = "not recorded"
            mid = str(item.get("message_id") or item.get("id") or "")
            if not mid:
                diagnostics["assistant_items_without_identity"] += 1
                continue
            counts = _extract_item_usage(item)
            if counts is None:
                diagnostics["responses_without_valid_usage_in_window"] += 1
            dedup_key = (sid, mid)
            if dedup_key not in responses:
                responses[dedup_key] = {
                    "sid": sid,
                    "agent": agent_id or "",
                    "at": at,
                    "counts": counts,
                }
            else:
                diagnostics["duplicate_response_items"] += 1
                prev = responses[dedup_key]
                prev["at"] = min(prev["at"], at)
                if counts is not None:
                    old = prev["counts"] or dict.fromkeys(FIELDS, 0)
                    prev["counts"] = {k: max(old[k], counts[k]) for k in FIELDS}
            if is_subagent and subagent_meta is not None:
                agent_labels[(sid, agent_id or "")] = dict(subagent_meta)

    for srow in room_sessions:
        if not isinstance(srow, Mapping) or not srow.get("id"):
            continue
        sid = str(srow["id"])
        session_meta[sid] = srow
        tpath = srow.get("transcript_path")
        if not isinstance(tpath, str) or not tpath.strip():
            diagnostics["copy_unavailable_sessions"] += 1
            continue
        try:
            records = claude_records.read_records(tpath)
        except claude_records.CopyUnavailableError:
            diagnostics["copy_unavailable_sessions"] += 1
            continue
        diagnostics["transcript_files"] += 1
        merged = claude_records.merge_answer(records, include_sidechain=False)
        _ingest_items(sid, srow, merged, is_subagent=False)

        for sub in claude_records.list_subagents(tpath):
            if sub.get("status") != "ok":
                diagnostics["unreadable_agent_metadata"] += 1
                unreadable_agent_labels.append(str(sub.get("error") or sub.get("path")))
            try:
                sub_records = claude_records.read_records(sub["path"])
            except claude_records.CopyUnavailableError:
                diagnostics["copy_unavailable_subagents"] += 1
                continue
            diagnostics["subagent_transcript_files"] += 1
            sub_merged = claude_records.merge_answer(sub_records, include_sidechain=True)
            _ingest_items(sid, srow, sub_merged, is_subagent=True, subagent_meta=sub)

    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    by_login: dict[str, dict[str, Any]] = {}
    for resp in responses.values():
        sid, agent = resp["sid"], resp["agent"]
        srow = session_meta.get(sid, {})
        login = srow.get("login")
        login_label = login.strip() if isinstance(login, str) and login.strip() else "not recorded"
        sub_info = agent_labels.get((sid, agent), {})
        agent_type = sub_info.get("agent_type") if agent else None
        key = (sid, agent)
        if key not in buckets:
            if agent:
                title = short_title(sub_info.get("label") or "label not known")
                role_text = agent_type or "label not known"
                display_id = f"{sid}/agent-{agent}"
            else:
                title = short_title(srow.get("label") or "")
                role_text = str(srow.get("role") or "not recorded")
                display_id = sid
            buckets[key] = {
                "id": display_id,
                "role": role_text,
                "program": str(srow.get("program") or ""),
                "login": login_label,
                "title": title,
                "category": classify(srow, agent or None, agent_type),
                **empty_totals(),
            }
            buckets[key]["sessions"] = 1
        item = buckets[key]
        item["round_trips"] += 1
        login_bucket = by_login.setdefault(login_label, empty_totals())
        login_bucket["round_trips"] += 1
        for k in FIELDS:
            count = (resp["counts"] or {}).get(k, 0)
            item[k] += count
            login_bucket[k] += count

    categories = {name: {"category": name, **empty_totals()} for name in CATEGORIES}
    total = empty_totals()
    login_sessions: dict[str, set[tuple[str, str]]] = {}
    for key, item in buckets.items():
        item["total_tokens"] = sum(item[k] for k in FIELDS)
        login_sessions.setdefault(item["login"], set()).add(key)
        for dest in (categories[item["category"]], total):
            for k in total:
                dest[k] += item[k]
    for login_label, bucket in by_login.items():
        bucket["sessions"] = len(login_sessions.get(login_label, ()))
        bucket["total_tokens"] = sum(bucket[k] for k in FIELDS)

    for item in [*categories.values(), *buckets.values()]:
        item["share_percent"] = 100 * item["total_tokens"] / total["total_tokens"] if total["total_tokens"] else 0
        item["cache_read_share_percent"] = 100 * item[FIELDS[0]] / total[FIELDS[0]] if total[FIELDS[0]] else 0

    manager = categories[CATEGORIES[0]]
    return {
        "since": since.isoformat(),
        "until": until.isoformat(),
        "method": "Room Claude sessions at recorded transcript_path + sibling subagents through claude_records",
        "categories": list(categories.values()),
        "total": total,
        "by_login": by_login,
        "manager_share_percent": manager["share_percent"],
        "top_sessions": sorted(buckets.values(), key=lambda s: (-s["total_tokens"], s["id"]))[:10],
        "diagnostics": dict(diagnostics),
        "unreadable_agent_labels": unreadable_agent_labels,
    }


def render(report: Mapping[str, Any]) -> str:
    lines = [
        f"Window UTC: [{report['since']}, {report['until']})",
        "Recorded native Claude tokens from Room sessions (unweighted; not money or a quota formula).",
        "Category | Sessions | Trips | Cache read | Cache write | Uncached input | Output | Total | Share | Read share",
    ]
    for row in [
        *report["categories"],
        {"category": "TOTAL", **report["total"], "share_percent": 100, "cache_read_share_percent": 100},
    ]:
        values = [
            row["category"],
            *[f"{row[k]:,}" for k in ("sessions", "round_trips", *FIELDS, "total_tokens")],
            f"{row['share_percent']:.2f}%",
            f"{row['cache_read_share_percent']:.2f}%",
        ]
        lines.append(" | ".join(values))
    if report.get("by_login"):
        login_parts = [
            f"{login}: {bucket['total_tokens']:,} tokens ({bucket['sessions']} sessions)"
            for login, bucket in sorted(report["by_login"].items())
        ]
        lines.append("By Room login: " + "; ".join(login_parts))
    lines.append("Top 10 (native subagents are separate sessions):")
    for item in report["top_sessions"]:
        lines.append(
            f"{item['total_tokens']:,} ({item['share_percent']:.2f}%) | {item['id']} | "
            f"{item['role']} | {item['login']} | {item['program'] or '—'} | {item['title'] or '—'}"
        )
    lines.append("Diagnostics: " + json.dumps(report["diagnostics"], sort_keys=True))
    if report.get("unreadable_agent_labels"):
        lines.append("Unreadable subagent metadata (label not known): " + "; ".join(report["unreadable_agent_labels"]))
    return "\n".join(lines)


# @beacon[
#   id=oc-claude-usage@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only native Claude usage by role and time window over Room sessions at each recorded transcript_path and its sibling subagents folder through claude_records; login from Room.session.login, model family from allocator_providers.model_entry.,
# ]
def main(argv: list[str] | None = None, *, room: Any = None) -> int:
    parser = argparse.ArgumentParser(
        prog="oc.sh claude_usage",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--hours", type=float, default=72)
    parser.add_argument("--since", help="inclusive ISO timestamp with timezone; overrides --hours")
    parser.add_argument("--until", help="exclusive ISO timestamp with timezone; default now")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not math.isfinite(args.hours) or args.hours <= 0:
        parser.error("--hours must be finite and positive")
    until = timestamp(args.until) if args.until else datetime.now(UTC)
    if until is None:
        parser.error("--until requires an ISO timestamp with timezone")
    try:
        since = timestamp(args.since) if args.since else until - timedelta(hours=args.hours)
    except OverflowError:
        parser.error("--hours is too large")
    if since is None or since >= until:
        parser.error("--since requires an ISO timestamp with timezone earlier than --until")

    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        room_sessions = _collect_room_claude_sessions(active_room, since, until)
        report = analyze(room_sessions, since, until)
    finally:
        if owned:
            active_room.store.close()
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 0 if report["total"]["round_trips"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
