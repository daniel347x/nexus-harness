// Offline VM and provider-stream fixtures. Fake API key string; never any external fetch.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
const reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const defaults = fs.readFileSync(path.join(__dirname, '../static/refine-defaults.js'), 'utf8');
const core = fs.readFileSync(path.join(__dirname, '../static/refine-core.js'), 'utf8');
const settings = fs.readFileSync(path.join(__dirname, '../static/refine-settings.js'), 'utf8');
// U31 T6: the real context service when this checkout has it, nothing before the module exists. Test-only bootstrap, never a fake service.
const contextService = (() => {
  try { return fs.readFileSync(path.join(__dirname, '../static/context-service.js'), 'utf8'); } catch (_) { return ''; }
})();
const ocManager = fs.readFileSync(path.join(__dirname, '../static/opencode-manager.js'), 'utf8');
const browserStorage = fs.readFileSync(path.join(__dirname, '../static/browser-storage.js'), 'utf8');
// The page's one metadata authority (static/app-metadata.js in a browser) for these VMs: the shared fixture's
// real payload (tests/_app_metadata_fixture.cjs builds it from transcription-pane/app_metadata.py, once per
// process) exposed through the same get()/ready() seam the page loader and the acceptance tests provide. No
// descriptor list is mirrored here. Built on first read only, so a VM test that never touches storage diagnostics
// pays nothing.
let appMetadataSeam = null;
function appMetadata() {
  if (!appMetadataSeam) appMetadataSeam = require('./_app_metadata_fixture.cjs').metadataApi();
  return appMetadataSeam;
}
const contentText = content => typeof content === 'string' ? content : content.map(block => block.text).join('');
const sseFrame = e => `event: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`;
function messageEvents(response) {
  const j = response || {};
  if (j.error) return [{ type: 'error', error: j.error }];
  const events = [{ type: 'message_start', message: {
    ...j, id: 'msg_offline', type: 'message', role: 'assistant', content: [], stop_reason: null,
    usage: { input_tokens: 100, output_tokens: 1, ...j.usage },
  } }];
  for (const [index, content_block] of (j.content || []).entries()) {
    events.push({ type: 'content_block_start', index, content_block }, { type: 'content_block_stop', index });
  }
  events.push({ type: 'message_delta', delta: { stop_reason: j.stop_reason }, usage: { output_tokens: 10 } }, { type: 'message_stop' });
  return events;
}
function streamResponse(input, { sizes = [4096], chunks, readHook, failAt = -1, onCancel } = {}) {
  const raw = typeof input === 'string' ? input : input.map(sseFrame).join('');
  if (!chunks) {
    const bytes = new TextEncoder().encode(raw); chunks = [];
    for (let offset = 0, i = 0; offset < bytes.length; i++) {
      const size = sizes[i % sizes.length]; chunks.push(bytes.subarray(offset, offset + size)); offset += size;
    }
  }
  let index = 0;
  const body = new ReadableStream({
    async pull(controller) {
      if (readHook) await readHook(index);
      if (index === failAt) { controller.error(new Error('offline network read failure')); return; }
      if (index >= chunks.length) { controller.close(); return; }
      controller.enqueue(chunks[index++]);
    },
    cancel() { if (onCancel) onCancel(); },
  });
  return { ok: true, headers: new Headers({ 'Content-Type': 'text/event-stream; charset=utf-8' }), body };
}

// U31 T6(b): the plain-session context route's reply (/api/opencode/context?id=…&historyMode=…, P2).
// A fixture states the settled prose it serves; the route-shaped fields follow from it: UTF-8 bytes and
// one cumulative UTF-16 end per block, exactly as the server's own history serialization reports them.
function plainSessionReply(sessionId, historyMode, spec) {
  const stated = typeof spec === 'string' ? { text: spec } : (spec || {});
  const text = typeof stated.text === 'string' ? stated.text : '';
  const blocks = text ? text.split('\n\n---\n\n') : [];
  let end = 0;
  const historyBoundaries = blocks.map((block, index) => {
    end += (index ? '\n\n---\n\n'.length : 0) + block.length;
    return { id: 'b' + (index + 1), end };
  });
  return { schemaVersion: 1, backend: 'opencode', sessionId, text, bytes: Buffer.byteLength(text, 'utf8'),
    historyMode, historyBoundaries,
    users: Number.isInteger(stated.users) ? stated.users : blocks.filter(block => block.startsWith('[USER]')).length,
    ...(Number.isInteger(stated.readAt) ? { readAt: stated.readAt } : {}) };
}

function pane({ provider = 'anthropic', response, clipboardFails = false, storage, fetchHook, responseHook, manualTimers = false, coreHook, plainContext } = {}) {
  storage ||= new Map();
  // The retired client message route and P2's plain route answer from the same test, so fixture-only changes stay green at either revision.
  const plainSessions = new Map();
  if (plainContext && typeof plainContext === 'object') for (const [sid, spec] of Object.entries(plainContext)) plainSessions.set(sid, spec);
  storage.set('refine_provider', provider);
  storage.set(`refine_${provider}_api_key`, 'offline-fixture-not-a-key');
  const elements = new Map(), requests = [], copies = [], heldDialogs = [];
  const pendingTimers = [];
  const el = id => {
    if (!elements.has(id)) elements.set(id, {
      value: '', textContent: '', innerHTML: '', selectionStart: 0, selectionEnd: 0,
      style: { setProperty() {}, removeProperty() {} }, options: [], dataset:{},
      get ownerDocument() { return ctx.document; },
      replaceChildren(...children) { this.children=children; this.options=children; this.value=children[0]?.value || ''; },
      focus() {}, setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
      add(o) { this.options.push(o); if (!this.value) this.value = o.value; }, showModal() {}, close() {}, addEventListener(name, fn) { this['on'+name] = fn; },
    });
    return elements.get(id);
  };
  let failWrite = false;
  const ctx = {
    document: { getElementById: el, addEventListener() {} }, TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams, crypto:webcrypto,
    localStorage: { get length() { return storage.size; }, key: i => [...storage.keys()][i] ?? null,
      getItem: k => storage.get(k) ?? null, setItem: (k, v) => {
      if (failWrite) throw new Error('fixture quota exceeded'); storage.set(k, v);
    }, removeItem: k => storage.delete(k) },
    navigator: { clipboard: { writeText: async t => { copies.push(t); if (clipboardFails) throw new Error('denied'); } } },
    confirm: () => true, prompt: () => { throw new Error('no live keys'); },
    // UI reachability is exercised on the actual pages; VM release tests record the same explanation payload.
    opcStatusToast: {confirmHeldSend: async details => { heldDialogs.push(details); return true; }},
    Option: function(text, value) { this.text = text; this.value = value; },
    setInterval: () => 1, clearInterval() {},
    setTimeout: manualTimers ? ((fn) => { pendingTimers.push(fn); return pendingTimers.length; }) : (() => 1),
    clearTimeout() {},
    fetch: async (url, options) => {
      requests.push([url, options?.body && JSON.parse(options.body)]);
      if (fetchHook) await fetchHook(ctx, url);
      if (url === '/oc/api/session/active') return { ok: true, json: async () => ({ data: {} }) };
      if (url === '/api/send') return { ok: true, json: async () => ({ data: { id: 'offline-id' }, thinking: 'unchanged' }) };
      if (url.startsWith('/api/opencode/context?')) {
        const query = new URLSearchParams(url.slice(url.indexOf('?') + 1)), sid = query.get('id');
        if (!plainSessions.has(sid)) throw new Error('no plain-session context fixture for ' + url);
        const spec = plainSessions.get(sid);
        return { ok: true, json: async () => plainSessionReply(sid, query.get('historyMode') || 'whole', spec) };
      }
      if (!url.startsWith('https://')) throw new Error('unexpected offline request ' + url);
      if (responseHook) return responseHook(ctx, url, options);
      return provider === 'anthropic' ? streamResponse(messageEvents(response)) : { ok: true, json: async () => response };
    },
  };
  ctx.window = ctx;
  // static/app-metadata.js supplies this in the browser; lazily, so a VM test that never reads storage diagnostics
  // does not build the metadata payload. The shared fixture's get()/ready() seam reads the real registries.
  Object.defineProperty(ctx, 'opcAppMetadata', {enumerable: true, configurable: true, get: appMetadata});
  vm.createContext(ctx);
  const models = JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8'));
  // Inherit a ready same-origin descriptor so this offline page has no boot fetch or timer.
  ctx.parent = { opcModelDescriptors: { state: { status: 'ready', models } } };
  vm.runInContext(defaults + '\n' + core + '\n' + settings + (contextService ? '\n' + contextService : ''), ctx);
  vm.runInContext(browserStorage, ctx);
  vm.runInContext(ocManager, ctx);
  if (coreHook) coreHook(ctx);
  vm.runInContext(reader, ctx);
  vm.runInContext(app.replace(/main\(\);\s*$/, '') + '\nthis.api = {state, K, refine, send, retainOriginal, readOriginals, responseText, callWithRetry, callOnce, readAnthropicStream, showRecovery, saveDraft, buildContext, getOutputTokens, refineOutputPolicy, renderOutputSettings, wireSettings, freezeRefineTarget, sameRefineTarget, revalidateRefineTarget, draftChanged, invalidateTarget, renderTarget, refreshContext, wire, validatedClaudeTarget, setBackend, pollWatcher, renderClaudeLayout, sendClaude, pollClaudeManager, controlClaude, initializeClaudeJournal, saveClaudeJournal, renderClaudeManager, isClaudeManager, reconnectableManager, sleepingManagerText, endedManagerText, validateReconnect, awaitReconnectedManager, blockClaudeTarget, reselectCurrentManager, acceptClaudeTarget, initializeTargetState, hostSessionMatches, openNewManager, launchNewManager, adoptLaunchedManager, renderNewManager, restoreLaunch, handleTargetMessage, claudeBusy, claudeSteerBlock, paintDetailsSummary, pendingConversationSend, stuckClaudeSend, releaseClaudeSend, exportClearClaudeJournal, replayExclusions, copyText, status, resolveStatus};', ctx);
  vm.runInContext('Object.assign(this.api,{openCodeManagerApi,acceptOpenCodeManager,sendOpenCodeManager,controlOpenCodeManager,pollOpenCodeManager,applyOpenCodeSendReceipt,launchOpenCodeManager,adoptOpenCodeLaunch,newManagerRuntime,selectedOpenCodeModel,fillOpenCodeModels,loadOpenCodeManagerCatalog,syncComposerCardWatch,applyClaudeCard,hasPendingClaudeWork})',ctx);
  return { ctx, api: ctx.api, box: el('transcript'), el, requests, copies, heldDialogs, storage,
    // U31 T6(b): what the plain-session context route answers for one OpenCode session (prose only; the reply is route-shaped).
    plainContext: (sid, spec) => { plainSessions.set(sid, spec); },
    failWrites: () => { failWrite = true; },
    // Manual-timer mode: reconnect readiness sleeps are driven explicitly by the test.
    fireTimers: async () => { for (const fn of pendingTimers.splice(0)) fn(); await new Promise((resolve) => setImmediate(resolve)); },
    pendingTimers: () => pendingTimers.length };
}
module.exports = { pane, sseFrame, messageEvents, streamResponse, contentText };
