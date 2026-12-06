const test=require('node:test'), assert=require('node:assert/strict');
const {pane}=require('./pane-fixture.cjs');
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const A='ses_managerAAAA',B='ses_managerBBBB',W='ses_workerCCCCC';
const model={providerID:'openai',id:'gpt-fixture',variant:'high'};
const tick=async()=>{for(let i=0;i<8;i++)await new Promise(r=>setImmediate(r))};
function setup({storage,lose=false,missing=false,defer=false}={}) {
  const f=pane({storage,response:{content:[{type:'text',text:'Refined fixture'}],stop_reason:'end_turn'}}), provider=f.ctx.fetch;
  const calls=[],records=new Map(),states=new Map([A,B].map((sid,i)=>[sid,{schemaVersion:1,backend:'opencode',sessionId:sid,
    target:{backend:'opencode',sessionId:sid,witness:(i?'b':'a').repeat(64)},title:'Manager '+sid,agent:'manager',model:{...model},busy:true,
    capabilities:{send:true,control:true,context:true},context:{usedTokens:1234,window:872000,basis:'input + cache read + cache write + output + reasoning',measuredAt:1000}}]));
  const server={calls,records,states,lose,missing,defer,release:null}; let serial=0;
  const response=(data,status=200)=>{const raw=JSON.stringify(data);return {ok:status<400,status,json:async()=>JSON.parse(raw),text:async()=>raw}};
  f.ctx.fetch=async(url,opts={})=>{
    if(url.startsWith('https://'))return provider(url,opts);
    const u=new URL(url,'http://fixture'),path=u.pathname,q=u.searchParams,body=opts.body&&JSON.parse(opts.body);
    calls.push({url,path,body});
    if(path==='/api/opencode/manager')return response(states.get(q.get('id')) || {error:'not a Manager'},states.has(q.get('id'))?200:409);
    if(path==='/api/opencode/manager-models'||path==='/api/opencode/launch-defaults')return response({schemaVersion:1,backend:'opencode',agents:['manager','manager-gpt'],models:[{...model,variants:{low:{},high:{},max:{}}}],mcp:[{name:'workflowy',status:'connected'}]});
    if(path==='/api/opencode/context'){
      const target=states.get(q.get('id')).target,text='[USER]\nWhole genuine prose 😀\n\n---\n\n[ASSISTANT]\nAnswer';
      return response({schemaVersion:1,backend:'opencode',target,text,bytes:new TextEncoder().encode(text).length,historyMode:q.get('historyMode'),users:1,
        historyBoundaries:[{id:'msg_one',end:28},{id:'msg_two',end:text.length}]});
    }
    if(path==='/api/opencode/intent'){
      const nativeId=(body.kind==='launch'?'ses_':'msg_')+(++serial).toString(16).padStart(12,'0')+'ABCDEFGHIJKLMN';
      const record={schemaVersion:1,backend:'opencode',operationId:body.operationId,kind:body.kind,intent:body,nativeId,state:'prepared',acknowledged:false};records.set(body.operationId,record);return response(record);
    }
    if(['/api/opencode/send','/api/opencode/control','/api/opencode/launch-manager'].includes(path)){
      const record=records.get(body.operationId);
      if(record.kind==='send'){record.state='pending';record.acknowledged=true;if(server.defer)await new Promise(r=>server.release=r);}
      else if(record.kind==='control'){
        record.state=record.intent.operation==='interrupt'?'accepted':'applied';record.acknowledged=record.state==='applied';
        if(record.intent.model)states.get(record.intent.target.sessionId).model=record.intent.model;
      }else{
        const sid=record.nativeId,state={...states.get(A),target:{backend:'opencode',sessionId:sid,witness:'c'.repeat(64)},sessionId:sid,title:record.intent.name,model:record.intent.model};
        states.set(sid,state);Object.assign(record,{state:'created',acknowledged:true,target:state.target,sent:false});
      }
      if(server.lose)throw Error('reply lost after native admission');return response(record);
    }
    if(path==='/api/opencode/receipt'){
      if(server.receiptReply)return server.receiptReply(q.get('operationId'),response);
      return server.missing?response({error:'receipt read unavailable'},502):response(records.get(q.get('operationId')));
    }
    throw Error('unexpected '+url);
  };
  const draft=value=>{f.box.value=value;f.api.draftChanged();f.api.saveDraft()};
  const select=async(sid=A)=>{await f.api.acceptOpenCodeManager(sid);await tick()};
  return {f,server,draft,select};
}
test('desktop OpenCode Manager Send works without watcher while busy, with full exact original and unchanged clear',async()=>{
  const {f,server,draft,select}=setup();await select();const original=' \n'+('Long 😀 Ω\n'.repeat(50000))+'TAIL  ';draft(original);
  await f.api.send();const posts=server.calls.filter(c=>c.path==='/api/opencode/send');assert.equal(posts.length,1);
  const r=server.records.get(posts[0].body.operationId);assert.equal(r.intent.original,original);assert.equal(r.intent.submitted,original.trim());assert.equal(r.intent.delivery,'steer');
  assert.equal(f.box.value,'');assert.ok(!server.calls.some(c=>c.path.startsWith('/oc')||c.path==='/api/send'));
});
test('New Manager shows the pending OpenCode catalog and its actual error without a new timeout',async()=>{
  const {f}=setup();let fail;
  f.el('manager-new-runtime').value='opencode';
  f.ctx.fetch=async()=>new Promise((resolve,reject)=>{fail=reject;});
  const pending=f.api.newManagerRuntime();
  assert.match(f.el('claude-new-status').textContent,/Loading OpenCode models/);
  fail(new Error('inert catalog request failed'));
  assert.equal(await pending,false);
  assert.match(f.el('claude-new-status').textContent,/OpenCode catalog: inert catalog request failed/);
});
test('delayed A receipt neither clears nor holds B; away/back target revisions retain identical draft',async()=>{
  const {f,server,draft,select}=setup({defer:true});await select();draft('keep same text');const sending=f.api.send();await tick();
  assert.equal(typeof server.release,'function');await select(B);draft('B draft');server.release();await sending;assert.equal(f.box.value,'B draft');
  assert.equal(f.api.openCodeManagerApi().pending(f.api.state.ocManagerTarget),null);
  server.defer=false;await f.api.send();assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,2);
});
test('edited-away-and-back text cannot clear on delayed native ACK',async()=>{
  const {f,server,draft,select}=setup({defer:true});await select();draft('same');const p=f.api.send();await tick();draft('other');draft('same');server.release();await p;assert.equal(f.box.value,'same');
});
for (const ending of ['ACK','transport error']) test('U53 I2 desktop release opens Send and RA&S before A HTTP finishes; late '+ending+' cannot retire B',async()=>{
  const {f,server,draft,select}=setup({defer:true});await select();
  const aText='  Released A exact words 😀\nparagraph Ω  ',bText='  New B exact words 雪\nparagraph β  ';
  draft(aText);const a=f.api.send();await tick();const finishA=server.release,api=f.api.openCodeManagerApi(),target=f.api.state.ocManagerTarget;
  const first=api.entries('send',target)[0];assert.ok(finishA);assert.equal(f.el('send-btn').disabled,true);
  let finishPoll;server.receiptReply=(operationId,response)=>new Promise(resolve=>{finishPoll=()=>resolve(response(server.records.get(operationId)));});
  const polling=f.api.pollOpenCodeManager();await tick();assert.ok(finishPoll);server.receiptReply=null;
  await vm.runInContext('releaseOpenCodeSend()',f.ctx);
  assert.ok(api.entries('send',target)[0].releasedAt);assert.equal(api.pending(target),null);
  assert.equal(f.el('send-btn').disabled,false,'release must open Send while the HTTP promise still waits');
  assert.equal(f.el('refine-send-btn').disabled,false);assert.equal(f.box.value,aText);
  draft(bText);const b=f.api.send();await tick();const finishB=server.release,second=api.entries('send',target).find(r=>r.operationId!==first.operationId);
  assert.ok(second);assert.notEqual(finishB,finishA);assert.equal(f.el('send-btn').disabled,true);assert.equal(f.el('refine-send-btn').disabled,true);
  const owner=f.api.state.sending;
  f.api.status('B owns current progress','info');finishPoll();await polling;
  assert.equal(f.el('status').textContent,'B owns current progress');assert.equal(f.api.state.sending,owner);assert.equal(f.box.value,bText);
  // Both old response and old error/poll/finally paths run while B's actual execute is still unresolved.
  server.lose=ending==='transport error';finishA();await a;server.lose=false;
  assert.equal(f.api.state.sending,owner,'A finally cannot retire the newer in-flight identity');
  assert.equal(api.pending(target).operationId,second.operationId);assert.equal(f.el('send-btn').disabled,true);assert.equal(f.el('refine-send-btn').disabled,true);
  assert.equal(f.box.value,bText);const retained=api.entries('send',target).find(r=>r.operationId===first.operationId);
  assert.ok(retained.releasedAt);assert.equal(retained.receipt.acknowledged,true);assert.equal(retained.intent.original,aText);assert.equal(retained.intent.submitted,aText.trim());
  assert.equal(api.entries('send',target).find(r=>r.operationId===second.operationId).intent.original,bText);
  const reload=setup({storage:f.storage});reload.f.api.state.backend='claude';reload.f.api.state.ocManagerTarget=target;reload.f.box.value=bText;
  assert.equal(reload.f.api.openCodeManagerApi().pending(target).operationId,second.operationId);
  assert.equal(reload.server.calls.filter(c=>c.path==='/api/opencode/send').length,0);
  finishB();await b;assert.equal(f.box.value,'');assert.equal(f.el('send-btn').disabled,false);
  assert.equal(f.heldDialogs.length,1,'ordinary A and B Send ask no question');
  for (const rec of [first,second]) assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send'&&c.body.operationId===rec.operationId).length,1);
});
test('U53 I2 desktop checked release wakes actual staged Reply once while A execute remains outstanding',async()=>{
  const {f,server,draft,select}=setup({defer:true});await select();draft('  A stays released Ω  ');
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/edit-records.js'),'utf8'),f.ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/drafts.js'),'utf8'),f.ctx);
  const get=f.ctx.document.getElementById;f.ctx.document.getElementById=id=>id==='cancel-btn'?null:get(id);f.box.style.setProperty=()=>{};
  vm.runInContext("drafts=opcDrafts.create({prefix:'pane_drafts_v1',page:state.pageEpoch});drafts.load(document.getElementById('transcript').value);shownDraft=drafts.activeId();this.fixtureDrafts=drafts;",f.ctx);
  const a=f.api.send();await tick();const finishA=server.release,drafts=f.ctx.fixtureDrafts,reply='  Staged Reply B 雪  ',staged=drafts.stage(reply);
  const b=f.api.send(staged.id,true);await tick();assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,1);
  assert.match(drafts.get(staged.id).note,/Reply waiting/);
  await vm.runInContext('releaseOpenCodeSend()',f.ctx);await tick();const finishB=server.release,owner=f.api.state.sending;
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,2,'release repaint wakes Reply without resolving A');
  f.api.renderTarget();f.api.renderTarget();await tick();assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,2);
  finishA();await a;assert.equal(f.api.state.sending,owner,'old A cannot retire the staged Reply in-flight owner');
  assert.equal(drafts.get(staged.id).text,reply);assert.equal(f.el('send-btn').disabled,true);
  finishB();await b;assert.equal(drafts.live(staged.id).mark,'sent');assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,2);
});
for (const ending of ['ACK','transport error','journal error']) test('U53 first-message desktop release opens both actions before HTTP; late '+ending+' preserves ordinary B owner and progress',async()=>{
  const {f,server,draft,select}=setup({defer:true});await select();
  const opening='  Opening A exact words 😀\nparagraph Ω  ',main='  Independent main draft 雪\nkeep this original β  ',bText='  Ordinary B exact words λ\nsecond paragraph  ';
  draft(main);const a=vm.runInContext('sendOpeningOpenCode('+JSON.stringify(A)+','+JSON.stringify(opening)+')',f.ctx);await tick();
  const finishA=server.release,api=f.api.openCodeManagerApi(),target=f.api.state.ocManagerTarget,first=api.entries('send',target)[0];
  assert.ok(finishA);assert.equal(first.opening,true);assert.equal(first.handledAck,true);
  assert.equal(f.el('send-btn').disabled,true);assert.equal(f.el('refine-send-btn').disabled,true);
  let finishPoll;server.receiptReply=(id,response)=>new Promise(resolve=>{finishPoll=()=>resolve(response(server.records.get(id)));});
  const polling=f.api.pollOpenCodeManager();await tick();assert.ok(finishPoll);server.receiptReply=null;
  await vm.runInContext('releaseOpenCodeSend()',f.ctx);
  const released=api.entries('send',target)[0];
  assert.ok(released.releasedAt);assert.equal(api.pending(target),null);assert.equal(f.el('opencode-send-release').hidden,true);
  assert.equal(f.el('send-btn').disabled,false,'first-message release must open Send before A HTTP settles');
  assert.equal(f.el('refine-send-btn').disabled,false,'first-message release must open RA&S before A HTTP settles');
  assert.equal(f.box.value,main);assert.equal(f.storage.get(f.api.K.draft),main);
  draft(bText);const b=f.api.send();await tick();const finishB=server.release,second=api.entries('send',target).find(r=>r.operationId!==first.operationId),owner=f.api.state.sending;
  assert.ok(second);assert.notEqual(finishA,finishB);assert.equal(owner.operationId,second.operationId);
  assert.equal(f.el('send-btn').disabled,true);assert.equal(f.el('refine-send-btn').disabled,true);
  f.api.status('Ordinary B owns current progress','info');finishPoll();await polling;
  assert.equal(f.el('status').textContent,'Ordinary B owns current progress');assert.equal(f.api.state.sending,owner);
  const set=f.ctx.localStorage.setItem;let denied=0;
  if(ending==='journal error')f.ctx.localStorage.setItem=(key,value)=>{if(key.endsWith(':'+first.operationId)&&denied++<2)throw Error('Scheduled A late journal write failure');return set(key,value);};
  server.lose=ending==='transport error';finishA();await a;server.lose=false;f.ctx.localStorage.setItem=set;
  assert.equal(f.api.state.sending,owner,'old first-message finally cannot retire ordinary B');
  assert.equal(f.el('status').textContent,'Ordinary B owns current progress','old first-message response/catch cannot replace B progress');
  assert.equal(f.el('send-btn').disabled,true);assert.equal(f.el('refine-send-btn').disabled,true);assert.equal(f.box.value,bText);
  const retained=api.entries('send',target).find(r=>r.operationId===first.operationId);
  assert.equal(retained.releasedAt,released.releasedAt);assert.equal(retained.nativeId,first.nativeId);assert.equal(retained.receipt.acknowledged,true);
  assert.equal(retained.intent.original,opening);assert.equal(retained.intent.submitted,opening.trim());assert.equal(retained.handledAck,true);
  assert.equal(api.pending(target).operationId,second.operationId);assert.equal(second.intent.original,bText);assert.equal(second.intent.submitted,bText.trim());
  const reload=setup({storage:new Map(f.storage)});reload.f.api.state.backend='claude';reload.f.api.state.ocManagerTarget=target;
  assert.equal(reload.f.api.openCodeManagerApi().pending(target).operationId,second.operationId);assert.equal(reload.server.calls.length,0,'reload never executes A or B');
  const postCount=server.calls.filter(c=>c.path==='/api/opencode/send').length;await api.execute(retained);
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,postCount,'released opening is query-only, even for a stale execute caller');
  finishB();await b;assert.equal(f.box.value,'');assert.equal(f.el('status').dataset.toast,'quiet');assert.equal(f.heldDialogs.length,1);
  for(const rec of [first,second])assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send'&&c.body.operationId===rec.operationId).length,1);
  if(ending==='journal error')assert.equal(denied,2,'the scheduled IO failure reaches the real opening catch, not a replacement handler');
});
test('U53 first-message desktop release wakes staged Reply once; old completion keeps main and staged words; reload is manual',async()=>{
  const {f,server,draft,select}=setup({defer:true});await select();const main='  Main words independent of opening Ω  ',opening='  First-message A 😀\nexact opening  ',reply='  Staged Reply B 雪\nexact reply  ';
  draft(main);vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/edit-records.js'),'utf8'),f.ctx);vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/drafts.js'),'utf8'),f.ctx);
  const get=f.ctx.document.getElementById;f.ctx.document.getElementById=id=>id==='cancel-btn'?null:get(id);f.box.style.setProperty=()=>{};
  vm.runInContext("drafts=opcDrafts.create({prefix:'pane_drafts_v1',page:state.pageEpoch});drafts.load(document.getElementById('transcript').value);shownDraft=drafts.activeId();this.fixtureDrafts=drafts;",f.ctx);
  const store=f.ctx.fixtureDrafts,mainId=store.activeId(),a=vm.runInContext('sendOpeningOpenCode('+JSON.stringify(A)+','+JSON.stringify(opening)+')',f.ctx);await tick();
  const api=f.api.openCodeManagerApi(),target=f.api.state.ocManagerTarget,first=api.entries('send',target)[0],finishA=server.release,staged=store.stage(reply);
  const b=f.api.send(staged.id,true);await tick();assert.match(store.get(staged.id).note,/Reply waiting/);assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,1);
  const reload=setup({storage:new Map(f.storage)});vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/edit-records.js'),'utf8'),reload.f.ctx);vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/drafts.js'),'utf8'),reload.f.ctx);
  vm.runInContext("this.restored=opcDrafts.create({prefix:'pane_drafts_v1',page:'reload'});restored.load('');",reload.f.ctx);
  assert.equal(reload.f.ctx.restored.get(staged.id).text,reply);assert.equal(reload.f.ctx.restored.live(staged.id),null);assert.equal(reload.server.calls.length,0,'a restored staged Reply has no automatic Send');
  await vm.runInContext('releaseOpenCodeSend()',f.ctx);await tick();const second=api.entries('send',target).find(r=>r.operationId!==first.operationId),finishB=server.release,owner=f.api.state.sending;
  assert.ok(second,'release wakes B before A responds');assert.equal(owner.operationId,second.operationId);assert.equal(second.frozen.draftId,staged.id);
  f.api.renderTarget();f.api.renderTarget();await tick();assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,2,'repaint wakes the same Reply only once');
  f.api.status('Staged Reply B owns current progress','info');finishA();await a;
  assert.equal(f.api.state.sending,owner,'old first-message finally cannot retire staged Reply B');assert.equal(f.el('status').textContent,'Staged Reply B owns current progress');
  assert.equal(f.el('send-btn').disabled,true);assert.equal(f.el('refine-send-btn').disabled,true);assert.equal(store.get(mainId).text,main);assert.equal(f.box.value,main);assert.equal(store.get(staged.id).text,reply);
  const saved=api.entries('send',target).find(r=>r.operationId===first.operationId);assert.ok(saved.releasedAt);assert.equal(saved.receipt.acknowledged,true);assert.equal(saved.intent.original,opening);assert.equal(saved.nativeId,first.nativeId);
  finishB();await b;assert.equal(store.live(staged.id).mark,'sent');assert.equal(store.get(mainId).text,main);assert.equal(f.box.value,main);assert.equal(f.heldDialogs.length,1);
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,2);assert.equal(f.el('status').dataset.toast,'quiet');
});
test('U53 first-message desktop ordinary ACK clears no unrelated main draft',async()=>{
  const {f,server,draft,select}=setup();await select();const main='  Unrelated main draft 雪  ',opening='  Opening message Ω  ';draft(main);
  await vm.runInContext('sendOpeningOpenCode('+JSON.stringify(A)+','+JSON.stringify(opening)+')',f.ctx);
  const record=f.api.openCodeManagerApi().entries('send')[0];assert.equal(record.receipt.acknowledged,true);assert.equal(record.handledAck,true);
  assert.equal(f.box.value,main);assert.equal(f.storage.get(f.api.K.draft),main);assert.equal(f.storage.get(f.api.K.lastSent),undefined);
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,1);assert.equal(f.heldDialogs.length,0);
});
test('lost reply and reload only query the saved operation; desktop reload never clears its draft',async()=>{
  const {f,server,draft,select}=setup({lose:true,missing:true});await select();draft('reload draft');await f.api.send();
  assert.equal(f.box.value,'reload draft');assert.ok(f.api.openCodeManagerApi().pending(f.api.state.ocManagerTarget));
  server.missing=false;f.api.state.pageEpoch='different page';await f.api.pollOpenCodeManager();await f.api.pollOpenCodeManager();
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,1);assert.equal(f.box.value,'reload draft');
});
test('OpenCode model/thinking applies while busy and Interrupt is one intent, with draft untouched',async()=>{
  const {f,server,draft,select}=setup();await select();draft('control draft');f.el('opencode-variant').value='max';
  await f.api.controlOpenCodeManager('set_model');await f.api.controlOpenCodeManager('interrupt');
  const controls=server.calls.filter(c=>c.path==='/api/opencode/control');assert.equal(controls.length,2);
  assert.equal(server.records.get(controls[0].body.operationId).intent.model.variant,'max');assert.equal(f.box.value,'control draft');
});
test('guarded Refine context on desktop honors whole/budgeted/no-context without /oc',async()=>{
  const {f,server,draft,select}=setup();await select();draft('rough dictation');
  const whole=await f.api.buildContext(f.api.freezeRefineTarget());assert.match(whole.text,/Whole genuine prose/);
  f.storage.set('refine_history_mode','budgeted');await f.api.buildContext(f.api.freezeRefineTarget());
  assert.match(server.calls.filter(c=>c.path==='/api/opencode/context').at(-1).url,/historyMode=budgeted.*budgetBytes=51200/);
  f.storage.set('pane_claude_no_context_v1','true');const before=server.calls.filter(c=>c.path==='/api/opencode/context').length;
  await f.api.refine();assert.equal(f.box.value,'Refined fixture');assert.equal(server.calls.filter(c=>c.path==='/api/opencode/context').length,before);
});
test('worker cannot become Manager target and a saved full sid reopens without any list window',async()=>{
  const {f,server,select}=setup();await select();await assert.rejects(()=>f.api.acceptOpenCodeManager(W),/not a Manager/);
  assert.equal(f.api.state.ocManagerTarget.sessionId,A);
  const prior=JSON.parse(f.storage.get('pane_manager_target_v1'));f.api.state.ocManagerTarget=null;
  await f.api.acceptOpenCodeManager(prior.target.sessionId,f.api.state.targetRevision,()=>true,true,prior.target);
  assert.equal(f.api.state.ocManagerTarget.sessionId,A);assert.equal(server.calls.filter(c=>c.path.includes('programs')).length,0);
});

const orphanId='0e6dec7c-926a-4e85-930f-1706a4bbda06';
const launchKey=id=>'pane_manager_v1:opencode:launch:new:'+id;
function savedLaunch(id=orphanId,extra={}) {
  return {operationId:id,kind:'launch',createdAt:1,phase:'uncertain',nativeId:'ses_123456789abcABCDEFGHIJKLMN',
    intent:{schemaVersion:1,backend:'opencode',operationId:id,kind:'launch',name:'Saved Manager',agent:'manager',model},
    launchSelection:null,launchPage:'old-page',launchRevision:0,...extra};
}
const absent=(id,response)=>response({schemaVersion:1,backend:'opencode',status:'missing',error:'No pane receipt for this intent; never resend it automatically'},404);
test('U52 desktop persisted orphan: one missing read across ticks/reload, opening and other records retained',async()=>{
  const storage=new Map(),opening='Full saved opening 😀\n'+('words Ω\n'.repeat(10000)),old=savedLaunch(orphanId,{opening});
  storage.set(launchKey(orphanId),JSON.stringify(old));
  storage.set('unrelated-recovery','unchanged');
  const {f,server,draft}=setup({storage});server.receiptReply=absent;draft('Dan is dictating here');
  for(let i=0;i<3;i++)await f.api.adoptOpenCodeLaunch();
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/receipt').length,1,'missing launch leaves automatic observation after its first explicit 404');
  const saved=JSON.parse(storage.get(launchKey(orphanId)));
  assert.equal(saved.adopted,true);assert.ok(saved.receiptMissingAt);assert.equal(saved.receipt,undefined);
  assert.equal(saved.opening,opening);assert.deepEqual(saved.intent,old.intent);assert.equal(saved.nativeId,old.nativeId);
  assert.equal(f.box.value,'Dan is dictating here');assert.equal(f.el('claude-new-sub-text').value,opening);
  assert.match(f.el('status').textContent,/creation is unknown.*Check Manager Sessions/);assert.equal(f.el('status').className,'status info');
  // A stale tab cannot bring the pending observation or its hand-back back to life.
  f.api.openCodeManagerApi().save(old);await f.api.openCodeManagerApi().poll(old);
  const reload=setup({storage});reload.server.receiptReply=absent;
  for(let i=0;i<3;i++)await reload.f.api.adoptOpenCodeLaunch();
  assert.equal(reload.server.calls.length,0);assert.equal(server.calls.filter(c=>c.path==='/api/opencode/receipt').length,1);
  assert.equal(storage.get('unrelated-recovery'),'unchanged');
  assert.ok(!server.calls.some(c=>c.body),'missing observation never repeats a semantic POST');
});
test('U52 only a typed absent launch stops: transient/auth/schema errors remain query-only uncertainty',async()=>{
  for(const code of [401,403,500,502,503,404,'offline','bad-json']) {
    const {f,server}=setup();f.api.openCodeManagerApi().save(savedLaunch());
    server.receiptReply=(id,response)=>{
      if(code==='offline')throw Error('offline');
      if(code==='bad-json')return {ok:false,status:404,json:async()=>{throw Error('not JSON')}};
      return response({schemaVersion:1,backend:'opencode',status:code===404?'read-failure':'missing',error:'read failed'},code);
    };
    await f.api.adoptOpenCodeLaunch();await f.api.adoptOpenCodeLaunch();
    const saved=f.api.openCodeManagerApi().entries('launch')[0];
    assert.equal(saved.phase,'uncertain',String(code));assert.equal(saved.receiptMissingAt,undefined,String(code));
    assert.equal(server.calls.filter(c=>c.path==='/api/opencode/receipt').length,2,String(code));
    assert.ok(!server.calls.some(c=>c.body));
  }
});
test('U52 missing old launch leaves a newer deliberate selection and another active launch intact',async()=>{
  const {f,server,draft,select}=setup();await select(B);draft('newer selected draft');
  const api=f.api.openCodeManagerApi(),other=savedLaunch('new-active-operation',{createdAt:2,launchSelection:'newer-selection'});
  api.save(savedLaunch());api.save(other);
  server.receiptReply=(id,response)=>id===orphanId?absent(id,response):response({error:'temporarily unavailable'},503);
  await f.api.adoptOpenCodeLaunch();await f.api.adoptOpenCodeLaunch();
  assert.equal(f.api.state.ocManagerTarget.sessionId,B);assert.equal(f.box.value,'newer selected draft');
  assert.equal(api.entries('launch').find(r=>r.operationId===other.operationId).adopted,undefined);
  assert.deepEqual(JSON.parse(JSON.stringify(api.entries('launch').find(r=>r.operationId===other.operationId).intent)),other.intent);
  assert.equal(server.calls.filter(c=>c.url.includes('operationId='+orphanId)).length,1);
  assert.equal(server.calls.filter(c=>c.url.includes('operationId='+other.operationId)).length,2);
});
test('U52 lost create reply plus absent pane receipt is unknown even when native creation actually happened; no second POST',async()=>{
  const {f,server,draft}=setup({lose:true});draft('Current words');
  const api=f.api.openCodeManagerApi(),record=await api.begin('launch',{name:'Actually created',agent:'manager',model},
    {opening:'Retained opening',launchPage:'prior-page',launchSelection:null});
  server.receiptReply=absent;const result=await api.execute(record);
  assert.equal(server.states.has(record.nativeId),true,'fake native create took effect before its reply was lost');
  assert.ok(result.receiptMissingAt);assert.equal(api.acknowledged(result),false);
  await f.api.adoptOpenCodeLaunch(result);await f.api.adoptOpenCodeLaunch();await api.execute(record);
  const saved=api.entries('launch')[0];assert.equal(saved.opening,'Retained opening');assert.equal(saved.receipt.state,'prepared');
  assert.match(f.el('status').textContent,/Saved first message:.*creation is unknown/);
  assert.doesNotMatch(f.el('status').textContent,/not sent|not started|failed/);
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/launch-manager').length,1);
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/intent').length,1);
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/send').length,0);
  assert.equal(server.calls.filter(c=>c.path==='/api/opencode/receipt').length,1);
});
test('U52 a known pane launch with missing native evidence remains uncertain and keeps being observed',async()=>{
  const {f,server}=setup(),api=f.api.openCodeManagerApi(),record=savedLaunch();api.save(record);
  server.receiptReply=(id,response)=>response({schemaVersion:1,backend:'opencode',operationId:id,kind:'launch',intent:record.intent,
    nativeId:record.nativeId,state:'uncertain',acknowledged:false,detail:'Native receipt missing; never permission to resend'});
  await f.api.adoptOpenCodeLaunch();await f.api.adoptOpenCodeLaunch();
  const saved=api.entries('launch')[0];assert.equal(saved.receipt.state,'uncertain');assert.equal(saved.receiptMissingAt,undefined);
  assert.equal(saved.adopted,undefined);assert.equal(server.calls.length,2);assert.ok(server.calls.every(c=>!c.body));
});

test('desktop OpenCode launch forwards typed managerSession when present and omits it when absent',async()=>{
  const {f,server}=setup();
  let defaultSession={name:'Manager-Session-364',managerSession:'364'};
  const origFetch=f.ctx.fetch;
  f.ctx.fetch=async(url,opts={})=>{
    const u=new URL(url,'http://fixture');
    if(u.pathname==='/api/claude/launch-defaults'){
      const raw=JSON.stringify({schemaVersion:1,backend:'claude',model:'claude-opus-5-5',effort:'xhigh',...defaultSession});
      return {ok:true,status:200,json:async()=>JSON.parse(raw),text:async()=>raw};
    }
    if(u.pathname==='/api/claude/first-messages'){
      const raw=JSON.stringify({schemaVersion:1,backend:'claude',manager:'',subSession:'',defaults:{},custom:{}});
      return {ok:true,status:200,json:async()=>JSON.parse(raw),text:async()=>raw};
    }
    return origFetch(url,opts);
  };
  f.api.state.backend='claude';
  f.el('manager-new-runtime').value='opencode';
  f.el('claude-new-opening').checked=false;
  // 1) Primary New Manager forwards form.dataset.managerSession even with a customized display name, and clears it on adoption.
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-name').value,'Manager-Session-364');
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession,'364');
  f.el('claude-new-name').value='Custom OpenCode title';
  assert.equal(await f.api.launchNewManager(),true);
  await tick();
  const intents=()=>server.calls.filter(c=>c.path==='/api/opencode/intent'&&c.body?.kind==='launch').map(c=>c.body);
  assert.equal(intents().length,1);
  assert.equal(intents()[0].name,'Custom OpenCode title');
  assert.equal(intents()[0].managerSession,'364');
  assert.equal(f.el('claude-new-manager-form').dataset.managerSession,'');

  // 2) Sub-session given.managerSession overrides the primary form's dataset without leaking.
  f.el('claude-new-manager-form').dataset.managerSession='365';
  assert.equal(await f.api.launchOpenCodeManager({name:'Manager-Session-363-a',opening:'',form:f.el('claude-new-sub-form'),managerSession:'363-a'}),true);
  await tick();
  assert.equal(intents().length,2);
  assert.equal(intents()[1].name,'Manager-Session-363-a');
  assert.equal(intents()[1].managerSession,'363-a');

  // 3) Absent managerSession (empty dataset or empty given.managerSession) omits the field entirely.
  f.el('claude-new-name').value='Ad-hoc OpenCode';
  f.el('claude-new-manager-form').dataset.managerSession='';
  assert.equal(await f.api.launchOpenCodeManager({opening:''}),true);
  await tick();
  assert.equal(intents().length,3);
  assert.equal(Object.prototype.hasOwnProperty.call(intents()[2],'managerSession'),false);

  f.el('claude-new-manager-form').dataset.managerSession='366';
  assert.equal(await f.api.launchOpenCodeManager({name:'Explicit empty sub',opening:'',form:f.el('claude-new-sub-form'),managerSession:'   '}),true);
  await tick();
  assert.equal(intents().length,4);
  assert.equal(Object.prototype.hasOwnProperty.call(intents()[3],'managerSession'),false);
});
