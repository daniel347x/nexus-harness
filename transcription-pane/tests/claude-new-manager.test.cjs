// New Manager from the rebuilt desktop pane: one POST /api/launch-manager carrying name and rendered
// opening as M1, with zero duplicate follow-up POST /api/send. Real app.js in the offline VM; inert
// transport; no process, socket, port or inference.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {pane} = require('./pane-fixture.cjs');
const ORDER = fs.readFileSync(path.join(__dirname, '../static/manager-order.js'), 'utf8');
const ref = c => c.repeat(32);
const OLD = '11111111-1111-4111-8111-111111111111';
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
const response = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data)});
const SID = 'ses_launched_manager_01';

function oldTarget() {
  return {schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
    leafRef:ref('L'),fileEpoch:ref('E'),uuid:OLD,leafUuid:null,scope:'main',source:'host',title:'Manager-Session-182',
    cwd:'/w',executionId:'cc-'+OLD,generation:3,role:'Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true,reconnect:true}};
}

function setup({launchError = null, launchReply = {}, managerNames = [], siblingLabels = [], primarySeatNumber = 219, order = true, storage, defaults = null, holdLaunch = null} = {}) {
  const f = pane({storage});
  if (order) vm.runInContext(ORDER, f.ctx);
  vm.runInContext('Object.assign(this.api,{openNewSub,launchNewSub,launchNewManagerBox,closeNewBox,saveFirstMessages,wireNewManager})', f.ctx);
  f.api.state.backend = 'claude';
  f.api.state.claudeTarget = oldTarget();
  const server = {calls: [], launches: [], sends: [], posted: [], launchError, launchReply, launchSid: SID,
    messages: {manager: 'Greetings · this is going to be Manager-Session-{N}.', subSession: 'Greetings · sub-session {N}-{letter} of Manager-Session-{N}.\n\nReason for this sub-session: '},
    holdLaunch, noSid: false};
  f.el('claude-sessions-frame').contentWindow = {postMessage: message => server.posted.push(message),
    opcManagerOrder: order ? f.ctx.opcManagerOrder : undefined, opcSidebar: {managerNames: () => managerNames}};
  f.ctx.fetch = async (url, options) => {
    const body = options?.body && JSON.parse(options.body);
    server.calls.push({url, body, method: options?.method || 'GET'});
    if (url === '/api/claude/launch-defaults')
      return response({schemaVersion:1,backend:'claude',name:'Manager-Session-183',model:'claude-opus-5-5',effort:'xhigh',
        models:['claude-opus-5-5','claude-sonnet-5-5'],efforts:['low','medium','high','xhigh','max'],...(defaults || {})});
    if (url === '/api/claude/first-messages') {
      if (body) for (const k of ['manager','subSession']) if (k in body) server.messages[k] = body[k] || 'default '+k;
      return response({schemaVersion:1,backend:'claude',...server.messages,defaults:{},custom:{}});
    }
    if (url === '/api/launch-manager') {
      server.launches.push(body);
      if (server.holdLaunch) await server.holdLaunch;
      if (server.launchError) return response({error: server.launchError}, 409);
      if (server.noSid) return response({schemaVersion:1,backend:'claude',ok:true});
      if ('sid' in server.launchReply || 'session_id' in server.launchReply || server.launchReply.session || server.launchReply.result)
        return response({schemaVersion:1,backend:'claude',ok:true,...server.launchReply});
      return response({schemaVersion:1,backend:'claude',ok:true,sid:SID,...server.launchReply});
    }
    if (url === '/api/send') {
      server.sends.push(body);
      return response({schemaVersion:1,message:{id:'msg-' + (server.sends.length),key:'msg-' + (server.sends.length)}});
    }
    if (url.startsWith('/api/v2/sessions/')) {
      const sid = decodeURIComponent(url.slice('/api/v2/sessions/'.length));
      return response({schemaVersion:1,session:{id:sid,state:'ready',runtime:'claude'}});
    }
    if (url === '/api/v2/managers') return response({schemaVersion:1, primary_seat_number:primarySeatNumber, sub_session_labels:siblingLabels,
      managers:managerNames.map(names => ({manager_session:names[0], title:names[1]}))});
    throw new Error('unexpected request '+url);
  };
  return {f, server};
}
const posts = (server, url) => server.calls.filter(c => c.url === url);

test('New Manager launches through one POST /api/launch-manager carrying name and rendered opening as M1 with zero POST /api/send', async () => {
  const {f, server} = setup();
  f.api.state.claudeManager = {targetRef:ref('T'),liveState:{pending_message_uuids:['m'],native_session_state:'running'}};
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, 'Manager-Session-183');
  assert.equal(f.el('claude-new-model').value, 'claude-opus-5-5');
  assert.equal(f.el('claude-new-effort').value, 'xhigh');
  assert.match(f.el('claude-new-status').textContent, /Manager-Session-182 is busy .*keeps running/);
  f.el('claude-new-manager-added').value = 'Start with the audit follow-up.';
  f.box.value = 'my unsent dictation';
  assert.equal(await f.api.launchNewManagerBox(), true);
  await settle();
  assert.equal(server.launches.length, 1);
  const post = server.launches[0];
  const opening = 'Greetings · this is going to be Manager-Session-183.\n\nStart with the audit follow-up.';
  assert.deepEqual(Object.keys(post).sort(), ['effort','engine','model','name','opening','operationId','original','reply_segments']);
  assert.match(post.operationId, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(post.engine, 'claude'); assert.equal(post.model, 'claude-opus-5-5'); assert.equal(post.effort, 'xhigh');
  assert.equal(post.name, 'Manager-Session-183');
  assert.equal(post.opening, opening);
  assert.equal(post.original, opening);
  assert.deepEqual(post.reply_segments, [
    {kind:'quote', text:'Greetings · this is going to be Manager-Session-183.'},
    {kind:'dan', text:'Start with the audit follow-up.'},
  ]);
  assert.doesNotMatch(post.opening, /\{N\}/);
  assert.equal(server.sends.length, 0, 'primary + New Manager opening travels once as M1 in POST /api/launch-manager, never via POST /api/send');
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.api.state.claudeTarget.uuid, OLD, 'the launch never replaces the current Send target');
  assert.equal(f.box.value, 'my unsent dictation');
  assert.equal(f.el('claude-new-manager-added').value, '');
  assert.deepEqual(f.copies, []);
  assert.match(f.el('claude-new-status').textContent, new RegExp('Manager-Session-183 launched · session ' + SID + ' · first message sent'));
  assert.deepEqual(server.posted.map(m => m.type), ['host-launch']);
  assert.ok(server.calls.some(c => c.url === '/api/v2/sessions/' + encodeURIComponent(SID)));
  assert.ok(server.calls.some(c => c.url === '/api/v2/managers'));
});

test('the launch reply session id is accepted from session_id, session.id and result.sid with opening sent once in POST /api/launch-manager', async () => {
  for (const [label, reply, sid] of [['session_id', {session_id:'sid_session_id'}, 'sid_session_id'],
    ['session.id', {session:{id:'sid_session_object'}}, 'sid_session_object'],
    ['result.sid', {result:{sid:'sid_result_object'}}, 'sid_result_object']]) {
    const {f, server} = setup({launchReply:reply});
    assert.equal(await f.api.launchNewManager({name:'Manager-Session-183', opening:'Opening words '+label}), true, label);
    assert.equal(server.launches.length, 1, label);
    assert.equal(server.launches[0].name, 'Manager-Session-183', label);
    assert.equal(server.launches[0].opening, 'Opening words '+label, label);
    assert.equal(server.sends.length, 0, label);
    assert.ok(server.calls.some(c => c.url === '/api/v2/sessions/' + encodeURIComponent(sid)), label);
  }
});

test('a launch reply naming no session id still sends opening once in POST /api/launch-manager and never fires POST /api/send', async () => {
  const {f, server} = setup({launchReply:{ok:true}});
  // Force the reply to carry no sid at all.
  const fetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => {
    if (url === '/api/launch-manager') { const body = JSON.parse(options.body); server.launches.push(body); server.calls.push({url, body}); return response({schemaVersion:1,backend:'claude',ok:true}); }
    return fetch(url, options);
  };
  await f.api.launchNewManager({name:'Manager-Session-183', opening:'Rescued opening 雪'});
  assert.equal(server.launches.length, 1);
  assert.equal(server.launches[0].opening, 'Rescued opening 雪');
  assert.equal(server.sends.length, 0);
  assert.match(f.el('claude-new-status').textContent, /the reply named no session id; check Manager Sessions/);
  assert.equal(f.api.state.claudeLaunch, null);
});

test('an explicit high choice survives refreshed defaults and is launched unchanged', async () => {
  const {f, server} = setup();
  vm.runInContext('wireNewManager()', f.ctx);
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-effort').value, 'xhigh');
  f.el('claude-new-effort').value = 'high';
  f.el('claude-new-effort').onchange({target:f.el('claude-new-effort')});
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-effort').value, 'high');
  await f.api.launchNewManager();
  assert.equal(server.launches[0].effort, 'high');
});

test('with its checkbox off New Manager sends no opening; without manager-order.js it launches anyway and says so', async () => {
  for (const variant of ['unticked', 'no-order']) {
    const {f, server} = setup({order: variant !== 'no-order'});
    f.el('claude-new-name').value = 'Manager-Session-184';
    if (variant === 'unticked') f.el('claude-new-opening').checked = false;
    await f.api.launchNewManager();
    await settle();
    assert.equal(server.launches.length, 1, variant);
    assert.equal('opening' in server.launches[0], false, variant);
    assert.equal(server.sends.length, 0, variant);
    assert.equal(server.launches[0].effort, 'xhigh', variant);
    assert.ok(!server.calls.some(c => c.url === '/api/claude/first-messages'), variant);
    assert.match(f.el('claude-new-status').textContent, /Manager-Session-184 launched/, variant);
  }
});

test('↳ Sub-session names the newest primary next letter, fills its saved default and sends the opening plus the reason', async () => {
  const {f, server} = setup({siblingLabels:['219-a', '219-c'], managerNames: [['Manager-Session-219', 'x'], ['Manager-Session-219-a'], ['Manager-Session-219-c'], [null, 'Manager-Session-218-f']]});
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
  const post = server.launches[0];
  assert.equal(post.engine, 'claude'); assert.equal(post.model, 'claude-opus-5-5'); assert.equal(post.effort, 'xhigh');
  assert.equal(post.subSessionOf, 219);
  assert.equal(post.name, 'Manager-Session-219-d');
  assert.equal(post.opening, 'Greetings · sub-session 219-d of Manager-Session-219.\n\nReason for this sub-session: check the test run');
  assert.equal(f.el('claude-new-sub-form').hidden, true);
  assert.equal(f.el('claude-new-sub-text').value, '');
  assert.equal(server.sends.length, 0, '↳ opening travels in POST /api/launch-manager as M1, never sent twice');
  assert.equal(f.box.value, 'my unsent dictation');
});

test('↳ Sub-session launch body carries numeric subSessionOf and opening without duplicate /api/send across runtimes', async () => {
  const {f, server} = setup({managerNames: [['Manager-Session-084']], primarySeatNumber:84});
  f.el('manager-new-runtime').value = 'opencode';
  await f.api.openNewSub();
  f.el('claude-new-sub-added').value = 'crisis check';
  await f.api.launchNewSub();
  await settle();
  assert.equal(server.launches.length, 1);
  assert.equal(server.launches[0].engine, 'opencode');
  assert.strictEqual(server.launches[0].subSessionOf, 84);
  assert.equal(server.launches[0].name, 'Manager-Session-084-a');
  assert.match(server.launches[0].opening, /sub-session 084-a of Manager-Session-084[\s\S]*crisis check/);
  assert.equal(server.sends.length, 0);
});

test('↳ Sub-session without a recorded primary number starts nothing; Save and Restore defaults write the shared copy', async () => {
  const {f, server} = setup({managerNames: [['Manager-Session-219']], primarySeatNumber:null});
  await f.api.openNewSub();
  assert.match(f.el('claude-new-status').textContent, /Room reports no primary seat number/);
  await f.api.launchNewSub();
  assert.ok(!server.calls.some(c => c.url === '/api/launch-manager'));
  f.el('claude-first-manager').value = 'Hi {N}'; f.el('claude-first-sub').value = 'Sub {N}-{letter}';
  await f.api.saveFirstMessages(false);
  assert.deepEqual(posts(server, '/api/claude/first-messages').at(-1).body,
    {schemaVersion:1, backend:'claude', manager:'Hi {N}', subSession:'Sub {N}-{letter}'});
  await f.api.saveFirstMessages(true);
  assert.deepEqual(posts(server, '/api/claude/first-messages').at(-1).body,
    {schemaVersion:1, backend:'claude', manager:'', subSession:''});
  assert.equal(f.el('claude-first-manager').value, 'default manager');
  assert.match(f.el('claude-new-status').textContent, /restored/);
});

test('↳ binds to Room seat 220 despite a primary display title of 219 or an unnumbered custom title', async () => {
  for (const title of ['Manager-Session-219', 'Custom primary for the crisis']) {
    const {f, server} = setup({managerNames:[[title]], primarySeatNumber:220});
    await f.api.openNewSub();
    assert.equal(f.el('claude-new-sub-form').dataset.subSessionOf, '220');
    assert.equal(f.el('claude-new-sub-form').dataset.name, 'Manager-Session-220-a');
    // The display suggestion is not launch authority, even if another UI changes it.
    f.el('claude-new-sub-form').dataset.managerSession = '219-a';
    await f.api.launchNewSub();
    assert.equal(server.launches[0].subSessionOf, 220, title);
    assert.equal(server.launches[0].name, 'Manager-Session-220-a', title);
    assert.match(server.launches[0].opening, /sub-session 220-a of Manager-Session-220/, title);
    assert.equal(server.sends.length, 0);
  }
});

test('↳ supports a closed latest primary with no open Manager rows', async () => {
  const {f, server} = setup({managerNames:[], primarySeatNumber:220});
  await f.api.openNewSub();
  await f.api.launchNewSub();
  assert.equal(server.launches[0].subSessionOf, 220);
  assert.equal(server.launches[0].name, 'Manager-Session-220-a');
});

test('desktop naming uses explicit sibling labels, not the bounded pills list', async () => {
  const {f} = setup({managerNames:[], primarySeatNumber:220, siblingLabels:['220-d']});
  await f.api.openNewSub();
  assert.equal(f.el('claude-new-sub-form').dataset.name, 'Manager-Session-220-e');
});

test('↳ clears a prior binding when the next Room read fails, without using a title fallback', async () => {
  const {f, server} = setup({managerNames:[['Manager-Session-219']], primarySeatNumber:220});
  await f.api.openNewSub();
  const fetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => url === '/api/v2/managers' ? response({error:'Room read failed'}, 503) : fetch(url, options);
  await f.api.openNewSub();
  assert.match(f.el('claude-new-status').textContent, /Sub-session primary read failed/);
  assert.equal(f.el('claude-new-sub-form').dataset.subSessionOf, '');
  await f.api.launchNewSub();
  assert.equal(server.launches.length, 0);
});

test('a refused launch shows the reason, reopens the form and changes nothing', async () => {
  const {f, server} = setup({launchError: 'the Manager prompt could not be composed: anchor drift; nothing was launched'});
  f.el('claude-new-name').value = 'Manager-Session-183';
  f.box.value = 'kept draft';
  assert.equal(await f.api.launchNewManager(), false);
  await settle();
  assert.match(f.el('claude-new-status').textContent, /not launched: HTTP 409 · the Manager prompt could not be composed/);
  assert.equal(f.el('claude-new-manager-form').hidden, false);
  assert.equal(f.api.state.claudeTarget.uuid, OLD);
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.box.value, 'kept draft');
  assert.equal(server.sends.length, 0);
});

test('a refused launch hands the computed opening back without overwriting the main draft', async () => {
  const {f, server} = setup({launchError: 'launch refused'});
  f.box.value = 'my draft';
  f.el('claude-new-name').value = 'Manager-Session-184';
  await f.api.launchNewManager();
  const opening = 'Greetings · this is going to be Manager-Session-184.';
  assert.equal(f.box.value, 'my draft');
  assert.equal(f.el('claude-new-sub-text').value, opening);
  assert.equal(f.el('claude-new-sub-form').hidden, false);
  assert.match(f.el('status').textContent, /First message not sent: the launch was refused/);
  assert.match(f.el('status').textContent, /reopened ↳ Sub-session box/);
  assert.equal(server.sends.length, 0);
});

test('an empty name, unavailable model catalog and unavailable operation UUID are refused before any launch request', async () => {
  {
    const {f, server} = setup();
    f.el('claude-new-name').value = '   ';
    await f.api.launchNewManager();
    assert.match(f.el('claude-new-status').textContent, /Type a name first/);
    assert.equal(server.calls.length, 0);
  }
  {
    const {f, server} = setup();
    f.ctx.opcModelDescriptors = undefined;
    f.el('claude-new-name').value = 'Manager-Session-183';
    f.el('claude-new-model').value = '';
    assert.equal(await f.api.launchNewManager(), false);
    assert.match(f.el('claude-new-status').textContent, /models not known: GET \/api\/app\/metadata did not answer/);
    assert.equal(server.launches.length, 0);
  }
  {
    const {f, server} = setup();
    f.el('claude-new-name').value = 'Manager-Session-183';
    f.ctx.crypto = {};
    assert.equal(await f.api.launchNewManager(), false);
    assert.match(f.el('claude-new-status').textContent, /cannot allocate an operation id; nothing was launched/);
    assert.equal(f.el('claude-new-manager-form').hidden, false);
    assert.equal(server.launches.length, 0);
    assert.ok(!server.calls.some(c => c.url === '/api/launch-manager'));
  }
});

test('the launch form closes before the request settles and an OpenCode launch omits native model and effort', async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const {f, server} = setup({holdLaunch: held});
  f.el('claude-new-name').value = 'Manager-Session-183';
  f.el('claude-new-opening').checked = false;
  f.box.value = 'unsent dictation';
  const pending = f.api.launchNewManager();
  await settle();
  assert.equal(f.el('claude-new-manager-form').hidden, true);
  assert.match(f.el('claude-new-status').textContent, /It takes over as primary; the current primary stays open as a former primary/);
  assert.doesNotMatch(f.el('claude-new-status').textContent, /Close any live primary Manager first/);
  assert.doesNotMatch(f.el('claude-new-status').textContent, /keeps running untouched/);
  assert.equal(f.api.state.claudeTarget.uuid, OLD);
  assert.equal(server.sends.length, 0);
  release();
  assert.equal(await pending, true);
  await settle();
  assert.equal(f.box.value, 'unsent dictation');
  assert.equal(server.sends.length, 0);
  assert.match(f.el('claude-new-status').textContent, /Manager-Session-183 launched · session /);

  // ↳ Sub-session launch keeps "<previous> keeps running untouched." because it never takes role:primary.
  let releaseSub;
  const heldSub = new Promise(resolve => { releaseSub = resolve; });
  const sub = setup({managerNames: [['Manager-Session-219']], primarySeatNumber: 219, holdLaunch: heldSub});
  await sub.f.api.openNewSub();
  const pendingSub = sub.f.api.launchNewSub();
  await settle();
  assert.match(sub.f.el('claude-new-status').textContent, /Manager-Session-182 keeps running untouched\./);
  releaseSub();
  await pendingSub;
  await settle();

  const oc = setup();
  oc.f.el('manager-new-runtime').value = 'opencode';
  assert.equal(await oc.f.api.launchNewManager({name:'Manager-Session-190', opening:'OpenCode opening'}), true);
  assert.deepEqual(Object.keys(oc.server.launches[0]).sort(), ['engine','name','opening','operationId']);
  assert.equal(oc.server.launches[0].engine, 'opencode');
  assert.equal(oc.server.launches[0].name, 'Manager-Session-190');
  assert.equal(oc.server.launches[0].opening, 'OpenCode opening');
  assert.equal(oc.server.sends.length, 0);

  const agy = setup({defaults: {antigravity: {model: 'gemini-4-neon', effort: 'high', models: ['gemini-4-neon'], efforts: ['low', 'medium', 'high', 'xhigh']}}});
  agy.f.el('manager-new-runtime').value = 'antigravity';
  await agy.f.api.openNewManager();
  agy.f.el('claude-new-name').value = 'Manager-Session-191';
  agy.f.el('claude-new-manager-added').value = 'Neon primary note';
  assert.equal(await agy.f.api.launchNewManagerBox(), true);
  assert.deepEqual(Object.keys(agy.server.launches[0]).sort(), ['effort','engine','model','name','opening','operationId','original','reply_segments']);
  assert.equal(agy.server.launches[0].engine, 'antigravity');
  assert.equal(agy.server.launches[0].model, 'gemini-4-neon');
  assert.equal(agy.server.launches[0].effort, 'high');
  assert.equal(agy.server.launches[0].name, 'Manager-Session-191');
  assert.equal(agy.server.launches[0].opening, 'Greetings · this is going to be Manager-Session-191.\n\nNeon primary note');
  assert.equal(agy.server.launches[0].original, agy.server.launches[0].opening);
  assert.deepEqual(agy.server.launches[0].reply_segments, [
    {kind:'quote', text:'Greetings · this is going to be Manager-Session-191.'},
    {kind:'dan', text:'Neon primary note'},
  ]);
  assert.equal(agy.server.sends.length, 0);
});

test('renderNewManager follows the backend and the launch/in-flight state', () => {
  const {f} = setup();
  vm.runInContext('wireNewManager()', f.ctx);
  f.api.state.backend = 'opencode'; f.api.renderNewManager();
  assert.equal(f.el('claude-new-manager-row').hidden, true);
  assert.equal(f.el('history-new').hidden, true);
  f.api.state.backend = 'claude'; f.api.renderNewManager();
  assert.equal(f.el('history-new').hidden, false);
  f.api.state.claudeLaunch = {phase:'launching'}; f.api.renderNewManager();
  assert.deepEqual(['history-new-manager','history-new-sub','claude-new-manager','claude-new-sub-send','claude-new-launch'].map(id => f.el(id).disabled), [true,true,true,true,true]);
  f.api.state.claudeLaunch = null; f.api.state.sending = true; f.api.renderNewManager();
  assert.deepEqual(['history-new-manager','history-new-sub','claude-new-manager'].map(id => f.el(id).disabled), [false,false,false]);
  assert.deepEqual(['claude-new-sub-send','claude-new-launch'].map(id => f.el(id).disabled), [true,true]);
  f.api.state.sending = false; f.api.renderNewManager();
  assert.deepEqual(['claude-new-sub-send','claude-new-launch'].map(id => f.el(id).disabled), [false,false]);
});

test('New Manager refreshes the owner suggested name after launch and close/reopen while keeping a name typed in that open box', async () => {
  const {f, server} = setup();
  vm.runInContext('wireNewManager()', f.ctx);
  f.el('claude-new-manager-form').hidden = true;
  let nextNum = 441, holdDefaults = null, failDefaults = false;
  const baseFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => {
    if (url === '/api/claude/launch-defaults') {
      if (holdDefaults) await holdDefaults;
      if (failDefaults) return response({error: 'Room unavailable'}, 503);
      return response({schemaVersion:1, backend:'claude', name:'Manager-Session-'+nextNum, managerSession:String(nextNum),
        model:'claude-opus-5-5', effort:'xhigh', models:['claude-opus-5-5'], efforts:['high','xhigh']});
    }
    return baseFetch(url, options);
  };

  // 1. First open fills 441; accepted launch clears the name field so the next open shows 442.
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, 'Manager-Session-441');
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession, '441');
  assert.equal(await f.api.launchNewManagerBox(), true);
  assert.equal(f.el('claude-new-name').value, '');
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession, '');

  nextNum = 442;
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, 'Manager-Session-442');
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession, '442');

  // 2. Closing without launching and reopening after another seat launches shows the fresh owner number (443).
  f.api.closeNewBox('claude-new-manager-form');
  assert.equal(f.el('claude-new-manager-form').hidden, true);
  nextNum = 443;
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, 'Manager-Session-443');
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession, '443');

  // 3. Reopening while the box is already open with an untouched server suggestion refreshes to 444.
  nextNum = 444;
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, 'Manager-Session-444');
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession, '444');

  // 4. A name Dan typed in that same open box is preserved across a pane-move reopen and across a refused launch.
  f.el('claude-new-name').value = 'My-Custom-444';
  nextNum = 445;
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, 'My-Custom-444');
  server.launchError = 'primary_busy';
  assert.equal(await f.api.launchNewManagerBox(), false);
  assert.equal(f.el('claude-new-manager-form').hidden, false);
  assert.equal(f.el('claude-new-name').value, 'My-Custom-444');
  server.launchError = null;

  // 5. Reopening a closed box clears any stale value immediately; typing while launch-defaults is in flight wins.
  f.api.closeNewBox('claude-new-manager-form');
  let releaseDefaults;
  holdDefaults = new Promise(resolve => { releaseDefaults = resolve; });
  const pendingOpen = f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, '');
  f.el('claude-new-name').value = 'Typed-While-Reading';
  releaseDefaults();
  holdDefaults = null;
  await pendingOpen;
  assert.equal(f.el('claude-new-name').value, 'Typed-While-Reading');

  // 6. Reopening a closed box when launch-defaults fails clears the stale value and reports unavailability.
  f.api.closeNewBox('claude-new-manager-form');
  failDefaults = true;
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value, '');
  assert.match(f.el('claude-new-status').textContent, /Suggested name unavailable/);
});
