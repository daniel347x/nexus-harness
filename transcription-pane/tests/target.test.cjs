const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const {pane} = require('./pane-fixture.cjs');
const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
const ref = char => char.repeat(32);
function nativeTarget(targetRef = ref('A'), uuid = '11111111-1111-4111-8111-111111111111') {
  const identity = {storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),leafRef:ref('L'),fileEpoch:ref('E')};
  return {schemaVersion:1,backend:'claude',status:'complete',targetRef,...identity,events:[{text:'not retained'}],
    targetInfo:{schemaVersion:1,backend:'claude',targetRef,...identity,uuid,leafUuid:uuid,scope:'main',title:'Native history',source:'windows-history',bindingRef:'never-persist-this'}};
}
function targets(options = {}) {
  const f = pane(options), posted = [], channels = [];
  f.ctx.BroadcastChannel = class {
    constructor(name) { this.name = name; channels.push(this); }
    postMessage(m) { posted.push(JSON.parse(JSON.stringify(m))); }
  };
  vm.runInContext('this.targetAPI = {invalidateTarget,setBackend,renderTarget,refreshContext,acceptClaudeTarget,handleTargetMessage,initializeTargetState,validatedClaudeTarget};', f.ctx);
  f.api = {...f.api,...f.ctx.targetAPI};
  const origin='http://127.0.0.1:9911', child={postMessage:m=>posted.push(JSON.parse(JSON.stringify(m)))};
  f.ctx.location={origin};f.el('claude-sessions-frame').contentWindow=child;
  const receive=f.api.handleTargetMessage;
  // Retained target-race tests now arrive through the authorized embedded frame.
  f.api.handleTargetMessage=event=>receive(event.data.type==='target' && !event.source ? {...event,source:child,origin} : event);
  f.ctx.fetch = async url => ({ok:true,text:async()=>JSON.stringify(nativeTarget(new URL(url,'http://fixture').searchParams.get('targetRef')))});
  f.api.state.editorId = 'editor-fixture';
  f.api.state.targetChannel = {postMessage:m=>posted.push(JSON.parse(JSON.stringify(m)))};
  const message = (actionRevision = 1, targetRef = ref('A'), targetRevision = f.api.state.targetRevision) =>
    ({schemaVersion:1,type:'target',clientId:'history',editorId:f.api.state.editorId,actionId:'action-'+actionRevision,actionRevision,targetRevision,targetRef});
  return {...f, posted, channels, message, receive, child, origin};
}
test('BroadcastChannel targets, standalone windows and wrong origins never retarget an editor',async()=>{
  const f=targets();
  for(const event of [{data:f.message()},{data:f.message(),source:{},origin:f.origin},
    {data:f.message(),source:f.child,origin:'http://other'}])await f.receive(event);
  assert.equal(f.api.state.claudeTarget,null);assert.equal(f.posted.length,0);assert.equal(f.api.state.targetRevision,0);
  await f.receive({data:f.message(),source:f.child,origin:f.origin});assert.equal(f.api.state.targetRevision,1);
});
const response = data => ({ok:true,text:async()=>JSON.stringify(data)});
test('explicit validated native target has full server identity, ACK, versioned keys and no saved binding or event bodies', async () => {
  const f = targets(); f.box.value = 'draft remains'; f.api.state.ctx = {text:'old'};
  await f.api.handleTargetMessage({data:f.message()});
  assert.equal(f.posted.at(-1).applied,true); assert.equal(f.api.state.backend,'claude');
  assert.equal(f.api.state.targetRevision,1); assert.equal(f.api.state.ctx,null);
  assert.equal('bindingRef' in f.api.state,false); assert.equal(f.api.state.claudeTarget.bindingRef,null);
  const saved = JSON.parse(f.storage.get('pane_claude_target_v1'));
  assert.equal(saved.uuid,nativeTarget().targetInfo.uuid); assert.equal(saved.fileEpoch,ref('E'));
  assert.equal(saved.events,undefined); assert.equal(saved.text,undefined); assert.equal(saved.bindingRef,null);
  assert.equal(f.box.value,'draft remains');
  assert.equal(f.el('send-btn').disabled,false,'Send targets the selected explicit destination, never gated by this history badge'); assert.equal(f.el('refine-btn').disabled,false);
  // Round 9a: the badge shows the name; the UUID and source are on hover.
  assert.match(f.el('target-pill').textContent,/Claude.*Native history.*read-only/);
  assert.doesNotMatch(f.el('target-pill').textContent,/11111111/);
  assert.match(f.el('target-pill').title,/11111111[\s\S]*windows-history/);
});
test('target channel presence is explicit, schema bounded, duplicate actions rejected and absent editor never applies a target', async () => {
  const f = targets();
  await f.api.handleTargetMessage({data:{schemaVersion:1,type:'hello',clientId:'history',requestId:'hello-1'}});
  assert.equal(f.posted[0].type,'presence'); assert.equal(f.posted[0].editorId,'editor-fixture');
  await f.api.handleTargetMessage({data:{...f.message(),editorId:'absent-editor'}});
  assert.equal(f.api.state.targetRevision,0); assert.equal(f.posted.length,1);
  await f.api.handleTargetMessage({data:{...f.message(),body:'forbidden'}});
  assert.equal(f.posted.length,1);
  await f.api.handleTargetMessage({data:f.message()});
  await f.api.handleTargetMessage({data:f.message()});
  assert.equal(f.posted.at(-1).applied,false); assert.match(f.posted.at(-1).reason,/old action/);
});
test('two real target validations complete out-of-order: only newer explicit action ACKs applied', async () => {
  const f = targets(), pending = [];
  f.ctx.fetch = url => new Promise(resolve=>pending.push({url,resolve}));
  const old = f.api.handleTargetMessage({data:f.message(1,ref('A'))});
  const newer = f.api.handleTargetMessage({data:f.message(2,ref('B'))});
  pending[1].resolve(response(nativeTarget(ref('B')))); await newer;
  pending[0].resolve(response(nativeTarget(ref('A')))); await old;
  assert.equal(f.api.state.claudeTarget.targetRef,ref('B'));
  assert.deepEqual(f.posted.map(m=>m.applied),[true,false]);
  assert.equal(f.api.state.targetRevision,1);
});
test('earlier validation completes before newer request: newer request requires fresh pane presence/revision', async () => {
  const f = targets();
  await f.api.handleTargetMessage({data:f.message(1,ref('A'),0)});
  await f.api.handleTargetMessage({data:f.message(2,ref('B'),0)});
  assert.equal(f.posted.at(-1).applied,false); assert.equal(f.api.state.claudeTarget.targetRef,ref('A'));
  await f.api.handleTargetMessage({data:f.message(3,ref('B'),1)});
  assert.equal(f.posted.at(-1).applied,true); assert.equal(f.api.state.claudeTarget.targetRef,ref('B'));
});
test('target storage failure and HTTP/source discriminator mismatch do not claim application', async () => {
  for (const mode of ['storage','http','backend','epoch','scope','oversize']) {
    const f = targets(), data = nativeTarget();
    if (mode === 'storage') f.failWrites();
    if (mode === 'backend') data.backend = 'opencode';
    if (mode === 'epoch') data.targetInfo.fileEpoch = ref('X');
    if (mode === 'scope') data.targetInfo.scopeRef = ref('X');
    f.ctx.fetch = async () => mode === 'http' ? {ok:false,status:409,text:async()=>JSON.stringify({error:'stale epoch'})} :
      mode === 'oversize' ? {ok:true,text:async()=> 'x'.repeat(8*1024*1024+1)} : response(data);
    await f.api.handleTargetMessage({data:f.message()});
    assert.equal(f.posted.at(-1).applied,false,mode); assert.equal(f.api.state.backend,'claude',mode);
    assert.equal(f.api.state.claudeTarget,null,mode); assert.equal(f.api.state.targetRevision,0,mode);
  }
});
test('reload revalidates saved opaque target and discards saved binding; stale saved target stays visibly blocked', async () => {
  for (const stale of [false,true]) {
    const storage = new Map([['pane_backend_v1','claude'],['pane_claude_target_v1',JSON.stringify({...nativeTarget().targetInfo,bindingRef:'old-binding',nativeArm:true})]]);
    const f = targets({storage}); let reads = 0;
    f.ctx.fetch = async () => { reads++; return stale ? {ok:false,status:409,text:async()=>JSON.stringify({error:'expired'})} : response(nativeTarget()); };
    await f.api.initializeTargetState();
    assert.equal(reads,1); assert.equal('bindingRef' in f.api.state,false); assert.equal('nativeArm' in f.api.state,false);
    assert.equal(f.channels[0].name,'pane-target-v1'); assert.equal(f.api.state.backend,'claude');
    assert.equal(f.api.state.claudeTarget === null,stale);
    if (stale) { assert.match(f.el('status').textContent, /Saved Manager target not revalidated: expired/); assert.equal(f.el('target-pill').textContent,'no Manager selected'); }
    else assert.match(f.el('target-pill').textContent, /read-only/);
  }
});
test('unselected native required-context Refine has no provider traffic or recovery side effects', async () => {
  const f = targets(); f.api.state.backend = 'claude'; f.box.value = 'full retained';
  f.ctx.fetch = () => {throw new Error('must not route an unselected native Refine to a provider');};
  await f.api.refine();
  assert.equal(f.box.value,'full retained'); assert.equal(f.storage.has('pane_originals_v1'),false);
  assert.equal(f.requests.length,0); assert.match(f.el('status').textContent,/Claude Refine unavailable: select a main history target or explicitly omit context/);
});
test('target change during the actual pending provider response invalidates application and preserves original', async () => {
  let release;
  const f = pane({responseHook:()=>new Promise(resolve=>{release=resolve;})});
  f.storage.set('pane_claude_no_context_v1','true');
  f.box.value = 'original full';
  const pending = f.api.refine();
  for(let i=0;i<40&&!release;i++) await Promise.resolve();
  assert.ok(release, 'the provider call is pending');
  vm.runInContext('invalidateTarget()', f.ctx); // a target change bumps the revision while the response is pending
  // Deliberately ignore AbortSignal: the revision guard must still stop stale output.
  release({ok:true,json:async()=>({schemaVersion:1,text:'late replacement'}),text:async()=>JSON.stringify({schemaVersion:1,text:'late replacement'})});
  await pending;
  assert.equal(f.box.value,'original full'); assert.equal(f.api.readOriginals()[0].text,'original full');
  assert.equal(f.copies.includes('late replacement'),false);
});
test('manager-gpt actual Send never asks the not-Manager confirmation', async () => {
  const f = pane(); f.api.state.target={id:'ses_gpt',title:'GPT Manager',agent:'manager-gpt'};
  f.box.value='literal whole draft'; f.ctx.confirm=()=>{throw new Error('unexpected Manager confirmation');};
  await f.api.send();
  assert.equal(f.requests.some(([url])=>url==='/api/send'),true); assert.equal(f.box.value,'');
});
