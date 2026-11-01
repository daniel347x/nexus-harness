// marks.js (the marks layer's browser client) offline: a VM, a fake /api/marks/round-reads and inert timers. No browser,
// server or Library is touched. Also the rounds engine's read state over that client (seen-latest.js rounds, reads).
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const marksSource=fs.readFileSync(path.join(__dirname,'../static/marks.js'),'utf8');
const seenSource=fs.readFileSync(path.join(__dirname,'../static/seen-latest.js'),'utf8');
const SESSION='claude:cc-11111111-2222-4333-8444-555555555555',OTHER='opencode:ses_abcdefgh';
const key=(m,s=SESSION)=>'item:'+s+'@'+m;
const plain=value=>JSON.parse(JSON.stringify(value));
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function settle(n=6){for(let i=0;i<n;i++)await tick();}

// A fake server: one shard per session, since fixed; fail/hold switches; every request recorded.
function server({since=100,status=200}={}) {
  const shards=new Map(),requests=[];let revision=0,fail=null,hold=null;
  const doc=session=>({schemaVersion:1,kind:'round-reads',session,since,revision:String(revision),reads:{...(shards.get(session) || {})}});
  async function fetch(url,init={}) {
    const u=new URL(url,'http://pane.test');requests.push({method:init.method || 'GET',url:u.pathname+u.search,body:init.body?JSON.parse(init.body):null});
    if(hold)await hold;
    const reply=(code,data)=>({ok:code<400,status:code,text:async()=>JSON.stringify(data)});
    if(status!==200)return reply(status,{schemaVersion:1,status:'missing',error:'no such route'});
    if(fail)return reply(fail,{schemaVersion:1,status:'read-failure',error:'store write failed'});
    if((init.method || 'GET')==='GET') {
      const of=u.searchParams.get('of'),session=of.slice(5,of.lastIndexOf('@'));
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

test('setMany answers the previous explicit values for Undo and splits above 2000 keys',async()=>{
  const fake=server(),{marks}=load(fake),reads=marks.kind('round-reads');
  reads.watch(key('msg_a'));await settle();
  await reads.set(key('msg_a'),false);
  const keys=Array.from({length:2001},(_,i)=>key('msg_'+i));
  const previous=await reads.setMany(Object.fromEntries([...keys,key('msg_a')].map(k=>[k,true])));
  assert.equal(previous[key('msg_a')],false);assert.equal(previous[key('msg_7')],null);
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
  assert.equal(count({reads}).total,0);assert.deepEqual(plain(previous),{[key('r2')]:null});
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
  const notes=[];ctx.document.body.append=node=>{notes.push(node);};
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
