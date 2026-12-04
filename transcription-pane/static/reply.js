/* Reply to an earlier turn: one dedicated view over the whole screen, opened by the ↩ on a message head or a tool call (m.js, sessions.js
 * through its parent; a ★ entry's ⋯), in the page that holds the text box, so it covers that box and there are never two. A turn is an
 * assistant's reply, Dan's own message (one he follows up on: the blocks say what Dan said) or a tool call (exactly one block, written from
 * its input and output; REPLY_WRITER_KINDS). Three phases in one window,
 * around ONE textarea (the phone's keyboard never drops between them):
 *   1. His instruction: an empty box; the standard Refine (selection, After ---, Undo) with the turn's own conversation as context.
 *   2. The blocks: Claude's sealed note-writer call with the reply prompt, each block opening with a ### heading, short (✍️ Short, the go
 *      button, and RA&B) or full (✍️ Full beside it: the prompt as it always was); a checkbox sheet (one block skips it). The heading is simply the block's first line, so it renders on the sheet and the card and stays in the quote of the
 *      message; a block without one (an old stored pill, or Claude left it out) is read whole, as ever. His instruction does double duty:
 *      where it makes clear what he wants to ask about a block, that block also carries a draft of his words after a REPLY_DRAFT_MARK line
 *      (splitDraft), never part of the summary. The writer cites exact source passages; writerBlocks accounts for every source word,
 *      with only explicit agent directions removed. Unassigned words and new topics get kind: 'words' blocks, with no sent summary.
 *      A separately witnessed, emoji-only agent answer becomes its own checked words block; it is never source attribution.
 *   3. One pill per block, in the draft chips' look: its summary, and the box for his own words, each pill refining on its own. A draft
 *      is simply the pill's text, already clean (refined), for him to edit, Refine or clear.
 * RA&B (Refine, then the blocks) and ✍️ Short / Full from the instruction free the box for his reply while they run: the instruction waits above as a one-line stub with the chain's
 * Cancel, and the box becomes the holding box (r.holding, a target of its own), whose words go into the block they belong to (hold, pour).
 * Closing the view stops none of it: the writer is the reply's (writers), its blocks land in the stored reply (land; several wait on a stored
 * sheet, r.sheet), and RA&B's → Send choices go on through Send when every block has a draft of his words and he said nothing meanwhile
 * (→ Send closes the view itself the moment its Refine starts).
 * A region Refine in the instruction or a pill is followed by the 🧱 background structure pass (replyStructure: headings and
 * paragraphs, never his words), and Send waits for one running on a pill it sends.
 * Send hands the ticked pills to the page's ordinary Send (host.send): the phone core, or the deferred desktop draft owner.
 * Once handed over that owner keeps the words and retained delivery evidence; a stop names its pill and the next step. A draft he has
 * not yet had in the box (unread, ✎ on its chip) does not count as words until it has been shown there, so nothing he hasn't seen goes out.
 * A reply is per turn and per device: kept in browser storage, read back, one entry per turn, garbage-collected on every load and
 * save (GC_AGE untouched, GC_COUNT newest); deleted for good, every stored copy, from its ↩ pill's ✕ or hold menu or the view's 🗑 Delete,
 * and back with Restore deleted draft (discard, restore). Tabs share the store: a tab's copy follows it (storage events, and a look before every
 * write), so a stale tab never writes over newer words and words edited in two tabs both stay. A record that fails validation becomes
 * a reply holding its raw text, so nothing about it can stop a page. Nothing is stored anywhere else, and a turn needs no star
 * (context.ref: the row's ref). The context is the whole turn, however long (context.whole), never the note's head-and-tail crop.
 * The prompts are fixed defaults (REPLY_* in refine-defaults.js); Reply supplies its own system to note-editor.js's shared request engine.
 * The message he is answering stays in view through all three phases (messageView in note-editor.js, shared with the Edit Note window).
 * What each control does at this moment is one table (TIPS): the desktop's hover text, set with each label in paint, and on the phone the
 * same words under a ? (showHelp). */
(() => {
  'use strict';
  const GC_AGE = 36 * 3600 * 1000, GC_COUNT = 12, EXCERPT = 160, BREAK = '\n\n---\n\n', WRITER_LIMIT = 8 * 1024 * 1024;  // WRITER_LIMIT: note_writer.BODY_LIMIT
  const config = { sheet: false, setup: 'the editor’s ⚙ Refine settings (desktop)', prefix: 'pane_replies_v1:', host: null };
  const replies = new Map(), texts = new Map(), jobs = new Map(), listeners = new Set();  // texts: the turn's text, page memory only
  // writers: the block writer running for a reply (its key → { controller, mode, through }), page memory only and never the view's, so
  // closing the view never stops it: its blocks land in the stored reply (writeBlocks, land).
  const writers = new Map();
  // origins: where a chain that ends in its own Send was started (its key → { target, origin }), page memory only: the Manager
  // chosen when → Send or RA&S was pressed, so that Send goes there whatever is selected later.
  const origins = new Map();
  const submitting = new WeakSet();  // one handoff while a captured Manager's authority is being read
  const seen = new Map(), carets = new WeakMap();  // seen: the exact entry this page last read or wrote; carets: each target's selection, page memory only
  // What this page last took in from each other owner, per key: an unchanged other-owner version is not re-merged
  // over this page's newer words. Without it, a version both tabs have long moved past keeps looking new.
  const ownerSeen = new Map();
  // Replies deleted on this page (discard): a late ending of their Refine, writer or Send writes nothing back.
  const discarded = new WeakSet();
  let view = null, shelfRow = null, loaded = false, lastWrite = null;

  const engine = () => globalThis.opcNoteEditor.engine;
  function el(tag, cls, content) { const n = document.createElement(tag); if (cls) n.className = cls; if (content !== undefined) n.textContent = content; return n; }
  function store() { try { return globalThis.localStorage || null; } catch (_) { return null; } }
  const clock = seconds => Number.isFinite(seconds) && seconds > 0 ? new Date(seconds * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '';
  const palette = () => globalThis.opcDrafts?.PALETTE || [['yellow', '#f5c518'], ['cyan', '#22c7e8'], ['pink', '#ff5fa2'], ['green', '#3fcf6a']];
  // A block's heading, its first line when that is a Markdown heading, without the marks; '' when it has none.
  const HEADING_MARK = /^\s*#{1,6}[ \t]+/;
  const headingOf = summary => HEADING_MARK.test(summary) ? summary.replace(HEADING_MARK, '').split('\n')[0].replace(/(?:[ \t]+#+)?[ \t]*$/, '').replace(/[*`]/g, '') : '';
  // A block as Claude wrote it, split at its first bare REPLY_DRAFT_MARK: the summary before it, source quotations after it. The quote
  // to the Manager is made from the summary, so nothing after a marker reaches it, wherever on a line the marker sits; one merely mentioned,
  // in backticks or quotes (a turn about this very code), is text. No marker, or nothing after it: a blank box.
  function splitDraft(block) {
    const own = block.split('\n', 1)[0].trim() === REPLY_WORDS_MARK;
    if (own) block = block.includes('\n') ? block.slice(block.indexOf('\n') + 1).trimStart() : '';
    const hit = new RegExp('(^|[^`\'"‘“])' + REPLY_DRAFT_MARK + '(?![`\'"’”])').exec(block);
    if (!hit) return { summary: block, draft: '', ...(own ? { kind: 'words' } : {}) };
    const at = hit.index + hit[1].length;
    return { summary: block.slice(0, at).replace(/\s+$/, ''), draft: block.slice(at + REPLY_DRAFT_MARK.length).trim(), ...(own ? { kind: 'words' } : {}) };
  }
  // @beacon[
  //   id=opc-pane@replyWriterBlocks,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The Reply writer's source-backed boundary: drafts cite exact source passages and only explicit agent directions may be removed. Unassigned source survives in order. Bare machine marker lines separate a feedback object from source drafts even without a repeated block delimiter. Feedback must witness an exact source request and supply only emojis; it becomes one checked words block. Existing trailing source emoji and the witnessed request cannot be removed; an existing answer suppresses another. No composer or Send owner changes.,
  // ]
  function writerBlocks(text, source, call = false) {
    // A generated answer has a distinct carrier, never the source-quotation grammar. Keycaps are emoji; bare digits and prose are not.
    const emojiLine = value => {
      if (typeof value !== 'string') return '';
      const line = value.trim(), symbols = line.replace(/[ \t]/g, '');
      return /^(?:[0-9#*]\uFE0F?\u20E3|[\p{Extended_Pictographic}\p{Emoji_Presentation}\uFE0F\u200D\u{1F3FB}-\u{1F3FF}])+$/u.test(symbols)
        && /[\p{Extended_Pictographic}\p{Emoji_Presentation}]|[0-9#*]\uFE0F?\u20E3/u.test(symbols) ? line : '';
    };
    const quotes = value => {
      try { const list = JSON.parse(value); return Array.isArray(list) && list.every(s => typeof s === 'string' && s.trim()) ? list : []; }
      catch (_) { return value.trim() ? [value.trim()] : []; }  // an exact legacy draft is also a source quotation
    };
    // Both machine markers are unambiguous on a bare line. The sealed writer may omit a repeated NOTE-BLOCK before them.
    const machineBoundary = new RegExp('(?=^(?:' + REPLY_FEEDBACK_MARK + '|' + REPLY_OMIT_MARK + ')[ \\t]*\\r?$)', 'm');
    const raw = writerReasoning(text) ? [] : engine().parseBlocks(text).flatMap(part => part.split(machineBoundary).map(p => p.trim()).filter(Boolean)),
      removed = [], blocks = [];
    const tail = source.trimEnd().split('\n').at(-1), existingAnswer = emojiLine(tail);
    let feedback = null;
    for (const part of raw) {
      const mark = part.split('\n', 1)[0].trim();
      if (mark === REPLY_FEEDBACK_MARK) {
        try {
          const value = JSON.parse(part.slice(part.indexOf('\n') + 1)), answer = emojiLine(value?.answer);
          if (!feedback && answer && Object.keys(value).sort().join(',') === 'answer,request' &&
              typeof value.request === 'string' && value.request.trim() && source.includes(value.request))
            feedback = { request: value.request, answer };
        } catch (_) { /* unusable feedback adds no answer, never a default rating */ }
      } else if (mark === REPLY_OMIT_MARK) {
        try {
          const list = JSON.parse(part.slice(part.indexOf('\n') + 1));
          if (Array.isArray(list) && list.every(s => typeof s === 'string' && s.trim())) removed.push(...list);
        } catch (_) { /* unusable removal evidence removes nothing */ }
      } else {
        const block = splitDraft(part);
        if (block.summary.trim() && !reasoningBlock(block)) blocks.push({ ...block, passages: quotes(block.draft) });
      }
    }
    if (call) {
      const related = blocks.filter(b => b.kind !== 'words');
      if (related.length > 1) {
        const passages = related.flatMap(b => b.passages);
        const joined = { summary: related.map(b => b.summary).join('\n\n'), draft: passages.length ? JSON.stringify(passages) : '', passages };
        blocks.splice(0, blocks.length, joined, ...blocks.filter(b => b.kind === 'words'));
      }
    }
    const claims = [], overlaps = (start, end, list = claims) => list.some(c => start < c.end && end > c.start);
    const locate = passages => {
      const found = []; let from = 0;
      for (const passage of passages) {
        let at = source.indexOf(passage, from);
        while (at >= 0 && (overlaps(at, at + passage.length) || overlaps(at, at + passage.length, found))) at = source.indexOf(passage, at + 1);
        if (at < 0) return [];  // never accept a partial or paraphrased draft
        found.push({ start: at, end: at + passage.length }); from = at + passage.length;
      }
      return found;
    };
    for (const block of blocks) claims.push(...locate(block.passages).map(c => ({ ...c, block })));
    // A draft wins over removal. Neither an existing trailing emoji nor the witnessed feedback request is a removable direction.
    const protectedSource = [
      ...(existingAnswer ? [{ start: source.lastIndexOf(existingAnswer), end: source.trimEnd().length }] : []),
      ...(feedback ? [{ start: source.indexOf(feedback.request), end: source.indexOf(feedback.request) + feedback.request.length }] : []),
    ];
    for (const passage of removed)
      claims.push(...locate([passage]).filter(c => !overlaps(c.start, c.end, protectedSource)).map(c => ({ ...c, omit: true })));
    claims.sort((a, b) => a.start - b.start);
    const result = [], fallback = { summary: '### Your words', kind: 'words' };
    const append = (block, words) => {
      if (!words.trim()) return;
      const last = result.at(-1);
      if (last?._block === block) last.draft += '\n\n' + words.trim();
      else result.push({ summary: block.summary, ...(block.kind === 'words' ? { kind: 'words' } : {}), draft: words.trim(), _block: block });
    };
    let at = 0;
    for (const claim of claims) {
      append(fallback, source.slice(at, claim.start));
      if (!claim.omit) append(claim.block, source.slice(claim.start, claim.end));
      at = claim.end;
    }
    append(fallback, source.slice(at));
    // Requested topics without words retain the ordinary empty-box lifecycle. Never use a model-written draft as text.
    for (const block of blocks) if (!claims.some(c => c.block === block) && !block.draft.trim()) {
      const next = result.findIndex(b => blocks.indexOf(b._block) > blocks.indexOf(block));
      result.splice(next < 0 ? result.length : next, 0, { summary: block.summary, draft: '', ...(block.kind === 'words' ? { kind: 'words' } : {}), _block: block });
    }
    const materialized = result.map(({ _block, ...block }) => block);
    if (feedback && !existingAnswer) materialized.push({ summary: '### Reply agent feedback', kind: 'words', draft: feedback.answer });
    return materialized;
  }
  // A chain on this page is working on the reply: RA&B's or the instruction's Refine, a pill's, or Claude writing its blocks.
  const running = r => jobs.has('i:' + r.key) || writers.has(r.key) || r.pills.some(p => jobs.has(p.id));
  // A staged Send's stop can leave no pills. Keep its status until opened, without keeping a second sendable copy.
  const hasWork = r => !!r.pills.length || !!r.instruction.text.trim() || !!r.holding?.text.trim() || !!r.sheet || !!r.said?.sendStop || writers.has(r.key);
  // The words a reply holds, as one comparable value: instruction, holding box, every pill. A durable claim that
  // carries these has everything the memory copy has, so collecting the memory copy loses nothing.
  const wordsOf = rr => JSON.stringify([rr.instruction.text, rr.holding?.text ?? null, ...(rr.pills || []).map(p => [p.id, p.text, p.ticked ?? false, p.unread ?? false])]);
  const blank = () => ({ text: '', alt: null, refined: '' });
  const targetId = (r, target) => target === r.instruction ? 'i:' + r.key : target === r.holding ? 'h:' + r.key : target.id;
  // The holding box comes first while it exists: words waiting for a block are always the ones on screen (hold).
  const shownTarget = r => r.holding || r.pills.find(p => p.id === r.active) || r.instruction;
  // Words tick a pill, but a draft only once the box has shown it (unread: paint clears it), so Send · N counts what he has seen.
  const goes = p => !!p.text.trim() && p.ticked !== false && !p.unread;
  // The box is the truth for the target it shows, and only that one: mid-move it still holds the last target's words.
  const settle = r => { if (view?.reply === r && view.shown === shownTarget(r)) view.shown.text = view.box.value; };
  // A press on one of the view's controls leaves the box its focus, so its selection and the phone's keyboard stay; with the phone's
  // keyboard already down the press keeps its native default, because preventing it can revive the box's old focus on iOS (m.js
  // wirePasteSelection's rule).
  const keyboardUp = () => engine().keyboardUp(view?.box);
  function keep(event) { if (!config.sheet || keyboardUp()) event.preventDefault(); }
  // A press keep cancels leaves the click to the browser, and nothing here depends on one: on the phone with the keyboard up every control in
  // the view acts as the finger lifts (the tap rule, note-editor.js liftTaps). With the keyboard down, or on a desktop, the native click stands.
  function wireLift() {
    engine().liftTaps(event => {
      const on = view && config.sheet && keyboardUp() && view.layer.contains(event.target);
      const control = on ? event.target.closest?.('a, button, label, .opc-reply-help-sheet') : null;
      return control && control.tagName !== 'A' && !control.closest?.('.opc-dictation-controls') &&
        !control.classList.contains('opc-note-kbd') ? control : null;  // microphone controls and ⌨ own their lift
    });
  }

  // ---- the store: one verified entry per turn; what is empty or old goes. Tabs share it: anything there but what seen holds was
  // written by another tab, and sync takes that in, at once on a storage event and always before anything is written over it.
  function emit() { for (const fn of [...listeners]) { try { fn(); } catch (_) { listeners.delete(fn); } } paintShelf(); }
  let replyRecords = null, replyPrefix = null, replyTab = null;
  function replyOwner() {
    // Per document, not sessionStorage: two frames in one tab share sessionStorage and would look like one owner.
    if (!replyTab) replyTab = 'reply-' + Date.now().toString(36) + Math.random().toString(36).slice(2);
    return replyTab;
  }
  function legacyReply(key, value, parsed) {
    if (!parsed || typeof parsed !== 'object' || String(key).includes('~')) return null;
    if (parsed.schemaVersion !== 1 || key !== config.prefix + parsed.key) return null;
    if (!parsed.turn || typeof parsed.turn.session !== 'string' || typeof parsed.turn.excerpt !== 'string') return null;
    if (!parsed.instruction || typeof parsed.instruction.text !== 'string' || !Number.isFinite(parsed.at)) return null;
    if (parsed.holding && typeof parsed.holding.text !== 'string') return null;
    if (Array.isArray(parsed.pills) && parsed.pills.some(pill => !pill || typeof pill.text !== 'string' || typeof pill.id !== 'string' || typeof pill.summary !== 'string' || !Number.isSafeInteger(pill.color) || pill.color < 0)) return null;
    const alt = parsed.instruction.alt;
    return {
      targetKind: 'replyInstruction', key: parsed.key, id: 'i:' + parsed.key, text: parsed.instruction.text, base: null, keep: true,
      original: alt && alt.kind !== 'refined' && typeof alt.text === 'string' ? alt.text : null,
      parked: alt && alt.kind === 'refined' && typeof alt.text === 'string' ? alt.text : null,
      meta: { reply: parsed },
    };
  }
  function replyEdits() {
    if (replyRecords && replyPrefix === config.prefix) return replyRecords;
    const api = globalThis.opcEditRecords;
    if (!api || typeof api.create !== 'function') throw new Error('edit records are unavailable');
    replyPrefix = config.prefix;
    replyRecords = api.create({ prefix: config.prefix, storage: store, tabId: replyOwner(), legacy: legacyReply });
    return replyRecords;
  }
  function targetWords(target) {
    const alt = target && target.alt && typeof target.alt.text === 'string' ? target.alt : null;
    return {
      text: target && typeof target.text === 'string' ? target.text : '',
      original: alt && alt.kind !== 'refined' ? alt.text : null,
      parked: alt && alt.kind === 'refined' ? alt.text : null,
    };
  }
  // Another owner may already hold the wanted id, so the owner's collision rule allocates a free one: each target's
  // own record is found by the wanted id it carries (meta.wanted), never by the id it asked for. Without this, a
  // second tab's every save begins a fresh random-id record and the drop loop below clears it in the same task.
  const targetIds = new Map();
  function publishTarget(id, key, kind, target, meta) {
    const words = targetWords(target);
    const edits = replyEdits();
    let existing = null;
    const memo = targetIds.get(id);
    if (memo) { const byId = edits.read(memo); if (byId && byId.record.owner === replyOwner() && byId.record.key === key) existing = byId; }
    if (!existing) existing = edits.read({ includeResolved: true }).find(entry => entry.record.owner === replyOwner() && entry.record.key === key &&
      entry.record.targetKind === kind && (entry.record.meta?.wanted ?? entry.record.id) === id);
    const patch = { ...words, meta: { ...meta, wanted: id } };
    if (existing) { targetIds.set(id, existing.record.id); return edits.transition(existing.record.id, patch); }
    const began = edits.begin({ targetKind: kind, key, id, base: null, keep: true, ...patch });
    targetIds.set(id, began.record.id);
    return began;
  }
  function publishReply(r) {
    const shell = JSON.parse(JSON.stringify(r));
    const instruction = publishTarget('i:' + r.key, r.key, 'replyInstruction', r.instruction, { reply: shell });
    if (!instruction || instruction.outcome === 'memoryOnly') return false;
    if (r.holding) {
      const held = publishTarget('h:' + r.key, r.key, 'replyInstruction', r.holding, { holding: true });
      if (!held || held.outcome === 'memoryOnly') return false;
    }
    const liveIds = new Set(['i:' + r.key, ...(r.holding ? ['h:' + r.key] : []), ...r.pills.map(pill => pill.id)]);
    try {
      for (const entry of replyEdits().read({ key: r.key, includeResolved: true })) {
        if (entry.record.owner !== replyOwner() || !entry.witness) continue;
        if (liveIds.has(entry.record.meta?.wanted ?? entry.record.id)) continue;
        replyEdits().clear(entry.record.id, entry.witness, { released: true });
      }
    } catch (_) { /* a dropped target's version remains until the next save; the logical reply no longer shows it */ }
    for (const pill of r.pills) {
      const saved = publishTarget(pill.id, r.key, 'replyPill', pill, {
        summary: pill.summary, kind: pill.kind, color: pill.color, ticked: pill.ticked, unread: pill.unread, refined: pill.refined || '',
      });
      if (!saved || saved.outcome === 'memoryOnly') return false;
    }
    const legacyKey = config.prefix + r.key, legacy = storedLegacy(legacyKey);
    if (legacy !== null && replyEdits().read(instruction.record.id)?.outcome === 'kept') {
      try { if (store()?.getItem(legacyKey) === legacy) store().removeItem(legacyKey); } catch (_) { /* the versioned copy is the authority */ }
    }
    return true;
  }
  function storedLegacy(key) { try { return store()?.getItem(key) ?? null; } catch (_) { return null; } }
  function logicalOf(entry, entries) {
    if (!entry?.record.meta?.reply) return null;
    const reply = JSON.parse(JSON.stringify(entry.record.meta.reply));
    const alt = entry.record.original != null ? { text: entry.record.original, kind: 'original' } : entry.record.parked != null ? { text: entry.record.parked, kind: 'refined' } : null;
    reply.instruction = { ...(reply.instruction || { refined: '' }), text: entry.record.text, alt };
    const pills = new Map((reply.pills || []).map(pill => [pill.id, { ...pill }]));
    const mine = entries.filter(item => item.record.owner === entry.record.owner && item.record.targetKind === 'replyPill' && item.record.key === entry.record.key);
    const newest = new Map();
    for (const pill of mine) {
      const prev = newest.get(pill.record.id);
      if (!prev || pill.record.at > prev.record.at || (pill.record.at === prev.record.at && pill.record.rev > prev.record.rev)) newest.set(pill.record.id, pill);
    }
    for (const pill of newest.values()) {
      const meta = pill.record.meta || {}, pid = meta.wanted ?? pill.record.id;
      const prior = pills.get(pid) || { id: pid, summary: meta.summary || '', color: meta.color || 0 };
      const pillAlt = pill.record.original != null ? { text: pill.record.original, kind: 'original' } : pill.record.parked != null ? { text: pill.record.parked, kind: 'refined' } : null;
      const { wanted, ...fields } = meta;
      // The instruction's shell and the pill's own record each snapshot this pill: words and alt from the record,
      // its per-pill state from whichever snapshot is newer (a shell another tab wrote can be newer than the
      // pill records this page last saved).
      const shell = (reply.pills || []).find(item => item.id === pid);
      const state = pill.record.at >= entry.record.at || !shell ? fields
        : { ...fields, unread: shell.unread, ticked: shell.ticked, summary: shell.summary, kind: shell.kind, color: shell.color };
      pills.set(pid, { ...prior, ...state, id: pid, text: pill.record.text, alt: pillAlt });
    }
    reply.pills = [...pills.values()];
    return JSON.stringify(reply);
  }
  // Each owner's newest version of one reply, oldest first: a page takes every stored version in before it writes, so a
  // later version was written over the earlier ones.
  function ownerVersions(key) {
    let entries = [];
    try { entries = replyEdits().read({ key, includeResolved: true }); } catch (_) { return []; }
    const byOwner = new Map();
    for (const entry of entries) {
      if (entry.record.key !== key || entry.record.meta?.holding || !entry.record.meta?.reply) continue;
      const prev = byOwner.get(entry.record.owner);
      if (!prev || entry.record.at > prev.record.at || (entry.record.at === prev.record.at && entry.record.rev > prev.record.rev)) byOwner.set(entry.record.owner, entry);
    }
    return [...byOwner.values()].sort((a, b) => a.record.at - b.record.at || a.record.rev - b.record.rev)
      .map(entry => ({ owner: entry.record.owner, at: entry.record.at, raw: logicalOf(entry, entries) })).filter(item => item.raw);
  }
  // Every other owner's newest instruction and pills, through the existing merge, before this page writes. Oldest first, so a
  // reload ends on the newest words (each later version took the earlier ones in); two pages that both changed a target keep both.
  function absorbOthers(key) {
    for (const item of ownerVersions(key)) {
      if (item.owner === replyOwner()) continue;
      const mark = item.owner + '\u0000' + key;
      if (ownerSeen.get(mark) === item.raw) continue;  // already taken in; this page has since said its own words over it
      if (item.raw !== (seen.get(key) ?? null)) reconcile(key, item.raw);
      ownerSeen.set(mark, item.raw);
    }
    const legacy = storedLegacy(config.prefix + key);
    if (legacy && legacy !== (seen.get(key) ?? null)) reconcile(key, legacy);
  }
  function assembled(key) {
    const versions = ownerVersions(key);
    if (!versions.length) return null;
    versions.sort((a, b) => {
      let left = 0, right = 0;
      try { left = JSON.parse(a.raw).at || 0; right = JSON.parse(b.raw).at || 0; } catch (_) { /* keep zero */ }
      return right - left;
    });
    return versions[0].raw;
  }
  // all: the reply is finished here (every pill sent, emptied, or deleted). Then every stored version of it this page has taken in
  // goes too, by its exact bytes, whichever page wrote it: an earlier load of this page is another owner, and leaving its version let
  // the next sync bring the reply back, sent pills and all. A version written since this page last took that owner in stays, and comes
  // in as new words; so does one whose words a later version only reverted (takenOwners). Without all (garbage collection) only this
  // page's own records go, as before.
  function forget(key, all = false) {
    const seenRaw = seen.get(key) ?? null, taken = all ? takenOwners(key) : new Set();
    replies.delete(key); seen.delete(key);
    try {
      for (const entry of replyEdits().read({ key, includeResolved: true })) {
        if (entry.record.owner === replyOwner()) replyEdits().clear(entry.record.id, entry.witness, { released: true });
        else if (taken.has(entry.record.owner) && entry.witness) removeExact(entry.witness);
      }
    } catch (_) { /* a missing owner leaves the legacy key to the exact check below */ }
    if (all) for (const mark of [...ownerSeen.keys()]) if (mark.endsWith('\u0000' + key)) ownerSeen.delete(mark);
    const legacyKey = config.prefix + key;
    try { if (seenRaw != null && store()?.getItem(legacyKey) === seenRaw) store().removeItem(legacyKey); } catch (_) { /* a stale entry goes at the next load */ }
  }
  // The other owners whose newest version of this reply this page has taken in, exactly as it is stored now, and whose words the
  // finished reply may take with it: the next version followed them with words of its own, or later versions still hold every one
  // of them. A next version that only puts an earlier version's exact words back (what an older page's stale merge republished) is
  // no successor: that owner's words stay stored, never deleted by the reply's key, and come in again on the next sync.
  function takenOwners(key) {
    const taken = new Set(), versions = ownerVersions(key);
    const parsed = versions.map(item => { try { return JSON.parse(item.raw); } catch (_) { return null; } });
    versions.forEach((item, i) => {
      if (item.owner !== replyOwner() && ownerSeen.get(item.owner + '\u0000' + key) === item.raw && followed(parsed, i)) taken.add(item.owner);
    });
    return taken;
  }
  // Every word a version holds: each target's text and the original or parked words kept beside it.
  const textsOf = v => !v ? [] : [v.instruction, v.holding, ...(v.pills || [])].flatMap(t => t ? [t.text, t.alt?.text] : [])
    .filter(t => typeof t === 'string' && t.trim()).map(t => t.trim());
  function followed(versions, i) {
    const mine = versions[i], next = versions[i + 1];
    if (!mine || !next) return true;  // the newest version (the one this page holds), or one that does not parse: as before
    const later = wordsOf(next);
    if (later === wordsOf(mine) || !versions.slice(0, i).some(v => v && wordsOf(v) === later)) return true;
    const held = versions.slice(i + 1).flatMap(textsOf).join('\n');
    return textsOf(mine).every(t => held.includes(t));
  }
  function removeExact(witness) {
    try {
      const s = store();
      if (!s || s.getItem(witness.key) !== witness.value) return false;
      s.removeItem(witness.key);
      return s.getItem(witness.key) === null;
    } catch (_) { return false; }
  }
  const stored = key => assembled(key) || storedLegacy(config.prefix + key);
  const held = r => view?.reply.key === r.key || running(r);
  const newest = () => [...replies.values()].sort((a, b) => b.at - a.at);
  // GC's one rule.
  const stale = r => Date.now() - r.at > GC_AGE || newest().indexOf(r) >= GC_COUNT;
  // @beacon[
  //   id=opc-pane@replyCollect,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The reply store's garbage collection, on every load, save and return to the tab: an entry untouched for GC_AGE (36 hours) goes, and only the GC_COUNT (12) newest stay (stale); the reply on screen and one with a Refine running are spared until they settle (held). A copy collects only when no owner's version is still waiting to be taken in (sync runs first): aged words are collectible by design, whoever holds them, and each owner's records are its own to clear. A tab cannot see what is open in another, so a held reply collected elsewhere goes back into the store with a fresh age (reconcile). Unsent pills are per device and never pile up.,
  // ]
  function collect() {
    // Collected when no owner's version is waiting to be taken in (sync ran just before), and the copy is stale and
    // unheld: aged words are collectible by design, whoever holds them. Another owner's records are not this page's
    // to clear and stay; a newer own claim reached the copy in sync, so it is never stale underneath newer words.
    const ingested = r => ownerVersions(r.key).every(item => item.owner === replyOwner() || ownerSeen.get(item.owner + '\u0000' + r.key) === item.raw);
    for (const r of newest()) if (!held(r) && stale(r) && ingested(r)) forget(r.key);
  }
  // Every field a painter, a Send or a merge reads, so a record that passes can stop nothing.
  const isObject = o => !!o && typeof o === 'object' && !Array.isArray(o);
  const isTarget = t => isObject(t) && typeof t.text === 'string' && typeof (t.refined ?? '') === 'string' && (t.alt == null || (isObject(t.alt) && typeof t.alt.text === 'string'));
  const isPill = p => isTarget(p) && typeof p.id === 'string' && /^p[0-9a-z]*$/.test(p.id) && typeof p.summary === 'string' && (p.kind == null || p.kind === 'words') && Number.isSafeInteger(p.color) && p.color >= 0;
  const isHolding = h => h == null || (isTarget(h) && (h.writeOnly == null || typeof h.writeOnly === 'boolean') && (h.send == null || typeof h.send === 'boolean') && (h.pick == null || (Array.isArray(h.pick) && h.pick.every(id => typeof id === 'string'))));
  // r.sheet: Claude's blocks waiting for his choice ({blocks: [{summary, draft}], asked}); r.said: what a chain that ended with the view
  // closed said ({text, error}), for the status line on reopening and the ↩ chip's mark.
  const isSheet = s => s == null || (isObject(s) && typeof s.asked === 'string' && Array.isArray(s.blocks) && s.blocks.length > 0 && s.blocks.every(b => isObject(b) && typeof b.summary === 'string' && typeof b.draft === 'string' && (b.kind == null || b.kind === 'words')));
  const isSaid = s => s == null || (isObject(s) && typeof s.text === 'string' && (s.sendStop == null || typeof s.sendStop === 'boolean'));
  const isReply = (r, key) => isObject(r) && r.schemaVersion === 1 && r.key === key && Number.isFinite(r.at) && (r.ref == null || typeof r.ref === 'string') && (r.active == null || typeof r.active === 'string')
    && isObject(r.turn) && typeof r.turn.session === 'string' && typeof r.turn.excerpt === 'string' && isTarget(r.instruction) && Array.isArray(r.pills) && r.pills.every(isPill) && isHolding(r.holding)
    && isSheet(r.sheet) && isSaid(r.said);
  function read(raw, key) { try { const r = JSON.parse(raw); return isReply(r, key) ? r : null; } catch (_) { return null; } }
  // A damaged record, whoever wrote it, never reaches a painter: its raw text is the instruction of a reply of its own, on a ↩ chip where he
  // can read and copy it, and GC takes it like any other.
  function mended(key, raw) {
    return { schemaVersion: 1, key, ref: null, turn: { who: 'assistant', speaker: '', time: null, title: '', session: key.startsWith('item:') ? key.slice(5, key.lastIndexOf('@')) : '', excerpt: 'A damaged reply: its stored text is in the box' },
      instruction: { ...blank(), text: raw }, pills: [], active: null, at: Date.now() };
  }
  const words = t => ({ text: t.text, alt: t.alt ?? null, refined: t.refined ?? '', ticked: t.ticked, unread: t.unread });
  // Another tab's entry into this page's, in place (the view and a running Refine hold these objects), target by target against what this
  // page last saw: what changed on one side stands; a target changed on both keeps both, theirs, a --- line, then these, so nothing is chosen.
  function merge(r, base, theirs) {
    const change = { ours: false, both: false }, was = id => base?.pills.find(p => p.id === id);
    const take = (mine, old, other) => {
      const from = old?.text ?? '';
      if (mine.text === other.text || mine.text === from) Object.assign(mine, words(other));
      else if (other.text === from || !other.text.trim()) change.ours = true;
      else if (!mine.text.trim()) Object.assign(mine, words(other));
      else { mine.text = other.text.replace(/\s+$/, '') + BREAK + mine.text; mine.refined = ''; change.ours = change.both = true; }
    };
    take(r.instruction, base?.instruction, theirs.instruction);
    const pills = [];
    for (const other of theirs.pills) {
      const mine = r.pills.find(p => p.id === other.id), old = was(other.id);
      if (mine) { take(mine, old, other); pills.push(mine); }
      else if (!old || other.text !== old.text) pills.push(other);  // new there, or edited there after it left here
      else change.ours = true;
    }
    for (const mine of r.pills) if (!pills.includes(mine)) {
      const old = was(mine.id);
      if (!old || mine.text !== old.text) { pills.push(mine); change.ours = true; }  // new here, or edited here after it left there
    }
    // Words waiting in a holding box, by the pills' rule: both sides keep theirs, a side that let them go (into a block or back into the
    // instruction, which carries them) is followed only if this side has said nothing new since.
    const heldOld = base?.holding || null, heldThere = theirs.holding || null;
    if (r.holding && heldThere) { take(r.holding, heldOld, heldThere); r.holding.pick ||= heldThere.pick; }
    else if (heldThere) { if (!heldOld || heldThere.text !== heldOld.text) r.holding = { ...words(heldThere), ...(heldThere.writeOnly ? { writeOnly: true } : {}), ...(heldThere.send ? { send: true } : {}), ...(heldThere.pick ? { pick: heldThere.pick } : {}) }; }
    else if (r.holding) { if (!heldOld || r.holding.text !== heldOld.text) change.ours = true; else r.holding = null; }
    // Blocks waiting on the sheet, and what a chain said with the view closed: new there comes in; settled there (OK, Cancel, read) goes here too.
    for (const field of ['sheet', 'said']) {
      if (theirs[field] && !r[field] && !base?.[field]) r[field] = theirs[field];
      else if (!theirs[field] && r[field] && base?.[field]) r[field] = null;
    }
    if (r.destination?.revision === base?.destination?.revision) r.destination = theirs.destination;
    else if (r.destination?.revision !== theirs.destination?.revision) change.ours = true;
    r.pills = pills; r.ref ||= theirs.ref;
    if (r.active && !pills.some(p => p.id === r.active)) r.active = pills[0]?.id || null;
    return change;
  }
  // @beacon[
  //   id=opc-pane@replyReconcile,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=How tabs share the reply store: each owner's newest version of one turn (raw) into this page, oldest owner first so a reload ends on the newest words, from a storage event or the look before every write (sync, save). A version already taken in from its owner (ownerSeen) is not re-merged over this page's newer words; merge keeps what changed on one side and both texts where both changed, in place, so the view and a running Refine hold their objects; clean entries simply follow. A version that changed no words does not make the copy fresh, while an open view stays as fresh as its own durable claim, so an untouched reply still collects and a read one never does. This page republishes its own claim whenever it lags what the page holds (converged tabs write no key, so no bounce) but never republishes a copy past its age: collection has judged those words and a straggler event must not resurrect them, while his own edits always save. A Send in the same tap stops when an owner that held its pills has no claim left (vanished), so a pill sent elsewhere is not sent again; a page's own claim it has not taken in reaches it in sync too. Words this page holds stay, go back into the store and are said; while a reply is open no path empties the box without a word. A damaged record becomes a reply holding its raw text (mended).,
  // ]
  function reconcile(key, raw) {
    const r = view?.reply.key === key ? view.reply : replies.get(key), before = seen.get(key) ?? null, good = read(raw, key);
    const theirs = raw === null ? null : good || mended(key, raw), unsaved = !!r && JSON.stringify(r) !== before, base = read(before, key);
    if (raw === null) seen.delete(key); else seen.set(key, raw);
    if (r) settle(r);
    if (!r) { if (theirs) { replies.set(key, theirs); if (!good) write(theirs); } return; }
    if (!theirs) {
      if (!held(r) && !unsaved) replies.delete(key);
      else if (hasWork(r)) { write(r); say(r, 'Another tab sent, emptied or cleaned up this reply. Your words are kept here.'); }
      return;
    }
    const entryWords = wordsOf(r), had = view?.reply === r ? view.box.value : '', change = merge(r, base, theirs);
    // A version that changed no words does not make this copy fresh: another tab re-publishing what this page already
    // holds must not reset its age, or an untouched reply never grows old enough to collect. An open view, though,
    // stays as fresh as its own durable claim, so what he is reading now is never garbage ahead of him.
    let own = null;
    try { own = ownerVersions(key).find(item => item.owner === replyOwner()) || null; } catch (_) { own = null; }
    if (wordsOf(r) !== entryWords) r.at = Math.max(r.at, theirs.at || 0);
    else if (held(r) && own) r.at = Math.max(r.at, own.at || 0);
    if (hasWork(r)) replies.set(key, r); else replies.delete(key);
    // This page's own durable claim must say what it now holds, or another tab absorbs our stale words over its
    // newer ones. An unchanged claim writes no key, so converged tabs cannot bounce writes between them. A copy
    // past its age is not republished: garbage collection has already judged those words, and a straggler event
    // after it must not give them a fresh lease. His own edits always save.
    let lags = false;
    try { lags = !own ? hasWork(r) : wordsOf(r) !== wordsOf(JSON.parse(own.raw)); } catch (_) { lags = hasWork(r); }
    if (hasWork(r) && (change.ours || (!stale(r) && lags) || (raw !== null && !good))) write(r);
    if (view?.reply !== r) return;
    const shown = shownTarget(r);
    if (view.shown === shown && view.box.value !== shown.text) {
      const { selectionStart: start, selectionEnd: end } = view.box;
      view.box.value = shown.text; view.selection = null;
      try { view.box.setSelectionRange(start, end); } catch (_) { /* not focusable */ }
    }
    if (change.both) say(r, 'Another tab changed this too: both texts are here, a --- line between them.');
    else if (had.trim() && !shown.text.trim()) say(r, 'Another tab sent or emptied what was here.');
    paint();
  }
  // Takes the store in, and says whether this reply had left it: a Send in that tap stops, because its pills may already have gone from another tab.
  function vanished(r) {
    // The old single key's disappearance, per owner: an owner whose claim this page took in held any pill this Send
    // would send, and no other owner's claim is left (sent, emptied or collected there). An owner that never held
    // these pills going missing — its own garbage collection, say — is not this Send's stop.
    const ids = new Set(r.pills.map(p => p.id));
    const knew = [...ownerSeen.keys()].some(mark => {
      if (!mark.endsWith('\u0000' + r.key) || mark.startsWith(replyOwner() + '\u0000')) return false;
      try { return (JSON.parse(ownerSeen.get(mark)).pills || []).some(pill => ids.has(pill.id)); } catch (_) { return false; }
    });
    const gone = knew && !ownerVersions(r.key).some(item => item.owner !== replyOwner());
    sync();
    return gone;
  }
  // The store as it stands into this page: every entry it has not seen, any it has seen go.
  function sync() {
    const s = store(), keys = new Set(replies.keys());
    if (view) keys.add(view.reply.key);
    try {
      if (s) for (let i = s.length - 1; i >= 0; i--) {
        const key = s.key(i);
        if (!key?.startsWith(config.prefix) || key.includes('~')) continue;
        keys.add(key.slice(config.prefix.length));
      }
      for (const entry of replyEdits().read({ includeResolved: true })) if (typeof entry.record.key === 'string') keys.add(entry.record.key);
    } catch (_) { /* what this page holds stays */ }
    let moved = false;
    for (const key of keys) {
        const before = seen.get(key) ?? null;
        absorbOthers(key);
        // This page's own claim (a conversion of legacy bytes, or what a reload lost) is not "another tab": when it
        // is at least as new as the memory copy and says something the copy has not taken in, it reaches the copy
        // here. An older own claim never rolls a newer merge back; the lag-write keeps the claim true to the copy,
        // so an equal moment is the conversion's intake, not a rollback.
        const own = ownerVersions(key).find(item => item.owner === replyOwner());
        const held = view?.reply.key === key ? view.reply : replies.get(key);
        if (own && held && own.raw !== (seen.get(key) ?? null) && own.at >= held.at) reconcile(key, own.raw);
        // Our own older version is not a second "theirs". Reconciling it after absorb puts this page's last text back over the merge.
        if (!seen.has(key)) {
          const raw = stored(key);
          if (raw) reconcile(key, raw);
        }
        // The store's whole durable presence for this key went (collected or cleaned up elsewhere): reconcile its
        // disappearance as before — a held reply goes back into the store and says so, a clean copy nobody uses follows.
        if (seen.has(key) && stored(key) === null) reconcile(key, null);
        if ((seen.get(key) ?? null) !== before) moved = true;
      }
    if (moved) emit();
  }
  // Nothing in the store may stop a page: it is read here, during the page's own startup.
  function load() {
    if (loaded) return; loaded = true;
    try { sync(); collect(); } catch (e) { console.error('reply store', e); }
  }
  // The reply into the store, read back; true once it reads back. seen takes what the store then holds, so a failed write stays this page's own.
  function write(r) {
    r.at = Date.now(); replies.set(r.key, r);
    let kept = false;
    try { kept = publishReply(r); } catch (_) { kept = false; }
    const back = stored(r.key);
    if (back === null) seen.delete(r.key); else seen.set(r.key, back);
    return kept && back !== null;
  }
  // True once it reads back; false says the words are only on this page (the status line says so). Another tab's write comes in first, so
  // an unchanged stale copy publishes nothing over it. A reply this page has since started again (a Refine landing on the emptied one) writes nothing.
  function save(r) {
    if (discarded.has(r)) return true;  // deleted here: nothing of it is written back
    const current = view?.reply.key === r.key ? view.reply : replies.get(r.key);
    if (current && current !== r) return true;
    absorbOthers(r.key);
    const raw = stored(r.key);
    if (raw !== (seen.get(r.key) ?? null)) reconcile(r.key, raw);
    if (!hasWork(r)) { forget(r.key, true); collect(); emit(); return true; }
    const kept = write(r);
    collect(); emit();
    return kept;
  }

  // ---- the turn's context: note-editor.js's reader, read fresh for every job (a turn never changes).
  function contextOf(r, wholeConversation = false) {
    // Fresh for every job: no page map, so a turn that once read unavailable, or has grown since, is read again.
    return { context: { item: r.key, ref: r.ref, whole: true, ...(wholeConversation ? { surroundings: 'whole' } : {}) } };
  }
  async function readTurn(r, settings, signal, wholeConversation = false) {
    const context = contextOf(r, wholeConversation);
    let data = null, why = '';
    try { data = await engine().noteConversation(context, settings, signal); }
    catch (e) { if (signal.aborted) throw e; why = e.message || 'unknown error'; }
    if (signal.aborted) throw Object.assign(new Error('cancelled'), { userCanceled: true });
    if (wholeConversation && (!data || data.unavailable)) throw new Error('the whole source conversation could not be read' +
      (why || data?.unavailable ? ': ' + (why || data.unavailable) : ''));
    // What could not come is said where he reads it, never cropped silently. The server owns the span;
    // this only repeats its completeness: oversize, partial with the reader's reason, or a preview.
    const part = data?.availability === 'oversize' ? ' · only part of this turn could be read: it is over the reader’s limit'
      : data?.completeness?.status === 'partial' ? ' · only part of this turn could be read: ' + (data.completeness.reason || 'the reader could not prove both ends')
      : data?.completeness === 'preview' ? ' · only a preview of this turn could be read' : '';
    // kind: what the turn is (subjectKind: a tool call, Dan's own message or an assistant's), by the row when nothing was read.
    return { history: data?.history || '', historyBoundaries: data?.historyBoundaries, after: data?.after || '', item: data?.item || texts.get(r.key) || '', why,
      kind: engine().subjectKind(data, r.turn.who === 'call' || r.turn.who === 'user' ? r.turn.who : 'assistant'),
      said: engine().contextSaid(context, data) + (why ? ' · ' + why : '') + part };
  }

  // ---- what is said: the status line while this reply is on screen; a failure with the view closed, the host's status
  // line (Dan, 2026-11-21: no note toast over the page — it sat over the header's pane buttons on the desktop).
  function say(r, text, error = false) {
    if (view?.reply === r) { view.status.textContent = text; view.status.dataset.error = String(!!error); }
    else if (error) engine().notify('Reply · ' + turnName(r) + ': ' + text, { error: true });
  }
  // How a chain that runs on with the view closed ends (blocks landed, RA&B → Send sent or stopped, a failure): on the status line while this
  // reply is on screen; otherwise kept with the reply (r.said: its ↩ chip carries a mark, and the status line says it on
  // reopening) and said once on the host's status line. The ↩ chip (or the turn's ↩) is the way back to the words.
  function away(r, text, error = false) {
    if (discarded.has(r)) return;  // deleted: its late ending has nothing to say
    if (view?.reply === r) return say(r, text, error);
    r.said = { text, error: !!error }; save(r);
    engine().notify('Reply · ' + turnName(r) + ': ' + text, { error: !!error });
  }
  function turnName(r) {
    const t = r.turn, when = clock(t.time);
    const who = t.who === 'user' ? 'your message' : t.who === 'call' ? 'the ' + (toolOf(t) ? toolOf(t) + ' ' : '') + 'tool call' : (t.speaker || 'the assistant') + '’s reply';
    return who + (when ? ' · ' + when : '');
  }
  // A tool call's tool name as stored with its turn ('' for a message, or an older or damaged record).
  const toolOf = t => typeof t.tool === 'string' ? t.tool : '';

  // @beacon[
  //   id=opc-pane@replyRefine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The per-target Reply Refine for instruction, related and words-only pills. Its system adds the narrow explicit emoji-answer rule for either Reply agent by role or name; source wording and Manager questions stay. Words-only pills use message mode with no summary. Exact dictated regions carry Scribe doubt; caret, unchanged-text apply or parked alternate, costs, cancellation and structure keep their existing owners.,
  // ]
  async function refine(r, target, mode, region = null, doubted = null) {
    const id = targetId(r, target), running = jobs.get(id);
    if (running) { running.controller.abort(); return 'cancelled'; }
    const core = globalThis.opcRefineCore, E = engine(), settings = E.refineSettings();
    if (!settings.apiKey) { say(r, 'Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '. Your text is unchanged.', true); return 'refused'; }
    const here = view?.reply === r && shownTarget(r) === target;
    if (here) target.text = view.box.value;
    const { start: from, end: to } = region || (here ? selectionOf() : { start: 0, end: 0 }),
      passage = core.passage(region?.value ?? target.text, from, to, mode === 'break');
    if (!passage.original.trim()) { say(r, 'Nothing to Refine yet.'); return 'refused'; }
    if (!passage.transcription.trim()) { say(r, passage.sinceBreak ? 'Nothing after the last break line (---, ... or …); your text is unchanged.' : 'The selection is empty; your text is unchanged.'); return 'refused'; }
    const controller = new AbortController(), { signal } = controller, { original, usingSelection, start, end, transcription } = passage, release = E.holdAwake();
    jobs.set(id, { controller, mode }); paint(); paintShelf();
    let applied = false;
    try {
      say(r, 'Refining… reading the turn’s conversation');
      const turn = await readTurn(r, settings, signal), block = core.replyContext({ turn: turn.item, after: turn.after, summary: target.kind === 'words' ? '' : target.summary || '', call: turn.kind === 'call', message: target.kind === 'words' });
      say(r, 'Refining… ' + turn.said);
      const doubt = region ? core.doubtedWords(transcription, doubted) : '';
      const parts = E.refineParts();
      const request = core.buildRequest({ transcription, parts: { ...parts, system: parts.system + '\n\n' + REPLY_EMOJI_GRANT }, history: turn.history, historyBoundaries: turn.historyBoundaries,
        draftBefore: usingSelection ? original.slice(0, start) : '', draftAfter: usingSelection ? original.slice(end) : '',
        between: [...block.between, ...(doubt ? [{ text: doubt }] : [])] });
      if (view) view.lastRequest = request;  // for checks: exactly what went
      const thinking = core.THINK_LEVELS?.includes(settings.thinking) ? settings.thinking : 'medium';
      const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey, thinking,
        ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
        system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true, cacheKey: 'reply:' + r.key, signal });
      const paid = E.spent(result);  // billed once it answered, whatever happens to its text
      if (signal.aborted) throw Object.assign(new Error('cancelled'), { userCanceled: true });
      const cleaned = core.unmarkDoubted(String(result.text).replace(/\s+$/, ''), doubt, transcription), next = original.slice(0, start) + cleaned + original.slice(end);
      const live = view?.reply === r && shownTarget(r) === target, tail = end === original.length || passage.sinceBreak;
      if (live) target.text = view.box.value;
      if (target.text !== original) {
        target.alt = { text: next, kind: 'refined', parked: true }; save(r);
        say(r, 'Refine finished after an edit: your edits stay, and Use result brings the refined text.'); return 'discarded';
      }
      target.alt = { text: original, kind: 'original' }; target.text = target.refined = next;
      // As the main box: a result in the middle of the text stays selected, for another pass; one at the end leaves the caret there. A pill
      // that refined in the background shows the same when he comes back to it.
      carets.set(target, tail ? { start: next.length, end: next.length } : { start, end: start + cleaned.length });
      if (live) {
        if (region) { opcDictationFlow.keepCaret(view.box, original, next, start, end); leave(target); }
        else { view.box.value = next; place(target); }
      }
      if (!save(r)) say(r, 'Refined, but this device would not keep it: it is on this page only.', true);
      else say(r, 'Refined ' + (turn.said.startsWith('(') ? turn.said : '(' + turn.said + ')') + paid + '.');
      applied = true;
      return 'applied';
    } catch (e) {
      if (signal.aborted || e.userCanceled) { say(r, 'Refine cancelled; your text is unchanged.'); return 'cancelled'; }
      say(r, 'Refine failed: ' + (e.message || 'unknown error') + ' · your text is unchanged.', true);
      return 'failed';
    } finally {
      jobs.delete(id); release(); paint(); paintShelf();
      // 🧱 A region Refine (a selection, or After ---) that applied: a structure pass follows once that box is quiet
      // (replyStructure); a whole-box Refine has already seen everything, so it triggers none.
      if (applied && (usingSelection || passage.sinceBreak) && !discarded.has(r)) { structured.add(id); lane()?.landed(id); }
    }
  }
  function undo(r) {
    const target = shownTarget(r), alt = target.alt;
    if (!alt || jobs.has(targetId(r, target))) return;
    target.text = view.box.value; target.alt = { text: target.text, kind: alt.kind === 'original' ? 'refined' : 'original' }; target.text = alt.text;
    view.box.value = target.text; carets.delete(target); view.selection = null; save(r); paint();
    say(r, target.alt.kind === 'refined' ? 'The text from before Refine is back; Redo brings the refined text.' : 'The refined text is back.');
  }

  // ---- 🧱 The background structure pass on the reply's own boxes (structure-pass.js; app.js startStructure on the main box).
  let structure = null, sendGate = null, dictation = null;
  const structured = new Set();  // the targets a region Refine has landed in on this page: only they get a pass
  // A target by its lane id: the view's reply first (the live one), then the stored ones; the holding box never.
  function targetOf(id) {
    for (const r of [view?.reply, ...replies.values()]) {
      if (!r || discarded.has(r)) continue;
      if (id === 'i:' + r.key) return { r, target: r.instruction };
      const pill = r.pills.find(p => p.id === id);
      if (pill) return { r, target: pill };
    }
    return null;
  }
  const onScreen = (r, target) => view?.reply === r && shownTarget(r) === target;
  // @beacon[
  //   id=opc-pane@replyStructure,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The Reply view's 🧱 background structure pass (structure-pass.js opcStructure.lane and gate, one per page over every reply's instruction and pills, keyed by target id; never the holding box; Leg 15): a pass follows a region Refine (a selection or After ---) that applied in that box, about 9 s later while it is on screen and nothing runs on it (busy: its Refine, a Send handing off, the block writer on the instruction); a whole-box Refine triggers none; back on a box it ran for, the lane looks again. Its request is the box's own Refine context (readTurn, then replyContext's THE TURN and CHAT AFTER IT; REPLY MODE, how to clean the text, left out: it conflicts with STRUCTURE MODE), its cost on the grand total. An applied pass keeps the caret (or a pill's remembered one), keeps a refined pill refined, flashes the box and offers ↶ in the bar under it; Send (the go button and its keys) and RA&S's Send wait there for a pass running on a pill they send, with Send now and ✕ Cancel send. startStructure(clock) builds the lane and the gate (configure's structureClock: a test's).,
  // ]
  function startStructure(clock = config.structureClock || {}) {
    const S = globalThis.opcStructure;
    if (!S?.lane || !S.gate || !S.request || !globalThis.opcRefineCore?.buildRequest) return null;
    structure = S.lane({ active: structureActive, busy: structureBusy, write: structureWrite, request: structureRequest, applied: structureApplied,
      text: id => { const t = targetOf(id); return !t ? null : onScreen(t.r, t.target) ? view.box.value : t.target.text; },
      // What a pass says goes on the status line while its reply is on screen.
      say: (text, error) => { const t = targetOf(structure.running()?.id); if (t && view?.reply === t.r) say(t.r, text, error); }, ...clock });
    sendGate = S.gate({ lane: structure, ...clock,
      bar: (text, { now = null } = {}) => structureBar(String(text || '').replace('the draft', 'your words'), { now }),
      say: () => { if (view) say(view.reply, '📤 Send cancelled: nothing was sent; your words stay, and the structure pass still lands.'); },
      show: pending => { if (view) view.structureCancel.hidden = !pending; } });
    return structure;
  }
  const lane = () => structure || startStructure();
  // @beacon[
  //   id=opc-pane@replyDictation,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mount the shared main recorder on Reply's existing instruction and topic-pill owners. The explicit paused continuation waits for its chunks and final structure pass then enters RA&B's Short blocks for an instruction or the existing Reply Send for a pill. Plain Finish and Close never advance a stage. Exact completed Refine text is retained only when the prefix was already clean; RA&B reuses that fact without skipping later edits or unprocessed text. The holding box has no Refine and retains its existing keyboard input.,
  // ]
  function microphone(host) {
    if (!globalThis.opcDictationFlow) return;
    dictation ||= opcDictationFlow.create({
      id: () => view ? targetId(view.reply, shownTarget(view.reply)) : null,
      text: id => { const t = targetOf(id); return t ? onScreen(t.r, t.target) ? view.box.value : t.target.text : null; },
      box: id => { const t = targetOf(id); return t && onScreen(t.r, t.target) ? view.box : null; },
      write: (id, text) => {
        const t = targetOf(id); if (!t) return;
        t.target.text = text; if (onScreen(t.r, t.target)) view.box.value = text;
        save(t.r); paint();
      },
      busy: id => { const t = targetOf(id); return jobs.has(id) || !!t && (submitting.has(t.r) || writers.has(t.r.key)); },
      refine: async (id, region, doubted) => {
        const t = targetOf(id); if (!t) return 'gone';
        const prior = t.target.refined, prefix = region.value.slice(0, region.start).trimEnd(), clean = !prefix || prefix === prior.trimEnd();
        const outcome = await refine(t.r, t.target, 'whole', region, doubted);
        // A chunk's apply proves its own region, not an unprocessed prefix or words typed before it.
        if (outcome === 'applied' && !clean) { t.target.refined = prior; save(t.r); }
        return outcome;
      },
      structure: lane, awake: () => engine().holdAwake(),
      landed: id => structured.add(id),
      finalPass: async (id, binding) => {
        const result = await lane()?.finalPass(id, binding), t = targetOf(id);
        if (t && onScreen(t.r, t.target) && !t.target.alt?.parked && !['failed', 'gone', 'cancelled'].includes(result?.outcome)) say(t.r,
          t.target === t.r.instruction
            ? t.target.text === t.target.refined
              ? 'Recording finished. Next: ✍️ Short or ✍️ Full writes the blocks you are replying to without another whole-text Refine. Choose the block, then Send.'
              : 'Recording finished. Next: RA&B cleans the remaining typed or edited words, then writes Short or Full blocks. Choose the block, then Send.'
            : 'Recording finished. Send uses this topic and your words through Reply, not plain chat. RA&S still cleans later edits if you choose it.');
        return result;
      },
      captureFinish: id => { const t = targetOf(id); return t ? { target: t.target, bound: t.target === t.r.instruction ? null : captureOrigin(t.r, true) } : null; },
      finish: (id, binding) => {
        const t = targetOf(id);
        if (!t || t.target !== binding?.target) return 'gone';
        return goReply(t.r, id, binding.bound, true);
      },
      finishLabel: 'Continue Reply',
      notice: (text, error) => { if (view) say(view.reply, text, error); else engine().notify(text, { error }); },
    });
    host.prepend(dictation.controls);
  }
  const afterDictation = action => dictation ? dictation.before(action) : action();
  // Reuse the existing stage entries for ordinary go and the explicit recorder continuation; never plain chat Send.
  function goReply(r, id = targetId(r, shownTarget(r)), bound = null, automatic = false) {
    const t = targetOf(id); if (!t || t.r !== r) return 'gone';
    if (t.target === r.instruction) return automatic ? refineAndBlocks(r, 'whole', 'short', false, preparedInstruction(r)) : writeBlocks(r, 'short');
    return sendWithStructure(r, automatic ? r.pills.filter(goes) : null, bound);
  }
  function preparedInstruction(r) {
    settle(r);
    const target = r.instruction;
    return target.text.trim() && target.text === target.refined ? { target, text: target.text } : null;
  }
  // The box on screen, once a region Refine has landed in it; none while the sheet is up or the holding box shows.
  function structureActive() {
    if (!view || view.picker) return undefined;
    const r = view.reply, id = targetId(r, shownTarget(r));
    return structured.has(id) ? id : undefined;
  }
  function structureBusy(id) {
    const t = targetOf(id);
    return !!t && (dictation?.busy(id) || jobs.has(id) || submitting.has(t.r) || (id === 'i:' + t.r.key && writers.has(t.r.key)));
  }
  // The box's own Refine context, then STRUCTURE MODE: THE TURN and the chat after it as replyContext gives them to Refine;
  // REPLY MODE (always its last block: how to clean the text, his instruction to the block writer or his words on a block's
  // summary) is left out, since STRUCTURE MODE replaces the cleanup it asks for. Its cost goes on the grand total (spent).
  async function structureRequest(id, text, signal) {
    const t = targetOf(id); if (!t) throw new Error('the reply is gone');
    const core = globalThis.opcRefineCore, E = engine(), settings = E.refineSettings();
    if (!settings.apiKey) throw new Error('no Refine key on this device');
    const turn = await readTurn(t.r, settings, signal);
    const between = core.replyContext({ turn: turn.item, after: turn.after, call: turn.kind === 'call' }).between.slice(0, -1);
    const request = opcStructure.request({ core, parts: E.refineParts(), history: turn.history, historyBoundaries: turn.historyBoundaries || [], draft: text, between });
    if (view) view.lastStructureRequest = request;  // for checks: exactly what went
    const thinking = core.THINK_LEVELS?.includes(settings.thinking) ? settings.thinking : 'medium';
    const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey, thinking,
      ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
      system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true, cacheKey: 'structure:reply:' + t.r.key, signal });
    E.spent(result);
    return result;
  }
  // Applied edits keep the caret and selection (a pill not on screen, its remembered one); a box scrolled to its end stays
  // there. Words a Refine left stay refined (RA&S and Send read a pill as refined), and Undo still swaps with the text from
  // before that Refine.
  function structureWrite(id, text, map) {
    const t = targetOf(id); if (!t) return;
    const { r, target } = t, here = onScreen(r, target), moved = pos => map ? map(pos) : text.length;
    if (here) target.text = view.box.value;
    if (target.text === target.refined) target.refined = text;
    target.text = text;
    if (here) {
      const box = view.box, { start, end } = selectionOf(), atEnd = box.scrollHeight - box.clientHeight - box.scrollTop < 2, top = box.scrollTop;
      box.value = text;
      try { box.setSelectionRange(moved(start), moved(end)); } catch (_) { /* not focusable */ }
      if (view.selection) view.selection = { start: moved(start), end: moved(end) };
      box.scrollTop = atEnd ? box.scrollHeight : top;
    } else {
      const caret = carets.get(target);
      if (caret) carets.set(target, { ...caret, start: moved(caret.start), end: moved(caret.end) });
    }
    if (!save(r)) say(r, 'Structured, but this device would not keep it: it is on this page only.', true);
    if (view?.reply === r) paint();
  }
  // The bar under the box: a Send's wait (~N s, Send now, ✕ Cancel send) or what a pass changed (↶, for a minute).
  function structureBar(text, { now = null, undo = false } = {}) {
    clearTimeout(structureBar.timer);
    if (!view) return;
    view.structureBar.hidden = !text; view.structureText.textContent = text || '';
    view.structureNow.hidden = !now; view.structureNow.onclick = now;
    view.structureUndo.hidden = !undo;
    if (undo) structureBar.timer = setTimeout(() => { if (!sendGate?.waiting()) structureBar(''); }, 60000);
  }
  function structureApplied(id, info) {
    const t = targetOf(id); if (!t || view?.reply !== t.r) return;
    const { r, target } = t, line = info.summary + (info.skipped.length ? ' (' + info.skipped.length + ' skipped)' : '');
    if (!onScreen(r, target)) {
      const name = target === r.instruction ? 'your instruction' : '“' + (headingOf(target.summary) || target.summary).slice(0, 40) + '”';
      return say(r, '🧱 Structure pass on ' + name + ': ' + line + '.');
    }
    say(r, '🧱 Structure pass: ' + line + '. ↶ under the box puts back the text from before.');
    const box = view.box; box.classList?.remove('opc-structured'); void box.offsetWidth; box.classList?.add('opc-structured');
    setTimeout(() => box.classList?.remove('opc-structured'), 1600);
    if (!sendGate?.waiting()) structureBar('🧱 ' + info.summary, { undo: true });
  }
  // The pill a pass running now is on, when it is one of the pills this Send takes: that pass is what the Send waits for.
  function structureWaitsOn(chosen) {
    const id = structure?.running()?.id;
    return id && chosen.some(p => p.id === id) ? id : null;
  }
  // Send (the go button and its keys) and RA&S's Send: after a pass running on one of the pills they send (a second Send
  // meanwhile is Send now; ✕ Cancel send sends nothing), then the ordinary send.
  function sendWithStructure(r, chosen = null, bound = null) {
    const gate = sendGate || (lane() && sendGate), id = structureWaitsOn(chosen || r.pills.filter(goes));
    if (!gate || (!id && !gate.waiting())) return send(r, chosen, bound);
    return gate.send(id ?? targetId(r, shownTarget(r)), () => send(r, chosen, bound));
  }

  // The note writer's one request composer, with Reply's source-backed system and existing-text wrapper rather than note
  // classification. Short changes only summaries. Kinds identify his own earlier message or a tool call; unrelated words stay separate.
  function blocksRequest(key, turn, asked, mode, kind, wholeConversation = false) {
    const request = engine().writerRequest({ context: { item: key } }, turn, asked,
      { system: REPLY_WRITER_SYSTEM_ADDITION, existing: REPLY_WRITER_EXISTING_PREAMBLE, callReminder: REPLY_WRITER_CALL_REMINDER,
        item: REPLY_WRITER_ITEM_PREAMBLE, task: REPLY_WRITER_TASK,
        rules: REPLY_WRITER_RULES, mode, kind, kinds: REPLY_WRITER_KINDS, wholeConversation });
    if (wholeConversation) request.system += '\n\nThis reply goes to a different Manager session that has not seen the source conversation. ' +
      'Give each related summary block a full, self-contained summary of its topic from the entire source conversation, before and after the replied-to turn, not just the nearby turns. ' +
      'Use relevant facts in the <after> section too; it contains the later conversation in this mode. Attribute the old Manager’s words to the source, not to the recipient. ' +
      'Keep only summaries concise in Short mode. Words-only blocks have no summary. Use the conversation around a tool call as context for its one summary block. ' +
      'Keep Dan’s exact source passages, their order and the removed-directions list unchanged; never summarize, expand or rewrite his message.';
    return request;
  }
  // A known reasoning envelope in the writer's visible text, not a literal inline code reference to the tag.
  function writerReasoning(text) {
    const raw = text.replace(/`+[^`\r\n]*`+/g, '');
    return /(?:^|[\r\n])[ \t]*(?:>[ \t]*)*<\/?thinking_mode(?=[ \t\r\n/>]|$)/i.test(raw) ||
      /<thinking_mode(?:[ \t]+[^<>\r\n]*)?>[\s\S]*?<\/thinking_mode[ \t]*>/i.test(raw);
  }
  const reasoningBlock = b => writerReasoning(b.summary) || writerReasoning(b.draft);
  const reasoningFailure = 'Claude returned reasoning instead of usable blocks. Try Short or Full again';
  // @beacon[
  //   id=opc-pane@replyWriteBlocks,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one Short or Full writer for direct buttons and RA&B. Account for the captured instruction through writerBlocks before it can leave its owner: exact source drafts plus explicit removed directions and words-only blocks for everything unassigned. A reasoning envelope is never prose; source still survives it. Failure keeps instruction and holding words. Handoffs retain whole-conversation summaries and calls combine only related blocks.,
  // ]
  async function writeBlocks(r, mode = 'short', through = false, wholeConversation = replyDestination(r).toCurrent) {
    const already = writers.get(r.key);
    if (already) { already.controller.abort(); return 'cancelled'; }
    const fromInstruction = view?.reply === r && r.instruction === shownTarget(r);
    if (fromInstruction) r.instruction.text = view.box.value;
    if (jobs.has('i:' + r.key)) return 'refused';
    mode = mode === 'full' ? 'full' : 'short';
    const E = engine(), settings = E.writerSettings(), label = E.writerLabel(settings), controller = new AbortController(), { signal } = controller, started = Date.now(), release = E.holdAwake();
    const mine = { controller, mode, through: !!through };
    writers.set(r.key, mine);
    if (fromInstruction) hold(r, true); else { save(r); paint(); }
    const startedHold = fromInstruction ? r.holding : null;
    let written = false;
    // A tool call is one block; only a handoff adds its conversation to the input and output.
    const what = () => mode + (r.turn.who === 'call' ? ' block' : ' blocks'), then = through ? ' Then it sends them, if every block has a draft of your words.' : '';
    try {
      say(r, 'Claude is writing ' + (r.turn.who === 'call' ? 'a ' + what() + ' (' + label + ')… reading the call' : what() + ' (' + label + ')… reading the turn’s conversation'));
      const turn = await readTurn(r, E.refineSettings(), signal, wholeConversation);
      if (!turn.item.trim()) { away(r, 'Claude can’t write the blocks: the turn could not be read' + (turn.why ? ' (' + turn.why + ')' : '') + '. Nothing was sent; your words are kept.', true); return 'refused'; }
      const asked = r.instruction.text, call = turn.kind === 'call', request = blocksRequest(r.key, turn, asked, mode, turn.kind, wholeConversation);
      lastWrite = request;  // for checks: exactly what went
      say(r, 'Claude is writing ' + (call ? 'a ' + what() : what()) + ' (' + label + ') ' + (call && !wholeConversation ? E.callSaid(turn) : turn.said) + ', ' +
        E.sizeSaid(E.utf8Size(request.system) + E.utf8Size(request.user)) + ' in all… it usually takes under a minute.' + then);
      const body = JSON.stringify({ schemaVersion: 1, system: request.system, user: request.user, model: settings.model, effort: settings.thinking });
      if (E.utf8Size(body) > WRITER_LIMIT) throw new Error('the turn and its conversation come to ' + E.sizeSaid(E.utf8Size(body)) + ', over the 8 MiB one call can take' +
        (wholeConversation ? '' : '; choose Budgeted history in the Refine settings'));
      const response = await fetch('/api/note-writer', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal, headers: { 'Content-Type': 'application/json' }, body });
      let reply = null;
      try { reply = await response.json(); } catch (_) { reply = null; }
      if (!response.ok || reply?.schemaVersion !== 1 || typeof reply.text !== 'string') throw new Error(reply?.error || (response.status === 404 ? 'this pane server is older (restart it with start.sh restart)' : 'HTTP ' + response.status));
      const blocks = writerBlocks(reply.text, asked, call);
      if (!blocks.length) throw new Error(writerReasoning(reply.text) ? reasoningFailure : 'Claude answered with no text');
      const seconds = Math.max(1, Math.round((Date.now() - started) / 1000));
      if (writers.get(r.key) === mine) writers.delete(r.key);
      written = true; land(r, blocks, asked, mode, through, seconds);
      return 'written';
    } catch (e) {
      if (signal.aborted || e.name === 'AbortError' || e.userCanceled) { say(r, 'Stopped; your words are kept.'); return 'cancelled'; }
      away(r, 'Claude couldn’t write the blocks: ' + (e.message || 'unknown error') + ' · your words are kept.', true);
      return 'failed';
    } finally {
      if (writers.get(r.key) === mine) writers.delete(r.key);
      // RA&B owns its own unsuccessful ending; a direct ✍️ owns only the exact hold it started, never a reopened view's next writer.
      if (startedHold && r.holding === startedHold && !written && unhold(r)) sayMore(r, 'What you said meanwhile is back in the instruction box.');
      release(); paint(); emit();
    }
  }
  // @beacon[
  //   id=opc-pane@replyLand,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Source-accounted blocks land even after Reply closes, retaining the words-only kind on the stored sheet and pills. One becomes a pill; several wait for selection. RA&B → Send accepts complete source drafts through ordinary Send using the captured Reply choice. Empty requested topics or held words stop at the pills; a failed handoff keeps the accounted words ready.,
  // ]
  function land(r, blocks, asked, mode, through, seconds) {
    settle(r);
    const name = b => '“' + (headingOf(b.summary) || b.summary.replace(/\s+/g, ' ').trim().slice(0, 40)) + '”';
    if (through) {
      const gaps = blocks.filter(b => !b.draft.trim()), spoke = !!r.holding?.text.trim(), go = !gaps.length && !spoke;
      // Stopping at a gap, the box opens on the first block still waiting for his words (his own words, when he spoke, have their block or their tap).
      const added = addPills(r, blocks, asked, go, go || spoke ? 0 : blocks.indexOf(gaps[0])), bound = origins.get(r.key) || null;
      origins.delete(r.key);
      if (go) return void send(r, added.pills, bound);
      return void away(r, 'RA&B → Send did not send: ' + (spoke ? 'you spoke while it ran, so your words wait for their block: ' + (added.said || 'say more, Refine, then Send.')
        : (gaps.length === 1 ? name(gaps[0]) + ' has' : gaps.length + ' blocks have (' + gaps.map(name).join(', ') + ')') + ' no draft of your words, so ' + (gaps.length === 1 ? 'its box waits' : 'their boxes wait') +
          ' for them' + (gaps.length < blocks.length ? '; the other drafts are in their pills' : '') + '. Say it (or Drop the pill), then Send.'));
    }
    if (blocks.length === 1) { const added = addPills(r, blocks, asked); return void away(r, added.kept || 'One ' + mode + ' block, in ' + seconds + ' s: ' + (added.said || draftSaid(r, blocks) || 'say what you want about it, then Send.')); }
    r.sheet = { blocks, asked }; put(r);
    if (view?.reply === r) showPicker(r);
    away(r, 'Claude wrote ' + blocks.length + ' ' + mode + ' blocks in ' + seconds + ' s: check the ones you are replying to, then OK.' + (r.holding ? ' What you say stays in the box below.' : ''));
  }
  // The sheet's controls leave the box its focus on the phone, and closing the sheet hands it back inside the tap, so the keyboard stays up.
  // With his words in the holding box the sheet stands above that box, in flow, so it stays in sight and keeps taking what he says, and on
  // the desktop too a press on the sheet leaves the box its focus, so no word of his lands on a checkbox. The blocks are the stored r.sheet,
  // so a view opened later draws the same sheet (show).
  function showPicker(r) {
    const { blocks, asked } = r.sheet, held = !!r.holding, sheet = el('div', 'opc-note-picker'), list = el('div', 'opc-note-picker-list'), actions = el('div', 'opc-note-picker-actions');
    sheet.setAttribute('role', 'dialog'); sheet.setAttribute('aria-label', 'Claude’s blocks');
    const ticks = blocks.map(({ summary, draft, kind }) => {
      const row = el('label', 'opc-note-block'), tick = el('input'), column = el('div', 'opc-reply-block'), body = el('div', 'opc-note-block-text opc-note-md');
      tick.type = 'checkbox'; tick.checked = kind === 'words'; engine().drawBlock(body, summary); column.append(body); if (draft) column.append(el('p', 'opc-reply-block-draft', '✎ ' + draft));
      row.append(tick, column); list.append(row);
      return tick;
    });
    const cancel = el('button', 'opc-note-button opc-note-picker-cancel', 'Cancel'), ok = el('button', 'opc-note-button opc-note-picker-ok', 'OK');
    cancel.type = ok.type = 'button'; cancel.title = held ? TIPS.picker.cancelHeld : TIPS.picker.cancel; ok.title = held ? TIPS.picker.okHeld : TIPS.picker.ok;
    const count = () => { const n = ticks.filter(t => t.checked).length; ok.textContent = 'OK · ' + n + ' of ' + blocks.length; ok.disabled = !n; };
    for (const tick of ticks) tick.addEventListener('change', count);
    sheet.addEventListener('pointerdown', event => { if (config.sheet || held) keep(event); });
    cancel.addEventListener('click', () => cancelPicker(r));
    ok.addEventListener('click', () => {
      const chosen = blocks.filter((_, i) => ticks[i].checked); if (!chosen.length) return;
      r.sheet = null; closePicker(); const added = addPills(r, chosen, asked);
      say(r, added.kept || 'One pill per block: ' + (added.said || draftSaid(r, chosen) || 'tap a pill, say what you want about it, then Send.'));
    });
    if (config.sheet) actions.append(helpButton());
    actions.append(cancel, ok); sheet.append(el('p', 'opc-note-picker-head', held ? TIPS.picker.headHeld : 'What are you replying to? Check one or more.'), list, actions); count();
    view.picker = sheet;
    if (held) { sheet.dataset.holding = 'true'; view.hold.before(sheet); } else view.work.append(sheet);
    paint();
  }
  function closePicker() { if (view?.picker) { focusBox(); view.picker.remove(); view.picker = null; paint(); } }
  // The sheet's Cancel, and Escape on it: no block is kept, the instruction stays, and words waiting in the holding box go back into it.
  function cancelPicker(r) {
    const direct = r.holding?.writeOnly; r.sheet = null; closePicker();
    const moved = unhold(r); if (!moved) put(r);
    say(r, 'The blocks were closed; your words are kept' + (moved ? (direct ? ': what you said meanwhile is back in the instruction box.' : ': what you said meanwhile is in the box, after a --- line.') : '.'));
  }
  // Chosen blocks become pills, each in the first colour no pill of this reply holds. The instruction that went has done its work, so it
  // empties and the first new pill takes the box; words said meanwhile (asked: what went) stay where they are, and it answers what to say.
  // A draft is the pill's text, already clean (refined: RA&S has nothing to do until he edits it), unread until the box shows it. A
  // words-only block already contains his exact source, not a newly written reply: its checked sheet choice counts without another tap. It
  // opens at its head with the caret at its end, ready to add to. Words in the holding box go into the one new pill at once (pour), the
  // box staying on them; with several new pills and words to place, those pills pulse (holding.pick) until he taps the one they go to.
  // accept (RA&B → Send, about to send them): the drafts are his as written, so none waits unread. at: the new block that takes the box
  // (RA&B → Send stopping at a block with no draft), so no other draft is shown, and counted as read, on the way.
  // Answers { kept: the whole status when words said meanwhile stayed on the instruction, said: how it ends otherwise, pills: the new ones }.
  function addPills(r, blocks, asked, accept = false, at = 0) {
    settle(r);
    const added = [];
    for (const { summary, draft, kind } of blocks) {
      const used = new Set(r.pills.map(p => p.color)), color = palette().findIndex((_, i) => !used.has(i));
      const pill = { id: 'p' + Math.random().toString(36).slice(2, 10), summary, ...(kind === 'words' ? { kind } : {}), color: color < 0 ? 0 : color, ...blank(), ...(draft ? { text: draft, refined: draft, ...(accept || kind === 'words' ? {} : { unread: true }) } : {}) };
      if (draft) carets.set(pill, { start: draft.length, end: draft.length, top: 0 });
      r.pills.push(pill); added.push(pill);
    }
    const first = added[at] || added[0], held = r.holding, there = shownTarget(r) === r.instruction, kept = r.instruction.text !== asked;
    if (!kept) { r.instruction = blank(); if (there) r.active = first.id; }
    let said = '';
    if (held && added.length > 1 && held.text.trim()) { held.pick = added.map(p => p.id); said = 'tap the pill your words go to; they wait in the box.'; }
    else if (held) {
      const drafted = !!first.text.trim();
      r.active = first.id;
      if (pour(r, first)) said = 'what you said is in its box' + (drafted ? ', after the draft of your words (a --- line between)' : '') + '; say more, Refine, then Send.';
    }
    put(r);
    return { kept: kept && !held ? 'The pills are above; what you said while Claude wrote stays here.' : '', said, pills: added };
  }
  // What the new pills' drafts ask of him: to read the one in the box, and to open those still waiting; '' when these blocks brought none.
  const draftSaid = (r, blocks) => !blocks.some(b => b.draft) ? '' : r.pills.some(p => p.unread) ? '✎ on a pill is a draft of your words; tap it to read it, and it goes with Send.' : 'your words are drafted in the box; read them, edit them, then Send.';

  // ---- Send: the section each pill becomes, and one ordinary draft for them all.
  const quoted = text => String(text).trim().split('\n').map(line => line.trim() ? '> ' + line : '>').join('\n');
  // @beacon[
  //   id=opc-pane@replyDestination,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one Reply destination choice: judge the replied-in registered Manager against the banner's Programs-top Manager. Only an older source gets a switch; on keeps the source, off uses the top row, not the composer. History and other Replies keep their ordinary route. An explicit current choice never falls back to an older composer target if the list disappears.,
  // ]
  function replyDestination(r) {
    const host = config.host;
    const pair = r.turn.archived ? null : host?.managerPair?.(r.turn.session);
    const verdict = pair && globalThis.opcOlderManager?.judge(globalThis.opcManagerOrder, pair.here.names, pair.current.names);
    const toCurrent = !r.turn.archived && r.destination?.toCurrent === true;
    if (!verdict) return { toCurrent, target: toCurrent ? null : host?.target?.() || null };
    const picked = toCurrent ? pair.current : pair.here;
    return { verdict, toCurrent, row: picked.row, target: { session: picked.session, name: 'Manager-Session-' + (toCurrent ? verdict.current : verdict.here) } };
  }
  // Freeze the displayed destination at the tap. The host issues the same authority read it uses for ordinary Send.
  function captureOrigin(r, automatic = false) {
    const host = config.host, choice = replyDestination(r);
    if (!choice.row) return { ...choice, origin: automatic ? host?.origin?.() || null : null };
    const revision = r.destination?.revision, archived = r.turn.archived;
    const replyCurrent = () => r.destination?.revision === revision && r.turn.archived === archived;
    const ready = host.managerOrigin(choice.row).then(origin => ({ origin }), error => ({ error }));
    return { ...choice, replyCurrent, ready };
  }
  // @beacon[
  //   id=opc-pane@replySection,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One pill as the Manager reads it: words-only kind sends just Dan's text with no summary or earlier-turn wrapper. A related block names the earlier turn and item key then quotes its topic summary above his words; calls name the tool and his own turn is a follow-up. The captured destination decides this versus another conversation.,
  // ]
  function section(r, pill, target) {
    if (pill.kind === 'words') return pill.text.trim();
    const t = r.turn, own = !!target?.session && t.session === target.session, when = clock(t.time), call = t.who === 'call', mine = t.who === 'user';
    const tool = toolOf(t) ? '`' + toolOf(t) + '` ' : '', from = t.speaker || 'the assistant';
    const who = mine ? 'my message' : call ? (own ? 'your ' + tool + 'tool call' : 'the ' + tool + 'tool call from ' + from) : own ? 'your reply' : 'the reply from ' + from;
    const where = own ? 'in this conversation' : 'in another conversation' + (t.title ? ', “' + t.title + '”' : '') + ' (session `' + t.session.replace(/^(claude|opencode):/, '') + '`)';
    const lines = ['**↩ REPLY TO AN EARLIER ' + (call ? 'TOOL CALL' : 'MESSAGE') + '.** This ' + (mine ? 'follows up on ' : 'answers ') + who + (when ? ' of ' + when : '') + ' ' + where + ', not your latest message.'];
    if (t.excerpt) lines.push((call ? 'Its input began: “' : 'It began: “') + t.excerpt + '”');
    lines.push('Turn id: `' + r.key + '`', '', '**Summary of what I am ' + (mine ? 'following up on' : 'replying to') + ':**', '', quoted(pill.summary), '', '**User says:**', '', pill.text.trim());
    return lines.join('\n');
  }
  // @beacon[
  //   id=opc-pane@replySend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Assemble chosen sections through ordinary Send with captured Reply authority. The phone hands them to its core and the deferred desktop keeps its draft owner. Words-only source text may literally discuss reasoning tags; the writer reasoning guard still applies to generated related blocks. Only an actual stop is reported with the owning pill and next step. An acknowledged outcome is not a failure and no branch restages or retries. Unchosen pills stay here.,
  // ]
  async function send(r, only = null, bound = null) {
    if (submitting.has(r)) return 'pending';
    settle(r);
    if (vanished(r)) { away(r, 'Another tab sent, emptied or cleaned up this reply, so this Send stopped. Your words are kept: Send again if you mean it.'); return 'refused'; }
    const chosen = only || r.pills.filter(goes), host = config.host;
    if (!chosen.length) { away(r, 'Nothing to send yet: tap a pill and say what you want about it.'); return 'refused'; }
    if (chosen.some(p => jobs.has(p.id))) { away(r, 'A pill is still refining: Send once it is done (or Cancel it). Nothing was sent.'); return 'refused'; }
    if (chosen.some(p => p.kind !== 'words' && (writerReasoning(p.summary) || p.text === p.refined && writerReasoning(p.text)))) {
      away(r, 'Not sent: a pill contains the writer’s reasoning. Copy any of your words you want to keep, then Drop that pill and try Short or Full again.', true);
      return 'refused';
    }
    const { target, ready, toCurrent, replyCurrent, origin } = bound || captureOrigin(r);
    if (!target) { away(r, (toCurrent ? 'The current Manager is not listed' : 'Choose a Manager first') + '; nothing was sent and your words are kept.', true); return 'refused'; }
    const assemble = () => chosen.map(p => section(r, p, target)).join(BREAK), text = assemble();
    let staged;
    try {
      let destination = origin;
      if (ready) {
        submitting.add(r);
        const result = await ready;
        settle(r);
        if (vanished(r) || !replyCurrent() || chosen.some(p => !r.pills.includes(p) || !goes(p) || jobs.has(p.id)) || assemble() !== text)
          throw new Error('the reply or its destination changed');
        if (result.error) throw result.error;
        destination = result.origin;
        if (!destination) throw new Error('the Manager’s target could not be read');
      }
      const kept = chosen.flatMap(pill => pill.alt && typeof pill.alt.text === 'string' && pill.alt.text ? [pill.alt.text] : []);
      staged = host.send(text, { automatic: !!only, ...(destination ? { origin: destination } : {}), originals: kept, ...(replyCurrent ? { replyCurrent } : {}) });
      if (!staged) throw new Error('the assembled reply was not staged');
    }
    catch (e) { away(r, 'Not sent: ' + (e.message || 'unknown error') + ' · your words are kept here.', true); return 'failed'; }
    finally { submitting.delete(r); }
    if (staged.outcome) {
      const report = result => { if (result?.reason) reportSendStop(r, staged, result); };
      void staged.outcome.then(report, e => report({ reason: e?.message || 'the Send did not report an outcome', uncertain: true }));
    }
    const here = view?.reply === r;
    if (r.said?.sendStop) r.said = null;
    r.pills = r.pills.filter(p => !chosen.includes(p));
    if (r.active && !r.pills.some(p => p.id === r.active)) r.active = r.pills[0]?.id || null;
    if (!hasWork(r)) { if (here) view.box.value = ''; save(r); if (here) close(); return 'sent'; }
    put(r); say(r, (staged.outcome || ready ? 'Staged ' + chosen.length + ' for ' : 'Sent ' + chosen.length + ' to ') + (target.name || 'the Manager') +
      (r.pills.length ? '. The other pills wait here; ✕ keeps them.' : '. Your instruction stays here.'));
    return 'sent';
  }

  // The staged draft, not this message, owns the words and receipt. Persist the status even if no other pills remain.
  function reportSendStop(r, { store, composer, id }, { reason, uncertain }) {
    const draft = composer ? composer.state().pills[id] : store.get(id);
    const chip = composer ? draft && draft.color + ' pill' : draft && draft.mark !== 'sent' ? store.nameOf(id) : null;
    if (!composer && chip && !uncertain && draft.mark !== 'failed') store.mark(id, 'failed', reason);
    const text = (uncertain ? 'Send did not confirm delivery: ' : 'Not sent: ') + reason + (chip ? ' · Your words are on the ' + chip + ' draft chip above Refine.' : '') +
      (composer ? ' Close Reply and open that pill. Send again keeps its retained id and destination.'
        : uncertain ? ' Check the Send receipt or conversation before trying again.'
        : chip ? ' Close Reply, select that chip, check the Manager and Send when ready.' : ' Check the draft row and Status messages.');
    const current = (view?.reply.key === r.key ? view.reply : replies.get(r.key)) || r;
    settle(current);
    current.said = { text, error: true, sendStop: true };
    save(current);
    // A closed Reply's own chip says this. Don't replace the host's receipt-qualified status line.
    if (view?.reply === current) say(current, text, true);
  }
  // @beacon[
  //   id=opc-pane@replyRefineAndSend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=RA&S applies the chosen passage rule to every ticked unrefined pill in parallel, with a selection only for the pill on screen. It sends those exact pills to the Reply destination captured at the tap, after a 🧱 structure pass running on one of them (replyStructure's gate: Send now, ✕ Cancel send). A stopped or edited pill sends nothing, and words typed into another pill stay for later.,
  // ]
  async function refineAndSend(r, mode = 'break') {
    if (view.chain) { for (const job of view.chain) jobs.get(job)?.controller.abort(); return 'cancelled'; }
    settle(r);
    const chosen = r.pills.filter(goes);
    if (!chosen.length) { say(r, 'Nothing to send yet: tap a pill and say what you want about it.'); return 'refused'; }
    // Bound now, to this Reply's choice at the tap, whatever Dan selects in the composer later.
    const todo = chosen.filter(p => p.text !== p.refined), open = view, release = engine().holdAwake(), bound = captureOrigin(r, true);
    open.chain = todo.map(p => p.id);
    try {
      const outcomes = await Promise.all(todo.map(p => refine(r, p, mode)));
      if (outcomes.some(o => o !== 'applied')) { say(r, 'RA&S stopped: nothing was sent; your words are kept.', outcomes.includes('failed')); return 'stopped'; }
      settle(r);
      if (vanished(r)) { say(r, 'RA&S stopped: another tab sent, emptied or cleaned up this reply, so nothing was sent; your words are kept.'); return 'stopped'; }
      if (!chosen.every(p => r.pills.includes(p) && goes(p) && p.text === p.refined)) { say(r, 'RA&S stopped: a pill it was sending changed meanwhile, so nothing was sent; your words are kept.'); return 'stopped'; }
      return sendWithStructure(r, chosen, bound);  // after a structure pass running on one of them (the gate; ✕ Cancel send there)
    } finally { open.chain = null; release(); paint(); }
  }
  // @beacon[
  //   id=opc-pane@replyHold,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The shared holding box: RA&B from the moment its Refine starts; ✍️ Short or Full from the instruction when writeBlocks starts. The one textarea shows a target of its own (r.holding: first in shownTarget while it exists, stored with the reply), so what Dan says while the calls run never touches his instruction, which waits above as a disabled one-line stub carrying the chain's only control, Cancel or Stop Claude (paintHold). No action row, and the Send shortcuts and Alt+R do nothing. One block takes the words at once (addPills); with several the sheet stands above the still-visible box, one checked block takes them at OK, else the new pills pulse (holding.pick) and the pill he taps takes them (pick). pour joins them after what the target holds with a --- line, Undo's other side too, keeping the caret's place, so dictation landing mid-move continues there. A stop, failure, sheet Cancel or reload pours them back into the instruction (unhold; show does it for a box no chain here runs); closing the view stops nothing, so the box waits with the chain and its words for the blocks. writeOnly marks only direct-writer help and recovery wording; send marks RA&B → Send (its stub and help say it will send).,
  // ]
  function hold(r, writeOnly = false, send = false) {
    if (r.holding) return;
    settle(r); if (view?.reply === r) leave(shownTarget(r));
    r.holding = { ...blank(), ...(writeOnly ? { writeOnly: true } : {}), ...(send ? { send: true } : {}) }; r.active = null; put(r);
  }
  // The holding box's words into a target: after what it holds, a --- line between, so a draft or an instruction above stays whole and
  // After --- cleans just these words; Undo's other side gets them too, so neither side hides them. The caret keeps its place in them, so
  // words typed a moment later land where they would have. The holding box is gone either way; true when there were words to move.
  function pour(r, into) {
    const h = r.holding; if (!h) return false;
    const here = view?.reply === r && view.shown === h;
    if (here) h.text = view.box.value;
    const { start, end } = here ? selectionOf() : { start: h.text.length, end: h.text.length };
    r.holding = null;
    if (!h.text.trim()) return false;
    const above = text => { const kept = String(text).replace(/\s+$/, ''); return kept ? kept + BREAK : ''; }, before = above(into.text);
    into.text = before + h.text;
    if (into.alt) into.alt = { ...into.alt, text: above(into.alt.text) + h.text };
    carets.set(into, { start: before.length + start, end: before.length + end });
    return true;
  }
  // No block will take them (the chain stopped, failed or closed; the sheet cancelled; a reload): back into the instruction, said by the caller.
  function unhold(r) {
    if (!r.holding) return false;
    const moved = pour(r, r.instruction);
    if (view?.reply === r) put(r); else save(r);
    return moved;
  }
  // A sentence after what the status line already says (why the chain stopped), its error colour kept.
  function sayMore(r, text) {
    if (view?.reply === r) view.status.textContent = (view.status.textContent.trim() + ' ' + text).trim();
    else if (r.said) { r.said.text = (r.said.text.trim() + ' ' + text).trim(); save(r); }
  }
  // @beacon[
  //   id=opc-pane@replyRefineAndBlocks,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=RA&B captures the Reply choice at activation then uses the same Short or Full writer. Its optional prepared instruction snapshot reuses completed cleanup only while the exact target text still equals its refined text; omitted calls retain the ordinary whole or break Refine. Both paths keep the existing hold and origins order. With → Send land can send complete drafted blocks to the captured destination; a stopped writer or Refine keeps the held words.,
  // ]
  async function refineAndBlocks(r, passage = 'break', mode = 'short', through = false, prepared = null) {
    if (jobs.has('i:' + r.key)) { jobs.get('i:' + r.key).controller.abort(); return 'cancelled'; }
    const choice = through ? captureOrigin(r, true) : replyDestination(r);
    if (through) origins.set(r.key, choice); else origins.delete(r.key);
    const ready = prepared?.target === r.instruction && prepared.text === r.instruction.text && prepared.text.trim() && r.instruction.text === r.instruction.refined;
    const refining = ready ? Promise.resolve('applied') : refine(r, r.instruction, passage);
    if (ready || jobs.has('i:' + r.key)) hold(r, false, through);  // completed cleanup keeps the same holding and chain ownership
    let outcome = 'stopped';
    try {
      if (await refining === 'applied') outcome = await writeBlocks(r, mode, through, choice.toCurrent);
      return outcome;
    } finally {
      // Several blocks wait on the sheet, still with the holding box; nothing else that ends here can take his words.
      if (outcome !== 'written') origins.delete(r.key);
      if (outcome !== 'written' && unhold(r)) sayMore(r, 'What you said meanwhile is in the box, after a --- line.');
    }
  }

  // ---- the window: one layer, one textarea, painted from the reply.
  function selectionOf() { const box = view.box; return document.activeElement === box || !view.selection ? { start: box.selectionStart, end: box.selectionEnd } : view.selection; }
  function focusBox() { try { view.box.focus({ preventScroll: true }); } catch (_) { /* not focusable */ } }
  // Each target keeps its selection while the box shows another: back on it, that selection and scroll, else the caret at the end.
  function leave(target) { carets.set(target, { ...selectionOf(), top: view.box.scrollTop }); }
  function place(target) {
    const box = view.box, caret = carets.get(target), end = target.text.length;
    view.selection = null;
    try { box.setSelectionRange(caret?.start ?? end, caret?.end ?? end); } catch (_) { /* not focusable */ }
    if (Number.isFinite(caret?.top)) box.scrollTop = caret.top; else if ((caret?.end ?? end) === end) box.scrollTop = box.scrollHeight;
  }
  function put(r) { const kept = save(r); paint(); if (!kept) say(r, 'This device would not keep the reply: it is on this page only.', true); }
  function pick(r, id) {
    const before = shownTarget(r); before.text = view.box.value; leave(before);
    // Words waiting in the holding box go into the pill he taps, the box staying on them, so what Wispr Flow types next lands there too.
    const pill = r.holding && r.pills.find(p => p.id === id), drafted = !!pill?.text.trim(), moved = !!pill && pour(r, pill);
    if (r.holding) return;
    r.active = id; const kept = save(r); paint();
    focusBox();
    if (!pill) return;
    say(r, !kept ? 'This device would not keep the reply: it is on this page only.' : moved ? 'Your words are in this block’s box' + (drafted ? ', after what was there (a --- line between)' : '') + ': say more, Refine, then Send.'
      : 'Say what you want about this block, then Send.', !kept);
  }
  // ---- what each control does at this moment, for someone who has never seen this view: paint sets it with the label, so a tip fits what its
  // button does now, and the phone's ? lists the same words.
  const TIPS = {
    instruction: {
      title: 'Asking for summary blocks',
      lead: 'Say what you are replying to in this turn, or leave the box empty. Claude then writes summary blocks for you to choose from, short (✍️ Short) or full (✍️ Full); a tool call gets at most one related summary. If you also say what you want to ask, Claude drafts your words for the block they belong to. New, unrelated topics are welcome: they get checked words-only blocks, with no summary above your words when sent. Your words stay verbatim; only directions to the refinement agent or writer are lifted out. With ElevenLabs, pause and tap 📤 to continue to Short blocks; ✍️ Full chooses Full blocks. The chunks and final structure finish first. Hold 📤 for Finish only, without advancing.',
      refine: 'Clean up the instruction you will give Claude, the agent that writes the summary blocks: a hint about which topics to summarize, any other direction, and what you want to ask if you say it here. This only tidies your words; nothing goes to that agent until ✍️ Short or ✍️ Full. It cleans up the selection, or the whole text, with your Refine settings; the turn and its conversation go as context.',
      after: 'Clean up only the part of your instruction after the last break line (---, ... or …) or the selection; the text above it stays as it is. Nothing goes to the agent that writes the blocks until ✍️ Short or ✍️ Full.',
      chain: 'Refine and Blocks in one tap: choose Refine → Short blocks, Refine → Full blocks, After --- → Short blocks or After --- → Full blocks. Refine cleans the selection, else the whole instruction. After --- cleans the selection, else only after the last break line (---, ... or …) outside code fences, else the whole instruction. An exact completed Refine of the whole instruction is reused; later edits or unprocessed words still take the chosen cleanup. Then Claude writes blocks exactly as ✍️ Short or ✍️ Full does, from the complete instruction with only that passage replaced. Your words asking for a full summary still win. → Send beside a choice goes on to Send: once the blocks come, if every block has a draft of your words and you said nothing meanwhile, they go to the Manager as one reply, as written, with no further tap; otherwise it stops at the pills and says why. While it runs, the box is free for what you want to say about a block (the instruction waits above it as one line, with Cancel): one block takes those words at once; with several, tap the pill they go to. You can also close this and go on: it carries on, and the reply\'s ↩ chip shows it working, then sent, or waiting for you. With an empty box there is nothing to clean up: use ✍️ Short or ✍️ Full.',
      rabRefine: 'Selection, else the whole instruction',
      rabBreak: 'Selection, else after the last break line (---, ... or …), else the whole instruction',
      send: 'the same, then Send with no further tap, and this view closes at once: it all runs in the background. If every block comes back with a draft of your words, the drafts go to the Manager as written, as one reply. A block with no draft stops it at the pills: nothing is sent, the ↩ chip says so, and the reply opens on what still needs you.',
      go: () => 'Ask Claude to write one or more SHORT summary blocks of this turn (exactly one for a tool call you are answering, none if all your words are unrelated), for you to choose from and reply to: each one the topic and the one fact that places it, about a quarter of what it summarizes (✍️ Full keeps the detail). Leave the box empty for one block per topic, or give a hint about which topics you want, or other instructions. Where you also say what you want to ask, Claude drafts your words for that block, for you to read and edit; where that isn’t clear, its box stays empty. New topics get words-only blocks, with no summary. Claude reads the turn and writes the blocks, on your subscription. From the tap, the holding box is free for what you want to say about a block; the instruction waits above with Stop Claude. One block takes your words at once; with several, choose where they go.',
      full: 'The same as ✍️ Short, with FULL summary blocks: each one keeps the detail, names, numbers and next steps, as long as its topic needs. Leave the box empty for one block per topic, or give a hint or other instructions; your words are drafted as ✍️ Short drafts them. On your subscription. The same holding box takes what you say while Claude writes, with Stop Claude on the instruction above it.',
    },
    pill: {
      title: 'Replying to this block',
      lead: 'One pill per block. Tap a pill, say what you want about its block in the box, then Send. ✎ on a pill is a draft of your words, written from your instruction: it goes with Send once you have opened it here. With ElevenLabs, pause and tap 📤 to finish the chunks and structure, then use this same Reply Send. Hold 📤 for Finish only.',
      refine: 'Clean up what you are saying about this block, the words the Manager will read. Nothing is sent yet. It cleans up the selection, or the whole text, with your Refine settings; the turn, its conversation and any related block summary go as context. A words-only block has no summary.',
      after: 'Clean up only the part after the last break line (---, ... or …) or the selection; the text above it stays as it is. Nothing is sent yet.',
      chain: 'Choose Refine, then Send (the selection, else the whole response) or After ---, then Send (the selection, else the text after the last break line: ---, ... or …; else the whole response). That rule cleans up EVERY checked pill not yet refined, in parallel; a selection narrows only the pill in the box. Then it sends exactly those pills. An unchanged draft is already clean. If any Refine fails, or a chosen pill changes meanwhile, nothing is sent.',
      go: manager => 'Once you have said what you want about each block (one pill above per block), send your reply: every pill with a check mark goes to ' + manager + ' as one message, your actual next message. Related blocks quote their summaries above your words; words-only blocks send just your words, as an ordinary chat turn. Sent pills disappear; the others stay for later.',
    },
    picker: {
      title: 'Choosing your blocks',
      lead: 'Check each block you want to reply to. ✎ under a block is a draft of your words, which comes with it.',
      ok: 'Make a pill for each checked block. On each pill you say what you want about that block, then Send. A block with a ✎ draft brings it into its box, for you to read and edit.',
      cancel: 'Close the blocks without keeping any; your instruction stays in the box.',
      // With words in the holding box: the sheet stands above it.
      headHeld: 'Check what you are replying to. Your words wait in the box below.',
      leadHeld: 'Check each block you want to reply to; ✎ under a block is a draft of your words, which comes with it. What you said while Claude wrote waits in the box below, and anything you say now joins it: after OK one checked block takes those words at once; with several, tap the pill they go to.',
      okHeld: 'Make a pill for each checked block. Your words go into the box of the one checked block, or, with several, of the pill you tap next.',
      cancelHeld: 'Close the blocks without keeping any; your instruction stays, and what you said meanwhile goes back into it, after a --- line.',
    },
    holding: {
      title: 'Your reply, while Claude writes the blocks',
      lead: 'RA&B has your instruction: it refines it when needed, then Claude writes the blocks from it. The instruction waits above as one line, and nothing you say now can change it. Meanwhile this box takes what you want to say about a block. When the blocks come, one block takes your words at once, into its own box; with several, check the ones you are replying to, then tap the pill your words go to. If RA&B stops or fails, your words go back into the instruction, after a --- line. Closing this view stops nothing: the blocks wait in this reply, behind its ↩.',
      sendLead: 'RA&B → Send has your instruction: it refines it when needed, Claude writes the blocks from it, and if every block comes back with a draft of your words they go to the Manager as one reply, with no further tap. You can close this view now: it carries on. Anything you say into this box meanwhile stops the Send (they are words still waiting for their block), and so does a block with no draft: then the pills wait for you, behind this reply’s ↩. If RA&B stops or fails, your words go back into the instruction, after a --- line.',
      writerLead: 'Claude is writing the blocks from your instruction, without Refine (an empty instruction means the whole turn). The instruction waits above as one line, and nothing you say now can change it. Meanwhile this box takes what you want to say about a block. When the blocks come, one block takes your words at once; with several, check the ones you are replying to, then tap the pill your words go to. If the writer stops or fails, your words go back into the instruction, after a --- line when it has text.',
      pickLead: 'Your words wait in this box for a block. Tap the pill they go to (the new ones pulse): they move into its box, after any draft of your words already there (a --- line between), and that box is then yours to edit, Refine and Send.',
      placeholder: 'While Claude writes the blocks, say what you want to tell the Manager about one of them. Your words wait here, then go into the block you choose.',
      stub: 'Your instruction, on its way: it is refined, then Claude writes the blocks from it. Nothing you say now can change it.',
      sendStub: 'Your instruction, on its way: it is refined, Claude writes the blocks, and if every block has a draft of your words they are sent. Nothing you say now can change it; words you say here hold the Send back for you.',
      writerStub: 'Your instruction, on its way to Claude without Refine. Blank means the whole turn (one block for a tool call). Nothing you say now can change it.',
      pick: 'Tap the pill your words go to: they move into its box, after any draft already there.',
      cancel: 'Stop RA&B: the Refine stops, nothing is sent, the instruction stays as it was, and what you said here goes back into it, after a --- line.',
      stop: 'Stop Claude writing the blocks: the refined instruction stays, and what you said here goes back into it, after a --- line.',
      writerStop: 'Stop Claude writing the blocks: your instruction stays, and what you said here goes back into it, after a --- line when it has text.',
    },
    cancel: 'Stop this Refine; your text stays as it is, and nothing goes on to the next step.',
    cancelChain: 'Stop RA&S: nothing is sent, and your words stay.',
    stop: 'Stop Claude writing the blocks; your words stay.',
    undo: 'Put back the text from before the last Refine',
    redo: 'Bring the refined text back',
    useResult: 'Refine finished after you edited: swap in its result. Undo then brings your edits back.',
    tick: 'A checked pill goes with Send. It checks itself once it has your words, or once you have opened a draft of them here; uncheck it to hold it back for a later message.',
  };
  const stepOf = r => view.picker ? 'picker' : r.holding ? 'holding' : shownTarget(r) === r.instruction ? 'instruction' : 'pill';
  function helpButton() {
    const b = el('button', 'opc-note-button opc-reply-help', '?');
    b.type = 'button'; b.setAttribute('aria-label', 'What each button does here'); b.addEventListener('pointerdown', keep); b.addEventListener('click', showHelp);
    return b;
  }
  function closeHelp() { if (view?.help) { view.help.remove(); view.help = null; } }
  // @beacon[
  //   id=opc-pane@replyHelp,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone's hover text: the ? lays this step's help over the panel with each visible control's live label and title. TIPS explains the main recorder's Continue Reply versus plain Finish and the reuse of exact completed cleanup by RA&B. The holding box remains a separate step with its existing Cancel or Stop Claude and word-placement help. A tap closes help without taking the box's focus; a moved finger scrolls it. Words reaching the box, a change of step and Escape close it too. Reply view only, phone layout only.,
  // ]
  function showHelp() {
    if (view.help) return closeHelp();
    const r = view.reply, step = stepOf(r), words = TIPS[step], sheet = el('div', 'opc-reply-help-sheet'), list = el('dl', 'opc-reply-help-list');
    const controls = step === 'picker' ? [view.picker.querySelector('.opc-note-picker-ok'), view.picker.querySelector('.opc-note-picker-cancel')]
      : step === 'holding' ? [view.holdStop, view.message.grow, view.remove, view.shut]
      : [view.go, view.full, view.chainButton, ...(dictation?.controls?.querySelectorAll('.opc-dictation-mic, .opc-dictation-chunk') || []),
        view.refine, view.after, view.undo, ...(step === 'pill' ? [view.tickRow, view.drop, view.more] : []), view.message.grow, view.remove, view.shut];
    for (const control of controls) if (!control.hidden) list.append(el('dt', '', control.textContent.trim()), el('dd', '', control.title));
    const lead = step === 'picker' && r.holding ? TIPS.picker.leadHeld : step === 'holding' ? (r.holding.pick ? TIPS.holding.pickLead : r.holding.writeOnly ? TIPS.holding.writerLead : r.holding.send ? TIPS.holding.sendLead : words.lead) : words.lead;
    sheet.dataset.step = step; sheet.setAttribute('role', 'note');
    sheet.append(el('p', 'opc-reply-help-close', 'Tap to close'), el('h3', 'opc-reply-help-title', words.title), el('p', 'opc-reply-help-lead', lead), list);
    sheet.addEventListener('pointerdown', keep); sheet.addEventListener('click', closeHelp);
    view.help = sheet; view.panel.append(sheet);
  }
  function paintPills(r) {
    const row = view.pills, seen = new Set();
    row.hidden = !r.pills.length;
    for (const pill of r.pills) {
      let chip = row.querySelector('[data-id="' + pill.id + '"]');
      if (!chip) {
        chip = el('button', 'dr-chip opc-reply-pill'); chip.type = 'button'; chip.dataset.id = pill.id; chip.append(el('span', 'dr-label'), el('span', 'dr-mark'));
        chip.addEventListener('pointerdown', keep); chip.addEventListener('click', () => pick(r, pill.id));
        row.insertBefore(chip, view.more);
      }
      seen.add(chip);
      const refining = jobs.has(pill.id), mark = refining ? 'refining' : pill.unread ? 'draft' : goes(pill) ? 'goes' : '';
      chip.style.setProperty('--dr', palette()[pill.color % palette().length][1]);
      chip.setAttribute('aria-pressed', String(pill.id === r.active && !r.holding)); chip.dataset.mark = mark;
      chip.dataset.pick = String(!!r.holding?.pick?.includes(pill.id) && !view.picker);  // the blocks that just came, inviting the tap
      const name = headingOf(pill.summary) || pill.summary;
      chip.querySelector('.dr-label').textContent = globalThis.opcDrafts?.label?.(name) || name.slice(0, 40);
      chip.querySelector('.dr-mark').textContent = refining ? '⟳' : pill.unread ? '✎' : goes(pill) ? '✓' : '';
      chip.title = (r.holding ? 'Tap to put your words here.\n' : '') + (pill.unread ? 'A draft of your words: tap to read it, and it goes with Send.\n' : '') + pill.summary.replace(HEADING_MARK, '').slice(0, 200);
    }
    for (const chip of [...row.querySelectorAll('.opc-reply-pill')]) if (!seen.has(chip)) chip.remove();
  }
  // The instruction's stub over the holding box: its words on one line, disabled, what the chain is doing and the chain's one control; once
  // the blocks are pills waiting for his tap, the line that asks for it instead.
  function paintHold(r, writing, sheet) {
    const held = r.holding, refining = jobs.has('i:' + r.key), bar = view.hold;
    bar.hidden = !held || sheet;
    if (bar.hidden) return;
    const pick = !refining && !writing && !!held.pick;
    bar.dataset.state = refining ? 'refining' : writing ? 'writing' : pick ? 'pick' : 'waiting'; bar.title = pick ? TIPS.holding.pick : held.writeOnly ? TIPS.holding.writerStub : held.send ? TIPS.holding.sendStub : TIPS.holding.stub;
    view.holdText.textContent = pick ? '↑ Tap the pill your words go to' : '📝 ' + (r.instruction.text.replace(/\s+/g, ' ').trim() || (held.writeOnly ? (r.turn.who === 'call' ? 'Whole call · one block' : 'Whole turn · one block per topic') : 'Your instruction'));
    // RA&B → Send says so while it runs, so he knows he may close the view and it will send.
    view.holdState.textContent = (refining ? 'Refining…' : writing ? 'Writing…' : '') + ((refining || writing) && held.send ? ' → Send' : '');
    view.holdStop.hidden = !refining && !writing; view.holdStop.textContent = refining ? 'Cancel' : 'Stop Claude';
    view.holdStop.title = refining ? TIPS.holding.cancel : held.writeOnly ? TIPS.holding.writerStop : TIPS.holding.stop;
  }
  function paintThinkingWarning() {
    if (!view) return;
    const r = view.reply, target = shownTarget(r), job = jobs.get(targetId(r, target)), writing = writers.has(r.key);
    const sends = target !== r.instruction && target !== r.holding;
    const E = engine(), core = opcRefineCore, level = E.refineSettings().thinking;
    const writer = sends || writing ? '' : E.writerSettings().thinking;
    // RA&B first refines, then calls the writer if it applied. Warn for the costlier stage.
    const blocks = core.THINK_LEVELS.indexOf(writer) > core.THINK_LEVELS.indexOf(level) ? writer : level;
    core.thinkingWarning(job?.mode === 'whole' ? '' : level, view.refine);
    core.thinkingWarning(job?.mode === 'break' ? '' : level, view.after);
    core.thinkingWarning((sends ? view.chain : jobs.has('i:' + r.key)) ? '' : sends ? level : blocks, view.chainButton);
    core.thinkingWarning(level, ...view.rasChoices);
    core.thinkingWarning(blocks, ...view.rabChoices, ...view.rabSends);
    core.thinkingWarning(writer, view.go, view.full);
  }
  globalThis.opcRefineCore?.watchThinkingWarning(paintThinkingWarning);
  function paintDestination() {
    if (!view) return null;
    const choice = replyDestination(view.reply), { verdict, toCurrent, target } = choice;
    view.destination.hidden = !verdict && !toCurrent;
    view.destinationSwitch.setAttribute('aria-checked', String(!toCurrent));
    const label = 'Target older Manager: ' + (toCurrent ? 'off' : 'on');
    const warning = verdict ? 'This is an older Manager session. Do you still want to target it?' : 'The current Manager is not listed.';
    const name = target ? 'Send to ' + target.name + (toCurrent ? ' (current)' : ' (older)') : '';
    for (const [element, text] of [[view.destinationSwitch, label], [view.destinationText, warning], [view.destinationName, name]])
      if (element.textContent !== text) element.textContent = text;
    return target;
  }
  function paint() {
    if (!view) return;
    const r = view.reply, target = shownTarget(r), holding = target === r.holding, pill = target === r.instruction || holding ? null : target, job = jobs.get(targetId(r, target)), writing = writers.has(r.key), sheet = !!view.picker;
    if (target.unread) { delete target.unread; save(r); }  // the box shows it now, so from here it counts as his
    paintPills(r);
    view.card.hidden = !pill;
    if (view.strip) { view.strip.hidden = !r.pills.length; view.message.lead.hidden = !pill; }
    if (view.shown !== target) {
      if (!pill || view.shown === r.instruction) view.menu(false);  // crossing steps, not switching between phase-three pills
      view.shown = target;
      if (view.box.value !== target.text) view.box.value = target.text;  // the same words (into an empty pill) stay untouched under a dictation
      view.box.placeholder = holding ? TIPS.holding.placeholder : pill ? 'What do you want to say about this?' : r.turn.who === 'call' ? 'What do you want to ask about this call? A few words, or leave it blank: it is one block either way.'
        : 'What are you replying to, and what do you want to ask? A few words, or leave it blank for one block per topic.';
      place(target);
      if (pill) engine().drawBlock(view.summary, pill.summary);
      if (config.sheet && !holding) view.message.top();  // the phone reads the block first, then the message under it
      // 🧱 The bar spoke of the box just left; back on a box a pass is due for, the lane looks again (replyStructure).
      if (!sendGate?.waiting()) structureBar('');
      if (structured.has(targetId(r, target))) structure?.tick();
    }
    if (pill) {
      view.tick.checked = goes(pill); view.tick.disabled = !pill.text.trim();
      view.box.style.setProperty('--dr-box', palette()[pill.color % palette().length][1]); view.box.dataset.ring = 'true';
      view.message.lead.style.setProperty('--dr-box', palette()[pill.color % palette().length][1]);
    } else delete view.box.dataset.ring;
    view.box.dataset.refining = String(!!job); view.box.dataset.holding = String(holding);
    const tips = pill ? TIPS.pill : TIPS.instruction;
    for (const [button, mode, label, tip] of [[view.refine, 'whole', 'Refine', tips.refine], [view.after, 'break', 'After ---', tips.after]]) {
      button.textContent = job?.mode === mode ? 'Cancel' : label; button.title = job?.mode === mode ? TIPS.cancel : tip;
      button.disabled = holding || writing || sheet || (!!job && job.mode !== mode);
    }
    view.undo.hidden = holding || !target.alt || !!job; view.undo.textContent = target.alt?.parked ? 'Use result' : target.alt?.kind === 'refined' ? 'Redo' : 'Undo';
    view.undo.title = target.alt?.parked ? TIPS.useResult : target.alt?.kind === 'refined' ? TIPS.redo : TIPS.undo;
    const count = r.pills.filter(goes).length, sends = !!pill;
    view.chainButton.textContent = sends ? (view.chain ? 'Cancel' : 'RA&S') : (jobs.has('i:' + r.key) ? 'Cancel' : 'RA&B');
    view.chainButton.title = sends ? (view.chain ? TIPS.cancelChain : tips.chain) : (jobs.has('i:' + r.key) ? TIPS.cancel : tips.chain);
    view.chainButton.disabled = holding || writing || sheet || (sends && !count);
    if (holding || writing || sheet || view.chain || (!sends && job)) view.menu(false);
    view.rasMenu.classList.toggle('opc-reply-rab-menu', !sends);
    for (const choice of [...view.rabRows, ...view.rabChoices, ...view.rabSends]) choice.hidden = sends;
    for (const choice of view.rasChoices) choice.hidden = !sends;
    const menuLabel = sends ? 'Refine or After ---, then Send' : 'Refine or After ---, then Short or Full blocks, each with → Send to send them too';
    view.rasMenu.setAttribute('aria-label', menuLabel);
    view.chainButton.setAttribute('aria-haspopup', 'menu');
    view.chainButton.setAttribute('aria-label', !sends && job ? 'Cancel' : menuLabel);
    // In the instruction's step the go button is ✍️ Short and ✍️ Full stands beside it; while either writes the go button is Stop Claude and
    // ✍️ Full gives way, so the phone's row is no wider than it ever was then (the status line names the mode).
    view.go.textContent = sends ? 'Send' + (count ? ' · ' + count : '') : (writing ? 'Stop Claude' : '✍️ Short');
    const destination = paintDestination();
    view.go.title = sends ? tips.go(destination?.name || 'the Manager') : (writing ? TIPS.stop : tips.go());
    view.go.disabled = holding || sheet || (sends ? !count : !!job);
    view.full.hidden = sends || writing; view.full.title = TIPS.instruction.full; view.full.disabled = holding || sheet || !!job;
    view.more.disabled = !pill || writing || sheet;
    // The holding box has no buttons under it: its only control is the stub's Cancel (or Stop Claude), and every shortcut waits.
    view.actions.hidden = holding;
    if (dictation?.controls) dictation.controls.hidden = holding;
    paintThinkingWarning();
    paintHold(r, writing, sheet);
    if (view.help && view.help.dataset.step !== stepOf(r)) closeHelp();
  }
  // @beacon[
  //   id=opc-pane@opcReply.open,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens one Reply from the turn's stamped key and ref without starring it, with History provenance separate from Send authority. The one view keeps the source message, existing instruction and pills, and shows the older-Manager choice when applicable; its top row has 🗑 Delete (the whole reply, discard) beside ✕. The shared textarea, focus, shortcuts, holding box, block sheet and background chain behavior stay in place on desktop and phone; the 🧱 structure bar sits under the box (replyStructure), the go button's Send going through its gate.,
  // ]
  function open({ star, archived, who = 'assistant', speaker = '', time = null, title = '', text = '', excerpt = '', tool = '' } = {}) {
    if (typeof star?.key !== 'string' || !star.key.startsWith('item:') || !document.body || !globalThis.opcNoteEditor?.engine) return false;
    load(); sync();
    const session = star.key.slice(5, star.key.lastIndexOf('@'));
    let r = replies.get(star.key);
    if (!r) r = { schemaVersion: 1, key: star.key, ref: star.ref || null, turn: { who, speaker, time, title, session, excerpt: String(text || excerpt).replace(/\s+/g, ' ').trim().slice(0, EXCERPT),
      ...(who === 'call' && typeof tool === 'string' && tool ? { tool } : {}) }, instruction: blank(), pills: [], active: null, at: Date.now() };
    if (typeof archived === 'boolean') r.turn.archived = archived;
    if (star.ref) r.ref = star.ref;
    if (typeof text === 'string' && text) texts.set(star.key, text);
    return show(r);
  }
  function show(r) {
    if (view) close();
    // A pre-update sheet may still hold an old writer result. It has not been accepted as pills; keep the original words.
    const rejectedSheet = r.sheet?.blocks.some(reasoningBlock);
    if (rejectedSheet) { r.sheet = null; r.said = null; }
    // A holding box no chain on this page is running (a reload) has no block coming: its words go back into the instruction. A chain still
    // running here (the view was closed mid-chain), blocks waiting on the sheet, or pills waiting for his tap keep it.
    const writeOnly = r.holding?.writeOnly;
    const stranded = !!r.holding && !jobs.has('i:' + r.key) && !writers.has(r.key) && !r.sheet && !(r.holding.pick && r.pills.length) && unhold(r);
    const layer = el('div', 'opc-note-editor opc-reply'), panel = el('div', 'opc-note-panel'), top = el('div', 'opc-note-top'), work = config.sheet ? panel : el('div', 'opc-note-work');
    layer.dataset.layout = config.sheet ? 'sheet' : 'panel'; layer.dataset.message = 'true'; panel.dataset.message = 'small'; layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', 'Reply');
    const button = (label, cls, tip) => { const b = el('button', 'opc-note-button ' + cls, label); b.type = 'button'; b.title = tip || ''; b.addEventListener('pointerdown', keep); return b; };
    const shut = button('✕', 'opc-reply-close', 'Close: your words and pills stay on this device for a day or so');
    // Delete, where a tap on the reply's ↩ pill lands: the whole reply (instruction, pills, blocks) in one tap, no question; Restore
    // deleted draft brings it back.
    const remove = button('🗑 Delete', 'opc-reply-delete', 'Delete this reply: its instruction, pills and blocks, in one tap. Restore deleted draft brings it back.');
    remove.setAttribute('aria-label', 'Delete this reply');
    top.append(el('h2', 'opc-note-title', '↩ Replying to ' + turnName(r))); if (config.sheet) top.append(helpButton()); top.append(remove, shut);
    const destination = el('div', 'opc-reply-destination'), destinationText = el('div', 'opc-reply-destination-text');
    const destinationName = el('strong', 'opc-reply-destination-name'), destinationSwitch = button('', 'opc-reply-destination-switch',
      'Off sends this Reply to the current Manager at the top of Programs and uses whole conversation context for new blocks. On sends it to the older Manager.');
    destinationSwitch.setAttribute('role', 'switch');
    destinationSwitch.setAttribute('aria-label', 'Target older Manager');
    destinationName.setAttribute('aria-live', 'polite');
    destination.append(destinationText, destinationSwitch, destinationName);
    destinationSwitch.addEventListener('click', () => {
      r.destination = { toCurrent: !r.destination?.toCurrent, revision: Date.now() + '-' + Math.random() };
      save(r); paint();
    });
    const box = el('textarea', 'opc-note-text'); box.spellcheck = true; box.setAttribute('autocapitalize', 'sentences'); box.setAttribute('aria-label', 'Your words');
    const message = engine().messageView({ key: r.key, ref: r.ref, text: texts.get(r.key), excerpt: r.turn.excerpt, box, sheet: config.sheet, onText: text => texts.set(r.key, text) });
    const pills = el('div', 'dr-row opc-reply-pills'), more = el('button', 'dr-add', '＋'); more.type = 'button'; more.title = 'More blocks from this turn: back to the instruction box'; pills.append(more);
    more.addEventListener('pointerdown', keep);
    const card = el('div', 'opc-reply-card'), cardHead = el('div', 'opc-reply-card-head'), tickRow = el('label', 'opc-reply-tick'), tick = el('input'), drop = button('Drop', 'opc-reply-drop', 'Drop this pill: its words go too');
    tick.type = 'checkbox'; tickRow.append(tick, el('span', 'opc-reply-tick-words', ' goes with Send')); tickRow.title = TIPS.tick; tickRow.addEventListener('pointerdown', keep); cardHead.append(tickRow, drop);
    // The phone has one reading area: the block's summary heads the message's scroller, and the pills share one row with the card's tick and Drop.
    const summary = el('div', 'opc-reply-summary opc-note-md'); card.append(cardHead); (config.sheet ? message.lead : card).append(summary);
    const status = el('div', 'opc-note-status'); status.setAttribute('role', 'status');
    const actions = el('div', 'opc-note-actions'), tools = el('span', 'opc-note-tools'), end = el('span', 'opc-note-end');
    const refineButton = button('Refine', 'opc-note-refine'), afterButton = button('After ---', 'opc-note-after'), undoButton = button('Undo', 'opc-note-undo'); undoButton.hidden = true;
    const chainButton = button('RA&B', 'opc-note-ras'), full = button('✍️ Full', 'opc-note-write-full opc-reply-full'), go = button('✍️ Short', 'opc-note-save');
    const rasMenu = el('span', 'opc-note-ras-menu'), rasSlot = el('span', 'opc-note-ras-slot');
    rasMenu.hidden = true; rasMenu.setAttribute('role', 'menu'); rasMenu.setAttribute('aria-label', 'Refine or After ---, then Send');
    const choice = (label, hint, cls) => { const b = button(label, 'opc-note-ras-choice ' + cls, label + ': ' + hint); b.setAttribute('role', 'menuitem'); b.append(el('small', '', hint)); return b; };
    const rasRefine = choice('Refine, then Send', 'Every checked response; a selection narrows only the one in the box', 'opc-note-ras-refine');
    const rasBreak = choice('After ---, then Send', 'After each last break line (---, ... or …), else the whole response; a selection here wins', 'opc-note-ras-break');
    // RA&B's four choices, one row each, and at each row's end its → Send: the same chain, then Send with no further tap (land). One tap
    // still chooses everything; nothing is remembered.
    const rabChoices = [], rabSends = [], rabRows = [];
    for (const [passage, label, hint] of [['whole', 'Refine', TIPS.instruction.rabRefine], ['break', 'After ---', TIPS.instruction.rabBreak]]) for (const mode of ['short', 'full']) {
      const length = mode === 'short' ? 'Short' : 'Full', name = label + ' → ' + length + ' blocks', item = choice(name, hint, 'opc-reply-rab-' + passage + '-' + mode);
      item.title += (passage === 'break' ? ' (outside code fences)' : '') + '. Then write blocks from the complete instruction, exactly as ✍️ ' + length + ' does.';
      const through = button('→ Send', 'opc-reply-rab-send opc-reply-rab-' + passage + '-' + mode + '-send', name + ' → Send: ' + TIPS.instruction.send);
      through.setAttribute('role', 'menuitem'); through.setAttribute('aria-label', name + ', then Send');
      const row = el('div', 'opc-reply-rab-row'); row.append(item, through);
      // → Send closes the view at once once its chain has started (its Refine is running): the chain, the blocks and the Send carry on
      // without it, as they always did after ✕; a refusal before the Refine (nothing to refine, no key) leaves the view open saying why.
      for (const [b, send] of [[item, false], [through, true]]) b.addEventListener('click', () => {
        state.menu(false); if (chainButton.disabled) return;
        void afterDictation(() => {
          void refineAndBlocks(r, passage, mode, send, preparedInstruction(r));
          if (send && view === state && (jobs.has('i:' + r.key) || r.holding?.send)) close();
        });
      });
      rabChoices.push(item); rabSends.push(through); rabRows.push(row);
    }
    rasMenu.append(...rabRows, rasRefine, rasBreak); rasSlot.append(rasMenu, chainButton);
    tools.append(refineButton, afterButton, undoButton); end.append(rasSlot, full, go); actions.append(tools, end);
    // The instruction's stub, just above the shared holding box (paintHold): one line, and the chain's one control.
    const hold = el('div', 'opc-reply-hold'), holdText = el('span', 'opc-reply-hold-text'), holdState = el('span', 'opc-reply-hold-state'), holdStop = button('Cancel', 'opc-reply-hold-stop');
    hold.hidden = true; hold.setAttribute('role', 'status'); hold.append(holdText, holdState, holdStop); hold.addEventListener('pointerdown', keep);
    holdStop.addEventListener('click', () => { const job = jobs.get('i:' + r.key); if (job) job.controller.abort(); else writers.get(r.key)?.controller.abort(); });
    const strip = config.sheet ? el('div', 'opc-reply-strip') : null;
    const entry = engine().textEntry(box, config.sheet);
    // 🧱 The structure pass's bar under the box (replyStructure): a Send's wait for a running pass, or what a pass changed.
    const structureNode = el('div', 'opc-structure-bar'), structureText = el('span', 'opc-structure-text');
    const structureNow = button('Send now', 'opc-structure-now', 'Send at once, as your words stand: the structure pass still running is dropped');
    const structureCancel = button('✕ Cancel send', 'opc-structure-cancel', 'Stop this Send: nothing is sent, your words stay, and the structure pass still lands');
    const structureUndo = button('↶', 'opc-structure-undo', 'Undo the last structure pass on this box: the text from before it comes back');
    for (const n of [structureNode, structureNow, structureUndo]) n.hidden = true;
    structureCancel.hidden = !sendGate?.pending();  // a Send still waiting from before the view closed keeps its ✕
    structureNode.setAttribute('role', 'status'); structureNode.setAttribute('aria-live', 'polite');
    structureNode.append(structureText, structureNow, structureCancel, structureUndo);
    if (strip) { strip.append(pills, card); panel.append(top, destination, strip, message.node, hold, entry.node, structureNode, status, actions); }
    else { work.append(top, destination, pills, card, hold, entry.node, structureNode, status, actions); panel.append(message.node, work); }
    layer.append(panel);
    view = { reply: r, layer, panel, work, box, entry, status, message, strip, pills, more, card, summary, tick, tickRow, drop, shut, remove, refine: refineButton, after: afterButton, undo: undoButton, chainButton, full, go, actions, hold, holdText, holdState, holdStop,
      structureBar: structureNode, structureText, structureNow, structureCancel, structureUndo,
      destination, destinationText, destinationName, destinationSwitch,
      shown: null, selection: null, picker: null, chain: null, help: null,
      menu(show) {
        rasMenu.hidden = !show; chainButton.setAttribute('aria-expanded', String(!!show)); rasMenu.style.transform = '';
        // Four RA&B choices can outgrow a short keyboard-up screen: scroll inside the popup, never move the action row.
        rasMenu.style.maxHeight = show && shownTarget(r) === r.instruction ? Math.max(0, chainButton.getBoundingClientRect().top - panel.getBoundingClientRect().top - 14) + 'px' : '';
        if (show) {
          // RA&S is left of Send rather than at the page edge: keep the shared popup inside the visible screen too.
          const rect = rasMenu.getBoundingClientRect(), left = globalThis.visualViewport?.offsetLeft || 0, width = globalThis.visualViewport?.width || globalThis.innerWidth;
          const shift = Math.max(left + 8 - rect.left, Math.min(0, left + width - 8 - rect.right));
          if (shift) rasMenu.style.transform = 'translateX(' + shift + 'px)';
        }
      }, rasMenu, rabChoices, rabSends, rabRows, rasChoices: [rasRefine, rasBreak] };
    view.menu(false);
    microphone(tools);
    const state = view, remember = () => { if (document.activeElement === box) state.selection = { start: box.selectionStart, end: box.selectionEnd }; };
    refineButton.addEventListener('click', () => void afterDictation(() => refine(r, shownTarget(r), 'whole')));
    afterButton.addEventListener('click', () => void afterDictation(() => refine(r, shownTarget(r), 'break')));
    undoButton.addEventListener('click', () => undo(r));
    shut.addEventListener('click', close);
    remove.addEventListener('click', () => discardSaying(r.key));
    more.addEventListener('click', () => { if (more.disabled) return; const t = shownTarget(r); t.text = box.value; leave(t); r.active = null; save(r); paint(); focusBox(); });
    tick.addEventListener('change', () => { const p = shownTarget(r); if (p !== r.instruction && p !== r.holding) { p.ticked = tick.checked; put(r); } });
    drop.addEventListener('click', () => { const p = shownTarget(r); if (p === r.instruction || p === r.holding || (p.text.trim() && !globalThis.confirm('Drop this pill and its words?'))) return; jobs.get(p.id)?.controller.abort(); r.pills = r.pills.filter(x => x !== p); r.active = r.pills[0]?.id || null; put(r); });
    chainButton.addEventListener('click', () => {
      if (r.instruction === shownTarget(r) && jobs.has('i:' + r.key)) void refineAndBlocks(r);  // Cancel still acts at once, no menu
      else if (state.chain) void refineAndSend(r);  // Cancel still acts at once, no menu
      else state.menu(rasMenu.hidden);
    });
    for (const [item, mode] of [[rasRefine, 'whole'], [rasBreak, 'break']]) item.addEventListener('click', () => { state.menu(false); if (!chainButton.disabled) void afterDictation(() => refineAndSend(r, mode)); });
    layer.addEventListener('pointerdown', event => { if (!rasMenu.hidden && !rasSlot.contains(event.target)) state.menu(false); }, true);
    go.addEventListener('click', () => void afterDictation(() => goReply(r)));
    structureUndo.addEventListener('click', () => {
      if (!structure?.undo(targetId(r, shownTarget(r)))) say(r, '🧱 ↶ no longer applies: the text changed above what the pass edited.', true);
      else say(r, '🧱 The text from before the structure pass is back.');
      structureBar('');
    });
    structureCancel.addEventListener('click', () => void sendGate?.cancel());
    full.addEventListener('click', () => void afterDictation(() => r.instruction === shownTarget(r) && writeBlocks(r, 'full')));
    box.addEventListener('input', () => { closeHelp(); shownTarget(r).text = box.value; if (!save(r)) say(r, 'This device would not keep this text: it is on this page only.', true); paintPills(r); paint(); remember(); });
    for (const type of ['select', 'keyup', 'pointerup', 'focus']) box.addEventListener(type, remember);
    state.onSelection = remember; document.addEventListener('selectionchange', remember);
    state.onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); if (state.help) closeHelp(); else if (state.picker) cancelPicker(r); else if (!rasMenu.hidden) state.menu(false); else close(); }
      else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); event.stopPropagation(); go.click(); }
      else if (engine().refineKey(event)) { event.preventDefault(); event.stopPropagation(); refineButton.click(); }  // Alt+R; the page's RA&S key too
    };
    window.addEventListener('keydown', state.onKey, true);
    paint();
    document.body.classList.add('opc-note-open'); document.body.append(layer);
    focusBox(); place(shownTarget(r));
    // Blocks that came while no view showed them wait on their sheet, exactly as if he had stayed; what a chain said
    // meanwhile is said now, on the status line (however the view opened: the ↩ chip or the turn's ↩).
    if (r.sheet) showPicker(r);
    const said = r.said;
    if (said) { r.said = null; save(r); say(r, said.text, said.error); }
    if (rejectedSheet) { save(r); say(r, 'Claude couldn’t write the blocks: ' + reasoningFailure + ' · your words are kept.', true); }
    else if (stranded) say(r, writeOnly ? 'The block writer did not finish here: what you said meanwhile is back in the instruction box.' : 'RA&B did not finish here: what you said meanwhile is in the box, after a --- line.');
    else if (said) { /* said above */ }
    else if (jobs.has('i:' + r.key)) say(r, 'Still refining your instruction; Claude writes the blocks next.');
    else if (writers.has(r.key)) say(r, 'Claude is still writing the blocks' + (writers.get(r.key).through ? '; then they are sent, if every block has a draft of your words.' : '.'));
    return true;
  }
  // Closes the view and stops nothing: a Refine carries on and lands in its pill, RA&B's Refine and Claude's blocks carry on and land in the
  // stored reply (its ↩ chip shows them working, then waiting, or gone once RA&B → Send sent them), an empty reply leaves nothing. The save
  // comes first, while the reply still counts as open: another tab's words come in, and an entry another tab's GC took goes back. The
  // desktop's main box gets the focus back (host.focus; its draft and caret never moved); the phone's keyboard stays as it is.
  function close() {
    const open = view; if (!open) return false;
    const r = open.reply;
    void dictation?.close();
    settle(r); leave(shownTarget(r));
    open.message.abort(); open.entry.abort();
    save(r);
    view = null;
    window.removeEventListener('keydown', open.onKey, true); document.removeEventListener('selectionchange', open.onSelection);
    open.layer.remove();
    if (!document.querySelector('.opc-note-editor')) { document.body.classList.remove('opc-note-open'); if (!config.sheet) config.host?.focus?.(); }
    return true;
  }
  // A reply's own words, joined: the Restore slot's label, and a draft of them if no Reply is there to take the reply back.
  const wordsText = r => [r.instruction.text, r.holding?.text || '', ...r.pills.map(p => p.text)].map(t => t.trim()).filter(Boolean).join(BREAK) || r.turn.excerpt;
  // @beacon[
  //   id=opc-pane@replyDiscard,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Deletes one reply for good: its ↩ pill's ✕, its hold menu's Delete reply, or Delete in the open Reply view; one tap, no question. Its words go first to the draft strip's one Restore deleted draft slot (verified: a slot that does not stick deletes nothing), then its Refines and writer stop, the view closes, and every stored version this page has taken in goes by its exact bytes, whichever page wrote it, so no sync or reload brings it back (forget all); a version whose words a later version only reverted, and nothing else holds, stays stored and comes back (takenOwners). A late ending of its work writes nothing (discarded). restore, the slot's way back, puts it back as it was, merged with anything since started on that turn.,
  // ]
  function discard(key) {
    load(); sync();  // every owner's newest version taken in first: the delete covers exactly what is shown
    const r = view?.reply.key === key ? view.reply : replies.get(key);
    if (!r) return false;
    settle(r);
    globalThis.opcDrafts?.strip?.(shelfRow)?.store.keepDeleted({ kind: 'reply', name: '↩ reply', text: wordsText(r), payload: JSON.parse(JSON.stringify(r)) });
    discarded.add(r);
    for (const id of ['i:' + key, ...r.pills.map(p => p.id)]) jobs.get(id)?.controller.abort();
    writers.get(key)?.controller.abort(); origins.delete(key);
    if (view?.reply === r) close();
    forget(key, true);
    emit();
    return true;
  }
  function restore(payload) {
    const key = payload?.key, back = typeof key === 'string' ? read(JSON.stringify(payload), key) : null;
    if (!back) return false;
    load(); sync();
    const here = view?.reply.key === key ? view.reply : replies.get(key);
    if (here) { settle(here); merge(here, null, back); if (view?.reply === here) put(here); else save(here); }
    else if (!write(back)) return false;
    emit();
    return true;
  }
  // A delete asked for by a tap, said on the page's status line: deleted and the way back, or why not (nothing then removed).
  function discardSaying(key) {
    try {
      if (discard(key)) engine().notify('Reply deleted. Restore deleted draft' + (config.sheet ? ' above the box' : ' (hold or right-click a draft chip)') + ' brings it back.');
    } catch (e) { engine().notify('Reply not deleted: ' + (e.message || 'unknown error') + ' · its words are kept.', { error: true }); }
  }
  // One reply as a pill of the draft strip (drafts.js mount's others): its label and mark, what its hold menu shows, and its tap
  // (open), ✕ and Delete reply (discard), all by key so a reply merged or replaced since the paint is the one acted on.
  function shelfItem(r) {
    const n = r.pills.length, busy = running(r), said = !busy && r.said, pills = n ? ' · ' + n + (n === 1 ? ' pill' : ' pills') : '';
    return {
      id: r.key, chipClass: 'opc-reply-chip', label: '↩ ' + (n ? n + ' · ' : '') + r.turn.excerpt.slice(0, 24),
      mark: busy ? '⟳' : said?.error ? '!' : said || r.sheet ? '✎' : '', state: busy ? 'refining' : said ? (said.error ? 'failed' : 'waiting') : r.sheet ? 'waiting' : '',
      title: 'Unsent reply to ' + turnName(r) + pills + (busy ? '\nWorking on it in the background (' + (writers.has(r.key) ? 'Claude is writing the blocks' + (writers.get(r.key).through ? ', then Send' : '') : 'Refine') + '): it carries on with this closed.'
        : said ? '\n' + said.text : r.sheet ? '\nClaude’s blocks wait for you to choose.' : ''),
      preview: wordsText(r), meta: '↩ reply to ' + turnName(r) + pills,
      openLabel: 'Open reply', deleteLabel: 'Delete reply', deleteTitle: 'Delete this reply (asks first when it holds words); Restore deleted draft brings it back',
      open: () => { const now = replies.get(r.key); if (now) show(now); }, remove: () => discardSaying(r.key),
    };
  }
  // The ↩ chips at the end of the draft row: one per reply left open, a tap brings it back. A reply a chain is working on with its view
  // closed pulses with ⟳ (the drafts' refining mark); one that chain left waiting for him (blocks to choose, RA&B → Send stopped) carries
  // ✎, or ! when it failed, its tooltip saying what happened; RA&B → Send that sent leaves no chip, the page's own Send showing it. On a
  // page with the draft strip each is a pill of that strip (shelfItem: the same ✕, hold and menu as a draft's); a page without one keeps
  // the plain chip.
  function paintShelf() {
    if (!shelfRow) return;
    const strip = globalThis.opcDrafts?.strip?.(shelfRow);
    if (strip) {
      const items = [];
      for (const r of newest()) { try { items.push(shelfItem(r)); } catch (e) { console.error('reply chip', e); } }  // one reply never stops the row
      return void strip.others('reply', items);
    }
    for (const chip of [...shelfRow.querySelectorAll('.opc-reply-chip')]) chip.remove();
    for (const r of newest()) {
      try {
        const chip = el('button', 'dr-chip opc-reply-chip'), n = r.pills.length, busy = running(r), said = !busy && r.said;
        chip.type = 'button'; chip.title = 'Unsent reply to ' + turnName(r) + (n ? ' · ' + n + (n === 1 ? ' pill' : ' pills') : '') +
          (busy ? '\nWorking on it in the background (' + (writers.has(r.key) ? 'Claude is writing the blocks' + (writers.get(r.key).through ? ', then Send' : '') : 'Refine') + '): it carries on with this closed.'
            : said ? '\n' + said.text : r.sheet ? '\nClaude’s blocks wait for you to choose.' : '');
        chip.dataset.mark = busy ? 'refining' : said ? (said.error ? 'failed' : 'waiting') : r.sheet ? 'waiting' : '';
        chip.append(el('span', 'dr-label', '↩ ' + (n ? n + ' · ' : '') + r.turn.excerpt.slice(0, 24)), el('span', 'dr-mark', busy ? '⟳' : said?.error ? '!' : said || r.sheet ? '✎' : ''));
        chip.addEventListener('click', () => show(r)); shelfRow.append(chip);
      } catch (e) { console.error('reply chip', e); }  // nothing about one reply stops the row or the page
    }
  }
  if (globalThis.addEventListener && globalThis.opcNoteEditor?.engine) wireLift();
  // Other tabs write the store: its storage event says so at once; a page that slept may have missed it.
  globalThis.addEventListener?.('storage', event => { if (loaded && (event.key === null || event.key?.startsWith(config.prefix))) sync(); });
  globalThis.addEventListener?.('pageshow', () => { if (loaded) sync(); });
  // Returning to the tab is a load's twin for collection: with per-owner versions only this tab can retire its own
  // records, so an entry that aged while the tab was away is collected here, not only in the other tab.
  globalThis.document?.addEventListener?.('visibilitychange', () => { if (loaded && !document.hidden) { sync(); collect(); emit(); } });
  globalThis.opcReply = Object.freeze({
    open, close, isOpen: () => !!view,
    refreshDestination: paintDestination,
    // A shortcut of the page's while the view owns the screen (app.js wire): 'refine' is its Refine, anything else its go action.
    shortcut(kind) { if (view) (kind === 'refine' ? view.refine : view.go).click(); },
    // The page's layout, its Refine-key hint, its storage prefix and its host: target() → {session, name} of the selected Manager (or null);
    // send(text, {automatic}) stages one ordinary draft or throws, then hands back its id, store and ordinary Send's outcome promise; focus() (a desktop
    // page) takes the focus back as the view closes.
    configure({ sheet, setup, prefix, host, structureClock } = {}) {
      if (typeof sheet === 'boolean') config.sheet = sheet; if (typeof setup === 'string' && setup) config.setup = setup;
      if (structureClock && typeof structureClock === 'object') { config.structureClock = structureClock; structure = sendGate = null; }  // a test's { now, timers } for 🧱
      if (typeof prefix === 'string' && prefix) { config.prefix = prefix; replyRecords = null; replyPrefix = null; loaded = false; replies.clear(); seen.clear(); ownerSeen.clear(); targetIds.clear(); } if (host) config.host = host;
      load(); paintShelf();
    },
    // The row the ↩ chips go in; with a draft strip mounted there, its Restore deleted draft brings a deleted reply back (restore).
    shelf(row) { shelfRow = row; globalThis.opcDrafts?.strip?.(row)?.store.restorer('reply', restore); load(); paintShelf(); },
    // Whether this turn has a reply waiting (its ↩ is lit); fn hears every change, answers its unsubscribe.
    waiting: key => { load(); return replies.has(key); },
    subscribe(fn) { if (typeof fn !== 'function') return () => {}; listeners.add(fn); return () => listeners.delete(fn); },
    // For checks.
    reply: key => replies.get(key) || null, keys: () => [...replies.keys()], request: () => view?.lastRequest ?? null, writeRequest: () => lastWrite, blocksRequest,
    structureRequest: () => view?.lastStructureRequest ?? null,
    writing: key => writers.has(key),
    text: () => view?.box.value ?? null, section, writerBlocks, collect, GC_AGE, GC_COUNT,
  });
})();
