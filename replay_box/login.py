"""The box's own ChatGPT login and its one refresher (contract [ap:N83ZMV] line 8; the Conductor's ruling [ap:JNLN0F]).

    bash replay_box/box.sh login [--timeout 1800]      Dan's one sign-in: prints the URL, waits, stores the grant
    bash replay_box/box.sh login --paste 'URL'         the redirect URL from the browser, if its page did not load
    bash replay_box/box.sh refresher [--once]          the ONLY thing that ever refreshes the box's grant

OpenCode 2.3.2 sends ChatGPT-plan requests to api.openai.com/v1 with its own "chatgpt-token-sharing" grant
(core/src/plugin/provider/chatgpt.ts). A fresh OpenCode registers a new user-owned client on its first sign-in, so
the box's grant is separate from Dan's live one: refreshing it rotates nothing live. The sign-in runs in a login-only
OpenCode under bubblewrap, whose home is a private kit folder (it cannot read or write the live OpenCode's files or
service) and whose config is empty (no MCP server, no external plugin). Its callback listens on WSL's loopback, which Windows
forwards, so the browser's redirect lands. The grant is then kept in kit/secrets/box-chatgpt.json and the login home
is deleted.

Tokens live one hour. Boxes never refresh: each box's OpenCode holds a copy with its refresh blocked and a far
expiry, and the box's payload proxy sends the refresher's current token (kit/secrets/box-chatgpt-access) on every
request, so a long run never dies at the hour mark. The refresher holds an exclusive lock, so two can never race the
grant's rotating refresh token.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from replay_box.common import HOME, KIT, OpenCodeAPI, private_dir, read_json, write_json, write_private

GRANT = KIT / "secrets/box-chatgpt.json"
BEARER = KIT / "secrets/box-chatgpt-access"
LOCK = KIT / "secrets/refresher.lock"
LOG = KIT / "secrets/refresher.log"
LOGIN = KIT / "login"
PASTE = LOGIN / "paste.txt"
LOGIN_PORT = 4196
AGENT_HOME = Path("/home/daniel347x")
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
RESOURCE = "https://api.openai.com/v1"
USER_AGENT = "opencode/latest/2.3.2/opencode"    # App.useragent: opencode/<channel>/<version>/<name>
REFRESH_WHEN_LEFT_S = 25 * 60
METHOD = "chatgpt-token-sharing"


def _log(line: str) -> None:
    private_dir(LOG.parent)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S %Z ") + line + "\n")


def _exp(token: str) -> int | None:
    try:
        return int(json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))["exp"])
    except (ValueError, KeyError, IndexError):
        return None


def grant_state() -> dict:
    """What the box's grant is now, without a secret: present, minutes left, client."""
    if not GRANT.exists():
        return {"present": False}
    g = read_json(GRANT)
    left = (g["expires"] / 1000) - time.time()
    return {"present": True, "minutes_left": round(left / 60, 1), "client": (g.get("metadata") or {}).get("clientID"),
            "refreshed_at": g.get("refreshed_at")}


def _store(value: dict, source: str) -> None:
    value = {**value, "refreshed_at": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "source": source}
    write_json(GRANT, value)
    write_private(BEARER, value["access"] + "\n")


def _refresh(g: dict) -> dict:
    """One refresh exactly as OpenCode's own (chatgpt.ts refresh): the grant's client, its refresh token, the resource."""
    meta = g.get("metadata") or {}
    body = urllib.parse.urlencode({"grant_type": "refresh_token", "client_id": meta["clientID"],
                                   "refresh_token": g["refresh"], "resource": RESOURCE}).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        tokens = json.loads(r.read())
    scopes = (tokens.get("scope") or "").split() or meta.get("scopes") or []
    return {**g, "access": tokens["access_token"], "refresh": tokens.get("refresh_token") or g["refresh"],
            "expires": int((time.time() + int(tokens.get("expires_in") or 3600)) * 1000),
            "metadata": {**meta, "scopes": scopes}}


# @beacon[
#   id=oc-replay-box@login.ensure_fresh,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Refreshes the box's own ChatGPT grant under the refresher's exclusive lock when under 25 minutes remain; the only code that ever refreshes it, so boxes never race the rotating refresh token.,
# ]
def ensure_fresh(min_left_s: int = REFRESH_WHEN_LEFT_S, *, wait_lock: bool = True) -> dict:
    """Refresh the box's grant if it has less than `min_left_s` left. Only ever under the exclusive lock."""
    if not GRANT.exists():
        raise SystemExit("no box ChatGPT grant yet: run `bash replay_box/box.sh login` (Dan's one sign-in)")
    private_dir(LOCK.parent)
    with open(LOCK, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if wait_lock else fcntl.LOCK_EX | fcntl.LOCK_NB)
        g = read_json(GRANT)
        left = g["expires"] / 1000 - time.time()
        if left >= min_left_s:
            if not BEARER.exists():
                write_private(BEARER, g["access"] + "\n")
            return grant_state()
        try:
            _store(_refresh(g), "refresher")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            _log(f"refresh FAILED {e.code}: {detail}")
            raise SystemExit(f"box grant refresh failed ({e.code}): {detail}")
        state = grant_state()
        _log(f"refreshed: {state['minutes_left']} min left")
        return state


def refresher(once: bool) -> int:
    """Keep the box's grant fresh while runs go: every minute, refresh when under 25 minutes remain."""
    private_dir(LOCK.parent)
    probe = open(LOCK, "a+")
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another refresher holds the lock: this one exits (one refresher only)")
        return 0
    fcntl.flock(probe, fcntl.LOCK_UN)
    _log("refresher started")
    while True:
        try:
            print(json.dumps(ensure_fresh()), flush=True)
        except SystemExit as e:
            print(str(e), flush=True)
            if once:
                return 1
        if once:
            return 0
        time.sleep(60)


# --- the sign-in -----------------------------------------------------------------------------------------------
SCRATCH_ROOT = "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/"


def _remove(path: Path) -> None:
    """Delete one of the sign-in's own folders, and only inside oc-scratch (never a live login or credential home)."""
    real = os.path.realpath(path)
    if not real.startswith(SCRATCH_ROOT + "opencode-companion/ab-replay/kit/login"):
        raise SystemExit(f"refusing to delete {real}: not the box's own login folder in oc-scratch")
    shutil.rmtree(real, ignore_errors=True)


def _login_home() -> Path:
    if LOGIN.exists():
        _remove(LOGIN)
    home = private_dir(LOGIN / "home")
    cfg = private_dir(home / ".config/opencode")
    write_json(cfg / "service.json", {"hostname": "127.0.0.1", "port": LOGIN_PORT,
                                      "password": secrets.token_urlsafe(32)})
    write_private(cfg / "opencode.json", "{}\n")     # no MCP server, no external plugin; the built-in ChatGPT method
    for sub in (".local/share", ".local/state", ".cache"):
        private_dir(home / sub)
    return home


def _login_server(home: Path) -> subprocess.Popen:
    """A login-only OpenCode under bubblewrap: its own home, no MCP, no plugin, WSL's own network (for the callback)."""
    argv = ["bwrap", "--unshare-user", "--uid", "1000", "--gid", "1000", "--unshare-ipc", "--unshare-pid",
            "--die-with-parent", "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib",
            "/lib", "--symlink", "usr/lib64", "/lib64", "--ro-bind", "/etc", "/etc", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp", "--tmpfs", "/run", "--bind", str(home), str(AGENT_HOME),
            "--ro-bind", str(HOME / ".opencode/bin"), str(AGENT_HOME / ".opencode/bin")]
    resolv = os.path.realpath("/etc/resolv.conf")
    if resolv != "/etc/resolv.conf":
        argv += ["--ro-bind", resolv, resolv]
    argv += ["--clearenv", "--setenv", "HOME", str(AGENT_HOME), "--setenv", "PATH", "/usr/bin:/bin",
             "--setenv", "LANG", "C.UTF-8", "--chdir", str(AGENT_HOME), "--",
             str(AGENT_HOME / ".opencode/bin/opencode"), "serve", "--service"]
    log = open(LOGIN / "opencode.log", "a", encoding="utf-8")
    return subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


# @beacon[
#   id=oc-replay-box@login.sign_in,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Dan's one sign-in for the box's own ChatGPT grant: a login-only OpenCode under bwrap (private home, no MCP, no plugin), its OAuth attempt URL printed, the callback or a pasted redirect, the new grant stored in the kit and the login home deleted.,
# ]
def sign_in(timeout_s: int) -> int:
    home = _login_home()
    password = read_json(home / ".config/opencode/service.json")["password"]
    proc = _login_server(home)
    api = OpenCodeAPI(f"http://127.0.0.1:{LOGIN_PORT}", password)
    try:
        end = time.time() + 120
        while time.time() < end:
            try:
                code, _ = api.call("GET", "/api/agent", timeout=10)
                if code == 200:
                    break
            except OSError:
                pass
            time.sleep(1)
        else:
            raise SystemExit("the login-only OpenCode did not start (see kit/login/opencode.log)")
        end = time.time() + 120          # the integration catalog loads a few seconds after the server answers
        while time.time() < end:
            _, integ = api.call("GET", "/api/integration", timeout=30)
            listed = integ.get("data", []) if isinstance(integ, dict) else []
            if any(i.get("id") == "openai" and any(m.get("id") == METHOD for m in i.get("methods") or [])
                   for i in listed):
                break
            time.sleep(2)
        else:
            raise SystemExit("the login-only OpenCode never listed ChatGPT's token-sharing sign-in")
        code, attempt = api.call("POST", "/api/integration/openai/connect/oauth", {"methodID": METHOD})
        if code >= 400:
            raise SystemExit(f"could not start the ChatGPT sign-in ({code}): {str(attempt)[:300]}")
        attempt = attempt.get("data", attempt)
        aid = attempt["attemptID"]
        expires = (attempt.get("time") or {}).get("expires")
        if expires:
            timeout_s = min(timeout_s, max(30, int(expires / 1000 - time.time())))
        print("\n🔑 Open this URL in your browser, sign in to ChatGPT, and allow token sharing:\n")
        print("   " + str(attempt.get("url")) + "\n", flush=True)
        print(f"   (waiting up to {timeout_s // 60} minutes; if the last page does not load, copy its address and run "
              f"`bash replay_box/box.sh login --paste 'URL'` in another shell)\n", flush=True)
        end = time.time() + timeout_s
        pasted = False
        while time.time() < end:
            if PASTE.exists() and not pasted:
                url = PASTE.read_text(encoding="utf-8").strip()
                pasted = True
                c, r = api.call("POST", f"/api/integration/openai/connect/oauth/{aid}/complete", {"code": url})
                print(f"   pasted redirect submitted ({c})", flush=True)
            c, status = api.call("GET", f"/api/integration/openai/connect/oauth/{aid}", timeout=30)
            status = status.get("data", status) if isinstance(status, dict) else {}
            state = status.get("status")
            if state in ("failed", "expired"):
                raise SystemExit(f"❌ sign-in {state}: {status.get('message') or ''}")
            if state == "complete":
                break
            time.sleep(2)
        else:
            raise SystemExit("⏱️ no sign-in within the wait; nothing was stored")
        creds = api.get("/api/credential")
        items = creds.get("data", creds) if isinstance(creds, dict) else creds
        mine = [c for c in items if c.get("integrationID") == "openai" and (c.get("value") or {}).get("methodID") == METHOD]
        if len(mine) != 1:
            raise SystemExit(f"expected one new ChatGPT credential in the login-only OpenCode, found {len(mine)}")
        value = dict(mine[0]["value"])
        _store({**value, "credential_id": mine[0]["id"], "label": mine[0].get("label")}, "sign-in")
        state = grant_state()
        _log(f"signed in: client {state['client']}, {state['minutes_left']} min left")
        print(f"✅ box ChatGPT login stored (client {state['client']}, token good for {state['minutes_left']} min; "
              f"the refresher keeps it fresh). Dan's live login was not touched.")
        return 0
    finally:
        try:
            os.killpg(proc.pid, 15)
            proc.wait(timeout=20)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        _remove(LOGIN / "home")   # the login-only OpenCode's own copy of the grant
        PASTE.unlink(missing_ok=True)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["refresher"]:
        return refresher(once="--once" in argv)
    ap = argparse.ArgumentParser(prog="box.sh login")
    ap.add_argument("--paste", help="the browser's redirect URL, when its page did not load")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--status", action="store_true", help="the grant's state, without a secret")
    a = ap.parse_args(argv)
    if a.status:
        print(json.dumps(grant_state()))
        return 0
    if a.paste:
        write_private(PASTE, a.paste.strip() + "\n")
        print("redirect handed to the waiting sign-in")
        return 0
    return sign_in(a.timeout)


if __name__ == "__main__":
    sys.exit(main())
