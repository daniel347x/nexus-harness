'use strict';

// 📊 Tokens, the DOM-free half: how a request is built from the pane's choices, how numbers and times are written, how
// series stack, what the snapshot files hold and what the "about this view" panel says. Nothing here reads the page or the
// network, so Node tests it directly (tests/tokens-core.test.cjs); static/tokens.js draws with it.
const opcTokensCore = (() => {
  const SCHEMA = 1;
  const BUCKETS = [30, 60, 300, 900, 3600, 21600, 86400];
  const DIMENSIONS = [
    ['program', 'Program'], ['shape', 'Quick or full'], ['line', 'Line'], ['kind', 'Kind of work'], ['component', 'Component'],
    ['row', 'Session type'], ['role', 'Seat role'], ['session', 'Session'], ['model', 'Model'], ['level', 'Thinking level'],
    ['family', 'Subscription'], ['provider', 'Provider'], ['account', 'Account'], ['phase', 'Phase'], ['leg', 'Leg'],
    ['backend', 'Backend'], ['hour', 'Hour of day']];
  const LINE_DIMENSIONS = ['shape', 'line', 'component'];
  // Where a click on a row leads: the row becomes a filter and the split moves one level down.
  const NEXT = {program: 'line', shape: 'program', line: 'component', component: 'session', kind: 'component', row: 'session',
    role: 'session', model: 'level', level: 'model', family: 'model', provider: 'model', account: 'model', phase: 'session',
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
  const FAMILY_NAMES = {claude: 'Claude', chatgpt: 'ChatGPT', grok: 'Grok', kimi: 'Kimi', glm: 'GLM', go: 'Go / DeepSeek',
    openrouter: 'OpenRouter', ollama: 'Ollama', cmdcode: 'Command Code', opendesign: 'Open Design', other: 'Unknown provider'};
  const familyName = f => FAMILY_NAMES[f] || String(f || '').replace(/^provider:/, '');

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
    niceTicks, timeTicks,
    selectionText, modeText, caption, honesty, csvTimeline, csvBreakdown, fileStem};
})();
globalThis.opcTokensCore = opcTokensCore;   // a top-level const is no property of the page: tokens.js finds it here
if (typeof module !== 'undefined' && module.exports) module.exports = opcTokensCore;
