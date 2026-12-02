'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {fixture, deferred, settle, plain, key, rows, A} = require('./u27-p3-boundary.test.cjs');

async function listeningFixture(options = {}) {
  const f = await fixture({known: ['first', 'next', 'last'], ...options});
  const opened = [], shown = [], specs = [], textReads = [];
  const facts = {backend: 'claude', conversation: 'native-A', title: 'Conversation A',
    contextQuery: {backend: 'claude', targetRef: 'ticket-A', before: 'native-before-A'}};
  let closeCount = 0;
  Object.assign(f.host, {
    specOf(target, text) {
      const base = {backend: facts.backend, conversation: facts.conversation, message: target.uuid,
        part: target.part || 'text', text, time: target.time, title: facts.title, speaker: target.kind,
        contextQuery: facts.contextQuery && {...facts.contextQuery}, settings: () => ({thinking: 'medium'})};
      specs.push({target: {...target}, text, base}); return base;
    },
    wholeText(target, press) {
      const call = {target: {...target}, press, gate: deferred()}; textReads.push(call); return call.gate.promise;
    },
    open(spec) { opened.push(spec); return true; },
    show(target) { shown.push(target); return Promise.resolve(true); },
    closePopup() { closeCount++; }, rememberOpened() {},
  });
  const target = (name = 'first') => {
    const event = f.model.snapshot().rowsById.get(name).event;
    return {uuid: event.uuid, seq: event.seq, time: event.time, kind: event.kind, star: event.star};
  };
  return {...f, facts, opened, shown, specs, textReads, target, closeCount: () => closeCount,
    public(name) { assert.equal(typeof f.owner[name], 'function', 'interface absent: coordinator ' + name + ' (P7)'); return f.owner[name]; }};
}
const check = (name, options, body) => test(name, {timeout: 10000}, async () => {
  const f = await listeningFixture(options); try { await body(f); } finally { await f.close(); }
});
const posts = f => f.reader.requests.filter(request => request.method === 'POST' && request.path === '/api/marks/round-reads');

check('U27 P7 the spec captures native identity and one normalized rounds playlist', {}, async f => {
  f.public('readAloudSpec');
  const target = f.target(), spec = f.owner.readAloudSpec(target, 'Exact source words.');
  assert.deepEqual(plain(spec.native), {key: {backend: 'claude', conversation: 'native-A', message: 'first', part: 'text'},
    itemKey: key('first'), readKey: key('first'), contextQuery: f.facts.contextQuery, time: target.time});
  assert.equal(spec.time, target.time); assert.equal(spec.text, 'Exact source words.');
  assert.equal(Object.hasOwn(spec, 'next'), false); assert.equal(spec.playlist.kind, 'rounds');
  for (const method of ['state', 'prepare', 'go', 'leadIn']) assert.equal(typeof spec.playlist[method], 'function');
  assert.deepEqual(plain(spec.playlist.state()), {position: null, count: null, previous: false, next: true, more: 2,
    upcoming: {backend: 'claude', conversation: 'native-A', message: 'next', part: 'text'},
    labels: {previous: null, next: 'Next unread · 2 more', markNext: '✓ Read & next'}});
  f.facts.contextQuery = {backend: 'claude', targetRef: 'fallback-ticket'};
  const fallback = f.owner.readAloudSpec(target, 'Words.');
  assert.equal(fallback.native.contextQuery.before, 'first');
  f.facts.contextQuery = null;
  assert.equal(f.owner.readAloudSpec(target, 'Words.').native.contextQuery, null);
  const thinking = f.owner.readAloudSpec({...target, part: 'thinking:0'}, 'Thought words.');
  assert.equal(thinking.native.key.part, 'thinking:0'); assert.ok(!thinking.playlist);
});

check('U27 P7 native target facts are captured before whole-text and preparation awaits', {}, async f => {
  f.public('readAloud'); f.public('readAloudSpec');
  const target = f.target(), time = target.time;
  const pending = f.owner.readAloud(target);
  assert.equal(f.specs.length, 1, 'The native base was captured before the text await.');
  assert.equal(f.specs[0].text, ''); assert.equal(f.opened.length, 0);
  f.facts.conversation = 'changed-live-context'; f.facts.title = 'Changed title';
  f.facts.contextQuery = {backend: 'claude', targetRef: 'new-ticket', before: 'wrong-before'};
  target.time = 999; target.uuid = 'mutated-target';
  f.textReads[0].gate.resolve('Captured A words.'); await pending;
  const spec = f.opened[0];
  assert.equal(spec.native.key.message, 'first'); assert.equal(spec.native.key.conversation, 'native-A');
  assert.equal(spec.native.time, time); assert.equal(spec.time, time);
  assert.equal(spec.native.contextQuery.before, 'native-before-A'); assert.equal(spec.title, 'Conversation A');
  assert.equal(spec.text, 'Captured A words.');
  assert.equal(f.specs.length, 1, 'No live spec builder runs after the await.');
});

check('U27 P7 Next unread writes nothing and Read and next writes one captured key', {}, async f => {
  f.public('readAloudSpec');
  const spec = f.owner.readAloudSpec(f.target(), 'Current words.'), list = spec.playlist;
  assert.equal(await list.go({direction: 'previous', mark: true, open: () => assert.fail('No previous round command.')}), null);
  const next = list.go({direction: 'next', mark: false, open: value => { f.opened.push(value); return true; }});
  assert.equal(posts(f).length, 0); f.textReads[0].gate.resolve('Next exact words.'); await next; await settle();
  assert.equal(posts(f).length, 0); assert.equal(f.opened[0].native.key.message, 'next');
  const marked = list.go({direction: 'next', mark: true, open: value => { f.opened.push(value); return true; }});
  f.textReads[1].gate.resolve('Next exact words.'); await marked; await settle();
  assert.equal(posts(f).length, 1);
  assert.deepEqual(plain(posts(f)[0].body.set), {[key('first')]: true});
  assert.equal(posts(f)[0].body.session, A);
});

check('U27 P7 prepare returns the captured next spec without display or mark effects', {}, async f => {
  f.public('readAloudSpec');
  const spec = f.owner.readAloudSpec(f.target(), 'Current words.'), beforeSpecs = f.specs.length;
  const preparing = spec.playlist.prepare();
  assert.equal(f.specs.length, beforeSpecs + 1);
  assert.equal(f.specs.at(-1).base.message, 'next'); assert.equal(f.specs.at(-1).text, '');
  await f.switchToB(); f.textReads[0].gate.resolve('A next words.');
  assert.equal(await preparing, null);
  assert.equal(posts(f).length, 0); assert.equal(f.opened.length, 0); assert.equal(f.shown.length, 0);
});

check('U27 P7 preparation never cancels a display press', {}, async f => {
  f.public('readAloudSpec'); f.public('jump');
  const spec = f.owner.readAloudSpec(f.target(), 'Current words.'), landing = deferred();
  f.host.show = () => landing.promise;
  const jumping = f.owner.jump({id: key('first')});
  const preparing = spec.playlist.prepare();
  f.textReads[0].gate.resolve('Next words.'); const nextSpec = await preparing;
  assert.equal(nextSpec.native.key.message, 'next'); assert.equal(f.opened.length, 0);
  landing.resolve(true); await jumping;
  assert.equal(f.closeCount(), 1, 'Preparation did not allocate a cancelling press.');
});

check('U27 P7 a newer press or conversation suppresses late listening publication', {}, async f => {
  f.public('readAloud'); f.public('playUnread'); f.public('readAloudSpec');
  const older = f.owner.readAloud(f.target());
  f.owner.readAloud({...f.target('last'), text: 'The newer press is synchronous.'});
  assert.equal(f.opened.length, 1); assert.equal(f.opened[0].native.key.message, 'last');
  f.textReads[0].gate.resolve('Old first words.'); await older;
  assert.equal(f.opened.length, 1);
  const spec = f.owner.readAloudSpec(f.target(), 'Current words.');
  const moving = spec.playlist.go({direction: 'next', mark: true,
    open: value => { f.opened.push(value); return true; }});
  await settle(); await f.switchToB();
  f.textReads[1].gate.resolve('Old next words.'); await moving; await settle();
  assert.equal(f.opened.length, 1); assert.equal(f.shown.length, 0);
  assert.deepEqual(plain(posts(f).at(-1).body.set), {[key('first')]: true});
  assert.equal(posts(f).at(-1).body.session, A);
});

check('U27 P7 Play unread selects the first ledger reply and drops a late A result', {}, async f => {
  f.public('playUnread');
  const playing = f.owner.playUnread();
  assert.equal(f.textReads[0].target.uuid, 'first');
  await f.switchToB(); f.textReads[0].gate.resolve('Old first words.'); await playing;
  assert.equal(f.opened.length, 0); assert.equal(f.shown.length, 0); assert.equal(posts(f).length, 0);
});

check('U27 P7 Play unread with no unread reply opens and writes nothing',
  {explicit: {first: true, next: true, last: true}}, async f => {
    f.public('playUnread');
    assert.equal(await f.owner.playUnread(), false);
    assert.equal(f.textReads.length, 0); assert.equal(f.opened.length, 0); assert.equal(posts(f).length, 0);
  });

check('U27 P7 marks and new rounds refresh more and the full upcoming key', {}, async f => {
  f.public('readAloudSpec');
  const spec = f.owner.readAloudSpec(f.target(), 'Current words.');
  assert.equal(spec.playlist.state().more, 2);
  await f.actualReads.set(key('next'), true); f.pump();
  assert.equal(spec.playlist.state().more, 1);
  assert.equal(spec.playlist.state().upcoming.message, 'last');
  const extra = rows(['new-completed'], {start: f.resident.at(-1).seq + 1, times: {'new-completed': 900}});
  f.model.replace([...f.resident, ...extra]); f.pump();
  assert.equal(spec.playlist.state().more, 2);
  assert.deepEqual(plain(spec.playlist.state().upcoming),
    {backend: 'claude', conversation: 'native-A', message: 'last', part: 'text'});
  await f.actualReads.set(key('last'), true); f.pump();
  assert.equal(spec.playlist.state().upcoming.message, 'new-completed');
});

check('U27 P7 the legacy next delegate maps markCurrent to mark once', {}, async f => {
  f.public('readAloudNext');
  const next = f.owner.readAloudNext(f.target());
  const moving = next.go({markCurrent: true, open: value => { f.opened.push(value); return true; }});
  f.textReads[0].gate.resolve('Next source.'); await moving; await settle();
  assert.equal(posts(f).length, 1);
  assert.deepEqual(plain(posts(f)[0].body.set), {[key('first')]: true});
  const skipped = next.go({markCurrent: false, open: () => true});
  f.textReads[1].gate.resolve('Next source.'); await skipped; await settle();
  assert.equal(posts(f).length, 1);
});

check('U27 P7 lead-in facts retain native time transition and unread coverage', {}, async f => {
  f.public('readAloudSpec');
  const first = f.owner.readAloudSpec(f.target(), 'Current words.');
  const start = first.playlist.leadIn(first);
  assert.equal(start.transition, 'start'); assert.equal(start.time, f.target().time); assert.equal(start.below, 2);
  const next = f.owner.readAloudSpec(f.target('next'), 'Next words.');
  const forward = first.playlist.leadIn(next);
  assert.equal(forward.transition, 'next'); assert.equal(forward.time, f.target('next').time); assert.equal(forward.below, 1);
  const wrapped = next.playlist.leadIn(first);
  assert.equal(wrapped.transition, 'wrapped'); assert.equal(wrapped.below, 2);
  for (const field of ['conversation', 'document', 'modifiedAt', 'section']) assert.equal(forward[field], null);
});
