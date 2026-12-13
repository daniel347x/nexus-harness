'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const { create, KEY } = require('../static/composer.js');
const tick = () => new Promise(resolve => setImmediate(resolve));
function deferred() { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; }

function environment() {
  const data = new Map(), writes = [], reads = [], windows = [];
  function tab() {
    const listeners = new Map(), win = {
      addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
      removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
      emit(type, e) { for (const fn of listeners.get(type) || []) fn(e); },
    };
    windows.push(win);
    const storage = {
      getItem(key) { reads.push(key); return data.get(key) || null; },
      setItem(key, value) {
        if (storage.fail) throw new Error('quota');
        data.set(key, value); writes.push({ key, value });
        for (const other of windows) if (other !== win) other.emit('storage', { key, newValue: value });
      },
    };
    return { win, storage };
  }
  return { tab, data, writes, reads };
}
function shell(options = {}, env = environment()) {
  const { win, storage } = env.tab(), notes = [], requests = [];
  let ids = 0;
  const composer = create({ core, window: win, storage, uuid: () => (options.idPrefix || 'tab') + '-' + ++ids,
    selected: 'Manager A', notice: (text, error) => notes.push({ text, error }), ...options });
  return { c: composer, env, win, storage, notes, requests };
}
function fill(c, text = 'words') { const id = c.state().shown.main; c.type(id, text); return id; }

test('one new key only; opening reads no old keys and reload restores the snapshot', () => {
  const env = environment(); env.data.set('pane_m_v1:drafts', 'old drafts stay untouched');
  const r = shell({}, env); fill(r.c, 'new words');
  const b = shell({ idPrefix: 'second' }, env);
  assert.equal(b.c.state().pills.p1.text, 'new words');
  assert.deepEqual([...new Set(env.reads)], [KEY]);
  assert.deepEqual([...new Set(env.writes.map(w => w.key))], [KEY]);
  assert.equal(env.data.get('pane_m_v1:drafts'), 'old drafts stay untouched');
});

test('the snapshot with the saved send id precedes the first adapter call', async () => {
  const r = shell(), id = fill(r.c), hold = deferred(); let sends = 0;
  r.c.register('main', { send(context) {
    sends++;
    const saved = JSON.parse(r.env.data.get(KEY)).snapshot.pills.find(p => p.id === id);
    assert.equal(saved.phase, 'sending'); assert.equal(saved.sendId, context.sendId);
    assert.equal(saved.text, context.text);
    return hold.promise;
  } });
  r.c.send(id); await tick(); assert.equal(sends, 1);
  assert.equal(r.c.state().pills[id].text, 'words');
  hold.resolve({ acknowledged: true }); await r.c.settled();
  assert.equal(r.c.state().pills[id], undefined);
});

test('a resolved fetch is not an acknowledgement; uncertainty keeps words and id for retry', async () => {
  const r = shell(), id = fill(r.c), sent = [];
  r.c.register('main', { send: async context => { sent.push(context); return { received: true }; } });
  r.c.send(id); await r.c.settled();
  assert.equal(r.c.state().pills[id].phase, 'failed');
  assert.equal(r.c.state().pills[id].text, 'words');
  const sendId = r.c.state().pills[id].sendId;
  r.c.select('Manager B');
  r.c.register('main', { send: async context => { sent.push(context); return { acknowledged: true, already: true }; } });
  r.c.send(id); await r.c.settled();
  assert.equal(sent[1].sendId, sendId); assert.equal(sent[1].to, 'Manager A');
  assert.equal(r.c.state().pills[id], undefined);
});

test('capture is called once at the tap, before a Refine wait or a selection change', async () => {
  const hold = deferred(), captures = [], sent = [], r = shell();
  let selected = { executionId: 'A', title: 'Manager A' };
  r.c.register('main', {
    capture() { captures.push(selected); return selected; },
    refine: () => hold.promise,
    send: async context => { sent.push(context); return { acknowledged: true }; },
  });
  const id = fill(r.c);
  r.c.send(id, { refineFirst: true });
  selected = { executionId: 'B', title: 'Manager B' }; r.c.select(selected);
  await tick(); assert.equal(captures.length, 1); assert.equal(sent.length, 0);
  hold.resolve('Clean words.'); await r.c.settled();
  assert.deepEqual(sent[0].to, { executionId: 'A', title: 'Manager A' });
  assert.equal(sent[0].text, 'Clean words.');
});

test('Send waits automatically behind another pill and never re-resolves its target', async () => {
  const hold = deferred(), seen = [], r = shell();
  let target = 'Manager A', captures = 0;
  r.c.register('main', { capture: () => { captures++; return target; },
    send: async context => { seen.push(context); return seen.length === 1 ? hold.promise : { acknowledged: true }; } });
  const first = fill(r.c, 'first'); r.c.send(first);
  const second = fill(r.c, 'second'); target = 'Manager B'; r.c.send(second); target = 'Manager C';
  await tick(); assert.equal(seen.length, 1); assert.equal(r.c.state().pills[second].phase, 'waiting');
  hold.resolve({ acknowledged: true }); await r.c.settled();
  assert.equal(seen.length, 2); assert.equal(seen[1].to, 'Manager B'); assert.equal(captures, 2);
});

test('one delete confirmation; Restore, Send, switching and Cancel send ask nothing', async () => {
  let questions = 0;
  const r = shell({ confirm: () => { questions++; return true; } });
  const id = fill(r.c); r.c.delete(id); assert.equal(questions, 1);
  r.c.restore(); assert.equal(r.c.state().shown.main, id);
  const hold = deferred();
  r.c.register('main', { refine: () => hold.promise, send: async () => ({ acknowledged: true }) });
  r.c.send(id, { refineFirst: true }); r.c.cancelSend(id); r.c.tapPill(id);
  hold.resolve('Words.'); await r.c.settled();
  assert.equal(questions, 1); assert.equal(r.c.state().pills[id].text, 'Words.');
});

test('state exposed to every subscriber is immutable, not another writable word store', () => {
  const r = shell(); let observed;
  const off = r.c.subscribe(s => { observed = s; });
  const id = fill(r.c);
  assert.equal(observed, r.c.state()); assert.ok(Object.isFrozen(observed.pills[id]));
  assert.throws(() => { observed.pills[id].text = 'bypass'; }, TypeError);
  assert.equal(r.c.state().pills[id].text, 'words'); off();
});

test('the second tab owns the snapshot; take-back reads its words without a merge', () => {
  const env = environment(), a = shell({ idPrefix: 'a' }, env);
  fill(a.c, 'first tab');
  const b = shell({ idPrefix: 'b' }, env); fill(b.c, 'second tab');
  assert.equal(a.c.state().owner, false);
  assert.match(a.c.type('p1', 'stale first tab').refused, /another tab/);
  a.c.takeBack();
  assert.equal(a.c.state().owner, true); assert.equal(a.c.state().pills.p1.text, 'second tab');
  assert.equal(b.c.state().owner, false); a.c.type('p1', 'back here');
  assert.equal(JSON.parse(env.data.get(KEY)).snapshot.pills.find(p => p.id === 'p1').text, 'back here');
});

test('a late callback from the old owner neither clears words nor writes a snapshot', async () => {
  const env = environment(), hold = deferred(), a = shell({ idPrefix: 'a' }, env);
  a.c.register('main', { send: () => hold.promise }); const id = fill(a.c);
  a.c.send(id); await tick();
  const b = shell({ idPrefix: 'b' }, env), count = env.writes.length;
  assert.equal(b.c.state().pills[id].phase, 'failed');
  hold.resolve({ acknowledged: true }); await a.c.settled();
  assert.equal(env.writes.length, count); assert.equal(b.c.state().pills[id].text, 'words');
});

test('reload of a sending pill is Failed and starts no adapters or recorder by itself', async () => {
  const env = environment(), a = shell({ idPrefix: 'a' }, env), hold = deferred();
  a.c.register('main', { send: () => hold.promise }); const id = fill(a.c);
  a.c.send(id); await tick(); let calls = 0;
  const b = shell({ idPrefix: 'b', adapters: { main: { send: async () => { calls++; return { acknowledged: true }; } } } }, env);
  await b.c.settled(); assert.equal(calls, 0); assert.equal(b.c.state().pills[id].phase, 'failed');
  assert.match(b.c.status(id), /may have arrived/i);
  hold.resolve({ acknowledged: true }); await a.c.settled();
});

test('storage failure is visible but adds no gate on writing or Send', async () => {
  const r = shell(); r.storage.fail = true; let sends = 0;
  r.c.register('main', { send: async () => { sends++; return { acknowledged: true }; } });
  const id = fill(r.c, 'memory words');
  assert.equal(r.c.state().pills[id].text, 'memory words'); assert.match(r.notes.at(-1).text, /could not be saved/);
  assert.equal(r.c.storageError(),'quota');
  r.c.send(id); await r.c.settled(); assert.equal(sends, 1);
  assert.equal(r.c.storageError(),'quota','acknowledgement does not hide an ongoing save failure');
  r.storage.fail=false;fill(r.c,'Writing stays usable after recovery.');
  assert.equal(r.c.storageError(),null);
});

test('the shell stamps the front pill before its synchronous audio cut, then preserves order', async () => {
  const packets = [], cuts = [], r = shell({ recorder: {
    start() {}, stop() {}, pause() {}, resume() {}, hasAudio: () => true,
    cut() { const p = deferred(); packets.push(p); cuts.push(packets.length); return p.promise; },
    transcribe: async packet => ({ text: packet.text, doubted: packet.doubted }),
  } });
  r.c.register('main', { refine: async context => context.job.passage.toUpperCase() });
  r.c.record(); r.c.plus('main');
  assert.equal(cuts.length, 1); assert.equal(r.c.state().chunks[1].pill, 'p1');
  const second = r.c.state().shown.main; r.c.pause(); assert.equal(cuts.length, 2);
  assert.equal(r.c.state().chunks[2].pill, second);
  packets[1].resolve({ text: 'second' }); await tick();
  assert.equal(r.c.state().pills[second].text, 'SECOND', 'different pills have independent work lists');
  packets[0].resolve({ text: 'first' }); await r.c.settled();
  assert.equal(r.c.state().pills.p1.text, 'FIRST');
});

test('Retry uses the retained PCM, not another microphone cut, after three failed engine tries', async () => {
  let cuts = 0, attempts = 0;
  const r = shell({ recorder: { start() {}, stop() {}, pause() {}, hasAudio: () => true,
    cut: () => { cuts++; return { pcm: true }; },
    transcribe: async () => { if (++attempts === 1) throw new Error('three failed tries'); return { text: 'restored' }; } } });
  r.c.register('main', { refine: async context => context.job.passage });
  r.c.record(); r.c.pause(); await r.c.settled();
  assert.equal(r.c.state().chunks[1].status, 'failed');
  r.c.retryChunk(1); await r.c.settled();
  assert.equal(cuts, 1); assert.equal(attempts, 2); assert.equal(r.c.state().pills.p1.text, 'restored');
});

test('server trace contains state and ownership facts, never words, credentials or a Manager title', async () => {
  const r = shell(); const id = fill(r.c, 'private dictated words');
  r.c.select({ title: 'Private Manager title', apiKey: 'not a real credential' });
  r.c.register('main', { refine: async context => context.job.passage });
  r.c.refine(id); await r.c.settled();
  const header = decodeURIComponent(r.c.traceHeader(1)), trace = JSON.parse(header);
  assert.equal(trace.v, 1); assert.ok(trace.rows.length > 0);
  assert.doesNotMatch(header, /private dictated|Private Manager|credential/);
  assert.doesNotMatch(JSON.stringify(r.c.diagnostics()), /private dictated|Private Manager|credential/);
});

test('only a box whose registered adapter declares backgroundStructure structures between chunks', async () => {
  const heard = ['first spoken words for the main box', 'second words', 'words for the reply instruction'];
  let n = 0, audio = true;
  const structures = [];
  const r = shell({ recorder: { start() {}, stop() {}, pause() {}, resume() {}, hasAudio: () => audio,
    cut: () => ({ pcm: true }), transcribe: async () => ({ text: heard[n++] }) } });
  const ports = kind => ({ refine: async context => context.job.passage,
    structure: async context => { structures.push([kind, !!context.job.background]);
      return structures.length > 1 ? [] : [{ op: 'heading', find: 'first spoken words for', replace: '## Main\n\nfirst spoken words for' }]; } });
  r.c.register('main', { ...ports('main'), backgroundStructure: true });
  r.c.register('reply', ports('reply'));
  r.c.record();
  r.c.chunk(); await r.c.settled();
  assert.deepEqual(structures, [['main', true]], 'the main box drained and structured once');
  assert.ok(r.c.state().pills.p1.text.startsWith('## Main\n\nfirst spoken words for the main box'));
  r.c.chunk(); await r.c.settled();
  assert.deepEqual(structures, [['main', true], ['main', true]], 'the next drained chunk earns one more pass');
  assert.equal(r.c.state().pills.p1.text, '## Main\n\nfirst spoken words for the main box\n\nsecond words');
  audio = false; r.c.openBox('reply-1', 'reply', 'Manager A', 'Reply'); audio = true;
  r.c.chunk(); await r.c.settled();
  assert.equal(structures.length, 2, 'a Reply box without the declaration gets no pass');
  const outcomes = r.c.diagnostics().filter(row => row.outcome).map(row => row.outcome.slice(0, 2));
  assert.deepEqual(outcomes.filter(([kind]) => kind !== 'chunk'), [['background-structure', 'changed'], ['background-structure', 'unchanged']]);
});

test('the server trace says what each chunk Refine did to the pill, by counts and states, never words', async () => {
  const heard = ['private first words', 'private second words', 'private third words', 'private fourth words'];
  const answers = [
    async context => '**Private** ' + context.job.passage + '.',          // changed
    async context => context.job.passage,                                   // the same words came back
    async context => { r.c.type(r.c.state().shown.main, r.c.state().pills.p1.text + ' typed'); return 'Private result'; },
    async () => { throw new Error('provider refused'); },
  ];
  let n = 0, refines = 0;
  const r = shell({ recorder: { start() {}, stop() {}, pause() {}, resume() {}, hasAudio: () => true,
    cut: () => ({ pcm: true }), transcribe: async () => ({ text: heard[n++] }) } });
  r.c.register('main', { refine: context => answers[refines++](context) });
  r.c.record();
  for (let i = 0; i < 4; i++) { r.c.chunk(); await r.c.settled(); }
  const outcomes = r.c.diagnostics().filter(row => row.outcome).map(row => row.outcome);
  assert.deepEqual(outcomes, [
    ['chunk', 'changed', heard[0].length, heard[0].length + 13],
    ['chunk', 'unchanged', heard[1].length, heard[1].length],
    ['chunk', 'dropped', heard[2].length, 'Private result'.length],
    ['chunk', 'failed', heard[3].length, null],
  ]);
  const header = decodeURIComponent(r.c.traceHeader(1)), rows = JSON.parse(header).rows;
  assert.deepEqual(rows.filter(row => row[5].outcome).map(row => row[5].outcome[1]), ['changed', 'unchanged', 'dropped', 'failed']);
  assert.doesNotMatch(header + JSON.stringify(r.c.diagnostics()), /private|Private|typed|provider refused/);
});

test('the core diagnostic trace stays bounded without reading or changing retired phone journals', () => {
  const env = environment(), retired = new Map([
    ['pane_m_v1:send:old', '{"apiKey":"sk-private-fixture","original":"Private old words"},'],
    ['pane_m_v1:manager:opencode:send:old', JSON.stringify({original:'Private old words', witness:'old witness'})],
    ['pane_m_v1:manager:opencode:control:old', 'not JSON'],
    ['pane_m_v1:manager:opencode:launch:old', JSON.stringify({opening:'Private old opening'})],
  ]);
  for (const [key, value] of retired) env.data.set(key, value);
  const r = shell({}, env), id = fill(r.c, 'Private new words');
  r.c.select({title:'Private Manager title', apiKey:'sk-private-fixture'});
  for (let n = 0; n < 260; n++) r.c.type(id, 'Private new words ' + n);
  const diagnostics = r.c.diagnostics(), header = r.c.traceHeader(1);
  assert.equal(diagnostics.length, 200);
  assert.ok(header.length <= 15000);
  assert.ok(JSON.parse(decodeURIComponent(header)).rows.length <= 24);
  assert.doesNotMatch(JSON.stringify(diagnostics) + decodeURIComponent(header), /Private|sk-private|old witness/);
  assert.ok(env.reads.every(key => key === KEY), 'no retired journal is parsed, validated or imported');
  assert.ok(env.writes.every(row => row.key === KEY), 'the snapshot is the only composer write');
  for (const [key, value] of retired) assert.equal(env.data.get(key), value);
});

test('Refine Cancel aborts the adapter signal, drops its late answer and stops RA&S', async () => {
  const r = shell(), hold = deferred(), id = fill(r.c, 'rough words');
  let signal, sends = 0;
  r.c.register('main', { refine: context => { signal = context.signal; return hold.promise; },
    send: async () => { sends++; return { acknowledged: true }; } });
  r.c.send(id, { refineFirst: true }); await tick();
  assert.equal(signal.aborted, false);
  r.c.cancelRefine(id);
  assert.equal(signal.aborted, true);
  hold.resolve('a late answer'); await r.c.settled();
  assert.equal(r.c.state().pills[id].text, 'rough words');
  assert.equal(r.c.state().pills[id].phase, 'writing');
  assert.equal(sends, 0);
});

test('Recording reports its hardware opening stage until the actual recorder start completes', async () => {
  const hold = deferred(), r = shell({ recorder: { start: () => hold.promise, stop() {}, hasAudio: () => false } });
  r.c.record();
  assert.equal(r.c.state().recorder.mode, 'recording');
  assert.equal(r.c.state().recorder.starting, true);
  hold.resolve(); await r.c.settled();
  assert.equal(r.c.state().recorder.mode, 'recording');
  assert.equal(r.c.state().recorder.starting, false);
});

test('a stale stored owner after reload cannot gate typing or Send while snapshot writes still fail', async () => {
  const env = environment(), a = shell({ idPrefix: 'before-reload' }, env);
  fill(a.c, 'durable old words');
  const stale = env.data.get(KEY), tab = env.tab(), sent = [];
  tab.storage.fail = true;
  const b = create({ core, window: tab.win, storage: tab.storage, uuid: () => 'reloaded-id',
    adapters: { main: { send: async context => { sent.push(context); return { acknowledged: true }; } } } });
  assert.equal(b.state().owner, true);
  const id = b.state().shown.main;
  assert.equal(b.type(id, 'words typed while storage is still down').refused, null);
  assert.equal(b.send(id).refused, null);
  await b.settled();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].text, 'words typed while storage is still down');
  assert.equal(b.state().pills[id], undefined);
  assert.equal(env.data.get(KEY), stale, 'the accepted stale snapshot remains unchanged');
});

test('a claim first noticed at callback dispatch invalidates that callback before it can clear memory', async () => {
  const hold = deferred(), r = shell();
  const id = fill(r.c, 'words belonging to the old tab');
  r.c.register('main', { send: () => hold.promise });
  r.c.send(id); await tick();
  const saved = JSON.parse(r.env.data.get(KEY)); saved.owner = 'a newly opened tab';
  const raw = JSON.stringify(saved); r.env.data.set(KEY, raw);
  hold.resolve({ acknowledged: true }); await r.c.settled();
  assert.equal(r.c.state().owner, false);
  assert.equal(r.c.state().pills[id].text, 'words belonging to the old tab');
  assert.equal(r.env.data.get(KEY), raw);
});
