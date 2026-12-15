"""Owned native Claude fork-base cache warming on the one store (`warm_bases` + Room + Mail.send).

Rebuilt for Destination 2 Unit 3 checkpoint 3f (U3-P12, Design §5.8 locked rev 18 steps 1-2):
- Retention records live strictly in `engine.sqlite3` (`warm_bases` under `Store.write("warm")`),
  written by I-3 attested callers in `arm`, `release`, and `register_start`.
- Every read (`tick_one`, `tick`, `status`, `program_stop`) goes strictly through `Room`.
- `tick_one` sends one keyed notice through `Mail.send` (`sender='job:oc-base-warm'`,
  `delivery='queue'`, `wake='now'`, `act='warm_prompt'`, zero supersedes) with no host calls,
  no private files or locks, and no idle/parent-login/quota gates.
- `install` writes a system unit under `/etc/systemd/system` with explicit `User=`,
  `Environment=HOME=...`, and `Environment=PATH=...` (derived from OS passwd + `native_surface`)
  and carries systemd's default oneshot start behavior (no start deadline).
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
import math
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time
from typing import Any

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import native_surface  # noqa: E402
from published_source import stable_entry  # noqa: E402
from engine import identity  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.state import sessions as state_sessions  # noqa: E402
from engine.store import Store, StoreError  # noqa: E402
from engine.warm.schema import ensure as ensure_warm  # noqa: E402

INTERVAL = 50 * 60
MAX_AGE = 8 * 60 * 60
UNIT = "oc-base-warm"
SENDER = "job:oc-base-warm"
PROMPT = (
    "Cache maintenance from job:oc-base-warm: if this is your only input, "
    "reply OK and end your turn; otherwise ignore this line."
)
SYSTEMD_UNIT_DIR = Path("/etc/systemd/system")


def _require_session_id(session_id: Any) -> str:
    if not isinstance(session_id, str) or not session_id.strip() or any(ch.isspace() for ch in session_id):
        raise ValueError(f"session id must be a non-empty string without whitespace, got {session_id!r}")
    return session_id


def _require_max_age(max_age: Any) -> float:
    if isinstance(max_age, bool) or not isinstance(max_age, (int, float)):
        raise ValueError(f"max_age must be a finite positive number of seconds, got {max_age!r}")
    value = float(max_age)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"max_age must be a finite positive number of seconds, got {max_age!r}")
    return value


def _require_now(now: Any) -> float:
    if now is None:
        return time.time()
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise ValueError(f"now must be a finite number, got {now!r}")
    value = float(now)
    if not math.isfinite(value):
        raise ValueError(f"now must be a finite number, got {now!r}")
    return value


def _room_ok(answer: dict[str, Any], *, context: str) -> dict[str, Any]:
    if not answer.get("ok"):
        err = answer.get("error") or {}
        code = err.get("code") or answer.get("code") or "unknown_coverage"
        msg = err.get("message") or answer.get("message") or f"{context} failed"
        raise StateRefused(code, f"{context}: {msg}")
    return answer


def _require_claude_session(room: Room, session_id: str, *, tx: Any, require_open: bool) -> dict[str, Any]:
    sid = _require_session_id(session_id)
    ans = room.session(sid, tx=tx, live=False)
    if not ans.get("ok"):
        err = ans.get("error") or {}
        raise StateRefused(err.get("code") or "unknown_coverage", err.get("message") or f"session {sid!r} unavailable")
    row = ans["data"]
    if row.get("engine") != "claude":
        raise StateRefused(
            "wrong_engine",
            f"base_warm accepts only Claude sessions; {sid} has engine {row.get('engine')!r}",
        )
    if require_open and row.get("close_requested_at") is not None:
        raise StateRefused("close_requested", f"session {sid} has close_requested_at recorded")
    return row


def _read_warm_row(room: Room, session_id: str, *, tx: Any = None) -> dict[str, Any] | None:
    ans = _room_ok(room.warm_bases(session=session_id, tx=tx), context=f"Room.warm_bases({session_id})")
    items = ans["items"]
    return items[0] if items else None


# @beacon[
#   id=oc-base-warm@arm,
#   slice_labels=opc-host-store,opc-claude-seats,
#   kind=ast,
#   comment=Explicitly arm one open Claude session in warm_bases under Store.write('warm') after check_caller identity verification and Room.session(live=False) validation: upserts max_age, until=now+max_age, and set_by while clearing released_at and released_by (the sole re-entry after release).,
# ]
def arm(
    session_id: str,
    *,
    max_age: float = MAX_AGE,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Arm one open Claude session in `warm_bases`, clearing any earlier release."""
    sid = _require_session_id(session_id)
    age = _require_max_age(max_age)
    ts = _require_now(now)
    owned = store is None
    active_store = Store.open() if owned else store
    try:
        ensure_warm(active_store)
        room = Room.over(active_store)
        with active_store.write("warm") as tx:
            caller = state_sessions.check_caller(tx, None, env)
            _require_claude_session(room, sid, tx=tx, require_open=True)
            until = ts + age
            tx.execute(
                """INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by)
                   VALUES (?, ?, ?, ?, NULL, NULL)
                   ON CONFLICT(session) DO UPDATE SET
                       max_age = excluded.max_age,
                       until = excluded.until,
                       set_by = excluded.set_by,
                       released_at = NULL,
                       released_by = NULL""",
                (sid, age, until, caller["id"]),
            )
            row = _read_warm_row(room, sid, tx=tx)
            assert row is not None
            return row
    finally:
        if owned:
            active_store.close()


# @beacon[
#   id=oc-base-warm@release,
#   slice_labels=opc-host-store,opc-claude-seats,
#   kind=ast,
#   comment=Durably release one Claude session (open or close-requested) in warm_bases under Store.write('warm') after check_caller identity verification: inserts a legal release-only row with null max_age/until/set_by when none exists or updates only released_at and released_by on conflict, surviving register_start until an explicit arm.,
# ]
def release(
    session_id: str,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Durably mark one Claude session released in `warm_bases` until an explicit `arm`."""
    sid = _require_session_id(session_id)
    ts = _require_now(now)
    owned = store is None
    active_store = Store.open() if owned else store
    try:
        ensure_warm(active_store)
        room = Room.over(active_store)
        with active_store.write("warm") as tx:
            caller = state_sessions.check_caller(tx, None, env)
            _require_claude_session(room, sid, tx=tx, require_open=False)
            tx.execute(
                """INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by)
                   VALUES (?, NULL, NULL, NULL, ?, ?)
                   ON CONFLICT(session) DO UPDATE SET
                       released_at = excluded.released_at,
                       released_by = excluded.released_by""",
                (sid, ts, caller["id"]),
            )
            row = _read_warm_row(room, sid, tx=tx)
            assert row is not None
            return row
    finally:
        if owned:
            active_store.close()


# @beacon[
#   id=oc-base-warm@register_start,
#   slice_labels=opc-host-store,opc-claude-seats,
#   kind=ast,
#   comment=Post-start warm_bases writer for pre-pass starts (new session) and non-Manager forks (source session; ignores compatibility host/program/owner arguments): checks caller session identity (no_identity prints a notice and writes nothing; other refusals propagate), validates an open Claude target via Room.session(live=False), and applies a CAS upsert WHERE released_at IS NULL preserving prior max_age.,
# ]
def register_start(
    host: Any,
    eid: str,
    *,
    fork_from: str | None = None,
    labels: Mapping[str, Any] | None = None,
    program: str | None = None,
    owner: str | None = None,
    out=print,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Record a warm horizon in `warm_bases` after a pre-pass or non-Manager fork start."""
    del host, program, owner  # Accepted for caller signature compatibility; never polled or copied.
    if labels is not None and not isinstance(labels, Mapping):
        raise ValueError(f"labels must be a mapping or None, got {type(labels).__name__}")
    labels_map = labels or {}
    is_pre_pass = bool(labels_map.get("pre_pass"))
    is_non_mgr_fork = bool(fork_from) and labels_map.get("fork_source") != "manager"
    if not is_pre_pass and not is_non_mgr_fork:
        return None

    target = _require_session_id(fork_from if is_non_mgr_fork else eid)
    ts = _require_now(now)
    check_env = os.environ if env is None else env

    try:
        identity.session_identity(check_env)
    except identity.IdentityRefused as err:
        if err.code == "no_identity":
            out(f"warm base not recorded for {target}: caller has no session identity (no_identity)")
            return None
        raise StateRefused(err.code, err.message) from None

    owned = store is None
    active_store = Store.open() if owned else store
    try:
        ensure_warm(active_store)
        room = Room.over(active_store)
        with active_store.write("warm") as tx:
            caller = state_sessions.check_caller(tx, None, check_env)
            _require_claude_session(room, target, tx=tx, require_open=True)
            default_age = float(MAX_AGE)
            tx.execute(
                """INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by)
                   VALUES (?, ?, ?, ?, NULL, NULL)
                   ON CONFLICT(session) DO UPDATE SET
                       until = ? + COALESCE(warm_bases.max_age, ?),
                       max_age = COALESCE(warm_bases.max_age, ?),
                       set_by = excluded.set_by
                   WHERE warm_bases.released_at IS NULL""",
                (target, default_age, ts + default_age, caller["id"], ts, default_age, default_age),
            )
            row = _read_warm_row(room, target, tx=tx)
            assert row is not None
        if row.get("released_at") is None:
            out(
                f"♨️ fork base retained: {target} · every 50 min · "
                f"release with oc.sh base_warm release {target}"
            )
        return row
    finally:
        if owned:
            active_store.close()


def program_stop(program: str | None, *, room: Room) -> tuple[bool, str | None]:
    """Read `Room.program`'s `lifecycle` only: `sealed` stops warming; not recorded keeps it and says so."""
    if not program:
        return False, None
    ans = room.program(program, live=False)
    if ans.get("ok"):
        lifecycle = ans["data"].get("lifecycle")
        if lifecycle == "sealed":
            return True, "program is sealed"
        if lifecycle is None:
            return False, "program lifecycle not recorded; kept"
        return False, None
    err = ans.get("error") or {}
    code = err.get("code") or ans.get("code")
    if code == "not_found":
        return False, "program not recorded; kept"
    raise StateRefused(code or "unknown_coverage", err.get("message") or f"Room.program({program!r}) failed")


def _evaluate_session(room: Room, session_id: str, *, now: float) -> dict[str, Any]:
    """Evaluate retention and due state for `session_id` strictly via Room (Design §5.8 rev 18 steps 1-2)."""
    sid = _require_session_id(session_id)
    wb = _read_warm_row(room, sid)
    s_ans = room.session(sid, live=False)
    if not s_ans.get("ok"):
        err = s_ans.get("error") or {}
        code = err.get("code") or s_ans.get("code")
        if code == "not_found":
            return {
                "session": sid,
                "program": None,
                "has_warm_row": wb is not None,
                "retained": False,
                "due": False,
                "reason": "session not found",
                "due_reason": "session not found",
                "program_note": None,
                "waits": 0,
                "until": wb["until"] if wb is not None else None,
                "max_age": wb["max_age"] if wb is not None else None,
                "set_by": wb["set_by"] if wb is not None else None,
                "released_at": wb["released_at"] if wb is not None else None,
                "released_by": wb["released_by"] if wb is not None else None,
                "last_warm_at": None,
                "last_warm_id": 0,
                "last_warm_state": None,
            }
        raise StateRefused(code or "unknown_coverage", err.get("message") or f"Room.session({sid!r}) failed")

    sess = s_ans["data"]
    program = sess.get("program")
    if sess.get("engine") != "claude":
        reason = f"not a Claude session ({sess.get('engine')})"
        return {
            "session": sid,
            "program": program,
            "has_warm_row": wb is not None,
            "retained": False,
            "due": False,
            "reason": reason,
            "due_reason": reason,
            "program_note": None,
            "waits": 0,
            "until": wb["until"] if wb is not None else None,
            "max_age": wb["max_age"] if wb is not None else None,
            "set_by": wb["set_by"] if wb is not None else None,
            "released_at": wb["released_at"] if wb is not None else None,
            "released_by": wb["released_by"] if wb is not None else None,
            "last_warm_at": None,
            "last_warm_id": 0,
            "last_warm_state": None,
        }

    seat = sess.get("seat")
    if sess.get("holds_seat") and isinstance(seat, str) and seat.startswith("program:"):
        rings_ans = _room_ok(
            room.messages(to=seat, kind="ring", state="waiting"),
            context=f"Room.messages(to={seat}, kind='ring', state='waiting')",
        )
        waits_count = len(rings_ans["items"])
    else:
        waits_count = 0

    w_wait = _room_ok(
        room.messages(to=sid, sender=SENDER, state="waiting"),
        context=f"Room.messages(to={sid}, sender={SENDER}, state='waiting')",
    )["items"]
    w_pass = _room_ok(
        room.messages(to=sid, sender=SENDER, state="passing"),
        context=f"Room.messages(to={sid}, sender={SENDER}, state='passing')",
    )["items"]
    w_newest_items = _room_ok(
        room.messages(to=sid, sender=SENDER, newest=True),
        context=f"Room.messages(to={sid}, sender={SENDER}, newest=True)",
    )["items"]
    newest_warm = w_newest_items[0] if w_newest_items else None
    prev_id = int(newest_warm["id"]) if newest_warm is not None else 0
    last_warm_at = float(newest_warm["created_at"]) if newest_warm is not None else None
    last_warm_state = newest_warm["state"] if newest_warm is not None else None

    program_stopped, program_note = program_stop(program, room=room)
    horizon_active = wb is not None and wb.get("until") is not None and float(wb["until"]) > now

    if sess.get("close_requested_at") is not None:
        retained = False
        reason = "close requested"
    elif program_stopped:
        retained = False
        reason = program_note or "program is sealed"
    elif wb is not None and wb.get("released_at") is not None:
        retained = False
        reason = "released"
    elif horizon_active or waits_count > 0:
        retained = True
        if horizon_active and waits_count > 0:
            reason = "retained for horizon and waiting ring"
        elif horizon_active:
            reason = "retained for horizon"
        else:
            reason = "retained for waiting ring"
    else:
        retained = False
        reason = "horizon expired" if (wb is not None and wb.get("until") is not None) else "not retained"

    if not retained:
        due = False
        due_reason = reason
    elif w_wait or w_pass:
        due = False
        due_reason = "warm message already waiting or passing"
    elif last_warm_at is not None and (now - last_warm_at) < INTERVAL:
        due = False
        due_reason = "warm prompt created within 50m"
    else:
        due = True
        due_reason = "due"

    return {
        "session": sid,
        "program": program,
        "has_warm_row": wb is not None,
        "retained": retained,
        "due": due,
        "reason": reason,
        "due_reason": due_reason,
        "program_note": program_note,
        "waits": waits_count,
        "until": wb["until"] if wb is not None else None,
        "max_age": wb["max_age"] if wb is not None else None,
        "set_by": wb["set_by"] if wb is not None else None,
        "released_at": wb["released_at"] if wb is not None else None,
        "released_by": wb["released_by"] if wb is not None else None,
        "last_warm_at": last_warm_at,
        "last_warm_id": prev_id,
        "last_warm_state": last_warm_state,
    }


# @beacon[
#   id=oc-base-warm@tick_one,
#   slice_labels=opc-host-store,opc-claude-seats,
#   kind=ast,
#   comment=Evaluate one Claude session strictly through Room (warm_bases, Room.session live=False, Room.program lifecycle where only sealed stops, waiting rings on held program: seat, and job:oc-base-warm messages; does not read sessions.context_at) and when due (retained, no waiting/passing warm notice, and newest warm created_at absent or >= 50 min old) send one keyed Mail.send notice (sender=job:oc-base-warm, delivery='queue', wake='now', key='warm:<S>:<prev_id>', attested_actor=True, act='warm_prompt') with zero supersedes and zero host calls; tick() enumerates Room.warm_bases() union Claude Room.seat_holders(prefix='program:').,
# ]
def tick_one(
    session_id: str,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    out=print,
) -> dict[str, Any]:
    """Evaluate one session via Room and queue at most one keyed warm notice via `Mail.send`."""
    sid = _require_session_id(session_id)
    ts = _require_now(now)
    owned = store is None
    active_store = Store.open() if owned else store
    try:
        room = Room.over(active_store)
        info = _evaluate_session(room, sid, now=ts)
        if info["program_note"] and info["retained"]:
            out(f"{sid} · {info['program_note']}")
        if not info["due"]:
            return {
                **info,
                "sent": False,
                "created": False,
                "message_id": None,
                "message_key": None,
            }

        key = f"warm:{sid}:{info['last_warm_id']}"
        msg, created = Mail(active_store).send(
            kind="notice",
            body=PROMPT,
            key=key,
            to=sid,
            delivery="queue",
            wake="now",
            attested_actor=True,
            act="warm_prompt",
            env=env,
            now=ts,
        )
        return {
            **info,
            "sent": True,
            "created": created,
            "message_id": msg["id"],
            "message_key": msg["key"],
            "reason": "warm prompt queued" if created else "warm prompt already keyed",
        }
    finally:
        if owned:
            active_store.close()


def _candidate_sessions(room: Room) -> list[str]:
    wb_rows = _room_ok(room.warm_bases(), context="Room.warm_bases()")["items"]
    seat_rows = _room_ok(room.seat_holders(prefix="program:"), context="Room.seat_holders(program:)")["items"]
    ids = {row["session"] for row in wb_rows}
    for holder in seat_rows:
        if holder.get("engine") == "claude":
            ids.add(holder["holder"])
    return sorted(ids)


def tick(
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    out=print,
) -> list[dict[str, Any]]:
    """Run one deterministic warm pass over all `warm_bases` rows and Claude `program:` seat holders."""
    ts = _require_now(now)
    owned = store is None
    active_store = Store.open() if owned else store
    try:
        room = Room.over(active_store)
        results: list[dict[str, Any]] = []
        for sid in _candidate_sessions(room):
            row = tick_one(sid, store=active_store, env=env, now=ts, out=out)
            results.append(row)
            out(f"{row['session']} · {row['reason']}")
        return results
    finally:
        if owned:
            active_store.close()


def status(*, store: Store | None = None, now: float | None = None) -> list[dict[str, Any]]:
    """Read current retained and stored `warm_bases` rows strictly through Room."""
    ts = _require_now(now)
    owned = store is None
    active_store = Store.reader() if owned else store
    try:
        room = Room.over(active_store)
        rows: list[dict[str, Any]] = []
        for sid in _candidate_sessions(room):
            info = _evaluate_session(room, sid, now=ts)
            if info["has_warm_row"] or info["retained"]:
                rows.append(info)
        return rows
    finally:
        if owned:
            active_store.close()


def _resolve_unit_identity(
    *,
    user: str | None = None,
    home: str | None = None,
    base_posix_path: Sequence[str] | None = None,
) -> tuple[str, str, str]:
    """Resolve `User=`, `HOME=`, and `PATH=` fail-closed from OS passwd and `native_surface.path_config()`."""
    pw_entry = None
    if user is None or home is None:
        try:
            pw_entry = pwd.getpwuid(os.getuid())
        except (KeyError, OSError) as exc:
            raise RuntimeError(f"cannot read OS passwd entry for uid {os.getuid()}: {exc}") from exc

    eff_user = pw_entry.pw_name if user is None else user
    if not isinstance(eff_user, str) or not eff_user.strip() or any(ch.isspace() for ch in eff_user):
        raise ValueError(f"invalid systemd unit user: {eff_user!r}")

    eff_home = pw_entry.pw_dir if home is None else home
    if (
        not isinstance(eff_home, str)
        or not eff_home.strip()
        or eff_home != eff_home.strip()
        or not eff_home.startswith("/")
        or any(ch in ("\n", "\r") for ch in eff_home)
    ):
        raise ValueError(f"invalid systemd unit HOME: {eff_home!r}")

    if base_posix_path is None:
        raw_posix = native_surface.path_config()["base_posix_path"]
    else:
        raw_posix = tuple(base_posix_path)
    if not raw_posix:
        raise ValueError("base_posix_path must be a non-empty sequence of absolute POSIX paths")
    for entry in raw_posix:
        if (
            not isinstance(entry, str)
            or not entry.strip()
            or entry != entry.strip()
            or not entry.startswith("/")
            or any(ch in ("\n", "\r", os.pathsep) for ch in entry)
        ):
            raise ValueError(f"invalid POSIX PATH entry: {entry!r}")

    ordered: list[str] = []
    for part in (f"{eff_home}/.local/bin", f"{eff_home}/.opencode/bin", *raw_posix):
        if part not in ordered:
            ordered.append(part)
    return eff_user, eff_home, os.pathsep.join(ordered)


# @beacon[
#   id=oc-base-warm@install,
#   slice_labels=opc-host-store,opc-claude-seats,
#   kind=ast,
#   comment=Install or disable the oc-base-warm system unit under /etc/systemd/system with explicit User=, Environment=HOME=..., Environment=PATH=... (derived from OS passwd + native_surface base_posix_path) and systemd default oneshot start behavior (no start deadline); disabling leaves warm_bases rows untouched.,
# ]
def install(
    *,
    enabled: bool = True,
    run=subprocess.run,
    unit_dir: Path | None = None,
    user: str | None = None,
    home: str | None = None,
    base_posix_path: Sequence[str] | None = None,
) -> None:
    """Install and enable, or disable, the `oc-base-warm` system timer without touching `warm_bases` rows."""
    if not enabled:
        run(["systemctl", "disable", "--now", UNIT + ".timer"], check=True)
        return

    eff_user, eff_home, eff_path = _resolve_unit_identity(
        user=user,
        home=home,
        base_posix_path=base_posix_path,
    )
    target_dir = SYSTEMD_UNIT_DIR if unit_dir is None else Path(unit_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    launcher = stable_entry("scripts/oc.sh", origin=__file__)
    service = (
        "[Unit]\n"
        "Description=Keep explicitly retained Claude fork bases warm\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"User={eff_user}\n"
        f"Environment=HOME={eff_home}\n"
        f"Environment=PATH={eff_path}\n"
        f"ExecStart=/bin/bash {json.dumps(str(launcher))} base_warm tick\n"
    )
    timer = (
        "[Unit]\n"
        "Description=Check retained Claude fork bases once a minute\n\n"
        "[Timer]\n"
        "OnBootSec=60\n"
        "OnUnitActiveSec=60\n"
        "AccuracySec=5\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    (target_dir / (UNIT + ".service")).write_text(service, encoding="utf-8")
    (target_dir / (UNIT + ".timer")).write_text(timer, encoding="utf-8")
    run(["systemctl", "daemon-reload"], check=True)
    run(["systemctl", "enable", "--now", UNIT + ".timer"], check=True)


def _fmt_duration(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    if secs < 60:
        return f"{secs}s"
    mins = secs // 60
    if mins < 60:
        return f"{mins}m"
    hours, rem = divmod(mins, 60)
    return f"{hours}h{rem:02d}m" if rem else f"{hours}h"


def format_status(rows: Sequence[Mapping[str, Any]], *, show_all: bool = False, now: float | None = None) -> str:
    """Render retained and (with `--all`) unretained/released `warm_bases` rows read through Room."""
    ts = _require_now(now)
    active = sorted((r for r in rows if r.get("retained")), key=lambda r: str(r.get("session", "")))
    inactive = sorted((r for r in rows if not r.get("retained")), key=lambda r: str(r.get("session", "")))
    lines = [f"Base warm: {len(active)} retained · {len(inactive)} unretained"]
    if not active:
        lines.append("No retained fork bases.")
    for row in active:
        parts = [str(row["session"]), str(row.get("program") or "-")]
        parts.append("retained=yes")
        parts.append("due=yes" if row.get("due") else f"due=no ({row.get('due_reason') or 'not due'})")
        waits = int(row.get("waits") or 0)
        parts.append(f"{waits} wait" + ("s" if waits != 1 else ""))
        last_warm_at = row.get("last_warm_at")
        if isinstance(last_warm_at, (int, float)) and math.isfinite(last_warm_at):
            parts.append(f"cache {_fmt_duration(ts - last_warm_at)} ago")
        else:
            parts.append("cache never")
        until = row.get("until")
        if isinstance(until, (int, float)) and math.isfinite(until):
            rem = until - ts
            parts.append(f"expires in {_fmt_duration(rem)}" if rem > 0 else "expired")
        elif waits > 0:
            parts.append("wait-retained")
        if row.get("program_note"):
            parts.append(str(row["program_note"]))
        lines.append("  " + " · ".join(parts))

    if show_all:
        if inactive:
            lines.append(f"Unretained / released ({len(inactive)}):")
            for row in inactive:
                parts = [
                    str(row["session"]),
                    str(row.get("program") or "-"),
                    "retained=no",
                    str(row.get("reason") or "not retained"),
                ]
                released_at = row.get("released_at")
                if isinstance(released_at, (int, float)) and math.isfinite(released_at):
                    when = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(released_at))
                    by = row.get("released_by") or "not recorded"
                    parts.append(f"released {when} by {by}")
                last_warm_at = row.get("last_warm_at")
                if isinstance(last_warm_at, (int, float)) and math.isfinite(last_warm_at):
                    parts.append(f"cache {_fmt_duration(ts - last_warm_at)} ago")
                else:
                    parts.append("cache never")
                if row.get("program_note"):
                    parts.append(str(row["program_note"]))
                lines.append("  " + " · ".join(parts))
    elif inactive:
        lines.append(f"+{len(inactive)} more unretained · --all")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oc.sh base_warm", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("install", help="Install and enable the oc-base-warm system timer.")
    sub.add_parser("off", help="Disable the oc-base-warm system timer without altering warm_bases rows.")
    add = sub.add_parser("arm", help="Explicitly retain one open Claude session in warm_bases.")
    add.add_argument("session")
    add.add_argument(
        "--max-age",
        type=float,
        default=MAX_AGE,
        help="Seconds before explicit re-arming is needed; default 28800.",
    )
    remove = sub.add_parser("release", help="Durably release one Claude session until an explicit arm.")
    remove.add_argument("session")
    st = sub.add_parser("status", help="Show retained bases and unretained count via Room (--all, --json).")
    st.add_argument("--all", action="store_true", help="also list released and unretained warm_bases rows")
    st.add_argument("--json", action="store_true", help="emit structured JSON array")
    sub.add_parser("tick", help="Run one deterministic warm check via Room and Mail.send.")
    return parser


# @beacon[
#   id=oc-base-warm@main,
#   slice_labels=opc-host-store,opc-claude-seats,
#   kind=ast,
#   comment=CLI for oc.sh base_warm on engine.sqlite3: install/off manage the /etc/systemd/system oc-base-warm timer (no start deadline; warm_bases rows stay), arm/release write warm_bases with attested caller identity, status reads Room, and tick evaluates Room.warm_bases() union Claude Room.seat_holders(prefix='program:') and queues warm notices through Mail.send as job:oc-base-warm.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    run=subprocess.run,
    unit_dir: Path | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "install":
            install(enabled=True, run=run, unit_dir=unit_dir)
            print("Native fork base timer enabled.")
        elif args.command == "off":
            install(enabled=False, run=run, unit_dir=unit_dir)
            print("Native fork base timer disabled.")
        elif args.command == "arm":
            row = arm(args.session, max_age=args.max_age, store=store, env=env, now=now)
            print(json.dumps(row, indent=2))
        elif args.command == "release":
            row = release(args.session, store=store, env=env, now=now)
            print(json.dumps(row, indent=2))
        elif args.command == "status":
            rows = status(store=store, now=now)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                print(format_status(rows, show_all=bool(args.all), now=now))
        else:
            tick(store=store, env=env, now=now)
        return 0
    except ValueError as err:
        print(f"error (invalid_argument): {err}", file=sys.stderr)
        return 2
    except (StateRefused, identity.IdentityRefused) as err:
        print(f"error ({err.code}): {err.message}", file=sys.stderr)
        return 1
    except (StoreError, RuntimeError, subprocess.SubprocessError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
