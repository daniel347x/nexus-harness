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
test('storage sizes include UTF-16 keys, emoji, every declared family and unknown data without leaking values',()=>{
  const s=memory(new Map([['pane_m_v1:draft','Secret words 😀'],['pane_m_v1:send:one','abc'],
    ['opc_note_draft_v1:one','note'],['unknown','Do not disclose this']]));
  // Object.assign copies accessors; define the Web Storage length as a live getter for these fixtures.
  Object.defineProperty(s,'length',{get:()=>s.map.size});
  const report=budget.measure(s);
  assert.equal(report.totalBytes,[...s.map].reduce((n,[key,value])=>n+2*(key.length+value.length),0));
  assert.equal(report.kinds['Phone draft mirror'].keys,1);
  assert.equal(report.kinds['Note edit records'].keys,1);
  // Retired journal prefixes (pane_m_v1:send) and unknown keys fall through to the declared fallback family.
  assert.equal(report.kinds['Settings and other'].keys,2);
  const text=budget.describe(s);
  assert.match(text,/Phone draft mirror .*KiB/);
  assert.match(text,/Note edit records/);
  assert.match(text,/Settings and other/);
  assert.doesNotMatch(JSON.stringify(report)+text,/Secret words|Do not disclose/);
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
