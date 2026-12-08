#!/usr/bin/env python3
"""Static file server for links Dan opens on his phone (tailnet only, via Tailscale Serve :8505).

Serves oc-scratch/opencode-companion/phone-links/ on 127.0.0.1:8505, read-only, no caching, with text MIME types for
Mermaid/JSON sources so the phone shows them instead of downloading; and every HTML report at /r/‹ID›/, from the
folder in nexus-data named by the report's own Anchor Point, wherever its program's folder has moved
(oc_export.artifact_dir). Only a report's own folder is reachable under /r/: no program record is.

address(ident) is the one place a report's address is composed: the origin of config/pane-remote.json (its live
copy in ~/.config/opencode-companion/ when there is one) and this server's port.

Run by the user unit oc-phone-links (`python3 -I`, which leaves this file's folder off the import path: the script
puts scripts/ first itself). That unit's tracked template is scripts/systemd/oc-phone-links.service, launched through
scripts/source_entry.sh; `--install-unit` writes it for this user.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import oc_export  # noqa: E402 — after the path line above (the unit runs python -I)
from published_source import identity_from_file, stable_entry  # noqa: E402

ROOT = "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/phone-links"
PORT = 8505
REMOTE_CONFIG = HERE.parent / "config" / "pane-remote.json"
LIVE_REMOTE_CONFIG = Path.home() / ".config" / "opencode-companion" / "pane-remote.json"
REPORT_PATH = re.compile(r"^/r/([^/]+)(/.*)?$")
UNIT = "oc-phone-links.service"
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
        """/r/‹ID›/[path]: a file of that report's folder (its index.html for a folder); /r/‹ID› redirects to /r/‹ID›/;
        anything else under /r/, an unknown identifier, and a path that leaves the folder (.., a symlink) are 404."""
        match = REPORT_PATH.match(route)
        if not match or not oc_export.ARTIFACT_IDENT.fullmatch(match[1]):
            self.send_error(404, "No such report")
            return None
        try:
            folder = oc_export.artifact_dir(oc_export.load_settings().repository, match[1])
        except (OSError, ValueError, RuntimeError) as error:
            self.send_error(503, f"nexus-data is not available: {error}")
            return None
        if folder is None:
            self.send_error(404, "No such report")
            return None
        if match[2] is None:
            return self.redirect(f"/r/{match[1]}/")
        try:
            base = folder.resolve()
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
#   comment=Runs the resident phone-links server on 127.0.0.1:8505 from its startup-bound published snapshot launched via source_entry.sh, logging startup source while resolving /r/<ID>/ report folders per request from the configured nexus-data repository (~/nexus-data on Linux ext4 after S10.5).,
# ]
def serve(root: str = ROOT, port: int = PORT) -> None:
    """Serve until killed: the old files from `root`, the reports from nexus-data, the startup source said once."""
    source = identity_from_file(__file__)
    print("phone-links: " + (f"bound {str(source.get('commit') or '')[:8]} · {source.get('repository')} "
                             f"{source.get('branch')}" if source else
                             "a checkout, not a published snapshot (no bound commit to log)"), flush=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Handler, directory=root))
    server.serve_forever()


def render_unit(origin: str | Path = __file__) -> str:
    """The tracked user unit with its one placeholder filled: the canonical checkout, so every service start re-enters
    source_entry.sh and binds published origin/main rather than this file's folder in a snapshot."""
    return TEMPLATE.read_text(encoding="utf-8").replace("@REPO@", str(stable_entry("", origin=origin)))


def install_unit(unit_dir: Path | None = None, origin: str | Path = __file__) -> Path:
    """Write ~/.config/systemd/user/oc-phone-links.service from the tracked template, changed only when its bytes
    changed; reloading and restarting the unit stay the operator's next step, never this install's."""
    target = (Path(unit_dir) if unit_dir is not None else Path.home() / ".config" / "systemd" / "user") / UNIT
    target.parent.mkdir(parents=True, exist_ok=True)
    text = render_unit(origin)
    current = target.read_text(encoding="utf-8") if target.is_file() else None
    if current != text:
        target.write_text(text, encoding="utf-8")
        print(f"installed {target}")
    else:
        print(f"unchanged {target}")
    print("Next: systemctl --user daemon-reload && systemctl --user restart oc-phone-links "
          "(then /proc/‹MainPID›/cmdline names the bound snapshot's phone_links_server.py)")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve the phone links, or install the user unit that does.")
    parser.add_argument("--install-unit", action="store_true",
                        help="write ~/.config/systemd/user/oc-phone-links.service (reload and restart are yours)")
    args = parser.parse_args(argv)
    if args.install_unit:
        install_unit()
        return 0
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
