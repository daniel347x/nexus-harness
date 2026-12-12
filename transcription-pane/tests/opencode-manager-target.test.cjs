// OpenCode Manager targeting seam: the production sessions.js in a Node DOM double, an offline
// schema-1 OpenCode Manager route and the real app.js editor (pane-fixture) for the cross-frame seam.
// No live pane, OpenCode, CodeNomad, process, Send or control is ever touched.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u23Selection = (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8') : '');
const conversation=(()=>{const p=path.join(__dirname,'../static/conversation-row.js');return (fs.existsSync(p)?fs.readFileSync(p,'utf8')+'\n':'')+(fs.existsSync(path.join(__dirname,'../static/conversation.js'))?fs.readFileSync(path.join(__dirname,'../static/conversation.js'),'utf8'):'')+(fs.existsSync(path.join(__dirname,'../static/conversation-rounds.js'))?'\n'+fs.readFileSync(path.join(__dirname,'../static/conversation-rounds.js'),'utf8'):'');})();
const source=fs.readFileSync(process.env.HISTORY_TEST_SOURCE || path.join(__dirname,'../static/sessions.js'),'utf8');
const presenterSource=(fs.existsSync(path.join(__dirname, '../static/conversation-presenter.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-presenter.js'), 'utf8') : '');
const core=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'),'utf8');
const shared=fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-record-text.js'),'utf8');
const reading=fs.readFileSync(path.join(__dirname,'../static/tool-reading.js'),'utf8');
const order=fs.readFileSync(path.join(__dirname,'../static/manager-order.js'),'utf8');
const SID='ses_manager000001',WORKER='ses_worker000001';
const WITNESS='a'.repeat(64);
const CLAUDE_UUID='11111111-1111-4111-8111-111111111111',CLAUDE_TARGET='T'.repeat(32);
const clone=v=>JSON.parse(JSON.stringify(v));
const env=(fields={})=>({schemaVersion:1,backend:'claude',...fields});

// The real GET /api/opencode/manager answer: a root Manager with its server creation/directory witness,
// model readback and its own newest measured call. Non-Managers answer 409 and stay view-only.
function managerState(id,{title='Manager-Session-216',witness=WITNESS,context,model,busy=false}={}) {
  return {schemaVersion:1,backend:'opencode',sessionId:id,
    target:{backend:'opencode',sessionId:id,witness},
    title,agent:'manager',model:model || {providerID:'openrouter',id:'deepseek/deepseek-v4.1',variant:'xhigh'},
    directory:'/fixture/manager-sessions',createdAt:1792000000000,busy,observedAt:1792000600,
    capabilities:{send:true,control:true,context:true},
    context:context || {status:'measured',usedTokens:120000,window:1000000,measuredAt:1792000000000,basis:'input + cache read + cache write + output + reasoning'}};
}
const openCodePage=(id,{title=id,busy=false,sessionInfo=true}={})=>({schemaVersion:1,backend:'opencode',source:'opencode',sessionRef:id,scopeRef:'main',
  fileEpoch:'oc_'+'1'.repeat(32),events:[],eventUpdates:[],hasMore:false,nextCursor:null,deltaCursor:'d_0',rowsAhead:false,status:'complete',change:'snapshot',busy,
  ...(sessionInfo?{sessionInfo:{id,title,agent:'manager',model:null,directory:'/fixture/manager-sessions',parentId:null}}:{}),
  leafRef:null,targetRef:null,indexLimit:null,branches:[],traces:[],summaryUpdates:[],subagentActivity:[],diagnostics:[]});
const claudePage=(row)=>({schemaVersion:1,backend:'claude',sessionRef:row.sessionRef,scopeRef:'scope',fileEpoch:'epoch',leafRef:'leaf',targetRef:CLAUDE_TARGET,
  events:[],eventUpdates:[],hasMore:false,nextCursor:null,deltaCursor:'d',rowsAhead:false,status:'complete',change:'snapshot',branches:[],traces:[],diagnostics:[],
  summaryUpdates:[],subagentActivity:[],indexLimit:null,contextReadout:null,targetInfo:row,liveState:{state:'running'}});
const managerRow=(id,extra={})=>({id,kind:'manager',role:'Manager',backend:'opencode',manager:true,program:null,
  title:'Manager-Session-216',agent:'manager',model:'openrouter/deepseek/deepseek-v4.1',directory:'/fixture/manager-sessions',createdAt:1792000000000,busy:false,...extra});
const workerRow=(id,extra={})=>({id,kind:'seat',quick:true,program:null,title:'⚡ quick worker · '+id,agent:'quick-worker',
  model:'openrouter/deepseek/deepseek-v4.1-flash',directory:'/fixture/manager-sessions',createdAt:1792000000000,busy:false,...extra});

function fixture({programs=[],managers={},claude=[],allPrograms=programs,allClaude=claude,embedded=true,sidebarOnly=false}={}) {
  const elements=new Map(),requests=[],messages=[],bcMessages=[],timers=new Map(),timerDelays=new Map(),listeners=[];let time=1792000600000,timerId=0;
  class Node {
    constructor(tag='div'){this.tag=tag;this.children=[];this.parentNode=null;this.dataset={};this.attributes={};this.scrollTop=0;this.clientHeight=100;this.hidden=false;this.value='';this.content='';this.offsetTop=0;this.offsetHeight=0;
      this.style={setProperty:(k,v)=>this.attributes[k]=v,removeProperty:k=>delete this.attributes[k]};
      const classes=new Set();this.classes=classes;this.classList={add:k=>classes.add(k),contains:k=>classes.has(k),toggle:(k,v)=>{if(v===undefined)v=!classes.has(k);v?classes.add(k):classes.delete(k);}};}
    set className(v){this.classes.clear();for(const k of String(v).split(/\s+/).filter(Boolean))this.classes.add(k);}get className(){return [...this.classes].join(' ');}
    set textContent(v){this.content=v;this.replaceChildren();}get textContent(){return this.content+this.children.map(x=>x.textContent).join('');}
    append(...nodes){for(const n of nodes){if(n.tag==='fragment'){this.append(...[...n.children]);continue;}n.remove();n.parentNode=this;this.children.push(n);}}
    insertBefore(node,ref){
      if(ref==null){this.append(node);return node;}
      if(!this.children.includes(ref))throw Object.assign(new Error('NotFoundError: reference node is not a child'),{name:'NotFoundError'});
      if(node===ref)return node;
      if(node.tag==='fragment'){for(const child of [...node.children])this.insertBefore(child,ref);return node;}
      node.remove();this.children.splice(this.children.indexOf(ref),0,node);node.parentNode=this;return node;
    }
    prepend(node){node.remove();node.parentNode=this;this.children.unshift(node);}
    replaceChildren(...nodes){for(const n of this.children)n.parentNode=null;this.children=[];this.append(...nodes);}
    replaceWith(node){const p=this.parentNode,i=p.children.indexOf(this);node.remove();p.children[i]=node;node.parentNode=p;this.parentNode=null;}
    remove(){if(this.parentNode){const i=this.parentNode.children.indexOf(this);this.parentNode.children.splice(i,1);this.parentNode=null;}}
    setAttribute(k,v){this.attributes[k]=v;}getAttribute(k){return this.attributes[k]??null;}removeAttribute(k){delete this.attributes[k];}toggleAttribute(name,force){const on=force===undefined?this.getAttribute(name)==null:!!force;on?this.setAttribute(name,''):this.removeAttribute(name);return on;}
    hidePopover(){}matches(){return false;}
    get scrollHeight(){return this.id==='history-viewport'?(elements.get('history-events')?.children.length||0)*100:100;}
    getBoundingClientRect(){let top=0;if(this.parentNode?.id==='history-events')top=this.parentNode.children.indexOf(this)*100-el('history-viewport').scrollTop;return {top,bottom:top+100,height:100};}
  }
  const el=name=>{if(!elements.has(name)){const n=new Node();n.id=name;elements.set(name,n);}return elements.get(name);};
  el('oc-header').hidden=true;
  let box=env({epoch:'mail',revision:1,selection:null});
  const parent={postMessage:data=>messages.push(data)},origin='http://127.0.0.1:9911';
  const view=embedded?{frameElement:{id:'claude-sessions-frame'},parent,location:{origin},
    addEventListener:(type,fn)=>{if(type==='message')listeners.push(fn);}}:null;
  const doc={hidden:false,getElementById:el,createElement:t=>new Node(t),createDocumentFragment:()=>new Node('fragment'),
    addEventListener(){},defaultView:view,body:sidebarOnly?{dataset:{view:'programs'}}:null};
  const resp=(data,status=200)=>new Response(JSON.stringify(data),{status});
  const ctx={TextEncoder,TextDecoder,AbortController,URLSearchParams,URL,Response,Date:class extends Date{static now(){return time;}},
    setTimeout:(f,ms)=>{if(ms===0){queueMicrotask(f);return 0;}timers.set(++timerId,f);timerDelays.set(timerId,ms);return timerId;},clearTimeout:i=>{timers.delete(i);timerDelays.delete(i);},setInterval(){},
    BroadcastChannel:class{postMessage(m){bcMessages.push(m);}},fetch:async(url,options)=>{
      requests.push({url,method:options?.method||'GET'});
      if(!url.startsWith('/'))throw new Error('unexpected offline request '+url);
      const u=new URL(url,'http://pane'),q=Object.fromEntries(u.searchParams);
      if(u.pathname==='/api/opencode/programs')return resp({schemaVersion:1,backend:'opencode',status:'complete',sessions:q.view?programs:allPrograms,observedAt:time/1000});
      if(u.pathname==='/api/opencode/activity')return resp({schemaVersion:1,backend:'opencode',status:'complete',observedAt:time/1000,active:programs.filter(r=>r.busy).map(r=>r.id),sessions:[]});
      if(u.pathname==='/api/opencode/turns')return resp({schemaVersion:1,backend:'opencode',status:'unavailable',id:q.id,error:'offline'});
      if(u.pathname==='/api/opencode/manager'){
        const record=managers[q.id];
        if(!record || !record.reply || record.revoked)return resp({schemaVersion:1,backend:'opencode',status:'not-manager',error:'This session is not an owned root OpenCode Manager; it stays view-only'},409);
        return resp(await record.reply()); // a reply may be a held promise: the test drives the real validation's completion
      }
      if(u.pathname==='/api/opencode/events'){
        const record=managers[q.id];
        if(!record?.page)return resp({schemaVersion:1,backend:'opencode',status:'missing',error:'OpenCode session missing'},404);
        return resp(record.page());
      }
      if(u.pathname==='/api/claude/sessions')return resp(env({sessions:q.role==='Manager'?allClaude:claude,status:'complete',hasMore:false}));
      if(u.pathname==='/api/claude/events')return resp(claudePage(claude[0]));
      if(u.pathname==='/api/tool-selection')return resp(box);
      throw new Error('unexpected offline request '+url);
    }};
  vm.runInNewContext(__u13Reader+'\n'+conversation+'\n'+shared+'\n'+core+'\n'+reading+'\n'+order+'\n'+presenterSource+'\n'+__u23Selection+'\n'+source.replace("if(typeof document!=='undefined'", "if(false && typeof document!=='undefined'"),ctx);
  ctx.document=doc;
  const api=ctx.opcClaudeHistory.create(doc);
  const flush=async(n=4)=>{for(let i=0;i<n;i++)await new Promise(r=>setImmediate(r));};
  return {api,ctx,el,requests,messages,bcMessages,timers,timerDelays,parent,origin,direct:data=>({data,source:parent,origin}),
    emit(data,{source=parent}={}){for(const fn of listeners)fn({data,source,origin});},
    flush,now:()=>time,box:value=>box=value,
    fire(id){const f=timers.get(id);assert.ok(f,'timer '+id+' is live');return f();}};
}
const find=(node,cls)=>{const out=[];const walk=n=>{if(n.classList?.contains(cls))out.push(n);for(const c of n.children||[])walk(c);};walk(node);return out;};
// A fresh page load starts Programs' home sections collapsed (sessions.js foldTree; README "start collapsed").
// These list-level checks open the section they read, exactly as one click on its heading does; a pinned
// Manager's family is a top-level tree too, so its desktop ▸ chip opens it the way a click does.
const unfoldSections=f=>{for(const key of [...f.api.state.sections.collapsed]){const group=find(f.el('sessions-list'),'session-group').find(g=>g.dataset.group===key);const head=group?.children.find(c=>c.tag==='h3');if(head?.onclick)head.onclick();}};
const unfoldPinned=f=>{const chip=find(f.el('sessions-pinned'),'session-children-fold')[0];if(chip?.onclick)chip.onclick();};
const helloOf=f=>f.messages.filter(m=>m.type==='hello').at(-1);
const applyPresence=(f,hello,editorId='editor-1',revision=7)=>f.api.targetMessage(f.direct({schemaVersion:1,type:'presence',clientId:hello.clientId,requestId:hello.requestId,editorId,targetRevision:revision}));
const tick=async(n=6)=>{for(let i=0;i<n;i++)await new Promise(r=>setImmediate(r));};
const deferred=()=>{let resolve,reject;const promise=new Promise((res,rej)=>{resolve=res;reject=rej;});return {promise,resolve,reject};};
const jsonResponse=(data,status=200)=>{const raw=JSON.stringify(data);return {ok:status<400,status,json:async()=>JSON.parse(raw),text:async()=>raw};};
// The newest numbered Manager can live in the pinned section: read both sides of the real list.
const ocRow=(f,text)=>[...find(f.el('sessions-pinned'),'oc-item'),...find(f.el('sessions-list'),'oc-item')].find(item=>item.textContent.includes(text));
// The real app.js editor (pane-fixture) with an offline full-id Manager route and the production OpenCode journal
// adapter. A gate holds one validation GET until the test releases it; nothing here reimplements a product step.
function ocEditor({managers={}}={}) {
  const {pane}=require('./pane-fixture.cjs'),editor=pane(),origin='http://127.0.0.1:9911';
  editor.ctx.location={origin};
  const requests=[],gates=new Map(),records=new Map();let serial=0;
  const gate=sid=>{const g=deferred();(gates.get(sid)||gates.set(sid,[]).get(sid)).push(g);return g;};
  const answer=data=>data instanceof Error?Promise.reject(data):
    data && typeof data.ok==='boolean' && typeof data.json==='function'?data:jsonResponse(data);
  editor.ctx.fetch=async(url,options={})=>{
    const body=options.body?JSON.parse(options.body):null;
    requests.push({url,method:options.method||'GET',body});
    const u=new URL(url,'http://pane'),route=u.pathname,sid=u.searchParams.get('id');
    if(route==='/api/opencode/manager'){
      const queued=gates.get(sid);
      if(queued?.length)return answer(await queued.shift().promise);
      if(managers[sid]===undefined)throw new Error('no Manager fixture for '+sid);
      return answer(managers[sid]);
    }
    if(route==='/api/opencode/manager-models')return jsonResponse({schemaVersion:1,backend:'opencode',models:[]});
    if(route==='/api/opencode/intent'){
      const nativeId='msg_'+(++serial).toString(16).padStart(12,'0')+'ABCDEFGHIJKLMN';
      const record={schemaVersion:1,backend:'opencode',operationId:body.operationId,kind:body.kind,intent:body,nativeId,state:'prepared',acknowledged:false};
      records.set(body.operationId,record);return jsonResponse(record);
    }
    if(route==='/api/opencode/send'){
      const record=records.get(body.operationId);
      record.state='delivered';record.acknowledged=true;return jsonResponse(record);
    }
    throw new Error('unexpected offline editor request '+url);
  };
  return {editor,requests,gate,records,origin};
}
// The frame's parent is the real editor: hello/target messages cross the actual same-origin frame boundary and the
// frame's targetIntent reaches the production opcTargetIntent; with no bridge the property is genuinely absent.
function wireEditorFrame(f,editor,{bridge=true}={}) {
  const toFrame=[],targetOrigins=[],work=[],calls=[];
  const child={postMessage:(data,targetOrigin)=>{toFrame.push(clone(data));targetOrigins.push(targetOrigin);f.api.targetMessage(f.direct(data));}};
  editor.el('claude-sessions-frame').contentWindow=child;
  f.parent.postMessage=data=>{f.messages.push(data);work.push(editor.api.handleTargetMessage({data,source:child,origin:f.origin}));};
  if(bridge&&typeof editor.ctx.opcTargetIntent==='function')
    f.parent.opcTargetIntent=intent=>{calls.push(clone(intent));return editor.ctx.opcTargetIntent(intent)===true;};
  else delete f.parent.opcTargetIntent;
  const drain=async()=>{for(let round=0;round<8;round++){const now=work.splice(0);if(now.length)await Promise.allSettled(now);await tick(4);}};
  return {child,toFrame,targetOrigins,work,calls,drain};
}

// ---------------------------------------------------------------- 1 · root Manager vs worker
test('a listed root OpenCode Manager GET-validates by its full sid and auto-targets the parent editor; a worker stays view only',async()=>{
  const f=fixture({programs:[managerRow(SID),workerRow(WORKER)],managers:{
    [SID]:{page:()=>openCodePage(SID,{title:'Manager-Session-216'}), reply:()=>managerState(SID)}}});
  await f.api.ocList();unfoldSections(f);
  // No Manager was chosen yet: the newest numbered Manager is the remembered fallback pin.
  assert.equal(f.el('sessions-pinned').hidden,false);
  const items=[...find(f.el('sessions-pinned'),'oc-item'),...find(f.el('sessions-list'),'oc-item')];
  const managerItem=items.find(item=>/Manager:/.test(item.textContent));
  assert.ok(managerItem,'the root Manager row is listed as a Manager');
  assert.match(managerItem.children[0].title,/select the validated Manager for Send\/Refine/);
  assert.equal(f.api.state.session,null,'listing a Manager neither browses nor targets');
  assert.ok(!f.requests.some(r=>r.url.startsWith('/api/opencode/manager?')),'listing never starts target validation');
  assert.equal(f.messages.length,0);
  managerItem.children[0].onclick();await f.flush(); // a Manager's row click takes its ▤ path
  const session=f.api.state.session;
  assert.equal(session.id,SID);assert.equal(session.managerClaim,'row');
  assert.equal(session.manager.target.sessionId,SID);assert.equal(session.manager.target.witness,WITNESS);
  assert.deepEqual({...session.capabilities},{history:false,nativeInput:false,controls:false,subagents:false,reconnect:false,send:true,control:true,context:true});
  assert.equal(f.el('history-target').disabled,false,'a validated Manager is selectable for Send');
  assert.equal(f.el('context-gauge').dataset.known,'true');
  assert.match(f.el('context-gauge').title,/120,000 tokens of 1,000,000 \(12\.0%\).*as of.*input \+ cache read \+ cache write \+ output \+ reasoning/);
  assert.match(f.el('history-activity').textContent,/^read \d+ s ago · .*target validated$/);
  assert.ok(f.requests.some(r=>r.url==='/api/opencode/manager?id='+SID),'the full sid is validated over GET');
  const hello=helloOf(f);assert.ok(hello,'the viewer discovers its actual parent editor');
  applyPresence(f,hello);
  const action=f.api.state.targetAction;assert.ok(action,'the validated Manager auto-targets');
  // P3 posts on the first direct presence: the target is already emitted, and its own ACK ends the action.
  const target=f.messages.filter(m=>m.type==='target').at(-1);assert.ok(target,'the first direct presence posts the target at once');
  assert.equal(target.backend,'opencode');assert.equal(target.sessionId,SID);
  assert.equal(target.automatic,true);assert.equal(target.targetRef,undefined);
  assert.deepEqual(Object.keys(target).sort(),['actionId','actionRevision','automatic','backend','clientId','editorId','schemaVersion','sessionId','targetRevision','type'].sort());
  f.api.targetMessage(f.direct({schemaVersion:1,type:'ack',clientId:target.clientId,editorId:target.editorId,actionId:target.actionId,actionRevision:target.actionRevision,applied:true,reason:'Ready: sending directly to OpenCode Manager Manager-Session-216'}));
  assert.match(f.el('target-status').textContent,/Ready: sending directly to OpenCode Manager/);

  // The ordinary worker is not validated, is not targetable and posts nothing.
  const before={targets:f.messages.filter(m=>m.type==='target').length,hello:helloOf(f).requestId};
  const workerItem=find(f.el('sessions-list'),'oc-item').find(item=>/quick worker/i.test(item.textContent));
  assert.ok(workerItem);
  workerItem.children[0].onclick();await f.flush();assert.equal(f.api.state.session.id,SID,'a childless worker row does not browse');
  find(workerItem,'session-conversation')[0].onclick();await f.flush();
  assert.equal(f.api.state.session.id,WORKER);assert.equal(f.api.state.session.manager,null);
  assert.equal(f.api.state.targetAction,null);
  assert.match(f.el('history-capabilities').textContent,/an OpenCode conversation is never a Send, Refine or control target/);
  assert.equal(f.el('history-target').disabled,true);
  assert.equal(f.messages.filter(m=>m.type==='target').length,before.targets,'a worker selection never replaces the editor target');
  assert.ok(f.requests.filter(r=>r.url==='/api/opencode/manager?id='+WORKER).length===0,'a worker row is never validated as a Manager');
  f.api.useTarget();
  assert.match(f.el('target-status').textContent,/Not a Send\/Refine target: an OpenCode conversation is view-only here/);
});

// ---------------------------------------------------------------- 2 · bare sid, empty Manager, context
test('OpenCode Managers share the Manager Sessions home, pin when selected, and keep their subagents out of Quick workers',async()=>{
  const child={id:'ses_managerCHILD',kind:'subagent',parentId:SID,program:null,title:'Manager child',agent:'explore',createdAt:1792000000010,busy:false};
  const f=fixture({programs:[managerRow(SID),child,workerRow(WORKER)],managers:{[SID]:{page:()=>openCodePage(SID),reply:()=>managerState(SID)}}});
  await f.api.ocList();unfoldSections(f);unfoldPinned(f);
  const groups=find(f.el('sessions-list'),'session-group'),managers=groups.find(g=>g.dataset.group==='managers'),quick=groups.find(g=>g.dataset.group==='folder:quick-worker');
  assert.ok(managers);
  // The highest numbered Manager is this page's fallback pin: it sits at the top with its listed subagent,
  // and its home group keeps only the inert stub.
  assert.match(f.el('sessions-pinned').textContent,/Manager-Session-216/);assert.match(f.el('sessions-pinned').textContent,/Manager child/);
  assert.match(managers.textContent,/↑ Manager-Session-216 · pinned at top/);
  assert.ok(quick);assert.doesNotMatch(quick.textContent,/Manager-Session-216|Manager child/);
  await f.api.openOpenCode(SID);await f.flush();
  assert.match(f.el('sessions-pinned').textContent,/Manager-Session-216/);
  f.api.setAllPrograms(false);assert.equal(f.api.state.sections.collapsed.has('managers'),true);
});

// The Manager Sessions order Dan reads (manager-order.js): every Manager by its Manager-Session number, highest first,
// each primary followed by its sub-sessions, Claude Code and OpenCode together, live (green dot) or not; a name without
// a number at the bottom.
test('Manager Sessions lists by Manager-Session number, each primary before its sub-sessions, both backends mixed, liveness ignored',async()=>{
  const U=n=>String(n).padStart(8,'0')+'-0000-4000-8000-000000000000';
  const claudeManager=(n,name,{open=false,createdAt,title=name}={})=>({sessionRef:'ref-'+n,uuid:U(n),executionId:'cc-'+U(n),generation:1,
    source:'host',role:'manager',displayRole:'manager',sessionLabel:name,title,nameSource:'chosen',cwd:'/fixture/manager-sessions',
    targetRef:'target-'+n,scopes:[{scopeRef:'main-'+n,label:'main'}],createdAt,lifecycle:open?'live':'sleeping',state:open?'ready':'collected',
    capabilities:open?{nativeInput:true,controls:true,reconnect:true}:{nativeInput:false,controls:false,reconnect:true},liveState:{}});
  const ocManager=(tail,title,createdAt)=>managerRow('ses_mgr'+tail.padEnd(12,'0'),{title,createdAt});
  const claude=[
    claudeManager(1,'Manager-Session-216',{open:true,createdAt:1792900000}),
    claudeManager(2,'Manager-Session-218',{open:true,createdAt:1793021400}),
    claudeManager(3,'Manager-Session-217-a',{createdAt:1793011800}),
    claudeManager(4,'Manager-Session-217',{open:true,createdAt:1792985400}),
    claudeManager(5,'Manager-Session-218-a',{open:true,createdAt:1793021700}),
    claudeManager(6,'Manager-Session-217-d',{open:true,createdAt:1793018700}),
    claudeManager(7,null,{createdAt:1792009516,title:U(7)}),
  ];
  const programs=[
    ocManager('217e','Manager-Session-217-e',1793019043),
    ocManager('217d','Manager-Session-217-d',1793018978),
    ocManager('216b','Manager-Session-216-b',1792977368),
    ocManager('216a','Manager-Session-216-a',1792972587),
    ocManager('168','Manager-Session-168 Anchor Dock instructions',1791727421),
  ];
  const f=fixture({programs,claude});
  await f.api.list();await f.api.ocList();unfoldSections(f);
  const managers=find(f.el('sessions-list'),'session-group').find(g=>g.dataset.group==='managers');assert.ok(managers);
  const describe=item=>[find(item,'name-text')[0].textContent,item.classList.contains('oc-item')?'oc':'cc',item.classList.contains('live')];
  // With no choice made, the newest numbered family is the reload fallback pin; the home group keeps stubs.
  const pinned=find(f.el('sessions-pinned'),'session-item').map(describe);
  assert.deepEqual(pinned,[['Manager-Session-218','cc',true],['Manager-Session-218-a','cc',true]]);
  assert.equal(find(managers,'session-stub').map(n=>n.textContent).join('|'),'↑ Manager-Session-218 · pinned at top|↑ Manager-Session-218-a · pinned at top');
  const names=find(managers,'session-item').map(describe);
  assert.deepEqual(names,[
    ['Manager-Session-217','cc',true],
    ['Manager-Session-217-a','cc',false],['Manager-Session-217-d','oc',false],['Manager-Session-217-d','cc',true],['Manager-Session-217-e','oc',false],
    ['Manager-Session-216','cc',true],['Manager-Session-216-a','oc',false],['Manager-Session-216-b','oc',false],
    ['Manager-Session-168 Anchor Dock instructions','oc',false],['Session 00000007','cc',false]]);
  assert.match(managers.children[0].title,/by Manager-Session number, highest first, each primary followed by its sub-sessions .*never moves a row/);
  // The same names, in that order, are what the editor's ↳ New sub-session reads (opcSidebar.managerNames).
  assert.deepEqual(JSON.parse(JSON.stringify(f.api.state.managerNames.map(n=>n.find(x=>typeof x==='string' && /Manager-Session/.test(x)) || null))),
    [...pinned,...names].map(([name])=>/Manager-Session/.test(name)?name:null));
});

test('clicking any Manager sub-session pins the complete cross-backend family, primary then letters, including closed siblings outside the view window',async()=>{
  const cc=(n,title)=>({sessionRef:'family-'+n,uuid:CLAUDE_UUID.replace(/^1/,String(n)),executionId:'cc-'+CLAUDE_UUID.replace(/^1/,String(n)),generation:1,
    source:'host',role:'manager',displayRole:'manager',sessionLabel:title,title,cwd:'/fixture/manager-sessions',
    scopes:[{scopeRef:'scope',label:'main'}],createdAt:100+n,lifecycle:'sleeping',state:'collected',capabilities:{reconnect:true},liveState:{}});
  const primary=cc(2,'Manager-Session-226'),b=cc(3,'Manager-Session-226-b'),other=cc(4,'Manager-Session-227'),old=cc(5,'Manager-Session-205');
  const a=managerRow(SID,{title:'Manager-Session-226-a',createdAt:200}),c=managerRow('ses_family226c',{title:'Manager-Session-226-c',createdAt:300});
  const impostor=workerRow(WORKER,{title:'Manager-Session-226-d mentioned by a worker'});
  const f=fixture({programs:[a,impostor],allPrograms:[a,c,impostor],claude:[primary,other],allClaude:[primary,b,other,old],managers:{
    [SID]:{page:()=>openCodePage(SID,{title:a.title}),reply:()=>managerState(SID,{title:a.title})},
    [c.id]:{page:()=>openCodePage(c.id,{title:c.title}),reply:()=>managerState(c.id,{title:c.title})}}});
  await f.api.list();await f.api.ocList();unfoldSections(f);
  const names=()=>find(f.el('sessions-pinned'),'session-item').map(item=>find(item,'name-text')[0].textContent);
  // The newest Manager always leads the top section; the chosen family sits beneath it.
  const family=['Manager-Session-226','Manager-Session-226-a','Manager-Session-226-b','Manager-Session-226-c'],expected=['Manager-Session-227',...family];
  const clickA=find(f.el('sessions-list'),'oc-item').find(item=>item.textContent.includes(a.title));
  find(clickA,'session-conversation')[0].onclick();await f.flush();
  assert.deepEqual(names(),expected,'a click on -a brings primary, closed -b and unwindowed -c along');
  assert.equal(find(f.el('sessions-pinned'),'selected').length,1,'only the clicked conversation is selected, never the whole family');
  assert.ok(f.requests.some(r=>r.url.includes('role=Manager')),'closed Claude siblings use the existing unwindowed Manager summary read');
  assert.ok(f.requests.some(r=>r.url==='/api/opencode/programs?role=Manager'),'closed OpenCode siblings use the unwindowed inventory\'s Manager rows (role=Manager)');
  assert.doesNotMatch(f.el('sessions-pinned').textContent,/mentioned by a worker/,'family names never confer Manager membership');
  const clickC=find(f.el('sessions-pinned'),'oc-item').find(item=>item.textContent.includes(c.title));
  find(clickC,'session-conversation')[0].onclick();await f.flush();assert.deepEqual(names(),expected,'clicking a different sub-session never changes family order');
  const reads=f.requests.length;f.api.inventory();f.api.inventory();assert.equal(f.requests.length,reads,'rendering makes no family reads');
  f.api.state.session=primary;f.api.inventory();assert.deepEqual(names(),expected,'a primary click uses exactly the same family');
  // A worker or a child never takes the remembered Manager family away, even through the real browse path.
  await f.api.openOpenCode(WORKER);assert.deepEqual(names(),expected,'browsing a helper keeps the chosen family');
  await f.api.openOpenCode('ses_familychild');assert.deepEqual(names(),expected,'browsing a child keeps the chosen family');
  const browseReads=f.requests.length;f.api.inventory();assert.equal(f.requests.length,browseReads,'the browse reads were the conversation, not the family');
  // No session at all (a reload, a closed editor): the remembered 226 family stays, beneath the newest 227.
  f.api.state.session=null;f.api.inventory();assert.deepEqual(names(),expected,'an explicit choice is retained with no selection');
  f.api.state.session=other;f.api.inventory();assert.deepEqual(names(),['Manager-Session-227'],'choosing the newest leaves it alone at the top');
  f.api.state.session=null;f.api.inventory();assert.deepEqual(names(),['Manager-Session-227'],'the newer choice is the one retained');
  // A deliberate swap to an older, closed family outside the window comes from the same unwindowed summaries.
  f.api.state.session=old;f.api.inventory();assert.deepEqual(names(),['Manager-Session-227','Manager-Session-205'],'an old closed numbered family sits beneath the newest too');
  assert.equal(f.requests.filter(r=>r.method==='POST').length,0,'family placement never sends or changes saved choices');
});

test('phone Programs uses the same family placement from the picker summaries, with no conversation, extra inventory read or target change',async()=>{
  const primary={source:'host',role:'manager',displayRole:'manager',sessionRef:'family-primary',uuid:CLAUDE_UUID,executionId:'cc-'+CLAUDE_UUID,
    sessionLabel:'Manager-Session-226',title:'Manager-Session-226',scopes:[{scopeRef:'scope',label:'main'}],createdAt:100,lifecycle:'sleeping',capabilities:{},liveState:{}};
  const a=managerRow(SID,{title:'Manager-Session-226-a',createdAt:200}),b={...primary,sessionRef:'family-b',uuid:CLAUDE_UUID.replace(/^1/,'2'),executionId:'cc-'+CLAUDE_UUID.replace(/^1/,'2'),sessionLabel:'Manager-Session-226-b',title:'Manager-Session-226-b'};
  const f=fixture({sidebarOnly:true,claude:[],programs:[a]});await f.api.list();await f.api.ocList();
  const before=f.requests.length;
  f.api.selectManagerFamily(a,[b,a,primary]);
  assert.deepEqual(find(f.el('sessions-pinned'),'session-item').map(item=>find(item,'name-text')[0].textContent),
    ['Manager-Session-226','Manager-Session-226-a','Manager-Session-226-b']);
  assert.equal(f.api.state.session,null,'the sidebar does not become a second viewer/Send target');
  assert.equal(f.requests.length,before,'the phone already read all Manager summaries');
  f.api.selectManagerFamily(primary,[b,a,primary]);
  assert.deepEqual(find(f.el('sessions-pinned'),'session-item').map(item=>find(item,'name-text')[0].textContent),
    ['Manager-Session-226','Manager-Session-226-a','Manager-Session-226-b']);
});

test('a bare full sid reopens and validates without any inventory; an empty Manager is usable and its measured context is its own',async()=>{
  const f=fixture({programs:[],managers:{
    [SID]:{page:()=>openCodePage(SID,{title:'Fresh empty Manager'}), reply:()=>managerState(SID,{title:'Fresh empty Manager'})}}});
  f.api.state.lastContext={identity:'host:some-claude',occupancy_tokens:999999,window_tokens:1000000,measured_at:1792000000};
  await f.api.openOpenCode(SID);await f.flush();
  assert.equal(f.api.state.session.id,SID);assert.equal(f.api.state.rows.size,0,'the new Manager has no rows yet');
  assert.equal(f.api.state.blocked,false);
  assert.equal(f.api.state.session.manager.target.sessionId,SID);
  assert.match(f.el('context-gauge').title,/120,000 tokens/);assert.doesNotMatch(f.el('context-gauge').title,/999,999|some-claude/,'no Claude figure is carried into an OpenCode Manager');
  assert.ok(f.api.state.targetAction,'an empty/new Manager still auto-targets');
  // A real page reload has a new shell AND selection owner, not a half-cleared old owner.
  // The editor's launch notice names the same full sid on that fresh page.
  const reopened=fixture({programs:[],managers:{
    [SID]:{page:()=>openCodePage(SID,{title:'Fresh empty Manager'}),reply:()=>managerState(SID,{title:'Fresh empty Manager'})}}});
  const before=reopened.requests.filter(r=>r.url==='/api/opencode/manager?id='+SID).length;
  reopened.emit({schemaVersion:1,type:'browse-opencode',sessionId:SID});await reopened.flush();
  assert.equal(reopened.api.state.session.id,SID);
  assert.equal(reopened.requests.filter(r=>r.url==='/api/opencode/manager?id='+SID).length,before+1);
  assert.ok(reopened.api.state.targetAction,'browse-opencode auto-targets the validated Manager');
  assert.ok(!reopened.requests.some(r=>/\/api\/(?:opencode\/programs|claude\/sessions)/.test(r.url)),
    'a fresh-page bare sid needs no inventory');
});

// ---------------------------------------------------------------- 3 · unknown context never gates Send
test('an unknown measured context stays unknown, keeps its own honest readback and never disables Send',async()=>{
  const unknown={status:'unknown',usedTokens:null,window:null,measuredAt:null,basis:'input + cache read + cache write + output + reasoning'};
  const f=fixture({programs:[managerRow(SID)],managers:{
    [SID]:{page:()=>openCodePage(SID), reply:()=>managerState(SID,{context:unknown})}}});
  await f.api.openOpenCode(SID);await f.flush();
  assert.equal(f.el('context-gauge').dataset.known,'false');
  assert.match(f.el('context-gauge').title,/Context: unknown · OpenCode Manager reported no measured call yet/);
  assert.equal(f.el('history-target').disabled,false,'unknown context does not revoke Send');
  assert.equal(f.api.state.session.capabilities.send,true);
  assert.equal(f.api.state.session.manager.context.status,'unknown');
});

// ---------------------------------------------------------------- 4 · a revoked Manager
test('a Manager that stops validating loses Send authority on its own read, without a stale target or a Claude fallback',async()=>{
  const record={page:()=>openCodePage(SID), reply:()=>managerState(SID)};
  const f=fixture({programs:[managerRow(SID)],managers:{[SID]:record}});
  await f.api.openOpenCode(SID);await f.flush();
  assert.equal(f.el('history-target').disabled,false);
  assert.ok(f.api.state.session.manager);
  record.revoked=true;
  f.api.state.ocManagerNextPoll=0;await f.api.poll();await f.flush();
  assert.equal(f.api.state.session.manager.target.sessionId,SID,'the facts remain visible');
  assert.equal(f.api.state.session.target,null);
  assert.equal(f.api.state.session.capabilities.send,false);
  assert.equal(f.el('history-target').disabled,true,'a revoked Manager is not a Send target');
  assert.equal(f.api.state.session.managerIdentityChanged,true);
  assert.match(f.el('history-capabilities').textContent,/Manager validation failed|identity changed/);
  assert.equal(f.messages.filter(m=>m.type==='target').length,0,'revocation never sends or falls back to Claude');
});

// ---------------------------------------------------------------- 5 · same-origin parent protocol
test('targeting is posted only to the actual same-origin parent editor; BroadcastChannel discovers duplicate tabs but never receives it',async()=>{
  const f=fixture({programs:[managerRow(SID)],managers:{
    [SID]:{page:()=>openCodePage(SID), reply:()=>managerState(SID)}}});
  await f.api.openOpenCode(SID);await f.flush();
  // A duplicate pane tab answers over BroadcastChannel only: discovery, never authority.
  const hello=helloOf(f);
  f.api.targetMessage({data:{schemaVersion:1,type:'presence',clientId:hello.clientId,requestId:hello.requestId,editorId:'other-tab',targetRevision:2}});
  const first=f.api.state.targetAction;
  assert.equal(f.messages.filter(m=>m.type==='target').length,0,'no parent presence, no applied target');
  assert.equal(first.editorId,null,'another tab is discovery only, never authority');
  assert.ok(first.editors.has('other-tab'));
  assert.equal(f.api.state.targetAction,first,'the action keeps waiting for the actual parent editor');
  assert.ok(f.bcMessages.some(m=>m.type==='hello'),'the duplicate-tab discovery hello is still sent');
  // A deliberate manual action addresses the real parent editor only; a later tab answer never receives it.
  f.api.useTarget();const manual=f.api.state.targetAction;const manualHello=helloOf(f);
  f.api.targetMessage({data:{schemaVersion:1,type:'presence',clientId:manualHello.clientId,requestId:manualHello.requestId,editorId:'other-tab',targetRevision:3}});
  applyPresence(f,manualHello,'parent-editor',9);
  const target=f.messages.filter(m=>m.type==='target').at(-1);
  assert.ok(target,'the first direct presence posts the target at once');
  assert.equal(target.editorId,'parent-editor');assert.equal(target.targetRevision,9);assert.equal(target.automatic,undefined);
  assert.deepEqual(Object.keys(target).sort(),['actionId','actionRevision','backend','clientId','editorId','schemaVersion','sessionId','targetRevision','type'].sort());
  assert.equal(target.targetRef,undefined);assert.equal(target.uuid,undefined);assert.equal(target.executionId,undefined,'no Claude field is fabricated');
  // Standalone /sessions is read-only: it opens the Manager but never targets anything.
  const standalone=fixture({embedded:false,programs:[managerRow(SID)],managers:{[SID]:{page:()=>openCodePage(SID),reply:()=>managerState(SID)}}});
  await standalone.api.openOpenCode(SID);await standalone.flush();
  assert.equal(standalone.api.state.targetAction,null);
  assert.equal(standalone.messages.length,0);
  standalone.api.useTarget();
  assert.match(standalone.el('target-status').textContent,/standalone sessions is read-only/);
  assert.equal(standalone.messages.length,0);
});

// ---------------------------------------------------------------- 5 · late native action
test('a delayed native Claude target action is suppressed when a validated OpenCode Manager is selected',async()=>{
  const claudeRow={sessionRef:'mgr',uuid:CLAUDE_UUID,title:'Native Manager',source:'host',role:'Manager',state:'ready',lifecycle:'live',executionId:'cc-'+CLAUDE_UUID,generation:1,
    targetRef:CLAUDE_TARGET,capabilities:{nativeInput:true,controls:true,subagents:false},scopes:[{scopeRef:'scope',label:'main'}]};
  const f=fixture({programs:[managerRow(SID)],claude:[claudeRow],managers:{[SID]:{page:()=>openCodePage(SID),reply:()=>managerState(SID)}}});
  await f.api.browse(claudeRow);await f.flush();
  const native=f.api.state.targetAction;assert.ok(native,'the live Claude Manager auto-targets first');
  const nativeHello=helloOf(f);
  await f.api.openOpenCode(SID);await f.flush();
  assert.equal(f.api.state.targetAction?.backend,'opencode');
  // The native action's own presence arrives genuinely late, after the new choice replaced it: it can
  // neither speak for the OpenCode action nor deliver a stale Claude target.
  applyPresence(f,nativeHello,'late-claude-editor',3);
  assert.equal(f.messages.filter(m=>m.type==='target'&&m.targetRef===CLAUDE_TARGET).length,0,'a late native presence never retargets the editor under an OpenCode Manager');
  assert.equal(f.api.state.targetAction.editorId,null,'the stale native presence does not speak for the OpenCode choice');
  const hello=helloOf(f);assert.notEqual(hello,nativeHello);applyPresence(f,hello,'parent-editor',9);
  const posted=f.messages.filter(m=>m.type==='target').at(-1);assert.ok(posted,'the OpenCode choice posts on its own direct presence');
  assert.equal(posted.backend,'opencode');assert.equal(posted.sessionId,SID);assert.equal(posted.targetRef,undefined);
});

// ---------------------------------------------------------------- 6 · real app.js editor
test('the real editor adopts the validated OpenCode Manager over the same frame protocol, GET only, keeping its draft; a worker selection leaves it in place',async()=>{
  const {pane}=require('./pane-fixture.cjs'),editor=pane();
  const managerConverter=fs.readFileSync(path.join(__dirname,'../static/opencode-manager.js'),'utf8');
  vm.runInContext(managerConverter,editor.ctx);
  editor.ctx.location={origin:'http://127.0.0.1:9911'};
  const editorRequests=[];
  editor.ctx.fetch=async(url,options)=>{
    editorRequests.push({url,method:options?.method||'GET'});
    if(url.startsWith('/api/opencode/manager?'))return {ok:true,json:async()=>managerState(SID,{title:'Manager-Session-216'})};
    if(url.startsWith('/api/opencode/manager-models'))throw new Error('offline model catalog');
    throw new Error('unexpected offline editor request '+url);
  };
  editor.api.state.editorId='editor';
  editor.box.value='draft for Manager-Session-216, never lost';
  const f=fixture({programs:[managerRow(SID),workerRow(WORKER)],managers:{
    [SID]:{page:()=>{throw new Error('history unavailable for this test');},reply:()=>managerState(SID)},
    [WORKER]:{page:()=>openCodePage(WORKER,{title:'Quick worker'}),reply:null}}});
  // The editor is the actual same-origin parent frame; replies come back through the frame.
  const work=[],child={postMessage:data=>f.api.targetMessage(f.direct(data))};
  editor.el('claude-sessions-frame').contentWindow=child;
  f.parent.postMessage=data=>{f.messages.push(data);work.push(editor.api.handleTargetMessage({data,source:child,origin:f.origin}));};
  await f.api.openOpenCode(SID);await f.flush();await Promise.all(work);await tick();
  // P3 delivers the target on the first direct presence, and the editor's final ACK ends the viewer's
  // action by itself: no discovery timer is fired, and the retired intermediate action is not required.
  assert.equal(f.api.state.targetAction,null,'the real editor’s final ACK finishes the viewer action');
  assert.match(f.el('target-status').textContent,/Ready: sending directly to OpenCode Manager/);
  assert.equal(editor.api.state.ocManagerTarget.sessionId,SID);
  assert.equal(editor.api.state.ocManager.title,'Manager-Session-216');
  assert.equal(editor.el('send-btn').disabled,false,'the editor shows the validated Manager Send even when the viewer history read fails');
  assert.match(editor.el('status').textContent,/Ready: sending directly to OpenCode Manager/);
  assert.equal(editor.box.value,'draft for Manager-Session-216, never lost');
  assert.ok(editorRequests.length>0);assert.ok(editorRequests.every(r=>r.method==='GET'),'selection only GETs, never launches or sends');
  // A worker selection in the viewer posts no target and leaves the editor's OpenCode Manager untouched.
  const targets=f.messages.filter(m=>m.type==='target').length,revision=editor.api.state.targetRevision;
  await f.api.openOpenCode(WORKER);await f.flush();
  assert.equal(f.messages.filter(m=>m.type==='target').length,targets);
  assert.equal(editor.api.state.ocManagerTarget.sessionId,SID);
  assert.equal(editor.api.state.targetRevision,revision);
});

test('selecting another Manager revokes the previous one at once: a failed or timed-out selection leaves no Send target in either runtime',async()=>{
  const {pane}=require('./pane-fixture.cjs'),editor=pane();
  const origin='http://127.0.0.1:9911';editor.ctx.location={origin};
  const requests=[];let ocValid=true;
  editor.ctx.fetch=async(url,options)=>{
    requests.push({url,method:options?.method||'GET'});
    if(url.startsWith('/api/opencode/manager?')){if(!ocValid)throw new Error('offline OpenCode read');return {ok:true,json:async()=>managerState(SID)};}
    if(url.startsWith('/api/opencode/manager-models'))throw new Error('offline model catalog');
    if(url.startsWith('/api/claude/events?'))throw new Error('pane host read deadline');
    throw new Error('unexpected offline editor request '+url);
  };
  editor.api.state.editorId='editor';
  const child={postMessage:()=>{}};editor.el('claude-sessions-frame').contentWindow=child;
  const action=(n,fields)=>editor.api.handleTargetMessage({data:{schemaVersion:1,type:'target',clientId:'viewer',editorId:'editor',
    actionId:'a'+n,actionRevision:n,targetRevision:editor.api.state.targetRevision,...fields},source:child,origin});
  // OpenCode Manager 180 is the Send target; Dan clicks a Claude Manager whose validation fails (slow host).
  await action(1,{backend:'opencode',sessionId:SID,automatic:true});
  assert.equal(editor.api.state.ocManagerTarget.sessionId,SID);
  await action(2,{targetRef:CLAUDE_TARGET,automatic:true});
  assert.equal(editor.api.state.ocManagerTarget,null,'the previous OpenCode Manager is no longer the Send target');
  assert.equal(editor.api.state.claudeTarget,null);
  editor.box.value='must not reach the previous Manager';
  await editor.api.send();
  assert.ok(requests.every(r=>r.method==='GET'),'Send went nowhere: no POST to the previous Manager');
  // The reverse: a Claude Manager is the target and its recovery hint must not survive a failed OpenCode selection.
  editor.api.state.claudePendingSelection=null;
  editor.api.state.claudeTarget=editor.api.state.claudeTargetHint={targetRef:CLAUDE_TARGET,source:'host',role:'Manager',executionId:'cc-'+CLAUDE_UUID,uuid:CLAUDE_UUID,generation:1};
  ocValid=false;
  await action(3,{backend:'opencode',sessionId:'ses_manager000002'});
  assert.equal(editor.api.state.claudeTarget,null,'the previous Claude Manager is no longer the Send target');
  assert.equal(editor.api.state.claudeTargetHint,null,'and no poll can quietly reselect it');
  assert.equal(editor.api.state.ocManagerTarget,null);
  // Reselecting the same Manager is not a switch: its authority stays while it revalidates.
  ocValid=true;await action(4,{backend:'opencode',sessionId:SID});
  assert.equal(editor.api.state.ocManagerTarget.sessionId,SID);
  ocValid=false;await action(5,{backend:'opencode',sessionId:SID});
  assert.equal(editor.api.state.ocManagerTarget?.sessionId,SID,'a failed revalidation of the same Manager is not a switch');
});

// ---------------------------------------------------------------- 7 · unwindowed Manager summaries: reload fallback
const claudeManagerRow=(n,name,{lifecycle='sleeping',createdAt=1792000000}={})=>({sessionRef:'reload-'+n,uuid:n.toString(16).padStart(8,'0')+'-0000-4000-8000-000000000000',
  executionId:'cc-'+n.toString(16).padStart(8,'0')+'-0000-4000-8000-000000000000',generation:1,
  source:'host',role:'manager',displayRole:'manager',sessionLabel:name,title:name,nameSource:'chosen',cwd:'/fixture/manager-sessions',
  targetRef:'target-'+n,scopes:[{scopeRef:'main-'+n,label:'main'}],createdAt,lifecycle,state:lifecycle==='live'?'ready':'collected',capabilities:{},liveState:{}});
test('the list cadence reads both unwindowed Manager summaries once and the fallback pins the highest, even an old closed one outside the window',async()=>{
  // The windowed pages (list /m style) hold only what is recent; the full Manager summaries hold the
  // closed older rows too. No Manager is chosen: the highest number wins, whatever its age or backend.
  const rows={
    windowed:claudeManagerRow(1010,'Manager-Session-216'),
    outside:claudeManagerRow(1011,'Manager-Session-221',{createdAt:1790000000}),
    ocWindowed:managerRow('ses_reload218x',{title:'Manager-Session-218',createdAt:1791000000}),
    ocOutside:managerRow('ses_reload220x',{title:'Manager-Session-220',createdAt:1789000000})};
  const f=fixture({claude:[rows.windowed],allClaude:[rows.windowed,rows.outside],programs:[rows.ocWindowed],allPrograms:[rows.ocWindowed,rows.ocOutside]});
  await f.api.list();await f.api.ocList();await f.flush();unfoldSections(f);
  assert.equal(f.requests.filter(r=>r.url.startsWith('/api/claude/') && r.url.includes('role=Manager')).length,1,'one full Manager summary read on the list cadence');
  assert.equal(f.requests.filter(r=>r.url==='/api/opencode/programs?role=Manager').length,1,'the unwindowed OpenCode Manager rows are read on the same cadence');
  assert.equal(f.requests.filter(r=>r.url==='/api/opencode/programs').length,0,'never the whole OpenCode program inventory');
  assert.ok(f.requests.filter(r=>r.url.includes('view=')).every(r=>!r.url.includes('role=Manager')),'the windowed inventory never carries the unwindowed role=Manager read');
  assert.deepEqual(Array.from(f.api.state.inventory,r=>r.sessionLabel),['Manager-Session-216'],'the windowed page still holds only the recent Manager');
  assert.deepEqual(Array.from(f.api.state.oc.rows,r=>r.title),['Manager-Session-218'],'the windowed OpenCode page still holds only its recent Manager');
  assert.deepEqual(Array.from(f.api.state.managerFamilyRows.claude,r=>r.sessionLabel),['Manager-Session-216','Manager-Session-221']);
  assert.deepEqual(Array.from(f.api.state.managerFamilyRows.opencode,r=>r.title),['Manager-Session-218','Manager-Session-220']);
  const pinned=()=>find(f.el('sessions-pinned'),'session-item').map(item=>find(item,'name-text')[0].textContent);
  assert.deepEqual(pinned(),['Manager-Session-221'],'the highest numbered Manager, closed and outside the window, is the reload fallback pin');
  assert.match(f.el('sessions-list').textContent,/↑ Manager-Session-221 · pinned at top/);
  const windowed=f.requests.length;await f.api.list();
  assert.equal(f.requests.filter(r=>r.url.startsWith('/api/claude/') && r.url.includes('role=Manager')).length,1,'a second list inside the cadence never re-reads the full summaries');
  assert.equal(f.requests.filter(r=>r.url==='/api/opencode/programs?role=Manager').length,1,'nor the OpenCode Manager rows');
  assert.ok(f.requests.length>windowed,'the ordinary windowed inventory still refreshes');
  assert.deepEqual(pinned(),['Manager-Session-221']);
});
test('phone Programs retains the last chosen Manager family and falls back to the newest number from the full picker rows',async()=>{
  const recent=claudeManagerRow(1012,'Manager-Session-216'),higher=claudeManagerRow(1013,'Manager-Session-219',{createdAt:1790000000});
  const worker=workerRow('ses_phonepeek',{title:'⚡ quick worker · phone'});
  const f=fixture({sidebarOnly:true,claude:[recent],allClaude:[recent,higher],programs:[],allPrograms:[]});
  await f.api.list();
  const before=f.requests.length;
  const pinned=()=>find(f.el('sessions-pinned'),'session-item').map(item=>find(item,'name-text')[0].textContent);
  // No picker choice yet: the full rows' highest number is the fallback pin, even outside the window.
  f.api.selectManagerFamily(null,[recent,higher]);
  assert.deepEqual(pinned(),['Manager-Session-219']);
  assert.equal(f.api.state.managerFamilyRows.claude.length,2,'the phone keeps every full picker row, not only the selected family');
  assert.equal(f.api.state.session,null,'Programs never becomes a second viewer or Send target');
  // A chosen Manager sticks even when the picker answers null or a non-Manager row.
  f.api.selectManagerFamily(recent,[recent,higher]);
  assert.deepEqual(pinned(),['Manager-Session-216']);
  f.api.selectManagerFamily(null,[recent,higher]);
  assert.deepEqual(pinned(),['Manager-Session-216'],'null keeps the last chosen Manager');
  f.api.selectManagerFamily(worker,[recent,higher]);
  assert.deepEqual(pinned(),['Manager-Session-216'],'a non-Manager row never replaces the choice');
  f.api.selectManagerFamily(higher,[recent,higher]);
  assert.deepEqual(pinned(),['Manager-Session-219']);
  assert.equal(f.requests.length,before,'the phone reuses its already-read picker rows: no extra reads');
});

// ---------------------------------------------------------------- U41 · the Manager-choice handoff
const clickManager=(f,text)=>{const item=ocRow(f,text);assert.ok(item,text+' is listed');item.children[0].onclick();};
// P1: a validation that resolves below a newer choice is discarded, and its mismatched acceptance never
// aborts the newer validation; the editor ACKs the contract's superseded message.
test('U41 P1 · an OpenCode validation below the pending choice cannot reinstate A',async()=>{
  const A='ses_managerlateA01',B='ses_managerlateB02',C='ses_managerlateC03',D='ses_managerlateD04';
  const {editor,gate,requests}=ocEditor({managers:{[A]:managerState(A),[B]:managerState(B),[C]:managerState(C),[D]:managerState(D)}});
  const replies=[],child={postMessage:data=>replies.push(data)};
  editor.el('claude-sessions-frame').contentWindow=child;editor.api.state.editorId='editor';
  const deliver=data=>editor.api.handleTargetMessage({data,source:child,origin:'http://127.0.0.1:9911'});
  const target=(n,sid)=>({schemaVersion:1,type:'target',clientId:'viewer',editorId:'editor',actionId:'choice'+n,actionRevision:n,targetRevision:editor.api.state.targetRevision,backend:'opencode',sessionId:sid,automatic:true});
  const intent=fields=>{assert.equal(typeof editor.ctx.opcTargetIntent,'function','the editor provides the bridge');return editor.ctx.opcTargetIntent(fields);};
  const ack=n=>replies.filter(m=>m.type==='ack'&&m.actionId==='choice'+n).at(-1);
  // A's GET is in flight when B becomes the pending choice; A's success must neither restore A nor abort B.
  const gateA=gate(A),aFlight=deliver(target(1,A));
  assert.equal(intent({clientId:'viewer',selectionRevision:2,target:{backend:'opencode',sessionId:B}}),true);
  const gateB=gate(B),bFlight=deliver(target(2,B));
  assert.equal(editor.api.state.pendingTarget.target.sessionId,B);
  const revision=editor.api.state.targetRevision,status=editor.el('status').textContent,reads=requests.length;
  await assert.rejects(editor.api.acceptOpenCodeManager(A,revision,()=>true),
    error=>error.superseded===true&&error.message==='a newer Manager choice won; not applied',
    'A mismatched acceptance is discarded before fetching or aborting B');
  assert.equal(requests.length,reads);
  assert.equal(editor.api.state.targetValidationAbort.signal.aborted,false);
  gateA.resolve(managerState(A));
  await aFlight;await tick();
  assert.equal(ack(1).applied,false);
  assert.equal(ack(1).reason,'a newer Manager choice won; not applied');
  assert.equal(editor.api.state.ocManagerTarget,null,'the late A success never becomes authority');
  assert.equal(editor.api.state.targetValidationAbort.signal.aborted,false,'the mismatched acceptance never aborts B');
  assert.equal(editor.api.state.pendingTarget.target.sessionId,B);
  assert.equal(editor.api.state.targetRevision,revision,'A stale success never advances targetRevision');
  assert.equal(editor.api.state.claudeTargetError,null);
  assert.equal(editor.el('status').textContent,status,'A stale validation emits no editor status');
  gateB.resolve(managerState(B));
  await bFlight;await tick();
  assert.equal(ack(2).applied,true);
  assert.equal(editor.api.state.ocManagerTarget.sessionId,B);
  // A's late failure is discarded the same way, and the newer choice D keeps its validation.
  const gateC=gate(C),cFlight=deliver(target(3,C));
  assert.equal(intent({clientId:'viewer',selectionRevision:4,target:{backend:'opencode',sessionId:D}}),true);
  const gateD=gate(D),dFlight=deliver(target(4,D));
  gateC.resolve(jsonResponse({schemaVersion:1,backend:'opencode',status:'not-manager',error:'This session is not an owned root OpenCode Manager; it stays view-only'},409));
  await cFlight;await tick();
  assert.equal(ack(3).applied,false);
  assert.equal(ack(3).reason,'a newer Manager choice won; not applied');
  assert.equal(editor.api.state.ocManagerTarget,null,'the late A error never restores a target');
  assert.equal(editor.api.state.targetValidationAbort.signal.aborted,false,'the late failure never aborts D');
  gateD.resolve(managerState(D));
  await dFlight;await tick();
  assert.equal(ack(4).applied,true);
  assert.equal(editor.api.state.ocManagerTarget.sessionId,D);
});
// T42 ports the OpenCode half of the P1 piece check through the same real editor fixture.
const U41 = require('./u41-target-fixture.cjs');
const u41OpenCodeTarget = () => ({backend:'opencode', sessionId:'ses_piececheckA01',
  witness:'a'.repeat(64), title:'Manager-Session-410'});
const u41OpenCodeRead = (request, target) => request.path === '/api/opencode/manager' &&
  request.query.id === target.sessionId;
const u41Outcome = promise => promise.then(value => ({value}), error => ({error}));
const u41TargetSnapshot = f => ({
  authority:f.api.state.ocManagerTarget ? U41.intentOf(f.api.state.ocManagerTarget) :
    f.api.state.claudeTarget ? U41.intentOf(f.api.state.claudeTarget) : null,
  revision:f.api.state.targetRevision, nativeStatus:f.api.state.nativeTargetStatus,
  targetError:f.api.state.claudeTargetError, status:f.el('status').textContent, words:f.box.value,
});

test('U41 P1 · a withdrawn choice cannot revive an OpenCode validation begun before it', async t => {
  for (const entry of ['direct acceptance', 'start-up restoration']) {
    await t.test('U41 P1 · OpenCode ' + entry, async child => {
      const A = u41OpenCodeTarget(), B = U41.manager('B', 411);
      const f = U41.editor(child, {records:[A, B]});
      f.box.value = '  The words belong to the newer choice 雪.  ';
      if (entry === 'start-up restoration') {
        f.storage.set(f.api.K.backend, 'claude');
        f.storage.set(f.api.K.managerTarget, JSON.stringify({
          backend:'opencode', target:U41.copy(A), selection:'saved-selection',
        }));
      }
      assert.equal(f.api.state.pendingTarget, null);
      const held = f.hold(request => u41OpenCodeRead(request, A));
      const flight = u41Outcome(entry === 'start-up restoration' ?
        f.api.initializeTargetState() :
        f.api.acceptOpenCodeManager(A.sessionId, f.api.state.targetRevision, () => true));
      await held.entered;
      assert.equal(f.intent(B, 2), true);
      const withdrawn = f.api.state.pendingTarget;
      assert.equal(f.intent(null, 2), true);
      assert.equal(withdrawn.failed, 'Target not applied: the selected Manager did not validate');
      const before = u41TargetSnapshot(f);
      assert.equal(before.authority, null);
      assert.equal(before.nativeStatus, withdrawn.failed);
      held.release();
      const result = await flight, after = u41TargetSnapshot(f);
      child.diagnostic(JSON.stringify({entry, backend:'opencode', before, after,
        superseded:result.error?.superseded || false}));
      assert.deepEqual(after, before,
        'Withdrawing failed B must not publish A, move targetRevision or replace B’s failure text');
      if (entry === 'direct acceptance') assert.equal(result.error?.superseded, true);
    });
  }
});

test('U41 P1 · withdrawal discards an OpenCode validation begun under that choice', async t => {
  const A = u41OpenCodeTarget(), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 1), true);
  const held = f.hold(request => u41OpenCodeRead(request, A));
  const flight = u41Outcome(f.api.acceptOpenCodeManager(A.sessionId, f.api.state.targetRevision, () => true));
  await held.entered;
  assert.equal(f.intent(null, 1), true);
  const before = u41TargetSnapshot(f);
  held.release();
  assert.equal((await flight).error?.superseded, true);
  assert.deepEqual(u41TargetSnapshot(f), before);
});

test('U41 P1 · a newer OpenCode validation supersedes a rejection under the same pending choice', async t => {
  const A = u41OpenCodeTarget(), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 1), true);
  const choice = f.api.state.pendingTarget;
  const olderRead = f.hold(request => u41OpenCodeRead(request, A));
  const older = u41Outcome(f.api.acceptOpenCodeManager(A.sessionId, f.api.state.targetRevision, () => true));
  await olderRead.entered;
  const newerRead = f.hold(request => u41OpenCodeRead(request, A));
  const newer = u41Outcome(f.api.acceptOpenCodeManager(A.sessionId, f.api.state.targetRevision, () => true));
  await newerRead.entered;
  const controller = f.api.state.targetValidationAbort;
  olderRead.reject(Error('The older authority read failed after its replacement started'));
  const displaced = await older;
  assert.equal(displaced.error?.superseded, true);
  assert.equal(displaced.error.message, 'a newer Manager choice won; not applied');
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.api.state.targetValidationAbort, controller);
  assert.equal(controller.signal.aborted, false);
  assert.equal(u41TargetSnapshot(f).authority, null);
  newerRead.release();
  assert.ok((await newer).value);
  assert.deepEqual(u41TargetSnapshot(f).authority, U41.intentOf(A));
  assert.equal(f.api.state.pendingTarget, null);
});

// T43 keeps the repaired validation controls and drives the real query-only launch journal.
test('U41 P1 · ignored bridge calls do not supersede the current OpenCode validation', async t => {
  const A = u41OpenCodeTarget(), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 2), true);
  const held = f.hold(request => u41OpenCodeRead(request, A));
  const flight = u41Outcome(f.api.acceptOpenCodeManager(A.sessionId, f.api.state.targetRevision, () => true));
  await held.entered;
  const choice = f.api.state.pendingTarget, epoch = f.api.state.choiceEpoch;
  const controller = f.api.state.targetValidationAbort;
  const before = u41TargetSnapshot(f), requests = f.requests.length, storage = [...f.storage];
  assert.equal(f.intent(A, 1), false);
  assert.equal(f.intent(null, 1), false);
  assert.equal(f.intent(null, 2, 'another-frame'), false);
  assert.equal(f.ctx.opcTargetIntent({clientId:'u41-frame', selectionRevision:3,
    target:{backend:'opencode', sessionId:'not a session'}}), false);
  assert.equal(f.api.state.choiceEpoch, epoch);
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.api.state.targetValidationAbort, controller);
  assert.equal(controller.signal.aborted, false);
  assert.deepEqual(u41TargetSnapshot(f), before);
  assert.deepEqual([...f.storage], storage);
  assert.equal(f.requests.length, requests);
  held.release();
  assert.ok((await flight).value);
  assert.deepEqual(u41TargetSnapshot(f).authority, U41.intentOf(A));
  assert.equal(f.api.state.pendingTarget, null);
  assert.equal(f.api.state.targetRevision, before.revision + 1);
});

test('U41 P1 · a displaced Claude validation cannot abort the chosen OpenCode validation at entry', async t => {
  const A = U41.manager('A', 410), B = u41OpenCodeTarget();
  const f = U41.editor(t, {records:[A, B]});
  assert.equal(f.intent(B, 2), true);
  const held = f.hold(request => u41OpenCodeRead(request, B));
  const chosen = u41Outcome(f.api.acceptOpenCodeManager(B.sessionId, f.api.state.targetRevision, () => true));
  await held.entered;
  const choice = f.api.state.pendingTarget, controller = f.api.state.targetValidationAbort;
  const before = u41TargetSnapshot(f), requests = f.requests.length;
  const rejected = await u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision - 1, () => true));
  assert.equal(rejected.error?.superseded, true, 'Choice ownership wins before the revision check');
  assert.equal(rejected.error.message, 'a newer Manager choice won; not applied');
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.api.state.targetValidationAbort, controller);
  assert.equal(controller.signal.aborted, false);
  assert.equal(f.requests.length, requests);
  assert.deepEqual(u41TargetSnapshot(f), before);
  held.release();
  assert.ok((await chosen).value);
  assert.deepEqual(u41TargetSnapshot(f).authority, U41.intentOf(B));
});

async function u41OpenCodeLaunchFixture(t, opening = null) {
  const A = {...u41OpenCodeTarget(), sessionId:'ses_' + 'a'.repeat(12) + 'X'.repeat(14)};
  const B = U41.manager('B', 411), f = U41.editor(t, {records:[A, B]});
  f.storage.set(f.api.K.backend, 'claude');
  await f.api.initializeTargetState();
  f.box.value = '  Do not send these words to the older launch 雪.  ';
  const api = f.api.openCodeManagerApi(), operationId = '11111111-2222-4333-8444-555555555555';
  const record = api.save({
    operationId, kind:'launch', nativeId:A.sessionId, phase:'observed', createdAt:Date.now(),
    launchSelection:f.storage.get(f.api.K.managerTarget) ?? null,
    launchRevision:f.api.state.targetRevision, launchPage:f.api.state.pageEpoch,
    ...(opening === null ? {} : {opening}),
    intent:{schemaVersion:1, backend:'opencode', operationId, kind:'launch',
      name:A.title, agent:'manager', model:{providerID:'openai', id:'fixture-model'}},
    receipt:{schemaVersion:1, backend:'opencode', operationId, kind:'launch',
      nativeId:A.sessionId, intentRef:operationId, state:'accepted', acknowledged:false},
  });
  assert.equal(api.acknowledged(record), false);
  const receipt = {schemaVersion:1, backend:'opencode', operationId, kind:'launch',
    nativeId:A.sessionId, intent:U41.copy(record.intent), state:'created', acknowledged:true};
  return {A, B, f, api, record, receipt};
}

test('U41 P1 · an OpenCode launch adoption begun before a choice stays discarded after its withdrawal', async t => {
  const {A, B, f, api, record, receipt} = await u41OpenCodeLaunchFixture(t);
  const held = f.hold(request => request.path === '/api/opencode/receipt' &&
    request.query.operationId === record.operationId);
  const adoption = f.api.adoptOpenCodeLaunch();
  await held.entered;
  assert.equal(f.intent(B, 2), true);
  assert.equal(f.intent(null, 2), true);
  const before = u41TargetSnapshot(f);
  assert.equal(before.authority, null);
  held.release(U41.response(receipt));
  await adoption;
  const after = u41TargetSnapshot(f);
  await f.api.adoptOpenCodeLaunch();
  const afterPoll = u41TargetSnapshot(f), settled = api.entries('launch')[0];
  const browses = f.messages.map(message => message.data)
    .filter(message => message.type === 'browse-opencode' && message.sessionId === A.sessionId);
  t.diagnostic(JSON.stringify({before, after, afterPoll, browses, launch:U41.copy(settled)}));
  assert.deepEqual(after, before,
    'The older launch receipt must not restore authority or replace the failed newer choice');
  assert.deepEqual(afterPoll, before, 'A later poll must not adopt the discarded launch');
  assert.deepEqual(browses, []);
  assert.equal(settled.adopted, true);
  assert.equal(typeof settled.notSelected, 'string');
  assert.ok(settled.notSelected.trim());
});

// One-shot inert route answers let the real opening Send prepare and execute its own journal.
// The existing fixture records both requests; no Send, validation or adoption body is replaced.
function u41OpeningSendReplies(f) {
  const prepared = new Map();
  const intent = f.hold(request => request.path === '/api/opencode/intent');
  intent.entered.then(request => {
    const body = request.body;
    const data = {schemaVersion:1, backend:'opencode', operationId:body.operationId,
      kind:body.kind, intent:U41.copy(body), nativeId:'msg_' + 'a'.repeat(12) + 'X'.repeat(14),
      state:'prepared', acknowledged:false};
    prepared.set(body.operationId, data);
    intent.release(U41.response(data));
  });
  const send = f.hold(request => request.path === '/api/opencode/send');
  send.entered.then(request => {
    send.release(U41.response({...prepared.get(request.body.operationId),
      state:'delivered', acknowledged:true}));
  });
  return prepared;
}

test('U41 P1 · an OpenCode launch opening never reaches A after a newer choice', async t => {
  const opening = '  Saved launch opening 雪\nAn exact second paragraph Ω.  ';
  const {A, B, f, api, record, receipt} = await u41OpenCodeLaunchFixture(t, opening);
  const words = f.box.value, prepared = u41OpeningSendReplies(f);
  const held = f.hold(request => request.path === '/api/opencode/receipt' &&
    request.query.operationId === record.operationId);
  const adoption = f.api.adoptOpenCodeLaunch();
  await held.entered;
  assert.equal(f.intent(B, 2), true);
  assert.equal(f.intent(null, 2), true);
  const before = u41TargetSnapshot(f);
  held.release(U41.response(receipt));
  await adoption;
  await U41.drain();
  await f.api.adoptOpenCodeLaunch();
  await U41.drain();
  const sentToA = f.requests.filter(request => request.path === '/api/opencode/send')
    .map(request => prepared.get(request.body.operationId)?.intent)
    .filter(intent => intent?.target.sessionId === A.sessionId && intent.original === opening);
  const after = u41TargetSnapshot(f), settled = api.entries('launch')[0];
  const returnedOpening = f.el('claude-new-sub-text').value;
  t.diagnostic(JSON.stringify({before, after, sentToA, returnedOpening, launch:U41.copy(settled)}));
  assert.deepEqual(sentToA, [], 'The older launch opening must never be sent to A after B’s choice');
  assert.equal(returnedOpening, opening, 'The existing openingNotSent path hands back every opening byte');
  assert.equal(f.box.value, words, 'Returning the opening never overwrites the main draft');
  assert.equal(after.authority, null);
  assert.equal(after.revision, before.revision);
  assert.equal(after.nativeStatus, before.nativeStatus);
  assert.equal(settled.adopted, true);
  assert.equal(typeof settled.notSelected, 'string');
  assert.ok(settled.notSelected.trim());
});

// T44 observes launch settlement and a standing own-Manager choice through the real journal.
const u41PublishedState = f => {
  const {authority, revision, words} = u41TargetSnapshot(f);
  return {authority, revision, words};
};

test('U41 P1 · an OpenCode launch is settled while a newer choice of another Manager is still pending', async t => {
  const {A, B, f, api, record, receipt} = await u41OpenCodeLaunchFixture(t);
  const held = f.hold(request => request.path === '/api/opencode/receipt' &&
    request.query.operationId === record.operationId);
  const adoption = f.api.adoptOpenCodeLaunch();
  await held.entered;
  assert.equal(f.intent(B, 2), true);
  const before = u41PublishedState(f);
  held.release(U41.response(receipt));
  await adoption;
  const whilePending = u41PublishedState(f), settledWhilePending = U41.copy(api.entries('launch')[0]);
  assert.equal(f.intent(null, 2), true);
  await f.api.adoptOpenCodeLaunch();
  const afterPoll = u41PublishedState(f), settled = api.entries('launch')[0];
  const browses = f.messages.map(message => message.data)
    .filter(message => message.type === 'browse-opencode' && message.sessionId === A.sessionId);
  t.diagnostic(JSON.stringify({before, whilePending, settledWhilePending, afterPoll,
    browses, settled:U41.copy(settled)}));
  assert.deepEqual(whilePending, before);
  assert.equal(settledWhilePending.adopted, true, 'The older launch is settled while B is still pending');
  assert.equal(typeof settledWhilePending.notSelected, 'string');
  assert.ok(settledWhilePending.notSelected.trim());
  assert.deepEqual(afterPoll, before, 'The next adoption attempt cannot revive the older launch');
  assert.deepEqual(browses, []);
  assert.equal(settled.adopted, true);
  assert.equal(typeof settled.notSelected, 'string');
  assert.ok(settled.notSelected.trim());
});

test('U41 P1 · a choice of the launched Manager itself does not stop its OpenCode adoption', async t => {
  const {A, f, api, record, receipt} = await u41OpenCodeLaunchFixture(t);
  const before = u41PublishedState(f);
  const held = f.hold(request => request.path === '/api/opencode/receipt' &&
    request.query.operationId === record.operationId);
  const adoption = f.api.adoptOpenCodeLaunch();
  await held.entered;
  assert.equal(f.intent(A, 2), true);
  held.release(U41.response(receipt));
  await adoption;
  const after = u41PublishedState(f), settled = api.entries('launch')[0];
  assert.deepEqual(after.authority, U41.intentOf(A));
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.words, before.words);
  assert.equal(settled.adopted, true);
  assert.ok(f.messages.some(message => message.data.type === 'browse-opencode' && message.data.sessionId === A.sessionId));
});

// T45 keeps the opening read and restored journal in the existing editor fixture.
const u45AnswerOnce = (f, predicate, answer) => {
  const held = f.hold(predicate);
  held.entered.then(request => held.release(U41.response(
    typeof answer === 'function' ? answer(request) : answer)));
  return held;
};
async function u45OpenCodeOpeningFixture(t) {
  const L = {...u41OpenCodeTarget(), sessionId:'ses_' + 'a'.repeat(12) + 'X'.repeat(14)};
  const B = U41.manager('B', 411), f = U41.editor(t, {records:[L, B]});
  f.storage.set(f.api.K.backend, 'claude');
  await f.api.initializeTargetState();
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/manager-order.js'), 'utf8'), f.ctx);
  f.box.value = '  The main draft stays with the newer Manager 雪.  ';
  f.el('manager-new-runtime').value = 'opencode';
  f.el('claude-new-name').value = L.title;
  f.el('claude-new-opening').checked = true;
  f.el('opencode-new-model').value = 'openai/fixture-model';
  f.el('opencode-new-agent').value = 'manager';
  const openingRead = f.hold(request => request.path === '/api/claude/first-messages');
  let intent;
  u45AnswerOnce(f, request => request.path === '/api/opencode/intent' &&
    request.body.kind === 'launch', request => {
    intent = U41.copy(request.body);
    return {schemaVersion:1, backend:'opencode', operationId:intent.operationId,
      kind:'launch', nativeId:L.sessionId, intent, state:'prepared', acknowledged:false};
  });
  u45AnswerOnce(f, request => request.path === '/api/opencode/launch-manager', request => ({
    schemaVersion:1, backend:'opencode', operationId:request.body.operationId,
    kind:'launch', nativeId:L.sessionId, intent, state:'created', acknowledged:true,
  }));
  const launching = f.api.launchNewManager();
  await openingRead.entered;
  return {L, B, f, openingRead, launching};
}
function u45RestoredOpenCodeFixture(t) {
  const L = {backend:'opencode', sessionId:'ses_' + 'b'.repeat(12) + 'Q'.repeat(14),
    witness:'b'.repeat(64), title:'Manager-Session-409'};
  const B = U41.manager('B', 411), C = U41.manager('C', 412);
  const f = U41.editor(t, {records:[L, B, C]});
  const earlierSelection = JSON.stringify({backend:'claude', target:C, selection:'an-earlier-page'});
  f.storage.set(f.api.K.backend, 'claude');
  f.storage.set(f.api.K.claudeTarget, JSON.stringify(C));
  f.storage.set(f.api.K.managerTarget, earlierSelection);
  const api = f.api.openCodeManagerApi(), operationId = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
  api.save({
    operationId, kind:'launch', nativeId:L.sessionId, phase:'observed', createdAt:Date.now(),
    launchSelection:earlierSelection, launchRevision:0, launchPage:'an-earlier-page',
    intent:{schemaVersion:1, backend:'opencode', operationId, kind:'launch',
      name:L.title, agent:'manager', model:{providerID:'openai', id:'fixture-model'}},
    receipt:{schemaVersion:1, backend:'opencode', operationId, kind:'launch',
      nativeId:L.sessionId, intentRef:operationId, state:'created', acknowledged:true},
  });
  f.box.value = '  These words stay with the Manager Dan chose 雪.  ';
  const savedTarget = f.hold(request => request.path === '/api/claude/target' &&
    request.query.targetRef === C.targetRef);
  const initializing = f.api.initializeTargetState();
  return {L, B, C, f, api, savedTarget, initializing};
}

test('U41 P1 · an OpenCode launch begun before a choice stays unselected after its opening read', async t => {
  for (const settlement of ['published', 'withdrawn']) {
    await t.test('U41 P1 · OpenCode opening read with B ' + settlement, async child => {
      const {L, B, f, openingRead, launching} = await u45OpenCodeOpeningFixture(child);
      assert.equal(f.intent(B, 2), true);
      if (settlement === 'published') await f.receive(f.targetMessage(B));
      else assert.equal(f.intent(null, 2), true);
      const before = u41PublishedState(f);
      assert.deepEqual(before.authority, settlement === 'published' ? U41.intentOf(B) : null);
      openingRead.release(U41.response({schemaVersion:1, backend:'claude', manager:'', subSession:''}));
      await launching;
      await U41.drain();
      await f.api.adoptOpenCodeLaunch();
      const after = u41PublishedState(f), settled = f.api.openCodeManagerApi().entries('launch')[0];
      const browses = f.messages.map(message => message.data)
        .filter(message => message.type === 'browse-opencode' && message.sessionId === L.sessionId);
      child.diagnostic(JSON.stringify({settlement, before, after, browses, launch:U41.copy(settled)}));
      assert.deepEqual(after, before, 'The launch cannot renew its ownership after the opening read');
      assert.deepEqual(browses, []);
      assert.equal(settled.adopted, true);
      assert.equal(typeof settled.notSelected, 'string');
      assert.ok(settled.notSelected.trim());
    });
  }
});

test('U41 P1 · startup fences a restored OpenCode launch record from before any choice', async t => {
  for (const settlement of ['withdrawn', 'published']) {
    await t.test('U41 P1 · restored OpenCode record after B ' + settlement, async child => {
      const {L, B, C, f, api, savedTarget, initializing} = u45RestoredOpenCodeFixture(child);
      await savedTarget.entered;
      assert.equal(f.intent(B, 2), true);
      if (settlement === 'withdrawn') assert.equal(f.intent(null, 2), true);
      else await f.receive(f.targetMessage(B));
      const before = u41PublishedState(f);
      assert.deepEqual(before.authority, settlement === 'withdrawn' ? null : U41.intentOf(B));
      savedTarget.release();
      await initializing;
      const afterInitialization = u41PublishedState(f);
      await f.api.adoptOpenCodeLaunch();
      const afterAdoption = u41PublishedState(f), settled = api.entries('launch')[0];
      const browses = f.messages.map(message => message.data).filter(message =>
        message.type === 'browse-opencode' && message.sessionId === L.sessionId ||
        message.type === 'browse-session' && message.uuid === C.uuid);
      child.diagnostic(JSON.stringify({settlement, before, afterInitialization,
        afterAdoption, browses, launch:U41.copy(settled)}));
      assert.deepEqual(afterInitialization, before);
      assert.deepEqual(afterAdoption, before, 'The restored record cannot gain a new origin after startup awaits');
      assert.deepEqual(browses, []);
      assert.equal(settled.adopted, true);
      assert.equal(typeof settled.notSelected, 'string');
      assert.ok(settled.notSelected.trim());
    });
  }
});

test('U41 P1 · a restored OpenCode launch is still adopted after a startup choice of its own Manager', async t => {
  const {L, f, api, savedTarget, initializing} = u45RestoredOpenCodeFixture(t);
  const before = u41PublishedState(f);
  await savedTarget.entered;
  assert.equal(f.intent(L, 2), true);
  savedTarget.release();
  await initializing;
  await f.api.adoptOpenCodeLaunch();
  const after = u41PublishedState(f), settled = api.entries('launch')[0];
  assert.deepEqual(after.authority, U41.intentOf(L));
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.words, before.words);
  assert.equal(settled.adopted, true);
  assert.equal(f.messages.filter(message => message.data.type === 'browse-opencode' &&
    message.data.sessionId === L.sessionId).length, 1);
});

test('U41 P1 · an uninterrupted startup still adopts a restored OpenCode launch', async t => {
  const {L, f, api, savedTarget, initializing} = u45RestoredOpenCodeFixture(t);
  const before = u41PublishedState(f);
  await savedTarget.entered;
  savedTarget.release();
  await initializing;
  await f.api.adoptOpenCodeLaunch();
  const after = u41PublishedState(f), settled = api.entries('launch')[0];
  assert.deepEqual(after.authority, U41.intentOf(L));
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.words, before.words);
  assert.equal(settled.adopted, true);
  assert.equal(f.messages.filter(message => message.data.type === 'browse-opencode' &&
    message.data.sessionId === L.sessionId).length, 1);
});

test('U41 P1 · an OpenCode launch begun during startup keeps its own fence', async t => {
  for (const settlement of ['withdrawn', 'published']) {
    await t.test('U41 P1 · OpenCode launch during startup after B ' + settlement, async child => {
      const A = U41.manager('A', 410), B = U41.manager('B', 411);
      const C = {backend:'opencode', sessionId:'ses_' + 'c'.repeat(12) + 'Y'.repeat(14),
        witness:'c'.repeat(64), title:'Manager-Session-413'};
      const f = U41.editor(child, {records:[A, B, C]});
      f.storage.set(f.api.K.backend, 'claude');
      f.storage.set(f.api.K.claudeTarget, JSON.stringify(A));
      f.box.value = '  Keep this unrelated startup draft 雪.  ';
      const saved = f.hold(request => request.path === '/api/claude/target' &&
        request.query.targetRef === A.targetRef);
      const initializing = f.api.initializeTargetState();
      await saved.entered;
      assert.equal(f.intent(B, 2), true);
      if (settlement === 'published') await f.receive(f.targetMessage(B));
      else assert.equal(f.intent(null, 2), true);
      const before = u41PublishedState(f);
      f.el('manager-new-runtime').value = 'opencode';
      f.el('opencode-new-model').value = 'openai/fixture-model';
      f.el('opencode-new-agent').value = 'manager';
      let intent;
      u45AnswerOnce(f, request => request.path === '/api/opencode/intent' &&
        request.body.kind === 'launch', request => {
        intent = U41.copy(request.body);
        return {schemaVersion:1, backend:'opencode', operationId:intent.operationId,
          kind:'launch', nativeId:C.sessionId, intent, state:'prepared', acknowledged:false};
      });
      u45AnswerOnce(f, request => request.path === '/api/opencode/launch-manager', request => ({
        schemaVersion:1, backend:'opencode', operationId:request.body.operationId,
        kind:'launch', nativeId:C.sessionId, intent, state:'created', acknowledged:true,
      }));
      await f.api.launchNewManager({name:C.title, opening:''});
      await U41.drain();
      saved.release();
      await initializing;
      await f.api.adoptOpenCodeLaunch();
      const after = u41PublishedState(f), record = f.api.openCodeManagerApi().entries('launch')[0];
      const browses = f.messages.map(message => message.data)
        .filter(message => message.type === 'browse-opencode' && message.sessionId === C.sessionId);
      child.diagnostic(JSON.stringify({settlement, before, after, browses, launch:U41.copy(record)}));
      assert.deepEqual(after.authority, U41.intentOf(C));
      assert.equal(after.revision, before.revision + 1);
      assert.equal(after.words, before.words);
      assert.equal(record.adopted, true);
      assert.ok(!record.notSelected);
      assert.equal(browses.length, 1);
    });
  }
});

// T47 drives startup and Refine failure continuations across a real New Manager launch.
// The existing editor, journal, observer and Send owners run unchanged; only route replies wait.
const u47Words = '  Send these exact words to the Manager I just launched 雪.\nKeep this second paragraph Ω.  ';
const u47Browses = f => f.messages.map(message => message.data).filter(message =>
  message.type === 'browse-session' || message.type === 'browse-opencode');
function u47LaunchWorld(t, backend = 'opencode') {
  const A = U41.manager('A', 410);
  const C = backend === 'claude' ? U41.manager('C', 413) : {
    backend:'opencode', sessionId:'ses_' + 'c'.repeat(12) + 'Y'.repeat(14),
    witness:'c'.repeat(64), title:'Manager-Session-413',
  };
  const f = U41.editor(t, {records:[A, C]});
  f.storage.set(f.api.K.backend, 'claude');
  f.storage.set(f.api.K.claudeTarget, JSON.stringify(A));
  f.box.value = u47Words; f.api.saveDraft();
  return {A, C, f};
}
async function u47StartupFailure(t, backend = 'opencode') {
  const world = u47LaunchWorld(t, backend), {A, f} = world;
  const saved = f.hold(request => request.path === '/api/claude/target' &&
    request.query.targetRef === A.targetRef);
  const inventory = f.hold(request => request.path === '/api/claude/sessions');
  const initializing = f.api.initializeTargetState();
  await saved.entered;
  saved.reject(new TypeError('The saved target validation failed on the network'));
  await inventory.entered;
  return {...world, inventory, initializing};
}
async function u47LaunchOpenCode(f, C) {
  f.el('manager-new-runtime').value = 'opencode';
  f.el('opencode-new-model').value = 'openai/fixture-model';
  f.el('opencode-new-agent').value = 'manager';
  let intent;
  u45AnswerOnce(f, request => request.path === '/api/opencode/intent' &&
    request.body.kind === 'launch', request => {
    intent = U41.copy(request.body);
    return {schemaVersion:1, backend:'opencode', operationId:intent.operationId,
      kind:'launch', nativeId:C.sessionId, intent, state:'prepared', acknowledged:false};
  });
  u45AnswerOnce(f, request => request.path === '/api/opencode/launch-manager', request => ({
    schemaVersion:1, backend:'opencode', operationId:request.body.operationId,
    kind:'launch', nativeId:C.sessionId, intent, state:'created', acknowledged:true,
  }));
  assert.equal(await f.api.launchNewManager({name:C.title, opening:''}), true);
  await U41.drain();
}
async function u47SendToOpenCode(t, f, C) {
  const prepared = u41OpeningSendReplies(f);
  await f.api.send();
  const sends = f.requests.filter(request =>
    request.path === '/api/opencode/send' || request.path === '/api/claude/send');
  const intents = f.requests.filter(request => request.path === '/api/opencode/intent' &&
    request.body.kind === 'send');
  t.diagnostic(JSON.stringify({sends, sendIntents:intents.map(request => request.body)}));
  assert.deepEqual(sends.map(request => ({path:request.path, method:request.method})),
    [{path:'/api/opencode/send', method:'POST'}],
    'The ordinary Send must use the launched Manager’s OpenCode journal, never saved Claude A');
  assert.equal(intents.length, 1, 'The exact words are prepared once for the ordinary Send');
  assert.deepEqual(intents[0].body.target, {
    backend:'opencode', sessionId:C.sessionId, witness:C.witness,
  });
  assert.equal(intents[0].body.original, u47Words);
  assert.equal(intents[0].body.submitted, u47Words.trim());
  assert.equal(sends[0].body.operationId, intents[0].body.operationId);
  assert.equal(prepared.get(sends[0].body.operationId).intent.original, u47Words);
}

test("U41 P1 · a startup failure's recovery never replaces a Manager launched meanwhile", async t => {
  const {C, f, inventory, initializing} = await u47StartupFailure(t);
  await u47LaunchOpenCode(f, C);
  const selected = u41PublishedState(f), browses = u47Browses(f);
  assert.deepEqual(selected, {authority:U41.intentOf(C), revision:1, words:u47Words});
  assert.deepEqual(browses, [{schemaVersion:1, type:'browse-opencode', sessionId:C.sessionId}]);
  inventory.release();
  await initializing;
  await U41.drain();
  const after = u41PublishedState(f);
  t.diagnostic(JSON.stringify({selected, after, browses:u47Browses(f),
    status:f.el('status').textContent}));
  assert.deepEqual(after, selected,
    'Finishing the older startup failure must leave C selected at its published revision');
  assert.deepEqual(u47Browses(f), browses, 'Recovery neither browses A nor publishes another browse');
});

test('U41 P1 · a Send after a startup failure reaches the Manager launched meanwhile', async t => {
  const {C, f, inventory, initializing} = await u47StartupFailure(t);
  await u47LaunchOpenCode(f, C);
  assert.deepEqual(u41PublishedState(f), {authority:U41.intentOf(C), revision:1, words:u47Words});
  assert.deepEqual(u47Browses(f), [{schemaVersion:1, type:'browse-opencode', sessionId:C.sessionId}]);
  inventory.release();
  await initializing;
  await U41.drain();
  t.diagnostic(JSON.stringify({beforeSend:u41PublishedState(f), status:f.el('status').textContent}));
  assert.equal(f.box.value, u47Words, 'Startup keeps the full draft for the next deliberate Send');
  await u47SendToOpenCode(t, f, C);
});

test('U41 P1 · startup failure finished before launch keeps the new Manager selected', async t => {
  const {C, f, inventory, initializing} = await u47StartupFailure(t);
  inventory.release();
  await initializing;
  const beforeLaunch = u41PublishedState(f);
  await u47LaunchOpenCode(f, C);
  const selected = u41PublishedState(f);
  t.diagnostic(JSON.stringify({beforeLaunch, selected, browses:u47Browses(f)}));
  assert.deepEqual(selected, {
    authority:U41.intentOf(C), revision:beforeLaunch.revision + 1, words:u47Words,
  });
  assert.deepEqual(u47Browses(f), [{schemaVersion:1, type:'browse-opencode', sessionId:C.sessionId}]);
  await u47SendToOpenCode(t, f, C);
});

test('U41 P1 · startup failure recovery keeps a Claude Manager launched meanwhile', async t => {
  const {C, f, inventory, initializing} = await u47StartupFailure(t, 'claude');
  f.el('manager-new-runtime').value = 'claude';
  const reply = f.hold(request => request.path === '/api/claude/launch-manager');
  const launching = f.api.launchNewManager({name:C.title, opening:''});
  const request = await reply.entered;
  C.uuid = request.body.nativeUuid; C.executionId = 'cc-' + C.uuid; f.register(C);
  // Exact session replies avoid the generic actor's undefined-id fallback to saved A.
  for (let i = 0; i < 3; i++) u45AnswerOnce(f, request =>
    request.path === '/api/claude/target' && request.query.sessionRef === C.sessionRef,
  () => U41.authority(C));
  reply.release(U41.response({...C, hostStarted:false}));
  assert.equal(await launching, true);
  await U41.drain();
  const selected = u41PublishedState(f);
  assert.deepEqual(selected, {authority:U41.intentOf(C), revision:1, words:u47Words});
  assert.deepEqual(u47Browses(f), [{schemaVersion:1, type:'browse-session', uuid:C.uuid}]);
  inventory.release();
  await initializing;
  await U41.drain();
  const after = u41PublishedState(f);
  t.diagnostic(JSON.stringify({selected, after, browses:u47Browses(f)}));
  assert.deepEqual(after.authority, U41.intentOf(C));
  assert.equal(after.words, u47Words);
  assert.deepEqual(u47Browses(f), [{schemaVersion:1, type:'browse-session', uuid:C.uuid}]);
  // Same-Manager revalidation may advance the revision; only the retained destination is this control's oracle.
  await f.api.send();
  const sends = f.requests.filter(request =>
    request.path === '/api/claude/send' || request.path === '/api/opencode/send');
  assert.equal(sends.length, 1);
  assert.equal(sends[0].path, '/api/claude/send');
  assert.equal(sends[0].method, 'POST');
  assert.equal(sends[0].body.targetRef, C.targetRef);
  assert.equal(sends[0].body.executionId, C.executionId);
  assert.equal(sends[0].body.original, u47Words);
  assert.equal(sends[0].body.submitted, u47Words.trim());
});

test('U41 P1 · a target-loss recovery never replaces a Manager launched meanwhile', async t => {
  const {A, C, f} = u47LaunchWorld(t);
  await f.api.initializeTargetState();
  assert.deepEqual(u41PublishedState(f).authority, U41.intentOf(A));
  const context = f.hold(request => request.path === '/api/claude/context' &&
    request.query.targetRef === A.targetRef);
  const inventory = f.hold(request => request.path === '/api/claude/sessions');
  const refining = f.api.refine();
  await context.entered;
  context.release(U41.response({schemaVersion:1, backend:'claude', status:'stale',
    error:'The Manager handle expired after a server restart'}, 409));
  await inventory.entered;
  assert.equal(await refining, 'failed');
  assert.equal(f.box.value, u47Words);
  await u47LaunchOpenCode(f, C);
  const selected = u41PublishedState(f), browses = u47Browses(f);
  assert.deepEqual(selected, {authority:U41.intentOf(C), revision:1, words:u47Words});
  assert.deepEqual(browses, [{schemaVersion:1, type:'browse-opencode', sessionId:C.sessionId}]);
  inventory.release();
  await U41.drain(); // Drain the real Refine failure's fire-and-forget recovery, not a product timer.
  const after = u41PublishedState(f);
  t.diagnostic(JSON.stringify({selected, after, browses:u47Browses(f),
    status:f.el('status').textContent}));
  assert.deepEqual(after, selected,
    'The Refine target-loss continuation cannot replace the Manager launched after that loss');
  assert.deepEqual(u47Browses(f), browses);
});

// P3.1: the editor's one start-up presence answers a hello that was posted before any editor listened.
test('U41 P3 · cold_editor_answers_early_hello',async()=>{
  const f=fixture({programs:[managerRow(SID)],managers:{[SID]:{page:()=>openCodePage(SID),reply:()=>managerState(SID)}}});
  await f.api.openOpenCode(SID);await f.flush();
  const hello=helloOf(f);assert.ok(hello,'the frame asks its parent before any editor is listening');
  assert.equal(f.messages.filter(m=>m.type==='presence').length,0,'the early hello is lost: no editor answered it');
  const {editor}=ocEditor({managers:{[SID]:managerState(SID)}});
  const broadcast=[];
  editor.ctx.BroadcastChannel=class {postMessage(message){broadcast.push(clone(message));}};
  const wired=wireEditorFrame(f,editor);
  const startupRevision=editor.api.state.targetRevision;
  const initializing=editor.api.initializeTargetState();
  assert.deepEqual(wired.toFrame[0],{schemaVersion:1,type:'presence',clientId:null,requestId:null,editorId:editor.api.state.editorId,targetRevision:startupRevision},'the editor’s start-up presence answers the lost hello before awaiting validation');
  assert.equal(wired.targetOrigins[0],f.origin,'The startup presence uses the exact parent origin');
  await initializing;
  await f.flush();await wired.drain();
  assert.equal(f.api.state.targetAction,null,'the cold editor’s own presence completes the handshake');
  assert.equal(editor.api.state.ocManagerTarget.sessionId,SID);
  assert.deepEqual(broadcast,[],'The startup presence is never posted on BroadcastChannel');
  assert.match(f.el('target-status').textContent,/Ready: sending directly to OpenCode Manager/);
});
// P3.2 (preserved): BroadcastChannel presences are discovery only; they never set the action's editor and
// never post a target, whatever they claim.
test('U41 P3 · bc_presence_never_authority',async()=>{
  const f=fixture({programs:[managerRow(SID)],managers:{[SID]:{page:()=>openCodePage(SID),reply:()=>managerState(SID)}}});
  await f.api.openOpenCode(SID);await f.flush();
  const action=f.api.state.targetAction,hello=helloOf(f);assert.ok(action&&hello);
  const bc=(editorId,revision)=>f.api.targetMessage({data:{schemaVersion:1,type:'presence',clientId:hello.clientId,requestId:hello.requestId,editorId,targetRevision:revision}});
  bc('other-tab',2);bc('another-tab',3);
  f.api.targetMessage({data:{schemaVersion:1,type:'presence',clientId:null,requestId:null,
    editorId:'another-startup-tab',targetRevision:4}});
  assert.equal(action.editorId,null,'BroadcastChannel discovery never grants target authority');
  assert.equal(action.sent,false);
  assert.ok(action.editors.has('other-tab')&&action.editors.has('another-tab'),'both tabs are discovered');
  assert.equal(f.api.state.targetAction,action,'the action keeps waiting for the actual parent editor');
  assert.equal(f.messages.filter(m=>m.type==='target').length,0,'no discovered tab receives a target');
});
// P3.3: the first direct presence is the whole discovery; the retained 13 s ACK timer and the pending ACK
// remain the only bounds on the action.
test('U41 P3 · target goes on the first direct presence with no discovery wait',async()=>{
  const f=fixture({programs:[managerRow(SID)],managers:{[SID]:{page:()=>openCodePage(SID),reply:()=>managerState(SID)}}});
  await f.api.openOpenCode(SID);await f.flush();
  const hello=helloOf(f),presence={schemaVersion:1,type:'presence',clientId:hello.clientId,
    requestId:hello.requestId,editorId:'parent-editor',targetRevision:7};
  for(const event of [
    {data:presence,source:{},origin:f.origin},
    {data:presence,source:f.parent,origin:'http://wrong-origin'},
    ...[{schemaVersion:2},{clientId:'another-client'},{requestId:'another-request'},
      {editorId:17},{editorId:'x'.repeat(129)},{targetRevision:1.5}].map(change=>f.direct({...presence,...change})),
  ]) {
    f.api.targetMessage(event);
    assert.equal(f.messages.filter(m=>m.type==='target').length,0,'A malformed or non-parent presence cannot post a target');
  }
  applyPresence(f,hello,'parent-editor',7);
  const target=f.messages.filter(m=>m.type==='target').at(-1);
  assert.ok(target,'the first direct presence posts the target at once');
  assert.deepEqual(Object.keys(target).sort(),['actionId','actionRevision','automatic','backend','clientId','editorId','schemaVersion','sessionId','targetRevision','type'].sort());
  assert.equal(target.backend,'opencode');assert.equal(target.sessionId,SID);assert.equal(target.automatic,true);
  assert.equal(target.editorId,'parent-editor');assert.equal(target.targetRevision,7);assert.equal(target.targetRef,undefined);
  assert.equal(f.timerDelays.get(f.api.state.targetAction.timer),13000,'The existing ACK observation timer remains exactly 13 seconds');
  const count=f.messages.filter(m=>m.type==='target').length;
  applyPresence(f,hello,'parent-editor',8);
  assert.equal(f.messages.filter(m=>m.type==='target').length,count,'a later presence never posts a second target');
  // The retained 13 s ACK timer is the action's own bound: an unanswered action ends, never reselecting.
  f.fire(f.api.state.targetAction.timer);
  assert.match(f.el('target-status').textContent,/Target ACK timed out/);
  assert.equal(f.api.state.targetAction,null);
  // A wrong ACK changes nothing; the retained pending ACK stops the timer and keeps the action for its final ACK.
  f.api.useTarget(undefined,true);
  const manual=f.api.state.targetAction,manualHello=helloOf(f);
  applyPresence(f,manualHello,'parent-editor',9);
  const posted=f.messages.filter(m=>m.type==='target').at(-1);assert.ok(posted);
  const ack=fields=>f.api.targetMessage(f.direct({schemaVersion:1,type:'ack',clientId:posted.clientId,editorId:posted.editorId,actionId:posted.actionId,actionRevision:posted.actionRevision,...fields}));
  for(const fields of [{schemaVersion:2},{clientId:'another-client'},{editorId:'another-editor'},
    {actionId:'not-this-action'},{actionRevision:posted.actionRevision-1},{applied:'true'}]) {
    ack({applied:false,reason:'Wrong ACK must not settle the current action',pending:true,...fields});
    assert.equal(f.api.state.targetAction,manual,'An ACK must name the exact current action');
  }
  const validAck={schemaVersion:1,type:'ack',clientId:posted.clientId,editorId:posted.editorId,
    actionId:posted.actionId,actionRevision:posted.actionRevision,applied:true};
  for(const event of [{data:validAck},{data:validAck,source:{},origin:f.origin},
    {data:validAck,source:f.parent,origin:'http://wrong-origin'}]) {
    f.api.targetMessage(event);assert.equal(f.api.state.targetAction,manual,'Only the exact same-origin parent may ACK');
  }
  ack({applied:false,reason:'Connecting · checking the selected Manager again',pending:true});
  assert.equal(f.api.state.targetAction,manual,'a pending ACK leaves the action waiting for its final ACK');
  assert.match(f.el('target-status').textContent,/Connecting · checking the selected Manager again/);
  ack({applied:true,reason:'Ready: sending directly to OpenCode Manager Manager-Session-216'});
  assert.equal(f.api.state.targetAction,null);
  assert.match(f.el('target-status').textContent,/^Ready: sending directly to OpenCode Manager/);
});
// P4.1: the click itself calls the real parent bridge, while the frame's real full-id validation GET is held.
test('U41 P4 · an OpenCode Manager choice reaches the bridge before the frame validation await',async()=>{
  const hold=deferred();let holdSettled=false;hold.promise.then(()=>holdSettled=true,()=>holdSettled=true);
  const f=fixture({programs:[managerRow(SID)],managers:{[SID]:{page:()=>openCodePage(SID),reply:()=>hold.promise}}});
  await f.api.ocList();unfoldSections(f);
  const {editor}=ocEditor({managers:{[SID]:managerState(SID)}});
  const wired=wireEditorFrame(f,editor);
  await editor.api.initializeTargetState();
  clickManager(f,'Manager-Session-216');
  const calls=[...wired.calls],pendingAtClick=editor.api.state.pendingTarget&&{...editor.api.state.pendingTarget};
  const getIssued=f.requests.some(r=>r.url==='/api/opencode/manager?id='+SID),heldOpen=!holdSettled;
  hold.resolve(managerState(SID));
  await f.flush();await wired.drain();
  assert.equal(calls.length,1,'the click task calls the real parent bridge exactly once');
  assert.equal(calls[0].selectionRevision,1);
  assert.deepEqual(calls[0].target,{backend:'opencode',sessionId:SID});
  assert.equal(typeof calls[0].clientId,'string');assert.ok(calls[0].clientId.length>0&&calls[0].clientId.length<=128);
  assert.ok(getIssued&&heldOpen,'the bridge ran before the real full-id validation GET answered');
  assert.deepEqual(clone(pendingAtClick),{clientId:calls[0].clientId,selectionRevision:1,target:{backend:'opencode',sessionId:SID},failed:null,retry:null});
  assert.equal(editor.api.state.ocManagerTarget.sessionId,SID,'the held validation then completes the established handshake');
  assert.equal(f.api.state.targetAction,null);
});
// P4.2: a choice whose frame validation finds no Manager (and a changed-witness reselect) is withdrawn
// through the bridge; a stale withdrawal never clears a newer choice.
test('U41 P4 · an OpenCode choice whose frame validation finds no Manager is withdrawn',async()=>{
  const C='ses_managergoneC03',D='ses_managerkeptD04';let witness=WITNESS;
  const f=fixture({programs:[managerRow(C,{title:'Manager-Session-208'}),managerRow(D,{title:'Manager-Session-209'})],managers:{
    [C]:{page:()=>openCodePage(C),reply:null},
    [D]:{page:()=>openCodePage(D),reply:()=>managerState(D,{witness})}}});
  await f.api.ocList();unfoldSections(f);
  const {editor}=ocEditor({managers:{[C]:managerState(C),[D]:managerState(D)}});
  const wired=wireEditorFrame(f,editor);
  await editor.api.initializeTargetState();
  const intent=fields=>{assert.equal(typeof editor.ctx.opcTargetIntent,'function','the editor provides the bridge');return editor.ctx.opcTargetIntent(fields);};
  // C's frame validation answers 409: the current choice is withdrawn through the same real bridge.
  clickManager(f,'Manager-Session-208');await f.flush();await wired.drain();
  assert.equal(wired.calls.length,2,'one choice, then its withdrawal');
  assert.deepEqual(wired.calls[0].target,{backend:'opencode',sessionId:C});
  assert.equal(wired.calls[1].target,null);
  assert.equal(wired.calls[1].selectionRevision,wired.calls[0].selectionRevision);
  assert.equal(editor.api.state.pendingTarget,null);
  assert.equal(editor.api.state.nativeTargetStatus,'Target not applied: the selected Manager did not validate');
  assert.equal(editor.api.state.ocManagerTarget,null);
  // D becomes the authority; a later changed-witness reselect of it is withdrawn too.
  clickManager(f,'Manager-Session-209');await f.flush();await wired.drain();
  assert.equal(editor.api.state.ocManagerTarget.sessionId,D);
  const before=wired.calls.length;
  witness='b'.repeat(64);
  clickManager(f,'Manager-Session-209');await f.flush();await wired.drain();
  assert.equal(wired.calls.length,before+2,'the changed-witness choice withdraws itself');
  assert.equal(wired.calls.at(-1).target,null);
  assert.equal(editor.api.state.pendingTarget,null);
  // A stale withdrawal for an older press never clears the newer choice.
  const newer=wired.calls.at(-2);
  assert.equal(intent({clientId:newer.clientId,selectionRevision:newer.selectionRevision+1,target:{backend:'opencode',sessionId:D}}),true);
  assert.equal(editor.api.state.pendingTarget.target.sessionId,D);
  assert.equal(intent({clientId:newer.clientId,selectionRevision:newer.selectionRevision,target:null}),false,'a stale withdrawal is refused');
  assert.equal(editor.api.state.pendingTarget.target.sessionId,D);
});
// P4.3: an absent bridge changes nothing; the choice still arrives by presence and the editor records it
// in pendingTarget's E6 slot while its own validation runs.
test('U41 P4 · with no bridge the choice still reaches the editor by presence',async()=>{
  const f=fixture({programs:[managerRow(SID)],managers:{[SID]:{page:()=>openCodePage(SID),reply:()=>managerState(SID)}}});
  await f.api.ocList();unfoldSections(f);
  const {editor,gate}=ocEditor({managers:{[SID]:managerState(SID)}});
  const wired=wireEditorFrame(f,editor,{bridge:false});
  await editor.api.initializeTargetState();
  const held=gate(SID);
  assert.equal('opcTargetIntent' in f.parent,false,'the frame sees no bridge at all');
  clickManager(f,'Manager-Session-216');await f.flush();await tick();
  const pending=editor.api.state.pendingTarget,authority=editor.api.state.ocManagerTarget;
  held.resolve(managerState(SID));
  await f.flush();await wired.drain();
  assert.ok(pending,'the editor records the target’s choice when its target arrives (E6)');
  assert.equal(pending.selectionRevision,null);
  assert.deepEqual(clone(pending.target),{backend:'opencode',sessionId:SID});
  assert.equal(pending.failed,null);
  assert.equal(authority,null,'nothing is authority before the editor’s own validation');
  assert.equal(editor.api.state.ocManagerTarget.sessionId,SID);
  assert.equal(editor.api.state.pendingTarget,null,'publishing clears the E6 slot');
  assert.equal(f.api.state.targetAction,null);
});
// P5.3: a Send pressed while B validates by its real full-id GET waits, then posts once to B through the
// production OpenCode journal; a same-Manager reselect keeps authority and waits the same way.
test('U41 P5 · an OpenCode B validates by GET and the waiting Send goes to B',async()=>{
  const A='ses_managerboundA05',B='ses_managerboundB06';
  const f=fixture({programs:[managerRow(A,{title:'Manager-Session-216',createdAt:1792000000000}),managerRow(B,{title:'Manager-Session-217',createdAt:1792000001000})],managers:{
    [A]:{page:()=>openCodePage(A,{title:'Manager-Session-216'}),reply:()=>managerState(A,{title:'Manager-Session-216'})},
    [B]:{page:()=>openCodePage(B,{title:'Manager-Session-217'}),reply:()=>managerState(B,{title:'Manager-Session-217'})}}});
  await f.api.ocList();unfoldSections(f);
  const {editor,requests,gate}=ocEditor({managers:{[A]:managerState(A,{title:'Manager-Session-216'}),[B]:managerState(B,{title:'Manager-Session-217'})}});
  const wired=wireEditorFrame(f,editor);
  await editor.api.initializeTargetState();
  // Establish A through the real existing validation owner, independently of P3's new timing.
  await editor.api.acceptOpenCodeManager(A);
  clickManager(f,'Manager-Session-216');await f.flush();await wired.drain();
  assert.equal(editor.api.state.ocManagerTarget?.sessionId,A,'A holds the editor’s Send authority');
  // Choosing B retires A at the click; the editor's own full-id B validation is held while the frame's GET answers.
  const heldB=gate(B);
  clickManager(f,'Manager-Session-217');
  editor.box.value='to B, once';
  const sending=editor.api.send();await f.flush();await tick();
  assert.equal(requests.filter(r=>r.url==='/api/opencode/send').length,0,
    'A Send pressed after B is chosen never posts to the previous OpenCode Manager A');
  assert.ok(wired.calls.at(-1),'B records a bridge intent in the click task');
  assert.deepEqual(wired.calls.at(-1).target,{backend:'opencode',sessionId:B});
  assert.ok(editor.api.state.pendingTarget,'the editor holds the pending B choice');
  assert.equal(editor.api.state.pendingTarget.target.sessionId,B);
  assert.equal(editor.api.state.ocManagerTarget,null,'A is retired at the click');
  assert.equal(editor.el('send-btn').disabled,false,'Send stays available while B is pending');
  assert.match(editor.el('status').textContent,/Waiting for the selected Manager to be confirmed/);
  assert.equal(requests.filter(r=>r.url==='/api/opencode/send').length,0,'no Send posts while B is unconfirmed');
  assert.ok(f.requests.some(r=>r.url==='/api/opencode/manager?id='+B),'the frame validates B by its full-id GET');
  heldB.resolve(managerState(B,{title:'Manager-Session-217'}));
  await f.flush();await wired.drain();await sending;await tick();
  const posts=requests.filter(r=>r.url==='/api/opencode/send');
  assert.equal(posts.length,1,'the waiting Send posts exactly once, to B');
  assert.equal(requests.filter(r=>r.url==='/api/opencode/intent').at(-1).body.target.sessionId,B);
  assert.equal(requests.filter(r=>r.url==='/api/opencode/intent').at(-1).body.original,'to B, once');
  assert.equal(editor.api.state.ocManagerTarget.sessionId,B);
  assert.equal(editor.box.value,'','the sent draft cleared');
  // Same-Manager reselect: authority stays, Send stays available, and its revalidation holds the next Send once.
  const heldAgain=gate(B),postsBefore=posts.length;
  clickManager(f,'Manager-Session-217');
  assert.deepEqual(wired.calls.at(-1).target,{backend:'opencode',sessionId:B});
  assert.equal(editor.api.state.ocManagerTarget.sessionId,B,'reselecting the authority’s Manager keeps it');
  await f.flush();await tick();
  assert.equal(editor.api.state.pendingTarget.target.sessionId,B);
  assert.equal(editor.el('send-btn').disabled,false,'Send stays available during the same-Manager revalidation');
  editor.box.value='second words';
  const sending2=editor.api.send();await tick();
  assert.match(editor.el('status').textContent,/Waiting for the selected Manager to be confirmed/);
  assert.equal(requests.filter(r=>r.url==='/api/opencode/send').length,postsBefore,'no second POST before the revalidation answers');
  heldAgain.resolve(managerState(B,{title:'Manager-Session-217'}));
  await f.flush();await wired.drain();await sending2;await tick();
  assert.equal(requests.filter(r=>r.url==='/api/opencode/send').length,postsBefore+1,'the reselected Manager’s Send posts exactly once');
  assert.equal(requests.filter(r=>r.url==='/api/opencode/intent').at(-1).body.target.sessionId,B);
  assert.equal(editor.api.state.ocManagerTarget.sessionId,B);
});

test('U41 P5 · a Send pressed under an OpenCode Manager stops when a Claude B is chosen during the structure wait', async t => {
  const A = u41OpenCodeTarget(), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]}), drafts = U41.withDrafts(f);
  u41OpeningSendReplies(f); // Existing inert journal replies also record any forbidden OpenCode dispatch.
  await f.api.acceptOpenCodeManager(A.sessionId);
  f.storage.set(f.api.K.nativeNoContext, 'true');
  const words = '  These words were sent under the OpenCode Manager’s authority 雪.\nA later Claude choice cannot take them Ω.  '.repeat(5);
  f.box.value = words; f.api.draftChanged();
  const structure = U41.backgroundStructure(f);
  t.after(structure.release);
  structure.start(drafts.activeId()); await structure.entered;
  assert.equal(f.api.state.pendingTarget, null);
  assert.equal(f.api.state.ocManagerTarget?.sessionId, A.sessionId);
  const sending = structure.send();
  await U41.drain();
  assert.equal(structure.gate.pending()?.phase, 'structure');
  assert.equal(f.requests.filter(request => request.method === 'POST').length, 0);
  assert.equal(f.intent(B), true);
  await f.receive(f.targetMessage(B));
  assert.equal(f.api.state.claudeTarget?.targetRef, B.targetRef);
  assert.equal(f.api.state.ocManagerTarget, null);
  structure.release();
  const outcome = await sending;
  const posts = f.requests.filter(request => request.method === 'POST');
  t.diagnostic(JSON.stringify({pressedAuthority:U41.intentOf(A), finalAuthority:U41.intentOf(f.api.state.claudeTarget),
    posts, outcome, draft:f.box.value, status:f.el('status').textContent}));
  // Ruling 3 (a), (b): the bound OpenCode Manager and the newer Claude choice differ, so no backend may send.
  assert.equal(posts.length, 0, 'A later Claude choice must not receive a Send pressed for the OpenCode Manager');
  assert.equal(outcome?.reason, 'The Manager choice changed; check it and Send again · draft retained');
  assert.equal(f.box.value, words);
  assert.equal(f.el('status').textContent, 'The Manager choice changed; check it and Send again · draft retained');
});
