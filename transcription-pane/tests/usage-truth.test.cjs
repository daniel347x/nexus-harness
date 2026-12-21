// Proof 12: the actual browser functions, with normalized fixture replies and inert DOM/IO.
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const NOW = 1800000000;
function account(id, percent, active = true, saved = false) {
  const [provider, label] = id.split(':');
  const windows = [{id:'weekly', label:'weekly', kind:'weekly', seconds:604800, scope:'account',
    percent_used:percent, resets_at:NOW + 5 * 86400}];
  const r = {id, provider, account:{label, active, plan:'fixture'}, status:saved?'auth_needed':'ok',
    ok:!saved, observed_at:NOW-30, windows:saved?[]:windows, balances:[], models:{}, provider_data:{}};
  if (saved) r.saved = {id, provider, windows:windows.map(w => ({...w, window:w.id, observed_at:NOW-200, last_sampled_at:NOW-100})), balances:[]};
  return r;
}
function reply(...accounts) {
  return {schemaVersion:1, backend:'usage', generated_at:NOW, saved_error:null, accounts,
    providers:['claude','chatgpt','neon'].map(provider => ({provider,
      active:accounts.find(r => r.provider === provider && r.account.active)?.id || null}))};
}
function el() {
  return {textContent:'', className:'', children:[], append(...nodes){this.children.push(...nodes);},
    setAttribute(){}, get outerHTML(){return this.textContent+this.children.map(n=>n.outerHTML).join(' ');}};
}
function accountsModule() {
  const document = {readyState:'loading', addEventListener(){}, createElement:el};
  const ctx = {document, window:{addEventListener(){}}};
  vm.runInNewContext(source('account-switch.js'), ctx);
  return ctx.window.OCAccounts;
}
function risk() {
  const s=source('app.js'), start=s.indexOf('function neonLoginRisk('), end=s.indexOf('\nfunction paintNeonLoginChip',start);
  const ctx={};vm.runInNewContext(s.slice(start,end),ctx);return ctx.neonLoginRisk;
}
test('sidebar uses the active registry ids and normalized percentages, not the first enrolled login',()=>{
  const ctx={};vm.runInNewContext(source('sessions-quota.js'),ctx);
  const data=reply(account('claude:old',99,false),account('claude:work',31),account('chatgpt:work',72));
  const gauges=ctx.opcQuotaBar.quotaGauges(data,NOW);
  assert.deepEqual(Array.from(gauges,g=>g.percent),[31,72]);
  data.providers[0].active=null;
  assert.match(ctx.opcQuotaBar.quotaGauges(data,NOW)[0].title,/active login not known/);
});
test('saved reset history retains its percentage and dated before-reset statement in bar and Neon pop-up',()=>{
  const r=account('neon:third',81,true,true);r.saved.windows[0].resets_at=NOW-10;
  const data=reply(r);
  const text=accountsModule().neonRows(data,NOW).map(n=>n.outerHTML).join(' ');
  assert.match(text,/third/);assert.match(text,/81% used/);assert.match(text,/saved/i);
  assert.match(text,/before.*reset/);assert.match(text,/not been read since/);
  const ctx={};vm.runInNewContext(source('sessions-quota.js'),ctx);
  const c=account('claude:work',81,true,true);c.saved.windows[0].resets_at=NOW-10;
  const gauge=ctx.opcQuotaBar.quotaGauges(reply(c,account('chatgpt:work',1)),NOW)[0];
  assert.equal(gauge.percent,81);assert.match(gauge.title,/before.*reset/);
});
test('header Neon risk uses the active weekly window live or saved, never a sole-account guess',()=>{
  const fn=risk();
  for(const saved of [false,true]) {
    const r=account('neon:third',95,true,saved), data=reply(r);
    const result=fn(data,NOW);
    assert.equal(result.account,'third');assert.ok(result.glow>0);assert.equal(result.pulse,true);
    if(saved)assert.match(result.title,/saved/i);
  }
  assert.equal(fn(reply(account('neon:third',95,false)),NOW).glow,0);
});
test('phone chips use the generation Claude login and active ChatGPT id from accounts',()=>{
  const s=source('m.js'), start=s.indexOf('  function quotaShade('), end=s.indexOf('\n  // @beacon[',start);
  const state={usage:reply(account('claude:personal',95,false,true),account('claude:work',1),account('chatgpt:work',90))};
  const ctx={state,Date:class extends Date {static now(){return NOW*1000;}},
    engineOf:r=>r.engine,QUOTA_SHADE_FROM:60,QUOTA_SHADE_FULL:100};
  vm.runInNewContext(s.slice(start,end),ctx);
  assert.ok(ctx.quotaShade({engine:'claude',account:{label:'personal'}}).weekly>0.8);
  assert.ok(ctx.quotaShade({engine:'opencode',model:{providerID:'openai'}}).weekly>0.7);
  assert.equal(ctx.quotaShade({engine:'claude',account:{label:'absent'}}),null);
});
test('quota surfaces have no reads of the retired cache fields or refresh query',()=>{
  for(const name of ['sessions-quota.js','account-switch.js','chatgpt-accounts.js','app.js','m.js']) {
    assert.doesNotMatch(source(name),/\b(?:ageSeconds|chatgptAgeSeconds|retryAt|claudeFrameLine|next_read_at|observation_state|expired_windows)\b/);
    assert.doesNotMatch(source(name),/chatgpt-usage|\/api\/usage[^'\n]*refresh=1/);
  }
});
test('Tokens retains an old saved percentage and distinguishes a sample clock from an observation clock',()=>{
  const C=require('../static/tokens-core.js');
  const window={id:'weekly',label:'weekly',seconds:604800,unit:'percent',used:81,resetsAt:NOW-100,
    at:NOW-200,observedAt:null,lastSampledAt:NOW-200,saved:true,stale:true};
  const words=C.meterWords({edge:NOW}, {name:'Claude work',now:{windows:[window]}}, NOW, NOW);
  assert.match(words.text,/81%/);
  assert.match(words.title,/saved/i);assert.match(words.title,/sampled/i);
  assert.match(words.title,/before.*reset/);assert.match(words.title,/not been read since/);
});

function compactSaved(id, percent) {
  const r=account(id,percent,true,true);
  r.saved.windows=[{
    window:'weekly',unit:'percent',used:percent,limit:100,remaining:100-percent,percent_used:percent,
    resets_at:NOW+5*86400,status:'ok',meter_kind:'window',window_kind:'weekly',
    parent_window:null,rollup_kind:'general',window_scope_model:null,budget_period_kind:'weekly',
    observed_at:null,last_sampled_at:NOW-200,provider_data:{},
    raw:{window:{id:'weekly',percent_used:percent,remaining:100-percent,resets_at:NOW+5*86400}},
  }];
  return r;
}
test('round 1 Claude saved typed windows do not add false missing quota rows',()=>{
  const r=compactSaved('claude:work',99), general=r.saved.windows[0];
  r.saved.windows.push({...general,window:'weekly:fable',rollup_kind:'model_scoped',window_scope_model:'fable',
    raw:{window:{id:'weekly:fable',percent_used:0,remaining:100,resets_at:general.resets_at}},percent_used:0});
  const text=accountsModule().quotaRows(reply(r),'claude:work',NOW).map(n=>n.outerHTML).join(' ');
  assert.match(text,/99% used/);assert.match(text,/0% used/);assert.doesNotMatch(text,/not read/);
});
test('round 1 phone chips use typed compact-era Claude and ChatGPT weekly windows',()=>{
  const s=source('m.js'), start=s.indexOf('  function quotaShade('), end=s.indexOf('\n  // @beacon[',start);
  const claude=compactSaved('claude:work',99), chatgpt=compactSaved('chatgpt:work',90);
  claude.saved.windows[0].resets_at=NOW-10;
  const ctx={state:{usage:reply(claude,chatgpt)},Date:class extends Date {static now(){return NOW*1000;}},
    engineOf:r=>r.engine,QUOTA_SHADE_FROM:60,QUOTA_SHADE_FULL:100};
  vm.runInNewContext(s.slice(start,end),ctx);
  const c=ctx.quotaShade({engine:'claude',account:{label:'work'}});
  assert.ok(c && c.weekly>0.9);assert.match(c.history,/before.*reset/);
  const g=ctx.quotaShade({engine:'opencode',model:{providerID:'openai'}});
  assert.ok(g && g.weekly>0.7);
});
for(const weeklyExpired of [false,true]) for(const shortExpired of [false,true]) {
  test(`round 1 saved Neon keeps its typed 5h line, weekly expired ${weeklyExpired}, 5h expired ${shortExpired}`,()=>{
    const r=compactSaved('neon:third',95), weekly=r.saved.windows[0];
    if(weeklyExpired)weekly.resets_at=NOW-10;
    r.saved.windows.push({...weekly,window:'5h',budget_period_kind:'5h',percent_used:81,
      resets_at:shortExpired?NOW-10:NOW+1000,
      raw:{window:{id:'5h',percent_used:81,remaining:19}}});
    const result=risk()(reply(r),NOW);
    assert.match(result.title,/5h window:/);
    if(shortExpired) {
      assert.match(result.title,/5h window: 81% used/);
      assert.match(result.title,/before.*reset/);assert.match(result.title,/not been read since/);
    } else assert.match(result.title,/5h window: 19% left/);
  });
}
