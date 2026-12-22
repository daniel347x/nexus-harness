'use strict';
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const sourceRoot = process.env.AWAY_SOURCE_ROOT || path.join(__dirname, '../static');
function source(name) { return fs.readFileSync(path.join(sourceRoot, name), 'utf8'); }
function functionSource(name, file, indent = '') {
  const text = source(file), start = text.indexOf('function ' + name + '(');
  assert.notEqual(start, -1, name + ' exists in the actual page');
  return text.slice(text.slice(start-6,start)==='async '?start-6:start,
    text.indexOf('\n' + indent + '}', start) + indent.length + 2);
}
function runFunction(name, file, globals, indent = '') {
  return vm.runInNewContext('(' + functionSource(name, file, indent) + ')', globals);
}

function oneTimeChoice() {
  const module={exports:{}}, changes=[];
  const choice={checked:true,dispatchEvent(event){if(event.type==='change')changes.push(choice.checked);}};
  vm.runInNewContext(source('away-mode.js'),{module,Event});
  return {choice,changes,away:module.exports,doc:{querySelector:()=>choice}};
}

test('the shared explicit emergency choice is independent of status and is not persisted', () => {
  const module = {exports: {}};
  vm.runInNewContext(source('away-mode.js'), {module});
  const choice = {checked: true}, doc = {querySelector: () => choice};
  assert.equal(module.exports.captureEmergency(doc), true);
  choice.checked = false;
  assert.equal(module.exports.captureEmergency(doc), false);
  assert.equal(module.exports.captureEmergency({querySelector: () => null}), undefined);
});

test('the actual desktop Send body preserves the explicit emergency boolean with the retained id', async () => {
  const post = runFunction('postSendBody', 'app.js', {apiJson: (_url, body) => body});
  const body = {target:'role:primary',messageUuid:'retained-id',submitted:'Words',emergency:true};
  assert.equal((await post(body)).emergency, true);
  assert.equal((await post({...body,emergency:false})).emergency, false);
  assert.equal((await post(body)).messageUuid, body.messageUuid);
});

test('the actual phone captures the checkbox once and keeps that choice after a later checkbox change', () => {
  const choice = {checked:true}, doc = {querySelector: () => choice}, module = {exports:{}};
  vm.runInNewContext(source('away-mode.js'), {module});
  const capture = runFunction('capturedSendTarget', 'm.js', {
    document:doc, OCAwayMode:module.exports,
    sendTargetValue:()=>'role:primary', capturedManager:()=>({id:'selected-manager'}),
  }, '  ');
  const captured = capture();
  choice.checked = false;
  const build = runFunction('sendBodyFor', 'm.js', {deliveryTargetOf:to=>to.target}, '  ');
  const body = build({to:captured,sendId:'retained-phone-id',text:' Full words '});
  assert.equal(body.emergency,true);
  assert.equal(body.messageUuid,'retained-phone-id');
  assert.equal(body.target,'role:primary');
  assert.equal(body.submitted,'Full words');
});

test('phone Send capture consumes the one-time choice, while a general capture leaves it on', () => {
  const {choice,doc,away,changes}=oneTimeChoice();
  const capture=runFunction('capturedSendTarget','m.js',{
    document:doc,OCAwayMode:away,
    sendTargetValue:()=>'role:desk',capturedManager:()=>({id:'selected-manager'}),
  },'  ');
  assert.equal(capture().emergency,true);
  assert.equal(choice.checked,true,'Refine context capture does not consume a Send choice');
  const first=capture(true),second=capture(true);
  assert.equal(first.emergency,true);
  assert.equal(choice.checked,false,'off at the Send press, without waiting for delivery');
  assert.equal(second.emergency,false,'exactly one Send is marked');
  assert.equal(first.target,'role:desk','no restriction to the primary target');
  assert.deepEqual(changes,[false],'one change event tells the page to unlight its menu button');
});

test('the shared one-time rule reads the choice, switches it off and says so only when it was on', () => {
  const {choice,doc,away,changes}=oneTimeChoice();
  assert.equal(away.takeEmergency(doc),true);
  assert.equal(choice.checked,false);
  assert.equal(away.takeEmergency(doc),false,'the next message is ordinary');
  assert.deepEqual(changes,[false]);
  assert.equal(away.takeEmergency({querySelector:()=>null}),undefined);
});

test('desktop Send uses the choice once, at the press, before the structure gate waits', async () => {
  const {choice,doc,away}=oneTimeChoice(), sent=[], waiting=[];
  const sendWithStructure=runFunction('sendWithStructure','app.js',{
    state:{},drafts:{activeId:()=>'draft-one'},document:doc,OCAwayMode:away,sendTargetValue:()=>'role:desk',
    sendGate:{send:(_id,run)=>{waiting.push(run);}},send:(...args)=>{sent.push(args[5]);},
  });
  sendWithStructure();
  assert.equal(choice.checked,false,'off at the press, while the Send still waits');
  sendWithStructure();
  for (const run of waiting) await run();
  assert.deepEqual(sent.map(x=>x.emergency),[true,false],'exactly one Send is marked');
  assert.equal(sent[0].target,'role:desk','no restriction to the primary target');
});

test('a desktop Reply is ordinary Mail and leaves the main box\'s choice for the next main Send', async () => {
  const {choice,doc,away,changes}=oneTimeChoice(), posts=[];
  const deliver=runFunction('deliverCoreReply','app.js',{
    document:doc,OCAwayMode:away,replyTargetRef:()=>'session:cc-one',refreshRoomState:async()=>{},
    postSendBody:async body=>{posts.push(body);return {message:{id:1}};},
  });
  await deliver({to:{emergency:true},text:'Words',sendId:'retained-reply'});
  assert.equal(posts[0].emergency,undefined);
  assert.equal(choice.checked,true);
  assert.deepEqual(changes,[]);
});

test('both actual page templates load the one shared controller and offer an unchecked emergency choice', () => {
  for (const file of ['index.html','m.html']) {
    const text = source(file);
    assert.match(text, /<script src="\/?away-mode\.js"><\/script>/);
    assert.match(text, /<input type="checkbox" data-away-emergency>/);
    assert.equal((text.match(/data-away-emergency/g)||[]).length,1);
  }
});

test('the actual desktop structure gate retains its press-time emergency choice across a wait', async () => {
  let pending, pressed;
  const choice={checked:true};
  const sendWithStructure=runFunction('sendWithStructure','app.js',{
    state:{},drafts:{activeId:()=>'draft-one'},document:{},
    OCAwayMode:{takeEmergency:()=>choice.checked},sendTargetValue:()=>'role:primary',
    sendGate:{send:(_id,run)=>{pending=run;}},
    send:(...args)=>{pressed=args[5];},
  });
  sendWithStructure();
  choice.checked=false;
  await pending();
  assert.equal(pressed.emergency,true);
  assert.equal(pressed.target,'role:primary');
});

function awayModule() {
  const module={exports:{}};
  vm.runInNewContext(source('away-mode.js'),{module});
  return module.exports;
}
test('the shared reading presents Room counts and the pending release line in every mode', () => {
  const away=awayModule();
  assert.equal(away.readingView({ok:true,data:{mode:'holding',held_count:7,record:null}}).title,'Holding · 7');
  const view=away.readingView({ok:true,data:{mode:'catching_up',revision:4,
    member_count:11,through:38,arrived_since_release:3,pending_batch_aliases:2,
    record:{operation:'op-1',revision:4,member_count:11,dan_report:null}}});
  assert.equal(view.title,'Catching up');
  assert.ok(view.lines.includes('Still coming from the last release: your report and the full record (11 messages).'));
  assert.ok(view.lines.includes('Active batch: 11 messages through M-38'));
  assert.ok(view.lines.includes('Arrivals since release: 3'));
  assert.ok(view.lines.includes('Pending batch aliases: 2'));
  const afterDan=away.readingView({ok:true,data:{mode:'not_holding',revision:5,
    record:{operation:'op-1',revision:4,member_count:27,dan_report:{id:90,state:'passed'}}}});
  assert.equal(afterDan.title,'Not holding');
  assert.ok(afterDan.lines.includes('Still coming from the last release: the full record (27 messages).'));
  const underHold=away.readingView({ok:true,data:{mode:'holding',held_count:2,revision:6,
    record:{operation:'op-1',revision:4,member_count:27,dan_report:{id:90,state:'passed'}}}});
  assert.equal(underHold.title,'Holding · 2');
  assert.ok(underHold.lines.includes('Still coming from the last release: the full record (27 messages).'));
  const none=away.readingView({ok:true,data:{mode:'not_holding',record:null}});
  assert.equal(none.title,'Not holding');
  assert.equal(none.lines.some(s=>s.includes('Still coming')),false);
});
test('the shared reading retains failed diagnostic envelopes and labels actual unit terminal PARTIAL', () => {
  const writers={ok:false,error:{code:'writer_scan_failed',message:'Fixture exact scan error'}};
  const unit={ok:true,active_state:'failed',exec_main_code:'1',exec_main_status:'2'};
  const view=awayModule().readingView({ok:true,data:{mode:'catching_up',writers,unit,report_message:null}});
  assert.ok(view.diagnostics[1].includes(JSON.stringify(writers,null,2)));
  assert.ok(view.lines.includes('Unit exit status 2: terminal PARTIAL for this invocation.'));
  assert.equal(awayModule().readingView({ok:true,data:{mode:'catching_up'}}).lines.some(s=>s.includes('PARTIAL')),false);
});
test('a failed base reading stays unavailable with its named error, never Not holding', () => {
  assert.throws(()=>awayModule().readingView({ok:false,error:{code:'core_read_failed',message:'Fixture unavailable'}}),
    /core_read_failed: Fixture unavailable/);
  assert.throws(()=>awayModule().readingView({ok:true,data:{}}),/mode was not recorded/);
});

test('control requests use the pending release operation and current control revision in any mode', () => {
  const away=awayModule(), rec={operation:'pending-op',revision:4,member_count:3,dan_report:null};
  for (const mode of ['catching_up','not_holding','holding']) {
    const data={mode,operation:'other-op',revision:6,report:null,record:rec};
    assert.deepEqual(JSON.parse(JSON.stringify(away.controlRequest('retry',data,null))),
      {url:'/api/away/retry',body:{operation:'pending-op',expectedRevision:6}});
  }
  for (const missing of [null,{mode:'catching_up',operation:'op',revision:null,record:rec},
      {mode:'catching_up',operation:'op',revision:6,record:null},{mode:'not_holding',operation:'op',revision:6}])
    assert.throws(()=>away.controlRequest('retry',missing,null),/unavailable|Retry needs/);
  assert.deepEqual(JSON.parse(JSON.stringify(away.controlRequest('hold',{mode:'not_holding'},'operation-uuid'))),
    {url:'/api/away/set',body:{hold:true,requestId:'operation-uuid'}});
  assert.deepEqual(JSON.parse(JSON.stringify(away.controlRequest('hold',{mode:'catching_up'},'operation-uuid'))),
    {url:'/api/away/set',body:{hold:true,requestId:'operation-uuid'}});
  assert.equal(away.controlRequest('release',{mode:'holding'},'request-uuid').body.hold,false);
});

test('Send summary preserves a committed M-id and named release error without claiming an uncommitted Send', () => {
  const away=awayModule();
  const summary=away.sendSummary({message:{id:27},release:{ok:false,error:{code:'away_moved',message:'Fixture race'}}});
  assert.match(summary,/Mail M-27 committed; release failed: away_moved: Fixture race/);
  assert.equal(away.sendSummary({message:{id:28},release:{ok:true,disposition:'after_release'}}),
    'Mail M-28 is committed and goes to the Manager right after your report.');
  assert.match(away.sendSummary({message:{id:29},release:{ok:true,control:{revision:8},status:{ok:false,error:{code:'read_failed'}}}}),
    /accepted at control revision 8; later status unavailable: read_failed/);
});
