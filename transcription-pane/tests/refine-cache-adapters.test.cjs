// Adapter checks for the whole-conversation Refine context: the shared history-mode setting, OpenCode pagination
// to exhaustion, Claude historyMode/boundaries, the exact user-text and history-boundary hand-off, and the measured
// cache readout. Offline VM doubles only: no key, provider, host or real network.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const { pane, contentText } = require('./pane-fixture.cjs');

const ref = c => c.repeat(32), uuid = '11111111-1111-4111-8111-111111111111';
const SEPARATOR = '\n\n---\n\n';
const json = value => JSON.stringify(value); // boundary objects are made inside the page VM's realm

function hostTarget(extra = {}) {
  return {schemaVersion:1, backend:'claude', targetRef:ref('T'), storeRef:ref('S'), sessionRef:ref('J'), scopeRef:ref('M'),
    leafRef:ref('L'), fileEpoch:ref('E'), uuid, leafUuid:null, source:'host', scope:'main', title:'Manager',
    executionId:'cc-'+uuid, generation:1, role:'Manager', capabilities:{nativeInput:true, controls:true}, ...extra};
}

// One chronological message list served newest-first in one-message pages, as OpenCode's order=desc pages do.
function opencodeHistory(f, specs, plainReply = null) {
  const descending = specs.slice().reverse(), paths = [];
  const priorFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => {
    if (!String(url).startsWith('/api/opencode/context?')) return priorFetch(url, options);
    paths.push(String(url));
    const q = new URL(String(url), 'http://fixture').searchParams;
    const expected = expectedHistory(specs);
    const result = plainReply || {text:expected.text,
      historyBoundaries:boundariesFor(expected.blocks,specs.map(m=>m.id)),
      users:specs.filter(m=>m.type === 'user').length};
    const data = {schemaVersion:1,backend:'opencode',sessionId:q.get('id'),
      historyMode:q.get('historyMode'),...result,bytes:Buffer.byteLength(result.text)};
    return {ok:true,status:200,json:async()=>data,text:async()=>JSON.stringify(data)};
  };
  f.ctx.oc = async (_method, path) => {
    paths.push(path);
    const match = /[?&]cursor=([^&]+)/.exec(path);
    const index = match ? Number(match[1].slice(1)) : 0;
    return { data: [descending[index]], cursor: index + 1 < descending.length ? { next: 'c' + (index + 1) } : null };
  };
  return paths;
}
// The page's own filter: prose text parts only, tools excluded, both sides trimmed.
function messageText(m) { return m.type === 'user' ? (m.text || '').trim() : (m.content || []).filter(p => p && p.type === 'text' && p.text).map(p => p.text).join('\n\n').trim(); }
function expectedHistory(specs) {
  const blocks = specs.map(m => (m.type === 'user' ? '[USER]' : '[ASSISTANT]') + '\n' + messageText(m));
  return { text: blocks.join(SEPARATOR), blocks };
}
function boundariesFor(blocks, ids) {
  let end = 0;
  return blocks.map((block, i) => { end += (i ? SEPARATOR.length : 0) + block.length; return { id: ids[i], end }; });
}
function alternating(count, textFor) {
  return Array.from({length:count}, (_, i) => i % 2
    ? { id:'msg-a' + i, type:'assistant', content:[{ type:'text', text:textFor(i) }] }
    : { id:'msg-u' + i, type:'user', text:textFor(i) });
}

test('U31-P8 legacy session route replaces the ten-page client walk', async () => {
  const specs = alternating(10, i => 'MESSAGE_' + i + '_' + 'x'.repeat(6000) + '_END_' + i); // beyond eight pages AND 50 KiB
  specs[3].content.push({ type:'tool', input:'EXCLUDED_TOOL_INPUT' });
  const f = pane();
  const paths = opencodeHistory(f, specs);
  const ctx = await f.api.buildContext('ses_whole');
  const expected = expectedHistory(specs);
  assert.equal(f.storage.get('refine_history_mode'), undefined, 'whole is the default and is not written');
  assert.equal(paths.length, 1, 'one server context read replaces the client page walk');
  const request = new URL(paths[0], 'http://fixture');
  assert.equal(request.pathname,'/api/opencode/context');
  assert.equal(request.searchParams.get('id'),'ses_whole');
  assert.equal(request.searchParams.has('witness'),false);
  assert.equal(request.searchParams.has('budgetBytes'),false);
  assert.equal(ctx.historyMode, 'whole');
  assert.equal(ctx.text, expected.text);
  assert.equal(ctx.bytes, Buffer.byteLength(expected.text));
  assert.ok(ctx.bytes > 50 * 1024);
  assert.equal(ctx.turns, 10); assert.equal(ctx.users, 5);
  assert.equal(json(ctx.historyBoundaries), json(boundariesFor(expected.blocks, specs.map(m => m.id))));
  assert.equal(ctx.historyBoundaries.at(-1).end, expected.text.length, 'the next block owns its leading separator');
  assert.doesNotMatch(ctx.text, /EXCLUDED_TOOL_INPUT/, 'tool calls never enter Refine history');
});

test('U31-P8 budgeted session route replaces the eight-page client cap', async () => {
  const specs = alternating(10, i => 'SHORT_' + i);
  const whole = pane(); opencodeHistory(whole, specs);
  const wholeCtx = await whole.api.buildContext('ses_whole');
  assert.equal(wholeCtx.historyBoundaries.at(-1).end, wholeCtx.text.length);

  const f = pane(); f.storage.set('refine_history_mode', 'budgeted'); f.storage.set('pane_context_kb', '400');
  const paths = opencodeHistory(f, specs);
  const ctx = await f.api.buildContext('ses_budgeted');
  assert.equal(ctx.historyMode, 'budgeted');
  assert.equal(paths.length, 1, 'one server read, not eight client pages');
  const q = new URL(paths[0], 'http://fixture').searchParams;
  assert.equal(q.get('historyMode'),'budgeted');
  assert.equal(q.get('budgetBytes'),String(400 * 1024));
  assert.equal(q.has('witness'),false);
  assert.equal(ctx.turns, 10, 'all ten eligible messages fit the selected server budget');
  assert.equal(ctx.historyBoundaries.at(-1).end, ctx.text.length);

  const cropped = pane(); cropped.storage.set('refine_history_mode', 'budgeted'); cropped.storage.set('pane_context_kb', '5');
  const newest='[ASSISTANT]\nLONG_9_'+'y'.repeat(4000);
  opencodeHistory(cropped, alternating(10, i => 'LONG_' + i + '_' + 'y'.repeat(4000)),
    {text:newest,historyBoundaries:[{id:'msg-a9',end:newest.length}],users:0});
  const small = await cropped.api.buildContext('ses_small');
  assert.ok(small.bytes <= 5 * 1024 + 7, 'the explicit budget is enforced (' + small.bytes + ')');
  assert.ok(small.text.includes('LONG_9_'), 'the newest block survives');
  assert.equal(small.historyBoundaries.at(-1).end, small.text.length);
});

test('Claude context asks for the chosen history mode, omits the budget for whole, and tolerates absent boundaries', async () => {
  const t = hostTarget(), text = '[USER]\nfirst prose\n\n[ASSISTANT]\nsecond prose';
  const context = {...t, status:'stored', targetRevision:0, contextIdentity:ref('C'), text, bytes:Buffer.byteLength(text),
    turns:2, users:1, readAt:10};
  const reads = [], f = pane();
  f.ctx.fetch = async url => { reads.push(String(url)); return {ok:true, text:async()=>JSON.stringify(context)}; };
  f.api.state.backend = 'claude'; f.api.state.claudeTarget = t;
  const whole = await f.api.buildContext(f.api.freezeRefineTarget());
  assert.equal(reads.length, 1);
  const wholeQuery = new URL(reads[0], 'http://fixture').searchParams;
  assert.equal(wholeQuery.get('historyMode'), 'whole');
  assert.equal(wholeQuery.has('budgetBytes'), false);
  assert.equal(whole.historyMode, 'whole');
  assert.equal(json(whole.historyBoundaries), '[]', 'an old reader without boundary metadata is still usable');

  f.storage.set('refine_history_mode', 'budgeted'); f.storage.set('pane_context_kb', '5');
  const budgeted = await f.api.buildContext(f.api.freezeRefineTarget());
  const budgetedQuery = new URL(reads[1], 'http://fixture').searchParams;
  assert.equal(budgetedQuery.get('historyMode'), 'budgeted');
  assert.equal(budgetedQuery.get('budgetBytes'), String(5 * 1024));
  assert.equal(budgeted.historyMode, 'budgeted');
});

test('Claude whole history carries optional cache hints without blocking text, and still validates identity', async () => {
  const t = hostTarget(), text = '[USER]\nfirst\n\n---\n\n[ASSISTANT]\nsecond', first = text.indexOf('\n\n---');
  const base = {...t, status:'stored', targetRevision:0, contextIdentity:ref('C'), text, bytes:Buffer.byteLength(text),
    turns:2, users:1, readAt:10, historyMode:'whole'};
  const f = pane(); let context = {...base, historyBoundaries:[{id:'msg-1', end:first}, {id:'msg-2', end:text.length}]};
  f.ctx.fetch = async () => ({ok:true, text:async()=>JSON.stringify(context)});
  f.api.state.backend = 'claude'; f.api.state.claudeTarget = t;
  const ctx = await f.api.buildContext(f.api.freezeRefineTarget());
  assert.equal(json(ctx.historyBoundaries), json([{id:'msg-1', end:first}, {id:'msg-2', end:text.length}]));
  assert.equal(ctx.historyBoundaries.at(-1).end, text.length);

  for (const [label, bad] of [
    ['not a list', 'nope'],
    ['not increasing', [{id:'a', end:first}, {id:'b', end:first}]],
    ['past the text', [{id:'a', end:text.length + 1}]],
    ['not an integer', [{id:'a', end:1.5}]],
  ]) {
    context = {...base, historyBoundaries:bad};
    const result = await f.api.buildContext(f.api.freezeRefineTarget());
    assert.equal(result.text, text, label + ': optional cache metadata must not prevent Refine');
    const built = f.ctx.opcRefineCore.buildRequest({ transcription:'dictation', history:result.text,
      historyBoundaries:result.historyBoundaries, parts:vm.runInContext('({system:REFINE_DEFAULT_SYSTEM_PROMPT,context:REFINE_DEFAULT_CONTEXT_PREAMBLE,transcription:REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE,finalfence:REFINE_DEFAULT_FINAL_FENCE})', f.ctx) });
    assert.equal(contentText(built.anthropicUser), built.user, label);
  }
  // A response that says it applied a different mode than the one asked for is a visible mismatch.
  context = {...base, historyMode:'budgeted'};
  await assert.rejects(f.api.buildContext(f.api.freezeRefineTarget()), /history mode mismatch/);
  // Identity checks still run even though the byte budget is not.
  context = {...base, sessionRef:ref('X'), historyBoundaries:[]};
  await assert.rejects(f.api.buildContext(f.api.freezeRefineTarget()), /identity\/epoch\/schema/);
});

test('an old or invalid saved budget cannot block whole history; budgeted runs with the shared default and says so', async () => {
  const t = hostTarget(), text = 'whole prose';
  const context = {...t, status:'stored', targetRevision:0, contextIdentity:ref('C'), text, bytes:Buffer.byteLength(text),
    turns:1, users:0, readAt:10, historyMode:'whole'};
  const f = pane(); f.storage.set('pane_context_kb', '401'); // an invalid saved budget
  f.ctx.fetch = async (url) => {
    const query = new URL(url, 'http://fixture').searchParams;
    return {ok:true, text:async()=>JSON.stringify({...context, historyMode:query.get('historyMode')})};
  };
  f.api.state.backend = 'claude'; f.api.state.claudeTarget = t;
  assert.equal((await f.api.buildContext(f.api.freezeRefineTarget())).text, text, 'whole history ignores the saved budget');
  // U32's one invalid-value policy: budgeted no longer throws on the invalid saved budget —
  // the read runs with the shared 50 KiB default and the resolver marks the substitution.
  f.storage.set('refine_history_mode', 'budgeted');
  f.ctx.fetch = async (url) => {
    const query = new URL(url, 'http://fixture').searchParams;
    assert.equal(query.get('budgetBytes'), String(50 * 1024), 'the invalid budget resolves to the shared 50 KiB default');
    return {ok:true, text:async()=>JSON.stringify({...context, historyMode:'budgeted'})};
  };
  assert.equal((await f.api.buildContext(f.api.freezeRefineTarget())).text, text);
  assert.match(vm.runInContext('opcRefineResolver.budgetFor(settingsStorage).invalid', f.ctx), /5–400 KiB/);
});

test('the desktop selector defaults to whole, reads an invalid saved value as whole, and switches back in one click', () => {
  const f = pane(); f.api.wireSettings();
  assert.equal(f.el('history-mode').value, 'whole');
  assert.equal(f.storage.get('refine_history_mode'), undefined);
  f.el('history-mode').onchange({target:{value:'budgeted'}});
  assert.equal(f.storage.get('refine_history_mode'), 'budgeted');
  f.el('history-mode').onchange({target:{value:'whole'}});
  assert.equal(f.storage.get('refine_history_mode'), 'whole');

  const g = pane({storage:new Map([['refine_history_mode','bogus']])}); g.api.wireSettings();
  assert.equal(g.el('history-mode').value, 'whole', 'an old/invalid value reads as the default');
});

// A settled-contract core double: it records what the adapter hands the core, then answers the call without a
// provider. The real refine-core.js is already loaded underneath, so request assembly is the production one.
function contractCore() {
  const seen = { build:[], call:[] };
  return { seen, coreHook(ctx) {
    const core = ctx.opcRefineCore;
    ctx.opcRefineCore = Object.freeze({...core,
      buildRequest: (options) => { seen.build.push(options); return core.buildRequest(options); },
      callWithRetry: async (options) => { seen.call.push(options); return {text:'cleaned', cost:null, estimated:false, cache:seen.cache}; },
    });
  } };
}

test('desktop Refine hands the core the exact user text and request boundaries; the subscription route owns native caching', async () => {
  const probe = contractCore(), f = pane({coreHook:probe.coreHook});
  const specs = alternating(2, i => 'prose ' + i);
  opencodeHistory(f, specs);
  f.api.state.target = {id:'ses_cache'};
  f.box.value = 'raw words';
  await f.api.refine();
  assert.equal(f.box.value, 'cleaned');
  const built = probe.seen.build.at(-1), call = probe.seen.call.at(-1);
  const expected = expectedHistory(specs);
  assert.equal(json(built.historyBoundaries), json(boundariesFor(expected.blocks, specs.map(m => m.id))));
  assert.equal(contentText(call.anthropicUser), call.user, 'the shared blocks carry the exact same user text');
  assert.equal(call.anthropicUser.at(-1).type, 'text');
  assert.equal(Object.hasOwn(call, 'cacheKey'), false, 'the browser no longer places a cache breakpoint');
  assert.equal(probe.seen.call.length, 1);
});

test('no browser cache key is handed across a host generation resume or for deliberate no-context', async () => {
  const keys = [];
  for (const generation of [1, 7]) {
    const t = hostTarget({generation}), text = '[USER]\nfirst prose';
    const context = {...t, status:'stored', targetRevision:0, contextIdentity:ref('C'), text, bytes:Buffer.byteLength(text),
      turns:1, users:1, readAt:10, historyMode:'whole', historyBoundaries:[{id:'m1', end:text.length}]};
    const probe = contractCore(), f = pane({coreHook:probe.coreHook});
    f.ctx.fetch = async url => String(url).startsWith('/api/claude/context?')
      ? {ok:true, text:async()=>JSON.stringify(context)}
      : {ok:true, text:async()=>JSON.stringify({...t, contextIdentity:ref('C'), status:'complete', targetInfo:{...t, contextIdentity:ref('C')}})};
    f.api.state.backend = 'claude'; f.api.state.claudeTarget = t;
    f.box.value = 'raw words';
    await f.api.refine();
    assert.equal(f.box.value, 'cleaned', 'generation ' + generation);
    assert.equal(Object.hasOwn(probe.seen.call.at(-1), 'cacheKey'), false);
    keys.push(probe.seen.call.at(-1).user);
  }
  assert.equal(json(keys), json([keys[0], keys[0]]), 'the same conversation gives the same subscription prompt');

  const probe = contractCore(), g = pane({coreHook:probe.coreHook});
  g.api.state.backend = 'claude'; g.storage.set('pane_claude_no_context_v1', 'true');
  g.box.value = 'raw words';
  await g.api.refine();
  assert.equal(Object.hasOwn(probe.seen.call.at(-1), 'cacheKey'), false);
  assert.equal(probe.seen.call.at(-1).anthropicUser.length, 1, 'no conversation prose is present');
});

test('the real provider-reported cache counts appear beside the desktop cost line, and nothing is shown for routers', async () => {
  const probe = contractCore(); probe.seen.cache = {read:31744, write:1434};
  const f = pane({coreHook:probe.coreHook});
  opencodeHistory(f, [{id:'msg-u1', type:'user', text:'prose'}]);
  f.api.state.target = {id:'ses_whole'};
  f.box.value = 'raw words';
  await f.api.refine();
  assert.match(f.el('cost-info').textContent, /cache: read 31\.7K · wrote 1\.4K/);
  assert.match(f.el('cost-info').textContent, /total: \$0\.00/, 'no cost was invented from cache counts');

  const router = pane({provider:'openrouter', coreHook:contractCore().coreHook});
  router.box.value = 'raw words';
  await router.api.refine();
  assert.doesNotMatch(router.el('cost-info').textContent, /cache:/);
});

test('a provider-reported unknown cache count reads as unknown, never as zero', () => {
  const f = pane();
  assert.equal(vm.runInContext('opcRefineCore.cacheSummary({read:null,write:null})', f.ctx), 'cache: read — · wrote —');
  assert.equal(vm.runInContext('opcRefineCore.cacheSummary(undefined)', f.ctx), '');
});

// The new adapter cases use the actual context/pin owners and an inert provider boundary.
const u31Read = name => fs.readFileSync(path.join(__dirname,'../static',name),'utf8');
const u31Response = (data,status=200) => ({ok:status<400,status,
  text:async()=>JSON.stringify(data),json:async()=>data});
const u31Info = (target,extra={}) => {
  const info={...target,contextIdentity:ref('C'),...extra};
  return {...info,schemaVersion:1,backend:'claude',status:'complete',events:[],targetInfo:info};
};
function u31Desktop({hold=false,drafts=false}={}) {
  const target=hostTarget(), seen={calls:[],contexts:[],pins:[]};
  let revision=1, pinMode='match', release=null, contextFailure=null;
  const f=pane({coreHook(ctx) {
    const real=ctx.opcRefineCore;
    ctx.opcRefineCore={...real,callWithRetry:async options=>{
      seen.calls.push(options);
      if (hold) await new Promise(resolve=>{release=resolve;});
      return {text:'cleaned',cost:null,cache:null};
    }};
  }});
  f.run=code=>vm.runInContext(code,f.ctx);
  if (drafts) {
    vm.runInContext(u31Read('edit-records.js')+'\n'+u31Read('drafts.js'),f.ctx);
    f.box.style.setProperty=()=>{};
    f.run("drafts=opcDrafts.create({prefix:'pane_drafts_v1',page:state.pageEpoch});shownDraft=drafts.load($('transcript').value).id;");
  }
  f.api.state.backend='claude';f.api.state.claudeTarget=target;
  f.ctx.fetch=async url=>{
    const u=new URL(String(url),'http://fixture');
    if (u.pathname === '/api/claude/context') {
      seen.contexts.push(u);
      if (contextFailure) return u31Response({schemaVersion:1,backend:'claude',status:'read-failure',error:contextFailure},502);
      const text='[USER]\nConversation turn '+revision+' 😀';
      return u31Response({...target,schemaVersion:1,status:'stored',targetRevision:Number(u.searchParams.get('targetRevision')),
        contextIdentity:ref('C'),text,bytes:Buffer.byteLength(text),turns:1,users:1,readAt:10,
        historyMode:u.searchParams.get('historyMode'),historyBoundaries:[{id:'u'+revision,end:text.length}]});
    }
    if (u.pathname === '/api/claude/events') {
      seen.pins.push(u);
      if (pinMode === 'rewrite' || pinMode === 'generation') return u31Response({schemaVersion:1,backend:'claude',
        status:pinMode === 'rewrite'?'changed-context':'stale-generation',error:'frozen context changed'},409);
      return u31Response(u31Info(target,pinMode === 'append'?{leafUuid:'33333333-3333-4333-8333-333333333333'}:{}));
    }
    throw new Error('Unexpected fixture request: '+url);
  };
  return {...f,target,seen,grow(){revision++;},setPin(mode){pinMode=mode;},
    failContext(message){contextFailure=message;},release(){const go=release;release=null;go();},
    async untilCall(){for(let i=0;i<200&&!seen.calls.length;i++)await new Promise(r=>setImmediate(r));
      assert.ok(seen.calls.length,'The inert provider was reached');}};
}
test('U31-P8 host jobs read fresh context',async()=>{
  const f=u31Desktop();f.box.value='first raw words';await f.api.refine();
  f.grow();f.box.value='second raw words';await f.api.refine();
  assert.equal(f.seen.contexts.length,2);
  assert.match(f.seen.calls[0].user,/Conversation turn 1/);
  assert.match(f.seen.calls[1].user,/Conversation turn 2/);
  assert.equal(f.api.readOriginals()[0].text,'second raw words');
});
for (const mode of ['append','rewrite','generation']) test(`U31-P8 host append rewrite and generation decisions / ${mode}`,async()=>{
  const f=u31Desktop({hold:true,drafts:true}),raw='original dictated words';
  f.box.value=raw;f.api.draftChanged();
  const id=f.run('drafts.activeId()'),job=f.api.refine();
  await f.untilCall();f.setPin(mode);f.release();await job;
  if (mode === 'append') {
    assert.equal(f.box.value,'cleaned');
    assert.equal(f.run(`drafts.get('${id}').alt?.text`),raw);
    assert.equal(f.run(`drafts.get('${id}').alt?.kind`),'original');
  }
  else {
    assert.equal(f.box.value,raw);
    assert.equal(f.run(`drafts.get('${id}').text`),raw);
    const alternate=f.run(`drafts.get('${id}').alt`);
    if (alternate) {
      assert.equal(alternate.text,'cleaned');assert.equal(alternate.kind,'refined');
    } else assert.match(f.el('status').textContent,/frozen context changed|source\/path\/epoch changed/);
  }
});
test('U31-P8 journal context delegates through its own transport',async()=>{
  const f=pane(),target={backend:'opencode',sessionId:'ses_u31manager01',witness:'a'.repeat(64)},calls=[];
  const journal=f.ctx.opcOpenCodeManager.create({prefix:'u31',storage:f.ctx.localStorage,fetch:async(url,options)=>{
    calls.push({url,options});const q=new URL(String(url),'http://fixture').searchParams,text='[USER]\nOwned history 😀';
    return u31Response({schemaVersion:1,backend:'opencode',target,historyMode:q.get('historyMode'),text,
      bytes:Buffer.byteLength(text),users:1,historyBoundaries:[{id:'u1',end:text.length}],contextHash:'not a pin'});
  }});
  const signal=new AbortController().signal;
  const s=await journal.context(target,'budgeted',81920,signal);
  assert.equal(calls.length,1);assert.equal(calls[0].options.signal,signal);
  assert.equal(new URL(calls[0].url,'http://fixture').searchParams.get('budgetBytes'),'81920');
  assert.equal(s.contextSlice,1,'The journal returns the real service slice');
  assert.equal(s.sourceWitness.kind,'opencode-manager');
  assert.equal(JSON.stringify(s.sourceWitness).includes('contextHash'),false);
});
for (const chain of [false,true]) test(`U31-P8 background job keeps Manager A during a held read / ${chain?'RA&S':'Refine'}`,async()=>{
  const f=u31Desktop({drafts:true}),A=f.target,B=hostTarget({targetRef:ref('B'),sessionRef:ref('K'),scopeRef:ref('P'),
    uuid:'22222222-2222-4222-8222-222222222222',executionId:'cc-22222222-2222-4222-8222-222222222222',title:'Manager B'});
  const prior=f.ctx.fetch,posts=[],receipts=new Map();let releaseRead,held=false;
  const authority=t=>({schemaVersion:1,backend:'claude',targetRef:t.targetRef,sessionRef:t.sessionRef,
    scopeRef:t.scopeRef,status:'authority',source:'host',role:t.role,executionId:t.executionId,generation:t.generation,
    targetInfo:{...t,leafRef:null,fileEpoch:null,leafUuid:null,contextIdentity:null,status:'authority'}});
  f.ctx.fetch=async(url,options)=>{
    const u=new URL(String(url),'http://fixture');
    if (u.pathname === '/api/claude/context') {
      const response=await prior(url,options);held=true;
      await new Promise(resolve=>{releaseRead=resolve;});return response;
    }
    if (u.pathname === '/api/claude/target') return u31Response(authority(u.searchParams.get('targetRef') === B.targetRef?B:A));
    if (u.pathname === '/api/claude/state') return u31Response({...A,schemaVersion:1,backend:'claude',
      liveState:{state:'ready',owner:'live',pending_message_uuids:[]}});
    if (u.pathname === '/api/claude/send') {
      const body=JSON.parse(options.body);posts.push(body);
      const receipt={execution_id:A.executionId,generation:A.generation,message_uuid:body.messageUuid,
        original:body.original,submitted:body.submitted,durable:true,acknowledged:true,started:true,
        completed:false,status:'acknowledged'};
      receipts.set(body.messageUuid,receipt);
      return u31Response({...A,schemaVersion:1,backend:'claude',receipt});
    }
    if (u.pathname === '/api/claude/receipt') return u31Response({...A,schemaVersion:1,backend:'claude',
      receipt:receipts.get(u.searchParams.get('messageUuid')) || null});
    return prior(url,options);
  };
  f.box.value='words for Manager A';f.api.draftChanged();
  const first=f.run('drafts.activeId()'),job=chain?f.run("refineAndSend('refine')"):f.api.refine();
  for(let i=0;i<200&&!held;i++)await new Promise(r=>setImmediate(r));
  assert.equal(held,true,'The context read, not only the provider, is held');
  f.run('revokeManagerAuthority()');
  await f.api.acceptClaudeTarget(B.targetRef,f.api.state.targetRevision,()=>true);
  f.run('switchDraft(null)');f.box.value='new dictation for Manager B';f.api.draftChanged();
  const second=f.run('drafts.activeId()');
  assert.notEqual(first,second);
  releaseRead();await job;
  assert.equal(f.box.value,'new dictation for Manager B');
  assert.equal(f.api.state.claudeTarget.executionId,B.executionId);
  assert.ok(f.seen.contexts.every(u=>u.searchParams.get('targetRef') === A.targetRef));
  assert.match(f.seen.calls[0].user,/Conversation turn 1/);
  if (chain) {
    assert.equal(posts.length,1);
    assert.equal(posts[0].targetRef,A.targetRef);
    assert.equal(posts[0].submitted,'cleaned');
  } else assert.equal(f.run(`drafts.get('${first}').text`),'cleaned');
});
test('U31-P8 required context failure and explicit none stay distinct',async()=>{
  const f=u31Desktop(),raw='words that must stay';
  f.failContext('source offline');f.box.value=raw;await f.api.refine();
  assert.equal(f.seen.calls.length,0);assert.equal(f.box.value,raw);
  assert.equal(f.api.readOriginals()[0].text,raw);
  const n=u31Desktop();n.storage.set('pane_claude_no_context_v1','true');n.box.value='explicit none words';
  await n.api.refine();
  assert.equal(n.seen.contexts.length,0);assert.equal(n.seen.pins.length,0);
  assert.equal(n.seen.calls.length,1);assert.equal(n.box.value,'cleaned');
});
test('U31-P8 dead handle starts existing recovery',async()=>{
  const f=pane(),old=hostTarget(),fresh={...old,targetRef:ref('N'),sessionRef:ref('K'),scopeRef:ref('P')};
  f.api.state.backend='claude';f.api.state.claudeTarget=old;f.api.state.claudeTargetHint=old;
  f.box.value='words after a pane restart';
  let release;const gate=new Promise(resolve=>{release=resolve;});
  const calls=[];
  f.ctx.fetch=async url=>{
    calls.push(String(url));
    if (String(url).includes('targetRef='+old.targetRef)) return u31Response(
      {schemaVersion:1,backend:'claude',status:'stale',error:'host handle expired; reselect'},409);
    if (url === '/api/claude/sessions?details=0&native=0&executionId='+encodeURIComponent(old.executionId)) {
      await gate;return u31Response({schemaVersion:1,backend:'claude',status:'complete',hasMore:false,
        sessions:[{...fresh,state:'ready',scopes:[{label:'main',scopeRef:fresh.scopeRef}]}]});
    }
    const info={...fresh,leafRef:null,fileEpoch:null,leafUuid:null,contextIdentity:null,status:'authority'};
    return u31Response({schemaVersion:1,backend:'claude',status:'authority',source:'host',role:fresh.role,
      targetRef:fresh.targetRef,sessionRef:fresh.sessionRef,scopeRef:fresh.scopeRef,
      executionId:fresh.executionId,generation:fresh.generation,targetInfo:info});
  };
  await f.api.refine();
  assert.equal(f.box.value,'words after a pane restart');
  assert.match(f.el('status').textContent,/handle expired after a server restart/);
  release();
  for(let i=0;i<200&&f.api.state.claudeTarget?.targetRef!==fresh.targetRef;i++)await new Promise(r=>setImmediate(r));
  assert.equal(f.api.state.claudeTarget.targetRef,fresh.targetRef);
  assert.equal(calls.filter(u=>u.startsWith('/api/claude/context?')).length,1,'Refine never retries itself');
});
test('U31-P8 OpenCode target witness remains independent of text hash',async()=>{
  const f=pane(),target={backend:'opencode',sessionId:'ses_u31manager01',witness:'a'.repeat(64)};
  f.api.state.backend='claude';f.api.state.ocManagerTarget=target;
  let changed=false,n=0;const calls=[];
  f.ctx.fetch=async(url)=>{
    calls.push(String(url));const text='[USER]\nHistory '+(++n);
    const actual={...target,...(changed?{witness:'b'.repeat(64)}:{})};
    if (String(url).startsWith('/api/opencode/manager?')) return u31Response(
      {schemaVersion:1,backend:'opencode',target:actual,capabilities:{send:true}});
    return u31Response({schemaVersion:1,backend:'opencode',target,historyMode:'whole',text,
      bytes:Buffer.byteLength(text),users:1,historyBoundaries:[{id:'u',end:text.length}],contextHash:'hash '+n});
  };
  const frozen=f.api.freezeRefineTarget(),ctx=await f.api.buildContext(frozen);
  await f.api.revalidateRefineTarget(frozen,undefined,ctx);
  assert.ok(calls.some(u=>u.startsWith('/api/opencode/manager?')));
  changed=true;
  await assert.rejects(f.api.revalidateRefineTarget(frozen,undefined,ctx),/OpenCode Manager witness changed/);
});
test('U31-P8 native and no-context authority paths are preserved',async()=>{
  const f=pane(),target=hostTarget({source:'windows-history',executionId:null,generation:null,leafUuid:uuid});
  delete target.executionId;delete target.generation;
  f.api.state.backend='claude';f.api.state.claudeTarget=target;
  const text='[USER]\nNative prose',calls=[];let changed=false;
  f.ctx.fetch=async url=>{
    calls.push(String(url));
    if (String(url).startsWith('/api/claude/context?')) return u31Response({...target,status:'stored',targetRevision:0,
      text,bytes:Buffer.byteLength(text),turns:1,users:1,readAt:10,historyMode:'whole',historyBoundaries:[]});
    return u31Response(u31Info(target,changed?{leafRef:ref('X')}:{}));
  };
  const frozen=f.api.freezeRefineTarget(),ctx=await f.api.buildContext(frozen);
  await f.api.revalidateRefineTarget(frozen,undefined,ctx);
  changed=true;
  await assert.rejects(f.api.revalidateRefineTarget(frozen,undefined,ctx),/source\/path\/epoch changed/);
  changed=false;
  await f.api.revalidateRefineTarget(frozen);
  assert.ok(calls.at(-1).startsWith('/api/claude/events?targetRef='));
  assert.equal(new URL(calls.at(-1),'http://fixture').searchParams.has('leafRef'),false);
});
