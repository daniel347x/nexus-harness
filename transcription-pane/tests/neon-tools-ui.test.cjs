/* Desktop and mobile (/m) client contract checks for Neon tool calls and BEGIN TOOL RESULT DATA folding.
 * Exercises the actual production scripts: conversation-row.js, conversation-reader.js, tool-inspector.js,
 * and seen-latest.js (plus desktop sessions.js classification rules) without a visible browser. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '../static');
const SHARED = path.join(__dirname, '../../chrome-extension/codenomad-session-watcher');

const convRow = require(path.join(STATIC, 'conversation-row.js'));
const convReader = require(path.join(STATIC, 'conversation-reader.js'));
const seenCtx = vm.createContext({ Object, Array, Map, Set, Number, String, Boolean, Math, Date, RegExp });
seenCtx.globalThis = seenCtx;
vm.runInContext(fs.readFileSync(path.join(STATIC, 'seen-latest.js'), 'utf8'), seenCtx);
const seenLatest = seenCtx.opcSeenLatest;

const agyDescriptor = { backend: 'antigravity', history: false };

function neonEvent(patch = {}) {
  return {
    recordRef: 'rec_0', uuid: 'uuid-0', rowId: 'uuid-0', seq: 0,
    kind: 'assistant', scope: 'main', status: 'stored',
    time: 1796646400, partial: false, isMeta: false,
    text: '', textBytes: 0,
    calls: [], thinking: [], orphanResults: [],
    semanticKind: 'assistant',
    prose: { availability: 'stored', hasProse: false },
    ...patch,
  };
}

test('conversation-row folds identified BEGIN TOOL RESULT DATA frames silently while keeping ordinary metadata flagged', () => {
  const btrd = neonEvent({
    seq: 3, uuid: 'uuid-3', recordRef: 'rec_3',
    kind: 'metadata', isMeta: true, originKind: 'USER_INPUT', nativeSource: 'SYSTEM_SDK',
    text: '', textBytes: 0, toolResults: 1,
    semanticKind: 'meta', prose: { availability: 'stored', hasProse: false },
  });
  const projected = convRow.projectEvent(btrd, agyDescriptor);
  assert.equal(projected.empty, true);
  assert.equal(projected.display.silent, true, 'identified BEGIN TOOL RESULT DATA frame must fold silently on desktop');
  assert.equal(projected.prose.hasProse, false);
  assert.equal(projected.round.content, false);
  assert.equal(projected.semanticKind, 'meta');

  // Ordinary empty metadata (no toolResults or toolResults: 0) must remain a visible flag, not silent.
  for (const extra of [{}, { toolResults: 0 }]) {
    const ordinary = convRow.projectEvent(neonEvent({
      seq: 4, uuid: 'uuid-4', recordRef: 'rec_4',
      kind: 'metadata', isMeta: true, originKind: 'SYSTEM_MESSAGE',
      text: '', textBytes: 0, semanticKind: 'meta',
      prose: { availability: 'stored', hasProse: false }, ...extra,
    }), agyDescriptor);
    assert.equal(ordinary.empty, true);
    assert.equal(ordinary.display.silent, false);
  }

  // Non-frame metadata with visible text keeps its prose-free metadata display (not empty, not silent).
  const nonFrame = convRow.projectEvent(neonEvent({
    seq: 5, uuid: 'uuid-5', recordRef: 'rec_5',
    kind: 'metadata', isMeta: true, originKind: 'SYSTEM_MESSAGE',
    text: 'Background task finished.', textBytes: 25,
    semanticKind: 'meta', prose: { availability: 'stored', hasProse: false },
  }), agyDescriptor);
  assert.equal(nonFrame.empty, false);
  assert.equal(nonFrame.display.silent, false);
});

test('multi-chunk BEGIN TOOL RESULT DATA burst plus tool calls never pollutes rounds list (seen-latest.js)', () => {
  const toolCall = {
    id: 'agy-step-2', block: 0, callRef: 'call_2', name: 'mcp_workflowy_node',
    status: 'stored', inputBytes: 64, outputBytes: 120000,
    star: { key: 'item:antigravity:agy-00000000-0000-0000-0000-000000000001@uuid-2/agy-step-2', ref: 'r2' },
  };
  const events = [
    neonEvent({ seq: 0, uuid: 'u0', recordRef: 'r0', kind: 'user', text: 'Check the node.', textBytes: 15,
      semanticKind: 'user', prose: { availability: 'stored', hasProse: true },
      star: { key: 'item:antigravity:agy-00000000-0000-0000-0000-000000000001@u0', ref: 'r0' } }),
    neonEvent({ seq: 1, uuid: 'u1', recordRef: 'r1', kind: 'assistant', text: 'Reading now.', textBytes: 12,
      semanticKind: 'assistant', prose: { availability: 'stored', hasProse: true },
      star: { key: 'item:antigravity:agy-00000000-0000-0000-0000-000000000001@u1', ref: 'r1' } }),
    neonEvent({ seq: 2, uuid: 'u2', recordRef: 'r2', kind: 'assistant', calls: [toolCall],
      semanticKind: 'toolCarrier', prose: { availability: 'stored', hasProse: false } }),
  ];
  for (let i = 0; i < 20; i++) {
    events.push(neonEvent({
      seq: 3 + i, uuid: `u-btrd-${i}`, recordRef: `r-btrd-${i}`,
      kind: 'metadata', isMeta: true, originKind: 'USER_INPUT', nativeSource: 'SYSTEM_SDK',
      text: '', textBytes: 0, toolResults: 1, semanticKind: 'meta',
      prose: { availability: 'stored', hasProse: false },
    }));
  }
  events.push(neonEvent({ seq: 23, uuid: 'u23', recordRef: 'r23', kind: 'assistant',
    text: 'All 20 chunks verified and complete.', textBytes: 36,
    semanticKind: 'assistant', prose: { availability: 'stored', hasProse: true },
    star: { key: 'item:antigravity:agy-00000000-0000-0000-0000-000000000001@u23', ref: 'r23' } }));

  const projected = events.map(e => convRow.projectEvent(e, agyDescriptor));
  assert.equal(projected[2].semanticKind, 'toolCarrier');
  assert.equal(projected[2].display.role, 'toolCarrier');
  assert.equal(projected[2].display.silent, false);
  for (let i = 3; i < 23; i++) {
    assert.equal(projected[i].empty, true);
    assert.equal(projected[i].display.silent, true);
  }
  const roundItems = projected.map((f, idx) => ({
    ...f.round,
    seq: events[idx].seq,
    shown: !f.display.silent,
    semanticKind: f.semanticKind,
    hasProse: f.prose.hasProse,
  }));
  const win = { IntersectionObserver: class { observe() {} }, frameElement: null };
  const doc = { hidden: false, defaultView: win };
  const viewport = { ownerDocument: doc, getClientRects: () => [{}] };
  const tracker = seenLatest.create(viewport);
  const res = tracker.rounds('neon-conv', roundItems, { epoch: 'agy1_abc', history: 'claude', end: true });
  assert.equal(res.rounds.length, 2, 'only the two genuine assistant prose turns become rounds');
  assert.deepEqual(Array.from(res.rounds, r => r.info.reply.uuid), ['u1', 'u23']);
  assert.equal(res.rounds[1].info.tools, 1, 'tool call count on the second round reflects the single tool step, not 20 data chunks');
  const unread = seenLatest.unread(roundItems, { history: 'claude', reads: { isRead: () => false } });
  assert.equal(unread, 2, 'unread rounds count excludes tool-carrier rows and all 20 folded BTRD frames');
});

test('phone /m conversation-reader accepts Neon /api/claude/tool-record snapshot with backend=antigravity', () => {
  const snap = {
    schemaVersion: 1, backend: 'antigravity', callRef: 'agycall_1', fileEpoch: 'agy1_abc123',
    input: '{"verb":"read"}', output: 'Full verified original body',
    inputBytes: 15, outputBytes: 27, status: 'stored',
    inputAvailability: 'stored', outputAvailability: 'stored',
    caption: 'stored', artifactRef: null, inputFinal: true, live: true, terminal: true,
    time: 1796646400, resultTime: null, provenance: 'host-agy-stored',
    outputProvenance: 'retained original tool result; SHA-256 and size verified against its retention record; model receipt is not asserted',
  };
  const result = convReader.normalizePage(snap, { backend: 'antigravity' });
  assert.equal(result.outcome, 'ok');
  assert.equal(result.actualView.backend, 'antigravity');
  // A mismatched Claude envelope on an antigravity reader must still be rejected.
  assert.throws(() => convReader.normalizePage({ ...snap, backend: 'claude' }, { backend: 'antigravity' }),
    err => err.outcome === 'changedBinding');
});

test('desktop tool-inspector.js accepts Neon ToolMailbox snapshot (host-agy-stored + antigravity) and rejects tampering', async () => {
  const els = new Map();
  function makeEl(id) {
    const attrs = new Map();
    const classes = new Set();
    const el = {
      id, textContent: '', hidden: false, disabled: false, checked: false, open: false,
      title: '', scrollTop: 0, scrollLeft: 0,
      children: [],
      style: { setProperty() {} },
      classList: {
        toggle(name, on) { if (on === undefined) { if (classes.has(name)) classes.delete(name); else classes.add(name); } else if (on) classes.add(name); else classes.delete(name); },
        contains(name) { return classes.has(name); },
      },
      setAttribute(k, v) { attrs.set(k, String(v)); },
      getAttribute(k) { return attrs.get(k) ?? null; },
      addEventListener() {},
      append(...nodes) { el.children.push(...nodes); el.textContent += nodes.map(n => n?.textContent ?? String(n)).join(''); },
      replaceChildren(...nodes) { el.children = [...nodes]; el.textContent = nodes.map(n => n?.textContent ?? String(n)).join(''); },
      contains() { return false; },
      getBoundingClientRect() { return { height: 500 }; },
    };
    return el;
  }
  const ids = [
    'tool-inspector', 'inspector-input', 'inspector-output', 'inspector-note', 'inspector-time',
    'inspector-input-label', 'inspector-output-label', 'inspector-copy-input', 'inspector-copy-output',
    'inspector-pretty-input', 'inspector-pretty-output', 'inspector-readable-input', 'inspector-readable-output',
    'inspector-wrap-input', 'inspector-wrap-output', 'inspector-artifact', 'inspector-artifact-read',
    'inspector-artifact-label', 'inspector-artifact-text', 'inspector-artifact-copy', 'inspector-diff',
    'inspector-title', 'inspector-outer-divider', 'inspector-origin', 'inspector-clear', 'inspector-star',
    'inspector-divider', 'inspector-content', 'work-area', 'inspector-retry', 'claude-sessions-frame',
  ];
  for (const id of ids) els.set(id, makeEl(id));

  const identity = {
    storeRef: 's1', sessionRef: 'sess1', scopeRef: 'scope1', leafRef: 'leaf1', recordRef: 'rec1',
    sessionUuid: '9369d651-d908-4b62-8671-7517470b5e8a', scope: 'main',
    leafUuid: 'u2', recordUuid: 'u2', recordHash: 'a'.repeat(64),
    blockIndex: 0, callId: 'agy-step-2', callRef: 'agycall_1', fileEpoch: 'agy1_abc123',
  };
  const selection = {
    schemaVersion: 1, backend: 'claude', identity, callRef: 'agycall_1', fileEpoch: 'agy1_abc123',
    rowSource: 'host', toolName: 'mcp_workflowy_node', source: 'host',
    sessionTitle: 'agy-9369d651-d908-4b62-8671-7517470b5e8a', workspaceName: 'host-owned',
    provenance: 'host-agy-stored', selectorId: 'sel1', sequence: 1, observedAt: Date.now(),
  };
  const rawInput = '{"verb":"read"}';
  const rawOutput = 'Verified full Workflowy note body (75K+ equivalent)';
  let mode = 'valid';
  let recordCalls = 0;

  function makeResponse(obj) {
    const encoded = new TextEncoder().encode(JSON.stringify(obj));
    let done = false;
    return {
      ok: true, status: 200,
      body: {
        getReader() {
          return {
            async read() { if (done) return { done: true }; done = true; return { done: false, value: encoded }; },
            async cancel() {},
            releaseLock() {},
          };
        },
      },
    };
  }

  const ctx = vm.createContext({
    console, Date, Math, Object, Array, Map, Set, WeakMap, JSON, Error, Number, String, Boolean,
    TextEncoder, TextDecoder, URLSearchParams, encodeURIComponent,
    AbortController, AbortSignal,
    setTimeout: () => 1, clearTimeout: () => {}, setInterval: () => 1,
    document: {
      hidden: false,
      getElementById: id => els.get(id) || null,
      createElement: tag => makeEl(tag),
      createDocumentFragment: () => makeEl('#fragment'),
      createTextNode: t => ({ textContent: String(t) }),
      addEventListener() {},
      getSelection: () => null,
    },
    fetch: async url => {
      if (url === '/api/tool-selection') {
        return makeResponse({ epoch: 'mail1', revision: mode === 'valid' ? 1 : 2, selection });
      }
      if (url.startsWith('/api/tool-record')) {
        recordCalls++;
        const snap = {
          schemaVersion: 1, backend: mode === 'bad-backend' ? 'claude' : 'antigravity',
          callRef: 'agycall_1', fileEpoch: 'agy1_abc123',
          input: rawInput, output: rawOutput, diff: null, rowSource: 'host',
          inputBytes: Buffer.byteLength(rawInput), outputBytes: Buffer.byteLength(rawOutput),
          status: 'stored', inputAvailability: 'stored', outputAvailability: 'stored',
          caption: 'stored', artifactRef: null, inputFinal: true, live: true, terminal: true,
          time: 1796646400, resultTime: null,
          provenance: mode === 'bad-provenance' ? 'host-durable-feed' : 'host-agy-stored',
        };
        return makeResponse({
          schemaVersion: 1, backend: 'claude', epoch: 'mail1', revision: mode === 'valid' ? 1 : 2,
          selection, identity, snapshot: snap, status: 'stored',
          provenance: 'host-agy-stored', fetchedAt: Date.now(),
        });
      }
      throw new Error('Unexpected fetch: ' + url);
    },
  });
  ctx.globalThis = ctx;
  ctx.window = ctx;
  vm.runInContext(fs.readFileSync(path.join(SHARED, 'tool-record-text.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(STATIC, 'tool-reading.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(STATIC, 'tool-inspector.js'), 'utf8'), ctx);

  // Flush all async ticks for initial pollInspection() -> readInspection() -> render().
  const flush = async () => { for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r)); };
  await flush();
  assert.equal(recordCalls, 1);
  assert.match(els.get('inspector-origin').textContent, /^Neon · agy-9369d651/);
  assert.equal(els.get('inspector-note').classList.contains('error'), false,
    'expected clean Neon inspect, got: ' + els.get('inspector-note').textContent);
  assert.match(els.get('inspector-output').textContent, /Verified full Workflowy note body/);
  assert.equal(els.get('inspector-copy-input').disabled, false);
  assert.equal(els.get('inspector-copy-output').disabled, false);

  // Tampered backend on Neon snapshot must fail closed with 409 error note.
  mode = 'bad-backend';
  els.get('inspector-retry').onclick();
  await flush();
  assert.equal(els.get('inspector-note').classList.contains('error'), true);
  assert.match(els.get('inspector-note').textContent, /Selected native source\/identity changed/);

  // Tampered provenance on Neon snapshot must also fail closed with 409 error note.
  mode = 'bad-provenance';
  els.get('inspector-retry').onclick();
  await flush();
  assert.equal(els.get('inspector-note').classList.contains('error'), true);
  assert.match(els.get('inspector-note').textContent, /Selected native source\/identity changed/);
});
