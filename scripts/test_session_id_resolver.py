"""The shared session-id resolver (oc_common.match_session_id / resolve_session_id), Manager-Session-110 ([ap:V0616D])."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_common as c  # noqa: E402

REAL = "ses_f0179ef0affe1pm5PwWok7XJND"
IDS = [REAL,
       "ses_f02f70debffejYM3ek7raDw0Zk", "ses_f02f76dc0ffeblNS95fqrK2NTB", "ses_f02f64661ffekmKFLKPc6Hho74",
       "ses_eff4d315dffeMFhW46UB5R4Kgt"]


@pytest.mark.parametrize("handle", [REAL, f"`{REAL}`", f" '{REAL}' "])
def test_exact_id_resolves(handle):
    sid, got, near = c.match_session_id(handle, IDS)
    assert (sid, got, near) == (REAL, "exact", [])


@pytest.mark.parametrize("handle", [
    "ses_f0179ef0",                                        # prefix is no longer resolved
    "f0179ef0",                                            # bare segment without ses_
    "ses_f0179ef0affe1pm5Pwok7XJND",                       # dropped character typo
    "ses_f0179ef0affe1pm5PwWok7XJNE",                      # substitution typo
    "ses_f0179ef0affe1pm5PwWko7XJND",                      # transposition typo
    "ses_f02f",                                            # family prefix
    "ses_f02f70debffeZZZZZZZZZZZZZZ",                      # sibling prefix with different tail
])
def test_prefixes_and_typos_never_resolve_to_another_session(handle):
    sid, how, near = c.match_session_id(handle, IDS)
    assert (sid, how) == (None, "none")
    assert near  # closest IDs returned only for human inspection


def test_resolve_session_id_messages():
    sessions = [{"id": i, "title": f"t{i[-4:]}"} for i in IDS]
    assert c.resolve_sid(REAL, sessions) == REAL
    with pytest.raises(SystemExit) as e:
        c.resolve_sid("ses_f0179ef0affe1pm5Pwok7XJND", sessions)
    assert "Closest" in str(e.value) and REAL in str(e.value)
    with pytest.raises(SystemExit) as e:
        c.resolve_sid("ses_123456789012", sessions)
    assert "Closest" in str(e.value)


def test_an_unreachable_server_is_one_line_never_a_traceback(monkeypatch):
    import urllib.error
    def down(*args, **kwargs):
        raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
    monkeypatch.setattr(c, "oc_sessions", down)
    with pytest.raises(SystemExit) as e:
        c.resolve_sid(REAL)
    assert str(e.value).startswith("❌ OpenCode is not reachable at ") and "Connection refused" in str(e.value)


def test_oc_seat_wait_with_opencode_down_keeps_exit_1_with_one_clear_line():
    """`oc_seat wait ses_…` started while OpenCode is down: its callers rely on exit 1; the message is one line."""
    import os
    import socket
    import subprocess
    with socket.socket() as probe:  # a local port nothing listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "OPENCODE_BASE": f"http://127.0.0.1:{port}", "OPENCODE_PASSWORD": "fixture"}
    run = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "oc_seat.py"), "wait", REAL,
                          "--max", "5"], env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 1 and "Traceback" not in run.stderr + run.stdout
    assert run.stderr.strip() == (f"❌ OpenCode is not reachable at http://127.0.0.1:{port} ([Errno 111] Connection "
                                  f"refused), so '{REAL}' cannot be resolved")
