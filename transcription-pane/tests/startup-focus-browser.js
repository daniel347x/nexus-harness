/* U08 actual startup traces shared by the existing Reply and Edit Note suites. Only IO, storage and timers are inert;
 * app.js is appended byte for byte, including its automatic main() call. Focus is observed in the editing document,
 * not C13's retained sessions-document snapshot. Chrome fixture input is not native Wispr or iPhone evidence. */
// [ap:EI318B]: dispose only an instance opened by a real consumer. A held
// provider or target response is never answered or cancelled by this helper.
// [ap:OGM35V] CV-B6 part 1: bound settled() teardown at 500 ms with one warning
// so a failed check cannot stall the suite; destroy() stays unbounded.
function disposeStartupSleep(ms, value) {
  let timer = null;
  const promise = new Promise(resolve => {
    if (typeof setTimeout === 'function') timer = setTimeout(() => resolve(value), ms);
  });
  return { promise, cancel() { if (timer !== null && typeof clearTimeout === 'function') clearTimeout(timer); } };
}
async function disposeStartupFocus(entry) {
  if (entry.disposed) return;
  entry.disposed = true;
  try {
    if (entry.core) {
      const BOUND = Symbol('settled-bound'), bound = disposeStartupSleep(500, BOUND);
      let outcome;
      try { outcome = await Promise.race([entry.core.settled(), bound.promise]); }
      finally { bound.cancel(); }
      if (outcome === BOUND) typeof console !== 'undefined' && console.warn?.('U08 dispose: settled() bound reached', entry.frame?.title || 'startup frame');
      await entry.core.destroy();
    }
  } finally {
    entry.frame?.remove();
    entry.parent.remove();
  }
}
globalThis.runStartupFocusChecks = async function runStartupFocusChecks(group) {
  const checks = [], frames = [], base = new URL('../static/', location.href), cache = new Map();
  let metadataText = null;
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const until = async (fn, name) => { for (let i = 0; i < 300; i++) { if (fn()) return; await sleep(5); } throw Error(name + ' did not settle'); };
  const record = (name, passed, detail) => checks.push({name: 'U08 ' + name, passed: !!passed, ...(detail ? {detail} : {})});
  const asset = name => { if (!cache.has(name)) cache.set(name, fetch(new URL(name, base)).then(r => { if (!r.ok) throw Error('Missing fixture asset: ' + name); return r.text(); })); return cache.get(name); };
  const libraries = ['vendor/marked.umd.js', 'vendor/purify.min.js', 'message-markdown.js', 'refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'opencode-manager.js', 'drafts.js', 'edit-records.js', 'structure-pass.js', 'block-planner.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js', 'note-editor.js', 'reply.js'];
  const target = {schemaVersion: 1, backend: 'claude', targetRef: 'T'.repeat(32), storeRef: 'S'.repeat(32), sessionRef: 'J'.repeat(32), scopeRef: 'M'.repeat(32),
    leafRef: null, fileEpoch: null, leafUuid: null, contextIdentity: null, status: 'authority', uuid: '11111111-1111-4111-8111-111111111111', source: 'host', scope: 'main',
    title: 'Fixture Manager', executionId: 'cc-11111111-1111-4111-8111-111111111111', generation: 1, role: 'Manager', lifecycle: 'live', capabilities: {nativeInput: true, controls: true}};
  async function boot({saved = true} = {}) {
    const parent = document.createElement('iframe'); parent.title = 'Independent startup document';
    parent.style.cssText = 'width: 1300px; height: 950px; border: 0';
    const lifetime = {parent, frame: null, core: null, disposed: false}; frames.push(lifetime);
    const parentLoaded = new Promise(resolve => parent.onload = resolve);
    parent.srcdoc = '<!doctype html><title>Neutral startup parent</title><style>html,body{margin:0}</style>';
    document.body.append(parent); await parentLoaded;
    const frame = parent.contentDocument.createElement('iframe'); frame.title = 'Actual delayed startup fixture'; frame.style.cssText = 'width: 1300px; height: 950px'; parent.contentDocument.body.append(frame); lifetime.frame = frame;
    const html = (await asset('index.html')).replace(/<script[\s\S]*?<\/script>/g, '').replace('<head>', '<head><base href="' + base.href + '">');
    const loaded = new Promise(resolve => frame.onload = resolve); frame.srcdoc = html; await loaded;
    const w = frame.contentWindow, d = w.document, entries = new Map([['pane_backend_v1', 'claude'], ['pane_draft', 'MAIN WORDS KEPT'],
      ['refine_provider', 'openrouter'], ['refine_openrouter_api_key', 'inert'], ['refine_openrouter_model', 'anthropic/claude-opus-5.5']]);
    if (saved) entries.set('pane_claude_target_v1', JSON.stringify(target));
    Object.defineProperty(w, 'localStorage', {value: {getItem: k => entries.get(k) ?? null, setItem: (k, v) => entries.set(k, String(v)), removeItem: k => entries.delete(k),
      key: i => [...entries.keys()][i] ?? null, get length() { return entries.size; }}, configurable: true});
    Object.defineProperty(w.navigator, 'clipboard', {value: {writeText: async () => {}}, configurable: true});
    const probe = {requests: [], errors: [], intervals: [], held: [], models: []};
    w.addEventListener('error', e => probe.errors.push(e.message)); w.addEventListener('unhandledrejection', e => probe.errors.push(String(e.reason?.stack || e.reason)));
    w.setInterval = (fn, ms) => { probe.intervals.push(ms); return probe.intervals.length; }; w.clearInterval = () => {};
    const child = d.getElementById('claude-sessions-frame');
    Object.defineProperty(child, 'src', {get: () => '', set() {}, configurable: true});
    const json = (body, status = 200) => new Response(JSON.stringify(body), {status});
    w.fetch = async (input, init = {}) => {
      const url = String(input); probe.requests.push({url, method: init.method || 'GET'});
      if (url === '/api/app/metadata') {
        if (metadataText === null) metadataText = fetch(url).then(r => r.text());
        return metadataText.then(text => new Response(text, {status: 200, headers: {'Content-Type': 'application/json'}}));
      }
      if (url.startsWith('/api/v2/sessions/') || url.startsWith('/api/claude/target?')) return new Promise(resolve => probe.held.push({release: (kind = 'valid') => {
        const t = {...target, generation: kind === 'generation' ? 2 : 1};
        if (kind === 'failure') return resolve(json({error: 'Fixture validation failed'}, 503));
        const targetInfo = {...t, status: 'authority', leafRef: null, fileEpoch: null, leafUuid: null, contextIdentity: null};
        resolve(json({schemaVersion: 1, backend: 'claude', ...t, status: 'authority', sessionRef: t.sessionRef, scopeRef: t.scopeRef, targetInfo}));
      }}));
      if (url.startsWith('/api/claude/sessions')) return json({schemaVersion: 1, backend: 'claude', sessions: [], hasMore: false});
      if (url.startsWith('/api/claude/state')) return json({schemaVersion: 1, backend: 'claude', targetRef: target.targetRef, executionId: target.executionId,
        generation: target.generation, uuid: target.uuid, source: 'host', role: 'Manager', capabilities: target.capabilities, lifecycle: 'live',
        liveState: {native_session_state: 'idle', primary_turn_open: false, owner: 'live', pending_message_uuids: []}});
      if (url.startsWith('/api/item-stars/note-context')) return json({schemaVersion: 1, kind: 'message', item: 'Fixture subject', history: '', after: ''});
      if (url === '/oc/api/session/active') return json({data: {}});
      if (url === '/api/send') return json({data: {id: 'fixture-send'}, thinking: 'unchanged'});
      if (url.startsWith('https://openrouter.ai/')) return new Promise(resolve => probe.models.push(text => resolve(json({choices: [{finish_reason: 'stop', message: {content: text}}]}))));
      throw Error('No live IO: ' + url);
    };
    for (const name of libraries) { const s = d.createElement('script'); s.textContent = await asset(name); d.body.append(s); }
    const reader = d.createElement('script'); reader.textContent = await asset('conversation-reader.js'); d.body.append(reader);
    const script = d.createElement('script'); script.textContent = await asset('app.js'); d.body.append(script);
    const state = w.eval('state'), main = d.getElementById('transcript');
    await until(() => !!state.editorId && state.modelCatalog !== undefined && (saved ? probe.held.length === 1 : (state.targetValidationAbort === null && !state.pendingTarget)), 'actual main startup');
    return {frame, lifetime, w, d, probe, main, state, child, async finish(kind) { probe.held[0]?.release(kind); await until(() => state.targetValidationAbort === null && !state.pendingTarget && (!!state.claudeTarget || !!state.claudeTargetError), 'main after validation'); await sleep(5); }};
  }
  function observe(e, box) {
    const doc = box.ownerDocument;
    return {active: doc.activeElement === box && (doc === e.d || e.d.activeElement === e.child), tag: doc.activeElement?.tagName, start: box.selectionStart, end: box.selectionEnd, text: box.value,
      main: e.main.value, mainStart: e.main.selectionStart, mainEnd: e.main.selectionEnd, mainReady: e.probe.held.length > 0 && e.state.targetValidationAbort === null && !e.state.pendingTarget, held: e.probe.held.length};
  }
  function dictate(e, text) {
    let doc = e.d;
    while (doc.activeElement?.tagName === 'IFRAME' && doc.activeElement.contentDocument) doc = doc.activeElement.contentDocument;
    doc.execCommand('insertText', false, text);
  }
  async function open(e, host, key = 'item:opencode:ses_focus001@message_1') {
    if (host === 'reply') { const opened = e.w.opcReply.open({star: {key, ref: 'inert'}, title: 'Fixture subject', who: 'assistant', text: 'Fixture subject'}); if (opened) e.lifetime.core = e.w.opcComposer.get(); return e.d.querySelector('.opc-reply textarea'); }
    let w = e.w;
    if (host === 'session note') {
      w = e.child.contentWindow;
      for (const name of ['refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'edit-records.js', 'structure-pass.js', 'block-planner.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js', 'note-editor.js']) { const s = w.document.createElement('script'); s.textContent = await asset(name); w.document.body.append(s); }
    }
    w.opcNoteEditor.open({title: 'Fixture note', key: host === 'session note' ? 'session:fixture' : key, text: '', save: async () => true});
    if (w.opcNoteEditor.isOpen()) e.lifetime.core = e.w.opcComposer.get();
    return w.document.querySelector('.opc-note-editor textarea');
  }
  async function trace(host, outcome = 'valid') {
    const e = await boot(); e.main.setSelectionRange(2, 6);
    const box = await open(e, host); box.value = 'before after'; box.dispatchEvent(new box.ownerDocument.defaultView.Event('input', {bubbles: true})); box.focus(); box.setSelectionRange(7, 7);
    const before = observe(e, box);
    record(host + ' ' + outcome + ': editor and exact caret are active while actual main is awaiting validation', before.active && !before.mainReady && before.held === 1, before);
    await e.finish(outcome);
    const after = observe(e, box);
    // execCommand inserts in the browser's real active editor, not an assigned textarea or a synthetic input target.
    dictate(e, 'NEXT ');
    const typed = observe(e, box);
    record(host + ' ' + outcome + ': late main leaves focus, caret and next words in the visible editor', after.active && after.start === 7 && after.end === 7 &&
      typed.text === 'before NEXT after' && typed.main === 'MAIN WORDS KEPT' && typed.mainStart === 2 && typed.mainEnd === 6, {before, after, typed});
    record(host + ' ' + outcome + ': normal startup timers resume with no extra transport or uncaught error', after.mainReady && e.probe.errors.length === 0 && !e.probe.requests.some(r => r.method === 'POST'), e.probe.errors);
    if (outcome !== 'valid') record(host + ' ' + outcome + ': failed saved validation stays unaccepted and keeps the draft', !!e.state.claudeTargetError && !e.state.claudeTarget && e.main.value === 'MAIN WORDS KEPT');
    await disposeStartupFocus(e.lifetime);
  }
  async function attempt(name, fn) { try { await fn(); } catch (error) { record(name + ': fixture reached an unexpected setup or runtime failure', false, String(error.stack || error)); } }
  try {
    if (group === 'reply') {
      await attempt('Reply startup', () => trace('reply'));
      await attempt('uncovered startup', async () => { const e = await boot(); await e.finish(); record('ordinary uncovered startup focuses the main draft', e.d.activeElement === e.main && e.main.value === 'MAIN WORDS KEPT'); await disposeStartupFocus(e.lifetime); });
      await attempt('ordinary Send button', async () => { const e = await boot({saved: false}); e.state.backend = 'opencode'; e.state.target = {id: 'ses_focus001', title: 'Fixture', agent: 'manager'};
        const button = e.d.getElementById('send-btn'); button.disabled = false; button.focus(); button.click();
        await until(() => e.probe.requests.some(r => r.url === '/api/send') && !e.state.sending, 'ordinary Send');
        record('ordinary Send returns focus after its own button disable, without a new choice', e.d.activeElement === e.main && e.main.value === ''); await disposeStartupFocus(e.lifetime); });
      await attempt('ordinary Refine button', async () => { const e = await boot({saved: false}), omit = e.d.getElementById('native-no-context'); omit.checked = true; omit.dispatchEvent(new e.w.Event('change', {bubbles: true}));
        const button = e.d.getElementById('refine-btn'); button.focus(); button.click(); await until(() => e.probe.models.length === 1, 'ordinary Refine');
        e.probe.models[0]('Cleaned words.'); await until(() => e.main.value === 'Cleaned words.', 'Refine result');
        record('ordinary Refine returns focus after replacing its own button, without a new choice', e.d.activeElement === e.main); await disposeStartupFocus(e.lifetime); });
      await attempt('new deliberate focus', async () => { const e = await boot(), input = e.d.createElement('input'); e.d.body.append(input); input.focus(); input.value = 'settings'; input.setSelectionRange(3, 3); await e.finish();
        input.ownerDocument.execCommand('insertText', false, 'X'); record('a newer uncovered deliberate input keeps its focus, text and caret', e.d.activeElement === input && input.value === 'setXtings' && e.main.value === 'MAIN WORDS KEPT'); await disposeStartupFocus(e.lifetime); });
      await attempt('two independent tabs', async () => { const a = await boot(), b = await boot(), ba = await open(a, 'reply'), bb = await open(b, 'reply');
        ba.value = 'A words'; ba.dispatchEvent(new a.w.Event('input', {bubbles: true})); ba.setSelectionRange(1, 1);
        bb.value = 'B words'; bb.dispatchEvent(new b.w.Event('input', {bubbles: true})); bb.focus(); bb.setSelectionRange(2, 2);
        let lateA = 0, lateB = 0; a.main.addEventListener('focus', () => lateA++); b.main.addEventListener('focus', () => lateB++);
        const before = {a: observe(a, ba), b: observe(b, bb)}; await b.finish(); await a.finish();
        record('two independent editor pages retain their own Reply carets; neither late main focuses and the chosen page keeps focus in reversed completion order',
          lateA === 0 && lateB === 0 && b.d.activeElement === bb && ba.value === 'A words' && bb.value === 'B words' && ba.selectionStart === 1 && bb.selectionStart === 2 && a.main.value === 'MAIN WORDS KEPT' && b.main.value === 'MAIN WORDS KEPT',
          {before, after: {a: observe(a, ba), b: observe(b, bb)}, lateA, lateB}); await disposeStartupFocus(a.lifetime); await disposeStartupFocus(b.lifetime); });
      await attempt('renewal', async () => { const old = await boot(); await disposeStartupFocus(old.lifetime); const e = await boot(), box = await open(e, 'reply'); box.value = 'renewed words'; box.setSelectionRange(3, 3);
        old.probe.held[0].release('generation'); await e.finish(); record('a replacement pane keeps its visible Reply and words when the retired validation returns', e.d.activeElement === box && box.value === 'renewed words' && box.selectionStart === 3 && e.main.value === 'MAIN WORDS KEPT'); await disposeStartupFocus(e.lifetime); });
    } else {
      for (const host of ['item note', 'session note']) await attempt(host, () => trace(host));
      await attempt('failed validation', () => trace('item note', 'failure'));
      await attempt('new target generation', () => trace('session note', 'generation'));
      await attempt('background RA&S', async () => { const e = await boot(), box = await open(e, 'item note', 'item:opencode:ses_focus001@background');
        box.value = 'background words'; box.dispatchEvent(new e.w.Event('input', {bubbles: true})); e.d.querySelector('.opc-note-ras').click(); e.d.querySelector('.opc-note-ras-refine').click();
        await until(() => e.probe.models.length === 1 && !e.w.opcNoteEditor.isOpen(), 'background RA&S');
        const chosen = await open(e, 'item note', 'item:opencode:ses_focus001@chosen'); chosen.value = 'chosen words'; chosen.dispatchEvent(new e.w.Event('input', {bubbles: true})); chosen.focus(); chosen.setSelectionRange(4, 4);
        e.probe.models[0]('Background words.'); await e.finish(); chosen.ownerDocument.execCommand('insertText', false, 'X');
        record('unrelated background RA&S and late startup leave the newer note and its caret alone', e.d.activeElement === chosen && chosen.value === 'chosXen words' && e.main.value === 'MAIN WORDS KEPT'); await disposeStartupFocus(e.lifetime); });
    }
  } finally { for (const entry of frames) await disposeStartupFocus(entry); }
  return checks;
};
