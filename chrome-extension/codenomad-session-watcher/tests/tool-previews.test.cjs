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
    content: parts.map(([id, input, name = 'bash', status = completed ? 'completed' : 'running']) => ({ id, type: 'tool', name,
      state: { status, input } })) } };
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
  const context = {
    document, Date: { now: () => now }, AbortSignal,
    setTimeout: callback => { timeout = callback; return 1; },
    setInterval: callback => { interval = callback; },
    MutationObserver: class { constructor(callback) { observer = callback; } observe() {} },
    fetch: async (url, options) => {
      requests.push({ url, options });
      const body = await fetcher(url, requests.length);
      return { ok: true, json: async () => body };
    },
  };
  // Test-only visibility verifies originals remain retained; production exports no page globals.
  vm.runInNewContext(source.replace('const cache = new Map();', 'const cache = new Map(); globalThis.testCache = cache;'), context);
  return {
    requests, document, cache: context.testCache,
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

test('SDK streaming empty input recovers to completed point.capture with large original content', async () => {
  const input = { verb: 'point.capture', params: { parent_handle: '[ap:47K1C8]',
    name: '⚡ Worker Clause · QUICK WORKER — ' + 'long title '.repeat(20) + ' · rev 1',
    ap_id: 'auto', tags: ['pct', 'pct-manager'],
    content: '# ⚡ QUICK WORKER\n\nYou are a **quick worker** ' + 'large original content\n'.repeat(2000)
      + 'plus its handle: done, partial or failed.' } };
  const rows = [row('part')];
  const h = harness(rows, (_, call) => call === 1
    ? record([['part', '', 'workflowy_anchor', 'streaming']], false)
    : record([['part', input, 'workflowy_anchor']]));
  await h.tick();
  assert.equal(rows[0].summary.label.textContent, '');
  assert.equal(rows[0].summary.label.hidden, true);
  await h.tick(2000);
  const display = JSON.parse(rows[0].summary.label.textContent);
  assert.equal(display.verb, 'point.capture');
  assert.equal(display.params.parent_handle, '[ap:47K1C8]');
  assert.equal(Array.from(display.params.content).length, 129);
  assert.ok(display.params.content.endsWith('plus its handle: done, partial or failed.'));
  assert.equal([...h.cache.values()][0].parts.get('part').input, input);
  await h.tick(10000);
  assert.equal(h.requests.length, 2); // Stop downloading output once final inputs are known.
});

test('serialized streaming input (even complete-looking JSON) stays pending until parsed running input', async () => {
  const rows = [row('part')];
  const input = { command: 'pwd' };
  const h = harness(rows, (_, call) => record([['part', call === 1 ? '{"command":'
    : call === 2 ? JSON.stringify(input) : input, 'bash', call < 3 ? 'streaming' : 'running']], false));
  await h.tick();
  assert.equal(rows[0].summary.label.textContent, '');
  await h.tick(2000);
  assert.equal(rows[0].summary.label.textContent, '');
  await h.tick(2000);
  assert.equal(rows[0].summary.label.textContent, '{"command":"pwd"}');
  await h.tick(10000);
  assert.equal(h.requests.length, 3);
});

test('genuine final string inputs, including empty and JSON-looking strings, are not reinterpreted or repolled', async () => {
  const rows = [row('empty'), row('string'), row('json')];
  const h = harness(rows, () => record([['empty', '', 'custom_tool', 'running'],
    ['string', 'a genuine string', 'custom_tool', 'completed'],
    ['json', '{"verb":"read"}', 'workflowy_anchor', 'completed']], false));
  await h.tick();
  assert.equal(rows[0].summary.label.textContent, '""');
  assert.equal(rows[1].summary.label.textContent, '"a genuine string"');
  assert.equal(JSON.parse(rows[2].summary.label.textContent), '{"verb":"read"}');
  await h.tick(10000);
  assert.equal(h.requests.length, 1);
});

test('completed or aborted message with unfinished streaming input does not poll indefinitely', async () => {
  const rows = [row('part')];
  const h = harness(rows, () => record([['part', '', 'bash', 'streaming']], true));
  await h.tick();
  assert.equal(rows[0].summary.label.textContent, '');
  await h.tick(10000);
  assert.equal(h.requests.length, 1);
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
  const input = JSON.parse(label.textContent);
  assert.equal(Array.from(input.note).length, 129);
  assert.ok(input.note.includes('…'));
  assert.ok(input.note.endsWith('x'.repeat(64)));
  assert.ok(!label.textContent.includes('\n'));
  assert.equal(label.innerHTML, undefined);
});

test('Workflowy params sort by original rendered lengths, stable ties, verb first; originals retained', async () => {
  const nested = Object.freeze({ z: 1, a: 2 });
  const params = Object.freeze({ longest: 'L'.repeat(500), shorter: 'S'.repeat(200),
    firstTie: 'equal', secondTie: '12345', number: 9, nested });
  const input = Object.freeze({ params, extra: true, verb: 'edit' });
  const before = JSON.stringify(input);
  const rows = [row('part')];
  const h = harness(rows, () => record([['part', input, 'workflowy_node']]));
  await h.tick();
  const display = JSON.parse(rows[0].summary.label.textContent);
  assert.equal(Object.keys(display)[0], 'verb');
  assert.deepEqual(Object.keys(display.params), ['number', 'firstTie', 'secondTie', 'nested', 'shorter', 'longest']);
  assert.deepEqual(Object.keys(display.params.nested), ['z', 'a']);
  assert.equal(display.params.shorter.length, 129);
  assert.equal(display.params.longest.length, 129); // Cropped lengths tie, originals do not.
  assert.equal(JSON.stringify(input), before);
  const retained = [...h.cache.values()][0].parts.get('part').input;
  assert.equal(retained, input);
  assert.equal(retained.params.longest.length, 500);
});

test('Workflowy family detection covers native and qualified names; other tools keep all key orders', async () => {
  const names = ['workflowy_node', 'functions.workflowy_anchor', 'mcp__workflowy__beacon',
    'workflowy.slice_group', 'workflowy_lightning_rod', 'bash', 'custom_node', 'notworkflowy_node'];
  const input = { params: { long: 'a long value', short: 1 }, verb: 'read' };
  const rows = names.map((_, i) => row(`part${i}`));
  const h = harness(rows, () => record(names.map((name, i) => [`part${i}`, input, name])));
  await h.tick();
  for (let i = 0; i < names.length; i++) {
    const display = JSON.parse(rows[i].summary.label.textContent);
    assert.deepEqual(Object.keys(display), i < 5 ? ['verb', 'params'] : ['params', 'verb'], names[i]);
    assert.deepEqual(Object.keys(display.params), i < 5 ? ['short', 'long'] : ['long', 'short'], names[i]);
  }
});

test('Workflowy ordering measures original JSON rendering, including escaped string characters', async () => {
  const input = { verb: 'edit', params: { escaped: '\n'.repeat(10), plain: 'a'.repeat(15), null: null, boolean: true } };
  const rows = [row('part')];
  const h = harness(rows, () => record([['part', input, 'workflowy_node']]));
  await h.tick();
  const display = JSON.parse(rows[0].summary.label.textContent);
  assert.deepEqual(Object.keys(display.params), ['null', 'boolean', 'plain', 'escaped']);
  assert.equal(display.params.escaped, input.params.escaped);
});

test('string crops preserve first/last 64 Unicode code points, short strings and nested key order', async () => {
  const unicode = '😀'.repeat(64) + 'discard me' + '🚀'.repeat(64);
  const input = { exact: '😀'.repeat(128), longer: 'a'.repeat(64) + 'x' + 'b'.repeat(64),
    nested: { z: unicode, a: ['short', unicode] } };
  const rows = [row('part')];
  const h = harness(rows, () => record([['part', input, 'bash']]));
  await h.tick();
  const display = JSON.parse(rows[0].summary.label.textContent);
  assert.equal(display.exact, input.exact);
  assert.equal(display.longer, 'a'.repeat(64) + '…' + 'b'.repeat(64));
  assert.equal(display.nested.z, '😀'.repeat(64) + '…' + '🚀'.repeat(64));
  assert.equal(Array.from(display.nested.z).length, 129);
  assert.equal(display.nested.a[0], 'short');
  assert.equal(display.nested.a[1], display.nested.z);
  assert.deepEqual(Object.keys(display.nested), ['z', 'a']);
  assert.equal([...h.cache.values()][0].parts.get('part').input.nested.z, unicode);
});

test('overall previews remain bounded after per-string crops without splitting surrogate pairs', async () => {
  const input = Object.fromEntries(Array.from({ length: 100 }, (_, i) => [`field${i}`, '😀'.repeat(100)]));
  const rows = [row('part')];
  const h = harness(rows, () => record([['part', input]]));
  await h.tick();
  const text = rows[0].summary.label.textContent;
  assert.equal(Array.from(text).length, 1201);
  assert.ok(text.endsWith('…'));
  assert.ok(!/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(text));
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
