// Actual phone module + core, with no startup, host process, real key or inference.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u29Model = (fs.existsSync(path.join(__dirname, '../static/conversation.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8') : '');
const __u23Selection = (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8') : '');
const { pane, messageEvents, streamResponse, contentText } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const contextAsset = path.join(__dirname,'../static/context-service.js');
const contextSource = fs.existsSync(contextAsset) ? fs.readFileSync(contextAsset,'utf8') : '';
// The phone's adapter captures the shared core when the page loads. Wrap the real callWithRetry
// before that capture, so the targeted Cancel check observes actual provider calls rather than a
// second copy of the core. This is fixture instrumentation only: the adapter still calls the one core.
const CORE_CALLS = `;(function(){const core=globalThis.opcRefineCore;
  globalThis.opcRefineCore=Object.freeze({...core,callWithRetry:options=>{
    globalThis.__coreCalls.push(options);return core.callWithRetry(options);}});})();`;

function phoneFixture({hold=false,opencode=false}={}) {
  const elements = new Map(), store = new Map([['refine_anthropic_api_key', 'offline-not-a-key']]);
  const requests = [], bodies = [], urls = [], timers=new Map(), timerReads=[], coreCalls=[];
  const el = id => {
    if (!elements.has(id)) elements.set(id, { value:'', dataset:{}, style:{setProperty(){},removeProperty(){}}, textContent:'', hidden:false,
      selectionStart:0, selectionEnd:0, classList:{add(){},remove(){}}, setAttribute(name,value){this[name]=String(value);},toggleAttribute(name,force){const on=force===undefined?this[name]==null:!!force;if(on)this[name]='';else delete this[name];return on;},
      setSelectionRange(a,b){this.selectionStart=a;this.selectionEnd=b;}, querySelector(){return null;},
      replaceChildren(){}, append(){}, addEventListener(){}, removeEventListener(){},focus(){},blur(){} });
    return elements.get(id);
  };
  const pin = {leafRef:'leaf-ref-frozen', fileEpoch:'file-epoch-frozen', contextIdentity:'context-identity-frozen'};
  const target = {source:'host',role:'Manager',scope:'main',uuid:'11111111-1111-4111-8111-111111111111',
    executionId:'cc-11111111-1111-4111-8111-111111111111',generation:1,targetRef:'offline-target',backend:'claude'};
  const ocTarget={backend:'opencode',sessionId:'ses_u31phone001',witness:'a'.repeat(64),role:'Manager',
    capabilities:{send:true},title:'OpenCode Manager'};
  let text='[USER]\nQuestion 😀\n\n---\n\n[ASSISTANT]\nAnswer', boundaries, eventsMode='match', leafUuid=null, releaseProvider=null,
    releasePin=null,contextError=null,contextUnavailable=false,timerId=0,ocReads=0;
  const json = (data, status=200) => ({ok:status<400, status, text:async()=>JSON.stringify(data),json:async()=>data});
  const provider = () => streamResponse(messageEvents({stop_reason:'end_turn',content:[{type:'text',text:'clean'}],
    usage:{cache_read_input_tokens:31000,cache_creation_input_tokens:1400,cache_creation:{ephemeral_1h_input_tokens:1400}}}));
  const ctx = {URL,TextEncoder,TextDecoder,AbortController,DOMException,URLSearchParams,crypto:require('node:crypto').webcrypto,
    document:{getElementById:el,addEventListener(){},removeEventListener(){},hidden:false,
      querySelector:()=>null,querySelectorAll:()=>[],createElement:()=>el('created-'+elements.size),
      body:{classList:{add(){},remove(){}}}},
    navigator:{},window:{matchMedia:()=>({matches:true})},
    localStorage:{get length(){return store.size;},key:i=>[...store.keys()][i]??null,
      getItem:key=>store.get(key)??null,setItem:(key,value)=>store.set(key,value),removeItem:key=>store.delete(key)},
    setTimeout:(fn,ms)=>{const id=++timerId;timers.set(id,{fn,ms});return id;},
    clearTimeout(id){timers.delete(id);},setInterval(){throw new Error('phone provider has no deadline');},
    fetch:async(url,options)=>{
      urls.push(String(url));
      if(url.startsWith('/api/claude/context?')) {
        const query=new URL(url,'http://fixture').searchParams; requests.push(query);
        timerReads.push({kind:'context',budgets:[...timers.values()].map(t=>t.ms)});
        if(contextError) return json({schemaVersion:1,backend:'claude',status:'read-failure',error:contextError},502);
        return json({...target,...pin,schemaVersion:1,backend:'claude',status:'stored',targetRevision:0,
          historyMode:query.get('historyMode'),text,bytes:Buffer.byteLength(text),historyBoundaries:boundaries,leafUuid,
          ...(contextUnavailable?{status:'unavailable'}:{})});
      }
      if(url.startsWith('/api/claude/events?')) {
        timerReads.push({kind:'pin',budgets:[...timers.values()].map(t=>t.ms)});
        const query=new URL(url,'http://fixture').searchParams;
        assert.equal(query.get('targetRef'),target.targetRef);
        assert.equal(query.get('leafRef'),pin.leafRef);
        assert.equal(query.get('fileEpoch'),pin.fileEpoch);
        assert.equal(query.has('sessionRef'),false);
        assert.equal(query.has('scopeRef'),false);
        if(eventsMode==='outage') return json({error:'bad gateway'},502);
        if(eventsMode==='expired') return json({schemaVersion:1,status:'stale',error:'host handle expired; reselect'},409);
        if(eventsMode==='changed') return json({schemaVersion:1,backend:'claude',status:'changed-context',error:'an earlier message Refine read was rewritten'},409);
        if(eventsMode==='generation') return json({schemaVersion:1,backend:'claude',status:'stale-generation',error:'Manager process replaced'},409);
        if(eventsMode==='network') throw new Error('network down');
        if(eventsMode==='hang') return new Promise((_,reject)=>{ options.signal?.addEventListener('abort',()=>reject(Object.assign(new DOMException('Aborted','AbortError'))),{once:true}); });
        if(eventsMode==='later-outage') return new Promise(resolve=>{ releaseProvider=()=>resolve(json({error:'bad gateway'},502)); });
        const info={...target,...pin,leafUuid,schemaVersion:1,backend:'claude'};
        if(eventsMode==='held-success') return new Promise(resolve=>{
          releasePin=()=>{eventsMode='match';resolve(json({...info,status:'complete',events:[],targetInfo:info}));};
        });
        return json({...info,status:'complete',events:[],targetInfo:info});
      }
      if(url.startsWith('/api/opencode/context?')) {
        const q=new URL(url,'http://fixture').searchParams,history='[USER]\nOpenCode history '+(++ocReads);
        return json({schemaVersion:1,backend:'opencode',target:ocTarget,historyMode:q.get('historyMode'),text:history,
          bytes:Buffer.byteLength(history),historyBoundaries:[{id:'u1',end:history.length}],users:1,contextHash:'hash '+ocReads});
      }
      assert.equal(url,'https://api.anthropic.com/v1/messages'); bodies.push(JSON.parse(options.body));
      if(!hold) return provider();
      return new Promise(resolve=>{ releaseProvider=()=>resolve(provider()); });
    }};
  ctx.__coreCalls = coreCalls;
  vm.createContext(ctx);
  vm.runInContext(__u29Model+'\n'+__u13Reader+'\n'+read('edit-records.js')+'\n'+read('drafts.js')+'\n'+read('refine-defaults.js')+'\n'+read('refine-core.js')+'\n'+CORE_CALLS+'\n'+read('refine-settings.js')+'\n'+contextSource+
    (opencode?'\n'+read('opencode-manager.js'):'')+
    '\n'+__u23Selection+'\n'+read('structure-pass.js')+'\n'+read('dictation.js')+'\n'+read('composer-core.js')+'\n'+read('composer.js')+'\n'+read('composer-view.js')+'\n'+read('phone-composer.js')+'\n'+read('composer-delivery.js')+'\n'+read('m.js').replace(/phoneManager\.start\(\);\s*$/,'').replace('rules:{backendOf','test:{readAloudSpec},rules:{backendOf')+'\nthis.phone=phoneManager;',ctx);
  // The real shared composer and its real phone view: the box is a view of the pill, never a second
  // words store. Words enter only through ordinary public type events; completion is composer.settled().
  const composer=ctx.opcComposer.get();
  ctx.opcComposerView.mount({composer,box:'main',textarea:el('m-draft'),document:ctx.document});
  const id=composer.state().shown.main;
  ctx.phone.state.target=opencode?ocTarget:target;ctx.phone.state.selected=opencode?ocTarget.sessionId:target.executionId;
  const pill = () => composer.state().pills[id];
  const snapshot = () => { const raw=store.get('pane_composer_v1'); return raw ? JSON.parse(raw).snapshot : null; };
  const savedPill = () => (snapshot()?.pills || []).find(p => p.id === id);
  // Kept words are the one core pill and its one snapshot; the old Last-original key is gone, and the
  // only Undo is the core Undo a successful Refine leaves behind. Before a successful Refine there is none.
  const words = () => ({text:pill()?.text, undo:pill()?.undo ?? null, box:el('m-draft').value,
    saved:savedPill()?.text, savedUndo:savedPill()?.undo ?? null});
  async function run(value='raw words') {
    composer.type(id,value); el('m-draft').setSelectionRange(0,0); return ctx.phone.refine();
  }
  async function refine(value='raw words') {
    await run(value);
    await composer.settled();
    assert.equal(pill()?.text,'clean',el('m-status').textContent);
    assert.equal(pill()?.undo,value,'the core Undo holds the words a successful Refine changed');
    assert.equal(el('m-draft').value,'clean',el('m-status').textContent);
  }
  return {ctx,el,store,requests,bodies,urls,pin,target:opencode?ocTarget:target,composer,id,pill,words,run,refine,timerReads,coreCalls,
    setHistory(value,ends){text=value;boundaries=ends;},
    failContext(message){contextError=message;},
    unavailableContext(){contextUnavailable=true;},
    setEvents(mode){eventsMode=mode;},
    setLeafUuid(value){leafUuid=value;},
    releasePin(){const go=releasePin;releasePin=null;go();},
    release(){ const go=releaseProvider; releaseProvider=null; go(); },
    async untilProvider(){ for(let i=0;i<50;i++){ if(bodies.length) return; await new Promise(r=>setTimeout(r,10)); } throw new Error('provider was not called'); }
  };
}

test('phone defaults to whole history and shows the API cache counts on its completion line', async()=>{
  const f=phoneFixture(); await f.refine();
  assert.equal(f.requests[0].get('historyMode'),'whole');assert.equal(f.requests[0].has('budgetBytes'),false);
  // The phone's current completion line for a finished Refine is m.js's Last Refine line
  // (recordLastRefine -> #m-last-refine); the cache counters themselves are unchanged.
  assert.match(f.el('m-last-refine').textContent,/cache: read 31K · wrote 1\.4K/);
  assert.equal(f.bodies[0].system[0].cache_control.ttl,'1h');
  assert.equal(f.bodies[0].messages[0].content.at(-1).cache_control,undefined);
  assert.match(contentText(f.bodies[0].messages[0].content),/<chat-history>[\s\S]*Question 😀[\s\S]*<transcription>/);
});

test('phone snapshot failure leaves Refine usable and keeps Undo until storage recovers',async()=>{
  const f=phoneFixture(),raw='Words whose Undo must survive the failed save.',key='pane_composer_v1';
  f.composer.type(f.id,raw);
  const durable=f.store.get(key),write=f.ctx.localStorage.setItem;
  f.ctx.localStorage.setItem=(name,value)=>{
    if(name===key)throw new DOMException('Inert snapshot storage failure','QuotaExceededError');
    return write(name,value);
  };
  await f.refine(raw);
  assert.equal(f.pill().undo,raw);
  assert.equal(f.store.get(key),durable,'every snapshot write failed, including the completed Refine save');
  assert.match(f.el('m-status').textContent,/could not be saved for reload/);
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/send')||u.startsWith('/api/opencode/send')),false);
  assert.equal(f.store.has('pane_m_v1:original'),false,'no alternate original-words store');
  f.ctx.localStorage.setItem=write;
  f.composer.type(f.id,f.pill().text); // The ordinary unchanged input saves the existing Undo, not another copy.
  assert.equal(f.words().saved,'clean');
  assert.equal(f.words().savedUndo,raw);
});

test('phone budgeted choice is explicit and malformed cache hints cannot block unchanged prose', async()=>{
  const f=phoneFixture();f.store.set('refine_history_mode','budgeted');
  const history='[USER]\nHistory 🦊';f.setHistory(history,[{id:'bad',end:1.5}]);
  await f.refine('dictation');
  assert.equal(f.requests[0].get('historyMode'),'budgeted');assert.equal(f.requests[0].get('budgetBytes'),'51200');
  assert.ok(contentText(f.bodies[0].messages[0].content).includes(history));
  f.setHistory(history,'not a boundary list');await f.refine('more dictation');
  assert.ok(contentText(f.bodies[1].messages[0].content).includes(history));
});

const kept = (f, raw) => {
  const w=f.words(), shown=f.composer.state().shown.main === f.id;
  assert.equal(w.text, raw, 'the one core pill keeps the words');
  assert.equal(w.saved, raw, 'the one snapshot keeps the words');
  assert.equal(w.undo, null, 'no Undo exists before a successful Refine');
  assert.equal(w.savedUndo, null, 'the one snapshot has no Undo before a successful Refine');
  // A frozen pill's words are on the pill; the box moves to a fresh empty pill (core rule 3). The box is
  // only the visible surface of the pill it shows, so it is asserted exactly when it shows that pill.
  if (shown) assert.equal(w.box, raw, 'the box shows the words while it shows that pill');
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/send')), false);
};

test('phone host Refine pins the context read and still applies when only the streaming leaf UUID changes', async()=>{
  const f=phoneFixture({hold:true});
  await f.run('raw words');
  await f.untilProvider();
  assert.equal(f.urls.filter(u=>u.startsWith('/api/claude/events?')).length, 1);
  f.setLeafUuid('33333333-3333-4333-8333-333333333333');
  f.release();
  await f.composer.settled();
  assert.equal(f.pill().text, 'clean');
  assert.equal(f.words().undo, 'raw words');
  assert.equal(f.urls.filter(u=>u.startsWith('/api/claude/events?')).length, 2);
  const second=new URL(f.urls.filter(u=>u.startsWith('/api/claude/events?'))[1], 'http://fixture').searchParams;
  assert.equal(second.get('leafRef'), f.pin.leafRef);
  assert.equal(second.get('contextIdentity'), null);
});

test('a global bindManager generation change leaves Refine on its original pill and captured context', async()=>{
  const f=phoneFixture({hold:true}), raw='raw words';
  await f.run(raw);
  await f.untilProvider();
  const revision=f.ctx.phone.state.selectionRevision;
  const row={...f.target, generation:2};
  f.ctx.phone.bindManager(row);
  assert.equal(f.ctx.phone.state.selectionRevision, revision);
  assert.equal(f.ctx.phone.state.selected, f.target.executionId);
  assert.equal(f.ctx.phone.state.target.generation, 2);
  f.composer.plus('main');
  const fresh=f.composer.state().shown.main;
  f.composer.type(fresh,'Later words stay in the fresh box.');
  f.release();
  await f.composer.settled();
  assert.equal(f.requests[0].get('targetRef'),f.target.targetRef);
  assert.equal(f.target.generation,1);
  assert.equal(f.urls.filter(u=>u.startsWith('/api/claude/events?')).every(u=>
    new URL(u,'http://fixture').searchParams.get('targetRef')===f.target.targetRef),true);
  assert.match(contentText(f.bodies[0].messages[0].content),/Question 😀/);
  assert.equal(f.pill().text,'clean');
  assert.equal(f.pill().undo,raw);
  assert.equal(f.words().saved,'clean');
  assert.equal(f.composer.state().pills[fresh].text,'Later words stay in the fresh box.');
  assert.equal(f.el('m-draft').value,'Later words stay in the fresh box.');
  assert.equal(f.ctx.phone.state.target.generation,2);
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/send')||u.startsWith('/api/opencode/send')),false);
});

test('a server-reported captured generation mismatch still rejects the completed phone Refine with words kept and no Send',async()=>{
  const f=phoneFixture({hold:true}),raw='The server must still validate this captured context.';
  await f.run(raw);await f.untilProvider();
  f.setEvents('generation');f.release();await f.composer.settled();
  assert.equal(f.bodies.length,1);
  assert.equal(f.urls.filter(u=>u.startsWith('/api/claude/events?')).length,2);
  assert.notEqual(f.pill().text,'clean');
  assert.match(f.pill().note,/failed|did not apply/i);
  kept(f, raw);
});

test('phone Refine does not apply a rewritten prefix, and an events outage keeps the words', async()=>{
  for (const mode of ['changed', 'generation', 'outage', 'network']) {
    const f=phoneFixture({hold:true}), raw='raw words '+mode;
    await f.run(raw);
    await f.untilProvider();
    f.setEvents(mode);
    f.release();
    await f.composer.settled();
    assert.notEqual(f.pill().text, 'clean', mode);
    kept(f, raw);
    assert.equal(f.el('m-draft').value, raw, mode);
  }
});

test('phone Refine whose pin read fails before the provider never calls it and keeps the words', async()=>{
  const f=phoneFixture(), raw='raw words';
  f.setEvents('changed');
  await f.run(raw);
  await f.composer.settled();
  assert.equal(f.bodies.length, 0);
  assert.match(f.pill().note, /failed|did not apply/i);
  kept(f, raw);
});

test('explicit no-context Refine reads no context or events and still applies', async()=>{
  const f=phoneFixture();
  f.store.set('pane_m_v1:no_context', 'true');
  await f.refine('raw words');
  assert.equal(f.urls.some(u=>u.includes('/api/claude/context') || u.includes('/api/claude/events')), false);
  assert.equal(f.bodies.length, 1);
});

test('cancel during the pin read keeps the words and does not call the provider', async()=>{
  const f=phoneFixture(), raw='raw words';
  f.setEvents('hang');
  await f.run(raw);
  for(let i=0;i<50 && !f.urls.some(u=>u.startsWith('/api/claude/events?'));i++) await new Promise(r=>setTimeout(r,10));
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/events?')), true);
  await f.ctx.phone.refine();
  await f.composer.settled();
  assert.equal(f.bodies.length, 0);
  assert.equal(f.pill().text, raw);
  assert.match(f.pill().note, /cancelled/i);
  kept(f, raw);
});

test('a late pin outage still keeps the words', async()=>{
  const f=phoneFixture(), raw='raw words';
  f.setEvents('later-outage');
  await f.run(raw);
  for(let i=0;i<50 && !f.urls.some(u=>u.startsWith('/api/claude/events?'));i++) await new Promise(r=>setTimeout(r,10));
  f.release();
  await f.composer.settled();
  assert.equal(f.bodies.length, 0);
  kept(f, raw);
});

// [ap:RSCAUQ]: work belongs to its captured pill, not a global selection epoch.
test('selection away and back leaves Refine on its original unchanged pill and captured context', async()=>{
  const held=phoneFixture({hold:true}), raw='walk away and back';
  await held.run(raw);
  await held.untilProvider();
  const revision=held.ctx.phone.state.selectionRevision;
  held.ctx.phone.state.selected='cc-22222222-2222-4222-8222-222222222222';
  held.ctx.phone.state.selectionRevision=revision+1;
  held.ctx.phone.state.selected=held.target.executionId;
  held.ctx.phone.state.selectionRevision=revision+2;
  held.composer.plus('main');
  const fresh=held.composer.state().shown.main;
  held.composer.type(fresh,'New words in the box while Refine finishes.');
  held.release();
  await held.composer.settled();
  assert.equal(held.requests[0].get('targetRef'),held.target.targetRef);
  assert.match(contentText(held.bodies[0].messages[0].content),/Question 😀/);
  assert.equal(held.pill().text,'clean');
  assert.equal(held.pill().undo,raw);
  assert.equal(held.composer.state().pills[fresh].text,'New words in the box while Refine finishes.');
  assert.equal(held.el('m-draft').value,'New words in the box while Refine finishes.');
  assert.equal(held.urls.some(u=>u.startsWith('/api/claude/send')||u.startsWith('/api/opencode/send')),false);
});

test('a global generation change leaves RA&S on its captured pill; the existing inert refusal keeps refined words, id, destination and Undo', async()=>{
  const f=phoneFixture({hold:true}), raw='raw words';
  f.composer.type(f.id, raw);
  const pending=f.ctx.phone.refineSend('refine');
  await f.untilProvider();
  const revision=f.ctx.phone.state.selectionRevision;
  const row={...f.target, generation:2};
  f.ctx.phone.bindManager(row);
  assert.equal(f.ctx.phone.state.selectionRevision, revision);
  assert.equal(f.ctx.phone.state.selected, f.target.executionId);
  const fresh=f.composer.state().shown.main;
  assert.notEqual(fresh,f.id);
  f.composer.type(fresh,'Later words while the captured RA&S finishes.');
  f.release();
  const outcome=await pending;
  await f.composer.settled();
  assert.equal(f.requests[0].get('targetRef'),f.target.targetRef);
  assert.match(contentText(f.bodies[0].messages[0].content),/Question 😀/);
  assert.equal(f.pill().phase,'failed');
  assert.equal(f.pill().text,'clean');
  assert.equal(f.words().saved,'clean');
  assert.equal(f.pill().undo,raw);
  assert.equal(f.words().savedUndo,raw);
  assert.ok(f.pill().sendId);
  assert.equal(f.pill().to.executionId,f.target.executionId);
  assert.equal(f.pill().to.targetRef,f.target.targetRef);
  assert.equal(f.pill().to.generation,1);
  assert.equal(outcome.retainedId,f.pill().sendId);
  assert.equal(outcome.reason,f.pill().note);
  assert.match(outcome.reason,/Expected values to be strictly equal/);
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/state?')),true);
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/send')),false,'the existing inert fixture refuses readiness before delivery');
  assert.equal(f.composer.state().pills[fresh].text,'Later words while the captured RA&S finishes.');
  assert.equal(f.el('m-draft').value,'Later words while the captured RA&S finishes.');
  assert.equal(f.pill().work.some(j=>j.kind==='send'), false, 'the joined Send left the work list');
});

test('the real 409 for a handle a restarted facade no longer owns never applies and keeps the words', async()=>{
  const f=phoneFixture({hold:true}), raw='raw words';
  f.composer.type(f.id, raw);
  const pending=f.ctx.phone.refineSend('refine');
  await f.untilProvider();
  // _get_target@1846 answers an expired handle 409 'stale'; the body is server.py@2448's shape.
  f.setEvents('expired');
  f.release();
  await pending;
  await f.composer.settled();
  kept(f, raw);
  assert.equal(f.pill().work.some(j=>j.kind==='send'), false, 'the joined Send left the work list');
  assert.match(f.el('m-status').textContent, /Nothing sent/);
});

test('a Manager-list refresh rebinding the fresh row while the provider is held still applies', async()=>{
  const f=phoneFixture({hold:true});
  await f.run('raw words');
  await f.untilProvider();
  // A registered row in the real sessions shape (claude_live.py@1284): same execution, generation and
  // targetRef, all the display fields a live turn moves, none the pin compares. bindManager is the exact
  // rebind phoneLoadManagers@762 performs (the browser conversation-faults case drives the full refresh).
  const fresh={...f.target,title:'Manager-Session-901',status:'ready',state:'ready',cwd:'/w/manager-sessions',
    createdAt:'2026-11-01T00:00:00Z',lifecycle:'live',storeRef:'store-ref-1',sessionRef:'session-ref-1',
    scopes:[{label:'main',scopeRef:'scope-ref-1'}],capabilities:{nativeInput:true,controls:true,reconnect:true},
    liveState:{native_session_state:'busy',primary_turn_open:true},lastContext:{bytes:4096,turns:8}};
  f.ctx.phone.bindManager(fresh);
  const rebound=f.ctx.phone.state.target;
  assert.notEqual(rebound, f.target);
  assert.equal(rebound.executionId, f.target.executionId);
  assert.equal(rebound.generation, f.target.generation);
  assert.equal(rebound.targetRef, f.target.targetRef);
  assert.equal(f.ctx.phone.state.selected, f.target.executionId);
  f.release();
  await f.composer.settled();
  assert.equal(f.pill().text, 'clean', f.el('m-status').textContent);
  assert.equal(f.el('m-draft').value,'clean');
});

test('U32: the phone resolves its Refine model and parts through the one resolver', async()=>{
  const f=phoneFixture(); await f.refine();
  assert.equal(f.bodies[0].model,'claude-opus-5-5','a fresh origin takes the shared default, as before');
  assert.match(f.bodies[0].system[0].text,/RAW VOICE-DICTATED/,'the four parts resolve as on the desktop');
  f.store.set('refine_anthropic_model','claude-my-own-tuned'); await f.refine();
  assert.equal(f.bodies[1].model,'claude-my-own-tuned','a saved model id is an explicit override, catalogue or not');
  f.store.delete('refine_anthropic_model'); f.store.set('refine_anthropic_models_list','["claude-haiku-4-5"]');
  await f.refine();
  assert.equal(f.bodies[2].model,'claude-opus-5-5','no saved model: the shared default, no longer the list head');
});

test('U32: stored valid phone settings reach the request, an invalid one runs the default and says so', async()=>{
  const f=phoneFixture();
  f.store.set('refine_think_level','high');
  f.store.set('pane_refine_output_tokens','16384');
  await f.refine('stored settings');
  assert.equal(f.bodies[0].output_config.effort,'high');
  assert.equal(f.bodies[0].max_tokens,16384);
  const bad=phoneFixture();
  bad.store.set('refine_think_level','nope');
  await bad.refine('invalid thinking');
  assert.equal(bad.bodies[0].output_config.effort,'medium');
  assert.match(bad.el('m-status').textContent,/invalid saved settings/);
});

test('U32: a settings change while the phone job is held does not change that job\'s request', async()=>{
  const f=phoneFixture({hold:true});
  f.store.set('refine_think_level','high');
  f.store.set('pane_refine_output_tokens','16384');
  await f.run('held words');
  await f.untilProvider();
  f.store.set('refine_think_level','max');
  f.store.set('refine_anthropic_model','claude-sonnet-5');
  f.store.set('pane_refine_output_tokens','4096');
  f.release();
  await f.composer.settled();
  assert.equal(f.pill().text,'clean');
  assert.equal(f.bodies[0].model,'claude-opus-5-5');
  assert.equal(f.bodies[0].output_config.effort,'high');
  assert.equal(f.bodies[0].max_tokens,16384);
});

test('U32: a saved phone history budget is the resolver\'s, and a fresh one stays 51200', async()=>{
  const saved=phoneFixture();
  saved.store.set('refine_history_mode','budgeted');
  saved.store.set('pane_context_kb','80');
  await saved.refine('budgeted words');
  assert.equal(saved.requests[0].get('budgetBytes'),'81920');
  const fresh=phoneFixture();
  fresh.store.set('refine_history_mode','budgeted');
  await fresh.refine('fresh budget');
  assert.equal(fresh.requests[0].get('budgetBytes'),'51200');
});

test('U32: the phone Read Aloud supplier delegates thinking and budget to the one resolution', ()=>{
  const f=phoneFixture();
  f.store.set('refine_anthropic_api_key','offline-not-a-key');
  f.store.set('refine_think_level','high');
  f.store.set('refine_history_mode','budgeted');
  f.store.set('pane_context_kb','80');
  const spec=f.ctx.phone.test.readAloudSpec({reader:{backend:'claude'},label:'Manager',targetRef:'offline-target'},
    {uuid:'msg-1',kind:'assistant',text:'Hello',time:1});
  const s=spec.settings();
  assert.equal(s.thinking,'high');
  assert.equal(s.budgetKb,80);
  assert.equal(s.historyMode,'budgeted');
  assert.equal(s.apiKey,'offline-not-a-key');
  f.store.set('refine_think_level','nope');
  f.store.set('pane_context_kb','1');
  const bad=spec.settings();
  assert.equal(bad.thinking,'medium');
  assert.equal(bad.budgetKb,50);
});

test('U32: a stored dictionary value never blocks phone Refine, and no note says dictionary', async()=>{
  const f=phoneFixture({hold:true});
  f.store.set('refine_dictionary','not-json');
  const lines=[];
  const status=f.el('m-status');
  let text='';
  Object.defineProperty(status,'textContent',{get(){return text;},set(v){text=String(v);lines.push(text);}});
  await f.run('raw words');
  await f.untilProvider();
  f.release();
  await f.composer.settled();
  assert.equal(f.pill().text,'clean');
  assert.equal(f.el('m-draft').value,'clean');
  assert.equal(lines.some(line=>/dictionary/i.test(line)),false,lines.join('\n'));
  assert.equal(JSON.stringify(f.bodies[0]).includes('dictionaryTerms'),false);
});

for(const mode of ['append','changed','generation']) test(`U31-P9 host append rewrite and generation decisions / ${mode}`,async()=>{
  const f=phoneFixture({hold:true}),raw='phone original words';
  await f.run(raw);
  await f.untilProvider();
  if(mode==='append')f.setLeafUuid('33333333-3333-4333-8333-333333333333');else f.setEvents(mode);
  f.release();
  await f.composer.settled();
  const p=f.pill(), saved=f.words();
  const row=JSON.parse(f.store.get('pane_composer_v1')).snapshot.pills.find(p=>p.id===f.id);
  // Parked results are an accepted DROP: the one snapshot carries no alt/parked copy in either case.
  assert.equal(row.alt, undefined, 'the one snapshot has no parked alt copy');
  if(mode==='append') {
    // The applied result is the current words; the words it replaced are the core Undo, not a parked
    // "original" field. No second sendable copy exists in the one snapshot.
    assert.equal(p.text,'clean');assert.equal(p.undo,raw);
    assert.equal(saved.saved,'clean');assert.equal(saved.savedUndo,raw);
  } else {
    // A refused result leaves the words where they are, with no parked refined copy and no Undo,
    // which exists only after a successful Refine.
    assert.equal(p.text,raw);assert.equal(p.undo,null);
    assert.equal(saved.saved,raw);assert.equal(saved.savedUndo,null);
    assert.match(p.note,/did not apply|failed/i);
  }
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/send')),false);
});

for(const mode of ['whole','budgeted']) test(`U31-P9 desktop and phone use the same host prose / ${mode}`,async()=>{
  const f=phoneFixture(),text='[USER]\nSame conversation 😀\n\n---\n\n[ASSISTANT]\nSame answer 🌈';
  f.target.targetRef='T'.repeat(32);
  Object.assign(f.pin,{leafRef:'L'.repeat(32),fileEpoch:'E'.repeat(32),contextIdentity:'C'.repeat(32)});
  const ends=[{id:'u1',end:text.indexOf('\n\n---')},{id:'a1',end:text.length}];
  f.store.set('refine_history_mode',mode);f.setHistory(text,ends);await f.refine();
  const d=pane(),t={...f.target,schemaVersion:1,title:'Manager',storeRef:'S'.repeat(32),
    sessionRef:'J'.repeat(32),scopeRef:'M'.repeat(32),...f.pin,leafUuid:null};
  d.api.state.backend='claude';d.api.state.claudeTarget=t;d.storage.set('refine_history_mode',mode);
  const calls=[];
  d.ctx.fetch=async url=>{calls.push(String(url));const q=new URL(String(url),'http://fixture').searchParams;
    return {ok:true,status:200,text:async()=>JSON.stringify({...t,status:'stored',targetRevision:0,text,
      bytes:Buffer.byteLength(text),turns:2,users:1,readAt:10,historyMode:q.get('historyMode'),historyBoundaries:ends})};};
  const ctx=await d.api.buildContext(d.api.freezeRefineTarget());
  const user=contentText(f.bodies[0].messages[0].content);
  assert.equal(user.match(/<chat-history>\n([\s\S]*?)\n<\/chat-history>/)?.[1],ctx.text);
  const q=new URL(calls[0],'http://fixture').searchParams;
  assert.equal(q.get('historyMode'),f.requests[0].get('historyMode'));
  assert.equal(q.get('budgetBytes'),f.requests[0].get('budgetBytes'));
  assert.equal(JSON.stringify(ctx.historyBoundaries),JSON.stringify(ends));
});
test('U31-P9 repeated phone jobs read new chat',async()=>{
  const f=phoneFixture();await f.refine('first words');
  f.setHistory('[USER]\nNew chat arrived',[{id:'new',end:24}]);await f.refine('second words');
  assert.equal(f.requests.length,2);
  assert.match(contentText(f.bodies[1].messages[0].content),/New chat arrived/);
  assert.equal(f.words().undo,'second words');
});
test('U31-P9 history choice comes from the resolver policy',async()=>{
  const f=phoneFixture();f.store.set('refine_history_mode','budgeted');f.store.set('pane_context_kb','80');
  await f.refine();assert.equal(f.requests[0].get('historyMode'),'budgeted');assert.equal(f.requests[0].get('budgetBytes'),'81920');
  f.store.set('refine_history_mode','invalid');await f.refine();
  assert.equal(f.requests[1].get('historyMode'),'whole');assert.equal(f.requests[1].has('budgetBytes'),false);
});
test('U31-P9 a context read has a 60 s observer budget and the pin reads none',async()=>{
  const f=phoneFixture();await f.refine();
  assert.ok(f.timerReads.find(r=>r.kind==='context').budgets.includes(60000));
  const pins=f.timerReads.filter(r=>r.kind==='pin');
  assert.equal(pins.length,2);
  assert.ok(pins.every(r=>!r.budgets.includes(60000)&&!r.budgets.includes(12000)),'The pin reads do not acquire a context observer timer');
});
test('U31-P9 non-host jobs are refused before a read',async()=>{
  const f=phoneFixture();f.target.source='native';
  await f.run('native words');
  await f.composer.settled();
  assert.equal(f.requests.length,0);assert.equal(f.bodies.length,0);assert.equal(f.words().box,'native words');
  assert.match(f.pill().note,/context mismatch|failed/i);
});
for(const fault of ['failure','unavailable']) test(`U31-P9 required context failure never becomes none / ${fault}`,async()=>{
  const f=phoneFixture(),raw='required context words';
  if(fault==='failure')f.failContext('offline');else f.unavailableContext();
  await f.run(raw);
  await f.composer.settled();
  assert.equal(f.bodies.length,0);kept(f,raw);
});
test('U31-P9 explicit none keeps its no-read path',async()=>{
  const f=phoneFixture();f.store.set('pane_m_v1:no_context','true');await f.refine('no context words');
  assert.equal(f.requests.length,0);assert.equal(f.urls.some(u=>u.startsWith('/api/claude/events')),false);
  assert.equal(f.bodies.length,1);assert.equal(f.words().undo,'no context words');
});
test('U31-P9 Cancel after a successful late pin read is observed',async()=>{
  const f=phoneFixture(),raw='words before Cancel';f.setEvents('held-success');
  await f.run(raw);
  for(let i=0;i<200&&!f.urls.some(u=>u.startsWith('/api/claude/events?'));i++)await new Promise(r=>setImmediate(r));
  assert.ok(f.urls.some(u=>u.startsWith('/api/claude/events?')));
  await f.ctx.phone.refine();
  f.releasePin();
  await f.composer.settled();
  assert.equal(f.coreCalls.length,0,'A successful late pin must observe Cancel before invoking Refine');
  assert.equal(f.bodies.length,0);kept(f,raw);
  assert.match(f.pill().note,/cancelled/i);
});
test('U31-P9 OpenCode keeps its existing phone target witness',async()=>{
  const f=phoneFixture({opencode:true});
  await f.refine('first OpenCode words');await f.refine('second OpenCode words');
  assert.equal(f.urls.filter(u=>u.startsWith('/api/opencode/context?')).length,2);
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/events')||u.startsWith('/api/opencode/manager?')),false);
});
// [ap:RSCAUQ]: replacing the global target does not redirect captured pill work.
test('U31-P9 replacing the global OpenCode witness leaves Refine on its captured context and original pill',async()=>{
  const held=phoneFixture({opencode:true,hold:true}),raw='changed OpenCode target';
  await held.run(raw);await held.untilProvider();
  held.ctx.phone.state.target={...held.target,witness:'b'.repeat(64)};
  held.composer.plus('main');
  const fresh=held.composer.state().shown.main;
  held.composer.type(fresh,'Separate OpenCode words while Refine finishes.');
  held.release();
  await held.composer.settled();
  const contextUrl=new URL(held.urls.find(u=>u.startsWith('/api/opencode/context?')),'http://fixture');
  assert.equal(contextUrl.searchParams.get('id'),held.target.sessionId);
  assert.equal(contextUrl.searchParams.get('witness'),held.target.witness);
  assert.match(contentText(held.bodies[0].messages[0].content),/OpenCode history 1/);
  assert.equal(held.words().text,'clean');
  assert.equal(held.words().undo,raw);
  assert.equal(held.ctx.phone.state.target.witness,'b'.repeat(64));
  assert.equal(held.composer.state().pills[fresh].text,'Separate OpenCode words while Refine finishes.');
  assert.equal(held.el('m-draft').value,'Separate OpenCode words while Refine finishes.');
  assert.equal(held.urls.some(u=>u.startsWith('/api/claude/send')||u.startsWith('/api/opencode/send')),false);
  assert.equal(held.urls.some(u=>u.startsWith('/api/claude/events')||u.startsWith('/api/opencode/manager?')),false);
});

for (const opencode of [false,true])
test('editing the original pill drops its Refine answer without sending / '+(opencode?'OpenCode':'Claude'),async()=>{
  const f=phoneFixture({opencode,hold:true}),raw='Original words before inference.',edited='Edited words while inference runs.';
  await f.run(raw);
  await f.untilProvider();
  f.composer.type(f.id,edited);
  f.release();
  await f.composer.settled();
  assert.equal(f.pill().text,edited);
  assert.equal(f.words().saved,edited);
  assert.equal(f.el('m-draft').value,edited);
  assert.match(f.pill().note,/did not apply|dropped/i);
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/send')||u.startsWith('/api/opencode/send')),false);
  if(opencode) {
    const q=new URL(f.urls.find(u=>u.startsWith('/api/opencode/context?')),'http://fixture').searchParams;
    assert.equal(q.get('id'),f.target.sessionId);
    assert.equal(q.get('witness'),f.target.witness);
  } else assert.equal(f.requests[0].get('targetRef'),f.target.targetRef);
});
