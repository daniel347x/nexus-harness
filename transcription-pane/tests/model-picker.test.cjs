const {test} = require('node:test');
const assert = require('node:assert/strict');
const picker = require('../static/model-picker.js');
const fs = require('node:fs'), path = require('node:path');
const sol = {providerID:'openai',id:'gpt-6.1-sol',name:'GPT-6.1 Sol',variants:{low:{},medium:{},high:{},xhigh:{},max:{}}};
const fast = {...sol,id:'gpt-6.1-sol-fast',name:'GPT-6.1 Sol Fast'};
const cash = {providerID:'openrouter',id:'openai/gpt-6.1-sol',name:'GPT-6.1 Sol'};
const kimi = {providerID:'kimi-code-plan-global',id:'k3.1-pro',name:'Kimi K3.1 Pro'};
const models = [cash,kimi,sol,fast,{providerID:'google',id:'gemini',name:'Gemini'}];

test('subscription GPT entries are labelled by provider, never by an exclusive model allowlist', () => {
  for (const model of [sol,fast,{...sol,id:'gpt-6.2-astra',name:'GPT-6.2 Astra'},
    {...sol,id:'future-new-release',name:'Future model'}]) {
    assert.match(picker.label(model), /ChatGPT subscription/);
    assert.equal(picker.rows([model]).length,1);
  }
  assert.match(picker.label(cash), /API \/ cash/);
  assert.doesNotMatch(picker.label(cash), /subscription/);
  for (const providerID of ['kimi-code-plan-global','zai-coding-plan','xai','opencode-go','ollama-cloud','commandcode','opendesign'])
    assert.match(picker.label({providerID,id:'new-model'}), /subscription/);
});
test('filter is case insensitive and matches provider, model id, model name and friendly subscription label', () => {
  assert.deepEqual(picker.rows(models,{},'CHATGPT SUBSCRIPTION').map(r=>r.key).sort(),[picker.key(sol),picker.key(fast)].sort());
  assert.deepEqual(picker.rows(models,{},'OPENROUTER').map(r=>r.key),[picker.key(cash)]);
  assert.deepEqual(picker.rows(models,{},'6.1 SOL FAST').map(r=>r.key),[picker.key(fast)]);
  assert.deepEqual(picker.rows(models,{},'Kimi Code subscription').map(r=>r.key),[picker.key(kimi)]);
  assert.equal(picker.rows(models,{},'not in this catalog').length,0);
});
test('saved then recent then subscriptions then remaining providers, with stable original model indexes', () => {
  const entries = {
    ['model:'+picker.key(cash)]:{pinned:true,usedAt:1},
    ['model:'+picker.key(kimi)]:{pinned:false,usedAt:2},
  };
  const ranked = picker.rows(models,entries);
  assert.equal(ranked[0].key,picker.key(cash));
  assert.equal(ranked[0].group,'★ Saved models');
  assert.equal(ranked[1].key,picker.key(kimi));
  assert.equal(ranked[1].group,'Recent models');
  assert.ok(ranked[2].model.providerID==='openai' && ranked[3].model.providerID==='openai');
  assert.equal(ranked[4].model.providerID,'google');
  for (const row of ranked) assert.equal(models[row.index],row.model);
});
test('recent order has no age cutoff, keeps twelve near the top, and saved entries never expire or get capped', () => {
  const many = Array.from({length:30},(_,i)=>({providerID:'openrouter',id:'model/'+i,name:'Model '+i}));
  const entries = Object.fromEntries(many.map((m,i)=>['model:'+picker.key(m),{pinned:i<15,usedAt:i+1}]));
  const ranked = picker.rows(many,entries);
  assert.equal(ranked.filter(r=>r.group==='★ Saved models').length,15);
  const recent = ranked.filter(r=>r.group==='Recent models');
  assert.equal(recent.length,12);
  assert.equal(recent[0].key,picker.key(many[29]));
  assert.equal(recent.at(-1).key,picker.key(many[18]));
  assert.equal(picker.rows([sol],{['model:'+picker.key(sol)]:{usedAt:1}})[0].group,'Recent models');
});
test('each production surface loads the shared picker and its stylesheet; desktop also loads the marks client', () => {
  for (const name of ['index.html','m.html']) {
    const html = fs.readFileSync(path.join(__dirname,'../static',name),'utf8');
    assert.match(html,/model-picker\.css/);
    assert.match(html,/model-picker\.js/);
    assert.ok(html.indexOf('marks.js')<html.indexOf('model-picker.js'));
  }
  assert.match(fs.readFileSync(path.join(__dirname,'../static/sessions.html'),'utf8'),/model-picker\.css/);
});
