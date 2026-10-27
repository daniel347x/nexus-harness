"""Guarded Claude host restart — the operator's stop/start with a proved-exit gate.

The one-command form of the guarded restart recipe in ``docs/claude-headless-manager.md``. It closes
nothing on a guess and signals nothing on a guess:

1. read the live session list; refuse if **any** session with a live or unproved owner is unsettled
   (accepted input awaiting a result, pending/mismatched settings, a native retry, unsettled
   background tasks, a scheduled recovery or a pending escalation) — a restart never drops unsettled
   work. A record whose native owner is **proved dead** (``exited`` or ``launch_failed``: nothing
   left to close, kill or resume) keeps its markers as reported history only, never as a hold.
   With ``--close-idle``, a session held **only** by "native background task level is unknown"
   (finished work the CLI never re-reported) is first settled by the host (``settle_for_restart``):
   the collector's native readback, idle with an empty level = closable in step 2; only if the
   readback cannot settle it, the host's process-tree proof (idle, no recorded task, no child but
   ``claude_context_mcp.py``) allows one SIGTERM to that process, reported by name. Never a blind kill;
2. without ``--close-idle``, refuse while **any** native owner with a live or unproved record
   remains; with it, close **only** settled ``ready`` sessions through the host's own
   ``close_input`` (which itself refuses unsettled input) and wait for every native exit;
3. re-read ``list``/``health``, verify the host PID/start witness, and send **one** explicit
   operator SIGTERM to that exact process — never a watchdog, never because of silence;
4. wait until the host's PID/start witness is observed gone;
5. start a fresh host through ``claude_host.py start`` and health-confirm the exact new PID/start
   witness;
6. optionally ``--resume <uuid>`` (the host's stored Manager snapshot) or ``--launch-manager
   --model … --effort …`` (a freshly composed Manager prompt) through the existing manager
   launcher. Neither sends a turn unless the Manager explicitly requests an account-switch
   outcome notice with ``--account LABEL --resume UUID --notify-manager``. That one labelled
   notice uses the host's existing five-hour check delivery path, including post-stop failures.

Exit codes: 0 = restarted (and any requested follow-up succeeded); 3 = REFUSED, nothing was
signalled; 1 = a phase failed after the SIGTERM (inspect the exact state); 2 = usage; 130 =
interrupted. POSIX/WSL only — the host endpoint is a Unix socket. No inference, no global settings,
no pane, no OpenCode restart.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import uuid

REFUSED_EXIT = 3
ERROR_EXIT = 1
DEFAULT_TIMEOUT = 120.0
DEFAULT_POLL_SECONDS = 0.25
START_TIMEOUT_SECONDS = 60.0
CANCELLED_EXIT = 4


# @beacon[
#   id=opc@claude_restart_control,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Per-operation durable cancellation gate shared by pane and queued restart: flock serializes waiting-to-cancelled against waiting-to-stopping before any old-process close/stop; a cancelled gate can never start stopping.,
# ]
class RestartControl:
    """A private local control file, never a browser-supplied path or a log-based decision.

    Only waiting -> cancelled or waiting -> stopping is allowed. The lock is held solely for
    this atomic decision/write, not across a restart or any host contact. A stale/missing file
    fails closed. Stopping is sticky across refused attempts (idle EOFs may already be sent).
    """

    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def _locked(self):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(self.path) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _read(self):
        value = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(value, dict) or value.get('phase') not in ('waiting', 'stopping', 'cancelled'):
            raise ValueError('invalid restart cancellation control')
        return value['phase']

    def _write(self, phase):
        fd, name = tempfile.mkstemp(prefix='.restart-control-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump({'phase': phase}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def initialize(self):
        with self._locked():
            if self.path.exists():
                raise ValueError('restart cancellation control already exists')
            self._write('waiting')

    def phase(self):
        with self._locked():
            return self._read()

    def cancel(self):
        with self._locked():
            phase = self._read()
            if phase == 'waiting':
                self._write('cancelled')
            return phase != 'stopping'

    def begin_stopping(self):
        with self._locked():
            if self._read() == 'cancelled':
                raise RestartRefused('account switch cancelled; nothing was stopped or selected')
            self._write('stopping')


class RestartRefused(RuntimeError):
    """No host signal was sent; explicitly authorized idle EOFs may already have occurred."""


class RestartError(RuntimeError):
    """The host was signalled and a later phase failed: inspect the exact host state."""


def socket_path_of(client) -> str:
    """The endpoint under inspection, for messages and for starting the same endpoint's host."""
    return str(getattr(client, "socket_path", "") or "")


# @beacon[
#   id=opc@claude_restart_settlement,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The host's own close predicate in operator mode: holds only on losable work of a live or unproved owner; settings/escalation/protocol/financial markers are reported, never blocking.,
# ]
def settlement_blockers(record: dict) -> list[str]:
    """Use the host's process-close predicate, not a second restart-specific rule.

    A guarded restart is a deliberate operator close: it holds only on work a close could lose
    (inputs awaiting a result, native turns, background tasks, retries, permission requests,
    queued turns, scheduled recovery, ownership doubt). Settings, escalations, protocol and
    financial markers are reported (:func:`settlement_advisories`) but never block it."""
    from .settlement import settlement_blockers as process_blockers
    return process_blockers(record, automatic=False)


def settlement_advisories(record: dict) -> list[str]:
    from .settlement import settlement_advisories as advisories
    return advisories(record)


def owner_proved_dead(record: dict) -> bool:
    """Proved-dead proof: the record's native owner cannot exist any more.

    ``exited`` is the host's own proved-exit state; ``launch_failed`` is written only when a launch
    failed without creating a subprocess (owner gone, generation 0). Neither can be closed, killed
    or resumed by a host restart, so that record's retained markers are reported, never blocking.
    """
    return record.get("owner") == "gone" and record.get("state") in ("exited", "launch_failed")


def owner_hold(record: dict) -> str:
    return f"native owner {record.get('owner')!r} in state {record.get('state')!r}"


def partition_unsettled(rows):
    """Split host ``list`` rows into (blocking, historical) unsettled (record, reasons) pairs.

    A record with a live or unproved owner blocks on any marker. A record whose owner is proved
    dead keeps its markers as reported history: restarting the host cannot kill, drop or resume
    anything that a proved-dead owner still held.
    """
    blocking, historical = [], []
    for record in rows:
        reasons = settlement_blockers(record)
        if not reasons:
            continue
        (historical if owner_proved_dead(record) else blocking).append((record, reasons))
    return blocking, historical


UNKNOWN_LEVEL = "native background task level is unknown"


def session_name(record: dict) -> str:
    """The label plus the launch title (or kind/role) the pane and ``oc.sh`` show for it."""
    labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
    title = labels.get("title") or labels.get("kind") or record.get("socket") or ""
    return session_label(record) + (f" {title!r}" if title else "")


# @beacon[
#   id=opc@claude_restart_settle_unknown_levels,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Before refusing, asks the host to settle each live session held ONLY by an unknown task level (native readback; process-tree proof stop as the explicit fallback), awaits every stop's proved exit and re-reads the list. Never a blind kill.,
# ]
def settle_unknown_levels(client, unsettled, *, witness_fn, timeout, clock, sleep, interval):
    """Ask the host to settle each session whose only hold is the unknown task level.

    The host runs the collector's native readback (``settle_for_restart``): idle with an empty
    fresh level settles it (the ``--close-idle`` pass below then closes it through
    ``close_input``); only if the readback cannot settle it may the host stop it, after its own
    process-tree proof. Returns the outcome rows, each named; nothing else is touched here."""
    candidates = [record for record, reasons in unsettled
                  if reasons == [UNKNOWN_LEVEL] and not owner_proved_dead(record)]
    if not candidates:
        return []
    implemented = (client.call("health") or {}).get("implemented") or []
    if "settle_for_restart" not in implemented:
        return [{"session": session_name(record), "outcome": "unavailable",
                 "reason": "this host predates settle_for_restart (the next restart installs it)"}
                for record in candidates]
    outcomes, stopped = [], []
    for record in candidates:
        row = {"session": session_name(record)}
        if not pid_witness_alive(record, witness_fn):
            row.update(outcome="refused", reason="its recorded PID/start witness is not verifiably alive")
        else:
            answer = client.call("settle_for_restart", execution_id=record.get("execution_id"),
                                 generation=record.get("generation"), allow_stop=True) or {}
            row.update(outcome=answer.get("outcome") or "refused", reason=answer.get("reason"))
            if answer.get("proof"):
                row["proof"] = answer["proof"]
            if row["outcome"] == "stopped":
                stopped.append(record)
        outcomes.append(row)
    if stopped:
        wanted = {record.get("execution_id") for record in stopped}

        def stops_proved_gone():
            current = {row.get("execution_id"): row for row in client.call("list", all=True) or []}
            return all(execution_id in current and owner_proved_dead(current[execution_id])
                       and not pid_witness_alive(current[execution_id], witness_fn)
                       for execution_id in wanted)

        poll_until(
            stops_proved_gone, timeout=timeout, clock=clock, sleep=sleep, interval=interval,
            error=RestartRefused,
            message=("a process stopped on its process-tree proof did not reach a proved exit within "
                     f"{timeout:g}s; the host was not signalled - inspect it (never kill it): "
                     + "; ".join(session_name(record) for record in stopped)))
    return outcomes


def settle_note(outcomes) -> str:
    return "settle attempts: " + "; ".join(
        f"{row['session']}: {row['outcome']}" + (f" ({row['reason']})" if row.get("reason") else "")
        for row in outcomes)


def historical_note(historical) -> str:
    """One operator line naming reported, non-blocking markers on proved-dead records."""
    return ("dead historical records (reported, not blocking): " + "; ".join(
        f"{session_label(record)}: {', '.join(reasons)}" for record, reasons in historical))


def session_label(record: dict) -> str:
    sid = record.get("execution_id") or record.get("native_uuid") or "?"
    return f"{sid} (generation {record.get('generation')}, role {record.get('role')})"


def pid_witness_alive(record: dict, witness_fn) -> bool:
    """True while the recorded native PID is still the exact process it was at launch."""
    recorded = record.get("process_witness")
    if not recorded:
        return False
    try:
        return witness_fn(record.get("pid")) == recorded
    except OSError:
        return False


def session_summary(record: dict) -> dict:
    """A small, secret-free report row; full records may carry auth/provenance details."""
    return {key: record.get(key) for key in
            ("execution_id", "role", "generation", "state", "owner")}


def poll_until(predicate, *, timeout, clock, sleep, interval, error, message):
    """Bounded operator observation of the host — never an execution deadline on the host.

    Returns the first truthy predicate value. Raises ``error(message)`` when the timeout elapses;
    this function itself never signals, closes or writes anything.
    """
    deadline = clock() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if clock() >= deadline:
            raise error(message)
        sleep(interval)


def start_host_fresh(socket_path=None, state_root=None, *, python=None, host_script=None,
                     runner=subprocess.run, timeout=START_TIMEOUT_SECONDS) -> dict:
    """Start a fresh detached host through ``claude_host.py start`` and parse its start record.

    One explicit operator start: the host's own ``serve`` refuses an endpoint another host already
    answers, and never reuses or restarts an existing host.
    """
    host_script = Path(host_script) if host_script is not None else (
        Path(__file__).resolve().parent.parent / "claude_host.py")
    argv = [python or sys.executable, str(host_script)]
    if socket_path:
        argv += ["--socket-path", str(socket_path)]
    if state_root:
        argv += ["--state-root", str(state_root)]
    argv.append("start")
    completed = runner(argv, capture_output=True, text=True, timeout=timeout)
    lines = [line for line in (completed.stdout or "").splitlines() if line.strip()]
    if completed.returncode != 0 or not lines:
        detail = (completed.stderr or "").strip()
        raise RestartError(
            f"claude_host.py start failed (exit {completed.returncode}): {detail or 'no output'}")
    try:
        payload = json.loads(lines[-1])
    except ValueError as error:
        raise RestartError(f"claude_host.py start printed no start record: {lines[-1]!r}") from error
    if not payload.get("host_pid"):
        raise RestartError(f"claude_host.py start printed no host PID: {payload!r}")
    return payload


def _sigterm(pid):
    """Dan's explicit operator stop: one SIGTERM to the verified host PID; never a watchdog."""
    os.kill(pid, signal.SIGTERM)


def _posix_witness(pid):
    """Lazy POSIX import so this module stays importable (and testable) anywhere."""
    from .host import witness
    return witness(pid)


# @beacon[
#   id=opc@claude_restart_guarded,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Serialize guarded account selection against launches; validate shared stores read-only before any owner close, then retire exact observer-only owners and settle work. Selection follows proved host exit/replacement health; partial stop receipts retain one recovery index.,
# ]
def guarded_restart(client, *, close_idle=False, timeout=DEFAULT_TIMEOUT, state_root=None,
                    witness_fn=None, clock=time.monotonic, sleep=time.sleep,
                    interval=DEFAULT_POLL_SECONDS, kill_fn=None, starter=None, account=None,
                    notify_manager=None, control=None, operation_id=None) -> dict:
    from .accounts import transition_lock, resolve_account, prepare_shared_directory
    try:
        if state_root is not None:
            observed = (client.call('health') or {}).get('state_root')
            if observed and str(Path(observed)) != str(Path(state_root)):
                raise RestartRefused(f'--state-root {state_root} is not the inspected host state-root {observed}')
        with transition_lock(root=state_root):
            selected = resolve_account(account) if account is not None else None
            if selected is not None and selected.get('config_dir'):
                # Detect existing store/config conflicts while the old host is still usable.
                # Apply the same plan only after its owners and the host have proved stopped.
                prepare_shared_directory(selected['config_dir'], check_only=True)
            return _guarded_restart(client, close_idle=close_idle, timeout=timeout, state_root=state_root,
                witness_fn=witness_fn, clock=clock, sleep=sleep, interval=interval,
                kill_fn=kill_fn, starter=starter, account=selected, notify_manager=notify_manager,
                control=control, operation_id=operation_id)
    except (ValueError, RuntimeError, OSError) as error:
        if isinstance(error, (RestartRefused, RestartError)):
            raise
        raise RestartRefused(str(error)) from error


def _guarded_restart(client, *, close_idle=False, timeout=DEFAULT_TIMEOUT, state_root=None,
                     witness_fn=None, clock=time.monotonic, sleep=time.sleep,
                     interval=DEFAULT_POLL_SECONDS, kill_fn=None, starter=None, account=None,
                      notify_manager=None, control=None, operation_id=None) -> dict:
    """Run the guarded restart; every pre-SIGTERM failure is a refusal, nothing signalled.

    ``witness_fn``/``clock``/``sleep``/``kill_fn``/``starter`` are injection seams for the inert
    tests; production callers leave them alone. ``starter`` defaults to
    ``start_host_fresh(socket, state_root)`` on the inspected endpoint. ``control`` is the pane's
    optional cross-process gate, claimed before the first idle close/settle or host signal.
    """
    witness_fn = witness_fn or _posix_witness
    kill_fn = kill_fn or _sigterm
    socket_path = socket_path_of(client)
    report = {"socket_path": socket_path, "close_idle": bool(close_idle), "phases": {}}

    try:
        rows = list(client.call("list", all=True) or [])
    except Exception as error:  # transport only; nothing has been read or touched yet
        raise RestartRefused(
            f"no reachable host at {socket_path!r}; refusing to start a second host blindly - "
            f"nothing was signalled. If the host is genuinely stopped, start it explicitly with "
            f"claude_host.sh start ({type(error).__name__}: {error})") from error

    try:
        recipient, target = None, None
        if notify_manager:
            recipient = 'cc-' + str(uuid.UUID(notify_manager.removeprefix('cc-')))
            target = next((row for row in rows if row.get('execution_id') == recipient), None)
            if account is None or target is None or target.get('role') != 'Manager':
                raise RestartRefused('--notify-manager needs an account and a registered --resume Manager')
        unsettled, historical = partition_unsettled(rows)
        settled = []
        if unsettled and close_idle and (control is None or all(reasons == [UNKNOWN_LEVEL] for _, reasons in unsettled)):
            # Finished work never blocks a restart: a session held only by an unknown task level
            # is settled by the host's native readback (or, failing that, its process-tree proof).
            if control is not None:
                control.begin_stopping()
            settled = settle_unknown_levels(client, unsettled, witness_fn=witness_fn,
                                            timeout=timeout, clock=clock, sleep=sleep,
                                            interval=interval)
            if settled:
                report["phases"]["settled_unknown_level"] = settled
                stopped = [row["session"] for row in settled if row["outcome"] == "stopped"]
                if stopped:
                    report["phases"]["stopped_on_process_tree_proof"] = stopped
                rows = list(client.call("list", all=True) or [])
                unsettled, historical = partition_unsettled(rows)
        if account is not None and close_idle:
            capabilities = client.call('health') or {}
            if 'prepare_observer_switch' in (capabilities.get('implemented') or []):
                previous = (client.call('observer_recoveries', operation_id=operation_id)
                    if operation_id and 'observer_recoveries' in (capabilities.get('implemented') or []) else None)
                facts = (previous or {}).get('facts') or {}
                if facts.get('outcome') == 'complete':
                    # A lost wrapper/IPC response is not another semantic account switch.
                    return {**report, 'phases': facts.get('phases') or {}, 'account': facts.get('account'),
                            'observer_recovery': {'operation_id': operation_id, 'state_root': capabilities['state_root']},
                            'replayed_completed_operation': True}
                inventory = client.call('observer_switch_inventory')
                if inventory.get('blockers'):
                    raise RestartRefused(observer_blocker_text(inventory['blockers']))
                if control is not None:
                    control.begin_stopping()
                operation_id = operation_id or str(uuid.uuid4())
                report['observer_recovery'] = {'operation_id': operation_id, 'state_root': capabilities['state_root']}
                prepared = client.call('prepare_observer_switch', operation_id=operation_id,
                    requested_account=account['label'], authority='explicit account switch ' + operation_id)
                if prepared.get('outcome') != 'prepared':
                    raise RestartRefused(observer_blocker_text(prepared.get('blockers') or []))
                pending = prepared.get('candidates') or []
                for candidate in pending:
                    answer = client.call('retire_observer_owner', operation_id=operation_id,
                        **candidate, authority='explicit account switch ' + operation_id)
                    if answer.get('outcome') == 'held':
                        raise RestartRefused(f"{candidate['execution_id']}: {answer.get('reason')}")
                def observer_owners_ended():
                    statuses = [client.call('observer_retirement', operation_id=operation_id, **candidate)
                                for candidate in pending]
                    report['phases']['observer_retirements'] = statuses
                    if any(row.get('outcome') == 'uncertain' for row in statuses):
                        raise RestartRefused('observer stop outcome is uncertain; exact receipts retained in recovery index ' + operation_id)
                    return all(row.get('outcome') == 'ended' for row in statuses)
                poll_until(observer_owners_ended, timeout=timeout, clock=clock, sleep=sleep, interval=interval,
                    error=RestartRefused, message='observer shutdown still pending; real stop receipts retained in recovery index ' + operation_id)
                rows = list(client.call('list', all=True) or [])
                unsettled, historical = partition_unsettled(rows)
        if unsettled:
            detail = ("refusing to restart: unsettled work must be reviewed first - " + "; ".join(
                f"{session_name(record)}: {', '.join(reasons)}" + task_detail(record) for record, reasons in unsettled))
            if settled:
                detail += ". " + settle_note(settled)
            elif not close_idle and any(reasons == [UNKNOWN_LEVEL] for _, reasons in unsettled):
                detail += (". With --close-idle the host first settles a session held only by an "
                           "unknown background task level (native readback, then the process-tree proof)")
            if historical:
                detail += ". " + historical_note(historical)
            raise RestartRefused(detail)

        initial = client.call("health")
        if initial.get("supervision_error"):
            # Reported, never a hold: a restart rebuilds supervision from the durable records, and the
            # failure stays in health/the incident feed. Refusing would leave only an off-doctrine kill.
            report["phases"]["supervision_error_reported"] = {
                "error": initial["supervision_error"], "detail": initial.get("supervision_error_detail")}
        if state_root is not None:
            observed = initial.get("state_root")
            if observed and str(Path(observed)) != str(Path(state_root)):
                raise RestartRefused(
                    f"--state-root {state_root} is not the inspected host's state root {observed}")
        report["phases"]["inspected"] = {
            "host_pid": initial.get("host_pid"),
            "state_root": initial.get("state_root"),
            "sessions": [session_summary(record) for record in rows],
        }

        holds = [record for record in rows if not owner_proved_dead(record)]
        if holds and not close_idle:
            detail = ("refusing to restart: native owner(s) still present - " + "; ".join(
                f"{session_label(record)}: {owner_hold(record)}" for record in holds) +
                ". Pass --close-idle ONLY if each session is idle and should end: it is closed "
                "through the host's own close_input and its exit is awaited, never killed.")
            if historical:
                detail += " " + historical_note(historical)
            raise RestartRefused(detail)
        closed = []
        for record in holds:
            state = record.get("state")
            if state in ("input_closing", "exited_draining"):
                continue  # already closing/draining; wait for the proved exit below
            if (state not in ("ready", "launch_blocked") or record.get("owner") == "gone"
                    or (state == "ready" and not record.get("initialized"))):
                raise RestartRefused(
                    f"refusing to close or signal {session_label(record)}: {state!r} is not an idle "
                    "ready session; review it before restarting")
            if not pid_witness_alive(record, witness_fn):
                raise RestartRefused(
                    f"refusing to close {session_label(record)}: its recorded PID/start witness is "
                    "not verifiably alive; review it before restarting")
            if control is not None:
                control.begin_stopping()
            client.call("close_input", execution_id=record.get("execution_id"),
                        generation=record.get("generation"))
            closed.append(session_label(record))
        report["phases"]["closed_idle"] = closed

        if holds:
            def owners_proved_gone():
                current = client.call("list", all=True) or []
                return all(owner_proved_dead(record) and not pid_witness_alive(record, witness_fn)
                           for record in current)

            poll_until(
                owners_proved_gone, timeout=timeout, clock=clock, sleep=sleep, interval=interval,
                error=RestartRefused,
                message=(f"native owner(s) did not reach a proved exit within {timeout:g}s; nothing "
                         "was signalled - inspect receipts/state (a drain may still be settling; "
                         "never kill it)"))

        # Final guard: fresh reads immediately before the signal.
        final_rows = list(client.call("list", all=True) or [])
        late_unsettled, late_historical = partition_unsettled(final_rows)
        if late_unsettled:
            detail = ('work became unsettled during restart; nothing was signalled - ' + '; '.join(
                f'{session_label(record)}: {", ".join(reasons)}'
                for record, reasons in late_unsettled))
            if late_historical:
                detail += ". " + historical_note(late_historical)
            raise RestartRefused(detail)
        advisories = [{"session": session_label(record), "markers": settlement_advisories(record)}
                      for record in final_rows if settlement_advisories(record)]
        if advisories:
            report["phases"]["reported_not_blocking"] = advisories
        if late_historical:
            report["phases"]["historical_records"] = [
                {"session": session_label(record), "markers": reasons}
                for record, reasons in late_historical]
        remaining = [record for record in final_rows if not owner_proved_dead(record)]
        still_alive = [record for record in final_rows if pid_witness_alive(record, witness_fn)]
        if remaining or still_alive:
            raise RestartRefused(
                "ownership changed while restarting; nothing was signalled - " + "; ".join(
                    f"{session_label(record)}: {owner_hold(record)}"
                    for record in (remaining or still_alive)))
        final = client.call("health")
        if final.get("supervision_error"):
            report["phases"]["supervision_error_reported"] = {
                "error": final["supervision_error"], "detail": final.get("supervision_error_detail")}
        if (final.get("host_pid") != initial.get("host_pid")
                or final.get("process_witness") != initial.get("process_witness")):
            raise RestartRefused(
                "the host changed between inspection and the signal; refusing to signal an "
                "unverified process")
        host_pid = final.get("host_pid")
        if (not host_pid or not final.get("process_witness")
                or witness_fn(host_pid) != final.get("process_witness")):
            raise RestartRefused(
                "cannot verify the live host's PID/start witness; refusing to signal it")
        if control is not None:
            control.begin_stopping()
        if notify_manager and not report.get('observer_recovery'):
            root = initial.get('state_root')
            if not root:
                raise RestartRefused('the inspected host did not report its state root for the switch notice')
            report['manager_notice'] = {'notice_id': str(uuid.uuid4()), 'state_root': root,
                                        'recipient': recipient, 'requested_account': account['label'],
                                        'previous_generation': target.get('generation', 0)}
            # Retain the exact message identity BEFORE SIGTERM. It is not deliverable until the
            # outcome is finalized, so the replacement cannot race ahead with a false failure.
            switch_notice(report, outcome='pending')
    except RestartRefused as error:
        error.report = report
        finish_observer_recovery(report, outcome='refused', failure=str(error), client=client)
        raise
    except Exception as error:
        finish_observer_recovery(report, outcome='refused', failure=f'{type(error).__name__}: {error}', client=client)
        raise RestartRefused(
            f"restart refused before any signal: {type(error).__name__}: {error}; nothing was "
            "signalled") from error
    except BaseException as error:
        finish_observer_recovery(report, outcome='cancelled', failure=type(error).__name__, client=client)
        raise

    try:
        kill_fn(host_pid)
        report["phases"]["host_sigterm"] = {"pid": host_pid, "process_witness": final["process_witness"]}
        poll_until(
            lambda: witness_fn(host_pid) != final["process_witness"], timeout=timeout, clock=clock,
            sleep=sleep, interval=interval, error=RestartError,
            message=(f"host {host_pid} was sent SIGTERM but its PID/start witness was still present "
                     f"after {timeout:g}s; refusing to start a replacement - inspect it"))
        report["phases"]["host_exit_observed"] = True

        if account is not None:
            from .accounts import prepare_shared_directory, commit_selection
            if account.get('config_dir'):
                report['phases']['shared_stores'] = prepare_shared_directory(account['config_dir'])
            report['account'] = commit_selection(account)

        starter = starter or (
            lambda: start_host_fresh(socket_path, state_root or initial.get("state_root")))
        started = starter() or {}
        new_pid = started.get("host_pid")
        if not new_pid:
            raise RestartError(f"the fresh host start reported no host PID: {started!r}")

        def new_host_healthy():
            try:
                observed = client.call("health")
            except (OSError, RuntimeError):
                return None  # the fresh endpoint may not be bound yet; keep observing
            if (observed.get("host_pid") == new_pid and observed.get("process_witness")
                    and witness_fn(new_pid) == observed.get("process_witness")):
                return observed
            return None

        health = poll_until(
            new_host_healthy, timeout=timeout, clock=clock, sleep=sleep, interval=interval,
            error=RestartError,
            message=(f"the fresh host did not health-confirm its exact PID/start witness within "
                     f"{timeout:g}s; inspect the endpoint before use"))
        if health.get("supervision_error"):
            raise RestartError(
                f"the fresh host {new_pid} reports a supervision failure "
                f"({health['supervision_error']!r}); inspect it before use")
        report["phases"]["host_started"] = {
            "pid": new_pid, "process_witness": health.get("process_witness"),
            "state_root": health.get("state_root"),
        }
    except Exception as error:
        problem = error if isinstance(error, RestartError) else RestartError(
            f"a phase after the operator SIGTERM failed: {type(error).__name__}: {error}; inspect "
            "the host's exact state before retrying")
        problem.report = report
        finish_observer_recovery(report, outcome='failed', failure=str(problem), client=client)
        if report.get('manager_notice'):
            try:
                report['manager_notice'] = switch_notice(report, outcome='failed', failure=str(problem))
            except Exception as notice_error:
                report['manager_notice_error'] = f'{type(notice_error).__name__}: {notice_error}'
        if problem is error:
            raise
        raise problem from error
    finish_observer_recovery(report, outcome='complete', client=client)
    return report


def task_detail(record):
    return ''.join(f"; task {task_id} run {task.get('run_id', '?')} ({task.get('task_type', 'unknown type')}): "
                   + str(task.get('description') or 'full task input needs inspection')
                   for task_id, task in (record.get('background_tasks') or {}).items())


def observer_blocker_text(blockers):
    return 'account switch held by: ' + '; '.join(
        f"{row['execution_id']} {row.get('title') or ''}: " + ', '.join(row.get('reasons') or []) +
        '; ' + str(row.get('observer_reason') or 'state changed during admission') +
        ''.join(f"; task {task['task_id']} run {task['run_id']} [{task['kind']}]: " +
                str(task.get('reason') or task.get('purpose') or 'observer') for task in row.get('tasks') or [])
        for row in blockers)


def finish_observer_recovery(report, *, outcome, failure=None, client=None):
    """Local queue only: publication/Manager absence can never change account-switch success."""
    recovery = report.get('observer_recovery')
    if not recovery:
        return
    from .store import Store
    from .observer_recovery import ObserverRecovery
    try:
        if client is not None and outcome != 'complete':
            try:
                client.call('finish_observer_switch', operation_id=recovery['operation_id'], outcome=outcome, failure=failure)
            except Exception:
                pass  # stopped host or lost reply: durable local store below is independent
        store = Store(recovery['state_root'])
        try:
            observations = [row for row in store.records('observations')
                if row.get('retirement', {}).get('operation_id') == recovery['operation_id']]
            manager = ObserverRecovery(store)
            manager.update(recovery['operation_id'], observations=observations,
                outcome=outcome, failure=failure, account=report.get('account'), phases=report.get('phases'))
            # One semantic notice per operation, with a stable caller UUID and current-Manager routing.
            # A failed/partial stop remains in the index too; no report waits for Workflowy.
            key = 'observer-switch:' + recovery['operation_id']
            notice = store.get('quota_checks', '', key)
            if notice is None:
                notice = {'episode_id': key, 'kind': 'observer_recovery', 'operation_id': recovery['operation_id'],
                    'detected_at': time.time(), 'message_uuid': str(uuid.uuid5(uuid.NAMESPACE_URL, key)),
                    'recipient': None, 'status': 'pending_switch', 'due_at': None}
            if outcome == 'complete' and notice['status'] == 'pending_switch':
                notice.update(status='scheduled', due_at=time.time())
            store.put('quota_checks', '', notice, key)
            recovery['notice_episode'] = key
        finally:
            store.db.close()
    except Exception as error:
        recovery['finalization_pending'] = type(error).__name__


# @beacon[
#   id=opc@account_switch_notice,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Stage/finalize the explicit switch's one durable Manager notice in the inspected host store, even while stopped; include active-account quota and closed sessions, then let the existing quota-wake reconnect/exact-receipt path deliver it.,
# ]
def switch_notice(report, *, outcome, failure=None):
    """No direct Send or new transport: finalize the host's existing independent notice queue."""
    from .store import Store
    from .quota_wake import record_account_switch_notice
    notice = report['manager_notice']
    account, quota = None, None
    if outcome != 'pending':
        try:
            from .accounts import selected_account
            account = selected_account()
            from oc_usage import claude_usage
            quota = claude_usage(account=account)
        except Exception as error:
            quota = {'ok': False, 'error': f'quota read failed ({type(error).__name__})'}
    store = Store(notice['state_root'])
    try:
        episode = record_account_switch_notice(store, notice_id=notice['notice_id'],
            recipient=notice['recipient'], requested_account=notice['requested_account'],
            outcome=outcome, report=report, account=({k: account.get(k) for k in ('label', 'identity', 'epoch')}
                                                  if account else None),
            quota=({k: quota[k] for k in ('ok', 'windows', 'error') if k in quota} if quota else None), failure=failure)
        return {**notice, **{k: episode.get(k) for k in ('message_uuid', 'outcome', 'status')}}
    finally:
        store.db.close()


def run_followup(client, *, resume=None, launch_manager=False, model=None, effort=None) -> dict:
    """Ask the (fresh) host for one Manager resume or launch through the manager launcher.

    Reuses ``claude_manager_headless`` exactly: a resume uses the host's stored prompt snapshot and
    the record's own choices; a fresh launch composes the real Manager doctrine. Neither sends.
    """
    if resume and launch_manager:
        raise ValueError("--resume and --launch-manager are mutually exclusive")
    if resume:
        import claude_manager_headless as launcher
        return launcher.run_resume(client, argparse.Namespace(socket_path=None, uuid=resume))
    if launch_manager:
        if not model or not effort:
            raise ValueError("--launch-manager requires explicit --model and --effort")
        import claude_manager_headless as launcher
        return launcher.run_launch(client, argparse.Namespace(
            socket_path=None, uuid=None, cwd=None, model=model, effort=effort, agent=None,
            program=None, socket_handle=None, parent=None, workflowy_url=None))
    raise ValueError("the follow-up requires --resume <uuid> or --launch-manager")


def observed_resume(client, notice):
    """After a lost launch reply, inspect the exact generation; never issue a second launch."""
    try:
        record = client.call('state', execution_id=notice['recipient'])
        generation = record.get('generation')
        if (record.get('role') == 'Manager' and record.get('owner') == 'host'
                and isinstance(generation, int) and generation > notice['previous_generation']
                and record.get('state') not in ('exited', 'launch_failed', 'launch_blocked')):
            return {'status': 'resume_observed_after_lost_reply', 'sent': False,
                    'execution_id': notice['recipient'], 'generation': generation}
    except Exception:
        pass  # unresolved is not success; the failure notice asks for current-state reconciliation
    return None


def open_client(args):
    """Open the local host client for the chosen endpoint; imported lazily (POSIX-only host)."""
    from .client import Client
    return Client(args.socket_path) if args.socket_path else Client()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="claude_restart.sh", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--socket-path", type=Path, default=None,
                        help="operator-only test override for the host endpoint; default is the host's own")
    parser.add_argument("--state-root", type=Path, default=None,
                        help="operator-only test override for the state root; must match the inspected host")
    parser.add_argument("--close-idle", action="store_true",
                        help="close settled, ready sessions through close_input before stopping the host "
                             "(a session held only by an unknown task level is first settled by the host's "
                             "native readback, or stopped on its process-tree proof); without it any "
                             "native owner refuses the restart")
    parser.add_argument('--strict', action='store_true',
                        help='reject residual OpenCode warnings in the composition preflight')
    parser.add_argument('--account', choices=('personal', 'work'), default=None,
                         help='select an enrolled native Max login only after the old host stops')
    parser.add_argument('--notify-manager', action='store_true',
                         help='with --account and --resume: one labelled switch outcome message wakes the Manager')
    parser.add_argument('--_control', type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument('--_operation-id', default=None, help=argparse.SUPPRESS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"bounded observation seconds per wait (default {DEFAULT_TIMEOUT:g}); the host "
                             "itself gets no execution deadline")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--resume", metavar="UUID", default=None,
                       help="after a successful restart, resume the host-owned exact UUID with its stored "
                             "Manager snapshot; nothing is sent unless --notify-manager is requested")
    group.add_argument("--launch-manager", action="store_true",
                       help="after a successful restart, compose and request one fresh Manager launch; "
                            "nothing is sent")
    parser.add_argument("--model", default=None,
                        help="with --launch-manager: explicit native model (e.g. claude-opus-5-5)")
    parser.add_argument("--effort", default=None,
                        help="with --launch-manager: explicit native effort (e.g. high)")
    return parser


# @beacon[
#   id=opc@claude_restart_main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Operator guarded restart/account switch with optional private pane cancellation gate before old-process stopping; then same-UUID Manager resume or fresh launch and explicit-only Manager outcome notice. Pre-stop refusal changes no selector.,
# ]
def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.notify_manager and not (args.account and args.resume):
        parser.error('--notify-manager requires --account and --resume')
    if (args.model or args.effort) and not args.launch_manager:
        parser.error("--model/--effort require --launch-manager")
    if args.launch_manager and not (args.model and args.effort):
        parser.error("--launch-manager requires explicit --model and --effort")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")

    # Refuse bad follow-up choices BEFORE closing any idle session or signalling the host.
    if args.resume:
        import claude_manager_headless as launcher
        try:
            launcher.exact_uuid(args.resume)
        except ValueError as error:
            parser.error(str(error))
    if args.launch_manager:
        from .launch import _validated_model, _validated_effort
        try:
            _validated_model(args.model)
            _validated_effort(args.effort)
        except ValueError as error:
            parser.error(str(error))

    # Composition runs BEFORE host contact. Only --launch-manager composes a prompt, so only it (or an
    # explicit --strict) can be refused by a composition that fails outright (no frontmatter, or strict
    # warnings); doctrine drift is a loud warning, never a refusal. A plain restart or --resume (the
    # stored snapshot) composes nothing: its preflight only warns.
    try:
        import claude_manager_headless as launcher
        prepared = launcher.run_prepare(argparse.Namespace(out=None, strict=args.strict))
    except Exception as error:
        if args.launch_manager or args.strict:
            print(str(error), file=sys.stderr)  # preserve the composer's exact frontmatter/strict error
            return REFUSED_EXIT
        print(f"WARNING: the Manager prompt does not compose ({error}); this restart composes no prompt, so it "
              "goes ahead. Fix it before the next fresh Manager launch.", file=sys.stderr)
        prepared = {"status": "not_composed", "error": str(error)}

    try:
        client = open_client(args)
        report = guarded_restart(client, close_idle=args.close_idle, timeout=args.timeout,
                                 state_root=args.state_root, **({'account': args.account} if args.account else {}),
                                 **({'notify_manager': args.resume} if args.notify_manager else {}),
                                 **({'control': RestartControl(args._control)} if args._control else {}),
                                 **({'operation_id': args._operation_id} if args._operation_id else {}))
        report['prompt_preflight'] = prepared
    except RestartRefused as error:
        if getattr(error, 'report', {}).get('observer_recovery'):
            print(json.dumps(error.report, ensure_ascii=False, indent=2))
            print(f"REFUSED - observer stop receipts retained; the host/account transition did not finish: {error}", file=sys.stderr)
        else:
            print(f"REFUSED - nothing was signalled: {error}", file=sys.stderr)
        return REFUSED_EXIT
    except RestartError as error:
        if getattr(error, 'report', None):
            print(json.dumps(error.report, ensure_ascii=False, indent=2))
        print(f"ERROR - the host was signalled; inspect before retrying: {error}", file=sys.stderr)
        return ERROR_EXIT
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return ERROR_EXIT

    if report.get('observer_recovery') and args.resume:
        # The one recovery-index notice reconnects the current Manager through the existing
        # exact-receipt path. Do not race it with an independent historical-UUID resume.
        report['followup'] = {'status': 'current_Manager_notice_pending', 'sent': False}
    elif args.resume or args.launch_manager:
        try:
            report["followup"] = run_followup(
                client, resume=args.resume, launch_manager=args.launch_manager,
                model=args.model, effort=args.effort)
        except Exception as error:
            report["followup_error"] = f"{type(error).__name__}: {error}"
            observed = observed_resume(client, report['manager_notice']) if args.notify_manager else None
            if observed:
                report['followup'] = observed
                report['followup_warning'] = report.pop('followup_error')
            elif args.notify_manager:
                try:
                    report['manager_notice'] = switch_notice(report, outcome='failed', failure=report['followup_error'])
                except Exception as notice_error:
                    report['manager_notice_error'] = f'{type(notice_error).__name__}: {notice_error}'
            if not observed:
                print(json.dumps(report, ensure_ascii=False, indent=2))
                print(f"the host restarted, but the follow-up failed: {report['followup_error']}",
                      file=sys.stderr)
                return ERROR_EXIT
    if args.notify_manager and not report.get('observer_recovery'):
        try:
            report['manager_notice'] = switch_notice(report, outcome='complete')
        except Exception as error:
            report['manager_notice_error'] = f'{type(error).__name__}: {error}'
            print(json.dumps(report, ensure_ascii=False, indent=2))
            print('the host switched, but its Manager notice could not be finalized; inspect before retrying',
                  file=sys.stderr)
            return ERROR_EXIT
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
