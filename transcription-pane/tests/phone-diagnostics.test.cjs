'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const {phoneServer,phoneRules}=require('./u23-phone-fixture.cjs');
const report=phoneRules(phoneServer()).api.rules.phoneDiagnosticReport;
const marker='Finish and send diagnostics (this page; no audio or draft text):\n';
function decode(text) {
  const p=JSON.parse(text.split(marker)[1].split('\n\nRecent strip')[0]);
  return p.rows.map(([mask,...values])=>Object.fromEntries(p.columns.flatMap((key,index)=>{
    if (!(mask&2**index))return [];
    let value=values[index]??null;
    if (p.stringColumns.includes(key)&&value!==null)value=p.strings[value];
    if (p.arrayStringColumns.includes(key)&&value!==null) {
      if(value.runs)value=value.runs.flatMap(([item,count])=>Array(count).fill(item));
      value=value.map(item=>p.strings[item]);
    }
    return [[key,value]];
  })));
}
test('the bounded default retains the whole Finish trace losslessly before recent interaction summaries',()=>{
  const trace=Array.from({length:200},(_,i)=>({at:new Date(1_800_000_000_000+i).toISOString(),turn:Math.floor(i/8),
    draftId:'draft '+Math.floor(i/8),managerId:'cc-11111111-1111-4111-8111-111111111111',managerLifecycle:'live',
    boxDraftId:i%2?'other draft':null,phase:i%8?'chunk Refine returned':'chunks drained',
    ...(i%8?{outcome:'applied',chunk:i}:{sendRequested:true,outcomes:Array(300).fill('applied')})}));
  const strip='Thumb strip diagnostics\n'+Array.from({length:1000},(_,i)=>i+' pointerup 0 0 | '+JSON.stringify({target:'m-mic',trusted:true,view:'chat',focus:'body',draftLength:i,geometry:'x'.repeat(1000)})).join('\n');
  const r=report(trace,strip);
  assert.ok(Buffer.byteLength(r.text)<=30*1024);
  assert.deepEqual(decode(r.text),trace);
  assert.match(r.text,/older rows omitted/);
  assert.ok(r.text.indexOf('Finish and send')<r.text.indexOf('Recent strip'));
  assert.ok(r.full.length>r.text.length);
});
test('an empty trace is still a visible bounded snapshot',()=>{
  const r=report([],'Thumb strip diagnostics');
  assert.deepEqual(decode(r.text),[]);
  assert.match(r.text,/0 of 0/);
});
