const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const ctx={};vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/sessions-quota.js'),'utf8'),ctx);
const {quotaGauges,shortLabel,leftText}=ctx.opcQuotaBar, NOW=1800000000;
function reading() {
  const accounts=['claude:work','chatgpt:work'].map((id,i)=>({id,provider:id.split(':')[0],account:{label:'work',active:true},
    status:'ok',ok:true,observed_at:NOW-20,windows:[{id:'weekly',label:'weekly',kind:'weekly',percent_used:i?70:3,resets_at:NOW+86400}]}));
  return {schemaVersion:1,backend:'usage',generated_at:NOW,saved_error:null,accounts,
    providers:accounts.map(a=>({provider:a.provider,active:a.id}))};
}
test('active normalized readings paint one gauge per reported window with reset and reading time',()=>{
  const gauges=quotaGauges(reading(),NOW);
  assert.deepEqual(Array.from(gauges,g=>[g.provider,g.percent,g.state]),[['claude',3,'known'],['chatgpt',70,'known']]);
  assert.match(gauges[0].title,/97% left · 3% used/);assert.match(gauges[0].title,/resets/);assert.match(gauges[0].title,/read/);
});
test('failed live readings with saved rows retain the stored percentage after reset',()=>{
  const u=reading(),r=u.accounts[0];
  r.status='auth_needed';r.saved={windows:r.windows.map(w=>({...w,resets_at:NOW-5,observed_at:null,last_sampled_at:NOW-500}))};
  r.windows=[];const gauge=quotaGauges(u,NOW)[0];
  assert.equal(gauge.percent,3);assert.equal(gauge.state,'saved');
  assert.match(gauge.title,/sampled/);assert.match(gauge.title,/before.*reset/);assert.match(gauge.title,/not been read since/);
});
test('missing active identity, missing figures and saved-store failures are named without zero',()=>{
  const u=reading();u.providers[0].active=null;u.saved_error='fixture cannot open';
  const gauges=quotaGauges(u,NOW,'fixture HTTP 503');
  assert.equal(gauges[0].percent,null);assert.match(gauges[0].title,/active login not known/);
  assert.match(gauges.at(-1).title,/saved readings unavailable: fixture cannot open/);
  assert.match(gauges.at(-1).title,/last refresh failed: fixture HTTP 503/);
  assert.equal(quotaGauges(null,NOW)[0].percent,null);
});
test('window labels and reset durations do not invent an annual window or a passed-reset countdown',()=>{
  assert.deepEqual(['weekly','Fable weekly',''].map(shortLabel),['wk','Fable','?']);
  assert.equal(leftText(NOW-1,NOW),null);assert.equal(leftText(NaN,NOW),null);
  assert.deepEqual(JSON.parse(JSON.stringify(leftText(NOW+7200,NOW))),{major:'2 h',minor:''});
});
test('narrow rows give up the bracketed time first, then provider words, then window names',()=>{
  const css=fs.readFileSync(path.join(__dirname,'../static/sessions.css'),'utf8');
  const width=sel=>+new RegExp('@container \\(max-width:(\\d+)px\\) \\{ \\.'+sel+' \\{ display:none').exec(css)[1];
  const order=['quota-left-minor','quota-left','quota-provider','quota-label'].map(width);
  assert.deepEqual(order,[...order].sort((a,b)=>b-a));assert.equal(new Set(order).size,4);
});
