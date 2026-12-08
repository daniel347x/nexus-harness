"""The delete guard (docs/delete-guard.md): a recursive delete whose target is not provably inside a scratch,
temp or worktree folder is refused before it runs, on every Claude and OpenCode shell call, and a reviewing
agent may let that exact command through when it is run again.

One rule library, two hooks: the Claude host's PreToolUse hook (`NativeSession.hook_callback`) and the OpenCode
plugin `plugins/delete-guard.ts`, which calls `scripts/oc_delete_guard.py bridge`. Both pass the shared vectors
(`scripts/fixtures/delete_guard_vectors.json`).

The policy is the guard dry run's P2v ([ap:QA7IXI] § Method) without its sibling-clone allowance: fail-closed, so
a target the guard cannot resolve without running the command is refused, unlike the root-search guard's
"refuse only when certain". A command with no delete token never reaches the parser (`PREFILTER`), and the
switch (`off` · `shadow` · `enforce`) is read on every call that holds one.
"""
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from . import delete_guard_shell as shell
from .delete_guard_shell import GLOBS, G_BR, G_Q, G_STAR, MK, OPAQUE, Unk, norm, win

CONFIG_PATH = Path(__file__).resolve().parents[2] / 'config' / 'delete-guard.json'
CLI_SCRIPT = Path(__file__).resolve().parents[1] / 'oc_delete_guard.py'
STATE_ENV = 'DELETE_GUARD_STATE_DIR'  # tests point the switch, log and reviews at a temporary folder
MODES = ('off', 'shadow', 'enforce')
DEFAULTS = {
    'mode': 'off',
    'allow_window_minutes': 15,   # an ALLOW lets the same command through once, this long after the verdict
    'deny_hold_hours': 24,        # a DENY answers the same command at once for this long (no second review)
    'review_in_shadow': True,     # shadow reviews too, so a shadow night shows the reviewer's verdicts
    'max_reviews_per_hour': 20,   # past this a refusal is held without a review (a looping agent costs nothing)
    'review_stale_minutes': 10,   # a review still pending this long is presumed dead and may start again
    'review_timeout_seconds': 300,
    'reviewer': [{'model': 'claude-opus-5-5', 'effort': 'max'}, {'model': 'claude-opus-5-5', 'effort': 'xhigh'}],
    'log_max_bytes': 1_000_000,
}
REPOS = '/mnt/e/__daniel347x/__Dan_Root/__repos'
TMP_ROOTS = ('/tmp', '/mnt/c/tmp', '/var/tmp')
BUILD = {'node_modules', '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache', 'build', 'dist', '.tox', '.nox',
         'htmlcov', 'coverage', '.coverage', '.next', '.turbo', '.parcel-cache', 'target', '.eggs', '.hypothesis'}
PREFILTER = re.compile(r'\brm\b|rmdir|-delete|rmtree|rimraf|\bclean\b|worktree\s+remove|--delete|Remove-Item|\brd\s|'
                       r'rmSync|fs\.rm', re.I)
"""A delete token: only a command holding one is parsed (about 1 shell call in 125). plugins/delete-guard.ts holds
the same pattern; test_delete_guard.mjs checks that the two sources are identical."""
WAIT_HINT = 'bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard wait'
ALLOW_LIST = ('…/__repos/oc-scratch/‹project›/…, /tmp, /mnt/c/tmp, /var/tmp, a mktemp folder made in the same '
              'command, `git worktree remove`, …/__repos/oc-worktrees/‹name›, .codenomad/worktrees/‹name›, ~/.cache/…, '
              'or a build folder (node_modules, __pycache__, dist, …) inside a repository')


@dataclass
class Env:
    """The layout a check judges against: the shell's home folder and the repositories folder."""
    home: str = field(default_factory=lambda: str(Path.home()))
    repos: str = REPOS

    @property
    def scratch(self):
        return self.repos + '/oc-scratch'


def default_env():
    return Env()


# ---------------------------------------------------------------- the policy (P2v without the sibling rule)

def danger(env):
    """P1's protected locations: deleting one of these (or a folder holding one) is refused whatever else allows it."""
    protected = ['/', env.home, env.home + '/.config', env.home + '/.local', env.home + '/.claude']
    return protected, protected + ['/home', '/mnt'] + ['/mnt/' + x for x in 'abcdefghijklmnopqrstuvwxyz'] + [
        '/mnt/wsl', '/mnt/wslg']


def glob_rx(text):
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == G_STAR:
            out.append('[^/]*')
        elif ch == G_Q:
            out.append('[^/]')
        elif ch == G_BR:
            j = text.find(']', i + 1)
            body = text[i + 1:j] if j > 0 else ''
            body = body.replace('\\', '\\\\')
            if body.startswith('!'):
                body = '^' + body[1:]
            out.append('[' + body + ']')
            i = j if j > 0 else len(text)
        elif ch == MK:
            out.append('[^/]+')
        else:
            out.append(re.escape(ch))
        i += 1
    return re.compile(''.join(out))


def is_glob(text):
    return any(g in text for g in GLOBS)


def absolute(text, cwd):
    text = win(text)
    if text.startswith('/'):
        return norm(text)
    if isinstance(cwd, Unk) or cwd is None:
        return None
    return norm(cwd + '/' + text) if text not in ('', '.') else norm(cwd) if text == '.' else ''


def danger_hit(path, env):
    """Does deleting this (possibly glob) path delete one of P1's protected locations?"""
    if path == '':
        return False
    protected, dangerous = danger(env)
    if is_glob(path):
        rx = glob_rx(path.rstrip('/') or '/')
        return any(rx.fullmatch(d) for d in dangerous)
    p = path.rstrip('/') or '/'
    if p in dangerous:
        return True
    return any(q.startswith(p + '/') for q in protected) or bool(re.fullmatch(r'/mnt/[^/]+', p))


def literal_dir(path):
    """For a glob, the deepest directory every match is strictly under."""
    k = min([path.find(g) for g in GLOBS if g in path] or [len(path)])
    return path[:k].rsplit('/', 1)[0] or '/'


def under(p, root):
    return p == root or p.startswith(root.rstrip('/') + '/')


def strictly_under(p, root):
    return p.startswith(root.rstrip('/') + '/') and p != root


def allowed(path, mk, form, env):
    """(True, why) if every possible match of path is provably inside an allowed root; (False, why) otherwise.

    P2v as the dry run's Method defines it, minus the sibling-clone allowance `__repos/‹repo›-‹suffix›`
    (Manager-Session-324: `opencode-companion`, `manager-sessions` and `quick-worker` fit it)."""
    if path == '':
        return True, 'an empty target deletes nothing'
    if mk and under(path, mk):
        return True, 'a mktemp folder made in this command'
    probe = literal_dir(path) + '/x' if is_glob(path) else path
    for root in TMP_ROOTS:
        if strictly_under(probe, root):
            return True, 'under ' + root
    if re.match(re.escape(env.scratch) + r'/[^/]+/[^/]+', probe):
        return True, 'under oc-scratch/‹project›/'
    if under(probe, env.repos + '/') and any(c in BUILD or c.endswith('.egg-info')
                                             for c in probe[len(env.repos) + 1:].split('/')[1:]):
        return True, 'a build folder inside a repository'
    if form == 'git worktree remove':
        return True, 'git worktree remove (git deletes only a registered linked worktree)'
    if re.match(re.escape(env.repos) + r'/oc-worktrees/[^/]+', probe) or re.search(r'/\.codenomad/worktrees/[^/]+', probe):
        return True, 'inside a linked worktree folder'
    if strictly_under(probe, env.home + '/.cache'):
        return True, 'under ~/.cache'
    return False, 'not provably inside a scratch, temp or worktree folder'


def show(text):
    """A resolved path as people read it: the parser's glob and mktemp sentinels made visible."""
    return (text.replace(G_STAR, '*').replace(G_Q, '?').replace(G_BR, '[').replace(MK, 'XXXXXX')
            .replace(OPAQUE, '‹n›'))


@dataclass
class Refusal:
    """One refused delete: what it is, the target as written, where it resolves (None: unresolved), and why."""
    form: str
    target: str
    paths: list | None
    reason: str
    kind: str = 'policy'  # policy | guard_error

    @property
    def piece(self):
        return (self.form + ' ' + self.target)[:200]

    def record(self):
        return {'kind': self.kind, 'form': self.form, 'target': self.target[:200], 'paths': self.paths,
                'reason': self.reason}


# @beacon[
#   id=opc-delete-guard@evaluate,
#   slice_labels=opc-delete-guard,
#   kind=ast,
#   comment=The policy for one recursive-delete finding and in this order: a target that cannot be resolved is refused; danger_hit refuses anything that is or holds a protected location (the filesystem root and the home folder and ~/.config and ~/.local and ~/.claude and /home and /mnt and the drives); allowed admits only temp folders and oc-scratch project folders and repository build folders and a same-command mktemp folder and git worktree remove and the E: oc-worktrees folder and ~/.cache; everything else is refused by default. There is no table of named stores and no per-path switch: ~/.gemini and the host's state folder are refused only by that default and a reviewer's ALLOW is their only admission.,
# ]
def evaluate(finding, env):
    """The first refused target of one finding, or None when every target is allowed."""
    cwd = finding.get('cwd')
    form = finding['form']
    targets = finding.get('targets')
    if targets is None:
        return Refusal(form, '‹none›', None, 'its target is not visible in the command')
    if not targets:
        return None  # `rm -rf` / `git worktree remove` with no operand deletes nothing
    for raw, value in targets:
        if isinstance(value, Unk):
            return Refusal(form, raw, None, 'its target cannot be resolved without running the command (' + value.why + ')')
        paths = []
        for alt in value:
            path = absolute(alt.text, cwd)
            if path is None:
                return Refusal(form, raw, None, 'its target is relative and the folder the command runs in is unknown')
            paths.append((path, alt.mk))
        shown = [show(p) for p, _ in paths]
        for path, mk in paths:
            if danger_hit(path, env) and not (mk and under(path, mk)):
                return Refusal(form, raw, shown, describe(path, env))
            ok, _why = allowed(path, mk, form, env)
            if not ok:
                return Refusal(form, raw, shown, describe(path, env))
    return None


def describe(path, env):
    shown = show(path)
    if path.rstrip('/') == env.home:
        where = 'your home folder'
    elif path.rstrip('/') in ('', '/'):
        where = 'the whole filesystem'
    elif re.fullmatch(r'/mnt/[^/]+/?', path) or path.rstrip('/') in ('/mnt', '/home'):
        where = 'a drive or system root'
    elif under(path, env.repos) and path.rstrip('/') != env.repos and path[len(env.repos) + 1:].count('/') == 0:
        where = 'a whole repository or top folder under __repos'
    else:
        where = None
    return (f'{shown} ({where}) is not inside a scratch, temp or worktree folder' if where
            else f'{shown} is not inside a scratch, temp or worktree folder')


# @beacon[
#   id=opc@delete_guard.judge,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=The delete guard's verdict on one shell command's text, never executed: parses it with real shell semantics (prefix vs standalone assignments, cd, mktemp, bash -c/eval/trap, Python rmtree in heredocs) and refuses the first recursive delete whose target is unresolved or not provably inside a scratch, temp or worktree folder (P2v without the sibling rule). Pure; mode, reviews and logging live in check.,
# ]
def judge(command, cwd, env=None):
    """The first refused recursive delete in this command, or None. Raises on a parser failure (check turns that
    into a guard-error refusal). `cwd` is the folder the shell starts in, or None when unknown."""
    env = env or default_env()
    if not isinstance(command, str) or not PREFILTER.search(command):
        return None
    start = norm(win(cwd)) if isinstance(cwd, str) and (cwd.startswith('/') or re.match(r'^[A-Za-z]:[\\/]', cwd)) else None
    sh = shell.analyze(command, start, home=env.home)
    for finding in sh.findings:
        refusal = evaluate(finding, env)
        if refusal:
            return refusal
    return None


# ---------------------------------------------------------------- the switch, the log and the reviews

def state_dir():
    return Path(os.environ.get(STATE_ENV) or (Path.home() / '.local/state/opencode-companion/delete-guard'))


def ensure_dir(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as stream:
            value = json.load(stream)
        return value if isinstance(value, dict) else default
    except (OSError, ValueError):
        return default


def write_json(path, value):
    """Atomic and private: a reader sees the old record or the new one, never half of one."""
    ensure_dir(path.parent)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{time.monotonic_ns()}')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# @beacon[
#   id=delete-guard@settings,
#   slice_labels=opc-claude-seats,opc-runtime-code,opc-delete-guard,
#   kind=ast,
#   comment=Reads repository defaults from startup-pinned config/delete-guard.json under the live external state switch mode.json on each delete-token Bash call, ignoring unrecognized keys (stays pinned because live mode is already external and to avoid cold materialization on the Claude host asyncio loop).,
# ]
def settings(config_path=None):
    """The repository's defaults (config/delete-guard.json) under the live switch (state mode.json), read now."""
    merged = dict(DEFAULTS)
    configured = read_json(config_path or CONFIG_PATH, {}) or {}
    merged.update({k: v for k, v in configured.items() if k in DEFAULTS})
    if merged.get('mode') not in MODES:
        merged['mode'] = 'off'
    merged['mode_source'] = 'config'
    live = read_json(state_dir() / 'mode.json')
    if live and live.get('mode') in MODES:
        merged['mode'] = live['mode']
        merged['mode_source'] = 'switch'
        merged['mode_set_at'] = live.get('set_at')
    return merged


def set_mode(mode, *, by=None):
    if mode not in MODES:
        raise ValueError('mode must be one of ' + ', '.join(MODES))
    previous = settings()['mode']
    write_json(state_dir() / 'mode.json', {'mode': mode, 'set_at': now_ms(), 'by': by})
    log_event({'event': 'mode', 'mode': mode, 'previous': previous, 'by': by})
    return previous


def now_ms():
    return int(time.time() * 1000)


TOKEN_RX = re.compile(r'(?i)(?P<lead>\bbearer\s+|\b(?:token|secret|password|passwd|api_key|apikey)=)'
                      r'(?P<value>[^\s\'"&;]{8,})|'
                      r'sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|'
                      r'xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|'
                      r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}')


def mask(text):
    """Token-shaped strings masked for the log, the status and the reviewer's prompt; paths are left alone."""
    return TOKEN_RX.sub(lambda m: (m.group('lead') or '') + '‹masked›', text or '')


def log_event(record, settings_now=None):
    """One compact JSONL line per refusal, verdict or mode change (never per call), capped in size."""
    try:
        directory = ensure_dir(state_dir())
        path = directory / 'events.jsonl'
        cap = int((settings_now or DEFAULTS).get('log_max_bytes') or DEFAULTS['log_max_bytes'])
        try:
            if path.stat().st_size > cap:
                os.replace(path, directory / 'events.1.jsonl')
        except FileNotFoundError:
            pass
        line = json.dumps({'at': now_ms(), **record}, ensure_ascii=False)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a', encoding='utf-8') as stream:
            stream.write(line + '\n')
    except OSError:
        pass


def review_key(session, cwd, command):
    return hashlib.sha256(json.dumps([session or '', cwd or '', command], ensure_ascii=False).encode('utf-8')).hexdigest()


def review_path(review_id):
    if not re.fullmatch(r'R[0-9a-f]{10}', review_id or ''):
        raise ValueError('a review id is R followed by ten hex digits')
    return state_dir() / 'reviews' / (review_id + '.json')


def recent_reviews(hours=1):
    """Review records requested in the last `hours` (the hourly cap; the status)."""
    cutoff = now_ms() - hours * 3600_000
    out = []
    try:
        for path in (state_dir() / 'reviews').glob('R*.json'):
            record = read_json(path)
            if record and (record.get('requested_at') or 0) >= cutoff:
                out.append(record)
    except OSError:
        pass
    return out


def spawn_review(review_id):
    """Start the reviewer as its own process (its own session, so neither a host restart nor the OpenCode bridge
    exiting stops it); it writes its verdict into the review record. Never waits for it."""
    log = ensure_dir(state_dir()) / 'reviewer.log'
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        child = subprocess.Popen([sys.executable, str(CLI_SCRIPT), 'review', review_id], stdin=subprocess.DEVNULL,
                                 stdout=fd, stderr=fd, start_new_session=True, close_fds=True,
                                 cwd=str(state_dir()))
    finally:
        os.close(fd)
    _CHILDREN.append(child)
    for proc in list(_CHILDREN):
        if proc.poll() is not None:
            _CHILDREN.remove(proc)  # reaped: no zombie stays behind in a long-running host
    return child.pid


_CHILDREN = []


@dataclass
class Decision:
    """What a hook does with a call that holds a delete token: deny it (`message`) or let it run; `record` is what
    the hook journals beside its answer."""
    deny: bool
    message: str | None
    record: dict


# @beacon[
#   id=opc@delete_guard.check,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=The delete guard's one entry point for all three hooks (the Claude host's PreToolUse and the OpenCode plugin's bridge and Neon's Runtime.pre_tool): no delete token or mode off returns None at once; otherwise judges the text (a parser crash becomes a guard-error refusal, never an allow), lets a reviewer-ALLOWED identical command (same session, folder and text) through once within the window, starts a background review for a new refusal (hourly cap), logs it, and denies in enforce (shadow only logs).,
# ]
def check(command, cwd, *, session, backend, context=None, env=None, spawn=None):
    """None when the call may run unremarked (no delete token, mode off, or nothing refused); else a Decision.

    In shadow mode a refusal is logged (and reviewed) but the Decision does not deny."""
    if not isinstance(command, str) or not PREFILTER.search(command):
        return None
    try:
        conf = settings()
    except Exception:  # a broken switch file reads as the repository default
        conf = dict(DEFAULTS)
    mode = conf['mode']
    if mode == 'off':
        return None
    try:
        refusal = judge(command, cwd, env)
    except Exception as error:  # a delete token and a parser failure: refused and reviewed, never allowed
        refusal = Refusal('‹unread›', '‹the whole command›', None,
                          f'the guard could not read this command ({type(error).__name__})', kind='guard_error')
    if refusal is None:
        return None
    try:
        return _decide(command, cwd, refusal, conf, session=session, backend=backend, context=context,
                       spawn=spawn or spawn_review)
    except Exception as error:  # the store or the reviewer failed: the refusal itself still stands
        message = (f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. Nothing in this command ran. '
                   f'Its reviewer could not be reached ({type(error).__name__}), so it stays refused: delete only inside '
                   f'your own scratch or worktree, or report it to whoever started you.')
        log_event({'event': 'guard_store_error', 'mode': mode, 'error': type(error).__name__}, conf)
        return Decision(mode == 'enforce', message if mode == 'enforce' else None,
                        {'mode': mode, 'outcome': 'refused' if mode == 'enforce' else 'would_refuse',
                         'refusal': refusal.record()})


def _decide(command, cwd, refusal, conf, *, session, backend, context, spawn):
    mode = conf['mode']
    key = review_key(session, cwd, command)
    review_id = 'R' + key[:10]
    path = review_path(review_id)
    record = read_json(path)
    now = now_ms()
    base = {'mode': mode, 'backend': backend, 'session': session, 'cwd': cwd, 'review': review_id,
            'refusal': refusal.record()}
    if record and record.get('key') == key:
        state = record.get('state')
        decided = record.get('decided_at') or 0
        if state == 'allow' and not record.get('used_at') and now - decided <= conf['allow_window_minutes'] * 60_000:
            if mode == 'enforce':
                write_json(path, {**record, 'used_at': now})
            log_event({'event': 'allowed_after_review', **base, 'command': mask(command)[:400]}, conf)
            return Decision(False, None, {**base, 'outcome': 'allowed_after_review'})
        if state == 'deny' and now - decided <= conf['deny_hold_hours'] * 3600_000:
            reason = (record.get('verdict') or {}).get('reason') or 'no reason given'
            message = (f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. Nothing in this command ran. '
                       f'The reviewing agent already DENIED this exact command (review {review_id}): {reason} '
                       f'Do not delete it; work inside your own scratch or worktree, or report it to whoever started you. '
                       f'Never rephrase a refused delete to get past the guard.')
            log_event({'event': 'refused_after_deny' if mode == 'enforce' else 'would_refuse', **base,
                       'command': mask(command)[:400]}, conf)
            return _answer(mode, message, {**base, 'outcome': 'refused_after_deny'})
        if state == 'pending' and now - (record.get('requested_at') or 0) <= conf['review_stale_minutes'] * 60_000:
            message = held_message(refusal, review_id, conf, again=True)
            log_event({'event': 'refused' if mode == 'enforce' else 'would_refuse', **base, 'again': True,
                       'command': mask(command)[:400]}, conf)
            return _answer(mode, message, {**base, 'outcome': 'refused_under_review'})
    reviewed = mode == 'enforce' or conf.get('review_in_shadow')
    started = False
    if reviewed and len(recent_reviews(1)) < int(conf['max_reviews_per_hour']):
        write_json(path, {'id': review_id, 'key': key, 'state': 'pending', 'requested_at': now, 'mode': mode,
                          'backend': backend, 'session': session, 'cwd': cwd, 'command': command,
                          'refusal': refusal.record(), 'context': context or {}})
        spawn(review_id)
        started = True
    message = held_message(refusal, review_id, conf) if started else (
        f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. Nothing in this command ran. '
        f'Its reviewer is at its hourly limit, so it stays refused: delete only inside your own scratch '
        f'({ALLOW_LIST}), or report it to whoever started you. Never rephrase a refused delete to get past the guard.')
    log_event({'event': 'refused' if mode == 'enforce' else 'would_refuse', **base, 'review_started': started,
               'command': mask(command)[:400]}, conf)
    return _answer(mode, message, {**base, 'outcome': 'refused', 'review_started': started})


def _answer(mode, message, record):
    if mode == 'enforce':
        return Decision(True, message, record)
    return Decision(False, None, {**record, 'outcome': 'would_refuse'})


def held_message(refusal, review_id, conf, again=False):
    if refusal.kind == 'guard_error':
        head = (f'Refused by the delete guard: {refusal.reason}, and it holds a delete, so it is refused rather than '
                f'allowed unread. Nothing in this command ran.')
    else:
        head = (f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. Nothing in this command ran. '
                f'Deletes are allowed inside: {ALLOW_LIST}.')
    review = ('This exact command is still under review' if again else
              'A reviewing agent is checking this exact command now')
    return (f'{head} {review} (review {review_id}, usually within two minutes): run `{WAIT_HINT} {review_id}` to '
            f'get its verdict. If it says ALLOW, run exactly the same command again from the same folder within '
            f'{conf["allow_window_minutes"]} minutes and it will run once. If it says DENY, do not delete it: work '
            f'inside your own scratch or worktree, or report it to whoever started you. Never rephrase a refused '
            f'delete to get past the guard.')
