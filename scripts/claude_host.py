#!/usr/bin/env python3
"""Standalone Claude host and file-first operator client; independent of the pane."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from claude_headless import reader
from claude_headless.client import Client, required_call
from claude_headless.host import Host, SOCKET_PATH, STATE_ROOT, owner_lock, witness
from claude_headless.store import private_dir
from claude_headless.host_start import start_admission
from memory_cap_host import host_argv

# `call` is the operator's explicit request. These verbs only read host state, so they keep the one fast attempt
# §10.3 gives a status/observer; every other verb is an explicit control and waits before its single send.
STATUS_METHODS = frozenset({
    'health', 'state', 'list', 'receipt', 'control_receipt', 'permission_receipt', 'recoveries', 'incidents',
    'incident', 'get_settings', 'get_context_usage', 'context_status', 'tool_snapshot', 'program_activity',
    'replay', 'subscribe', 'raw', 'raw_frames', 'rows', 'rows_changed', 'row_witnesses', 'row_diagnostics',
    'observations', 'observer_inventory', 'observer_switch_inventory', 'observer_recoveries',
    'observer_retirement', 'mcp_status', 'quota_checks', 'account_status', 'load',
    # The six questions (contract rev 1 §4) only read.
    'session', 'live', 'inventory', 'changes', 'quota', 'seat_facts',
})


# @beacon[
#   id=opc@claude_host_main,
#   slice_labels=opc-basic,opc-claude-restart,opc-runtime-code,opc-runtime-compat,
#   kind=ast,
#   comment=Starts or serves the bound published snapshot's host file carrying host.lock through detached spawn, forwarding hidden test-host-only --_test-config-dir (refused on production STATE_ROOT in Host.__init__) so isolated test hosts keep Claude transcripts outside ~/.claude/projects/. Start builds the host's environment (service_env.service_environment) and passes it; serve replaces itself once with that environment before any lock, fork or socket and forks the Reader parent before Host; failure receipts record startup source.,
# ]
def main(*, fork_parent=False):
    """``fork_parent``: only the program's own entry (``python claude_host.py serve``) forks the Reader's fork parent;
    a caller running ``main()`` inside its own process (the tests) gets exactly the host it got before."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket-path', type=Path, default=SOCKET_PATH)
    parser.add_argument('--state-root', type=Path, default=STATE_ROOT)
    parser.add_argument('--operation-id', default=None, help=argparse.SUPPRESS)
    parser.add_argument('--start-token', default=None, help=argparse.SUPPRESS)
    parser.add_argument('--_host-lock-fd', type=int, default=None, help=argparse.SUPPRESS)
    # A scratch host's start override of the stored Reader switch (contract rev 1 §6; the operator's is `reader`).
    parser.add_argument('--_reader', choices=('on', 'off'), default=None, help=argparse.SUPPRESS)
    parser.add_argument('--silence-threshold', type=float, default=600,
                        help='observation seconds only; NEVER interrupts/kills/resends')
    # P5 §3.4: set on the command line by `start` and by the one re-exec `serve` makes, so no child inherits it.
    parser.add_argument('--env-built', action='store_true', help=argparse.SUPPRESS)
    # Test/measurement-only grace override (P2 §4.13 N3; JSON number or {class: seconds}).
    parser.add_argument('--_grace-override', default=None, help=argparse.SUPPRESS)
    # Test-host-only isolated Claude config directory (U-Usage B3; refused on production STATE_ROOT).
    parser.add_argument('--_test-config-dir', type=Path, default=None, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('serve', help='foreground service; stdin/pane are not its lifetime')
    commands.add_parser('start', help='explicit detached start; does not reuse/restart any existing host')
    call = commands.add_parser('call', help='exact method; JSON params read from private file or stdin')
    call.add_argument('method')
    call.add_argument('--file', type=Path)
    switch = commands.add_parser('reader', help="the Reader switch: on, off, or status (reads in a separate process)")
    switch.add_argument('to', choices=('on', 'off', 'status'))
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == 'serve':
            # P5 §3.4: every route that is not `start` (by hand, the boot script, a scratch host) converges here, and
            # replaces itself once — first thing, before any lock, fork or socket. `fork_parent` gates it so a test
            # calling main() in its own process never replaces the test process.
            if fork_parent and not args.env_built:
                import service_env
                built = service_env.service_environment("claude-host")
                python = shutil.which("python3", path=built.env["PATH"])
                if python is None:
                    raise RuntimeError('Claude host: no python3 on the built PATH')
                os.execve(python, [python, sys.argv[0], '--env-built', *sys.argv[1:]], built.env)
            # Before Host(...): still single-threaded, no store, session lock or FIFO open; the fork parent keeps this
            # start's modules for every Reader and closes the inherited host-lock FD (close, never unlock).
            if fork_parent:
                try:
                    reader.fork_parent(host_lock_fd=args._host_lock_fd, mode=args._reader)
                except OSError as error:  # health.reader then says failed, with this error (ruling 73.3)
                    print(f'Claude host: no Reader this run (fork parent not started: {type(error).__name__}: '
                          f'{error})', file=sys.stderr, flush=True)
            grace_override = json.loads(args._grace_override) if args._grace_override is not None else None
            asyncio.run(Host(args.state_root, args.socket_path, silence_threshold=args.silence_threshold,
                grace_override=grace_override,
                host_lock_fd=args._host_lock_fd, operation_id=args.operation_id, start_token=args.start_token,
                test_config_dir=args._test_config_dir).serve())
        elif args.command == 'start':
            root = private_dir(args.state_root)
            with start_admission(root, args.operation_id):
                # P5 §3.4: the build sits inside the admission, immediately before the lock, so a rejected start calls
                # neither the environment sources nor Popen, and a missing python3 refuses before host.lock is taken.
                import service_env
                built = service_env.service_environment("claude-host")
                python = shutil.which("python3", path=built.env["PATH"])
                if python is None:
                    raise RuntimeError('Claude host: no python3 on the built PATH')
                lock_fd = owner_lock(root / 'host.lock')
            try:
                with (root / 'service.log').open('ab') as log:
                    (root / 'service.log').chmod(0o600)
                    log.write(f'{service_env.summary_line(built.record)}\n'.encode('utf-8'))
                    log.flush()
                    process = subprocess.Popen(host_argv([python, str(Path(__file__).resolve()),
                        '--socket-path', str(args.socket_path), '--state-root', str(root),
                        '--silence-threshold', str(args.silence_threshold),
                        *(['--_grace-override', args._grace_override] if args._grace_override is not None else []),
                        *(['--_test-config-dir', str(args._test_config_dir)] if args._test_config_dir is not None else []),
                        '--_host-lock-fd', str(lock_fd),
                        *(['--_reader', args._reader] if args._reader else []),
                        *(['--operation-id', args.operation_id] if args.operation_id else []),
                        *(['--start-token', args.start_token] if args.start_token else []),
                        '--env-built', 'serve']),
                        pass_fds=(lock_fd,), stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                        env=built.env)
            finally:
                # Close, NOT LOCK_UN: the child's inherited open-file description keeps
                # this same lock for its lifetime, even if the launcher dies before reply.
                os.close(lock_fd)
            print(json.dumps({'host_pid': process.pid, 'status': 'start_requested',
                              'process_witness': witness(process.pid),
                              'operation_id': args.operation_id, 'start_token': args.start_token,
                              'receipt': str(root / 'host-start-receipt.json'),
                              'socket_path': str(args.socket_path), 'service_log': str(root / 'service.log')}))
        elif args.command == 'reader':
            # The operator's switch (ruling 30): status is one fast read; on/off is a control that waits to connect.
            client = Client(args.socket_path)
            answer = (client.call('reader_switch', to='status') if args.to == 'status'
                      else required_call(client, 'reader_switch', to=args.to))
            print(json.dumps(answer, ensure_ascii=False))
        else:
            params = json.loads(args.file.read_text(encoding='utf-8') if args.file else sys.stdin.read())
            # §10.3: a status/observer verb keeps its one fast attempt (a restart must not hang `call health`); every
            # other verb is an explicit control that waits before connect, once. After a possible write the reply is
            # reported, never re-sent; `start` stays a fast start decision.
            client = Client(args.socket_path)
            answer = (client.call(args.method, **params) if args.method in STATUS_METHODS
                      else required_call(client, args.method, **params))
            print(json.dumps(answer, ensure_ascii=False))
    except KeyboardInterrupt:
        # Explicit host operator stop is not a turn timeout. CLI EOF/ownership may
        # remain unknown; restart reconciles witnesses and never blindly respawns.
        return 130
    except Exception as error:
        if args.command == 'serve':
            try:
                from claude_headless.host_start import write_start_receipt
                write_start_receipt(args.state_root, args.socket_path, operation_id=args.operation_id,
                    start_token=args.start_token, phase='initialization_failed', error=type(error).__name__)
            except Exception:
                pass  # optional receipt failure never masks the original initialization error
        # The host's own refusal reason (e.g. "cannot close input with unsettled work: native retry active") is
        # what the operator needs in an emergency; it carries no message bodies. Capped so a long one stays readable.
        reason = str(error).strip()
        reason = reason if len(reason) <= 2000 else reason[:2000] + ' …'
        print(f'{type(error).__name__}: host operation failed: {reason or "(no reason given)"}; '
              'inspect private state/receipt for detail', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main(fork_parent=True))
