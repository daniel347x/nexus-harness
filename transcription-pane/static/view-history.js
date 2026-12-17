'use strict';

// View's history (glimpse.html: the phone's View tab, the desktop View pane, the page on its own), in two layers.
// The inner history: a root and the handles opened from it, browser-style, kept in this page context's localStorage. The
// root comes from outside View (a session row's socket in Programs or the sidebar, a handle tapped in Chat or the
// conversation) or from View's own pickers (a Dock, a slice group, a pasted handle, a spec), and starts a fresh inner
// history; a handle tapped inside the document adds an entry. Earlier entries re-render without dropping the later
// ones; only a new handle opened from there cuts them. The header row names the root first; the retained source and
// its pop-up say where a session's socket sits in its program, from the sidebar's own tree (the page around this frame
// answers; nothing here reads the inventory), one card per session.
// The outer history, "Recent roots": the roots shown lately, each with its own inner history and Dan's note, shared by
// the phone and the desktop through the pane server (view_roots.py, through the store glimpse.js hands in). A root is
// the server's opaque view:<view_id> (mark_views); its back/forward trail (entries, cursor) is this device's own, in typed
// localStorage (record_kind view_trail), and never on the server. Opening a root that is already listed brings its
// digging back on this device; picking one from the list goes back to where it stood.
// Saved views: a ★ on a Recent-roots card (or ⋯ → ★ Save this view) saves that root's typed descriptor and note,
// permanently, on the marks layer (marks.js kind view-saved, keyed view:<view_id>), so a later dig never changes it and
// the other device paints the same root; the list's All ⇄ ★ Saved switch shows them.
// The note bound, the Anchor Point grammar and the generic headings a card's description skips all come from the page's
// one App metadata payload (app-metadata.js, GET /api/app/metadata), read at call time; this file keeps no copy of them.
const opcViewHistory = (() => {
  const VERSION = 1, MAX_ENTRIES = 50, NAME_MAX = 2048, TITLE_MAX = 256, DESC_MAX = 256, LINE_MAX = 300, CARDS_MAX = 12, STORE_MAX = 96 * 1024;
  const VIEW_TRAILS_MAX = 30;  // per-view local trails kept on this device, most recently written first
  // Presentation is shorter than stored metadata: filtering still sees the whole available name/description.
  const METADATA_DESC_MAX = 320;
  const OUTER_BYTES = 120 * 1024, SAVE_MS = 700, UNDO_MS = 10000;
  const HEX = /^([0-9a-f]{8})(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$/i;
  // The one App metadata payload (app-metadata.js, GET /api/app/metadata): the note bound, the Anchor Point grammar and
  // the generic headings a View summary skips. Read at call time, never at load, and this file keeps no copy of them.
  function appMetadata() {
    const holder = globalThis.opcAppMetadata;
    if (!holder || typeof holder !== 'object') throw new Error('view-history.js: app metadata is not loaded; app-metadata.js must run before any View consumer');
    const payload = typeof holder.get === 'function' ? holder.get() : holder;
    if (!payload || typeof payload !== 'object') throw new Error('view-history.js: app metadata is empty');
    return payload;
  }
  function noteLimit() {
    const limit = appMetadata().note_parts?.note_limit;
    if (!Number.isFinite(limit)) throw new Error('view-history.js: app metadata carries no note_parts.note_limit');
    return limit;
  }
  // An Anchor Point's one identity grammar: the server's inline pattern, else its handle pattern, else its bare pattern,
  // anchored to the whole handle. The core is the text between '[ap:' and ']', in the case it was written.
  let anchorCache = {source: null, regex: null};
  function anchorRegex() {
    const anchor = appMetadata().identities?.anchor;
    if (!anchor || typeof anchor !== 'object') throw new Error('view-history.js: app metadata carries no identities.anchor grammar');
    const pattern = anchor.inline_pattern || anchor.pattern || anchor.ap_pattern;
    if (typeof pattern !== 'string' || !pattern) throw new Error('view-history.js: app metadata identities.anchor carries no pattern');
    const source = '^(?:' + pattern + ')$';
    if (anchorCache.source !== source) anchorCache = {source, regex: new RegExp(source)};
    return anchorCache.regex;
  }
  // The generic note headings a card's first useful line skips (view_summary.skip_headings), compiled once per list.
  let headingCache = {source: null, regex: null};
  function headingRegex() {
    const headings = appMetadata().view_summary?.skip_headings;
    if (!Array.isArray(headings)) throw new Error('view-history.js: app metadata carries no view_summary.skip_headings');
    const words = headings.filter(word => typeof word === 'string' && word).map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    const source = words.length ? words.join('|') : null;
    if (headingCache.source !== source) headingCache = {source, regex: source ? new RegExp('^#{1,6}\\s+(?:' + source + ')\\s*$', 'i') : null};
    return headingCache.regex;
  }
  const PICK = Object.freeze({dock: 'Dock', group: 'Slice group', parcel: 'Parcel', estate: 'Estate'});
  const HOW = Object.freeze({node: 'Node', subtree: 'Subtree', dock: 'Dock'});
  const DEVICE = Object.freeze({phone: 'phone', desktop: 'desktop', page: 'View page', framed: 'View frame'});
  // One identity for a handle: an Anchor Point by its core, a UUID by its first 8 hex (a socket is stored either way).
  function handleKey(handle) {
    const s = String(handle || '').trim(), ap = anchorRegex().exec(s);
    if (ap) return 'ap:' + ap[0].slice(4, -1).toUpperCase();
    const hex = HEX.exec(s);
    return hex ? 'hex:' + hex[1].toLowerCase() : null;
  }
  // What a card shows of a handle: an Anchor Point as written, a whole UUID as its 8 hex.
  function shortHandle(handle) { const s = String(handle || '').trim(); return /^[0-9a-f]{8}-[0-9a-f]{4}-/i.test(s) ? s.slice(0, 8) : s; }
  // A short, stable hash (FNV-1a, base 36) of what a pick chose.
  function hash(text) { let h = 0x811c9dc5; for (const ch of String(text)) { h ^= ch.codePointAt(0); h = Math.imul(h, 0x01000193) >>> 0; } return h.toString(36); }
  // One Recent-roots key per root (view_roots.py KEY): how a handle is read and its identity, so a Dock picked in the
  // list and the same Dock pasted as Dock (or a {node: …} spec and the handle) are one root; any other pick by its kind
  // and a short hash of what was chosen.
  function rootKey(entry) {
    if (!entry || typeof entry !== 'object') return null;
    if (entry.selection && typeof entry.selection === 'object') {
      const v = entry.selection.value, keys = v && typeof v === 'object' && !Array.isArray(v) ? Object.keys(v) : [];
      if (keys.length === 1 && HOW[keys[0]] && handleKey(v[keys[0]])) return keys[0] + ':' + handleKey(v[keys[0]]);
      return 'pick:' + (PICK[entry.pick] ? entry.pick : 'parcel') + ':' + hash(JSON.stringify([entry.selection.kind || null, v ?? null]));
    }
    const k = handleKey(entry.handle);
    return k ? (HOW[entry.how] ? entry.how : 'node') + ':' + k : null;
  }
  // A server-issued opaque view id (mark_views.view_id): the only key saved and recent views use on the wire.
  const isOpaqueViewId = value => typeof value === 'string' && /^vw_[0-9a-f]{8,37}$/.test(value);
  // The typed descriptor a view is keyed and painted by, from the root entry this page holds: a picked parcel keeps its
  // selection as the render spec; a handle entry carries its how (node, subtree, dock).
  function descriptorFromRoot(entry) {
    if (!entry || typeof entry !== 'object') return {root_kind: null, root_ref: null, render_spec: null, root_title: null, root_description: null};
    if (entry.selection && typeof entry.selection === 'object') {
      const value = entry.selection.value, keys = value && typeof value === 'object' && !Array.isArray(value) ? Object.keys(value) : [];
      const kind = keys.length === 1 && HOW[keys[0]] ? keys[0] : PICK[entry.pick] ? entry.pick : 'parcel';
      const ref = typeof value === 'string' ? value : keys.length === 1 ? value[keys[0]]
        : entry.label || entry.name || 'pick:' + hash(JSON.stringify([entry.selection.kind || null, value ?? null]));
      return {root_kind: kind, root_ref: typeof ref === 'string' ? ref : String(ref), render_spec: value,
        root_title: entry.name || entry.selection.name || entry.label || null,
        root_description: entry.description ?? entry.selection.description ?? null};
    }
    const kind = HOW[entry.how] ? entry.how : 'node';
    return {root_kind: kind, root_ref: entry.handle == null ? null : String(entry.handle), render_spec: {[kind]: entry.handle},
      root_title: entry.name || null, root_description: entry.description || null};
  }
  // One inner-history entry from a typed descriptor alone (a Recent-roots card, a saved view, or an `opened`
  // answer with no server trail). Group/parcel/estate (and tag/symbol/lens specs) rebuild a pick entry whose
  // selection is the verbatim renderSpec; node/subtree/dock rebuild a handle root. cleanEntry(..., true) and
  // glimpse.js render replay it exactly as the picker's own entries.
  function entryFromDescriptor(value, fallbackKey) {
    if (!value || typeof value !== 'object') return null;
    const kind = value.root_kind || value.rootKind || null;
    const ref = value.root_ref ?? value.rootRef ?? null;
    const title = value.rootTitle ?? value.root_title ?? value.root?.name ?? null;
    const description = value.rootDescription ?? value.root_description ?? value.root?.description ?? null;
    const name = typeof title === 'string' && title.trim() ? middle(title, NAME_MAX) : null;
    const note = str(description, METADATA_DESC_MAX);
    const spec = value.renderSpec ?? value.render_spec ?? null;
    const object = spec && typeof spec === 'object' && !Array.isArray(spec) ? spec : null;
    const specHandle = object ? ['node', 'subtree', 'dock'].find(key => typeof object[key] === 'string') : null;
    const pickish = kind === 'group' || kind === 'parcel' || kind === 'estate'
      || (!!object && !specHandle && (!!object.tags || !!object.symbols || !!object.group || !!object.group_id
        || !!object.group_name || object.kind === 'estate' || !!object.lens));
    if (pickish && object) {
      const pick = kind === 'group' || object.group || object.group_id || object.group_name ? 'group'
        : kind === 'estate' || object.kind === 'estate' ? 'estate' : 'parcel';
      const label = typeof title === 'string' && title.trim() ? middle(title, NAME_MAX)
        : parcelName(object) || (ref == null ? null : String(ref)) || fallbackKey || null;
      if (!label) return null;
      return {id: 0, root: true, kind: 'pick', pick, selection: {kind: pick === 'group' ? 'parcel' : pick, value: object, label: str(label, NAME_MAX)},
        label: str(label, NAME_MAX), from: 'view', name, description: note};
    }
    const how = kind === 'node' || kind === 'subtree' || kind === 'dock' ? kind : 'node';
    const handle = typeof ref === 'string' && ref.trim() ? ref : specHandle ? object[specHandle] : null;
    if (!handle) return null;
    return {id: 0, root: true, kind: 'node', how, handle: String(handle), name: name, description: note, from: 'view'};
  }
  // A node's full Workflowy name, tags and all: the daemon's first row where it sent rows, else the Markdown's first heading
  // (a node render starts "# ‹its whole name›").
  function nameFrom(held) {
    const row = Array.isArray(held?.rows) && held.rows.length ? held.rows[0] : null;
    let name = typeof row?.name === 'string' && row.name.trim() ? row.name : null;
    if (!name) { const m = /^#[ \t]+(.+)$/m.exec(String(held?.markdown || '')); name = m ? m[1] : null; }
    return name ? middle(name.trim(), NAME_MAX) : null;
  }
  // Keep both ends (including trailing AP-IDs/tags), with a nearby word boundary when it costs at most 24 characters
  // per edge. Unbroken text uses the exact character budget; never split an emoji's surrogate pair.
  function middle(value, max = TITLE_MAX) {
    const chars = Array.from(String(value || '').replace(/\s+/g, ' ').trim());
    if (chars.length <= max) return chars.join('');
    let left = Math.ceil((max - 1) / 2), start = chars.length - Math.floor((max - 1) / 2);
    if (chars[left - 1] !== ' ' && chars[left] !== ' ') {
      for (let i = left - 1; i >= Math.max(1, left - 24); i--) if (chars[i] === ' ') { left = i; break; }
    }
    if (chars[start - 1] !== ' ' && chars[start] !== ' ') {
      for (let i = start; i < Math.min(chars.length - 1, start + 24); i++) if (chars[i] === ' ') { start = i + 1; break; }
    }
    return chars.slice(0, left).join('').trimEnd() + '…' + chars.slice(start).join('').trimStart();
  }
  // Metadata keeps the existing 320-character preview for Filter; only rootText/innerText shorten the displayed copy.
  // A note's first useful line, not a blank, provenance trail, divider, fence or a generic heading the server names
  // (view_summary.skip_headings). Any other heading is useful.
  function descriptionLine(note, max = METADATA_DESC_MAX) {
    let comment = false;
    const headings = headingRegex();
    for (let line of String(note || '').split(/\r?\n/)) {
      line = line.trim();
      if (comment) { if (line.includes('-->')) comment = false; continue; }
      if (line.startsWith('<!--')) { comment = !line.includes('-->'); continue; }
      if (!line || /^(?:↩|```|~~~|[-*_]{3,}\s*$)/.test(line)) continue;
      if (headings && headings.test(line)) continue;
      return middle(line.replace(/^#{1,6}\s+/, '').replace(/^>\s?/, ''), max);
    }
    return '';
  }
  function descriptionFrom(held) {
    const markdown = String(held?.markdown || ''), heading = /^#[ \t]+[^\n]*(?:\n|$)/m.exec(markdown);
    let body = heading ? markdown.slice(heading.index + heading[0].length) : '';
    // Another rendered node's heading is not this root's note. Headings inside a node's own note remain useful.
    if (held?.rows?.length > 1) {
      const next = held.rows[1], lines = body.split('\n'), end = lines.findIndex(l => /^#{1,6}\s+/.test(l) && l.includes(next.name));
      if (end >= 0) body = lines.slice(0, end).join('\n');
    }
    return descriptionLine(body, METADATA_DESC_MAX);
  }
  // For a lens/parcel without one node or group name, its actual selection tells more than the word "Parcel".
  function parcelName(value) {
    if (typeof value === 'string') return value;
    if (!value || typeof value !== 'object') return '';
    if (value.tags) return 'Tags · ' + [].concat(value.tags).join(' · ') + (value.root ? ' · ' + value.root : '');
    if (value.symbols) return 'Symbols · ' + [].concat(value.symbols).join(' · ') + (value.root ? ' · ' + value.root : '');
    if (value.group_name) return value.group_name;
    return JSON.stringify(value);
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
  // When a root was last used, for its card: the time today, "yesterday 14:02", a weekday this week, else the date.
  function whenText(seconds, now = Date.now()) {
    if (!Number.isFinite(seconds) || seconds <= 0) return '';
    const at = new Date(seconds * 1000), today = new Date(now), day = d => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    const time = at.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}), days = Math.round((day(today) - day(at)) / 86400000);
    if (days <= 0) return time;
    if (days === 1) return 'yesterday ' + time;
    if (days < 7) return at.toLocaleDateString([], {weekday: 'short'}) + ' ' + time;
    return at.toLocaleDateString([], {month: 'short', day: 'numeric', ...(at.getFullYear() !== today.getFullYear() ? {year: 'numeric'} : {})});
  }
  // How deep an inner history goes, as a card's small badge shows it (brighter the deeper the digging).
  function depthOf(count) { return count <= 1 ? 0 : count <= 4 ? 1 : count <= 9 ? 2 : 3; }
  const utf8 = text => typeof TextEncoder === 'function' ? new TextEncoder().encode(text).length : text.length * 3;

  // @beacon[
  //   id=opc-pane@viewHistory,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
    //   comment=Owns View's inner history, shared Recent roots, saved views and the name-first header. Recent and saved roots are the server's opaque view:<view_id>; the back/forward trail lives only in this device's typed localStorage view_trail wrapper (no entries/cursor ever reaches the server) and each root also keeps its own copy under <storageKey>:view:<vid> in a 30-entry LRU, so switching roots restores that root's digging. A bare old record upgrades in place on read. Saved views and typed Recent cards paint from descriptors with no server trail (group/parcel/estate rebuild their pick selection from renderSpec) and their note ops ride the opaque key. Snapshot and restore carry the local trail through a report's frame navigation; saved doors keep their opening-only mode and cards keep whole Markdown notes with 256-character name/description cuts. A render that resolves the active handle root's own name or description persists them with one typed descriptor-only visit, and posts nothing once the listed card already carries the same words.,
  // ]
  function create({doc = document, storageKey, render, position = null, reveal = null, showTurn = null, revealPlace = 'Programs', roots = null, device = null, note = null,
    saved = null, editor = null, closeMenu = null}) {
    const $ = id => doc.getElementById('g-' + id);
    const state = {entries: [], cursor: 0, n: 0, lookups: 0, viewId: null, trailRev: 0};
    const pendingNames = new Set(), described = new Set();
    // A saved view's note on its way (the Edit Note window's status while an RA&S refines and saves it in the background,
    // then done briefly) outlines its card (cardNode); a change repaints the open list. One subscription to the window
    // (this page's or the page around's), dropped as this page goes.
    let noteWatched = null, noteUnwatch = null;
    function noteStatus(vkey) {
      const ed = (() => { try { return editor?.() || null; } catch (_) { return null; } })();
      if (ed?.subscribe && ed !== noteWatched) {
        try { noteUnwatch?.(); } catch (_) { /* the previous window's page is gone */ }
        noteWatched = ed; noteUnwatch = ed.subscribe(key => { if (String(key).startsWith('view:') && $('roots-panel') && !$('roots-panel').hidden) paintPanel(); });
      }
      try { return ed?.status ? String(ed.status(vkey) || '') : ''; } catch (_) { return ''; }
    }
    doc.defaultView?.addEventListener?.('pagehide', () => { try { noteUnwatch?.(); } catch (_) { /* gone */ } noteWatched = noteUnwatch = null; });
    const storage = () => { try { return doc.defaultView?.localStorage || null; } catch (_) { return null; } };
    const el = (tag, cls, text) => { const n = doc.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; };
    const root = () => state.entries[0] || null, current = () => state.entries[state.cursor] || null;
    // ---- opaque view ids: the server's view:<view_id> is the only identity saved and recent views use, so it is recovered
    // from the root on screen, a listed card or a saved copy with the same root_ref; the local trail alone stays per device.
    const opaqueIdOf = value => {
      if (!value || typeof value !== 'object') return null;
      if (isOpaqueViewId(value.view_id)) return value.view_id;
      if (isOpaqueViewId(value.viewId)) return value.viewId;
      const key = String(value.key || '').replace(/^view:/, '');
      return isOpaqueViewId(key) ? key : null;
    };
    function sameRootRef(value, desk) {
      if (!value || typeof value !== 'object' || !desk) return false;
      const kind = value.root_kind || value.rootKind, ref = value.root_ref || value.rootRef;
      if (typeof kind === 'string' && ref != null && kind === desk.root_kind && String(ref) === String(desk.root_ref)) return true;
      const tree = Array.isArray(value.entries) && value.entries.length ? value.entries[0] : null;
      if (!tree || typeof tree !== 'object') return false;
      const tkind = HOW[tree.how] ? tree.how : 'node';
      return tkind === desk.root_kind && !!handleKey(tree.handle) && handleKey(tree.handle) === handleKey(desk.root_ref);
    }
    const sameRootKeyOf = (value, wanted) => {
      if (!value || typeof value !== 'object' || !wanted) return false;
      const kind = value.root_kind || value.rootKind, ref = value.root_ref || value.rootRef;
      return typeof kind === 'string' && ref != null && !!HOW[kind] && kind + ':' + handleKey(ref) === wanted;
    };
    function activeViewId(key = null) {
      const first = root(), wanted = key || (first ? rootKey(first) : null);
      if ((!key || (first && rootKey(first) === key)) && isOpaqueViewId(state.viewId)) return state.viewId;
      const desk = first ? descriptorFromRoot(first) : null;
      for (const card of outer.list) {
        if (card.key === wanted || (wanted && rootKey(card.root) === wanted) || (!key && sameRootRef(card, desk))) {
          const id = opaqueIdOf(card); if (id) return id;
        }
      }
      for (const [wire, value] of Object.entries(saved?.entries?.() || {})) {
        if (!wire.startsWith('view:')) continue;
        const id = wire.slice(5); if (!isOpaqueViewId(id)) continue;
        if (wanted && (sameRootKeyOf(value, wanted) || (Array.isArray(value?.entries) && rootKey(value.entries[0]) === wanted))) return id;
        if (!key && sameRootRef(value, desk)) return id;
      }
      return !key && isOpaqueViewId(state.viewId) ? state.viewId : null;
    }
    async function viewIdNow(key = null) {
      const direct = isOpaqueViewId(key) ? key : activeViewId(key);
      if (direct) return direct;
      try { await outer.chain; } catch (_) { /* the visit failed; no opaque id to key by */ }
      return isOpaqueViewId(key) ? key : activeViewId(key);
    }
    function listedRoot() {
      const first = root(), key = first ? rootKey(first) : null;
      if (!key) return null;
      return outer.list.find(c => c.key === key || rootKey(c.root) === key || sameRootRef(c, descriptorFromRoot(first))) || null;
    }
    const sameCardKey = (a, b) => !!a && !!b && (a.key === b.key || !!(a.root && b.root && rootKey(a.root) === rootKey(b.root)));
    const viewTrailKey = vid => storageKey && vid ? storageKey + ':view:' + vid : null;
    const viewTrailIndexKey = () => storageKey ? storageKey + ':views' : null;
    function parseTrail(raw, vid) {
      if (!raw) return null;
      try {
        const parsed = JSON.parse(raw);
        if (parsed?.schema_version === 1 && parsed?.record_kind === 'view_trail' && Array.isArray(parsed?.payload?.entries)) {
          const id = String(parsed.record_id || '').replace(/^view:/, '');
          return id === vid ? {entries: parsed.payload.entries, cursor: parsed.payload.cursor} : null;
        }
        if (parsed?.v === VERSION && Array.isArray(parsed?.entries)) {
          const id = parsed.view_id || parsed.viewId;
          return id === vid ? {entries: parsed.entries, cursor: parsed.cursor} : null;
        }
      } catch (_) { /* no readable local trail */ }
      return null;
    }
    // This device's trails: the active tab's typed view_trail wrapper under storageKey (restore()/sync()) and,
    // when the opaque view id is known, that root's own copy under storageKey:view:<vid>. The server never sees
    // entries or cursor; the per-view copy keeps root A's digging when another root is shown.
    function localTrail(vid) {
      if (!vid) return null;
      try {
        return parseTrail(storage()?.getItem(viewTrailKey(vid)), vid) || parseTrail(storage()?.getItem(storageKey), vid);
      } catch (_) { return null; }
    }
    // ---- storage: bounded, validated on the way in; a failure only costs the history, never the page
    const wire = e => ({...e, lookup: e.lookup === 'pending' ? 'pending' : e.lookup || null});
    // The per-view copies are bounded to VIEW_TRAILS_MAX most recently written roots on this device.
    function keepViewTrail(vid, text) {
      const store = storage(), key = viewTrailKey(vid); if (!store || !key) return;
      try {
        store.setItem(key, text);
        let order = [];
        try { const kept = JSON.parse(store.getItem(viewTrailIndexKey()) || '[]'); order = Array.isArray(kept) ? kept.filter(isOpaqueViewId) : []; } catch (_) { order = []; }
        order = [vid, ...order.filter(id => id !== vid)];
        for (const stale of order.slice(VIEW_TRAILS_MAX)) { try { store.removeItem(viewTrailKey(stale)); } catch (_) { /* a stale copy costs nothing */ } }
        store.setItem(viewTrailIndexKey(), JSON.stringify(order.slice(0, VIEW_TRAILS_MAX)));
      } catch (_) { /* a full or blocked storage keeps this page's history only */ }
    }
    // This device's View trail, in this browser only (Architecture §3.7 item 5): the typed view_trail wrapper over the
    // same bounded inner history. The server never sees entries or cursor.
    function save() {
      const store = storage(); if (!store || !storageKey) return;
      try {
        const data = snapshot(true), id = state.viewId || rootKey(root()) || storageKey;
        const wrapper = {schema_version: 1, record_kind: 'view_trail', record_id: id, target_ref: 'view:' + id,
          revision: ++state.trailRev, payload: {entries: data.entries, cursor: data.cursor, updated_at: Date.now() / 1000},
          v: VERSION, n: data.n};
        let text = JSON.stringify(wrapper);
        while (text.length > STORE_MAX && wrapper.payload.entries.length > 2) {
          wrapper.payload.entries.splice(1, 1); wrapper.payload.cursor = Math.max(0, wrapper.payload.cursor - 1); text = JSON.stringify(wrapper);
        }
        store.setItem(storageKey, text); state.stored = text;
        if (isOpaqueViewId(state.viewId)) keepViewTrail(state.viewId, text);
      } catch (_) { /* a full or blocked storage keeps the history for this page only */ }
    }
    function cleanEntry(e, first) {
      if (!e || typeof e !== 'object' || !Number.isSafeInteger(e.id)) return null;
      const metadata = {name: middle(e.name || e.selection?.name, NAME_MAX) || null, description: str(e.description ?? e.selection?.description, METADATA_DESC_MAX), metadataVersion: e.metadataVersion === 1 ? 1 : null};
      if (first && e.selection && typeof e.selection === 'object' && PICK[e.pick] && typeof e.selection.label === 'string')
        return {id: e.id, root: true, kind: 'pick', pick: e.pick, selection: e.selection, label: str(e.selection.label, NAME_MAX), from: 'view', ...metadata};
      if (typeof e.handle !== 'string' || !e.handle.trim() || e.handle.length > 200) return null;
      const out = {id: e.id, handle: e.handle.slice(0, 200), how: HOW[e.how] ? e.how : 'node', ...metadata};
      if (!first) return out;
      const position = cleanPosition(e.position);
      const turn = cleanTurn(e.turn);
      return {...out, root: true, kind: turn ? 'turn' : position ? position.kind : 'node', from: str(e.from, 20) || 'outside', where: str(e.where, 40), active: str(e.active, 120),
        position, turn, lookup: e.lookup === 'pending' ? 'pending' : position || e.lookup === 'done' ? 'done' : null};
    }
    function load(data = null) {
      try {
        const raw = data ? null : storage()?.getItem(storageKey); state.stored = raw ?? null;
        if (!data) { if (!raw) return false; data = JSON.parse(raw); }
        if (!data || typeof data !== 'object') return false;
        const typed = data.schema_version === 1 && data.record_kind === 'view_trail' && Array.isArray(data.payload?.entries);
        if (typed) {
          const id = String(data.record_id || '').replace(/^view:/, '');
          state.viewId = isOpaqueViewId(id) ? id : null;
          state.trailRev = Number.isInteger(data.revision) ? data.revision : 1;
          data = {v: VERSION, n: data.n, cursor: data.payload.cursor, entries: data.payload.entries};
        } else if (data.v === VERSION && Array.isArray(data.entries)) {
          // A bare record from before the typed wrapper: its trail loads as before, then upgrades in place below.
          const legacy = data.view_id || data.viewId;
          state.viewId = isOpaqueViewId(legacy) ? legacy : null;
          state.trailRev = 1;
        } else return false;
        if (!data.entries.length) return false;
        const entries = data.entries.slice(0, MAX_ENTRIES).map((e, i) => cleanEntry(e, i === 0));
        if (entries.some(e => !e)) return false;
        state.entries = entries; state.cursor = Number.isSafeInteger(data.cursor) && data.cursor >= 0 && data.cursor < entries.length ? data.cursor : entries.length - 1;
        state.n = Math.max(Number.isSafeInteger(data.n) ? data.n : 0, ...entries.map(e => e.id));
        if (!typed) save();
        return true;
      } catch (_) { return false; }
    }

    // ---- the root's program position: asked of the page around this frame (the sidebar's tree), never read here
    function apply(entry, pos) {
      if (state.entries[0] !== entry) return;
      entry.position = cleanPosition(pos);
      entry.kind = entry.turn ? 'turn' : entry.position ? entry.position.kind : 'node';
      entry.lookup = 'done'; save(); queueSave(); paint();
    }
    function lookup(entry, given = null) {
      if (given) return apply(entry, given);
      if (typeof position !== 'function') { entry.lookup = null; return; }
      entry.lookup = 'pending'; paint();
      const seq = ++state.lookups;
      Promise.resolve().then(() => position(entry.handle, entry.active)).then(pos => { if (seq === state.lookups) apply(entry, pos); },
        () => { if (seq === state.lookups) apply(entry, null); });
    }

    // ---- the inner history itself
    function reroot(spec) {
      const origin = spec.origin || {};
      const entry = spec.selection
        ? {id: ++state.n, root: true, kind: 'pick', pick: PICK[spec.pick] ? spec.pick : 'parcel', selection: clone(spec.selection), label: spec.selection.label, from: 'view',
          name: middle(spec.selection.name, NAME_MAX) || null, description: descriptionLine(spec.selection.description, METADATA_DESC_MAX), metadataVersion: spec.selection.metadataVersion === 1 ? 1 : null}
        : {id: ++state.n, root: true, kind: 'node', handle: String(spec.handle || '').trim(), how: HOW[spec.how] ? spec.how : 'node', name: null,
          from: str(origin.from, 20) || 'outside', where: str(origin.where, 40), active: str(origin.active, 120), position: null, lookup: null, turn: cleanTurn(origin.turn)};
      if (entry.turn) entry.kind = 'turn';
      pendingNames.add(entry.id);
      void flushSave();  // the root leaving: its own trail stays in this browser
      state.entries = [entry]; state.cursor = 0; state.viewId = null; closeAll(); save(); paint();
      if (!entry.selection) lookup(entry, origin.position || null);
      visit(entry);
      return render(entry);
    }
    function push(handle, how = 'node') {
      const h = String(handle || '').trim(), now = current();
      if (!now) return reroot({handle: h, how, origin: {from: 'view'}});
      if (now.handle && handleKey(now.handle) && handleKey(now.handle) === handleKey(h) && (now.how || 'node') === how) { closeAll(); return render(now); }
      const entry = {id: ++state.n, handle: h, how: HOW[how] ? how : 'node', name: null};
      state.entries.splice(state.cursor + 1); state.entries.push(entry);
      while (state.entries.length > MAX_ENTRIES) state.entries.splice(1, 1);
      state.cursor = state.entries.length - 1; closeAll(); save(); queueSave(); paint();
      return render(entry);
    }
    function go(index) {
      const entry = state.entries[index]; if (!entry) return Promise.resolve(false);
      state.cursor = index; closeAll(); save(); queueSave(); paint();
      return render(entry);
    }
    function rendered(id, held) {
      const entry = state.entries.find(e => e.id === id);
      if (!entry) return;
      pendingNames.delete(id);
      const v = entry.selection?.value;
      const concrete = !entry.selection || (v && typeof v === 'object' && ['node', 'subtree', 'dock'].some(k => v[k]));
      // Group and estate render headings can be wrappers or a source-map ancestor, never their own real name.
      const name = concrete ? nameFrom(held) : null;
      const before = {name: entry.name || null, description: entry.description ?? ''};
      if (name && (!entry.selection?.name || !entry.name)) entry.name = name;
      const full = held?.request?.options?.headings_only === false && !held?.selection?.focus;
      if (concrete && full) {
        const description = descriptionFrom(held), bodyOnly = !entry.selection ? entry.how === 'node' : !!v?.node;
        // Broad/chronological views can omit the root note. Never erase a picker's description with that omission.
        if (description || bodyOnly) entry.description = description;
        if (description || bodyOnly) entry.metadataVersion = 1;
      }
      // The active root's resolved words are the server's to keep, so desktop reloads and the phone paint them. One
      // typed descriptor-only visit (never entries/cursor) persists them, and nothing is posted once the listed card
      // already carries the same name and description (a re-opened root) or a render changes neither word.
      if (concrete && state.entries[0] === entry
          && ((entry.name || null) !== before.name || (entry.description ?? '') !== before.description)) {
        const listed = listedRoot()?.root;
        const same = !!listed && (listed.name || null) === (entry.name || null)
          && (listed.description ?? '') === (entry.description ?? '');
        if (!same) visit(entry);
      }
      save(); queueSave(); paint(); scheduleDescriptions();
    }
    function restore(trail = null) {
      if (!load(trail)) return null;
      if (trail) save();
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

    // ---- Recent roots (the outer history): the pane server's list through the store glimpse.js hands in (the marks
    // layer's view-roots kind, whose cadence also brings the other device's changes). Every write goes out in order (one
    // chain), each answered with the list; a root becoming current is a visit, a change to its inner history a save
    // (debounced), a card picked from the list an open whose inner history is adopted.
    const outer = {status: roots ? 'loading' : 'off', list: [], limit: 30, limits: [10, 20, 30, 50, 100], notedMax: null, error: '', note: '',
      chain: Promise.resolve(), gen: 0, reads: 0, timer: null, pending: false, visiting: null, dirty: false, opening: null, filter: '', editing: null};
    // A card from the list, checked as the inner history checks its own root.
    function cleanCard(c) {
      if (!c || typeof c !== 'object' || typeof c.key !== 'string' || !c.key || c.key.length > 80) return null;
      const key = c.key.startsWith('view:') && isOpaqueViewId(c.key.slice(5)) ? c.key.slice(5) : c.key;
      const viewId = opaqueIdOf({...c, key}), kind = c.root_kind || c.rootKind || null;
      // The typed descriptor is the card now: a listed root from mark_views may carry no server trail at all,
      // and a group/parcel/estate root must rebuild its pick selection from the renderSpec, not a handle.
      let first = kind === 'group' || kind === 'parcel' || kind === 'estate' ? entryFromDescriptor(c, key) : null;
      if (!first) first = cleanEntry({...(c.root && typeof c.root === 'object' ? c.root : {}), id: 0}, true);
      if (!first) first = entryFromDescriptor(c, key);
      if (!first) return null;
      const count = Number.isSafeInteger(c.count) && c.count > 0 ? Math.min(c.count, MAX_ENTRIES) : 1;
      const brief = e => e && typeof e === 'object' && typeof e.handle === 'string' && e.handle.trim() ? {handle: e.handle.slice(0, 200), how: HOW[e.how] ? e.how : 'node', name: str(e.name, NAME_MAX)} : null;
      const time = v => Number.isFinite(v) ? v : null;
      return {key, viewId, rootKind: kind, rootRef: c.root_ref || c.rootRef || null, root: first, count,
        cursor: Number.isSafeInteger(c.cursor) ? Math.min(Math.max(0, c.cursor), count - 1) : 0, at: brief(c.at), last: brief(c.last),
        note: typeof c.note === 'string' ? c.note : '', device: DEVICE[c.device] ? c.device : null,
        created: time(c.created), visited: time(c.visited), saved: time(c.saved)};
    }
    // One reply from the store: the list (a change's answer, or a read), the route missing (a pane server from before it:
    // its restart), or a failure kept beside what is listed.
    function accept(reply, gen = null) {
      const data = reply?.data;
      let enriched = false;
      if (data && data.schemaVersion === 1 && Array.isArray(data.roots)) {
        if (gen !== null && gen !== outer.gen) return false;  // a write answered since this read went out: its list is newer
        outer.gen++;
        outer.list = data.roots.map(cleanCard).filter(Boolean);
        const key = root() ? rootKey(root()) : null;
        const fresh = key ? outer.list.find(c => c.key === key || rootKey(c.root) === key || sameRootRef(c, descriptorFromRoot(root())))?.root : null;
        if (fresh) enriched = mergeMetadata(root(), fresh);
        if (Array.isArray(data.limits) && data.limits.length && data.limits.every(Number.isSafeInteger)) outer.limits = data.limits;
        if (Number.isSafeInteger(data.limit)) outer.limit = data.limit;
        if (data.notedMax === null || Number.isSafeInteger(data.notedMax)) outer.notedMax = data.notedMax;
        outer.status = 'ready'; outer.error = reply.ok === false && data.status !== 'missing' ? String(data.error || 'HTTP ' + reply.status) : '';
        if (data.status === 'missing') outer.note = 'That root is no longer in the list (removed, or past the limit on another device).';
      } else if (!data && (reply?.status === 404 || reply?.status === 405)) {
        outer.status = 'missing'; outer.error = '';
      } else {
        if (outer.status !== 'ready') outer.status = 'error';
        outer.error = String(data?.error || reply?.error || (reply?.status ? 'HTTP ' + reply.status : 'the pane server did not answer'));
      }
      if (enriched) { save(); paint(); } else paintOuter();
      scheduleDescriptions();
      return true;
    }
    function mergeMetadata(target, fresh) {
      if (!target || target.metadataVersion === 1 || fresh?.metadataVersion !== 1) return false;
      if (fresh.name) target.name = middle(fresh.name, NAME_MAX);
      target.description = str(fresh.description, METADATA_DESC_MAX) || ''; target.metadataVersion = 1;
      return true;
    }
    // Metadata is independent of the ordered visit/save chain: a slow daemon never holds up a View render or a note.
    // A reply contributes metadata only, never its older order/cursor/notes. Failed/missing roots keep their old words.
    // @beacon[
    //   id=opc-pane@viewHistoryDescribe,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Backfills missing root metadata in independent batches of at most 12; waits for an already-started render to supply its own facts, merges only name/description/version, and attempts a missing root only once per page. Never queues behind or ahead of visits/saves, restores an old list, or renders a card.,
    // ]
    function scheduleDescriptions() {
      if (!roots?.describe || outer.status !== 'ready' || outer.describing) return;
      const candidates = () => cards().filter(c => outer.list.some(listed => sameCardKey(listed, c)) && c.root.metadataVersion !== 1 && !described.has(c.key) && !pendingNames.has(c.root.id)).slice(0, 12);
      if (!candidates().length) return;
      outer.describing = Promise.resolve().then(async () => {
        for (;;) {
          const batch = candidates();
          if (!batch.length) break;
          const keys = batch.map(c => isOpaqueViewId(c.key) ? 'view:' + c.key : c.key); batch.forEach(c => described.add(c.key));
          let reply; try { reply = await roots.describe(keys); } catch (_) { continue; }
          if (!reply?.ok || !Array.isArray(reply.data?.roots)) continue;
          let changed = false;
          for (const fresh of reply.data.roots) {
            const fkey = String(fresh.key || '').replace(/^view:/, '');
            if (mergeMetadata(outer.list.find(c => c.key === fkey || c.key === fresh.key)?.root, fresh.root)) changed = true;
            if (root() && (rootKey(root()) === fkey || rootKey(fresh.root) === rootKey(root())) && mergeMetadata(root(), fresh.root)) changed = true;
          }
          if (changed) { save(); paint(); }
        }
      }).finally(() => { outer.describing = null; scheduleDescriptions(); });
    }
    async function readOuter() {
      if (!roots) return null;
      const gen = outer.gen, seq = ++outer.reads;
      let reply;
      try { reply = await roots.read(); } catch (e) { reply = {ok: false, status: 0, data: null, error: e.message}; }
      if (seq !== outer.reads) return null;
      accept(reply, gen);
      return reply;
    }
    function writeOuter(change, options = {}) {
      if (!roots || outer.status === 'missing') return Promise.resolve(null);
      const send = () => Promise.resolve().then(() => roots.write({schemaVersion: 1, ...change}, options))
        .catch(e => ({ok: false, status: 0, data: null, error: e.message}))
        .then(reply => { accept(reply); return reply; });
      outer.chain = outer.chain.then(send, send);
      return outer.chain;
    }
    // This page's inner history as Recent roots keeps it (bounded as the page's own store is, and in bytes for the server).
    function snapshot(inner = false) {
      if (inner) return {v: VERSION, n: state.n, cursor: state.cursor, entries: state.entries.map(wire)};
      const first = root(), key = first ? rootKey(first) : null; if (!key) return null;
      const entries = state.entries.map(wire); let cursor = state.cursor;
      while (entries.length > 2 && utf8(JSON.stringify(entries)) > OUTER_BYTES) { entries.splice(1, 1); cursor = Math.max(0, cursor - 1); }
      return {key, entries, cursor: Math.min(cursor, entries.length - 1)};
    }
    function queueSave() {
      if (!roots || outer.status === 'missing' || !root()) return;
      outer.pending = true;
      if (outer.visiting) { outer.dirty = true; return; }  // after the visit's answer, which may bring the root's digging back
      clearTimeout(outer.timer); outer.timer = setTimeout(() => void flushSave(), SAVE_MS);
    }
    // The trail is this device's own: flushSave only writes it locally. Nothing about entries/cursor ever goes to the
    // server (the old {op: 'save', entries, cursor} POST is gone); the caller's keepalive flag has no work left to do.
    function flushSave(_keepalive = false) {
      clearTimeout(outer.timer); outer.timer = null;
      outer.pending = false;
      save();
      return Promise.resolve(null);
    }
    // A root becoming current: listed again on top; a root already listed brings its digging back, ahead of the root
    // shown (only while the inner history is still that root alone: a tap meanwhile wins).
    // A root becoming current: a typed visit opens (or mints) its mark_views row and answers the opaque view id this
    // device's trail is keyed by. No entries/cursor trail rides along; opened's own trail, if any, is adopted inward.
    function visit(entry) {
      const descriptor = descriptorFromRoot(entry);
      if (!roots || !descriptor.root_ref || outer.status === 'missing') return;
      outer.visiting = entry; outer.note = '';
      void writeOuter({op: 'visit', ...descriptor, ...(device ? {device} : {})}).then(reply => {
        if (outer.visiting === entry) outer.visiting = null;
        const opened = reply?.data?.opened, vid = opaqueIdOf(opened);
        if (vid && state.entries[0] === entry) { state.viewId = vid; save(); }
        if (opened && state.entries[0] === entry && state.entries.length === 1 && Array.isArray(opened.entries)) {
          const later = opened.entries.slice(1, MAX_ENTRIES).map(e => cleanEntry(e, false)).filter(Boolean);
          if (later.length) { state.entries.push(...later.map(e => ({...e, id: ++state.n}))); save(); paint(); }
        }
        if (outer.dirty) { outer.dirty = false; queueSave(); }
      });
    }
    // A card picked from the list: that root's whole inner history, at its cursor, rendered. A typed descriptor
    // with no server trail opens at this device's own trail for the root, else at the card itself.
    async function select(key) {
      const first = root(), vid = isOpaqueViewId(key) ? key : activeViewId(key);
      if (first && (rootKey(first) === key || (vid && state.viewId === vid))) { closeRoots(); return true; }
      void flushSave();
      outer.opening = key; outer.note = ''; paintOuter();
      const reply = await writeOuter({op: 'open', key: vid ? 'view:' + vid : key, ...(device ? {device} : {})});
      if (outer.opening === key) outer.opening = null;
      const opened = reply?.data?.opened;
      if (!opened) { paintOuter(); return false; }
      const openedId = isOpaqueViewId(opened.key) ? opened.key : opaqueIdOf(opened) || vid || key;
      let trail = localTrail(openedId);
      if (!trail && Array.isArray(opened.entries) && opened.entries.length) trail = {entries: opened.entries, cursor: opened.cursor};
      if (!trail) { const entry = entryFromDescriptor(opened, openedId); if (entry) trail = {entries: [entry], cursor: 0}; }
      if (!trail) { outer.error = 'That root could not be read back.'; paintOuter(); return false; }
      return adopt({...opened, entries: trail.entries, cursor: trail.cursor});
    }
    function adopt(opened) {
      const entries = opened.entries.slice(0, MAX_ENTRIES), first = cleanEntry(entries[0], true);
      if (!first) { outer.error = 'That root could not be read back.'; paintOuter(); return Promise.resolve(false); }
      state.entries = [first, ...entries.slice(1).map(e => cleanEntry(e, false)).filter(Boolean)].map(e => ({...e, id: ++state.n}));
      state.cursor = Math.min(Math.max(0, Number.isSafeInteger(opened.cursor) ? opened.cursor : 0), state.entries.length - 1);
      const vid = opaqueIdOf(opened); if (vid) state.viewId = vid;
      closeAll(); save(); paint();
      if (!first.selection && first.lookup === 'pending') lookup(state.entries[0]);
      return render(current());
    }
    // @beacon[
    //   id=opc-pane@viewNoteSubject,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=What ✍️ reads for a View note (the Edit Note window's context.view; note-editor.js viewRenders reads it): one render request per entry of the root's outer history, as View itself asks for it (the root's own pick, else its handle as Node, Subtree or Dock, then each handle opened from it), full rather than headings only (an estate keeps each parcel's own read), in trail order, an entry repeated only once, the cursor's marked where Dan stopped. A saved view's typed descriptor, this device's local trail for it, and the root on screen give them at once; any other Recent root reads its trail when the writer starts.,
    // ]
    function noteSubject(title, trail, card = null) {
      const material = t => {
        const entries = Array.isArray(t?.entries) ? t.entries.slice(0, MAX_ENTRIES) : [], renders = [], seen = new Set();
        entries.forEach((e, i) => {
          if (!e || typeof e !== 'object') return;
          const sel = i === 0 && e.selection && typeof e.selection === 'object' ? e.selection : null, how = HOW[e.how] ? e.how : 'node';
          const handle = typeof e.handle === 'string' ? e.handle.trim() : '';
          const request = sel ? {kind: sel.kind || 'parcel', value: sel.value, options: sel.kind === 'estate' ? {} : {headings_only: false}}
            : handle ? {kind: 'parcel', value: {[how]: handle}, options: {headings_only: false}} : null;
          const id = request && JSON.stringify(request);
          if (!request || seen.has(id)) return;
          seen.add(id);
          const name = i === 0 ? rootText(cleanEntry({...e, id: 0}, true) || {handle}, false).title : innerText(e).title;
          renders.push({label: (i === 0 ? 'the root · ' : 'opened from it · ') + name, request, ...(i === t.cursor ? {here: true} : {})});
        });
        return {renders};
      };
      const have = trail || (card?.here ? snapshot() : null);
      return {view: have ? {title, ...material(have)} : {title, material: async () => material(card ? await trailOf(card) : null)}};
    }
    // @beacon[
    //   id=opc-pane@viewRootNote,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=A Recent-root note on the phone opens the page's shared 16000-character Edit Note window with the same ⌨ Refine and recovery as every other note, and ✍️ from that root's outer history (noteSubject). A local shared editor is recognised by open rather than a versions API. Save and background RA&S pass the captured base, exact text and operation id for this root's key through the existing roots writer, and a lost reply stays that same operation. Desktop or no editor retains the equally sized inline card box, its own base, native focus, and an on-demand versions list whose Use and Keep both joined actions are ordinary note saves. Saved-view notes remain independent.,
    // ]
    function noteApi() {
      if (globalThis.opcNoteEditor?.open) return globalThis.opcNoteEditor;
      try { return globalThis.parent?.opcNoteEditor || null; } catch (_) { return null; }
    }
    function rootVersions(key) {
      const route = globalThis.opcMarks?.kind?.('view-roots') ? '/api/marks/view-roots' : '/api/view/roots';
      const vid = isOpaqueViewId(key) ? key : activeViewId(key), wire = vid ? 'view:' + vid : key;
      return fetch(route + '?' + new URLSearchParams({key: wire, versions: '1'}), {cache: 'no-store', credentials: 'same-origin'}).then(async response => {
        const data = await response.json().catch(() => null);
        if (!response.ok || !Array.isArray(data?.versions)) throw new Error(data?.error || 'versions unavailable');
        return data;
      });
    }
    function savedVersions(vkey) {
      return saved.lookup({key: vkey, versions: '1'}).then(reply => {
        if (!reply?.ok || !Array.isArray(reply.data?.versions)) throw new Error(reply?.error || 'versions unavailable');
        return reply.data;
      });
    }
    function startNote(key) {
      const card = cards().find(c => c.key === key || rootKey(c.root) === key); if (!card) return;
      const ed = device === 'phone' ? (() => { try { return editor?.() || null; } catch (_) { return null; } })() : null;
      if (ed?.open) {
        const t = rootText(card.root || {handle: key}, false), noteKey = 'recent-root:' + key;
        const versions = () => rootVersions(key);
        ed.registerVersions?.(noteKey, versions);
        // The editor (including background RA&S) keeps this key and passes its captured edit, not the later current root.
        return ed.open({title: '📝 Note · ' + t.title, subtitle: 'Recent root · ' + t.source, text: card.note || '', key: noteKey,
          context: noteSubject(t.title, null, card),
          save: (text, capture) => saveNote({key, text: capture?.text ?? text, base: capture?.base, operationId: capture?.operationId, retry: capture?.retry, parts: capture?.parts, fromEditor: true}),
          versions});
      }
      outer.editing = {key, text: card.note || '', base: card.note || ''}; paintPanel(true);
      const area = $('roots-list')?.querySelector?.('textarea');
      area?.focus?.(); try { area?.setSelectionRange?.(area.value.length, area.value.length); } catch (_) { /* the caret where it lands */ }
    }
    // @beacon[
    //   id=opc-pane@viewRootNoteSave,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Captures each Recent-root or saved-view Save's key, exact text, base and operation id before yielding and queues its listing prerequisite and note together through the existing ordered writer. A resend after an unacknowledged attempt reuses that id with retry. Only the latest issued Save can settle that same unchanged inline edit, including the saved-view fallback; older ACKs preserve restored words and the original textarea and focus. A shared-editor save returns the C8 result and does not turn a lost reply into a decided failure. No slice of modern text. The saved-view branch stays field-only.,
    // ]
    function rootOperationId() {
      try { if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID(); } catch (_) { /* no UUID */ }
      return 'op-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
    }
    function operationFor(editing, text) {
      if (typeof editing.operationId === 'string' && editing.operationId) return {operationId: editing.operationId, retry: editing.retry === true};
      if (editing.unacked && editing.unacked.text === text) return {operationId: editing.unacked.operationId, retry: true};
      return {operationId: rootOperationId(), retry: false};
    }
    function noteFields(text, base, operation, parts) {
      return {text, ...(typeof base === 'string' ? {base} : {}), operationId: operation.operationId,
        ...(operation.retry ? {retry: true} : {}), ...(Array.isArray(parts) && parts.length ? {parts} : {})};
    }
    function editorResult(data) {
      const result = {ok: true};
      for (const field of ['outcome', 'current', 'keptVersionId', 'snapshotRevision']) {
        if (typeof data?.[field] === 'string') result[field] = data[field];
      }
      return result;
    }
    function replyArrived(reply) {
      return !!reply && (reply.ok !== false || reply.status > 0);
    }
    async function saveNote(editing = outer.editing) {
      if (!editing) return false;
      if (editing.saved) {
        const vkey = savedKey(editing.key), now = saved?.get(vkey);
        if (!now) { paintPanel(); return false; }
        const text = editing.text, operation = operationFor(editing, text), submission = {operationId: operation.operationId, text};
        editing.submission = submission;  // only the latest issued Save owns settlement of this edit
        const ok = await saved.set(vkey, noteFields(text, typeof editing.base === 'string' ? editing.base : (now.note || ''), operation, editing.parts));
        const arrived = ok || (typeof saved.received === 'function' ? saved.received() !== false : true);
        if (!arrived) editing.unacked = {operationId: operation.operationId, text};
        else if (editing.unacked?.operationId === operation.operationId) editing.unacked = null;
        const unchanged = outer.editing === editing && editing.submission === submission && editing.text === text;
        if (ok && unchanged) outer.editing = null;
        paintPanel(!!ok && unchanged);
        const result = saved.noteResult?.()?.[vkey];
        if (result?.keptVersionId || result?.outcome === 'keptBoth' || result?.outcome === 'merged') noteApi()?.noteAvailability?.(vkey);
        return !!ok;
      }
      // Capture this Save before any await; the inline input listener can keep changing the edit object meanwhile.
      const {key, text, parts} = editing, fromEditor = editing.fromEditor === true, operation = operationFor(editing, text), submission = {operationId: operation.operationId, text};
      if (!fromEditor) editing.submission = submission;  // only the latest issued Save owns settlement of this edit
      const base = typeof editing.base === 'string' ? editing.base : (fromEditor ? undefined : '');
      // Enqueue listing and note together before yielding: a later Save cannot overtake this note while listing waits.
      // The note rides on the opaque view key; the local trail never does.
      if (root() && rootKey(root()) === key && !listedRoot()) void visit(root());
      const vid = await viewIdNow(key), wire = vid ? 'view:' + vid : key;
      const reply = await writeOuter({op: 'note', key: wire, ...noteFields(text, base, operation, parts)});
      const received = replyArrived(reply);
      if (!fromEditor) {
        if (!received) editing.unacked = {operationId: operation.operationId, text};
        else if (editing.unacked?.operationId === operation.operationId) editing.unacked = null;
      }
      if (reply?.ok !== false && reply?.data?.schemaVersion === 1) {
        const settled = !fromEditor && outer.editing === editing && editing.submission === submission && editing.text === text;
        if (settled) outer.editing = null;
        paintPanel(settled);
        if (reply.data.keptVersionId || reply.data.outcome === 'keptBoth' || reply.data.outcome === 'merged') noteApi()?.noteAvailability?.('recent-root:' + key);
        return fromEditor ? editorResult(reply.data) : true;
      }
      if (fromEditor) {
        const error = new Error(reply?.error || 'not saved');
        error.received = received;
        error.status = reply?.status || 0;
        throw error;
      }
      paintPanel(); return false;
    }
    function cancelNote() { outer.editing = null; paintPanel(true); }
    // Inline version choice: a fresh ordinary note, base omitted so the existing missing-base save keeps the prior
    // current. A distinct textarea buffer is not this save and is not cleared or rebuilt.
    function joinInline(versions, currentText) {
      const api = noteApi();
      if (api?.joinVersions) return api.joinVersions(versions, currentText);
      const seen = new Set(), parts = [];
      for (const text of [currentText, ...(versions || []).map(version => version.text)]) {
        if (typeof text !== 'string' || seen.has(text)) continue;
        seen.add(text); parts.push(text);
      }
      return parts.join('\n\n---\n\n');
    }
    async function applyInlineVersion(text) {
      const editing = outer.editing;
      if (!editing || typeof text !== 'string') return false;
      const area = $('roots-list')?.querySelector?.('textarea');
      const distinct = !!area && area.value !== text;
      const operation = {operationId: rootOperationId(), retry: false};
      let ok = false;
      if (editing.saved) {
        const vkey = savedKey(editing.key), now = saved?.get(vkey);
        if (!now) return false;
        ok = await saved.set(vkey, noteFields(text, undefined, operation));
        const result = saved.noteResult?.()?.[vkey];
        if (ok && (result?.keptVersionId || result?.outcome === 'keptBoth' || result?.outcome === 'merged')) noteApi()?.noteAvailability?.(vkey);
      } else {
        if (root() && rootKey(root()) === editing.key && !listedRoot()) void visit(root());
        const vid = await viewIdNow(editing.key), wire = vid ? 'view:' + vid : editing.key;
        const reply = await writeOuter({op: 'note', key: wire, ...noteFields(text, undefined, operation)});
        ok = reply?.ok !== false && reply?.data?.schemaVersion === 1;
        if (ok && (reply.data.keptVersionId || reply.data.outcome === 'keptBoth' || reply.data.outcome === 'merged')) noteApi()?.noteAvailability?.('recent-root:' + editing.key);
      }
      if (!ok || distinct || outer.editing !== editing) return ok;
      if (!area || area.value === text) { outer.editing = null; paintPanel(true); }
      return true;
    }
    async function toggleInlineVersions(list) {
      const editing = outer.editing;
      if (!editing) return;
      if (!list.hidden) { list.hidden = true; return; }
      list.hidden = false;
      list.replaceChildren(el('p', 'opc-note-versions-status', 'Reading versions…'));
      let data = null, failed = '';
      try {
        data = editing.saved ? await savedVersions(savedKey(editing.key)) : await rootVersions(editing.key);
        if (!data || !Array.isArray(data.versions)) throw new Error(data?.error || 'versions unavailable');
      } catch (error) { failed = error?.message || 'versions unavailable'; data = null; }
      if (outer.editing !== editing) return;
      list.replaceChildren();
      if (!data) {
        const status = el('p', 'opc-note-versions-status', 'Versions are unavailable. Save still works; your words stay in the note.');
        if (failed) status.title = failed;
        list.append(status);
        return;
      }
      const currentText = typeof data.current === 'string' ? data.current : '';
      for (const version of data.versions) {
        const row = el('div', 'opc-note-version'), words = el('pre', 'opc-note-version-text');
        const use = el('button', 'opc-note-button opc-note-version-use', 'Use this version');
        words.textContent = version.text; use.type = 'button'; use.dataset.act = 'use-version';
        use.title = 'Save this exact version as the note. Words still being typed stay in the note.';
        use.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); void applyInlineVersion(version.text); });
        row.append(words, use); list.append(row);
      }
      if ((Number(data.versionCount) || data.versions.length) > 1) {
        const join = el('button', 'opc-note-button opc-note-versions-join', 'Keep both joined');
        join.type = 'button'; join.dataset.act = 'join-versions';
        join.title = 'Save the exact versions joined, as an ordinary note. A join over ' + noteLimit().toLocaleString() + ' characters stays here and is not the current note.';
        join.addEventListener('click', event => {
          event.preventDefault(); event.stopPropagation();
          const joined = joinInline(data.versions, currentText), limit = noteLimit();
          if (joined.length > limit) {
            const words = el('pre', 'opc-note-version-text'); words.textContent = joined;
            list.append(el('p', 'opc-note-versions-status', 'Joined note is ' + joined.length.toLocaleString() +
              ' characters, over the ' + limit.toLocaleString() + ' current-note limit, so it is not the current note. The full words stay here; nothing was cut.'), words);
            return;
          }
          void applyInlineVersion(joined);
        });
        list.append(join);
      }
    }
    async function removeRoot(key) {
      const vid = isOpaqueViewId(key) ? key : activeViewId(key);
      await writeOuter({op: 'remove', key: vid ? 'view:' + vid : key});
      paintPanel(true);
    }
    function setLimit(limit) { return writeOuter({op: 'limit', limit: Number(limit)}); }
    // The cards as shown: the root on screen first (its count, place and name from this page, newer than the list's),
    // then the list's order (most recently used first).
    function cards() {
      const first = root(), key = first ? rootKey(first) : null;
      const listed = key ? outer.list.find(c => c.key === key || rootKey(c.root) === key || sameRootRef(c, descriptorFromRoot(first))) || null : null;
      const rest = outer.list.filter(c => c !== listed);
      if (!key) return rest;
      const here = {...(listed || {note: '', device: DEVICE[device] ? device : null}), key, root: first, count: state.entries.length, cursor: state.cursor,
        at: state.cursor ? current() : null, last: state.entries.length > 1 ? state.entries.at(-1) : null, here: true};
      return [here, ...rest];
    }

    // ---- Saved views (the marks layer's view-saved kind, which glimpse.js hands in as `saved`): one frozen copy per root
    // of its whole inner history and cursor, with its own note, kept until unstarred and shared by the phone and the
    // desktop. Keyed view:‹root key›, so a Recent-roots card's ★ is lit by a join at read time, never a second copy of
    // its state. A ★ copies the card's note once; after that the two notes are independent.
    const SHOW_KEY = 'pane_view_roots_show_v1:' + (device || 'page');
    const savedKey = key => 'view:' + key, savedOn = () => !!saved && !saved.gone?.() && (saved.available || saved.status?.() === 'error' || saved.status?.() === 'unavailable');
    // The only fields a saved view carries on the wire: the opaque id and its typed root descriptor (never a trail).
    const savedValue = (vid, desk, note) => ({view_id: vid, root_kind: desk.root_kind, root_ref: desk.root_ref,
      renderSpec: desk.render_spec, rootTitle: desk.root_title, rootDescription: desk.root_description,
      note: note ?? '', ...(device ? {device} : {}), whole: true});
    // A card's ★ joins the opaque saved copy: the card's own id, or the root on screen's, never a compound key.
    function cardSavedKey(card) {
      const vid = isOpaqueViewId(card?.key) ? card.key : card?.here ? activeViewId() : card?.viewId || null;
      return vid ? savedKey(vid) : null;
    }
    const views = {show: (() => { try { return storage()?.getItem(SHOW_KEY) === 'saved' ? 'saved' : 'all'; } catch (_) { return 'all'; } })(),
      openingShow: null, busy: new Set(), undo: null, undoTimer: null};
    // A direct Saved door selects this opening only; Recent roots keeps the switch's remembered choice.
    const savedMode = () => (views.openingShow ?? views.show) === 'saved' && savedOn();
    // A saved view as a card: the same shape as a Recent-roots card (cleanCard's), from its frozen copy.
    function savedCard(key, value) {
      const entries = Array.isArray(value?.entries) ? value.entries.slice(0, MAX_ENTRIES) : [];
      const kind = value?.root_kind || value?.rootKind || 'node';
      // A typed opaque descriptor (mark_views) paints its root from root_kind/root_ref/rootTitle with no server
      // trail; group/parcel/estate rebuild the pick from renderSpec instead of flattening to a node handle.
      let first = kind === 'group' || kind === 'parcel' || kind === 'estate' ? entryFromDescriptor(value, key) : null;
      if (!first && entries.length) first = cleanEntry({...(entries[0] && typeof entries[0] === 'object' ? entries[0] : {}), id: 0}, true);
      if (!first) first = entryFromDescriptor(value, key);
      if (!first) return null;
      const count = entries.length || 1, cursor = entries.length && Number.isSafeInteger(value.cursor) ? Math.min(Math.max(0, value.cursor), count - 1) : 0;
      const brief = e => e && typeof e === 'object' && typeof e.handle === 'string' && e.handle.trim() ? {handle: e.handle.slice(0, 200), how: HOW[e.how] ? e.how : 'node', name: str(e.name, NAME_MAX)} : null;
      const time = v => Number.isFinite(v) ? v : null;
      return {key, root: first, count, cursor, at: cursor && entries[cursor] ? brief(entries[cursor]) : null, last: count > 1 ? brief(entries[count - 1]) : null,
        note: typeof value?.note === 'string' ? value.note : '', device: DEVICE[value?.device] ? value.device : null, saved: time(value?.saved),
        here: !!root() && (state.viewId === key || rootKey(root()) === key || sameRootRef(value, descriptorFromRoot(root()))), isSaved: true};
    }
    // ★ Saved: the most recently saved first.
    function savedCards() {
      if (!savedOn()) return [];
      return Object.entries(saved.entries()).filter(([k]) => k.startsWith('view:')).map(([k, v]) => savedCard(k.slice(5), v)).filter(Boolean)
        .sort((a, b) => (b.saved || 0) - (a.saved || 0));
    }
    // What a ★ on a card saves: the root on screen from this page's own inner history (what its card shows, newer than
    // the list's copy); any other card from Recent roots' copy, read without a visit (GET ?key=, no reordering).
    async function trailOf(card) {
      if (card.here) { const snap = snapshot(); return snap ? {entries: snap.entries, cursor: snap.cursor} : null; }
      const vid = isOpaqueViewId(card.key) ? card.key : card.viewId || null;
      const local = localTrail(vid || card.key);
      if (local) return local;
      let reply = null;
      try { reply = await roots?.get?.(vid ? 'view:' + vid : card.key); } catch (_) { reply = null; }
      const opened = reply?.data?.opened;
      if (opened && Array.isArray(opened.entries) && opened.entries.length)
        return {entries: opened.entries, cursor: Number.isSafeInteger(opened.cursor) ? opened.cursor : 0};
      const entry = entryFromDescriptor(opened || card, vid || card.key);
      return entry ? {entries: [entry], cursor: 0} : null;
    }
    // @beacon[
    //   id=opc-pane@viewSavedStar,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=A ★ saves the root's typed descriptor and note, keyed only by the server's opaque view:<view_id> (never a compound view:node:ap:* key and never a server trail). The id comes from the visit's reply, a listed card or a matching saved copy; while the saved list has never been read the press reads first, and a known lit star unstars with the existing ten-second Undo. Note-only writes carry text instead so they cannot replace the descriptor.,
    // ]
    async function starRoot(key) {
      if (!savedOn() || views.busy.has(key)) return false;
      const vid = await viewIdNow(key);
      if (!vid) { outer.note = 'That root has no view id yet; open it in View once more, then ★ Save this view.'; return false; }
      const vkey = savedKey(vid);
      if (saved.available) {
        if (saved.has(vkey)) return unstarSaved(vid);
      } else {
        const reply = await saved.recoverRead();
        const fromAnswer = reply?.ok && reply.adopted === false && reply.data?.entries && typeof reply.data.entries[vkey] === 'object'
          ? reply.data.entries[vkey] : null;
        if (saved.has(vkey) || fromAnswer) { paintPanel(); return true; }
      }
      const card = cards().find(c => c.key === key || c.key === vid || rootKey(c.root) === key); if (!card) return false;
      views.busy.add(key); paintPanel();
      try {
        const desk = card.here && root() ? descriptorFromRoot(root()) : descriptorFromRoot(card.root);
        return await saved.set(vkey, savedValue(vid, desk, card.note || ''));
      } finally { views.busy.delete(key); paintPanel(); }
    }
    // ⋯ → ★ Save this view, or ↻ Save again (⋯, or the saved card of the root on screen): from where you are now. A first
    // save copies the root's Recent-roots note once; Save again keeps the saved view's own note.
    async function saveView() {
      const first = root();
      if (!savedOn() || !first) return false;
      const vid = await viewIdNow(), vkey = vid ? savedKey(vid) : null, listed = listedRoot();
      if (!vid) { outer.note = 'That root has no view id yet; open it in View once more, then ★ Save this view.'; return false; }
      const desk = descriptorFromRoot(first);
      const commit = had => saved.set(vkey, savedValue(vid, desk, had?.note ?? listed?.note ?? '')).then(ok => {
        if (ok) note?.(had ? 'Saved again: this view keeps its root and your note.' : 'Saved: this view stays in Recent roots → ★ Saved until you unstar it.');
        return ok;
      });
      if (saved.available) return commit(saved.get(vkey));
      return saved.recoverRead().then(reply => {
        const fromAnswer = reply?.ok && reply.adopted === false && reply.data?.entries && typeof reply.data.entries[vkey] === 'object'
          ? reply.data.entries[vkey] : null;
        return commit(fromAnswer || saved.get(vkey));
      });
    }
    function unstarSaved(key) {
      const vid = isOpaqueViewId(key) ? key : activeViewId(key);
      if (!vid) return Promise.resolve(false);
      const vkey = savedKey(vid), was = saved?.get(vkey); if (!was) return Promise.resolve(true);
      clearTimeout(views.undoTimer);
      views.undo = {key: vkey, value: was, name: rootText(savedCard(vid, was)?.root || {handle: vid}, false).title};
      views.undoTimer = setTimeout(() => { views.undo = null; paintUndo(); }, UNDO_MS);
      paintUndo();
      return saved.remove(vkey);
    }
    function undoUnstar() {
      const undo = views.undo; if (!undo) return Promise.resolve(false);
      views.undo = null; clearTimeout(views.undoTimer); paintUndo();
      // Never a server trail, and never GET's read-only projections: restore only the descriptor and its note.
      const {entries: _entries, cursor: _cursor, viewId: _viewId, view_id: _view_id, saved: _saved, visited: _visited,
        noted: _noted, root: _root, ...value} = undo.value || {};
      return saved.set(undo.key, {...value, whole: true});
    }
    // Unstarred · Undo, above the list for ten seconds.
    function paintUndo() {
      const list = $('roots-list'); if (!list) return;
      let box = $('roots-undo');
      if (!box) {
        box = el('div', 'g-roots-undo'); box.id = 'g-roots-undo'; box.setAttribute('role', 'status'); list.before(box);
        box.addEventListener('click', event => { if (event.target.closest?.('button')) void undoUnstar(); });
      }
      box.hidden = !views.undo;
      if (!views.undo) { box.replaceChildren(); return; }
      const undo = el('button', 'g-rcard-act', 'Undo'); undo.type = 'button';
      box.replaceChildren(el('span', 'g-roots-undo-text', 'Unstarred: ' + views.undo.name), undo);
    }
    function savedTrail(key, value) {
      if (Array.isArray(value?.entries) && value.entries.length) return {entries: value.entries, cursor: value.cursor};
      const card = savedCard(key, value);
      return card ? {entries: [card.root], cursor: 0} : null;
    }
    // A typed descriptor with no server trail opens at its root, or at this device's own trail when the saved root is the
    // one this browser left (the one piece a saved view no longer carries across devices).
    function openSaved(key) {
      const vid = isOpaqueViewId(key) ? key : activeViewId(key);
      const value = vid ? saved?.get(savedKey(vid)) : null; if (!value) return Promise.resolve(false);
      void flushSave();  // the root leaving: its trail stays in this browser
      outer.note = '';
      state.viewId = vid;
      const opened = Array.isArray(value.entries) && value.entries.length ? {entries: value.entries, cursor: value.cursor}
        : localTrail(vid) || savedTrail(vid, value);
      if (!opened) return Promise.resolve(false);
      return adopt(opened);
    }
    // A saved view's own note: the Edit Note window (note-editor.js, from this page or the page around it, with its
    // Refine, and ✍️ writing from its frozen trail's renders: noteSubject), else the card's note box. Never the Recent-roots note of the same root.
    function noteSaved(key) {
      const vid = isOpaqueViewId(key) ? key : activeViewId(key);
      const vkey = vid ? savedKey(vid) : null, value = vkey ? saved?.get(vkey) : null; if (!value) return false;
      const ed = (() => { try { return editor?.() || null; } catch (_) { return null; } })();
      if (ed?.open) {
        const t = rootText(savedCard(vid, value)?.root || {handle: vid}, false);
        const versions = () => savedVersions(vkey);
        ed.registerVersions?.(vkey, versions);
        return ed.open({title: '📝 Note · ' + t.title, subtitle: 'Saved view · ' + t.source, text: value.note || '', key: vkey, versions,
          context: noteSubject(t.title, savedTrail(vid, value)),
          save: async (text, capture) => { const now = saved.get(vkey); if (!now) throw new Error('that view is no longer saved');
            const fields = capture && typeof capture.text === 'string' ? noteFields(capture.text, capture.base, {operationId: capture.operationId, retry: capture.retry === true}, capture.parts)
              : noteFields(text, now.note || '', operationFor({}, text));
            const ok = await saved.set(vkey, fields);
            if (!ok) {
              const error = new Error(typeof saved.error === 'function' ? (saved.error() || 'not saved') : 'not saved');
              error.received = typeof saved.received === 'function' ? saved.received() !== false : true;
              throw error;
            }
            const result = typeof saved.noteResult === 'function' ? saved.noteResult()?.[vkey] : null;
            if (result?.keptVersionId || result?.outcome === 'keptBoth' || result?.outcome === 'merged') noteApi()?.noteAvailability?.(vkey);
            return result || {ok: true}; }});
      }
      outer.editing = {key: vid, text: value.note || '', base: value.note || '', saved: true}; paintPanel(true);
      const area = $('roots-list')?.querySelector?.('textarea');
      area?.focus?.(); try { area?.setSelectionRange?.(area.value.length, area.value.length); } catch (_) { /* the caret where it lands */ }
      return true;
    }
    function setShow(show) {
      views.show = show === 'saved' ? 'saved' : 'all';
      views.openingShow = null;
      try { storage()?.setItem(SHOW_KEY, views.show); } catch (_) { /* this page only */ }
      outer.editing = null; paintOuter(true);
    }
    // ⋯'s item for the root on screen: ★ Save this view, or ↻ Save again once it has a saved copy.
    function paintSaveItem() {
      const item = $('menu-save'); if (!item) return;
      const first = root(), vid = first && savedOn() ? activeViewId() : null, had = !!vid && saved.has(savedKey(vid));
      item.hidden = !savedOn() || !first;
      if ($('menu-save-icon')) $('menu-save-icon').textContent = had ? '↻' : '★';
      if ($('menu-save-label')) $('menu-save-label').textContent = had ? 'Save again' : 'Save this view';
      if ($('menu-save-note')) $('menu-save-note').textContent = had ? 'its saved copy, with this root and your note' : 'this root and your note, in Recent roots → ★ Saved';
    }

    // ---- what the cards say
    // live: the root on screen, perhaps still looking itself up; a card in Recent roots says only what it knows.
    function rootText(entry, live = true) {
      const description = middle(entry.description || '', DESC_MAX);
      if (entry.selection) return {title: middle(entry.name || entry.selection.name || entry.label?.replace(/^(Dock|Slice group|Group|Estate|Parcel) · /, '') || parcelName(entry.selection.value)),
        sub: description, source: middle('picked in View · ' + (PICK[entry.pick] || 'Spec') + ' · ' + (entry.label || '') + ' · ' + parcelName(entry.selection.value), 1024)};
      const h = shortHandle(entry.handle), pos = entry.position;
      let source = [HOW[entry.how] || 'Node', h, whereText(entry)].filter(Boolean).join(' · '), fallback = h;
      if (entry.turn) source = turnText(entry.turn) + ' · ' + source;
      if (pos?.kind === 'program') {
        const p = pos.program || pos.cards[0]?.program || {};
        fallback = p.title || h;
        source += ' · Program · ' + [p.title, (p.conductors || pos.total) + ' Conductor' + ((p.conductors || pos.total) === 1 ? '' : 's')].filter(Boolean).join(' · ');
      } else if (pos) {
        const card = pos.cards.find(c => c.active) || pos.cards[0], leaf = card.chain.at(-1);
        fallback = leaf.name || card.program?.title || h;
        source += ' · ' + leaf.role + (pos.total > 1 ? ' · ' + pos.total + ' sessions' : '') + (leaf.name ? ' · ' + leaf.name : '');
      }
      if (!entry.name && live && pendingNames.has(entry.id)) source += ' · rendering…';
      return {title: middle(entry.name || fallback), sub: description, source: middle(source, 1024)};
    }
    function innerText(entry) { return {title: middle(entry.name || shortHandle(entry.handle)), sub: middle(entry.description || '', DESC_MAX), source: (HOW[entry.how] || 'Node') + ' · ' + shortHandle(entry.handle) + ' · opened in View'}; }
    function whereText(entry) {
      return {programs: 'tapped in ' + revealPlace, outside: 'tapped' + (entry.where ? ' in ' + entry.where : ''), pasted: 'pasted', position: 'opened from a position card', view: 'opened in View'}[entry.from] || 'opened';
    }
    // Where a root's digging stands: the entry it was left at, or (back at the root) the last one it reached.
    function digText(card) {
      const name = e => middle(e.name || shortHandle(e.handle));
      if (card.cursor > 0 && card.at) return '↳ at ' + (card.cursor + 1) + '/' + card.count + ' · ' + name(card.at);
      if (card.count > 1 && card.last) return '↳ at the root · it went on to ' + name(card.last);
      return '';
    }

    // ---- the header row, View's one row of controls: ‹ · what is on screen · › with 🕘 Recent roots, ★ Saved, ⋯ and maximize
    // at its right (glimpse.js wires those two). The name is the entry's own (a root's real name first, however it was
    // opened), with n/N (while there is more than one entry) and its description or source dimmer below; a tap opens the
    // inner-history sheet, whose root card opens the root's pop-up. Shown with a root; nothing shown yet, the empty View
    // (glimpse.js) offers Recent roots and Saved views instead.
    function paint() {
      const strip = $('hist'); if (!strip) return;
      const first = root();
      paintOuter();  // the row shown with a root; 🕘 and the empty View's Recent roots
      if (!first) { closeInner(); return; }
      const now = current(), t = state.cursor === 0 ? rootText(first) : innerText(now), n = state.entries.length;
      $('back').disabled = state.cursor === 0; $('fwd').disabled = state.cursor >= n - 1;
      const sub = [n > 1 ? (state.cursor + 1) + '/' + n : null, t.sub || t.source].filter(Boolean).join(' · ');
      $('now-title').textContent = t.title; $('now-sub').textContent = sub;
      $('now').dataset.kind = state.cursor === 0 ? first.kind : 'entry';
      $('now').title = [(state.cursor + 1) + '/' + n + ' · ' + t.title, t.sub, t.source, 'Tap: this root\'s whole inner history (its root card: where the root sits, and Show)'].filter(Boolean).join('\n');
      if (!$('hist-sheet').hidden) paintSheet();
      if (!$('pos').hidden) paintPosition();
    }
    // The header row shown with a root (from the start, before anything renders); 🕘 on it (where it has room) and the
    // empty View's Recent roots: how many roots the list holds; Saved doors follow the saved kind's availability, even
    // with no saved views yet. Each header door lights only for the panel's current mode, not just an open panel.
    function paintOuter(force = false) {
      const button = $('roots-open'); if (!button) return;
      const first = root(), key = first ? rootKey(first) : null;
      $('hist').hidden = $('hist-nav').hidden = !first;
      const count = outer.list.length + (key && !listedRoot() ? 1 : 0);
      const said = outer.status === 'missing' ? 'need the pane server restarted once' : outer.status === 'loading' ? '…' : outer.status === 'error' ? '⚠ unavailable' : String(count);
      button.hidden = outer.status === 'off'; button.dataset.status = outer.status;
      $('roots-count').textContent = outer.status === 'missing' || outer.status === 'error' ? '⚠' : said;
      const empty = $('empty-roots');
      if (empty) { empty.hidden = outer.status === 'off' || (outer.status === 'ready' && !count); $('empty-roots-count').textContent = '· ' + said; }
      const open = !$('roots-panel').hidden, only = savedMode();
      const list = $('roots-list'), tags = list?._viewTagBar;
      if (tags && (!open || !only)) { tags.dispose(); tags.node.remove(); list._viewTagBar = null; }
      button.setAttribute('aria-expanded', String(open && !only));
      for (const id of ['saved-open', 'menu-saved', 'empty-saved']) { const door = $(id); if (door) door.hidden = !savedOn(); }
      $('saved-open')?.setAttribute('aria-expanded', String(open && only));
      button.title = outer.status === 'missing' ? 'Recent roots need the pane server restarted once (bash transcription-pane/start.sh restart); the inner history works as before.' :
        'Recent roots · ' + said + ' (the outer history): the roots you opened lately on the phone and the desktop, each with its own inner history and your note. Tap one to go back to where its digging went.';
      button.setAttribute('aria-label', 'Recent roots · ' + said);
      if (open) paintPanel(force);
    }
    // ---- the sheet: every entry as a card; the one showing marked, the ones ahead of it dimmed
    function paintSheet() {
      const list = $('hist-list'); list.replaceChildren();
      $('hist-title').textContent = 'Inner history · ' + state.entries.length;
      state.entries.forEach((entry, index) => {
        const b = el('button', 'g-hcard' + (index === 0 ? ' g-hroot' : ''));
        b.type = 'button'; b.dataset.index = String(index);
        const tag = index === 0 ? '⌂ root' : String(index + 1);
        const state2 = index === state.cursor ? ' · showing' : index > state.cursor ? ' · ahead' : '';
        b.append(el('span', 'g-hcard-n', tag + state2));
        const t = index === 0 ? rootText(entry) : innerText(entry);
        b.append(el('span', 'g-hcard-title', t.title));
        if (t.sub) b.append(el('span', 'g-hcard-sub', t.sub));
        b.append(el('span', 'g-hcard-source', t.source));
        b.title = [t.title, t.sub, t.source].filter(Boolean).join('\n');
        if (index === state.cursor) b.setAttribute('aria-current', 'true');
        if (index > state.cursor) b.dataset.ahead = 'true';
        list.append(b);
      });
    }
    // ---- Recent roots, dropped down under the header row over the document: one card per root, the root's own words, a
    // badge for digging depth and Dan's note/editor. Source, digging and when/device share ONE truncated line beside
    // the action buttons; its complete text stays in the DOM and on hover, not several competing fine-print rows.
    function depthBadge(count) {
      const b = el('span', 'g-rdepth', String(count));
      b.dataset.depth = String(depthOf(count));
      b.title = count === 1 ? 'Just the root: no handle opened from it yet' : count + ' entries in its inner history: the root and ' + (count - 1) + ' handle' + (count === 2 ? '' : 's') + ' opened from it';
      b.setAttribute('aria-label', b.title);
      return b;
    }
    function noteEditor() {
      const box = el('div', 'g-rnote'), area = el('textarea', 'g-rnote-text'), row = el('div', 'g-rnote-row');
      area.rows = 3; area.maxLength = noteLimit(); area.value = outer.editing.text;
      area.setAttribute('aria-label', outer.editing.saved ? 'Your note on this saved view' : 'Your note on this root');
      area.placeholder = 'Why this root matters (the grouped screenshots, the bake-off, …)';
      area.addEventListener('input', () => { if (outer.editing) { outer.editing.text = area.value; paintPanel(); } });
      const save = el('button', 'g-go', 'Save note'), cancel = el('button', null, 'Cancel');
      save.type = cancel.type = 'button'; save.dataset.act = 'save'; cancel.dataset.act = 'cancel';
      const versions = el('button', 'opc-note-versions-btn', 'versions');
      versions.type = 'button'; versions.dataset.act = 'versions-inline';
      versions.title = 'Exact kept versions of this note. Looking at them does not change the note.';
      const list = el('div', 'opc-note-versions-list'); list.hidden = true;
      versions.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); void toggleInlineVersions(list); });
      row.append(save, cancel); box.append(area, versions, list, row);
      return box;
    }
    // Dan's note on a root, drawn the way every other note is (item-stars.js renderNote's rule): Markdown through the
    // shared message renderer with its line breaks kept, sanitized, links in a new tab, the opc-note-md styles of
    // note-editor.css; without the renderer, the exact text (pre-wrap). Display only: the store keeps the source. Its
    // handles are live inside the panel's data-opc-no-handles (data-opc-handles): a tap opens View, never the card.
    function noteBody(text) {
      const body = el('div', 'g-rcard-note-text opc-note-md'), md = globalThis.opcMessageMarkdown;
      body.setAttribute('data-opc-handles', '');
      if (md?.render) md.render(body, text, true, {breaks: true}); else { body.textContent = text; body.dataset.rendering = 'text'; }
      return body;
    }
    // The cards whose long note is open (foldNotes), by kind and key: this page only, until it reloads.
    const unfolded = new Set();
    let foldWatch = null, foldWidth = 0;
    // @beacon[
    //   id=opc-pane@viewRootNoteFold,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Folds each long card note (★ Saved and Recent roots, phone and desktop) to about three lines with a soft fade, with its own ▸ more / ▾ less button under it that opens and closes the whole note in place; a note within about three lines shows whole with no button. Display only: measured once the cards are in the list (one read pass, then one write pass) and again when the list's width changes; the open cards are kept by key in memory across repaints, never stored. The button's click stops there: it never picks the card or starts a note edit.,
    // ]
    function foldNotes(list) {
      if (!list) return;
      if (!foldWatch && typeof globalThis.ResizeObserver === 'function') {
        // A list painted while hidden measures nothing (its notes stay whole); a new width (shown, rotated, the pane
        // dragged) measures again. Height changes are ignored, so a fold never re-triggers itself.
        foldWidth = Math.round(list.clientWidth);
        foldWatch = new globalThis.ResizeObserver(entries => {
          const width = Math.round(entries[0]?.contentRect?.width || 0);
          if (width && width !== foldWidth) { foldWidth = width; foldNotes(list); }
        });
        foldWatch.observe(list);
      }
      const notes = [...list.querySelectorAll('.g-rcard > .g-rcard-note')];
      for (const note of notes) { note.parentNode.querySelector(':scope > .g-rcard-more')?.remove(); note.dataset.fold = 'closed'; }
      // Read every height first (one layout), then write. Up to a fifth over three lines (a heading's or a block's
      // margins) still fits; a note not laid out (clientHeight 0) shows whole.
      const long = notes.map(note => {
        const text = note.querySelector('.g-rcard-note-text');
        return !!text && text.clientHeight > 0 && text.scrollHeight > text.clientHeight * 1.2 + 1;
      });
      notes.forEach((note, i) => {
        if (!long[i]) { delete note.dataset.fold; return; }
        const card = note.closest('[data-key]'), id = (card?.dataset.saved === 'true' ? 'saved:' : 'root:') + (card?.dataset.key || '');
        const more = el('button', 'g-rcard-more');
        more.type = 'button'; more.dataset.act = 'fold';
        const paint = () => {
          const open = unfolded.has(id);
          note.dataset.fold = open ? 'open' : 'closed';
          more.textContent = open ? '▾ less' : '▸ more';
          more.title = open ? 'Show only the first lines of this note' : 'Show the whole note';
          more.setAttribute('aria-expanded', String(open));
        };
        more.addEventListener('click', event => {
          event.preventDefault(); event.stopPropagation();
          if (unfolded.has(id)) unfolded.delete(id); else unfolded.add(id);
          paint();
          if (!unfolded.has(id)) more.scrollIntoView?.({block: 'nearest'});
        });
        paint(); note.after(more);
      });
    }
    // @beacon[
    //   id=opc-pane@viewRootCard,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One Recent-roots card, or (isSaved) one saved view's card: the root's name and depth badge, its one-line description, its note whole and rendered as Markdown (noteBody: the shared message renderer with breaks, opc-note-md; the exact text without it) or the note box while editing, then source/digging/when (a saved view: when it was saved) on one truncated line beside ★ (lit while a saved copy of that root exists: a join by the server's opaque view id; a tap saves or unstars), ↻ Save again (a saved view of the root on screen), 📝 Note and ✕ (never on a saved card). The whole card is the tap target (a link in the note opens in a new tab instead, a handle in it opens in View through handle-links.js, and selected note text holds the tap). A saved card whose note an RA&S is refining and saving in the background carries the Edit Note window's status (data-note-pending: outlined, then done briefly).,
    // ]
    function cardNode(card) {
      const t = rootText(card.root, false), box = el('div', 'g-hcard g-hroot g-rcard');
      box.dataset.key = card.key; box.dataset.kind = card.root.kind; box.setAttribute('role', 'button'); box.tabIndex = 0;
      if (card.isSaved) { box.dataset.saved = 'true'; const pending = noteStatus(savedKey(card.key)); if (pending) box.dataset.notePending = pending; }
      if (card.here) box.setAttribute('aria-current', 'true');
      if (outer.opening === card.key) box.dataset.busy = 'true';
      const head = el('div', 'g-rcard-head');
      head.append(el('span', 'g-hcard-title', t.title), depthBadge(card.count));
      box.append(head);
      if (t.sub) box.append(el('span', 'g-hcard-sub', t.sub));
      const editing = outer.editing?.key === card.key;
      if (editing) box.append(noteEditor());
      else if (card.note) { const note = el('div', 'g-rcard-note'); note.append(noteBody(card.note)); box.append(note); }
      const versionKey = card.isSaved ? savedKey(card.key) : 'recent-root:' + card.key;
      const versionText = noteApi()?.versionLabel?.(noteApi()?.versionState?.(versionKey));
      if (!editing && versionText) {
        const versions = el('button', 'opc-note-versions-btn', versionText); versions.type = 'button'; versions.dataset.act = 'versions';
        versions.title = 'Exact kept versions of this note'; box.append(versions);
      }
      const foot = el('div', 'g-rcard-foot');
      const meta = (card.isSaved ? [t.source, digText(card), card.here ? 'root showing now' : null, card.saved ? 'saved ' + whenText(card.saved) : null, DEVICE[card.device] || null]
        : [t.source, digText(card), card.here ? 'showing now' : outer.opening === card.key ? 'opening…' : null, DEVICE[card.device] || null,
          card.here ? null : whenText(Math.max(card.visited || 0, card.saved || 0))]).filter(Boolean).join(' · ');
      const source = el('span', 'g-hcard-source', meta); source.title = meta; foot.append(source);
      if (!editing) {
        if (savedOn()) {
          const vkey = cardSavedKey(card), on = !!card.isSaved || (!!vkey && saved.has(vkey)), star = el('button', 'g-rcard-act g-rcard-star', on ? '★' : '☆');
          star.type = 'button'; star.dataset.act = 'star'; star.setAttribute('aria-pressed', String(on)); star.disabled = views.busy.has(card.key);
          star.title = on ? 'Saved view: tap to unstar it (Undo for a few seconds)' : 'Save this view: a frozen copy of its inner history and where it stands, kept in ★ Saved until you unstar it';
          star.setAttribute('aria-label', on ? 'Unstar this saved view' : 'Save this view'); foot.append(star);
        }
        if (card.isSaved && card.here) {
          const again = el('button', 'g-rcard-act', '↻ Save again'); again.type = 'button'; again.dataset.act = 'again';
          again.title = 'Replace this saved copy with where you are now in this root'; foot.append(again);
        }
        const edit = el('button', 'g-rcard-act', card.note ? '📝 Edit note' : '📝 Note'); edit.type = 'button'; edit.dataset.act = 'note';
        edit.title = card.isSaved ? 'This saved view\'s own note (the Recent-roots note of its root is separate)' : 'A note on why this root matters; a root with a note stays in the list'; foot.append(edit);
        if (!card.here && !card.isSaved) {
          const x = el('button', 'g-rcard-act g-rcard-x', '✕'); x.type = 'button'; x.dataset.act = 'remove';
          x.title = 'Remove from Recent roots (the node itself is untouched)'; x.setAttribute('aria-label', x.title); foot.append(x);
        }
      }
      box.append(foot);
      return box;
    }
    const cardWords = c => { const t = rootText(c.root, false); return [c.root.name, c.root.description, t.title, t.sub, t.source, digText(c), c.note].join('\n').toLowerCase(); };
    // force: rebuild the cards on an unchanged Save settling, Cancel or an explicit list change; otherwise a note in
    // progress keeps its box/focus/caret. Input and ACKs update status against the stored note, not the unsaved buffer.
    // @beacon[
    //   id=opc-pane@viewHistory.paintPanel,
    //   slice_labels=opc-pane,opc-marks,
    //   kind=ast,
    //   comment=Paints the existing Recent-roots or saved-view catalogue with its original card and note owners. Saved mode mounts the shared tags bar with opaque view:<view_id> keys and device-local filters; the tags module decorates those same cards. An unchanged saved-card projection including note status and versions keeps its DOM; assignment-only updates patch matching chips. No note rerender or open from tagging. Recent roots note editing and every saved open path remain unchanged, and a typed descriptor with no server trail paints like any other card.,
    // ]
    function paintPanel(force = false) {
      const list = $('roots-list'); if (!list) return;
      const only = savedMode(), all = only ? savedCards() : cards(), q = outer.filter.trim().toLowerCase(), pool = q ? all.filter(c => cardWords(c).includes(q)) : all;
      const tags = globalThis.opcItemTags;
      if (only && tags && !list._viewTagBar) {
        const decorate = node => tags.decorate(savedKey(node.dataset.key), node, {
          actions: node.querySelector('.g-rcard-foot'), before: node.querySelector('.g-rcard-note,.g-rcard-foot'),
        });
        list._viewTagBar = tags.bar(doc, {
          items: list, rowSelector: '.g-rcard[data-saved="true"]', key: node => savedKey(node.dataset.key),
          title: node => node.querySelector('.g-hcard-title')?.textContent || 'this saved view',
          label: key => rootText(savedCard(key.slice(5), saved.get(key))?.root || {handle: key}, false).title,
          phone: device === 'phone', preferenceKey: 'pane_view_tags_v1:' + (device || 'page'), emptyChips: true,
          shown: () => [...list.children].filter(node => node.dataset.saved === 'true').map(node => savedKey(node.dataset.key)),
          refilter: () => paintPanel(true),
          repaint(keys, filtering) {
            if ($('roots-panel').hidden || !savedMode()) return;
            if (filtering) paintPanel();
            const changed = new Set(keys);
            for (const node of list.children) if (node.dataset.saved === 'true' && changed.has(savedKey(node.dataset.key))) decorate(node);
          },
        });
        list._viewTagBar.decorate = decorate;
        list.before(list._viewTagBar.node);
      }
      const tagBar = only ? list._viewTagBar : null, shown = tagBar ? pool.filter(card => tags.admits(savedKey(card.key))) : pool;
      $('roots-title').textContent = (only ? '★ Saved views · ' : 'Recent roots · ') + all.length;
      const show = $('roots-show');
      if (show) {
        show.hidden = !savedOn();
        for (const b of show.querySelectorAll?.('[data-show]') || []) b.setAttribute('aria-pressed', String((b.dataset.show === 'saved') === only));
      }
      if ($('roots-foot')) $('roots-foot').hidden = only;
      paintUndo();
      const typing = outer.editing && list.querySelector?.('textarea') && !force;
      const stamp = tagBar && JSON.stringify(shown.map(card => [card, views.busy.has(card.key), noteStatus(savedKey(card.key)),
        noteApi()?.versionLabel?.(noteApi()?.versionState?.(savedKey(card.key)))]));
      const rebuild = !tagBar || force || tagBar.stamp !== stamp;
      if (!typing && rebuild) { list.replaceChildren(...shown.map(cardNode)); foldNotes(list); if (tagBar) tagBar.stamp = stamp; }
      if (tagBar) { if (!typing && rebuild) for (const node of list.children) tagBar.decorate(node); tagBar.counted(pool.map(card => savedKey(card.key))); }
      if (only) {
        const unknown = !!(saved && !saved.available && (saved.status?.() === 'error' || saved.status?.() === 'unavailable'));
        $('roots-status').textContent = outer.note ? outer.note : unknown ? '⚠ unavailable'
          : q && !shown.length ? 'Nothing matches “' + outer.filter.trim() + '”.'
          : !all.length ? 'No saved views yet: ★ a card under All, or ⋯ → ★ Save this view. A saved view keeps its whole inner history until you unstar it.'
          : tagBar && tags.signature() ? shown.length + ' shown · the tag chips filter this saved list only.' : '';
        return;
      }
      const unsaved = outer.editing && !outer.editing.saved && outer.editing.text !== (outer.list.find(c => c.key === outer.editing.key)?.note || '');
      $('roots-status').textContent = outer.status === 'missing' ? 'Recent roots need the pane server restarted once (bash transcription-pane/start.sh restart). Until then View keeps only the inner history, as before.'
        : outer.status === 'loading' && !all.length ? 'Reading Recent roots…' : outer.error ? '⚠ ' + outer.error
        : outer.note ? outer.note : unsaved ? 'Unsaved note edits.' : q && !shown.length ? 'Nothing matches “' + outer.filter.trim() + '”.' : !all.length ? 'No roots yet: whatever you open in View lands here.' : '';
      const select = $('roots-limit');
      if (select && select.dataset.limits !== outer.limits.join()) {
        select.replaceChildren(...outer.limits.map(n => { const o = el('option', null, String(n)); o.value = String(n); return o; }));
        select.dataset.limits = outer.limits.join();
      }
      if (select) select.value = String(outer.limit);
      $('roots-keep').textContent = 'roots · every root with a note stays';
    }
    function openRoots(show = null) {
      if (show === 'saved' ? !savedOn() : outer.status === 'off') return;
      closeInner();
      views.openingShow = show === 'saved' ? 'saved' : null;
      // Dropped under the header row (🕘 or ⋯ on it); from the empty View, with no header row, from the top.
      const panel = $('roots-panel'), row = $('hist-nav').getBoundingClientRect?.();
      panel.style?.setProperty?.('--g-drop-top', Math.round((row?.height ? row.bottom : 4) + 4) + 'px');
      outer.filter = ''; outer.editing = null; outer.note = ''; $('roots-filter').value = '';
      panel.hidden = false; paintOuter();
      void readOuter();  // the list again: the other device may have added to it
    }
    function closeRoots() { const panel = $('roots-panel'); if (panel) panel.hidden = true; views.openingShow = null; outer.editing = null; paintOuter(); }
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
      closeRoots();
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
    function openSheet() { closeRoots(); $('hist-sheet').hidden = false; paintSheet(); }
    function closeInner() { const s = $('hist-sheet'), p = $('pos'); if (s) s.hidden = true; if (p) p.hidden = true; }
    function closeAll() { closeInner(); closeRoots(); }
    function revealLine(node) {
      const key = node?.closest?.('[data-reveal]')?.dataset.reveal;
      if (!key || typeof reveal !== 'function') return false;
      closeAll(); void reveal(key); return true;
    }
    // Show in conversation: the page around shows the turn; a turn it cannot show here (tapped on the other device, or
    // its conversation no longer listed) says so instead of doing nothing.
    function showRootTurn() {
      const pressedAt = Date.now();
      const t = root()?.turn; if (!t || typeof showTurn !== 'function') return;
      closeAll();
      let shown;
      try { shown = showTurn({...clone(t), pressedAt}); } catch (e) { shown = Promise.reject(e); }
      Promise.resolve(shown).then(ok => {
        if (ok === false) note?.('That conversation turn cannot be shown here (it may have been tapped on the other device, or its conversation is no longer listed).', true);
      }, () => note?.('That conversation turn could not be shown.', true));
    }
    function wire2() {
      $('now').addEventListener('click', openSheet);
      $('back').addEventListener('click', () => void go(state.cursor - 1));
      $('fwd').addEventListener('click', () => void go(state.cursor + 1));
      $('hist-close').addEventListener('click', closeInner);
      $('pos-close').addEventListener('click', () => { $('pos').hidden = true; });
      $('pos-show').addEventListener('click', () => void go(0));
      $('pos-turn').addEventListener('click', showRootTurn);
      $('hist-list').addEventListener('click', event => {
        const card = event.target.closest?.('[data-index]'); if (!card) return;
        const index = Number(card.dataset.index);
        if (index === 0) openRoot(); else void go(index);
      });
      $('pos-body').addEventListener('click', event => revealLine(event.target));
      $('pos-body').addEventListener('keydown', event => { if ((event.key === 'Enter' || event.key === ' ') && revealLine(event.target)) event.preventDefault(); });
      for (const id of ['hist-sheet', 'pos']) $(id).addEventListener('click', event => { if (event.target === $(id)) $(id).hidden = true; });
      // Recent roots: 🕘 drops the list down (the backdrop, Close or Escape fold it); a card goes back to that root, its
      // buttons note or remove it
      $('roots-panel').addEventListener('click', event => { if (event.target === $('roots-panel')) closeRoots(); });
      $('roots-open').addEventListener('click', () => { if ($('roots-panel').hidden) openRoots(); else closeRoots(); });
      $('saved-open')?.addEventListener('click', () => { if (!$('roots-panel').hidden && savedMode()) closeRoots(); else openRoots('saved'); });
      $('roots-close').addEventListener('click', closeRoots);
      $('roots-filter').addEventListener('input', () => { outer.filter = $('roots-filter').value; paintPanel(true); });
      $('roots-show')?.addEventListener('click', event => { const b = event.target.closest?.('[data-show]'); if (b) setShow(b.dataset.show); });
      // ⋯ → ★ Save this view / ↻ Save again (glimpse.js's menu closes; the item is this module's)
      $('menu-open')?.addEventListener('click', paintSaveItem);
      $('menu-save')?.addEventListener('click', () => { closeMenu?.(); void saveView(); });
      $('roots-limit').addEventListener('change', () => void setLimit($('roots-limit').value));
      const hit = event => {
        const card = event.target.closest?.('[data-key]'); if (!card) return null;
        const button = event.target.closest?.('[data-act]'), what = button && card.contains(button) ? button.dataset.act : null;
        if (!what && event.target.closest?.('.g-rnote')) return {card, what: 'typing'};
        return {card, what};
      };
      // A link in a card's note opens in its new tab (the renderer marks it so) and never picks the card; neither does a
      // tap that ends a selection in the note, so its text can be selected and copied.
      const inNote = event => {
        const note = event.target.closest?.('.g-rcard-note');
        if (!note) return false;
        if (event.target.closest('a[href]')) return true;
        const selection = doc.getSelection?.();
        return !!selection && !selection.isCollapsed && (note.contains(selection.anchorNode) || note.contains(selection.focusNode));
      };
      $('roots-list').addEventListener('click', event => {
        if (inNote(event)) return;
        const h = hit(event); if (!h || h.what === 'typing') return;
        const key = h.card.dataset.key, isSaved = h.card.dataset.saved === 'true';
        if (h.what === 'versions-inline' || h.what === 'use-version' || h.what === 'join-versions') return;
        if (h.what === 'note' || h.what === 'versions') {
          if (isSaved) noteSaved(key); else startNote(key);
          if (h.what === 'versions' && outer.editing?.key === key) $('roots-list')?.querySelector?.('.opc-note-versions-btn')?.click();
        }
        else if (h.what === 'save') void saveNote();
        else if (h.what === 'cancel') cancelNote();
        else if (h.what === 'remove') void removeRoot(key);
        else if (h.what === 'star') void (isSaved ? unstarSaved(key) : starRoot(key));
        else if (h.what === 'again') void saveView();
        else void (isSaved ? openSaved(key) : select(key));
      });
      $('roots-list').addEventListener('keydown', event => {
        const h = hit(event); if (!h) return;
        if (h.what === 'typing') {
          if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); void saveNote(); }
          else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation?.(); cancelNote(); }
          return;
        }
        if (!h.what && (event.key === 'Enter' || event.key === ' ') && event.target === h.card) {
          event.preventDefault(); void (h.card.dataset.saved === 'true' ? openSaved(h.card.dataset.key) : select(h.card.dataset.key));
        }
      });
      doc.addEventListener?.('keydown', event => {
        if (event.key !== 'Escape') return;
        if (!$('pos').hidden) $('pos').hidden = true; else if (!$('hist-sheet').hidden) $('hist-sheet').hidden = true;
        else if (!$('roots-panel').hidden) { if (outer.editing) cancelNote(); else closeRoots(); }
      });
    }
    wire2();
    // Saved views change here or on the other device (marks.js's cadence): the open list, the cards' ★ and ⋯'s item follow.
    saved?.subscribe?.(() => { paintSaveItem(); paintOuter(); });
    noteApi()?.subscribeVersions?.(() => paintOuter());
    // Recent roots change on the other device too: a store on the marks layer (view-roots, marks.js's cadence) hands every
    // newer list here, as a read's answer would be.
    roots?.subscribe?.(reply => accept(reply));
    // The list once at the start (a cold start can go straight back to a recent root); the root on screen, restored from
    // this page's own store and not listed yet (the list is new, or it fell off on another device), is listed again.
    async function startOuter() {
      if (!roots) return;
      paintOuter();
      await readOuter();
      const first = root(), key = first ? rootKey(first) : null;
      if (key && outer.status === 'ready' && !outer.visiting && !listedRoot()) void visit(first);
    }
    return {state, outer, reroot, push, go, back: () => go(state.cursor - 1), forward: () => go(state.cursor + 1), rendered, snapshot, restore, sync, current, root, openRoot, openSheet, closeAll,
      inPosition: node => !!node?.closest?.('#g-pos'), positionSession: node => node?.closest?.('[data-pos-id]')?.dataset.posId || null, paint,
      startOuter, readOuter, flushOuter: keepalive => flushSave(keepalive), openRoots, closeRoots, selectRoot: select, saveNote, startNote, cards, settled: () => outer.chain,
      saved: {star: starRoot, save: saveView, unstar: unstarSaved, undo: undoUnstar, open: openSaved, note: noteSaved, cards: savedCards, show: setShow, views},
      metadataSettled: () => outer.describing || Promise.resolve()};
  }
  return Object.freeze({create, handleKey, shortHandle, rootKey, nameFrom, descriptionFrom, descriptionLine, middle, parcelName, entryFromDescriptor, cleanPosition, whenText, depthOf, MAX_ENTRIES, NAME_MAX, TITLE_MAX, DESC_MAX, STORE_MAX});
})();
globalThis.opcViewHistory = opcViewHistory;
