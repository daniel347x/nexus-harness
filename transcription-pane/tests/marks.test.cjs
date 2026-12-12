// marks.js (the marks layer's browser client) offline: a VM, a fake /api/marks/round-reads and inert timers. No browser,
// server or Library is touched. Also the rounds engine's read state over that client (seen-latest.js rounds, reads).
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {makeReader,makeClock}=require('./conversation-harness.cjs');
const {getMetadata,inject}=require('./_app_metadata_fixture.cjs');
const marksSource=fs.readFileSync(path.join(__dirname,'../static/marks.js'),'utf8');
const seenSource=fs.readFileSync(path.join(__dirname,'../static/seen-latest.js'),'utf8');
const SESSION='claude:cc-11111111-2222-4333-8444-555555555555',OTHER='opencode:ses_abcdefgh';
const key=(m,s=SESSION)=>'item:'+s+'@'+m;
const plain=value=>JSON.parse(JSON.stringify(value));
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function settle(n=6){for(let i=0;i<n;i++)await tick();}

// A fake server: one shard per session, since fixed; fail/hold switches; every request recorded.
function server({since=100,status=200,sessions=true}={}) {
  const shards=new Map(),requests=[];let revision=0,fail=null,hold=null;
  const doc=session=>({schemaVersion:1,kind:'round-reads',session,since,revision:String(revision),reads:{...(shards.get(session) || {})}});
  async function fetch(url,init={}) {
    const u=new URL(url,'http://pane.test');requests.push({method:init.method || 'GET',url:u.pathname+u.search,body:init.body?JSON.parse(init.body):null});
    if(hold)await hold;
    const reply=(code,data)=>({ok:code<400,status:code,text:async()=>JSON.stringify(data)});
    if(status!==200)return reply(status,{schemaVersion:1,status:'missing',error:'no such route'});
    if(fail)return reply(fail,{schemaVersion:1,status:'read-failure',error:'store write failed'});
    if((init.method || 'GET')==='GET') {
      // of=<item key>, or session=<session key> (a server from before session= answers that 400, as round reads do)
      if(u.searchParams.has('session') && !sessions)return reply(400,{schemaVersion:1,status:'schema',error:'round reads take of=<item key> and an optional rev='});
      const of=u.searchParams.get('of'),session=of?of.slice(5,of.lastIndexOf('@')):u.searchParams.get('session');
      if(u.searchParams.get('rev')===String(revision))return reply(200,{schemaVersion:1,kind:'round-reads',session,revision:String(revision),unchanged:true});
      return reply(200,doc(session));
    }
    const body=JSON.parse(init.body),shard={...(shards.get(body.session) || {})};
    for(const [k,v] of Object.entries(body.set)){if(v===null)delete shard[k];else shard[k]={read:v,at:200};}
    shards.set(body.session,shard);revision++;
    return reply(200,doc(body.session));
  }
  return {fetch,requests,shards,set fail(v){fail=v;},set hold(v){hold=v;},bump(){revision++;}};
}
function load(fake) {
  const listeners={},doc={visibilityState:'visible',body:{append(){}},createElement:()=>({dataset:{},setAttribute(){},hidden:true}),
    addEventListener:(type,fn)=>{listeners[type]=fn;}};
  const timers=[];
  const ctx={fetch:fake.fetch,URLSearchParams,document:doc,console,setTimeout:(fn)=>{timers.push(fn);return timers.length;},clearTimeout(){},
    setInterval:(fn)=>{timers.push(fn);return 1;},Promise,JSON,Object,Map,Set,Date,Number,String,encodeURIComponent};
  // The page's boot loader seam: the server's own marks descriptors (app_metadata.build_metadata), never a mirror here.
  inject(ctx);
  vm.runInNewContext(marksSource,ctx);
  return {marks:ctx.opcMarks,doc,listeners,timers,ctx};
}

test('watch reads the conversation by any of its keys; the default rule, explicit entries and since',async()=>{
  const fake=server({since:100}),{marks}=load(fake),reads=marks.kind('round-reads');
  assert.equal(reads.available,false);
  reads.watch(key('msg_a'));await settle();
  assert.equal(reads.available,true);assert.equal(reads.since(),100);
  assert.equal(fake.requests[0].url,'/api/marks/round-reads?of='+encodeURIComponent(key('msg_a')));
  assert.equal(reads.isRead(key('msg_new'),150),false,'a reply from since on starts unread');
  assert.equal(reads.isRead(key('msg_old'),50),true,'an older reply counts as read');
  assert.equal(reads.isRead(key('msg_none'),undefined),true,'an unknown time counts as read');
  reads.watch(key('msg_b')+'/toolu_1');await settle();
  assert.equal(fake.requests.length,1,'another key of the same conversation reads nothing new');
  assert.equal(marks.kind('round-reads'),reads,'one client per kind');
});

test('set is optimistic, posts the session and one key, adopts the reply; explicit read:false beats an old time',async()=>{
  const fake=server(),{marks}=load(fake),reads=marks.kind('round-reads');let notices=0;
  reads.subscribe(()=>notices++);reads.watch(key('msg_a'));await settle();
  const done=reads.set(key('msg_old'),false);
  assert.equal(reads.isRead(key('msg_old'),50),false,'at once');
  assert.ok(await done);
  assert.deepEqual(fake.requests.at(-1),{method:'POST',url:'/api/marks/round-reads',body:{schemaVersion:1,session:SESSION,set:{[key('msg_old')]:false}}});
  assert.deepEqual(plain(reads.explicit(key('msg_old'))),{read:false,at:200});
  assert.ok(notices>=2);
  assert.equal(await reads.set(key('msg_x',OTHER),true),false,'a key of another conversation is refused');
});

test('a failed write restores the previous value and says so once; writes are serialized in order',async()=>{
  const fake=server(),{marks}=load(fake),reads=marks.kind('round-reads');
  reads.watch(key('msg_a'));await settle();
  await reads.set(key('msg_a'),true);
  fake.fail=502;
  const lost=await reads.set(key('msg_a'),false);
  assert.equal(lost,false);assert.deepEqual(plain(reads.explicit(key('msg_a'))),{read:true,at:200},'rolled back');
  fake.fail=null;
  let release;fake.hold=new Promise(r=>{release=r;});
  const one=reads.set(key('msg_b'),true),two=reads.set(key('msg_b'),false);
  assert.equal(reads.isRead(key('msg_b'),500),false,'the later tap shows at once');
  release();fake.hold=null;
  assert.deepEqual([await one,await two],[true,true]);
  const posts=fake.requests.filter(r=>r.method==='POST').slice(-2).map(r=>r.body.set[key('msg_b')]);
  assert.deepEqual(posts,[true,false],'in the order tapped');
  assert.deepEqual(plain(reads.explicit(key('msg_b'))),{read:false,at:200});
});

test('setMany answers a captured receipt and its legacy Undo adapter splits above 2000 keys',async()=>{
  const fake=server(),{marks}=load(fake),reads=marks.kind('round-reads');
  reads.watch(key('msg_a'));await settle();
  await reads.set(key('msg_a'),false);
  const keys=Array.from({length:2001},(_,i)=>key('msg_'+i));
  const previous=await reads.setMany(Object.fromEntries([...keys,key('msg_a')].map(k=>[k,true])));
  assert.equal(previous.previousValues[key('msg_a')],false);assert.equal(previous.previousValues[key('msg_7')],null);
  const posts=fake.requests.filter(r=>r.method==='POST').slice(-2);
  assert.deepEqual(posts.map(p=>Object.keys(p.body.set).length),[2000,2]);
  const undone=await reads.setMany(previous);
  assert.ok(undone);assert.deepEqual(plain(reads.explicit(key('msg_a'))),{read:false,at:200});assert.equal(reads.explicit(key('msg_7')),null);
});

test('rev answers unchanged; another conversation drops the previous one; null watches none; a 404 is for good',async()=>{
  const fake=server(),{marks,listeners}=load(fake),reads=marks.kind('round-reads');
  reads.watch(key('msg_a'));await settle();await reads.set(key('msg_a'),false);
  await reads.refresh();
  assert.match(fake.requests.at(-1).url,/&rev=\d+$/);
  reads.watch(key('msg_z',OTHER));
  assert.equal(reads.explicit(key('msg_a')),null,'the previous conversation is gone at once');
  await settle();assert.equal(reads.session(),OTHER);
  reads.watch(null);assert.equal(reads.session(),null);
  const count=fake.requests.length;listeners.visibilitychange();await settle();
  assert.equal(fake.requests.length,count,'nothing watched, nothing read');
  const gone=server({status:404}),second=load(gone).marks.kind('round-reads');
  second.watch(key('msg_a'));await settle();
  assert.equal(second.available,false);assert.equal(second.isRead(key('msg_a'),500),true);
  assert.equal(await second.set(key('msg_a'),false),false);
});

// U10 / MN6 uses C13's request-time protocol effects and post-commit delivery holds, never a substitute marks client.
function capturedFixture() {
  const reader=makeReader({fixtures:[]}),page=load(reader.actor('desktop','one'));
  return {reader,...page,reads:page.marks.kind('round-reads')};
}
const postRequests=reader=>reader.requests.filter(request=>request.method==='POST'&&request.path==='/api/marks/round-reads');
const shardOf=(reader,session=SESSION)=>reader.marks.get('round-reads:'+session)?.entries || {};
const setters=(n,start=0)=>Object.fromEntries(Array.from({length:n},(_,i)=>[key('u10_'+(i+start)),true]));
function toastDocument() {
  // Dan, 2026-11-21: Mark all read's Undo is an inline control beside the command's button (armUndoRow), no floating toast.
  const body={children:[],append(node){this.children.push(node);node.parent=this;}};
  const button={children:[],isConnected:true,after(node){node.parent=this;this.children.push(node);},_opcRoundsUndo:null};
  function createElement() {return {children:[],events:{},setAttribute(){},append(...nodes){this.children.push(...nodes);},
    addEventListener(type,fn){this.events[type]=fn;},remove(){if(this.parent)this.parent.children=this.parent.children.filter(node=>node!==this);},
    click(){this.events.click?.({preventDefault(){},stopPropagation(){}});}};}
  const doc={body,button,createElement,querySelector:selector=>selector==='.rounds-undo-row'?button.children.find(node=>node.className==='rounds-undo-row') || null:null};
  return doc;
}
function sharedCommand(page) {
  const timers=[];
  const context={setTimeout:(fn,ms)=>{timers.push({fn,ms});return timers.length;},clearTimeout(){}};
  vm.runInNewContext(seenSource,context);return {command:context.opcSeenLatest.markAllRead,timers};
}

test('U10 switch after first ACK: 4001 accepted keys finish in A while only B paints',async()=>{
  const {reader,reads}=capturedFixture();reads.watch(key('u10_0'));await settle();
  await reader.actor('phone','two').fetch('/api/marks/round-reads',{method:'POST',body:JSON.stringify({schemaVersion:1,session:OTHER,set:{[key('b',OTHER)]:false}})});
  reader.plan({id:'first-ack',lane:'ack',path:'/api/marks/round-reads',hold:true});
  const done=reads.setMany(setters(4001));await settle();
  assert.equal(postRequests(reader).at(-1).body.session,SESSION);assert.equal(Object.keys(shardOf(reader)).length,2000,'first chunk committed before its ACK');
  reader.plan({id:'second-ack',lane:'ack',path:'/api/marks/round-reads',hold:true});reader.release('first-ack');await settle();
  assert.equal(Object.keys(shardOf(reader)).length,4000,'second actor enters after first ACK and before second ACK');
  reads.watch(key('b',OTHER));await settle();let paints=0;
  reads.subscribe(()=>{paints++;assert.equal(reads.session(),OTHER);assert.equal(reads.explicit(key('u10_0')),null,'A never joins B paint');});
  reader.release('second-ack');const receipt=await done;
  assert.equal(Object.keys(shardOf(reader)).length,4001,'watch B cannot cancel the third accepted chunk');
  assert.deepEqual(postRequests(reader).filter(r=>r.body.session===SESSION).map(r=>Object.keys(r.body.set).length),[2000,2000,1]);
  assert.equal(receipt.session,SESSION);assert.equal(receipt.ok,true);assert.equal(receipt.disposition,'confirmed');
  assert.deepEqual(plain(receipt.committedChunks),[0,1,2]);assert.equal(paints,0,'A completion emits no B paint');
  assert.equal(reads.explicit(key('b',OTHER)).read,false);assert.equal(postRequests(reader).filter(r=>r.body.session===OTHER).length,1,'only the independent phone setter wrote B');
});

test('CV-06: Mark all read in A, switch to B, Undo restores false and absence with zero B writes',async()=>{
  const page=capturedFixture(),{reader,reads}=page;reads.watch(key('u10_0'));await settle();
  await reads.set(key('u10_0'),false);const start=postRequests(reader).length,doc=toastDocument(),{command,timers}=sharedCommand(page);
  const rounds={rounds:Object.keys(setters(2002)).map(readKey=>({read:false,info:{readKey}}))};
  let quiet=0;assert.equal(await command(doc,rounds,reads,{quiet(){quiet++;}},doc.button),2002);
  assert.equal(quiet,1);assert.equal(timers.at(-1).ms,10000,'the existing offered interval stays ten seconds');
  const toast=doc.querySelector('.rounds-undo-row');assert.ok(toast);assert.equal(toast.children[0].textContent,'Marked 2002 read');
  reads.watch(key('b',OTHER));await settle();toast.children[1].click();await settle(15);
  assert.equal(shardOf(reader)[key('u10_0')]?.read,false,'captured explicit false restored in A from B');
  assert.equal(Object.hasOwn(shardOf(reader),key('u10_1')),false,'CV-06 restores no-entry/null, not explicit false');
  assert.equal(Object.keys(shardOf(reader)).length,1);assert.equal(postRequests(reader).slice(start).every(r=>r.body.session===SESSION),true,'zero B writes');
  assert.equal(reads.session(),OTHER);assert.equal(reads.explicit(key('u10_0')),null);assert.equal(doc.querySelector('.rounds-undo-row'),null,'the Undo offer is taken down');
});

test('U10 captured Undo restores true, false and absence and the legacy receipt adapter is not watcher-filtered',async()=>{
  const {reader,reads}=capturedFixture();reads.watch(key('yes'));await settle();
  await reads.set(key('yes'),true);await reads.set(key('no'),false);
  const receipt=await reads.setMany({[key('yes')]:false,[key('no')]:true,[key('absent')]:true});
  reads.watch(key('b',OTHER));await settle();
  // This also executes old production's old map adapter during sensitivity, exposing its actual watcher filter.
  await reads.setMany(receipt);
  assert.equal(shardOf(reader)[key('yes')].read,true,'true restored to captured A, not filtered by B');
  assert.equal(shardOf(reader)[key('no')].read,false);assert.equal(Object.hasOwn(shardOf(reader),key('absent')),false);
  assert.equal(postRequests(reader).some(r=>r.body.session===OTHER),false);assert.deepEqual(plain(receipt.previousValues),{[key('yes')]:true,[key('no')]:false,[key('absent')]:null});
});

test('U10 third-chunk failure retains committed receipts and excludes never attempted keys from Undo',async t=>{
  for(const [status,disposition] of [[400,'confirmed'],[502,'uncertain']])await t.test('HTTP '+status,async()=>{
    const {reader,reads}=capturedFixture();reads.watch(key('u10_0'));await settle();
    await reads.set(key('u10_0'),false);
    reader.plan({id:'first',lane:'ack',path:'/api/marks/round-reads',hold:true});
    const done=reads.setMany(setters(6501));await settle();
    reader.plan({lane:'ack',path:'/api/marks/round-reads'});
    reader.plan({lane:'ack',path:'/api/marks/round-reads',status,reply:{schemaVersion:1,status:'read-failure',error:'third chunk failed before publication'}});
    reader.release('first');const receipt=await done;await settle();
    assert.equal(Object.keys(shardOf(reader)).length,4000,'the earlier committed chunks remain in the store');
    assert.ok(receipt,'later failure must not discard the previous map and earlier receipts');
    assert.equal(receipt.ok,false);assert.deepEqual(plain(receipt.committedChunks),[0,1]);assert.equal(receipt.previousValues[key('u10_0')],false);
    assert.equal(receipt.previousValues[key('u10_4000')],null);assert.equal(receipt.chunks[3].state,'queued');assert.equal(receipt.disposition,disposition);
    assert.equal(reads.explicit(key('u10_0')).read,true,'no batch-wide rollback of confirmed chunk');
    assert.equal(reads.explicit(key('u10_6500')),null,'unsent optimistic values retire');
    reads.watch(key('b',OTHER));await settle();const before=postRequests(reader).length;await reads.undo(receipt);
    assert.equal(shardOf(reader)[key('u10_0')].read,false);assert.equal(Object.keys(shardOf(reader)).length,1);
    const restored=postRequests(reader).slice(before);assert.equal(restored.every(r=>r.body.session===SESSION),true);
    assert.equal(restored.some(r=>Object.hasOwn(r.body.set,key('u10_6500'))),false,'Undo does not write never attempted chunks');
  });
});

test('U10 lost ACK after commit reconciles its original setters and continues remaining chunks',async()=>{
  const {reader,reads}=capturedFixture();reads.watch(key('u10_0'));await settle();
  reader.plan({lane:'ack',path:'/api/marks/round-reads',fail:'lost after commit'});
  const receipt=await reads.setMany(setters(2001));
  assert.ok(receipt,'a lost reply is not a lost operation receipt');assert.equal(receipt.ok,true);assert.equal(receipt.chunks[0].reconciled,true);
  assert.equal(Object.keys(shardOf(reader)).length,2001);assert.equal(postRequests(reader).length,2,'one reconciliation read, no blind automatic resend');
  assert.equal(reader.requests.filter(r=>r.method==='GET'&&r.path==='/api/marks/round-reads').length,2,'initial read plus owner-bound reconciliation');
});

test('U10 unresolved ACK and read failure retain uncertainty; explicit reconciliation retries original setter, not current toggle',async()=>{
  const {reader,reads}=capturedFixture();reads.watch(key('u10_0'));await settle();
  reader.plan({lane:'ack',path:'/api/marks/round-reads',fail:'lost after commit'});
  reader.plan({path:'/api/marks/round-reads',lane:'auxiliary',fail:'reconciliation unavailable'});
  const receipt=await reads.setMany(setters(1));assert.ok(receipt);assert.equal(receipt.ok,false);assert.equal(receipt.disposition,'uncertain');
  assert.equal(receipt.previousValues[key('u10_0')],null);assert.equal(shardOf(reader)[key('u10_0')].read,true,'failure followed a real commit');
  await reader.actor('phone','two').fetch('/api/marks/round-reads',{method:'POST',body:JSON.stringify({schemaVersion:1,session:SESSION,set:{[key('u10_0')]:false}})});
  reads.watch(key('b',OTHER));await settle();const id=receipt.operationId;
  const retried=await reads.reconcile(receipt);assert.equal(retried,receipt);assert.equal(retried.operationId,id);assert.equal(retried.ok,true);
  assert.equal(retried.previousValues[key('u10_0')],null,'retry does not capture an overwritten previous value');
  assert.deepEqual(postRequests(reader).map(r=>r.body.set[key('u10_0')]),[true,false,true]);
  await reads.undo(receipt);assert.equal(Object.hasOwn(shardOf(reader),key('u10_0')),false);assert.equal(postRequests(reader).some(r=>r.body.session===OTHER),false);
});

test('U10 two same-origin tabs: reordered post-commit ACKs keep captured owners and server-order setters',async()=>{
  const {reader,reads}=capturedFixture(),phone=load(reader.actor('phone','two')).marks.kind('round-reads');
  reads.watch(key('x'));phone.watch(key('x'));await settle();
  reader.plan({id:'older',host:'desktop',lane:'ack',hold:true});const older=reads.setMany({[key('x')]:true});await settle();
  reader.plan({id:'newer',host:'phone',lane:'ack',hold:true});const newer=phone.set(key('x'),false);await settle();
  assert.equal(shardOf(reader)[key('x')].read,false,'both server effects happen before either ACK delivery');
  reads.watch(key('b',OTHER));await settle();reader.release('newer');assert.equal(await newer,true);reader.release('older');assert.equal((await older).ok,true);
  assert.equal(reads.explicit(key('x')),null);assert.equal(shardOf(reader)[key('x')].read,false,'late ACK is not a toggle or another write');
  assert.deepEqual(postRequests(reader).map(r=>[r.host,r.tab,r.body.session,r.body.set[key('x')]]),[['desktop','one',SESSION,true],['phone','two',SESSION,false]]);
});

test('U10 generation renewal and pane remount keep accepted operations; full page reload sees committed marks without durable Undo claims',async()=>{
  const {reader,reads}=capturedFixture();reads.watch(key('u10_0'));await settle();
  reader.plan({id:'renewal',lane:'ack',hold:true});const done=reads.setMany(setters(2001));await settle();
  reads.watch(null);reads.watch(key('u10_0'));await settle();
  const reloaded=load(reader.actor('desktop','reloaded')).marks.kind('round-reads');reloaded.watch(key('u10_0'));await settle();
  assert.equal(reloaded.explicit(key('u10_0')).read,true,'recreated pane observes persisted first chunk');
  reads.watch(key('b',OTHER));await settle();reader.release('renewal');const receipt=await done;
  assert.equal(Object.keys(shardOf(reader)).length,2001);await reads.undo(receipt);await reloaded.refresh();
  assert.equal(reloaded.explicit(key('u10_0')),null);assert.equal(postRequests(reader).some(r=>r.body.session===OTHER),false);
});

test('U10 pending command tokens retain later identical and opposite setters across ACK and refresh',async()=>{
  const {reader,reads}=capturedFixture();reads.watch(key('x'));await settle();
  reader.plan({id:'one',lane:'ack',hold:true});const one=reads.set(key('x'),true);await settle();
  const two=reads.set(key('x'),true),three=reads.set(key('x'),false);assert.equal(reads.explicit(key('x')).read,false);
  reader.plan({id:'two',lane:'ack',hold:true});reader.release('one');await settle();
  assert.equal(reads.explicit(key('x')).read,false,'older identical command cannot retire later token');await reads.refresh();assert.equal(reads.explicit(key('x')).read,false);
  reader.release('two');assert.deepEqual(await Promise.all([one,two,three]),[true,true,true]);assert.equal(reads.explicit(key('x')).read,false);
});

test('U10 a deliberately transferred captured receipt is usable by another client from B, without a new same-client gate',async()=>{
  const {reader,reads}=capturedFixture();reads.watch(key('x'));await settle();await reads.set(key('x'),false);
  const receipt=plain(await reads.setMany({[key('x')]:true,[key('absent')]:true}));
  const other=load(reader.actor('phone','two')).marks.kind('round-reads');other.watch(key('b',OTHER));await settle();
  const restored=await other.undo(receipt);assert.equal(restored.ok,true);assert.equal(restored.session,SESSION);
  assert.equal(shardOf(reader)[key('x')].read,false);assert.equal(Object.hasOwn(shardOf(reader),key('absent')),false);
  assert.equal(postRequests(reader).some(r=>r.body.session===OTHER),false);
  assert.equal(other.explicit(key('x')),null,'transferring an object is not a durable receipt store or another paint owner');
});

test('U10 partial Mark all read toast is honest and Undo includes an uncertain committed chunk',async()=>{
  const page=capturedFixture(),{reader,reads}=page;reads.watch(key('u10_0'));await settle();
  reader.plan({lane:'ack',fail:'lost after commit'});reader.plan({lane:'auxiliary',path:'/api/marks/round-reads',fail:'read unavailable'});
  const doc=toastDocument(),{command}=sharedCommand(page),rounds={rounds:[{read:false,info:{readKey:key('u10_0')}}]};
  assert.equal(await command(doc,rounds,reads,null,doc.button),0,'unknown completion is not counted as confirmed');
  const toast=doc.querySelector('.rounds-undo-row');assert.ok(toast);assert.match(toast.children[0].textContent,/completion uncertain/);
  reads.watch(key('b',OTHER));await settle();toast.children[1].click();await settle();
  assert.equal(Object.hasOwn(shardOf(reader),key('u10_0')),false,'possibly committed value restores absence');assert.equal(postRequests(reader).some(r=>r.body.session===OTHER),false);
});

test('the rounds engine: unread only through reads, never by being on screen; no store, nothing unread',async()=>{
  const fake=server({since:1000}),{marks}=load(fake),reads=marks.kind('round-reads');
  reads.watch(key('r0'));await settle();
  const win={IntersectionObserver:class {observe() {}},frameElement:null};
  const doc={hidden:false,defaultView:win},viewport={ownerDocument:doc,getClientRects:()=>[{}]};
  const ctx={setTimeout,clearTimeout};vm.runInNewContext(seenSource,ctx);
  const tracker=ctx.opcSeenLatest.create(viewport);
  // Three finished rounds: Dan asks, the reply settles, its receipt closes it. The first reply predates since.
  const items=[];let seq=0;
  for(const [i,time] of [[0,900],[1,1001],[2,1002]]) {
    items.push({seq:seq++,kind:'user',text:'ask '+i,time,shown:true});
    items.push({seq:seq++,kind:'assistant',text:'reply '+i,time,calls:0,shown:true,star:{key:key('r'+i)}});
    items.push({seq:seq++,kind:'result',time,receipt:{},calls:0});
  }
  const count=extra=>tracker.rounds('c',items,{epoch:'e',end:true,...extra});
  let s=count({reads});
  assert.deepEqual(plain(s.rounds.map(e=>e.read)),[true,false,false]);assert.equal(s.total,2);
  assert.equal(s.first,s.rounds[1].id);
  await reads.set(key('r1'),true);s=count({reads});
  assert.deepEqual(plain(s.rounds.map(e=>e.read)),[true,true,false]);assert.equal(s.total,1);
  s=count({reads:null});
  assert.deepEqual(plain(s.rounds.map(e=>e.read)),[null,null,null]);assert.equal(s.total,0);
  assert.equal(ctx.opcSeenLatest.summary(count({reads})),'1 unread below');
  const previous=await reads.setMany({[key('r2')]:true});
  assert.equal(count({reads}).total,0);assert.deepEqual(plain(previous.previousValues),{[key('r2')]:null});
});

test('the notes badge: noted entries by place (the page, the outline, the ★ store alone), each once, this conversation only',()=>{
  const win={IntersectionObserver:class {observe() {}},frameElement:null};
  const doc={hidden:false,defaultView:win},viewport={ownerDocument:doc,getClientRects:()=>[{}],getBoundingClientRect:()=>({top:0,bottom:500,height:500})};
  const ctx={setTimeout,clearTimeout};vm.runInNewContext(seenSource,ctx);
  const tracker=ctx.opcSeenLatest.create(viewport),S=key,X=m=>key(m,OTHER);
  const node=(top,bottom)=>({isConnected:true,getClientRects:()=>[{}],getBoundingClientRect:()=>({top,bottom})});
  const hidden={isConnected:true,getClientRects:()=>[],getBoundingClientRect:()=>({top:0,bottom:0})};
  // The window (seq 10–17): 10 above the screen, 11 across its top, 12 on it with a noted tool call, 13 below; message m14
  // spread over a row above and a row below (it spans the screen); 16 not laid out (Tools only), placed against 11, the
  // first row on screen.
  const items=[
    {seq:10,kind:'user',time:110,node:node(-300,-100),keys:[S('m10')]},
    {seq:11,kind:'assistant',time:111,node:node(-50,40),keys:[S('m11')]},
    {seq:12,kind:'assistant',time:112,node:node(100,200),keys:[S('m12'),S('m12/c1')]},
    {seq:13,kind:'user',time:113,node:node(600,700),keys:[S('m13')]},
    {seq:14,kind:'assistant',time:114,node:node(-400,-350),keys:[S('m14')]},
    {seq:15,kind:'assistant',time:115,node:node(800,900),keys:[S('m14')]},
    {seq:16,kind:'assistant',time:116,node:hidden,keys:[S('m16')]},
    {seq:17,kind:'result',time:117,node:null},
  ];
  // The outline (rows before the window): a noted call and a noted message; a row of the window again (skipped).
  const outline={epoch:'e',end:12,items:[{seq:2,kind:'assistant',time:102,keys:[S('m2'),S('m2/c9')],shown:true},
    {seq:5,kind:'user',time:105,keys:[S('m5')],shown:true},{seq:11,kind:'assistant',time:111,keys:[S('m11')],shown:true}]};
  const notes=new Map([[S('m10'),'a'],[S('m11'),'b'],[S('m12/c1'),'a call'],[S('m13'),'d'],[S('m14'),'e'],[S('m16'),'f'],
    [S('m2/c9'),'an outline call'],[S('m5'),'an outline message'],[S('old'),'the store alone, older'],[S('new'),'the store alone, newer'],
    [S('timeless'),'the store alone, no time'],[X('x'),'another conversation']]);
  const times={[S('old')]:50,[S('new')]:500};
  const store={available:true,noteOf:k=>notes.get(k) || '',noted:()=>[...notes.keys()].map(k=>({key:k,time:times[k] ?? null}))};
  // above: m10, m2/c9, m5, old (before the window's first row), timeless; on screen: m11, m12/c1, m14; below: m13, m16, new.
  assert.deepEqual(plain(tracker.noted(items,{epoch:'e',outline,notes:store})),{above:5,here:3,below:3,total:11});
  // Without the outline (not read yet, or another epoch's), its two entries are the store's alone, placed by time (none: above).
  assert.deepEqual(plain(tracker.noted(items,{epoch:'e',outline:null,notes:store})),{above:5,here:3,below:3,total:11});
  assert.deepEqual(plain(tracker.noted(items,{epoch:'f',outline,notes:store})),{above:5,here:3,below:3,total:11});
  times[S('m5')]=900;  // known only to the store, a time after the window's start: below
  assert.deepEqual(plain(tracker.noted(items,{epoch:'f',outline,notes:store})),{above:4,here:3,below:4,total:11});
  assert.deepEqual(plain(tracker.noted(items,{epoch:'e',outline,notes:store})),{above:5,here:3,below:3,total:11});  // the outline places it
  notes.delete(S('m13'));notes.delete(S('m14'));
  assert.deepEqual(plain(tracker.noted(items,{epoch:'e',outline,notes:store})),{above:5,here:2,below:2,total:9});
  // No store, a store not answered yet, or one without noted(): no badge at all.
  assert.equal(tracker.noted(items,{epoch:'e',notes:null}),null);
  assert.equal(tracker.noted(items,{epoch:'e',notes:{...store,available:false}}),null);
  assert.equal(tracker.noted(items,{epoch:'e',notes:{available:true,noteOf:store.noteOf}}),null);
  // A conversation with no noted entry: zero, and the badge hidden.
  assert.deepEqual(plain(tracker.noted(items.slice(-1),{epoch:'e',notes:{available:true,noteOf:()=>'',noted:()=>[]}})),{above:0,here:0,below:0,total:0});
  const button={hidden:true,textContent:'',title:'',attrs:{},setAttribute(k,v){this.attrs[k]=v;}};
  ctx.opcSeenLatest.paintNotes(button,{above:5,here:1,below:0,total:6});
  assert.equal(button.hidden,false);assert.equal(button.textContent,'📝 ↑5 ●1');
  assert.equal(button.attrs['aria-label'],'5 noted entries above, 1 noted entry on screen: open starred Rounds at the first note');
  assert.match(button.title,/^5 noted entries above, 1 noted entry on screen\. Tap for starred Rounds at the first note$/);
  ctx.opcSeenLatest.paintNotes(button,{above:0,here:0,below:0,total:0});assert.equal(button.hidden,true);
  ctx.opcSeenLatest.paintNotes(button,null);assert.equal(button.hidden,true);
});

test('the list opens at the earliest unread round while one is listed, else at Dan\'s place (placeOpening)',()=>{
  const ctx={setTimeout,clearTimeout};vm.runInNewContext(seenSource,ctx);
  const row=(round,top,state=null,at=null)=>({dataset:{round,...(state?{state}:{})},at,getBoundingClientRect:()=>({top})});
  const make=rows=>({children:rows,scrollTop:0,clientHeight:400,scrollHeight:2000,getBoundingClientRect:()=>({top:0}),
    querySelector:sel=>sel==='[data-state="first"]'?rows.find(r=>r.dataset.state==='first') || null:null});
  const you=row('r3',600,null,{seq:30,epoch:'e'}),first=row('r3',700,'first',{seq:31,epoch:'e'});
  let list=make([row('r1',0,'read',{seq:10,epoch:'e'}),row('r2',300,'read',{seq:20,epoch:'e'}),you,first,row('r4',1000,'unread',{seq:41,epoch:'e'})]);
  assert.equal(ctx.opcSeenLatest.placeOpening(list,{seq:20,epoch:'e'}),you);  // the round's first row: Dan's message
  assert.equal(list.scrollTop,600-28);
  list=make([row('r1',0,'read',{seq:10,epoch:'e'}),row('r2',300,'read',{seq:20,epoch:'e'}),row('r3',600,'read',{seq:31,epoch:'e'})]);
  assert.equal(ctx.opcSeenLatest.placeOpening(list,{seq:20,epoch:'e'}).at.seq,20);  // nothing unread: Dan's place
  assert.equal(list.scrollTop,300-28);
});

test('peek reads any conversation by its session key without watching it: the watched rule, rev, and an older server',async()=>{
  const fake=server({since:1000}),{marks}=load(fake),reads=marks.kind('round-reads');let notices=0;reads.subscribe(()=>notices++);
  fake.shards.set(OTHER,{[key('old',OTHER)]:{read:false,at:5},[key('new',OTHER)]:{read:true,at:6}});
  reads.watch(key('msg_a'));await settle();const watched=notices;
  const peek=await reads.peek(OTHER);
  assert.equal(fake.requests.at(-1).url,'/api/marks/round-reads?session='+encodeURIComponent(OTHER));
  assert.equal(peek.session,OTHER);assert.equal(peek.since,1000);assert.equal(peek.marked,1,'one explicit read:false');
  assert.equal(peek.isRead(key('old',OTHER),50),false,'an explicit unread mark beats an old time');
  assert.equal(peek.isRead(key('new',OTHER),1500),true,'an explicit read mark beats a new time');
  assert.equal(peek.isRead(key('fresh',OTHER),1500),false,'unmarked from since on: unread');
  assert.equal(peek.isRead(key('older',OTHER),500),true,'unmarked before since: read');
  assert.equal(reads.session(),SESSION,'the watched conversation is untouched');assert.equal(notices,watched,'no subscriber told');
  assert.equal(reads.explicit(key('old',OTHER)),null,'nothing of the peeked shard joins the watched one');
  const same=await reads.peek(OTHER,peek.revision);
  assert.deepEqual(plain(same),{unchanged:true,revision:peek.revision});assert.match(fake.requests.at(-1).url,/&rev=/);
  assert.equal(await reads.peek('not-a-session'),null,'only a session key');
  const old=server({sessions:false}),second=load(old).marks.kind('round-reads');
  assert.deepEqual(plain(await second.peek(OTHER)),{unsupported:true},'a server without session= says so, nothing more');
});

test('unread counts exactly what the pill counts: the same rounds, reply keys and marks, live and History',async()=>{
  const fake=server({since:1000}),{marks}=load(fake),reads=marks.kind('round-reads');
  const win={IntersectionObserver:class {observe() {}},frameElement:null};
  const doc={hidden:false,defaultView:win},viewport={ownerDocument:doc,getClientRects:()=>[{}]};
  const ctx={setTimeout,clearTimeout};vm.runInNewContext(seenSource,ctx);
  const tracker=ctx.opcSeenLatest.create(viewport),unread=ctx.opcSeenLatest.unread;
  assert.equal(typeof unread,'function');
  // Six live rounds (two before since), tool calls, an interrupted round with no reply, an empty reply row, and a round under way.
  const items=[];let seq=0;
  const push=(kind,extra={})=>items.push({seq:seq++,kind,text:'',calls:0,shown:true,...extra});
  for(const [i,time,tools] of [[0,900,1],[1,950,0],[2,1001,2],[3,1002,0],[4,1003,1],[5,1004,0]]) {
    push('user',{text:'ask '+i,time});
    for(let t=0;t<tools;t++)push('assistant',{calls:1,time,star:{key:key('tool'+i+'_'+t)}});
    push('assistant',{text:'reply '+i,time,star:{key:key('r'+i)}});push('result',{time,receipt:{}});
  }
  push('user',{text:'interrupted',time:1005});push('assistant',{calls:1,time:1005});push('result',{time:1005,receipt:{is_error:true}});
  push('user',{text:'still going',time:1006});push('assistant',{text:'thinking aloud',partial:true,time:1006,star:{key:key('live')}});
  reads.watch(key('r0'));await settle();
  await reads.setMany({[key('r1')]:false,[key('r3')]:true});  // an old round marked unread, a new one marked read
  const peek=await reads.peek(SESSION);
  const pill=tracker.rounds('live',items,{epoch:'e',end:true,reads}).total;
  assert.equal(pill,4,'r1 (marked), r2, r4, r5 unread; r3 marked read; the round under way and the interrupted one never count');
  assert.equal(unread(items,{reads:peek}),pill,'the row count from a peek is the pill total');
  assert.equal(unread(items,{reads}),pill,'and from the watched client too');
  assert.equal(unread(items,{reads:null}),0,'no store: nothing unread');
  // History Claude uses the same message rounds: the same equality on the same rows, receipts left out.
  const archived=items.filter(item=>item.kind!=='result').map((item,n)=>({...item,seq:n}));
  const history=tracker.rounds('history',archived,{epoch:'h',end:false,history:'claude',reads}).total;
  assert.equal(unread(archived,{history:'claude',reads:peek}),history);
  await reads.setMany({[key('r2')]:true,[key('r4')]:true,[key('r5')]:true});
  const after=await reads.peek(SESSION);
  assert.equal(unread(items,{reads:after}),tracker.rounds('live',items,{epoch:'e',end:true,reads}).total);
  assert.equal(unread(items,{reads:after}),1,'only the old round marked unread is left');
});

// ---- the single-document shape (view-saved, the first; U2's marks next): one document of valued entries, read whole.
function documentServer({status=200}={}) {
  const entries={},requests=[];let revision=0,fail=null,hold=null;
  const doc=()=>({schemaVersion:1,kind:'view-saved',revision:String(revision),entries:JSON.parse(JSON.stringify(entries))});
  async function fetch(url,init={}) {
    const u=new URL(url,'http://pane.test');requests.push({method:init.method || 'GET',url:u.pathname+u.search,body:init.body?JSON.parse(init.body):null});
    if(hold)await hold;
    const reply=(code,data)=>({ok:code<400,status:code,text:async()=>JSON.stringify(data)});
    if(status!==200)return reply(status,{schemaVersion:1,status:'missing',error:'no such route'});
    if(fail)return reply(fail,{schemaVersion:1,status:'read-failure',error:'store write failed'});
    if((init.method || 'GET')==='GET') {
      if(u.searchParams.get('rev')===String(revision))return reply(200,{schemaVersion:1,kind:'view-saved',revision:String(revision),unchanged:true});
      return reply(200,doc());
    }
    for(const [k,v] of Object.entries(JSON.parse(init.body).set)){if(v===null)delete entries[k];else entries[k]={...v,saved:v.saved ?? 300};}
    revision++;return reply(200,doc());
  }
  return {fetch,requests,entries,set fail(v){fail=v;},set hold(v){hold=v;},bump(){revision++;}};
}
const VIEW='view:node:ap:ROOT01',trailOf=(...h)=>[{id:1,root:true,handle:'[ap:ROOT01]'},...h.map((x,i)=>({id:i+2,handle:x}))];

test('a single-document kind reads its whole document at once; get answers copies; the round-reads client is untouched',async()=>{
  const fake=documentServer();fake.entries[VIEW]={entries:trailOf('[ap:A1]'),cursor:1,note:'',saved:100};
  const {marks}=load(fake),saved=marks.kind('view-saved');let notices=0;saved.subscribe(()=>notices++);
  assert.equal(saved.shape,'document');assert.equal(saved.available,false);
  assert.equal(typeof saved.watch,'undefined','no conversation to watch');
  await settle();
  assert.equal(saved.available,true);assert.ok(notices>=1);
  assert.deepEqual(fake.requests.map(r=>r.url),['/api/marks/view-saved'],'one read, no query');
  assert.equal(saved.has(VIEW),true);assert.deepEqual(plain(saved.keys()),[VIEW]);
  const got=saved.get(VIEW);got.cursor=0;
  assert.equal(saved.get(VIEW).cursor,1,'get answers a copy');assert.equal(saved.get('view:node:ap:NONE01'),null);
  assert.deepEqual(plain(saved.entries()),{[VIEW]:{entries:trailOf('[ap:A1]'),cursor:1,note:'',saved:100}});
  assert.equal(marks.kind('view-saved'),saved,'one client per kind');
  assert.equal(marks.kind('round-reads').shape,undefined,'round-reads keeps its sharded client');
  assert.equal(typeof marks.kind('round-reads').watch,'function');
});

test('set and remove are optimistic, post {schemaVersion, set}, adopt the reply; rev answers unchanged',async()=>{
  const fake=documentServer(),{marks}=load(fake),saved=marks.kind('view-saved');await settle();
  const view={entries:trailOf('[ap:A1]','[ap:B2]'),cursor:2,note:'why',device:'phone'};
  const done=saved.set(VIEW,view);
  assert.equal(saved.get(VIEW).cursor,2,'at once');assert.equal(saved.get(VIEW).saved,undefined);
  assert.equal(await done,true);
  assert.deepEqual(fake.requests.at(-1),{method:'POST',url:'/api/marks/view-saved',body:{schemaVersion:1,set:{[VIEW]:view}}});
  assert.equal(saved.get(VIEW).saved,300,'the server\'s value adopted');
  await saved.refresh();
  assert.match(fake.requests.at(-1).url,/\?rev=\d+$/);
  assert.equal(saved.get(VIEW).note,'why','unchanged keeps what it holds');
  const removing=saved.remove(VIEW);assert.equal(saved.has(VIEW),false,'at once');
  assert.equal(await removing,true);assert.deepEqual(fake.requests.at(-1).body,{schemaVersion:1,set:{[VIEW]:null}});
  assert.equal(await saved.remove(VIEW),true,'removing what is not there posts nothing');
  assert.equal(fake.requests.filter(r=>r.method==='POST').length,2);
  assert.equal(await saved.set('node:ap:ROOT01',view),false,'a key outside the kind\'s prefix is refused');
  assert.equal(await saved.set(VIEW,null),false);assert.equal(await saved.set(VIEW,[1]),false);
});

test('a failed write restores the previous value and says so once; writes stay in order; pending stays on top of a refresh',async()=>{
  const fake=documentServer(),{marks,ctx}=load(fake),saved=marks.kind('view-saved');await settle();
  const notes=[];ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.document.body.append=node=>{notes.push(node);};
  await saved.set(VIEW,{entries:trailOf(),cursor:0,note:'first'});
  fake.fail=502;
  assert.equal(await saved.remove(VIEW),false);
  assert.equal(saved.get(VIEW).note,'first','rolled back');
  assert.equal(notes.length,1);assert.match(notes[0].textContent,/^Saved view change not saved: store write failed/);
  fake.fail=null;
  let release;fake.hold=new Promise(r=>{release=r;});
  const one=saved.set(VIEW,{entries:trailOf(),cursor:0,note:'two'}),two=saved.set(VIEW,{entries:trailOf(),cursor:0,note:'three'});
  const reading=saved.refresh();
  assert.equal(saved.get(VIEW).note,'three','the later change shows at once');
  release();fake.hold=null;
  assert.deepEqual([await one,await two],[true,true]);await reading;
  const posts=fake.requests.filter(r=>r.method==='POST').slice(-2).map(r=>r.body.set[VIEW].note);
  assert.deepEqual(posts,['two','three'],'in the order made');
  assert.equal(saved.get(VIEW).note,'three');
});

test('a 404 makes a single-document kind unavailable for good; another device\'s change arrives on the cadence',async()=>{
  const gone=documentServer({status:404}),{marks:m1}=load(gone),saved=m1.kind('view-saved');await settle();
  assert.equal(saved.available,false);assert.equal(await saved.set(VIEW,{entries:trailOf(),cursor:0}),false);
  await saved.refresh();assert.equal(gone.requests.length,1,'never asked again');
  const fake=documentServer(),{marks,timers,listeners}=load(fake),here=marks.kind('view-saved');await settle();
  let notices=0;here.subscribe(()=>notices++);
  fake.entries[VIEW]={entries:trailOf(),cursor:0,note:'from the phone',saved:400};fake.bump();
  timers[0]();await settle();
  assert.equal(here.get(VIEW).note,'from the phone');assert.ok(notices>=1);
  listeners.visibilitychange();await settle();
  assert.match(fake.requests.at(-1).url,/\?rev=/,'becoming visible reads again, with rev');
});

// U2: the marks that predate the layer, each a single-document kind over its legacy store (stars, showcase, bookmarks,
// session-notes, view-roots): a generic fake of one such kind, keyed as the server keys it.
function legacyServer(kind,{entries={},extras={},status=200}={}) {
  const requests=[];let revision=1,fail=null;
  const doc=()=>({schemaVersion:1,kind,revision:String(revision),entries:JSON.parse(JSON.stringify(entries)),...extras});
  async function fetch(url,init={}) {
    const u=new URL(url,'http://pane.test');requests.push({method:init.method || 'GET',url:u.pathname+u.search,body:init.body?JSON.parse(init.body):null,keepalive:!!init.keepalive});
    const reply=(code,data)=>({ok:code<400,status:code,text:async()=>JSON.stringify(data)});
    if(status!==200)return reply(status,{schemaVersion:1,status:'missing',error:'no mark kind '+kind});
    if(fail)return reply(fail,{schemaVersion:1,status:'read-failure',error:'store write failed'});
    if((init.method || 'GET')==='GET') {
      const key=u.searchParams.get('key');
      if(key){if(!entries['view:'+key])return reply(404,{schemaVersion:1,status:'missing',error:'that root is no longer in the list'});
        return reply(200,{...doc(),opened:{key,entries:[{id:1,root:true,handle:'[ap:'+key.slice(-6)+']'}],cursor:0,note:''}});}
      if(u.searchParams.get('rev')===String(revision))return reply(200,{schemaVersion:1,kind,revision:String(revision),unchanged:true});
      return reply(200,doc());
    }
    const body=JSON.parse(init.body);
    if(body.op==='open'&&!entries['view:'+body.key])return reply(404,{schemaVersion:1,status:'missing',error:'that root is no longer in the list'});
    if(body.op==='visit'){const k='view:'+body.key;const rest=Object.fromEntries(Object.entries(entries).filter(([x])=>x!==k));
      for(const x of Object.keys(entries))delete entries[x];Object.assign(entries,{[k]:{root:body.root,count:1,cursor:0,note:''}},rest);}
    if(body.set)for(const [k,v] of Object.entries(body.set)){if(v===null)delete entries[k];else entries[k]={pinned_at:500,...v};}
    revision++;return reply(200,doc());
  }
  return {fetch,requests,entries,set fail(v){fail=v;}};
}
const PROGRAM='program:ABC123',SKEY='session:'+SESSION;

test('U2: stars, showcase, bookmarks and session notes are single-document kinds keyed by their own prefixes',async()=>{
  const fake=legacyServer('stars',{entries:{[PROGRAM]:{pinned_at:1,mark:'keep'}}}),{marks,ctx}=load(fake),stars=marks.kind('stars');await settle();
  const notes=[];ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.document.body.append=node=>{notes.push(node);};
  assert.equal(stars.shape,'document');assert.equal(stars.available,true);
  assert.deepEqual(fake.requests.map(r=>r.url),['/api/marks/stars']);
  assert.equal(stars.get(PROGRAM).mark,'keep');
  assert.equal(await stars.set(SKEY,{}),true,'a session key is a star key');
  assert.deepEqual(fake.requests.at(-1).body,{schemaVersion:1,set:{[SKEY]:{}}});
  assert.equal(await stars.set(PROGRAM,{...stars.get(PROGRAM),mark:null}),true,'Keep travels as the value\'s mark');
  assert.equal(await stars.set('view:node:ap:ROOT01',{}),false);assert.equal(await stars.set(key('msg_a'),{}),false);
  fake.fail=502;assert.equal(await stars.remove(SKEY),false);assert.equal(stars.has(SKEY),true,'rolled back');
  assert.match(notes.at(-1).textContent,/^Star not saved: store write failed/);
  for(const [name,good,bad,what] of [['showcase',SKEY,'view:node:ap:ROOT01','Pin'],['bookmarks',PROGRAM,SKEY,'Bookmark'],['session-notes',SKEY,PROGRAM,'Session note']]){
    const f=legacyServer(name),{marks:m,ctx:c}=load(f),kind=m.kind(name);await settle();
    const said=[];c.opcMarksNote=(text,error)=>{said.push({textContent:text,error});};c.document.body.append=node=>{said.push(node);};
    assert.equal(await kind.set(good,name==='session-notes'?{note:'why'}:{}),true,name);
    assert.equal(await kind.set(bad,{}),false,name+' refuses another form');
    f.fail=502;assert.equal(await kind.remove(good),false);assert.match(said.at(-1).textContent,new RegExp('^'+what+' not saved: '));
  }
});

// Maintained pin of today's unchanged documentKind. It cannot fail before the server fix: the client already
// throws on any non-OK reply, rolls back and says so. The seam's fail-first evidence is the server-plus-client probe.
test('U16: a 502 unconfirmed publication rolls the star back and says it was not saved, entries or not',async()=>{
  const prior={[PROGRAM]:{pinned_at:1}};
  const receipt={id:'op-1',kind:'stars',entity:null,status:'uncertain',keys:{[SKEY]:{prior:null,status:'uncertain'}},error:'OSError: publication refused'};
  const bodies=[
    {schemaVersion:1,status:'unconfirmed',error:'the store could not confirm the save; nothing was half-applied',kind:'stars',revision:'9',entries:prior,operation:receipt},
    {schemaVersion:1,status:'unconfirmed',error:'the store could not confirm the save; nothing was half-applied',kind:'stars',operation:receipt},
  ];
  for(const failure of bodies){
    const requests=[];
    async function fetch(url,init={}){
      const u=new URL(url,'http://pane.test');
      requests.push({method:init.method||'GET',url:u.pathname+u.search});
      const reply=(code,data)=>({ok:code<400,status:code,text:async()=>JSON.stringify(data)});
      if((init.method||'GET')==='GET'){
        if(u.searchParams.get('rev')==='1')return reply(200,{schemaVersion:1,kind:'stars',revision:'1',unchanged:true});
        return reply(200,{schemaVersion:1,kind:'stars',revision:'1',entries:JSON.parse(JSON.stringify(prior))});
      }
      return reply(502,failure);
    }
    const {marks,ctx,timers}=load({fetch,requests}),notes=[];
    ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.document.body.append=node=>{notes.push(node);};
    const stars=marks.kind('stars');await settle();
    assert.equal(await stars.set(SKEY,{}),false);
    assert.equal(stars.has(SKEY),false,'rolled back, even when the 502 body has no entries');
    assert.equal(notes.length,1);
    assert.match(notes[0].textContent,/^Star not saved: the store could not confirm the save/);
    timers[0]();await settle();
    assert.equal(stars.has(SKEY),false,'still off after the next rev poll');
  }
});

// Maintained pin of today's unchanged documentKind on base's damaged-file body. It cannot fail before
// the server fix: the client already throws on any non-OK reply, rolls back and says so. The seam's
// fail-first evidence is the server-plus-client probe.
test('U16: a 502 read-failure on a damaged stars file keeps the last-good list and says it cannot be read',async()=>{
  const prior={[PROGRAM]:{pinned_at:1},[SKEY]:{pinned_at:2}};
  const failure={schemaVersion:1,status:'read-failure',error:'stars cannot be read: Expecting \',\' delimiter: line 1 column 12 (char 11)'};
  const requests=[];
  async function fetch(url,init={}){
    const u=new URL(url,'http://pane.test');
    requests.push({method:init.method||'GET',url:u.pathname+u.search});
    const reply=(code,data)=>({ok:code<400,status:code,text:async()=>JSON.stringify(data)});
    if((init.method||'GET')==='GET'){
      if(u.searchParams.get('rev')==='1')return reply(200,{schemaVersion:1,kind:'stars',revision:'1',unchanged:true});
      return reply(200,{schemaVersion:1,kind:'stars',revision:'1',entries:JSON.parse(JSON.stringify(prior))});
    }
    return reply(502,failure);
  }
  const {marks,ctx,timers}=load({fetch,requests}),notes=[];
  ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.document.body.append=node=>{notes.push(node);};
  const stars=marks.kind('stars');await settle();
  assert.equal(await stars.remove(PROGRAM),false);
  assert.equal(stars.has(PROGRAM),true,'the unstar rolled back');
  assert.equal(stars.has(SKEY),true,'the other star stays');
  assert.equal(notes.length,1);
  assert.match(notes[0].textContent,/^Star not saved: stars cannot be read: /);
  assert.equal(failure.entries,undefined);
  assert.equal(failure.operation,undefined);
  timers[0]();await settle();
  assert.equal(stars.has(PROGRAM),true,'still there after the next rev poll');
  assert.equal(stars.has(SKEY),true);
});

test('U2: view-roots keeps the server\'s order and its list fields; send and lookup speak the kind\'s own grammar',async()=>{
  const card=h=>({root:{id:1,root:true,handle:'[ap:'+h+']'},count:1,cursor:0,note:''});
  const fake=legacyServer('view-roots',{entries:{'view:node:ap:ROOTB2':card('ROOTB2'),'view:node:ap:ROOTA1':card('ROOTA1')},extras:{limit:30,limits:[10,20,30,50,100],notedMax:100}});
  const {marks}=load(fake),roots=marks.kind('view-roots');let notices=0;roots.subscribe(()=>notices++);await settle();
  assert.deepEqual(plain(roots.keys()),['view:node:ap:ROOTB2','view:node:ap:ROOTA1'],'most recently used first, as served');
  assert.deepEqual(plain(roots.meta()),{limit:30,limits:[10,20,30,50,100],notedMax:100});
  const before=notices,visit={schemaVersion:1,op:'visit',key:'node:ap:ROOTA1',root:{id:1,root:true,handle:'[ap:ROOTA1]'},device:'phone'};
  const sent=await roots.send(visit,{keepalive:true});
  assert.equal(sent.ok,true);assert.equal(sent.data.kind,'view-roots');
  assert.deepEqual(fake.requests.at(-1),{method:'POST',url:'/api/marks/view-roots',body:visit,keepalive:true});
  assert.deepEqual(plain(roots.keys()),['view:node:ap:ROOTA1','view:node:ap:ROOTB2'],'the reply adopted, in its order');
  assert.ok(notices>before,'subscribers hear it');
  const refused=await roots.send({schemaVersion:1,op:'open',key:'node:ap:NOPE11'});
  assert.deepEqual([refused.ok,refused.status,refused.data.status],[false,404,'missing']);
  assert.equal(roots.available,true,'a refused change does not end the kind');
  const one=await roots.lookup({key:'node:ap:ROOTB2'});
  assert.equal(one.ok,true);assert.equal(one.data.opened.key,'node:ap:ROOTB2');
  assert.equal(fake.requests.at(-1).url,'/api/marks/view-roots?key=node%3Aap%3AROOTB2');
  assert.equal((await roots.lookup({key:'node:ap:NOPE11'})).status,404);
  assert.equal(roots.available,true);assert.equal(roots.gone(),false,'a missing root is not a missing kind');
  const plainRead=await roots.lookup();assert.equal(plainRead.ok,true);assert.equal(fake.requests.at(-1).url,'/api/marks/view-roots','a plain read, without rev');
  const old=legacyServer('view-roots',{status:404}),{marks:m2}=load(old),gone=m2.kind('view-roots');await settle();
  assert.equal(gone.gone(),true);assert.equal((await gone.lookup()).status,404);
  assert.equal((await gone.send(visit)).ok,false);
});

// U17: one ordered core. A held reply is snapshotted when the request starts, so releasing the newest first
// is the reorder the old client loses. `uncached=1` is the only read that bypasses a same-stamp unchanged answer.
function orderedServer(kind,{sharded=false,session=SESSION}={}) {
  const requests=[],waiters=[];
  let revision=1,entries={},reads={},since=100,failGets=0,hold=true,rejectUncached=false,alwaysFull=false;
  const full=()=>sharded
    ?{schemaVersion:1,kind,session,since,revision:String(revision),reads:JSON.parse(JSON.stringify(reads))}
    :{schemaVersion:1,kind,revision:String(revision),entries:JSON.parse(JSON.stringify(entries))};
  function snapshot(url,method,body) {
    const u=new URL(url,'http://pane.test');
    if(method==='GET' && failGets>0){failGets--;return {status:502,body:{schemaVersion:1,status:'read-failure',error:'store cannot be read'}};}
    if(method==='GET' && rejectUncached && u.searchParams.get('uncached')==='1') return {status:400,body:{schemaVersion:1,status:'schema',error:'unknown field'}};
    if(method==='GET') {
      const rev=u.searchParams.get('rev'),uncached=u.searchParams.get('uncached')==='1';
      if(!alwaysFull && !uncached && rev===String(revision)) return {status:200,body:{schemaVersion:1,kind,revision:String(revision),unchanged:true,...(sharded?{session}:{})}};
      return {status:200,body:full()};
    }
    if(sharded){
      const shard={...reads};
      for(const [k,v] of Object.entries(body.set||{})){if(v===null)delete shard[k];else shard[k]={read:v,at:200};}
      reads=shard;revision++;
      return {status:200,body:full()};
    }
    for(const [k,v] of Object.entries(body.set||{})){if(v===null)delete entries[k];else entries[k]={...(entries[k]||{}),...v,saved:300};}
    revision++;
    return {status:200,body:full()};
  }
  async function fetch(url,init={}) {
    const method=init.method||'GET',body=init.body?JSON.parse(init.body):null,shot=snapshot(url,method,body);
    const u=new URL(url,'http://pane.test');
    const row={method,url:u.pathname+u.search,body,shot};
    requests.push(row);
    if(hold) await new Promise(resolve=>{waiters.push(resolve);});
    return {ok:shot.status<400,status:shot.status,text:async()=>JSON.stringify(shot.body)};
  }
  async function drainNewest() {
    while(waiters.length){const release=waiters.pop();release();await settle();}
  }
  return {fetch,requests,waiters,drainNewest,releaseAll(){hold=false;while(waiters.length)waiters.shift()();},
    set hold(v){hold=v;},set failGets(n){failGets=n;},set rejectUncached(v){rejectUncached=v;},set alwaysFull(v){alwaysFull=v;},
    put(key,value){if(sharded)reads[key]=value;else entries[key]=value;},
    bump(){revision++;},keepStamp(){/* a same-size restore leaves revision alone */},
    restore(key,value){if(sharded)reads[key]=value;else entries[key]=value;}};
}

test('U17 out-of-order refresh replies keep the newer snapshot on both client forms',async()=>{
  for(const sharded of [false,true]){
    const fake=orderedServer(sharded?'round-reads':'view-saved',{sharded});
    fake.alwaysFull=true;
    const {marks}=load(fake),api=marks.kind(sharded?'round-reads':'view-saved');
    if(sharded){fake.put(key('msg_a'),{read:true,at:200});api.watch(key('msg_a'));}
    else fake.put(VIEW,{note:'v1',saved:1});
    await fake.drainNewest();
    fake.hold=true;
    fake.restore(sharded?key('msg_a'):VIEW,sharded?{read:true,at:200}:{note:'v2',saved:1});
    const first=api.refresh();
    await tick();
    fake.restore(sharded?key('msg_a'):VIEW,sharded?{read:false,at:200}:{note:'v3',saved:1});
    const second=api.refresh();
    await tick();
    await fake.drainNewest();
    await Promise.all([first,second]);
    if(sharded)assert.equal(api.explicit(key('msg_a')).read,false,'a late full reply did not repaint over the newer one');
    else assert.equal(api.get(VIEW).note,'v3','a late full reply did not repaint over the newer one');
  }
});

test('U17 coalescing: a burst of read-now calls while a read is in flight starts one follow-up',async()=>{
  for(const sharded of [false,true]){
    const fake=orderedServer(sharded?'round-reads':'stars',{sharded}),{marks}=load(fake);
    const api=marks.kind(sharded?'round-reads':'stars');
    if(sharded)api.watch(key('msg_a'));
    await tick();
    const before=fake.requests.length;
    assert.equal(before,1,'one read is already in flight');
    const again=[];
    for(let i=0;i<5;i++)again.push(api.refresh());
    await tick();
    assert.equal(fake.requests.length,before+1,'five read-now calls share one follow-up GET, started without waiting for the earlier GET');
    let answered=0;
    for(const p of again)p.then(()=>{answered++;});
    await tick();
    assert.equal(answered,0,'no caller is answered by the GET that started before them');
    await fake.drainNewest();
    await Promise.all(again);
    assert.equal(fake.requests.filter(r=>r.method==='GET').length,2,'exactly one follow-up GET started after the calls');
  }
});

// A GET that never answers must not freeze a later read-now. The flag is checked after settle(); the test does not
// await the held promise, so the old lane fails this assertion instead of hanging the runner.
test('U17 a held GET cannot freeze a later refresh or recoverRead',async()=>{
  for(const sharded of [false,true]){
    const name=sharded?'round-reads':'view-saved';
    const fake=orderedServer(name,{sharded});
    fake.hold=false;fake.alwaysFull=true;
    if(!sharded)fake.put(VIEW,{note:'v1',saved:1});
    const {marks}=load(fake),api=marks.kind(name);
    if(sharded){fake.put(key('msg_a'),{read:true,at:200});api.watch(key('msg_a'));}
    await settle();
    const seen=()=>sharded?api.explicit(key('msg_a')).read:api.get(VIEW).note;
    assert.equal(seen(),sharded?true:'v1');

    fake.hold=true;
    const stuck=api.refresh();
    await tick();
    if(sharded)fake.restore(key('msg_a'),{read:false,at:200});
    else fake.restore(VIEW,{note:'v2',saved:1});
    let refreshSettled=false;
    const refreshP=api.refresh().then(()=>{refreshSettled=true;});
    await tick();
    if(fake.waiters.length>1)fake.waiters.pop()();
    await settle();
    assert.equal(refreshSettled,true,'a refresh asked while an earlier GET is held settles from a GET that started after the call');
    assert.equal(seen(),sharded?false:'v2','the later refresh adopted the newer state');
    while(fake.waiters.length)fake.waiters.pop()();
    await settle();
    assert.equal(seen(),sharded?false:'v2','the held GET does not repaint over the newer read');
    await stuck;

    fake.hold=true;
    const stuckRecover=api.refresh();
    await tick();
    if(sharded)fake.restore(key('msg_a'),{read:true,at:200});
    else fake.restore(VIEW,{note:'v3',saved:1});
    let recoverSettled=false;
    const recoverP=api.recoverRead().then(()=>{recoverSettled=true;});
    await tick();
    const follow=fake.requests.filter(r=>r.method==='GET').at(-1);
    if(fake.waiters.length>1)fake.waiters.pop()();
    await settle();
    assert.equal(recoverSettled,true,'a recoverRead asked while an earlier GET is held settles from a GET that started after the call');
    assert.match(follow.url,/uncached=1/,'recoverRead sends uncached=1');
    assert.doesNotMatch(follow.url,/rev=/,'an uncached recoverRead does not send rev');
    assert.equal(seen(),sharded?true:'v3','recoverRead adopted the newer state');
    while(fake.waiters.length)fake.waiters.pop()();
    await settle();
    assert.equal(seen(),sharded?true:'v3','the held GET does not repaint over recoverRead');
    await stuckRecover;

    fake.hold=true;
    const stuckBurst=api.refresh();
    await tick();
    const before=fake.requests.length;
    const burst=[];
    for(let i=0;i<5;i++)burst.push(api.refresh());
    await tick();
    assert.equal(fake.requests.length,before+1,'a synchronous burst adds one follow-up GET');
    fake.releaseAll();
    await Promise.all([stuckBurst,...burst,refreshP,recoverP]);
  }
});

test('U17 an unavailable first read and a warm read keep last-good, distinct from a confirmed empty, and writes still post',async()=>{
  const fake=orderedServer('stars'),{marks,ctx}=load(fake);
  const notes=[];ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.document.body.append=node=>{notes.push(node);};
  fake.failGets=1;fake.hold=false;
  const stars=marks.kind('stars');await settle();
  assert.equal(stars.status(),'unavailable');assert.equal(stars.available,false);
  assert.equal(stars.gone(),false);assert.equal(notes.filter(node=>node.dataset?.error).length,0,'a failed read is not a toast');
  assert.equal(await stars.set(PROGRAM,{}),true,'a failed first read does not refuse the press');
  assert.equal(stars.has(PROGRAM),true);assert.equal(stars.status(),'ok');
  fake.failGets=1;
  await stars.refresh();
  assert.equal(stars.status(),'unavailable');assert.equal(stars.available,true);
  assert.equal(stars.has(PROGRAM),true,'last-good stays painted');
  assert.equal(notes.filter(node=>node.dataset?.error).length,0,'a failed poll is quiet');
  const empty=orderedServer('bookmarks');empty.hold=false;empty.failGets=0;
  const blank=load(empty).marks.kind('bookmarks');await settle();
  assert.equal(blank.status(),'ok');assert.equal(blank.available,true);assert.deepEqual(blank.entries(),{});
  assert.notEqual(stars.status(),blank.status(),'unavailable is not a server-confirmed empty');
});

test('U17 recoverRead sees a same-stamp restore and a 400 from an old server does not make the kind gone',async()=>{
  const fake=orderedServer('view-saved');fake.hold=false;
  fake.put(VIEW,{note:'old',saved:1});
  const {marks}=load(fake),saved=marks.kind('view-saved');await settle();
  assert.equal(saved.get(VIEW).note,'old');
  fake.restore(VIEW,{note:'restored',saved:1});
  await saved.refresh();
  assert.equal(saved.get(VIEW).note,'old','a rev poll stays unchanged when the stamp does not move');
  assert.match(fake.requests.at(-1).url,/rev=/);
  await saved.recoverRead();
  assert.match(fake.requests.at(-1).url,/uncached=1/);
  assert.doesNotMatch(fake.requests.at(-1).url,/rev=/);
  assert.equal(saved.get(VIEW).note,'restored');
  const old=orderedServer('stars');old.hold=false;old.put(PROGRAM,{pinned_at:1});
  const stars=load(old).marks.kind('stars');await settle();
  old.rejectUncached=true;
  await stars.recoverRead();
  assert.equal(stars.gone(),false);assert.equal(stars.has(PROGRAM),true,'a 400 leaves last-good');
  assert.equal(stars.status(),'unavailable');
});

test('U17 a pending overlay survives watch A to B and still completes on its captured session',async()=>{
  const fake=orderedServer('round-reads',{sharded:true});fake.hold=false;
  const {marks}=load(fake),reads=marks.kind('round-reads');
  reads.watch(key('msg_a'));await settle();
  fake.hold=true;
  const done=reads.set(key('msg_a'),false);
  assert.equal(reads.explicit(key('msg_a')).read,false,'optimistic on A');
  reads.watch(key('msg_b',OTHER));
  assert.equal(reads.explicit(key('msg_a')),null,'B does not paint A');
  assert.equal(reads.session(),OTHER);
  await fake.drainNewest();
  assert.equal(await done,true,'leaving A does not cancel the accepted press');
  assert.equal(fake.requests.filter(r=>r.method==='POST').at(-1).body.session,SESSION);
  reads.watch(key('msg_a'));await fake.drainNewest();await settle();
  assert.equal(reads.explicit(key('msg_a')).read,false,'A still has the mark when we come back');
});

test('U17 partial receipt and Undo go through the shared core on both forms',async()=>{
  const fake=server(),{marks}=load(fake),reads=marks.kind('round-reads');
  reads.watch(key('msg_a'));await settle();
  const receipt=await reads.setMany(Object.fromEntries([key('msg_a'),key('msg_b')].map(k=>[k,true])));
  assert.equal(receipt.ok,true);assert.equal(receipt.kind,'round-reads');
  assert.deepEqual(receipt.committedChunks,receipt.completedChunks);
  const undone=await reads.undo(receipt);
  assert.equal(undone.ok,true);assert.equal(reads.explicit(key('msg_a')),null);
  const docs=orderedServer('stars');docs.hold=false;docs.put(PROGRAM,{pinned_at:1});
  const stars=load(docs).marks.kind('stars');await settle();
  assert.equal(await stars.set(SKEY,{}),true);
  const docReceipt=stars.receipt();
  assert.equal(docReceipt.kind,'stars');assert.equal(docReceipt.state,'confirmed');
  assert.equal(docReceipt.previousValues[SKEY],null);
  const docUndone=await stars.undo(docReceipt);
  assert.equal(docUndone.ok,true);
  assert.equal(stars.has(SKEY),false,'document Undo restores the captured absence');
});

test('U17 a lost chunk ACK is reconciled once and an uncertain chunk stays honest',async()=>{
  const {reader,reads}=capturedFixture();reads.watch(key('u10_0'));await settle();
  reader.plan({lane:'ack',path:'/api/marks/round-reads',fail:'lost after commit'});
  const receipt=await reads.setMany(setters(2001));
  assert.equal(receipt.chunks[0].reconciled,true);assert.equal(receipt.ok,true);
  assert.equal(postRequests(reader).length,2,'the second chunk continues; the lost ACK is not resent');
  const uncertain=capturedFixture();
  uncertain.reads.watch(key('u10_0'));await settle();
  uncertain.reader.plan({lane:'ack',path:'/api/marks/round-reads',fail:'lost after commit'});
  uncertain.reader.plan({path:'/api/marks/round-reads',lane:'auxiliary',fail:'reconciliation unavailable'});
  const held=await uncertain.reads.setMany(setters(1));
  assert.equal(held.ok,false);assert.equal(held.disposition,'uncertain');
  assert.equal(held.chunks[0].state,'uncertain');
});

test('U17 pane restart and a new generation keep committed keys',async()=>{
  const fake=orderedServer('round-reads',{sharded:true});fake.hold=false;
  const first=load(fake),reads=first.marks.kind('round-reads');
  reads.watch(key('msg_a'));await settle();
  assert.equal(await reads.set(key('msg_a'),true),true);
  reads.watch(key('msg_b',OTHER));await settle();
  reads.watch(key('msg_a'));await settle();
  assert.equal(reads.explicit(key('msg_a')).read,true,'a new generation does not drop the committed key');
  const restarted=load(fake).marks.kind('round-reads');
  restarted.watch(key('msg_a'));await settle();
  assert.equal(restarted.explicit(key('msg_a')).read,true,'a reloaded pane sees the same keys');
});

test('U17 two tabs keep their own order fence over one store',async()=>{
  const fake=orderedServer('stars');fake.alwaysFull=true;fake.hold=false;fake.put(PROGRAM,{pinned_at:1,mark:'keep'});
  const desktop=load(fake).marks.kind('stars'),phone=load(fake).marks.kind('stars');
  await settle();
  assert.equal(desktop.get(PROGRAM).mark,'keep');assert.equal(phone.get(PROGRAM).mark,'keep');
  fake.hold=true;
  const late=phone.refresh();
  await tick();
  fake.restore(PROGRAM,{pinned_at:1,mark:null});
  const fresh=phone.refresh();
  await tick();
  await fake.drainNewest();
  await Promise.all([late,fresh]);
  assert.equal(phone.get(PROGRAM).mark,null,'the phone does not repaint the older full reply');
  assert.equal(desktop.get(PROGRAM).mark,'keep','the desktop keeps the snapshot it already adopted');
});

test('U17 an unrelated background operation survives watch and dispose',async()=>{
  const fake=orderedServer('round-reads',{sharded:true});fake.hold=false;
  const {marks}=load(fake),reads=marks.kind('round-reads');
  reads.watch(key('msg_a'));await settle();
  fake.hold=true;
  const done=reads.setMany({[key('msg_a')]:true});
  const stop=reads.subscribe(()=>{});
  stop();
  reads.watch(key('msg_b',OTHER));
  await fake.drainNewest();
  const receipt=await done;
  assert.equal(receipt.ok,true);assert.equal(receipt.session,SESSION);
  assert.equal(fake.requests.filter(r=>r.method==='POST').at(-1).body.session,SESSION,'dispose and watch did not drop the accepted operation');
});

test('U17 MN5 deterministic schedule: two writers reply, then the older refresh is released last',async()=>{
  const clock=makeClock({now:1_700_000_000_000});
  const schedule=[];
  const fake=orderedServer('view-saved');
  const {marks}=load(fake),saved=marks.kind('view-saved');
  await fake.drainNewest();
  fake.put(VIEW,{note:'base',saved:1});
  const writerA=saved.set(VIEW,{entries:trailOf(),cursor:0,note:'A'});
  const writerB=saved.set(VIEW,{entries:trailOf(),cursor:0,note:'B'});
  const refresh=saved.refresh();
  clock.setTimeout(()=>schedule.push('release-newest'),10);
  clock.setTimeout(()=>schedule.push('release-older'),30);
  await clock.advance(10);
  assert.deepEqual(schedule,['release-newest']);
  const newest=fake.waiters.pop();newest();await settle();
  await clock.advance(20);
  assert.deepEqual(schedule,['release-newest','release-older']);
  await fake.drainNewest();
  assert.deepEqual(await Promise.all([writerA,writerB]),[true,true]);
  await refresh;
  assert.equal(saved.get(VIEW).note,'B','server order of the two writers sticks; the older refresh does not repaint A');
  assert.deepEqual(fake.requests.filter(r=>r.method==='POST').slice(-2).map(r=>r.body.set[VIEW].note),['A','B']);
});

// W2: a keyed versions reply carries no list. It must not flip the kind to unavailable or fence out a newer list GET
// already in flight. Red at e062d749: status unavailable, previous note kept, quiet line shown.
async function versionsLookup(name,entity){
  let release;const held=new Promise(done=>{release=done;});
  let phase='old';
  const fetch=async(url)=>{
    const u=new URL(url,'http://pane.test');
    const reply=(code,data)=>({ok:code<400,status:code,text:async()=>JSON.stringify(data)});
    if(u.searchParams.has('versions'))return reply(200,{schemaVersion:1,kind:name,entityKey:entity,current:'Newer note',snapshotRevision:'r2',versions:[{id:'v2',text:'Newer note'}],versionCount:1});
    if(phase==='old')return reply(200,{schemaVersion:1,kind:name,revision:'r1',entries:{[entity]:{note:'Previous note'}}});
    const shot={schemaVersion:1,kind:name,revision:'r2',entries:{[entity]:{note:'Newer note'}}};
    await held;return reply(200,shot);
  };
  const {marks,ctx}=load({fetch});
  const notes=[];
  ctx.opcMarksNote=(text,error)=>{notes.push({textContent:text,error});};ctx.document.body.append=node=>{notes.push(node);};
  ctx.document.createElement=()=>({dataset:{},setAttribute(){},hidden:true,style:{},className:'',textContent:''});
  const api=marks.kind(name);
  await settle();
  assert.equal(api.get(entity).note,'Previous note',name);
  assert.equal(api.status(),'ok',name);
  phase='newer';
  const pending=api.refresh();
  await tick();
  const versions=await api.lookup({key:entity,versions:'1'});
  assert.equal(versions.ok,true,name);
  assert.equal(versions.status,200,name);
  assert.equal(versions.error,'',name);
  assert.equal(versions.data.current,'Newer note',name);
  release();
  await pending;
  const banner=notes.find(node=>node.className==='opc-marks-quiet');
  assert.equal(api.status(),'ok',name+' status stays ok');
  assert.equal(api.available,true,name);
  assert.equal(api.get(entity).note,'Newer note',name+' adopts the newer list');
  assert.notEqual(banner?.textContent,'Marks unavailable — showing the last list',name+' versions open is not a failed list');
}
test('U17 a versions lookup leaves session-notes status and adopts the newer list already in flight',()=>versionsLookup('session-notes',SKEY));
test('U17 a versions lookup leaves view-saved status and adopts the newer list already in flight',()=>versionsLookup('view-saved',VIEW));

test('U17 a keyed versions 404 does not make the kind gone and a list lookup is still adopted',async()=>{
  let mode='list';
  const fetch=async url=>{
    const u=new URL(url,'http://pane.test');
    const reply=(code,data)=>({ok:code<400,status:code,text:async()=>JSON.stringify(data)});
    if(u.searchParams.has('versions'))return reply(404,{schemaVersion:1,status:'missing',error:'no such note'});
    if(mode==='one')return reply(200,{schemaVersion:1,kind:'view-roots',revision:'r9',limit:30,limits:[30],notedMax:null,entries:{[VIEW]:{note:'opened',count:1}},opened:{key:'node:ap:ROOT01',entries:[{id:1,handle:'[ap:ROOT01]'}],cursor:0}});
    return reply(200,{schemaVersion:1,kind:'session-notes',revision:'r1',entries:{[SKEY]:{note:'kept'}}});
  };
  const {marks}=load({fetch}),notes=marks.kind('session-notes');
  await settle();
  assert.equal(notes.get(SKEY).note,'kept');
  const missing=await notes.lookup({key:SKEY,versions:'1'});
  assert.equal(missing.ok,false);
  assert.equal(missing.status,404);
  assert.equal(notes.gone(),false,'a keyed 404 is a missing note, not a missing kind');
  assert.equal(notes.status(),'ok');
  assert.equal(notes.get(SKEY).note,'kept');
  mode='one';
  const roots=marks.kind('view-roots');
  await settle();
  const one=await roots.lookup({key:'node:ap:ROOT01'});
  assert.equal(one.ok,true);
  assert.equal(one.data.opened.key,'node:ap:ROOT01');
  assert.equal(roots.get(VIEW).note,'opened','a lookup that carries the list is still adopted');
  assert.equal(roots.status(),'ok');
});

test('P4.26 the actual marks client decides marked and unmarked rounds', async()=>{
  const {makeScaleFixture}=require('./conversation-harness.cjs');
  const {projectEvent}=require('../static/conversation-row.js');
  const sample=makeScaleFixture({source:'host-stored',rows:6});
  const [,old,alsoOld,recent,,unmarked]=sample.events;
  const olderKey=old.star.key, recentKey=recent.star.key;
  const fake=server({since:recent.time}),{marks}=load(fake),reads=marks.kind('round-reads');
  fake.shards.set(sample.sessionKey,{[olderKey]:{read:false,at:1},[recentKey]:{read:true,at:2}});
  reads.watch(olderKey);await settle();
  const peek=await reads.peek(sample.sessionKey);
  const items=sample.events.map(event=>{
    const {round,rowId,semanticKind,prose}=projectEvent(event,{backend:'claude',history:false});
    return {...round,seq:event.seq,rowId,semanticKind,hasProse:prose.hasProse,shown:round.content};
  });
  const ctx={setTimeout,clearTimeout};vm.runInNewContext(seenSource,ctx);
  const win={frameElement:null,IntersectionObserver:class {observe(){}}};
  const tracker=ctx.opcSeenLatest.create({ownerDocument:{hidden:false,defaultView:win},getClientRects:()=>[{}]});
  const s=tracker.rounds(sample.sessionKey,items,{epoch:sample.epoch,reads});
  assert.deepEqual(plain(s.rounds.filter(e=>e.info.readKey).map(e=>[e.info.readKey,e.read])),
    [[olderKey,false],[alsoOld.star.key,true],[recentKey,true],[unmarked.star.key,false]]);
  assert.equal(s.total,2);
  assert.equal(ctx.opcSeenLatest.unread(items,{reads:peek}),2);
  assert.equal(reads.explicit(alsoOld.star.key),null);
  assert.equal(reads.explicit(unmarked.star.key),null);
  const unknown=server({since:null}),readUnknown=load(unknown).marks.kind('round-reads');
  readUnknown.watch(unmarked.star.key);await settle();
  assert.equal(readUnknown.since(),null);
  assert.equal(tracker.rounds(sample.sessionKey,items,{epoch:sample.epoch,reads:readUnknown}).total,0);
  assert.equal(fake.requests.filter(r=>r.method==='POST').length,0);
  assert.equal(unknown.requests.filter(r=>r.method==='POST').length,0);
});

test('P4.29 unavailable marks keep last good values and read controls', async()=>{
  const fake=server({since:100}),{marks}=load(fake),reads=marks.kind('round-reads');
  const selected=key('fixture-first'), neighbour=key('fixture-next');
  fake.shards.set(SESSION,{[selected]:{read:true,at:1},[neighbour]:{read:false,at:2}});
  reads.watch(selected);await settle();
  assert.equal(reads.status(),'ok');
  const before=[selected,neighbour].map(item=>plain(reads.explicit(item)));
  fake.fail=503;
  await reads.refresh();await settle();
  assert.equal(reads.status(),'unavailable');
  assert.equal(reads.available,true);
  assert.equal(reads.gone(),false);
  assert.deepEqual([selected,neighbour].map(item=>plain(reads.explicit(item))),before);
  assert.deepEqual([reads.isRead(selected,150),reads.isRead(neighbour,50)],[true,false]);
  fake.fail=null;fake.bump();
  await reads.refresh();await settle();
  assert.equal(reads.status(),'ok');
  assert.equal(fake.requests.filter(r=>r.method==='POST').length,0);
});

// ---- T3-P2a: the five retained client hooks, exercised end to end against a stateful server that can hold its
// acknowledgement. The client keeps its old order: the projection paints at once, and a write's reply owns the document
// when it lands. (The immutable acceptance mock answers every request with entries: {} and still expects the projection
// to survive; that mock is wrong, and these tests record the real contract: an authoritative empty document wins.)
function gate() { let release; const promise = new Promise(done => { release = done; }); return {promise, release}; }

test('the client carries the server\'s marks descriptors: cadence, batch limits and entity patterns, not a mirror',()=>{
  const payload=getMetadata(),{marks}=load(echoServer());
  assert.equal(marks.CADENCE_MS,payload.marks.cadence_ms);
  assert.deepEqual(plain(marks.entityPatterns()),payload.marks.entity_patterns);
  assert.equal(payload.marks.batch_limit,2000,'the server still declares the page\'s batch limit');
});

function echoServer(stamp = value => value) {
  const entries = {}, requests = []; let revision = 0, hold = null, empty = false;
  const doc = () => ({schemaVersion: 1, revision: String(revision), entries: empty ? {} : JSON.parse(JSON.stringify(entries))});
  async function fetch(url, init = {}) {
    const u = new URL(url, 'http://pane.test'), method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : null;
    requests.push({method, url: u.pathname, body});
    if (hold) await hold;
    const reply = data => ({ok: true, status: 200, text: async () => JSON.stringify(data)});
    if (method === 'GET') return reply(doc());
    // item-favorites writes one flat record ({schemaVersion, key, …fields}); every other document kind sends {set}.
    const changes = body.set || {[body.key]: (() => { const {schemaVersion, key, ...fields} = body; return fields; })()};
    for (const [key, value] of Object.entries(changes)) {
      if (value === null) delete entries[key];
      else entries[key] = stamp(value, entries[key]);
    }
    revision++;
    return reply(doc());
  }
  return {fetch, requests, entries, set hold(value) { hold = value; }, set empty(value) { empty = value; },
    posts: () => requests.filter(request => request.method === 'POST')};
}

test('view-saved hook: a saved view paints while the POST is held, then the acknowledged view replaces it', async()=>{
  const fake = echoServer((value) => ({...value, saved: 501})), {marks} = load(fake), saved = marks.kind('view-saved');
  await settle();
  const held = gate(); fake.hold = held.promise;
  const done = saved.set('view:vw_12345678', {name: 'Test View', note: 'Hello'});
  assert.deepEqual(plain(saved.get('view:vw_12345678')), {name: 'Test View', note: 'Hello'}, 'the projection paints at once');
  fake.hold = null; held.release();
  assert.equal(await done, true);
  assert.deepEqual(plain(saved.get('view:vw_12345678')), {name: 'Test View', note: 'Hello', saved: 501},
    'the server\'s acknowledged entry is adopted');
});

test('session-notes hook: a note paints while the POST is held, then the acknowledged note replaces it', async()=>{
  const key = 'session:claude:cc-11111111-2222-4333-8444-555555555555';
  const fake = echoServer((value) => ({...value, updated: 601})), {marks} = load(fake), notes = marks.kind('session-notes');
  await settle();
  const held = gate(); fake.hold = held.promise;
  const done = notes.set(key, {note: 'Note text'});
  assert.deepEqual(plain(notes.get(key)), {note: 'Note text'}, 'the projection paints at once');
  fake.hold = null; held.release();
  assert.equal(await done, true);
  assert.deepEqual(plain(notes.get(key)), {note: 'Note text', updated: 601}, 'the server\'s acknowledged entry is adopted');
});

test('model-choices hook: saved rides along, pinned/used/variant keep their handling, the acknowledged entry replaces it', async()=>{
  const fake = echoServer((value, old) => ({...(old || {pinned: false}), ...value, savedAt: 701})),
    {marks} = load(fake), models = marks.kind('model-choices');
  await settle();
  const key = 'model:openai/gpt-6', held = gate(); fake.hold = held.promise;
  const done = models.set(key, {saved: true});
  assert.deepEqual(plain(models.get(key)), {pinned: false, saved: true}, 'saved is a plain field and rides along');
  fake.hold = null; held.release();
  assert.equal(await done, true);
  assert.deepEqual(plain(models.get(key)), {pinned: false, saved: true, savedAt: 701}, 'the acknowledged entry is adopted');
  const second = gate(); fake.hold = second.promise;
  const later = models.set(key, {used: true, variant: 'high'});
  const used = models.get(key);
  assert.equal(typeof used.usedAt, 'number', 'used stamps its own time');
  assert.equal(used.variant, 'high', 'variant rides with used');
  fake.hold = null; second.release();
  await later;
  const pinned = gate(); fake.hold = pinned.promise;
  const third = models.set(key, {pinned: true});
  assert.equal(models.get(key).pinned, true);
  assert.equal(models.get(key).variant, 'high', 'a later pinned command keeps the variant');
  fake.hold = null; pinned.release();
  await third;
});

test('item-tags hook: an add paints its tag list while the POST is held, then the acknowledged entry replaces it', async()=>{
  const key = 'item:opencode:ses_abc@m1';
  const fake = echoServer((value, old) => {
    if (Array.isArray(value.tags)) return {tags: [...value.tags], updated: 801};
    const gone = new Set(value.remove || []), tags = (old?.tags || []).filter(id => !gone.has(id));
    for (const id of value.add || []) if (!tags.includes(id)) tags.push(id);
    return {tags, updated: 801};
  }), {marks} = load(fake), tags = marks.kind('item-tags');
  await settle();
  const held = gate(); fake.hold = held.promise;
  const done = tags.set(key, {add: ['tag_a']});
  assert.deepEqual(plain(tags.get(key)), {tags: ['tag_a']}, 'the projection paints at once');
  fake.hold = null; held.release();
  assert.equal(await done, true);
  assert.deepEqual(plain(tags.get(key)), {tags: ['tag_a'], updated: 801}, 'the server\'s acknowledged entry is adopted');
});

test('item-favorites hooks: a star paints pending, writeBody sends the flat key, the acknowledged row clears pending', async()=>{
  const key = 'item:opencode:ses_abc@m1';
  const fake = echoServer((value) => ({starred: value.starred === true,
    ...(value.ref ? {ref: value.ref} : {}), ...(value.label ? {label: value.label} : {}), at: 901})),
    {marks} = load(fake), fav = marks.kind('item-favorites');
  await settle();
  const held = gate(); fake.hold = held.promise;
  const done = fav.set(key, {starred: true, ref: 'ref1', label: {title: 'T'}});
  assert.deepEqual(plain(fav.get(key)), {starred: true, pending: true}, 'the star paints at once');
  fake.hold = null; held.release();
  assert.equal(await done, true);
  assert.equal(fake.posts().at(-1).body.key, key, 'writeBody flattens the key into the body');
  assert.deepEqual(plain(fav.get(key)), {starred: true, ref: 'ref1', label: {title: 'T'}, at: 901},
    'the server\'s acknowledged row replaces the pending paint');
});

test('an authoritative empty document removes the optimistic entry: the reply owns the document', async()=>{
  const fake = echoServer(), {marks} = load(fake), saved = marks.kind('view-saved');
  await settle();
  fake.empty = true;
  assert.equal(await saved.set('view:vw_87654321', {name: 'Gone'}), true);
  assert.equal(saved.get('view:vw_87654321'), null, 'the empty reply is the document; the projection does not survive it');
});
