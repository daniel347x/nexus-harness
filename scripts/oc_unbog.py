#!/usr/bin/env python3
"""oc_unbog.py — find and clear what blocks the guarded Claude host restart, by hand (`oc.sh unbog`).

Written during the 2026-10-22 usage-limit lockout and kept as the operator's emergency tool
(the by-hand runbook is the 🔑 LOCKED OUT page [ap:D8NOYW]). Run in WSL:

    bash scripts/oc.sh unbog show                      # read-only: every session blocking the restart, and why
    bash scripts/oc.sh unbog show --json               # read-only: open Claude sessions, for the title-bar count
    bash scripts/oc.sh unbog interrupt cc-AAAA cc-BBBB  # host-native interrupt of exactly those sessions
    bash scripts/oc.sh unbog watch [SECONDS]           # re-read until nothing blocks (default 180 s; Ctrl+C any time)
    bash scripts/oc.sh unbog stop-idle cc-AAAA         # close one idle session held by a stale marker

(`python3 scripts/oc_unbog.py …` works too: it needs only the standard library and the host socket.)

`show` and `watch` only read. `interrupt` sends the host's own correlated native `interrupt` control
(the documented operator path in docs/claude-headless-manager.md, never a signal or kill) to the exact
execution ids named, at their current generation, with an explicit authority; queued inputs are
cancelled (their texts stay in their receipts). Partial tool effects are NOT rolled back; an authorized
interrupt is classified `interrupted / record_only`, so no automatic `continue` follows. `stop-idle`
first asks the host to close the session itself; only if the host refuses and every idle proof holds
(the restart's own process-tree proof) does it send one SIGTERM to that exact `claude` process.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_headless.client import Client, list_all, required_call  # noqa: E402
from claude_headless.restart import every_record, named_records, partition_unsettled, session_name  # noqa: E402
from claude_headless.settlement import owner_proved_gone  # noqa: E402

AUTHORITY = ('Dan explicit operator interrupt (oc.sh unbog): ending a stuck turn so the guarded host restart '
             'can run')
DEFAULT_BLOCKER_LIMIT = 20
DEFAULT_MANAGER_LIMIT = 5


def short(value, limit=160):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + '…'


def ago(stamp):
    if not isinstance(stamp, (int, float)):
        return '?'
    seconds = int(time.time() - stamp)
    return f'{seconds // 3600}h{(seconds % 3600) // 60:02d}m ago'


def _blocker_priority(item):
    """Order active/stuck blockers before pure idle unknown-task-level sessions so caps keep the actionable ones."""
    record, reasons = item
    idle_unknown_only = (reasons == ['native background task level is unknown']
                         and not record.get('primary_turn_open')
                         and record.get('native_session_state') == 'idle'
                         and not (record.get('pending_message_uuids') or [])
                         and not (record.get('background_tasks') or {})
                         and not record.get('pending_recovery')
                         and not record.get('pending_escalations')
                         and not record.get('last_retry'))
    is_manager = record.get('role') == 'Manager'
    active_turn = bool(record.get('primary_turn_open') or record.get('native_session_state') == 'running')
    stamp = record.get('last_input_at') or record.get('first_launched_at') or 0
    return (1 if idle_unknown_only else 0, 0 if is_manager else 1, 0 if active_turn else 1, -stamp)


def describe(record, reasons, *, verbose=False):
    if verbose:
        labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
        retry = record.get('last_retry') or {}
        rate = record.get('last_rate_limit_info') or {}
        lines = [
            f"● {session_name(record)}",
            f"    blockers : {'; '.join(reasons)}",
            f"    state    : state={record.get('state')} owner={record.get('owner')} pid={record.get('pid')} "
            f"native={record.get('native_session_state')} turn_open={record.get('primary_turn_open')}",
            f"    work     : pending_inputs={len(record.get('pending_message_uuids') or [])} "
            f"background_tasks={len(record.get('background_tasks') or {})} "
            f"recovery={bool(record.get('pending_recovery'))} escalations={bool(record.get('pending_escalations'))}",
        ]
        if retry:
            lines.append(f"    retry    : attempt {retry.get('attempt')}/{retry.get('max_retries')} "
                         f"status={retry.get('error_status')} delay_ms={retry.get('retry_delay_ms')} "
                         f"error={short(retry.get('error'))}")
        if rate:
            lines.append(f"    ratelimit: {short(rate)} (seen {ago(record.get('last_rate_limit_at'))})")
        extra = {k: labels.get(k) for k in ('kind', 'program', 'program_core', 'registry_n') if labels.get(k)}
        for key in ('parent', 'program', 'owning_conductor', 'socket'):
            if record.get(key):
                extra[key] = record.get(key)
        if extra:
            lines.append(f"    belongs  : {short(extra, 240)}")
        lines.append(f"    last input {ago(record.get('last_input_at'))}; model {record.get('last_assistant_model')}")
        return '\n'.join(lines)

    retry = record.get('last_retry') or {}
    rate = record.get('last_rate_limit_info') or {}
    pending = len(record.get('pending_message_uuids') or [])
    bg = len(record.get('background_tasks') or {})
    work = []
    if pending:
        work.append(f"pending={pending}")
    if bg:
        work.append(f"bg={bg}")
    if record.get('pending_recovery'):
        work.append("recovery")
    if record.get('pending_escalations'):
        work.append("escalations")
    state_bits = [f"state={record.get('state')}", f"owner={record.get('owner')}",
                  f"pid={record.get('pid')}", f"native={record.get('native_session_state')}"]
    if record.get('primary_turn_open'):
        state_bits.append("turn_open=True")
    head = short(session_name(record), 120)
    lines = [
        f"● {head}",
        f"    blockers: {'; '.join(reasons)}",
        f"    {' '.join(state_bits)}" + (f" · {' '.join(work)}" if work else "")
        + f" · last input {ago(record.get('last_input_at'))}",
    ]
    if retry:
        lines.append(f"    retry: {retry.get('attempt')}/{retry.get('max_retries')} "
                     f"status={retry.get('error_status')} error={short(retry.get('error'), 100)}")
    if isinstance(rate, dict) and rate.get('status') not in (None, 'allowed', 'allowed_warning'):
        lines.append(f"    ratelimit: status={rate.get('status')} type={rate.get('rateLimitType')} "
                     f"(seen {ago(record.get('last_rate_limit_at'))})")
    return '\n'.join(lines)


def snapshot(client):
    """`show`'s whole view: every record the host keeps (the maintenance export, restart.every_record) and the
    restart's own partition of them. Its header counts every record and every proved-dead record that keeps markers,
    and its Manager list reaches any age: none of that is one indexed key."""
    rows = every_record(client.call)
    blocking, historical = partition_unsettled(rows)
    return rows, blocking, historical


def blocking_now(client):
    """What blocks the guarded restart now, from v1 `list live` alone (a kept tombstone included): a blocking record's
    owner is never proved gone, so it is always kept, and the partition of every record blocks on exactly these."""
    return partition_unsettled(list_all(client.call, live=True))[0]


# @beacon[
#   id=oc-unbog@show,
#   slice_labels=opc-pane,opc-claude-host-sessions,
#   kind=ast,
#   comment=The operator's restart report retains its all-record census while printing compact blockers (capped at 20 with active/Manager turns first and oc_common.cap_list footer; --all shows every blocker and Manager, --verbose adds raw ratelimit/belongs/model fields). Its read-only JSON view pages the existing live host list and counts each execution not proved gone once, exposing only public names and process identity, with failed readings unavailable rather than zero.,
# ]
def show(client, *, json_output=False, show_all=False, verbose=False):
    """Report restart blockers, or the existing live inventory's open-session count without a history walk."""
    if json_output:
        try:
            rows = list_all(client.call, live=True, summary=True)
            if (not all(isinstance(row, dict) and isinstance(row.get('execution_id'), str)
                        and row['execution_id'].startswith('cc-') for row in rows)
                    or len({row['execution_id'] for row in rows}) != len(rows)):
                raise ValueError('Incomplete host inventory')
            sessions = [
                {'execution_id': row['execution_id'], 'label': session_name(row),
                 'pid': row.get('pid'), 'owner': row.get('owner')}
                for row in rows if not owner_proved_gone(row)
            ]
            reading = {'schemaVersion': 1, 'ok': True, 'count': len(sessions),
                       'readAt': int(time.time() * 1000), 'sessions': sessions}
        except Exception as error:
            reading = {'schemaVersion': 1, 'ok': False,
                       'error': f'Claude session count unavailable ({type(error).__name__})'}
        print(json.dumps(reading, ensure_ascii=False))
        return reading
    from oc_common import cap_list

    rows, blocking, historical = snapshot(client)
    health = client.call('health')
    print(f"host pid {health.get('host_pid') or health.get('pid')} · {len(rows)} sessions known · "
          f"{len(blocking)} blocking the restart · {len(historical)} proved-dead (reported only)\n")
    ordered_blocking = blocking if show_all else sorted(blocking, key=_blocker_priority)
    shown_blocking, blocking_tail = cap_list(
        ordered_blocking, None if show_all else DEFAULT_BLOCKER_LIMIT, flag='--all', noun='blockers'
    )
    for record, reasons in shown_blocking:
        print(describe(record, reasons, verbose=verbose))
    if blocking_tail:
        print(blocking_tail)
    if not blocking:
        print('Nothing blocks. Run the guarded restart now.')
    managers = [r for r in rows if r.get('role') == 'Manager' and not (r.get('owner') == 'gone'
                and r.get('state') in ('exited', 'launch_failed') and r.get('generation', 0) == 0)]
    managers.sort(key=lambda r: r.get('last_input_at') or r.get('first_launched_at') or 0, reverse=True)
    if managers:
        shown_managers, mgr_tail = cap_list(
            managers, None if show_all else DEFAULT_MANAGER_LIMIT, flag='--all', noun='managers'
        )
        print('\nManager conversations, newest input first (for `claude_restart.sh --resume UUID`):')
        for r in shown_managers:
            print(f"    {r.get('native_uuid')}  {session_name(r)}  state={r.get('state')} owner={r.get('owner')} "
                  f"native={r.get('native_session_state')} last input {ago(r.get('last_input_at'))}")
        if mgr_tail:
            print(f"    {mgr_tail}")
    return blocking


def interrupt(client, ids):
    """Host-native interrupt for exact ids. An explicit control (§10.3): a host restart is waited out before it, and
    its own record read (exactly the named sessions, restart.named_records) waits too; after a possible write the
    reply is reported, never resent."""
    rows = named_records(lambda method, **params: required_call(client, method, **params), ids)
    for execution_id in ids:
        record = rows.get(execution_id)
        if record is None:
            print(f'✗ {execution_id}: not in the host list; skipped (copy the exact cc-… id from `show`)')
            continue
        print(f'→ interrupting {session_name(record)} …', flush=True)
        try:
            receipt = required_call(client, 'interrupt', execution_id=execution_id,
                                    generation=record.get('generation'), authority=AUTHORITY, cancel_queued=True,
                                    reason='operator unbog: stuck turn ended; guarded host restart pending')
        except Exception as error:  # the host refused: print its exact reason, never retry blindly
            print(f'✗ {execution_id}: host refused: {type(error).__name__}: {error}')
            continue
        print(f"  receipt request_id={receipt.get('request_id')} state={receipt.get('state')} "
              f"settled={(receipt.get('settlement') or {}).get('settled')}")


IDLE_PROOF = (
    ('state', lambda v: v == 'ready', 'state is ready'),
    ('owner', lambda v: v == 'host', 'owned by this host'),
    ('native_session_state', lambda v: v == 'idle', 'Claude Code reports idle'),
    ('primary_turn_open', lambda v: v is False, 'its own turn is closed'),
    ('pending_message_uuids', lambda v: not v, 'no input awaiting a result'),
    ('background_tasks', lambda v: not v, 'no registered background task'),
    ('background_unsettled', lambda v: not v, 'no unsettled background work'),
    ('pending_native_requests', lambda v: not v, 'no permission/dialog request'),
    ('native_queued_turns', lambda v: not v, 'no queued native turn'),
    ('pending_recovery', lambda v: not v, 'no scheduled recovery'),
)


def descendants(pid):
    children = {}
    for entry in os.listdir('/proc'):
        if not entry.isdigit():
            continue
        try:
            stat = Path(f'/proc/{entry}/stat').read_text()
            ppid = int(stat.rsplit(')', 1)[1].split()[1])
            cmd = Path(f'/proc/{entry}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace').strip()
        except (OSError, ValueError, IndexError):
            continue
        children.setdefault(ppid, []).append((int(entry), cmd))
    found, stack = [], [pid]
    while stack:
        for child in children.get(stack.pop(), []):
            found.append(child)
            stack.append(child[0])
    return found


# @beacon[
#   id=oc-unbog@stop_idle,
#   slice_labels=opc-claude-host-sessions,
#   kind=ast,
#   comment=External closer bypassing the host when close_input refuses: verifies local IDLE_PROOF fields, inspects /proc/<pid>/cmdline and descendants (allowing only claude_context_mcp.py), sends raw os.kill(pid, 15), and polls up to 60 s for owner=='gone'.,
# ]
def stop_idle(client, execution_id):
    """SIGTERM one Claude Code process that is provably idle but held only by a stale host marker.

    Mirrors the host's process-tree proof (the one settle_for_restart uses), not its hold rule:
    settle_for_restart stops only a session held by the unknown task level alone, while this tool
    exists for a stale marker other than that one. Every idle condition holds, the PID is this
    conversation's own `claude` process, and its only descendant is the context MCP helper.
    Anything else refuses and changes nothing. An explicit control (§10.3): its
    own record read and `close_input` wait out a host restart; the re-checks and exit polling stay
    fast observers. Every read asks for this one session (restart.named_records), never every record.
    """
    def record_now(required=False):
        call = (lambda method, **params: required_call(client, method, **params)) if required else client.call
        return named_records(call, [execution_id]).get(execution_id)

    record = record_now(required=True)   # the control's own lookup waits; the proofs below re-read fast
    if record is None:
        print(f'✗ {execution_id} is not in the host list; nothing done')
        return 1
    try:  # show the host's own words first; if it now closes cleanly, no signal is needed at all
        print('close_input says:', json.dumps(required_call(client, 'close_input', execution_id=execution_id,
                                                           generation=record.get('generation'))))
        print('The host accepted the close itself; no signal sent. Re-run `show` until it reads exited.')
        return 0
    except Exception as error:
        print(f'close_input refused: {error}')
    failed = [why for key, ok, why in IDLE_PROOF if not ok(record.get(key))]
    if failed:
        print('✗ NOT idle, refusing (nothing signalled): ' + '; '.join(f'NOT {w}' for w in failed))
        return 3
    pid = record.get('pid')
    try:
        cmdline = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
    except OSError:
        print(f'✗ PID {pid} is not visible; refusing (nothing signalled)')
        return 3
    if record.get('native_uuid', '#') not in cmdline or 'claude' not in cmdline:
        print(f'✗ PID {pid} is not this conversation\'s claude process ({short(cmdline)}); refusing')
        return 3
    tree = descendants(pid)
    strays = [(p, c) for p, c in tree if 'claude_context_mcp.py' not in c]
    print(f'PID {pid}: {short(cmdline, 120)}')
    for p, c in tree:
        print(f'    child {p}: {short(c, 120)}')
    if strays:
        print('✗ a child other than the context helper is running; refusing (nothing signalled)')
        return 3
    again = record_now() or {}
    if again.get('pid') != pid or [w for k, ok, w in IDLE_PROOF if not ok(again.get(k))]:
        print('✗ the record changed while checking; refusing (nothing signalled). Run it again.')
        return 3
    print(f'All idle proofs hold (stale marker only: native_retry_active={record.get("native_retry_active")}). '
          f'Sending one SIGTERM to {pid} …', flush=True)
    os.kill(pid, 15)
    for _ in range(60):
        time.sleep(1)
        row = record_now() or {}
        if row.get('owner') == 'gone':
            print(f"✓ exited: state={row.get('state')} owner=gone — the stale markers are dropped; "
                  'Send from the pane now reconnects it on the current login.')
            return 0
    print('Signal sent; the host has not yet recorded the exit. Run `show` again in a moment.')
    return 2


def watch(client, seconds=180, interval=3):
    deadline = time.monotonic() + seconds
    while True:
        blocking = blocking_now(client)   # every few seconds: the live set only, never every record
        stamp = time.strftime('%H:%M:%S')
        if not blocking:
            print(f'{stamp} nothing blocks the guarded restart any more.')
            return 0
        print(f"{stamp} still blocking: " + ' | '.join(
            f"{r.get('execution_id')} [{r.get('role')}] {', '.join(why)}" for r, why in blocking), flush=True)
        if time.monotonic() > deadline:
            print('Stopped watching (nothing was changed). Run `show` for detail.')
            return 2
        time.sleep(interval)


# @beacon[
#   id=oc-unbog@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=`oc.sh unbog show|interrupt|watch|stop-idle`: the operator's by-hand restart tool; show --json is a read-only open Claude session census from the paged live list, while plain show retains the maintenance export and watch the live blockers. Interrupt and stop-idle read only named ids and wait out a host restart through required_call; no JSON count enters a control path.,
# ]
def main(argv):
    if argv and argv[0] == 'stop-idle':
        client = Client(os.environ['OC_CLAUDE_HOST_SOCKET']) if os.environ.get('OC_CLAUDE_HOST_SOCKET') else Client()
        if len(argv) != 2:
            print('usage: oc.sh unbog stop-idle cc-<exact id>')
            return 2
        return stop_idle(client, argv[1])
    if not argv or argv[0] not in ('show', 'interrupt', 'watch'):
        print(__doc__)
        return 2
    client = Client(os.environ['OC_CLAUDE_HOST_SOCKET']) if os.environ.get('OC_CLAUDE_HOST_SOCKET') else Client()
    if argv[0] == 'show':
        rest = argv[1:]
        unknown = [a for a in rest if a not in ('--json', '--all', '-v', '--verbose')]
        if unknown:
            print(f"usage: oc.sh unbog show [--json] [--all] [-v|--verbose] (unknown: {' '.join(unknown)})")
            return 2
        if '--json' in rest:
            return 0 if show(client, json_output=True)['ok'] else 1
        show(client, show_all='--all' in rest, verbose=('-v' in rest or '--verbose' in rest))
    elif argv[0] == 'interrupt':
        if len(argv) < 2:
            print('name the exact cc-… execution ids to interrupt (from `show`)')
            return 2
        interrupt(client, argv[1:])
    else:
        seconds = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 180
        return watch(client, seconds=seconds)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
