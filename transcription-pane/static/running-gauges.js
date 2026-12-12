'use strict';

// The Running list's token gauges (desktop dictation pane, running-strip.js): at the left of every entry a tiny bar chart
// of that entry's tokens over one range, a bar per time bucket, stacked by seat role, running and finished on separate shared scales;
// over the list a one-line key (a colour per seat role drawn, then the range; its hover names them all, with the scales). One request serves every running gauge: POST /api/tokens
// asked with gauges (pane_tokens._gauges: the Tokens view's own fold by program and seat role, given whole), read again
// only when the ledger has another build. It follows the ledger as the Tokens band does, by tokens-core.js's own rule
// (PROBE, nextCheck), and has no timer of its own: the strip's tick drives it, so nothing is asked while the list is
// hidden, folded or empty, or the tab is away. A gauge's hover gives its tokens by seat role, each role split by model beside
// it (gauges.models; a server from before models names none, and the roles stand alone). Finished gauges use the existing fixed
// windows, one per distinct end, with the same range ending at each entry's last activity. Programs and worker trees use
// the same matchEntry path. The first half is DOM-free
// (Node tests it: tests/running-gauges.test.cjs).
const opcRunningGauges = (() => {
  const C = globalThis.opcTokensCore || (typeof require === 'function' ? require('./tokens-core.js') : null);
  const RANGE_KEY = 'pane_running_gauge_range_v1', HEIGHT = 14, MIN_BARS = 12, LINE = '#3a4660', INK = '#8794a8';
  // [id, label, seconds]: the Tokens pane's own relative presets.
  const RANGES = [['1h', '1 h', 3600], ['6h', '6 h', 21600], ['24h', '24 h', 86400], ['7d', '7 d', 604800], ['30d', '30 d', 2592000]];
  const rangeOf = id => RANGES.find(r => r[0] === id) || RANGES[2];
  // The bucket is automatic: the widest of the route's buckets that still gives a gauge at least twelve bars (5 min for an
  // hour, 15 min for six, an hour for a day, six hours for a week, a day for thirty days).
  const gaugeBucket = seconds => [...C.BUCKETS].reverse().find(size => seconds / size >= MIN_BARS) || C.BUCKETS[0];
  const gaugeRequest = id => ({schemaVersion: C.SCHEMA, last: rangeOf(id)[2], bucket: gaugeBucket(rangeOf(id)[2]), gauges: true});
  // Fixed windows already belong to the gauges route: the same duration and bucket, ending at this entry's last activity.
  const finishedRequest = (id, end) => ({schemaVersion: C.SCHEMA, from: end - rangeOf(id)[2], to: end, bucket: gaugeBucket(rangeOf(id)[2]), gauges: true});

  // ---- one colour for every seat role
  // The Tokens pane colours a seat-role split by rank in the view, so it has no colour of a role's own. These are its
  // twelve palette colours pinned to the twelve roles that lead a thirty-day view (so the key never reshuffles), a shade of
  // its own for every other role the ledger names, and the pane's own colour for what is missing (role unknown). A
  // Conductor fork (the Conductor at work for one return) sits right after Conductor, in the key and in every stack, in a
  // deeper shade of its blue: the two together are what "Conductor" meant before Conductors forked themselves.
  const P = C.PALETTE;
  const ROLE_COLORS = {Conductor: P[0], 'Conductor fork': '#2f6fc6', 'quick worker': P[1], implementer: P[2], helper: P[3], Manager: P[4], 'prompt author': P[5],
    'fork / forklift': P[6], RECON: P[7], consolidator: P[8], 'findings auditor': P[9], 'spec author': P[10], adjudicator: P[11],
    allocator: '#f08a5d', 'inbox agent': '#9be3de', 'test author': '#4fbf8b', 'step down implementer': '#b5ecc0', 'focused auditor': '#d2f28f',
    'adjudicator / verdict': '#a6def2', 'piece checker': '#7fb8cc', 'consolidation auditor': '#bcc8ff', 'pre-pass / base': '#2fa99b',
    'pre-pass fork': '#8fe3d8', 'test analyst': '#ffc59e', navigator: '#e07a3f', planner: '#c9a27e', 'prose worker': '#e6c3f7',
    'readiness reader': '#f7b3e6', 'strictness pass': '#c76fb0', 'series author': '#f5d0ee'};
  const SPARE = ['#d98880', '#85c1e9', '#f7dc6f', '#82e0aa', '#bb8fce', '#f0b27a', '#76d7c4', '#f1948a'];   // a role named later: by its name, so it keeps its colour
  const ROLE_ORDER = Object.keys(ROLE_COLORS);
  // @beacon[
  //   id=opc-pane@runningGauges.roleColor,
  //   slice_labels=opc-app-surface,opc-pane,
  //   kind=ast,
  //   comment=Map a ledger seat role to its stack color using the hardcoded 30-entry ROLE_COLORS table and SPARE hash fallback; matchEntry reads server g.standing lanes directly.,
  // ]
  function roleColor(role) {
    if (!role || role.tag === 'missing') return C.TAG_COLORS.missing;
    if (ROLE_COLORS[role.key]) return ROLE_COLORS[role.key];
    let hash = 0; for (const ch of String(role.key)) hash = (hash * 31 + ch.codePointAt(0)) >>> 0;
    return SPARE[hash % SPARE.length];
  }
  const roleName = role => (!role ? 'role unknown' : role.tag === 'missing' ? 'role unknown' : role.label || role.key);
  // The order of the key and of a bar's stack, bottom first: the table's, then other names, what is unknown last.
  function roleRank(role) {
    if (!role || role.tag === 'missing') return [2, 0, ''];
    const at = ROLE_ORDER.indexOf(role.key);
    return at < 0 ? [1, 0, String(role.key)] : [0, at, ''];
  }
  const byRank = (a, b) => { const x = roleRank(a), y = roleRank(b); return x[0] - y[0] || x[1] - y[1] || (x[2] < y[2] ? -1 : x[2] > y[2] ? 1 : 0); };

  // ---- one colour for every model, in this answer
  // The answer names its models largest first (gauges.models): the first twelve take these colours in that order, a later
  // one a colour by its name, and what is missing (model unknown) the pane's own colour. Its own palette, not the roles'.
  const MODEL_PALETTE = ['#f4a261', '#2a9d8f', '#e9c46a', '#8ab4f8', '#e76f51', '#b39ddb', '#90be6d', '#f28482', '#84a59d', '#ffd6a5', '#cdb4db', '#a0c4ff'];
  function modelColor(model, index) {
    if (!model || model.tag === 'missing') return C.TAG_COLORS.missing;
    if (index >= 0 && index < MODEL_PALETTE.length) return MODEL_PALETTE[index];
    let hash = 0; for (const ch of String(model.key)) hash = (hash * 31 + ch.codePointAt(0)) >>> 0;
    return SPARE[hash % SPARE.length];
  }
  const modelName = model => (!model || model.tag === 'missing' ? 'model unknown' : model.label || model.key);

  // ---- matching a row of the list to its ledger key
  // item.ledger is what sessions.js runningItems knows of the entry: {program: '[ap:CORE]'} for a program, {sessions: [ids]}
  // for a freestanding tree (a quick worker or fork with everything under it, the lead first). Returns what this answer
  // holds for it: state 'data' (tokens in the range: cells [bucket, role index, tokens]), 'empty' (the ledger holds it, with
  // no tokens in this range; last: its newest round trip), or 'unmatched' (why: 'no-key', 'not-yet': it started after the
  // ledger's edge, 'not-held': the ledger holds nothing for it since its cut). how: 'program', 'sessions', or 'standing':
  // a standing agent (the inbox agent, the allocator) is shown as its whole lane, every session of it in the range, with
  // what else this entry's own tree holds; own: this entry's own tokens. A standing agent's lane is the answer's own
  // g.standing key of its lead session (programOf(ids[0])): the payload names the standing lanes, never a title pattern.
  function matchEntry(item, answer) {
    const g = answer.gauges, ledger = item?.ledger || {}, known = g.known || {programs: {}, sessions: {}};
    const base = {state: 'unmatched', why: 'no-key', how: null, key: null, label: null, cells: [], models: [], tokens: 0, last: null, own: null, usageUnknown: 0, sessions: 0};
    const missing = extra => ({...base, ...extra, why: typeof item?.started === 'number' && typeof answer.asOf === 'number' && item.started > answer.asOf ? 'not-yet' : 'not-held'});
    if (typeof ledger.program === 'string' && ledger.program) {
      const key = ledger.program, program = g.programs[key], extra = {how: 'program', key, label: key};
      if (program) return {...base, ...extra, state: program.tokens > 0 ? 'data' : 'empty', why: null, cells: program.cells, models: program.models || [], tokens: program.tokens, usageUnknown: program.usageUnknown || 0, last: null};
      if (key in known.programs) return {...base, ...extra, state: 'empty', why: null, last: known.programs[key]};
      return missing(extra);
    }
    const ids = Array.isArray(ledger.sessions) ? ledger.sessions.filter(id => typeof id === 'string' && id) : [];
    if (!ids.length) return base;
    const found = ids.filter(id => g.sessions[id]), quiet = ids.filter(id => !g.sessions[id] && known.sessions[id]);
    const programOf = id => g.sessions[id]?.program ?? known.sessions[id]?.[1] ?? null;
    const lead = programOf(ids[0]);
    const lane = lead && g.standing?.[lead] ? lead : null;
    const own = found.reduce((sum, id) => sum + g.sessions[id].tokens, 0), newest = quiet.reduce((at, id) => Math.max(at, known.sessions[id][0]), 0) || null;
    const merged = new Map(), add = (bucket, role, tokens) => merged.set(bucket + ':' + role, [bucket, role, (merged.get(bucket + ':' + role)?.[2] || 0) + tokens]);
    const splits = new Map(), split = (role, model, tokens) => splits.set(role + ':' + model, [role, model, (splits.get(role + ':' + model)?.[2] || 0) + tokens]);
    const models = () => [...splits.values()].sort((a, b) => a[0] - b[0] || a[1] - b[1]);       // [role, model, tokens], as the cells merge
    if (lane) {
      const program = g.programs[lane], extra = {how: 'standing', key: lane, label: g.standing[lane], own, sessions: ids.length};
      for (const cell of program?.cells || []) add(cell[0], cell[1], cell[2]);
      for (const part of program?.models || []) split(part[0], part[1], part[2]);
      for (const id of found) if (g.sessions[id].program !== lane) for (const part of g.sessions[id].models || []) split(g.sessions[id].role, part[0], part[1]);
      for (const id of found) if (g.sessions[id].program !== lane) for (const cell of g.sessions[id].cells) add(cell[0], g.sessions[id].role, cell[1]);
      const cells = [...merged.values()].sort((a, b) => a[0] - b[0] || a[1] - b[1]), tokens = cells.reduce((sum, cell) => sum + cell[2], 0);
      if (tokens > 0) return {...base, ...extra, state: 'data', why: null, cells, models: models(), tokens, usageUnknown: program?.usageUnknown || 0};
      if (program || lane in known.programs || quiet.length) return {...base, ...extra, state: 'empty', why: null, last: known.programs[lane] ?? newest};
      return missing(extra);
    }
    const extra = {how: 'sessions', key: ids[0], label: ids.length === 1 ? 'its session' : 'its ' + ids.length + ' sessions', own, sessions: ids.length};
    for (const id of found) for (const cell of g.sessions[id].cells) add(cell[0], g.sessions[id].role, cell[1]);
    for (const id of found) for (const part of g.sessions[id].models || []) split(g.sessions[id].role, part[0], part[1]);
    if (found.length) return {...base, ...extra, state: 'data', why: null, cells: [...merged.values()].sort((a, b) => a[0] - b[0] || a[1] - b[1]), models: models(), tokens: own};
    if (quiet.length) return {...base, ...extra, state: 'empty', why: null, last: newest};
    return missing(extra);
  }

  // ---- bars and the one scale
  // One entry's bars: totals per bucket, each bucket's stack bottom first ([role index, tokens] in the key's order), the
  // largest bucket and the totals by role.
  function gaugeBars(match, answer) {
    const count = answer.bucket.count, roles = answer.gauges.roles, totals = new Array(count).fill(0), stacks = Array.from({length: count}, () => []), byRole = new Map();
    for (const [bucket, role, tokens] of match.cells || []) {
      if (!(bucket >= 0 && bucket < count) || !(tokens > 0)) continue;
      totals[bucket] += tokens; stacks[bucket].push([role, tokens]); byRole.set(role, (byRole.get(role) || 0) + tokens);
    }
    const split = new Map();       // role → model → tokens: each role's tokens by the model that spent them (none from an older server)
    for (const [role, model, tokens] of match.models || []) if (tokens > 0) { const by = split.get(role) || new Map(); by.set(model, (by.get(model) || 0) + tokens); split.set(role, by); }
    for (const stack of stacks) stack.sort((a, b) => byRank(roles[a[0]], roles[b[0]]) || a[0] - b[0]);
    let peak = -1; for (let i = 0; i < count; i++) if (totals[i] > 0 && (peak < 0 || totals[i] > totals[peak])) peak = i;
    return {count, totals, stacks, max: peak < 0 ? 0 : totals[peak], peak, total: totals.reduce((a, b) => a + b, 0),
      roles: [...byRole].map(([role, tokens]) => ({role, tokens, models: [...(split.get(role) || [])].map(([model, part]) => ({model, tokens: part})).sort((a, b) => b.tokens - a.tokens || a.model - b.model)})).sort((a, b) => byRank(roles[a.role], roles[b.role]) || a.role - b.role)};
  }
  // Every gauge shares one vertical scale, as the Tokens timeline's bars share one axis: a full-height bar is the largest
  // bucket of any entry listed, so a bar a tenth as tall is a tenth of the tokens.
  const sharedScale = list => list.reduce((max, bars) => Math.max(max, bars?.max || 0), 0);
  // One bar in whole pixels: [[role index, pixels], …] bottom first, adding up to the bar's height, which is its share of
  // `full` on the shared scale. A bucket with tokens is never drawn as nothing (one pixel at least); one without is no bar.
  function barPixels(stack, scale, full) {
    const total = (stack || []).reduce((sum, part) => sum + part[1], 0);
    if (!(total > 0) || !(scale > 0) || !(full > 0)) return [];
    const height = Math.max(1, Math.min(full, Math.round(total / scale * full)));
    const exact = stack.map(part => part[1] / total * height), out = stack.map((part, i) => [part[0], Math.floor(exact[i])]);
    const order = exact.map((value, i) => [value - Math.floor(value), i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
    for (let left = height - out.reduce((sum, part) => sum + part[1], 0), k = 0; left > 0; left--, k++) out[order[k % order.length][1]][1]++;
    return out.filter(part => part[1] > 0);
  }
  // A gauge's width in CSS pixels: a whole number of pixels a bar, wider bars when there are few.
  const barPitch = count => (count <= 14 ? 4 : count <= 20 ? 3 : 2);

  // ---- words
  const rangeWords = answer => 'last ' + (RANGES.find(r => r[2] === (answer.window.last ?? answer.window.to - answer.window.from))?.[1] || C.fmtDuration(answer.window.to - answer.window.from))
    + (answer.window.last === null ? ' ending ' + C.fmtClock(answer.window.to) : '') + ', a bar per ' + C.fmtBucket(answer.bucket.seconds);
  const scaleWords = (scale, answer) => (scale > 0 ? 'full bar = ' + C.fmtTokens(scale) + ' / ' + C.fmtBucket(answer.bucket.seconds) : 'no tokens in range');
  // What a gauge's hover says: {lines: [[class, text], …], roles: [{label, color, tokens, share, models: [{label, color, tokens, share}]}],
  // models: the entry's models, the largest first, each with its share of the entry}. The entry, the range,
  // the largest bucket and the total by seat role; or, plainly, why there is nothing to draw.
  function gaugeWords(item, match, bars, answer, scale, now) {
    const lines = [['rs-card-title', item.title || item.name || '(no name recorded)']], roles = [], models = [];
    lines.push(['rs-card-kind', 'Tokens · ' + rangeWords(answer) + ' · ledger through ' + C.fmtClock(answer.asOf) + ' (' + C.ageText(answer.asOf, now) + ')']);
    if (match.state === 'data') {
      const what = match.how === 'standing' ? match.label + ': every session of it in the range' + (match.own !== null ? ' (this one’s own: ' + C.fmtTokens(match.own) + ')' : '') : match.label;
      lines.push(['rs-card-line', 'Total ' + C.fmtTokens(match.tokens) + ' tokens (' + C.fmtInt(match.tokens) + ', cache reads included) · ' + what]);
      lines.push(['rs-card-line', 'Largest bar: ' + C.fmtTokens(bars.max) + ' in the ' + C.fmtBucket(answer.bucket.seconds) + ' from ' + C.fmtClock(answer.bucket.t0 + bars.peak * answer.bucket.seconds)]);
      const named = answer.gauges.models || [], byModel = new Map();
      const said = (m, tokens, whole) => ({label: modelName(named[m]), color: modelColor(named[m], m), tokens, share: C.fmtShare(tokens, whole)});
      for (const part of bars.roles) {
        roles.push({label: roleName(answer.gauges.roles[part.role]), color: roleColor(answer.gauges.roles[part.role]), tokens: part.tokens, share: C.fmtShare(part.tokens, bars.total),
          models: (part.models || []).map(m => said(m.model, m.tokens, part.tokens))});
        for (const m of part.models || []) byModel.set(m.model, (byModel.get(m.model) || 0) + m.tokens);
      }
      for (const [m, tokens] of [...byModel].sort((a, b) => b[1] - a[1] || a[0] - b[0])) models.push(said(m, tokens, bars.total));
      if (match.usageUnknown) lines.push(['rs-card-line', C.fmtInt(match.usageUnknown) + ' round trip' + (match.usageUnknown === 1 ? '' : 's') + ' of unknown usage: counted nowhere in these tokens']);
      lines.push(['rs-card-foot', (typeof item.endedAt === 'number' ? 'One scale for recently finished gauges, separate from running' : 'One scale for every gauge')
        + ': a full-height bar is ' + C.fmtTokens(scale) + ' in ' + C.fmtBucket(answer.bucket.seconds) + '.']);
    } else if (match.state === 'empty') {
      lines.push(['rs-card-line', 'No tokens in this range' + (match.how === 'standing' ? ' for ' + match.label : '') + ': an empty gauge.'
        + (match.last ? ' Its newest round trip in the ledger: ' + C.fmtClock(match.last) + '.' : '')
        + (match.usageUnknown ? ' ' + C.fmtInt(match.usageUnknown) + ' round trip' + (match.usageUnknown === 1 ? '' : 's') + ' of unknown usage.' : '')]);
    } else if (match.why === 'not-yet') {
      const due = C.dueAt(answer);
      lines.push(['rs-card-line', 'Not in the ledger yet: it started ' + C.fmtClock(item.started) + ', after the ledger’s edge (' + C.fmtClock(answer.asOf, {date: false}) + ').'
        + (due ? ' The next build is due ≈ ' + C.fmtClock(due, {date: false}) + '.' : '')]);
    } else if (match.why === 'not-held') {
      const k = answer.gauges.known || {};
      lines.push(['rs-card-line', 'Not matched: the ledger holds no round trip ' + (match.how === 'program' ? 'under ' + match.key + ' in the last ' + (k.programDays || 7) + ' days'
        : match.how === 'standing' ? 'of ' + match.label + ' in the last ' + (k.programDays || 7) + ' days' : 'of ' + match.label + ' in the last ' + (k.sessionDays || 3) + ' days') + '. Nothing is drawn.']);
    } else lines.push(['rs-card-line', 'Not matched: this row carries no program handle or session id the ledger files tokens under. Nothing is drawn.']);
    return {lines, roles, models};
  }
  const summaryWords = (match, answer) => 'Tokens, ' + rangeWords(answer) + ': ' + (match.state === 'data' ? C.fmtTokens(match.tokens) : match.state === 'empty' ? 'none in this range'
    : match.why === 'not-yet' ? 'not in the ledger yet' : 'not matched in the ledger');

  function errorText(reply) {
    if (!reply || !reply.status) return 'the pane server did not answer' + (reply?.error ? ' (' + reply.error + ')' : '');
    const said = typeof reply.data?.error === 'string' ? reply.data.error.trim() : '';
    if (reply.status === 404 || reply.status === 405 || (reply.status === 400 && /gauges/.test(said))) return 'the gauges need the pane server restarted once (it does not answer them yet)';
    return said || 'HTTP ' + reply.status + (reply.data ? '' : ' with no readable reply');
  }

  // @beacon[
  //   id=opc-pane@mountRunningGauges,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=The Running strip's token gauges: slot gives each running or finished row its canvas; sync(items, visible, finished) receives only finished rows showing, programs and worker trees alike through the same matchEntry; drop forgets a row; card gives its tokens by seat role and per-model bars. The running request stays gaugeRequest (last and bucket); finishedRequest uses the route's existing from/to support for the same duration ending at each endedAt. Equal ends share an answer. One request is in flight, including historical reads; the strip tick and tokens-core nextCheck/PROBE follow the ledger, with no extra timer. Fixed answers stay until their window or the ledger build changes; failures retain the last good numbers and retry after the existing minute, unsupported windows leave only a baseline. Hidden or folded lists ask nothing. Repaint matches ledger keys, draws the same seat-role stacks in whole device pixels and fits one shared role key; running gauges retain their own largest-bar scale, finished gauges share a separate largest-bar scale so they never flatten the live charts. Each model carries its own answer so role/model indexes and the hover's exact end time stay local to its window. Reads only.,
  // ]
  function mount(box, {list = box?.querySelector('.rs-list'), storage = globalThis.localStorage, transport = null, clock = () => Date.now() / 1000} = {}) {
    if (!box || !C) return null;
    const doc = box.ownerDocument || globalThis.document, win = doc?.defaultView || globalThis;
    const send = transport || (async body => {
      const response = await win.fetch('/api/tokens', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      return {status: response.status, data: await response.json().catch(() => null)};
    });
    const el = (tag, cls, text) => { const node = doc.createElement(tag); if (cls) node.className = cls; if (text !== undefined) node.textContent = text; return node; };
    let range = '24h'; try { range = rangeOf(storage?.getItem(RANGE_KEY))[0]; } catch (_) { /* display preference only */ }
    // answer: the last good one for the range shown; checked: when it was last known current; tried: the last attempt.
    const state = {range, answer: null, checked: 0, tried: 0, busy: false, error: null, seq: 0, offset: 0, reads: 0, checks: 0, shown: null, models: new Map(), scale: 0, key: [], unseen: {count: 0, tokens: 0}, fitted: 0};
    const finished = {items: [], kept: new Map(), scale: 0};
    state.finished = finished;
    const windowKey = item => JSON.stringify([state.range, item.endedAt]);
    const finishedEntry = item => finished.kept.get(windowKey(item));
    const slots = new Map();
    const now = () => clock() + state.offset;
    let key = box.querySelector('.rs-key');
    if (!key) { key = el('div', 'rs-key'); key.hidden = true; if (list?.parentNode === box && box.insertBefore) box.insertBefore(key, list); else box.append(key); }
    const swatches = el('span', 'rs-key-roles'), more = el('span', 'rs-key-more'), note = el('span', 'rs-key-note'), select = el('select', 'rs-range');
    more.hidden = true; note.hidden = true; more.title = 'More seat roles are drawn than fit on this line: hover the key for all of them.';
    const RANGE_TITLE = 'The range every gauge shows: running up to the ledger’s newest build, recently finished up to each entry’s last activity. A bar is 5 min for 1 h, 15 min for 6 h, 1 h for 24 h, 6 h for 7 d and a day for 30 d.';
    for (const [id, label] of RANGES) { const option = el('option', '', label); option.value = id; select.append(option); }
    select.value = state.range; select.setAttribute('aria-label', 'Range of the token gauges');
    select.title = RANGE_TITLE;
    select.onchange = () => setRange(select.value);
    key.replaceChildren(swatches, note, select);

    const good = reply => reply?.status === 200 && reply.data?.schemaVersion === C.SCHEMA && reply.data.status === 'ok';
    async function ask(body) { try { return await send(body); } catch (e) { return {status: 0, data: null, error: e?.message || String(e)}; } }
    // The gauges' one read, for the range shown now. A range changed meanwhile is read next; a failed read keeps what it had.
    async function read() {
      const mine = ++state.seq, asked = state.range;
      state.busy = true; state.tried = now(); state.reads++;
      const reply = await ask(gaugeRequest(asked));
      state.busy = false;
      if (mine !== state.seq || asked !== state.range) return read();
      if (good(reply) && reply.data.gauges && reply.data.bucket) {
        if (typeof reply.data.servedAt === 'number') state.offset = reply.data.servedAt / 1000 - clock();
        state.answer = reply.data; state.error = null; state.checked = state.tried = now();
      } else state.error = errorText(reply);
      state.shown = null; repaint();
      pumpFinished();
      return state.answer;
    }
    // The light check: the Tokens band's own small question, kept by the route until the next build.
    async function check() {
      state.busy = true; state.tried = now(); state.checks++;
      const reply = await ask(C.PROBE), was = state.error;
      state.busy = false;
      if (!good(reply) || typeof reply.data.asOf !== 'number') state.error = errorText(reply);
      else {
        if (typeof reply.data.servedAt === 'number') state.offset = reply.data.servedAt / 1000 - clock();
        state.error = null;
        if (state.answer && reply.data.asOf === state.answer.asOf) state.checked = state.tried = now();
        else return read();
      }
      if (was !== state.error) { state.shown = null; repaint(); }
      pumpFinished();
      return state.answer;
    }
    // No second follower or timer: drain the visible fixed windows serially after the running read, and revisit them on a
    // new build. A collapsed finished section contributes none. Exact window readback also handles an older server that
    // answers the flag but does not understand historical windows: never draw today's numbers as yesterday's.
    async function pumpFinished() {
      if (state.busy || !state.visible || !state.answer) return;
      const entry = [...finished.kept.values()].find(e => (!e.answer || e.checkedAsOf !== state.answer.asOf)
        && (!e.tried || now() - e.tried >= C.RETRY || !e.error));
      if (!entry) return;
      const mine = state.seq;
      state.busy = true; entry.tried = now();
      const reply = await ask(entry.request);
      state.busy = false;
      if (mine !== state.seq) { if (state.visible) return read(); return; }
      if (!finished.kept.has(entry.key)) { pumpFinished(); return; }
      if (good(reply) && reply.data.gauges && reply.data.bucket && reply.data.window?.from === entry.request.from && reply.data.window?.to === entry.request.to) {
        entry.answer = reply.data; entry.error = null; entry.checkedAsOf = state.answer.asOf;
      } else entry.error = good(reply) ? 'the pane server does not answer finished windows yet'
        : reply?.status === 400 && typeof reply.data?.error === 'string' ? reply.data.error : errorText(reply);
      state.shown = null; repaint();
      pumpFinished();
    }
    function setRange(id) {
      state.range = rangeOf(id)[0]; select.value = state.range;
      try { storage?.setItem(RANGE_KEY, state.range); } catch (_) { /* display preference only */ }
      state.answer = null; state.error = null; state.shown = null; state.seq++;
      finished.kept.clear();
      keepFinished(finished.items);
      repaint();
      return state.busy ? null : read();
    }
    function slot(entry) {
      let canvas = slots.get(entry);
      if (!canvas) { canvas = el('canvas', 'rs-gauge'); canvas.setAttribute('role', 'img'); canvas.dataset.state = 'wait'; canvas.setAttribute('aria-label', 'Tokens: reading the ledger'); slots.set(entry, canvas); size(canvas, 25); }
      return canvas;
    }
    const drop = entry => { slots.delete(entry); state.models.delete(entry); };
    const ratioOf = () => Math.max(1, Math.min(3, win.devicePixelRatio || 1));
    function size(canvas, count) {
      const width = count * barPitch(count), ratio = ratioOf();
      canvas.width = Math.round(width * ratio); canvas.height = Math.round(HEIGHT * ratio);
      if (canvas.style) { canvas.style.width = width + 'px'; canvas.style.height = HEIGHT + 'px'; }
      return {width, ratio};
    }
    function draw(canvas, model) {
      const count = model?.answer?.bucket.count || state.answer?.bucket.count || 25, {ratio} = size(canvas, count);
      const ctx = typeof canvas.getContext === 'function' ? canvas.getContext('2d') : null, W = canvas.width, H = canvas.height;
      if (!ctx) return;
      ctx.clearRect(0, 0, W, H);
      const state_ = canvas.dataset.state;
      ctx.fillStyle = state_ === 'unmatched' ? INK : LINE;
      if (state_ === 'unmatched') { for (let x = 0; x < W; x += Math.round(4 * ratio)) ctx.fillRect(x, H - 1, Math.round(2 * ratio), 1); }   // a dashed baseline: nothing held to draw
      else ctx.fillRect(0, H - 1, W, 1);
      if (!model?.pixels || state_ !== 'data') return;
      const pitch = barPitch(count) * ratio, gap = pitch >= 3 ? 1 : 0, roles = model.answer.gauges.roles;
      for (let i = 0; i < count; i++) {
        const x0 = Math.round(i * pitch), x1 = Math.round((i + 1) * pitch) - gap;
        let y = H;
        for (const [role, pixels] of model.pixels[i]) { ctx.fillStyle = roleColor(roles[role]); y -= pixels; ctx.fillRect(x0, y, Math.max(1, x1 - x0), pixels); }
      }
    }
    // The key is one line and never takes the list's room: the roles that have a pixel in some gauge, the most drawn first,
    // as many as fit, then +N for the rest (the key's hover names them all). Fitted again when the section's width changes.
    function fit() {
      const items = [...swatches.children].filter(node => node !== more);
      state.fitted = swatches.clientWidth || 0;
      for (const node of items) node.hidden = false;
      more.hidden = true;
      if (!state.fitted) return;                       // not laid out (hidden, or a page without layout): every role named
      for (let keep = items.length; keep > 0 && swatches.scrollWidth > swatches.clientWidth;) { items[--keep].hidden = true; more.hidden = false; more.textContent = '+' + (items.length - keep); }
    }
    // Match, scale and draw: only when the answer, the entries' keys, the error or the pixel ratio changed.
    function repaint(items = state.items || []) {
      state.items = items;
      const a = state.answer, identity = item => [item.key, item.ledger || null, item.started ?? null, item.name, item.endedAt ?? null];
      const signature = JSON.stringify([a ? [a.asOf, a.window.last, a.bucket.seconds] : null, state.error, state.range, ratioOf(), items.map(identity),
        finished.items.map(item => [...identity(item), finishedEntry(item)?.answer?.asOf, finishedEntry(item)?.error])]);
      if (signature === state.shown) return false;
      state.shown = signature; state.models.clear();
      const matchModel = (item, answer) => { const match = matchEntry(item, answer); state.models.set(item.key, {item, answer, match, bars: match.state === 'data' ? gaugeBars(match, answer) : null, pixels: null}); };
      if (a) for (const item of items) matchModel(item, a);
      state.scale = sharedScale([...state.models.values()].map(model => model.bars));
      for (const item of finished.items) { const answer = finishedEntry(item)?.answer; if (answer) matchModel(item, answer); }
      finished.scale = sharedScale(finished.items.map(item => state.models.get(item.key)?.bars));
      const full = Math.round(HEIGHT * ratioOf()), drawn = new Map(), held = new Map();     // per role: pixels in all gauges; tokens in all entries
      for (const model of state.models.values()) {
        if (!model.bars) continue;
        model.scale = typeof model.item.endedAt === 'number' ? finished.scale : state.scale;
        model.pixels = model.bars.stacks.map(stack => barPixels(stack, model.scale, full));
        const roles = model.answer.gauges.roles;
        for (const bar of model.pixels) for (const [index, pixels] of bar) { const role = roles[index], own = drawn.get(role.key) || {role, pixels: 0}; own.pixels += pixels; drawn.set(role.key, own); }
        for (const part of model.bars.roles) { const key = roles[part.role].key; held.set(key, (held.get(key) || 0) + part.tokens); }
      }
      for (const item of [...items, ...finished.items]) {
        const canvas = slots.get(item.key), model = state.models.get(item.key); if (!canvas) continue;
        const error = typeof item.endedAt === 'number' ? finishedEntry(item)?.error : state.error;
        canvas.dataset.state = !model ? (error ? 'error' : 'wait') : model.match.state;
        canvas.dataset.tokens = model ? String(model.match.tokens) : '';
        canvas.setAttribute('aria-label', !model ? 'Tokens: ' + (error || 'reading the ledger') : summaryWords(model.match, model.answer));
        draw(canvas, model);
      }
      state.key = [...drawn.values()].sort((x, y) => y.pixels - x.pixels || byRank(x.role, y.role)).map(part => ({...part, tokens: held.get(part.role.key) || 0}));
      const unseen = [...held].filter(([role]) => !drawn.has(role));
      state.unseen = {count: unseen.length, tokens: unseen.reduce((sum, part) => sum + part[1], 0)};
      swatches.replaceChildren(...state.key.map(({role}) => { const item = el('span', 'rs-key-item'), mark = el('i', 'rs-swatch'); mark.style.background = roleColor(role); item.dataset.role = role.key; item.append(mark, el('span', '', roleName(role))); return item; }), more);
      note.textContent = state.error ? (a ? '⚠' : '⚠ ' + state.error) : !a ? 'reading the ledger…' : '';
      note.hidden = !note.textContent; note.dataset.state = state.error ? 'error' : !a ? 'wait' : 'ok';
      note.title = state.error && a ? 'The last read failed: ' + state.error + '. These are the last good numbers, the ledger through ' + C.fmtClock(a.asOf) + '.' : '';
      select.title = RANGE_TITLE + (a ? ' Every ' + (finished.items.length ? 'running ' : '') + 'gauge shares one scale: ' + scaleWords(state.scale, a)
        + (finished.items.length ? '. Recently finished gauges share a separate scale: ' + scaleWords(finished.scale, a) : '') + '. Ledger through ' + C.fmtClock(a.asOf) + '.' : '');
      fit();                                           // last: the note's own width is settled
      return true;
    }
    // Called by the strip on its every tick. visible: the list is laid out with entries. Hidden: nothing asked or drawn.
    function keepFinished(items) {
      finished.items = items;
      const keys = new Set();
      for (const item of items) {
        const key = windowKey(item); keys.add(key);
        if (!finished.kept.has(key)) finished.kept.set(key, {key, request: finishedRequest(state.range, item.endedAt), answer: null, tried: 0, error: null, checkedAsOf: null});
      }
      for (const key of finished.kept.keys()) if (!keys.has(key)) finished.kept.delete(key);
    }
    function sync(items, visible, ended = []) {
      const on = !!visible && (items.length > 0 || ended.length > 0) && (!list?.getClientRects || list.getClientRects().length > 0);
      state.visible = on;
      key.hidden = !on;
      if (!on) return false;
      keepFinished(ended);
      if (!state.busy) {
        const at = now();
        if (!state.answer) { if (!state.tried || at - state.tried >= C.RETRY) read(); }
        else { const next = C.nextCheck('auto', {checked: state.checked, tried: state.tried, due: C.dueAt(state.answer)}); if (next !== null && at >= next) check(); }
      }
      const painted = repaint(items);
      pumpFinished();
      if (!painted && (swatches.clientWidth || 0) !== state.fitted) fit();
      return painted;
    }
    // The key's own hover, as nodes for the strip's card: the range, the one scale, then every role drawn with its colour and
    // its tokens in the entries listed, the most drawn first.
    function keyCard() {
      const a = state.answer;
      if (!a) return [el('div', 'rs-card-line', 'Token gauges: ' + (state.error || 'reading the ledger…'))];
      const out = [el('div', 'rs-card-title', 'Token gauges: the key'),
        el('div', 'rs-card-kind', 'Each entry’s tokens over the ' + rangeWords(a) + ', stacked by seat role · ledger through ' + C.fmtClock(a.asOf) + ' (' + C.ageText(a.asOf, now()) + ')'),
        el('div', 'rs-card-line', 'One scale for every ' + (finished.items.length ? 'running ' : '') + 'gauge: ' + scaleWords(state.scale, a)
          + ', the largest bar of any ' + (finished.items.length ? 'running ' : '') + 'entry listed, so a bar a tenth as tall is a tenth of the tokens. Cache reads are counted, as in the Tokens pane.')];
      if (finished.items.length) out.push(el('div', 'rs-card-line', 'Recently finished: the same duration ending at each program’s last activity, on their own shared scale (' + scaleWords(finished.scale, a) + '). Role totals below include both lists.'));
      const total = state.key.reduce((sum, part) => sum + part.tokens, 0) + state.unseen.tokens;
      for (const part of state.key) { const row = el('div', 'rs-card-role'), mark = el('i', 'rs-swatch'); mark.style.background = roleColor(part.role); row.append(mark, el('span', '', roleName(part.role) + ' ' + C.fmtTokens(part.tokens) + ' · ' + C.fmtShare(part.tokens, total))); out.push(row); }
      if (state.unseen.count) out.push(el('div', 'rs-card-line', state.unseen.count + ' more role' + (state.unseen.count === 1 ? ' holds ' : 's hold ') + C.fmtTokens(state.unseen.tokens) + ' without a pixel of their own; a gauge’s hover lists every role of its entry.'));
      out.push(el('div', 'rs-card-foot', 'Hover a gauge for one entry’s own numbers.'));
      if (state.error) out.push(el('div', 'rs-card-line', '⚠ The last read failed (' + state.error + '): these are the last good numbers.'));
      return out;
    }
    // A gauge's hover, as nodes for the strip's own card; null when there is nothing to say yet.
    function card(entry) {
      const model = state.models.get(entry), item = finished.items.find(item => item.key === entry), error = item ? finishedEntry(item)?.error : state.error;
      if (!model) return [el('div', 'rs-card-line', 'Token gauge: ' + (error || 'reading the ledger…'))];
      const words = gaugeWords(model.item, model.match, model.bars, model.answer, model.scale ?? state.scale, now()), out = [];
      for (const [cls, text] of words.lines.filter(line => line[0] !== 'rs-card-foot')) out.push(el('div', cls, text));
      // By seat role; when the answer names models, each role's bar beside it in the card's free room (as long as its share
      // of the largest role, split by the models that spent it) and the models' key under them, which never widens the card.
      const widest = words.roles.reduce((max, role) => Math.max(max, role.tokens), 0), grid = words.models.length ? el('div', 'rs-card-roles') : null;
      for (const role of words.roles) {
        const row = el('div', 'rs-card-role'), mark = el('i', 'rs-swatch'); mark.style.background = role.color; row.append(mark, el('span', '', role.label + ' ' + C.fmtTokens(role.tokens) + ' · ' + role.share));
        if (!grid) { out.push(row); continue; }
        const bar = el('div', 'rs-card-mbar'), fill = el('div', 'rs-card-mfill');
        bar.setAttribute('role', 'img'); bar.setAttribute('aria-label', role.label + ' by model: ' + role.models.map(m => m.label + ' ' + C.fmtTokens(m.tokens) + ' (' + m.share + ')').join(', '));
        fill.style.width = (widest > 0 ? 100 * role.tokens / widest : 0).toFixed(2) + '%';
        for (const m of role.models) { const part = el('i', 'rs-card-mseg'); part.style.background = m.color; part.style.width = (role.tokens > 0 ? 100 * m.tokens / role.tokens : 0).toFixed(3) + '%'; fill.append(part); }
        bar.append(fill); grid.append(row, bar);
      }
      if (grid) {
        const legend = el('div', 'rs-card-mkey'); legend.append(el('span', 'rs-card-mkey-head', 'Models'));
        for (const m of words.models) { const entry = el('span', 'rs-card-mkey-item'), mark = el('i', 'rs-swatch'); mark.style.background = m.color; entry.append(mark, el('span', '', m.label + ' ' + m.share)); legend.append(entry); }
        out.push(grid, legend);
      }
      for (const [cls, text] of words.lines.filter(line => line[0] === 'rs-card-foot')) out.push(el('div', cls, text));
      if (error) out.push(el('div', 'rs-card-line', '⚠ The last read failed (' + error + '): these are the last good numbers.'));
      return out;
    }
    return {state, slot, drop, sync, repaint, card, keyCard, read, check, setRange, key, select, roles: swatches, model: entry => state.models.get(entry) || null};
  }

  return {RANGES, RANGE_KEY, HEIGHT, ROLE_COLORS, rangeOf, gaugeBucket, gaugeRequest, finishedRequest, roleColor, roleName, matchEntry, gaugeBars, sharedScale, barPixels, barPitch,
    rangeWords, scaleWords, gaugeWords, summaryWords, MODEL_PALETTE, modelColor, modelName, mount};
})();
globalThis.opcRunningGauges = opcRunningGauges;
if (typeof module !== 'undefined' && module.exports) module.exports = opcRunningGauges;
