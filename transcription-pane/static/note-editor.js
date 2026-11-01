/* The Edit Note window: one multi-line editor for a session's note and a starred (or unstarred) tool call's or message's
 * note alike, opened with opcNoteEditor.open({title, subtitle, text, key, save}). Over the whole visible screen on the
 * phone (/m: the --m-viewport-top / --m-viewport-height that m.js keeps on the keyboard's edge, as the ★ sheet and the
 * maximized text box use), a large panel on the desktop. It is created on document.body when it opens and removed when
 * it closes, so nothing is ever left hidden over the page, and no list redraw (the Programs tree, the ★ list's
 * paintList) can reach the text. The phone's Programs frame opens it here, in /m, through its parent.
 *
 * Unsaved text stays on this device (localStorage, one entry per note key) until Save or Cancel: Escape, a reload or a
 * closed page keeps it, and the next open offers it back. Save calls the caller's save(text) (a session note posts
 * /api/session-notes, a starred item's /api/item-stars); a failure keeps the window open with the text and says why.
 * Refine cleans the note (the selection, or the whole note; After --- the part after the last --- line) with this
 * browser's Refine settings and prompts (opcRefineCore) and, as read-only context, for a starred item's note (open's
 * context.item) the item and its own conversation, for a session's note (context.session) that session's whole
 * conversation, with Cancel while it runs and one Undo.
 */
(() => {
  'use strict';
  const DRAFTS = 'opc_note_draft_v1:', LIMIT = 16000;
  const DEFAULT_MODELS = { anthropic: 'claude-opus-5-5', openrouter: 'anthropic/claude-opus-5.5', deepinfra: 'zai-org/GLM-5.2' };
  // sheet: the phone's whole-screen layout (m.js configures it); setup: where this page enters the Refine key.
  const config = { sheet: false, setup: 'the editor’s ⚙ Refine settings (desktop)' };
  let current = null;  // the one open window

  function store() { try { return globalThis.localStorage || null; } catch (_) { return null; } }
  function setting(key, fallback = null) { try { const v = store()?.getItem(key); return v === null || v === undefined ? fallback : v; } catch (_) { return fallback; } }
  function readDraft(key) {
    if (!key) return null;
    try { const d = JSON.parse(store()?.getItem(DRAFTS + key) || 'null'); return d && typeof d.text === 'string' ? d : null; } catch (_) { return null; }
  }
  function writeDraft(open) {
    if (!open.key) return;
    if (open.box.value === open.saved) { clearDraft(open.key); return; }
    try { store()?.setItem(DRAFTS + open.key, JSON.stringify({ text: open.box.value, base: open.saved, at: Date.now() })); }
    catch (_) { /* storage full or refused: the window still holds the text */ }
  }
  // A storage without removeItem still forgets: an empty entry reads as no unsaved text.
  function clearDraft(key) {
    if (!key) return;
    try { store().removeItem(DRAFTS + key); } catch (_) { try { store()?.setItem(DRAFTS + key, 'null'); } catch (__) { /* nothing kept */ } }
  }
  function clock(ms) { return new Date(ms).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); }

  // ---- Refine's settings, prompts and dictionary, read fresh at each tap: the desktop editor's own (app.js
  // opcRefineSettings, as Read Aloud uses them), else this browser's saved ones (the phone's rule).
  function refineSettings() {
    for (const w of [globalThis, globalThis.parent]) {
      try { const s = w?.opcRefineSettings?.(); if (s && typeof s.provider === 'string') return s; } catch (_) { /* another origin */ }
    }
    const saved = setting('refine_provider', 'anthropic'), p = Object.hasOwn(DEFAULT_MODELS, saved) ? saved : 'anthropic';
    let model = setting('refine_' + p + '_model');
    if (!model || !model.trim()) {
      try { const list = JSON.parse(setting('refine_' + p + '_models_list', '[]')); model = Array.isArray(list) && typeof list[0] === 'string' && list[0].trim() ? list[0] : DEFAULT_MODELS[p]; }
      catch (_) { model = DEFAULT_MODELS[p]; }
    }
    return { provider: p, model, apiKey: (setting('refine_' + p + '_api_key', '') || '').trim(), thinking: setting('refine_think_level', 'medium'), outputTokens: null,
      historyMode: setting('refine_history_mode', 'whole') === 'budgeted' ? 'budgeted' : 'whole', budgetKb: 50 };
  }
  // A starred item's note: the item and its own conversation (never the current Manager's); a session's note: that
  // session's whole conversation. Read once per window through GET /api/item-stars/note-context (key item:… or
  // session:…) with this browser's Refine context choice (whole or budgeted, the one budget); the server cuts a long item
  // head and tail. Rejects with why; Refine then goes on without it and says so.
  async function noteConversation(open, settings, signal) {
    const mode = settings.historyMode === 'budgeted' ? 'budgeted' : 'whole';
    const budget = Math.max(5, Math.min(400, Number(settings.budgetKb) || 50)) * 1024, ask = mode + ':' + budget;
    if (open.conversation?.ask === ask) return open.conversation.data;
    const query = new URLSearchParams({ key: open.context.item || open.context.session, historyMode: mode, budgetBytes: String(budget) });
    const response = await fetch('/api/item-stars/note-context?' + query, { cache: 'no-store', credentials: 'same-origin', signal });
    let data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    if (!response.ok || data?.schemaVersion !== 1) throw new Error(data?.error || (response.status === 404 ? 'this pane server is older' : 'HTTP ' + response.status));
    open.conversation = { ask, data };
    return data;
  }
  // What went with the note, for the status line: "with 32 KB of its conversation", "with the noted item (conversation
  // unavailable)", "(conversation unavailable)" (a session's note: its conversation, or unavailable); a note opened with
  // no context says "(no conversation context)".
  function contextSaid(open, data) {
    if (!open.context) return '(no conversation context)';
    const bytes = (data?.historyBytes || 0) + (data?.afterBytes || 0), size = bytes < 1024 ? bytes + ' bytes' : Math.round(bytes / 1024) + ' KB';
    if ((data?.item || open.context.session) && bytes) return 'with ' + size + ' of its conversation';
    if (open.context.session && data && !data.unavailable) return '(its conversation has no messages yet)';
    return data?.item ? 'with the noted item (conversation unavailable)' : '(conversation unavailable)';
  }
  function refineParts() {
    const part = (key, def, required) => { const saved = setting(key); return saved === null || (required && !saved.includes(required)) ? def : saved; };
    return { system: part('refine_system_prompt', REFINE_DEFAULT_SYSTEM_PROMPT), context: part('refine_context_preamble', REFINE_DEFAULT_CONTEXT_PREAMBLE, '{{context}}'),
      transcription: part('refine_transcription_preamble', REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE, '{{transcription}}'), finalfence: part('refine_final_fence', REFINE_DEFAULT_FINAL_FENCE) };
  }
  function dictionary() {
    try { const terms = JSON.parse(setting('refine_dictionary', '[]')); return Array.isArray(terms) ? terms.filter(t => typeof t === 'string') : []; } catch (_) { return []; }
  }

  function say(open, text, error = false, extra = '') {
    open.status.textContent = text; open.status.dataset.error = String(!!error);
    if (extra) { const warn = document.createElement('span'); warn.className = 'opc-note-warn'; warn.textContent = extra; open.status.append(warn); }
  }
  function count(open) {
    const n = open.box.value.length;
    open.count.textContent = n > LIMIT - 1000 ? n.toLocaleString() + ' / ' + LIMIT.toLocaleString() : '';
  }
  // The box's selection, kept as it changes: an iOS button tap can drop it before the click.
  function selection(open) {
    const box = open.box;
    return document.activeElement === box || !open.selection ? { start: box.selectionStart, end: box.selectionEnd } : open.selection;
  }
  function remember(open) { if (document.activeElement === open.box) open.selection = { start: open.box.selectionStart, end: open.box.selectionEnd }; }
  function paintButtons(open) {
    const running = !!open.run, busy = running || open.saving;
    for (const [button, mode, label] of [[open.refine, 'whole', 'Refine'], [open.after, 'break', 'After ---']]) {
      button.textContent = running && open.run.mode === mode ? 'Cancel Refine' : label;
      button.disabled = open.saving || (running && open.run.mode !== mode);
    }
    open.undo.hidden = !open.undoState || running;
    open.undo.textContent = open.undoState?.redo ? 'Redo' : 'Undo';
    open.saveButton.disabled = busy; open.box.readOnly = busy;
  }

  // @beacon[
  //   id=opc-pane@noteEditorRefine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Refine inside the Edit Note window: the passage by opcRefineCore.passage (the selection, else the whole note; After --- the part after the last --- line); first its context (noteConversation: /api/item-stars/note-context): for a starred item's note the item and its OWN conversation (the history before it by this browser's Refine context choice, the item cut head and tail, a little of what followed), for a session's note that session's whole conversation (the main Refine's own history choice and budget, user and assistant prose only); then opcRefineCore.buildRequest with this browser's saved Refine prompts and dictionary, that history in the chat-history part, and noteContext's fixed note wrappers (the noted item, the chat after it, NOTE MODE, the note before/after the selection), then callWithRetry with the saved provider, model, key and thinking (a session's note caches per session, as the main Refine per target). The status line says what went ("with 32 KB of its conversation", "(conversation unavailable)": a failed read falls back to the note alone, as before). The box is read-only while it runs, the pressed button reads Cancel Refine (cancelling the read too), and the result replaces only that passage; Undo (then Redo) swaps back once. No key: says plainly that Refine is not set up here and where the key goes; the note is never changed by a failure. No Send exists here.,
  // ]
  async function refine(open, mode) {
    if (open.run) { open.run.controller.abort(); return 'cancelled'; }
    const core = globalThis.opcRefineCore;
    if (!core?.buildRequest || !core.callWithRetry || !core.passage) { say(open, 'Refine is not available on this page; your note is unchanged.', true); return 'refused'; }
    const settings = refineSettings();
    if (!settings.apiKey) {
      say(open, 'Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '. Your note is unchanged.', true);
      return 'refused';
    }
    const { start: from, end: to } = selection(open), passage = core.passage(open.box.value, from, to, mode === 'break');
    const { original, usingSelection, start, end, transcription } = passage;
    if (!original.trim()) { say(open, 'Nothing to Refine yet.'); return 'refused'; }
    if (!transcription.trim()) { say(open, passage.sinceBreak ? 'Nothing after the last ---; your note is unchanged.' : 'The selection is empty; your note is unchanged.'); return 'refused'; }
    const controller = new AbortController(), thinking = core.THINK_LEVELS?.includes(settings.thinking) ? settings.thinking : 'medium';
    open.run = { controller, mode }; paintButtons(open);
    const what = passage.sinceBreak ? 'the part after the last ---' : usingSelection ? 'the selection' : 'the whole note';
    try {
      let data = null;
      if (open.context) {
        say(open, 'Refining ' + what + '… reading its conversation');
        try { data = await noteConversation(open, settings, controller.signal); }
        catch (e) { if (controller.signal.aborted) throw e; data = null; }
        if (current !== open) return 'closed';
      }
      const said = contextSaid(open, data), session = open.context?.session || null, history = data?.history || '';
      say(open, 'Refining ' + what + '… ' + said);
      const note = !core.noteContext ? {} : session
        ? core.noteContext({ kind: 'session', shown: !!history.trim(), title: open.context.title })
        : core.noteContext({ item: data?.item || '', after: data?.after || '', kind: open.context?.item ? 'item' : 'session' });
      const request = core.buildRequest({ transcription, parts: refineParts(), history, historyBoundaries: data?.historyBoundaries,
        dictionaryTerms: dictionary(), draftBefore: usingSelection ? original.slice(0, start) : '', draftAfter: usingSelection ? original.slice(end) : '', ...note });
      open.lastRequest = request;  // for checks: exactly what went
      const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey, thinking,
        ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
        system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true, cacheKey: session && history ? 'note:' + session : 'note',
        signal: controller.signal });
      if (current !== open) return 'closed';
      if (controller.signal.aborted) throw Object.assign(new Error('Refine canceled.'), { userCanceled: true });
      const cleaned = String(result.text).replace(/\s+$/, ''), next = original.slice(0, start) + cleaned + original.slice(end);
      open.undoState = { before: original, redo: false };
      open.box.value = next; writeDraft(open); count(open);
      if (end === original.length || passage.sinceBreak) open.box.setSelectionRange(next.length, next.length);
      else open.box.setSelectionRange(start, start + cleaned.length);
      open.selection = null;
      say(open, 'Refined ' + what + ' ' + (said.startsWith('(') ? said : '(' + said + ')') + '. Undo puts back the text from before; nothing is saved until Save.',
        false, core.thinkingReminder?.(thinking) || '');
      return 'applied';
    } catch (e) {
      if (current !== open) return 'closed';
      if (controller.signal.aborted || e.userCanceled) { say(open, 'Refine cancelled; your note is unchanged.'); return 'cancelled'; }
      say(open, 'Refine failed: ' + (e.message || 'unknown error') + ' · your note is unchanged.', true);
      return 'failed';
    } finally {
      if (open.run?.controller === controller) open.run = null;
      if (current === open) paintButtons(open);
    }
  }
  function undo(open) {
    const u = open.undoState;
    if (!u || open.run) return;
    if (u.redo) { open.box.value = u.after; u.redo = false; } else { u.after = open.box.value; open.box.value = u.before; u.redo = true; }
    writeDraft(open); count(open); paintButtons(open);
    say(open, u.redo ? 'The text from before Refine is back; Redo brings the refined text back.' : 'The refined text is back.');
  }

  async function save(open) {
    if (open.saving || open.run) return false;
    open.saving = true; paintButtons(open); say(open, 'Saving…');
    try {
      const ok = await open.saver(open.box.value);
      if (ok === false) throw new Error('not saved');
      if (current !== open) return true;
      clearDraft(open.key); close();
      return true;
    } catch (e) {
      if (current === open) say(open, 'Not saved: ' + (e?.message || 'unknown error') + ' · your text is kept here.', true);
      return false;
    } finally {
      open.saving = false;
      if (current === open) paintButtons(open);
    }
  }

  // @beacon[
  //   id=opc-pane@opcNoteEditor.open,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the one Edit Note window on document.body (any open one closes first, its unsaved text kept), context.item (a starred item's key) giving its Refine the item's own conversation, context.session (a session's key, with context.title its row name) that session's whole conversation: title and where, a multi-line box with the note (or this device's unsaved text for that key, said so), Refine · After --- · Undo, Cancel and Save; focus goes into the box at once so the phone's keyboard comes up. Phone (configure sheet): the whole visible screen above the keyboard; desktop: a large panel. Escape is heard first (window capture, before the page's own Escape) and closes it keeping unsaved text; Cancel drops it; Save calls save(text) and closes only on success. Removed on close; never hidden over the page.,
  // ]
  function open({ title = 'Note', subtitle = '', text = '', key = null, context = null, save: saver } = {}) {
    if (typeof saver !== 'function' || !document.body) return false;
    if (current) close();
    const saved = String(text ?? ''), draft = readDraft(key), restored = !!draft && draft.text !== saved;
    const el = (tag, cls, content) => { const n = document.createElement(tag); if (cls) n.className = cls; if (content !== undefined) n.textContent = content; return n; };
    const layer = el('div', 'opc-note-editor'), panel = el('div', 'opc-note-panel');
    layer.dataset.layout = config.sheet ? 'sheet' : 'panel';
    layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', String(title));
    const top = el('div', 'opc-note-top'), heading = el('h2', 'opc-note-title', String(title)), counter = el('span', 'opc-note-count');
    top.append(heading, counter); panel.append(top);
    if (subtitle) panel.append(el('p', 'opc-note-where', String(subtitle)));
    if (restored) panel.append(el('p', 'opc-note-restored', 'Unsaved text from ' + clock(draft.at) + ' on this device' +
      (draft.base !== saved ? ' (the saved note has changed since; Save replaces it)' : '') + ' · Cancel drops it.'));
    const box = el('textarea', 'opc-note-text');
    box.value = restored ? draft.text : saved; box.maxLength = LIMIT; box.spellcheck = true; box.setAttribute('autocapitalize', 'sentences');
    box.setAttribute('aria-label', 'Note'); box.placeholder = 'Why this matters, for later: as many lines as you like.';
    const status = el('div', 'opc-note-status'); status.setAttribute('role', 'status');
    const actions = el('div', 'opc-note-actions'), tools = el('span', 'opc-note-tools'), end = el('span', 'opc-note-end');
    const button = (label, cls, tip) => { const b = el('button', 'opc-note-button ' + cls, label); b.type = 'button'; b.title = tip; return b; };
    // context.item: a starred item's key; context.session: a session's key (and context.title, its name on the row).
    const noteContext = typeof context?.item === 'string' && context.item.startsWith('item:') ? { item: context.item }
      : typeof context?.session === 'string' && context.session.startsWith('session:')
        ? { session: context.session, title: typeof context.title === 'string' ? context.title : '' } : null;
    const refineButton = button('Refine', 'opc-note-refine', 'Clean up the selection, or the whole note, with your Refine settings' +
      (noteContext?.item ? ' and, as context, the item this note is about and its own conversation'
        : noteContext ? ' and, as context, this session’s whole conversation' : ' (no conversation context)'));
    const afterButton = button('After ---', 'opc-note-after', 'Clean up only the part after the last --- line (or the selection)');
    const undoButton = button('Undo', 'opc-note-undo', 'Put back the text from before the last Refine (once more brings the refined text back)');
    const cancel = button('Cancel', 'opc-note-cancel', 'Close without saving; unsaved text is dropped');
    const saveButton = button('Save', 'opc-note-save', 'Save this note (an empty note removes it)');
    undoButton.hidden = true;
    tools.append(refineButton, afterButton, undoButton); end.append(cancel, saveButton); actions.append(tools, end);
    panel.append(box, status, actions); layer.append(panel);
    // saver: the caller's save(text); saveButton: the window's Save.
    const state = { key: typeof key === 'string' && key ? key : null, context: noteContext, conversation: null, saved, saver, layer, box, status, count: counter,
      refine: refineButton, after: afterButton, undo: undoButton, saveButton, run: null, saving: false, undoState: null, selection: null,
      opener: document.activeElement };
    // The window's buttons never take focus from the box (the text box's guard): the iOS keyboard and the selection stay.
    for (const b of [refineButton, afterButton, undoButton, cancel, saveButton]) b.addEventListener('pointerdown', event => event.preventDefault());
    refineButton.addEventListener('click', () => void refine(state, 'whole'));
    afterButton.addEventListener('click', () => void refine(state, 'break'));
    undoButton.addEventListener('click', () => undo(state));
    cancel.addEventListener('click', () => { clearDraft(state.key); close(); });
    saveButton.addEventListener('click', () => void save(state));
    box.addEventListener('input', () => { writeDraft(state); count(state); remember(state); });
    for (const type of ['select', 'keyup', 'pointerup', 'focus']) box.addEventListener(type, () => remember(state));
    state.onSelection = () => remember(state);
    document.addEventListener('selectionchange', state.onSelection);
    // Escape first, before the page's own (which would close a ★ list under the window): it closes, keeping unsaved text.
    // Ctrl/⌘+Enter saves.
    state.onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
      else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); event.stopPropagation(); void save(state); }
    };
    window.addEventListener('keydown', state.onKey, true);
    current = state;
    paintButtons(state); count(state);
    document.body.classList.add('opc-note-open'); document.body.append(layer);
    // Into the box at once, inside the tap, so the phone's keyboard comes up; the caret at the end of the note.
    try { box.focus({ preventScroll: true }); box.setSelectionRange(box.value.length, box.value.length); } catch (_) { /* not focusable yet */ }
    box.scrollTop = box.scrollHeight;
    return true;
  }
  // Closes the window: a Refine still running stops, unsaved text stays on this device (Save and Cancel clear it first).
  function close() {
    const open = current;
    if (!open) return false;
    current = null;
    open.run?.controller.abort();
    window.removeEventListener('keydown', open.onKey, true);
    document.removeEventListener('selectionchange', open.onSelection);
    open.layer.remove();
    if (!document.querySelector('.opc-note-editor')) document.body.classList.remove('opc-note-open');
    // Back to the button that opened it (never a text field: that would raise a keyboard again).
    if (open.opener?.isConnected && open.opener.tagName === 'BUTTON') try { open.opener.focus({ preventScroll: true }); } catch (_) { /* gone */ }
    return true;
  }
  globalThis.opcNoteEditor = Object.freeze({
    open, close, isOpen: () => !!current,
    // The page's layout and its Refine-key hint: the phone page (m.js) asks for the whole-screen sheet.
    configure({ sheet, setup } = {}) { if (typeof sheet === 'boolean') config.sheet = sheet; if (typeof setup === 'string' && setup) config.setup = setup; },
    // For checks: what the open window holds.
    text: () => current?.box.value ?? null,
    request: () => current?.lastRequest ?? null,
  });
})();
