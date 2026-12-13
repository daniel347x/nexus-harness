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
// The smallest host boom.js paints into: elements, class names, datasets, textContent and a class walk.
// Enough for the list's groups, heads, rows and counts; the browser suite owns real geometry.
function domHost(){
  const doc={createElement:tag=>node(tag),addEventListener(){}};
  function node(tag){const n={tag,ownerDocument:doc,children:[],_text:'',parentNode:null,dataset:{},attributes:{},hidden:false,className:'',type:'',scrollTop:0};
    Object.defineProperty(n,'textContent',{get(){return n._text+n.children.map(c=>c.textContent).join('');},set(v){n._text=String(v);n.children=[];}});
    Object.defineProperty(n,'firstElementChild',{get(){return n.children[0]||null;}});
    n.classList={contains:c=>n.className.split(/\s+/).includes(c)};
    n.append=(...xs)=>{for(const x of xs)n.children.push(typeof x==='string'?{textContent:x,children:[]}:x);};
    n.insertBefore=(x,ref)=>{const i=ref?n.children.indexOf(ref):n.children.length;n.children.splice(i,0,x);};
    n.replaceChildren=(...xs)=>{n.children=[];n._text='';n.append(...xs);};
    n.remove=()=>{if(n.parentNode){const p=n.parentNode;p.children.splice(p.children.indexOf(n),1);n.parentNode=null;}};
    n.setAttribute=(k,v)=>{n.attributes[k]=String(v);};n.getAttribute=k=>n.attributes[k];
    n.addEventListener=()=>{};
    n.querySelectorAll=sel=>{const cls=sel.replace(/^\./,'').split('[')[0],out=[];
      const walk=x=>{for(const c of x.children||[]){if(c.className && c.className.split(/\s+/).includes(cls))out.push(c);walk(c);}};walk(n);return out;};
    return n;}
  const host=node('div');host.ownerDocument=doc;return {doc,host};
}

test('the bodies: a list never asks for a program, a selection asks refresh false, Refresh true; no argv, model or path',async()=>{
  const boom=load(),t=deferred(),m=boom.createModel({transport:t.transport,clock:()=>1800000000000});
  m.loadList();m.setAll(true);m.select('[ap:ABC123]');m.select('[ap:ABC123]',{refresh:true});m.loadList({refresh:true});
  assert.deepEqual(t.asked.map(a=>JSON.parse(JSON.stringify(a.body))),[
    {schemaVersion:1,mode:'list',since:'48h',all:false,refresh:false},{schemaVersion:1,mode:'list',since:'48h',all:true,refresh:false},
    {schemaVersion:1,mode:'program',handle:'[ap:ABC123]',refresh:false},{schemaVersion:1,mode:'program',handle:'[ap:ABC123]',refresh:true},
    {schemaVersion:1,mode:'list',since:'48h',all:true,refresh:true}]);
});

test('the four groups and their glyphs: Running ▶, Needs you ✋, Paused ⏸, Finished ✓; the paused count only when counts.paused',async()=>{
  const boom=load(),t=deferred(),{host}=domHost(),ui=boom.mount(host,{transport:t.transport,clock:()=>1800000000000});
  ui.model.loadList();await flush();
  t.answer(0,200,env('listPaused'));await flush();
  assert.deepEqual(ui.element.querySelectorAll('.boom-group').map(g=>g.dataset.group),['running','needs_you','paused','finished']);
  assert.deepEqual(ui.element.querySelectorAll('.boom-group-head').map(h=>h.textContent),
    ['▶ Running · 1','✋ Needs you · 1','⏸ Paused · 1','✓ Finished · 1']);
  const paused=ui.element.querySelectorAll('.boom-row').find(r=>r.dataset.handle==='[ap:PAUS01]');
  assert.equal(paused.querySelectorAll('.boom-glyph')[0].textContent,'⏸','the paused row wears the state\'s glyph');
  assert.match(paused.querySelectorAll('.boom-row-meta')[0].textContent,/^\[ap:PAUS01\] · paused since Dec 5 · C-003 idle/,'its reason is the pause\'s, not an invented state');
  assert.equal(ui.element.querySelectorAll('.boom-counts')[0].textContent,'▶ 1 running✋ 1 need you⏸ 1 paused✓ 1 finished1 jobs (0 running)');
  ui.model.loadList();await flush();
  t.answer(1,200,env('list',{asOf:1800000090000}));await flush();
  assert.equal(ui.element.querySelectorAll('.boom-counts')[0].textContent,'▶ 1 running✋ 1 need you✓ 1 finished2 jobs (1 running)','no paused count when the envelope has none');
  assert.equal(ui.element.querySelectorAll('.boom-group').some(g=>g.dataset.group==='paused'),false);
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
  const message='oc.sh view --json gave no output (exit 2): boom';
  m.select('[ap:ABC123]',{refresh:true});t.answer(1,502,{schemaVersion:1,mode:'program',status:'error',ok:false,message,
    error:{code:'error',severity:'error',message,details:{}},servedAt:1,cacheHit:false});await flush();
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

test('structured HTTP failures show the message in every read slot and the mounted error, without changing the reply',async()=>{
  const cases=[
    [400,'error','a Boom program handle is [ap:CORE]'],
    [409,'error','Two accounts match.'],
    [502,'error','oc.sh view --json gave no output (exit 2): view: error: unrecognized arguments: --json'],
    [503,'boom_not_migrated','The cutover stamp is gone.'],
  ];
  for(const [status,code,message] of cases){
    const data={schemaVersion:1,status:'error',ok:false,message,error:{code,severity:'error',message,details:{source:'fixture'}}};
    const before=JSON.stringify(data),boom=load(),{host}=domHost(),ui=boom.mount(host,{transport:async()=>({status,data})}),m=ui.model;
    assert.equal(await m.loadList(),false);
    assert.equal(m.list().error,message);
    assert.equal(ui.element.querySelectorAll('.boom-error')[0].textContent,'⚠ '+message);
    assert.equal(await m.select('[ap:ABC123]'),false);assert.equal(m.program('[ap:ABC123]').error,message);
    assert.equal(await m.loadQuestions('[ap:ABC123]'),false);assert.equal(m.questions('[ap:ABC123]').error,message);
    assert.equal(await m.chooseAnswer('[ap:ABC123]','run-1'),false);assert.equal(m.answer('[ap:ABC123]','run-1').error,message);
    assert.equal(await m.loadCast('[ap:ABC123]'),false);assert.equal(m.cast('[ap:ABC123]').error,message);
    assert.equal(JSON.stringify(data),before,'presentation leaves the message, code and details untouched');
  }
});

test('structured HTTP error text uses a nonblank message before its code and never stringifies an object',async()=>{
  const cases=[
    [{code:'boom_not_migrated',message:'  The cutover stamp is gone.  '},'The cutover stamp is gone.'],
    [{code:'boom_not_migrated',message:' \n '},'boom_not_migrated'],
    [{code:'store_unavailable'},'store_unavailable'],
    [{code:{bad:'code'},message:{bad:'message'}},'HTTP 503'],
    [{code:' ',message:''},'HTTP 503'],
  ];
  for(const [error,expected] of cases){
    const m=load().createModel({transport:async()=>({status:503,data:{ok:false,error}})});
    await m.loadList();assert.equal(m.list().error,expected);
  }
});

test('structured HTTP failures retain their message when a command is unconfirmed or an operation poll fails',async()=>{
  const message='The cutover stamp is gone.',data={schemaVersion:1,status:'error',ok:false,message,
    error:{code:'boom_not_migrated',severity:'error',message,details:{}}};
  const m=load().createModel({transport:async()=>({status:503,data})});
  await assert.rejects(m.command('[ap:ABC123]','ask',{question:'Why?',operationId:'op-refused'}),{message});
  assert.equal(m.state.operations.get('op-refused').state,'unconfirmed');
  assert.equal(m.state.operations.get('op-refused').error,message);
  const polling=load().createModel({transport:async body=>body.mode==='ask'
    ? {status:202,data:{operationId:body.operationId,state:'running'}} : {status:503,data}});
  const op=await polling.command('[ap:ABC123]','ask',{question:'Why?',operationId:'op-poll'});
  await polling.pollOperation(op);assert.equal(op.state,'running');assert.equal(op.error,message);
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

// The HTTP serializer wraps non-empty partial errors too, even though the reply is usable HTTP 200 data.
for (const [reason, sourceStatus, message] of [
  ['missing-source', {opencode: 'ok', claude: 'unavailable'}, 'Core observation incomplete: claude unavailable'],
  ['history-errors', {opencode: 'ok', claude: 'ok'}, 'Some Conductor history or handoff evidence is unavailable'],
]) {
  for (const mode of ['list', 'program']) {
    test('mounted partial qualification shows the structured ' + reason + ' warning in the ' + mode + ' pane', async () => {
      const data = env(mode === 'list' ? 'listPartial' : reason === 'history-errors' ? 'programUnavailable' : 'programReady',
        {mode, status: 'partial', sourceStatus, ok: false, message,
          error: {code: 'partial', severity: 'error', message, details: {}}});
      const before = JSON.stringify(data), boom = load(), {host} = domHost();
      const ui = boom.mount(host, {transport: async body => body.mode === 'questions'
        ? {status: 200, data: {schemaVersion: 1, status: 'ok', questions: []}} : {status: 200, data},
        clock: () => 1800000060000});
      if (mode === 'list') assert.equal(await ui.model.loadList(), true);
      else await ui.select('[ap:ABC123]');
      const pane = ui.element.querySelectorAll(mode === 'list' ? '.boom-list' : '.boom-detail')[0];
      const warnings = pane.querySelectorAll('.boom-warn').map(n => n.textContent);
      assert.ok(warnings.includes('⚠ ' + message), 'the real warning must survive qualification: ' + JSON.stringify(warnings));
      assert.equal(warnings.includes('⚠ [object Object]'), false);
      assert.ok(warnings.some(text => text.startsWith('⚠ Partial view')), 'the coverage qualification stays visible');
      assert.equal(pane.querySelectorAll('.boom-error').length, 0, 'HTTP 200 partial data is not a failed read');
      const slot = mode === 'list' ? ui.model.list() : ui.model.program('[ap:ABC123]');
      assert.equal(slot.payload, data);
      assert.equal(slot.error, null);
      assert.equal(JSON.stringify(data), before, 'qualification leaves every payload field untouched');
    });
  }
}

test('mounted partial qualification trims legacy strings, prefers message then code, and omits only empty error text', async () => {
  const cases = [
    [{code: '  partial_code  ', severity: 'error', details: {}}, 'partial_code'],
    [{code: 'partial_code', message: '  Real partial warning. \n'}, 'Real partial warning.'],
    [{code: ' partial_code ', message: ' \n '}, 'partial_code'],
    [{code: ' partial_code ', message: {bad: 'message'}}, 'partial_code'],
    ['  Legacy partial warning. \n', 'Legacy partial warning.'],
    [{code: ' \n ', message: ' \t '}, ''],
    [{code: {bad: 'code'}, message: {bad: 'message'}}, ''],
    [{}, ''], [null, ''], [' \n ', ''],
  ];
  for (const mode of ['list', 'program']) for (const [error, expected] of cases) {
    const data = env('minimal', {mode, status: 'partial', error});
    const before = JSON.stringify(data), boom = load(), {host} = domHost();
    const ui = boom.mount(host, {transport: async body => body.mode === 'questions'
      ? {status: 200, data: {schemaVersion: 1, status: 'ok', questions: []}} : {status: 200, data},
      clock: () => 1800000000000});
    if (mode === 'list') assert.equal(await ui.model.loadList(), true);
    else await ui.select('[ap:ABC123]');
    const pane = ui.element.querySelectorAll(mode === 'list' ? '.boom-list' : '.boom-detail')[0];
    assert.deepEqual(pane.querySelectorAll('.boom-warn').map(n => n.textContent),
      ['⚠ Partial view.', ...(expected ? ['⚠ ' + expected] : [])], mode + ': ' + JSON.stringify(error));
    assert.equal(JSON.stringify(data), before, 'neither extraction nor qualification changes the payload');
  }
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

test('question history and exact answers have their own slots, and never replace the standing account',async()=>{
  const boom=load(),t=deferred(),m=boom.createModel({transport:t.transport});
  m.select('[ap:ABC123]');t.answer(0,200,env('programReady'));await flush();
  m.loadQuestions('[ap:ABC123]');
  t.answer(1,200,{schemaVersion:1,status:'ok',questions:[{runId:'run-1',question:'Why?',answeredAt:1800000000}]});await flush();
  m.chooseAnswer('[ap:ABC123]','run-1');
  t.answer(2,200,{schemaVersion:1,status:'ok',record:{runId:'run-1',answer:'Every stored line\n😀'}});await flush();
  assert.equal(m.choice('[ap:ABC123]'),'run-1');
  assert.equal(m.answer('[ap:ABC123]','run-1').payload.record.answer,'Every stored line\n😀');
  assert.equal(m.program('[ap:ABC123]').payload.entries[0].detail.summary.text,EReady());
  function EReady(){return ENVELOPES.programReady.entries[0].detail.summary.text;}
  assert.deepEqual(t.asked.slice(1).map(a=>JSON.parse(JSON.stringify(a.body))),[
    {schemaVersion:1,mode:'questions',handle:'[ap:ABC123]'},
    {schemaVersion:1,mode:'answer',handle:'[ap:ABC123]',run:'run-1'}]);
});

test('asynchronous ask observes one operation id, updates the list and respects a later question choice',async()=>{
  const calls=[],row={runId:'new-answer',question:'My question',answeredAt:1800000000};
  const m=load().createModel({transport:async body=>{
    calls.push(JSON.parse(JSON.stringify(body)));
    if(body.mode==='ask')return {status:202,data:{operationId:body.operationId,state:'running'}};
    if(body.mode==='operation')return {status:200,data:{state:'done',result:{code:200,data:env('programReady')}}};
    if(body.mode==='questions')return {status:200,data:{schemaVersion:1,status:'ok',questions:[row]}};
    if(body.mode==='answer')return {status:200,data:{schemaVersion:1,status:'ok',record:{answer:'Stored answer'}}};
    return {status:200,data:env('programReady')};
  }});
  await m.select('[ap:ABC123]');
  const op=await m.command('[ap:ABC123]','ask',{question:'My question',operationId:'operation-1'});
  await m.chooseAnswer('[ap:ABC123]','old-answer');
  await m.pollOperation(op);
  assert.equal(m.choice('[ap:ABC123]'),'old-answer');
  assert.equal(m.questions('[ap:ABC123]').payload.questions[0].runId,'new-answer');
  assert.equal(calls.filter(body=>body.mode==='ask').length,1);
  assert.deepEqual(calls.find(body=>body.mode==='operation'),{schemaVersion:1,mode:'operation',handle:'[ap:ABC123]',operationId:'operation-1'});
  assert.equal(op.state,'done');
});

test('a failed operation is not reported as a completed answer even when the child returned a stand-in',async()=>{
  const m=load().createModel({transport:async body=>body.mode==='ask'
    ? {status:202,data:{operationId:'op-fail',state:'running'}}
    : {status:200,data:{state:'done',result:{code:502,data:{error:'Gatherer failed'}}}}});
  const op=await m.command('[ap:ABC123]','ask',{question:'Why?',operationId:'op-fail'});
  await m.pollOperation(op);
  assert.equal(op.state,'failed');assert.equal(op.error,'Gatherer failed');
});

test('a cast question carries its agents only when chosen, and the cast list has its own slot',async()=>{
  const bodies=[];
  const m=load().createModel({transport:async body=>{bodies.push(JSON.parse(JSON.stringify(body)));
    if(body.mode==='cast')return {status:200,data:{schemaVersion:1,status:'ok',handle:body.handle,companyFacing:false,
      entries:[{agent:'quick-alpha-xhigh',model:'anthropic/claude-opus-5-5',level:'high',nonChinese:true}],defaults:{}}};
    return {status:202,data:{operationId:body.operationId,state:'running'}};}});
  await m.loadCast('[ap:ABC123]');
  assert.ok(m.cast('[ap:ABC123]').payload?.entries?.length===1,'cast payload');
  await m.command('[ap:ABC123]','ask',{question:'Same words',operationId:'op-a'});
  await m.command('[ap:ABC123]','ask',{question:'Same words',operationId:'op-b',
    answerAgent:'quick-alpha-xhigh',researchAgent:'quick-grok-xhigh'});
  assert.deepEqual(bodies[1],{schemaVersion:1,mode:'ask',handle:'[ap:ABC123]',operationId:'op-a',question:'Same words'});
  assert.deepEqual(bodies[2],{schemaVersion:1,mode:'ask',handle:'[ap:ABC123]',operationId:'op-b',question:'Same words',
    answerAgent:'quick-alpha-xhigh',researchAgent:'quick-grok-xhigh'});
});

// A mounted detail pane whose program payload carries one summary: enough for the standing-account block.
async function summaryHost(summary) {
  const boom = load(), {host} = domHost(), transport = async body => {
    if (body.mode === 'list') return {status: 200, data: env('list')};
    if (body.mode === 'questions') return {status: 200, data: {schemaVersion: 1, status: 'ok', questions: []}};
    return {status: 200, data: {schemaVersion: 1, mode: 'program', status: 'ok', asOf: 1800000000000,
      entries: [{handle: '[ap:ABC123]', title: 'Example', detail: {summary}}]}};
  };
  const ui = boom.mount(host, {transport, clock: () => 1800000000000});
  ui.model.loadList(); await flush();
  await ui.select('[ap:ABC123]'); await flush();
  return ui;
}

test('a failed build names its stage and typed error code; an unknown stage falls back to the generic line', async () => {
  const cases = [['gatherer', 'Gatherer failed'], ['writer', 'Writer failed'], ['publication', 'Publication failed'],
    ['owner', 'Background owner stopped'], ['render', 'Render failed'], ['mystery', 'Account build failed']];
  for (const [failedStage, label] of cases) {
    const ui = await summaryHost({status: 'ready', text: 'The earlier account.', at: 1799999700000, cached: true,
      update: {runId: 'run-1', state: 'failed', failedStage, errorCode: 'opencode_http_502',
        error: 'The writer refused the text.'},
      retryEligibility: {automaticEligible: false, retryEligibleAt: 1800003600000, failedCooldownActive: true,
        explicitRefreshAllowed: true}});
    const said = ui.element.querySelectorAll('.boom-error').map(n => n.textContent).join('\n');
    assert.match(said, new RegExp(label.split(' ').join('\\s+')), failedStage);
    assert.match(said, /opencode_http_502/, failedStage);
    assert.match(said, /The writer refused the text\./, failedStage);
    assert.match(said, /This is the earlier account\./, failedStage);
  }
});

test('the cooldown copy separates automatic Fetch the latest from immediately eligible Run a new standing account', async () => {
  const ui = await summaryHost({status: 'ready', text: 'The earlier account.', at: 1799999700000, cached: true,
    update: {runId: 'run-1', state: 'failed', failedStage: 'writer', errorCode: 'opencode_http_502'},
    retryEligibility: {automaticEligible: false, retryEligibleAt: 1800003600000, failedCooldownActive: true,
      explicitRefreshAllowed: true}});
  const notes = ui.element.querySelectorAll('.boom-note').map(n => n.textContent).join('\n');
  assert.match(notes, /Fetch the latest waits for its failed-build cooldown until/);
  assert.match(notes, /Run a new standing account is available immediately/);
  const items = ui.element.querySelectorAll('.boom-menu-item');
  const fetch = items.find(n => n.dataset.boomAct === 'fetch-program');
  const rebuild = items.find(n => n.dataset.boomAct === 'rebuild-program');
  assert.match(fetch.title, /cooldown/, 'Fetch the latest honours the cooldown');
  assert.match(rebuild.title, /immediately/, 'Run a new standing account bypasses it');
});

test('structured owed.items filter strictly to state === open of any owner and format labels via opcAppMetadata', async () => {
  const customMeta = {
    note_parts: {labels: {dan: 'Dan (custom)'}},
    standing_agents: [{id: 'allocator', name: 'Allocator (custom)'}],
    stamp_rows: {roles: [{seat_role_id: 'manager', display_label: 'Manager (custom)'}, {seat_role_id: 'conductor', display_label: 'Conductor (custom)'}]},
  };
  const win = {console, setTimeout, clearTimeout, Promise, JSON, Number, Math, Date, Object, String, Array, RegExp, Error, Map, Set,
    opcAppMetadata: {get: () => customMeta, ...customMeta}};
  win.globalThis = win;
  vm.createContext(win); vm.runInContext(source, win);
  const boom = win.opcBoom;
  const payload = env('programReady');
  payload.entries[0].owed = [
    {owed_id: 'o1', state: 'open', owners: ['manager'], text: 'Follow up with Desk', action_kind: 'action'},
    {owed_id: 'o2', state: 'done', owners: ['dan'], text: 'Already closed item', action_kind: 'action'},
  ];
  payload.entries[0].card.owed.items = [
    {owed_id: 'o1', state: 'open', owners: ['manager'], text: 'Follow up with Desk', action_kind: 'action'},
    {owed_id: 'o2', state: 'done', owners: ['dan'], text: 'Already closed item', action_kind: 'action'},
    {owed_id: 'o3', state: 'withdrawn', owners: ['conductor'], text: 'Withdrawn item', action_kind: 'action'},
    {owed_id: 'o4', state: 'open', owners: ['dan', 'allocator'], text: 'Approve quota split', action_kind: 'decision'},
  ];
  const {host} = domHost();
  const ui = boom.mount(host, {transport: async () => ({status: 200, data: payload}), clock: () => 1800000000000});
  await ui.select('[ap:ABC123]'); await flush();
  const listItems = ui.element.querySelectorAll('.boom-owed-list')[0].children.map(c => c.textContent);
  assert.deepEqual(listItems, [
    'Manager (custom): Follow up with Desk',
    'Dan (custom) + Allocator (custom): Approve quota split',
  ]);
});
