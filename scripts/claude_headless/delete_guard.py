"""The delete guard (docs/delete-guard.md): a recursive delete whose target is not provably inside a scratch,
temp or worktree folder is refused before it runs, on every Claude, OpenCode, and Antigravity/Neon shell call,
unless an approved delete decision in Unit 8's `backup.decisions` store verifies and admits it (protected roots
and History-managed stores are never liftable).

One rule library, three hooks: the Claude host's PreToolUse / permission hook (`NativeSession`), the
OpenCode Effect-native plugin `plugins/delete-guard.ts` (via `scripts/oc_delete_guard.py bridge`), and
Antigravity/Neon's PreToolUse hook (`Runtime._handle_hook`). All pass the shared vectors
(`scripts/fixtures/delete_guard_vectors.json`) and share one Desk-notice eligibility gate inside `check()`.

The policy is fail-closed: a target the guard cannot resolve without running the command, an unreadable
`config/delete-guard.json`, a broken `backup.decisions` store, or an `unknown_coverage` / `not_known` I-15
lineage read is refused explicitly in `enforce` mode (never swallowed, never falling back to `off`).
A command with no delete token never reaches the parser (`PREFILTER`).
"""
from collections.abc import Sequence
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
import sqlite3
from typing import Literal

from . import delete_guard_shell as shell
from .delete_guard_shell import GLOBS, G_BR, G_Q, G_STAR, MK, OPAQUE, Unk, norm, win

logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).resolve().parents[2] / 'config' / 'delete-guard.json'
MODES = ('off', 'shadow', 'enforce')
REPOS = '/mnt/e/__daniel347x/__Dan_Root/__repos'
TMP_ROOTS = ('/tmp', '/mnt/c/tmp', '/var/tmp')
BUILD = {'node_modules', '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache', 'build', 'dist', '.tox', '.nox',
         'htmlcov', 'coverage', '.coverage', '.next', '.turbo', '.parcel-cache', 'target', '.eggs', '.hypothesis'}
PREFILTER = re.compile(r'\brm\b|rmdir|-delete|rmtree|rimraf|\bclean\b|worktree\s+remove|--delete|Remove-Item|\brd\s|'
                       r'rmSync|fs\.rm', re.I)
"""A delete token: only a command holding one is parsed (about 1 shell call in 125). plugins/delete-guard.ts holds
the same pattern; test_delete_guard.mjs checks that the two sources are identical."""
REFUSAL_CODES = ('managed', 'unresolved', 'danger', 'default', 'guard_error')
"""Every `Refusal.code`: step 1 `unresolved`, step 2 `danger`, step 3 `managed` (History-owned `managed_home_rel`,
never lifted by `allowed` or `approved`), step 5 `default`, and parser failure `guard_error`."""
RefusalCode = Literal['managed', 'unresolved', 'danger', 'default', 'guard_error']
HISTORY_PURGE_HINT = 'oc.sh history purge --key K [--apply]'
DECIDE_HINT = ('A recorded delete decision lets the guard admit this path: '
               '`oc.sh backup decide --action delete --by-role ROLE --by-ref REF --reason-file F '
               '--apply <canonical_path>` records and executes it (supply the actual role, reference and reason), and '
               '`oc.sh backup unaccounted` lists the leftovers worth approving.')
DESK_HINT = 'oc.sh ask "role:desk"'
DESK_REVIEW_HINT = (
    'ask Desk via `oc.sh ask "role:desk"` (or escalate urgently via `--manager primary`; '
    'inbox and Desk windows run on ~10-minute latency)'
)
ALLOW_LIST = ('…/__repos/oc-scratch/‹project›/…, /tmp, /mnt/c/tmp, /var/tmp, a mktemp folder made in the same '
              'command, `git worktree remove`, …/__repos/oc-worktrees/‹name›, .codenomad/worktrees/‹name›, ~/.cache/…, '
              'or a build folder (node_modules, __pycache__, dist, …) inside a repository')


class BackupDecisionStoreError(RuntimeError):
    """Raised when Unit 8's backup.decisions approval store is corrupt or unreadable."""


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

_PATH_DECLARATION_CACHE = {'key': None, 'value': None}


def _load_path_declarations(config_path=None):
    """The ONE declaration of protected, dangerous and managed path roots, read from `config/delete-guard.json`.

    Cached on the file's full stat identity, so a steady-state call is one `stat()` and a rewritten (or
    monkeypatched `CONFIG_PATH`) file is reloaded at once. Fail-closed by design: a missing, unreadable,
    malformed or incomplete file raises `OSError`/`ValueError` loudly — there is no second hardcoded list.
    """
    path = Path(config_path or CONFIG_PATH)
    info = path.stat()
    key = (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if _PATH_DECLARATION_CACHE['key'] == key:
        return _PATH_DECLARATION_CACHE['value']
    text = path.read_text(encoding='utf-8')
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ValueError(f'{path}: not valid JSON ({error})') from error
    if not isinstance(data, dict):
        raise ValueError(f'{path}: the path declarations must be a JSON object')

    def strings(name):
        value = data.get(name)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f'{path}: {name} must be a list of strings')
        return list(value)

    def absolute(name, *, required):
        value = strings(name)
        if required and not value:
            raise ValueError(f'{path}: {name} must list at least one absolute path')
        if any(not item.startswith('/') for item in value):
            raise ValueError(f'{path}: every {name} entry must start with "/"')
        return value

    protected_abs = absolute('protected_abs', required=True)
    protected_home_rel = strings('protected_home_rel')
    if not protected_home_rel:
        raise ValueError(f'{path}: protected_home_rel must list at least one home-relative folder')
    dangerous_abs = absolute('dangerous_abs', required=False)
    managed_home_rel = strings('managed_home_rel')
    pattern = data.get('drive_root_pattern')
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f'{path}: drive_root_pattern must be a non-empty regular expression string')
    try:
        drive_root_re = re.compile(pattern)
    except re.error as error:
        raise ValueError(f'{path}: drive_root_pattern does not compile ({error})') from error
    value = {
        'protected_abs': protected_abs,
        'protected_home_rel': protected_home_rel,
        'dangerous_abs': dangerous_abs,
        'drive_root_pattern': pattern,
        'drive_root_re': drive_root_re,
        'managed_home_rel': managed_home_rel,
    }
    _PATH_DECLARATION_CACHE.update(key=key, value=value)
    return value


# @beacon[
#   id=delete-guard@read_mode,
#   slice_labels=opc-claude-seats,opc-runtime-code,opc-delete-guard,
#   kind=ast,
#   comment=Single live delete-guard mode reader over O0 N-3 Room.delete_guard_mode(): returns ('enforce'|'shadow'|'off', None) when recorded, or ('enforce', 'not known (<reason>)') on not_found, unknown_coverage, invalid value, or store read error (fail-closed, zero config or sidecar fallback).,
# ]
def read_mode(store=None, *, mode_reader=None):
    """Read live delete-guard mode (`off` | `shadow` | `enforce`) strictly through `Room.delete_guard_mode()`.

    Returns `(mode, mode_not_known_reason)`:
    - `('enforce' | 'shadow' | 'off', None)` when `operations.delete_guard_mode` holds a valid row;
    - `('enforce', 'not known (<reason>)')` when the row is absent (`not_found`), coverage is unknown
      (`unknown_coverage`), the store cannot be read, or the answer is invalid — enforcing fail-closed
      while stating why. Never reads `config/delete-guard.json` or any sidecar file.
    """
    from engine.room import Room
    from engine.store import StoreError

    opened_room = None
    try:
        if mode_reader is not None:
            answer = mode_reader()
        elif store is not None:
            answer = Room.over(store).delete_guard_mode()
        else:
            opened_room = Room.open()
            answer = opened_room.delete_guard_mode()
    except (OSError, sqlite3.Error, StoreError, ValueError, RuntimeError, ImportError) as error:
        return 'enforce', f'not known ({type(error).__name__}: {error})'
    finally:
        if opened_room is not None:
            opened_room.store.close()

    if not isinstance(answer, dict):
        return 'enforce', 'not known (Room.delete_guard_mode returned a non-dict answer)'
    if answer.get('ok') is True:
        data = answer.get('data')
        mode = data.get('mode') if isinstance(data, dict) else None
        if mode in MODES:
            return mode, None
        return 'enforce', f'not known (invalid mode {mode!r})'
    err_obj = answer.get('error') if isinstance(answer.get('error'), dict) else {}
    code = answer.get('code') or err_obj.get('code') or 'unknown_coverage'
    msg = answer.get('message') or err_obj.get('message') or 'delete_guard_mode unavailable'
    return 'enforce', f'not known ({code}: {msg})'


def danger(env, *, config_path=None):
    """P1's protected locations, from `config/delete-guard.json`: deleting one of these (or a folder holding one)
    is refused whatever else allows it."""
    declarations = _load_path_declarations(config_path)
    home = env.home.rstrip('/') or '/'
    protected = [p.rstrip('/') or '/' for p in declarations['protected_abs']]
    protected += [home if rel == '' else (home + '/' + rel.lstrip('/')) for rel in declarations['protected_home_rel']]
    drive_rx = declarations['drive_root_re']
    drive_roots = [f'/mnt/{letter}' for letter in 'abcdefghijklmnopqrstuvwxyz' if drive_rx.fullmatch(f'/mnt/{letter}')]
    dangerous = list(protected) + [p.rstrip('/') or '/' for p in declarations['dangerous_abs']] + drive_roots
    return protected, dangerous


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


def danger_hit(path, env, *, config_path=None):
    """Does deleting this (possibly glob) path delete one of P1's protected locations?"""
    if path == '':
        return False
    declarations = _load_path_declarations(config_path)
    protected, dangerous = danger(env, config_path=config_path)
    if is_glob(path):
        rx = glob_rx(path.rstrip('/') or '/')
        return any(rx.fullmatch(d) for d in dangerous)
    p = path.rstrip('/') or '/'
    if p in dangerous:
        return True
    return any(q.startswith(p + '/') for q in protected) or bool(declarations['drive_root_re'].fullmatch(p))


def managed_roots(env, *, config_path=None):
    """History-managed store roots declared in `config/delete-guard.json::managed_home_rel`."""
    declarations = _load_path_declarations(config_path)
    home = env.home.rstrip('/') or '/'
    prefix = '' if home == '/' else home
    return [
        home if not rel.strip('/') else (prefix + '/' + rel.strip('/'))
        for rel in declarations['managed_home_rel']
    ]


def managed_hit(path, env, *, config_path=None):
    """Return the first History-managed root overlapped by `path` (exact, descendant, ancestor, or glob), or None."""
    if path == '':
        return None
    p = path.rstrip('/') or '/'
    p_parts = [c for c in p.split('/') if c]
    pattern_mode = is_glob(path) or MK in path
    for root in managed_roots(env, config_path=config_path):
        m_parts = [c for c in root.split('/') if c]
        k = min(len(p_parts), len(m_parts))
        if pattern_mode:
            if glob_rx('/'.join(p_parts[:k])).fullmatch('/'.join(m_parts[:k])):
                return root
        elif p_parts[:k] == m_parts[:k]:
            return root
    return None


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
    """One refused delete: what it is, the target as written, where it resolves (None: unresolved), why, and which
    step of the 6-step precedence refused it (`code`: managed · unresolved · danger · default · guard_error)."""
    form: str
    target: str
    paths: list | None
    reason: str
    kind: str = 'policy'  # policy | guard_error
    code: str = 'default'

    @property
    def piece(self):
        return (self.form + ' ' + self.target)[:200]

    def record(self):
        return {'kind': self.kind, 'code': self.code, 'form': self.form, 'target': self.target[:200],
                'paths': self.paths, 'reason': self.reason}


# @beacon[
#   id=opc-delete-guard@evaluate,
#   slice_labels=opc-delete-guard,
#   kind=ast,
#   comment=Evaluates one recursive-delete finding in fixed precedence: step 1 unresolved targets refuse (code=unresolved); step 2 danger_hit refuses protected/dangerous roots from stat-cached config/delete-guard.json (code=danger); step 3 bidirectional and glob-aware managed_hit refuses any path overlapping config/delete-guard.json::managed_home_rel (code=managed, never lifted by allowed, mktemp, git worktree remove, or approved); allowed admits temp, oc-scratch project, repo build, same-command mktemp, worktree, and ~/.cache paths; step 4 admits literal paths in the caller's approved set; step 5 everything else refuses by default (code=default).,
# ]
def evaluate(finding, env, *, approved=None, config_path=None):
    """The first refused target of one finding, or None when every target is allowed.

    `approved` is a pure set of canonical paths (no disk I/O here): step 4 admits a literal path in it, strictly after
    allowed(), managed_hit, and danger_hit, so it can never lift a protected root, a History-managed store, or an
    unresolved target."""
    return _evaluate(finding, env, approved, None, config_path=config_path)


def _evaluate(finding, env, approved, matched, *, config_path=None):
    """`evaluate`'s engine; `matched` (a list) collects each canonical path step 4 admits, for the admission seam."""
    cwd = finding.get('cwd')
    form = finding['form']
    targets = finding.get('targets')
    if targets is None:
        return Refusal(form, '‹none›', None, 'its target is not visible in the command', code='unresolved')
    if not targets:
        return None  # `rm -rf` / `git worktree remove` with no operand deletes nothing
    for raw, value in targets:
        if isinstance(value, Unk):
            return Refusal(form, raw, None, 'its target cannot be resolved without running the command (' + value.why + ')',
                           code='unresolved')
        paths = []
        for alt in value:
            path = absolute(alt.text, cwd)
            if path is None:
                return Refusal(form, raw, None, 'its target is relative and the folder the command runs in is unknown',
                               code='unresolved')
            paths.append((path, alt.mk))
        shown = [show(p) for p, _ in paths]
        for path, mk in paths:
            if danger_hit(path, env, config_path=config_path) and not (mk and under(path, mk)):
                return Refusal(form, raw, shown, describe(path, env), code='danger')
            managed = managed_hit(path, env, config_path=config_path)
            if managed:
                return Refusal(form, raw, shown, f'{show(path)} overlaps History-managed store {managed}', code='managed')
            ok, _why = allowed(path, mk, form, env)
            if not ok:
                canonical = path.rstrip('/') or '/'
                if approved and not is_glob(path) and canonical in approved:  # step 4: approved_decision
                    if matched is not None:
                        matched.append(canonical)
                    continue
                return Refusal(form, raw, shown, describe(path, env), code='default')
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
#   comment=Pure shell-delete verdict on one command's text (never executed): parses shell semantics (prefix vs standalone assignments, cd, mktemp, bash -c/eval/trap, Python rmtree in heredocs) and refuses the first recursive delete that fails evaluate() (unresolved, danger_hit, managed_home_rel before allowed/approved, or outside scratch/temp/worktree/cache unless covered by the caller's pure approved set). Mode, I-15 lineage, notice dispatch, and backup.decisions live in check.,
# ]
def judge(command, cwd, env=None, *, approved=None, config_path=None):
    """The first refused recursive delete in this command, or None. Raises on a parser failure (check turns that
    into a guard-error refusal). `cwd` is the folder the shell starts in, or None when unknown. `approved` is a pure
    set of canonical paths: no disk I/O happens here, so the same verdict is vector-testable in Python and Node."""
    return _judge_with_matches(command, cwd, env, approved=approved, config_path=config_path)[0]


def _judge_with_matches(command, cwd, env=None, *, approved=None, config_path=None):
    """`judge` plus the canonical paths step 4 admitted: (refusal, matched) — matched is empty when nothing was approved."""
    env = env or default_env()
    if not isinstance(command, str) or not PREFILTER.search(command):
        return None, []
    start = norm(win(cwd)) if isinstance(cwd, str) and (cwd.startswith('/') or re.match(r'^[A-Za-z]:[\\/]', cwd)) else None
    sh = shell.analyze(command, start, home=env.home)
    matched = []
    for finding in sh.findings:
        refusal = _evaluate(finding, env, approved, matched, config_path=config_path)
        if refusal:
            return refusal, matched
    return None, matched


# ---------------------------------------------------------------- masking, I-15 lineage and decisions

TOKEN_RX = re.compile(r'(?i)(?P<lead>\bbearer\s+|\b(?:token|secret|password|passwd|api_key|apikey)=)'
                      r'(?P<value>[^\s\'"&;]{8,})|'
                      r'sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|'
                      r'xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|'
                      r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}')


def mask(text):
    """Token-shaped strings masked for logs and admission metadata; paths are left alone."""
    return TOKEN_RX.sub(lambda m: (m.group('lead') or '') + '‹masked›', text or '')


@dataclass
class Decision:
    """What a hook does with a call that holds a delete token: deny it (`message`) or let it run; `record` is what
    the hook logs beside its answer."""
    deny: bool
    message: str | None
    record: dict


def _extract_command(command):
    """Accept both raw command strings (bridge/CLI) and Claude host tool_input dicts ({command|cmd})."""
    if isinstance(command, str):
        return command
    if isinstance(command, dict):
        raw = command.get('command')
        if isinstance(raw, str):
            return raw
        raw = command.get('cmd')
        if isinstance(raw, str):
            return raw
    return None


def _default_session_chain_reader(chain):
    from engine.room import Room
    from engine.store import StoreError

    room = None
    try:
        room = Room.open()
        return room.session_chain(chain)
    except (OSError, sqlite3.Error, StoreError, ValueError) as error:
        return {'ok': False, 'code': 'unknown_coverage', 'message': str(error)}
    finally:
        if room is not None:
            room.store.close()


def _resolve_lineage(chain, context, session_chain_reader=None):
    """Resolve optional I-15 Room.session_chain lineage context.

    `no_row` (`found: False`) is returned as `ok=True, found=False, coverage='no_row'` so callers still
    evaluate path rules (never allowed by virtue of `no_row`). `unknown_coverage` / `not_known` / read
    errors return `ok=False` so `enforce` mode fails closed by name.
    """
    if isinstance(context, dict):
        cov = context.get('coverage') or context.get('code')
        if cov in ('unknown_coverage', 'not_known'):
            msg = context.get('message') or context.get('error') or f'lineage coverage is {cov}'
            return {'ok': False, 'code': cov, 'message': str(msg)}
    if chain is None:
        return {'ok': True, 'found': None, 'coverage': 'not_supplied'}
    if isinstance(chain, (str, bytes, bytearray)) or not isinstance(chain, Sequence) or len(chain) == 0:
        return {'ok': False, 'code': 'unknown_coverage', 'message': 'session chain must be a non-empty sequence'}
    cleaned = [item.strip() if isinstance(item, str) else '' for item in chain]
    if any(not item for item in cleaned):
        return {'ok': False, 'code': 'unknown_coverage', 'message': 'session chain contains an empty or non-string id'}

    reader = session_chain_reader or _default_session_chain_reader
    try:
        answer = reader(cleaned)
    except (OSError, sqlite3.Error, ValueError, RuntimeError, ImportError) as error:
        return {'ok': False, 'code': 'unknown_coverage', 'message': f'{type(error).__name__}: {error}'}
    if not isinstance(answer, dict):
        return {'ok': False, 'code': 'unknown_coverage', 'message': 'Room.session_chain returned a non-dict answer'}
    if not answer.get('ok'):
        err_obj = answer.get('error') if isinstance(answer.get('error'), dict) else {}
        code = answer.get('code') or err_obj.get('code') or 'unknown_coverage'
        msg = answer.get('message') or err_obj.get('message') or 'Room.session_chain failed'
        return {'ok': False, 'code': str(code), 'message': str(msg)}
    data = answer.get('data')
    if not isinstance(data, dict) or not isinstance(data.get('found'), bool):
        return {'ok': False, 'code': 'unknown_coverage', 'message': 'Room.session_chain answer missing boolean data.found'}
    if data['found'] is False:
        return {'ok': True, 'found': False, 'coverage': 'no_row', 'chain': cleaned}
    return {
        'ok': True,
        'found': True,
        'coverage': 'rowed',
        'chain': cleaned,
        'id': data.get('id'),
        'role': data.get('role'),
        'program': data.get('program'),
        'parent': data.get('parent'),
        'socket': data.get('socket'),
    }


def _mode_not_known_suffix(mode_not_known_reason):
    if not mode_not_known_reason:
        return ''
    detail = mode_not_known_reason
    if detail.startswith('not known (') and detail.endswith(')'):
        detail = detail[len('not known ('):-1]
    return f' (delete_guard_mode is not known: {detail}; enforcing fail-closed)'


def _mode_record_fields(mode, mode_not_known_reason, *, call_id=None):
    fields = {'mode': mode, 'mode_status': 'not known' if mode_not_known_reason else 'recorded'}
    if mode_not_known_reason:
        fields['mode_reason'] = mode_not_known_reason
    if call_id is not None:
        fields['call_id'] = call_id
    return fields


def _answer(mode, message, record, *, shadow_outcome='would_refuse', mode_not_known_reason=None):
    if mode == 'enforce':
        return Decision(True, message + _mode_not_known_suffix(mode_not_known_reason), record)
    return Decision(False, None, {**record, 'outcome': shadow_outcome})


def _refusal_message(refusal):
    if refusal.kind == 'guard_error':
        return (f'Refused by the delete guard: {refusal.reason}, and it holds a delete, so it is refused rather than '
                f'allowed unread. Nothing in this command ran. Deletes are allowed inside: {ALLOW_LIST}. '
                f'If this delete is needed, {DESK_REVIEW_HINT}. Never rephrase a refused delete to get '
                f'past the guard.')
    if refusal.code == 'managed':
        return (f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. Nothing in this command ran. '
                f'This store is owned by History and cannot be shell-deleted or approved as a backup delete decision; '
                f'for explicit cleanup use `{HISTORY_PURGE_HINT}`, or leave session-local files for History lifecycle '
                f'cleanup. For disposable scratch, deletes are allowed inside: {ALLOW_LIST}. '
                f'Never rephrase a refused delete to get past the guard.')
    if refusal.code == 'default':
        return (f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. Nothing in this command ran. '
                f'Deletes are allowed inside: {ALLOW_LIST}. {DECIDE_HINT} If this delete is genuinely needed, '
                f'{DESK_REVIEW_HINT} so Desk can record an approved decision with `oc.sh backup decide` and answer '
                f'with `oc.sh room answer M-<n> --file F` using the actual ask number and answer file. '
                f'Never rephrase a refused delete to get past the guard.')
    return (f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. Nothing in this command ran. '
            f'Deletes are allowed inside: {ALLOW_LIST}. Do not delete it; work inside your own scratch or worktree, '
            f'or {DESK_REVIEW_HINT}. Never rephrase a refused delete to get past the guard.')


def _should_notify_desk(decision):
    """Return True iff a denying decision should emit a `role:desk` denial notice."""
    if decision is None or not decision.deny:
        return False
    refusal = decision.record.get('refusal')
    if isinstance(refusal, dict) and refusal.get('code') == 'managed':
        return False
    return True


def _store_error_message(refusal, error):
    return (f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. Nothing in this command ran. '
            f'The backup.decisions approval store failed ({type(error).__name__}: {error}), so this delete is '
            f'refused fail-closed rather than allowed or fallen through. Ask Desk via `{DESK_HINT}` to inspect '
            f'the decision store. Never rephrase a refused delete to get past the guard.')


# @beacon[
#   id=opc@delete_guard.check,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=Single entry point and sole Desk-notice gate for all three hooks (Claude host.py, OpenCode oc_delete_guard.cmd_bridge, and Neon antigravity.py Runtime._handle_hook): runs PREFILTER, reads live N-3 Room.delete_guard_mode() (enforcing fail-closed on not known), resolves optional I-15 Room.session_chain lineage, runs judge() over static config/delete-guard.json (refusing unresolved, danger, managed_home_rel, config, and parser errors directly), skips backup.decisions on initial code='managed' refusals (and refuses mixed default-first+managed commands before witness/stamp/consumption), directs managed refusals to oc.sh history purge --key K [--apply] without backup decide or Desk review, consults backup.decisions on code='default' with zero swallow, and invokes notice_sender strictly through _should_notify_desk (suppressing role:desk notices only on code='managed').,
# ]
def check(
    command,
    cwd,
    *,
    session=None,
    session_id=None,
    backend='claude',
    context=None,
    env=None,
    chain=None,
    config_path=None,
    decisions_dir=None,
    session_chain_reader=None,
    store=None,
    mode_reader=None,
    call_id=None,
    notice_sender=None,
):
    """None when the call may run unremarked (no delete token, mode off, or nothing refused); else a Decision.

    Accepts both the OpenCode bridge call form (`command: str, session=..., backend=...`) and the Claude host
    call form (`tool_input: dict, cwd, session_id=...`). Live mode comes solely from N-3 `Room.delete_guard_mode()`;
    an absent or unreadable row is `not known` and enforces fail-closed saying why. In `shadow` mode refusals are
    logged visibly without denying; in `enforce` mode any refusal, unreadable path policy, unknown I-15 coverage,
    or broken `backup.decisions` store returns an explicit fail-closed `Decision(deny=True, ...)`.
    """
    text = _extract_command(command)
    if not isinstance(text, str) or not PREFILTER.search(text):
        return None
    effective_session = session if session is not None else session_id

    opened_store = None
    store_open_error = None
    active_store = store
    if active_store is None and (mode_reader is None or (chain is not None and session_chain_reader is None)):
        from engine.store import Store, StoreError

        try:
            opened_store = Store.reader()
            active_store = opened_store
        except (OSError, sqlite3.Error, StoreError, ValueError, RuntimeError) as error:
            store_open_error = f'{type(error).__name__}: {error}'

    try:
        if mode_reader is not None:
            mode, mode_not_known_reason = read_mode(mode_reader=mode_reader)
        elif store_open_error is not None:
            mode, mode_not_known_reason = 'enforce', f'not known ({store_open_error})'
        else:
            mode, mode_not_known_reason = read_mode(store=active_store)

        if mode == 'off':
            return None

        mode_fields = _mode_record_fields(mode, mode_not_known_reason, call_id=call_id)
        if mode_not_known_reason:
            logger.warning('delete_guard [enforce]: mode is %s; enforcing fail-closed', mode_not_known_reason)

        effective_chain_reader = session_chain_reader
        if effective_chain_reader is None and chain is not None:
            if store_open_error is not None:
                err_text = store_open_error
                effective_chain_reader = lambda _c, err=err_text: {
                    'ok': False, 'code': 'unknown_coverage', 'message': err,
                }
            elif active_store is not None:
                from engine.room import Room

                room_for_chain = Room.over(active_store)
                effective_chain_reader = room_for_chain.session_chain

        lineage = _resolve_lineage(chain, context, session_chain_reader=effective_chain_reader)
        decision = None
        if not lineage['ok']:
            code = lineage['code']
            err_msg = lineage['message']
            logger.error('delete_guard [%s]: lineage %s: %s', mode, code, err_msg)
            message = (f'Refused by the delete guard: cannot verify session lineage ({code}: {err_msg}). '
                       f'Nothing in this command ran. Ask Desk via `{DESK_HINT}`.')
            decision = _answer(
                mode, message,
                {**mode_fields, 'backend': backend, 'session': effective_session, 'cwd': cwd,
                 'outcome': 'refused_unknown_coverage', 'code': code, 'error': err_msg, 'lineage': lineage},
                shadow_outcome='would_refuse_unknown_coverage',
                mode_not_known_reason=mode_not_known_reason,
            )
        else:
            refusal = None
            try:
                refusal = judge(text, cwd, env, config_path=config_path)
            except (OSError, ValueError) as error:
                logger.error('delete_guard [%s]: unreadable path declarations: %s: %s', mode, type(error).__name__, error)
                message = (f'Refused by the delete guard: cannot read path rules from config/delete-guard.json '
                           f'({type(error).__name__}: {error}). Nothing in this command ran.')
                decision = _answer(
                    mode, message,
                    {**mode_fields, 'backend': backend, 'session': effective_session, 'cwd': cwd,
                     'outcome': 'guard_config_error', 'error': f'{type(error).__name__}: {error}',
                     'lineage': lineage},
                    shadow_outcome='would_refuse_config_error',
                    mode_not_known_reason=mode_not_known_reason,
                )
            except (ArithmeticError, LookupError, TypeError, AttributeError, RuntimeError, RecursionError) as error:
                logger.warning('delete_guard [%s]: parser failed (%s: %s)', mode, type(error).__name__, error)
                refusal = Refusal('‹unread›', '‹the whole command›', None,
                                  f'the guard could not read this command ({type(error).__name__})', kind='guard_error',
                                  code='guard_error')

            if decision is None and refusal is None:
                return None

            if decision is None and refusal.code == 'default':
                # Step 4: only a default refusal consults Unit 8's backup.decisions store (lazy import, zero swallow).
                try:
                    admitted, refusal = _admit_by_decision(
                        text, cwd, env, refusal, session=effective_session, backend=backend, mode=mode,
                        config_path=config_path, decisions_dir=decisions_dir, lineage=lineage,
                        mode_not_known_reason=mode_not_known_reason, mode_fields=mode_fields,
                    )
                except (BackupDecisionStoreError, OSError, ValueError, ImportError, RuntimeError, KeyError, TypeError) as error:
                    logger.error('delete_guard [%s]: backup.decisions store error: %s: %s', mode, type(error).__name__, error)
                    message = _store_error_message(refusal, error)
                    decision = _answer(
                        mode, message,
                        {**mode_fields, 'backend': backend, 'session': effective_session, 'cwd': cwd,
                         'outcome': 'guard_decision_error',
                         'error': f'{type(error).__name__}: {error}',
                         'refusal': refusal.record(), 'lineage': lineage},
                        shadow_outcome='would_refuse_decision_error',
                        mode_not_known_reason=mode_not_known_reason,
                    )
                else:
                    if admitted is not None:
                        decision = admitted

            if decision is None:
                message = _refusal_message(refusal)
                logger.warning('delete_guard [%s]: %s: %s', mode, refusal.code, refusal.piece)
                decision = _answer(
                    mode, message,
                    {**mode_fields, 'backend': backend, 'session': effective_session, 'cwd': cwd,
                     'outcome': 'refused', 'refusal': refusal.record(), 'lineage': lineage},
                    mode_not_known_reason=mode_not_known_reason,
                )

        if notice_sender is not None and _should_notify_desk(decision):
            decision.record['notice'] = notice_sender(
                session=effective_session,
                call_id=call_id,
                command=text,
                cwd=cwd,
                decision=decision,
            )
        return decision
    finally:
        if opened_store is not None:
            opened_store.close()


def _admit_by_decision(
    command,
    cwd,
    env,
    refusal,
    *,
    session,
    backend,
    mode,
    config_path=None,
    decisions_dir=None,
    lineage=None,
    mode_not_known_reason=None,
    mode_fields=None,
):
    """Step 4's admission seam: (Decision | None, refusal).

    Only a `code == 'default'` refusal reaches here. Imports Unit 8's `backup.decisions` lazily and never
    swallows store errors or corrupt decision files: any broken store propagates to `check()`, which returns
    an explicit fail-closed `DENY` naming the store error.
    """
    from backup import decisions

    extra_mode = mode_fields if mode_fields is not None else {'mode': mode}
    active = decisions.load_active(decisions_dir)
    corrupt = tuple(getattr(active, 'corrupt_files', ()) or ())
    if corrupt:
        raise BackupDecisionStoreError(f"corrupt active decision file(s): {', '.join(corrupt)}")
    if not active.delete_paths:
        return None, refusal
    refusal2, matched = _judge_with_matches(command, cwd, env, approved=active.delete_paths, config_path=config_path)
    if refusal2 is not None:  # mixed approved + unapproved/danger/managed: consume nothing, refuse the real target
        return None, refusal2
    if not matched:
        return None, refusal
    meta = {'session': session, 'backend': backend, 'command': mask(command)[:400],
            'home': (env.home if env is not None else None)}
    result = decisions.verify_and_admit_for_guard(matched, meta, decisions_dir, dry_run=(mode != 'enforce'))
    if result.ok:
        logger.info('delete_guard [%s]: %s decisions=%s', mode, result.outcome, list(result.decision_ids))
        return Decision(False, None, {**extra_mode, 'outcome': result.outcome,
                                      'decisions': list(result.decision_ids),
                                      'receipts': list(result.receipt_ids),
                                      'lineage': lineage}), refusal
    if result.outcome in ('refused_decision_mismatch', 'executing_in_vault', 'default'):
        message = decision_mismatch_message(refusal, result)
        logger.warning('delete_guard [%s]: refused_decision_mismatch (%s) decisions=%s',
                       mode, result.outcome, list(result.decision_ids))
        return _answer(mode, message,
                       {**extra_mode, 'backend': backend, 'session': session, 'cwd': cwd,
                        'outcome': 'refused_decision_mismatch',
                        'decisions': list(result.decision_ids),
                        'refusal': refusal.record(), 'lineage': lineage},
                       shadow_outcome='would_refuse_decision_mismatch',
                       mode_not_known_reason=mode_not_known_reason), refusal
    return None, refusal


def holder_words(result):
    """The live holder evidence a mismatch message adds when its reason does not already name it."""
    evidence = result.holder_evidence
    if evidence is None:
        return ''
    reason = result.reason or ''
    bits = []
    pids = [int(pid) for pid in (getattr(evidence, 'open_fd_pids', ()) or ())]
    if pids and not any(str(pid) in reason for pid in pids):
        bits.append('open file descriptors held by PID(s) ' + ', '.join(str(pid) for pid in pids))
    locks = []
    for lock in getattr(evidence, 'lock_symlinks', ()) or ():
        if not isinstance(lock, dict) or not lock.get('pid_alive'):
            continue
        name = str(lock.get('name') or 'SingletonLock')
        pid = lock.get('pid')
        if pid is not None and str(pid) in reason:
            continue
        locks.append(f'{name} held by live PID {pid}' if pid is not None else f'{name} present')
    if locks:
        bits.append('; '.join(locks))
    if getattr(evidence, 'active_in_use', False) and not bits and 'held in use' not in reason:
        bits.append('a live holder is still using it')
    return '; '.join(bits)


def decision_mismatch_message(refusal, result):
    """The refusal for a decision whose witness/holder/lifecycle no longer admits the target."""
    extra = holder_words(result)
    reason = result.reason or 'the recorded decision no longer matches the target on disk'
    detail = f' ({extra})' if extra else ''
    return (f'Refused by the delete guard: `{refusal.piece}`: {refusal.reason}. An approved delete decision covers '
            f'this path, but its witness no longer admits it: {reason}{detail}. Nothing in this command ran. Run '
            f'`oc.sh backup unaccounted` to surface the path, then a fresh `oc.sh backup decide --action delete '
            f'--by-role ROLE --by-ref REF --reason-file F --apply <canonical_path>` decides it from the current '
            f'bytes using the actual role, reference and reason (or ask Desk via `{DESK_HINT}`). '
            f'Never rephrase a refused delete to get past the guard.')
