'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const {phoneServer,phoneRules}=require('./u23-phone-fixture.cjs');
const report=(...args)=>phoneRules(phoneServer()).api.rules.phoneJournalReport(...args);
const uuid='fb7212c5-3c1e-4f98-a58e-9f395339cb93',key='pane_m_v1:send:'+uuid;
function record() {
  const text='Private message text that should never travel in the summary. '.repeat(3000);
  return {schemaVersion:1,target:{schemaVersion:1,backend:'claude',source:'host',role:'Manager',uuid,
    executionId:'cc-'+uuid,generation:1,targetRef:'opaque target reference',title:'Private title'},
    messageUuid:uuid,original:text,submitted:text.trim(),createdAt:1800000000000,state:'accepted',
    witness:{page:uuid,executionId:'cc-'+uuid,selectionRevision:4,draftRevision:8,origin:true,
      draftWitness:{key:'draft version',value:JSON.stringify({text,original:text,parked:text})}},
    receipt:{durable:true,acknowledged:false,withheld:true,status:'withheld'},apiKey:'sk-private-fixture-credential'};
}
test('a large valid phone record copies a few KB of validator facts, lengths, hashes and exact match flags, never message text or credentials',()=>{
  const op=record(),raw=JSON.stringify(op),r=report('phone Send',key,raw),p=JSON.parse(r.text);
  assert.ok(Buffer.byteLength(raw)>500000);assert.ok(Buffer.byteLength(r.text)<8192);
  assert.equal(p.validation.valid,true);assert.ok(Object.values(p.validation.checks).every(Boolean));
  assert.equal(p.messages.original.chars,op.original.length);assert.match(p.messages.original.hash,/^fnv1a32:[a-f0-9]{8}$/);
  assert.equal(p.messages.originalEqualsSubmitted,false);assert.equal(p.messages.submittedEqualsOriginalTrim,true);
  assert.equal(p.target.executionId,op.target.executionId);assert.equal(p.witness.selectionRevision,4);assert.equal(p.witness.origin,true);
  assert.equal(p.receipt.withheld,true);assert.ok(p.bulk.some(x=>x.field==='witness.draftWitness'));
  assert.equal(p.draftVersion.contents.text.chars,op.original.length);assert.equal(p.draftVersion.currentEqualsOriginal,true);
  assert.ok(!r.text.includes('Private message'));assert.ok(!r.text.includes('sk-private'));assert.ok(!r.text.includes('Private title'));
  assert.match(p.omitted,/Message text/);
});
test('the summary names every failed phone field without changing the validator or copying invalid values',()=>{
  const op=record();op.schemaVersion=2;op.target.generation=0;op.submitted+='changed';delete op.witness.selectionRevision;op.state='sk-secret-state';
  const p=JSON.parse(report('phone Send',key,JSON.stringify(op)).text);
  assert.equal(p.validation.valid,false);
  for(const name of ['schemaVersion','target.generation','submitted === original.trim()','witness.selectionRevision','state'])
    assert.equal(p.validation.checks[name],false,name);
  assert.equal(p.messages.submittedEqualsOriginalTrim,false);assert.ok(!JSON.stringify(p).includes('sk-secret-state'));
});
test('the investigation identifies a frozen Send witness from a different selected Manager without repairing or releasing it',()=>{
  const op=record();op.witness.executionId='cc-11111111-1111-4111-8111-111111111111';
  const raw=JSON.stringify(op),p=JSON.parse(report('phone Send',key,raw).text);
  assert.equal(p.validation.valid,false);assert.equal(p.validation.checks['witness.executionId'],false);
  assert.equal(p.target.executionId,'cc-'+uuid);assert.equal(p.witness.executionId,op.witness.executionId);
  assert.equal(p.state,'accepted');assert.equal(JSON.stringify(op),raw);
});
test('invalid JSON copies size, fingerprint, exact error position and a bounded structure-only excerpt',()=>{
  const raw=JSON.stringify({apiKey:'sk-private-fixture-credential',original:'Unnecessary private message.'})+',';
  const p=JSON.parse(report('phone Send',key,raw).text);
  assert.equal(p.parse.valid,false);assert.equal(p.parse.position,raw.length-1);assert.ok(p.parse.excerpt.length<=240);
  assert.ok(!JSON.stringify(p).includes('sk-private'));assert.ok(!JSON.stringify(p).includes('Unnecessary'));
  assert.equal(p.record.chars,raw.length);assert.match(p.record.hash,/^fnv1a32:/);
});
test('OpenCode Send, control and launch summaries use the unreadable-record detector’s own checks and leave intent text out',()=>{
  for(const kind of ['send','control','launch']) {
    const text='Private OpenCode message. '.repeat(10000),op={operationId:uuid,kind,createdAt:1800000000000,phase:'uncertain',
      intent:{schemaVersion:1,backend:'opencode',operationId:uuid,kind,target:{backend:'opencode',sessionId:'ses_abcdefgh12345678',witness:'a'.repeat(64)},
        original:text,submitted:text.trim()},draftWitness:{text},error:'sk-private-fixture-credential'};
    const p=JSON.parse(report('OpenCode Manager','pane_m_v1:manager:opencode:'+kind+':new:'+uuid,JSON.stringify(op)).text);
    assert.equal(p.validation.valid,true);assert.equal(p.operationId,uuid);assert.equal(p.kind,kind);
    assert.ok(Buffer.byteLength(JSON.stringify(p))<8192);assert.ok(!JSON.stringify(p).includes('Private OpenCode'));assert.ok(!JSON.stringify(p).includes('sk-private'));
    op.intent.target.witness='invalid';
    assert.equal(JSON.parse(report('OpenCode Manager',key,JSON.stringify(op)).text).validation.valid,kind==='launch');
  }
});
