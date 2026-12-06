"""Real-boundary Manager App source-binding, immutable commit asset, and readback tests (§6.3, §9.3).

Uses real ThreadingHTTPServer, real materialized companion (C1/C2) and NEXUS (N1/N2)
snapshots via build_published_source_harness, real HTTP requests, real pane_quiet.py CLI,
and real Node execution of static/dictation.js — never touching live runtime or $HOME.
"""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import patch

import pytest

PANE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PANE_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(PANE_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import published_source  # noqa: E402
import server  # noqa: E402
from test_published_source_fixture import build_published_source_harness  # noqa: E402
from tools import pane_quiet  # noqa: E402


def _build_pane_snapshots(tmp_path: Path):
    """Materialize companion C1/C2 and NEXUS N1/N2 snapshots with real static/watcher/glimpse-cache files."""
    index_v1 = (
        '<!doctype html><html><head>'
        '<link rel="stylesheet" href="/m.css">'
        '<link rel="manifest" href="/m.webmanifest">'
        '<script src="app.js"></script>'
        '<script src="/tool-record-text.js"></script>'
        '</head><body><a href="/sessions">Sessions</a></body></html>'
    )
    glimpse_v1 = (
        '<!doctype html><html><head>'
        '<link rel="stylesheet" href="/nexus-md/katex/katex.min.css">'
        '<script src="/nexus-md/marked.min.js"></script>'
        '<script src="/glimpse.js"></script>'
        '</head><body><div id="assets" hidden></div></body></html>'
    )
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={
            "transcription-pane/static/index.html": index_v1,
            "transcription-pane/static/glimpse.html": glimpse_v1,
            "transcription-pane/static/app.js": "console.log('app-c1');\n",
            "transcription-pane/static/m.css": "body{color:#111}\n",
            "transcription-pane/static/m.webmanifest": '{"name":"pane-c1"}\n',
            "transcription-pane/static/glimpse.js": "console.log('glimpse-c1');\n",
            "transcription-pane/static/dictation-worklet.js": "/* worklet-c1 */\n",
            "chrome-extension/codenomad-session-watcher/tool-record-text.js": "/* watcher-c1 */\n",
            "chrome-extension/codenomad-session-watcher/tool-preview-core.js": "/* preview-c1 */\n",
        },
        extra_nexus_files={
            "workflowy-glimpse-cache/marked.min.js": "/* marked-n1 */\n",
            "workflowy-glimpse-cache/katex/katex.min.css": ".katex{content:'n1'}\n",
            "workflowy-glimpse-cache/katex/fonts/KaTeX_Main-Regular.woff2": b"woff2-n1-immutable",
        },
    )
    store = published_source.SourceStore(
        {
            "opencode-companion": harness.primary,
            "workflowy-nexus-mcp-tools": harness.nexus_primary,
        },
        root=harness.runtime_root,
    )
    c1 = store.materialize("opencode-companion", harness.initial_commit)
    n1 = store.materialize("workflowy-nexus-mcp-tools", harness.initial_nexus_commit)

    # Advance both repos to C2 / N2 and materialize C2 / N2 (while C1 / N1 stay retained on disk).
    c2_sha = harness.commit_and_push_from_worktree(
        {
            "transcription-pane/static/app.js": "console.log('app-c2');\n",
            "transcription-pane/static/dictation-worklet.js": "/* worklet-c2 */\n",
            "chrome-extension/codenomad-session-watcher/tool-record-text.js": "/* watcher-c2 */\n",
        },
        message="advance companion to c2",
    )
    n2_sha = harness.push_remote_only(
        {
            "workflowy-glimpse-cache/marked.min.js": "/* marked-n2 */\n",
            "workflowy-glimpse-cache/katex/fonts/KaTeX_Main-Regular.woff2": b"woff2-n2-immutable",
        },
        message="advance nexus to n2",
        nexus=True,
    )
    c2 = store.select_published("opencode-companion", refresh=True)
    n2 = store.select_published("workflowy-nexus-mcp-tools", refresh=True)
    assert c2.commit == c2_sha and n2.commit == n2_sha
    return harness, store, c1, c2, n1, n2


def _start_server(store, companion_source: dict, nexus_source: dict):
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.remote_origin_policy = server.RemoteOriginPolicy(None, None, None)
    httpd.source_store = store
    httpd.companion_source = companion_source
    httpd.nexus_source = nexus_source
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]


def _http_req(port: int, method: str, path: str, headers: dict[str, str] | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, headers=headers or {})
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


def test_html_stamps_meta_and_commit_urls(tmp_path: Path) -> None:
    _harness, store, _c1, c2, _n1, n2 = _build_pane_snapshots(tmp_path)
    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        status, _hdrs, body = _http_req(port, "GET", "/")
        assert status == 200
        html = body.decode("utf-8")
        assert f'<meta name="opc-companion-commit" content="{c2.commit}">' in html
        assert f'<meta name="opc-nexus-commit" content="{n2.commit}">' in html
        assert f'href="/src/companion/{c2.commit}/m.css"' in html
        assert f'href="/src/companion/{c2.commit}/m.webmanifest"' in html
        assert f'src="/src/companion/{c2.commit}/app.js"' in html
        assert f'src="/src/companion/{c2.commit}/tool-record-text.js"' in html
        assert '<a href="/sessions">' in html

        status_g, _hdrs_g, body_g = _http_req(port, "GET", "/glimpse.html")
        assert status_g == 200
        g_html = body_g.decode("utf-8")
        assert f'href="/src/nexus/{n2.commit}/katex/katex.min.css"' in g_html
        assert f'src="/src/nexus/{n2.commit}/marked.min.js"' in g_html
        assert f'src="/src/companion/{c2.commit}/glimpse.js"' in g_html
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_companion_and_nexus_commit_assets_200(tmp_path: Path) -> None:
    _harness, store, _c1, c2, _n1, n2 = _build_pane_snapshots(tmp_path)
    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        st1, hdr1, b1 = _http_req(port, "GET", f"/src/companion/{c2.commit}/app.js")
        assert st1 == 200 and b"app-c2" in b1
        assert hdr1.get("Cache-Control") == server.IMMUTABLE_CACHE_CONTROL

        st_w, _hw, bw = _http_req(port, "GET", f"/src/companion/{c2.commit}/tool-record-text.js")
        assert st_w == 200 and b"watcher-c2" in bw

        st_m, hm, bm = _http_req(port, "GET", f"/src/companion/{c2.commit}/m.webmanifest")
        assert st_m == 200 and b"pane-c1" in bm
        assert "manifest+json" in hm.get("Content-Type", "")

        st2, hdr2, b2 = _http_req(port, "GET", f"/src/nexus/{n2.commit}/marked.min.js")
        assert st2 == 200 and b"marked-n2" in b2
        assert hdr2.get("Cache-Control") == server.IMMUTABLE_CACHE_CONTROL

        # Cross-origin preflight refused on /src/companion/ and /src/nexus/.
        st_opt_c, _, _ = _http_req(port, "OPTIONS", f"/src/companion/{c2.commit}/app.js", headers={"Origin": "https://evil.invalid"})
        st_opt_n, _, _ = _http_req(port, "OPTIONS", f"/src/nexus/{n2.commit}/marked.min.js", headers={"Origin": "https://evil.invalid"})
        assert st_opt_c == 403 and st_opt_n == 403
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_retained_prior_commit_lazy_worklet_and_katex_fonts_served_immutably(tmp_path: Path) -> None:
    """Server pinned to C2/N2 still serves retained materialized C1 worklet and N1 KaTeX fonts (never 409, never mixing C2/N2)."""
    _harness, store, c1, c2, n1, n2 = _build_pane_snapshots(tmp_path)
    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        # Retained C1 worklet returns exact C1 bytes, not C2 and not HTTP 409.
        st_c1, hdr_c1, body_c1 = _http_req(port, "GET", f"/src/companion/{c1.commit}/dictation-worklet.js")
        assert st_c1 == 200
        assert body_c1 == b"/* worklet-c1 */\n"
        assert hdr_c1.get("Cache-Control") == server.IMMUTABLE_CACHE_CONTROL

        # Current C2 worklet returns exact C2 bytes.
        st_c2, _, body_c2 = _http_req(port, "GET", f"/src/companion/{c2.commit}/dictation-worklet.js")
        assert st_c2 == 200 and body_c2 == b"/* worklet-c2 */\n"

        # Retained N1 KaTeX font returns exact N1 bytes, not N2.
        st_n1, hdr_n1, body_n1 = _http_req(port, "GET", f"/src/nexus/{n1.commit}/katex/fonts/KaTeX_Main-Regular.woff2")
        assert st_n1 == 200
        assert body_n1 == b"woff2-n1-immutable"
        assert hdr_n1.get("Cache-Control") == server.IMMUTABLE_CACHE_CONTROL

        st_n2, _, body_n2 = _http_req(port, "GET", f"/src/nexus/{n2.commit}/katex/fonts/KaTeX_Main-Regular.woff2")
        assert st_n2 == 200 and body_n2 == b"woff2-n2-immutable"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_unknown_or_unmaterialized_commit_returns_404(tmp_path: Path) -> None:
    """Unknown or unmaterialized commit returns HTTP 404 without invoking Git or materialization."""
    harness, store, _c1, c2, _n1, n2 = _build_pane_snapshots(tmp_path)
    # Create a real commit in Git that is NOT materialized in runtime_root.
    unmat_c = harness.commit_and_push_from_worktree(
        {"transcription-pane/static/app.js": "console.log('unmaterialized');\n"},
        message="unmaterialized commit",
    )
    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        with patch.object(store, "materialize", side_effect=AssertionError("HTTP must never materialize")), \
             patch.object(store, "select_published", side_effect=AssertionError("HTTP must never call Git")):
            for path in (
                "/src/companion/0000000000000000000000000000000000000000/app.js",
                f"/src/companion/{unmat_c}/app.js",
                "/src/companion/not-a-sha/app.js",
                "/src/nexus/0000000000000000000000000000000000000000/marked.min.js",
                "/src/nexus/local/marked.min.js",
            ):
                st, _, _ = _http_req(port, "GET", path)
                assert st == 404, f"expected 404 for {path}, got {st}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_unversioned_nexus_md_and_js_404(tmp_path: Path) -> None:
    _harness, store, _c1, c2, _n1, n2 = _build_pane_snapshots(tmp_path)
    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        for path in (
            "/nexus-md/marked.min.js",
            "/nexus-md/katex/katex.min.css",
            "/app.js",
            "/m.css",
            "/m.webmanifest",
            "/glimpse.js",
            "/tool-record-text.js",
            "/dictation-worklet.js",
        ):
            st, _, _ = _http_req(port, "GET", path)
            assert st == 404, f"removed unversioned route {path} returned {st}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_pane_quiet_reports_both_sources(tmp_path: Path) -> None:
    _harness, store, _c1, c2, _n1, n2 = _build_pane_snapshots(tmp_path)
    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        st, _, body = _http_req(port, "GET", "/api/pane-quiet")
        assert st == 200
        payload = json.loads(body.decode("utf-8"))
        assert "busy" in payload
        assert payload["companion_source"]["commit"] == c2.commit
        assert payload["nexus_source"]["commit"] == n2.commit
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_pane_quiet_ready_verifies_expected_commits(tmp_path: Path) -> None:
    _harness, store, c1, c2, _n1, n2 = _build_pane_snapshots(tmp_path)
    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        with patch.object(pane_quiet, "PANE", f"http://127.0.0.1:{port}"):
            assert pane_quiet.main(["--ready", "--expect-companion", c2.commit, "--expect-nexus", n2.commit]) == 0
            # Fast-fail timeout check for mismatched commit.
            ticks = iter([0.0, 0.5, 20.0])
            with patch.object(pane_quiet.time, "monotonic", side_effect=lambda: next(ticks, 20.0)), \
                 patch.object(pane_quiet.time, "sleep", lambda _s: None):
                assert pane_quiet.main(["--ready", "--expect-companion", c1.commit, "--expect-nexus", n2.commit]) == 1
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_dictation_worklet_uses_stamped_commit() -> None:
    """Real static/dictation.js reads <meta name='opc-companion-commit'> for its default audioWorklet URL."""
    dictation_js = PANE_DIR / "static" / "dictation.js"
    commit = "a" * 40
    script = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const code = fs.readFileSync({json.dumps(str(dictation_js))}, 'utf8');
async function probe(metaContent) {{
  const loadedUrls = [];
  const sandbox = {{
    console,
    setTimeout,
    clearTimeout,
    URL,
    Blob,
    Float32Array,
    Int16Array,
    Uint8Array,
    ArrayBuffer,
    DataView,
    Promise,
    globalThis: null,
    window: null,
    document: metaContent === undefined ? undefined : {{
      querySelector(sel) {{
        if (sel === 'meta[name="opc-companion-commit"]' && metaContent !== null) return {{ content: metaContent }};
        return null;
      }}
    }},
    navigator: {{
      mediaDevices: {{
        async getUserMedia() {{
          return {{ getTracks: () => [{{ stop() {{}} }}] }};
        }}
      }}
    }},
    AudioContext: class {{
      constructor() {{
        this.state = 'running';
        this.sampleRate = 16000;
        this.destination = {{}};
        this.audioWorklet = {{
          async addModule(u) {{ loadedUrls.push(u); }}
        }};
      }}
      async resume() {{}}
      async close() {{}}
      createMediaStreamSource() {{ return {{ connect() {{}}, disconnect() {{}} }}; }}
      createGain() {{ return {{ gain: {{ value: 0 }}, connect() {{}}, disconnect() {{}} }}; }}
    }},
    AudioWorkletNode: class {{
      constructor() {{ this.port = {{ onmessage: null, postMessage() {{}} }}; }}
      connect() {{}}
      disconnect() {{}}
    }},
    fetch: async () => ({{ ok: true, status: 200, json: async () => ({{ text: 'hi' }}) }}),
  }};
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  vm.runInNewContext(code, sandbox);
  const eng = sandbox.opcDictation.engine({{}});
  await eng.start();
  await eng.destroy();
  return loadedUrls;
}}
(async () => {{
  const withMeta = await probe({json.dumps(commit)});
  const noMeta = await probe(null);
  console.log(JSON.stringify({{ withMeta, noMeta }}));
}})().catch(err => {{ console.error(err); process.exit(1); }});
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False, timeout=15)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["withMeta"] == [f"/src/companion/{commit}/dictation-worklet.js"]
    assert data["noMeta"] == ["/dictation-worklet.js"]
