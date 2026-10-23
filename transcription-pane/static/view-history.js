'use strict';

// View's history (glimpse.html: the phone's View tab, the desktop View pane, the page on its own). A root and the handles
// opened from it, browser-style, kept in this page context's localStorage. The root comes from outside View (a session
// row's socket in Programs or the sidebar, a handle tapped in Chat or the conversation) or from View's own pickers (a
// Dock, a slice group, a pasted handle, a spec), and starts a fresh history; a handle tapped inside the document adds an
// entry. Earlier entries re-render without dropping the later ones; only a new handle opened from there cuts them.
// The root widget says what the root is: for a session's socket, where that session sits in its program, from the
// sidebar's own tree (the page around this frame answers; nothing here reads the inventory), one card per session.
const opcViewHistory = (() => {
  const VERSION = 1, MAX_ENTRIES = 50, NAME_MAX = 2048, LINE_MAX = 300, CARDS_MAX = 12, STORE_MAX = 96 * 1024;
  const AP = /^\[ap:([A-Za-z0-9]{3,16})\]$/, HEX = /^([0-9a-f]{8})(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$/i;
  const PICK = Object.freeze({dock: 'Dock', group: 'Slice group', parcel: 'Parcel', estate: 'Estate'});
  const HOW = Object.freeze({node: 'Node', subtree: 'Subtree', dock: 'Dock'});
  // One identity for a handle: an Anchor Point by its core, a UUID by its first 8 hex (a socket is stored either way).
  function handleKey(handle) {
    const s = String(handle || '').trim(), ap = AP.exec(s);
    if (ap) return 'ap:' + ap[1].toUpperCase();
    const hex = HEX.exec(s);
    return hex ? 'hex:' + hex[1].toLowerCase() : null;
  }
  // What a card shows of a handle: an Anchor Point as written, a whole UUID as its 8 hex.
  function shortHandle(handle) { const s = String(handle || '').trim(); return /^[0-9a-f]{8}-[0-9a-f]{4}-/i.test(s) ? s.slice(0, 8) : s; }
  // A node's full Workflowy name, tags and all: the daemon's first row where it sent rows, else the Markdown's first heading
  // (a node render starts "# ‹its whole name›").
  function nameFrom(held) {
    const row = Array.isArray(held?.rows) && held.rows.length ? held.rows[0] : null;
    let name = typeof row?.name === 'string' && row.name.trim() ? row.name : null;
    if (!name) { const m = /^#[ \t]+(.+)$/m.exec(String(held?.markdown || '')); name = m ? m[1] : null; }
    return name ? name.trim().slice(0, NAME_MAX) : null;
  }
  const str = (v, max = LINE_MAX) => typeof v === 'string' ? v.slice(0, max) : null;
  // A position from the page around (the sidebar's programPosition), reduced to what the cards show and bounded.
  function cleanPosition(pos) {
    if (!pos || typeof pos !== 'object' || !Array.isArray(pos.cards) || !pos.cards.length) return null;
    const program = p => p && typeof p === 'object' ? {key: str(p.key, 80), core: str(p.core, 16), forest: p.forest === true, title: str(p.title),
      kind: p.kind === 'quick' ? 'quick' : p.kind === 'full' ? 'full' : null, managerSession: str(p.managerSession, 8),
      count: Number.isSafeInteger(p.count) ? p.count : null, conductors: Number.isSafeInteger(p.conductors) ? p.conductors : null} : null;
    const line = l => ({id: str(l?.id, 120), key: str(l?.key, 130), role: str(l?.role, 40) || 'Session', handle: str(l?.handle, 60), name: str(l?.name) || '', status: str(l?.status) || ''});
    const cards = pos.cards.slice(0, CARDS_MAX).map(c => ({id: str(c?.id, 120), active: c?.active === true, program: program(c?.program), manager: str(c?.manager, 8),
      chain: Array.isArray(c?.chain) ? c.chain.slice(-8).map(line) : []})).filter(c => c.id && c.chain.length);
    if (!cards.length) return null;
    return {kind: pos.kind === 'program' ? 'program' : 'socket', program: program(pos.program), total: Number.isSafeInteger(pos.total) ? pos.total : cards.length, cards};
  }
  function clone(value) { return JSON.parse(JSON.stringify(value)); }
  // The conversation turn a handle was tapped in (the page around records it): its session and the row's position,
  // bounded; the page around takes it back to show that turn (opcShowTurn).
  function cleanTurn(t) {
    if (!t || typeof t !== 'object' || !Number.isSafeInteger(t.seq) || !t.session || typeof t.session !== 'object') return null;
    try { const text = JSON.stringify(t); if (text.length > 4096) return null; } catch (_) { return null; }
    const s = t.session;
    return {seq: t.seq, uuid: str(t.uuid, 80), role: str(t.role, 20), kind: ['user', 'assistant', 'thinking', 'tool'].includes(t.kind) ? t.kind : 'assistant',
      call: str(t.call, 120), tool: str(t.tool, 80), part: t.part === 'input' || t.part === 'output' ? t.part : null, time: Number.isFinite(t.time) ? t.time : null,
      session: {kind: s.kind === 'viewer' ? 'viewer' : 'manager', executionId: str(s.executionId, 120), title: str(s.title, 200), label: str(s.label, 40),
        descriptor: s.descriptor && typeof s.descriptor === 'object' ? clone(s.descriptor) : null}};
  }
  // "💬 Manager-Session-208 · assistant · 11:02": which conversation and which turn.
  function turnText(t) {
    const when = t.time ? new Date(t.time * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : null;
    const what = t.kind === 'tool' ? (t.tool ? t.tool + ' ' : 'tool ') + (t.part || 'call') : t.kind === 'user' ? 'your message' : t.kind;
    return '💬 ' + [t.session.title || t.session.label || 'conversation', what, when].filter(Boolean).join(' · ');
  }

  // @beacon[
  //   id=opc-pane@viewHistory,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=View's history for one page context (its own localStorage key, at most 50 entries, the root kept): reroot (from outside View or its pickers: one entry, the root, whose widget looks by kind — a session's socket or a program root shows its program position from the page around, a plain handle its id and node name, a pick what was chosen), push (a handle tapped in the document: cuts the entries after the current one, never a duplicate of it), go/back/forward (re-render without dropping anything), rendered (names an entry from its reply) and sync (shown again, it takes up a history another View of the same key changed: the desktop's pane and its OpenCode-mode sheet). Paints the two-row strip, the history sheet and the root's pop-up (cards per session, the tapped one first; a handle there reroots, a line elsewhere is shown in Programs or the sidebar).,
  // ]
  function create({doc = document, storageKey, render, position = null, reveal = null, showTurn = null, revealPlace = 'Programs'}) {
    const $ = id => doc.getElementById('g-' + id);
    const state = {entries: [], cursor: 0, n: 0, lookups: 0};
    const storage = () => { try { return doc.defaultView?.localStorage || null; } catch (_) { return null; } };
    const el = (tag, cls, text) => { const n = doc.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; };
    const root = () => state.entries[0] || null, current = () => state.entries[state.cursor] || null;

    // ---- storage: bounded, validated on the way in; a failure only costs the history, never the page
    function save() {
      const store = storage(); if (!store || !storageKey) return;
      try {
        const data = {v: VERSION, n: state.n, cursor: state.cursor, entries: state.entries.map(e => ({...e, lookup: e.lookup === 'pending' ? 'pending' : e.lookup || null}))};
        let text = JSON.stringify(data);
        while (text.length > STORE_MAX && data.entries.length > 2) { data.entries.splice(1, 1); data.cursor = Math.max(0, data.cursor - 1); text = JSON.stringify(data); }
        store.setItem(storageKey, text); state.stored = text;
      } catch (_) { /* a full or blocked storage keeps the history for this page only */ }
    }
    function cleanEntry(e, first) {
      if (!e || typeof e !== 'object' || !Number.isSafeInteger(e.id)) return null;
      if (first && e.selection && typeof e.selection === 'object' && PICK[e.pick] && typeof e.selection.label === 'string')
        return {id: e.id, root: true, kind: 'pick', pick: e.pick, selection: e.selection, label: str(e.selection.label, NAME_MAX), from: 'view'};
      if (typeof e.handle !== 'string' || !e.handle.trim() || e.handle.length > 200) return null;
      const out = {id: e.id, handle: e.handle.slice(0, 200), how: HOW[e.how] ? e.how : 'node', name: str(e.name, NAME_MAX)};
      if (!first) return out;
      const position = cleanPosition(e.position);
      const turn = cleanTurn(e.turn);
      return {...out, root: true, kind: turn ? 'turn' : position ? position.kind : 'node', from: str(e.from, 20) || 'outside', where: str(e.where, 40), active: str(e.active, 120),
        position, turn, lookup: e.lookup === 'pending' ? 'pending' : position || e.lookup === 'done' ? 'done' : null};
    }
    function load() {
      try {
        const raw = storage()?.getItem(storageKey); state.stored = raw ?? null; if (!raw) return false;
        const data = JSON.parse(raw);
        if (!data || data.v !== VERSION || !Array.isArray(data.entries) || !data.entries.length) return false;
        const entries = data.entries.slice(0, MAX_ENTRIES).map((e, i) => cleanEntry(e, i === 0));
        if (entries.some(e => !e)) return false;
        state.entries = entries; state.cursor = Number.isSafeInteger(data.cursor) && data.cursor >= 0 && data.cursor < entries.length ? data.cursor : entries.length - 1;
        state.n = Math.max(Number.isSafeInteger(data.n) ? data.n : 0, ...entries.map(e => e.id));
        return true;
      } catch (_) { return false; }
    }

    // ---- the root's program position: asked of the page around this frame (the sidebar's tree), never read here
    function apply(entry, pos) {
      if (state.entries[0] !== entry) return;
      entry.position = cleanPosition(pos);
      entry.kind = entry.turn ? 'turn' : entry.position ? entry.position.kind : 'node';
      entry.lookup = 'done'; save(); paint();
    }
    function lookup(entry, given = null) {
      if (given) return apply(entry, given);
      if (typeof position !== 'function') { entry.lookup = null; return; }
      entry.lookup = 'pending'; paint();
      const seq = ++state.lookups;
      Promise.resolve().then(() => position(entry.handle, entry.active)).then(pos => { if (seq === state.lookups) apply(entry, pos); },
        () => { if (seq === state.lookups) apply(entry, null); });
    }

    // ---- the history itself
    function reroot(spec) {
      const origin = spec.origin || {};
      const entry = spec.selection
        ? {id: ++state.n, root: true, kind: 'pick', pick: PICK[spec.pick] ? spec.pick : 'parcel', selection: clone(spec.selection), label: spec.selection.label, from: 'view'}
        : {id: ++state.n, root: true, kind: 'node', handle: String(spec.handle || '').trim(), how: HOW[spec.how] ? spec.how : 'node', name: null,
          from: str(origin.from, 20) || 'outside', where: str(origin.where, 40), active: str(origin.active, 120), position: null, lookup: null, turn: cleanTurn(origin.turn)};
      if (entry.turn) entry.kind = 'turn';
      state.entries = [entry]; state.cursor = 0; closeAll(); save(); paint();
      if (!entry.selection) lookup(entry, origin.position || null);
      return render(entry);
    }
    function push(handle, how = 'node') {
      const h = String(handle || '').trim(), now = current();
      if (!now) return reroot({handle: h, how, origin: {from: 'view'}});
      if (now.handle && handleKey(now.handle) && handleKey(now.handle) === handleKey(h) && (now.how || 'node') === how) { closeAll(); return render(now); }
      const entry = {id: ++state.n, handle: h, how: HOW[how] ? how : 'node', name: null};
      state.entries.splice(state.cursor + 1); state.entries.push(entry);
      while (state.entries.length > MAX_ENTRIES) state.entries.splice(1, 1);
      state.cursor = state.entries.length - 1; closeAll(); save(); paint();
      return render(entry);
    }
    function go(index) {
      const entry = state.entries[index]; if (!entry) return Promise.resolve(false);
      state.cursor = index; closeAll(); save(); paint();
      return render(entry);
    }
    function rendered(id, held) {
      const entry = state.entries.find(e => e.id === id);
      if (!entry || entry.selection) return;
      const name = nameFrom(held);
      if (name && name !== entry.name) { entry.name = name; save(); paint(); }
    }
    function restore() {
      if (!load()) return null;
      const first = root();
      if (first && !first.selection && first.lookup === 'pending') lookup(first);
      paint();
      return current();
    }
    // Two Views of one page context share its key (the desktop's View pane and its OpenCode-mode sheet): when this one is
    // shown again, a history the other changed since this one last read or wrote it is taken up; else nothing changes.
    function sync() {
      let raw = null;
      try { raw = storage()?.getItem(storageKey) ?? null; } catch (_) { return null; }
      if (!raw || raw === state.stored) return null;
      if (!load()) return null;
      closeAll(); paint();
      return current();
    }

    // ---- what the cards say
    function rootText(entry) {
      if (entry.selection) return {title: '⌂ ' + (PICK[entry.pick] || 'Spec'), sub: entry.label || ''};
      const h = shortHandle(entry.handle), pos = entry.position;
      if (entry.turn) return {title: turnText(entry.turn), sub: h + (entry.name ? ' · ' + entry.name : ' · rendering…')};
      if (pos?.kind === 'program') {
        const p = pos.program || pos.cards[0]?.program || {};
        return {title: '⌂ ' + h + ' · Program', sub: [p.title, (p.conductors || pos.total) + ' Conductor' + ((p.conductors || pos.total) === 1 ? '' : 's')].filter(Boolean).join(' · ')};
      }
      if (pos) {
        const card = pos.cards.find(c => c.active) || pos.cards[0], leaf = card.chain.at(-1);
        return {title: '⌂ ' + h + ' · ' + leaf.role + (pos.total > 1 ? ' · ' + pos.total + ' sessions' : ''), sub: leaf.name || card.program?.title || ''};
      }
      return {title: '⌂ ' + h + (entry.how !== 'node' ? ' · ' + HOW[entry.how] : ''),
        sub: entry.name || (entry.lookup === 'pending' ? 'looking up its place in ' + revealPlace + '…' : 'rendering…')};
    }
    function entryText(entry, index) {
      if (index === 0) { const t = rootText(entry); return t.title + ' · ' + t.sub; }
      return (entry.how !== 'node' ? HOW[entry.how] + ' · ' : '') + (entry.name && entry.name.includes(entry.handle) ? entry.name : shortHandle(entry.handle) + (entry.name ? ' · ' + entry.name : ' · rendering…'));
    }
    function whereText(entry) {
      return {programs: 'tapped in ' + revealPlace, outside: 'tapped' + (entry.where ? ' in ' + entry.where : ''), pasted: 'pasted', position: 'opened from a position card', view: 'opened in View'}[entry.from] || 'opened';
    }

    // ---- the strip: the root widget, then ‹ the current entry › and ⤢ the whole history
    function paint() {
      const strip = $('hist'); if (!strip) return;
      const first = root(); strip.hidden = !first;
      if (!first) { closeAll(); return; }
      const t = rootText(first), card = $('root');
      card.replaceChildren(el('span', 'g-hcard-title', t.title), el('span', 'g-hcard-sub', t.sub));
      card.dataset.kind = first.kind; card.setAttribute('aria-current', String(state.cursor === 0));
      card.title = t.title + '\n' + t.sub + '\nTap: where this root sits, and Show';
      $('hist-count').textContent = String(state.entries.length);
      const many = state.entries.length > 1, now = current();
      $('hist-nav').hidden = !many;
      $('back').disabled = state.cursor === 0; $('fwd').disabled = state.cursor >= state.entries.length - 1;
      const label = (state.cursor + 1) + '/' + state.entries.length + ' · ' + (state.cursor === 0 ? 'the root' : entryText(now, state.cursor));
      $('now').textContent = label; $('now').title = label;
      if (!$('hist-sheet').hidden) paintSheet();
      if (!$('pos').hidden) paintPosition();
    }
    // ---- the sheet: every entry as a card; the one showing marked, the ones ahead of it dimmed
    function paintSheet() {
      const list = $('hist-list'); list.replaceChildren();
      $('hist-title').textContent = 'History · ' + state.entries.length;
      state.entries.forEach((entry, index) => {
        const b = el('button', 'g-hcard' + (index === 0 ? ' g-hroot' : ''));
        b.type = 'button'; b.dataset.index = String(index);
        const tag = index === 0 ? '⌂ root' : String(index + 1);
        const state2 = index === state.cursor ? ' · showing' : index > state.cursor ? ' · ahead' : '';
        b.append(el('span', 'g-hcard-n', tag + state2));
        if (index === 0) { const t = rootText(entry); b.append(el('span', 'g-hcard-title', t.title), el('span', 'g-hcard-sub g-hcard-wrap', t.sub)); }
        else b.append(el('span', 'g-hcard-sub g-hcard-wrap', entryText(entry, index)));
        if (index === state.cursor) b.setAttribute('aria-current', 'true');
        if (index > state.cursor) b.dataset.ahead = 'true';
        list.append(b);
      });
    }
    // ---- the root's pop-up: what the root is; for a socket, the sidebar's tree pruned to its sessions
    function positionLine(line, depth, leaf) {
      const row = el('div', 'g-pos-line' + (leaf ? ' g-pos-leaf' : ''));
      if (line.id) row.dataset.posId = line.id;
      if (line.key && typeof reveal === 'function') { row.dataset.reveal = line.key; row.setAttribute('role', 'button'); row.tabIndex = 0; }
      row.style.setProperty('--depth', String(depth));
      row.append(el('span', 'g-pos-role', (depth ? '└ ' : '') + line.role));
      if (line.handle) row.append(' ', el('span', 'g-pos-handle', line.handle));
      if (line.name) row.append(' ', el('span', 'g-pos-name', line.name));
      if (leaf && line.status) row.append(el('span', 'g-pos-status', line.status));
      return row;
    }
    function programLine(p) {
      const row = el('div', 'g-pos-program');
      if (p.forest) { row.append(el('span', 'g-pos-role', 'Quick workers and helpers')); return row; }
      if (p.key && typeof reveal === 'function') { row.dataset.reveal = p.key; row.setAttribute('role', 'button'); row.tabIndex = 0; }
      row.append(el('span', 'g-pos-role', 'Program'), ' ', el('span', 'g-pos-handle', '[ap:' + p.core + ']'), ' ', el('span', 'g-pos-name', p.title || ''));
      const sub = [p.kind ? p.kind + ' program' : null, p.managerSession ? 'from Manager-Session-' + p.managerSession : null,
        Number.isSafeInteger(p.count) ? p.count + ' session' + (p.count === 1 ? '' : 's') : null].filter(Boolean).join(' · ');
      if (sub) row.append(el('span', 'g-pos-status', sub));
      return row;
    }
    function paintPosition() {
      const first = root(), body = $('pos-body'); if (!first || !body) return;
      body.replaceChildren();
      const h = first.selection ? null : shortHandle(first.handle), pos = first.selection ? null : first.position;
      $('pos-title').textContent = first.selection ? PICK[first.pick] || 'Spec' : pos?.kind === 'program' ? 'Program ' + h + ' · ' + pos.total + ' Conductor' + (pos.total === 1 ? '' : 's') :
        pos ? 'Where ' + h + ' sits' + (pos.total > 1 ? ' · ' + pos.total + ' sessions' : '') : h + (first.how !== 'node' ? ' · ' + HOW[first.how] : '');
      $('pos-show').textContent = 'Show ' + (first.selection ? 'it' : h);
      $('pos-turn').hidden = !(first.turn && typeof showTurn === 'function');
      if (first.turn) {
        $('pos-title').textContent = turnText(first.turn);
        body.append(el('div', 'g-pos-status', 'tapped in ' + (first.turn.session.kind === 'manager' ? 'the Manager\'s conversation' : first.turn.session.label + ': ' + (first.turn.session.title || '')) +
          ' · ' + (first.turn.kind === 'tool' ? 'a tool call' + (first.turn.part ? '\'s ' + first.turn.part : '') : first.turn.kind === 'user' ? 'a message of yours' : 'its ' + first.turn.kind)));
        body.append(el('div', 'g-pos-handle g-pos-big', h), el('div', 'g-pos-name g-pos-big', first.name || 'rendering…'));
        if (!pos) return;
      }
      if (pos) {
        let last = '';
        for (const card of pos.cards) {
          const p = card.program || {}, key = p.forest ? 'forest' : p.key || '';
          if (key !== last) { body.append(programLine(p)); last = key; }
          const box = el('div', 'g-pos-card' + (card.active ? ' g-pos-active' : ''));
          box.dataset.posCard = card.id;
          if (card.active) box.append(el('span', 'g-pos-here', '● you came from here'));
          card.chain.forEach((line, i) => box.append(positionLine(line, i, i === card.chain.length - 1)));
          if (card.manager && p.forest) box.append(el('span', 'g-pos-status', 'for Manager-Session-' + card.manager));
          body.append(box);
        }
        if (pos.total > pos.cards.length) body.append(el('div', 'g-pos-more', '… ' + (pos.total - pos.cards.length) + ' more ' + (pos.kind === 'program' ? 'Conductors' : 'sessions') + ' in ' + revealPlace));
        body.append(el('div', 'g-pos-hint', 'Tap a handle: a new root there.' + (typeof reveal === 'function' ? ' Tap a line: show it in ' + revealPlace + '.' : '')));
        return;
      }
      if (first.selection) {
        body.append(el('div', 'g-pos-name g-pos-big', first.label || ''));
        const v = first.selection.value;
        body.append(el('div', 'g-pos-status', 'chosen in View · ' + (typeof v === 'string' ? v : JSON.stringify(v)).slice(0, LINE_MAX)));
        return;
      }
      body.append(el('div', 'g-pos-handle g-pos-big', h));
      body.append(el('div', 'g-pos-name g-pos-big', first.name || 'rendering…'));
      body.append(el('div', 'g-pos-status', whereText(first) + (first.lookup === 'pending' ? ' · looking up its place in ' + revealPlace + '…' :
        typeof position === 'function' ? ' · not a listed session\'s socket' : '')));
    }
    function openRoot() {
      const first = root(); if (!first) return;
      $('pos').hidden = false; paintPosition();
      // The cards are a snapshot: the sidebar's tree may know more by now (a later page, a new leg).
      if (!first.selection && typeof position === 'function' && first.lookup !== 'pending') {
        const seq = ++state.lookups;
        Promise.resolve().then(() => position(first.handle, first.active)).then(pos => {
          if (seq !== state.lookups || state.entries[0] !== first || !cleanPosition(pos)) return;
          apply(first, pos);
        }, () => {});
      }
    }
    function openSheet() { $('hist-sheet').hidden = false; paintSheet(); }
    function closeAll() { const s = $('hist-sheet'), p = $('pos'); if (s) s.hidden = true; if (p) p.hidden = true; }
    function revealLine(node) {
      const key = node?.closest?.('[data-reveal]')?.dataset.reveal;
      if (!key || typeof reveal !== 'function') return false;
      closeAll(); void reveal(key); return true;
    }
    function wire() {
      $('root').addEventListener('click', openRoot);
      $('hist-open').addEventListener('click', openSheet);
      $('now').addEventListener('click', openSheet);
      $('back').addEventListener('click', () => void go(state.cursor - 1));
      $('fwd').addEventListener('click', () => void go(state.cursor + 1));
      $('hist-close').addEventListener('click', closeAll);
      $('pos-close').addEventListener('click', () => { $('pos').hidden = true; });
      $('pos-show').addEventListener('click', () => void go(0));
      $('pos-turn').addEventListener('click', () => { const t = root()?.turn; if (t && typeof showTurn === 'function') { closeAll(); void showTurn(clone(t)); } });
      $('hist-list').addEventListener('click', event => {
        const card = event.target.closest?.('[data-index]'); if (!card) return;
        const index = Number(card.dataset.index);
        if (index === 0) openRoot(); else void go(index);
      });
      $('pos-body').addEventListener('click', event => revealLine(event.target));
      $('pos-body').addEventListener('keydown', event => { if ((event.key === 'Enter' || event.key === ' ') && revealLine(event.target)) event.preventDefault(); });
      for (const id of ['hist-sheet', 'pos']) $(id).addEventListener('click', event => { if (event.target === $(id)) $(id).hidden = true; });
      doc.addEventListener?.('keydown', event => {
        if (event.key !== 'Escape') return;
        if (!$('pos').hidden) $('pos').hidden = true; else if (!$('hist-sheet').hidden) $('hist-sheet').hidden = true;
      });
    }
    wire();
    return {state, reroot, push, go, back: () => go(state.cursor - 1), forward: () => go(state.cursor + 1), rendered, restore, sync, current, root, openRoot, openSheet, closeAll,
      inPosition: node => !!node?.closest?.('#g-pos'), positionSession: node => node?.closest?.('[data-pos-id]')?.dataset.posId || null, paint};
  }
  return Object.freeze({create, handleKey, shortHandle, nameFrom, cleanPosition, MAX_ENTRIES, NAME_MAX, STORE_MAX});
})();
globalThis.opcViewHistory = opcViewHistory;
