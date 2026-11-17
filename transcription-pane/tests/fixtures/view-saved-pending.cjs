// Maintained W1 discriminator: the actual two browser modules talk to the real isolated pane Handler from pytest.
// Only DOM, editor opening and clocks are inert; this is not a fake marks kind, route, schema or store.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const [origin, mode] = process.argv.slice(2);
const vkey = 'view:node:ap:NOTEX1', other = 'view:node:ap:NOTEY1';
const copy = value => JSON.parse(JSON.stringify(value));
const records = [], notices = [];
let release, heldResolve, opened, heldOnce = false;
const gate = new Promise(resolve => { release = resolve; });
const held = new Promise(resolve => { heldResolve = resolve; });
async function transport(url, init = {}) {
  const body = init.body ? JSON.parse(init.body) : null;
  const response = await fetch(origin + url, init), text = await response.text();
  records.push({url, method: init.method || 'GET', body, status: response.status, data: JSON.parse(text)});
  if (!heldOnce && body?.set?.[vkey]?.text) {
    heldOnce = true;
    heldResolve();
    await gate; // The real POST has completed; the client has not received its ACK yet.
  }
  return {ok: response.ok, status: response.status, text: async () => text};
}
const elements = new Map(), local = new Map();
function element() {
  return {hidden: true, dataset: {}, value: '', children: [], style: {},
    addEventListener() {}, setAttribute() {}, focus() {}, setSelectionRange() {}, before() {},
    append(...nodes) { this.children.push(...nodes); }, replaceChildren(...nodes) { this.children = nodes; },
    querySelector() { return null; }, querySelectorAll() { return []; }};
}
const doc = {visibilityState: 'visible', body: element(),
  getElementById(id) { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); },
  createElement: element, addEventListener() {},
  defaultView: {addEventListener() {}, localStorage: {getItem: key => local.get(key) ?? null,
    setItem: (key, value) => local.set(key, value)}}};
const ctx = {console, document: doc, TextEncoder, URLSearchParams, fetch: transport,
  setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {}};
vm.createContext(ctx);
for (const name of ['marks.js', 'view-history.js']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../static', name), 'utf8'), ctx, {filename: name});
}
async function waitFor(test) {
  for (let n = 0; n < 200; n++) {
    if (test()) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  throw new Error('Fixture did not reach the requested client state');
}
(async () => {
  const saved = ctx.opcMarks.kind('view-saved');
  await waitFor(() => saved.available);
  const hist = ctx.opcViewHistory.create({doc, storageKey: 'pending-history', render: async () => {}, saved,
    device: 'phone', note: text => notices.push(text), editor: () => ({open(options) { opened = options; }})});
  const root = {id: 1, root: true, kind: 'node', handle: '[ap:NOTEX1]', how: 'node', from: 'outside'};
  hist.state.entries = [root]; hist.state.cursor = 0;
  const initial = copy(saved.get(vkey)), otherInitial = copy(saved.get(other));
  const initialCards = hist.saved.cards().length;
  const card = () => copy(hist.saved.cards().find(c => c.key === vkey.slice(5)) || null);
  hist.saved.note(vkey.slice(5));
  if (!opened) throw new Error('The actual saved-view note callback was not opened');
  const note = opened.save('client submitted words 🌱');
  await held;
  const pending = copy(saved.get(vkey)), pendingCard = card(), pendingCards = hist.saved.cards().length;
  const otherPending = copy(saved.get(other));
  const publishedWhileHeld = await (await fetch(origin + '/api/marks/view-saved')).json();
  let publishedLatest = publishedWhileHeld;
  if (mode === 'queued-note') {
    // A separate desktop actor changes independent saved context while the same client's note ACK is still held.
    const old = publishedWhileHeld.entries[vkey];
    const response = await fetch(origin + '/api/marks/view-saved', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({schemaVersion: 1, set: {[vkey]: {
        ...old, entries: [...old.entries, {handle: '[ap:DESK21]'}], cursor: 1, device: 'desktop', whole: true}}})});
    if (response.status !== 200) throw new Error('The independent desktop trail save failed');
    publishedLatest = await response.json();
  }
  await saved.refresh();
  const pendingAfterRefresh = copy(saved.get(vkey));
  let intent = null, laterNote = null, capturedUndo, intendedTrail, queuedProjection, queuedAfterRefresh, removedImmediately;
  if (mode === 'save-again' || mode === 'queued-note') {
    hist.state.entries.push({id: 2, handle: '[ap:CLIENT2]', how: 'node', from: 'view'});
    hist.state.cursor = 1;
    intent = hist.saved.save();
    intendedTrail = copy(saved.get(vkey).entries);
    if (mode === 'queued-note') laterNote = opened.save('later queued note 🌿');
    queuedProjection = copy(saved.get(vkey));
    await saved.refresh();
    queuedAfterRefresh = copy(saved.get(vkey));
  } else if (mode === 'undo') {
    intent = hist.saved.unstar(vkey.slice(5));
    capturedUndo = copy(hist.saved.views.undo);
    removedImmediately = !saved.has(vkey);
    await saved.refresh();
    if (saved.has(vkey)) throw new Error('Pending removal reappeared on refresh');
  }
  // Nothing behind the held note reply has overtaken it on the actual HTTP route.
  if (records.filter(r => r.method === 'POST').length !== 1) throw new Error('The write queue was overtaken');
  release();
  // The real saver returns a C8 object, or throws the explicit I/O rejection. A truthy object is not success:
  // ok requires that object's outcome, exact current words, target and the POST that carried those words.
  function observeNote(value, error, submitted) {
    const post = records.find(r => r.method === 'POST' && r.body?.set?.[vkey]?.text === submitted);
    const sent = post?.body?.set?.[vkey] || null;
    const targeted = !!sent && sent.text === submitted && typeof sent.operationId === 'string' && sent.operationId.length > 0
      && typeof sent.base === 'string' && !Object.hasOwn(sent, 'note') && String(post.url).includes('/api/marks/view-saved');
    const outcome = value && typeof value.outcome === 'string' ? value.outcome : null;
    const current = value && typeof value.current === 'string' ? value.current : null;
    const accepted = outcome === 'applied' || outcome === 'merged' || outcome === 'keptBoth';
    return {ok: !error && targeted && accepted && current === submitted && value.snapshotRevision !== undefined && post.status === 200,
      outcome, current, keptVersionId: value?.keptVersionId || null, snapshotRevision: value?.snapshotRevision ?? null,
      target: targeted ? vkey : null, submitted, sent, status: post?.status ?? null,
      error: error ? {message: error.message, name: error.name, received: error.received, status: error.status || 0} : null};
  }
  let noteValue = null, noteError = null;
  try { noteValue = await note; }
  catch (error) {
    if (!error || typeof error.message !== 'string' || error.message === 'The write queue was overtaken') throw error;
    noteError = error;
  }
  const noteObservation = observeNote(noteValue, noteError, 'client submitted words 🌱');
  let intentOk = intent ? await intent : null;
  if (mode === 'undo') intentOk = await hist.saved.undo();
  let laterValue = null, laterError = null;
  if (laterNote) {
    try { laterValue = await laterNote; }
    catch (error) { laterError = error; }
  }
  const laterObservation = laterNote ? observeNote(laterValue, laterError, 'later queued note 🌿') : null;
  await saved.refresh();
  const current = await (await fetch(origin + '/api/marks/view-saved')).json();
  for (const node of doc.body.children) if (node.textContent) notices.push(node.textContent);
  console.log('SAVED_PENDING_RESULT ' + JSON.stringify({mode, initial, otherInitial, initialCards, pending, pendingCard,
    pendingCards, otherPending, publishedWhileHeld, publishedLatest, pendingAfterRefresh, removedImmediately,
    capturedUndo, intendedTrail, queuedProjection, queuedAfterRefresh, busy: [...hist.saved.views.busy],
    noteOk: noteObservation.ok, noteResult: noteObservation, intentOk, laterNoteOk: laterObservation ? laterObservation.ok : null,
    laterNoteResult: laterObservation, current, settledProjection: saved.get(vkey), settledCard: card(),
    error: saved.error(), notices, records}));
})().catch(error => { release(); console.error(error.stack || String(error)); process.exitCode = 1; });
