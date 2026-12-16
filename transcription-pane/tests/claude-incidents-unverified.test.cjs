// Settings-unverified badge, verified readback and the read-only open-incidents panel on the real
// static/app.js in the offline VM double. Never any live server or network.
const test = require('node:test');
const assert = require('node:assert/strict');
const {pane} = require('./pane-fixture.cjs');
const ref = c=>c.repeat(32);
const uuid='11111111-1111-4111-8111-111111111111';
const target=()=>({schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
  leafRef:ref('L'),fileEpoch:ref('E'),uuid,leafUuid:null,source:'host',scope:'main',title:'Registered Manager',
  executionId:'cc-'+uuid,generation:1,role:'Manager',capabilities:{nativeInput:true,controls:true}});
// The DOM double has no createElement/replaceChildren/append; add just enough for the incident rows.
function node(tag){
  return {tagName:tag.toUpperCase(),className:'',textContent:'',title:'',type:'',children:[],dataset:{},onclick:null,
    append(...n){this.children.push(...n);},replaceChildren(...n){this.children=[...n];}};
}
function setup() {
  const f=pane(),t=target();f.api.state.backend='claude';f.api.state.claudeTarget=t;
  f.ctx.document.createElement=node;
  Object.assign(f.el('claude-incidents'),{hidden:true,dataset:{},children:[],append(...n){this.children.push(...n);},replaceChildren(...n){this.children=[...n];}});
  f.el('claude-effective').dataset={};
  const live={state:'ready',owner:'live',setting_control_state:'applied',controls_effective:{model:'claude-sonnet-5-5',effort:'high'},pending_message_uuids:[]};
  const manager={targetRef:t.targetRef,liveState:live,openIncidents:[]};
  f.api.state.claudeManager=manager;
  const render=()=>f.api.renderTarget();
  return Object.assign(f,{t,manager,live,render});
}

test('settings unverified: the badge warns with the host disclosure and its title says Send goes through',async()=>{
  const f=setup();
  Object.assign(f.live,{setting_control_state:undefined,settings_unverified:true,settings_unverified_disclosure:'get_settings readback timed out'});
  f.render();
  const badge=f.el('claude-effective');
  assert.equal(badge.textContent,'claude-sonnet-5-5 · thinking high · ⚠ settings unverified');
  assert.equal(badge.dataset.state,'unverified');
  assert.match(badge.title,/get_settings readback timed out/);
  assert.match(badge.title,/Settings unverified.*Send still goes through/);
  // Without a disclosure the title still says why, generically.
  delete f.live.settings_unverified_disclosure;f.render();
  assert.match(badge.title,/no usable readback/);assert.equal(badge.dataset.state,'unverified');
});

test('a positive settings mismatch is never shown as merely unverified, and verified readback wins',async()=>{
  const f=setup();
  Object.assign(f.live,{setting_control_state:undefined,settings_unverified:true,settings_mismatch:true,settings_unverified_disclosure:'readback timed out'});
  f.render();
  const badge=f.el('claude-effective');
  assert.doesNotMatch(badge.textContent,/unverified/);assert.match(badge.textContent,/ · pending$/);
  assert.equal(badge.dataset.state,'pending');
  assert.doesNotMatch(badge.title,/Send still goes through/);
  // Verified readback wins over a stale unverified flag.
  const g=setup();Object.assign(g.live,{settings_unverified:true,setting_control_state:'applied'});g.render();
  assert.equal(g.el('claude-effective').textContent,'claude-sonnet-5-5 · thinking high · applied');
  assert.equal(g.el('claude-effective').dataset.state,'applied');
});

test('open incidents render one read-only row each, and an unreadable observation hides the panel',async()=>{
  const f=setup();
  f.live.pending_escalations=['inc-a','inc-b'];
  f.manager.openIncidents=[{incidentId:'inc-a',category:'capacity_error',time:1760000000,summary:'quota reached'},
    {incidentId:'inc-b',category:'protocol_attention',time:null,summary:null}];
  f.render();
  const box=f.el('claude-incidents');
  assert.equal(box.hidden,false);
  assert.equal(box.children.length,2);
  for(const row of box.children){
    assert.equal(row.className,'incident');
    assert.equal(row.children.length,1);
    assert.equal(row.children[0].className,'incident-text');
    assert.equal(row.children.some(c=>c.tagName==='BUTTON'),false);
  }
  assert.match(box.children[0].children[0].textContent,/⚠ capacity error · .* · quota reached/);
  assert.match(box.children[1].children[0].textContent,/⚠ protocol attention · time unknown$/);
  f.manager.error='offline';f.render();
  assert.equal(box.hidden,true);
  f.manager.error=null;f.manager.openIncidents=[];f.render();
  assert.equal(box.hidden,true);
  assert.equal(box.children.length,0);
});

test('no live observation: the incidents box is hidden and the badge is pending',async()=>{
  const f=setup();
  f.api.state.claudeManager=null;
  f.render();
  assert.equal(f.el('claude-incidents').hidden,true);
  assert.equal(f.el('claude-incidents').children.length,0);
  assert.equal(f.el('claude-effective').textContent,'Model unknown · thinking unknown · pending');
});
