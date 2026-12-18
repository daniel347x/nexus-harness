"""The delete guard's shell reader (docs/delete-guard.md): a small bash parser that NEVER executes anything.

Ported from the guard dry run's `shparse.py` ([ap:QA7IXI]) with its rules unchanged and its variant (P1v)
rules always on: the guard knows the shell's environment, so a variable neither set in the command nor
part of the harness environment is empty, and a Python name bound once to a literal path resolves.

It tokenizes a command string, walks its simple commands in order with real shell semantics for the
few things that matter to a delete target (standalone vs prefix assignments, export, cd, for-loop
word lists, mktemp, trap, bash -c / eval, heredocs fed to interpreters), and reports every
recursive-delete form it finds with its expanded targets (`analyze(...).findings`).
"""
import posixpath
import re

H = '/home/daniel347x'  # the default home; analyze(home=...) sets the one a check runs with
G_STAR, G_Q, G_BR = '\ue000', '\ue001', '\ue002'  # glob sentinels: unquoted *, ? and [
GLOBS = (G_STAR, G_Q, G_BR)
MK = '\ue010'  # marks a mktemp-created component


class Unk:
    __slots__ = ('why',)

    def __init__(self, why):
        self.why = why

    def __repr__(self):
        return f'Unk({self.why})'


class Alt:
    """One possible expansion of a word: text (with glob sentinels) and the mktemp root it came from."""
    __slots__ = ('text', 'mk')

    def __init__(self, text, mk=None):
        self.text, self.mk = text, mk


def cat(alts_a, alts_b):
    if isinstance(alts_a, Unk):
        return alts_a
    if isinstance(alts_b, Unk):
        return alts_b
    out = []
    for a in alts_a:
        for b in alts_b:
            out.append(Alt(a.text + b.text, a.mk or b.mk))
            if len(out) > 64:
                return Unk('too many alternatives')
    return out


# ---------------------------------------------------------------- tokenizer

class Word:
    __slots__ = ('parts',)

    def __init__(self):
        self.parts = []  # ('lit', text, quoted) | ('var', name, op, arg, quoted) | ('cmd', inner, quoted) | ('arith',) | ('glob', ch)

    def lit(self):
        """The literal text if the word has no expansions (quotes removed), else None."""
        s = []
        for p in self.parts:
            if p[0] == 'lit':
                s.append(p[1])
            elif p[0] == 'glob':
                s.append(p[1])
            else:
                return None
        return ''.join(s)

    def raw(self):
        s = []
        for p in self.parts:
            if p[0] == 'lit':
                s.append(p[1])
            elif p[0] == 'glob':
                s.append(p[1])
            elif p[0] == 'var':
                s.append('${' + p[1] + (p[2] or '') + (p[3] or '') + '}')
            elif p[0] == 'cmd':
                s.append('$(' + p[1] + ')')
            else:
                s.append('$((…))')
        return ''.join(s)

    def has_dynamic(self):
        return any(p[0] in ('var', 'cmd', 'arith') for p in self.parts)

    def has_glob(self):
        return any(p[0] == 'glob' for p in self.parts)


class Redir:
    __slots__ = ('op', 'target', 'body', 'quoted', 'delim')

    def __init__(self, op):
        self.op, self.target, self.body, self.quoted, self.delim = op, None, None, False, None


def _match_paren(t, i):
    """t[i] is just after '$(' ; return index of the matching ')'."""
    depth = 1
    n = len(t)
    while i < n:
        c = t[i]
        if c == '\\':
            i += 2
            continue
        if c == "'":
            j = t.find("'", i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == '"':
            i = _skip_dq(t, i + 1)
            continue
        if c == '`':
            j = t.find('`', i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == '(':
            depth += 1
        elif c == ')':
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _skip_dq(t, i):
    n = len(t)
    while i < n:
        c = t[i]
        if c == '\\':
            i += 2
            continue
        if c == '"':
            return i + 1
        if c == '$' and i + 1 < n and t[i + 1] == '(':
            i = _match_paren(t, i + 2) + 1
            continue
        if c == '`':
            j = t.find('`', i + 1)
            i = n if j < 0 else j + 1
            continue
        i += 1
    return n


def _match_brace(t, i):
    depth = 1
    n = len(t)
    while i < n:
        c = t[i]
        if c == '\\':
            i += 2
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return i
        elif c == "'" :
            pass
        i += 1
    return n


VARNAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def _dollar(t, i, quoted):
    """t[i] == '$'. Returns (part or None, new_i)."""
    n = len(t)
    if i + 1 >= n:
        return ('lit', '$', quoted), i + 1
    c = t[i + 1]
    if c == '(':
        if i + 2 < n and t[i + 2] == '(':
            j = _match_paren(t, i + 3)
            # arithmetic: consume the second ')'
            k = j + 1
            if k < n and t[k] == ')':
                k += 1
            return ('arith',), k
        j = _match_paren(t, i + 2)
        return ('cmd', t[i + 2:j], quoted), j + 1
    if c == '{':
        j = _match_brace(t, i + 2)
        body = t[i + 2:j]
        if body.startswith('#') and len(body) > 1:
            return ('arith',), j + 1
        m = VARNAME.match(body) or re.match(r'[0-9@*#?$!-]', body)
        if not m:
            return ('var', body, None, None, quoted), j + 1
        name = m.group(0)
        rest = body[m.end():]
        op = arg = None
        if rest:
            mo = re.match(r'(:-|:=|:\?|:\+|-|=|\?|\+|%%|%|##|#|//|/|\^\^|\^|,,|,|:)', rest)
            if mo:
                op, arg = mo.group(1), rest[mo.end():]
            else:
                op, arg = '?', rest
        return ('var', name, op, arg, quoted), j + 1
    if c == "'" and not quoted:  # $'...'
        j = i + 2
        s = []
        while j < n and t[j] != "'":
            if t[j] == '\\' and j + 1 < n:
                s.append({'n': '\n', 't': '\t'}.get(t[j + 1], t[j + 1]))
                j += 2
                continue
            s.append(t[j])
            j += 1
        return ('lit', ''.join(s), True), j + 1
    m = VARNAME.match(t, i + 1)
    if m:
        return ('var', m.group(0), None, None, quoted), m.end()
    if c in '0123456789@*#?$!-':
        return ('var', c, None, None, quoted), i + 2
    return ('lit', '$', quoted), i + 1


def tokenize(t):
    """Returns a list of tokens: Word, operator strings, or Redir objects."""
    toks = []
    word = None
    pending_heredocs = []
    i, n = 0, len(t)

    def start():
        nonlocal word
        if word is None:
            word = Word()
        return word

    def addlit(s, quoted):
        w = start()
        if w.parts and w.parts[-1][0] == 'lit' and w.parts[-1][2] == quoted:
            w.parts[-1] = ('lit', w.parts[-1][1] + s, quoted)
        else:
            w.parts.append(('lit', s, quoted))

    def finish():
        nonlocal word
        if word is not None:
            toks.append(word)
            word = None

    def read_heredocs(i):
        # i points just after a newline; consume bodies for pending heredocs
        for r in pending_heredocs:
            lines = []
            while i < n:
                j = t.find('\n', i)
                line = t[i:] if j < 0 else t[i:j]
                i = n if j < 0 else j + 1
                chk = line.lstrip('\t') if r.op == '<<-' else line
                if chk == r.delim or chk.strip() == r.delim:
                    break
                lines.append(line)
            r.body = '\n'.join(lines)
        pending_heredocs.clear()
        return i

    while i < n:
        c = t[i]
        if c == '\\':
            if i + 1 < n:
                if t[i + 1] != '\n':
                    addlit(t[i + 1], True)
                i += 2
            else:
                i += 1
            continue
        if c == "'":
            j = t.find("'", i + 1)
            if j < 0:
                j = n
            addlit(t[i + 1:j], True)
            i = j + 1
            continue
        if c == '"':
            i += 1
            start()
            buf = []
            while i < n and t[i] != '"':
                d = t[i]
                if d == '\\' and i + 1 < n:
                    if t[i + 1] in '$`"\\\n':
                        if t[i + 1] != '\n':
                            buf.append(t[i + 1])
                    else:
                        buf.append('\\' + t[i + 1])
                    i += 2
                    continue
                if d == '$':
                    if buf:
                        addlit(''.join(buf), True)
                        buf = []
                    part, i = _dollar(t, i, True)
                    if part[0] == 'lit':
                        addlit(part[1], True)
                    else:
                        word.parts.append(part)
                    continue
                if d == '`':
                    if buf:
                        addlit(''.join(buf), True)
                        buf = []
                    j = t.find('`', i + 1)
                    if j < 0:
                        j = n
                    word.parts.append(('cmd', t[i + 1:j], True))
                    i = j + 1
                    continue
                buf.append(d)
                i += 1
            if buf:
                addlit(''.join(buf), True)
            if not word.parts:
                addlit('', True)
            i += 1
            continue
        if c == '$':
            part, i = _dollar(t, i, False)
            if part[0] == 'lit':
                addlit(part[1], part[2])
            else:
                start().parts.append(part)
            continue
        if c == '`':
            j = t.find('`', i + 1)
            if j < 0:
                j = n
            start().parts.append(('cmd', t[i + 1:j], False))
            i = j + 1
            continue
        if c in ' \t\r':
            finish()
            i += 1
            continue
        if c == '#' and word is None:
            j = t.find('\n', i)
            i = n if j < 0 else j
            continue
        if c == '\n':
            finish()
            toks.append('\n')
            i += 1
            if pending_heredocs:
                i = read_heredocs(i)
            continue
        if c in '<>' and i + 1 < n and t[i + 1] == '(':  # process substitution
            j = _match_paren(t, i + 2)
            start().parts.append(('cmd', t[i + 2:j], False))
            i = j + 1
            continue
        if c in '<>':
            # fd prefix like 2> or 2>&1
            if word is not None and word.lit() is not None and word.lit().isdigit() and all(p[0] == 'lit' and not p[2] for p in word.parts):
                word = None
            else:
                finish()
            for op in ('<<<', '<<-', '<<', '>>', '>&', '<&', '<>', '>|', '>', '<'):
                if t.startswith(op, i):
                    break
            i += len(op)
            r = Redir(op)
            toks.append(r)
            if op in ('<<', '<<-'):
                # delimiter word
                while i < n and t[i] in ' \t':
                    i += 1
                m = re.match(r"""(['"]?)([^\s;&|<>()'"]+)\1""", t[i:])
                if m:
                    r.delim = m.group(2)
                    r.quoted = bool(m.group(1)) or '\\' in m.group(0)
                    r.delim = r.delim.replace('\\', '')
                    i += m.end()
                    pending_heredocs.append(r)
            continue
        if c == '&' and i + 1 < n and t[i + 1] == '>':
            finish()
            j = i + 2
            if j < n and t[j] == '>':
                j += 1
            toks.append(Redir('&>'))
            i = j
            continue
        if c in ';&|()':
            finish()
            two = t[i:i + 2]
            if two in ('&&', '||', ';;', '|&'):
                toks.append(two)
                i += 2
            else:
                toks.append(c)
                i += 1
            continue
        if c in '*?[' :
            if c == '[':
                j = t.find(']', i + 1)
                if j > i + 1 and '/' not in t[i:j] and ' ' not in t[i:j]:
                    start().parts.append(('glob', G_BR + t[i + 1:j] + ']'))
                    i = j + 1
                    continue
                addlit('[', False)
                i += 1
                continue
            start().parts.append(('glob', G_STAR if c == '*' else G_Q))
            i += 1
            continue
        if c == '{' and word is None:
            # brace expansion {a,b} inside a word is handled at expansion; a lone { is a keyword
            if i + 1 < n and t[i + 1] in ' \t\n':
                toks.append(Word())
                toks[-1].parts.append(('lit', '{', False))
                i += 1
                continue
        addlit(c, False)
        i += 1
    finish()
    if pending_heredocs:
        for r in pending_heredocs:
            r.body = r.body or ''
    return toks


# ---------------------------------------------------------------- commands

SEPS = {';', '\n', '&', '&&', '||', '|', '|&', '(', ')', ';;'}


class Cmd:
    __slots__ = ('words', 'redirs', 'sep', 'prev', 'depth', 'pipe')

    def __init__(self):
        self.words, self.redirs, self.sep, self.prev, self.depth, self.pipe = [], [], None, None, 0, 0


def commands(toks):
    out = []
    cur = Cmd()
    depth = 0
    pipe = 0
    prev = ';'
    pending_target = None
    for tok in toks:
        if isinstance(tok, Redir):
            cur.redirs.append(tok)
            if tok.op not in ('<<', '<<-'):
                pending_target = tok
            continue
        if isinstance(tok, Word):
            if pending_target is not None:
                pending_target.target = tok
                pending_target = None
                continue
            cur.words.append(tok)
            continue
        # operator
        pending_target = None
        if tok == '(' and cur.words and not cur.redirs:
            # function definition name() or array assignment X=( ... ) - mark and continue
            lw = cur.words[-1].lit()
            if lw is not None and lw.endswith('='):
                cur.words[-1].parts.append(('lit', '(', True))
                continue
        cur.sep, cur.prev, cur.depth, cur.pipe = tok, prev, depth, pipe
        if cur.words or cur.redirs:
            out.append(cur)
        if tok in ('|', '|&'):
            pass
        else:
            pipe += 1
        if tok == '(':
            depth += 1
        elif tok == ')':
            depth = max(0, depth - 1)
        prev = tok
        cur = Cmd()
    if cur.words or cur.redirs:
        cur.sep, cur.prev, cur.depth, cur.pipe = None, prev, depth, pipe
        out.append(cur)
    return out


# ---------------------------------------------------------------- expansion

ENV_MODEL = {'SHELL': '/bin/bash', 'LANG': 'C.UTF-8', 'TERM': 'xterm'}  # USER and LOGNAME: the home's owner
ENV_HARNESS_RX = re.compile(r'^(OPENCODE|CLAUDE|XDG_|TMPDIR$|TMP$|TEMP$|OC_|WSL|NODE|PYTHON|VIRTUAL_ENV|CONDA|GIT_|SSH_|DISPLAY|OLDPWD|PATH$|HOSTNAME$)')
SAFE_SPECIAL = {'$', '!', '?', '#', 'RANDOM', 'BASHPID', 'PPID', 'EPOCHSECONDS', 'EPOCHREALTIME', 'SECONDS', 'LINENO', 'UID', 'EUID'}
OPAQUE = 'N\ue020'  # an opaque non-empty component fragment without '/'


class Shell:
    def __init__(self, cwd, env=None, exported=None, home=H):
        self.home = home
        self.user = posixpath.basename(home.rstrip('/')) or 'root'
        self.env = dict(env) if env else {'HOME': [Alt(home)], 'USER': [Alt(self.user)], 'LOGNAME': [Alt(self.user)]}
        self.exported = set(exported) if exported is not None else {'HOME', 'USER', 'LOGNAME'}
        self.cwd = cwd if cwd is not None else Unk('cwd unknown')
        self.cwdstack = []
        self.loops = []  # list of (name, alts)
        self.findings = []
        self.traps = []
        self.notes = set()
        self.depth = 0

    # variables -------------------------------------------------------
    def lookup(self, name):
        for nm, alts in reversed(self.loops):
            if nm == name:
                return alts
        if name == 'PWD':
            return self.cwd if isinstance(self.cwd, Unk) else [Alt(self.cwd)]
        if name in SAFE_SPECIAL:
            return [Alt(OPAQUE)]
        if name in self.env:
            return self.env[name]
        # the guard knows the shell's parent environment; anything else is unset (empty), as in a fresh shell
        if name in ('USER', 'LOGNAME'):
            return [Alt(self.user)]
        if name in ENV_MODEL:
            return [Alt(ENV_MODEL[name])]
        if ENV_HARNESS_RX.match(name) or name.isdigit() or name in ('@', '*', '0', '-'):
            return Unk('var $' + name + ' from the harness environment or arguments')
        return [Alt('')]

    def expand_part(self, p, for_path=True):
        kind = p[0]
        if kind == 'lit':
            return [Alt(p[1])]
        if kind == 'glob':
            return [Alt(p[1])]
        if kind == 'arith':
            return [Alt(OPAQUE)]
        if kind == 'var':
            name, op, arg = p[1], p[2], p[3]
            v = self.lookup(name)
            if op is None:
                return v
            if op in (':?', '?'):
                return v
            if op in (':-', '-', ':=', '='):
                if isinstance(v, Unk):
                    return Unk(v.why + ' (with default)')
                if all(a.text == '' for a in v):
                    return self.expand_text(arg or '')
                return v
            if op in ('%', '%%', '#', '##') and not isinstance(v, Unk):
                pat = self.expand_text(arg or '')
                if isinstance(pat, Unk) or len(pat) != 1:
                    return Unk('pattern op on $' + name)
                out = []
                for a in v:
                    out.append(Alt(_strip_pattern(a.text, pat[0].text, op), a.mk))
                return out
            return Unk('${' + name + op + '…} not resolved')
        if kind == 'cmd':
            return self.cmdsub(p[1])
        return Unk('unknown part')

    def expand_word(self, w):
        alts = [Alt('')]
        first = True
        for p in w.parts:
            if first and p[0] == 'lit' and not p[2] and p[1].startswith('~'):
                m = re.match(r'~([A-Za-z0-9_.-]*)', p[1])
                user = m.group(1)
                rest = p[1][m.end():]
                if rest == '' or rest.startswith('/'):
                    if user == '':
                        h = self.lookup('HOME')
                    elif user == self.user:
                        h = [Alt(self.home)]
                    else:
                        h = Unk('~' + user)
                    alts = cat(alts, h)
                    alts = cat(alts, [Alt(rest)])
                    first = False
                    continue
            first = False
            alts = cat(alts, self.expand_part(p))
            if isinstance(alts, Unk):
                return alts
        # brace expansion a{b,c} on literal text
        if not isinstance(alts, Unk):
            out = []
            for a in alts:
                out.extend(Alt(x, a.mk) for x in _braces(a.text))
            alts = out if len(out) <= 64 else Unk('too many brace alternatives')
        return alts

    def expand_text(self, s):
        toks = tokenize(s)
        ws = [t for t in toks if isinstance(t, Word)]
        if not ws:
            return [Alt('')]
        return self.expand_word(ws[0])

    def cmdsub(self, inner):
        s = inner.strip()
        toks = tokenize(s)
        cmds = commands(toks)
        if not cmds:
            return [Alt('')]
        # cd X && pwd   |  cd X; pwd
        sub = Shell(self.cwd, self.env, self.exported, self.home)
        sub.loops = list(self.loops)
        words_last = None
        for c in cmds:
            ws = c.words
            if not ws:
                continue
            name = ws[0].lit()
            if name == 'cd' and len(ws) >= 2:
                sub.do_cd(ws[1])
                continue
            words_last = ws
        if not words_last:
            return [Alt('')]
        ws = strip_wrappers(words_last)[0]
        if not ws:
            return Unk('$(…) empty')
        name = (ws[0].lit() or '').split('/')[-1]
        args = ws[1:]
        if name == 'mktemp':
            return sub.mktemp(args)
        if name == 'pwd':
            return sub.cwd if isinstance(sub.cwd, Unk) else [Alt(sub.cwd)]
        if name in ('dirname', 'basename', 'realpath', 'readlink') :
            pos = [a for a in args if not (a.lit() or '').startswith('-')]
            if not pos:
                return Unk('$(' + name + ') without operand')
            v = sub.expand_word(pos[0])
            if isinstance(v, Unk):
                return Unk('$(' + name + ' ' + v.why + ')')
            out = []
            for a in v:
                x = a.text
                if name == 'dirname':
                    out.append(Alt(posixpath.dirname(x.rstrip('/')) or '.', a.mk))
                elif name == 'basename':
                    out.append(Alt(posixpath.basename(x.rstrip('/')), a.mk))
                else:
                    if isinstance(sub.cwd, Unk) and not x.startswith('/'):
                        return Unk('relative realpath with unknown cwd')
                    out.append(Alt(norm(x if x.startswith('/') else sub.cwd + '/' + x), a.mk))
            return out
        if name in ('seq', 'wc', 'expr') or (name == 'git' and args and args[0].lit() == 'rev-parse' and not any(
                (a.lit() or '').startswith(('--show-toplevel', '--git-dir', '--absolute-git-dir', '--git-common-dir', '--show-prefix', '--show-cdup', '--git-path')) for a in args)):
            return [Alt(OPAQUE)]
        if name in ('date', 'id', 'whoami', 'hostname', 'uuidgen', 'nproc', 'uname'):
            fmt = ' '.join((a.lit() or '') for a in args)
            if name == 'date' and '/' in fmt:
                return Unk('$(date) with a slash format')
            if name == 'whoami':
                return [Alt(self.user)]
            return [Alt(OPAQUE)]
        if name == 'echo' or name == 'printf':
            if name == 'printf' and args and '%' in (args[0].lit() or '%'):
                if len(args) == 2 and (args[0].lit() or '') in ('%s', '%s\\n', '%s\n'):
                    return sub.expand_word(args[1])
                return Unk('$(printf …)')
            out = [Alt('')]
            for k, a in enumerate(args):
                if k == 0 and (a.lit() or '').startswith('-'):
                    continue
                out = cat(out, sub.expand_word(a))
                if k < len(args) - 1:
                    out = cat(out, [Alt(' ')])
            return out
        return Unk('$(' + (name or '?') + ' …)')

    def mktemp(self, args):
        """Resolve a mktemp call's directory and template via `expand_word`, preserving quote semantics."""
        directory = None
        template = None
        k = 0
        while k < len(args):
            a = args[k]
            ex = self.expand_word(a)
            if isinstance(ex, Unk):
                return Unk('mktemp template ' + ex.why)
            v = ex[0].text
            if v in ('-p', '--tmpdir') and k + 1 < len(args):
                ex = self.expand_word(args[k + 1])
                if isinstance(ex, Unk):
                    return Unk('mktemp -p ' + ex.why)
                directory = ex[0].text
                k += 2
                continue
            if v.startswith('--tmpdir='):
                directory = v.split('=', 1)[1]
            elif v.startswith('-'):
                if 'p' in v[1:] and not v.startswith('--') and k + 1 < len(args):
                    ex = self.expand_word(args[k + 1])
                    if isinstance(ex, Unk):
                        return Unk('mktemp -p ' + ex.why)
                    directory = ex[0].text
                    k += 2
                    continue
            else:
                template = v
            k += 1
        if template and '/' in template:
            base = posixpath.dirname(template)
            if directory and not template.startswith('/'):
                base = directory + '/' + base
        else:
            base = directory or '/tmp'
        if not base.startswith('/'):
            if isinstance(self.cwd, Unk):
                return Unk('relative mktemp with unknown cwd')
            base = self.cwd + '/' + base
        p = norm(base) + '/' + MK + 'mktemp'
        return [Alt(p, p)]

    # state changes -----------------------------------------------------
    def do_cd(self, w):
        if w is None:
            h = self.lookup('HOME')
            self.cwd = h[0].text if not isinstance(h, Unk) and len(h) == 1 else Unk('cd to unknown HOME')
            return
        lv = w.lit()
        if lv == '-':
            self.cwd = Unk('cd -')
            return
        v = self.expand_word(w)
        if isinstance(v, Unk) or len(v) != 1 or any(g in v[0].text for g in GLOBS):
            self.cwd = Unk('cd to unresolved ' + (v.why if isinstance(v, Unk) else 'glob'))
            return
        x = v[0].text
        if x.startswith('/'):
            self.cwd = norm(win(x))
        elif re.match(r'^[A-Za-z]:[\\/]', x):
            self.cwd = norm(win(x))
        elif isinstance(self.cwd, Unk):
            pass
        else:
            self.cwd = norm(self.cwd + '/' + x)

    def assign(self, name, w, export=False):
        if w is None:
            v = [Alt('')]
        else:
            v = self.expand_word(w)
            if not isinstance(v, Unk):
                # assignments don't glob-expand: glob sentinels become literal, except via later unquoted use
                pass
        self.env[name] = v
        if export:
            self.exported.add(name)


def _strip_pattern(text, pat, op):
    import fnmatch
    pat_plain = pat.replace(G_STAR, '*').replace(G_Q, '?')
    if op in ('%', '%%'):
        rng = range(len(text), -1, -1) if op == '%' else range(0, len(text) + 1)
        for i in rng:
            if fnmatch.fnmatchcase(text[i:], pat_plain):
                return text[:i]
        return text
    rng = range(0, len(text) + 1) if op == '#' else range(len(text), -1, -1)
    for i in rng:
        if fnmatch.fnmatchcase(text[:i], pat_plain):
            return text[i:]
    return text


def _braces(s):
    m = re.search(r'\{([^{}]*,[^{}]*)\}', s)
    if not m:
        return [s]
    out = []
    for opt in m.group(1).split(','):
        out.extend(_braces(s[:m.start()] + opt + s[m.end():]))
        if len(out) > 64:
            break
    return out


def win(x):
    m = re.match(r'^([A-Za-z]):[\\/](.*)$', x)
    if m:
        return '/mnt/' + m.group(1).lower() + '/' + m.group(2).replace('\\', '/')
    return x


def norm(p):
    if not p.startswith('/'):
        return p
    parts = []
    for c in p.split('/'):
        if c in ('', '.'):
            continue
        if c == '..':
            if parts:
                parts.pop()
            continue
        parts.append(c)
    return '/' + '/'.join(parts)


# ---------------------------------------------------------------- walking

KEYWORDS = {'if', 'then', 'else', 'elif', 'fi', 'do', 'done', 'while', 'until', '!', '{', '}', 'time', 'esac', 'in'}
WRAP_SIMPLE = {'sudo', 'command', 'exec', 'nohup', 'builtin', 'noglob', 'stdbuf', 'ionice', 'nice', 'timeout', 'env',
               'setsid', 'unbuffer', 'chronic', 'flock', 'xvfb-run', 'caffeinate'}


def strip_wrappers(ws):
    """Remove leading keywords and wrapper commands. Returns (words, temp_assigns, env_chdir)."""
    temp = []
    chdir = None
    i = 0
    while i < len(ws):
        lv = ws[i].lit()
        if lv is None:
            break
        if lv in KEYWORDS:
            i += 1
            continue
        m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\+?=', lv or '') if ws[i].parts and ws[i].parts[0][0] == 'lit' and not ws[i].parts[0][2] else None
        if m is None and ws[i].parts and ws[i].parts[0][0] == 'lit' and not ws[i].parts[0][2]:
            m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\+?=', ws[i].parts[0][1])
        if m:
            temp.append((m.group(1), _value_word(ws[i], m.end())))
            i += 1
            continue
        break
    # dynamic first word may still be an assignment with expansions: X=$(...)
    while i < len(ws):
        w = ws[i]
        if w.parts and w.parts[0][0] == 'lit' and not w.parts[0][2]:
            m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\+?=', w.parts[0][1])
            if m:
                temp.append((m.group(1), _value_word(w, m.end())))
                i += 1
                continue
        lv = w.lit()
        if lv in KEYWORDS:
            i += 1
            continue
        name = (lv or '').split('/')[-1]
        if name in ('wsl', 'wsl.exe'):
            i += 1
            while i < len(ws):
                o = ws[i].lit() or ''
                if o in ('-d', '--distribution', '-u', '--user', '--cd'):
                    if o == '--cd' and i + 1 < len(ws):
                        chdir = ws[i + 1]
                    i += 2
                    continue
                if o in ('-e', '--exec', '--'):
                    i += 1
                    break
                if o.startswith('-'):
                    i += 1
                    continue
                break
            continue
        if name in WRAP_SIMPLE:
            i += 1
            if name == 'env':
                while i < len(ws):
                    o = ws[i].lit()
                    w2 = ws[i]
                    if o is not None and o in ('-i', '--ignore-environment', '-', '-0'):
                        temp.append(('__ENV_I__', None))
                        i += 1
                        continue
                    if o is not None and o in ('-u', '--unset') and i + 1 < len(ws):
                        i += 2
                        continue
                    if o is not None and o in ('-C', '--chdir') and i + 1 < len(ws):
                        chdir = ws[i + 1]
                        i += 2
                        continue
                    if w2.parts and w2.parts[0][0] == 'lit' and not w2.parts[0][2]:
                        m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)=', w2.parts[0][1])
                        if m:
                            temp.append((m.group(1), _value_word(w2, m.end())))
                            i += 1
                            continue
                    if o is not None and o.startswith('-'):
                        i += 1
                        continue
                    break
            elif name == 'timeout':
                while i < len(ws) and (ws[i].lit() or '').startswith('-'):
                    o = ws[i].lit()
                    i += 2 if o in ('-s', '--signal', '-k', '--kill-after') else 1
                i += 1  # duration
            elif name in ('nice', 'ionice'):
                while i < len(ws) and (ws[i].lit() or '').startswith('-'):
                    o = ws[i].lit()
                    i += 2 if o in ('-n', '-c', '--adjustment', '--class', '--classdata') else 1
            elif name == 'sudo':
                while i < len(ws) and (ws[i].lit() or '').startswith('-'):
                    o = ws[i].lit()
                    i += 2 if o in ('-u', '-g', '-C', '-D', '-h', '-p', '-U', '-r', '-t') else 1
            elif name == 'flock':
                while i < len(ws) and (ws[i].lit() or '').startswith('-'):
                    i += 1
                i += 1
            elif name == 'stdbuf':
                while i < len(ws) and (ws[i].lit() or '').startswith('-'):
                    i += 1
            continue
        break
    return ws[i:], temp, chdir


def _value_word(w, cut):
    nw = Word()
    first = w.parts[0]
    rest = first[1][cut:]
    if rest:
        nw.parts.append(('lit', rest, first[2]))
    nw.parts.extend(w.parts[1:])
    if not nw.parts:
        nw.parts.append(('lit', '', True))
    return nw


RDEL = re.compile(r'(?<![\w./-])rm\s+(?:-\S+\s+)*-[a-zA-Z]*[rR]|--recursive|rmtree|rimraf|-delete\b|git\s+clean|worktree\s+remove|xargs[^|;&]*\brm\b')
DELETE_HINT = re.compile(r'\brm\b|rmdir|-delete|rmtree|rimraf|\bclean\b|worktree|rsync|Remove-Item|\brd\b|rmSync|fs\.rm|removedirs|trap|\beval\b|\bsh\b|\bbash\b|python|node', re.I)
PY_RMTREE = re.compile(r'(?:shutil\.)?rmtree\(\s*')


# @beacon[
#   id=opc-delete-guard@analyze,
#   slice_labels=opc-delete-guard,
#   kind=ast,
#   comment=The guard's shell reader: tokenizes one command's text and walks it with real shell semantics (prefix against standalone assignments, cd, mktemp via expand_word preserving quoted literals, for lists, bash -c, eval, trap, and heredocs fed to a shell or Python) and returns a Shell whose findings list every recursive delete form with its expanded targets and folder. Reads text only and never runs anything; a recursion budget bounds nested commands.,
# ]
def analyze(cmd_text, cwd, shell=None, origin='top', budget=None, home=H):
    """Walk the command; returns the Shell with .findings: list of dicts."""
    sh = shell or Shell(cwd, home=home)
    budget = budget if budget is not None else [0]
    budget[0] += 1
    if budget[0] > 40:
        sh.notes.add('recursion budget')
        return sh
    toks = tokenize(cmd_text)
    cmds = commands(toks)
    pending_loops = []  # stack of loop names pushed, popped at 'done'
    pipeline = []
    for idx, c in enumerate(cmds):
        ws = c.words
        # loop bookkeeping on raw keywords (a loop may follow do/then/else/{ on the same command)
        if ws and ws[0].lit() == 'done':
            if sh.loops:
                sh.loops.pop()
        while ws and ws[0].lit() in ('do', 'then', 'else', 'elif', '{', '!', 'done'):
            ws = ws[1:]
        lead = [w.lit() for w in ws[:2]]
        if lead and lead[0] in ('for', 'select') and len(ws) >= 2:
            name = ws[1].lit() or '?'
            if len(ws) >= 3 and ws[2].lit() == 'in':
                items = []
                unk = None
                for w in ws[3:]:
                    if w.lit() in ('do', ';'):
                        break
                    v = sh.expand_word(w)
                    if isinstance(v, Unk):
                        unk = v
                        break
                    items.extend(v)
                sh.loops.append((name, unk if unk else (items or [Alt('')])))
            else:
                sh.loops.append((name, Unk('for-loop over $@ or arithmetic')))
            continue
        if c.prev in ('|', '|&'):
            pipeline.append(c)
        else:
            pipeline = [c]
        words, temp, chdir = strip_wrappers(ws)
        # while read X ... -> X unknown in the body
        if words and words[0].lit() in ('read', 'mapfile', 'readarray'):
            for w in words[1:]:
                lv = w.lit() or ''
                if not lv.startswith('-') and VARNAME.fullmatch(lv):
                    sh.env[lv] = Unk('var $' + lv + ' read from input')
            continue
        if not words:
            # standalone assignment(s): real shell variables
            for name, vw in temp:
                if name != '__ENV_I__':
                    sh.assign(name, vw)
            _heredoc_bodies(sh, c, None, budget)
            continue
        name = (words[0].lit() or '')
        base = name.split('/')[-1]
        args = words[1:]
        if base in ('cd', 'pushd'):
            sh.do_cd(args[0] if args else None)
            continue
        if base == 'popd':
            sh.cwd = Unk('popd')
            continue
        if base in ('export', 'declare', 'typeset', 'local', 'readonly'):
            for w in args:
                if w.parts and w.parts[0][0] == 'lit':
                    m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)=', w.parts[0][1])
                    if m:
                        sh.assign(m.group(1), _value_word(w, m.end()), export=(base == 'export' or True))
                        continue
                    lv = w.lit() or ''
                    if VARNAME.fullmatch(lv) and base == 'export':
                        sh.exported.add(lv)
            continue
        if base == 'unset':
            for w in args:
                lv = w.lit() or ''
                if VARNAME.fullmatch(lv):
                    sh.env[lv] = [Alt('')]
            continue
        if base == 'trap' and args:
            code = args[0]
            sh.traps.append(code)
            continue
        # Prefix assignments (`X=… cmd`, `env X=… cmd`) do NOT change the shell, and bash expands the command's
        # own arguments BEFORE they apply: `HOME=/tmp/x rm -rf "$HOME"` deletes the real home. So the arguments
        # expand in the current shell (in the folder `env -C` names), and only a child shell the command
        # starts (`bash -c`, `eval`) sees the assignments.
        cmd_shell = child_shell = sh
        if temp or chdir is not None:
            cmd_shell = Shell(sh.cwd, sh.env, sh.exported, sh.home)
            cmd_shell.loops = sh.loops
            if chdir is not None:
                cmd_shell.do_cd(chdir)
            child_shell = Shell(cmd_shell.cwd, sh.env, sh.exported, sh.home)
            child_shell.loops = sh.loops
            for nm, vw in temp:
                if nm == '__ENV_I__':
                    continue
                child_shell.assign(nm, vw, export=True)
        detect(sh, cmd_shell, words, c, pipeline, budget, temp, child_shell)
        _heredoc_bodies(sh, c, words, budget)
    # traps run at exit in this same shell
    for code in sh.traps:
        v = sh.expand_word(code)
        if isinstance(v, Unk):
            if RDEL.search(code.raw()):
                analyze(code.raw(), None, sh_child(sh, same=True), 'trap', budget)
            continue
        for a in v:
            analyze(a.text, None, sh_child(sh, same=True), 'trap', budget)
    return sh


def sh_child(sh, same=False, exported_only=False):
    if same:
        sh.traps = []
        return sh
    env = {k: v for k, v in sh.env.items() if (k in sh.exported or not exported_only)}
    ch = Shell(sh.cwd, env, sh.exported, sh.home)
    ch.findings = sh.findings
    return ch


INTERP_SH = {'bash', 'sh', 'zsh', 'dash'}
INTERP_PY = {'python', 'python3', 'python3.12', 'python3.11', 'uv', 'py'}


def _heredoc_bodies(sh, c, words, budget):
    """Heredoc fed to an interpreter is code; fed to cat/tee/anything else it is data."""
    if not c.redirs:
        return
    base = (words[0].lit() or '').split('/')[-1] if words else ''
    for r in c.redirs:
        if r.op not in ('<<', '<<-', '<<<') or r.body is None and r.op != '<<<':
            continue
        body = r.body if r.op != '<<<' else ((r.target.raw() if r.target else ''))
        if base in INTERP_SH:
            analyze(body, None, sh_child(sh, exported_only=True), 'heredoc-sh', budget)
        elif base in INTERP_PY or base.startswith('python'):
            python_code(sh, body, 'heredoc-py')
        elif base == 'node':
            node_code(sh, body, 'heredoc-node')
        else:
            if re.search(r'\brm\s+-[a-zA-Z]*[rR]|rmtree|rimraf|-delete\b', body or ''):
                sh.notes.add('heredoc-data-with-delete:' + (base or '?'))


def _py_code_offsets(code):
    """Char offsets of real `rmtree(` calls (NAME token followed by '('), skipping strings and comments.
    None if the text does not tokenize as Python."""
    import io, tokenize
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (tokenize.TokenError, IndentationError):
        return None
    lines = code.split('\n')
    starts = [0]
    for ln in lines:
        starts.append(starts[-1] + len(ln) + 1)
    out = set()
    for a, b in zip(toks, toks[1:]):
        if a.type == tokenize.NAME and a.string == 'rmtree' and b.type == tokenize.OP and b.string == '(':
            out.add(starts[a.start[0] - 1] + a.start[1])
    return out


def python_code(sh, code, origin):
    real = _py_code_offsets(code or '')
    for m in PY_RMTREE.finditer(code or ''):
        k = m.start() if not m.group(0).startswith('shutil.') else m.start() + len('shutil.')
        if real is not None and k not in real:
            sh.notes.add('py-rmtree-in-string-or-comment')
            continue
        arg = _py_arg(code, m.end())
        tv = py_resolve_variant(arg, code, home=sh.home)
        sh.findings.append(dict(form='rmtree', origin=origin, targets=[(arg, tv)], text=code[max(0, m.start() - 60):m.end() + 80]))
    for m in re.finditer(r"""\[\s*['"]rm['"]\s*,\s*['"]-[a-zA-Z]*[rR]""", code or ''):
        sh.findings.append(dict(form='py-subprocess-rm', origin=origin, targets=[('?', Unk('rm inside python subprocess'))], text=code[max(0, m.start() - 40):m.end() + 80]))
    for m in re.finditer(r"""os\.system\(\s*f?['"][^'"]*\brm\s+-[a-zA-Z]*[rR]""", code or ''):
        sh.findings.append(dict(form='py-os-system-rm', origin=origin, targets=[('?', Unk('rm inside os.system'))], text=code[max(0, m.start() - 40):m.end() + 80]))


def node_code(sh, code, origin):
    for m in re.finditer(r'(?:rmSync|fs\.rm|rimraf)\s*\(', code or ''):
        seg = code[m.end():m.end() + 200]
        if m.group(0).startswith('rimraf') or 'recursive' in seg:
            arg = _py_arg(code, m.end())
            sh.findings.append(dict(form='node-rm', origin=origin, targets=[(arg, _py_resolve(arg, code, sh.home))], text=code[max(0, m.start() - 40):m.end() + 80]))


def _py_arg(code, i):
    depth = 0
    j = i
    while j < len(code):
        ch = code[j]
        if ch in '([{':
            depth += 1
        elif ch in ')]}':
            if depth == 0:
                break
            depth -= 1
        elif ch == ',' and depth == 0:
            break
        j += 1
    return code[i:j].strip()


def _py_resolve(arg, code, home=H):
    m = re.fullmatch(r"""[rbf]?(['"])(.*?)\1""", arg or '')
    if m and not arg.startswith('f'):
        return [Alt(m.group(2))]
    m = re.fullmatch(r"""(?:pathlib\.)?Path\(\s*[r]?(['"])(.*?)\1\s*\)""", arg or '')
    if m:
        return [Alt(m.group(2))]
    m = re.fullmatch(r"""os\.path\.expanduser\(\s*(['"])(~[^'"]*)\1\s*\)""", arg or '')
    if m:
        return [Alt(home + m.group(2)[1:])]
    return Unk('python expression ' + (arg or '')[:60])


PY_LIT = r"""(?:pathlib\.)?(?:Path\(\s*)?[r]?(['"])([^'"\n]+)\1\s*\)?"""
PY_MKD = r"""(?:pathlib\.)?(?:Path\(\s*)?(?:tempfile\.)?mkdtemp\(([^()\n]*)\)\s*\)?"""


def py_resolve_variant(arg, code, depth=0, home=H):
    """Variant rule: a Python name bound ONCE in the same code to a literal path, Path(literal),
    tempfile.mkdtemp(...), or NAME / 'literal' of such a name. Anything else stays unresolved."""
    v = _py_resolve(arg, code, home)
    if not isinstance(v, Unk) or depth > 3:
        return v
    a = (arg or '').strip()
    m = re.fullmatch(r"""([A-Za-z_][A-Za-z0-9_]*)\s*/\s*[r]?(['"])([^'"\n]+)\2""", a)
    if m:
        base = py_resolve_variant(m.group(1), code, depth + 1, home)
        if isinstance(base, Unk):
            return base
        return [Alt(x.text.rstrip('/') + '/' + m.group(3), x.mk) for x in base]
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', a):
        return v
    binds = re.findall(r'(?m)(?:^|[;\s(,])' + re.escape(a) + r'\s*(?::\s*[\w.\[\]]+\s*)?=(?!=)\s*([^\n;]+)', code or '')
    if len(binds) != 1:
        return Unk('python name ' + a + (' bound %d times' % len(binds) if binds else ' not bound to a literal'))
    rhs = binds[0].strip().rstrip(')').strip() if binds[0].count(')') > binds[0].count('(') else binds[0].strip()
    m = re.match(PY_LIT + r'\s*$', rhs)
    if m:
        return [Alt(m.group(2))]
    m = re.match(PY_MKD + r'\s*$', rhs)
    if m:
        d = re.search(r"""dir\s*=\s*[r]?(['"])([^'"]+)\1""", m.group(1))
        base = d.group(2) if d else '/tmp'
        p = norm(base) + '/' + MK + 'mktemp' if base.startswith('/') else None
        return [Alt(p, p)] if p else Unk('python mkdtemp with relative dir')
    m = re.fullmatch(r"""([A-Za-z_][A-Za-z0-9_]*)\s*/\s*[r]?(['"])([^'"\n]+)\2""", rhs)
    if m:
        base = py_resolve_variant(m.group(1), code, depth + 1, home)
        if isinstance(base, Unk):
            return base
        return [Alt(x.text.rstrip('/') + '/' + m.group(3), x.mk) for x in base]
    return Unk('python name ' + a + ' bound to an expression')


def _flags(args):
    short, long_, targets = set(), set(), []
    dd = False
    for w in args:
        lv = w.lit()
        if not dd and lv is not None and lv == '--':
            dd = True
            continue
        if not dd and lv is not None and lv.startswith('--'):
            long_.add(lv.split('=')[0])
            continue
        if not dd and lv is not None and lv.startswith('-') and len(lv) > 1:
            short.update(lv[1:])
            continue
        targets.append(w)
    return short, long_, targets


# @beacon[
#   id=opc-delete-guard@detect,
#   slice_labels=opc-delete-guard,
#   kind=ast,
#   comment=Decides which simple commands count as a delete at all and records a finding only for recursive forms: rm with -r or -R or --recursive and rmdir -p and find with -delete or -exec rm and xargs rm -r and git clean and git worktree remove and rsync --delete and rimraf and node rmSync or fs.rm and the Windows recursive forms and Python rmtree. A plain rm of one file and an unlink and a truncate and a mv and a database DELETE and Antigravity's own agy conversations clean are not forms it knows and so are never judged.,
# ]
def detect(sh, csh, words, c, pipeline, budget, temp, child=None):
    """Record the recursive delete this simple command makes, if any: `csh` expands its arguments (the current
    shell's variables), `child` is the environment a shell it starts runs in (prefix assignments exported)."""
    child = child or csh
    name = words[0].lit()
    if name is None:
        return
    base = name.split('/')[-1]
    args = words[1:]
    if base == 'rm':
        short, long_, targets = _flags(args)
        if 'r' in short or 'R' in short or '--recursive' in long_:
            sh.findings.append(dict(form='rm -r', force=('f' in short or '--force' in long_),
                                    targets=[(w.raw(), csh.expand_word(w)) for w in targets], cwd=csh.cwd))
        return
    if base == 'rmdir':
        short, long_, targets = _flags(args)
        if 'p' in short or '--parents' in long_:
            sh.findings.append(dict(form='rmdir -p', targets=[(w.raw(), csh.expand_word(w)) for w in targets], cwd=csh.cwd))
        else:
            sh.notes.add('rmdir-plain')
        return
    if base == 'find':
        lits = [w.lit() for w in args]
        has_del = '-delete' in lits
        exec_rm = False
        for k, lv in enumerate(lits):
            if lv in ('-exec', '-execdir', '-ok', '-okdir') and k + 1 < len(lits) and (lits[k + 1] or '').split('/')[-1] == 'rm':
                exec_rm = True
            if lv in ('-exec', '-execdir') and k + 3 < len(lits) and (lits[k + 1] or '') in ('sh', 'bash') and 'rm ' in (lits[k + 3] or ''):
                exec_rm = True
        if has_del or exec_rm:
            starts = []
            for w in args:
                lv = w.lit()
                if lv is not None and (lv.startswith('-') or lv in ('(', '!', '\\(')):
                    break
                starts.append(w)
            if not starts:
                tg = [('.', csh.cwd if isinstance(csh.cwd, Unk) else [Alt(csh.cwd)])]
            else:
                tg = [(w.raw(), csh.expand_word(w)) for w in starts]
            filt = ' '.join((w.lit() or w.raw()) for w in args[len(starts):])[:200]
            sh.findings.append(dict(form='find -delete' if has_del else 'find -exec rm', targets=tg, cwd=csh.cwd, filt=filt))
        return
    if base == 'xargs':
        k = 0
        while k < len(args) and (args[k].lit() or '').startswith('-'):
            o = args[k].lit()
            k += 2 if o in ('-n', '-P', '-I', '-L', '-d', '-s', '-a', '-E') else 1
        rest = args[k:]
        if rest and (rest[0].lit() or '').split('/')[-1] == 'rm':
            short, long_, _ = _flags(rest[1:])
            if 'r' in short or 'R' in short or '--recursive' in long_:
                up = pipeline[0].words if pipeline and pipeline[0] is not c else []
                upw, _, _ = strip_wrappers(up) if up else ([], [], None)
                tg = None
                if upw and (upw[0].lit() or '').split('/')[-1] == 'find':
                    starts = []
                    for w in upw[1:]:
                        lv = w.lit()
                        if lv is not None and (lv.startswith('-') or lv in ('(', '!')):
                            break
                        starts.append(w)
                    tg = [(w.raw(), csh.expand_word(w)) for w in starts] or [('.', [Alt(csh.cwd)] if not isinstance(csh.cwd, Unk) else csh.cwd)]
                sh.findings.append(dict(form='xargs rm -r', targets=tg or [('<stdin>', Unk('xargs targets from stdin'))], cwd=csh.cwd))
        return
    if base == 'git':
        k = 0
        repo = csh.cwd
        while k < len(args):
            lv = args[k].lit() or ''
            if lv == '-C' and k + 1 < len(args):
                v = csh.expand_word(args[k + 1])
                if isinstance(v, Unk) or len(v) != 1:
                    repo = v if isinstance(v, Unk) else Unk('git -C glob')
                else:
                    x = win(v[0].text)
                    repo = norm(x) if x.startswith('/') else (Unk('relative -C, cwd unknown') if isinstance(repo, Unk) else norm(repo + '/' + x))
                k += 2
                continue
            if lv in ('-c', '--git-dir', '--work-tree', '--namespace') and k + 1 < len(args):
                k += 2
                continue
            if lv.startswith('-'):
                k += 1
                continue
            break
        verb = args[k].lit() if k < len(args) else None
        rest = args[k + 1:]
        if verb == 'clean':
            short, long_, paths = _flags(rest)
            dry = 'n' in short or '--dry-run' in long_
            if ('f' in short or '--force' in long_) and 'd' in short and not dry:
                rv = repo if isinstance(repo, Unk) else [Alt(repo)]
                tg = [(w.raw(), _join(csh, w, repo)) for w in paths] if paths else [('<repo>', rv)]
                sh.findings.append(dict(form='git clean -fd' + ('x' if 'x' in short else ('X' if 'X' in short else '')), targets=tg, cwd=repo))
        if verb == 'worktree' and rest and rest[0].lit() == 'remove':
            short, long_, paths = _flags(rest[1:])
            sh.findings.append(dict(form='git worktree remove', force=('f' in short or '--force' in long_),
                                    targets=[(w.raw(), _join(csh, w, repo)) for w in paths], cwd=repo))
        return
    if base == 'rsync':
        lits = [w.lit() or '' for w in args]
        if any(x.startswith('--delete') for x in lits):
            pos = [w for w in args if not (w.lit() or '').startswith('-')]
            if pos:
                d = pos[-1]
                if ':' in (d.lit() or '') and not re.match(r'^[A-Za-z]:', d.lit() or ''):
                    sh.notes.add('rsync-remote')
                else:
                    sh.findings.append(dict(form='rsync --delete', targets=[(d.raw(), csh.expand_word(d))], cwd=csh.cwd))
        return
    if base == 'rimraf' or (base in ('npx', 'pnpm', 'yarn') and any((w.lit() or '') == 'rimraf' for w in args[:3])):
        tg = [w for w in args if (w.lit() or '') not in ('rimraf', '--yes', '-y', 'dlx', 'exec') and not (w.lit() or '').startswith('-')]
        sh.findings.append(dict(form='rimraf', targets=[(w.raw(), csh.expand_word(w)) for w in tg], cwd=csh.cwd))
        return
    if base in INTERP_SH and len(args) >= 2:
        k = 0
        while k < len(args) and (args[k].lit() or '').startswith('-'):
            if 'c' in (args[k].lit() or '')[1:] and not (args[k].lit() or '').startswith('--'):
                if k + 1 < len(args):
                    v = csh.expand_word(args[k + 1])
                    if isinstance(v, Unk):
                        # the parent could not expand the whole string: parse its text, unresolved parts stay unresolved
                        if RDEL.search(args[k + 1].raw()):
                            analyze(args[k + 1].raw(), None, sh_child(child), 'bash -c', budget)
                    else:
                        for a in v:
                            analyze(a.text, None, sh_child(child, exported_only=True), 'bash -c', budget)
                return
            k += 1
        return
    if base == 'eval':
        for w in args:
            v = csh.expand_word(w)
            if isinstance(v, Unk):
                if RDEL.search(w.raw()):
                    sh.findings.append(dict(form='eval (unresolved)', targets=[('?', v)], text=w.raw()[:200]))
            else:
                for a in v:
                    analyze(a.text, None, sh_child(child, same=False), 'eval', budget)
        return
    if base in INTERP_PY or base.startswith('python'):
        for k, w in enumerate(args):
            if w.lit() == '-c' and k + 1 < len(args):
                v = csh.expand_word(args[k + 1])
                code = v[0].text if not isinstance(v, Unk) else args[k + 1].raw()
                python_code(sh, code, 'python -c')
                return
        return
    if base == 'node':
        for k, w in enumerate(args):
            if w.lit() in ('-e', '--eval') and k + 1 < len(args):
                node_code(sh, args[k + 1].raw(), 'node -e')
                return
        return
    if base.lower() in ('powershell.exe', 'pwsh', 'pwsh.exe', 'powershell', 'cmd.exe', 'cmd'):
        txt = ' '.join(w.raw() for w in args)
        if re.search(r'Remove-Item\b.*-Recurse|\brd\s+/s|\brmdir\s+/s|\bdel\s+/s', txt, re.I):
            paths = re.findall(r"""['"]?([A-Za-z]:\\[^'"\s;]*)""", txt)
            tg = [(p, [Alt(norm(win(p)))]) for p in paths] or [('?', Unk('windows delete target not literal'))]
            sh.findings.append(dict(form='windows recursive delete', targets=tg, text=txt[:200]))
        return


def _join(csh, w, base):
    v = csh.expand_word(w)
    if isinstance(v, Unk):
        return v
    out = []
    for a in v:
        x = win(a.text)
        if x.startswith('/'):
            out.append(Alt(norm(x), a.mk))
        elif isinstance(base, Unk):
            return Unk('relative target, base unknown')
        else:
            out.append(Alt(norm(base + '/' + x), a.mk))
    return out
