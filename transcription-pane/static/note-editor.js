/* The Edit Note window: one multi-line editor for a session's note and a starred (or unstarred) tool call's or message's
 * note alike, opened with opcNoteEditor.open({title, subtitle, text, key, context, save, afterSave}). Over the whole visible screen on the
 * phone (/m: the --m-viewport-top / --m-viewport-height that m.js keeps on the keyboard's edge, as the ★ sheet and the
 * maximized text box use), a large panel on the desktop. It is created on document.body when it opens and removed when
 * it closes, so nothing is ever left hidden over the page, and no list redraw (the Programs tree, the ★ list's
 * paintList) can reach the text. The phone's Programs frame opens it here, in /m, through its parent.
 *
 * Unsaved text, full originals and parked results use the shared C8 edit-record owner, in this origin's existing note
 * prefix. Save/Cancel settle only their captured edit; Escape/reload offer recovery with its own base. A failed local
 * write keeps the complete memory record and quietly says not kept locally, without blocking Save. Save calls save(text) (a session note posts
 * /api/session-notes, a starred item's /api/item-stars), then its afterSave; a failure keeps the window open with the
 * text and says why. Delete note asks once, then saves empty text through that same path; it is offered only for a saved note.
 * Refine cleans the note (the selection, or the whole note; After --- the part after the last --- line) with this
 * browser's Refine settings and prompts (opcRefineCore) and, as read-only context, for a starred item's note (open's
 * context.item) the item and its own conversation, for a session's note (context.session) that session's whole
 * conversation, with Cancel while it runs and one Undo. RA&S (Refine or After ---, then Save) does both in one tap: the
 * window closes at once and the note is refined and saved in the background, its text on this device until it has
 * saved; a failure says so in a note over the page, naming the note, with Open to bring its text back. Meanwhile the
 * note's row is outlined wherever it is shown (status/subscribe: the row painters paint data-note-pending), then a brief
 * done cue once it has saved.
 * ✍️ Claude writes it (a note with a subject: context.item or context.session) asks Claude, on Dan's subscription
 * (POST /api/note-writer, one sealed Claude Code call), to write the note itself from the same context Refine reads, as
 * one or more blocks by meaning (the prompt is fixed in refine-defaults.js, NOTE_WRITER_*); two buttons start it, ✍️ Short
 * (the prompt plus NOTE_WRITER_SHORT_*: each block about a quarter of what it summarizes) and ✍️ Full (the prompt alone,
 * as it always was). Dan's own message adds one section (NOTE_WRITER_USER_ADDITION); a tool call sends its input and output in the
 * places of the conversation before and after it and comes back as exactly one block (NOTE_WRITER_CALL_*). The window stays open, and
 * the blocks come back on a picker, one checkbox each: OK replaces the note
 * with the checked blocks separated by --- lines (Undo puts the text from before back), Cancel changes nothing.
 * The message in view (messageView, shared with the reply view): a window on an item shows that message, rendered, whole and scrollable,
 * beside the box on the desktop and between the buttons and the box on the phone, with a toggle to a larger view that leaves the box its
 * focus. A session's note has no one message, so its window stays as it is.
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
  // Claude writes the note: its model and thinking, per device (stored like the Refine settings); Opus 5.5 at medium by
  // default, quality and speed both mattering while Dan waits for the blocks.
  const WRITER_MODELS = [['claude-opus-5-5', 'Opus 5.5'], ['claude-fable-5-1', 'Fable 5.1'], ['claude-sonnet-5-5', 'Sonnet 5.5'], ['claude-haiku-5-5', 'Haiku 5.5']];
  const WRITER_THINKING = [['low', 'low'], ['medium', 'medium'], ['high', 'high'], ['xhigh', 'extra high'], ['max', 'max']];
  const WRITER_KEYS = { model: 'refine_note_writer_model', thinking: 'refine_note_writer_thinking' }, WRITER_DEFAULTS = { model: 'claude-opus-5-5', thinking: 'medium' };
  // ...and how long: two modes, each its own button, so each tap says which and none is kept: short (the prompt plus
  // NOTE_WRITER_SHORT_*, the first button) or full (the prompt alone, as it always was).
  const WRITER_MODES = { short: '✍️ Short', full: '✍️ Full' };
  // The message in view: drawn in the tap up to DRAW_AT_ONCE characters, just after it beyond that, so a long message never delays the
  // keyboard; past MARKDOWN_LIMIT its exact text (item-stars.js's bound on a message rendered whole). MESSAGE_BUDGET: the least of its
  // conversation the note-context route will send with it (bytes).
  const DRAW_AT_ONCE = 32 * 1024, MARKDOWN_LIMIT = 1024 * 1024, MESSAGE_BUDGET = 5 * 1024;

  function el(tag, cls, content) { const n = document.createElement(tag); if (cls) n.className = cls; if (content !== undefined) n.textContent = content; return n; }
  function store() { try { return globalThis.localStorage || null; } catch (_) { return null; } }
  function setting(key, fallback = null) { try { const v = store()?.getItem(key); return v === null || v === undefined ? fallback : v; } catch (_) { return fallback; } }
  let recordOwner = null;
  const receipts = new Set(); // Existing save jobs' captured versions, not another persisted receipt store.
  function edits() {
    return recordOwner ||= globalThis.opcEditRecords.create({ prefix: DRAFTS, storage: store,
      referenced: entry => [...receipts].some(receipt => receipt.witness?.key === entry.witness.key) });
  }
  function readDraft(key) {
    return key ? edits().read({ targetKind: 'note', key }) : [];
  }
  // One complete tuple per opportunity. The record owner keeps failed writes in memory; the DOM is not a second store.
  function keepText(open, patch = {}) {
    const result = edits().transition(open.edit.record.id, { text: open.box.value, ...patch });
    open.edit = result;
    open.local.textContent = result.outcome === 'memoryOnly' ? 'not kept locally' : '';
    return result;
  }
  function writeDraft(open) { return keepText(open); }
  // Save/Cancel settle the captured version, not whichever edit now occupies this note or window. An original or parked
  // result remains protected, with settled current words, rather than being discarded to make a count look small.
  // A same-document replacement still sharing this exact revision gets its own record first, so the acknowledgement
  // cannot delete the live edit that replacement is about to type into.
  // @beacon[
  //   id=opc-pane@settleNoteEdit,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Settle only a captured note edit: exact clear for acknowledged unsent words or one complete settled tuple retaining unique originals and parked results. Explicit Save or Cancel may also finish the exact source version copied into that edit, after its durable tuple with the recovered base is verified, and leaves protected older source history as Recovery rather than the next automatic draft; failure keeps the source and does not refuse Save. A same-document replacement still on that revision receives its own record before the acknowledgement clears it, so later input, Save and close/reopen keep working. A newer revision is never rebased or cleared by an older Save ACK; failed local settlement remains in memory.,
  // ]
  function settleEdit(open, captured = open.edit, settled = open.noteText) {
    // Explicit Save/Cancel only. Opening, Escape and close do not call this. Failure keeps the copied source.
    const finished = edits().restore(captured.record.id, { settleCopied: true });
    const copiedUnverified = finished?.outcome === 'memoryOnly';
    const noteUnverified = () => {
      if (!copiedUnverified) return;
      open.recoveryUnverified = true;
      if (open.local) open.local.textContent = 'not kept locally';
    };
    const latest = edits().read(captured.record.id);
    if (latest?.record.rev !== captured.record.rev) {
      const cleared = edits().clear(captured.record.id, captured.witness);
      noteUnverified();
      return cleared;
    }
    const replacement = current && current !== open && current.edit?.record?.id === captured.record.id &&
      current.edit.record.rev === captured.record.rev ? current : null;
    if (replacement) {
      const held = replacement.edit.record;
      replacement.edit = edits().begin({
        targetKind: held.targetKind, key: held.key, base: held.base,
        text: replacement.box ? replacement.box.value : held.text,
        original: held.original, parked: held.parked,
      });
      replacement.saved = replacement.edit.record.base;
      replacement.local.textContent = replacement.edit.outcome === 'memoryOnly' ? 'not kept locally' : '';
    }
    let settledOk;
    if (captured.record.original !== null || captured.record.parked != null) {
      open.edit = edits().transition(captured.record.id, { text: settled, base: settled });
      open.local.textContent = open.edit.outcome === 'memoryOnly' ? 'not kept locally' : '';
      settledOk = open.edit.outcome !== 'memoryOnly';
    } else if (!captured.witness) {
      // An intentional discard/successful server save may forget unsent memory, never its originals.
      open.edit = edits().transition(captured.record.id, { text: settled, base: settled });
      settledOk = edits().clear(captured.record.id, open.edit.witness);
    } else {
      const cleared = edits().clear(captured.record.id, captured.witness);
      if (cleared) open.edit = edits().read(captured.record.id);
      settledOk = cleared;
    }
    if (replacement?.recovery?.open) paintRecovery(replacement);
    noteUnverified();
    return settledOk;
  }
  // The existing recovered-text surface, expanded on demand rather than an opening gate. Each version exposes its
  // exact words and alternatives; automatic opening copies, while an explicit Restore may consume its exact source.
  // @beacon[
  //   id=opc-pane@noteEditorRecovery,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=The shared note editor's on-demand recovery surface: all prefix-discovered versions and full original/parked words with explicit durable-copy-first Restore retaining the recovered base. No chooser gate or record cap; storage failures keep the complete memory tuple and stay visible.,
  // ]
  function paintRecovery(open) {
    const entries = readDraft(open.key), surface = open.recovery;
    surface.hidden = !entries.length;
    open.recoverySummary.textContent = 'Recovery · ' + entries.length + ' version' + (entries.length === 1 ? '' : 's');
    if (!surface.open) return;
    open.recoveryList.replaceChildren();
    for (const entry of entries) {
      const record = entry.record, section = el('details'), heading = el('summary', '', clock(record.at) + (entry.outcome === 'memoryOnly' ? ' · not kept locally' : ' · on this device'));
      section.dataset.editRecordId = record.id; section.dataset.editOwner = record.owner;
      const preview = (label, text, action) => {
        const details = el('details'), button = el('button', 'opc-note-button', label === 'Current words' ? 'Restore this edit' : 'Use ' + label.toLowerCase());
        button.type = 'button'; button.addEventListener('pointerdown', event => event.preventDefault());
        button.disabled = !!open.run || !!open.writing || !!open.picker || open.saving;
        button.addEventListener('click', () => {
          writeDraft(open);
          const restored = edits().restore(entry, { consume: true });
          open.edit = restored; open.saved = restored.record.base;
          if (action) open.edit = edits().transition(restored.record.id, { text, original: restored.record.text });
          open.box.value = open.edit.record.text;
          open.local.textContent = open.edit.outcome === 'memoryOnly' ? 'not kept locally' : '';
          open.undoState = open.edit.record.original !== null ? { redo: false, what: 'recovery' } : null;
          open.selection = null; count(open); paintButtons(open); paintRecovery(open);
          say(open, 'Recovered words restored with their own base; nothing is saved until Save.');
          try { open.box.focus({ preventScroll: true }); open.box.setSelectionRange(text.length, text.length); } catch (_) { /* not focusable */ }
        });
        const full = el('pre', '', text); full.style.whiteSpace = 'pre-wrap'; full.style.overflowWrap = 'anywhere';
        details.append(el('summary', '', label), full, button); return details;
      };
      section.append(heading, preview('Current words', record.text, false));
      if (record.original !== null) section.append(preview('Original', record.original, true));
      if (record.parked != null) section.append(preview('Parked result', record.parked, true));
      open.recoveryList.append(section);
    }
  }
  // Both transform callers publish through the same tuple transition. A result based on earlier words parks beside
  // later input instead of replacing it; original and parked survive even a total persistence failure in this page.
  // @beacon[
  //   id=opc-pane@applyNoteResult,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=The existing note Refine and accepted writer results share one atomic edit transition: current plus full pre-transform original or a complete result parked beside later input. Durable Undo and the recovery surface use that same tuple; the textarea is only its active presentation.,
  // ]
  function applyResult(open, before, next, what) {
    const parked = open.box.value !== before;
    keepText(open, { original: before, ...(parked ? { parked: next } : { text: next }) });
    open.box.value = open.edit.record.text;
    open.undoState = { redo: false, what: parked ? 'parked' : what };
    count(open); paintRecovery(open);
    return !parked;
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

  // ---- the phone's tap rule, one owner for both windows. With the keyboard up a press on a control is cancelled, so the box keeps its focus
  // and the keyboard stays; the page then cannot count on a click, so a tap acts as the finger lifts, inside the tap (m.js wireTapOnLift's
  // rule), a finger that moved or panned acts on nothing, and the click that may follow is swallowed once: one tap, one activation, either way.
  function keyboardUp(box) { const viewport = globalThis.visualViewport; return !!box && document.activeElement === box && (!viewport || viewport.height < globalThis.innerHeight); }
  // controlOf(event): the control this press lands on while the rule applies, else nothing. A label stands for its own input: clicking the
  // label would hand that input the focus.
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

  // The full viewport is observed before either window opens (and focuses a box). Keep it across windows too: Chrome on
  // iOS may shrink innerHeight along with the keyboard. As in m.js resume, a focus alone is never evidence of a keyboard.
  const viewportHeight = () => globalThis.visualViewport?.height ?? globalThis.innerHeight;
  let keyboardHome = viewportHeight(), keyboardWidth = globalThis.innerWidth;
  const keyboardButtons = new WeakMap();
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
  //   comment=The phone's shared reply and note text-box wrapper: a reserved right column with the main box's ⌨ only while the measured keyboard is down. Its cancelled press keeps the field's focus; liftTaps runs the end-caret scroll and focus synchronously inside pointerup even when iOS sends no click, with native click for mouse keyboard and VoiceOver. A focus alone never hides it; measured contraction does, and a full viewport reveals it even with stale focus; a rotation retires the tap's old height. End scrolling follows the keyboard resize until Dan navigates scrolls or blurs. Desktop keeps the original textarea alone; abort removes the window's resize listeners.,
  // ]
  function textEntry(box, sheet = config.sheet) {
    if (!sheet) return { node: box, abort() {} };
    const node = el('div', 'opc-note-entry'), keyboard = el('button', 'opc-note-button opc-note-kbd', '⌨');
    keyboard.type = 'button'; keyboard.title = 'Keyboard at the end: put the caret at the very end of your words and bring the keyboard back';
    keyboard.setAttribute('aria-label', 'Keyboard at the end');
    let endPin = false, atTap = null, width = globalThis.innerWidth;
    const toEnd = () => { const end = box.value.length; box.setSelectionRange(end, end); box.scrollTop = box.scrollHeight; };
    const fit = () => {
      if (width !== globalThis.innerWidth) { width = globalThis.innerWidth; atTap = null; }  // a rotation isn't this tap's keyboard
      if (atTap !== null && viewportHeight() >= atTap) atTap = null;
      const up = measureKeyboard() || (atTap !== null && viewportHeight() < atTap);
      keyboard.hidden = up;
      if (endPin && box.selectionStart === box.value.length && box.selectionEnd === box.value.length) box.scrollTop = box.scrollHeight;
    };
    const resume = () => {
      atTap = viewportHeight(); endPin = true;
      toEnd(); box.focus(); toEnd();  // never blur; WebKit needs this focus inside the user's tap, not after an await or frame
    };
    keyboardButtons.set(keyboard, resume);
    keyboard.addEventListener('pointerdown', event => event.preventDefault());
    keyboard.addEventListener('click', resume);  // mouse, keyboard and VoiceOver; a touch's late click is swallowed by liftTaps
    for (const type of ['pointerdown', 'keydown', 'wheel', 'touchmove', 'blur']) box.addEventListener(type, () => { endPin = false; }, { passive: true });
    globalThis.visualViewport?.addEventListener('resize', fit); globalThis.addEventListener('resize', fit);
    node.append(box, keyboard); fit();
    return { node, abort() { globalThis.visualViewport?.removeEventListener('resize', fit); globalThis.removeEventListener('resize', fit); } };
  }

  // ---- the message in view.
  // The message a window answers, for showing only: note-context by key (and ref, a turn never starred) with subject=whole and the smallest
  // budget, a read of its own, so Refine's context and its status line never hear of it. A message comes whole, without the route's head line;
  // a tool call as the note's Refine reads it, its long input and output cut head and tail by the server, so a phone never fetches a huge output.
  async function readMessage(key, ref, signal) {
    const query = new URLSearchParams({ key, ...(ref ? { ref } : {}), subject: 'whole', historyMode: 'budgeted', budgetBytes: String(MESSAGE_BUDGET) });
    const response = await fetch('/api/item-stars/note-context?' + query, { cache: 'no-store', credentials: 'same-origin', signal });
    let data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    if (!response.ok || data?.schemaVersion !== 1) throw new Error(data?.error || (response.status === 404 ? 'this pane server has no copy of it' : 'HTTP ' + response.status));
    const item = typeof data.item === 'string' ? data.item : '', call = data.kind === 'call', text = call ? item : item.slice(item.indexOf('\n') + 1);
    if (!text.trim()) throw new Error('no text of it was kept');
    return { call, text, said: call ? (data.itemCut ? 'The middle of a long input or output is left out here; ⤢ Expand on its ★ Starred entry reads it whole.' : '')
      : data.availability === 'oversize' ? 'Too large to save whole: what the reader allowed is kept.' : '' };
  }
  // As the conversation draws it: GFM as written (a note's line breaks are a note's), sanitized; a tool call and a message past the bound as exact text.
  function drawMessage(node, text, call) {
    if (call || text.length > MARKDOWN_LIMIT || !globalThis.opcMessageMarkdown?.render) { node.textContent = text; node.dataset.rendering = call ? 'call' : 'text'; return; }
    globalThis.opcMessageMarkdown.render(node, text, true);
  }
  // @beacon[
  //   id=opc-pane@noteEditorMessageView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The message in view, one component for the Edit Note window and the reply view, so Dan reads what he is answering while he answers it: the real message rendered as the conversation renders it, whole, in its own scroller. The text comes from the caller when it has it (the row's own, the ★ entry's saved copy), else one display read of its own (readMessage), so Refine's context and status line are untouched and an unreadable item only says so here, with what is known of it, while the window works on. Drawn once per window: at once up to DRAW_AT_ONCE, just after the tap beyond it, and nothing while he dictates touches it. Handles in it stay plain text (data-opc-no-handles): a stray tap must not open View under the window. Phone: scrolling never moves or blurs the box (a press with the keyboard up is cancelled, links excepted, and a pan is not a tap) and ⤢ toggles the larger view by the tap rule (keyboardUp, liftTaps): the box keeps its focus and shows its last two lines, so dictation carries on across it. Desktop: a scrollbar press keeps the focus, and a click that selected nothing hands it back to the box, so Wispr's text never goes astray. Answers node, lead (a place above the message: the reply's block summary on the phone), grow, top(), abort().,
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
    // The phone: nothing here takes the focus from the box. The desktop: a scrollbar press keeps it, and a plain click hands it back.
    body.addEventListener('pointerdown', event => {
      if (sheet) { if (keyboardUp(box) && !event.target.closest?.('a')) event.preventDefault(); }
      else if (event.target === body && event.offsetX >= body.clientWidth) event.preventDefault();
    });
    if (!sheet) body.addEventListener('click', event => {
      const range = body.ownerDocument.getSelection?.();
      if (event.target.closest?.('a') || (range && !range.isCollapsed)) return;
      try { box.focus({ preventScroll: true }); } catch (_) { /* not focusable */ }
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
        if (box.selectionEnd === box.value.length) box.scrollTop = box.scrollHeight;  // what he is saying stays in the box's window
      });
      node.append(grow);
    }
    return { node, lead, grow, top() { body.scrollTop = 0; }, abort() { controller.abort(); } };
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
  // head and tail, unless context.whole asks for it whole (a reply). Rejects with why; Refine then goes on without it and says so.
  async function noteConversation(open, settings, signal) {
    const mode = settings.historyMode === 'budgeted' ? 'budgeted' : 'whole';
    const budget = Math.max(5, Math.min(400, Number(settings.budgetKb) || 50)) * 1024, ask = mode + ':' + budget;
    if (open.conversation?.ask === ask) return open.conversation.data;
    const query = new URLSearchParams({ key: open.context.item || open.context.session, ...(open.context.ref ? { ref: open.context.ref } : {}), ...(open.context.whole ? { subject: 'whole' } : {}), historyMode: mode, budgetBytes: String(budget) });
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
  // Claude writing the note (or its blocks on the picker) holds everything else; the mode's button tapped reads Stop Claude,
  // the other waits.
  function paintButtons(open) {
    const running = !!open.run, chained = running && !!open.run.chained, writing = !!open.writing || !!open.picker;
    const busy = running || open.saving || writing;
    for (const [button, mode, label] of [[open.refine, 'whole', 'Refine'], [open.after, 'break', 'After ---']]) {
      button.textContent = running && !chained && open.run.mode === mode ? 'Cancel Refine' : label;
      button.disabled = open.saving || writing || (running && (chained || open.run.mode !== mode));
    }
    open.ras.textContent = chained ? 'Cancel' : 'RA&S';
    open.ras.disabled = open.saving || writing || (running && !chained);
    if (busy) open.menu(false);
    open.undo.hidden = !open.undoState || running || writing;
    open.undo.textContent = open.undoState?.what === 'parked' ? 'Use result' : open.undoState?.redo ? 'Redo' : 'Undo';
    open.saveButton.disabled = busy; open.deleteButton.disabled = busy; open.box.readOnly = busy;
    if (open.write) {
      for (const [button, mode] of [[open.write, 'short'], [open.writeFull, 'full']]) {
        const mine = open.writing?.mode === mode;
        button.textContent = mine ? 'Stop Claude' : WRITER_MODES[mode];
        button.disabled = running || open.saving || !!open.picker || (!!open.writing && !mine);
      }
      open.writerChip.disabled = writing;
      if (writing) open.writerPanel.hidden = true;
    }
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
    keepText(open, { original: passage.original });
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

  // ---- Claude writes the note: its settings, its request (the fixed prompt in refine-defaults.js), the reply's blocks.
  function writerSettings() {
    const pick = (list, key) => { const saved = setting(WRITER_KEYS[key]); return list.some(([v]) => v === saved) ? saved : WRITER_DEFAULTS[key]; };
    return { model: pick(WRITER_MODELS, 'model'), thinking: pick(WRITER_THINKING, 'thinking') };
  }
  function writerLabel(s) {
    return (WRITER_MODELS.find(([v]) => v === s.model)?.[1] || s.model) + ' · ' + (WRITER_THINKING.find(([v]) => v === s.thinking)?.[1] || s.thinking);
  }
  function fill(template, values) {
    return template.replace(/\{\{(\w+)\}\}/g, (whole, name) => Object.hasOwn(values, name) ? values[name] : whole);
  }
  // What the subject is, from the note context the writer reads (noteConversation's data): 'call' for a tool call, 'user' for Dan's own
  // message (the server's head line names him: note_context.item_text), else 'assistant'; fallback when no item was read (a reply on
  // the row's own text).
  const USER_HEAD = /^A message from the user[\s:·]/;
  function subjectKind(data, fallback = 'assistant') {
    const item = typeof data?.item === 'string' ? data.item : '';
    return !item ? fallback : data.kind === 'call' ? 'call' : USER_HEAD.test(item) ? 'user' : 'assistant';
  }
  // A tool call's three parts from the note context's item, in its fixed layout (note_context.item_text): the head lines (name and
  // status, a short summary, what was kept), then an Input and an Output section, each after a blank line and either one may be
  // missing. The head holds no blank line, so the first section ends it; a tool's input is JSON, which holds no blank line, so the first
  // Output section after it ends the input.
  function callParts(item) {
    const text = String(item || ''), IN = '\n\nInput:\n', OUT = '\n\nOutput:\n', inAt = text.indexOf(IN), outAt = text.indexOf(OUT, inAt < 0 ? 0 : inAt + IN.length);
    const headEnd = inAt >= 0 ? inAt : outAt >= 0 ? outAt : text.length;
    return { head: text.slice(0, headEnd), input: inAt >= 0 ? text.slice(inAt + IN.length, outAt >= 0 ? outAt : text.length) : '', output: outAt >= 0 ? text.slice(outAt + OUT.length) : '' };
  }
  // What went with a tool call's writer request, for the status line: its input and its output, never its conversation.
  function callSaid(data) {
    const { input, output } = callParts(data?.item), kept = [input.trim() && 'input', output.trim() && 'output'].filter(Boolean);
    return kept.length ? 'with the call’s ' + kept.join(' and ') : 'with the call alone (its input and output were not kept)';
  }
  // The call's two texts from the note's context (noteConversation's data) and the text already in the box: the system
  // prompt, then the conversation before the subject · THE SUBJECT (the item, or the session's whole conversation) · what
  // followed it · the existing note text (only when there is some) · the task; empty parts are left out. words: the reply's
  // own system addition, subject preamble, task and rules, the mode ('short' adds the short summaries' two texts) and the
  // subject's kind ('user' or 'call' adds that kind's texts, the reply's own from words.kinds; a tool call's input and output take
  // the places of the conversation before and what followed, around the call itself).
  // @beacon[
  //   id=opc-pane@noteEditorWriterRequest,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one request composer of both writers (✍️ Short and ✍️ Full in the Edit Note window; the reply view's blocks through reply.js blocksRequest): the fixed system prompt (NOTE_WRITER_SYSTEM_PROMPT plus a reply's own addition), then the user parts in reading order: the conversation before the subject · THE SUBJECT (the item, a reply's whole turn, or a session's whole conversation) · what followed it · the existing text (only when there is some) · the task with the block marker; empty parts are left out. words.kind (subjectKind) changes only what it names: 'user' (Dan's own message) adds its kind's one section to the system prompt; 'call' (a tool call) adds its own section, puts the call's INPUT where the conversation before goes and its OUTPUT where what followed goes, around the call's head as THE SUBJECT (callParts; no conversation), and NOTE_WRITER_CALL_REMINDER (exactly one block) after the task; the notes' forms are NOTE_WRITER_KINDS, the reply's words.kinds. words.mode 'short' adds exactly two texts and nothing else: NOTE_WRITER_SHORT_ADDITION at the end of the system prompt and NOTE_WRITER_SHORT_REMINDER as one last part after the task. An assistant's message (any other kind, or none) in any mode but short is the request byte for byte as both writers sent it before short mode existed (tests/note-writer.test.cjs holds that golden).,
  // ]
  function writerRequest(open, data, existing, words = {}) {
    const values = extra => ({ block_mark: NOTE_WRITER_BLOCK_MARK, ...extra }), parts = [], own = String(existing || '').trim(), short = words.mode === 'short';
    const kind = !open.context?.session && (words.kind === 'user' || words.kind === 'call') ? (words.kinds || NOTE_WRITER_KINDS)[words.kind] : null, call = !!kind && words.kind === 'call';
    if (open.context?.session) {
      const title = String(open.context.title || '').trim();
      parts.push(fill(NOTE_WRITER_SESSION_PREAMBLE, values({ session_name: title ? ' “' + title + '”' : '', subject: data.history })));
    } else if (call) {
      const { head, input, output } = callParts(data.item);
      if (input.trim()) parts.push(fill(NOTE_WRITER_CALL_INPUT_PREAMBLE, values({ input })));
      parts.push(fill(kind.item, values({ subject: head })));
      if (output.trim()) parts.push(fill(NOTE_WRITER_CALL_OUTPUT_PREAMBLE, values({ output })));
    } else {
      if (data.history?.trim()) parts.push(fill(NOTE_WRITER_CONVERSATION_PREAMBLE, values({ context: data.history })));
      parts.push(fill(words.item || NOTE_WRITER_ITEM_PREAMBLE, values({ subject: data.item })));
      if (data.after?.trim()) parts.push(fill(NOTE_WRITER_AFTER_PREAMBLE, values({ after: data.after })));
    }
    if (own) parts.push(fill(NOTE_WRITER_EXISTING_PREAMBLE, values({ existing: own })));
    parts.push(fill(words.task || NOTE_WRITER_TASK, values({ existing_rule: (words.rules || NOTE_WRITER_EXISTING_RULES)[own ? 'given' : 'empty'] })));
    if (call) parts.push(fill(NOTE_WRITER_CALL_REMINDER, values({})));
    if (short) parts.push(NOTE_WRITER_SHORT_REMINDER);
    return { system: fill(NOTE_WRITER_SYSTEM_PROMPT + (words.addition || '') + (kind?.addition || '') + (short ? NOTE_WRITER_SHORT_ADDITION : ''), values({})), user: parts.join('\n\n') };
  }
  // The reply's blocks, deterministically: split on the lines that are exactly NOTE_WRITER_BLOCK_MARK (spaces around it
  // allowed); text before the first marker is a block of its own; empty blocks drop out; a reply wrapped whole in one
  // code fence around its markers is unwrapped first. No marker line at all (missing or malformed): the whole reply is
  // one block, never an error.
  function parseBlocks(reply) {
    let text = String(reply ?? '').replace(/\r\n?/g, '\n');
    const mark = NOTE_WRITER_BLOCK_MARK, isMark = line => line.trim() === mark;
    const fenced = text.trim().match(/^```[^\n]*\n([\s\S]*)\n```$/);
    if (fenced && fenced[1].split('\n').some(isMark)) text = fenced[1];
    const blocks = [];
    let lines = [];
    for (const line of text.split('\n')) {
      if (isMark(line)) { blocks.push(lines.join('\n')); lines = []; } else lines.push(line);
    }
    blocks.push(lines.join('\n'));
    return blocks.map(b => b.replace(/^\s*\n/, '').replace(/\s+$/, '')).filter(b => b.trim());
  }
  function utf8Size(text) { try { return new TextEncoder().encode(text).length; } catch (_) { return String(text).length; } }
  function sizeSaid(bytes) { return bytes < 1024 ? bytes + ' bytes' : Math.round(bytes / 1024) + ' KB'; }

  // @beacon[
  //   id=opc-pane@noteEditorWriteNote,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The existing Short/Full note writer and sealed transport: capture the full pre-writer original through the shared edit owner then read this note's own context and show its blocks on the existing picker. Accepted blocks publish atomically with that original through applyResult; a valid result based on older words parks beside later input. Read-only state cancellation screen hold settings prompts and subject-kind composition remain unchanged.,
  // ]
  async function writeNote(open, mode = 'short') {
    if (open.writing) { open.writing.controller.abort(); return 'cancelled'; }
    if (!open.context || open.run || open.saving || open.picker) return 'refused';
    mode = mode === 'full' ? 'full' : 'short';
    const settings = writerSettings(), label = writerLabel(settings), existing = open.box.value;
    keepText(open, { original: existing });
    const controller = new AbortController(), signal = controller.signal, started = Date.now(), release = holdAwake();
    open.writing = { controller, mode }; paintButtons(open);
    const show = (text, error = false) => { if (current === open) say(open, text, error); };
    try {
      show('Claude is writing a ' + mode + ' note (' + label + ')… reading its conversation');
      let data = null, why = '';
      try { data = await noteConversation(open, refineSettings(), signal); }
      catch (e) { if (signal.aborted) throw e; why = e.message || 'unknown error'; }
      if (signal.aborted) throw cancelled();
      const subject = open.context.session ? data?.history : data?.item;
      if (!subject || !subject.trim()) {
        const what = open.context.session ? (data && !data.unavailable ? 'its conversation has no messages yet' : 'its conversation could not be read')
          : 'the item this note is about could not be read';
        const detail = why || data?.unavailable || '';
        show('Claude can’t write this note: ' + what + (detail ? ' (' + detail + ')' : '') + '. Nothing was sent; your note is unchanged.', true);
        return 'refused';
      }
      const kind = open.context.session ? null : subjectKind(data);
      const request = writerRequest(open, data, existing, { mode, kind }), sent = sizeSaid(utf8Size(request.system) + utf8Size(request.user));
      const said = (kind === 'call' ? callSaid(data) : contextSaid(open, data)) + (existing.trim() ? ' and your note’s text' : '');
      open.lastWrite = request;  // for checks: exactly what went
      show('Claude is writing a ' + mode + ' note (' + label + ') ' + said + ', ' + sent + ' in all… it usually takes under a minute.');
      const response = await fetch('/api/note-writer', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ schemaVersion: 1, system: request.system, user: request.user, model: settings.model, effort: settings.thinking }) });
      let reply = null;
      try { reply = await response.json(); } catch (_) { reply = null; }
      if (!response.ok || reply?.schemaVersion !== 1 || typeof reply.text !== 'string') {
        throw new Error(reply?.error || (response.status === 404 ? 'this pane server is older (restart it with start.sh restart)' : 'HTTP ' + response.status));
      }
      if (current !== open) return 'closed';
      let blocks = parseBlocks(reply.text);
      if (!blocks.length) throw new Error('Claude answered with no text');
      if (kind === 'call' && blocks.length > 1) blocks = [blocks.join('\n\n')];  // a tool call is one block, whatever came back
      const seconds = Math.max(1, Math.round((Date.now() - started) / 1000));
      const done = 'Claude wrote ' + (blocks.length === 1 ? 'one ' + mode + ' block' : blocks.length + ' ' + mode + ' blocks') + ' in ' + seconds + ' s (' + label + ', ' + said + ')';
      open.writing = null;
      showPicker(open, blocks, done, mode, existing);
      say(open, done + ': check the ones to keep, then OK.');
      return 'written';
    } catch (e) {
      if (current !== open) return 'closed';
      if (signal.aborted || e.userCanceled || e.name === 'AbortError') { say(open, 'Stopped: Claude’s note was cancelled; your note is unchanged.'); return 'cancelled'; }
      say(open, 'Claude couldn’t write the note: ' + (e.message || 'unknown error') + ' · your note is unchanged.', true);
      return 'failed';
    } finally {
      if (open.writing?.controller === controller) open.writing = null;
      if (current === open) paintButtons(open);
      release();
    }
  }
  // One block's preview, drawn as a note is (Markdown with its line breaks kept), else its exact text.
  function drawBlock(node, text) {
    try {
      if (globalThis.opcItemStars?.renderNote) return void globalThis.opcItemStars.renderNote(node, text);
      if (globalThis.opcMessageMarkdown?.render) return void globalThis.opcMessageMarkdown.render(node, text, true, { breaks: true });
    } catch (_) { /* the exact text below */ }
    node.textContent = text;
  }
  // @beacon[
  //   id=opc-pane@noteEditorPicker,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The existing checked-block picker over the note's working side: retain the writer's captured input through OK so useBlocks can atomically publish the chosen blocks and their full original or park a valid result beside later input. One block starts checked; Cancel/Escape leave the current note unchanged. Nothing is saved until Save; durable Undo and Recovery expose the full alternatives after reload.,
  // ]
  function showPicker(open, blocks, heading, mode, before) {
    const sheet = el('div', 'opc-note-picker'), list = el('div', 'opc-note-picker-list'), actions = el('div', 'opc-note-picker-actions');
    sheet.setAttribute('role', 'dialog'); sheet.setAttribute('aria-label', 'Claude’s blocks');
    const ticks = blocks.map(text => {
      const row = el('label', 'opc-note-block'), tick = el('input'), body = el('div', 'opc-note-block-text opc-note-md');
      tick.type = 'checkbox'; tick.checked = blocks.length === 1; drawBlock(body, text);
      row.append(tick, body); list.append(row);
      return tick;
    });
    const cancel = el('button', 'opc-note-button opc-note-picker-cancel', 'Cancel'), ok = el('button', 'opc-note-button opc-note-picker-ok', 'OK');
    cancel.type = ok.type = 'button'; cancel.title = 'Close the blocks; the note stays as it is';
    ok.title = 'Replace the note’s text with the checked blocks, in order, separated by --- lines (Undo puts the text from before back)';
    const paint = () => { const n = ticks.filter(t => t.checked).length; ok.textContent = 'OK · ' + n + ' of ' + blocks.length; };
    for (const tick of ticks) tick.addEventListener('change', paint);
    cancel.addEventListener('click', () => { closePicker(open); say(open, 'Claude’s blocks were closed; your note is unchanged.'); });
    ok.addEventListener('click', () => {
      const chosen = blocks.filter((_, i) => ticks[i].checked);
      closePicker(open); useBlocks(open, chosen, blocks.length, mode, before);
    });
    actions.append(cancel, ok); sheet.append(el('p', 'opc-note-picker-head', heading + '. Check the ones to keep: OK makes them the note.'), list, actions);
    paint();
    open.picker = sheet; open.work.append(sheet); paintButtons(open);
  }
  function closePicker(open) {
    if (!open.picker) return;
    open.picker.remove(); open.picker = null; paintButtons(open);
  }
  // OK: the checked blocks become the note's text (--- between them); one Undo puts back what was there.
  function useBlocks(open, chosen, total, mode, before = open.box.value) {
    const next = chosen.join('\n\n---\n\n'), kind = mode + ' block' + (total === 1 ? '' : 's');
    const applied = applyResult(open, before, next, 'writer'); open.selection = null;
    try { open.box.setSelectionRange(next.length, next.length); } catch (_) { /* not focusable */ }
    paintButtons(open);
    if (!applied) { say(open, 'Claude’s result is parked beside your later words; Use result brings it back. Nothing is saved until Save.'); return; }
    say(open, (chosen.length ? 'The note is now ' + (chosen.length === total ? (total === 1 ? 'Claude’s ' + kind : 'all ' + total + ' of Claude’s ' + kind) : chosen.length + ' of Claude’s ' + total + ' ' + kind)
      : 'The note is now empty (no block was checked)') + '. Undo puts back the text from before; nothing is saved until Save.');
  }

  // @beacon[
  //   id=opc-pane@noteEditorRefine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The existing note Refine pipeline and read-only controls: begin captures the full original through the shared edit owner then cleanPassage reads this note's own context and provider. applyResult publishes current/original/parked together and parks a valid result if later input exists. Undo survives reopening; failed persistence keeps complete memory and says not kept locally without blocking Save. Chained RA&S saves only an applied result; no Send exists here.,
  // ]
  async function refine(open, mode, chained = false) {
    if (open.run) { open.run.controller.abort(); return 'cancelled'; }
    if (open.writing || open.picker) return 'refused';
    const stopped = text => chained ? 'Refine & Save stopped · ' + text + ' Nothing was saved.' : text;
    const job = begin(open, mode);
    if (job.refused) { say(open, stopped(job.refused), job.error); return 'refused'; }
    const controller = new AbortController(), { core, thinking, passage, what } = job, { original, start, end } = passage;
    open.run = { controller, mode, chained }; paintButtons(open);
    try {
      const { cleaned, next, said } = await cleanPassage(open, job, controller.signal, text => { if (current === open) say(open, text); });
      if (current !== open) return 'closed';
      if (!applyResult(open, original, next, 'refine')) {
        say(open, 'Refine’s result is parked beside your later words; Use result brings it back. Nothing was saved.');
        return 'parked';
      }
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
  //   comment=The existing Refine/After --- then Save menu and passage rules. A verified full edit tuple closes into the existing background job so another note can start immediately; failed local persistence or a keyless note keeps the existing in-window RA&S flow and never refuses Save. Refine's own checks remain the only stops; screen hold afterSave cancellation and read-only behavior stay unchanged.,
  // ]
  function refineAndSave(open, mode = 'break') {
    if (open.run) { if (open.run.chained) open.run.controller.abort(); return Promise.resolve('cancelled'); }
    if (open.saving || open.writing || open.picker) return Promise.resolve('refused');
    if (open.key) {
      const job = begin(open, mode);
      if (job.refused) { say(open, 'Refine & Save stopped · ' + job.refused + ' Nothing was saved.', job.error); return Promise.resolve('refused'); }
      // The text is on this device (its unsaved copy, or the saved note itself) before the window goes: nothing can be lost.
      const kept = writeDraft(open);
      if (kept.outcome !== 'memoryOnly' && kept.witness) return inBackground(open, job);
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
  //   comment=The existing per-note background RA&S lifecycle: capture the edit version caller and passage before closing, publish the complete result/original tuple through applyResult then save with the captured caller. A late ACK settles only that immutable version and never a replacement or another owner. Pending/done row status afterSave screen hold errors and Open remain the existing owners; unique originals and parked results stay recoverable after settlement or reload.,
  // ]
  function inBackground(open, job) {
    const { key, saver, name } = open, controller = new AbortController(), release = holdAwake(), run = { controller, name, receipt: open.edit };
    const reopen = () => globalThis.opcNoteEditor.open({ ...open.args, afterSave: null });
    receipts.add(run.receipt);
    runs.set(key, run); mark(key, 'pending', run);
    // As though Save was tapped: the caller's own after-save first, then the window goes, its text kept on this device.
    try { open.afterSave?.(); } catch (e) { console.error('note after-save', e); }
    close();
    return (async () => {
      let refined = false;
      try {
        const { next } = await cleanPassage(open, job, controller.signal, () => {});
        refined = true;
        receipts.delete(run.receipt);
        if (!applyResult(open, job.passage.original, next, 'refine')) {
          notify('Refine & Save · ' + name + ': the result is parked beside later words; nothing was saved.' +
            (open.edit.outcome === 'memoryOnly' ? ' not kept locally; this page still holds the complete edit.' : ''), { error: true, reopen });
          return 'parked';
        }
        const kept = open.edit.outcome !== 'memoryOnly', captured = open.edit;
        run.receipt = captured; receipts.add(captured);
        let ok, why = 'not saved';
        try { ok = await saver(next); } catch (e) { ok = false; why = e?.message || why; }
        if (ok === false) {
          mark(key, '', run);
          notify('Refine & Save · ' + name + ': refined, but not saved: ' + why + '. ' + (kept ? 'The refined text is kept on this device.' : 'The current result is not kept locally; this page still holds the complete edit. Your text from before Refine is kept on this device.'),
            { error: true, reopen });
          return 'not saved';
        }
        receipts.delete(captured);
        settleEdit(open, captured, next);
        if (open.edit?.outcome === 'memoryOnly' || open.recoveryUnverified) notify('Refine & Save · ' + name + ': saved; recovery is not kept locally. This page still holds its full original and any parked result.', { error: false, reopen });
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
        receipts.delete(run.receipt);
        if (runs.get(key) === run) runs.delete(key);
        if (statuses.get(key)?.run === run && statuses.get(key).status === 'pending') mark(key, '', run);
        release();
      }
    })();
  }
  function undo(open) {
    const u = open.undoState;
    if (!u || open.run || open.writing || open.picker) return;
    const record = open.edit.record;
    if (u.what === 'parked' && record.parked != null) {
      keepText(open, { text: record.parked, parked: open.box.value });
    } else {
      if (record.original === null) return;
      keepText(open, { text: record.original, original: open.box.value }); u.redo = !u.redo;
    }
    open.box.value = open.edit.record.text;
    count(open); paintButtons(open); paintRecovery(open);
    if (u.what === 'parked') { say(open, 'The parked result is in the box; the words it replaced remain in Recovery. Nothing is saved until Save.'); return; }
    if (u.what === 'writer') say(open, u.redo ? 'The text from before Claude’s note is back; Redo brings Claude’s blocks back.' : 'Claude’s blocks are back.');
    else say(open, u.redo ? 'The text from before Refine is back; Redo brings the refined text back.' : 'The refined text is back.');
  }

  // Save and confirmed Delete note share the caller's save path and successful-close lifecycle. An explicit empty text
  // deletes without replacing the box (or its device draft) before success, so a failed delete keeps the edits intact.
  // @beacon[
  //   id=opc-pane@saveNoteEdit,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Save and confirmed Delete keep the existing caller afterSave and successful-close lifecycle. Capture the exact edit version before awaiting the caller and settle it even if its editor was replaced; a newer version or another owner survives. Local failure never refuses the server save and complete recovery stays in memory.,
  // ]
  async function save(open, text = open.box.value) {
    if (open.saving || open.run || open.writing || open.picker) return false;
    const captured = writeDraft(open); receipts.add(captured);
    open.saving = true; paintButtons(open); say(open, 'Saving…');
    try {
      const ok = await open.saver(text);
      if (ok === false) throw new Error('not saved');
      try { open.afterSave?.(); } catch (e) { console.error('note after-save', e); }
      receipts.delete(captured);
      settleEdit(open, captured, text);
      if (current !== open) return true;
      close();
      return true;
    } catch (e) {
      if (current === open) say(open, 'Not saved: ' + (e?.message || 'unknown error') + ' · your text is kept here.', true);
      return false;
    } finally {
      receipts.delete(captured);
      open.saving = false;
      if (current === open) paintButtons(open);
    }
  }

  // @beacon[
  //   id=opc-pane@opcNoteEditor.open,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the one desktop/phone Edit Note window with unchanged caller/context gestures message view length and Delete confirmation. Prefix discovery restores words with their own base; automatic opening non-consumingly copies foreign recovery while explicit Restore can adopt a verified exact version. Only the newest unresolved revision of an edit is automatic current text. A higher-revision text-equals-base record of that edit id, including protected source history finished under the settling tab, shadows older unresolved history so it stays in Recovery and is not offered as the current draft; it does not hide a newer source revision. Durable Undo parked results and all recovery versions use the existing recovery surface without an opening gate. Save/Cancel settle their edit and may finish the exact copied source version; Escape and close keep an unresolved source. Failed local settlement stays memory-only and does not refuse Save. Existing background run refusal and listener retirement remain.,
  // ]
  function open(args = {}) {
    const { title = 'Note', subtitle = '', text = '', key = null, context = null, message = null, save: saver, afterSave = null } = args || {};
    if (typeof saver !== 'function' || !document.body) return false;
    // context.item: a starred item's key (context.call: true when the caller knows it is a tool call, for the buttons' words); context.session:
    // a session's key (and context.title, its name on the row).
    const noteContext = typeof context?.item === 'string' && context.item.startsWith('item:') ? { item: context.item, ...(context.call === true ? { call: true } : {}) }
      : typeof context?.session === 'string' && context.session.startsWith('session:')
        ? { session: context.session, title: typeof context.title === 'string' ? context.title : '' } : null;
    // How a note over the page names it: the window's title, and for an item where it is (a session's title already names it).
    const name = String(title) + (noteContext?.item && subtitle ? ' (' + String(subtitle) + ')' : '');
    if (typeof key === 'string' && runs.has(key)) {
      notify(runs.get(key).name + ' is still being refined and saved (RA&S); open it again once it has saved.');
      return false;
    }
    if (current) close();
    const saved = String(text ?? ''), drafts = readDraft(key);
    // Old immutable snapshots kept for unique originals are shown, but only the newest version of each edit is an
    // automatic current-text candidate. Prefer the unresolved current edit to settled original-only recovery.
    // Explicit Save/Cancel shadows protected source history with a higher-revision text-equals-base record of that
    // same edit id, written under the settling tab so it cannot share the source tab's next physical key. A newer
    // source revision is not older than that marker and stays the automatic candidate.
    const shadowedHistory = entry => entry.record.text !== entry.record.base && drafts.some(other =>
      other.record.id === entry.record.id && other.record.text === other.record.base && other.record.rev > entry.record.rev);
    const latest = drafts.filter(entry => !drafts.some(other => other.record.id === entry.record.id && other.record.owner === entry.record.owner && other.record.rev > entry.record.rev) && !shadowedHistory(entry));
    const selected = latest.find(entry => entry.record.text !== entry.record.base) || latest[0];
    let edit = selected ? edits().restore(selected, { consume: false }) : edits().begin({ targetKind: 'note', key: key || '', base: saved, text: saved });
    // A settled original-only record supplies alternatives, not obsolete current words. Reuse this owner's edit rather
    // than creating a duplicate original on every reopen; foreign automatic recovery is still a non-consuming copy.
    if (selected && selected.record.text === selected.record.base) edit = edits().transition(edit.record.id, { text: saved, base: saved });
    const draft = selected && edit.record, restored = !!draft && draft.text !== saved;
    const layer = el('div', 'opc-note-editor'), panel = el('div', 'opc-note-panel');
    // A note on an item shows that message; on the desktop everything else is the panel's working side, the box's sheets lying over that alone.
    const work = noteContext?.item && !config.sheet ? el('div', 'opc-note-work') : panel;
    layer.dataset.layout = config.sheet ? 'sheet' : 'panel';
    layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', String(title));
    const top = el('div', 'opc-note-top'), heading = el('h2', 'opc-note-title', String(title)), counter = el('span', 'opc-note-count');
    top.append(heading, counter); work.append(top);
    if (subtitle) work.append(el('p', 'opc-note-where', String(subtitle)));
    // ✍️ Claude writes it: only where the note has a subject Claude can read (an item, a session), as two buttons, short
    // first, then full; its model and thinking chip opens the two settings, saved on this device.
    let writeButton = null, writeFull = null, writerChip = null, writerPanel = null;
    if (noteContext) {
      const row = el('div', 'opc-note-writer'), chosen = writerSettings();
      const writer = (mode, cls, how) => {
        const b = el('button', 'opc-note-button ' + cls, WRITER_MODES[mode]); b.type = 'button';
        b.title = 'Claude writes this note for you, on your Claude subscription, as ' + how + ' It reads ' + (noteContext.call ? 'the tool call, its input and its output, and answers with one block, which you keep with OK.'
          : (noteContext.item ? 'the item and its conversation' : 'this session’s conversation') + ' and answers with one or more blocks by topic, and you check the ones to keep.') +
          ' Text already in the note is read as a hint, an instruction or your own words.';
        return b;
      };
      writeButton = writer('short', 'opc-note-write', 'SHORT blocks: each one the topic and the one fact that places it, about a quarter of what it summarizes (✍️ Full keeps the detail).');
      writeFull = writer('full', 'opc-note-write-full', 'FULL blocks: each one a summary that keeps the detail, names, numbers and next steps (✍️ Short gives just the topic and the fact that places it).');
      writerChip = el('button', 'opc-note-button opc-note-writer-chip', writerLabel(chosen) + ' ⚙'); writerChip.type = 'button';
      writerChip.title = 'The model and thinking Claude writes notes with (this device)'; writerChip.setAttribute('aria-expanded', 'false');
      writerPanel = el('div', 'opc-note-writer-settings'); writerPanel.hidden = true;
      const select = (name, list, key) => {
        const wrap = el('label', '', name + ' '), pick = el('select', 'opc-note-writer-' + key);
        for (const [value, text] of list) { const o = el('option', '', text); o.value = value; pick.append(o); }
        pick.value = chosen[key];
        pick.addEventListener('change', () => {
          try { store()?.setItem(WRITER_KEYS[key], pick.value); } catch (_) { /* this window only */ }
          writerChip.textContent = writerLabel(writerSettings()) + ' ⚙';
        });
        wrap.append(pick); return wrap;
      };
      writerPanel.append(select('Model', WRITER_MODELS, 'model'), select('Thinking', WRITER_THINKING, 'thinking'),
        el('small', '', 'Runs on your Claude subscription (the account for new work), as one call that is not saved as a session. Kept on this device.'));
      writerChip.addEventListener('click', () => { writerPanel.hidden = !writerPanel.hidden; writerChip.setAttribute('aria-expanded', String(!writerPanel.hidden)); });
      row.append(writeButton, writeFull, writerChip, writerPanel); work.append(row);
    }
    const box = el('textarea', 'opc-note-text');
    const shown = noteContext?.item ? messageView({ key: noteContext.item, ref: message?.ref, text: message?.text, excerpt: message?.excerpt, box }) : null;
    if (shown) { layer.dataset.message = 'true'; panel.dataset.message = 'small'; panel.append(shown.node); if (work !== panel) panel.append(work); }
    if (restored) work.append(el('p', 'opc-note-restored', 'Unsaved text from ' + clock(draft.at) + ' on this device' +
      (draft.base !== saved ? ' (the saved note has changed since; Save replaces it)' : '') + ' · Cancel drops it.'));
    box.value = restored ? draft.text : saved; box.maxLength = LIMIT; box.spellcheck = true; box.setAttribute('autocapitalize', 'sentences');
    box.setAttribute('aria-label', 'Note'); box.placeholder = 'Why this matters, for later: as many lines as you like.';
    const status = el('div', 'opc-note-status'); status.setAttribute('role', 'status');
    const local = el('small', 'opc-note-local', edit.outcome === 'memoryOnly' ? 'not kept locally' : ''); local.setAttribute('role', 'status');
    const recovery = el('details', 'opc-note-recovery'), recoverySummary = el('summary'), recoveryList = el('div');
    recovery.append(recoverySummary, recoveryList); recovery.style.maxHeight = '25vh'; recovery.style.overflow = 'auto';
    const actions = el('div', 'opc-note-actions'), tools = el('span', 'opc-note-tools'), end = el('span', 'opc-note-end');
    const button = (label, cls, tip) => { const b = el('button', 'opc-note-button ' + cls, label); b.type = 'button'; b.title = tip; return b; };
    const refineButton = button('Refine', 'opc-note-refine', 'Clean up the selection, or the whole note, with your Refine settings' +
      (noteContext?.item ? ' and, as context, the item this note is about and its own conversation'
        : noteContext ? ' and, as context, this session’s whole conversation' : ' (no conversation context)'));
    const afterButton = button('After ---', 'opc-note-after', 'Clean up only the part after the last --- line (or the selection)');
    const undoButton = button('Undo', 'opc-note-undo', 'Put back the text from before the last Refine (once more brings the refined text back)');
    const cancel = button('Cancel', 'opc-note-cancel', 'Close without saving; unsaved text is dropped');
    const deleteButton = button('Delete note', 'opc-note-delete', 'Delete the saved note after confirmation (saves an empty note)');
    deleteButton.hidden = !saved.trim();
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
    tools.append(refineButton, afterButton, undoButton); end.append(cancel, rasSlot, saveButton); actions.append(tools, deleteButton, end);
    const entry = textEntry(box);
    work.append(recovery, entry.node, local, status, actions); layer.append(panel);
    // saver: the caller's save(text), afterSave its own step once saved; saveButton: the window's Save; args: how it was
    // opened (a stopped background Refine & Save's Open brings it back).
    const state = { key: typeof key === 'string' && key ? key : null, context: noteContext, conversation: null, saved: edit.record.base, noteText: saved, edit, local, recovery, recoverySummary, recoveryList,
      saver, afterSave: typeof afterSave === 'function' ? afterSave : null,
      name, args: { title, subtitle, text: saved, key, context, message, save: saver }, layer, work, box, entry, status, count: counter, shown,
      refine: refineButton, after: afterButton, undo: undoButton, ras: rasButton, saveButton, deleteButton, run: null, saving: false,
      undoState: edit.record.parked != null ? { redo: false, what: 'parked' } : edit.record.original !== null ? { redo: false, what: 'recovery' } : null, selection: null,
      write: writeButton, writeFull, writerChip, writerPanel, writing: null, picker: null, opener: activeControl() };
    state.menu = show => { rasMenu.hidden = !show; rasButton.setAttribute('aria-expanded', String(!!show)); };
    // The window's buttons never take focus from the box (the text box's guard): the iOS keyboard and the selection stay.
    for (const b of [refineButton, afterButton, undoButton, cancel, deleteButton, rasButton, rasRefine, rasBreak, saveButton]) b.addEventListener('pointerdown', event => event.preventDefault());
    refineButton.addEventListener('click', () => void refine(state, 'whole'));
    afterButton.addEventListener('click', () => void refine(state, 'break'));
    undoButton.addEventListener('click', () => undo(state));
    cancel.addEventListener('click', () => { settleEdit(state); close(); });
    // RA&S opens its menu, or, while its Refine runs here, cancels it (no menu).
    rasButton.addEventListener('click', () => { if (state.run?.chained) void refineAndSave(state); else state.menu(rasMenu.hidden); });
    for (const [item, mode] of [[rasRefine, 'whole'], [rasBreak, 'break']]) item.addEventListener('click', () => { state.menu(false); if (!rasButton.disabled) void refineAndSave(state, mode); });
    // A press anywhere else in the window closes the menu.
    layer.addEventListener('pointerdown', event => { if (!rasMenu.hidden && !rasSlot.contains(event.target)) state.menu(false); }, true);
    saveButton.addEventListener('click', () => void save(state));
    deleteButton.addEventListener('click', () => { if (!deleteButton.disabled && !deleteButton.hidden && globalThis.confirm('Delete this note?')) void save(state, ''); });
    for (const [b, mode] of writeButton ? [[writeButton, 'short'], [writeFull, 'full']] : []) {
      b.addEventListener('pointerdown', event => event.preventDefault());
      b.addEventListener('click', () => void writeNote(state, mode));
    }
    box.addEventListener('input', () => { writeDraft(state); count(state); remember(state); });
    recovery.addEventListener('toggle', () => { if (recovery.open) paintRecovery(state); });
    state.onStorage = event => { if (event.key === null || event.key?.startsWith(DRAFTS)) paintRecovery(state); };
    window.addEventListener('storage', state.onStorage);
    for (const type of ['select', 'keyup', 'pointerup', 'focus']) box.addEventListener(type, () => remember(state));
    state.onSelection = () => remember(state);
    document.addEventListener('selectionchange', state.onSelection);
    // Escape first, before the page's own (which would close a ★ list under the window): it closes RA&S's menu, else the
    // window, keeping unsaved text. Every Send shortcut saves (Ctrl/⌘+Enter, F4, Shift+F11; app.js `wire` lists them), heard
    // first so that none reaches the page's Send and posts the draft under this window. Alt+R (app.js `refineKey`'s test) is
    // this window's own Refine button, for the same reason: the page's Refine would rewrite that hidden draft.
    state.onKey = event => {
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation();
        if (state.picker) { closePicker(state); say(state, 'Claude’s blocks were closed; your note is unchanged.'); }
        else if (!rasMenu.hidden) state.menu(false); else close();
      }
      else if ((event.key === 'Enter' && (event.ctrlKey || event.metaKey)) || (event.key === 'F11' && event.shiftKey) || (event.key === 'F4' && !event.ctrlKey && !event.altKey)) {
        event.preventDefault(); event.stopPropagation(); void save(state);
      }
      else if (event.altKey && !event.ctrlKey && /^r$/i.test(event.key)) { event.preventDefault(); event.stopPropagation(); refineButton.click(); }
    };
    window.addEventListener('keydown', state.onKey, true);
    current = state;
    paintButtons(state); count(state); paintRecovery(state);
    document.body.classList.add('opc-note-open'); document.body.append(layer);
    // Into the box at once, inside the tap, so the phone's keyboard comes up; the caret at the end of the note.
    try { box.focus({ preventScroll: true }); box.setSelectionRange(box.value.length, box.value.length); } catch (_) { /* not focusable yet */ }
    box.scrollTop = box.scrollHeight;
    return true;
  }
  // What has the focus, through the frame it sits in: the desktop's rows open this window in the page around their frame.
  function activeControl() {
    let active = document.activeElement;
    try { while (active?.contentDocument?.activeElement) active = active.contentDocument.activeElement; } catch (_) { /* another origin */ }
    return active;
  }
  // Close stops foreground work and listeners without clearing unsent recovery. Successful settlement has already
  // affected only its captured edit; memory-only recovery is named honestly and remains available in this page.
  function close() {
    const open = current;
    if (!open) return false;
    current = null;
    open.run?.controller.abort(); open.writing?.controller.abort(); open.shown?.abort(); open.entry.abort();
    window.removeEventListener('keydown', open.onKey, true);
    window.removeEventListener('storage', open.onStorage);
    document.removeEventListener('selectionchange', open.onSelection);
    open.layer.remove();
    if (open.edit?.outcome === 'memoryOnly' || open.recoveryUnverified) notify(open.name + ': not kept locally; this page still holds the complete edit. A reload cannot recover memory-only words.',
      { reopen: () => globalThis.opcNoteEditor.open({ ...open.args, afterSave: null }) });
    if (open.edit && open.edit.record.text === open.edit.record.base && open.edit.record.original === null && open.edit.record.parked == null)
      edits().clear(open.edit.record.id, open.edit.witness);
    if (!document.querySelector('.opc-note-editor')) document.body.classList.remove('opc-note-open');
    // Back to the button that opened it (never a text field: that would raise a keyboard again).
    if (open.opener?.isConnected && open.opener.tagName === 'BUTTON') try { open.opener.focus({ preventScroll: true }); } catch (_) { /* gone */ }
    return true;
  }
  // ⌨ in either window acts inside the lift's trusted event even with the keyboard down (m.js's rule). ⤢ in this window
  // keeps its shared tap rule; the window's other buttons keep the click they have always had.
  if (globalThis.addEventListener) liftTaps(event => {
    const button = event.target.closest?.('.opc-note-kbd'), activate = button && keyboardButtons.get(button);
    if (activate) return { control: button, activate };
    return current && config.sheet && keyboardUp(current.box) && current.layer.contains(event.target) ? event.target.closest?.('.opc-msg-grow') : null;
  });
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
    // The pieces the reply view (reply.js) shares with this window, so neither keeps a copy: this browser's Refine settings,
    // prompts and dictionary, a turn's context read, Claude's model, request and reply parser, what kind of subject a context holds and a
    // call's parts and words, a block's drawing, the note over the page, the message in view and the phone's tap rule.
    engine: Object.freeze({ refineSettings, refineParts, dictionary, noteConversation, contextSaid, writerSettings, writerLabel, writerRequest, parseBlocks,
      subjectKind, callParts, callSaid, sizeSaid, utf8Size, drawBlock, notify, holdAwake, messageView, textEntry, keyboardUp, liftTaps }),
    // For checks: what the open window holds.
    text: () => current?.box.value ?? null,
    request: () => current?.lastRequest ?? null,
    // For checks: Claude writes the note's last request (system, user) and the reply parser.
    writeRequest: () => current?.lastWrite ?? null,
    blocks: parseBlocks,
  });
})();
