#!/usr/bin/env python3
"""Static file server for links Dan opens on his phone (tailnet only, via Tailscale Serve :8505).

Serves oc-scratch/opencode-companion/phone-links/ on 127.0.0.1:8505, read-only, no caching, with text MIME types for
Mermaid/JSON sources so the phone shows them instead of downloading; and every tracked HTML report at /r/‹ID›/,
resolved strictly per request from Room.report(ident).artifact_path and report_taxonomy.resolve_repo(repository).
Only a report's own folder is reachable under /r/: no program record is.

address(ident) is the one place a report's address is composed: the origin of config/pane-remote.json (its live
copy in ~/.config/opencode-companion/ when there is one) and this server's port.

Run by the system continuous_service unit oc-phone-links.service (`python3 -I`, which leaves this file's folder off
the import path: the script puts scripts/ first itself). That unit's tracked template is
scripts/systemd/oc-phone-links.service, launched through scripts/source_entry.sh; `--install-unit` installs it into
/etc/systemd/system through sudo -n systemctl.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
import urllib.parse

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from engine.room import Room  # noqa: E402
from engine.store import StaleBuildError, Store, StoreError  # noqa: E402
import oc_export  # noqa: E402 — after the path line above (the unit runs python -I)
from published_source import identity_from_file, stable_entry  # noqa: E402
import report_taxonomy  # noqa: E402

ROOT = "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/phone-links"
PORT = 8505
REMOTE_CONFIG = HERE.parent / "config" / "pane-remote.json"
LIVE_REMOTE_CONFIG = Path.home() / ".config" / "opencode-companion" / "pane-remote.json"
REPORT_PATH = re.compile(r"^/r/([^/]+)(/.*)?$")
UNIT = "oc-phone-links.service"
UNIT_DIR = Path("/etc/systemd/system")
TEMPLATE = HERE / "systemd" / UNIT


def address(ident: str) -> str:
    """The address of the report named `ident`: ‹origin›:‹PORT›/r/‹ident›/ (the origin from pane-remote.json)."""
    if not isinstance(ident, str) or not oc_export.ARTIFACT_IDENT.fullmatch(ident):
        raise ValueError(f"not a report identifier (six of A-Z0-9, or eight hex): {ident!r}")
    config = LIVE_REMOTE_CONFIG if LIVE_REMOTE_CONFIG.is_file() else REMOTE_CONFIG
    origin = json.loads(config.read_text(encoding="utf-8")).get("origin")
    if not isinstance(origin, str) or not origin.startswith("https://"):
        raise ValueError(f"{config} names no https origin")
    return f"{origin.rstrip('/')}:{PORT}/r/{ident}/"


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".mmd": "text/plain; charset=utf-8",
        ".json": "text/plain; charset=utf-8",
        ".jsonl": "text/plain; charset=utf-8",
        ".md": "text/plain; charset=utf-8",
        ".py": "text/plain; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".svg": "image/svg+xml",
    }

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):
        route = urllib.parse.urlsplit(self.path).path
        if route == "/r" or route.startswith("/r/"):
            return self.report_head(route)
        return super().send_head()

    def report_head(self, route: str):
        """/r/‹ID›/[path]: a file of that report's folder resolved strictly via Room.report(ident).artifact_path +
        report_taxonomy.resolve_repo; /r/‹ID› redirects to /r/‹ID›/; unknown identifiers, unrowed files, NULL paths,
        and escapes (.., symlinks) are 404; unavailable or stale store/repository returns 503."""
        match = REPORT_PATH.match(route)
        if not match or not oc_export.ARTIFACT_IDENT.fullmatch(match[1]):
            self.send_error(404, "No such report")
            return None
        ident = match[1]
        try:
            with Store.reader(raise_on_stale=True) as store:
                res = Room.over(store).report(f"[ap:{ident}]")
        except (StaleBuildError, StoreError, OSError) as error:
            self.send_error(503, f"engine store unavailable: {error}")
            return None
        if not res.get("ok"):
            code = res.get("code")
            if code in ("not_found", "invalid_argument"):
                self.send_error(404, "No such report")
            else:
                self.send_error(503, f"engine store unavailable: {code}")
            return None
        data = res.get("data") or {}
        artifact_path = data.get("artifact_path")
        if not artifact_path:
            self.send_error(404, "No such report")
            return None
        repo_name = data.get("repository") or report_taxonomy.DEFAULT_REPO
        try:
            repo_root = report_taxonomy.resolve_repo(repo_name)
        except (ValueError, OSError) as error:
            self.send_error(503, f"report repository unavailable: {error}")
            return None
        try:
            base = report_taxonomy.resolve_artifact_folder(repo_root, artifact_path)
        except ValueError:
            self.send_error(404, "No such report")
            return None
        if not base.is_dir():
            self.send_error(404, "No such report")
            return None
        if match[2] is None:
            return self.redirect(f"/r/{ident}/")
        try:
            target = (base / urllib.parse.unquote(match[2][1:])).resolve()
        except (OSError, ValueError):
            target = None
        if target is None or not target.is_relative_to(base):
            self.send_error(404, "No such file in this report")
            return None
        if target.is_dir():
            if not route.endswith("/"):
                return self.redirect(route + "/")
            target = target / "index.html"
        try:
            stream = open(target, "rb")
        except OSError:
            self.send_error(404, "No such file in this report")
            return None
        try:
            size = os.fstat(stream.fileno()).st_size
            self.send_response(200)
            self.send_header("Content-type", self.guess_type(str(target)))
            self.send_header("Content-Length", str(size))
            self.end_headers()
            return stream
        except Exception:
            stream.close()
            raise

    def redirect(self, location: str):
        self.send_response(301)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()
        return None


# @beacon[
#   id=phone-links@serve,
#   slice_labels=opc-export,opc-html-report,opc-runtime-code,
#   kind=ast,
#   comment=Runs the resident phone-links server on 127.0.0.1:8505 from its startup-bound published snapshot launched via source_entry.sh, logging startup source while resolving /r/<ID>/ report folders strictly per request via Store.reader -> Room.report(ident).artifact_path and report_taxonomy.resolve_repo (zero fallback).,
# ]
def serve(root: str = ROOT, port: int = PORT) -> None:
    """Serve until killed: the old files from `root`, the reports from nexus-data, the startup source said once."""
    source = identity_from_file(__file__)
    print("phone-links: " + (f"bound {str(source.get('commit') or '')[:8]} · {source.get('repository')} "
                             f"{source.get('branch')}" if source else
                             "a checkout, not a published snapshot (no bound commit to log)"), flush=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Handler, directory=root))
    server.serve_forever()


def render_unit(origin: str | Path = __file__, *, user: str | None = None, home: str | None = None) -> str:
    """The tracked system unit with canonical placeholders filled (@REPO@, @OC_SH@, @USER@, @HOME@), so every start
    re-enters source_entry.sh and binds published origin/main rather than this file's folder in a snapshot."""
    import pwd

    entry = pwd.getpwuid(os.getuid())
    eff_user = user or entry.pw_name
    eff_home = home or entry.pw_dir
    return (
        TEMPLATE.read_text(encoding="utf-8")
        .replace("@REPO@", str(stable_entry("", origin=origin)))
        .replace("@OC_SH@", str(stable_entry("scripts/oc.sh", origin=origin)))
        .replace("@USER@", eff_user)
        .replace("@HOME@", eff_home)
    )


def install_commands(unit_dir: Path = UNIT_DIR) -> list[list[str]]:
    """Commands `install_unit` runs through sudo -n: write unit, chmod 0644, daemon-reload, enable --now."""
    target = Path(unit_dir) / UNIT
    return [
        ["sudo", "-n", "tee", str(target)],
        ["sudo", "-n", "chmod", "0644", str(target)],
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "--now", UNIT],
    ]


def install_unit(
    unit_dir: Path | None = None,
    origin: str | Path = __file__,
    *,
    dry_run: bool = False,
    run: Any = None,
    user: str | None = None,
    home: str | None = None,
) -> int:
    """Install /etc/systemd/system/oc-phone-links.service via sudo -n systemctl (same pattern as oc_optimizer.install)."""
    eff_dir = Path(unit_dir) if unit_dir is not None else UNIT_DIR
    text = render_unit(origin, user=user, home=home)
    commands = install_commands(eff_dir)
    if dry_run:
        print(f"# {eff_dir / UNIT}\n{text}")
        print("would run:\n" + "\n".join("  " + " ".join(c) for c in commands))
        return 0
    runner = run or subprocess.run
    for command in commands:
        is_tee = len(command) >= 3 and command[2] == "tee"
        done = runner(command, input=text if is_tee else None, capture_output=True, text=True)
        if done.returncode != 0:
            print(
                f"❌ {' '.join(command)} failed (exit {done.returncode}): "
                f"{' '.join((done.stderr or done.stdout or '').split())[:300]}"
            )
            return 1
    print(f"✅ {UNIT} installed and enabled ({eff_dir / UNIT})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve the phone links, or install the system unit that does.")
    parser.add_argument(
        "--install-unit",
        action="store_true",
        help="install /etc/systemd/system/oc-phone-links.service through sudo -n systemctl",
    )
    parser.add_argument("--dry-run", action="store_true", help="with --install-unit, print the unit and commands only")
    args = parser.parse_args(argv)
    if args.install_unit:
        return install_unit(dry_run=args.dry_run)
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
