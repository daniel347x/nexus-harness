/* Actual composer delivery adapters over closed protocol-faithful HTTP stand-ins.
 * Native once-only behavior is also tied to the inspected host/server owners;
 * this is not a live provider, native process or physical-device test.
 */
'use strict';
const test=require('node:test'), assert=require('node:assert/strict');
const oc=require('../static/opencode-manager.js');
const delivery=require('../static/composer-delivery.js');
const uuid='00000000-0000-4000-8000-000000000001';
const target={backend:'claude',source:'host',executionId:'cc-'+uuid,uuid,generation:1,targetRef:'target-a',title:'Manager A'};
const context=(to=target)=>({pill:'p1',text:'  Full words 🌱\n\nlast line.  ',sendId:uuid,to,job:{id:'j1',kind:'send'}});
function claude() {
  const writes=new Map(), requests=[];
  let lose=false, transform=r=>r;
  const adapter=delivery.create({
    claudeReady:async to=>({...to,liveState:{}}), busy:()=>false,
    async claudeRequest(url,body) {
      requests.push({url,body});
      if (!body) throw new Error('unexpected poll');
      const prior=writes.get(body.messageUuid);
      if (prior) assert.equal(prior.original,body.original);
      else writes.set(body.messageUuid,{execution_id:body.executionId,generation:body.generation,message_uuid:body.messageUuid,
        original:body.original,submitted:body.submitted,durable:true,acknowledged:true});
      if (lose) {lose=false;throw new Error('lost reply after native delivery');}
      return {receipt:transform({...writes.get(body.messageUuid)})};
    },
  },{opencode:oc});
  return {adapter,writes,requests,lose:()=>{lose=true;},transform:fn=>{transform=fn;}};
}
function openCode() {
  const intents=new Map(), native=new Map(), requests=[];
  let lose=false;
  const to={backend:'opencode',sessionId:'ses_fixture12345678',witness:'a'.repeat(64)};
  const adapter=delivery.create({
    openCodeReady:async captured=>({target:{...captured}}),
    async openCodeRequest(path,body) {
      requests.push({path,body});
      if (path==='intent') {
        const prior=intents.get(body.operationId);
        if (prior) {assert.deepEqual(prior.intent,body);return {...prior};}
        const record={operationId:body.operationId,kind:'send',intent:body,nativeId:'msg_0123456789abABCDEFGHIJKLMN',state:'prepared',acknowledged:false};
        intents.set(body.operationId,record);return {...record};
      }
      if (path==='send') {
        const record=intents.get(body.operationId);
        // OpenCodeManagers.execute claims prepared before its sole native POST.
        if (record.state==='prepared') {
          record.state='accepted';
          native.set(record.nativeId,record.intent.submitted);
          record.state='delivered';record.acknowledged=true;
        }
        if (lose) {lose=false;throw new Error('lost execute response after native delivery');}
        return {...record};
      }
      throw new Error('unexpected request '+path);
    },
  },{opencode:oc});
  return {adapter,to,intents,native,requests,lose:()=>{lose=true;}};
}

test('Claude retained-id retry uses messageUuid twice but reaches the native receipt owner once',async()=>{
  const f=claude(), c=context();f.lose();
  await assert.rejects(f.adapter.claudeSend(c),/lost reply/);
  const result=await f.adapter.claudeSend(c);
  assert.equal(result.acknowledged,true);assert.equal(f.writes.size,1);
  assert.equal(f.requests.length,2);
  assert.ok(f.requests.every(r=>r.body.messageUuid===uuid && r.body.executionId===target.executionId));
  assert.equal(f.requests[0].body.original,c.text);
  assert.equal(f.requests[0].body.submitted,c.text.trim());
});

for (const [field,value] of [['execution_id','another Manager'],['generation',2],['message_uuid','another id'],
  ['original','different words'],['submitted','different words'],['durable',false]]) {
  test('Claude exact receipt still rejects a changed '+field,async()=>{
    const f=claude();f.transform(r=>({...r,[field]:value}));
    await assert.rejects(f.adapter.claudeSend(context()),/Exact receipt mismatch/);
  });
}

test('Claude keeps the captured destination while existing readiness returns a fresh generation',async()=>{
  const calls=[];
  const adapter=delivery.create({
    claudeReady:async captured=>{assert.equal(captured.executionId,target.executionId);return {...captured,generation:2,targetRef:'renewed',liveState:{}};},
    busy:()=>true,
    claudeRequest:async (url,body)=>{
      calls.push(body);
      return {receipt:{execution_id:body.executionId,generation:2,message_uuid:body.messageUuid,original:body.original,
        submitted:body.submitted,durable:true,queued:true,acknowledged:false,status:'queued'}};
    },
  });
  const c=context(), before=JSON.stringify(c.to);
  assert.equal((await adapter.send(c)).acknowledged,true);
  assert.equal(JSON.stringify(c.to),before);
  assert.equal(calls[0].generation,2);assert.equal(calls[0].steer,true);assert.equal(calls[0].messageUuid,uuid);
});

test('OpenCode retained-id retry reuses operationId and the server nativeId without a second execute',async()=>{
  const f=openCode(), c=context(f.to);f.lose();
  await assert.rejects(f.adapter.openCodeSend(c),/lost execute/);
  assert.equal((await f.adapter.openCodeSend(c)).acknowledged,true);
  assert.equal(f.intents.size,1);assert.equal(f.native.size,1);
  assert.equal(f.requests.filter(r=>r.path==='send').length,1,'repeat prepare returned the already acknowledged exact receipt');
  assert.ok(f.requests.filter(r=>r.path==='intent').every(r=>r.body.operationId===uuid));
  assert.equal([...f.native.values()][0],c.text.trim());
});

test('OpenCode shared exact matcher rejects changed intent, kind, operation and native id',()=>{
  const f=openCode(), intent={schemaVersion:1,backend:'opencode',operationId:uuid,kind:'send',target:f.to,original:'words',submitted:'words',delivery:'steer'};
  const record={kind:'send',operationId:uuid,intent,nativeId:'msg_0123456789abABCDEFGHIJKLMN'};
  const data={...record,acknowledged:true,state:'delivered'};
  assert.equal(oc.verify(record,data),data);
  for (const changed of [{...data,operationId:'another id'},{...data,kind:'control'},
    {...data,intent:{...intent,submitted:'other'}},{...data,nativeId:'msg_0123456789abOPQRSTUVWXYZab'}]) {
    assert.throws(()=>oc.verify(record,changed),/does not match/);
  }
});

test('OpenCode never adopts a different creation/directory witness at readiness',async()=>{
  const f=openCode();
  const adapter=delivery.create({openCodeReady:async()=>({target:{...f.to,witness:'b'.repeat(64)}}),
    openCodeRequest:async()=>{throw new Error('must not post');}},{opencode:oc});
  await assert.rejects(adapter.send(context(f.to)),/witness changed/);
});
