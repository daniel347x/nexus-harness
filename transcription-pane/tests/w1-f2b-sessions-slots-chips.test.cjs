// W1-F2b P3. The real Programs renderer and its published opcSidebar binding.
// As in claude-live-sessions.test.cjs, only DOM, clocks and HTTP are inert.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {inject} = require('./_app_metadata_fixture.cjs');
const readStatic = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const source = readStatic('sessions.js');
const NOW = 1_800_000_000_000;
const currentObservation = () => ({
  status: 'current', asOf: NOW / 1000,
  coverage: {claude: 'ok', antigravity: 'ok', opencode: 'ok'}, reasons: [],
});
const hostEnvelope = extra => ({schemaVersion: 1, backend: 'claude', status: 'complete', hasMore: false, ...extra});

function find(root, cls) {
  const found = [];
  const walk = node => {
    if (String(node.className || '').split(' ').includes(cls)) found.push(node);
    for (const child of node.children || []) walk(child);
  };
  walk(root);
  return found;
}

function fixture({hosts = [], opencode = []} = {}) {
  const nodes = new Map(), requests = [];
  const state = {hosts, opencode, now: NOW, claudeObservation: currentObservation(),
    opencodeObservation: currentObservation(), failHost: null, failOpenCode: null};
  let doc;
  class Node {
    constructor(tag = 'div') {
      this.tag = tag; this.ownerDocument = doc; this.children = []; this.parentNode = null;
      this.content = ''; this.attributes = {}; this.dataset = {}; this.value = '';
      this.className = ''; this.scrollTop = 0; this.clientHeight = 100;
      this.style = {setProperty: (key, value) => { this.attributes[key] = value; }};
      const classes = new Set();
      this.classList = {add: key => classes.add(key), contains: key => classes.has(key),
        toggle: (key, on) => on ? classes.add(key) : classes.delete(key)};
    }
    set textContent(value) { this.content = String(value); this.replaceChildren(); }
    get textContent() { return this.content + this.children.map(child => child.textContent).join(''); }
    append(...items) {
      for (const item of items) {
        if (item.tag === 'fragment') { this.append(...[...item.children]); continue; }
        item.remove(); item.parentNode = this; this.children.push(item);
      }
    }
    prepend(item) { item.remove(); item.parentNode = this; this.children.unshift(item); }
    insertBefore(item, next) { item.remove(); item.parentNode = this; this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, item); }
    replaceChildren(...items) { for (const child of this.children) child.parentNode = null; this.children = []; this.append(...items); }
    remove() { if (this.parentNode) { const parent = this.parentNode; parent.children.splice(parent.children.indexOf(this), 1); this.parentNode = null; } }
    setAttribute(key, value) { this.attributes[key] = String(value); }
    getAttribute(key) { return this.attributes[key]; }
    removeAttribute(key) { delete this.attributes[key]; }
    toggleAttribute(key, force) { const on = force === undefined ? this.getAttribute(key) == null : !!force; on ? this.setAttribute(key, '') : this.removeAttribute(key); return on; }
    querySelector(selector) { return selector.startsWith('.') ? find(this, selector.slice(1))[0] || null : null; }
    querySelectorAll(selector) { return selector.startsWith('.') ? find(this, selector.slice(1)) : []; }
    hidePopover() {}
    matches() { return false; }
    addEventListener() {}
    removeEventListener() {}
    focus() {}
    scrollIntoView() {}
    get scrollHeight() { return 100; }
    getBoundingClientRect() { return {top: 0, bottom: 100}; }
  }
  const el = id => { if (!nodes.has(id)) { const node = new Node(); node.id = id; nodes.set(id, node); } return nodes.get(id); };
  doc = {hidden: false, activeElement: null, body: {dataset: {view: ''}}, getElementById: el,
    createElement: tag => new Node(tag), createDocumentFragment: () => new Node('fragment'),
    getSelection: () => null, addEventListener() {}, querySelector: () => null, querySelectorAll: () => []};
  const respond = (data, status = 200) => new Response(JSON.stringify(data), {status});
  const context = {
    Date: class extends Date { static now() { return state.now; } },
    TextEncoder, TextDecoder, AbortController, URL, URLSearchParams, Response,
    setTimeout: (callback, ms) => ms === 0 ? queueMicrotask(callback) : 0,
    clearTimeout() {}, setInterval() {}, BroadcastChannel: class { postMessage() {} },
    fetch: async (url, options) => {
      requests.push([url, options]);
      const parsed = new URL(url, 'http://fixture');
      if (parsed.pathname === '/api/claude/sessions') {
        if (state.failHost) return respond(hostEnvelope({status: 'read-failure', error: state.failHost}), 503);
        return respond(hostEnvelope({
          sessions: parsed.searchParams.get('role') === 'Manager' ? [] : state.hosts,
          host: {state: 'ok', rowsAsOf: state.now / 1000}, observation: state.claudeObservation,
        }));
      }
      if (parsed.pathname === '/api/opencode/programs') {
        if (state.failOpenCode) return respond({error: state.failOpenCode, status: 'unavailable'}, 503);
        return respond({schemaVersion: 1, backend: 'opencode', status: 'complete', observedAt: state.now / 1000,
          sessions: parsed.searchParams.get('role') === 'Manager' ? [] : state.opencode,
          observation: state.opencodeObservation});
      }
      if (parsed.pathname === '/api/opencode/activity') return respond({
        schemaVersion: 1, backend: 'opencode', status: 'complete', observedAt: state.now / 1000,
        active: state.opencode.filter(row => row.turn_live === true).map(row => row.id), sessions: [],
      });
      if (parsed.pathname === '/api/pins') return respond({schemaVersion: 1, pins: {}});
      if (parsed.pathname === '/api/showcase') return respond({schemaVersion: 1, showcase: {}});
      if (parsed.pathname === '/api/bookmarks') return respond({schemaVersion: 1, bookmarks: {}});
      if (parsed.pathname === '/api/session-notes') return respond({schemaVersion: 1, notes: {}});
      if (parsed.pathname === '/api/claude/turns') return respond(hostEnvelope({turnFacts: null}));
      if (parsed.pathname.startsWith('/api/program-cards') || parsed.pathname === '/api/history/trimmed')
        return respond({error: 'This fixture has no authored cards or History'}, 404);
      if (parsed.pathname.startsWith('/api/telemetry')) return respond({
        schemaVersion: 1, backend: 'telemetry', status: 'unavailable', error: 'No fixture telemetry', sessions: {},
      });
      throw new Error('No live network in this fixture: ' + url);
    },
  };
  const assets = ['conversation-reader.js', 'conversation-row.js', 'conversation.js', 'conversation-rounds.js'];
  let prelude = assets.filter(name => fs.existsSync(path.join(__dirname, '../static', name))).map(readStatic).join('\n');
  for (const name of ['tool-record-text.js', 'tool-preview-core.js'])
    prelude += '\n' + fs.readFileSync(path.join(__dirname, '../../chrome-extension/codenomad-session-watcher', name), 'utf8');
  prelude += '\n' + fs.readFileSync(path.join(__dirname, 'marks-legacy-shim.js'), 'utf8');
  prelude += '\nglobalThis.fetch = legacyMarks(globalThis.fetch);\n' + readStatic('marks.js');
  if (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js'))) prelude += '\n' + readStatic('conversation-selection.js');
  prelude += '\n' + readStatic('conversation-presenter.js');
  // Expose only contract-named predicates, preserving their actual bodies.
  const observed = source.replace('wire();return {list,',
    'wire();return {hostActivityFailure,backgroundCount,sidebarActivity,nodeRole,stripRowLines,positionLine,list,');
  inject(context);   // the page's one App metadata payload, as app-metadata.js provides it
  vm.createContext(context);
  vm.runInContext(prelude + '\n' + observed, context);
  context.document = doc;
  const api = context.opcClaudeHistory.create(doc, {limits: {maxResidentRows: 200}});
  api.state.collapseSeeded.has = () => true;
  api.state.treeCycle = undefined;
  // Execute the actual production publication statement over this real instance.
  // This is not a second implementation of opcSidebar.running.
  const at = source.indexOf('globalThis.opcSidebar=Object.freeze({');
  const publication = source.slice(at, source.indexOf('});', at) + 3);
  context.history = api;
  vm.runInContext(publication, context);
  return {api, sidebar: context.opcSidebar, el, state, requests,
    render() { api.setAllPrograms(true); api.inventory(true); },
    async load() { await api.list(); await api.ocList(); api.setAllPrograms(true); api.inventory(true); }};
}

function hostConductor(backend, number, program = 'TE5SN4') {
  const uuid = String(number).padStart(8, '0') + '-0000-4000-8000-000000000000';
  const title = 'Fixture ' + (backend === 'antigravity' ? 'Neon' : 'Claude') + ' program';
  return {
    source: 'host', backend, sessionRef: backend + '-' + number, uuid,
    executionId: (backend === 'antigravity' ? 'agy-' : 'cc-') + uuid, generation: 1,
    scopes: [{scopeRef: 'main', label: 'main'}], capabilities: {nativeInput: false, subagents: false},
    role: backend === 'antigravity' ? 'worker' : 'conductor', displayRole: 'conductor', roleSource: 'host',
    title, cwd: '/fixture', createdAt: NOW / 1000 - 100, lifecycle: 'live', state: 'ready',
    lineage: {program, kind: 'conductor', conductorN: number, title},
    liveState: {projected: true, phase: 'running', turn_live: true, owner: 'owned',
      own_turn: 'running', background_tasks: {}, last_activity_at: NOW / 1000 - 1},
  };
}

function openCodeConductor(program = 'TE5SN4') {
  // Browser-received OpenCode shape: top-level identity, no agent, metadata or lineage.
  return {backend: 'opencode', id: 'ses_w1f2bconductor12', program, kind: 'conductor', conductorN: 12,
    title: 'Fixture OpenCode program', busy: true, projected: true, phase: 'running', turn_live: true,
    createdAt: NOW / 1000 - 90, updatedAt: NOW / 1000 - 1};
}

test('the outer Rounds host reaches its real V2 bridge and leaves V1 visibility notifications alone', () => {
  const f = fixture(), messages = [], frame = f.el('v2-rounds-frame');
  frame.setAttribute('src', '/v2/?embed=rounds');
  frame.contentWindow = {postMessage: message => messages.push(message)};
  assert.equal(Object.hasOwn(globalThis, 'postToV2Frame'), false, 'no global bridge shim supplies the missing scope');
  f.api.state.v2RoundsOn = true;
  f.api.roundsHost(false);
  assert.deepEqual(JSON.parse(JSON.stringify(messages)), [{schemaVersion: 1, type: 'v2-visibility', visible: false}]);
  f.api.state.v2RoundsOn = false;
  f.api.roundsHost(false);
  assert.equal(messages.length, 1, 'V1 does not notify the V2 frame');
  f.api.state.v2RoundsOn = true;
  f.api.roundsHost(false);
  assert.equal(messages.length, 2, 'returning to V2 reuses the same bridge');
});

function renderedRow(f, item) {
  const opens = find(f.el('sessions-list'), 'session-open');
  return opens.find(node => node.dataset.anchor === item.key)?.parentNode;
}

test('neon_conductor_renders_in_numbered_slot_with_neon_chip', async () => {
  const neon = hostConductor('antigravity', 72), f = fixture({hosts: [neon]});
  await f.load();
  const program = f.api.state.tree.programs.find(p => p.core === 'TE5SN4'), item = program.slots.get(72);
  assert.equal(item?.id, neon.executionId, 'The typed Neon Conductor occupies slot 72');
  assert.equal(item.note, null);
  const row = renderedRow(f, item);
  assert.ok(row, 'The real Programs item renderer mounted the Neon row');
  const chip = find(row, 'backend-chip')[0];
  assert.ok(chip);
  const errors = [];
  if (chip.dataset.backend !== 'antigravity' || chip.textContent !== 'Neon')
    errors.push('Neon item chip is ' + chip.dataset.backend + ' / ' + chip.textContent);
  for (const [boundary, text] of [
    ['item', row.textContent], ['stripRowLines', f.api.stripRowLines(item).join('\n')],
    ['positionLine', f.api.positionLine(item).status],
  ]) {
    if (text.includes('Claude Code')) errors.push(boundary + ' mislabels Neon as Claude Code');
    if (text.includes('Conductor number not recorded')) errors.push(boundary + ' lost Conductor 72');
  }
  assert.deepEqual(errors, []);
});

test('claude_opus_069_shows_conductor_number_and_opencode_conductor_slots_uniformly', async () => {
  const opus = hostConductor('claude', 69), neon = hostConductor('antigravity', 72), oc = openCodeConductor();
  opus.model = 'claude-opus-5-5';
  assert.equal(Object.hasOwn(oc, 'lineage'), false);
  assert.equal(Object.hasOwn(oc, 'agent'), false);
  assert.equal(Object.hasOwn(oc, 'metadata'), false);
  const f = fixture({hosts: [opus, neon], opencode: [oc]});
  await f.load();
  const program = f.api.state.tree.programs.find(p => p.core === 'TE5SN4'), errors = [];
  for (const [number, sid, backend, label] of [
    [69, opus.executionId, 'claude', 'Claude Code'], [12, oc.id, 'opencode', 'OpenCode'],
    [72, neon.executionId, 'antigravity', 'Neon'],
  ]) {
    const item = program.slots.get(number);
    assert.equal(item?.id, sid);
    assert.equal(f.api.nodeRole(item), 'conductor');
    const row = renderedRow(f, item);
    assert.ok(row);
    assert.ok(row.textContent.includes('-' + String(number).padStart(3, '0')));
    assert.ok(!row.textContent.includes('Conductor number not recorded'));
    const chip = find(row, 'backend-chip')[0];
    assert.ok(chip);
    if (chip.dataset.backend !== backend || chip.textContent !== label)
      errors.push('Conductor ' + number + ' chip is ' + chip.dataset.backend + ' / ' + chip.textContent + '; expected ' + label);
  }
  assert.deepEqual(errors, []);
});

test('running_items_names_live_conductors_every_backend_never_conductor_not_listed', async () => {
  const opus = hostConductor('claude', 69, 'CLAUDE'), neon = hostConductor('antigravity', 72, 'NEON72');
  const oc = openCodeConductor('OPEN12'), f = fixture({hosts: [opus, neon], opencode: [oc]});
  await f.load();
  const errors = [];
  const inspect = label => {
    const snapshot = f.sidebar.running();
    for (const [program, sid] of [['CLAUDE', opus.executionId], ['OPEN12', oc.id], ['NEON72', neon.executionId]]) {
      const entry = snapshot.items.find(item => item.key === 'p:' + program);
      assert.ok(entry, label + ': a live program disappeared: ' + program);
      const conductor = entry.sessions.find(session => session.key === 's:' + sid);
      if (!conductor?.text.startsWith('Conductor: ')) errors.push(label + ': missing Conductor name for ' + program);
      if (!f.api.state.tree.programs.find(p => p.core === program).conductorListed)
        errors.push(label + ': conductorListed is false for ' + program);
      if (entry.lines.join('\n').includes('Conductor not listed'))
        errors.push(label + ': Running says Conductor not listed for ' + program);
    }
    if (f.el('sessions-list').textContent.includes('Conductor not listed'))
      errors.push(label + ': Programs says Conductor not listed');
  };
  inspect('canonical row shapes');
  // Section 6.3 also binds direct Room identity markers. A host transport may
  // carry either one; this is typed identity, not guessing from a title or role.
  for (const marker of ['isConductor', 'tenure']) {
    const direct = {...neon, lineage: {...neon.lineage}};
    delete direct.lineage.kind;
    if (marker === 'isConductor') direct.lineage.isConductor = true;
    else direct.tenure = {role: 'conductor', scope: 'program:[ap:NEON72]', number: 72, sub_ordinal: 0, current: true};
    f.state.hosts = [opus, direct];
    await f.api.list(); f.render();
    inspect('direct ' + marker + ' marker');
  }
  assert.deepEqual(errors, []);
});

test('host_activity_failure_and_degraded_observation_propagate_stale_unknown_never_quiet', async () => {
  const neon = hostConductor('antigravity', 72), oc = openCodeConductor('OPEN12');
  const f = fixture({hosts: [neon], opencode: [oc]});
  await f.load();
  f.state.claudeObservation = {status: 'stale', asOf: NOW / 1000,
    coverage: {antigravity: 'silent', claude: 'ok'}, reasons: ['antigravity silent']};
  await f.api.list(); f.render();
  const row = f.api.state.inventory.find(row => row.executionId === neon.executionId);
  assert.ok(row);
  const failure = f.api.hostActivityFailure(row), errors = [];
  if (typeof failure !== 'string' || !failure) errors.push('hostActivityFailure lost the silent-backend reason');
  const count = f.api.backgroundCount(row);
  if (count !== null) errors.push('backgroundCount is ' + String(count) + '; expected null, not a quiet zero');
  const activity = f.api.sidebarActivity(f.api.state.tree, f.api.state.sidebarRoots || []).get('s:' + neon.executionId);
  if (activity.own !== 'unknown' || activity.unknown !== true || !activity.error)
    errors.push('sidebarActivity masks degraded Neon observation as ' + activity.own);
  const snapshot = f.sidebar.running();
  if (snapshot.source !== 'stale' || !snapshot.error || !snapshot.observation)
    errors.push('opcSidebar.running returns ' + snapshot.source + ' without complete stale diagnostics');

  const empty = fixture();
  empty.state.failHost = 'Fixture Room inventory is unreadable';
  empty.state.failOpenCode = 'Fixture OpenCode inventory is unreadable';
  await empty.api.list(); await empty.api.ocList();
  const unavailable = empty.sidebar.running();
  if (unavailable.source !== 'unavailable' || !unavailable.error || !unavailable.observation)
    errors.push('Initially unreadable feeds return ' + unavailable.source + ' without unavailable diagnostics');
  assert.deepEqual(errors, []);
});
