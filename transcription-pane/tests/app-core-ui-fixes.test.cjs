'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');

const STATIC = path.resolve(__dirname, '../static');
const SESSIONS_SRC = fs.readFileSync(path.join(STATIC, 'sessions.js'), 'utf8');
const M_HTML = fs.readFileSync(path.join(STATIC, 'm.html'), 'utf8');
const M_CSS = fs.readFileSync(path.join(STATIC, 'm.css'), 'utf8');

const CLAUDE_SID = 'cc-2109daed-e96d-43ce-b793-2c7fdf04066b';
const NEON_SID = 'agy-506d0ae3-d13f-4b7b-b082-bb275a0b49ad';

const jsonResp = (data, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  text: async () => JSON.stringify(data),
  json: async () => data,
});

function roomSessionReply(sid, overrides = {}) {
  const runtime = overrides.runtime || (sid.startsWith('agy-') ? 'antigravity' : 'claude');
  return {
    ok: true,
    source: 'room',
    copy: 'live',
    rev: 'rev-1',
    session: {
      id: sid,
      runtime,
      native_id: null,
      role: 'manager',
      is_manager: true,
      seat: 'role:primary',
      seat_number: 431,
      state: 'open',
      shows: 'live',
      process: 'alive',
      turn: null,
      turn_live: null,
      generation: 1,
      model: runtime === 'antigravity' ? 'gemini-4-neon' : 'anthropic/claude-opus-5-5',
      requested_model: runtime === 'antigravity' ? 'gemini-4-neon' : 'anthropic/claude-opus-5-5',
      title: 'Manager-Session-431',
      label: 'Manager-Session-431',
      display_name: 'Manager-Session-431',
      close_requested_at: null,
      context: { state: 'unknown', occupancy_tokens: null, window_tokens: null, measured_at: null, model: null, reason: 'no_observation' },
      ...overrides,
    },
  };
}

function makeSessionsHost(roomReplies) {
  const fetches = [];
  const intents = [];
  const posted = [];
  const els = new Map();
  const makeEl = id => ({
    id, textContent: '', hidden: false, dataset: {}, value: '',
    classList: { contains: () => false, add() {}, remove() {}, toggle() {} },
    setAttribute() {}, getAttribute() { return null; }, addEventListener() {},
    replaceChildren() {}, append() {}, querySelector() { return null; },
  });
  const parentEditor = {
    opcTargetIntent(intent) { intents.push(intent); return true; },
    postMessage(msg) { posted.push(msg); },
    refreshRoomState: async () => ({ ok: true, errors: [] }),
  };
  const win = {
    origin: 'http://127.0.0.1:9911',
    location: { origin: 'http://127.0.0.1:9911' },
    frameElement: { id: 'claude-sessions-frame' },
    parent: parentEditor,
    addEventListener() {},
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    localStorage: { getItem: () => null, setItem() {} },
  };
  const doc = {
    hidden: false,
    defaultView: win,
    documentElement: makeEl('html'),
    body: makeEl('body'),
    getElementById(id) { if (!els.has(id)) els.set(id, makeEl(id)); return els.get(id); },
    querySelector() { return null; },
    addEventListener() {},
    createElement: tag => makeEl(tag),
  };
  const sandbox = {
    document: doc,
    window: win,
    TextEncoder,
    TextDecoder,
    URLSearchParams,
    crypto: require('node:crypto').webcrypto,
    opcAppMetadata: {
      get: () => ({
        models: {
          claude_max: { launch_suggestions: ['claude-opus-5-5'], launch_default: { model: 'claude-opus-5-5', effort: 'high' } },
          antigravity: { models: { 'gemini-4-neon': { label: 'Gemini 4 Neon' } }, launch_default: { model: 'gemini-4-neon', effort: 'high' } },
        },
      }),
    },
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
    queueMicrotask,
    fetch: async url => {
      fetches.push(url);
      if (url.startsWith('/api/claude/target')) throw new Error('retired /api/claude/target must never be called');
      const sid = decodeURIComponent(url.slice('/api/v2/sessions/'.length));
      if (roomReplies.has(sid)) return jsonResp(roomReplies.get(sid));
      return jsonResp({ ok: false, error: 'no_session_row' }, 404);
    },
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SESSIONS_SRC, sandbox);
  const api = sandbox.opcClaudeHistory.create(doc);
  return { api, fetches, intents, posted, els };
}

test('sessions.js selectFromV2 binds live Claude and Neon Managers strictly from GET /api/v2/sessions/<sid> with zero /api/claude/target calls', async () => {
  for (const [sid, runtime] of [[CLAUDE_SID, 'claude'], [NEON_SID, 'antigravity']]) {
    const { api, fetches, intents, posted, els } = makeSessionsHost(new Map([[sid, roomSessionReply(sid, { runtime })]]));
    await api.selectFromV2(sid);
    assert.deepEqual(fetches, ['/api/v2/sessions/' + encodeURIComponent(sid)], runtime);
    assert.equal(intents.length, 1, runtime);
    assert.deepEqual({ ...intents[0].target }, { backend: runtime, targetRef: sid }, runtime);
    assert.equal(posted.some(m => m.type === 'hello'), true, runtime);
    assert.equal(els.get('sessions-notice')?.dataset?.error, undefined, runtime);
  }
});

test('sessions.js selectFromV2 keeps closed Managers and non-Manager sessions read-only without calling /api/claude/target', async () => {
  const closedReply = roomSessionReply(CLAUDE_SID, { state: 'closed', close_requested_at: 1700000000 });
  const workerReply = roomSessionReply(NEON_SID, { runtime: 'antigravity', role: 'worker', is_manager: false });
  const { api, fetches, intents } = makeSessionsHost(new Map([[CLAUDE_SID, closedReply], [NEON_SID, workerReply]]));
  await api.selectFromV2(CLAUDE_SID);
  await api.selectFromV2(NEON_SID);
  assert.equal(fetches.every(u => u.startsWith('/api/v2/sessions/')), true);
  assert.equal(intents.length, 0);
});

test('app.js binds Claude and Neon Room Managers via GET /api/v2/sessions/<sid>, restores Dictation controls and Refine context, and never calls /api/claude/target', async () => {
  for (const [sid, runtime] of [[CLAUDE_SID, 'claude'], [NEON_SID, 'antigravity']]) {
    const f = pane();
    const calls = [];
    const posted = [];
    const child = { postMessage: m => posted.push(m) };
    const origin = 'http://127.0.0.1:9911';
    f.ctx.location = { origin };
    f.ctx.origin = origin;
    f.el('claude-sessions-frame').contentWindow = child;
    f.api.state.editorId = 'ed-1';
    const ctxText = '[USER]\nhello\n\n---\n\n[ASSISTANT]\nworld';
    f.ctx.fetch = async url => {
      calls.push(url);
      if (url.startsWith('/api/claude/target')) throw new Error('retired /api/claude/target must never be called');
      if (url === '/api/v2/sessions/' + encodeURIComponent(sid)) return jsonResp(roomSessionReply(sid, { runtime }));
      if (url === '/api/v2/managers') return jsonResp({ ok: true, managers: [] });
      if (url.startsWith('/api/claude/context?')) {
        return jsonResp({
          schemaVersion: 1,
          kind: 'session',
          history: ctxText,
          historyBytes: Buffer.byteLength(ctxText, 'utf8'),
          historyTurns: 2,
          users: 1,
          historyMode: 'whole',
          historyBoundaries: [{ id: 'b1', end: 12 }, { id: 'b2', end: ctxText.length }],
          copy: 'live',
          unavailable: null,
        });
      }
      throw new Error('unexpected fetch: ' + url);
    };

    assert.equal(f.ctx.opcTargetIntent({ clientId: 'c1', selectionRevision: 1, target: { backend: runtime, targetRef: sid } }), true, runtime);
    await f.api.handleTargetMessage({
      source: child,
      origin,
      data: {
        schemaVersion: 1,
        type: 'target',
        clientId: 'c1',
        editorId: 'ed-1',
        actionId: 'a1',
        actionRevision: 1,
        targetRevision: f.api.state.targetRevision,
        targetRef: sid,
        backend: runtime,
      },
    });

    assert.equal(posted.at(-1)?.applied, true, runtime);
    assert.equal(f.api.isClaudeManager(), true, runtime);
    assert.equal(f.el('claude-manager-panel').hidden, false, runtime);
    assert.equal(f.el('claude-close-btn').hidden, false, runtime);
    assert.equal(f.el('claude-reselect').hidden, false, runtime);
    assert.doesNotMatch(f.el('dictation-details-model').textContent, /No live Manager selected/, runtime);
    assert.match(f.el('claude-effective').textContent, /thinking not known/, runtime);
    if (runtime === 'claude') {
      assert.equal(Boolean(f.el('claude-model-apply').disabled), false);
      assert.equal(Boolean(f.el('claude-effort-apply').disabled), false);
      assert.equal(f.el('claude-interrupt-now').hidden, false);
    } else {
      assert.match(f.el('claude-effective').textContent, /confirmed at setup/);
      assert.equal(Boolean(f.el('claude-model-apply').disabled), true);
      assert.equal(Boolean(f.el('claude-effort-apply').disabled), true);
      assert.equal(f.el('claude-interrupt-now').hidden, true);
    }

    // Refine context reads the locked D2 /api/claude/context?session=<sid> route and revalidates via Room.
    const frozen = f.api.freezeRefineTarget();
    const ctx = await f.api.buildContext(frozen);
    assert.equal(ctx.text, ctxText, runtime);
    assert.equal(ctx.turns, 2, runtime);
    await f.api.revalidateRefineTarget(frozen, undefined, ctx);
    assert.equal(calls.some(u => u.startsWith('/api/claude/context?session=' + encodeURIComponent(sid))), true, runtime);
    assert.equal(calls.every(u => !u.startsWith('/api/claude/target')), true, runtime);
  }
});

test('m.html and m.css stack .m-send-target-row above .m-actions-row and give #m-views a 4-column narrow layout', () => {
  assert.match(M_HTML, /<div class="m-compose-footer">[\s\S]*?<div class="m-send-target-row">[\s\S]*?id="m-send-target"[\s\S]*?<\/div>[\s\S]*?<div class="m-actions-row">[\s\S]*?id="m-actions"[\s\S]*?id="m-send"[\s\S]*?id="m-draft-max"[\s\S]*?<\/div>/);
  assert.match(M_CSS, /\.m-compose-footer \{[^}]*flex-direction: column;/);
  assert.match(M_CSS, /\.m-send-target-row \{[^}]*display: flex;/);
  assert.match(M_CSS, /\.m-actions-row \{[^}]*display: flex;/);
  assert.match(M_CSS, /@media \(max-width: 560px\) \{[\s\S]*?\.m-top-nav \{ flex-wrap: wrap;[\s\S]*?#m-views \{ flex: 1 0 100%; display: grid; grid-template-columns: repeat\(4, minmax\(0, 1fr\)\);/);
});
