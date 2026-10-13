const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {pane} = require('./pane-fixture.cjs');
const ref = c => c.repeat(32);
const wire = data => ({ok:true, text:async()=>JSON.stringify(data)});
function fixture() {
  const f = pane();
  vm.runInContext('this.current = {noteNativeConversation, useCurrentClaudeConversation, validatedClaudeTarget};', f.ctx);
  const t = {schemaVersion:1, backend:'claude', targetRef:ref('A'), storeRef:ref('S'), sessionRef:ref('J'),
    scopeRef:ref('M'), leafRef:ref('L'), fileEpoch:ref('E'), uuid:'11111111-1111-4111-8111-111111111111',
    leafUuid:null, scope:'main', title:'Current conversation', source:'native', bindingRef:'native-generation'};
  f.api.state.backend = 'claude';
  f.api.state.nativeBinding = {binding:'valid', bindingRef:'native-generation', activity:'idle-candidate', arm:'none',
    identity:{session:t.uuid,generation:'native-generation'}, conversationRevision:0,
    capabilities:{nativeInput:true,productionQualified:true}, managedTarget:t};
  const calls = [];
  f.ctx.fetch = async (url, options) => {
    calls.push({url, options});
    assert.ok(url.startsWith('/api/claude/events?'), 'only reader GET target validation');
    return wire({...t, status:'complete', events:[], branches:[], diagnostics:[], targetInfo:t});
  };
  return {...f, t, calls, current:f.ctx.current};
}

test('one deliberate current-conversation click selects a reader-validated empty target, keeps draft, never POSTs or Arms', async()=>{
  const f = fixture(); f.box.value = '  unsent brain dump 😀  ';
  f.api.state.nativeArm = {old:'must not survive'};
  f.api.renderTarget();
  assert.equal(f.el('native-current-conversation').hidden, false);
  assert.equal(f.el('native-current-conversation').disabled, false);
  await f.current.useCurrentClaudeConversation();
  assert.equal(f.box.value, '  unsent brain dump 😀  ');
  assert.equal(f.api.state.claudeTarget.targetRef, f.t.targetRef);
  assert.equal(f.api.state.claudeTarget.leafUuid, null);
  assert.equal(f.api.state.nativeArm, null);
  assert.equal(f.api.state.targetRevision, 1);
  assert.equal(f.calls.length, 1);
  assert.ok(f.calls.every(c => !c.options?.method || c.options.method === 'GET'));
  assert.equal(f.el('native-current-conversation').disabled, true);
});

test('new launch or clear/resume invalidates old target/arm/context but never draft or durable delivery receipts', ()=>{
  for (const kind of ['launch', 'clear', 'resume']) {
    const f = fixture(); f.box.value = 'retained draft';
    f.api.state.claudeTarget = {...f.t}; f.api.state.nativeArm = {old:'arm'}; f.api.state.ctx = {old:'context'};
    const receipt = {state:'uncertain', text:'original pending text'};
    f.api.state.nativeReceipt = receipt;
    const b = {...f.api.state.nativeBinding, identity:{...f.api.state.nativeBinding.identity}, conversationRevision:1};
    if (kind === 'launch') b.identity.generation = 'new-process-generation';
    else b.identity.session = '22222222-2222-4222-8222-222222222222';
    f.current.noteNativeConversation(b);
    assert.equal(f.box.value, 'retained draft', kind);
    assert.equal(f.api.state.claudeTarget, null, kind);
    assert.equal(f.api.state.nativeArm, null, kind);
    assert.equal(f.api.state.ctx, null, kind);
    assert.equal(f.api.state.nativeReceipt, receipt, kind);
    assert.equal(f.api.state.targetRevision, 1, kind);
    assert.equal(f.calls.length, 0, kind);
  }
});

test('current target cannot be applied while busy, sending, refining or globally unresolved', async()=>{
  for (const key of ['nativeBusy', 'sending', 'refineAbort', 'unresolved']) {
    const f = fixture(); f.box.value = 'do not touch';
    if (key === 'unresolved') f.api.state.nativeBinding.unresolved = {state:'pending'};
    else f.api.state[key] = true;
    await f.current.useCurrentClaudeConversation();
    assert.equal(f.calls.length, 0, key); assert.equal(f.api.state.claudeTarget, null, key);
    assert.equal(f.box.value, 'do not touch', key);
  }
});

test('late target validation cannot win after another conversation starts', async()=>{
  const f = fixture(); f.box.value = 'retained'; let release;
  f.ctx.fetch = () => new Promise(resolve => {release = resolve;});
  const pending = f.current.useCurrentClaudeConversation();
  while (!release) await Promise.resolve();
  const b = {...f.api.state.nativeBinding, conversationRevision:1,
    identity:{session:'22222222-2222-4222-8222-222222222222',generation:'native-generation'}};
  f.current.noteNativeConversation(b); f.api.state.nativeBinding = b;
  release(wire({...f.t,status:'complete',events:[],branches:[],diagnostics:[],targetInfo:f.t}));
  await pending;
  assert.equal(f.api.state.claudeTarget, null); assert.equal(f.box.value, 'retained');
  assert.match(f.el('status').textContent, /not selected/);
});

test('nullable managed root is not accepted for Windows history, forks or unsupported boundaries', ()=>{
  const f = fixture();
  for (const [source, branches, diagnostics] of [['windows-history',[],[]], ['native',[{},{}],[]], ['native',[],[{}]]]) {
    const t = {...f.t,source};
    assert.throws(()=>f.current.validatedClaudeTarget({...t,status:'complete',events:[],branches,diagnostics,targetInfo:t}, t.targetRef));
  }
});
