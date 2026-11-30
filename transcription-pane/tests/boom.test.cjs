// 💥 Boom's component (static/boom.js), its DOM-free model in a VM: the exact bodies it sends, which reply wins when
// replies come late or out of order, what a failure keeps, and the ages it tells. boom-view.html runs the same file in
// real Chrome, in View's actual sheet and in a plain host.
// conversation-selection.js: not executed here (source-text assertions only)
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/boom.js'),'utf8');
const ENVELOPES=JSON.parse(fs.readFileSync(path.join(__dirname,'fixtures/boom/envelopes.json'),'utf8'));
const env=(name,change={})=>({...JSON.parse(JSON.stringify(ENVELOPES[name])),...change});
const flush=()=>new Promise(r=>setTimeout(r,0));

function load(){const win={console,setTimeout,clearTimeout,Promise,JSON,Number,Math,Date,Object,String,Array,RegExp,Error,Map,Set};win.globalThis=win;
  vm.createContext(win);vm.runInContext(source,win);return win.opcBoom;}
// A transport whose replies the test releases one by one, in any order.
function deferred(){const asked=[];const transport=body=>new Promise(resolve=>asked.push({body,resolve}));
  return {asked,transport,answer:(i,status,data)=>asked[i].resolve({status,data})};}

test('the bodies: a list never asks for a program, a selection asks refresh false, Refresh true; no argv, model or path',async()=>{
  const boom=load(),t=deferred(),m=boom.createModel({transport:t.transport,clock:()=>1800000000000});
  m.loadList();m.setAll(true);m.select('[ap:ABC123]');m.select('[ap:ABC123]',{refresh:true});m.loadList({refresh:true});
  assert.deepEqual(t.asked.map(a=>JSON.parse(JSON.stringify(a.body))),[
    {schemaVersion:1,mode:'list',since:'48h',all:false,refresh:false},{schemaVersion:1,mode:'list',since:'48h',all:true,refresh:false},
    {schemaVersion:1,mode:'program',handle:'[ap:ABC123]',refresh:false},{schemaVersion:1,mode:'program',handle:'[ap:ABC123]',refresh:true},
    {schemaVersion:1,mode:'list',since:'48h',all:true,refresh:true}]);
});

test('A then B with A late: A\'s reply fills A\'s own slot and never becomes the selection; B is shown',async()=>{
  const boom=load(),t=deferred(),changes=[],m=boom.createModel({transport:t.transport,clock:()=>1800000000000,onChange:k=>changes.push(k)});
  m.select('[ap:ABC123]');m.select('[ap:RUN001]');
  t.answer(1,200,env('programOther'));await flush();
  assert.equal(m.state.selected,'[ap:RUN001]');assert.equal(m.program('[ap:RUN001]').payload.entries[0].handle,'[ap:RUN001]');
  t.answer(0,200,env('programReady'));await flush();
  assert.equal(m.state.selected,'[ap:RUN001]','the late A never takes the selection back');
  assert.equal(m.program('[ap:ABC123]').payload.asOf,1800000000000,'A keeps its own answer for an instant switch back');
  assert.equal(m.program('[ap:RUN001]').payload.entries[0].title,'Mutation Coherence Infrastructure · wave 5');
});

test('overlapping refreshes: an older snapshot never replaces a newer one, whatever order the replies land in',async()=>{
  const boom=load(),t=deferred(),m=boom.createModel({transport:t.transport,clock:()=>1800000400000});
  m.select('[ap:ABC123]');t.answer(0,200,{...env('programReady'),servedAt:1800000400000,cacheHit:false});await flush();
  m.select('[ap:ABC123]',{refresh:true});m.select('[ap:ABC123]',{refresh:true});
  t.answer(2,200,{...env('programReady',{asOf:1800000300000}),servedAt:1800000401000,cacheHit:false});await flush();
  t.answer(1,200,{...env('programReady',{asOf:1800000200000}),servedAt:1800000402000,cacheHit:false});await flush();
  const s=m.program('[ap:ABC123]');
  assert.equal(s.payload.asOf,1800000300000,'the late older snapshot is dropped');assert.equal(s.pending,0);assert.equal(s.refreshing,0);assert.equal(s.error,null);
  // A selection answered from the bridge's kept payload while a refresh still runs: the refresh's newer snapshot still lands.
  m.select('[ap:ABC123]',{refresh:true});m.select('[ap:ABC123]');
  t.answer(4,200,{...env('programReady',{asOf:1800000300000}),servedAt:1800000403000,cacheHit:true});await flush();
  t.answer(3,200,{...env('programReady',{asOf:1800000390000}),servedAt:1800000404000,cacheHit:false});await flush();
  assert.equal(s.payload.asOf,1800000390000);assert.equal(s.payload.cacheHit,false);
});

test('a failed refresh keeps the last good payload and its clocks, with its error; the next success clears it',async()=>{
  const boom=load(),t=deferred(),m=boom.createModel({transport:t.transport,clock:()=>1800000000000});
  m.select('[ap:ABC123]');t.answer(0,200,{...env('programReady'),servedAt:1800000000000,cacheHit:false});await flush();
  const s=m.program('[ap:ABC123]'),held=s.payload;
  m.select('[ap:ABC123]',{refresh:true});t.answer(1,502,{schemaVersion:1,mode:'program',status:'error',error:'oc.sh view --json gave no output (exit 2): boom',servedAt:1,cacheHit:false});await flush();
  assert.equal(s.payload,held);assert.equal(s.payload.asOf,1800000000000);assert.equal(s.payload.entries[0].detail.summary.at,1799999700000);
  assert.equal(s.error,'oc.sh view --json gave no output (exit 2): boom');
  m.select('[ap:ABC123]',{refresh:true});t.answer(2,0,null);await flush();
  assert.match(s.error,/^the pane server did not answer/);
  m.select('[ap:ABC123]');t.answer(3,404,{error:'not found'});await flush();
  assert.equal(s.error,'Boom needs the pane server restarted once (it does not serve /api/boom yet)');
  m.select('[ap:ABC123]',{refresh:true});t.answer(4,200,{...env('programReady',{asOf:1800000100000}),servedAt:1800000100000,cacheHit:false});await flush();
  assert.equal(s.error,null);assert.equal(s.payload.asOf,1800000100000);
  // Only the newest request decides the error: an older failure after a newer success says nothing.
  m.select('[ap:ABC123]');m.select('[ap:ABC123]');t.answer(6,200,{...env('programReady',{asOf:1800000100000}),servedAt:1,cacheHit:true});await flush();
  t.answer(5,502,{error:'late failure'});await flush();assert.equal(s.error,null);
});

test('unusable 200s are failures: a status error, a wrong schema, a missing entries list',async()=>{
  const boom=load(),t=deferred(),m=boom.createModel({transport:t.transport});
  for(const [i,data] of [[0,env('list',{status:'error',error:'no usable view'})],[1,env('list',{schemaVersion:2})],[2,{...env('list'),entries:null}]].entries()){
    m.loadList();t.answer(data[0],200,data[1]);await flush();assert.equal(m.list().payload,null,'reply '+i+' is not shown as a list');assert.ok(m.list().error);}
  assert.equal(m.list().error,'HTTP 200');
});

test('partial and exit-2 data is shown; the All switch keeps its own list and a late answer for the other view never lands there',async()=>{
  const boom=load(),t=deferred(),m=boom.createModel({transport:t.transport});
  m.loadList();t.answer(0,200,env('listPartial'));await flush();
  assert.equal(m.list().payload.status,'partial');
  m.loadList();m.setAll(true);
  t.answer(2,200,env('listAll'));await flush();t.answer(1,200,env('list',{asOf:1800000200000}));await flush();
  assert.equal(m.list().key,'list:all');assert.equal(m.list().payload.all,true);assert.equal(m.slot('list:48h').payload.asOf,1800000200000);
});

test('ages: the server clock through servedAt, snapshot and summary told apart, unknown never zero',()=>{
  const boom=load(),now=1800000000000;
  assert.equal(boom.ago(now-20000,now),'just now');assert.equal(boom.ago(now-5*60000,now),'5 min ago');
  assert.equal(boom.ago(now-(2*3600+5*60)*1000,now),'2 h 5 min ago');assert.equal(boom.ago(now-9*3600000,now),'9 h ago');
  assert.equal(boom.ago(now-3*86400000,now),'3 d ago');assert.equal(boom.ago(null,now),'time unknown');assert.equal(boom.ago(0,now),'time unknown');
  assert.equal(boom.clockText(null,now),'unknown');assert.equal(boom.conductorName(2),'C-002');assert.equal(boom.conductorName(null),'Conductor');
});

test('the model keeps the pane server\'s clock: a phone running 10 minutes slow still ages a snapshot truly',async()=>{
  const boom=load(),t=deferred(),phone=1800000000000-600000,m=boom.createModel({transport:t.transport,clock:()=>phone});
  m.loadList();t.answer(0,200,{...env('list'),servedAt:1800000000000,cacheHit:false});await flush();
  assert.equal(m.now(),1800000000000);assert.equal(boom.ago(m.list().payload.asOf,m.now()),'just now');
});
