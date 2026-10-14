const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/sessions.js'),'utf8');
const shared=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-record-text.js'),'utf8');
const core=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'),'utf8');
const env=x=>({schemaVersion:1,backend:'claude',...x});
const host={sessionRef:'host',uuid:'native-uuid',executionId:'cc-native-uuid',generation:2,role:'manager',source:'host',title:'Manager',cwd:'fixture',state:{owner:'owned',retry:{active:true}},capabilities:{nativeInput:false},scopes:[{scopeRef:'main',label:'main'}]};
const descriptor=value=>({schemaVersion:1,status:'available',value:{kind:'string',characters:Array.from(value).length,jsonCharacters:Array.from(JSON.stringify(value)).length,head:Array.from(value).slice(0,128).join(''),tail:Array.from(value).slice(-128).join('')}});
const event=(n,text='prose '+n)=>({recordRef:'r'+n,uuid:'uuid'+n,kind:'assistant',status:'stored',text,calls:[]});
const tool=(n,status='streaming',value='partial 🌈')=>({...event(n),status,calls:[{id:'tool'+n,block:0,callRef:'call'+n,name:'mcp__workflowy__node',status,previewData:descriptor(value),inputBytes:Buffer.byteLength(value),outputBytes:null}]});
const page=(events,extra={})=>env({sessionRef:'host',scopeRef:'main',fileEpoch:'epoch',leafRef:'leaf',targetRef:'target',status:'complete',change:'snapshot',events,hasMore:false,deltaCursor:'delta',branches:[],...extra});
function fixture(transport) {
  const nodes=new Map(),requests=[],messages=[],listeners=new Map();let selection=null;
  class Node {
    constructor(tag='div'){this.tag=tag;this.children=[];this.parentNode=null;this.content='';this.attributes={};this.dataset={};this.value='';this.scrollTop=0;this.clientHeight=100;this.style={setProperty:(k,v)=>this.attributes[k]=v};const cls=new Set();this.classList={add:x=>cls.add(x),toggle:(x,on)=>on?cls.add(x):cls.delete(x),contains:x=>cls.has(x)};}
    set textContent(v){this.content=v;this.replaceChildren();}get textContent(){return this.content+this.children.map(x=>x.textContent).join('');}
    append(...items){for(const x of items){if(x.tag==='fragment'){this.append(...[...x.children]);continue;}x.remove();x.parentNode=this;this.children.push(x);}}
    prepend(x){x.remove();x.parentNode=this;this.children.unshift(x);}
    insertBefore(x,next){x.remove();x.parentNode=this;this.children.splice(next?this.children.indexOf(next):this.children.length,0,x);}
    replaceChildren(...items){for(const x of this.children)x.parentNode=null;this.children=[];this.append(...items);}
    remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
    setAttribute(k,v){this.attributes[k]=v;}getAttribute(k){return this.attributes[k];}
    get scrollHeight(){return this.id==='history-viewport' ? el('history-events').children.length*100 : 100;}
    getBoundingClientRect(){const top=this.parentNode?.id==='history-events'?this.parentNode.children.indexOf(this)*100-el('history-viewport').scrollTop:0;return {top,bottom:top+100};}
  }
  const el=id=>{if(!nodes.has(id)){const node=new Node();node.id=id;nodes.set(id,node);}return nodes.get(id);};
  const doc={hidden:false,activeElement:null,getElementById:el,createElement:t=>new Node(t),createDocumentFragment:()=>new Node('fragment'),getSelection:()=>selection,addEventListener:(n,f)=>listeners.set(n,f)};
  let mail=env({epoch:'mail',revision:1,selection:null});
  const context={TextEncoder,TextDecoder,AbortController,URLSearchParams,Response,setTimeout:(f,ms)=>ms===0?queueMicrotask(f):0,clearTimeout(){},setInterval(){},BroadcastChannel:class{postMessage(m){messages.push(m);}},fetch:async(url,opts)=>{
    requests.push([url,opts]);let data=await transport?.(url,opts);
    if(data===undefined){if(url.startsWith('/api/claude/sessions'))data=env({sessions:[host],status:'complete',hasMore:false});else if(url.startsWith('/api/claude/events'))data=page([tool(1)]);else if(url==='/api/claude/inspect'){mail=env({epoch:'mail',revision:mail.revision+1,selection:JSON.parse(opts.body)});data=mail;}else if(url==='/api/tool-selection')data=mail;else throw new Error('No live network: '+url);}
    return new Response(JSON.stringify(data));
  }};
  vm.runInNewContext(shared+'\n'+core+'\n'+source,context);
  const api=context.opcClaudeHistory.create(doc);
  return {api,doc,el,requests,messages,select:node=>{selection=node?{isCollapsed:false,rangeCount:1,anchorNode:node,focusNode:node,getRangeAt:()=>({intersectsNode:n=>{for(let at=node;at;at=at.parentNode)if(at===n)return true;return false;}})}:null;listeners.get('selectionchange')?.();},flush:()=>new Promise(r=>setImmediate(r))};
}
test('explicit host Manager/Conductor/worker/history filters are page-local and browsing never grants input',async()=>{
  const rows=[host,{...host,sessionRef:'conductor',role:'Conductor'},{...host,sessionRef:'worker',role:'worker'},{...host,sessionRef:'history',source:'linux-history',role:'manager'},{...host,sessionRef:'other',role:'mystery'}];
  const f=fixture(url=>url.startsWith('/api/claude/sessions')?env({sessions:rows,status:'complete',hasMore:true,nextCursor:'more'}):undefined);
  await f.api.list();assert.match(f.el('sessions-list').textContent,/Manager.*Conductor.*Worker.*History.*Unknown host role/s);
  for(const [role,count] of [['manager',1],['conductor',1],['worker',1],['history',1],['unknown',1],['all',5]]){f.el('sessions-role').value=role;f.el('sessions-role').onchange();assert.equal(f.el('sessions-list').children[0].children.length,count+1);}
  const reads=f.requests.length;f.el('sessions-role').value='history';f.el('sessions-role').onchange();assert.equal(f.requests.length,reads);assert.equal(f.api.state.listNext,'more');assert.match(f.el('sessions-filter-status').textContent,/do not search unloaded/);
  await f.api.browse(host);assert.match(f.el('history-capabilities').textContent,/view-only|View-only/);assert.match(f.el('history-capabilities').textContent,/Native input capability: unavailable/);assert.match(f.el('history-source').textContent,/cc-native-uuid.*generation 2/);
  assert.equal(f.messages.length,0);assert.equal(f.api.state.accepted,null);
});
test('forty dense bars consume only event summaries; long Unicode preview tails use the shared core',async()=>{
  const value='🌈'.repeat(100001)+'TAIL\nnext';const f=fixture(()=>page(Array.from({length:40},(_,i)=>tool(i,'streaming',value))));await f.api.browse(host);
  assert.equal(f.api.state.rows.size,40);assert.equal(f.requests.length,1);assert.match(f.api.state.rows.get('r0').calls[0].node.children[1].textContent,/TAIL\\nnext/);assert.doesNotMatch(f.requests.map(x=>x[0]).join(' '),/tool-record|inspect|artifact/);
});
test('partial→final updates the mounted article/prose/button in place with focus/scroll and exact click identity',async()=>{
  const f=fixture();await f.api.browse(host);f.api.reconcile([event(2),event(3)],'forward','epoch');const row=f.api.state.rows.get('r1'),prose=row.prose,button=row.calls[0].node;
  f.doc.activeElement=button;f.el('history-viewport').scrollTop=25;const before=f.el('history-viewport').scrollTop;
  const final={...tool(1,'stored','Final 😀 input'),text:'Final prose'};final.calls[0].outputBytes=262144;f.api.reconcile([final],'delta','epoch');
  assert.equal(f.api.state.rows.get('r1'),row);assert.equal(row.prose,prose);assert.equal(row.calls[0].node,button);assert.equal(f.doc.activeElement,button);assert.equal(f.el('history-viewport').scrollTop,before);assert.equal(prose.textContent,'Final prose');assert.match(button.textContent,/Final.*256.0 KiB/s);
  button.onclick();await f.flush();await f.flush();const post=f.requests.find(([u])=>u==='/api/claude/inspect');assert.equal(JSON.parse(post[1].body).callRef,'call1');assert.equal(f.api.state.accepted.callRef,'call1');assert.equal(f.api.state.order.filter(k=>k==='r1').length,1);
});
test('active prose and preview text selections defer repaint through multiple updates; latest applies on release',async()=>{
  for(const kind of ['prose','preview']){
    const f=fixture();await f.api.browse(host);const row=f.api.state.rows.get('r1'),button=row.calls[0].node,node=kind==='prose'?row.prose:button.children[1],before=node.textContent;
    f.select(node);f.api.reconcile([{...tool(1,'streaming','intermediate'),text:'intermediate prose'}],'delta','epoch');f.api.reconcile([{...tool(1,'stored','final input'),text:'final prose'}],'delta','epoch');
    assert.equal(node.textContent,before);assert.ok(row.deferred);assert.equal(row.calls[0].node,button);assert.equal(f.api.state.rows.size,1);
    f.select(null);assert.equal(row.deferred,null);assert.equal(row.prose.textContent,'final prose');assert.match(button.textContent,/final input/);assert.equal(row.calls[0].node,button);assert.equal(f.requests.length,1);
  }
});
test('summary-only and full-event summaryUpdates reconcile selected tools, input/status/counts without body reads',async()=>{
  let delta=false;const f=fixture(()=>delta?page([],{summaryUpdates:[{recordRef:'r1',block:0,id:'tool1',status:'streaming',inputBytes:90000,outputBytes:null,previewData:descriptor('new preview')}, {...tool(2,'stored','full event')}] }):page([tool(1),tool(2)]));
  await f.api.browse(host);const row=f.api.state.rows.get('r1'),button=row.calls[0].node;f.select(button.children[1]);delta=true;await f.api.page('delta','delta');assert.doesNotMatch(button.textContent,/new preview/);assert.match(f.api.state.rows.get('r2').node.textContent,/full event/);
  f.select(null);assert.match(button.textContent,/new preview/);assert.match(button.textContent,/87.9 KiB/);assert.equal(f.api.state.rows.get('r1'),row);assert.equal(f.requests.length,2);
});
test('selected and focused rows survive bounded eviction while held inspector identity remains independent',async()=>{
  const f=fixture();await f.api.browse(host);const row=f.api.state.rows.get('r1');f.select(row.prose);f.doc.activeElement=row.calls[0].node;f.api.state.accepted={key:row.calls[0].key,callRef:'call1',epoch:'mail',revision:1};
  f.api.reconcile(Array.from({length:240},(_,i)=>event(10+i)),'delta','epoch');assert.equal(f.api.state.rows.get('r1'),row);assert.equal(f.api.state.rows.size,200);assert.equal(f.api.state.accepted.callRef,'call1');
  f.select(null);f.doc.activeElement=null;f.el('history-viewport').scrollTop=500;f.api.reconcile(Array.from({length:210},(_,i)=>event(300+i)),'delta','epoch');assert.equal(f.api.state.rows.has('r1'),false);assert.equal(f.api.state.accepted.callRef,'call1');assert.equal(f.requests.length,1);
});
test('retry/silence/unknown/background/escalation/settings are disclosed as host evidence, never guessed idle',async()=>{
  const liveState={owner:'unknown',nativeRetry:{active:true,attempt:3},silence:{duration:601},backgroundTasks:{task:'running'},settings:{status:'unverified'},escalation:{state:'pending'}};
  const f=fixture(()=>page([tool(1)],{liveState,incidents:[{kind:'silence',status:'observed'},{kind:'unknown_error',escalation:'Dan'}],targetInfo:{executionId:'cc-exact',generation:3,capabilities:{nativeInput:false}}}));await f.api.browse(host);
  for(const word of ['unknown','nativeRetry','silence','backgroundTasks','unverified','pending','unknown_error'])assert.ok(f.el('history-live').textContent.includes(word));assert.match(f.el('history-source').textContent,/cc-exact.*generation 3/);assert.doesNotMatch(f.el('history-live').textContent,/"busy"|"idle"/);
  await f.api.browse({...host,source:'linux-history'});assert.equal(f.el('history-live').textContent,'Stored history · no host live-state evidence.');
});
test('empty delta pages retain bounded incident evidence; repeats deduplicate and a source reset clears it',async()=>{
  let incidents=[{execution_id:'cc-uuid',generation:1,incident_id:'first',category:'unknown'}];
  const f=fixture(()=>page([tool(1)],{incidents}));await f.api.browse(host);
  incidents=[];await f.api.page('delta','delta');assert.equal(f.api.state.incidents.length,1);assert.match(f.el('history-observation').textContent,/unknown.*task acceptance: unjudged/);
  incidents=[{execution_id:'cc-uuid',generation:1,incident_id:'first',category:'unknown'}];await f.api.page('delta','delta');assert.equal(f.api.state.incidents.length,1);
  for(let pageNo=0;pageNo<2;pageNo++){
    incidents=Array.from({length:100},(_,n)=>({execution_id:'cc-uuid',generation:1,incident_id:'i'+(pageNo*100+n),category:'permission'}));
    await f.api.page('delta','delta');
  }
  assert.equal(f.api.state.incidents.length,100);assert.equal(f.api.state.incidentOverflow,true);assert.match(f.el('history-live').textContent,/older observed entries evicted/);
  incidents=[];await f.api.browse({...host,sessionRef:'other'});assert.equal(f.api.state.incidents.length,0);
});
test('replayed records are deduplicated, identity gaps remain visible and require reselect instead of splicing',async()=>{
  let changed=false;const f=fixture(()=>page([tool(1)],changed?{fileEpoch:'replacement',change:'gap',diagnostics:[{status:'gap'}]}:{}));await f.api.browse(host);const row=f.api.state.rows.get('r1');await f.api.page('delta','delta');assert.equal(f.api.state.rows.get('r1'),row);assert.equal(f.api.state.rows.size,1);
  changed=true;await f.api.page('delta','delta');assert.equal(f.api.state.blocked,true);assert.equal(f.api.state.rows.get('r1'),row);assert.match(f.el('history-status').textContent,/reload\/reselect/);
});
test('backend eventUpdates completes a mounted partial event without duplicate rows or off-viewport replacements',async()=>{
  let delta=false;const f=fixture(()=>delta?page([],{eventUpdates:[{...tool(1,'stored','complete input'),text:'complete text'},tool(99)]}):page([tool(1)]));await f.api.browse(host);const row=f.api.state.rows.get('r1');delta=true;await f.api.page('delta','delta');
  assert.equal(f.api.state.rows.get('r1'),row);assert.match(row.node.textContent,/complete text.*complete input/s);assert.equal(f.api.state.rows.has('r99'),false);assert.equal(f.api.state.rows.size,1);assert.equal(f.requests.length,2);
});
test('an oversized deferred repaint refuses before changing the selected mounted snapshot or view accounting',async()=>{
  const f=fixture(()=>page([event(1,'a'.repeat(5*1024*1024))]));await f.api.browse(host);const row=f.api.state.rows.get('r1'),used=f.api.state.used;f.select(row.prose);
  assert.throws(()=>f.api.reconcile([event(1,'b'.repeat(5*1024*1024))],'delta','epoch'),/view limit while text\/focus is held/);assert.equal(row.prose.textContent[0],'a');assert.equal(row.deferred,null);assert.equal(f.api.state.used,used);
});
test('a replacement that removes a focused tool defers removal until focus leaves, even at an unavailable-body boundary',async()=>{
  const f=fixture();await f.api.browse(host);const row=f.api.state.rows.get('r1'),button=row.calls[0].node;f.doc.activeElement=button;
  f.api.reconcile([{...event(1),text:null,status:'response-limit'}],'delta','epoch');f.api.flushRepaints();assert.equal(row.calls[0].node,button);assert.ok(row.deferred);assert.equal(button.parentNode,row.node);
  f.doc.activeElement=null;f.api.flushRepaints();assert.equal(row.calls.length,0);assert.equal(button.parentNode,null);assert.match(row.node.textContent,/Stored body unavailable.*response-limit/);
});
test('Jump latest reloads durable pages if selected/focused rows forced tail eviction',async()=>{
  const f=fixture();await f.api.browse(host);f.api.state.tailEvicted=true;f.api.reconcile([event(2),event(3)],'forward','epoch');await f.api.latest();assert.equal(f.requests.length,2);assert.equal(f.api.state.tailEvicted,false);assert.equal(f.api.state.rows.has('r3'),false);assert.equal(f.el('history-viewport').scrollTop,f.el('history-viewport').scrollHeight);
});
test('a newly projected earlier tool block inserts ahead of existing tools without moving the focused tool',async()=>{
  const initial=tool(1);initial.calls[0].block=1;const f=fixture(()=>page([initial]));await f.api.browse(host);const row=f.api.state.rows.get('r1'),button=row.calls[0].node;f.doc.activeElement=button;
  const final={...initial,calls:[{...tool(2).calls[0],block:0},initial.calls[0]]};f.api.reconcile([final],'delta','epoch');assert.equal(row.node.children[2],row.calls[0].node);assert.equal(row.node.children[3],button);assert.equal(f.doc.activeElement,button);
});
test('markup defaults compact tools-only with full messages/3-or-5 lines, roles, evidence and no mutation controls',()=>{
  const html=fs.readFileSync(path.join(__dirname,'../static/sessions.html'),'utf8');assert.match(html,/id="history-tools">/);assert.doesNotMatch(html,/id="history-tools" checked/);assert.match(html,/value="3".*value="5"/);assert.match(html,/id="sessions-role"/);assert.match(html,/id="history-live"/);assert.doesNotMatch(html,/id=".*(?:send|interrupt|model|effort).*"|textarea/);
});
