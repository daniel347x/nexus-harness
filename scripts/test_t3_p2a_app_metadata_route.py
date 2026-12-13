"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P2a (AT-T3-03, AT-T3-04).

LOCKED contract: [ap:MBG56M] rev 4 (§1.1, §1.2, §1.4, §5.1 P1–P4, §8 T3-P2a, §9 AT-T3-03/AT-T3-04).
Covers:
- AT-T3-03: Live HTTP GET /api/app/metadata (200, commit-pinned ETag, 304 on If-None-Match, all 12
  keys preserving Tail Pkt 2 models, 404 on /api/models & /api/marks/metadata & /api/app/descriptors),
  POST /api/glimpse/render typed view_resolution + notices[], structured error envelopes,
  and [ap:R8N6LO] zero-write read-only mark polling over HTTP.
- AT-T3-04: Node tests for static/app-metadata.js, static/marks.js (all 10 kinds hydrated from
  injected opcAppMetadata + all 5 client code hooks working), static/browser-storage.js (custom
  storage_families + version-1 wrapRecord/unwrapRecord + transparent pre-cutover plain draft unwrap),
  static/view-history.js (note_parts.note_limit + exact 10 view_summary.skip_headings), and all 6
  HTML templates loading static/app-metadata.js before consumer scripts.
"""
from __future__ import annotations

from http.server import ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
PANE = REPO / "transcription-pane"
PANE_TESTS = PANE / "tests"
STATIC = PANE / "static"

REQUIRED_METADATA_KEYS = frozenset({
    "models",
    "providers",
    "family_display",
    "marks",
    "stamp_rows",
    "identities",
    "semantic_kinds",
    "note_parts",
    "view_summary",
    "standing_agents",
    "storage_families",
    "tool_diff",
})

HTML_TEMPLATES = (
    "index.html",
    "m.html",
    "sessions.html",
    "glimpse.html",
    "tokens.html",
)  # m-programs.html retired by Stage B / D-62 [ap:3G591I]


def _ensure_pane_path() -> None:
    for path in (str(PANE), str(SCRIPTS), str(PANE_TESTS)):
        if path not in sys.path:
            sys.path.insert(0, path)


def _start_server(handler_cls, **attrs):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    for k, v in attrs.items():
        setattr(httpd, k, v)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def _stop_server(httpd, thread) -> None:
    try:
        httpd.shutdown()
    finally:
        httpd.server_close()
        thread.join(timeout=5)


def _http_request(port: int, method: str, path: str, *, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        req_headers = {"Host": f"127.0.0.1:{port}"}
        if headers:
            req_headers.update(headers)
        raw_body = None
        if body is not None:
            raw_body = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw_body, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def _run_node(script: str) -> subprocess.CompletedProcess:
    node = shutil.which("node")
    assert node, "WSL node must be available on PATH for browser JS acceptance tests"
    return subprocess.run(
        [node, "-e", script],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
    )


# ---------------------------------------------------------------------------
# AT-T3-03: Live HTTP GET /api/app/metadata, Glimpse route, error envelopes
# ---------------------------------------------------------------------------

def test_at_t3_03_http_app_metadata_etag_304_and_no_second_endpoint():
    _ensure_pane_path()
    import server

    httpd, thread = _start_server(server.Handler)
    try:
        port = httpd.server_address[1]
        status, headers, raw = _http_request(port, "GET", "/api/app/metadata")
        assert status == 200, f"Expected 200 on GET /api/app/metadata, got {status}: {raw[:300]!r}"
        lower_headers = {k.lower(): v for k, v in headers.items()}
        assert "no-cache" in lower_headers.get("cache-control", "").lower()
        etag = lower_headers.get("etag", "")
        assert etag.startswith('"app-meta-v1-') and etag.endswith('"'), f"Unexpected ETag: {etag!r}"

        payload = json.loads(raw.decode("utf-8"))
        assert payload.get("schema_version") == 1
        assert isinstance(payload.get("commit"), str) and payload["commit"].strip()
        missing = REQUIRED_METADATA_KEYS - set(payload.keys())
        assert not missing, f"GET /api/app/metadata missing keys: {sorted(missing)}"
        assert isinstance(payload["models"], dict) and payload["models"]

        # Conditional GET with matching ETag returns 304 Not Modified
        status_304, _, body_304 = _http_request(
            port, "GET", "/api/app/metadata", headers={"If-None-Match": etag}
        )
        assert status_304 == 304
        assert body_304 == b""

        # N1: zero second frontend metadata routes
        for forbidden in ("/api/models", "/api/marks/metadata", "/api/app/descriptors"):
            st, _, _ = _http_request(port, "GET", forbidden)
            assert st == 404, f"Forbidden duplicate metadata route {forbidden} returned {st}"
    finally:
        _stop_server(httpd, thread)


def test_at_t3_03_http_glimpse_render_typed_envelope_and_structured_error(monkeypatch):
    _ensure_pane_path()
    import server

    class _FakeGlimpse:
        def render(self, request, **_kwargs):
            return {
                "ok": True,
                "view_resolution": {
                    "kind": request["kind"],
                    "canonical_handle": request.get("ref", "[ap:DEMO01]"),
                    "title": "Demo Node",
                    "description": "Demo summary",
                    "render_scope": {"kind": request["kind"]},
                },
                "markdown": "# Demo Node\nBody text.\n",
                "rows": [],
                "root_summary": {"title": "Demo Node"},
                "archives_left_out": 0,
                "notices": [],
            }

        def catalog(self):
            return {"ok": True, "docks": [], "groups": [], "notices": []}

    httpd, thread = _start_server(server.Handler, glimpse=_FakeGlimpse())
    try:
        port = httpd.server_address[1]
        status, _, raw = _http_request(
            port,
            "POST",
            "/api/glimpse/render",
            body={"render_request": {"kind": "node", "ref": "[ap:DEMO01]"}},
        )
        assert status == 200, f"POST /api/glimpse/render failed ({status}): {raw[:300]!r}"
        data = json.loads(raw.decode("utf-8"))
        assert data.get("ok") is True
        assert isinstance(data.get("view_resolution"), dict)
        assert data["view_resolution"].get("kind") == "node"
        assert isinstance(data.get("notices"), list)

        # Invalid discriminated render_request kind fails cleanly with structured error envelope
        err_status, _, err_raw = _http_request(
            port,
            "POST",
            "/api/glimpse/render",
            body={"render_request": {"kind": "bogus_kind", "ref": "[ap:DEMO01]"}},
        )
        assert 400 <= err_status < 500
        err_data = json.loads(err_raw.decode("utf-8"))
        assert err_data.get("ok") is False
        err_obj = err_data.get("error")
        assert isinstance(err_obj, dict), f"Expected structured error object, got {err_data!r}"
        assert isinstance(err_obj.get("code"), str) and err_obj["code"]
        assert err_obj.get("severity") in ("error", "warning")
        assert isinstance(err_obj.get("message"), str) and err_obj["message"]
        assert isinstance(err_obj.get("details"), dict)
    finally:
        _stop_server(httpd, thread)


def test_at_t3_03_http_readonly_mark_poll_zero_writes(tmp_path, monkeypatch):
    _ensure_pane_path()
    import app_room_hub
    from _mark_store_fixture import T0, scenario, sql_rows
    from engine.store import Store
    import hub_fixture
    import marks
    from round_reads import RoundReads
    import server

    db_path, _settings = scenario(tmp_path, monkeypatch)
    sql_rows(db_path, "INSERT INTO mark_meta VALUES ('round_reads_since', ?, ?)", ("1234.5", T0))
    prev_hub = app_room_hub._default_hub
    hub = hub_fixture.bind(db_path)
    try:
        rr = RoundReads(clock=lambda: 1234.5)
        reg = marks.Registry({"round-reads": marks.RoundReadsKind(rr)})

        writes: list[str] = []
        orig_write = Store.write

        def spy_write(self, *args, **kwargs):
            writes.append(repr((args, kwargs)))
            return orig_write(self, *args, **kwargs)

        monkeypatch.setattr(Store, "write", spy_write)
        httpd, thread = _start_server(server.Handler, marks=reg)
        try:
            port = httpd.server_address[1]
            status, _, raw = _http_request(
                port,
                "GET",
                "/api/marks/round-reads?session=claude:cc-11111111-2222-4333-8444-555555555555",
            )
            assert status == 200, f"GET /api/marks/round-reads failed ({status}): {raw[:200]!r}"
            assert writes == [], f"Read-only HTTP mark poll invoked Store.write: {writes}"
        finally:
            _stop_server(httpd, thread)
    finally:
        hub.stop()
        app_room_hub.set_hub(prev_hub)


# ---------------------------------------------------------------------------
# AT-T3-04: Node tests for app-metadata.js, marks.js, browser-storage.js, view-history.js
# ---------------------------------------------------------------------------

def test_at_t3_04_html_templates_load_app_metadata_before_consumers():
    assert (STATIC / "app-metadata.js").is_file(), "transcription-pane/static/app-metadata.js must exist"
    for tmpl in HTML_TEMPLATES:
        html = (STATIC / tmpl).read_text(encoding="utf-8")
        assert "app-metadata.js" in html, f"{tmpl} must load static/app-metadata.js"
        meta_idx = html.index("app-metadata.js")
        for consumer in ("marks.js", "browser-storage.js", "glimpse.js", "view-history.js",
                         "tokens-core.js", "running-gauges.js", "standing-agents.js", "sessions.js"):
            if consumer in html:
                assert meta_idx < html.index(consumer), (
                    f"{tmpl} must load app-metadata.js before {consumer}"
                )


def test_at_t3_04_node_marks_js_hydrates_from_metadata_and_keeps_all_5_hooks():
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(process.cwd(), 'transcription-pane', 'static');
const metaSrc = fs.readFileSync(path.join(staticDir, 'app-metadata.js'), 'utf8');
const marksSrc = fs.readFileSync(path.join(staticDir, 'marks.js'), 'utf8');

const injected = {
  schema_version: 1,
  commit: 'deadbeef0001',
  marks: {
    cadence_ms: 12345,
    batch_limit: 555,
    document_batch_limit: 42,
    entity_patterns: {
      program: '^program:[A-Z0-9]{6}$',
      session: '^session:.+$',
      item: '^item:.+$',
      view: '^view:vw_[0-9a-f]{8,37}$',
      model: '^model:[^/]+/.+$',
      tag: '^tag:[a-z0-9]{4,24}$',
    },
    kinds: {
      'round-reads': {name: 'round-reads', shape: 'sharded', prefixes: ['item:'], entity_kinds: ['item'], what: 'Synthetic Read', ops: ['set']},
      'view-saved': {name: 'view-saved', shape: 'document', prefixes: ['view:'], entity_kinds: ['view'], what: 'Synthetic Saved View', ops: ['set', 'note', 'delete']},
      'model-choices': {name: 'model-choices', shape: 'document', prefixes: ['model:'], entity_kinds: ['model'], what: 'Synthetic Model', ops: ['set', 'delete']},
      'item-tags': {name: 'item-tags', shape: 'document', prefixes: ['tag:', 'item:', 'view:'], entity_kinds: ['tag', 'item', 'view'], what: 'Synthetic Tag', ops: ['set', 'delete']},
      'stars': {name: 'stars', shape: 'document', prefixes: ['program:', 'session:'], entity_kinds: ['program', 'session'], what: 'Synthetic Star', ops: ['set', 'keep', 'clear']},
      'showcase': {name: 'showcase', shape: 'document', prefixes: ['program:', 'session:'], entity_kinds: ['program', 'session'], what: 'Synthetic Pin', ops: ['set', 'clear']},
      'bookmarks': {name: 'bookmarks', shape: 'document', prefixes: ['program:'], entity_kinds: ['program'], what: 'Synthetic Bookmark', ops: ['set', 'clear']},
      'session-notes': {name: 'session-notes', shape: 'document', prefixes: ['session:'], entity_kinds: ['session'], what: 'Synthetic Session Note', ops: ['set', 'note', 'clear']},
      'view-roots': {name: 'view-roots', shape: 'document', prefixes: ['view:'], entity_kinds: ['view'], what: 'Recent roots change', ops: ['touch', 'note', 'forget']},
      'item-favorites': {name: 'item-favorites', shape: 'document', prefixes: ['item:'], entity_kinds: ['item'], what: 'Star', ops: ['set', 'note', 'clear']},
    },
  },
};

function makeEnv(metaPayload) {
  const requests = [];
  const sandbox = {
    console, setTimeout, clearTimeout, setInterval, clearInterval, URL, URLSearchParams, JSON,
    fetch: (() => {
      const documents = new Map();
      return async (url, init = {}) => {
        requests.push({url: String(url), method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null});
        const kind = new URL(String(url), 'http://test.local').pathname.split('/').pop();
        if (!documents.has(kind)) documents.set(kind, {revision: 0, entries: {}});
        const document = documents.get(kind);
        if (init.method === 'POST') {
          const {schemaVersion, key, ...value} = requests.at(-1).body;
          const changes = kind === 'item-favorites' ? {[key]: value} : requests.at(-1).body.set;
          for (const [entryKey, entry] of Object.entries(changes)) {
            if (entry === null) delete document.entries[entryKey];
            else if (kind === 'item-tags' && ('add' in entry || 'remove' in entry)) {
              const tags = new Set(document.entries[entryKey]?.tags || []);
              for (const tag of entry.remove || []) tags.delete(tag);
              for (const tag of entry.add || []) tags.add(tag);
              if (tags.size) document.entries[entryKey] = {tags: [...tags]};
              else delete document.entries[entryKey];
            } else document.entries[entryKey] = {...document.entries[entryKey], ...entry};
          }
          document.revision++;
        }
        const reply = JSON.stringify({schemaVersion: 1, revision: String(document.revision), entries: document.entries, reads: {}, stars: {}, notes: {}, noted: {}});
        return {ok: true, status: 200, text: async () => reply};
      };
    })(),
  };
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  if (metaPayload) {
    sandbox.opcAppMetadata = { get: () => metaPayload, ready: async () => metaPayload, ...metaPayload };
  }
  const ctx = vm.createContext(sandbox);
  vm.runInContext(metaSrc, ctx);
  vm.runInContext(marksSrc, ctx);
  return {ctx, requests};
}

// 1. Hydrates all 10 kinds strictly from injected metadata
const {ctx, requests} = makeEnv(injected);
assert.ok(ctx.opcMarks && typeof ctx.opcMarks.kind === 'function', 'opcMarks.kind missing');
for (const name of Object.keys(injected.marks.kinds)) {
  const client = ctx.opcMarks.kind(name);
  assert.ok(client, `kind ${name} should instantiate from injected metadata`);
}

// 2. Verify all 5 client-side code hooks work via optimistic projections / writeBody / normalize
(async () => {
  // view-saved project()
  const vs = ctx.opcMarks.kind('view-saved');
  await vs.set('view:vw_12345678', {name: 'Test View', note: 'Hello'});
  assert.equal(vs.get('view:vw_12345678')?.name, 'Test View');

  // session-notes project()
  const sn = ctx.opcMarks.kind('session-notes');
  await sn.set('session:claude:cc-11111111-2222-4333-8444-555555555555', {note: 'Note text'});
  assert.equal(sn.get('session:claude:cc-11111111-2222-4333-8444-555555555555')?.note, 'Note text');

  // model-choices project()
  const mc = ctx.opcMarks.kind('model-choices');
  await mc.set('model:openai/gpt-6', {saved: true});
  assert.equal(mc.get('model:openai/gpt-6')?.saved, true);

  // item-tags project()
  const it = ctx.opcMarks.kind('item-tags');
  await it.set('item:opencode:ses_abc@m1', {add: ['tag_a']});
  assert.deepEqual(it.get('item:opencode:ses_abc@m1')?.tags, ['tag_a']);

  // item-favorites project() + writeBody() + normalize()
  const fav = ctx.opcMarks.kind('item-favorites');
  await fav.set('item:opencode:ses_abc@m1', {starred: true, ref: 'ref1', label: {title: 'T'}});
  const favReq = requests.find(r => r.url.includes('item-favorites') && r.method === 'POST');
  assert.ok(favReq, 'item-favorites POST should have been dispatched');
  assert.equal(favReq.body.key, 'item:opencode:ses_abc@m1', 'item-favorites writeBody hook must flatten key');
  console.log('MARKS_OK');
})().catch(err => { console.error(err); process.exit(1); });
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"marks.js Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "MARKS_OK" in proc.stdout


def test_at_t3_04_node_browser_storage_and_view_history_use_metadata():
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(process.cwd(), 'transcription-pane', 'static');
const bsSrc = fs.readFileSync(path.join(staticDir, 'browser-storage.js'), 'utf8');
const vhSrc = fs.readFileSync(path.join(staticDir, 'view-history.js'), 'utf8');

const customMeta = {
  schema_version: 1,
  commit: 'deadbeef0002',
  storage_families: [
    {id: 'synthetic_box', label: 'Synthetic Box', prefixes: ['syn_key:'], exact: ['syn_exact']},
    {id: 'other', label: 'Fallback Other', prefixes: [], exact: [], fallback: true},
  ],
  note_parts: {kinds: ['dan', 'summary', 'overview'], sources: ['human_typed', 'writer_structured', 'model_verified'], labels: {dan: 'Dan'}, note_limit: 4242},
  view_summary: {skip_headings: ['customskip']},
  identities: {
    anchor: {pattern: '^\\[ap:([A-Z0-9]{6})\\]$'},
    memory: {patterns: {DR: '^DR-\\d{8}-\\d{3,}$'}},
    manager_session: {prefix: 'Manager-Session-', pattern: '^(?:Manager-Session-)?(\\d+(?:-[a-z])?)$'},
  },
};

const sandbox = {console, setTimeout, clearTimeout, URL, URLSearchParams};
sandbox.globalThis = sandbox;
sandbox.window = sandbox;
sandbox.opcAppMetadata = { get: () => customMeta, ready: async () => customMeta, ...customMeta };
const ctx = vm.createContext(sandbox);
vm.runInContext(bsSrc, ctx);
vm.runInContext(vhSrc, ctx);

// browser-storage.js checks
const bs = ctx.opcBrowserStorage;
assert.ok(bs, 'opcBrowserStorage missing');
assert.equal(typeof bs.wrapRecord, 'function', 'browser-storage.js must export wrapRecord');
assert.equal(typeof bs.unwrapRecord, 'function', 'browser-storage.js must export unwrapRecord');

const wrapped = bs.wrapRecord('view_trail', 'rec-1', 'view:vw_12345678', 3, {draft: 'Keep Dan text'});
assert.equal(wrapped.schema_version, 1);
assert.equal(wrapped.record_kind, 'view_trail');
assert.equal(wrapped.record_id, 'rec-1');
assert.equal(wrapped.target_ref, 'view:vw_12345678');
assert.equal(wrapped.revision, 3);
assert.deepEqual(wrapped.payload, {draft: 'Keep Dan text'});

const unwrappedV1 = bs.unwrapRecord(wrapped, 'view_trail');
assert.deepEqual(unwrappedV1.payload ?? unwrappedV1, {draft: 'Keep Dan text'});

// Transparent pre-cutover plain draft JSON unwrap (no data loss for unsent Dan drafts)
const legacyPlain = JSON.stringify({text: 'Unsent Dan prose before cutover'});
const unwrappedLegacy = bs.unwrapRecord(legacyPlain, 'draft');
assert.equal((unwrappedLegacy.payload ?? unwrappedLegacy).text, 'Unsent Dan prose before cutover');

// Custom storage_families classification
const map = new Map([['syn_key:1', 'abc'], ['syn_exact', 'def'], ['other_k', 'g']]);
const storage = {
  get length() { return map.size; },
  key: i => [...map.keys()][i] ?? null,
  getItem: k => map.get(k) ?? null,
};
const report = bs.measure(storage);
assert.equal(report.kinds['Synthetic Box']?.keys, 2, 'browser-storage must classify using opcAppMetadata.storage_families');
assert.equal(report.kinds['Fallback Other']?.keys, 1);

// view-history.js checks: custom skip_headings + note_limit from opcAppMetadata
const vh = ctx.opcViewHistory;
assert.ok(vh && typeof vh.descriptionLine === 'function', 'opcViewHistory.descriptionLine missing');
assert.equal(vh.descriptionLine('## CustomSkip\nReal second line'), 'Real second line',
  'view-history.js must skip headings supplied by opcAppMetadata.view_summary.skip_headings');
assert.equal(vh.descriptionLine('## Task\nSecond line'), 'Task',
  'view-history.js must NOT use hardcoded Task skip heading when omitted from injected metadata');
console.log('STORAGE_AND_VH_OK');
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"browser-storage/view-history Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "STORAGE_AND_VH_OK" in proc.stdout
