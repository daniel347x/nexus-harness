#!/usr/bin/env python3
"""oc.sh standing: Destination 2 standing-seat client and scheduled check-in (Unit 8 O1, [ap:FFE6L8]).

Kept verbs (6):
    oc.sh standing holder [ROLE] [--json]
    oc.sh standing hand-over ROLE [--to SESSION] [--number N] [--carry FILE|-]
                                  [--agent AGENT] [--dry-run] [--json]
    oc.sh standing recover [--role ROLE] [--dry-run] [--json]
    oc.sh standing stop ROLE [--json]
    oc.sh standing wait-on [PROGRAM] [--clear] [--json]
    oc.sh standing check-in [--json]

All live standing state lives solely in engine.sqlite3 via Room, core sessions/messages writers,
operations stand-down/program-wait writers, F5 deadlines, Unit 6 seat choice/background policy,
and U2-P5 start/close helpers. Static launch metadata lives solely at config/standing_roles.toml.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import time
import tomllib
from typing import Any

import background_seat_policy
from background_seat_policy import BackgroundSeatError, Classification
from engine import identity
from engine.identity import IdentityRefused
from engine.msg.store import InvalidEnvelope, Mail
from engine.operations import store as operations_store
from engine.room import Room
from engine.state import StateRefused, seat_write_modules
from engine.state import messages as state_messages
from engine.state import sessions as state_sessions
from engine.store import StaleBuildError, Store, StoreError
import oc_backend
import oc_seat
import oc_seat_posture
from oc_seat_posture import SeatChoiceError

REPO_ROOT = Path(__file__).resolve().parent.parent
STANDING_ROLES_PATH = REPO_ROOT / "config" / "standing_roles.toml"

VALID_ROLES: tuple[str, ...] = ("primary", "inbox", "desk", "allocator")
RECOVERABLE_ROLES: tuple[str, ...] = ("inbox", "desk", "allocator")
_REQUIRED_ROLE_KEYS: frozenset[str] = frozenset({
    "title",
    "dock",
    "template",
    "ladder",
    "row",
    "recoverable",
    "instructions",
})
_OPTIONAL_ROLE_KEYS: frozenset[str] = frozenset({"context_target"})
_RETIRED_ROLE_KEYS: frozenset[str] = frozenset({
    "adopt",
    "elect",
    "duties",
    "grace",
    "target",
    "agent",
})

EXIT_OK = 0
EXIT_CLI = 2
EXIT_REFUSED = 4
EXIT_UNHELD = 5
EXIT_STALE_BUILD = 75

CHECK_IN_BODY = (
    "Scheduled check-in: call `context_status` with no arguments. At its reported target, "
    "finish the coherent item in hand, cover only inputs actually handled, and use "
    "`oc.sh standing hand-over inbox --carry FILE` before taking another batch. Otherwise, "
    "sweep `oc.sh view` (Room) and `oc.sh usage` (each provider's own answer), "
    "relay each finding keyed by the finding (`oc.sh steer --manager desk --file F "
    "--key check-in:<finding key>` plus exactly one message kind: choose `--rules`, `--writes`, `--asks` or `--notice` "
    "for the actual message under your standing permission; F contains that message, "
    "and `--manager primary` is for what your standing permission sends on at once), "
    "and cover this item with your stop."
)

ALLOCATOR_CHECK_IN_BODY = (
    "Scheduled allocator check-in: call `context_status` with no arguments. At its reported target, "
    "finish the coherent item in hand, cover only inputs actually handled, and use "
    "`oc.sh standing hand-over allocator --carry FILE` before taking another batch. Otherwise, "
    "confirm your seat with `oc.sh standing holder allocator`, "
    "run one allocator pass per [ap:51IP7G] and [ap:S9M5VD] (check live provider usage, "
    "pool status, and allocations, and update policy if needed), and cover this item with your stop."
)

_CHECK_IN_TARGETS: dict[str, tuple[str, str, str, str]] = {
    "inbox": ("oc-check-in", "role:inbox", "check-in", CHECK_IN_BODY),
    "allocator": ("oc-allocator-check-in", "role:allocator", "allocator-check-in", ALLOCATOR_CHECK_IN_BODY),
}


class StandingError(Exception):
    """Fail-closed typed refusal raised by standing-seat commands."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int = EXIT_REFUSED,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details: dict[str, Any] = dict(details) if details is not None else {}
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class StandingRole:
    """One role's static launch metadata from config/standing_roles.toml."""

    name: str
    title: str
    dock: str
    template: str
    ladder: str
    row: str
    recoverable: bool
    instructions: str
    context_target: float | None = None

    @property
    def seat(self) -> str:
        return f"role:{self.name}"


def load_standing_roles(path: Path | None = None) -> dict[str, StandingRole]:
    """Load and strictly validate static standing-role launch metadata from the fixed config file."""
    target = STANDING_ROLES_PATH if path is None else Path(path)
    try:
        with target.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, ValueError) as exc:
        raise StandingError(
            "invalid_standing_roles",
            f"cannot read standing roles from {target}: {exc}",
            exit_code=EXIT_REFUSED,
        ) from None

    if not isinstance(raw, dict) or set(raw.keys()) != {"role"}:
        extra = sorted(set(raw.keys()) - {"role"}) if isinstance(raw, dict) else []
        raise StandingError(
            "invalid_standing_roles",
            f"{target}: top-level tables must be strictly ['role'], got extra={extra!r}",
            exit_code=EXIT_REFUSED,
        )

    raw_roles = raw.get("role")
    if not isinstance(raw_roles, dict):
        raise StandingError(
            "invalid_standing_roles",
            f"{target}: [role] must be a TOML table",
            exit_code=EXIT_REFUSED,
        )

    expected_names = set(VALID_ROLES)
    actual_names = set(raw_roles.keys())
    if actual_names != expected_names:
        missing = sorted(expected_names - actual_names)
        unexpected = sorted(actual_names - expected_names)
        raise StandingError(
            "invalid_standing_roles",
            f"{target}: roles must be exactly {list(VALID_ROLES)} (missing={missing!r}, unexpected={unexpected!r})",
            exit_code=EXIT_REFUSED,
        )

    loaded: dict[str, StandingRole] = {}
    for role_name in VALID_ROLES:
        entry = raw_roles[role_name]
        if not isinstance(entry, dict):
            raise StandingError(
                "invalid_standing_roles",
                f"{target}: [role.{role_name}] must be a table",
                exit_code=EXIT_REFUSED,
            )
        retired_present = sorted(_RETIRED_ROLE_KEYS & set(entry.keys()))
        if retired_present:
            raise StandingError(
                "invalid_standing_roles",
                f"{target}: [role.{role_name}] contains retired keys {retired_present!r}",
                exit_code=EXIT_REFUSED,
            )
        missing_k = sorted(_REQUIRED_ROLE_KEYS - set(entry.keys()))
        extra_k = sorted(set(entry.keys()) - (_REQUIRED_ROLE_KEYS | _OPTIONAL_ROLE_KEYS))
        if missing_k or extra_k:
            raise StandingError(
                "invalid_standing_roles",
                f"{target}: [role.{role_name}] keys invalid (missing={missing_k!r}, extra={extra_k!r})",
                exit_code=EXIT_REFUSED,
            )
        raw_ctx_target = entry.get("context_target")
        context_target: float | None = None
        if "context_target" in entry:
            if (
                isinstance(raw_ctx_target, bool)
                or not isinstance(raw_ctx_target, (int, float))
                or not math.isfinite(float(raw_ctx_target))
                or not (0.0 < float(raw_ctx_target) <= 1.0)
            ):
                raise StandingError(
                    "invalid_standing_roles",
                    f"{target}: [role.{role_name}].context_target must be a finite number in (0, 1], got {raw_ctx_target!r}",
                    exit_code=EXIT_REFUSED,
                )
            context_target = float(raw_ctx_target)
        recoverable = entry["recoverable"]
        if type(recoverable) is not bool:
            raise StandingError(
                "invalid_standing_roles",
                f"{target}: [role.{role_name}].recoverable must be a boolean, got {recoverable!r}",
                exit_code=EXIT_REFUSED,
            )
        expected_recoverable = role_name in RECOVERABLE_ROLES
        if recoverable is not expected_recoverable:
            raise StandingError(
                "invalid_standing_roles",
                f"{target}: [role.{role_name}].recoverable must be {expected_recoverable!r}, got {recoverable!r}",
                exit_code=EXIT_REFUSED,
            )
        for field in ("title", "dock", "row", "instructions"):
            val = entry[field]
            if not isinstance(val, str) or not val.strip():
                raise StandingError(
                    "invalid_standing_roles",
                    f"{target}: [role.{role_name}].{field} must be a non-empty string",
                    exit_code=EXIT_REFUSED,
                )
        for field in ("template", "ladder"):
            val = entry[field]
            if not isinstance(val, str):
                raise StandingError(
                    "invalid_standing_roles",
                    f"{target}: [role.{role_name}].{field} must be a string",
                    exit_code=EXIT_REFUSED,
                )
            if expected_recoverable and not val.strip():
                raise StandingError(
                    "invalid_standing_roles",
                    f"{target}: recoverable [role.{role_name}].{field} must be non-empty",
                    exit_code=EXIT_REFUSED,
                )

        loaded[role_name] = StandingRole(
            name=role_name,
            title=entry["title"].strip(),
            dock=entry["dock"].strip(),
            template=entry["template"].strip(),
            ladder=entry["ladder"].strip(),
            row=entry["row"].strip(),
            recoverable=recoverable,
            instructions=entry["instructions"].strip(),
            context_target=context_target,
        )
    return loaded


def seat_for(role: str) -> str:
    """Validate a bare standing role name and return its canonical `'role:<name>'` seat."""
    if not isinstance(role, str) or role not in VALID_ROLES:
        raise StandingError(
            "unknown_role",
            f"unknown standing role {role!r}; expected one of {', '.join(VALID_ROLES)}",
            exit_code=EXIT_CLI,
        )
    return f"role:{role}"


def _open_store_and_room(
    store: Store | None,
    room: Room | None,
) -> tuple[Store, Room, bool]:
    if store is not None:
        return store, (room if room is not None else Room(store)), False
    if room is not None:
        return room.store, room, False
    opened = Store.open()
    return opened, Room(opened), True


def _close_if_owned(store: Store, owned: bool) -> None:
    if owned:
        store.close()


def _require_room_ok(answer: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(answer, Mapping) or answer.get("ok") is not True:
        err = answer.get("error") if isinstance(answer, Mapping) else None
        code = str((err or {}).get("code") or "room_error") if isinstance(err, Mapping) else "room_error"
        msg = (
            str((err or {}).get("message") or f"{label} failed")
            if isinstance(err, Mapping)
            else f"{label} returned malformed response"
        )
        raise StandingError(code, f"{label}: {msg}", exit_code=EXIT_REFUSED)
    return dict(answer)


def _iso_utc(ts: float | None) -> str:
    if ts is None:
        return "not recorded"
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_active_stand_down(
    room: Room,
    seat: str,
    latest_seat_number: int | None,
    *,
    tx: Any = None,
) -> dict[str, Any] | None:
    ans = room.standing_stand_down(seat, tx=tx)
    if not isinstance(ans, Mapping):
        raise StandingError("room_error", f"Room.standing_stand_down({seat}) returned malformed response")
    if ans.get("ok") is not True:
        err = ans.get("error") or {}
        if isinstance(err, Mapping) and err.get("code") == "not_found":
            return None
        code = str(err.get("code") or "room_error") if isinstance(err, Mapping) else "room_error"
        msg = str(err.get("message") or f"failed reading stand-down for {seat}") if isinstance(err, Mapping) else str(err)
        raise StandingError(code, f"Room.standing_stand_down({seat}): {msg}", exit_code=EXIT_REFUSED)
    sd = ans["data"]
    if latest_seat_number is not None and int(sd["seat_number"]) == int(latest_seat_number):
        return dict(sd)
    return None


def _read_deadline_info(room: Room, session_id: str, *, tx: Any = None) -> dict[str, Any] | str:
    ans = room.deadline(session_id, tx=tx)
    if not isinstance(ans, Mapping):
        raise StandingError("room_error", f"Room.deadline({session_id}) returned malformed response")
    if ans.get("ok") is not True:
        err = ans.get("error") or {}
        if isinstance(err, Mapping) and err.get("code") == "not_found":
            return "not recorded"
        code = str(err.get("code") or "room_error") if isinstance(err, Mapping) else "room_error"
        msg = str(err.get("message") or f"failed reading deadline for {session_id}") if isinstance(err, Mapping) else str(err)
        raise StandingError(code, f"Room.deadline({session_id}): {msg}", exit_code=EXIT_REFUSED)
    data = ans["data"]
    msg = data.get("message")
    wake = msg.get("wake") if isinstance(msg, Mapping) else None
    state = msg.get("state") if isinstance(msg, Mapping) else None
    until: float | None = None
    if isinstance(wake, str) and wake.startswith("at:"):
        until = state_messages._parse_wake_at(wake[3:])
    passed: bool | None = (state == "passed") if isinstance(state, str) else None
    return {
        "deadline_n": data.get("deadline_n"),
        "deadline_id": data.get("deadline_id"),
        "last_checkin_at": data.get("last_checkin_at"),
        "state": state if state is not None else "not recorded",
        "wake": wake if wake is not None else "not recorded",
        "until": until,
        "passed": passed,
    }


def _compose_seat_instructions(
    cfg: StandingRole,
    *,
    seat_number: int,
    predecessor: str | None,
    carry: str | None,
) -> str:
    lines = [
        f"You are seated as **{cfg.title}-{seat_number:03d}** ({cfg.seat}).",
        f"Dock: {cfg.dock}" + (f" · Template: {cfg.template}" if cfg.template else ""),
        f"Predecessor: {predecessor or 'none'}",
        "",
        cfg.instructions,
    ]
    if carry is not None and carry != "":
        lines.extend(["", "## From your predecessor", "", carry])
    return "\n".join(lines)


def _read_carry_source(carry_file: str) -> str:
    if not isinstance(carry_file, str) or not carry_file.strip():
        raise StandingError("invalid_argument", "--carry path must not be empty", exit_code=EXIT_CLI)
    if carry_file == "-":
        return sys.stdin.read()
    try:
        return Path(carry_file).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise StandingError(
            "invalid_argument",
            f"cannot read --carry {carry_file!r}: {exc}",
            exit_code=EXIT_CLI,
        ) from None


def _attest_job_actor(
    *,
    expected_bare_unit: str,
    required_act: str,
    env: Mapping[str, Any] | None,
) -> str:
    """Attest caller strictly as kernel-verified system unit `job:<expected_bare_unit>` with `required_act`."""
    try:
        unit_kind, bare_unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as err:
        raise StandingError(err.code, err.message, exit_code=EXIT_REFUSED) from None
    if (unit_kind, bare_unit) != ("job", expected_bare_unit):
        raise StandingError(
            "no_authority",
            f"only job:{expected_bare_unit} may run this act, got {unit_kind}:{bare_unit}",
            exit_code=EXIT_REFUSED,
        )
    unit_name = f"{expected_bare_unit}.service"
    actor_row = actors.get(unit_name)
    if actor_row is None or required_act not in actor_row["acts"]:
        raise StandingError(
            "act_not_listed",
            f"job:{expected_bare_unit} does not list {required_act!r} in config/field_ownership.toml",
            exit_code=EXIT_REFUSED,
        )
    return f"job:{expected_bare_unit}"


# ------------------------------------------------------------------ Verb 1: holder


def holder(
    role: str | None = None,
    *,
    store: Store | None = None,
    room: Room | None = None,
    roles_path: Path | None = None,
    live: bool = True,
) -> dict[str, Any]:
    """Read current standing seat holder(s), session facts, deadline, and stand-down state from Room."""
    load_standing_roles(roles_path)
    targets = [role] if role is not None else list(VALID_ROLES)
    for r in targets:
        seat_for(r)

    target_store, target_room, owned = _open_store_and_room(store, room)
    try:
        out: dict[str, dict[str, Any]] = {}
        for r in targets:
            seat = f"role:{r}"
            seat_data = _require_room_ok(target_room.seat(seat), label=f"Room.seat({seat})")["data"]
            latest_num = _require_room_ok(
                target_room.seat_latest_number(seat),
                label=f"Room.seat_latest_number({seat})",
            )["data"]["seat_number"]
            sd = _read_active_stand_down(target_room, seat, latest_num) if r in RECOVERABLE_ROLES else None
            if seat_data["status"] == "held":
                hid = str(seat_data["holder"])
                sdata = _require_room_ok(
                    target_room.session(hid, live=live),
                    label=f"Room.session({hid})",
                )["data"]
                dl = _read_deadline_info(target_room, hid)
                out[r] = {
                    "role": r,
                    "seat": seat,
                    "status": "held",
                    "holder": hid,
                    "seat_number": (
                        sdata.get("seat_number")
                        if sdata.get("seat_number") is not None
                        else seat_data.get("seat_number")
                    ),
                    "latest_seat_number": latest_num,
                    "engine": sdata.get("engine") or "not known",
                    "process": sdata.get("process") or "not known",
                    "live_state": sdata.get("live_state"),
                    "generation": sdata.get("generation"),
                    "live_context": sdata.get("live_context"),
                    "last_turn_outcome": sdata.get("last_turn_outcome"),
                    "deadline": dl,
                    "stood_down": sd is not None,
                    "stand_down": sd,
                }
            else:
                out[r] = {
                    "role": r,
                    "seat": seat,
                    "status": "no_holder",
                    "holder": None,
                    "seat_number": None,
                    "latest_seat_number": latest_num,
                    "engine": None,
                    "process": "not known",
                    "live_state": None,
                    "generation": None,
                    "live_context": None,
                    "last_turn_outcome": None,
                    "deadline": "not recorded",
                    "stood_down": sd is not None,
                    "stand_down": sd,
                }
        return out[role] if role is not None else out
    finally:
        _close_if_owned(target_store, owned)


def _format_holder_line(entry: Mapping[str, Any]) -> str:
    role = entry["role"]
    bits: list[str] = []
    if entry["status"] == "held":
        snum = entry.get("seat_number")
        num_str = f"#{snum}" if snum is not None else "#?"
        bits.append(f"held {num_str} by {entry['holder']}")
        bits.append(f"engine={entry.get('engine') or 'not known'}")
        bits.append(f"process={entry.get('process') or 'not known'}")
        if entry.get("live_state") is not None:
            bits.append(f"live_state={entry['live_state']}")
        dl = entry.get("deadline")
        if isinstance(dl, Mapping):
            dl_state = dl.get("state", "not recorded")
            dl_until = _iso_utc(dl.get("until")) if dl.get("until") is not None else dl.get("wake", "not recorded")
            dl_passed = dl.get("passed")
            passed_str = "passed" if dl_passed is True else ("not passed" if dl_passed is False else "not recorded")
            bits.append(f"deadline={dl_state} ({dl_until}; {passed_str})")
        else:
            bits.append(f"deadline={dl}")
    else:
        bits.append("unheld")
        if entry.get("latest_seat_number") is not None:
            bits.append(f"latest=#{entry['latest_seat_number']}")
    if entry.get("stood_down"):
        sd = entry.get("stand_down") or {}
        bits.append(f"stood_down(#{sd.get('seat_number')} by {sd.get('stood_down_by')})")
    return f"{role}: " + " · ".join(bits)


# ------------------------------------------------------------------ Verb 2: hand-over


# @beacon[
#   id=oc-standing@hand_over,
#   slice_labels=opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=Adopt or launch and seat the next standing holder through existing authority and handoff acts; fresh starts use the quick chooser and shared prepare_launch_inputs fields while preserving tenure, carry, outgoing-stop and M1 ownership.,
# ]
def hand_over(
    role: str,
    *,
    to: str | None = None,
    number: int | None = None,
    carry: str | None = None,
    carry_file: str | None = None,
    agent: str | None = None,
    dry_run: bool = False,
    store: Store | None = None,
    room: Room | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    roles_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    host: Any = None,
    choose_seat_fn: Callable[..., Any] | None = None,
    start_session_fn: Callable[..., str] | None = None,
    close_session_fn: Callable[..., Any] | None = None,
    stop_engine_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Seat an existing (`--to`) or freshly started session into `role:<role>` via Core I-6 case 1 or 2, closing any outgoing holder; failed starts close through the stop door with oc_standing.hand_over_failed_start provenance."""
    seat = seat_for(role)
    roles = load_standing_roles(roles_path)
    cfg = roles[role]

    try:
        caller_id = identity.session_identity(env)
    except IdentityRefused as err:
        raise StandingError(err.code, err.message, exit_code=EXIT_REFUSED) from None

    if to is not None and agent is not None:
        raise StandingError("invalid_argument", "--to cannot be combined with --agent", exit_code=EXIT_CLI)
    if carry is not None and carry_file is not None:
        raise StandingError("invalid_argument", "pass carry or carry_file, not both", exit_code=EXIT_CLI)
    carry_text = _read_carry_source(carry_file) if carry_file is not None else carry

    if number is not None:
        if type(number) is not int or number < 1:
            raise StandingError(
                "invalid_argument",
                f"--number must be a positive integer, got {number!r}",
                exit_code=EXIT_CLI,
            )

    target_store, target_room, owned = _open_store_and_room(store, room)
    try:
        seat_data = _require_room_ok(target_room.seat(seat), label=f"Room.seat({seat})")["data"]
        prior_max = _require_room_ok(
            target_room.seat_latest_number(seat),
            label=f"Room.seat_latest_number({seat})",
        )["data"]["seat_number"]

        if prior_max is None and number is None:
            raise StandingError(
                "number_required",
                f"first bind of {seat} requires --number N",
                exit_code=EXIT_REFUSED,
            )
        if prior_max is not None and number is not None:
            raise StandingError(
                "number_refused",
                f"{seat} already has seat_number {prior_max}; --number refused",
                exit_code=EXIT_REFUSED,
            )
        next_number = int(number) if prior_max is None else int(prior_max) + 1

        expect_holder = str(seat_data["holder"]) if seat_data["status"] == "held" else None
        expect_holder_engine: str | None = None
        expect_holder_generation: int | None = None
        if expect_holder is not None:
            holder_sess = _require_room_ok(
                target_room.session(expect_holder, live=False),
                label=f"Room.session({expect_holder})",
            )["data"]
            expect_holder_engine = str(holder_sess["engine"])
            expect_holder_generation = holder_sess.get("generation")

        eff_catalog = oc_seat.load_provider_catalog() if catalog is None else catalog
        ts = time.time() if now is None else float(now)
        eff_close = close_session_fn or oc_seat.stop_session
        eff_stop_engine = stop_engine_fn or oc_seat._stop_session_engine

        if to is not None:
            if not isinstance(to, str) or not to.strip():
                raise StandingError("invalid_argument", "--to session id must not be empty", exit_code=EXIT_CLI)
            target_sid = to.strip()
            target_sess = _require_room_ok(
                target_room.session(target_sid, live=False),
                label=f"Room.session({target_sid})",
            )["data"]
            engine = str(target_sess["engine"])
            try:
                background_seat_policy.check_launch(
                    backend=engine,
                    own=Classification(standing_role=seat, row=cfg.row, launcher="oc_standing.adopt"),
                )
            except BackgroundSeatError as err:
                raise StandingError(err.code, str(err), exit_code=EXIT_REFUSED) from None

            if dry_run:
                return {
                    "dry_run": True,
                    "mode": "adopt",
                    "role": role,
                    "seat": seat,
                    "session": target_sid,
                    "engine": engine,
                    "seat_number": next_number,
                    "expect_holder": expect_holder,
                }

            first_input = {
                "key": f"bind:{seat}:{next_number}",
                "kind": "steer",
                "sender": caller_id,
                "delivery": "steer",
                "record": None,
                "body": _compose_seat_instructions(
                    cfg,
                    seat_number=next_number,
                    predecessor=expect_holder,
                    carry=carry_text,
                ),
            }
            close_outgoing = bool(expect_holder is not None and expect_holder != target_sid)
            try:
                with target_store.write(seat_write_modules()) as tx:
                    seat_res = state_sessions.seat(
                        tx,
                        seat=seat,
                        session=target_sid,
                        expect_holder=expect_holder,
                        expect_holder_generation=expect_holder_generation,
                        first_input=first_input,
                        caller=caller_id,
                        env=env,
                        number=number,
                        handoff_close_outgoing=close_outgoing,
                        catalog=eff_catalog,
                        entry_point="oc_standing.hand_over_outgoing",
                        now=ts,
                    )
            except StateRefused as err:
                raise StandingError(err.code, err.message, exit_code=EXIT_REFUSED, details=err.details) from None

            if close_outgoing and expect_holder is not None and expect_holder_engine is not None:
                outgoing_receipt = seat_res.get("stop_receipt")
                if outgoing_receipt is None or outgoing_receipt["finish_mode"] == "immediate":
                    state_sessions.wait_for_no_passing(target_store, session=expect_holder)
                eff_stop_engine(
                    expect_holder_engine,
                    expect_holder,
                    expect_holder_generation,
                    host=host,
                    store=target_store,
                    stop_receipt=outgoing_receipt,
                    entry_point="oc_standing.hand_over_outgoing",
                )

            return {
                "dry_run": False,
                "mode": "adopt",
                "role": role,
                "seat": seat,
                "session": target_sid,
                "engine": engine,
                "seat_number": seat_res["seat_number"],
                "previous": seat_res["previous"],
                "seat_input": seat_res["seat_input"],
                "carries": [c["id"] for c in seat_res["carries"]],
            }

        # Fresh start (Path B): Unit 6 choose_seat -> single RB-3 backend_for -> check_launch -> Tx 1 -> Tx 2.
        chooser_role = "manager" if role == "primary" else "standing"
        eff_ladder = (cfg.ladder or None) if agent is None else None
        eff_choose = choose_seat_fn or oc_seat_posture.choose_seat
        try:
            standing_neon_allowed = background_seat_policy.neon_allowed(
                own=Classification(standing_role=seat, row=cfg.row, launcher="oc_standing.start"),
            )
        except BackgroundSeatError as err:
            raise StandingError(err.code, str(err), exit_code=EXIT_REFUSED) from None
        try:
            choice = eff_choose(
                chooser_role,
                None,
                agent,
                None,
                None,
                neon_allowed=standing_neon_allowed,
                ladder=eff_ladder,
                room=target_room,
                catalog=eff_catalog,
                prefer_quick=True,
            )
        except SeatChoiceError as err:
            raise StandingError(err.code, str(err), exit_code=EXIT_REFUSED) from None

        route_target = choice.agent or choice.model
        if not route_target:
            raise StandingError(
                "missing_model",
                f"choose_seat returned neither agent nor model for {seat}",
                exit_code=EXIT_REFUSED,
            )
        try:
            engine = oc_backend.backend_for(route_target, announce=False)
        except oc_backend.SeatError as err:
            raise StandingError(err.code or "routing_failed", str(err), exit_code=EXIT_REFUSED) from None

        try:
            background_seat_policy.check_launch(
                backend=engine,
                own=Classification(standing_role=seat, row=cfg.row, launcher="oc_standing.start"),
            )
        except BackgroundSeatError as err:
            raise StandingError(err.code, str(err), exit_code=EXIT_REFUSED) from None

        if dry_run:
            return {
                "dry_run": True,
                "mode": "start",
                "role": role,
                "seat": seat,
                "engine": engine,
                "agent": choice.agent,
                "model": choice.model,
                "variant": choice.variant,
                "ladder": choice.ladder,
                "rung": choice.rung,
                "seat_number": next_number,
                "expect_holder": expect_holder,
            }

        try:
            start_fields = oc_seat.prepare_launch_inputs(
                engine, mode="quick", agent=choice.agent,
                model=choice.model, variant=choice.variant,
            )
        except oc_backend.SeatError as err:
            raise StandingError(err.code or "launch_choice_invalid", str(err), exit_code=EXIT_REFUSED) from None

        eff_start = start_session_fn or oc_seat._start_engine_session
        try:
            s_new = eff_start(
                store=target_store,
                engine=engine,
                role=chooser_role,
                program=None,
                socket=None,
                parent=caller_id,
                model=start_fields["model"],
                requested_model=start_fields["requested_model"],
                requested_ladder=choice.ladder,
                requested_rung=choice.rung,
                variant=start_fields["variant"],
                title=f"{cfg.title}-{next_number:03d}",
                agent=start_fields["agent"],
                row=cfg.row,
                target=cfg.context_target,
                seat=seat,
                excluded_families=None,
                auto_resume_on_mail=0,
                close_on_done=0,
                caller_id=caller_id,
                env=env,
                attested_job_start=False,
                catalog=eff_catalog,
                host=host,
                cwd=start_fields["cwd"],
                system_prompt=start_fields["system_prompt"],
            )
        except (oc_backend.SeatError, StateRefused) as err:
            code = getattr(err, "code", None) or "start_failed"
            raise StandingError(code, str(err), exit_code=EXIT_REFUSED) from None

        first_input = {
            "key": f"bind:{seat}:{next_number}",
            "kind": "steer",
            "sender": caller_id,
            "delivery": "steer",
            "record": None,
            "body": _compose_seat_instructions(
                cfg,
                seat_number=next_number,
                predecessor=expect_holder,
                carry=carry_text,
            ),
        }
        close_outgoing = bool(expect_holder is not None and expect_holder != s_new)
        try:
            with target_store.write(seat_write_modules()) as tx:
                seat_res = state_sessions.seat(
                    tx,
                    seat=seat,
                    session=s_new,
                    expect_holder=expect_holder,
                    expect_holder_generation=expect_holder_generation,
                    first_input=first_input,
                    caller=caller_id,
                    env=env,
                    number=number,
                    handoff_close_outgoing=close_outgoing,
                    catalog=eff_catalog,
                    entry_point="oc_standing.hand_over_outgoing",
                    now=ts,
                )
        except StateRefused as err:
            close_note = ""
            try:
                eff_close(
                    s_new,
                    store=target_store,
                    room=target_room,
                    host=host,
                    env=env,
                    attested_actor=False,
                    entry_point="oc_standing.hand_over_failed_start",
                )
            except Exception as close_exc:  # noqa: BLE001 — surface both Tx 2 refusal and close failure
                close_note = f" (starter close of {s_new} also failed: {close_exc})"
            raise StandingError(
                err.code,
                f"{err.message}{close_note}",
                exit_code=EXIT_REFUSED,
                details={"closed_new_session": s_new, **err.details},
            ) from None

        if close_outgoing and expect_holder is not None and expect_holder_engine is not None:
            outgoing_receipt = seat_res.get("stop_receipt")
            if outgoing_receipt is None or outgoing_receipt["finish_mode"] == "immediate":
                state_sessions.wait_for_no_passing(target_store, session=expect_holder)
            eff_stop_engine(
                expect_holder_engine,
                expect_holder,
                expect_holder_generation,
                host=host,
                store=target_store,
                stop_receipt=outgoing_receipt,
                entry_point="oc_standing.hand_over_outgoing",
            )

        return {
            "dry_run": False,
            "mode": "start",
            "role": role,
            "seat": seat,
            "session": s_new,
            "engine": engine,
            "agent": start_fields["agent"],
            "model": start_fields["requested_model"],
            "seat_number": seat_res["seat_number"],
            "previous": seat_res["previous"],
            "seat_input": seat_res["seat_input"],
            "carries": [c["id"] for c in seat_res["carries"]],
        }
    finally:
        _close_if_owned(target_store, owned)


# ------------------------------------------------------------------ Verb 3: recover


# @beacon[
#   id=oc-standing@recover,
#   slice_labels=opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=The standing replacement owner: preserve stand-down tenure, ordinary stopped holders and the crash path; select quick aliases and use shared prepared launch inputs before the existing attested start/seating act (without a separate OpenCode input builder), then stop the replaced holder through the stop door with oc_standing.recover_replace provenance and close failed starters with oc_standing.recover_failed_start provenance.,
# ]
def recover(
    role: str | None = None,
    *,
    replace_holder: str | None = None,
    actor: str | None = None,
    dry_run: bool = False,
    store: Store | None = None,
    room: Room | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    roles_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    host: Any = None,
    live: bool = True,
    choose_seat_fn: Callable[..., Any] | None = None,
    start_session_fn: Callable[..., str] | None = None,
    close_session_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Recover a crashed holder, or replace the lifecycle loop's named stuck holder, carrying declared recover provenance to the stop door."""
    actor = _attest_job_actor(
        expected_bare_unit="oc-lifecycle" if actor == "job:oc-lifecycle" else "oc-standing-recover",
        required_act="seat_cutoff_replace" if actor == "job:oc-lifecycle" else "standing_recover",
        env=env,
    )
    roles = load_standing_roles(roles_path)

    if role is not None:
        seat_for(role)
        if not roles[role].recoverable:
            raise StandingError(
                "not_recoverable",
                f"role:{role} is not recoverable by {actor}",
                exit_code=EXIT_REFUSED,
            )
        targets = [role]
    else:
        targets = [r for r in RECOVERABLE_ROLES if roles[r].recoverable]

    eff_catalog = oc_seat.load_provider_catalog() if catalog is None else catalog
    eff_choose = choose_seat_fn or oc_seat_posture.choose_seat
    eff_start = start_session_fn or oc_seat._start_engine_session
    eff_close = close_session_fn or oc_seat.stop_session

    target_store, target_room, owned = _open_store_and_room(store, room)
    try:
        outcomes: list[dict[str, Any]] = []
        failed = False

        for r in targets:
            cfg = roles[r]
            seat = cfg.seat
            ts = time.time() if now is None else float(now)

            seat_data = _require_room_ok(target_room.seat(seat), label=f"Room.seat({seat})")["data"]
            latest_num = _require_room_ok(
                target_room.seat_latest_number(seat),
                label=f"Room.seat_latest_number({seat})",
            )["data"]["seat_number"]
            sd = _read_active_stand_down(target_room, seat, latest_num)

            if latest_num is None:
                outcomes.append({
                    "role": r,
                    "seat": seat,
                    "status": "refused",
                    "code": "never_seated",
                    "message": f"{seat} has never been seated; run oc.sh standing hand-over {r} --number N",
                })
                failed = True
                continue

            # The recorded standing-tenure stand-down still precedes replacement.
            if sd is not None:
                outcomes.append({
                    "role": r,
                    "seat": seat,
                    "status": "held",
                    "reason": "stood_down",
                    "seat_number": int(latest_num),
                    "stood_down_at": sd["stood_down_at"],
                    "stood_down_by": sd["stood_down_by"],
                })
                continue

            reason: str
            expect_holder: str | None
            expect_holder_generation: int | None
            if seat_data["status"] == "no_holder":
                reason = "unheld"
                expect_holder = None
                expect_holder_generation = None
            else:
                hid = str(seat_data["holder"])
                sess = _require_room_ok(
                    target_room.session(hid, live=live),
                    label=f"Room.session({hid})",
                )["data"]
                if replace_holder is not None:
                    reason = "seat_cutoff"
                    expect_holder = replace_holder
                    expect_holder_generation = sess.get("generation")
                elif sess.get("purge_state") == "purged":
                    reason = "session_deleted"
                    expect_holder = hid
                    expect_holder_generation = sess.get("generation")
                elif sess.get("ended_by_act"):
                    outcomes.append({
                        "role": r,
                        "seat": seat,
                        "status": "noop",
                        "reason": "stopped",
                        "holder": hid,
                    })
                    continue
                elif sess.get("engine") == "opencode":
                    outcomes.append({
                        "role": r,
                        "seat": seat,
                        "status": "held",
                        "reason": "not known",
                        "detail": "opencode_holder_unclosed",
                        "holder": hid,
                    })
                    continue
                elif sess.get("process") == "gone":
                    reason = "process_gone"
                    expect_holder = hid
                    expect_holder_generation = sess.get("generation")
                elif sess.get("process") == "alive":
                    outcomes.append({
                        "role": r,
                        "seat": seat,
                        "status": "noop",
                        "reason": "alive",
                        "holder": hid,
                    })
                    continue
                else:
                    outcomes.append({
                        "role": r,
                        "seat": seat,
                        "status": "held",
                        "reason": "not known",
                        "detail": f"process={sess.get('process')!r}",
                        "holder": hid,
                    })
                    continue

            next_number = int(latest_num) + 1
            if dry_run:
                outcomes.append({
                    "role": r,
                    "seat": seat,
                    "status": "would_recover",
                    "reason": reason,
                    "holder": expect_holder,
                    "next_seat_number": next_number,
                })
                continue

            try:
                standing_neon_allowed = background_seat_policy.neon_allowed(
                    own=Classification(standing_role=seat, row=cfg.row, launcher="oc_standing.start"),
                )
                choice = eff_choose(
                    "standing",
                    None,
                    None,
                    None,
                    None,
                    neon_allowed=standing_neon_allowed,
                    ladder=cfg.ladder,
                    room=target_room,
                    catalog=eff_catalog,
                    prefer_quick=True,
                )
                route_target = choice.agent or choice.model
                if not route_target:
                    raise StandingError("missing_model", f"choose_seat returned neither agent nor model for {seat}")
                engine = oc_backend.backend_for(route_target, announce=False)
                background_seat_policy.check_launch(
                    backend=engine,
                    own=Classification(standing_role=seat, row=cfg.row, launcher="oc_standing.start"),
                )
                start_fields = oc_seat.prepare_launch_inputs(
                    engine, mode="quick", agent=choice.agent,
                    model=choice.model, variant=choice.variant,
                )
                # Tx 1 (U2-P5 seating start, NO M1): records started_by_job + F5 X1 deadline:<S_new>:1.
                s_new = eff_start(
                    store=target_store,
                    engine=engine,
                    role="standing",
                    program=None,
                    socket=None,
                    parent=None,
                    model=start_fields["model"],
                    requested_model=start_fields["requested_model"],
                    requested_ladder=choice.ladder,
                    requested_rung=choice.rung,
                    variant=start_fields["variant"],
                    title=f"{cfg.title}-{next_number:03d}",
                    agent=start_fields["agent"],
                    row=cfg.row,
                    target=cfg.context_target,
                    seat=seat,
                    excluded_families=None,
                    auto_resume_on_mail=0,
                    close_on_done=0,
                    caller_id=None,
                    env=env,
                    attested_job_start=True,
                    catalog=eff_catalog,
                    host=host,
                    cwd=start_fields["cwd"],
                    system_prompt=start_fields["system_prompt"],
                )
            except (SeatChoiceError, BackgroundSeatError, oc_backend.SeatError, StateRefused, StandingError) as err:
                code = getattr(err, "code", None) or "recover_start_failed"
                outcomes.append({
                    "role": r,
                    "seat": seat,
                    "status": "refused",
                    "code": code,
                    "message": str(err),
                })
                failed = True
                continue

            # Tx 2: recheck stand-down inside BEGIN IMMEDIATE, then I-6 case 5 seat() + carries.
            try:
                with target_store.write(seat_write_modules()) as tx:
                    tx_latest = _require_room_ok(
                        target_room.seat_latest_number(seat, tx=tx),
                        label=f"Room.seat_latest_number({seat})",
                    )["data"]["seat_number"]
                    if tx_latest is None:
                        raise StateRefused(
                            "never_seated",
                            f"{seat} has never been seated; run oc.sh standing hand-over {r} --number N",
                        )
                    tx_sd = _read_active_stand_down(target_room, seat, tx_latest, tx=tx)
                    if tx_sd is not None:
                        raise StateRefused(
                            "stood_down",
                            f"{seat} seat_number {tx_latest} is stood down",
                        )
                    tx_next = int(tx_latest) + 1
                    first_input = {
                        "key": f"bind:{seat}:{tx_next}",
                        "kind": "steer",
                        "sender": actor,
                        "delivery": "steer",
                        "record": None,
                        "body": _compose_seat_instructions(
                            cfg,
                            seat_number=tx_next,
                            predecessor=expect_holder,
                            carry=None,
                        ),
                    }
                    seat_res = state_sessions.seat(
                        tx,
                        seat=seat,
                        session=s_new,
                        expect_holder=expect_holder,
                        expect_holder_generation=expect_holder_generation,
                        first_input=first_input,
                        attested_recovery=True,
                        handoff_close_outgoing=replace_holder is not None,
                        env=env,
                        catalog=eff_catalog,
                        entry_point="oc_standing.recover_handoff",
                        now=ts,
                    )
            except StateRefused as err:
                close_error: str | None = None
                try:
                    eff_close(
                        s_new,
                        store=target_store,
                        room=target_room,
                        host=host,
                        env=env,
                        attested_actor=True,
                        entry_point="oc_standing.recover_failed_start",
                    )
                except Exception as close_exc:  # noqa: BLE001 — record close failure beside Tx 2 refusal
                    close_error = str(close_exc)
                entry: dict[str, Any] = {
                    "role": r,
                    "seat": seat,
                    "status": "refused",
                    "code": err.code,
                    "message": err.message,
                    "closed_new_session": s_new,
                }
                if close_error is not None:
                    entry["close_error"] = close_error
                outcomes.append(entry)
                failed = True
                continue

            if replace_holder is not None:
                # Seating already committed the mark; the idempotent door owns the engine effect.
                oc_seat.stop_session(
                    replace_holder, store=target_store, room=target_room, host=host,
                    env=env, attested_actor=True,
                    entry_point="oc_standing.recover_replace",
                )
            # Act 2 notice after Tx 2 commits.
            seated_num = int(seat_res["seat_number"])
            iso_ts = _iso_utc(ts)
            notice_body = (
                f"{seat}: holder {expect_holder or 'none'} read {reason} at {iso_ts}; "
                f"{s_new} seated as {cfg.title}-{seated_num}"
            )
            if reason == "process_gone" and expect_holder:
                notice_body += (
                    f"; {expect_holder} is still open: its close is yours (oc.sh seat close {expect_holder})"
                )
            notice_msg, notice_created = Mail(target_store).send(
                kind="notice",
                to="role:primary",
                key=f"standing-recover:{seat}:{seated_num}",
                body=notice_body,
                delivery="steer",
                attested_actor=True,
                act="notice",
                env=env,
                now=ts,
            )
            outcomes.append({
                "role": r,
                "seat": seat,
                "status": "recovered",
                "reason": reason,
                "previous": expect_holder,
                "session": s_new,
                "engine": engine,
                "seat_number": seated_num,
                "seat_input": seat_res["seat_input"],
                "carries": [c["id"] for c in seat_res["carries"]],
                "notice_id": int(notice_msg["id"]),
                "notice_key": notice_msg["key"],
                "notice_created": bool(notice_created),
            })

        return {
            "dry_run": dry_run,
            "failed": failed,
            "outcomes": outcomes,
        }
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-standing@cmd_recover,
#   slice_labels=opc-seat-lifecycle,opc-manager,
#   kind=ast,
#   comment=CLI standing recovery delegates to the existing attested replacement owner. Preserve recorded stand-down, two-transaction start and seating, stopped-holder wakes, crash handling and the keyed primary notice.,
# ]
def cmd_recover(
    args: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    roles_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    host: Any = None,
    live: bool = True,
    choose_seat_fn: Callable[..., Any] | None = None,
    start_session_fn: Callable[..., str] | None = None,
    close_session_fn: Callable[..., Any] | None = None,
) -> int:
    """CLI boundary for `oc.sh standing recover`."""
    res = recover(
        role=args.role,
        dry_run=bool(args.dry_run),
        store=store,
        room=room,
        env=env,
        now=now,
        roles_path=roles_path,
        catalog=catalog,
        host=host,
        live=live,
        choose_seat_fn=choose_seat_fn,
        start_session_fn=start_session_fn,
        close_session_fn=close_session_fn,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for item in res["outcomes"]:
            status = item["status"]
            seat = item["seat"]
            if status == "recovered":
                print(
                    f"{seat}: recovered ({item['reason']}) -> {item['session']} "
                    f"#{item['seat_number']} (notice M-{item['notice_id']})"
                )
            elif status == "would_recover":
                print(
                    f"{seat}: would recover ({item['reason']}, holder={item['holder'] or 'none'}) "
                    f"-> #{item['next_seat_number']}"
                )
            elif status == "refused":
                print(f"{seat}: refused ({item['code']}): {item['message']}", file=sys.stderr)
            else:
                detail = f" ({item['detail']})" if item.get("detail") else ""
                print(f"{seat}: {status} · {item.get('reason', '')}{detail}")
    return EXIT_REFUSED if res["failed"] else EXIT_OK


# ------------------------------------------------------------------ Verb 4: stop


def stop(
    role: str,
    *,
    store: Store | None = None,
    room: Room | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    roles_path: Path | None = None,
    host: Any = None,
    stop_engine_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Atomically close and stand down `role:<role>` (F8 N-1), then stop its engine via I-8."""
    seat = seat_for(role)
    load_standing_roles(roles_path)
    if role not in RECOVERABLE_ROLES:
        raise StandingError(
            "cannot_stand_down_primary",
            "role:primary cannot be stood down; use oc.sh seat close <session>",
            exit_code=EXIT_REFUSED,
        )

    target_store, target_room, owned = _open_store_and_room(store, room)
    try:
        seat_data = _require_room_ok(target_room.seat(seat), label=f"Room.seat({seat})")["data"]
        if seat_data["status"] != "held" or not seat_data.get("holder"):
            raise StandingError("unheld", f"{seat} has no holder to stand down", exit_code=EXIT_UNHELD)
        holder_id = str(seat_data["holder"])

        try:
            sd_res = operations_store.stand_down_standing_seat(
                target_store,
                seat=seat,
                expected_holder=holder_id,
                env=env,
                now=now,
            )
        except StateRefused as err:
            raise StandingError(err.code, err.message, exit_code=EXIT_REFUSED, details=err.details) from None

        sess_data = _require_room_ok(
            target_room.session(holder_id, live=False),
            label=f"Room.session({holder_id})",
        )["data"]
        engine = str(sess_data["engine"])
        generation = sess_data.get("generation")

        close_receipt = sd_res["close"].get("stop_receipt")
        if close_receipt is None or close_receipt["finish_mode"] == "immediate":
            state_sessions.wait_for_no_passing(target_store, session=holder_id)
        eff_stop = stop_engine_fn or oc_seat._stop_session_engine
        eff_stop(
            engine,
            holder_id,
            generation,
            host=host,
            store=target_store,
            stop_receipt=close_receipt,
            entry_point="oc_standing.stop",
        )

        return {
            "role": role,
            "seat": seat,
            "holder": holder_id,
            "seat_number": sd_res["seat_number"],
            "engine": engine,
            "generation": generation,
            "close": sd_res["close"],
            "stand_down": sd_res["stand_down"],
        }
    finally:
        _close_if_owned(target_store, owned)


# ------------------------------------------------------------------ Verb 5: wait-on


def waits_line(marks: Sequence[Mapping[str, Any]]) -> str:
    """Format active `operations.program_waits` rows in one line (`oc.sh managers` and `standing wait-on`)."""
    if not marks:
        return 'Dan waits on: no program (oc.sh standing wait-on "[ap:PROG]" marks one)'
    rendered = " · ".join(
        f"{m['program']} (since {_iso_utc(m.get('waited_on_at'))})"
        for m in marks
    )
    return f"Dan waits on: {rendered} (at-once delivery deferred)"


def _list_all_program_waits(room: Room) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        ans = _require_room_ok(
            room.program_waits(limit=200, cursor=cursor),
            label="Room.program_waits",
        )
        items.extend(ans.get("items") or [])
        if not ans.get("has_more"):
            break
        next_cursor = ans.get("next_cursor")
        if not next_cursor:
            raise StandingError(
                "room_error",
                "Room.program_waits signalled has_more without next_cursor",
                exit_code=EXIT_REFUSED,
            )
        cursor = str(next_cursor)
    return items


# @beacon[
#   id=oc-standing@wait_on,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Primary-only Dan-waits-on client over O0 operations.set_program_wait / clear_program_wait and keyset-paged Room.program_waits (F8 N-2); preserved across lead done-stop (X5) and non-primary auto/lead seals so role:inbox sees it at the 5-min X14 boundary, cleared only by role:primary --clear or role:primary/app:* X7 seal while at-once delivery stays deferred.,
# ]
def wait_on(
    program: str | None = None,
    *,
    clear: bool = False,
    store: Store | None = None,
    room: Room | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Set, clear, or list active `operations.program_waits` declarations (`role:primary` only for writes)."""
    if clear and not program:
        raise StandingError(
            "invalid_argument",
            '--clear requires a program handle: oc.sh standing wait-on "[ap:PROG]" --clear',
            exit_code=EXIT_CLI,
        )

    target_store, target_room, owned = _open_store_and_room(store, room)
    try:
        action: dict[str, Any] | None = None
        op = "list"
        if program and clear:
            try:
                action = operations_store.clear_program_wait(
                    target_store,
                    program=program,
                    env=env,
                    now=now,
                )
            except StateRefused as err:
                raise StandingError(err.code, err.message, exit_code=EXIT_REFUSED, details=err.details) from None
            op = "cleared"
        elif program:
            try:
                action = operations_store.set_program_wait(
                    target_store,
                    program=program,
                    env=env,
                    now=now,
                )
            except StateRefused as err:
                raise StandingError(err.code, err.message, exit_code=EXIT_REFUSED, details=err.details) from None
            op = "set"

        waits = _list_all_program_waits(target_room)
        return {
            "operation": op,
            "action": action,
            "waits": waits,
        }
    finally:
        _close_if_owned(target_store, owned)


# ------------------------------------------------------------------ Verb 6: check-in


def check_in(
    *,
    role: str = "inbox",
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Send one scheduled check-in notice (`role:inbox` as `job:oc-check-in` or `role:allocator` as `job:oc-allocator-check-in`)."""
    if role not in _CHECK_IN_TARGETS:
        raise StandingError(
            "invalid_argument",
            f"unsupported check-in role {role!r}; expected one of {', '.join(_CHECK_IN_TARGETS)}",
            exit_code=EXIT_CLI,
        )
    expected_unit, target_seat, key_prefix, body_text = _CHECK_IN_TARGETS[role]
    eff_env = os.environ if env is None else env
    _attest_job_actor(
        expected_bare_unit=expected_unit,
        required_act="notice",
        env=eff_env,
    )
    raw_inv = eff_env.get("INVOCATION_ID")
    if not isinstance(raw_inv, str) or not raw_inv.strip():
        raise StandingError(
            "missing_invocation_id",
            "oc.sh standing check-in requires systemd INVOCATION_ID",
            exit_code=EXIT_REFUSED,
        )
    inv = raw_inv.strip()
    ts = time.time() if now is None else float(now)

    target_store, _target_room, owned = _open_store_and_room(store, None)
    try:
        try:
            msg, created = Mail(target_store).send(
                kind="notice",
                to=target_seat,
                key=f"{key_prefix}:{inv}",
                body=body_text,
                delivery="steer",
                attested_actor=True,
                act="notice",
                env=eff_env,
                now=ts,
            )
        except (StateRefused, InvalidEnvelope) as err:
            code = getattr(err, "code", None) or "send_failed"
            raise StandingError(code, str(err), exit_code=EXIT_REFUSED) from None
        return {
            "id": int(msg["id"]),
            "key": msg["key"],
            "to": msg["to"],
            "state": msg["state"],
            "wake": msg["wake"],
            "created": bool(created),
            "invocation_id": inv,
        }
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-standing@cmd_check_in,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=CLI handler for `oc.sh standing check-in [--role inbox|allocator]` (kernel-attested job:oc-check-in for role:inbox, job:oc-allocator-check-in for role:allocator): requires INVOCATION_ID and sends one keyed notice through core Mail.send on schedule alone with zero holder, turn, or lateness reads.,
# ]
def cmd_check_in(
    args: argparse.Namespace,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> int:
    """CLI boundary for `oc.sh standing check-in`."""
    res = check_in(role=getattr(args, "role", "inbox"), store=store, env=env, now=now)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        verb = "sent" if res["created"] else "already recorded"
        print(f"check-in {verb}: M-{res['id']} ({res['key']}) -> {res['to']} [{res['wake']}]")
    return EXIT_OK


# ------------------------------------------------------------------ CLI parser & main


def build_parser() -> argparse.ArgumentParser:
    """Build the strict 6-verb CLI parser for `oc.sh standing`."""
    parser = argparse.ArgumentParser(
        prog="oc.sh standing",
        description="Destination 2 standing-seat client (holder, hand-over, recover, stop, wait-on, check-in).",
    )
    verbs = parser.add_subparsers(dest="verb", required=True)

    p_holder = verbs.add_parser("holder", help="show current standing seat holder(s), deadline, and stand-down facts")
    p_holder.add_argument("role", nargs="?", help="optional bare role (primary, inbox, desk, allocator)")
    p_holder.add_argument("--json", action="store_true", help="emit JSON")

    p_hand = verbs.add_parser("hand-over", help="seat an existing or freshly started session into a standing role")
    p_hand.add_argument("role", help="bare role (primary, inbox, desk, allocator)")
    p_hand.add_argument("--to", help="adopt this existing session id instead of starting a new session")
    p_hand.add_argument("--number", type=int, default=None, help="initial seat_number (first bind only)")
    p_hand.add_argument("--carry", help="predecessor carry note file path (or '-' for stdin)")
    p_hand.add_argument("--agent", help="explicit seat agent for a fresh start (cannot combine with --to)")
    p_hand.add_argument("--dry-run", action="store_true", help="validate and print plan without writing or starting")
    p_hand.add_argument("--json", action="store_true", help="emit JSON")

    p_rec = verbs.add_parser("recover", help="recover eligible standing seats (sole owner: job:oc-standing-recover)")
    p_rec.add_argument("--role", default=None, help="optional single recoverable role (inbox, desk, allocator)")
    p_rec.add_argument("--dry-run", action="store_true", help="evaluate predicate without starting or writing")
    p_rec.add_argument("--json", action="store_true", help="emit JSON")

    p_stop = verbs.add_parser("stop", help="close holder and record seat_number-scoped stand-down")
    p_stop.add_argument("role", help="recoverable bare role (inbox, desk, allocator)")
    p_stop.add_argument("--json", action="store_true", help="emit JSON")

    p_wait = verbs.add_parser("wait-on", help="set, clear, or list Dan-waits-on program marks (role:primary writes)")
    p_wait.add_argument("program", nargs="?", help="program root handle ([ap:PROG])")
    p_wait.add_argument("--clear", action="store_true", help="clear the mark for PROGRAM")
    p_wait.add_argument("--json", action="store_true", help="emit JSON")

    p_ci = verbs.add_parser("check-in", help="send one scheduled check-in notice to role:inbox or role:allocator")
    p_ci.add_argument(
        "--role",
        choices=("inbox", "allocator"),
        default="inbox",
        help="target standing role (default: inbox; inbox uses job:oc-check-in, allocator uses job:oc-allocator-check-in)",
    )
    p_ci.add_argument("--json", action="store_true", help="emit JSON")

    return parser


# @beacon[
#   id=oc-standing@main,
#   slice_labels=opc-allocator-agent,opc-engine,opc-manager,
#   kind=ast,
#   comment=CLI entrypoint for Destination 2 `oc.sh standing` strictly implementing its 6 kept verbs (holder, hand-over, recover, stop, wait-on, check-in) over Room, Core sessions/messages, O0 operations writers, F5 deadlines, Unit 6 seat choice/background_seat_policy, and U2-P5 start/close with zero cut verbs, zero prefix sniffing, and zero live-path defaults.,
# ]
def main(
    argv: list[str] | None = None,
    *,
    store: Store | None = None,
    room: Room | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    roles_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    host: Any = None,
    live: bool = True,
    choose_seat_fn: Callable[..., Any] | None = None,
    start_session_fn: Callable[..., str] | None = None,
    close_session_fn: Callable[..., Any] | None = None,
    stop_engine_fn: Callable[..., Any] | None = None,
) -> int:
    """Run the `oc.sh standing` CLI and return its process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.verb == "holder":
            res = holder(
                args.role,
                store=store,
                room=room,
                roles_path=roles_path,
                live=live,
            )
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            elif args.role is not None:
                print(_format_holder_line(res))
            else:
                for role_name in VALID_ROLES:
                    print(_format_holder_line(res[role_name]))
            if args.role is not None and res["status"] == "no_holder":
                return EXIT_UNHELD
            return EXIT_OK

        if args.verb == "hand-over":
            res = hand_over(
                args.role,
                to=args.to,
                number=args.number,
                carry_file=args.carry,
                agent=args.agent,
                dry_run=bool(args.dry_run),
                store=store,
                room=room,
                env=env,
                now=now,
                roles_path=roles_path,
                catalog=catalog,
                host=host,
                choose_seat_fn=choose_seat_fn,
                start_session_fn=start_session_fn,
                close_session_fn=close_session_fn,
                stop_engine_fn=stop_engine_fn,
            )
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            elif res["dry_run"]:
                target_desc = res.get("session") or f"new {res['engine']} seat ({res.get('agent') or res.get('model')})"
                print(
                    f"{res['seat']}: would hand over from {res['expect_holder'] or 'none'} "
                    f"to {target_desc} as #{res['seat_number']}"
                )
            else:
                print(
                    f"{res['seat']}: seated {res['session']} as #{res['seat_number']} "
                    f"(previous={res['previous'] or 'none'}, input=M-{res['seat_input']})"
                )
            return EXIT_OK

        if args.verb == "recover":
            return cmd_recover(
                args,
                store=store,
                room=room,
                env=env,
                now=now,
                roles_path=roles_path,
                catalog=catalog,
                host=host,
                live=live,
                choose_seat_fn=choose_seat_fn,
                start_session_fn=start_session_fn,
                close_session_fn=close_session_fn,
            )

        if args.verb == "stop":
            res = stop(
                args.role,
                store=store,
                room=room,
                env=env,
                now=now,
                roles_path=roles_path,
                host=host,
                stop_engine_fn=stop_engine_fn,
            )
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(
                    f"{res['seat']}: stood down {res['holder']} (#{res['seat_number']}); "
                    "recovery held until next seating"
                )
            return EXIT_OK

        if args.verb == "wait-on":
            res = wait_on(
                args.program,
                clear=bool(args.clear),
                store=store,
                room=room,
                env=env,
                now=now,
            )
            if args.json:
                print(json.dumps(res["waits"], ensure_ascii=False, indent=2))
            else:
                if res["operation"] == "cleared" and res["action"] is not None:
                    act = res["action"]
                    state_txt = "no longer waited on" if act["cleared"] else "was not waited on"
                    print(f"{act['program']}: {state_txt}")
                elif res["operation"] == "set" and res["action"] is not None:
                    act = res["action"]
                    print(f"{act['program']}: marked waited-on (at-once delivery deferred)")
                print(waits_line(res["waits"]))
            return EXIT_OK

        if args.verb == "check-in":
            return cmd_check_in(args, store=store, env=env, now=now)

        raise StandingError("unknown_verb", f"unknown verb {args.verb!r}", exit_code=EXIT_CLI)
    except StaleBuildError as exc:
        print(f"oc.sh standing {args.verb}: stale_build: {exc}", file=sys.stderr)
        return EXIT_STALE_BUILD
    except StandingError as exc:
        print(f"oc.sh standing {args.verb}: {exc}", file=sys.stderr)
        return exc.exit_code
    except (
        StateRefused,
        IdentityRefused,
        BackgroundSeatError,
        SeatChoiceError,
        oc_backend.SeatError,
        InvalidEnvelope,
        StoreError,
    ) as exc:
        print(f"oc.sh standing {args.verb}: {exc}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
