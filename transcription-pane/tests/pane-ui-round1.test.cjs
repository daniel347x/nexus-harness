// Round-1 pane UI: flags, turn styling, follow ribbon, sidebar naming — inert fake DOM.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/sessions.js'),'utf8');
const shared=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-record-text.js'),'utf8');
const core=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'),'utf8');
const env=x=>({schemaVersion:1,backend:'claude',...x});
const host={sessionRef:'host',uuid:'native-uuid',executionId:'cc-native-uuid',generation:2,role:'manager',source:'host',title:'Manager',cwd:'fixture',state:{owner:'owned'},capabilities:{nativeInput:false,subagents:true},scopes:[{scopeRef:'main',label:'main'}]};
const descriptor=value=>({schemaVersion:1,status:'available',value:{kind:'string',characters:Array.from(value).length,jsonCharacters:Array.from(JSON.stringify(value)).length,head:Array.from(value).slice(0,128).join(''),tail:Array.from(value).slice(-128).join('')}});
const event=(n,text='prose '+n)=>({recordRef:'r'+n,uuid:'uuid'+n,kind:'assistant',status:'stored',text,calls:[],thinking:[]});
const tool=(n,status='streaming',value='partial 🌈')=>({...event(n),status,calls:[{id:'tool'+n,block:0,callRef:'call'+n,name:'mcp__workflowy__node',status,previewData:descriptor(value),inputBytes:Buffer.byteLength(value),outputBytes:null}]});
const page=(events,extra={})=>env({sessionRef:'host',scopeRef:'main',fileEpoch:'epoch',leafRef:'leaf',targetRef:'target',status:'complete',change:'snapshot',events,hasMore:false,deltaCursor:'delta',branches:[],...extra});
function fixture(transport) {
  const nodes=new Map(),requests=[],messages=[],listeners=new Map();let selection=null,clock=null;
  class Node {
    constructor(tag='div'){this.tag=tag;this.children=[];this.parentNode=null;this.content='';this.attributes={};this.dataset={};this.value='';this.scrollTop=0;this.clientHeight=100;this.hidden=false;this.style={setProperty:(k,v)=>this.attributes[k]=v};const cls=new Set();this.classList={add:x=>cls.add(x),toggle:(x,on)=>on?cls.add(x):cls.delete(x),contains:x=>cls.has(x)};}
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
  const context={Date:class extends Date{static now(){return clock ?? Date.now();}},TextEncoder,TextDecoder,AbortController,URLSearchParams,Response,setTimeout:(f,ms)=>ms===0?queueMicrotask(f):0,clearTimeout(){},setInterval(){},BroadcastChannel:class{postMessage(m){messages.push(m);}},fetch:async(url,opts)=>{
    requests.push([url,opts]);let data=await transport?.(url,opts);
    if(data===undefined){if(url.startsWith('/api/claude/sessions'))data=env({sessions:[host],status:'complete',hasMore:false});else if(url.startsWith('/api/claude/events'))data=page([tool(1)]);else if(url==='/api/claude/inspect'){mail=env({epoch:'mail',revision:mail.revision+1,selection:JSON.parse(opts.body)});data=mail;}else if(url==='/api/tool-selection')data=mail;else if(url.startsWith('/api/claude/subagents'))data=env({sessions:[],hasMore:false,status:'complete'});else throw new Error('No live network: '+url);}
    return new Response(JSON.stringify(data));
  }};
  vm.runInNewContext(shared+'\n'+core+'\n'+source,context);
  const api=context.opcClaudeHistory.create(doc);
  return {api,doc,el,requests,messages,setNow:n=>{clock=n;},select:node=>{selection=node?{isCollapsed:false,rangeCount:1,anchorNode:node,focusNode:node,getRangeAt:()=>({intersectsNode:n=>{for(let at=node;at;at=at.parentNode)if(at===n)return true;return false;}})}:null;listeners.get('selectionchange')?.();},flush:()=>new Promise(r=>setImmediate(r))};
}
test('tool-result user records collapse to one expandable flag; genuine messages stay full rows',async()=>{
  const f=fixture(()=>page([
    {recordRef:'u1',uuid:'u1',kind:'user',status:'stored',text:'',calls:[],thinking:[]},
    {recordRef:'u2',uuid:'u2',kind:'user',status:'stored',text:'Dan dictates this',calls:[],thinking:[]},
  ]));
  await f.api.browse(host);
  const flag=f.api.state.rows.get('u1'),user=f.api.state.rows.get('u2');
  assert.ok(flag.node.classList.contains('event-flag'));
  assert.ok(!flag.node.classList.contains('event-user'));
  assert.match(flag.node.textContent,/event · stored/);
  assert.match(flag.node.textContent,/No displayable message/);
  assert.match(flag.node.textContent,/uuid u1/);
  assert.ok(user.node.classList.contains('event-user')&&!user.node.classList.contains('event-flag'));
  assert.match(user.prose.textContent,/Dan dictates this/);
  // The flag presentation is stable across partial/final replacements of the same record.
  f.api.reconcile([{recordRef:'u1',uuid:'u1',kind:'user',status:'stored',text:'',calls:[],thinking:[],replays:2}],'delta','epoch');
  assert.equal(f.api.state.rows.get('u1'),flag);
  assert.match(flag.node.textContent,/replays 2/);
  // A null-body user record is a flag too; a result event never is.
  assert.ok(f.api.flagEvent({kind:'user',text:null,calls:[],thinking:[]}));
  assert.ok(!f.api.flagEvent({kind:'result',text:'',calls:[],thinking:[]}));
  assert.ok(!f.api.flagEvent({kind:'user',text:'real',calls:[],thinking:[]}));
});
test('round-closing answers, mid-round text and user rows carry distinct classes',async()=>{
  const f=fixture(()=>page([
    {...event(1,'working on it'),calls:[tool(9).calls[0]]},
    event(2,'the final answer'),
    {...event(3,''),calls:[tool(8).calls[0]]},
  ]));
  await f.api.browse(host);
  assert.ok(f.api.state.rows.get('r1').node.classList.contains('event-mid'));
  assert.ok(!f.api.state.rows.get('r1').node.classList.contains('event-final'));
  assert.ok(f.api.state.rows.get('r2').node.classList.contains('event-final'));
  assert.ok(!f.api.state.rows.get('r3').node.classList.contains('event-final')&&!f.api.state.rows.get('r3').node.classList.contains('event-mid'));
  f.api.reconcile([{...event(4,'arriving now'),partial:true}],'delta','epoch');
  assert.ok(f.api.state.rows.get('r4').node.classList.contains('event-mid')&&!f.api.state.rows.get('r4').node.classList.contains('event-final'));
  // A streaming row with no text yet is neither; a thinking-only stored row closes a round.
  f.api.reconcile([{...event(5,''),partial:true}],'delta','epoch');
  assert.ok(!f.api.state.rows.get('r5').node.classList.contains('event-final'));
  f.api.reconcile([{...event(6,''),thinking:[{blockIndex:0,text:'t',streaming:false,availability:'stored'}]}],'delta','epoch');
  assert.ok(f.api.state.rows.get('r6').node.classList.contains('event-final'));
});
test('follow pins to the newest event; parking keeps the viewport; the pill resumes',async()=>{
  const f=fixture(()=>page([event(1),event(2)]));
  await f.api.browse(host);
  const viewport=f.el('history-viewport');
  assert.equal(f.api.state.follow,true);
  assert.equal(viewport.scrollTop,viewport.scrollHeight); // pinned on load
  f.api.reconcile([event(3)],'delta','epoch');
  assert.equal(viewport.scrollTop,viewport.scrollHeight); // follows appends
  f.api.setFollow(false);viewport.scrollTop=100;
  f.api.reconcile([event(4)],'delta','epoch');
  assert.equal(viewport.scrollTop,100); // parked: never yanked
  assert.equal(f.api.state.newCount,1);
  assert.equal(f.el('history-new-pill').hidden,false);
  assert.match(f.el('history-new-pill').textContent,/1 new/);
  assert.equal(f.el('history-follow').getAttribute('aria-pressed'),'false');
  f.el('history-new-pill').onclick(); // deliberate jump resumes following
  assert.equal(f.api.state.follow,true);
  assert.equal(viewport.scrollTop,viewport.scrollHeight);
  assert.equal(f.el('history-new-pill').hidden,true);
  assert.equal(f.el('history-follow').getAttribute('aria-pressed'),'true');
  // Toggling off parks in place; toggling on jumps to the live edge.
  f.el('history-follow').onclick();assert.equal(f.api.state.follow,false);
  viewport.scrollTop=100;f.api.reconcile([event(5)],'delta','epoch');assert.equal(viewport.scrollTop,100);
  f.el('history-follow').onclick();assert.equal(f.api.state.follow,true);
  assert.equal(viewport.scrollTop,viewport.scrollHeight);
});
test('thinking stubs are small dim parentheticals, never alarming',async()=>{
  const f=fixture(()=>page([{...event(1,'x'),thinking:[
    {blockIndex:0,text:'',streaming:true,availability:'omitted'},
    {blockIndex:1,text:'',streaming:false,availability:'omitted'},
    {blockIndex:2,text:'',streaming:false,availability:'redacted'},
    {blockIndex:3,text:'',streaming:false,availability:'body-limit'},
    {blockIndex:4,text:'',streaming:false,availability:'invented'}]}]));
  await f.api.browse(host);
  const row=f.api.state.rows.get('r1');
  assert.equal(row.thinking[0].body.textContent,'(loading …)');
  assert.equal(row.thinking[1].body.textContent,'(no summary recorded)');
  assert.equal(row.thinking[2].body.textContent,'(redacted)');
  assert.equal(row.thinking[3].body.textContent,'(summary over the body limit — not cropped)');
  assert.equal(row.thinking[4].body.textContent,'(summary availability unknown)');
  assert.doesNotMatch(row.node.textContent,/Summary not recorded|Summary unavailable|ugly/);
  f.api.reconcile([{...event(1,'x'),thinking:[{blockIndex:0,text:'real summary',streaming:false,availability:'stored'}]}],'delta','epoch');
  assert.equal(row.thinking[0].body.textContent,'real summary');
});
test('Manager-Session names lead session rows; the expander nests the subagent block',async()=>{
  const named={...host,sessionRef:'a',uuid:'aaaaaaaa-1111-4111-8111-111111111111',title:'aaaaaaaa-1111-4111-8111-111111111111',managerSession:'Manager-Session-182',state:'ready',capabilities:{nativeInput:true,controls:true,subagents:true}};
  const plain={...host,sessionRef:'b',uuid:'bbbbbbbb-1111-4111-8111-111111111111',title:'Some other history',source:'linux-history',capabilities:{nativeInput:false}};
  const child={sessionRef:'child',title:'aaaaaaaa-1111-4111-8111-111111111111 ▸ manager-quick · fixture job',parentUuid:'aaaaaaaa-1111-4111-8111-111111111111',role:'subagent',capabilities:{history:true},scopes:[{label:'agent:a1',scopeRef:'child-scope'}]};
  const f=fixture(url=>{
    if(url.startsWith('/api/claude/sessions'))return env({sessions:[named,plain],status:'complete',hasMore:false});
    if(url.startsWith('/api/claude/subagents'))return env({sessions:[child],hasMore:false,status:'complete'});
  });
  await f.api.list();
  const group=f.el('sessions-list').children[0];
  const wrapper=group.children[1];
  assert.match(wrapper.textContent,/Manager-Session-182/);
  assert.ok(wrapper.textContent.includes('aaaaaaaa')); // short UUID tail in the dim metadata line
  assert.equal(wrapper.children[1].title,'aaaaaaaa-1111-4111-8111-111111111111'); // full UUID on hover
  assert.match(wrapper.textContent,/live · Send ready/);
  // The second row keeps its title; no expander without the subagents capability.
  const plainRow=group.children[2];
  assert.match(plainRow.textContent,/Some other history/);
  assert.match(String(plainRow.children[0].className),/spacer/);
  // Expanding nests the block beneath the row and lists prefix-stripped children.
  wrapper.children[0].onclick();await f.flush();await f.flush();
  const fresh=f.el('sessions-list').children[0].children[1];
  assert.ok(fresh.children.some(n=>n.id==='subagent-block'));
  assert.match(f.el('subagents-list').textContent,/manager-quick · fixture job · native subagent · view-only/);
  assert.doesNotMatch(f.el('subagents-list').textContent,/aaaaaaaa-1111/);
  assert.equal(f.el('subagents-list').children[0].title,child.title); // full title on hover
  // Collapsing detaches the block and pauses discovery polling.
  const expanded=f.el('sessions-list').children[0].children[1];
  expanded.children[0].onclick();
  assert.ok(!f.el('sessions-list').children[0].children[1].children.some(n=>n.id==='subagent-block'));
  assert.equal(f.api.state.childExpanded,false);
  f.api.state.childNextPoll=0;const reads=f.requests.length;await f.api.poll();
  assert.equal(f.requests.length,reads);
});
test('the brief line mirrors viewer status while the details stay collapsed',async()=>{
  let fail=false;const f=fixture(()=>{if(fail)throw new Error('offline');return page([event(1)]);});
  await f.api.browse(host);
  assert.equal(f.el('history-brief').hidden,false);
  assert.match(f.el('history-brief').textContent,/complete · snapshot · 0 new events/);
  fail=true;await f.api.page('delta','delta');
  assert.match(f.el('history-brief').textContent,/History unavailable: offline/);
  assert.equal(f.el('history-brief').dataset.error,'true');
});
