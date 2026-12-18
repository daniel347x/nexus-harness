"""Workflowy recovery tests use invented Chrome files and a fake broker; never launch a browser."""
import asyncio
import base64
import errno
import inspect
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

import oc_workflowy_tab as tab

EXTENSION_ID = "nexus-extension"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def profile(root, directory="Default", *, email="dan@example.net", name="Personal", extension=True,
            disabled=False, secure=True, hosted_domain="", accounts=None, legacy_state=None):
    state_path = root / "Local State"
    state = json.loads(state_path.read_text()) if state_path.exists() else {"profile": {"info_cache": {}}}
    state["profile"]["info_cache"][directory] = {"name": name, "user_name": email, "hosted_domain": hosted_domain}
    write_json(state_path, state)
    settings = {}
    if extension:
        extension_path = root / directory / "Extensions" / EXTENSION_ID / "1.0"
        write_json(extension_path / "manifest.json", {"name": "NEXUS for Workflowy", "version": "1.0"})
        entry = {"path": f"{EXTENSION_ID}\\1.0"}
        if disabled:
            entry["disable_reasons"] = [1]
        if legacy_state is not None:
            entry["state"] = legacy_state
        settings[EXTENSION_ID] = entry
    write_json(root / directory / "Preferences", {"account_info": accounts or [],
               "extensions": {"settings": {} if secure else settings}})
    write_json(root / directory / "Secure Preferences", {"extensions": {"settings": settings if secure else {}}})


def test_resolves_only_enabled_personal_profile_without_writing_chrome(tmp_path):
    profile(tmp_path)
    profile(tmp_path, "Profile 1", extension=False, email="", name="Work")
    profile(tmp_path, "Profile 3", email="dan@sample.example", name="sample.example")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    result = tab.resolve_profile([tmp_path])
    assert result.directory == "Default" and result.email == "dan@example.net"
    assert before == {p: p.read_bytes() for p in before}


@pytest.mark.parametrize("secure", [False, True])
def test_current_secure_and_old_preferences_registrations(tmp_path, secure):
    profile(tmp_path, secure=secure)
    assert tab.resolve_profile([tmp_path]).directory == "Default"


def test_unpacked_windows_extension_path(tmp_path, monkeypatch):
    profile(tmp_path)
    secure = tmp_path / "Default/Secure Preferences"
    data = json.loads(secure.read_text())
    data["extensions"]["settings"][EXTENSION_ID]["path"] = r"E:\repos\nexus\workflowy-glimpse-cache"
    write_json(secure, data)
    real_disk_path = tab.disk_path
    extension = tmp_path / "Default/Extensions" / EXTENSION_ID / "1.0"
    monkeypatch.setattr(tab, "disk_path", lambda path, root: extension if path.startswith("E:") else real_disk_path(path, root))
    assert tab.resolve_profile([tmp_path]).directory == "Default"
    assert str(real_disk_path(r"E:\repos\nexus", tmp_path)) == "/mnt/e/repos/nexus"


@pytest.mark.parametrize("kwargs", [
    {"email": "dan@sample.example"},
    {"name": "sample.example"},
    {"hosted_domain": "SAMPLE.EXAMPLE"},
    {"accounts": [{"email": "dan@sample.example"}]},
    {"disabled": True},
    {"legacy_state": 0},
    {"extension": False},
])
def test_work_or_disabled_or_missing_nexus_is_never_a_candidate(tmp_path, kwargs):
    profile(tmp_path, **kwargs)
    with pytest.raises(ValueError, match="found 0"):
        tab.resolve_profile([tmp_path])


def test_ambiguous_profiles_and_roots_do_not_choose_first(tmp_path):
    first, second = tmp_path / "user-a", tmp_path / "user-b"
    profile(first)
    profile(first, "Profile 2", email="another@example.net")
    with pytest.raises(ValueError, match="found 2"):
        tab.resolve_profile([first])
    profile(second)
    with pytest.raises(ValueError, match="found 3"):
        tab.resolve_profile([first, second])


def test_unclear_identity_or_unreadable_preferences_stops(tmp_path):
    profile(tmp_path, email="")
    with pytest.raises(ValueError, match="identity unclear"):
        tab.resolve_profile([tmp_path])
    (tmp_path / "Default/Preferences").write_text("broken JSON")
    with pytest.raises(ValueError):
        tab.resolve_profile([tmp_path])


def status(*, endpoints=False, count=None, connection="chrome-personal", connected=True):
    return {"success": True,
            "browser_connections": [{"connection_id": connection, "ws_open": connected,
                                     "endpoint_count": int(endpoints) if count is None else count}],
            "endpoints": [{"endpoint_id": "new-tab", "connection_id": connection}] if endpoints else []}


class Broker:
    def __init__(self, *statuses):
        self.statuses = iter(statuses)
        self.calls = []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        item = next(self.statuses)
        if isinstance(item, Exception):
            raise item
        return json.dumps(item)


@pytest.fixture
def recovery(monkeypatch, tmp_path):
    profile(tmp_path)
    launches = []
    monkeypatch.setattr(tab, "chrome_roots", lambda: [tmp_path])
    monkeypatch.setattr(tab, "open_tab", lambda p, url=tab.WORKFLOWY_URL: launches.append((p.directory, url)))
    return launches


@pytest.mark.parametrize("reply", [status(endpoints=True), status(count=1)])
def test_existing_endpoint_is_noop_before_any_profile_reads(monkeypatch, reply):
    monkeypatch.setattr(tab, "chrome_roots", lambda: pytest.fail("must not inspect profiles"))
    monkeypatch.setattr(tab, "open_tab", lambda p: pytest.fail("must not launch"))
    assert "opened nothing" in asyncio.run(tab.recover(Broker(reply)))


def test_check_mode_reads_but_never_opens(recovery):
    result = asyncio.run(tab.recover(Broker(status()), check=True))
    assert "Default" in result and "check only" in result and not recovery


def test_check_mode_still_resolves_profile_when_a_tab_is_connected(recovery):
    result = asyncio.run(tab.recover(Broker(status(endpoints=True)), check=True))
    assert "endpoint connected" in result and "Default" in result and not recovery


def test_endpoint_reappearing_during_discovery_is_noop(recovery):
    result = asyncio.run(tab.recover(Broker(status(), status(endpoints=True))))
    assert "reconnected" in result and not recovery


def test_one_launch_and_matching_endpoint_is_success(recovery):
    broker = Broker(status(), status(), status(endpoints=True))
    result = asyncio.run(tab.recover(broker))
    assert "endpoint registered" in result and len(recovery) == 1
    assert all(call == ("system", "broker.status", {}) for call in broker.calls)


def test_previously_disconnected_extension_can_register(recovery):
    result = asyncio.run(tab.recover(Broker(status(connected=False), status(connected=False), status(endpoints=True))))
    assert "registered" in result and len(recovery) == 1


@pytest.mark.parametrize("after", [status(), status(endpoints=True, connection="chrome-other")])
def test_no_matching_registration_stops_after_one_attempt(recovery, after):
    with pytest.raises(RuntimeError, match="no retry"):
        asyncio.run(tab.recover(Broker(status(), status(), after)))
    assert len(recovery) == 1


def test_lost_registration_reply_does_not_relaunch(recovery):
    with pytest.raises(RuntimeError, match="do not retry blindly"):
        asyncio.run(tab.recover(Broker(status(), status(), OSError("offline"))))
    assert len(recovery) == 1


@pytest.mark.parametrize("reply", [{"success": False}, {"success": True, "endpoints": []},
                                   {"success": True, "endpoints": [], "browser_connections": [{}]}])
def test_unknown_broker_state_never_launches(recovery, reply):
    with pytest.raises(ValueError, match="unavailable"):
        asyncio.run(tab.recover(Broker(reply)))
    assert not recovery


def test_launch_pins_executable_user_data_and_profile_with_one_url(monkeypatch):
    calls = []
    monkeypatch.setattr(Path, "is_file", lambda p: str(p) == "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe")
    monkeypatch.setattr(tab.subprocess, "run", lambda argv, **kwargs: calls.append((argv, kwargs)))
    tab.open_tab(tab.Profile(Path("/mnt/c/Users/test user/AppData/Local/Google/Chrome/User Data"),
                             "Profile 2", "Personal", "personal@example.net"))
    assert len(calls) == 1
    argv, kwargs = calls[0]
    command = base64.b64decode(argv[-1]).decode("utf-16-le")
    assert argv[:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand"]
    assert "-FilePath 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'" in command
    assert '"--profile-directory=Profile 2"' in command
    assert '"--user-data-dir=C:\\Users\\test user\\AppData\\Local\\Google\\Chrome\\User Data"' in command
    assert command.count(tab.WORKFLOWY_URL) == command.count("--new-tab") == 1
    assert "--new-window" not in command and kwargs["check"] is True and "timeout" not in kwargs


# ---------------------------------------------------------------------------------------------- the workspace seam
# The seam keeps the broker's existing rule (every registered page counts). The first case below pins its documented,
# accepted limitation; the attempt's cases pass a stand-in definition (a page at workspace://… counts, nothing else),
# so they hold for any real-tab rule that replaces the seam.

STRAYS = ["https://workflowy.com/", "https://blog.workflowy.com/", "https://workflowy.com/",
          "https://status.workflowy.com/", "https://status.workflowy.com/"]     # the broker's roster on 2026-12-04
WORKSPACE = "workspace://doc"                                                   # a page the stand-in counts


def standin(status):
    return [e for e in status["endpoints"] if e["url"].startswith("workspace://")]


def roster(*urls, connection="chrome-personal"):
    """A broker status as system.broker.status answers it: one endpoint per URL, all on one open browser connection."""
    return {"success": True,
            "browser_connections": [{"connection_id": connection, "ws_open": True, "endpoint_count": len(urls)}],
            "endpoints": [{"endpoint_id": f"tab-{i}", "alias": None, "title": "WorkFlowy - Organize your brain.",
                           "url": url, "connection_id": connection, "seconds_since_seen": 3.9, "is_default": False}
                          for i, url in enumerate(urls)]}


def test_dans_accepted_limitation_stray_pages_count_and_suppress_the_replacement_only_no_page_opens_one(attempt):
    """Decision [ap:BQXKNA]: the seam is the broker's rule. Only stray pages registered: they count, so the absence of
    a workspace tab is not seen and nothing opens. No page at all: one replacement, at the plain home page."""
    assert tab.workspace_endpoints(roster(*STRAYS)) == roster(*STRAYS)["endpoints"] and tab.has_tabs(roster(*STRAYS))
    assert asyncio.run(tab.replace_tab(Broker(roster(*STRAYS)), present=tab.workspace_endpoints,
                                       url=tab.replacement_url())) == {"outcome": "present"} and attempt == []
    assert tab.workspace_endpoints(roster()) == [] and not tab.has_tabs(roster())
    done = asyncio.run(tab.replace_tab(Broker(roster(), roster()), present=tab.workspace_endpoints,
                                       url=tab.replacement_url("https://workflowy.com/#/x")))
    assert done["outcome"] == "opened" and attempt == [("Default", tab.WORKFLOWY_URL)]


# ---------------------------------------------------------------------------------------------- the engine's attempt

@pytest.fixture
def attempt(monkeypatch, tmp_path):
    """replace_tab on the invented profile; each open_tab call is recorded with its URL, and none launches."""
    profile(tmp_path)
    launches = []
    monkeypatch.setattr(tab, "chrome_roots", lambda: [tmp_path])
    monkeypatch.setattr(tab, "open_tab", lambda p, url=tab.WORKFLOWY_URL: launches.append((p.directory, url)))
    return launches


def replace(broker, url=WORKSPACE):
    return asyncio.run(tab.replace_tab(broker, present=standin, url=url))


@pytest.mark.parametrize("pages", [[], STRAYS], ids=["no endpoints", "only stray pages"])
def test_no_workspace_tab_gets_exactly_one_launch_at_the_route_and_no_registration_wait(attempt, pages):
    broker = Broker(roster(*pages), roster(*pages))
    done = replace(broker)
    assert done["outcome"] == "opened" and attempt == [("Default", WORKSPACE)]
    assert done["profile"].directory == "Default" and done["connections"] == {"chrome-personal"}
    assert len(broker.calls) == 2                         # the read and the recheck; registration is the next look's


def test_a_registered_workspace_tab_opens_nothing_and_reads_no_profile(monkeypatch):
    monkeypatch.setattr(tab, "chrome_roots", lambda: pytest.fail("must not inspect profiles"))
    monkeypatch.setattr(tab, "open_tab", lambda *a, **k: pytest.fail("must not launch"))
    assert replace(Broker(roster(*STRAYS, WORKSPACE))) == {"outcome": "present"}


def test_a_workspace_tab_back_by_the_recheck_wins(attempt):
    done = replace(Broker(roster(*STRAYS), roster(*STRAYS, WORKSPACE)))
    assert done["outcome"] == "returned" and done["profile"].directory == "Default" and attempt == []


@pytest.mark.parametrize("reply", [{"success": False}, {"success": True, "endpoints": []}, OSError("offline")])
def test_an_unreadable_broker_never_launches(attempt, reply):
    with pytest.raises((ValueError, OSError)):
        replace(Broker(reply))
    with pytest.raises((ValueError, OSError)):
        replace(Broker(roster(*STRAYS), reply))                # the recheck unreadable: nothing opened either
    assert attempt == []


def test_a_failed_launch_is_its_one_attempt_spent_and_keeps_the_launchers_words(attempt, monkeypatch):
    calls = []

    def fails(p, url=tab.WORKFLOWY_URL):
        calls.append(url)
        raise RuntimeError(f"one Chrome launch attempted in {p.directory}; dispatcher failed, outcome unknown; no retry")
    monkeypatch.setattr(tab, "open_tab", fails)
    with pytest.raises(tab.LaunchFailed, match="^one Chrome launch attempted in Default; dispatcher failed") as raised:
        replace(Broker(roster(*STRAYS), roster(*STRAYS)))
    assert calls == [WORKSPACE] and raised.value.profile.directory == "Default"
    assert isinstance(raised.value, RuntimeError)          # recover's caller and main see what they saw before


def test_the_managers_recover_is_unchanged_any_endpoint_counts_and_it_opens_the_plain_home_page(recovery):
    assert "already connected; opened nothing" in asyncio.run(tab.recover(Broker(roster(*STRAYS))))
    result = asyncio.run(tab.recover(Broker(roster(), roster(), status(endpoints=True))))
    assert "broker endpoint registered" in result and recovery == [("Default", tab.WORKFLOWY_URL)]


def test_launch_opens_the_requested_route_as_its_one_url(monkeypatch):
    calls = []
    monkeypatch.setattr(Path, "is_file", lambda p: str(p) == "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe")
    monkeypatch.setattr(tab.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    route = "https://workflowy.com/a/requested/route"
    tab.open_tab(tab.Profile(Path("/mnt/c/Users/u/AppData/Local/Google/Chrome/User Data"), "Default", "P", "p@x"),
                 route)
    command = base64.b64decode(calls[0][-1]).decode("utf-16-le")
    assert command.count(route) == command.count("--new-tab") == command.count("https://") == 1


def test_main_success_prints_one_line(monkeypatch, capsys):
    class Client:
        async def __aenter__(self):
            self._http = SimpleNamespace(timeout=3600, sock=None)
            return self

        async def __aexit__(self, *args):
            pass

    async def recover(wf, **kwargs):
        assert kwargs == {"check": True}
        return "Read-only check completed; opened nothing."

    monkeypatch.setattr(tab, "WorkflowyHTTP", Client)
    monkeypatch.setattr(tab, "recover", recover)
    monkeypatch.setattr(tab.sys, "argv", ["oc_workflowy_tab.py", "--check"])
    assert tab.main() == 0
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 1 and not output.err


def test_open_tab_resolves_canonical_powershell_and_omits_wsl_interop_under_systemd_path(monkeypatch):
    canonical_ps = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    chrome = "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
    monkeypatch.setenv("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/snap/bin")
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(Path, "is_file", lambda p: str(p) in {chrome, canonical_ps})

    calls = []
    monkeypatch.setattr(tab.subprocess, "run", lambda argv, **kwargs: calls.append((list(argv), dict(kwargs))))
    tab.open_tab(tab.Profile(Path("/mnt/c/Users/test user/AppData/Local/Google/Chrome/User Data"),
                             "Profile 2", "Personal", "personal@example.net"))

    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[:4] == [canonical_ps, "-NoProfile", "-NonInteractive", "-EncodedCommand"]
    assert kwargs.get("stdin") is subprocess.DEVNULL
    assert kwargs.get("check") is True and "timeout" not in kwargs
    assert "WSL_INTEROP" not in kwargs["env"]


def test_open_tab_strips_hostile_ambient_interop_never_scans_run_wsl_and_fails_closed(monkeypatch, tmp_path):
    """Revision 2: remove _resolve_wsl_interop, strip hostile ambient WSL_INTEROP, never glob /run/WSL, fail closed."""
    assert not hasattr(tab, "_resolve_wsl_interop")
    src = inspect.getsource(tab)
    assert "_resolve_wsl_interop" not in src
    assert "*_interop" not in src
    assert "/run/WSL" not in src

    canonical_ps = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    chrome = "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
    test_profile = tab.Profile(
        Path("/mnt/c/Users/test user/AppData/Local/Google/Chrome/User Data"),
        "Profile 2",
        "Personal",
        "personal@example.net",
    )
    real_is_file = Path.is_file
    monkeypatch.setenv("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/snap/bin")
    monkeypatch.setattr(
        Path,
        "is_file",
        lambda p: True if str(p) in {chrome, canonical_ps} else real_is_file(p),
    )

    calls = []
    monkeypatch.setattr(tab.subprocess, "run", lambda argv, **kwargs: calls.append((list(argv), dict(kwargs))))

    # 1. Hostile ambient WSL_INTEROP: stripped from child env; os.environ stays unmutated.
    hostile = tmp_path / "hostile_interop"
    hostile.write_text("", encoding="utf-8")
    monkeypatch.setenv("WSL_INTEROP", str(hostile))
    tab.open_tab(test_profile)
    assert len(calls) == 1
    assert "WSL_INTEROP" not in calls[-1][1]["env"]
    assert os.environ["WSL_INTEROP"] == str(hostile)

    # 2. Absence of canonical owner (/run/WSL/1_interop absent) with foreign socket present: zero glob, zero injection.
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    real_is_dir = Path.is_dir
    real_exists = Path.exists
    real_glob = Path.glob
    glob_calls = []

    def _spy_glob(p, pattern):
        glob_calls.append((str(p), pattern))
        if str(p) == "/run/WSL":
            return [Path("/run/WSL/999_interop")]
        return real_glob(p, pattern)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "is_dir", lambda p: True if str(p) == "/run/WSL" else real_is_dir(p))
        mp.setattr(
            Path,
            "exists",
            lambda p: (
                False
                if str(p) == "/run/WSL/1_interop"
                else (True if str(p) == "/run/WSL/999_interop" else real_exists(p))
            ),
        )
        mp.setattr(Path, "glob", _spy_glob)
        tab.open_tab(test_profile)
    assert glob_calls == []
    assert "WSL_INTEROP" not in calls[-1][1]["env"]

    # 3. Honest fail-closed propagation on interop unavailability: open_tab -> RuntimeError, replace_tab -> LaunchFailed.
    monkeypatch.setattr(tab, "chrome_roots", lambda: [test_profile.root])
    monkeypatch.setattr(tab, "resolve_profile", lambda _roots: test_profile)
    for exc in (
        subprocess.CalledProcessError(
            1,
            [canonical_ps],
            output="",
            stderr="UtilConnectUnix: /run/WSL/1_interop: No such file or directory",
        ),
        OSError(errno.ENOEXEC, "Exec format error"),
    ):
        def _raise_interop(_argv, _exc=exc, **_kwargs):
            raise _exc

        monkeypatch.setattr(tab.subprocess, "run", _raise_interop)
        with pytest.raises(RuntimeError, match="dispatcher failed, outcome unknown; no retry"):
            tab.open_tab(test_profile)
        with pytest.raises(tab.LaunchFailed, match="dispatcher failed, outcome unknown; no retry") as raised:
            asyncio.run(tab.replace_tab(Broker(status(), status())))
        assert raised.value.profile == test_profile
