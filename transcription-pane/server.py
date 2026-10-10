#!/usr/bin/env python3
"""Transcription pane server: serves the pane, relays which session CodeNomad has open, and proxies OpenCode.

Runs in WSL on 127.0.0.1:9911; Windows reaches it through WSL's localhost forwarding, like CodeNomad (9899).
Open http://127.0.0.1:9911 in a Chrome split view beside CodeNomad.

  GET  /                          the pane (static/)
  ANY  /oc/<path>                 proxied to the OpenCode service with its Basic auth added (the password never
                                  reaches the page); e.g. /oc/api/session, /oc/api/session/<sid>/prompt
  POST /api/active-session        ordered session/model/thinking observations from the CodeNomad watcher, text/plain
                                  (a "simple" request, so no CORS preflight)
  GET  /api/active-session        latest report, selection revision and freshness (memory only)
  POST /api/send                  pane-only JSON Send: validate/switch thinking before prompt; never switch for queue
"""
from __future__ import annotations

import json
import mimetypes
import pathlib
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
STATIC = HERE / "static"
sys.path.insert(0, str(HERE.parent / "scripts"))
from oc_client import OPENCODE_BASE, auth_header  # noqa: E402  (the one OpenCode client: base URL + password)

HOST, PORT = "127.0.0.1", 9911
_active: dict = {"sessionId": None, "title": None, "thinking": None, "ts": 0.0, "revision": 0, "watcherId": None}
_lock = threading.Lock()
_send_lock = threading.Lock()  # serialize pane sends, never block incoming watcher reports
_observation = (0, None, 0)
FRESH_SECONDS = 45


class SendError(Exception):
    pass


def active_report():
    with _lock:
        out = dict(_active)
    out["age_s"] = round(time.time() - out["ts"], 1) if out["ts"] else None
    return out


def accept_report(d):
    """Memory-only relay. Heartbeats do not change the selection revision."""
    global _observation
    if not isinstance(d, dict):
        raise ValueError("report must be an object")
    sid, title, thinking = d.get("sessionId"), d.get("title"), d.get("thinking")
    if sid is not None and (not isinstance(sid, str) or not sid.startswith("ses_") or len(sid) > 128):
        raise ValueError("invalid sessionId")
    if title is not None and (not isinstance(title, str) or len(title) > 4096):
        raise ValueError("invalid title")
    if thinking is not None:
        if not isinstance(thinking, dict) or "variant" not in thinking or any(
            not isinstance(thinking.get(k), str) or not thinking[k] or len(thinking[k]) > 256
            for k in ("providerID", "id")
        ) or (thinking["variant"] is not None and (
            not isinstance(thinking["variant"], str) or not thinking["variant"] or len(thinking["variant"]) > 128
        )):
            raise ValueError("invalid thinking selection (null variant means explicit Default)")
        thinking = {k: thinking[k] for k in ("providerID", "id", "variant")}
    wid, seq, observed = d.get("watcherId"), d.get("sequence"), d.get("observedAt")
    modern = wid is not None
    if modern and (not isinstance(wid, str) or not wid or len(wid) > 128 or
                   type(seq) is not int or seq < 1 or type(observed) is not int or
                   observed <= 0 or observed > (time.time() + 5) * 1000):
        raise ValueError("invalid watcher observation")
    with _lock:
        if modern:
            old_time, old_wid, old_seq = _observation
            if observed < old_time or (observed == old_time and (wid != old_wid or seq <= old_seq)):
                return False
            _observation = (observed, wid, seq)
        elif _observation[0]:
            return False  # an old extension cannot overwrite an ordered selection
        else:
            thinking = None  # legacy session-only reports never carry a level
        # If the visible pane disappears, retain the last-known target as stale,
        # but immediately invalidate its selection (not an implicit Default).
        selection = thinking if sid else None
        new_sid = sid or _active["sessionId"]
        if (_active["sessionId"], _active["thinking"], _active["watcherId"]) != (new_sid, selection, wid) or (not sid and _active["ts"]):
            _active["revision"] += 1
        _active.update(sessionId=new_sid, title=title if sid else _active["title"], thinking=selection,
                       watcherId=wid, ts=min(time.time(), observed / 1000) if modern and sid else time.time() if sid else 0)
    return True


def opencode_json(method, path, body=None):
    headers = {"Authorization": auth_header(), "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(OPENCODE_BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
            obj = json.loads(raw) if raw else None
            return obj.get("data") if isinstance(obj, dict) and "data" in obj else obj
    except urllib.error.HTTPError as e:
        raise SendError(f"OpenCode {method} {path}: HTTP {e.code}") from e
    except Exception as e:
        raise SendError(f"OpenCode unreachable or invalid response: {e}") from e


def model_identity(model):
    return (model.get("providerID"), model.get("id")) if isinstance(model, dict) else (None, None)


# @beacon[
#   id=opc-pane@send_prompt,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Validated Send bridge: fresh same-session/model watcher selection, catalog validation, awaited native switch and race rechecks before text prompt; queued/manual sends never switch.,
# ]
def send_prompt(d, request=opencode_json):
    if not isinstance(d, dict) or not isinstance(d.get("text"), str) or not d["text"].strip():
        raise SendError("nothing to send")
    sid = d.get("sessionId")
    if not isinstance(sid, str) or not sid.startswith("ses_") or len(sid) > 128:
        raise SendError("invalid sessionId")
    mode = d.get("targetMode")
    if mode not in ("follow", "manual") or d.get("delivery") not in (None, "queue"):
        raise SendError("invalid Send mode")
    path = "/api/session/" + quote(sid, safe="")

    def check_report():
        report = active_report()
        if mode == "follow" and (report["sessionId"] != sid or report["revision"] != d.get("watcherRevision")):
            raise SendError("CodeNomad target/selection changed; check the target and Send again")
        return report

    with _send_lock:
        report = check_report()
        queued = d.get("delivery") == "queue"
        thinking = report.get("thinking")
        fresh = report["age_s"] is not None and 0 <= report["age_s"] < FRESH_SECONDS
        applicable = mode == "follow" and fresh and thinking is not None and not queued
        note = "thinking unchanged (" + ("queued: selector not applied" if queued else
                 "manual target" if mode == "manual" else "watcher stale/unavailable" if not fresh else "selector unavailable") + ")"
        if applicable:
            current = request("GET", path)
            model = current.get("model") if isinstance(current, dict) else None
            if model_identity(model) != model_identity(thinking):
                raise SendError("CodeNomad selector model differs from the session; wait for it to settle and Send again")
            # Same native catalog that CodeNomad uses. Do not accept arbitrary strings,
            # scraped assistant labels, or a cached catalog from another model.
            directory = current.get("location", {}).get("directory")
            catalog_path = "/api/model" + ("?" + urlencode({"location[directory]": directory}) if directory else "")
            catalog = request("GET", catalog_path)
            matches = [m for m in catalog if model_identity(m) == model_identity(model)] if isinstance(catalog, list) else []
            if len(matches) != 1 or not isinstance(matches[0].get("variants"), list):
                raise SendError("cannot validate thinking selection against the model catalog")
            variant = thinking["variant"]
            if variant is not None and variant not in [v.get("id") for v in matches[0]["variants"] if isinstance(v, dict)]:
                raise SendError("thinking selection is not supported by the current model")
            desired = {"providerID": model["providerID"], "id": model["id"]}
            if variant is not None:
                desired["variant"] = variant

            def recheck(expected):
                latest = check_report()
                if latest["age_s"] is None or not 0 <= latest["age_s"] < FRESH_SECONDS:
                    raise SendError("thinking report expired; Send again after the watcher refreshes")
                session = request("GET", path)
                if not isinstance(session, dict) or session.get("model") != expected or session.get("location") != current.get("location"):
                    raise SendError("session model changed during Send; check it and Send again")
                active = request("GET", "/api/session/active")
                if not isinstance(active, dict):
                    raise SendError("cannot check whether the session is busy")
                if sid in active:
                    raise SendError("session became busy; Send again and confirm queue (thinking will not change)")
                latest = check_report()
                if latest["age_s"] is None or not 0 <= latest["age_s"] < FRESH_SECONDS:
                    raise SendError("thinking report expired; Send again after the watcher refreshes")

            recheck(model)
            if model != desired:
                try:
                    request("POST", path + "/model", {"model": desired})
                except Exception as e:
                    raise SendError(f"thinking switch failed; prompt NOT sent: {e}") from e
            recheck(desired)  # confirm acknowledged level; never prompt after a failed/no-op switch
            note = "thinking " + (variant if variant is not None else "Default")
        check_report()
        body = {"text": d["text"]}
        if queued:
            body.update(delivery="queue", resume=False)  # match CodeNomad; no level change during generation
        result = request("POST", path + "/prompt", body)
        return {"data": result, "thinking": note}


# @beacon[
#   id=opc-pane@Handler,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The pane server: static files, authenticated /oc proxy, ordered session/thinking relay and guarded /api/send bridge; credentials stay server-side.,
# ]
class Handler(BaseHTTPRequestHandler):
    server_version = "transcription-pane/0.1"

    def log_message(self, fmt, *args):  # quiet: only errors reach the log
        pass

    # ---- helpers
    def _send(self, code: int, body: bytes, ctype: str = "application/json", cors: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj, cors: bool = False):
        self._send(code, json.dumps(obj).encode("utf-8"), cors=cors)

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    # ---- OpenCode proxy
    def _proxy(self):
        path = self.path[len("/oc"):] or "/"
        data = self._body() if self.command in ("POST", "PUT", "PATCH") else None
        headers = {"Authorization": auth_header(), "Accept": self.headers.get("Accept") or "application/json"}
        if data is not None:
            headers["Content-Type"] = self.headers.get("Content-Type") or "application/json"
        req = urllib.request.Request(OPENCODE_BASE + path, data=data, method=self.command, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                self._send(resp.status, resp.read(), resp.headers.get("Content-Type") or "application/json")
        except urllib.error.HTTPError as e:
            self._send(e.code, e.read(), e.headers.get("Content-Type") or "application/json")
        except Exception as e:  # noqa: BLE001
            self._json(502, {"error": f"OpenCode unreachable: {e}"})

    # ---- routes
    def _route(self):
        if self.path == "/api/send":
            # Only the pane submits here, not the cross-origin watcher. No CORS
            # grant and no arbitrary browser-control/model mutation endpoint.
            if self.command != "POST":
                return self._json(405, {"error": "method not allowed"})
            if self.headers.get("Origin") not in (None, "http://127.0.0.1:9911", "http://localhost:9911") or self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
                return self._json(403, {"error": "pane JSON Send only"})
            try:
                return self._json(200, send_prompt(json.loads(self._body())))
            except (ValueError, SendError) as e:
                return self._json(409, {"error": str(e)})
            except Exception as e:
                return self._json(502, {"error": f"Send failed: {e}"})
        if self.path.startswith("/oc/"):
            return self._proxy()
        if self.path.startswith("/api/active-session"):
            if self.command == "POST":
                if self.headers.get("Origin") not in (None, "http://127.0.0.1:9899", "http://localhost:9899"):
                    return self._json(403, {"error": "CodeNomad watcher origin only"})
                try:
                    accept_report(json.loads(self._body() or b"{}"))
                except ValueError as e:
                    return self._json(400, {"error": str(e)}, cors=True)
                return self._json(200, {"ok": True}, cors=True)
            return self._json(200, active_report(), cors=True)
        if self.command != "GET":
            return self._json(405, {"error": "method not allowed"})
        rel = self.path.split("?", 1)[0].lstrip("/") or "index.html"
        f = (STATIC / rel).resolve()
        if STATIC not in f.parents or not f.is_file():
            return self._json(404, {"error": "not found"})
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype)

    def do_OPTIONS(self):
        if self.path == "/api/send":
            return self._json(403, {"error": "pane same-origin Send only"})
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _route


def main() -> int:
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"transcription pane on http://{HOST}:{PORT}  (OpenCode: {OPENCODE_BASE})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
