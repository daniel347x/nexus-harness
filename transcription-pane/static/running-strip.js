/* The Running strip: a small section at the very top of the desktop dictation pane (Claude mode), one small entry per running
   full program, quick program, quick worker, fork worker and forklift (a fork that launched); Managers are never listed. Its data is the Programs
   pane's own: the sessions frame's opcSidebar.running, the same rows, reads and activity map that fill Running now. This
   module reads nothing from the server and keeps no store; only its own fold (▸/▾) is remembered in this browser. Once live,
   it holds the displayed rows through missing reads; additions append at once, removals wait for 30 seconds of absence
   from live reads, and returning rows keep their place. It sits in
   a section of its own (index.html #running-pane, its height set by the bar under it), so emptying, refilling or hiding the
   strip never moves the dictation box below; running-strip.css says how. At the left of every entry sits its token gauge and
   over the list their key (running-gauges.js, which reads the usage ledger through POST /api/tokens; this module only gives
   it the rows and its tick). Between the gauge and the name, a small gray span gives first to latest activity, in two
   units at or above an hour (weeks/days, days/hours, hours/minutes), else whole minutes or <1m. Its fixed-width box
   right-aligns the text and stays when unknown; a shared gauge track keeps names aligned even without a gauge.
   On a second line under a program's name sit its 📇 Card's Conductor-written progress and its
   age; the hover carries the whole line. Under the running entries, past a dotted line, a folding Recently finished section
   (opcSidebar.recent: programs and freestanding workers not running now, newest last activity first; recentView picks the window, 1 h to 3 d,
   remembered) keeps what has just stopped, so an entry that drops off the list is still there to find. */
(() => {
  'use strict';
  const OPEN_KEY = 'pane_running_strip_open', TICK_MS = 1000, HOVER_MS = 120, NOTE_MS = 4000;
  const REMOVAL_HOLD_MS = 30_000;
  const HOLD_MS = 450, HOLD_SLOP = 10, SWALLOW_MS = 500; // handle-links.js's iOS hold timing and finger slop
  const RECENT_OPEN_KEY = 'pane_running_recent_open', RECENT_RANGE_KEY = 'pane_running_recent_range', RECENT_CAP = 100, RECENT_DEFAULT = '1d';
  const RECENT_RANGES = Object.freeze([['1h', 3600], ['3h', 10800], ['6h', 21600], ['1d', 86400], ['3d', 259200]]);
  const RECENT_COUNT_KEY = 'pane_running_recent_count', RECENT_COUNTS = Object.freeze([1, 3, 5, 10, 30, 50, 100]), RECENT_COUNT_DEFAULT = 5;
  const RECENT_HIDE_SEALED_KEY = 'pane_running_recent_hide_sealed';
  const RECENT_PROGRAMS_KEY = 'pane_running_recent_programs_only';
  const RECENT_FILTERS = Object.freeze([['programs', 'Programs'], ['pinned', 'Pinned'], ['favorites', 'Favorites'], ['all', 'All']]);
  const KIND = Object.freeze({full: 'full program', quick: 'quick program', 'quick-worker': 'quick worker', fork: 'fork worker', forklift: 'forklift'});
  const PLURAL = Object.freeze({full: 'full programs', quick: 'quick programs', 'quick-worker': 'quick workers', fork: 'fork workers', forklift: 'forklifts'});
  const SOURCE = Object.freeze({unavailable: 'Programs list not loaded', loading: 'reading the Programs list…', history: 'paused while Programs shows 📦 History', stale: 'stale'});
  // The one App metadata payload (app-metadata.js, GET /api/app/metadata): the Anchor Point grammar, read at call time;
  // this file keeps no copy of it.
  const meta = () => (typeof globalThis.opcAppMetadata?.get === 'function' ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata);
  // The server's own Anchor Point grammar (identities.anchor.pattern, else its ap_pattern), anchored to the whole handle as
  // the strip always matched it, compiled once per payload. A payload with no grammar cannot name a core: it fails loudly.
  let anchorCache = {source: null, regex: null};
  function anchorRegex() {
    const anchor = meta().identities?.anchor, pattern = anchor?.pattern || anchor?.ap_pattern;
    if (typeof pattern !== 'string' || !pattern) throw new Error('running-strip.js: app metadata identities.anchor carries no pattern');
    const source = '^(?:' + pattern + ')$';
    if (anchorCache.source !== source) anchorCache = {source, regex: new RegExp(source)};
    return anchorCache.regex;
  }
  function element(doc, tag, text, cls) { const node = doc.createElement(tag); if (text !== undefined) node.textContent = text; if (cls) node.className = cls; return node; }
  // "busy", "2 busy", "waiting", "1 busy · 1 waiting": what its Programs row's badges count.
  function stateText(item) {
    const busy = Number(item.busy) || 0, waiting = Number(item.waiting) || 0;
    if (!busy && !waiting) return 'active';
    return [busy ? (busy === 1 && !waiting ? 'busy' : busy + ' busy') : null, waiting ? (waiting === 1 && !busy ? 'waiting' : waiting + ' waiting') : null].filter(Boolean).join(' · ');
  }
  const PERCENT = /^(~?\s*(\d{1,3})\s*%)(?=$|[\s·:;,—–-])/u;
  // @beacon[
  //   id=opc-pane@progressParts,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one rule that tells a percentage from a sentence in a program's progress line: a gauge only when the line starts with an optional ~ and a whole number 0–100 followed by %; after one separator, the rest is the words; any other line is all words. Nothing is estimated and no number is taken from inside a sentence.,
  // ]
  function progressParts(text) {
    const all = String(text ?? '').replace(/\s+/g, ' ').trim(), m = PERCENT.exec(all), n = m ? Number(m[2]) : NaN;
    if (!m || n > 100) return {percent: null, label: null, words: all};
    return {percent: n, label: m[1].replace(/\s+/g, ''), words: all.slice(m[0].length).replace(/^\s*[·:;,—–-]?\s*/u, '')};
  }
  // How old a progress line is, in the strip's own words: now, 40m, 3h, 2d (floors).
  function ageText(at, now = Date.now()) {
    if (typeof at !== 'number' || !Number.isFinite(at)) return null;
    const seconds = now / 1000 - at;
    if (seconds < 60) return 'now';
    if (seconds < 3600) return Math.floor(seconds / 60) + 'm';
    if (seconds < 172800) return Math.floor(seconds / 3600) + 'h';
    return Math.floor(seconds / 86400) + 'd';
  }
  // How long ago a finished program was last active: just now, 12m ago, 3h ago, 2d ago.
  function agoText(at, now = Date.now()) { const age = ageText(at, now); return age === null ? 'unknown' : age === 'now' ? 'just now' : age + ' ago'; }
  // First to latest activity, in seconds: floor both units, keeping a zero second unit at or above an hour.
  function spanText(firstAt, lastAt) {
    if (typeof firstAt !== 'number' || typeof lastAt !== 'number' || !Number.isFinite(firstAt) || !Number.isFinite(lastAt)) return null;
    const seconds = lastAt - firstAt;
    if (!Number.isFinite(seconds) || seconds < 0) return null;
    const minutes = Math.floor(seconds / 60), hours = Math.floor(minutes / 60), days = Math.floor(hours / 24);
    if (days >= 7) return Math.floor(days / 7) + 'w ' + days % 7 + 'd';
    if (days >= 1) return days + 'd ' + hours % 24 + 'h';
    if (hours >= 1) return hours + 'h ' + minutes % 60 + 'm';
    return minutes ? minutes + 'm' : '<1m';
  }
  // Keep spanText's plain text and spacing exact; each number/unit pair gets its own theme-relative tone.
  function paintSpan(doc, cell, text) {
    cell.replaceChildren();
    for (const part of text === null ? [] : text.split(' ')) {
      if (cell.firstChild) cell.append(doc.createTextNode(' '));
      cell.append(element(doc, 'span', part, 'rs-u-' + part.slice(-1)));
    }
    cell.hidden = text === null;
    cell.title = text ? text + ' from first to latest activity' : '';
  }
  // @beacon[
  //   id=opc-pane@recentView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Which recently finished programs and freestanding workers the strip shows: those last active (endedAt, seconds) within the chosen window (1h, 3h, 6h, 1d, 3d; anything else is the 1d default), never one the running list holds right now, newest first, at most cap (1, 3, 5 default, 10, 30, 50 or 100). Optional admission filters already held seal facts before the count limit; total counts every admitted row in the window, without a preference by kind.,
  // ]
  function recentView(items, range, now = Date.now(), running = new Set(), cap = RECENT_CAP, admit = () => true) {
    const span = (RECENT_RANGES.find(([id]) => id === range) || RECENT_RANGES.find(([id]) => id === RECENT_DEFAULT))[1], from = now / 1000 - span;
    const within = (Array.isArray(items) ? items : []).filter(item => item && typeof item.endedAt === 'number' && item.endedAt >= from && !running.has(item.key) && admit(item))
      .sort((a, b) => b.endedAt - a.endedAt);
    return {items: within.slice(0, Math.max(1, Math.min(RECENT_CAP, Number(cap) || RECENT_CAP))), total: within.length};
  }
  function counted(items) {
    const n = new Map(); for (const item of items) n.set(item.kind, (n.get(item.kind) || 0) + 1);
    return [...n].map(([kind, count]) => count + ' ' + (count === 1 ? KIND[kind] || kind : PLURAL[kind] || kind)).join(', ');
  }
  // @beacon[
  //   id=opc-pane@mountRunningStrip,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=One desktop and phone Running and Recently finished component with keyed rows filters gauges and shared Programs actions and selection. Desktop Programs rollover is attached only to the time widget, not the row body; spark gauges and keyboard focus keep their existing handlers. Reports keep their sibling button and owner. A pinned program card carries its shape through opcSidebar.programShape, read on pin and refreshed only when that item's list facts change, never on a tick or hover. Recently finished keeps its existing filters windows and counts, and shared seal markers admit before counting. No new server read store or poll here. A held list is never relabelled live: a degraded read marks the strip stale with its count and reason, a first hard failure shows unavailable, and a throwing recent() reader is named in the finished header until a read answers.,
  // ]
  function mount(doc = document, {frame = () => doc.getElementById('claude-sessions-frame'), storage = globalThis.localStorage, timers = globalThis,
    revealPane = pane => globalThis.opcRevealPane?.(pane), gauges, clock = () => globalThis.performance.now(),
    rootId = 'running-strip', enabled = () => !!doc.body?.classList?.contains?.('claude-mode'), visible = () => true,
    openEntry = null, showEntry = null, entryAction = null, touch = false} = {}) {
    const box = doc.getElementById(rootId); if (!box) return null;
    const toggle = box.querySelector('.rs-toggle'), summary = box.querySelector('.rs-summary'), list = box.querySelector('.rs-list'), card = box.querySelector('.rs-card');
    const selectionHost = element(doc, 'div', undefined, 'rs-selection');
    selectionHost.dataset.sealVia = touch ? 'app:phone' : 'app:desktop'; list.before?.(selectionHost);
    let selecting = false, selectionApi = null;
    // The token gauges (running-gauges.js): absent, the strip is exactly as it was without them.
    if (gauges === undefined) { try { gauges = globalThis.opcRunningGauges?.mount?.(box, {list, storage}) || null; } catch (_) { gauges = null; } }
    let open = true; try { open = storage?.getItem(OPEN_KEY) !== 'false'; } catch (_) { /* display preference only */ }
    // The Recently finished section, built here (index.html carries none): its fold and its window are remembered.
    let recentOpen = true, recentRange = RECENT_DEFAULT, recentCount = RECENT_COUNT_DEFAULT, recentFilter = 'all', recentHideSealed = false;
    try {
      const saved = storage?.getItem(RECENT_PROGRAMS_KEY);
      recentFilter = saved === 'true' ? 'programs' : RECENT_FILTERS.some(([id]) => id === saved) ? saved : 'all';
    } catch (_) { /* display preference only */ }
    try { const n = Number(storage?.getItem(RECENT_COUNT_KEY)); if (RECENT_COUNTS.includes(n)) recentCount = n; } catch (_) { /* display preference only */ }
    try { recentHideSealed = storage?.getItem(RECENT_HIDE_SEALED_KEY) === 'true'; } catch (_) { /* display preference only */ }
    try { recentOpen = storage?.getItem(RECENT_OPEN_KEY) !== 'false'; const saved = storage?.getItem(RECENT_RANGE_KEY); if (RECENT_RANGES.some(([id]) => id === saved)) recentRange = saved; } catch (_) { /* display preference only */ }
    const recentBox = element(doc, 'div', undefined, 'rs-recent'), recentHead = element(doc, 'div', undefined, 'rs-recent-head');
    const recentToggle = element(doc, 'button', '', 'rs-recent-toggle'), recentSummary = element(doc, 'span', '', 'rs-recent-summary');
    const recentSelect = element(doc, 'select', undefined, 'rs-recent-range'), recentList = element(doc, 'div', undefined, 'rs-recent-list');
    recentToggle.type = 'button'; recentSelect.title = 'How far back the finished entries go (remembered)'; recentSelect.setAttribute('aria-label', 'Recently finished: time window');
    for (const [id] of RECENT_RANGES) { const option = element(doc, 'option', id); option.value = id; recentSelect.append(option); }
    // Left of the window: how many to show, so a long finished list never drowns the running count.
    const recentCountSelect = element(doc, 'select', undefined, 'rs-recent-count'); recentCountSelect.title = 'How many finished entries to show (remembered)';
    const recentKinds = element(doc, 'button', '', 'rs-recent-kinds'); recentKinds.type = 'button';
    const recentSealed = element(doc, 'button', 'Hide sealed', 'rs-recent-hide-sealed'); recentSealed.type = 'button';
    recentSealed.title = 'Hide sealed programs in Recently finished (remembered on this device)';
    recentCountSelect.setAttribute('aria-label', 'Recently finished: how many to show');
    for (const n of RECENT_COUNTS) { const option = element(doc, 'option', 'show ' + n); option.value = String(n); recentCountSelect.append(option); }
    recentCountSelect.value = String(recentCount);
    recentSelect.value = recentRange; recentHead.append(recentToggle, recentSummary, recentKinds, recentSealed, recentCountSelect, recentSelect); recentBox.append(recentHead, recentList);
    let recentAll = [], recent = {items: [], total: 0}, recentAvail = 0, recentMap = new Map();
    let recentError = null;                       // the last readRecent() throw, shown in the section's title until a read answers
    const recentRows = new Map();
    // The fold is marked at once: the section's height follows the toggle (running-strip.css), even before the list answers.
    toggle.textContent = (open ? '▾' : '▸') + ' Running'; toggle.setAttribute('aria-expanded', String(open));
    let shown = null, items = new Map(), hover = null, hoverTimer = null, note = null, overGauge = false;
    let shapeFor = null;                          // the pinned program card's shape: {key, core, node, facts, asking, drawn} (loadShape)
    let liveItems = null;                         // insertion order is the displayed order, not a partially refilled read's order
    const absentSince = new Map();                // first live read missing a key; a return cancels it
    const KEY = Symbol('the gauges\' key');   // hover.key while the card shows the key's own words
    const rows = new Map(), parts = new Map();   // parts: a row's own name, state, progress and activity spans, and optional gauge
    let gaugeTrack = null, cancelPress = null, renderedMenuKey = null;
    if (touch) { card.setAttribute('role', 'dialog'); card.setAttribute('aria-label', 'Running entry details'); }
    const sidebar = () => { try { return frame()?.contentWindow?.opcSidebar || null; } catch (_) { return null; } };
    function read() {
      const api = sidebar();
      if (typeof api?.running !== 'function') return {source: 'unavailable', items: [], error: 'sidebar frame not ready', preMount: true};
      try {
        const snap = api.running();
        if (snap?.schemaVersion === 1 && Array.isArray(snap.items) && (snap.source === 'live' || Object.hasOwn(SOURCE, snap.source))) return snap;
        return {source: 'unavailable', items: [], error: 'invalid running snapshot schema', invalidShape: true};
      } catch (err) { return {source: 'unavailable', items: [], error: String(err?.message || err || 'running() threw')}; }
    }
    // The finished entries from the same frame; null when it has none to give (an older frame, loading, History).
    function readRecent() {
      const api = sidebar();
      if (typeof api?.recent !== 'function') { recentError = null; return null; }
      try {
        const snap = api.recent(); recentError = null;
        return snap?.schemaVersion === 1 && snap.source === 'live' && Array.isArray(snap.items) ? snap.items : null;
      } catch (err) { recentError = String(err?.message || err || 'recent() threw'); return null; }
    }
    function summaryText(snap) {
      if (note && Date.now() < note.until) return '· ' + note.text;
      if (snap.source === 'stale') return snap.items.length > 0 ? '· ' + (open ? String(snap.items.length) : counted(snap.items)) + ' · stale' : '· stale';
      if (snap.source !== 'live') return '· ' + (SOURCE[snap.source] || SOURCE.unavailable);
      if (!snap.items.length) return '· nothing running';
      return '· ' + (open ? String(snap.items.length) : counted(snap.items));
    }
    function fill(row, item) {
      const name = item.name || item.handle || '(no name recorded)', state = stateText(item);
      row.dataset.kind = item.kind;
      const own = parts.get(row); own.name.textContent = name; stateCell(own.state, item, state);
      own.reports.hidden = !item.reports?.length;
      const cell = progressCell(own.progress, item), span = spanText(item.firstAt, item.lastAt);
      noteCell(own.note, item);
      paintSpan(doc, own.span, span);
      row.setAttribute('aria-label', (KIND[item.kind] || item.kind) + ': ' + name + ', ' + state + (span ? ', ' + own.span.title : '') + (touch ? '. Tap for details' : '. Opens ' + (item.opens || 'it') + ' in the Conversation pane') +
        (cell.hidden ? '' : ', progress ' + item.progress.text) + entryLabel(item));
      own.main.setAttribute('aria-label', row.getAttribute('aria-label')); own.menu.setAttribute('aria-label', 'More actions for ' + name);
    }
    // Its progress, on the entry's second line: a bar and the number when the card's line starts with a percentage, else its words.
    function progressCell(cell, item) {
      const p = progressParts(item.progress?.text), age = ageText(item.progress?.at);
      cell.replaceChildren();
      if (p.percent === null && !p.words) { cell.hidden = true; }
      else {
        cell.hidden = false;
        if (p.percent !== null) {
          const bar = element(doc, 'span', undefined, 'rs-progress-bar'), barFill = element(doc, 'span', undefined, 'rs-progress-fill');
          barFill.style.width = p.percent + '%'; bar.append(barFill); cell.append(bar, element(doc, 'span', p.label, 'rs-progress-pct'));
        }
        if (p.words) cell.append(element(doc, 'span', p.words, 'rs-progress-text'));
        if (age) cell.append(element(doc, 'span', '· ' + age, 'rs-progress-age'));
      }
      return cell;
    }
    function noteCell(cell, item) {
      cell.textContent = String(item.entry?.note || '').replace(/\s+/g, ' ').trim();
      cell.hidden = !cell.textContent;
    }
    function entryLabel(item) {
      return (item.entry?.starred ? ', starred' : '') + (item.entry?.pinned ? ', pinned' : '') +
        (item.entry?.note ? ', note ' + item.entry.note.replace(/\s+/g, ' ').trim() : '');
    }
    function stateCell(cell, item, text) {
      cell.replaceChildren();
      const entry = item.entry, marks = [entry?.starred ? '★' : null, entry?.pinned ? '📌' : null].filter(Boolean);
      if (marks.length) {
        const mark = element(doc, 'span', marks.join(' '), 'rs-marks');
        mark.title = [entry.starred ? 'Starred' : null, entry.pinned ? 'Pinned' : null].filter(Boolean).join(' · ');
        mark.setAttribute('aria-label', mark.title); cell.append(mark);
      }
      cell.append(doc.createTextNode(text));
    }
    // A recently finished entry: its activity span, name, how long ago it was last active, and a program's progress under its name.
    function fillRecent(row, item) {
      const name = item.name || item.handle || '(no name recorded)', ago = agoText(item.endedAt), own = parts.get(row);
      row.dataset.kind = item.kind; own.name.textContent = name; stateCell(own.state, item, ago);
      own.reports.hidden = !item.reports?.length;
      const cell = progressCell(own.progress, item), span = spanText(item.firstAt, item.lastAt);
      noteCell(own.note, item);
      paintSpan(doc, own.span, span);
      row.setAttribute('aria-label', (KIND[item.kind] || item.kind) + ': ' + name + ', not running, last active ' + ago + (span ? ', ' + own.span.title : '') + (touch ? '. Tap for details' : '. Opens ' + (item.opens || 'it') + ' in the Conversation pane') +
        (cell.hidden ? '' : ', progress ' + item.progress.text) + entryLabel(item));
      own.main.setAttribute('aria-label', row.getAttribute('aria-label')); own.menu.setAttribute('aria-label', 'More actions for ' + name);
    }
    function line(item) {
      const row = element(doc, 'div', undefined, 'rs-line'); row.dataset.key = item.key; row.setAttribute('role', 'group');
      const own = {name: element(doc, 'span', '', 'rs-name'), state: element(doc, 'span', '', 'rs-state'), progress: element(doc, 'span', undefined, 'rs-progress'), note: element(doc, 'span', '', 'rs-note'), span: element(doc, 'span', '', 'rs-span'),
        main: element(doc, 'button', undefined, 'rs-entry'), menu: element(doc, 'button', '⋯', 'rs-menu'),
        marks: element(doc, 'span', undefined, 'rs-row-marks'), reports: element(doc, 'button', '📑', 'rs-reports'),
        select: element(doc, 'span', undefined, 'rs-select'), seal: element(doc, 'div', undefined, 'rs-seal')}; parts.set(row, own);
      own.main.type = own.menu.type = 'button'; own.select.hidden = own.seal.hidden = true;
      own.menu.setAttribute('aria-haspopup', 'menu'); own.menu.setAttribute('aria-expanded', 'false');
      own.menu.onclick = event => { event.stopPropagation(); showMenu(row); };
      own.menu.onkeydown = event => { if (event.key === 'ArrowDown') { event.preventDefault(); event.stopPropagation(); showMenu(row); card.querySelector('[role="menuitem"]')?.focus(); } };
      own.reports.type = 'button'; own.reports.hidden = !item.reports?.length; own.reports.title = 'HTML reports';
      own.reports.setAttribute('aria-label', 'HTML reports for ' + (item.name || item.handle));
      own.reports.setAttribute('aria-haspopup', 'dialog'); own.reports.setAttribute('aria-expanded', 'false');
      own.reports.onclick = event => { event.stopPropagation(); hideCard(); sidebar()?.openReports?.(item.key.slice(2), own.reports); };
      own.reports.onpointerdown = event => { event.stopPropagation(); timers.clearTimeout(hoverTimer); };
      own.reports.onpointerenter = event => {
        if (touch || event.pointerType !== 'mouse') return;
        hideCard(); hoverTimer = timers.setTimeout(() => sidebar()?.openReports?.(item.key.slice(2), own.reports), HOVER_MS);
      };
      own.reports.onpointerleave = () => timers.clearTimeout(hoverTimer);
      // Its token gauge, at the left. The pointer on it turns the row's hover card into the gauge's own numbers.
      appendGauge(row, item);
      own.main.append(own.name, own.progress, own.note, own.span);
      own.marks.append(own.state, own.reports);
      row.append(own.select, own.main, own.marks, own.menu, own.seal);
      return wire(row);
    }
    function appendGauge(row, item) {
      const gauge = gauges ? gauges.slot(item.key) : null;
      if (gauge) {
        parts.get(row).gauge = gauge;
        parts.get(row).main.append(gauge);
        gauge.onpointerenter = () => { if (!touch) { overGauge = true; showCard(row.dataset.key, row); } };
        gauge.onpointerleave = () => { if (touch) return; overGauge = false; if (hover?.key === row.dataset.key) { fillCard(items.get(hover.key) || recentMap.get(hover.key)); place(row); } };
        if (touch) {
          gauge.setAttribute('role', 'button'); gauge.setAttribute('tabindex', '0'); gauge.setAttribute('aria-haspopup', 'dialog');
          gauge.onclick = event => { event.stopPropagation(); pinCard(row.dataset.key, row, true); };
          gauge.onkeydown = event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); event.stopPropagation(); pinCard(row.dataset.key, row, true); } };
        }
      }
    }
    // Gauges can be absent or have different bucket counts. Reserve the widest current canvas on every row.
    function alignGauges() {
      let width = 0;
      for (const own of parts.values()) if (own.gauge) width = Math.max(width, (parseFloat(own.gauge.style?.width) || own.gauge.getBoundingClientRect().width) + 6);
      if (width !== gaugeTrack) { gaugeTrack = width; box.style.setProperty?.('--rs-gauge-track', width + 'px'); }
    }
    // The hover and the click every entry shares, running or recently finished.
    function wire(row) {
      const span = parts.get(row).span;
      span.onpointerenter = () => { if (!touch && !hover?.pinned) { timers.clearTimeout(hoverTimer); hoverTimer = timers.setTimeout(() => showCard(row.dataset.key, row), HOVER_MS); } };
      span.onpointerleave = () => { if (!touch && !hover?.pinned) hideCard(); };
      row.onpointerleave = () => { if (!hover?.pinned) { overGauge = false; hideCard(); } };
      row.onfocus = () => { if (!touch && !hover?.pinned) showCard(row.dataset.key, row); }; row.onblur = () => { if (!hover?.pinned) hideCard(); };
      parts.get(row).main.onfocus = row.onfocus; parts.get(row).main.onblur = row.onblur;
      let holdTimer = null, start = null, fired = false, swallowUntil = 0;
      const cancel = () => { timers.clearTimeout(holdTimer); holdTimer = null; start = null; };
      row.onclick = event => {
        if (touch && clock() < swallowUntil) { swallowUntil = 0; event?.preventDefault(); event?.stopPropagation(); return; }
        const item = items.get(row.dataset.key) || recentMap.get(row.dataset.key);
        if (selecting && item?.entry?.canSelect) return runAction(() => changeEntry(item.key, 'select'));
        return touch ? pinCard(row.dataset.key, row) : activate(row.dataset.key);
      };
      if (touch) {
        row.setAttribute('aria-haspopup', 'dialog'); row.setAttribute('data-opc-no-handles', '');
        // The existing Manager-chip/handle hold: keep native scrolling, cancel on slop or lift, and swallow its tap.
        row.addEventListener('pointerdown', event => {
          cancel(); fired = false;
          const own = parts.get(row);
          if (!event.isPrimary || event.button !== 0 || own.gauge?.contains(event.target) || own.menu.contains(event.target) || own.select.contains(event.target) || own.seal.contains(event.target)) return;
          cancelPress?.(); cancelPress = cancel;
          start = {id: event.pointerId, x: event.clientX, y: event.clientY};
          holdTimer = timers.setTimeout(() => { holdTimer = null; fired = true; swallowUntil = clock() + SWALLOW_MS; showMenu(row); }, HOLD_MS);
        });
        row.addEventListener('pointermove', event => {
          if (holdTimer && start?.id === event.pointerId && Math.hypot(event.clientX - start.x, event.clientY - start.y) > HOLD_SLOP) cancel();
        });
        for (const kind of ['pointerup', 'pointercancel', 'pointerleave']) row.addEventListener(kind, () => {
          if (fired) swallowUntil = clock() + SWALLOW_MS;
          cancel();
        });
        row.addEventListener('contextmenu', event => {
          if (parts.get(row)?.gauge?.contains(event.target)) return;
          event.preventDefault(); cancel();
          if (!fired) showMenu(row);
          fired = true; swallowUntil = clock() + SWALLOW_MS;
        });
      }
      return row;
    }
    function recentLine(item) {
      const row = line(item); row.className = 'rs-line rs-ended'; return row;
    }
    // The section's header (▾ Recently finished · N in 1d, the window at the right) and its entries, kept by key like the running ones.
    function paintRecent() {
      recentToggle.textContent = (recentOpen ? '▾' : '▸') + ' Recently finished'; recentToggle.setAttribute('aria-expanded', String(recentOpen));
      const filterAt = RECENT_FILTERS.findIndex(([id]) => id === recentFilter), label = RECENT_FILTERS[filterAt][1], nextLabel = RECENT_FILTERS[(filterAt + 1) % RECENT_FILTERS.length][1];
      recentKinds.textContent = label; recentKinds.dataset.filter = recentFilter;
      recentKinds.title = 'Recently finished: ' + label + '; ' + (touch ? 'tap' : 'click') + ' to show ' + nextLabel + ' (remembered on this device)';
      recentKinds.setAttribute('aria-label', recentKinds.title);
      recentSealed.setAttribute('aria-pressed', String(recentHideSealed));
      if (recentSelect.value !== recentRange) recentSelect.value = recentRange;
      if (recentCountSelect.value !== String(recentCount)) recentCountSelect.value = String(recentCount);
      const empty = {all: 'none', programs: 'no programs', pinned: 'none pinned', favorites: 'no favorites'}[recentFilter];
      recentSummary.textContent = '· ' + (!recent.total ? empty : recent.total > recent.items.length ? recent.items.length + ' of ' + recent.total : String(recent.total)) + ' in ' + recentRange;
      recentMap = new Map(recent.items.map(item => [item.key, item]));
      for (const [key, row] of recentRows) if (!recentMap.has(key)) { row.remove(); recentRows.delete(key); parts.delete(row); if (!items.has(key)) gauges?.drop(key); }
      const ordered = recent.items.map(item => { let row = recentRows.get(item.key); if (!row) { row = recentLine(item); recentRows.set(item.key, row); } fillRecent(row, item); return row; });
      if (ordered.some((row, i) => recentList.children[i] !== row) || recentList.children.length !== ordered.length) recentList.replaceChildren(...ordered);
      recentList.hidden = !recentOpen || !ordered.length;
    }
    function paint(snap, force = false) {
      const signature = JSON.stringify([open, selecting, snap, snap.source, snap.error || '', recentError || '', note && Date.now() < note.until ? note.text : null, Math.floor(Date.now() / 60000), recentOpen, recentRange, recentCount, recentFilter, recentHideSealed, recent, recentAvail]);
      if (!force && signature === shown) return; shown = signature;
      items = new Map(snap.items.map(item => [item.key, item]));
      toggle.textContent = (open ? '▾' : '▸') + ' Running';
      toggle.setAttribute('aria-expanded', String(open));
      summary.textContent = summaryText(snap);
      box.dataset.source = snap.source;
      summary.title = (snap.source === 'stale' || snap.source === 'unavailable') ? (snap.error || 'last observation stale; refreshing') : '';
      recentSummary.title = recentError || '';
      // Lines are kept by key and moved only when the order changes, so the one under the pointer keeps its hover.
      for (const [key, row] of rows) if (!items.has(key)) { row.remove(); rows.delete(key); parts.delete(row); gauges?.drop(key); }
      const ordered = snap.items.map(item => { let row = rows.get(item.key); if (!row) { row = line(item); rows.set(item.key, row); } fill(row, item); return row; });
      // Past a dotted line, the Recently finished section, whenever a program finished within its longest window.
      const showRecent = (snap.source === 'live' || snap.source === 'stale') && recentAvail > 0;
      if (showRecent) paintRecent(); else { for (const [key, row] of recentRows) { parts.delete(row); if (!items.has(key)) gauges?.drop(key); } recentRows.clear(); recentMap = new Map(); recentList.replaceChildren(); }
      const kids = showRecent ? [...ordered, recentBox] : ordered;
      if (kids.some((row, i) => list.children[i] !== row) || list.children.length !== kids.length) list.replaceChildren(...kids);
      list.hidden = !open || snap.source === 'history' || !kids.length;
      if (hover && hover.key !== KEY) {
        const row = rows.get(hover.key) || (recentList.hidden ? null : recentRows.get(hover.key));
        if (!row || list.hidden || !row.isConnected) hideCard();
        else { hover.anchor = row; const item = items.get(hover.key) || recentMap.get(hover.key); loadShape(item, true); fillCard(item); place(row); }
      }
    }
    // The snapshot the strip displays: while it holds rows, a live read is its own list under the 30-second hold, History stays
    // History, and every degraded read is shown as 'stale' over the rows it already holds, with its reason kept for the tooltip.
    function heldSnap(snap) {
      if (!liveItems) return snap;
      return {schemaVersion: 1, source: snap.source === 'live' ? 'live' : snap.source === 'history' ? 'history' : 'stale',
        items: [...liveItems.values()],
        ...(snap.source === 'live' || snap.source === 'history' ? {} : {error: snap.error || 'last observation stale; refreshing'})};
    }
    function tick(force = false) {
      const native = enabled();
      if (!native) { box.hidden = true; hideCard(); sidebar()?.runningSelection?.(selectionHost, [], false); gauges?.sync([], false); return; }
      if (!visible()) { hideCard(); sidebar()?.runningSelection?.(selectionHost, [], false); gauges?.sync([], false); return; }
      if (doc.hidden && !force) return;
      let snap = read();
      if (snap.source === 'live') {
        const at = clock(), incoming = new Map(snap.items.map(item => [item.key, item]));
        if (!liveItems) liveItems = new Map();
        for (const key of liveItems.keys()) {
          if (incoming.has(key)) absentSince.delete(key);
          else if (!absentSince.has(key)) absentSince.set(key, at);
          else if (at - absentSince.get(key) >= REMOVAL_HOLD_MS) { liveItems.delete(key); absentSince.delete(key); }
        }
        // Map.set updates without moving an existing key; genuinely new keys append in this read's order.
        for (const [key, item] of incoming) liveItems.set(key, item);
      } else if (snap.source === 'history') absentSince.clear(); // an intentional pause is not evidence of absence
      // The displayed rows: a held list survives every degraded read as 'stale'; only live reads can remove rows.
      snap = heldSnap(snap);
      // The finished entries, held through missing reads like the list; never one the list holds right now (its 30-second hold included).
      const recentRead = readRecent(); if (recentRead) recentAll = recentRead;
      const runningKeys = new Set(snap.items.map(item => item.key)), nowMs = Date.now();
      // Read the existing marks afresh on every tick, including candidates hidden by the filter or show count.
      const api = sidebar(), enrich = item => { const entry = api?.runningEntry?.(item.key); return entry ? {...item, entry} : item; };
      // The existing controls expose held seal facts without a read. Reuse each line for filtering and painting this tick.
      const sealLines = new Map(), sealFor = key => {
        if (!sealLines.has(key)) sealLines.set(key, api?.runningControls?.(key, 'line', selectionHost) || null);
        return sealLines.get(key);
      };
      const candidates = recentAll.map(enrich).filter(item => recentFilter === 'programs' ? item.kind === 'full' || item.kind === 'quick' :
        recentFilter === 'pinned' ? item.entry?.pinned : recentFilter === 'favorites' ? item.entry?.starred : true);
      recent = recentView(candidates, recentRange, nowMs, runningKeys, recentCount,
        item => !recentHideSealed || !sealFor(item.key)?.querySelector('.program-seal-marker'));
      recentAvail = recentView(recentAll, '3d', nowMs, runningKeys).total;
      box.hidden = !liveItems && (snap.source === 'loading' || !!snap.preMount || !!snap.invalidShape);
      if (box.hidden) { hideCard(); gauges?.sync([], false); return; }
      // Marks and notes are already loaded by Programs. Enrich held rows too, so a saved note follows immediately.
      if (api !== selectionApi) { selectionHost.replaceChildren(); selectionApi = api; }
      snap = {...snap, items: snap.items.map(enrich)};
      selecting = !!api?.runningSelection?.(selectionHost, open ? [...snap.items, ...(recentOpen ? recent.items : [])].map(item => item.key) : [])?.on;
      paint(snap, force);
      for (const [key, row] of [...rows, ...recentRows]) {
        const own = parts.get(row), item = items.get(key) || recentMap.get(key);
        const checked = selecting && item?.entry?.canSelect ? String(!!item.entry.selected) : null;
        if (own.checked !== checked) {
          own.checked = checked; const control = checked === null ? null : api?.runningControls?.(key, 'box', selectionHost);
          own.select.replaceChildren(...(control ? [control] : [])); own.select.hidden = !control;
          if (control) { const click = control.onclick; control.onclick = event => { click(event); tick(true); }; }
        }
        const status = sealFor(key), signature = status?.outerHTML || status?.textContent || '';
        if (own.sealSignature !== signature || own.sealApi !== api) {
          own.sealSignature = signature; own.sealApi = api; own.seal.replaceChildren(...(status ? [status] : [])); own.seal.hidden = !status;
        }
      }
      if (box.checkVisibility && !box.checkVisibility()) api?.runningSelection?.(selectionHost, [], false);
      if (hover?.menu) { fillMenu(items.get(hover.key) || recentMap.get(hover.key)); place(hover.anchor); }
      // Sync the displayed list, including held rows: their gauges and the shared scale must not vanish early either.
      if (gauges?.sync(snap.items, !list.hidden && !doc.hidden, recentList.hidden || !recentMap.size ? [] : recent.items) && hover) {
        if (hover.key === KEY) { renderCard(gauges.keyCard()); place(hover.anchor); }
        else if (overGauge) { fillCard(items.get(hover.key) || recentMap.get(hover.key)); place(hover.anchor); }
      } else if (hover?.key === KEY && gauges?.key.hidden) hideCard();
      alignGauges();
    }
    // The hover: the same facts its Programs entry shows (name, handle, kind, sessions, turn times), then each active session.
    function fillCard(item) {
      if (!item) return;
      if (hover?.menu) { fillMenu(item); return; }
      const numbers = overGauge && gauges ? gauges.card(item.key) : null;
      if (numbers) { renderCard([...numbers, element(doc, 'div', touch ? 'Tap the entry for its Programs details' : 'Click: open ' + (item.opens || 'it') + ' in the Conversation pane', 'rs-card-foot')]); return; }
      const parts = [element(doc, 'div', item.title || item.name, 'rs-card-title'), element(doc, 'div', (KIND[item.kind] || item.kind) + ' · ' + (typeof item.endedAt === 'number' ? 'not running · last active ' + agoText(item.endedAt) : stateText(item)), 'rs-card-kind')];
      // Its progress line whole, with its writer and its age ('now' reads just now), right after the kind line.
      const progress = progressParts(item.progress?.text);
      if (progress.percent !== null || progress.words) {
        const age = ageText(item.progress?.at), tail = [item.progress.by, age === 'now' ? 'just now' : age ? age + ' ago' : null].filter(Boolean).join(', ');
        parts.push(element(doc, 'div', 'Progress · ' + item.progress.text + (tail ? ' · ' + tail : ''), 'rs-card-progress'));
      }
      for (const text of item.lines || []) parts.push(element(doc, 'div', text, 'rs-card-line'));
      if (item.entry?.note) parts.push(element(doc, 'div', item.entry.note, 'rs-card-note'));
      if (item.sessions?.length) {
        parts.push(element(doc, 'div', 'Active now', 'rs-card-head'));
        for (const session of item.sessions) {
          parts.push(element(doc, 'div', session.text, 'rs-card-session'));
          for (const wait of session.waits || []) parts.push(element(doc, 'div', wait, 'rs-card-wait'));
        }
      }
      if (shapeFor && hover?.pinned && !hover.menu && shapeFor.key === item.key) parts.push(shapeFor.node);
      if (touch) {
        const view = element(doc, 'button', 'View session', 'rs-card-open'); view.type = 'button';
        view.onclick = () => activate(item.key); parts.push(view);
      } else parts.push(element(doc, 'div', 'Click: open ' + (item.opens || 'it') + ' in the Conversation pane', 'rs-card-foot'));
      renderCard(parts);
    }
    // A pinned program card's shape (spec VXED27 §25 MA) through the sidebar's opcSidebar.programShape (the strip itself
    // reads no server), drawn by program-shape.js with Meta's as-of time; a hover never reads it, and closing the card
    // forgets it, so the next tap reads it again. pinCard starts the section; while the card stays pinned, paint's repaint
    // of it asks again (again) only when that item's own facts (its list read's, never the strip's marks) changed since
    // the last ask: one ask in flight, its answer replacing the section's children in place; a failed re-read keeps the
    // last drawing, whose head line still names its time. → whether a read was started.
    function loadShape(item, again = false) {
      const read = sidebar()?.programShape;
      if (typeof read !== 'function' || !globalThis.opcProgramShape?.render) return false;   // an older frame: no section
      if (again && (!shapeFor || shapeFor.asking || shapeFor.key !== item?.key || !hover?.pinned || hover.menu)) return false;
      const facts = JSON.stringify({...item, entry: undefined});
      if (again && facts === shapeFor.facts) return false;
      if (!again) {
        const core = (item?.kind === 'full' || item?.kind === 'quick') ? anchorRegex().exec(item.handle || '')?.[1] : null;
        if (!core) return false;
        shapeFor = {key: item.key, core, node: element(doc, 'div', 'Shape · loading…', 'rs-card-shape'), drawn: false};
      }
      const own = shapeFor, shown = () => shapeFor === own;
      own.asking = true; own.facts = facts;
      let asked; try { asked = Promise.resolve(read(own.core)); } catch (error) { asked = Promise.reject(error); }
      asked.then(shape => {
        own.asking = false; if (!shown()) return;
        own.node.textContent = ''; own.node.replaceChildren(globalThis.opcProgramShape.render(doc, shape)); own.drawn = true;
        if (hover?.pinned && hover.key === own.key) place(hover.anchor);
      }, error => { own.asking = false; if (shown() && !own.drawn) own.node.textContent = 'Shape · ' + (error?.message || 'unavailable'); });
      return true;
    }
    function renderCard(nodes) {
      const menuKey = hover?.menu ? hover.key : null, sameMenu = menuKey && renderedMenuKey === menuKey;
      if (sameMenu) nodes = nodes.map(node => {
        const old = [...card.children].find(child => node.dataset.action ? child.dataset.action === node.dataset.action : child.className === node.className);
        if (!old) return node;
        if (old.textContent !== node.textContent) old.textContent = node.textContent;
        old.onclick = node.onclick; old.disabled = node.disabled; old.title = node.title; return old;
      });
      if (touch || hover?.menu) {
        const close = sameMenu ? card.querySelector('.rs-card-close') : element(doc, 'button', 'Close', 'rs-card-close');
        close.type = 'button'; close.onclick = hideCard; nodes.push(close);
      }
      if (nodes.length !== card.children.length || nodes.some((node, i) => card.children[i] !== node)) card.replaceChildren(...nodes);
      renderedMenuKey = menuKey;
      card.setAttribute('role', hover?.menu ? 'menu' : 'dialog'); card.setAttribute('aria-label', hover?.menu ? 'Running entry actions' : 'Running entry details');
    }
    function showMenu(row) {
      const item = items.get(row.dataset.key) || recentMap.get(row.dataset.key); if (!item || !row.isConnected) return;
      if (hover?.menu && hover.key === item.key) { hideCard(); return; }
      timers.clearTimeout(hoverTimer); overGauge = false;
      hover = {key: item.key, anchor: row, pinned: true, menu: true}; fillMenu(item); card.hidden = false; place(row);
      parts.get(row).menu.setAttribute('aria-expanded', 'true');
    }
    function changeEntry(key, name) { return entryAction ? entryAction(key, name, selectionHost) : sidebar()?.runningAction?.(key, name, null, selectionHost); }
    function runAction(run) {
      const failure = error => { note = {text: error?.message || 'The change was not saved', until: Date.now() + NOTE_MS}; tick(true); };
      try { return Promise.resolve(run()).then(() => tick(true), failure); } catch (error) { failure(error); }
    }
    function fillMenu(item) {
      if (!item) return;
      const nodes = [element(doc, 'div', item.name || item.title, 'rs-card-title')], entry = item.entry;
      const action = (label, name, run) => {
        const button = element(doc, 'button', label, 'rs-card-action'); button.type = 'button'; button.dataset.action = name; button.setAttribute('role', 'menuitem');
        button.onclick = () => {
          hideCard();
          return runAction(run);
        };
        nodes.push(button);
      };
      action('Details', 'details', () => pinCard(item.key, rows.get(item.key) || recentRows.get(item.key)));
      action('View session', 'session', () => activate(item.key));
      const change = name => changeEntry(item.key, name);
      if (entry?.canStar) action(entry.starred ? 'Unstar' : 'Star', 'star', () => change('star'));
      if (entry?.canPin) action(entry.pinned ? 'Unpin' : 'Pin', 'pin', () => change('pin'));
      for (const control of sidebar()?.runningControls?.(item.key, 'menu', selectionHost) || []) {
        const name = control.dataset.sealAction || 'select';
        action([control.textContent, control.dataset.menuLabel].filter(Boolean).join(' '), name, () => change(name));
        nodes.at(-1).disabled = control.disabled; nodes.at(-1).title = control.title;
      }
      if (entry?.revealKey) action('Show in Programs', 'programs', () => showEntry ? showEntry(entry.revealKey) : (revealPane('sidebar'), sidebar()?.reveal?.(entry.revealKey)));
      if (entry?.noteKey && entry.note) action('View note', 'note', () => change('note'));
      renderCard(nodes);
    }
    function place(anchor) {
      const view = doc.defaultView, menu = hover?.menu, at = (menu ? parts.get(anchor)?.menu || anchor : anchor).getBoundingClientRect();
      const room = view?.innerHeight || 800, screenWidth = touch ? doc.documentElement?.clientWidth || view?.innerWidth || 1200 : view?.innerWidth || 1200;
      const pane = menu ? box.getBoundingClientRect() : null, low = menu ? Math.max(4, pane.left + 4) : 4;
      const high = menu ? Math.min(screenWidth - 4, (pane.right ?? screenWidth) - 4) : screenWidth - 4;
      card.style.maxWidth = menu ? Math.max(0, Math.min(360, high - low)) + 'px' : '';
      const width = card.offsetWidth, height = card.offsetHeight;
      const left = Math.max(low, Math.min(menu ? (at.right ?? at.left) - width : at.left, high - width));
      card.style.left = left + 'px';
      card.style.top = (at.bottom + 2 + height > room ? Math.max(4, at.top - height - 2) : at.bottom + 2) + 'px';
    }
    function showCard(key, anchor) {
      timers.clearTimeout(hoverTimer);
      const item = items.get(key) || recentMap.get(key); if (!item || !anchor?.isConnected) return;
      hover = {key, anchor}; fillCard(item); card.hidden = false; place(anchor);
    }
    function hideCard() {
      timers.clearTimeout(hoverTimer);
      if (hover?.menu) parts.get(hover.anchor)?.menu.setAttribute('aria-expanded', 'false');
      hover = null; overGauge = false; card.hidden = true; shapeFor = null;
    }
    function pinCard(key, anchor, numbers = false) {
      if (hover?.pinned && !hover.menu && hover.key === key && overGauge === numbers) { hideCard(); return; }
      overGauge = numbers;
      if (key === KEY) { hover = {key, anchor}; renderCard(gauges.keyCard()); card.hidden = false; place(anchor); }
      else showCard(key, anchor);
      if (hover) hover.pinned = true;
      const item = hover && key !== KEY && !numbers ? items.get(key) || recentMap.get(key) : null;
      if (item && loadShape(item)) { fillCard(item); place(anchor); }
    }
    function activate(key) {
      hideCard();
      try { revealPane('conversation'); } catch (_) { /* the pane toggles are the editor's own; a missing one changes nothing */ }
      let opened = null; try { opened = openEntry ? openEntry(key) : sidebar()?.openRunning?.(key) || null; } catch (_) { opened = null; }
      if (!opened) { note = {text: 'that entry is not listed any more', until: Date.now() + NOTE_MS}; tick(true); timers.setTimeout(() => tick(true), NOTE_MS + 50); }
      return opened;
    }
    // The key's hover: every role drawn, with its colour and tokens, and the one scale (the swatches only, never the range).
    if (gauges?.roles) {
      gauges.roles.onpointerenter = () => { if (touch) return; timers.clearTimeout(hoverTimer); hover = {key: KEY, anchor: gauges.roles}; renderCard(gauges.keyCard()); card.hidden = false; place(gauges.roles); };
      gauges.roles.onpointerleave = () => { if (!hover?.pinned) hideCard(); };
      if (touch) {
        gauges.roles.setAttribute('role', 'button'); gauges.roles.setAttribute('tabindex', '0'); gauges.roles.setAttribute('aria-label', 'Token gauge key: tap for details');
        gauges.roles.onclick = () => pinCard(KEY, gauges.roles);
        gauges.roles.onkeydown = event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); pinCard(KEY, gauges.roles); } };
      }
    }
    toggle.onclick = () => {
      open = !open; try { storage?.setItem(OPEN_KEY, String(open)); } catch (_) { /* display preference only */ }
      if (!open) hideCard(); tick(true);
    };
    recentToggle.onclick = () => {
      recentOpen = !recentOpen; try { storage?.setItem(RECENT_OPEN_KEY, String(recentOpen)); } catch (_) { /* display preference only */ }
      if (!recentOpen) hideCard(); tick(true);
    };
    recentSelect.onchange = () => {
      const chosen = recentSelect.value; if (RECENT_RANGES.some(([id]) => id === chosen)) { recentRange = chosen; try { storage?.setItem(RECENT_RANGE_KEY, chosen); } catch (_) { /* display preference only */ } }
      tick(true);
    };
    recentCountSelect.onchange = () => {
      const n = Number(recentCountSelect.value); if (RECENT_COUNTS.includes(n)) { recentCount = n; try { storage?.setItem(RECENT_COUNT_KEY, String(n)); } catch (_) { /* display preference only */ } }
      tick(true);
    };
    recentKinds.onclick = () => {
      recentFilter = RECENT_FILTERS[(RECENT_FILTERS.findIndex(([id]) => id === recentFilter) + 1) % RECENT_FILTERS.length][0];
      try { storage?.setItem(RECENT_PROGRAMS_KEY, recentFilter); } catch (_) { /* display preference only */ }
      tick(true);
    };
    recentSealed.onclick = () => {
      recentHideSealed = !recentHideSealed;
      try { storage?.setItem(RECENT_HIDE_SEALED_KEY, String(recentHideSealed)); } catch (_) { /* display preference only */ }
      tick(true);
    };
    recentToggle.title = 'Show or hide the recently finished entries (remembered): programs and freestanding workers not running now, last active within the window at the right, newest first together; ' +
      (touch ? 'tap one for its full Programs details; press and hold for its actions.' : 'hover its time widget for Programs details; click the entry to open its Conductor or the worker.');
    toggle.title = 'Show or hide the running lines (remembered). One line per running item, busy or waiting, from the Programs pane: ' +
      'orange = full program, yellow = quick program, blue = quick worker or fork worker, violet = forklift (a fork that launched a program). Managers are not listed. ' +
      (touch ? 'Tap a line for its full Programs details; press and hold for its actions. ' : 'Hover the time widget for Programs details; click the entry to open its one active session (else its Conductor) in the Conversation pane. ') +
      'At the left of each line, its tokens over the range chosen in the key above the list, a bar per time bucket, stacked by seat role, every gauge on one scale; ' + (touch ? 'tap' : 'hover') + ' a gauge for its numbers. ' +
      'Between the gauge and the name, a small gray span from first to latest activity: weeks and days, days and hours, hours and minutes (1h 0m), else whole minutes or <1m. Its fixed-width box right-aligns the time and stays empty when unknown; names line up, including entries without a gauge. The same span appears on Recently finished entries. ' +
      'On a second line under a program\'s name, its Conductor\'s rough progress from the program\'s 📇 Card: a small bar and the number when it is a percentage, else its words, then how old it is; hover for the whole line. ' +
      'Under them, past a dotted line, ▾ Recently finished: programs and freestanding workers not running now, last active within the window at its right (1h, 3h, 6h, 1d, 3d; remembered), newest first together, with how long ago and a program’s last progress line. Their gauges use the key’s range ending at their last activity, on a separate shared scale; hover for their numbers.';
    doc.addEventListener?.('visibilitychange', () => tick());
    doc.addEventListener?.('pointerdown', event => { if (hover?.pinned && !card.contains(event.target) && !hover.anchor.contains(event.target)) hideCard(); });
    doc.addEventListener?.('keydown', event => {
      if (!hover?.pinned) return;
      if (event.key === 'Escape') { const button = parts.get(hover.anchor)?.menu; hideCard(); button?.focus?.({preventScroll: true}); }
      if (!hover?.menu || !['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation();
      const buttons = [...card.children].filter(node => node.getAttribute('role') === 'menuitem' && !node.disabled), at = buttons.indexOf(doc.activeElement);
      buttons[event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : (at + (event.key === 'ArrowUp' ? -1 : 1) + buttons.length) % buttons.length]?.focus({preventScroll: true});
    });
    doc.defaultView?.addEventListener?.('resize', hideCard);
    list.addEventListener?.('scroll', () => { cancelPress?.(); hideCard(); });
    const timer = timers.setInterval(() => tick(), TICK_MS);
    tick(true);
    return {tick, paint, read, activate, gauges, open: () => open, recent: () => recent, stop: () => timers.clearInterval(timer)};
  }
  const current = typeof document !== 'undefined' && document.getElementById('running-strip') ? mount() : null;
  globalThis.opcRunningStrip = Object.freeze({mount, current, stateText, progressParts, ageText, recentView, agoText, spanText});
})();
