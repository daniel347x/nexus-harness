#!/usr/bin/env python3
"""oc.sh step — small, page-blind, journal-free keyed dispatch act (U2-P11, Design §10.1).

    oc.sh step "[ap:P]" --return "[ap:R]" --jobs-file F [--dry-run] [--json]

Reads no Workflowy page (never reads ``--return``), imports no legacy bookkeeping,
Workflowy client, or program-record module, writes no journal/continuation/page/stop, and waits
for nothing. Validates caller identity (I-3) and ``program:[ap:P]`` seat hold, deduplicates
each job by its M1 key ``step:[ap:R]:<key>`` via ``Room.message_by_key`` before start, and
dispatches each unstarted job through ``oc_seat.dispatch_two_tx`` (``ring_to="program:[ap:P]"``,
``no_wait=True``, ``return_ap`` in M1's body).
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import anchor_ids  # noqa: E402
import background_seat_policy  # noqa: E402
import oc_backend  # noqa: E402
import oc_seat  # noqa: E402
import oc_seat_posture  # noqa: E402
from engine import identity  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, sessions as state_sessions  # noqa: E402
from engine.store import StaleBuildError, Store, StoreError  # noqa: E402


_STRICT_AP_RE = re.compile(r"\[ap:[A-Za-z0-9]{3,}\]", re.ASCII)

ALLOWED_JOB_FIELDS: frozenset[str] = frozenset({
    "key",
    "agent",
    "socket",
    "lead",
    "model",
    "ladder",
    "variant",
    "cwd",
    "target",
    "title",
    "no_auto_resume",
    "keep_open",
    "queue",
    "row",
    "allow_gpt62",
    "body",
})

_BOOL_FIELDS: tuple[str, ...] = ("lead", "no_auto_resume", "keep_open", "queue", "allow_gpt62")
_NONEMPTY_STR_FIELDS: tuple[str, ...] = ("model", "ladder", "variant", "cwd", "title", "row")


class StepArgumentError(ValueError):
    """Input, handle, or jobs-file validation refusal (CLI exit 2)."""

    def __init__(self, message: str, *, code: str = "invalid_argument") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _SnapshotCursor:
    """Minimal read-only cursor adapting ReadSnapshot.read for check_caller/holds."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _SnapshotTx:
    """Minimal read-only Tx adapter over Store.read_snapshot() for check_caller/holds."""

    def __init__(self, snap: Any) -> None:
        self._snap = snap

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _SnapshotCursor:
        return _SnapshotCursor(list(self._snap.read(sql, args)))


def _strict_ap(raw: Any, label: str) -> str:
    """Validate and normalize an exact ``[ap:CORE]`` handle; reject bare cores or junk."""
    if not isinstance(raw, str) or not _STRICT_AP_RE.fullmatch(raw.strip()):
        raise StepArgumentError(
            f"{label} must be an exact [ap:CORE] handle, got {raw!r}",
            code="invalid_argument",
        )
    canon = anchor_ids.canonical_ap(raw)
    if canon is None:
        raise StepArgumentError(
            f"{label} must be an exact [ap:CORE] handle, got {raw!r}",
            code="invalid_argument",
        )
    return canon


def validate_jobs(jobs: Any) -> list[dict[str, Any]]:
    """Validate every job entry before job 0 starts; fail closed on unknown fields or duplicate keys."""
    if not isinstance(jobs, list):
        raise StepArgumentError("jobs file must hold a JSON list of job objects", code="invalid_jobs_file")
    seen_keys: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for idx, entry in enumerate(jobs):
        if not isinstance(entry, Mapping):
            raise StepArgumentError(f"job[{idx}] must be a JSON object", code="invalid_argument")
        unknown = sorted(set(entry.keys()) - ALLOWED_JOB_FIELDS)
        if unknown:
            raise StepArgumentError(
                f"job[{idx}] contains unknown field(s): {', '.join(unknown)}",
                code="invalid_argument",
            )
        raw_key = entry.get("key")
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise StepArgumentError(f"job[{idx}].key must be a non-empty string", code="invalid_argument")
        job_key = raw_key.strip()
        if job_key in seen_keys:
            raise StepArgumentError(f"duplicate job key: {job_key!r}", code="duplicate_job_key")
        seen_keys.add(job_key)

        raw_agent = entry.get("agent")
        if not isinstance(raw_agent, str) or not raw_agent.strip():
            raise StepArgumentError(f"job[{idx}].agent must be a non-empty string", code="invalid_argument")
        agent = raw_agent.strip()
        socket = _strict_ap(entry.get("socket"), f"job[{idx}].socket")

        item: dict[str, Any] = {"key": job_key, "agent": agent, "socket": socket}
        for field in _BOOL_FIELDS:
            val = entry.get(field)
            if val is None:
                item[field] = False
            elif isinstance(val, bool):
                item[field] = val
            else:
                raise StepArgumentError(
                    f"job[{idx}].{field} must be a boolean, got {val!r}",
                    code="invalid_argument",
                )
        for field in _NONEMPTY_STR_FIELDS:
            val = entry.get(field)
            if val is None:
                item[field] = None
            elif isinstance(val, str) and val.strip():
                item[field] = val.strip()
            else:
                raise StepArgumentError(
                    f"job[{idx}].{field} must be a non-empty string or null, got {val!r}",
                    code="invalid_argument",
                )
        raw_target = entry.get("target")
        if raw_target is None:
            item["target"] = None
        elif isinstance(raw_target, bool) or not isinstance(raw_target, (int, float)) or not math.isfinite(raw_target):
            raise StepArgumentError(
                f"job[{idx}].target must be a finite number or null, got {raw_target!r}",
                code="invalid_argument",
            )
        else:
            item["target"] = float(raw_target)

        raw_body = entry.get("body")
        if raw_body is None:
            item["body"] = None
        elif isinstance(raw_body, str):
            item["body"] = raw_body
        else:
            raise StepArgumentError(
                f"job[{idx}].body must be a string or null, got {raw_body!r}",
                code="invalid_argument",
            )
        normalized.append(item)
    return normalized


def load_jobs_file(path: str | Path) -> list[dict[str, Any]]:
    """Read and validate a local UTF-8 JSON jobs file (never a Workflowy read)."""
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise StepArgumentError(f"cannot read jobs file {path!r}: {exc}", code="invalid_jobs_file") from None
    return validate_jobs(raw)


def _verify_caller_holds_program(
    store: Store,
    program: str,
    *,
    caller_id: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> str:
    """Attest caller strictly via I-3 and verify ``program:[ap:P]`` seat hold in one read snapshot."""
    check_env = os.environ if env is None else env
    sid = identity.session_identity(check_env) if caller_id is None else caller_id
    seat_addr = f"program:{program}"
    with store.read_snapshot() as snap:
        rx = _SnapshotTx(snap)
        state_sessions.check_caller(rx, sid, check_env)
        if not state_sessions.holds(rx, sid, seat_addr):
            raise StateRefused("not_holder", f"caller {sid} does not hold {seat_addr}")
    return sid


def _build_m1_body(
    *,
    role: str,
    program: str,
    return_ap: str,
    socket: str,
    job_key: str,
    custom_body: str | None,
) -> str:
    """Ensure M1's body always names ``return_ap`` (U2-P11)."""
    if custom_body is not None:
        if return_ap in custom_body:
            return custom_body
        return f"Return: {return_ap}\n{custom_body}"
    return f"Step dispatch ({role}) for program {program} · return {return_ap} · socket {socket} · key {job_key}"


# @beacon[
#   id=oc-step@run_step,
#   slice_labels=opc-seat-lifecycle,opc-program-core,
#   kind=ast,
#   comment=Dispatch keyed jobs through the existing admitted chooser and two-transaction owner, with caller cwd or CAST_CWD on OpenCode; preserve program-seat authority, typed receipts, queue semantics and idempotent M1-key recovery.,
# ]
def run_step(
    program: str,
    *,
    return_ap: str,
    jobs: Sequence[Mapping[str, Any]],
    dry_run: bool = False,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Keyed, journal-free, page-blind step dispatch over built ``oc_seat.dispatch_two_tx``."""
    canon_program = _strict_ap(program, "program")
    canon_return = _strict_ap(return_ap, "--return")
    validated_jobs = validate_jobs(list(jobs) if not isinstance(jobs, list) else jobs)

    target_store, target_room, owned = oc_seat._open_store_and_room(store=store, room=room)
    try:
        caller_id = _verify_caller_holds_program(target_store, canon_program, env=env)
        eff_catalog = None if dry_run else (oc_seat.load_provider_catalog() if catalog is None else catalog)
        results: list[dict[str, Any]] = []

        for job in validated_jobs:
            job_key = job["key"]
            m1_key = f"step:{canon_return}:{job_key}"
            role = "seat" if job["lead"] else "worker"

            # Pre-start key lookup: an existing M1 key starts nothing and answers already_started.
            existing = target_room.message_by_key(m1_key)
            if not isinstance(existing, dict):
                results.append({
                    "key": job_key,
                    "m1_key": m1_key,
                    "status": "refused",
                    "code": "unknown_coverage",
                    "message": f"malformed Room.message_by_key response for {m1_key!r}",
                })
                continue
            if existing.get("ok") is True and isinstance(existing.get("data"), dict):
                row_data = existing["data"]
                results.append({
                    "key": job_key,
                    "m1_key": m1_key,
                    "status": "already_started",
                    "message_id": row_data["id"],
                    "session": row_data["to"],
                })
                continue
            err_info = existing.get("error") if isinstance(existing.get("error"), dict) else {}
            if err_info.get("code") != "not_found":
                results.append({
                    "key": job_key,
                    "m1_key": m1_key,
                    "status": "refused",
                    "code": err_info.get("code") or "unknown_coverage",
                    "message": err_info.get("message") or f"Room.message_by_key({m1_key!r}) failed",
                })
                continue

            if dry_run:
                results.append({
                    "key": job_key,
                    "m1_key": m1_key,
                    "status": "would_start",
                    "agent": job["agent"],
                    "socket": job["socket"],
                    "role": role,
                })
                continue

            # Re-verify caller identity + program seat hold immediately before each non-deduped start.
            try:
                _verify_caller_holds_program(target_store, canon_program, caller_id=caller_id, env=env)
            except (IdentityRefused, StateRefused) as err:
                results.append({
                    "key": job_key,
                    "m1_key": m1_key,
                    "status": "refused",
                    "code": err.code,
                    "message": err.message,
                })
                break

            # Exact oc_seat.cmd_dispatch path -> oc_seat.dispatch_two_tx (no_wait=True, ring to program:[ap:P]).
            try:
                neon_allowed = oc_seat._check_neon_allowed(
                    own=background_seat_policy.Classification(
                        row=job["row"],
                        launcher="oc_seat.dispatch",
                    ),
                )
                choice = oc_seat_posture.choose_seat(
                    role,
                    canon_program,
                    job["agent"],
                    job["model"],
                    job["variant"],
                    neon_allowed,
                    ladder=job["ladder"],
                    room=target_room,
                    catalog=eff_catalog,
                )
                engine = oc_seat._route_once(choice.agent, choice.model)
                validated = oc_seat._validate_engine_launch_choice(
                    engine,
                    agent=choice.agent,
                    model=choice.model,
                    variant=choice.variant,
                    allow_gpt62=job["allow_gpt62"],
                )
                eff_model = validated["canonical_model"] if engine in ("claude", "antigravity") else choice.model
                eff_req_model = validated["canonical_model"]
                eff_effort = validated["effort"] if engine in ("claude", "antigravity") else choice.variant
                eff_agent = validated.get("agent") or choice.agent
                eff_cwd = (
                    (job["cwd"] or str(oc_seat.CAST_CWD))
                    if engine in ("claude", "opencode")
                    else (job["cwd"] if engine == "antigravity" else None)
                )
                eff_prompt = oc_seat._compose_system_prompt(engine, mode="cast", agent=eff_agent)
                body = _build_m1_body(
                    role=role,
                    program=canon_program,
                    return_ap=canon_return,
                    socket=job["socket"],
                    job_key=job_key,
                    custom_body=job["body"],
                )
                res = oc_seat.dispatch_two_tx(
                    store=target_store,
                    room=target_room,
                    engine=engine,
                    role=role,
                    program=canon_program,
                    socket=job["socket"],
                    body=body,
                    m1_key=m1_key,
                    delivery="queue" if job["queue"] else "steer",
                    model=eff_model,
                    requested_model=eff_req_model,
                    requested_ladder=choice.ladder,
                    requested_rung=choice.rung,
                    variant=eff_effort,
                    title=job["title"],
                    agent=eff_agent,
                    row=job["row"],
                    target=job["target"],
                    no_auto_resume=job["no_auto_resume"],
                    close_on_done=0 if (job["lead"] or job["keep_open"]) else 1,
                    no_wait=True,
                    env=env,
                    catalog=eff_catalog,
                    host=host,
                    ring_to=f"program:{canon_program}",
                    now=now,
                    cwd=eff_cwd,
                    system_prompt=eff_prompt,
                    require_seat=f"program:{canon_program}",
                )
            except (oc_backend.SeatError, StateRefused, IdentityRefused) as err:
                results.append({
                    "key": job_key,
                    "m1_key": m1_key,
                    "status": "refused",
                    "code": getattr(err, "code", None) or "error",
                    "message": getattr(err, "message", str(err)),
                })
                continue

            results.append({
                "key": job_key,
                "m1_key": m1_key,
                "status": "already_started" if res.get("deduped") else "started",
                "message_id": res["message_id"],
                "session": res["session"],
                "ring_id": res.get("ring_id"),
            })

        return {
            "program": canon_program,
            "return": canon_return,
            "caller": caller_id,
            "dry_run": bool(dry_run),
            "jobs": results,
        }
    finally:
        oc_seat._close_if_owned(target_store, owned)


def parser() -> argparse.ArgumentParser:
    cmd = argparse.ArgumentParser(
        prog="oc.sh step",
        description="Dispatch keyed jobs for a program return via oc_seat.dispatch_two_tx (no journal, no page read, no wait).",
    )
    cmd.add_argument("program", help="Program root handle ([ap:P])")
    cmd.add_argument("--return", dest="return_ap", required=True, help="Return page handle ([ap:R]; never read)")
    cmd.add_argument("--jobs-file", dest="jobs_file", required=True, help="Local UTF-8 JSON file listing jobs")
    cmd.add_argument("--dry-run", action="store_true", help="Check keys and print what would start; start nothing")
    cmd.add_argument("--json", action="store_true", help="Print the step answer as JSON")
    return cmd


def render(answer: Mapping[str, Any]) -> str:
    mode = " (dry run)" if answer.get("dry_run") else ""
    lines = [f"step {answer['program']} return {answer['return']}{mode}:"]
    for item in answer.get("jobs", ()):
        status = item["status"]
        if status in ("started", "already_started"):
            ring = f" ring=M-{item['ring_id']}" if item.get("ring_id") is not None else ""
            lines.append(f"  {item['key']}: {status} M-{item['message_id']} {item['session']}{ring}")
        elif status == "would_start":
            lines.append(f"  {item['key']}: would_start {item['role']} {item['agent']} {item['socket']}")
        else:
            lines.append(f"  {item['key']}: refused ({item.get('code', 'error')}): {item.get('message', '')}")
    return "\n".join(lines)


# @beacon[
#   id=oc-step@main,
#   slice_labels=opc-basic,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Small journal-free, page-blind keyed step CLI (U2-P11): validates I-3 caller identity and program:[ap:P] seat hold, checks Room.message_by_key(step:[ap:R]:<key>) before start, and dispatches each unstarted job via oc_seat.dispatch_two_tx (ring_to=program:[ap:P], no_wait=True) without reading Workflowy or waiting.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> int:
    cmd = parser()
    args = cmd.parse_args(argv)
    try:
        canon_program = _strict_ap(args.program, "program")
        canon_return = _strict_ap(args.return_ap, "--return")
        jobs = load_jobs_file(args.jobs_file)
    except StepArgumentError as err:
        payload = {"code": err.code, "message": err.message}
        print(
            json.dumps(payload, ensure_ascii=False) if args.json else f"step: {err.code}: {err.message}",
            file=sys.stderr,
        )
        return 2
    try:
        answer = run_step(
            canon_program,
            return_ap=canon_return,
            jobs=jobs,
            dry_run=bool(args.dry_run),
            store=store,
            room=room,
            host=host,
            catalog=catalog,
            env=env,
            now=now,
        )
    except (IdentityRefused, StateRefused, oc_backend.SeatError, StaleBuildError, StoreError) as err:
        code = getattr(err, "code", None) or "store_error"
        message = getattr(err, "message", str(err))
        payload = {"code": code, "message": message}
        print(
            json.dumps(payload, ensure_ascii=False) if args.json else f"step: {code}: {message}",
            file=sys.stderr,
        )
        return oc_backend.EXIT_ERROR

    print(json.dumps(answer, ensure_ascii=False, indent=2) if args.json else render(answer))
    if any(item.get("status") == "refused" for item in answer["jobs"]):
        return oc_backend.EXIT_ERROR
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
