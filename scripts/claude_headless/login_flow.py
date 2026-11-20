"""Manual-paste adapter for Claude Code's own sign-in. No custom OAuth or terminal logs."""
import errno
import os
import pty
import re
import subprocess
import termios
from urllib.parse import parse_qs, urlsplit

from . import accounts


_ANSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')
# Native CLI output can hyperlink the URL with OSC 8. BEL or ESC may terminate
# the target before any whitespace, including when the displayed label is not the URL.
_URL = re.compile(rb'https://[^\s<>"\x00-\x1f\x7f]+(?=[\s<>"\x00-\x1f\x7f])')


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


# @beacon[
#   id=opc@claude_login_flow,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=One native manual-paste OAuth flow in a private PTY. The caller receives only the provider authorization URL and supplies one code in memory. Discard native output rather than log it; cancel only this login subprocess if the caller leaves.,
# ]
def run_login_flow(argv, env, request_code):
    master, slave = pty.openpty()
    process = None
    requested = False
    try:
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~(termios.ECHO | termios.ECHONL)
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        process = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave, stderr=slave,
                                   start_new_session=True)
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
            if not requested:
                output += chunk
                url = _authorization_url(output)
                if url:
                    requested = True
                    output = b''
                    code = request_code(url)
                    if not code:
                        raise ValueError('No sign-in code supplied; start a new login when ready.')
                    remaining = memoryview((code.strip() + '\r').encode())
                    while remaining:
                        remaining = remaining[os.write(master, remaining):]
                    del code, remaining
                else:
                    # Keep only the current partial line for a URL split across PTY reads.
                    output = output.rsplit(b'\n', 1)[-1]
        if process.wait() or not requested:
            raise ValueError('Claude sign-in did not complete; start a new login and check the browser account.')
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait()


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
