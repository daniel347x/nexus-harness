/* One Edit Note window over a page-composer pill, for message, tool-call,
 * Programs session, saved-view and Recent-root notes on both devices.
 * The core alone holds words, Undo, work, captured base and retained Save id.
 * Save and RA&S close immediately; the existing caller's saver acknowledges them
 * in the background. Recovery, versions, parked copies and old-draft import are
 * not built. Context, writer prompts, labels and checksum envelopes stay shared
 * with Reply. No local recorder, lane, submission journal or unsent-text store. */
(() => {
  'use strict';
  const LIMIT = 16000;
  const config = { sheet: false, setup: 'the editor’s ⚙ Refine settings (desktop)', awake: null, notify: null };
  let current = null, serial = 0, subscribed = false, unobserve = null;
  const statuses = new Map(), watchers = new Set(), announced = new Map(), descriptors = new Map(), pillAfterSave = new Map();
  const DONE_MS = 1600;
  const WRITER_KEYS = opcRefineResolver.WRITER_KEYS;
  // The writer's choices are live from the model catalog through the one resolver: nothing is
  // snapshotted at parse time. A catalog that settles after this window opens repopulates the
  // pickers, and one that fails leaves saved choices selectable and missing ones refused visibly.
  function writerChoicePairs(get) {
    let got = null;
    try { got = get(); } catch (_) { return []; }
    if (!Array.isArray(got)) return [];
    const out = [];
    for (const entry of got) {
      const value = Array.isArray(entry) ? entry[0] : entry?.id !== undefined ? entry.id : null;
      const text = Array.isArray(entry) ? entry[1] : entry?.label !== undefined ? entry.label : value;
      if (typeof value === 'string' && value) out.push([value, typeof text === 'string' && text ? text : value]);
    }
    return out;
  }
  const writerModelChoices = () => writerChoicePairs(() => globalThis.opcRefineResolver?.WRITER_MODEL_OPTIONS);
  const writerThinkingChoices = () => writerChoicePairs(() => globalThis.opcRefineResolver?.WRITER_THINKING_OPTIONS);
  async function catalogReady() { try { await globalThis.opcModelDescriptors?.ready?.(); } catch (_) {} }
  function catalogRefusal(missing) {
    const status = globalThis.opcModelDescriptors?.state?.status || 'unavailable';
    return 'the writer has no ' + missing.replace(' and ', ' and no ') + ' chosen' + (status === 'ready'
      ? ' — choose one in the writer settings (⚙ beside ✍️ Short or ✍️ Full).'
      : ' — the model catalog (/api/app/metadata) has not answered, so the writer choices are unavailable. Retry the catalog in ⚙ Refine settings, or choose a saved writer model there.');
  }
  const WRITER_MODES = { short: '✍️ Short', full: '✍️ Full' };
  const DRAW_AT_ONCE = 32 * 1024, MARKDOWN_LIMIT = 1024 * 1024, MESSAGE_BUDGET = 5 * 1024, VIEW_BUDGET = 400 * 1000;
  const el = (tag, cls, content) => { const n = document.createElement(tag); if (cls) n.className = cls; if (content !== undefined) n.textContent = content; return n; };
  function store() { try { return globalThis.localStorage || null; } catch (_) { return null; } }
  function setting(key, fallback = null) { try { const v = store()?.getItem(key); return v == null ? fallback : v; } catch (_) { return fallback; } }
  const resolverStorage = { getItem: key => setting(key), setItem: (key, value) => store()?.setItem(key, value),
    removeItem: key => { try { store()?.removeItem(key); } catch (_) {} } };
  const composer = () => globalThis.opcComposer.get();
  const shownPill = open => { const s = composer().state(); return s.pills[s.shown[open.boxId]]; };
  const boxPills = box => { const s = composer().state(); return (s.order[box] || []).map(id => s.pills[id]).filter(Boolean); };
  const cancelled = () => Object.assign(new Error('Refine cancelled; your note is unchanged.'), { userCanceled: true });
  function notify(text, { error = false } = {}) {
    if (typeof config.notify === 'function') { try { config.notify(text, error); } catch (_) {} }
    else { try { console.warn('note-editor: ' + text); } catch (_) {} }
  }
  function mark(key, status, token) {
    if (typeof key !== 'string' || !key) return;
    const next = status || '', before = statuses.get(key);
    if ((before?.status || '') === next && (!next || before?.token === token)) return;
    if (next) statuses.set(key, { status: next, token }); else statuses.delete(key);
    for (const fn of [...watchers]) { try { fn(key, next); } catch (_) { watchers.delete(fn); } }
  }
  function replyReceived(error) {
    if (!error) return true;
    if (error.received === false || error.status === 0) return false;
    if (error.received === true || (typeof error.status === 'number' && error.status > 0)) return true;
    return error.name !== 'TypeError';
  }
  function holdAwake() { try { const release = config.awake?.(); return typeof release === 'function' ? release : () => {}; } catch (_) { return () => {}; } }
  function say(open, text, error = false, extra = '') {
    if (current !== open) { if (error) notify(open.name + ' · ' + text, { error }); return; }
    open.status.textContent = text; open.status.dataset.error = String(!!error);
    if (extra) { const warn = el('span', 'opc-note-warn', extra); open.status.append(warn); }
  }
  function count(open) {
    const n = open.box.value.length;
    open.count.textContent = n > LIMIT - 1000 ? n.toLocaleString() + ' / ' + LIMIT.toLocaleString() : '';
  }
  function refineKey(event) {
    return event.altKey && !event.ctrlKey && /^r$/i.test(event.key)
      || event.ctrlKey && event.altKey && event.shiftKey && !event.metaKey && (event.code === 'KeyR' || /^r$/i.test(event.key));
  }
  // @beacon[
  //   id=opc-pane@noteEditorSpent,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Account for one billed note or Reply provider call in the existing page total and report its cost and cache measurements. A page without that total adds nothing.,
  // ]
  function spent(result) {
    const cost = result?.cost, priced = typeof cost === 'number' && !isNaN(cost);
    if (priced) {
      let total = null;
      try { total = globalThis.opcRefineTotal || (globalThis.parent !== globalThis ? globalThis.parent?.opcRefineTotal : null); } catch (_) {}
      try { total?.add?.(cost); } catch (_) {}
    }
    const core = globalThis.opcRefineCore, cache = typeof core?.cacheSummary === 'function' ? core.cacheSummary(result?.cache) || '' : '';
    const bits = [...(priced ? [(result.estimated ? '~$' : '$') + (cost < 0.01 ? cost.toFixed(5) : cost.toFixed(4))] : []), ...(cache ? [cache] : [])];
    return bits.length ? ' · ' + bits.join(' · ') : '';
  }
  function keyboardUp(box) { const viewport = globalThis.visualViewport; return !!box && document.activeElement === box && (!viewport || viewport.height < globalThis.innerHeight); }
  function liftTaps(controlOf) {
    let lift = null, swallowUntil = 0;
    globalThis.addEventListener('pointerdown', event => {
      swallowUntil = 0;
      const control = event.pointerType !== 'mouse' && event.isPrimary ? controlOf(event) : null;
      lift = control ? { control, id: event.pointerId, x: event.clientX, y: event.clientY } : null;
    }, true);
    globalThis.addEventListener('pointercancel', () => { lift = null; }, true);
    globalThis.addEventListener('pointerup', event => {
      const t = lift, control = t?.control.control || t?.control; lift = null;
      if (!t || event.pointerId !== t.id || control.disabled || Math.hypot(event.clientX - t.x, event.clientY - t.y) > 12) return;
      if (typeof t.control.activate === 'function') t.control.activate(event); else control.click();
      swallowUntil = performance.now() + 1000;
    }, true);
    globalThis.addEventListener('click', event => {
      if (!swallowUntil) return;
      const late = performance.now() < swallowUntil; swallowUntil = 0;
      if (late) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true);
  }
  const viewportHeight = () => globalThis.visualViewport?.height ?? globalThis.innerHeight;
  let keyboardHome = viewportHeight(), keyboardWidth = globalThis.innerWidth;
  function measureKeyboard() {
    const height = viewportHeight(), width = globalThis.innerWidth;
    if (width !== keyboardWidth) { keyboardHome = height; keyboardWidth = width; }
    else keyboardHome = Math.max(keyboardHome, height);
    return height < globalThis.innerHeight || height < keyboardHome;
  }
  globalThis.visualViewport?.addEventListener('resize', measureKeyboard);
  globalThis.addEventListener?.('resize', measureKeyboard);
  // @beacon[
  //   id=opc-pane@noteEditorTextEntry,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Shared note and Reply phone keyboard wrapper. The existing cancelled press touch lift and unswallowed click focus the end synchronously; measured keyboard contraction controls visibility and end pinning stops on navigation. Desktop keeps the textarea alone. No composer words or recorder state lives here.,
  // ]
  function textEntry(box, sheet = config.sheet) {
    if (!sheet) return { node: box, abort() {} };
    const node = el('div', 'opc-note-entry'), keyboard = el('button', 'opc-note-button opc-note-kbd', '⌨');
    keyboard.type = 'button'; keyboard.title = 'Keyboard at the end: put the caret at the very end of your words and bring the keyboard back';
    keyboard.setAttribute('aria-label', 'Keyboard at the end');
    let endPin = false, atTap = null, width = globalThis.innerWidth;
    const toEnd = () => { const end = box.value.length; box.setSelectionRange(end, end); box.scrollTop = box.scrollHeight; };
    const fit = () => {
      if (width !== globalThis.innerWidth) { width = globalThis.innerWidth; atTap = null; }
      if (atTap !== null && viewportHeight() >= atTap) atTap = null;
      const up = measureKeyboard() || (atTap !== null && viewportHeight() < atTap);
      keyboard.hidden = up;
      if (endPin && box.selectionStart === box.value.length && box.selectionEnd === box.value.length) box.scrollTop = box.scrollHeight;
    };
    const resume = () => { atTap = viewportHeight(); endPin = true; toEnd(); box.focus(); toEnd(); };
    let press = null;
    keyboard.addEventListener('pointerdown', event => {
      event.preventDefault();
      press = event.pointerType !== 'mouse' && event.isPrimary ? { id: event.pointerId, x: event.clientX, y: event.clientY } : null;
    });
    keyboard.addEventListener('pointercancel', () => { press = null; });
    keyboard.addEventListener('pointerup', event => {
      const t = press; press = null;
      if (t && event.pointerId === t.id && Math.hypot(event.clientX - t.x, event.clientY - t.y) <= 12) resume();
    });
    keyboard.addEventListener('click', resume);
    for (const type of ['pointerdown', 'keydown', 'wheel', 'touchmove', 'blur']) box.addEventListener(type, () => { endPin = false; }, { passive: true });
    globalThis.visualViewport?.addEventListener('resize', fit); globalThis.addEventListener('resize', fit);
    node.append(box, keyboard); fit();
    return { node, abort() { globalThis.visualViewport?.removeEventListener('resize', fit); globalThis.removeEventListener('resize', fit); } };
  }
  async function readMessage(key, ref, signal) {
    const query = new URLSearchParams({ key, ...(ref ? { ref } : {}), subject: 'whole', historyMode: 'budgeted', budgetBytes: String(MESSAGE_BUDGET) });
    const response = await fetch('/api/item-stars/note-context?' + query, { cache: 'no-store', credentials: 'same-origin', signal });
    let data = null; try { data = await response.json(); } catch (_) {}
    if (!response.ok || data?.schemaVersion !== 1) throw new Error(data?.error || (response.status === 404 ? 'this pane server has no copy of it' : 'HTTP ' + response.status));
    const item = typeof data.item === 'string' ? data.item : '', call = data.kind === 'call', text = call ? item : item.slice(item.indexOf('\n') + 1);
    if (!text.trim()) throw new Error('no text of it was kept');
    const said = call ? (data.itemCut ? 'The middle of a long input or output is left out here; ⤢ Expand on its ★ Starred entry reads it whole.' : '')
      : data.availability === 'oversize' ? 'Too large to save whole: what the reader allowed is kept.'
      : data.completeness?.status === 'partial' ? 'Only part of this message could be read: ' + (data.completeness.reason || 'the reader could not prove both ends')
      : data.completeness === 'preview' ? 'Only a preview of this message could be read.' : '';
    return { call, text, said };
  }
  function drawMessage(node, text, call) {
    if (call || text.length > MARKDOWN_LIMIT || !globalThis.opcMessageMarkdown?.render) { node.textContent = text; node.dataset.rendering = call ? 'call' : 'text'; return; }
    globalThis.opcMessageMarkdown.render(node, text, true);
  }
  // @beacon[
  //   id=opc-pane@noteEditorMessageView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The shared read-only message beside a note or Reply. Render the caller text or read the exact item independently of Refine; keep the established phone grow and keyboard-focus rules. Large text remains bounded for display only and never changes composer words.,
  // ]
  function messageView({ key, ref = null, text = '', excerpt = '', box, sheet = config.sheet, onText = null }) {
    const node = el('section', 'opc-msg'), body = el('div', 'opc-msg-body'), content = el('div', 'opc-msg-content'), lead = el('div', 'opc-msg-lead'), said = el('p', 'opc-msg-said'), shown = el('div', 'opc-msg-text');
    const controller = new AbortController(), { signal } = controller;
    node.setAttribute('aria-label', 'The message'); node.dataset.state = 'reading'; node.dataset.opcNoHandles = ''; lead.hidden = said.hidden = true;
    content.append(lead, said, shown); body.append(content); node.append(body);
    const put = (value, call, note = '') => {
      node.dataset.state = 'shown'; said.textContent = note; said.hidden = !note;
      if (value.length <= DRAW_AT_ONCE) return drawMessage(shown, value, call);
      shown.textContent = 'Drawing the message…';
      setTimeout(() => { if (!signal.aborted) drawMessage(shown, value, call); }, 40);
    };
    if (text) put(text, false);
    else {
      shown.textContent = 'Reading the message…';
      readMessage(key, ref, signal).then(({ call, text: read, said: note }) => { if (signal.aborted) return; if (!call && !note) onText?.(read); put(read, call, note); }, e => {
        if (signal.aborted) return;
        node.dataset.state = 'failed'; said.hidden = false; said.textContent = 'This message can’t be shown here: ' + (e.message || 'unknown error') + '. Everything else in this window works as usual.';
        shown.textContent = excerpt ? 'It began: “' + excerpt + (excerpt.length >= 160 ? '…' : '') + '”' : '';
      });
    }
    body.addEventListener('pointerdown', event => {
      if (sheet) { if (keyboardUp(box) && !event.target.closest?.('a')) event.preventDefault(); }
      else if (event.target === body && event.offsetX >= body.clientWidth) event.preventDefault();
    });
    if (!sheet) body.addEventListener('click', event => {
      const range = body.ownerDocument.getSelection?.();
      if (event.target.closest?.('a') || (range && !range.isCollapsed)) return;
      try { box.focus({ preventScroll: true }); } catch (_) {}
    });
    let grow = null;
    if (sheet) {
      grow = el('button', 'opc-note-button opc-msg-grow', '⤢');
      const paint = large => {
        grow.textContent = large ? '⤡' : '⤢'; grow.setAttribute('aria-pressed', String(large));
        grow.title = large ? 'Back to the smaller view: the box, the pills and the buttons as they were. The box keeps your words, and dictation carries on.' : 'A larger view of this message. The box stays below it with your last words, and dictation carries on.';
        grow.setAttribute('aria-label', large ? 'Smaller view of the message' : 'Larger view of the message');
      };
      grow.type = 'button'; paint(false);
      grow.addEventListener('pointerdown', event => { if (keyboardUp(box)) event.preventDefault(); });
      grow.addEventListener('click', () => {
        const panel = node.closest('.opc-note-panel'), large = panel.dataset.message !== 'large';
        panel.dataset.message = large ? 'large' : 'small'; paint(large);
        if (box.selectionEnd === box.value.length) box.scrollTop = box.scrollHeight;
      });
      node.append(grow);
    }
    return { node, lead, grow, top() { body.scrollTop = 0; }, abort() { controller.abort(); } };
  }
  function refineSettings() {
    for (const w of [globalThis, globalThis.parent]) {
      try { const s = w?.opcRefineSettings?.(); if (s && typeof s.provider === 'string') return s; } catch (_) {}
    }
    const r = opcRefineResolver.resolveRefineSettings(resolverStorage, 'note');
    return { provider: r.provider, model: r.model, apiKey: (setting('refine_' + r.provider + '_api_key', '') || '').trim(),
      thinking: r.thinking, outputTokens: r.outputTokens, historyMode: r.historyMode, budgetKb: r.budget,
      invalidFields: r.invalidFields, provenance: r.provenance };
  }
  let contextServiceInstance = null;
  const contextService = () => contextServiceInstance || (contextServiceInstance = opcContextService.create());
  async function noteConversation(open, settings, signal) {
    if (open.context?.view) return viewRenders(open, signal);
    const surroundings = open.context.surroundings;
    const mode = !surroundings && settings.historyMode === 'budgeted' ? 'budgeted' : 'whole';
    const choice = { mode, budgetBytes: settings.budgetKb * 1024 };
    if (open.context.session) return contextService().readSessionNoteHistory(open.context.session, choice, { signal });
    return contextService().readAroundTurn(open.context.item, choice,
      { ref: open.context.ref || null, whole: !!open.context.whole, surroundings: !!surroundings, signal });
  }
  // @beacon[
  //   id=opc-pane@noteEditorViewRenders,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Read a View note writer's outer history through the existing render route three at a time, fitting complete small renders and marked large portions to VIEW_BUDGET. Refine still reads no View subject. This cache holds read-only context, not unsent words.,
  // ]
  async function viewRenders(open, signal) {
    if (open.conversation?.ask === 'view') return open.conversation.data;
    const view = open.context.view;
    let material = view.renders ? view : null;
    if (!material) { try { material = await view.material?.(); } catch (e) { if (signal.aborted) throw e; } }
    const renders = Array.isArray(material?.renders) ? material.renders.filter(r => r && typeof r.label === 'string' && r.request && typeof r.request === 'object') : [];
    if (signal.aborted) throw cancelled();
    if (!renders.length) throw new Error('this View root could not be read back');
    const read = async r => {
      try {
        const response = await fetch('/api/glimpse/render', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal,
          headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(r.request) });
        const data = await response.json().catch(() => null);
        if (!response.ok || typeof data?.markdown !== 'string') return { text: '', why: data?.error || 'HTTP ' + response.status };
        return { text: data.markdown, why: data.markdown.trim() ? '' : 'it rendered empty' };
      } catch (e) { if (signal.aborted) throw e; return { text: '', why: e.message || 'unreadable' }; }
    };
    const out = new Array(renders.length); let next = 0;
    await Promise.all(Array.from({ length: Math.min(3, renders.length) }, async () => { while (next < renders.length) { const i = next++; out[i] = await read(renders[i]); } }));
    if (signal.aborted) throw cancelled();
    const readable = out.filter(o => o.text.trim()).length;
    if (!readable) throw new Error('none of its renders could be read (' + (out[0]?.why || 'unknown error') + ')');
    const fitted = fitRenders(out.map(o => o.text), VIEW_BUDGET), n = renders.length;
    const item = renders.map((r, i) => '===== RENDER ' + (i + 1) + ' of ' + n + ' · ' + r.label + (r.here ? ' · where Dan stopped' : '') +
      (out[i].why ? ' · not readable: ' + out[i].why : fitted[i].cut ? ' · cut to fit' : '') + ' =====' + (fitted[i].text ? '\n' + fitted[i].text : '')).join('\n\n');
    const data = { schemaVersion: 1, kind: 'view', item, history: '', after: '', historyBytes: 0, afterBytes: 0,
      view: { read: readable, total: n, cut: fitted.filter(f => f.cut).length, bytes: utf8Size(item) } };
    open.conversation = { ask: 'view', data }; return data;
  }
  function fitRenders(texts, budget) {
    const caps = new Array(texts.length), order = texts.map((_, i) => i).sort((a, b) => texts[a].length - texts[b].length);
    let left = budget;
    order.forEach((i, k) => { caps[i] = Math.min(texts[i].length, Math.floor(left / (order.length - k))); left -= caps[i]; });
    const whole = (text, at) => at > 0 && at < text.length && /[\udc00-\udfff]/.test(text[at]) ? at - 1 : at;
    return texts.map((text, i) => {
      if (caps[i] >= text.length) return { text, cut: false };
      const head = whole(text, Math.ceil(caps[i] * 2 / 3)), tail = whole(text, text.length - (caps[i] - head));
      return { text: text.slice(0, head) + '\n\n[… ' + (tail - head).toLocaleString() + ' characters of this render left out to fit …]\n\n' + text.slice(tail), cut: true };
    });
  }
  function viewContext(view) {
    if (!view || typeof view !== 'object' || !(Array.isArray(view.renders) || typeof view.material === 'function')) return null;
    return { view: { title: typeof view.title === 'string' ? view.title : '', ...(Array.isArray(view.renders) ? { renders: view.renders } : { material: view.material }) } };
  }
  function contextSaid(open, data) {
    if (!open.context) return '(no conversation context)';
    if (open.context.view) {
      const v = data?.view;
      return v ? 'with ' + v.read + (v.read < v.total ? ' of ' + v.total : '') + ' View render' + (v.total === 1 ? '' : 's') + ' (' + sizeSaid(v.bytes) + (v.cut ? ', cut to fit' : '') + ')' : '(no conversation context)';
    }
    const bytes = (data?.historyBytes || 0) + (data?.afterBytes || 0), size = bytes < 1024 ? bytes + ' bytes' : Math.round(bytes / 1024) + ' KB';
    if ((data?.item || open.context.session) && bytes) return 'with ' + size + ' of its conversation';
    if (open.context.session && data && !data.unavailable) return '(its conversation has no messages yet)';
    return data?.item ? 'with the noted item (conversation unavailable)' : '(conversation unavailable)';
  }
  function refineParts() {
    const parts = opcRefineResolver.resolveRefineSettings(resolverStorage, 'note').parts;
    return { system: parts.system, context: parts.context, transcription: parts.transcription, finalfence: parts.finalfence };
  }
  const writerSettings = () => opcRefineResolver.resolveWriterSettings(resolverStorage);
  // The chip and the outcome lines name the saved writer choice; while the catalog is unavailable a
  // raw saved id stands in for its label, and an unchosen field says so instead of inventing one.
  const writerLabel = s => {
    const descriptor = globalThis.opcModelDescriptors?.state;
    if (!s?.ready && descriptor?.status !== 'ready')
      return descriptor?.status === 'loading' ? 'Loading model catalog…' : 'Model catalog unavailable';
    const model = s?.model ? (writerModelChoices().find(([value]) => value === s.model)?.[1] || s.model) : 'no model';
    const thinking = s?.thinking ? (writerThinkingChoices().find(([value]) => value === s.thinking)?.[1] || s.thinking) : 'no thinking';
    return model + ' · ' + thinking;
  };
  function writerReady(s) { return !!(s?.ready && s.model && s.thinking); }
  const fill = (template, values) => template.replace(/\{\{(\w+)\}\}/g, (whole, name) => Object.hasOwn(values, name) ? values[name] : whole);
  const USER_HEAD = /^A message from the user[\s:·]/;
  function subjectKind(data, fallback = 'assistant') {
    const item = typeof data?.item === 'string' ? data.item : '';
    return !item ? fallback : data.kind === 'call' ? 'call' : USER_HEAD.test(item) ? 'user' : 'assistant';
  }
  function callParts(item) {
    const text = String(item || ''), IN = '\n\nInput:\n', OUT = '\n\nOutput:\n', inAt = text.indexOf(IN), outAt = text.indexOf(OUT, inAt < 0 ? 0 : inAt + IN.length);
    const headEnd = inAt >= 0 ? inAt : outAt >= 0 ? outAt : text.length;
    return { head: text.slice(0, headEnd), input: inAt >= 0 ? text.slice(inAt + IN.length, outAt >= 0 ? outAt : text.length) : '', output: outAt >= 0 ? text.slice(outAt + OUT.length) : '' };
  }
  function callSaid(data) {
    const { input, output } = callParts(data?.item), kept = [input.trim() && 'input', output.trim() && 'output'].filter(Boolean);
    return kept.length ? 'with the call’s ' + kept.join(' and ') : 'with the call alone (its input and output were not kept)';
  }
  // @beacon[
  //   id=opc-pane@noteEditorWriterRequest,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one unchanged note and Reply request composer. Notes keep fixed labels and their original prompts; Reply supplies its source-backed system and existing-text wrapper. Short and subject additions affect summaries without changing a note's Refine defaults.,
  // ]
  function writerRequest(open, data, existing, words = {}) {
    const values = extra => ({ block_mark: NOTE_WRITER_BLOCK_MARK, ...extra }), parts = [], own = String(existing || '').trim(), short = words.mode === 'short';
    const view = !!open.context?.view;
    const kind = !open.context?.session && !view && (words.kind === 'user' || words.kind === 'call') ? (words.kinds || NOTE_WRITER_KINDS)[words.kind] : null, call = !!kind && words.kind === 'call';
    if (open.context?.session) {
      const title = String(open.context.title || '').trim();
      parts.push(fill(NOTE_WRITER_SESSION_PREAMBLE, values({ session_name: title ? ' “' + title + '”' : '', subject: data.history })));
    } else if (view) {
      const title = String(open.context.view.title || '').trim();
      parts.push(fill(NOTE_WRITER_VIEW_PREAMBLE, values({ view_name: title ? ' “' + title + '”' : '', subject: data.item })));
    } else {
      const includeConversation = !call || words.wholeConversation;
      if (includeConversation && data.history?.trim()) parts.push(fill(NOTE_WRITER_CONVERSATION_PREAMBLE, values({ context: data.history })));
      if (call) {
        const { head, input, output } = callParts(data.item);
        if (input.trim()) parts.push(fill(NOTE_WRITER_CALL_INPUT_PREAMBLE, values({ input })));
        parts.push(fill(kind.item, values({ subject: head })));
        if (output.trim()) parts.push(fill(NOTE_WRITER_CALL_OUTPUT_PREAMBLE, values({ output })));
      } else parts.push(fill(words.item || NOTE_WRITER_ITEM_PREAMBLE, values({ subject: data.item })));
      if (includeConversation && data.after?.trim()) parts.push(fill(NOTE_WRITER_AFTER_PREAMBLE, values({ after: data.after })));
    }
    if (own) parts.push(fill(words.existing || NOTE_WRITER_EXISTING_PREAMBLE, values({ existing: own })));
    parts.push(fill(words.task || NOTE_WRITER_TASK, values({ existing_rule: (words.rules || NOTE_WRITER_EXISTING_RULES)[own ? 'given' : 'empty'] })));
    if (call) parts.push(fill(words.callReminder || NOTE_WRITER_CALL_REMINDER, values({})));
    if (short) parts.push(NOTE_WRITER_SHORT_REMINDER);
    return { system: fill((words.system ?? NOTE_WRITER_SYSTEM_PROMPT) + (words.addition || '') + (kind?.addition || '') + (view ? NOTE_WRITER_VIEW_ADDITION : '') + (short ? NOTE_WRITER_SHORT_ADDITION : ''), values({})), user: parts.join('\n\n') };
  }
  // A typed WriterResult note_parts array: the three note kinds and the three authorship sources, each with exact text.
  // Anything else (no field, an older server, an unknown kind) returns null, so the legacy parseBlocks path runs untouched.
  const NOTE_PART_KINDS = ['dan', 'summary', 'overview'], NOTE_PART_SOURCES = ['human_typed', 'writer_structured', 'model_verified'];
  function validNoteParts(raw) {
    if (!Array.isArray(raw) || !raw.length) return null;
    if (!raw.every(part => part && typeof part === 'object' && NOTE_PART_KINDS.includes(part.kind) &&
      NOTE_PART_SOURCES.includes(part.authorship_source) && typeof part.text === 'string')) return null;
    return raw.map(part => ({kind: part.kind, authorship_source: part.authorship_source, text: part.text,
      source_refs: Array.isArray(part.source_refs) ? part.source_refs : []}));
  }
  function parseBlocks(reply) {
    let text = String(reply ?? '').replace(/\r\n?/g, '\n');
    const mark = NOTE_WRITER_BLOCK_MARK, isMark = line => line.trim() === mark;
    const fenced = text.trim().match(/^```[^\n]*\n([\s\S]*)\n```$/);
    if (fenced && fenced[1].split('\n').some(isMark)) text = fenced[1];
    const blocks = []; let lines = [];
    for (const line of text.split('\n')) { if (isMark(line)) { blocks.push(lines.join('\n')); lines = []; } else lines.push(line); }
    blocks.push(lines.join('\n'));
    return blocks.map(b => b.replace(/^\s*\n/, '').replace(/\s+$/, '')).filter(b => b.trim());
  }
  const NOTE_PARTS_PREFIX = '<!-- app-note-parts:v1 sha256=', NOTE_PARTS_SUFFIX = ' -->';
  const NOTE_PARTS_SEPARATOR = /^\s*---\s*$/, NOTE_PARTS_HEADER = /^<!-- app-note-parts:v1 sha256=([0-9a-f]{64}) -->$/;
  const notePartLabel = line => NOTE_WRITER_LABEL_LINES.includes(String(line ?? '')) ? String(line) : '';
  function notePartBlocks(body) {
    const blocks = [], lines = String(body ?? '').replace(/\r\n?/g, '\n').split('\n'); let block = [];
    for (const line of lines) { if (NOTE_PARTS_SEPARATOR.test(line)) { blocks.push(block); block = []; } else block.push(line); }
    blocks.push(block);
    return blocks.map(part => {
      let first = 0, last = part.length;
      while (first < last && !part[first].trim()) first++;
      while (last > first && !part[last - 1].trim()) last--;
      return part.slice(first, last);
    }).filter(part => part.length);
  }
  function strictNoteParts(body) { const blocks = notePartBlocks(body); return blocks.length > 0 && blocks.every(part => !!notePartLabel(part[0])); }
  // The typed parts of one strictly-labelled writer note, exactly covering its saved text: the checksum
  // header, each label line and a --- separator are summary scaffolding; the block after **Dan's words:**
  // is Dan's part, **Topic summary:** the summary and **Opening overview:** the overview. Null unless every
  // block starts with a fixed label and the parts concatenate to the whole text byte for byte.
  function strictParts(text) {
    const value = String(text ?? '').replace(/\r\n?/g, '\n');
    const lines = value.match(/[^\n]*\n|[^\n]+$/g) || [];
    if (!lines.length) return null;
    const spans = [];
    const push = (kind, body) => { if (body) spans.push({kind, authorship_source: 'writer_structured', text: body, source_refs: []}); };
    const flush = () => { if (body.length) { push(kind || 'summary', body.join('')); body = []; } };
    const KINDS = ['dan', 'summary', 'overview'];
    let start = 0, kind = null, body = [], fence = null;
    if (NOTE_PARTS_HEADER.test(lines[0].replace(/\n$/, ''))) {
      if (!lines[0].endsWith('\n')) return null;
      spans.push({kind: 'summary', authorship_source: 'writer_structured', text: lines[0], source_refs: []});
      start = 1;
    }
    for (let i = start; i < lines.length; i++) {
      const line = lines[i], stripped = line.replace(/\n$/, '');
      if (fence) {
        body.push(line);
        if (new RegExp('^ {0,3}' + fence.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '{' + fence.length + ',}[ \\t]*$').test(stripped)) fence = null;
        continue;
      }
      const opening = /^ {0,3}(`{3,}|~{3,})/.exec(stripped), label = NOTE_WRITER_LABEL_LINES.indexOf(stripped);
      if (label >= 0) {
        flush(); kind = KINDS[label];
        spans.push({kind: 'summary', authorship_source: 'writer_structured', text: line, source_refs: []});
      } else if (stripped.trim() === '---') {
        flush(); kind = null;
        spans.push({kind: 'summary', authorship_source: 'writer_structured', text: line, source_refs: []});
      } else if (kind === null) {
        if (stripped.trim()) return null;
        spans.push({kind: 'summary', authorship_source: 'writer_structured', text: line, source_refs: []});
      } else {
        body.push(line);
        if (opening) fence = opening[1];
      }
    }
    flush();
    if (spans.length < 2
        || !spans.slice(1).some(span => span.text.trim() && !NOTE_WRITER_LABEL_LINES.includes(span.text.trim()))
        || spans.map(span => span.text).join('') !== value) return null;
    return spans;
  }
  const notePartsHeader = hex => NOTE_PARTS_PREFIX + String(hex) + NOTE_PARTS_SUFFIX;
  function notePartsEnvelope(text) {
    const [first, ...rest] = String(text ?? '').replace(/\r\n?/g, '\n').split('\n'), match = first.match(NOTE_PARTS_HEADER);
    return match ? { hex: match[1], body: rest.join('\n') } : null;
  }
  async function notePartsDigest(text) {
    try {
      const subtle = globalThis.crypto?.subtle; if (!subtle) return null;
      const digest = await subtle.digest('SHA-256', new TextEncoder().encode(String(text)));
      return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
    } catch (_) { return null; }
  }
  async function sealNoteBody(body) {
    const text = String(body ?? ''); if (!strictNoteParts(text)) return text;
    const hex = await notePartsDigest(text); return hex ? notePartsHeader(hex) + '\n' + text : text;
  }
  const writerNoteText = (blocks, kind) => sealNoteBody(blocks.join(kind === 'call' ? '\n\n' : '\n\n---\n\n'));
  const utf8Size = text => { try { return new TextEncoder().encode(text).length; } catch (_) { return String(text).length; } };
  const sizeSaid = bytes => bytes < 1024 ? bytes + ' bytes' : Math.round(bytes / 1024) + ' KB';
  function drawBlock(node, text) {
    try {
      if (globalThis.opcItemStars?.renderNote) return void globalThis.opcItemStars.renderNote(node, text);
      if (globalThis.opcMessageMarkdown?.render) return void globalThis.opcMessageMarkdown.render(node, text, true, { breaks: true });
    } catch (_) {}
    node.textContent = text;
  }
  // @beacon[
  //   id=opc-pane@noteRetainedPills,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=The note and Boom one-text windows expose existing retained operations only when their core box has more than one pill. Stable buttons select real ids through tapPill; no plus action text copy recovery version or new words owner is added.,
  // ]
  function retainedPills(c, box) {
    const node = el('div', 'opc-note-retained'), buttons = new Map();
    node.setAttribute('aria-label', 'Kept operations');
    function paint(s) {
      const ids = s.order[box] || [];
      node.hidden = ids.length < 2;
      for (const [id, button] of buttons) if (!ids.includes(id)) { button.remove(); buttons.delete(id); }
      for (const id of ids) {
        let button = buttons.get(id);
        if (!button) {
          button = el('button', 'opc-note-button opc-note-retained-pill'); button.type = 'button'; button.dataset.pill = id;
          button.addEventListener('pointerdown', event => event.preventDefault());
          button.addEventListener('click', () => c.tapPill(id)); buttons.set(id, button); node.append(button);
        }
        const p = s.pills[id];
        button.textContent = p.color + ' · ' + c.status(id);
        button.setAttribute('aria-pressed', String(s.shown[box] === id)); button.disabled = !s.owner;
      }
    }
    return { node, paint };
  }

  // @beacon[
  //   id=opc-pane@noteComposerPorts,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Register each note's context Refine final structure writer and Save ports on the page composer. Refine and structure clicks await opcModelDescriptors.ready() before resolving the model, cap and saved thinking level verbatim, leaving a missing selection to callOnce's visible /api/app/metadata refusal instead of a fabricated 'medium'. The writer awaits the same answer and refuses a missing saved model or thinking by name before /api/note-writer. The pill alone owns base Undo words and retained operation id; its meta also carries the writer's typed note_parts (or the ordinary strictly-labelled reply's typed parts over its sealed text) with the exact text they concatenate to, so Save submits structured parts (capture.parts) only while the words are still those bytes. Refine keeps its context cost and thinking feedback; the ordinary writer releases its provider screen hold before the picker. Save calls the existing saver, distinguishes unreceived lost replies from decided refusals, and runs afterSave only on acknowledgement. No local settlement journal recorder lane or idle structure pass.,
  // ]
  function register(open) {
    const c = composer();
    async function provider(context, structure = false) {
      // A click waits for the catalog's own answer, then resolves the model and cap it names; an
      // unanswered catalog leaves saved selections intact and callOnce refuses a missing one visibly.
      await catalogReady();
      if (context.signal.aborted) throw cancelled();
      const core = globalThis.opcRefineCore, settings = refineSettings(), region = context.job.region;
      if (!settings.apiKey) throw new Error('Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '. Your note is unchanged.');
      if (!structure && !region.transcription.trim()) throw new Error(region.sinceBreak ? 'Nothing after the last break line; your note is unchanged.' : 'The selection is empty; your note is unchanged.');
      let data = null;
      const what = region?.sinceBreak ? 'the part after the last break line (---, ... or …)' : region?.usingSelection ? 'the selection' : 'the whole note';
      if (open.context && !open.context.view) {
        say(open, (structure ? 'Structuring the note' : 'Refining ' + what) + '… reading its conversation');
        try { data = await noteConversation(open, settings, context.signal); } catch (error) { if (context.signal.aborted) throw error; }
      }
      const history = data?.history || '', session = open.context?.session;
      const said = contextSaid(open, data);
      say(open, (structure ? 'Structuring the note' : 'Refining ' + what) + '… ' + said);
      const note = !core.noteContext ? {} : session ? core.noteContext({ kind: 'session', shown: !!history.trim(), title: open.context.title })
        : core.noteContext({ item: data?.item || '', after: data?.after || '', kind: open.context?.view ? 'view' : open.context?.item ? 'item' : 'session' });
      const doubt = context.job.kind === 'chunk' ? core.doubtedWords(region.transcription, context.doubted) : '';
      const request = structure ? opcStructure.request({ core, parts: refineParts(), history, historyBoundaries: data?.historyBoundaries || [], draft: context.text, between: note.between })
        : core.buildRequest({ transcription: region.transcription, parts: refineParts(), history, historyBoundaries: data?.historyBoundaries,
          draftBefore: region.usingSelection ? context.text.slice(0, region.start) : '', draftAfter: region.usingSelection ? context.text.slice(region.end) : '', ...note,
          ...(doubt ? { between: [...(note.between || []), { text: doubt }] } : {}) });
      if (structure) open.lastStructureRequest = request; else open.lastRequest = request;
      const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey,
        thinking: settings.thinking,
        outputTokens: settings.outputTokens,
        system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true,
        cacheKey: (structure ? 'structure:' : '') + (session && history ? 'note:' + session : 'note'), signal: context.signal });
      const paid = spent(result);
      if (context.signal.aborted) throw cancelled();
      if (structure) {
        const ops = opcStructure.parseOps(result.text); if (!ops) throw new Error('The structure pass returned no usable operations; words stay.');
        return ops;
      }
      say(open, 'Refined ' + what + ' ' + (said.startsWith('(') ? said : '(' + said + ')') + paid + '. Undo puts back the text from before; nothing is saved until Save.',
        false, core.thinkingReminder?.(settings.thinking) || '');
      return core.unmarkDoubted(String(result.text).replace(/\s+$/, ''), doubt, region.transcription);
    }
    const ports = {
      capture: () => ({ key: open.key, title: open.name }),
      refine: context => provider(context),
      structure: context => provider(context, true),
      write: context => writeRequest(open, context),
      async send(context) {
        const p = c.state().pills[context.pill], meta = p?.meta || {};
        // Typed WriterResult parts survive only while the words are exactly the bytes they joined to; any edit after
        // the writer (or a legacy reply's cleared meta) falls back to the plain text save.
        const parts = Array.isArray(meta.parts) && meta.parts.length && meta.partsText === context.text ? meta.parts : null;
        const capture = { text: context.text, key: open.key, editId: context.pill, operationId: context.sendId,
          retry: meta.attemptedId === context.sendId, ...(typeof meta.base === 'string' ? { base: meta.base } : {}), ...(parts ? { parts } : {}) };
        c.annotate(context.pill, { attemptedId: context.sendId });
        let result;
        try { result = await open.saver(context.text, capture); }
        catch (error) {
          if (!replyReceived(error)) {
            throw new Error('The reply did not arrive: ' + (error?.message || 'unknown error') + ' · your text is kept here. Save again sends the same operation.');
          }
          throw error;
        }
        if (result === false || result?.ok === false) throw new Error(result?.error || 'Not saved.');
        const afterSave = pillAfterSave.has(context.pill) ? pillAfterSave.get(context.pill) : open.afterSave;
        pillAfterSave.delete(context.pill);
        try { afterSave?.(result && result !== true ? result : { ok: true }); } catch (error) { console.error('note after-save', error); }
        return { acknowledged: true };
      },
    };
    for (const kind of ['refine', 'structure', 'send']) {
      const run = ports[kind]; ports[kind] = async context => { const release = holdAwake(); try { return await run(context); } finally { release(); } };
    }
    c.register(open.boxId, ports);
  }
  async function writeRequest(open, context) {
    const mode = context.job.mode, release = holdAwake();
    let blocks, kind, done, joined = null, structured = null;
    try {
      // A writer click waits for the catalog's own answer; a missing model or thinking is refused by
      // name rather than posted as undefined to /api/note-writer.
      await catalogReady();
      if (context.signal.aborted) throw cancelled();
      const settings = writerSettings(), started = Date.now(), label = writerLabel(settings);
      if (!writerReady(settings)) {
        const missing = [!settings.model && 'model', !settings.thinking && 'thinking'].filter(Boolean).join(' and ') || 'model or thinking';
        throw new Error('Claude can’t write this note: ' + catalogRefusal(missing));
      }
      let data = null, why = '';
      say(open, 'Claude is writing a ' + mode + ' note (' + label + ')… reading its conversation');
      try { data = await noteConversation(open, refineSettings(), context.signal); } catch (error) { if (context.signal.aborted) throw error; why = error.message; }
      if (context.signal.aborted) throw cancelled();
      const subject = open.context.session ? data?.history : data?.item;
      if (!subject?.trim()) {
        const what = open.context.session ? (data && !data.unavailable ? 'its conversation has no messages yet' : 'its conversation could not be read')
          : open.context.view ? 'its View renders could not be read' : 'the item this note is about could not be read';
        throw new Error('Claude can’t write this note: ' + what + (why ? ' (' + why + ')' : ''));
      }
      kind = open.context.session || open.context.view ? null : subjectKind(data);
      const request = writerRequest(open, data, context.text, { mode: context.job.mode, kind }); open.lastWrite = request;
      const said = (kind === 'call' ? callSaid(data) : contextSaid(open, data)) + (context.text.trim() ? ' and your note’s text' : '');
      say(open, 'Claude is writing a ' + mode + ' note (' + label + ') ' + said + ', ' + sizeSaid(utf8Size(request.system) + utf8Size(request.user)) + ' in all… it usually takes under a minute.');
      const response = await fetch('/api/note-writer', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal: context.signal,
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ schemaVersion: 1, system: request.system, user: request.user, model: settings.model, effort: settings.thinking }) });
      const reply = await response.json().catch(() => null);
      if (!response.ok || reply?.schemaVersion !== 1 || typeof reply.text !== 'string') throw new Error(reply?.error || 'HTTP ' + response.status);
      structured = validNoteParts(reply.note_parts);
      if (structured) {
        // A typed WriterResult: the joined text is the note, exact concatenation, with the parts kept on the pill for
        // Save. No <!-- app-note-parts:v1 --> header, no --- divider and no **Dan's words:** scaffolding is added.
        joined = structured.map(part => part.text).join('');
        composer().annotate(context.pill, {parts: structured, partsText: joined});
        blocks = structured.map(part => part.text);
        done = 'Claude wrote ' + (blocks.length === 1 ? 'one ' + mode + ' block' : blocks.length + ' ' + mode + ' blocks') + ' in ' + Math.max(1, Math.round((Date.now() - started) / 1000)) + ' s (' + label + ', ' + said + ')';
      } else {
        // A legacy plain-text reply still parses and seals exactly as before; any older parts annotation is cleared.
        composer().annotate(context.pill, {parts: null, partsText: null});
        blocks = parseBlocks(reply.text);
        if (!blocks.length) throw new Error('Claude answered with no text');
        if (kind === 'call' && blocks.length > 1) blocks = [blocks.join('\n\n')];
        done = 'Claude wrote ' + (blocks.length === 1 ? 'one ' + mode + ' block' : blocks.length + ' ' + mode + ' blocks') + ' in ' + Math.max(1, Math.round((Date.now() - started) / 1000)) + ' s (' + label + ', ' + said + ')';
      }
      say(open, done + ': check the ones to keep, then OK.');
    } finally { release(); }
    const through = composer().state().pills[context.pill]?.work.find(j => j.id === context.job.id)?.through;
    if (through) {
      if (joined != null) return joined;
      const text = await writerNoteText(blocks, kind), parts = strictParts(text);
      if (parts) composer().annotate(context.pill, {parts, partsText: text});
      return text;
    }
    if (current?.boxId !== open.boxId) throw cancelled();
    return pickBlocks(current, blocks, kind, context, done, mode, structured);
  }
  // @beacon[
  //   id=opc-pane@noteEditorPicker,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=The note writer picker awaits one immutable answer in the running core write job after its provider screen hold is released. OK returns checked sealed text and preserves the existing count and outcome feedback; a typed structured reply keeps the chosen parts' exact concatenation on the pill for Save, and an ordinary strictly-labelled reply annotates the same typed parts over its sealed text (no divider envelope either way). Interactive Cancel Escape or Close synchronously cancels the core write job with words kept and no failed row mark. The picker stores no current text version or parked result.,
  // ]
  function pickBlocks(open, blocks, kind, context, heading, mode, structured = null) {
    const signal = context.signal;
    return new Promise((resolve, reject) => {
      const sheet = el('div', 'opc-note-picker'), list = el('div', 'opc-note-picker-list'), actions = el('div', 'opc-note-picker-actions');
      sheet.setAttribute('role', 'dialog'); sheet.setAttribute('aria-label', 'Claude’s blocks');
      const ticks = blocks.map(text => {
        const row = el('label', 'opc-note-block'), tick = el('input'), body = el('div', 'opc-note-block-text opc-note-md');
        tick.type = 'checkbox'; tick.checked = blocks.length === 1; drawBlock(body, text); row.append(tick, body); list.append(row); return tick;
      });
      const cancel = el('button', 'opc-note-button opc-note-picker-cancel', 'Cancel'), ok = el('button', 'opc-note-button opc-note-picker-ok', 'OK');
      cancel.type = ok.type = 'button'; let ended = false;
      const finish = (text, error) => {
        if (ended) return; ended = true; sheet.remove(); open.picker = null; open.cancelPicker = null; open.acceptPicker = null; signal.removeEventListener('abort', onAbort);
        if (error) reject(error); else resolve(text);
      };
      const dismiss = (fromUser = false) => {
        if (ended) return;
        finish(null, Object.assign(new Error('Claude’s blocks were closed; your note is unchanged.'), { userCanceled: true }));
        if (fromUser) {
          if (composer().state().pills[context.pill]?.work[0]?.id === context.job.id) composer().cancelSend(context.pill);
          if (current === open) say(open, 'Claude’s blocks were closed; your note is unchanged.');
        }
      };
      const onAbort = () => dismiss(false);
      open.cancelPicker = () => dismiss(true);
      const tell = chosen => {
        const what = mode + ' block' + (blocks.length === 1 ? '' : 's');
        if (open.picker === sheet && current === open) say(open, (chosen.length ? 'The note is now ' +
          (chosen.length === blocks.length ? (blocks.length === 1 ? 'Claude’s ' + what : 'all ' + blocks.length + ' of Claude’s ' + what) : chosen.length + ' of Claude’s ' + blocks.length + ' ' + what)
          : 'The note is now empty (no block was checked)') + '. Undo puts back the text from before; nothing is saved until Save.');
      };
      open.acceptPicker = () => {
        if (structured) {
          const text = structured.map(part => part.text).join('');
          composer().annotate(context.pill, {parts: structured, partsText: text}); finish(text); return;
        }
        void writerNoteText(blocks, kind).then(text => {
          const parts = strictParts(text);
          if (parts) composer().annotate(context.pill, {parts, partsText: text});
          finish(text);
        }, error => finish(null, error));
      };
      cancel.addEventListener('click', () => dismiss(true));
      ok.addEventListener('click', () => {
        const chosen = blocks.filter((_, i) => ticks[i].checked);
        if (structured) {
          // A structured reply keeps chosen parts as parts, and their exact concatenation as the text: no divider envelope.
          const chosenParts = structured.filter((_, i) => ticks[i].checked), chosenText = chosenParts.map(part => part.text).join('');
          composer().annotate(context.pill, {parts: chosenParts.length ? chosenParts : null, partsText: chosenParts.length ? chosenText : null});
          tell(chosen); finish(chosenText);
          return;
        }
        void writerNoteText(chosen, kind).then(text => {
          const parts = strictParts(text);
          if (parts) composer().annotate(context.pill, {parts, partsText: text});
          tell(chosen); finish(text);
        }, error => finish(null, error));
      });
      const count = () => { ok.textContent = 'OK · ' + ticks.filter(t => t.checked).length + ' of ' + blocks.length; };
      for (const tick of ticks) tick.addEventListener('change', count);
      count(); actions.append(cancel, ok); sheet.append(el('p', 'opc-note-picker-head', heading + '. Check the ones to keep: OK makes them the note.'), list, actions);
      open.picker = sheet; open.work.append(sheet);
      paint();
      signal.addEventListener('abort', onAbort, { once: true }); if (signal.aborted) onAbort();
    });
  }
  function scope(open, mode) {
    const selection = document.activeElement === open.box || !open.selection ? { start: open.box.selectionStart, end: open.box.selectionEnd } : open.selection;
    return { selectionStart: selection.start, selectionEnd: selection.end, afterBreak: mode === 'break' };
  }
  function flush(open) {
    const c = composer(), s = c.state();
    if (s.stack.at(-1) === open.boxId && s.recorder.mode !== 'off') c.finish({ send: false });
  }
  // @beacon[
  //   id=opc-pane@noteEditorRefine,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Queue manual note Refine in the same pill list as dictated chunks and final structure. Capture the ordinary selection or After --- scope; Cancel uses the existing core job signal. Changed-word results drop with words kept, never park or start an idle structure lane.,
  // ]
  function refine(open, mode = 'whole') {
    const c = composer(), p = shownPill(open); if (!p) return;
    if (['refine', 'chunk'].includes(p.work[0]?.kind)) return c.cancelRefine(p.id);
    open.undoWhat = 'refine'; open.redo = false; open.refineMode = mode;
    flush(open); const out = c.refine(p.id, scope(open, mode));
    if (out.refused) say(open, out.refused, true);
    return out;
  }
  // @beacon[
  //   id=opc-pane@saveNoteEdit,
  //   slice_labels=opc-pane,opc-conversation,opc-composer,
  //   kind=ast,
  //   comment=Save queues this note's captured pill and base through the core and closes the window immediately. Refine-and-Save uses the same continuation; only the existing saver acknowledgement removes its pill and invokes afterSave. Failed or uncertain attempts retain the id and words for explicit retry. No local persistence gate or separate submission settlement.,
  // ]
  function save(open, refineFirst = false, mode = 'whole') {
    const c = composer(), p = shownPill(open); if (!p) return;
    flush(open);
    if (open.afterSave) pillAfterSave.set(p.id, open.afterSave);
    const out = c.send(p.id, { refineFirst, ...scope(open, mode) });
    if (out.refused) say(open, out.refused, true);
    return out;
  }
  function writeNote(open, mode = 'short', through = false) {
    const c = composer(), p = shownPill(open); if (!p) return;
    if (p.phase === 'waiting' && p.work.some(j => j.kind === 'write')) {
      const out = c.cancelSend(p.id); say(open, 'Stopped: Claude’s note was cancelled; your note is unchanged.'); return out;
    }
    open.undoWhat = 'writer'; open.redo = false;
    flush(open);
    if (through && open.afterSave) pillAfterSave.set(p.id, open.afterSave);
    const out = c.write(p.id, { mode, through }); if (out.refused) say(open, out.refused, true); return out;
  }
  // @beacon[
  //   id=opc-pane@noteComposerPaint,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Paint the shared note's controls from its core pill and ownership. Keep the completed writer outcome visible while its block picker awaits selection; format open-window writer failures and lost-reply saves plainly while preserving closed-window RA&S Refine & Save stopped host notices and local-save feedback; hide idle structure-bar and empty local-save chrome.,
  // ]
  function paint() {
    if (!current) return;
    const open = current, c = composer(), s = c.state(), p = shownPill(open);
    if (!s.stack.includes(open.boxId) && s.owner) { close(false); return; }
    // Another tab may own the core before this note has ever had a pill here.
    // Show the fetched saved note read-only; only Take back creates its pill.
    if (!p && !s.owner) { open.box.value = open.noteText; open.box.readOnly = true; }
    open.retained.paint(s);
    const head = p?.work[0], frozen = ['waiting', 'sending'].includes(p?.phase);
    const refining = ['refine', 'chunk'].includes(head?.kind);
    open.refine.textContent = refining && open.refineMode !== 'break' ? 'Cancel Refine' : 'Refine';
    open.after.textContent = refining && open.refineMode === 'break' ? 'Cancel Refine' : 'After ---';
    open.undo.hidden = p?.undo == null; open.undo.disabled = frozen || !s.owner || p?.undo == null;
    open.undo.textContent = open.redo ? 'Redo' : 'Undo'; open.ras.disabled = frozen || !s.owner;
    open.refine.disabled = open.after.disabled = frozen || !s.owner; open.saveButton.disabled = frozen || !s.owner;
    open.deleteButton.disabled = frozen || !s.owner;
    if (open.write) {
      for (const [button, mode] of [[open.write, 'short'], [open.writeFull, 'full']]) {
        button.textContent = !open.picker && head?.kind === 'write' && head.mode === mode ? 'Stop Claude' : WRITER_MODES[mode];
        button.disabled = !s.owner || !!open.picker || frozen && !(head?.kind === 'write' && head.mode === mode);
      }
      open.writerChip.disabled = head?.kind === 'write';
    }
    if (p?.note) {
      let text;
      if (p.note.startsWith('Refine cancelled;')) text = 'Refine cancelled; your note is unchanged.';
      else if (p.note.startsWith('The reply did not arrive:')) text = p.note;
      else if (p.note.startsWith('The note writer failed: ')) {
        const why = p.note.slice('The note writer failed: '.length).replace(/ · words kept\.$/, '');
        text = why.startsWith('Claude can’t write this note:') ? why + ' · your note is unchanged.'
          : why.startsWith('Claude couldn’t write the note:') ? (/your note is unchanged\.$/.test(why) ? why : why + ' · your note is unchanged.')
          : 'Claude couldn’t write the note: ' + why + ' · your note is unchanged.';
      } else text = c.status(p.id).replace(/^(Refine failed:.*) · words kept\.$/, '$1 · your note is unchanged.');
      say(open, text, true);
    }
    else if (p?.work.length && !open.picker) say(open, c.status(p.id));
    const list = boxPills(open.boxId), waiting = list.some(x => x.phase === 'waiting'), failed = list.some(x => x.phase === 'failed');
    if (open.structureBar) open.structureBar.hidden = !waiting && !failed && !p?.work.length && !p?.note && p?.undo == null;
    open.local.textContent = c.storageError() ? 'not kept locally' : '';
    open.local.hidden = !open.local.textContent;
    open.takeBack.hidden = s.owner;
    const micTitle = open.microphone.title ?? '';
    const micBase = micTitle === open.micTitled ? open.micBaseTitle : micTitle;
    open.micBaseTitle = micBase; open.micTitled = micBase + ' · ElevenLabs Scribe';
    open.microphone.title = open.micTitled;
    count(open);
    opcRefineCore.thinkingWarning(refineSettings().thinking, open.refine, open.after, open.ras, ...open.rasChoices);
    if (open.write) {
      const settings = writerSettings();
      opcRefineCore.thinkingWarning(settings.thinking, open.write, open.writeFull, ...open.writeThen);
      open.writerChip.textContent = writerLabel(settings) + ' ⚙';
    }
  }
  function observe(s) {
    for (const [boxId, open] of descriptors) {
      const list = boxPills(boxId), pending = list.find(p => p.phase === 'waiting' || p.phase === 'sending');
      const failed = list.find(p => p.phase === 'failed' || !p.work.length && p.note);
      if (pending) { announced.delete(pending.id); mark(open.key, 'pending', pending.id); }
      else if (failed && current?.boxId !== boxId) {
        mark(open.key, 'failed', failed.id);
        if (announced.get(failed.id) !== failed.note) {
          const kept = failed.note.includes('words kept') ? failed.note : failed.note + ' · words kept.';
          const prefix = failed.note.startsWith('Refine failed:') ? 'Refine & Save stopped · ' : '';
          announced.set(failed.id, failed.note); notify(prefix + open.name + ': ' + kept + ' Open the note to save it again.', { error: true });
        }
      } else if (current?.boxId === boxId) { if (statuses.get(open.key)?.status !== 'done') mark(open.key, '', null); }
      else if (statuses.get(open.key)?.status === 'pending') mark(open.key, '', null);
      const recent = s.recent.find(r => r.box === boxId);
      if (!pending && !failed && recent && announced.get(boxId) !== recent.id) {
        announced.set(boxId, recent.id); mark(open.key, 'done', recent.id);
        setTimeout(() => { if (statuses.get(open.key)?.token === recent.id) mark(open.key, '', null); }, DONE_MS);
      }
    }
  }
  function noteStatus(key) {
    const list = boxPills('note:' + key);
    if (list.some(p => p.phase === 'waiting' || p.phase === 'sending')) return 'pending';
    if (current?.key !== key && list.some(p => p.phase === 'failed' || !p.work.length && p.note)) return 'failed';
    return statuses.get(key)?.status || '';
  }
  // @beacon[
  //   id=opc-pane@opcNoteEditor.open,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Open any shared note host over its core pill and original base on both devices. A previously unseen note remains readable without claiming another tab's core; explicit Take back opens it on the latest snapshot. Save and RA&S close at admission; rows derive pending or failed status from core work through a realm-lifetime subscription. Retained operations stay selectable after reopen and late acknowledgement leaves later words alone. Cancel discards changed edits into the one bin without a question; confirmed Delete uses empty Save with Undo. Only the new snapshot restores words, never old edit records.,
  // ]
  function open(args = {}) {
    const { title = 'Note', subtitle = '', text = '', key = null, context = null, message = null, save: saver, afterSave = null, base } = args;
    if (typeof saver !== 'function' || !document.body) return false;
    if (current) close();
    const noteContext = typeof context?.item === 'string' && context.item.startsWith('item:') ? { item: context.item, ...(context.call === true ? { call: true } : {}) }
      : typeof context?.session === 'string' && context.session.startsWith('session:') ? { session: context.session, title: typeof context.title === 'string' ? context.title : '' } : viewContext(context?.view);
    const c = composer(), boxId = 'note:' + (key || 'anonymous-' + ++serial), saved = String(text ?? '');
    c.openBox(boxId, 'note', { key, title: String(title) }, String(title));
    const pill = c.state().pills[c.state().shown[boxId]];
    if (pill && (!pill.meta || !Object.hasOwn(pill.meta, 'base'))) {
      c.type(pill.id, saved); c.annotate(pill.id, { base: typeof base === 'string' ? base : saved });
    }
    const layer = el('div', 'opc-note-editor'), panel = el('div', 'opc-note-panel'), work = noteContext?.item && !config.sheet ? el('div', 'opc-note-work') : panel;
    layer.dataset.layout = config.sheet ? 'sheet' : 'panel'; layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', String(title));
    const button = (label, cls, action) => {
      const b = el('button', 'opc-note-button ' + cls, label); b.type = 'button';
      b.addEventListener('pointerdown', event => event.preventDefault()); if (action) b.addEventListener('click', action); return b;
    };
    const top = el('div', 'opc-note-top'), counter = el('span', 'opc-note-count'), shut = button('✕', 'opc-note-close', () => close());
    shut.title = 'Close without saving; your words stay in the composer';
    top.append(el('h2', 'opc-note-title', String(title)), counter, shut); work.append(top);
    if (subtitle) work.append(el('p', 'opc-note-where', String(subtitle)));
    const box = el('textarea', 'opc-note-text'); box.maxLength = LIMIT; box.spellcheck = true;
    box.setAttribute('autocapitalize', 'sentences'); box.setAttribute('aria-label', 'Note'); box.placeholder = 'Why this matters, for later: as many lines as you like.';
    const shown = noteContext?.item ? messageView({ key: noteContext.item, ref: message?.ref, text: message?.text, excerpt: message?.excerpt, box }) : null;
    if (shown) { layer.dataset.message = 'true'; panel.dataset.message = 'small'; panel.append(shown.node); if (work !== panel) panel.append(work); }
    const status = el('div', 'opc-note-status'), local = el('small', 'opc-note-local'); status.setAttribute('role', 'status'); local.setAttribute('role', 'status');
    const ownerStatus = el('p', 'opc-composer-owner'), takeBack = button('Take back', 'opc-composer-take-back', () => {
      c.takeBack();
      if (!current) open(args);
    });
    const state = { key, boxId, noteText: saved, name: String(title) + (noteContext?.item && subtitle ? ' (' + subtitle + ')' : ''), context: noteContext, saver,
      afterSave: typeof afterSave === 'function' ? afterSave : null, box, layer, work, status, local, count: counter, shown, selection: null, opener: activeControl(), picker: null };
    let write = null, writeFull = null, writerChip = null, writerPanel = null, paintWriterChoice = null;
    if (noteContext) {
      const row = el('div', 'opc-note-writer');
      write = button('✍️ Short', 'opc-note-write', () => writeNote(state, 'short'));
      writeFull = button('✍️ Full', 'opc-note-write-full', () => writeNote(state, 'full'));
      for (const [b, mode] of [[write, 'SHORT blocks: each one the topic and the one fact that places it, about a quarter of what it summarizes.'], [writeFull, 'FULL blocks: each one a summary that keeps the detail, names, numbers and next steps.']]) {
        b.title = 'Claude writes this note for you, on your Claude subscription, as ' + mode + ' It reads ' +
          (noteContext.call ? 'the tool call, its input and its output, and answers with one block, which you keep with OK.'
            : (noteContext.item ? 'the item and its conversation' : noteContext.view ? 'the renders of this View root and of every handle opened from it' : 'this session’s conversation') +
              ' and answers with one or more blocks by topic, and you check the ones to keep.') +
          ' Text already in the note is read as a hint, an instruction or your own words.';
      }
      writerChip = button(writerLabel(writerSettings()) + ' ⚙', 'opc-note-writer-chip'); writerPanel = el('div', 'opc-note-writer-settings'); writerPanel.hidden = true;
      const catalogStatus = el('span', 'opc-note-writer-catalog');
      const catalogRetry = button('Retry', 'opc-note-writer-retry', () => { void globalThis.opcModelDescriptors.retry(); });
      const catalogRow = el('div', 'opc-note-writer-catalog-row');
      catalogRow.append(catalogStatus, catalogRetry); writerPanel.append(catalogRow);
      const writerSelects = {};
      for (const name of ['model', 'thinking']) {
        const label = el('label', '', name + ' '), select = el('select', 'opc-note-writer-' + name);
        select.addEventListener('change', () => {
          if (!select.value) return; // the placeholder is not a choice
          try { store()?.setItem(WRITER_KEYS[name], select.value); } catch (_) {}
          opcRefineCore.thinkingChanged();
        });
        label.append(select); writerPanel.append(label); writerSelects[name] = select;
      }
      // Repopulate from the live catalog; an explicit saved choice stays selectable while the catalog
      // is loading or failed, and the empty case says which metadata is missing instead of guessing.
      paintWriterChoice = () => {
        const settings = writerSettings();
        const descriptor = globalThis.opcModelDescriptors?.state;
        catalogRow.hidden = descriptor?.status === 'ready';
        catalogStatus.textContent = descriptor?.status === 'loading' ? 'Loading model catalog…'
          : 'Model catalog unavailable (' + (descriptor?.error || '/api/app/metadata') + ') · saved writer choices remain usable. ';
        catalogRetry.hidden = descriptor?.status === 'loading';
        writerChip.textContent = writerLabel(settings) + ' ⚙';
        for (const [name, choices] of [['model', writerModelChoices()], ['thinking', writerThinkingChoices()]]) {
          const select = writerSelects[name], saved = settings[name], list = choices.slice();
          if (saved && !list.some(([value]) => value === saved)) list.push([saved, saved]);
          select.replaceChildren();
          if (!list.length) {
            const missing = el('option', '', name === 'model' ? 'Model catalog unavailable' : 'Thinking levels unavailable');
            missing.value = ''; missing.disabled = true; select.append(missing);
          } else if (!saved) {
            const choose = el('option', '', 'Choose…'); choose.value = ''; select.append(choose);
          }
          for (const [value, text] of list) { const option = el('option', '', text); option.value = value; select.append(option); }
          select.value = saved || '';
        }
      };
      paintWriterChoice();
      writerChip.addEventListener('click', () => { writerPanel.hidden = !writerPanel.hidden; if (!writerPanel.hidden) paintWriterChoice(); writerChip.setAttribute('aria-expanded', String(!writerPanel.hidden)); });
      row.append(write, writeFull, writerChip, writerPanel); work.append(row);
      state.paintWriterChoice = paintWriterChoice;
    }
    const actions = el('div', 'opc-note-actions'), tools = el('span', 'opc-note-tools'), end = el('span', 'opc-note-end');
    const controls = opcComposerView.controls(document, { finishSend: true, finishLabel: 'Save note' });
    const refineButton = button('Refine', 'opc-note-refine', () => refine(state));
    const after = button('After ---', 'opc-note-after', () => refine(state, 'break'));
    refineButton.title = 'Clean up the selection, or the whole note, with your Refine settings' +
      (noteContext?.item ? ' and, as context, the item this note is about and its own conversation'
        : noteContext?.session ? ' and, as context, this session’s whole conversation' : ' (no conversation context)');
    after.title = 'Clean up the selection, else the text after the last break line (---, ... or …), else the whole note';
    const undo = button('Undo', 'opc-note-undo', () => {
      const out = c.undo(shownPill(state)?.id); if (out.refused) return say(state, out.refused, true);
      state.redo = !state.redo; paint();
      say(state, state.redo ? 'The text from before ' + (state.undoWhat === 'writer' ? 'Claude’s note' : 'Refine') + ' is back; Redo brings the result back.'
        : state.undoWhat === 'writer' ? 'Claude’s blocks are back.' : 'The refined text is back.');
    });
    const cancel = button('Cancel', 'opc-note-cancel', () => {
      const p = shownPill(state);
      if (p?.phase === 'waiting') c.cancelSend(p.id);
      if (p && p.text !== state.noteText) c.dispatch({ type: 'delete', pill: p.id, confirmed: true });
      close();
    });
    const deleteButton = button('Delete note', 'opc-note-delete', () => {
      if (current !== state || deleteButton.hidden || deleteButton.disabled) return;
      if (!globalThis.confirm('Delete this note?')) return;
      const p = shownPill(state); if (!p) return;
      flush(state);
      if (state.afterSave) pillAfterSave.set(p.id, state.afterSave);
      const out = c.send(p.id, { empty: true }); if (out.refused) say(state, out.refused, true);
    });
    deleteButton.hidden = !saved.trim();
    const ras = button('RA&S', 'opc-note-ras'), rasMenu = el('span', 'opc-note-ras-menu'), rasSlot = el('span', 'opc-note-ras-slot');
    rasMenu.hidden = true; ras.setAttribute('aria-haspopup', 'menu'); ras.setAttribute('aria-expanded', 'false');
    ras.setAttribute('aria-label', 'Refine or After ---, then Save');
    rasMenu.setAttribute('role', 'menu'); rasMenu.setAttribute('aria-label', 'Refine or After ---, then Save');
    const menu = show => { rasMenu.hidden = !show; ras.setAttribute('aria-expanded', String(!!show)); };
    ras.addEventListener('click', () => menu(rasMenu.hidden));
    const rasChoices = [['whole', 'Refine, then Save'], ['break', 'After ---, then Save']].map(([mode, text]) => {
      const hint = mode === 'whole' ? 'The selection, else the whole note' : 'The text after the last break line (---, ... or …), else the whole note';
      const b = button(text, 'opc-note-ras-choice opc-note-ras-' + (mode === 'whole' ? 'refine' : 'break'), () => { menu(false); save(state, true, mode); });
      b.setAttribute('role', 'menuitem'); b.title = text + ': ' + hint; b.append(el('small', '', hint)); rasMenu.append(b); return b;
    });
    const writeThen = !noteContext ? [] : ['full', 'short'].map(mode => {
      const hint = mode === 'full' ? 'Every block Claude writes, full, becomes the note: no picking' : 'The same, with short blocks';
      const b = button(WRITER_MODES[mode] + ', then Save', 'opc-note-ras-choice opc-note-ras-write opc-note-ras-write-' + mode, () => { menu(false); writeNote(state, mode, true); });
      b.setAttribute('role', 'menuitem'); b.title = WRITER_MODES[mode] + ', then Save: ' + hint;
      b.append(el('small', '', hint)); rasMenu.append(b); return b;
    });
    rasSlot.append(rasMenu, ras);
    const saveButton = button('Save', 'opc-note-save', () => save(state)), restore = button('Restore', 'opc-note-restore');
    const structureNode = el('div', 'opc-structure-bar'), structureText = el('span', 'opc-structure-text');
    const structureCancel = button('✕ Cancel save', 'opc-structure-cancel', () => {
      const p = boxPills(boxId).find(p => p.phase === 'waiting'); if (p) c.cancelSend(p.id);
    });
    structureNode.append(structureText, structureCancel);
    tools.append(controls.node, refineButton, after, undo, restore); end.append(cancel, rasSlot, saveButton); actions.append(tools, deleteButton, end);
    const retained = retainedPills(c, boxId), entry = textEntry(box); work.append(retained.node, entry.node, structureNode, ownerStatus, takeBack, local, status, actions); layer.append(panel);
    Object.assign(state, { retained, entry, structureBar: structureNode, takeBack, microphone: controls.microphone, refine: refineButton, after, undo, ras, rasChoices, saveButton, deleteButton, write, writeFull, writeThen, writerChip, writerPanel });
    state.onKey = event => {
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation(); if (state.picker) state.cancelPicker?.(); else if (!rasMenu.hidden) menu(false); else close();
      } else if ((event.key === 'Enter' && (event.ctrlKey || event.metaKey)) || event.key === 'F11' && event.shiftKey || event.key === 'F4' && !event.ctrlKey && !event.altKey) {
        event.preventDefault(); event.stopPropagation(); save(state);
      } else if (refineKey(event)) { event.preventDefault(); event.stopPropagation(); refineButton.click(); }
    };
    layer.addEventListener('pointerdown', event => { if (!rasMenu.hidden && !rasSlot.contains(event.target)) menu(false); }, true);
    for (const type of ['select', 'keyup', 'pointerup', 'focus']) box.addEventListener(type, () => {
      if (document.activeElement === box) state.selection = { start: box.selectionStart, end: box.selectionEnd };
    });
    state.onSelection = () => { if (document.activeElement === box) state.selection = { start: box.selectionStart, end: box.selectionEnd }; };
    document.addEventListener('selectionchange', state.onSelection); window.addEventListener('keydown', state.onKey, true);
    current = state; descriptors.set(boxId, state); register(state);
    if (statuses.get(key)?.status === 'failed') mark(key, '', null);
    state.binding = { composer: c, box: boxId, textarea: box, ...controls, restoreButton: restore, cancelSend: structureCancel, ownerStatus,
      status: structureText, resized: () => count(state), notice: (text, error) => say(state, text, error) };
    state.mount = opcComposerView.mount(state.binding);
    if (!subscribed) { subscribed = true; unobserve = c.subscribe(observe); }
    state.unwatch = c.subscribe(paint);
    if (paintWriterChoice) {
      try {
        const off = globalThis.opcModelDescriptors?.subscribe?.(() => { if (current === state) { paintWriterChoice(); paint(); } });
        if (typeof off === 'function') state.unwatchCatalog = off;
      } catch (_) {}
    }
    document.body.classList.add('opc-note-open'); document.body.append(layer);
    try { box.focus({ preventScroll: true }); box.setSelectionRange(box.value.length, box.value.length); } catch (_) {}
    box.scrollTop = box.scrollHeight; return true;
  }
  function activeControl() {
    let active = document.activeElement;
    try { while (active?.contentDocument?.activeElement) active = active.contentDocument.activeElement; } catch (_) {}
    return active;
  }
  function close(closeBox = true) {
    const open = current; if (!open) return false;
    current = null;
    const through = boxPills(open.boxId).some(p => p.work.some(j => j.kind === 'write' && j.through));
    if (through) open.acceptPicker?.();
    else {
      open.cancelPicker?.();
      const writing = boxPills(open.boxId).find(p => p.phase === 'waiting' && p.work.some(j => j.kind === 'write'));
      if (writing) composer().cancelSend(writing.id);
    }
    if (closeBox !== false) composer().closeBox(open.boxId);
    open.unwatch?.(); open.unwatchCatalog?.(); open.mount?.destroy(); open.shown?.abort(); open.entry.abort(); open.box.value = '';
    window.removeEventListener('keydown', open.onKey, true); document.removeEventListener('selectionchange', open.onSelection);
    open.layer.remove();
    if (!document.querySelector('.opc-note-editor')) document.body.classList.remove('opc-note-open');
    if (open.opener?.isConnected && open.opener.tagName === 'BUTTON') try { open.opener.focus({ preventScroll: true }); } catch (_) {}
    return true;
  }
  if (globalThis.addEventListener) liftTaps(event =>
    current && config.sheet && keyboardUp(current.box) && current.layer.contains(event.target) ? event.target.closest?.('.opc-msg-grow') : null);
  // A closed window still observes background work, but a removed document must
  // not leave that observer attached to the parent composer's live publisher.
  globalThis.addEventListener?.('pagehide', () => {
    unobserve?.(); unobserve = null; subscribed = false;
    current?.unwatch?.(); current?.mount?.destroy();
    if (current) { current.unwatch = null; current.mount = null; }
  });
  globalThis.addEventListener?.('pageshow', event => {
    if (!event.persisted) return;
    if (descriptors.size && !subscribed) { subscribed = true; unobserve = composer().subscribe(observe); }
    if (current && !current.mount) {
      current.mount = opcComposerView.mount(current.binding);
      current.unwatch = composer().subscribe(paint);
    }
  });
  globalThis.opcRefineCore?.watchThinkingWarning(() => { if (current) paint(); });
  globalThis.opcNoteEditor = Object.freeze({
    open, close, isOpen: () => !!current,
    configure({ sheet, setup, awake, notify } = {}) {
      if (typeof sheet === 'boolean') config.sheet = sheet; if (typeof setup === 'string' && setup) config.setup = setup;
      if (typeof awake === 'function') config.awake = awake; if (typeof notify === 'function') config.notify = notify;
    },
    pending: () => Object.values(composer().state().boxes).filter(b => b.kind === 'note' && boxPills(b.id).some(p => p.phase === 'waiting' || p.phase === 'sending')).map(b => b.to?.key).filter(key => typeof key === 'string' && key),
    status: noteStatus,
    subscribe(fn) { if (typeof fn !== 'function') return () => {}; watchers.add(fn); return () => watchers.delete(fn); },
    engine: Object.freeze({ refineSettings, refineParts, noteConversation, contextSaid, writerSettings, writerLabel, writerRequest, parseBlocks,
      subjectKind, callParts, callSaid, sizeSaid, utf8Size, drawBlock, notify, holdAwake, messageView, textEntry, keyboardUp, liftTaps, refineKey, spent, retainedPills,
      writerNoteText, sealNoteBody, strictNoteParts, notePartBlocks, notePartLabel, notePartsHeader, notePartsEnvelope, notePartsDigest }),
    text: () => current?.box.value ?? null, request: () => current?.lastRequest ?? null,
    structureRequest: () => current?.lastStructureRequest ?? null, writeRequest: () => current?.lastWrite ?? null,
    blocks: parseBlocks,
    noteParts: Object.freeze({ labels: NOTE_WRITER_LABEL_LINES, strict: strictNoteParts, blocks: notePartBlocks, header: notePartsHeader,
      envelope: notePartsEnvelope, digest: notePartsDigest, seal: sealNoteBody, join: writerNoteText, parts: strictParts }),
  });
})();
