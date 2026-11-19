#!/usr/bin/env python3
"""oc_timer.py — a one-shot wake-up timer: sleep for a duration, print one line, exit 0.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh timer 30m
    bash …/oc.sh timer 1h --label "MCI check"

Run it as a BACKGROUND shell command (Claude Code: Bash run_in_background: true with a timeout above the duration;
OpenCode: the shell tool's background mode): its exit wakes the conversation, a doorbell that rings on time rather than
on a session stopping (that one is `oc_seat.sh wait`). One shot: the caller re-arms it after each ring.
Durations: 90s, 30m, 1h, 1h30m, 2h, or plain seconds (90). Anything over 2h, the background-task ceiling, is refused.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import re
import sys
import time
import uuid
from datetime import datetime

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

MAX_SECONDS = 2 * 3600  # Claude Code's background-task ceiling (7,200,000 ms)
_UNITS = {"h": 3600, "m": 60, "s": 1}
_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


INBOX = 'inbox'   # the inbox agent's watch id (oc_managers.INBOX_ID): --inbox in place of --session/--page
OLD_HOST = ('registration not confirmed: the running Claude host predates the inbox agent\'s coverage (its warm '
            'restart puts it live); the primary keeps its own check-in. Re-arm nothing.')


def coverage_call(action, **params):
    """Bounded CLI-to-host hook using the caller's actual conversation and native generation. The inbox agent's hooks
    go only to a host advertising them (health watch_coordination.inbox); an older host is never called, so it never
    half-registers: the answer is an unregistered OLD_HOST."""
    import oc_backend
    from oc_doorbell import nearest_runtime
    runtime = nearest_runtime(os.environ)
    conversation = os.environ.get('CC_CONTEXT_EXECUTION_ID' if runtime == 'claude' else 'OPENCODE_SESSION_ID')
    host = oc_backend.connect(os.environ.get('CC_CONTEXT_HOST_SOCKET') or None, require_seats=False, wait=False)
    if params.get('session') == INBOX and not (host.health.get('watch_coordination') or {}).get('inbox'):
        return {'registered': False, 'reason': OLD_HOST}
    generation = None
    if conversation and conversation.startswith('cc-'):
        record = host.call('state', execution_id=conversation, wait=False)
        generation = record['generation']
        binding = os.environ.get('CC_CONTEXT_BINDING')
        if not binding or hashlib.sha256(binding.encode()).hexdigest() != record.get('context_binding_sha256'):
            raise ValueError('calling shell belongs to a different native generation')
    return host.call('watch_update', action=action, conversation=conversation, generation=generation, wait=False, **params)


def coverage_instruction():
    """An explicit primary timer rings regardless; its output reconciles ownership before a new sweep."""
    import oc_managers
    try:
        watch = asyncio.run(oc_managers.manager_state()).get('watch') or {}
    except Exception:
        watch = {}
    if watch.get('covering'):
        return ('Coverage instruction: selected watch covers; stop ONLY your own check-in and self-started quota '
                'timers, no duplicate sweep or re-arm. Re-read oc.sh managers before acting.')
    return ('Coverage instruction: no selected watch has confirmed current coverage (' + watch.get('health', 'unknown')
            + '); check programs and the quota of every subscription (oc.sh usage) now, then restore your own cadence while needed. '
            'Never revive quota50.py; never stop another session\'s timer.')


# @beacon[
#   id=oc-timer@coordinated_timer,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Opt-in watch arm/wake/progress/stand-down and primary acknowledgment modes, for a sub-session page (--session/--page) or the inbox agent (--inbox): the timer process registers its exact witness, completed check and actual deadline before sleeping; an unregistered answer (not elected, stale, or a host predating inbox coverage) sleeps nothing and says stand down; primary check-in prints current coverage advice on completion. No cross-session task control.,
# ]
def coordinated_timer(args, seconds):
    """Registration occurs inside the real background timer, never when its page merely opens."""
    if args.coverage_ack is not None:
        answer = coverage_call('ack', revision=args.coverage_ack)
        print('Coverage action acknowledgment: ' + ('recorded' if answer.get('acknowledged') else answer['reason']))
        return 0
    action = 'progress' if args.watch_progress else 'stop' if args.watch_stop else 'arm'
    if args.watch or args.watch_progress or args.watch_stop:
        from claude_headless.host import witness
        params = {'session': INBOX} if args.inbox else {'session': args.session, 'page': args.page}
        if action == 'arm':
            timer_id, deadline = str(uuid.uuid4()), time.time() + seconds
            params.update(timer_id=timer_id, timer={'pid': os.getpid(), 'witness': witness(os.getpid())},
                          last_check_at=args.completed_at if args.completed_at is not None else time.time(),
                          next_wake_at=deadline)
        answer = coverage_call(action, **params)
        if not answer.get('registered'):
            print('Watch: ' + answer.get('reason', 'registration not confirmed'), flush=True)
            return 0
        if action != 'arm':
            print(f'Watch {action} registered; no process or timer was stopped.', flush=True)
            return 0
        print(f'Watch wake registered: deadline {deadline}; timer {timer_id}.', flush=True)
        time.sleep(max(0, deadline - time.time()))
        try:
            wake = coverage_call('wake', **{k: v for k, v in params.items() if k in ('session', 'page')},
                                 timer_id=timer_id)
            if not wake.get('registered'):
                print('Watch: ' + wake.get('reason', 'wake registration unproved'), flush=True)
        except Exception:
            print('Watch wake registration unavailable; run oc.sh managers before checking or re-arming.', flush=True)
    else:
        time.sleep(seconds)
    return None


def parse_duration(text: str) -> int:
    """'90s' / '30m' / '1h' / '1h30m' / '90' → seconds. Raises ValueError on anything else, zero, or over 2h."""
    t = text.strip().lower()
    if t.isdigit():
        seconds = int(t)
    else:
        m = _DURATION.fullmatch(t)
        if not t or not m or not any(m.groups()):
            raise ValueError(f"not a duration: {text!r} (use e.g. 90s, 30m, 1h, 1h30m or plain seconds)")
        seconds = sum(int(v) * _UNITS[u] for v, u in zip(m.groups(), "hms") if v)
    if seconds <= 0:
        raise ValueError(f"duration must be positive: {text!r}")
    if seconds > MAX_SECONDS:
        raise ValueError(f"{text!r} is over the 2-hour background-task ceiling; arm 2h or less and re-arm when it rings")
    return seconds


# @beacon[
#   id=oc-timer@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Plain one-shot timers retain sleep/print behavior exactly; explicit --watch registers actual coverage (a sub-session's --session/--page, or the inbox agent's --inbox) and --check-in prints ownership advice. Progress, stand-down and primary action acknowledgment are explicit no-sleep modes; an unavailable bridge prints its reason and exits 2.,
# ]
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh timer", description=__doc__.split("\n\n")[0])
    ap.add_argument("duration", nargs="?", help="90s, 30m, 1h, 1h30m or plain seconds; at most 2h")
    ap.add_argument("--label", default="", help="text echoed in the wake-up line")
    modes = ap.add_mutually_exclusive_group()
    modes.add_argument('--watch', action='store_true', help='register this actual watch timer after a completed check')
    modes.add_argument('--check-in', action='store_true', help='primary timer: print current coverage advice on waking')
    modes.add_argument('--watch-progress', action='store_true', help='extend checking progress by 10 minutes; no sleep')
    modes.add_argument('--watch-stop', action='store_true', help='publish your own watch stand-down; stops no process')
    modes.add_argument('--coverage-ack', type=int, metavar='REV', help='primary: acknowledge action on current coverage')
    ap.add_argument('--session', help='watch stamp NNN-x')
    ap.add_argument('--page', help='watch page AP-ID or full UUID')
    ap.add_argument('--inbox', action='store_true', help='the inbox agent\'s own check-in, in place of --session/--page')
    ap.add_argument('--completed-at', type=float, help='Unix time of the completed check (default: this invocation)')
    args = ap.parse_args(argv)
    no_sleep = args.watch_progress or args.watch_stop or args.coverage_ack is not None
    if no_sleep and args.duration:
        ap.error('progress, stop and acknowledgment take no duration')
    if not no_sleep and not args.duration:
        ap.error('a timer needs a duration')
    watching = args.watch or args.watch_progress or args.watch_stop
    if args.inbox and (args.session or args.page or not watching):
        ap.error('--inbox goes with --watch, --watch-progress or --watch-stop, and takes no --session or --page')
    if watching and not args.inbox and not (args.session and args.page):
        ap.error('watch modes need --session NNN-x and --page HANDLE (the inbox agent: --inbox)')
    try:
        seconds = parse_duration(args.duration) if args.duration else None
    except ValueError as e:
        print(f"oc.sh timer: {e}", file=sys.stderr)
        return 2
    if args.watch or args.check_in or no_sleep:
        try:
            result = coordinated_timer(args, seconds)
        except Exception as error:
            why = ' '.join(str(error).split())[:300]
            print(f'Watch coordination unavailable ({type(error).__name__}{": " + why if why else ""}); coverage is '
                  'not confirmed. The primary keeps its loop; inspect oc.sh managers and re-arm this watch.',
                  file=sys.stderr)
            return 2
        if result is not None:
            return result
    else:
        time.sleep(seconds)
    parts = [f"⏰ timer {args.duration} elapsed"] + ([args.label] if args.label else [])
    parts.append(datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"))
    print(" · ".join(parts), flush=True)
    if args.check_in:
        print(coverage_instruction(), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
