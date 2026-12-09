#!/usr/bin/env python3
"""oc.sh delete_guard: the delete guard's switch, status and review wait (docs/delete-guard.md).

  bash …/oc.sh delete_guard mode                 # show the mode (off · shadow · enforce) and where it comes from
  bash …/oc.sh delete_guard mode enforce         # set it; read on every call, so no restart is needed
  bash …/oc.sh delete_guard status [--limit N]   # mode, the last 24 hours' refusals and verdicts, recent events
  bash …/oc.sh delete_guard wait R0123456789     # wait (up to --max seconds) for one review's verdict
  bash …/oc.sh delete_guard check --cwd DIR -- 'rm -rf …'   # judge a command's text (never runs it; ignores the mode)
  bash …/oc.sh delete_guard check --with-decisions -- 'rm -rf …'   # the full admission path (mode honoured, never runs it)

`mode … --by TEXT` also takes `--by-file FILE` ('-' is stdin): use it for long text or any text holding $,
a backtick or a quote.

Internal: `review RID` (the reviewer process a refusal starts) and `bridge` (the OpenCode plugin's call: one JSON
request on stdin, one JSON answer on stdout).
"""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_headless import delete_guard as guard  # noqa: E402
from oc_common import prose_flag  # noqa: E402  — the one prose flag funnel (local imports only; no service is read)


def when(ms):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(ms / 1000)) if ms else '—'


def cmd_mode(args):
    if args.mode:
        previous = guard.set_mode(args.mode, by=args.by)
        print(f'delete guard: {args.mode} (was {previous}); every hook reads it on its next call, no restart')
        return 0
    conf = guard.settings()
    source = (f"set {when(conf.get('mode_set_at'))} ({guard.state_dir() / 'mode.json'})"
              if conf['mode_source'] == 'switch' else f'the repository default ({guard.CONFIG_PATH})')
    print(f"delete guard: {conf['mode']} · {source}")
    return 0


def events(limit_hours=24):
    out = []
    directory = guard.state_dir()
    cutoff = guard.now_ms() - limit_hours * 3600_000
    for name in ('events.1.jsonl', 'events.jsonl'):
        try:
            with open(directory / name, encoding='utf-8') as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if (row.get('at') or 0) >= cutoff:
                        out.append(row)
        except OSError:
            continue
    return out


def active_delete_decisions():
    """How many distinct delete decisions are live in the shared backup store; 0 when it is absent or unreadable.

    Read lazily so `status` still works before `U1`'s store exists (ImportError) or on a fresh machine."""
    try:
        from backup import decisions
        active = decisions.load_active()
        return len({d.decision_id for pairs in active.delete_targets.values() for d, _ in pairs})
    except Exception:  # ImportError, absent dir, unreadable record: report 0 rather than fail the status
        return 0


# @beacon[
#   id=opc@oc_delete_guard.cmd_status,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=oc.sh delete_guard status: the live mode and its source, the last 24 hours' refusals (enforced and shadow), re-runs allowed after review, deletes allowed by a recorded decision (and shadow's would-allow), decision-witness mismatches, reviewer verdicts, pending reviews, the live active delete-decision count read lazily from the shared backup store (0 when it is absent), then the most recent events with token-masked commands.,
# ]
def cmd_status(args):
    conf = guard.settings()
    rows = events(args.hours)
    count = {}
    for row in rows:
        key = row.get('event') if row.get('event') != 'verdict' else 'verdict ' + str(row.get('state'))
        count[key] = count.get(key, 0) + 1
    pending = [r for r in guard.recent_reviews(args.hours) if r.get('state') == 'pending']
    print(f"delete guard: {conf['mode']} ({'switch' if conf['mode_source'] == 'switch' else 'repository default'})")
    shadow_allowed = count.get('would_allow_by_decision', 0)
    mismatch = count.get('refused_decision_mismatch', 0)
    print(f"last {args.hours} h: refused {count.get('refused', 0)} · would refuse (shadow) {count.get('would_refuse', 0)}"
          f" · allowed after review {count.get('allowed_after_review', 0)} · refused after a DENY "
          f"{count.get('refused_after_deny', 0)} · allowed by decision {count.get('allowed_by_decision', 0)}"
          f"{f' · would allow by decision (shadow) {shadow_allowed}' if shadow_allowed else ''}"
          f"{f' · refused decision mismatch {mismatch}' if mismatch else ''}"
          f" · verdicts ALLOW {count.get('verdict allow', 0)} / DENY "
          f"{count.get('verdict deny', 0)} / failed {count.get('verdict failed', 0)} · pending {len(pending)}")
    print(f"active delete decisions: {active_delete_decisions()}")
    shown = [r for r in rows if r.get('event') != 'mode' or args.limit][-args.limit:] if args.limit else []
    for row in shown:
        what = row.get('event')
        if what == 'verdict':
            what = f"verdict {str(row.get('state')).upper()} ({row.get('model') or '—'} {row.get('effort') or ''})"
        detail = row.get('command') or ''
        if row.get('event') == 'mode':
            detail = f"{row.get('previous')} → {row.get('mode')}"
        reason = (row.get('refusal') or {}).get('reason') or row.get('reason') or ''
        print(f"  {when(row.get('at'))} {what} {row.get('review') or ''} {row.get('backend') or ''} "
              f"{str(row.get('session') or '')[:40]}")
        if detail:
            print(f"      {detail[:200]}")
        if reason:
            print(f"      why: {reason[:240]}")
    return 0


# @beacon[
#   id=opc@oc_delete_guard.cmd_wait,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=oc.sh delete_guard wait RID: what a refused agent runs; polls one review record until the reviewer decides (exit 0 ALLOW with how to re-run, 1 DENY or failed, 2 still pending after --max seconds, default 110 so it fits Claude Code's default Bash timeout).,
# ]
def cmd_wait(args):
    path = guard.review_path(args.review)
    deadline = time.monotonic() + args.max
    while True:
        record = guard.read_json(path)
        if not record:
            print(f'no review {args.review}: the command stays refused')
            return 1
        state = record.get('state')
        verdict = record.get('verdict') or {}
        if state == 'allow':
            conf = guard.settings()
            left = conf['allow_window_minutes'] * 60_000 - (guard.now_ms() - (record.get('decided_at') or 0))
            if record.get('used_at'):
                print(f'ALLOW, already used once at {when(record["used_at"])}: run it again and it is reviewed afresh')
                return 0
            print(f"ALLOW: {verdict.get('reason') or ''}\nRun exactly the same command again from the same folder "
                  f"within {max(0, left) // 60_000} minutes; it will run once.")
            return 0
        if state == 'deny':
            print(f"DENY: {verdict.get('reason') or ''}\nDo not delete it: work inside your own scratch or worktree, "
                  f"or report it to whoever started you.")
            return 1
        if state == 'failed':
            print('the reviewer gave no verdict (unavailable, timed out or unclear), so the command stays refused: '
                  'delete only inside your own scratch or worktree, or report it to whoever started you')
            return 1
        if time.monotonic() >= deadline:
            print(f'still under review: run `oc.sh delete_guard wait {args.review}` again')
            return 2
        time.sleep(2)


def cmd_review(args):
    from claude_headless.delete_guard_review import review
    record = review(args.review)
    print(json.dumps({'review': args.review, 'state': (record or {}).get('state')}))
    return 0


# @beacon[
#   id=opc@oc_delete_guard.cmd_bridge,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=The OpenCode plugin's one call (plugins/delete-guard.ts, only for a command holding a delete token): reads {command, cwd, session, context} on stdin and answers {deny, message, outcome} through delete_guard.check, so both backends share one check, one switch and one review store. judge_only answers the pure verdict (the shared vectors), forwarding an optional `approved` list unchanged into the pure judge for Python/Node parity.,
# ]
def cmd_bridge(_args):
    request = json.loads(sys.stdin.read() or '{}')
    environment = request.get('environment')
    env = guard.Env(home=environment['home'], repos=environment['repos']) if environment else None
    if request.get('judge_only'):
        try:
            refusal = guard.judge(request.get('command'), request.get('cwd'), env, approved=request.get('approved'))
        except Exception as error:
            print(json.dumps({'refuse': True, 'error': type(error).__name__}))
            return 0
        print(json.dumps({'refuse': bool(refusal), 'refusal': refusal.record() if refusal else None,
                          'message_head': refusal and f'`{refusal.piece}`: {refusal.reason}'}))
        return 0
    decision = guard.check(request.get('command'), request.get('cwd'), session=request.get('session'),
                           backend=request.get('backend') or 'opencode', context=request.get('context'), env=env)
    print(json.dumps({'deny': bool(decision and decision.deny), 'message': decision.message if decision else None,
                      'outcome': (decision.record.get('outcome') if decision else 'pass')}))
    return 0


def cmd_check(args):
    command = ' '.join(args.command)
    if args.with_decisions:
        decision = guard.check(command, args.cwd, session='cli-check', backend='cli')
        record = decision.record if decision else {}
        print(json.dumps({'deny': bool(decision and decision.deny), 'message': decision.message if decision else None,
                          'outcome': (record.get('outcome') if decision else 'pass'),
                          'decisions': list(record.get('decisions') or [])},
                         ensure_ascii=False, indent=1))
        return 1 if decision and decision.deny else 0
    refusal = guard.judge(command, args.cwd)
    print(json.dumps({'refuse': bool(refusal), **({'refusal': refusal.record()} if refusal else {})},
                     ensure_ascii=False, indent=1))
    return 1 if refusal else 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='oc.sh delete_guard', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='verb', required=True)
    p = sub.add_parser('mode', help='show or set the mode')
    p.add_argument('mode', nargs='?', choices=guard.MODES)
    prose_flag(p, '--by', default=None, help='who set it (recorded in the log)')
    p.set_defaults(func=cmd_mode)
    p = sub.add_parser('status', help='mode, recent refusals and verdicts')
    p.add_argument('--hours', type=int, default=24)
    p.add_argument('--limit', type=int, default=12)
    p.set_defaults(func=cmd_status)
    p = sub.add_parser('wait', help="wait for one review's verdict")
    p.add_argument('review')
    p.add_argument('--max', type=int, default=110)
    p.set_defaults(func=cmd_wait)
    p = sub.add_parser('review', help='(internal) run the reviewer for one pending review')
    p.add_argument('review')
    p.set_defaults(func=cmd_review)
    p = sub.add_parser('bridge', help='(internal) the OpenCode plugin call: JSON on stdin and stdout')
    p.set_defaults(func=cmd_bridge)
    p = sub.add_parser('check', help="judge a command's text (never runs it; ignores the mode)")
    p.add_argument('--cwd', default=None)
    p.add_argument('--with-decisions', action='store_true',
                   help='run the full admission path (mode honoured, decisions consulted, command never executed)')
    p.add_argument('command', nargs='+')
    p.set_defaults(func=cmd_check)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
