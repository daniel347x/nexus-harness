// The session-start boxes' own Refine (↳'s reason, ＋'s paragraphs), desktop and phone: the real app.js and m.js in
// offline VMs, an inert host and an inert provider. The first message never goes to Refine; RA&S starts the session only
// when its Refine applied; an empty box launches exactly today's first message. The pinned phone cases below use
// actual core views and registered phone adapters for append, stale, outage, no-context, OpenCode and RA&S.
// The basic phone cases also use the core's real views and adapters, with inert microphone IO.
// Healthy RA&S keeps its frozen pill; later words get a fresh pill, while public Cancel still stops the launch.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u29Model = (fs.existsSync(path.join(__dirname, '../static/conversation.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8') : '');
const __u23Selection = (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8') : '');
const {pane} = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static/' + name), 'utf8');
const ORDER = read('manager-order.js'), RECORDS = read('edit-records.js'), DRAFTS = read('drafts.js'), DEFAULTS = read('refine-defaults.js'), CORE = read('refine-core.js'), SETTINGS = read('refine-settings.js');
const STRUCTURE_PASS = read('structure-pass.js'), DICTATION = read('dictation.js'), COMPOSER_CORE = read('composer-core.js'), COMPOSER = read('composer.js'), COMPOSER_VIEW = read('composer-view.js'), PHONE_COMPOSER = read('phone-composer.js'), COMPOSER_DELIVERY = read('composer-delivery.js');
// The shared context service's real bytes, loaded right after the resolver when the asset exists and nothing before it.
const CONTEXT_SERVICE = (() => { const file = path.join(__dirname, '../static/context-service.js'); return fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : ''; })();
const ref = c => c.repeat(32), OLD = '11111111-1111-4111-8111-111111111111';
const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8'));
const settle = async () => { for (let i = 0; i < 30; i++) await new Promise(resolve => setImmediate(resolve)); };
const response = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data), json: async () => data});
const TEMPLATE = 'Greetings · sub-session {N}-{letter} of Manager-Session-{N}.\n\nReason for this sub-session: ';

test('one composition rule for both pages: nothing added is the opening exactly; a one-line reason after the colon; longer words after a blank line', () => {
  const ctx = {}; vm.createContext(ctx); vm.runInContext(ORDER, ctx);
  const {firstMessage} = ctx.opcManagerOrder, opening = 'Sub 219-a.\n\nReason for this sub-session: ';
  assert.equal(firstMessage(opening, ''), opening);
  assert.equal(firstMessage(opening, '  \n '), opening);
  assert.equal(firstMessage(opening, ' check the run ', true), opening + 'check the run');
  assert.equal(firstMessage('Reason:', 'check it', true), 'Reason: check it');
  assert.equal(firstMessage(opening, 'One.\n\nTwo.', true), 'Sub 219-a.\n\nReason for this sub-session:\n\nOne.\n\nTwo.');
  assert.equal(firstMessage(opening, '# Heading', true), 'Sub 219-a.\n\nReason for this sub-session:\n\n# Heading');
  assert.equal(firstMessage('Hello, Manager-Session-293.', 'What I’d like to do is X.'), 'Hello, Manager-Session-293.\n\nWhat I’d like to do is X.');
  assert.equal(firstMessage('', 'Only mine.'), 'Only mine.');
});

function desktop({fail = false, hold = false} = {}) {
  let releaseProvider = null;
  const f = pane({response: fail ? {schemaVersion:1, error:'fixture overloaded'} : {schemaVersion:1, text:'Check the overnight test run.'},
    ...(hold ? {responseHook: () => new Promise(resolve => { releaseProvider = () => resolve({ok:true,status:200,json:async()=>({schemaVersion:1,text:'Check the overnight test run.'})}); })} : {})});
  vm.runInContext(ORDER, f.ctx);
  vm.runInContext('Object.assign(this.api,{openNewSub,launchNewSub,refineAdded,refineAddedAndSend,swapAdded,launchNewManagerBox,wireNewManager})', f.ctx);
  f.storage.set('pane_claude_no_context_v1', 'true');  // the explicit no-context choice: no host context read here
  f.api.state.backend = 'claude';
  f.api.state.claudeTarget = {schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),leafRef:ref('L'),fileEpoch:ref('E'),
    uuid:OLD,leafUuid:null,scope:'main',source:'host',title:'Manager-Session-219',cwd:'/w',executionId:'cc-'+OLD,generation:3,role:'Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true,reconnect:true}};
  const server = {launches: [], sends: [], launched: null, name: null};
  f.el('claude-sessions-frame').contentWindow = {postMessage() {}, opcManagerOrder: f.ctx.opcManagerOrder, opcSidebar: {managerNames: () => [['Manager-Session-219']]}};
  const hostFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => {
    if (url.startsWith('https://')) return hostFetch(url, options);
    const body = options?.body && JSON.parse(options.body);
    const info = () => ({schemaVersion:1,backend:'claude',targetRef:ref('N'),storeRef:ref('s'),sessionRef:ref('a'),scopeRef:ref('b'),leafRef:ref('c'),fileEpoch:ref('d'),
      uuid:server.launched,leafUuid:null,scope:'main',title:server.name,source:'host',executionId:'cc-'+server.launched,generation:1,role:'Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true,reconnect:true}});
    if (url === '/api/claude/first-messages') return response({schemaVersion:1,backend:'claude',manager:'Hello, Manager-Session-{N}.',subSession:TEMPLATE,defaults:{},custom:{}});
    if (url === '/api/claude/launch-defaults') return response({schemaVersion:1,backend:'claude',name:'Manager-Session-220',model:'claude-opus-5-5',effort:'xhigh'});
    if (url === '/api/launch-manager') {
      server.launches.push(body); server.launched = '22222222-2222-4222-8222-' + String(server.launches.length).padStart(12, '0');
      return response({schemaVersion:1,backend:body.engine || 'claude',sid:'ses_launched_' + server.launches.length,uuid:server.launched,executionId:'cc-' + server.launched});
    }
    if (url === '/api/send') {
      server.sends.push(body);
      return response({schemaVersion:1,message:{id:'msg_' + server.sends.length,key:body.messageUuid,target:body.target,original:body.original,submitted:body.submitted}});
    }
    if (url === '/api/v2/managers') return response({schemaVersion:1,managers:[]});
    if (url.startsWith('/api/v2/sessions/')) { const id=decodeURIComponent(url.slice('/api/v2/sessions/'.length).split('?')[0]); return response({schemaVersion:1,session:{id,engine:'claude',title:'Manager-Session',role:'Manager',state:'ready'}}); }
    if (url.startsWith('/api/claude/sessions')) return response({schemaVersion:1,backend:'claude',hasMore:false,sessions:[]});
    if (/^\/api\/claude\/(events|target)\?/.test(url)) { const t = info(); return response({schemaVersion:1,backend:'claude',targetRef:t.targetRef,status:'complete',sessionRef:t.sessionRef,
      scopeRef:t.scopeRef,leafRef:t.leafRef,fileEpoch:t.fileEpoch,events:[],targetInfo:t}); }
    if (url.startsWith('/api/claude/state?')) return response({error:'not needed'}, 409);
    return hostFetch(url, options);
  };
  return {f, server, release: () => { const go = releaseProvider; releaseProvider = null; go?.(); },
    provider: () => f.requests.filter(([u]) => u === '/api/note-writer' || u.startsWith('https://')).map(([, b]) => JSON.stringify(b))};
}

test('desktop added boxes: dictated regions use shared doubt and preserve the earlier words; structure mode never writes JSON into the box', async () => {
  const {f, provider, server} = desktop();
  vm.runInContext(read('dictation-flow.js') + '\n' + read('structure-pass.js'), f.ctx);
  for (const which of ['manager', 'sub']) {
    const box = f.el(which === 'sub' ? 'claude-new-sub-added' : 'claude-new-manager-added');
    const prefix = 'Earlier words.\n\n', chunk = 'check the overnight test run', full = prefix + chunk, at = chunk.indexOf('overnight');
    box.value = full;
    assert.equal(await f.api.refineAdded(which, 'refine', false, {value:full,start:prefix.length,end:full.length},
      [{start:at,end:at+9,text:'overnight'}]), 'applied');
    assert.equal(box.value, prefix + 'Check the overnight test run.');
    assert.match(provider().at(-1), /WORDS THE SPEECH RECOGNISER DOUBTED/);
    const before = box.value;
    const result = await f.api.refineAdded(which, 'structure', false, {value:before,start:0,end:before.length});
    assert.equal(result.text, 'Check the overnight test run.');
    assert.equal(box.value, before);
    assert.match(provider().at(-1), /STRUCTURE MODE/);
  }
  assert.equal(server.launches.length, 0);
});

test('desktop ↳: the reason box refines alone (the first message never goes to Refine), and Send starts the sub-session with the opening then the refined reason', async () => {
  const {f, server, provider} = desktop();
  vm.runInContext('wireNewManager()', f.ctx);
  await f.api.openNewSub();
  assert.equal(f.el('claude-new-sub-text').value, 'Greetings · sub-session 219-a of Manager-Session-219.\n\nReason for this sub-session: ');
  f.box.value = 'my unsent main draft';
  f.el('claude-new-sub-added').value = 'uh so check the uh overnight test run';
  assert.equal(await f.api.refineAdded('sub', 'refine'), 'applied');
  const sent = provider();
  assert.equal(sent.length, 1);
  assert.match(sent[0], /check the uh overnight test run/);
  assert.doesNotMatch(sent[0], /Reason for this sub-session|Greetings · sub-session/);
  assert.equal(f.el('claude-new-sub-added').value, 'Check the overnight test run.');
  assert.equal(f.el('claude-new-sub-text').value, 'Greetings · sub-session 219-a of Manager-Session-219.\n\nReason for this sub-session: ');
  assert.equal(f.box.value, 'my unsent main draft');
  assert.match(f.el('claude-new-status').textContent, /Refined the reason/);
  assert.equal(f.el('claude-new-sub-undo').hidden, false);
  f.api.swapAdded('sub');                                        // ⋯ → Undo Refine, then Use Refine result
  assert.equal(f.el('claude-new-sub-added').value, 'uh so check the uh overnight test run');
  assert.equal(f.el('claude-new-sub-undo').textContent, '✨ Use Refine result');
  f.api.swapAdded('sub');
  assert.equal(f.el('claude-new-sub-added').value, 'Check the overnight test run.');
  await f.api.launchNewSub(); await settle();
  assert.equal(server.launches.length, 1);
  assert.equal(server.launches[0].engine, 'claude');
  assert.equal(server.sends.length, 1);
  assert.equal(server.sends[0].target, 'session:ses_launched_1');
  assert.equal(server.sends[0].original, 'Greetings · sub-session 219-a of Manager-Session-219.\n\nReason for this sub-session: Check the overnight test run.');
  assert.equal(f.el('claude-new-sub-added').value, '');          // an accepted launch empties both boxes
  assert.equal(f.box.value, 'my unsent main draft');
});

test('desktop ↳ RA&S: Refine, then Send starts it only once its Refine applied; a failed Refine starts nothing and keeps the words', async () => {
  const ok = desktop();
  await ok.f.api.openNewSub();
  ok.f.el('claude-new-sub-added').value = 'check the run';
  await ok.f.api.refineAddedAndSend('sub', 'refine'); await settle();
  assert.equal(ok.server.launches.length, 1);
  assert.equal(ok.server.sends[0].original, 'Greetings · sub-session 219-a of Manager-Session-219.\n\nReason for this sub-session: Check the overnight test run.');
  const bad = desktop({fail: true});
  await bad.f.api.openNewSub();
  bad.f.el('claude-new-sub-added').value = 'check the run';
  await bad.f.api.refineAddedAndSend('sub', 'break'); await settle();
  assert.equal(bad.server.launches.length, 0);
  assert.equal(bad.f.el('claude-new-sub-added').value, 'check the run');
  assert.match(bad.f.el('claude-new-status').textContent, /^Refine & Send stopped · Refine failed: .*Nothing started\.$/);
  assert.equal(bad.f.el('claude-new-sub-send').disabled, false);
});

test('desktop: After --- refines only the text after an iPhone ellipsis line; an edit during Refine keeps the edit and parks the result', async () => {
  const {f, provider, release} = desktop({hold: true});
  await f.api.openNewSub();
  f.el('claude-new-sub-added').value = 'Kept above.\n…\nraw tail words';
  const pending = f.api.refineAdded('sub', 'break');
  for (let i = 0; i < 200 && !provider().length; i++) await new Promise(setImmediate);
  assert.equal(f.el('claude-new-sub-send').disabled, true);      // its launch waits for its Refine
  assert.equal(f.el('claude-new-sub-after').textContent, 'Cancel');
  release(); await pending;
  assert.match(provider()[0], /raw tail words/);
  assert.equal(f.el('claude-new-sub-added').value, 'Kept above.\n…\nCheck the overnight test run.');
  f.el('claude-new-sub-added').value = 'fresh words';
  const before = provider().length;
  const run = f.api.refineAdded('sub', 'refine');
  for (let i = 0; i < 200 && provider().length === before; i++) await new Promise(setImmediate);
  f.el('claude-new-sub-added').value = 'fresh words, and more said meanwhile';
  release();
  assert.equal(await run, 'discarded');
  assert.equal(f.el('claude-new-sub-added').value, 'fresh words, and more said meanwhile');
  assert.equal(f.el('claude-new-sub-undo').textContent, '✨ Use Refine result');
});

test('desktop ＋: paragraphs go after the first message and their box empties once launched; an empty box launches today’s first message exactly', async () => {
  for (const words of ['What I’d like to do in this session is the Refine box.', '']) {
    const {f, server} = desktop();
    await f.api.openNewManager();
    f.el('claude-new-manager-added').value = words;
    await f.api.launchNewManagerBox(); await settle();
    assert.equal(server.launches.length, 1);
    assert.equal(server.launches[0].engine, 'claude');
    assert.equal(server.sends[0].original, 'Hello, Manager-Session-220.' + (words ? '\n\n' + words : ''));
    assert.equal(f.el('claude-new-manager-added').value, '');
  }
});

function phone({structureReply=null}={}) {
  const elements = new Map(), node = () => ({children:[],dataset:{},style:{setProperty(){},removeProperty(){}},hidden:false,textContent:'',value:'',disabled:false,selectionStart:0,selectionEnd:0,
    classList:{add(){},remove(){},toggle(){},contains(){return false;}},append(...n){this.children.push(...n);},replaceChildren(...n){this.children=n;},remove(){},
    setAttribute(){},getAttribute(){return null;},removeAttribute(){},toggleAttribute(){},addEventListener(){},removeEventListener(){},focus(){},blur(){},
    setSelectionRange(a,b){this.selectionStart=a;this.selectionEnd=b;},scrollIntoView(){},closest(){return null;},querySelector(){return null;},querySelectorAll(){return [];},
    getClientRects(){return [];},getBoundingClientRect(){return {top:0,bottom:0,height:0};}});
  const el = id => { if (!elements.has(id)) elements.set(id, node()); return elements.get(id); };
  const storage = new Map([['refine_anthropic_api_key','fixture-key'],['pane_m_v1:no_context','true']]);
  const store = {get length(){return storage.size;},key:i=>[...storage.keys()][i]??null,getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,String(v)),removeItem:k=>storage.delete(k)};
  const calls = [], launches = [], sends = [], transcriptions = [];
  let worklet;
  const connection = () => ({connect(){},disconnect(){}});
  class AudioContext {
    constructor() { this.state='running';this.destination={};this.audioWorklet={addModule:async()=>{}}; }
    async resume() {}
    async close() { this.state='closed'; }
    createMediaStreamSource() { return connection(); }
    createGain() { return {...connection(),gain:{value:1}}; }
  }
  class AudioWorkletNode {
    constructor() {
      worklet=this;
      this.port={onmessage:null,postMessage:message=>{
        if(message && typeof message === 'object' && message.type === 'flush') { const id=message.id; queueMicrotask(()=>this.port.onmessage?.({data:{type:'done',id}})); }
      }};
    }
    connect() {}
    disconnect() {}
  }
  const track={readyState:'live',muted:false,stop(){},addEventListener(){}};
  const ctx = {console,URL,URLSearchParams,TextEncoder,TextDecoder,AbortController,DOMException,Response,Blob,Int16Array,
    AudioContext,AudioWorkletNode,crypto:require('node:crypto').webcrypto,localStorage:store,
    document:{hidden:false,body:node(),documentElement:node(),getElementById:id=>el(id),createElement:()=>node(),createTextNode:t=>({textContent:t}),addEventListener(){},removeEventListener(){}},
    innerHeight:800,scrollY:0,scrollTo(){},requestAnimationFrame:()=>0,visualViewport:null,matchMedia:()=>({matches:false,addEventListener(){},addListener(){}}),performance:{now:()=>Date.now()},
    navigator:{clipboard:{writeText:async()=>{}},sendBeacon(){return true;},
      mediaDevices:{getUserMedia:async()=>({getTracks:()=>[track],getAudioTracks:()=>[track]})}},
    location:{protocol:'http:',href:'http://pane.test/m',search:'',origin:'http://pane.test'},
    setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},
    fetch:async(url,options)=>{
      if(url==='/api/app/metadata') return response({schema_version:1, models: catalog});
      if(url==='/api/dictation') {
        transcriptions.push(options);
        const text='check the overnight test run',at=text.indexOf('overnight');
        return {ok:true,status:200,json:async()=>({text,doubted:[{start:at,end:at+9,text:'overnight'}]})};
      }
      const body=options?.body&&JSON.parse(options.body);
      if (url === '/api/claude/first-messages') return response({schemaVersion:1,backend:'claude',manager:'Hello, Manager-Session-{N}.',subSession:TEMPLATE});
      if (url === '/api/launch-manager') { launches.push(body); return response({schemaVersion:1,sid:'ses_phone_new_'+launches.length,uuid:'33333333-3333-4333-8333-'+String(launches.length).padStart(12,'0')}); }
      if (url === '/api/send') { sends.push(body); return response({schemaVersion:1,message:{id:'msg_'+sends.length,key:body.messageUuid,target:body.target,original:body.original,submitted:body.submitted}}); }
      if (url === '/api/v2/managers') return response({schemaVersion:1,managers:[]});
      if (url.startsWith('/api/v2/sessions/')) return response({schemaVersion:1,session:{id:'ses_phone_new_1',engine:'claude',title:'Manager-Session-220',role:'Manager',state:'ready'}});
      return response({schemaVersion:1,backend:'claude',status:'unavailable',error:'offline '+url},503); }};
  vm.createContext(ctx); vm.runInContext('globalThis.window=globalThis;', ctx);
  vm.runInContext(DEFAULTS + '\n' + CORE + '\n' + SETTINGS + (CONTEXT_SERVICE ? '\n' + CONTEXT_SERVICE : '') + '\n' + ORDER + '\n' + RECORDS + '\n' + DRAFTS, ctx);
  ctx.opcModelDescriptors.hydrate({schema_version:1, models: catalog});
  ctx.opcRefineCore = {...ctx.opcRefineCore, callWithRetry: async options => {
    calls.push(options);if(ctx.failNext) throw new Error('fixture provider down');
    if(structureReply && /STRUCTURE MODE/.test(options.user)) return structureReply(options);
    return {text:'Check the overnight test run.',cache:null};
  }};
  const source = read('m.js').replace(/\nphoneManager\.start\(\);\s*$/, '\n');
  vm.runInContext(__u29Model + '\n' + __u13Reader + '\n' + __u23Selection + '\n' + STRUCTURE_PASS + '\n' + DICTATION + '\n' + COMPOSER_CORE + '\n' + COMPOSER + '\n' + COMPOSER_VIEW + '\n' + PHONE_COMPOSER + '\n' + COMPOSER_DELIVERY + '\n' + source + '\nglobalThis.api=phoneManager;', ctx);
  const api=ctx.api,composer=ctx.opcComposer.get();
  for(const which of ['main','sub','new']) {
    composer.openBox(which,which);
    ctx.opcComposerView.mount({composer,box:which,textarea:el(which==='main'?'m-draft':'m-'+which+'-added'),
      document:ctx.document,status:el('m-'+which+'-core-status'),undoButton:el('m-'+which+'-undo'),
      cancelSend:el('m-'+which+'-core-cancel')});
  }
  el('m-new-runtime').value = 'claude'; el('m-new-model').value = 'claude-opus-5-5'; el('m-new-effort').value = 'xhigh';
  const input=(which,words)=>{
    composer.openBox(which,which);
    const id=composer.state().shown[which];composer.type(id,words);return id;
  };
  const saved=id=>JSON.parse(storage.get('pane_composer_v1')).snapshot.pills.find(p=>p.id===id);
  return {ctx,api,el,calls,launches,sends,composer,input,saved,storage,transcriptions,
    pill:id=>composer.state().pills[id],
    speak:()=>{assert.ok(worklet,'the real engine constructed its worklet');worklet.port.onmessage({data:new Int16Array(16000).fill(1000)});}};
}

test('phone added boxes: dictated regions use shared doubt and structure mode keeps JSON out of their text', async () => {
  const p = phone();
  for (const which of ['new']) {
    const box = p.el('m-' + which + '-added'), prefix = 'Earlier words.\n\n';
    const id=p.input(which,prefix);
    assert.equal(p.composer.record().refused,null);await p.composer.settled();
    p.speak();assert.equal(p.composer.pause().refused,null);await p.composer.settled();
    assert.equal(box.value, prefix + 'Check the overnight test run.');
    assert.equal(p.pill(id).text,box.value);
    assert.equal(p.saved(id).text,box.value);
    assert.match(p.calls.at(-1).user, /WORDS THE SPEECH RECOGNISER DOUBTED/);
    const before = box.value;
    // Finish requests the real final structure pass; the unchanged inert provider's
    // plain-text answer is rejected, never written as a structure result.
    p.composer.dispatch({type:'finish',send:false});await p.composer.settled();
    assert.equal(box.value, before);
    assert.equal(p.pill(id).text,before);
    assert.equal(p.saved(id).text,before);
    assert.match(p.el('m-status').textContent,/not a list of edits/);
    assert.match(p.calls.at(-1).user, /STRUCTURE MODE/);
  }
  assert.equal(p.transcriptions.length,1);
  assert.equal(p.launches.length, 0);
});

test('phone added boxes: an applied final structure pass keeps earlier words and doubt cleanup, never its operation JSON',async()=>{
  const clean='Check the overnight test run.',structured='# Overnight run\n\n'+clean;
  const operations=JSON.stringify([{op:'heading',find:clean,replace:structured}]);
  const p=phone({structureReply:async()=>({text:operations,cache:null})});
  for(const which of ['new']) {
    const prefix='Earlier words.\n\n',id=p.input(which,prefix);
    p.composer.record();await p.composer.settled();p.speak();p.composer.pause();await p.composer.settled();
    assert.equal(p.pill(id).text,prefix+clean);
    assert.equal(p.pill(id).undo,prefix+'check the overnight test run');
    assert.equal(p.saved(id).undo,prefix+'check the overnight test run');
    assert.match(p.calls.at(-1).user,/WORDS THE SPEECH RECOGNISER DOUBTED/);
    p.composer.finish({send:false});await p.composer.settled();
    assert.match(p.calls.at(-1).user,/STRUCTURE MODE/);
    for(const words of [p.el('m-'+which+'-added').value,p.pill(id).text,p.saved(id).text]) {
      assert.equal(words,prefix+structured);
      assert.doesNotMatch(words,/"op"|"find"|"replace"/);
    }
    assert.equal(p.pill(id).undo,prefix+clean);
    assert.equal(p.saved(id).undo,prefix+clean);
  }
  assert.equal(p.transcriptions.length,1);
  assert.equal(p.launches.length,0);
});

test('phone ＋: paragraphs follow the first message; an empty box launches today’s first message exactly', async () => {
  for (const words of ['What I’d like to do is try the box.', '']) {
    const p = phone();
    p.el('m-new-name').value = 'Manager-Session-220'; p.el('m-new-opening').checked = true;
    const id=p.input('new',words);
    assert.equal(p.composer.send(id).refused,null);await p.composer.settled();
    assert.equal(p.launches.length, 1);
    assert.equal(p.launches[0].engine, 'claude');
    assert.equal(p.sends.length, 1);
    assert.equal(p.sends[0].target, 'session:ses_phone_new_1');
    assert.equal(p.sends[0].original, 'Hello, Manager-Session-220.' + (words ? '\n\n' + words : ''));
    assert.equal(p.el('m-new-added').value, '');
    assert.equal(p.pill(id),undefined);
    assert.equal(p.saved(id),undefined);
  }
});
