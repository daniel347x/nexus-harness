#!/usr/bin/env python3
"""Meter wake: a stale subscription meter renews itself, one detached and claimed wake at a time.

A meter goes stale when the credential its reader borrows lapses and nothing renews it: Grok's OpenCode OAuth expires
while no Grok seat runs, and the billing endpoint refuses the old token until OpenCode's next Grok call. A provider
module declares what one wake is for its meter in its ``oc_usage_api.register_provider`` spec, and when a reading is
due for one:

    "wake": {"what": "one line for humans",
             "due": due(reading, now) -> reason or None,
             "run": run({"provider", "label", "credential_id"}) -> {"ok": bool, "detail": str},
             "ttl": seconds one wake may take, "cooldown": seconds held after a failed wake,
             "scope": "account" (one claim per account, the default) or "provider" (one shared claim)}

A wake is whatever renews that meter: a tiny model call through OpenCode on the provider's route (Grok: OpenCode
then renews its own OAuth), a native CLI call, a systemd unit start (the usage ledger's call loader) or a direct token
refresh. Adding one for a new plan is that hook in its module; nothing here names a provider.

Readers trigger it themselves. ``oc_usage_api.read_provider`` and the registry's ``oc_subscriptions._read_new_raw``
call ``after_read`` on every ordinary read, so the 5-minute sampler, ``oc.sh usage``, ``oc.sh subscriptions`` and the
Manager App heal a due meter without being told, and ``oc.sh posture`` reads the healed sample. A due reading claims
its meter (a lock plus a marker file) and starts one detached worker (``oc_usage_wake.py --worker P:LABEL``); the
reader returns at once with its last-good reading and the note "meter wake in flight …; retry about HH:MM". Under a
systemd unit (the sampler is a oneshot service whose leftover processes systemd stops with it) the worker gets its
own transient user unit. A failed wake holds its cooldown and the reading stays STALE with its reason; a wake never
fails or blocks a reading. ``--refresh-only`` reads never wake.

The explicit wake is ``oc.sh usage --wake P[:LABEL]``: a declared wake runs in the foreground under the same claim
(waiting for one already in flight, ignoring a failure cooldown), then the meter is read again. Claude's renewal stays
its own detached native ``/context`` (``oc_usage.trigger_claude_renewal``, the pattern this generalizes); its explicit
wake is ``--refresh``, ChatGPT's the Codex token refresh.

A wake records itself in its claim file only ($XDG_STATE_HOME/opencode-companion/meter-wake/), never a log line.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_api as api

WAKE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "opencode-companion/meter-wake"
DEFAULT_TTL = 240        # longer than any declared wake plus its own reads
DEFAULT_COOLDOWN = 900   # held after a failed wake, so every reader does not repeat it
DONE_HOLD = 60           # after a wake that worked: covers the readers' 60 s cache before the next due check
IN_FLIGHT_RETRY = 60
_SYSTEMD_ONLY = {"INVOCATION_ID", "JOURNAL_STREAM", "SYSTEMD_EXEC_PID", "MANAGERPID", "NOTIFY_SOCKET",
                 "LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES", "WATCHDOG_PID", "WATCHDOG_USEC"}


# @beacon[
#   id=oc-usage-wake@spawn_detached,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Starts an independent detached child or transient systemd user unit with a caller-supplied unit prefix or exact unit_name, supplying XDG_RUNTIME_DIR when a system service invokes systemd-run --user; the meter default and its existing handoff policy stay unchanged.,
# ]
def spawn_detached(argv: list[str], *, env: dict | None = None, cwd: str | None = None,
                   unit_prefix: str = "oc-meter-wake-", unit_name: str | None = None, **popen: Any) -> Any:
    """Start a worker that outlives its caller: a new session, or under a systemd unit its own transient user unit.

    systemd stops every leftover process of a oneshot service (the 5-minute sampler) when its main process exits,
    so a plain detached child of the sampler would die with it. Other callers may name their unit prefix or an exact
    ``unit_name``."""
    if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        values = os.environ if env is None else env
        unit = unit_name or f"{unit_prefix}{os.getpid()}-{uuid.uuid4().hex[:8]}"
        command = ["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}"]
        if cwd:
            command.append(f"--working-directory={cwd}")
        command += [f"--setenv={key}={value}" for key, value in values.items()
                    if key not in _SYSTEMD_ONLY and "\n" not in value and "\0" not in value]
        # Match oc_engine._user_env locally (avoid importing oc_engine): a system unit such as
        # oc-engine.service lacks XDG_RUNTIME_DIR, which `systemd-run --user` needs for the user bus.
        run_env = (None if os.environ.get("XDG_RUNTIME_DIR")
                   else {**os.environ, "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"})
        return subprocess.run([*command, "--", *argv], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30, check=True,
                              **({"env": run_env} if run_env is not None else {}))
    return subprocess.Popen(argv, env=env, cwd=cwd, **popen)


_SPAWN: Callable[..., Any] = spawn_detached  # tests replace this; production starts real workers


def hook(provider: str) -> dict | None:
    spec = api.PROVIDERS.get(provider)
    wake = spec.get("wake") if isinstance(spec, dict) else None
    return wake if isinstance(wake, dict) and callable(wake.get("due")) and callable(wake.get("run")) else None


def _key(provider: str, label: str, wake: dict) -> str:
    name = provider if wake.get("scope") == "provider" else f"{provider}:{label}"
    return hashlib.sha256(name.encode()).hexdigest()[:32]


def _paths(provider: str, label: str, wake: dict) -> tuple[Path, Path]:
    key = _key(provider, label, wake)
    return WAKE_DIR / f"{provider}-{key[:12]}.wake.json", WAKE_DIR / f"{provider}-{key[:12]}.wake.lock"


def _read(marker: Path) -> dict | None:
    try:
        data = json.loads(marker.read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _clean(text: Any) -> str:
    """One short single-line detail for the claim file and the reading's note (hooks return secret-free text)."""
    line = re.sub(r"\s+", " ", str(text or "")).strip()
    return line[:200] or "wake failed"


class _Lock:
    """The claim's non-blocking interprocess lock; ``held`` is False when another caller holds it."""

    def __init__(self, path: Path):
        self.path, self.handle, self.held = path, None, False

    def __enter__(self):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.handle = os.fdopen(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600), "a")
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.held = True
        except BlockingIOError:
            self.held = False
        return self

    def __exit__(self, *exc):
        import fcntl
        if self.held:
            fcntl.flock(self.handle, fcntl.LOCK_UN)
        self.handle.close()
        return False


def _claim(provider: str, label: str, wake: dict, reason: str, now: float, *, explicit: bool = False,
           credential_id: str | None = None) -> tuple[dict, str | None]:
    """(outcome, owner): a new claim returns ``started`` and its owner; otherwise the live claim's state."""
    marker, lock_path = _paths(provider, label, wake)
    with _Lock(lock_path) as lock:
        if not lock.held:
            return {"status": "in_flight", "retry_at": now + IN_FLIGHT_RETRY}, None
        current = _read(marker)
        if current and isinstance(current.get("expires_at"), (int, float)) and current["expires_at"] > now:
            state = current.get("status")
            if state == "running":
                return {"status": "in_flight", "retry_at": current.get("retry_at") or current["expires_at"],
                        "reason": current.get("reason")}, None
            if not explicit and state == "failed":
                return {"status": "cooldown", "retry_at": current["expires_at"],
                        "error": current.get("detail") or "meter wake failed recently"}, None
            if not explicit and state == "done":
                return {"status": "done", "retry_at": None, "finished_at": current.get("finished_at")}, None
        owner = uuid.uuid4().hex
        ttl = wake.get("ttl") or DEFAULT_TTL
        api._save(marker, {"schemaVersion": 1, "owner": owner, "target": f"{provider}:{label}",
                           "credential_id": credential_id, "reason": reason, "explicit": explicit,
                           "status": "running", "started_at": now, "expires_at": now + ttl,
                           "retry_at": now + min(ttl, IN_FLIGHT_RETRY)})
        return {"status": "started", "retry_at": now + min(ttl, IN_FLIGHT_RETRY), "reason": reason}, owner


def _finish(provider: str, label: str, wake: dict, owner: str, ok: bool, detail: str, now: float) -> dict:
    """Record one wake's outcome in its own claim: done (a short hold) or failed (the cooldown)."""
    marker, lock_path = _paths(provider, label, wake)
    hold = DONE_HOLD if ok else (wake.get("cooldown") or DEFAULT_COOLDOWN)
    outcome = {"status": "done" if ok else "failed", "detail": _clean(detail),
               "retry_at": None if ok else now + hold}
    deadline = time.monotonic() + 5
    while True:
        with _Lock(lock_path) as lock:
            if lock.held:
                current = _read(marker) or {}
                if current.get("owner") == owner:
                    current.update(status=outcome["status"], detail=outcome["detail"], finished_at=now,
                                   expires_at=now + hold, retry_at=outcome["retry_at"])
                    api._save(marker, current)
                return outcome
        if time.monotonic() >= deadline:
            return outcome
        time.sleep(0.05)


# @beacon[
#   id=oc-usage-wake@trigger,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=The generic stale-meter wake: when a provider's declared hook finds a reading due, claim that meter (lock plus marker; in flight, done hold and failure cooldown deduplicate every reader) and start one detached worker that outlives its caller, systemd sampler included. Returns started/in_flight/cooldown/failed with retry_at; never raises into a reading.,
# ]
def trigger(provider: str, reading: dict, *, label: str = "main", credential_id: str | None = None,
            now: float | None = None, spawn: Callable[..., Any] | None = None) -> dict | None:
    """Start one claimed background wake for a due meter; None when no wake is declared or the reading is not due."""
    wake = hook(provider)
    if wake is None or not isinstance(reading, dict):
        return None
    now = time.time() if now is None else now
    reason = wake["due"](reading, now)
    if not reason:
        return None
    outcome, owner = _claim(provider, label, wake, str(reason), now, credential_id=credential_id)
    if owner is None:
        return (None if outcome["status"] == "done" else
                {**outcome, "reason": outcome.get("reason") or str(reason), "what": wake.get("what")})
    argv = [sys.executable, str(Path(__file__).resolve()), "--worker", f"{provider}:{label}", "--owner", owner]
    if credential_id:
        argv += ["--credential-id", credential_id]
    try:
        (spawn or _SPAWN)(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          cwd=str(Path(__file__).resolve().parent), start_new_session=True, close_fds=True)
    except Exception as error:  # noqa: BLE001 - recorded as the wake's failure, never raised into a reading
        failed = _finish(provider, label, wake, owner, False,
                         f"could not start the background wake ({type(error).__name__})", now)
        return {"status": "failed", "retry_at": failed["retry_at"], "error": failed["detail"],
                "reason": str(reason), "what": wake.get("what")}
    return {**outcome, "what": wake.get("what")}


def _clock(stamp: Any) -> str:
    return time.strftime("%H:%M", time.localtime(stamp)) if isinstance(stamp, (int, float)) else "?"


def annotate(reading: dict, outcome: dict | None) -> dict:
    """Mark a reading with its wake: a ``wake`` field, and on a not-current reading one note saying when to retry."""
    if not outcome or not isinstance(reading, dict):
        return reading
    reading["wake"] = {key: outcome.get(key) for key in ("status", "reason", "what", "retry_at", "error")}
    if reading.get("ok") and not reading.get("stale"):
        return reading  # a current reading woken ahead of expiry needs no note
    if outcome["status"] in ("started", "in_flight"):
        note = f"meter wake in flight ({outcome.get('reason') or 'due'}); retry about {_clock(outcome.get('retry_at'))}"
    else:
        note = (f"meter wake failed: {outcome.get('error') or 'unknown'}; "
                f"next try after {_clock(outcome.get('retry_at'))}")
    notes = reading.setdefault("notes", [])
    if isinstance(notes, list) and note not in notes:
        notes.append(note)
    return reading


# @beacon[
#   id=oc-usage-wake@after_read,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The readers' one call after an ordinary read (read_provider and the registry's _read_new_raw): trigger a due meter's declared wake and annotate the reading; any wake problem is swallowed, so a reading never fails or waits for its wake.,
# ]
def after_read(provider: str, reading: Any, *, label: str | None = None, credential_id: str | None = None,
               now: float | None = None) -> Any:
    if not isinstance(reading, dict) or hook(provider) is None:
        return reading
    try:
        account = reading.get("account") if isinstance(reading.get("account"), dict) else {}
        label = label or account.get("label") or "main"
        if credential_id is None and isinstance(account.get("identity"), str):
            credential_id = account["identity"] if account["identity"].startswith("cred_") else None
        return annotate(reading, trigger(provider, reading, label=label, credential_id=credential_id, now=now))
    except Exception:  # noqa: BLE001 - a wake never fails a reading
        return reading


def wait_for(provider: str, label: str, wake: dict, limit: float) -> dict | None:
    """Wait (bounded) for a claim already in flight to finish; its final marker, or None when it outlives ``limit``."""
    marker, _ = _paths(provider, label, wake)
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        current = _read(marker)
        if not current or current.get("status") != "running" or current.get("expires_at", 0) <= time.time():
            return current
        time.sleep(1)
    return None


# @beacon[
#   id=oc-usage-wake@wake_now,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The explicit wake behind oc.sh usage --wake: run one provider's declared wake in the foreground under the same claim (waits for a wake already in flight, ignores a failure cooldown) and return done/failed with its detail; a provider with no declared wake returns none.,
# ]
def wake_now(provider: str, label: str = "main", *, credential_id: str | None = None,
             now: float | None = None) -> dict:
    wake = hook(provider)
    if wake is None:
        return {"status": "none", "detail": f"{provider} declares no meter wake"}
    now = time.time() if now is None else now
    outcome, owner = _claim(provider, label, wake, "explicit wake", now, explicit=True, credential_id=credential_id)
    if owner is None:
        finished = wait_for(provider, label, wake, float(wake.get("ttl") or DEFAULT_TTL))
        if finished and finished.get("status") in ("done", "failed"):
            return {"status": finished["status"], "detail": finished.get("detail") or "",
                    "what": wake.get("what"), "joined": True}
        return {"status": "in_flight", "detail": "another wake of this meter is still running",
                "what": wake.get("what"), "retry_at": outcome.get("retry_at")}
    result = _run(provider, label, wake, owner, credential_id)
    return {**result, "what": wake.get("what")}


def _run(provider: str, label: str, wake: dict, owner: str, credential_id: str | None) -> dict:
    try:
        result = wake["run"]({"provider": provider, "label": label, "credential_id": credential_id})
        ok = bool(isinstance(result, dict) and result.get("ok"))
        detail = (result or {}).get("detail") if isinstance(result, dict) else None
    except Exception as error:  # noqa: BLE001 - exception text may carry a response body
        ok, detail = False, f"wake failed ({type(error).__name__})"
    outcome = _finish(provider, label, wake, owner, ok, detail or ("renewed" if ok else "wake failed"), time.time())
    return {"status": outcome["status"], "detail": outcome["detail"], "retry_at": outcome["retry_at"]}


def run_worker(target: str, owner: str, credential_id: str | None = None) -> int:
    """The detached worker: run the claimed wake, record it, then read the meter once to refresh the shared cache."""
    import oc_usage  # noqa: F401 - registers every provider module and its wake
    provider, _, label = target.partition(":")
    wake = hook(provider)
    if wake is None:
        return 2
    result = _run(provider, label or "main", wake, owner, credential_id)
    if result["status"] == "done" and not api.PROVIDERS[provider].get("registry_only"):
        try:
            api.read_provider(provider, credential_id=credential_id, force=True)
        except Exception:  # noqa: BLE001 - the next ordinary read refreshes it instead
            pass
    return 0 if result["status"] == "done" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oc_usage_wake.py", description=__doc__.split("\n\n")[0],
                                     epilog="Started by the readers; the explicit wake is oc.sh usage --wake P[:LABEL].")
    parser.add_argument("--worker", metavar="P:LABEL", required=True, help="the claimed meter to wake")
    parser.add_argument("--owner", required=True, help="the claim's owner token")
    parser.add_argument("--credential-id", default=None)
    args = parser.parse_args(argv)
    return run_worker(args.worker, args.owner, args.credential_id)


if __name__ == "__main__":
    sys.exit(main())
