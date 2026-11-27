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
  const RECENT_OPEN_KEY = 'pane_running_recent_open', RECENT_RANGE_KEY = 'pane_running_recent_range', RECENT_CAP = 30, RECENT_DEFAULT = '1d';
  const RECENT_RANGES = Object.freeze([['1h', 3600], ['3h', 10800], ['6h', 21600], ['1d', 86400], ['3d', 259200]]);
  const RECENT_COUNT_KEY = 'pane_running_recent_count', RECENT_COUNTS = Object.freeze([1, 3, 5, 10, 30]), RECENT_COUNT_DEFAULT = 5;
  const KIND = Object.freeze({full: 'full program', quick: 'quick program', 'quick-worker': 'quick worker', fork: 'fork worker', forklift: 'forklift'});
  const PLURAL = Object.freeze({full: 'full programs', quick: 'quick programs', 'quick-worker': 'quick workers', fork: 'fork workers', forklift: 'forklifts'});
  const SOURCE = Object.freeze({unavailable: 'Programs list not loaded', loading: 'reading the Programs list…', history: 'paused while Programs shows 📦 History'});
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
  //   comment=Which recently finished programs and freestanding workers the strip shows: those last active (endedAt, seconds) within the chosen window (1h, 3h, 6h, 1d, 3d; anything else is the 1d default), never one the running list holds right now, newest first, at most cap (the show-how-many choice: 1, 3, 5 default, 10 or 30; RECENT_CAP, 30, at most); total counts every one in the window, without a preference by kind.,
  // ]
  function recentView(items, range, now = Date.now(), running = new Set(), cap = RECENT_CAP) {
    const span = (RECENT_RANGES.find(([id]) => id === range) || RECENT_RANGES.find(([id]) => id === RECENT_DEFAULT))[1], from = now / 1000 - span;
    const within = (Array.isArray(items) ? items : []).filter(item => item && typeof item.endedAt === 'number' && item.endedAt >= from && !running.has(item.key))
      .sort((a, b) => b.endedAt - a.endedAt);
    return {items: within.slice(0, Math.max(1, Math.min(RECENT_CAP, Number(cap) || RECENT_CAP))), total: within.length};
  }
  function counted(items) {
    const n = new Map(); for (const item of items) n.set(item.kind, (n.get(item.kind) || 0) + 1);
    return [...n].map(([kind, count]) => count + ' ' + (count === 1 ? KIND[kind] || kind : PLURAL[kind] || kind)).join(', ');
  }
  // @beacon[
  //   id=opc-pane@mountRunningStrip,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The shared Running list: desktop Dictation defaults are unchanged; the phone supplies rootId enabled visible openEntry and touch. One existing second tick reads opcSidebar.running/recent only while enabled and visible. Live rows keep their position through missing reads; new keys append and removal requires 30 seconds of live absence. History pauses. Rows keep the far-left token gauge, fixed 9ch right-aligned unit-tinted span and name/state; progress stays under the name. The span remains last in DOM order, with its plain text and accessible label unchanged. alignGauges shares the widest canvas track across both lists. Recently finished uses the existing remembered window/count and newest-first rule, never repeating held running keys; finished gauges end at each endedAt and have their own scale. Desktop hover/click remain unchanged. Touch pins the same gauge or key card on tap, with Close and outside-tap dismissal; row taps use the injected openEntry to read the chosen session in phone Chat. Hidden phone views read no source or gauges. The remembered fold is marked before the first reading.,
  // ]
  function mount(doc = document, {frame = () => doc.getElementById('claude-sessions-frame'), storage = globalThis.localStorage, timers = globalThis,
    revealPane = pane => globalThis.opcRevealPane?.(pane), gauges, clock = () => globalThis.performance.now(),
    rootId = 'running-strip', enabled = () => !!doc.body?.classList?.contains?.('claude-mode'), visible = () => true,
    openEntry = null, touch = false} = {}) {
    const box = doc.getElementById(rootId); if (!box) return null;
    const toggle = box.querySelector('.rs-toggle'), summary = box.querySelector('.rs-summary'), list = box.querySelector('.rs-list'), card = box.querySelector('.rs-card');
    // The token gauges (running-gauges.js): absent, the strip is exactly as it was without them.
    if (gauges === undefined) { try { gauges = globalThis.opcRunningGauges?.mount?.(box, {list, storage}) || null; } catch (_) { gauges = null; } }
    let open = true; try { open = storage?.getItem(OPEN_KEY) !== 'false'; } catch (_) { /* display preference only */ }
    // The Recently finished section, built here (index.html carries none): its fold and its window are remembered.
    let recentOpen = true, recentRange = RECENT_DEFAULT, recentCount = RECENT_COUNT_DEFAULT;
    try { const n = Number(storage?.getItem(RECENT_COUNT_KEY)); if (RECENT_COUNTS.includes(n)) recentCount = n; } catch (_) { /* display preference only */ }
    try { recentOpen = storage?.getItem(RECENT_OPEN_KEY) !== 'false'; const saved = storage?.getItem(RECENT_RANGE_KEY); if (RECENT_RANGES.some(([id]) => id === saved)) recentRange = saved; } catch (_) { /* display preference only */ }
    const recentBox = element(doc, 'div', undefined, 'rs-recent'), recentHead = element(doc, 'div', undefined, 'rs-recent-head');
    const recentToggle = element(doc, 'button', '', 'rs-recent-toggle'), recentSummary = element(doc, 'span', '', 'rs-recent-summary');
    const recentSelect = element(doc, 'select', undefined, 'rs-recent-range'), recentList = element(doc, 'div', undefined, 'rs-recent-list');
    recentToggle.type = 'button'; recentSelect.title = 'How far back the finished entries go (remembered)'; recentSelect.setAttribute('aria-label', 'Recently finished: time window');
    for (const [id] of RECENT_RANGES) { const option = element(doc, 'option', id); option.value = id; recentSelect.append(option); }
    // Left of the window: how many to show, so a long finished list never drowns the running count.
    const recentCountSelect = element(doc, 'select', undefined, 'rs-recent-count'); recentCountSelect.title = 'How many finished entries to show (remembered)';
    recentCountSelect.setAttribute('aria-label', 'Recently finished: how many to show');
    for (const n of RECENT_COUNTS) { const option = element(doc, 'option', 'show ' + n); option.value = String(n); recentCountSelect.append(option); }
    recentCountSelect.value = String(recentCount);
    recentSelect.value = recentRange; recentHead.append(recentToggle, recentSummary, recentCountSelect, recentSelect); recentBox.append(recentHead, recentList);
    let recentAll = [], recent = {items: [], total: 0}, recentAvail = 0, recentMap = new Map();
    const recentRows = new Map();
    // The fold is marked at once: the section's height follows the toggle (running-strip.css), even before the list answers.
    toggle.textContent = (open ? '▾' : '▸') + ' Running'; toggle.setAttribute('aria-expanded', String(open));
    let shown = null, items = new Map(), hover = null, hoverTimer = null, note = null, overGauge = false;
    let liveItems = null;                         // insertion order is the displayed order, not a partially refilled read's order
    const absentSince = new Map();                // first live read missing a key; a return cancels it
    const KEY = Symbol('the gauges\' key');   // hover.key while the card shows the key's own words
    const rows = new Map(), parts = new Map();   // parts: a row's own name, state, progress and activity spans, and optional gauge
    let gaugeTrack = null;
    if (touch) { card.setAttribute('role', 'dialog'); card.setAttribute('aria-label', 'Running entry details'); }
    const sidebar = () => { try { return frame()?.contentWindow?.opcSidebar || null; } catch (_) { return null; } };
    function read() {
      const api = sidebar();
      if (typeof api?.running !== 'function') return {source: 'unavailable', items: []};
      try { const snap = api.running(); return snap?.schemaVersion === 1 && Array.isArray(snap.items) ? snap : {source: 'unavailable', items: []}; }
      catch (_) { return {source: 'unavailable', items: []}; }
    }
    // The finished entries from the same frame; null when it has none to give (an older frame, loading, History).
    function readRecent() {
      const api = sidebar(); if (typeof api?.recent !== 'function') return null;
      try { const snap = api.recent(); return snap?.schemaVersion === 1 && snap.source === 'live' && Array.isArray(snap.items) ? snap.items : null; }
      catch (_) { return null; }
    }
    function summaryText(snap) {
      if (note && Date.now() < note.until) return '· ' + note.text;
      if (snap.source !== 'live') return '· ' + (SOURCE[snap.source] || SOURCE.unavailable);
      if (!snap.items.length) return '· nothing running';
      return '· ' + (open ? String(snap.items.length) : counted(snap.items));
    }
    function fill(row, item) {
      const name = item.name || item.handle || '(no name recorded)', state = stateText(item);
      row.dataset.kind = item.kind;
      const own = parts.get(row); own.name.textContent = name; own.state.textContent = state;
      const cell = progressCell(own.progress, item), span = spanText(item.firstAt, item.lastAt);
      paintSpan(doc, own.span, span);
      row.setAttribute('aria-label', (KIND[item.kind] || item.kind) + ': ' + name + ', ' + state + (span ? ', ' + own.span.title : '') + '. Opens ' + (item.opens || 'it') + (touch ? ' in Chat' : ' in the Conversation pane') +
        (cell.hidden ? '' : ', progress ' + item.progress.text));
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
    // A recently finished entry: its activity span, name, how long ago it was last active, and a program's progress under its name.
    function fillRecent(row, item) {
      const name = item.name || item.handle || '(no name recorded)', ago = agoText(item.endedAt), own = parts.get(row);
      row.dataset.kind = item.kind; own.name.textContent = name; own.state.textContent = ago;
      const cell = progressCell(own.progress, item), span = spanText(item.firstAt, item.lastAt);
      paintSpan(doc, own.span, span);
      row.setAttribute('aria-label', (KIND[item.kind] || item.kind) + ': ' + name + ', not running, last active ' + ago + (span ? ', ' + own.span.title : '') + '. Opens ' + (item.opens || 'it') + (touch ? ' in Chat' : ' in the Conversation pane') +
        (cell.hidden ? '' : ', progress ' + item.progress.text));
    }
    function line(item) {
      const row = element(doc, 'button', undefined, 'rs-line'); row.type = 'button'; row.dataset.key = item.key;
      const own = {name: element(doc, 'span', '', 'rs-name'), state: element(doc, 'span', '', 'rs-state'), progress: element(doc, 'span', undefined, 'rs-progress'), span: element(doc, 'span', '', 'rs-span')}; parts.set(row, own);
      // Its token gauge, at the left. The pointer on it turns the row's hover card into the gauge's own numbers.
      appendGauge(row, item);
      row.append(own.name, own.state, own.progress, own.span);
      return wire(row);
    }
    function appendGauge(row, item) {
      const gauge = gauges ? gauges.slot(item.key) : null;
      if (gauge) {
        parts.get(row).gauge = gauge;
        row.append(gauge);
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
      row.onpointerenter = () => { if (!touch) { timers.clearTimeout(hoverTimer); hoverTimer = timers.setTimeout(() => showCard(row.dataset.key, row), HOVER_MS); } };
      row.onpointerleave = () => { if (!hover?.pinned) { overGauge = false; hideCard(); } };
      row.onfocus = () => { if (!touch) showCard(row.dataset.key, row); }; row.onblur = () => { if (!hover?.pinned) hideCard(); };
      row.onclick = () => activate(row.dataset.key);
      return row;
    }
    function recentLine(item) {
      const row = element(doc, 'button', undefined, 'rs-line rs-ended'); row.type = 'button'; row.dataset.key = item.key;
      const own = {name: element(doc, 'span', '', 'rs-name'), state: element(doc, 'span', '', 'rs-state'), progress: element(doc, 'span', undefined, 'rs-progress'), span: element(doc, 'span', '', 'rs-span')}; parts.set(row, own);
      appendGauge(row, item); row.append(own.name, own.state, own.progress, own.span);
      return wire(row);
    }
    // The section's header (▾ Recently finished · N in 1d, the window at the right) and its entries, kept by key like the running ones.
    function paintRecent() {
      recentToggle.textContent = (recentOpen ? '▾' : '▸') + ' Recently finished'; recentToggle.setAttribute('aria-expanded', String(recentOpen));
      if (recentSelect.value !== recentRange) recentSelect.value = recentRange;
      if (recentCountSelect.value !== String(recentCount)) recentCountSelect.value = String(recentCount);
      recentSummary.textContent = '· ' + (!recent.total ? 'none' : recent.total > recent.items.length ? recent.items.length + ' of ' + recent.total : String(recent.total)) + ' in ' + recentRange;
      recentMap = new Map(recent.items.map(item => [item.key, item]));
      for (const [key, row] of recentRows) if (!recentMap.has(key)) { row.remove(); recentRows.delete(key); parts.delete(row); if (!items.has(key)) gauges?.drop(key); }
      const ordered = recent.items.map(item => { let row = recentRows.get(item.key); if (!row) { row = recentLine(item); recentRows.set(item.key, row); } fillRecent(row, item); return row; });
      if (ordered.some((row, i) => recentList.children[i] !== row) || recentList.children.length !== ordered.length) recentList.replaceChildren(...ordered);
      recentList.hidden = !recentOpen || !ordered.length;
    }
    function paint(snap, force = false) {
      const signature = JSON.stringify([open, snap, note && Date.now() < note.until ? note.text : null, Math.floor(Date.now() / 60000), recentOpen, recentRange, recentCount, recent, recentAvail]);
      if (!force && signature === shown) return; shown = signature;
      items = new Map(snap.items.map(item => [item.key, item]));
      toggle.textContent = (open ? '▾' : '▸') + ' Running';
      toggle.setAttribute('aria-expanded', String(open));
      summary.textContent = summaryText(snap);
      // Lines are kept by key and moved only when the order changes, so the one under the pointer keeps its hover.
      for (const [key, row] of rows) if (!items.has(key)) { row.remove(); rows.delete(key); parts.delete(row); gauges?.drop(key); }
      const ordered = snap.items.map(item => { let row = rows.get(item.key); if (!row) { row = line(item); rows.set(item.key, row); } fill(row, item); return row; });
      // Past a dotted line, the Recently finished section, whenever a program finished within its longest window.
      const showRecent = snap.source === 'live' && recentAvail > 0;
      if (showRecent) paintRecent(); else { for (const [key, row] of recentRows) { parts.delete(row); if (!items.has(key)) gauges?.drop(key); } recentRows.clear(); recentMap = new Map(); recentList.replaceChildren(); }
      const kids = showRecent ? [...ordered, recentBox] : ordered;
      if (kids.some((row, i) => list.children[i] !== row) || list.children.length !== kids.length) list.replaceChildren(...kids);
      list.hidden = !open || snap.source === 'history' || !kids.length;
      if (hover && hover.key !== KEY) {
        const row = rows.get(hover.key) || (recentList.hidden ? null : recentRows.get(hover.key));
        if (!row || list.hidden || !row.isConnected) hideCard(); else { hover.anchor = row; fillCard(items.get(hover.key) || recentMap.get(hover.key)); place(row); }
      }
    }
    function tick(force = false) {
      const native = enabled();
      if (!native) { box.hidden = true; hideCard(); gauges?.sync([], false); return; }
      if (!visible()) { hideCard(); gauges?.sync([], false); return; }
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
      // Only live reads can remove rows. A missing/loading producer cannot empty or hide a list already shown.
      if (liveItems) snap = {schemaVersion: 1, source: snap.source === 'history' ? 'history' : 'live', items: [...liveItems.values()]};
      // The finished entries, held through missing reads like the list; never one the list holds right now (its 30-second hold included).
      const recentRead = readRecent(); if (recentRead) recentAll = recentRead;
      const runningKeys = new Set(snap.items.map(item => item.key)), nowMs = Date.now();
      recent = recentView(recentAll, recentRange, nowMs, runningKeys, recentCount); recentAvail = recentView(recentAll, '3d', nowMs, runningKeys).total;
      box.hidden = !liveItems && snap.source !== 'history';
      if (box.hidden) { hideCard(); gauges?.sync([], false); return; }
      paint(snap, force);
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
      const numbers = overGauge && gauges ? gauges.card(item.key) : null;
      if (numbers) { renderCard([...numbers, element(doc, 'div', touch ? 'Tap the entry to open ' + (item.opens || 'it') + ' in Chat' : 'Click: open ' + (item.opens || 'it') + ' in the Conversation pane', 'rs-card-foot')]); return; }
      const parts = [element(doc, 'div', item.title || item.name, 'rs-card-title'), element(doc, 'div', (KIND[item.kind] || item.kind) + ' · ' + (typeof item.endedAt === 'number' ? 'not running · last active ' + agoText(item.endedAt) : stateText(item)), 'rs-card-kind')];
      // Its progress line whole, with its writer and its age ('now' reads just now), right after the kind line.
      const progress = progressParts(item.progress?.text);
      if (progress.percent !== null || progress.words) {
        const age = ageText(item.progress?.at), tail = [item.progress.by, age === 'now' ? 'just now' : age ? age + ' ago' : null].filter(Boolean).join(', ');
        parts.push(element(doc, 'div', 'Progress · ' + item.progress.text + (tail ? ' · ' + tail : ''), 'rs-card-progress'));
      }
      for (const text of item.lines || []) parts.push(element(doc, 'div', text, 'rs-card-line'));
      if (item.sessions?.length) {
        parts.push(element(doc, 'div', 'Active now', 'rs-card-head'));
        for (const session of item.sessions) {
          parts.push(element(doc, 'div', session.text, 'rs-card-session'));
          for (const wait of session.waits || []) parts.push(element(doc, 'div', wait, 'rs-card-wait'));
        }
      }
      parts.push(element(doc, 'div', touch ? 'Tap the entry to open ' + (item.opens || 'it') + ' in Chat' : 'Click: open ' + (item.opens || 'it') + ' in the Conversation pane', 'rs-card-foot'));
      renderCard(parts);
    }
    function renderCard(nodes) {
      card.replaceChildren(...nodes);
      if (touch) { const close = element(doc, 'button', 'Close', 'rs-card-close'); close.type = 'button'; close.onclick = hideCard; card.append(close); }
    }
    function place(anchor) {
      const view = doc.defaultView, at = anchor.getBoundingClientRect(), width = card.offsetWidth, height = card.offsetHeight;
      const room = view?.innerHeight || 800, screenWidth = touch ? doc.documentElement?.clientWidth || view?.innerWidth || 1200 : view?.innerWidth || 1200;
      const left = Math.max(4, Math.min(at.left, screenWidth - width - 4));
      card.style.left = left + 'px';
      card.style.top = (at.bottom + 2 + height > room ? Math.max(4, at.top - height - 2) : at.bottom + 2) + 'px';
    }
    function showCard(key, anchor) {
      timers.clearTimeout(hoverTimer);
      const item = items.get(key) || recentMap.get(key); if (!item || !anchor?.isConnected) return;
      hover = {key, anchor}; fillCard(item); card.hidden = false; place(anchor);
    }
    function hideCard() { timers.clearTimeout(hoverTimer); hover = null; overGauge = false; card.hidden = true; }
    function pinCard(key, anchor, numbers = false) {
      if (hover?.pinned && hover.key === key && overGauge === numbers) { hideCard(); return; }
      overGauge = numbers;
      if (key === KEY) { hover = {key, anchor}; renderCard(gauges.keyCard()); card.hidden = false; place(anchor); }
      else showCard(key, anchor);
      if (hover) hover.pinned = true;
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
    recentToggle.title = 'Show or hide the recently finished entries (remembered): programs and freestanding workers not running now, last active within the window at the right, newest first together; hover one for its Programs entry, click to open its Conductor or the worker.';
    toggle.title = 'Show or hide the running lines (remembered). One line per running item, busy or waiting, from the Programs pane: ' +
      'orange = full program, yellow = quick program, blue = quick worker or fork worker, violet = forklift (a fork that launched a program). Managers are not listed. ' +
      'Hover a line for its Programs entry; click it to open its one active session (else its Conductor) in the Conversation pane. ' +
      'At the left of each line, its tokens over the range chosen in the key above the list, a bar per time bucket, stacked by seat role, every gauge on one scale; hover a gauge for its numbers. ' +
      'Between the gauge and the name, a small gray span from first to latest activity: weeks and days, days and hours, hours and minutes (1h 0m), else whole minutes or <1m. Its fixed-width box right-aligns the time and stays empty when unknown; names line up, including entries without a gauge. The same span appears on Recently finished entries. ' +
      'On a second line under a program\'s name, its Conductor\'s rough progress from the program\'s 📇 Card: a small bar and the number when it is a percentage, else its words, then how old it is; hover for the whole line. ' +
      'Under them, past a dotted line, ▾ Recently finished: programs and freestanding workers not running now, last active within the window at its right (1h, 3h, 6h, 1d, 3d; remembered), newest first together, with how long ago and a program’s last progress line. Their gauges use the key’s range ending at their last activity, on a separate shared scale; hover for their numbers.';
    doc.addEventListener?.('visibilitychange', () => tick());
    if (touch) {
      doc.addEventListener?.('pointerdown', event => { if (hover?.pinned && !card.contains(event.target) && !hover.anchor.contains(event.target)) hideCard(); });
      doc.addEventListener?.('keydown', event => { if (event.key === 'Escape') hideCard(); });
    }
    doc.defaultView?.addEventListener?.('resize', hideCard);
    list.addEventListener?.('scroll', hideCard);
    const timer = timers.setInterval(() => tick(), TICK_MS);
    tick(true);
    return {tick, paint, read, activate, gauges, open: () => open, recent: () => recent, stop: () => timers.clearInterval(timer)};
  }
  const current = typeof document !== 'undefined' && document.getElementById('running-strip') ? mount() : null;
  globalThis.opcRunningStrip = Object.freeze({mount, current, stateText, progressParts, ageText, recentView, agoText, spanText});
})();
