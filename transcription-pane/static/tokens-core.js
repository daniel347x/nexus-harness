'use strict';

// 📊 Tokens, the DOM-free half: how a request is built from the pane's choices, how numbers and times are written, how
// series stack, where a subscription's window lands (the burn overlay's arithmetic), what the line under each pill says of
// the meter now (in Eastern time), what the snapshot files hold and what the "about this view" panel says. Nothing here reads the page or the network, so Node tests it directly
// (tests/tokens-core.test.cjs); static/tokens.js draws with it.
const opcTokensCore = (() => {
  const SCHEMA = 1;
  const BUCKETS = [30, 60, 300, 900, 3600, 21600, 86400];
  const DIMENSIONS = [
    ['program', 'Program'], ['shape', 'Quick or full'], ['line', 'Line'], ['kind', 'Kind of work'], ['component', 'Component'],
    ['row', 'Session type'], ['role', 'Seat role'], ['session', 'Session'], ['model', 'Model'], ['level', 'Thinking level'],
    ['family', 'Subscription'], ['provider', 'Provider'], ['phase', 'Phase'], ['leg', 'Leg'],
    ['backend', 'Backend'], ['hour', 'Hour of day']];
  const LINE_DIMENSIONS = ['shape', 'line', 'component'];
  // Where a click on a row leads: the row becomes a filter and the split moves one level down.
  const NEXT = {program: 'line', shape: 'program', line: 'component', component: 'session', kind: 'component', row: 'session',
    role: 'session', model: 'level', level: 'model', family: 'model', provider: 'model', phase: 'session',
    leg: 'session', backend: 'family', hour: 'program'};
  const PRESETS = [['1h', '1 h', 3600], ['6h', '6 h', 21600], ['24h', '24 h', 86400], ['7d', '7 d', 604800],
    ['30d', '30 d', 2592000], ['today', 'Today', null], ['yesterday', 'Yesterday', null], ['all', 'All', null]];
  const PALETTE = ['#5aa9ff', '#ffb454', '#7bd88f', '#ff7a90', '#c792ea', '#4dd0c1', '#f2d45c', '#ff9e64', '#8fa8ff', '#a3d977',
    '#e58fd0', '#66c7e8'];
  const TAG_COLORS = {missing: '#b0554f', whole: '#7d8799', several: '#4a9c8f', other: '#4b5362'};
  const CLASS_COLORS = {fresh: '#5aa9ff', cacheRead: '#3a4660', cacheWrite: '#c792ea', output: '#7bd88f', reasoning: '#ffb454'};
  const CLASSES = [['fresh', 'fresh input'], ['cacheRead', 'cache read'], ['cacheWrite', 'cache write'], ['output', 'output'],
    ['reasoning', 'reasoning']];
  const KIND_COLORS = {conductor: '#7d8799', spec: '#c792ea', implementation: '#5aa9ff', audit: '#ffb454', remediation: '#ff7a90',
    consolidation: '#4dd0c1', authoring: '#f2d45c', research: '#8fa8ff', prose: '#a3d977', sidecar: '#66c7e8',
    experiment: '#e58fd0', manager: '#ff9e64', helper: '#5f7a99', other: '#4b5362', unknown: '#b0554f'};
  // The one App metadata payload (app-metadata.js, GET /api/app/metadata): the server's provider display names, read at
  // call time. This file keeps no copy of them.
  const meta = () => (typeof globalThis.opcAppMetadata?.get === 'function' ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata);
  const familyName = f => meta().family_display?.[f] || String(f || '').replace(/^provider:/, '');

  // ---- numbers and times
  const finite = n => typeof n === 'number' && Number.isFinite(n);
  function fmtTokens(n) {
    if (!finite(n)) return '—';
    const a = Math.abs(n);
    if (a >= 1e9) return (n / 1e9).toFixed(a >= 1e10 ? 1 : 2) + ' B';
    if (a >= 1e6) return (n / 1e6).toFixed(a >= 1e8 ? 0 : 1) + ' M';
    if (a >= 1e3) return (n / 1e3).toFixed(a >= 1e5 ? 0 : 1) + ' K';
    return String(Math.round(n));
  }
  const fmtInt = n => (finite(n) ? Math.round(n).toLocaleString('en-US') : '—');
  const fmtUsd = n => (finite(n) ? '$' + (Math.abs(n) >= 100 ? n.toFixed(0) : Math.abs(n) >= 1 ? n.toFixed(2) : n.toFixed(4)) : '—');
  const fmtPoints = n => (finite(n) ? (Math.abs(n) >= 10 ? n.toFixed(1) : n.toFixed(3)) + ' pt' : '—');
  const fmtShare = (part, whole) => (finite(part) && finite(whole) && whole > 0 ? (100 * part / whole).toFixed(part / whole >= 0.1 ? 0 : 1) + '%' : '—');
  function fmtDuration(seconds) {
    if (!finite(seconds)) return '—';
    const s = Math.round(seconds);
    if (s < 90) return s + ' s';
    if (s < 5400) return Math.round(s / 60) + ' min';
    if (s < 172800) return (s / 3600).toFixed(s < 36000 ? 1 : 0) + ' h';
    return (s / 86400).toFixed(1) + ' d';
  }
  const fmtBucket = s => ({30: '30 s', 60: '1 min', 300: '5 min', 900: '15 min', 3600: '1 h', 21600: '6 h', 86400: 'day'}[s] || s + ' s');
  const pad = n => String(n).padStart(2, '0');
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  // A moment in the reader's own zone: "Nov 25 08:59" (seconds only when asked).
  function fmtClock(epoch, {date = true, seconds = false} = {}) {
    if (!finite(epoch)) return '—';
    const d = new Date(epoch * 1000);
    return (date ? MONTHS[d.getMonth()] + ' ' + d.getDate() + ' ' : '') + pad(d.getHours()) + ':' + pad(d.getMinutes()) + (seconds ? ':' + pad(d.getSeconds()) : '');
  }
  function fmtZulu(epoch) {
    if (!finite(epoch)) return '—';
    const d = new Date(epoch * 1000);
    return pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate()) + ' ' + pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()) + 'Z';
  }
  function ageText(asOf, now) {
    if (!finite(asOf) || !finite(now)) return 'age unknown';
    const s = Math.max(0, now - asOf);
    return s < 90 ? 'just now' : s < 5400 ? Math.round(s / 60) + ' min old' : s < 172800 ? (s / 3600).toFixed(1) + ' h old' : Math.round(s / 86400) + ' d old';
  }

  // ---- the window
  // A preset → what the request carries: {last} (seconds up to the ledger's edge) or {from, to} (epoch seconds).
  function resolvePreset(id, now, marks) {
    const fixed = PRESETS.find(p => p[0] === id);
    if (fixed && fixed[2]) return {last: fixed[2]};
    const day = new Date(now * 1000); day.setHours(0, 0, 0, 0);
    const midnight = day.getTime() / 1000;
    if (id === 'today') return {from: midnight, to: Math.max(now, midnight + 60)};
    if (id === 'yesterday') { const y = new Date(midnight * 1000); y.setDate(y.getDate() - 1); return {from: y.getTime() / 1000, to: midnight}; }
    if (id === 'all') return {last: 3 * 366 * 86400};
    if (id.startsWith('week:')) {
      const week = (marks?.claudeWeeks || []).find(w => w.account === id.slice(5));
      if (week) return {from: week.from, to: Math.max(now, week.from + 60)};
    }
    return {last: 86400};
  }
  // The request body for the pane's choices (state) and one window ({last} or {from,to}).
  // @beacon[
  //   id=opc-pane@tokensCore.buildRequest,
  //   slice_labels=opc-app-surface,opc-pane,
  //   kind=ast,
  //   comment=DOM-free Tokens request builder and display tables; familyName reads the server's provider display names (opcAppMetadata family_display) at call time, this module keeping no copy.,
  // ]
  function buildRequest(state, window_, extra = {}) {
    const body = {schemaVersion: SCHEMA, ...window_, bucket: state.bucket || 'auto', mode: state.mode || 'window',
      programs: Array.isArray(state.programs) ? state.programs.map(p => p.key) : (state.programs || 'all'),
      groupBy: [state.dim || 'program', ...(state.dim2 && state.dim2 !== state.dim ? [state.dim2] : [])],
      measure: state.measure === 'points' ? 'points:' + (state.family || 'claude') : (state.measure || 'tokens') === 'tokens' && state.noCache ? 'tokens_nocache' : (state.measure || 'tokens'),
      top: state.top || 12, ...extra};
    const filters = {};
    for (const [dim, values] of Object.entries(state.filters || {})) if (values.length) filters[dim] = values.map(v => v.key);
    if (Object.keys(filters).length) body.filters = filters;
    if (Array.isArray(body.programs) && body.programs.length === 1 && !body.programs[0].startsWith('lane:') && state.lines !== false) body.lines = true;
    if (state.hist) body.hist = state.histBy || 'kind';
    return body;
  }
  // The window that compare shows beside this one: the period just before it, or the same span a day or a week earlier.
  function compareWindow(window_, how) {
    const span = window_.to - window_.from, back = how === 'day' ? 86400 : how === 'week' ? 604800 : span;
    return {from: window_.from - back, to: window_.to - back};
  }

  // ---- following the ledger
  // A host that keeps the pane in view (the desktop's band, the page in a tab of its own) checks the ledger by itself while
  // it shows, as often as the refresh choice says. A check is the smallest question the route answers (PROBE: the newest
  // minute, by subscription): every answer carries the ledger's frontier (asOf, builtAt) and the pace of its builds, and the
  // route keeps an answer until the next build, so a check costs it a few milliseconds and the page about 10 KB. The view is
  // read again only when a check finds another build than the one on screen: between builds nothing newer exists to show.
  const REFRESH = [['auto', 'auto'], ['60', '1 min'], ['300', '5 min'], ['900', '15 min'], ['off', 'off']];
  const PROBE = {schemaVersion: SCHEMA, last: 60, bucket: 'auto', mode: 'window', programs: 'all', groupBy: ['family'], measure: 'tokens', top: 1};
  const ON_SHOW = 300;     // shown again: the view is read at once when its last check is older than this (seconds)
  const RETRY = 60;        // after a check or read that failed, the next one waits this long
  // auto: every minute, and around the moment a build is due (a little after it, then every 20 s for five minutes).
  const AUTO = {every: 60, due: 20, grace: 10, window: 300};
  const refreshChoice = value => (REFRESH.some(r => r[0] === String(value)) ? String(value) : 'auto');
  // Seconds from one build's end to the next: the route's measure of its newest builds (buildSeconds), else the timer's
  // nominal period (buildMinutes); null when the answer names neither.
  const pace = answer => (finite(answer?.buildSeconds) && answer.buildSeconds > 0 ? answer.buildSeconds
    : finite(answer?.buildMinutes) && answer.buildMinutes > 0 ? answer.buildMinutes * 60 : null);
  // The moment the next build should be complete: the last one's end plus the pace; null when no build is recorded.
  const dueAt = answer => (finite(answer?.builtAt) && pace(answer) ? answer.builtAt + pace(answer) : null);
  const fmtPace = seconds => (finite(seconds) ? Math.round(seconds / 6) / 10 + ' min' : '—');
  // The moment of the next check for a refresh choice, or null (off, or nothing read yet). `checked`: when the view was last
  // known to be current (read, or checked and found on the same build); `tried`: the last attempt, which may have failed;
  // `due`: dueAt of the answer on screen. All in epoch seconds.
  function nextCheck(choice, {checked, tried, due}) {
    choice = refreshChoice(choice);
    if (choice === 'off' || !finite(checked)) return null;
    let at = checked + (choice === 'auto' ? AUTO.every : Number(choice));
    if (choice === 'auto' && finite(due)) {
      const ready = due + AUTO.grace;
      if (checked < ready) at = Math.min(at, ready);                         // the moment the next build should be there
      else if (checked - ready < AUTO.window) at = checked + AUTO.due;       // due and not here yet
    }
    return finite(tried) && tried > checked ? Math.max(at, tried + RETRY) : at;
  }
  // What the status line says of the ledger itself: its edge and age, then when the next build is due. Past that moment it
  // says a newer build was due, and, where nothing follows the ledger, that ↻ reads it. [[class, text], …]
  function ledgerWords(answer, now, following) {
    const out = [['tk-asof', 'Ledger through ' + fmtClock(answer.asOf) + ' · ' + ageText(answer.asOf, now)]], due = dueAt(answer);
    if (due !== null && finite(now)) out.push(now - due < 60 ? ['tk-dim tk-due', ' · next build due ≈ ' + fmtClock(due, {date: false})]
      : ['tk-warn tk-due', ' · a newer build was due at ' + fmtClock(due, {date: false}) + (following ? '' : ': ↻')]);
    return out;
  }
  // What the last look at the ledger found. note = {at, read (the view was read; else the ledger was only checked), news
  // (true: another build than the one shown; false: the same build, so nothing new; null: a first reading, or another view)}.
  function lookWords(note) {
    const at = fmtClock(note.at, {date: false, seconds: true});
    return note.news ? ['tk-new tk-look', ' · read ' + at + ': a new build']
      : ['tk-dim tk-look', ' · ' + (note.read ? 'read ' : 'checked ') + at + (note.news === false ? ': no newer build' : '')];
  }
  // The refresh control's own explanation (its hover text), with the ledger's pace where the answer gives it.
  function refreshTitle(choice, answer) {
    choice = refreshChoice(choice);
    const p = pace(answer), builds = p ? ' A build lands about every ' + fmtPace(p) + '; nothing newer exists in between.' : '';
    if (choice === 'off') return 'Refresh: off. The view is read when you press ↻, and when it is shown again after more than ' + fmtDuration(ON_SHOW) + '.' + builds;
    return 'Refresh: ' + (choice === 'auto' ? 'auto. While this pane shows, it checks the ledger every minute, and every ' + AUTO.due + ' s once a build is due,'
      : 'every ' + REFRESH.find(r => r[0] === choice)[1] + '. While this pane shows, it checks the ledger that often,')
      + ' and reads the view again when a new build has landed.' + builds;
  }

  // ---- measures
  const tokensOf = (row, noCache) => (noCache ? row.tokensNoCache : row.tokens);
  function rowValue(row, measure, noCache, family) {
    if (measure === 'trips') return row.trips;
    if (measure === 'usd') return row.usd || 0;
    if (measure === 'points') return row.cost?.families?.[family]?.points || 0;
    return tokensOf(row, noCache);
  }
  const fmtMeasure = (value, measure) => (measure === 'trips' ? fmtInt(value) : measure === 'usd' ? fmtUsd(value) : measure === 'points' ? fmtPoints(value) : fmtTokens(value));
  const measureName = (measure, noCache, family) => (measure === 'trips' ? 'round trips' : measure === 'usd' ? 'API value (list price, not a bill)'
    : measure === 'points' ? familyName(family) + ' points (estimate)' : noCache ? 'tokens without cache reads' : 'tokens');
  // One series' value in every bucket for the chosen measure.
  function seriesValues(series, measure, noCache) {
    const v = series.values, n = v.trips.length, out = new Array(n);
    if (measure === 'trips' || measure === 'usd' || measure === 'points') {
      const src = v[measure] || [];
      for (let i = 0; i < n; i++) out[i] = src[i] || 0;
      return out;
    }
    for (let i = 0; i < n; i++) out[i] = v.fresh[i] + v.cacheWrite[i] + v.output[i] + v.reasoning[i] + (noCache ? 0 : v.cacheRead[i]);
    return out;
  }
  // Stacked layers, bottom first: {layers: [{series, values, base}], totals, max}.
  function stack(seriesList, measure, noCache) {
    const n = seriesList[0]?.values.trips.length || 0, totals = new Array(n).fill(0), layers = [];
    for (const series of seriesList) {
      const values = seriesValues(series, measure, noCache), base = totals.slice();
      for (let i = 0; i < n; i++) totals[i] += values[i];
      layers.push({series, values, base});
    }
    return {layers, totals, max: totals.reduce((a, b) => Math.max(a, b), 0)};
  }
  // ---- the timeline under the pointer
  // Which colour of a stacked bar holds a height: the index of the layer whose segment of bucket i spans `value` (from its
  // base up to its base plus its own value), or -1: above the stack, below zero, no such bucket, or a segment smaller
  // than `least` (the caller turns "too thin to point at" from pixels into the measure's units).
  function hitStack(st, i, value, least = 0) {
    if (!st || !Number.isInteger(i) || i < 0 || i >= st.totals.length || !(value >= 0) || !(value < st.totals[i])) return -1;
    for (let k = 0; k < st.layers.length; k++) {
      const layer = st.layers[k], own = layer.values[i];
      if (own > 0 && value >= layer.base[i] && value < layer.base[i] + own) return own >= least ? k : -1;
    }
    return -1;
  }
  // The pivot's split bucket by bucket (pane_tokens._split: for each series of the timeline, sparse entries [bucket,
  // column, round trips, tokens, cache read, usd(, points)]; a column is an index into the pivot's columns, then into
  // split.more, the columns the pivot table folds away) → series key → bucket → its entries; null when the answer has no
  // split (one dimension, a route that does not send it, or one too large to send).
  function splitIndex(answer) {
    const split = answer?.pivot?.split;
    if (!split || typeof split.series !== 'object') return null;
    const index = new Map();
    for (const [key, entries] of Object.entries(split.series)) {
      const buckets = new Map();
      for (const entry of entries) { const list = buckets.get(entry[0]); if (list) list.push(entry); else buckets.set(entry[0], [entry]); }
      index.set(key, buckets);
    }
    return index;
  }
  // One colour of one bar by the second dimension, largest first, in the timeline's own measure: {total, rows: [{key,
  // label, detail, tag, value}]}: every column that colour has in that bar, whether or not the pivot table below keeps it
  // (a bar names its own largest parts); what is missing keeps its own name. null when there is no split, or nothing of
  // that series in that bucket.
  function segmentRows(answer, index, seriesKey, bucket, measure, noCache) {
    const entries = index?.get(seriesKey)?.get(bucket), columns = answer?.pivot?.columns, more = answer?.pivot?.split?.more || [];
    if (!entries || !columns) return null;
    const of = e => (measure === 'trips' ? e[2] : measure === 'usd' ? e[5] : measure === 'points' ? (e[6] || 0) : noCache ? e[3] - e[4] : e[3]);
    const rows = [];
    let total = 0;
    for (const e of entries) {
      const value = of(e), column = columns[e[1]] || more[e[1] - columns.length];
      if (!(value > 0)) continue;
      total += value;
      rows.push(column ? {key: column.key, label: column.label, detail: column.detail, tag: column.tag, value} : {key: '~other', label: 'other', detail: null, tag: 'other', value});
    }
    rows.sort((p, q) => q.value - p.value || (p.label < q.label ? -1 : p.label > q.label ? 1 : 0));
    return rows.length ? {total, rows} : null;
  }
  const colorOf = (item, index) => TAG_COLORS[item.tag] || PALETTE[index % PALETTE.length];
  function colorMap(seriesList) {
    const map = new Map(); let plain = 0;
    for (const s of seriesList) map.set(s.key, TAG_COLORS[s.tag] || PALETTE[plain++ % PALETTE.length]);
    return map;
  }

  // ---- subscription burn (the answer's `burn`: pane_tokens._burn)
  // One pill per thing that can be burned through. The server sends each window's reset periods with what was used at
  // their start, their recorded reset time and cells of burn [index, metered, provisional, outside] in points of the
  // window (a percent of its allowance); everything else is arithmetic here, so another granularity asks nothing.
  // The one number: WHERE THE WINDOW LANDS. A stretch's pace, kept up to the window's recorded reset, added to what was
  // used when the stretch began: over 100 it runs out before the reset (too fast). A stretch as long as the window or
  // longer has no landing: it is a share, how much of one window's allowance that stretch burned. Too slow is judged on
  // the pace of the last day (or the stretch, when longer), never on one quiet quarter-hour: under burn.cold (70).
  const BURN = [['auto', 'auto'], ['900', '15 min'], ['3600', '1 h'], ['21600', '6 h'], ['86400', 'day'], ['604800', 'week'], ['off', 'off']];
  const BURN_SIZES = [900, 3600, 21600, 86400, 604800], BURN_COLUMNS = 200, BURN_BANDS = 3, BURN_DAY = 86400;
  const BURN_CENT = 0.005;     // dollars under half a cent in a stretch are no burn worth a number
  // One hue per provider, lightness by account, Fable its own violet; never the bars' palette, which changes with the split.
  const BURN_COLORS = {claude: ['#ff8a3d', '#ffc08a', '#c2652b'], chatgpt: ['#2fd39a', '#8be8c8', '#1f9a70'], kimi: ['#4c9bff', '#9cc6ff'], glm: ['#35d0e0', '#98e6ee'],
    grok: ['#9fb4cc', '#ced9e6'], openrouter: ['#7f8cff', '#b9c0ff'], ollama: ['#c9b38a', '#e3d5b9'], go: ['#a8e05f', '#cfee9f'], cmdcode: ['#f2d45c', '#f8e79f'],
    opendesign: ['#e58fd0', '#f2c2e6'], other: ['#8794a8', '#b4bdcb']};
  const BURN_MODEL_COLORS = {fable: ['#b48cff', '#d3bcff', '#8b63d9']};
  const burnChoice = value => (BURN.some(b => b[0] === String(value)) ? String(value) : 'auto');
  const fmtBurn = size => (BURN.find(b => b[0] === String(size)) || [0, fmtDuration(size)])[1];
  // auto: the finest size that is no finer than the bars' own bucket nor the server's cell and gives at most 200 buckets.
  const burnAuto = (bucket, cell, span) => BURN_SIZES.find(s => s >= bucket && s >= cell && span / s <= BURN_COLUMNS) || BURN_SIZES[BURN_SIZES.length - 1];
  // The granularity in use for a choice on an answer: {choice, size (0: nothing to draw), auto (what auto gives), refused
  // {size: why} (finer than the server's cells for this view), fallback (a refused choice is drawn as auto)}.
  function burnPlan(choice, answer) {
    choice = burnChoice(choice);
    const burn = answer?.burn, out = {choice, size: 0, auto: 0, refused: {}, fallback: false};
    if (!burn || !Array.isArray(burn.pills)) return out;
    out.auto = burnAuto(answer.bucket.seconds, burn.cell, answer.window.to - answer.bucket.t0);
    for (const size of BURN_SIZES) if (size < burn.cell) out.refused[size] = fmtBurn(size) + ' needs a view of ' + (size < 3600 ? '8' : '45') + ' days or less';
    if (choice === 'off') return out;
    out.fallback = choice !== 'auto' && !!out.refused[choice];
    out.size = choice === 'auto' || out.fallback ? out.auto : Number(choice);
    return out;
  }
  // Buckets sit on the clock in New York (burn.offset), as the bars' own six-hour and day buckets do; weeks start Monday.
  function burnStart(burn, size, at) {
    const shift = size === 604800 ? 345600 : 0;
    return Math.floor((at + burn.offset - shift) / size) * size - burn.offset + shift;
  }
  function burnBuckets(burn, size, from, to) {
    const out = [];
    for (let at = burnStart(burn, size, from); at < to && out.length < 6000; at += size) out.push({from: at, to: at + size});
    return out;
  }
  // The burn made ready for judging: every period's cells with running sums, so any stretch is two look-ups.
  function burnIndex(burn) {
    const cells = list => { const idx = [], cum = [[0, 0, 0]]; for (const c of list || []) { const last = cum[cum.length - 1]; idx.push(c[0]); cum.push([last[0] + (c[1] || 0), last[1] + (c[2] || 0), last[2] + (c[3] || 0)]); } return {idx, cum}; };
    const ready = w => ({...w, periods: (w.periods || []).map((p, k) => ({from: p.from, to: w.periods[k + 1] ? w.periods[k + 1].from : Infinity, usedAtStart: p.usedAtStart, resetsAt: p.resetsAt, ...cells(p.cells)}))});
    return {burn, pills: (burn.pills || []).map(pill => ({pill, windows: (pill.windows || []).map(ready), balance: pill.balance ? ready(pill.balance) : null, usd: pill.usd ? cells(pill.usd) : null}))};
  }
  function burnSum(rows, c0, c1) {
    const at = c => { let lo = 0, hi = rows.idx.length; while (lo < hi) { const mid = (lo + hi) >> 1; if (rows.idx[mid] < c) lo = mid + 1; else hi = mid; } return lo; };
    const a = rows.cum[at(c0)], b = rows.cum[at(c1)];
    return [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
  }
  const burnCell = (burn, at, up) => (up ? Math.ceil : Math.floor)((at - burn.t0) / burn.cell);
  // One window in one stretch [from, to): {burn, metered, provisional, outside (points), used (at its start), rate (points a
  // second, on the part that has passed), left (seconds to the reset), lands | share, total (all its parts)}; null where
  // the meter was not read. A stretch that holds a reset is judged in its parts and the worse one is given; a part under
  // a third of the stretch is ignored. No reset time on the readings (a rolling window nobody has opened): lands = rate × P.
  function burnJudge(index, w, from, to) {
    const burn = index.burn, a = Math.max(from, burn.t0), b = Math.min(to, burn.asOf), size = to - from, P = w.seconds || null, parts = [];
    if (!(b > a)) return null;
    const c0 = burnCell(burn, a), c1 = burnCell(burn, b, true), total = {burn: 0, metered: 0, provisional: 0, outside: 0};
    for (const p of w.periods) {
      const lo = Math.max(a, p.from), hi = Math.min(b, p.to);
      if (!(hi > lo)) continue;
      const s = burnSum(p, c0, c1), before = burnSum(p, -Infinity, c0), amount = s[0] + s[1] + s[2];
      const part = {from: lo, to: hi, burn: amount, metered: s[0], provisional: s[1], outside: s[2], used: p.usedAtStart + before[0] + before[1] + before[2],
        rate: amount / (hi - lo), left: null, lands: null, share: null};
      if (P && size >= P) part.share = part.rate * P;
      else { part.left = finite(p.resetsAt) && p.resetsAt > lo ? p.resetsAt - lo : P; if (part.left) part.lands = part.used + part.rate * part.left; }
      total.burn += amount; total.metered += s[0]; total.provisional += s[1]; total.outside += s[2];
      parts.push(part);
    }
    if (!parts.length) return null;
    const long = parts.filter(p => p.to - p.from >= (b - a) / 3), pool = long.length ? long : parts, value = p => p.lands ?? p.share ?? -1;
    return {...pool.reduce((x, y) => (value(y) > value(x) ? y : x)), total, parts: parts.length};
  }
  // The slow lens at one moment (a stretch's end): the pace of the trailing max(size, a day), kept up to the reset. null
  // where it cannot be judged: under a day of readings before it (a meter first read an hour ago has no day's pace: not
  // knowing is not "unused"), no reset ahead, or a meter not read around that moment.
  function burnCold(index, w, at, size) {
    const burn = index.burn, e = Math.min(at, burn.asOf), h = Math.max(size, BURN_DAY);
    if (!finite(w.reading?.at) || !w.periods.length || e - h < burn.t0 || w.periods[0].from > e - h + burn.cell || e > w.reading.at + burn.staleAfter) return null;
    const p = w.periods.find(q => q.from <= e && e < q.to);
    if (!p || !(finite(p.resetsAt) && p.resetsAt > e)) return null;
    const c0 = burnCell(burn, e - h), c1 = burnCell(burn, e, true), sum = v => v[0] + v[1] + v[2];
    const rate = w.periods.reduce((all, q) => all + sum(burnSum(q, c0, c1)), 0) / h, used = p.usedAtStart + sum(burnSum(p, -Infinity, c1));
    const lands = used + rate * (p.resetsAt - e);
    return {lands, used, rate, left: p.resetsAt - e, cold: lands < burn.cold};
  }
  const burnLongest = entry => entry.windows.reduce((best, w) => (!best || (w.seconds || 0) > (best.seconds || 0) ? w : best), null);
  // One pill in one stretch: what its number is there. kind 'window': the worse landing of its windows (short: it is not
  // its longest one), or its longest window's share when the stretch is as long as every window; over (lands past
  // burn.over with burn there); approx (over half of the burn is provisional); stale (the stretch runs past the meter's
  // newest reading by more than staleAfter); cold (the slow lens on its longest window; never for a model's own pill).
  // kind 'balance': dollars an hour and the days the balance lasts at that pace. kind 'usd': list-price dollars only (no
  // meter, or a meter gone quiet). burning: anything of this pill in the stretch.
  function pillJudge(index, entry, from, to) {
    const burn = index.burn, pill = entry.pill, a = Math.max(from, burn.t0), b = Math.min(to, burn.asOf), hours = (b - a) / 3600;
    const dollars = rows => (rows && b > a ? burnSum(rows, burnCell(burn, a), burnCell(burn, b, true)) : [0, 0, 0]);
    const usd = dollars(entry.usd)[0];
    if (!entry.windows.length) {
      if (!entry.balance) return {kind: 'usd', usd, perHour: hours > 0 ? usd / hours : 0, burning: usd >= BURN_CENT, over: false, cold: null};
      const s = entry.balance.periods.reduce((all, p) => { const v = dollars(p); return [all[0] + v[0], all[1] + v[1], all[2] + v[2]]; }, [0, 0, 0]), spent = s[0] + s[1] + s[2], perHour = hours > 0 ? spent / hours : 0, left = entry.balance.reading?.remaining;
      return {kind: 'balance', usd: spent, perHour, outside: s[2], provisional: s[1], daysLeft: perHour > 0 && finite(left) ? left / perHour / 24 : null, remaining: left,
        burning: spent >= BURN_CENT, over: false, cold: null, stale: !!entry.balance.reading?.stale};
    }
    const longest = burnLongest(entry), judged = entry.windows.map(w => ({w, j: burnJudge(index, w, from, to)})).filter(x => x.j);
    const landings = judged.filter(x => x.j.lands !== null), main = landings.length ? landings.reduce((x, y) => (y.j.lands > x.j.lands ? y : x)) : judged.find(x => x.w === longest) || judged[0];
    const cold = pill.model ? null : burnCold(index, longest, to, to - from);
    const burning = judged.some(x => x.j.total.burn > 0) || usd > 0;
    if (!main) return {kind: 'window', window: longest, none: true, burning, over: false, cold, usd, stale: !!longest.reading?.stale};
    const j = main.j, stale = !!main.w.reading && (!finite(main.w.reading.at) || b > main.w.reading.at + burn.staleAfter);
    return {kind: 'window', window: main.w, short: main.w !== longest, ...j, over: burnOver(j.lands, burn.over) && j.burn > 0, approx: j.burn > 0 && j.provisional > j.burn / 2,
      stale, cold, burning, usd, pending: main.w.pending || null};
  }
  // Over the line: the figure as it is written (a whole percent) is past it, so "→ 100%" is never called too fast.
  const burnOver = (lands, over = 100) => finite(lands) && Math.round(lands) > over;
  // The shade's strength: faint just over the line, clear at 300 (Dan's own figure), full from 1,000.
  const burnAlpha = (lands, over = 100) => (burnOver(lands, over) ? 0.08 + 0.34 * Math.min(1, Math.log10(lands / over)) : 0);
  const burnColdAlpha = (lands, cold = 70) => (lands < cold ? 0.35 + 0.5 * Math.min(1, (cold - Math.max(0, lands)) / cold) : 0);
  // A pill's colour: its family's hue, lighter for its second and third account; a model's own pill (Fable) its own hue.
  function burnColor(pill, pills) {
    const accounts = [...new Set((pills || []).filter(p => p.family === pill.family).map(p => p.account))], n = Math.max(0, accounts.indexOf(pill.account));
    const scale = (pill.model && BURN_MODEL_COLORS[String(pill.model).toLowerCase()]) || BURN_COLORS[pill.family] || BURN_COLORS.other;
    return scale[n % scale.length];
  }
  const fmtLands = n => '→ ' + Math.round(n).toLocaleString('en-US') + '%';
  const fmtRate = perHour => (perHour >= 0.995 ? '$' + perHour.toFixed(perHour >= 100 ? 0 : 2) : perHour >= 0.01 ? '$' + perHour.toFixed(2) : perHour > 0 ? '<$0.01' : '$0') + '/h';
  const windowName = w => (!w ? '' : w.seconds === 18000 ? '5h' : w.seconds === 604800 ? 'week' : w.seconds >= 28 * 86400 ? 'month' : w.label || w.id);
  // What a pill says for a judged stretch: {text ('' when there is nothing to say), mark ('▲' over, '▼' cold, '')}.
  function pillWords(j) {
    if (!j) return {text: '', mark: ''};
    if (j.kind === 'usd') return {text: j.burning ? fmtRate(j.perHour) : '', mark: ''};
    if (j.kind === 'balance') return {text: j.burning ? fmtRate(j.perHour) + (j.daysLeft !== null ? ' · ' + (j.daysLeft >= 100 ? Math.round(j.daysLeft) : j.daysLeft.toFixed(1)) + ' d left' : '') : '', mark: ''};
    const mark = j.over ? '▲' : j.cold?.cold ? '▼' : '';
    if (j.none || !(j.burn > 0)) return {text: j.cold?.cold ? fmtLands(j.cold.lands) : '', mark};
    if (j.lands === null) return {text: (j.approx ? '~' : '') + Math.round(j.share) + '% of a ' + windowName(j.window), mark};
    return {text: (j.short ? windowName(j.window) + ' ' : '') + (j.approx ? '~' : '') + fmtLands(j.lands), mark};
  }
  const fmtPoints2 = n => (finite(n) ? (Math.abs(n) >= 10 ? n.toFixed(1) : n.toFixed(2)) : '—');
  // A pill's own explanation (its hover text): each window in words for the whole view (rest: pillJudge over it).
  function pillTitle(index, entry, from, to) {
    const burn = index.burn, pill = entry.pill, lines = [pill.name + (pill.plan ? ' · ' + pill.plan : '') + (pill.labels?.length > 1 ? ' · read as ' + pill.labels.join(' and ') : '')];
    const age = at => (burn.asOf - at < 90 ? 'at the view’s edge' : fmtDuration(burn.asOf - at) + ' before the view’s edge');
    if (pill.noMeter) lines.push(pill.noMeter.since ? 'No meter reading since ' + fmtClock(pill.noMeter.since) + ': list-price dollars only, never a percent.' : 'No meter reading: list-price dollars only, never a percent.');
    for (const w of entry.windows) {
      const j = burnJudge(index, w, from, to), cold = pill.model ? null : burnCold(index, w, to, to - from), r = w.reading || {}, bits = [];
      const head = (w.label || w.id) + (w.estimated ? ' (est.: our own calls at list prices)' : '');
      bits.push(head + ': ' + (finite(r.used) ? fmtPoints2(r.used) + '% used' : 'no meter reading in this view'));
      if (finite(r.resetsAt) && r.resetsAt > burn.asOf) bits.push('resets in ' + fmtDuration(r.resetsAt - burn.asOf));
      const apart = j ? [[pill.trips === null ? 0 : j.total.outside, ' outside the ledger'], [j.total.provisional, ' provisional']].filter(x => x[0] > 0.005).map(x => fmtPoints2(x[0]) + x[1]) : [];
      if (j && j.total.burn > 0) bits.push('this view burned ' + fmtPoints2(j.total.burn) + ' points' + (apart.length ? ' (' + apart.join(', ') + ')' : '') + (j.lands !== null ? ', ' + fmtLands(j.lands) : j.share !== null ? ', ' + Math.round(j.share) + '% of one ' + windowName(w) : ''));
      else if (finite(r.used)) bits.push('no burn in this view');
      if (cold) bits.push('the last day’s pace ' + fmtLands(cold.lands));
      if (finite(r.at)) bits.push((r.stale ? 'meter last read ' : 'meter read ') + age(r.at));
      if (finite(w.step)) bits.push('reports in steps of ' + (w.step >= 0.5 ? Math.round(w.step) : w.step.toFixed(2)));
      if (w.pending) bits.push(fmtInt(w.pending.trips) + ' call' + (w.pending.trips === 1 ? '' : 's') + ' not yet on the meter');
      lines.push(bits.join(' · '));
    }
    if (entry.balance) {
      const r = entry.balance.reading || {};
      lines.push((entry.balance.label || 'balance') + ': ' + (finite(r.remaining) ? fmtUsd(r.remaining) + ' left' : 'no meter reading in this view')
        + ' · no window, so no percent and no shade: dollars an hour, and the days it lasts at that pace'
        + (r.stale && finite(r.at) ? ' · last read ' + age(r.at) : ''));
    }
    if (pill.trips === null && entry.windows.length) lines.push('Nothing records which login a call used, so this is the login’s meter alone: its movement is spread evenly between readings.');
    if (pill.trips) lines.push(fmtInt(pill.trips) + ' round trip' + (pill.trips === 1 ? '' : 's') + ' in this view' + (pill.unpriced ? ' (' + fmtInt(pill.unpriced) + ' unpriced)' : ''));
    lines.push('→ N%: where the window lands if this pace keeps up to its reset. Over 100 it runs out early (▲); under ' + burn.cold + ' on the last day’s pace it is left unused (▼). Click: mute.');
    lines.push('The line under the pill is another thing: the meter itself, now.');
    return lines.join('\n');
  }

  // ---- the meter now: the line under each pill
  // A pill's number is where its window lands at a pace (above). The line under it is another thing, the subscription's
  // own meter now: what is used of the window that binds and when that resets, in Eastern time. It is read from pill.now
  // (pane_tokens._burn_now: the meter at the ledger's edge, burn.edge, the same whatever window the view shows), so it
  // never changes with the view, the granularity or the pointer; only an old reading's age moves, with the clock.
  const ZONE = 'America/New_York';
  let zoneClock = null;
  // A moment on New York's clock, compact: "2026-11-28 03:14 ET", or without its year "11-28 03:14 ET" (ET is Eastern time
  // as that date falls, EST or EDT). Where the zone's rules are not to be had, the moment in UTC, saying so.
  function fmtET(epoch, {date = true, year = true} = {}) {
    if (!finite(epoch)) return '—';
    const moment = new Date(epoch * 1000);
    try {
      zoneClock = zoneClock || new Intl.DateTimeFormat('en-US', {timeZone: ZONE, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'});
      const p = {};
      for (const part of zoneClock.formatToParts(moment)) p[part.type] = part.value;
      return (date ? (year ? p.year + '-' : '') + p.month + '-' + p.day + ' ' : '') + p.hour + ':' + p.minute + ' ET';
    } catch (_) {
      return (date ? (year ? moment.getUTCFullYear() + '-' : '') + pad(moment.getUTCMonth() + 1) + '-' + pad(moment.getUTCDate()) + ' ' : '') + pad(moment.getUTCHours()) + ':' + pad(moment.getUTCMinutes()) + ' UTC';
    }
  }
  // A window in a sentence: "the week", "the month".
  const windowWords = w => (!w ? '' : w.seconds === 18000 ? 'the five hours' : w.seconds === 86400 ? 'the day' : w.seconds === 604800 ? 'the week' : w.seconds >= 28 * 86400 ? 'the month' : 'its ' + (w.label || w.id) + ' window');
  // The window a subscription's line speaks of, the one that binds: of its windows longer than five hours (all of them
  // when none is), the one furthest used now; equally used, the longer.
  function meterWindow(windows) {
    const read = (windows || []).filter(w => finite(w.used)), long = read.filter(w => (w.seconds || 0) > 18000);
    return (long.length ? long : read).reduce((best, w) => (!best || w.used > best.used || (w.used === best.used && (w.seconds || 0) > (best.seconds || 0)) ? w : best), null);
  }
  // The meter a pill's line reads: pill.now ({windows} or {balance} as read in the day before the edge; else {since}: when
  // a meter of it was last read; or {split}: the pills it is read under now). From a server that does not send it yet, the
  // same made here from the pill's own newest readings when the view ends at the ledger's edge (`edge`: the answer's asOf),
  // where they are the same thing; in an earlier view, null: not known.
  function pillNow(burn, pill, edge) {
    if (pill.now) return pill.now;
    if (finite(edge) && burn.asOf < edge) return null;
    const at = finite(edge) ? edge : burn.asOf, read = r => at - r.at <= BURN_DAY, out = {};
    const windows = (pill.windows || []).map(w => ({id: w.id, label: w.label, seconds: w.seconds, unit: w.unit, limit: w.limit, model: w.model, estimated: w.estimated, ...w.reading}));
    const balance = pill.balance ? {id: pill.balance.id, label: pill.balance.label, kind: pill.balance.kind, ...pill.balance.reading} : null;
    if (windows.some(read)) out.windows = windows.filter(read);
    if (balance && read(balance)) out.balance = balance;
    if (!out.windows && !out.balance) out.since = [...windows, ...(balance ? [balance] : [])].reduce((newest, r) => Math.max(newest ?? r.at, r.at), null) ?? pill.noMeter?.since ?? null;
    return out;
  }
  const fmtUsed = percent => (!(percent > 0) ? '0%' : percent < 0.5 ? '<1%' : Math.round(percent) + '%');
  const METER_MEANING = ['This line is the meter itself, now: what is used of the window that binds (of those longer than five hours, the one furthest used) and when it resets, in Eastern time. It is the same in every view and under the pointer.',
    'The pill’s own number is another thing: → N% is where that window would land if the pace of this view, or of the bar you point at, kept up to its reset.'];
  // The ribbon's key, beside the timeline's heading: the two numbers a subscription shows, each said once.
  const BURN_KEY = '→ N%: where a subscription’s window lands at this pace · under each pill: what is used now, and when it resets (ET)';
  // The line under a pill at the moment `now`: {state, parts: [[class, words], …], text, title}. Compact, since seventeen
  // of them share a ribbon: "29% of the week · 11-29 16:00 ET" is what is used now and when the window resets (the year
  // only when the date is most of a year away; the reset to the nearest minute). state 'ok': read in the quarter-hour
  // before the ledger's edge (a cash balance: what is left, and that it has no reset); 'old': not read then, or its reset
  // has passed since, so the line says how old the reading is; 'none': no meter reading, said so, never a percent;
  // 'unknown': a server that does not send it for this view. The title says it all in words, with every window.
  function meterWords(burn, pill, now, edge) {
    edge = finite(burn.edge) ? burn.edge : edge;
    const meter = pillNow(burn, pill, edge), ago = at => fmtDuration(Math.max(0, now - at)) + ' ago', read = at => 'read ' + fmtET(at, {date: now - at > 72000});
    const when = at => fmtET(Math.round(at / 60) * 60, {year: Math.abs(at - now) > 300 * 86400}), whole = at => fmtET(Math.round(at / 60) * 60);
    const out = (state, parts, title) => ({state, parts, text: parts.map(p => p[1]).join(''), title: title.join('\n')});
    if (!meter) return out('unknown', [['tk-pdim', 'needs a pane-server restart']],
      [pill.name + ': this view ends before the ledger’s edge, and the pane server does not send the meter’s reading at the edge yet. Restart it once.']);
    const head = pill.name + ' now · the meter at the ledger’s edge (' + fmtET(edge, {date: false}) + ')' + (pill.plan ? ' · ' + pill.plan : '');
    const savedClock = x => x.saved ? 'saved · ' + (finite(x.observedAt) ? 'read ' : 'sampled ') + whole(x.at) : read(x.at);
    const w = meterWindow(meter.windows), b = meter.balance;
    if (w) {
      const passed = finite(w.resetsAt) && w.resetsAt <= now, old = !!w.stale || passed,
        used = (finite(w.used) ? fmtUsed(w.used) : 'figure not known') + ' of ' + windowWords(w), est = w.estimated ? ' (est.)' : '';
      const reset = !finite(w.resetsAt) ? 'no reset time' : passed ? 'has reset since' : when(w.resetsAt);
      const lines = meter.windows.map(x => (x.label || x.id) + ': ' + (finite(x.used) ? fmtPoints2(x.used) + '% used' : 'figure not known') + (x.estimated ? ' (an estimate: our own calls at list prices)' : '') + ' · ' + savedClock(x)
        + (x.stale ? ', ' + ago(x.at) : '') + ' · ' + (!finite(x.resetsAt) ? 'no reset time' : x.resetsAt <= now ? 'its reset (' + whole(x.resetsAt) + ') has passed since' : 'resets ' + whole(x.resetsAt) + ', in ' + fmtDuration(x.resetsAt - now))
        + (x.saved && finite(x.resetsAt) && x.resetsAt <= now ? ' · read at that time before the reset; has not been read since' : '')
        + (meter.windows.length > 1 && x === w ? ' · the one on the line' : ''));
      return out(old ? 'old' : 'ok', [['tk-pnow', used], ['tk-pdim', est + (w.saved ? ' · saved' : '') + (old ? ' ' + ago(w.at) : '') + ' · ' + reset]], [head, ...lines, ...METER_MEANING]);
    }
    if (b) {
      const old = !!b.stale, left = finite(b.remaining) ? fmtUsd(b.remaining) + ' left' : 'balance not known';
      return out(old ? 'old' : 'ok', [['tk-pnow', left], ['tk-pdim', (old ? ' ' + ago(b.at) : '') + ' · no reset']],
        [head, (b.label || 'balance') + ': ' + left + ' · ' + savedClock(b) + (old ? ', ' + ago(b.at) : '') + ' · a cash balance has no window and no reset, so no percent',
          'This line is the balance itself, now. It is the same in every view and under the pointer.', 'The pill’s own number is another thing: the dollars an hour of this view, or of the bar you point at, and the days the balance lasts at that pace.']);
    }
    if (Array.isArray(meter.split)) return out('none', [['tk-pdim', 'now metered as ' + meter.split.length + ' pill' + (meter.split.length === 1 ? '' : 's')]],
      [pill.name + ' had no meter reading in this view’s stretch, so it is one pill here. Now it is read as ' + meter.split.join(', ') + ': a view that ends now shows ' + (meter.split.length === 1 ? 'it' : 'them') + '.']);
    const since = meter.since;
    return out('none', [['tk-pdim', finite(since) ? 'no meter since ' + when(since) : 'no meter reading']],
      [pill.name + ' now: no meter reading' + (finite(since) ? ' since ' + whole(since) + ' (' + ago(since) + ')' : '') + '. Its calls show as list-price dollars only, never a percent.']);
  }
  // What the ribbon's ⓘ and "About this view" say of the burn: the measure, the two lines, and what was merged, left out,
  // or has no meter.
  function burnAbout(burn) {
    const out = ['Subscription burn: one pill per account (a model’s own weekly meter, Fable’s, is a pill of its own). The meter says how much (readings every five minutes), the ledger’s calls say when: between two readings the meter’s own movement is shared over that subscription’s calls by their value; a movement with none of our calls is “outside the ledger”; calls since the meter last moved are provisional (~). Nothing records which login a call used, so where a subscription has several logins each pill is that login’s meter alone, its movement spread evenly between readings. It counts every call on the subscription, whatever programs are selected.',
      '→ N% is where a window lands if a stretch’s pace keeps up to the window’s recorded reset: over ' + burn.over + ' it runs out early (the shade behind the bars); under ' + burn.cold + ' on the last day’s pace it is being left unused (the strip under the axis). These are the allocator’s own line and formula. The “points per subscription” cards above are another estimate (by family, on the last six hours’ rate): never read the two as one figure.',
      'Under each pill: the meter itself, now. What is used of the subscription’s window (the week, or the month; of several, the one furthest used, never the five-hour one) and when it resets, in Eastern time (ET: the month, the day and the time); a cash balance says what is left; a subscription without a meter reading says so; a reading that is old says how old. It is the reading at the ledger’s edge, the same whatever window, stretch or bar is in view. The pill’s → N% is where that window lands at a pace, and does change with them.'];
    const none = burn.pills.filter(p => p.noMeter).map(p => p.name), stale = burn.pills.filter(p => !p.noMeter && p.windows?.length && p.windows.every(w => w.reading.stale)).map(p => p.name);
    if (none.length) out.push('No meter reading in this span: ' + none.join(', ') + ' (list-price dollars only).');
    if (stale.length) out.push('Meter not read near the view’s edge: ' + stale.join(', ') + '.');
    for (const m of burn.merged || []) out.push('Merged: ' + m.provider + ' ' + m.labels.join(' + ') + ' as ' + m.as + ' (' + m.why + ').');
    for (const s of burn.skipped || []) out.push('Left out: ' + s.provider + ' ' + s.account + ' ' + s.window + ' (' + s.why + ').');
    out.push('Burn through ' + fmtClock(burn.asOf) + ', in ' + fmtDuration(burn.cell) + ' cells; a meter’s age is counted from there.');
    return out;
  }

  // ---- the pivot's column headers
  // A name longer than CODE_LIMIT characters would make its column as wide as itself, and a heat map is read whole only when
  // its columns are narrow. So a long name is shown as a short code read off its own words: the initials of what stands
  // before the first colon ("Conversation view: a deep audit…" → CV, "claude-sonnet-5-5" → CS55), small lowercase words
  // left out, one word alone as its first four letters, and a number added when two columns would read the same. The same
  // columns always give the same codes. One entry per column, in order: {code (null: the name is shown whole), full (the
  // name), title (the name and its detail: the hover text)}.
  const CODE_LIMIT = 16, CODE_LENGTH = 5;
  const SMALL_WORDS = new Set(['a', 'an', 'and', 'at', 'by', 'for', 'in', 'of', 'on', 'or', 'the', 'to', 'vs', 'with']);
  function codeFor(label) {
    const words = String(label).split(/:\s/)[0].match(/\p{L}+|\p{N}+/gu) || [], kept = words.filter(w => !SMALL_WORDS.has(w));
    const parts = kept.length >= 2 ? kept : words;
    if (parts.length === 1 && /^\p{L}/u.test(parts[0])) return parts[0].slice(0, 4).toUpperCase();
    return parts.map(w => (/^\p{N}/u.test(w) ? w.slice(0, 2) : w[0].toUpperCase())).join('').slice(0, CODE_LENGTH) || '?';
  }
  function columnCodes(columns, limit = CODE_LIMIT) {
    const name = c => String(c.label ?? ''), taken = new Set(columns.map(name).filter(text => text.length <= limit));
    return columns.map(c => {
      const full = name(c), title = full + (c.detail ? ' · ' + c.detail : '');
      if (full.length <= limit) return {code: null, full, title};
      const base = codeFor(full);
      let code = base;
      for (let n = 2; taken.has(code); n++) code = base + n;
      taken.add(code);
      return {code, full, title};
    });
  }

  // ---- axes
  function niceTicks(max, count = 4) {
    if (!(max > 0)) return [0];
    const raw = max / count, power = Math.pow(10, Math.floor(Math.log10(raw))), unit = raw / power;
    const step = (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 5 ? 5 : 10) * power, out = [];
    for (let v = 0; out.length < 12; v += step) { out.push(v); if (v >= max) break; }   // the last tick is at or above the peak
    return out;
  }
  const STEPS = [60, 300, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800, 1209600, 2592000];
  // Time ticks in the reader's zone: [{at, label}], dates at midnight.
  function timeTicks(from, to, want = 8) {
    const span = to - from, step = STEPS.find(s => span / s <= want) || STEPS[STEPS.length - 1], out = [];
    const start = new Date(from * 1000); start.setHours(0, 0, 0, 0);
    let at = start.getTime() / 1000;
    if (step < 86400) at += Math.ceil((from - at) / step) * step;
    for (let guard = 0; at < to && guard < 400; guard++) {
      if (at >= from) {
        const d = new Date(at * 1000), midnight = d.getHours() === 0 && d.getMinutes() === 0;
        out.push({at, label: step >= 86400 || midnight ? MONTHS[d.getMonth()] + ' ' + d.getDate() : pad(d.getHours()) + ':' + pad(d.getMinutes())});
      }
      if (step >= 86400) { const d = new Date(at * 1000); d.setDate(d.getDate() + Math.round(step / 86400)); at = d.getTime() / 1000; } else at += step;
    }
    return out;
  }

  // ---- what a view says about itself
  function selectionText(answer, state) {
    const programs = state?.programs ?? answer.request?.programs;
    const head = programs === 'quick' ? 'all quick programs' : programs === 'full' ? 'all full programs' : !Array.isArray(programs) ? 'all programs'
      : programs.map(p => (typeof p === 'string' ? p : p.label || p.key)).join(' + ');
    const filters = Object.entries(state?.filters || {}).filter(([, v]) => v.length).map(([dim, values]) => dim + ': ' + values.map(v => v.label || v.key).join(', '));
    return head + (filters.length ? ' · ' + filters.join(' · ') : '');
  }
  const modeText = mode => (mode === 'pieces' ? 'whole pieces' : 'in the window');
  // The caption every view and snapshot carries: window, mode, bucket, selection, as-of and rules.
  function caption(answer, state) {
    const w = answer.window;
    return [
      'Tokens · ' + selectionText(answer, state),
      fmtClock(w.from) + ' → ' + fmtClock(w.to) + ' (' + fmtZulu(w.from) + ' → ' + fmtZulu(w.to) + ', ' + fmtDuration(w.to - w.from) + ') · ' + modeText(w.mode)
        + ' · ' + fmtBucket(answer.bucket.seconds) + ' buckets',
      'Ledger through ' + fmtZulu(answer.asOf) + ' (' + answer.asOfSource + ') · line rules ' + (answer.rules || 'none: ' + (answer.linesNote || 'not labelled')),
    ];
  }
  // "About this view": what the numbers are and what they cannot say, in plain sentences with this answer's own counts.
  function honesty(answer) {
    const t = answer.totals, out = [], w = answer.window;
    out.push(w.mode === 'pieces'
      ? 'Whole pieces: every line with a round trip in the window is counted from its own first round trip, and work without a line session by session; never a whole program. '
        + fmtInt(answer.before?.trips) + ' round trips (' + fmtTokens(answer.before?.tokens) + ' tokens) are from before the window and are drawn lighter.'
      : 'In the window: the round trips whose recorded time falls in it, the same rule as oc.sh view --usage, so adjacent windows add up exactly.');
    out.push('Each round trip is filed whole in the bucket holding its start. ' + fmtInt(t.filedByRecordedTime) + ' had no recorded start and are filed at their recorded time (for Claude, the response’s end); '
      + (t.filedAtEdge ? fmtInt(t.filedAtEdge) + ' began outside the window and sit in its first or last bucket; ' : '') + fmtInt(t.longTrips) + ' ran over 15 minutes (⚑) and are filed at their start, never spread.');
    if (t.tokens > 0) out.push('Cache reads are ' + fmtShare(t.cacheRead, t.tokens) + ' of these tokens; the “without cache reads” switch shows the rest.');
    if (t.reasoningInOutput) out.push(fmtInt(t.reasoningInOutput) + ' round trips report no separate reasoning: Claude counts its thinking inside its output, so it reads “in output”, never zero and never twice.');
    if (t.usageUnknown || t.unpriced) out.push(fmtInt(t.usageUnknown) + ' round trips have unknown usage (counted as round trips, no tokens) and ' + fmtInt(t.unpriced) + ' have neither an API price nor GLM credits.');
    const rates = Object.keys(answer.rates || {});
    out.push(rates.length
      ? 'Points are estimates: each subscription’s meter burn over the six hours before the window’s end, shared out by API value (GLM by credits). Rates here: '
        + rates.map(f => familyName(f)).join(', ') + '. A subscription without a rate shows dollars or credits, never points; points of different subscriptions are not interchangeable.'
        + (answer.pointsUnchecked ? ' Part of this window is before the first meter reading: its points are an estimate, unchecked.' : '')
      : 'No meter readings calibrate this window’s end, so nothing is shown in points: dollars are API list value, not a bill.');
    if (!answer.linesAvailable) out.push('Lines are not shown: ' + (answer.linesNote || 'the ledger carries no line labels') + '. Programs and kinds of work are.');
    else out.push('Lines, kinds and components are the ledger’s stored labels (rules ' + answer.rules + '). A line comes from the unit a session’s title names; work that names none is “unplaced”, a Conductor or pre-pass base is “program-wide”, and neither is guessed into a line.');
    if (answer.forkliftSessions) out.push('A forklift’s own sessions count in the program it launched, as in oc.sh view --usage.');
    if (answer.bucket.adjusted) out.push('The ' + fmtBucket(answer.bucket.asked) + ' bucket would make too many bars for this range, so it is ' + fmtBucket(answer.bucket.seconds) + '.');
    if (answer.windowTotals?.outsideSelection) out.push(fmtInt(answer.windowTotals.outsideSelection) + ' round trips in this window are outside the selection.');
    if (answer.burn?.pills) out.push(...burnAbout(answer.burn));
    return out;
  }

  // ---- snapshot files
  const csvCell = v => (v === null || v === undefined ? '' : /[",\n]/.test(String(v)) ? '"' + String(v).replace(/"/g, '""') + '"' : String(v));
  const csv = rows => rows.map(r => r.map(csvCell).join(',')).join('\n') + '\n';
  const iso = epoch => new Date(epoch * 1000).toISOString().replace('.000Z', 'Z');
  // bucket × series, in the chosen measure; the caption rides in the first lines as comments.
  function csvTimeline(answer, state) {
    const measure = state.measure || 'tokens', layers = answer.series.map(s => seriesValues(s, measure, state.noCache));
    const rows = caption(answer, state).map(line => ['# ' + line]);
    rows.push(['# measure: ' + measureName(measure, state.noCache, state.family)]);
    rows.push(['bucket_start', 'bucket_start_utc', 'in_window', ...answer.series.map(s => s.label + (s.detail && s.tag !== 'value' ? ' · ' + s.detail : ''))]);
    for (let i = 0; i < answer.bucket.count; i++) {
      const at = answer.bucket.t0 + i * answer.bucket.seconds;
      rows.push([fmtClock(at, {seconds: true}), iso(at), at + answer.bucket.seconds > answer.window.from ? 1 : 0, ...layers.map(l => l[i])]);
    }
    return csv(rows);
  }
  function csvBreakdown(answer, state) {
    const families = Object.keys(answer.totals.cost?.families || {});
    const rows = caption(answer, state).map(line => ['# ' + line]);
    rows.push([answer.groupBy[0], 'detail', 'kind_of_row', 'round_trips', 'tokens', 'tokens_without_cache_reads', 'fresh', 'cache_read', 'cache_write', 'output',
      'reasoning', 'reasoning_in_output_trips', 'sessions', 'api_usd', 'glm_credits', 'unpriced_trips', ...families.map(f => 'points_' + f)]);
    for (const r of [...answer.rows, {...answer.totals, label: 'TOTAL', detail: '', tag: 'total'}]) {
      rows.push([r.label, r.detail || '', r.tag, r.trips, r.tokens, r.tokensNoCache, r.fresh, r.cacheRead, r.cacheWrite, r.output, r.reasoning, r.reasoningInOutput,
        r.sessions, r.usd, r.credits, r.unpriced, ...families.map(f => r.cost?.families?.[f]?.points ?? '')]);
    }
    return csv(rows);
  }
  function fileStem(answer, state) {
    const w = answer.window, stamp = e => iso(e).replace(/[-:]/g, '').slice(0, 13) + 'Z';
    const who = selectionText(answer, state).replace(/\[ap:([A-Z0-9]+)\]/g, '$1').replace(/[^A-Za-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40) || 'all';
    return 'tokens_' + stamp(w.from) + '_' + stamp(w.to) + '_' + (w.mode === 'pieces' ? 'pieces_' : '') + who;
  }

  return {SCHEMA, BUCKETS, DIMENSIONS, LINE_DIMENSIONS, NEXT, PRESETS, PALETTE, TAG_COLORS, CLASS_COLORS, CLASSES, KIND_COLORS,
    familyName, fmtTokens, fmtInt, fmtUsd, fmtPoints, fmtShare, fmtDuration, fmtBucket, fmtClock, fmtZulu, ageText, resolvePreset,
    buildRequest, compareWindow, REFRESH, PROBE, ON_SHOW, RETRY, AUTO, refreshChoice, pace, dueAt, fmtPace, nextCheck, ledgerWords,
    lookWords, refreshTitle, rowValue, fmtMeasure, measureName, seriesValues, stack, hitStack, splitIndex, segmentRows, colorOf,
    colorMap, CODE_LIMIT, columnCodes,
    BURN, BURN_SIZES, BURN_BANDS, BURN_COLORS, burnChoice, fmtBurn, burnAuto, burnPlan, burnStart, burnBuckets, burnIndex, burnJudge, burnCold, pillJudge,
    burnOver, burnAlpha, burnColdAlpha, burnColor, fmtLands, pillWords, pillTitle, burnAbout,
    fmtET, windowWords, meterWindow, pillNow, meterWords, BURN_KEY,
    niceTicks, timeTicks,
    selectionText, modeText, caption, honesty, csvTimeline, csvBreakdown, fileStem};
})();
globalThis.opcTokensCore = opcTokensCore;   // a top-level const is no property of the page: tokens.js finds it here
if (typeof module !== 'undefined' && module.exports) module.exports = opcTokensCore;
