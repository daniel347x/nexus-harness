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
# Native CLI output can hyperlink the URL with OSC 8. BEL or ESC may terminate
# the target before any whitespace, including when the displayed label is not the URL.
_URL = re.compile(rb'https://[^\s<>"\x00-\x1f\x7f]+(?=[\s<>"\x00-\x1f\x7f])')
# The native failure view waits for a key; finish this one-code exchange without retrying it.
_SETUP_FAILURE = (b'Press Enter to retry, or any other key to cancel.', b'Press any key to close.')
_SETUP_TOKEN = re.compile(
    rb'Long-lived authentication token created successfully![ \t\r]*\n'
    rb'\s*Your OAuth token \(valid for [^)\r\n]+\):[ \t\r]*\n'
    rb'\s*(sk-ant-oat[0-9]{2}-[A-Za-z0-9_-]+)[ \t\r]*\n'
    rb'\s*Store this token securely\.'
)


def _authorization_url(output):
    """Only pass through the provider's manual-paste authorization URL, never CLI diagnostics."""
    for match in _URL.finditer(_ANSI.sub(b'', output)):
        try:
            value = match[0].decode('ascii')
            url = urlsplit(value)
            params = parse_qs(url.query)
            if (url.netloc in ('claude.com', 'claude.ai', 'platform.claude.com')
                    and url.path in ('/cai/oauth/authorize', '/oauth/authorize')
                    and params.get('code') == ['true']
                    and params.get('redirect_uri') == ['https://platform.claude.com/oauth/code/callback']):
                return value
        except (ValueError, UnicodeError):
            pass
    return None


def _setup_screen(output):
    """Read the native result text without terminal styling or nonbreaking spaces."""
    return _ANSI.sub(b'', output).replace(b'\xc2\xa0', b' ')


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
#   comment=Monthly sign-in uses the shared native manual-paste exchange. The operator callback receives only the provider authorization URL and supplies one code in memory. Discard the native transcript and close only this sign-in subprocess.,
# ]
def run_login_flow(argv, env, request_code):
    """Complete the monthly exchange without consuming or returning a bearer."""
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
