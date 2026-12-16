// Standing-agents Read › asks the Claude host listing for ONE exact executionId row, never a list walk,
// and shares the page-local diagnostics id through globalThis.opcPaneTabId. Offline VM fixture only.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {metadataApi} = require('./_app_metadata_fixture.cjs');
const ref = c => c.repeat(32);
const STATIC = path.join(__dirname, '..', 'static');
const response = (data, status = 200) => { const raw = JSON.stringify(data); return {ok: status < 400, status, text: async () => raw, json: async () => JSON.parse(raw)}; };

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
    document:doc, crypto:{randomUUID:() => 'uuid-' + (++ids)}, opcAppMetadata:metadataApi()};
  ctx.globalThis = ctx;
  if (primedTab !== undefined) ctx.opcPaneTabId = primedTab;
  vm.runInNewContext(SA_SOURCE, ctx, {filename:'standing-agents.js'});
  const instance = ctx.opcStandingAgents.mount(root, {fetch:view.fetch, phone:true, readAtOnce:false});
  return {instance, calls, posted, ctx};
}
const SA_SID = 'cc-33333333-3333-4333-8333-333333333333';
const saRow = extra => ({source:'host', role:'Manager', uuid:SA_SID.slice(3), executionId:SA_SID,
  sessionRef:ref('J'), scopes:[{label:'main', scopeRef:ref('M')}], ...extra});
const reading = {ok:true, status:{status:'covering', session:SA_SID, backend:'claude'}};

test('standing agents Read › asks for one executionId row and shares the page diagnostics id', async () => {
  const sa = standingAgents({primedTab:'pane-shared-7', answer:() => response({schemaVersion:1, backend:'claude', sessions:[saRow({role:'worker'})]})});
  sa.instance.state.readings = {inbox:reading};
  await sa.instance.openConversation({id:'inbox', name:'Inbox'});
  await sa.instance.openConversation({id:'inbox', name:'Inbox'});
  assert.equal(sa.calls.length, 2);
  for (const call of sa.calls) {
    assert.equal(call.url, '/api/claude/sessions?details=0&executionId=' + SA_SID);
    assert.equal(call.options.headers['X-Pane-Tab'], 'pane-shared-7');
  }
  assert.equal(sa.ctx.opcPaneTabId, 'pane-shared-7');
  assert.equal(sa.posted.length, 2);
  assert.equal(sa.posted[0].data.type, 'open-session');
  assert.equal(sa.posted[0].data.session.executionId, SA_SID);
  assert.equal(sa.posted[0].data.session.role, 'worker');
});

test('standing agents Read › opens nothing from an empty or wrongly identified one-row answer', async () => {
  const cases = [[], [saRow({role:'subagent'})], [saRow({source:'native'})], [saRow({executionId:'cc-other'})],
    [saRow({scopes:[]})]];
  for (const rows of cases) {
    const sa = standingAgents({answer:() => response({schemaVersion:1, backend:'claude', sessions:rows})});
    sa.instance.state.readings = {inbox:reading};
    await sa.instance.openConversation({id:'inbox', name:'Inbox'});
    assert.deepEqual(sa.posted, [], JSON.stringify(rows));
    assert.match(sa.instance.state.notes.inbox, /is not live on the host right now/);
  }
});
