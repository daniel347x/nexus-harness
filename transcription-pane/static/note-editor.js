/* The Edit Note window: one multi-line editor for a session's note and a starred (or unstarred) tool call's or message's
 * note alike, opened with opcNoteEditor.open({title, subtitle, text, key, context, save, afterSave}). Over the whole visible screen on the
 * phone (/m: the --m-viewport-top / --m-viewport-height that m.js keeps on the keyboard's edge, as the ★ sheet and the
 * maximized text box use), a large panel on the desktop. It is created on document.body when it opens and removed when
 * it closes, so nothing is ever left hidden over the page, and no list redraw (the Programs tree, the ★ list's
 * paintList) can reach the text. The phone's Programs frame opens it here, in /m, through its parent.
 *
 * Unsaved text stays on this device (localStorage, one entry per note key) until Save or Cancel: Escape, a reload or a
 * closed page keeps it, and the next open offers it back. Save calls the caller's save(text) (a session note posts
 * /api/session-notes, a starred item's /api/item-stars), then its afterSave; a failure keeps the window open with the
 * text and says why.
 * Refine cleans the note (the selection, or the whole note; After --- the part after the last --- line) with this
 * browser's Refine settings and prompts (opcRefineCore) and, as read-only context, for a starred item's note (open's
 * context.item) the item and its own conversation, for a session's note (context.session) that session's whole
 * conversation, with Cancel while it runs and one Undo. RA&S (Refine or After ---, then Save) does both in one tap: the
 * window closes at once and the note is refined and saved in the background, its text on this device until it has
 * saved; a failure says so in a note over the page, naming the note, with Open to bring its text back. Meanwhile the
 * note's row is outlined wherever it is shown (status/subscribe: the row painters paint data-note-pending), then a brief
 * done cue once it has saved.
 */
(() => {
  'use strict';
  const DRAFTS = 'opc_note_draft_v1:', LIMIT = 16000;
  const DEFAULT_MODELS = { anthropic: 'claude-opus-5-5', openrouter: 'anthropic/claude-opus-5.5', deepinfra: 'zai-org/GLM-5.2' };
  // sheet: the phone's whole-screen layout (m.js configures it); setup: where this page enters the Refine key; awake: the
  // page's screen hold for a Refine & Save (m.js holdScreenAwake: it answers its release).
  const config = { sheet: false, setup: 'the editor’s ⚙ Refine settings (desktop)', awake: null };
  let current = null;  // the one open window
  // RA&S's background runs by note key: one per note (its window cannot open again until it has landed), any number of
  // notes at once. Each lives in this page; a reload or a closed page ends it, its text kept on this device.
  const runs = new Map();
  // What a note's row shows meanwhile (status): 'pending' from the window's close until the save lands, then 'done' for
  // DONE_MS, then nothing; a failure clears it at once (its error note stays). Row painters read it as they paint and
  // hear every change through subscribe, so the outline survives any repaint of the row.
  const DONE_MS = 1600, statuses = new Map(), watchers = new Set();

  function el(tag, cls, content) { const n = document.createElement(tag); if (cls) n.className = cls; if (content !== undefined) n.textContent = content; return n; }
  function store() { try { return globalThis.localStorage || null; } catch (_) { return null; } }
  function setting(key, fallback = null) { try { const v = store()?.getItem(key); return v === null || v === undefined ? fallback : v; } catch (_) { return fallback; } }
  function readDraft(key) {
    if (!key) return null;
    try { const d = JSON.parse(store()?.getItem(DRAFTS + key) || 'null'); return d && typeof d.text === 'string' ? d : null; } catch (_) { return null; }
  }
  // One note's unsaved text on this device, over the saved note `base` (the saved note itself needs no copy); true once it
  // reads back, so a Refine & Save closes its window only with the text safe here.
  function keepText(key, text, base) {
    if (!key) return false;
    if (text === base) { clearDraft(key); return true; }
    const entry = JSON.stringify({ text, base, at: Date.now() });
    try { store()?.setItem(DRAFTS + key, entry); } catch (_) { /* storage full or refused: the window still holds the text */ }
    try { return store()?.getItem(DRAFTS + key) === entry; } catch (_) { return false; }
  }
  function writeDraft(open) { if (open.key) keepText(open.key, open.box.value, open.saved); }
  // A storage without removeItem still forgets: an empty entry reads as no unsaved text.
  function clearDraft(key) {
    if (!key) return;
    try { store().removeItem(DRAFTS + key); } catch (_) { try { store()?.setItem(DRAFTS + key, 'null'); } catch (__) { /* nothing kept */ } }
  }
  function clock(ms) { return new Date(ms).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); }
  // A note over the page, outside any window (a background Refine & Save that stopped, a note still on its way): at the
  // top of the visible screen, over an open window too. An error stays until its × (Open, when given, brings that note's
  // window back); anything else fades. Its buttons never take focus (a box's keyboard and selection stay).
  function notify(text, { error = false, reopen = null } = {}) {
    if (!document.body) return null;
    let host = document.querySelector('.opc-note-toasts');
    if (!host) { host = el('div', 'opc-note-toasts'); document.body.append(host); }
    const toast = el('div', 'opc-note-toast'), words = el('span', 'opc-note-toast-text', text), gone = () => toast.remove();
    toast.dataset.error = String(!!error); toast.setAttribute('role', error ? 'alert' : 'status'); toast.append(words);
    const action = (label, cls, tip, act) => {
      const b = el('button', cls, label); b.type = 'button'; b.title = tip;
      b.addEventListener('pointerdown', event => event.preventDefault()); b.addEventListener('click', act); toast.append(b);
    };
    if (reopen) action('Open', 'opc-note-toast-open', 'Open this note again: its text is offered back from this device', () => { gone(); reopen(); });
    action('×', 'opc-note-toast-dismiss', 'Dismiss', gone);
    host.append(toast);
    if (!error) setTimeout(gone, 5000);
    return toast;
  }
  // One note's row status changes ('' clears it) and every row painter hears it, in this page or a frame painting through
  // this window. A listener that throws (a frame gone with its page) is dropped.
  function mark(key, status, run) {
    if (status) statuses.set(key, {status, run}); else statuses.delete(key);
    for (const fn of [...watchers]) { try { fn(key, status || ''); } catch (_) { watchers.delete(fn); } }
  }
  // The page's screen hold for a Refine & Save (configure awake); its release, or nothing to release.
  function holdAwake() {
    try { const release = config.awake?.(); return typeof release === 'function' ? release : () => {}; } catch (_) { return () => {}; }
  }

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
  // A Refine's own button reads Cancel Refine and the other waits; RA&S's Refine in this window (its fallback, below)
  // makes RA&S read Cancel and both Refine buttons wait; saving, everything waits.
  function paintButtons(open) {
    const running = !!open.run, chained = running && !!open.run.chained, busy = running || open.saving;
    for (const [button, mode, label] of [[open.refine, 'whole', 'Refine'], [open.after, 'break', 'After ---']]) {
      button.textContent = running && !chained && open.run.mode === mode ? 'Cancel Refine' : label;
      button.disabled = open.saving || (running && (chained || open.run.mode !== mode));
    }
    open.ras.textContent = chained ? 'Cancel' : 'RA&S';
    open.ras.disabled = open.saving || (running && !chained);
    if (busy) open.menu(false);
    open.undo.hidden = !open.undoState || running;
    open.undo.textContent = open.undoState?.redo ? 'Redo' : 'Undo';
    open.saveButton.disabled = busy; open.box.readOnly = busy;
  }

  // What a Refine starts from, read from the window at the tap: this browser's settings and the passage (opcRefineCore.passage:
  // the selection, else the whole note; After --- the part after the last --- line), or {refused, error} saying why not.
  function begin(open, mode) {
    const core = globalThis.opcRefineCore;
    if (!core?.buildRequest || !core.callWithRetry || !core.passage) return { refused: 'Refine is not available on this page; your note is unchanged.', error: true };
    const settings = refineSettings();
    if (!settings.apiKey) return { refused: 'Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '. Your note is unchanged.', error: true };
    const { start: from, end: to } = selection(open), passage = core.passage(open.box.value, from, to, mode === 'break');
    if (!passage.original.trim()) return { refused: 'Nothing to Refine yet.' };
    if (!passage.transcription.trim()) return { refused: passage.sinceBreak ? 'Nothing after the last ---; your note is unchanged.' : 'The selection is empty; your note is unchanged.' };
    const thinking = core.THINK_LEVELS?.includes(settings.thinking) ? settings.thinking : 'medium';
    return { core, settings, thinking, passage, what: passage.sinceBreak ? 'the part after the last ---' : passage.usingSelection ? 'the selection' : 'the whole note' };
  }
  const cancelled = () => Object.assign(new Error('Refine canceled.'), { userCanceled: true });
  // One Refine of a begun passage, the window's and a background Refine & Save's alike: the note's context first
  // (noteConversation, kept on `open`, the window's state whether or not it is still on screen), then the request and the
  // provider call. Resolves {cleaned, next: the whole note with the passage replaced, said: what went}; rejects on a failure
  // or once `signal` aborts. progress(text) hears its status lines.
  async function cleanPassage(open, job, signal, progress) {
    const { core, settings, thinking, passage, what } = job, { original, usingSelection, start, end, transcription } = passage;
    let data = null;
    if (open.context) {
      progress('Refining ' + what + '… reading its conversation');
      try { data = await noteConversation(open, settings, signal); }
      catch (e) { if (signal.aborted) throw e; data = null; }
      if (signal.aborted) throw cancelled();
    }
    const said = contextSaid(open, data), session = open.context?.session || null, history = data?.history || '';
    progress('Refining ' + what + '… ' + said);
    const note = !core.noteContext ? {} : session
      ? core.noteContext({ kind: 'session', shown: !!history.trim(), title: open.context.title })
      : core.noteContext({ item: data?.item || '', after: data?.after || '', kind: open.context?.item ? 'item' : 'session' });
    const request = core.buildRequest({ transcription, parts: refineParts(), history, historyBoundaries: data?.historyBoundaries,
      dictionaryTerms: dictionary(), draftBefore: usingSelection ? original.slice(0, start) : '', draftAfter: usingSelection ? original.slice(end) : '', ...note });
    open.lastRequest = request;  // for checks: exactly what went
    const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey, thinking,
      ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
      system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true, cacheKey: session && history ? 'note:' + session : 'note',
      signal });
    if (signal.aborted) throw cancelled();
    const cleaned = String(result.text).replace(/\s+$/, '');
    return { cleaned, next: original.slice(0, start) + cleaned + original.slice(end), said };
  }

  // @beacon[
  //   id=opc-pane@noteEditorRefine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Refine inside the Edit Note window (begin, then cleanPassage, the one pipeline a background Refine & Save also runs): the passage by opcRefineCore.passage (the selection, else the whole note; After --- the part after the last --- line); first its context (noteConversation: /api/item-stars/note-context): for a starred item's note the item and its OWN conversation (the history before it by this browser's Refine context choice, the item cut head and tail, a little of what followed), for a session's note that session's whole conversation (the main Refine's own history choice and budget, user and assistant prose only); then opcRefineCore.buildRequest with this browser's saved Refine prompts and dictionary, that history in the chat-history part, and noteContext's fixed note wrappers (the noted item, the chat after it, NOTE MODE, the note before/after the selection), then callWithRetry with the saved provider, model, key and thinking (a session's note caches per session, as the main Refine per target). The status line says what went ("with 32 KB of its conversation", "(conversation unavailable)": a failed read falls back to the note alone, as before). The box is read-only while it runs, the pressed button reads Cancel Refine (cancelling the read too), and the result replaces only that passage; Undo (then Redo) swaps back once. No key: says plainly that Refine is not set up here and where the key goes; the note is never changed by a failure. chained (RA&S in this window): RA&S reads Cancel and every stop adds that nothing was saved. Resolves applied, cancelled, failed, refused or closed. No Send exists here.,
  // ]
  async function refine(open, mode, chained = false) {
    if (open.run) { open.run.controller.abort(); return 'cancelled'; }
    const stopped = text => chained ? 'Refine & Save stopped · ' + text + ' Nothing was saved.' : text;
    const job = begin(open, mode);
    if (job.refused) { say(open, stopped(job.refused), job.error); return 'refused'; }
    const controller = new AbortController(), { core, thinking, passage, what } = job, { original, start, end } = passage;
    open.run = { controller, mode, chained }; paintButtons(open);
    try {
      const { cleaned, next, said } = await cleanPassage(open, job, controller.signal, text => { if (current === open) say(open, text); });
      if (current !== open) return 'closed';
      open.undoState = { before: original, redo: false };
      open.box.value = next; writeDraft(open); count(open);
      if (end === original.length || passage.sinceBreak) open.box.setSelectionRange(next.length, next.length);
      else open.box.setSelectionRange(start, start + cleaned.length);
      open.selection = null;
      say(open, 'Refined ' + what + ' ' + (said.startsWith('(') ? said : '(' + said + ')') + (chained ? '; saving…' : '. Undo puts back the text from before; nothing is saved until Save.'),
        false, core.thinkingReminder?.(thinking) || '');
      return 'applied';
    } catch (e) {
      if (current !== open) return 'closed';
      if (controller.signal.aborted || e.userCanceled) { say(open, stopped('Refine cancelled; your note is unchanged.')); return 'cancelled'; }
      say(open, stopped('Refine failed: ' + (e.message || 'unknown error') + ' · your note is unchanged.'), true);
      return 'failed';
    } finally {
      if (open.run?.controller === controller) open.run = null;
      if (current === open) paintButtons(open);
    }
  }
  // @beacon[
  //   id=opc-pane@noteEditorRefineAndSave,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=RA&S in the Edit Note window, the main box's Refine & Send for a note: its menu's Refine, then Save (the selection, else the whole note) or After ---, then Save (the selection, else the text after the last --- line, else the whole note; the default) refines with Refine's own pipeline and saves with the caller's own save only when the Refine applied its result. A note with a key whose text is safe on this device (keepText) closes at once, as though saved (the caller's afterSave runs then: a ★ entry folds, a whole read closes), and is refined and saved in the background (inBackground), so the next note can start meanwhile, any number of notes at once. Otherwise (no key, or the device would not keep the text) it runs in the window: RA&S reads Cancel, the box is read-only, Save then closes it as Save does. Refine's own checks are the only stops, each saying nothing was saved and leaving the window open; the screen is held awake meanwhile (configure awake). No confirmation.,
  // ]
  function refineAndSave(open, mode = 'break') {
    if (open.run) { if (open.run.chained) open.run.controller.abort(); return Promise.resolve('cancelled'); }
    if (open.saving) return Promise.resolve('refused');
    if (open.key) {
      const job = begin(open, mode);
      if (job.refused) { say(open, 'Refine & Save stopped · ' + job.refused + ' Nothing was saved.', job.error); return Promise.resolve('refused'); }
      // The text is on this device (its unsaved copy, or the saved note itself) before the window goes: nothing can be lost.
      if (keepText(open.key, open.box.value, open.saved)) return inBackground(open, job);
    }
    return inWindow(open, mode);
  }
  async function inWindow(open, mode) {
    const release = holdAwake();
    try {
      if (await refine(open, mode, true) !== 'applied') return 'stopped';
      return await save(open) ? 'saved' : 'not saved';
    } finally { release(); }
  }
  // @beacon[
  //   id=opc-pane@noteEditorInBackground,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A Refine & Save away from its window, one per note key (runs; open refuses that note meanwhile, saying so over the page): the note's key, the caller's save, the saved note it began over and the begun passage are captured at the tap; the note's row status turns pending (mark: every row painter outlines that note's row, in this page or a frame, from status/subscribe), the caller's afterSave runs and the window closes at once, its text already kept on this device (keepText); cleanPassage refines with the window's own pipeline and context, the refined note replaces this device's copy, then the captured save; the copy goes only once that save succeeded, and the status turns done for DONE_MS (the brief done cue), then clears. A failed Refine or save clears the status and toasts (notify: an error naming the note, kept until ×, with Open to reopen it with its text offered back); a reload or a closed page simply ends it, the text kept. Holds the page's screen hold (configure awake) until it lands.,
  // ]
  function inBackground(open, job) {
    const { key, saver, saved: base, name } = open, controller = new AbortController(), release = holdAwake(), run = { controller, name };
    const reopen = () => globalThis.opcNoteEditor.open({ ...open.args, afterSave: null });
    runs.set(key, run); mark(key, 'pending', run);
    // As though Save was tapped: the caller's own after-save first, then the window goes, its text kept on this device.
    try { open.afterSave?.(); } catch (e) { console.error('note after-save', e); }
    close();
    return (async () => {
      let refined = false;
      try {
        const { next } = await cleanPassage(open, job, controller.signal, () => {});
        refined = true;
        const kept = keepText(key, next, base);
        let ok, why = 'not saved';
        try { ok = await saver(next); } catch (e) { ok = false; why = e?.message || why; }
        if (ok === false) {
          mark(key, '', run);
          notify('Refine & Save · ' + name + ': refined, but not saved: ' + why + '. ' + (kept ? 'The refined text is kept on this device.' : 'Your text from before Refine is kept on this device.'),
            { error: true, reopen });
          return 'not saved';
        }
        clearDraft(key);
        // The note has landed (the caller's store repainted it): a brief done cue on its row, then nothing.
        mark(key, 'done', run);
        setTimeout(() => { if (statuses.get(key)?.run === run) mark(key, '', run); }, DONE_MS);
        return 'saved';
      } catch (e) {
        if (!refined) {
          mark(key, '', run);
          notify('Refine & Save stopped · ' + name + ': Refine failed: ' + (e?.message || 'unknown error') + '. Nothing was saved; your text is kept on this device.',
            { error: true, reopen });
        }
        return 'stopped';
      } finally {
        if (runs.get(key) === run) runs.delete(key);
        if (statuses.get(key)?.run === run && statuses.get(key).status === 'pending') mark(key, '', run);
        release();
      }
    })();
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
      try { open.afterSave?.(); } catch (e) { console.error('note after-save', e); }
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
  //   comment=Opens the one Edit Note window on document.body (any open one closes first, its unsaved text kept), context.item (a starred item's key) giving its Refine the item's own conversation, context.session (a session's key, with context.title its row name) that session's whole conversation: title and where, a multi-line box with the note (or this device's unsaved text for that key, said so), Refine · After --- · Undo, Cancel · RA&S (its menu: Refine, then Save · After ---, then Save; refineAndSave) · Save; focus goes into the box at once so the phone's keyboard comes up. Phone (configure sheet): the whole visible screen above the keyboard; desktop: a large panel. Escape is heard first (window capture, before the page's own Escape) and closes RA&S's menu, else the window keeping unsaved text; Cancel drops it; Save calls save(text) and closes only on success, then the caller's afterSave runs (RA&S's background close runs it at once). A note whose Refine & Save is still running in the background does not open: a note over the page says so. Removed on close; never hidden over the page.,
  // ]
  function open(args = {}) {
    const { title = 'Note', subtitle = '', text = '', key = null, context = null, save: saver, afterSave = null } = args || {};
    if (typeof saver !== 'function' || !document.body) return false;
    // context.item: a starred item's key; context.session: a session's key (and context.title, its name on the row).
    const noteContext = typeof context?.item === 'string' && context.item.startsWith('item:') ? { item: context.item }
      : typeof context?.session === 'string' && context.session.startsWith('session:')
        ? { session: context.session, title: typeof context.title === 'string' ? context.title : '' } : null;
    // How a note over the page names it: the window's title, and for an item where it is (a session's title already names it).
    const name = String(title) + (noteContext?.item && subtitle ? ' (' + String(subtitle) + ')' : '');
    if (typeof key === 'string' && runs.has(key)) {
      notify(runs.get(key).name + ' is still being refined and saved (RA&S); open it again once it has saved.');
      return false;
    }
    if (current) close();
    const saved = String(text ?? ''), draft = readDraft(key), restored = !!draft && draft.text !== saved;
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
    const refineButton = button('Refine', 'opc-note-refine', 'Clean up the selection, or the whole note, with your Refine settings' +
      (noteContext?.item ? ' and, as context, the item this note is about and its own conversation'
        : noteContext ? ' and, as context, this session’s whole conversation' : ' (no conversation context)'));
    const afterButton = button('After ---', 'opc-note-after', 'Clean up only the part after the last --- line (or the selection)');
    const undoButton = button('Undo', 'opc-note-undo', 'Put back the text from before the last Refine (once more brings the refined text back)');
    const cancel = button('Cancel', 'opc-note-cancel', 'Close without saving; unsaved text is dropped');
    // RA&S, the main box's Refine & Send for a note: its two choices over it, as the main box's menu.
    const rasButton = button('RA&S', 'opc-note-ras', 'Refine or After ---, then Save: one tap refines, then saves once Refine has applied its result; ' +
      'the window closes at once and the note is refined and saved in the background (its text stays on this device until it has saved). Nothing is saved if Refine fails or is cancelled.');
    rasButton.setAttribute('aria-haspopup', 'menu'); rasButton.setAttribute('aria-expanded', 'false'); rasButton.setAttribute('aria-label', 'Refine or After ---, then Save');
    const rasMenu = el('span', 'opc-note-ras-menu'), rasSlot = el('span', 'opc-note-ras-slot');
    rasMenu.setAttribute('role', 'menu'); rasMenu.setAttribute('aria-label', 'Refine or After ---, then Save'); rasMenu.hidden = true;
    const choice = (label, hint, cls) => { const b = button(label, 'opc-note-ras-choice ' + cls, label + ': ' + hint); b.setAttribute('role', 'menuitem'); b.append(el('small', '', hint)); return b; };
    const rasRefine = choice('Refine, then Save', 'The selection, else the whole note', 'opc-note-ras-refine');
    const rasBreak = choice('After ---, then Save', 'The text after the last ---, else the whole note', 'opc-note-ras-break');
    rasMenu.append(rasRefine, rasBreak); rasSlot.append(rasMenu, rasButton);
    const saveButton = button('Save', 'opc-note-save', 'Save this note (an empty note removes it)');
    undoButton.hidden = true;
    tools.append(refineButton, afterButton, undoButton); end.append(cancel, rasSlot, saveButton); actions.append(tools, end);
    panel.append(box, status, actions); layer.append(panel);
    // saver: the caller's save(text), afterSave its own step once saved; saveButton: the window's Save; args: how it was
    // opened (a stopped background Refine & Save's Open brings it back).
    const state = { key: typeof key === 'string' && key ? key : null, context: noteContext, conversation: null, saved, saver, afterSave: typeof afterSave === 'function' ? afterSave : null,
      name, args: { title, subtitle, text: saved, key, context, save: saver }, layer, box, status, count: counter,
      refine: refineButton, after: afterButton, undo: undoButton, ras: rasButton, saveButton, run: null, saving: false, undoState: null, selection: null,
      opener: document.activeElement };
    state.menu = show => { rasMenu.hidden = !show; rasButton.setAttribute('aria-expanded', String(!!show)); };
    // The window's buttons never take focus from the box (the text box's guard): the iOS keyboard and the selection stay.
    for (const b of [refineButton, afterButton, undoButton, cancel, rasButton, rasRefine, rasBreak, saveButton]) b.addEventListener('pointerdown', event => event.preventDefault());
    refineButton.addEventListener('click', () => void refine(state, 'whole'));
    afterButton.addEventListener('click', () => void refine(state, 'break'));
    undoButton.addEventListener('click', () => undo(state));
    cancel.addEventListener('click', () => { clearDraft(state.key); close(); });
    // RA&S opens its menu, or, while its Refine runs here, cancels it (no menu).
    rasButton.addEventListener('click', () => { if (state.run?.chained) void refineAndSave(state); else state.menu(rasMenu.hidden); });
    for (const [item, mode] of [[rasRefine, 'whole'], [rasBreak, 'break']]) item.addEventListener('click', () => { state.menu(false); if (!rasButton.disabled) void refineAndSave(state, mode); });
    // A press anywhere else in the window closes the menu.
    layer.addEventListener('pointerdown', event => { if (!rasMenu.hidden && !rasSlot.contains(event.target)) state.menu(false); }, true);
    saveButton.addEventListener('click', () => void save(state));
    box.addEventListener('input', () => { writeDraft(state); count(state); remember(state); });
    for (const type of ['select', 'keyup', 'pointerup', 'focus']) box.addEventListener(type, () => remember(state));
    state.onSelection = () => remember(state);
    document.addEventListener('selectionchange', state.onSelection);
    // Escape first, before the page's own (which would close a ★ list under the window): it closes RA&S's menu, else the
    // window, keeping unsaved text. Ctrl/⌘+Enter saves.
    state.onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); if (!rasMenu.hidden) state.menu(false); else close(); }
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
    // The page's layout, its Refine-key hint and its screen hold: the phone page (m.js) asks for the whole-screen sheet and
    // holds the screen awake while a Refine & Save runs.
    configure({ sheet, setup, awake } = {}) {
      if (typeof sheet === 'boolean') config.sheet = sheet; if (typeof setup === 'string' && setup) config.setup = setup;
      if (typeof awake === 'function') config.awake = awake;
    },
    // The notes a Refine & Save is still refining and saving in the background (their keys).
    pending: () => [...runs.keys()],
    // A note's row status: 'pending' (refining and saving in the background), 'done' (just saved: the brief done cue)
    // or ''. Row painters paint it as they paint the row (attribute data-note-pending, styled by note-editor.css).
    status: key => statuses.get(key)?.status || '',
    // fn(key, status) hears every change of a row status; answers its unsubscribe (a frame calls it as its page goes).
    subscribe(fn) {
      if (typeof fn !== 'function') return () => {};
      watchers.add(fn);
      return () => { watchers.delete(fn); };
    },
    // For checks: what the open window holds.
    text: () => current?.box.value ?? null,
    request: () => current?.lastRequest ?? null,
  });
})();
