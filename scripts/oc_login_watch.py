#!/usr/bin/env python3
"""Scheduled Claude login health watch, advance warnings, and §5.1 act-9 recovery (F1 §3.8).

Runs as listed system unit `job:oc-login-watch` (`oc-login-watch.service`, zero timeouts):
- Reads enrolled logins from `~/.config/opencode-companion/claude-accounts.json`; on registry read/parse
  failure, atomically `DELETE FROM login_watch_health` + upserts `login_watch_registry(status='unknown')`
  in ONE `Store.write("login")` transaction and moves nothing.
- Evaluates each enrolled login via `claude auth status --json` and bound `GET /api/oauth/profile` +
  `GET /api/oauth/usage` on the exact same stored token bytes, committing strictly 4-state rows
  (`ready`, `signed_out`, `expired`, `unknown`) with verbatim `login_expires_at` (`NULL` when absent)
  and ZERO onset-delay column or 5-minute delay (Dan [ap:HAOAN5]).
- Sends keyed notices strictly to `role:inbox` via `Mail.send` act 2 (`login-expiring:`, `signin-age:`,
  `login-config-missing:`, `login-recover:`).
- Runs §5.1 act-9 recovery on provider auth refusal (`expired`) or established exhaustion: switches
  `login_selection` via peer-attested `Host.use_account` when the failed login is selected (most
  subscription room first, enrollment order breaking ties), moves active non-Manager Claude sessions
  from `Room.running_sessions(engine='claude', login=L)` (a stopped row is skipped; `login_resume` refuses it too,
  spec [ap:8A9S5O] rev 14) through U2-P5 (`expect_login`, `expect_generation`),
  and leaves Managers untouched while naming them in a notice to `role:inbox`.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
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
from claude_headless import accounts  # noqa: E402
from engine.login import fillers as login_fillers  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_tripwire  # noqa: E402
import seat_roles  # noqa: E402
from oc_backend import SeatError  # noqa: E402

SYSTEM_UNIT_DIR = Path("/etc/systemd/system")
TIMER_UNIT = "oc-login-watch.timer"
UNITS = ("oc-login-watch.service", TIMER_UNIT)
SENDER = "job:oc-login-watch"


def _now_iso(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z")


def _read_optional_positive_number(key: str, *, config_path: str | Path | None = None) -> tuple[float | None, str | None]:
    path = login_fillers.DEFAULT_OC_CONFIG_PATH if config_path is None else Path(config_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"{path}: missing configuration file for {key}"
    except (OSError, ValueError) as exc:
        return None, f"{path}: unreadable configuration file ({exc})"
    if not isinstance(data, dict) or key not in data:
        return None, f"{path}: missing key {key!r}"
    raw = data[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, f"{path}: key {key!r} must be a positive finite number, got {raw!r}"
    val = float(raw)
    if not math.isfinite(val) or val <= 0.0:
        return None, f"{path}: key {key!r} must be positive and finite, got {raw!r}"
    return val, None


def _send_inbox_notice(
    store: Store,
    *,
    key: str,
    body: str,
    now: float,
    mail_sender: Callable[..., Any] | None = None,
    actor: str = SENDER,
) -> dict[str, Any]:
    """Send one keyed operational notice strictly to `role:inbox` (act 2)."""
    if mail_sender is not None:
        return mail_sender(
            to="role:inbox",
            body=body,
            kind="notice",
            key=key,
            delivery="steer",
            wake="now",
            sender=actor,
            now=now,
        )
    mail = Mail(store)
    return mail.send(
        to="role:inbox",
        body=body,
        kind="notice",
        key=key,
        delivery="steer",
        wake="now",
        attested_actor=actor,
        act="notice",
        now=now,
    )


def _default_use_account(*, label: str, expected_version: int) -> dict[str, Any]:
    """Invoke live Claude host `use_account` over Unix socket (SO_PEERPIDFD attests `job:oc-login-watch`)."""
    from oc_backend import connect

    host = connect(require_seats=False, wait=True)
    return host.call("use_account", label=label, expected_version=expected_version)


def _default_u2p5_resume(
    *,
    session: str,
    expect_login: str,
    expect_generation: int,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Replace the live blocked generation through U2-P5; atomic carries and Mail.step are the only continuation."""
    import oc_seat

    owned = Store.open() if store is None and room is None else None
    active_store = owned if owned is not None else (store if store is not None else room.store)
    active_room = Room(active_store) if room is None else room
    try:
        return oc_seat.resume_session(
            sid=session,
            expect_login=expect_login,
            expect_generation=expect_generation,
            live_replacement=True,
            attested_actor=True,
            store=active_store,
            room=active_room,
            host=host,
            env=env,
        )
    finally:
        if owned is not None:
            owned.close()


# @beacon[
#   id=opc@_evaluate_entry,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Maps one enrolled login's engine auth and bound.access into the four health states, passing its just-read loginExpiresAt to the bound reader: lapsed is ready with unknown metrics and no recovery, grant_expired is expired without auth_refused; actual 401/403 is expired. Unreadable answers remain unknown, engine/scope mismatch remains signed_out, and current live answers retain normalized policy metrics. The typed row.access is never stored or parsed from detail.,
# ]
def _evaluate_entry(
    entry: Mapping[str, Any],
    *,
    seven_day_limit: float | None,
    auth_reader: Callable[[str | None], dict[str, Any]],
    bound_reader: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Map the typed access answer once; no local clock or text parser decides access state."""
    label = str(entry["label"])
    config_dir = str(entry["config_dir"])
    folder_arg = None if accounts.is_default_config_dir(config_dir) else config_dir
    expected_identity = str(entry["identity"])
    enrolled_scope = entry.get("scope")

    row = {
        "label": label, "identity": expected_identity, "config_dir": config_dir, "scope": enrolled_scope,
        "access": None, "login_expires_at": None, "auth_refused": False,
        "exhausted": False, "subscription_room": False, "seven_day_utilization": None, "metrics": None,
    }
    try:
        auth = auth_reader(folder_arg)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {**row, "status": "unknown", "detail": f"auth_status_error: {exc}"}
    ok_auth, _, auth_fail = accounts.validate_engine_auth(auth, expected_identity=expected_identity)
    if not ok_auth:
        return {**row, "status": "signed_out", "detail": str(auth_fail)}

    bound = bound_reader(folder_arg, login_expires_at=auth.get("loginExpiresAt"))
    row["access"] = bound.get("access")
    if row["access"] == "lapsed":
        return {
            **row, "status": "ready", "login_expires_at": auth.get("loginExpiresAt"),
            "detail": f"access_lapsed until Claude Code next uses this login (expiresAt {bound.get('access_expires_at')})",
            "exhausted": None, "subscription_room": None,
        }
    if row["access"] == "grant_expired":
        return {
            **row, "status": "expired", "login_expires_at": auth.get("loginExpiresAt"),
            "detail": f"grant_expired: loginExpiresAt {auth.get('loginExpiresAt')} passed and the stored access token lapsed",
        }
    if bound.get("auth_refused"):
        return {
            **row, "status": "expired", "login_expires_at": auth.get("loginExpiresAt"), "auth_refused": True,
            "detail": str(bound.get("profile_error") or bound.get("usage_error") or "provider auth refused (401/403)"),
        }
    if not bound.get("profile_ok"):
        return {**row, "status": "unknown", "detail": str(bound.get("profile_error") or "provider profile unreadable")}
    observed_scope = bound.get("scope")
    if enrolled_scope is not None and observed_scope != enrolled_scope:
        return {**row, "status": "signed_out",
                "detail": f"scope_mismatch: observed {observed_scope!r} != enrolled {enrolled_scope!r}"}
    row["scope"] = observed_scope or enrolled_scope
    if not bound.get("usage_ok"):
        return {**row, "status": "unknown", "detail": str(bound.get("usage_error") or "provider usage unreadable")}
    metrics = accounts.parse_usage_metrics(bound.get("usage"))
    if metrics is None:
        return {**row, "status": "unknown", "detail": "provider usage missing required fields"}

    sd_util = float(metrics["seven_day_utilization"])
    limit = seven_day_limit if seven_day_limit is not None else 1.0
    policy = accounts.subscription_eligibility(metrics, seven_day_limit=limit)

    # §3.8 step 4/5: healthy engine + bound HTTP 200 stays 'ready' with verbatim loginExpiresAt
    # even when loginExpiresAt <= now (never prematurely 'expired').
    return {
        **row,
        "status": "ready",
        "login_expires_at": auth.get("loginExpiresAt"),
        "detail": None,
        "auth_refused": False,
        "exhausted": policy["exhausted"],
        "subscription_room": policy["subscription_room"],
        "seven_day_utilization": sd_util,
        "metrics": metrics,
    }


def _session_policy(row: Mapping[str, Any], seven_day_limit: float, session: Mapping[str, Any]) -> dict[str, Any]:
    """Apply the sole policy to observed login metrics and a session's recorded role/act."""
    return accounts.subscription_eligibility(
        row.get("metrics"), seven_day_limit=seven_day_limit,
        role=session["role"], app_act=session.get("app_act"),
    )


def _pick_recovery_peer(
    failed_label: str,
    evaluated: Sequence[Mapping[str, Any]],
    *,
    seven_day_limit: float,
    role: str | None = None,
    app_act: str | None = None,
) -> dict[str, Any] | None:
    """Rank known subscription room first, then typed lapsed access in enrollment order (F-R1)."""
    candidates: list[tuple[int, float, int, Mapping[str, Any]]] = []
    for idx, row in enumerate(evaluated):
        if row["label"] == failed_label:
            continue
        policy = accounts.subscription_eligibility(
            row.get("metrics"), seven_day_limit=seven_day_limit, role=role, app_act=app_act,
        )
        if row["status"] != "ready":
            continue
        sd = row.get("seven_day_utilization")
        if policy["subscription_room"] is True and sd is not None:
            candidates.append((0, float(sd), idx, row))
        elif row.get("access") == "lapsed":
            candidates.append((1, 0.0, idx, row))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return dict(candidates[0][3])


# @beacon[
#   id=opc@run_once,
#   slice_labels=opc-claude-seats,opc-host-callers,
#   kind=ast,
#   comment=One login-watch pass for job:oc-login-watch: maps typed access without storing it, writes the five-column health rows atomically, and keys inbox notices by existing sign-in epochs, exact Manager generations, selection versions and distinct move/failure outcomes (N2). Pass 5a switches the selected action-tier login first via the sole peer ranker and Room readback; Pass 5b moves only hard-tier alive owed/due, waiting/halted or standing-holder work in open programs, never Manager conversations from seat_roles, superseded holders, finished idle work, stopped, purged or gone rows. Uses Room.recovery_work and cached Room.program; resumes with live_replacement through U2-P5 and atomic carries, no recovery input or post-resume Mail; SeatError/StateRefused codes and race skips stay structured.,
# ]
def run_once(
    *,
    store: Store,
    now: float | None = None,
    registry_file: str | Path | None = None,
    config_path: str | Path | None = None,
    auth_reader: Callable[[str | None], dict[str, Any]] | None = None,
    bound_reader: Callable[..., dict[str, Any]] | None = None,
    use_account_caller: Callable[..., dict[str, Any]] | None = None,
    resume_caller: Callable[..., dict[str, Any]] | None = None,
    mail_sender: Callable[..., Any] | None = None,
    actor: str = SENDER,
) -> dict[str, Any]:
    """Switch selection first; replace only blocked live work on owned facts, with no duplicate continuation input."""
    ts = time.time() if now is None else float(now)
    now_iso = _now_iso(ts)
    login_schema.ensure(store)

    # Step 1: Read enrollment registry. On failure: atomic DELETE FROM login_watch_health + status='unknown'.
    try:
        registry = accounts.read_registry(registry_file)
        entries = accounts.enrolled_entries(registry)
    except (OSError, ValueError) as exc:
        err_text = str(exc)
        with store.write("login") as tx:
            tx.execute("DELETE FROM login_watch_health")
            tx.execute(
                """INSERT INTO login_watch_registry (id, status, checked_at, detail)
                   VALUES (1, 'unknown', ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       status = excluded.status,
                       checked_at = excluded.checked_at,
                       detail = excluded.detail""",
                (now_iso, err_text),
            )
        return {
            "enrollment_status": "unknown",
            "checked_at": now_iso,
            "detail": err_text,
            "accounts": [],
            "notices": [],
            "recoveries": [],
        }

    # Optional config keys: missing keys trigger login-config-missing notices without blocking health or recovery.
    warn_lead_s, warn_lead_err = _read_optional_positive_number("claude_login_warn_lead_s", config_path=config_path)
    signin_days, signin_days_err = _read_optional_positive_number("claude_signin_reminder_days", config_path=config_path)
    seven_day_limit, _ = _read_optional_positive_number("claude_quota_seven_day", config_path=config_path)
    if seven_day_limit is not None and seven_day_limit > 1.0:
        seven_day_limit = None
    # Preserve the watch's existing missing-configuration behavior, not admission's strict config read.
    watch_limit = seven_day_limit if seven_day_limit is not None else 1.0

    read_auth = accounts.auth_status if auth_reader is None else auth_reader
    read_bound = accounts.read_bound_usage_and_profile if bound_reader is None else bound_reader
    call_use_account = _default_use_account if use_account_caller is None else use_account_caller
    call_resume = (
        (lambda **kw: _default_u2p5_resume(store=store, **kw))
        if resume_caller is None else resume_caller
    )

    evaluated = [
        _evaluate_entry(
            entry,
            seven_day_limit=seven_day_limit,
            auth_reader=read_auth,
            bound_reader=read_bound,
        )
        for entry in entries
    ]

    # Step 2: Atomic commit of login_watch_registry='ready', pruning unenrolled labels, upserting fresh health rows.
    enrolled_labels = [row["label"] for row in evaluated]
    with store.write("login") as tx:
        tx.execute(
            """INSERT INTO login_watch_registry (id, status, checked_at, detail)
               VALUES (1, 'ready', ?, NULL)
               ON CONFLICT(id) DO UPDATE SET
                   status = 'ready',
                   checked_at = excluded.checked_at,
                   detail = NULL""",
            (now_iso,),
        )
        if enrolled_labels:
            marks = ", ".join("?" for _ in enrolled_labels)
            tx.execute(f"DELETE FROM login_watch_health WHERE label NOT IN ({marks})", enrolled_labels)
        else:
            tx.execute("DELETE FROM login_watch_health")
        for row in evaluated:
            tx.execute(
                """INSERT INTO login_watch_health (label, status, checked_at, login_expires_at, detail)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(label) DO UPDATE SET
                       status = excluded.status,
                       checked_at = excluded.checked_at,
                       login_expires_at = excluded.login_expires_at,
                       detail = excluded.detail""",
                (row["label"], row["status"], now_iso, row["login_expires_at"], row["detail"]),
            )

    notices: list[dict[str, Any]] = []
    recoveries: list[dict[str, Any]] = []
    room = Room(store)

    def send_notice(key: str, body: str) -> None:
        res = _send_inbox_notice(store, key=key, body=body, now=ts, mail_sender=mail_sender, actor=actor)
        notices.append({"key": key, "to": "role:inbox", "result": res})

    def read_selection() -> Mapping[str, Any] | None:
        answer = room.login_selection()
        if answer.get("ok") is not True:
            err = answer.get("error") or answer
            raise StateRefused(err.get("code") or "room_error", err.get("message") or "Room.login_selection failed")
        return answer.get("data")

    def select_peer(failed: Mapping[str, Any], current: Mapping[str, Any] | None, *,
                    role: str | None = None, app_act: str | None = None) -> Mapping[str, Any]:
        if current is None:
            raise StateRefused("no_claude_login_selected", "no Claude login is selected")
        peer = _pick_recovery_peer(
            failed["label"], evaluated, seven_day_limit=watch_limit, role=role, app_act=app_act,
        )
        if peer is None:
            raise StateRefused("selection_is_failed_login", "selected login failed and no enrolled peer login shows subscription room")
        call_use_account(label=peer["label"], expected_version=int(current["version"]))
        # The command's receipt is not another state owner: read the committed selection through Room.
        selected = read_selection()
        if selected is None or any(
            selected.get(key) != peer[key] for key in ("label", "identity", "config_dir", "scope")
        ):
            raise StateRefused("selection_moved", "the selected login no longer matches the recovery peer")
        return selected

    # Step 3: Config-missing notices (§3.8).
    if warn_lead_s is None:
        send_notice(
            "login-config-missing:claude_login_warn_lead_s",
            f"F1 login watch: claude_login_warn_lead_s is missing or invalid ({warn_lead_err}); "
            "advance expiry warnings are suppressed while health writes and recovery remain active.",
        )
    if signin_days is None:
        send_notice(
            "login-config-missing:claude_signin_reminder_days",
            f"F1 login watch: claude_signin_reminder_days is missing or invalid ({signin_days_err}); "
            "sign-in age reminders are suppressed while health writes and recovery remain active.",
        )

    # Step 4: Per-login notices (signed_out, advance expiry warning, sign-in age reminder).
    signins_ans = room.login_signins()
    if signins_ans.get("ok") is not True:
        err = signins_ans.get("error") or signins_ans
        raise StateRefused(err.get("code") or "room_error", err.get("message") or "Room.login_signins failed")
    signins_by_label = {r["label"]: r for r in signins_ans["items"]}

    def signin_epoch(label):
        signin = signins_by_label.get(label)
        return signin["signed_in_at"] if signin is not None else "enrolled"

    for row in evaluated:
        label = row["label"]
        if row["status"] == "signed_out":
            send_notice(
                f"login-recover:{label}:signed-out:{signin_epoch(label)}",
                f"Claude login {label} is signed_out ({row['detail']}). "
                f"Renew via `oc.sh claude_accounts login {label}` ({accounts.LOGIN_RUNBOOK}).",
            )
        if row["status"] == "ready" and warn_lead_s is not None and row["login_expires_at"]:
            exp_dt = accounts.parse_iso_utc(row["login_expires_at"])
            if exp_dt is not None and (exp_dt.timestamp() - ts) <= warn_lead_s:
                remaining_s = exp_dt.timestamp() - ts
                urgency = "past loginExpiresAt while HTTP 200 still succeeds" if remaining_s <= 0 else f"within {int(warn_lead_s)}s lead"
                send_notice(
                    f"login-expiring:{label}:{row['login_expires_at']}",
                    f"Claude login {label} reports loginExpiresAt={row['login_expires_at']} ({urgency}). "
                    f"Renew via `oc.sh claude_accounts login {label}` ({accounts.LOGIN_RUNBOOK}).",
                )
        if signin_days is not None:
            srow = signins_by_label.get(label)
            if srow is not None:
                sdt = accounts.parse_iso_utc(srow["signed_in_at"])
                if sdt is not None:
                    age_days = (ts - sdt.timestamp()) / 86400.0
                    if age_days >= signin_days:
                        send_notice(
                            f"signin-age:{label}:{srow['signed_in_at']}",
                            f"Claude login {label} was last signed in via oc.sh claude_accounts login "
                            f"{age_days:.1f} days ago (at {srow['signed_in_at']}, reminder threshold {signin_days:g} days). "
                            "This reminder reports sign-in age only and does not claim an expiry time.",
                        )

    def reason_for(row):
        if row["status"] == "expired":
            return "grant_expired" if row["access"] == "grant_expired" else "expired"
        return "exhausted"

    def hard_tier(row, policy):
        metrics = row.get("metrics")
        return row["status"] == "expired" or (
            metrics is not None and metrics["max_window_utilization"] >= 1.0
            and (policy["subscription_only"] or not policy["extra_usage_room"])
        )

    # Pass 5a: selection for new work and other recovery owners moves before ANY session moves.
    moves_blocked = False
    current_sel = read_selection()
    selected_row = next((
        row for row in evaluated if current_sel is not None and (
            current_sel["label"] == row["label"] or current_sel["identity"] == row["identity"]
        )
    ), None)
    if selected_row is not None and (
        selected_row["status"] == "expired"
        or (selected_row["status"] == "ready" and bool(selected_row["exhausted"]))
    ):
        reason_tag = reason_for(selected_row)
        version = current_sel["version"]
        try:
            select_peer(selected_row, current_sel)
        except (SeatError, StateRefused, RuntimeError, ValueError, OSError) as exc:
            code = exc.code if isinstance(exc, (SeatError, StateRefused)) else "use_account_refused"
            recoveries.append({
                "login": selected_row["label"], "reason": reason_tag, "outcome": "refused",
                "code": code, "detail": str(exc), "moved": [], "managers": [],
            })
            suffix = f"selection-failed:{reason_tag}" if code == "selection_is_failed_login" else f"switch-refused:{code}"
            send_notice(
                f"login-recover:{selected_row['label']}:{suffix}:v{version}",
                f"{code}: Claude login {selected_row['label']} ({reason_tag}) selection switch refused ({exc}).",
            )
            moves_blocked = True

    # Pass 5b: soft exhaustion never moves sessions; hard is evaluated for each session's own policy.
    manager_roles = seat_roles.manager_conversation_roles()
    program_cache: dict[str, Mapping[str, Any]] = {}
    for row in evaluated:
        metrics = row.get("metrics")
        if row["status"] != "expired" and (
            row["status"] != "ready" or metrics is None or metrics["max_window_utilization"] < 1.0
        ):
            continue
        failed_label, failed_identity = row["label"], row["identity"]
        reason_tag = reason_for(row)
        if row["status"] == "expired":
            send_notice(
                f"login-recover:{failed_label}:{reason_tag}:{signin_epoch(failed_label)}",
                f"Claude login {failed_label} ({reason_tag}) blocks its next provider call. "
                f"Renew via `oc.sh claude_accounts login {failed_label}` ({accounts.LOGIN_RUNBOOK}).",
            )
        active = room.running_sessions(engine="claude", login=failed_identity, live=False)
        if active.get("ok") is not True:
            err = active.get("error") or active
            raise StateRefused(err.get("code") or "room_error", err.get("message") or "Room.running_sessions failed")
        hard_sessions = [
            sess for sess in active["items"] if hard_tier(row, _session_policy(row, watch_limit, sess))
        ]
        managers = [sess for sess in hard_sessions if sess["role"] in manager_roles]
        if managers:
            exact = ",".join(sorted(f"{m['id']}@{m['generation']}" for m in managers))
            mgr_ids = ", ".join(str(m["id"]) for m in managers)
            send_notice(
                f"login-recover:{failed_label}:managers:{reason_tag}:{exact}",
                f"Claude login {failed_label} ({reason_tag}) has open Manager session(s) ({mgr_ids}). "
                "Managers are not moved automatically by job:oc-login-watch; Dan's switch in the App moves them.",
            )
        if moves_blocked:
            continue

        moved, errors, skipped = [], [], []
        for sess in hard_sessions:
            sid, gen = str(sess["id"]), int(sess["generation"])
            skip_code = None
            if sess["process"] != "alive":
                skip_code = "process_not_alive"
            elif sess["seat"] is not None and not sess["holds_seat"]:
                skip_code = "superseded_holder"
            elif sess["role"] in manager_roles:
                skip_code = "manager_conversation"
            if skip_code is None and sess["program"] is not None:
                program = sess["program"]
                if program not in program_cache:
                    answer = room.program(program, live=False)
                    if answer.get("ok") is not True:
                        err = answer.get("error") or answer
                        raise StateRefused(err.get("code") or "room_error", err.get("message") or "Room.program failed")
                    program_cache[program] = answer["data"]
                if program_cache[program]["lifecycle"] != "open":
                    skip_code = "program_not_open"
            if skip_code is None:
                work = room.recovery_work(sid)
                if work.get("ok") is not True:
                    err = work.get("error") or work
                    raise StateRefused(err.get("code") or "room_error", err.get("message") or "Room.recovery_work failed")
                if not (
                    work["data"]["status"] in ("owed", "due")
                    or sess["stop_kind"] in ("waiting", "halted")
                    or (sess["holds_seat"] and sess["seat"] in ("role:inbox", "role:desk", "role:allocator"))
                ):
                    skip_code = "no_blocked_work"
            if skip_code is not None:
                skipped.append({"session": sid, "generation": gen, "code": skip_code})
                continue
            policy = _session_policy(row, watch_limit, sess)
            rec_key = f"login-recover:{failed_label}:{sid}:{gen}"
            try:
                if policy["subscription_only"]:
                    selected = read_selection()
                    target = next((
                        candidate for candidate in evaluated if selected is not None and all(
                            selected.get(key) == candidate[key] for key in ("label", "identity", "config_dir", "scope")
                        )
                    ), None)
                    if (
                        target is None or target["status"] != "ready" or target["identity"] == failed_identity
                        or _session_policy(target, watch_limit, sess)["subscription_room"] is not True
                    ):
                        selected = select_peer(row, selected, role=sess["role"], app_act=sess.get("app_act"))
                        target = next(candidate for candidate in evaluated if candidate["label"] == selected["label"])
                    if _session_policy(target, watch_limit, sess)["subscription_room"] is not True:
                        skipped.append({"session": sid, "generation": gen, "code": "quota_not_known"})
                        continue
                res = call_resume(session=sid, expect_login=failed_identity, expect_generation=gen)
                moved.append({"session": sid, "generation": gen, "result": res})
                send_notice(
                    f"{rec_key}:moved",
                    f"Moved non-Manager Claude session {sid} (from generation {gen} on {failed_label}, {reason_tag}) "
                    "to the selected Claude login via U2-P5.",
                )
            except Exception as exc:
                code = getattr(exc, "code", None) or "resume_failed"
                if code in ("login_moved", "stale_generation", "session_stopped", "session_deleted"):
                    skipped.append({"session": sid, "generation": gen, "code": code})
                    continue
                errors.append({"session": sid, "generation": gen, "code": code, "error": str(exc)})
                send_notice(
                    f"{rec_key}:failed:{code}",
                    f"Failed to move Claude session {sid} (generation {gen} on {failed_label}, {reason_tag}): {code}: {exc}",
                )
                if code == "selection_moved":
                    moves_blocked = True
                    break
        recoveries.append({
            "login": failed_label, "reason": reason_tag, "outcome": "recovered" if not errors else "partial",
            "moved": moved, "errors": errors, "skipped": skipped, "managers": [m["id"] for m in managers],
        })

    return {
        "enrollment_status": "ready",
        "checked_at": now_iso,
        "detail": None,
        "accounts": evaluated,
        "notices": notices,
        "recoveries": recoveries,
    }


def _resolve_unit_identity(
    *,
    user: str | None = None,
    home: str | None = None,
    base_posix_path: Sequence[str] | None = None,
) -> tuple[str, str, str]:
    pw_entry = pwd.getpwuid(os.getuid()) if (user is None or home is None) else None
    eff_user = pw_entry.pw_name if user is None else user
    eff_home = pw_entry.pw_dir if home is None else home
    raw_posix = tuple(native_surface.path_config()["base_posix_path"] if base_posix_path is None else base_posix_path)
    ordered: list[str] = []
    for part in (f"{eff_home}/.local/bin", f"{eff_home}/.opencode/bin", *raw_posix):
        if part not in ordered:
            ordered.append(part)
    return eff_user, eff_home, os.pathsep.join(ordered)


def unit_text(
    name: str,
    *,
    user: str | None = None,
    home: str | None = None,
    base_posix_path: Sequence[str] | None = None,
) -> str:
    """Render `scripts/systemd/oc-login-watch.{service,timer}` with stable paths and zero timeouts."""
    eff_user, eff_home, eff_path = _resolve_unit_identity(
        user=user, home=home, base_posix_path=base_posix_path
    )
    return (
        (_SCRIPTS / "systemd" / name)
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", str(stable_entry("scripts/oc.sh", origin=__file__)))
        .replace("@USER@", eff_user)
        .replace("@HOME@", eff_home)
        .replace("@PATH@", eff_path)
        .replace("@REPO@", str(stable_entry("", origin=__file__)))
    )


def _resolve_timer_manager(
    *,
    unit_dir: Path | None = None,
    registry_path: Path | None = None,
) -> tuple[str, Path]:
    """Validate `oc-login-watch.timer` against the ONE unit registry and return `(manager, unit_dir)`."""
    try:
        row = oc_tripwire.check_timer_registry_for_enable(
            TIMER_UNIT,
            registry_path=registry_path,
        )
    except OSError as exc:
        raise ValueError(f"registry_unreadable: {exc}") from exc
    manager = row["manager"]
    template_timer = _SCRIPTS / "systemd" / TIMER_UNIT
    try:
        oc_tripwire.check_timer_registry_for_enable(
            TIMER_UNIT,
            manager=manager,
            timer_path=template_timer,
            registry_path=registry_path,
        )
    except OSError as exc:
        raise ValueError(f"timer_template_unreadable: {exc}") from exc
    if manager == "system":
        eff_dir = SYSTEM_UNIT_DIR if unit_dir is None else Path(unit_dir)
    elif manager == "user":
        eff_dir = (Path.home() / ".config" / "systemd" / "user") if unit_dir is None else Path(unit_dir)
    else:
        raise ValueError(f"invalid_manager: {manager!r}; expected system or user")
    target_timer = eff_dir / TIMER_UNIT
    parts = target_timer.parts
    for i in range(len(parts) - 1):
        if parts[i] == "systemd" and parts[i + 1] in ("system", "user") and parts[i + 1] != manager:
            raise ValueError(
                f"timer_path_manager_mismatch: {TIMER_UNIT!r} declares manager={manager!r}, "
                f"but {target_timer} implies manager={parts[i + 1]!r}"
            )
    return manager, eff_dir


def _build_install_commands(manager: str, eff_dir: Path) -> list[list[str]]:
    commands: list[list[str]] = []
    if manager == "system":
        for name in UNITS:
            target = eff_dir / name
            commands += [["sudo", "-n", "tee", str(target)], ["sudo", "-n", "chmod", "0644", str(target)]]
        return commands + [
            ["sudo", "-n", "systemctl", "daemon-reload"],
            ["sudo", "-n", "systemctl", "enable", "--now", TIMER_UNIT],
        ]
    if manager == "user":
        commands.append(["mkdir", "-p", str(eff_dir)])
        for name in UNITS:
            target = eff_dir / name
            commands += [["tee", str(target)], ["chmod", "0644", str(target)]]
        return commands + [
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", TIMER_UNIT],
        ]
    raise ValueError(f"invalid_manager: {manager!r}; expected system or user")


def install_commands(
    unit_dir: Path | None = None,
    *,
    registry_path: Path | None = None,
) -> list[list[str]]:
    manager, eff_dir = _resolve_timer_manager(unit_dir=unit_dir, registry_path=registry_path)
    return _build_install_commands(manager, eff_dir)


def install(
    *,
    dry_run: bool = False,
    run: Any = None,
    unit_dir: Path | None = None,
    user: str | None = None,
    home: str | None = None,
    base_posix_path: Sequence[str] | None = None,
    registry_path: Path | None = None,
) -> int:
    """Install `oc-login-watch.{service,timer}` via the ONE unit registry (X-12) with zero timeouts."""
    manager, eff_dir = _resolve_timer_manager(unit_dir=unit_dir, registry_path=registry_path)
    texts = {
        name: unit_text(name, user=user, home=home, base_posix_path=base_posix_path)
        for name in UNITS
    }
    commands = _build_install_commands(manager, eff_dir)
    if dry_run:
        for name, text in texts.items():
            print(f"# {eff_dir / name}\n{text}")
        print("would run:\n" + "\n".join("  " + " ".join(c) for c in commands))
        return 0
    runner = subprocess.run if run is None else run
    for command in commands:
        name = Path(command[-1]).name if len(command) >= 2 and command[-2] == "tee" else None
        done = runner(command, input=texts[name] if name else None, capture_output=True, text=True)
        if done.returncode != 0:
            print(
                f"❌ {' '.join(command)} failed (exit {done.returncode}): "
                f"{' '.join((done.stderr or done.stdout or '').split())[:300]}",
                file=sys.stderr,
            )
            return 1
    return 0


# @beacon[
#   id=opc@oc_login_watch.main,
#   slice_labels=opc-claude-seats,opc-host-core,
#   kind=ast,
#   comment=CLI entry point for job:oc-login-watch: run prints the typed-access health pass, selected-login-first soft switching and hard-tier eligible live recovery with N2 inbox notices and no duplicate input; status reads Room.login_watch_health; install uses X-12 oc_tripwire.check_timer_registry_for_enable for the unchanged service and timer, deriving their manager from the ONE unit registry.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Claude login health watch and §5.1 act-9 recovery.")
    sub = parser.add_subparsers(dest="verb", required=True)
    run_p = sub.add_parser("run", help="run one scheduled check and act-9 recovery pass")
    run_p.add_argument("--json", action="store_true")
    status_p = sub.add_parser("status", help="display Room.login_watch_health()")
    status_p.add_argument("--json", action="store_true")
    inst_p = sub.add_parser("install", help="install system units oc-login-watch.{service,timer}")
    inst_p.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.verb == "install":
        return install(dry_run=bool(args.dry_run))

    store = Store.open()
    try:
        if args.verb == "status":
            login_schema.ensure(store)
            ans = Room(store).login_watch_health()
            print(json.dumps(ans, indent=2))
            return 0 if ans.get("ok") else 1
        result = run_once(store=store)
        print(json.dumps(result, indent=2))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
