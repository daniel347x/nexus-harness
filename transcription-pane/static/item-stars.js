// ☆ item favorites in the browser: the painter, the ★ list, the menus, notes and the reader. State, order and the
// refresh cadence come from opcMarks.kind('item-favorites') — the one marks client. /api/item-stars stays the alias
// for a saved body, Show and note-context. Interface: opcItemStars.available (writes usable: not an older server),
// isStarred(key), set(star, on), subscribe(fn), refresh(). Pages pass a row's or call's server-stamped star {key, ref}
// and never build or parse a key. A 404 (an older pane server) hides every ☆ for good. One tap, no confirmation; a
// failed save rolls the ★ back and says why. The list is known only after a read succeeds; a cold failure says unavailable.
// It also draws the ★ Starred list (openList) in both pages' ★ Starred pane, an unstarred item that still carries a note
// included (its 📝 group), every entry with its ⋯ menu (the phone: press and hold); each page supplies its own read-only
// reveal and says which conversation is on screen. The same ⋯ menu (entryMenu, menuControls, the actions' one handler
// each) is on every conversation entry and rounds-list row (itemMenu), for that row's item. A note
// (noteOf) belongs to a starred or an unstarred (retained) item alike, and is edited in the Edit Note window (editNote);
// noteLine shows it on the item's own row or tool bar in the conversation, and noteButton's 📝 beside a starred item's ★
// opens the window while it has none yet, both under the page's reading guard (holdReading). Every note shown whole renders
// as Markdown (renderNote); the window's Refine reads the item's own conversation (its context: the note-context route).
// Where the page also loads item-tags.js (opcItemTags: the item-tags marks kind), the list carries its tags: a filter bar
// under the head, each tagged row's chips and a 🏷 Tags action in every entry menu; without it the list is as it was.
(function () {
  'use strict';
  const meta = () => (typeof globalThis.opcAppMetadata?.get === 'function' ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata);
  const ROUTE = '/api/item-stars', NOTE_LINE = 'opc-item-note';
  const tagging = () => globalThis.opcItemTags || null;
  // The saved excerpt keeps the message's start verbatim, including its Desk stamp. Reuse the conversation parser.
  const deskEntries = entry => entry?.kind !== 'call' && entry?.role === 'user' ?
    globalThis.opcMessageMarkdown?.deskMessageEntries?.(entry.excerpt || '') || [] : [];
  const stars = new Map(), retainedNotes = new Map(), listeners = new Set(), buttons = new Set(), lines = new Set();
  const retainedNoted = new Map();  // unstarred entries that carry a note, whole (the reply's retainedNoted): the ★ list's 📝 group
  const lineOf = new WeakMap(), noteRenders = new Map();  // noteRenders: a note's text → its rendered nodes (renderNote)
  const menuOf = new WeakSet();  // the ⋯ of a conversation entry or rounds row (itemMenu), painted by paint as its ☆ is
  let contextOf = null, guard = null, notifier = null;
  let retainedKnown = false;  // an older pane server sends no retainedNotes: an unstarred entry then keeps the note it had
  function marksKind() {
    if (!globalThis.opcMarks?.kind) throw new Error('marks client missing');
    return globalThis.opcMarks.kind('item-favorites');
  }
  function writesUsable() {
    try { return marksKind().writesUsable(); } catch (_) { return false; }
  }
  function listKnown() {
    try { return marksKind().listKnown(); } catch (_) { return false; }
  }

  function validStar(star) { return !!star && typeof star.key === 'string' && star.key.startsWith('item:'); }
  function emit(keys) {
    if (!keys.size) return;
    paintAll();
    if (list) {
      invalidateBodies(keys);
      paintList(false, keys, true);
    }
    for (const fn of [...listeners]) { try { fn(new Set(keys)); } catch (e) { console.error('item stars listener', e); } }
  }
  async function call(url, init) {
    const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', ...init});
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = {error: 'unreadable reply'}; }
    if (!response.ok) { const e = new Error(data.error || 'HTTP ' + response.status); e.status = response.status; e.code = data.status; e.data = data; throw e; }
    return data;
  }
  function viewOf(entry) {
    if (!entry || typeof entry !== 'object') return null;
    const copy = {...entry};
    delete copy.starred;
    return copy;
  }
  // The painter's maps, copied from the marks kind. The kind owns order; this only paints.
  function pull() {
    let kind;
    try { kind = marksKind(); } catch (_) { return new Set(); }
    const changed = new Set();
    if (kind.gone()) {
      for (const key of [...stars.keys(), ...retainedNotes.keys(), ...retainedNoted.keys()]) changed.add(key);
      stars.clear(); retainedNotes.clear(); retainedNoted.clear();
      paintAll();
      return changed;
    }
    retainedKnown = true;
    const entries = kind.entries() || {};
    const meta = kind.meta() || {};
    const extraNotes = meta.retainedNotes && typeof meta.retainedNotes === 'object' ? meta.retainedNotes : {};
    const extraNoted = meta.retainedNoted && typeof meta.retainedNoted === 'object' ? meta.retainedNoted : {};
    const nextStars = new Map(), nextNotes = new Map(), nextNoted = new Map();
    for (const [key, entry] of Object.entries(entries)) {
      if (entry && entry.starred === false) {
        if (typeof entry.note === 'string' && entry.note) {
          nextNotes.set(key, entry.note);
          nextNoted.set(key, viewOf(entry));
        }
      } else if (entry) nextStars.set(key, viewOf(entry));
    }
    for (const [key, note] of Object.entries(extraNotes)) {
      if ((nextStars.has(key) && !nextStars.get(key).pending) || typeof note !== 'string' || !note) continue;
      nextNotes.set(key, note);
      if (extraNoted[key] && !nextNoted.has(key)) nextNoted.set(key, viewOf(extraNoted[key]));
    }
    for (const key of new Set([...stars.keys(), ...nextStars.keys(), ...retainedNotes.keys(), ...nextNotes.keys(), ...retainedNoted.keys(), ...nextNoted.keys()])) {
      const star = nextStars.get(key), noted = nextNoted.get(key), note = nextNotes.has(key) ? nextNotes.get(key) : null;
      if (JSON.stringify(stars.get(key) ?? null) !== JSON.stringify(star ?? null)) { if (star) stars.set(key, star); else stars.delete(key); changed.add(key); }
      if ((retainedNotes.get(key) ?? null) !== note) { if (note) retainedNotes.set(key, note); else retainedNotes.delete(key); changed.add(key); }
      if (JSON.stringify(retainedNoted.get(key) ?? null) !== JSON.stringify(noted ?? null)) { if (noted) retainedNoted.set(key, noted); else retainedNoted.delete(key); changed.add(key); }
    }
    return changed;
  }
  // An item's note, starred or not ('' for none); fallback is what an unstarred entry had when an older server sends no
  // retained notes.
  function noteOf(key, fallback = '') {
    const entry = stars.get(key);
    // Restore-only carries the retained note in its optimistic projection. A fresh capture has no note yet.
    if (entry && (!entry.pending || typeof entry.note === 'string')) return typeof entry.note === 'string' ? entry.note : '';
    if (retainedNotes.has(key)) return retainedNotes.get(key);
    return retainedKnown ? '' : (typeof fallback === 'string' ? fallback : '');
  }
  function refresh() {
    return marksKind().refresh().then(result => { paintListStatus(); return result; });
  }
  function isStarred(key) { return typeof key === 'string' && stars.has(key); }
  // Every item that carries a note, starred or not, as {key, time} (the item's own time where its entry has one): the
  // pill's notes badge counts its conversation's from this (seen-latest.js noted). Memory only, no request.
  function noted() {
    const out = [];
    for (const key of new Set([...stars.keys(), ...retainedNotes.keys()])) {
      if (!noteOf(key)) continue;
      const time = (stars.get(key) || retainedNoted.get(key))?.time;
      out.push({key, time: Number.isFinite(time) ? time : null});
    }
    return out;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.set,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Thin delegate of the ☆ press to opcMarks.kind('item-favorites').set. The marks client orders the write and paints the optimistic entry; this only builds the item command (capture, restore-only Star again, unstar, combined note deletion) and the short note. A press is refused only when the kind is gone. No queue of its own. Success is silent; a failure goes to the host's status line (setNotifier).,
  // ]
  function set(star, on, {deleteNote = false} = {}) {
    if (!validStar(star) || typeof on !== 'boolean' || !writesUsable()) return Promise.resolve(false);
    const key = star.key, clearNote = !on && deleteNote;
    if (isStarred(key) === on && (!clearNote || !noteOf(key))) return Promise.resolve(true);
    const fresh = on && typeof star.ref === 'string';
    const label = fresh && contextOf ? safeLabel(contextOf()) : null;
    const value = on
      ? {starred: true, ...(fresh ? {ref: star.ref} : {}), ...(label ? {label} : {})}
      : {starred: false, ...(clearNote ? {note: ''} : {})};
    return marksKind().set(key, value).then(ok => {
      // Success is silent (Dan, 2026-11-21): the ☆/★ itself and the note's presence are the feedback.
      if (!ok) report((clearNote ? 'Remove star and delete note not confirmed: ' : on ? 'Star not saved: ' : 'Unstar not saved: ') + (marksKind().error() || 'unknown error'));
      return !!ok;
    });
  }
  function subscribe(fn) {
    if (typeof fn !== 'function') return () => {};
    listeners.add(fn);
    return () => { listeners.delete(fn); };
  }
  function safeLabel(value) {
    if (!value || typeof value !== 'object') return null;
    const out = {};
    for (const [name, limit] of [['title', 400], ['role', 40], ['program', 6], ['managerSession', 80]]) {
      const v = value[name];
      if (typeof v === 'string' && v.trim() && v.length <= limit) out[name] = v;
    }
    if (out.program && !/^[A-Z0-9]{6}$/.test(out.program)) delete out.program;
    return Object.keys(out).length ? out : null;
  }
  // ---- A's own: the ☆ painter, the ★ list's reads and the note
  // A row's ☆, or its ⋯ (itemMenu: shown while the row has a settled stamped star, as the ☆; its menu is built as it opens).
  function paint(node, star) {
    const ok = api.available && validStar(star), on = ok && isStarred(star.key);
    node.hidden = !ok;
    if (menuOf.has(node)) return;
    const glyph = on ? '★' : '☆';
    if (node.textContent !== glyph) node.textContent = glyph;
    node.setAttribute('aria-pressed', String(on));
    node.classList.toggle('opc-starred', on);
    const title = on ? 'Starred: tap to unstar (the saved copy stays in the ★ list’s history)' : 'Star this: one tap saves it whole in the ★ Starred list';
    if (node.title !== title) { node.title = title; node.setAttribute('aria-label', title); }
  }
  function paintAll() {
    for (const entry of [...buttons]) {
      if (!entry.node.isConnected && entry.seen) { buttons.delete(entry); continue; }
      if (entry.node.isConnected) entry.seen = true;
      paint(entry.node, entry.star());
    }
    paintLines();
  }
  // ---- a note on its item's own row or tool bar in the conversation (noteLine), shown only while it has one, and the 📝
  // beside a starred item's ★ while it has none yet (noteButton). One registry (lines) holds both: each entry answers what
  // it should show now (want) and paints it (show).
  function lineNote(entry) { const star = entry.star(); return api.available && validStar(star) ? noteOf(star.key) : ''; }
  // @beacon[
  //   id=opc-pane@opcItemStars.renderNote,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Renders Markdown with dictated line breaks and safe links for conversation notes, session notes and visible ★ list notes. A small clone cache evicts one older template at a time and never invalidates a mounted note. A node already drawing that source stays untouched; without the renderer it shows exact text. The ★ list offers exact text before the viewport asks for Markdown.,
  // ]
  function renderNote(node, text) {
    const source = String(text ?? ''), doc = node.ownerDocument, md = globalThis.opcMessageMarkdown;
    node.classList.add('opc-note-md');
    if (node._noteSource === source) return node;
    node._noteSource = source;
    if (!md?.render) { node.textContent = source; node.dataset.rendering = 'text'; return node; }
    let made = noteRenders.get(source);
    if (!made || made.ownerDocument !== doc) {
      made = doc.createElement('div'); md.render(made, source, true, {breaks: true});
      if (noteRenders.size >= 200) noteRenders.delete(noteRenders.keys().next().value);
      noteRenders.set(source, made);
    }
    node.replaceChildren(...[...made.childNodes].map(child => child.cloneNode(true)));
    node.dataset.rendering = made.dataset.rendering;
    if (made.title) node.title = made.title; else node.removeAttribute('title');
    return node;
  }
  // A link in a note line opens in a new tab, as the renderer marks it; the click's own default stays held, so the press
  // never reaches what the line sits in (a phone tool bar's summary would open or close). True when it was a link.
  function openNoteLink(event) {
    const link = event.target?.closest?.('a[href]');
    if (!link || !event.currentTarget?.contains?.(link)) return false;
    (link.ownerDocument.defaultView || globalThis).open(link.href, '_blank', 'noopener,noreferrer');
    return true;
  }
  function versionsOf(key) {
    try { return globalThis.opcNoteEditor?.versionLabel?.(globalThis.opcNoteEditor.versionState?.(key)) || ''; } catch (_) { return ''; }
  }
  function paintLine(entry, note = lineNote(entry)) {
    const versions = versionsOf(entry.star()?.key);
    if (entry.value === note && entry.versionsLabel === versions) return;
    entry.value = note; entry.versionsLabel = versions;
    if ((note || versions) && !entry.text) {  // built on its first note or kept versions: a row with neither is one hidden element
      entry.text = document.createElement('div'); entry.text.className = 'opc-item-note-text';
      const edit = document.createElement('button'); edit.type = 'button'; edit.className = 'opc-item-note-edit';
      edit.title = 'Edit this note (the Edit Note window)'; edit.setAttribute('aria-label', 'Edit note');
      edit.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); editFrom(entry); });
      entry.versions = document.createElement('button'); entry.versions.type = 'button'; entry.versions.className = 'opc-note-versions-btn';
      entry.versions.title = 'Exact kept versions of this note';
      entry.versions.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); editFrom(entry); });
      entry.node.append(entry.text, entry.versions, edit);
    }
    if (entry.text) {
      if (note) { entry.text.hidden = false; renderNote(entry.text, note); }  // whole, as Markdown; never invented words
      else { entry.text.hidden = true; entry.text.textContent = ''; }
    }
    if (entry.versions) { entry.versions.hidden = !versions; entry.versions.textContent = versions; }
    if (versions && !note) entry.node.dataset.versionsOnly = 'true'; else delete entry.node.dataset.versionsOnly;
    entry.node.hidden = !note && !versions;
  }
  // 📝 is offered on a starred item (a star still being saved included) with no note yet, where the page has the window;
  // also on an item whose first note is on its way (an RA&S in the background), so its row has a place to be outlined.
  function addWanted(entry) {
    const star = entry.star();
    return api.available && validStar(star) && !noteOf(star.key) && !!noteEditor() && (isStarred(star.key) || !!noteStatus(star.key));
  }
  // ---- a note on its way: while an RA&S refines and saves an item's note in the background, the Edit Note window's status
  // for its key ('pending', then 'done' briefly) is painted as data-note-pending on that item's note line or 📝 (markOf,
  // paintMark: every registry paint) and its ★ list entry (listItem), styled by note-editor.css. The window may be the
  // page around this frame's (noteEditor); its changes repaint here through one subscription, dropped as this page goes.
  let watched = null, unwatch = null, versionsWatched = null, unwatchVersions = null;
  function watchEditor(editor) {
    if (!editor?.subscribe || editor === watched) return;
    try { unwatch?.(); } catch (_) { /* the previous window's page is gone */ }
    watched = editor; unwatch = editor.subscribe(key => { paintLines(); if (list && typeof key === 'string') paintList(false, [key]); });
    if (editor.subscribeVersions && editor !== versionsWatched) {
      try { unwatchVersions?.(); } catch (_) { /* the previous window's page is gone */ }
      versionsWatched = editor; unwatchVersions = editor.subscribeVersions(() => paintLines());
    }
  }
  if (typeof addEventListener === 'function') addEventListener('pagehide', () => { try { unwatch?.(); } catch (_) { /* gone */ } watched = unwatch = null; });
  function noteStatus(key) {
    const editor = noteEditor();
    watchEditor(editor);
    try { return typeof key === 'string' && editor?.status ? String(editor.status(key) || '') : ''; } catch (_) { return ''; }
  }
  function markOf(entry) { const star = entry.star(); return api.available && validStar(star) ? noteStatus(star.key) : ''; }
  function paintMark(entry, mark = markOf(entry)) {
    entry.mark = mark;
    if (mark) entry.node.dataset.notePending = mark; else delete entry.node.dataset.notePending;
  }
  function paintAdd(entry, on = addWanted(entry)) {
    if (entry.value === on) return;
    entry.value = on; entry.node.hidden = !on;
  }
  // The Edit Note window for a row's item: titled from the index's entry, else (a retained call, a star still being
  // saved) from the row's own hint.
  function editFrom(entry) {
    const star = entry.star(), held = validStar(star) ? stars.get(star.key) : null;
    if (validStar(star)) editNote(star.key, held && !held.pending ? held : describe(entry), entry.afterSave, {ref: star.ref, text: entry.hint?.()?.text});
  }
  // An item the index does not hold (never starred, a star still being saved, a retained call): the row's own hint
  // ({kind, role, text, time} for a message, {kind, tool, status, time, excerpt} for a call) with this conversation's
  // display hints, its conversation (the key's session part) and the start of its text: what titles the Edit Note window,
  // and what the ⋯ menu's Copy and ↩ Reply say of it (itemControls).
  function describe(entry) {
    const hint = entry.hint?.() || {}, label = hint.label || (contextOf ? safeLabel(contextOf()) : null), key = entry.star?.()?.key;
    const said = String(hint.excerpt ?? hint.text ?? '').replace(/\s+/g, ' ').trim();
    return {...hint, ...(label ? {label} : {}), ...(typeof key === 'string' ? {session: key.slice(5, key.indexOf('@'))} : {}),
      ...(said ? {excerpt: said.length > 240 ? said.slice(0, 239) + '…' : said} : {})};
  }
  // Every registered line or 📝 whose state changed, all at once under the page's reading guard; one whose row left the
  // page drops out of the registry here, as the ☆ buttons do.
  function paintLines() {
    const changes = [];
    for (const entry of [...lines]) {
      if (!entry.node.isConnected && entry.seen) { lines.delete(entry); continue; }
      if (entry.node.isConnected) entry.seen = true;
      const value = entry.want(), mark = markOf(entry);
      if (value !== entry.value || mark !== entry.mark) changes.push([entry, value, mark]);
    }
    if (!changes.length) return;
    let done = false;
    const apply = () => { if (done) return; done = true; for (const [entry, value, mark] of changes) { entry.show(value); paintMark(entry, mark); } };
    try { if (changes.some(([entry]) => entry.node.isConnected)) keepReading(apply); } catch (e) { console.error('item note lines', e); }
    apply();
  }
  // A note line appearing, changing or leaving moves only what is below the line being read: a conversation that follows
  // its newest message is pinned there again (guard.pin), otherwise the innermost block at the top of the conversation's
  // scroller stays where it was (whole pixels: WebKit drops a scroll position's fraction; no write when nothing moved).
  function keepReading(apply) {
    const box = guard?.scroller?.();
    if (!box?.isConnected) return apply();
    if (guard.following?.()) { apply(); guard.pin?.(); return; }
    const top = box.getBoundingClientRect().top;
    let at = null;
    for (let node = box, depth = 0; node && depth < 12; depth++) {
      node = [...node.children].find(child => {
        if (child.classList.contains(NOTE_LINE)) return false;
        const r = child.getBoundingClientRect(); return r.height > 0 && r.bottom > top;
      });
      if (node) at = node;
    }
    const y = at?.getBoundingClientRect().top;
    apply();
    if (!at?.isConnected) return;
    const move = Math.round(at.getBoundingClientRect().top - y);
    if (move) box.scrollTop += move;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.noteLine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A conversation row's or tool bar's note line beside button(star), in one registry with noteButton's 📝: yellow, whole, rendered as Markdown (renderNote: its line breaks kept), shown while noteOf(key) is non-empty. An empty current note stays hidden and is never invented; a quiet actual versions count can show alone when a read has one. ✎ opens editNote. Optional afterSave belongs to this line alone. Each store or versions change repaints by key. A click never reaches what the line sits in. While an RA&S runs the line carries data-note-pending.,
  // ]
  function noteLine(star, hint = null, className = '', afterSave = null) {
    const node = document.createElement('div'), entry = {node, star, hint, afterSave, seen: false, value: null, text: null};
    node.className = NOTE_LINE + (className ? ' ' + className : ''); node.hidden = true;
    node.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); openNoteLink(event); });
    entry.want = () => lineNote(entry); entry.show = note => paintLine(entry, note);
    return register(entry);
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.noteButton,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The conversation's way to start a note: a 📝 the page places just before a row's or tool bar's ★ (so the ★ never moves), shown only while that item is starred (a star still being saved included) and has no note yet, and where the page has the Edit Note window. One tap opens it (editNote, titled as the ★ list's Note titles it; for a star still being saved, from the row's hint {kind, tool, status | role}); Save waits for that star to land, then the note line appears and the 📝 leaves. Optional afterSave belongs to this button alone (readWhole closes its own reader after a successful Save); ordinary conversation and rounds-row buttons have none. Shares noteLine's registry, so a ☆ tap shows it at once, every store change repaints it by its key, and every change applies under holdReading; paintNote repaints it with its row. Its tap never reaches what it sits in (a phone tool bar never opens or closes). A ☆ tap still only toggles the star. While an item's first note is on its way (an RA&S in the background) it shows outlined (data-note-pending, as noteLine), also on an unstarred item, until the note line takes its place.,
  // ]
  function noteButton(star, hint = null, className = 'opc-item-note-add', afterSave = null) {
    const node = document.createElement('button'), entry = {node, star, hint, afterSave, seen: false, value: null, add: true};
    node.type = 'button'; node.className = className; node.hidden = true; node.textContent = '📝';
    node.title = 'Add a note: why this matters, for later (the Edit Note window)'; node.setAttribute('aria-label', 'Add a note');
    node.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); editFrom(entry); });
    entry.want = () => addWanted(entry); entry.show = on => paintAdd(entry, on);
    return register(entry);
  }
  // A note line or 📝 joins the registry, painted once as its row is built (nothing on the page moves yet). Pages mount a
  // row in the same task that builds it: once on the page, a row that leaves it before the next store change still drops
  // out then.
  function register(entry) {
    lines.add(entry); lineOf.set(entry.node, entry); entry.show(entry.want()); paintMark(entry);
    queueMicrotask(() => { if (entry.node.isConnected) entry.seen = true; });
    return entry.node;
  }
  // One line or 📝 repainted with its row (a row that gains its star, a row put back on the page): its own render keeps
  // the reading position, and it rejoins the registry if it had dropped out.
  function paintNote(node) {
    const entry = lineOf.get(node);
    if (!entry) return;
    if (!lines.has(entry)) { entry.seen = false; lines.add(entry); }
    if (node.isConnected) entry.seen = true;
    entry.show(entry.want()); paintMark(entry);
  }
  // The page's reading guard for its note lines: scroller() is the conversation's scrolling box, following() says it is
  // pinned to its newest message, pin() pins it there again. One per page (one conversation on screen).
  function holdReading(next) { guard = next && typeof next.scroller === 'function' ? next : null; }
  // A ☆ toggle for one row or call: `star` answers its current stamped star (rows repaint and refs refresh). The tap
  // never reaches what it sits in (a tool bar's open/close, a row's press), and it is never disabled or delayed.
  function button(star, className = 'opc-star') {
    const node = document.createElement('button'), entry = {node, star, seen: false};
    node.type = 'button'; node.className = className; node.hidden = true;
    node.addEventListener('click', event => {
      event.preventDefault(); event.stopPropagation();
      const current = star();
      if (validStar(current)) void set(current, !isStarred(current.key));
    });
    buttons.add(entry); paint(node, star());
    return node;
  }
  // A failure line for the host page's own status surface (Dan, 2026-11-21: no floating star toast anywhere). The host
  // wires setNotifier to its status line — /m's notice() into Status messages and the red ⋯, the sessions frame's
  // notice() under the list — so an error is kept where it covers nothing. Without a notifier the console keeps it.
  function report(text) {
    if (typeof notifier === 'function') { try { notifier(text, true); return; } catch (_) { /* the host's line, never ours */ } }
    try { console.warn('item-stars: ' + text); } catch (_) { /* no console */ }
  }
  function setNotifier(fn) { notifier = typeof fn === 'function' ? fn : null; }
  // Saves a starred or an unstarred (retained) item's note, multi-line ('' clears it), after every earlier write of that
  // key from this page (a star still being saved, an earlier note: the marks client's chain), so the newest lands last.
  function noteId() {
    try { if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID(); } catch (_) { /* no UUID */ }
    return 'op-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
  }
  // A string call is the public compatibility name: it forwards the store's current note as base and a fresh id.
  // A capture from the editor is forwarded as given. Neither posts legacy {note} without that base.
  function noteCapture(key, textOrCapture) {
    if (textOrCapture && typeof textOrCapture === 'object' && typeof textOrCapture.text === 'string') return textOrCapture;
    return {text: String(textOrCapture ?? ''), base: noteOf(key), operationId: noteId(), retry: false};
  }
  function noteBody(capture) {
    const body = {text: String(capture.text ?? '')};
    if (typeof capture.base === 'string') body.base = capture.base;
    if (typeof capture.operationId === 'string' && capture.operationId) body.operationId = capture.operationId;
    if (capture.retry === true) body.retry = true;
    if (Array.isArray(capture.parts) && capture.parts.length) body.parts = capture.parts;
    return body;
  }
  function saveNote(key, textOrCapture) {
    if (typeof key !== 'string' || !key.startsWith('item:') || !writesUsable()) return Promise.resolve(false);
    const capture = noteCapture(key, textOrCapture);
    return marksKind().set(key, noteBody(capture)).then(ok => {
      const result = marksKind().noteResult()?.[key] || null;
      if (result?.keptVersionId || result?.outcome === 'keptBoth' || result?.outcome === 'merged') {
        globalThis.opcNoteEditor?.noteAvailability?.(key);
        void globalThis.opcNoteEditor?.loadVersions?.(key);
      }
      if (!ok) {
        const error = new Error(marksKind().error() || 'not saved');
        error.received = marksKind().received();
        throw error;
      }
      return result || true;
    });
  }
  async function note(key, text) {
    try { return await saveNote(key, text); } catch (e) { report('Note not saved: ' + e.message); return false; }
  }
  // The Edit Note window (note-editor.js): the page around this frame's first, because it has the whole window to lay out in (the desktop's
  // sessions frame, as the reply view; the phone's Programs frame), else this page's own.
  function noteEditor() {
    try { if (globalThis.parent !== globalThis && globalThis.parent?.opcNoteEditor?.open) return globalThis.parent.opcNoteEditor; } catch (_) { /* another origin */ }
    return globalThis.opcNoteEditor?.open ? globalThis.opcNoteEditor : null;
  }
  // The reply view (reply.js): beside the text box, so this page's or the page around it; null where there is none.
  function replyView() {
    if (globalThis.opcReply?.open) return globalThis.opcReply;
    try { return globalThis.parent !== globalThis && globalThis.parent?.opcReply?.open ? globalThis.parent.opcReply : null; } catch (_) { return null; }
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.editNote,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the Edit Note window on one item note and registers that key's on-demand versions read. Save forwards the editor's capture (base, operation id, retry) through saveNote; a string compatibility call still adapts the store's current note as base. The list and note lines repaint from the store reply, which is the coherent current, not the submitted text when they differ. afterSave is the window's own and runs on that operation's acknowledgement, not when a background RA&S merely closes. Cancel, Escape and a failed save never run it. False where the page has no editor or no item store.,
  // ]
  function editNote(key, entry = null, afterSave = null, message = null) {
    const editor = noteEditor();
    if (!editor || !api.available || typeof key !== 'string' || !key.startsWith('item:')) return false;
    const e = entry || stars.get(key) || {};
    watchEditor(editor);
    editor.registerVersions?.(key, () => call(ROUTE + '?' + new URLSearchParams({key, versions: '1'})));
    return editor.open({title: '📝 Note · ' + what(e), subtitle: place(e), text: noteOf(key, e.note), key, context: {item: key, ...(e.kind === 'call' ? {call: true} : {})},
      message: {excerpt: e.excerpt, ...message}, save: (text, capture) => saveNote(key, capture || text), afterSave,
      versions: () => call(ROUTE + '?' + new URLSearchParams({key, versions: '1'}))});
  }
  function body(key) { return call(ROUTE + '?' + new URLSearchParams({key})); }
  function resolve(key, reader = null) {
    return call(ROUTE + '/resolve?' + new URLSearchParams({key, ...(reader ? {reader: JSON.stringify(reader)} : {})}));
  }
  function entries() { return new Map([...stars].filter(([, entry]) => !entry.pending)); }
  // ---- the ★ Starred list (A's): one renderer for the desktop's ★ Starred pane and the phone's ★ view, mounted once and
  // left mounted. The page gives the host element, where its conversation is (here() → {session, program}) and its
  // read-only reveal (show); the list reads the index only (a saved copy once an entry is opened), never pages through
  // Programs.
  const SCOPES = [['conversation', 'This conversation'], ['program', 'This program'], ['all', 'All']];
  // Independent switches: list.kinds is 'both', 'starred', 'noted' or 'none' (both off).
  const KINDS = [['starred', '★ Starred', 'Show starred items. With 📝 Noted off, only these'], ['noted', '📝 Noted', 'Show items with a note, starred or not. With ★ Starred off, only these']];
  // Which scope, kinds and sort the pane shows, per device (display preferences, like the pane toggles).
  const LIST_KEY = 'pane_stars_list_v1';
  const SAVED = {partial: 'Saved while it ran: its output (or input) was not final yet.', preview: 'Archived: only its one-line preview was kept.',
    oversize: 'Too large to save whole: what the reader allowed is kept.'};
  // An opened entry's reader: the phone tool view's three states for a call, Rendered / Source for a message.
  const MODES = {call: [['readable', 'Readable', 'Readable text: multiline JSON string values as documents, Markdown-looking text rendered (each block has Rendered / Source). Copy is unchanged.'],
    ['pretty', 'Pretty', 'Pretty JSON: the exact JSON tokens, indented. Copy is unchanged.'], ['raw', 'Raw', 'The exact saved text']],
  message: [['rendered', 'Rendered', 'As the conversation shows it: Markdown rendered (display only). Copy is unchanged.'], ['source', 'Source', 'The exact saved text']]};
  const MARKDOWN_LIMIT = 1024 * 1024;  // a message rendered whole stays within tool-reading.js's Markdown bound
  const readerBoxes = new WeakMap();
  const maker = doc => (tag, text, cls) => { const n = doc.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
  // list: the open ★ list; bigView: the open large reader (⤢ Expand over the list, or a whole message read on its own:
  // readWhole); wholeReading: a whole read's reader choices by key, kept while the page lives (the list keeps its own).
  let list = null, bigView = null;
  const wholeReading = new Map();
  // Reuse the same locale formats across a cold list instead of constructing them for each timestamp.
  const clockFormats = new Map();
  function formatClock(date, options) {
    const key = JSON.stringify(options);
    if (!clockFormats.has(key)) clockFormats.set(key, new Intl.DateTimeFormat(undefined, options));
    return clockFormats.get(key).format(date);
  }
  function clock(seconds, withDate = false) {
    if (!Number.isFinite(seconds)) return '';
    const date = new Date(seconds * 1000), today = new Date().toDateString() === date.toDateString();
    if (!Number.isFinite(date.getTime())) return '';
    return formatClock(date, today && !withDate ? {hour: 'numeric', minute: '2-digit'} :
      {month: 'short', day: 'numeric', ...(withDate && date.getFullYear() !== new Date().getFullYear() ? {year: 'numeric'} : {}), hour: 'numeric', minute: '2-digit'});
  }
  // The list always identifies the item's conversation time, even in Noted-only. Missing there: the known star time,
  // explicitly labelled, never a guessed note-creation/edit time (the store has only the note's last-change stamp).
  function entryWhen(entry, el) {
    const conversation = clock(entry.time, true), starred = clock(entry.pinned_at, true);
    const when = el('span', undefined, 'opc-stars-when'), basis = conversation ? (entry.kind === 'call' ? 'called' : 'sent') : starred ? 'starred' : 'time unknown';
    // The phone needs the conversation's identity as well: numeric date + 24-hour time keeps every part on one line.
    const seconds = conversation ? entry.time : entry.pinned_at, date = new Date(seconds * 1000);
    const compact = conversation || starred ? formatClock(date, {month: 'numeric', day: 'numeric',
      ...(date.getFullYear() !== new Date().getFullYear() ? {year: '2-digit'} : {})}) + ' ' +
      formatClock(date, {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}) : '—';
    when.append(el('span', conversation || starred || '—', 'opc-stars-date'), el('span', compact, 'opc-stars-date-short'), el('span', ' (' + basis + ')', 'opc-stars-basis'));
    const full = seconds => Number.isFinite(seconds) && Number.isFinite(new Date(seconds * 1000).getTime()) ?
      formatClock(new Date(seconds * 1000), {year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric'}) : 'not recorded';
    when.title = 'In conversation: ' + full(entry.time) + '\nStarred: ' + full(entry.pinned_at) +
      (entry.note ? '\nNote last changed: ' + full(entry.noted) : '');
    return when;
  }
  // managerSession on a worker is its launcher's Manager, NOT this conversation. Only a saved Manager label uses it.
  // An older Manager without that field can still carry the ordinary full session name as its title.
  // @beacon[
  //   id=opc-pane@itemStarsManagerIndex,
  //   slice_labels=opc-app-surface,opc-pane,
  //   kind=ast,
  //   comment=Extract Manager-Session-NNN origin index from item entry labels via inline regex for Starred list badges and sorting.,
  // ]
  function managerIndex(entry) {
    const label = entry.label || {};
    if (String(label.role || '').toLowerCase() !== 'manager') return '';
    const identity = meta().identities.manager_session, pattern = new RegExp(identity.pattern, 'i');
    const title = String(label.title || '').trim();
    const index = pattern.exec(String(label.managerSession || '').trim()) ||
      (title.toLowerCase().startsWith(identity.prefix.toLowerCase()) ? pattern.exec(title) : null);
    return index ? index[1] : '';
  }
  function what(entry) {
    const label = entry.label || {}, index = managerIndex(entry), origin = index ? 'Manager-Session-' + index : label.title || label.role || '';
    if (entry.kind === 'call') return '🔧 ' + (entry.tool || 'Tool call') + (entry.status ? ' · ' + entry.status : '') + (origin ? ' · ' + origin : '');
    const who = entry.role === 'user' ? 'You' : origin ? '' : 'Answer';
    return '💬 ' + [who, origin].filter((text, n, all) => text && all.indexOf(text) === n).join(' · ');
  }
  // Same label as what(), with a compact phone spelling of Manager-Session-N. The number never elides; a call's tool
  // and status give way first. The full wording is still on hover, and non-Manager titles use the ordinary ellipsis.
  function entryWhat(entry, el) {
    const node = el('span', undefined, 'opc-stars-what'), index = managerIndex(entry);
    node.title = what(entry);
    if (!index) { node.textContent = node.title; return node; }
    const prefix = entry.kind === 'call' ? '🔧 ' + (entry.tool || 'Tool call') + (entry.status ? ' · ' + entry.status : '') + ' ·' : entry.role === 'user' ? '💬 You ·' : '💬';
    if (entry.role === 'user') node.dataset.you = 'true';
    const conversation = el('span', undefined, 'opc-stars-conversation');
    conversation.append(el('span', 'Manager-Session-', 'opc-stars-conversation-prefix'), el('span', index, 'opc-stars-index'));
    node.append(el('span', prefix, 'opc-stars-speaker'), conversation,
      el('span', (entry.role === 'user' ? '' : 'Session ') + index, 'opc-stars-conversation-short'));
    return node;
  }
  function place(entry) {
    const l = entry.label || {};
    return [l.title, l.role && l.role !== l.title ? l.role : null, l.program ? '[ap:' + l.program + ']' : null].filter(Boolean).join(' · ') || entry.session;
  }
  // ⋯ → Copy (formerly ⧉ Manager): what was flagged, where (its session id, program), when, the note (a multi-line note indented under
  // its bullet), the key and the excerpt. An item never starred (a conversation entry's or rounds row's ⋯, describe's
  // record) is a plain Message or Tool call, with no star time.
  function forManager(key, entry) {
    const l = entry.label || {}, sid = String(entry.session || '').replace(/^(claude|opencode):/, ''), saved = Number.isFinite(entry.pinned_at);
    const head = noun => '**' + (saved ? '★ Starred ' + noun : noun[0].toUpperCase() + noun.slice(1)) + '** · ';
    const lines = [entry.kind === 'call' ? head('tool call') + (entry.tool || 'tool') + (entry.status ? ' · ' + entry.status : '') :
      head('message') + (entry.role === 'user' ? "Dan's" : (l.role || 'the answer')),
      '- Where: ' + [l.title, l.role && l.role !== l.title ? l.role : null, 'session `' + sid + '`', l.program ? 'program [ap:' + l.program + ']' : null].filter(Boolean).join(' · '),
      '- When: ' + (clock(entry.time) || 'time not recorded') + (saved ? ' (starred ' + clock(entry.pinned_at) + ')' : '')];
    const note = noteOf(key, entry.note);
    if (note) lines.push('- Note: ' + note.split('\n').join('\n  '));
    lines.push('- Key: `' + key + '`');
    const excerpt = String(entry.excerpt || '').trim();
    if (excerpt) lines.push('', ...excerpt.split('\n').map(line => '> ' + line));
    return lines.join('\n');
  }
  function savedText(saved, entry) {
    if (!saved) return '';
    if (saved.kind !== 'call') return typeof saved.text === 'string' ? saved.text : '';
    const parts = [(saved.name || entry.tool || 'Tool') + (saved.status ? ' · ' + saved.status : '')];
    for (const name of ['input', 'output']) if (typeof saved[name] === 'string') parts.push(name.toUpperCase() + '\n' + saved[name]);
    if (parts.length === 1 && saved.previewData != null) parts.push('PREVIEW\n' + JSON.stringify(saved.previewData, null, 2));
    return parts.join('\n\n');
  }
  async function copyText(text, doc) {
    try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* the fallback below */ }
    const area = doc.createElement('textarea'); area.value = text; area.setAttribute('readonly', '');
    area.style.position = 'fixed'; area.style.top = '0'; area.style.opacity = '0'; doc.body.append(area); area.select();
    let ok = false; try { ok = doc.execCommand('copy'); } catch (_) { /* reported on the button */ }
    area.remove(); return ok;
  }
  function copyAction(el, doc, label, cls, title, text) {
    const button = el('button', label, 'opc-stars-action ' + cls); button.type = 'button'; button.title = title;
    button.addEventListener('click', async () => {
      const value = text(), words = typeof value === 'string' ? value : await value;
      button.textContent = typeof words === 'string' && await copyText(words, doc) ? '✓ Copied' : 'Copy failed';
      setTimeout(() => { button.textContent = label; }, 1500);
    });
    return button;
  }
  function selecting(node) {
    const range = node.ownerDocument.getSelection?.();
    return !!range && !range.isCollapsed && (node.contains(range.anchorNode) || node.contains(range.focusNode));
  }
  // ---- an opened entry's saved copy, read the way tool inputs and outputs are read (tool-reading.js, shared with the
  // desktop inspector and the phone's tool view). Its choices live in list.reading by entry key, so a repaint keeps them.
  const bytesOf = text => globalThis.opcToolText?.bytes?.(text) ?? new TextEncoder().encode(text).length;
  // The saved copy as regions: a message's text; a call's Input and Output (an archived call: only its preview).
  function savedParts(saved) {
    if (!saved || typeof saved !== 'object') return {prose: true, parts: [{name: 'text', raw: null, missing: 'nothing saved'}]};
    if (saved.kind !== 'call') return {prose: true, parts: [{name: 'text', raw: typeof saved.text === 'string' ? saved.text : null, missing: 'no text saved'}]};
    const stored = name => typeof saved[name] === 'string';
    if (!stored('input') && !stored('output') && saved.previewData != null)
      return {prose: false, parts: [{name: 'preview', label: 'Preview', raw: JSON.stringify(saved.previewData)}]};
    return {prose: false, parts: ['input', 'output'].map(name => ({name, label: name === 'input' ? 'Input' : 'Output', raw: stored(name) ? saved[name] : null,
      bytes: Number.isSafeInteger(saved[name + 'Bytes']) ? saved[name + 'Bytes'] : null,
      missing: saved[name + 'Availability'] && saved[name + 'Availability'] !== 'stored' ? saved[name + 'Availability'] : 'not saved'}))};
  }
  // Views once per saved copy, budgeted as the inspector budgets one snapshot; without tool-reading.js, plain text.
  function savedViews(got) {
    if (!got.reading) {
      const {prose, parts} = savedParts(got.data?.body), R = globalThis.opcToolReading;
      let views = [];
      try { if (R?.snapshotViews) { const v = R.snapshotViews(parts[0].raw || '', parts[1]?.raw || ''); views = [v.input, v.output]; } } catch (_) { views = []; }
      got.reading = {prose, parts, views};
    }
    return got.reading;
  }
  function readingOf(key, prose, reading = list.reading) {
    let state = reading.get(key);
    if (!state) reading.set(key, state = {mode: prose ? 'rendered' : 'readable', wrap: true, choices: new Map()});
    return state;
  }
  function choicesOf(state, name) {
    if (!state.choices.has(name)) state.choices.set(name, new Set());
    return state.choices.get(name);  // the region's blocks switched to Source
  }
  // What one region shows: a call's as regionView gives it (Readable / Pretty / Raw); a message's as the conversation reads
  // it (one Markdown body, or the reading view when it opens with JSON), or its exact text for Source.
  function shownOf(part, view, mode, prose) {
    const R = globalThis.opcToolReading, raw = part.raw;
    if (!R?.regionView || !view) return {text: raw, pieces: null, caption: ''};
    if (!prose) return R.regionView(view, raw, mode !== 'raw', mode === 'readable', bytesOf(raw));
    if (mode === 'source' || !raw.trim()) return {text: raw, pieces: null, caption: ''};
    if (view.reason === 'JSON' || view.reason === 'JSON + text') return R.regionView(view, raw, true, true, bytesOf(raw));
    return raw.length > MARKDOWN_LIMIT ? {text: raw, pieces: null, caption: ''} :
      {text: raw, pieces: [{text: raw, document: true, markdown: true, markdownOnly: true}], caption: '', whole: true};
  }
  // Whether the mode switch changes anything for a region (plain text reads the same in every call mode, as on the phone).
  function hasChoices(part, view, prose) {
    const R = globalThis.opcToolReading, raw = part.raw;
    if (raw === null || !R?.regionView || !view || !raw.trim()) return false;
    if (prose) return view.reason === 'JSON' || view.reason === 'JSON + text' || (raw.length <= MARKDOWN_LIMIT && !!globalThis.opcMessageMarkdown?.render);
    return view.reason !== 'non-JSON' || !!R.regionView(view, raw, true, true, bytesOf(raw)).pieces;
  }
  // Paints a reader box from its entry's choices: the toggles' states, Wrap (CSS only), each region through the
  // selection-safe painter (a selection Dan is making holds it; the list's selectionchange catches up).
  function paintReading(box) {
    const r = readerBoxes.get(box);
    if (!r) return;
    const {state, prose} = r, R = globalThis.opcToolReading;
    box.dataset.wrap = state.wrap ? 'on' : 'off';
    for (const button of r.modes) button.setAttribute('aria-pressed', String(button.dataset.mode === state.mode));
    r.wrap.setAttribute('aria-pressed', String(state.wrap));
    let deferred = false;
    for (const {part, view, choices, reader, caption} of r.regions) {
      if (part.raw === null) continue;  // "Not available", written once
      const shown = shownOf(part, view, state.mode, prose);
      const said = choices || view?.reason === 'format limit' ? (shown.caption || '').replace(/^ · /, '') : '';
      if (caption.textContent !== said) caption.textContent = said;
      if (R?.paint ? R.paint(reader, shown.text, shown.pieces, choicesOf(state, part.name)) : (reader.textContent = shown.text, true))
        reader.dataset.prose = shown.whole ? 'whole' : 'parts';
      else deferred = true;
    }
    r.deferred = deferred;
  }
  function repaintReading(key) {
    const boxes = new Set([...(list ? list.host.querySelectorAll('.opc-stars-reading') : []), ...(bigView ? bigView.layer.querySelectorAll('.opc-stars-reading') : [])]);
    for (const box of boxes) if (box.dataset.key === key) paintReading(box);
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.savedReader,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The shared saved-copy and whole-message reader through tool-reading.js. Choices live by key and Copy uses the exact body; if adoption replaces a saved body while paint is held Copy follows that key's current read rather than the superseded bytes. Expand opens the same reader in its large view.,
  // ]
  function savedReader(key, entry, got, doc, expanded) {
    const el = maker(doc), {prose, parts, views} = savedViews(got), state = readingOf(key, prose, got.whole ? wholeReading : list.reading), saved = got.data?.body;
    const owner = list;
    const copySaved = project => {
      if (got.whole || list !== owner || owner.bodies.get(key) === got) return project(saved, entry);
      // An adopted SHA can invalidate the copy while a press or selection holds the paint. Join the same body read.
      const slot = loadBody(key);
      return slot.ready.then(() => {
        const now = list === owner && owner.bodies.get(key);
        return now?.data ? project(now.data.body, now.data.entry || entry) : null;
      });
    };
    const box = el('div', undefined, 'opc-stars-reading'); box.dataset.key = key; box.dataset.kind = prose ? 'message' : 'call';
    const why = SAVED[got.data?.entry?.availability || entry.availability];
    if (why) box.append(el('p', why, 'opc-stars-saved-note'));
    const regions = parts.map((part, n) => ({part, view: views[n] || null}));
    for (const io of regions) io.choices = hasChoices(io.part, io.view, prose);
    const tools = el('div', undefined, 'opc-stars-tools'), modes = [];
    if (regions.some(io => io.choices)) {
      const group = el('span', undefined, 'opc-stars-modes'); group.setAttribute('role', 'group'); group.setAttribute('aria-label', 'How the saved copy reads');
      for (const [mode, label, title] of MODES[prose ? 'message' : 'call']) {
        const button = el('button', label); button.type = 'button'; button.dataset.mode = mode; button.title = title;
        button.addEventListener('click', () => { state.mode = mode; repaintReading(key); }); group.append(button); modes.push(button);
      }
      tools.append(group);
    }
    const wrap = el('button', 'Wrap', 'opc-stars-wrap'); wrap.type = 'button';
    wrap.title = 'Wrap long lines. Off keeps each line whole and scrolls sideways (rendered Markdown still flows); Copy is unchanged.';
    wrap.addEventListener('click', () => { state.wrap = !state.wrap; repaintReading(key); });
    const end = el('span', undefined, 'opc-stars-tools-end');
    end.append(copyAction(el, doc, 'Copy', 'opc-stars-copy-saved', prose ? 'Copy the saved message exactly' :
      'Copy the saved copy exactly: the tool, its input and its output', () => copySaved(savedText)));
    if (!expanded) {
      const grow = el('button', '⤢ Expand', 'opc-stars-action opc-stars-expand'); grow.type = 'button';
      grow.title = 'Read it in a large view over the list; Close or Escape comes back here';
      grow.addEventListener('click', () => expandSaved(key, entry)); end.append(grow);
    }
    tools.append(wrap, end);
    const body = el('div', undefined, 'opc-stars-regions');
    if (expanded) body.tabIndex = -1;  // keyboard scrolling once focused
    for (const io of regions) {
      const {part} = io;
      if (part.label) {
        const head = el('div', undefined, 'opc-stars-region-head');
        head.append(el('span', part.label, 'opc-stars-region-label'),
          el('span', part.raw === null ? part.missing : globalThis.opcToolText?.size?.(part.bytes ?? bytesOf(part.raw)) || '', 'opc-stars-region-size'));
        if (part.raw !== null) head.append(copyAction(el, doc, 'Copy', 'opc-stars-region-copy', 'Copy the exact saved ' + part.label.toLowerCase(),
          () => copySaved(body => savedParts(body).parts.find(candidate => candidate.name === part.name)?.raw)));
        body.append(head);
      }
      io.caption = el('div', '', 'opc-stars-caption');
      io.reader = el('pre', undefined, 'opc-stars-reader'); io.reader.tabIndex = 0; io.reader.dataset.region = part.name;
      io.reader.setAttribute('aria-label', part.label ? 'Saved ' + part.label.toLowerCase() : 'Saved message');
      if (part.raw === null) { io.reader.dataset.missing = 'true'; io.reader.textContent = 'Not available · ' + part.missing; }
      body.append(io.caption, io.reader);
    }
    box.append(tools, body);
    readerBoxes.set(box, {state, prose, regions, modes, wrap});
    paintReading(box);
    return box;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.expandSaved,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the saved copy in the shared large reader from ⤢ Expand or ⋯ → Large view. The body is keyed and loaded through loadBody; a waiting or failed read is said in place. Its content takes scroll focus on all opens, and unrelated list updates do not touch the overlay.,
  // ]
  function expandSaved(key, entry) {
    if (!list) return;
    const got = list.bodies.get(key), spec = {host: list.overlay || list.host, key, entry, fromList: true, back: 'Back to the ★ list (Escape)', label: 'The saved copy, expanded'};
    if (got?.data) return void openBig({...spec, got});
    const view = openBig({...spec, got: null, waiting: 'Reading the saved copy…'});
    fillSaved(view, entry);
  }
  // The large reader's layer in a host (the page's overlay host, lent to an Expand or a whole read): its top line (what, when;
  // with an item star its ☆ and 📝, the note line under the place), the reader (savedReader; got null: a placeholder that
  // fillBig replaces), Close. Escape is heard first (before the page's own) unless the Edit Note window is open over it.
  function openBig({host, key, entry, got, star = null, back, label, onClose = null, fromList = false, waiting = 'Reading the whole message…'}) {
    closeExpanded({repaint: false});
    const doc = host.ownerDocument, el = maker(doc), win = doc.defaultView;
    const layer = el('div', undefined, 'opc-stars-expanded'), panel = el('div', undefined, 'opc-stars-expanded-panel');
    layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', label);
    const top = el('div', undefined, 'opc-stars-expanded-top'), line = el('span', undefined, 'opc-stars-line'), close = el('button', 'Close', 'opc-stars-action opc-stars-expanded-close');
    line.append(el('span', what(entry), 'opc-stars-what'), el('span', clock(entry.time), 'opc-stars-when'));
    close.type = 'button'; close.title = back;
    close.addEventListener('click', () => closeExpanded({refocus: fromList}));
    top.append(line);
    // A whole read of a starrable item: its ☆ and 📝 (noteButton) in the top line, its note line (noteLine, ✎) under the
    // place, all repainting from the store by its key as the conversation's do. Only these controls close this exact
    // full view on a successful note Save; a late Save must leave a replacement view alone (even for the same item).
    const hint = () => ({kind: 'message', role: entry.role});
    const afterSave = () => { if (bigView === view) closeExpanded(); };
    if (star) top.append(noteButton(() => star, hint, 'opc-item-note-add opc-whole-note-add', afterSave), button(() => star, 'opc-star opc-whole-star'));
    top.append(close);
    const box = got ? savedReader(key, entry, got, doc, true) : el('div', undefined, 'opc-stars-reading');
    if (!got) box.append(el('p', waiting, 'opc-stars-saved-note'));
    panel.append(top, el('span', place(entry), 'opc-stars-where'));
    if (star) panel.append(noteLine(() => star, hint, 'opc-whole-note', afterSave));
    panel.append(box); layer.append(panel);
    layer.addEventListener('click', event => { if (event.target === layer) closeExpanded(); });  // a press outside the panel
    const onKey = event => {
      if (event.key !== 'Escape' || doc.querySelector('.opc-note-editor')) return;  // the Edit Note window hears it first
      event.preventDefault(); event.stopPropagation(); closeExpanded({refocus: true});
    };
    win?.addEventListener('keydown', onKey, true);
    const lent = host.hidden; if (lent) host.hidden = false;  // a host shown for this reader alone is hidden again on close
    const view = {key, layer, box, onKey, win, host, lent, onClose, fromList}; bigView = view;
    host.append(layer);
    box.querySelector('.opc-stars-regions')?.focus({preventScroll: true});
    return view;
  }
  // A whole read's text, or a closed entry's saved copy, arrived (or could not be read): its reader takes the placeholder's
  // place, if that read is still open.
  function fillBig(open, entry, got, error = '', failed = 'The whole message could not be read: ') {
    if (bigView !== open || !open.box.isConnected) return;
    const doc = open.host.ownerDocument, box = got ? savedReader(open.key, entry, got, doc, true) : maker(doc)('div', undefined, 'opc-stars-reading');
    if (!got) box.append(maker(doc)('p', failed + error, 'opc-stars-saved-note'));
    open.box.replaceWith(box); open.box = box;
    box.querySelector('.opc-stars-regions')?.focus({preventScroll: true});
  }
  function closeExpanded({refocus = false, repaint = true} = {}) {
    const open = bigView;
    if (!open) return;
    bigView = null; open.win?.removeEventListener('keydown', open.onKey, true); open.layer.remove();
    if (open.lent && list?.host !== open.host) open.host.hidden = true;
    if (refocus && open.fromList && list) for (const box of list.items.querySelectorAll('.opc-stars-reading')) if (box.dataset.key === open.key) box.querySelector('.opc-stars-expand')?.focus({preventScroll: true});
    if (repaint && list?.dirty) paintList();
    try { open.onClose?.({refocus}); } catch (e) { console.error('item stars reader close', e); }
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.readWhole,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The rounds list's whole-message read on either device uses the same large reader as ⤢ Expand. It focuses the content on every open or when the promised text lands, without scrolling the page. The reader keeps the item star and note controls, its own per-key reading choices, and the existing close callback. A late read or note Save cannot take over a replacement view.,
  // ]
  function readWhole({host, text, entry = {}, star = null, back = 'Back (Escape)', onClose = null} = {}) {
    if (!host) return false;
    const item = validStar(star) ? star : null, key = item ? item.key : 'whole:' + (entry.seq ?? '') + ':' + (entry.uuid || '');
    const e = {kind: 'message', ...entry};
    if (!e.label && contextOf) { const label = safeLabel(contextOf()); if (label) e.label = label; }
    const got = body => ({data: {body: {kind: 'message', text: String(body ?? '')}, entry: e}, whole: true});
    const view = openBig({host, key, entry: e, got: typeof text === 'string' ? got(text) : null, star: item, back, label: 'The whole message', onClose});
    if (typeof text !== 'string') Promise.resolve(text).then(value => fillBig(view, e, got(value)), error => fillBig(view, e, null, error?.message || 'unknown error'));
    return true;
  }
  // The list's rows under its scope, kinds and filter. Both: the starred entries (with any unstarred while this pane is
  // on screen, kept in place), and the 📝 group of retained notes. ★ alone: stars; 📝 alone: every note in one list;
  // both off: empty. Each group uses the selected order below, from saved index facts only.
  // @beacon[
  //   id=opc-pane@itemOrder,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Orders the shared ★ list from saved facts only: Manager families through opcManagerOrder.compare (highest number then primary then letters) and each session's items earliest first; non-Managers follow by newest date. Date mode keeps newest star or note-change first with message-time fallback; stable key ties and no per-entry reads.,
  // ]
  function itemOrder(a, b, noting = false) {
    const stamp = entry => (noting && Number.isFinite(entry.noted) ? entry.noted :
      Number.isFinite(entry.pinned_at) ? entry.pinned_at : Number.isFinite(entry.time) ? entry.time : 0);
    if (list.sort === 'manager') {
      const x = managerIndex(a[1]), y = managerIndex(b[1]), order = globalThis.opcManagerOrder;
      const family = order?.compare({names: x ? ['Manager-Session-' + x] : []}, {names: y ? ['Manager-Session-' + y] : []}) || 0;
      if (family) return family;
      if (x && y) {
        const time = entry => Number.isFinite(entry.time) ? entry.time : Number.isFinite(entry.pinned_at) ? entry.pinned_at : Infinity;
        return (time(a[1]) - time(b[1])) || a[0].localeCompare(b[0]);
      }
    }
    return stamp(b[1]) - stamp(a[1]) || a[0].localeCompare(b[0]);
  }
  function scoped(here, scope, pool = null) {
    if (list.kinds === 'none') return {starred: [], noted: []};
    const filter = list.filter.trim().toLowerCase(), rows = new Map([...list.gone, ...entries()]);
    // A null in gone is a view-only cleared row. An active star overrides it; leaving the pane forgets it.
    const fits = ([key, e]) => !!e && (scope === 'all' || (scope === 'conversation' ? e.session === here.session :
      !!here.program && e.label?.program === here.program)) && (!list.deskOnly || deskEntries(e).length > 0) && (!filter || [what(e), e.excerpt, noteOf(key, e.note), e.label?.title, e.label?.role,
      e.label?.program, e.session].filter(Boolean).join(' ').toLowerCase().includes(filter));
    const kept = [...retainedNoted].filter(([key]) => !rows.has(key) && (!isStarred(key) || stars.get(key)?.pending) && !!noteOf(key)).filter(fits);
    // Positive and NOT tag chips (item-tags.js) narrow what scope, kinds and the text filter admit; pool, when asked for, is
    // that wider set's keys, which the tag bar counts its chips from.
    const admit = tagging()?.admits || null;
    const tagged = pairs => {
      if (pool) for (const [key] of pairs) pool.push(key);
      return admit ? pairs.filter(([key]) => admit(key)) : pairs;
    };
    if (list.kinds === 'noted') return {starred: [], noted: tagged([...[...rows].filter(([key, e]) => !!e && !!noteOf(key, e.note)).filter(fits), ...kept]).sort((a, b) => itemOrder(a, b, true))};
    const starred = tagged([...rows].filter(fits)).sort(itemOrder);
    return {starred, noted: list.kinds === 'both' ? tagged(kept).sort((a, b) => itemOrder(a, b, true)) : []};
  }
  // An entry's saved copy, read once per mounted list (an opened entry, or ⤢ Large view from a closed one's ⋯); answers
  // when it is in list.bodies (data or error).
  const bodySHA = entry => entry?.body?.sha256;
  const adoptedEntry = key => stars.get(key) || retainedNoted.get(key);
  function loadBody(key) {
    const open = list, had = open.bodies.get(key);
    if (had && !had.error) return had;
    const slot = {sha: bodySHA(adoptedEntry(key) || open.gone.get(key))};
    open.bodies.set(key, slot);
    slot.ready = body(key).then(data => {
      slot.data = data; slot.sha = bodySHA(data.entry) || slot.sha;
    }, e => {
      const reason = e.message || 'unknown error';
      slot.error = reason.includes('saved copy unavailable') ? reason : 'saved copy unavailable: ' + reason;
      slot.live = e.data?.liveCopy || null;
    }).finally(() => {
      if (list === open && open.bodies.get(key) === slot) paintList(false, [key]);
    });
    return slot;
  }
  function fillSaved(view, entry) {
    const open = list, slot = loadBody(view.key);
    void slot.ready.then(() => {
      if (list === open && open.bodies.get(view.key) === slot)
        fillBig(view, entry, slot.data ? slot : null, slot.error || '', 'The saved copy could not be read: ');
    });
  }
  function invalidateBodies(keys) {
    for (const key of keys) {
      const entry = adoptedEntry(key), sha = bodySHA(entry), got = list.bodies.get(key);
      if (!sha || !got || got.sha === sha) continue;
      list.bodies.delete(key);
      // A closed row simply forgets its old body. An open reader uses the same keyed read as an ordinary open.
      if (bigView?.fromList && bigView.key === key) fillSaved(bigView, entry);
      else if (list.rows.get(key)?.li.dataset.open === 'true') loadBody(key);
    }
  }
  const textOf = (node, value) => { if (node.textContent !== value) node.textContent = value; };
  const attrOf = (node, name, value) => { if (node.getAttribute(name) !== value) node.setAttribute(name, value); };
  function holdsList(open) {
    return open.pressed || selecting(open.items) || !open.host.getClientRects().length;
  }
  // Rows are in vertical order, with real DOM geometry even offscreen. Find the earliest visible row without walking
  // thousands of heights; the group heading and tail are ordinary siblings, skipped by the caller.
  function firstVisible(items, edge) {
    const nodes = items.children;
    let lo = 0, hi = nodes.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (nodes[mid].getBoundingClientRect().bottom > edge) hi = mid; else lo = mid + 1;
    }
    return lo;
  }
  function listAnchor() {
    const {items, rows, anchor} = list, edge = items.getBoundingClientRect().top, bottom = edge + items.clientHeight;
    const tapped = rows.get(anchor), rect = tapped?.li.getBoundingClientRect();
    let at = rect && rect.bottom > edge && rect.top < bottom ? tapped : null;
    if (!at) for (let i = firstVisible(items, edge); i < items.children.length; i++) {
      const li = items.children[i];
      if (li.getBoundingClientRect().top >= bottom) break;
      if (li.dataset.key) { at = rows.get(li.dataset.key); break; }
    }
    return at && {row: at, y: at.head.getBoundingClientRect().top - edge};
  }
  function restoreListAnchor(anchor) {
    const {items, tail} = list;
    if (!anchor?.row.li.isConnected) { tail.remove(); return; }
    const goal = Math.max(0, items.scrollTop + Math.round(anchor.row.head.getBoundingClientRect().top -
      items.getBoundingClientRect().top - anchor.y));
    // A short close at the end still has just enough blank tail to keep the head where it was. Never add to an old tail.
    const missing = Math.ceil(goal - Math.max(0, items.scrollHeight - items.clientHeight - (tail.isConnected ? tail.offsetHeight : 0)));
    if (missing > 0) {
      tail.style.height = missing + 'px';
      if (!tail.isConnected) items.append(tail);
    } else tail.remove();
    if (items.scrollTop !== goal) items.scrollTop = goal;
  }
  function paintListStatus() {
    if (!list) return;
    if (holdsList(list)) { list.dirty = true; return; }
    let unavailable = false;
    try { const st = marksKind().status(); unavailable = !marksKind().gone() && (st === 'unavailable' || st === 'error'); } catch (_) { unavailable = true; }
    list.unavailable.hidden = !unavailable;
    list.empty.hidden = unavailable || !!list.rows.size;
  }
  function paintVisibleNotes(open, targets) {
    if (list !== open || open.dirty || holdsList(open)) return;
    const {items, rows} = open, edge = items.getBoundingClientRect().top, bottom = edge + items.clientHeight;
    const visible = row => {
      if (!row?.noteText || (row.li.noteFold && !row.li.noteFold.open) || !row.note || row.noteText._noteSource === row.note ||
          row.note !== noteOf(row.key, row.entry.note) || row.li.parentNode !== items) return false;
      const note = row.noteText.getBoundingClientRect();
      return note.height > 0 && note.bottom > edge && note.top < bottom;
    };
    const ready = [];
    if (targets) {
      for (const target of targets) {
        const row = rows.get(target.closest('.opc-stars-item')?.dataset.key);
        if (row?.noteText === target && visible(row)) ready.push(row);
      }
    } else for (let i = firstVisible(items, edge); i < items.children.length; i++) {
      const child = items.children[i], row = rows.get(child.dataset.key);
      if (child.getBoundingClientRect().top >= bottom) break;
      if (visible(row)) ready.push(row);
    }
    if (!ready.length) return;
    const anchor = listAnchor();
    for (const row of ready) renderListNote(row);
    restoreListAnchor(anchor);
  }
  function renderListNote(row) {
    if (!row?.noteText || !row.note || row.note !== noteOf(row.key, row.entry.note)) return;
    renderNote(row.noteText, row.note);
    row.owner.observer?.unobserve(row.noteText);
  }
  function placeListRows(wanted, changed) {
    const {items, tail} = list;
    // The usual reordered note moves its own row, not all the unchanged rows between its old and new positions.
    const at = changed ? wanted.indexOf(changed) : -1;
    if (at >= 0 && changed.parentNode === items && items.moveBefore) {
      const next = wanted[at + 1] || (tail.isConnected ? tail : null);
      if (changed.nextSibling !== next && (!next || next.parentNode === items)) items.moveBefore(changed, next);
    }
    let next = tail.isConnected ? tail : null, i = wanted.length - 1;
    while (i >= 0) {
      let node = wanted[i--];
      if (node.parentNode !== items) {
        const fragment = items.ownerDocument.createDocumentFragment();
        fragment.prepend(node);
        while (i >= 0 && wanted[i].parentNode !== items) fragment.prepend(node = wanted[i--]);
        items.insertBefore(fragment, next);
      } else if (node.nextSibling !== next) {
        // State-preserving moves keep native popovers and focused descendants when sort changes.
        if (items.moveBefore) items.moveBefore(node, next); else items.insertBefore(node, next);
      }
      next = node;
    }
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.paintList,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Reconciles the shared mounted Starred list by item key. Scope order Desk-only star/note choices and positive or NOT tags reconcile the same pool through scoped; changed entries patch only their own rows. Transient picker controls stay local. Press selection and pane visibility hold queued changes; reads keep the head and blank tail and unchanged callbacks touch no rows.,
  // ]
  function paintList(force = false, keys = [], structure = false) {
    if (!list) return;
    const open = list, {items, rows, patches} = open;
    for (const key of keys) patches.add(key);
    open.structure ||= structure;
    if ((!force && holdsList(open)) || !open.host.getClientRects().length) { open.dirty = true; return; }
    open.dirty = false;
    const here = open.here?.() || {};
    const scope = open.shown = (open.scope === 'conversation' && !here.session) || (open.scope === 'program' && !here.program) ? 'all' : open.scope;
    const where = scope + '\n' + (scope === 'all' ? '' : scope === 'program' ? here.program : here.session);
    const chosen = tagging()?.signature() || '';  // positive and NOT chips: a change of them is a change of membership
    const otherScope = where !== open.where, mode = JSON.stringify([open.kinds, open.sort, open.filter, chosen, open.deskOnly]), otherMode = mode !== open.mode;
    const reconcile = open.structure || otherScope || otherMode;
    if (otherScope) { open.anchor = null; open.tail.remove(); items.scrollTop = 0; }
    const anchor = !otherScope && (reconcile || patches.size) ? listAnchor() : null;
    Object.assign(open, {where, mode, structure: false});
    for (const button of open.scopes.children) {
      const name = button.dataset.scope;
      button.hidden = name === 'conversation' ? !here.session : name === 'program' ? !here.program : false;
      attrOf(button, 'aria-checked', String(name === scope));
    }
    paintHere(here.title);
    for (const button of open.kindBox.children) attrOf(button, 'aria-pressed', String(open.kinds === 'both' || open.kinds === button.dataset.kind));
    if (reconcile) {
      const pool = open.tagBar ? [] : null;
      const {starred, noted} = scoped(here, scope, pool), wanted = [], keysHere = new Set();
      const visit = ([key, entry], retained) => {
        keysHere.add(key);
        let row = rows.get(key);
        if (!row) rows.set(key, row = listItem(key, open));
        if (row.entry !== entry || row.noted !== retained || patches.has(key)) paintListRow(row, entry, retained);
        wanted.push(row.li);
      };
      for (const entry of starred) visit(entry, false);
      if (noted.length && open.kinds === 'both') {
        textOf(open.group, '📝 Noted, not starred · ' + noted.length);
        wanted.push(open.group);
      } else open.group.remove();
      for (const entry of noted) visit(entry, !isStarred(entry[0]) || !!stars.get(entry[0])?.pending);
      for (const [key, row] of rows) if (!keysHere.has(key)) {
        if (row.noteText) open.observer?.unobserve(row.noteText);
        row.li.remove(); rows.delete(key);
      }
      placeListRows(wanted, !otherScope && !otherMode && patches.size === 1 ? rows.get(patches.values().next().value)?.li : null);
      const count = starred.length + noted.length, noting = open.kinds === 'noted';
      textOf(open.count, open.filter.trim() || chosen ? count + ' shown' : noting ? noted.length + ' noted' :
        starred.length + ' starred' + (noted.length ? ' · ' + noted.length + ' noted' : ''));
      textOf(open.empty, open.kinds === 'none' ? 'Both filters are off. Choose ★ Starred or 📝 Noted to show items.' :
        open.filter.trim() ? 'Nothing here matches the filter.' : chosen ? 'No items match the tag filter.' : (noting ? 'No notes' : 'Nothing starred') +
        {conversation: ' in this conversation', program: ' in this program', all: ''}[scope] + ' yet.' +
        (scope === 'program' ? '' : noting ? ' Star a message or tool bar, then tap its 📝.' : ' Tap ☆ on a message or tool bar to star it.'));
      if (pool) open.tagBar.counted(pool);
    } else for (const key of patches) {
      const row = rows.get(key);
      if (row) paintListRow(row, row.entry, row.noted);
    }
    if (reconcile || patches.size) restoreListAnchor(anchor);
    patches.clear();
    paintListStatus();
    paintVisibleNotes(open);
  }
  // This conversation's second line: which conversation it is (the page's here().title, display only), elided in the
  // middle so its start and its end always show (Manager-Session-248 is never mistaken for 251): the start gives way
  // with an ellipsis, the last few characters never do (CSS: opc-stars-scope-name).
  function paintHere(title) {
    const name = typeof title === 'string' ? title.trim() : '', button = list.hereButton;
    if (button.dataset.title === name) return;
    button.dataset.title = name;
    const chars = Array.from(name), cut = chars.length - Math.min(10, Math.max(4, Math.ceil(chars.length / 3)));
    list.hereHead.textContent = chars.slice(0, Math.max(0, cut)).join(''); list.hereTail.textContent = chars.slice(Math.max(0, cut)).join('');
    list.hereName.hidden = !name;
    button.title = 'Stars from the conversation on screen' + (name ? ': ' + name : '');
    button.setAttribute('aria-label', 'This conversation' + (name ? ': ' + name : ''));
  }
  // Remove star from an entry's ⋯ (or the phone's press-and-hold): no question while the list shows This conversation,
  // one in This program and All, where the entry can be from any conversation (Dan's rule). True to go on.
  function unstarAsked(entry) {
    if (list.shown === 'conversation') return true;
    const when = clock(entry.time, true) || clock(entry.pinned_at, true), excerpt = String(entry.excerpt || '').replace(/\s+/g, ' ').trim();
    return globalThis.confirm('Remove this star?\n\n' + what(entry) + (when ? ' · ' + when : '') +
      (excerpt ? '\n“' + (excerpt.length > 90 ? excerpt.slice(0, 89) + '…' : excerpt) + '”' : '') +
      '\n\nIt stays here, dimmed, until you leave ★ Starred: ☆ Star again restores it.');
  }
  // ---- an item's actions, ONE handler each, for every ⋯ that offers them (menuControls): a ★ list entry's two menus, a
  // conversation entry's and a rounds-list row's (itemMenu). entry is the item's record: the index's entry, else
  // describe's (an item never starred).
  const MENU_TITLES = {listen: 'Read this item aloud, then on through the list as it shows',
    tags: 'Put a tag on this item or take one off, or make a new tag',
    copy: 'Copy a Markdown block for pasting into a Manager: what, where, when, the note, key and excerpt; nothing is sent',
    reply: call => call ? 'Reply to this tool call: say what you are answering, and the Manager gets it with a summary of this call'
      : 'Reply to this message: say what you are answering, and the Manager gets it with a summary of this turn',
    remove: 'Delete this note after confirmation; its star and saved copy stay as they are', both: 'Remove the star and delete its note with one confirmation; the saved copy is kept', again: 'Star it again: its saved copy and note come back exactly',
    star: 'Star this: one tap saves it whole in the ★ Starred list', unstar: 'Remove the star: the saved copy stays in the ★ list’s history, and ☆ Star brings it back'};
  // Copy for a Manager (Dan, 2026-11-21): success is silent — the clipboard holds it and the menu has closed; only a
  // failed copy says why, through the host's status line.
  async function copyItem(key, entry, doc) { const ok = await copyText(forManager(key, entry), doc); if (!ok) report('Copy failed'); }
  // Copy text: the row's own Markdown source, through the caller's getter (a promise or a string; a throw or a
  // rejection is no source). Success is silent as with the annotated copy; no source, or a refused write, says why.
  async function copyCurrent(entry, doc) {
    let source = null;
    try { source = await entry.copySource(); } catch (_) { source = null; }
    if (typeof source === 'string' && await copyText(source, doc)) return;
    report('Copy failed');
  }
  // Delete note: always asked (Delete this note?), then the note's own empty-text save; a failure keeps the note and says why.
  async function deleteItemNote(key, event) {
    if (!globalThis.confirm('Delete this note?')) return;
    const button = event?.currentTarget; if (button) button.disabled = true;
    try { await saveNote(key, {text: '', base: noteOf(key), operationId: noteId(), retry: false}); }
    catch (e) { report('Note not deleted: ' + (e.message || 'unknown error')); }
    finally { if (button) button.disabled = false; }
  }
  // The combined list action asks once, then uses the same setter/queue as ☆ and the same store transaction as unstar.
  async function removeStarAndNote(key, entry) {
    if (!globalThis.confirm('Remove this star and delete its note?\n\n' + what(entry) + '\n\nThe saved copy is kept.')) return;
    const opened = list, previous = opened?.gone.get(key), had = opened?.gone.has(key);
    if (opened) opened.gone.set(key, entry);
    const ok = await set({key}, false, {deleteNote: true});
    if (list !== opened || !opened) return;
    if (!ok) { if (had) opened.gone.set(key, previous); else opened.gone.delete(key); }
    paintList(false, [key], true);
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.replyTo,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Opens the shared Reply view from a Starred or item-menu record, forwarding recorded message sender and sender_label beside transcript role so Desk, watch, job and agent turns are never attributed to Dan.,
  // ]
  function replyTo(star, entry, text = '') {
    const replies = replyView(), label = entry.label || {}, index = managerIndex(entry), call = entry.kind === 'call';
    return !!replies?.open({star, archived: entry.backend === 'history', who: call ? 'call' : entry.role === 'user' ? 'user' : 'assistant', speaker: index ? 'Manager-Session-' + index : label.title || label.role || '',
      ...(typeof entry.sender === 'string' ? { sender: entry.sender } : {}),
      ...(typeof entry.sender_label === 'string' ? { senderLabel: entry.sender_label } : {}),
      time: entry.time ?? null, title: label.title || '', text, excerpt: entry.excerpt || '', ...(call ? {tool: entry.tool || ''} : {})});
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.menuControls,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Builds the shared item menu from caller-owned handlers: Read aloud where the caller supplies it (a speakable Starred entry, or a rounds row's own message), Edit/Add note, Tags where the caller supplies the one tags panel, star, Reply, exact Copy text, annotated Copy for Manager, Large view and Delete note. Starred alone supplies removeBoth for its one-confirmation combined action. Missing handlers omit actions and titles overrides hover text; no action implies another mark.,
  // ]
  function menuControls(el, {note = '', starred = true, again = false, call = false, listen = null, edit = null, tags = null, star = null, reply = null, waiting = false, copy = null, copyText: copyTextAction = null, large = null, remove = null, removeBoth = null, titles = {}} = {}) {
    const act = (label, cls, fn, title) => { const b = el('button', label, 'opc-stars-action ' + cls); b.type = 'button'; b.title = title; b.addEventListener('click', fn); return b; };
    const out = [];
    if (listen) out.push(act('🔊 Read aloud', 'opc-stars-menu-listen', listen, MENU_TITLES.listen));
    if (edit) out.push(act(note ? 'Edit note' : 'Add note', 'opc-stars-menu-note', edit, (note ? 'Edit your note' : 'Add a note') + ' in the Edit Note window'));
    if (tags) out.push(act('🏷 Tags', 'opc-stars-menu-tags', tags, MENU_TITLES.tags));
    if (star) out.push(act(starred ? 'Remove star' : again ? '☆ Star again' : '☆ Star', 'opc-stars-menu-star', star,
      titles.star || (starred ? MENU_TITLES.unstar : again ? MENU_TITLES.again : MENU_TITLES.star)));
    if (reply) { const b = act('↩ Reply', 'opc-stars-menu-reply', reply, MENU_TITLES.reply(call)); b.dataset.waiting = String(!!waiting); out.push(b); }
    if (copyTextAction) out.push(act('Copy text', 'opc-stars-menu-copy-text', copyTextAction, 'Copy this message (Markdown source; no thinking or tools)'));
    if (copy) out.push(act('Copy for Manager', 'opc-stars-menu-copy', copy, MENU_TITLES.copy));
    if (large) out.push(act('⤢ Large view', 'opc-stars-menu-large', large, titles.large || 'Read it in the large reader; Close or Escape comes back here'));
    if (remove && note) out.push(act('Delete note', 'opc-stars-menu-delete', remove, MENU_TITLES.remove));
    if (removeBoth) out.push(act('Remove star and delete note', 'opc-stars-menu-both', removeBoth, MENU_TITLES.both));
    return out;
  }
  let menuSerial = 0;
  // @beacon[
  //   id=opc-pane@opcItemStars.entryMenu,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The native ⋯ popover for ★ list and conversation or rounds rows. Stable list handlers let it patch changed action labels without closing or replacing the focused button. Row retirement still removes its menu; native dismissal, Escape, arrow keys and placement stay shared.,
  // ]
  function entryMenu(button, controls, doc, {mount = null} = {}) {
    const panel = maker(doc)('div', undefined, 'opc-stars-menu'), win = doc.defaultView;
    panel.id = 'opc-stars-menu-' + ++menuSerial;
    panel.setAttribute('popover', 'auto'); panel.setAttribute('role', 'menu'); panel.setAttribute('aria-label', 'Entry actions');
    button.setAttribute('popovertarget', panel.id); button.setAttribute('aria-controls', panel.id);
    button.setAttribute('aria-haspopup', 'menu'); button.setAttribute('aria-expanded', 'false'); button.setAttribute('aria-label', 'More entry actions');
    let items = [];
    const fill = list => { items = list; for (const control of items) control.setAttribute('role', 'menuitem'); panel.replaceChildren(...items); };
    // The keyed list supplies handlers that read its current row. Update the existing menu buttons (and their focus)
    // rather than closing a native popover to change the label or the set of actions.
    panel.paintControls = controls => {
      const old = new Map(items.map(button => [button.className, button]));
      items = controls.map(control => {
        const button = old.get(control.className);
        if (!button) { control.setAttribute('role', 'menuitem'); return control; }
        old.delete(control.className);
        textOf(button, control.textContent); attrOf(button, 'title', control.title);
        if (control.dataset.waiting !== undefined) attrOf(button, 'data-waiting', control.dataset.waiting);
        return button;
      });
      for (const button of old.values()) button.remove();
      for (let i = 0; i < items.length; i++) if (panel.children[i] !== items[i]) panel.insertBefore(items[i], panel.children[i] || null);
    };
    if (typeof controls !== 'function') fill(controls);
    // Escape while it is open closes just the menu, before any of the page's own Escape handlers hears it (window
    // capture); the listener goes once the menu is closed or gone with its row.
    const onKey = event => {
      if (!panel.isConnected || !panel.matches(':popover-open')) { win?.removeEventListener('keydown', onKey, true); return; }
      if (event.key !== 'Escape') return;
      event.preventDefault(); event.stopPropagation(); panel.hidePopover(); button.focus({preventScroll: true});
    };
    panel.addEventListener('toggle', event => { if (event.newState !== 'open') win?.removeEventListener('keydown', onKey, true); });
    panel.addEventListener('beforetoggle', event => button.setAttribute('aria-expanded', String(event.newState === 'open')));
    const show = (anchor = button) => {
      if (typeof controls === 'function') fill(controls());
      if (!panel.isConnected) mount?.(panel);
      if (!panel.isConnected || !items.length) return;
      // showPopover returns with layout available. A beforetoggle microtask can run BEFORE native invocation opens it.
      panel.showPopover({source: anchor}); win?.addEventListener('keydown', onKey, true);
      const r = anchor.getBoundingClientRect(), p = panel.getBoundingClientRect();
      const viewport = win.visualViewport, left = viewport?.offsetLeft || 0, top = viewport?.offsetTop || 0;
      const width = viewport?.width || doc.documentElement.clientWidth, height = viewport?.height || win.innerHeight;
      panel.style.left = Math.max(left + 8, Math.min(r.right - p.width, left + width - p.width - 8)) + 'px';
      const below = r.bottom + 4, above = r.top - p.height - 4;
      panel.style.top = Math.max(top + 8, Math.min(below + p.height <= top + height - 8 ? below : above, top + height - p.height - 8)) + 'px';
    };
    // A menu whose row a repaint removed opens nothing (show mounts only through mount).
    panel.showFrom = anchor => { if (!panel.matches(':popover-open')) show(anchor || button); };
    button.addEventListener('click', event => {
      event.preventDefault();  // this synchronous open/place owns invocation; native light-dismiss remains intact
      if (panel.matches(':popover-open')) panel.hidePopover(); else show();
    });
    panel.addEventListener('click', () => panel.hidePopover(), true);
    button.addEventListener('keydown', event => {
      if (event.key !== 'ArrowDown') return;
      event.preventDefault(); show(); items[0]?.focus({preventScroll: true});
    });
    panel.addEventListener('keydown', event => {
      if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation();
      const live = items.filter(b => !b.disabled), at = live.indexOf(doc.activeElement);
      live[event.key === 'Home' ? 0 : event.key === 'End' ? live.length - 1 : (at + (event.key === 'ArrowUp' ? -1 : 1) + live.length) % live.length]?.focus({preventScroll: true});
    });
    return panel;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.itemMenu,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The shared entry menu for a conversation or rounds row, addressed by its stamped item key rather than a lit star. Actions are built at opening from current facts: note where saveable, the row's star toggle and Reply, exact Copy text where supplied, Copy for Manager, Large view where supplied and asked Delete note. A rounds caller may enable Tags through the one tags module, on never-starred items too, and may supply aloud so 🔊 Read aloud leads the menu for that row's readable message. The native menu mounts in the row so its presses never jump or inspect.,
  // ]
  function itemMenu(star, hint = null, {className = '', reply = null, large = null, tags = false, aloud = null, copyText: copySource = null} = {}) {
    const node = document.createElement('button'), entry = {node, star, hint, reply, large, tags, aloud, copySource, seen: false};
    node.type = 'button'; node.className = 'opc-item-more' + (className ? ' ' + className : ''); node.hidden = true; node.textContent = '⋯';
    node.title = 'This entry’s actions: its note, its star, ↩ Reply, ' + (copySource ? 'Copy text, ' : '') + 'Copy for Manager';
    const panel = entryMenu(node, () => itemControls(entry), node.ownerDocument, {mount: menu => (node.closest('article, li') || node.parentElement)?.append(menu)});
    panel.classList.add('opc-item-menu');
    node.addEventListener('click', event => event.stopPropagation());  // a phone tool bar never opens or closes, a row never jumps
    menuOf.add(node); buttons.add(entry); paint(node, star());
    return node;
  }
  // One item's menu as it opens: its record (the index's entry; describe's for an item it does not hold) and what it can
  // do where it stands; each action is the handler its own row's control calls (menuControls).
  function itemControls(entry) {
    const star = entry.star(); if (!api.available || !validStar(star)) return [];
    const key = star.key, held = stars.get(key) || retainedNoted.get(key), record = held && !held.pending ? held : describe(entry);
    const note = noteOf(key), starred = isStarred(key), replies = replyView(), doc = entry.node.ownerDocument, text = entry.hint?.()?.text || '';
    return menuControls(maker(doc), {note, starred, call: record.kind === 'call',
      listen: entry.aloud?.() || null,
      edit: noteEditor() && (starred || !!note) ? () => editFrom(entry) : null,
      tags: entry.tags && tagging()?.offered() ? () => tagging().edit(key, entry.node, record.excerpt || '') : null,
      star: () => { const now = entry.star(); if (validStar(now)) void set(now, !isStarred(now.key)); },
      reply: entry.reply || (replies ? () => replyTo(star, record, text) : null), waiting: !!replies?.waiting?.(key),
      copy: () => void copyItem(key, record, doc), copyText: entry.copySource ? () => void copyCurrent(entry, doc) : null,
      large: entry.large, remove: event => void deleteItemNote(key, event),
      titles: {large: 'Read the whole message in the large reader over the list (as a press and hold on the row does)'}});
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.listItem,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Builds the stable shell and action handlers of one keyed ★ row. Actions read the row's current entry and body by key. Where the page has the tags its two ⋯ menus offer 🏷 Tags (the tags panel for this item's key). Its hidden desktop 🔊 reads this item and then the rest of the list, shown by paintListRow only for a speakable entry, and opening either ⋯ reads that entry's saved copy ahead of the tap. Its head, Show, note disclosure, reader and native menus stay mounted on unrelated changes; paintListRow patches the affected parts only.,
  // ]
  function listItem(key, owner) {
    const doc = owner.host.ownerDocument, el = maker(doc), li = el('li', undefined, 'opc-stars-item');
    li.dataset.key = key;
    const head = el('button', undefined, 'opc-stars-head'); head.type = 'button';
    const line = el('span', undefined, 'opc-stars-line'), excerpt = el('span', undefined, 'opc-stars-excerpt'), where = el('span', undefined, 'opc-stars-where');
    head.append(line, excerpt, where);
    const row = {key, owner, li, head, line, excerpt, where, el};
    const toggle = () => {
      owner.anchor = key;
      if (owner.open.has(key)) owner.open.delete(key); else { owner.open.add(key); loadBody(key); }
      paintList(true, [key]);
    };
    head.addEventListener('click', toggle);
    const heading = el('div', undefined, 'opc-stars-heading'); heading.append(head); li.append(heading);
    // Both Shows are the same action. The top one is head's SIBLING: a button inside head would be invalid HTML and
    // would also toggle the entry. The shared grid lends only its top-right cells to Show and ⋯, keeping the excerpt full width.
    const act = (label, cls, fn, title, parent) => { const b = el('button', label, 'opc-stars-action ' + cls); b.type = 'button'; b.title = title; if (fn) b.addEventListener('click', fn); parent?.append(b); return b; };
    const show = parent => {
      const button = act('Show ', 'opc-stars-show', () => void owner.show?.(key, adoptedEntry(key) || row.entry),
        'Show in conversation: open its conversation read-only at exactly this item; Send and your draft stay as they are', parent);
      const outgoing = el('span', '↗', 'opc-stars-outgoing'); outgoing.setAttribute('aria-hidden', 'true'); button.append(outgoing); button.setAttribute('aria-label', 'Show in conversation');
      return button;
    };
    const topShow = show(heading);
    const entryNow = () => adoptedEntry(key) || row.entry;
    const kept = () => {
      const held = owner.bodies.get(key)?.data;
      return held?.body?.kind !== 'call' && (held?.entry?.availability || entryNow().availability) !== 'oversize' &&
        typeof held?.body?.text === 'string' ? held.body.text : '';
    };
    // Each action once, for the bottom row, its ⋯ and the top row's ⋯ alike.
    const editIt = () => {
      editNote(key, entryNow(), () => {
        if (list !== owner) return;
        owner.open.delete(key); paintList(false, [key]);
        // Saving from this row is an explicit request to read its note, even if Dan scrolled the row away meanwhile.
        if (!owner.dirty && !holdsList(owner)) {
          const anchor = listAnchor(); renderListNote(owner.rows.get(key)); restoreListAnchor(anchor);
        }
      }, {text: kept()});
    };
    const starIt = (ask = false) => {
      const entry = entryNow();
      if (!isStarred(key)) return void set({key}, true).then(ok => {
        if (ok && list === owner && owner.gone.delete(key)) paintList(false, [key], true);
      });
      if (ask && !unstarAsked(entry)) return;
      owner.gone.set(key, entry); void set({key}, false);
    };
    const copy = () => void copyItem(key, entryNow(), doc), reply = () => replyTo({key}, entryNow(), kept()),
      remove = event => void deleteItemNote(key, event), removeBoth = () => void removeStarAndNote(key, entryNow());
    // 🏷 Tags: the tags panel (item-tags.js) for this item, standing by its heading.
    const tagIt = () => void tagging()?.edit(key, heading, what(entryNow()));
    const topListen = act('🔊', 'opc-stars-entry-listen', () => owner.listenFrom(key), 'Read aloud: this item, then on through the list as it shows', heading);
    topListen.setAttribute('aria-label', 'Read aloud'); topListen.hidden = true;
    topListen.addEventListener('pointerdown', () => { if (owner.speakable(key)) loadBody(key); });
    row.topListen = topListen;
    const topMore = act('⋯', 'opc-stars-entry-more', null, '', heading), topMenu = entryMenu(topMore, [], doc);
    topMenu.classList.add('opc-stars-entry-menu'); li.append(topMenu);
    topMenu.addEventListener('beforetoggle', event => { if (event.newState === 'open' && owner.speakable(key)) loadBody(key); });
    li.openMenu = () => topMenu.showFrom(topMore.getClientRects().length ? topMore : topShow);
    row.noteTap = event => {
      if (openNoteLink(event)) { event.preventDefault(); return; }
      if (!owner.noteFolds && !selecting(event.currentTarget)) toggle();
    };
    row.paintMenu = (note, off, call, editor, replies, waiting) => {
      const listen = owner.speakable(key, row.entry) ? () => owner.listenFrom(key) : null, tags = tagging()?.offered() ? tagIt : null;
      const top = menuControls(el, {note, starred: !off, again: true, call, listen, edit: editor ? editIt : null, tags, star: () => starIt(true),
        reply: replies ? reply : null, waiting, copy, large: () => expandSaved(key, entryNow()), remove, removeBoth,
        titles: {star: off ? MENU_TITLES.again : 'Remove the star (asked first unless the list shows This conversation): it stays here, dimmed, until you leave ★ Starred, and ☆ Star again restores it',
          large: 'Read its saved copy in a large view over the list; Close or Escape comes back here'}});
      topMenu.paintControls(top);
      attrOf(topMore, 'title', "This entry's actions: " + top.map(b => b.textContent).join(', '));
      if (!row.actions) return;
      const {bottomMenu, more, editButton, starButton} = row;
      const controls = [
        ...(listen ? [act('🔊 Read aloud', 'opc-stars-menu-listen', listen, MENU_TITLES.listen)] : []),
        ...(replies ? [act('↩ Reply', 'opc-stars-reply', reply, MENU_TITLES.reply(call))] : []),
        ...(tags ? [act('🏷 Tags', 'opc-stars-menu-tags', tags, MENU_TITLES.tags)] : []),
        act('Copy for Manager', 'opc-stars-copy', copy, MENU_TITLES.copy),
        ...(note ? [act('Delete note', 'opc-stars-note-delete', remove, MENU_TITLES.remove)] : []),
        act('Remove star and delete note', 'opc-stars-menu-both', removeBoth, MENU_TITLES.both)];
      if (replies) controls[listen ? 1 : 0].dataset.waiting = String(waiting);
      bottomMenu.paintControls(controls);
      attrOf(more, 'title', 'More entry actions: ' + (listen ? 'Read aloud, ' : '') + (replies ? 'Reply, ' : '') + (tags ? 'Tags, ' : '') + 'Copy for Manager' + (note ? ', Delete note' : '') + ', Remove star and delete note');
      if (editButton) attrOf(editButton, 'title', (note ? 'Edit your note' : 'Add a note') +
        ': as many lines as you like, shown on this entry' + (off ? '; it is kept while unstarred' : ''));
      textOf(starButton, off ? '☆ Star' : '★ Unstar');
      attrOf(starButton, 'title', off ? MENU_TITLES.again : 'Unstar: it stays here until you leave this pane, and its saved copy is kept');
    };
    row.buildActions = editor => {
      const actions = el('div', undefined, 'opc-stars-actions');
      show(actions);
      const editButton = editor ? act('Note', 'opc-stars-note-edit', editIt, '', actions) : null;
      const starButton = act('', 'opc-stars-toggle', () => starIt(), '', actions);
      const more = act('⋯', 'opc-stars-more', null, '', actions), bottomMenu = entryMenu(more, [], doc);
      actions.append(bottomMenu);
      const collapse = act('▴', 'opc-stars-collapse', event => {
        const items = owner.items;
        items.scrollTop += Math.round(head.getBoundingClientRect().top - items.getBoundingClientRect().top - 8);
        toggle();
        if (event.detail === 0) head.focus({preventScroll: true});
      }, 'Collapse this entry and bring its heading into view to carry on down the list', actions);
      collapse.setAttribute('aria-label', 'Collapse entry');
      Object.assign(row, {actions, bottomMenu, more, editButton, starButton});
    };
    return row;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.paintListRow,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Patches one keyed Starred row while retaining its heading menus reader and note nodes. User messages recognized by the existing Desk-stamp parser gain cobalt and burnt-orange presentation, a compact ruling summary and sibling View links opening exact DR ids. Ordinary rows and saved source stay unchanged; tags notes reading and actions keep their existing owners.,
  // ]
  function paintListRow(row, entry, noted) {
    const {key, owner, li, head, line, excerpt, where, el} = row, doc = li.ownerDocument;
    const off = (noted || owner.gone.has(key)) && !isStarred(key), opened = owner.open.has(key);
    const note = noteOf(key, entry.note), pending = noteStatus(key);
    const flag = (name, on) => { if (on) attrOf(li, 'data-' + name, on); else li.removeAttribute('data-' + name); };
    flag('unstarred', off && 'true'); flag('noted', noted && 'true'); flag('open', opened && 'true'); flag('note-pending', pending);
    flag('desk', deskEntries(entry).length && 'true');
    attrOf(li, 'data-kind', entry.kind || 'message');
    attrOf(head, 'aria-expanded', String(opened));
    attrOf(head, 'title', opened ? 'Close this entry' : 'Open it: the saved copy, kept whole when you starred it, and its buttons');
    if (row.entry !== entry) {
      const old = row.entry;
      if (!old || old.kind !== entry.kind || old.role !== entry.role || old.tool !== entry.tool || old.status !== entry.status ||
          JSON.stringify(old.label) !== JSON.stringify(entry.label)) {
        if (line.firstChild) line.firstChild.replaceWith(entryWhat(entry, el)); else line.append(entryWhat(entry, el));
      }
      if (!old || old.kind !== entry.kind || old.time !== entry.time || old.pinned_at !== entry.pinned_at || old.noted !== entry.noted || !!old.note !== !!entry.note) {
        const when = entryWhen(entry, el);
        if (line.children.length > 1) line.lastChild.replaceWith(when); else line.append(when);
      }
      const decisions = deskEntries(entry);
      textOf(excerpt, decisions.length ? decisions.map(item => 'ℹ️ ' + (item.title || item.id) +
        (item.program ? ' · ' + item.program : '')).join('\n') : entry.excerpt || '(no text)');
      if (decisions.length && !row.deskLinks) {
        row.deskLinks = el('div', undefined, 'opc-stars-desk-links');
        for (const item of decisions) {
          const link = el('a', 'View ↗', 'opc-desk-view'); link.href = '/glimpse.html?handle=' + encodeURIComponent(item.id);
          link.title = 'Open ' + item.id + ' in View';
          link.addEventListener('click', event => {
            event.stopPropagation();
            if (event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
            const win = doc.defaultView || globalThis, open = win.opcHandleLinks?.openInView || win.opcOpenInView;
            if (open) { event.preventDefault(); open(item.id, {node: link}); }
          });
          row.deskLinks.append(link);
        }
        li.insertBefore(row.deskLinks, li.children[1]);
      } else if (!decisions.length && row.deskLinks) { row.deskLinks.remove(); row.deskLinks = null; }
    }
    textOf(where, place(entry) + (off ? ' · unstarred' : ''));
    Object.assign(row, {entry, noted});
    // The item's tag chips (item-tags.js), in a box of its own under the heading; an untagged row has none.
    const tagBox = tagging()?.chips(key, row.tagBox || null, doc) || null;
    if (tagBox) { row.tagBox = tagBox; if (tagBox.parentNode !== li) li.insertBefore(tagBox, li.children[1]); }
    else row.tagBox?.remove();
    if (row.note !== note) {
      if (note) {
        if (!row.noteText) {
          const shown = el('div', undefined, 'opc-stars-note'), text = el('div', undefined, 'opc-stars-note-text opc-note-md');
          shown.append(text); shown.addEventListener('click', row.noteTap);
          const folds = owner.noteFolds;
          if (folds) {
            const fold = li.noteFold = globalThis.opcSeenLatest.noteDisclosure(folds, shown, () => key, 'opc-stars-note-fold');
            fold.open = folds.overrides.get(key) ?? folds.open;
          }
          row.noteBox = li.noteFold || shown;
          row.noteText = text;
        }
        if (!row.noteBox.parentNode) li.insertBefore(row.noteBox, li.children[tagBox ? 2 : 1]);
        row.noteText._noteSource = undefined;
        row.noteText.dataset.rendering = 'text';
        row.noteText.removeAttribute('title');
        textOf(row.noteText, note); li.noteFold?.paintNoteFold(note);
        owner.observer?.observe(row.noteText);
      } else if (row.noteText) {
        owner.observer?.unobserve(row.noteText);
        row.noteBox.remove();
      }
      row.note = note;
    }
    const editor = !!noteEditor(), replies = replyView(), waiting = !!replies?.waiting(key);
    const got = owner.bodies.get(key) || (opened ? loadBody(key) : null);
    const oldActions = row.actions;
    if (opened) {
      if (!row.actions) row.buildActions(editor);
      if (row.actions.parentNode !== li) li.insertBefore(row.actions, li.lastChild);
      if (!row.reader || row.got !== got || row.hadData !== !!got?.data || row.error !== got?.error) {
        row.reader?.remove();
        row.reader = null;
        if (got?.data) row.reader = got.box ||= savedReader(key, entry, got, doc, false);
        else {
          const reader = row.reader = el('div', undefined, 'opc-stars-reading');
          reader.append(el('p', got?.error || 'Reading the saved copy…', 'opc-stars-saved-note'));
          if (got?.live?.label) reader.append(el('p', got.live.label + (got.live.text ? ' — ' + got.live.text : ''), 'opc-stars-saved-note'));
        }
        Object.assign(row, {got, hadData: !!got?.data, error: got?.error});
      }
      if (row.reader.parentNode !== li) {
        if (got?.data) paintReading(row.reader);
        li.insertBefore(row.reader, row.actions);
      }
    } else {
      row.reader?.remove();
      row.actions?.remove();
    }
    const listenable = owner.speakable(key, entry); if (row.topListen.hidden === listenable) row.topListen.hidden = !listenable;
    const menu = JSON.stringify([!!note, off, entry.kind, editor, !!replies, waiting, listenable, !!tagging()?.offered()]);
    if (row.menu !== menu || oldActions !== row.actions) {
      row.menu = menu;
      row.paintMenu(note, off, entry.kind === 'call', editor, replies, waiting);
    }
    tagging()?.row?.(key, li);  // optional transient picker presentation; the existing keyed shell stays in place
  }
  // handle-links.js's hold, finger slop and swallowed click (seen-latest.js wireHold's too), and how long a lift waits for
  // the click it may still end in before the menu opens anyway.
  const HOLD_MS = 450, HOLD_SLOP = 10, SWALLOW_MS = 500, LIFT_MS = 300;
  // @beacon[
  //   id=opc-pane@opcItemStars.holdEntries,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Press and hold on an entry head opens the permanent key's current mounted menu at lift. The list keeps its existing hold timing, movement and scroll cancellation, swallowed ending click, and note or handle exclusions; only the row lookup now uses the keyed owner.,
  // ]
  function holdEntries({items, rows}, doc) {
    const win = doc.defaultView, h = {press: null, until: 0, key: null, timer: null};
    const release = () => {
      const p = h.press; if (!p) return;
      clearTimeout(p.timer); p.head.removeAttribute('data-stars-press'); delete p.li.dataset.held; h.press = null;
      if (p.fired) h.until = performance.now() + SWALLOW_MS;  // the click this press may still end in
    };
    const cancel = () => { release(); clearTimeout(h.timer); h.key = h.timer = null; };
    const open = () => {
      const key = h.key; clearTimeout(h.timer); h.key = h.timer = null;
      rows.get(key)?.li.openMenu?.();
    };
    const down = event => {
      cancel();
      if (event.pointerType === 'mouse' || !event.isPrimary || event.button !== 0) return;
      const head = event.target?.closest?.('.opc-stars-head'), li = head?.parentElement?.parentElement;
      if (!head || !li?.openMenu || li.parentElement !== items || globalThis.opcHandleLinks?.handleAt?.(event.clientX, event.clientY)) return;
      const p = h.press = {id: event.pointerId, x: event.clientX, y: event.clientY, head, li, key: li.dataset.key, fired: false, scroll: items.scrollTop};
      head.setAttribute('data-stars-press', '');
      p.timer = setTimeout(() => {
        if (h.press !== p) return;
        p.fired = true; h.until = performance.now() + SWALLOW_MS; li.dataset.held = 'true';
        try { win.navigator.vibrate?.(10); } catch (_) { /* optional */ }
        doc.getSelection?.()?.removeAllRanges();
      }, HOLD_MS);
    };
    const move = event => { const p = h.press; if (p && event.pointerId === p.id && Math.hypot(event.clientX - p.x, event.clientY - p.y) > HOLD_SLOP) cancel(); };
    const up = event => {
      const p = h.press; if (!p || event.pointerId !== p.id) return;
      release();
      if (p.fired) { h.key = p.key; h.timer = setTimeout(open, LIFT_MS); }
    };
    const lost = event => { if (h.press && event.pointerId === h.press.id) cancel(); };
    // The click a fired hold ends in opens the menu instead of the entry (and nothing else hears it); a tap in a menu,
    // which sits in its row, is that menu's.
    const click = event => {
      if (performance.now() >= h.until || event.target?.closest?.('.opc-stars-menu')) return;
      h.until = 0; event.preventDefault(); event.stopImmediatePropagation();
      if (h.key) open();
    };
    const scrolled = () => { const p = h.press; if (p && Math.abs(items.scrollTop - p.scroll) > HOLD_SLOP) cancel(); };
    const menu = event => { if (h.press || performance.now() < h.until) event.preventDefault(); };  // Android's own long-press menu
    items.addEventListener('pointerdown', down);
    items.addEventListener('click', click, true);
    items.addEventListener('scroll', scrolled, {passive: true});
    items.addEventListener('contextmenu', menu);
    win.addEventListener('pointermove', move, true); win.addEventListener('pointerup', up, true); win.addEventListener('pointercancel', lost, true);
    return () => {
      cancel(); win.removeEventListener('pointermove', move, true); win.removeEventListener('pointerup', up, true); win.removeEventListener('pointercancel', lost, true);
    };
  }
  function rememberedList() {
    try { const kept = JSON.parse(localStorage.getItem(LIST_KEY)); return kept && typeof kept === 'object' ? kept : {}; } catch (_) { return {}; }
  }
  function rememberList() {
    try { localStorage.setItem(LIST_KEY, JSON.stringify({scope: list.scope, kinds: list.kinds, sort: list.sort, deskOnly: list.deskOnly})); } catch (_) { /* display preference only */ }
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.openList,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=Mounts the shared keyed Starred list on either host with its existing scope sort star/note choices readers note folds tag bar and reading holds. A remembered Desk toggle narrows the same starred or noted pool through the existing stamp parser, without a new entry kind store or read. The items playlist follows that same filtered list; saved bodies still load only through loadBody.,
  // ]
  function openList({host, overlay = null, corner = null, scope = null, here = null, show = null} = {}) {
    if (!host) return false;
    closeList();
    const doc = host.ownerDocument, el = maker(doc), kept = rememberedList();
    list = {host, overlay, corner, scope: scope || (SCOPES.some(([value]) => value === kept.scope) ? kept.scope : 'all'), kinds: ['starred', 'noted', 'none'].includes(kept.kinds) ? kept.kinds : 'both', sort: kept.sort === 'date' ? 'date' : 'manager',
      filter: '', deskOnly:kept.deskOnly === true, here, show, open: new Set(), bodies: new Map(), reading: new Map(), gone: new Map(), rows: new Map(),
      patches: new Set(), dirty: false, pressed: false, anchor: null, where: null};
    const panel = el('div', undefined, 'opc-stars-panel'), top = el('div', undefined, 'opc-stars-top');
    const scopes = el('div', undefined, 'opc-stars-scopes'), kinds = el('div', undefined, 'opc-stars-kinds'), filter = el('input', undefined, 'opc-stars-filter');
    scopes.setAttribute('role', 'radiogroup'); scopes.setAttribute('aria-label', 'Which stars');
    for (const [value, label] of SCOPES) {
      const named = value === 'conversation', b = el('button', named ? undefined : label); b.type = 'button'; b.dataset.scope = value; b.setAttribute('role', 'radio');
      // This conversation says which one it is, on a very small second line (paintHere).
      if (named) {
        const name = el('span', undefined, 'opc-stars-scope-name'), head = el('span', '', 'opc-stars-scope-name-head'), tail = el('span', '', 'opc-stars-scope-name-tail');
        name.hidden = true; name.append(head, tail); b.dataset.title = ''; b.classList.add('opc-stars-scope-here');
        b.append(el('span', label, 'opc-stars-scope-label'), name);
        Object.assign(list, {hereButton: b, hereName: name, hereHead: head, hereTail: tail});
      }
      b.addEventListener('click', () => { list.scope = value; list.anchor = null; rememberList(); paintList(true); }); scopes.append(b);
    }
    kinds.setAttribute('role', 'group'); kinds.setAttribute('aria-label', 'Independent starred and noted filters; both off shows nothing');
    for (const [value, label, title] of KINDS) {
      const b = el('button', label); b.type = 'button'; b.dataset.kind = value; b.title = title;
      b.addEventListener('click', () => {
        const other = value === 'starred' ? 'noted' : 'starred';
        list.kinds = list.kinds === 'both' ? other : list.kinds === value ? 'none' : list.kinds === 'none' ? value : 'both';
        list.anchor = null; rememberList(); paintList(true);
      });
      kinds.append(b);
    }
    const deskFilter = el('button', '⚖️ Desk', 'opc-stars-desk-filter'); deskFilter.type = 'button';
    deskFilter.title = 'Show only Desk decisions among the starred or noted items';
    deskFilter.setAttribute('aria-pressed', String(list.deskOnly));
    deskFilter.addEventListener('click', () => { list.deskOnly = !list.deskOnly; deskFilter.setAttribute('aria-pressed', String(list.deskOnly)); list.anchor = null; rememberList(); paintList(true); });
    filter.type = 'search'; filter.placeholder = 'Filter'; filter.autocomplete = 'off'; filter.spellcheck = false; filter.setAttribute('aria-label', 'Filter the starred items');
    filter.addEventListener('input', () => { list.filter = filter.value; list.anchor = null; paintList(); });
    const sort = el('select', undefined, 'opc-stars-sort'); sort.setAttribute('aria-label', 'Sort Starred');
    sort.title = 'Manager session: newest family first, primary then letters, items earliest first. Date: newest star first; noted lists use the note’s last change. Missing dates fall back to the message time.';
    for (const [value, label] of [['manager', 'Manager session'], ['date', 'Date · newest']]) { const option = el('option', label); option.value = value; sort.append(option); }
    sort.value = list.sort;
    sort.addEventListener('change', () => { list.sort = sort.value; list.anchor = null; rememberList(); paintList(true); });
    const clear = el('button', '🧹', 'opc-stars-clear'); clear.type = 'button';
    clear.title = 'Clear greyed-out entries from this view now; no stars, notes or saved copies change'; clear.setAttribute('aria-label', 'Clear greyed-out entries');
    clear.addEventListener('click', () => {
      for (const row of list.items.querySelectorAll('.opc-stars-item[data-unstarred="true"]')) list.gone.set(row.dataset.key, null);
      paintList(true, [], true);
    });
    const items = el('ol', undefined, 'opc-stars-items'), empty = el('p', '', 'opc-stars-empty'), count = el('span', '', 'opc-stars-count');
    const unavailable = el('p', 'Starred list unavailable', 'opc-stars-empty opc-stars-unavailable'), group = el('li', '', 'opc-stars-group'), tail = el('li');
    unavailable.hidden = true; unavailable.setAttribute('role', 'status');
    group.title = 'Items you unstarred that still carry a note: tap an entry for its saved copy, Note, Delete note, or ☆ Star to restore it exactly';
    tail.setAttribute('aria-hidden', 'true'); tail.style.flex = 'none';
    top.append(el('strong', '★ Starred', 'opc-stars-title'), count, clear, ...(corner ? [corner] : []), scopes, deskFilter, kinds, sort, filter);
    panel.append(top, items, empty, unavailable);
    if (globalThis.opcSeenLatest?.roundNoteFolds) {
      const actions = el('div', undefined, 'round-note-actions');
      actions.setAttribute('role', 'group'); actions.setAttribute('aria-label', 'Starred notes');
      for (const [mode, title] of [['collapse', 'Collapse all'], ['expand', 'Expand all']]) {
        const b = el('button', title); b.type = 'button'; b.dataset.noteFold = mode;
        b.setAttribute('aria-label', title + ' notes'); actions.append(b);
      }
      panel.insertBefore(actions, items);
      list.noteFolds = globalThis.opcSeenLatest.roundNoteFolds(items);
    }
    const owner = list, Observer = doc.defaultView?.IntersectionObserver;
    Object.assign(list, {count, scopes, kindBox: kinds, filterBox: filter, items, empty, unavailable, group, tail});
    if (Observer) list.observer = new Observer(entries => {
      paintVisibleNotes(owner, entries.filter(item => item.isIntersecting).map(item => item.target));
    }, {root: items});
    else items.addEventListener('scroll', () => paintVisibleNotes(owner), {passive: true});
    if (list.noteFolds) list.noteFolds.onLayout = () => paintVisibleNotes(owner);
    // The tag bar (item-tags.js), under the head: it filters this mount through scoped, and tags its rows by key.
    list.tagBar = tagging()?.bar(doc, {
      items,
      repaint: (keys, structure) => { if (list === owner) paintList(false, keys, structure); },
      refilter: () => { if (list === owner) { owner.anchor = null; paintList(true); } },
      shown: () => list === owner ? [...owner.rows.keys()] : [],
      label: key => { const entry = adoptedEntry(key) || owner.rows.get(key)?.entry; return entry ? what(entry) : ''; },
    }) || null;
    if (list.tagBar) top.after(list.tagBar.node);
    host.replaceChildren(panel);
    // A press inside holds repaints until it ends, wherever the finger lifts (the document hears every lift).
    host.onpointerdown = () => { if (list) list.pressed = true; };
    list.release = () => {
      if (list !== owner || !owner.pressed) return;
      owner.pressed = false;
      if (owner.dirty) paintList(); else paintVisibleNotes(owner);
    };
    for (const type of ['pointerup', 'pointercancel']) doc.addEventListener(type, list.release, true);
    // A selection's end lets a held reader, then a held list, catch up.
    list.selection = () => {
      if (!list) return;
      for (const box of host.querySelectorAll('.opc-stars-reading')) if (readerBoxes.get(box)?.deferred) paintReading(box);
      if (list.dirty) paintList(); else paintVisibleNotes(owner);
    };
    doc.addEventListener('selectionchange', list.selection);
    // ---- B2 · Starred listening (UnitSpec §6.1): the ★ list's own walk for the one Read Aloud player. Each function reads
    // this mount as ownList, so a replacement list leaves them inert; an entry's body is read only through loadBody, and
    // nothing here writes a star, a note, a mark or a round-read.
    const ownList = list;
    function starReadingKey(key) {
      const m = /^item:(?:claude:cc-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:\/agent-[A-Za-z0-9_-]{1,256})?|antigravity:agy-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})|opencode:(ses_[A-Za-z0-9]{8,64}))@([A-Za-z0-9_-]{1,200})$/.exec(String(key));
      return m ? {backend: m[1] ? 'claude' : m[2] ? 'antigravity' : 'opencode', conversation: m[1] || m[2] || m[3], message: m[4], part: 'text'} : null;
    }
    // The entry alone: a reading key, not a tool call, and not a partly kept saved copy (as kept() reads availability).
    function speakable(key, entry = adoptedEntry(key) || ownList.gone.get(key)) {
      return list === ownList && !!entry && !!starReadingKey(key) && entry.kind !== 'call' && entry.availability !== 'oversize';
    }
    // The speakable entries exactly as paintList shows them: its effective scope, the stars then the 📝 group.
    function showing() {
      if (list !== ownList) return [];
      const here = ownList.here?.() || {}, groups = scoped(here, ownList.shown) || {}, out = [];
      for (const pair of [...(groups.starred || []), ...(groups.noted || [])]) if (speakable(pair[0], pair[1])) out.push(pair);
      return out;
    }
    // One reading of a starred entry: the conversation label and the message's own time are the lead-in's facts, and the
    // playlist is this mount's walk from that entry. No settings and no contextQuery: ownSettings() and the no-context path.
    function itemSpec(key, entry, data) {
      const index = managerIndex(entry), title = index ? 'Manager-Session-' + index : entry.label?.title || entry.label?.role || '';
      return {...starReadingKey(key), text: savedText(data?.body, (data && data.entry) || entry), title,
        speaker: entry.role === 'user' ? 'the user' : title ? 'the assistant (' + title + ')' : 'the assistant',
        time: Number.isFinite(entry.time) ? entry.time : null, itemKey: key, readKey: null, contextQuery: null,
        contextNote: 'without the conversation (a starred item)', playlist: itemsPlaylist(key)};
    }
    // @beacon[
    //   id=opc-pane@starredListening,
    //   slice_labels=opc-pane,opc-marks,
    //   kind=ast,
    //   comment=The ★ list's items playlist for the one Read Aloud player: the speakable entries exactly as the list shows them (scope, kinds, filter, sort), next and previous from the current entry or its remembered place, bodies read only for the opened and the prepared entry; listening marks and writes nothing.,
    // ]
    function itemsPlaylist(fromKey) {
      const from = starReadingKey(fromKey);
      let at = Math.max(0, showing().findIndex(pair => pair[0] === fromKey));
      // The current key's place while it still shows (a dimmed row the list's own Unstar keeps included); every call sets
      // `at` so the walk resumes where the entry last was once it stops showing.
      const place = () => {
        const rows = showing(), i = rows.findIndex(pair => pair[0] === fromKey);
        if (i >= 0) at = i;
        return {rows, i};
      };
      const neighbour = (rows, i, direction) => {
        const previous = direction === 'previous', index = i >= 0 ? i + (previous ? -1 : 1) : at - (previous ? 1 : 0);
        return rows[index] || null;
      };
      const specOf = (key, entry) => {
        const slot = loadBody(key);
        return Promise.resolve(slot.ready).then(() => slot.data ? itemSpec(key, entry, slot.data) : null, () => null);
      };
      return {kind: 'items',
        state() {
          if (list !== ownList) return null;
          const {rows, i} = place(), next = neighbour(rows, i, 'next'), previous = neighbour(rows, i, 'previous');
          return {position: i >= 0 ? i + 1 : null, count: rows.length, previous: !!previous, next: !!next, more: null,
            upcoming: next ? starReadingKey(next[0]) : null,
            labels: {previous: '◂ Previous', next: next ? 'Next ▸' : 'End of the list', markNext: null}};
        },
        prepare() {
          if (list !== ownList) return Promise.resolve(null);
          const {rows, i} = place(), next = neighbour(rows, i, 'next');
          return next ? specOf(next[0], next[1]) : Promise.resolve(null);
        },
        go({direction, open: publish} = {}) {
          if (list !== ownList) return Promise.resolve('');
          const previous = direction === 'previous', {rows, i} = place(), entry = neighbour(rows, i, direction);
          if (!entry) return Promise.resolve(previous ? '' : 'End of the list');
          const slot = loadBody(entry[0]);
          return Promise.resolve(slot.ready).then(() => {
            if (!slot.data) throw new Error(slot.error || 'saved copy unavailable');
            publish(itemSpec(entry[0], entry[1], slot.data), '');
            return '';
          });
        },
        leadIn(next) {
          const other = next || {};
          const same = !!from && other.backend === from.backend && other.conversation === from.conversation && other.message === from.message;
          return {time: Number.isFinite(other.time) ? other.time : null, conversation: other.title || null, document: null,
            modifiedAt: null, section: null, transition: same ? 'start' : 'next', below: null};
        }};
    }
    // Open this entry's reading now when its saved copy is held (inside the tap, the element stays unlocked), else when the
    // slot this tap started settles; a failed first read opens the entry, whose reader says the saved copy is unavailable.
    function listenFrom(key) {
      if (list !== ownList) return;
      const entry = adoptedEntry(key) || ownList.gone.get(key);
      if (!entry) return;
      const start = data => { globalThis.opcReadAloud?.open(itemSpec(key, entry, data)); };
      const held = ownList.bodies.get(key)?.data;
      if (held) { start(held); return; }
      const slot = loadBody(key);
      void slot.ready.then(() => {
        if (list !== ownList || ownList.bodies.get(key) !== slot) return;
        if (slot.data) start(slot.data);
        else if (slot.error) { ownList.anchor = key; ownList.open.add(key); paintList(true, [key]); }
      });
    }
    Object.assign(ownList, {speakable, listenFrom});
    list.unhold = holdEntries(list, doc);
    paintList(); void refresh();
    return true;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.aimList,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=An entry point selects scope and lights its requested kind without turning off the other. Clears Desk-only text and positive or NOT tag filters so the entrance shows what it promises, then reconciles the same keyed rows; an unchanged aim initiates no row update.,
  // ]
  function aimList({scope = null, kind = null} = {}) {
    if (!list) return false;
    const before = list.scope + list.kinds + list.filter + list.deskOnly;
    if (scope) list.scope = scope;
    if (kind && list.kinds !== kind && list.kinds !== 'both') list.kinds = list.kinds === 'none' ? kind : 'both';
    if (list.filter) list.filter = list.filterBox.value = '';
    if (list.deskOnly) { list.deskOnly = false; list.host.querySelector('.opc-stars-desk-filter')?.setAttribute('aria-pressed', 'false'); }
    const untagged = !!list.tagBar && !!tagging()?.clearFilter();  // a way in shows what it promises: no tag filter either
    if (untagged || list.scope + list.kinds + list.filter + list.deskOnly !== before) { list.anchor = null; rememberList(); paintList(true); }
    return true;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.listShown,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Leaving clears transient unstars and view-only tombstones without a store write. On show the same keyed rows catch up with queued changes and the current scope; an unchanged ready callback does not repaint rows. The existing refresh is delegated to marks.,
  // ]
  function listShown(on) {
    if (!list) return;
    if (!on) { if (list.gone.size) { list.gone.clear(); list.structure = true; } return; }
    paintList(); void refresh();
  }
  function closeList() {
    if (!list) return;
    closeExpanded({repaint: false});
    const {host, corner, release, selection, unhold, noteFolds, observer, tagBar} = list; list = null;
    tagBar?.dispose();
    observer?.disconnect();
    unhold?.();
    noteFolds?.unwire();
    for (const type of ['pointerup', 'pointercancel']) host.ownerDocument.removeEventListener(type, release, true);
    host.ownerDocument.removeEventListener('selectionchange', selection);
    host.replaceChildren(...(corner ? [corner] : [])); host.onpointerdown = null;
  }
  const readyOnce = new Promise(resolve => {
    const finish = () => {
      let kind;
      try { kind = marksKind(); } catch (_) { resolve(false); return true; }
      if (kind.gone()) { adopt(); resolve(false); return true; }
      if (kind.listKnown() || kind.status() === 'unavailable' || kind.status() === 'error') { adopt(); resolve(true); return true; }
      return false;
    };
    if (!finish()) {
      const stop = marksKind().subscribe(() => { if (finish()) stop(); });
    }
  });
  const api = {isStarred, set, subscribe, refresh,
    // available is writes usable (not an older server). The list is a separate question: listKnown().
    // ready settles true unless the kind is gone, so a cold failure can still say unavailable.
    button, paint, entries, entry: key => stars.get(key) || null, body, note, saveNote, noteOf, noted, editNote, renderNote, resolve, report, setNotifier, ready: readyOnce,
    noteLine, noteButton, itemMenu, paintNote, holdReading, noteLines: () => [...lines].filter(entry => !entry.add).map(entry => entry.node),
    noteButtons: () => [...lines].filter(entry => entry.add).map(entry => entry.node),
    openList, closeList, aimList, listShown, repaintList: () => { if (list) paintList(); }, listOpen: () => !!list, readWhole, readerOpen: () => !!bigView, closeReader: () => closeExpanded(),
    setContext(fn) { contextOf = typeof fn === 'function' ? fn : null; }};
  Object.defineProperty(api, 'available', {get: () => writesUsable()});
  globalThis.opcItemStars = api;
  // Whoever pulls first emits that projection change, so a ☆ drawn before the first read paints when it answers.
  // Status-only answers do not even enter the row reconciler.
  let seenStatus = null;
  function adopt() {
    const changed = pull();
    let status = 'loading';
    try { status = marksKind().gone() ? 'gone' : marksKind().status(); } catch (_) { status = 'unavailable'; }
    const statusChanged = status !== seenStatus;
    seenStatus = status;
    if (changed.size) emit(changed);
    else if (statusChanged) paintListStatus();
    return changed;
  }
  marksKind().subscribe(() => { adopt(); });
})();
