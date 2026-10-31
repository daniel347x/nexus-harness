// ☆ item favorites in the browser: the one client of /api/item-stars, shared by the phone (/m), the desktop viewer and
// the rounds pop-up. Interface (stage 3, A ↔ B): opcItemStars.available, isStarred(key), set(star, on), subscribe(fn),
// refresh(). Pages pass a row's or call's server-stamped star {key, ref} and never build or parse a key. The module owns
// its refresh cadence (every 10 s while the page is visible, and on becoming visible) and its own short note; a 404
// (an older pane server) hides every ☆ for good. One tap, no confirmation; a failed save rolls the ★ back and says why.
// It also draws the ★ Starred list (openList) for both pages; each page supplies its own read-only reveal.
(function () {
  'use strict';
  const ROUTE = '/api/item-stars', CADENCE_MS = 10000;
  const stars = new Map(), listeners = new Set(), buttons = new Set(), queues = new Map();
  let revision = null, loaded = false, gone = false, timer = null, contextOf = null, noteNode = null, noteTimer = null, ready = null;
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
  // Adopt the server's active index; answers the keys whose starred state or entry changed.
  function adopt(next) {
    const changed = new Set();
    for (const key of stars.keys()) if (!(key in next)) changed.add(key);
    for (const [key, entry] of Object.entries(next)) {
      if (JSON.stringify(stars.get(key)) !== JSON.stringify(entry)) changed.add(key);
    }
    stars.clear();
    for (const [key, entry] of Object.entries(next)) stars.set(key, entry);
    return changed;
  }
  async function refresh() {
    if (gone) return;
    try {
      const data = await call(ROUTE + (revision ? '?' + new URLSearchParams({rev: revision}) : ''));
      const first = !loaded; loaded = true; api.available = true;
      if (data.unchanged) { if (first) paintAll(); ready(true); return; }
      revision = typeof data.revision === 'string' ? data.revision : null;
      const changed = adopt(data.stars && typeof data.stars === 'object' ? data.stars : {});
      if (first) paintAll();
      emit(changed); ready(true);
    } catch (e) {
      // An older pane server: no ☆ anywhere, for good (available stays false; nothing was ever shown).
      if (e.status === 404) { gone = true; api.available = false; stars.clear(); stopCadence(); paintAll(); ready(false); }
    }
  }
  function isStarred(key) { return typeof key === 'string' && stars.has(key); }
  // @beacon[
  //   id=opc-pane@opcItemStars.set,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one ☆ setter every page and the rounds pop-up call with a stamped star {key, ref}: optimistic (subscribers and painted ☆ change at once), idempotent, serialized per key; starring sends the conversation's display hints (setContext); a star with no ref (the ★ list's Star again) only restores a retained one; a server failure reverts, notifies again, shows its own short note and resolves false. No confirmation.,
  // ]
  function set(star, on) {
    if (!validStar(star) || typeof on !== 'boolean' || !api.available) return Promise.resolve(false);
    const key = star.key, before = queues.get(key) || Promise.resolve();
    const run = before.then(async () => {
      if (isStarred(key) === on) return true;
      const previous = stars.get(key);
      if (on) stars.set(key, {pending: true, kind: key.includes('/', key.indexOf('@')) ? 'call' : 'message'}); else stars.delete(key);
      emit(new Set([key]));
      try {
        // A row's star carries its ref (read again and saved); the ★ list's Star again has none (a retained star restored).
        const fresh = on && typeof star.ref === 'string';
        const body = on ? {schemaVersion: 1, key, ...(fresh ? {ref: star.ref} : {}), starred: true} : {schemaVersion: 1, key, starred: false};
        const label = fresh && contextOf ? safeLabel(contextOf()) : null;
        if (label) body.label = label;
        const data = await call(ROUTE, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
        revision = typeof data.revision === 'string' ? data.revision : null;
        emit(adopt(data.stars || {}));
        showNote(on ? 'Starred · saved' : 'Unstarred · kept in the ★ list’s history', false);
        return true;
      } catch (e) {
        if (previous) stars.set(key, previous); else stars.delete(key);
        emit(new Set([key]));
        showNote((on ? 'Star not saved: ' : 'Unstar not saved: ') + (e.message || 'unknown error'), true);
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
  function paint(node, star) {
    const ok = api.available && validStar(star), on = ok && isStarred(star.key);
    node.hidden = !ok;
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
  }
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
  function showNote(text, error) {
    if (typeof document === 'undefined' || !document.body) return;
    if (!noteNode) {
      noteNode = document.createElement('div'); noteNode.className = 'opc-star-note'; noteNode.setAttribute('role', 'status');
      document.body.append(noteNode);
    }
    noteNode.textContent = text; noteNode.dataset.error = String(!!error); noteNode.hidden = false;
    clearTimeout(noteTimer); noteTimer = setTimeout(() => { noteNode.hidden = true; }, error ? 6000 : 2200);
  }
  async function note(key, text) {
    try {
      const data = await call(ROUTE, {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({schemaVersion: 1, key, note: String(text || '')})});
      revision = typeof data.revision === 'string' ? data.revision : null;
      emit(adopt(data.stars || {}));
      return true;
    } catch (e) { showNote('Note not saved: ' + e.message, true); return false; }
  }
  function body(key) { return call(ROUTE + '?' + new URLSearchParams({key})); }
  function resolve(key, reader = null) {
    return call(ROUTE + '/resolve?' + new URLSearchParams({key, ...(reader ? {reader: JSON.stringify(reader)} : {})}));
  }
  function entries() { return new Map([...stars].filter(([, entry]) => !entry.pending)); }
  // ---- the ★ Starred list (A's): one renderer for the desktop pop-over and the phone full-screen sheet. The page gives
  // the host element, where its conversation is (here() → {session, program}) and its read-only reveal (show); the list
  // reads the index only (a saved copy once an entry is opened), never pages through Programs.
  const SCOPES = [['conversation', 'This conversation'], ['program', 'This program'], ['all', 'All']];
  const SAVED = {partial: 'Saved while it ran: its output (or input) was not final yet.', preview: 'Archived: only its one-line preview was kept.',
    oversize: 'Too large to save whole: what the reader allowed is kept.'};
  let list = null;
  function clock(seconds) {
    if (!Number.isFinite(seconds)) return '';
    const date = new Date(seconds * 1000), today = new Date().toDateString() === date.toDateString();
    return date.toLocaleString([], today ? {hour: 'numeric', minute: '2-digit'} : {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
  }
  function what(entry) {
    if (entry.kind === 'call') return '🔧 ' + (entry.tool || 'Tool call') + (entry.status ? ' · ' + entry.status : '');
    return '💬 ' + (entry.role === 'user' ? 'You' : entry.label?.role || 'Answer');
  }
  function place(entry) {
    const l = entry.label || {};
    return [l.title, l.role && l.role !== l.title ? l.role : null, l.program ? '[ap:' + l.program + ']' : null].filter(Boolean).join(' · ') || entry.session;
  }
  // ⧉ For a Manager: what was flagged, where (its session id, program), when, the note, the key and the excerpt.
  function forManager(key, entry) {
    const l = entry.label || {}, sid = String(entry.session || '').replace(/^(claude|opencode):/, '');
    const lines = [entry.kind === 'call' ? '**★ Starred tool call** · ' + (entry.tool || 'tool') + (entry.status ? ' · ' + entry.status : '') :
      '**★ Starred message** · ' + (entry.role === 'user' ? "Dan's" : (l.role || 'the answer')),
      '- Where: ' + [l.title, l.role && l.role !== l.title ? l.role : null, 'session `' + sid + '`', l.program ? 'program [ap:' + l.program + ']' : null].filter(Boolean).join(' · '),
      '- When: ' + (clock(entry.time) || 'time not recorded') + ' (starred ' + clock(entry.pinned_at) + ')'];
    if (entry.note) lines.push('- Note: ' + entry.note);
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
  function scoped(here) {
    const filter = list.filter.trim().toLowerCase(), rows = new Map([...list.gone, ...entries()]);
    return [...rows].filter(([, e]) => (list.scope === 'all' || (list.scope === 'conversation' ? e.session === here.session :
      !!here.program && e.label?.program === here.program)) && (!filter || [what(e), e.excerpt, e.note, e.label?.title, e.label?.role,
      e.label?.program, e.session].filter(Boolean).join(' ').toLowerCase().includes(filter))).sort((a, b) => (b[1].pinned_at || 0) - (a[1].pinned_at || 0));
  }
  function loadBody(key) {
    if (list.bodies.has(key) && !list.bodies.get(key).error) return;
    const open = list; open.bodies.set(key, {loading: true});
    body(key).then(data => open.bodies.set(key, {data}), e => open.bodies.set(key, {error: e.message || 'unknown error'}))
      .finally(() => { if (list === open) paintList(); });
  }
  function paintList(force = false) {
    if (!list) return;
    const host = list.host, doc = host.ownerDocument, typing = doc.activeElement?.closest?.('.opc-stars-noteedit');
    // Never rebuilt under a finger or a note being typed: the press's lift (or the note losing focus) repaints.
    if (!force && (list.pressed || (typing && host.contains(typing)))) { list.dirty = true; return; }
    list.dirty = false;
    const here = list.here?.() || {}, el = (tag, text, cls) => { const n = doc.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
    for (const button of list.scopes.children) {
      const scope = button.dataset.scope;
      button.hidden = scope === 'conversation' ? !here.session : scope === 'program' ? !here.program : false;
    }
    if (list.scopes.querySelector('[data-scope="' + list.scope + '"]')?.hidden) list.scope = 'all';
    for (const button of list.scopes.children) button.setAttribute('aria-checked', String(button.dataset.scope === list.scope));
    const rows = scoped(here), fragment = doc.createDocumentFragment();
    for (const [key, entry] of rows) fragment.append(listItem(key, entry, el, doc));
    const top = list.items.scrollTop; list.items.replaceChildren(fragment); list.items.scrollTop = top;
    list.count.textContent = rows.length + (list.filter.trim() ? ' shown' : ' starred');
    list.empty.hidden = rows.length > 0;
    list.empty.textContent = list.filter.trim() ? 'Nothing here matches the filter.' : list.scope === 'conversation' ?
      'Nothing starred in this conversation yet. Tap ☆ on a message or tool bar to star it.' : list.scope === 'program' ?
      'Nothing starred in this program yet.' : 'Nothing starred yet. Tap ☆ on a message or tool bar to star it.';
  }
  function listItem(key, entry, el, doc) {
    const li = el('li', undefined, 'opc-stars-item'), off = list.gone.has(key) && !isStarred(key), open = list.open.has(key);
    li.dataset.key = key; li.dataset.kind = entry.kind || 'message'; if (off) li.dataset.unstarred = 'true';
    const head = el('button', undefined, 'opc-stars-head'); head.type = 'button'; head.setAttribute('aria-expanded', String(open));
    head.title = open ? 'Hide the saved copy' : 'Show the saved copy, kept whole when you starred it';
    const line = el('span', undefined, 'opc-stars-line'); line.append(el('span', what(entry), 'opc-stars-what'), el('span', clock(entry.time), 'opc-stars-when'));
    head.append(line, el('span', entry.excerpt || '(no text)', 'opc-stars-excerpt'), el('span', place(entry) + (off ? ' · unstarred' : ''), 'opc-stars-where'));
    if (entry.note) head.append(el('span', '📝 ' + entry.note, 'opc-stars-note'));
    head.addEventListener('click', () => { if (list.open.has(key)) list.open.delete(key); else { list.open.add(key); loadBody(key); } paintList(); });
    li.append(head);
    if (open) {
      const box = el('div', undefined, 'opc-stars-saved'), got = list.bodies.get(key);
      if (!got || got.loading || got.error) box.append(el('p', got?.error ? 'The saved copy could not be read: ' + got.error : 'Reading the saved copy…', 'opc-stars-saved-note'));
      else {
        const text = savedText(got.data.body, entry), why = SAVED[got.data.entry?.availability || entry.availability];
        if (why) box.append(el('p', why, 'opc-stars-saved-note'));
        const copy = el('button', 'Copy', 'opc-stars-action'); copy.type = 'button'; copy.title = 'Copy the saved copy exactly';
        copy.addEventListener('click', async () => { copy.textContent = await copyText(text, doc) ? '✓ Copied' : 'Copy failed'; });
        box.append(el('pre', text || '(empty)', 'opc-stars-saved-text'), copy);
      }
      li.append(box);
    }
    const actions = el('div', undefined, 'opc-stars-actions');
    const act = (label, cls, fn, title) => { const b = el('button', label, 'opc-stars-action ' + cls); b.type = 'button'; b.title = title; b.addEventListener('click', fn); actions.append(b); return b; };
    act('Show in conversation', 'opc-stars-show', () => { const show = list.show; closeList(); void show?.(key, entry); },
      'Open its conversation read-only at exactly this item; Send and your draft stay as they are');
    const copy = act('⧉ For a Manager', 'opc-stars-copy', async () => { copy.textContent = await copyText(forManager(key, entry), doc) ? '✓ Copied' : 'Copy failed'; },
      'Copy a Markdown block for a Manager: what was flagged, where, when, the note and the key');
    if (!off) act(entry.note ? 'Edit note' : 'Note', 'opc-stars-note-edit', () => {
      list.editing = list.editing === key ? null : key; paintList();
      list.items.querySelector('.opc-stars-noteedit input')?.focus();
    }, 'One line of your own, shown in this list');
    act(off ? '☆ Star again' : '★ Unstar', 'opc-stars-toggle', () => {
      if (off) void set({key}, true).then(ok => { if (ok && list) { list.gone.delete(key); paintList(); } });
      else { list.gone.set(key, entry); void set({key}, false); }
    }, off ? 'Star it again: its saved copy and note come back exactly' : 'Unstar: it stays here until you close the list, and its saved copy is kept');
    li.append(actions);
    if (list.editing === key && !off) {
      const edit = el('form', undefined, 'opc-stars-noteedit'), input = el('input'), save = el('button', 'Save', 'opc-stars-action');
      input.type = 'text'; input.maxLength = 500; input.value = entry.note || ''; input.placeholder = 'A note for this star'; input.setAttribute('aria-label', 'Note');
      input.enterKeyHint = 'done'; save.type = 'submit';
      edit.addEventListener('submit', async event => {
        event.preventDefault();
        if (await note(key, input.value.replace(/[\r\n]+/g, ' ')) && list) { list.editing = null; input.blur(); paintList(); }
      });
      edit.append(input, save); li.append(edit);
    }
    return li;
  }
  // @beacon[
  //   id=opc-pane@opcItemStars.openList,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The ★ Starred list in a page's host element (the desktop pop-over, the phone full-screen sheet): This conversation / This program / All (a scope the page cannot place is hidden), a text filter, newest star first; each entry 🔧 tool · status or 💬 who, its excerpt, where and when, its note; a tap shows the saved copy with Copy; Show in conversation hands the key to the page's read-only reveal; ⧉ For a Manager copies a Markdown block; Note edits one line; Unstar keeps the entry listed until close (Star again restores it exactly). Reads the index only; repaints on index changes, never under a press or a note being typed.,
  // ]
  function openList({host, scope = 'all', here = null, show = null, onClose = null} = {}) {
    if (!host) return false;
    closeList(false);
    const doc = host.ownerDocument, el = (tag, text, cls) => { const n = doc.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
    list = {host, scope, filter: '', here, show, onClose, open: new Set(), bodies: new Map(), gone: new Map(), editing: null, dirty: false, pressed: false};
    const panel = el('div', undefined, 'opc-stars-panel'), top = el('div', undefined, 'opc-stars-top'), close = el('button', 'Close', 'opc-stars-close');
    close.type = 'button'; close.title = 'Close the ★ list'; close.addEventListener('click', () => closeList());
    const scopes = el('div', undefined, 'opc-stars-scopes'), filter = el('input', undefined, 'opc-stars-filter');
    scopes.setAttribute('role', 'radiogroup'); scopes.setAttribute('aria-label', 'Which stars');
    for (const [value, label] of SCOPES) {
      const b = el('button', label); b.type = 'button'; b.dataset.scope = value; b.setAttribute('role', 'radio');
      b.addEventListener('click', () => { list.scope = value; paintList(); }); scopes.append(b);
    }
    filter.type = 'search'; filter.placeholder = 'Filter'; filter.autocomplete = 'off'; filter.spellcheck = false; filter.setAttribute('aria-label', 'Filter the starred items');
    filter.addEventListener('input', () => { list.filter = filter.value; paintList(); });
    const items = el('ol', undefined, 'opc-stars-items'), empty = el('p', '', 'opc-stars-empty');
    top.append(el('strong', '★ Starred', 'opc-stars-title'), el('span', '', 'opc-stars-count'), close, scopes, filter);
    panel.append(top, items, empty);
    Object.assign(list, {count: top.children[1], scopes, items, empty});
    host.replaceChildren(panel); host.hidden = false;
    host.onclick = event => { if (event.target === host) closeList(); };  // a press on the pop-over's backdrop
    // A press inside holds repaints until it ends, wherever the finger lifts (the document hears every lift).
    host.onpointerdown = () => { if (list) list.pressed = true; };
    list.release = () => { if (list) { list.pressed = false; if (list.dirty) paintList(); } };
    for (const type of ['pointerup', 'pointercancel']) doc.addEventListener(type, list.release, true);
    host.onfocusout = event => { if (list?.dirty && !event.relatedTarget?.closest?.('.opc-stars-noteedit')) paintList(true); };
    paintList(); void refresh();
    return true;
  }
  function closeList(notify = true) {
    if (!list) return;
    const {host, onClose, release} = list; list = null;
    for (const type of ['pointerup', 'pointercancel']) host.ownerDocument.removeEventListener(type, release, true);
    host.hidden = true; host.replaceChildren(); host.onclick = host.onpointerdown = host.onfocusout = null;
    if (notify) onClose?.();
  }
  function stopCadence() { clearInterval(timer); timer = null; }
  function startCadence() {
    if (gone || timer || typeof setInterval === 'undefined') return;
    timer = setInterval(() => { if (typeof document === 'undefined' || document.visibilityState !== 'hidden') void refresh(); }, CADENCE_MS);
  }
  const api = {available: false, isStarred, set, subscribe, refresh,
    // A's own members (not the A ↔ B interface): the painter, the ★ list and its reads. ready settles with `available`
    // once the store first answers (true) or an older server's 404 (false).
    button, paint, entries, entry: key => stars.get(key) || null, body, note, resolve, showNote, ready: readyOnce,
    openList, closeList: () => closeList(), listOpen: () => !!list,
    setContext(fn) { contextOf = typeof fn === 'function' ? fn : null; }};
  globalThis.opcItemStars = api;
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') void refresh(); });
  }
  startCadence();
  void refresh();
})();
