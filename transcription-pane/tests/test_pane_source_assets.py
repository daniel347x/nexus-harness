"""Real-boundary Manager App source-binding, immutable commit asset, and readback tests (§6.3, §9.3).

Uses real ThreadingHTTPServer, real materialized companion (C1/C2) and NEXUS (N1/N2)
snapshots via build_published_source_harness, real HTTP requests, real pane_quiet.py CLI,
and real Node execution of static/dictation.js — never touching live runtime or $HOME.
"""
from __future__ import annotations

import ast
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import types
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
    """Materialize companion C1/C2 and NEXUS N1/N2 snapshots with real static/glimpse-cache files."""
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
            "transcription-pane/static/tool-record-text.js": "/* tool-record-text-c1 */\n",
            "transcription-pane/static/tool-preview-core.js": "/* tool-preview-core-c1 */\n",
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
            "transcription-pane/static/tool-record-text.js": "/* tool-record-text-c2 */\n",
            "transcription-pane/static/tool-preview-core.js": "/* tool-preview-core-c2 */\n",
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

        st_w, hw, bw = _http_req(port, "GET", f"/src/companion/{c2.commit}/tool-record-text.js")
        assert st_w == 200 and b"tool-record-text-c2" in bw
        assert hw.get("Content-Type") == "text/javascript; charset=utf-8"

        st_p, hp, bp = _http_req(port, "GET", f"/src/companion/{c2.commit}/tool-preview-core.js")
        assert st_p == 200 and b"tool-preview-core-c2" in bp
        assert hp.get("Content-Type") == "text/javascript; charset=utf-8"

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


def test_pinned_v2_asset_comes_from_requested_snapshot(tmp_path: Path) -> None:
    """The V2 asset is the requested commit's manager-v2/static file, not a pane static file."""
    expected = b"/* snapshot-owned V2 stylesheet */\n.v2-mount{color:#123456}\n"
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"manager-v2/static/v2-widgets.css": expected},
    )
    store = published_source.SourceStore(
        {"opencode-companion": harness.primary, "workflowy-nexus-mcp-tools": harness.nexus_primary},
        root=harness.runtime_root,
    )
    companion = store.materialize("opencode-companion", harness.initial_commit)
    nexus = store.materialize("workflowy-nexus-mcp-tools", harness.initial_nexus_commit)
    httpd, port = _start_server(store, companion.to_dict(), nexus.to_dict())
    try:
        status, _headers, body = _http_req(
            port, "GET", f"/src/companion/{companion.commit}/v2/v2-widgets.css",
        )
        assert (status, body) == (200, expected)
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


def _create_off_main_commit(repo_path: Path, rel_path: str, content: str, message: str) -> str:
    """Create a real Git commit on a side branch NOT reachable from refs/remotes/origin/main."""
    side_wt = repo_path.parent / f"side-wt-{repo_path.name}"
    subprocess.run(
        ["git", "-C", str(repo_path), "worktree", "add", "--detach", str(side_wt), "refs/remotes/origin/main"],
        check=True,
        capture_output=True,
    )
    try:
        target = side_wt / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        subprocess.run(["git", "-C", str(side_wt), "add", rel_path], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(side_wt), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", message],
            check=True,
            capture_output=True,
        )
        sha = subprocess.run(
            ["git", "-C", str(side_wt), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        # Keep the commit object reachable via a non-origin/main ref so it stays in the repo's object DB.
        subprocess.run(["git", "-C", str(repo_path), "update-ref", "refs/heads/side-only", sha], check=True, capture_output=True)
        return sha
    finally:
        subprocess.run(["git", "-C", str(repo_path), "worktree", "remove", "--force", str(side_wt)], check=True, capture_output=True)


def test_unknown_or_off_origin_main_commit_returns_404_without_materializing(tmp_path: Path) -> None:
    """Unknown, malformed, or real Git commits NOT on origin/main's history return 404 with zero materialization."""
    harness, store, _c1, c2, _n1, n2 = _build_pane_snapshots(tmp_path)
    side_c = _create_off_main_commit(
        harness.primary,
        "transcription-pane/static/app.js",
        "console.log('side-branch-only');\n",
        "companion side branch commit",
    )
    side_n = _create_off_main_commit(
        harness.nexus_primary,
        "workflowy-glimpse-cache/marked.min.js",
        "/* nexus side branch */\n",
        "nexus side branch commit",
    )
    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        with patch.object(store, "materialize", side_effect=AssertionError("off-main commit must never materialize")), \
             patch.object(store, "select_published", side_effect=AssertionError("HTTP must never call select_published")):
            for path in (
                "/src/companion/0000000000000000000000000000000000000000/app.js",
                f"/src/companion/{side_c}/app.js",
                "/src/companion/not-a-sha/app.js",
                "/src/nexus/0000000000000000000000000000000000000000/marked.min.js",
                f"/src/nexus/{side_n}/marked.min.js",
                "/src/nexus/local/marked.min.js",
                # Genuinely missing file in an intact materialized commit also returns 404 without materializing.
                f"/src/companion/{c2.commit}/does-not-exist.js",
            ):
                st, _, _ = _http_req(port, "GET", path)
                assert st == 404, f"expected 404 for {path}, got {st}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_pruned_origin_main_commit_rematerializes_once_and_returns_200(tmp_path: Path) -> None:
    """P4 §11d S11.4 acceptance: a request for an asset of a pruned commit on origin/main's history
    returns 200 after one materialization (companion static, shared watcher, and NEXUS assets)."""
    _harness, store, c1, c2, n1, n2 = _build_pane_snapshots(tmp_path)
    # Prune both older C1 and N1 commit trees from the runtime store (both remain ancestors of origin/main).
    shutil.rmtree(c1.root)
    shutil.rmtree(n1.root)
    assert not c1.root.exists() and not n1.root.exists()

    mat_calls: list[tuple[str, str]] = []
    real_materialize = store.materialize

    def spy_materialize(repository: str, commit: str):
        mat_calls.append((repository, commit))
        return real_materialize(repository, commit)

    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        with patch.object(store, "materialize", side_effect=spy_materialize):
            # 1. Pruned companion static asset -> materializes C1 once and returns 200 with exact C1 bytes.
            st1, hdr1, body1 = _http_req(port, "GET", f"/src/companion/{c1.commit}/dictation-worklet.js")
            assert st1 == 200
            assert body1 == b"/* worklet-c1 */\n"
            assert hdr1.get("Cache-Control") == server.IMMUTABLE_CACHE_CONTROL
            assert mat_calls == [("opencode-companion", c1.commit)]

            # 2. Second asset from C1 (tool-record-text.js in static/) hits disk with zero additional materialization.
            st1b, _, body1b = _http_req(port, "GET", f"/src/companion/{c1.commit}/tool-record-text.js")
            assert st1b == 200 and body1b == b"/* tool-record-text-c1 */\n"
            assert mat_calls == [("opencode-companion", c1.commit)]

            # 3. Pruned NEXUS asset -> materializes N1 once and returns 200 with exact N1 bytes.
            st2, hdr2, body2 = _http_req(port, "GET", f"/src/nexus/{n1.commit}/katex/fonts/KaTeX_Main-Regular.woff2")
            assert st2 == 200
            assert body2 == b"woff2-n1-immutable"
            assert hdr2.get("Cache-Control") == server.IMMUTABLE_CACHE_CONTROL
            assert mat_calls == [
                ("opencode-companion", c1.commit),
                ("workflowy-nexus-mcp-tools", n1.commit),
            ]

            # 4. Pruned startup-pinned NEXUS N2 (not held by App cmdline) also rematerializes cleanly.
            shutil.rmtree(n2.root)
            assert not n2.root.exists()
            st3, _, body3 = _http_req(port, "GET", f"/src/nexus/{n2.commit}/marked.min.js")
            assert st3 == 200 and body3 == b"/* marked-n2 */\n"
            assert mat_calls[-1] == ("workflowy-nexus-mcp-tools", n2.commit)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_mid_open_pruned_tree_retries_once_rematerializes_and_returns_200(tmp_path: Path) -> None:
    """P4 §11d S11.4: if a commit tree vanishes between resolution and file open, the handler retries once,
    materializes the commit on origin/main's history, and returns 200 (and stops after 1 retry if it vanishes twice)."""
    _harness, store, c1, c2, n1, n2 = _build_pane_snapshots(tmp_path)
    assert c1.root.is_dir() and n1.root.is_dir()

    mat_calls: list[tuple[str, str]] = []
    real_materialize = store.materialize
    real_materialized_root = store.materialized_root
    vanished: set[tuple[str, str]] = set()

    def spy_materialize(repository: str, commit: str):
        mat_calls.append((repository, commit))
        return real_materialize(repository, commit)

    def race_materialized_root(repository: str, commit: str):
        root = real_materialized_root(repository, commit)
        key = (repository, commit)
        if root is not None and key in {
            ("opencode-companion", c1.commit),
            ("workflowy-nexus-mcp-tools", n1.commit),
        } and key not in vanished:
            # Simulate S11.1 pruner removing the tree immediately after resolution and before open().
            vanished.add(key)
            shutil.rmtree(root)
        return root

    httpd, port = _start_server(store, c2.to_dict(), n2.to_dict())
    try:
        with patch.object(store, "materialized_root", side_effect=race_materialized_root), \
             patch.object(store, "materialize", side_effect=spy_materialize):
            # Companion mid-open vanish -> retries once, materializes C1 once, returns 200.
            st_c, _, body_c = _http_req(port, "GET", f"/src/companion/{c1.commit}/app.js")
            assert st_c == 200 and body_c == b"console.log('app-c1');\n"
            assert mat_calls == [("opencode-companion", c1.commit)]

            # NEXUS mid-open vanish -> retries once, materializes N1 once, returns 200.
            st_n, _, body_n = _http_req(port, "GET", f"/src/nexus/{n1.commit}/marked.min.js")
            assert st_n == 200 and body_n == b"/* marked-n1 */\n"
            assert mat_calls == [
                ("opencode-companion", c1.commit),
                ("workflowy-nexus-mcp-tools", n1.commit),
            ]

        # Bounded retry: if the tree vanishes after resolution on BOTH attempts, stop after 1 retry and return 404.
        resolve_calls: list[tuple[str, str]] = []
        real_resolve = server.Handler._resolve_commit_root

        def vanish_after_resolve(self_handler, repository: str, commit: str, pinned_attr: str, *, rematerialize: bool = True):
            resolve_calls.append((repository, commit))
            resolved = real_resolve(self_handler, repository, commit, pinned_attr, rematerialize=rematerialize)
            if resolved is not None and commit == c1.commit:
                shutil.rmtree(resolved)
            return resolved

        with patch.object(server.Handler, "_resolve_commit_root", vanish_after_resolve):
            st_fail, _, _ = _http_req(port, "GET", f"/src/companion/{c1.commit}/app.js")
            assert st_fail == 404
            assert resolve_calls == [
                ("opencode-companion", c1.commit),
                ("opencode-companion", c1.commit),
            ]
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
            # One source read, no retry: a mismatched commit fails fast by name.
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


def _build_use_time_harness(tmp_path: Path):
    """Build C0/N0 snapshots with an imported scripts/ producer so browser-only, server-only,
    imported-producer, paired-hold, and iframe-pin behaviors all exercise real HTTP routes."""
    index_v0 = (
        '<!doctype html><html><head>'
        '<link rel="stylesheet" href="/style.css">'
        '<script src="page-source.js"></script>'
        '<script src="app.js"></script>'
        '</head><body><div id="v">index-c0</div></body></html>'
    )
    glimpse_v0 = (
        '<!doctype html><html><head>'
        '<link rel="stylesheet" href="/nexus-md/katex/katex.min.css">'
        '<script src="/nexus-md/marked.min.js"></script>'
        '<script src="/glimpse.js"></script>'
        '</head><body><div id="g">glimpse-c0</div></body></html>'
    )
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={
            "transcription-pane/server.py": (
                "def route_cards():\n"
                "    import program_cards\n"
                "    return program_cards.build()\n"
            ),
            "scripts/program_cards.py": "def build():\n    return {'v': 0}\n",
            "scripts/oc_desk.py": "def desk_only():\n    return 0\n",
            "transcription-pane/static/index.html": index_v0,
            "transcription-pane/static/glimpse.html": glimpse_v0,
            "transcription-pane/static/page-source.js": "/* ps-c0 */\n",
            "transcription-pane/static/app.js": "console.log('app-c0');\n",
            "transcription-pane/static/style.css": "body{color:#000}\n",
            "transcription-pane/static/glimpse.js": "console.log('glimpse-c0');\n",
            "transcription-pane/static/tool-record-text.js": "/* tool-record-text-c0 */\n",
            "transcription-pane/static/tool-preview-core.js": "/* tool-preview-core-c0 */\n",
        },
        extra_nexus_files={
            "workflowy-glimpse-cache/marked.min.js": "/* marked-n0 */\n",
            "workflowy-glimpse-cache/katex/katex.min.css": ".katex{content:'n0'}\n",
            "workflowy-glimpse-cache/katex/fonts/KaTeX_Main-Regular.woff2": b"woff2-n0",
        },
    )
    store = published_source.SourceStore(
        {
            "opencode-companion": harness.primary,
            "workflowy-nexus-mcp-tools": harness.nexus_primary,
        },
        root=harness.runtime_root,
    )
    c0 = store.materialize("opencode-companion", harness.initial_commit)
    n0 = store.materialize("workflowy-nexus-mcp-tools", harness.initial_nexus_commit)
    return harness, store, c0, n0


def test_browser_only_reload_serves_newest_pair_without_restart(tmp_path: Path) -> None:
    """Browser-only companion change (+ unimported CLI script change) and NEXUS update go live on reload
    with no restart notice, while /api/pane-quiet preserves startup C0/N0 and reports newest page_source."""
    harness, store, c0, n0 = _build_use_time_harness(tmp_path)
    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())
    try:
        # Advance companion browser files + unimported scripts/oc_desk.py (no server-executing Python change).
        c1_sha = harness.commit_and_push_from_worktree(
            {
                "transcription-pane/static/index.html": (
                    '<!doctype html><html><head><script src="app.js"></script></head>'
                    '<body><div id="v">index-c1-newest</div></body></html>'
                ),
                "transcription-pane/static/app.js": "console.log('app-c1');\n",
                "scripts/oc_desk.py": "def desk_only():\n    return 1\n",
            },
            message="browser-only + oc_desk change",
        )
        # Dirty primary checkout with poison HTML — must NEVER be served.
        harness.dirty_primary({
            "transcription-pane/static/index.html": "<html><head></head><body>DIRTY_CHECKOUT</body></html>",
        })
        # Advance NEXUS local origin/main to N1.
        n1_sha = harness.push_remote_only(
            {"workflowy-glimpse-cache/marked.min.js": "/* marked-n1 */\n"},
            message="advance nexus to n1",
            nexus=True,
        )
        subprocess.run(["git", "-C", str(harness.nexus_primary), "fetch", "--quiet", "origin", "main"], check=True)

        st, _h, body = _http_req(port, "GET", "/")
        assert st == 200
        html = body.decode("utf-8")
        assert "index-c1-newest" in html
        assert "DIRTY_CHECKOUT" not in html
        assert f'<meta name="opc-companion-commit" content="{c1_sha}">' in html
        assert f'<meta name="opc-nexus-commit" content="{n1_sha}">' in html
        assert f'src="/src/companion/{c1_sha}/app.js"' in html
        assert "opc-page-restart-required" not in html

        # Serving the newly stamped companion & NEXUS assets works immediately.
        st_js, _, b_js = _http_req(port, "GET", f"/src/companion/{c1_sha}/app.js")
        assert st_js == 200 and b"app-c1" in b_js
        st_nx, _, b_nx = _http_req(port, "GET", f"/src/nexus/{n1_sha}/marked.min.js")
        assert st_nx == 200 and b"marked-n1" in b_nx

        # /api/pane-quiet preserves startup C0/N0 and reports additive page_source.
        st_q, _, b_q = _http_req(port, "GET", "/api/pane-quiet")
        assert st_q == 200
        q = json.loads(b_q.decode("utf-8"))
        assert q["companion_source"]["commit"] == c0.commit
        assert q["nexus_source"]["commit"] == n0.commit
        assert q["page_source"] == {
            "served_companion_commit": c1_sha,
            "latest_companion_commit": c1_sha,
            "served_nexus_commit": n1_sha,
            "latest_nexus_commit": n1_sha,
            "restart_required": False,
            "changed_server_files": [],
        }
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_server_only_change_holds_c0_n0_quietly_without_notice(tmp_path: Path) -> None:
    """When server-executing Python changed but neither companion browser assets nor NEXUS changed,
    hold (C0, N0) cleanly with restart_required=False and zero restart notice meta."""
    harness, store, c0, n0 = _build_use_time_harness(tmp_path)
    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())
    try:
        c1_sha = harness.commit_and_push_from_worktree(
            {"transcription-pane/server.py": "def route_cards():\n    import program_cards\n    return {'v': 99}\n"},
            message="server python only",
        )
        st, _, body = _http_req(port, "GET", "/")
        assert st == 200
        html = body.decode("utf-8")
        assert f'<meta name="opc-companion-commit" content="{c0.commit}">' in html
        assert f'<meta name="opc-nexus-commit" content="{n0.commit}">' in html
        assert "opc-page-restart-required" not in html

        st_q, _, b_q = _http_req(port, "GET", "/api/pane-quiet")
        q = json.loads(b_q.decode("utf-8"))
        assert st_q == 200
        assert q["page_source"]["served_companion_commit"] == c0.commit
        assert q["page_source"]["latest_companion_commit"] == c1_sha
        assert q["page_source"]["restart_required"] is False
        assert q["page_source"]["changed_server_files"] == ["transcription-pane/server.py"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_imported_scripts_producer_and_browser_change_holds_with_notice(tmp_path: Path) -> None:
    """Tower landing obligation [ap:MRTMOM]: when ONLY an imported scripts/ producer (scripts/program_cards.py)
    and a browser file change — with ZERO transcription-pane/*.py edits — the real HTTP route MUST hold (C0, N0)
    and stamp the restart-required notice. Narrowing the predicate to transcription-pane/*.py is its failing mutation."""
    harness, store, c0, n0 = _build_use_time_harness(tmp_path)
    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())
    try:
        c1_sha = harness.commit_and_push_from_worktree(
            {
                "scripts/program_cards.py": "def build():\n    return {'v': 1, 'new_field': True}\n",
                "transcription-pane/static/app.js": "console.log('reads new_field');\n",
            },
            message="imported scripts producer + browser reader",
        )
        st, _, body = _http_req(port, "GET", "/")
        assert st == 200
        html = body.decode("utf-8")
        assert "index-c0" in html
        assert f'<meta name="opc-companion-commit" content="{c0.commit}">' in html
        assert f'<meta name="opc-nexus-commit" content="{n0.commit}">' in html
        assert '<meta name="opc-page-restart-required" content="1">' in html
        assert f'<meta name="opc-latest-companion-commit" content="{c1_sha}">' in html
        assert '<meta name="opc-changed-server-files" content="scripts/program_cards.py">' in html
        assert f'src="/src/companion/{c0.commit}/app.js"' in html
        assert f'src="/src/companion/{c1_sha}/app.js"' not in html

        st_q, _, b_q = _http_req(port, "GET", "/api/pane-quiet")
        q = json.loads(b_q.decode("utf-8"))
        assert st_q == 200
        assert q["page_source"]["restart_required"] is True
        assert q["page_source"]["changed_server_files"] == ["scripts/program_cards.py"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_server_mismatch_holds_paired_c0_n0_never_mixing_c0_with_n1(tmp_path: Path) -> None:
    """Tower landing obligation [ap:MRTMOM]: when server-executing code changed and NEXUS also advanced N0 -> N1,
    the real HTTP route holds BOTH companion and NEXUS at startup pair (C0, N0) — NEVER stamping N1 onto held C0 HTML."""
    harness, store, c0, n0 = _build_use_time_harness(tmp_path)
    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())
    try:
        # Case A: server Python changed + NEXUS renderer changed (even with zero companion static edits).
        c1_sha = harness.commit_and_push_from_worktree(
            {"transcription-pane/server.py": "def route_cards():\n    import program_cards\n    return {'v': 2}\n"},
            message="server python changed",
        )
        n1_sha = harness.push_remote_only(
            {"workflowy-glimpse-cache/marked.min.js": "/* marked-n1-new-api */\n"},
            message="advance nexus renderer",
            nexus=True,
        )
        subprocess.run(["git", "-C", str(harness.nexus_primary), "fetch", "--quiet", "origin", "main"], check=True)

        st, _, body = _http_req(port, "GET", "/glimpse.html")
        assert st == 200
        html = body.decode("utf-8")
        assert f'<meta name="opc-companion-commit" content="{c0.commit}">' in html
        assert f'<meta name="opc-nexus-commit" content="{n0.commit}">' in html
        assert f'<meta name="opc-nexus-commit" content="{n1_sha}">' not in html
        assert f'src="/src/nexus/{n0.commit}/marked.min.js"' in html
        assert f'src="/src/nexus/{n1_sha}/marked.min.js"' not in html
        assert '<meta name="opc-page-restart-required" content="1">' in html
        assert f'<meta name="opc-latest-companion-commit" content="{c1_sha}">' in html
        assert f'<meta name="opc-latest-nexus-commit" content="{n1_sha}">' in html

        # Case B: companion browser also changes -> still paired (C0, N0) hold.
        c2_sha = harness.commit_and_push_from_worktree(
            {"transcription-pane/static/glimpse.js": "console.log('glimpse-c2');\n"},
            message="browser glimpse.js changed too",
        )
        st2, _, body2 = _http_req(port, "GET", "/glimpse.html")
        assert st2 == 200
        html2 = body2.decode("utf-8")
        assert f'<meta name="opc-companion-commit" content="{c0.commit}">' in html2
        assert f'<meta name="opc-nexus-commit" content="{n0.commit}">' in html2
        assert f'src="/src/nexus/{n0.commit}/marked.min.js"' in html2
        assert f'<meta name="opc-latest-companion-commit" content="{c2_sha}">' in html2
        assert f'<meta name="opc-latest-nexus-commit" content="{n1_sha}">' in html2
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_iframe_commit_pins_interim_loads_and_incompatible_pin_ignore(tmp_path: Path) -> None:
    """Post-activation iframe ?_c=&_n= pins honor materialized server-compatible commits without Git materialization;
    unpinned interim loads get current compatible pair; invalid, unmaterialized, or incompatible pins are cleanly ignored."""
    harness, store, c0, n0 = _build_use_time_harness(tmp_path)
    # Materialize C1 (browser-only, compatible with C0) and N1.
    c1_sha = harness.commit_and_push_from_worktree(
        {"transcription-pane/static/glimpse.html": '<!doctype html><html><head><script src="/glimpse.js"></script></head><body>glimpse-c1</body></html>'},
        message="browser-only c1",
    )
    n1_sha = harness.push_remote_only(
        {"workflowy-glimpse-cache/marked.min.js": "/* marked-n1 */\n"},
        message="nexus n1",
        nexus=True,
    )
    subprocess.run(["git", "-C", str(harness.nexus_primary), "fetch", "--quiet", "origin", "main"], check=True)
    c1 = store.materialize("opencode-companion", c1_sha)
    n1 = store.materialize("workflowy-nexus-mcp-tools", n1_sha)

    # Create an unmaterialized browser-only commit C_unmat (in Git, NOT in runtime store).
    c_unmat = harness.commit_and_push_from_worktree(
        {"transcription-pane/static/glimpse.js": "/* unmat */\n"},
        message="unmaterialized c_unmat",
    )
    # Advance to materialized C2 (browser-only, compatible with C0) as newest origin/main.
    c2_sha = harness.commit_and_push_from_worktree(
        {"transcription-pane/static/glimpse.html": '<!doctype html><html><head><script src="/glimpse.js"></script></head><body>glimpse-c2</body></html>'},
        message="browser-only c2",
    )
    c2 = store.materialize("opencode-companion", c2_sha)

    # Also materialize an incompatible commit C_incompat (different server.py) and reset origin/main back to C2.
    c_incompat_sha = harness.commit_and_push_from_worktree(
        {"transcription-pane/server.py": "def route_cards():\n    return {'incompat': True}\n"},
        message="incompatible server commit",
    )
    store.materialize("opencode-companion", c_incompat_sha)
    subprocess.run(["git", "-C", str(harness.primary), "update-ref", "refs/remotes/origin/main", c2_sha], check=True)

    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())
    try:
        with patch.object(store, "materialize", side_effect=AssertionError("pin must never materialize")):
            # 1. Valid materialized compatible pin (C1, N0) serves pinned (C1, N0) even though newest is (C2, N1).
            st_pin, _, b_pin = _http_req(port, "GET", f"/glimpse.html?_c={c1.commit}&_n={n0.commit}")
            assert st_pin == 200
            h_pin = b_pin.decode("utf-8")
            assert "glimpse-c1" in h_pin
            assert f'<meta name="opc-companion-commit" content="{c1.commit}">' in h_pin
            assert f'<meta name="opc-nexus-commit" content="{n0.commit}">' in h_pin

            # 2. Unpinned interim load serves current compatible newest (C2, N1).
            st_cur, _, b_cur = _http_req(port, "GET", "/glimpse.html")
            assert st_cur == 200
            h_cur = b_cur.decode("utf-8")
            assert "glimpse-c2" in h_cur
            assert f'<meta name="opc-companion-commit" content="{c2.commit}">' in h_cur
            assert f'<meta name="opc-nexus-commit" content="{n1.commit}">' in h_cur

            # 3. Invalid, unmaterialized, and server-incompatible pins all return HTTP 200 serving (C2, N1).
            for bad_q in (
                "?_c=not-a-sha",
                f"?_c={c_unmat}",
                f"?_c={c_incompat_sha}&_n={n0.commit}",
            ):
                st_bad, _, b_bad = _http_req(port, "GET", f"/glimpse.html{bad_q}")
                assert st_bad == 200, f"expected 200 for {bad_q}, got {st_bad}"
                h_bad = b_bad.decode("utf-8")
                assert f'<meta name="opc-companion-commit" content="{c2.commit}">' in h_bad
                assert f'<meta name="opc-nexus-commit" content="{n1.commit}">' in h_bad
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_source_error_returns_503_on_html_and_200_on_pane_quiet_and_missing_html_404(tmp_path: Path) -> None:
    """Missing refs/remotes/origin/main fails HTML with 503 (zero checkout/STATIC fallback) while /api/pane-quiet
    still returns 200 so start.sh restart can recover; missing HTML in a SourceStore snapshot returns 404."""
    harness, store, c0, n0 = _build_use_time_harness(tmp_path)
    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())
    try:
        # m.html is absent from our synthetic C0 snapshot: MUST return 404, never silently serve STATIC/m.html.
        st_404, _, _ = _http_req(port, "GET", "/m.html")
        assert st_404 == 404

        # Delete refs/remotes/origin/main so latest_published raises SourceError("ref_unavailable").
        subprocess.run(["git", "-C", str(harness.primary), "update-ref", "-d", "refs/remotes/origin/main"], check=True)
        st_503, _, b_503 = _http_req(port, "GET", "/")
        assert st_503 == 503
        err_body = json.loads(b_503.decode("utf-8"))
        assert err_body["code"] == "ref_unavailable"

        # /api/pane-quiet MUST stay HTTP 200 with startup identities and nested page_source error.
        st_q, _, b_q = _http_req(port, "GET", "/api/pane-quiet")
        assert st_q == 200
        q = json.loads(b_q.decode("utf-8"))
        assert q["companion_source"]["commit"] == c0.commit
        assert q["nexus_source"]["commit"] == n0.commit
        assert q["page_source"]["code"] == "ref_unavailable"
        assert "error" in q["page_source"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_companion_tool_scripts_serve_from_static_without_chrome_extension(tmp_path: Path) -> None:
    """WO-1 forcing check: tool-record-text.js and tool-preview-core.js serve from transcription-pane/static/
    with ZERO chrome-extension/ directory present, returning 200, text/javascript; charset=utf-8, and exact bytes."""
    real_record = (PANE_DIR / "static" / "tool-record-text.js").read_bytes()
    real_preview = (PANE_DIR / "static" / "tool-preview-core.js").read_bytes()
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={
            "transcription-pane/static/tool-record-text.js": real_record,
            "transcription-pane/static/tool-preview-core.js": real_preview,
        },
        extra_nexus_files={
            "workflowy-glimpse-cache/marked.min.js": "/* marked */\n",
        },
    )
    store = published_source.SourceStore(
        {
            "opencode-companion": harness.primary,
            "workflowy-nexus-mcp-tools": harness.nexus_primary,
        },
        root=harness.runtime_root,
    )
    c0 = store.materialize("opencode-companion", harness.initial_commit)
    n0 = store.materialize("workflowy-nexus-mcp-tools", harness.initial_nexus_commit)
    assert not (c0.root / "chrome-extension").exists()

    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())
    try:
        for name, expected in (
            ("tool-record-text.js", real_record),
            ("tool-preview-core.js", real_preview),
        ):
            st, hdrs, body = _http_req(port, "GET", f"/src/companion/{c0.commit}/{name}")
            assert st == 200, f"{name} returned {st}"
            assert hdrs.get("Content-Type") == "text/javascript; charset=utf-8"
            assert hdrs.get("Cache-Control") == server.IMMUTABLE_CACHE_CONTROL
            assert body == expected
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_server_python_closure_parses_c0_once_per_server_and_reads_sys_modules_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C0's static AST import closure is an immutable property of the running snapshot and must be
    parsed once per server process across differing published commits, while sys.modules is still
    read live on each request so newly imported modules under C0 are detected without re-parsing."""
    harness, store, c0, n0 = _build_use_time_harness(tmp_path)
    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())
    parsed_files: list[str] = []
    real_ast_parse = ast.parse

    def spy_ast_parse(source, filename="<unknown>", *args, **kwargs):
        parsed_files.append(str(filename))
        return real_ast_parse(source, filename, *args, **kwargs)

    try:
        c1_sha = harness.commit_and_push_from_worktree(
            {
                "transcription-pane/static/app.js": "console.log('app-c1');\n",
                "scripts/oc_desk.py": "def desk_only():\n    return 1\n",
            },
            message="browser + unimported script change (c1)",
        )
        with patch.object(server.ast, "parse", side_effect=spy_ast_parse):
            # Request 1: first differing commit parses C0's static import graph once.
            st1, _, body1 = _http_req(port, "GET", "/")
            assert st1 == 200
            assert f'<meta name="opc-companion-commit" content="{c1_sha}">' in body1.decode("utf-8")
            first_parse_files = list(parsed_files)
            assert "transcription-pane/server.py" in first_parse_files
            assert "scripts/program_cards.py" in first_parse_files

            # Request 2 (/api/pane-quiet) and Request 3 (GET /) must not re-parse C0.
            st_q, _, body_q = _http_req(port, "GET", "/api/pane-quiet")
            assert st_q == 200
            q = json.loads(body_q.decode("utf-8"))
            assert q["page_source"]["served_companion_commit"] == c1_sha
            assert q["page_source"]["restart_required"] is False

            st2, _, body2 = _http_req(port, "GET", "/")
            assert st2 == 200
            assert f'<meta name="opc-companion-commit" content="{c1_sha}">' in body2.decode("utf-8")

            # Advance published main again to C2: still zero re-parses of immutable C0.
            c2_sha = harness.commit_and_push_from_worktree(
                {"transcription-pane/static/style.css": "body{color:#222}\n"},
                message="browser css change (c2)",
            )
            st3, _, body3 = _http_req(port, "GET", "/")
            assert st3 == 200
            assert f'<meta name="opc-companion-commit" content="{c2_sha}">' in body3.decode("utf-8")
            assert parsed_files == first_parse_files

            # Simulate a module under C0 being imported lazily later in the process lifetime.
            lazy_mod = types.ModuleType("_test_lazy_oc_desk")
            lazy_mod.__file__ = str(c0.root / "scripts" / "oc_desk.py")
            monkeypatch.setitem(sys.modules, "_test_lazy_oc_desk", lazy_mod)

            # Next request sees the newly loaded module live without re-parsing C0.
            st_q2, _, body_q2 = _http_req(port, "GET", "/api/pane-quiet")
            assert st_q2 == 200
            q2 = json.loads(body_q2.decode("utf-8"))
            assert q2["page_source"]["served_companion_commit"] == c0.commit
            assert q2["page_source"]["latest_companion_commit"] == c2_sha
            assert q2["page_source"]["restart_required"] is True
            assert q2["page_source"]["changed_server_files"] == ["scripts/oc_desk.py"]
            assert parsed_files == first_parse_files
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_server_python_closure_concurrent_requests_parse_once_and_errors_not_cached(
    tmp_path: Path,
) -> None:
    """Simultaneous first differing requests serialize C0 parsing so ast.parse runs once,
    and unreadable/broken C0 source fails visibly without caching an empty closure."""
    harness, store, c0, n0 = _build_use_time_harness(tmp_path)
    c1_sha = harness.commit_and_push_from_worktree(
        {"transcription-pane/static/app.js": "console.log('app-concurrent');\n"},
        message="browser-only concurrent c1",
    )
    c1 = store.materialize("opencode-companion", c1_sha)
    httpd, port = _start_server(store, c0.to_dict(), n0.to_dict())

    parsed_files: list[str] = []
    real_ast_parse = ast.parse
    real_server_compat = server._server_compat
    entered_count = 0
    entered_lock = threading.Lock()
    both_entered = threading.Event()
    first_parse_started = threading.Event()

    def wrapped_compat(srv, left, right):
        nonlocal entered_count
        with entered_lock:
            entered_count += 1
            if entered_count >= 2:
                both_entered.set()
        return real_server_compat(srv, left, right)

    def gated_ast_parse(source, filename="<unknown>", *args, **kwargs):
        if not first_parse_started.is_set():
            first_parse_started.set()
            both_entered.wait(timeout=5)
        parsed_files.append(str(filename))
        return real_ast_parse(source, filename, *args, **kwargs)

    results: list[tuple[int, str]] = []
    errors: list[BaseException] = []

    def fetch_home():
        try:
            st, _, body = _http_req(port, "GET", "/")
            results.append((st, body.decode("utf-8")))
        except BaseException as exc:
            errors.append(exc)

    try:
        with patch.object(server, "_server_compat", side_effect=wrapped_compat), \
             patch.object(server.ast, "parse", side_effect=gated_ast_parse):
            t1 = threading.Thread(target=fetch_home)
            t2 = threading.Thread(target=fetch_home)
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)
        assert not errors
        assert len(results) == 2
        for st, html in results:
            assert st == 200
            assert f'<meta name="opc-companion-commit" content="{c1_sha}">' in html
        assert parsed_files.count("transcription-pane/server.py") == 1
        assert parsed_files.count("scripts/program_cards.py") == 1
    finally:
        httpd.shutdown()
        httpd.server_close()

    # Broken C0 Python source fails visibly with ReaderError(503) and is never cached.
    bad_root = tmp_path / "bad-c0"
    (bad_root / "transcription-pane").mkdir(parents=True)
    (bad_root / "transcription-pane" / "server.py").write_text("def broken(:\n", encoding="utf-8")
    bad_httpd = types.SimpleNamespace()
    bad_c0 = {"commit": "0" * 40, "root": str(bad_root)}
    for _ in range(2):
        with pytest.raises(server.ReaderError) as exc_info:
            server._server_compat(bad_httpd, bad_c0, c1.to_dict())
        assert exc_info.value.code == 503
        assert exc_info.value.status == "source_read_failed"
