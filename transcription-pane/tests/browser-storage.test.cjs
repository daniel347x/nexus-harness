const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),{webcrypto}=require('node:crypto');
const budget=require('../static/browser-storage.js');
const {pane}=require('./pane-fixture.cjs');
// The page's boot loader seam: the server's own storage families (app_metadata.build_metadata), never a mirror here.
require('./_app_metadata_fixture.cjs').inject();
function memory(map=new Map()) {
  const io={writes:[],quota:Infinity,fail:null};
  return Object.assign(io,{map,get length(){return map.size},key:i=>[...map.keys()][i]??null,
    getItem:key=>map.get(key)??null,
    setItem(key,value) {
      io.writes.push([key,value]);
      if(io.fail)io.fail(key,value);
      const total=[...map].reduce((n,[k,v])=>n+(k===key?0:budget.bytes(k,v)),budget.bytes(key,String(value)));
      if(total>io.quota)throw new DOMException('The quota has been exceeded.','QuotaExceededError');
      map.set(key,String(value));
    },removeItem:key=>map.delete(key)});
}
test('typed browser records round-trip and validate explicit versions and expected kinds',()=>{
  const payload={text:'Unsent draft 😀\nKeep every line.',selection:{start:2,end:9}};
  const record=budget.wrapRecord('draft','draft-one','session:example',7,payload);
  assert.deepEqual(record,{schema_version:1,record_kind:'draft',record_id:'draft-one',
    target_ref:'session:example',revision:7,payload});
  assert.equal(budget.unwrapRecord(record,'draft'),record);
  assert.deepEqual(budget.unwrapRecord(JSON.stringify(record),'draft'),record);
  assert.throws(()=>budget.unwrapRecord(record,'view_trail'),/not view_trail/);
  assert.throws(()=>budget.unwrapRecord({...record,schema_version:2},'draft'),/unsupported schema_version 2/);
  assert.throws(()=>budget.unwrapRecord({schema_version:1,payload},'draft'),/not draft/);
});
test('unversioned draft JSON and plain draft words remain intact on read',()=>{
  const payload={text:'Dan has not sent these words 😀\nSecond line.',other:{kept:true}};
  for(const raw of [payload,JSON.stringify(payload)]) {
    const record=budget.unwrapRecord(raw,'draft');
    assert.equal(record.schema_version,0);
    assert.equal(record.record_kind,'draft');
    assert.equal(record.legacy,true);
    assert.deepEqual(record.payload,payload);
  }
  const words='Plain unsent words, not JSON.\nStill unsent.';
  assert.equal(budget.unwrapRecord(words,'draft').payload,words);
});
test('metadata exact and prefix families win before the declared fallback regardless of its position',()=>{
  const previous=globalThis.opcAppMetadata;
  globalThis.opcAppMetadata={storage_families:[
    {label:'Fallback first',fallback:true},
    {label:'Custom records',exact:['custom_exact'],prefixes:['custom:']},
  ]};
  try {
    const s=memory(new Map([['custom_exact','one'],['custom:two','two'],['unknown','three']]));
    Object.defineProperty(s,'length',{get:()=>s.map.size});
    const report=budget.measure(s);
    assert.equal(report.kinds['Custom records'].keys,2);
    assert.equal(report.kinds['Fallback first'].keys,1);
    assert.equal(report.complete,true);
  } finally {globalThis.opcAppMetadata=previous;}
});
test('storage sizes include UTF-16 keys, emoji, every family and unknown data without leaking values',()=>{
  const s=memory(new Map([['pane_m_v1:draft','Secret words 😀'],['pane_m_v1:send:one','abc'],
    ['opc_note_draft_v1:one','note'],['unknown','Do not disclose this']]));
  // Object.assign copies accessors; define the Web Storage length as a live getter for these fixtures.
  Object.defineProperty(s,'length',{get:()=>s.map.size});
  const report=budget.measure(s);
  assert.equal(report.totalBytes,[...s.map].reduce((n,[key,value])=>n+2*(key.length+value.length),0));
  assert.equal(report.kinds['Phone Send journals'].keys,1);
  assert.equal(report.kinds['OpenCode journals'].bytes,0);
  assert.match(budget.describe(s),/Phone draft mirror .*KiB.*Note edit records/);
  assert.doesNotMatch(JSON.stringify(report)+budget.describe(s),/Secret words|Do not disclose/);
  s.getItem=()=>{throw Error('unavailable');};
  assert.equal(budget.measure(s).complete,false);
  assert.match(budget.describe(s),/partial/);
});
test('a quota write frees finished records and retries once; unavailable and readback failures never claim success',()=>{
  const s=memory(new Map([['finished','x'.repeat(1024)]]));Object.defineProperty(s,'length',{get:()=>s.map.size});
  s.quota=2500;let collected=0;
  budget.write(s,'journal','Complete words 😀'.repeat(50),()=>{collected++;s.removeItem('finished');});
  assert.equal(collected,1);assert.equal(s.writes.length,2);
  assert.equal(s.getItem('journal'),'Complete words 😀'.repeat(50));
  s.fail=()=>{throw Error('Storage is unavailable');};
  assert.throws(()=>budget.write(s,'another','words',()=>collected++),/Copy your draft.*Storage use/);
  assert.equal(collected,1);
  s.fail=()=>{throw new DOMException('quota again','QuotaExceededError');};
  const before=s.writes.length;
  assert.throws(()=>budget.write(s,'another','words',()=>collected++),/quota again/);
  assert.equal(s.writes.length-before,2);assert.equal(collected,2);
  s.fail=null;s.getItem=()=>null;
  assert.throws(()=>budget.write(s,'another','words',()=>collected++),/readback failed/);
  assert.equal(collected,2);
});
test('finished retention is a byte budget, whole records, newest first and oldest-first recovery',()=>{
  const entries=Array.from({length:8},(_,i)=>({key:'key-'+i,raw:'x'.repeat(50000),at:i}));
  assert.deepEqual(budget.expired(entries.slice()).map(e=>e.at),[0,1,2]);
  assert.deepEqual(budget.expired(entries.slice(),{all:true,keep:'key-7'}).map(e=>e.at),[0,1,2,3,4,5,6]);
});
const uuid='11111111-1111-4111-8111-111111111111';
const target=generation=>({source:'host',role:'Manager',uuid,executionId:'cc-'+uuid,generation,
  targetRef:'T'.repeat(32),capabilities:{nativeInput:true,controls:true}});
const mid=i=>'33333333-3333-4333-8333-'+String(i).padStart(12,'0');
function desktopOp(i,patch={}) {
  const original='A long completed Manager message. '.repeat(700);
  return {schemaVersion:1,target:target(i+1),messageUuid:mid(i),original,submitted:original.trim(),at:i+1,
    frozen:{backend:'claude',target:target(i+1)},receipt:{durable:true,acknowledged:true,completed:true},acknowledged:true,handledAck:true,...patch};
}
function seedDesktop(f,ops) {
  const key=f.api.K.claudeSend;
  const slots=ops.map(op=>op.target.executionId+'/'+op.target.generation);
  f.storage.set(key,JSON.stringify({schemaVersion:2,slots}));
  ops.forEach((op,i)=>f.storage.set(key+':'+slots[i],JSON.stringify(op)));
}
test('desktop finished generation slots collect by bytes while all unresolved and unhandled ACKs survive',()=>{
  const f=pane();
  const held=[desktopOp(100,{receipt:null,acknowledged:false,handledAck:false}),
    desktopOp(101,{receipt:{durable:true,acknowledged:false},uncertain:true,handledAck:false}),
    desktopOp(102,{handledAck:false}),
    desktopOp(103,{released:{at:1},handledAck:false})];
  seedDesktop(f,[...Array.from({length:50},(_,i)=>desktopOp(i)),...held]);
  const protectedEntries=new Map([...f.storage].filter(([key])=>held.some(op=>key.endsWith('/'+op.target.generation))));
  f.storage.set('pane_originals_v1','Last original must remain');
  f.storage.set('opc_note_draft_v1:protected','Unsaved note words');
  f.api.initializeClaudeJournal();
  assert.equal(f.api.state.claudeJournalError,null);
  for(const [key,value] of protectedEntries)assert.equal(f.storage.get(key),value);
  const saved=[...f.storage].filter(([key])=>key.startsWith(f.api.K.claudeSend+':')&&!protectedEntries.has(key));
  assert.ok(saved.length<50);
  assert.ok(saved.reduce((n,[key,value])=>n+budget.bytes(key,value),0)<=budget.FINISHED_BYTES);
  assert.equal(f.storage.get('pane_originals_v1'),'Last original must remain');
  assert.equal(f.storage.get('opc_note_draft_v1:protected'),'Unsaved note words');
  const index=JSON.parse(f.storage.get(f.api.K.claudeSend));
  assert.ok(index.slots.every(slot=>f.storage.has(f.api.K.claudeSend+':'+slot)));
});
test('desktop quota retry rebuilds its reference index and never removes the same UUID disposition',()=>{
  const f=pane();seedDesktop(f,[desktopOp(1),desktopOp(2)]);
  f.api.initializeClaudeJournal();
  const op=desktopOp(10,{receipt:null,handledAck:false,acknowledged:false}),name=f.api.K.claudeSend+':'+op.target.executionId+'/'+op.target.generation;
  const set=f.ctx.localStorage.setItem;let writes=0;
  f.ctx.localStorage.setItem=(key,value)=>{
    if(key===name && ++writes===1)throw new DOMException('scheduled quota','QuotaExceededError');
    set(key,value);
  };
  f.api.saveClaudeJournal(f.api.K.claudeSend,op,true);
  assert.equal(writes,2);
  assert.equal(JSON.parse(f.storage.get(name)).messageUuid,op.messageUuid);
  const index=JSON.parse(f.storage.get(f.api.K.claudeSend));
  assert.deepEqual(index.slots,[op.target.executionId+'/'+op.target.generation]);
  assert.ok(index.slots.every(slot=>f.storage.has(f.api.K.claudeSend+':'+slot)));
});
test('a desktop slot changed to unresolved during cleanup is kept and rediscovered outside the old index',()=>{
  const f=pane(),ops=Array.from({length:20},(_,i)=>desktopOp(i));seedDesktop(f,ops);
  const key=f.api.K.claudeSend,slot=ops[0].target.executionId+'/'+ops[0].target.generation,name=key+':'+slot;
  const pending={...ops[0],messageUuid:mid(900),receipt:null,handledAck:false,acknowledged:false};
  const set=f.ctx.localStorage.setItem;let changed=false;
  f.ctx.localStorage.setItem=(key,value)=>{
    set(key,value);
    if(key===f.api.K.claudeSend && !changed) { changed=true;f.storage.set(name,JSON.stringify(pending)); }
  };
  f.api.initializeClaudeJournal();
  assert.equal(changed,true);assert.equal(f.api.state.claudeJournalError,null);
  assert.equal(JSON.parse(f.storage.get(name)).messageUuid,pending.messageUuid);
  assert.equal(f.api.state.claudeSends.get(slot).messageUuid,pending.messageUuid);
  const reload=pane({storage:f.storage});reload.api.initializeClaudeJournal();
  assert.equal(reload.api.state.claudeSends.get(slot).messageUuid,pending.messageUuid);
});
test('OpenCode finished journals collect on both device prefixes, but native pending and unhandled ACKs never collect',()=>{
  for(const prefix of ['pane_m_v1:manager','pane_manager_v1']) {
    const s=memory();Object.defineProperty(s,'length',{get:()=>s.map.size});
    const ctx=vm.createContext({crypto:webcrypto,Date,localStorage:s,fetch:async()=>{throw Error('No transport expected');}});
    for(const file of ['browser-storage.js','opencode-manager.js'])vm.runInContext(fs.readFileSync(path.join(__dirname,'../static',file),'utf8'),ctx);
    const api=ctx.opcOpenCodeManager.create({prefix,storage:s});
    const records=[];
    for(let i=0;i<30;i++) {
      const operationId=mid(i),nativeId='msg_123456789abcABCDEFGHIJKLMN';
      const record={kind:'send',operationId,nativeId,createdAt:i,intent:{schemaVersion:1,backend:'opencode',operationId,kind:'send',target:{backend:'opencode',sessionId:'ses_managerAAAA',witness:'a'.repeat(64)},original:'Words '.repeat(6000)},
        receipt:{state:i===0?'pending':'delivered',acknowledged:true,nativeId,intentRef:operationId},handledAck:i!==1};
      records.push(record);api.save(record);
    }
    const keys=()=>api.entries('send').map(record=>record.operationId);
    assert.ok(keys().includes(records[0].operationId),'native inbox pending survives');
    assert.ok(keys().includes(records[1].operationId),'unhandled ACK survives');
    assert.ok(keys().length<30);
    api.prune({all:true});
    assert.deepEqual(Array.from(keys()).sort(),[records[0].operationId,records[1].operationId].sort());
  }
});
