#!/usr/bin/env python3
"""Manager-only Workflowy tab recovery: oc.sh workflowy_tab [--check].

Read Chrome's profile records, never modify them. Open one plain Workflowy tab
in the unique enabled NEXUS, non-work profile only while the broker has no tabs.
--check does the same discovery without launching Chrome. No daemon restart.

The scheduled `oc-workflowy-tab.service` duty (`engine.windows_duties.workflowy_tab`)
makes the same one attempt (`replace_tab`) when Dan's workspace tab is gone. What counts
as that tab, and what a replacement opens, is the workspace seam below: the broker's
existing rule, so every registered page counts, stray pages included (Dan's accepted
limitation).
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

WORKFLOWY_URL = "https://workflowy.com/"
_CANONICAL_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
WorkflowyHTTP = None


@dataclass(frozen=True)
class Profile:
    root: Path
    directory: str
    name: str
    email: str


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"not a JSON object: {path}")
    return value


def chrome_roots() -> list[Path]:
    if os.name == "nt":
        return [Path(os.environ["LOCALAPPDATA"]) / "Google/Chrome/User Data"]
    # One directory level only; never walk the Windows user trees.
    return [p / "AppData/Local/Google/Chrome/User Data" for p in Path("/mnt/c/Users").iterdir()
            if (p / "AppData/Local/Google/Chrome/User Data/Local State").is_file()]


def disk_path(path: str, root: Path) -> Path:
    windows = PureWindowsPath(path)
    if windows.is_absolute():
        if os.name == "nt":
            return Path(path)
        return Path("/mnt") / windows.drive[0].lower() / Path(*windows.parts[1:])
    return root / Path(*windows.parts)


# @beacon[
#   id=oc-workflowy-tab@resolve_profile,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read Chrome Local State and both preference stores to find the unique enabled NEXUS profile; exclude sample.example identities and stop on ambiguous or unreadable profile evidence. Chrome records are never changed.,
# ]
def resolve_profile(roots: list[Path]) -> Profile:
    candidates = []
    for root in roots:
        profiles = read_json(root / "Local State").get("profile", {}).get("info_cache")
        if not isinstance(profiles, dict) or not profiles:
            raise ValueError(f"Chrome profile inventory unavailable: {root}")
        for directory, info in profiles.items():
            if directory in (".", "..") or "/" in directory or "\\" in directory:
                raise ValueError(f"invalid Chrome profile directory: {directory}")
            prefs = read_json(root / directory / "Preferences")
            secure_path = root / directory / "Secure Preferences"
            secure = read_json(secure_path) if secure_path.exists() else {}
            # Current Chrome keeps protected extension registrations in Secure Preferences.
            settings = {**prefs.get("extensions", {}).get("settings", {}),
                        **secure.get("extensions", {}).get("settings", {})}
            accounts = prefs.get("account_info", []) + secure.get("account_info", [])
            identity = [str(info.get(k, "")) for k in ("name", "user_name", "hosted_domain")]
            identity += [str(a.get(k, "")) for a in accounts for k in ("email", "hosted_domain")]
            if any("sample.example" in value.casefold() for value in identity):
                continue
            for extension_id, extension in settings.items():
                if extension.get("state", 1) != 1 or extension.get("disable_reasons"):
                    continue
                path = extension.get("path")
                if not path:
                    continue
                manifest_path = disk_path(path, root / directory / "Extensions") / "manifest.json"
                manifest = extension.get("manifest", {})
                if manifest_path.is_file():
                    manifest = read_json(manifest_path)
                if manifest.get("name") != "NEXUS for Workflowy":
                    continue
                if not manifest_path.is_file():
                    raise ValueError(f"NEXUS extension files unavailable in {directory} ({extension_id})")
                email = info.get("user_name") or next((a.get("email") for a in accounts if a.get("email")), "")
                if not email:
                    raise ValueError(f"NEXUS profile identity unclear: {directory}")
                candidates.append(Profile(root, directory, info.get("name", directory), email))
                break  # Multiple NEXUS registrations in one profile still mean one target profile.
    if len(candidates) != 1:
        names = ", ".join(f"{p.directory} ({p.email})" for p in candidates) or "none"
        raise ValueError(f"expected one enabled non-work NEXUS profile, found {len(candidates)}: {names}")
    return candidates[0]


def windows_path(path: Path) -> str:
    text = str(path)
    if os.name == "nt":
        return text
    match = re.fullmatch(r"/mnt/([a-z])/(.*)", text)
    if not match:
        raise ValueError(f"not a Windows path: {path}")
    return match[1].upper() + ":\\" + match[2].replace("/", "\\")


def _resolve_wsl_interop(env=None, *, run_wsl_dir: Path = Path("/run/WSL")) -> str | None:
    if os.name == "nt":
        return None
    eff = os.environ if env is None else env
    current = (eff.get("WSL_INTEROP") or "").strip()
    if current and Path(current).exists():
        return current
    try:
        if not run_wsl_dir.is_dir():
            return None
        preferred = run_wsl_dir / "1_interop"
        if preferred.exists():
            return str(preferred)
        candidates = sorted(p for p in run_wsl_dir.glob("*_interop") if p.exists())
        return str(candidates[0]) if candidates else None
    except OSError:
        return None


def _resolve_powershell(env=None) -> str:
    if os.name == "nt":
        return "powershell.exe"
    eff = os.environ if env is None else env
    if shutil.which("powershell.exe", path=eff.get("PATH")):
        return "powershell.exe"
    if Path(_CANONICAL_POWERSHELL).is_file():
        return _CANONICAL_POWERSHELL
    return "powershell.exe"


def open_tab(profile: Profile, url: str = WORKFLOWY_URL) -> None:
    """One explicit-profile Chrome launch of one new tab at ``url``; never retried, never a URL handed to Windows."""
    local_app = profile.root.parent.parent
    if os.name == "nt":
        choices = [Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe",
                   Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) / "Google/Chrome/Application/chrome.exe"]
    else:
        choices = [Path("/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"),
                   Path("/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe")]
    chrome = next((p for p in [*choices, local_app / "Chrome/Application/chrome.exe"] if p.is_file()), None)
    if chrome is None:
        raise ValueError("Chrome executable not found")
    args = [f"--user-data-dir={windows_path(profile.root)}", f"--profile-directory={profile.directory}",
            "--new-tab", url]
    # Start the explicit executable, never a URL or the default browser. ArgumentList is
    # one Windows-quoted string because PowerShell otherwise joins away argument boundaries.
    quote = lambda text: "'" + text.replace("'", "''") + "'"
    command = ("$ErrorActionPreference = 'Stop'; Start-Process -FilePath " + quote(windows_path(chrome))
               + " -ArgumentList " + quote(subprocess.list2cmdline(args)))
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    call_env = dict(os.environ)
    interop = _resolve_wsl_interop(call_env)
    if interop is not None:
        call_env["WSL_INTEROP"] = interop
    powershell = _resolve_powershell(call_env)
    try:
        subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                       stdin=subprocess.DEVNULL, check=True, capture_output=True, env=call_env)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"one Chrome launch attempted in {profile.directory}; dispatcher failed, outcome unknown; no retry") from error


async def broker_status(wf) -> dict:
    status = json.loads(await wf.call("system", "broker.status", {}))
    if status.get("success") is not True or not isinstance(status.get("endpoints"), list):
        raise ValueError("broker status unavailable; no tab opened")
    connections = status.get("browser_connections")
    if not isinstance(connections, list) or any(type(c.get("endpoint_count")) is not int for c in connections):
        raise ValueError("broker browser roster unavailable; no tab opened")
    return status


def has_tabs(status: dict) -> bool:
    return bool(status["endpoints"] or any(c["endpoint_count"] for c in status["browser_connections"]))


# ---------------------------------------------------------------------------------------------- the workspace seam
# Which registered pages count as Dan's Workflowy workspace tab, and what a replacement opens: answered here and only
# here. It keeps the broker's existing rule, as has_tabs does: every registered page counts, and a replacement opens
# the plain home page. KNOWN, ACCEPTED LIMITATION (Dan, Manager-Session-359, decision [ap:BQXKNA]): while only stray
# pages (workflowy.com's home page, blog, status) are registered they count, so they hide a missing workspace tab and
# no replacement opens; the engine acts only when the broker lists no page at all. A real-tab rule belongs to the
# extension's own program; when one lands it replaces this seam alone. No URL, title, DOM, process or freshness test
# is made here.


# @beacon[
#   id=oc-workflowy-tab@workspace_endpoints,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=THE workspace seam: which broker endpoints count as Dan's Workflowy workspace tab, with replacement_url (what a replacement opens) beside it. oc-workflowy-tab.service (engine.windows_duties.workflowy_tab) asks only here. It keeps the broker's existing rule (every registered endpoint counts, as has_tabs; replacement at the plain home page). Dan's accepted limitation ([ap:BQXKNA]): stray pages alone count, hide a missing workspace tab and suppress the replacement; a real-tab rule from the extension's program would replace this seam alone.,
# ]
def workspace_endpoints(status: dict) -> list[dict]:
    """The broker endpoints that count as Dan's workspace tab, in roster order (the seam): every one, strays included."""
    return [e for e in status["endpoints"] if isinstance(e, dict)]


def replacement_url(seen=None) -> str:
    """What a replacement workspace tab opens (the seam). ``seen`` is the URL of the last endpoint that counted, kept
    for a definition that reopens it; the interim rule opens the plain home page, as recover does."""
    return WORKFLOWY_URL


class LaunchFailed(RuntimeError):
    """open_tab's one attempt was made and failed, its outcome possibly unknown: never repeated by its caller."""

    def __init__(self, message: str, profile: Profile | None = None):
        super().__init__(message)
        self.profile = profile


# @beacon[
#   id=oc-workflowy-tab@replace_tab,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=The one bounded tab attempt recover and oc-workflowy-tab.service (engine.windows_duties.workflowy_tab) share: read the broker; resolve the one enabled personal NEXUS profile; read it again so a returning tab wins; then exactly one open_tab at url (resolving canonical WSL powershell.exe and WSL_INTEROP when run under systemd). present decides what counts (recover any endpoint, workflowy_tab the workspace seam). Returns present, returned or opened with the profile and the open browser connections; never waits for registration. A broker or profile failure raises before any launch; a failed launch raises LaunchFailed. Never closes or changes a tab.,
# ]
async def replace_tab(wf, *, present=has_tabs, url: str = WORKFLOWY_URL) -> dict:
    """One attempt → {outcome: present | returned | opened, profile, connections (open browser connections before the
    launch), url}. ``present(status)`` says whether a tab that counts is registered."""
    if present(await broker_status(wf)):
        return {"outcome": "present"}
    profile = resolve_profile(chrome_roots())
    # Profile reads can take a moment; do not open a tab if one came back meanwhile.
    status = await broker_status(wf)
    if present(status):
        return {"outcome": "returned", "profile": profile}
    connections = {c["connection_id"] for c in status["browser_connections"] if c.get("ws_open")}
    try:
        open_tab(profile, url)  # One attempt, including when its outcome is unknown or registration fails.
    except Exception as error:
        raise LaunchFailed(" ".join(str(error).split()), profile) from error
    return {"outcome": "opened", "profile": profile, "connections": connections, "url": url}


# @beacon[
#   id=oc-workflowy-tab@recover,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Manager-only zero-endpoint recovery through replace_tab (any endpoint counts, the plain home URL): resolve one enabled personal NEXUS Chrome profile; recheck the broker before one explicit-profile launch; perform one broker_status readback with zero wall-clock deadline or sleep polling; never retry a launch or alter existing tabs. Check mode reads both broker and profile evidence without opening a tab.,
# ]
async def recover(wf, *, check: bool = False) -> str:
    if check:
        status = await broker_status(wf)
        profile = resolve_profile(chrome_roots())
        label = f"{profile.directory} ({profile.name}, {profile.email})"
        state = "Workflowy endpoint connected" if has_tabs(status) else "No Workflowy endpoint"
        return f"{state}; resolved Chrome {label}; check only, opened nothing."
    attempt = await replace_tab(wf)
    if attempt["outcome"] == "present":
        return "Workflowy tab already connected; opened nothing."
    if attempt["outcome"] == "returned":
        return "Workflowy tab reconnected during profile discovery; opened nothing."
    profile, connection_ids = attempt["profile"], attempt["connections"]
    label = f"{profile.directory} ({profile.name}, {profile.email})"
    try:
        status = await broker_status(wf)
    except Exception as error:
        raise RuntimeError(f"one tab launch attempted in Chrome {label}; registration check failed; do not retry blindly") from error
    if any(not connection_ids or e.get("connection_id") in connection_ids for e in status["endpoints"]):
        return f"Opened one Workflowy tab in Chrome {label}; broker endpoint registered."
    raise RuntimeError(
        f"one tab launch attempted in Chrome {label}; no matching broker endpoint on readback; no retry"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="read-only broker and profile check; open nothing")
    args = parser.parse_args()

    async def run():
        client_cls = WorkflowyHTTP
        if client_cls is None:
            from oc_common import WorkflowyHTTP as client_cls

        async with client_cls() as wf:
            return await recover(wf, check=args.check)

    try:
        print(asyncio.run(run()))
        return 0
    except Exception as error:
        print("Workflowy tab recovery failed: " + " ".join(str(error).split()), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
