#!/usr/bin/env python3
"""Core engine store retention runner (`job:oc-engine-retention`, §5.6 / §3.10.5 / §3.14.6).

Orchestrates the three independent single-module retention steps without cross-module
transactions or code defaults:
1. ``message_bodies`` (``Store.write("state")``): pages ``Room.droppable_bodies``, invokes
   core ``engine.state.messages.drop_body`` for rows older than fail-closed
   ``message_body_retention_days`` in ``scripts/.oc_config.json``, then runs
   ``store.incremental_vacuum()`` outside any transaction.
2. ``proxy_exchanges`` (``Store.write("proxy")``): loops ``ProxyStore.prune_older_than``
   over fail-closed ``proxy_exchange_retention_days`` in ``scripts/.oc_config.json``.
3. ``refusals_events`` (``Store.write("refusals")``): loops ``refusals.store.prune_refusals``
   over the fixed 30-day horizon.

Each step fails closed independently; exiting ``4`` if any step refuses while still running
the remaining independent steps.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
import json
import math
from pathlib import Path
import sys
import time
from typing import Any

from engine import identity
from engine.identity import IdentityRefused
from engine.proxy.store import ProxyConfigError, ProxyStore
from engine.refusals import store as refusals_store
from engine.room import Room
from engine.state import StateRefused
from engine.state import messages as state_messages
from engine.store import (
    RETENTION_DELETE_LIMIT,
    RETENTION_EXAMINE_LIMIT,
    Store,
    StoreError,
)

DEFAULT_OC_CONFIG_PATH: Path = Path(__file__).resolve().parent / ".oc_config.json"
MESSAGE_BODY_RETENTION_KEY: str = "message_body_retention_days"

EXIT_OK = 0
EXIT_REFUSED = 4


class RetentionConfigError(StateRefused):
    """Fail-closed configuration refusal for retention settings (zero code defaults, zero env overrides)."""


def _validate_now(now: float | int | None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
        raise ValueError(f"now must be a finite numeric epoch or None, got {now!r}")
    return float(now)


def read_message_body_retention_days(*, config_path: str | Path | None = None) -> int:
    """Read fail-closed positive integer ``message_body_retention_days`` from ``scripts/.oc_config.json``."""
    cfg_path = DEFAULT_OC_CONFIG_PATH if config_path is None else Path(config_path)
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise RetentionConfigError(
            "config_file_missing",
            f"retention config file not found: {cfg_path}",
        ) from None
    except (OSError, UnicodeDecodeError) as err:
        raise RetentionConfigError(
            "config_file_invalid",
            f"cannot read retention config {cfg_path}: {err}",
        ) from None

    try:
        parsed = json.loads(raw_text)
    except ValueError as err:
        raise RetentionConfigError(
            "config_file_invalid",
            f"invalid JSON in retention config {cfg_path}: {err}",
        ) from None
    if not isinstance(parsed, dict):
        raise RetentionConfigError(
            "config_file_invalid",
            f"retention config {cfg_path} must be a JSON object",
        )
    if MESSAGE_BODY_RETENTION_KEY not in parsed:
        raise RetentionConfigError(
            "config_key_missing",
            f"{MESSAGE_BODY_RETENTION_KEY} is not configured in {cfg_path}",
        )
    value = parsed[MESSAGE_BODY_RETENTION_KEY]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise RetentionConfigError(
            "config_key_invalid",
            f"{MESSAGE_BODY_RETENTION_KEY} must be a positive integer in {cfg_path}, got {value!r}",
        )
    return value


def _require_retention_actor(env: Mapping[str, Any] | None) -> None:
    try:
        unit_kind, bare_unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as err:
        raise StateRefused(err.code, err.message) from None
    if (unit_kind, bare_unit) != ("job", "oc-engine-retention"):
        raise StateRefused(
            "no_authority",
            f"only job:oc-engine-retention may drop message bodies, got {unit_kind}:{bare_unit}",
        )
    actor_row = actors.get(f"{bare_unit}.service")
    if actor_row is None or "drop_body" not in actor_row["acts"]:
        raise StateRefused(
            "act_not_listed",
            "job:oc-engine-retention does not list act 'drop_body' in config/field_ownership.toml",
        )


def prune_message_bodies(
    store: Store,
    *,
    config_path: str | Path | None = None,
    now: float | None = None,
    batch_limit: int = RETENTION_DELETE_LIMIT,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Drop eligible aged ``messages.body`` values in bounded single-module ``"state"`` batches, then vacuum."""
    days = read_message_body_retention_days(config_path=config_path)
    if (
        isinstance(batch_limit, bool)
        or not isinstance(batch_limit, int)
        or not (1 <= batch_limit <= RETENTION_DELETE_LIMIT)
    ):
        raise ValueError(
            f"batch_limit must be an integer in 1..{RETENTION_DELETE_LIMIT}, got {batch_limit!r}"
        )
    now_ts = _validate_now(now)
    _require_retention_actor(env)

    cutoff = now_ts - days * 86400.0
    room = Room.over(store)
    after_id = 0
    examined = 0
    dropped = 0
    while True:
        res = room.droppable_bodies(limit=batch_limit, after_id=after_id)
        if not isinstance(res, dict) or not res.get("ok"):
            code = str((res or {}).get("code") or "unknown_coverage")
            msg = str((res or {}).get("message") or "Room.droppable_bodies failed")
            raise StateRefused(code, msg)
        items = res["items"]
        if not items:
            break
        examined += len(items)
        eligible_ids = [
            int(row["id"])
            for row in items
            if row.get("created_at") is not None and float(row["created_at"]) < cutoff
        ]
        if eligible_ids:
            with store.write("state") as tx:
                for mid in eligible_ids:
                    if state_messages.drop_body(tx, id=mid, env=env, now=now_ts):
                        dropped += 1
        after_id = int(items[-1]["id"])
        if not res.get("has_more"):
            break

    store.incremental_vacuum()
    return {
        "ok": True,
        "step": "message_bodies",
        "retention_days": days,
        "cutoff": cutoff,
        "examined": examined,
        "dropped": dropped,
        "vacuumed": True,
    }


def prune_proxy_exchanges_all(
    store: Store,
    *,
    config_path: str | Path | None = None,
    now: float | None = None,
    delete_limit: int = RETENTION_DELETE_LIMIT,
    examine_limit: int = RETENTION_EXAMINE_LIMIT,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = True,
) -> dict[str, Any]:
    """Drain all aged ``proxy_exchanges`` rows via repeated single-module ``ProxyStore.prune_older_than`` calls."""
    cursor: tuple[str, int] | None = None
    examined = 0
    deleted = 0
    batches = 0
    cutoff: str | None = None
    retention_days: int | None = None
    while True:
        step = ProxyStore.prune_older_than(
            store,
            config_path=config_path,
            now=now,
            after=cursor,
            delete_limit=delete_limit,
            examine_limit=examine_limit,
            env=env,
            attested_actor=attested_actor,
        )
        batches += 1
        examined += int(step["examined"])
        deleted += int(step["deleted"])
        cutoff = step["cutoff"]
        retention_days = int(step["retention_days"])
        if step["exhausted"]:
            break
        cursor = step["cursor"]
    return {
        "ok": True,
        "step": "proxy_exchanges",
        "retention_days": retention_days,
        "cutoff": cutoff,
        "examined": examined,
        "deleted": deleted,
        "batches": batches,
    }


def prune_refusals_all(
    store: Store,
    *,
    now: float | None = None,
    delete_limit: int = RETENTION_DELETE_LIMIT,
    examine_limit: int = RETENTION_EXAMINE_LIMIT,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = True,
) -> dict[str, Any]:
    """Drain all aged ``refusals_events`` rows (> 30 days) via repeated single-module ``prune_refusals`` calls."""
    cursor: tuple[float, int] | None = None
    examined = 0
    deleted = 0
    batches = 0
    cutoff: float | None = None
    while True:
        step = refusals_store.prune_refusals(
            store,
            now=now,
            after=cursor,
            delete_limit=delete_limit,
            examine_limit=examine_limit,
            env=env,
            attested_actor=attested_actor,
        )
        batches += 1
        examined += int(step["examined"])
        deleted += int(step["deleted"])
        cutoff = float(step["cutoff"])
        if step["exhausted"]:
            break
        cursor = step["cursor"]
    return {
        "ok": True,
        "step": "refusals_events",
        "cutoff": cutoff,
        "examined": examined,
        "deleted": deleted,
        "batches": batches,
    }


# @beacon[
#   id=oc-engine-retention@run_retention,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Runs the three independent single-module retention steps (message_bodies over fail-closed message_body_retention_days + PRAGMA incremental_vacuum, proxy_exchanges over fail-closed proxy_exchange_retention_days, refusals_events fixed 30 days), isolating failures per step so one unconfigured or refused step never skips the others.,
# ]
def run_retention(
    store: Store,
    *,
    config_path: str | Path | None = None,
    now: float | None = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = True,
) -> dict[str, Any]:
    """Execute all three independent single-module retention steps and return a structured report."""
    now_ts = _validate_now(now)
    steps: dict[str, dict[str, Any]] = {}
    step_calls = (
        (
            "message_bodies",
            lambda: prune_message_bodies(
                store,
                config_path=config_path,
                now=now_ts,
                env=env,
            ),
        ),
        (
            "proxy_exchanges",
            lambda: prune_proxy_exchanges_all(
                store,
                config_path=config_path,
                now=now_ts,
                env=env,
                attested_actor=attested_actor,
            ),
        ),
        (
            "refusals_events",
            lambda: prune_refusals_all(
                store,
                now=now_ts,
                env=env,
                attested_actor=attested_actor,
            ),
        ),
    )
    for name, fn in step_calls:
        try:
            steps[name] = fn()
        except (RetentionConfigError, ProxyConfigError, StateRefused, IdentityRefused, StoreError) as err:
            steps[name] = {
                "ok": False,
                "step": name,
                "code": getattr(err, "code", type(err).__name__),
                "error": str(err),
            }
    return {
        "ok": all(step["ok"] for step in steps.values()),
        "steps": steps,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh engine_retention",
        description="Run core engine store retention (message bodies, proxy exchanges, refusals).",
    )
    parser.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help="Path to .oc_config.json (default: scripts/.oc_config.json).",
    )
    parser.add_argument(
        "--store",
        default=None,
        metavar="PATH",
        help="Explicit engine.sqlite3 path (default: Store.open() default path, create=False).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON report on stdout.",
    )
    return parser


def _render_report(report: Mapping[str, Any]) -> str:
    lines: list[str] = []
    for name, step in report["steps"].items():
        if step["ok"]:
            if name == "message_bodies":
                lines.append(
                    f"message_bodies: ok · days={step['retention_days']} "
                    f"examined={step['examined']} dropped={step['dropped']} vacuumed={step['vacuumed']}"
                )
            elif name == "proxy_exchanges":
                lines.append(
                    f"proxy_exchanges: ok · days={step['retention_days']} "
                    f"examined={step['examined']} deleted={step['deleted']} batches={step['batches']}"
                )
            else:
                lines.append(
                    f"refusals_events: ok · examined={step['examined']} "
                    f"deleted={step['deleted']} batches={step['batches']}"
                )
        else:
            lines.append(f"{name}: refused · {step['code']}: {step['error']}")
    return "\n".join(lines)


# @beacon[
#   id=oc-engine-retention@main,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=CLI entry point for job:oc-engine-retention (oc.sh engine_retention): opens Store.open(create=False) refusing store_missing/store_maintenance with exit 4, runs all 3 independent single-module retention steps, and exits 0 iff every step succeeds (else 4 with REFUSED lines on stderr).,
# ]
def main(
    argv: list[str] | None = None,
    *,
    store: Store | None = None,
    config_path: str | Path | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> int:
    """Run ``oc.sh engine_retention`` and return ``0`` if all steps succeed, else ``4``."""
    args = build_parser().parse_args(argv)
    eff_config = args.config if args.config is not None else config_path

    owned_store: Store | None = None
    try:
        if store is None:
            owned_store = Store.open(args.store)
            cur_store = owned_store
        else:
            cur_store = store
    except (StoreError, ValueError) as err:
        print(f"REFUSED: store: {type(err).__name__}: {err}", file=sys.stderr)
        return EXIT_REFUSED

    try:
        report = run_retention(
            cur_store,
            config_path=eff_config,
            now=now,
            env=env,
            attested_actor=True,
        )
    finally:
        if owned_store is not None:
            owned_store.close()

    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(_render_report(report))

    for name, step in report["steps"].items():
        if not step["ok"]:
            print(f"REFUSED: {name}: {step['code']}: {step['error']}", file=sys.stderr)

    return EXIT_OK if report["ok"] else EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
