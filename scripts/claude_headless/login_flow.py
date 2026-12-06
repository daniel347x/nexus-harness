"""Manual-paste adapter for Claude Code's own sign-in. No custom OAuth or terminal logs."""
from contextlib import closing
import errno
import os
import pty
import re
import subprocess
import termios
import time
from urllib.parse import parse_qs, urlsplit

from . import accounts


_ANSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')
_SETUP_PARTS = re.compile(_ANSI.pattern.decode('ascii') + r'|[\r\n]|[^\x1b\r\n]+|\x1b')
# Native CLI output can hyperlink the URL with OSC 8. BEL or ESC may terminate
# the target before any whitespace, including when the displayed label is not the URL.
_URL = re.compile(rb'https://[^\s<>"\x00-\x1f\x7f]+(?=[\s<>"\x00-\x1f\x7f])')
# Claude Code 2.1.330+ uses an opaque first query component, optionally followed by named hints.
_SHORT_QUERY = re.compile(r'[A-Za-z0-9_-]{16,}')
# The native failure view waits for a key; finish this one-code exchange without retrying it.
_SETUP_FAILURE = (b'Press Enter to retry, or any other key to cancel.', b'Press any key to close.')
_SETUP_TOKEN = re.compile(
    rb'Long-lived authentication token created(?: successfully!)?[ \t\r]*\n'  # 2.1.330 drops "successfully!"
    rb'\s*Your OAuth token \(valid for [^)\r\n]+\):[ \t\r]*\n'
    rb'\s*(sk-ant-oat[0-9]{2}-[A-Za-z0-9_-]+)[ \t\r]*\n'
    rb'\s*Store this token securely\.'
)


def _authorization_url(output):
    """Recognize legacy or opaque-id manual links and preserve their complete query, including hints."""
    for match in _URL.finditer(_ANSI.sub(b'', output)):
        try:
            value = match[0].decode('ascii')
            url = urlsplit(value)
            params = parse_qs(url.query)
            if (url.netloc in ('claude.com', 'claude.ai', 'platform.claude.com')
                    and url.path in ('/cai/oauth/authorize', '/oauth/authorize')
                    and ((params.get('code') == ['true']
                          and params.get('redirect_uri') == ['https://platform.claude.com/oauth/code/callback'])
                         or _SHORT_QUERY.fullmatch(url.query.partition('&')[0]))):
                return value
        except (ValueError, UnicodeError):
            pass
    return None


# @beacon[
#   id=opc@claude_setup_screen,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Recover the annual setup text in memory from Ink cursor moves and styling. Keep field boundaries and earlier completed rows for the existing exact frame match.,
# ]
def _setup_screen(output):
    """Project the native setup text, including Ink's forward cursor drawing."""
    rows, row, column = [], {}, 0
    text = output.decode('utf-8', errors='replace').replace('\xa0', ' ')
    for part in _SETUP_PARTS.findall(text):
        if part == '\r':
            column = 0
            continue
        if part == '\n':
            rows.append(row)
            row, column = {}, 0
            continue
        if part.startswith('\x1b['):
            command, argument = part[-1], part[2:-1]
            if command in 'mhl':  # Styling and terminal modes do not move the cursor.
                continue
            if command in 'BCEGK' and (not argument or argument.isdecimal()):
                amount = int(argument or 0)
                if command in 'BE':
                    rows.append(row)
                    row = {}
                    if command == 'E':
                        column = 0
                elif command == 'C':
                    column += max(1, amount)
                elif command == 'G':
                    column = max(1, amount) - 1  # Absolute columns are one based.
                elif amount == 0:  # Erase line from the cursor to the end.
                    row = {index: char for index, char in row.items() if index < column}
                elif amount == 1:
                    row = {index: char for index, char in row.items() if index > column}
                elif amount == 2:
                    row.clear()
                continue
        # Do not discard unmodelled controls between text fragments.
        row.update(enumerate(part, column))
        column += len(part)
    rows.append(row)
    lines = []
    for row in rows:
        # Unwritten cells are gaps, not adjacent characters. Their size is immaterial
        # to the result frame; likewise a down move need not materialize blank rows.
        parts, end = [], 0
        for index, char in sorted(row.items()):
            if index > end:
                parts.append(' ')
            parts.append(char)
            end = index + 1
        lines.append(''.join(parts))
    return '\n'.join(lines).encode('utf-8')


def _paste(master, code, *, setup_token):
    if not code or (setup_token and (not isinstance(code, str) or not code.strip())):
        raise ValueError('No sign-in code supplied; start a new login when ready.')
    value = code.strip()
    if setup_token and any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError('Paste one authorization code on one line.')
    if setup_token:
        # Ink's raw TextInput applies a paste and Enter as separate input events.
        # Use the same bracketed paste and short separation as the native PTY relay.
        parts = (b'\x1b[200~' + value.encode() + b'\x1b[201~', b'\r')
    else:
        parts = ((value + '\r').encode(),)
    for index, part in enumerate(parts):
        if index:
            time.sleep(0.01)
        remaining = memoryview(part)
        while remaining:
            remaining = remaining[os.write(master, remaining):]


def _manual_exchange(argv, env, *, setup_token=False, cwd=None):
    """Yield the private link, receive one paste, and return a token only for setup-token."""
    master, slave = pty.openpty()
    process = None
    sent = False
    try:
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~(termios.ECHO | termios.ECHONL)
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        if setup_token:
            # Give Ink room to render a whole token field and URL on single lines.
            termios.tcsetwinsize(slave, (24, 2048))
        process = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave, stderr=slave,
                                   start_new_session=True, cwd=cwd)
        os.close(slave)
        slave = None
        output = b''
        while True:
            try:
                chunk = os.read(master, 4096)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break  # PTY EOF on Linux
            if not chunk:
                break
            if not sent or setup_token:
                output += chunk
            if setup_token:
                screen = _setup_screen(output)
                if any(marker in screen for marker in _SETUP_FAILURE):
                    raise ValueError('Claude setup-token did not complete.')
            if not sent:
                url = _authorization_url(output)
                if url:
                    # The native manual link is the waiting step, regardless of the paste prompt's wording.
                    output = b''
                    _paste(master, (yield url), setup_token=setup_token)
                    sent = True
                elif not setup_token:
                    # Keep only the current partial line for a URL split across PTY reads.
                    output = output.rsplit(b'\n', 1)[-1]
        if process.wait() or not sent:
            raise ValueError('Claude sign-in did not complete; start a new login and check the browser account.')
        if setup_token:
            tokens = set(_SETUP_TOKEN.findall(_setup_screen(output)))
            if len(tokens) != 1:
                raise ValueError('Claude setup-token did not return a complete token.')
            return tokens.pop().decode('ascii')
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait()


# @beacon[
#   id=opc@claude_login_flow,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Monthly sign-in uses the shared native manual-paste exchange and preserves the complete provider link including native email hints. The callback supplies one code in memory; discard native diagnostics and close only this sign-in subprocess.,
# ]
def run_login_flow(argv, env, request_code):
    """Hand off the complete named-login link and complete the exchange without returning a bearer."""
    with closing(_manual_exchange(argv, env)) as exchange:
        code = request_code(next(exchange))
        try:
            exchange.send(code)
        except StopIteration:
            pass


# @beacon[
#   id=opc@renew_claude_login,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Renew a known enrolled folder in place through the native browser flow and verify the browser approved the intended Max login. An expired folder can be renewed without resolving an already live credential. No logout, selector change, restart or credential copy.,
# ]
def renew_login(label, request_code):
    from .launch import CLI, sanitize_environment

    if not accounts.valid_label(label):
        raise ValueError('account label must contain only lowercase letters, digits or hyphens')
    row = next((item for item in accounts.login_rows() if item['label'] == label), None)
    if row is None or 'config_dir' not in row:
        raise ValueError(f'No native folder is bound to {label}; check claude_accounts status.')
    email = row['auth'].get('email') or row.get('email')
    env = accounts.account_environment(sanitize_environment(os.environ)[0], row)
    # The command deliberately uses the browser/manual-paste route, even in a provisioning shell.
    for name in ('CLAUDE_CODE_OAUTH_REFRESH_TOKEN', 'CLAUDE_CODE_OAUTH_SCOPES'):
        env.pop(name, None)
    argv = [CLI, 'auth', 'login', '--claudeai', *(['--email', email] if email else [])]
    run_login_flow(argv, env, request_code)
    try:
        actual = accounts.auth_status(row['config_dir'])
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError(f'Claude login finished but could not verify {label}; check claude_accounts status.') from None
    if (actual.get('loggedIn') is not True or actual.get('authMethod') != 'claude.ai'
            or not accounts.max_plan(actual.get('subscriptionType'))
            or (email and str(actual.get('email') or '').casefold() != email.casefold())):
        raise ValueError(f'The stored login is not the expected Max account for {label}; '
                         'sign in again in the intended browser account.')
    return accounts.login_health(row, actual)
