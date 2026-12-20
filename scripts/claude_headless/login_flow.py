"""Manual-paste browser adapter for Claude Code's monthly sign-in (F1 §3.8).

All annual setup-token machinery is deleted; `renew_login` verifies engine auth status and bound
provider profile scope, and writes `login_signins(label, signed_in_at)` inside
`Store.write("login")`.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
import errno
import os
from pathlib import Path
import pty
import re
import subprocess
import termios
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import accounts

_ANSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
_URL = re.compile(rb'https://[^\s<>"\x00-\x1f\x7f]+(?=[\s<>"\x00-\x1f\x7f])')
_SHORT_QUERY = re.compile(r"[A-Za-z0-9_-]{16,}")


def _authorization_url(output: bytes) -> str | None:
    """Recognize manual authorization links and preserve their complete query, including hints."""
    for match in _URL.finditer(_ANSI.sub(b"", output)):
        try:
            value = match[0].decode("ascii")
            url = urlsplit(value)
            params = parse_qs(url.query)
            if (
                url.netloc in ("claude.com", "claude.ai", "platform.claude.com")
                and url.path in ("/cai/oauth/authorize", "/oauth/authorize")
                and (
                    (
                        params.get("code") == ["true"]
                        and params.get("redirect_uri") == ["https://platform.claude.com/oauth/code/callback"]
                    )
                    or _SHORT_QUERY.fullmatch(url.query.partition("&")[0])
                )
            ):
                return value
        except (ValueError, UnicodeError):
            pass
    return None


def _paste(master: int, code: Any) -> None:
    if not isinstance(code, str) or not code.strip():
        raise ValueError("No sign-in code supplied; start a new login when ready.")
    payload = (code.strip() + "\r").encode("utf-8")
    remaining = memoryview(payload)
    while remaining:
        remaining = remaining[os.write(master, remaining) :]


def _manual_exchange(argv: list[str], env: dict[str, str], *, cwd: str | None = None):
    """Yield the private authorization link, receive one pasted code, and wait for process exit."""
    master, slave = pty.openpty()
    process = None
    sent = False
    try:
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~(termios.ECHO | termios.ECHONL)
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        process = subprocess.Popen(
            argv,
            env=env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            cwd=cwd,
        )
        os.close(slave)
        slave = None
        output = b""
        while True:
            try:
                chunk = os.read(master, 4096)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            if not sent:
                output += chunk
                url = _authorization_url(output)
                if url:
                    output = b""
                    _paste(master, (yield url))
                    sent = True
                else:
                    output = output.rsplit(b"\n", 1)[-1]
        if process.wait() or not sent:
            raise ValueError("Claude sign-in did not complete; start a new login and check the browser account.")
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
#   comment=Monthly browser sign-in via native manual-paste exchange preserving the complete provider link; discards native diagnostics and terminates only this sign-in subprocess.,
# ]
def run_login_flow(argv: list[str], env: dict[str, str], request_code: Callable[[str], str]) -> None:
    """Hand off the named-login link and complete the browser exchange without returning a bearer."""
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
#   comment=Renew an enrolled monthly Claude login folder through the native browser flow, verify engine auth status and a strict live provider profile using that same folder's actual loginExpiresAt, check scope against enrollment, and record login_signins(label, signed_in_at) inside Store.write('login'); lapse or grant-expiry refuses without selecting anything.,
# ]
def renew_login(
    label: str,
    request_code: Callable[[str], str],
    *,
    store: Any = None,
    registry_file: str | Path | None = None,
    flow_runner: Callable[[list[str], dict[str, str], Callable[[str], str]], None] | None = None,
    auth_reader: Callable[[str | None], dict[str, Any]] | None = None,
    profile_reader: Callable[..., dict[str, Any]] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Renew in place, strictly verify the profile using actual loginExpiresAt, then record login_signins."""
    from .launch import CLI, sanitize_environment

    if not accounts.valid_label(label):
        raise ValueError("account label must contain only lowercase letters, digits or hyphens")
    registry = accounts.read_registry(registry_file)
    entry = next((item for item in accounts.enrolled_entries(registry) if item["label"] == label), None)
    if entry is None:
        raise ValueError(f"{label} is not enrolled; run oc.sh claude_accounts enroll {label} --email EMAIL")

    config_dir = entry["config_dir"]
    folder_arg = None if accounts.is_default_config_dir(config_dir) else config_dir
    email = entry["email"]
    expected_identity = entry["identity"]
    enrolled_scope = entry.get("scope")

    env = accounts.account_environment(sanitize_environment(dict(os.environ))[0], {"config_dir": config_dir})
    for name in ("CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_SCOPES"):
        env.pop(name, None)
    argv = [CLI, "auth", "login", "--claudeai", "--email", email]
    runner = run_login_flow if flow_runner is None else flow_runner
    runner(argv, env, request_code)

    read_auth = accounts.auth_status if auth_reader is None else auth_reader
    read_profile = accounts.read_provider_profile if profile_reader is None else profile_reader
    try:
        actual = read_auth(folder_arg)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Claude login finished but could not verify {label}: {exc}") from None
    ok, actual_ident, fail_reason = accounts.validate_engine_auth(actual, expected_identity=expected_identity)
    if not ok or actual_ident is None:
        raise ValueError(
            f"The stored login is not the expected Max account for {label} ({fail_reason}); "
            "sign in again in the intended browser account."
        )
    prof = read_profile(folder_arg, login_expires_at=actual.get("loginExpiresAt"))
    if not prof.get("ok"):
        raise ValueError(f"Claude login finished but profile verification failed for {label}: {prof.get('error')}")
    if prof.get("identity") != expected_identity:
        raise ValueError(f"Provider profile email does not match enrolled email for {label}")
    scope = prof["scope"]
    if enrolled_scope is not None and scope != enrolled_scope:
        raise ValueError(
            f"Provider profile scope {scope!r} does not match enrolled scope {enrolled_scope!r} for {label}"
        )

    owned_store = False
    target_store = store
    if target_store is None:
        from engine.store import Store

        target_store = Store.open()
        owned_store = True
    try:
        rec = accounts.record_signin(label, store=target_store, now=now)
    finally:
        if owned_store:
            target_store.close()

    return {
        "label": label,
        "config_dir": config_dir,
        "identity": actual_ident,
        "scope": scope,
        "login_expires_at": actual.get("loginExpiresAt"),
        "signed_in_at": rec["signed_in_at"],
    }
