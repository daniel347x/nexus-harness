// Actual phone module + core, with no startup, host process, real key or inference.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u23Selection = fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8');
const { messageEvents, streamResponse, contentText } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');

function phoneFixture({hold=false}={}) {
  const elements = new Map(), store = new Map([['refine_anthropic_api_key', 'offline-not-a-key']]);
  const requests = [], bodies = [], urls = [];
  const el = id => {
    if (!elements.has(id)) elements.set(id, { value:'', dataset:{}, style:{}, textContent:'', hidden:false,
      selectionStart:0, selectionEnd:0, classList:{add(){},remove(){}}, setAttribute(name,value){this[name]=String(value);},toggleAttribute(name,force){const on=force===undefined?this[name]==null:!!force;if(on)this[name]='';else delete this[name];return on;},
      setSelectionRange(a,b){this.selectionStart=a;this.selectionEnd=b;}, querySelector(){return null;},
      replaceChildren(){}, append(){}, addEventListener(){}, removeEventListener(){} });
    return elements.get(id);
  };
  const pin = {leafRef:'leaf-ref-frozen', fileEpoch:'file-epoch-frozen', contextIdentity:'context-identity-frozen'};
  const target = {source:'host',role:'Manager',scope:'main',uuid:'11111111-1111-4111-8111-111111111111',
    executionId:'cc-11111111-1111-4111-8111-111111111111',generation:1,targetRef:'offline-target',backend:'claude'};
  let text='[USER]\nQuestion 😀\n\n---\n\n[ASSISTANT]\nAnswer', boundaries, eventsMode='match', leafUuid=null, releaseProvider=null;
  const json = (data, status=200) => ({ok:status<400, status, text:async()=>JSON.stringify(data)});
  const provider = () => streamResponse(messageEvents({stop_reason:'end_turn',content:[{type:'text',text:'clean'}],
    usage:{cache_read_input_tokens:31000,cache_creation_input_tokens:1400,cache_creation:{ephemeral_1h_input_tokens:1400}}}));
  const ctx = {TextEncoder,TextDecoder,AbortController,DOMException,URLSearchParams,crypto:require('node:crypto').webcrypto,
    document:{getElementById:el,addEventListener(){},removeEventListener(){},hidden:false},
    navigator:{},window:{matchMedia:()=>({matches:true})},
    localStorage:{getItem:key=>store.get(key)??null,setItem:(key,value)=>store.set(key,value)},
    setTimeout:()=>1,clearTimeout(){},setInterval(){throw new Error('phone provider has no deadline');},
    fetch:async(url,options)=>{
      urls.push(String(url));
      if(url.startsWith('/api/claude/context?')) {
        const query=new URL(url,'http://fixture').searchParams; requests.push(query);
        return json({...target,...pin,schemaVersion:1,backend:'claude',status:'stored',targetRevision:0,
          historyMode:query.get('historyMode'),text,historyBoundaries:boundaries,leafUuid});
      }
      if(url.startsWith('/api/claude/events?')) {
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
        return json({...info,status:'complete',events:[],targetInfo:info});
      }
      assert.equal(url,'https://api.anthropic.com/v1/messages'); bodies.push(JSON.parse(options.body));
      if(!hold) return provider();
      return new Promise(resolve=>{ releaseProvider=()=>resolve(provider()); });
    }};
  vm.createContext(ctx);
  vm.runInContext(__u13Reader+'\n'+read('refine-defaults.js')+'\n'+read('refine-core.js')+'\n'+read('refine-settings.js')+'\n'+__u23Selection+'\n'+read('m.js').replace(/phoneManager\.start\(\);\s*$/,'').replace('rules:{backendOf','test:{readAloudSpec},rules:{backendOf')+'\nthis.phone=phoneManager;',ctx);
  ctx.phone.state.target=target;ctx.phone.state.selected=target.executionId;
  const words = () => ({draft:el('m-draft').value, original:el('m-original').value, stored:store.get('pane_m_v1:original')});
  return {ctx,el,store,requests,bodies,urls,pin,target,words,
    setHistory(value,ends){text=value;boundaries=ends;},
    setEvents(mode){eventsMode=mode;},
    setLeafUuid(value){leafUuid=value;},
    release(){ const go=releaseProvider; releaseProvider=null; go(); },
    async untilProvider(){ for(let i=0;i<50;i++){ if(bodies.length) return; await new Promise(r=>setTimeout(r,10)); } throw new Error('provider was not called'); },
    async run(value='raw words'){ el('m-draft').value=value; el('m-draft').setSelectionRange(0,0); return ctx.phone.refine(); },
    async refine(value='raw words'){
      const outcome=await this.run(value);
      assert.equal(el('m-draft').value,'clean',el('m-status').textContent);
      assert.equal(outcome,'applied');
    }};
}

test('phone defaults to whole history and shows the API cache counts on its completion line', async()=>{
  const f=phoneFixture(); await f.refine();
  assert.equal(f.requests[0].get('historyMode'),'whole');assert.equal(f.requests[0].has('budgetBytes'),false);
  assert.match(f.el('m-status').textContent,/cache: read 31K · wrote 1\.4K/);
  assert.equal(f.bodies[0].system[0].cache_control.ttl,'1h');
  assert.equal(f.bodies[0].messages[0].content.at(-1).cache_control,undefined);
  assert.match(contentText(f.bodies[0].messages[0].content),/<chat-history>[\s\S]*Question 😀[\s\S]*<transcription>/);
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
  const w=f.words();
  assert.equal(w.draft, raw);
  assert.equal(w.original, raw);
  assert.equal(w.stored, raw);
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/send')), false);
};

test('phone host Refine pins the context read and still applies when only the streaming leaf UUID changes', async()=>{
  const f=phoneFixture({hold:true});
  const pending=f.run('raw words');
  await f.untilProvider();
  assert.equal(f.urls.filter(u=>u.startsWith('/api/claude/events?')).length, 1);
  f.setLeafUuid('33333333-3333-4333-8333-333333333333');
  f.release();
  assert.equal(await pending, 'applied');
  assert.equal(f.el('m-draft').value, 'clean');
  assert.equal(f.words().original, 'raw words');
  assert.equal(f.urls.filter(u=>u.startsWith('/api/claude/events?')).length, 2);
  const second=new URL(f.urls.filter(u=>u.startsWith('/api/claude/events?'))[1], 'http://fixture').searchParams;
  assert.equal(second.get('leafRef'), f.pin.leafRef);
  assert.equal(second.get('contextIdentity'), null);
});

test('phone Refine does not apply when the same execution generation is replaced through bindManager', async()=>{
  const f=phoneFixture({hold:true}), raw='raw words';
  const pending=f.run(raw);
  await f.untilProvider();
  const revision=f.ctx.phone.state.selectionRevision;
  const row={...f.target, generation:2};
  // The shipped page exposes bindManager; a pre-fix tree does not, and the same object replacement is what it does first.
  if (typeof f.ctx.phone.bindManager === 'function') f.ctx.phone.bindManager(row);
  else f.ctx.phone.state.target={...row, backend:'claude', scope:'main'};
  assert.equal(f.ctx.phone.state.selectionRevision, revision);
  assert.equal(f.ctx.phone.state.selected, f.target.executionId);
  assert.equal(f.ctx.phone.state.target.generation, 2);
  f.release();
  const outcome=await pending;
  assert.notEqual(outcome, 'applied');
  kept(f, raw);
});

test('phone Refine does not apply a rewritten prefix, and an events outage keeps the words', async()=>{
  for (const mode of ['changed', 'generation', 'outage', 'network']) {
    const f=phoneFixture({hold:true}), raw='raw words '+mode;
    const pending=f.run(raw);
    await f.untilProvider();
    f.setEvents(mode);
    f.release();
    const outcome=await pending;
    assert.notEqual(outcome, 'applied', mode);
    kept(f, raw);
    assert.equal(f.el('m-draft').value, raw, mode);
  }
});

test('phone Refine whose pin read fails before the provider never calls it and keeps the words', async()=>{
  const f=phoneFixture(), raw='raw words';
  f.setEvents('changed');
  const outcome=await f.run(raw);
  assert.equal(outcome, 'discarded');
  assert.equal(f.bodies.length, 0);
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
  const pending=f.run(raw);
  for(let i=0;i<50 && !f.urls.some(u=>u.startsWith('/api/claude/events?'));i++) await new Promise(r=>setTimeout(r,10));
  assert.equal(f.urls.some(u=>u.startsWith('/api/claude/events?')), true);
  assert.equal(await f.ctx.phone.refine(), 'cancelled');
  assert.equal(await pending, 'cancelled');
  assert.equal(f.bodies.length, 0);
  kept(f, raw);
});

test('a late pin outage still keeps the words, and returning to the same Manager does not bless a stale Refine', async()=>{
  const f=phoneFixture(), raw='raw words';
  f.setEvents('later-outage');
  const pending=f.run(raw);
  for(let i=0;i<50 && !f.urls.some(u=>u.startsWith('/api/claude/events?'));i++) await new Promise(r=>setTimeout(r,10));
  f.release();
  assert.notEqual(await pending, 'applied');
  assert.equal(f.bodies.length, 0);
  kept(f, raw);
  const held=phoneFixture({hold:true});
  const again=held.run('walk away and back');
  await held.untilProvider();
  const revision=held.ctx.phone.state.selectionRevision;
  held.ctx.phone.state.selected='cc-22222222-2222-4222-8222-222222222222';
  held.ctx.phone.state.selectionRevision=revision+1;
  held.ctx.phone.state.selected=held.target.executionId;
  held.ctx.phone.state.selectionRevision=revision+2;
  held.release();
  assert.notEqual(await again, 'applied');
  kept(held, 'walk away and back');
});

test('stale phone RA&S never sends and keeps the draft and original', async()=>{
  const f=phoneFixture({hold:true}), raw='raw words';
  f.el('m-draft').value=raw;
  const pending=f.ctx.phone.refineSend('refine');
  await f.untilProvider();
  const revision=f.ctx.phone.state.selectionRevision;
  const row={...f.target, generation:2};
  if (typeof f.ctx.phone.bindManager === 'function') f.ctx.phone.bindManager(row);
  else f.ctx.phone.state.target={...row, backend:'claude', scope:'main'};
  assert.equal(f.ctx.phone.state.selectionRevision, revision);
  assert.equal(f.ctx.phone.state.selected, f.target.executionId);
  f.release();
  await pending;
  kept(f, raw);
  assert.match(f.el('m-status').textContent, /Nothing sent/);
});

test('the real 409 for a handle a restarted facade no longer owns never applies and keeps the words', async()=>{
  const f=phoneFixture({hold:true}), raw='raw words';
  f.el('m-draft').value=raw;
  const pending=f.ctx.phone.refineSend('refine');
  await f.untilProvider();
  // _get_target@1846 answers an expired handle 409 'stale'; the body is server.py@2448's shape.
  f.setEvents('expired');
  f.release();
  await pending;
  kept(f, raw);
  assert.match(f.el('m-status').textContent, /Nothing sent/);
});

test('a Manager-list refresh rebinding the fresh row while the provider is held still applies', async()=>{
  const f=phoneFixture({hold:true});
  const pending=f.run('raw words');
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
  assert.equal(await pending, 'applied', f.el('m-status').textContent);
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
  const pending=f.run('held words');
  await f.untilProvider();
  f.store.set('refine_think_level','max');
  f.store.set('refine_anthropic_model','claude-sonnet-5');
  f.store.set('pane_refine_output_tokens','4096');
  f.release();
  assert.equal(await pending,'applied');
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
  const pending=f.run('raw words');
  await f.untilProvider();
  f.release();
  assert.equal(await pending,'applied');
  assert.equal(f.el('m-draft').value,'clean');
  assert.equal(lines.some(line=>/dictionary/i.test(line)),false,lines.join('\n'));
  assert.equal(JSON.stringify(f.bodies[0]).includes('dictionaryTerms'),false);
});
