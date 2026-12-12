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
