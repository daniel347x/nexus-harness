#!/usr/bin/env python3
"""Static file server for links Dan opens on his phone (tailnet only, via Tailscale Serve :8505).

Serves oc-scratch/opencode-companion/phone-links/ on 127.0.0.1:8505, read-only, no caching, with text MIME types for
Mermaid/JSON sources so the phone shows them instead of downloading; and every HTML report at /r/‹ID›/, from the
folder in nexus-data named by the report's own Anchor Point, wherever its program's folder has moved
(oc_export.artifact_dir). Only a report's own folder is reachable under /r/: no program record is.

address(ident) is the one place a report's address is composed: the origin of config/pane-remote.json (its live
copy in ~/.config/opencode-companion/ when there is one) and this server's port.

Run by the user unit oc-phone-links (`python3 -I`, which leaves this file's folder off the import path: the script
puts scripts/ first itself).
"""
from __future__ import annotations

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

ROOT = "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/phone-links"
PORT = 8505
REMOTE_CONFIG = HERE.parent / "config" / "pane-remote.json"
LIVE_REMOTE_CONFIG = Path.home() / ".config" / "opencode-companion" / "pane-remote.json"
REPORT_PATH = re.compile(r"^/r/([^/]+)(/.*)?$")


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
#   slice_labels=opc-export,opc-html-report,
#   kind=ast,
#   comment=The phone-links server (user unit oc-phone-links, 127.0.0.1:8505 behind Tailscale Serve): everything under oc-scratch/…/phone-links at its old address, and /r/‹ID›/ from the report's own folder in nexus-data, found by its identifier at each request (oc_export.artifact_dir); contained in that folder, 404 for anything else under /r/. address(ident) composes every report's address from pane-remote.json's origin and this port.,
# ]
def serve(root: str = ROOT, port: int = PORT) -> None:
    """Serve until killed: the old files from `root`, the reports from nexus-data."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Handler, directory=root))
    server.serve_forever()


if __name__ == "__main__":
    serve()
