'use strict';

// ⚖️ The Desk's decisions: every ruling the Desk has written (every outcome and state, newest first), from
// `oc.sh desk history --json` through GET /api/desk/history. The sheet never changes a ruling's decision; its one action
// asks the Desk for a report through the fixed explicit-id command, which writes only the ruling's report field.
// One host-neutral component, as boom.js is: a host hands it an element and callbacks (transport, open, close, clock,
// explain, markdown, storage, dense) and it owns only its own windows, filters and payloads; never View's history, a
// conversation, a draft or the Send target. A handle opened from it goes to the host's opener. Today's host is View's
// full-frame sheet (glimpse.js, ⋯ → ⚖️ Desk decisions, on the desktop and the phone alike).
// The data is each ruling file's record as oc_desk.read_rulings parses it (spec UPUFQU §2.5): this file only lays it
// out. Every ruling is level 5 (a proxy ruling, not Dan's); its rests_on and its quoted grill notes carry the level of
// each piece of evidence (1 Dan's own words … 6 Dan's Anchor Docks), shown as badges; a ruling without such data shows none.
const opcDeskHistory = (() => {
  const meta = () => (typeof globalThis.opcAppMetadata?.get === 'function' ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata);
  const SCHEMA = 1, TICK_MS = 15000, STORE_KEY = 'pane_desk_history_v1';
  const WINDOWS = [['1h', 'Hour', 3600e3], ['6h', '6 h', 6 * 3600e3], ['24h', 'Day', 86400e3], ['7d', 'Week', 7 * 86400e3], ['all', 'All', Infinity], ['one', 'One', Infinity]];
  const OUTCOMES = [
    ['settled', 'Settled', 'ruled for Dan and sent to the program'],
    ['going-ahead', 'Going ahead', 'provisional: sent, and Dan asked whether it still holds'],
    ['decided', 'Decided', 'the Desk\'s own call as the Manager: no words of Dan\'s needed'],
    ['to-dan', 'Card for Dan', 'the question waits on Dan, with a recommended answer'],
    ['to-manager', 'To the Manager', 'passed up to the Manager, at the Desk\'s discretion; Dan sees it either way'],
    ['parked', 'Parked', 'nothing sent: a notice needing no answer, or held for the primary\'s own word'],
    ['returned', 'Returned', 'handed back to the asker: the lookup or the decision is its own'],
  ];
  const STATES = [['active', 'Active'], ['answered', 'Answered'], ['confirmed', 'Confirmed'], ['overruled', 'Overruled'], ['wiped', 'Wiped']];
  const LEVELS = {1: 'Dan\'s own words', 2: 'the Manager\'s Anchor Points', 3: 'program records', 4: 'claims', 5: 'Desk rulings', 6: 'Dan\'s Anchor Docks'};
  const EVIDENCE = [['any', 'Any evidence'], ['l1', 'Rests on Dan\'s own words (L1)'], ['lower', 'Quoted words below L1 only'], ['none', 'No quoted words']];
  const FILTERS = {since: '6h', outcomes: [], state: '', program: '', evidence: 'any', text: '', sentToYou: false};

  // ---- time: the server's clock (servedAt) ages what the phone shows, as in Boom
  const known = ms => typeof ms === 'number' && Number.isFinite(ms) && ms > 0;
  const millis = v => { if (known(v)) return v; const t = typeof v === 'string' ? Date.parse(v) : NaN; return Number.isFinite(t) ? t : null; };
  function ago(ms, now) {
    if (!known(ms)) return 'time unknown';
    const s = Math.max(0, Math.round((now - ms) / 1000));
    if (s < 45) return 'just now';
    const m = Math.round(s / 60);
    if (m < 60) return m + ' min ago';
    const h = Math.floor(m / 60);
    if (h < 24) return h + ' h' + (h < 6 && m % 60 ? ' ' + (m % 60) + ' min' : '') + ' ago';
    return Math.floor(h / 24) + ' d ago';
  }
  function clockText(ms, now) {
    if (!known(ms)) return 'unknown';
    const at = new Date(ms), today = new Date(now), day = d => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    const time = at.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}), days = Math.round((day(today) - day(at)) / 86400000);
    if (days <= 0) return time;
    if (days === 1) return 'yesterday ' + time;
    if (days < 7) return at.toLocaleDateString([], {weekday: 'short'}) + ' ' + time;
    return at.toLocaleDateString([], {month: 'short', day: 'numeric'}) + ' ' + time;
  }
  const spanOf = since => (WINDOWS.find(w => w[0] === since) || WINDOWS[1])[2];
  const written = r => millis(r?.written?.at);
  const programOf = r => (typeof r?.item?.program === 'string' && r.item.program) || 'none';
  const usable = data => !!data && data.schemaVersion === SCHEMA && data.ok === true && Array.isArray(data.rulings);
  // The metadata authority supplies the Desk's ID grammar, including its unbounded sequence width.
  const rulingId = value => {
    const id = String(value || '').trim().toUpperCase();
    const memory = meta().identities.memory;
    return new RegExp(memory.patterns?.DR || ('^' + memory.pattern + '$')).test(id) ? id : '';
  };

  // @beacon[
  //   id=opc-pane@deskReachedManager,
  //   slice_labels=opc-pane,opc-memory,
  //   kind=ast,
  //   comment=The single routing predicate for the Desk card's information icon and Sent to you filter: to-dan or to-manager or strict show_dan true. A closed card still reached the Manager; the sent line alone records delivery.,
  // ]
  function reachedManager(r) {
    return r?.outcome === 'to-dan' || r?.outcome === 'to-manager' || r?.show_dan === true;
  }
  function cardNature(r) {
    if (r?.outcome === 'to-dan' && r?.state === 'active')
      return {mark: '✋', kind: 'hand', title: 'This one waits on Dan to decide'};
    return reachedManager(r)
      ? {mark: 'ℹ️', kind: 'info', title: 'Reached the Manager: information, no decision needed'}
      : {mark: '☑️', kind: 'decided', title: 'Decided by the Desk; not sent to the Manager'};
  }
  function sentText(r, now) {
    const sent = r?.sent && typeof r.sent === 'object' ? r.sent : {};
    if (sent.state === 'none' || !sent.state) {
      if (r?.outcome === 'to-dan') return 'not sent: a card for Dan';
      if (r?.deliver === 'recorded') {
        return r.found_answer_id != null
          ? 'recorded (existing answer M-' + r.found_answer_id + ')'
          : 'recorded (no message sent)';
      }
      return 'not sent';
    }
    const out = millis(sent.at);
    const stateLabel = sent.state === 'returned' && sent.returned_why
      ? sent.state + ' (' + sent.returned_why + ')'
      : String(sent.state);
    const midPart = sent.message_id != null ? ' M-' + sent.message_id : '';
    return 'sent ' + (out ? clockText(out, now) + ' ' : '') + '(' + stateLabel + ')' + midPart + (sent.to ? ' → ' + sent.to : '');
  }

  // ---- the evidence, from the record alone: rests_on (what the script computed) and the grill notes (what the Desk
  // wrote, each quoted one with its level). Nothing is guessed: no level where the record names none.
  const levelOf = rs => (Number.isInteger(rs?.effective_level) ? rs.effective_level : Number.isInteger(rs?.level) ? rs.level : null);
  // @beacon[
  //   id=opc-pane@deskLevelSummary,
  //   slice_labels=opc-pane,opc-memory,
  //   kind=ast,
  //   comment=What a ruling rests on, by level, from its record alone: each rests_on entry counted at its effective level (a source that climbed to Dan's words counts as L1), a fact pointer (level null) as a fact; with no rests_on, its load-bearing quoted notes. kind is dan (some L1), lower (quoted words, none at L1), facts (pointers only) or none (no such data: the card shows nothing level-related).,
  // ]
  function levelSummary(ruling) {
    const levels = {}, out = {levels, facts: 0, quoted: 0, kind: 'none', top: null};
    const rests = Array.isArray(ruling?.rests_on) ? ruling.rests_on.filter(r => r && typeof r === 'object') : [];
    const quotedNotes = (Array.isArray(ruling?.notes) ? ruling.notes : []).filter(n => n?.basis === 'quoted' && n.load_bearing && Number.isInteger(n.level));
    const sources = rests.length ? rests.map(r => ({level: levelOf(r), fact: levelOf(r) === null}))
      : quotedNotes.map(n => ({level: n.level, fact: false}));
    for (const s of sources) {
      if (s.fact) { out.facts++; continue; }
      levels[s.level] = (levels[s.level] || 0) + 1; out.quoted++;
      if (out.top === null || s.level < out.top) out.top = s.level;
    }
    out.kind = out.top === 1 ? 'dan' : out.quoted ? 'lower' : out.facts ? 'facts' : 'none';
    return out;
  }
  // One row per grill note, matched to its rests_on entry (the same ref, or the ref it climbed from) for verified,
  // said_at, the source's own level and currency; rests_on entries no note names follow, so none is lost.
  function evidence(ruling) {
    const rests = Array.isArray(ruling?.rests_on) ? ruling.rests_on.filter(r => r && typeof r === 'object') : [];
    const used = new Set(), rows = [];
    for (const note of Array.isArray(ruling?.notes) ? ruling.notes : []) {
      if (!note || typeof note !== 'object') continue;
      let rs = null;
      if (note.basis === 'quoted' && note.load_bearing) {
        const i = rests.findIndex((r, k) => !used.has(k) && r.ref && (r.ref === note.ref || r.climbs_to === note.ref));
        if (i >= 0) { used.add(i); rs = rests[i]; }
      } else if (note.basis === 'fact' && note.load_bearing && note.pointer) {
        const i = rests.findIndex((r, k) => !used.has(k) && r.ref === 'fact:' + note.pointer);
        if (i >= 0) { used.add(i); rs = rests[i]; }
      }
      rows.push({note, rs, level: note.basis === 'quoted' && Number.isInteger(note.level) ? note.level : null});
    }
    rests.forEach((rs, k) => { if (!used.has(k)) rows.push({note: null, rs, level: levelOf(rs)}); });
    return rows;
  }
  function haystack(r) {
    const notes = (Array.isArray(r?.notes) ? r.notes : []).map(n => [n?.q, n?.a, n?.quote, n?.pointer].filter(Boolean).join(' '));
    return [r?.id, r?.title, r?.question, r?.ruling, r?.recommend, r?.item?.program, r?.item?.from, r?.written?.desk, r?.report?.lead, ...notes]
      .filter(v => typeof v === 'string').join('\n').toLowerCase();
  }
  // @beacon[
  //   id=opc-pane@deskMatches,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Whether one ruling passes the Desk view's filters: outcomes none = all; Sent to you uses the shared routing predicate; state program evidence and words include the report lead. skip leaves one filter out for its own count. Time remains the server window and its span over written.at.,
  // ]
  function matches(r, f, skip = '') {
    if (skip !== 'outcome' && f.outcomes?.length && !f.outcomes.includes(r?.outcome)) return false;
    if (skip !== 'sent' && f.sentToYou && !reachedManager(r)) return false;
    if (skip !== 'state' && f.state && r?.state !== f.state) return false;
    if (skip !== 'program' && f.program && programOf(r) !== f.program) return false;
    if (skip !== 'evidence' && f.evidence && f.evidence !== 'any') {
      const kind = levelSummary(r).kind;
      if (f.evidence === 'l1' && kind !== 'dan') return false;
      if (f.evidence === 'lower' && kind !== 'lower') return false;
      if (f.evidence === 'none' && (kind === 'dan' || kind === 'lower')) return false;
    }
    const words = String(f.text || '').trim().toLowerCase();
    if (skip !== 'text' && words && !words.split(/\s+/).every(w => haystack(r).includes(w))) return false;
    return true;
  }

  function errorText(reply) {
    if (!reply || !reply.status) return 'the pane server did not answer' + (reply?.error ? ' (' + reply.error + ')' : '');
    if (reply.status === 404) return 'the Desk\'s decisions need the pane server restarted once (it does not serve /api/desk/history yet)';
    const said = typeof reply.data?.error === 'string' ? reply.data.error.trim() : '';
    return said || 'HTTP ' + reply.status + (reply.data ? '' : ' with no readable reply');
  }
  function explainReason(reply, id) {
    if (!reply?.status) return 'the pane server did not answer';
    if (reply.status === 404) return 'Generate report needs the pane server restarted once';
    const data = reply.data;
    if (reply.status !== 200 || !Array.isArray(data?.results))
      return typeof data?.error === 'string' ? data.error : 'HTTP ' + reply.status;
    const result = data.results.find(row => row?.id === rulingId(id));
    if (result) return result.result === 'started' || result.result === 'already' ? null :
      typeof result.reason === 'string' ? result.reason : 'not started';
    return typeof data.reason === 'string' ? data.reason : 'no result came back';
  }

  // @beacon[
  //   id=opc-pane@deskModel,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=The Desk view's DOM-free model: six hours initially and device-saved non-window filters including a boolean Sent to you (off for older sets). Each window or exact-id slot has a refresh floor so a pre-refresh reply cannot replace a successful refresh despite a later readAt; ordinary replies retain their ordering. shown borrows only wider windows cut by written.at; reveal clears filters and reads one id. Week/All counts use held readings.,
  // ]
  function createModel({transport, clock = () => Date.now(), onChange = () => {}, storage = null} = {}) {
    const slots = new Map(), filters = {...FILTERS, outcomes: []}, state = {filters, offset: 0, slots, id: ''};
    try {
      const kept = JSON.parse(storage?.getItem?.(STORE_KEY) || 'null');
      if (kept && typeof kept === 'object') {
        // A saved Week or All is not the next opening's window; only the other filters are kept.
        if (Array.isArray(kept.outcomes)) filters.outcomes = kept.outcomes.filter(o => OUTCOMES.some(x => x[0] === o));
        for (const k of ['state', 'program', 'text']) if (typeof kept[k] === 'string') filters[k] = kept[k];
        if (EVIDENCE.some(e => e[0] === kept.evidence)) filters.evidence = kept.evidence;
        if (typeof kept.sentToYou === 'boolean') filters.sentToYou = kept.sentToYou;
      }
    } catch (_) { /* a damaged or absent store: the defaults */ }
    const save = () => { try { storage?.setItem?.(STORE_KEY, JSON.stringify(filters)); } catch (_) { /* this page only */ } };
    let seq = 0;
    function slot(since, id = state.id) {
      const key = since === 'one' ? 'id:' + id : since;
      if (!slots.has(key)) slots.set(key, {since, id, payload: null, receivedAt: null, error: null, pending: 0, refreshing: 0, latest: 0, applied: 0, floor: 0});
      return slots.get(key);
    }
    async function load({since = filters.since, id = state.id, refresh = false} = {}) {
      if (since === 'one' && !rulingId(id)) return false;
      const s = slot(since, id), mine = ++seq;
      if (refresh) s.floor = mine;
      s.latest = mine; s.pending++; if (refresh) s.refreshing++;
      onChange('load');
      let reply;
      try { reply = await transport(since === 'one' ? {id, refresh} : {since, refresh}); } catch (e) { reply = {status: 0, data: null, error: e?.message || String(e)}; }
      s.pending--; if (refresh) s.refreshing--;
      const data = reply?.data, good = reply?.status === 200 && usable(data);
      if (good) {
        const held = s.payload, a = known(data.readAt) ? data.readAt : null, b = known(held?.readAt) ? held.readAt : null;
        const belowFloor = mine < s.floor && s.applied >= s.floor, crossesFloor = mine >= s.floor && s.applied < s.floor;
        if (!belowFloor && (crossesFloor || !held || (a !== null && b !== null ? a > b || (a === b && mine > s.applied) : mine > s.applied))) {
          const at = clock();
          s.payload = data; s.receivedAt = at; s.applied = mine;
          if (known(data.servedAt)) state.offset = data.servedAt - at;
        }
        if (mine === s.latest) s.error = null;
      } else if (mine === s.latest) s.error = errorText(reply);
      onChange('load');
      return good;
    }
    const now = () => clock() + state.offset;
    // The payload to show for the selected window: its own, else the narrowest wider window's, cut to this span.
    function shown(since = filters.since) {
      const at = WINDOWS.findIndex(w => w[0] === since), own = slot(since);
      if (since === 'one') return {slot: own, source: own.payload ? own : null,
        rulings: (own.payload?.rulings || []).filter(r => rulingId(r?.id) === state.id)};
      let source = own.payload ? own : null;
      for (let i = at + 1; !source && i < WINDOWS.length; i++) { if (WINDOWS[i][0] === 'one') continue; const s = slots.get(WINDOWS[i][0]); if (s?.payload) source = s; }
      if (!source) return {slot: own, source: null, rulings: []};
      const span = spanOf(since), cut = now() - span;
      const rulings = source.payload.rulings.filter(r => r && typeof r === 'object' && (span === Infinity || (written(r) ?? 0) >= cut));
      return {slot: own, source, rulings};
    }
    // One exact read, never an All read. A late answer belongs to its own id, not a later link's slot.
    async function reveal(id) {
      const key = rulingId(id);
      if (!key) return {id: '', good: false, found: false};
      state.id = key;
      Object.assign(filters, {...FILTERS, since: 'one', outcomes: []});
      save(); onChange('filters');
      const good = await load({since: 'one', id: key});
      const payload = slot('one', key).payload;
      const found = Array.isArray(payload?.rulings) && payload.rulings.some(r => rulingId(r?.id) === key);
      return {id: key, good, found};
    }
    return {
      state, filters, slot, now, load, shown, reveal,
      set(change) {
        const before = filters.since;
        for (const [k, v] of Object.entries(change || {})) if (k in FILTERS) filters[k] = k === 'outcomes' ? [...v] : v;
        save(); onChange('filters');
        return filters.since !== before ? load() : Promise.resolve(true);
      },
      clear() { Object.assign(filters, {...FILTERS, since: filters.since, outcomes: []}); save(); onChange('filters'); },
    };
  }

  function defaultMarkdown(node, text) {
    const md = globalThis.opcMessageMarkdown;
    if (md?.render) md.render(node, text, true, {breaks: true}); else { node.textContent = text; node.dataset.rendering = 'text'; }
  }
  function fetchTransport(win) {
    return async ({since, id, refresh}) => {
      const url = id ? '/api/desk/history?id=' + encodeURIComponent(id) : '/api/desk/history?since=' + encodeURIComponent(since);
      const response = await win.fetch(url + (refresh ? '&refresh=1' : ''), {headers: {Accept: 'application/json'}});
      return {status: response.status, data: await response.json().catch(() => null)};
    };
  }
  function explainTransport(win) {
    return async ({id}) => {
      const response = await win.fetch('/api/desk/explain', {method: 'POST',
        headers: {'Content-Type': 'application/json', Accept: 'application/json'},
        body: JSON.stringify({schemaVersion: 1, id: rulingId(id)})});
      return {status: response.status, data: await response.json().catch(() => null)};
    };
  }

  // @beacon[
  //   id=opc-pane@deskMount,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mounts the Desk sheet with shared routing icons/filter counts and high-information rings. The report slot links a landed report or starts the one fixed report action without confirmation, then refreshes the current selection; local refusals survive until retry or a writing/landed record. A safe-Markdown explanation folds under Asked and stays open across repaints. Copy and exact links remain; only Week/All confirm and no new timer is added.,
  // ]
  function mount(host, options = {}) {
    const doc = host.ownerDocument || document, win = doc.defaultView || globalThis;
    const clock = typeof options.clock === 'function' ? options.clock : () => Date.now();
    const opener = typeof options.open === 'function' ? options.open : null;
    const closer = typeof options.close === 'function' ? options.close : null;
    const markdown = typeof options.markdown === 'function' ? options.markdown : defaultMarkdown;
    const explain = options.explain || explainTransport(win);
    const ui = {shown: false, timer: 0, more: !!options.dense, open: new Set(), copied: null, explain: new Map(), cards: new Map(), revealSeq: 0, target: null};
    const model = createModel({transport: options.transport || fetchTransport(win), clock, onChange: () => paint(), storage: options.storage || null});
    const el = (tag, cls, text) => { const n = doc.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = String(text); return n; };
    const button = (cls, text, act, label) => {
      const b = el('button', cls, text); b.type = 'button'; b.dataset.deskAct = act;
      if (label) { b.setAttribute('aria-label', label); b.title = label; }
      return b;
    };
    const age = ms => { const s = el('span', 'desk-age', ago(ms, model.now())); if (known(ms)) s.dataset.at = String(ms); return s; };
    const when = ms => clockText(ms, model.now()) + ' · ' + ago(ms, model.now());

    const root = el('div', 'desk'); if (options.dense) root.dataset.dense = 'true';
    const head = el('div', 'desk-head'), bar = el('div', 'desk-filters'), scroll = el('div', 'desk-scroll');
    head.setAttribute('data-opc-no-handles', ''); bar.setAttribute('data-opc-no-handles', '');
    bar.setAttribute('aria-label', 'Filter the Desk\'s decisions');
    root.append(head, bar, scroll);
    host.replaceChildren(root);

    function paintHead() {
      const s = model.slot(model.filters.since);
      const title = el('h2', 'desk-title');
      title.append(el('span', 'desk-mark', '⚖️'), el('span', 'desk-name', 'Desk decisions'), el('span', 'desk-sub', 'every ruling, newest first'));
      const refresh = button('desk-btn desk-refresh', '↻', 'refresh', 'Read the rulings again (nothing is changed)');
      if (s.pending) refresh.dataset.busy = 'true';
      head.replaceChildren(title, refresh, ...(closer ? [button('desk-btn desk-close', 'Close', 'close', 'Close the Desk\'s decisions')] : []));
    }
    // ---- the filters, built once and updated in place (a search box being typed in keeps its focus and caret): the
    // window and the outcomes always shown; state, program, evidence and words under More
    const controls = (() => {
      const time = el('div', 'desk-seg'); time.setAttribute('role', 'radiogroup'); time.setAttribute('aria-label', 'When the Desk ruled');
      const windows = WINDOWS.map(([since, label]) => {
        const b = button('desk-seg-btn', label, 'since', since === 'one' ? 'Read one ruling by its DR id' : 'Ruled in the last ' + ({'1h': 'hour', '6h': 'six hours', '24h': 'day', '7d': 'week'}[since] || 'any time'));
        b.dataset.since = since; b.setAttribute('role', 'radio'); time.append(b); return b;
      });
      const individual = el('form', 'desk-individual'), id = el('input', 'desk-ruling-id');
      id.type = 'text'; id.placeholder = 'DR-YYYYMMDD-NNN'; id.setAttribute('aria-label', 'Ruling id');
      id.setAttribute('autocapitalize', 'characters'); id.spellcheck = false;
      const openOne = button('desk-btn', 'Open', 'one'); openOne.type = 'submit';
      individual.append(id, openOne);
      individual.addEventListener('submit', event => { event.preventDefault(); void reveal(id.value); });
      const chips = el('div', 'desk-chips'); chips.setAttribute('aria-label', 'Outcomes (none chosen: every outcome)');
      const outcomes = OUTCOMES.map(([outcome, label, what]) => {
        const b = button('desk-chip', null, 'outcome', label + ': ' + what); b.dataset.outcome = outcome;
        b.append(el('span', 'desk-chip-label', label), el('span', 'desk-chip-count', '')); chips.append(b); return b;
      });
      const sent = button('desk-toggle desk-sent', null, 'sent', 'Rulings that reached you or the Manager (routing, not a delivery receipt)');
      sent.append(el('span', 'desk-chip-label', 'Sent to you'), el('span', 'desk-chip-count', '')); chips.append(sent);
      const more = button('desk-btn desk-more', '', 'more', 'State, program, evidence level and words'); chips.append(more);
      const extra = el('div', 'desk-extra');
      const field = (name, label) => {
        const box = el('label', 'desk-field'), s = el('select', 'desk-select');
        s.dataset.deskFilter = name; s.setAttribute('aria-label', label); box.append(el('span', 'desk-field-label', label), s); extra.append(box); return s;
      };
      const state = field('state', 'State'), program = field('program', 'Program'), evidenceSelect = field('evidence', 'Evidence');
      const search = el('input', 'desk-search'); search.type = 'search'; search.placeholder = 'Words in the question, ruling or notes';
      search.setAttribute('aria-label', 'Words in the question, ruling or notes'); search.dataset.deskFilter = 'text';
      search.setAttribute('autocapitalize', 'none'); search.setAttribute('autocorrect', 'off'); search.spellcheck = false; search.setAttribute('enterkeyhint', 'search');
      const clear = button('desk-link', 'Clear filters', 'clear', 'Every outcome, state, program and evidence level; no words');
      extra.append(search, clear);
      bar.append(time, individual, chips, extra);
      return {windows, individual, id, outcomes, sent, more, extra, state, program, evidence: evidenceSelect, search, clear};
    })();
    function fillSelect(selectNode, choices, value) {
      const same = selectNode.options.length === choices.length && choices.every(([v, text], i) => selectNode.options[i].value === v && selectNode.options[i].textContent === text);
      if (!same) selectNode.replaceChildren(...choices.map(([v, text]) => { const o = el('option', null, text); o.value = v; return o; }));
      if (selectNode.value !== value) selectNode.value = value;
    }
    function paintFilters(view) {
      const f = model.filters, all = view.rulings, c = controls;
      for (const b of c.windows) b.setAttribute('aria-checked', String(f.since === b.dataset.since));
      c.individual.hidden = f.since !== 'one';
      if (doc.activeElement !== c.id) c.id.value = model.state.id;
      for (const b of c.outcomes) {
        const n = all.filter(r => r.outcome === b.dataset.outcome && matches(r, f, 'outcome')).length;
        b.setAttribute('aria-pressed', String(f.outcomes.includes(b.dataset.outcome)));
        if (n) delete b.dataset.empty; else b.dataset.empty = 'true';
        b.querySelector('.desk-chip-count').textContent = String(n);
      }
      c.sent.setAttribute('aria-pressed', String(f.sentToYou));
      c.sent.querySelector('.desk-chip-count').textContent = String(all.filter(r => reachedManager(r) && matches(r, f, 'sent')).length);
      const active = [f.state, f.program, f.evidence !== 'any' ? f.evidence : '', f.text.trim()].filter(Boolean).length;
      c.more.textContent = (ui.more ? '▴ ' : '▾ ') + 'More' + (active ? ' · ' + active + ' on' : '');
      c.more.setAttribute('aria-expanded', String(ui.more));
      c.extra.hidden = !ui.more;
      const programs = new Map();
      for (const r of all) if (matches(r, f, 'program')) programs.set(programOf(r), (programs.get(programOf(r)) || 0) + 1);
      if (f.program && !programs.has(f.program)) programs.set(f.program, 0);
      fillSelect(c.program, [['', 'Every program'], ...[...programs].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([p, n]) => [p, p + ' · ' + n])], f.program);
      fillSelect(c.state, [['', 'Every state'], ...STATES.map(([v, label]) => [v, label + ' · ' + all.filter(r => r.state === v && matches(r, f, 'state')).length])], f.state);
      fillSelect(c.evidence, EVIDENCE, f.evidence);
      if (doc.activeElement !== c.search && c.search.value !== f.text) c.search.value = f.text;
      c.clear.hidden = !(active || f.outcomes.length || f.sentToYou);
    }
    // ---- one ruling
    const outcomeLabel = o => (OUTCOMES.find(x => x[0] === o) || [o, o || 'no outcome'])[1];
    function levelBadge(level, extra) {
      const b = el('span', 'desk-level', 'L' + level + ' · ' + (LEVELS[level] || 'level ' + level) + (extra ? ' ' + extra : ''));
      b.dataset.level = String(level); return b;
    }
    function restsLine(r) {
      const sum = levelSummary(r), line = el('div', 'desk-rests');
      if (r.level === 5) line.append(Object.assign(el('span', 'desk-stamp', 'L5 · a proxy ruling · Not Dan'), {title: 'Every Desk ruling is level 5: the Desk\'s, never Dan\'s own words'}));
      if (sum.kind === 'none') return line.childNodes.length ? line : null;
      line.append(el('span', 'desk-rests-label', 'rests on'));
      for (const level of Object.keys(sum.levels).map(Number).sort((a, b) => a - b))
        line.append(levelBadge(level, '×' + sum.levels[level]));
      if (sum.facts) { const f = el('span', 'desk-level', 'fact ×' + sum.facts); f.dataset.level = 'fact'; f.title = 'A looked-up fact with its pointer: no level'; line.append(f); }
      if (sum.kind !== 'dan' && sum.quoted) line.append(el('span', 'desk-warn-chip', 'none of Dan\'s own words'));
      if (Array.isArray(r.bar) && r.bar.length) line.append(el('span', 'desk-bar', 'bar L' + r.bar.join('+L') + (r.bar_met === true ? ' · met ✓' : r.bar_met === false ? ' · not met' : '')));
      line.dataset.kind = sum.kind;
      return line;
    }
    function times(r) {
      const bits = [], now = model.now();
      const asked = millis(r.item?.asked_at), ruled = written(r);
      if (asked) bits.push('asked ' + clockText(asked, now));
      if (ruled) bits.push('ruled ' + clockText(ruled, now));
      bits.push(sentText(r, now));
      return el('div', 'desk-times', bits.join(' · '));
    }
    function fate(r) {
      const f = r.fate && typeof r.fate === 'object' ? r.fate : {};
      if (!r.state || r.state === 'active') return null;
      const mark = {answered: f.answered_by, confirmed: f.confirmed_by, overruled: f.overruled_by, wiped: f.wiped}[r.state];
      const at = millis(mark);
      const box = el('div', 'desk-fate', STATES.find(s => s[0] === r.state)?.[1] || r.state);
      box.dataset.state = r.state;
      if (mark) box.append(' · ' + (at ? when(at) : String(mark)));
      if (f.note) box.append(' · ' + f.note);
      return box;
    }
    function noteRow({note, rs, level}) {
      const row = el('li', 'desk-note');
      const tags = el('div', 'desk-note-tags');
      if (note) {
        const basis = el('span', 'desk-basis', note.basis || 'note'); basis.dataset.basis = note.basis || ''; tags.append(basis);
        if (note.basis === 'quoted' && level !== null) {
          const source = Number.isInteger(rs?.level) ? rs.level : null;
          const badge = levelBadge(level); if (source !== null && source !== level) { badge.textContent = 'L' + source + ' → L' + level + ' · ' + LEVELS[level]; badge.title = 'Its source is level ' + source + ' (' + (LEVELS[source] || '') + '); the quotation was also found at level ' + level; }
          tags.append(badge);
        }
        if (note.load_bearing) tags.append(el('span', 'desk-bearing', 'load-bearing'));
      } else if (level !== null) tags.append(levelBadge(level)); else tags.append(Object.assign(el('span', 'desk-basis', 'fact'), {title: 'no level'}));
      if (rs?.verified === true) tags.append(el('span', 'desk-ok', '✓ verified'));
      if (rs?.current === false) tags.append(el('span', 'desk-warn-chip', 'not current'));
      const said = millis(rs?.said_at);
      if (said && note?.basis !== 'fact') tags.append(el('span', 'desk-said', 'said ' + clockText(said, model.now()) + ' · ' + ago(said, model.now())));
      row.append(tags);
      if (note) {
        row.append(el('div', 'desk-note-q', note.q || ''));
        const a = el('div', 'desk-note-a', note.a || ''); row.append(a);
        if (note.quote) row.append(el('blockquote', 'desk-quote', '“' + note.quote + '”'));
        const where = note.basis === 'fact' ? (note.pointer ? 'pointer: ' + note.pointer + (note.checked_at ? ', read ' + note.checked_at : '') : '') : note.date_text || '';
        if (where) row.append(el('div', 'desk-note-where', where));
      } else row.append(el('div', 'desk-note-where', String(rs?.ref || '')));
      return row;
    }
    function card(r) {
      const box = el('article', 'desk-card'), id = String(r.id || '');
      const report = r.report;
      if (report && !['landed', 'writing', 'not started'].includes(report.state))
        console.warn('desk: unknown report state', id, report.state);
      if (report?.state === 'writing' || report?.state === 'landed') ui.explain.delete(id);
      const action = ui.explain.get(id);
      box.dataset.id = id; box.dataset.outcome = r.outcome || ''; box.dataset.state = r.state || '';
      const top = el('div', 'desk-card-top');
      const kind = cardNature(r), nature = el('span', 'desk-nature', kind.mark);
      nature.dataset.nature = kind.kind;
      nature.title = kind.title;
      if (kind.kind === 'info' && r.attention === 3) {
        nature.dataset.attention = 'high';
        nature.title = 'Information from the Desk: worth your attention; no decision needed';
      }
      nature.setAttribute('aria-label', nature.title);
      const outcome = el('span', 'desk-outcome', outcomeLabel(r.outcome)); outcome.dataset.outcome = r.outcome || '';
      outcome.title = (OUTCOMES.find(x => x[0] === r.outcome) || [])[2] || '';
      top.append(nature, outcome);
      if (r.state && r.state !== 'active') { const s = el('span', 'desk-state', r.state); s.dataset.state = r.state; top.append(s); }
      top.append(el('span', 'desk-id', id), age(written(r)));
      if (!report || ['landed', 'writing', 'not started'].includes(report.state)) {
        const slot = el('span', 'desk-report'); slot.setAttribute('data-opc-no-handles', '');
        if (report?.state === 'landed') {
          if (report.address) {
            const link = el('a', 'desk-report-link', 'Report ↗');
            link.href = report.address; link.target = '_blank'; link.rel = 'noopener'; slot.append(link);
          } else slot.append(el('span', 'desk-dim', 'Report ready'));
        } else if (report?.state === 'writing') {
          slot.append(Object.assign(el('span', 'desk-dim', '⏳'), {title: 'A report is being written'}));
        } else {
          const start = button('desk-btn desk-report-start', action?.starting ? 'Starting…' : 'Generate report', 'explain');
          start.dataset.id = id; slot.append(start);
        }
        top.append(slot);
      }
      const title = el('div', 'desk-card-title', r.title || r.question || id);
      const meta = el('div', 'desk-card-meta');
      const program = programOf(r);
      if (program !== 'none') { const b = button('desk-program', '📄 ' + program, 'open', 'Open ' + program + ' in View'); b.dataset.handle = program; b.setAttribute('data-opc-no-handles', ''); meta.append(b); }
      else meta.append(el('span', 'desk-dim', 'no program'));
      const from = r.item?.from && r.item.from !== program ? r.item.from : '';
      if (from) meta.append(el('span', 'desk-from', 'from ' + from));
      if (r.written?.desk) meta.append(el('span', 'desk-from', 'by ' + r.written.desk));
      box.append(top, title, meta);
      const rests = restsLine(r); if (rests) box.append(rests);
      if (r.question && r.question !== r.title) { const q = el('div', 'desk-question'); q.append(el('span', 'desk-k', 'Asked: '), r.question); box.append(q); }
      if (action?.reason !== null && action?.reason !== undefined) {
        box.append(el('div', 'desk-explain-status desk-dim', action.reason));
      } else if (report?.state === 'landed') {
        if (typeof report.lead === 'string' && report.lead.trim()) {
          const fold = el('details', 'desk-explain'), key = 'explain:' + id;
          fold.open = ui.open.has(key);
          fold.append(el('summary', 'desk-explain-head', '💡 What is being asked'));
          const body = el('div', 'desk-explain-body desk-md'); markdown(body, report.lead); fold.append(body);
          fold.addEventListener('toggle', () => { if (fold.open) ui.open.add(key); else ui.open.delete(key); });
          box.append(fold);
        }
      } else if (report?.state === 'writing') {
        const started = millis(report.opened_at), line = el('div', 'desk-explain-status desk-dim',
          '⏳ An explanation of what is being asked is being written · started ' + clockText(started, model.now()) + ' · ');
        line.append(age(started)); box.append(line);
      } else if (report?.state === 'not started') {
        box.append(el('div', 'desk-explain-status desk-dim', report.error));
      }
      if (r.ruling) { const text = el('div', 'desk-ruling desk-md'); markdown(text, String(r.ruling)); box.append(text); }
      if (r.recommend) { const rec = el('div', 'desk-recommend'); rec.append(el('span', 'desk-k', 'Recommended: '), String(r.recommend)); box.append(rec); }
      box.append(times(r));
      const fated = fate(r); if (fated) box.append(fated);
      if (r.outcome !== 'returned' && r.state !== 'overruled' && r.state !== 'wiped' && id) {
        const command = 'oc.sh desk overrule ' + id, line = el('div', 'desk-overrule');
        line.setAttribute('data-opc-no-handles', '');
        const copy = button('desk-btn desk-copy', ui.copied === id ? '✓ Copied' : 'Copy', 'copy', 'Copy the overrule command');
        copy.dataset.id = id; line.append(el('code', 'desk-command', command), copy); box.append(line);
      }
      const rows = evidence(r);
      if (rows.length || r.gate1 || r.waiting) {
        const fold = el('details', 'desk-fold'); fold.open = ui.open.has(id);
        const quoted = rows.filter(x => x.note?.basis === 'quoted').length;
        fold.append(el('summary', 'desk-fold-head', 'Evidence and gate · ' + rows.length + ' note' + (rows.length === 1 ? '' : 's') + (quoted ? ' (' + quoted + ' quoted)' : '')));
        fold.addEventListener('toggle', () => { if (fold.open) ui.open.add(id); else ui.open.delete(id); });
        if (r.waiting?.what) fold.append(el('div', 'desk-line', 'Waiting: ' + r.waiting.what + (r.waiting.critical ? ' (critical)' : '')));
        const g = r.gate1;
        if (g && typeof g === 'object') fold.append(el('div', 'desk-line', 'Gate: hard to reverse ' + (g.hard_to_reverse ? 'yes' : 'no') + ' · surprising without context ' +
          (g.surprising_without_context ? 'yes' : 'no') + ' · a real trade-off ' + (g.real_tradeoff ? 'yes' : 'no') + (g.why ? ' — ' + g.why : '')));
        if (rows.length) { const list = el('ol', 'desk-notes'); list.append(...rows.map(noteRow)); fold.append(list); }
        box.append(fold);
      }
      return box;
    }
    function paintList(view) {
      const s = view.slot, f = model.filters, top = scroll.scrollTop, parts = [];
      const snap = el('div', 'desk-snap');
      const shownPayload = view.source?.payload;
      if (shownPayload) {
        snap.append('Read ' + clockText(shownPayload.readAt, model.now()) + ' · ', age(shownPayload.readAt));
        if (view.source !== s) snap.append(el('span', 'desk-dim', ' · from the ' + (WINDOWS.find(w => w[0] === view.source.since)?.[1] || view.source.since) + ' reading'));
      }
      if (s.refreshing) snap.append(el('span', 'desk-busy', ' · reading again…'));
      else if (s.pending) snap.append(el('span', 'desk-busy', shownPayload ? ' · updating…' : 'Reading…'));
      parts.push(snap);
      if (s.error) parts.push(el('div', 'desk-error', shownPayload ? '⚠ No new reading: ' + s.error + '. Still showing the one from ' + clockText(shownPayload.readAt, model.now()) + '.' : '⚠ ' + s.error));
      for (const bad of Array.isArray(shownPayload?.unreadable) ? shownPayload.unreadable : [])
        parts.push(el('div', 'desk-warn', '⚠ Unreadable ruling file ' + (bad?.path || '') + (bad?.error ? ': ' + bad.error : '')));
      // A deep link whose successful individual reading does not name its ruling says so in one plain line (no banner, no error
      // styling, nothing to confirm); a failed read shows its own error and keeps what it had.
      if (ui.target?.missing) parts.push(el('div', 'desk-missing', ui.target.missing + ' is not in the Desk\'s history.'));
      if (shownPayload) {
        const kept = view.rulings.filter(r => matches(r, f));
        const count = el('div', 'desk-count', kept.length === view.rulings.length ? view.rulings.length + ' decision' + (view.rulings.length === 1 ? '' : 's')
          : kept.length + ' of ' + view.rulings.length + ' decisions');
        // A card is built once per ruling record (a new reading brings new records); a filter change reuses it, its
        // fold as it was. A Copy receipt or report-action state rebuilds only its own card.
        const ids = new Set();
        const cards = kept.map(r => {
          const id = String(r.id || ''), held = ui.cards.get(id), copied = ui.copied === id, explain = ui.explain.get(id);
          ids.add(id);
          if (held && held.r === r && held.copied === copied && held.explain === explain) return held.node;
          const node = card(r); ui.cards.set(id, {r, copied, explain: ui.explain.get(id), node}); return node;
        });
        // The deep link's card stays marked through every repaint (a filter change, a new reading, a Copy receipt).
        for (const node of cards) {
          if (ui.target?.id && node.dataset.id === ui.target.id) node.dataset.target = 'true';
          else delete node.dataset.target;
        }
        for (const r of view.rulings) ids.add(String(r.id || ''));
        for (const id of [...ui.cards.keys()]) if (!ids.has(id)) ui.cards.delete(id);
        parts.push(count, ...cards);
        if (!view.rulings.length && f.since !== 'one') parts.push(el('div', 'desk-empty', 'No Desk decisions in this window.' + (f.since !== 'all' ? ' A wider window (Week or All) shows older ones.' : '')));
        else if (view.rulings.length && !kept.length) parts.push(el('div', 'desk-empty', 'No decision matches these filters.'));
      } else if (!s.pending && !s.error) parts.push(el('div', 'desk-empty', f.since === 'one' ? 'Enter a DR id to read one ruling.' : 'Nothing read yet.'));
      scroll.replaceChildren(...parts);
      scroll.scrollTop = top;
    }
    function paint() {
      const view = model.shown();
      paintHead(); paintFilters(view); paintList(view);
    }
    function tick() {
      const now = model.now();
      for (const n of root.querySelectorAll('.desk-age[data-at]')) n.textContent = ago(Number(n.dataset.at), now);
    }
    function copyCommand(id) {
      const text = 'oc.sh desk overrule ' + id, done = () => { ui.copied = id; paint(); };
      const fallback = () => {
        const area = doc.createElement('textarea'); area.value = text; area.setAttribute('readonly', ''); area.style.position = 'fixed'; area.style.opacity = '0';
        doc.body.append(area); area.select(); try { doc.execCommand('copy'); } catch (_) { /* shown either way: the command is on screen */ }
        area.remove(); done();
      };
      try { win.navigator.clipboard.writeText(text).then(done, fallback); } catch (_) { fallback(); }
    }
    function act(target) {
      const kind = target.dataset.deskAct, f = model.filters;
      if (kind === 'refresh') return void model.load({refresh: true});
      if (kind === 'explain') {
        const id = target.dataset.id;
        ui.explain.set(id, {starting: true, reason: null}); paint();
        void (async () => {
          let reply;
          try { reply = await explain({id}); } catch (error) { reply = {status: 0, data: null, error: error?.message || String(error)}; }
          ui.explain.set(id, {starting: false, reason: explainReason(reply, id)});
          await model.load({refresh: true});
        })();
        return;
      }
      if (kind === 'close') return void closer?.();
      if (kind === 'since') {
        const since = target.dataset.since;
        if (since === '7d' || since === 'all') {
          const held = model.shown(since), label = since === 'all' ? 'all Desk decisions' : 'the last week of Desk decisions';
          const count = held.source ? ' The last reading has ' + held.rulings.length + ' ruling' + (held.rulings.length === 1 ? '' : 's') + ' in this window.' : '';
          const confirm = options.confirm || (message => win.confirm(message));
          if (!confirm('Load ' + label + '?' + count + ' This may take a little while to load.')) return;
        }
        return void model.set({since});
      }
      if (kind === 'outcome') {
        const o = target.dataset.outcome, list = f.outcomes.includes(o) ? f.outcomes.filter(x => x !== o) : [...f.outcomes, o];
        return void model.set({outcomes: list});
      }
      if (kind === 'sent') return void model.set({sentToYou: !f.sentToYou});
      if (kind === 'more') { ui.more = !ui.more; return paint(); }
      if (kind === 'clear') return model.clear();
      if (kind === 'open') return void opener?.(target.dataset.handle, {from: 'desk'});
      if (kind === 'copy') return copyCommand(target.dataset.id);
    }
    root.addEventListener('click', event => {
      const target = event.target.closest?.('[data-desk-act]');
      if (target && root.contains(target)) act(target);
    });
    root.addEventListener('change', event => {
      const name = event.target?.dataset?.deskFilter;
      if (name && name !== 'text') model.set({[name]: event.target.value});
    });
    root.addEventListener('input', event => { if (event.target?.dataset?.deskFilter === 'text') model.set({text: event.target.value}); });
    function show() {
      ui.revealSeq++; ui.target = null;  // a normal open: six hours, held non-window filters, no link mark
      ui.shown = true;
      if (!ui.timer) ui.timer = win.setInterval(tick, TICK_MS);
      if (model.filters.since !== FILTERS.since) return model.set({since: FILTERS.since});
      paint();
      return model.load();
    }
    function hide() { ui.shown = false; ui.revealSeq++; ui.target = null; if (ui.timer) { win.clearInterval(ui.timer); ui.timer = 0; } }
    // The scroll box to that exact card (the host's scroll container, never the page around it), then once more after
    // the next frame for late layout; only the latest tap's reveal may move it.
    function place(id, seq, again = true) {
      const node = [...scroll.querySelectorAll('.desk-card')].find(n => n.dataset.id === id);
      if (!node) return false;
      const at = node.getBoundingClientRect(), box = scroll.getBoundingClientRect();
      scroll.scrollTop += at.top - box.top - Math.max(0, (scroll.clientHeight - at.height) / 2);
      if (again && typeof win.requestAnimationFrame === 'function')
        win.requestAnimationFrame(() => { if (seq === ui.revealSeq && ui.shown && ui.target?.id === id) place(id, seq, false); });
      return true;
    }
    // @beacon[
    //   id=opc-pane@deskReveal,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The deep link and manual id entry point: selects One, reads only the exact DR id with incompatible filters cleared, then places and highlights that one card. A successful missing read leaves one plain line; a failed read keeps that id's last-good record and error. The latest tap owns the mark; normal show or hide clears it.,
    // ]
    async function reveal(id) {
      const key = rulingId(id);
      if (!key) return false;
      const seq = ++ui.revealSeq;
      ui.target = {id: key, missing: null};
      ui.shown = true;
      if (!ui.timer) ui.timer = win.setInterval(tick, TICK_MS);
      paint();
      const read = await model.reveal(key);
      if (seq !== ui.revealSeq || !ui.shown) return read.found;
      ui.target = {id: key, missing: read.good && !read.found ? key : null};
      paint();
      place(key, seq);
      return read.found;
    }
    paint();
    return Object.freeze({show, hide, reveal, refresh: () => model.load({refresh: true}), model, element: root, isShown: () => ui.shown});
  }

  return Object.freeze({mount, createModel, levelSummary, evidence, reachedManager, cardNature, sentText, matches, ago, clockText, rulingId, fetchTransport, explainTransport, explainReason, WINDOWS, OUTCOMES, STATES, LEVELS, SCHEMA});
})();
globalThis.opcDeskHistory = opcDeskHistory;
