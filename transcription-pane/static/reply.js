/* Reply to an earlier turn: one dedicated view over the whole screen, opened by the ↩ on a message head (m.js, sessions.js through
 * its parent), in the page that holds the text box, so it covers that box and there are never two. Three phases in one window,
 * around ONE textarea (the phone's keyboard never drops between them):
 *   1. His instruction: an empty box; the standard Refine (selection, After ---, Undo) with the turn's own conversation as context.
 *   2. The blocks: Claude's sealed note-writer call with the reply prompt; a checkbox sheet (one block skips it).
 *   3. One pill per block, in the draft chips' look: its summary, and the box for his own words, each pill refining on its own.
 * Send sends the ticked pills (words in a pill tick it) as ONE ordinary draft through the page's ordinary Send (host.send: journal,
 * receipt, steer, reconnect), so a refused Send leaves the whole message on a draft chip; sent pills vanish, the rest stay.
 * A reply is per turn and per device: kept in browser storage, read back, one entry per turn, garbage-collected on every load and
 * save (GC_AGE untouched, GC_COUNT newest). Nothing is stored anywhere else, and a turn needs no star (context.ref: the row's ref).
 * The prompts are fixed defaults (REPLY_* in refine-defaults.js); the rest is note-editor.js's engine, so neither keeps a copy. */
(() => {
  'use strict';
  const GC_AGE = 36 * 3600 * 1000, GC_COUNT = 12, EXCERPT = 160;
  const config = { sheet: false, setup: 'the editor’s ⚙ Refine settings (desktop)', prefix: 'pane_replies_v1:', host: null };
  const replies = new Map(), texts = new Map(), contexts = new Map(), jobs = new Map(), listeners = new Set();  // texts: the turn's text, page memory only
  let view = null, shelfRow = null, loaded = false;

  const engine = () => globalThis.opcNoteEditor.engine;
  function el(tag, cls, content) { const n = document.createElement(tag); if (cls) n.className = cls; if (content !== undefined) n.textContent = content; return n; }
  function store() { try { return globalThis.localStorage || null; } catch (_) { return null; } }
  const clock = seconds => Number.isFinite(seconds) && seconds > 0 ? new Date(seconds * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '';
  const palette = () => globalThis.opcDrafts?.PALETTE || [['yellow', '#f5c518'], ['cyan', '#22c7e8'], ['pink', '#ff5fa2'], ['green', '#3fcf6a']];
  const hasWork = r => !!r.pills.length || !!r.instruction.text.trim();
  const blank = () => ({ text: '', alt: null, refined: '' });
  const targetId = (r, target) => target === r.instruction ? 'i:' + r.key : target.id;
  const shownTarget = r => r.pills.find(p => p.id === r.active) || r.instruction;
  const goes = p => !!p.text.trim() && p.ticked !== false;

  // ---- the store: one verified entry per turn; what is empty or old goes.
  function emit() { for (const fn of [...listeners]) { try { fn(); } catch (_) { listeners.delete(fn); } } paintShelf(); }
  function forget(key) { replies.delete(key); try { store()?.removeItem(config.prefix + key); } catch (_) { /* a stale entry goes at the next load */ } }
  // @beacon[
  //   id=opc-pane@replyCollect,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The reply store's garbage collection, on every load and save: an entry untouched for GC_AGE (36 hours) goes, and only the GC_COUNT (12) newest stay; the reply on screen and one with a Refine running are spared until they settle. Unsent pills are per device and never pile up.,
  // ]
  function collect() {
    const now = Date.now(), busy = r => view?.reply === r || r.pills.some(p => jobs.has(p.id)) || jobs.has('i:' + r.key);
    const newest = [...replies.values()].sort((a, b) => b.at - a.at);
    newest.forEach((r, i) => { if (!busy(r) && (now - r.at > GC_AGE || i >= GC_COUNT)) forget(r.key); });
  }
  function load() {
    if (loaded) return; loaded = true;
    const s = store(); if (!s) return;
    for (let i = s.length - 1; i >= 0; i--) {
      const key = s.key(i); if (!key?.startsWith(config.prefix)) continue;
      try {
        const r = JSON.parse(s.getItem(key));
        if (r?.schemaVersion === 1 && typeof r.key === 'string' && Array.isArray(r.pills) && r.instruction) replies.set(r.key, r); else s.removeItem(key);
      } catch (_) { try { s.removeItem(key); } catch (__) { /* left */ } }
    }
    collect();
  }
  // True once it reads back; false says the words are only on this page (the status line says so).
  function save(r) {
    if (!hasWork(r)) { forget(r.key); collect(); emit(); return true; }
    r.at = Date.now(); replies.set(r.key, r);
    const entry = JSON.stringify(r);
    let kept = false;
    try { store()?.setItem(config.prefix + r.key, entry); kept = store()?.getItem(config.prefix + r.key) === entry; } catch (_) { kept = false; }
    collect(); emit();
    return kept;
  }

  // ---- the turn's context: note-editor.js's reader, one per turn while the page lives (a turn never changes).
  function contextOf(r) {
    let open = contexts.get(r.key);
    if (!open) contexts.set(r.key, open = { context: { item: r.key, ref: null }, conversation: null });
    open.context.ref = r.ref;
    return open;
  }
  async function readTurn(r, settings, signal) {
    let data = null, why = '';
    try { data = await engine().noteConversation(contextOf(r), settings, signal); }
    catch (e) { if (signal.aborted) throw e; why = e.message || 'unknown error'; }
    if (signal.aborted) throw Object.assign(new Error('cancelled'), { userCanceled: true });
    return { history: data?.history || '', historyBoundaries: data?.historyBoundaries, after: data?.after || '', item: data?.item || texts.get(r.key) || '', why,
      said: engine().contextSaid(contextOf(r), data) };
  }

  // ---- what is said: the status line while this reply is on screen; a failure with the view closed, a note over the page.
  function say(r, text, error = false) {
    if (view?.reply === r) { view.status.textContent = text; view.status.dataset.error = String(!!error); }
    else if (error) engine().notify('Reply · ' + turnName(r) + ': ' + text, { error: true, reopen: () => show(r) });
  }
  function turnName(r) {
    const t = r.turn, who = t.who === 'user' ? 'your message' : (t.speaker || 'the assistant') + '’s reply', when = clock(t.time);
    return who + (when ? ' · ' + when : '');
  }

  // @beacon[
  //   id=opc-pane@replyRefine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The standard Refine for the reply view's box, one per target in the background (the instruction, or each pill: jobs): opcRefineCore.passage (the selection on the box shown, else the whole text; After --- the part after the last --- line), the turn's own conversation (readTurn: note-context with the row's ref), buildRequest with this browser's saved parts and dictionary, the standard draft before/after and replyContext's THE TURN, CHAT AFTER and REPLY MODE (Phase 1: an instruction to the block writer; Phase 3: his words on that block's summary), then callWithRetry with the saved provider. A complete result lands in its target only if that text is unchanged, else the edits stay and the result waits as Undo's other side. A second tap cancels. Resolves applied, cancelled, discarded, failed or refused; a failure keeps the text and says so, over the page when the view has closed.,
  // ]
  async function refine(r, target, mode) {
    const id = targetId(r, target), running = jobs.get(id);
    if (running) { running.controller.abort(); return 'cancelled'; }
    const core = globalThis.opcRefineCore, E = engine(), settings = E.refineSettings();
    if (!settings.apiKey) { say(r, 'Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '. Your text is unchanged.', true); return 'refused'; }
    const here = view?.reply === r && shownTarget(r) === target;
    if (here) target.text = view.box.value;
    const { start: from, end: to } = here ? selectionOf() : { start: 0, end: 0 }, passage = core.passage(target.text, from, to, mode === 'break');
    if (!passage.original.trim()) { say(r, 'Nothing to Refine yet.'); return 'refused'; }
    if (!passage.transcription.trim()) { say(r, passage.sinceBreak ? 'Nothing after the last ---; your text is unchanged.' : 'The selection is empty; your text is unchanged.'); return 'refused'; }
    const controller = new AbortController(), { signal } = controller, { original, usingSelection, start, end, transcription } = passage, release = E.holdAwake();
    jobs.set(id, { controller, mode }); paint();
    try {
      say(r, 'Refining… reading the turn’s conversation');
      const turn = await readTurn(r, settings, signal), block = core.replyContext({ turn: turn.item, after: turn.after, summary: target.summary || '' });
      say(r, 'Refining… ' + turn.said);
      const request = core.buildRequest({ transcription, parts: E.refineParts(), history: turn.history, historyBoundaries: turn.historyBoundaries, dictionaryTerms: E.dictionary(),
        draftBefore: usingSelection ? original.slice(0, start) : '', draftAfter: usingSelection ? original.slice(end) : '', between: block.between });
      if (view) view.lastRequest = request;  // for checks: exactly what went
      const thinking = core.THINK_LEVELS?.includes(settings.thinking) ? settings.thinking : 'medium';
      const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey, thinking,
        ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
        system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true, cacheKey: 'reply:' + r.key, signal });
      if (signal.aborted) throw Object.assign(new Error('cancelled'), { userCanceled: true });
      const cleaned = String(result.text).replace(/\s+$/, ''), next = original.slice(0, start) + cleaned + original.slice(end);
      const live = view?.reply === r && shownTarget(r) === target;
      if (live) target.text = view.box.value;
      if (target.text !== original) {
        target.alt = { text: next, kind: 'refined', parked: true }; save(r);
        say(r, 'Refine finished after an edit: your edits stay, and Use result brings the refined text.'); return 'discarded';
      }
      target.alt = { text: original, kind: 'original' }; target.text = target.refined = next;
      if (live) { view.box.value = next; view.selection = null; try { view.box.setSelectionRange(next.length, next.length); } catch (_) { /* not focusable */ } view.box.scrollTop = view.box.scrollHeight; }
      if (!save(r)) say(r, 'Refined, but this device would not keep it: it is on this page only.', true);
      else say(r, 'Refined ' + (turn.said.startsWith('(') ? turn.said : '(' + turn.said + ')') + '.');
      return 'applied';
    } catch (e) {
      if (signal.aborted || e.userCanceled) { say(r, 'Refine cancelled; your text is unchanged.'); return 'cancelled'; }
      say(r, 'Refine failed: ' + (e.message || 'unknown error') + ' · your text is unchanged.', true);
      return 'failed';
    } finally { jobs.delete(id); release(); paint(); }
  }
  function undo(r) {
    const target = shownTarget(r), alt = target.alt;
    if (!alt || jobs.has(targetId(r, target))) return;
    target.text = view.box.value; target.alt = { text: target.text, kind: alt.kind === 'original' ? 'refined' : 'original' }; target.text = alt.text;
    view.box.value = target.text; view.selection = null; save(r); paint();
    say(r, target.alt.kind === 'refined' ? 'The text from before Refine is back; Redo brings the refined text.' : 'The refined text is back.');
  }

  // @beacon[
  //   id=opc-pane@replyWriteBlocks,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phase 2: Claude writes the blocks, the note writer's sealed subscription call (POST /api/note-writer, no server change) with its request built by note-editor.js writerRequest in the reply's words (REPLY_WRITER_SYSTEM_ADDITION, REPLY_WRITER_TASK, REPLY_WRITER_RULES): the turn's conversation, the turn, what followed, his instruction as the existing text (blank: one block per topic), this device's model and thinking. The button reads Stop Claude meanwhile; closing the view stops it. One block goes straight to its pill, several to the checkbox sheet (showPicker). A failure says why and keeps his instruction.,
  // ]
  async function writeBlocks(r) {
    if (view.writing) { view.writing.abort(); return 'cancelled'; }
    if (r.instruction === shownTarget(r)) r.instruction.text = view.box.value;
    if (jobs.has('i:' + r.key)) return 'refused';
    const E = engine(), settings = E.writerSettings(), label = E.writerLabel(settings), controller = new AbortController(), { signal } = controller, started = Date.now(), release = E.holdAwake();
    view.writing = controller; save(r); paint();
    try {
      say(r, 'Claude is writing the blocks (' + label + ')… reading the turn’s conversation');
      const turn = await readTurn(r, E.refineSettings(), signal);
      if (!turn.item.trim()) { say(r, 'Claude can’t write the blocks: the turn could not be read' + (turn.why ? ' (' + turn.why + ')' : '') + '. Nothing was sent; your words are kept.', true); return 'refused'; }
      const request = E.writerRequest({ context: { item: r.key } }, turn, r.instruction.text, { addition: REPLY_WRITER_SYSTEM_ADDITION, task: REPLY_WRITER_TASK, rules: REPLY_WRITER_RULES });
      view.lastWrite = request;  // for checks: exactly what went
      say(r, 'Claude is writing the blocks (' + label + ') ' + turn.said + ', ' + E.sizeSaid(E.utf8Size(request.system) + E.utf8Size(request.user)) + ' in all… it usually takes under a minute.');
      const response = await fetch('/api/note-writer', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ schemaVersion: 1, system: request.system, user: request.user, model: settings.model, effort: settings.thinking }) });
      let reply = null;
      try { reply = await response.json(); } catch (_) { reply = null; }
      if (!response.ok || reply?.schemaVersion !== 1 || typeof reply.text !== 'string') throw new Error(reply?.error || (response.status === 404 ? 'this pane server is older (restart it with start.sh restart)' : 'HTTP ' + response.status));
      const blocks = E.parseBlocks(reply.text);
      if (!blocks.length) throw new Error('Claude answered with no text');
      const seconds = Math.max(1, Math.round((Date.now() - started) / 1000));
      if (view?.reply !== r) return 'closed';
      view.writing = null;
      if (blocks.length === 1) { addPills(r, blocks); say(r, 'One block, in ' + seconds + ' s: say what you want about it, then Send.'); }
      else { showPicker(r, blocks); say(r, 'Claude wrote ' + blocks.length + ' blocks in ' + seconds + ' s: check the ones you are replying to, then OK.'); }
      return 'written';
    } catch (e) {
      if (signal.aborted || e.name === 'AbortError' || e.userCanceled) { say(r, 'Stopped; your words are kept.'); return 'cancelled'; }
      say(r, 'Claude couldn’t write the blocks: ' + (e.message || 'unknown error') + ' · your words are kept.', true);
      return 'failed';
    } finally { if (view?.writing === controller) view.writing = null; release(); paint(); }
  }
  function showPicker(r, blocks) {
    const sheet = el('div', 'opc-note-picker'), list = el('div', 'opc-note-picker-list'), actions = el('div', 'opc-note-picker-actions');
    sheet.setAttribute('role', 'dialog'); sheet.setAttribute('aria-label', 'Claude’s blocks');
    const ticks = blocks.map(text => {
      const row = el('label', 'opc-note-block'), tick = el('input'), body = el('div', 'opc-note-block-text opc-note-md');
      tick.type = 'checkbox'; engine().drawBlock(body, text); row.append(tick, body); list.append(row);
      return tick;
    });
    const cancel = el('button', 'opc-note-button opc-note-picker-cancel', 'Cancel'), ok = el('button', 'opc-note-button opc-note-picker-ok', 'OK');
    cancel.type = ok.type = 'button';
    const count = () => { const n = ticks.filter(t => t.checked).length; ok.textContent = 'OK · ' + n + ' of ' + blocks.length; ok.disabled = !n; };
    for (const tick of ticks) tick.addEventListener('change', count);
    for (const b of [cancel, ok]) b.addEventListener('pointerdown', event => event.preventDefault());
    cancel.addEventListener('click', () => { closePicker(); say(r, 'The blocks were closed; your words are kept.'); });
    ok.addEventListener('click', () => { const chosen = blocks.filter((_, i) => ticks[i].checked); if (!chosen.length) return; closePicker(); addPills(r, chosen); say(r, 'One pill per block: tap a pill, say what you want about it, then Send.'); });
    actions.append(cancel, ok); sheet.append(el('p', 'opc-note-picker-head', 'What are you replying to? Check one or more.'), list, actions); count();
    view.picker = sheet; view.panel.append(sheet); paint();
  }
  function closePicker() { if (view?.picker) { view.picker.remove(); view.picker = null; paint(); } }
  // Chosen blocks become pills, each in the first colour no pill of this reply holds; the first new one takes the box.
  function addPills(r, blocks) {
    let first = null;
    for (const summary of blocks) {
      const used = new Set(r.pills.map(p => p.color)), color = palette().findIndex((_, i) => !used.has(i));
      const pill = { id: 'p' + Math.random().toString(36).slice(2, 10), summary, color: color < 0 ? 0 : color, ...blank() };
      r.pills.push(pill); first ||= pill;
    }
    r.instruction = blank(); r.active = first.id; put(r);
  }

  // ---- Send: the section each pill becomes, and one ordinary draft for them all.
  const quoted = text => String(text).trim().split('\n').map(line => line.trim() ? '> ' + line : '>').join('\n');
  // @beacon[
  //   id=opc-pane@replySection,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One pill as the Manager reads it: a universal header saying this replies to an earlier message and not the latest one, naming the turn (whose, when, in this conversation or which other one, how it began, its permanent item key), the block quoted as the summary of what is being replied to, then a User says heading with his words. Sections are joined by --- lines into one message. The selected Manager decides this conversation or another (host.target's session against the turn's own).,
  // ]
  function section(r, pill, target) {
    const t = r.turn, own = !!target?.session && t.session === target.session, when = clock(t.time);
    const who = t.who === 'user' ? 'my message' : own ? 'your reply' : 'the reply from ' + (t.speaker || 'the assistant');
    const where = own ? 'in this conversation' : 'in another conversation' + (t.title ? ', “' + t.title + '”' : '') + ' (session `' + t.session.replace(/^(claude|opencode):/, '') + '`)';
    const lines = ['**↩ REPLY TO AN EARLIER MESSAGE.** This answers ' + who + (when ? ' of ' + when : '') + ' ' + where + ', not your latest message.'];
    if (t.excerpt) lines.push('It began: “' + t.excerpt + '”');
    lines.push('Turn id: `' + r.key + '`', '', '**Summary of what I am replying to:**', '', quoted(pill.summary), '', '**User says:**', '', pill.text.trim());
    return lines.join('\n');
  }
  // @beacon[
  //   id=opc-pane@replySend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Send: the ticked pills with words (goes), one section each, joined by --- lines, handed to the page as ONE ordinary draft through its ordinary Send (host.send: drafts.stage, then phoneSend or send by id; journal, receipt, reconnect and steer unchanged, no second route). The sent pills vanish the moment that draft holds the message, so a refused Send leaves it on a chip with its stop mark; a pill still refining holds Send; host.send refusing keeps every pill and says why. The other pills stay; with none left the view closes and the reply is gone.,
  // ]
  function send(r) {
    const here = view?.reply === r, live = shownTarget(r); if (here && live !== r.instruction) live.text = view.box.value;
    const chosen = r.pills.filter(goes), host = config.host;
    if (!chosen.length) { say(r, 'Nothing to send yet: tap a pill and say what you want about it.'); return 'refused'; }
    if (chosen.some(p => jobs.has(p.id))) { say(r, 'A pill is still refining: Send once it is done (or Cancel it). Nothing was sent.'); return 'refused'; }
    const target = host?.target?.();
    if (!target) { say(r, 'Choose a Manager first; nothing was sent and your words are kept.', true); return 'refused'; }
    try { host.send(chosen.map(p => section(r, p, target)).join('\n\n---\n\n')); }
    catch (e) { say(r, 'Not sent: ' + (e.message || 'unknown error') + ' · your words are kept here.', true); return 'failed'; }
    r.pills = r.pills.filter(p => !chosen.includes(p));
    r.active = r.pills[0]?.id || null;
    if (!r.pills.length) { r.instruction = blank(); save(r); if (here) { view.box.value = ''; close(); } return 'sent'; }
    put(r); say(r, 'Sent ' + chosen.length + ' to ' + (target.name || 'the Manager') + '. The other pills wait here; ✕ keeps them.');
    return 'sent';
  }
  // RA&S: every ticked pill not yet refined as it stands is refined (After ---'s rule), then Send; any stop sends nothing.
  async function refineAndSend(r) {
    if (view.chain) { for (const job of view.chain) jobs.get(job)?.controller.abort(); return 'cancelled'; }
    const live = shownTarget(r); if (live !== r.instruction) live.text = view.box.value;
    const chosen = r.pills.filter(goes);
    if (!chosen.length) { say(r, 'Nothing to send yet: tap a pill and say what you want about it.'); return 'refused'; }
    const todo = chosen.filter(p => p.text !== p.refined), open = view, release = engine().holdAwake();
    open.chain = todo.map(p => p.id);
    try {
      const outcomes = await Promise.all(todo.map(p => refine(r, p, 'break')));
      if (outcomes.some(o => o !== 'applied')) { say(r, 'RA&S stopped: nothing was sent; your words are kept.', outcomes.includes('failed')); return 'stopped'; }
      return send(r);
    } finally { open.chain = null; release(); paint(); }
  }
  // RA&B: Refine the instruction (After ---'s rule), then Claude's blocks.
  async function refineAndBlocks(r) {
    if (jobs.has('i:' + r.key)) { jobs.get('i:' + r.key).controller.abort(); return 'cancelled'; }
    if (await refine(r, r.instruction, 'break') !== 'applied') return 'stopped';
    return view?.reply === r ? writeBlocks(r) : 'closed';
  }

  // ---- the window: one layer, one textarea, painted from the reply.
  function selectionOf() { const box = view.box; return document.activeElement === box || !view.selection ? { start: box.selectionStart, end: box.selectionEnd } : view.selection; }
  function put(r) { const kept = save(r); paint(); if (!kept) say(r, 'This device would not keep the reply: it is on this page only.', true); }
  function pick(r, id) {
    const before = shownTarget(r); before.text = view.box.value;
    r.active = id; save(r); paint();
    try { view.box.focus({ preventScroll: true }); } catch (_) { /* not focusable */ }
  }
  function paintPills(r) {
    const row = view.pills, seen = new Set();
    row.hidden = !r.pills.length;
    for (const pill of r.pills) {
      let chip = row.querySelector('[data-id="' + pill.id + '"]');
      if (!chip) {
        chip = el('button', 'dr-chip opc-reply-pill'); chip.type = 'button'; chip.dataset.id = pill.id; chip.append(el('span', 'dr-label'), el('span', 'dr-mark'));
        chip.addEventListener('pointerdown', event => event.preventDefault()); chip.addEventListener('click', () => pick(r, pill.id));
        row.insertBefore(chip, view.more);
      }
      seen.add(chip);
      const refining = jobs.has(pill.id), mark = refining ? 'refining' : goes(pill) ? 'goes' : '';
      chip.style.setProperty('--dr', palette()[pill.color % palette().length][1]);
      chip.setAttribute('aria-pressed', String(pill.id === r.active)); chip.dataset.mark = mark;
      chip.querySelector('.dr-label').textContent = globalThis.opcDrafts?.label?.(pill.summary) || pill.summary.slice(0, 40);
      chip.querySelector('.dr-mark').textContent = refining ? '⟳' : goes(pill) ? '✓' : '';
      chip.title = pill.summary.slice(0, 200);
    }
    for (const chip of [...row.querySelectorAll('.opc-reply-pill')]) if (!seen.has(chip)) chip.remove();
  }
  function paint() {
    if (!view) return;
    const r = view.reply, target = shownTarget(r), pill = target === r.instruction ? null : target, job = jobs.get(targetId(r, target)), writing = !!view.writing, sheet = !!view.picker;
    paintPills(r);
    view.turn.hidden = !!pill;
    view.card.hidden = !pill;
    if (view.shown !== target) {
      view.shown = target; view.box.value = target.text; view.selection = null;
      view.box.placeholder = pill ? 'What do you want to say about this?' : 'What are you replying to? A few words, or leave it blank for one block per topic.';
      try { view.box.setSelectionRange(target.text.length, target.text.length); } catch (_) { /* not focusable */ }
      view.box.scrollTop = view.box.scrollHeight;
      if (pill) engine().drawBlock(view.summary, pill.summary);
    }
    if (pill) {
      view.tick.checked = goes(pill); view.tick.disabled = !pill.text.trim();
      view.box.style.setProperty('--dr-box', palette()[pill.color % palette().length][1]); view.box.dataset.ring = 'true';
    } else delete view.box.dataset.ring;
    view.box.dataset.refining = String(!!job);
    for (const [button, mode, label] of [[view.refine, 'whole', 'Refine'], [view.after, 'break', 'After ---']]) {
      button.textContent = job?.mode === mode ? 'Cancel' : label;
      button.disabled = writing || sheet || (!!job && job.mode !== mode);
    }
    view.undo.hidden = !target.alt || !!job; view.undo.textContent = target.alt?.parked ? 'Use result' : target.alt?.kind === 'refined' ? 'Redo' : 'Undo';
    view.box.readOnly = writing;
    const count = r.pills.filter(goes).length, sends = !!pill;
    view.chainButton.textContent = sends ? (view.chain ? 'Cancel' : 'RA&S') : (jobs.has('i:' + r.key) ? 'Cancel' : 'RA&B');
    view.chainButton.disabled = writing || sheet || (sends && !count);
    view.go.textContent = sends ? 'Send' + (count ? ' · ' + count : '') : (writing ? 'Stop Claude' : '✍️ Blocks');
    view.go.disabled = sheet || (sends ? !count : !!job);
    view.more.disabled = !pill || writing || sheet;
  }
  // @beacon[
  //   id=opc-pane@opcReply.open,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the reply view on one turn ({star:{key,ref}, who, speaker, time, title, text}, the row's stamped star: no star needed in the store, none left): that turn's reply with its pills, else an empty one, so a turn can be replied to as often as he likes. The whole visible screen on the phone (configure sheet: the Edit Note window's layout, above the keyboard), a large panel over the whole editor page on the desktop; either way it covers the text box. The box takes focus inside the tap. ✕ or Escape close it keeping what is there (an empty reply leaves nothing behind); Ctrl/⌘+Enter is Blocks or Send, Alt+R Refine.,
  // ]
  function open({ star, who = 'assistant', speaker = '', time = null, title = '', text = '' } = {}) {
    if (typeof star?.key !== 'string' || !star.key.startsWith('item:') || !document.body || !globalThis.opcNoteEditor?.engine) return false;
    load();
    const session = star.key.slice(5, star.key.lastIndexOf('@'));
    let r = replies.get(star.key);
    if (!r) r = { schemaVersion: 1, key: star.key, ref: star.ref || null, turn: { who, speaker, time, title, session, excerpt: String(text).replace(/\s+/g, ' ').trim().slice(0, EXCERPT) }, instruction: blank(), pills: [], active: null, at: Date.now() };
    if (star.ref) r.ref = star.ref;
    if (typeof text === 'string' && text) texts.set(star.key, text);
    return show(r);
  }
  function show(r) {
    if (view) close();
    const layer = el('div', 'opc-note-editor opc-reply'), panel = el('div', 'opc-note-panel'), top = el('div', 'opc-note-top');
    layer.dataset.layout = config.sheet ? 'sheet' : 'panel'; layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', 'Reply');
    const button = (label, cls, tip) => { const b = el('button', 'opc-note-button ' + cls, label); b.type = 'button'; b.title = tip; b.addEventListener('pointerdown', event => event.preventDefault()); return b; };
    const shut = button('✕', 'opc-reply-close', 'Close: your words and pills stay on this device for a day or so');
    top.append(el('h2', 'opc-note-title', '↩ Replying to ' + turnName(r)), shut);
    const turn = el('p', 'opc-reply-turn', r.turn.excerpt + (r.turn.excerpt.length >= EXCERPT ? '…' : ''));
    const pills = el('div', 'dr-row opc-reply-pills'), more = el('button', 'dr-add', '＋'); more.type = 'button'; more.title = 'More blocks from this turn: back to the instruction box'; pills.append(more);
    more.addEventListener('pointerdown', event => event.preventDefault());
    const card = el('div', 'opc-reply-card'), cardHead = el('div', 'opc-reply-card-head'), tickRow = el('label', 'opc-reply-tick'), tick = el('input'), drop = button('Drop', 'opc-reply-drop', 'Drop this pill: its words go too');
    tick.type = 'checkbox'; tickRow.append(tick, ' goes with Send'); cardHead.append(tickRow, drop);
    const summary = el('div', 'opc-reply-summary opc-note-md'); card.append(cardHead, summary);
    const box = el('textarea', 'opc-note-text'); box.spellcheck = true; box.setAttribute('autocapitalize', 'sentences'); box.setAttribute('aria-label', 'Your words');
    const status = el('div', 'opc-note-status'); status.setAttribute('role', 'status');
    const actions = el('div', 'opc-note-actions'), tools = el('span', 'opc-note-tools'), end = el('span', 'opc-note-end');
    const refineButton = button('Refine', 'opc-note-refine', 'Clean up the selection, or the whole text, with your Refine settings; the turn and its conversation go as context');
    const afterButton = button('After ---', 'opc-note-after', 'Clean up only the part after the last --- line (or the selection)');
    const undoButton = button('Undo', 'opc-note-undo', 'Put back the text from before the last Refine'); undoButton.hidden = true;
    const chainButton = button('RA&B', 'opc-note-ras', 'One tap: Refine, then the next step (Blocks; on a pill, Send)'), go = button('✍️ Blocks', 'opc-note-save', 'Claude reads the turn and writes the blocks, on your subscription');
    tools.append(refineButton, afterButton, undoButton); end.append(chainButton, go); actions.append(tools, end);
    panel.append(top, turn, pills, card, box, status, actions); layer.append(panel);
    view = { reply: r, layer, panel, box, status, turn, pills, more, card, summary, tick, refine: refineButton, after: afterButton, undo: undoButton, chainButton, go, shown: null, selection: null, writing: null, picker: null, chain: null };
    const state = view, remember = () => { if (document.activeElement === box) state.selection = { start: box.selectionStart, end: box.selectionEnd }; };
    refineButton.addEventListener('click', () => void refine(r, shownTarget(r), 'whole'));
    afterButton.addEventListener('click', () => void refine(r, shownTarget(r), 'break'));
    undoButton.addEventListener('click', () => undo(r));
    shut.addEventListener('click', close);
    more.addEventListener('click', () => { if (more.disabled) return; const t = shownTarget(r); t.text = box.value; r.active = null; save(r); paint(); try { box.focus({ preventScroll: true }); } catch (_) { /* not focusable */ } });
    tick.addEventListener('change', () => { const p = shownTarget(r); if (p !== r.instruction) { p.ticked = tick.checked; put(r); } });
    drop.addEventListener('click', () => { const p = shownTarget(r); if (p === r.instruction || (p.text.trim() && !globalThis.confirm('Drop this pill and its words?'))) return; jobs.get(p.id)?.controller.abort(); r.pills = r.pills.filter(x => x !== p); r.active = r.pills[0]?.id || null; put(r); });
    chainButton.addEventListener('click', () => void (r.instruction === shownTarget(r) ? refineAndBlocks(r) : refineAndSend(r)));
    go.addEventListener('click', () => void (r.instruction === shownTarget(r) ? writeBlocks(r) : send(r)));
    box.addEventListener('input', () => { shownTarget(r).text = box.value; if (!save(r)) say(r, 'This device would not keep this text: it is on this page only.', true); paintPills(r); paint(); remember(); });
    for (const type of ['select', 'keyup', 'pointerup', 'focus']) box.addEventListener(type, remember);
    state.onSelection = remember; document.addEventListener('selectionchange', remember);
    state.onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); if (state.picker) closePicker(); else close(); }
      else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); event.stopPropagation(); go.click(); }
      else if (event.altKey && !event.ctrlKey && /^r$/i.test(event.key)) { event.preventDefault(); event.stopPropagation(); refineButton.click(); }
    };
    window.addEventListener('keydown', state.onKey, true);
    paint();
    document.body.classList.add('opc-note-open'); document.body.append(layer);
    try { box.focus({ preventScroll: true }); box.setSelectionRange(box.value.length, box.value.length); } catch (_) { /* not focusable yet */ }
    return true;
  }
  // Closes the view: a Refine carries on and lands in its pill, Claude's blocks stop, an empty reply leaves nothing.
  function close() {
    const open = view; if (!open) return false;
    const r = open.reply, target = shownTarget(r);
    target.text = open.box.value;
    open.writing?.abort();
    view = null;
    window.removeEventListener('keydown', open.onKey, true); document.removeEventListener('selectionchange', open.onSelection);
    open.layer.remove();
    if (!document.querySelector('.opc-note-editor')) document.body.classList.remove('opc-note-open');
    save(r);
    return true;
  }
  // The ↩ chips at the end of the draft row: one per reply left open, a tap brings it back.
  function paintShelf() {
    if (!shelfRow) return;
    for (const chip of [...shelfRow.querySelectorAll('.opc-reply-chip')]) chip.remove();
    for (const r of [...replies.values()].sort((a, b) => b.at - a.at)) {
      const chip = el('button', 'dr-chip opc-reply-chip'), n = r.pills.length;
      chip.type = 'button'; chip.title = 'Unsent reply to ' + turnName(r) + (n ? ' · ' + n + (n === 1 ? ' pill' : ' pills') : '');
      chip.append(el('span', 'dr-label', '↩ ' + (n ? n + ' · ' : '') + r.turn.excerpt.slice(0, 24)));
      chip.addEventListener('click', () => show(r)); shelfRow.append(chip);
    }
  }
  globalThis.opcReply = Object.freeze({
    open, close, isOpen: () => !!view,
    // The page's layout, its Refine-key hint, its storage prefix and its host: target() → {session, name} of the selected Manager (or null);
    // send(text) stages one ordinary draft and sends it by the page's ordinary Send, throwing while nothing was staged.
    configure({ sheet, setup, prefix, host } = {}) {
      if (typeof sheet === 'boolean') config.sheet = sheet; if (typeof setup === 'string' && setup) config.setup = setup;
      if (typeof prefix === 'string' && prefix) { config.prefix = prefix; loaded = false; } if (host) config.host = host;
      load(); paintShelf();
    },
    shelf(row) { shelfRow = row; load(); paintShelf(); },
    // Whether this turn has a reply waiting (its ↩ is lit); fn hears every change, answers its unsubscribe.
    waiting: key => { load(); return replies.has(key); },
    subscribe(fn) { if (typeof fn !== 'function') return () => {}; listeners.add(fn); return () => listeners.delete(fn); },
    // For checks.
    reply: key => replies.get(key) || null, keys: () => [...replies.keys()], request: () => view?.lastRequest ?? null, writeRequest: () => view?.lastWrite ?? null,
    text: () => view?.box.value ?? null, section, collect, GC_AGE, GC_COUNT,
  });
})();
