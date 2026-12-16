// Explicit Reconnect press and the sleeping/ended Manager helpers on the real app.js in the offline VM.
const test = require('node:test');
const assert = require('node:assert/strict');
const {pane} = require('./pane-fixture.cjs');
const ref = c => c.repeat(32);
const uuid = '11111111-1111-4111-8111-111111111111';
const EX = 'cc-' + uuid;
const OTHER = '22222222-2222-4222-8222-222222222222';

function sleepingTarget(extra = {}) {
  return {schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
    leafRef:ref('L'),fileEpoch:ref('E'),uuid,leafUuid:null,scope:'main',source:'host',title:'Manager-Session-181',
    cwd:'/private/workspace',executionId:EX,generation:1,role:'Manager',lifecycle:'sleeping',
    capabilities:{nativeInput:false,controls:false,reconnect:true},
    successor:{title:'Manager-Session-182',executionId:'cc-'+OTHER},...extra};
}
const liveSnapshot = extra => ({...sleepingTarget(),capabilities:{nativeInput:true,controls:true,reconnect:true},lifecycle:'live',...extra});
const response = (data,status=200)=>({ok:status<400,status,text:async()=>JSON.stringify(data)});

function setup({target=sleepingTarget()}={}) {
  const f = pane();
  f.api.state.backend = 'claude';
  f.api.state.claudeTarget = target;
  const calls = [];
  const server = {reconnectError:null, reconnectData:null};
  f.ctx.fetch = async (url, options) => {
    const body = options?.body && JSON.parse(options.body);
    calls.push({url, body});
    if (url === '/api/claude/reconnect') {
      if (server.reconnectError) return response({error:server.reconnectError.message},server.reconnectError.status||409);
      return response(server.reconnectData || {schemaVersion:1,backend:'claude',targetRef:ref('N'),executionId:target.executionId,uuid:target.uuid,
        previousGeneration:target.generation,generation:(target.generation||1)+1,state:'ready',lifecycle:'live'});
    }
    if (url === '/api/send') return response({schemaVersion:1,message:{id:'offline-id',key:'offline-id'}});
    if (url.startsWith('/api/v2/sessions/')) return response({schemaVersion:1,session:{id:decodeURIComponent(url.slice('/api/v2/sessions/'.length)),state:'ready',runtime:'claude'}});
    if (url === '/api/v2/managers') return response({schemaVersion:1,managers:[]});
    throw new Error('unexpected '+url);
  };
  return Object.assign(f,{calls,server,t:target,
    reconnects:()=>calls.filter(c=>c.url==='/api/claude/reconnect'),
    sends:()=>calls.filter(c=>c.url==='/api/send')});
}

test('Reconnect Manager press posts one POST /api/claude/reconnect with targetRef and generation, then refreshes Room state',async()=>{
  const f = setup(); f.box.value='draft kept';
  f.api.renderTarget();
  const button=f.el('claude-reselect');
  assert.equal(button.hidden,false); assert.equal(button.disabled,false);
  assert.equal(button.textContent,'Reconnect Manager');
  assert.match(button.title,/POST \/api\/claude\/reconnect/);
  const result = await f.api.reselectCurrentManager();
  assert.equal(f.reconnects().length,1);
  assert.deepEqual(Object.keys(f.reconnects()[0].body).sort(),['generation','targetRef']);
  assert.deepEqual(f.reconnects()[0].body,{targetRef:f.t.targetRef,generation:1});
  assert.equal(result.previousGeneration,1); assert.equal(result.generation,2);
  assert.match(f.el('status').textContent,/Reconnect requested for Manager-Session-181 · live Room state refreshed/);
  const at=f.calls.findIndex(c=>c.url==='/api/claude/reconnect');
  assert.ok(f.calls.slice(at).some(c=>c.url==='/api/v2/sessions/'+encodeURIComponent(f.t.targetRef)));
  assert.ok(f.calls.slice(at).some(c=>c.url==='/api/v2/managers'));
  assert.equal(f.sends().length,0); assert.equal(f.box.value,'draft kept');
});

test('a refused reconnect keeps the target and draft and names the host reason with no retry',async()=>{
  const f = setup(); f.box.value='keep me';
  f.server.reconnectError={status:409,message:'ownership is not proved settled; reconnect withheld'};
  assert.equal(await f.api.reselectCurrentManager(),null);
  assert.equal(f.reconnects().length,1);
  assert.equal(f.box.value,'keep me');
  assert.equal(f.api.state.claudeTarget,f.t);
  assert.match(f.el('status').textContent,/Reconnect failed: HTTP 409 · ownership is not proved settled; reconnect withheld/);
  assert.equal(f.calls.some(c=>c.url.startsWith('/api/v2/')),false);
});

test('Reconnect refuses locally with no target, no targetRef or no generation, and never posts',async()=>{
  const f = setup();
  f.api.state.claudeTarget = null;
  await f.api.reselectCurrentManager(); assert.match(f.el('status').textContent,/No Manager selected to reconnect/);
  f.api.state.claudeTarget = {title:'unqualified'};
  await f.api.reselectCurrentManager(); assert.match(f.el('status').textContent,/names no targetRef/);
  f.api.state.claudeTarget = {title:'no-generation',targetRef:ref('T')};
  await f.api.reselectCurrentManager(); assert.match(f.el('status').textContent,/names no generation/);
  assert.equal(f.reconnects().length,0);
});

test('the reselect button follows the selected Claude Manager and in-flight work',()=>{
  const f = setup();
  f.api.renderTarget();
  assert.equal(f.el('claude-reselect').hidden,false);
  for (const patch of [{sending:true},{claudeControlSending:true},{refineAbort:{}}]) {
    Object.assign(f.api.state,patch); f.api.renderTarget();
    assert.equal(f.el('claude-reselect').disabled,true,JSON.stringify(Object.keys(patch)));
    Object.assign(f.api.state,{sending:false,claudeControlSending:false,refineAbort:null});
  }
  f.api.state.ocManagerTarget={sessionId:'ses_offline_manager'}; f.api.renderTarget();
  assert.equal(f.el('claude-reselect').hidden,true);
  f.api.state.ocManagerTarget=null; f.api.state.claudeTarget=null; f.api.renderTarget();
  assert.equal(f.el('claude-reselect').hidden,true);
});

test('a sleeping target is reconnectable and Send posts one ordinary explicit /api/send, never an automatic reconnect',async()=>{
  const f = setup(); f.api.renderTarget();
  assert.equal(f.el('send-btn').disabled,false);
  assert.equal(f.api.reconnectableManager(f.api.state.claudeTarget),true);
  assert.equal(f.api.sleepingManagerText(f.api.state.claudeTarget),'This Manager is sleeping (reconnects on Send). The live Manager is Manager-Session-182.');
  f.box.value='wake up 🌙';
  await f.api.send();
  assert.equal(f.reconnects().length,0);
  assert.equal(f.sends().length,1);
  const body=f.sends()[0].body;
  assert.deepEqual(Object.keys(body).sort(),['messageUuid','original','reply_segments','submitted','target']);
  assert.equal(body.target,'role:primary');
  assert.match(body.messageUuid,/^[0-9a-f-]{36}$/);
  assert.equal(body.original,'wake up 🌙'); assert.equal(body.submitted,'wake up 🌙');
  assert.equal(body.reply_segments,null);
  assert.equal(f.box.value,'');
  const g = setup({target:liveSnapshot()}); g.api.renderTarget();
  assert.equal(g.el('send-btn').disabled,false);
  assert.equal(g.api.reconnectableManager(g.api.state.claudeTarget),false);
  assert.equal(g.api.endedManagerText(g.api.state.claudeTarget),'This Manager has ended. The live Manager is Manager-Session-182. Send to it reconnects the conversation.');
});

// [ap:BQKQDF] 116(a): the host answered but its Manager list did not in time (targetInfo.successorUnknown).
const CANNOT='The Claude host did not answer its Manager list in time (the list may still be building, or the host is slow), so the live Manager cannot be named yet; the list refreshes automatically.';
const NONE='No live Manager in this workspace is ready yet; the list refreshes automatically.';

test('116(a): the target copy keeps the host\'s cannot-say flag only when true, and the ended text says so only with no successor named',()=>{
  const f=pane();
  const envelope=t=>({...t,status:'complete',targetInfo:t,events:[],diagnostics:[],branches:[]});
  const ended=extra=>sleepingTarget({lifecycle:'ended',successor:null,...extra});
  const unknown=f.api.validatedClaudeTarget(envelope(ended({successorUnknown:true})),ref('T'));
  assert.equal(unknown.successorUnknown,true);
  assert.equal(f.api.endedManagerText(unknown),'This Manager has ended. '+CANNOT+' Send to it reconnects the conversation.');
  const today=f.api.validatedClaudeTarget(envelope(ended({})),ref('T'));
  for(const extra of [{successorUnknown:false},{successorUnknown:'true'},{successorUnknown:null}]){
    const copy=f.api.validatedClaudeTarget(envelope(ended(extra)),ref('T'));
    assert.deepEqual(copy,today);                                      // absent unless true: today's target, key for key
    assert.equal(f.api.endedManagerText(copy),'This Manager has ended. '+NONE+' Send to it reconnects the conversation.');
  }
  assert.equal('successorUnknown' in today,false);
  const named=f.api.validatedClaudeTarget(envelope(ended({successorUnknown:true,successor:{title:'Manager-Session-182',executionId:'cc-'+OTHER}})),ref('T'));
  assert.equal(f.api.endedManagerText(named),'This Manager has ended. The live Manager is Manager-Session-182. Send to it reconnects the conversation.');
  const blocked=ended({successorUnknown:true,capabilities:{nativeInput:false,controls:false,reconnect:false},reconnectBlocked:'it was trimmed into 📦 History.'});
  assert.equal(f.api.endedManagerText(blocked),'This Manager has ended and Send cannot reconnect it: it was trimmed into 📦 History.');
});

test('116(a): a sleeping Manager says the host could not name the live Manager only with the flag and no successor named',()=>{
  const f=pane();
  assert.equal(f.api.sleepingManagerText(sleepingTarget({successor:null,successorUnknown:true})),'This Manager is sleeping (reconnects on Send). '+CANNOT);
  assert.equal(f.api.endedManagerText(sleepingTarget({successor:null,successorUnknown:true})),'This Manager is sleeping (reconnects on Send). '+CANNOT);
  assert.equal(f.api.sleepingManagerText(sleepingTarget({successor:null})),'This Manager is sleeping (reconnects on Send).');
  assert.equal(f.api.sleepingManagerText(sleepingTarget({successor:null,successorUnknown:false})),'This Manager is sleeping (reconnects on Send).');
  assert.equal(f.api.sleepingManagerText(sleepingTarget({successorUnknown:true})),'This Manager is sleeping (reconnects on Send). The live Manager is Manager-Session-182.');
});

test('guard sweep: an ended Manager the host will not reconnect says why instead of promising a reconnect',()=>{
  const f=setup({target:sleepingTarget({lifecycle:'ended',capabilities:{nativeInput:false,controls:false,reconnect:false},
    reconnectBlocked:'its previous Claude process is not proved gone yet (owner \'unknown\', state \'ownership_unknown\'); wait a moment and Send again.'})});
  const text=f.api.endedManagerText(f.api.state.claudeTarget);
  assert.match(text,/Send cannot reconnect it: its previous Claude process is not proved gone yet/);
  assert.doesNotMatch(text,/Send to it reconnects/);
});
