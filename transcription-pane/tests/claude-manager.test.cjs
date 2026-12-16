const test = require('node:test');
const assert = require('node:assert/strict');
const {pane} = require('./pane-fixture.cjs');
const ref = c=>c.repeat(32);
const uuid='11111111-1111-4111-8111-111111111111';
const target=()=>({schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
  leafRef:ref('L'),fileEpoch:ref('E'),uuid,leafUuid:null,source:'host',scope:'main',title:'Registered Manager',
  executionId:'cc-'+uuid,generation:1,role:'Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true,reconnect:true}});

function setup() {
  const f=pane(), t=target();
  f.api.state.backend='claude'; f.api.state.claudeTarget=t;
  const live={state:'ready',owner:'live',setting_control_state:'applied',
    controls_effective:{model:'claude-sonnet-5-5',effort:'high'},pending_message_uuids:[]};
  const manager={targetRef:t.targetRef,liveState:live,openIncidents:[]};
  f.api.state.claudeManager=manager;
  const render=()=>f.api.renderTarget();
  return Object.assign(f,{t,live,manager,render});
}

test('registered Manager capability is accepted; workers cannot borrow writable flags',()=>{
  const f=pane(),t=target(),env={...t,status:'complete',targetInfo:t,events:[],diagnostics:[],branches:[]};
  assert.equal(f.api.validatedClaudeTarget(env,t.targetRef).capabilities.nativeInput,true);
  for(const role of ['worker','helper','conductor','base'])assert.throws(()=>f.api.validatedClaudeTarget({...env,targetInfo:{...t,role}},t.targetRef));
});

test('native model/thinking badge uses verified effective readback, never requested controls as applied',()=>{
  const f=setup(); f.render();
  assert.equal(f.el('claude-effective').textContent,'claude-sonnet-5-5 · thinking high · applied');
  assert.equal(f.el('claude-effective').dataset.state,'applied');
  f.el('claude-model').value='REQUESTED-OPUS';f.el('claude-effort').value='max';f.api.renderClaudeManager();assert.doesNotMatch(f.el('claude-effective').textContent,/REQUESTED|max/);
  for(const patch of [{setting_control_state:'pending'},{setting_control_state:undefined},{setting_control_state:'applied',setting_control_pending:true},{setting_control_state:'applied',setting_control_pending:false,settings_mismatch:true}]){
    Object.assign(f.live,patch);f.render();assert.match(f.el('claude-effective').textContent,/thinking high · pending$/);assert.doesNotMatch(f.el('claude-effective').textContent,/REQUESTED|max|applied/);
    assert.equal(f.el('claude-effective').dataset.state,'pending');
  }
  Object.assign(f.live,{setting_control_state:'applied',setting_control_pending:false,settings_mismatch:false});
  f.api.state.claudeManager={targetRef:f.t.targetRef,error:'offline'};f.api.renderClaudeManager();assert.equal(f.el('claude-effective').textContent,'Model unknown · thinking unknown · pending');
  f.api.state.backend='opencode';f.api.renderClaudeManager();assert.equal(f.el('claude-manager-panel').hidden,true);
});

test('F2: idle controls follow changed verified model/effort for the same target, adding an absent model',()=>{
  const f=setup(); f.render();
  const choicesFor=f.api.state.claudeChoicesFor;
  f.live.controls_effective={model:'new-native-model',effort:'max'};
  f.render();
  assert.equal(f.api.state.claudeChoicesFor,choicesFor);
  assert.equal(f.el('claude-model').value,'new-native-model'); assert.equal(f.el('claude-effort').value,'max');
  assert.ok(f.el('claude-model').options.some(o=>o.value==='new-native-model'));
  assert.match(f.el('claude-effective').textContent,/new-native-model · thinking max · applied/);
  assert.equal(f.requests.length,0);
});

test('F2: local unapplied choices survive repeated unchanged and changed verified renders',()=>{
  const f=setup(); f.render();
  f.el('claude-model').value='my-unapplied-model'; f.el('claude-effort').value='low';
  for (let i=0;i<2;i++) f.render();
  f.live.controls_effective={model:'external-applied-model',effort:'max'};
  for (let i=0;i<2;i++) f.render();
  assert.equal(f.el('claude-model').value,'my-unapplied-model'); assert.equal(f.el('claude-effort').value,'low');
  assert.match(f.el('claude-effective').textContent,/external-applied-model · thinking max · applied/);
  assert.equal(f.requests.length,0);
});

test('F2: an in-flight control preserves choices; settled readback follows without a false dirty edit',()=>{
  const f=setup(); f.render();
  f.api.state.claudeControlSending=true;
  f.live.controls_effective={model:'external-model',effort:'low'}; f.render();
  assert.equal(f.el('claude-model').value,'claude-sonnet-5-5');
  assert.equal(f.el('claude-effort').value,'high');
  f.api.state.claudeControlSending=false;
  f.live.controls_effective={model:'external-model',effort:'max'}; f.render();
  assert.equal(f.el('claude-model').value,'external-model'); assert.equal(f.el('claude-effort').value,'max');
});

test('F2: a changed Manager generation adopts its own verified readback and discards the old choices',()=>{
  const f=setup(); f.render();
  f.el('claude-model').value='my-unapplied-model';
  f.api.state.claudeTarget={...f.t,generation:2};
  f.live.controls_effective={model:'generation-2-model',effort:'low'};
  f.render();
  assert.equal(f.el('claude-model').value,'generation-2-model');
  assert.equal(f.el('claude-effort').value,'low');
  assert.match(f.el('claude-effective').textContent,/generation-2-model · thinking low · applied/);
  assert.equal(f.requests.length,0);
});

test('F3: claudeBusy names only the Manager\'s own turn, never a background task or another device\'s message',()=>{
  const f=pane();
  assert.equal(f.api.claudeBusy({pending_message_uuids:['other-device-message']}),'the Manager is still answering a previous message');
  assert.equal(f.api.claudeBusy({native_session_state:'running',primary_turn_open:false,background_unsettled:true,
    background_tasks:{a1:{task_type:'local_agent'}}}),'');
  assert.equal(f.api.claudeBusy({native_session_state:'requires_action',primary_turn_open:false,native_state_required:true,
    pending_native_requests:{child:{subtype:'can_use_tool',agent_id:'a1'}}}),'');
  assert.equal(f.api.claudeBusy({native_session_state:'running',primary_turn_open:true}),'the Manager is working on its own turn');
  assert.equal(f.api.claudeBusy({native_session_state:'requires_action'}),'the Manager is waiting for a permission answer');
  assert.equal(f.api.claudeBusy({native_session_state:'running',primary_turn_open:false,native_retry_active:true}),'Claude Code is retrying a failed request');
  assert.equal(f.api.claudeBusy({settings_unverified:true}),'');
});

function controlSetup() {
  const f=setup(), calls=[];
  const response=(data,status=200)=>({ok:status<400,status,text:async()=>JSON.stringify(data)});
  let controlStatus=200, controlError='busy: idle-only';
  f.ctx.fetch=async(url,options)=>{
    const body=options?.body&&JSON.parse(options.body); calls.push({url,body});
    if(url==='/api/claude/control') return controlStatus===200?response({schemaVersion:1,status:'requested'}):response({error:controlError},controlStatus);
    if(url.startsWith('/api/v2/sessions/')) return response({schemaVersion:1,session:{id:decodeURIComponent(url.slice('/api/v2/sessions/'.length)),state:'ready',runtime:'claude'}});
    if(url==='/api/v2/managers') return response({schemaVersion:1,managers:[]});
    throw new Error('unexpected '+url);
  };
  return Object.assign(f,{calls,response,setControlStatus:(status,error)=>{controlStatus=status;if(error)controlError=error;},
    controls:()=>calls.filter(c=>c.url==='/api/claude/control')});
}

test('controlClaude posts one explicit POST /api/claude/control and refreshes live Room state',async()=>{
  const f=controlSetup();
  await f.api.controlClaude('interrupt');
  assert.deepEqual(f.controls().at(-1).body,{targetRef:f.t.targetRef,generation:1,operation:'interrupt',reason:'Explicit pane operator Interrupt'});
  assert.match(f.el('status').textContent,/Manager control interrupt requested · live Room state refreshed/);
  await f.api.controlClaude('apply_effort','max');
  assert.deepEqual(f.controls().at(-1).body,{targetRef:f.t.targetRef,generation:1,operation:'apply_effort',effort:'max'});
  await f.api.controlClaude('resume_model','claude-opus-5-5');
  assert.deepEqual(f.controls().at(-1).body,{targetRef:f.t.targetRef,generation:1,operation:'resume_model',model:'claude-opus-5-5'});
  assert.equal(f.controls().length,3);
  const after=f.calls.slice(f.calls.findIndex(c=>c.url==='/api/claude/control'));
  assert.ok(after.some(c=>c.url==='/api/v2/sessions/'+encodeURIComponent(f.t.targetRef)));
  assert.ok(after.some(c=>c.url==='/api/v2/managers'));
  assert.match(f.el('status').textContent,/Manager control resume_model requested · live Room state refreshed/);
  assert.equal(f.api.state.claudeControlSending,false);
});

test('controlClaude refuses locally on missing/unknown operations, in-flight work and host refusal',async()=>{
  const f=controlSetup();
  await f.api.controlClaude('set_model','x'); assert.match(f.el('status').textContent,/Unknown Manager control: set_model/);
  await f.api.controlClaude('apply_effort',' '); assert.match(f.el('status').textContent,/Choose a thinking level first/);
  await f.api.controlClaude('resume_model',''); assert.match(f.el('status').textContent,/Choose a model from the catalog first/);
  f.api.state.sending=true; await f.api.controlClaude('interrupt'); assert.match(f.el('status').textContent,/a Send, Refine or control is in flight/); f.api.state.sending=false;
  assert.equal(f.controls().length,0);
  f.setControlStatus(409,'busy: idle-only'); await f.api.controlClaude('interrupt');
  assert.equal(f.controls().length,1);
  assert.match(f.el('status').textContent,/Manager control interrupt failed: HTTP 409 · busy: idle-only/);
  assert.equal(f.api.state.claudeControlSending,false);
  f.api.state.claudeTarget=null; await f.api.controlClaude('interrupt'); assert.match(f.el('status').textContent,/No Manager selected for control/);
  assert.equal(f.controls().length,1);
});
