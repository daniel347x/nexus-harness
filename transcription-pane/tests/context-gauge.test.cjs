// U31 P13: the actual desktop viewer and telemetry reader, with an inert DOM and transport.
// No live pane, native store, credential, provider request or product implementation is replaced.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');

const TIME = 1792000600000;
const SID = 'ses_u31gaugeworker01';
const MANAGER_SID = 'ses_u31gaugemanager01';
const UUID = '11111111-1111-4111-8111-111111111111';
const WORKER = {id:SID,kind:'seat',role:'worker',quick:true,title:'U31 gauge worker',
  agent:'quick-worker',model:'fixture-model',directory:'/fixture/quick-worker',busy:false};
const MANAGER = {id:MANAGER_SID,backend:'opencode',kind:'manager',role:'Manager',manager:true,
  title:'Manager-Session-216',agent:'manager',directory:'/fixture/manager-sessions',busy:false};
const HOST = {source:'host',role:'worker',realRole:'worker',uuid:UUID,executionId:'cc-'+UUID,
  generation:1,sessionRef:'host-worker',scopes:[{label:'main',scopeRef:'host-main'}],title:'U31 Claude worker',
  capabilities:{history:true,nativeInput:false,controls:false,subagents:false,reconnect:false}};
const clone = value => JSON.parse(JSON.stringify(value));
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const managerReply = () => ({schemaVersion:1,backend:'opencode',sessionId:MANAGER_SID,
  target:{backend:'opencode',sessionId:MANAGER_SID,witness:'a'.repeat(64)},
  title:MANAGER.title,agent:'manager',model:{providerID:'fixture',id:'fixture-model',variant:'medium'},
  directory:MANAGER.directory,createdAt:TIME-60000,busy:false,observedAt:TIME/1000,
  capabilities:{send:true,control:true,context:true},
  context:{status:'measured',usedTokens:120000,window:1000000,measuredAt:TIME,
    basis:'input + cache read + cache write + output + reasoning'}});

// oc_telemetry.pane_entry exports oldest-first segments with numeric endTokens and tEnd in milliseconds.
// PaneTelemetry.sessions keeps those facts under the bare sid. No context-window field exists at this base.
function telemetryEntry(endTokens = 42000, sid = SID) {
  const segment = (number, startTokens, tokens, end) => {
    const text = tokens === null ? null : 'context '+(startTokens/1000).toFixed(1)+' → '+(tokens/1000).toFixed(1)+' KT · 1 min';
    const label = number ? '+1 follow-up' : 'First job';
    return {key:sid+'#'+number,segment:number,kind:number?'follow_up':'fresh',label,
      tStart:end-60000,tEnd:end,startTokens,endTokens:tokens,full:text,short:text,
      shortLive:text,shortDone:text,line:text===null?null:label+' · '+text,flags:[],notes:[],live:number===1};
  };
  return {sid,backend:'opencode',role:'unknown',roleSource:null,phases:false,streamPhases:false,unit:null,
    lastT:TIME,segments:[segment(0,10000,90000,TIME-120000),
      segment(1,endTokens===null?null:22000,endTokens,TIME)]};
}

function fixture({entry = null, contextReadout = null} = {}) {
  const elements = new Map(), requests = [], timers = new Map();
  let timerId = 0, telemetry = entry;
  class Node {
    constructor(tag = 'div') {
      this.tag=tag;this.ownerDocument=doc;this.children=[];this.parentNode=null;this.dataset={};this.attributes={};
      this.scrollTop=0;this.clientHeight=100;this.hidden=false;this.value='';this.content='';
      this.offsetTop=0;this.offsetHeight=0;
      this.style={setProperty:(key,value)=>this.attributes[key]=value,removeProperty:key=>delete this.attributes[key]};
      const classes = new Set();
      this.classes=classes;
      this.classList={add:key=>classes.add(key),remove:key=>classes.delete(key),contains:key=>classes.has(key),
        toggle:(key,on)=>{if(on===undefined)on=!classes.has(key);on?classes.add(key):classes.delete(key);}};
    }
    set className(value) { this.classes.clear();for(const key of String(value).split(/\s+/).filter(Boolean))this.classes.add(key); }
    get className() { return [...this.classes].join(' '); }
    set textContent(value) { this.content=value;this.replaceChildren(); }
    get textContent() { return this.content+this.children.map(node=>node.textContent).join(''); }
    append(...nodes) {
      for(const node of nodes) {
        if(node.tag==='fragment'){this.append(...[...node.children]);continue;}
        node.remove();node.parentNode=this;this.children.push(node);
      }
    }
    prepend(node) { node.remove();node.parentNode=this;this.children.unshift(node); }
    insertBefore(node,next) { node.remove();node.parentNode=this;this.children.splice(next?this.children.indexOf(next):this.children.length,0,node); }
    replaceChildren(...nodes) { for(const node of this.children)node.parentNode=null;this.children=[];this.append(...nodes); }
    replaceWith(node) { const parent=this.parentNode,index=parent.children.indexOf(this);node.remove();parent.children[index]=node;node.parentNode=parent;this.parentNode=null; }
    remove() { if(this.parentNode){this.parentNode.children.splice(this.parentNode.children.indexOf(this),1);this.parentNode=null;} }
    setAttribute(key,value) { this.attributes[key]=value; }
    getAttribute(key) { return this.attributes[key]??null; }
    removeAttribute(key) { delete this.attributes[key]; }
    toggleAttribute(key,on) { on=on===undefined?this.getAttribute(key)===null:!!on;on?this.setAttribute(key,''):this.removeAttribute(key);return on; }
    hidePopover() {}
    matches() { return false; }
    addEventListener() {}
    removeEventListener() {}
    focus() {}
    get scrollHeight() { return this.id==='history-viewport'?(elements.get('history-events')?.children.length||0)*100:100; }
    getBoundingClientRect() { return {top:0,bottom:100,height:100}; }
  }
  const el = id => {
    if(!elements.has(id)){const node=new Node();node.id=id;elements.set(id,node);}
    return elements.get(id);
  };
  const doc = {hidden:false,activeElement:null,body:{dataset:{}},defaultView:null,
    getElementById:el,createElement:tag=>new Node(tag),createDocumentFragment:()=>new Node('fragment'),
    addEventListener(){},getSelection:()=>null};
  el('oc-header').hidden=true;
  const response = body => new Response(JSON.stringify(body));
  const page = (backend, sid, scopeRef, extra = {}) => ({schemaVersion:1,backend,source:backend,
    sessionRef:sid,scopeRef,fileEpoch:backend==='opencode'?'oc_'+'1'.repeat(32):'host-epoch',
    events:[],eventUpdates:[],hasMore:false,nextCursor:null,deltaCursor:'d_0',rowsAhead:false,
    status:'complete',change:'snapshot',busy:false,leafRef:null,targetRef:null,indexLimit:null,
    branches:[],traces:[],summaryUpdates:[],subagentActivity:[],diagnostics:[],...extra});
  const storage = new Map();
  const ctx = {TextEncoder,TextDecoder,AbortController,URL,URLSearchParams,Response,crypto:webcrypto,
    Date:class extends Date { static now() { return TIME; } },
    localStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,String(value)),removeItem:key=>storage.delete(key)},
    setTimeout:(callback,ms)=>{if(ms===0){queueMicrotask(callback);return 0;}timers.set(++timerId,callback);return timerId;},
    clearTimeout:id=>timers.delete(id),setInterval:()=>0,clearInterval(){},
    BroadcastChannel:class { postMessage() {} },
    fetch:async url=>{
      requests.push(String(url));
      const parsed=new URL(url,'http://fixture.invalid'),query=parsed.searchParams;
      if(parsed.pathname==='/api/telemetry')return response({schemaVersion:1,backend:'telemetry',program:null,
        asOf:TIME/1000,status:'complete',sessions:telemetry?{[telemetry.sid]:clone(telemetry)}:{},computing:[],problems:[]});
      if(parsed.pathname==='/api/opencode/events') {
        const sid=query.get('id'),row=sid===MANAGER_SID?MANAGER:WORKER;
        return response(page('opencode',sid,'main',{sessionInfo:{id:sid,title:row.title,agent:row.agent,
          model:null,directory:row.directory,parentId:null}}));
      }
      if(parsed.pathname==='/api/opencode/manager')return response(managerReply());
      if(parsed.pathname==='/api/claude/events')return response(page('claude',HOST.sessionRef,'host-main',
        {targetRef:'T'.repeat(32),targetInfo:HOST,contextReadout}));
      throw new Error('Unexpected inert route: '+url);
    }};
  // These real helpers follow sessions.html's relative order. The selection owner precedes sessions.js.
  const sources = [
    fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-record-text.js'),'utf8'),
    fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'),'utf8'),
    ...['tool-reading.js','refine-defaults.js','refine-core.js','refine-settings.js','context-service.js',
      'edit-records.js','manager-order.js','conversation-row.js','conversation-reader.js','conversation.js',
      'conversation-selection.js','conversation-rounds.js','conversation-presenter.js'].map(read),
  ];
  const source = read('sessions.js'), seam = 'wire();return {list,browse,';
  assert.equal(source.split(seam).length,2,'The existing viewer return seam is unique');
  // Expose the actual private telemetry reader by reference, never a copy or a product export.
  sources.push(source.replace(seam,'wire();return {u31ReadTelemetry:teleRead,list,browse,'));
  vm.runInNewContext(sources.join('\n'),ctx);
  ctx.document=doc;
  const api=ctx.opcClaudeHistory.create(doc);
  api.state.oc.status='complete';
  if(entry)api.state.tele.set(entry.sid,clone(entry));
  return {api,el,requests,
    setTelemetry:value=>telemetry=value,
    readTelemetry:()=>api.u31ReadTelemetry('s:'+SID,{sids:new Set([SID])},'fixture telemetry revision')};
}

test('U31-P13 OpenCode worker gauge uses the latest numeric telemetry segment',async()=>{
  const f=fixture({entry:telemetryEntry()});
  await f.api.openOpenCode(clone(WORKER));
  assert.equal(f.api.state.session.id,SID);
  assert.equal(f.api.state.session.manager,null,'This conversation is not a validated Manager');
  assert.equal(f.el('context-gauge').dataset.known,'tokens');
  assert.match(f.el('context-gauge').title,/42,000 tokens/);
  assert.match(f.el('context-gauge').title,/from the Programs pane's telemetry/);
  assert.match(f.el('context-gauge').title,/as of/);
  assert.doesNotMatch(f.el('context-gauge').title,/90,000/,'The latest job segment supplies the figure');
});

test('U31-P13 missing or figureless telemetry keeps the unknown gauge',async()=>{
  for(const entry of [null,telemetryEntry(null)]) {
    const f=fixture({entry});
    await f.api.openOpenCode(clone(WORKER));
    assert.equal(f.api.state.session.id,SID);
    assert.equal(f.el('context-gauge').dataset.known,'false');
    assert.equal(f.el('context-gauge').title,'Context: unknown · OpenCode conversations report no context figure here');
  }
});

test('U31-P13 a changed teleRead answer repaints the open conversation gauge',async()=>{
  const f=fixture({entry:telemetryEntry()});
  await f.api.openOpenCode(clone(WORKER));
  f.setTelemetry(telemetryEntry(56000));
  await f.readTelemetry();
  assert.equal(f.api.state.tele.get(SID).segments.at(-1).endTokens,56000,'The real teleRead stored the new entry');
  assert.equal(f.requests.filter(url=>url.startsWith('/api/telemetry?')).length,1);
  assert.equal(f.el('context-gauge').dataset.known,'tokens');
  assert.match(f.el('context-gauge').title,/56,000 tokens/);
  assert.match(f.el('context-gauge').title,/from the Programs pane's telemetry/);
  assert.doesNotMatch(f.el('context-gauge').title,/42,000/);
});

test('U31-P13 opening an OpenCode worker adds no telemetry or context request',async t=>{
  const f=fixture({entry:telemetryEntry()});
  await f.api.openOpenCode(clone(WORKER));
  t.diagnostic(JSON.stringify({fetchUrls:f.requests}));
  assert.equal(f.api.state.session.id,SID);
  assert.deepEqual(f.requests.map(url=>new URL(url,'http://fixture.invalid').pathname),['/api/opencode/events'],
    'The base opening trace is unchanged: '+JSON.stringify(f.requests));
  assert.equal(new URL(f.requests[0],'http://fixture.invalid').searchParams.get('id'),SID);
});

test('U31-P13 a non-Manager Claude worker keeps its events-page context figure',async()=>{
  const readout={state:'measured',occupancy_tokens:294246,window_tokens:1000000,measured_at:TIME/1000};
  const f=fixture({contextReadout:readout});
  await f.api.browse(clone(HOST));
  assert.equal(f.api.state.session.role,'worker');
  assert.equal(f.el('context-gauge').dataset.known,'true');
  assert.match(f.el('context-gauge').title,/294,246 tokens of 1,000,000 \(29\.4%\)/);
  assert.match(f.el('context-gauge').title,/as of/);
});

test('U31-P13 a validated OpenCode Manager keeps its Manager context figure',async()=>{
  const f=fixture({entry:telemetryEntry(42000,MANAGER_SID)});
  await f.api.openOpenCode(clone(MANAGER));
  assert.equal(f.api.state.session.manager.target.sessionId,MANAGER_SID);
  assert.ok(f.requests.some(url=>url==='/api/opencode/manager?id='+MANAGER_SID));
  assert.equal(f.el('context-gauge').dataset.known,'true');
  assert.match(f.el('context-gauge').title,/120,000 tokens of 1,000,000 \(12\.0%\)/);
  assert.match(f.el('context-gauge').title,/OpenCode Manager, newest measured assistant call/);
  assert.doesNotMatch(f.el('context-gauge').title,/Programs pane's telemetry|42,000/);
});
