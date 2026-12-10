// Unit 4 (M1, M2): a Gemini 4 Neon (Antigravity) context figure is a share of its planning reference (498,303), not of
// the 1 MiB window the host reports, and its hover keeps the reported window and the advisory landing target. A run the
// agent compacted shows its peak with ⚡ in the Programs telemetry, and the hover says what the ⚡ stands for.
// The actual sessions.js in the same inert viewer as context-gauge.test.cjs: no live pane, native store, credential or
// provider request is touched, and no product implementation is replaced.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');

const TIME = 1792000600000;
const SID = 'ses_u4gaugeworker01';
const MANAGER_SID = 'ses_u4gaugemanager01';
const UUID = '11111111-1111-4111-8111-111111111111';
const NEON_UUID = '22222222-2222-4222-8222-222222222222';
const WORKER = {id:SID,kind:'seat',role:'worker',quick:true,title:'U4 gauge worker',
  agent:'quick-worker',model:'fixture-model',directory:'/fixture/quick-worker',busy:false};
const MANAGER = {id:MANAGER_SID,backend:'opencode',kind:'manager',role:'Manager',manager:true,
  title:'Manager-Session-216',agent:'manager',directory:'/fixture/manager-sessions',busy:false};
const CAPABILITIES = {history:true,nativeInput:false,controls:false,subagents:false,reconnect:false};
const HOST = {source:'host',role:'worker',realRole:'worker',uuid:UUID,executionId:'cc-'+UUID,
  generation:1,sessionRef:'host-worker',scopes:[{label:'main',scopeRef:'host-main'}],title:'U4 Claude worker',capabilities:CAPABILITIES};
// A native Gemini 4 Neon Conductor: the Claude host runs it, its execution id is the host's agy- form.
const NEON = {source:'host',backend:'antigravity',role:'conductor',realRole:'conductor',uuid:NEON_UUID,executionId:'agy-'+NEON_UUID,
  generation:1,sessionRef:'host-conductor',scopes:[{label:'main',scopeRef:'host-main'}],title:'TE5SN4-067',capabilities:CAPABILITIES};
const clone = value => JSON.parse(JSON.stringify(value));
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const managerReply = () => ({schemaVersion:1,backend:'opencode',sessionId:MANAGER_SID,
  target:{backend:'opencode',sessionId:MANAGER_SID,witness:'a'.repeat(64)},
  title:MANAGER.title,agent:'manager',model:{providerID:'fixture',id:'fixture-model',variant:'medium'},
  directory:MANAGER.directory,createdAt:TIME-60000,busy:false,observedAt:TIME/1000,
  capabilities:{send:true,control:true,context:true},
  context:{status:'measured',usedTokens:120000,window:1000000,measuredAt:TIME,
    basis:'input + cache read + cache write + output + reasoning'}});
// oc_telemetry.pane_entry exports oldest-first segments with numeric startTokens, peakTokens and endTokens, tEnd in
// milliseconds. PaneTelemetry.sessions keeps those facts under the bare sid.
function telemetryEntry(endTokens = 42000, sid = SID) {
  const segment = (number, startTokens, tokens, end) => {
    const text = tokens === null ? null : 'context '+(startTokens/1000).toFixed(1)+' → '+(tokens/1000).toFixed(1)+' KT · 1 min';
    const label = number ? '+1 follow-up' : 'First job';
    return {key:sid+'#'+number,segment:number,kind:number?'follow_up':'fresh',label,
      tStart:end-60000,tEnd:end,startTokens,peakTokens:tokens,endTokens:tokens,compactions:0,full:text,short:text,
      shortLive:text,shortDone:text,line:text===null?null:label+' · '+text,flags:[],notes:[],live:number===1};
  };
  return {sid,backend:'opencode',role:'unknown',roleSource:null,phases:false,streamPhases:false,unit:null,
    lastT:TIME,segments:[segment(0,10000,90000,TIME-120000),
      segment(1,endTokens===null?null:22000,endTokens,TIME)]};
}
// What claude_live.py's _host_context_readout sends for a measured Neon invocation: the reported window is the host's
// 1 MiB, and planning_reference / advisory come from agy_context.context_report.
const neonReadout = (over = {}) => ({state:'measured',occupancy_tokens:405491,window_tokens:1048576,measured_at:TIME/1000,
  model:'gemini-4-neon-xhigh',source:'antigravity native invocation',
  planning_reference:{tokens:498303,model:'gemini-4-neon-xhigh',clean_recall:498303,first_checkpoint:544628,
    source:'[ap:DDJT7J] section 4',scope:'measured planning evidence, not a capacity promise'},
  advisory:{target_fraction:0.9,target_tokens:448472,preparation_fraction:0.9,strong_landing_fraction:0.95,
    basis:'measured planning reference, not the reported native window',fraction_used:405491/498303,
    advice:'Prepare to land after the piece in hand',enforcement:'advisory only; no launch or Send refusal'},
  ...over});
// A Claude Opus figure (history.context_report): a 1M window and nothing else.
const opusReadout = (over = {}) => ({state:'measured',occupancy_tokens:294246,window_tokens:1000000,measured_at:TIME/1000,
  source:'host completed model call',...over});

function fixture({host = HOST, entry = null, contextReadout = null} = {}) {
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
      for (const node of nodes) {
        if(node.tag==='fragment'){this.append(...[...node.children]);continue;}
        node.remove();node.parentNode=this;this.children.push(node);
      }
    }
    prepend(node) { node.remove();node.parentNode=this;this.children.unshift(node); }
    insertBefore(node,next) { node.remove();node.parentNode=this;this.children.splice(next?this.children.indexOf(next):this.children.length,0,node); }
    replaceChildren(...nodes) { for (const node of this.children)node.parentNode=null;this.children=[];this.append(...nodes); }
    replaceWith(node) { const parent=this.parentNode,index=parent.children.indexOf(this);node.remove();parent.children[index]=node;node.parentNode=parent;this.parentNode=null; }
    remove() { if(this.parentNode){const parent=this.parentNode;parent.children.splice(parent.children.indexOf(this),1);this.parentNode=null;} }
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
      // The host's page names the row's own backend: claude, or antigravity for a native Neon execution.
      if(parsed.pathname==='/api/claude/events')return response(page(host.backend || 'claude',host.sessionRef,'host-main',
        {targetRef:'T'.repeat(32),targetInfo:host,contextReadout}));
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
  // Expose the actual private functions by reference, never a copy or a product export.
  sources.push(source.replace(seam,'wire();return {u4TeleText:teleText,u4TeleSpan:teleSpan,u4ContextText:contextText,list,browse,'));
  vm.runInNewContext(sources.join('\n'),ctx);
  ctx.document=doc;
  const api=ctx.opcClaudeHistory.create(doc);
  api.state.oc.status='complete';
  if(entry)api.state.tele.set(entry.sid,clone(entry));
  return {api,el,requests};
}
const find=(node,cls)=>{const out=[];const walk=n=>{if(n?.classList?.contains(cls))out.push(n);for(const c of n?.children || [])walk(c);};walk(node);return out;};
const CLOCK=new Date(TIME).toTimeString().slice(0,8);        // the gauge hover's as-of clock (HH:MM:SS, this machine's zone)
const NOTE=' · share of the Neon planning reference 498K tokens (native compaction fires near 512K) · reported window 1,048,576 tokens (1.05M) · advisory landing target 448K tokens (90%)';

test('U4-M2 a Neon figure is a share of its planning reference, with the reported window and the landing target in the hover',async()=>{
  const f=fixture({host:NEON,contextReadout:neonReadout()});
  await f.api.browse(clone(NEON));
  assert.equal(f.api.state.session.role,'conductor');
  const line=f.el('history-activity');
  assert.match(line.textContent,/ · context 405K \/ 498K \(81%\) · as of \d{2}:\d{2}$/);
  assert.doesNotMatch(line.textContent,/1M|1\.05M|\(39%\)|\(38%\)|12%/,'the 1 MiB window no longer supplies the share');
  assert.equal(line.dataset.context,'measured');
  assert.equal(line.title,line.textContent+'\n'+NOTE);
  const gauge=f.el('context-gauge');
  assert.equal(gauge.dataset.known,'true');
  assert.ok(gauge.title.startsWith('Context 405,491 tokens of 498,303 (81.4%) · as of '+CLOCK+' · last completed model call (input + cache) · antigravity native invocation'),gauge.title);
  assert.ok(gauge.title.endsWith(NOTE));
  assert.equal(gauge.attributes['--gauge-fill'],'81.4','the pie fills against the planning reference, not the reported window');
});

test('U4-M2 a Neon figure near the compaction wall reads as over its reference, never as half empty',async()=>{
  const f=fixture({host:NEON,contextReadout:neonReadout({occupancy_tokens:499846})});
  await f.api.browse(clone(NEON));
  assert.match(f.el('history-activity').textContent,/ · context 500K \/ 498K \(100%\)/);
  assert.ok(f.el('context-gauge').title.startsWith('Context 499,846 tokens of 498,303 (100.0%) · as of '+CLOCK),f.el('context-gauge').title);
  assert.equal(f.el('context-gauge').attributes['--gauge-fill'],'100.0');
});

test('U4-M2 a Claude Opus figure keeps its own window, line and hover byte for byte',async()=>{
  const readout=opusReadout();
  const f=fixture({contextReadout:readout});
  await f.api.browse(clone(HOST));
  const line=f.el('history-activity');
  assert.match(line.textContent,/ · context 294K \/ 1M \(29%\) · as of \d{2}:\d{2}$/);
  assert.equal(line.title,line.textContent,'no note: the hover is exactly the line');
  assert.equal(f.el('context-gauge').dataset.known,'true');
  assert.equal(f.el('context-gauge').title,'Context 294,246 tokens of 1,000,000 (29.4%) · as of '+CLOCK+' · last completed model call (input + cache) · host completed model call');
  assert.doesNotMatch(f.el('context-gauge').title,/Neon|planning|reported window|⚡/);
  assert.equal(f.el('context-gauge').attributes['--gauge-fill'],'29.4');
});

test('U4-M2 only a positive integer planning reference moves the share; anything else keeps the reported window',async()=>{
  for(const [over,percent] of [[{planning_reference:{tokens:0}},'(39%)'],[{planning_reference:{tokens:-498303}},'(39%)'],
    [{planning_reference:{tokens:'498303'}},'(39%)'],[{planning_reference:{tokens:498303.5}},'(39%)'],[{planning_reference:null},'(39%)'],
    [{planning_reference:{tokens:498303},window_tokens:1048576},'(81%)']]) {
    const f=fixture({host:NEON,contextReadout:neonReadout(over)});
    await f.api.browse(clone(NEON));
    assert.match(f.el('history-activity').textContent,/ · context 405K \/ (498K|1M) /);
    assert.ok(f.el('history-activity').textContent.endsWith(percent+' · as of '+new Date(TIME).toTimeString().slice(0,5)),JSON.stringify(over));
    assert.equal(f.el('history-activity').title.includes('Neon planning reference'),percent==='(81%)',JSON.stringify(over));
  }
});

test('U4-M2 a Neon readout with no usable reported window still shows its share of the reference',async()=>{
  const f=fixture({host:NEON,contextReadout:neonReadout({window_tokens:null})});
  await f.api.browse(clone(NEON));
  assert.match(f.el('history-activity').textContent,/ · context 405K \/ 498K \(81%\)/);
  assert.equal(f.el('history-activity').title,f.el('history-activity').textContent+'\n · share of the Neon planning reference 498K tokens (native compaction fires near 512K) · advisory landing target 448K tokens (90%)');
  assert.equal(f.el('context-gauge').dataset.known,'true');
});

test('U4-M2 the marker for a recorded compaction appears only when the readout carries a positive context epoch',async()=>{
  for(const [epoch,marked] of [[1,true],[3,true],[0,false],[-1,false],[null,false],[undefined,false],['1',false]]) {
    const readout=neonReadout();readout.context_epoch=epoch;
    if(epoch===undefined)delete readout.context_epoch;
    const f=fixture({host:NEON,contextReadout:readout});
    await f.api.browse(clone(NEON));
    const line=f.el('history-activity').textContent;
    assert.equal(line.endsWith(' · ⚡ compacted'),marked,'context_epoch '+JSON.stringify(epoch));
    if(marked)assert.match(line,/context 405K \/ 498K \(81%\) · as of \d{2}:\d{2} · ⚡ compacted$/);
  }
  // A Claude session never takes the marker from anything but its own epoch either.
  const f=fixture({contextReadout:opusReadout({context_epoch:2})});
  await f.api.browse(clone(HOST));
  assert.match(f.el('history-activity').textContent,/ · context 294K \/ 1M \(29%\) · as of \d{2}:\d{2} · ⚡ compacted$/);
});

test('U4-M2 an unknown Neon readout says why and adds no note',async()=>{
  const f=fixture({host:NEON,contextReadout:{state:'unknown',occupancy_tokens:null,window_tokens:1048576,
    reason:'no completed native invocation yet',source:'antigravity native invocation'}});
  await f.api.browse(clone(NEON));
  const line=f.el('history-activity');
  assert.match(line.textContent,/ · context unknown: no completed native invocation yet$/);
  assert.equal(line.title,line.textContent);
  assert.equal(f.el('context-gauge').dataset.known,'false');
  assert.match(f.el('context-gauge').title,/^Context: no figure known yet/);
});

test('U4-M2 OpenCode figures are untouched: an unvalidated conversation and a Manager keep their own wording',async()=>{
  const f=fixture({entry:telemetryEntry()});
  await f.api.openOpenCode(clone(WORKER));
  assert.equal(f.el('context-gauge').dataset.known,'tokens');
  assert.equal(f.el('context-gauge').title,'Context 42,000 tokens · window unknown · as of '+CLOCK+" · from the Programs pane's telemetry");
  assert.doesNotMatch(f.el('context-gauge').title,/Neon|planning|498/);
  const g=fixture({entry:telemetryEntry(42000,MANAGER_SID)});
  await g.api.openOpenCode(clone(MANAGER));
  assert.match(g.el('context-gauge').title,/^Context 120,000 tokens of 1,000,000 \(12\.0%\)/);
  assert.doesNotMatch(g.el('context-gauge').title,/Neon|planning|498/);
});

// ------------------------------------------------------------------------------------------------------- the telemetry row

const COMPACTED='context 36.5 → peak 509 ⚡ → 121 KT · 18 min';
const conductorEntry=(segment,over={})=>({sid:'agy-'+NEON_UUID,backend:'antigravity',role:'CONDUCTOR',roleSource:'listed',
  phases:false,streamPhases:false,unit:null,lastT:TIME,segments:[{key:'k#0',segment:0,kind:'fresh',label:'fresh',tStart:TIME-18*60000,
    tEnd:TIME,startTokens:36500,peakTokens:121000,endTokens:121000,compactions:0,full:segment,short:segment,shortLive:segment,
    shortDone:segment,line:segment,flags:[],notes:[],live:false,...over}]});

test('U4-M1 a compacted run\'s telemetry row has the peak for a cell of its own and its hover says what the ⚡ stands for',()=>{
  const entry=conductorEntry(COMPACTED,{compactions:1,peakTokens:508505}),f=fixture();
  f.api.state.tele.set(entry.sid,clone(entry));
  const block=f.api.u4TeleSpan(entry.sid,false);
  assert.deepEqual(find(block,'tele-cell').map(n=>n.textContent),['context 36.5','peak 509 ⚡','121 KT · 18 min']);
  assert.deepEqual(find(block,'tele-arrow').map(n=>n.textContent),[' → ',' → ']);
  assert.equal(block.attributes['--tele-cols'],'6','mark, three moments, two arrows (an ordinary run has four)');
  assert.equal(block.title.split('\n')[3],'  · ⚡ peak 509K tokens before 1 native compaction · 121K after');
  assert.ok(block.title.endsWith('\n'+COMPACTED+'\n  · ⚡ peak 509K tokens before 1 native compaction · 121K after'),block.title);
  const twice=f.api.u4TeleText(conductorEntry(COMPACTED,{compactions:2,peakTokens:508505}),false);
  assert.ok(twice.endsWith('\n  · ⚡ peak 509K tokens before 2 native compactions · 121K after'),twice);
});

test('U4-M1 an ordinary run\'s row and hover are byte for byte what they were',()=>{
  const ordinary='context 36.5 → 121 KT · 18 min';
  for(const over of [{compactions:0,peakTokens:121000},{},{compactions:undefined,peakTokens:undefined},{compactions:'1',peakTokens:'508505'}]) {
    const entry=conductorEntry(ordinary,over),f=fixture();
    f.api.state.tele.set(entry.sid,clone(entry));
    const block=f.api.u4TeleSpan(entry.sid,false);
    assert.deepEqual(find(block,'tele-cell').map(n=>n.textContent),['context 36.5','121 KT · 18 min']);
    assert.equal(block.attributes['--tele-cols'],'4');
    assert.doesNotMatch(block.title,/⚡|peak/);
    assert.match(block.title,/\nConductor: phases are not classified for this role yet; context at its first and last response and the wall clock only\ncontext 36\.5 → 121 KT · 18 min$/);
  }
  // A peak with no recorded compaction: the row carries it, the hover invents no compaction line.
  const entry=conductorEntry('context 36.5 → peak 509 → 121 KT · 18 min',{compactions:0,peakTokens:508505}),f=fixture();
  f.api.state.tele.set(entry.sid,clone(entry));
  const block=f.api.u4TeleSpan(entry.sid,false);
  assert.deepEqual(find(block,'tele-cell').map(n=>n.textContent),['context 36.5','peak 509','121 KT · 18 min']);
  assert.equal(block.attributes['--tele-cols'],'6');
  assert.equal(block.title.split('\n').length,3,'the header, the role line, the run: no compaction line');
});
