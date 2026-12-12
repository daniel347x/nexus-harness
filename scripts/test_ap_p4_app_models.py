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

def test_at_ap07_browser_loading_live_getters_healthy_and_error_states():
    """AT-AP07 (0, 1, 2, 3): standalone refine-core.js frozen live THINK_LEVELS getter with zero
    side effects; pre-fetch 'loading' state across refine-settings/note-editor/reply/read-aloud;
    'loading' -> 'ready' subscribe() repaint & ready() await; synthetic healthy descriptor;
    triggers (a) 503/network failure, (b) malformed payload atomic rejection, (c) stale localStorage."""
    assert MODELS_JSON.is_file(), f"missing {MODELS_JSON}"
    js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(process.cwd(), 'transcription-pane', 'static');
const modelsJson = JSON.parse(fs.readFileSync(path.join(process.cwd(), 'config', 'models.json'), 'utf8'));
const read = (f) => fs.readFileSync(path.join(staticDir, f), 'utf8');

function mkStorage(init = {}) {
  const m = new Map(Object.entries(init));
  return {
    get length() { return m.size; },
    key: (i) => [...m.keys()][i] ?? null,
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k),
  };
}

const plain = (x) => JSON.parse(JSON.stringify(x));

// (0a) Standalone refine-core.js: frozen global, zero page/fetch/timer side effects, live THINK_LEVELS === []
{
  const effects = [];
  const forbid = (name) => () => { effects.push(name); throw new Error('unexpected ' + name); };
  const ctx = {
    TextEncoder, TextDecoder, AbortController, DOMException,
    fetch: forbid('fetch'), setInterval: forbid('setInterval'), clearInterval: forbid('clearInterval'),
    setTimeout: forbid('setTimeout'), clearTimeout: forbid('clearTimeout'),
  };
  for (const k of ['document', 'localStorage', 'state', 'main']) {
    Object.defineProperty(ctx, k, { get: forbid(k) });
  }
  vm.createContext(ctx);
  const before = Object.keys(ctx);
  vm.runInContext(read('refine-defaults.js') + '\n' + read('refine-core.js'), ctx);
  const added = Object.keys(ctx).filter((k) => !before.includes(k));
  assert.deepEqual(added, ['opcRefineCore']);
  assert.equal(Object.isFrozen(ctx.opcRefineCore), true);
  assert.deepEqual(plain(ctx.opcRefineCore.THINK_LEVELS), []);
  assert.equal(Object.isFrozen(ctx.opcRefineCore.THINK_LEVELS), true);
  assert.deepEqual(effects, []);
}

// (0b) Async browser boot 'loading' -> 'ready', subscribe() notification, live getters, and ready()
async function runAsyncChecks() {
  let resolveFetch;
  const fetchPromise = new Promise((res) => { resolveFetch = res; });
  const fetchUrls = [];
  const sandbox = {
    console, TextEncoder, TextDecoder, AbortController, DOMException,
    URL, URLSearchParams, setTimeout, clearTimeout, setInterval, clearInterval,
    document: { visibilityState: 'visible', addEventListener() {} },
    localStorage: mkStorage(),
    fetch: (url) => { fetchUrls.push(String(url)); return fetchPromise; },
  };
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(
    read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' + read('refine-settings.js'),
    sandbox,
    { filename: 'boot.vm.js' },
  );
  const desc = sandbox.opcModelDescriptors;
  assert.ok(desc, 'refine-settings.js must export globalThis.opcModelDescriptors');
  assert.equal(desc.state.status, 'loading');
  assert.equal(desc.state.models, null);
  assert.ok(fetchUrls.some((u) => u.includes('/api/app/metadata')), 'browser boot must fetch /api/app/metadata');

  // Pre-hydration live getters never throw or return undefined
  assert.deepEqual(plain(sandbox.opcRefineCore.THINK_LEVELS), []);
  assert.deepEqual(plain(sandbox.opcRefineResolver.PROVIDERS), {});
  assert.deepEqual(plain(sandbox.opcRefineResolver.DEFAULT_MODELS), {});
  assert.deepEqual(plain(sandbox.opcRefineResolver.WRITER_MODEL_OPTIONS), []);
  assert.deepEqual(plain(sandbox.opcRefineResolver.WRITER_THINKING_OPTIONS), []);
  assert.equal(sandbox.opcRefineResolver.WRITER_DEFAULTS, null);

  const statesSeen = [];
  desc.subscribe((st) => statesSeen.push(st.status));

  // Resolve boot fetch with synthetic healthy descriptor
  const synth = structuredClone(modelsJson);
  synth.efforts.canonical = ['low', 'medium', 'high', 'xhigh', 'max', 'ultra'];
  synth.efforts.labels.ultra = 'ultra';
  synth.refine.providers.anthropic.models.push('claude-opus-9-9');
  synth.refine.providers.anthropic.default_model = 'claude-opus-9-9';
  synth.refine.output_policies.overrides.push({
    provider: 'anthropic', model: 'claude-opus-9-9', default_tokens: 96000, max_tokens: 96000,
  });
  synth.refine.think_clamps.push({
    match_kind: 'substring', tokens: ['synthclamp'], from: 'high', to: 'low',
  });
  synth.refine.anthropic_display_pricing.exact['claude-opus-9-9'] = [3.0, 15.0, 0.15];
  synth.claude_max.note_writer.options.push({ id: 'claude-opus-9-9', label: 'Opus 9.9' });

  resolveFetch({
    ok: true,
    status: 200,
    json: async () => ({ schema_version: 1, models: synth }),
  });

  const settled = await desc.ready();
  assert.equal(settled.status, 'ready');
  assert.ok(statesSeen.includes('ready'), 'subscribe() must fire on loading -> ready transition');

  // (1) Live getters & helpers now reflect synthetic descriptor with zero JS edits
  assert.ok(sandbox.opcRefineCore.THINK_LEVELS.includes('ultra'));
  assert.equal(sandbox.opcRefineResolver.DEFAULT_MODELS.anthropic, 'claude-opus-9-9');
  assert.equal(sandbox.opcRefineCore.refineOutputPolicy('anthropic', 'claude-opus-9-9').maxTokens, 96000);
  assert.equal(sandbox.opcRefineCore.thinkClampFor('my-synthclamp-v1', 'high'), 'low');
  const cost = sandbox.opcRefineCore.estimateAnthropicCost('claude-opus-9-9', {
    input_tokens: 1_000_000, output_tokens: 0, cache_read_input_tokens: 0,
  });
  assert.equal(cost, 3.0);

  // (3) Trigger (c): stale localStorage on healthy descriptor marks invalidFields and surfaces substitutionNote
  const staleStore = mkStorage({
    refine_provider: 'bogus',
    refine_think_level: 'ultracode',
    refine_note_writer_model: 'retired-writer',
    refine_anthropic_model: 'claude-custom-unpriced',
  });
  const resolved = sandbox.opcRefineResolver.resolveRefineSettings(staleStore, 'app');
  assert.equal(resolved.provider, 'anthropic');
  assert.equal(resolved.thinking, 'medium');
  assert.equal(resolved.model, 'claude-custom-unpriced');
  assert.equal(resolved.provenance.model, 'override');
  assert.ok(resolved.invalidFields.provider, 'bogus provider must be marked in invalidFields');
  assert.ok(resolved.invalidFields.thinking, 'ultracode thinking must be marked in invalidFields');
  assert.ok(sandbox.opcRefineResolver.substitutionNote(resolved).length > 0);
  assert.equal(sandbox.opcRefineCore.estimateAnthropicCost('claude-custom-unpriced', {
    input_tokens: 1000, output_tokens: 100,
  }), null);
  const wr = sandbox.opcRefineResolver.resolveWriterSettings(staleStore);
  assert.ok(wr.invalidFields.model, 'retired writer model must be marked in invalidFields');

  // (2) Triggers (a) fetch failure / 503 and (b) malformed payload atomic rejection
  const bad1 = desc.validate({ schema_version: 2, models: synth });
  assert.equal(bad1.ok, false, 'schema_version: 2 must be rejected');
  const synthMissingRefine = structuredClone(synth);
  delete synthMissingRefine.refine;
  const bad2 = desc.validate({ schema_version: 1, models: synthMissingRefine });
  assert.equal(bad2.ok, false, 'missing models.refine must be rejected');

  // Reject malformed payload atomically via hydrate / retry
  let fetchMode = '503';
  sandbox.fetch = async () => {
    if (fetchMode === '503') {
      return { ok: false, status: 503, json: async () => ({ schema_version: 1, error: { code: 'models_catalog_unavailable' } }) };
    }
    return { ok: true, status: 200, json: async () => ({ schema_version: 2, models: {} }) };
  };
  await desc.retry();
  assert.equal(desc.state.status, 'unavailable');
  assert.equal(desc.state.models, null);

  fetchMode = 'malformed';
  await desc.retry();
  assert.equal(desc.state.status, 'invalid');
  assert.equal(desc.state.models, null);

  // Fresh origin under invalid/unavailable must NOT fabricate hardcoded claude-opus-5-5 or medium
  const freshStore = mkStorage();
  const freshWriter = sandbox.opcRefineResolver.resolveWriterSettings(freshStore);
  assert.equal(freshWriter.ready, false);
  assert.equal(freshWriter.model, null);
  assert.equal(freshWriter.thinking, null);
  const freshRefine = sandbox.opcRefineResolver.resolveRefineSettings(freshStore, 'app');
  assert.equal(freshRefine.model, null);
  assert.equal(freshRefine.thinking, null);
  assert.equal(freshRefine.outputTokens, null);
}

runAsyncChecks().then(() => console.log('AT_AP07_PART1_OK')).catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = _run_node_script(js)
    assert proc.returncode == 0, f"AT-AP07 part 1 failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "AT_AP07_PART1_OK" in proc.stdout


def test_at_ap07_trigger_d_models_null_refine_writer_read_aloud_and_tier1_consumers():
    """AT-AP07 (Trigger (d) Q3b + rev 5 obs 2): when models === null:
    (i) saved pane_refine_output_tokens='128000' passes verbatim (no clamp to 65536),
    (ii) unset outputTokens on OpenRouter/DeepInfra omits max_tokens cleanly from POST JSON body,
    (iii) unset outputTokens on Anthropic direct refuses BEFORE fetch (0 network calls, no HTTP 400),
    (iv) saved refine_think_level passes verbatim while unset refuses visibly and thinkingReminder === '',
    (v) explicit saved writer model+thinking returns ready=true while unset returns ready=false,
    (vi) loading note-editor.js & reply.js pre-hydration throws zero TypeError (incl. reply paint),
    (vii) app.js:4347 onchange handles policy === null cleanly (no TypeError, accepts 128000, rejects 500),
    (viii) read-aloud.js:279 withChoice preserves valid saved transport provider+model under models === null."""
    js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(process.cwd(), 'transcription-pane', 'static');
const read = (f) => fs.readFileSync(path.join(staticDir, f), 'utf8');

function mkStorage(init = {}) {
  const m = new Map(Object.entries(init));
  return {
    get length() { return m.size; },
    key: (i) => [...m.keys()][i] ?? null,
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k),
  };
}

async function main() {
  // Boot offline VM with models === null (status: 'unavailable')
  const ctx = {
    console, TextEncoder, TextDecoder, AbortController, DOMException,
    URL, URLSearchParams, setTimeout, clearTimeout, setInterval, clearInterval,
  };
  ctx.globalThis = ctx;
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(
    read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' + read('refine-settings.js'),
    ctx,
    { filename: 'trigger-d.vm.js' },
  );
  const desc = ctx.opcModelDescriptors;
  assert.ok(desc, 'missing opcModelDescriptors');
  desc.setFailure('HTTP 503', 503);
  assert.equal(desc.state.status, 'unavailable');
  assert.equal(desc.state.models, null);

  const core = ctx.opcRefineCore;
  const res = ctx.opcRefineResolver;

  // refineOutputPolicy returns null (never revives 8192/65536/128000)
  assert.equal(core.refineOutputPolicy('anthropic', 'claude-opus-5-5'), null);
  assert.equal(core.refineOutputPolicy('openrouter', 'anthropic/claude-opus-5.5'), null);

  // (i) Saved 128000 passes through verbatim with zero upper clamp
  const s128 = mkStorage({
    refine_provider: 'anthropic',
    refine_anthropic_model: 'claude-opus-5-5',
    refine_think_level: 'xhigh',
    pane_refine_output_tokens: '128000',
  });
  const out128 = res.outputTokensFor(s128, 'anthropic', 'claude-opus-5-5');
  assert.equal(out128.outputTokens, 128000);
  assert.equal(out128.provenance, 'saved-unvalidated');
  assert.equal(out128.invalid, null);

  const thSaved = res.thinkingFor(s128);
  assert.equal(thSaved.thinking, 'xhigh');
  assert.equal(thSaved.provenance, 'saved-unvalidated');
  assert.equal(core.thinkingReminder('xhigh'), '');

  // Unset thinking returns null (never guesses 'medium')
  const sNoThink = mkStorage({ refine_provider: 'openrouter', refine_openrouter_model: 'anthropic/claude-opus-5.5' });
  const thUnset = res.thinkingFor(sNoThink);
  assert.equal(thUnset.thinking, null);
  assert.equal(thUnset.provenance, 'unavailable');

  // (ii) OpenRouter with outputTokens === null OMITS max_tokens cleanly from POST JSON body
  const sentBodies = [];
  const okRouterTransport = async (_url, init) => {
    sentBodies.push(JSON.parse(init.body));
    return {
      ok: true,
      status: 200,
      json: async () => ({ choices: [{ finish_reason: 'stop', message: { content: 'clean output' } }], usage: {} }),
    };
  };
  await core.callOnce({
    provider: 'openrouter',
    model: 'anthropic/claude-opus-5.5',
    apiKey: 'offline-key',
    system: 'sys',
    user: 'usr',
    thinking: 'high',
    outputTokens: null,
  }, { transport: okRouterTransport });
  assert.equal(sentBodies.length, 1);
  assert.equal('max_tokens' in sentBodies[0], false, 'OpenRouter must omit max_tokens when outputTokens === null');

  // (iii) Anthropic direct with outputTokens === null refuses BEFORE any transport call (0 fetch calls)
  let anthropicFetchCount = 0;
  await assert.rejects(
    () => core.callOnce({
      provider: 'anthropic',
      model: 'claude-opus-5-5',
      apiKey: 'offline-key',
      system: 'sys',
      user: 'usr',
      thinking: 'high',
      outputTokens: null,
    }, { transport: async () => { anthropicFetchCount++; throw new Error('must not be called'); } }),
    (err) => /metadata|output_tokens|max_tokens/i.test(String(err?.message || err)),
    'Anthropic direct with outputTokens === null must refuse visibly before fetch',
  );
  assert.equal(anthropicFetchCount, 0, 'Anthropic direct refusal must happen before any network call');

  // (iv) Explicit saved writer model+thinking returns ready: true; unset returns ready: false
  const sWriter = mkStorage({
    refine_note_writer_model: 'claude-opus-5-5',
    refine_note_writer_thinking: 'high',
  });
  const wSaved = res.resolveWriterSettings(sWriter);
  assert.equal(wSaved.ready, true);
  assert.equal(wSaved.model, 'claude-opus-5-5');
  assert.equal(wSaved.thinking, 'high');
  assert.equal(wSaved.provenance.descriptor, 'unavailable');

  // (v) Load note-editor.js and reply.js BEFORE hydration: zero TypeError, zero parse-time snapshot
  const neCtx = { console, TextEncoder, TextDecoder };
  neCtx.globalThis = neCtx;
  vm.createContext(neCtx);
  vm.runInContext(
    read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' + read('refine-settings.js') + '\n'
    + read('context-service.js') + '\n' + read('edit-records.js') + '\n'
    + read('note-editor.js') + '\n' + read('reply.js'),
    neCtx,
    { filename: 'note-reply-prehydrate.vm.js' },
  );
  assert.equal(neCtx.opcRefineCore.THINK_LEVELS.length, 0);
  assert.ok(neCtx.opcNoteEditor && neCtx.opcReply);

  // (vi) Verify static guards on Tier-1 JS files: zero parse-time snapshots, app.js:4347 policy === null guard,
  // read-aloud.js:279 withChoice transport check (isTransportProvider)
  assert.equal(typeof core.isTransportProvider, 'function', 'opcRefineCore must export isTransportProvider(p)');
  assert.equal(core.isTransportProvider('anthropic'), true);
  assert.equal(core.isTransportProvider('openrouter'), true);
  assert.equal(core.isTransportProvider('deepinfra'), true);
  assert.equal(core.isTransportProvider('bogus'), false);

  const appSrc = read('app.js');
  assert.doesNotMatch(appSrc, /\bconst\s+PROVIDERS\s*=\s*opcRefineResolver\.PROVIDERS\b/);
  const mSrc = read('m.js');
  assert.doesNotMatch(mSrc, /\bconst\s+DEFAULT_MODELS\s*=\s*opcRefineResolver\.DEFAULT_MODELS\b/);
  const neSrc = read('note-editor.js');
  assert.doesNotMatch(neSrc, /\bconst\s+WRITER_MODELS\s*=\s*opcRefineResolver\.WRITER_MODEL_OPTIONS\b/);
  assert.doesNotMatch(neSrc, /\bconst\s+WRITER_THINKING\s*=\s*opcRefineResolver\.WRITER_THINKING_OPTIONS\b/);
  const raSrc = read('read-aloud.js');
  assert.doesNotMatch(raSrc, /\bconst\s+DEFAULT_MODELS\s*=\s*opcRefineResolver\.DEFAULT_MODELS\b/);
  assert.doesNotMatch(raSrc, /\bconst\s+PROVIDER_LABEL\s*=\s*\{/);

  // Direct behavioral proof on read-aloud.js:279 withChoice under models === null
  // Load read-aloud.js in a minimal VM where models === null (live DEFAULT_MODELS is {})
  const raCtx = {
    console, TextEncoder, TextDecoder, AbortController, DOMException,
    URL, URLSearchParams, setTimeout, clearTimeout, setInterval, clearInterval,
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    localStorage: mkStorage({
      refine_provider: 'anthropic',
      refine_anthropic_model: 'claude-opus-5-5',
      refine_openrouter_api_key: 'or-key-saved',
      pane_refine_output_tokens: '24000',
    }),
  };
  raCtx.globalThis = raCtx;
  raCtx.window = raCtx;
  vm.createContext(raCtx);
  // Expose internal withChoice & chosenThinking cleanly for verification if exported, OR verify via instrumented wrap
  const raInstrumented = read('read-aloud.js').replace(
    /function withChoice\(/,
    'globalThis.__testWithChoice = withChoice; globalThis.__testChosenThinking = chosenThinking; function withChoice(',
  );
  vm.runInContext(
    read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' + read('refine-settings.js') + '\n' + raInstrumented,
    raCtx,
    { filename: 'read-aloud-trigger-d.vm.js' },
  );
  raCtx.opcModelDescriptors.setFailure('HTTP 503', 503);
  assert.deepEqual(JSON.parse(JSON.stringify(raCtx.opcRefineResolver.DEFAULT_MODELS)), {});
  assert.equal(raCtx.__testChosenThinking('medium', { thinking: 'xhigh' }), 'xhigh');
  const baseSettings = { provider: 'anthropic', model: 'claude-opus-5-5', thinking: 'medium', apiKey: 'ant-key', outputTokens: 24000 };
  const chosen = raCtx.__testWithChoice(baseSettings, {
    provider: 'openrouter',
    model: 'anthropic/claude-sonnet-5',
    thinking: 'high',
  });
  assert.equal(chosen.provider, 'openrouter', 'withChoice must preserve valid saved transport provider when models === null');
  assert.equal(chosen.model, 'anthropic/claude-sonnet-5');
  assert.equal(chosen.thinking, 'high');
  assert.equal(chosen.outputTokens, 24000);

  // When a saved transport provider lacks both choice.model and refine_<p>_model under models === null,
  // withChoice must NOT silently drop to Refine or send model: undefined!
  let lackedModelRejected = false;
  let lackedResult = null;
  try {
    lackedResult = raCtx.__testWithChoice(baseSettings, { provider: 'deepinfra', model: '' });
  } catch (err) {
    lackedModelRejected = /metadata|model/i.test(String(err?.message || err));
  }
  assert.ok(
    lackedModelRejected || (lackedResult && (lackedResult.model === null || lackedResult.unavailable || lackedResult.error)),
    'withChoice under models === null with saved transport provider lacking model must refuse visibly instead of falling back to Refine or sending undefined',
  );

  // Verify app.js $('output-tokens').onchange handles policy === null without dereferencing policy.maxTokens
  const onchangeMatch = appSrc.match(/\$\(['"]output-tokens['"]\)\.onchange\s*=\s*\([^)]*\)\s*=>\s*\{[\s\S]*?\n  \};/);
  assert.ok(onchangeMatch, 'app.js must define $("output-tokens").onchange');
  const onchangeBlock = onchangeMatch[0];
  // Execute the extracted onchange handler in a clean sandbox with policy === null (throws TypeError if unguarded!)
  const savedTokens = [];
  const statuses = [];
  let renderedCount = 0;
  const ocSandbox = {
    Number,
    String,
    $: () => ({}),
    getProvider: () => 'anthropic',
    getModel: () => 'claude-opus-5-5',
    refineOutputPolicy: () => null,
    ls: { set: (k, v) => savedTokens.push([k, v]) },
    K: { outputTokens: 'pane_refine_output_tokens' },
    renderOutputSettings: () => { renderedCount++; },
    status: (msg, cls) => statuses.push([msg, cls]),
  };
  let handlerFn = null;
  ocSandbox.$ = () => ({ set onchange(fn) { handlerFn = fn; } });
  vm.createContext(ocSandbox);
  vm.runInContext(onchangeBlock, ocSandbox);
  assert.equal(typeof handlerFn, 'function');
  handlerFn({ target: { value: '128000' } });
  assert.deepEqual(savedTokens, [['pane_refine_output_tokens', '128000']], 'policy === null must save 128000 verbatim');
  assert.equal(renderedCount, 1);
  handlerFn({ target: { value: '500' } });
  assert.equal(savedTokens.length, 1, 'policy === null must reject values < 1024');
  assert.ok(statuses.some(([, cls]) => cls === 'err'), 'values < 1024 must report error status');
}

main().then(() => console.log('AT_AP07_PART2_OK')).catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = _run_node_script(js)
    assert proc.returncode == 0, f"AT-AP07 part 2 failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "AT_AP07_PART2_OK" in proc.stdout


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
