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
const settle = async () => { for (let i = 0; i < 30; i++) await new Promise(resolve => setImmediate(resolve)); };
const response = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data)});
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

function desktop({fail = false} = {}) {
  const f = pane({response: fail ? {schemaVersion:1, error:'fixture overloaded'} : {schemaVersion:1, text:'Check the overnight test run.'}});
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
    if (url === '/api/note-writer' || url.startsWith('https://')) return hostFetch(url, options);
    const body = options?.body && JSON.parse(options.body);
    const info = () => ({schemaVersion:1,backend:'claude',targetRef:ref('N'),storeRef:ref('s'),sessionRef:ref('a'),scopeRef:ref('b'),leafRef:ref('c'),fileEpoch:ref('d'),
      uuid:server.launched,leafUuid:null,scope:'main',title:server.name,source:'host',executionId:'cc-'+server.launched,generation:1,role:'Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true,reconnect:true}});
    if (url === '/api/claude/first-messages') return response({schemaVersion:1,backend:'claude',manager:'Hello, Manager-Session-{N}.',subSession:TEMPLATE,defaults:{},custom:{}});
    if (url === '/api/claude/launch-defaults') return response({schemaVersion:1,backend:'claude',name:'Manager-Session-220',model:'claude-opus-5-5',effort:'xhigh'});
    if (url === '/api/claude/launch-manager') { server.launches.push(body); server.launched = body.nativeUuid; server.name = body.name;
      return response({schemaVersion:1,backend:'claude',executionId:'cc-'+body.nativeUuid,uuid:body.nativeUuid,name:body.name,generation:1,state:'initializing',hostStarted:false,sent:false}); }
    if (url.startsWith('/api/claude/sessions')) return response({schemaVersion:1,backend:'claude',hasMore:false,sessions:server.launched ? [{source:'host',uuid:server.launched,role:'Manager',
      executionId:'cc-'+server.launched,generation:1,state:'ready',lifecycle:'live',capabilities:{nativeInput:true,controls:true},sessionRef:ref('a'),scopes:[{label:'main',scopeRef:ref('b')}]}] : []});
    if (/^\/api\/claude\/(events|target)\?/.test(url)) { const t = info(); return response({schemaVersion:1,backend:'claude',targetRef:t.targetRef,status:'complete',sessionRef:t.sessionRef,
      scopeRef:t.scopeRef,leafRef:t.leafRef,fileEpoch:t.fileEpoch,events:[],targetInfo:t}); }
    if (url === '/api/claude/send') { server.sends.push(body); const t = info();
      return response({schemaVersion:1,backend:'claude',targetRef:t.targetRef,executionId:t.executionId,generation:1,uuid:t.uuid,status:'accepted',
        receipt:{execution_id:t.executionId,generation:1,message_uuid:body.messageUuid,original:body.original,submitted:body.submitted,durable:true,acknowledged:true}}); }
    if (url.startsWith('/api/claude/state?')) return response({error:'not needed'}, 409);
    return hostFetch(url, options);
  };
  return {f, server, provider: () => f.requests.filter(([u]) => u === '/api/note-writer' || u.startsWith('https://')).map(([, b]) => JSON.stringify(b))};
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
  assert.equal(server.launches[0].name, 'Manager-Session-219-a');
  assert.equal(server.sends.length, 1);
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
  const {f, provider} = desktop();
  await f.api.openNewSub();
  f.el('claude-new-sub-added').value = 'Kept above.\n…\nraw tail words';
  const pending = f.api.refineAdded('sub', 'break');
  assert.equal(f.el('claude-new-sub-send').disabled, true);      // its launch waits for its Refine
  assert.equal(f.el('claude-new-sub-after').textContent, 'Cancel');
  await pending;
  assert.match(provider()[0], /raw tail words/);
  assert.equal(f.el('claude-new-sub-added').value, 'Kept above.\n…\nCheck the overnight test run.');
  f.el('claude-new-sub-added').value = 'fresh words';
  const run = f.api.refineAdded('sub', 'refine');
  f.el('claude-new-sub-added').value = 'fresh words, and more said meanwhile';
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
    assert.equal(server.launches[0].name, 'Manager-Session-220');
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
  const calls = [], launches = [], transcriptions = [];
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
        if(message==='flush') this.port.onmessage?.({data:'done'});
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
      if(url==='/api/dictation') {
        transcriptions.push(options);
        const text='check the overnight test run',at=text.indexOf('overnight');
        return {ok:true,status:200,json:async()=>({text,doubted:[{start:at,end:at+9,text:'overnight'}]})};
      }
      const body=options?.body&&JSON.parse(options.body);
      if (url === '/api/claude/first-messages') return response({schemaVersion:1,backend:'claude',manager:'Hello, Manager-Session-{N}.',subSession:TEMPLATE});
      if (url === '/api/claude/launch-manager') { launches.push(body); return response({schemaVersion:1,backend:'claude',uuid:body.nativeUuid,executionId:'cc-'+body.nativeUuid}); }
      return response({schemaVersion:1,backend:'claude',status:'unavailable',error:'offline '+url},503); }};
  vm.createContext(ctx); vm.runInContext('globalThis.window=globalThis;', ctx);
  vm.runInContext(DEFAULTS + '\n' + CORE + '\n' + SETTINGS + (CONTEXT_SERVICE ? '\n' + CONTEXT_SERVICE : '') + '\n' + ORDER + '\n' + RECORDS + '\n' + DRAFTS, ctx);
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
  return {ctx,api,el,calls,launches,composer,input,saved,storage,transcriptions,
    pill:id=>composer.state().pills[id],
    speak:()=>{assert.ok(worklet,'the real engine constructed its worklet');worklet.port.onmessage({data:new Int16Array(16000).fill(1000)});}};
}

test('phone added boxes: dictated regions use shared doubt and structure mode keeps JSON out of their text', async () => {
  const p = phone();
  for (const which of ['new', 'sub']) {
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
  assert.equal(p.transcriptions.length,2);
  assert.equal(p.launches.length, 0);
});

test('phone added boxes: an applied final structure pass keeps earlier words and doubt cleanup, never its operation JSON',async()=>{
  const clean='Check the overnight test run.',structured='# Overnight run\n\n'+clean;
  const operations=JSON.stringify([{op:'heading',find:clean,replace:structured}]);
  const p=phone({structureReply:async()=>({text:operations,cache:null})});
  for(const which of ['new','sub']) {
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
  assert.equal(p.transcriptions.length,2);
  assert.equal(p.launches.length,0);
});

test('phone ↳: the reason refines alone, RA&S starts the sub-session with the opening then the refined reason; a failed Refine starts nothing', async () => {
  const p = phone();
  p.el('m-sub-form').dataset.name = 'Manager-Session-219-a';
  p.el('m-sub-text').value = 'Greetings · sub-session 219-a of Manager-Session-219.\n\nReason for this sub-session: ';
  const main=p.input('main','my phone draft');
  const id=p.input('sub','uh so check the uh overnight test run');
  assert.equal(p.composer.refine(id).refused,null);await p.composer.settled();
  assert.equal(p.calls.length, 1);
  assert.match(p.calls[0].user, /check the uh overnight test run/);
  assert.doesNotMatch(p.calls[0].user + p.calls[0].system, /Greetings · sub-session/);
  assert.equal(p.el('m-sub-added').value, 'Check the overnight test run.');
  p.composer.undo(id);
  assert.equal(p.el('m-sub-added').value, 'uh so check the uh overnight test run');
  p.ctx.failNext = true;
  assert.equal(p.composer.send(id,{refineFirst:true,afterBreak:true}).refused,null);await p.composer.settled();
  assert.equal(p.launches.length, 0);
  const status=p.el('m-sub-core-status').textContent;
  assert.match(status,/Refine failed: fixture provider down.*words kept/);
  assert.doesNotMatch(status,/Sends once|Waiting|will send/i);
  assert.equal(p.el('m-sub-core-cancel').hidden,true);
  assert.equal(p.pill(id).work.some(job=>job.kind==='send'),false);
  assert.equal(p.pill(id).phase,'writing');
  assert.equal(p.pill(id).text,'uh so check the uh overnight test run');
  assert.equal(p.saved(id).text,'uh so check the uh overnight test run');
  p.ctx.failNext = false;
  const opening='Greetings · sub-session 219-a of Manager-Session-219.\n\nReason for this sub-session: Check the overnight test run.';
  const removals=[],setItem=p.ctx.localStorage.setItem;
  p.ctx.localStorage.setItem=(key,value)=>{
    if(key==='pane_composer_v1'&&!JSON.parse(value).snapshot.pills.some(pill=>pill.id===id)) {
      const held=JSON.parse(p.storage.get('pane_m_v1:composer-launch')||'null');
      removals.push(held?.opening===opening&&held?.phase==='waiting'&&p.launches.length===1);
    }
    return setItem(key,value);
  };
  p.composer.openBox('sub','sub');p.composer.tapPill(id);
  assert.equal(p.composer.send(id,{refineFirst:true}).refused,null);await p.composer.settled();
  assert.equal(p.launches.length, 1);
  assert.equal(p.launches[0].name, 'Manager-Session-219-a');
  const saved = JSON.parse(p.ctx.localStorage.getItem([...Array(p.ctx.localStorage.length).keys()].map(i => p.ctx.localStorage.key(i)).find(k => /launch/.test(k) && !/opencode/.test(k))));
  assert.equal(saved.opening,opening);
  assert.ok(removals.length>0);
  assert.equal(removals.every(Boolean),true);
  assert.equal(p.pill(id),undefined);
  assert.equal(p.saved(id),undefined);
  assert.equal(p.pill(main).text,'my phone draft');
  assert.equal(p.saved(main).text,'my phone draft');
  assert.equal(p.el('m-draft').value, 'my phone draft');
});

test('phone ＋: paragraphs follow the first message; an empty box launches today’s first message exactly', async () => {
  for (const words of ['What I’d like to do is try the box.', '']) {
    const p = phone();
    p.el('m-new-name').value = 'Manager-Session-220'; p.el('m-new-opening').checked = true;
    const id=p.input('new',words);
    assert.equal(p.composer.send(id).refused,null);await p.composer.settled();
    const key = [...Array(p.ctx.localStorage.length).keys()].map(i => p.ctx.localStorage.key(i)).find(k => /launch/.test(k) && !/opencode/.test(k));
    assert.equal(JSON.parse(p.ctx.localStorage.getItem(key)).opening, 'Hello, Manager-Session-220.' + (words ? '\n\n' + words : ''));
    assert.equal(p.el('m-new-added').value, '');
    assert.equal(p.pill(id),undefined);
    assert.equal(p.saved(id),undefined);
  }
});

// Phone session-start box, with a real Claude context read and the frozen-pin events route. eventsMode() is read when
// each pin reply is answered. hold lets a test edit the box, or switch the second read, after the provider is entered.
// holdSecond keeps the checkpoint-2 events reply open until releaseSecond, so a test can edit while that read is in flight.
const PIN = {leafRef:'leaf-ref-frozen', fileEpoch:'file-epoch-frozen', contextIdentity:'context-identity-frozen'};
const CLAUDE = {source:'host', role:'Manager', scope:'main', uuid:OLD, executionId:'cc-'+OLD, generation:1,
  targetRef:'offline-target', backend:'claude', title:'Manager-Session-219'};

function phonePinned({eventsMode = () => 'match', hold = false, holdSecond = false, noContext = false, opencode = false} = {}) {
  const elements = new Map(), node = () => ({children:[],dataset:{},style:{setProperty(){},removeProperty(){}},hidden:false,textContent:'',value:'',disabled:false,selectionStart:0,selectionEnd:0,
    classList:{add(){},remove(){},toggle(){},contains(){return false;}},append(...n){this.children.push(...n);},replaceChildren(...n){this.children=n;},remove(){},
    setAttribute(){},getAttribute(){return null;},removeAttribute(){},toggleAttribute(){},addEventListener(){},removeEventListener(){},focus(){},blur(){},
    setSelectionRange(a,b){this.selectionStart=a;this.selectionEnd=b;},scrollIntoView(){},closest(){return null;},querySelector(){return null;},querySelectorAll(){return [];},
    getClientRects(){return [];},getBoundingClientRect(){return {top:0,bottom:0,height:0};}});
  const el = id => { if (!elements.has(id)) elements.set(id, node()); return elements.get(id); };
  const storage = new Map([['refine_anthropic_api_key','fixture-key']]);
  if (noContext) storage.set('pane_m_v1:no_context', 'true');
  const store = {get length(){return storage.size;},key:i=>[...storage.keys()][i]??null,getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,String(v)),removeItem:k=>storage.delete(k)};
  const urls = [], calls = [], launches = [];
  let release = null, eventsHeld = null, eventsCount = 0;
  const ctx = {console,URL,URLSearchParams,TextEncoder,TextDecoder,AbortController,DOMException,Response,crypto:require('node:crypto').webcrypto,localStorage:store,
    document:{hidden:false,body:node(),documentElement:node(),getElementById:id=>el(id),createElement:()=>node(),createTextNode:t=>({textContent:t}),addEventListener(){},removeEventListener(){},
      querySelector(){return null;},querySelectorAll(){return[];}},
    innerHeight:800,scrollY:0,scrollTo(){},requestAnimationFrame:()=>0,visualViewport:null,matchMedia:()=>({matches:false,addEventListener(){},addListener(){}}),performance:{now:()=>Date.now()},
    navigator:{clipboard:{writeText:async()=>{}},sendBeacon(){return true;}},location:{protocol:'http:',href:'http://pane.test/m',search:'',origin:'http://pane.test'},
    setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},
    fetch:async(url,options)=>{ urls.push(String(url)); const body=options?.body&&JSON.parse(options.body);
      if (String(url).startsWith('/api/claude/context?')) {
        const q = new URL(url, 'http://fixture').searchParams, text = '[USER]\nQuestion\n\n[ASSISTANT]\nAnswer';
        return response({...CLAUDE, ...PIN, schemaVersion:1, backend:'claude', status:'stored', targetRevision:Number(q.get('targetRevision')),
          historyMode:q.get('historyMode'), text, bytes:new TextEncoder().encode(text).length, historyBoundaries:[], leafUuid:null});
      }
      if (String(url).startsWith('/api/claude/events?')) {
        eventsCount++;
        const answer = () => {
          const mode = eventsMode();
          if (mode === 'stale') return response({schemaVersion:1, backend:'claude', status:'changed-context', error:'rewritten prefix'}, 409);
          if (mode === 'outage') return response({error:'bad gateway'}, 502);
          const info = {...CLAUDE, ...PIN, leafUuid:null, schemaVersion:1, backend:'claude'};
          return response({...info, status:'complete', events:[], targetInfo:info});
        };
        if (holdSecond && eventsCount === 2) return new Promise(resolve => { eventsHeld = () => resolve(answer()); });
        return answer();
      }
      if (url === '/api/claude/first-messages') return response({schemaVersion:1,backend:'claude',manager:'Hello, Manager-Session-{N}.',subSession:TEMPLATE});
      if (url === '/api/claude/launch-manager') { launches.push(body); return response({schemaVersion:1,backend:'claude',uuid:body.nativeUuid,executionId:'cc-'+body.nativeUuid}); }
      return response({schemaVersion:1,backend:'claude',status:'unavailable',error:'offline '+url},503); }};
  vm.createContext(ctx); vm.runInContext('globalThis.window=globalThis;', ctx);
  if (opencode) vm.runInContext('globalThis.opcOpenCodeManager={create(){return {valid(){return true;},async context(){return {text:"OpenCode history",historyBoundaries:[],turns:1,bytes:16};}};}};', ctx);
  vm.runInContext(DEFAULTS + '\n' + CORE + '\n' + SETTINGS + (CONTEXT_SERVICE ? '\n' + CONTEXT_SERVICE : '') + '\n' + ORDER + '\n' + RECORDS + '\n' + DRAFTS, ctx);
  ctx.opcRefineCore = {...ctx.opcRefineCore, callWithRetry: async options => { calls.push(options);
    if (!hold) return {text:'Check the overnight test run.',cache:null};
    return new Promise(resolve => { release = () => resolve({text:'Check the overnight test run.',cache:null}); }); }};
  const source = read('m.js').replace(/\nphoneManager\.start\(\);\s*$/, '\n');
  vm.runInContext(__u29Model + '\n' + __u13Reader + '\n' + __u23Selection + '\n' + STRUCTURE_PASS + '\n' + DICTATION + '\n' + COMPOSER_CORE + '\n' + COMPOSER + '\n' + COMPOSER_VIEW + '\n' + PHONE_COMPOSER + '\n' + COMPOSER_DELIVERY + '\n' + source + '\nglobalThis.api=phoneManager;', ctx);
  const api = ctx.api, composer = ctx.opcComposer.get();
  // These boxes are actual core views over the registered phone adapters, not another text owner
  // or a recreation of the deleted private session-start Refine API.
  for (const which of ['sub','new']) {
    composer.openBox(which,which);
    ctx.opcComposerView.mount({composer,box:which,textarea:el('m-'+which+'-added'),document:ctx.document,
      status:el('m-'+which+'-core-status'),undoButton:el('m-'+which+'-undo')});
  }
  el('m-new-runtime').value = 'claude'; el('m-new-model').value = 'claude-opus-5-5'; el('m-new-effort').value = 'xhigh';
  if (opencode) {
    const target = {backend:'opencode', sessionId:'ses_fixture01', witness:'wit-1', capabilities:{send:true}, title:'Manager-Session-9'};
    api.state.target = target; api.state.selected = target.sessionId;
  } else {
    api.state.target = CLAUDE; api.state.selected = CLAUDE.executionId;
  }
  const pinReads = () => urls.filter(u => u.startsWith('/api/claude/events?') || u.startsWith('/api/claude/context?')).length;
  const eventsReads = () => urls.filter(u => u.startsWith('/api/claude/events?')).length;
  const input=(which,words)=>{
    composer.openBox(which,which);
    const id=composer.state().shown[which];composer.type(id,words);return id;
  };
  const queue=(which,{launch=false,...scope}={})=>{
    const id=composer.state().shown[which];
    const event=launch ? composer.send(id,{refineFirst:true,...scope}) : composer.refine(id,scope);
    assert.equal(event.refused,null);
    return {id,settled:composer.settled()};
  };
  const saved=id=>JSON.parse(storage.get('pane_composer_v1')).snapshot.pills.find(p=>p.id===id);
  return {ctx, api, el, calls, launches, urls, storage, composer, input, queue,
    pill:id=>composer.state().pills[id],saved,pinReads,eventsReads,
    release: () => { const go = release; release = null; go(); },
    releaseSecond: () => { const go = eventsHeld; eventsHeld = null; if (go) go(); }, secondHeld: () => eventsCount === 2 && !!eventsHeld};
}

async function untilCalls(p) {
  for (let i = 0; i < 200; i++) { if (p.calls.length) return; await new Promise(r => setImmediate(r)); }
  throw new Error('provider was not called');
}

function reason(p, words = 'raw reason words') {
  p.el('m-sub-form').dataset.name = 'Manager-Session-219-a';
  p.el('m-sub-text').value = 'Greetings · sub-session 219-a of Manager-Session-219.\n\nReason for this sub-session: ';
  return p.input('sub',words);
}

test('phone session-start: an append-tolerant pin applies, and both checkpoints read it', async () => {
  const p = phonePinned();
  const id=reason(p),run=p.queue('sub');await run.settled;
  assert.equal(p.eventsReads(), 2);
  assert.equal(p.calls.length, 1);
  assert.equal(p.el('m-sub-added').value, 'Check the overnight test run.');
  assert.equal(p.pill(id).undo,'raw reason words');
  assert.equal(p.saved(id).undo,'raw reason words');
  assert.equal(p.saved(id).text,'Check the overnight test run.');
  p.composer.undo(id);
  assert.equal(p.el('m-sub-added').value,'raw reason words');
  assert.equal(p.pill(id).undo,'Check the overnight test run.');
  assert.equal(p.saved(id).undo,'Check the overnight test run.');
  p.composer.undo(id);
  assert.equal(p.el('m-sub-added').value,'Check the overnight test run.');
});

test('phone session-start: a stale pin at checkpoint 1 is refused, words kept, provider never called', async () => {
  const p = phonePinned({eventsMode: () => 'stale'});
  const id=reason(p),run=p.queue('sub');await run.settled;
  assert.equal(p.calls.length, 0);
  assert.equal(p.eventsReads(), 1);
  assert.equal(p.el('m-sub-added').value, 'raw reason words');
  assert.equal(p.pill(id).undo,null);
  assert.equal(p.saved(id).text,'raw reason words');
  assert.match(p.pill(id).note,/rewritten prefix/);
  assert.equal(p.launches.length,0);
});

test('phone session-start: a stale pin at checkpoint 2 drops the answer, keeps the words and saves no parked result', async () => {
  let mode = 'match';
  const p = phonePinned({eventsMode: () => mode, hold: true});
  const id=reason(p),run=p.queue('sub');
  await untilCalls(p);
  mode = 'stale';
  p.release();
  await run.settled;
  assert.equal(p.eventsReads(), 2);
  assert.equal(p.el('m-sub-added').value, 'raw reason words');
  assert.equal(p.pill(id).undo,null);
  assert.equal(p.saved(id).text,'raw reason words');
  assert.equal(p.saved(id).undo,null);
  assert.equal(Object.hasOwn(p.pill(id),'alt'),false);
  assert.equal(p.launches.length,0);
});

test('phone session-start: an unedited checkpoint-2 outage fails, parks nothing and applies nothing', async () => {
  let mode = 'match';
  const p = phonePinned({eventsMode: () => mode, hold: true});
  const id=reason(p),run=p.queue('sub');
  await untilCalls(p);
  mode = 'outage';
  p.release();
  await run.settled;
  assert.equal(p.eventsReads(), 2);
  assert.equal(p.el('m-sub-added').value, 'raw reason words');
  assert.equal(p.pill(id).undo,null);
  assert.equal(p.saved(id).text,'raw reason words');
  assert.match(p.pill(id).note,/bad gateway/);
  assert.equal(p.launches.length,0);
});

test('phone session-start: an edited checkpoint-2 outage keeps every edited word without a parked copy or launch', async () => {
  let mode = 'match';
  const p = phonePinned({eventsMode: () => mode, hold: true});
  const id=reason(p),run=p.queue('sub');
  await untilCalls(p);
  p.composer.type(id,'raw reason words and more');
  mode = 'outage';
  p.release();
  await run.settled;
  assert.equal(p.eventsReads(), 2);
  assert.equal(p.el('m-sub-added').value, 'raw reason words and more');
  assert.equal(p.saved(id).text,'raw reason words and more');
  assert.equal(p.pill(id).undo,null);
  assert.equal(Object.hasOwn(p.pill(id),'alt'),false);
  assert.equal(p.launches.length,0);
});

test('phone session-start: explicit no-context takes no pin read and still applies', async () => {
  const p = phonePinned({noContext: true});
  const id=reason(p),run=p.queue('sub');await run.settled;
  assert.equal(p.eventsReads(), 0);
  assert.equal(p.pinReads(), 0);
  assert.equal(p.calls.length, 1);
  assert.equal(p.el('m-sub-added').value, 'Check the overnight test run.');
  assert.equal(p.pill(id).undo,'raw reason words');
  assert.equal(p.saved(id).text,'Check the overnight test run.');
});

test('phone session-start: OpenCode takes no pin read and still applies', async () => {
  const p = phonePinned({opencode: true});
  const id=reason(p),run=p.queue('sub');await run.settled;
  assert.equal(p.eventsReads(), 0);
  assert.equal(p.pinReads(), 0);
  assert.equal(p.calls.length, 1);
  assert.match(p.calls[0].user, /raw reason words/);
  assert.equal(p.el('m-sub-added').value, 'Check the overnight test run.');
  assert.equal(p.saved(id).text,'Check the overnight test run.');
});

test('phone session-start RA&S: a stale pin never starts the session', async () => {
  let mode = 'match';
  const p = phonePinned({eventsMode: () => mode, hold: true});
  const id=reason(p),run=p.queue('sub',{launch:true});
  await untilCalls(p);
  mode = 'stale';
  p.release();
  await run.settled;
  assert.equal(p.launches.length, 0);
  assert.equal(p.el('m-sub-added').value, 'raw reason words');
  assert.equal(p.saved(id).text,'raw reason words');
  assert.equal(p.pill(id).undo,null);
  assert.equal(p.pill(id).work.some(job=>job.kind==='send'),false);
  assert.match(p.pill(id).note,/rewritten prefix/);
});

// An edit typed while checkpoint 2's pin read is in flight, on ↳ and ＋ alike. The read is held open, the box is
// edited, then the reply lands. A reading taken before that await would apply over the typed words.
const ADDED_BOXES = ['sub', 'new'];
const TYPED_DURING = 'raw reason words and more typed meanwhile';

function fillAdded(p, which, words = 'raw reason words') {
  if (which === 'sub') return reason(p,words);
  p.el('m-new-name').value = 'Manager-Session-220';
  p.el('m-new-opening').checked = true;
  return p.input('new',words);
}

async function untilSecond(p) {
  for (let i = 0; i < 200; i++) { if (p.secondHeld()) return; await new Promise(r => setImmediate(r)); }
  throw new Error('checkpoint-2 pin read was not held');
}

test('phone session-start: an edit during a healthy checkpoint-2 read keeps the edited words and drops the answer on ↳ and ＋', async () => {
  for (const which of ADDED_BOXES) {
    const p = phonePinned({holdSecond: true});
    const id=fillAdded(p,which),run=p.queue(which);
    await untilSecond(p);
    p.composer.type(id,TYPED_DURING);
    p.releaseSecond();
    await run.settled;
    assert.equal(p.el('m-' + which + '-added').value, TYPED_DURING, which);
    assert.equal(p.saved(id).text,TYPED_DURING,which);
    assert.equal(p.pill(id).undo,null,which);
    assert.match(p.pill(id).note,/did not apply; words kept/,which);
    assert.equal(p.launches.length,0,which);
  }
});

test('phone session-start: an edit during a checkpoint-2 outage keeps every edited word on ↳ and ＋ with no parked copy', async () => {
  for (const which of ADDED_BOXES) {
    let mode = 'match';
    const p = phonePinned({eventsMode: () => mode, holdSecond: true});
    const id=fillAdded(p,which),run=p.queue(which);
    await untilSecond(p);
    p.composer.type(id,TYPED_DURING);
    mode = 'outage';
    p.releaseSecond();
    await run.settled;
    assert.equal(p.el('m-' + which + '-added').value, TYPED_DURING, which);
    assert.equal(p.saved(id).text,TYPED_DURING,which);
    assert.equal(p.pill(id).undo,null,which);
    assert.equal(Object.hasOwn(p.pill(id),'alt'),false,which);
    assert.match(p.pill(id).note,/bad gateway/,which);
    assert.equal(p.launches.length,0,which);
  }
});

test('phone session-start RA&S: later words stay fresh while the captured pill launches once and clears only after its opening is held, on ↳ and ＋', async () => {
  for (const which of ADDED_BOXES) {
    const p = phonePinned({holdSecond: true});
    const id=fillAdded(p,which),run=p.queue(which,{launch:true});
    await untilSecond(p);
    assert.equal(p.pill(id).text,'raw reason words',which);
    assert.equal(p.pill(id).phase,'waiting',which);
    assert.equal(p.launches.length,0,which);
    const fresh=p.input(which,TYPED_DURING);
    assert.notEqual(fresh,id,which);
    const name=which==='sub'?'Manager-Session-219-a':'Manager-Session-220';
    const opening=which==='sub'
      ? 'Greetings · sub-session 219-a of Manager-Session-219.\n\nReason for this sub-session: Check the overnight test run.'
      : 'Hello, Manager-Session-220.\n\nCheck the overnight test run.';
    // Observe the existing storage boundary only. The real core can remove this input on its ACK
    // only after the unchanged launch protocol holds this exact opening.
    const removals=[],setItem=p.ctx.localStorage.setItem;
    p.ctx.localStorage.setItem=(key,value)=>{
      if(key==='pane_composer_v1'&&!JSON.parse(value).snapshot.pills.some(pill=>pill.id===id)){
        const held=JSON.parse(p.storage.get('pane_m_v1:composer-launch')||'null');
        removals.push({held:held?.opening===opening&&held?.phase==='waiting'&&held?.uuid===p.launches[0]?.nativeUuid,
          launches:p.launches.length});
      }
      return setItem(key,value);
    };
    p.releaseSecond();
    await run.settled;
    assert.equal(p.eventsReads(),2,which);
    assert.equal(p.calls.length,1,which);
    assert.match(p.calls[0].user,/raw reason words/,which);
    assert.doesNotMatch(p.calls[0].user,/Greetings · sub-session|Hello, Manager-Session/,which);
    const context=p.urls.find(url=>url.startsWith('/api/claude/context?'));
    assert.equal(new URL(context,'http://fixture').searchParams.get('targetRef'),CLAUDE.targetRef,which);
    assert.equal(p.launches.length,1,which);
    assert.equal(p.launches[0].name,name,which);
    const held=JSON.parse(p.storage.get('pane_m_v1:composer-launch'));
    assert.equal(held.opening,opening,which);
    assert.equal(held.uuid,p.launches[0].nativeUuid,which);
    assert.ok(removals.length>0,which);
    assert.equal(removals.every(row=>row.held&&row.launches===1),true,which);
    assert.equal(p.pill(id),undefined,which);
    assert.equal(p.saved(id),undefined,which);
    assert.equal(p.composer.state().recent.find(row=>row.id===id)?.sendId,held.uuid,which);
    assert.equal(p.pill(fresh).text,TYPED_DURING,which);
    assert.equal(p.saved(fresh).text,TYPED_DURING,which);
    assert.equal(p.el('m-' + which + '-added').value, TYPED_DURING, which);
    assert.equal(p.urls.some(url=>url==='/api/claude/send'),false,which);
  }
});

test('phone session-start RA&S: public Cancel keeps both pills and starts no launch on ↳ and ＋',async()=>{
  for (const which of ADDED_BOXES) {
    const p=phonePinned({hold:true}),id=fillAdded(p,which),run=p.queue(which,{launch:true});
    await untilCalls(p);
    const fresh=p.input(which,TYPED_DURING);
    assert.notEqual(fresh,id,which);
    assert.equal(p.composer.cancelRefine(id).refused,null,which);
    p.release();await run.settled;
    assert.equal(p.pill(id).text,'raw reason words',which);
    assert.equal(p.saved(id).text,'raw reason words',which);
    assert.equal(p.pill(id).phase,'writing',which);
    assert.equal(p.pill(id).sendId,null,which);
    assert.equal(p.pill(id).work.some(job=>job.kind==='send'),false,which);
    assert.match(p.pill(id).note,/cancelled/,which);
    assert.equal(p.pill(fresh).text,TYPED_DURING,which);
    assert.equal(p.saved(fresh).text,TYPED_DURING,which);
    assert.equal(p.el('m-'+which+'-added').value,TYPED_DURING,which);
    assert.equal(p.launches.length,0,which);
    assert.equal(p.urls.some(url=>url==='/api/claude/launch-manager'||url==='/api/claude/send'),false,which);
  }
});
