// ☆ item favorites in the browser: the one client of /api/item-stars, shared by the phone (/m), the desktop viewer and
// the rounds pop-up. Interface (stage 3, A ↔ B): opcItemStars.available, isStarred(key), set(star, on), subscribe(fn),
// refresh(). Pages pass a row's or call's server-stamped star {key, ref} and never build or parse a key. The module owns
// its refresh cadence (every 10 s while the page is visible, and on becoming visible) and its own short note; a 404
// (an older pane server) hides every ☆ for good. One tap, no confirmation; a failed save rolls the ★ back and says why.
// It also draws the ★ Starred list (openList) in both pages' ★ Starred pane, an unstarred item that still carries a note
// included (its 📝 group), every entry with its ⋯ menu (the phone: press and hold); each page supplies its own read-only
// reveal and says which conversation is on screen. The same ⋯ menu (entryMenu, menuControls, the actions' one handler
// each) is on every conversation entry and rounds-list row (itemMenu), for that row's item. A note
// (noteOf) belongs to a starred or an unstarred (retained) item alike, and is edited in the Edit Note window (editNote);
// noteLine shows it on the item's own row or tool bar in the conversation, and noteButton's 📝 beside a starred item's ★
// opens the window while it has none yet, both under the page's reading guard (holdReading). Every note shown whole renders
// as Markdown (renderNote); the window's Refine reads the item's own conversation (its context: the note-context route).
(function () {
  'use strict';
  const ROUTE = '/api/item-stars', CADENCE_MS = 10000, NOTE_LINE = 'opc-item-note';
  const stars = new Map(), retainedNotes = new Map(), listeners = new Set(), buttons = new Set(), lines = new Set(), queues = new Map();
  const retainedNoted = new Map();  // unstarred entries that carry a note, whole (the reply's retainedNoted): the ★ list's 📝 group
  const lineOf = new WeakMap(), noteRenders = new Map();  // noteRenders: a note's text → its rendered nodes (renderNote)
  const menuOf = new WeakSet();  // the ⋯ of a conversation entry or rounds row (itemMenu), painted by paint as its ☆ is
  let revision = null, loaded = false, gone = false, timer = null, contextOf = null, notifier = null, ready = null, guard = null;
  // Reply ordering (settle): a logical clock of sends and arrivals, the last whole adoption's arrival, writes in flight,
  // writes sent so far, and whether a reply was held back since the last whole adoption.
  let ticks = 0, adoptedAt = 0, writing = 0, writeEpoch = 0, behind = false;
  let retainedKnown = false;  // an older pane server sends no retainedNotes: an unstarred entry then keeps the note it had
  const readyOnce = new Promise(resolve => { ready = resolve; });

  function validStar(star) { return !!star && typeof star.key === 'string' && star.key.startsWith('item:'); }
  function emit(keys) {
    if (!keys.size) return;
    paintAll(); if (list) paintList();
    for (const fn of [...listeners]) { try { fn(new Set(keys)); } catch (e) { console.error('item stars listener', e); } }
  }
  async function call(url, init) {
    const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', ...init});
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = {error: 'unreadable reply'}; }
    if (!response.ok) { const e = new Error(data.error || 'HTTP ' + response.status); e.status = response.status; e.code = data.status; throw e; }
    return data;
  }
  // Adopt the server's active index, its retained entries' notes and (a newer server) those noted retained entries whole
  // (data.stars, data.retainedNotes, data.retainedNoted), or (only) one key's from them; answers the keys whose starred
  // state, entry or note changed.
  function adopt(data, only = null) {
    const next = data?.stars && typeof data.stars === 'object' ? data.stars : {}, changed = new Set();
    const notes = data?.retainedNotes && typeof data.retainedNotes === 'object' ? data.retainedNotes : null;
    const noted = data?.retainedNoted && typeof data.retainedNoted === 'object' ? data.retainedNoted : null;
    if (notes) retainedKnown = true;
    const keys = only !== null ? [only] : new Set([...stars.keys(), ...Object.keys(next), ...(notes ? [...retainedNotes.keys(), ...Object.keys(notes)] : []),
      ...(noted ? [...retainedNoted.keys(), ...Object.keys(noted)] : [])]);
    for (const key of keys) {
      if (!Object.hasOwn(next, key)) { if (stars.delete(key)) changed.add(key); }
      else if (JSON.stringify(stars.get(key)) !== JSON.stringify(next[key])) { stars.set(key, next[key]); changed.add(key); }
      if (noted) {
        const entry = noted[key] && typeof noted[key] === 'object' ? noted[key] : null;
        if (!entry) { if (retainedNoted.delete(key)) changed.add(key); }
        else if (JSON.stringify(retainedNoted.get(key)) !== JSON.stringify(entry)) { retainedNoted.set(key, entry); changed.add(key); }
      }
      if (!notes) continue;
      const note = typeof notes[key] === 'string' ? notes[key] : null;
      if (note === null) { if (retainedNotes.delete(key)) changed.add(key); }
      else if (retainedNotes.get(key) !== note) { retainedNotes.set(key, note); changed.add(key); }
    }
    return changed;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.settle,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Newest write wins on screen: every /api/item-stars reply carries the whole store as the server read it after that request, but replies can arrive out of order (two saves at once: two notes, a note and a star, two RA&S runs), and the server's revision only names a state (index mtime-size), it does not order two. A reply is adopted whole only when it is known to be newer than everything shown: sent after the last whole adoption arrived, with no other write of this page in flight at any moment while it travelled (asking stamps each request). Otherwise a write's reply gives only its own key (this page's writes of one key go one after another through queues, so its reply holds that key's newest), a read's reply is dropped, and once no write is in flight one fresh read (catchUp) takes the whole store again. revision follows whole adoptions only. On disk nothing can clobber: every write is a fresh read-modify-write of the one index under the store's two locks (item_stars.py _change).,
  // ]
  function settle(ask, data, key = null) {
    const arrived = ++ticks;
    if (ask.alone && ask.epoch === writeEpoch && ask.sent > adoptedAt) {
      adoptedAt = arrived; revision = typeof data.revision === 'string' ? data.revision : null;
      return adopt(data);
    }
    behind = true;
    return key !== null ? adopt(data, key) : new Set();
  }
  // A request's stamp: when it was sent, the writes sent so far, and whether no other write was in flight then.
  function asking(write) {
    if (write) { writing++; writeEpoch++; }
    return {sent: ++ticks, epoch: writeEpoch, alone: writing === (write ? 1 : 0)};
  }
  // A held-back reply is made good by one fresh read once no write is in flight (sent after every arrival, so whole).
  function catchUp() { if (behind && !writing) { behind = false; void refresh(); } }
  // One POST of a star, an unstar or a note; resolves the keys its reply changed (settle), rejects with why.
  async function write(key, body) {
    const ask = asking(true);
    try {
      const data = await call(ROUTE, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      lastNoteSave = data?.outcome ? {outcome: data.outcome, current: data.current, snapshotRevision: data.snapshotRevision,
        ...(data.keptVersionId ? {keptVersionId: data.keptVersionId} : {})} : null;
      return settle(ask, data, key);
    } catch (e) { behind = true; if (e.received === undefined) e.received = typeof e.status === 'number' && e.status > 0; throw e; }  // a replyless fetch may have landed all the same
    finally { writing--; catchUp(); }
  }
  // An item's note, starred or not ('' for none); fallback is what an unstarred entry had when an older server sends no
  // retained notes.
  function noteOf(key, fallback = '') {
    const entry = stars.get(key);
    if (entry && !entry.pending) return typeof entry.note === 'string' ? entry.note : '';
    if (retainedNotes.has(key)) return retainedNotes.get(key);
    return retainedKnown ? '' : (typeof fallback === 'string' ? fallback : '');
  }
  async function refresh() {
    if (gone) return;
    const ask = asking(false);
    try {
      const data = await call(ROUTE + (revision ? '?' + new URLSearchParams({rev: revision}) : ''));
      const first = !loaded; loaded = true; api.available = true;
      if (data.unchanged) { ++ticks; if (first) paintAll(); ready(true); return; }
      const changed = settle(ask, data);  // a read overtaken by a write or a newer reply changes nothing
      if (first) paintAll();
      emit(changed); ready(true); catchUp();
    } catch (e) {
      // An older pane server: no ☆ anywhere, for good (available stays false; nothing was ever shown).
      if (e.status === 404) { gone = true; api.available = false; stars.clear(); retainedNoted.clear(); stopCadence(); paintAll(); ready(false); }
    }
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
  //   comment=The shared optimistic ☆ setter and per-key queue with note saves; settle orders replies. Optional deleteNote on unstar sends one combined request and rolls back both projections on failure; ordinary unstar retains the note. A row ref captures saved display hints; Star again restores retained evidence without rereading. Success is silent (the ☆ is the feedback); a failure rolls back and goes to the host's status line (setNotifier).,
  // ]
  function set(star, on, {deleteNote = false} = {}) {
    if (!validStar(star) || typeof on !== 'boolean' || !api.available) return Promise.resolve(false);
    const key = star.key, clearNote = !on && deleteNote, before = queues.get(key) || Promise.resolve();
    const run = before.then(async () => {
      if (isStarred(key) === on && (!clearNote || !noteOf(key))) return true;
      const previous = stars.get(key), keptNote = retainedNotes.get(key), keptEntry = retainedNoted.get(key);
      if (on) { stars.set(key, {pending: true, kind: key.includes('/', key.indexOf('@')) ? 'call' : 'message'}); retainedNoted.delete(key); }
      // An unstarred item's note stays on screen, and a noted one stays in the ★ list (its 📝 group).
      else { stars.delete(key); if (previous?.note) { retainedNotes.set(key, previous.note); if (!previous.pending) retainedNoted.set(key, previous); } }
      if (clearNote) { retainedNotes.set(key, ''); retainedNoted.delete(key); }
      emit(new Set([key]));
      try {
        // A row's star carries its ref (read again and saved); the ★ list's Star again has none (a retained star restored).
        const fresh = on && typeof star.ref === 'string';
        const body = on ? {schemaVersion: 1, key, ...(fresh ? {ref: star.ref} : {}), starred: true} : {schemaVersion: 1, key, starred: false, ...(clearNote ? {note: ''} : {})};
        const label = fresh && contextOf ? safeLabel(contextOf()) : null;
        if (label) body.label = label;
        emit(await write(key, body));
        // Success is silent (Dan, 2026-11-21): the ☆/★ itself and the note's presence are the feedback.
        return true;
      } catch (e) {
        if (previous) stars.set(key, previous); else stars.delete(key);
        if (keptNote === undefined) retainedNotes.delete(key); else retainedNotes.set(key, keptNote);
        if (keptEntry === undefined) retainedNoted.delete(key); else retainedNoted.set(key, keptEntry);
        emit(new Set([key]));
        report((clearNote ? 'Remove star and delete note not confirmed: ' : on ? 'Star not saved: ' : 'Unstar not saved: ') + (e.message || 'unknown error'));
        return false;
      }
    });
    queues.set(key, run.catch(() => false));
    return run;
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
  //   comment=Every note shown whole renders as Markdown here (the conversation's note lines, the ★ list, and sessions.js's session-note block): opcMessageMarkdown.render with breaks (a dictated line break stays a line break), sanitized, links in a new tab, class opc-note-md for the note's own scaled headings and tight margins; without the renderer, the exact text. Rendered once per note text and cloned for each drawing (the Programs tree redraws often); a node already showing that text is left alone, so a selection in it survives. Display only: the stored note and the Edit Note window keep the source.,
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
      if (noteRenders.size >= 200) noteRenders.clear();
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
    watched = editor; unwatch = editor.subscribe(() => { paintLines(); if (list) paintList(); });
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
  // key from this page (a star still being saved, an earlier note: queues, as set), so the newest lands last on disk and
  // its reply is that key's newest on screen (settle); rejects with the server's reason.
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
    return body;
  }
  let lastNoteSave = null;
  function saveNote(key, textOrCapture) {
    const capture = noteCapture(key, textOrCapture);
    const run = (queues.get(key) || Promise.resolve()).then(async () => {
      const changed = await write(key, {schemaVersion: 1, key, ...noteBody(capture)});
      const result = lastNoteSave;
      emit(changed);
      if (result?.keptVersionId || result?.outcome === 'keptBoth' || result?.outcome === 'merged') {
        globalThis.opcNoteEditor?.noteAvailability?.(key);
        void globalThis.opcNoteEditor?.loadVersions?.(key);
      }
      return result || true;
    });
    queues.set(key, run.catch(() => false));
    return run;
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
  function clock(seconds, withDate = false) {
    if (!Number.isFinite(seconds)) return '';
    const date = new Date(seconds * 1000), today = new Date().toDateString() === date.toDateString();
    if (!Number.isFinite(date.getTime())) return '';
    return date.toLocaleString([], today && !withDate ? {hour: 'numeric', minute: '2-digit'} :
      {month: 'short', day: 'numeric', ...(withDate && date.getFullYear() !== new Date().getFullYear() ? {year: 'numeric'} : {}), hour: 'numeric', minute: '2-digit'});
  }
  // The list always identifies the item's conversation time, even in Noted-only. Missing there: the known star time,
  // explicitly labelled, never a guessed note-creation/edit time (the store has only the note's last-change stamp).
  function entryWhen(entry, el) {
    const conversation = clock(entry.time, true), starred = clock(entry.pinned_at, true);
    const when = el('span', undefined, 'opc-stars-when'), basis = conversation ? (entry.kind === 'call' ? 'called' : 'sent') : starred ? 'starred' : 'time unknown';
    // The phone needs the conversation's identity as well: numeric date + 24-hour time keeps every part on one line.
    const seconds = conversation ? entry.time : entry.pinned_at, date = new Date(seconds * 1000);
    const compact = conversation || starred ? date.toLocaleDateString([], {month: 'numeric', day: 'numeric',
      ...(date.getFullYear() !== new Date().getFullYear() ? {year: '2-digit'} : {})}) + ' ' + date.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}) : '—';
    when.append(el('span', conversation || starred || '—', 'opc-stars-date'), el('span', compact, 'opc-stars-date-short'), el('span', ' (' + basis + ')', 'opc-stars-basis'));
    const full = seconds => Number.isFinite(seconds) && Number.isFinite(new Date(seconds * 1000).getTime()) ? new Date(seconds * 1000).toLocaleString() : 'not recorded';
    when.title = 'In conversation: ' + full(entry.time) + '\nStarred: ' + full(entry.pinned_at) +
      (entry.note ? '\nNote last changed: ' + full(entry.noted) : '');
    return when;
  }
  // managerSession on a worker is its launcher's Manager, NOT this conversation. Only a saved Manager label uses it.
  // An older Manager without that field can still carry the ordinary full session name as its title.
  function managerIndex(entry) {
    const label = entry.label || {};
    if (String(label.role || '').toLowerCase() !== 'manager') return '';
    const index = /^(?:Manager-Session-)?(\d+(?:-[a-z]+)?)$/i.exec(String(label.managerSession || '').trim()) ||
      /^Manager-Session-(\d+(?:-[a-z]+)?)$/i.exec(String(label.title || '').trim());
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
      button.textContent = await copyText(text(), doc) ? '✓ Copied' : 'Copy failed';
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
  //   comment=One reader for a saved copy or a whole message, read as the tool inspector and the phone's tool view read (tool-reading.js: snapshotViews once per copy, regionView, the selection-safe paint): a call's Input and Output as two regions with size, caption and exact Copy (an archived call its preview); a message's text as Markdown by default. Toggles on top: Readable · Pretty · Raw (call) or Rendered · Source (message; shown only where they change something), Wrap, Copy of the exact copy, and ⤢ Expand (not inside the large view). Choices live by key in list.reading (an opened ★ entry) or wholeReading (got.whole: a message read whole from the rounds list, readWhole); a toggle repaints every box showing that key. Without tool-reading.js the text shows plain.,
  // ]
  function savedReader(key, entry, got, doc, expanded) {
    const el = maker(doc), {prose, parts, views} = savedViews(got), state = readingOf(key, prose, got.whole ? wholeReading : list.reading), saved = got.data?.body;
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
      'Copy the saved copy exactly: the tool, its input and its output', () => savedText(saved, entry)));
    if (!expanded) {
      const grow = el('button', '⤢ Expand', 'opc-stars-action opc-stars-expand'); grow.type = 'button';
      grow.title = 'Read it in a large view over the list; Close or Escape comes back here';
      grow.addEventListener('click', event => expandSaved(key, entry, event.detail === 0)); end.append(grow);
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
        if (part.raw !== null) head.append(copyAction(el, doc, 'Copy', 'opc-stars-region-copy', 'Copy the exact saved ' + part.label.toLowerCase(), () => part.raw));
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
  //   comment=⤢ Expand: the entry's saved copy (savedReader, the same toggles and choices as the entry) in the large reader (openBig, in the page's overlay host: full screen in the phone's #m-stars sheet, a large panel in the desktop's #item-stars, over the whole sessions page), from an opened entry's ⤢ Expand or, as ⤢ Large view, from any entry's ⋯ (a closed entry's copy is read first: loadBody, a placeholder meanwhile, a failure said in place; the entry stays closed). Close, a press outside the panel or Escape remove it and leave the list as it was, the page's other Escape handlers not hearing it; list repaints never rebuild it. Nothing is ever left in the page hidden.,
  // ]
  function expandSaved(key, entry, keyboard = false) {
    if (!list) return;
    const got = list.bodies.get(key), open = list, spec = {host: list.overlay || list.host, key, entry, keyboard, fromList: true, back: 'Back to the ★ list (Escape)', label: 'The saved copy, expanded'};
    if (got?.data) return void openBig({...spec, got});
    openBig({...spec, got: null, waiting: 'Reading the saved copy…'});
    loadBody(key).then(() => {
      const now = list === open ? open.bodies.get(key) : null;
      fillBig(key, entry, now?.data ? now : null, now?.error || 'the list was closed', 'The saved copy could not be read: ');
    });
  }
  // The large reader's layer in a host (the page's overlay host, lent to an Expand or a whole read): its top line (what, when;
  // with an item star its ☆ and 📝, the note line under the place), the reader (savedReader; got null: a placeholder that
  // fillBig replaces), Close. Escape is heard first (before the page's own) unless the Edit Note window is open over it.
  function openBig({host, key, entry, got, keyboard = false, star = null, back, label, onClose = null, fromList = false, waiting = 'Reading the whole message…'}) {
    closeExpanded({repaint: false});
    const doc = host.ownerDocument, el = maker(doc), win = doc.defaultView;
    const layer = el('div', undefined, 'opc-stars-expanded'), panel = el('div', undefined, 'opc-stars-expanded-panel');
    layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', label);
    const top = el('div', undefined, 'opc-stars-expanded-top'), line = el('span', undefined, 'opc-stars-line'), close = el('button', 'Close', 'opc-stars-action opc-stars-expanded-close');
    line.append(el('span', what(entry), 'opc-stars-what'), el('span', clock(entry.time), 'opc-stars-when'));
    close.type = 'button'; close.title = back;
    close.addEventListener('click', () => closeExpanded());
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
    const view = {key, layer, box, onKey, win, host, lent, onClose, keyboard, fromList}; bigView = view;
    host.append(layer);
    if (keyboard && got) box.querySelector('.opc-stars-regions')?.focus({preventScroll: true});
  }
  // A whole read's text, or a closed entry's saved copy, arrived (or could not be read): its reader takes the placeholder's
  // place, if that read is still open.
  function fillBig(key, entry, got, error = '', failed = 'The whole message could not be read: ') {
    const open = bigView;
    if (!open || open.key !== key || !open.box.isConnected) return;
    const doc = open.host.ownerDocument, box = got ? savedReader(key, entry, got, doc, true) : maker(doc)('div', undefined, 'opc-stars-reading');
    if (!got) box.append(maker(doc)('p', failed + error, 'opc-stars-saved-note'));
    open.box.replaceWith(box); open.box = box;
    if (open.keyboard && got) box.querySelector('.opc-stars-regions')?.focus({preventScroll: true});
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
  //   comment=A whole message read on its own (the rounds list's press-and-hold, phone and desktop) in the ★ list's large reader (openBig, the same layer as ⤢ Expand, lent the page's ★ host: full screen in the phone's #m-stars sheet, a large panel in the desktop's #item-stars pop-over, shown for it alone and hidden again on close): its text (a string, or a promise while the page reads it by position; a placeholder until it lands, a failure said in place) through savedReader with Rendered · Source, Wrap and Copy, choices kept per key while the page lives (wholeReading). With the item's stamped star {key, ref}: its ☆ (one tap stars it with its ref, as the conversation's ☆), its 📝 while starred with no note, and its note line with ✎ (noteLine), all to the one Edit Note window and repainted from the store. Successful Save from this reader's own 📝/✎ closes this full view exactly as Close does (closeExpanded, onClose runs; the rounds row's new note shows); Cancel, Escape in the window and a failed Save leave it open, and a late Save cannot close a replacement view. Close, a press outside the panel or Escape (not while the Edit Note window is open over it) also remove it and leave the page as it was; onClose then runs.,
  // ]
  function readWhole({host, text, entry = {}, star = null, keyboard = false, back = 'Back (Escape)', onClose = null} = {}) {
    if (!host) return false;
    const item = validStar(star) ? star : null, key = item ? item.key : 'whole:' + (entry.seq ?? '') + ':' + (entry.uuid || '');
    const e = {kind: 'message', ...entry};
    if (!e.label && contextOf) { const label = safeLabel(contextOf()); if (label) e.label = label; }
    const got = body => ({data: {body: {kind: 'message', text: String(body ?? '')}, entry: e}, whole: true});
    openBig({host, key, entry: e, got: typeof text === 'string' ? got(text) : null, keyboard, star: item, back, label: 'The whole message', onClose});
    if (typeof text !== 'string') Promise.resolve(text).then(value => fillBig(key, e, got(value)), error => fillBig(key, e, null, error?.message || 'unknown error'));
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
  function scoped(here, scope) {
    if (list.kinds === 'none') return {starred: [], noted: []};
    const filter = list.filter.trim().toLowerCase(), rows = new Map([...list.gone, ...entries()]);
    // A null in gone is a view-only cleared row. An active star overrides it; leaving the pane forgets it.
    const fits = ([key, e]) => !!e && (scope === 'all' || (scope === 'conversation' ? e.session === here.session :
      !!here.program && e.label?.program === here.program)) && (!filter || [what(e), e.excerpt, noteOf(key, e.note), e.label?.title, e.label?.role,
      e.label?.program, e.session].filter(Boolean).join(' ').toLowerCase().includes(filter));
    const kept = [...retainedNoted].filter(([key]) => !rows.has(key) && !isStarred(key) && !!noteOf(key)).filter(fits);
    if (list.kinds === 'noted') return {starred: [], noted: [...[...rows].filter(([key, e]) => !!e && !!noteOf(key, e.note)).filter(fits), ...kept].sort((a, b) => itemOrder(a, b, true))};
    const starred = [...rows].filter(fits).sort(itemOrder);
    return {starred, noted: list.kinds === 'both' ? kept.sort((a, b) => itemOrder(a, b, true)) : []};
  }
  // An entry's saved copy, read once per mounted list (an opened entry, or ⤢ Large view from a closed one's ⋯); answers
  // when it is in list.bodies (data or error).
  function loadBody(key) {
    const had = list.bodies.get(key);
    if (had && !had.error) return had.ready || Promise.resolve();
    const open = list, ready = body(key).then(data => { open.bodies.set(key, {data}); }, e => { open.bodies.set(key, {error: e.message || 'unknown error'}); })
      .finally(() => { if (list === open) paintList(); });
    open.bodies.set(key, {loading: true, ready});
    return ready;
  }
  function paintList(force = false) {
    if (!list) return;
    const host = list.host, doc = host.ownerDocument;
    // Never rebuilt under a finger: the press's lift repaints. Nor under a text selection in the list, which the rebuild
    // would drop: its end (selectionchange) repaints. Nor while the pane is hidden: showing it repaints (listShown). A
    // deliberate tap (open an entry, a scope) forces it. A note is edited in the Edit Note window on the page's body, outside
    // the list, so no repaint can touch it.
    if (!force && (list.pressed || selecting(list.items) || !host.getClientRects().length)) { list.dirty = true; return; }
    list.dirty = false;
    const here = list.here?.() || {}, el = maker(doc);
    // A scope with nothing to follow (no conversation on screen yet) shows All; list.scope stays, and comes back with one.
    const scope = list.shown = (list.scope === 'conversation' && !here.session) || (list.scope === 'program' && !here.program) ? 'all' : list.scope;
    // Another scope, or another conversation under a scope that follows it, is another list: it starts at its top.
    const where = scope + '\n' + (scope === 'all' ? '' : scope === 'program' ? here.program : here.session);
    if (where !== list.where) { list.where = where; list.anchor = null; list.items.scrollTop = 0; }
    // Capture BEFORE listItem moves cached readers out of the mounted rows. That temporarily shortens the live list:
    // native anchoring can move it, and even without anchoring a scrollTop read can clamp to that shorter height.
    const top = list.items.scrollTop, edge = list.items.getBoundingClientRect().top;
    const rowsBefore = [...list.items.children], tapped = rowsBefore.find(row => row.dataset.key === list.anchor);
    const visible = row => { const r = row.getBoundingClientRect(); return r.bottom > edge && r.top < edge + list.items.clientHeight; };
    // The tapped entry wins through every repaint, including loadBody's. Measure its CURRENT place each time, not the
    // old tap's offset: Dan may have scrolled while the copy loaded. Off screen, keep the row he is reading instead.
    const at = list.anchor && (tapped && visible(tapped) ? tapped : rowsBefore.find(row => row.dataset.key && visible(row)));
    const anchor = at && {key: at.dataset.key, y: at.querySelector('.opc-stars-head').getBoundingClientRect().top - edge};
    for (const button of list.scopes.children) {
      const name = button.dataset.scope;
      button.hidden = name === 'conversation' ? !here.session : name === 'program' ? !here.program : false;
      button.setAttribute('aria-checked', String(name === scope));
    }
    paintHere(here.title);
    for (const button of list.kindBox.children) button.setAttribute('aria-pressed', String(list.kinds === 'both' || list.kinds === button.dataset.kind));
    // An opened entry's reader keeps its scroll through the rebuild (read before listItem moves it; its choices are in
    // list.reading).
    const spot = reader => reader.closest('.opc-stars-reading')?.dataset.key + '\n' + reader.dataset.region;
    const places = [...list.items.querySelectorAll('.opc-stars-reader')].map(reader => [spot(reader), reader.scrollTop, reader.scrollLeft]);
    const {starred, noted} = scoped(here, scope), fragment = doc.createDocumentFragment();
    for (const [key, entry] of starred) fragment.append(listItem(key, entry, el, doc));
    // 📝 Noted, not starred: unstarred items whose note lives on, under their own heading after the stars.
    if (noted.length && list.kinds === 'both') {
      const head = el('li', '📝 Noted, not starred · ' + noted.length, 'opc-stars-group');
      head.title = 'Items you unstarred that still carry a note: tap an entry for its saved copy, Note, Delete note, or ☆ Star to restore it exactly';
      fragment.append(head);
    }
    for (const [key, entry] of noted) fragment.append(listItem(key, entry, el, doc, !isStarred(key)));
    list.items.replaceChildren(fragment); list.items.scrollTop = top;
    const readers = new Map([...list.items.querySelectorAll('.opc-stars-reader')].map(reader => [spot(reader), reader]));
    for (const [at, y, x] of places) { const reader = readers.get(at); if (reader) { reader.scrollTop = y; reader.scrollLeft = x; } }
    const rows = starred.length + noted.length;
    const noting = list.kinds === 'noted';
    list.count.textContent = list.filter.trim() ? rows + ' shown' : noting ? noted.length + ' noted' : starred.length + ' starred' + (noted.length ? ' · ' + noted.length + ' noted' : '');
    list.empty.hidden = rows > 0;
    list.empty.textContent = list.kinds === 'none' ? 'Both filters are off. Choose ★ Starred or 📝 Noted to show items.' : list.filter.trim() ? 'Nothing here matches the filter.' : (noting ? 'No notes' : 'Nothing starred') +
      {conversation: ' in this conversation', program: ' in this program', all: ''}[scope] + ' yet.' +
      (scope === 'program' ? '' : noting ? ' Star a message or tool bar, then tap its 📝.' : ' Tap ☆ on a message or tool bar to star it.');
    if (anchor) {
      const row = [...list.items.children].find(row => row.dataset.key === anchor.key), head = row?.querySelector('.opc-stars-head');
      if (head) {
        const move = Math.round(head.getBoundingClientRect().top - list.items.getBoundingClientRect().top - anchor.y);
        const goal = list.items.scrollTop + move, missing = goal - (list.items.scrollHeight - list.items.clientHeight);
        // Closing the last tall entry can remove the height that made its position possible. Just enough blank tail
        // lets it close in place rather than clamping down to the new end. Recomputed on each paint, never accumulated.
        if (missing > 0) {
          const tail = el('li'); tail.setAttribute('aria-hidden', 'true'); tail.style.flex = 'none'; tail.style.height = Math.ceil(missing) + 'px';
          list.items.append(tail);
        }
        if (move) list.items.scrollTop = goal;  // whole pixels, as keepReading; never a delayed scroll over Dan's own
      }
    }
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
  const MENU_TITLES = {copy: 'Copy a Markdown block for pasting into a Manager: what, where, when, the note, key and excerpt; nothing is sent',
    reply: call => call ? 'Reply to this tool call: say what you are answering, and the Manager gets it with a summary of this call'
      : 'Reply to this message: say what you are answering, and the Manager gets it with a summary of this turn',
    remove: 'Delete this note after confirmation; its star and saved copy stay as they are', both: 'Remove the star and delete its note with one confirmation; the saved copy is kept', again: 'Star it again: its saved copy and note come back exactly',
    star: 'Star this: one tap saves it whole in the ★ Starred list', unstar: 'Remove the star: the saved copy stays in the ★ list’s history, and ☆ Star brings it back'};
  // Copy for a Manager (Dan, 2026-11-21): success is silent — the clipboard holds it and the menu has closed; only a
  // failed copy says why, through the host's status line.
  async function copyItem(key, entry, doc) { const ok = await copyText(forManager(key, entry), doc); if (!ok) report('Copy failed'); }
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
    paintList();
  }
  // ↩ Reply from an item's record (reply.js, the page's or the page around it): star {key[, ref]}; text, when the caller
  // holds the message whole, else reply.js reads it.
  function replyTo(star, entry, text = '') {
    const replies = replyView(), label = entry.label || {}, index = managerIndex(entry), call = entry.kind === 'call';
    return !!replies?.open({star, who: call ? 'call' : entry.role === 'user' ? 'user' : 'assistant', speaker: index ? 'Manager-Session-' + index : label.title || label.role || '',
      time: entry.time ?? null, title: label.title || '', text, excerpt: entry.excerpt || '', ...(call ? {tool: entry.tool || ''} : {})});
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.menuControls,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Builds the shared item menu from caller-owned handlers: Edit/Add note star Reply Copy Large view Delete note. The ★ list alone supplies removeBoth for its one-confirmation combined action; conversation and rounds menus keep their existing actions. Missing handlers omit actions and titles overrides hover text.,
  // ]
  function menuControls(el, {note = '', starred = true, again = false, call = false, edit = null, star = null, reply = null, waiting = false, copy = null, large = null, remove = null, removeBoth = null, titles = {}} = {}) {
    const act = (label, cls, fn, title) => { const b = el('button', label, 'opc-stars-action ' + cls); b.type = 'button'; b.title = title; b.addEventListener('click', fn); return b; };
    const out = [];
    if (edit) out.push(act(note ? 'Edit note' : 'Add note', 'opc-stars-menu-note', edit, (note ? 'Edit your note' : 'Add a note') + ' in the Edit Note window'));
    if (star) out.push(act(starred ? 'Remove star' : again ? '☆ Star again' : '☆ Star', 'opc-stars-menu-star', star,
      titles.star || (starred ? MENU_TITLES.unstar : again ? MENU_TITLES.again : MENU_TITLES.star)));
    if (reply) { const b = act('↩ Reply', 'opc-stars-menu-reply', reply, MENU_TITLES.reply(call)); b.dataset.waiting = String(!!waiting); out.push(b); }
    if (copy) out.push(act('Copy', 'opc-stars-menu-copy', copy, MENU_TITLES.copy));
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
  //   comment=The one native top-layer ⋯ popover for list top/bottom menus and conversation/rounds itemMenu. The caller supplies its action buttons (the list includes combined removal) or rebuilds them at opening. Row-owned mounting retires it with its row; native outside dismissal and first-heard Escape close only the menu. Synchronous placement fits the button or phone hold anchor before paint; arrow keys navigate.,
  // ]
  function entryMenu(button, controls, doc, {mount = null} = {}) {
    const panel = maker(doc)('div', undefined, 'opc-stars-menu'), win = doc.defaultView;
    panel.id = 'opc-stars-menu-' + ++menuSerial;
    panel.setAttribute('popover', 'auto'); panel.setAttribute('role', 'menu'); panel.setAttribute('aria-label', 'Entry actions');
    button.setAttribute('popovertarget', panel.id); button.setAttribute('aria-controls', panel.id);
    button.setAttribute('aria-haspopup', 'menu'); button.setAttribute('aria-expanded', 'false'); button.setAttribute('aria-label', 'More entry actions');
    let items = [];
    const fill = list => { items = list; for (const control of items) control.setAttribute('role', 'menuitem'); panel.replaceChildren(...items); };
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
  //   comment=The ⋯ of one conversation entry (a message's head, a tool bar) or rounds-list row: the ★ list's own entry menu (entryMenu) for that row's item, by its stamped star (star(): {key, ref}; hidden while the row has none, painted by paint as its ☆ is). Built as it opens (itemControls), from the item as it is then: Edit note (Add note only where a note can be saved: starred, a star still being saved, or an item keeping its note), Remove star or ☆ Star (the row's ☆ toggle itself: set with the row's ref, never asked, the conversation and its rounds list being one conversation's view), ↩ Reply (the page's own handler for that row when it gives one, the same its ↩ calls; else replyTo from the item's record), Copy (the ★ list's block; an item never starred from describe's record), ⤢ Large view (only where the page gives one: the rounds list's own press-and-hold reader) and, only with a note, Delete note (always asked). hint(): the row's own facts for an item the index does not hold (describe). Its panel mounts in the row (the nearest article or li, never inside a tool bar's summary), so the page's tap rules there hold for it and it goes with the row; its tap never reaches what it sits in.,
  // ]
  function itemMenu(star, hint = null, {className = '', reply = null, large = null} = {}) {
    const node = document.createElement('button'), entry = {node, star, hint, reply, large, seen: false};
    node.type = 'button'; node.className = 'opc-item-more' + (className ? ' ' + className : ''); node.hidden = true; node.textContent = '⋯';
    node.title = 'This entry’s actions: its note, its star, ↩ Reply, Copy';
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
      edit: noteEditor() && (starred || !!note) ? () => editFrom(entry) : null,
      star: () => { const now = entry.star(); if (validStar(now)) void set(now, !isStarred(now.key)); },
      reply: entry.reply || (replies ? () => replyTo(star, record, text) : null), waiting: !!replies?.waiting?.(key),
      copy: () => void copyItem(key, record, doc), large: entry.large, remove: event => void deleteItemNote(key, event),
      titles: {large: 'Read the whole message in the large reader over the list (as a press and hold on the row does)'}});
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.listItem,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One starred or retained-note row: saved identity and time with sibling Show and top menu (phone head hold), a shared note disclosure and a cached reader. The note keeps its own fold state independently of the saved copy; links and text selection stay native. The head still opens the saved copy and preserves its reading anchor. Both menus share one confirmed combined removal and retain separate note/star actions.,
  // ]
  function listItem(key, entry, el, doc, noted = false) {
    const li = el('li', undefined, 'opc-stars-item'), off = (noted || list.gone.has(key)) && !isStarred(key), open = list.open.has(key), pending = noteStatus(key);
    li.dataset.key = key; li.dataset.kind = entry.kind || 'message'; if (off) li.dataset.unstarred = 'true'; if (open) li.dataset.open = 'true';
    if (noted) li.dataset.noted = 'true';
    if (pending) li.dataset.notePending = pending;  // its note on its way (RA&S in the background), then just saved
    const head = el('button', undefined, 'opc-stars-head'); head.type = 'button'; head.setAttribute('aria-expanded', String(open));
    head.title = open ? 'Close this entry' : 'Open it: the saved copy, kept whole when you starred it, and its buttons';
    const line = el('span', undefined, 'opc-stars-line'); line.append(entryWhat(entry, el), entryWhen(entry, el));
    head.append(line, el('span', entry.excerpt || '(no text)', 'opc-stars-excerpt'), el('span', place(entry) + (off ? ' · unstarred' : ''), 'opc-stars-where'));
    const toggle = () => {
      list.anchor = key;  // the entry's top stays put, opening or closing from its head
      if (list.open.has(key)) list.open.delete(key); else { list.open.add(key); loadBody(key); }
      paintList(true);
    };
    head.addEventListener('click', toggle);
    const heading = el('div', undefined, 'opc-stars-heading'); heading.append(head); li.append(heading);
    // Both Shows are the same action. The top one is head's SIBLING: a button inside head would be invalid HTML and
    // would also toggle the entry. The shared grid lends only its top-right cells to Show and ⋯, keeping the excerpt full width.
    const actions = el('div', undefined, 'opc-stars-actions');
    const act = (label, cls, fn, title, parent = actions) => { const b = el('button', label, 'opc-stars-action ' + cls); b.type = 'button'; b.title = title; if (fn) b.addEventListener('click', fn); parent?.append(b); return b; };
    const show = parent => {
      const button = act('Show ', 'opc-stars-show', () => void list.show?.(key, entry),
        'Show in conversation: open its conversation read-only at exactly this item; Send and your draft stay as they are', parent);
      const outgoing = el('span', '↗', 'opc-stars-outgoing'); outgoing.setAttribute('aria-hidden', 'true'); button.append(outgoing); button.setAttribute('aria-label', 'Show in conversation');
      return button;
    };
    const topShow = show(heading);
    const note = noteOf(key, entry.note), got = list.bodies.get(key), editor = !!noteEditor(), replies = replyView(), call = entry.kind === 'call';
    // The saved copy, when it is the message whole (read once the entry was opened): both windows show it without another read.
    const held = got?.data, kept = held?.body?.kind !== 'call' && (held?.entry?.availability || entry.availability) !== 'oversize' && typeof held?.body?.text === 'string' ? held.body.text : '';
    // Each action once, for the bottom row, its ⋯ and the top row's ⋯ alike.
    const editIt = () => {
      const opened = list;  // only this list's Note folds its entry after Save succeeds, never a newer list or another note caller
      editNote(key, entry, () => { if (list === opened) { opened.open.delete(key); paintList(true); } }, {text: kept});
    };
    const starIt = (ask = false) => {
      if (off) return void set({key}, true).then(ok => { if (ok && list) { list.gone.delete(key); paintList(); } });
      if (ask && !unstarAsked(entry)) return;
      list.gone.set(key, entry); void set({key}, false);
    };
    // Copy, ↩ Reply and Delete note are every ⋯'s own (copyItem, replyTo, deleteItemNote).
    const copyIt = () => void copyItem(key, entry, doc), replyIt = () => replyTo({key}, entry, kept), deleteIt = event => void deleteItemNote(key, event), removeBoth = () => void removeStarAndNote(key, entry);
    // ↩ Reply in the bottom row's ⋯, gold while it has a reply waiting.
    const reply = cls => { const b = act('↩ Reply', cls, replyIt, MENU_TITLES.reply(call), null); b.dataset.waiting = String(!!replies.waiting(key)); return b; };
    // The top row's ⋯ (desktop; the phone opens it by press-and-hold): every action valid without opening the entry.
    const top = menuControls(el, {note, starred: !off, again: true, call, edit: editor ? editIt : null, star: () => starIt(true),
      reply: replies ? replyIt : null, waiting: !!replies?.waiting(key), copy: copyIt, large: event => expandSaved(key, entry, event.detail === 0), remove: deleteIt, removeBoth,
      titles: {star: off ? MENU_TITLES.again : 'Remove the star (asked first unless the list shows This conversation): it stays here, dimmed, until you leave ★ Starred, and ☆ Star again restores it',
        large: 'Read its saved copy in a large view over the list; Close or Escape comes back here'}});
    const topMore = act('⋯', 'opc-stars-entry-more', null, 'This entry\'s actions: ' + top.map(b => b.textContent).join(', '), heading);
    const topMenu = entryMenu(topMore, top, doc); topMenu.classList.add('opc-stars-entry-menu');
    // Opened at the top row's right end: its ⋯, or Show where the ⋯ is hidden (the phone's press-and-hold).
    li.openMenu = () => topMenu.showFrom(topMore.getClientRects().length ? topMore : topShow);
    // A note folds independently of the saved copy. The entry head still opens the copy.
    if (note) {
      const folds = list.noteFolds, shown = el('div', undefined, 'opc-stars-note');
      shown.append(renderNote(el('div', undefined, 'opc-stars-note-text'), note));
      shown.addEventListener('click', event => {
        if (openNoteLink(event)) { event.preventDefault(); return; }
        if (!folds && !selecting(shown)) toggle();
      });
      if (folds) {
        const fold = li.noteFold = globalThis.opcSeenLatest.noteDisclosure(folds, shown, () => key, 'opc-stars-note-fold');
        fold.open = folds.overrides.get(key) ?? folds.open;
        fold.paintNoteFold(note);
        li.append(fold);
      } else li.append(shown);
    }
    // Collapsed: its head, Show, ⋯ and note; opened: its saved copy's reader, then its own bottom buttons as well.
    if (!open) { li.append(topMenu); return li; }
    if (got?.data) {
      // Built once per entry and moved through repaints: nothing is rendered again, its choices repaint in place.
      let box = list.boxes.get(key);
      if (box) paintReading(box); else list.boxes.set(key, box = savedReader(key, entry, got, doc, false));
      li.append(box);
    } else {
      const box = el('div', undefined, 'opc-stars-reading');
      box.append(el('p', got?.error ? 'The saved copy could not be read: ' + got.error : 'Reading the saved copy…', 'opc-stars-saved-note')); li.append(box);
    }
    show(actions);
    if (editor) act('Note', 'opc-stars-note-edit', editIt,
      (note ? 'Edit your note' : 'Add a note') + ': as many lines as you like, shown on this entry' + (off ? '; it is kept while unstarred' : ''));
    act(off ? '☆ Star' : '★ Unstar', 'opc-stars-toggle', () => starIt(), off ? MENU_TITLES.again : 'Unstar: it stays here until you leave this pane, and its saved copy is kept');
    // ↩ Reply on a saved message or tool call, as on the conversation's heads and tool bars, in ⋯ so the phone's row stays one line.
    const more = act('⋯', 'opc-stars-more', null, 'More entry actions: ' + (replies ? 'Reply, ' : '') + 'Copy' + (note ? ', Delete note' : '') + ', Remove star and delete note');
    const controls = [...(replies ? [reply('opc-stars-reply')] : []), act('Copy', 'opc-stars-copy', copyIt, MENU_TITLES.copy, null),
      ...(note ? [act('Delete note', 'opc-stars-note-delete', deleteIt, MENU_TITLES.remove, null)] : []),
      act('Remove star and delete note', 'opc-stars-menu-both', removeBoth, MENU_TITLES.both, null)];
    actions.append(entryMenu(more, controls, doc));
    const collapse = act('▴', 'opc-stars-collapse', event => {
      // From a long entry's bottom its head is off screen. Bring it to the top BEFORE the existing toggle takes its
      // anchor, in this same task: paintList then keeps it there (including the last entry's necessary blank tail).
      const items = list.items;
      items.scrollTop += Math.round(head.getBoundingClientRect().top - items.getBoundingClientRect().top - 8);
      toggle();
      if (event.detail === 0) [...items.children].find(row => row.dataset.key === key)?.querySelector('.opc-stars-head')?.focus({preventScroll: true});
    }, 'Collapse this entry and bring its heading into view to carry on down the list');
    collapse.setAttribute('aria-label', 'Collapse entry');
    li.append(actions, topMenu);
    return li;
  }
  // handle-links.js's hold, finger slop and swallowed click (seen-latest.js wireHold's too), and how long a lift waits for
  // the click it may still end in before the menu opens anyway.
  const HOLD_MS = 450, HOLD_SLOP = 10, SWALLOW_MS = 500, LIFT_MS = 300;
  // @beacon[
  //   id=opc-pane@opcItemStars.holdEntries,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Press-and-hold on a ★ list entry's head (a finger or pen, never a mouse: the desktop has the top row's ⋯) opens that entry's ⋯ menu (listItem's li.openMenu: the same popover, at the top row's right end), wired once per mounted list on its items. The gesture is the rounds list's (wireHold): HOLD_MS, finger still; for that press only the head's text selection and iOS callout are off (data-stars-press); movement past HOLD_SLOP, pointercancel (a scroll), or the list itself scrolling cancels. Fired, the entry is marked (data-held) and the menu opens on the LIFT, in the click that ends the press (swallowed, so the entry never also opens or closes), or LIFT_MS after the lift when no click comes: a popover shown while the finger is down is closed again by the browser's own light dismiss as it lifts. A press on a clickable handle is handle-links.js's own hold; the note (its text selection and links), Show ↗ and the ⋯ are never armed. Answers its unwiring.,
  // ]
  function holdEntries(items, doc) {
    const win = doc.defaultView, h = {press: null, until: 0, key: null, timer: null};
    const release = () => {
      const p = h.press; if (!p) return;
      clearTimeout(p.timer); p.head.removeAttribute('data-stars-press'); delete p.li.dataset.held; h.press = null;
      if (p.fired) h.until = performance.now() + SWALLOW_MS;  // the click this press may still end in
    };
    const cancel = () => { release(); clearTimeout(h.timer); h.key = h.timer = null; };
    const open = () => {
      const key = h.key; clearTimeout(h.timer); h.key = h.timer = null;
      [...items.children].find(row => row.dataset.key === key)?.openMenu?.();  // the row as it is now, repainted or not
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
    try { localStorage.setItem(LIST_KEY, JSON.stringify({scope: list.scope, kinds: list.kinds, sort: list.sort})); } catch (_) { /* display preference only */ }
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.openList,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mounts the shared ★ list with remembered filters, scope and sort, transient grey rows, saved-copy readers and independent note folds. The pinned note controls share the Rounds disclosure owner. Repaints defer during a press or selection or while hidden; the conversation scope follows and names the viewed conversation.,
  // ]
  function openList({host, overlay = null, corner = null, scope = null, here = null, show = null} = {}) {
    if (!host) return false;
    closeList();
    const doc = host.ownerDocument, el = maker(doc), kept = rememberedList();
    list = {host, overlay, corner, scope: scope || (SCOPES.some(([value]) => value === kept.scope) ? kept.scope : 'all'), kinds: ['starred', 'noted', 'none'].includes(kept.kinds) ? kept.kinds : 'both', sort: kept.sort === 'date' ? 'date' : 'manager',
      filter: '', here, show, open: new Set(), bodies: new Map(), reading: new Map(), boxes: new Map(), gone: new Map(), dirty: false, pressed: false, anchor: null, where: null};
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
      paintList(true);
    });
    const items = el('ol', undefined, 'opc-stars-items'), empty = el('p', '', 'opc-stars-empty'), count = el('span', '', 'opc-stars-count');
    top.append(el('strong', '★ Starred', 'opc-stars-title'), count, clear, ...(corner ? [corner] : []), scopes, kinds, sort, filter);
    panel.append(top, items, empty);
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
    Object.assign(list, {count, scopes, kindBox: kinds, filterBox: filter, items, empty});
    host.replaceChildren(panel);
    // A press inside holds repaints until it ends, wherever the finger lifts (the document hears every lift).
    host.onpointerdown = () => { if (list) list.pressed = true; };
    list.release = () => { if (list) { list.pressed = false; if (list.dirty) paintList(); } };
    for (const type of ['pointerup', 'pointercancel']) doc.addEventListener(type, list.release, true);
    // A selection's end lets a held reader, then a held list, catch up.
    list.selection = () => {
      if (!list) return;
      for (const box of host.querySelectorAll('.opc-stars-reading')) if (readerBoxes.get(box)?.deferred) paintReading(box);
      if (list.dirty) paintList();
    };
    doc.addEventListener('selectionchange', list.selection);
    list.unhold = holdEntries(items, doc);
    paintList(); void refresh();
    return true;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.aimList,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A Starred entry point points the mounted list at its scope and lights the requested kind without turning off the other. It clears any text filter. If nothing changes the list keeps its place.,
  // ]
  function aimList({scope = null, kind = null} = {}) {
    if (!list) return false;
    const before = list.scope + list.kinds + list.filter;
    if (scope) list.scope = scope;
    if (kind && list.kinds !== kind && list.kinds !== 'both') list.kinds = list.kinds === 'none' ? kind : 'both';
    if (list.filter) list.filter = list.filterBox.value = '';
    if (list.scope + list.kinds + list.filter !== before) { list.anchor = null; rememberList(); paintList(true); }
    return true;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.listShown,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The shared pane visibility boundary: leaving clears list.gone (transient unstars and view-only cleared-row tombstones) without a store write. On return repaint the mounted list from current marks and viewed conversation and refresh once; the page retains pane scroll as before.,
  // ]
  function listShown(on) {
    if (!list) return;
    if (!on) { list.gone.clear(); return; }
    paintList(); void refresh();
  }
  function closeList() {
    if (!list) return;
    closeExpanded({repaint: false});
    const {host, corner, release, selection, unhold, noteFolds} = list; list = null;
    unhold?.();
    noteFolds?.unwire();
    for (const type of ['pointerup', 'pointercancel']) host.ownerDocument.removeEventListener(type, release, true);
    host.ownerDocument.removeEventListener('selectionchange', selection);
    host.replaceChildren(...(corner ? [corner] : [])); host.onpointerdown = null;
  }
  function stopCadence() { clearInterval(timer); timer = null; }
  function startCadence() {
    if (gone || timer || typeof setInterval === 'undefined') return;
    timer = setInterval(() => { if (typeof document === 'undefined' || document.visibilityState !== 'hidden') void refresh(); }, CADENCE_MS);
  }
  const api = {available: false, isStarred, set, subscribe, refresh,
    // A's own members (not the A ↔ B interface): the painter, the ★ list and its reads. ready settles with `available`
    // once the store first answers (true) or an older server's 404 (false).
    button, paint, entries, entry: key => stars.get(key) || null, body, note, saveNote, noteOf, noted, editNote, renderNote, resolve, report, setNotifier, ready: readyOnce,
    noteLine, noteButton, itemMenu, paintNote, holdReading, noteLines: () => [...lines].filter(entry => !entry.add).map(entry => entry.node),
    noteButtons: () => [...lines].filter(entry => entry.add).map(entry => entry.node),
    openList, closeList, aimList, listShown, repaintList: () => { if (list) paintList(); }, listOpen: () => !!list, readWhole, readerOpen: () => !!bigView, closeReader: () => closeExpanded(),
    setContext(fn) { contextOf = typeof fn === 'function' ? fn : null; }};
  globalThis.opcItemStars = api;
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') void refresh(); });
  }
  startCadence();
  void refresh();
})();
