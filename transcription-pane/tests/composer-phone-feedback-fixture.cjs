'use strict';
// Actual phone, ports, view and transport over closed IO. No startup, private
// product exports, substituted composer or live provider.
const vm = require('node:vm');
const {element, read} = require('./dictation-scopes-fixture.cjs');
const tick = () => new Promise(resolve => setImmediate(resolve));
let appMetadataSeam = null;
function appMetadata() {
  if (!appMetadataSeam) appMetadataSeam = require('./_app_metadata_fixture.cjs').metadataApi();
  return appMetadataSeam;
}
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {promise, resolve};
}
function phone({providerText = 'Clean words.', holdProvider = false, holdSend = false, refuse = false, refuseProvider = false} = {}) {
  const elements = new Map(), store = new Map([['refine_anthropic_api_key', 'offline-not-a-key']]);
  const urls = [], providers = [], sends = [];
  const providerHold = deferred(), sendHold = deferred();
  const doc = {hidden: false, activeElement: null, addEventListener() {}, removeEventListener() {},
    querySelector() { return null; }, querySelectorAll() { return []; }};
  doc.createElement = tag => element(tag, doc);
  doc.body = element('body', doc); doc.activeElement = doc.body;
  const el = id => {
    if (!elements.has(id)) { const node = element('div', doc); node.id = id; elements.set(id, node); }
    return elements.get(id);
  };
  doc.getElementById = el;
  el('m-composer-problem').hidden = true;
  const problem = element('span', doc); problem.className = 'm-problem-text'; el('m-composer-problem').append(problem);
  const target = {source: 'host', backend: 'claude', role: 'Manager', scope: 'main',
    uuid: '11111111-1111-4111-8111-111111111111', executionId: 'cc-11111111-1111-4111-8111-111111111111',
    generation: 1, targetRef: 'inert-target', capabilities: {send: true, nativeInput: true, controls: true}, lifecycle: 'alive'};
  const pin = {leafRef: 'inert-leaf', fileEpoch: 'inert-file', contextIdentity: 'inert-context'};
  const json = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data), json: async () => data});
  const timers = new Map(); let seq = 0;
  const ctx = {URL, TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams,
    crypto: require('node:crypto').webcrypto, document: doc, navigator: {},
    window: {matchMedia: () => ({matches: true, addEventListener() {}}), addEventListener() {}},
    localStorage: {get length() { return store.size; }, key: i => [...store.keys()][i] ?? null,
      getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k)},
    setTimeout(fn, ms) { const id = ++seq; timers.set(id, {fn, ms}); return id; },
    clearTimeout(id) { timers.delete(id); }, setInterval() { throw new Error('No phone provider deadline'); },
    fetch: async (url, options = {}) => {
      url = String(url); urls.push(url);
      if (url === '/api/app/metadata') return json(appMetadata().get());
      if (url.startsWith('/api/claude/context?')) {
        const history = '[USER]\nQuestion\n\n[ASSISTANT]\nAnswer';
        return json({...target, ...pin, schemaVersion: 1, status: 'stored', targetRevision: 0, historyMode: 'whole',
          history, historyBoundaries: [], historyTurns: 0, users: 0, historyBytes: Buffer.byteLength(history),
          text: history, bytes: Buffer.byteLength(history), leafUuid: null});
      }
      if (url.startsWith('/api/claude/events?')) return json({...target, ...pin, schemaVersion: 1, status: 'complete', events: [],
        targetInfo: {...target, ...pin, schemaVersion: 1}});
      if (url.startsWith('/api/claude/state?')) return json({...target, schemaVersion: 1, liveState: {busy: false}});
      if (url === '/api/send') {
        const body = JSON.parse(options.body); sends.push(body);
        if (holdSend) await sendHold.promise;
        if (refuse) return json({error: 'Inert host refusal'}, 409);
        return json({schemaVersion: 1, message: {id: 'msg_offline', key: body.messageUuid, target: body.target,
          original: body.original, submitted: body.submitted}});
      }
      if (url === '/api/v2/managers') return json({schemaVersion: 1, managers: []});
      if (url.startsWith('/api/v2/sessions/')) {
        const sid = decodeURIComponent(url.slice('/api/v2/sessions/'.length).split(/[?#]/)[0]);
        return json({schemaVersion: 1, session: {id: sid, runtime: target.backend || 'claude', role: 'manager',
          display_name: target.title || 'Manager', state: 'open', generation: target.generation ?? 1,
          turn_live: false, context: null, model: null}});
      }
      if (url !== '/api/note-writer') throw new Error('Unexpected closed IO: ' + url);
      providers.push(JSON.parse(options.body));
      if (holdProvider) await providerHold.promise;
      if (refuseProvider) return json({schemaVersion: 1, error: 'Inert provider refusal'}, 400);
      return json({schemaVersion: 1, text: providerText});
    }};
  Object.defineProperty(ctx, 'opcAppMetadata', {enumerable: true, configurable: true, get: appMetadata});
  vm.createContext(ctx);
  vm.runInContext(['conversation-reader.js', 'refine-defaults.js', 'refine-core.js', 'refine-settings.js',
    'context-service.js', 'structure-pass.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js',
    'phone-composer.js', 'composer-delivery.js'].map(read).join('\n;\n') + '\n;\n' +
    read('m.js').replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone = phoneManager;', ctx);
  // The page boot has already settled the live model catalog before any tap; hydrate the
  // descriptor synchronously from the real /api/app/metadata payload so every tap sees it.
  ctx.opcModelDescriptors.hydrate(appMetadata().get());
  const c = ctx.opcComposer.get();
  ctx.opcComposerView.mount({composer: c, box: 'main', textarea: el('m-draft'), document: doc});
  const id = c.state().shown.main;
  ctx.phone.state.target = target; ctx.phone.state.selected = target.executionId;
  return {ctx, c, id, target, el, store, providers, sends, urls,
    type(text) { c.type(id, text); el('m-draft').setSelectionRange(0, 0); },
    releaseProvider: () => providerHold.resolve(), releaseSend: () => sendHold.resolve(),
    async until(predicate) { for (let i = 0; i < 200; i++) { if (predicate()) return; await tick(); } throw new Error('Closed IO boundary was not reached: ' + el('m-status').textContent); }};
}
module.exports = {phone, tick};
