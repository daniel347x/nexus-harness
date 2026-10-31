// ☆ item favorites in the browser: the one client of /api/item-stars, shared by the phone (/m), the desktop viewer and
// the rounds pop-up. Interface (stage 3, A ↔ B): opcItemStars.available, isStarred(key), set(star, on), subscribe(fn),
// refresh(). Pages pass a row's or call's server-stamped star {key, ref} and never build or parse a key. The module owns
// its refresh cadence (every 10 s while the page is visible, and on becoming visible) and its own short note; a 404
// (an older pane server) hides every ☆ for good. One tap, no confirmation; a failed save rolls the ★ back and says why.
(function () {
  'use strict';
  const ROUTE = '/api/item-stars', CADENCE_MS = 10000;
  const stars = new Map(), listeners = new Set(), buttons = new Set(), queues = new Map();
  let revision = null, loaded = false, gone = false, timer = null, contextOf = null, noteNode = null, noteTimer = null;

  function validStar(star) { return !!star && typeof star.key === 'string' && star.key.startsWith('item:'); }
  function emit(keys) {
    if (!keys.size) return;
    paintAll();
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
      if (data.unchanged) { if (first) paintAll(); return; }
      revision = typeof data.revision === 'string' ? data.revision : null;
      const changed = adopt(data.stars && typeof data.stars === 'object' ? data.stars : {});
      if (first) paintAll();
      emit(changed);
    } catch (e) {
      // An older pane server: no ☆ anywhere, for good (available stays false; nothing was ever shown).
      if (e.status === 404) { gone = true; api.available = false; stars.clear(); stopCadence(); paintAll(); }
    }
  }
  function isStarred(key) { return typeof key === 'string' && stars.has(key); }
  // @beacon[
  //   id=opc-pane@opcItemStars.set,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one ☆ setter every page and the rounds pop-up call with a stamped star {key, ref}: optimistic (subscribers and painted ☆ change at once), idempotent, serialized per key; starring sends the conversation's display hints (setContext); a server failure reverts, notifies again, shows its own short note and resolves false. No confirmation.,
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
        const body = on ? {schemaVersion: 1, key, ref: star.ref, starred: true} : {schemaVersion: 1, key, starred: false};
        const label = on && contextOf ? safeLabel(contextOf()) : null;
        if (label) body.label = label;
        if (on && typeof star.ref !== 'string') throw new Error('this row has no saved address; reload the conversation');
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
  function resolve(key) { return call(ROUTE + '/resolve?' + new URLSearchParams({key})); }
  function entries() { return new Map([...stars].filter(([, entry]) => !entry.pending)); }
  function stopCadence() { clearInterval(timer); timer = null; }
  function startCadence() {
    if (gone || timer || typeof setInterval === 'undefined') return;
    timer = setInterval(() => { if (typeof document === 'undefined' || document.visibilityState !== 'hidden') void refresh(); }, CADENCE_MS);
  }
  const api = {available: false, isStarred, set, subscribe, refresh,
    // A's own members (not the A ↔ B interface): the painter and the ★ list's reads.
    button, paint, entries, entry: key => stars.get(key) || null, body, note, resolve, showNote,
    setContext(fn) { contextOf = typeof fn === 'function' ? fn : null; }};
  globalThis.opcItemStars = api;
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') void refresh(); });
  }
  startCadence();
  void refresh();
})();
