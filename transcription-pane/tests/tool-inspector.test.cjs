// The desktop Tool Inspector (static/tool-inspector.js) offline: direct on-demand V2 reads through
// showV2Tool/fetchDetail, local ✕ Clear/unhold, visible errors, and the shared tool-reading views.
// No V1 mailbox, poller, server, browser or network is touched here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const source = fs.readFileSync(path.join(__dirname, '../static/tool-inspector.js'), 'utf8');
const readingSource = fs.readFileSync(path.join(__dirname, '../static/tool-reading.js'), 'utf8');
const shared = fs.readFileSync(path.join(__dirname, '../static/tool-record-text.js'), 'utf8');

function fixture() {
  let now = 10000, range = null, failClipboard = false;
  const elements = new Map(), listeners = new Map(), copies = [], intervals = [], fetches = [];
  function textNode(text = '') {
    const node = { children: [], attributes: {}, hidden: false,
      append(...nodes) { this.children.push(...nodes); },
      replaceChildren(...nodes) { this.children = nodes.length === 1 && nodes[0].fragment ? nodes[0].children : nodes; },
      getAttribute(k) { return this.attributes[k] ?? null; }, setAttribute(k, v) { this.attributes[k] = String(v); } };
    let content = text;
    Object.defineProperty(node, 'textContent', {
      get() { return this.children.length ? this.children.map(n => n.textContent).join('') : content; },
      set(value) { content = value; this.children = []; } });
    return node;
  }
  const el = id => {
    if (!elements.has(id)) {
      const classes = new Set(), events = new Map();
      elements.set(id, Object.assign(textNode(), { id, hidden: false, scrollTop: 0, scrollLeft: 0,
        attributes: {}, events, focusCount: 0, style: { values: {}, setProperty(k, v) { this.values[k] = v; } },
        classList: { toggle(k, v) { v ? classes.add(k) : classes.delete(k); }, contains: k => classes.has(k) },
        addEventListener: (k, f) => events.set(k, f),
        contains: node => node?.owner === id, getBoundingClientRect: () => ({ height: 400 }),
        setPointerCapture() {}, focus() { this.focusCount++; } }));
    }
    return elements.get(id);
  };
  const ctx = {
    document: { hidden: false, getElementById: el, getSelection: () => range,
      createDocumentFragment: () => Object.assign(textNode(), { fragment: true }),
      createElement: tag => Object.assign(textNode(), { tagName: tag }),
      createTextNode: textNode,
      addEventListener: (k, f) => listeners.set(k, f) },
    AbortSignal, AbortController, TextEncoder, TextDecoder, URLSearchParams,
    Date: class extends Date { static now() { return now; } },
    setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; }, clearInterval() {},
    navigator: { clipboard: { writeText: async text => { if (failClipboard) throw new Error('denied'); copies.push(text); } } },
    fetch: async (url, options) => { fetches.push([String(url), options]); throw new Error('unexpected fetch: ' + url); },
  };
  vm.runInNewContext(shared, ctx);
  vm.runInNewContext(readingSource, ctx);
  vm.runInNewContext(source, ctx);
  return { api: ctx.opcToolInspector, reading: ctx.opcToolReading, text: ctx.opcToolText, ctx, el, listeners, copies,
    intervals, fetches, advance: (ms = 1000) => { now += ms; }, tick: () => { for (const timer of intervals) timer.fn(); },
    range: value => { range = value; }, denyClipboard: () => { failClipboard = true; } };
}

const V2 = (tool = {}, extra = {}) => ({ tool: { available: true, input: '{"command":"pwd"}', output: '/work',
  input_bytes: 17, output_bytes: 5, status: 'completed', ...tool }, ...extra });
const call = (fetchDetail, over = {}) => ({ sessionId: 'ses_v2', sessionTitle: 'Session title', runtime: 'opencode',
  turn: { ts: 1792000000000 }, tool: { id: 'call_1', name: 'bash', status: 'completed' }, fetchDetail, ...over });
const plain = value => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let i = 0; i < 4; i++) await Promise.resolve(); };

test('showV2Tool refuses an incomplete click without touching the held pane or fetching', async () => {
  const f = fixture();
  assert.equal(f.api.showV2Tool(), false);
  assert.equal(f.api.showV2Tool({ sessionId: 's', tool: { id: 'c' } }), false, 'no fetchDetail');
  assert.equal(f.api.showV2Tool({ sessionId: 's', tool: {}, fetchDetail: () => assert.fail('never fetch') }), false);
  assert.equal(f.api.showV2Tool({ tool: { id: 'c' }, fetchDetail: () => assert.fail('never fetch') }), false);
  assert.equal(f.el('tool-inspector').classList.contains('held'), false);
  assert.equal(f.fetches.length, 0);
});

test('showV2Tool fetches on demand once, paints V2 input/output through Pretty/Readable/Wrap/Copy and leaves no network of its own', async () => {
  const f = fixture();
  let detailCalls = 0, detailArg = 'unset';
  const input = ' \r\n' + String.raw`{"command":"pwd","doc":"a\n\tb😀"}` + '  ';
  const output = 'line one\nline two';
  const fetchDetail = async (...args) => { detailArg = args; detailCalls++; return V2({ input, output, input_truncated: true }); };
  const shown = f.api.showV2Tool(call(fetchDetail));
  assert.equal(shown, true);
  assert.equal(f.el('inspector-note').textContent, 'Fetching full tool call from V2…');
  assert.equal(f.el('inspector-title').textContent, 'bash');
  assert.equal(f.el('tool-inspector').classList.contains('held'), true);
  assert.equal(f.el('inspector-outer-divider').hidden, false);
  assert.equal(f.el('inspector-clear').disabled, false);
  assert.equal(f.el('inspector-origin').textContent, 'OpenCode · Session title · ses_v2\ncall call_1 · on-demand V2 native read');
  assert.equal(detailCalls, 1);
  assert.deepEqual(detailArg, [], 'the click hands no session/tool arguments; fetchDetail already captured them');
  await settle();
  assert.equal(detailCalls, 1, 'one on-demand read, never a poll');
  assert.equal(f.el('inspector-note').textContent, 'completed · loaded on demand from V2');
  assert.equal(f.el('inspector-note').classList.contains('error'), false);
  assert.match(f.el('inspector-input-label').textContent, /^Input \([0-9.]+ KiB · truncated at 2 MB\)/);
  assert.match(f.el('inspector-output-label').textContent, /^Output \([0-9.]+ KiB\)/);
  // Readable and Pretty default ON: the JSON document string renders as a reading block; raw copy stays exact.
  assert.equal(f.el('inspector-pretty-input').checked, true);
  assert.equal(f.el('inspector-readable-input').checked, true);
  assert.equal(f.el('inspector-readable-output').checked, true);
  assert.ok(f.el('inspector-input').children.some(node => node.className === 'inspector-document' && node.textContent === 'a\n\tb😀'));
  assert.match(f.el('inspector-input-label').textContent, /reading view \(not JSON\)/);
  // Independent Word wrap is CSS only; Copy is always the raw held text, under every combination.
  f.el('inspector-wrap-input').checked = false; f.el('inspector-wrap-input').onchange();
  assert.ok(f.el('inspector-input').classList.contains('inspector-nowrap'));
  assert.ok(!f.el('inspector-output').classList.contains('inspector-nowrap'));
  f.el('inspector-pretty-input').checked = false; f.el('inspector-pretty-input').onchange();
  assert.equal(f.el('inspector-input').textContent, input);
  assert.equal(f.el('inspector-readable-input').disabled, true);
  f.el('inspector-readable-input').checked = false; f.el('inspector-readable-input').onchange();
  f.el('inspector-pretty-output').checked = false; f.el('inspector-pretty-output').onchange();
  assert.equal(f.el('inspector-output').textContent, output);
  await f.el('inspector-copy-input').onclick(); await f.el('inspector-copy-output').onclick();
  assert.deepEqual(f.copies, [input, output]);
  f.el('inspector-pretty-input').checked = true; f.el('inspector-pretty-input').onchange();
  assert.equal(f.el('inspector-readable-input').disabled, false);
  // Clipboard denial is a visible note, not a throw.
  f.denyClipboard();
  await f.el('inspector-copy-input').onclick();
  assert.equal(f.el('inspector-note').textContent, 'Clipboard unavailable; turn Pretty JSON off, then select and copy the original text manually.');
  assert.equal(f.el('inspector-note').classList.contains('error'), true);
  assert.equal(f.el('inspector-input').focusCount, 0);
  assert.equal(f.fetches.length, 0, 'the inspector itself never fetches anything');
  assert.deepEqual(plain(f.api.held()), { backend: 'opencode', sessionId: 'ses_v2', v2: true });
  assert.equal(Object.isFrozen(f.api.held()), true);
  assert.equal(f.api.heldCallRef(), null, 'V2 holds callId, not a V1 callRef');
});

test('showV2Tool reports missing/truncated V2 bytes honestly and shows every runtime label', async () => {
  const f = fixture();
  f.api.showV2Tool(call(async () => ({ tool: { available: true, status: 'completed' } }), { runtime: 'claude', sessionTitle: undefined }));
  await settle();
  assert.equal(f.el('inspector-origin').textContent, 'Claude · ses_v2 · ses_v2\ncall call_1 · on-demand V2 native read');
  assert.equal(f.el('inspector-input-label').textContent, 'Input (0 KiB)');
  assert.equal(f.el('inspector-output-label').textContent, 'Output (0 KiB)');
  const g = fixture();
  g.api.showV2Tool(call(async () => V2({ input: '👋', output: 'ok', input_bytes: 4, output_bytes: 2 }), { runtime: 'antigravity' }));
  assert.match(g.el('inspector-origin').textContent, /^Neon · Session title · ses_v2/);
  await settle();
  assert.match(g.el('inspector-input-label').textContent, /^Input \(0\.004 KiB\)/);
  const h = fixture();
  h.api.showV2Tool(call(async () => V2({ output: 'o', output_bytes: 1, output_truncated: true }), { runtime: 'unknown-engine' }));
  assert.match(h.el('inspector-origin').textContent, /^engine not recorded · Session title · ses_v2/);
  await settle();
  assert.match(h.el('inspector-output-label').textContent, /^Output \(0\.001 KiB · truncated at 2 MB\)/);
});

test('showV2Tool surfaces an unavailable body, an HTTP/error throw and a V2-unavailable throw visibly; Retry re-reads the same held call', async () => {
  const f = fixture();
  let reads = 0;
  const fetchDetail = async () => {
    reads++;
    if (reads === 1) return { tool: { available: false, reason: 'Tool body was not retained.' } };
    if (reads === 2) throw new Error('HTTP 502');
    if (reads === 3) throw Object.assign(new Error('no route'), { unavailable: true });
    return V2({ output: 'found on manual retry' });
  };
  assert.equal(f.api.showV2Tool(call(fetchDetail)), true);
  await settle();
  assert.equal(f.el('inspector-note').textContent, 'Tool body was not retained.');
  assert.equal(f.el('inspector-note').classList.contains('error'), true);
  assert.equal(f.el('inspector-output').textContent, '');
  f.el('inspector-retry').onclick(); await settle();
  assert.equal(f.el('inspector-note').textContent, 'HTTP 502');
  assert.equal(f.el('inspector-note').classList.contains('error'), true);
  f.el('inspector-retry').onclick(); await settle();
  assert.equal(f.el('inspector-note').textContent, 'Manager App V2 unavailable (restarting?) — click refresh to retry.');
  assert.equal(f.el('inspector-note').classList.contains('error'), true);
  assert.equal(reads, 3);
  f.el('inspector-retry').onclick(); await settle();
  assert.equal(f.el('inspector-note').textContent, 'completed · loaded on demand from V2');
  assert.equal(f.el('inspector-note').classList.contains('error'), false);
  assert.equal(f.el('inspector-output').textContent, 'found on manual retry');
  assert.equal(reads, 4);
  // Without a held V2 call, Retry explains and does nothing else.
  f.el('inspector-clear').onclick();
  f.el('inspector-retry').onclick();
  assert.equal(f.el('inspector-note').textContent, 'Nothing to re-read: click a tool in the conversation to inspect it.');
  assert.equal(f.el('inspector-note').classList.contains('error'), false);
});

test('a late V2 detail response never paints after a newer click or after ✕ Clear', async () => {
  const f = fixture();
  let releaseHand;
  const first = new Promise(resolve => { releaseHand = resolve; });
  f.api.showV2Tool(call(() => first, { tool: { id: 'call_old', name: 'old' } }));
  await settle();
  f.api.showV2Tool(call(async () => V2({ input: '{"new":true}', output: 'NEW', input_bytes: 11, output_bytes: 3 }), { tool: { id: 'call_new', name: 'new tool' } }));
  await settle();
  releaseHand(V2({ input: '{"old":true}', output: 'OLD' }));
  await settle();
  assert.equal(f.el('inspector-input').textContent.includes('"old"'), false);
  assert.equal(f.el('inspector-note').textContent, 'completed · loaded on demand from V2');
  assert.equal(f.el('inspector-title').textContent, 'new tool');
  // Clear during a held read: the late answer cannot revive the pane.
  let releaseAgain;
  f.api.showV2Tool(call(() => new Promise(resolve => { releaseAgain = resolve; }), { tool: { id: 'call_late', name: 'late' } }));
  await settle();
  f.el('inspector-clear').onclick();
  releaseAgain(V2({ output: 'ghost' }));
  await settle();
  assert.equal(f.el('inspector-title').textContent, 'No tool call selected · click a tool in the conversation');
  assert.equal(f.el('inspector-output').textContent, '');
  assert.equal(f.el('tool-inspector').classList.contains('held'), false);
});

test('✕ Clear / unhold empties the held pane at once with no network, resets generation-guarded reads and keeps page defaults', async () => {
  const f = fixture();
  f.api.showV2Tool(call(async () => V2({ input: 'x'.repeat(300 * 1024), output: 'kept output' })));
  await settle();
  f.el('inspector-wrap-input').checked = false; f.el('inspector-wrap-input').onchange();
  f.el('inspector-pretty-output').checked = false; f.el('inspector-pretty-output').onchange();
  f.el('inspector-clear').onclick();
  assert.equal(f.api.held(), null);
  assert.equal(f.el('inspector-title').textContent, 'No tool call selected · click a tool in the conversation');
  assert.equal(f.el('inspector-input').textContent, '');
  assert.equal(f.el('inspector-output').textContent, '');
  assert.equal(f.el('inspector-origin').textContent, '');
  assert.equal(f.el('inspector-time').textContent, '');
  assert.equal(f.el('inspector-note').textContent, '');
  assert.equal(f.el('inspector-note').classList.contains('error'), false);
  assert.equal(f.el('inspector-clear').disabled, true);
  assert.equal(f.el('inspector-outer-divider').hidden, true);
  assert.equal(f.el('tool-inspector').classList.contains('held'), false);
  assert.equal(f.el('inspector-diff').hidden, true);
  assert.equal(f.el('inspector-artifact').hidden, true);
  assert.equal(f.el('inspector-artifact-read').hidden, true);
  assert.equal(f.fetches.length, 0);
  // Page-local toggles: a fresh page starts Pretty/Readable ON, while the same page keeps the user's wrap/pretty choice across calls.
  const g = fixture();
  assert.equal(g.el('inspector-pretty-input').checked, true);
  assert.equal(g.el('inspector-readable-input').checked, true);
  assert.equal(g.el('inspector-wrap-input').checked, true);
  f.api.showV2Tool(call(async () => V2({ output: 'after' })));
  await settle();
  assert.equal(f.el('inspector-pretty-output').checked, false, 'the page-local Pretty Output choice survives a new held call');
  assert.equal(f.el('inspector-wrap-input').checked, false, 'and the page-local Word wrap choice does too');
  assert.equal(f.el('inspector-output').textContent, 'after');
});

test('selected text defers a V2 retry repaint; Copy uses the new raw snapshot and selectionchange paints it', async () => {
  const f = fixture();
  let reads = 0;
  const fetchDetail = async () => {
    reads++;
    return reads === 1
      ? V2({ input: '{"doc":"old\\nline"}', output: 'old output', output_bytes: 10, input_bytes: 18 })
      : V2({ input: '{"doc":"new\\nline"}', output: 'new output', output_bytes: 10, input_bytes: 18 });
  };
  f.api.showV2Tool(call(fetchDetail));
  await settle();
  const output = f.el('inspector-output'), before = output.textContent;
  output.scrollTop = 66;
  f.range({ isCollapsed: false, anchorNode: { owner: 'inspector-output' }, focusNode: { owner: 'inspector-output' } });
  f.el('inspector-retry').onclick();
  await settle();
  assert.equal(reads, 2, 'Retry re-reads the same held call once');
  assert.equal(output.scrollTop, 66);
  assert.equal(output.textContent, before, 'an active selection defers the repaint');
  await f.el('inspector-copy-output').onclick(); assert.equal(f.copies.at(-1), 'new output', 'Copy uses the new raw snapshot even while repaint is deferred');
  f.range(null); f.listeners.get('selectionchange')();
  assert.ok(output.textContent.includes('new output'));
  assert.equal(output.scrollTop, 66);
});

test('unsettled V2 display: elapsed time since the call ticks in place, never claims liveness, and a completed status keeps only its stored stamp', async () => {
  const f = fixture(), start = Date.UTC(2026, 9, 15, 20, 10, 3);
  f.advance(start - 10000 + 5000); // the fake clock is five seconds after the call's stored start
  f.api.showV2Tool(call(async () => V2({ input: '{}', output: '', input_bytes: 2, output_bytes: 0, status: 'running' }), { turn: { ts: start }, tool: { id: 'call_run', name: 'bash', status: 'running' } }));
  await settle();
  assert.equal(f.el('inspector-time').textContent, '· 2026-10-15 16:10:03 ET · 5s since call · no result recorded');
  f.advance(2000); f.tick(); // the once-a-second timer repaints only this line from the held snapshot
  assert.equal(f.el('inspector-time').textContent, '· 2026-10-15 16:10:03 ET · 7s since call · no result recorded');
  assert.equal(f.el('inspector-output').textContent, '', 'the read happened once; the tick never refetches');
  f.api.showV2Tool(call(async () => V2({ input: '{}', output: 'x', input_bytes: 2, output_bytes: 1, status: 'completed' }), { turn: { ts: start } }));
  await settle();
  assert.equal(f.el('inspector-time').textContent, '· 2026-10-15 16:10:03 ET', 'a completed V2 call has no stored end time, so no invented duration');
  f.advance(30000); f.tick();
  assert.equal(f.el('inspector-time').textContent, '· 2026-10-15 16:10:03 ET');
  // An unknown call time keeps the line blank.
  const g = fixture();
  g.api.showV2Tool(call(async () => V2({ status: 'running' }), { turn: null }));
  await settle();
  assert.equal(g.el('inspector-time').textContent, '');
});

test('callTimeText, elapsedText and isRunningStatus: Eastern stamps, bounded durations, no invented values', () => {
  const f = fixture(), t = Date.UTC(2026, 0, 2, 3, 4, 5), say = end => f.reading.callTimeText(t, end);
  assert.equal(say(null), '2026-01-01 22:04:05 ET');
  assert.equal(say(t + 400), '2026-01-01 22:04:05 ET · took 0.4s');
  assert.equal(say(t + 65000), '2026-01-01 22:04:05 ET · took 1m 05s');
  assert.equal(say(t - 1), '2026-01-01 22:04:05 ET');
  assert.equal(f.reading.callTimeText(null, t), '');
  assert.equal(f.reading.elapsedText(t, t + 65000), '1m 05s');
  assert.equal(f.reading.elapsedText(t, t - 1), '');
  assert.equal(f.reading.elapsedText(null, t + 5), '');
  assert.equal(f.reading.isRunningStatus('running'), true);
  assert.equal(f.reading.isRunningStatus('pending'), true);
  assert.equal(f.reading.isRunningStatus('completed'), false);
  assert.equal(f.reading.isRunningStatus('stored'), false);
});

test('V2 tool text is plain text: HTML never renders and the shared pretty/readable/markdown helpers stay conservative', () => {
  const f = fixture();
  const raw = String.raw`{"n":900719925474099312345,"n":-0,"exp":1.234e+300,"s":"\u0041\/\\\"\n","doc":"# Heading\n\tline \"quoted\" 😀\\n literal"}`;
  const view = f.reading.prettyJSON(raw, 8 * 1024 * 1024);
  assert.equal(view.reason, 'JSON');
  for (const token of ['900719925474099312345', '-0', '1.234e+300', String.raw`"\u0041\/\\\"\n"`]) assert.ok(view.text.includes(token), token);
  assert.equal((view.text.match(/"n"/g) || []).length, 2);
  assert.ok(view.pieces.some(piece => piece.document && piece.text === '# Heading\n\tline "quoted" 😀\\n literal'));
  for (const bad of ['', 'plain\ntext', 'prefix {"a":1}', '{"a":', '{"a":1}{"b":2}', '[] true', '1 prose']) {
    assert.equal(f.reading.prettyJSON(bad, 10000).text, bad, bad);
  }
  const legacy = '0'.repeat(1024 * 1024 + 1);
  assert.equal(f.reading.prettyJSON(legacy, 8 * 1024 * 1024).reason, 'format limit');
  // Markdown detection: two signals or several headings/table; code, logs, diffs, JSON, config refuse.
  assert.equal(f.reading.markdownLike('# One\n\nfirst\n\n## Two\n\nsecond'), true);
  assert.equal(f.reading.markdownLike('| a | b |\n|---|:--:|\n| 1 | 2 |\n| 3 | 4 |'), true);
  assert.equal(f.reading.markdownLike('Notes:\n\n- **first** point\n- second point'), true);
  for (const [name, text] of [['plain prose', 'Just a sentence.\nAnd another one, nothing more.'], ['one heading', '# Heading\n\nA paragraph.'],
    ['lists only', '- a\n- b\n- c\n- d'], ['python', 'import os\n\n# Load rows\n\ndef load():\n    return [1, 2]\n\n# Save rows\n\nclass Saver:\n    pass\n- item\n- item'],
    ['JSON', '[{"a": "# x\\n- y"}]'], ['markup', '<div>\n# Heading\n\n## Two\n</div>'], ['diff', 'diff --git a/x b/x\n@@ -1,2 +1,2 @@\n-# Old\n+# New\n\n## Still'],
    ['log', '2026-10-15 10:00:01 INFO start\n2026-10-15 10:00:02 WARN slow\n# Heading\n\n## Two'], ['config', '# Config\n\nname: pane\nitems:\n  - a\n  - b\nversion: 2']]) {
    assert.equal(f.reading.markdownLike(text), false, name);
  }
  const whole = f.reading.readingView({ text: 'x', reason: 'non-JSON' }, '# One\n\nfirst\n\n## Two\n\nsecond');
  assert.equal(whole.markdown, 1);
  assert.equal(f.reading.readingView({ text: 'x', reason: 'non-JSON' }, 'plain output\nline two'), null);
  const noteRead = ['[ap:K65F9I] Pane round 4', 'path: Root', '', '[note: lines 1-3 of 3]', '  1 | ## Task', '  2 | ', '  3 | Three changes.'].join('\n');
  const note = f.reading.numberedNote(noteRead);
  assert.equal(note.body, '## Task\n\nThree changes.');
  assert.equal(f.reading.numberedNote('  1 | a\n  3 | b\n  2 | c'), null);
  const fields = f.text.rawMembers(String.raw` { "\u0061": {"s":"} , : [ \"","b":[[],{}]}, "a":-0, "b": ["\\",null,1e9999] } `);
  assert.equal(fields.get('a'), '-0');
  assert.equal(fields.get('b'), String.raw`["\\",null,1e9999]`);
  const state = { status: 'error', input: false, error: 'oops' };
  const wire = f.text.rawMembers(`{"input":false,"error":"oops"}`);
  const snap = f.text.toolSnapshotText(state, wire);
  assert.equal(snap.output, 'Error:\noops');
  assert.equal(snap.inputBytes, 5);
});

test('Markdown reading blocks render through the shared renderer with per-block Rendered/Source; raw Copy unchanged', async () => {
  const f = fixture(), calls = [];
  f.ctx.opcMessageMarkdown = { render(node, source, markdown) { calls.push([source, markdown]); node.textContent = 'RENDERED'; } };
  const md = ['[name: not editable] [ap:K65F9I] Pane round 4', '', '## Task', '', 'Three changes to the **transcription pane**.', '',
    '- first point', '- second point', '', '| Item | State |', '| --- | --- |', '| prompt | done |'].join('\n');
  f.api.showV2Tool(call(async () => V2({ input: '{}', output: md, input_bytes: 2, output_bytes: md.length })));
  await settle();
  const output = f.el('inspector-output'), block = output.children[0];
  assert.equal(block.className, 'inspector-document inspector-markdown');
  assert.equal(block.attributes['data-view'], 'rendered');
  assert.deepEqual(calls.at(-1), [md, true]);
  const [modes, rendered, sourceNode] = block.children;
  assert.equal(rendered.hidden, false); assert.equal(sourceNode.hidden, true); assert.equal(sourceNode.textContent, md);
  assert.match(f.el('inspector-output-label').textContent, /reading view \(Markdown\)/);
  modes.children[1].onclick();
  assert.equal(block.attributes['data-view'], 'source'); assert.equal(rendered.hidden, true); assert.equal(sourceNode.hidden, false);
  assert.equal(modes.children[1].attributes['aria-pressed'], 'true');
  f.el('inspector-readable-output').checked = false; f.el('inspector-readable-output').onchange();
  assert.equal(output.textContent, md);
  f.el('inspector-readable-output').checked = true; f.el('inspector-readable-output').onchange();
  assert.equal(output.children[0].attributes['data-view'], 'source', 'a repaint within the same held call keeps its Source choice');
  await f.el('inspector-copy-output').onclick(); assert.equal(f.copies.at(-1), md);
  // A new held call starts rendered again; without the renderer the Markdown stays ordinary text.
  f.api.showV2Tool(call(async () => V2({ input: '{}', output: md, input_bytes: 2, output_bytes: md.length }), { tool: { id: 'call_2', name: 'markdown' } }));
  await settle();
  assert.equal(output.children[0].attributes['data-view'], 'rendered');
  delete f.ctx.opcMessageMarkdown;
  f.api.showV2Tool(call(async () => V2({ input: '{}', output: md + ' ', input_bytes: 2, output_bytes: md.length + 1 }), { tool: { id: 'call_3', name: 'markdown' } }));
  await settle();
  assert.equal(output.textContent, md + ' ');
  assert.doesNotMatch(f.el('inspector-output-label').textContent, /Markdown/);
  assert.equal(output.innerHTML, undefined, 'untrusted tool text never becomes HTML');
});

test('global Send and Refine shortcuts are blocked only while inspector/divider is focused', () => {
  const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
  const start = app.indexOf("  document.addEventListener('keydown', (e) => {");
  const end = app.indexOf('\n  });', start) + 6;
  let handler, sends = 0, refines = 0;
  vm.runInNewContext(__u13Reader + '\n' + app.slice(start, end), { document: { addEventListener: (_, f) => { handler = f; } },
    sendWithStructure: () => sends++, refine: () => refines++ });
  const keys = [{ key: 'Enter', ctrlKey: true }, { key: 'Enter', ctrlKey: true, altKey: true, shiftKey: true },
    { key: 'F11', shiftKey: true }, { key: 'F4' }, { key: 'r', altKey: true }];
  for (const scoped of [true, false]) for (const key of keys) {
    let prevented = false; handler({ ...key, target: { closest: () => scoped }, preventDefault: () => { prevented = true; } });
    assert.equal(prevented, true);
  }
  assert.equal(sends, 4); assert.equal(refines, 1);
});

test('prettyJSON preserves exact Created At / Completed At headers above JSON containers, decodes docs/suffix, refuses scalars/prose/malformed headers, and keeps raw Copy identical', async () => {
  const f = fixture();
  const hdr2 = 'Created At: 2026-12-19T18:23:01.250Z\nCompleted At: 2026-12-19T18:23:02.500Z\n';
  const rawObj = hdr2 + String.raw`{"ok":true,"note":"# Title\n\n- **one**\n- two"}`;
  const viewObj = f.reading.prettyJSON(rawObj, 8 * 1024 * 1024);
  assert.equal(viewObj.reason, 'JSON');
  assert.ok(viewObj.text.startsWith(hdr2 + '{\n  "ok": true,\n'));
  assert.equal(viewObj.documents, 1);
  assert.ok(viewObj.pieces.some(p => p.document && p.text === '# Title\n\n- **one**\n- two'));
  const reading = f.reading.readingView(viewObj, rawObj);
  assert.equal(reading.markdown, 1);

  // Created At only (RUNNING step) + JSON array.
  const hdr1 = 'Created At: 2026-12-19T18:23:01-05:00\n';
  const rawArr = hdr1 + '[1,{"a":2}]';
  const viewArr = f.reading.prettyJSON(rawArr, 8 * 1024 * 1024);
  assert.equal(viewArr.reason, 'JSON');
  assert.equal(viewArr.text, hdr1 + '[\n  1,\n  {\n    "a": 2\n  }\n]');

  // Header + JSON + Markdown suffix.
  const suffix = '\n\n## Details\n\n- **alpha**\n- beta';
  const rawSuffix = hdr2 + '{"ok":true}' + suffix;
  const viewSuffix = f.reading.prettyJSON(rawSuffix, 8 * 1024 * 1024);
  assert.equal(viewSuffix.reason, 'JSON + text');
  assert.ok(viewSuffix.text.startsWith(hdr2 + '{\n  "ok": true\n}' + suffix));
  const suffixReading = f.reading.readingView(viewSuffix, rawSuffix);
  assert.equal(suffixReading.markdown, 1);

  // Refusals: prose, bare scalars, broken JSON, concatenated JSON, malformed timestamp, arbitrary prefix.
  for (const bad of [
    hdr2 + 'plain text output',
    hdr2 + '42',
    hdr2 + 'true',
    hdr2 + '"just a string"',
    hdr2 + '{"a":',
    hdr2 + '{"a":1}{"b":2}',
    'Created At: bad\n{"a":1}',
    'Created At: 2026-12-19T18:23:01Z\nCompleted At: nope\n{"a":1}',
    'prefix {"a":1}',
  ]) {
    const res = f.reading.prettyJSON(bad, 8 * 1024 * 1024);
    assert.equal(res.reason, 'non-JSON', bad);
    assert.equal(res.text, bad, bad);
  }

  // End-to-end showV2Tool: updates #inspector-title from server-returned tool.name, pretty-prints Neon output, and Copy stays exact raw.
  f.api.showV2Tool(call(
    async () => V2({
      name: 'mcp_context_context_status',
      input: '{"toolSummary":"Check"}',
      output: rawObj,
      input_bytes: 23,
      output_bytes: Buffer.byteLength(rawObj, 'utf8'),
    }),
    { runtime: 'antigravity', tool: { id: 'agy-step-13', name: 'unknown tool', status: 'ok' } },
  ));
  assert.equal(f.el('inspector-title').textContent, 'unknown tool');
  await settle();
  assert.equal(f.el('inspector-title').textContent, 'mcp_context_context_status');
  assert.ok(f.el('inspector-output').textContent.startsWith(hdr2 + '{\n  "ok": true,\n'));
  await f.el('inspector-copy-output').onclick();
  assert.equal(f.copies.at(-1), rawObj, 'raw Copy must remain byte-for-byte unmodified');
});
