// ⚖️ The Desk's decisions (static/desk-history.js), its DOM-free parts in a VM: what each ruling rests on by level,
// which grill note matches which rests_on entry, the filters, the exact requests, which reply wins when replies come
// late, what a failure keeps, the wider window shown while a narrower one is read, and the filters kept on the device.
// desk-history.html runs the same file in real Chrome, alone and in View's actual sheet, on the phone and the desktop.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/desk-history.js'),'utf8');
const FIXTURE=JSON.parse(fs.readFileSync(path.join(__dirname,'fixtures/desk/history.json'),'utf8'));
const NOW=1800000000000;  // 2027-01-15 08:00 UTC, the fixture's reading
const copy=v=>JSON.parse(JSON.stringify(v));
const byId=id=>copy(FIXTURE.rulings.find(r=>r.id===id));
const flush=()=>new Promise(r=>setTimeout(r,0));
const SPAN={'1h':3600e3,'6h':6*3600e3,'24h':86400e3,'7d':7*86400e3,all:Infinity};
// What the server answers for a window: the fixture's rulings written within it (the CLI's own cut), newest first.
const payload=(since,change={})=>({...copy(FIXTURE),since,rulings:FIXTURE.rulings.filter(r=>SPAN[since]===Infinity||Date.parse(r.written.at)>=NOW-SPAN[since]).map(copy),...change});

function load(){const win={console,setTimeout,clearTimeout,Promise,JSON,Number,Math,Date,Object,String,Array,RegExp,Error,Map,Set,Infinity};win.globalThis=win;
  require('./_app_metadata_fixture.cjs').inject(win);
  vm.createContext(win);vm.runInContext(source,win);return win.opcDeskHistory;}
function deferred(){const asked=[];const transport=body=>new Promise(resolve=>asked.push({body,resolve}));
  return {asked,transport,answer:(i,status,data)=>asked[i].resolve({status,data})};}

test('what a ruling rests on, by level: L1 counted at its effective level, facts apart, the climb counted as L1',()=>{
  const d=load();
  const settled=d.levelSummary(byId('DR-20270115-004'));
  assert.deepEqual(copy(settled),{levels:{1:3},facts:2,quoted:3,kind:'dan',top:1},'three of Dan\'s own words and two facts, as rests_on says');
  const card=d.levelSummary(byId('DR-20270115-002'));
  assert.deepEqual(copy(card.levels),{1:1,2:1},'a program record found in Dan\'s words counts as L1; the Manager\'s page as L2');
  assert.equal(card.kind,'dan');
  const claim=d.levelSummary(byId('DR-20270114-005'));
  assert.deepEqual(copy(claim),{levels:{4:1},facts:0,quoted:1,kind:'lower',top:4},'a claim only: quoted words below L1');
  assert.equal(d.levelSummary(byId('DR-20270115-003')).kind,'facts','a fact pointer only');
  assert.deepEqual(copy(d.levelSummary(byId('DR-20270115-001'))),{levels:{},facts:0,quoted:0,kind:'none',top:null},'no such data: nothing level-related');
  const fromNotes=byId('DR-20270112-001');delete fromNotes.rests_on;
  assert.deepEqual(copy(d.levelSummary(fromNotes).levels),{1:1},'without rests_on, the load-bearing quoted notes say it');
});

test('each grill note finds its own rests_on entry (two notes quoting one turn take one each; a climbed citation matches its source)',()=>{
  const d=load(),rows=d.evidence(byId('DR-20270115-004'));
  assert.deepEqual(copy(rows.map(r=>[r.note?.n??null,r.level,r.rs?.ref??null])),[
    [1,null,'fact:oc.sh usage'],[2,1,'h:claude:cc-fixture-aaaa#11111111-2222-3333-4444-555555555555¶3'],[3,1,'h:claude:cc-fixture-aaaa#11111111-2222-3333-4444-555555555555¶3'],
    [4,1,'h:claude:cc-fixture-bbbb#66666666-7777-8888-9999-000000000000¶1'],[5,1,null],[6,null,'fact:[ap:RUL001] Rulings 8 and 9'],[7,null,null]]);
  assert.notEqual(rows[1].rs,rows[2].rs,'the two notes on one turn each take their own entry');
  const climbed=d.evidence(byId('DR-20270115-002'))[1];
  assert.equal(climbed.level,1);assert.equal(climbed.rs.level,3,'the source\'s own level is kept beside the level it climbed to');
  const orphan=byId('DR-20270112-001');orphan.notes=[];
  assert.deepEqual(copy(d.evidence(orphan).map(r=>[r.note,r.level])),[[null,null],[null,1]],'an entry no note names is still listed');
});

test('the filters: outcomes (none = all), state, program, evidence level and words; skip leaves one filter out for its counts',()=>{
  const d=load(),all=FIXTURE.rulings,ids=f=>copy(all.filter(r=>d.matches(r,{outcomes:[],state:'',program:'',evidence:'any',text:'',...f})).map(r=>r.id));
  assert.equal(ids({}).length,7);
  assert.deepEqual(ids({outcomes:['parked','returned']}),['DR-20270115-003','DR-20270115-001','DR-20270112-001']);
  assert.deepEqual(ids({state:'overruled'}),['DR-20270114-005']);
  assert.deepEqual(ids({program:'none'}),['DR-20270101-001']);
  assert.deepEqual(ids({evidence:'l1'}),['DR-20270115-004','DR-20270115-002','DR-20270112-001','DR-20270101-001']);
  assert.deepEqual(ids({evidence:'lower'}),['DR-20270114-005']);
  assert.deepEqual(ids({evidence:'none'}),['DR-20270115-003','DR-20270115-001']);
  assert.deepEqual(ids({text:'GPT sol'}),['DR-20270115-004'],'every word, anywhere in the ruling or its notes, case apart');
  assert.deepEqual(ids({text:'cheaper seat'}),['DR-20270114-005']);
  assert.equal(d.matches(byId('DR-20270115-003'),{outcomes:['settled'],state:'',program:'',evidence:'any',text:''},'outcome'),true,'skip: the outcome filter left out');
});

test('the Desk\'s own call and a pass-up: two more outcomes on the same mechanism, filtered and labelled like the rest',()=>{
  const d=load();
  assert.deepEqual(copy(d.OUTCOMES.map(([outcome,label,what])=>[outcome,label])),[['settled','Settled'],['going-ahead','Going ahead'],['decided','Decided'],
    ['to-dan','Card for Dan'],['to-manager','To the Manager'],['parked','Parked'],['returned','Returned']],'the server\'s order, natural labels');
  assert.ok(d.OUTCOMES.every(([,,what])=>typeof what==='string'&&what.length>10),'each chip says what the outcome is');
  const f=extra=>({outcomes:[],state:'',program:'',evidence:'any',text:'',...extra});
  const decided={...byId('DR-20270115-003'),id:'DR-20270116-001',outcome:'decided'};
  const passed={...byId('DR-20270115-002'),id:'DR-20270116-002',outcome:'to-manager'};
  assert.equal(d.matches(decided,f({outcomes:['decided']})),true);
  assert.equal(d.matches(decided,f({outcomes:['to-manager']})),false);
  assert.equal(d.matches(passed,f({outcomes:['to-manager']})),true);
  assert.equal(d.matches(passed,f({outcomes:['decided','to-manager']})),true,'either chip, both outcomes');
  assert.equal(d.matches(decided,f({})),true,'none pressed: every outcome, the two included');
  assert.deepEqual(copy(d.OUTCOMES.map(([outcome])=>outcome)).filter(outcome=>['decided','to-manager'].includes(outcome)),['decided','to-manager']);
});

test('the requests: the window only, refresh only from ↻; a window change asks its own window; no path, flag or command',async()=>{
  const d=load(),t=deferred(),m=d.createModel({transport:t.transport,clock:()=>NOW});
  m.load();m.load({refresh:true});m.set({since:'7d'});m.set({outcomes:['settled']});m.set({since:'all'});
  assert.deepEqual(t.asked.map(a=>copy(a.body)),[{since:'6h',refresh:false},{since:'6h',refresh:true},{since:'7d',refresh:false},{since:'all',refresh:false}],
    'a filter that is not the window asks nothing');
});

test('a reply never moves a window back in time; a failure keeps the last good reading and its error until the next success',async()=>{
  const d=load(),t=deferred(),m=d.createModel({transport:t.transport,clock:()=>NOW});
  m.load({since:'24h'});m.load({since:'24h',refresh:true});
  t.answer(1,200,payload('24h',{readAt:NOW+2000}));await flush();
  t.answer(0,200,payload('24h',{readAt:NOW+1000}));await flush();
  const s=m.slot('24h');
  assert.equal(s.payload.readAt,NOW+2000,'the late older reading is dropped');assert.equal(s.pending,0);assert.equal(s.error,null);
  const held=s.payload;
  m.load({since:'24h',refresh:true});t.answer(2,502,{schemaVersion:1,ok:false,error:'oc.sh desk history --json gave no output (exit 1)'});await flush();
  assert.equal(s.payload,held);assert.equal(s.error,'oc.sh desk history --json gave no output (exit 1)');
  m.load({since:'24h'});t.answer(3,404,null);await flush();
  assert.match(s.error,/pane server restarted once/);
  m.load({since:'24h'});t.answer(4,200,payload('24h',{readAt:NOW+3000}));await flush();
  assert.equal(s.error,null);assert.equal(s.payload.readAt,NOW+3000);
  m.load({since:'24h'});t.answer(5,200,{schemaVersion:1,ok:true,rulings:'not a list'});await flush();
  assert.equal(s.payload.readAt,NOW+3000,'an unusable 200 is an error, never a reading');assert.match(s.error,/^HTTP 200/);
});

test('a narrower window shows at once from a wider reading, cut to its span; its own reading then takes over',async()=>{
  const d=load(),t=deferred(),m=d.createModel({transport:t.transport,clock:()=>NOW});
  m.set({since:'all'});t.answer(0,200,payload('all'));await flush();
  m.set({since:'6h'});
  let view=m.shown();
  assert.equal(view.source.since,'all');assert.deepEqual(copy(view.rulings.map(r=>r.id)),['DR-20270115-004','DR-20270115-003'],'the last six hours of the All reading');
  t.answer(1,200,payload('6h',{readAt:NOW+5000}));await flush();
  view=m.shown();assert.equal(view.source.since,'6h');assert.equal(view.source.payload.readAt,NOW+5000);
  m.set({since:'1h'});view=m.shown();
  assert.equal(view.source.since,'6h','the narrowest wider window held');assert.deepEqual(copy(view.rulings.map(r=>r.id)),['DR-20270115-004']);
  const fresh=d.createModel({transport:t.transport,clock:()=>NOW});fresh.set({since:'7d'});
  assert.equal(fresh.shown().source,null,'nothing wider held: nothing shown yet');
  // The server's clock ages it: servedAt moves now.
  m.set({since:'24h'});t.answer(t.asked.length-1,200,payload('24h',{servedAt:NOW+3600e3}));await flush();
  assert.equal(m.now(),NOW+3600e3);
});

test('the filters are kept on this device (a damaged store, unknown values and a missing store give the defaults)',()=>{  const d=load(),mem=new Map(),storage={getItem:k=>mem.get(k)??null,setItem:(k,v)=>mem.set(k,v)};
  const m=d.createModel({transport:()=>new Promise(()=>{}),clock:()=>NOW,storage});
  m.set({outcomes:['to-dan','parked'],state:'active',program:'[ap:ABC123]',evidence:'l1',text:'seat'});m.set({since:'7d'});
  const again=d.createModel({transport:()=>new Promise(()=>{}),clock:()=>NOW,storage});
  assert.deepEqual(copy(again.filters),{since:'6h',outcomes:['to-dan','parked'],state:'active',program:'[ap:ABC123]',evidence:'l1',text:'seat',sentToYou:false});
  again.clear();assert.deepEqual(copy(again.filters),{since:'6h',outcomes:[],state:'',program:'',evidence:'any',text:'',sentToYou:false},'Clear keeps the current window; a new model starts on six hours');
  mem.set('pane_desk_history_v1','{"since":"1y","outcomes":["maybe","settled"],"evidence":"L9"');
  assert.equal(d.createModel({storage}).filters.since,'6h','a damaged store: the defaults');
  mem.set('pane_desk_history_v1','{"since":"1y","outcomes":["maybe","settled"],"evidence":"L9"}');
  const odd=d.createModel({storage});assert.equal(odd.filters.since,'6h');assert.deepEqual(copy(odd.filters.outcomes),['settled']);assert.equal(odd.filters.evidence,'any');
  assert.equal(d.createModel({}).filters.since,'6h');
});

test('a direct ruling link reads only its id, clears incompatible filters and retains only its own last-good reading',async()=>{
  const d=load(),t=deferred(),mem=new Map(),storage={getItem:k=>mem.get(k)??null,setItem:(k,v)=>mem.set(k,v)};
  const m=d.createModel({transport:t.transport,clock:()=>NOW,storage});
  assert.equal(d.rulingId('dr-20270115-004'),'DR-20270115-004','a ruling id in any case');
  assert.equal(d.rulingId('DR-20271231-1000'),'DR-20271231-1000','the allocator\'s fourth digit: the parser\'s one-or-more grammar, not exactly three');
  assert.equal(d.rulingId('DR-2027011-004'),'','not a ruling id');
  assert.equal(d.rulingId('[ap:ABC123]'),'','a handle, not a ruling');
  assert.equal(d.rulingId('DR-20270115-0044-9'),'','nothing else is one');
  m.set({since:'7d',outcomes:['settled'],state:'active',program:'[ap:ABC123]',evidence:'l1',text:'seat'});
  assert.deepEqual(copy(t.asked.map(a=>copy(a.body))),[{since:'7d',refresh:false}],'the held filters, one read');
  const first=m.reveal('DR-20270115-002');
  assert.deepEqual(copy(t.asked.at(-1).body),{id:'DR-20270115-002',refresh:false},'read only the selected ruling');
  t.answer(1,200,payload('all'));
  assert.deepEqual(copy(await first),{id:'DR-20270115-002',good:true,found:true});
  assert.deepEqual(copy(m.filters),{since:'one',outcomes:[],state:'',program:'',evidence:'any',text:'',sentToYou:false},'every filter that could hide it is cleared; One is selected');
  assert.deepEqual(JSON.parse(mem.get('pane_desk_history_v1')),copy(m.filters),'what this device keeps is the cleared set');
  const again=m.reveal('DR-20270115-004');
  assert.deepEqual(copy(t.asked.at(-1).body),{id:'DR-20270115-004',refresh:false},'a different ruling has its own read');
  t.answer(2,200,payload('all'));
  assert.deepEqual(copy(await again),{id:'DR-20270115-004',good:true,found:true});
  const miss=m.reveal('dr-20991231-999');
  assert.deepEqual(copy(t.asked.at(-1).body),{id:'DR-20991231-999',refresh:false},'a missing ruling never reads All');
  t.answer(3,200,payload('all'));
  assert.deepEqual(copy(await miss),{id:'DR-20991231-999',good:true,found:false},'a successful read that lacks it');
  const held=m.slot('one','DR-20270115-004').payload;
  const failed=m.reveal('DR-20270115-004');
  assert.deepEqual(copy(t.asked.at(-1).body),{id:'DR-20270115-004',refresh:false});
  t.answer(4,502,{schemaVersion:1,since:'all',ok:false,error:'oc.sh desk history --json gave no output (exit 1)'});
  assert.deepEqual(copy(await failed),{id:'DR-20270115-004',good:false,found:true},'a failed read keeps the held records and still finds it');
  assert.equal(m.slot('one').payload,held);assert.match(m.slot('one').error,/gave no output/);
  const fourDigit=m.reveal('dr-20271231-1000');
  assert.deepEqual(copy(t.asked.at(-1).body),{id:'DR-20271231-1000',refresh:false},'a fourth-digit id is read on its own');
  t.answer(5,200,payload('all'));
  assert.deepEqual(copy(await fourDigit),{id:'DR-20271231-1000',good:true,found:false},'not in the reading, reported as such');
  assert.deepEqual(copy(await m.reveal('not an id')),{id:'',good:false,found:false},'no ruling id: nothing read, nothing asked');
  assert.equal(t.asked.length,6);
});

test('the history only reads; the one write is the fixed report action',async()=>{
  const d=load(),calls=[],win={fetch:async(url,init={})=>{
    calls.push({url,method:init.method||'GET',headers:init.headers,body:init.body===undefined?undefined:JSON.parse(init.body)});
    return {status:200,json:async()=>url==='/api/desk/explain'
      ? {schemaVersion:1,results:[{id:'DR-20270115-004',result:'started',reason:null}],reason:null}
      : payload('all')};
  }};
  const m=d.createModel({transport:d.fetchTransport(win),clock:()=>NOW});
  await m.load();await m.load({refresh:true});await m.set({since:'7d'});await m.set({since:'all'});
  const before=calls.length;
  await m.set({outcomes:['settled']});m.clear();
  assert.equal(calls.length,before,'filter-only changes add no request');
  await m.reveal('dr-20270115-002');
  await d.explainTransport(win)({id:' dr-20270115-004 '});
  const history=calls.filter(call=>call.method==='GET'),writes=calls.filter(call=>call.method!=='GET');
  assert.equal(history.length,5);
  for(const call of history){
    assert.ok(call.url.startsWith('/api/desk/history?'));
    const url=new URL(call.url,'http://fixture.invalid');
    assert.ok([...url.searchParams.keys()].every(key=>['since','id','refresh'].includes(key)));
    assert.equal(call.body,undefined);
  }
  assert.equal(writes.length,1);
  assert.equal(writes[0].method,'POST');assert.equal(writes[0].url,'/api/desk/explain');
  assert.equal(writes[0].headers['Content-Type'],'application/json');
  assert.deepEqual(writes[0].body,{schemaVersion:1,id:'DR-20270115-004'});
  for(const call of calls){
    assert.ok(['GET','POST'].includes(call.method),'no PUT, PATCH or DELETE');
    assert.ok(call.method!=='POST'||call.url==='/api/desk/explain','no POST to another endpoint');
    assert.ok(call.url.startsWith('/api/desk/history?')||call.url==='/api/desk/explain','no other endpoint');
    assert.doesNotMatch(JSON.stringify({url:call.url,body:call.body}),/\b(close|confirm|wipe|rule|overrule)\b|--again/);
  }
  assert.doesNotMatch(source,/method:\s*['"`](PUT|PATCH|DELETE)['"`]/);
  assert.equal((source.match(/method:\s*['"`]POST['"`]/g)||[]).length,1);
  assert.equal((source.match(/\.fetch\(/g)||[]).length,2,'fetch is confined to the two exercised transports');
  assert.match(source,/\/api\/desk\/history\?since=/);
  assert.doesNotMatch(source,/desk (close|confirm|wipe|rule)\b/,'it only shows the overrule command, for Dan to run');
});

test('sentText renders real D2 message states, M-id, returned_why, not known, recorded disposition, and preserves legacy/to-dan',()=>{
  const d=load();
  assert.equal(typeof d.sentText,'function','sentText pure formatter is exported');
  const legacyDelivered=d.sentText(byId('DR-20270115-004'),NOW);
  assert.match(legacyDelivered,/^sent .+ \(delivered\) → \[ap:ABC123\]$/,'legacy delivered without message_id preserved');
  assert.equal(d.sentText(byId('DR-20270115-002'),NOW),'not sent: a card for Dan');
  assert.equal(d.sentText(byId('DR-20270115-001'),NOW),'not sent');
  assert.equal(
    d.sentText({outcome:'settled',sent:{message_id:16354,state:'passed',at:'2027-01-15T07:31:00Z',to:'ses_abc'}},NOW),
    'sent '+d.clockText(Date.parse('2027-01-15T07:31:00Z'),NOW)+' (passed) M-16354 → ses_abc',
  );
  assert.equal(
    d.sentText({outcome:'settled',sent:{message_id:16355,state:'waiting',to:'ses_abc'}},NOW),
    'sent (waiting) M-16355 → ses_abc',
  );
  assert.equal(
    d.sentText({outcome:'settled',sent:{message_id:16356,state:'returned',returned_why:'session_closed',to:'ses_abc'}},NOW),
    'sent (returned (session_closed)) M-16356 → ses_abc',
  );
  assert.equal(
    d.sentText({outcome:'settled',sent:{message_id:16357,state:'returned',to:'ses_abc'}},NOW),
    'sent (returned) M-16357 → ses_abc',
  );
  assert.equal(
    d.sentText({outcome:'settled',sent:{message_id:99991,key:null,kind:null,to:null,state:'not known'}},NOW),
    'sent (not known) M-99991',
  );
  assert.equal(
    d.sentText({outcome:'settled',deliver:'recorded',found_answer_id:16296},NOW),
    'recorded (existing answer M-16296)',
  );
  assert.equal(
    d.sentText({outcome:'decided',deliver:'recorded',found_answer_id:null},NOW),
    'recorded (no message sent)',
  );
  assert.equal(
    d.sentText({outcome:'to-dan',deliver:'recorded',found_answer_id:null},NOW),
    'not sent: a card for Dan',
  );
});
