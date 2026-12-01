// The browser's Programs list walk (sessions.js list(); line D2 of the Claude host architecture build, [ap:XLGTF3]):
// a first load paints its first page at once, then at most twice a second while it walks, and the whole list the moment
// the walk completes; a refresh matches its pages against one key set per walk, exactly as against the list as it
// stands; and a page may hold more than 100 rows, on the Programs walk and on the live lane (pollHostActivity) alike.
// And the whole-sidebar rebuild every lane asks for (inventory() → sidebarActivity) finds each session's subagents in
// one pass over the list, with the same rows in the same order as before.
//
// Runtime path only: these tests call the exported list()/poll() on the real sessions.js in an inert VM DOM (modeled on
// claude-host-load.test.cjs), with a clock and timers the test moves itself: a zero-delay yield runs as a microtask, as
// in every pane fixture, and any other timer runs only when the test fires it.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const __u13Reader=fs.readFileSync(path.join(__dirname,'../static/conversation-reader.js'),'utf8');
const __u23Selection=fs.readFileSync(path.join(__dirname,'../static/conversation-selection.js'),'utf8');
const conversation=(()=>{const p=path.join(__dirname,'../static/conversation-row.js');return (fs.existsSync(p)?fs.readFileSync(p,'utf8')+'\n':'')+fs.readFileSync(path.join(__dirname,'../static/conversation.js'),'utf8');})();
const source=fs.readFileSync(path.join(__dirname,'../static/sessions.js'),'utf8');
const shared=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-record-text.js'),'utf8');
const core=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'),'utf8');
const env=x=>({schemaVersion:1,backend:'claude',...x});
const host={sessionRef:'host',uuid:'native-uuid',executionId:'cc-native-uuid',storeRef:'store-1',generation:2,role:'worker',source:'host',
  title:'Worker',cwd:'fixture',state:{},capabilities:{},scopes:[{scopeRef:'main',label:'main'}]};
const session=n=>({...host,sessionRef:'host-'+n,uuid:'native-'+n,executionId:'cc-native-'+n,title:'Worker '+n});
const PAINT_MS=500; // sessions.js LIST_PAINT_MS: a first load's repaints, at most two a second
const pageOf=q=>Number((q.get('cursor') || 'page-0').slice('page-'.length));
const paged=(rows,n,last,extra={})=>env({sessions:rows,status:'complete',hasMore:n<last,...(n<last?{nextCursor:'page-'+(n+1)}:{}),...extra});
const noLive=()=>env({sessions:[],status:'complete',hasMore:false});
function fixture(transport,{sidebarOnly=true}={}) {
  const nodes=new Map(),requests=[],timers=new Map();let clock=1800000000000,timerSeq=0;
  class Node {
    constructor(tag='div'){this.tag=tag;this.children=[];this.parentNode=null;this.content='';this.attributes={};this.dataset={};this.value='';
      this.scrollTop=0;this.clientHeight=100;this.isConnected=true;this.disabled=false;this.checked=false;this.title='';
      this.style={setProperty:(k,v)=>{this.attributes[k]=v;}};
      const cls=new Set();this.classList={add:x=>cls.add(x),remove:x=>cls.delete(x),toggle:(x,on)=>on?cls.add(x):cls.delete(x),contains:x=>cls.has(x)};}
    get hidden(){return Object.hasOwn(this.attributes,'hidden');}
    set hidden(v){if(v)this.attributes.hidden='';else delete this.attributes.hidden;}
    set textContent(v){this.content=v;this.replaceChildren();}
    get textContent(){return this.content+this.children.map(x=>x.textContent).join('');}
    append(...items){for(const x of items){if(x.tag==='fragment'){this.append(...[...x.children]);continue;}x.remove();x.parentNode=this;this.children.push(x);}}
    prepend(x){x.remove();x.parentNode=this;this.children.unshift(x);}
    insertBefore(x,next){x.remove();x.parentNode=this;this.children.splice(next?this.children.indexOf(next):this.children.length,0,x);}
    replaceChildren(...items){for(const x of this.children)x.parentNode=null;this.children=[];this.append(...items);}
    remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
    setAttribute(k,v){this.attributes[k]=v;}toggleAttribute(name,force){const on=force===undefined?this.getAttribute(name)==null:!!force;on?this.setAttribute(name,''):this.removeAttribute(name);return on;}
    hidePopover(){}matches(){return false;}
    removeAttribute(k){delete this.attributes[k];}
    getAttribute(k){return Object.hasOwn(this.attributes,k)?this.attributes[k]:null;}
    querySelector(){return null;}
    querySelectorAll(){return [];}
    get scrollHeight(){return 100;}
    getBoundingClientRect(){return {top:0,bottom:100,left:0,right:100,width:100,height:100};}
    checkVisibility(){return !this.hidden;}
  }
  const el=id=>{if(!nodes.has(id)){const node=new Node();node.id=id;nodes.set(id,node);}return nodes.get(id);};
  const doc={hidden:false,body:{dataset:{view:sidebarOnly?'programs':''}},getElementById:el,
    querySelector:sel=>String(sel).startsWith('#')?el(String(sel).slice(1)):null,querySelectorAll:()=>[],
    createElement:t=>new Node(t),createDocumentFragment:()=>new Node('fragment'),getSelection:()=>null,
    addEventListener:()=>{},defaultView:{localStorage:{getItem:()=>null,setItem(){},removeItem(){}}}};
  const context={Date:class extends Date{static now(){return clock;}},TextEncoder,TextDecoder,AbortController,URLSearchParams,Response,
    setTimeout:(f,ms)=>{if(!(ms>0)){queueMicrotask(f);return 0;}const id=++timerSeq;timers.set(id,{f,due:clock+ms});return id;},
    clearTimeout:id=>{timers.delete(id);},setInterval(){},BroadcastChannel:class{postMessage(){}},
    fetch:async(u,opts={})=>{
      const url=String(u),method=opts?.method||'GET';requests.push([url,method]);
      const body=(data,status=200)=>new Response(JSON.stringify(data),{status});
      if(url==='/api/pins')return body({schemaVersion:1,pins:{}});
      if(['/api/program-cards','/api/history/trimmed'].includes(url) || url.startsWith('/api/program-cards/'))return body({error:'older fixture server'},404);
      if(url.startsWith('/api/telemetry'))return body({schemaVersion:1,backend:'telemetry',status:'unavailable',error:'offline fixture',sessions:{}});
      if(url.startsWith('/api/opencode/'))return body({schemaVersion:1,backend:'opencode',status:'complete',observedAt:clock/1000,sessions:[],active:[],messages:[]});
      if(url.startsWith('/api/claude/turns'))return body(env({uuid:new URLSearchParams(url.split('?')[1]||'').get('uuid'),turnFacts:null}));
      if(url.startsWith('/api/claude/subagents'))return body(env({sessions:[],hasMore:false,status:'complete'}));
      if(url.startsWith('/api/claude/sessions')){
        const q=new URLSearchParams(url.split('?')[1]||'');
        if(q.get('role')==='Manager')return body(env({sessions:[],status:'complete',hasMore:false})); // the family lane
        const data=await transport(url,q);
        return body(data);
      }
      throw new Error('No live network: '+url);
    }};
  vm.runInNewContext(__u13Reader+'\n'+conversation+'\n'+shared+'\n'+core+'\n'+__u23Selection+'\n'+source,context);
  const api=context.opcClaudeHistory.create(doc);
  const flush=async(times=4)=>{for(let i=0;i<times;i++)await new Promise(r=>setImmediate(r));};
  // Runs every timer that is due by the fixture's clock, as a browser's event loop would once that time has come.
  const fire=()=>{for(const [id,t] of [...timers])if(t.due<=clock){timers.delete(id);t.f();}};
  return {api,el,requests,flush,fire,tick:ms=>{clock+=ms;},now:()=>clock};
}
// The moments (by the fixture's clock) at which a walk's partial list was painted, from what each page request saw.
const paintMoments=seen=>seen.filter((s,i)=>i>0 && s.rows!==seen[i-1].rows).map(s=>s.at);

test('a first load paints its first page at once, repaints at most twice a second while it walks, and paints the whole list the moment it completes',async()=>{
  // Eight pages of ten rows, each taking 100 ms to arrive.
  const all=Array.from({length:80},(_,i)=>session(i)),seen=[];let f,treeBeforeEnd;
  f=fixture(async(url,q)=>{
    if(q.get('live')==='1')return noLive();
    const n=pageOf(q);seen.push({page:n,at:f.now(),rows:f.api.state.inventory.length,partial:f.api.state.listPartial});
    if(n===7)treeBeforeEnd=f.api.state.tree;
    f.tick(100);
    return paged(all.slice(n*10,n*10+10),n,7);
  });
  await f.api.list();
  assert.deepEqual([seen[0].rows,seen[1].rows],[0,10],'the first page is painted the moment it arrives');
  assert.equal(seen[1].partial,true,'and as a partial list');
  const moments=paintMoments(seen);
  assert.ok(moments.length>=2,'the walk repaints while it runs: '+JSON.stringify(seen.map(s=>s.rows)));
  for(let i=1;i<moments.length;i++)
    assert.ok(moments[i]-moments[i-1]>=PAINT_MS,`repaints at most twice a second: ${JSON.stringify(seen.map(s=>[s.at-seen[0].at,s.rows]))}`);
  // The whole list is painted when the last page arrives, with no timer run: never deferred.
  assert.equal(f.api.state.inventory.length,80);
  assert.deepEqual([...f.api.state.inventory].map(row=>row.sessionRef),all.map(row=>row.sessionRef),'the complete list, in the walk\'s order');
  assert.equal(f.api.state.listPartial,false);
  assert.notEqual(f.api.state.tree,treeBeforeEnd,'the sidebar was rebuilt for the complete list');
  assert.match(f.el('sessions-status').textContent,/80 sessions .*\(8 server pages\)/);
  // A repaint still waiting when the walk completed never runs after it: the complete list stays.
  f.tick(5000);f.fire();
  assert.equal(f.api.state.inventory.length,80);assert.equal(f.api.state.listPartial,false);
});

test('a first load\'s coalesced repaint paints the rows that have arrived when a later page is slow, and never after supersession',async()=>{
  const all=Array.from({length:40},(_,i)=>session(i));let f,during=null;
  f=fixture(async(url,q)=>{
    if(q.get('live')==='1')return noLive();
    const n=pageOf(q);
    if(n===2){
      // The third page is slow: half a second later the coalesced repaint is due and paints both pages that arrived.
      f.tick(PAINT_MS);f.fire();during={rows:f.api.state.inventory.length,partial:f.api.state.listPartial};f.tick(400);
    }
    else f.tick(100);
    return paged(all.slice(n*10,n*10+10),n,3);
  });
  await f.api.list();
  assert.deepEqual(during,{rows:20,partial:true},'the second page was painted while the third was still on its way');
  assert.equal(f.api.state.inventory.length,40);assert.equal(f.api.state.listPartial,false);
  // A walk superseded while a repaint waits (a view switch, History) never paints its partial list.
  let g,held=null;
  g=fixture(async(url,q)=>{
    if(q.get('live')==='1')return noLive();
    const n=pageOf(q);
    if(n===2){held=g.api.state.inventory.length;g.api.state.listGeneration++;g.tick(PAINT_MS*2);g.fire();held=[held,g.api.state.inventory.length];}
    else g.tick(100);
    return paged(all.slice(n*10,n*10+10),n,3);
  });
  await g.api.list();
  assert.equal(held[1],held[0],'no repaint of a superseded walk');
});

test('a refresh matches its pages against one key set per walk, exactly as against the list as it stands',async()=>{
  // The list the refresh starts from: 200 sessions whose identity reads are counted.
  let reads=0;
  const counted=n=>{const row=session(n);Object.defineProperty(row,'source',{get(){reads++;return 'host';},enumerable:true,configurable:true});return row;};
  const old=Array.from({length:200},(_,i)=>counted(i));
  const served=Array.from({length:200},(_,i)=>session(i)),added=session(900),other=session(901);
  const pages=Array.from({length:20},(_,k)=>served.slice(k*10,k*10+10));
  pages[3]=[...pages[3],added];  // a session the list does not hold yet: added as soon as its page arrives
  pages[6]=[...pages[6],added];  // the same session on a later page of the same walk: already listed, not added again
  pages[12]=[...pages[12],other]; // listed meanwhile by another lane (below): not added again either
  const seen=[];let f;
  f=fixture(async(url,q)=>{
    if(q.get('live')==='1')return noLive();
    const n=pageOf(q);seen.push({page:n,reads,inventory:f.api.state.inventory});
    // Another lane (live activity) replaces the list between two pages: later pages are matched against that list.
    if(n===9)f.api.state.inventory=[...f.api.state.inventory,other];
    f.tick(10);
    return paged(pages[n],n,19);
  });
  f.api.state.inventory=old;f.api.state.inventoryAt=f.now();
  await f.api.list();
  const count=(list,row)=>list.filter(r=>r.executionId===row.executionId).length;
  assert.equal(count(seen[4].inventory,added),1,'a session new to the list is added when its page arrives');
  assert.ok(old.every(row=>seen[4].inventory.includes(row)),'nothing is removed or replaced before the walk completes');
  assert.equal(count(seen[7].inventory,added),1,'a later page of the same walk matches the session this walk added');
  assert.equal(count(seen[13].inventory,other),1,'a later page matches the session another lane listed meanwhile');
  // Reading the list's identities: one key set for the list the walk started from and one for the list another lane
  // made; every other page reads none (the page that adds a session repaints, which reads the list for its own reasons).
  const delta=k=>seen[k+1].reads-seen[k].reads,plain=[1,2,4,5,6,7,8,10,11,12,13,14,15,16,17,18];
  assert.deepEqual(plain.map(delta),plain.map(()=>0),'a page that adds nothing reads no identity of the list');
  assert.ok(delta(0)>=old.length && delta(9)>=old.length,'the key set is taken for the first page, and again after another lane replaced the list');
  // The walk completes as before: the complete list it read replaces the old one.
  assert.equal(f.api.state.listPartial,false);
  assert.ok(f.api.state.inventory.every(row=>!old.includes(row)),'the old list is replaced by the one read');
  assert.ok(served.every(row=>count(f.api.state.inventory,row)===1) && count(f.api.state.inventory,other)===1);
});

test('a Programs walk accepts pages of more than 100 rows, still accepts 100-row pages, and still refuses a page that is not a list',async()=>{
  for(const sizes of [[150,150,37],[1000],[100,100,5]]){
    const all=Array.from({length:sizes.reduce((a,b)=>a+b,0)},(_,i)=>session(i)),starts=sizes.map((_,k)=>sizes.slice(0,k).reduce((a,b)=>a+b,0));
    const f=fixture(async(url,q)=>{
      if(q.get('live')==='1')return noLive();
      const n=pageOf(q);return paged(all.slice(starts[n],starts[n]+sizes[n]),n,sizes.length-1);
    });
    for(const walk of ['a first load','a refresh']){
      await f.api.list();
      assert.equal(f.api.state.inventory.length,all.length,`${walk} of pages ${sizes} holds every row`);
      assert.equal(f.api.state.listPartial,false);
      assert.match(f.el('sessions-status').textContent,new RegExp(`${all.length} sessions .*\\(${sizes.length} server pages?\\)`),`${walk} of pages ${sizes} completes`);
    }
  }
  const bad=fixture(async(url,q)=>q.get('live')==='1'?noLive():env({sessions:{},status:'complete',hasMore:false}));
  await bad.api.list();
  assert.match(bad.el('sessions-status').textContent,/List unavailable: invalid inventory page/,'the page shape is checked as before');
});

test('the live lane (pollHostActivity) accepts pages of more than 100 rows, as the Programs walk does',async()=>{
  const live=Array.from({length:250},(_,i)=>({...session(i),state:'running'}));let f;
  f=fixture(async(url,q)=>{
    if(q.get('live')!=='1')return env({sessions:[host],status:'complete',hasMore:false});
    const n=pageOf(q);return paged(n===0?live.slice(0,150):live.slice(150),n,1);
  });
  await f.api.list();
  f.api.state.inventoryNextPoll=f.now()+60000;f.api.state.hostActivityNextPoll=0;
  await f.api.poll();await f.flush(20);
  assert.equal(f.api.state.hostActivityFailure,null,'no refusal of a 150-row live page');
  assert.ok(live.every(row=>f.api.state.hostActivity.has(row.executionId)),'every live row is observed');
  assert.equal(f.api.state.inventory.length,251,'and merged into the list');
});

test('a sidebar rebuild finds every session\'s subagents in one pass over the list: the same rows in the same order, and reads that grow with the list, not its square',async()=>{
  // n sessions; four of them, spread through the list, have three subagents each, listed out of order and apart; two of
  // those have running agents and one has cached child rows; and a watched native list whose parent (state.childParent)
  // is not in the list has subagents of its own. Only n grows, so the reads that grow faster than n are the subagent search.
  const build=n=>{
    let reads=0;
    const counted=row=>{const value=row.parentUuid;delete row.parentUuid;
      Object.defineProperty(row,'parentUuid',{get(){reads++;return value;},enumerable:true,configurable:true});return row;};
    const parents=Array.from({length:n},(_,i)=>session(i)),detached={...session(n+5000),title:'Watched parent, not listed'};
    const sub=(p,k,tag)=>({...session(10000+p*10+k),role:'subagent',parentUuid:tag.uuid,agentId:'agent-'+p+'-'+k,executionId:null,title:'Subagent '+p+'-'+k});
    const owners=[0,Math.floor(n/3),Math.floor(2*n/3),n-1],rowsOf=k=>owners.map(i=>sub(i,k,parents[i]));
    for(const i of [owners[0],owners[2]])parents[i].liveState={background_tasks:{['agent-'+i+'-1']:{task_type:'local_agent'},['agent-'+i+'-9']:{task_type:'local_agent'}}};
    // Each parent's rows come k=2, then k=0, then k=1, in four chunks far apart; the detached parent's k=1 before its k=0.
    const chunks=new Map([[Math.floor(n*0.1),rowsOf(2)],[Math.floor(n*0.4),[sub(n+5000,1,detached)]],[Math.floor(n*0.7),rowsOf(0)],
      [Math.floor(n*0.95),[...rowsOf(1),sub(n+5000,0,detached)]]]);
    const listed=[];for(let i=0;i<n;i++){listed.push(parents[i]);listed.push(...(chunks.get(i) || []));}
    const f=fixture(async(url,q)=>q.get('live')==='1'?noLive():env({sessions:[],status:'complete',hasMore:false}));
    f.api.state.inventory=listed.map(counted);f.api.state.inventoryAt=f.now();
    f.api.state.childCache.set(parents[owners[1]].sessionRef,{rows:[{agentId:'agent-'+owners[1]+'-cached'},{agentId:'agent-'+owners[1]+'-0'}]});
    f.api.state.childParent=detached;f.api.state.children=[{agentId:'agent-'+(n+5000)+'-live'}];
    reads=0;f.api.inventory();const rebuild=reads;
    // Each parent's agents as the activity map recorded them, in the order it recorded them.
    const agents=new Map();
    for(const key of f.api.state.activity.keys()){const m=/^a:(.*):([^:]+)$/.exec(key);if(m){if(!agents.has(m[1]))agents.set(m[1],[]);agents.get(m[1]).push(m[2]);}}
    // What nativeAgents lists for a parent: its running agents, then its subagent rows in list order, then its cached
    // child rows, then the watched native list when it is that list's parent (the Set keeping each id once).
    const expected=new Map();
    for(const p of [...parents,detached]){
      const running=Object.keys(p.liveState?.background_tasks || {});
      const rows=listed.filter(r=>r.role==='subagent' && r.parentUuid===p.uuid).map(r=>r.agentId);
      const cached=(f.api.state.childCache.get(p.sessionRef)?.rows || []).map(r=>r.agentId);
      const watched=p===detached?[...f.api.state.children].map(r=>r.agentId):[];
      const ids=[...new Set([...running,...rows,...cached,...watched])];
      if(ids.length)expected.set('host:'+p.executionId,ids);
    }
    return {f,rebuild,rows:listed.length,agents,expected,busy:[...f.api.state.activity].filter(([k,e])=>k.startsWith('a:') && e.own==='busy').map(([k])=>k)};
  };
  const small=build(200),large=build(400);
  for(const run of [small,large]){
    assert.deepEqual([...run.agents.keys()].sort(),[...run.expected.keys()].sort(),'every parent with agents, roots and the watched parent included');
    for(const [parent,ids] of run.expected)assert.deepEqual(run.agents.get(parent),ids,`the same agents in the same order for ${parent}`);
    assert.ok(run.busy.length>0 && run.busy.every(key=>/:agent-\d+-[19]$/.test(key)),'the running agents are the busy ones');
  }
  // A rebuild reads each row's parentUuid a fixed number of times (about 57 today, through role() in every lane's
  // render); a search of the whole list once per session adds a whole pass per session (about 260 a row at 200).
  assert.ok(small.rebuild<=80*small.rows,`one rebuild reads each row's parentUuid a bounded number of times: ${small.rebuild} reads for ${small.rows} rows`);
  assert.ok(large.rebuild<2.6*small.rebuild,`twice the sessions costs about twice the reads, not four times: ${small.rebuild} → ${large.rebuild}`);
});
