'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const {phoneServer,phoneRules}=require('./u23-phone-fixture.cjs');
const report=phoneRules(phoneServer()).api.rules.phoneDiagnosticReport;
const marker='Finish and send diagnostics (this page; no audio or draft text):\n';
function decode(text) {
  const p=JSON.parse(text.split(marker)[1].split('\n\nRecent strip')[0]);
  let previous=[];
  return p.rows.map(([mask,...values])=>{
    if(p.format==='Finish trace v2'){
      const changed=values.shift();let at=0;
      previous=p.columns.map((_,index)=>!(mask&2**index)?undefined:(changed&2**index)?values[at++]:previous[index]);
      values=previous;
    }
    return Object.fromEntries(p.columns.flatMap((key,index)=>{
    if (!(mask&2**index))return [];
    let value=values[index]??null;
    if (p.stringColumns.includes(key)&&value!==null)value=p.strings[value];
    if (p.arrayStringColumns.includes(key)&&value!==null) {
      if(value.runs)value=value.runs.flatMap(([item,count])=>Array(count).fill(item));
      value=value.map(item=>p.strings[item]);
    }
    if(key==='at'&&p.baseAt)value=new Date(Date.parse(p.baseAt)+value).toISOString();
    return [[key,value]];
  }));});
}
test('the bounded default retains the whole Finish trace losslessly before recent interaction summaries',()=>{
  const trace=Array.from({length:200},(_,i)=>({at:new Date(1_800_000_000_000+i).toISOString(),turn:Math.floor(i/8),
    draftId:'draft '+Math.floor(i/8),managerId:'cc-11111111-1111-4111-8111-111111111111',managerLifecycle:'live',
    boxDraftId:i%2?'other draft':null,phase:i%8?'chunk Refine returned':'chunks drained',
    ...(i%8?{outcome:'applied',chunk:i}:{sendRequested:true,outcomes:Array(300).fill('applied')})}));
  const strip='Thumb strip diagnostics\n'+Array.from({length:1000},(_,i)=>i+' pointerup 0 0 | '+JSON.stringify({target:'m-mic',trusted:true,view:'chat',focus:'body',draftLength:i,geometry:'x'.repeat(1000)})).join('\n');
  const r=report(trace,strip);
  assert.ok(Buffer.byteLength(r.text)<=8192,Buffer.byteLength(r.text)+' bytes');
  assert.deepEqual(decode(r.text),trace);
  assert.match(r.text,/all interaction and geometry detail omitted/);
  assert.match(r.text,/Finish trace v2/);
  assert.ok(r.text.indexOf('Finish and send')<r.text.indexOf('Recent strip'));
  assert.ok(r.full.length>r.text.length);
});
test('an empty trace is still a visible bounded snapshot',()=>{
  const r=report([],'Thumb strip diagnostics');
  assert.deepEqual(decode(r.text),[]);
  assert.match(r.text,/0 of 0/);
});
test('changed-column packing preserves absent, null, false, zero, repeated outcomes and every exact ISO clock',()=>{
  const trace=[
    {at:'2026-12-01T18:20:00.001Z',turn:1,draftId:'draft',phase:'recording started',outcome:null},
    {at:'2026-12-01T18:20:00.002Z',turn:1,draftId:'draft',phase:'chunk Refine returned',chunk:0,outcome:'applied'},
    {at:'2026-12-01T18:20:00.002Z',turn:1,draftId:'draft',phase:'chunks drained',sendRequested:false,outcomes:['applied','applied','failed']},
    {at:'2026-12-01T18:20:01.235Z',turn:1,draftId:null,phase:'plain Finish entered',sendStopped:true},
    {at:'2026-12-01T18:20:01.236Z',turn:2,draftId:'draft',phase:'automatic Send returned',outcome:'returned to receipt owner'}
  ];
  assert.deepEqual(decode(report(trace,'').text),trace);
});
