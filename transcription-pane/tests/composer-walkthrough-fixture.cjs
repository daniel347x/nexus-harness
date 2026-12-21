/* The twelve prototype walkthroughs (design [ap:TPY8UI] section 8) as maintained data, plus the inert
 * outside world that answers them, replayed against the production composer core.
 *
 * This is test data and a test stand-in, not production runtime and not an adapter proof:
 *  - the inbox below stands in for delivery, so the silent-delivery and reload examples can be walked;
 *  - the words a provider would return are fixed, tidy text chosen here (the block writer's answer too);
 *  - the two rules that must stay the production ones are applied by the core itself: Refine's passage
 *    (opcRefineCore.passage) and the structure edits (opcStructure.plan/apply). This file only picks
 *    which plausible edits a pass would answer with, and never copies either engine's algorithm.
 * No DOM, network, clock or storage is involved.
 *
 * The four scripts are loaded into ONE VM context, the way refine-core.test.cjs loads its core:
 * refine-defaults.js declares the prompt constants that refine-core.js and structure-pass.js read.
 */
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', 'static');
const SOURCES = ['refine-defaults.js', 'refine-core.js', 'structure-pass.js', 'composer-core.js'];

function load() {
  const ctx = vm.createContext({});
  for (const name of SOURCES) {
    const file = path.join(STATIC, name);
    vm.runInContext(fs.readFileSync(file, 'utf8'), ctx, { filename: file });
  }
  const missing = ['ComposerCore', 'opcRefineCore', 'opcStructure'].filter(name => !ctx[name]);
  if (missing.length) throw new Error('The composer walkthroughs need the production core and its engines; missing: ' + missing.join(', '));
  return ctx;
}
const ctx = load();
const ComposerCore = ctx.ComposerCore;
const opcRefineCore = ctx.opcRefineCore;
const opcStructure = ctx.opcStructure;

const clone = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
const plain = clone;
const tidy = text => {
  const t = String(text).trim();
  if (!t) return t;
  return t.charAt(0).toUpperCase() + t.slice(1) + (/[.!?:]$/.test(t) ? '' : '.');
};
const tidyAll = text => String(text).split(/\n\n/).map(part => /^(###|---|>)/.test(part) ? part : tidy(part)).join('\n\n');

const SELECTED = 'Manager-Session-356';
const REPLY_TO = 'Manager-Session-356 (as a reply to its 10:41 message)';
const NOTE_TO = 'the note on the 10:41 message';

const MAIN_REPLY = { type: 'openBox', box: 'reply:t1', kind: 'reply', title: 'Reply', to: REPLY_TO };
const NOTE = { type: 'openBox', box: 'note:t1', kind: 'note', title: 'Note on the 10:41 message', to: NOTE_TO };

// The block writer's inert answer: what Reply's writer hands back for this walkthrough's instruction.
const WRITER_BLOCKS = Object.freeze([
  '### The cache\n> Summary: the cache missed because the prompt prefix changed.\n\nWhy did it miss?',
  '### The fix\n> Summary: the prefix is now pinned.\n\nThanks for the fix.',
]);

// A plausible structure pass: one heading over the first few words of the first paragraph long enough
// to anchor. The real engine still decides whether it applies: a short anchor, a repeated anchor, or
// an edit that changes Dan's words is skipped by opcStructure.plan, exactly as in production.
function structureOps(text) {
  const source = String(text || '');
  for (const paragraph of source.split(/\n{2,}/)) {
    const line = paragraph.split('\n').find(l => l.trim() && !/^\s{0,3}#{1,6}\s/.test(l));
    if (!line) continue;
    const words = line.trim().match(/\S+/g) || [];
    if (words.length < opcStructure.MIN_FIND_WORDS) continue;
    const find = words.slice(0, opcStructure.MIN_FIND_WORDS).join(' ');
    const at = source.indexOf(find);
    if (at < 0 || source.indexOf(find, at + 1) >= 0) continue;   // the engine wants exactly one anchor
    return [{ op: 'heading', find, replace: '### ' + find.charAt(0).toUpperCase() + find.slice(1) + '\n\n' + find }];
  }
  return [];
}

function page() {
  // The production default is selected: null; a walkthrough starts with the Manager Dan's page shows.
  return { state: ComposerCore.initial({ selected: SELECTED }), inbox: [], steps: [], log: [], sends: 0 };
}

function deepFreeze(value) {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    Object.freeze(value);
    for (const inner of Object.values(value)) deepFreeze(inner);
  }
  return value;
}

// One reduce against the page. The state going in is frozen, so a core that changed its input in place
// would throw here; a refusal must hand the same object back.
function apply(p, event, label) {
  if (p.state) deepFreeze(p.state);
  const before = p.state;
  const out = ComposerCore.reduce(before, event, {
    sendId: () => 'saved-id-' + (++p.sends),
    backgroundStructure: box => box.kind === 'reply',
    autoPlan: box => box.kind === 'reply',
  });
  if (out.refused && out.state !== before) throw new Error('A refusal changed the state: ' + out.refused);
  const entry = {
    label,
    event: clone(event),
    refused: out.refused || null,
    ask: out.ask || null,
    notes: plain(out.notes),
    effects: plain(out.effects),
    keptInput: out.state === before,
  };
  if (!out.refused) p.state = out.state;
  p.log.push(entry);
  return entry;
}

// The inert inbox: one line per distinct send id, so a repeat is visible as nothing new.
function deliver(p, pill) {
  const already = p.inbox.some(m => m.sendId === pill.sendId);
  if (!already) p.inbox.push({ to: clone(pill.to), sendId: pill.sendId, text: pill.text });
  return already;
}

// The event the outside world sends back for one of its acts, or a note that it has nothing to answer.
function answer(p, act) {
  if (act.do === 'transcribe' || act.do === 'failChunk') {
    const chunk = p.state.chunks[act.chunk];
    if (!chunk || chunk.status !== 'transcribing') return { none: 'Chunk ' + act.chunk + ' is not being transcribed.' };
    if (act.do === 'failChunk') return { type: 'heardFailed', chunk: chunk.n };
    return { type: 'heard', chunk: chunk.n, text: chunk.audio };
  }
  const pill = p.state.pills[act.pill], job = pill && pill.work[0];
  if (!job || !['cleaning', 'running', 'sending'].includes(job.stage)) return { none: 'Nothing is running on that pill.' };
  if (act.do === 'fail') return { type: 'jobFailed', pill: pill.id, jobId: job.id, reason: job.kind === 'send' ? 'the Manager refused it' : 'it failed' };
  if (act.do === 'silent' && job.kind === 'send') {
    deliver(p, pill);
    return { none: 'The Manager received it (id ' + pill.sendId + '), and the page never heard back.' };
  }
  if (job.kind === 'chunk') return { type: 'jobDone', pill: pill.id, jobId: job.id, result: tidy(job.passage) };
  if (job.kind === 'refine') return { type: 'jobDone', pill: pill.id, jobId: job.id, result: tidyAll(job.passage) };
  if (job.kind === 'structure') return { type: 'jobDone', pill: pill.id, jobId: job.id, result: structureOps(pill.text) };
  if (job.kind === 'plan') {
    const snap = job.base ?? pill.text;
    const n = Math.max(1, snap.split('\n').length);
    return {
      type: 'jobDone', pill: pill.id, jobId: job.id,
      result: {
        ok: true,
        plan: {
          snapshotText: snap,
          blocks: [{ id: 'b1', kind: 'related', heading: 'The cache', summary: 'the cache missed because the prompt prefix changed.', danText: snap, ranges: [[1, n]] }],
        },
        selectedById: { b1: true },
        activeBlockId: 'b1',
      },
    };
  }
  if (job.kind === 'write') return { type: 'jobDone', pill: pill.id, jobId: job.id, result: WRITER_BLOCKS.slice() };
  if (job.kind === 'send') {
    const already = deliver(p, pill);
    return { type: 'jobDone', pill: pill.id, jobId: job.id, result: { already } };
  }
  return { none: 'Nothing to answer.' };
}

// Run every piece of background work to its end: transcriptions oldest first, then running jobs.
function runAll(p) {
  const done = [];
  for (let guard = 0; guard < 160; guard++) {
    const chunk = Object.values(p.state.chunks).filter(c => c.status === 'transcribing').sort((a, b) => a.n - b.n)[0];
    let act = chunk ? { do: 'transcribe', chunk: chunk.n } : null;
    if (!act) {
      const pill = Object.values(p.state.pills).find(x => x.work[0] && ['cleaning', 'running', 'sending'].includes(x.work[0].stage));
      if (!pill) break;
      act = { do: 'finish', pill: pill.id };
    }
    const event = answer(p, act);
    if (!event || event.none) break;
    done.push(apply(p, event, 'world · ' + act.do + (act.chunk ? ' chunk ' + act.chunk : ' ' + act.pill)));
  }
  return done;
}

// A typing step says what the pill already holds, then the new words, as the page's textarea would.
function stepEvent(p, step) {
  if (step.typed) {
    const pill = p.state.pills[step.typed.pill];
    const before = pill ? pill.text.replace(/\s+$/, '') : '';
    return { type: 'type', pill: step.typed.pill, text: before ? before + ' ' + step.typed.words : step.typed.words };
  }
  return step.ev || null;
}

function worldStep(p, step) {
  const act = step.world;
  if (act.do === 'all') {
    const events = runAll(p);
    return { label: step.label, world: act, events, refused: null, ask: null,
      notes: events.flatMap(x => x.notes), effects: events.flatMap(x => x.effects) };
  }
  const event = answer(p, act);
  if (!event || event.none) {
    return { label: step.label, world: act, events: [], refused: null, ask: null,
      notes: [event ? event.none : 'Nothing answered.'], effects: [] };
  }
  const entry = apply(p, event, step.label);
  return { ...entry, world: act, events: [entry] };
}

function runStep(p, step) {
  if (step.world) { const entry = worldStep(p, step); p.steps.push(entry); return entry; }
  const event = stepEvent(p, step);
  if (!event) {
    const entry = { label: step.label, event: null, refused: null, ask: null, notes: [], effects: [], nothing: true };
    p.steps.push(entry);
    return entry;
  }
  const entry = apply(p, event, step.label);
  p.steps.push(entry);
  return entry;
}

// One fresh page per walkthrough, exactly as the prototype's tab starts. `after` sees every step land.
// `states` keeps a plain copy of the state after each step, so a test can look at the middle of a
// walkthrough without holding the live page: the core's arrays belong to the module context, and a
// host-side deep comparison wants host arrays.
function play(id, after) {
  const walkthrough = WALKTHROUGHS.find(x => x.id === id);
  if (!walkthrough) throw new Error('No walkthrough ' + id);
  const p = page();
  p.states = [];
  walkthrough.steps.forEach((step, index) => {
    const entry = runStep(p, step);
    p.states.push({ label: step.label, index, state: plain(p.state), entry });
    if (after) after(p, step, entry, index);
  });
  return p;
}
// The checkpoints for a label, in the order they were reached (a label may repeat, as ✕ does).
const at = (p, label) => p.states.filter(x => x.label === label).map(x => x.state);

const refusals = p => p.log.filter(entry => entry.refused).map(entry => ({ label: entry.label, refused: entry.refused }));
const transcribes = p => p.log.flatMap(entry => (entry.effects || []).filter(x => x.do === 'transcribe').map(x => ({ chunk: x.chunk, pill: x.pill })));
const sends = p => p.log.flatMap(entry => (entry.effects || []).filter(x => x.do === 'run' && x.job === 'send'));

// The twelve sequences, preserved from prototype-world.js: the same steps in the same order, each step's
// label kept word for word (they are the prototype's own story), so a failure still reads as the walkthrough.
const WALKTHROUGHS = [
  { id: 'plus', title: '1 · Paused, ＋, ▶ (07:40 today)',
    story: 'In the yellow pill, Dan records “testing”, pauses, waits, taps ＋ for a new pill, taps ▶ and speaks. This morning those words went to the yellow pill, out of view, because five different places each kept their own idea of where the next words go.',
    watch: 'At step 7 the cut stamps chunk 2 with the blue pill, because the blue pill is the one in front at that moment. There is no other copy of “where words go” that could disagree.',
    steps: [
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “testing”', ev: { type: 'say', words: 'testing' } },
      { label: '⏸ Pause', ev: { type: 'pause' } },
      { label: '＋ New pill', ev: { type: 'plus', box: 'main' } },
      { label: '▶ Resume', ev: { type: 'resume' } },
      { label: 'Say “these words belong in the new pill”', ev: { type: 'say', words: 'these words belong in the new pill' } },
      { label: '⏸ Pause', ev: { type: 'pause' } },
      { label: 'Run all background work', world: { do: 'all' } },
    ] },
  { id: 'where', title: '2 · Nothing entered the box (07:51 today)',
    story: '278 words were transcribed and landed in no pill Dan could see. Here every chunk is stamped, at its cut, with the pill shown in the box in front, and a change of pill cuts first. So every word lands in the pill that was in front while it was said.',
    watch: 'Yellow ends with the first, second and fourth thoughts; blue with the third, each where it was said.',
    steps: [
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “first thought”', ev: { type: 'say', words: 'first thought' } },
      { label: '⏎ Send this chunk', ev: { type: 'chunk' } },
      { label: 'Say “second thought”', ev: { type: 'say', words: 'second thought' } },
      { label: '＋ New pill (cuts first)', ev: { type: 'plus', box: 'main' } },
      { label: 'Say “third thought”', ev: { type: 'say', words: 'third thought' } },
      { label: 'Tap the yellow pill (cuts first)', ev: { type: 'tapPill', pill: 'p1' } },
      { label: 'Say “fourth thought”', ev: { type: 'say', words: 'fourth thought' } },
      { label: '⏸ Pause', ev: { type: 'pause' } },
      { label: 'Run all background work', world: { do: 'all' } },
    ] },
  { id: 'delete', title: '3 · The one-tap ✕',
    story: 'This morning a pill holding words went on one tap of its ✕. Here a pill with words always asks first, and the last deleted pill waits in the bin for Restore.',
    watch: 'Step 2 is refused with a question. “Keep it” changes nothing. After “Yes, delete”, Restore brings the yellow pill back with its words.',
    steps: [
      { label: 'Type “a long message I care about”', typed: { pill: 'p1', words: 'a long message I care about' } },
      { label: '✕ on the yellow pill', ev: { type: 'delete', pill: 'p1' } },
      { label: 'Answer: Keep it' },
      { label: '✕ on the yellow pill', ev: { type: 'delete', pill: 'p1' } },
      { label: 'Answer: Yes, delete', ev: { type: 'delete', pill: 'p1', confirmed: true } },
      { label: 'Restore deleted pill', ev: { type: 'restore' } },
    ] },
  { id: 'stale', title: '4 · The stale “Sends once the last chunk is in” line',
    story: 'The line stayed on screen after the Send had gone: one piece of code painted it and another was supposed to clear it. Here no status line is stored anywhere. Each one is read from the pill’s work list at every paint, so it cannot outlive the work.',
    watch: 'Read the yellow pill’s line after each step: it names the job running now and the ones after it. When the last job ends, the pill and its line are gone together.',
    steps: [
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “please check the build and tell me what broke”', ev: { type: 'say', words: 'please check the build and tell me what broke' } },
      { label: '📤 Finish and send', ev: { type: 'finish', send: true } },
      { label: 'ElevenLabs sends back chunk 1', world: { do: 'transcribe', chunk: 1 } },
      { label: 'Chunk 1’s clean-up finishes', world: { do: 'finish', pill: 'p1' } },
      { label: 'The structure pass finishes', world: { do: 'finish', pill: 'p1' } },
      { label: 'The Manager receives it', world: { do: 'finish', pill: 'p1' } },
    ] },
  { id: 'turns', title: '5 · 📤, then talk on: two turns at once',
    story: 'Dan sends one message with 📤 and starts the next while the first is still being transcribed and structured. Each pill has its own work list; the page sends one at a time.',
    watch: 'After step 12 the blue pill’s line reads “waits: another pill is on its way”. It goes the moment the yellow pill is delivered.',
    steps: [
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “first message”', ev: { type: 'say', words: 'first message' } },
      { label: '📤 Finish and send', ev: { type: 'finish', send: true } },
      { label: '🎙 Record (the next turn)', ev: { type: 'record' } },
      { label: 'Say “second message”', ev: { type: 'say', words: 'second message' } },
      { label: '📤 Finish and send', ev: { type: 'finish', send: true } },
      { label: 'ElevenLabs sends back chunk 1', world: { do: 'transcribe', chunk: 1 } },
      { label: 'ElevenLabs sends back chunk 2', world: { do: 'transcribe', chunk: 2 } },
      { label: 'Yellow’s chunk clean-up finishes', world: { do: 'finish', pill: 'p1' } },
      { label: 'Blue’s chunk clean-up finishes', world: { do: 'finish', pill: 'p2' } },
      { label: 'Yellow’s structure pass finishes', world: { do: 'finish', pill: 'p1' } },
      { label: 'Blue’s structure pass finishes', world: { do: 'finish', pill: 'p2' } },
      { label: 'The Manager receives the yellow pill', world: { do: 'finish', pill: 'p1' } },
      { label: 'The Manager receives the blue pill', world: { do: 'finish', pill: 'p2' } },
    ] },
  { id: 'frozen', title: '6 · Tap a sending pill while recording',
    story: 'While recording, Dan taps a pill that is on its way to the Manager to look at it. Its words are frozen, so new words can’t go there, and they must not go anywhere out of view either.',
    watch: 'At step 7 a fresh green pill opens in the box and takes the new words. Nothing lands in the yellow pill, and nothing lands where Dan can’t see it.',
    steps: [
      { label: 'Type “message one”', typed: { pill: 'p1', words: 'message one' } },
      { label: 'Send the yellow pill', ev: { type: 'send', pill: 'p1' } },
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “a note to self”', ev: { type: 'say', words: 'a note to self' } },
      { label: 'Tap the yellow pill (it is sending)', ev: { type: 'tapPill', pill: 'p1' } },
      { label: 'Say “more words”', ev: { type: 'say', words: 'more words' } },
      { label: '⏎ Send this chunk', ev: { type: 'chunk' } },
      { label: 'Run all background work', world: { do: 'all' } },
    ] },
  { id: 'reply', title: '7 · Reply: dictation feeds one-pass speaking box and planner',
    story: 'Reply is one uncropped speaking-box pill: the one recorder writes chunks into it, idle structure and block-planner passes keep its planned pills current, and Send delivers to the turn’s Manager as one reply.',
    watch: 'The main chat’s yellow pill never gets a word. Later spoken chunks append into the same speaking box and re-plan when idle; Send goes at once when clean.',
    steps: [
      { label: '↩ Open Reply on the 10:41 message', ev: MAIN_REPLY },
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “summarize the caching part and ask why it missed”', ev: { type: 'say', words: 'summarize the caching part and ask why it missed' } },
      { label: '⏸ Pause', ev: { type: 'pause' } },
      { label: 'Run all background work', world: { do: 'all' } },
      { label: '▶ Resume', ev: { type: 'resume' } },
      { label: 'Say “and thank it for the fix”', ev: { type: 'say', words: 'and thank it for the fix' } },
      { label: '⏸ Pause', ev: { type: 'pause' } },
      { label: 'Run all background work', world: { do: 'all' } },
      { label: 'Send the reply', ev: { type: 'send', pill: 'p2' } },
      { label: 'The Manager receives it', world: { do: 'all' } },
    ] },
  { id: 'note', title: '8 · A note while recording',
    story: 'Dan is dictating in the main box and opens the Edit Note window on a message, still talking, then closes it. The one recorder needs no second copy for the note: words go to the box in front.',
    watch: 'Each chunk lands in the box that was in front while it was said. The note keeps its words when it closes. Save closes the window at once, and the save finishes in the background.',
    steps: [
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “main chat words”', ev: { type: 'say', words: 'main chat words' } },
      { label: '📝 Open the note on the 10:41 message', ev: NOTE },
      { label: 'Say “a note for myself about the cache”', ev: { type: 'say', words: 'a note for myself about the cache' } },
      { label: 'Close the note window', ev: { type: 'closeBox', box: 'note:t1' } },
      { label: 'Say “back to the chat”', ev: { type: 'say', words: 'back to the chat' } },
      { label: '⏸ Pause', ev: { type: 'pause' } },
      { label: 'Run all background work', world: { do: 'all' } },
      { label: '📝 Open the note again', ev: NOTE },
      { label: 'Save the note', ev: { type: 'send', pill: 'p2' } },
      { label: 'The note is saved', world: { do: 'all' } },
    ] },
  { id: 'reload', title: '9 · Reload while sending: delivered exactly once',
    story: 'The page reloads while a pill is on its way, and the Manager got the message but the reply was lost. Send again must not deliver it twice. The send id is saved with the pill, and the Claude host answers a repeated id with its stored receipt.',
    watch: 'The Manager’s inbox below holds the message once, after both sends.',
    steps: [
      { label: 'Type “important: ship the fix today”', typed: { pill: 'p1', words: 'important: ship the fix today' } },
      { label: 'Send the yellow pill', ev: { type: 'send', pill: 'p1' } },
      { label: 'The Manager receives it, but the page never hears back', world: { do: 'silent', pill: 'p1' } },
      { label: '⟳ Reload the page', ev: { type: 'reload' } },
      { label: 'Tap the yellow pill', ev: { type: 'tapPill', pill: 'p1' } },
      { label: 'Send the yellow pill again', ev: { type: 'send', pill: 'p1' } },
      { label: 'The Manager answers (it already had that id)', world: { do: 'finish', pill: 'p1' } },
    ] },
  { id: 'illegal', title: '10 · Not allowed: change a pill that waits to send',
    story: 'A pill that waits to send is frozen until it goes. Typing into it or deleting it is refused, with the way out named: ✕ Cancel send.',
    watch: 'Steps 5 and 6 are refused, with the reason. After ✕ Cancel send the pill is Dan’s again, and the chunk still on its way lands in it.',
    steps: [
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “deploy the new build”', ev: { type: 'say', words: 'deploy the new build' } },
      { label: '📤 Finish and send', ev: { type: 'finish', send: true } },
      { label: 'Tap the yellow pill', ev: { type: 'tapPill', pill: 'p1' } },
      { label: 'Try typing into the yellow pill', typed: { pill: 'p1', words: 'and run the tests' } },
      { label: 'Try ✕ on the yellow pill', ev: { type: 'delete', pill: 'p1', confirmed: true } },
      { label: '✕ Cancel send', ev: { type: 'cancelSend', pill: 'p1' } },
      { label: 'ElevenLabs sends back chunk 1', world: { do: 'transcribe', chunk: 1 } },
      { label: 'Type “and run the tests”', typed: { pill: 'p1', words: 'and run the tests' } },
      { label: 'Run all background work', world: { do: 'all' } },
    ] },
  { id: 'tabs', title: '11 · Two tabs',
    story: 'The same phone opens /m in a second tab. Rather than merging two copies of the words, one tab owns them. The other says so, and one tap takes them back.',
    watch: 'Step 3 is refused with the reason; after “Take the pills back” typing works again.',
    steps: [
      { label: 'Type “draft in this tab”', typed: { pill: 'p1', words: 'draft in this tab' } },
      { label: 'Open /m in a second tab', ev: { type: 'otherTab' } },
      { label: 'Try typing here', typed: { pill: 'p1', words: 'more' } },
      { label: 'Take the pills back', ev: { type: 'takeBack' } },
      { label: 'Type “more”', typed: { pill: 'p1', words: 'more' } },
    ] },
  { id: 'retry', title: '12 · A chunk that does not come back',
    story: 'ElevenLabs fails a chunk three times. The chunk is kept and the pill’s later jobs wait behind it, so nothing lands out of order. ↻ sends it again.',
    watch: 'Chunk 2 waits behind chunk 1 while chunk 1 is stuck. After ↻ both land in order.',
    steps: [
      { label: '🎙 Record', ev: { type: 'record' } },
      { label: 'Say “one”', ev: { type: 'say', words: 'one' } },
      { label: '⏎ Send this chunk', ev: { type: 'chunk' } },
      { label: 'Say “two”', ev: { type: 'say', words: 'two' } },
      { label: '⏸ Pause', ev: { type: 'pause' } },
      { label: 'ElevenLabs fails chunk 1 (three tries)', world: { do: 'failChunk', chunk: 1 } },
      { label: 'ElevenLabs sends back chunk 2', world: { do: 'transcribe', chunk: 2 } },
      { label: '↻ Try chunk 1 again', ev: { type: 'retryChunk', chunk: 1 } },
      { label: 'Run all background work', world: { do: 'all' } },
    ] },
];

module.exports = {
  ComposerCore, opcRefineCore, opcStructure,
  SELECTED, REPLY_TO, NOTE_TO, MAIN_REPLY, NOTE, WRITER_BLOCKS, WALKTHROUGHS,
  page, play, runStep, apply, answer, runAll, stepEvent, at,
  tidy, tidyAll, structureOps, clone, plain, deepFreeze, refusals, transcribes, sends,
};
