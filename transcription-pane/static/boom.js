'use strict';

// 💥 Boom: what is running and what waits on Dan, from `oc.sh view --json` (U56-Boom-v1) through POST /api/boom.
// One host-neutral component: a host hands it an element and callbacks (transport, open, close, clock, markdown) and
// it owns only its own list, its selection and the program payloads it holds; never View's history, a conversation, a
// draft or the Send target. A handle opened from it goes to the host's opener. Today's host is View's full-frame sheet
// (glimpse.js, on the desktop and the phone alike); a later pane mounts the very same component.
// The data model is the CLI's JSON envelope as it comes (no printed text is read, no status is rebuilt here); this file
// lays it out as blocks: a list grouped by Running / Needs you / Paused / Finished, then one program's card, summary,
// Conductors' latest words and busy sessions, every block with its own honest age (the snapshot's asOf apart from the
// summary's at). ⏸ means a program Dan has paused and nothing else (U03 [ap:2UPBBM] §5.5); Needs you is ✋.
const opcBoom = (() => {
  const SCHEMA = 1, WINDOW = '48h', TICK_MS = 15000;
  const GROUPS = [['running', '▶', 'Running'], ['needs_you', '✋', 'Needs you'], ['paused', '⏸', 'Paused'], ['finished', '✓', 'Finished']];
  const GLYPH = {running: '▶', needs_you: '✋', paused: '⏸', finished: '✓'};
  const SOURCES = {opencode: 'OpenCode', claude: 'Claude Code'};

  // ---- time: wire stamps are Unix milliseconds (null = unknown); "now" is the pane server's clock, carried across by
  // servedAt, so a phone whose clock drifts still ages a snapshot truly
  const known = ms => typeof ms === 'number' && Number.isFinite(ms) && ms > 0;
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
  // A Conductor as the CLI names it: C-003, else "Conductor"; a job's lead by its short session id.
  const conductorName = number => (Number.isSafeInteger(number) ? 'C-' + String(number).padStart(3, '0') : 'Conductor');
  // Syntax only, never an engine decision: a session id may open with a three-letter engine prefix ("cc-", "agy-",
  // "ses_"), and the short form keeps that prefix plus the first eight characters after it.
  const ID_PREFIX = /^(?:cc|agy|ses)[-_]/;
  const shortSid = sid => { const s = String(sid || ''), prefix = ID_PREFIX.exec(s);
    return prefix ? prefix[0] + s.slice(prefix[0].length, prefix[0].length + 8) : s.slice(0, 12); };
  const usable = data => !!data && data.schemaVersion === SCHEMA && (data.status === 'ok' || data.status === 'partial') && Array.isArray(data.entries);
  // Sources that were not observed: their sessions' states are unknown, never idle.
  const missingSources = data => Object.entries(data?.sourceStatus || {}).filter(([, v]) => v !== 'ok').map(([k]) => SOURCES[k] || k);

  // The HTTP boundary owns the error envelope, including partial data: read it without stringifying or changing it.
  function errorMessage(error) {
    return (typeof error === 'string' ? [error] : [error?.message, error?.code])
      .find(value => typeof value === 'string' && value.trim())?.trim() || '';
  }
  function errorText(reply) {
    if (!reply || !reply.status) return 'the pane server did not answer' + (reply?.error ? ' (' + reply.error + ')' : '');
    if (reply.status === 404) return 'Boom needs the pane server restarted once (it does not serve /api/boom yet)';
    const said = errorMessage(reply.data?.error);
    return said || 'HTTP ' + reply.status + (reply.data ? '' : ' with no readable reply');
  }

  // @beacon[
  //   id=opc-pane@boomModel,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Boom's read-only DOM-free model keeps separate list, standing-account, question-list and exact-answer slots with last-good data and request ordering. Fetch latest only reads saved output; late replies never move a program snapshot backwards or change another program's question choice. No generation commands, cast or operation polling.,
  // ]
  function createModel({transport, clock = () => Date.now(), onChange = () => {}} = {}) {
    const slots = new Map(), state = {all: false, selected: null, offset: 0, slots, choices: new Map()};
    let seq = 0;
    function slot(key) {
      if (!slots.has(key)) slots.set(key, {key, payload: null, receivedAt: null, error: null, pending: 0, refreshing: 0, latest: 0, applied: 0});
      return slots.get(key);
    }
    const listKey = () => 'list:' + (state.all ? 'all' : WINDOW);
    async function read(key, body, accepts = usable) {
      const s = slot(key), mine = ++seq;
      s.latest = mine; s.pending++; if (body.refresh) s.refreshing++;
      onChange(key);
      let reply;
      try { reply = await transport(body); } catch (e) { reply = {status: 0, data: null, error: e?.message || String(e)}; }
      s.pending--; if (body.refresh) s.refreshing--;
      const data = reply?.data, good = reply?.status === 200 && accepts(data);
      if (good) {
        const held = s.payload, a = known(data.asOf) ? data.asOf : null, b = known(held?.asOf) ? held.asOf : null;
        const newer = !held || (a !== null && b !== null ? a > b || (a === b && mine > s.applied) : mine > s.applied);
        if (newer) {
          const at = clock();
          s.payload = data; s.receivedAt = at; s.applied = mine;
          if (known(data.servedAt)) state.offset = data.servedAt - at;
        }
        if (mine === s.latest) s.error = null;
      } else if (mine === s.latest) s.error = errorText(reply);
      onChange(key);
      return good;
    }
    const questionsKey = handle => 'questions:' + handle, answerKey = (handle, run) => 'answer:' + handle + ':' + run;
    const questionData = data => data?.schemaVersion === SCHEMA && data.status === 'ok' && Array.isArray(data.questions);
    const answerData = data => data?.schemaVersion === SCHEMA && data.status === 'ok' && typeof data.record?.answer === 'string';
    const api = {
      state, slot, listKey,
      list: () => slot(listKey()),
      program: handle => slot(handle),
      questions: handle => slot(questionsKey(handle)),
      answer: (handle, run) => slot(answerKey(handle, run)),
      choice: handle => state.choices.get(handle) || '',
      loadQuestions: handle => read(questionsKey(handle), {schemaVersion: SCHEMA, mode: 'questions', handle}, questionData),
      chooseAnswer(handle, run) {
        state.choices.set(handle, run || ''); onChange('choice');
        return run ? read(answerKey(handle, run), {schemaVersion: SCHEMA, mode: 'answer', handle, run}, answerData) : Promise.resolve(true);
      },
      now: () => clock() + state.offset,
      loadList: ({refresh = false} = {}) => read(listKey(), {schemaVersion: SCHEMA, mode: 'list', since: WINDOW, all: state.all, refresh}),
      setAll(on) { state.all = !!on; onChange('all'); return this.loadList(); },
      select(handle, {refresh = false} = {}) {
        state.selected = handle; onChange('select');
        return read(handle, {schemaVersion: SCHEMA, mode: 'program', handle, refresh});
      },
    };
    return api;
  }

  // The program's own entry in a payload (a program reply lists the selected entry; the list has every row).
  const entryOf = (payload, handle) => (payload?.entries || []).find(e => e?.handle === handle) || null;
  function defaultMarkdown(node, text) {
    const md = globalThis.opcMessageMarkdown;
    if (md?.render) md.render(node, text, true, {breaks: true}); else { node.textContent = text; node.dataset.rendering = 'text'; }
  }
  function fetchTransport(win) {
    return async body => {
      const response = await win.fetch('/api/boom', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      return {status: response.status, data: await response.json().catch(() => null)};
    };
  }

  // @beacon[
  //   id=opc-pane@boomMount,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mount read-only Boom with list and program panes, one snapshot refresh control, saved-question selection and exact-answer display on desktop and phone. Keep last-good data, source/publication ages, actual build failures and host handle links; automatic-build cooldown never blocks a read. No composer, generation action, cast menu or operation observer.,
  // ]
  function mount(host, options = {}) {
    const doc = host.ownerDocument || document, win = doc.defaultView || globalThis;
    const clock = typeof options.clock === 'function' ? options.clock : () => Date.now();
    const opener = typeof options.open === 'function' ? options.open : null;
    const closer = typeof options.close === 'function' ? options.close : null;
    const markdown = typeof options.markdown === 'function' ? options.markdown : defaultMarkdown;
    const ui = {shown: false, view: 'list', open: new Map(), expanded: new Set(), timer: 0, painted: null, questionsSignature: null};
    const model = createModel({transport: options.transport || fetchTransport(win), clock, onChange: () => paint()});
    const el = (tag, cls, text) => { const n = doc.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = String(text); return n; };
    const button = (cls, text, act, label) => {
      const b = el('button', cls, text); b.type = 'button'; b.dataset.boomAct = act;
      if (label) { b.setAttribute('aria-label', label); b.title = label; }
      return b;
    };
    const age = ms => { const s = el('span', 'boom-age', ago(ms, model.now())); if (known(ms)) s.dataset.at = String(ms); return s; };
    const when = ms => clockText(ms, model.now()) + ' · ' + ago(ms, model.now());

    const root = el('div', 'boom'); root.dataset.boomView = 'list'; if (options.dense) root.dataset.dense = 'true';
    const grid = el('div', 'boom-grid'), listPane = el('section', 'boom-pane boom-list'), detailPane = el('section', 'boom-pane boom-detail');
    listPane.setAttribute('aria-label', 'Boom: programs and jobs'); detailPane.setAttribute('aria-label', 'Boom: one program');
    const listScroll = el('div', 'boom-scroll'), detailScroll = el('div', 'boom-scroll');
    const listHead = el('div', 'boom-head'), detailHead = el('div', 'boom-head');
    listPane.append(listHead, listScroll); detailPane.append(detailHead, detailScroll);
    grid.append(listPane, detailPane); root.append(grid);
    host.replaceChildren(root);
    const questionRail = el('div', 'boom-questions'), questionLabel = el('label', 'boom-question-label', 'Questions');
    const questionSelect = el('select', 'boom-question-select'); questionSelect.setAttribute('aria-label', 'Standing account or a question boom');
    questionLabel.append(questionSelect);
    questionRail.append(questionLabel);
    detailPane.insertBefore(questionRail, detailScroll);
    questionSelect.addEventListener('change', () => void model.chooseAnswer(model.state.selected, questionSelect.value));

    // ---- the list: one header, the snapshot's own line, the qualification when a source was not observed, the rows by group
    function paintListHead() {
      const s = model.list(), payload = s.payload, all = model.state.all;
      const title = el('h2', 'boom-title'), sub = el('span', 'boom-sub', all ? 'everything in the last ' + (payload?.since || WINDOW) : 'last ' + (payload?.since || WINDOW));
      title.append(el('span', 'boom-mark', '💥'), el('span', 'boom-name', 'Boom'), sub);
      const allBtn = button('boom-btn boom-all', 'All', 'all', all ? 'Back to the usual list (the newest finished, running jobs)' : 'Every program, idle job and session in the window');
      allBtn.setAttribute('aria-pressed', String(all));
      const refresh = button('boom-btn boom-refresh', '↻', 'refresh-list', 'Refresh the list (a new snapshot; no summaries, no model)');
      if (s.pending) refresh.dataset.busy = 'true';
      listHead.replaceChildren(title, allBtn, refresh, ...(closer ? [button('boom-btn boom-close', 'Close', 'close', 'Close Boom')] : []));
    }
    function snapshotLine(s, label) {
      const line = el('div', 'boom-snap');
      if (s.payload) line.append(label + ' ' + clockText(s.payload.asOf, model.now()) + ' · ', age(s.payload.asOf));
      if (s.refreshing) line.append(el('span', 'boom-busy', ' · refreshing…'));
      else if (s.pending) line.append(el('span', 'boom-busy', s.payload ? ' · updating…' : 'Reading…'));
      return line;
    }
    // Incomplete coverage stays visibly unknown; its warning shares the HTTP error reader, never object coercion.
    function qualification(payload) {
      const out = [], missing = missingSources(payload);
      if (payload.status === 'partial' || missing.length)
        out.push(el('div', 'boom-warn', '⚠ Partial view' + (missing.length ? ': ' + missing.join(' and ') + ' not observed, so its sessions\' state is unknown (not idle) and counts may be low' : '') + '.'));
      const said = errorMessage(payload.error);
      if (said) out.push(el('div', 'boom-warn', '⚠ ' + said));
      for (const note of payload.notes || []) if (typeof note === 'string' && note.trim()) out.push(el('div', 'boom-note', note));
      return out;
    }
    // A failed read keeps the last good snapshot on screen with its own clocks, and says so.
    function failure(s) {
      if (!s.error) return [];
      return [el('div', 'boom-error', s.payload ? '⚠ No new snapshot: ' + s.error + '. Still showing the one from ' + clockText(s.payload.asOf, model.now()) + ' (' + ago(s.payload.asOf, model.now()) + ').'
        : '⚠ ' + s.error)];
    }
    function counts(payload) {
      const c = payload.counts || {}, unsure = missingSources(payload).length || payload.status === 'partial' ? '?' : '';
      const n = k => (Number.isSafeInteger(c[k]) ? c[k] : '?');
      const line = el('div', 'boom-counts');
      // the envelope carries counts.paused only when a program is paused (oc_view_now): read as counts.paused || 0
      const paused = Number.isSafeInteger(c.paused) ? c.paused : 0;
      line.append(el('span', 'boom-count', '▶ ' + n('running') + unsure + ' running'), el('span', 'boom-count', '✋ ' + n('needs_you') + ' need you'),
        ...(paused > 0 ? [el('span', 'boom-count', '⏸ ' + paused + ' paused')] : []),
        el('span', 'boom-count', '✓ ' + n('finished') + ' finished'), el('span', 'boom-count', n('jobs') + ' jobs (' + n('runningJobs') + unsure + ' running)'));
      return line;
    }
    function leadText(entry) {
      const lead = entry.lead;
      if (!lead) return 'no session observed';
      const who = entry.kind === 'program' ? conductorName(lead.number) : shortSid(lead.sid);
      if (!lead.status) return who + ' · state unknown';
      return who + ' ' + lead.status + (lead.status === 'idle' && known(lead.updatedAt) ? ' ' + ago(lead.updatedAt, model.now()).replace(' ago', '') : '');
    }
    function owedActorLabel(actor) {
      const key = String(actor || '').trim().toLowerCase();
      if (!key) return '';
      const rawMeta = typeof globalThis.opcAppMetadata?.get === 'function'
        ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata;
      const noteLabel = rawMeta?.note_parts?.labels?.[key];
      if (typeof noteLabel === 'string' && noteLabel.trim()) return noteLabel.trim();
      const standing = Array.isArray(rawMeta?.standing_agents)
        ? rawMeta.standing_agents.find(a => a && a.id === key) : null;
      if (typeof standing?.name === 'string' && standing.name.trim()) return standing.name.trim();
      const role = Array.isArray(rawMeta?.stamp_rows?.roles)
        ? rawMeta.stamp_rows.roles.find(r => r && r.seat_role_id === key && typeof r.display_label === 'string' && r.display_label.trim())
        : null;
      if (role) return role.display_label.trim();
      return key;
    }
    function openOwedItems(items) {
      if (!Array.isArray(items)) return [];
      return items.filter(item => {
        if (typeof item === 'string') return Boolean(item.trim());
        return Boolean(item && typeof item === 'object' && item.state === 'open');
      });
    }
    function formatOwedItem(item) {
      if (typeof item === 'string') return item;
      const textValue = typeof item?.text === 'string' ? item.text.trim() : '';
      const owners = Array.isArray(item?.owners) ? item.owners.map(owedActorLabel).filter(Boolean) : [];
      const prefix = owners.join(' + ');
      return prefix && textValue ? prefix + ': ' + textValue : (textValue || prefix);
    }
    function row(entry) {
      const program = entry.kind === 'program', box = el('div', 'boom-row');
      box.dataset.kind = entry.kind; box.dataset.group = entry.group; box.dataset.handle = entry.handle || '';
      box.setAttribute('role', 'button'); box.tabIndex = 0; box.setAttribute('data-opc-no-handles', '');
      box.dataset.boomAct = program ? 'select' : 'expand';
      if (program && entry.handle === model.state.selected) box.setAttribute('aria-current', 'true');
      const top = el('div', 'boom-row-top');
      top.append(el('span', 'boom-glyph', GLYPH[entry.group] || '·'), el('span', 'boom-row-title', entry.title || entry.handle || '(untitled)'), age(entry.updatedAt));
      const meta = el('div', 'boom-row-meta');
      const reason = String(entry.reason || '').split(' · ')[0];
      const bits = [program ? entry.handle : entry.kind, reason, leadText(entry)];
      if (entry.busyCount > 0) bits.push(entry.busyCount + ' busy');
      if (entry.sealed) bits.push('sealed ' + entry.sealed);
      meta.textContent = bits.filter(Boolean).join(' · ');
      box.append(top, meta);
      const owed = openOwedItems(entry.owed).map(formatOwedItem).filter(Boolean);
      if (owed.length) box.append(el('div', 'boom-row-owed', 'Owed: ' + owed[0] + (owed.length > 1 ? ' (+' + (owed.length - 1) + ')' : '')));
      for (const marker of entry.markers || []) box.append(el('div', 'boom-row-marker', marker));
      if (!program && ui.expanded.has(entry.handle)) {
        const more = el('div', 'boom-row-more');
        more.append(el('div', null, 'Lead session ' + (entry.lead?.sid || 'unknown') + (entry.lead?.status ? ' · ' + entry.lead.status : ' · state unknown')),
          el('div', null, 'Last active ' + when(entry.updatedAt)), ...(entry.reason ? [el('div', null, entry.reason)] : []));
        box.append(more);
      }
      return box;
    }
    function paintList() {
      const s = model.list(), payload = s.payload, top = listScroll.scrollTop;
      const parts = [snapshotLine(s, 'Snapshot'), ...failure(s)];
      if (payload) {
        parts.push(counts(payload), ...qualification(payload));
        const entries = payload.entries.filter(e => e && typeof e === 'object');
        for (const [group, glyph, label] of GROUPS) {
          const rows = entries.filter(e => e.group === group);
          if (!rows.length) continue;
          const section = el('section', 'boom-group'); section.dataset.group = group;
          section.append(el('h3', 'boom-group-head', glyph + ' ' + label + ' · ' + rows.length), ...rows.map(row));
          parts.push(section);
        }
        if (!entries.length) parts.push(el('div', 'boom-empty', 'Nothing active in this window.'));
        const o = payload.omitted || {}, hidden = [['finishedPrograms', 'finished programs'], ['idleJobs', 'idle jobs'], ['otherSessions', 'other sessions']]
          .filter(([k]) => o[k] > 0).map(([k, words]) => o[k] + ' ' + words);
        if (hidden.length && !model.state.all) {
          const foot = el('div', 'boom-foot');
          foot.append(el('span', null, 'Not listed: ' + hidden.join(' · ') + ' '), button('boom-link', 'Show them (All)', 'all'));
          parts.push(foot);
        }
        const beyond = Array.isArray(payload.starredBeyond) ? payload.starredBeyond.filter(h => typeof h === 'string') : [];
        if (beyond.length) {
          const box = el('div', 'boom-beyond');
          box.append(el('div', 'boom-beyond-head', '⭐ Starred and waiting on you, last active before this window:'));
          for (const handle of beyond) { const b = button('boom-chip', handle, 'select'); b.dataset.handle = handle; b.setAttribute('data-opc-no-handles', ''); box.append(b); }
          parts.push(box);
        }
      } else if (!s.pending && !s.error) parts.push(el('div', 'boom-empty', 'Nothing read yet.'));
      listScroll.replaceChildren(...parts);
      listScroll.scrollTop = top;
    }

    // ---- one program: its header, its ages, then its blocks (summary, card, Conductors, busy sessions, records)
    function block(key, title, meta, body, open = true) {
      const box = el('details', 'boom-block'); box.dataset.key = key;
      box.open = ui.open.has(key) ? ui.open.get(key) : open;
      const head = el('summary', 'boom-block-head');
      const caption = el('span', 'boom-block-meta');
      if (meta?.nodeType) caption.append(meta); else if (meta) caption.textContent = meta;
      head.append(el('span', 'boom-block-title', title), ...(meta ? [caption] : []));
      box.append(head, ...body);
      box.addEventListener('toggle', () => ui.open.set(key, box.open));
      return box;
    }
    const text = (cls, value) => { const n = el('div', 'boom-md ' + (cls || '')); markdown(n, String(value ?? '')); return n; };
    // A failed build and its cooldown are recorded facts. Fetching saved output never requests another build.
    const FAILED_STAGE = {writer: 'Writer failed', publication: 'Publication failed',
      owner: 'Background owner stopped', launch: 'Launch failed', render: 'Render failed'};
    function buildFailure(update) {
      const stage = FAILED_STAGE[update?.failedStage] || 'Account build failed';
      const code = update?.errorCode ? ' (' + update.errorCode + ')' : '';
      return stage + code + (update?.error ? ': ' + update.error : '.');
    }
    function cooldownLine(eligibility) {
      if (!eligibility || !(eligibility.failedCooldownActive || eligibility.automaticEligible === false)) return '';
      const until = known(eligibility.retryEligibleAt) ? ' until ' + clockText(eligibility.retryEligibleAt, model.now()) : '';
      return 'Automatic builds wait for the failed-build cooldown' + until + '. Fetch the latest only reads saved output.';
    }
    function summaryBlock(summary, asOf) {
      if (!summary) return block('summary', 'Standing account', null, [el('div', 'boom-dim', 'No standing account in this snapshot.')]);
      const body = [], update = summary.update;
      if (summary.status === 'ready') {
        const how = [summary.cached ? 'from the summary cache' : 'newly written', [summary.model, summary.effort].filter(Boolean).join(' · '),
          typeof summary.seconds === 'number' ? summary.seconds.toFixed(1) + ' s' : ''].filter(Boolean).join(' · ');
        const cachedAge = summary.cache?.ageSeconds;
        const accountAt = typeof cachedAge === 'number' && Number.isFinite(cachedAge) && known(asOf) ? asOf - cachedAge * 1000 : summary.at;
        const meta = el('span'); meta.append('written ' + clockText(summary.at, model.now()) + ' · ', age(accountAt));
        body.push(text('boom-summary', summary.text || ''), el('div', 'boom-prov', how));
        if (update) body.push(el('div', update.state === 'failed' ? 'boom-error' : 'boom-note',
          update.state === 'failed' ? 'The latest account build failed: ' + buildFailure(update) + ' This is the earlier account.'
            : update.state === 'cancelled' ? 'The latest account build was cancelled. This is the earlier account.'
            : update.state === 'ready' ? 'The account build is ready.' : 'A newer account is being built · ' + update.state + '.'));
        const cooldown = cooldownLine(summary.retryEligibility);
        if (cooldown) body.push(el('div', 'boom-note', cooldown));
        return block('summary', 'Standing account', meta, body);
      }
      const said = {disabled: 'Summary off for this view.', skipped: 'Summary skipped' + (summary.error ? ': ' + summary.error : '.'),
        unavailable: 'Summary unavailable' + (summary.error ? ': ' + summary.error : '.')}[summary.status] || 'Summary: ' + summary.status;
      body.push(el('div', summary.status === 'unavailable' ? 'boom-warn' : 'boom-dim', said));
      if (update) body.push(el('div', update.state === 'failed' ? 'boom-error' : 'boom-note',
        update.state === 'failed' ? buildFailure(update) : update.state === 'cancelled' ? 'The latest account build was cancelled.'
          : update.state === 'ready' ? 'The account build is ready.' : 'A newer account is being built · ' + update.state + '.'));
      const cooldown = cooldownLine(summary.retryEligibility);
      if (cooldown) body.push(el('div', 'boom-note', cooldown));
      return block('summary', 'Standing account', summary.status, body);
    }
    function cardBlock(card) {
      if (!card) return block('card', 'Card', null, [el('div', 'boom-dim', '📇 No card yet.')]);
      const parts = [];
      const stamp = part => [part.state, known(part.at) ? when(part.at) : null, part.by ? 'by ' + part.by : null].filter(Boolean).join(' · ');
      const openCardOwed = openOwedItems(card.owed?.items);
      if (openCardOwed.length) {
        const owed = el('div', 'boom-card-part boom-owed');
        owed.append(el('div', 'boom-card-head', 'Owed · ' + stamp(card.owed)));
        const list = el('ul', 'boom-owed-list'); for (const item of openCardOwed) list.append(el('li', null, formatOwedItem(item))); owed.append(list);
        parts.push(owed);
      }
      if (card.result) {
        const result = el('div', 'boom-card-part');
        result.append(el('div', 'boom-card-head', 'Result · ' + stamp(card.result)), text(null, card.result.text || ''));
        if (known(card.resumedAt) && known(card.result.at) && card.result.at < card.resumedAt)
          result.append(el('div', 'boom-warn', '(resumed ' + clockText(card.resumedAt, model.now()) + ': this Result is older than the resume)'));
        parts.push(result);
      }
      if (card.purpose) {
        const purpose = el('div', 'boom-card-part');
        purpose.append(el('div', 'boom-card-head', 'Purpose · ' + stamp(card.purpose)), text(null, card.purpose.text || ''));
        parts.push(purpose);
      }
      return block('card', 'Card', null, parts.length ? parts : [el('div', 'boom-dim', 'The card is empty.')]);
    }
    function conductorBlock(c, last) {
      const name = conductorName(c.number), body = [];
      for (const m of c.messages || []) {
        const msg = el('div', 'boom-msg');
        msg.append(el('div', 'boom-msg-head', clockText(m.at, model.now()) + ' · ' + ago(m.at, model.now()) + (m.cropped ? ' · cropped: its middle is left out' : '')), text(null, m.text || ''));
        body.push(msg);
      }
      if (!(c.messages || []).length && !c.error) body.push(el('div', 'boom-dim', 'No assistant messages read.'));
      if (c.latestTool) body.push(el('div', 'boom-tool', '🔧 latest tool call ' + clockText(c.latestTool.at, model.now()) + ' · ' + (c.latestTool.text || '')));
      if (c.wakeTexts > 0) body.push(el('div', 'boom-dim', '+' + c.wakeTexts + ' later wake-up texts, collapsed'));
      if (c.error) body.push(el('div', 'boom-warn', '⚠ ' + c.error));
      const meta = [c.role === 'previous' ? 'previous' : 'current', c.status || 'state unknown', shortSid(c.sid)].join(' · ');
      return block('conductor:' + (c.sid || name), name, meta, body, last);
    }
    function busyBlock(busy, omitted) {
      const body = busy.map(b => {
        const item = el('div', 'boom-busy-row');
        item.append(el('div', 'boom-busy-head', [b.title || shortSid(b.sid), [b.role, b.agent].filter(Boolean).join('/'), b.status || 'state unknown', ago(b.updatedAt, model.now())].filter(Boolean).join(' · ')));
        if (b.latestText) item.append(el('div', 'boom-busy-text', b.latestText));
        return item;
      });
      if (omitted > 0) body.push(el('div', 'boom-dim', '… ' + omitted + ' more busy'));
      return block('busy', 'Busy sessions · ' + (busy.length + (omitted > 0 ? omitted : 0)), null, body);
    }
    function paintDetailHead(entry, s) {
      const handle = model.state.selected, title = el('div', 'boom-dtitle');
      title.append(el('span', 'boom-glyph', GLYPH[entry?.group] || '·'), el('span', 'boom-dname', entry?.title || handle || 'Choose a program'));
      const parts = [button('boom-btn boom-back', '‹', 'back', 'Back to the list'), title];
      if (handle) {
        const r = button('boom-btn boom-refresh', '↻', 'refresh-program', 'Fetch the latest account and saved question list; no build');
        if (s?.pending) r.dataset.busy = 'true';
        parts.push(r);
      }
      if (closer) parts.push(button('boom-btn boom-close', 'Close', 'close', 'Close Boom'));
      detailHead.replaceChildren(...parts);
    }
    function paintQuestions(handle) {
      questionRail.hidden = !handle;
      if (!handle) return;
      const s = model.questions(handle), rows = s.payload?.questions || [], choice = model.choice(handle);
      const signature = JSON.stringify([handle, choice, rows.map(row => [row.runId, row.question, row.answeredAt])]);
      if (ui.questionsSignature !== signature) {
        const standing = el('option', null, 'Standing account'); standing.value = '';
        const options = rows.map(row => {
          const at = typeof row.answeredAt === 'number' ? row.answeredAt * 1000 : Date.parse(row.answeredAt);
          const date = Number.isFinite(at) && at > 0 ? new Date(at).toLocaleString([], {month: 'short', day: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit'}) : 'Date unknown';
          const words = String(row.question || '(question not recorded)').replace(/\s+/g, ' ').trim();
          const option = el('option', null, date + ' · ' + words.slice(0, 160)); option.value = row.runId; return option;
        });
        if (choice && !rows.some(row => row.runId === choice)) { const held = el('option', null, 'Selected answer · ' + choice); held.value = choice; options.push(held); }
        questionSelect.replaceChildren(standing, ...options); questionSelect.value = choice; ui.questionsSignature = signature;
      }
      questionSelect.title = s.error ? 'Question list: ' + s.error : s.pending ? 'Reading question booms…' : rows.length + ' question booms, newest first, whoever asked them';
    }
    function paintDetail() {
      const handle = model.state.selected;
      const s = handle ? model.program(handle) : null, payload = s?.payload || null;
      const listed = handle ? entryOf(model.list().payload, handle) : null, entry = entryOf(payload, handle) || listed;
      paintDetailHead(entry, s);
      paintQuestions(handle);
      const top = ui.painted === handle ? detailScroll.scrollTop : 0;
      if (!handle) { detailScroll.replaceChildren(el('div', 'boom-empty', 'Choose a program to read its card, its Conductors\' latest words and its summary.')); ui.painted = null; return; }
      const parts = [];
      const id = el('div', 'boom-id'), open = button('boom-btn boom-open', '📄 ' + handle, 'open', 'Open ' + handle + ' in View');
      open.dataset.handle = handle; open.setAttribute('data-opc-no-handles', '');
      id.append(open);
      if (entry) id.append(el('span', 'boom-id-text', [entry.reason, leadText(entry), entry.busyCount > 0 ? entry.busyCount + ' busy' : null, entry.sealed ? 'sealed ' + entry.sealed : null].filter(Boolean).join(' · ')));
      parts.push(id);
      const questions = model.questions(handle);
      if (questions.error) parts.push(el('div', 'boom-error', 'Question list could not be updated: ' + questions.error));
      const chosen = model.choice(handle);
      if (chosen) {
        const answer = model.answer(handle, chosen), record = answer.payload?.record;
        if (answer.error) parts.push(el('div', 'boom-error', 'Answer could not be read: ' + answer.error));
        if (record) {
          parts.push(el('h3', 'boom-answer-title', record.question || 'Question boom'),
            el('div', 'boom-note', 'Answered ' + new Date(record.answeredAt * 1000).toLocaleString() + (record.partial ? ' · partial answer' : '')),
            text('boom-answer', record.answer));
        } else parts.push(el('div', 'boom-dim', answer.pending ? 'Reading the stored answer…' : 'Choose a question to read its answer.'));
        detailScroll.replaceChildren(...parts); detailScroll.scrollTop = top; ui.painted = handle; return;
      }
      const snap = snapshotLine(s, 'Snapshot');
      if (payload?.cacheHit) snap.append(el('span', 'boom-dim', ' · reused (↻ takes a new one)'));
      parts.push(snap, ...failure(s));
      if (payload) parts.push(...qualification(payload));
      if (!payload && !s.pending && !s.error) parts.push(el('div', 'boom-empty', 'Not read yet.'));
      for (const marker of entry?.markers || []) parts.push(el('div', 'boom-row-marker', marker));
      const detail = entryOf(payload, handle)?.detail;
      if (payload && !detail) parts.push(el('div', 'boom-dim', 'This snapshot carries no expanded detail for ' + handle + '.'));
      if (detail) {
        const owed = openOwedItems(entry.owed);
        if (owed.length && !openOwedItems(entry.card?.owed?.items).length) {
          const box = el('div', 'boom-owed'); box.append(el('div', 'boom-card-head', 'Owed'));
          const list = el('ul', 'boom-owed-list'); for (const item of owed) list.append(el('li', null, formatOwedItem(item))); box.append(list); parts.push(box);
        }
        parts.push(summaryBlock(detail.summary, payload.asOf), cardBlock(entry.card));
        const conductors = Array.isArray(detail.conductors) ? detail.conductors : [];
        if (conductors.length) conductors.forEach((c, i) => parts.push(conductorBlock(c, i === conductors.length - 1)));
        else parts.push(block('conductors', 'Conductors', null, [el('div', 'boom-dim', 'No Conductor observed.')]));
        const busy = Array.isArray(detail.busy) ? detail.busy : [];
        if (busy.length || detail.omittedBusy > 0) parts.push(busyBlock(busy, detail.omittedBusy));
        if (detail.records) parts.push(block('records', 'Records', null, [el('div', 'boom-records', detail.records)]));
      } else if (entry && !payload) parts.push(el('div', 'boom-dim', 'Its card, its Conductors\' latest words and its summary arrive with its snapshot.'));
      detailScroll.replaceChildren(...parts);
      detailScroll.scrollTop = top;
      ui.painted = handle;
    }
    function paint() {
      root.dataset.boomView = ui.view;
      root.dataset.selected = model.state.selected ? 'true' : 'false';
      paintListHead(); paintList(); paintDetail();
    }
    // Ages move on while Boom is on screen (text only; nothing is read).
    function tick() {
      const now = model.now();
      for (const n of root.querySelectorAll('.boom-age[data-at]')) n.textContent = ago(Number(n.dataset.at), now);
    }

    function select(handle, opts = {}) {
      if (typeof handle !== 'string' || !handle) return Promise.resolve(false);
      ui.view = 'program';
      return Promise.all([model.select(handle, opts), model.loadQuestions(handle)]);
    }
    function back() { ui.view = 'list'; paint(); }
    function refreshList() { return model.loadList({refresh: true}); }
    function act(target) {
      const kind = target.dataset.boomAct;
      if (kind === 'refresh-list') return void refreshList();
      if (kind === 'all') return void model.setAll(!model.state.all);
      if (kind === 'close') return void closer?.();
      if (kind === 'back') return back();
      if (kind === 'refresh-program') {
        const handle = model.state.selected, chosen = model.choice(handle);
        void model.select(handle, {refresh: true}); void model.loadQuestions(handle);
        if (chosen) void model.chooseAnswer(handle, chosen);
        return;
      }
      if (kind === 'select') return void select(target.dataset.handle);
      if (kind === 'open') return void opener?.(target.dataset.handle, {from: 'boom'});
      if (kind === 'expand') { const h = target.dataset.handle; if (ui.expanded.has(h)) ui.expanded.delete(h); else ui.expanded.add(h); paint(); }
    }
    root.addEventListener('click', event => {
      const target = event.target.closest?.('[data-boom-act]');
      if (target && root.contains(target)) act(target);
    });
    root.addEventListener('keydown', event => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      const target = event.target;
      if (target?.classList?.contains('boom-row')) { event.preventDefault(); act(target); }
    });
    function show() {
      ui.shown = true; paint();
      if (!ui.timer) ui.timer = win.setInterval(tick, TICK_MS);
      if (model.state.selected) void model.loadQuestions(model.state.selected);
      return model.loadList();
    }
    function hide() { ui.shown = false; if (ui.timer) { win.clearInterval(ui.timer); ui.timer = 0; } }
    paint();
    return Object.freeze({show, hide, refresh: refreshList, select, back, setAll: on => model.setAll(on), model, element: root, isShown: () => ui.shown});
  }

  return Object.freeze({mount, createModel, ago, clockText, conductorName, SCHEMA, WINDOW});
})();
globalThis.opcBoom = opcBoom;
