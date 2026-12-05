// B2 exact reads: the Manager recovery, the launched-Manager watch and the standing-agents Read › each ask for
// ONE row (executionId= / uuid=), never a list walk; the ＋ New Manager model catalog loads at once and its
// 12 s browser budget says the App did not answer. Every Claude sessions GET carries one stable page-local
// diagnostics id, shared through globalThis.opcPaneTabId. Offline VM fixtures only: no port, process or provider.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {pane} = require('./pane-fixture.cjs');

const ref = c => c.repeat(32);
const OLD = '11111111-1111-4111-8111-111111111111';
const NEW = '22222222-2222-4222-8222-222222222222';
const STATIC = path.join(__dirname, '..', 'static');
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
const response = (data, status = 200) => { const raw = JSON.stringify(data); return {ok: status < 400, status, text: async () => raw, json: async () => JSON.parse(raw)}; };
const exact = (name, value) => '/api/claude/sessions?details=0&native=0&' + name + '=' + encodeURIComponent(value);

function managerRow(uuid, extra = {}) {
  return {schemaVersion:1, backend:'claude', source:'host', role:'Manager', scope:'main',
    uuid, executionId:'cc-'+uuid, generation:1, title:'Manager-Session-183', sessionLabel:'Manager-Session-183',
    targetRef:ref('N'), storeRef:ref('S'), sessionRef:ref('J'), scopeRef:ref('M'), leafRef:null, leafUuid:null,
    fileEpoch:null, contextIdentity:null, state:'ready', lifecycle:'live', cwd:'/w',
    capabilities:{nativeInput:true, controls:true, reconnect:true}, scopes:[{label:'main', scopeRef:ref('M')}], ...extra};
}
function authorityOf(row) {
  const t = {...row, leafRef:null, fileEpoch:null, leafUuid:null, contextIdentity:null, status:'authority'};
  return {schemaVersion:1, backend:'claude', status:'authority', source:'host', targetRef:t.targetRef,
    storeRef:t.storeRef, sessionRef:t.sessionRef, scopeRef:t.scopeRef, role:t.role, executionId:t.executionId,
    generation:t.generation, targetInfo:t};
}
function hintOf(uuid, extra = {}) {
  return {schemaVersion:1, backend:'claude', source:'host', role:'Manager', scope:'main', uuid, executionId:'cc-'+uuid,
    generation:1, targetRef:ref('T'), storeRef:ref('S'), sessionRef:ref('J'), scopeRef:ref('M'), leafRef:ref('L'),
    fileEpoch:ref('E'), leafUuid:null, title:'Manager-Session-182', cwd:'/w', lifecycle:'live',
    capabilities:{nativeInput:true, controls:true, reconnect:true}, ...extra};
}
const sessionsCalls = calls => calls.filter(call => call.url.startsWith('/api/claude/sessions'));

test('adopting a launched Manager asks for its exact uuid row on every poll, never a list walk', async () => {
  const f = pane();
  f.api.state.backend = 'claude';
  f.api.state.claudeTarget = hintOf(OLD);
  f.storage.set(f.api.K.claudeLaunch, JSON.stringify({uuid:NEW, name:'Manager-Session-183', phase:'waiting', started:Date.now()}));
  f.api.restoreLaunch();
  const row = managerRow(NEW), calls = [];
  let present = false;
  f.ctx.fetch = async (url, options) => {
    calls.push({url, headers: options?.headers || {}});
    if (url === exact('uuid', NEW)) return response({schemaVersion:1, backend:'claude', sessions:present ? [row] : []});
    if (url.startsWith('/api/claude/target?')) return response(authorityOf(row));
    throw new Error('unexpected ' + url);
  };
  f.box.value = 'draft kept';
  await f.api.adoptLaunchedManager();
  assert.notEqual(f.api.state.claudeLaunch, null, 'an absent row keeps the watch waiting');
  present = true;
  await f.api.adoptLaunchedManager();
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.api.state.claudeTarget.uuid, NEW);
  assert.equal(f.box.value, 'draft kept');
  const reads = sessionsCalls(calls);
  assert.deepEqual(reads.map(read => read.url), [exact('uuid', NEW), exact('uuid', NEW)]);
  for (const read of reads) {
    assert.ok(!read.url.includes('role=Manager') && !read.url.includes('cursor') && !read.url.includes('view='), read.url);
    assert.equal(read.headers['X-Pane-Tab'], f.ctx.opcPaneTabId);
  }
  assert.equal(typeof f.ctx.opcPaneTabId, 'string');
  assert.ok(f.ctx.opcPaneTabId.length > 0);
});

test('Manager recovery and reselect each read the one executionId row; the tab header stays the same id', async () => {
  const f = pane(), hint = hintOf(OLD), fresh = managerRow(OLD, {targetRef:ref('K'), sessionRef:ref('Q'), generation:2});
  f.api.state.backend = 'claude';
  f.api.state.claudeTargetHint = hint;
  f.box.value = 'unsaved dictation 😀';
  const calls = [];
  f.ctx.fetch = async (url, options) => {
    calls.push({url, headers: options?.headers || {}});
    if (url === exact('executionId', 'cc-'+OLD)) return response({schemaVersion:1, backend:'claude', sessions:[fresh]});
    if (url.startsWith('/api/claude/target?')) return response(authorityOf(fresh));
    throw new Error('unexpected ' + url);
  };
  await f.api.blockClaudeTarget(new Error('host generation changed from 1 to 2'));
  assert.equal(f.api.state.claudeReselect?.executionId, 'cc-'+OLD);
  assert.equal(f.api.state.claudeSuccessor, null);
  await f.api.reselectCurrentManager();
  assert.equal(f.api.state.claudeTarget.executionId, 'cc-'+OLD);
  assert.equal(f.api.state.claudeTarget.generation, 2);
  assert.equal(f.box.value, 'unsaved dictation 😀');
  const reads = sessionsCalls(calls);
  assert.equal(reads.length, 2);
  assert.ok(reads.every(read => read.url === exact('executionId', 'cc-'+OLD)));
  assert.ok(reads.every(read => !read.url.includes('role=Manager') && !read.url.includes('cursor')));
  const ids = new Set(reads.map(read => read.headers['X-Pane-Tab']));
  assert.equal(ids.size, 1, 'one page load keeps one X-Pane-Tab id');
  assert.equal([...ids][0], f.ctx.opcPaneTabId);
});

test('an ended Manager offers the row\'s successor; its click is one executionId read, never a list walk', async () => {
  const f = pane(), hint = hintOf(OLD);
  f.api.state.backend = 'claude';
  f.api.state.claudeTargetHint = hint;
  const heir = managerRow(NEW, {targetRef:ref('R'), sessionRef:ref('P'), scopeRef:ref('C')});
  const ended = managerRow(OLD, {state:'exited', lifecycle:'ended', cwd:'/w',
    capabilities:{nativeInput:false, controls:false, reconnect:false}, successor:{
      executionId:'cc-'+NEW, uuid:NEW, generation:1, role:'Manager', source:'host', state:'ready', lifecycle:'live',
      title:'Manager-Session-183', sessionRef:heir.sessionRef, targetRef:heir.targetRef, capabilities:{...heir.capabilities},
      scopes:[{label:'main', scopeRef:heir.scopeRef}]}});
  const calls = [];
  f.ctx.fetch = async (url, options) => {
    calls.push({url, headers: options?.headers || {}});
    if (url === exact('executionId', 'cc-'+OLD)) return response({schemaVersion:1, backend:'claude', sessions:[ended]});
    throw new Error('unexpected ' + url);
  };
  await f.api.blockClaudeTarget(new Error('the Manager ended'));
  assert.equal(f.api.state.claudeReselect, null);
  assert.equal(f.api.state.claudeSuccessor?.title, 'Manager-Session-183');
  assert.equal(f.api.state.claudeSuccessor?.executionId, 'cc-'+NEW);
  // Dan presses "Select live Manager": the advertised successor is read by its own exact id, once.
  f.ctx.fetch = async (url, options) => {
    calls.push({url, headers: options?.headers || {}});
    if (url === exact('executionId', 'cc-'+NEW)) return response({schemaVersion:1, backend:'claude', sessions:[heir]});
    if (url.startsWith('/api/claude/target?')) return response(authorityOf(heir));
    throw new Error('unexpected ' + url);
  };
  await f.api.reselectCurrentManager();
  assert.equal(f.api.state.claudeTarget.uuid, NEW);
  const reads = sessionsCalls(calls);
  assert.deepEqual(reads.map(read => read.url), [exact('executionId', 'cc-'+OLD), exact('executionId', 'cc-'+NEW)]);
  assert.ok(reads.every(read => !read.url.includes('role=Manager') && !read.url.includes('cursor')));
});

test('New Manager shows its loading line at once and times a silent catalog GET out as the App not answering', async () => {
  const f = pane({manualTimers:true});
  f.el('manager-new-runtime').value = 'opencode';
  const calls = [];
  f.ctx.fetch = (url, options) => new Promise((resolve, reject) => {
    calls.push({url, options});
    options.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
  });
  const pending = f.api.newManagerRuntime();
  assert.match(f.el('claude-new-status').textContent, /Loading OpenCode models/);
  await f.fireTimers();
  assert.equal(await pending, false);
  assert.match(f.el('claude-new-status').textContent, /the App did not answer in 12 s/);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/opencode/launch-defaults');
  assert.equal(calls[0].options.method, 'GET');
  assert.equal(calls[0].options.signal.aborted, true, 'the 12 s budget aborted the GET');
});

test('New Manager fills the catalog from the same GET and keeps no catalog on the device', async () => {
  const f = pane({manualTimers:true});
  f.el('manager-new-runtime').value = 'opencode';
  const calls = [];
  f.ctx.fetch = async (url, options) => {
    calls.push({url, options});
    if (url !== '/api/opencode/launch-defaults') throw new Error('unexpected ' + url);
    return response({schemaVersion:1, backend:'opencode', agents:['manager', 'manager-gpt'],
      models:[{providerID:'openai', id:'gpt-fixture', variants:{low:{}, high:{}, max:{}}}],
      mcp:[{name:'workflowy', status:'connected'}]});
  };
  const before = [...f.storage.keys()];
  assert.equal(await f.api.newManagerRuntime(), true);
  assert.match(f.el('claude-new-status').textContent, /OpenCode · explicit catalog model · MCP workflowy: connected/);
  assert.equal(calls.length, 1);
  assert.equal(f.el('opencode-new-model').value, 'openai/gpt-fixture');
  assert.deepEqual([...f.storage.keys()], before, 'no catalog or other state is written to the device');
});

// ---- standing-agents.js: the phone Programs Read › uses the same exact row read and page id.
const SA_SOURCE = fs.readFileSync(path.join(STATIC, 'standing-agents.js'), 'utf8');
function saNode(tag = 'div') {
  return {tagName:String(tag).toUpperCase(), children:[], dataset:{}, style:{}, hidden:false, textContent:'', value:'',
    className:'', classList:{add(){}, remove(){}, toggle(){}, contains(){return false}}, attributes:{},
    append(...kids){this.children.push(...kids);}, appendChild(kid){this.children.push(kid); return kid;},
    replaceChildren(...kids){this.children = kids;}, setAttribute(name, value){this.attributes[name] = String(value);},
    getAttribute(name){return this.attributes[name] ?? null;}, removeAttribute(name){delete this.attributes[name];},
    addEventListener(name, fn){this['on'+name] = fn;}, removeEventListener(){}, focus(){}, remove(){},
    querySelector(){return null;}, querySelectorAll(){return [];}};
}
function standingAgents({answer, primedTab} = {}) {
  const calls = [], posted = [], doc = {hidden:false, body:saNode('body'), createElement:saNode,
    createTextNode:text => ({textContent:String(text)}), getElementById:() => null, addEventListener(){}, removeEventListener(){}};
  doc.body.dataset = {};
  const view = {fetch: async (url, options) => {
      calls.push({url, options});
      return answer(url);
    },
    localStorage:{getItem:() => null, setItem(){}}, setTimeout:() => 0, clearTimeout(){}, setInterval:() => 0, clearInterval(){},
    parent:{postMessage:(data, origin) => posted.push({data, origin})}, origin:'http://pane.test'};
  doc.defaultView = view;
  const root = saNode('section');
  root.ownerDocument = doc;
  let ids = 0;
  const ctx = {console, Intl, Date, Math, JSON, URLSearchParams, Number, String, Array, Map, Set, Object, DOMException, Promise,
    document:doc, crypto:{randomUUID:() => 'uuid-' + (++ids)}};
  ctx.globalThis = ctx;
  if (primedTab !== undefined) ctx.opcPaneTabId = primedTab;
  vm.runInNewContext(SA_SOURCE, ctx, {filename:'standing-agents.js'});
  const instance = ctx.opcStandingAgents.mount(root, {fetch:view.fetch, phone:true, readAtOnce:false});
  return {instance, calls, posted, ctx};
}
const SA_SID = 'cc-33333333-3333-4333-8333-333333333333';
const saRow = extra => ({source:'host', role:'Manager', uuid:SA_SID.slice(3), executionId:SA_SID,
  sessionRef:ref('J'), scopes:[{label:'main', scopeRef:ref('M')}], ...extra});

test('standing agents Read › asks for one executionId row and shares the page diagnostics id', async () => {
  const sa = standingAgents({primedTab:'pane-shared-7', answer:() => response({schemaVersion:1, backend:'claude', sessions:[saRow({role:'worker'})]})});
  sa.instance.state.readings = {inbox:{ok:true, status:{status:'covering', session:SA_SID}}};
  await sa.instance.openConversation({id:'inbox', name:'Inbox'});
  await sa.instance.openConversation({id:'inbox', name:'Inbox'});
  assert.equal(sa.calls.length, 2);
  for (const call of sa.calls) {
    assert.equal(call.url, '/api/claude/sessions?details=0&executionId=' + SA_SID);
    assert.equal(call.options.headers['X-Pane-Tab'], 'pane-shared-7');
  }
  assert.equal(sa.ctx.opcPaneTabId, 'pane-shared-7');
  assert.equal(sa.posted.length, 2);
  assert.deepEqual(sa.posted[0].data.type, 'open-session');
  assert.equal(sa.posted[0].data.session.executionId, SA_SID);
  assert.equal(sa.posted[0].data.session.role, 'worker');
});

test('standing agents Read › opens nothing from an empty or wrongly identified one-row answer', async () => {
  const cases = [[], [saRow({role:'subagent'})], [saRow({source:'native'})], [saRow({executionId:'cc-other'})],
    [saRow({scopes:[]})]];
  for (const rows of cases) {
    const sa = standingAgents({answer:() => response({schemaVersion:1, backend:'claude', sessions:rows})});
    sa.instance.state.readings = {inbox:{ok:true, status:{status:'covering', session:SA_SID}}};
    await sa.instance.openConversation({id:'inbox', name:'Inbox'});
    assert.deepEqual(sa.posted, [], JSON.stringify(rows));
    assert.match(sa.instance.state.notes.inbox, /is not live on the host right now/);
  }
});
