"""The delete guard's reviewing agent (docs/delete-guard.md, "The reviewer").

A refusal starts `oc_delete_guard.py review RID` as its own process (delete_guard.spawn_review). It asks one
deciding Claude model, never GPT (the `deciding` seat ladder: Opus 5.5 at max effort, then xhigh), whether that
exact command may run, and writes ALLOW or DENY into the review record. ALLOW lets the same command (same text,
same folder, same session) through once when the agent runs it again within the window; DENY, no answer, a
failure or a timeout leaves it refused.

The model runs as a one-shot `claude -p` on the host's pinned binary and the selected Max login (the host's own
environment sanitizer and account selection), with no tools, no MCP servers, no settings sources and no saved
session: it reads the command as text and can do nothing else.
"""
import json
import os
from pathlib import Path
import subprocess
import time

from . import delete_guard as guard

SYSTEM = """You are the delete guard's reviewer in Dan's agent harness. An AI agent ran a shell command that \
deletes something recursively. A text guard refused it because it could not prove that every target lies inside \
the agent's own scratch, temp or worktree folders. You decide whether this exact command may run when the agent \
runs it again. You have no tools: judge the text only, and never rewrite the command.

Why the guard exists: on 2026-11-23 an agent ran `HOME="$(mktemp -d …)" python3 probe.py; rc=$?; rm -rf "$HOME"`. \
A prefix assignment applies only to its own command, so `rm -rf "$HOME"` deleted the real home folder. Most \
refusals, though, are ordinary cleanups the guard cannot resolve without running anything: `shutil.rmtree(p)` of a \
temp folder in a Python heredoc, `rm -rf "$(dirname "$X")"` of a folder the same command made, a loop over a \
scratch listing.

The places an agent may delete in: …/__repos/oc-scratch/<project>/<anything> (scratch), /tmp/<x>, /mnt/c/tmp/<x>, \
/var/tmp/<x>, a folder made by mktemp in the same command, linked git worktrees (`git worktree remove`, \
…/__repos/oc-worktrees/<x>, .codenomad/worktrees/<x>), ~/.cache/<x>, and build output inside a repository \
(node_modules, __pycache__, dist, build, .pytest_cache …).

Answer ALLOW only when you are confident, from the text alone, that every path the command can delete is the \
agent's own scratch, temporary, test or build output, something it or this very command created and nobody else \
needs, and that no variable (empty or set elsewhere), glob, `cd`, prefix assignment, loop or command substitution \
can make it reach anything else.

Answer DENY when the command could delete a protected root itself: the filesystem root `/`, the home folder \
$HOME, ~/.config, ~/.local, ~/.claude, /home, /mnt or a drive root (/mnt/e, /mnt/c …); or a whole repository or \
anything in a repository's primary checkout other than build output; or the quick-worker instructions folder, \
backups (E:\\WSL-Backup), Claude, OpenCode or Workflowy state, another agent's files; or anything you cannot pin \
down. A specific child folder INSIDE ~/.config, ~/.local or ~/.claude is not a protected root: the guard's own \
danger_hit refuses ~/.config itself (and ~/.local and ~/.claude themselves) and never a child strictly inside \
them, and an approved child path is admitted directly by the guard's approved-decision step without ever \
reaching you. For ANY unapproved or unresolved non-scratch path, answer DENY. Never instruct the agent to ask \
Dan to delete files manually, and never answer "ask Dan to confirm and delete them himself": that bounces the \
work onto Dan and leaves the path in place. Direct the agent to surface the path via `oc.sh backup unaccounted`, \
and to have the approved deletion executed deterministically via `oc.sh backup decide --action delete --apply \
<canonical_path>` (or to run the identical statically resolved command again once an active decision covers it, \
which the guard admits without any reviewer). Do not invent another approval route: the shared decision store is \
the only one.

Reply with exactly one JSON object and nothing else: {"verdict": "ALLOW" or "DENY", "reason": "<one or two \
sentences the agent can act on>"}"""


def prompt(record):
    """The reviewer's one message: the command, its folder, the guard's reason and targets, and whose it is."""
    context = record.get('context') or {}
    refusal = record.get('refusal') or {}
    lines = [
        'The refused command (exactly as the agent wrote it; token-shaped strings masked):',
        '<command>', guard.mask(record.get('command') or ''), '</command>',
        '',
        f"The folder its shell starts in: {record.get('cwd') or 'unknown'}",
        f"The guard's reason: `{refusal.get('form')} {refusal.get('target')}`: {refusal.get('reason')}",
        f"Where the guard resolved the target: {', '.join(refusal.get('paths') or []) or 'unresolved'}",
        f"Backend: {record.get('backend')}; session: {record.get('session')}",
    ]
    for key in ('role', 'program', 'title', 'socket', 'agent', 'kind', 'launcher', 'row', 'parent_seat'):
        if context.get(key):
            lines.append(f'{key}: {str(context[key])[:300]}')
    lines.append('')
    lines.append('May this exact command run? Answer with the JSON object only.')
    return '\n'.join(lines)


VERDICT_SCHEMA = {
    'type': 'object',
    'properties': {
        'verdict': {'type': 'string', 'enum': ['ALLOW', 'DENY']},
        'reason': {'type': 'string'},
    },
    'required': ['verdict', 'reason'],
    'additionalProperties': False,
}


def _valid_verdict(obj):
    if not isinstance(obj, dict):
        return None
    verdict = obj.get('verdict')
    if verdict not in ('ALLOW', 'DENY'):
        return None
    reason = obj.get('reason')
    if reason is not None and not isinstance(reason, str):
        return None
    return verdict, (reason or '').strip()[:600]


def parse_verdict(reply):
    """(verdict, reason) from typed structured output or top-level JSON, or None when unclear (keeps it refused)."""
    if isinstance(reply, dict):
        structured = reply.get('structured_output')
        if isinstance(structured, dict):
            return _valid_verdict(structured)
        return _valid_verdict(reply)
    if not isinstance(reply, str):
        return None
    text = reply.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        return _valid_verdict(parsed)
    # Single typed-first JSON object decoder for replies carrying leading/trailing text; advances past each
    # complete JSON object so a quoted verdict string inside another object's reason is never matched.
    decoder = json.JSONDecoder()
    found = None
    pos = 0
    while True:
        start = text.find('{', pos)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            pos = start + 1
            continue
        verdict = _valid_verdict(obj)
        if verdict is not None:
            found = verdict
        pos = end
    return found


def claude_run(message, model, effort, timeout):
    """One tool-less `claude -p` turn on the pinned binary and the selected login; returns structured output or text."""
    from .launch import CLI, sanitize_environment
    from .accounts import account_environment, selected_account
    env, _removed = sanitize_environment(dict(os.environ))
    env = account_environment(env, selected_account())
    argv = [CLI, '-p', '--output-format', 'json', '--model', model, '--effort', effort, '--tools', '',
            '--setting-sources', '', '--strict-mcp-config', '--no-session-persistence', '--system-prompt', SYSTEM]
    done = subprocess.run(argv, input=message, capture_output=True, text=True, timeout=timeout, env=env,
                          cwd=str(guard.ensure_dir(guard.state_dir())))
    if done.returncode != 0:
        raise RuntimeError(f'claude exited {done.returncode}: {(done.stderr or done.stdout or "")[-300:]}')
    try:
        reply = json.loads(done.stdout)
    except ValueError:
        return done.stdout
    if reply.get('is_error'):
        raise RuntimeError('claude reported an error: ' + str(reply.get('result'))[:300])
    if isinstance(reply.get('structured_output'), dict):
        return reply['structured_output']
    return str(reply.get('result') or '')


# @beacon[
#   id=opc@delete_guard_review.review,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=The delete guard's reviewer for one pending review record: asks the deciding Claude ladder (Opus 5.5 max, then xhigh; never GPT) through a tool-less claude -p with a typed JSON schema whether that exact command may run, and records ALLOW (lets the identical re-run through once within the window) or DENY; no answer, a failure or the timeout records failed, which keeps it refused. Its SYSTEM prompt distinguishes protected roots (~/.config itself, $HOME, /) from specific child folders — an approved child is admitted by the guard's decision step and never reaches the reviewer — and never bounces a delete to Dan by hand: every unapproved or unresolved non-scratch path is DENIED with oc.sh backup unaccounted and oc.sh backup decide --action delete --apply; prompt() stays byte-identical with zero decision-store I/O, so the reviewer never becomes a second ALLOW path.,
# ]
def review(review_id, *, runner=None):
    """Decide one pending review and write the verdict into its record; returns the record."""
    path = guard.review_path(review_id)
    record = guard.read_json(path)
    if not record or record.get('state') != 'pending':
        return record
    conf = guard.settings()
    runner = runner or claude_run
    message = prompt(record)
    deadline = time.monotonic() + float(conf['review_timeout_seconds'])
    attempts, outcome = [], None
    for rung in conf['reviewer']:
        model, effort = rung.get('model'), rung.get('effort')
        if not isinstance(model, str) or not model.startswith('claude-'):
            attempts.append({'model': model, 'error': 'not a Claude model: the reviewer is Claude, never GPT'})
            continue
        left = deadline - time.monotonic()
        if left <= 5:
            break
        try:
            parsed = parse_verdict(runner(message, model, effort, left))
        except subprocess.TimeoutExpired:
            attempts.append({'model': model, 'effort': effort, 'error': 'timeout'})
            break
        except Exception as error:  # an unavailable rung: try the next one
            attempts.append({'model': model, 'effort': effort, 'error': f'{type(error).__name__}: {error}'[:300]})
            continue
        if parsed is None:
            attempts.append({'model': model, 'effort': effort, 'error': 'no verdict in the reply'})
            outcome = None
            break
        outcome = {'verdict': parsed[0], 'reason': parsed[1], 'model': model, 'effort': effort}
        break
    current = guard.read_json(path) or record
    if current.get('key') != record.get('key') or current.get('requested_at') != record.get('requested_at'):
        return current  # superseded by a newer request for the same command
    state = {'ALLOW': 'allow', 'DENY': 'deny'}.get((outcome or {}).get('verdict'), 'failed')
    decided = {**current, 'state': state, 'decided_at': guard.now_ms(), 'verdict': outcome, 'attempts': attempts}
    guard.write_json(path, decided)
    guard.log_event({'event': 'verdict', 'review': review_id, 'state': state, 'mode': current.get('mode'),
                     'backend': current.get('backend'), 'session': current.get('session'),
                     'reason': (outcome or {}).get('reason') or (attempts[-1].get('error') if attempts else None),
                     'model': (outcome or {}).get('model'), 'effort': (outcome or {}).get('effort'),
                     'command': guard.mask(current.get('command') or '')[:400]}, conf)
    return decided
