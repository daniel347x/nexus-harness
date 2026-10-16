// Round 9b · Dan's silent history gap (Manager-Session-184, ~17:50): after the "handle expired"
// recovery the view stopped at 16:18 with Following lit, and new turns appended after a 1 h 29 min hole.
// Root cause, reproduced here against a facade-like server: (1) an expired handle froze the view while
// Following stayed lit; (2) while paused (or a cold index still draining) new pages kept arriving and the
// 200-row trim evicted everything EXCEPT the reading anchor, leaving it as an island above the live tail.
// The fix keeps one contiguous run of rows (server positions, end-only trimming) and never ends silently.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(process.env.HISTORY_TEST_SOURCE || path.join(__dirname,'../static/sessions.js'),'utf8');
const shared=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-record-text.js'),'utf8');
const core=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'),'utf8');
const env=x=>({schemaVersion:1,backend:'claude',...x});

// The facade's paging contract: positions in one growing row list; a cold index drains `drain` rows per
// request (status indexing, continuation at the indexed end); a pane-server restart re-issues every handle.
function server({drain=100000,positions=true}={}) {
  const s={rows:[],gen:1,indexed:0,cold:false,drain,listed:true,shift:0};
  s.add=n=>{for(let i=0;i<n;i++)s.rows.push({n:s.rows.length,time:1792090000+60*s.rows.length});};
  s.restart=()=>{s.gen++;s.indexed=0;s.cold=true;};
  // A reply streaming into the newest row: no UUID until it is final (like a host partial row).
  s.stream=text=>{const r=s.rows.at(-1);r.partial=true;r.text=text;};
  s.finish=text=>{const r=s.rows.at(-1);r.partial=false;r.text=text;};
  const refs=()=>({sessionRef:'sess'+s.gen,scopeRef:'scope'+s.gen});
  s.row=()=>({...refs(),uuid:'e524faa7-d4db-4719-b7de-133d7481daf9',executionId:'cc-e524faa7-d4db-4719-b7de-133d7481daf9',generation:1,role:'Manager',displayRole:'manager',
    source:'host',title:'Manager-Session-184',sessionLabel:'Manager-Session-184',cwd:'/r/manager-sessions',state:'ready',lifecycle:'live',createdAt:1792086607,
    capabilities:{nativeInput:true,controls:true,subagents:true},scopes:[{scopeRef:refs().scopeRef,label:'main'}]});
  const stale={__status:409,body:env({status:'stale',error:'host handle expired; reselect'})};
  // s.shift > 0 renumbers every row after a restart (new code building rows differently): the
  // positions on screen then name different messages.
  const ev=(r,i)=>({recordRef:'g'+s.gen+'r'+(i+s.shift),uuid:r.partial?null:'u'+r.n,scope:'main',kind:r.n%7===0?'user':'assistant',status:r.partial?'partial':'stored',
    partial:!!r.partial,text:r.text ?? 'row '+r.n,calls:[],time:r.time,...(positions?{seq:i+s.shift}:{})});
  s.reads=[];
  s.handle=url=>{
    const q=new URLSearchParams(url.split('?')[1] || '');
    if(url.startsWith('/api/claude/sessions'))return env({sessions:s.listed?[s.row()]:[],status:'complete',hasMore:false});
    if(url.startsWith('/api/claude/subagents'))return q.get('sessionRef')===refs().sessionRef?env({sessions:[],hasMore:false,status:'complete'}):stale;
    if(url==='/api/tool-selection')return env({epoch:'mail',revision:1,selection:null});
    if(url==='/api/claude/index-override'){s.overrides=(s.overrides||0)+1;s.limit=null;return env({status:'lifted',executionId:s.row().executionId,eventLimit:null,memoryBound:false});}
    if(!url.startsWith('/api/claude/events'))throw new Error('No live network: '+url);
    if(q.get('sessionRef')!==refs().sessionRef)return stale;
    s.indexed=Math.min(s.rows.length,s.indexed+(s.cold?s.drain:1e9));if(s.indexed===s.rows.length)s.cold=false;
    if(s.limit)s.indexed=Math.min(s.indexed,s.limitAt);
    const indexing=!s.limit && s.indexed<s.rows.length,cursor=q.get('cursor'),from=q.get('fromSeq');let start=0;
    if(cursor){const [,g,at]=cursor.split('_');if(Number(g)!==s.gen)return stale;start=Number(at);}
    if(from!==null){if(cursor || q.get('leafRef'))throw new Error('fromSeq mixed with a cursor/leaf');start=Math.min(Math.max(0,Number(from)-s.shift),s.indexed);}
    s.reads.push(from!==null?'from:'+from:cursor?'cursor':'first');
    const end=Math.min(s.indexed,start+100),more=end<s.indexed || indexing,next=mode=>'c_'+s.gen+'_'+end+'_'+mode+'_'+s.indexed;
    return env({...refs(),fileEpoch:'epoch'+s.gen,leafRef:'leaf'+s.gen,targetRef:'target'+s.gen,events:s.rows.slice(start,end).map((r,i)=>ev(r,start+i)),
      hasMore:more,nextCursor:more?next('forward'):null,deltaCursor:next('delta'),indexingContinuation:indexing && end===s.indexed?next('forward'):null,
      status:s.limit?'index-limit':indexing?'indexing':'complete',indexLimit:s.limit||null,change:'snapshot',branches:[],source:'host',liveState:{state:'ready'}});
  };
  return s;
}
function fixture(srv) {
  const nodes=new Map();let clock=1792100000000;
  class Node {
    constructor(tag='div'){this.tag=tag;this.children=[];this.parentNode=null;this.content='';this.attributes={};this.dataset={};this.value='';this.scrollTop=0;this.clientHeight=100;this.listeners={};
      this.style={setProperty:(k,v)=>this.attributes[k]=v};const cls=new Set();this.classList={add:x=>cls.add(x),remove:x=>cls.delete(x),toggle:(x,on)=>{if(on===undefined)on=!cls.has(x);on?cls.add(x):cls.delete(x);},contains:x=>cls.has(x)};}
    set textContent(v){this.content=v;this.replaceChildren();}get textContent(){return this.content+this.children.map(x=>x.textContent).join('');}
    append(...items){for(const x of items){if(x.tag==='fragment'){this.append(...[...x.children]);continue;}x.remove();x.parentNode=this;this.children.push(x);}}
    prepend(x){x.remove();x.parentNode=this;this.children.unshift(x);}
    insertBefore(x,next){x.remove();x.parentNode=this;this.children.splice(next?this.children.indexOf(next):this.children.length,0,x);}
    replaceChildren(...items){for(const x of this.children)x.parentNode=null;this.children=[];this.append(...items);}
    remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
    setAttribute(k,v){this.attributes[k]=v;}getAttribute(k){return this.attributes[k];}addEventListener(n,f){this.listeners[n]=f;}
    get scrollHeight(){return this.id==='history-viewport'?el('history-events').children.length*100:100;}
    getBoundingClientRect(){const top=this.parentNode?.id==='history-events'?this.parentNode.children.indexOf(this)*100-el('history-viewport').scrollTop:0;return {top,bottom:top+100};}
    get offsetParent(){return 1;}
  }
  const el=id=>{if(!nodes.has(id)){const node=new Node();node.id=id;nodes.set(id,node);}return nodes.get(id);};
  const doc={hidden:false,activeElement:null,getElementById:el,createElement:t=>new Node(t),createDocumentFragment:()=>new Node('fragment'),getSelection:()=>null,addEventListener(){}};
  const context={Date:class extends Date{static now(){return clock;}},TextEncoder,TextDecoder,AbortController,URLSearchParams,Response,setTimeout:(f,ms)=>ms===0?queueMicrotask(f):0,clearTimeout(){},setInterval(){},
    BroadcastChannel:class{postMessage(){}},fetch:async url=>{
      if(url.startsWith('/api/opencode/'))return new Response(JSON.stringify({schemaVersion:1,backend:'opencode',status:'unavailable',error:'offline',sessions:[]}));
      const d=srv.handle(url);return d.__status?new Response(JSON.stringify(d.body),{status:d.__status}):new Response(JSON.stringify(d));}};
  vm.runInNewContext(shared+'\n'+core+'\n'+source,context);
  const api=context.opcClaudeHistory.create(doc);
  const tick=async(n=1)=>{for(let i=0;i<n;i++){clock+=700;await api.poll();await new Promise(r=>setImmediate(r));}};
  return {api,el,doc,tick,now:()=>clock};
}
// The resident rows' positions, in screen order.
const resident=f=>f.api.state.order.map(k=>Number(String(k).replace(/^g\d+r/,'')));
function assertContiguous(f,label) {
  const r=resident(f);
  for(let i=1;i<r.length;i++)assert.equal(r[i],r[i-1]+1,label+': rows '+r[i-1]+' → '+r[i]+' with nothing between (a silent gap)');
  return r;
}
const pressed=f=>f.el('history-follow').getAttribute('aria-pressed')==='true';

test('FMPZO7 (a) · a pane-server restart mid-reply while Following: the cut-off reply completes in place, nothing lost, doubled or marked stale',async()=>{
  const srv=server({drain:40});srv.add(250);srv.stream('The Manager is writing a long reply and has got as far as');
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(20);
  assert.equal(resident(f).at(-1),249);assert.ok(pressed(f));
  const streaming=f.api.state.rows.get(f.api.state.order.at(-1));
  assert.match(streaming.node.textContent,/has got as far as$/);
  // The pane server restarts (every handle re-issued) while the reply finishes and 30 more turns arrive.
  srv.restart();srv.finish('The Manager is writing a long reply and has got as far as the end of it.');srv.add(30);
  for(let i=0;i<30 && f.api.state.order.length && resident(f).at(-1)<279;i++){await f.tick();
    assert.equal(f.api.state.blocked,false,'void handles never stop the view');assert.equal(f.api.state.resyncWarn,null,'no orange line while the resync works');
    assert.notEqual(f.el('history-edge').dataset.kind,'stale');assert.notEqual(f.el('history-follow-label').textContent,'Not updating');}
  assert.equal(f.api.state.session.sessionRef,'sess2','fresh handles, acquired by the page itself');
  assert.ok(srv.reads.some(r=>r.startsWith('from:')),'the window was read again by position');
  const rows=assertContiguous(f,'after the resync');assert.equal(rows.at(-1),279);
  assert.equal(new Set(rows).size,rows.length,'no row doubled');
  // The very node that was cut off mid-sentence now carries the whole reply, under its fresh handle.
  assert.equal(f.api.state.rows.get(f.api.state.order[rows.indexOf(249)]),streaming,'the same row continues in place');
  assert.match(streaming.node.textContent,/the end of it\.$/);
  assert.ok(pressed(f),'Following stays lit');assert.equal(f.el('history-edge').hidden,true);
  srv.add(3);await f.tick(2);assert.equal(assertContiguous(f,'live tail').at(-1),282);
});

test('FMPZO7 · Reconnect stays a deliberate full reload with fresh handles, landing at the newest turn',async()=>{
  const srv=server();srv.add(150);
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(5);
  srv.restart();srv.add(10);
  f.el('inspect-status').textContent='Inspect not accepted: host handle expired; reselect · Click deliberately to retry.';
  await f.api.reconnect();assert.equal(f.api.state.session.sessionRef,'sess2');assert.equal(f.api.state.blocked,false);
  assert.match(f.el('inspect-status').textContent,/^Inspect selects one held call/);assert.match(f.el('sessions-notice').textContent,/Reconnected: Manager-Session-184/);
  await f.tick(10);assert.equal(assertContiguous(f,'after Reconnect').at(-1),159);assert.ok(pressed(f));
});

test('FMPZO7 (b) · a restart while Dan reads row 20: the reading position and the rows on screen stay exactly as they were',async()=>{
  const srv=server();srv.add(200);
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(5);
  f.api.setFollow(false,{byScroll:true});const viewport=f.el('history-viewport');viewport.scrollTop=2000;
  const before=resident(f),nodes=f.api.state.order.map(k=>f.api.state.rows.get(k).node);
  srv.restart();await f.tick(6);
  assert.equal(f.api.state.resync,null,'resynced');assert.equal(f.api.state.session.sessionRef,'sess2');
  assert.deepEqual(resident(f),before);assert.equal(viewport.scrollTop,2000,'the reading position never moved');
  assert.deepEqual(f.api.state.order.map(k=>f.api.state.rows.get(k).node),nodes,'the same nodes, re-keyed in place');
  assert.equal(f.api.state.follow,false);assert.equal(f.el('history-edge').hidden,true);
  // Earlier pages still load after the resync (by position: the old checkpoints are gone).
  srv.add(0);await f.api.loadOlder();assert.equal(resident(f)[0],0);
});

test('FMPZO7 (c) · rows renumbered by new code after the restart: the check fails and the full reload runs with a neutral notice, never a gap',async()=>{
  const srv=server();srv.add(150);
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(5);
  srv.restart();srv.shift=1;await f.tick(6);
  assert.match(f.el('sessions-notice').textContent,/Reloaded Manager-Session-184 after the pane server restarted \(row \d+ is a different message now\)/);
  assert.equal(f.el('sessions-notice').dataset.error,'false','a neutral notice, not a warning');
  assert.equal(f.api.state.blocked,false);assert.equal(f.api.state.resyncWarn,null);
  await f.tick(5);const rows=assertContiguous(f,'after the fallback reload');assert.equal(rows.at(-1),150);assert.ok(pressed(f));
});

test('FMPZO7 (d) · the conversation is gone after the restart: the orange line is the only warning, it keeps retrying and clears by itself',async()=>{
  const srv=server();srv.add(120);
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(5);
  srv.restart();srv.listed=false;
  for(let i=0;i<20 && !f.api.state.resyncWarn;i++)await f.tick();
  assert.match(f.api.state.resyncWarn,/Manager-Session-184 is no longer listed/);
  assert.equal(f.el('history-edge').dataset.kind,'stale');assert.match(f.el('history-edge').textContent,/Not updating since .*no longer listed · still retrying by itself/);
  assert.equal(pressed(f),false);assert.equal(f.el('history-follow-label').textContent,'Not updating');
  assert.equal(f.el('history-edge').children.some(c=>c.textContent==='⟳ Reconnect'),true);
  srv.listed=true;srv.add(5);
  for(let i=0;i<40 && f.api.state.resync;i++)await f.tick();
  assert.equal(f.api.state.resync,null);assert.equal(f.api.state.resyncWarn,null);assert.equal(f.el('history-edge').dataset.kind==='stale',false);
  await f.tick(5);assert.equal(assertContiguous(f,'after the conversation came back').at(-1),124);assert.ok(pressed(f));
});

test('FMPZO7 (e) · a cold index after the restart: a quiet wait under "Loading newer messages", then the view continues',async()=>{
  const srv=server({drain:25});srv.add(300);
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(40);
  assert.equal(resident(f).at(-1),299);
  // What the line under the newest message says while each read of the cold index is in flight.
  const shown=[],handle=srv.handle;srv.handle=url=>{if(url.includes('fromSeq='))shown.push([f.el('history-edge').dataset.kind,f.el('history-follow-label').textContent]);return handle(url);};
  srv.restart();await f.tick(1);
  for(let i=0;i<60 && f.api.state.resync;i++){await f.tick();assert.equal(f.api.state.resyncWarn,null);assert.equal(f.api.state.blocked,false);}
  assert.ok(shown.length>1 && shown.every(([kind,label])=>kind==='loading' && label==='Following · loading newer'),'the wait reads as loading, never as a failure: '+JSON.stringify(shown));
  assert.equal(f.api.state.resync,null);assert.equal(assertContiguous(f,'after the cold index').at(-1),299);
  assert.ok(srv.reads.filter(r=>r.startsWith('from:')).length>1,'it read again while the index was still cold');
});

test('the island: paused while more than a window of new turns arrives, the reading position stays and newer turns wait below a visible line',async()=>{
  const srv=server();srv.add(120);
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(5);
  assert.deepEqual([resident(f)[0],resident(f).at(-1)],[0,119]);
  // Dan scrolls up and reads row 20 (it sits at the top of the viewport) while a busy session adds 400
  // turns, a few at a time (each a small delta page): the old trim kept row 20 as an island over the tail.
  f.api.setFollow(false,{byScroll:true});f.el('history-viewport').scrollTop=2000;
  for(let i=0;i<40;i++){srv.add(10);await f.tick(1);}
  const rows=assertContiguous(f,'paused under a flood');
  assert.ok(rows.includes(20),'the row being read stays resident');
  assert.equal(rows.length,200);assert.notEqual(rows.at(-1),519);
  assert.equal(f.el('history-edge').dataset.kind,'behind');assert.match(f.el('history-edge').textContent,/Newer messages are not loaded below this point/);
  assert.match(f.el('history-follow-label').textContent,/Paused.*newer below/);
  // Scrolling to the bottom does not relight Following short of the head; "Jump to latest" gets there, contiguous.
  const viewport=f.el('history-viewport');f.api.state.scrollIntent=f.now();viewport.scrollTop=viewport.scrollHeight;viewport.listeners.scroll();await f.tick(1);
  assert.equal(f.api.state.follow,false);assertContiguous(f,'loading on at the bottom');
  const jump=f.el('history-edge').children.find(b=>b.textContent==='Jump to latest');jump.onclick();await f.tick(10);
  const head=assertContiguous(f,'jumped to latest');assert.equal(head.at(-1),519);assert.ok(pressed(f));
});

test('earlier pages read while the window holds the head stay contiguous and keep the live cursors',async()=>{
  const srv=server();srv.add(330);
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(10);
  const before=f.api.state.delta;
  f.api.setFollow(false,{byScroll:true});
  for(let i=0;i<3;i++)await f.api.loadOlder();
  const rows=assertContiguous(f,'after loading earlier pages');assert.equal(rows.length,200);
  assert.ok(f.api.state.next,'the evicted newest rows are reachable again (behind)');
  assert.notEqual(f.api.state.delta,null);assert.equal(typeof before,'string');
  f.api.setFollow(true);await f.tick(10);assert.equal(assertContiguous(f,'back to the head').at(-1),329);
});

test('an older server without positions keeps working (plain append); after a restart it falls back to the full reload',async()=>{
  const srv=server({positions:false});srv.add(150);
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(5);
  assert.equal(f.api.state.rows.size,150);srv.restart();await f.tick(4);
  assert.match(f.el('sessions-notice').textContent,/Reloaded Manager-Session-184 after the pane server restarted \(the rows on screen carry no positions\)/);
  assert.equal(f.api.state.session.sessionRef,'sess2');assert.equal(f.api.state.blocked,false);
});

// Random sequences of what Dan does (scroll, pause, follow, ↑, reload, row click, Reconnect, tab hidden)
// against restarts, cold drains and growth: the window is always one contiguous run, Following is never
// lit on a stopped view, and a view short of the head always says so.
function rng(seed){let s=seed>>>0;return ()=>{s=(s*1664525+1013904223)>>>0;return s/2**32;};}
test('property: random reading against restarts, cold drains and growth never opens a silent gap',async()=>{
  for(let seed=1;seed<=24;seed++) {
    const rand=rng(seed),srv=server({drain:20+Math.floor(rand()*80)});srv.add(150+Math.floor(rand()*300));
    const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(20);
    const viewport=f.el('history-viewport'),trace=[];
    const check=final=>{
      const r=assertContiguous(f,'seed '+seed+' after '+trace.join(','));
      assert.ok(!(pressed(f) && f.api.state.blocked),'seed '+seed+': Following lit on a stopped view');
      assert.equal(f.api.state.blocked,false,'seed '+seed+': a listed conversation never stops after a restart');
      assert.equal(f.api.state.resyncWarn,null,'seed '+seed+': no orange line while the conversation is listed');
      if(final && !f.api.state.blocked && f.el('history-edge').hidden!==false && r.length)assert.equal(r.at(-1),srv.rows.length-1,'seed '+seed+': a silent end short of the head');
    };
    for(let step=0;step<30;step++) {
      const a=Math.floor(rand()*11);trace.push(a);
      if(a===0)srv.add(1+Math.floor(rand()*200));
      else if(a===1)srv.restart();
      else if(a===2){await f.api.list();const p=f.api.browse(f.api.state.inventory[0]);if(rand()<0.5)await p;}
      else if(a===3)f.el('history-reload').onclick();
      else if(a===4){f.api.state.scrollIntent=f.now();viewport.scrollTop=Math.floor(rand()*150);viewport.listeners.scroll();}
      else if(a===5){f.api.state.scrollIntent=f.now();viewport.scrollTop=viewport.scrollHeight;viewport.listeners.scroll();}
      else if(a===6)f.el('history-follow').onclick();
      else if(a===7)f.el('nav-user-prev').onclick();
      else if(a===8)f.doc.hidden=!f.doc.hidden;
      else if(a===9)await f.api.reconnect();
      for(let i=0,n=Math.floor(rand()*6);i<n;i++){await f.tick();check(false);}
      check(false);
    }
    f.doc.hidden=false;await f.tick(60);check(true);
  }
});

test('audit #1: the event bound is a visible warning with Keep indexing, never a silent freeze',async()=>{
  const srv=server();srv.add(120);srv.limitAt=60;
  srv.limit={status:'index-limit',reason:'events',overridable:true,events:250000,eventLimit:250000,
    message:'Later history not indexed: this conversation passed the pane’s 250,000-event index bound (250,000 host events processed). Keep indexing lifts the bound for this session.'};
  const f=fixture(srv);await f.api.list();await f.api.browse(srv.row());await f.tick(4);
  assert.equal(resident(f).at(-1),59);
  const edge=f.el('history-edge');
  assert.equal(edge.hidden,false);assert.equal(edge.dataset.kind,'limit');
  assert.match(edge.textContent,/⚠ Later history not indexed: .*250,000-event index bound/);
  const button=edge.children.find(c=>c.textContent==='Keep indexing');
  assert.ok(button,'the warning offers its way through');
  await button.onclick();await new Promise(r=>setImmediate(r));
  assert.equal(srv.overrides,1);
  assert.match(f.el('sessions-notice').textContent,/Keep indexing: the event bound is lifted for Manager-Session-184/);
  await f.tick(6);
  assert.equal(resident(f).at(-1),119);assert.equal(f.el('history-edge').hidden,true);
  // A memory bound is shown with its reason but offers no override.
  srv.limitAt=125;srv.add(10);srv.limit={status:'index-limit',reason:'memory',overridable:false,message:'Later history not indexed: this conversation reached the pane’s index memory bound (125 rows, 256 MiB of index).'};
  await f.tick(4);
  assert.match(f.el('history-edge').textContent,/memory bound/);
  assert.equal(f.el('history-edge').children.some(c=>c.textContent==='Keep indexing'),false);
});
