'use strict';

// 📊 Tokens: where every subscription's tokens go, from the usage ledger through POST /api/tokens (read-only).
// One host-neutral component, as Boom is: a host hands it an element and, when it wants, a transport, a clock and a download
// callback; it owns its own choices (kept in localStorage), its last good answers and its canvases, nothing else. The page
// static/tokens.html mounts it; the desktop docks that page as a band under its panes (📊 Tokens; app.js tokensDock) and /m
// opens it in a sheet from its Context view. In a host that keeps it in view (options.live: the band, the page in a tab of
// its own) it follows the ledger while it shows: a light check as often as the refresh choice says, and the view read again
// when a new build has landed. Hidden (the band off, the tab away), it asks nothing.
// The timeline carries the subscription-burn overlay: a ribbon of pills above it (one per subscription account, each with
// where its window lands at the view's pace, and under it the line of its meter now: what is used and when it resets, in
// Eastern time), shading behind the bars where a stretch's pace would run a window out before its reset, and a thin strip
// under the axis where one is being left unused. The view's own request asks for it (burn).
// Every chart is drawn on a canvas from the answer's own numbers, and a snapshot's PNG is made from those very canvases, so
// the picture is the numbers. What the data cannot say (unplaced, unknown, no row, program-wide, several, unpriced, "in
// output") is drawn and listed as its own row, never folded away. The words and arithmetic live in tokens-core.js.
const opcTokens = (() => {
  const C = globalThis.opcTokensCore;
  const STORE = 'opc_tokens_v1', OVERVIEW = {last: 90 * 86400, bucket: 21600}, THIN = 2;   // THIN: a colour under this many pixels is too thin to point at
  const INK = '#c9d4e3', DIM = '#8794a8', GRID = '#273041', BG = '#11151c';
  const FONT = '12px system-ui, -apple-system, "Segoe UI", sans-serif';
  const DEFAULTS = {preset: '24h', custom: null, mode: 'window', bucket: 'auto', programs: 'all', dim: 'program', dim2: '', filters: {},
    measure: 'tokens', family: 'claude', noCache: false, hist: false, histBy: 'kind', compare: '', inFlight: false, about: false, refresh: 'auto',
    burn: 'auto', burnMuted: []};

  function errorText(reply) {
    if (!reply || !reply.status) return 'the pane server did not answer' + (reply?.error ? ' (' + reply.error + ')' : '');
    if (reply.status === 404 || reply.status === 405) return 'Tokens needs the pane server restarted once (it does not serve /api/tokens yet)';
    const said = typeof reply.data?.error === 'string' ? reply.data.error.trim() : '';
    return said || 'HTTP ' + reply.status + (reply.data ? '' : ' with no readable reply');
  }
  function fetchTransport(win) {
    return async body => {
      const response = await win.fetch('/api/tokens', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      return {status: response.status, data: await response.json().catch(() => null)};
    };
  }
  // A canvas sized in CSS pixels and sharp on any screen; returns its 2D context scaled to CSS pixels.
  function prep(canvas, width, height) {
    const ratio = Math.max(1, Math.min(3, canvas.ownerDocument.defaultView?.devicePixelRatio || 1));
    canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio);
    canvas.style.width = width + 'px'; canvas.style.height = height + 'px';
    const ctx = canvas.getContext('2d');
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0); ctx.clearRect(0, 0, width, height); ctx.font = FONT; ctx.textBaseline = 'middle';
    return ctx;
  }
  function clip(ctx, text, width) {
    text = String(text ?? '');
    if (ctx.measureText(text).width <= width) return text;
    while (text.length > 1 && ctx.measureText(text + '…').width > width) text = text.slice(0, -1);
    return text + '…';
  }

  // @beacon[
  //   id=opc-pane@tokensMount,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mounts the Tokens pane into any host element: options transport (default POST /api/tokens), clock, download, storage, live and timers. Selector (window presets, shift, zoom by dragging the timeline, exact times; in the window or whole pieces; bucket; programs all, quick, full or picked; measure with the without-cache-reads switch; split by one or two of 16 dimensions; filters by clicking a row), totals, the stacked timeline whose pop-up gives the bar under the pointer (every colour, largest first) and under it the colour the pointer is on, split by the second dimension (pointAt is the one hit-test and hover the one place that knows the pointer's bucket and colour, ui.hover; tokens-core.js hitStack, segmentRows; with one dimension, or off the colours, the bucket's top sessions), the breakdown bars and sortable table, a second dimension as a pivot heat map whose long column names are short codes with a key above it and the whole name on hover (pivotModel; tokens-core.js columnCodes), one program's lines as swimlanes with the coverage line, histograms, a second window to compare, About this view, and snapshots (PNG from the canvases shown plus the pivot with its key, CSV, JSON with whole names). The status line says the ledger's edge and age, when the next build is due and what the last look found. Shown again (the tab back, or the host's shown()) it reads at once when its last check is over five minutes old. With live (a host that keeps it in view) it follows the ledger while it shows: the refresh choice in the status line (auto, 1, 5 or 15 min, off; remembered with the other choices) sets how often it checks the frontier with one small kept request (tokens-core.js PROBE, nextCheck), and it reads the view again only when another build has landed; the same build repaints nothing but the status line, and a repaint keeps the scroll. Never while hidden (tab away, band off: no timer, no read), one read in flight at a time. A late answer never replaces a newer one and a failed read or check keeps the last good answer with its own as-of. A repaint draws an open pop-up again from the new answer. The subscription-burn overlay rides the view's own request (burn true on the main read only; a server that refuses the flag is asked again without it and the ribbon says it needs a restart): the ribbon between the timeline's heading and its canvas holds the granularity (burn: auto, 15 min, 1 h, 6 h, day, week, off; remembered as burn; another size asks nothing, tokens-core.js burnPlan) and one pill per subscription (name, where its window lands at the view's pace, ▲ over 100, ▼ cold on the last day's pace; a click mutes it, remembered as burnMuted), each with the line of its meter now under it (paintMeters; tokens-core.js meterWords: what is used of the window that binds and when it resets in Eastern time, what a cash balance has left, or that there is no meter reading; read from the answer's pill.now, the meter at the ledger's edge, so it is the same in every view and under the pointer and only an old reading's age moves with the clock; a pill narrower than its line widens to it), and beside the timeline's heading the key to those two numbers (tokens-core.js BURN_KEY); drawTimeline draws first the shade behind the bars (burnModel: per burn bucket the pills over the line, split equally, the three hottest in the pills' own order so each keeps its place, alpha by tokens-core.js burnAlpha, hatched where provisional or stale) and under the baseline the strip of cold lanes; hover lights the pills from ui.hover (lightPills: filled where over, outlined where burning, dotted where cold, dimmer otherwise, each with that bucket's number) and placeTip keeps the pop-up under the ribbon. Returns {state, slots, follow, load, set, drill, snapshot, picture, files, shown, pointAt, burnModel, element}.,
  // ]
  function mount(host, options = {}) {
    const doc = host.ownerDocument || document, win = doc.defaultView || globalThis;
    const clock = typeof options.clock === 'function' ? options.clock : () => Date.now() / 1000;
    const transport = options.transport || fetchTransport(win);
    const live = !!options.live;      // this host keeps the pane in view: it follows the ledger while it shows
    const timers = options.timers || {set: (work, ms) => win.setTimeout(work, ms), clear: id => win.clearTimeout(id)};
    const storage = options.storage === undefined ? (() => { try { return win.localStorage; } catch (_) { return null; } })() : options.storage;
    const state = {...DEFAULTS};
    try { Object.assign(state, JSON.parse(storage?.getItem(STORE) || '{}')); } catch (_) { /* unreadable choices: the defaults */ }
    if (options.initial && typeof options.initial === 'object') Object.assign(state, options.initial);   // a link's own view (tokens.html?view=…)
    if (typeof state.filters !== 'object' || !state.filters) state.filters = {};
    const known = id => C.DIMENSIONS.some(d => d[0] === id);         // a saved choice of a split the page no longer has: the default
    if (!known(state.dim)) state.dim = DEFAULTS.dim;
    if (!known(state.dim2) || state.dim2 === state.dim) state.dim2 = '';
    state.filters = Object.fromEntries(Object.entries(state.filters).filter(([id]) => known(id)));
    state.refresh = C.refreshChoice(state.refresh);
    state.burn = C.burnChoice(state.burn);
    if (!Array.isArray(state.burnMuted)) state.burnMuted = [];
    const slots = {main: {answer: null, error: null, pending: 0, latest: 0, applied: 0, at: 0}, other: {answer: null, error: null, pending: 0, latest: 0, applied: 0, at: 0},
      over: {answer: null, error: null, pending: 0, latest: 0, applied: 0, at: 0}};
    const ui = {sort: {col: 'value', dir: -1}, history: [], geometry: {}, picker: '', hits: {lanes: []}, offset: 0, hover: null, noBurn: false, burn: null, lit: null};
    // Following the ledger. checked: when the view was last known to be current (read, or checked and found on the same
    // build); tried: the last attempt, which may have failed; note: what the last look found; next: the next check's moment.
    const follow = {timer: null, busy: false, checked: 0, tried: 0, next: null, note: null, error: null, checks: 0};
    let seq = 0;
    const el = (tag, cls, text) => { const n = doc.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = String(text); return n; };
    const button = (cls, text, act, title) => { const b = el('button', cls, text); b.type = 'button'; if (title) b.title = title; b.addEventListener('click', act); return b; };
    const now = () => clock() + ui.offset;
    const save = () => { try { storage?.setItem(STORE, JSON.stringify(state)); } catch (_) { /* choices are a convenience */ } };

    host.classList.add('tk');
    const root = {};
    for (const name of ['bar', 'over', 'sel', 'ctl', 'status', 'totals', 'timeline', 'breakdown', 'lines', 'hist', 'about']) host.append(root[name] = el(name === 'status' ? 'div' : 'section', 'tk-' + name));
    root.status.setAttribute('role', 'status');
    const tip = el('div', 'tk-tip'); tip.hidden = true; host.append(tip);

    // ---- asking
    const marks = () => slots.main.answer?.marks || null;
    function windowOf() {
      if (state.preset === 'custom' && state.custom) return {from: state.custom.from, to: state.custom.to};
      return C.resolvePreset(state.preset, now(), marks());
    }
    // `again`: the view is being read again as it is (↻, a showing, the follower), not changed. The same question as the
    // one on screen answered from the same build is the same answer, so nothing is repainted but the status line, which
    // says that no newer build was found.
    async function ask(name, body, again = false) {
      const slot = slots[name], mine = ++seq, main = name === 'main', asked = JSON.stringify(body);
      slot.latest = mine; slot.pending++; if (main) follow.tried = now(); paintStatus();
      let reply;
      try { reply = await transport(body); } catch (e) { reply = {status: 0, data: null, error: e?.message || String(e)}; }
      slot.pending--;
      const data = reply?.data, good = reply?.status === 200 && data?.schemaVersion === C.SCHEMA && data.status === 'ok' && Array.isArray(data.series);
      let same = false;
      if (mine === slot.latest) {              // a late answer never replaces a newer request's
        if (good) {
          const before = slot.answer;
          same = again && !!before && asked === slot.asked && data.asOf === before.asOf;
          slot.answer = data; slot.asked = asked; slot.error = null; slot.applied = mine; slot.at = clock();
          if (typeof data.servedAt === 'number') ui.offset = data.servedAt / 1000 - clock();
          if (main) { follow.checked = follow.tried = now(); follow.error = null; follow.note = {at: follow.checked, read: true, news: before ? (data.asOf !== before.asOf ? true : again ? false : null) : null}; }
        } else if (main && body.burn === true && reply?.status === 400 && /burn/.test(errorText(reply))) slot.refused = true;   // a server from before the burn: load asks again without it
        else slot.error = errorText(reply);    // the last good answer stays, with its own as-of
      }
      if (same) paintStatus(); else if (name === 'over') { paintOver(); paintStatus(); } else paint();
      if (main) arm();
      return good;
    }
    // why: 'view' (the choices changed, or the first reading), or the same view read again: 'manual' (↻), 'show' (shown
    // again after five minutes), 'auto' (the follower found another build).
    async function load(why = 'view') {
      // The view's own request asks for its subscription burn (never the compared window, the overview strip or a check).
      const again = why !== 'view', body = () => C.buildRequest(state, windowOf(), state.burn !== 'off' && !ui.noBurn ? {burn: true} : {});
      let good = await ask('main', body(), again);
      if (!good && slots.main.refused) { slots.main.refused = false; ui.noBurn = true; good = await ask('main', body(), again); }
      if (good && state.compare && slots.main.answer) {
        const w = C.compareWindow(slots.main.answer.window, state.compare);
        await ask('other', C.buildRequest({...state, lines: false, hist: false}, w, {bucket: slots.main.answer.bucket.seconds}), again);
      } else if (!state.compare && (slots.other.answer || slots.other.error)) { slots.other.answer = null; slots.other.error = null; paint(); }
      // The overview strip: the last 90 days in six-hour bars, read once per ledger build, after the rest (one read in flight).
      if (good && slots.over.answer?.asOf !== slots.main.answer.asOf && !slots.over.pending) ask('over', {schemaVersion: C.SCHEMA, last: OVERVIEW.last, bucket: OVERVIEW.bucket, mode: 'window', programs: 'all', groupBy: ['family'], measure: 'tokens', top: 12});
      return good;
    }
    function set(changes, reload = true) {
      Object.assign(state, changes); save();
      if (reload) return load();
      paint(); return Promise.resolve(true);
    }
    function setWindow(from, to) {
      const current = slots.main.answer?.window;
      if (current) ui.history.push(state.preset === 'custom' ? {preset: 'custom', custom: state.custom} : {preset: state.preset, custom: null});
      return set({preset: 'custom', custom: {from, to}});
    }
    function drill(row, dim = state.dim) {
      if (!row || row.tag === 'other') return null;
      const lined = slots.main.answer?.linesAvailable !== false;
      let next = C.NEXT[dim] || 'model';
      if (dim === 'program') {
        if (row.key.startsWith('lane:')) next = 'session';
        return set({programs: [{key: row.key, label: row.label}], dim: !lined && C.LINE_DIMENSIONS.includes(next) ? 'kind' : next, dim2: ''});
      }
      const filters = {...state.filters, [dim]: [{key: row.key, label: row.label + (row.detail && row.tag !== 'value' ? ' · ' + row.detail : '')}]};
      const free = d => !filters[d] && (lined || !C.LINE_DIMENSIONS.includes(d));
      for (let hop = 0; hop < 6 && !free(next); hop++) next = C.NEXT[next] || 'model';
      if (!free(next)) next = C.DIMENSIONS.map(d => d[0]).find(free) || dim;
      return set({filters, dim: next, dim2: ''});
    }

    // ---- the selector
    function paintBar() {
      const a = slots.main.answer, w = a?.window, box = root.bar; box.textContent = '';
      const presets = el('div', 'tk-group'); presets.setAttribute('role', 'group'); presets.setAttribute('aria-label', 'Time window');
      const weeks = (marks()?.claudeWeeks || []).map(week => ['week:' + week.account, 'Claude week · ' + week.account]);
      for (const [id, label] of [...C.PRESETS, ...weeks]) {
        const b = button('tk-chip', label, () => { ui.history = []; set({preset: id, custom: null}); }, id.startsWith('week:') ? 'Since this Claude login’s weekly reset' : 'Up to the ledger’s newest build');
        b.dataset.preset = id; b.setAttribute('aria-pressed', String(state.preset === id)); presets.append(b);
      }
      box.append(presets);
      if (w) {
        const span = w.to - w.from, nav = el('div', 'tk-group');
        nav.append(button('tk-chip', '‹', () => setWindow(w.from - span, w.to - span), 'The same span, earlier'),
          button('tk-chip', '›', () => setWindow(w.from + span, w.to + span), 'The same span, later'),
          button('tk-chip', '− zoom out', () => setWindow(w.from - span, w.to + span), 'Three times as wide, around the same middle'));
        if (ui.history.length) nav.append(button('tk-chip', '↶ back', () => { const last = ui.history.pop(); set(last); }, 'The window before the last zoom or shift'));
        box.append(nav);
        const exact = el('div', 'tk-group tk-exact'), local = e => { const d = new Date(e * 1000); return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16); };
        const from = el('input'), to = el('input');
        for (const [input, value, label] of [[from, w.from, 'Window start'], [to, w.to, 'Window end']]) { input.type = 'datetime-local'; input.value = local(value); input.setAttribute('aria-label', label); }
        const apply = () => { const f = new Date(from.value).getTime() / 1000, t = new Date(to.value).getTime() / 1000; if (f < t) setWindow(f, t); };
        from.addEventListener('change', apply); to.addEventListener('change', apply);
        exact.append(from, el('span', 'tk-dim', '→'), to, el('span', 'tk-dim', C.fmtDuration(span)));
        box.append(exact);
      }
      const mode = el('div', 'tk-group'); mode.setAttribute('role', 'group'); mode.setAttribute('aria-label', 'What a window counts');
      for (const [id, label, title] of [['window', 'In the window', 'The round trips that fall inside the window: adjacent windows add up, as the CLI counts'],
        ['pieces', 'Whole pieces', 'The work that touched the window, back to its own start: each line from its first round trip, unlined work by session; never a whole program']]) {
        const b = button('tk-chip', label, () => set({mode: id}), title); b.dataset.mode = id; b.setAttribute('aria-pressed', String(state.mode === id)); mode.append(b);
      }
      const bucket = el('select', 'tk-select'); bucket.setAttribute('aria-label', 'Bucket');
      for (const size of ['auto', ...C.BUCKETS]) { const o = el('option', null, size === 'auto' ? 'bucket: auto' + (a ? ' (' + C.fmtBucket(a.bucket.seconds) + ')' : '') : C.fmtBucket(size)); o.value = size; bucket.append(o); }
      bucket.value = String(state.bucket); bucket.addEventListener('change', () => set({bucket: bucket.value === 'auto' ? 'auto' : Number(bucket.value)}));
      box.append(mode, bucket);
    }
    // ---- the overview strip: ninety days at a glance, the window marked on it; drag across it (or click) to set the window
    function paintOver() {
      const o = slots.over.answer, a = slots.main.answer, box = root.over; box.hidden = !o;
      if (!o) return;
      if (!box.firstChild) {
        const canvas = el('canvas', 'tk-overcanvas'), brush = el('div', 'tk-brush'); brush.hidden = true; canvas.dataset.chart = 'overview';
        canvas.title = 'The last 90 days of the ledger, all programs. Drag across it to set the window; a click moves the window there.';
        box.append(canvas, brush);
        let down = null;
        const x = event => event.clientX - canvas.getBoundingClientRect().left;
        canvas.addEventListener('pointerdown', event => { down = x(event); try { canvas.setPointerCapture?.(event.pointerId); } catch (_) { /* still drags inside the canvas */ } });
        canvas.addEventListener('pointermove', event => { if (down === null) return; const p = x(event); brush.hidden = false; brush.style.left = Math.min(down, p) + 'px'; brush.style.width = Math.abs(p - down) + 'px'; });
        canvas.addEventListener('pointerup', event => {
          const geo = ui.geometry.over, start = down, p = x(event); down = null; brush.hidden = true;
          if (!geo || start === null) return;
          const t = px => geo.t0 + Math.max(0, Math.min(geo.n, Math.round(px / geo.bw))) * geo.size;
          if (Math.abs(p - start) >= 6) { const from = t(Math.min(start, p)), to = t(Math.max(start, p)); if (to > from) setWindow(from, to); return; }
          const w = slots.main.answer?.window; if (!w) return;
          const span = w.to - w.from, mid = geo.t0 + (p / geo.bw) * geo.size; setWindow(mid - span / 2, mid + span / 2);
        });
      }
      const canvas = box.firstChild, width = Math.max(320, box.clientWidth), height = 44, plot = height - 13, ctx = prep(canvas, width, height);
      const st = C.stack(o.series, 'tokens', state.noCache), n = o.bucket.count, bw = width / n, most = st.max || 1, t0 = o.bucket.t0, size = o.bucket.seconds;
      ctx.fillStyle = '#3d5a80';
      for (let i = 0; i < n; i++) if (st.totals[i] > 0) { const h = Math.max(1, (plot - 2) * st.totals[i] / most); ctx.fillRect(i * bw, plot - h, Math.max(bw - 0.4, 0.6), h); }
      ctx.fillStyle = DIM; ctx.textAlign = 'center'; ctx.font = '11px system-ui, sans-serif';
      for (const tick of C.timeTicks(t0, t0 + n * size, Math.max(3, Math.floor(width / 120)))) ctx.fillText(tick.label, Math.min(width - 18, Math.max(18, (tick.at - t0) / size * bw)), height - 6);
      if (a) {
        const x0 = Math.max(0, (a.window.from - t0) / size * bw), x1 = Math.min(width, (a.window.to - t0) / size * bw);
        ctx.fillStyle = 'rgba(90,169,255,.22)'; ctx.strokeStyle = '#5aa9ff'; ctx.lineWidth = 1;
        if (x1 > 0 && x0 < width) { ctx.fillRect(x0, 0, Math.max(3, x1 - x0), plot); ctx.strokeRect(x0 + 0.5, 0.5, Math.max(2, x1 - x0 - 1), plot - 1); }
      }
      ui.geometry.over = {bw, n, t0, size, width};
      canvas.setAttribute('aria-label', 'Overview: ' + n + ' buckets of ' + C.fmtBucket(size) + ' up to ' + C.fmtClock(o.window.to) + ', the window marked');
    }
    function paintSel() {
      const a = slots.main.answer, box = root.sel; box.textContent = '';
      const quick = el('div', 'tk-group'); quick.setAttribute('role', 'group'); quick.setAttribute('aria-label', 'Programs');
      for (const [id, label] of [['all', 'All programs'], ['quick', 'All quick'], ['full', 'All full']]) {
        const b = button('tk-chip', label, () => set({programs: id}), id === 'full' ? 'Full programs, with the quick ones that grew past both bounds (⇧)' : ''); b.dataset.programs = id;
        b.setAttribute('aria-pressed', String(state.programs === id)); quick.append(b);
      }
      box.append(quick);
      const chosen = Array.isArray(state.programs) ? state.programs : [];
      for (const p of chosen) {
        const chip = button('tk-chip tk-on', p.label + ' ✕', () => { const left = chosen.filter(x => x.key !== p.key); set({programs: left.length ? left : 'all'}); }, 'Remove ' + (p.key.startsWith('lane:') ? p.label : p.key));
        chip.dataset.program = p.key; box.append(chip);
      }
      const picker = el('details', 'tk-picker'), summary = el('summary', 'tk-chip', '＋ pick programs');
      picker.open = !!ui.pickerOpen; picker.addEventListener('toggle', () => { ui.pickerOpen = picker.open; });
      const search = el('input', 'tk-search'); search.type = 'search'; search.placeholder = 'title or handle…'; search.value = ui.picker; search.setAttribute('aria-label', 'Search programs');
      const list = el('div', 'tk-plist');
      const fill = () => {
        list.textContent = '';
        const q = ui.picker.trim().toLowerCase(), rows = (a?.programs || []).filter(p => !q || (p.label + ' ' + p.key).toLowerCase().includes(q));
        if (!rows.length) list.append(el('div', 'tk-dim', a ? 'No program in this window matches.' : 'Reading the ledger…'));
        for (const p of rows.slice(0, 80)) {
          const on = chosen.some(x => x.key === p.key), row = button('tk-prow' + (on ? ' tk-on' : ''), null, () => {
            const next = on ? chosen.filter(x => x.key !== p.key) : [...chosen, {key: p.key, label: p.label}];
            set({programs: next.length ? next : 'all'});
          });
          row.dataset.program = p.key;
          const shape = p.lane ? 'lane' : p.shape ? p.shape + (p.grown ? ' ⇧' : '') : '?';
          row.append(el('span', 'tk-pname', (on ? '✓ ' : '') + p.label), el('span', 'tk-badge tk-' + (p.lane ? 'lane' : p.shape || 'none'), shape),
            el('span', 'tk-num', C.fmtTokens(p.tokens)), el('span', 'tk-dim tk-num', p.lane ? '' : 'life ' + C.fmtTokens(p.life?.tokens)));
          row.title = (p.lane ? p.label : p.key) + ' · ' + C.fmtInt(p.trips) + ' round trips in the window' + (p.lane ? '' : ' · lifetime ' + C.fmtTokens(p.life?.tokens) + ' tokens since ' + C.fmtClock(p.life?.first) + ' (never added to a window)');
          list.append(row);
        }
        if (rows.length > 80) list.append(el('div', 'tk-dim', (rows.length - 80) + ' more: search to narrow.'));
      };
      search.addEventListener('input', () => { ui.picker = search.value; fill(); });
      fill(); picker.append(summary, search, list); box.append(picker);
      for (const [dim, values] of Object.entries(state.filters)) for (const v of values) {
        const chip = button('tk-chip tk-filter', dim + ': ' + v.label + ' ✕', () => { const filters = {...state.filters}; delete filters[dim]; set({filters}); }, 'Remove this filter');
        chip.dataset.filter = dim; box.append(chip);
      }
      if (chosen.length || Object.keys(state.filters).length) box.append(button('tk-chip', 'clear', () => set({programs: 'all', filters: {}, dim: 'program', dim2: ''}), 'All programs, no filters, split by program'));
    }
    function paintCtl() {
      const a = slots.main.answer, box = root.ctl; box.textContent = '';
      const measure = el('div', 'tk-group'); measure.setAttribute('role', 'group'); measure.setAttribute('aria-label', 'Measure');
      for (const [id, label, title] of [['tokens', 'Tokens', 'Every token class'], ['trips', 'Round trips', 'One model call each'],
        ['usd', 'API value', 'List-price value of the priced round trips: a proxy, not a bill'], ['points', 'Points', 'One subscription’s meter points (an estimate): pick the subscription']]) {
        const b = button('tk-chip', label, () => set({measure: id}), title); b.dataset.measure = id;
        b.setAttribute('aria-pressed', String(state.measure === id)); measure.append(b);
      }
      box.append(measure);
      if (state.measure === 'points') {
        const families = Object.keys(a?.rates || {}), pick = el('select', 'tk-select'); pick.setAttribute('aria-label', 'Subscription for points');
        for (const f of families.length ? families : [state.family]) { const o = el('option', null, C.familyName(f)); o.value = f; pick.append(o); }
        pick.value = state.family; pick.addEventListener('change', () => set({family: pick.value}));
        box.append(pick);
        if (a && !a.rates?.[state.family]) box.append(el('span', 'tk-warn', 'no rate for ' + C.familyName(state.family) + ' at this window’s end: nothing to show in points'));
      }
      const cache = el('label', 'tk-check'), cb = el('input'); cb.type = 'checkbox'; cb.checked = !!state.noCache; cb.disabled = state.measure !== 'tokens';
      cb.addEventListener('change', () => set({noCache: cb.checked}));
      cache.append(cb, doc.createTextNode(' without cache reads')); cache.title = 'Cache reads are most of the tokens; without them the other classes show';
      box.append(cache);
      const lined = a?.linesAvailable !== false;
      const dims = (value, label, onChange, none) => {
        const wrap = el('label', 'tk-pick', label + ' '), s = el('select', 'tk-select');
        if (none) { const o = el('option', null, '—'); o.value = ''; s.append(o); }
        for (const [id, name] of C.DIMENSIONS) { const o = el('option', null, name); o.value = id; o.disabled = !lined && C.LINE_DIMENSIONS.includes(id); s.append(o); }
        s.value = value; s.addEventListener('change', () => onChange(s.value)); wrap.append(s); return wrap;
      };
      box.append(dims(state.dim, 'Split by', v => set({dim: v, dim2: state.dim2 === v ? '' : state.dim2})), dims(state.dim2, 'then by', v => set({dim2: v === state.dim ? '' : v}), true));
      const compare = el('select', 'tk-select'); compare.setAttribute('aria-label', 'Compare with another window');
      for (const [id, label] of [['', 'compare: off'], ['previous', 'vs the period before'], ['day', 'vs a day earlier'], ['week', 'vs a week earlier']]) { const o = el('option', null, label); o.value = id; compare.append(o); }
      compare.value = state.compare; compare.addEventListener('change', () => set({compare: compare.value}));
      box.append(compare);
      for (const [key, label, title, reload] of [['inFlight', 'sessions in flight', 'A line over the timeline: sessions between their first and last round trip in each bucket', false],
        ['hist', 'histograms', 'Round trips by size and by the context they carried, sessions by tokens', true]]) {
        const l = el('label', 'tk-check'), c = el('input'); c.type = 'checkbox'; c.checked = !!state[key]; c.addEventListener('change', () => set({[key]: c.checked}, reload));
        l.append(c, doc.createTextNode(' ' + label)); l.title = title; box.append(l);
      }
      const files = el('div', 'tk-group tk-files');
      files.append(button('tk-chip', '⤓ PNG', () => snapshot(), 'The charts on screen, with the window, mode, bucket, selection and as-of written above them; the pivot, when there is one, with its key'),
        button('tk-chip', '⤓ CSV', () => files_('timeline'), 'Bucket × series, in the chosen measure'),
        button('tk-chip', '⤓ table', () => files_('breakdown'), 'The breakdown table as CSV'),
        button('tk-chip', '⤓ JSON', () => files_('json'), 'The request and the whole answer'));
      box.append(files);
    }
    // The status line: the ledger's edge and age and when its next build is due, the window, what the last look found, any
    // failure (the last good answer stays), then the refresh choice (a live host) and ↻. Its controls are made once, so a
    // repaint never closes an open list; its words are replaced only when they change.
    function paintStatus() {
      const s = slots.main, a = s.answer, box = root.status, t = now();
      if (!ui.status) {
        const words = el('span', 'tk-words'), parts = {words, said: ''};
        box.append(words);
        if (live) {
          parts.lamp = el('span', 'tk-live'); parts.lamp.setAttribute('aria-hidden', 'true');
          parts.pick = el('select', 'tk-select tk-follow'); parts.pick.setAttribute('aria-label', 'Refresh: how often this pane checks the ledger for a new build');
          for (const [id, label] of C.REFRESH) { const o = el('option', null, 'refresh: ' + label); o.value = id; parts.pick.append(o); }
          parts.pick.addEventListener('change', () => { state.refresh = C.refreshChoice(parts.pick.value); save(); paintStatus(); arm(); });
          box.append(parts.lamp, parts.pick);
        }
        parts.again = button('tk-chip tk-refresh', '↻', () => load('manual'));
        box.append(parts.again); ui.status = parts;
      }
      const parts = ui.status, on = following() && state.refresh !== 'off', said = [];
      box.dataset.state = s.pending ? 'loading' : s.error || follow.error ? 'error' : a ? 'ok' : 'empty';
      if (a) {
        const w = a.window;
        said.push(...C.ledgerWords(a, t, on), ['tk-dim', ' · ' + C.fmtClock(w.from) + ' → ' + C.fmtClock(w.to) + ' · ' + C.modeText(w.mode) + ' · ' + C.fmtBucket(a.bucket.seconds) + ' buckets'
          + (a.cacheHit ? ' · kept answer' : a.readSeconds !== undefined ? ' · read in ' + a.readSeconds + ' s' : '')]);
        if (follow.note) said.push(C.lookWords(follow.note));
      } else if (!s.error) said.push(['tk-dim', 'Reading the usage ledger…']);
      if (s.pending) said.push(['tk-busy', ' reading…']);
      if (s.error) said.push(['tk-error', a ? ' ⚠ No new reading: ' + s.error + '. Still showing the one from ' + C.fmtClock(a.asOf) + '.' : ' ⚠ ' + s.error]);
      else if (follow.error) said.push(['tk-error', ' ⚠ The ledger could not be checked at ' + C.fmtClock(follow.error.at, {date: false, seconds: true}) + ': ' + follow.error.text
        + (a ? '. Still showing the reading from ' + C.fmtClock(a.asOf) + '.' : '')]);
      if (slots.other.error && state.compare) said.push(['tk-error', ' ⚠ The compared window could not be read: ' + slots.other.error]);
      const text = JSON.stringify(said);
      if (text !== parts.said) { parts.said = text; parts.words.textContent = ''; for (const [cls, words] of said) parts.words.append(el('span', cls, words)); }
      box.classList.toggle('tk-fresh', !!follow.note?.news && t - follow.note.at < 8);      // a new build just read: the edge flashes once
      parts.again.title = 'Read again now' + (C.pace(a) ? ': a new build of the ledger lands about every ' + C.fmtPace(C.pace(a)) : '');
      if (parts.pick) {
        if (parts.pick.value !== state.refresh) parts.pick.value = state.refresh;
        parts.lamp.dataset.on = String(on);
        parts.lamp.title = parts.pick.title = C.refreshTitle(state.refresh, a) + (on && follow.next !== null ? ' Next check ≈ ' + C.fmtClock(follow.next, {date: false, seconds: true}) + '.' : '');
      }
      paintMeters();                                                // the pills' own lines: an old reading's age moves with the clock
    }

    // ---- totals
    function paintTotals() {
      const a = slots.main.answer, b = state.compare ? slots.other.answer : null, box = root.totals; box.textContent = '';
      if (!a) return;
      const t = a.totals, wt = a.windowTotals, pieces = a.window.mode === 'pieces';
      const card = (label, value, sub, cls) => { const c = el('div', 'tk-card' + (cls ? ' ' + cls : '')); c.append(el('div', 'tk-clabel', label), el('div', 'tk-cvalue', value)); if (sub) c.append(el('div', 'tk-csub', sub)); box.append(c); return c; };
      const delta = (mine, theirs) => (b && theirs > 0 ? ' · ' + (mine >= theirs ? '+' : '−') + Math.abs(100 * (mine - theirs) / theirs).toFixed(0) + '% vs ' + C.fmtTokens(theirs) : '');
      const share = pieces ? 'whole pieces: ' + C.fmtInt(a.before.trips) + ' before the window' : C.fmtShare(t.trips, wt.trips) + ' of the window’s ' + C.fmtInt(wt.trips);
      card('Round trips', C.fmtInt(t.trips), share + (b ? delta(t.trips, b.totals.trips) : '')).dataset.card = 'trips';
      const tok = card('Tokens', C.fmtTokens(t.tokens), (pieces ? C.fmtTokens(a.before.tokens) + ' before the window' : C.fmtShare(t.tokens, wt.tokens) + ' of the window’s ' + C.fmtTokens(wt.tokens)) + (b ? delta(t.tokens, b.totals.tokens) : ''));
      tok.dataset.card = 'tokens';
      const bar = el('div', 'tk-classbar');
      for (const [id, name] of C.CLASSES) if (t[id] > 0) { const part = el('span'); part.style.flex = String(t[id]); part.style.background = C.CLASS_COLORS[id]; part.title = name + ' ' + C.fmtTokens(t[id]) + ' (' + C.fmtShare(t[id], t.tokens) + ')'; bar.append(part); }
      tok.append(bar);
      for (const [id, name] of C.CLASSES) {
        const inOutput = id === 'reasoning' && t.reasoningInOutput > 0;
        const c = card(name, id === 'reasoning' && inOutput && !t.reasoning ? 'in output' : C.fmtTokens(t[id]),
          inOutput ? C.fmtInt(t.reasoningInOutput) + ' round trips count thinking in their output' : C.fmtShare(t[id], t.tokens) + ' of tokens');
        c.dataset.card = id; c.style.setProperty('--tk-mark', C.CLASS_COLORS[id]);
      }
      card('Sessions', C.fmtInt(t.sessions), C.fmtInt(t.toolCalls) + ' tool calls').dataset.card = 'sessions';
      card('Model time', C.fmtDuration(t.modelSeconds), 'summed over round trips' + (t.context ? ' · context ' + C.fmtTokens(t.context) + ' a trip' : '')).dataset.card = 'time';
      const cost = t.cost || {families: {}, total: {}};
      for (const [family, f] of Object.entries(cost.families)) {
        const value = f.points !== null && f.points !== undefined ? C.fmtPoints(f.points) : f.usd_without_points !== null && f.usd_without_points !== undefined ? C.fmtUsd(f.usd_without_points)
          : f.credits_without_points !== null && f.credits_without_points !== undefined ? f.credits_without_points.toFixed(1) + ' credits' : '?';
        const sub = C.fmtInt(f.calls) + ' round trips' + (f.points !== null && f.points !== undefined ? ' · estimate' : ' · no points: no rate') + (f.unpriced_calls ? ' · ' + C.fmtInt(f.unpriced_calls) + ' unpriced' : '');
        const c = card(C.familyName(family), value, sub, 'tk-family'); c.dataset.family = family;
      }
      const flags = [];
      if (t.unpriced) flags.push(C.fmtInt(t.unpriced) + ' unpriced');
      if (t.usageUnknown) flags.push(C.fmtInt(t.usageUnknown) + ' usage unknown');
      if (t.longTrips) flags.push('⚑ ' + C.fmtInt(t.longTrips) + ' over 15 min');
      if (t.filedByRecordedTime) flags.push(C.fmtInt(t.filedByRecordedTime) + ' filed by recorded time');
      if (t.filedAtEdge && !pieces) flags.push(C.fmtInt(t.filedAtEdge) + ' began outside the window');
      if (flags.length) card('Kept in view', flags[0], flags.slice(1).join(' · '), 'tk-flags').dataset.card = 'flags';
    }

    // ---- the timeline
    // `over` (the main timeline with its subscription burn; else null): the shade is drawn first, behind the grid and the
    // bars, over the plot only, and the strip under the baseline, above the time labels; the canvas grows by the strip.
    function drawTimeline(canvas, answer, colors, top, over = null) {
      const lanes = over ? over.lanes : [], laneH = lanes.length ? Math.max(2, Math.min(4, Math.floor(18 / lanes.length))) : 0, strip = lanes.length ? Math.min(18, lanes.length * laneH) + 3 : 0;
      const width = Math.max(320, canvas.parentElement.clientWidth), height = (width < 520 ? 190 : 250) + strip, ctx = prep(canvas, width, height);
      const m = {l: 54, r: 10, t: 12, b: 22 + strip}, st = C.stack(answer.series, state.measure, state.noCache), n = answer.bucket.count;
      const ticks = C.niceTicks(Math.max(top || 0, st.max)), peak = ticks[ticks.length - 1] || 1, bw = (width - m.l - m.r) / n, ph = height - m.t - m.b;
      const y = v => m.t + ph - (v / peak) * ph, t0 = answer.bucket.t0, size = answer.bucket.seconds, t1 = t0 + n * size;
      if (over) {
        const left = m.l, right = width - m.r, px = at => Math.max(left, Math.min(right, m.l + (at - t0) / size * bw));
        over.buckets.forEach((bucket, k) => {
          const x0 = px(bucket.from), x1 = px(bucket.to); if (!(x1 > x0)) return;
          const hot = over.hot[k];                                  // the pills over the line there: the three hottest, in the pills' order
          hot.forEach((h, row) => shade(ctx, x0, m.t + row * ph / hot.length, x1 - x0, ph / hot.length, over.colors[h.p], C.burnAlpha(h.j.lands, over.burn.over), h.j.approx || h.j.stale));
          lanes.forEach((p, lane) => {                              // too slow: one thin lane per pill, lit where the last day's pace lands under the line
            const j = over.judged[k][p];
            if (!j.cold?.cold || j.over || lane * laneH + laneH > 18) return;
            ctx.globalAlpha = C.burnColdAlpha(j.cold.lands, over.burn.cold); ctx.fillStyle = over.colors[p]; ctx.fillRect(x0, m.t + ph + 3 + lane * laneH, x1 - x0, Math.max(1, laneH - 1)); ctx.globalAlpha = 1;
          });
        });
      }
      ctx.strokeStyle = GRID; ctx.fillStyle = DIM; ctx.lineWidth = 1; ctx.textAlign = 'right';
      for (const v of ticks) { ctx.beginPath(); ctx.moveTo(m.l, y(v) + 0.5); ctx.lineTo(width - m.r, y(v) + 0.5); ctx.stroke(); ctx.fillText(C.fmtMeasure(v, state.measure), m.l - 6, y(v)); }
      const edge = (answer.window.from - t0) / size, gap = bw > 3 ? 1 : 0;
      for (const layer of st.layers) {
        ctx.fillStyle = colors.get(layer.series.key) || C.TAG_COLORS.other;
        for (let i = 0; i < n; i++) {
          const v = layer.values[i]; if (!(v > 0)) continue;
          ctx.globalAlpha = i + 1 <= edge ? 0.42 : 1;            // whole pieces: what came before the window is lighter
          const y1 = y(layer.base[i] + v), y0 = y(layer.base[i]);
          ctx.fillRect(m.l + i * bw, y1, Math.max(bw - gap, 0.6), Math.max(y0 - y1, 0.6));
        }
      }
      ctx.globalAlpha = 1;
      if (answer.window.mode === 'pieces' && edge > 0.5) {
        const x = m.l + edge * bw; ctx.strokeStyle = '#e6edf7'; ctx.setLineDash([4, 3]); ctx.beginPath(); ctx.moveTo(x, m.t); ctx.lineTo(x, m.t + ph); ctx.stroke(); ctx.setLineDash([]);
        ctx.fillStyle = INK; ctx.textAlign = 'left'; ctx.fillText('window →', x + 4, m.t + 6);
      }
      ctx.fillStyle = '#ffcf5c'; ctx.textAlign = 'center';
      for (const [bucket] of answer.flags || []) ctx.fillText('⚑', m.l + (bucket + 0.5) * bw, Math.max(m.t + 5, y(st.totals[bucket]) - 7));
      if (state.inFlight && answer.inFlight?.length) {
        const most = Math.max(1, ...answer.inFlight); ctx.strokeStyle = '#e6edf7'; ctx.lineWidth = 1.2; ctx.beginPath();
        answer.inFlight.forEach((v, i) => { const px = m.l + (i + 0.5) * bw, py = m.t + ph - (v / most) * ph * 0.92; if (i) ctx.lineTo(px, py); else ctx.moveTo(px, py); });
        ctx.stroke(); ctx.fillStyle = INK; ctx.textAlign = 'right'; ctx.fillText('in flight: up to ' + most, width - m.r - 2, m.t + 6);
      }
      ctx.fillStyle = DIM; ctx.textAlign = 'center';
      for (const tick of C.timeTicks(t0, t1, Math.max(3, Math.floor(width / 110)))) ctx.fillText(tick.label, Math.min(width - m.r - 16, Math.max(m.l + 14, m.l + (tick.at - t0) / size * bw)), height - 11);
      canvas.setAttribute('aria-label', 'Timeline of ' + C.measureName(state.measure, state.noCache, state.family) + ': ' + n + ' buckets of ' + C.fmtBucket(size) + ', peak ' + C.fmtMeasure(st.max, state.measure)
        + (over ? '; behind the bars, shading where a subscription burns past its pace (' + C.fmtBurn(over.plan.size) + ' buckets)' + (lanes.length ? '; under the axis, a strip where one is left unused' : '') : ''));
      return {m, bw, gap, n, width, height, ph, t0, size, stack: st, peak, strip, laneH};
    }
    // One band of the shade: the subscription's colour at the ramp's strength; hatched where the number is an estimate
    // (over half of the burn provisional, or a meter not read near that moment).
    function shade(ctx, x, y, w, h, color, alpha, hatched) {
      ctx.save(); ctx.beginPath(); ctx.rect(x, y, w, h); ctx.clip();
      ctx.globalAlpha = hatched ? alpha * 0.45 : alpha; ctx.fillStyle = color; ctx.fillRect(x, y, w, h);
      if (hatched) { ctx.globalAlpha = Math.min(0.75, alpha * 1.7); ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.beginPath(); for (let d = -h; d < w + h; d += 6) { ctx.moveTo(x + d, y + h); ctx.lineTo(x + d + h, y); } ctx.stroke(); }
      ctx.restore();
    }
    // ---- subscription burn: the ribbon's pills, the shade behind the bars, the strip under the axis
    // Everything the overlay draws for one answer and one granularity, judged once (tokens-core.js pillJudge): per burn
    // bucket every pill's number, the pills over the line there (not muted, the BURN_BANDS hottest, in the pills' order), each pill's
    // number for the whole view (rest), and the pills that are cold anywhere in the view (the strip's lanes). null: off, or
    // an answer without burn.
    function burnModel(a) {
      const plan = C.burnPlan(state.burn, a), key = state.burn + '|' + state.burnMuted.join(',');
      if (ui.burn && ui.burn.answer === a && ui.burn.key === key) return ui.burn.model;
      let model = null;
      if (plan.size) {
        const burn = a.burn, index = C.burnIndex(burn), muted = new Set(state.burnMuted), view = [burn.t0 + burn.lead * burn.cell, a.window.to];
        const buckets = C.burnBuckets(burn, plan.size, a.bucket.t0, a.window.to), judged = buckets.map(b => index.pills.map(e => C.pillJudge(index, e, b.from, b.to)));
        // the three hottest, then in the pills' own order: a subscription keeps its place from one column to the next, so its
        // shade runs on as one ribbon instead of changing rows with every bucket
        const hot = judged.map(row => row.map((j, p) => ({j, p})).filter(x => x.j.over && !muted.has(index.pills[x.p].pill.key)).sort((x, y) => y.j.lands - x.j.lands).slice(0, C.BURN_BANDS).sort((x, y) => x.p - y.p));
        const lanes = index.pills.map((e, p) => p).filter(p => !muted.has(index.pills[p].pill.key) && judged.some(row => row[p].cold?.cold && !row[p].over));
        model = {plan, burn, index, buckets, judged, hot, lanes, view, muted, colors: index.pills.map(e => C.burnColor(e.pill, burn.pills)), rest: index.pills.map(e => C.pillJudge(index, e, view[0], view[1]))};
      }
      ui.burn = {answer: a, key, model, plan};
      return model;
    }
    // The ribbon: the granularity, one pill per subscription with the line of its meter under it, an ⓘ. Made again with
    // the timeline; a hover only relights the pills. A pill and its line are one cell as wide as the wider of the two, the
    // pill stretched to it: a short pill widens to its line, so a line never runs under the next pill.
    function paintRibbon(box, a) {
      const model = burnModel(a), plan = ui.burn.plan; box.textContent = ''; ui.lit = null;
      const pick = el('select', 'tk-select tk-burnpick'); pick.setAttribute('aria-label', 'Subscription burn: the stretch each pace is judged on');
      for (const [id, label] of C.BURN) {
        const o = el('option', null, id === 'auto' ? 'burn: auto' + (plan.auto ? ' (' + C.fmtBurn(plan.auto) + ')' : '') : id === 'off' ? 'burn: off' : label); o.value = id;
        if (plan.refused[id]) { o.disabled = true; o.title = plan.refused[id]; }
        pick.append(o);
      }
      pick.value = state.burn;
      pick.title = 'Subscription burn. Each stretch of this length is judged on its own: where would the subscription’s window land if that pace kept up to its reset? Another length asks the server nothing.';
      // off → on needs the burn from the server; any other change is arithmetic on what is here
      pick.addEventListener('change', () => { const next = C.burnChoice(pick.value), ask_ = next !== 'off' && !a.burn && !ui.noBurn; set({burn: next}, ask_); });
      box.append(pick);
      if (!model) {
        const why = state.burn === 'off' ? '' : ui.noBurn ? 'Subscription burn needs the pane server restarted once (it does not send it yet).' : a.burn ? '' : 'This answer carries no subscription burn.';
        if (why) box.append(el('span', 'tk-burnnote', why));
        box.dataset.state = state.burn === 'off' ? 'off' : 'none';
        return;
      }
      box.dataset.state = 'on';
      const pills = el('span', 'tk-pills'); pills.setAttribute('role', 'group'); pills.setAttribute('aria-label', 'Subscriptions: where each one’s window lands at this view’s pace');
      model.index.pills.forEach((entry, p) => {
        const pill = entry.pill, b = el('button', 'tk-pill'); b.type = 'button'; b.dataset.pill = pill.key; b.style.setProperty('--pill', model.colors[p]);
        b.append(el('span', 'tk-dot'), el('span', 'tk-pname', pill.name), el('span', 'tk-pnum'), el('span', 'tk-pmark'));
        b.title = C.pillTitle(model.index, entry, model.view[0], model.view[1]);
        b.addEventListener('click', () => { const muted = new Set(state.burnMuted); if (muted.has(pill.key)) muted.delete(pill.key); else muted.add(pill.key); set({burnMuted: [...muted]}, false); });
        const cell = el('span', 'tk-pcell'), line = el('span', 'tk-pstat'); line.dataset.pill = pill.key;
        cell.append(b, line); pills.append(cell);
      });
      box.append(pills);
      const info = el('span', 'tk-burninfo', 'ⓘ'); info.tabIndex = 0; info.setAttribute('role', 'note'); info.title = C.burnAbout(model.burn).join('\n\n'); box.append(info);
      if (plan.fallback) box.append(el('span', 'tk-burnnote', plan.refused[state.burn] + ': showing ' + C.fmtBurn(plan.size) + '.'));
      lightPills(); paintMeters();
    }
    // The line under each pill: the subscription's meter itself, now (tokens-core.js meterWords: what is used of the window
    // that binds and when it resets, in Eastern time; what a cash balance has left; or that there is no meter reading).
    // It is the meter at the ledger's edge (the answer's pill.now), so it is the same in every view, at every granularity
    // and under the pointer, where the pill's own number is not. Only an old reading's age moves, with the clock: the
    // status line's own repaint (paintStatus) writes it again, and a line is touched only when its words change.
    function paintMeters() {
      const model = ui.burn?.model, ribbon = root.timeline.querySelector('.tk-burn');
      if (!model || !ribbon) return;
      const t = now(), edge = ui.burn.answer.asOf;
      ribbon.querySelectorAll('.tk-pstat').forEach((line, p) => {
        const entry = model.index.pills[p]; if (!entry) return;
        const words = C.meterWords(model.burn, entry.pill, t, edge);
        if (line.textContent !== words.text || line.dataset.state !== words.state) {
          line.textContent = ''; line.dataset.state = words.state;
          for (const [cls, text] of words.parts) line.append(el('span', cls, text));
        }
        if (line.title !== words.title) line.title = words.title;
      });
    }
    // The pills for the pointer's bucket (ui.hover on the main timeline), or at rest: each pill's number there, filled with
    // its colour where it is over the line (the shade's colour), outlined where it burns, dotted where it is being left
    // unused, dimmer where it does nothing. A muted pill stays hollow and still answers.
    function lightPills() {
      const model = ui.burn?.model, ribbon = root.timeline.querySelector('.tk-burn');
      if (!model || !ribbon) return;
      const h = ui.hover, k = h && h.slot === 'main' && h.answer === ui.burn.answer ? model.buckets.findIndex(b => h.at >= b.from && h.at < b.to) : -1;
      if (ui.lit === k) return;
      ui.lit = k; ribbon.dataset.bucket = k < 0 ? '' : String(k);
      ribbon.querySelectorAll('.tk-pill').forEach((b, p) => {
        const entry = model.index.pills[p], j = k < 0 ? model.rest[p] : model.judged[k][p], words = C.pillWords(j), muted = model.muted.has(entry.pill.key);
        b.children[2].textContent = words.text; b.children[3].textContent = words.mark;
        const quiet = !words.text && !words.mark;
        b.className = 'tk-pill' + (muted ? ' tk-muted' : '') + (entry.pill.noMeter ? ' tk-nometer' : '') + (j.stale ? ' tk-stale' : '')
          + (k < 0 ? (quiet ? ' tk-quiet' : '') : j.over ? ' tk-lit' : j.burning ? ' tk-on' : j.cold?.cold ? ' tk-coldnow' : ' tk-off');
        b.dataset.state = k < 0 ? (j.over ? 'over' : j.cold?.cold ? 'cold' : quiet ? 'quiet' : 'rest') : j.over ? 'lit' : j.burning ? 'on' : j.cold?.cold ? 'cold' : 'off';
        b.setAttribute('aria-pressed', String(!muted));
      });
    }
    // The pop-up of one bar. Its top half is the bar itself: every colour, largest first. Its bottom half follows the colour
    // under the pointer (layer: that colour's place in the stack, or -1): that colour of that bar by the second dimension,
    // largest first, in the timeline's own measure (tokens-core.js segmentRows, from the answer's pivot.split). With no
    // second dimension, or no colour under the pointer (between two bars, above the stack, a sliver too thin to point at),
    // it is the bucket's sessions with the most tokens, as before.
    const splits = new WeakMap(), splitOf = answer => { if (!splits.has(answer)) splits.set(answer, C.splitIndex(answer)); return splits.get(answer); };
    function bucketTip(answer, geo, colors, i, layer = -1) {
      const at = geo.t0 + i * geo.size, box = el('div');
      box.append(el('div', 'tk-tiphead', C.fmtClock(at) + ' – ' + C.fmtClock(at + geo.size, {date: false}) + ' · ' + C.fmtMeasure(geo.stack.totals[i], state.measure)));
      const layers = geo.stack.layers.map(l => [l.series, l.values[i]]).filter(([, v]) => v > 0).sort((p, q) => q[1] - p[1]);
      for (const [series, value] of layers.slice(0, 8)) { const row = el('div', 'tk-tiprow'), dot = el('span', 'tk-dot'); dot.style.background = colors.get(series.key); row.append(dot, el('span', null, series.label + (series.tag !== 'value' && series.detail ? ' · ' + series.detail : '')), el('span', 'tk-num', C.fmtMeasure(value, state.measure))); box.append(row); }
      if (layers.length > 8) box.append(el('div', 'tk-dim', (layers.length - 8) + ' more'));
      const index = splitOf(answer), segment = layer >= 0 ? geo.stack.layers[layer] : null, by = answer.pivot ? dimName(answer.pivot.dimension) : '';
      const split = segment && C.segmentRows(answer, index, segment.series.key, i, state.measure, state.noCache);
      if (split) {
        const series = segment.series, head = el('div', 'tk-tipsub tk-tipseg'), dot = el('span', 'tk-dot'); dot.style.background = colors.get(series.key);
        head.dataset.series = series.key;
        head.append(dot, el('span', 'tk-tipname', series.label + (series.tag !== 'value' && series.detail ? ' · ' + series.detail : '') + ' · by ' + by), el('span', 'tk-num', C.fmtMeasure(split.total, state.measure)));
        box.append(head);
        for (const r of split.rows.slice(0, 8)) {
          const row = el('div', 'tk-tiprow tk-tippart' + (r.tag !== 'value' ? ' tk-special' : '')); row.dataset.key = r.key;
          row.append(el('span', 'tk-tipname', r.label + (r.tag !== 'value' && r.detail ? ' · ' + r.detail : '')), el('span', 'tk-num', C.fmtMeasure(r.value, state.measure)), el('span', 'tk-num tk-share', C.fmtShare(r.value, split.total)));
          box.append(row);
        }
        if (split.rows.length > 8) box.append(el('div', 'tk-tiprow tk-dim', (split.rows.length - 8) + ' more · ' + C.fmtMeasure(split.rows.slice(8).reduce((sum, r) => sum + r.value, 0), state.measure)));
      } else {
        const peaks = answer.peaks?.[i] || [];
        if (peaks.length) box.append(el('div', 'tk-tipsub', 'Most tokens in this bucket'));
        for (const [index_, tokens] of peaks) { const s = answer.peakSessions[index_]; box.append(el('div', 'tk-tiprow tk-dim', C.fmtTokens(tokens) + ' · ' + s.title + ' (' + [s.kind, s.component, s.model].filter(Boolean).join(' · ') + ')')); }
        if (index) box.append(el('div', 'tk-dim tk-tiphint', 'Point at a colour of the bar for its split by ' + by + '.'));
        else if (answer.pivot?.splitNote) box.append(el('div', 'tk-dim tk-tiphint', 'No split by ' + by + ' here: ' + answer.pivot.splitNote + '.'));
      }
      const flagged = (answer.flags || []).find(f => f[0] === i);
      if (flagged) box.append(el('div', 'tk-warn', '⚑ ' + flagged[1] + ' round trip' + (flagged[1] === 1 ? '' : 's') + ' over 15 minutes started here'));
      return box;
    }
    // Under the pointer and to its right; where that would run off what is on screen (a band a few hundred pixels tall), as
    // far up as it must go, and to the pointer's left when the right has no room, so it never covers the bar pointed at.
    // Never over the ribbon of subscription pills (they are the burn's own pop-up): its top stays under the ribbon's bottom
    // edge, and where a short band then leaves it no room it is cut at the band's edge.
    function placeTip(at) {
      const bounds = host.getBoundingClientRect(), x = at.clientX - bounds.left, y = at.clientY - bounds.top, wide = tip.offsetWidth;
      const ribbon = root.timeline.querySelector('.tk-burn'), under = ribbon && ribbon.getClientRects().length ? ribbon.getBoundingClientRect().bottom - bounds.top + 2 : 4;
      tip.style.maxHeight = '';
      tip.style.left = (x + 14 + wide <= bounds.width - 6 ? x + 14 : Math.max(4, Math.min(x - 14 - wide, bounds.width - wide - 6))) + 'px';
      const top = Math.max(4, 4 - bounds.top, under, Math.min(y + 16, win.innerHeight - bounds.top - tip.offsetHeight - 4));
      tip.style.top = top + host.scrollTop + 'px';
      if (top + tip.offsetHeight > win.innerHeight - bounds.top - 4) tip.style.maxHeight = Math.max(40, win.innerHeight - bounds.top - 4 - top) + 'px';
    }
    function showTip(content, at) { tip.textContent = ''; tip.append(content); tip.hidden = false; placeTip(at); }
    const hideTip = () => { tip.hidden = true; };
    // ---- the pointer on a timeline
    // The one hit-test: the bucket under the pointer and, when it is on a colour of that bar, the colour's layer in the
    // stack. i is -1 beside the chart; layer is -1 for the bar as a whole (between two bars, above the stack, or on a
    // sliver under THIN pixels). null when that timeline is not drawn.
    function pointAt(slotName, clientX, clientY) {
      const geo = ui.geometry[slotName], canvas = host.querySelector('canvas[data-chart="timeline-' + slotName + '"]');
      if (!geo || !canvas || !slots[slotName].answer) return null;
      const r = canvas.getBoundingClientRect(), x = clientX - r.left, y = clientY - r.top, i = Math.floor((x - geo.m.l) / geo.bw);
      if (i < 0 || i >= geo.n) return {slot: slotName, geo, x, y, i: -1, layer: -1, clientX, clientY};
      const onBar = x - geo.m.l - i * geo.bw <= Math.max(geo.bw - geo.gap, 0.6), height = (geo.m.t + geo.ph - y) / geo.ph * geo.peak;
      return {slot: slotName, geo, x, y, i, layer: onBar ? C.hitStack(geo.stack, i, height, THIN / geo.ph * geo.peak) : -1, clientX, clientY};
    }
    // The one place that knows where the pointer is on a timeline: ui.hover = {slot, i, layer, key (the series under it,
    // or null), clientX, clientY, answer, at (the moment under it)}, or null off the bars. The pop-up is drawn from it, the
    // subscription pills are lit from it (lightPills), and whatever else follows the pointer reads it here. The same bar
    // and colour only moves the pop-up; anything else draws it again.
    function hover(point) {
      const before = ui.hover, answer = point && point.i >= 0 ? slots[point.slot].answer : null;
      if (!answer) { ui.hover = null; hideTip(); lightPills(); return; }
      const key = point.layer >= 0 ? point.geo.stack.layers[point.layer].series.key : null;
      ui.hover = {slot: point.slot, i: point.i, layer: point.layer, key, clientX: point.clientX, clientY: point.clientY, answer,
        at: point.geo.t0 + (point.x - point.geo.m.l) / point.geo.bw * point.geo.size};      // the moment under the pointer
      lightPills();                                               // the subscription pills follow the pointer's bucket
      if (before && !tip.hidden && before.answer === answer && before.slot === point.slot && before.i === point.i && before.layer === point.layer) placeTip(point);
      else showTip(bucketTip(answer, point.geo, ui.colors[point.slot], point.i, point.layer), point);
    }
    // After a repaint: the pop-up of the bar still under the pointer is drawn again from the new answer; any other is put away.
    function rehover() { if (ui.hover) hover(pointAt(ui.hover.slot, ui.hover.clientX, ui.hover.clientY)); else { hideTip(); lightPills(); } }
    function wireTimeline(canvas, brush, slotName) {
      let down = null;
      const at = event => pointAt(slotName, event.clientX, event.clientY);
      canvas.addEventListener('pointermove', event => {
        const p = at(event); if (!p) return;
        if (down !== null) { const a = Math.min(down, p.x), b = Math.max(down, p.x); brush.hidden = false; brush.style.left = a + 'px'; brush.style.width = (b - a) + 'px'; return; }
        hover(p);
      });
      canvas.addEventListener('pointerleave', () => { hover(null); });
      canvas.addEventListener('pointerdown', event => { const p = at(event); if (p && slotName === 'main') { down = p.x; try { canvas.setPointerCapture?.(event.pointerId); } catch (_) { /* a pointer that cannot be captured still drags inside the canvas */ } } });
      canvas.addEventListener('pointerup', event => {
        const p = at(event), start = down; down = null; brush.hidden = true;
        if (!p || start === null || Math.abs(p.x - start) < 8) return;
        const geo = p.geo, t = x => geo.t0 + Math.max(0, Math.min(geo.n, Math.round((x - geo.m.l) / geo.bw))) * geo.size;
        const from = t(Math.min(start, p.x)), to = t(Math.max(start, p.x));
        if (to - from >= 60) setWindow(from, to);
      });
    }
    function paintTimeline() {
      const a = slots.main.answer, b = state.compare ? slots.other.answer : null, box = root.timeline;
      if (!a) { box.textContent = ''; return; }
      if (!box.firstChild) {
        const ribbon = el('div', 'tk-burn'); ribbon.setAttribute('role', 'group'); ribbon.setAttribute('aria-label', 'Subscription burn');
        box.append(el('h2', 'tk-h', ''), ribbon);
        for (const name of ['main', 'other']) {
          const wrap = el('div', 'tk-chart'), canvas = el('canvas', 'tk-canvas'), brush = el('div', 'tk-brush'); brush.hidden = true;
          canvas.dataset.chart = 'timeline-' + name; wrap.dataset.slot = name; wrap.append(el('div', 'tk-chartlabel'), canvas, brush); box.append(wrap); wireTimeline(canvas, brush, name);
        }
        box.append(el('div', 'tk-legend'));
      }
      const [title, ribbon, mainWrap, otherWrap, legend] = box.children;
      title.textContent = 'Timeline · ' + C.measureName(state.measure, state.noCache, state.family) + ' by ' + dimName(state.dim) + ' · drag across it to zoom';
      ui.colors = {main: C.colorMap(a.series), other: null};
      const peakOf = answer => C.stack(answer.series, state.measure, state.noCache).max, top = b ? Math.max(peakOf(a), peakOf(b)) : 0;
      mainWrap.firstChild.textContent = b ? 'This window: ' + C.fmtClock(a.window.from) + ' → ' + C.fmtClock(a.window.to) : '';
      paintRibbon(ribbon, a);
      // beside the heading, the ribbon's key: a pill's number and the line under it are two things, each said once
      if (ui.burn.model) title.append(el('span', 'tk-burnkey', C.BURN_KEY));
      ui.geometry.main = drawTimeline(mainWrap.children[1], a, ui.colors.main, top, burnModel(a));
      otherWrap.hidden = !b;
      if (b) {
        ui.colors.other = new Map(b.series.map((s, i) => [s.key, ui.colors.main.get(s.key) || C.colorOf(s, a.series.length + i)]));
        otherWrap.firstChild.textContent = 'Compared: ' + C.fmtClock(b.window.from) + ' → ' + C.fmtClock(b.window.to) + ' · ' + C.fmtMeasure(C.rowValue(b.totals, state.measure, state.noCache, state.family), state.measure);
        ui.geometry.other = drawTimeline(otherWrap.children[1], b, ui.colors.other, top);
      }
      legend.textContent = '';
      for (const s of a.series) { const item = el('span', 'tk-litem' + (s.tag !== 'value' ? ' tk-special' : '')), dot = el('span', 'tk-dot'); dot.style.background = ui.colors.main.get(s.key); item.append(dot, doc.createTextNode(s.label + (s.tag !== 'value' && s.detail ? ' · ' + s.detail : ''))); item.title = s.detail || s.label; legend.append(item); }
    }
    const dimName = id => (C.DIMENSIONS.find(d => d[0] === id) || [id, id])[1].toLowerCase();

    // ---- the breakdown
    function sortedRows(a) {
      const value = r => C.rowValue(r, state.measure, state.noCache, state.family);
      const get = {value, label: r => r.label.toLowerCase(), trips: r => r.trips, tokens: r => r.tokens, cacheRead: r => r.cacheRead, fresh: r => r.fresh,
        cacheWrite: r => r.cacheWrite, output: r => r.output, reasoning: r => r.reasoning, usd: r => r.usd || 0, sessions: r => r.sessions}[ui.sort.col] || value;
      return a.rows.slice().sort((p, q) => { const x = get(p), y = get(q); return (x < y ? -1 : x > y ? 1 : 0) * ui.sort.dir; });
    }
    function drawBars(canvas, a, rows, colors, other) {
      const shown = rows.slice(0, 14), width = Math.max(320, canvas.parentElement.clientWidth), rowH = 20, height = shown.length * rowH + 8, ctx = prep(canvas, width, height);
      const labelW = Math.min(280, Math.round(width * 0.34)), valueW = 74, plot = width - labelW - valueW - 8;
      const value = r => C.rowValue(r, state.measure, state.noCache, state.family), most = Math.max(1e-9, ...shown.map(value), ...(other ? shown.map(r => value(other.get(r.key) || {tokens: 0, tokensNoCache: 0, trips: 0})) : []));
      shown.forEach((r, i) => {
        const y = 4 + i * rowH, v = value(r);
        ctx.fillStyle = r.tag === 'value' ? INK : '#e9b0a8'; ctx.textAlign = 'right'; ctx.fillText(clip(ctx, r.label + (r.tag !== 'value' && r.detail ? ' · ' + r.detail : ''), labelW - 8), labelW - 4, y + rowH / 2);
        let x = labelW;
        const h = other ? rowH - 9 : rowH - 5;
        if (state.measure === 'tokens') {
          for (const [id] of C.CLASSES) { if (id === 'cacheRead' && state.noCache) continue; const w = plot * (r[id] || 0) / most; ctx.fillStyle = C.CLASS_COLORS[id]; ctx.fillRect(x, y + 2, w, h); x += w; }
        } else { ctx.fillStyle = colors.get(r.key) || C.TAG_COLORS[r.tag] || C.PALETTE[i % C.PALETTE.length]; ctx.fillRect(x, y + 2, plot * v / most, h); }
        if (other) { const o = other.get(r.key); ctx.fillStyle = '#5b6678'; ctx.fillRect(labelW, y + rowH - 6, plot * (o ? value(o) : 0) / most, 3); }
        ctx.fillStyle = INK; ctx.textAlign = 'left'; ctx.fillText(C.fmtMeasure(v, state.measure), labelW + plot + 6, y + rowH / 2);
      });
      canvas.setAttribute('aria-label', 'Breakdown by ' + dimName(state.dim) + ': ' + shown.length + ' bars');
    }
    function paintBreakdown() {
      const a = slots.main.answer, b = state.compare ? slots.other.answer : null, box = root.breakdown; box.textContent = '';
      if (!a) return;
      const rows = sortedRows(a), other = b ? new Map(b.rows.map(r => [r.key, r])) : null, total = a.totals;
      box.append(el('h2', 'tk-h', 'By ' + dimName(a.groupBy[0]) + ' · ' + C.fmtInt(a.rows.length) + ' rows' + (a.rowsFolded ? ' (' + C.fmtInt(a.rowsFolded) + ' folded into other)' : '') + ' · click a row to look inside it'));
      if (a.unavailable?.length) box.append(el('div', 'tk-warn', 'Not available on this ledger: ' + a.unavailable.join(', ') + ' (' + (a.linesNote || 'no line labels') + ').'));
      const wrap = el('div', 'tk-chart'), canvas = el('canvas', 'tk-canvas'); canvas.dataset.chart = 'bars'; wrap.append(canvas); box.append(wrap);
      if (state.measure === 'tokens') { const key = el('div', 'tk-legend'); for (const [id, name] of C.CLASSES) { if (id === 'cacheRead' && state.noCache) continue; const item = el('span', 'tk-litem'), dot = el('span', 'tk-dot'); dot.style.background = C.CLASS_COLORS[id]; item.append(dot, doc.createTextNode(name)); key.append(item); } box.append(key); }
      drawBars(canvas, a, rows, ui.colors?.main || new Map(), other);
      const families = Object.keys(total.cost?.families || {}), pieces = a.window.mode === 'pieces';
      const cols = [['label', C.DIMENSIONS.find(d => d[0] === a.groupBy[0])[1]], ['trips', 'Round trips'], ['tokens', 'Tokens'], ['value', 'Share'], ['cacheRead', 'Cache read'], ['fresh', 'Fresh'],
        ['cacheWrite', 'Cache write'], ['output', 'Output'], ['reasoning', 'Reasoning'], ['sessions', 'Sessions'], ['usd', 'API value'], ...families.map(f => ['f:' + f, C.familyName(f)]),
        ...(pieces ? [['before', 'Before window']] : []), ...(b ? [['other', 'Compared'], ['delta', 'Δ']] : [])];
      const scroller = el('div', 'tk-scroll'), table = el('table', 'tk-table'), head = el('tr');
      for (const [id, label] of cols) {
        const th = el('th', null, label + (ui.sort.col === id ? (ui.sort.dir < 0 ? ' ▾' : ' ▴') : ''));
        if (id === 'reasoning') th.title = 'Reasoning tokens reported apart from output. “in output”: these round trips count their thinking inside output (Claude). A + after a figure: some of the row’s round trips do.';
        if (id === 'usd') th.title = 'API list-price value of the priced round trips: a proxy, not a bill';
        if (id.startsWith('f:')) th.title = 'Estimated meter points of this subscription; dollars or credits where it has no rate';
        if (!id.startsWith('f:') && !['before', 'other', 'delta'].includes(id)) { th.classList.add('tk-sortable'); th.addEventListener('click', () => { ui.sort = {col: id, dir: ui.sort.col === id ? -ui.sort.dir : (id === 'label' ? 1 : -1)}; paintBreakdown(); }); }
        head.append(th);
      }
      table.append(head);
      const whole = C.rowValue(total, state.measure, state.noCache, state.family);
      const cells = (r, isTotal) => cols.map(([id]) => {
        if (id === 'label') return null;
        if (id === 'value') return C.fmtShare(C.rowValue(r, state.measure, state.noCache, state.family), whole);
        if (id === 'trips' || id === 'sessions') return C.fmtInt(r[id]);
        if (id === 'usd') return r.usd === null || r.usd === undefined ? '—' : C.fmtUsd(r.usd);
        if (id === 'reasoning') return r.reasoningInOutput && !r.reasoning ? 'in output' : C.fmtTokens(r.reasoning) + (r.reasoningInOutput ? ' +' : '');
        if (id === 'before') return r.before ? C.fmtTokens(r.before.tokens) : isTotal ? C.fmtTokens(a.before?.tokens) : '—';
        if (id === 'other') { const o = isTotal ? b.totals : other.get(r.key); return o ? C.fmtMeasure(C.rowValue(o, state.measure, state.noCache, state.family), state.measure) : '—'; }
        if (id === 'delta') { const o = isTotal ? b.totals : other.get(r.key), mine = C.rowValue(r, state.measure, state.noCache, state.family), theirs = o ? C.rowValue(o, state.measure, state.noCache, state.family) : 0; return theirs > 0 ? (mine >= theirs ? '+' : '−') + Math.abs(100 * (mine - theirs) / theirs).toFixed(0) + '%' : mine > 0 ? 'new' : '—'; }
        if (id.startsWith('f:')) { const f = r.cost?.families?.[id.slice(2)]; if (!f) return ''; return f.points !== null && f.points !== undefined ? C.fmtPoints(f.points) : f.usd_without_points !== null && f.usd_without_points !== undefined ? C.fmtUsd(f.usd_without_points) : f.credits_without_points !== null && f.credits_without_points !== undefined ? f.credits_without_points.toFixed(1) + ' cr' : '?'; }
        return C.fmtTokens(r[id]);
      });
      for (const r of rows) {
        const tr = el('tr', 'tk-row tk-tag-' + r.tag); tr.dataset.key = r.key;
        const name = el('td', 'tk-name'), dot = el('span', 'tk-dot'); dot.style.background = ui.colors?.main.get(r.key) || C.TAG_COLORS[r.tag] || 'transparent';
        name.append(dot, el('span', 'tk-rlabel', r.label + (r.grown ? ' ⇧' : '')));
        if (r.detail) name.append(el('span', 'tk-rdetail', r.detail));
        name.title = [r.label, r.detail, r.tag === 'missing' ? 'kept as its own row: the ledger cannot place it' : null].filter(Boolean).join(' · ');
        tr.append(name);
        for (const text of cells(r, false).slice(1)) tr.append(el('td', 'tk-num', text));
        if (r.tag !== 'other') { tr.classList.add('tk-click'); tr.addEventListener('click', () => drill(r)); }
        table.append(tr);
      }
      const sum = el('tr', 'tk-total'); sum.append(el('td', 'tk-name', 'Total of this selection'));
      for (const text of cells(total, true).slice(1)) sum.append(el('td', 'tk-num', text));
      table.append(sum); scroller.append(table); box.append(scroller);
      if (a.pivot) box.append(pivotTable(a));
    }
    // The pivot's own numbers, made once for the table on screen and for the snapshot's picture of it: the rows in the
    // breakdown's order, each cell's text and heat (its share of the largest cell), every column's header (a name over 16
    // characters as a short code: tokens-core.js columnCodes) and the key those codes need.
    function pivotModel(a) {
      const p = a.pivot, cell = new Map(p.cells.map(c => [c.row + '\u0000' + c.column, c]));
      const value = c => (!c ? 0 : state.measure === 'trips' ? c.trips : state.measure === 'usd' ? (c.usd || 0) : state.noCache ? c.tokensNoCache : c.tokens), measure = state.measure === 'points' ? 'tokens' : state.measure;
      const most = Math.max(1e-9, ...p.cells.map(value)), codes = C.columnCodes(p.columns);
      const columns = p.columns.map((c, i) => ({...codes[i], special: c.tag !== 'value'}));
      return {columns, key: columns.filter(k => k.code),
        title: 'Pivot · ' + dimName(a.groupBy[0]) + ' by ' + dimName(p.dimension) + (p.folded ? ' · ' + p.folded + ' more columns not shown' : ''),
        corner: dimName(a.groupBy[0]) + ' × ' + dimName(p.dimension) + (state.measure === 'points' ? ' (tokens)' : ''),
        rows: sortedRows(a).map(r => ({tag: r.tag, label: r.label + (r.tag !== 'value' && r.detail ? ' · ' + r.detail : ''),
          cells: p.columns.map(c => { const v = value(cell.get(r.key + '\u0000' + c.key)); return {text: v ? C.fmtMeasure(v, measure) : '', heat: v ? 0.06 + 0.5 * v / most : 0}; })}))};
    }
    const heatColor = heat => 'rgba(90,169,255,' + heat.toFixed(3) + ')';
    function pivotTable(a) {
      const m = pivotModel(a), scroller = el('div', 'tk-scroll'), table = el('table', 'tk-table tk-pivot'), head = el('tr');
      head.append(el('th', null, m.corner));
      for (const k of m.columns) {
        const th = el('th', k.special ? 'tk-special' : null, k.code ? null : k.full); th.title = k.title;   // hover: the whole name
        if (k.code) { th.dataset.code = k.code; th.append(el('abbr', 'tk-code', k.code)); }
        head.append(th);
      }
      table.append(head);
      for (const r of m.rows) {
        const tr = el('tr', 'tk-tag-' + r.tag); tr.append(el('td', 'tk-name', r.label));
        for (const c of r.cells) { const td = el('td', 'tk-num', c.text); td.style.background = c.heat ? heatColor(c.heat) : ''; tr.append(td); }
        table.append(tr);
      }
      scroller.append(table);
      const wrap = el('div', 'tk-pivotwrap'); wrap.append(el('h2', 'tk-h', m.title));
      if (m.key.length) {          // right above the table: every code with its whole name (cut to one line: the rest on hover, or a click)
        const key = el('div', 'tk-key'); key.setAttribute('role', 'list'); key.setAttribute('aria-label', 'Key to the column codes');
        key.append(el('span', 'tk-keyhead', 'Key · a column whose name is over ' + C.CODE_LIMIT + ' characters shows a code · hover a column, or click a line here, for the whole name'));
        for (const k of m.key) {
          const item = el('span', 'tk-keyitem' + (k.special ? ' tk-special' : '')); item.setAttribute('role', 'listitem'); item.dataset.code = k.code; item.title = k.title;
          item.append(el('span', 'tk-code', k.code), el('span', 'tk-keytext', k.full)); item.addEventListener('click', () => item.classList.toggle('tk-open')); key.append(item);
        }
        wrap.append(key);
      }
      wrap.append(scroller);
      return wrap;
    }
    // The pivot in a snapshot's picture: its title, the key in full (a long name wraps, never cut) and the heat map with the
    // same codes, texts and heat as the table on screen. Measured first (the sheet may have to be wider), drawn second.
    function pivotPicture(m, measure, room) {
      measure.font = FONT;
      const w = text => measure.measureText(String(text)).width, rowH = 20, pad = 14;
      const first = Math.min(360, Math.max(w(m.corner), ...m.rows.map(r => w(r.label))) + pad);
      const widths = m.columns.map((k, i) => Math.max(40, w(k.code || k.full) + pad, ...m.rows.map(r => w(r.cells[i].text) + pad)));
      const width = Math.max(room, first + widths.reduce((sum, x) => sum + x, 0)), codeW = Math.max(0, ...m.key.map(k => w(k.code))) + 10;
      const lines = [];
      for (const k of m.key) {
        let line = '', firstLine = true;
        for (const word of k.title.split(' ')) {
          if (line && w(line + ' ' + word) > width - codeW) { lines.push({code: firstLine ? k.code : '', text: line}); firstLine = false; line = word; } else line = line ? line + ' ' + word : word;
        }
        lines.push({code: firstLine ? k.code : '', text: line});
      }
      const height = 20 + lines.length * 16 + (lines.length ? 6 : 0) + rowH * (m.rows.length + 1);
      const draw = (ctx, x0, y0) => {
        let y = y0 + 9;
        ctx.font = 'bold 12px system-ui, sans-serif'; ctx.textAlign = 'left'; ctx.fillStyle = DIM; ctx.fillText(m.title, x0, y); y += 20;
        for (const line of lines) { ctx.font = 'bold 12px system-ui, sans-serif'; ctx.fillStyle = INK; ctx.fillText(line.code, x0, y); ctx.font = FONT; ctx.fillStyle = DIM; ctx.fillText(line.text, x0 + codeW, y); y += 16; }
        if (lines.length) y += 6;
        ctx.font = FONT; ctx.fillStyle = DIM; ctx.fillText(clip(ctx, m.corner, first - 8), x0, y);
        let x = x0 + first;
        m.columns.forEach((k, i) => { ctx.textAlign = 'right'; ctx.fillStyle = k.special ? '#e9c9c4' : k.code ? INK : DIM; ctx.fillText(k.code || k.full, x + widths[i] - 6, y); x += widths[i]; });
        for (const r of m.rows) {
          y += rowH; x = x0 + first;
          ctx.textAlign = 'left'; ctx.fillStyle = r.tag === 'value' ? INK : '#e9c9c4'; ctx.fillText(clip(ctx, r.label, first - 8), x0, y);
          r.cells.forEach((c, i) => {
            if (c.heat) { ctx.fillStyle = heatColor(c.heat); ctx.fillRect(x + 1, y - rowH / 2 + 1, widths[i] - 2, rowH - 2); }
            ctx.textAlign = 'right'; ctx.fillStyle = INK; ctx.fillText(c.text, x + widths[i] - 6, y); x += widths[i];
          });
        }
      };
      return {width, height, draw, keyLines: lines.length};
    }

    // ---- one program's lines
    function laneBars(lane, t0, t1) {
      const bars = [];
      for (const part of lane.components) {
        if (part.component !== null) bars.push({a: part.first, z: part.last, part, label: part.component});
        else for (const m of part.members) if (!m.parent || !part.members.some(x => x.id === m.parent)) bars.push({a: m.first, z: m.last, part, member: m, label: m.title, kids: part.members.filter(x => x.parent === m.id)});
      }
      const tracks = [], shown = bars.filter(b => b.z >= t0 && b.a < t1).sort((p, q) => p.a - q.a);
      for (const bar of shown) { let k = tracks.findIndex(end => end <= bar.a); if (k < 0) { k = tracks.length; tracks.push(0); } tracks[k] = bar.z; bar.track = k; }
      return {bars: shown, tracks: Math.max(1, tracks.length), hidden: bars.length - shown.length};
    }
    function drawLanes(canvas, a) {
      const geo = ui.geometry.main, lines = a.lines, width = geo.width, m = geo.m, t0 = geo.t0, t1 = t0 + geo.n * geo.size, trackH = 15, labelW = m.l + 96;
      const every = lines.lanes.map(lane => ({lane, ...laneBars(lane, t0, t1)})), plan = every.filter(p => p.bars.length), height = plan.reduce((h, p) => h + p.tracks * trackH + 9, 6) + 18, ctx = prep(canvas, width, height);
      const plot = width - labelW - m.r, x = t => labelW + Math.max(0, Math.min(1, (t - t0) / (t1 - t0))) * plot, hits = [];
      let y = 4;
      for (const p of plan) {
        const h = p.tracks * trackH + 5;
        ctx.fillStyle = 'rgba(255,255,255,0.025)'; ctx.fillRect(0, y, width, h);
        ctx.fillStyle = p.lane.tag === 'value' ? INK : (C.TAG_COLORS[p.lane.tag] === C.TAG_COLORS.missing ? '#e9b0a8' : '#aeb9c9'); ctx.textAlign = 'left'; ctx.font = FONT;
        ctx.fillText(clip(ctx, p.lane.label, labelW - 62), 4, y + 9); ctx.fillStyle = DIM; ctx.textAlign = 'right'; ctx.fillText(C.fmtTokens(p.lane.tokens), labelW - 6, y + 9);
        hits.push({x: 0, y, w: labelW, h, lane: p.lane});
        for (const bar of p.bars) {
          const x0 = x(bar.a), x1 = Math.max(x0 + 2.5, x(bar.z)), by = y + 2 + bar.track * trackH, color = C.KIND_COLORS[bar.part.kind] || C.KIND_COLORS.other;
          ctx.globalAlpha = bar.member ? 0.55 : 0.34; ctx.fillStyle = color; ctx.fillRect(x0, by, x1 - x0, trackH - 3); ctx.globalAlpha = 1;
          if (!bar.member && bar.part.spark.length) {             // tokens per bucket inside the component's bar
            const most = Math.max(...bar.part.spark.map(s => s[1])); ctx.fillStyle = color;
            for (const [bucket, tokens] of bar.part.spark) { const sh = Math.max(1, (trackH - 3) * tokens / most); ctx.fillRect(labelW + bucket * plot / geo.n, by + trackH - 3 - sh, Math.max(1, plot / geo.n - 0.5), sh); }
          }
          for (const kid of bar.kids || []) { ctx.fillStyle = C.KIND_COLORS.helper; ctx.fillRect(x(kid.first), by + trackH - 7, Math.max(2, x(kid.last) - x(kid.first)), 3); }
          if (bar.a < t0) { ctx.fillStyle = INK; ctx.textAlign = 'left'; ctx.fillText('‹', x0 + 1, by + 6); }
          if (x1 - x0 > 46) { ctx.fillStyle = '#eef3fa'; ctx.textAlign = 'left'; ctx.font = '11px system-ui, sans-serif'; ctx.fillText(clip(ctx, bar.label, x1 - x0 - 10), x0 + (bar.a < t0 ? 9 : 4), by + 6.5); ctx.font = FONT; }
          hits.push({x: x0, y: by, w: x1 - x0, h: trackH - 3, bar, lane: p.lane});
        }
        y += h + 4;
      }
      ctx.fillStyle = DIM; ctx.textAlign = 'center';
      for (const tick of C.timeTicks(t0, t1, Math.max(3, Math.floor(plot / 110)))) ctx.fillText(tick.label, Math.min(width - 20, Math.max(labelW + 14, x(tick.at))), height - 9);
      ui.hits.lanes = hits; ui.hits.quiet = every.length - plan.length;
      canvas.setAttribute('aria-label', 'Lines of ' + lines.label + ': ' + lines.lanes.length + ' lanes');
    }
    function laneTip(hit) {
      const box = el('div'), lane = hit.lane, bar = hit.bar;
      if (!bar) {
        box.append(el('div', 'tk-tiphead', lane.label + ' · ' + C.fmtTokens(lane.tokens) + ' · ' + C.fmtInt(lane.sessions) + ' sessions'), el('div', 'tk-dim', C.fmtClock(lane.first) + ' → ' + C.fmtClock(lane.last)));
        for (const basis of lane.basis) box.append(el('div', 'tk-tiprow tk-dim', 'placed by: ' + basis));
        return box;
      }
      const part = bar.part, m = bar.member;
      box.append(el('div', 'tk-tiphead', (m ? m.title : part.component) + ' · ' + part.kind));
      if (m) box.append(el('div', 'tk-tiprow', C.fmtClock(m.first) + ' → ' + C.fmtClock(m.last) + ' · ' + C.fmtInt(m.trips) + ' round trips · ' + C.fmtTokens(m.tokens)), el('div', 'tk-dim', [m.id, m.role, m.model].filter(Boolean).join(' · ') + ' · unnamed work, drawn session by session' + (bar.kids?.length ? ' · ' + bar.kids.length + ' helper' + (bar.kids.length === 1 ? '' : 's') + ' inside' : '')));
      else {
        const find = id => part.members.find(x => x.id === id)?.title || id, cost = part.window.cost?.total || {};
        box.append(el('div', 'tk-tiprow', C.fmtClock(part.first) + ' → ' + C.fmtClock(part.last) + ' · ' + C.fmtInt(part.sessions) + ' sessions · ' + C.fmtInt(part.trips) + ' round trips · ' + C.fmtTokens(part.tokens)),
          el('div', 'tk-tiprow tk-dim', 'starts: ' + find(part.startSession)), el('div', 'tk-tiprow tk-dim', 'ends: ' + find(part.endSession)),
          el('div', 'tk-tiprow', 'in this window: ' + C.fmtInt(part.window.trips) + ' round trips · ' + C.fmtTokens(part.window.tokens) + (cost.points !== null && cost.points !== undefined ? ' · ' + C.fmtPoints(cost.points) : cost.usd_without_points ? ' · ' + C.fmtUsd(cost.usd_without_points) : '')));
      }
      box.append(el('div', 'tk-dim', 'line: ' + lane.label));
      return box;
    }
    function paintLines() {
      const a = slots.main.answer, box = root.lines; box.textContent = '';
      const lines = a?.lines; box.hidden = !lines;
      if (!lines) return;
      box.append(el('h2', 'tk-h', 'Lines of ' + (lines.label || lines.program) + ' · each bar a component from its first round trip to its last, on the timeline’s own axis'));
      if (!lines.available) { box.append(el('div', 'tk-warn', 'Lines are not shown: ' + lines.note + '.')); return; }
      const wrap = el('div', 'tk-chart'), canvas = el('canvas', 'tk-canvas'); canvas.dataset.chart = 'lanes'; wrap.append(canvas); box.append(wrap);
      drawLanes(canvas, a);
      canvas.addEventListener('pointermove', event => { const r = canvas.getBoundingClientRect(), px = event.clientX - r.left, py = event.clientY - r.top; const hit = ui.hits.lanes.slice().reverse().find(h => px >= h.x && px <= h.x + h.w && py >= h.y && py <= h.y + h.h); if (hit) showTip(laneTip(hit), event); else hideTip(); });
      canvas.addEventListener('pointerleave', hideTip);
      const kinds = [...new Set(lines.lanes.flatMap(l => l.components.map(c => c.kind)))], key = el('div', 'tk-legend');
      for (const kind of kinds) { const item = el('span', 'tk-litem'), dot = el('span', 'tk-dot'); dot.style.background = C.KIND_COLORS[kind] || C.KIND_COLORS.other; item.append(dot, doc.createTextNode(kind)); key.append(item); }
      box.append(key);
      if (ui.hits.quiet) box.append(el('div', 'tk-dim tk-quiet', C.fmtInt(ui.hits.quiet) + ' more line' + (ui.hits.quiet === 1 ? '' : 's') + ' of this program had no round trip in this range and ' + (ui.hits.quiet === 1 ? 'is' : 'are') + ' not drawn; a wider window (or All) shows them.'));
      const p = lines.placed, cover = el('div', 'tk-cover');
      cover.textContent = (p.share === null ? 'No worker tokens to place' : C.fmtShare(p.tokens, p.workers) + ' of this program’s worker tokens are in a line (' + C.fmtTokens(p.tokens) + ' of ' + C.fmtTokens(p.workers) + ')')
        + ' · program-wide (Conductor, pre-pass base): ' + C.fmtTokens(p.whole) + ' · unplaced: ' + C.fmtTokens(p.unplaced) + ' · whole life, rules ' + lines.rules + '.';
      box.append(cover);
      const basis = el('details', 'tk-basis'); basis.append(el('summary', null, 'How each share was placed'));
      for (const row of lines.basis.length ? lines.basis : lines.shapes.map(s => ({line_basis: s.program_shape + ' program: one line', sessions: s.sessions, tokens: s.tokens, share: s.share}))) basis.append(el('div', 'tk-tiprow', row.line_basis + ' · ' + C.fmtInt(row.sessions) + ' sessions · ' + C.fmtTokens(row.tokens) + ' · ' + (100 * row.share).toFixed(1) + '%'));
      box.append(basis);
    }

    // ---- histograms
    function drawHist(canvas, stacks, edges, title, unit) {
      const width = Math.max(260, Math.min(420, canvas.parentElement.clientWidth)), height = 150, ctx = prep(canvas, width, height), m = {l: 40, r: 6, t: 18, b: 20};
      const bins = [...new Set(stacks.flatMap(s => s.bins.map(b => b[0])))].sort((p, q) => p - q), totals = new Map();
      for (const s of stacks) for (const [bin, count] of s.bins) totals.set(bin, (totals.get(bin) || 0) + count);
      const most = Math.max(1, ...totals.values()), bw = (width - m.l - m.r) / Math.max(1, bins.length), ph = height - m.t - m.b, base = new Map();
      ctx.fillStyle = INK; ctx.textAlign = 'left'; ctx.fillText(title, 2, 8);
      ctx.fillStyle = DIM; ctx.textAlign = 'right'; ctx.fillText(C.fmtInt(most), m.l - 4, m.t + 4); ctx.fillText('0', m.l - 4, m.t + ph);
      stacks.forEach((s, k) => {
        ctx.fillStyle = C.KIND_COLORS[s.key] || C.PALETTE[k % C.PALETTE.length];
        for (const [bin, count] of s.bins) { const i = bins.indexOf(bin), b0 = base.get(bin) || 0, h = ph * count / most; ctx.fillRect(m.l + i * bw + 1, m.t + ph - ph * b0 / most - h, Math.max(1, bw - 2), h); base.set(bin, b0 + count); }
      });
      ctx.fillStyle = DIM; ctx.textAlign = 'center';
      const name = bin => (bin < 0 ? 'none' : bin === 0 ? '<' + C.fmtTokens(edges[0]) : bin >= edges.length ? '≥' + C.fmtTokens(edges[edges.length - 1]) : C.fmtTokens(edges[bin - 1]));
      const every = Math.max(1, Math.ceil(bins.length / Math.floor((width - m.l) / 46)));
      bins.forEach((bin, i) => { if (i % every === 0) ctx.fillText(name(bin), m.l + (i + 0.5) * bw, height - 9); });
      canvas.setAttribute('aria-label', title + ' (' + unit + '): ' + bins.length + ' bins');
    }
    function paintHist() {
      const a = slots.main.answer, box = root.hist; box.textContent = ''; box.hidden = !(state.hist && a?.hist);
      if (box.hidden) return;
      const h = a.hist, head = el('h2', 'tk-h', 'Histograms · stacked by '), pick = el('select', 'tk-select');
      for (const [id, label] of [['kind', 'kind of work'], ['model', 'model'], ['none', 'nothing']]) { const o = el('option', null, label); o.value = id; pick.append(o); }
      pick.value = state.histBy; pick.addEventListener('change', () => set({histBy: pick.value})); head.append(pick); box.append(head);
      const grid = el('div', 'tk-histgrid');
      for (const [stacks, edges, title, unit] of [[h.tokensPerTrip, h.edges, 'Round trips by tokens', 'round trips'], [h.contextPerTrip, h.edges, 'Round trips by context carried', 'round trips'], [h.tokensPerSession, h.sessionEdges, 'Sessions by tokens in this view', 'sessions']]) {
        const wrap = el('div', 'tk-chart'), canvas = el('canvas', 'tk-canvas'); canvas.dataset.chart = 'hist'; wrap.append(canvas); grid.append(wrap); box.append(grid); drawHist(canvas, stacks, edges, title, unit);
      }
      if (!h.callFiltersApplied) box.append(el('div', 'tk-dim', 'The histograms count the selected sessions’ round trips; a filter on a call’s own column (model, level, phase, leg, hour, provider, subscription) is not applied to them.'));
    }
    function paintAbout() {
      const a = slots.main.answer, box = root.about; box.textContent = '';
      if (!a) return;
      const fold = el('details', 'tk-aboutfold'); fold.open = !!state.about; fold.addEventListener('toggle', () => { state.about = fold.open; save(); });
      fold.append(el('summary', null, 'About this view: what it counts, and what the ledger cannot say'));
      for (const line of C.caption(a, state)) fold.append(el('div', 'tk-caption', line));
      const list = el('ul'); for (const line of C.honesty(a)) list.append(el('li', null, line)); fold.append(list); box.append(fold);
    }

    // ---- snapshots: files only
    const download = options.download || ((name, blob) => { const link = el('a'); link.href = win.URL.createObjectURL(blob); link.download = name; doc.body.append(link); link.click(); link.remove(); win.setTimeout(() => win.URL.revokeObjectURL(link.href), 4000); });
    function files_(kind) {
      const a = slots.main.answer; if (!a) return null;
      const stem = C.fileStem(a, state);
      if (kind === 'json') return download(stem + '.json', new win.Blob([JSON.stringify({caption: C.caption(a, state), request: C.buildRequest(state, {from: a.window.from, to: a.window.to}), answer: a,
        compared: state.compare && slots.other.answer ? slots.other.answer : null}, null, 1)], {type: 'application/json'}));
      const text = kind === 'breakdown' ? C.csvBreakdown(a, state) : C.csvTimeline(a, state);
      return download(stem + (kind === 'breakdown' ? '_breakdown' : '_timeline') + '.csv', new win.Blob([text], {type: 'text/csv'}));
    }
    // The picture a PNG is made of: the canvases on screen, copied as they are, under the caption every view carries; then
    // the pivot, when there is one, with its key (pivotPicture). Drawn at once on a canvas of its own (sheet).
    function picture() {
      const a = slots.main.answer; if (!a) return null;
      const canvases = [...host.querySelectorAll('canvas.tk-canvas')].filter(c => c.width && c.offsetParent !== null);
      const sheet = doc.createElement('canvas'), measure = sheet.getContext('2d'), model = a.pivot ? pivotModel(a) : null;
      const pivot = model ? pivotPicture(model, measure, Math.max(640, ...canvases.map(c => c.clientWidth))) : null;
      const width = Math.max(640, ...canvases.map(c => c.clientWidth), pivot ? pivot.width : 0) + 24, lines = [...C.caption(a, state), 'Measure: ' + C.measureName(state.measure, state.noCache, state.family) + ' · split by ' + dimName(state.dim)
        + ' · ' + C.fmtInt(a.totals.trips) + ' round trips · ' + C.fmtTokens(a.totals.tokens) + ' tokens (' + C.fmtTokens(a.totals.tokensNoCache) + ' without cache reads)'];
      const over = burnModel(a);                                  // the shade and the strip are on the timeline's own canvas; the caption says what they are
      if (over) lines.push('burn: ' + C.fmtBurn(over.plan.size) + ' · where each subscription’s window lands at this view’s pace: '
        + (over.index.pills.map((e, p) => [e.pill.name, C.pillWords(over.rest[p])]).filter(x => x[1].text).map(x => x[0] + ' ' + x[1].text + (x[1].mark ? ' ' + x[1].mark : '')).join(' · ') || 'nothing burning'));
      const legend = a.series.map(s => [ui.colors.main.get(s.key), s.label + (s.tag !== 'value' && s.detail ? ' · ' + s.detail : '')]);
      measure.font = FONT;
      const rowsOf = () => { let x = 12, rows = 1; for (const [, label] of legend) { const w = measure.measureText(label).width + 26; if (x + w > width - 12) { rows++; x = 12; } x += w; } return rows; };
      const height = 14 + lines.length * 18 + rowsOf() * 18 + 8 + canvases.reduce((h, c) => h + c.clientHeight + 10, 0) + (pivot ? pivot.height + 10 : 0) + 8, ctx = prep(sheet, width, height);
      ctx.fillStyle = BG; ctx.fillRect(0, 0, width, height);
      let y = 16;
      lines.forEach((line, i) => { ctx.fillStyle = i ? DIM : INK; ctx.font = i ? FONT : 'bold 13px system-ui, sans-serif'; ctx.textAlign = 'left'; ctx.fillText(clip(ctx, line, width - 24), 12, y); y += 18; });
      ctx.font = FONT; let x = 12;
      for (const [color, label] of legend) { const w = ctx.measureText(label).width + 26; if (x + w > width - 12) { y += 18; x = 12; } ctx.fillStyle = color; ctx.fillRect(x, y - 5, 10, 10); ctx.fillStyle = INK; ctx.fillText(label, x + 14, y); x += w; }
      y += 18;
      for (const canvas of canvases) { ctx.drawImage(canvas, 12, y, canvas.clientWidth, canvas.clientHeight); y += canvas.clientHeight + 10; }
      if (pivot) pivot.draw(ctx, 12, y);       // the pivot is a table on screen, so it is drawn here from the same model, its key with it
      return {sheet, width, height, canvases: canvases.length, name: C.fileStem(a, state) + '.png', lines,
        pivot: pivot ? {columns: model.columns.length, rows: model.rows.length, codes: model.key.map(k => k.code), keyLines: pivot.keyLines, height: pivot.height} : null};
    }
    function snapshot() {
      const made = picture(); if (!made) return Promise.resolve(null);
      return new Promise(resolve => made.sheet.toBlob(blob => { if (blob) download(made.name, blob); resolve(blob ? {...made, blob} : null); }, 'image/png'));
    }

    // A repaint rebuilds most of the pane, and a layout forced half-way would clamp the scroll to a page that is for a
    // moment shorter. So what the reader had is put back: the page's scroll, each table's sideways scroll, the program list's,
    // the search box's focus and caret, and the folds that were open.
    function holdPlace() {
      const page = doc.scrollingElement || doc.documentElement, at = [page.scrollLeft, page.scrollTop];
      const inner = sel => [...host.querySelectorAll(sel)].map(n => [n.scrollLeft, n.scrollTop]), boxes = '.tk-scroll, .tk-plist', scrolls = inner(boxes);
      const search = doc.activeElement?.classList?.contains('tk-search') ? [doc.activeElement.selectionStart, doc.activeElement.selectionEnd] : null;
      ui.basisOpen = host.querySelector('.tk-basis')?.open ?? ui.basisOpen;
      return () => {
        [...host.querySelectorAll(boxes)].forEach((n, i) => { if (scrolls[i]) { n.scrollLeft = scrolls[i][0]; n.scrollTop = scrolls[i][1]; } });
        const basis = host.querySelector('.tk-basis'); if (basis && ui.basisOpen) basis.open = true;
        const box = search && host.querySelector('.tk-search');
        if (box) { box.focus({preventScroll: true}); try { box.setSelectionRange(search[0], search[1]); } catch (_) { /* a caret is a convenience */ } }
        if (page.scrollLeft !== at[0] || page.scrollTop !== at[1]) page.scrollTo(at[0], at[1]);
      };
    }
    function paint() {
      const back = holdPlace();
      paintBar(); paintOver(); paintSel(); paintCtl(); paintStatus(); paintTotals(); paintTimeline(); paintBreakdown(); paintLines(); paintHist(); paintAbout();
      host.dataset.ready = slots.main.answer ? 'true' : 'false';
      back(); rehover();
    }
    let resizeTimer = 0;
    const onResize = () => { win.clearTimeout(resizeTimer); resizeTimer = win.setTimeout(() => { if (slots.main.answer) { paintOver(); paintTimeline(); paintBreakdown(); paintLines(); paintHist(); } }, 120); };
    win.addEventListener('resize', onResize);

    // ---- following the ledger while the pane shows (a live host), and reading again when it is shown again (any host)
    const displayed = () => host.getClientRects().length > 0;      // a band or sheet turned off lays nothing of this page out
    const onScreen = () => doc.visibilityState !== 'hidden' && displayed();
    function following() { return live && onScreen(); }
    const busy = () => follow.busy || Object.values(slots).some(slot => slot.pending > 0);
    // One timer, armed again after every beat, read and check; none while hidden. It wakes at the next check's moment, and at
    // least every 30 s so the ages on the status line stay true.
    function arm() {
      if (follow.timer !== null) { timers.clear(follow.timer); follow.timer = null; }
      if (!following()) return;
      const a = slots.main.answer;
      follow.next = a ? C.nextCheck(state.refresh, {checked: follow.checked, tried: follow.tried, due: C.dueAt(a)}) : state.refresh === 'off' ? null : follow.tried + C.RETRY;
      const wait = follow.next === null ? 30 : Math.min(30, follow.next - now());
      follow.timer = timers.set(beat, 1000 * Math.max(busy() ? 5 : 1, wait));
    }
    function beat() {
      follow.timer = null;
      if (!following()) return;
      if (follow.next !== null && now() >= follow.next && !busy()) return slots.main.answer ? check() : load('auto');      // each arms the timer again
      paintStatus(); arm();
    }
    // The light check: is the ledger's newest build still the one on screen? Another build: the view is read again. The
    // same: nothing is repainted but the status line.
    async function check() {
      follow.busy = true; follow.tried = now(); follow.checks++;
      let reply;
      try { reply = await transport(C.PROBE); } catch (e) { reply = {status: 0, data: null, error: e?.message || String(e)}; }
      follow.busy = false;
      const data = reply?.data, a = slots.main.answer, good = reply?.status === 200 && data?.schemaVersion === C.SCHEMA && data.status === 'ok' && typeof data.asOf === 'number';
      if (!good) follow.error = {at: now(), text: errorText(reply)};          // the answer on screen stays, with its own as-of
      else {
        if (typeof data.servedAt === 'number') ui.offset = data.servedAt / 1000 - clock();
        follow.error = null;
        if (a && data.asOf === a.asOf) { follow.checked = follow.tried = now(); follow.note = {at: follow.checked, read: false, news: false}; }
        else {
          follow.tried = follow.checked;                                       // not a failure: the view is simply behind
          if (a && !busy() && following()) return load('auto');                // hidden or reading meanwhile: the next beat or showing does it
        }
      }
      paintStatus(); arm();
    }
    // Shown again (the tab is back, or the host turned the band or sheet on): the view is read at once when its last check is
    // over five minutes old, or when it has no reading at all; a fresher one stands, and a live host goes on following from
    // where it was. Hidden: the timer goes, so nothing is asked.
    function onShow() {
      if (onScreen() && !busy() && (!slots.main.answer || now() - follow.checked > C.ON_SHOW)) return load('show');
      arm(); if (onScreen()) paintStatus();
    }
    doc.addEventListener('visibilitychange', onShow);
    paint();
    const api = {state, slots, ui, follow, load, set, setWindow, drill, snapshot, picture, files: files_, paint, shown: onShow, check, pointAt, burnModel, element: host};
    if (options.autoload !== false) load();
    return api;
  }

  return {mount};
})();
globalThis.opcTokens = opcTokens;
if (typeof module !== 'undefined' && module.exports) module.exports = opcTokens;
