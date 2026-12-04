/* The Edit Note window: one multi-line editor for a session's note and a starred (or unstarred) tool call's or message's
 * note alike, opened with opcNoteEditor.open({title, subtitle, text, key, context, save, afterSave}). Over the whole visible screen on the
 * phone (/m: the --m-viewport-top / --m-viewport-height that m.js keeps on the keyboard's edge, as the ★ sheet and the
 * maximized text box use), a large panel on the desktop. It is created on document.body when it opens and removed when
 * it closes, so nothing is ever left hidden over the page, and no list redraw (the Programs tree, the ★ list's
 * paintList) can reach the text. The phone's Programs frame opens it here, in /m, through its parent.
 *
 * Unsaved text, full originals and parked results use the shared C8 edit-record owner, in this origin's existing note
 * prefix: each version is written once under its own key, never one mutable slot per note. Save, Cancel and a
 * background acknowledgement settle only the exact version they captured. Escape, a reload or a closed page keeps the
 * words, and the next open offers them back with that draft's own base, without consuming another editor's copy. Save
 * calls the caller's save(text, capture) with the base this buffer began from and one operation id (the same id, retry
 * true, when a reply never arrived); afterSave runs only for that operation's acknowledgement. That acknowledgement
 * does not close a reopened editor or settle its later words. A failed local write keeps the complete record in memory
 * and quietly says not kept locally, without blocking Save. A failure or a lost reply keeps the window open with the
 * text and says why, without inventing an unsaved result. Delete note asks once, then saves empty text through that
 * same path; it is offered only for a saved note.
 * Refine cleans the note (the selection, or the whole note; After --- uses the shared break rule) with this
 * browser's Refine settings and prompts (opcRefineCore) and, as read-only context, for a starred item's note (open's
 * context.item) the item and its own conversation, for a session's note (context.session) that session's whole
 * conversation, with Cancel while it runs and one Undo; a region Refine is followed by the 🧱 background structure pass
 * (noteStructure: headings and paragraphs, never his words), and Save waits for one running. RA&S (Refine or After ---, then Save) does both in one tap: the
 * window closes at once and the note is refined and saved in the background, its text on this device until it has
 * saved; only that operation's acknowledgement runs afterSave and clears its own draft. A failure says so in a note
 * over the page, naming the note, with Open to bring its text back. Meanwhile the
 * note's row is outlined wherever it is shown (status/subscribe: the row painters paint data-note-pending), then a brief
 * done cue once it has saved.
 * ✍️ Claude writes it (a note with a subject: context.item, context.session, or a View note's context.view) asks Claude, on Dan's subscription
 * (POST /api/note-writer, one sealed Claude Code call), to write the note itself from the same context Refine reads, as
 * one or more blocks by meaning (the prompt is fixed in refine-defaults.js, NOTE_WRITER_*); two buttons start it, ✍️ Short
 * (the prompt plus NOTE_WRITER_SHORT_*: each block about a quarter of what it summarizes) and ✍️ Full (the prompt alone,
 * as it always was). Dan's own message adds one section (NOTE_WRITER_USER_ADDITION); a tool call sends its input and output in the
 * places of the conversation before and after it and comes back as exactly one block (NOTE_WRITER_CALL_*). The window stays open, and
 * the blocks come back on a picker, one checkbox each: OK replaces the note
 * with the checked blocks separated by --- lines (Undo puts the text from before back), Cancel changes nothing. Every block begins
 * with one of the three fixed label lines (refine-defaults.js NOTE_WRITER_LABELS: **Opening overview:**, **Dan's words:**,
 * **Topic summary:**), and a note whose blocks are all strictly labelled is saved with one non-visible checksum envelope header
 * (writerNoteText: <!-- app-note-parts:v1 sha256=HEX -->, the hash of the exact body after it), so the memory ingest can split a
 * freshly generated note and still detect a later manual edit; a legacy or unlabelled reply is saved exactly as before, with no
 * envelope and no warning. RA&S's menu also
 * offers ✍️ Full (or Short), then Save (writeAndSave): the window closes at once and every block is saved as the note in the
 * background, RA&S's own background run carrying Claude's text instead of Refine's. A View note's subject is the renders of its
 * outer history (viewRenders); its Refine reads nothing, as before.
 * The message in view (messageView, shared with the reply view): a window on an item shows that message, rendered, whole and scrollable,
 * beside the box on the desktop and between the buttons and the box on the phone, with a toggle to a larger view that leaves the box its
 * focus. A session's note has no one message, so its window stays as it is.
 */
(() => {
  'use strict';
  const DRAFTS = 'opc_note_draft_v1:', LIMIT = 16000;
  // The one resolver's storage adapter (refine-settings.js): this window reads the same
  // origin-local keys through it; no default table of its own remains in this file.
  const resolverStorage = {
    getItem: (key) => setting(key, null),
    setItem: (key, value) => { store()?.setItem(key, value); },
    removeItem: (key) => { try { store()?.removeItem(key); } catch (_) {} },
  };
  // sheet: the phone's whole-screen layout (m.js configures it); setup: where this page enters the Refine key; awake: the
  // page's screen hold for a Refine & Save (m.js holdScreenAwake: it answers its release).
  const config = { sheet: false, setup: 'the editor’s ⚙ Refine settings (desktop)', awake: null, notify: null, structureClock: null };
  let current = null;  // the one open window
  // RA&S's background runs by note key: one per note (its window cannot open again until it has landed), any number of
  // notes at once. Each lives in this page; a reload or a closed page ends it, its text kept on this device.
  const runs = new Map();
  // A closed presentation with audio still arriving keeps its existing edit object and controls, not another text store.
  // Reopening that note reattaches the same window, so failed audio still has its recorder's Retry button.
  const closedDictation = new Map();
  // What a note's row shows meanwhile (status): 'pending' from the window's close until the save lands, then 'done' for
  // DONE_MS, then nothing; a failure sets 'failed' (red) until the note is opened — its reason went to the host's status
  // line. Row painters read it as they paint and hear every change through subscribe, so the outline survives any repaint.
  const DONE_MS = 1600, statuses = new Map(), watchers = new Set();
  // Claude writes the note: its model and thinking, per device (stored like the Refine settings); Opus 5.5 at medium by
  // default, quality and speed both mattering while Dan waits for the blocks. One table, in the resolver.
  const WRITER_MODELS = opcRefineResolver.WRITER_MODEL_OPTIONS;
  const WRITER_THINKING = opcRefineResolver.WRITER_THINKING_OPTIONS;
  const WRITER_KEYS = opcRefineResolver.WRITER_KEYS, WRITER_DEFAULTS = opcRefineResolver.WRITER_DEFAULTS;
  // ...and how long: two modes, each its own button, so each tap says which and none is kept: short (the prompt plus
  // NOTE_WRITER_SHORT_*, the first button) or full (the prompt alone, as it always was).
  const WRITER_MODES = { short: '✍️ Short', full: '✍️ Full' };
  // The message in view: drawn in the tap up to DRAW_AT_ONCE characters, just after it beyond that, so a long message never delays the
  // keyboard; past MARKDOWN_LIMIT its exact text (item-stars.js's bound on a message rendered whole). MESSAGE_BUDGET: the least of its
  // conversation the note-context route will send with it (bytes).
  const DRAW_AT_ONCE = 32 * 1024, MARKDOWN_LIMIT = 1024 * 1024, MESSAGE_BUDGET = 5 * 1024;
  // A View note's ✍️ reads its renders up to this many characters in all (about 180K tokens by the boom's measure, characters ÷ 2.2):
  // one sealed writer call then answers in a minute or two, well inside its time limit, with no gatherer.
  const VIEW_BUDGET = 400 * 1000;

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
  function newOperationId() {
    try { if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID(); } catch (_) { /* no UUID here */ }
    return 'op-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
  }
  // One submitted text whose reply never arrived, per note key. A resend of that text reuses the id and sets retry.
  const unsettled = new Map();
  // One complete tuple per opportunity. The record owner keeps failed writes in memory; the DOM is not a second store.
  // The edit's identity is that record's id. A verified write is what lets RA&S close into the background.
  function keepText(open, patch = {}) {
    const result = edits().transition(open.edit.record.id, { text: open.box.value, ...patch });
    open.edit = result;
    if (open.local) open.local.textContent = result.outcome === 'memoryOnly' ? 'not kept locally' : '';
    return result;
  }
  function writeDraft(open) { return keepText(open); }
  function replyReceived(error) {
    if (!error) return true;
    if (error.received === false || error.status === 0) return false;
    if (error.received === true || (typeof error.status === 'number' && error.status > 0)) return true;
    // A fetch that never got a response is a TypeError. A saver's own Error is a decided failure.
    return error.name !== 'TypeError';
  }
  // The captured edit this Save submits. Same text after an unacknowledged attempt keeps its id and retry; any other
  // Save, including a further edit, allocates a fresh id. A reopened uncertain edit carries that id even when the
  // page allocated no new unsettled row. baseOverride is only for a caller that already knows the buffer's own base.
  // A version choice passes no base, so the missing-base save keeps the prior current.
  function submission(open, text, baseOverride) {
    const submitted = String(text ?? ''), key = open.key;
    const prior = key ? unsettled.get(key) : null;
    const same = !!(prior && prior.text === submitted && prior.editId === open.editId);
    const carried = !same && open.carriedOperationId && open.carriedText === submitted && (!prior || prior.text !== submitted);
    const base = baseOverride !== undefined ? baseOverride : open.base;
    const capture = { text: submitted, operationId: same ? prior.operationId : carried ? open.carriedOperationId : newOperationId(),
      retry: same || !!carried, editId: open.editId, key, ...(typeof base === 'string' ? { base } : {}) };
    if (key) unsettled.set(key, { operationId: capture.operationId, text: submitted, editId: open.editId, base: capture.base });
    return capture;
  }
  function settleSubmission(capture, received) {
    if (!capture.key) return;
    const prior = unsettled.get(capture.key);
    if (prior?.operationId !== capture.operationId) return;
    if (received) unsettled.delete(capture.key);
  }
  // Old callbacks still receive the text. The capture is the second argument, so a known saver cannot miss its base/id
  // by reading only the text. A false return is a received failure, not a lost reply.
  async function callSaver(saver, capture) {
    try {
      const result = await saver(capture.text, capture);
      if (result === false) { settleSubmission(capture, true); const error = new Error('not saved'); error.received = true; throw error; }
      settleSubmission(capture, true);
      return result && result !== true ? result : { ok: true };
    } catch (error) {
      settleSubmission(capture, replyReceived(error));
      throw error;
    }
  }
  // Save/Cancel and an acknowledgement settle the captured version, not whichever edit now occupies this note or window.
  // An original or parked result remains protected, with settled current words, rather than being discarded to make a
  // count look small. A same-document replacement still sharing this exact revision gets its own record first, so the
  // acknowledgement cannot delete the live edit that replacement is about to type into.
  // @beacon[
  //   id=opc-pane@settleNoteEdit,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Settle only a captured note edit: exact clear for acknowledged unsent words or one complete settled tuple retaining unique originals and parked results. Explicit Save, Cancel, Delete and Send, and that operation's acknowledgement, end that edit's take-over set through the owner, including a lingering equal-text copy whose recovered words are the note this buffer stands on. A resolved equal-text copy is finished before the acknowledgement closes the window, so that unstored record still reaches the finish; an untyped Save and Delete included. A typed copy is finished after close, as before. A resolved copy of those saved words is not reported as not kept locally, including when the captured source is already gone. When the recovered words are not that note, the finish still waits for a durable tuple with the recovered base, and leaves protected words in Recovery rather than as the next automatic draft; failure keeps the set and does not refuse Save. A same-document replacement still on that revision receives its own record before the acknowledgement clears it, so the reopened window stays usable. If that replacement still holds the saved words, the new record's base is those words, so the next Save posts them and they are not left as an unsaved draft; the acknowledgement does not close that window or change its box, words or focus. A newer revision is never rebased or cleared by an older Save ACK; failed local settlement remains in memory.,
  // ]
  function settleEdit(open, captured = open.edit, settled = open.noteText) {
    // Explicit Save/Cancel and that operation's acknowledgement only. Opening, Escape and close do not call this.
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
      const text = replacement.box ? replacement.box.value : held.text;
      const savedThese = typeof settled === 'string' && text === settled;
      replacement.edit = edits().begin({
        targetKind: held.targetKind, key: held.key, base: savedThese ? settled : held.base,
        text, original: held.original, parked: held.parked,
      });
      replacement.editId = replacement.edit.record.id;
      replacement.saved = replacement.edit.record.base;
      replacement.base = replacement.edit.record.base;
      if (savedThese) {
        replacement.noteText = settled;
        if (replacement.args) replacement.args.base = replacement.base;
      }
      if (replacement.local) replacement.local.textContent = replacement.edit.outcome === 'memoryOnly' ? 'not kept locally' : '';
    }
    let settledOk;
    if (captured.record.original !== null || captured.record.parked != null) {
      open.edit = edits().transition(captured.record.id, { text: settled, base: settled });
      if (open.local) open.local.textContent = open.edit.outcome === 'memoryOnly' ? 'not kept locally' : '';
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
  //   comment=The shared note editor's on-demand recovery surface: all prefix-discovered versions and full original/parked words with explicit durable-copy-first Restore retaining the recovered base. No chooser gate or record cap; storage failures keep the complete memory tuple and stay visible. A restored edit keeps that record's id and base for the next Save.,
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
          const restored = edits().restore(entry, { consume: true, displaced: open.edit });
          open.edit = restored; open.saved = restored.record.base; open.base = restored.record.base; open.editId = restored.record.id;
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
  // A note's outcome away from its window (a background Refine & Save that stopped, a note still on its way) goes to
  // the host page's status line through configure({notify}) — /m's notice() into Status messages with the red ⋯, the
  // desktop status node, the sessions frame's line under the list (Dan, 2026-11-21: no floating note toast, which sat
  // over the header's pane buttons). A failure also keeps that note's row marked failed (red, data-note-pending)
  // until the note is opened; the row's own ✎/📝 is the way back, its words kept on this device.
  function notify(text, { error = false } = {}) {
    const fn = config.notify;
    if (typeof fn === 'function') { try { fn(text, error); } catch (_) { /* the host's line, never ours */ } }
    else { try { console.warn('note-editor: ' + text); } catch (_) { /* no console */ } }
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
  // A window's Refine key (this one's and the reply view's): app.js's Alt+R (`refineKey`, Shift too) and its RA&S key
  // Ctrl+Alt+Shift+R (`rasKey`), so neither reaches the page's draft under the window.
  function refineKey(event) {
    return event.altKey && !event.ctrlKey && /^r$/i.test(event.key)
      || event.ctrlKey && event.altKey && event.shiftKey && !event.metaKey && (event.code === 'KeyR' || /^r$/i.test(event.key));
  }

  // @beacon[
  //   id=opc-pane@noteEditorSpent,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=What one billed Refine call from this window or the reply view cost: its cost goes once onto the grand total under the editor's Refine tab (app.js opcRefineTotal: this page's, or for a session note's window in the sessions frame its parent's), as the main box's own calls do; a page that keeps no total (the phone) adds nothing. Answers the call's cost and measured cache read/write in the main box's words (' · ~$0.00421 · cache: read 0 · wrote 12.3K'), or '' when the provider reported neither.,
  // ]
  function spent(result) {
    const cost = result?.cost, priced = typeof cost === 'number' && !isNaN(cost);
    if (priced) {
      let total = null;
      try { total = globalThis.opcRefineTotal || (globalThis.parent !== globalThis ? globalThis.parent?.opcRefineTotal : null); } catch (_) { /* another origin */ }
      try { total?.add?.(cost); } catch (_) { /* the total is the editor's: it never fails this Refine */ }
    }
    const core = globalThis.opcRefineCore, cache = typeof core?.cacheSummary === 'function' ? core.cacheSummary(result?.cache) || '' : '';
    const bits = [...(priced ? [(result.estimated ? '~$' : '$') + (cost < 0.01 ? cost.toFixed(5) : cost.toFixed(4))] : []), ...(cache ? [cache] : [])];
    return bits.length ? ' · ' + bits.join(' · ') : '';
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
  //   comment=The phone's shared reply and note text-box wrapper: a reserved right column with the main box's ⌨ only while the measured keyboard is down. ⌨ is m.js's ⌨ event for event: its cancelled press keeps the field's focus; its own touch pointerup (a finger that stayed within 12 px) runs the end-caret scroll and focus synchronously even when iOS sends no click; and its click when one comes (a touch's or a mouse keyboard or VoiceOver activation) runs it again and is never swallowed: the lift alone left a blank keyboard on Dan's iPhone in the reply box (303). It is not on liftTaps. A focus alone never hides it; measured contraction does, and a full viewport reveals it even with stale focus; a rotation retires the tap's old height. End scrolling follows the keyboard resize until Dan navigates scrolls or blurs. Desktop keeps the original textarea alone; abort removes the window's resize listeners.,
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
    // m.js's ⌨, event for event: the press is cancelled (the field keeps any focus it has), a touch's lift focuses at once
    // (iOS may send no click), and the click, when one comes, focuses again. That click is never swallowed: with the lift's
    // focus alone the reply box's ⌨ raised a blank keyboard on Dan's iPhone every time (303), while the main box's ⌨, which
    // focuses in both, brings Wispr Flow back. A finger that moved off the tap acts on nothing.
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
    keyboard.addEventListener('click', resume);  // a touch whose click does come, a mouse, the keyboard, VoiceOver
    for (const type of ['pointerdown', 'keydown', 'wheel', 'touchmove', 'blur']) box.addEventListener(type, () => { endPin = false; }, { passive: true });
    globalThis.visualViewport?.addEventListener('resize', fit); globalThis.addEventListener('resize', fit);
    node.append(box, keyboard); fit();
    return { node, abort() { globalThis.visualViewport?.removeEventListener('resize', fit); globalThis.removeEventListener('resize', fit); } };
  }

  // ---- the message in view.
  // The message a window answers, for showing only: note-context by key (and ref, a turn never starred) with subject=whole and the smallest
  // budget, a read of its own, so Refine's context and its status line never hear of it. A message comes whole, without the route's head line;
  // a tool call as the note's Refine reads it, its long input and output cut head and tail by the server, so a phone never fetches a huge output.
  // Completeness is the server's: oversize, partial with its reason, or a preview. This view does not walk a span.
  async function readMessage(key, ref, signal) {
    const query = new URLSearchParams({ key, ...(ref ? { ref } : {}), subject: 'whole', historyMode: 'budgeted', budgetBytes: String(MESSAGE_BUDGET) });
    const response = await fetch('/api/item-stars/note-context?' + query, { cache: 'no-store', credentials: 'same-origin', signal });
    let data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    if (!response.ok || data?.schemaVersion !== 1) throw new Error(data?.error || (response.status === 404 ? 'this pane server has no copy of it' : 'HTTP ' + response.status));
    const item = typeof data.item === 'string' ? data.item : '', call = data.kind === 'call', text = call ? item : item.slice(item.indexOf('\n') + 1);
    if (!text.trim()) throw new Error('no text of it was kept');
    const said = call ? (data.itemCut ? 'The middle of a long input or output is left out here; ⤢ Expand on its ★ Starred entry reads it whole.' : '')
      : data.availability === 'oversize' ? 'Too large to save whole: what the reader allowed is kept.'
      : data.completeness?.status === 'partial' ? 'Only part of this message could be read: ' + (data.completeness.reason || 'the reader could not prove both ends')
      : data.completeness === 'preview' ? 'Only a preview of this message could be read.' : '';
    return { call, text, said };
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

  // ---- Refine's settings and prompts, read fresh at each tap through the one resolver
  // (refine-settings.js): the desktop editor's own when this page can see it (app.js
  // opcRefineSettings, itself a resolver delegate — Read Aloud uses it the same way), else
  // this browser's saved ones. The shape is the editor page's adapter shape.
  function refineSettings() {
    for (const w of [globalThis, globalThis.parent]) {
      try { const s = w?.opcRefineSettings?.(); if (s && typeof s.provider === 'string') return s; } catch (_) { /* another origin */ }
    }
    const r = opcRefineResolver.resolveRefineSettings(resolverStorage, 'note');
    return { provider: r.provider, model: r.model, apiKey: (setting('refine_' + r.provider + '_api_key', '') || '').trim(),
      thinking: r.thinking, outputTokens: r.outputTokens, historyMode: r.historyMode, budgetKb: r.budget,
      invalidFields: r.invalidFields, provenance: r.provenance };
  }
  // A starred item's note: the item and its own conversation (never the current Manager's); a session's note: that
  // session's whole conversation. Read for every job through the one context service (GET
  // /api/item-stars/note-context, key item:… or session:…) with this browser's Refine context choice (whole or
  // budgeted, the one budget). A Reply keeps the subject whole; for a handoff it asks for the whole surroundings
  // too. Nothing is kept on the window, so a conversation that once answered unavailable, or has grown since, is
  // read again. Rejects with why; ordinary Refine says so and goes on.
  let contextServiceInstance = null;
  function contextService() {
    return contextServiceInstance || (contextServiceInstance = opcContextService.create());
  }
  async function noteConversation(open, settings, signal) {
    if (open.context?.view) return viewRenders(open, signal);
    const surroundings = open.context.surroundings;
    const mode = !surroundings && settings.historyMode === 'budgeted' ? 'budgeted' : 'whole';
    // The budget arrives resolved (5–400 KiB valid, an invalid saved value already substituted
    // and marked by the resolver): no silent clamp here anymore.
    const choice = {mode, budgetBytes: settings.budgetKb * 1024};
    if (open.context.session) return contextService().readSessionNoteHistory(open.context.session, choice, {signal});
    return contextService().readAroundTurn(open.context.item, choice,
      {ref: open.context.ref || null, whole: !!open.context.whole, surroundings: !!surroundings, signal});
  }
  // @beacon[
  //   id=opc-pane@noteEditorViewRenders,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A View note's subject for ✍️ (context.view from view-history.js noteSubject: a saved view's or a Recent root's outer history): every render of it, the root then each handle opened from it in the order Dan opened them, read through View's own POST /api/glimpse/render three at a time, each whole up to its share of VIEW_BUDGET (fitRenders: small renders whole, the rest cut head and tail with a marked line) and joined under ===== RENDER n of N ===== lines, the one Dan stood at marked. Read once per window, deterministically, no gatherer: about 180K tokens at most, so the sealed writer answers in a minute or two. An unreadable render stays as its name and why; none readable rejects with why. Refine never reads it.,
  // ]
  async function viewRenders(open, signal) {
    if (open.conversation?.ask === 'view') return open.conversation.data;
    const view = open.context.view;
    let material = view.renders ? view : null;
    if (!material) { try { material = await view.material?.(); } catch (e) { if (signal.aborted) throw e; material = null; } }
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
    const out = new Array(renders.length);
    let next = 0;
    await Promise.all(Array.from({ length: Math.min(3, renders.length) }, async () => { while (next < renders.length) { const i = next++; out[i] = await read(renders[i]); } }));
    if (signal.aborted) throw cancelled();
    const readable = out.filter(o => o.text.trim()).length;
    if (!readable) throw new Error('none of its renders could be read (' + (out[0]?.why || 'unknown error') + ')');
    const fitted = fitRenders(out.map(o => o.text), VIEW_BUDGET), n = renders.length;
    const item = renders.map((r, i) => '===== RENDER ' + (i + 1) + ' of ' + n + ' · ' + r.label + (r.here ? ' · where Dan stopped' : '') +
      (out[i].why ? ' · not readable: ' + out[i].why : fitted[i].cut ? ' · cut to fit' : '') + ' =====' + (fitted[i].text ? '\n' + fitted[i].text : '')).join('\n\n');
    const data = { schemaVersion: 1, kind: 'view', item, history: '', after: '', historyBytes: 0, afterBytes: 0,
      view: { read: readable, total: n, cut: fitted.filter(f => f.cut).length, bytes: utf8Size(item) } };
    open.conversation = { ask: 'view', data };
    return data;
  }
  // Each render whole up to an equal share of the budget, what a smaller one leaves going to the larger ones; past its share a render
  // keeps its first two thirds and its last third around one marked line, never a split character.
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
  // open's context.view (view-history.js noteSubject): its renders now ({label, request, here?} each), or material() reading them when the
  // writer starts (a Recent root whose trail is not at hand); the root's name for the writer's heading. Anything else: no View subject.
  function viewContext(view) {
    if (!view || typeof view !== 'object' || !(Array.isArray(view.renders) || typeof view.material === 'function')) return null;
    return { view: { title: typeof view.title === 'string' ? view.title : '', ...(Array.isArray(view.renders) ? { renders: view.renders } : { material: view.material }) } };
  }
  // What went with the note, for the status line: "with 32 KB of its conversation", "with the noted item (conversation
  // unavailable)", "(conversation unavailable)" (a session's note: its conversation, or unavailable); a note opened with
  // no context says "(no conversation context)", and so does a View note's Refine; its writer says "with 4 View renders (38 KB)".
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
  function paintThinkingWarning(open) {
    const core = opcRefineCore, level = refineSettings().thinking, run = open.run;
    core.thinkingWarning(run && !run.chained && run.mode === 'whole' ? '' : level, open.refine);
    core.thinkingWarning(run && !run.chained && run.mode === 'break' ? '' : level, open.after);
    core.thinkingWarning(run?.chained ? '' : level, open.ras);
    core.thinkingWarning(level, ...open.rasChoices);
    if (!open.write) return;
    const writer = writerSettings();
    core.thinkingWarning(open.writing?.mode === 'short' ? '' : writer.thinking, open.write);
    core.thinkingWarning(open.writing?.mode === 'full' ? '' : writer.thinking, open.writeFull);
    core.thinkingWarning(writer.thinking, ...open.writeThen);
    open.writerChip.textContent = writerLabel(writer) + ' ⚙';
    for (const key of ['model', 'thinking']) open.writerPanel.querySelector('.opc-note-writer-' + key).value = writer[key];
  }
  globalThis.opcRefineCore?.watchThinkingWarning(() => { if (current) paintThinkingWarning(current); });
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
    open.saveButton.disabled = busy; open.deleteButton.disabled = busy; open.box.readOnly = open.saving || writing || (running && !open.run.dictated);
    if (open.write) {
      for (const [button, mode] of [[open.write, 'short'], [open.writeFull, 'full']]) {
        const mine = open.writing?.mode === mode;
        button.textContent = mine ? 'Stop Claude' : WRITER_MODES[mode];
        button.disabled = running || open.saving || !!open.picker || (!!open.writing && !mine);
      }
      open.writerChip.disabled = writing;
      if (writing) open.writerPanel.hidden = true;
    }
    paintThinkingWarning(open);
  }

  // What a Refine starts from, read from the window at the tap: this browser's settings and the passage (opcRefineCore.passage:
  // including the shared break rule for After ---), or {refused, error} saying why not.
  function begin(open, mode, region = null, doubted = null) {
    const core = globalThis.opcRefineCore;
    if (!core?.buildRequest || !core.callWithRetry || !core.passage) return { refused: 'Refine is not available on this page; your note is unchanged.', error: true };
    const settings = refineSettings();
    if (!settings.apiKey) return { refused: 'Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '. Your note is unchanged.', error: true };
    const { start: from, end: to } = region || selection(open), passage = core.passage(region?.value ?? open.box.value, from, to, mode === 'break');
    if (!passage.original.trim()) return { refused: 'Nothing to Refine yet.' };
    if (!passage.transcription.trim()) return { refused: passage.sinceBreak ? 'Nothing after the last break line (---, ... or …); your note is unchanged.' : 'The selection is empty; your note is unchanged.' };
    const thinking = core.THINK_LEVELS?.includes(settings.thinking) ? settings.thinking : 'medium';
    keepText(open, { original: passage.original });
    return { core, settings, thinking, passage, doubt: region ? core.doubtedWords(passage.transcription, doubted) : '',
      what: passage.sinceBreak ? 'the part after the last break line (---, ... or …)' : passage.usingSelection ? 'the selection' : 'the whole note' };
  }
  const cancelled = () => Object.assign(new Error('Refine canceled.'), { userCanceled: true });
  // One Refine of a begun passage, the window's and a background Refine & Save's alike: the note's context first
  // (noteConversation, kept on `open`, the window's state whether or not it is still on screen), then the request and the
  // provider call, its cost on the grand total (spent). Resolves {cleaned, next: the whole note with the passage replaced,
  // said: what went, paid: what it cost}; rejects on a failure or once `signal` aborts. progress(text) hears its status lines.
  async function cleanPassage(open, job, signal, progress) {
    // A job that brings its own text (✍️ → Save: Claude's blocks, writtenNote) rides the same background save as RA&S.
    if (job.produce) return job.produce(signal);
    const { core, settings, thinking, passage, what } = job, { original, usingSelection, start, end, transcription } = passage;
    let data = null;
    // A View note's renders are its writer's subject, never Refine's context: its Refine reads nothing, as before.
    if (open.context && !open.context.view) {
      progress('Refining ' + what + '… reading its conversation');
      try { data = await noteConversation(open, settings, signal); }
      catch (e) { if (signal.aborted) throw e; data = null; }
      if (signal.aborted) throw cancelled();
    }
    const said = contextSaid(open, data), session = open.context?.session || null, history = data?.history || '';
    progress('Refining ' + what + '… ' + said);
    const note = !core.noteContext ? {} : session
      ? core.noteContext({ kind: 'session', shown: !!history.trim(), title: open.context.title })
      : core.noteContext({ item: data?.item || '', after: data?.after || '', kind: open.context?.view ? 'view' : open.context?.item ? 'item' : 'session' });
    const request = core.buildRequest({ transcription, parts: refineParts(), history, historyBoundaries: data?.historyBoundaries,
      draftBefore: usingSelection ? original.slice(0, start) : '', draftAfter: usingSelection ? original.slice(end) : '', ...note,
      ...(job.doubt ? { between: [...(note.between || []), { text: job.doubt }] } : {}) });
    open.lastRequest = request;  // for checks: exactly what went
    const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey, thinking,
      ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
      system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true, cacheKey: session && history ? 'note:' + session : 'note',
      signal });
    const paid = spent(result);  // billed once it answered, whatever happens to its text
    if (signal.aborted) throw cancelled();
    const cleaned = core.unmarkDoubted(String(result.text).replace(/\s+$/, ''), job.doubt, transcription);
    return { cleaned, next: original.slice(0, start) + cleaned + original.slice(end), said, paid };
  }

  // ---- 🧱 The background structure pass in this window (structure-pass.js; app.js startStructure on the desktop's main box).
  const NOTE_ID = 'note';  // the lane's one draft: this window's box
  // @beacon[
  //   id=opc-pane@noteStructure,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The existing note structure lane and Save gate for all note subjects. Region Refines schedule idle passes and every microphone Finish requests a final pass with the same NOTE MODE and context. Chunk delivery excludes structure reads and applies. Closing keeps the owned edit alive for its remaining chunks and final pass; an ordinary closed window still saves nothing. Caret Undo costs and the test clock retain their owners.,
  // ]
  function startStructure(open) {
    const S = globalThis.opcStructure;
    if (!S?.lane || !S.gate || !S.request || !globalThis.opcRefineCore?.buildRequest) return;
    const here = () => current === open, clock = config.structureClock || {};
    const alive = () => here() || open.dictationClosing;
    open.structure = S.lane({ active: () => here() ? NOTE_ID : undefined, text: () => alive() ? open.box.value : null,
      busy: () => !!(open.run || open.saving || open.writing || open.picker || open.dictation?.busy(NOTE_ID)),
      write: (id, text, map) => structureWrite(open, text, map), request: (id, text, signal) => structureRequest(open, text, signal),
      applied: (id, info) => structureApplied(open, info), say: (text, error) => { if (here()) say(open, text, error); }, ...clock });
    open.sendGate = S.gate({ lane: open.structure, ...clock,
      bar: (text, { now = null } = {}) => structureBar(open, String(text || '').replace('the draft', 'the note'), { now }),
      say: () => { if (here()) say(open, '💾 Save cancelled: nothing was saved; the note stays, and its structure pass still lands.'); },
      show: pending => { open.structureCancel.hidden = !pending; } });
  }
  // The note's own Refine context (cleanPassage's read and blocks), then STRUCTURE MODE (opcStructure.request); its cost
  // goes on the grand total as Refine's does (spent).
  async function structureRequest(open, text, signal) {
    const core = globalThis.opcRefineCore, settings = refineSettings();
    if (!settings.apiKey) throw new Error('no Refine key on this device');
    let data = null;
    if (open.context && !open.context.view) {
      try { data = await noteConversation(open, settings, signal); } catch (e) { if (signal.aborted) throw e; data = null; }
    }
    const session = open.context?.session || null, history = data?.history || '';
    const note = session ? core.noteContext({ kind: 'session', shown: !!history.trim(), title: open.context.title })
      : core.noteContext({ item: data?.item || '', after: data?.after || '', kind: open.context?.view ? 'view' : open.context?.item ? 'item' : 'session' });
    const request = opcStructure.request({ core, parts: refineParts(), history, historyBoundaries: data?.historyBoundaries || [], draft: text, between: note.between });
    open.lastStructureRequest = request;  // for checks: exactly what went
    const thinking = core.THINK_LEVELS?.includes(settings.thinking) ? settings.thinking : 'medium';
    const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey, thinking,
      ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
      system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true,
      cacheKey: 'structure:' + (session && history ? 'note:' + session : 'note'), signal });
    spent(result);
    return result;
  }
  // Applied edits keep the caret and selection; a box scrolled to its end stays there. The edit record takes the text, so
  // Undo (Refine's) still swaps with the text from before that Refine.
  function structureWrite(open, text, map) {
    if (current !== open && !open.dictationClosing) return;
    const box = open.box, a = box.selectionStart, b = box.selectionEnd, end = box.scrollHeight - box.clientHeight - box.scrollTop < 2, top = box.scrollTop;
    box.value = text; writeDraft(open); count(open);
    if (map) box.setSelectionRange(map(a), map(b)); else box.setSelectionRange(text.length, text.length);
    if (open.selection) open.selection = map ? { start: map(open.selection.start), end: map(open.selection.end) } : null;
    box.scrollTop = end ? box.scrollHeight : top;
  }
  // The bar under the box: a Save's wait (~N s, Save now, ✕ Cancel save) or what a pass changed (↶, for a minute).
  function structureBar(open, text, { now = null, undo = false } = {}) {
    clearTimeout(open.structureTimer);
    open.structureBar.hidden = !text; open.structureText.textContent = text || '';
    open.structureNow.hidden = !now; open.structureNow.onclick = now;
    open.structureUndo.hidden = !undo;
    if (undo) open.structureTimer = setTimeout(() => { if (current === open && !open.sendGate?.waiting()) structureBar(open, ''); }, 60000);
  }
  function structureApplied(open, info) {
    if (current !== open) return;
    say(open, '🧱 Structure pass: ' + info.summary + (info.skipped.length ? ' (' + info.skipped.length + ' skipped)' : '') + '. ↶ puts back the text from before; nothing is saved until Save.');
    const box = open.box; box.classList?.remove('opc-structured'); void box.offsetWidth; box.classList?.add('opc-structured');
    setTimeout(() => box.classList?.remove('opc-structured'), 1600);
    if (!open.sendGate?.waiting()) structureBar(open, '🧱 ' + info.summary, { undo: true });
  }
  // Save (its button and keys, and the in-window RA&S's) waits for a pass running in this window, then saves this window's
  // note; a second Save meanwhile is Save now. A window closed during the wait saves nothing.
  function saveWithStructure(open) {
    const perform = () => !open.sendGate ? save(open) : open.sendGate.send(NOTE_ID, () => current === open ? save(open) : false);
    return open.dictation ? open.dictation.before(perform) : perform();
  }

  // @beacon[
  //   id=opc-pane@noteDictation,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Host the shared ElevenLabs flow on the note editor's existing edit tuple and Refine call for every note subject. Finish is a final structure pass only; Save remains the existing note Save. Closing releases capture while pending chunks persist and refine in that same owned recovery record. No note draft store or pill strip is added.,
  // ]
  function microphone(open, host) {
    if (!globalThis.opcDictationFlow) return;
    open.dictation = opcDictationFlow.create({
      id: () => NOTE_ID, text: () => open.box.value, box: () => current === open ? open.box : null,
      write: (id, text) => { open.box.value = text; writeDraft(open); count(open); },
      busy: () => !!(open.run || open.saving || open.writing || open.picker),
      refine: (id, region, doubted) => refine(open, 'whole', false, region, doubted),
      structure: () => open.structure, awake: holdAwake,
      notice: (text, error) => current === open ? say(open, text, error) : notify(open.name + ' · ' + text, { error }),
    });
    host.prepend(open.dictation.controls);
  }

  // ---- Claude writes the note: its settings, its request (the fixed prompt in refine-defaults.js), the reply's blocks.
  // A thin delegate to the resolver's separate writer entry (the sealed subscription route,
  // never the browser API route): Opus 5.5 at medium by default, an invalid saved choice
  // marked and run with the writer default.
  function writerSettings() {
    return opcRefineResolver.resolveWriterSettings(resolverStorage);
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
  //   comment=The one note and Reply request composer: notes retain their base and fixed authorship labels; Reply supplies its own source-backed system and existing-text wrapper without inheriting note classification. Subject-specific additions and Short affect summaries only.,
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
  // ---- The parts' fixed labels, and the note's checksum envelope
  // A note's parts begin with one of the three exact label lines (NOTE_WRITER_LABEL_LINES: **Opening overview:**,
  // **Dan's words:**, **Topic summary:**; the memory ingest splits a generated note on exactly these, skips the label
  // lines and the --- separators, and requires no non-whitespace before the first label). The saved note is the checked
  // blocks joined as OK joins them: a note's with --- lines between, a tool call's with blank lines. A body that is
  // strictly labelled - at least one block, every block's first line one of the three, so a heading or stray line above
  // a label is not - is sealed with one non-visible header line, <!-- app-note-parts:v1 sha256=HEX -->, where HEX is the
  // SHA-256 of the UTF-8 bytes of the whole body after it: the memory ingest can script-split a freshly generated note,
  // and any later manual edit no longer matches the hash, so it can tell the two apart. A legacy or unlabelled writer
  // reply is accepted as before, with no envelope and no warning (the memory source classifies it).
  const NOTE_PARTS_PREFIX = '<!-- app-note-parts:v1 sha256=', NOTE_PARTS_SUFFIX = ' -->';
  const NOTE_PARTS_SEPARATOR = /^\s*---\s*$/;
  const NOTE_PARTS_HEADER = /^<!-- app-note-parts:v1 sha256=([0-9a-f]{64}) -->$/;
  const notePartLabel = line => NOTE_WRITER_LABEL_LINES.includes(String(line ?? '')) ? String(line) : '';
  // The body's blocks as the page joins them, each with its blank lines around it trimmed; a --- line separates blocks.
  function notePartBlocks(body) {
    const blocks = [], lines = String(body ?? '').replace(/\r\n?/g, '\n').split('\n');
    let block = [];
    for (const line of lines) {
      if (NOTE_PARTS_SEPARATOR.test(line)) { blocks.push(block); block = []; } else block.push(line);
    }
    blocks.push(block);
    return blocks.map(part => {
      let first = 0, last = part.length;
      while (first < last && !part[first].trim()) first++;
      while (last > first && !part[last - 1].trim()) last--;
      return part.slice(first, last);
    }).filter(part => part.length);
  }
  // Strictly labelled: at least one block and every block begins with one of the three exact label lines. Purely
  // structural: the same answer in a test as in the page. A note that fails is saved unsealed, exactly as before.
  function strictNoteParts(body) {
    const blocks = notePartBlocks(body);
    return blocks.length > 0 && blocks.every(part => !!notePartLabel(part[0]));
  }
  function notePartsHeader(hex) { return NOTE_PARTS_PREFIX + String(hex) + NOTE_PARTS_SUFFIX; }
  // A saved note's envelope, when it has one: {hex, body} (the header line and the exact body after it), else null.
  function notePartsEnvelope(text) {
    const [first, ...rest] = String(text ?? '').replace(/\r\n?/g, '\n').split('\n');
    const match = first.match(NOTE_PARTS_HEADER);
    return match ? {hex: match[1], body: rest.join('\n')} : null;
  }
  // SHA-256 hex of the string's UTF-8 bytes (WebCrypto). Null when this origin cannot hash: the note saves unsealed,
  // never blocked.
  async function notePartsDigest(text) {
    try {
      const subtle = globalThis.crypto?.subtle;
      if (!subtle) return null;
      const bytes = new TextEncoder().encode(String(text));
      const digest = await subtle.digest('SHA-256', bytes);
      return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
    } catch (_) { return null; }
  }
  // The text a writer's blocks are saved as: joined as OK joins them, and sealed when the whole note is strictly
  // labelled. The ordinary picker (useBlocks) and ✍️ then Save (writtenNote) both publish through sealNoteBody, so both
  // paths save the same note for the same blocks.
  async function sealNoteBody(body) {
    const text = String(body ?? '');
    if (!strictNoteParts(text)) return text;
    const hex = await notePartsDigest(text);
    return hex ? notePartsHeader(hex) + '\n' + text : text;
  }
  async function writerNoteText(blocks, kind) {
    return sealNoteBody(blocks.join(kind === 'call' ? '\n\n' : '\n\n---\n\n'));
  }
  function utf8Size(text) { try { return new TextEncoder().encode(text).length; } catch (_) { return String(text).length; } }
  function sizeSaid(bytes) { return bytes < 1024 ? bytes + ' bytes' : Math.round(bytes / 1024) + ' KB'; }

  // ✍️ → Save's text, away from any window: the same context read, request and sealed call as ✍️ (writeNote), and every block that
  // comes back kept, joined and sealed exactly as OK joins checked blocks (writerNoteText: --- lines between, a tool call's into its
  // one block, the checksum envelope on a strictly labelled note). Rejects with why.
  async function writtenNote(open, mode, existing, signal) {
    let data = null, why = '';
    try { data = await noteConversation(open, refineSettings(), signal); }
    catch (e) { if (signal.aborted) throw e; why = e.message || 'unknown error'; }
    if (signal.aborted) throw cancelled();
    const subject = open.context.session ? data?.history : data?.item;
    if (!subject || !subject.trim()) {
      throw new Error('Claude can’t write this note: ' + (open.context.session ? 'its conversation could not be read' : open.context.view ? 'its View renders could not be read'
        : 'the item this note is about could not be read') + (why ? ' (' + why + ')' : ''));
    }
    const kind = open.context.session || open.context.view ? null : subjectKind(data), settings = writerSettings();
    const request = writerRequest(open, data, existing, { mode, kind });
    open.lastWrite = request;  // for checks: exactly what went
    const response = await fetch('/api/note-writer', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ schemaVersion: 1, system: request.system, user: request.user, model: settings.model, effort: settings.thinking }) });
    let reply = null;
    try { reply = await response.json(); } catch (_) { reply = null; }
    if (!response.ok || reply?.schemaVersion !== 1 || typeof reply.text !== 'string') {
      throw new Error('Claude couldn’t write the note: ' + (reply?.error || (response.status === 404 ? 'this pane server is older (restart it with start.sh restart)' : 'HTTP ' + response.status)));
    }
    const blocks = parseBlocks(reply.text);
    if (!blocks.length) throw new Error('Claude answered with no text');
    const next = await writerNoteText(blocks, kind);
    return { cleaned: next, next, said: '' };
  }
  // @beacon[
  //   id=opc-pane@noteEditorWriteAndSave,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=✍️ Full (or Short), then Save, in RA&S's menu wherever the note has a subject (an item, a session, a View note): the one-tap twin of ✍️, as RA&B → Send is the reply's. A verified edit tuple (keepText through the shared owner, that buffer's own base and record id, never a fetched note) captures the full pre-writer original, then hands inBackground a job whose text is Claude's (job.produce: writtenNote). The window closes at once and the blocks are saved as the note in the background, with RA&S's own row status, screen hold, failure note and Open. Only that operation's acknowledgement settles the captured version. No key, or a device that would not keep the text: ✍️ itself runs in the window. The plain ✍️ path is unchanged.,
  // ]
  function writeAndSave(open, mode = 'full') {
    if (open.run || open.saving || open.writing || open.picker || !open.context) return Promise.resolve('refused');
    mode = mode === 'short' ? 'short' : 'full';
    const existing = open.box.value;
    if (!open.key) return writeNote(open, mode);
    // The full pre-writer original is durable on this device, over the base this buffer began from, before the window goes.
    const kept = keepText(open, { original: existing });
    if (kept && kept.outcome !== 'memoryOnly' && kept.witness) return inBackground(open, { produce: signal => writtenNote(open, mode, existing, signal), passage: { original: existing } });
    return writeNote(open, mode);
  }

  // @beacon[
  //   id=opc-pane@noteEditorWriteNote,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=✍️ Claude writes it, the Edit Note window's two buttons for a note with a subject (context.item, context.session or a View note's context.view; none otherwise): ✍️ Short (mode short, the first: each block about a quarter of what it summarizes) and ✍️ Full (mode full: the prompt as it always was). The window stays open, read-only, the tapped button reading Stop Claude. It captures the full pre-writer original through the shared edit owner, then reads this note's own context (a View note: its outer history's renders) and shows the blocks on the existing picker. Accepted blocks publish atomically with that original through applyResult, joined and sealed by writerNoteText (the fixed labels kept; a strictly labelled note carries its checksum envelope); a valid result based on older words parks beside later input. A failure says why and leaves the note unchanged. Read-only state, cancellation, screen hold, settings and subject-kind composition remain unchanged.,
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
      // The picker stays up, exactly as it is, until the chosen text is ready (a strictly labelled note is hashed
      // first), so Save cannot take the old note in the gap; useBlocks closes it and publishes atomically, and abandons
      // the late result if this picker was cancelled or replaced meanwhile.
      useBlocks(open, chosen, blocks.length, mode, before, sheet);
    });
    actions.append(cancel, ok); sheet.append(el('p', 'opc-note-picker-head', heading + '. Check the ones to keep: OK makes them the note.'), list, actions);
    paint();
    open.picker = sheet; open.work.append(sheet); paintButtons(open);
  }
  function closePicker(open) {
    if (!open.picker) return;
    open.picker.remove(); open.picker = null; paintButtons(open);
  }
  // OK: the checked blocks become the note's text (--- between them), sealed by writerNoteText when every block is
  // strictly labelled; one Undo puts back what was there. A body that is not strictly labelled (a legacy reply, the
  // common case) is published at once, exactly as before. A strictly labelled one is hashed first: the picker stays up
  // (Save disabled) until that text is ready and only this call closes it, atomically with the publish, so Save never
  // takes the old note in the gap; a picker cancelled or replaced meanwhile is not the one this result belongs to, and
  // the late result is abandoned.
  function useBlocks(open, chosen, total, mode, before = open.box.value, picker = open.picker) {
    const joined = chosen.join('\n\n---\n\n'), kind = mode + ' block' + (total === 1 ? '' : 's');
    const publish = next => {
      if (!picker || open.picker !== picker || current !== open) return;
      closePicker(open);
      const applied = applyResult(open, before, next, 'writer'); open.selection = null;
      try { open.box.setSelectionRange(next.length, next.length); } catch (_) { /* not focusable */ }
      paintButtons(open);
      if (!applied) { say(open, 'Claude’s result is parked beside your later words; Use result brings it back. Nothing is saved until Save.'); return; }
      say(open, (chosen.length ? 'The note is now ' + (chosen.length === total ? (total === 1 ? 'Claude’s ' + kind : 'all ' + total + ' of Claude’s ' + kind) : chosen.length + ' of Claude’s ' + total + ' ' + kind)
        : 'The note is now empty (no block was checked)') + '. Undo puts back the text from before; nothing is saved until Save.');
    };
    if (!strictNoteParts(joined)) { publish(joined); return; }
    sealNoteBody(joined).then(publish);
  }

  // @beacon[
  //   id=opc-pane@noteEditorRefine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The existing note Refine pipeline for manual passages background Refine-and-Save and exact dictated regions. Recorded chunks carry the one shared Scribe doubt block and keep the editor writable; their complete result applies or parks through the existing edit tuple even after Close. Ordinary manual behavior and cancellation stay unchanged. An applied region schedules the existing structure lane. No Send or new job state machine.,
  // ]
  async function refine(open, mode, chained = false, region = null, doubted = null) {
    if (open.run) { open.run.controller.abort(); return 'cancelled'; }
    if (open.writing || open.picker) return 'refused';
    const stopped = text => chained ? 'Refine & Save stopped · ' + text + ' Nothing was saved.' : text;
    const job = begin(open, mode, region, doubted);
    if (job.refused) { say(open, stopped(job.refused), job.error); return 'refused'; }
    const controller = new AbortController(), { core, thinking, passage, what } = job, { original, start, end } = passage;
    open.run = { controller, mode, chained, dictated: !!region }; paintButtons(open);
    let outcome = 'failed';
    try {
      const { cleaned, next, said, paid } = await cleanPassage(open, job, controller.signal, text => { if (current === open) say(open, text); });
      if (current !== open && !region) return outcome = 'closed';
      const caret = region && current === open ? { a: open.box.selectionStart, b: open.box.selectionEnd, top: open.box.scrollTop } : null;
      if (!applyResult(open, original, next, 'refine')) {
        say(open, 'Refine’s result is parked beside your later words; Use result brings it back. Nothing was saved.');
        return outcome = 'parked';
      }
      if (caret) {
        open.box.setSelectionRange(caret.a, caret.b); open.box.scrollTop = caret.top;
        opcDictationFlow.keepCaret(open.box, original, next, start, end);
      }
      else if (end === original.length || passage.sinceBreak) open.box.setSelectionRange(next.length, next.length);
      else open.box.setSelectionRange(start, start + cleaned.length);
      open.selection = null;
      say(open, 'Refined ' + what + ' ' + (said.startsWith('(') ? said : '(' + said + ')') + paid + (chained ? '; saving…' : '. Undo puts back the text from before; nothing is saved until Save.'),
        false, core.thinkingReminder?.(thinking) || '');
      return outcome = 'applied';
    } catch (e) {
      if (current !== open && !region) return outcome = 'closed';
      if (controller.signal.aborted || e.userCanceled) { say(open, stopped('Refine cancelled; your note is unchanged.')); return outcome = 'cancelled'; }
      say(open, stopped('Refine failed: ' + (e.message || 'unknown error') + ' · your note is unchanged.'), true);
      return outcome = 'failed';
    } finally {
      if (open.run?.controller === controller) open.run = null;
      if (current === open) paintButtons(open);
      // 🧱 A region Refine (a selection, or After ---) that applied: a structure pass follows once the window is quiet
      // (noteStructure); a whole-note Refine has already seen everything, so it triggers none.
      if (outcome === 'applied' && (passage.usingSelection || passage.sinceBreak)) open.structure?.landed(NOTE_ID);
    }
  }
  // @beacon[
  //   id=opc-pane@noteEditorRefineAndSave,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=RA&S in the Edit Note window: Refine, then Save or After ---, then Save, with ✍️ Full/Short, then Save where the note has a subject. A verified full edit tuple (writeDraft, that buffer's own base and edit id) closes the presentation at once into the background job; a failed local write or a keyless note keeps the in-window flow and never refuses Save. afterSave and settlement wait for that operation's acknowledgement and never belong to a newer editor. Refine's own checks are the only stops. The screen is held awake meanwhile. No confirmation.,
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
      return await saveWithStructure(open) === true ? 'saved' : 'not saved';  // after a pass running here (the gate)
    } finally { release(); }
  }
  // @beacon[
  //   id=opc-pane@noteEditorInBackground,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A Refine & Save, or ✍️ then Save, away from its window, one per note key (runs; open refuses that note meanwhile): the edit version, caller, base, edit id and begun passage are captured before the presentation closes. applyResult publishes the complete result with its full original; the captured save posts that text, the buffer's own base and one operation id. Only that acknowledgement runs afterSave and settles that version, never a newer editor, a replacement or another owner. A lost reply keeps the same operation id for retry. Unique originals and parked results stay recoverable, and opening the note from its row offers the kept words back. A failed Refine or save marks the row failed (red, until the note is opened) and says why on the host's status line (configure notify; no floating toast); a reload simply ends the run, the text kept. Holds the screen until it lands.,
  // ]
  function inBackground(open, job) {
    const owned = { key: open.key, saver: open.saver, base: open.base, editId: open.editId, afterSave: open.afterSave,
      name: open.name, args: open.args, loadVersions: open.loadVersions, operationId: open.carriedOperationId || null,
      captured: open.edit };
    const controller = new AbortController(), release = holdAwake(), run = { controller, name: owned.name, receipt: open.edit };
    receipts.add(run.receipt);
    runs.set(owned.key, run); mark(owned.key, 'pending', run);
    // The presentation closes at once. afterSave waits for this operation's acknowledgement, never the close.
    close();
    return (async () => {
      let refined = false;
      try {
        const { next } = await cleanPassage(open, job, controller.signal, () => {});
        refined = true;
        receipts.delete(run.receipt);
        if (!applyResult(open, job.passage.original, next, job.produce ? 'writer' : 'refine')) {
          mark(owned.key, 'failed', run);
          notify('Refine & Save · ' + owned.name + ': the result is parked beside later words; nothing was saved.' +
            (open.edit.outcome === 'memoryOnly' ? ' not kept locally; this page still holds the complete edit.' : '') + ' Open the note to recover it.', { error: true });
          return 'parked';
        }
        const kept = open.edit.outcome !== 'memoryOnly', version = open.edit;
        run.receipt = version; receipts.add(version);
        owned.captured = version; owned.editId = version.record.id;
        const capture = submission({ key: owned.key, base: owned.base, editId: owned.editId,
          carriedOperationId: owned.operationId, carriedText: next }, next);
        let result;
        try { result = await callSaver(owned.saver, capture); }
        catch (e) {
          owned.operationId = capture.operationId;
          mark(owned.key, 'failed', run);
          const lost = !replyReceived(e);
          notify('Refine & Save · ' + owned.name + ': ' + (job.produce ? 'written' : 'refined') + ', but ' + (lost ? 'the reply did not arrive' : 'not saved') + ': ' + (e?.message || 'not saved') + '. ' +
            (kept ? (job.produce ? 'The text is kept on this device.' : 'The refined text is kept on this device.') : 'The current result is not kept locally; this page still holds the complete edit. Your text from before is kept on this device.') +
            (lost ? ' Save again sends the same operation.' : '') + ' Open the note to save it again.',
            { error: true });
          return 'not saved';
        }
        receipts.delete(version);
        finishOwned(owned, capture, result);
        if (open.edit?.outcome === 'memoryOnly' || open.recoveryUnverified) notify('Refine & Save · ' + owned.name + ': saved; recovery is not kept locally. This page still holds its full original and any parked result.', { error: false });
        mark(owned.key, 'done', run);
        setTimeout(() => { if (statuses.get(owned.key)?.run === run) mark(owned.key, '', run); }, DONE_MS);
        return 'saved';
      } catch (e) {
        if (!refined) {
          mark(owned.key, 'failed', run);
          notify('Refine & Save stopped · ' + owned.name + ': Refine failed: ' + (e?.message || 'unknown error') + '. Nothing was saved; your text is kept on this device.',
            { error: true });
        }
        return 'stopped';
      } finally {
        receipts.delete(run.receipt);
        if (runs.get(owned.key) === run) runs.delete(owned.key);
        if (statuses.get(owned.key)?.run === run && statuses.get(owned.key).status === 'pending') mark(owned.key, '', run);
        release();
      }
    })();
  }
  // This operation's acknowledgement only: its afterSave, and the exact version captured at issue. It belongs to
  // the presentation that issued it. A different presentation Dan has since reopened stays, even when it still holds
  // these words: settlement gives that replacement its own record and removes only the captured version. A reused
  // edit id is not authority over later words. Settlement never deletes by note key. Delete still settles: that
  // version was not rewritten after the empty submission. A background run does not pass a presentation, and reopen
  // of that key is already refused while it runs. close() deletes a resolved equal-text record, and that
  // delete takes the take-over set with it, so an untyped Save or Delete settles that copy first. A typed copy
  // survives close, and keeps the old order: closing first means a second window's typed Save does not say not
  // kept locally when the other window already ended the set. Escape, opening and a background close do not
  // come through here.
  function finishOwned(owned, capture, result) {
    try { owned.afterSave?.(result); } catch (e) { console.error('note after-save', e); }
    const submitted = typeof capture?.text === 'string' ? capture.text : null;
    const reopened = !!(owned.presentation && current && current !== owned.presentation && current.key === owned.key);
    const laterWords = reopened && submitted !== null && current.box.value !== submitted;
    const sameLiveVersion = reopened && current?.edit?.record?.id === owned.captured?.record?.id
      && current.edit.record.rev === owned.captured.record.rev;
    const settle = !!(owned.captured?.record && !owned.versionChoice && !(laterWords && sameLiveVersion));
    const host = owned.presentation || { edit: owned.captured, local: null, noteText: submitted ?? '', key: owned.key };
    const record = owned.captured?.record;
    const resolvedCopy = !!(record && record.text === record.base && record.original == null && record.parked == null);
    if (settle && resolvedCopy) settleEdit(host, owned.captured, submitted ?? '');
    if (current && current === owned.presentation && !laterWords) close();
    if (settle && !resolvedCopy) settleEdit(host, owned.captured, submitted ?? '');
    if (result?.keptVersionId || result?.outcome === 'keptBoth' || result?.outcome === 'merged') void loadVersions(owned.key);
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
  //   comment=Save and confirmed Delete post the exact text, the buffer's own base (omitted only for a version choice) and one operation id. The exact edit version is captured before the caller is awaited and marked as the window's in-flight edit (inFlight), so a Cancel meanwhile leaves typed words to this Save. Only that acknowledgement runs afterSave and settles that version; a newer version, later words or another owner survive, and a failure leaves the words for the next open. A lost reply keeps the operation id for retry. Local failure never refuses the server save, and complete recovery stays in memory.,
  // ]
  async function save(open, text = open.box.value, intent = null) {
    if (open.saving || open.run || open.writing || open.picker) return false;
    const version = writeDraft(open); receipts.add(version);
    open.saving = true; open.inFlight = version; paintButtons(open); say(open, 'Saving…');
    const capture = submission(open, text, intent?.base);
    const owned = { key: open.key, editId: open.editId, afterSave: open.afterSave, presentation: open,
      captured: version, draftAtIssue: version?.record?.text ?? null, loadVersions: open.loadVersions };
    try {
      const result = await callSaver(open.saver, capture);
      receipts.delete(version);
      finishOwned(owned, capture, result);
      return true;
    } catch (e) {
      if (current === open) {
        const lost = !replyReceived(e);
        say(open, (lost ? 'The reply did not arrive: ' : 'Not saved: ') + (e?.message || 'unknown error') +
          ' · your text is kept here.' + (lost ? ' Save again sends the same operation.' : ''), true);
      }
      return false;
    } finally {
      receipts.delete(version);
      open.saving = false; if (open.inFlight === version) open.inFlight = null;
      if (current === open) paintButtons(open);
    }
  }
  // A version choice is a fresh ordinary note intent. It omits base so the existing missing-base save keeps the prior
  // current as displaced evidence; it does not reuse or retire the editor's unsent submission. A distinct buffer stays
  // in this editor for the next Save: that acknowledgement is not a save of those words and does not settle their copy.
  function versionCapture(open, text) {
    return { text: String(text ?? ''), operationId: newOperationId(), retry: false, editId: open.editId, key: open.key };
  }
  async function applyVersion(open, text) {
    if (open.saving || open.run || open.writing || open.picker) return false;
    const submitted = String(text ?? '');
    if (submitted.length > LIMIT) return false;
    open.saving = true; paintButtons(open); say(open, 'Saving…');
    const capture = versionCapture(open, submitted);
    const version = open.edit;
    const owned = { key: open.key, editId: open.editId, afterSave: open.afterSave, presentation: open,
      captured: version, draftAtIssue: version?.record?.text ?? null, loadVersions: open.loadVersions,
      versionChoice: open.box.value !== submitted };
    try {
      const result = await callSaver(open.saver, capture);
      const still = current === open;
      const buffer = still ? open.box.value : null;
      if (still && buffer !== submitted) {
        void loadVersions(open.key);
        say(open, 'That version is saved. The words still in the note were not sent.');
      } else if (still && buffer === submitted) {
        finishOwned(owned, capture, result);
      }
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
  //   comment=Opens the one Edit Note window on document.body with the caller's save and afterSave: item notes read their own item and conversation; session notes that session's whole conversation; a saved view or Recent root (context.view) its View renders, for ✍️ only (its Refine reads nothing). Refine and writer actions paint their separate pre-click thinking warnings before opening. Prefix discovery restores words that differ from the fetched note with that draft's own base, never a freshly fetched note substituted for them; an open that shows the fetched note, with no such draft, no supplied base and no carried unsettled operation, posts that fetched note as its base. A lingering equal-text copy, whose stored words are the fetched note, is stood on that note without consuming its source. Automatic opening copies without consuming, and a supplied edit id resumes that record. The edit's identity is the record id, and a supplied or still-unsettled operation id is carried so a lost reply resends the same operation. Save passes that base and one operation id; afterSave runs only for that acknowledgement. An older acknowledgement does not close a reopened editor, even when the words still match, and does not settle its later words. Quiet versions sit beside the count; Recovery shows discovered versions, originals and parked words on demand. Escape and close keep an unresolved source; Cancel, Save and Delete end that edit's take-over set, including the lingering equal-text copy, and an untyped Save and Delete reach that finish before the window clears the resolved record. Cancel during a Save of typed words still closes at once but leaves those words to that Save: its acknowledgement settles them, and a failure keeps them for the next open's Unsaved text, as Escape does. A failed local write stays memory-only and does not refuse Save. Phone: the full visible screen; desktop: the panel. Background RA&S keeps its per-note run; a running note says so rather than opening twice. The 🧱 structure bar sits under the box (noteStructure): Save, its keys and the in-window RA&S go through its gate.,
  // ]
  let editSerial = 0;
  function open(args = {}) {
    const { title = 'Note', subtitle = '', text = '', key = null, context = null, message = null, save: saver, afterSave = null, versions = null,
      editId: suppliedEditId = null, base: suppliedBase, operationId: suppliedOperationId = null } = args || {};
    if (typeof saver !== 'function' || !document.body) return false;
    // context.item: a starred item's key (context.call: true when the caller knows it is a tool call, for the buttons' words); context.session:
    // a session's key (and context.title, its name on the row).
    const noteContext = typeof context?.item === 'string' && context.item.startsWith('item:') ? { item: context.item, ...(context.call === true ? { call: true } : {}) }
      : typeof context?.session === 'string' && context.session.startsWith('session:')
        ? { session: context.session, title: typeof context.title === 'string' ? context.title : '' } : viewContext(context?.view);
    // How a note over the page names it: the window's title, and for an item where it is (a session's title already names it).
    const name = String(title) + (noteContext?.item && subtitle ? ' (' + String(subtitle) + ')' : '');
    if (typeof key === 'string' && runs.has(key)) {
      notify(runs.get(key).name + ' is still being written or refined and saved in the background (RA&S); open it again once it has saved.');
      return false;
    }
    // Opening the note is reading its failure: the red row mark goes with it (the reason stays in the host's status log).
    if (typeof key === 'string' && key && statuses.get(key)?.status === 'failed') mark(key, '', null);
    if (current) close();
    const saved = String(text ?? '');
    const noteKeyEarly = typeof key === 'string' && key ? key : null;
    const retained = noteKeyEarly && closedDictation.get(noteKeyEarly);
    if (retained) {
      current = retained; retained.dictationClosing = false; closedDictation.delete(noteKeyEarly);
      window.addEventListener('keydown', retained.onKey, true);
      window.addEventListener('storage', retained.onStorage);
      document.addEventListener('selectionchange', retained.onSelection);
      document.body.classList.add('opc-note-open'); document.body.append(retained.layer);
      paintButtons(retained); count(retained); paintRecovery(retained);
      try { retained.box.focus({ preventScroll: true }); } catch (_) { /* not focusable */ }
      return true;
    }
    const drafts = readDraft(key);
    // U06's automatic candidate: newest unresolved revision per edit, a higher text-equals-base revision shadowing
    // older history. A supplied edit id resumes that record so Escape, reopen and the background error's Open keep it.
    const latest = edits().automaticCandidates(drafts);
    const wanted = suppliedEditId == null ? null : String(suppliedEditId);
    const byIdentity = wanted ? (latest.find(entry => entry.record.id === wanted) || drafts.find(entry => entry.record.id === wanted)) : null;
    const selected = byIdentity || latest.find(entry => entry.record.text !== entry.record.base) || latest[0];
    let edit = selected ? edits().restore(selected, { consume: false }) : edits().begin({ targetKind: 'note', key: key || '', base: saved, text: saved });
    if (!byIdentity && selected && selected.record.text === selected.record.base) edit = edits().transition(edit.record.id, { text: saved, base: saved });
    const draft = selected && edit.record, restored = !!draft && draft.text !== saved;
    const prior = noteKeyEarly ? unsettled.get(noteKeyEarly) : null;
    const showing = restored ? draft.text : saved;
    const carryUnsettled = prior && prior.text === showing ? prior : null;
    const editId = edit.record.id;
    let base;
    if (suppliedBase !== undefined) base = typeof suppliedBase === 'string' ? suppliedBase : undefined;
    else if (restored) base = typeof draft.base === 'string' ? draft.base : undefined;
    else if (carryUnsettled && typeof carryUnsettled.base === 'string') base = carryUnsettled.base;
    else base = saved;
    if (suppliedBase !== undefined && edit.record.base !== (typeof base === 'string' ? base : null)) {
      edit = edits().transition(edit.record.id, { base: typeof base === 'string' ? base : null });
    } else if (suppliedBase === undefined && !restored && !(carryUnsettled && typeof carryUnsettled.base === 'string') && edit.record.base !== saved) {
      // The box shows the fetched note. A copy of a lingering equal-text record must stand on that note, not keep the pre-save base.
      edit = edits().transition(edit.record.id, { base: saved }) || edit;
    }
    const carriedOperationId = typeof suppliedOperationId === 'string' && suppliedOperationId
      ? suppliedOperationId : carryUnsettled?.operationId || null;
    if (carriedOperationId && noteKeyEarly && !unsettled.get(noteKeyEarly)) {
      unsettled.set(noteKeyEarly, { operationId: carriedOperationId, text: showing, editId, ...(typeof base === 'string' ? { base } : {}) });
    }
    const layer = el('div', 'opc-note-editor'), panel = el('div', 'opc-note-panel');
    // A note on an item shows that message; on the desktop everything else is the panel's working side, the box's sheets lying over that alone.
    const work = noteContext?.item && !config.sheet ? el('div', 'opc-note-work') : panel;
    layer.dataset.layout = config.sheet ? 'sheet' : 'panel';
    layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', String(title));
    const top = el('div', 'opc-note-top'), heading = el('h2', 'opc-note-title', String(title)), counter = el('span', 'opc-note-count');
    const versionsButton = el('button', 'opc-note-versions-btn', ''); versionsButton.type = 'button'; versionsButton.hidden = true;
    versionsButton.title = 'Exact kept versions of this note. Looking at them does not change the note.';
    const shut = el('button', 'opc-note-button opc-note-close', '✕'); shut.type = 'button';
    shut.title = 'Close without saving; your draft stays on this device';
    shut.addEventListener('pointerdown', event => event.preventDefault()); shut.addEventListener('click', close);
    top.append(heading, counter, versionsButton, shut); work.append(top);
    if (subtitle) work.append(el('p', 'opc-note-where', String(subtitle)));
    // ✍️ Claude writes it: only where the note has a subject Claude can read (an item, a session), as two buttons, short
    // first, then full; its model and thinking chip opens the two settings, saved on this device.
    let writeButton = null, writeFull = null, writerChip = null, writerPanel = null;
    if (noteContext) {
      const row = el('div', 'opc-note-writer'), chosen = writerSettings();
      const writer = (mode, cls, how) => {
        const b = el('button', 'opc-note-button ' + cls, WRITER_MODES[mode]); b.type = 'button';
        b.title = 'Claude writes this note for you, on your Claude subscription, as ' + how + ' It reads ' + (noteContext.call ? 'the tool call, its input and its output, and answers with one block, which you keep with OK.'
          : (noteContext.item ? 'the item and its conversation' : noteContext.view ? 'the renders of this View root and of every handle opened from it' : 'this session’s conversation') +
            ' and answers with one or more blocks by topic, and you check the ones to keep.') +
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
          opcRefineCore.thinkingChanged();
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
      (typeof draft.base === 'string' && draft.base !== saved ? ' (the saved note has changed since; Save keeps both if they differ)' : '') + ' · Cancel drops it.'));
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
        : noteContext?.session ? ' and, as context, this session’s whole conversation' : ' (no conversation context)'));
    const afterButton = button('After ---', 'opc-note-after', 'Clean up the selection, else the text after the last break line (---, ... or …), else the whole note');
    const undoButton = button('Undo', 'opc-note-undo', 'Put back the text from before the last Refine (once more brings the refined text back)');
    const cancel = button('Cancel', 'opc-note-cancel', 'Close without saving; unsaved text is dropped');
    const deleteButton = button('Delete note', 'opc-note-delete', 'Delete the saved note after confirmation (saves an empty note)');
    deleteButton.hidden = !saved.trim();
    // RA&S, the main box's Refine & Send for a note: its two choices over it, as the main box's menu.
    const rasButton = button('RA&S', 'opc-note-ras', 'Refine or After ---, then Save: one tap refines, then saves once Refine has applied its result; ' +
      'the window closes at once and the note is refined and saved in the background (its text stays on this device until it has saved). Nothing is saved if Refine fails or is cancelled.' +
      (noteContext ? ' Or ✍️ Full (or Short), then Save: Claude writes the blocks in the background and every one of them is saved as the note.' : ''));
    rasButton.setAttribute('aria-haspopup', 'menu'); rasButton.setAttribute('aria-expanded', 'false'); rasButton.setAttribute('aria-label', 'Refine or After ---, then Save');
    const rasMenu = el('span', 'opc-note-ras-menu'), rasSlot = el('span', 'opc-note-ras-slot');
    rasMenu.setAttribute('role', 'menu'); rasMenu.setAttribute('aria-label', 'Refine or After ---, then Save'); rasMenu.hidden = true;
    const choice = (label, hint, cls) => { const b = button(label, 'opc-note-ras-choice ' + cls, label + ': ' + hint); b.setAttribute('role', 'menuitem'); b.append(el('small', '', hint)); return b; };
    const rasRefine = choice('Refine, then Save', 'The selection, else the whole note', 'opc-note-ras-refine');
    const rasBreak = choice('After ---, then Save', 'The text after the last break line (---, ... or …), else the whole note', 'opc-note-ras-break');
    // With a subject Claude can read, ✍️ in one tap too (writeAndSave): Claude writes the blocks in the background and every one of them
    // is saved as the note, the window closing at once, as RA&B's → Send does for a reply. Full first: the one Dan reaches for.
    const writeThen = !noteContext ? [] : [['full', 'Every block Claude writes, full, becomes the note: no picking'], ['short', 'The same, with short blocks']].map(([mode, hint]) => {
      const item = choice(WRITER_MODES[mode] + ', then Save', hint, 'opc-note-ras-write opc-note-ras-write-' + mode);
      item.title += '. The window closes at once; the text in the box is read as ' + WRITER_MODES[mode] + ' reads it, and blank means the whole subject.';
      item.addEventListener('pointerdown', event => event.preventDefault());
      item.addEventListener('click', () => { state.menu(false); if (!rasButton.disabled) void afterDictation(() => writeAndSave(state, mode)); });
      return item;
    });
    rasMenu.append(rasRefine, rasBreak, ...writeThen); rasSlot.append(rasMenu, rasButton);
    const saveButton = button('Save', 'opc-note-save', 'Save this note (an empty note removes it)');
    undoButton.hidden = true;
    tools.append(refineButton, afterButton, undoButton); end.append(cancel, rasSlot, saveButton); actions.append(tools, deleteButton, end);
    const entry = textEntry(box);
    const versionsList = el('div', 'opc-note-versions-list'); versionsList.hidden = true;
    // 🧱 The structure pass's bar under the box (noteStructure): a Save's wait for a running pass, or what a pass changed.
    const structureNode = el('div', 'opc-structure-bar'), structureText = el('span', 'opc-structure-text');
    const structureNow = button('Save now', 'opc-structure-now', 'Save at once, as the note stands: the structure pass still running is dropped');
    const structureCancel = button('✕ Cancel save', 'opc-structure-cancel', 'Stop this Save: nothing is saved, the note stays open, and its structure pass still lands');
    const structureUndo = button('↶', 'opc-structure-undo', 'Undo the last structure pass: the text from before it comes back');
    for (const n of [structureNode, structureNow, structureCancel, structureUndo]) n.hidden = true;
    structureNode.setAttribute('role', 'status'); structureNode.setAttribute('aria-live', 'polite');
    structureNode.append(structureText, structureNow, structureCancel, structureUndo);
    work.append(recovery, entry.node, structureNode, versionsList, local, status, actions); layer.append(panel);
    // saver: the caller's save(text, capture), afterSave its own step once that acknowledgement arrives; args: how it was
    // opened (a stopped background Refine & Save's Open brings the same edit, base and operation back).
    const noteKey = noteKeyEarly;
    const loadVersionsForOpen = typeof versions === 'function' ? versions : null;
    if (noteKey && loadVersionsForOpen) registerVersions(noteKey, loadVersionsForOpen);
    const state = { key: noteKey, editId, base, context: noteContext, conversation: null,
      saved: edit.record.base, noteText: saved, edit, local, recovery, recoverySummary, recoveryList,
      saver, afterSave: typeof afterSave === 'function' ? afterSave : null,
      loadVersions: loadVersionsForOpen, versionsButton, versionsList,
      carriedOperationId, carriedText: carriedOperationId ? showing : null,
      name, args: { title, subtitle, text: saved, key, context, message, save: saver, versions: loadVersionsForOpen, editId, base, operationId: carriedOperationId },
      layer, work, box, entry, status, count: counter, shown,
      refine: refineButton, after: afterButton, undo: undoButton, ras: rasButton, rasChoices: [rasRefine, rasBreak], saveButton, deleteButton,
      run: null, saving: false, inFlight: null,
      undoState: edit.record.parked != null ? { redo: false, what: 'parked' } : edit.record.original !== null ? { redo: false, what: 'recovery' } : null,
      selection: null,
      write: writeButton, writeFull, writeThen, writerChip, writerPanel, writing: null, picker: null, opener: activeControl(),
      structureBar: structureNode, structureText, structureNow, structureCancel, structureUndo, structure: null, sendGate: null, structureTimer: null };
    state.menu = show => { rasMenu.hidden = !show; rasButton.setAttribute('aria-expanded', String(!!show)); };
    startStructure(state);
    microphone(state, tools);
    // The window's buttons never take focus from the box (the text box's guard): the iOS keyboard and the selection stay.
    for (const b of [refineButton, afterButton, undoButton, cancel, deleteButton, rasButton, rasRefine, rasBreak, saveButton, versionsButton,
      structureNow, structureCancel, structureUndo]) b.addEventListener('pointerdown', event => event.preventDefault());
    structureUndo.addEventListener('click', () => {
      if (!state.structure?.undo(NOTE_ID)) say(state, '🧱 ↶ no longer applies: the note changed above what the pass edited.', true);
      else say(state, '🧱 The text from before the structure pass is back; nothing is saved until Save.');
      structureBar(state, '');
    });
    structureCancel.addEventListener('click', () => void state.sendGate?.cancel());
    versionsButton.addEventListener('click', () => void toggleVersions(state));
    const afterDictation = action => state.dictation ? state.dictation.before(action) : action();
    refineButton.addEventListener('click', () => void afterDictation(() => refine(state, 'whole')));
    afterButton.addEventListener('click', () => void afterDictation(() => refine(state, 'break')));
    undoButton.addEventListener('click', () => undo(state));
    // Cancel ends this edit at once, except typed words this window's Save still has in flight: those stay that Save's, settled
    // by its acknowledgement (finishOwned), and a Save that fails leaves them for the next open, as Escape does.
    cancel.addEventListener('click', () => {
      if (!(state.inFlight && state.inFlight === state.edit && state.edit.record.text !== state.edit.record.base)) settleEdit(state);
      close();
    });
    // RA&S opens its menu, or, while its Refine runs here, cancels it (no menu).
    rasButton.addEventListener('click', () => { if (state.run?.chained) void refineAndSave(state); else state.menu(rasMenu.hidden); });
    for (const [item, mode] of [[rasRefine, 'whole'], [rasBreak, 'break']]) item.addEventListener('click', () => { state.menu(false); if (!rasButton.disabled) void afterDictation(() => refineAndSave(state, mode)); });
    // A press anywhere else in the window closes the menu.
    layer.addEventListener('pointerdown', event => { if (!rasMenu.hidden && !rasSlot.contains(event.target)) state.menu(false); }, true);
    saveButton.addEventListener('click', () => void saveWithStructure(state));
    // Delete drops a structure pass on its way: nothing is to land on a note being deleted.
    deleteButton.addEventListener('click', () => { if (!deleteButton.disabled && !deleteButton.hidden && globalThis.confirm('Delete this note?')) { state.structure?.forget(NOTE_ID); void save(state, ''); } });
    for (const [b, mode] of writeButton ? [[writeButton, 'short'], [writeFull, 'full']] : []) {
      b.addEventListener('pointerdown', event => event.preventDefault());
      b.addEventListener('click', () => void afterDictation(() => writeNote(state, mode)));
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
    // first so that none reaches the page's Send and posts the draft under this window. Alt+R (app.js `refineKey`'s test) and
    // the page's RA&S key, Ctrl+Alt+Shift+R (`rasKey`), are this window's own Refine button, for the same reason: the page's
    // Refine would rewrite that hidden draft, and its RA&S would send it.
    state.onKey = event => {
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation();
        if (state.picker) { closePicker(state); say(state, 'Claude’s blocks were closed; your note is unchanged.'); }
        else if (!rasMenu.hidden) state.menu(false); else close();
      }
      else if ((event.key === 'Enter' && (event.ctrlKey || event.metaKey)) || (event.key === 'F11' && event.shiftKey) || (event.key === 'F4' && !event.ctrlKey && !event.altKey)) {
        event.preventDefault(); event.stopPropagation(); void saveWithStructure(state);
      }
      else if (refineKey(event)) { event.preventDefault(); event.stopPropagation(); refineButton.click(); }
    };
    window.addEventListener('keydown', state.onKey, true);
    current = state;
    paintButtons(state); count(state); paintVersionButton(state); paintRecovery(state);
    if (noteKey) {
      state.unwatchVersions = subscribeVersions(changed => { if (changed === noteKey && current === state) paintVersionButton(state); });
      void loadVersions(noteKey);
    }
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
    const waiting = open.dictation && (['starting', 'recording', 'paused'].includes(open.dictation.state()) ||
      open.dictation.recorder.pending() || open.dictation.draining(NOTE_ID));
    open.dictationClosing = !!waiting;
    if (waiting && open.key) closedDictation.set(open.key, open);
    if (open.dictation) {
      void open.dictation.close();
      void open.dictation.recorder.settled().then(() => {
        if (current === open) return;
        if (closedDictation.get(open.key) === open) closedDictation.delete(open.key);
        open.dictationClosing = false; open.structure?.forget(NOTE_ID);
        open.shown?.abort(); open.entry.abort(); void open.dictation.destroy();
      });
    }
    current = null;
    try { open.unwatchVersions?.(); } catch (_) { /* already gone */ }
    if (!open.run?.dictated) open.run?.controller.abort();
    open.writing?.controller.abort();
    if (!waiting) { open.shown?.abort(); open.entry.abort(); }
    clearTimeout(open.structureTimer); if (!waiting) open.structure?.forget(NOTE_ID);
    window.removeEventListener('keydown', open.onKey, true);
    window.removeEventListener('storage', open.onStorage);
    document.removeEventListener('selectionchange', open.onSelection);
    open.layer.remove();
    if (open.edit?.outcome === 'memoryOnly' || open.recoveryUnverified) notify(open.name + ': not kept locally; this page still holds the complete edit. A reload cannot recover memory-only words.',
      { reopen: () => globalThis.opcNoteEditor.open({ ...open.args, afterSave: null }) });
    if (!waiting && open.edit && open.edit.record.text === open.edit.record.base && open.edit.record.original === null && open.edit.record.parked == null)
      edits().clear(open.edit.record.id, open.edit.witness);
    if (!document.querySelector('.opc-note-editor')) document.body.classList.remove('opc-note-open');
    // Back to the button that opened it (never a text field: that would raise a keyboard again).
    if (open.opener?.isConnected && open.opener.tagName === 'BUTTON') try { open.opener.focus({ preventScroll: true }); } catch (_) { /* gone */ }
    return true;
  }
  // ⤢ in this window keeps its shared tap rule; ⌨ in either window acts on its own lift and click (textEntry, m.js's rule),
  // so its click is never swallowed here; the window's other buttons keep the click they have always had.
  if (globalThis.addEventListener) liftTaps(event =>
    current && config.sheet && keyboardUp(current.box) && current.layer.contains(event.target) ? event.target.closest?.('.opc-msg-grow') : null);
  // Quiet kept versions. The count is actual only after an on-demand read; availability without a number is not a guess.
  // A failed read never blocks Save. No poll, dialog, confirmation or expiry.
  const versionMemory = new Map(), versionLoaders = new Map(), versionWatchers = new Set();
  function registerVersions(key, load) {
    if (typeof key === 'string' && key && typeof load === 'function') versionLoaders.set(key, load);
  }
  function rememberVersions(key, state) {
    if (!key) return;
    versionMemory.set(key, state);
    for (const fn of [...versionWatchers]) { try { fn(key, state); } catch (_) { versionWatchers.delete(fn); } }
  }
  function versionState(key) { return versionMemory.get(key) || null; }
  function versionLabel(state) {
    if (!state) return '';
    if (state.status === 'ready' && state.count > 1) return state.count + ' versions';
    if (state.status === 'available') return 'versions';
    return '';
  }
  function subscribeVersions(fn) {
    if (typeof fn !== 'function') return () => {};
    versionWatchers.add(fn);
    return () => { versionWatchers.delete(fn); };
  }
  async function loadVersions(key) {
    const load = versionLoaders.get(key);
    if (!load) return versionState(key);
    try {
      const data = await load();
      if (!data || !Array.isArray(data.versions)) throw new Error(data?.error || 'versions unavailable');
      const state = { status: 'ready', count: Number.isFinite(data.versionCount) ? data.versionCount : data.versions.length,
        versions: data.versions, current: typeof data.current === 'string' ? data.current : '',
        revision: typeof data.snapshotRevision === 'string' ? data.snapshotRevision : '' };
      rememberVersions(key, state);
      return state;
    } catch (error) {
      rememberVersions(key, { status: 'unavailable', error: error?.message || 'versions unavailable' });
      return null;
    }
  }
  function noteAvailability(key) {
    const state = versionState(key);
    if (state?.status === 'ready' || state?.status === 'unavailable') return;
    rememberVersions(key, { status: 'available' });
  }
  function joinVersions(versions, current) {
    const seen = new Set(), parts = [];
    for (const text of [current, ...(versions || []).map(version => version.text)]) {
      if (typeof text !== 'string' || seen.has(text)) continue;
      seen.add(text); parts.push(text);
    }
    return parts.join('\n\n---\n\n');
  }
  function fillVersions(host, state, actions) {
    host.replaceChildren();
    if (!state || state.status === 'unavailable') {
      host.append(el('p', 'opc-note-versions-status', 'Versions are unavailable. Save still works; your words stay in the note.'));
      return;
    }
    if (state.status === 'available') {
      host.append(el('p', 'opc-note-versions-status', 'Versions are kept. The exact list has not been read yet.'));
      return;
    }
    for (const version of state.versions || []) {
      const row = el('div', 'opc-note-version'), words = el('pre', 'opc-note-version-text'), use = el('button', 'opc-note-button opc-note-version-use', 'Use this version');
      words.textContent = version.text; use.type = 'button';
      use.title = 'Save this exact version as the note. Words still being typed stay in the note; they are not this save.';
      use.addEventListener('pointerdown', event => event.preventDefault());
      use.addEventListener('click', () => actions.use(version.text, state.current));
      row.append(words, use); host.append(row);
    }
    if ((state.count || 0) > 1) {
      const join = el('button', 'opc-note-button opc-note-versions-join', 'Keep both joined');
      join.type = 'button';
      join.title = 'Save the exact versions joined, as an ordinary note. A join over 16,000 characters is kept here whole and is not the current note.';
      join.addEventListener('pointerdown', event => event.preventDefault());
      join.addEventListener('click', () => actions.join(joinVersions(state.versions, state.current)));
      host.append(join);
    }
  }
  function paintVersionButton(open) {
    const label = versionLabel(versionState(open.key));
    const unavailable = versionState(open.key)?.status === 'unavailable';
    open.versionsButton.hidden = !label && !unavailable;
    open.versionsButton.textContent = label || (unavailable ? 'versions unavailable' : '');
    if (unavailable) open.versionsButton.title = 'Versions could not be read. Save still works.';
  }
  async function toggleVersions(open) {
    if (!open.versionsList) return;
    if (!open.versionsList.hidden) { open.versionsList.hidden = true; return; }
    open.versionsList.hidden = false;
    fillVersions(open.versionsList, { status: 'available' }, {});
    const state = await loadVersions(open.key);
    if (current !== open) return;
    paintVersionButton(open);
    fillVersions(open.versionsList, state || versionState(open.key), {
      use: text => void applyVersion(open, text),
      join: joined => {
        if (joined.length > LIMIT) {
          const words = el('pre', 'opc-note-version-text'); words.textContent = joined;
          open.versionsList.append(el('p', 'opc-note-versions-status', 'Joined note is ' + joined.length.toLocaleString() +
            ' characters, over the 16,000 current-note limit, so it is not the current note. The full words stay here; nothing was cut.'), words);
          return;
        }
        void applyVersion(open, joined);
      },
    });
  }
  function mountVersions(host, key) {
    const button = el('button', 'opc-note-versions-btn', versionLabel(versionState(key)) || 'versions');
    button.type = 'button'; button.title = 'Exact kept versions. Looking does not change the note.';
    const list = el('div', 'opc-note-versions-list'); list.hidden = true;
    button.addEventListener('click', event => {
      event.preventDefault(); event.stopPropagation();
      if (!list.hidden) { list.hidden = true; return; }
      list.hidden = false;
      void loadVersions(key).then(state => fillVersions(list, state || versionState(key), {
        use: text => host.dispatchEvent(new CustomEvent('opc-note-use-version', { bubbles: true, detail: { key, text } })),
        join: joined => host.dispatchEvent(new CustomEvent('opc-note-join-versions', { bubbles: true, detail: { key, text: joined } })),
      }));
    });
    host.append(button, list);
    return button;
  }

  globalThis.opcNoteEditor = Object.freeze({
    open, close, isOpen: () => !!current,
    // The page's layout, its Refine-key hint, its screen hold and its status line: the phone page (m.js) asks for the
    // whole-screen sheet and holds the screen awake while a Refine & Save runs; notify is where a run's outcome away
    // from its window is said (an error also marks Status/⋯ red there; never a floating toast).
    configure({ sheet, setup, awake, notify, structureClock } = {}) {
      if (typeof sheet === 'boolean') config.sheet = sheet; if (typeof setup === 'string' && setup) config.setup = setup;
      if (typeof awake === 'function') config.awake = awake; if (typeof notify === 'function') config.notify = notify;
      if (structureClock && typeof structureClock === 'object') config.structureClock = structureClock;  // a test's { now, timers } for 🧱
    },
    // The notes a Refine & Save is still refining and saving in the background (their keys).
    pending: () => [...runs.keys()],
    registerVersions, loadVersions, versionState, versionLabel, subscribeVersions, noteAvailability, mountVersions, joinVersions, fillVersions,
    // A note's row status: 'pending' (refining and saving in the background), 'done' (just saved: the brief done cue),
    // 'failed' (its background run stopped: red, kept until the note is opened) or ''. Row painters paint it as they
    // paint the row (attribute data-note-pending, styled by note-editor.css).
    status: key => statuses.get(key)?.status || '',
    // fn(key, status) hears every change of a row status; answers its unsubscribe (a frame calls it as its page goes).
    subscribe(fn) {
      if (typeof fn !== 'function') return () => {};
      watchers.add(fn);
      return () => { watchers.delete(fn); };
    },
    // The pieces the reply view (reply.js) shares with this window, so neither keeps a copy: this browser's Refine settings,
    // prompts, a turn's context read, Claude's model, request and reply parser, what kind of subject a context holds and a
    // call's parts and words, a block's drawing, the note over the page, the message in view, the phone's tap rule, a window's Refine key
    // and what a Refine cost (onto the grand total). writerNoteText and the noteParts helpers are the saved note's fixed
    // label check and checksum envelope, for checks.
    engine: Object.freeze({ refineSettings, refineParts, noteConversation, contextSaid, writerSettings, writerLabel, writerRequest, parseBlocks,
      subjectKind, callParts, callSaid, sizeSaid, utf8Size, drawBlock, notify, holdAwake, messageView, textEntry, keyboardUp, liftTaps, refineKey, spent,
      writerNoteText, sealNoteBody, strictNoteParts, notePartBlocks, notePartLabel, notePartsHeader, notePartsEnvelope, notePartsDigest }),
    // For checks: what the open window holds.
    text: () => current?.box.value ?? null,
    request: () => current?.lastRequest ?? null,
    structureRequest: () => current?.lastStructureRequest ?? null,
    // For checks: Claude writes the note's last request (system, user) and the reply parser.
    writeRequest: () => current?.lastWrite ?? null,
    blocks: parseBlocks,
    // For checks: the three fixed label lines and the saved note's envelope (strict is the pure structural check).
    noteParts: Object.freeze({ labels: NOTE_WRITER_LABEL_LINES, strict: strictNoteParts, blocks: notePartBlocks, header: notePartsHeader,
      envelope: notePartsEnvelope, digest: notePartsDigest, seal: sealNoteBody, join: writerNoteText }),
  });
})();
