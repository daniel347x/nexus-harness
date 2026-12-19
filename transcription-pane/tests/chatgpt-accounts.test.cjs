// Offline VM/DOM checks of the real GPT controller. Every IO and timer is injected.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/chatgpt-accounts.js'), 'utf8');
const sharedPresentation = fs.readFileSync(path.join(__dirname, '../static/account-switch.js'), 'utf8');
const STORE = 'pane_chatgpt_account_switch_v1';
const A = 'openai:fixture+A', B = 'openai:fixture/B?two';
const LABEL_A = 'Family GPT · 雪', LABEL_B = 'Studio <not markup> & research';
const NOW = 1792900000000;
const tick = () => new Promise(resolve => setImmediate(resolve));
const copy = value => JSON.parse(JSON.stringify(value));
const deferred = () => { let resolve, reject; const promise = new Promise((a,b) => { resolve=a; reject=b; }); return {promise,resolve,reject}; };

function element(attrs = {}) {
  return {attrs:{...attrs},textContent:'',title:'',className:'',children:[],listeners:{},disabled:false,hidden:false,open:false,
    setAttribute(k,v) { this.attrs[k]=String(v); }, getAttribute(k) { return this.attrs[k] ?? null; },
    addEventListener(k,fn) { this.listeners[k]=fn; }, append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children=nodes; },
    get text() { return this.textContent+this.children.map(n=>n.text).join('\n'); }};
}
function panel() {
  const parts = Object.fromEntries(['current','accounts','viewing','switch','details','status','enrollment','plan','quotas','quota-status','refresh','banked',
    'evidence','ledger','auth-warning','guide'].map(k=>[k,element()]));
  parts.guide.search = '?handle=%5Bap%3AMKM0TW%5D';
  const root = {...element(),querySelector:selector=>parts[selector.slice(10,-1)] || null};
  return {root,...parts,button:id=>parts.accounts.children.find(n=>n.getAttribute('data-gpt-account')===id)};
}
function status({active=A,known=true,operation=null,available=true,rows,error=null} = {}) {
  return {schemaVersion:1,backend:'chatgpt-accounts',available,error,mapping:{configured:true},operation,
    active:{known,credential_id:known?active:null,credential_label:active===A?LABEL_A:LABEL_B,detail:known?'Native public readback':'Native selection unknown'},
    accounts:rows || [{id:A,label:LABEL_A,method:'chatgpt-token-sharing',active:active===A,quota:{state:'mapped',label:'fixture-a',authPresent:true}},
      {id:B,label:LABEL_B,method:'chatgpt-token-sharing',active:active===B,quota:{state:'unmapped',label:null,authPresent:false}}]};
}
function receipt(phase='pending', credentialId=B, id='gpt-operation-1') {
  return {id,credentialId,label:credentialId===A?LABEL_A:LABEL_B,phase,detail:'Fixture native selection '+phase,
    attempted:phase!=='pending',startedAt:1,updatedAt:2,finishedAt:['pending','attempting'].includes(phase)?null:3,activeAtFinish:credentialId};
}
function quota(id=A, overrides={}) {
  return {schemaVersion:1,backend:'chatgpt-usage',credentialId:id,quotaState:'mapped',now:NOW/1000,observedAt:NOW/1000-70,
    ageSeconds:70,refreshing:false,retryAt:null,error:null,chatgpt:{ok:true,account:{label:id===A?'fixture-a':'fixture-b',opencode_credential_id:id,
      active:id===A,binding:'Operator mapping only; not independent identity verification.'},plan:id===A?'Fixture Pro':'Fixture Plus',
      windows:[{label:'weekly',percent:id===A?39:72,resets_at:NOW/1000+7200}],models:{Astra:{available:true,available_at:null}},
      reset_credits:[{expires_at:NOW/1000+3600,granted_at:NOW/1000-10,title:'Fixture grant'}]},...overrides};
}
const observation = (age, category = 'success', source = 'opencode_completion_with_billing_sample') =>
  ({at:new Date(NOW - age * 1000).toISOString(), age_seconds:age, category, source, model:'gpt-6.2-sol'});
function withEvidence(body, {success = observation(180), failures = [], terminal = null} = {}) {
  body.accounts[0].method = body.accounts[1].method = 'oauth';
  body.accounts[1].quota = {state:'mapped',label:'fixture-b',authPresent:true};
  body.login_evidence = {state:'available',mapping:'configured',through:observation(1270),
    accounts:[{label:'fixture-b',state:'unverified',last_success:null,active:null},
      {label:'fixture-a',state:'recent_success',last_success:success,active:null}],
    unattributed_failures:failures,unscoped_authorization:terminal};
  return body;
}
function boot({body=status(),storage=new Map(),route,quotaRoute,openInView}={}) {
  const ui=panel(), requests=[],events=[],timers=new Map(); let clock=NOW,seq=0;
  const document={readyState:'complete',hidden:false,querySelectorAll:selector=>selector==='[data-chatgpt-accounts]'?[ui.root]:[],
    createElement:()=>element(),addEventListener(){},dispatchEvent:e=>events.push(e)};
  ui.root.ownerDocument=document;
  class Clock extends Date { static now() { return clock; } }
  const context={window:{crypto:{randomUUID:()=> 'gpt-operation-1'}},document,Date:Clock,URLSearchParams,opcOpenInView:openInView,
    sessionStorage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,String(v)),removeItem:k=>storage.delete(k)},
    CustomEvent:function(type,init) { this.type=type;this.detail=init.detail; },
    setTimeout:(fn,ms)=>{const id=++seq;timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id),
    fetch:async(url,options={})=>{
      const request={url,method:options.method||'GET',body:options.body?JSON.parse(options.body):null};requests.push(request);
      const u=new URL(url,'http://offline.invalid'); let data;
      if(u.pathname==='/api/chatgpt/usage') data=quotaRoute?await quotaRoute(u.searchParams.get('credentialId'),request):quota(u.searchParams.get('credentialId'));
      else data=route?await route(request):typeof body==='function'?body():body;
      if(data instanceof Error)throw data;
      const answer=data?.httpStatus?data:{httpStatus:200,data};
      return {ok:answer.httpStatus>=200&&answer.httpStatus<300,status:answer.httpStatus,json:async()=>copy(answer.data)};
    }};
  vm.createContext(context);vm.runInContext(sharedPresentation,context);vm.runInContext(source,context);
  const owner=context.window.OCChatGPTAccounts;
  return {ui,owner,api:owner.get(ui.root),requests,events,storage,timers,
    advance:seconds=>clock+=seconds*1000,fire:async(maxMs=5000)=>{const entry=[...timers].find(([,t])=>t.ms<=maxMs);if(entry){timers.delete(entry[0]);await entry[1].fn();}await tick();}};
}
const posts = page => page.requests.filter(r=>r.method==='POST');

test('current Room evidence shape names the display gap without declaring the login unusable',async()=>{
  const body=status();
  // Shape witness from login_evidence, not a producer or browser integration certificate.
  body.login_evidence={status:'ok',mapping:'configured',evidence_kind:'sent_and_answered',
    accounts:[{label:'fixture-a',status:'ok',last_completed:{completed_at:NOW/1000-30},
      last_failed:{completed_at:NOW/1000-10},inference_usability:'not_known'}]};
  const p=boot({body});await tick();p.api.viewAccount(B);await tick();
  assert.match(p.ui.evidence.text,/different evidence shape/);
  assert.match(p.ui.evidence.text,/completed and failed Room proxy exchanges/);
  assert.match(p.ui.evidence.text,/dated account display remains required/);
  assert.doesNotMatch(p.ui.evidence.text,/Unverified|no qualifying GPT work|billing sample/);
  assert.match(p.ui.ledger.text,/current evidence read has no ledger cutoff/);
  assert.equal(p.ui.switch.disabled,false);
  assert.equal(posts(p).length,0);
});

test('evidence comments distinguish the current producer from the unchanged sample consumer',()=>{
  assert.match(source,/status, evidence_kind, last_completed and last_failed/);
  assert.match(source,/does not render the current producer/);
  assert.doesNotMatch(source,/Desktop and phone show dated GPT work evidence/);
});

test('a direct quota reading names the envelope gap without inventing quota or disabling Switch',async()=>{
  const p=boot({quotaRoute:()=>({ok:true,status:'ok',observed_at:NOW/1000,
    account:{label:'fixture-a',opencode_credential_id:A},windows:[{percent:42}]})});
  await tick();p.api.viewAccount(B);await tick();
  assert.match(p.ui.quotas.text,/schemaVersion 1/);
  assert.match(p.ui.quotas.text,/no response conversion is implemented/);
  assert.doesNotMatch(p.ui.quotas.text,/42% used/);
  assert.match(p.ui.banked.text,/unknown/);
  assert.equal(p.ui.switch.disabled,false);
  assert.equal(posts(p).length,0);
});

test('quota comments name the direct producer and retain the missing display requirements',()=>{
  assert.match(source,/direct oc_usage\.chatgpt_account_usage reading/);
  assert.match(source,/not a server cache or renewal/);
  assert.match(source,/Banked, historical and independent failure displays remain required/);
});

test('renewal guide opens the Anchor Point in View without an account request or Switch state change',async()=>{
  const opens=[],p=boot({openInView:(handle,{node})=>opens.push([handle,node])});await tick();
  p.ui.button(B).listeners.click();await tick();
  const before=p.requests.length, switchWasDisabled=p.ui.switch.disabled;
  const click = (options={}) => {
    const event={button:0,defaultPrevented:false,...options,preventDefault(){this.defaultPrevented=true;}};
    p.ui.guide.listeners.click(event);
    return event.defaultPrevented;
  };
  assert.equal(switchWasDisabled,false);
  assert.equal(click({ctrlKey:true}),false,'modified activation keeps native link behavior');
  assert.equal(opens.length,0);
  assert.equal(click(),true,'ordinary activation prevents top-level navigation');
  assert.equal(opens.length,1);
  assert.equal(opens[0][0],'[ap:MKM0TW]');
  assert.equal(opens[0][1],p.ui.guide);
  assert.equal(p.requests.length,before);
  assert.equal(p.api.snapshot().shown,B);
  assert.equal(p.ui.switch.disabled,switchWasDisabled);
});

test('active-change: the quota view follows an external switch, not the old 92% reading',async()=>{
  let active=A;const work=deferred();
  const reading=id=>{const q=quota(id);q.chatgpt.windows[0].percent=id===A?92:1;return q;};
  const p=boot({body:()=>status({active}),quotaRoute:id=>id===B?work.promise:reading(id)});await tick();
  assert.match(p.ui.quotas.text,/92% used/);
  active=B;await p.api.refresh();await tick();
  assert.equal(p.ui.current.textContent,LABEL_B);
  assert.equal(p.api.snapshot().shown,B,'a changed native active ID moves the quota view too');
  assert.doesNotMatch(p.ui.quotas.text,/92% used/,'old-account quota disappears before the new read lands');
  work.resolve(reading(B));await tick();
  assert.match(p.ui.quotas.text,/1% used/);assert.equal(p.api.snapshot().quota.credentialId,B);
  assert.equal(posts(p).length,0,'following is read-only, even for a CLI/Manager switch');
});

test('inactive-view: a deliberate comparison stays put until the active ID actually changes',async()=>{
  let active=B,known=true;const p=boot({body:()=>status({active,known})});await tick();
  assert.equal(p.api.snapshot().shown,B,'cold load chooses the active ID, not native array order');
  p.api.viewAccount(A);await tick();
  assert.equal(p.ui.root.getAttribute('data-viewing-inactive'),'true');
  assert.match(p.ui.viewing.textContent,/NOT the active account/);
  assert.equal(p.ui.button(B).getAttribute('data-active'),'true');
  assert.equal(p.ui.button(A).getAttribute('aria-pressed'),'true');
  await p.api.refresh();await tick();assert.equal(p.api.snapshot().shown,A,'ordinary polls preserve a deliberate comparison');
  known=false;await p.api.refresh();await tick();
  assert.equal(p.ui.root.getAttribute('data-viewing-inactive'),'false','unknown selection is not a known mismatch');
  known=true;await p.api.refresh();await tick();assert.equal(p.api.snapshot().shown,A,'recovery of the same active ID is not a switch');
  active=A;await p.api.refresh();await tick();
  assert.equal(p.ui.root.getAttribute('data-viewing-inactive'),'false');
  active=B;await p.api.refresh();await tick();assert.equal(p.api.snapshot().shown,B);
  assert.equal(posts(p).length,0);
});

test('active-change: a late old-account quota cannot repaint the automatic new-account view',async()=>{
  let active=A;const old=deferred();
  const p=boot({body:()=>status({active}),quotaRoute:id=>id===A?old.promise:quota(id)});await tick();
  active=B;await p.api.refresh();await tick();old.resolve(quota(A));await tick();
  assert.equal(p.api.snapshot().shown,B);assert.equal(p.api.snapshot().quota.credentialId,B);
  assert.match(p.ui.quotas.text,/72% used/);assert.doesNotMatch(p.ui.quotas.text,/39% used/);
  assert.equal(p.ui.plan.textContent,'Fixture Plus');assert.match(p.ui.banked.text,/Studio/);
});

test('active-change: an app Switch follows its confirmed active ID even if another view was opened while pending',async()=>{
  let active=A,op=null;
  const p=boot({route:r=>{if(r.method==='POST')op=receipt('pending');return status({active,operation:op});}});await tick();
  p.api.viewAccount(B);await tick();await p.api.switchAccount();await tick();
  p.api.viewAccount(A);await tick();active=B;op=receipt('confirmed');await p.api.refresh();await tick();
  assert.equal(p.api.snapshot().shown,B);assert.equal(p.ui.current.textContent,LABEL_B);
  assert.equal(p.ui.root.getAttribute('data-viewing-inactive'),'false');assert.match(p.ui.quotas.text,/72% used/);
  assert.equal(posts(p).length,1);assert.equal(p.storage.has(STORE),false);
});

test('auto mount is idempotent and arbitrary native IDs and labels are text, not fixed personal/work roles',async()=>{
  const p=boot();await tick();
  assert.equal(p.owner.mount(p.ui.root),p.api);assert.equal(p.ui.accounts.children.length,2);
  assert.equal(p.ui.button(A).textContent,LABEL_A+' · active');assert.equal(p.ui.button(B).textContent,LABEL_B);
  assert.equal(p.ui.current.textContent,LABEL_A);assert.equal(p.ui.button(A).getAttribute('data-active'),'true');
  assert.equal(p.ui.button(A).getAttribute('aria-pressed'),'true');assert.equal(p.ui.switch.disabled,true);
  assert.equal(posts(p).length,0);
});

test('view buttons only read the chosen quota; viewed/active states and optional operator binding stay separate',async()=>{
  const p=boot();await tick();p.ui.button(B).listeners.click();await tick();
  assert.equal(posts(p).length,0);assert.equal(p.api.snapshot().shown,B);assert.equal(p.api.snapshot().status.active.credential_id,A);
  assert.equal(p.ui.button(B).getAttribute('aria-pressed'),'true');assert.equal(p.ui.button(B).getAttribute('data-active'),'false');
  assert.match(p.ui.viewing.textContent,/NOT the active account/);assert.match(p.ui.quotas.text,/72% used/);
  assert.match(p.ui.quotas.text,/Operator mapping only; not independent identity verification/);
  assert.match(p.ui.banked.text,/Banked resets · Studio/);assert.equal(p.ui.plan.textContent,'Fixture Plus');assert.equal(p.ui.switch.disabled,false);
  assert.ok(p.requests.some(r=>r.url==='/api/chatgpt/usage?credentialId='+encodeURIComponent(B)));
  assert.ok(p.requests.every(r=>!r.url.includes('refresh=1')));
  p.ui.refresh.listeners.click();await tick();assert.ok(p.requests.some(r=>r.url.endsWith('&refresh=1')));
  assert.ok(p.requests.every(r=>!r.url.includes('renew=1')),'GPT quota reads never request a Claude renewal');
});

for(const quotaState of ['unmapped','invalid','unverified'])test(quotaState+' quota never disables a valid native Switch or claims zero banked resets',async()=>{
  const p=boot({quotaRoute:id=>quota(id,{quotaState,ageSeconds:null,chatgpt:{ok:false,error:'Optional quota '+quotaState,account:{opencode_credential_id:id}}})});
  await tick();p.api.viewAccount(B);await tick();
  assert.match(p.ui.quotas.text,/Quota unknown/);assert.match(p.ui.banked.text,/unknown · not a verified zero/);
  assert.equal(p.ui.switch.disabled,false);assert.equal(posts(p).length,0);
});

test('stale/unknown quota and exhausted percentages disclose history but never gate the switch',async()=>{
  const q=quota(B,{ageSeconds:900,error:'Last provider read failed',retryAt:NOW/1000+600});
  q.chatgpt={...q.chatgpt,ok:false,stale:true,windows:[{label:'weekly',percent:100,resets_at:NOW/1000+3600}]};
  const p=boot({quotaRoute:id=>id===B?q:quota(id)});await tick();p.api.viewAccount(B);await tick();
  assert.equal(p.ui.quotas.getAttribute('data-stale'),'true');assert.match(p.ui.quotas.text,/Codex quota is stale/);
  assert.match(p.ui.quotas.text,/100% used/);assert.match(p.ui.quotas.text,/historical availability/);
  assert.match(p.ui.banked.text,/as of the historical reading/);assert.match(p.ui['quota-status'].textContent,/next read in 10m/);
  assert.equal(p.ui.switch.disabled,false);
});

test('a stale Codex reading is a quiet warning with a stale foot, while its numbers stay readable',async()=>{
  const q=quota(B,{ageSeconds:900,error:'Last provider read failed',retryAt:NOW/1000+600});
  q.chatgpt={...q.chatgpt,ok:false,stale:true,windows:[{label:'weekly',percent:100,resets_at:NOW/1000+3600}]};
  const p=boot({quotaRoute:id=>id===B?q:quota(id)});await tick();p.api.viewAccount(B);await tick();
  const notice=p.ui.quotas.children[0];
  assert.ok(notice,'the stale warning is the first quota row');
  assert.equal(notice.className,'gpt-meter-warning');
  assert.match(p.ui.quotas.text,/Codex quota is stale/);
  assert.match(p.ui.quotas.text,/100% used/, 'the historical percentage stays readable');
  assert.match(p.ui['quota-status'].textContent,/read 15m ago · stale/);
  assert.equal(p.ui.switch.disabled,false,'stale quota never gates the native Switch');
});

test('evidence follows the viewed binding, keeps its own clock and ages even when the selector is unknown',async()=>{
  const body=withEvidence(status({known:false}), {success:observation(86340)});
  const p=boot({body});await tick();
  const date=new Date(NOW-86340000).toLocaleString();
  assert.ok(p.ui.evidence.text.includes(date));
  assert.match(p.ui.evidence.text,/23h 59m ago.*A dated sample supplied to this view/);
  assert.doesNotMatch(p.ui.evidence.text,/Stale/);
  assert.match(p.ui.ledger.text,/Sample cutoff:.*21m ago/);
  assert.equal(p.ui.current.textContent,'Active unknown');
  p.ui.button(B).listeners.click();await tick();
  assert.match(p.ui.evidence.text,/Unverified sample binding: no dated completion sample/);
  assert.doesNotMatch(p.ui.evidence.text,/Last observed/);
  assert.equal(p.ui.switch.disabled,false);
  p.advance(60);p.ui.button(A).listeners.click();await tick();
  assert.match(p.ui.evidence.text,/Last observed GPT work:.*1d 0h ago/);
  assert.ok(p.ui.evidence.text.includes(date),'the original work clock did not move');
  assert.equal(p.requests.filter(r=>r.url==='/api/chatgpt/accounts').length,1);
  assert.ok(p.requests.every(r=>r.method==='GET'&&!r.url.includes('refresh=1')));
});

test('absent or remapped evidence stays unavailable or unverified while quota and Switch still work',async()=>{
  let body=withEvidence(status());
  const p=boot({body:()=>body});await tick();
  assert.match(p.ui.evidence.text,/Last observed GPT work/);
  body=withEvidence(status());
  body.accounts[0].quota.label='replacement';
  await p.api.refresh();await tick();
  assert.match(p.ui.evidence.text,/no matching sample/);
  assert.match(p.ui.ledger.text,/Sample cutoff:/);
  assert.match(p.ui.quotas.text,/39% used/);
  body=status();await p.api.refresh();await tick();
  assert.match(p.ui.evidence.text,/GPT work evidence unavailable/);
  assert.match(p.ui.ledger.text,/current evidence read has no ledger cutoff/);
  p.api.viewAccount(B);await tick();assert.equal(p.ui.switch.disabled,false);
  assert.equal(posts(p).length,0);
});

test('the newest typed OpenAI authorization issue is shown once, however old, beside Codex history',async()=>{
  const nonAuth=['http_403','http_401','transport','quota','cancelled','entitlement_rejected']
    .map(category=>observation(1,category,'opencode_native'));
  const terminal=observation(1,'authorization_provider_unknown','opencode_execution');
  const stale=observation(86400,'authentication_rejected','opencode_native');
  const grant=observation(3660,'grant_rejected','opencode_native');
  const latest=observation(240,'authorization_without_http','opencode_native');
  // Generic HTTP/quota/terminal events and older authorization failures alone never qualify.
  const clean=withEvidence(status(),{failures:[...nonAuth],terminal});
  const cleanPage=boot({body:()=>clean,quotaRoute:id=>{const q=quota(id,{ageSeconds:900});q.error='Last provider read failed';return q;}});await tick();
  assert.equal(cleanPage.ui['auth-warning'].text,'');
  let body=withEvidence(status(),{failures:[...nonAuth,stale],terminal});
  const p=boot({body:()=>body,quotaRoute:id=>{const q=quota(id,{ageSeconds:900});q.error='Last provider read failed';return q;}});await tick();
  assert.equal(p.ui['auth-warning'].text,`OpenAI authorization problem recorded ${new Date(stale.at).toLocaleString()} (1d 0h ago). The affected login is unknown.`);
  assert.doesNotMatch(p.ui['auth-warning'].text,/Family|Studio|403|terminal/);
  body=withEvidence(status(),{failures:[...nonAuth,stale,latest,grant],terminal});
  await p.api.refresh();await tick();p.api.viewAccount(B);await tick();
  const warning=p.ui['auth-warning'].text;
  assert.equal(warning,`OpenAI authorization problem recorded ${new Date(latest.at).toLocaleString()} (4m ago). The affected login is unknown.`);
  assert.doesNotMatch(warning,/Family|Studio|403|terminal/);
  assert.match(p.ui.quotas.text,/Codex quota is stale/);
  assert.match(p.ui.quotas.text,/72% used/);
  assert.equal(p.ui.switch.disabled,false);
  p.advance(86400);p.api.paintQuota();
  assert.match(p.ui['auth-warning'].text,/OpenAI authorization problem recorded .*\(1d 0h ago\)/,'the newest recorded authorization failure stays visible however old');
  assert.equal(posts(p).length,0);
});

test('superseded GET and late Switch ACK cannot move the current view or erase its evidence clock',async()=>{
  const oldGet=deferred(), latePost=deferred();
  let ordinaryReads=0;
  const p=boot({route:r=>{
    if(r.method==='POST')return latePost.promise;
    if(r.url.includes('operationId='))return withEvidence(status({active:B,operation:receipt('confirmed')}));
    return ++ordinaryReads===2?oldGet.promise:withEvidence(status({active:ordinaryReads>2?B:A}));
  }});await tick();
  const statusInFlight=p.api.refresh();await tick();
  p.api.viewAccount(B);await tick();
  const switchInFlight=p.api.switchAccount();await tick();
  oldGet.resolve(withEvidence(status(),{success:observation(7)}));await statusInFlight;
  assert.equal(p.api.snapshot().shown,B);
  assert.match(p.ui.evidence.text,/Unverified/);
  await p.api.refresh();await tick(); // Exact receipt GET wins while the POST is still held.
  p.api.viewAccount(A);await tick();
  const originalClock=new Date(observation(180).at).toLocaleString();
  assert.ok(p.ui.evidence.text.includes(originalClock));
  latePost.resolve(status({active:A,operation:receipt('pending')}));await switchInFlight;await tick();
  assert.equal(p.api.snapshot().shown,A);
  assert.equal(p.api.snapshot().status.active.credential_id,B);
  assert.ok(p.ui.evidence.text.includes(originalClock));
  assert.equal(posts(p).length,1);
});

test('passed resets remove old percentages and model availability, and expired banked grants disappear',async()=>{
  const q=quota();q.chatgpt.windows[0].resets_at=q.now-1;q.chatgpt.models.Astra.available_at=q.now-1;q.chatgpt.reset_credits[0].expires_at=q.now-1;
  const p=boot({quotaRoute:()=>q});await tick();
  assert.doesNotMatch(p.ui.quotas.text,/39% used/);assert.match(p.ui.quotas.text,/\? used/);
  assert.match(p.ui.quotas.text,/recorded reset passed/);assert.match(p.ui.quotas.text,/availability unknown after recorded reset/);
  assert.match(p.ui.banked.text,/none banked/);assert.doesNotMatch(p.ui.banked.text,/Expires/);
});

test('countdown is repainted against elapsed browser time, never a fabricated post-reset zero',async()=>{
  const p=boot();await tick();assert.match(p.ui.quotas.text,/39% used/);
  p.advance(7201);p.api.paintQuota();assert.match(p.ui.quotas.text,/current quota unknown/);assert.doesNotMatch(p.ui.quotas.text,/39% used|0% used/);
});

for(const mismatch of ['credentialId','bound account','backend'])test('foreign quota '+mismatch+' is rejected rather than attributed to the viewed account',async()=>{
  const p=boot({quotaRoute:id=>{const q=quota(id);if(id===B){if(mismatch==='credentialId')q.credentialId=A;else if(mismatch==='bound account')q.chatgpt.account.opencode_credential_id=A;else q.backend='usage';}return q;}});
  await tick();p.api.viewAccount(B);await tick();assert.match(p.ui.quotas.text,/Foreign GPT quota reply rejected/);
  assert.doesNotMatch(p.ui.quotas.text,/72% used|39% used/);assert.equal(p.ui.plan.textContent,'');assert.equal(p.ui.switch.disabled,false);
});

test('a late other-account quota cannot replace the current view, plan or banked resets',async()=>{
  const late=deferred();const p=boot({quotaRoute:id=>id===B?late.promise:quota(id)});await tick();p.api.viewAccount(B);p.api.viewAccount(A);
  late.resolve(quota(B));await tick();assert.equal(p.api.snapshot().quota.credentialId,A);assert.equal(p.ui.plan.textContent,'Fixture Pro');
  assert.match(p.ui.quotas.text,/39% used/);assert.doesNotMatch(p.ui.quotas.text,/72% used/);assert.match(p.ui.banked.text,/Family GPT/);
});

test('late old quota for the same ID cannot overwrite a newer explicit provider read',async()=>{
  const late=deferred();let reads=0;const p=boot({quotaRoute:id=>++reads===1?late.promise:quota(id)});await tick();
  await p.api.readQuota(A,true);const old=quota(A);old.chatgpt.plan='OLD';old.chatgpt.windows[0].percent=99;late.resolve(old);await tick();
  assert.equal(p.ui.plan.textContent,'Fixture Pro');assert.doesNotMatch(p.ui.quotas.text,/99% used/);
});

test('explicit Switch posts once with the immutable ID and expected active, while both views remain usable',async()=>{
  const family='family@example.test', studio='studio@example.test';
  let op=null,active=A;const p=boot({route:r=>{if(r.method==='POST'){op=receipt();active=B;return status({active,operation:op});}
    const answer=status({active,operation:op});answer.accounts[0].email=family;answer.accounts[1].email=studio;return answer;}});
  await tick();
  assert.equal(p.ui.button(A).textContent,`${LABEL_A} · ${family} · active`);
  assert.equal(p.ui.button(B).textContent,`${LABEL_B} · ${studio}`);
  assert.match(p.ui.viewing.textContent,/family@example\.test/);
  p.api.viewAccount(B);await tick();
  assert.equal(p.ui.switch.textContent,`Switch to ${LABEL_B} · ${studio}`);
  assert.match(p.ui.viewing.textContent,/studio@example\.test/);
  assert.doesNotMatch(p.ui.viewing.textContent,/family@example\.test/);
  assert.equal(p.requests.filter(r=>r.url==='/api/chatgpt/accounts').length,1);
  await Promise.all([p.api.switchAccount(),p.api.switchAccount()]);await tick();await tick();
  assert.equal(posts(p).length,1);assert.deepEqual(posts(p)[0].body,{schemaVersion:1,backend:'chatgpt',credentialId:B,operationId:'gpt-operation-1',expectedActiveCredentialId:A});
  assert.equal(p.ui.root.getAttribute('data-busy'),'false');assert.equal(p.ui.button(A).disabled,false);assert.equal(p.ui.button(B).disabled,false);
  assert.equal(p.api.snapshot().status.active.credential_id,B);
  assert.equal(p.storage.size,0,'no browser delivery memory is written');
  assert.equal(p.requests.some(r=>r.url.includes('operationId=')),false,'no receipt poll after the synchronous reply');
  assert.equal(p.events.some(e=>e.type==='oc-chatgpt-account-switch'&&e.detail.provider==='openai'),true);
});

test('a native GPT label already containing its email is not duplicated or lent to a generic label',async()=>{
  const body=status();
  body.accounts[0].label=body.accounts[0].email='family@example.test';
  const p=boot({body});
  await tick();
  assert.equal(p.ui.button(A).textContent,'family@example.test · active');
  p.api.viewAccount(B);
  await tick();
  assert.equal(p.ui.button(B).textContent,LABEL_B);
  assert.equal(p.ui.switch.textContent,`Switch to ${LABEL_B}`);
  assert.equal(p.ui.switch.disabled,false);
});

test('an unknown native active login remains unknown and an explicit switch carries expectedActiveCredentialId null',async()=>{
  const p=boot({route:r=>status({known:false,operation:r.method==='POST'?receipt('uncertain'):null})});await tick();p.api.viewAccount(B);await tick();
  assert.equal(p.ui.current.textContent,'Active unknown');assert.ok(p.ui.accounts.children.every(n=>n.getAttribute('data-active')==='false'));
  assert.equal(p.ui.switch.disabled,false);await p.api.switchAccount();await tick();assert.equal(posts(p)[0].body.expectedActiveCredentialId,null);
});

test('a lost Switch reply reports uncertainty, writes no browser memory and a reload reads status only',async()=>{
  const storage=new Map();let release;
  const route=r=>{if(r.method==='POST')throw new Error('Fixture lost reply');
    if(release===undefined && r.url==='/api/chatgpt/accounts' && ++readsSeen>1) return new Promise(resolve=>{release=()=>resolve(status());});
    return status();};
  let readsSeen=0;
  const first=boot({storage,route});await tick();first.api.viewAccount(B);
  const pending=first.api.switchAccount();await tick();await tick();
  assert.equal(posts(first).length,1,'one synchronous POST, never replayed');
  assert.equal(storage.size,0,'no saved operation exists in browser storage');
  assert.match(first.ui.status.textContent,/Fixture lost reply · the switch outcome is not known; nothing was replayed\. Read the active login before a new explicit Switch\./);
  release();await pending;await tick();await tick();
  const reloaded=boot({storage,route:r=>status()});await tick();
  assert.equal(posts(reloaded).length,0,'a reload never posts');
  assert.equal(reloaded.requests[0].url,'/api/chatgpt/accounts');
  assert.equal(reloaded.requests.some(r=>r.url.includes('operationId=')),false,'a reload never polls a remembered operation');
  assert.equal(reloaded.ui.button(A).getAttribute('data-active'),'true');
});

test('historical status operation fields never override a fresh external active selection or unknown readback',async()=>{
  let active=B,known=true;const p=boot({body:()=>status({active,known,operation:receipt('confirmed')})});await tick();
  assert.equal(p.ui.button(B).getAttribute('data-active'),'true');active=A;await p.api.refresh();await tick();
  assert.equal(p.api.snapshot().shown,A);assert.equal(p.ui.button(A).getAttribute('aria-pressed'),'true');assert.equal(p.ui.button(B).getAttribute('data-active'),'false');
  assert.equal(p.ui.button(A).getAttribute('data-active'),'true');assert.equal(p.ui.status.textContent,'');
  known=false;await p.api.refresh();await tick();assert.equal(p.ui.current.textContent,'Active unknown');assert.ok(p.ui.accounts.children.every(n=>n.getAttribute('data-active')==='false'));
});

test('failed fresh status read removes the old active ring without replaying a pending selection',async()=>{
  let fail=false;const p=boot({route:()=>fail?new Error('Fixture status disconnected'):status()});await tick();fail=true;await p.api.refresh();await tick();
  assert.equal(p.ui.current.textContent,'Active unknown');assert.ok(p.ui.accounts.children.every(n=>n.getAttribute('data-active')==='false'));
  assert.match(p.ui.status.textContent,/disconnected/);assert.equal(posts(p).length,0);
});

test('a legacy saved switch key is ignored after reload, with no operation poll and no hidden retry',async()=>{
  const storage=new Map([[STORE,JSON.stringify({id:'retained-id',credentialId:B,expectedActiveCredentialId:A})]]);
  const p=boot({storage});await tick();
  assert.equal(p.requests[0].url,'/api/chatgpt/accounts');
  assert.equal(p.requests.filter(r=>r.url==='/api/chatgpt/accounts').length,1,'one fresh status read; the rest are optional quota reads');
  assert.equal(p.requests.some(r=>r.url.includes('operationId=')),false);
  assert.equal(posts(p).length,0);assert.equal(storage.has(STORE),true,'the retired key is never read or rewritten');
  assert.equal(p.ui.status.textContent,'');
});

test('single-login enrollment help is informational and starts no enrollment or native action',async()=>{
  const all=status();const p=boot({body:{...all,accounts:all.accounts.slice(0,1)}});await tick();
  assert.equal(p.ui.enrollment.hidden,false);assert.equal(p.ui.accounts.children.length,1);assert.equal(p.ui.switch.disabled,true);
  assert.equal(posts(p).length,0);assert.ok(p.requests.every(r=>r.url.startsWith('/api/chatgpt/')));
});

test('a late stale Switch reply cannot overwrite a newer external active read and never reposts',async()=>{
  const late=deferred();let active=A,op=null;
  const p=boot({route:r=>{
    if(r.method==='POST'){op=receipt('attempting');return late.promise;}
    return status({active,operation:op});
  }});
  await tick();p.api.viewAccount(B);await tick();const posting=p.api.switchAccount();await tick();
  assert.equal(posts(p).length,1);assert.equal(p.api.snapshot().submitting,true);
  active=B;await p.api.refresh();await tick();
  assert.equal(p.api.snapshot().submitting,true,'a pending synchronous Switch stays pending until its own reply settles');
  p.api.viewAccount(A);await tick();
  late.resolve(status({active:A,operation:receipt('confirmed')}));await posting;await tick();await tick();
  assert.equal(posts(p).length,1,'the switch was never replayed');
  assert.equal(p.ui.current.textContent,LABEL_B,'the late stale reply did not overwrite the newer external active login');
  assert.equal(p.ui.button(B).getAttribute('data-active'),'true');
  assert.equal(p.api.snapshot().status.active.credential_id,B);
});
