const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u29Model = (fs.existsSync(path.join(__dirname, '../static/conversation.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8') : '');
const __u23Selection = (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8') : '');
const {pane,messageEvents,streamResponse}=require('./pane-fixture.cjs');
const ref=c=>c.repeat(32),uuid='11111111-1111-4111-8111-111111111111';
const target=()=>({schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
  leafRef:ref('L'),fileEpoch:ref('E'),uuid,leafUuid:null,source:'host',scope:'main',title:'Manager',executionId:'cc-'+uuid,
  generation:1,role:'Manager',capabilities:{nativeInput:true,controls:true}});
const envelope=t=>({...t,status:'complete',events:[],branches:[],diagnostics:[],targetInfo:t});
const response=(data,status=200)=>({ok:status<400,status,text:async()=>JSON.stringify(data)});
const row=t=>({...t,state:'ready',scopes:[{label:'main',scopeRef:t.scopeRef}]});
const exactRow=executionId=>'/api/claude/sessions?details=0&native=0&executionId='+encodeURIComponent(executionId);

test('host selection/reload binds session identity despite leaf replacement and transcript growth',async()=>{
  const f=pane(),old=target(),next={...old,leafRef:ref('F'),leafUuid:'22222222-2222-4222-8222-222222222222'};
  f.storage.set(f.api.K.backend,'claude');f.storage.set(f.api.K.claudeTarget,JSON.stringify(old));
  f.ctx.fetch=async()=>response(envelope(next));await f.api.initializeTargetState();
  assert.equal(f.api.state.claudeTarget.targetRef,old.targetRef);assert.equal(f.api.state.claudeTarget.leafRef,next.leafRef);
  assert.equal(f.api.state.claudeTargetError,null);assert.equal(f.el('send-btn').disabled,false);
  assert.equal(f.api.hostSessionMatches(old,next),true);
});
test('specific metadata failure names the field, rather than a generic native identity error',()=>{
  const f=pane(),t=target();
  for(const [field,change]of [['target reference',{targetRef:ref('X')}],['host generation',{generation:0}],['host role',{role:'manager'}],['host execution ID',{executionId:'cc-other'}]]){
    const data=envelope({...t,...change});assert.throws(()=>f.api.validatedClaudeTarget(data,t.targetRef),new RegExp(field));
  }
  assert.throws(()=>f.api.validatedClaudeTarget({...envelope(t),status:'ambiguous'},t.targetRef),/history status ambiguous/);
  const broken=envelope(t);broken.targetInfo={...t,fileEpoch:'wrong'};
  assert.throws(()=>f.api.validatedClaudeTarget(broken,t.targetRef),/fileEpoch response mismatch/);
});
test('indexing host fallback never invalidates Send authority; native targets stay strict',()=>{
  const f=pane(),t=target();
  for(const status of ['indexing']){
    assert.equal(f.api.validatedClaudeTarget({...envelope(t),status},t.targetRef).executionId,t.executionId);
    assert.throws(()=>f.api.validatedClaudeTarget({...envelope({...t,source:'windows-history',leafUuid:uuid}),status},t.targetRef),/history status/);
  }
});
test('host Refine reads fresh leaf context then pins that path while transcript growth leaves Send alone',async()=>{
  const f=pane(),t=target(),context={...t,leafRef:ref('F'),leafUuid:'22222222-2222-4222-8222-222222222222',contextIdentity:ref('C'),
    targetRevision:0,text:'[ASSISTANT]\nfinal prose',bytes:23,turns:1,users:0,readAt:10,status:'stored'};
  context.bytes=Buffer.byteLength(context.text);f.api.state.backend='claude';f.api.state.claudeTarget=t;const frozen=f.api.freezeRefineTarget();
  let changed=false;const requests=[];
  f.ctx.fetch=async url=>{requests.push(url);
    if(url.startsWith('/api/claude/context?'))return response(context);
    const q=new URLSearchParams(url.split('?')[1]);
    assert.equal(q.get('leafRef'),context.leafRef);assert.equal(q.get('fileEpoch'),context.fileEpoch);
    return response(envelope({...t,...(changed?{leafRef:ref('X')}:{leafRef:context.leafRef}),leafUuid:context.leafUuid,contextIdentity:context.contextIdentity}));
  };
  const ctx=await f.api.buildContext(frozen);await f.api.revalidateRefineTarget(frozen,undefined,ctx);
  assert.equal(f.api.state.claudeTarget,t);assert.equal(f.api.isClaudeManager(),true);
  changed=true;await assert.rejects(f.api.revalidateRefineTarget(frozen,undefined,ctx),/source\/path\/epoch changed/);
  assert.ok(requests.every(u=>!u.includes('/send')));
});
test('a live turn moving on never blocks host Refine: the pinned read decides, the boundary row may take its record UUID',async()=>{
  const f=pane(),t=target(),context={...t,leafRef:ref('F'),leafUuid:null,contextIdentity:ref('C'),
    targetRevision:0,text:'[USER]\nquestion',bytes:0,turns:1,users:1,readAt:10,status:'stored'};
  context.bytes=Buffer.byteLength(context.text);f.api.state.backend='claude';f.api.state.claudeTarget=t;const frozen=f.api.freezeRefineTarget();
  let pinned={};
  f.ctx.fetch=async url=>url.startsWith('/api/claude/context?')?response(context):
    response(envelope({...t,leafRef:context.leafRef,leafUuid:context.leafUuid,contextIdentity:context.contextIdentity,...pinned}));
  const ctx=await f.api.buildContext(frozen);
  // The reply in flight at the read finished meanwhile: the frozen path's last row now has a record UUID.
  pinned={leafUuid:'33333333-3333-4333-8333-333333333333'};
  await f.api.revalidateRefineTarget(frozen,undefined,ctx);
  // A different frozen read (or epoch) is still a refusal.
  for(const change of [{contextIdentity:ref('D')},{leafRef:ref('X')}]){
    pinned=change;await assert.rejects(f.api.revalidateRefineTarget(frozen,undefined,ctx),/source\/path\/epoch changed/);
  }
});
test('stale generation stays blocked and one click reselects only the same ready execution, preserving draft/receipts',async()=>{
  const f=pane(),old=target(),fresh={...old,targetRef:ref('N'),sessionRef:ref('K'),generation:2,leafRef:ref('F')};
  f.api.state.backend='claude';f.api.state.claudeTargetHint=old;f.box.value='unsaved dictation 😀';
  f.api.state.claudeSend={target:old,uncertain:true,messageUuid:'retained-operation'};
  const calls=[];f.ctx.fetch=async url=>{calls.push(url);
    // Recovery and the click each read the same exact row, never the Manager list.
    if(url===exactRow(old.executionId))return response({schemaVersion:1,backend:'claude',sessions:[row(fresh)],hasMore:false});
    if(url.startsWith('/api/claude/target?sessionRef='))return response(envelope(fresh)); // authority, never a history page
    if(url==='/api/claude/target?targetRef='+fresh.targetRef)return response(envelope(fresh));
    throw new Error('unexpected '+url);
  };
  await f.api.blockClaudeTarget(new Error('host generation changed from 1 to 2'));
  assert.match(f.el('status').textContent,/generation changed from 1 to 2/);assert.equal(f.api.state.claudeTarget,null);
  assert.equal(f.el('claude-reselect').hidden,false);assert.equal(f.el('send-btn').disabled,true);
  await f.api.reselectCurrentManager();
  assert.equal(f.api.state.claudeTarget.executionId,old.executionId);assert.equal(f.api.state.claudeTarget.generation,2);
  const oldReceipt=f.api.state.claudeSends.get(old.executionId+'/1');
  assert.equal(f.box.value,'unsaved dictation 😀');assert.equal(oldReceipt.messageUuid,'retained-operation');
  assert.equal(oldReceipt.uncertain,true);assert.equal(f.api.state.claudeSend,null);assert.equal(f.el('claude-reselect').hidden,true);
  assert.ok(calls.every(url=>!url.includes('/send')&&!url.includes('/control')));
});
test('recovery never offers an exited worker, history row, or unrelated newest Manager',async()=>{
  for(const patch of [{state:'exited'},{role:'worker'},{source:'native'},{executionId:'cc-other'}, {capabilities:{nativeInput:false,controls:false}}]){
    const f=pane(),t=target();f.api.state.backend='claude';f.api.state.claudeTargetHint=t;
    f.ctx.fetch=async()=>response({schemaVersion:1,backend:'claude',sessions:[{...row(t),...patch}],hasMore:false});
    await f.api.blockClaudeTarget(new Error('selected session exited'));
    assert.equal(f.api.state.claudeReselect,null);assert.equal(f.el('claude-reselect').hidden,true);
    assert.match(f.el('status').textContent,/selected session exited/);
  }
});
test('late recovery inventory/reselection cannot override a newer deliberate target or backend change',async()=>{
  const f=pane(),t=target();f.api.state.backend='claude';f.api.state.claudeTargetHint=t;
  let release;f.ctx.fetch=()=>new Promise(r=>release=r);
  const pending=f.api.blockClaudeTarget(new Error('old target invalid'));f.api.invalidateTarget();f.api.state.backend='opencode';
  release(response({schemaVersion:1,backend:'claude',sessions:[row(t)],hasMore:false}));await pending;
  assert.equal(f.api.state.claudeReselect,null);assert.equal(f.api.state.backend,'opencode');
});
test('startup never silently accepts changed generation or capabilities under a saved ref',async()=>{
  for(const patch of [{generation:2},{capabilities:{nativeInput:false,controls:false}}]){
    const f=pane(),t=target();f.storage.set(f.api.K.backend,'claude');f.storage.set(f.api.K.claudeTarget,JSON.stringify(t));
    f.ctx.fetch=async url=>url.startsWith('/api/claude/target?')?response(envelope({...t,...patch})):
      response({schemaVersion:1,backend:'claude',sessions:[],hasMore:false});
    await f.api.initializeTargetState();assert.equal(f.api.state.claudeTarget,null);
    assert.match(f.el('status').textContent,/generation\/role\/capabilities changed/);assert.equal(f.el('send-btn').disabled,true);
  }
});
// U1.1 · Selection and Send authority come from the host's registry state (GET /api/claude/target),
// never from a page of history; Refine's frozen pin is still minted and checked by its own history reads.
const authority=t=>({schemaVersion:1,backend:'claude',targetRef:t.targetRef,sessionRef:t.sessionRef,scopeRef:t.scopeRef,
  status:'authority',source:'host',role:t.role,executionId:t.executionId,generation:t.generation,
  targetInfo:{...t,leafRef:null,fileEpoch:null,leafUuid:null,contextIdentity:null,status:'authority'}});
test('U1.1: selecting a Manager reads its registry authority only, never a history page, and Send is ready at once',async()=>{
  const f=pane(),t=target(),requests=[];f.api.state.backend='claude';
  f.ctx.fetch=async url=>{requests.push(url);
    if(url==='/api/claude/target?targetRef='+t.targetRef)return response(authority(t));
    throw new Error('a selection must not read history: '+url);};
  const accepted=await f.api.acceptClaudeTarget(t.targetRef,f.api.state.targetRevision,()=>true);
  assert.deepEqual(requests,['/api/claude/target?targetRef='+t.targetRef]);
  assert.equal(accepted.executionId,t.executionId);assert.equal(accepted.generation,1);assert.equal(f.api.isClaudeManager(),true);
  for(const k of ['leafRef','fileEpoch','leafUuid','contextIdentity'])assert.equal(accepted[k],null,k);
  assert.equal(f.el('send-btn').disabled,false);assert.equal(f.el('refine-btn').disabled,false);
});
test('U1.1: the authority shape is host-only and never carries history fields; a native target keeps its history read',async()=>{
  const f=pane(),t=target();
  assert.equal(f.api.validatedClaudeTarget(authority(t),t.targetRef).leafRef,null);
  for(const k of ['leafRef','fileEpoch','leafUuid','contextIdentity']){const data=authority(t);data.targetInfo[k]=ref('Z');
    assert.throws(()=>f.api.validatedClaudeTarget(data,t.targetRef),/Claude target validation failed/,k);}
  const native=authority({...t,source:'native'});assert.throws(()=>f.api.validatedClaudeTarget(native,t.targetRef),/history status authority/);
  // A handle the facade does not own (native history) is answered through its history read, as before.
  const requests=[];f.api.state.backend='claude';
  f.ctx.fetch=async url=>{requests.push(url);
    if(url.startsWith('/api/claude/target?'))return response({schemaVersion:1,backend:'claude',status:'history-target',error:'not a host session handle'},409);
    return response(envelope(t));};
  assert.equal((await f.api.acceptClaudeTarget(t.targetRef,f.api.state.targetRevision,()=>true)).leafRef,t.leafRef);
  assert.deepEqual(requests,['/api/claude/target?targetRef='+t.targetRef,'/api/claude/events?targetRef='+t.targetRef]);
});
test('U1.1: Refine from an authority-only target still freezes and re-checks its context through the pinned history read',async()=>{
  const f=pane(),t={...target(),leafRef:null,fileEpoch:null,leafUuid:null,contextIdentity:null};
  const context={...t,leafRef:ref('F'),fileEpoch:ref('E'),leafUuid:null,contextIdentity:ref('C'),
    targetRevision:0,text:'[USER]\nquestion',bytes:0,turns:1,users:1,readAt:10,status:'stored'};
  context.bytes=Buffer.byteLength(context.text);f.api.state.backend='claude';f.api.state.claudeTarget=t;const frozen=f.api.freezeRefineTarget();
  const pins=[];let moved=false;
  f.ctx.fetch=async url=>{if(url.startsWith('/api/claude/context?'))return response(context);
    assert.ok(url.startsWith('/api/claude/events?'),url);const q=new URLSearchParams(url.split('?')[1]);pins.push([q.get('leafRef'),q.get('fileEpoch')]);
    return response(envelope({...t,leafRef:context.leafRef,fileEpoch:context.fileEpoch,contextIdentity:moved?ref('D'):context.contextIdentity}));};
  const ctx=await f.api.buildContext(frozen);await f.api.revalidateRefineTarget(frozen,undefined,ctx);
  assert.deepEqual(pins,[[context.leafRef,context.fileEpoch]]);
  moved=true;await assert.rejects(f.api.revalidateRefineTarget(frozen,undefined,ctx),/source\/path\/epoch changed/);
});

// U11 §9: the same pinned envelopes through the desktop's and the phone's validation, one decision.
// The desktop side is revalidateRefineTarget over a frozen target and its context pin; the phone side is the
// shipped phoneRefine (both checkpoints) on the actual m.js with an inert provider.
const parityInfo=()=>({schemaVersion:1,backend:'claude',source:'host',role:'Manager',scope:'main',uuid,
  executionId:'cc-'+uuid,generation:1,targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
  title:'Manager',cwd:'/fixture',capabilities:{nativeInput:true,controls:true},lifecycle:'live',
  leafRef:ref('F'),fileEpoch:ref('E'),contextIdentity:ref('C')});
const parityContext=()=>{const context={...target(),leafRef:ref('F'),leafUuid:null,contextIdentity:ref('C'),
  targetRevision:0,text:'[ASSISTANT]\nfinal prose',bytes:0,turns:1,users:0,readAt:10,status:'stored'};
  context.bytes=Buffer.byteLength(context.text);return context;};
async function parityDesktop(events){
  const f=pane(),t=target(),context=parityContext();
  f.api.state.backend='claude';f.api.state.claudeTarget=t;const frozen=f.api.freezeRefineTarget();
  f.ctx.fetch=async url=>url.startsWith('/api/claude/context?')?response(context):events();
  const ctx=await f.api.buildContext(frozen);
  try { await f.api.revalidateRefineTarget(frozen,undefined,ctx); return true; } catch (_) { return false; }
}
async function parityPhone(events){
  const elements=new Map(),store=new Map([['refine_anthropic_api_key','offline-not-a-key']]);
  // One inert node, the shape the sibling phone fixtures use; the real box view owns what it shows.
  const node=(id='')=>({id,children:[],dataset:{},attributes:{},style:{setProperty(){},removeProperty(){}},hidden:false,
    textContent:'',value:'',readOnly:false,selectionStart:0,selectionEnd:0,scrollTop:0,scrollHeight:100,
    classList:{add(){},remove(){},toggle(){},contains(){return false;}},append(){},prepend(){},insertBefore(){},replaceChildren(){},remove(){},
    setAttribute(){},getAttribute(){return null;},removeAttribute(){},toggleAttribute(){},addEventListener(){},removeEventListener(){},dispatchEvent(){},focus(){},blur(){},
    setSelectionRange(a,b){this.selectionStart=a;this.selectionEnd=b;},scrollIntoView(){},closest(){return null;},
    querySelector(){return null;},querySelectorAll(){return[];},getClientRects(){return[];},getBoundingClientRect(){return {top:0,bottom:0,height:0};}});
  const el=id=>{ if(!elements.has(id)) elements.set(id,node(id)); return elements.get(id); };
  const t={source:'host',role:'Manager',scope:'main',uuid,executionId:'cc-'+uuid,generation:1,targetRef:ref('T'),backend:'claude'};
  const context=parityContext();
  const ctx={console,URL,TextEncoder,TextDecoder,AbortController,DOMException,URLSearchParams,crypto:require('node:crypto').webcrypto,
    document:{getElementById:el,createElement:()=>node(),createTextNode:text=>({textContent:String(text)}),addEventListener(){},removeEventListener(){},
      querySelector(){return null;},querySelectorAll(){return[];},hidden:false,body:node('body')},navigator:{},window:{matchMedia:()=>({matches:true})},
    localStorage:{get length(){return store.size;},key:i=>[...store.keys()][i]??null,getItem:key=>store.get(key)??null,setItem:(key,value)=>store.set(key,value),removeItem:key=>store.delete(key)},
    setTimeout:()=>1,clearTimeout(){},setInterval(){throw new Error('phone provider has no deadline');},
    fetch:async url=>{
      url=String(url);
      if(url.startsWith('/api/claude/context?')) return response(context);
      if(url.startsWith('/api/claude/events?')) {
        const q=new URLSearchParams(url.split('?')[1]);
        assert.equal(q.get('targetRef'),t.targetRef);
        assert.equal(q.get('leafRef'),context.leafRef);
        assert.equal(q.get('fileEpoch'),context.fileEpoch);
        return events();
      }
      assert.equal(url,'https://api.anthropic.com/v1/messages');
      return streamResponse(messageEvents({stop_reason:'end_turn',content:[{type:'text',text:'clean'}]}));
    }};
  vm.createContext(ctx);
  const read=name=>fs.readFileSync(path.join(__dirname,'../static',name),'utf8');
  vm.runInContext(__u29Model+'\n'+__u13Reader+'\n'+read('refine-defaults.js')+'\n'+read('refine-core.js')+'\n'+read('refine-settings.js')+'\n'+read('context-service.js')+'\n'+__u23Selection+'\n'+read('structure-pass.js')+'\n'+read('dictation.js')+'\n'+read('composer-core.js')+'\n'+read('composer.js')+'\n'+read('composer-view.js')+'\n'+read('phone-composer.js')+'\n'+read('composer-delivery.js')+'\n'+read('m.js').replace(/phoneManager\.start\(\);\s*$/,'')+'\nthis.phone=phoneManager;',ctx);
  // Words enter through the real public composer; the real phone view keeps the box a view of the one pill.
  const composer=ctx.opcComposer.get();
  ctx.opcComposerView.mount({composer,box:'main',textarea:el('m-draft'),document:ctx.document});
  const id=composer.state().shown.main;
  ctx.phone.state.target=t;ctx.phone.state.selected=t.executionId;
  composer.type(id,'raw words');
  // The phone's Refine is its core job now: completion is the composer's, not the call's return value.
  await ctx.phone.refine();
  await composer.settled();
  const pill=composer.state().pills[id];
  const snapshot=JSON.parse(store.get('pane_composer_v1')||'{"snapshot":{"pills":[]}}').snapshot;
  const saved=(snapshot.pills||[]).find(p=>p.id===id);
  // The core's Undo exists only after a Refine that applied its result; a refusal keeps the words with no Undo.
  const outcome=pill&&pill.undo==='raw words'&&pill.text==='clean'?'applied':'failed';
  return {outcome,words:el('m-draft').value,original:pill?.undo||pill?.text,stored:saved?.text};
}
test('U11: the same pinned envelopes decide the same way on the desktop and the phone',async()=>{
  const modes={
    'a fresh pin':{applies:true,events:()=>response(envelope({...parityInfo(),leafUuid:null}))},
    'a streaming leaf taking its record UUID':{applies:true,events:()=>response(envelope({...parityInfo(),leafUuid:'33333333-3333-4333-8333-333333333333'}))},
    'a rewritten prefix':{applies:false,events:()=>response({schemaVersion:1,backend:'claude',status:'changed-context',error:'an earlier message Refine read was rewritten'},409)},
    'a replaced generation':{applies:false,events:()=>response({schemaVersion:1,backend:'claude',status:'stale-generation',error:'Manager process replaced'},409)},
    'a handle a restarted facade no longer owns':{applies:false,events:()=>response({schemaVersion:1,status:'stale',error:'host handle expired; reselect'},409)},
    'a changed context identity':{applies:false,events:()=>response(envelope({...parityInfo(),contextIdentity:ref('D')}))},
  };
  for(const [name,{applies,events}] of Object.entries(modes)){
    const desktop=await parityDesktop(events),phone=await parityPhone(events);
    assert.equal(desktop,applies,name+' · desktop decided '+(desktop?'accept':'refuse'));
    assert.equal(phone.outcome==='applied',applies,
      name+' · phone outcome '+phone.outcome+' · words '+JSON.stringify(phone.words));
    if(applies) assert.equal(phone.words,'clean',name);
    else { assert.equal(phone.words,'raw words',name);
      assert.equal(phone.original,'raw words',name);
      assert.equal(phone.stored,'raw words',name); }
  }
});

// Dan, 2026-11-28: after a pane-server restart every Refine said "host handle expired; reselect" and nothing repaired it.
// A Refine meeting the dead handle now starts a Send's recovery (block, then rediscover through one exact row read,
// then rebind), says so in plain words with the text kept, and never re-runs itself.
test('a Refine meeting its Manager\'s expired handle (pane-server restart) starts the recovery a Send starts, text kept, no retry',async()=>{
  const f=pane(),old=target(),fresh={...old,targetRef:ref('N'),sessionRef:ref('K'),scopeRef:ref('P')};
  f.api.state.backend='claude';f.api.state.claudeTarget=old;f.api.state.claudeTargetHint=old;f.box.value='dictated words to refine';
  let open;const gate=new Promise(r=>open=r),calls=[];
  f.ctx.fetch=async url=>{calls.push(url);
    if(url.includes('targetRef='+old.targetRef))return response({schemaVersion:1,backend:'claude',status:'stale',error:'host handle expired; reselect'},409);
    if(url===exactRow(old.executionId)){await gate;return response({schemaVersion:1,backend:'claude',sessions:[row(fresh)],hasMore:false,status:'complete'});}
    if(url.startsWith('/api/claude/target?sessionRef='+fresh.sessionRef)||url==='/api/claude/target?targetRef='+fresh.targetRef)return response(authority(fresh));
    throw new Error('unexpected '+url);};
  assert.equal(await f.api.refine(),'failed');
  // Plain words, the text kept, and the selection blocked (no Send to the dead handle) while it reconnects.
  assert.match(f.el('status').textContent,/Refine stopped: the Manager’s handle expired after a server restart · reconnecting to it now · Refine again in a moment · text retained/);
  assert.equal(f.box.value,'dictated words to refine');
  assert.equal(f.api.state.claudeTargetError,'host handle expired; reselect');assert.equal(f.el('send-btn').disabled,true);
  open();
  for(let i=0;i<200&&f.api.state.claudeTarget?.targetRef!==fresh.targetRef;i++)await new Promise(r=>setImmediate(r));
  assert.equal(f.api.state.claudeTarget.targetRef,fresh.targetRef,'rebound to the same Manager\'s fresh handle');
  assert.equal(f.api.state.claudeTarget.executionId,old.executionId);assert.equal(f.api.state.claudeTargetError,null);
  assert.match(f.el('status').textContent,/Ready: sending to Manager/);assert.equal(f.el('send-btn').disabled,false);
  assert.equal(f.box.value,'dictated words to refine');
  // One context read and no provider call: the Refine was not retried by itself.
  assert.equal(calls.filter(u=>u.startsWith('/api/claude/context?')).length,1);assert.ok(calls.every(u=>!u.startsWith('https://')));
  // Recovery read the one exact row, never a Manager or whole-inventory walk.
  assert.ok(calls.some(u=>u===exactRow(old.executionId)));assert.ok(calls.filter(u=>u.startsWith('/api/claude/sessions')).every(u=>u===exactRow(old.executionId)),calls.join('\n'));
});
test('a Claude read\'s refusal never passes for the provider rejecting the Refine key',async()=>{
  const f=pane(),t=target();f.api.state.backend='claude';f.api.state.claudeTarget=t;f.box.value='words';
  f.ctx.fetch=async url=>{if(url.startsWith('/api/claude/context?'))return response({schemaVersion:1,backend:'claude',status:'origin',error:'same-origin request only'},403);
    throw new Error('unexpected '+url);};
  assert.equal(await f.api.refine(),'failed');
  assert.equal(f.storage.get('refine_anthropic_api_key'),'offline-fixture-not-a-key');
  assert.match(f.el('status').textContent,/refine failed: same-origin request only/);
  assert.equal(f.api.state.claudeTargetError,null,'not a lost target: no recovery');
});

// U41: actual editor/selection boundaries; fixture actors only schedule IO.
const U41 = require('./u41-target-fixture.cjs');
const u41TargetRead = (request, t) => request.path === '/api/claude/target' &&
  request.query.targetRef === t.targetRef;
const u41Ack = f => f.messages.map(message => message.data).filter(message => message.type === 'ack');
const u41Outcome = promise => promise.then(value => ({value}), error => ({error}));

test('U41 P1 · late_a_validation_cannot_reinstate_a', async t => {
  for (const answer of ['success', 'rejection']) await t.test(answer, async child => {
    const A = U41.manager('A', 410), B = U41.manager('B', 411);
    const f = U41.editor(child, {records:[A, B]});
    const holdA = f.hold(request => u41TargetRead(request, A));
    const old = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, 0, () => true));
    await holdA.entered;
    assert.equal(f.intent(B, 2), true);
    const revision = f.api.state.targetRevision, choice = f.api.state.pendingTarget;
    const holdB = f.hold(request => u41TargetRead(request, B));
    const newer = u41Outcome(f.api.acceptClaudeTarget(B.targetRef, revision, () => true));
    await holdB.entered;
    const controller = f.api.state.targetValidationAbort, reads = f.requests.length;
    const mismatch = await u41Outcome(f.api.acceptClaudeTarget(A.targetRef, revision, () => true));
    assert.equal(mismatch.error?.superseded, true, 'A mismatched restoration is superseded before another validation is aborted');
    assert.equal(f.requests.length, reads);
    assert.equal(controller.signal.aborted, false);
    if (answer === 'success') holdA.release();
    else holdA.reject(Error('A authority transport failed after the newer press'));
    const displaced = await old;
    assert.equal(displaced.error?.superseded, true);
    assert.equal(displaced.error.message, 'a newer Manager choice won; not applied');
    assert.equal(f.api.state.claudeTarget, null);
    assert.equal(f.api.state.targetRevision, revision);
    assert.equal(f.api.state.pendingTarget, choice);
    assert.equal(f.api.state.claudeTargetError, null);
    assert.equal(f.storage.has(f.api.K.claudeTarget), false);
    holdB.release(); assert.ok((await newer).value);
    assert.equal(f.api.state.claudeTarget.targetRef, B.targetRef);
    assert.equal(f.api.state.pendingTarget, null);
  });
});

test('U41 P1 · the bridge records the choice and retires A without authority', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  assert.equal(typeof f.ctx.opcTargetIntent, 'function', 'The bridge exists immediately after script evaluation, before main or initialization');
  const bridge = f.ctx.opcTargetIntent;
  for (const bad of [undefined, null, false, 0, 'choice', {},
    {clientId:'', selectionRevision:1, target:U41.intentOf(B)},
    {clientId:'x'.repeat(129), selectionRevision:1, target:U41.intentOf(B)},
    ...[0, -1, 1.5, Number.MAX_SAFE_INTEGER + 1].map(selectionRevision =>
      ({clientId:'frame', selectionRevision, target:U41.intentOf(B)})),
    {clientId:'frame', selectionRevision:1, target:{backend:'claude', targetRef:'short'}},
    {clientId:'frame', selectionRevision:1, target:{backend:'claude', targetRef:'T'.repeat(65)}},
    {clientId:'frame', selectionRevision:1, target:{backend:'opencode', sessionId:'ses_bad!'}},
    {clientId:'frame', selectionRevision:1, target:{backend:'opencode', sessionId:'ses_a'}},
    {clientId:'frame', selectionRevision:1, target:{backend:'opencode', sessionId:'ses_' + 'a'.repeat(65)}},
    {clientId:'frame', selectionRevision:1, target:{backend:'other', targetRef:B.targetRef}}]) {
    const before = [...f.storage], revision = f.api.state.targetRevision;
    assert.doesNotThrow(() => assert.equal(bridge(bad), false));
    assert.equal(f.api.state.pendingTarget, null);
    assert.deepEqual([...f.storage], before); assert.equal(f.api.state.targetRevision, revision);
  }
  for (const target of [{backend:'claude', targetRef:'T'.repeat(24)},
    {backend:'claude', targetRef:'T'.repeat(64)},
    {backend:'opencode', sessionId:'ses_' + 'a'.repeat(8)},
    {backend:'opencode', sessionId:'ses_' + 'a'.repeat(64)}]) {
    const clientId = 'c'.repeat(128), selectionRevision = Number.MAX_SAFE_INTEGER;
    assert.equal(bridge({clientId, selectionRevision, target}), true,
      'The specified upper client and revision bounds and target length boundaries remain usable');
    assert.deepEqual(U41.copy(f.api.state.pendingTarget.target), target);
    assert.equal(bridge({clientId, selectionRevision, target:null}), true);
    assert.equal(f.api.state.pendingTarget, null);
  }
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.box.value = '  Unsent words 雪\nsecond paragraph  '; f.api.saveDraft();
  const stored = [...f.storage], revision = f.api.state.targetRevision, reads = f.requests.length;
  const input = {backend:'claude', targetRef:B.targetRef};
  assert.equal(bridge({clientId:'frame', selectionRevision:3, target:input}), true);
  const choice = f.api.state.pendingTarget;
  assert.deepEqual(U41.copy(choice), {clientId:'frame', selectionRevision:3,
    target:input, failed:null, retry:null});
  assert.notEqual(choice.target, input);
  input.targetRef = A.targetRef;
  assert.equal(choice.target.targetRef, B.targetRef);
  assert.equal(f.api.state.claudeTarget, null); assert.equal(f.api.state.claudeTargetHint, null);
  assert.equal(f.api.state.ocManagerTarget, null); assert.equal(f.api.state.targetRevision, revision);
  assert.deepEqual([...f.storage], stored); assert.equal(f.requests.length, reads);
  assert.deepEqual(u41Ack(f), []); assert.equal(f.box.value, '  Unsent words 雪\nsecond paragraph  ');
  assert.equal(bridge({clientId:'frame', selectionRevision:2, target:U41.intentOf(A)}), false);
  assert.equal(bridge({clientId:'frame', selectionRevision:2, target:null}), false);
  assert.equal(bridge({clientId:'other', selectionRevision:3, target:null}), false);
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(bridge({clientId:'frame', selectionRevision:3, target:null}), true);
  assert.equal(choice.failed, 'Target not applied: the selected Manager did not validate');
  assert.equal(f.api.state.pendingTarget, null);
  assert.equal(f.api.state.nativeTargetStatus, choice.failed);
  await f.api.acceptClaudeTarget(A.targetRef, revision, () => true);
  const authority = f.api.state.claudeTarget;
  assert.equal(f.intent(A, 4), true);
  assert.equal(f.api.state.claudeTarget, authority, 'Reselecting the authority Manager records intent without revoking its authority');
  assert.equal(f.intent(null, 4), true);
  const oc = {backend:'opencode', sessionId:'ses_u41reselect001', witness:'a'.repeat(64)};
  f.api.state.ocManagerTarget = oc;
  assert.equal(f.intent(oc, 5), true);
  assert.equal(f.api.state.ocManagerTarget, oc);
});

test('U41 P1 · a restoration below the pending choice is discarded quietly', async t => {
  for (const answer of ['success', 'rejection']) await t.test(answer, async child => {
    const A = U41.manager('A', 410), B = U41.manager('B', 411);
    const storage = new Map([['pane_backend_v1', 'claude'],
      ['pane_claude_target_v1', JSON.stringify(A)]]);
    const f = U41.editor(child, {storage, records:[A, B]});
    const held = f.hold(request => u41TargetRead(request, A));
    const restoring = f.api.initializeTargetState();
    await held.entered;
    assert.equal(f.intent(B, 2), true);
    const choice = f.api.state.pendingTarget, revision = f.api.state.targetRevision;
    const status = f.el('status').textContent, native = f.api.state.nativeTargetStatus;
    if (answer === 'success') held.release(); else held.reject(Error('The saved A read failed late'));
    await restoring;
    assert.equal(f.api.state.pendingTarget, choice); assert.equal(f.api.state.claudeTarget, null);
    assert.equal(f.api.state.targetRevision, revision); assert.equal(f.api.state.claudeTargetError, null);
    assert.equal(f.el('status').textContent, status); assert.equal(f.api.state.nativeTargetStatus, native);
    assert.equal(f.requests.some(request => request.path === '/api/claude/sessions'), false);
    // A recovery hint is permitted direct-state test setup; recovery itself stays real.
    f.api.state.claudeTargetHint = A;
    const count = f.requests.length; await f.api.recoverClaudeTarget();
    assert.equal(f.requests.length, count, 'Recovery does not discover below a pending choice');
    assert.equal(f.api.state.pendingTarget, choice);
  });
});

// T42 ports the P1 piece check's withdrawal and reselect schedules. The real owners run;
// only the existing fixture's transport holds or rejects their reads.
const u41TargetSnapshot = f => ({
  authority:f.api.state.ocManagerTarget ? U41.intentOf(f.api.state.ocManagerTarget) :
    f.api.state.claudeTarget ? U41.intentOf(f.api.state.claudeTarget) : null,
  revision:f.api.state.targetRevision, nativeStatus:f.api.state.nativeTargetStatus,
  targetError:f.api.state.claudeTargetError, status:f.el('status').textContent, words:f.box.value,
});

test('U41 P1 · a withdrawn choice cannot revive a Claude validation begun before it', async t => {
  for (const entry of ['direct acceptance', 'start-up restoration']) {
    await t.test('U41 P1 · Claude ' + entry, async child => {
      const A = U41.manager('A', 410), B = U41.manager('B', 411);
      const f = U41.editor(child, {records:[A, B]});
      f.box.value = '  The words belong to the newer choice 雪.  ';
      if (entry === 'start-up restoration') {
        f.storage.set(f.api.K.backend, 'claude');
        f.storage.set(f.api.K.claudeTarget, JSON.stringify(A));
      }
      assert.equal(f.api.state.pendingTarget, null);
      const held = f.hold(request => u41TargetRead(request, A));
      const flight = u41Outcome(entry === 'start-up restoration' ?
        f.api.initializeTargetState() :
        f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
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
      child.diagnostic(JSON.stringify({entry, backend:'claude', before, after,
        superseded:result.error?.superseded || false}));
      assert.deepEqual(after, before,
        'Withdrawing failed B must not publish A, move targetRevision or replace B’s failure text');
      if (entry === 'direct acceptance') assert.equal(result.error?.superseded, true);
    });
  }
});

test('U41 P1 · withdrawal discards a Claude validation begun under that choice', async t => {
  const A = U41.manager('A', 410), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 1), true);
  const held = f.hold(request => u41TargetRead(request, A));
  const flight = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
  await held.entered;
  assert.equal(f.intent(null, 1), true);
  const before = u41TargetSnapshot(f);
  held.release();
  assert.equal((await flight).error?.superseded, true);
  assert.deepEqual(u41TargetSnapshot(f), before);
});

test('U41 P1 · a newer Claude validation supersedes a rejection under the same pending choice', async t => {
  const A = U41.manager('A', 410), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 1), true);
  const choice = f.api.state.pendingTarget;
  const olderRead = f.hold(request => u41TargetRead(request, A));
  const older = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
  await olderRead.entered;
  const newerRead = f.hold(request => u41TargetRead(request, A));
  const newer = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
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

async function u41ReselectFixture(t) {
  const A = U41.manager('A', 410), f = U41.editor(t, {records:[A]});
  await f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true);
  await f.api.blockClaudeTarget(Error('The current Manager needs its existing re-check'));
  assert.ok(f.api.state.claudeReselect);
  return {A, f};
}

test('U41 P1 · a same-Manager choice discards a late reselect validation quietly', async t => {
  const {A, f} = await u41ReselectFixture(t);
  const held = f.hold(request => u41TargetRead(request, A));
  const reselecting = f.api.reselectCurrentManager();
  await held.entered;
  assert.equal(f.intent(A, 2), true);
  const before = u41TargetSnapshot(f), choice = f.api.state.pendingTarget;
  held.reject(Error('The displaced reselect validation failed late'));
  await reselecting;
  assert.deepEqual(u41TargetSnapshot(f), before);
  assert.equal(f.api.state.pendingTarget, choice);
});

test('U41 P1 · a same-Manager choice ends an earlier reselect read quietly', async t => {
  const {A, f} = await u41ReselectFixture(t);
  const held = f.hold(request => request.path === '/api/claude/sessions');
  const reselecting = f.api.reselectCurrentManager();
  await held.entered;
  assert.equal(f.intent(A, 2), true);
  const before = u41TargetSnapshot(f), choice = f.api.state.pendingTarget, reads = f.requests.length;
  held.reject(Error('The displaced reselect inventory failed late'));
  await reselecting;
  const after = u41TargetSnapshot(f);
  t.diagnostic(JSON.stringify({before, after}));
  assert.deepEqual(after, before,
    'The newer same-Manager choice must not inherit a block or status from the displaced reselect');
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.requests.length, reads,
    'The superseded reselect must not call blockClaudeTarget to start another inventory read');
});

// T43 carries the repaired P1 fence through early reads and the real launch adoption owner.
const u41EarlyClaudeRead = (phase, A) => request => phase === 'inventory' ?
  request.path === '/api/claude/sessions' :
  request.path === '/api/claude/target' && request.query.sessionRef === A.sessionRef;

test('U41 P1 · withdrawal cannot revive earlier Claude recovery or reselect reads', async t => {
  for (const owner of ['recoverClaudeTarget', 'reselectCurrentManager']) {
    for (const phase of ['inventory', 'authority']) {
      for (const completion of ['resolve', 'reject']) {
        await t.test('U41 P1 · ' + owner + ' ' + phase + ' ' + completion, async child => {
          const {A, f} = await u41ReselectFixture(child);
          f.box.value = '  Keep these words through the newer choice 雪.  ';
          const held = f.hold(u41EarlyClaudeRead(phase, A));
          const flight = f.api[owner]();
          await held.entered;
          assert.equal(f.intent(A, 2), true);
          assert.deepEqual(u41TargetSnapshot(f).authority, U41.intentOf(A),
            'The same-Manager choice keeps authority');
          assert.equal(f.intent(null, 2), true);
          const before = u41TargetSnapshot(f), reads = f.requests.length;
          if (completion === 'resolve') held.release();
          else held.reject(Error('The displaced early read failed after withdrawal'));
          await flight;
          assert.deepEqual(u41TargetSnapshot(f), before);
          assert.equal(f.requests.length, reads, 'No later authority or blocking read starts');
        });
      }
    }
  }
});

test('U41 P1 · an uninterrupted Claude recovery or reselect still publishes', async t => {
  for (const owner of ['recoverClaudeTarget', 'reselectCurrentManager']) {
    await t.test('U41 P1 · uninterrupted ' + owner, async child => {
      const {A, f} = await u41ReselectFixture(child), revision = f.api.state.targetRevision;
      f.box.value = '  Keep these words through the newer choice 雪.  ';
      await f.api[owner]();
      assert.deepEqual(u41TargetSnapshot(f).authority, U41.intentOf(A));
      assert.equal(f.api.state.targetRevision, revision + 1);
      assert.equal(f.api.state.claudeTargetError, null);
      assert.equal(f.box.value, '  Keep these words through the newer choice 雪.  ');
    });
  }
});

test('U41 P1 · ignored bridge calls do not supersede the current Claude validation', async t => {
  const A = U41.manager('A', 410), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 2), true);
  const held = f.hold(request => u41TargetRead(request, A));
  const flight = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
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

test('U41 P1 · a displaced OpenCode validation cannot abort the chosen Claude validation at entry', async t => {
  const A = {backend:'opencode', sessionId:'ses_piececheckA01',
    witness:'a'.repeat(64), title:'Manager-Session-410'};
  const B = U41.manager('B', 411), f = U41.editor(t, {records:[A, B]});
  assert.equal(f.intent(B, 2), true);
  const held = f.hold(request => u41TargetRead(request, B));
  const chosen = u41Outcome(f.api.acceptClaudeTarget(B.targetRef, f.api.state.targetRevision, () => true));
  await held.entered;
  const choice = f.api.state.pendingTarget, controller = f.api.state.targetValidationAbort;
  const before = u41TargetSnapshot(f), requests = f.requests.length;
  const rejected = await u41Outcome(f.api.acceptOpenCodeManager(A.sessionId, f.api.state.targetRevision - 1, () => true));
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

async function u41ClaudeLaunchFixture(t, opening = null) {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  f.storage.set(f.api.K.backend, 'claude');
  f.storage.set(f.api.K.claudeLaunch, JSON.stringify({
    uuid:A.uuid, name:A.title, phase:'waiting', started:Date.now(),
    ...(opening === null ? {} : {opening}),
  }));
  await f.api.initializeTargetState();
  assert.equal(f.api.state.claudeLaunch.uuid, A.uuid);
  f.box.value = '  Do not send these words to the older launch 雪.  ';
  return {A, B, f};
}

test('U41 P1 · a Claude launch adoption begun before a choice stays discarded after its withdrawal', async t => {
  for (const phase of ['inventory', 'authority']) {
    await t.test('U41 P1 · Claude launch held at ' + phase, async child => {
      const {A, B, f} = await u41ClaudeLaunchFixture(child);
      const held = f.hold(u41EarlyClaudeRead(phase, A));
      const adoption = f.api.adoptLaunchedManager();
      await held.entered;
      assert.equal(f.intent(B, 2), true);
      assert.equal(f.intent(null, 2), true);
      const before = u41TargetSnapshot(f);
      assert.equal(before.authority, null);
      held.release();
      await adoption;
      const after = u41TargetSnapshot(f);
      // Exercise the next poll before making the oracle assertions, even on the unfixed product.
      await f.api.adoptLaunchedManager();
      const afterPoll = u41TargetSnapshot(f);
      const browses = f.messages.map(message => message.data)
        .filter(message => message.type === 'browse-session' && message.uuid === A.uuid);
      child.diagnostic(JSON.stringify({phase, before, after, afterPoll, browses,
        launch:f.api.state.claudeLaunch, savedLaunch:f.storage.get(f.api.K.claudeLaunch) ?? null}));
      assert.deepEqual(after, before,
        'The older launch must not restore authority or replace the failed newer choice');
      assert.deepEqual(afterPoll, before, 'A later poll must not adopt the discarded launch');
      assert.deepEqual(browses, []);
      assert.equal(f.api.state.claudeLaunch, null);
      assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
    });
  }
});

test('U41 P1 · a Claude launch opening never reaches A after a newer choice', async t => {
  for (const phase of ['inventory', 'authority']) {
    await t.test('U41 P1 · Claude opening held at ' + phase, async child => {
      const opening = '  Saved launch opening 雪\nAn exact second paragraph Ω.  ';
      const {A, B, f} = await u41ClaudeLaunchFixture(child, opening);
      const words = f.box.value, held = f.hold(u41EarlyClaudeRead(phase, A));
      const adoption = f.api.adoptLaunchedManager();
      await held.entered;
      assert.equal(f.intent(B, 2), true);
      assert.equal(f.intent(null, 2), true);
      const before = u41TargetSnapshot(f);
      held.release();
      await adoption;
      await U41.drain();
      await f.api.adoptLaunchedManager();
      await U41.drain();
      const sentToA = f.requests.filter(request => request.path === '/api/claude/send' &&
        request.body.executionId === A.executionId && request.body.original === opening);
      const after = u41TargetSnapshot(f), returnedOpening = f.el('claude-new-sub-text').value;
      child.diagnostic(JSON.stringify({phase, before, after, sentToA,
        returnedOpening, launch:f.api.state.claudeLaunch}));
      assert.deepEqual(sentToA, [], 'The older launch opening must never be sent to A after B’s choice');
      assert.equal(returnedOpening, opening, 'The existing openingNotSent path hands back every opening byte');
      assert.equal(f.box.value, words, 'Returning the opening never overwrites the main draft');
      assert.equal(after.authority, null);
      assert.equal(after.revision, before.revision);
      assert.equal(after.nativeStatus, before.nativeStatus);
      assert.equal(f.api.state.claudeLaunch, null);
      assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
    });
  }
});

// T44 observes the real poll and adoption owners without depending on the retry's storage layout.
const u41PublishedState = f => {
  const {authority, revision, words} = u41TargetSnapshot(f);
  return {authority, revision, words};
};

test('U41 P1 · an automatic Claude retry begun before a choice stays discarded after its withdrawal', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  f.api.state.backend = 'claude';
  f.box.value = '  Keep the automatic retry words 雪.  ';
  const held = f.hold(request => u41TargetRead(request, A));
  const selecting = f.receive(f.targetMessage(A, {automatic:true}));
  await held.entered;
  held.reject(Error('A is not ready yet'));
  await selecting;
  assert.equal(f.intent(B, 2), true);
  assert.equal(f.intent(null, 2), true);
  const before = u41PublishedState(f);
  assert.equal(before.authority, null);
  await f.api.pollClaudeManager();
  const after = u41PublishedState(f);
  await f.api.pollClaudeManager();
  const afterPoll = u41PublishedState(f);
  const browses = f.messages.map(message => message.data)
    .filter(message => message.type === 'browse-session' && message.uuid === A.uuid);
  t.diagnostic(JSON.stringify({before, after, afterPoll, browses}));
  assert.deepEqual(after, before, 'The real poll must not publish the older automatic choice after B');
  assert.deepEqual(afterPoll, before, 'A further poll must leave the discarded automatic choice unpublished');
  assert.deepEqual(browses, []);
});

test('U41 P1 · a Claude launch is settled while a newer choice of another Manager is still pending', async t => {
  const {A, B, f} = await u41ClaudeLaunchFixture(t);
  const held = f.hold(u41EarlyClaudeRead('authority', A));
  const adoption = f.api.adoptLaunchedManager();
  await held.entered;
  assert.equal(f.intent(B, 2), true);
  const before = u41PublishedState(f);
  held.release();
  await adoption;
  const whilePending = u41PublishedState(f);
  const launchClearedWhilePending = f.api.state.claudeLaunch === null;
  const savedClearedWhilePending = !f.storage.has(f.api.K.claudeLaunch);
  // Preserve the pending-choice observation, then expose any later adoption after B is withdrawn.
  assert.equal(f.intent(null, 2), true);
  await f.api.adoptLaunchedManager();
  const afterPoll = u41PublishedState(f);
  const browses = f.messages.map(message => message.data)
    .filter(message => message.type === 'browse-session' && message.uuid === A.uuid);
  t.diagnostic(JSON.stringify({before, whilePending, launchClearedWhilePending,
    savedClearedWhilePending, afterPoll, browses}));
  assert.deepEqual(whilePending, before);
  assert.equal(launchClearedWhilePending, true, 'The older launch is settled while B is still pending');
  assert.equal(savedClearedWhilePending, true, 'The saved launch is cleared while B is still pending');
  assert.deepEqual(afterPoll, before, 'The next adoption attempt cannot revive the older launch');
  assert.deepEqual(browses, []);
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
});

test('U41 P1 · a choice of the launched Manager itself does not stop its Claude adoption', async t => {
  const {A, f} = await u41ClaudeLaunchFixture(t), before = u41PublishedState(f);
  const held = f.hold(u41EarlyClaudeRead('authority', A));
  const adoption = f.api.adoptLaunchedManager();
  await held.entered;
  assert.equal(f.intent(A, 2), true);
  held.release();
  await adoption;
  const after = u41PublishedState(f);
  assert.deepEqual(after.authority, U41.intentOf(A));
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.words, before.words);
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
  assert.ok(f.messages.some(message => message.data.type === 'browse-session' && message.data.uuid === A.uuid));
});

test('U41 P1 · a Claude Send reconnect rebind begun before a choice stays discarded after its withdrawal', async t => {
  const A = {...U41.manager('A', 410), lifecycle:'sleeping', state:'collected',
    capabilities:{history:true, nativeInput:false, controls:false, reconnect:true}};
  const ready = {...A, targetRef:'R'.repeat(32), generation:2, lifecycle:'live', state:'ready',
    capabilities:{history:true, nativeInput:true, controls:true, reconnect:true}};
  const B = U41.manager('B', 411), f = U41.editor(t, {records:[A, ready, B]});
  await f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true);
  f.box.value = '  The reconnect uses the ordinary Send entry 雪.  ';
  const reconnect = f.hold(request => request.path === '/api/claude/reconnect');
  reconnect.release(U41.response({...ready, previousGeneration:A.generation}));
  const rebind = f.hold(request => u41TargetRead(request, ready));
  const sending = f.api.send();
  await rebind.entered;
  const fromChoice = f.requests.length;
  assert.equal(f.intent(B, 2), true);
  assert.equal(f.intent(null, 2), true);
  const revision = f.api.state.targetRevision;
  rebind.release();
  await sending;
  const authority = u41TargetSnapshot(f).authority;
  const sendsToA = f.requests.slice(fromChoice).filter(request =>
    request.path === '/api/claude/send' && request.body.executionId === A.executionId);
  t.diagnostic(JSON.stringify({authority, revisionBefore:revision,
    revisionAfter:f.api.state.targetRevision, sendsToA}));
  assert.equal(authority, null, 'The old reconnect rebind cannot publish A after B’s choice');
  assert.equal(f.api.state.targetRevision, revision);
  assert.deepEqual(sendsToA, []);
});

// T45 drives launch clicks and startup through their real owners; only route answers are actors.
const u45AnswerOnce = (f, predicate, answer) => {
  const held = f.hold(predicate);
  held.entered.then(request => held.release(U41.response(
    typeof answer === 'function' ? answer(request) : answer)));
  return held;
};
async function u45OpeningLaunchFixture(t, backend = 'claude') {
  const B = U41.manager('B', 411);
  let L = backend === 'opencode' ? {backend:'opencode',
    sessionId:'ses_' + 'a'.repeat(12) + 'X'.repeat(14),
    witness:'a'.repeat(64), title:'Manager-Session-410'} : null;
  const f = U41.editor(t, {records:L ? [L, B] : [B]});
  f.storage.set(f.api.K.backend, 'claude');
  await f.api.initializeTargetState();
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/manager-order.js'), 'utf8'), f.ctx);
  f.box.value = '  The main draft stays with the newer Manager 雪.  ';
  f.el('manager-new-runtime').value = backend;
  f.el('claude-new-name').value = 'Manager-Session-410';
  f.el('claude-new-opening').checked = true;
  f.el('opencode-new-model').value = 'openai/fixture-model';
  f.el('opencode-new-agent').value = 'manager';
  const openingRead = f.hold(request => request.path === '/api/claude/first-messages');
  if (backend === 'claude') {
    u45AnswerOnce(f, request => request.path === '/api/claude/launch-manager', request => {
      const uuid = request.body.nativeUuid;
      L = f.register({...U41.manager('L', 410), uuid, executionId:'cc-' + uuid});
      // The dynamically registered row follows B in the fixture map: answer its exact session read,
      // rather than the generic actor's undefined-id fallback selecting B first.
      u45AnswerOnce(f, request => request.path === '/api/claude/target' &&
        request.query.sessionRef === L.sessionRef, () => U41.authority(L));
      return {...L, hostStarted:false};
    });
  } else {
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
  }
  const launching = f.api.launchNewManager();
  await openingRead.entered;
  return {f, B, openingRead, launching, launched:() => L};
}
async function u45ReleaseOpening(world) {
  world.openingRead.release(U41.response({schemaVersion:1, backend:'claude', manager:'', subSession:''}));
  await world.launching;
  await U41.drain();
  await world.f.api.pollClaudeManager();
  await U41.drain();
}
function u45SavedClaudeLaunchFixture(t) {
  const L = U41.manager('L', 410), B = U41.manager('B', 411), C = U41.manager('C', 412);
  const f = U41.editor(t, {records:[L, B, C]});
  f.storage.set(f.api.K.backend, 'claude');
  f.storage.set(f.api.K.claudeTarget, JSON.stringify(C));
  f.storage.set(f.api.K.claudeLaunch, JSON.stringify({
    uuid:L.uuid, name:L.title, phase:'waiting', started:Date.now(),
  }));
  f.box.value = '  Keep the startup draft and the newer choice 雪.  ';
  const savedTarget = f.hold(request => u41TargetRead(request, C));
  const initializing = f.api.initializeTargetState();
  return {L, B, C, f, savedTarget, initializing};
}

test('U41 P1 · a Claude launch begun before a choice stays unselected after its opening read', async t => {
  for (const settlement of ['published', 'withdrawn']) {
    await t.test('U41 P1 · Claude opening read with B ' + settlement, async child => {
      const world = await u45OpeningLaunchFixture(child), {f, B} = world;
      assert.equal(f.intent(B, 2), true);
      if (settlement === 'published') await f.receive(f.targetMessage(B));
      else assert.equal(f.intent(null, 2), true);
      const before = u41PublishedState(f);
      assert.deepEqual(before.authority, settlement === 'published' ? U41.intentOf(B) : null);
      await u45ReleaseOpening(world);
      const L = world.launched(), after = u41PublishedState(f);
      const browses = f.messages.map(message => message.data)
        .filter(message => message.type === 'browse-session' && message.uuid === L.uuid);
      child.diagnostic(JSON.stringify({settlement, before, after, browses}));
      assert.deepEqual(after, before);
      assert.deepEqual(browses, []);
    });
  }
});

test('U41 P1 · startup restores a saved Claude launch from before any choice', async t => {
  for (const settlement of ['withdrawn', 'published']) {
    await t.test('U41 P1 · saved Claude launch after B ' + settlement, async child => {
      const {L, B, C, f, savedTarget, initializing} = u45SavedClaudeLaunchFixture(child);
      await savedTarget.entered;
      assert.equal(f.intent(B, 2), true);
      if (settlement === 'withdrawn') assert.equal(f.intent(null, 2), true);
      else await f.receive(f.targetMessage(B));
      const before = u41PublishedState(f);
      assert.deepEqual(before.authority, settlement === 'withdrawn' ? null : U41.intentOf(B));
      savedTarget.release();
      await initializing;
      const afterInitialization = u41PublishedState(f);
      await f.api.pollClaudeManager();
      const afterAdoption = u41PublishedState(f);
      const browses = f.messages.map(message => message.data).filter(message =>
        message.type === 'browse-session' && [C.uuid, L.uuid].includes(message.uuid));
      child.diagnostic(JSON.stringify({settlement, before, afterInitialization, afterAdoption,
        browses, launchCleared:f.api.state.claudeLaunch === null,
        savedLaunchCleared:!f.storage.has(f.api.K.claudeLaunch)}));
      assert.deepEqual(afterInitialization, before, 'The old saved target cannot publish after B');
      assert.deepEqual(afterAdoption, before, 'Deferred launch restoration must retain its startup origin');
      assert.deepEqual(browses, []);
      assert.equal(f.api.state.claudeLaunch, null);
      assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
    });
  }
});

test('U41 P1 · a restored Claude launch is still adopted after a startup choice of its own Manager', async t => {
  const {L, f, savedTarget, initializing} = u45SavedClaudeLaunchFixture(t);
  const before = u41PublishedState(f);
  await savedTarget.entered;
  assert.equal(f.intent(L, 2), true);
  savedTarget.release();
  await initializing;
  await f.api.pollClaudeManager();
  const after = u41PublishedState(f);
  assert.deepEqual(after.authority, U41.intentOf(L));
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.words, before.words);
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
  assert.equal(f.messages.filter(message => message.data.type === 'browse-session' &&
    message.data.uuid === L.uuid).length, 1);
});

test('U41 P1 · an uninterrupted startup still adopts a restored Claude launch', async t => {
  const {L, f, savedTarget, initializing} = u45SavedClaudeLaunchFixture(t);
  const before = u41PublishedState(f);
  await savedTarget.entered;
  savedTarget.release();
  await initializing;
  await f.api.pollClaudeManager();
  const after = u41PublishedState(f);
  assert.deepEqual(after.authority, U41.intentOf(L));
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.words, before.words);
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
  assert.equal(f.messages.filter(message => message.data.type === 'browse-session' &&
    message.data.uuid === L.uuid).length, 1);
});

// T46 uses the page's startup and launch entries, with only inert transport supplied.
async function u46NativeStartupLaunch(t, settlement, finishStartupFirst = false, opening = null) {
  const A = U41.manager('A', 410), B = U41.manager('B', 411), L = U41.manager('L', 409);
  const f = U41.editor(t, {records:[A, B, L]});
  f.storage.set(f.api.K.backend, 'claude');
  f.storage.set(f.api.K.claudeTarget, JSON.stringify(A));
  if (opening !== null) f.storage.set(f.api.K.claudeLaunch, JSON.stringify({
    uuid:L.uuid, name:L.title, phase:'waiting', started:Date.now(), opening,
  }));
  f.box.value = '  Keep this unrelated startup draft 雪.  ';
  const saved = f.hold(request => u41TargetRead(request, A));
  const initializing = f.api.initializeTargetState();
  const savedRequest = await saved.entered;
  if (settlement) {
    assert.equal(f.intent(B, 2), true);
    if (settlement === 'published') await f.receive(f.targetMessage(B));
    else assert.equal(f.intent(null, 2), true);
  }
  const before = u41PublishedState(f);
  if (finishStartupFirst) { saved.release(); await initializing; }
  f.el('manager-new-runtime').value = 'claude';
  const response = f.hold(request => request.path === '/api/claude/launch-manager');
  const launching = f.api.launchNewManager({name:'Manager-Session-413', opening:''});
  const request = await response.entered;
  const C = {...U41.manager('C', 413), uuid:request.body.nativeUuid,
    executionId:'cc-' + request.body.nativeUuid};
  f.register({...C, state:'initializing', lifecycle:'pending',
    capabilities:{history:true, nativeInput:false, controls:false, reconnect:true}});
  response.release(U41.response({...C, hostStarted:false}));
  await launching;
  await U41.drain();
  const savedReadAbortedBeforeRelease = savedRequest.signal.aborted;
  if (!finishStartupFirst) { saved.release(); await initializing; }
  f.register(C);
  u45AnswerOnce(f, request => request.path === '/api/claude/target' &&
    request.query.sessionRef === C.sessionRef, () => U41.authority(C));
  await f.api.pollClaudeManager();
  await U41.drain();
  const after = u41PublishedState(f);
  const browses = f.messages.map(message => message.data)
    .filter(message => message.type === 'browse-session' && message.uuid === C.uuid);
  t.diagnostic(JSON.stringify({settlement, finishStartupFirst, before, after, browses,
    savedReadAbortedBeforeRelease, launchCleared:f.api.state.claudeLaunch === null,
    savedLaunchCleared:!f.storage.has(f.api.K.claudeLaunch),
    returnedOpening:f.el('claude-new-sub-text').value}));
  return {f, C, L, before, after, browses};
}

test('U41 P1 · a Claude launch begun during startup keeps its own fence', async t => {
  for (const settlement of ['withdrawn', 'published']) {
    await t.test('U41 P1 · Claude launch during startup after B ' + settlement, async child => {
      const {f, C, before, after, browses} = await u46NativeStartupLaunch(child, settlement);
      assert.deepEqual(after.authority, U41.intentOf(C),
        'No choice followed the new launch, so startup must not cancel its adoption');
      assert.equal(after.revision, before.revision + 1);
      assert.equal(after.words, before.words);
      assert.equal(browses.length, 1);
      assert.equal(f.api.state.claudeLaunch, null);
      assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
    });
  }
});

test('U41 P1 · a Claude launch begun after startup completes is adopted', async t => {
  for (const settlement of ['withdrawn', 'published']) {
    await t.test('U41 P1 · Claude launch after startup and B ' + settlement, async child => {
      const {f, C, before, after, browses} = await u46NativeStartupLaunch(child, settlement, true);
      assert.deepEqual(after.authority, U41.intentOf(C));
      assert.equal(after.revision, before.revision + 1);
      assert.equal(after.words, before.words);
      assert.equal(browses.length, 1);
      assert.equal(f.api.state.claudeLaunch, null);
      assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
    });
  }
});

test("U41 P1 · a launch during startup hands back the earlier page's opening", async t => {
  const opening = '  The earlier page’s opening 雪\nKeep every word and space.  ';
  const {f, C, L, before, after, browses} = await u46NativeStartupLaunch(t, null, false, opening);
  assert.equal(f.el('claude-new-sub-text').value, opening,
    'Starting a replacement launch must hand back the earlier page’s opening');
  assert.deepEqual(after.authority, U41.intentOf(C));
  assert.equal(after.revision, 1);
  assert.equal(after.words, before.words);
  assert.equal(browses.length, 1);
  assert.equal(f.messages.filter(message => message.data.type === 'browse-session' &&
    message.data.uuid === L.uuid).length, 0);
  assert.equal(f.api.state.claudeLaunch, null);
  assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
});

test('U41 P2 · a failed target-message choice cannot revive a launch begun before it', async t => {
  for (const backend of ['claude', 'opencode']) {
    await t.test('U41 P2 · ' + (backend === 'claude' ? 'Claude' : 'OpenCode') +
      ' launch after a failed target-message choice', async child => {
      const world = await u45OpeningLaunchFixture(child, backend), {f, B} = world;
      const validation = f.hold(request => u41TargetRead(request, B));
      const choosing = f.receive(f.targetMessage(B));
      await validation.entered;
      validation.reject(Error('The target-message Manager is not ready'));
      await choosing;
      const before = u41PublishedState(f);
      assert.equal(before.authority, null);
      await u45ReleaseOpening(world);
      const L = world.launched(), after = u41PublishedState(f);
      const browses = f.messages.map(message => message.data).filter(message =>
        message.type === 'browse-session' && message.uuid === L.uuid ||
        message.type === 'browse-opencode' && message.sessionId === L.sessionId);
      const settled = backend === 'opencode' ? f.api.openCodeManagerApi().entries('launch')[0] : null;
      child.diagnostic(JSON.stringify({backend, before, after, browses,
        launchCleared:f.api.state.claudeLaunch === null,
        savedLaunchCleared:!f.storage.has(f.api.K.claudeLaunch),
        openCodeLaunch:settled ? U41.copy(settled) : null}));
      assert.deepEqual(after, before, 'A failed target-message choice must still supersede the earlier launch');
      assert.deepEqual(browses, []);
      if (backend === 'claude') {
        assert.equal(f.api.state.claudeLaunch, null);
        assert.equal(f.storage.has(f.api.K.claudeLaunch), false);
      } else {
        assert.equal(settled.adopted, true);
        assert.equal(typeof settled.notSelected, 'string');
        assert.ok(settled.notSelected.trim());
      }
    });
  }
});

test('U41 P2 · a target from an older choice after a newer press is refused as superseded', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.box.value = 'Words for the new choice'; f.api.draftChanged();
  assert.equal(f.intent(B, 2), true);
  const choice = f.api.state.pendingTarget, revision = f.api.state.targetRevision;
  const draftRevision = f.api.state.draftRevision, reads = f.requests.length;
  const status = f.el('status').textContent, native = f.api.state.nativeTargetStatus;
  await f.receive(f.targetMessage(A, {automatic:true}));
  assert.deepEqual(u41Ack(f).map(({applied, reason}) => ({applied, reason})),
    [{applied:false, reason:'a newer Manager choice won; not applied'}]);
  assert.equal(f.requests.length, reads); assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.api.state.targetRevision, revision); assert.equal(f.api.state.draftRevision, draftRevision);
  assert.equal(f.api.state.claudeTargetError, null); assert.equal(f.api.state.claudeTarget, null);
  assert.equal(f.el('status').textContent, status); assert.equal(f.api.state.nativeTargetStatus, native);
});

test('U41 P2 · a failed automatic Claude choice is retried through pendingTarget and ACKed once valid', async t => {
  const B = U41.manager('B', 411), f = U41.editor(t, {records:[B]});
  f.api.state.backend = 'claude'; f.box.value = 'Keep the retry words 雪';
  assert.equal(f.intent(B), true);
  const choice = f.api.state.pendingTarget, held = f.hold(request => u41TargetRead(request, B));
  const selecting = f.receive(f.targetMessage(B, {automatic:true}));
  await held.entered; held.release(U41.response({error:'The target read is temporarily unavailable'}, 503)); await selecting;
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(choice.failed, 'Connecting · checking the selected Manager again; draft retained');
  assert.equal(choice.retry.ref, B.targetRef); assert.equal(typeof choice.retry.current, 'function');
  assert.equal(u41Ack(f).length, 1); assert.equal(u41Ack(f)[0].pending, true);
  await f.api.pollClaudeManager();
  assert.equal(f.api.state.pendingTarget, null); assert.equal(f.api.state.claudeTarget.targetRef, B.targetRef);
  assert.deepEqual(u41Ack(f).map(ack => ack.applied), [false, true]);
  await f.api.pollClaudeManager();
  assert.equal(u41Ack(f).length, 2, 'A settled retry emits its final ACK only once');
  assert.equal(f.posts.length, 0); assert.equal(f.box.value, 'Keep the retry words 雪');
});

test('U41 P2 · a bridge-less target records its choice and a newer target replaces a failed one', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  const held = f.hold(request => u41TargetRead(request, A));
  const choosing = f.receive(f.targetMessage(A, {automatic:true}));
  await held.entered;
  const choice = f.api.state.pendingTarget;
  assert.ok(choice, 'E6 records a bridge-less choice while its actual validation GET is pending');
  assert.equal(choice.selectionRevision, null); assert.deepEqual(U41.copy(choice.target), U41.intentOf(A));
  held.release(U41.response({error:'A did not validate'}, 503)); await choosing;
  assert.ok(choice.failed); assert.equal(f.api.state.pendingTarget, choice);
  await f.receive(f.targetMessage(B));
  assert.equal(f.api.state.pendingTarget, null); assert.equal(f.api.state.claudeTarget.targetRef, B.targetRef);
  const authority = f.api.state.claudeTarget, again = f.hold(request => u41TargetRead(request, B));
  const reselect = f.receive(f.targetMessage(B)); await again.entered;
  assert.equal(f.api.state.pendingTarget.selectionRevision, null);
  assert.equal(f.api.state.claudeTarget, authority);
  again.release(); await reselect;
  const revision = f.api.state.targetRevision, count = f.requests.length;
  await f.receive(f.targetMessage(A, {targetRevision:revision - 1}));
  assert.equal(f.api.state.pendingTarget, null); assert.equal(f.api.state.claudeTarget.targetRef, B.targetRef);
  assert.equal(f.api.state.targetRevision, revision); assert.equal(f.requests.length, count);
  const negative = f.targetMessage(A), ackCount = u41Ack(f).length;
  for (const event of [{data:negative}, {data:negative, source:{}, origin:f.origin},
    {data:negative, source:f.child, origin:'http://wrong-origin'},
    {data:{...negative, body:'forbidden'}, source:f.child, origin:f.origin},
    {data:{...negative, editorId:'another-editor'}, source:f.child, origin:f.origin}])
    await f.api.handleTargetMessage(event);
  assert.equal(f.requests.length, count); assert.equal(u41Ack(f).length, ackCount);
  const duplicate = f.targetMessage(A);
  duplicate.actionRevision = f.api.state.targetActions.get(duplicate.clientId);
  await f.receive(duplicate);
  assert.equal(u41Ack(f).at(-1).reason, 'old action; not applied');
  while (f.api.state.targetActions.size < 32) {
    const clientId = 'u41-preserved-client-' + f.api.state.targetActions.size;
    await f.receive({...f.targetMessage(A, {targetRevision:revision - 1}), clientId});
  }
  await f.receive({...f.targetMessage(A), clientId:'u41-client-over-the-existing-limit'});
  assert.equal(u41Ack(f).at(-1).reason, 'editor client limit; reload history');
  assert.equal(f.api.state.targetActions.size, 32);
  assert.equal(f.api.state.claudeTarget.targetRef, B.targetRef);
  assert.equal(f.requests.length, count);
});

test('U41 P4 · a manual Use as Send target press is the newest choice through the bridge', async t => {
  const f = await U41.frame(t), e = U41.editor(t, {records:[f.A, f.B]});
  await e.api.acceptClaudeTarget(f.A.targetRef, 0, () => true);
  const linked = U41.connect(e, f);
  await f.api.browse(f.A); await linked.settled();
  assert.equal(e.api.state.claudeTarget?.targetRef, f.A.targetRef);
  const held = e.hold(request => u41TargetRead(request, f.B));
  const browsing = f.api.browse(f.B);
  assert.equal(e.api.state.pendingTarget?.target.targetRef, f.B.targetRef);
  await held.entered;
  await f.api.browse(f.A, null, null, {readOnly:true});
  const previous = e.api.state.pendingTarget;
  f.el('history-target').onclick();
  assert.notEqual(e.api.state.pendingTarget, previous);
  assert.equal(e.api.state.pendingTarget?.target.targetRef, f.A.targetRef,
    'The manual press records itself in its own click task, before a target message');
  await U41.drain();
  assert.equal(e.api.state.claudeTarget?.targetRef, f.A.targetRef);
  held.release(); await browsing; await linked.settled();
  assert.equal(e.api.state.claudeTarget.targetRef, f.A.targetRef);
  assert.equal(e.posts.length, 0);
  assert.equal(e.messages.map(message => message.data).some(message =>
    message.type === 'ack' && message.applied === false && message.reason === 'old action; not applied'), false);
});

test('U41 P5 · same_task_send_after_choice_binds_b', async t => {
  const f = await U41.frame(t), e = U41.editor(t, {records:[f.A, f.B]});
  await e.api.acceptClaudeTarget(f.A.targetRef, 0, () => true);
  const linked = U41.connect(e, f), held = e.hold(request => u41TargetRead(request, f.B));
  const words = '  Same task words 雪\nThe whole second paragraph.  ';
  e.box.value = words; e.api.draftChanged();
  const browsing = f.api.browse(f.B);
  const sending = e.api.send(); // No await or message delivery between the choice and Send.
  await U41.drain();
  assert.equal(e.posts.some(request => request.body.executionId === f.A.executionId), false,
    'A Send after B was chosen must never post to A in the discovery gap');
  assert.equal(e.api.state.pendingTarget?.target.targetRef, f.B.targetRef);
  assert.equal(e.el('send-btn').disabled, false, 'Validation of a new choice does not disable Send');
  await held.entered; held.release();
  await browsing; await linked.settled(); await sending;
  assert.equal(e.posts.length, 1); assert.equal(e.posts[0].body.targetRef, f.B.targetRef);
  assert.equal(e.posts[0].body.original, words); assert.equal(e.posts[0].body.submitted, words.trim());
});

test('U41 P5 · pending_b_send_waits_then_sends_or_keeps_words', async t => {
  for (const mode of ['success', 'failure', 'automatic failure', 'draft edit']) await t.test(mode, async child => {
    const A = U41.manager('A', 410), B = U41.manager('B', 411);
    const f = U41.editor(child, {records:[A, B]});
    await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
    const words = '  Exact pending words 雪\nParagraph two Ω.  ';
    f.box.value = words; f.api.draftChanged();
    assert.equal(f.intent(B), true);
    const held = f.hold(request => u41TargetRead(request, B));
    const selecting = f.receive(f.targetMessage(B, {automatic:mode === 'automatic failure'}));
    await held.entered;
    let finished = false;
    const send = f.api.send().then(value => { finished = true; return value; });
    await f.api.send(); await U41.drain();
    assert.equal(finished, false, 'Send waits for this choice instead of returning a connecting refusal');
    assert.equal(f.el('send-btn').disabled, false); assert.equal(f.posts.length, 0);
    assert.equal(f.el('status').textContent, 'Waiting for the selected Manager to be confirmed; this Send goes there · draft retained');
    if (mode === 'draft edit') { f.box.value = words + '\nMore dictation.'; f.api.draftChanged(); }
    if (mode.includes('failure')) held.release(U41.response({error:'B validation failed'}, 503));
    else held.release();
    await selecting; const result = await send;
    if (mode === 'success') {
      assert.equal(f.posts.length, 1); assert.equal(f.posts[0].body.targetRef, B.targetRef);
      assert.equal(f.posts[0].body.original, words);
    } else {
      assert.equal(f.posts.length, 0);
      assert.equal(f.box.value, mode === 'draft edit' ? words + '\nMore dictation.' : words);
      assert.ok(result?.reason);
      assert.match(f.el('status').textContent, mode === 'draft edit' ?
        /The draft changed while the Manager was being confirmed; Send again · draft retained/ :
        /Not sent: the selected Manager is not confirmed .* · draft retained/);
      if (mode === 'automatic failure') {
        await f.api.pollClaudeManager();
        assert.equal(f.api.state.claudeTarget.targetRef, B.targetRef);
        assert.equal(f.posts.length, 0, 'A later retry never resurrects the stopped Send');
      }
    }
  });
});

test('U41 P5 · repeated A→B→A choices send only to the newest', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  const oldARead = f.hold(request => u41TargetRead(request, A));
  const oldA = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true, true));
  await oldARead.entered;
  assert.equal(f.intent(B, 2), true);
  const readB = f.hold(request => u41TargetRead(request, B));
  const choosingB = f.receive(f.targetMessage(B, {automatic:true})); await readB.entered;
  const words = 'Words remain bound to the chosen object 雪'; f.box.value = words;
  const sendB = f.api.send();
  assert.equal(f.intent(A, 3), true); await U41.drain();
  assert.ok((await sendB)?.reason); assert.equal(f.posts.length, 0); assert.equal(f.box.value, words);
  const sendA = f.api.send();
  await f.receive(f.targetMessage(A)); await sendA;
  const revision = f.api.state.targetRevision;
  assert.equal(f.posts.length, 1); assert.equal(f.posts[0].body.targetRef, A.targetRef);
  readB.release(); oldARead.reject(Error('Old A rejected after the final A choice'));
  await choosingB; assert.equal((await oldA).error?.superseded, true);
  assert.equal(f.api.state.targetRevision, revision); assert.equal(f.api.state.claudeTarget.targetRef, A.targetRef);
  assert.equal(f.api.state.claudeTargetError, null); assert.equal(f.posts.length, 1);
});

test('U41 P5 · a pane restart while B is pending keeps the words', async t => {
  const B = U41.manager('B', 411), f = U41.editor(t, {records:[B]});
  f.api.state.backend = 'claude'; f.box.value = '  Words across a pane restart 雪  ';
  assert.equal(f.intent(B), true);
  const held = f.hold(request => u41TargetRead(request, B));
  const selecting = f.receive(f.targetMessage(B, {automatic:true})); await held.entered;
  const send = f.api.send(); await U41.drain();
  assert.match(f.el('status').textContent, /^Waiting for the selected Manager/);
  held.release(U41.response({schemaVersion:1, backend:'claude', status:'stale',
    error:'host handle expired after the fixture pane restart'}, 409));
  await selecting; assert.ok((await send)?.reason);
  assert.equal(f.posts.length, 0); assert.equal(f.box.value, '  Words across a pane restart 雪  ');
  assert.match(f.el('status').textContent, /selected Manager is not confirmed.*draft retained/);
  await f.api.pollClaudeManager();
  assert.equal(f.posts.length, 0, 'Revalidation is never an automatic resend');
});

test('U41 P5 · the older-Manager move sends through the bound wait', async t => {
  for (const mode of ['draft', 'go']) await t.test(mode, async child => {
    const f = await U41.frame(child), e = U41.editor(child, {records:[f.A, f.B], older:true});
    await e.api.acceptClaudeTarget(f.A.targetRef, 0, () => true);
    const linked = U41.connect(e, f), held = e.hold(request => u41TargetRead(request, f.B));
    assert.equal(f.api.currentManager({executionId:f.A.executionId})?.id, f.B.executionId,
      'The fixture current Manager is the real frame lookup of B');
    e.box.value = mode === 'draft' ? '  Move these unsent words 雪  ' : '';
    e.ctx.document.activeElement = e.box;
    let finished = false;
    const moving = e.api.moveToCurrentManager().then(value => { finished = true; return value; });
    await U41.drain();
    if (mode === 'draft') {
      assert.match(e.el('status').textContent, /^Waiting for the selected Manager/,
        'The move reaches ordinary Send now, not a separate selection polling helper');
      assert.equal(finished, false); assert.equal(e.posts.length, 0);
    } else {
      assert.equal(finished, true, 'Empty Go returns after opening the pending choice, without waiting for validation');
      assert.equal(e.posts.length, 0);
    }
    assert.equal(e.api.state.pendingTarget?.target.targetRef, f.B.targetRef);
    await held.entered; held.release(); await linked.settled(); await moving;
    assert.equal(e.api.state.claudeTarget.targetRef, f.B.targetRef);
    assert.equal(e.posts.length, mode === 'draft' ? 1 : 0);
    if (mode === 'draft') assert.equal(e.posts[0].body.original, '  Move these unsent words 雪  ');
  });
});

// T49 drives the actual button/key owner across the real background structure pass.
// Correct product passes each red by retaining the press's destination, not by refusing a healthy pending choice.
test('U41 P5 · a Send pressed under pending B stops when C is chosen during the structure wait', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411), C = U41.manager('C', 412);
  const f = U41.editor(t, {records:[A, B, C]}), drafts = U41.withDrafts(f);
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.storage.set(f.api.K.nativeNoContext, 'true');
  const words = '  Send pressed for B must not silently become a Send to C 雪.\nKeep this paragraph Ω.  '.repeat(5);
  f.box.value = words; f.api.draftChanged();
  const structure = U41.backgroundStructure(f);
  t.after(structure.release);
  structure.start(drafts.activeId()); await structure.entered;
  assert.equal(f.intent(B), true);
  const heldB = f.hold(request => u41TargetRead(request, B));
  const selectingB = f.receive(f.targetMessage(B)); await heldB.entered;
  const sending = structure.send(); // The real sendWithStructure used by the button and keys.
  await U41.drain();
  assert.equal(f.posts.length, 0);
  assert.equal(structure.gate.pending()?.phase, 'structure');
  assert.equal(f.intent(C, 2), true);
  await f.receive(f.targetMessage(C));
  assert.equal(f.api.state.claudeTarget?.targetRef, C.targetRef);
  assert.equal(f.posts.length, 0, 'Publishing C does not itself dispatch the waiting words');
  structure.release();
  const outcome = await sending;
  heldB.release(); await selectingB;
  t.diagnostic(JSON.stringify({pressedChoice:B.targetRef, finalAuthority:f.api.state.claudeTarget?.targetRef,
    posts:f.posts.map(request => ({targetRef:request.body.targetRef, original:request.body.original})),
    outcome, draft:f.box.value, status:f.el('status').textContent}));
  // Ruling 3 (a), (b): the captured B choice was replaced, so this Send stops and keeps its words.
  assert.equal(f.posts.length, 0, 'A newer choice must stop this Send, not silently retarget it');
  assert.equal(outcome?.reason, 'The Manager choice changed; check it and Send again · draft retained');
  assert.equal(f.box.value, words);
  assert.equal(f.el('status').textContent, 'The Manager choice changed; check it and Send again · draft retained');
});

test('U41 P5 · a Send pressed under pending B stays stopped when B fails during the structure wait and a retry validates it', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]}), drafts = U41.withDrafts(f);
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.storage.set(f.api.K.nativeNoContext, 'true');
  const words = '  A failed choice keeps these words and stops this Send 雪.\nKeep this paragraph Ω.  '.repeat(5);
  f.box.value = words; f.api.draftChanged();
  const structure = U41.backgroundStructure(f);
  t.after(structure.release);
  structure.start(drafts.activeId()); await structure.entered;
  assert.equal(f.intent(B), true);
  const choice = f.api.state.pendingTarget, heldB = f.hold(request => u41TargetRead(request, B));
  const selecting = f.receive(f.targetMessage(B, {automatic:true})); await heldB.entered;
  const sending = structure.send();
  await U41.drain();
  assert.equal(structure.gate.pending()?.phase, 'structure');
  heldB.release(U41.response({error:'The inert B validation failed'}, 503));
  await selecting;
  const failure = choice.failed;
  assert.ok(failure, 'The bound B choice really failed before its automatic retry');
  assert.equal(f.posts.length, 0); assert.equal(f.box.value, words);
  await f.api.pollClaudeManager();
  assert.equal(f.api.state.claudeTarget?.targetRef, B.targetRef);
  assert.equal(f.api.state.pendingTarget, null);
  assert.equal(f.posts.length, 0, 'The retry itself remains read-only');
  structure.release();
  const outcome = await sending;
  t.diagnostic(JSON.stringify({failure,
    posts:f.posts.map(request => ({targetRef:request.body.targetRef, original:request.body.original})),
    outcome, draft:f.box.value, status:f.el('status').textContent}));
  // Ruling 3 (b): remembering that this choice failed stops the old Send even after a successful retry.
  assert.equal(f.posts.length, 0, 'A later retry must not resurrect the Send pressed under the failed choice');
  const reason = 'Not sent: the selected Manager is not confirmed (' + failure + ') · draft retained';
  assert.equal(outcome?.reason, reason);
  assert.equal(f.box.value, words);
  assert.equal(f.el('status').textContent, reason);
});

test('U41 P5 · a Send pressed under pending B with no structure pass goes to B', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  U41.withDrafts(f);
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  const words = '  The ordinary pending B control 雪.\nEvery word goes once Ω.  ';
  f.box.value = words; f.api.draftChanged();
  const structure = U41.backgroundStructure(f);
  t.after(structure.release);
  assert.equal(structure.lane.running(), null, 'No structure pass is running in this control');
  assert.equal(f.intent(B), true);
  const heldB = f.hold(request => u41TargetRead(request, B));
  const selecting = f.receive(f.targetMessage(B)); await heldB.entered;
  const sending = structure.send();
  await U41.drain();
  assert.equal(f.posts.length, 0, 'The Send waits for B to validate, with no structure pass needed');
  assert.equal(f.box.value, words);
  heldB.release(); await selecting; await sending;
  assert.equal(f.posts.length, 1);
  assert.equal(f.posts[0].body.targetRef, B.targetRef);
  assert.equal(f.posts[0].body.original, words);
  assert.equal(f.posts[0].body.submitted, words.trim());
  assert.equal(f.box.value, '');
});

test("U41 P5 · a Send pressed under A's authority stops when B is chosen during the structure wait", async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]}), drafts = U41.withDrafts(f);
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.storage.set(f.api.K.nativeNoContext, 'true');
  const words = '  These words were sent under A’s authority, not a later B choice 雪.\nKeep this paragraph Ω.  '.repeat(5);
  f.box.value = words; f.api.draftChanged();
  const structure = U41.backgroundStructure(f);
  t.after(structure.release);
  structure.start(drafts.activeId()); await structure.entered;
  assert.equal(f.api.state.pendingTarget, null);
  assert.equal(f.api.state.claudeTarget?.targetRef, A.targetRef);
  const sending = structure.send();
  await U41.drain();
  assert.equal(structure.gate.pending()?.phase, 'structure');
  assert.equal(f.posts.length, 0);
  assert.equal(f.intent(B), true);
  await f.receive(f.targetMessage(B));
  assert.equal(f.api.state.claudeTarget?.targetRef, B.targetRef);
  assert.equal(f.posts.length, 0);
  structure.release();
  const outcome = await sending;
  t.diagnostic(JSON.stringify({pressedAuthority:A.targetRef, finalAuthority:f.api.state.claudeTarget?.targetRef,
    posts:f.posts.map(request => ({targetRef:request.body.targetRef, original:request.body.original})),
    outcome, draft:f.box.value, status:f.el('status').textContent}));
  // Ruling 3 (a), (b): capturing A at the press and observing B's choice permits neither destination.
  assert.equal(f.posts.length, 0, 'A Send pressed for A must reach neither A nor B after B is chosen');
  assert.equal(outcome?.reason, 'The Manager choice changed; check it and Send again · draft retained');
  assert.equal(f.box.value, words);
  assert.equal(f.el('status').textContent, 'The Manager choice changed; check it and Send again · draft retained');
});

test('U41 P5 · a Send pressed under pending B goes to B when B validates during the structure wait', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]}), drafts = U41.withDrafts(f);
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.storage.set(f.api.K.nativeNoContext, 'true');
  const words = '  B validating while the pass runs still receives these exact words 雪.\nSend them once Ω.  '.repeat(5);
  f.box.value = words; f.api.draftChanged();
  const structure = U41.backgroundStructure(f);
  t.after(structure.release);
  structure.start(drafts.activeId()); await structure.entered;
  assert.equal(f.intent(B), true);
  const heldB = f.hold(request => u41TargetRead(request, B));
  const selecting = f.receive(f.targetMessage(B)); await heldB.entered;
  const sending = structure.send();
  await U41.drain();
  assert.equal(structure.gate.pending()?.phase, 'structure');
  assert.equal(f.posts.length, 0);
  heldB.release(); await selecting;
  assert.equal(f.api.state.claudeTarget?.targetRef, B.targetRef);
  assert.equal(f.api.state.pendingTarget, null);
  assert.equal(f.posts.length, 0, 'Validation alone does not skip the running structure pass');
  structure.release(); await sending;
  assert.equal(f.posts.length, 1);
  assert.equal(f.posts[0].body.targetRef, B.targetRef);
  assert.equal(f.posts[0].body.original, words);
  assert.equal(f.posts[0].body.submitted, words.trim());
  assert.equal(f.box.value, '');
});

test("U41 P5 · a Send pressed under A's authority goes to A after a same-Manager choice of A during the structure wait", async t => {
  const A = U41.manager('A', 410), f = U41.editor(t, {records:[A]}), drafts = U41.withDrafts(f);
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.storage.set(f.api.K.nativeNoContext, 'true');
  const words = '  A same-Manager choice is still A, not a different destination 雪.\nSend these words once Ω.  '.repeat(5);
  f.box.value = words; f.api.draftChanged();
  const structure = U41.backgroundStructure(f);
  t.after(structure.release);
  structure.start(drafts.activeId()); await structure.entered;
  assert.equal(f.api.state.pendingTarget, null);
  const sending = structure.send();
  await U41.drain();
  assert.equal(structure.gate.pending()?.phase, 'structure');
  assert.equal(f.intent(A), true);
  assert.equal(f.api.state.claudeTarget?.targetRef, A.targetRef, 'SD1b keeps the same Manager’s authority');
  const heldA = f.hold(request => u41TargetRead(request, A));
  const selecting = f.receive(f.targetMessage(A)); await heldA.entered;
  assert.equal(f.posts.length, 0);
  heldA.release(); await selecting;
  assert.equal(f.api.state.claudeTarget?.targetRef, A.targetRef);
  assert.equal(f.posts.length, 0, 'The reselect validates without bypassing the structure wait');
  structure.release(); await sending;
  assert.equal(f.posts.length, 1);
  assert.equal(f.posts[0].body.targetRef, A.targetRef);
  assert.equal(f.posts[0].body.original, words);
  assert.equal(f.posts[0].body.submitted, words.trim());
  assert.equal(f.box.value, '');
});

test('U41 P7 · MN1 resolved target choices leave zero eligible slots and protected records survive', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const O = {backend:'opencode', sessionId:'ses_u41retirement001',
    witness:'a'.repeat(64), title:'Manager-Session-412'};
  const storage = new Map(), f = U41.editor(t, {storage, records:[A, B, O]});
  assert.equal(f.api.state.pendingTarget, null, 'The sole pending intent slot is initialized in memory');
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  const words = '  Protected unsent words 雪\nFull second paragraph Ω.  ';
  f.box.value = words; f.api.saveDraft(); assert.equal(f.api.retainOriginal(words, 'U41 protected original'), true);
  const unresolved = {schemaVersion:1, target:U41.copy(A), messageUuid:require('node:crypto').randomUUID(),
    original:'Full unresolved receipt original 雪', submitted:'Full unresolved receipt original 雪',
    at:Date.now(), frozen:f.api.freezeRefineTarget(), acknowledged:false, uncertain:true};
  f.api.saveClaudeJournal(f.api.K.claudeSend, unresolved, true);
  const targetKeys = new Set(['pane_backend_v1', 'pane_claude_target_v1', 'pane_manager_target_v1']);
  const protectedEntries = [...storage].filter(([key]) =>
    key === f.api.K.draft || key === f.api.K.recovery || key.startsWith('pane_claude_send_v1'));
  assert.ok(protectedEntries.some(([key]) => key === f.api.K.recovery));
  assert.ok(protectedEntries.some(([key]) => key.startsWith('pane_claude_send_v1')));
  let current = f, choices = 0;
  const backendChoices = {claude:0, opencode:0};
  for (let generation = 1; generation <= 3; generation++) {
    A.generation = B.generation = generation;
    O.witness = String(generation).repeat(64);
    current.register(A); current.register(B); current.register(O);
    for (let index = 0; index < 24; index++) {
      const target = index % 3 === 0 ? O : index % 2 ? A : B;
      backendChoices[target.backend]++;
      assert.equal(current.intent(target, ++choices), true);
      const pending = current.api.state.pendingTarget;
      if (index === 0) {
        const held = current.hold(request => target.backend === 'opencode' ?
          request.path === '/api/opencode/manager' && request.query.id === target.sessionId :
          u41TargetRead(request, target));
        const accepting = current.receive(current.targetMessage(target)); await held.entered;
        assert.equal(current.api.state.pendingTarget, pending, 'An unresolved validation is protected, never retired as resolved');
        held.release(); await accepting;
      } else await current.receive(current.targetMessage(target));
      assert.equal(current.api.state.pendingTarget, null);
    }
    for (const [key, value] of protectedEntries) assert.equal(storage.get(key), value, key);
    const next = U41.editor(t, {storage, records:[A, B, O]}); next.box.value = words;
    assert.equal(next.api.state.claudeTarget, null, 'Saved target metadata alone is not live authority');
    await next.api.initializeTargetState(); current = next;
  }
  const eligible = [...storage].filter(([key]) => /target/i.test(key) && !targetKeys.has(key));
  assert.deepEqual(eligible, [], 'The total eligible resolved target-intent inventory is empty across all generations');
  for (const [key, value] of protectedEntries) assert.equal(storage.get(key), value, key);
  assert.equal(current.api.state.pendingTarget, null);
  t.diagnostic(JSON.stringify({choices, backendChoices, generations:3, reloads:3, eligibleResolvedSlots:eligible.length,
    eligibleSerializedBytes:eligible.reduce((sum, [key, value]) => sum + Buffer.byteLength(key + value), 0),
    singletonTargetKeys:[...storage].filter(([key]) => targetKeys.has(key))
      .map(([key, value]) => ({key, serializedBytes:Buffer.byteLength(value)})),
    protectedRecords:protectedEntries.map(([key, value]) => ({key, serializedBytes:Buffer.byteLength(value),
      retainedExactly:storage.get(key) === value})), allKeys:[...storage.keys()].sort()}));
});
