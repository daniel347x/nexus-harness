const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../tool-previews.js'), 'utf8');

function row(partId, messageId = 'message', sessionId = 'session', instanceId = 'instance') {
  const classes = new Set();
  const summary = {
    label: null, status: {},
    classList: { add: value => classes.add(value), contains: value => classes.has(value) },
    querySelector(selector) { return selector === '.opc-tool-argument-preview' ? this.label : this.status; },
    insertBefore(label, status) { assert.equal(status, this.status); this.label = label; },
  };
  return {
    dataset: { partId, messageId, sessionId, instanceId }, summary,
    getClientRects: () => [1],
    querySelector: () => summary,
  };
}

function record(parts, completed = true, id = 'message') {
  return { data: { id, type: 'assistant', time: completed ? { completed: 1 } : {},
    content: parts.map(([id, input]) => ({ id, type: 'tool', state: { status: completed ? 'completed' : 'running', input } })) } };
}

function harness(rows, fetcher) {
  let now = 0, timeout, interval, observer;
  const requests = [];
  const document = {
    hidden: false, documentElement: {},
    querySelectorAll: () => rows,
    createElement: () => ({ textContent: '', setAttribute() {} }),
    addEventListener() {},
  };
  vm.runInNewContext(source, {
    document, Date: { now: () => now }, AbortSignal,
    setTimeout: callback => { timeout = callback; return 1; },
    setInterval: callback => { interval = callback; },
    MutationObserver: class { constructor(callback) { observer = callback; } observe() {} },
    fetch: async (url, options) => {
      requests.push({ url, options });
      const body = await fetcher(url, requests.length);
      return { ok: true, json: async () => body };
    },
  });
  return {
    requests, document,
    mutate: () => observer(),
    async tick(ms = 0) {
      now += ms;
      interval();
      for (let i = 0; i < 12; i++) {
        if (timeout) { const callback = timeout; timeout = null; callback(); }
        await Promise.resolve();
      }
    },
  };
}

test('all tool rows in one message share one GET and preserve native controls', async () => {
  const rows = Array.from({ length: 25 }, (_, i) => row(`part-${i}`));
  const h = harness(rows, () => record(rows.map(r => [r.dataset.partId, { verb: 'read', path: 'file' }])));
  await h.tick();
  assert.equal(h.requests.length, 1);
  assert.equal(h.requests[0].url, '/workspaces/instance/instance/api/session/session/message/message');
  assert.equal(h.requests[0].options.credentials, 'include');
  assert.equal(h.requests[0].options.method, undefined); // GET, never writes.
  for (const r of rows) assert.equal(r.summary.label.textContent, '{"verb":"read","path":"file"}');
  const label = rows[0].summary.label;
  await h.tick(20000);
  assert.equal(h.requests.length, 1);
  assert.equal(rows[0].summary.label, label);
});

test('pending inputs update, complete records cache, native replacement is annotated', async () => {
  const rows = [row('part')];
  const h = harness(rows, (_, call) => record([['part', call === 1 ? undefined : { command: 'pwd' }]], call > 1));
  await h.tick();
  assert.equal(rows[0].summary.label.textContent, '');
  await h.tick(2000);
  assert.equal(rows[0].summary.label.textContent, '{"command":"pwd"}');
  rows[0] = row('part');
  h.mutate();
  await h.tick(2000);
  assert.equal(rows[0].summary.label.textContent, '{"command":"pwd"}');
  assert.equal(h.requests.length, 2);
});

test('record association survives session/instance changes and row reuse', async () => {
  const rows = [row('part', 'message', 's/one', 'i one')];
  const h = harness(rows, url => record([['part', { url }]]));
  await h.tick();
  assert.match(h.requests[0].url, /i%20one\/instance\/api\/session\/s%2Fone/);
  rows[0].dataset.sessionId = 'other';
  await h.tick(2000);
  assert.match(rows[0].summary.label.textContent, /session\/other/);
  assert.equal(h.requests.length, 2);
});

test('available running inputs do not repeatedly download outputs; newly mounted parts refresh', async () => {
  const rows = [row('part')];
  const h = harness(rows, (_, call) => record(call === 1 ? [['part', { command: 'pwd' }]]
    : [['part', { command: 'pwd' }], ['next', { verb: 'read' }]], false));
  await h.tick();
  await h.tick(10000);
  assert.equal(h.requests.length, 1);
  rows.push(row('next'));
  await h.tick();
  assert.equal(h.requests.length, 2);
  assert.equal(rows[1].summary.label.textContent, '{"verb":"read"}');
});

test('bounded safe JSON preview reads original input, not inline HTML', async () => {
  const rows = [row('part')];
  const h = harness(rows, () => record([['part', { verb: 'edit', note: '<img onerror=alert(1)>\n' + 'x'.repeat(12000) }]]));
  await h.tick();
  const label = rows[0].summary.label;
  assert.match(label.textContent, /^\{"verb":"edit"/);
  assert.match(label.textContent, /<img onerror=alert\(1\)>/);
  assert.equal(label.textContent.length, 1201);
  assert.ok(label.textContent.endsWith('…'));
  assert.ok(!label.textContent.includes('\n'));
  assert.equal(label.innerHTML, undefined);
});

test('failures are throttled, retry and wrong-message data never gets associated', async () => {
  const rows = [row('part')];
  const h = harness(rows, (_, call) => {
    if (call === 1) throw new Error('offline');
    return record([['part', { ok: true }]], true, call === 2 ? 'wrong-message' : 'message');
  });
  await h.tick();
  assert.equal(rows[0].summary.label.textContent, 'arguments unavailable');
  await h.tick(14000);
  assert.equal(h.requests.length, 1);
  await h.tick(1000);
  assert.equal(rows[0].summary.label.textContent, 'arguments unavailable');
  await h.tick(15000);
  assert.equal(rows[0].summary.label.textContent, '{"ok":true}');
});

test('reads cap concurrency, drain queued messages, and skip hidden pages', async () => {
  const rows = Array.from({ length: 5 }, (_, i) => row('part', `m${i}`));
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const h = harness(rows, async url => { await gate; return record([['part', {}]], true, url.split('/').pop()); });
  await h.tick();
  assert.equal(h.requests.length, 3);
  release();
  await h.tick();
  assert.equal(h.requests.length, 5);
  h.document.hidden = true;
  rows.push(row('part', 'm5'));
  await h.tick(3000);
  assert.equal(h.requests.length, 5);
  h.document.hidden = false;
  await h.tick();
  assert.equal(h.requests.length, 6);
});
