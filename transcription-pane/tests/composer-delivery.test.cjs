/* Actual composer delivery adapter: one POST /api/send carrying the captured target, the retained send id,
 * the original and submitted words, the page's recorded reply segments and delivery. Closed HTTP stand-ins
 * only; this is not a live provider, native process or physical-device test.
 */
'use strict';
const test=require('node:test'), assert=require('node:assert/strict');
const delivery=require('../static/composer-delivery.js');
const uuid='00000000-0000-4000-8000-000000000001';
const target={backend:'claude',source:'host',executionId:'cc-'+uuid,uuid,generation:1,targetRef:'target-a',title:'Manager A'};
const context=(to=target)=>({pill:'p1',text:'  Full words 🌱\n\nlast line.  ',sendId:uuid,to,job:{id:'j1',kind:'send'},replySegments:[{id:'seg-1',text:'One.'}],delivery:'queue'});
function response(data,status=200){return {ok:status>=200&&status<300,status,json:async()=>{if(data instanceof Error)throw data;return data;}};}
function fixture(responder){
  const requests=[];
  const adapter=delivery.create({fetch:async(url,options)=>{
    requests.push({url,options,body:JSON.parse(options.body)});
    return responder(requests.at(-1));
  }});
  return {adapter,requests};
}

test('sendBody carries the captured target verbatim, the retained id, original/submitted words and recorded reply segments/delivery',()=>{
  const c=context(), body=delivery.sendBody(c);
  assert.deepEqual(JSON.parse(JSON.stringify(body)),{target,
    messageUuid:uuid,original:'  Full words 🌱\n\nlast line.  ',submitted:'Full words 🌱\n\nlast line.',
    reply_segments:[{id:'seg-1',text:'One.'}],delivery:'queue'});
  assert.equal(Object.isFrozen(body),true);
  assert.notEqual(body.target,target,'the target is copied, never the caller object');
  // No recorded segments or delivery are null, never invented values.
  const bare=delivery.sendBody({to:target,sendId:uuid,text:'words'});
  assert.equal(bare.reply_segments,null); assert.equal(bare.delivery,null); assert.equal(bare.submitted,'words');
  // The engine is the target's own explicit backend/engine; an id shape is never guessed.
  assert.equal(delivery.sendBody({to:{engine:'opencode',id:'ses_x'},sendId:uuid,text:'x'}).target.engine,'opencode');
  for (const bad of [null, {}, {to:target}, {to:target,sendId:uuid}, {to:target,sendId:uuid,text:5},
    {to:{id:'ses_guessed_only'},sendId:uuid,text:'x'}, {to:target,sendId:'',text:'x'}]) {
    assert.throws(()=>delivery.sendBody(bad),/needs|names no engine/,JSON.stringify(bad));
  }
});

test('one acknowledged 200 on POST /api/send returns acknowledged with the server reply and sends no second request',async()=>{
  const serverReply={schemaVersion:1,message:{id:'msg_1',key:'msg_1'}};
  const f=fixture(()=>response(serverReply));
  const c=context(), controller=new AbortController();
  const result=await f.adapter.send({...c,signal:controller.signal});
  assert.equal(f.requests.length,1);
  assert.equal(f.requests[0].url,'/api/send');
  assert.equal(f.requests[0].options.method,'POST');
  assert.equal(f.requests[0].options.cache,'no-store');
  assert.equal(f.requests[0].options.credentials,'same-origin');
  assert.equal(f.requests[0].options.headers['Content-Type'],'application/json');
  assert.equal(f.requests[0].options.signal,controller.signal);
  assert.deepEqual(f.requests[0].body,JSON.parse(JSON.stringify(delivery.sendBody(c))));
  assert.equal(result.acknowledged,true);
  assert.equal(result.sendId,uuid);
  assert.equal(result.reply,serverReply);
  assert.equal(Object.isFrozen(result),true);
});

test('a non-OK answer keeps the words and throws the server\'s own words, with one POST only',async()=>{
  for (const [status,data,expected] of [
    [400,{error:'missing_target'},/missing_target/],
    [403,{error:'dan_door_required'},/dan_door_required/],
    [409,{message:'busy: own_turn'},/busy: own_turn/],
    [502,{},/Send failed: HTTP 502/],
  ]) {
    const f=fixture(()=>response(data,status)), c=context();
    await assert.rejects(f.adapter.send(c),expected);
    assert.equal(f.requests.length,1);
    assert.equal(f.requests[0].options.body,JSON.stringify(delivery.sendBody(c)),'the exact body was the one POSTed');
  }
});

test('an unreadable reply or transport rejection is never an acknowledgement and never retries',async()=>{
  const unreadable=fixture(()=>response(new Error('no json'),500));
  await assert.rejects(unreadable.adapter.send(context()),/answered HTTP 500 without readable JSON; the words stay/);
  assert.equal(unreadable.requests.length,1);
  const dropped=fixture(()=>{throw new Error('lost reply after admission');});
  await assert.rejects(dropped.adapter.send(context()),/lost reply after admission/);
  assert.equal(dropped.requests.length,1,'no automatic retry');
});

test('a target object copied at sendBody is not mutated by a later caller edit, and an absent signal sends none',async()=>{
  const f=fixture(()=>response({schemaVersion:1,message:{id:'m'}}));
  const c=context(); const body=c.to;
  const pending=f.adapter.send(c);
  body.title='Changed after capture'; c.text='Changed words';
  await pending;
  assert.equal(f.requests[0].body.target.title,'Manager A');
  assert.equal(f.requests[0].body.original,'  Full words 🌱\n\nlast line.  ');
  assert.equal('signal' in f.requests[0].options,false);
});

test('an explicit captured emergency survives the retained-id Send adapter without becoming a new delivery path',async()=>{
  const f=fixture(()=>response({schemaVersion:1,message:{id:8}}));
  const c={...context(), emergency:true};
  await f.adapter.send(c);
  assert.equal(f.requests.length,1);
  assert.equal(f.requests[0].body.emergency,true);
  assert.equal(f.requests[0].body.messageUuid,c.sendId);
  assert.equal(f.requests[0].body.delivery,'queue','emergency bypass does not replace native delivery choice');
  assert.equal(delivery.sendBody({...c,emergency:false}).emergency,false);
});
