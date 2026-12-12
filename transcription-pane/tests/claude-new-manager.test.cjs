// New Manager from the pane: one named fresh conversation, selected for Send once ready.
// Real app.js in the offline VM; inert transport; no process, socket, port or inference.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u29Model = (fs.existsSync(path.join(__dirname, '../static/conversation.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8') : '');
const __u23Selection = (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8') : '');
const {pane} = require('./pane-fixture.cjs');
const ORDER = fs.readFileSync(path.join(__dirname, '../static/manager-order.js'), 'utf8');
const REFINE_DEFAULTS = fs.readFileSync(path.join(__dirname, '../static/refine-defaults.js'), 'utf8');
const REFINE_SETTINGS = fs.readFileSync(path.join(__dirname, '../static/refine-settings.js'), 'utf8');
const CONTEXT_SERVICE = fs.readFileSync(path.join(__dirname, '../static/context-service.js'), 'utf8');
const REFINE_CORE = fs.readFileSync(path.join(__dirname, '../static/refine-core.js'), 'utf8');
const STRUCTURE_PASS = fs.readFileSync(path.join(__dirname, '../static/structure-pass.js'), 'utf8');
const DICTATION = fs.readFileSync(path.join(__dirname, '../static/dictation.js'), 'utf8');
const COMPOSER_CORE = fs.readFileSync(path.join(__dirname, '../static/composer-core.js'), 'utf8');
const COMPOSER = fs.readFileSync(path.join(__dirname, '../static/composer.js'), 'utf8');
const COMPOSER_VIEW = fs.readFileSync(path.join(__dirname, '../static/composer-view.js'), 'utf8');
const PHONE_COMPOSER = fs.readFileSync(path.join(__dirname, '../static/phone-composer.js'), 'utf8');
const COMPOSER_DELIVERY = fs.readFileSync(path.join(__dirname, '../static/composer-delivery.js'), 'utf8');
const ref = c => c.repeat(32);
const OLD = '11111111-1111-4111-8111-111111111111';
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
const response = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data)});

function oldTarget() {
  return {schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
    leafRef:ref('L'),fileEpoch:ref('E'),uuid:OLD,leafUuid:null,scope:'main',source:'host',title:'Manager-Session-182',
    cwd:'/w',executionId:'cc-'+OLD,generation:3,role:'Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true,reconnect:true}};
}

function setup({launchError = null, ready = true, managerNames = [], order = true, storage, defaults = null} = {}) {
  const f = pane({storage});
  // The sessions frame's manager-order.js and its Manager list (opcSidebar.managerNames), as on the real page.
  if (order) vm.runInContext(ORDER, f.ctx);
  vm.runInContext('Object.assign(this.api,{openNewSub,launchNewSub,saveFirstMessages})', f.ctx);
  f.api.state.backend = 'claude';
  f.api.state.claudeTarget = oldTarget();
  const server = {calls: [], launched: null, ready, launchError, posted: [], sends: [],
    messages: {manager: 'Greetings · this is going to be Manager-Session-{N}.', subSession: 'Greetings · sub-session {N}-{letter} of Manager-Session-{N}.\n\nReason for this sub-session: '}};
  f.el('claude-sessions-frame').contentWindow = {postMessage: message => server.posted.push(message),
    opcManagerOrder: order ? f.ctx.opcManagerOrder : undefined, opcSidebar: {managerNames: () => managerNames}};
  const info = () => ({schemaVersion:1,backend:'claude',targetRef:ref('N'),storeRef:ref('s'),sessionRef:ref('a'),scopeRef:ref('b'),
    leafRef:ref('c'),fileEpoch:ref('d'),uuid:server.launched,leafUuid:null,scope:'main',title:server.name,source:'host',
    executionId:'cc-'+server.launched,generation:1,role:'Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true,reconnect:true}});
  f.ctx.fetch = async (url, options) => {
    const body = options?.body && JSON.parse(options.body);
    server.calls.push({url, body});
    if (url === '/api/claude/launch-defaults')
      return response({schemaVersion:1,backend:'claude',name:'Manager-Session-183',model:'claude-opus-5-5',effort:'xhigh',...(defaults || {})});
    if (url === '/api/claude/first-messages') {
      if (body) for (const k of ['manager','subSession']) if (k in body) server.messages[k] = body[k] || 'default '+k;
      return response({schemaVersion:1,backend:'claude',...server.messages,defaults:{},custom:{}});
    }
    if (url === '/api/claude/send') {
      server.sends.push(body);
      const t = info();
      return response({schemaVersion:1,backend:'claude',targetRef:t.targetRef,executionId:t.executionId,generation:t.generation,uuid:t.uuid,
        status:'accepted',receipt:{execution_id:t.executionId,generation:t.generation,message_uuid:body.messageUuid,original:body.original,
          submitted:body.submitted,durable:true,acknowledged:true}});
    }
    if (url === '/api/claude/launch-manager') {
      if (server.holdLaunch) await server.holdLaunch;
      if (server.noReply) return response({error:'host reply pending'}, 502);
      if (server.launchError) return response({error: server.launchError}, 409);
      server.launched = body.nativeUuid; server.name = body.name;
      return response({schemaVersion:1,backend:'claude',executionId:'cc-'+body.nativeUuid,uuid:body.nativeUuid,name:body.name,
        generation:1,state:'initializing',hostStarted:false,sent:false});
    }
    if (url.startsWith('/api/claude/sessions')) {
      const rows = server.launched ? [{source:'host',uuid:server.launched,role:'Manager',executionId:'cc-'+server.launched,generation:1,
        state:server.rowState || (server.ready?'ready':'initializing'),lifecycle:server.lifecycle || (server.ready?'live':'pending'),
        capabilities:{nativeInput:server.ready,controls:server.ready},sessionRef:ref('a'),scopes:[{label:'main',scopeRef:ref('b')}]}] : [];
      return response({schemaVersion:1,backend:'claude',sessions:rows,hasMore:false});
    }
    if (/^\/api\/claude\/(events|target)\?/.test(url)) {
      const t = info();
      return response({schemaVersion:1,backend:'claude',targetRef:t.targetRef,status:'complete',sessionRef:t.sessionRef,
        scopeRef:t.scopeRef,leafRef:t.leafRef,fileEpoch:t.fileEpoch,events:[],targetInfo:t});
    }
    if (url.startsWith('/api/claude/state?')) return response({error:'not needed'}, 409);
    throw new Error('unexpected request '+url);
  };
  return {f, server};
}

test('New Manager launches one named conversation and selects it once ready; the old Manager is untouched', async () => {
  const {f, server} = setup();
  f.api.state.claudeManager = {targetRef:ref('T'),liveState:{pending_message_uuids:['m'],native_session_state:'running'}};
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, 'Manager-Session-183');
  assert.match(f.el('claude-new-status').textContent, /Manager-Session-182 is busy .*keeps running/);
  f.box.value = 'my unsent dictation';
  await f.api.launchNewManager();
  await settle();
  const post = server.calls.find(c => c.url === '/api/claude/launch-manager').body;
  assert.deepEqual(Object.keys(post).sort(), ['backend','effort','model','name','nativeUuid','schemaVersion']);
  assert.match(post.nativeUuid, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.deepEqual([post.name, post.model, post.effort], ['Manager-Session-183', 'claude-opus-5-5', 'xhigh']);
  assert.equal(f.api.state.claudeTarget.uuid, post.nativeUuid);
  assert.equal(f.api.state.claudeTarget.title, 'Manager-Session-183');
  assert.equal(f.api.isClaudeManager(), true);
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.box.value, 'my unsent dictation');  // the draft is never touched
  // Nothing went to the old Manager (no control or reconnect at all); the new one got its first message, once: the
  // saved default with its number filled in, never the draft, and its ACK neither clears nor copies anything.
  assert.ok(!server.calls.some(c => /\/api\/claude\/(control|reconnect)/.test(c.url)));
  assert.equal(server.sends.length, 1);
  assert.deepEqual([server.sends[0].executionId, server.sends[0].original, server.sends[0].submitted],
    ['cc-'+post.nativeUuid, 'Greetings · this is going to be Manager-Session-183.', 'Greetings · this is going to be Manager-Session-183.']);
  assert.equal(f.api.state.claudeSend.opening, true);
  assert.equal(f.api.state.claudeSend.acknowledged, true);
  assert.equal(f.box.value, 'my unsent dictation');
  assert.deepEqual(f.copies, []);
  assert.match(f.el('status').textContent, /First message sent to Manager-Session-183/);
  assert.deepEqual(server.posted.map(m => m.type), ['host-launch', 'browse-session']);
  assert.equal(server.posted[1].uuid, post.nativeUuid);
});

test('an explicit high choice survives refreshed defaults and is launched unchanged', async () => {
  const {f, server} = setup();
  vm.runInContext('wireNewManager()', f.ctx);
  await f.api.openNewManager();
  f.el('claude-new-effort').value = 'high';
  f.el('claude-new-effort').onchange({target:f.el('claude-new-effort')});
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-effort').value, 'high');
  await f.api.launchNewManager();
  assert.equal(server.calls.find(c => c.url === '/api/claude/launch-manager').body.effort, 'high');
});

test('the conversation top row’s ＋ and ↳ keep Programs’ hidden and disabled rule and open its one box under the row', async () => {
  const {f, server} = setup({managerNames: [['Manager-Session-219']]});
  // The frame's nodes, for what the fake DOM leaves out: the box moves between its two homes, and each holds what the box holds.
  const box = f.el('claude-new-box'), slot = f.el('history-new-slot'), home = f.el('claude-new-manager-row'), inBox = ['claude-new-box','claude-new-manager-form','claude-new-sub-form','claude-new-status'].map(f.el);
  for (const place of [slot, home]) { place.appendChild = node => { node.parentNode = place; }; place.contains = node => box.parentNode === place && inBox.includes(node); }
  const here = id => f.el(id).onclick();
  box.parentNode = home;
  f.el('claude-new-manager-form').hidden = f.el('claude-new-sub-form').hidden = true;
  vm.runInContext('wireNewManager()', f.ctx);
  assert.equal(f.el('history-new').hidden, false);
  f.api.state.backend = 'opencode'; f.api.renderNewManager();
  assert.equal(f.el('history-new').hidden, true);
  f.api.state.backend = 'claude'; f.api.renderNewManager();
  assert.equal(f.el('history-new').hidden, false);
  f.api.state.claudeLaunch = {phase:'launching'}; f.api.renderNewManager();
  assert.deepEqual(['history-new-manager','history-new-sub','claude-new-manager','claude-new-sub'].map(id => f.el(id).disabled), [true, true, true, true]);
  f.api.state.claudeLaunch = null; f.api.renderNewManager();
  assert.deepEqual(['history-new-manager','history-new-sub'].map(id => f.el(id).disabled), [false, false]);
  here('history-new-manager'); await settle();
  assert.equal(box.parentNode, slot);
  assert.equal(f.el('claude-new-manager-form').hidden, false);
  assert.equal(f.el('claude-new-name').value, 'Manager-Session-183');
  assert.match(f.el('claude-new-status').textContent, /first message goes out/);
  here('history-new-sub'); await settle();  // ↳ takes over, one box at a time
  assert.equal(f.el('claude-new-manager-form').hidden, true);
  assert.equal(f.el('claude-new-sub-form').hidden, false);
  assert.equal(f.el('claude-new-sub-title').textContent, 'Sub-session 219-a of Manager-Session-219');
  here('history-new-sub');  // a second click closes it, and the line goes with it
  assert.equal(f.el('claude-new-sub-form').hidden, true);
  assert.equal(f.el('claude-new-status').textContent, '');
  here('history-new-manager'); await settle();
  f.el('claude-new-cancel').onclick();
  assert.equal(f.el('claude-new-manager-form').hidden, true);
  assert.equal(f.el('claude-new-status').textContent, '');
  f.el('claude-new-status').textContent = 'a failure nobody reopened';
  f.el('claude-new-status').onclick();
  assert.equal(f.el('claude-new-status').textContent, '');
  // Programs' own button fetches the box home, and there the line stays, as ever.
  await f.api.openNewManager();
  assert.equal(box.parentNode, home);
  f.el('claude-new-cancel').onclick();
  assert.match(f.el('claude-new-status').textContent, /first message goes out/);
  f.el('claude-new-status').onclick();
  assert.match(f.el('claude-new-status').textContent, /first message goes out/);
  assert.ok(!server.calls.some(c => c.url === '/api/claude/launch-manager'));
});

test('with its checkbox off New Manager sends nothing; without manager-order.js it launches anyway and says so', async () => {
  for (const variant of ['unticked', 'no-order']) {
    const {f, server} = setup({order: variant !== 'no-order'});
    f.el('claude-new-name').value = 'Manager-Session-184';
    if (variant === 'unticked') f.el('claude-new-opening').checked = false;
    await f.api.launchNewManager();
    await settle();
    assert.equal(f.api.state.claudeTarget.title, 'Manager-Session-184', variant);
    assert.equal(server.sends.length, 0, variant);
    // No form defaults were loaded: the empty-field launch fallback must agree with the HTML and route.
    assert.equal(server.calls.find(c => c.url === '/api/claude/launch-manager').body.effort, 'xhigh', variant);
    assert.ok(!server.calls.some(c => c.url === '/api/claude/first-messages'), variant);
  }
});

test('↳ Sub-session names the newest primary’s next letter, fills the saved default and sends the edited text as the first message', async () => {
  const {f, server} = setup({managerNames: [['Manager-Session-219', 'x'], ['Manager-Session-219-a'], ['Manager-Session-219-c'], [null, 'Manager-Session-218-f']]});
  await f.api.openNewSub();
  assert.equal(f.el('claude-new-sub-form').hidden, false);
  assert.equal(f.el('claude-new-sub-title').textContent, 'Sub-session 219-d of Manager-Session-219');
  assert.equal(f.el('claude-new-sub-text').value, 'Greetings · sub-session 219-d of Manager-Session-219.\n\nReason for this sub-session: ');
  f.el('claude-new-sub-text').value += 'check the test run';
  await f.api.openNewSub();  // reopening keeps Dan's text for the same name
  assert.match(f.el('claude-new-sub-text').value, /check the test run$/);
  f.box.value = 'my unsent dictation';
  await f.api.launchNewSub();
  await settle();
  const post = server.calls.find(c => c.url === '/api/claude/launch-manager').body;
  assert.equal(post.name, 'Manager-Session-219-d');
  assert.equal(post.managerSession, '219-d');
  assert.equal(post.effort, 'xhigh');
  assert.equal(f.el('claude-new-sub-form').hidden, true);
  assert.equal(f.api.state.claudeTarget.title, 'Manager-Session-219-d');
  assert.equal(server.sends.length, 1);
  assert.equal(server.sends[0].original, 'Greetings · sub-session 219-d of Manager-Session-219.\n\nReason for this sub-session: check the test run');
  assert.equal(f.box.value, 'my unsent dictation');
});

test('↳ Sub-session with no numbered Manager listed starts nothing; Save and Restore defaults write the shared copy', async () => {
  const {f, server} = setup({managerNames: [[null, 'a4dfde44-748a-488c-9f8c-d46bad861f04']]});
  await f.api.openNewSub();
  assert.match(f.el('claude-new-status').textContent, /No numbered Manager-Session in the list yet/);
  await f.api.launchNewSub();
  assert.ok(!server.calls.some(c => c.url === '/api/claude/launch-manager'));
  f.el('claude-first-manager').value = 'Hi {N}'; f.el('claude-first-sub').value = 'Sub {N}-{letter}';
  await f.api.saveFirstMessages(false);
  assert.deepEqual(server.calls.at(-1).body, {schemaVersion:1, backend:'claude', manager:'Hi {N}', subSession:'Sub {N}-{letter}'});
  await f.api.saveFirstMessages(true);
  assert.deepEqual(server.calls.at(-1).body, {schemaVersion:1, backend:'claude', manager:'', subSession:''});
  assert.equal(f.el('claude-first-manager').value, 'default manager');
  assert.match(f.el('claude-new-status').textContent, /restored/);
});

test('a launch still starting is selected on a later poll, and survives a reload', async () => {
  const {f, server} = setup({ready: false});
  f.el('claude-new-name').value = 'Manager-Session-190';
  await f.api.launchNewManager();
  await settle();
  assert.equal(f.api.state.claudeTarget.uuid, OLD);
  assert.equal(f.api.state.claudeLaunch.phase, 'waiting');
  assert.match(f.el('claude-new-status').textContent, /starting .* selected automatically/);
  const saved = JSON.parse(f.storage.get('pane_claude_launch_v1'));
  assert.equal(saved.uuid, server.launched);
  f.api.state.claudeLaunch = null; f.api.restoreLaunch();      // a reload restores the watch
  assert.equal(f.api.state.claudeLaunch.uuid, server.launched);
  server.ready = true;
  await f.api.adoptLaunchedManager();
  assert.equal(f.api.state.claudeTarget.uuid, server.launched);
  assert.equal(f.storage.get('pane_claude_launch_v1'), undefined);
});

test('a refused launch shows the reason and changes nothing', async () => {
  const {f, server} = setup({launchError: 'the Manager prompt could not be composed: anchor drift; nothing was launched'});
  f.el('claude-new-name').value = 'Manager-Session-183';
  await f.api.launchNewManager();
  await settle();
  assert.match(f.el('claude-new-status').textContent, /not launched: the Manager prompt could not be composed/);
  assert.equal(f.api.state.claudeTarget.uuid, OLD);
  assert.equal(f.api.state.claudeLaunch, null);
  assert.ok(!server.calls.some(c => c.url.startsWith('/api/claude/sessions')));
});

test('choosing another target while the new Manager starts wins over the automatic selection', async () => {
  const {f, server} = setup({ready: false});
  f.el('claude-new-name').value = 'Manager-Session-183';
  await f.api.launchNewManager();
  await settle();
  f.api.state.claudeTarget = oldTarget();
  // Dan explicitly picks a row: the same post-accept rule handleTargetMessage applies.
  const launch = f.api.state.claudeLaunch;
  assert.ok(launch);
  f.api.state.claudeLaunch = null;
  server.ready = true;
  await f.api.adoptLaunchedManager();
  assert.equal(f.api.state.claudeTarget.uuid, OLD);
});

test('an empty name is refused before any request', async () => {
  const {f, server} = setup();
  f.el('claude-new-name').value = '   ';
  await f.api.launchNewManager();
  assert.match(f.el('claude-new-status').textContent, /Type a name first/);
  assert.equal(server.calls.length, 0);
});

for (const sub of [false, true]) {
  const label = sub ? 'Sub-session' : 'New Manager';
  const formId = sub ? 'claude-new-sub-form' : 'claude-new-manager-form';
  const open = f => sub ? f.api.openNewSub() : f.api.openNewManager();
  const launch = f => sub ? f.api.launchNewSub() : f.api.launchNewManager();
  const create = options => setup({managerNames:[['Manager-Session-219']], ...options});
  test(label+' closes synchronously before the request settles, stays closed while waiting, and keeps the old target until ready', async () => {
    const {f, server} = create({ready:false});
    await open(f);
    let release;
    server.holdLaunch = new Promise(resolve => { release = resolve; });
    f.box.value = 'unsent dictation';
    const pending = launch(f);
    assert.equal(f.el(formId).hidden, true); // No await: includes the first-message read on New Manager.
    await settle();
    assert.equal(f.el(formId).hidden, true);
    assert.equal(f.api.state.claudeTarget.uuid, OLD);
    assert.equal(server.sends.length, 0);
    release(); await pending; await settle();
    assert.equal(f.api.state.claudeLaunch.phase, 'waiting');
    assert.equal(f.el(formId).hidden, true);
    assert.match(f.el('claude-new-status').textContent, /starting/);
    assert.equal(f.api.state.claudeTarget.uuid, OLD);
    assert.equal(f.box.value, 'unsent dictation');
  });
  test(label+' reopens the same box with choices and draft intact on refusal, but not on no reply', async () => {
    for (const noReply of [false, true]) {
      const {f, server} = create({launchError:'launch refused'});
      await open(f);
      f.el('claude-new-model').value = 'claude-sonnet-5-5';
      f.el('claude-new-effort').value = 'high';
      const name = f.el('claude-new-name').value, text = f.el('claude-new-sub-text').value;
      server.noReply = noReply;
      const pending = launch(f);
      assert.equal(f.el(formId).hidden, true);
      await pending; await settle();
      assert.equal(f.el(formId).hidden, noReply);
      assert.equal(f.el(sub ? 'claude-new-manager-form' : 'claude-new-sub-form').hidden, true);
      assert.equal(f.el('claude-new-model').value, 'claude-sonnet-5-5');
      assert.equal(f.el('claude-new-effort').value, 'high');
      if (!noReply) {
        assert.equal(f.el('claude-new-name').value, name);
        assert.equal(f.el('claude-new-sub-text').value, text);
      }
      assert.equal(f.api.state.claudeTarget.uuid, OLD);
      assert.equal(server.sends.length, 0);
    }
  });
  test(label+' stays open with its draft when UUID allocation is unavailable', async () => {
    const {f, server} = create();
    await open(f); f.ctx.crypto = {};
    const text = f.el('claude-new-sub-text').value;
    await launch(f);
    assert.equal(f.el(formId).hidden, false);
    assert.equal(f.el('claude-new-sub-text').value, text);
    assert.match(f.el('claude-new-status').textContent, /cannot allocate/);
    assert.ok(!server.calls.some(c => c.url === '/api/claude/launch-manager'));
  });
}

test('guard sweep: an earlier Send whose turn completed never holds later Sends, even without a byte-exact echo', () => {
  const {f} = setup();
  const t = f.api.state.claudeTarget;
  const op = {schemaVersion:1,target:t,messageUuid:'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',original:'x',submitted:'x',acknowledged:false};
  f.api.state.claudeSend = op;
  assert.equal(f.api.pendingConversationSend(t), op);                       // still unresolved: held
  op.receipt = {durable:true, completed:true};                              // native result for that UUID
  assert.equal(f.api.pendingConversationSend(t), null);
});

// Retention is asserted through the actual editors/draft store, not merely a hidden launch object.
const OPENING = 'Dan typed this exact first message.\nKeep every word, including 🦉.';
const RECORDS = fs.readFileSync(path.join(__dirname, '../static/edit-records.js'), 'utf8');
const DRAFTS = fs.readFileSync(path.join(__dirname, '../static/drafts.js'), 'utf8');
function desktopDrafts(f) {
  vm.runInContext(RECORDS, f.ctx);
  vm.runInContext(DRAFTS, f.ctx);
  vm.runInContext("drafts=opcDrafts.create({prefix:'test-drafts'});drafts.load();this.testDrafts=drafts;", f.ctx);
  return f.ctx.testDrafts;
}
async function startSub(f) {
  f.el('claude-new-sub-form').dataset.name='Manager-Session-219-a';
  f.el('claude-new-sub-text').value=OPENING;
  await f.api.launchNewSub(); await settle();
}
for (const outcome of ['502-expiry','ended','launch_failed','launch_blocked','exited']) {
  test('desktop retains an unsent sub-session opening after '+outcome, async () => {
    const {f,server}=setup({ready:false});
    server.noReply=outcome === '502-expiry'; await startSub(f);
    if (server.noReply) f.api.state.claudeLaunch.started=Date.now()-601000;
    else { server.rowState=outcome; if (outcome === 'ended') server.lifecycle='ended'; }
    await f.api.adoptLaunchedManager();
    assert.equal(f.api.state.claudeLaunch,null);
    assert.equal(f.box.value,OPENING);
    assert.match(f.el('status').textContent,/text box.*Send/);
    assert.equal(server.sends.length,0);
  });
}
test('desktop hands the opening to a saved draft chip without overwriting a nonempty draft', async () => {
  const {f,server}=setup({ready:false}); const drafts=desktopDrafts(f);
  f.box.value='Dan’s other draft'; f.api.draftChanged(); f.api.saveDraft();
  await startSub(f); server.rowState='launch_failed'; await f.api.adoptLaunchedManager();
  assert.equal(f.box.value,'Dan’s other draft');
  assert.ok(drafts.list().some(d=>d.text === OPENING));
  assert.match(f.el('status').textContent,/draft chip/);
  assert.ok([...f.storage.values()].some(raw=>raw.includes(JSON.stringify(OPENING).slice(1,-1))));
});
test('desktop choosing another Manager hands back the opening without sending it', async () => {
  const {f,server}=setup({ready:false}); await startSub(f);
  server.launched=OLD; server.name='Manager-Session-182';
  await f.api.handleTargetMessage({source:f.el('claude-sessions-frame').contentWindow,origin:undefined,
    data:{schemaVersion:1,type:'target',clientId:'test',editorId:f.api.state.editorId,actionId:'pick',actionRevision:1,
      targetRevision:f.api.state.targetRevision,targetRef:ref('N')}});
  assert.equal(f.api.state.claudeLaunch,null);
  assert.equal(f.box.value,OPENING);
  assert.match(f.el('status').textContent,/text box.*Send/);
  assert.equal(server.sends.length,0);
});
test('desktop reload after a launch POST but before its reply keeps the opening, even past the watch', async () => {
  const {f,server}=setup({ready:false}); let release;
  server.holdLaunch=new Promise(r=>{release=r;});
  f.el('claude-new-sub-form').dataset.name='Manager-Session-219-a'; f.el('claude-new-sub-text').value=OPENING;
  const pending=f.api.launchNewSub(); await settle();
  const reloaded=setup({storage:new Map(f.storage),ready:false}); reloaded.f.api.restoreLaunch();
  assert.equal(reloaded.f.api.state.claudeLaunch?.opening,OPENING);
  reloaded.f.api.state.claudeLaunch.started=Date.now()-901000;
  // A second reload used to silently discard the expired saved opening.
  vm.runInContext('saveLaunch(state.claudeLaunch)',reloaded.f.ctx);
  reloaded.f.api.state.claudeLaunch=null; reloaded.f.api.restoreLaunch();
  await reloaded.f.api.adoptLaunchedManager();
  assert.equal(reloaded.f.box.value,OPENING);
  release(); await pending; await settle();
});
test('desktop OpenCode launch exits also hand back the saved opening on failure or another Manager choice',async()=>{
  for(const outcome of ['failed','other-manager']) {
    const {f}=setup();
    const record={opening:OPENING,launchSelection:'older-selection',receipt:{state:outcome === 'failed'?'failed':'created'}};
    f.ctx.testRecord=record;
    vm.runInContext('ocManagerJournal={entries:()=>[testRecord],acknowledged:()=>true,save:r=>r};',f.ctx);
    await f.api.adoptOpenCodeLaunch();
    assert.equal(f.box.value,OPENING,outcome);
    assert.match(f.el('status').textContent,/text box.*Send/);
  }
});

function phoneNode() {
  return {children:[],dataset:{},style:{setProperty(){},removeProperty(){}},hidden:false,textContent:'',value:'',
    get firstChild(){return this.children[0]||null;},get lastChild(){return this.children.at(-1)||null;},
    classList:{add(){},remove(){},toggle(){},contains(){return false;}},
    append(...nodes){this.children.push(...nodes);},replaceChildren(...nodes){this.children=nodes;},remove(){},
    setAttribute(){},getAttribute(){return null;},removeAttribute(){},toggleAttribute(){},addEventListener(){},removeEventListener(){},
    focus(){},blur(){},setSelectionRange(){},scrollIntoView(){},closest(){return null;},
    querySelector(selector){return selector.startsWith('.')?this.children.find(n=>n.className?.split(' ').includes(selector.slice(1)))||null:null;},
    querySelectorAll(){return [];},getClientRects(){return [];},getBoundingClientRect(){return {top:0,bottom:0,height:0};}};
}
function phone({storage=new Map(),oc=null}={}) {
  const elements=new Map(),el=id=>{if(!elements.has(id))elements.set(id,phoneNode());return elements.get(id);};
  const store={get length(){return storage.size;},key:i=>[...storage.keys()][i]??null,getItem:k=>storage.get(k)??null,
    setItem:(k,v)=>storage.set(k,String(v)),removeItem:k=>storage.delete(k)};
  const server={launched:null,name:'Manager-Session-219-a',ready:false,noReply:false,sends:[],calls:[]};
  const row=()=>({source:'host',role:'Manager',uuid:server.launched,executionId:'cc-'+server.launched,generation:1,
    targetRef:ref('N'),title:server.name,state:server.rowState || (server.ready?'ready':'initializing'),
    lifecycle:server.lifecycle || 'live',capabilities:{nativeInput:server.ready,controls:server.ready}});
  const ctx={console,URL,URLSearchParams,TextEncoder,TextDecoder,AbortController,DOMException,Response,
    crypto:require('node:crypto').webcrypto,localStorage:store,opcOpenCodeManager:oc?{create:()=>oc}:undefined,
    document:{hidden:false,body:phoneNode(),documentElement:phoneNode(),getElementById:el,createElement:phoneNode,createTextNode:text=>({textContent:text}),addEventListener(){}},
    innerHeight:800,scrollY:0,scrollTo(){},requestAnimationFrame:()=>0,visualViewport:null,
    matchMedia:()=>({matches:false,addEventListener(){},addListener(){}}),performance:{now:()=>Date.now()},
    navigator:{clipboard:{writeText:async()=>{}},sendBeacon(){return true;}},
    location:{protocol:'http:',href:'http://pane.test/m',search:'',origin:'http://pane.test'},
    setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},fetch:async(url,options)=>{
      const body=options?.body&&JSON.parse(options.body); server.calls.push({url,body});
      if(url === '/api/claude/launch-manager') {
        if(server.holdLaunch)await server.holdLaunch;
        if(server.noReply)return response({error:'host reply pending'},502);
        server.launched=body.nativeUuid;server.name=body.name;
        return response({schemaVersion:1,backend:'claude',uuid:body.nativeUuid,executionId:'cc-'+body.nativeUuid});
      }
      if(url.startsWith('/api/claude/sessions'))return response({schemaVersion:1,backend:'claude',sessions:server.visible&&server.launched?[row()]:[],hasMore:false});
      if(url.startsWith('/api/claude/state?'))return response({schemaVersion:1,backend:'claude',...row(),liveState:{state:'ready',pending_message_uuids:[]}});
      if(url === '/api/claude/send') {server.sends.push(body);return response({schemaVersion:1,backend:'claude',...row(),receipt:{durable:true,acknowledged:true,message_uuid:body.messageUuid}});}
      return response({schemaVersion:1,backend:'claude',status:'unavailable',error:'offline '+url},503);
    }};
  vm.createContext(ctx); vm.runInContext('globalThis.window=globalThis;',ctx); vm.runInContext(RECORDS,ctx); vm.runInContext(DRAFTS,ctx);
  const source=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8').replace(/\nphoneManager\.start\(\);\s*$/,'\n')
    .replace('rules:{backendOf','test:{adoptLaunched,adoptOpenCodeLaunch,restoreOpenCodeLaunch,openingNotSent,launch:phoneLaunchManager,restore:()=>{if(typeof restoreNativeLaunch === "function")restoreNativeLaunch();}},rules:{backendOf');
  vm.runInContext(__u29Model+'\n'+__u13Reader+'\n'+REFINE_DEFAULTS+'\n'+REFINE_SETTINGS+'\n'+CONTEXT_SERVICE+'\n'+__u23Selection+'\n'+REFINE_CORE+'\n'+STRUCTURE_PASS+'\n'+DICTATION+'\n'+COMPOSER_CORE+'\n'+COMPOSER+'\n'+COMPOSER_VIEW+'\n'+PHONE_COMPOSER+'\n'+COMPOSER_DELIVERY+'\n'+source+'\nglobalThis.api=phoneManager;',ctx);
  const api=ctx.api,composer=ctx.opcComposer.get();
  // The page's own boxes on this file's inert DOM, mounted as the page mounts them: m-draft is the main
  // words Dan sees, and each session-start box shows its own pill. The phone page keeps no draft store.
  for(const box of ['main','sub','new']) ctx.opcComposerView.mount({composer,box,document:ctx.document,
    textarea:el(box === 'main' ? 'm-draft' : 'm-'+box+'-added')});
  api.state.selected='cc-'+OLD;
  el('m-new-runtime').value='claude'; el('m-new-model').value='claude-opus-5-5';el('m-new-effort').value='high';
  // The real public composer state and its saved snapshot, read by box: the words Dan can still send.
  const boxPills=box=>(composer.state().order[box] || []).map(id=>composer.state().pills[id]);
  const saved=()=>{try{return JSON.parse(storage.get('pane_composer_v1')).snapshot;}catch(_){return null;}};
  const kept=text=>boxPills('main').some(p=>p.text === text);
  const savedKept=text=>!!saved()?.pills?.some(p=>p.box === 'main' && p.text === text);
  const typeMain=text=>{composer.type(composer.state().shown.main,text);return el('m-draft').value;};
  return {ctx,api,composer,el,storage,server,row,boxPills,saved,kept,savedKept,typeMain};
}
// What the main box in front shows right now, so an exit's observation can prove it did not move.
function mainBefore(p) {
  const id=p.composer.state().shown.main;
  return {id,text:p.composer.state().pills[id].text,box:p.el('m-draft').value};
}
// The phone's openingNotSent exits, observed on the real core pill and the real mounted box (never a draft store):
// the opening is kept in one main pill and in the one saved snapshot, the visible status names that pill's actual
// colour and says the box in front is untouched, the pill that box shows and its words did not move, and nothing
// was sent. Returns the kept pill's id. Retires the old /text box|draft chip/ and /draft chip/ location nouns.
function keptOpening(p, before, outcome='') {
  const kept=p.boxPills('main').filter(pill=>pill.text === OPENING);
  assert.equal(kept.length,1,outcome+': one real main pill holds the exact opening');
  const pill=kept[0];
  assert.ok(p.savedKept(OPENING),outcome+': the saved snapshot holds the same exact words');
  const saved=p.saved().pills.find(row=>row.id===pill.id);
  assert.equal(saved?.box,'main',outcome+': the saved entry belongs to that actual main pill');
  assert.equal(saved?.text,OPENING,outcome+': that same saved pill holds the exact opening');
  const shown=new RegExp('^First message not sent: .+ · its words are on the '+pill.color+' pill\\. Your box is untouched\\.$');
  assert.match(p.el('m-status').textContent,shown,outcome+': the status names the kept pill’s actual colour and the untouched box');
  assert.equal(p.composer.state().shown.main,before.id,outcome+': the box in front still shows its own pill');
  assert.equal(p.composer.state().pills[before.id].text,before.text,outcome+': that pill’s words are unchanged');
  assert.equal(p.el('m-draft').value,before.box,outcome+': the mounted main box shows the same words');
  assert.equal(p.server.sends.length,0,outcome+': no Send happened at the exit');
  return pill.id;
}
async function phoneSub(p) {
  p.el('m-sub-form').dataset.name='Manager-Session-219-a';p.el('m-sub-text').value=OPENING;
  await p.api.launchNewSub();await settle();
}
for(const outcome of ['502-expiry','ended','launch_failed','launch_blocked','exited','other-manager']) {
  test('phone retains an unsent sub-session opening after '+outcome,async()=>{
    const p=phone();p.server.noReply=outcome === '502-expiry';await phoneSub(p);
    const before=mainBefore(p);
    if(outcome === '502-expiry')p.api.state.launch.started=Date.now()-601000;
    else if(outcome === 'other-manager')p.api.state.selectionRevision++;
    else {p.server.rowState=outcome;if(outcome === 'ended')p.server.lifecycle='ended';}
    await p.api.test.adoptLaunched(new Map(p.server.launched ? [['cc-'+p.server.launched,p.row()]] : []));
    assert.equal(p.api.state.launch,null);
    keptOpening(p,before,outcome);
  });
}
test('phone openingNotSent retains a chip and does not overwrite a nonempty main draft',()=>{
  const p=phone();p.typeMain('Dan’s other draft');
  const before=mainBefore(p);
  p.api.test.openingNotSent(p.api.state.selected,OPENING,'it was not free');
  assert.equal(p.el('m-draft').value,'Dan’s other draft');
  keptOpening(p,before,'nonempty main');
});
test('phone reload while waiting retains the opening and a successful launch sends it once',async()=>{
  const p=phone();await phoneSub(p);
  const next=phone({storage:new Map(p.storage)});next.api.test.restore();
  assert.equal(next.api.state.launch?.opening,OPENING);
  next.server.launched=p.server.launched;next.server.ready=true;next.server.visible=true;
  await next.api.loadManagers();await settle();
  assert.equal(next.server.sends.length,1,JSON.stringify({target:next.api.state.target,status:next.el('m-status').textContent,list:next.el('m-list-status').textContent,calls:next.server.calls}));assert.equal(next.server.sends[0].original,OPENING);
  const again=phone({storage:new Map(next.storage)});again.api.test.restore();
  assert.equal(again.api.state.launch,null); // the existing Send journal, not a launch watch, owns it now
  assert.equal(again.server.sends.length,0);
});
test('phone reload before the launch reply and after adoption but before readiness keeps the exact opening',async()=>{
  const p=phone();let release;p.server.holdLaunch=new Promise(r=>{release=r;});
  p.el('m-sub-form').dataset.name='Manager-Session-219-a';p.el('m-sub-text').value=OPENING;
  const pending=p.api.launchNewSub();await settle();
  const next=phone({storage:new Map(p.storage)});next.api.test.restore();
  assert.equal(next.api.state.launch?.opening,OPENING);
  next.server.launched=next.api.state.launch.uuid;next.server.visible=true;
  await next.api.loadManagers();await settle();
  assert.equal(next.server.sends.length,0);
  const again=phone({storage:new Map(next.storage)});again.api.test.restore();
  assert.equal(again.api.state.launch?.opening,OPENING);
  release();await pending;await settle();
});
test('phone OpenCode launch exits also hand back the opening on failure or another Manager choice, including reload',async()=>{
  const real=OLD;  // the fixture's listed Manager; recovery uses the actual Send adapter
  for(const outcome of ['failed','other-manager']) {
    let record={kind:'launch',opening:OPENING,nativeId:'ses_0123456789abABCDEFGHIJKLMN',intent:{name:'Manager-Session-219-a'},
      receipt:{state:outcome === 'failed'?'failed':'created',target:{sessionId:'ses_0123456789abABCDEFGHIJKLMN'}},
      selected:'older-selection',selectionEpoch:5};
    const oc={entries:kind=>kind === 'launch'?[record]:[],save:r=>(record=r),valid:()=>true};
    const p=phone({oc}); p.api.state.launch={runtime:'opencode',record,opening:OPENING,selectionEpoch:5};
    const before=mainBefore(p);
    if(outcome === 'other-manager')await p.api.test.adoptOpenCodeLaunch(record);
    else {p.api.state.launch=null;p.api.test.restoreOpenCodeLaunch();}
    // Handed back as a real main pill (its words and the saved snapshot), never Dan's own box.
    const keptPill=keptOpening(p,before,outcome);
    assert.equal(record.handledLaunch,true);
    // Recovery works by Send: the listed Manager is the target, tapping the kept pill shows the exact opening in the
    // main box, and an explicit Send captures exactly those words for the Manager selected at the tap through the
    // real adapter. This file's inert receipt predates the six exact fields, so acknowledgement is unreached here:
    // prove the captured Send job, its retained id and destination, and that the words stay until an acknowledgement.
    p.server.launched=real; p.server.ready=true; p.server.visible=true;
    await p.api.loadManagers(); await settle();
    assert.equal(p.api.state.target?.executionId,'cc-'+real,outcome+': the listed Manager is the Send target');
    p.composer.tapPill(keptPill);
    assert.equal(p.el('m-draft').value,OPENING,outcome+': tapping the kept pill shows its exact words in the main box');
    await p.api.send(); await settle();
    const posted=p.server.sends;
    assert.equal(posted.length,1,outcome+': exactly one Send went out');
    assert.equal(posted[0].original,OPENING,outcome+': the adapter carries the exact opening words');
    assert.equal(posted[0].submitted,OPENING.trim(),outcome+': submitted is the same words as sent');
    assert.equal(posted[0].executionId,'cc-'+real,outcome+': to the Manager selected at the tap');
    assert.match(posted[0].messageUuid,/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,outcome+': the real adapter allocated the retained id');
    const sending=p.composer.state().pills[keptPill];
    assert.equal(sending.sendId,posted[0].messageUuid,outcome+': the pill keeps that retained id');
    assert.deepEqual([sending.to.executionId,sending.to.generation],['cc-'+real,1],outcome+': its captured destination is the tapped Manager');
    // Actual delivery is unreached: the untouched inert receipt has no exact execution/generation/words, so the
    // real Send job stops at the mismatch and the pill keeps its words and retained id instead of claiming success.
    assert.equal(sending.phase,'failed',outcome+': the Send is not acknowledged');
    assert.match(sending.note,/Exact receipt mismatch; never clear or resend/,outcome+': a mismatched receipt refuses, never clears');
    assert.equal(p.kept(OPENING),true,outcome+': the words stay until an acknowledgement');
    const saved=p.saved().pills.find(row=>row.id===keptPill);
    assert.equal(saved.text,OPENING,outcome+': the failed opening remains in its exact snapshot entry');
    assert.equal(saved.sendId,sending.sendId,outcome+': the same entry retains the attempted Send id');
    assert.deepEqual([saved.to.executionId,saved.to.generation],['cc-'+real,1],outcome+': the saved destination stays captured');
  }
});

test('desktop New Manager and ↳ Sub-session forward typed managerSession without leaking between forms', async () => {
  let defaultSession = {name: 'Manager-Session-364', managerSession: '364'};
  const {f, server} = setup({managerNames: [['Manager-Session-363']], defaults: defaultSession});
  // 1) Primary New Manager forwards typed managerSession even when Dan customizes the display title.
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, 'Manager-Session-364');
  f.el('claude-new-name').value = 'Billing cleanup';
  await f.api.launchNewManager();
  await settle();
  const primaryPost = server.calls.find(c => c.url === '/api/claude/launch-manager').body;
  assert.equal(primaryPost.name, 'Billing cleanup');
  assert.equal(primaryPost.managerSession, '364');
  // Adoption clears the stored default managerSession so the next New Manager picks up fresh defaults.
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession, '');
  defaultSession.name = 'Manager-Session-365'; defaultSession.managerSession = '365';
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession, '365');
  // 2) Opening ↳ Sub-session after New Manager sends the sub-session id (363-a), never the primary's 365.
  await f.api.openNewSub();
  await f.api.launchNewSub();
  await settle();
  const subPost = server.calls.filter(c => c.url === '/api/claude/launch-manager').at(-1).body;
  assert.equal(subPost.name, 'Manager-Session-363-a');
  assert.equal(subPost.managerSession, '363-a');
  assert.equal(f.el('claude-new-sub-form').dataset.managerSession, '');
});

test('phone New Manager and ↳ Sub-session forward typed managerSession through captureLaunch without leaking', async () => {
  const p = phone();
  vm.runInContext(ORDER, p.ctx);
  const origFetch = p.ctx.fetch;
  p.ctx.fetch = async (url, options) => {
    if (url === '/api/claude/launch-defaults')
      return response({schemaVersion:1,backend:'claude',name:'Manager-Session-364',managerSession:'364',model:'claude-opus-5-5',effort:'xhigh'});
    if (url === '/api/claude/first-messages')
      return response({schemaVersion:1,backend:'claude',manager:'Hi Manager-Session-{N}',subSession:'Hi sub-session {N}-{letter}',defaults:{},custom:{}});
    return origFetch(url, options);
  };
  p.api.state.managers = [{id:'cc-'+OLD,executionId:'cc-'+OLD,backend:'claude',role:'Manager',title:'Manager-Session-363',sessionLabel:'Manager-Session-363'}];
  await p.api.openNewManager();
  assert.equal(p.el('m-new-name').value, 'Manager-Session-364');
  p.el('m-new-name').value = 'Custom phone title';
  await p.api.launchManager();
  await settle();
  const primaryPost = p.server.calls.find(c => c.url === '/api/claude/launch-manager').body;
  assert.equal(primaryPost.name, 'Custom phone title');
  assert.equal(primaryPost.managerSession, '364');
  // Simulate adoption clearing the launch and form stamp.
  p.server.ready = true; p.server.visible = true;
  await p.api.test.adoptLaunched(new Map([['cc-'+p.server.launched, p.row()]]));
  await settle();
  assert.equal(p.el('m-new-form').dataset.managerSession, '');
  // Now open New Manager again (stamps '364'), then open ↳ Sub-session and launch it: must send '363-a', not '364'.
  await p.api.openNewManager();
  assert.equal(p.el('m-new-form').dataset.managerSession, '364');
  p.api.state.managers = [{id:'cc-'+OLD,executionId:'cc-'+OLD,backend:'claude',role:'Manager',title:'Manager-Session-363',sessionLabel:'Manager-Session-363'}];
  await p.api.openNewSub();
  assert.equal(p.el('m-sub-form').dataset.managerSession, '363-a');
  await p.api.launchNewSub();
  await settle();
  const subPost = p.server.calls.filter(c => c.url === '/api/claude/launch-manager').at(-1).body;
  assert.equal(subPost.name, 'Manager-Session-363-a');
  assert.equal(subPost.managerSession, '363-a');
});
