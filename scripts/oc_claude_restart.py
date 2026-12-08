#!/usr/bin/env python3
"""oc_claude_restart.py — one queued warm/guarded Claude host lifecycle.

  oc.sh claude_restart --warm                                        # keep sessions; no end-turn wait

Warm mode starts immediately, keeps native processes and authorizes no Manager follow-up.
Status/recover retain its mode and operation ID. Guarded mode below moves/ends processes.

claude_restart.sh refuses (exit 3) while any session is unsettled, and the Manager's own turn IS one. So this script
detaches one operation-keyed job and returns QUEUED, not restarted. Only typed same-ID
pre-stop settlement/transition-lock holds retry. Permanent or unknown refusals and
post-stop outcomes do not blindly rerun argv. A viable replacement is observed by the engine
beyond the pre-stop queue budget. Popups use its service/Manager/notice facts, not option text.

  oc.sh claude_restart --close-idle                                   # restart only; Dan opens a New Manager
  oc.sh claude_restart --close-idle --resume ‹uuid›                    # and resume this same conversation
  oc.sh claude_restart --close-idle --launch-manager --model claude-opus-5-5 --effort high
  oc.sh claude_restart --account ‹label› --close-idle                 # switch login; the current Manager is notified

Every argument except --timeout and --interval is passed to claude_restart.sh unchanged. In guarded mode, run it as
the LAST action of the turn; warm mode has no end-turn wait. Log: /tmp/opencode/oc_claude_restart.log

  oc.sh claude_restart --status ‹ID› | --operations                  # read-only: run in the foreground, never queued
"""
from __future__ import annotations

import argparse, json, os, subprocess, sys, time, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_restart import popup  # noqa: E402
from claude_headless.host_start import clean_host_env  # noqa: E402
from claude_headless.restart import RestartControl, CANCELLED_EXIT  # noqa: E402

HERE = Path(__file__).resolve().parent
LOG = Path("/tmp/opencode/oc_claude_restart.log")
REFUSED = 3


def refusal_reason(out: str) -> str:
    """The first line of a REFUSED message, without the long list of dead historical records."""
    for line in out.splitlines():
        if "REFUSED" in line or "refusing" in line:
            return line.split(" dead historical records")[0][:600]
    return (out.strip().splitlines() or ["(no output)"])[-1][:600]


def read_only(args) -> bool:
    """--status ID and --operations only read the retained journal (the engine's read-only modes): they never need
    the queue, its operation ID or its pop-up; --recover acts and stays queued."""
    from claude_headless.restart import build_parser
    parsed, _ = build_parser().parse_known_args(args)
    return bool(parsed.status or parsed.operations) and not parsed.recover


def bind_operation(args):
    """Parse both ID aliases/equals forms; every request retains its ID before detach."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--operation-id', '--_operation-id', dest='operation_id')
    parser.add_argument('--recover')
    parser.add_argument('--status')
    parsed, _ = parser.parse_known_args(args)
    operation_id = parsed.recover or parsed.status or parsed.operation_id or str(uuid.uuid4())
    if not (parsed.recover or parsed.status or parsed.operation_id):
        args = [*args, '--operation-id', operation_id]
    return args, operation_id


def queue_request(args):
    """Resolve warm grammar/mode before detach; only recover/status read the stored request."""
    from claude_headless.restart import build_parser, validate_warm_options
    parser = build_parser()
    parsed = parser.parse_args(args)
    validate_warm_options(parser, parsed)
    if parsed.warm and (parsed.status or parsed.operations or parsed.recover):
        parser.error('status/operations/recover use the stored request; do not resupply --warm')
    if parsed.recover or parsed.status:
        from claude_headless.restart_state import read_operations
        from claude_headless.host import STATE_ROOT
        record = read_operations(parsed.state_root or STATE_ROOT, parsed.recover or parsed.status)
        if record and record.get('transition'):
            return record['transition']['request']
    return {'mode': 'warm' if parsed.warm else 'guarded',
            'namespace': {key: str(getattr(parsed, key)) if getattr(parsed, key) else None
                          for key in ('socket_path', 'state_root')}}


def restart_envelope(text, operation_id=None):
    """Machine envelope only; prose/exit code can never authorize retry or success claims."""
    found = None
    decoder = json.JSONDecoder()
    for offset, char in enumerate(text):
        if char != '{':
            continue
        try:
            candidate, _ = decoder.raw_decode(text[offset:])
        except ValueError:
            continue
        if (isinstance(candidate, dict) and candidate.get('schema') == 'claude-restart/1'
                and (operation_id is None or candidate.get('operation_id') == operation_id)):
            request = candidate.get('request')
            if (type(candidate.get('admitted')) is not bool or not isinstance(request, dict)
                    or request.get('kind') not in ('restart', 'account_switch')
                    or not all(key in request for key in ('account', 'close_idle', 'namespace', 'manager', 'notify'))
                    or type(request['close_idle']) is not bool or type(request['notify']) is not bool
                    or not isinstance(request['namespace'], dict) or not isinstance(request['manager'], dict)
                    or not all(isinstance(candidate.get(key), dict) for key in ('service', 'manager', 'notice', 'publication', 'retry'))
                    or not all(isinstance(candidate.get(key), list) for key in ('effects', 'errors'))
                    or not all(isinstance(effect, dict) for effect in candidate['effects'])
                    or not all(isinstance(error, dict) for error in candidate['errors'])
                    or not isinstance(candidate.get('phase'), str)
                    or candidate.get('requested_transition') not in ('pending', 'succeeded', 'failed', 'refused', 'cancelled')):
                continue  # missing facts are malformed evidence, never proof that no stop happened
            found = candidate
    return found


def retryable(envelope):
    if not envelope:
        return False
    retry = envelope.get('retry') or {}
    return (retry.get('safe_pre_stop_retry') is True and
        envelope.get('requested_transition') == 'refused' and
        retry.get('classification') in ('settlement', 'transition_lock') and
        envelope.get('phase') in ('waiting', 'settling') and
        not any(effect.get('kind') in ('host_signal', 'selector_commit', 'start_host')
                for effect in envelope.get('effects') or []))


def outcome_text(envelope, operation_id):
    if envelope and (envelope.get('request') or {}).get('mode') == 'warm':
        from claude_headless.restart_state import warm_outcome_text
        return warm_outcome_text(envelope)
    if not envelope:
        return f'Outcome unknown. Operation {operation_id}; query its status, do not repeat the switch.'
    service, manager, notice = (envelope.get(k) or {} for k in ('service', 'manager', 'notice'))
    label = (service.get('account') or {}).get('label') or 'unknown account'
    if service.get('state') == 'ready':
        prefix = (f'Switch failed; {label} service restored' if envelope.get('direction') == 'restore_old' else
                  f'{label} host ready')
    elif service.get('state') == 'starting':
        prefix = 'Replacement still starting; not ready yet'
    else:
        prefix = f"{envelope.get('requested_transition', 'unknown')}: phase {envelope.get('phase', 'unknown')}; service {service.get('state', 'unknown')}"
    details = f"Manager {manager.get('state', 'unknown')}; notice {notice.get('delivery_status') or notice.get('status') or 'not scheduled'}."
    # Errors accumulate across the attempts of one operation ID (a first attempt refused while the
    # caller's turn was open, say): a clean success shows none of them; anything else shows the last.
    clean = (service.get('state') == 'ready' and envelope.get('requested_transition') == 'succeeded'
             and envelope.get('direction') != 'restore_old' and manager.get('state') != 'failed')
    errors = [] if clean else envelope.get('errors') or []
    error = ('\n' + str(errors[-1].get('message', ''))) if errors else ''
    return prefix + '. ' + details + error + '\nOperation ' + operation_id + '\n' + str((envelope.get('commands') or {}).get('status', ''))


# @beacon[
#   id=opc@queued_claude_restart_worker,
#   slice_labels=opc-basic,opc-pane,opc-claude-restart,opc-runtime-code,
#   kind=ast,
#   comment=Runs the bound snapshot's claude_restart.sh under one retained operation ID without re-selecting newer origin/main on retries. Warm skips the guarded end-turn delay; guarded retries only typed pre-stop transients.,
# ]
def worker(script: str, args: list[str], timeout: int, interval: int, control=None) -> int:
    """Queue the one engine; typed pre-stop retry only, never another post-stop transition."""
    args, operation_id = bind_operation(args)
    request = queue_request(args)
    warm = request.get('mode') == 'warm'
    def cancelled():
        return control is not None and control.phase() == 'cancelled'

    def wait(seconds):
        deadline = time.monotonic() + seconds
        while True:
            if cancelled():
                return True
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(left, 0.2) if control is not None else left)

    t0, attempt = time.time(), 0
    if not warm and wait(3):
        return CANCELLED_EXIT
    while True:
        if cancelled():
            return CANCELLED_EXIT
        attempt += 1
        gate = ['--_control', str(control.path)] if control is not None else []
        r = subprocess.run(["bash", script, *args, *gate], capture_output=True, text=True)
        out = (r.stdout + r.stderr).strip()
        print(f"=== attempt {attempt} {time.strftime('%H:%M:%S')} exit {r.returncode}\n{out}", flush=True)
        if cancelled():
            return CANCELLED_EXIT
        envelope = restart_envelope(r.stdout, operation_id)
        if r.returncode != REFUSED or not retryable(envelope):
            break
        if time.time() - t0 > timeout:
            popup("Claude host restart: NOT DONE (timed out)",
                  f"The guarded restart still refused after {timeout}s; inspect retained stop receipts if stopping began "
                  f"({attempt} attempts).\n\n{refusal_reason(out)}")
            return REFUSED
        if wait(interval):
            return CANCELLED_EXIT
    code = r.returncode
    if warm and (not envelope or envelope.get('service', {}).get('state') != 'ready'):
        code = code or 1
        if not envelope:
            from claude_headless.restart_state import commands
            envelope = {'operation_id': operation_id, 'request': request,
                        'commands': commands(operation_id, request), 'service': {'state': 'unknown'}}
    if code == 0:
        popup('Claude host restart: DONE' if envelope and envelope.get('service', {}).get('state') == 'ready' else
              'Claude host restart: OUTCOME UNKNOWN', outcome_text(envelope, operation_id))
    else:
        popup("Claude host restart: FAILED",
              outcome_text(envelope, operation_id))
    return code


# @beacon[
#   id=opc@queued_claude_restart_main,
#   slice_labels=opc-basic,opc-claude-restart,opc-runtime-code,opc-runtime-compat,
#   kind=ast,
#   comment=Dispatches queued Claude restarts from the bound published snapshot refreshed at entry; validates warm grammar, allocates the operation ID and detaches the pinned worker while keeping status and operations foreground reads. The restarted host builds its own environment (claude_host.main: service_env.service_environment("claude-host"), passed by `start` and re-executed once by `serve` without --env-built), so the detached worker's environment never decides what the host runs with and no caller session identity reaches it.,
# ]
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--timeout", type=int, default=3600,
                    help="seconds to keep retrying while the restart refuses (default 3600: waiting harms nothing)")
    ap.add_argument("--interval", type=int, default=15, help="seconds between attempts (default 15)")
    ap.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_script", default=str(HERE / "claude_restart.sh"), help=argparse.SUPPRESS)
    ap.add_argument('--_control', type=Path, default=None, help=argparse.SUPPRESS)
    a, passthrough = ap.parse_known_args()
    if not a._worker and read_only(passthrough):
        # A read must never queue a lifecycle job: once it did, the engine refused the appended --operation-id and
        # Dan got a "restart failed, outcome unknown" pop-up for a listing (11-08).
        return subprocess.run(["bash", a._script, *passthrough]).returncode
    request = queue_request(passthrough)
    passthrough, operation_id = bind_operation(passthrough)
    if a._worker:
        return worker(a._script, passthrough, a.timeout, a.interval,
                      **({'control': RestartControl(a._control)} if a._control else {}))
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "w") as log:
        subprocess.Popen([sys.executable, "-X", "utf8", __file__, "--_worker", "--timeout", str(a.timeout),
                          "--interval", str(a.interval), "--_script", a._script,
                          *(['--_control', str(a._control)] if a._control else []), *passthrough],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True, env=clean_host_env())
    from claude_headless.restart_state import commands
    print(json.dumps({'schema': 'claude-restart-queue/1', 'status': 'QUEUED', 'operation_id': operation_id,
        'commands': commands(operation_id, request if request.get('mode') == 'warm' else {}),
        **({'mode': 'warm'} if request.get('mode') == 'warm' else {})}))
    if request.get('mode') == 'warm':
        pointers = commands(operation_id, request)
        print(f'QUEUED, not restarted. Operation {operation_id}; mode warm; no end-turn wait. Log: {LOG}\n'
              f"{pointers['status']}\n{pointers['recover']}")
    else:
        print(f'QUEUED, not restarted. Operation {operation_id}; only typed pre-stop holds retry every {a.interval}s '
              f'within {a.timeout}s. END YOUR TURN NOW. Log: {LOG}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
