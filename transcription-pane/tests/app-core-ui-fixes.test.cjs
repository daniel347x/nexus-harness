'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');

const STATIC = path.resolve(__dirname, '../static');
const APP_SRC = fs.readFileSync(path.join(STATIC, 'app.js'), 'utf8');
const SESSIONS_SRC = fs.readFileSync(path.join(STATIC, 'sessions.js'), 'utf8');
const M_JS = fs.readFileSync(path.join(STATIC, 'm.js'), 'utf8');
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
      // [ap:40QKKD] §2.2: Room projects engine lifecycle facts, not retired close flags.
      live_state: 'running',
      ended_by_act: false,
      purge_state: null,
      context: { state: 'unknown', occupancy_tokens: null, window_tokens: null, measured_at: null, model: null, reason: 'no_observation' },
      ...overrides,
    },
  };
}

function makeSessionsHost(roomReplies, { managers = [], mountV2 = false, withApplyClaudeCard = false } = {}) {
  const fetches = [];
  const intents = [];
  const posted = [];
  const appliedCards = [];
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
    ...(withApplyClaudeCard
      ? { applyClaudeCard(meta, card, room) { appliedCards.push({ meta, card, room }); } }
      : { refreshRoomState: async () => ({ ok: true, errors: [] }) }),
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
    getElementById(id) {
      if (!mountV2 && ['v2-programs-host', 'v2-conv-host', 'v2-rounds-host'].includes(id)) return null;
      if (!els.has(id)) els.set(id, makeEl(id));
      return els.get(id);
    },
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
    ...(mountV2 ? {
      opcV2Marks: {
        createMarksClient: () => ({
          getManagers: () => managers,
          fetchManagers: async () => managers,
          subscribe() {},
        }),
      },
      opcV2Programs: { mountV2Programs: () => ({ setActiveSession() {}, setVisible() {}, revealSession() { return false; }, getState: () => ({ programs: [] }) }) },
      opcV2Conversation: { mountV2Conversation: () => ({ setSession() {}, jumpToTurn() {}, jumpLatest() {}, setStatus() {} }) },
      opcV2Rounds: { mountV2Rounds: () => ({ setSession() {}, setVisible() {} }) },
    } : {}),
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
  return { api, fetches, intents, posted, appliedCards, els };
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

test('sessions.js selectFromV2 keeps purged Managers and non-Manager sessions read-only without calling /api/claude/target', async () => {
  // [ap:40QKKD] §§5.1, 6.2: deletion, not a stop, makes a Manager unavailable.
  const purgedReply = roomSessionReply(CLAUDE_SID, { state: 'closed', live_state: 'stopped', ended_by_act: true, purge_state: 'purged' });
  const workerReply = roomSessionReply(NEON_SID, { runtime: 'antigravity', role: 'worker', is_manager: false });
  const { api, fetches, intents } = makeSessionsHost(new Map([[CLAUDE_SID, purgedReply], [NEON_SID, workerReply]]));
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

test('m.html keeps Send to inside Refine setup, not above the actions, and keeps the phone top row on one line', () => {
  const footer = M_HTML.slice(M_HTML.indexOf('<div class="m-compose-footer">'), M_HTML.indexOf('<div id="m-status"'));
  assert.doesNotMatch(footer, /id="m-send-target"/);
  assert.match(M_HTML, /<div id="m-setup"[^>]*>[\s\S]*?<div class="m-send-target-row">[\s\S]*?for="m-send-target">Send to<\/label>[\s\S]*?id="m-send-target"/);
  assert.match(footer, /class="m-actions-row"[\s\S]*?id="m-actions"[\s\S]*?id="m-send"[\s\S]*?id="m-draft-max"/);
  assert.match(M_CSS, /\.m-compose-footer \{[^}]*flex-direction: column;/);
  assert.match(M_CSS, /\.m-send-target-row \{[^}]*display: flex;/);
  assert.match(M_CSS, /\.m-actions-row \{[^}]*display: flex;/);
  assert.match(M_CSS, /#m-views \{[^}]*display: grid; grid-template-columns: repeat\(3, minmax\(max-content, 1fr\)\);/);
  assert.doesNotMatch(M_CSS, /\.m-top-nav \{[^}]*flex-wrap/, 'the top row never wraps to a second line');
  // The row is Chat, Programs, View, then expand (View only) and ⋯; everything else is in ⋯'s menu, Hold's status a pop-up.
  const nav = M_HTML.slice(M_HTML.indexOf('<div class="m-top-nav">'), M_HTML.indexOf('<section class="phone-warning-stack"'));
  assert.deepEqual([...nav.matchAll(/<button id="m-([^"]+)"/g)].map(m => m[1]),
    ['view-chat', 'view-programs', 'view-glimpse', 'view-expand', 'top-more', 'view-context', 'glare', 'help', 'pair-device', 'hold']);
  assert.ok(nav.indexOf('id="m-top-menu"') < nav.indexOf('id="m-view-context"') && nav.indexOf('id="m-top-more"') < nav.indexOf('id="m-top-menu"'));
  assert.doesNotMatch(M_HTML, /data-away-status-slot/);
});

test('WO-1: sessions.js selectFromV2, openCurrentManager, and cardStateFromRoom reconnect stopped Room Managers and keep purged/archived/worker rows read-only', async () => {
  // [ap:40QKKD] §§2.2, 4.3, 5.1: keep the unreconciled crash case and add both stopped causes.
  for (const [sid, runtime] of [[CLAUDE_SID, 'claude'], [NEON_SID, 'antigravity']]) for (const [liveState, endedByAct] of [['running', false], ['stopped', false], ['stopped', true]]) {
    const sleepingReply = roomSessionReply(sid, {
      runtime,
      state: liveState === 'stopped' ? 'closed' : 'open',
      live_state: liveState,
      ended_by_act: endedByAct,
      process: 'gone',
      shows: 'gone',
      generation: 1,
    });
    // 1. selectFromV2 targets the sleeping Manager (never falls into setReadOnlySession).
    const host1 = makeSessionsHost(new Map([[sid, sleepingReply]]), { withApplyClaudeCard: true });
    await host1.api.selectFromV2(sid);
    assert.equal(host1.fetches.every(u => u.startsWith('/api/v2/sessions/')), true, runtime);
    assert.equal(host1.intents.length, 1, runtime);
    assert.deepEqual({ ...host1.intents[0].target }, { backend: runtime, targetRef: sid }, runtime);
    assert.equal(host1.posted.some(m => m.type === 'hello'), true, runtime);
    assert.equal(host1.api.state.session.lifecycle, 'sleeping', runtime);
    assert.equal(host1.api.state.session.capabilities.reconnect, true, runtime);
    assert.equal(host1.api.state.session.capabilities.nativeInput, false, runtime);
    // [ap:40QKKD] §§2.2, 4.3: stopped rows lose running controls; the unreconciled case keeps them.
    assert.equal(host1.api.state.session.capabilities.controls, runtime === 'claude' && liveState === 'running', runtime);
    assert.equal(host1.api.state.targetRoomId, sid, runtime);
    // cardStateFromRoom (reached via refreshTargetDisplay -> applyClaudeCard) sets gone:false, lifecycle:'sleeping'.
    for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r));
    await host1.api.refreshTargetDisplay();
    assert.equal(host1.appliedCards.length >= 1, true, runtime);
    assert.equal(host1.appliedCards.at(-1).card.gone, false, runtime);
    assert.equal(host1.appliedCards.at(-1).card.lifecycle, 'sleeping', runtime);

    // 2. openCurrentManager targets the sleeping primary Manager from v2MarksClient.getManagers().
    // [ap:40QKKD] §5.1: the stopped holder remains addressable through its seat.
    const mgrRow = { id: sid, runtime, state: sleepingReply.session.state, live_state: liveState, ended_by_act: endedByAct, purge_state: null, is_primary: true, display_name: 'Manager-Session-431' };
    const host2 = makeSessionsHost(new Map([[sid, sleepingReply]]), { mountV2: true, managers: [mgrRow] });
    const opened = await host2.api.openCurrentManager(sid);
    assert.equal(opened, true, runtime);
    assert.equal(host2.intents.length, 1, runtime);
    assert.deepEqual({ ...host2.intents[0].target }, { backend: runtime, targetRef: sid }, runtime);
    assert.equal(host2.posted.some(m => m.type === 'hello'), true, runtime);
    assert.equal(host2.fetches.every(u => !u.startsWith('/api/claude/target')), true, runtime);
  }

  // 3. [ap:40QKKD] §§5.1, 6.2: purged rows stay read-only; archive and role exclusions remain.
  const purgedSid = 'cc-33333333-e96d-43ce-b793-2c7fdf04066b';
  const histSid = 'cc-44444444-e96d-43ce-b793-2c7fdf04066b';
  const archFlagSid = 'agy-55555555-d13f-4b7b-b082-bb275a0b49ad';
  const workerSid = 'agy-66666666-d13f-4b7b-b082-bb275a0b49ad';
  const replies = new Map([
    [purgedSid, roomSessionReply(purgedSid, { state: 'closed', live_state: 'stopped', ended_by_act: true, purge_state: 'purged', process: 'gone', shows: 'gone', generation: 1 })],
    [histSid, { ...roomSessionReply(histSid, { state: 'open', process: 'gone', shows: 'gone', generation: 1 }), copy: 'historical' }],
    [archFlagSid, roomSessionReply(archFlagSid, { runtime: 'antigravity', archived: true, state: 'open', process: 'gone', shows: 'gone', generation: 1 })],
    [workerSid, roomSessionReply(workerSid, { runtime: 'antigravity', role: 'worker', is_manager: false, state: 'open', process: 'gone', shows: 'gone', generation: 1 })],
  ]);
  const roHost = makeSessionsHost(replies);
  for (const sid of [purgedSid, histSid, archFlagSid, workerSid]) {
    await roHost.api.selectFromV2(sid);
    assert.equal(roHost.api.state.session.capabilities.reconnect, false, sid);
    assert.equal(roHost.api.state.targetRoomId, null, sid);
  }
  assert.equal(roHost.intents.length, 0);
  assert.equal(roHost.fetches.every(u => !u.startsWith('/api/claude/target')), true);
});

test('WO-1: app.js handleTargetMessage, refreshRoomState, reload revalidation, and Reconnect handle stopped Room Managers without forgotten-records falsehood', async () => {
  // [ap:40QKKD] §§2.2, 4.3, 5.1: keep the unreconciled crash case and add both stopped causes.
  for (const [sid, runtime] of [[CLAUDE_SID, 'claude'], [NEON_SID, 'antigravity']]) for (const [liveState, endedByAct] of [['running', false], ['stopped', false], ['stopped', true]]) {
    const f = pane();
    const calls = [];
    const posted = [];
    const child = { postMessage: m => posted.push(m) };
    const origin = 'http://127.0.0.1:9911';
    f.ctx.location = { origin };
    f.ctx.origin = origin;
    f.el('claude-sessions-frame').contentWindow = child;
    f.api.state.editorId = 'ed-1';

    let currentReply = roomSessionReply(sid, {
      runtime,
      state: liveState === 'stopped' ? 'closed' : 'open',
      live_state: liveState,
      ended_by_act: endedByAct,
      process: 'gone',
      shows: 'gone',
      generation: 1,
    });
    const reconnects = [];
    f.ctx.fetch = async (url, opts) => {
      calls.push({ url, body: opts?.body ? JSON.parse(opts.body) : null });
      if (url.startsWith('/api/claude/target')) throw new Error('retired /api/claude/target must never be called');
      if (url === '/api/v2/sessions/' + encodeURIComponent(sid)) return jsonResp(currentReply);
      if (url === '/api/v2/managers') return jsonResp({ ok: true, managers: [] });
      if (url === '/api/claude/reconnect') {
        reconnects.push(JSON.parse(opts.body));
        // [ap:40QKKD] §5.4: next_generation restores running and clears the act cause.
        currentReply = roomSessionReply(sid, { runtime, state: 'open', live_state: 'running', ended_by_act: false, process: 'alive', shows: 'idle', generation: 2 });
        return jsonResp({ schemaVersion: 1, result: { session: sid, generation: 2 } });
      }
      throw new Error('unexpected fetch: ' + url);
    };

    // 1. Selecting a sleeping Room Manager via handleTargetMessage.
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
    assert.equal(f.api.state.claudeTarget.gone, false, runtime);
    assert.equal(f.api.state.claudeTarget.lifecycle, 'sleeping', runtime);
    assert.deepEqual(
      { ...f.api.state.claudeTarget.capabilities },
      // [ap:40QKKD] §§2.2, 4.3: stopped Managers reconnect without running controls.
      { nativeInput: false, controls: runtime === 'claude' && liveState === 'running', reconnect: true },
      runtime,
    );
    assert.equal(f.api.reconnectableManager(), true, runtime);
    assert.equal(f.el('claude-reselect').hidden, false, runtime);
    assert.equal(f.el('claude-reselect').disabled, false, runtime);
    for (const txt of [f.api.endedManagerText(f.api.state.claudeTarget), f.api.state.nativeTargetStatus, f.el('target-pill').textContent, f.el('target-pill').title]) {
      assert.doesNotMatch(txt, /records were forgotten/i, runtime);
      assert.doesNotMatch(txt, /Send cannot resume it/i, runtime);
    }

    // 2. refreshRoomState on the sleeping Room Manager keeps reconnectable state truthful.
    await f.api.refreshRoomState(sid);
    assert.equal(f.api.state.claudeTarget.gone, false, runtime);
    assert.equal(f.api.state.claudeTarget.lifecycle, 'sleeping', runtime);
    assert.equal(f.api.state.claudeTarget.capabilities.reconnect, true, runtime);
    assert.equal(f.api.reconnectableManager(), true, runtime);
    assert.equal(f.el('claude-reselect').hidden, false, runtime);
    assert.doesNotMatch(f.api.state.nativeTargetStatus, /records were forgotten/i, runtime);
    assert.doesNotMatch(f.el('target-pill').title, /records were forgotten/i, runtime);

    // 3. Clicking Reconnect Manager posts POST /api/claude/reconnect with { targetRef, generation: 1 } and refreshes Room state.
    const rc = await f.api.reselectCurrentManager();
    assert.ok(rc, runtime);
    assert.deepEqual(reconnects, [{ targetRef: sid, generation: 1 }], runtime);
    assert.equal(f.api.state.claudeTarget.lifecycle, 'live', runtime);
    assert.equal(f.api.state.claudeTarget.generation, 2, runtime);
    assert.equal(f.api.isClaudeManager(), true, runtime);

    // 4. [ap:40QKKD] §2.2: reload with unchanged capabilities. Keep the running alive -> gone
    // schedule; stopped rows are saved stopped, since their running controls have already changed.
    const savedTarget = f.api.validatedClaudeTarget(
      roomSessionReply(sid, { runtime, state: liveState === 'stopped' ? 'closed' : 'open', live_state: liveState, ended_by_act: endedByAct, process: liveState === 'running' ? 'alive' : 'gone', shows: liveState === 'running' ? 'idle' : 'gone', generation: 1 }),
      sid,
    );
    const fReload = pane();
    fReload.storage.set(fReload.api.K.claudeTarget, JSON.stringify(savedTarget));
    fReload.ctx.fetch = async url => {
      if (url.startsWith('/api/claude/target')) throw new Error('retired /api/claude/target must never be called');
      if (url === '/api/v2/sessions/' + encodeURIComponent(sid)) {
        // [ap:40QKKD] §§2.2, 5.1: a saved stopped identity remains resumable.
        return jsonResp(roomSessionReply(sid, { runtime, state: liveState === 'stopped' ? 'closed' : 'open', live_state: liveState, ended_by_act: endedByAct, process: 'gone', shows: 'gone', generation: 1 }));
      }
      throw new Error('unexpected reload fetch: ' + url);
    };
    await fReload.api.initializeTargetState();
    assert.equal(fReload.api.state.claudeTargetError, null, runtime);
    assert.equal(fReload.api.state.claudeTarget.gone, false, runtime);
    assert.equal(fReload.api.state.claudeTarget.lifecycle, 'sleeping', runtime);
    assert.equal(fReload.api.reconnectableManager(), true, runtime);
    assert.equal(fReload.el('claude-reselect').hidden, false, runtime);
    assert.doesNotMatch(fReload.api.state.nativeTargetStatus, /records were forgotten/i, runtime);

    // 5. [ap:40QKKD] §§5.1, 6.2: keep the saved-running -> unavailable schedule,
    // with deletion, not stopping, removing the saved running capabilities.
    const savedLive = f.api.validatedClaudeTarget(
      roomSessionReply(sid, { runtime, process: 'alive', shows: 'idle', generation: 1 }),
      sid,
    );
    const fPurgedReload = pane();
    fPurgedReload.storage.set(fPurgedReload.api.K.claudeTarget, JSON.stringify(savedLive));
    fPurgedReload.ctx.fetch = async url => {
      if (url === '/api/v2/sessions/' + encodeURIComponent(sid)) {
        return jsonResp(roomSessionReply(sid, { runtime, state: 'closed', live_state: 'stopped', ended_by_act: true, purge_state: 'purged', process: 'gone', shows: 'gone', generation: 1 }));
      }
      throw new Error('unexpected purged reload fetch: ' + url);
    };
    await fPurgedReload.api.initializeTargetState();
    assert.equal(fPurgedReload.api.state.claudeTarget, null, runtime);

    assert.equal(calls.every(c => !c.url.startsWith('/api/claude/target')), true, runtime);
  }
});

test('WO-1 & WO-2 negative postconditions: no shows===gone forgotten-records mapping and no duplicate primary opening Send', () => {
  assert.doesNotMatch(APP_SRC, /meta\.shows\s*===\s*['"]gone['"]/);
  assert.doesNotMatch(APP_SRC, /!gone\s*&&\s*processGone/);
  assert.doesNotMatch(APP_SRC, /\bsendSessionOpening\b/);
  assert.doesNotMatch(SESSIONS_SRC, /row\?\.shows\s*===\s*['"]gone['"]/);
  assert.doesNotMatch(SESSIONS_SRC, /meta\.shows\s*!==\s*['"]gone['"]\s*&&\s*processGone/);
  assert.doesNotMatch(SESSIONS_SRC, /gone\s*:\s*meta\.shows\s*===\s*['"]gone['"]/);
  assert.doesNotMatch(M_JS, /followed by one keyed opening POST \/api\/send/);
  assert.doesNotMatch(M_JS, /openingSendId/);
});
