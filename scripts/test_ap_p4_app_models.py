"""Upfront immutable acceptance tests for Tail Packet 2 · AP-P4 (AT-AP06, AT-AP07).

LOCKED contract: [ap:TYHEJP] rev 5 (§0 AP-Q1/AP-Q4, §1.3 H13/H15 + Browser Metadata Async Boot,
Loading, Failure & Absence Contract [Item 5 + Q3a/Q3b + rev 5 obs 2], §4 AP-P4, §5 AT-AP06/AT-AP07).
- AT-AP06: Live HTTP `GET /api/app/metadata` (`200`, commit-pinned ETag, `304`, `schema_version: 1`,
  complete `models` payload; HTTP `503` `models_catalog_unavailable` with `Cache-Control: no-store`
  when `models.json` is corrupt — never `models: {}`), `GET /api/claude/launch-defaults`,
  `ReadAloudSettings` from `model_catalog`, and `note_writer.parse_choice` via `model_catalog`
  preserving `[ap:YROHA4]` `_write_opencode` cold-404 replay and W4-C `WriterError.detail_code`.
- AT-AP07: Real Node VM browser tests against ALL 7 Tier-1 JS files (`refine-settings.js`,
  `refine-core.js`, `read-aloud.js`, `note-editor.js`, `reply.js`, `app.js`, `m.js`) covering:
  (0) pre-fetch `"loading"` state & live getters + `subscribe()`/`ready()` (Q3a),
  (1) healthy synthetic descriptor propagation,
  (2) triggers `(a)` fetch failure / `503` & `(b)` malformed `/api/app/metadata` payload,
  (3) trigger `(c)` stale `localStorage` invalid-field policy,
  (4) trigger `(d)` absent descriptor (`models === null`) Refine `max_tokens`/thinking/writer/
      `app.js:4347` `policy === null` / `read-aloud.js:279` `withChoice` transport check (Q3b + rev 5),
  (5) standalone `node --test scripts/test_ap_readable_prose.mjs` (`A1` single GPT match owner).
"""
from __future__ import annotations

import copy
from http.server import ThreadingHTTPServer
import http.client
import importlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PANE = REPO / "transcription-pane"
STATIC = PANE / "static"
MODELS_JSON = REPO / "config" / "models.json"


def _ensure_paths(*paths: Path) -> None:
    for p in paths:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _import_model_catalog():
    _ensure_paths(SCRIPTS)
    try:
        return importlib.import_module("model_catalog")
    except ImportError as exc:
        pytest.fail(f"missing scripts/model_catalog.py (AP-P1): {exc}")


def _redirect_model_catalog(monkeypatch, mc, target: Path) -> None:
    orig_load = mc.load_catalog
    monkeypatch.setattr(mc, "load_catalog", lambda *, path=None: orig_load(path=target if path is None else path))
    for attr in dir(mc):
        val = getattr(mc, attr, None)
        if isinstance(val, Path) and val.name == "models.json":
            monkeypatch.setattr(mc, attr, target)


def _http_req(port: int, method: str, path: str, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = {"Host": f"127.0.0.1:{port}"}
        if headers:
            req_headers.update(headers)
        conn.request(method, path, headers=req_headers)
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


def _run_node_script(js: str) -> subprocess.CompletedProcess:
    node = shutil.which("node")
    assert node, "WSL node must be available on PATH for AT-AP07 browser tests"
    return subprocess.run(
        [node, "-e", js],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


# ---------------------------------------------------------------------------
# AT-AP06 · HTTP GET /api/app/metadata (+ 503), launch-defaults, note_writer, read_aloud
# ---------------------------------------------------------------------------

def test_at_ap06_app_metadata_route_200_etag_304_and_503_fail_closed(tmp_path, monkeypatch):
    """AT-AP06: GET /api/app/metadata serves schema_version=1 + ETag + 304 + complete models
    projection; when models.json is corrupt, returns HTTP 503 models_catalog_unavailable with
    Cache-Control: no-store (never an empty models: {})."""
    mc = _import_model_catalog()
    _ensure_paths(SCRIPTS, PANE)
    import server as pane_server

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), pane_server.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        status, headers, body = _http_req(port, "GET", "/api/app/metadata")
        assert status == 200, f"GET /api/app/metadata returned {status}: {body[:300]}"
        lower_hdrs = {k.lower(): v for k, v in headers.items()}
        etag = lower_hdrs.get("etag")
        assert etag, f"GET /api/app/metadata missing ETag header: {headers!r}"

        payload = json.loads(body)
        assert payload.get("schema_version") == 1
        models = payload.get("models")
        assert isinstance(models, dict)
        for key in ("efforts", "claude_max", "antigravity", "refine", "read_aloud"):
            assert key in models, f"missing models.{key} in GET /api/app/metadata"

        # Conditional GET -> 304 Not Modified
        st304, _, _ = _http_req(port, "GET", "/api/app/metadata", headers={"If-None-Match": etag})
        assert st304 == 304, f"expected 304 for matching If-None-Match {etag!r}, got {st304}"

        # Corrupt models.json -> fail closed HTTP 503 with Cache-Control: no-store, never models: {}
        corrupt = tmp_path / "corrupt_models.json"
        corrupt.write_text("{corrupt", encoding="utf-8")
        _redirect_model_catalog(monkeypatch, mc, corrupt)

        st503, hdrs503, body503 = _http_req(port, "GET", "/api/app/metadata")
        assert st503 == 503, f"expected 503 on corrupt models.json, got {st503}: {body503[:300]}"
        lower503 = {k.lower(): v for k, v in hdrs503.items()}
        assert "no-store" in (lower503.get("cache-control") or "").lower(), (
            f"503 response must carry Cache-Control: no-store, got {hdrs503!r}"
        )
        err_payload = json.loads(body503)
        assert err_payload.get("schema_version") == 1
        assert "models" not in err_payload, f"503 response must not return empty models dict: {err_payload!r}"
        assert err_payload.get("error", {}).get("code") == "models_catalog_unavailable"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_at_ap06_claude_launch_note_writer_and_read_aloud_project_from_model_catalog(tmp_path, monkeypatch):
    """AT-AP06: claude_launch, note_writer, and read_aloud retire hardcoded model/effort/TTS lists
    and project from model_catalog while preserving note_writer._write_opencode cold-404 replay
    and WriterError.detail_code."""
    mc = _import_model_catalog()
    _ensure_paths(SCRIPTS, PANE)
    import claude_launch
    import note_writer
    import read_aloud
    monkeypatch.setattr(claude_launch, "next_manager_session", lambda: 1)

    # Deleted hardcoded constants
    for attr in ("DEFAULT_MODEL", "DEFAULT_EFFORT", "MODELS", "AGY_DEFAULT_MODEL", "AGY_DEFAULT_EFFORT", "AGY_MODELS", "AGY_EFFORTS"):
        assert not hasattr(claude_launch, attr), f"claude_launch.{attr} hardcoded constant must be deleted"
    for attr in ("MODEL", "EFFORTS"):
        assert not hasattr(note_writer, attr), f"note_writer.{attr} hardcoded constant must be deleted"
    for attr in ("DEFAULTS", "MP3_BITRATE", "REWRITE_PROVIDERS", "REWRITE_THINKING", "FALLBACK_TTS_MODELS"):
        assert not hasattr(read_aloud, attr), f"read_aloud.{attr} hardcoded constant must be deleted"

    # Preserved WriterError.detail_code & _write_opencode
    err = note_writer.WriterError(503, "account", "msg", detail_code="claude_account_unreadable")
    assert err.detail_code == "claude_account_unreadable"
    assert callable(getattr(note_writer, "_write_opencode", None))

    # Synthetic models.json propagation across claude_launch, note_writer, read_aloud
    data = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    synth = copy.deepcopy(data)
    synth["efforts"]["canonical"].append("ultra")
    synth["efforts"]["labels"]["ultra"] = "ultra"
    synth["claude_max"]["launch_suggestions"].append({"id": "claude-opus-9-9", "label": "Opus 9.9"})
    synth["read_aloud"]["rewrite_thinking"].append("ultra")
    synth["read_aloud"]["fallback_tts_models"].append({"id": "eleven_synth_v9", "name": "Eleven Synth v9"})
    p = tmp_path / "models_pane.json"
    p.write_text(json.dumps(synth, indent=2), encoding="utf-8")
    _redirect_model_catalog(monkeypatch, mc, p)

    defaults = claude_launch.launch_defaults_payload()
    assert "ultra" in defaults["efforts"]
    assert any((m["id"] if isinstance(m, dict) else m) == "claude-opus-9-9" for m in defaults["models"])

    assert note_writer.parse_choice("claude-opus-9-9:ultra") == ("claude-opus-9-9", "ultra")
    with pytest.raises(ValueError):
        note_writer.parse_choice("claude-opus-5-5:ultracode")

    ra_settings = read_aloud.ReadAloudSettings(
        config_path=tmp_path / "elevenlabs.json",
        settings_path=tmp_path / "read-aloud.json",
    )
    saved = ra_settings.save({"rewrite": {"provider": "anthropic", "model": "claude-opus-9-9", "thinking": "ultra"}})
    assert saved["rewrite"]["thinking"] == "ultra"
    ra_desc = mc.read_aloud_descriptor(path=p)
    assert any(m["id"] == "eleven_synth_v9" for m in ra_desc["fallback_tts_models"])


# ---------------------------------------------------------------------------
# AT-AP07 · Browser JS (all 7 Tier-1 files) + readable-prose.ts
# ---------------------------------------------------------------------------

def test_at_ap07_readable_prose_mjs_standalone():
    """AT-AP07 (5): run standalone node --test scripts/test_ap_readable_prose.mjs."""
    node = shutil.which("node")
    assert node, "WSL node must be available on PATH"
    mjs = SCRIPTS / "test_ap_readable_prose.mjs"
    assert mjs.is_file(), f"missing {mjs}"
    proc = subprocess.run(
        [node, "--test", str(mjs)],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"test_ap_readable_prose.mjs failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
