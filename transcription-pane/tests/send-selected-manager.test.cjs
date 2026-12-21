'use strict';
// Send rev 3 Leg 2 real-function regressions ([ap:OL185V], [ap:YG9QYY] §§5.3-5.4, [ap:40FSLF] Tests 3 & 4).
// Drives actual worktree app.js, opencode-manager.js, sessions.js, m.js, index.html, and m.html
// against real Room GET /api/v2/sessions/<sid> and GET /api/v2/managers payload shapes
// (zero retired data.target, zero witness, zero live network/provider calls).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');
const { pane } = require('./pane-fixture.cjs');
const { metadataApi } = require('./_app_metadata_fixture.cjs');

const WT_PANE = path.resolve(__dirname, '..');
const WT_ROOT = path.resolve(WT_PANE, '..');
const STATIC_DIR = path.join(WT_PANE, 'static');
const readStatic = name => fs.readFileSync(path.join(STATIC_DIR, name), 'utf8');
const MODELS = JSON.parse(fs.readFileSync(path.join(WT_ROOT, 'config/models.json'), 'utf8'));

const jsonReply = (body, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  text: async () => JSON.stringify(body),
  json: async () => body,
});

const SID_PRI_CLAUDE = 'cc-44500000-1111-4111-8111-111111111111';
const SID_FORMER_CLAUDE = 'cc-44400000-2222-4222-8222-222222222222';
const SID_SUB_CLAUDE = 'cc-445a0000-3333-4333-8333-333333333333';
const SID_PRI_NEON = 'agy-44600000-4444-4444-8444-444444444444';
const SID_SUB_NEON = 'agy-446a0000-5555-4555-8555-555555555555';
const SID_OC_PRI = 'ses_ocprimary00001';
const SID_OC_SUB = 'ses_ocsubsess00002';
const SID_OC_WORKER = 'ses_ocworker000003';
const SID_PURGED_CLAUDE = 'cc-44300000-6666-4666-8666-666666666666';
const SID_ARCHIVED = 'cc-40000000-7777-4777-8777-777777777777';

function roomSessionPayload(overrides) {
  const id = overrides.id;
  const runtime = overrides.runtime || 'claude';
  const session = {
    id,
    runtime,
    native_id: overrides.native_id || 'native-' + id,
    program: null,
    socket: null,
    parent: null,
    parent_id: null,
    role: overrides.role !== undefined ? overrides.role : 'manager',
    row: null,
    seat: overrides.seat !== undefined ? overrides.seat : null,
    seat_number: overrides.seat_number !== undefined ? overrides.seat_number : null,
    holds_seat: overrides.holds_seat !== undefined ? overrides.holds_seat : false,
    is_primary: overrides.is_primary !== undefined ? overrides.is_primary : false,
    // [ap:40QKKD] §2.2: Room projects lifecycle facts; V2's state mirrors live_state.
    state: overrides.state !== undefined ? overrides.state : overrides.live_state === 'stopped' ? 'closed' : 'open',
    live_state: overrides.live_state !== undefined ? overrides.live_state : 'running',
    ended_by_act: overrides.ended_by_act !== undefined ? overrides.ended_by_act : false,
    purge_state: overrides.purge_state !== undefined ? overrides.purge_state : null,
    shows: 'alive',
    process: overrides.process !== undefined ? overrides.process : 'alive',
    turn: overrides.turn !== undefined ? overrides.turn : 'idle',
    turn_live: overrides.turn_live !== undefined ? overrides.turn_live : false,
    context: overrides.context || { state: 'unknown', occupancy_tokens: null, window_tokens: null, measured_at: null, model: overrides.model || 'claude-opus-4' },
    model: overrides.model !== undefined ? overrides.model : 'claude-opus-4',
    requested_model: overrides.model !== undefined ? overrides.model : 'claude-opus-4',
    title: overrides.title || id,
    label: overrides.title || id,
    generation: overrides.generation !== undefined ? overrides.generation : 1,
    started_at: 1800000000,
    created_at: 1800000000000,
    transcript_path: null,
    run_dir: null,
    manager_session: null,
    marks: { starred: false, pinned: false, name: null, manager_session: null, tags: [] },
    is_manager: overrides.is_manager !== undefined ? overrides.is_manager : true,
    display_name: overrides.display_name || overrides.title || id,
    ...(overrides.archived ? { copy: 'historical', archived: true } : {}),
  };
  return {
    ok: true,
    session,
    context: session.context,
    source: overrides.archived ? 'history' : 'room',
    copy: overrides.archived ? 'historical' : 'live',
    rev: 'rev-' + id,
  };
}

function managerListItem(sess) {
  return {
    id: sess.id,
    runtime: sess.runtime,
    state: sess.state,
    // [ap:40QKKD] §2.2: list fixtures carry the same first-class lifecycle facts.
    live_state: sess.live_state,
    ended_by_act: sess.ended_by_act,
    purge_state: sess.purge_state,
    shows: sess.shows,
    turn_live: sess.turn_live,
    generation: sess.generation,
    manager_session: sess.manager_session,
    display: null,
    context: sess.context,
    account: null,
    resumable: null,
    can_receive_now: null,
    seat: sess.seat,
    holds_seat: sess.holds_seat,
    is_primary: sess.is_primary === true,
    tenure_state: null,
    tenure_number: sess.seat_number,
    tenure_title: sess.label,
    title: sess.title,
    recency: sess.started_at,
    started_at: sess.started_at,
    ended_at: null,
    display_name: sess.display_name,
  };
}

function desktopHarness({ sessions = new Map(), managers = [], storage, refineGate = null } = {}) {
  const f = pane({ storage });
  vm.runInContext(readStatic('edit-records.js'), f.ctx);
  vm.runInContext(readStatic('drafts.js'), f.ctx);
  vm.runInContext(readStatic('older-manager.js'), f.ctx);
  vm.runInContext(readStatic('manager-order.js'), f.ctx);
  f.box.style.setProperty = () => {};
  const olderChildren = new Map();
  f.el('older-manager').querySelector = sel => {
    if (!olderChildren.has(sel)) olderChildren.set(sel, makeFakeElement(sel, 'span', f.ctx.document));
    return olderChildren.get(sel);
  };
  f.run = code => vm.runInContext(code, f.ctx);
  f.run("drafts = opcDrafts.create({prefix:'pane_drafts_v1', page:state.pageEpoch}); shownDraft = drafts.load($('transcript').value).id;");
  // Also expose internal helpers under test on f.api without altering production code.
  vm.runInContext(
    "Object.assign(this.api, { roomTargetFromSession, replyManagerOrigin, ensureSendTargetOptions, sendTargetLabel, sendWithStructure, refreshSelectedSession, olderManagerView, refineAndSend, targetStatusText });" +
    "if (typeof roomOpenCodeTargetFromSession === 'function') this.api.roomOpenCodeTargetFromSession = roomOpenCodeTargetFromSession;" +
    "if (typeof selectedSendableManager === 'function') this.api.selectedSendableManager = selectedSendableManager;",
    f.ctx,
  );
  const posts = [];
  const sessionPayloads = sessions;
  let managersList = managers;
  f.setManagers = list => { managersList = list; };
  f.setSession = (sid, payload) => { sessionPayloads.set(sid, payload); };
  f.posts = posts;
  f.ctx.fetch = async (url, options = {}) => {
    const u = String(url);
    if (u === '/api/send') {
      const body = JSON.parse(options.body);
      posts.push(body);
      return jsonReply({ schemaVersion: 1, message: { id: 'msg-' + posts.length, key: body.messageUuid }, created: true });
    }
    if (u === '/api/v2/managers') {
      return jsonReply({ ok: true, available: true, rev: 'mgr-rev', managers: managersList, primary_seat_number: 445, sub_session_labels: [] });
    }
    if (u.startsWith('/api/v2/sessions/')) {
      const sid = decodeURIComponent(u.slice('/api/v2/sessions/'.length).split('?')[0]);
      if (!sessionPayloads.has(sid)) return jsonReply({ ok: false, status: 'no_session_row', error: 'no recorded session for ' + sid }, 404);
      const entry = sessionPayloads.get(sid);
      return typeof entry === 'function' ? entry(u, options) : jsonReply(entry);
    }
    if (u === '/api/note-writer' || u.startsWith('https://')) {
      if (refineGate) return refineGate(u, options);
      return jsonReply({ schemaVersion: 1, text: 'Refined text.' });
    }
    throw new Error('unexpected desktop fixture request ' + u);
  };
  return f;
}

function makeFakeElement(id = '', tag = 'div', doc = null) {
  const listeners = new Map();
  const children = [];
  const el = {
    id,
    tagName: String(tag).toUpperCase(),
    value: '',
    selectionStart: 0,
    selectionEnd: 0,
    textContent: '',
    text: '',
    innerHTML: '',
    title: '',
    hidden: false,
    disabled: false,
    checked: false,
    className: '',
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
    options: [],
    children,
    attributes: {},
    classList: {
      _set: new Set(),
      add(...xs) { xs.forEach(x => this._set.add(x)); },
      remove(...xs) { xs.forEach(x => this._set.delete(x)); },
      toggle(x, force) { if (force === undefined) { if (this._set.has(x)) this._set.delete(x); else this._set.add(x); } else if (force) this._set.add(x); else this._set.delete(x); },
      contains(x) { return this._set.has(x); },
    },
    get firstChild() { return children[0] || null; },
    get lastChild() { return children[children.length - 1] || null; },
    get ownerDocument() { return doc; },
    remove() {},
    prepend(...nodes) {
      const flat = [];
      for (const n of nodes) { if (n && n._isFragment) flat.push(...n.children); else flat.push(n); }
      children.unshift(...flat);
    },
    append(...nodes) {
      for (const n of nodes) {
        if (n && n._isFragment) children.push(...n.children);
        else children.push(n);
      }
    },
    replaceChildren(...nodes) {
      children.length = 0;
      for (const n of nodes) {
        if (n && n._isFragment) children.push(...n.children);
        else children.push(n);
      }
      this.options = children;
      this.value = children[0]?.value || '';
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] ?? null; },
    addEventListener(name, fn) {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of (listeners.get(evt.type) || [])) fn(evt);
    },
    querySelector(sel) {
      const m = typeof sel === 'string' ? sel.match(/^\.([A-Za-z0-9_-]+)$/) : null;
      if (!m) return null;
      const cls = m[1];
      const walk = nodes => {
        for (const n of nodes) {
          if (n && typeof n === 'object') {
            const parts = String(n.className || '').split(/\s+/);
            if (parts.includes(cls) || n.classList?.contains?.(cls)) return n;
            if (Array.isArray(n.children)) {
              const found = walk(n.children);
              if (found) return found;
            }
          }
        }
        return null;
      };
      return walk(children);
    },
    querySelectorAll() { return []; },
    closest() { return null; },
    focus() {},
    blur() {},
    scrollIntoView() {},
    setSelectionRange() {},
  };
  return el;
}

function phoneHarness({ sessions = new Map(), managers = [], launchResponse = null, refineGate = null } = {}) {
  const storage = new Map();
  storage.set('refine_provider', 'anthropic');
  storage.set('refine_anthropic_api_key', 'offline-not-a-key');
  const elements = new Map();
  const doc = {
    hidden: false,
    activeElement: null,
    currentScript: null,
    body: null,
    documentElement: null,
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, makeFakeElement(id, id.includes('select') || id === 'm-send-target' ? 'select' : 'div', doc));
      return elements.get(id);
    },
    createElement(tag) { return makeFakeElement('', tag, doc); },
    createDocumentFragment() {
      const nodes = [];
      return { _isFragment: true, append(...xs) { nodes.push(...xs); }, get children() { return nodes; } };
    },
    addEventListener() {},
    querySelector(sel) {
      const m = typeof sel === 'string' ? sel.match(/^\.([A-Za-z0-9_-]+)$/) : null;
      if (!m) return null;
      const cls = m[1];
      const walk = nodes => {
        for (const n of nodes) {
          if (n && typeof n === 'object') {
            const parts = String(n.className || '').split(/\s+/);
            if (parts.includes(cls) || n.classList?.contains?.(cls)) return n;
            if (Array.isArray(n.children)) {
              const found = walk(n.children);
              if (found) return found;
            }
          }
        }
        return null;
      };
      return walk(children);
    },
    removeEventListener() {},
    querySelectorAll() { return []; },
  };
  doc.body = makeFakeElement('body', 'body', doc);
  doc.documentElement = makeFakeElement('html', 'html', doc);
  const posts = [];
  let managersList = managers;
  const ctx = {
    console,
    document: doc,
    location: { search: '', origin: 'http://127.0.0.1:9911', href: 'http://127.0.0.1:9911/m' },
    parent: { opcModelDescriptors: { state: { status: 'ready', models: MODELS } } },
    TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams, performance,
    crypto: webcrypto,
    localStorage: {
      get length() { return storage.size; },
      key: i => [...storage.keys()][i] ?? null,
      getItem: k => storage.get(k) ?? null,
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: k => storage.delete(k),
    },
    navigator: { clipboard: { writeText: async () => {} } },
    innerWidth: 390,
    innerHeight: 844,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    addEventListener() {},
    removeEventListener() {},
    setInterval: () => 1,
    clearInterval() {},
    setTimeout: () => 1,
    clearTimeout() {},
    requestAnimationFrame: fn => { fn(); return 1; },
    cancelAnimationFrame() {},
    fetch: async (url, options = {}) => {
      const u = String(url);
      if (u === '/api/send') {
        const body = JSON.parse(options.body);
        posts.push(body);
        return jsonReply({ schemaVersion: 1, message: { id: 'pmsg-' + posts.length, key: body.messageUuid }, created: true });
      }
      if (u === '/api/v2/managers') {
        return jsonReply({ ok: true, available: true, rev: 'mgr-rev', managers: managersList, primary_seat_number: 445, sub_session_labels: [] });
      }
      if (u.startsWith('/api/v2/sessions/')) {
        const sid = decodeURIComponent(u.slice('/api/v2/sessions/'.length).split('?')[0]);
        if (!sessions.has(sid)) return jsonReply({ ok: false, status: 'no_session_row', error: 'no recorded session for ' + sid }, 404);
        const entry = sessions.get(sid);
        return typeof entry === 'function' ? entry(u, options) : jsonReply(entry);
      }
      if (u === '/api/launch-manager') {
        const body = JSON.parse(options.body);
        if (!launchResponse) throw new Error('unexpected launch-manager ' + options.body);
        return jsonReply(typeof launchResponse === 'function' ? launchResponse(body) : launchResponse);
      }
      if (u === '/api/note-writer' || u.startsWith('https://')) {
        if (refineGate) return refineGate(u, options);
        return jsonReply({ schemaVersion: 1, text: 'Phone refined.' });
      }
      return jsonReply({ ok: true });
    },
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;
  Object.defineProperty(ctx, 'opcAppMetadata', { enumerable: true, configurable: true, get: () => metadataApi() });
  vm.createContext(ctx);
  const scripts = [
    'conversation.js', 'conversation-reader.js', 'edit-records.js', 'drafts.js',
    'refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'dictation-flow.js',
    'context-service.js', 'conversation-selection.js', 'structure-pass.js', 'dictation.js',
    'composer-core.js', 'composer.js', 'composer-view.js', 'phone-composer.js',
    'older-manager.js', 'manager-order.js',
  ];
  for (const s of scripts) {
    const fp = path.join(STATIC_DIR, s);
    if (fs.existsSync(fp)) vm.runInContext(fs.readFileSync(fp, 'utf8'), ctx);
  }
  ctx.opcModelDescriptors?.hydrate?.(ctx.opcAppMetadata.get());
  // Expose internal m.js helpers for real-function testing without changing production semantics.
  const mCode = readStatic('m.js')
    .replace('return {start:phoneStart,', 'return {start:phoneStart,moveToCurrent:phoneMoveToCurrent,launchDirect:phoneLaunchManager,')
    .replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone = phoneManager;';
  vm.runInContext(mCode, ctx);
  const composer = ctx.opcComposer.get();
  ctx.opcComposerView.mount({ composer, box: 'main', textarea: doc.getElementById('m-draft'), document: doc });
  const mOlderChildren = new Map();
  doc.getElementById('m-older').querySelector = sel => {
    if (!mOlderChildren.has(sel)) mOlderChildren.set(sel, makeFakeElement(sel, 'span', doc));
    return mOlderChildren.get(sel);
  };
  return {
    ctx,
    phone: ctx.phone,
    composer,
    el: id => doc.getElementById(id),
    posts,
    storage,
    setManagers: list => { managersList = list; },
    setSession: (sid, payload) => { sessions.set(sid, payload); },
    setLaunch: fn => { launchResponse = fn; },
  };
}

// =========================================================================
// CONTROL + WORKTREE VERIFICATION
// =========================================================================

test('control: desktop unselected #send-target-select defaults to role:primary', () => {
  const realRoot = fs.realpathSync(WT_ROOT);
  const realPane = fs.realpathSync(WT_PANE);
  const realTests = fs.realpathSync(__dirname);
  const realStatic = fs.realpathSync(STATIC_DIR);
  assert.equal(path.dirname(realPane), realRoot, 'pane resolves inside this checkout root');
  assert.equal(path.dirname(realTests), realPane, 'tests dir resolves inside this checkout pane');
  assert.equal(path.dirname(realStatic), realPane, 'static dir resolves inside this checkout pane');
  assert.equal(
    path.dirname(fs.realpathSync(require.resolve('./pane-fixture.cjs'))),
    realTests,
    'pane-fixture resolves from this checkout',
  );
  for (const name of ['app.js', 'opencode-manager.js', 'sessions.js', 'm.js', 'index.html', 'm.html']) {
    const fileReal = fs.realpathSync(path.join(STATIC_DIR, name));
    assert.equal(path.dirname(fileReal), realStatic, `${name} resolves inside this checkout static dir`);
  }
  const f = desktopHarness();
  f.api.renderTarget();
  assert.equal(f.api.sendTargetValue(), 'role:primary');
  assert.equal(f.api.sendTargetLabel(), 'role:primary');
});

// =========================================================================
// TEST 3 — DESKTOP (app.js, opencode-manager.js, sessions.js, index.html)
// =========================================================================

test('Test 3a (FAIL 1 proof): strict single live Room OpenCode contract across selection, reload, Reply, Refine revalidation, refresh, and loud refusal of retired/bad payloads', async () => {
  const ocPri = roomSessionPayload({
    id: SID_OC_PRI, runtime: 'opencode', role: 'manager', is_manager: true,
    seat: 'role:primary', seat_number: 445, holds_seat: true, is_primary: true,
    title: 'OpenCode Primary 445', model: 'openai/gpt-6.1-sol',
  });
  const ocSub = roomSessionPayload({
    id: SID_OC_SUB, runtime: 'opencode', role: 'manager_sub', is_manager: true,
    seat: null, seat_number: null, holds_seat: false, is_primary: false,
    title: 'OpenCode Sub 445-a', model: 'openai/gpt-6.1-sol',
  });
  const ocWorker = roomSessionPayload({
    id: SID_OC_WORKER, runtime: 'opencode', role: 'worker', is_manager: false,
    seat: null, holds_seat: false, is_primary: false, title: 'Worker Session',
  });

  const sessions = new Map([
    [SID_OC_PRI, ocPri],
    [SID_OC_SUB, ocSub],
    [SID_OC_WORKER, ocWorker],
  ]);
  const f = desktopHarness({ sessions, managers: [managerListItem(ocPri.session), managerListItem(ocSub.session)] });

  // (a1) acceptOpenCodeManager on live Room current primary (zero data.target / zero witness)
  const tPri = await f.api.acceptOpenCodeManager(SID_OC_PRI);
  assert.equal(tPri.backend, 'opencode');
  assert.equal(tPri.sessionId, SID_OC_PRI);
  assert.equal(tPri.isPrimary, true);
  assert.equal(tPri.holdsSeat, true);
  assert.equal(tPri.title, 'OpenCode Primary 445');
  assert.equal('witness' in tPri, false, 'no retired witness field on Room target');
  assert.ok(!f.api.state.nativeTargetStatus.includes('undefined'), 'status must never contain undefined');
  assert.ok(f.api.state.nativeTargetStatus.includes('OpenCode Primary 445'));
  assert.equal(f.api.sendTargetValue(), 'role:primary', 'current OpenCode primary defaults to role:primary');
  const priOpt = f.el('send-target-select').options.find(o => o.value === 'session:' + SID_OC_PRI);
  assert.ok(priOpt, 'session:<primary> remains selectable');
  assert.match(priOpt.text, /^OpenCode Primary 445 \([A-Za-z0-9]{8}\)$/);
  // Persisted localStorage carries no witness
  const stored = JSON.parse(f.storage.get(f.api.K.managerTarget));
  assert.equal(stored.backend, 'opencode');
  assert.equal(stored.target.sessionId, SID_OC_PRI);
  assert.equal('witness' in stored.target, false);

  // (a2) acceptOpenCodeManager on open OpenCode sub-session -> defaults to exact session:<sid>
  const tSub = await f.api.acceptOpenCodeManager(SID_OC_SUB);
  assert.equal(tSub.isPrimary, false);
  assert.equal(tSub.holdsSeat, false);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_OC_SUB, 'non-primary OpenCode Manager defaults to exact session:<sid>');
  assert.match(f.api.sendTargetLabel(), /^OpenCode Sub 445-a \([A-Za-z0-9]{8}\)$/);
  assert.equal(f.el('dictation-details-target').textContent, 'Send → ' + f.api.sendTargetLabel());

  // (b) Reload revalidation via initializeTargetState (including pre-cutover storage carrying legacy witness)
  const reloadStorage = new Map();
  reloadStorage.set(f.api.K.managerTarget, JSON.stringify({
    backend: 'opencode',
    target: { backend: 'opencode', sessionId: SID_OC_PRI, witness: 'a'.repeat(64) },
    selection: 'pre-cutover',
  }));
  const fReload = desktopHarness({ sessions, storage: reloadStorage });
  await fReload.api.initializeTargetState();
  assert.equal(fReload.api.state.ocManagerTarget?.sessionId, SID_OC_PRI);
  assert.equal(fReload.api.state.ocManagerTarget?.isPrimary, true);
  assert.equal(fReload.api.sendTargetValue(), 'role:primary');

  // (c) replyManagerOrigin on live Room OpenCode Manager -> exact session:<sid>
  const replyOrigin = await f.api.replyManagerOrigin({ id: SID_OC_SUB, engine: 'opencode' });
  assert.equal(replyOrigin.target.sessionId, SID_OC_SUB);
  assert.equal(replyOrigin.sendTarget, 'session:' + SID_OC_SUB);

  // (d) revalidateRefineTarget succeeds on matching live Room data.session and rejects on mismatch
  const frozen = f.api.freezeRefineTarget();
  assert.equal(frozen.sendTarget, 'session:' + SID_OC_SUB);
  await f.api.revalidateRefineTarget(frozen);
  // Mismatched session id on server must throw loudly
  f.setSession(SID_OC_SUB, { ...ocSub, session: { ...ocSub.session, id: 'ses_other99999999' } });
  await assert.rejects(f.api.revalidateRefineTarget(frozen), /identity|engine|mismatch/i);
  f.setSession(SID_OC_SUB, ocSub);

  // (e) refreshRoomState demotion on OpenCode primary switches untouched default role:primary -> session:<sid>
  await f.api.acceptOpenCodeManager(SID_OC_PRI);
  assert.equal(f.api.sendTargetValue(), 'role:primary');
  f.setSession(SID_OC_PRI, roomSessionPayload({
    id: SID_OC_PRI, runtime: 'opencode', role: 'manager', is_manager: true,
    seat: 'role:primary', seat_number: 445, holds_seat: false, is_primary: false,
    title: 'OpenCode Primary 445', model: 'openai/gpt-6.1-sol',
  }));
  await f.api.refreshRoomState(SID_OC_PRI);
  assert.equal(f.api.state.ocManagerTarget.isPrimary, false);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_OC_PRI, 'demoted OpenCode primary must switch untouched default to session:<sid>');

  // (f) Loud refusal of retired/malformed/non-Manager payloads (zero data.session || data or data.target fallback)
  const retired = { schemaVersion: 1, target: { backend: 'opencode', sessionId: SID_OC_PRI, witness: 'a'.repeat(64) } };
  await assert.rejects(
    f.api.openCodeManagerApi().validate(SID_OC_PRI, undefined, async () => jsonReply(retired)),
    /missing|session|Room HTTP/i,
  );
  await assert.rejects(
    f.api.openCodeManagerApi().validate(SID_OC_PRI, undefined, async () => jsonReply({ session: { id: SID_OC_PRI, runtime: 'opencode' } })),
    /Room HTTP|ok/i,
  );
  await assert.rejects(
    f.api.openCodeManagerApi().validate(SID_OC_PRI, undefined, async () => jsonReply({ ok: true, session: { id: SID_OC_PRI, runtime: 'claude' } })),
    /identity\/engine/i,
  );
  await assert.rejects(
    f.api.openCodeManagerApi().validate(SID_OC_PRI, undefined, async () => jsonReply({ ok: true, session: { runtime: 'opencode' } })),
    /identity\/engine/i,
  );
  await assert.rejects(f.api.acceptOpenCodeManager(SID_OC_WORKER), /not a Manager/i);
  assert.equal(f.api.openCodeManagerApi().valid({ backend: 'opencode', sessionId: SID_OC_PRI }), true);
  assert.equal(f.api.openCodeManagerApi().same(
    { backend: 'opencode', sessionId: SID_OC_PRI, witness: 'a'.repeat(64) },
    { backend: 'opencode', sessionId: SID_OC_PRI },
  ), true);
});

test('Test 3b: desktop Claude & Neon primary vs former primary vs sub-session defaults, sticky overrides, and same-session demotion', async () => {
  // [ap:40QKKD] §§4.3, 5.1: keep the running former-primary checks and repeat them stopped.
  for (const liveState of ['running', 'stopped']) {
  const priClaude = roomSessionPayload({
    id: SID_PRI_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 445,
    holds_seat: true, is_primary: true, title: 'Manager-Session-445',
  });
  const formerClaude = roomSessionPayload({
    id: SID_FORMER_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 444,
    holds_seat: false, is_primary: false, title: 'Manager-Session-444',
    // [ap:40QKKD] §§4.3, 5.1: a stopped former primary still accepts exact-session Send.
    live_state: liveState, ended_by_act: liveState === 'stopped', process: liveState === 'stopped' ? 'gone' : 'alive',
  });
  const subClaude = roomSessionPayload({
    id: SID_SUB_CLAUDE, runtime: 'claude', role: 'manager_sub', seat: null,
    holds_seat: false, is_primary: false, title: 'Manager-Session-445-a',
  });
  const priNeon = roomSessionPayload({
    id: SID_PRI_NEON, runtime: 'antigravity', role: 'manager', seat: 'role:primary', seat_number: 446,
    holds_seat: true, is_primary: true, title: 'Manager-Session-446',
  });
  const subNeon = roomSessionPayload({
    id: SID_SUB_NEON, runtime: 'antigravity', role: 'manager_sub', seat: null,
    holds_seat: false, is_primary: false, title: 'Manager-Session-446-a',
  });
  const sessions = new Map([
    [SID_PRI_CLAUDE, priClaude],
    [SID_FORMER_CLAUDE, formerClaude],
    [SID_SUB_CLAUDE, subClaude],
    [SID_PRI_NEON, priNeon],
    [SID_SUB_NEON, subNeon],
  ]);
  const f = desktopHarness({ sessions });

  // Current Claude primary -> defaults to role:primary, keeps session:<sid> selectable
  await f.api.acceptClaudeTarget(SID_PRI_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.state.claudeTarget.holdsSeat, true);
  assert.equal(f.api.state.claudeTarget.isPrimary, true);
  assert.equal(f.api.sendTargetValue(), 'role:primary');
  assert.ok(f.el('send-target-select').options.some(o => o.value === 'session:' + SID_PRI_CLAUDE && o.text.startsWith('Manager-Session-445 (')));

  // Manual override on primary (pin session:<primary>, role:inbox, role:desk) sticks across renderTarget & refreshRoomState
  for (const override of ['session:' + SID_PRI_CLAUDE, 'role:inbox', 'role:desk']) {
    f.el('send-target-select').value = override;
    f.api.renderTarget();
    await f.api.refreshRoomState(SID_PRI_CLAUDE);
    assert.equal(f.api.sendTargetValue(), override, 'manual override ' + override + ' must stick on current primary');
  }

  // [ap:40QKKD] §5.1: running or stopped former primary -> exact session:<sid>, with the existing Send checks.
  await f.api.acceptClaudeTarget(SID_FORMER_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.state.claudeTarget.holdsSeat, false);
  assert.equal(f.api.state.claudeTarget.isPrimary, false);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_FORMER_CLAUDE);
  assert.match(f.api.sendTargetLabel(), /^Manager-Session-444 \([0-9a-f]{8}\)$/);
  assert.equal(f.el('dictation-details-target').textContent, 'Send → ' + f.api.sendTargetLabel());
  f.box.value = 'Hello former primary.';
  await f.api.send();
  assert.equal(f.posts.at(-1).target, 'session:' + SID_FORMER_CLAUDE);

  // Open sub-session (Claude & Neon) -> defaults to exact session:<sid>
  await f.api.acceptClaudeTarget(SID_SUB_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_SUB_CLAUDE);
  // Manual override on sub-session (role:primary, role:inbox, role:desk) sticks
  for (const override of ['role:primary', 'role:inbox', 'role:desk']) {
    f.el('send-target-select').value = override;
    f.api.renderTarget();
    await f.api.refreshRoomState(SID_SUB_CLAUDE);
    assert.equal(f.api.sendTargetValue(), override, 'manual override ' + override + ' must stick on sub-session');
  }

  // Neon primary -> role:primary; Neon sub-session -> session:<sid>
  await f.api.acceptClaudeTarget(SID_PRI_NEON, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'role:primary');
  await f.api.acceptClaudeTarget(SID_SUB_NEON, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_SUB_NEON);

  // Same-session primary demotion: untouched default switches role:primary -> session:<N>, manual role:inbox sticks
  await f.api.acceptClaudeTarget(SID_PRI_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'role:primary');
  f.setSession(SID_PRI_CLAUDE, roomSessionPayload({
    id: SID_PRI_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 445,
    holds_seat: false, is_primary: false, title: 'Manager-Session-445',
  }));
  await f.api.refreshRoomState(SID_PRI_CLAUDE);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_PRI_CLAUDE, 'demoted untouched default must advance to session:<N>');

  // Reset primary to true, choose manual role:inbox, demote again -> manual role:inbox sticks
  f.setSession(SID_PRI_CLAUDE, priClaude);
  await f.api.refreshRoomState(SID_PRI_CLAUDE);
  f.el('send-target-select').value = 'role:inbox';
  f.api.renderTarget();
  f.setSession(SID_PRI_CLAUDE, roomSessionPayload({
    id: SID_PRI_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 445,
    holds_seat: false, is_primary: false, title: 'Manager-Session-445',
  }));
  await f.api.refreshRoomState(SID_PRI_CLAUDE);
  assert.equal(f.api.sendTargetValue(), 'role:inbox', 'manual override must survive same-session demotion');
  }
});

test('Test 3c: desktop press-time intent (RA&S, sendWithStructure), Move-to-current, exact Reply, pendingTarget guard, and read-only isolation', async () => {
  const pri = roomSessionPayload({
    id: SID_PRI_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 445,
    holds_seat: true, is_primary: true, title: 'Manager-Session-445',
  });
  const sub = roomSessionPayload({
    id: SID_SUB_CLAUDE, runtime: 'claude', role: 'manager_sub', seat: null,
    holds_seat: false, is_primary: false, title: 'Manager-Session-445-a',
  });
  // [ap:40QKKD] §§5.1, 6.2: purge, not stopping, removes the exact Send option.
  const purged = roomSessionPayload({
    id: SID_PURGED_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 443,
    holds_seat: true, is_primary: true, live_state: 'stopped', ended_by_act: true, purge_state: 'purged', process: 'gone', title: 'Manager-Session-443',
  });
  const archived = roomSessionPayload({
    id: SID_ARCHIVED, runtime: 'claude', role: 'manager', seat: null,
    holds_seat: null, is_primary: null, state: 'closed', archived: true, title: 'Manager-Session-400',
  });
  let releaseRefine = null;
  const f = desktopHarness({
    sessions: new Map([
      [SID_PRI_CLAUDE, pri],
      [SID_SUB_CLAUDE, sub],
      [SID_PURGED_CLAUDE, purged],
      [SID_ARCHIVED, archived],
    ]),
    refineGate: () => new Promise(resolve => { releaseRefine = text => resolve(jsonReply({ schemaVersion: 1, text })); }),
  });

  // 1. RA&S started on current primary with role:primary, switch to sub-session mid-Refine -> still posts role:primary
  f.storage.set(f.api.K.nativeNoContext, 'true');
  await f.api.acceptClaudeTarget(SID_PRI_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'role:primary');
  f.box.value = 'RA&S words for primary';
  f.api.draftChanged();
  const rasPromise = f.api.refineAndSend('refine');
  for (let i = 0; i < 20 && !releaseRefine; i++) await new Promise(r => setImmediate(r));
  assert.ok(releaseRefine, 'RA&S refine call entered');
  await f.api.acceptClaudeTarget(SID_SUB_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_SUB_CLAUDE);
  releaseRefine('Refined primary words');
  await rasPromise;
  assert.equal(f.posts.at(-1).target, 'role:primary', 'RA&S must send to press-time target role:primary, not post-switch sub-session');

  // 2. RA&S with manual override role:inbox, switch mid-Refine -> still posts role:inbox
  releaseRefine = null;
  f.el('send-target-select').value = 'role:inbox';
  f.box.value = 'RA&S words for inbox';
  f.api.draftChanged();
  const rasInbox = f.api.refineAndSend('refine');
  for (let i = 0; i < 20 && !releaseRefine; i++) await new Promise(r => setImmediate(r));
  await f.api.acceptClaudeTarget(SID_PRI_CLAUDE, f.api.state.targetRevision, () => true);
  releaseRefine('Refined inbox words');
  await rasInbox;
  assert.equal(f.posts.at(-1).target, 'role:inbox', 'RA&S must preserve manual press-time override role:inbox');

  // 3. sendWithStructure freezes target before async sendGate resolves
  let runGate = null;
  f.run('sendGate = { send: (id, fn) => new Promise(resolve => { globalThis.__runGate = () => Promise.resolve(fn()).then(resolve); }) };');
  await f.api.acceptClaudeTarget(SID_PRI_CLAUDE, f.api.state.targetRevision, () => true);
  f.el('send-target-select').value = 'role:desk';
  f.box.value = 'Structure-Send press-time target';
  f.api.draftChanged();
  const structPromise = f.api.sendWithStructure();
  runGate = f.ctx.__runGate;
  assert.equal(typeof runGate, 'function');
  await f.api.acceptClaudeTarget(SID_SUB_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_SUB_CLAUDE);
  await runGate();
  await structPromise;
  assert.equal(f.posts.at(-1).target, 'role:desk', 'sendWithStructure must preserve press-time target across sendGate wait');
  f.run('sendGate = null;');

  // 4. Ordinary send() & sendWithStructure() refuse visibly while pendingTarget is active
  const beforePosts = f.posts.length;
  f.api.state.pendingTarget = { clientId: 'c1', selectionRevision: 99, target: { backend: 'claude', targetRef: SID_PRI_CLAUDE } };
  f.box.value = 'Do not send while pendingTarget is active';
  f.api.draftChanged();
  const blocked = await f.api.send();
  assert.equal(f.posts.length, beforePosts, 'pendingTarget must prevent POST /api/send');
  assert.match(String(blocked?.reason || f.el('status').textContent), /Selecting|confirm/i);
  f.api.state.pendingTarget = null;

  // 5. moveToCurrentManager awaits async open() and sends role:primary when info.isPrimary===true, session:<id> when false
  await f.api.acceptClaudeTarget(SID_SUB_CLAUDE, f.api.state.targetRevision, () => true);
  let openResolved = false;
  f.el('claude-sessions-frame').contentWindow = {
    opcCurrentManager: {
      read: () => ({ id: SID_PRI_CLAUDE, backend: 'claude', names: ['Manager-Session-445'], sendable: true, targetNames: ['Manager-Session-444'], isPrimary: true }),
      open: async id => {
        await new Promise(r => setImmediate(r));
        openResolved = true;
        f.api.state.pendingTarget = { clientId: 'move', selectionRevision: 1, target: { backend: 'claude', targetRef: id } };
        return true;
      },
    },
  };
  f.box.value = 'Move draft to current primary';
  f.api.draftChanged();
  await f.api.moveToCurrentManager();
  assert.equal(openResolved, true, 'moveToCurrentManager must await async open()');
  assert.equal(f.posts.at(-1).target, 'role:primary', 'moveToCurrentManager to current primary must post role:primary');
  f.api.state.pendingTarget = null;

  // Non-primary current top -> moveToCurrentManager posts exact session:<id>
  f.el('claude-sessions-frame').contentWindow = {
    opcCurrentManager: {
      read: () => ({ id: SID_SUB_CLAUDE, backend: 'claude', names: ['Manager-Session-445'], sendable: true, targetNames: ['Manager-Session-444'], isPrimary: false }),
      open: async id => {
        await new Promise(r => setImmediate(r));
        f.api.state.pendingTarget = { clientId: 'move2', selectionRevision: 2, target: { backend: 'claude', targetRef: id } };
        return true;
      },
    },
  };
  f.box.value = 'Move draft to non-primary top';
  f.api.draftChanged();
  await f.api.moveToCurrentManager();
  assert.equal(f.posts.at(-1).target, 'session:' + SID_SUB_CLAUDE, 'moveToCurrentManager to non-primary top must post session:<id>');
  f.api.state.pendingTarget = null;

  // 6. Honest null absence on archived history_meta & read-only/purged exclusion.
  const archTarget = f.api.roomTargetFromSession(archived, SID_ARCHIVED);
  assert.equal(archTarget.holdsSeat, null);
  assert.equal(archTarget.isPrimary, null);
  assert.equal(archTarget.archived, true);
  // [ap:40QKKD] §§5.1, 6.2: purged Manager has no Send option; stale defaults and overrides retain their rules.
  await f.api.acceptClaudeTarget(SID_SUB_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'session:' + SID_SUB_CLAUDE);
  await f.api.acceptClaudeTarget(SID_PURGED_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.el('send-target-select').options.some(o => o.value.startsWith('session:')), false, 'purged Manager must not appear as sendable option');
  assert.equal(f.api.sendTargetValue(), 'role:primary', 'stale session:* resets to role:primary when unselected/purged');
  // Standing role:inbox survives deselection
  await f.api.acceptClaudeTarget(SID_SUB_CLAUDE, f.api.state.targetRevision, () => true);
  f.el('send-target-select').value = 'role:inbox';
  f.api.renderTarget();
  await f.api.acceptClaudeTarget(SID_PURGED_CLAUDE, f.api.state.targetRevision, () => true);
  assert.equal(f.api.sendTargetValue(), 'role:inbox', 'standing role:inbox survives deselection');
});

test('Test 3d: sessions.js::currentManager forwards isPrimary and HTML tooltips document exact target semantics', () => {
  const sessionsSrc = readStatic('sessions.js');
  const start = sessionsSrc.indexOf('function currentManager(');
  const end = sessionsSrc.indexOf('function openCurrentManager(');
  assert.ok(start > 0 && end > start);
  const fnSrc = sessionsSrc.slice(start, end);
  let managers = [
    { id: SID_PRI_CLAUDE, runtime: 'claude', state: 'open', is_primary: true, display_name: 'Manager-Session-445' },
    { id: SID_FORMER_CLAUDE, runtime: 'claude', state: 'open', is_primary: false, display_name: 'Manager-Session-444' },
  ];
  const sCtx = vm.createContext({
    v2MarksClient: { getManagers: () => managers },
    engineOf: m => m.runtime,
    managerSendable: m => m.state === 'open',
    v2ManagerNamesOf: m => [m.display_name],
  });
  vm.runInContext(fnSrc + '\nthis.currentManager = currentManager;', sCtx);
  const infoPri = sCtx.currentManager({ executionId: SID_FORMER_CLAUDE });
  assert.equal(infoPri.id, SID_PRI_CLAUDE);
  assert.equal(infoPri.isPrimary, true);
  managers = [{ id: SID_FORMER_CLAUDE, runtime: 'claude', state: 'open', is_primary: false, display_name: 'Manager-Session-444' }];
  const infoNonPri = sCtx.currentManager({ executionId: SID_FORMER_CLAUDE });
  assert.equal(infoNonPri.isPrimary, false);

  const indexHtml = readStatic('index.html');
  const mHtml = readStatic('m.html');
  assert.match(indexHtml, /id="send-target-select"[^>]*title="Explicit Send target: current primary defaults to role:primary \(carries across handover\); former primaries and sub-sessions default to exact session:<id>; manual choice sticks while selection is unchanged"/);
  assert.match(mHtml, /id="m-send-target"[^>]*title="Explicit Send target: current primary defaults to role:primary \(carries across handover\); former primaries and sub-sessions default to exact session:<id>; manual choice sticks while selection is unchanged"/);
});

// =========================================================================
// TEST 4 — PHONE /m (m.js)
// =========================================================================

test('Test 4a: phone sessionTarget/managerRow use Room holds_seat & is_primary (no meta.seat inference, honest null), and fresh Room reads beat stale merges', async () => {
  const pri = roomSessionPayload({
    id: SID_PRI_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 445,
    holds_seat: true, is_primary: true, title: 'Manager-Session-445',
  });
  const former = roomSessionPayload({
    id: SID_FORMER_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 444,
    holds_seat: false, is_primary: false, title: 'Manager-Session-444',
  });
  const sub = roomSessionPayload({
    id: SID_SUB_CLAUDE, runtime: 'claude', role: 'manager_sub', seat: null,
    holds_seat: false, is_primary: false, title: 'Manager-Session-445-a',
  });
  const f = phoneHarness({
    sessions: new Map([[SID_PRI_CLAUDE, pri], [SID_FORMER_CLAUDE, former], [SID_SUB_CLAUDE, sub]]),
    managers: [managerListItem(pri.session), managerListItem(former.session), managerListItem(sub.session)],
  });

  // 1. sessionTarget on former primary must NOT infer isPrimary:true from meta.seat === 'role:primary'
  const formerTarget = f.phone.rules.sessionTarget(former.session);
  assert.equal(formerTarget.seat, 'role:primary');
  assert.equal(formerTarget.holdsSeat, false);
  assert.equal(formerTarget.isPrimary, false, 'former primary must have isPrimary===false');

  // 2. sessionTarget on archived history_meta preserves honest null
  const archTarget = f.phone.rules.sessionTarget({
    id: SID_ARCHIVED, runtime: 'claude', role: 'manager', seat: null,
    holds_seat: null, is_primary: null, state: 'closed', copy: 'historical', archived: true, title: 'Archived',
  });
  assert.equal(archTarget.holdsSeat, null);
  assert.equal(archTarget.isPrimary, null);
  assert.equal(archTarget.archived, true);

  // 3. managerRow forwards seat & holdsSeat beside isPrimary
  const mRow = f.phone.rules.managerRow(managerListItem(former.session));
  assert.equal(mRow.seat, 'role:primary');
  assert.equal(mRow.holdsSeat, false);
  assert.equal(mRow.isPrimary, false);

  // 4. refreshRoomState demotion: listed.isPrimary=true + fresh.isPrimary=false -> merged.isPrimary===false
  await f.phone.loadManagers();
  await f.phone.selectManager(SID_PRI_CLAUDE);
  assert.equal(f.phone.state.target.isPrimary, true);
  assert.equal(f.phone.rules.sendTargetValue(), 'role:primary');
  // Now Room demotes SID_PRI_CLAUDE while state.managers still has stale listed.isPrimary=true
  f.setSession(SID_PRI_CLAUDE, roomSessionPayload({
    id: SID_PRI_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 445,
    holds_seat: false, is_primary: false, title: 'Manager-Session-445',
  }));
  await f.phone.refreshRoomState(SID_PRI_CLAUDE);
  assert.equal(f.phone.state.target.isPrimary, false, 'refreshRoomState must let fresh Room isPrimary=false beat stale listed.isPrimary=true');
  assert.equal(f.phone.rules.sendTargetValue(), 'session:' + SID_PRI_CLAUDE, 'untouched phone default demotes to session:<sid>');

  // 5. phoneLoadManagers demotion: stale state.roomSession.isPrimary=true + fresh /api/v2/managers row.isPrimary=false -> merged.isPrimary===false
  f.phone.state.roomSession = { ...f.phone.rules.sessionTarget(pri.session), isPrimary: true, holdsSeat: true };
  f.phone.state.target = { ...f.phone.state.roomSession };
  f.phone.bindManager(f.phone.state.target);
  assert.equal(f.phone.rules.sendTargetValue(), 'role:primary');
  f.setManagers([
    managerListItem({ ...pri.session, holds_seat: false, is_primary: false }),
    managerListItem(former.session),
    managerListItem(sub.session),
  ]);
  await f.phone.loadManagers();
  assert.equal(f.phone.state.target.isPrimary, false, 'phoneLoadManagers must let fresh /api/v2/managers isPrimary=false beat stale roomSession.isPrimary=true');
  assert.equal(f.phone.rules.sendTargetValue(), 'session:' + SID_PRI_CLAUDE);
});

test('Test 4b: phone selector defaults, sticky overrides, honest target tooltip, Move-to-current, Launch, read-only viewing, press-time capture, and zero turnLive delivery driver', async () => {
  // [ap:40QKKD] §§4.3, 5.1: retain the running phone schedule and also exercise the stopped holder.
  for (const liveState of ['running', 'stopped']) {
  const mSrc = readStatic('m.js');
  assert.equal(/sendDeliveryFor/.test(mSrc), false, 'm.js::sendDeliveryFor must be deleted');
  assert.equal(/meta\.seat\s*===\s*['"]role:primary['"]/.test(mSrc), false, 'meta.seat primary inference must be deleted');

  const pri = roomSessionPayload({
    id: SID_PRI_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 445,
    holds_seat: true, is_primary: true, title: 'Manager-Session-445', turn_live: false,
  });
  const former = roomSessionPayload({
    id: SID_FORMER_CLAUDE, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 444,
    holds_seat: false, is_primary: false, title: 'Manager-Session-444', turn_live: false,
    // [ap:40QKKD] §§4.3, 5.1: the phone also keeps a stopped Manager selectable.
    live_state: liveState, ended_by_act: liveState === 'stopped', process: liveState === 'stopped' ? 'gone' : 'alive',
  });
  const sub = roomSessionPayload({
    id: SID_SUB_CLAUDE, runtime: 'claude', role: 'manager_sub', seat: null,
    holds_seat: false, is_primary: false, title: 'Manager-Session-445-a', turn_live: true,
  });
  const f = phoneHarness({
    sessions: new Map([[SID_PRI_CLAUDE, pri], [SID_FORMER_CLAUDE, former], [SID_SUB_CLAUDE, sub]]),
    managers: [managerListItem(pri.session), managerListItem(former.session), managerListItem(sub.session)],
  });

  await f.phone.loadManagers();

  // Selecting current primary -> defaults to role:primary, keeps session:<pri> selectable with <title> (<short>)
  await f.phone.selectManager(SID_PRI_CLAUDE);
  assert.equal(f.phone.rules.sendTargetValue(), 'role:primary');
  const priOpt = f.el('m-send-target').options.find(o => o.value === 'session:' + SID_PRI_CLAUDE);
  assert.ok(priOpt);
  assert.match(priOpt.text || priOpt.textContent, /^Manager-Session-445 \([0-9a-f]{8}\)$/);

  // Selecting former primary -> defaults to session:<former>; tooltip reports honest Send target
  await f.phone.selectManager(SID_FORMER_CLAUDE);
  assert.equal(f.phone.rules.sendTargetValue(), 'session:' + SID_FORMER_CLAUDE);
  f.phone.showView('programs');
  assert.match(f.el('m-target').title, /^Send → Manager-Session-444 \([0-9a-f]{8}\) · Refine context: Manager-Session-444/);

  // Manual overrides stick across refreshRoomState and phoneLoadManagers
  for (const override of ['role:primary', 'role:inbox', 'role:desk']) {
    f.el('m-send-target').value = override;
    await f.phone.refreshRoomState(SID_FORMER_CLAUDE);
    await f.phone.loadManagers();
    assert.equal(f.phone.rules.sendTargetValue(), override, 'phone manual override ' + override + ' must stick');
  }

  // Selecting sub-session -> defaults to session:<sub_sid>
  await f.phone.selectManager(SID_SUB_CLAUDE);
  assert.equal(f.phone.rules.sendTargetValue(), 'session:' + SID_SUB_CLAUDE);

  // Read-only viewing (state.viewing via openSession) leaves state.target and #m-send-target untouched
  f.phone.openSession({ id: 'cc-worker-99999999', runtime: 'claude', title: 'Worker 999' });
  assert.equal(f.phone.state.selected, SID_SUB_CLAUDE);
  assert.equal(f.phone.rules.sendTargetValue(), 'session:' + SID_SUB_CLAUDE);

  // Zero turnLive delivery inference in sendBodyFor across role:primary and session:<sid>, turnLive false/null/true
  for (const target of ['role:primary', 'session:' + SID_SUB_CLAUDE]) {
    for (const turnLive of [false, null, true]) {
      const bodyDefault = f.phone.rules.sendBodyFor({
        to: { target, manager: { id: SID_SUB_CLAUDE, turnLive } },
        sendId: 'uuid-1',
        text: 'Hello phone.',
      });
      assert.equal(bodyDefault.delivery, 'steer', `target=${target} turnLive=${turnLive} must default to steer, never queue`);
      const bodyQueued = f.phone.rules.sendBodyFor({
        to: { target, manager: { id: SID_SUB_CLAUDE, turnLive } },
        sendId: 'uuid-2',
        text: 'Queued phone.',
        delivery: 'queue',
      });
      assert.equal(bodyQueued.delivery, 'queue', 'explicit queue stays queue');
    }
  }

  // Phone launch: primary defaults to role:primary, sub-session defaults to session:<sid>
  const newPriId = 'cc-44700000-8888-4888-8888-888888888888';
  const newSubId = 'cc-447a0000-9999-4999-8999-999999999999';
  const newPri = roomSessionPayload({
    id: newPriId, runtime: 'claude', role: 'manager', seat: 'role:primary', seat_number: 447,
    holds_seat: true, is_primary: true, title: 'Manager-Session-447',
  });
  const newSub = roomSessionPayload({
    id: newSubId, runtime: 'claude', role: 'manager_sub', seat: null,
    holds_seat: false, is_primary: false, title: 'Manager-Session-447-a',
  });
  f.setSession(newPriId, newPri);
  f.setSession(newSubId, newSub);
  f.setManagers([managerListItem(newPri.session), managerListItem(newSub.session), managerListItem(former.session)]);
  const launchCalls = [];
  f.setLaunch(body => { launchCalls.push(body); return { ok: true, sid: body.subSessionOf ? newSubId : newPriId }; });
  await f.phone.launchDirect({ runtime: 'claude', model: 'claude-opus-4', effort: 'high', name: 'Manager-Session-447', added: 'Start Manager-Session-447.' });
  assert.equal(launchCalls.length, 1);
  assert.equal(f.phone.state.selected, newPriId);
  assert.equal(f.phone.rules.sendTargetValue(), 'role:primary', 'launched primary defaults to role:primary');

  await f.phone.launchDirect({ sub: true, runtime: 'claude', model: 'claude-opus-4', effort: 'high', name: 'Manager-Session-447-a', subSessionOf: 447, added: 'Start sub-session 447-a.' });
  assert.equal(launchCalls.length, 2);
  assert.equal(f.phone.state.selected, newSubId);
  assert.equal(f.phone.rules.sendTargetValue(), 'session:' + newSubId, 'launched sub-session defaults to session:<sid>');

  // Phone press-time capture: start Refine-and-Send on sub-session, switch chip to primary mid-Refine -> posts session:<newSubId>
  let releasePhoneRefine = null;
  const f2 = phoneHarness({
    sessions: new Map([[newPriId, newPri], [newSubId, newSub]]),
    managers: [managerListItem(newPri.session), managerListItem(newSub.session)],
    refineGate: () => new Promise(resolve => { releasePhoneRefine = text => resolve(jsonReply({ schemaVersion: 1, text })); }),
  });
  f2.storage.set('pane_m_v1:no_context', 'true');
  await f2.phone.loadManagers();
  await f2.phone.selectManager(newSubId);
  assert.equal(f2.phone.rules.sendTargetValue(), 'session:' + newSubId);
  const pillId = f2.composer.state().shown.main;
  f2.composer.type(pillId, 'Phone press-time sub-session words');
  const rasP = f2.phone.refineSend('refine');
  for (let i = 0; i < 40 && !releasePhoneRefine; i++) await new Promise(r => setImmediate(r));
  assert.ok(releasePhoneRefine, 'phone RA&S refine entered');
  await f2.phone.selectManager(newPriId);
  assert.equal(f2.phone.rules.sendTargetValue(), 'role:primary');
  releasePhoneRefine('Cleaned phone sub-session words');
  await rasP;
  await f2.composer.settled();
  assert.equal(f2.posts.at(-1).target, 'session:' + newSubId, 'phone RA&S must send to press-time target across chip switch');
  assert.equal(f2.posts.at(-1).delivery, 'steer', 'phone Send defaults delivery to steer without turnLive');

  // phoneMoveToCurrent from older former primary posts role:primary to current primary
  await f.phone.selectManager(SID_FORMER_CLAUDE);
  assert.equal(f.phone.rules.sendTargetValue(), 'session:' + SID_FORMER_CLAUDE);
  const movePill = f.composer.state().shown.main;
  f.composer.type(movePill, 'Move these phone words to current primary');
  await f.phone.moveToCurrent();
  await f.composer.settled();
  assert.equal(f.posts.at(-1).target, 'role:primary', 'phoneMoveToCurrent must post role:primary to current primary');
  assert.equal(f.posts.at(-1).delivery, 'steer');
  }
});
