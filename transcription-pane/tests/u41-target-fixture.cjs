/* U41 test mechanics around the real editor and U23 desktop shell.
 * Only transport, storage and window delivery are actors. No target owner,
 * bridge, validation, message handler or Send implementation is replaced.
 */
'use strict';
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const {pane} = require('./pane-fixture.cjs');
const D = require('./u23-desktop-fixture.cjs');
const readAsset = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const copy = value => JSON.parse(JSON.stringify(value));
const turn = () => new Promise(resolve => setImmediate(resolve));
async function drain(count = 6) { for (let i = 0; i < count; i++) await turn(); }
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
function manager(letter, number = 410, generation = 1) {
  const digit = String((number % 8) + 1);
  const uuid = digit.repeat(8) + '-' + digit.repeat(4) + '-4' + digit.repeat(3) +
    '-8' + digit.repeat(3) + '-' + digit.repeat(12);
  const id = 'cc-' + uuid;
  return {id, runtime:'claude', backend:'claude', source:'room', role:'manager', is_manager:true,
    native_id:uuid, executionId:id, generation, targetRef:id,
    title:'Manager-Session-' + number, display_name:'Manager-Session-' + number,
    seat:null, holds_seat:false, is_primary:false, state:'open', process:'alive', shows:'alive',
    turn:'idle', turn_live:false, close_requested_at:null};
}
function authority(t) {
  // Recorded Room facts only. The real roomTargetFromSession owns capabilities.
  return {ok:true, source:'room', copy:'live', session:{
    id:t.id, runtime:t.runtime, native_id:t.native_id, role:t.role, is_manager:t.is_manager,
    title:t.title, display_name:t.display_name, generation:t.generation,
    seat:t.seat, holds_seat:t.holds_seat, is_primary:t.is_primary,
    state:t.state, process:t.process, shows:t.shows, turn:t.turn, turn_live:t.turn_live,
    close_requested_at:t.close_requested_at}};
}
const intentOf = t => t.backend === 'opencode' ?
  {backend:'opencode', sessionId:t.sessionId || t.id} : {backend:'claude', targetRef:t.id || t.executionId};
const response = (body, status = 200) => new Response(JSON.stringify(body), {status});

function editor(t, {storage, records = [], older = false} = {}) {
  const f = pane({storage}), requests = [], messages = [], posts = [], errors = [], rules = [], holds = [];
  const recordsByRef = new Map(), receipts = new Map(), listeners = new Map();
  const origin = 'http://127.0.0.1:9987';
  let sequence = 0, action = 0;
  const register = record => {
    recordsByRef.set(record.id || record.sessionId || record.executionId, record);
    return record;
  };
  records.forEach(register);
  Object.assign(f.ctx, {origin, location:{origin},
    addEventListener(type, listener) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(listener);
    }});
  const child = {postMessage(data, targetOrigin) {
    messages.push({data:copy(data), origin:targetOrigin});
  }};
  f.el('claude-sessions-frame').contentWindow = child;
  f.api.state.editorId = 'u41-editor-' + f.api.state.pageEpoch;
  vm.runInContext('Object.assign(this.api,{moveToCurrentManager,freezeRefineTarget,replySends,replySendWaiters});', f.ctx);
  if (older) {
    vm.runInContext(readAsset('manager-order.js') + '\n' + readAsset('older-manager.js'), f.ctx);
    f.el('older-manager').querySelector = selector => f.el(selector === 'button' ? 'older-button' : 'older-line');
    f.el('dictation-area').clientWidth = 640;
  }
  const byRequest = request => {
    const q = request.query;
    return recordsByRef.get(q.targetRef) || [...recordsByRef.values()].find(record =>
      (q.sessionRef && record.sessionRef === q.sessionRef) ||
      (q.executionId && record.executionId === q.executionId) ||
      (q.id && (record.sessionId || record.id) === q.id));
  };
  async function transport(request) {
    const record = byRequest(request);
    if (request.path.startsWith('/api/v2/sessions/')) {
      const sid = decodeURIComponent(request.path.slice('/api/v2/sessions/'.length));
      const session = recordsByRef.get(sid);
      if (!session || session.id !== sid || request.method !== 'GET' ||
          request.url !== '/api/v2/sessions/' + encodeURIComponent(sid))
        throw Error('FixtureProtocolError: no Room authority for ' + request.url);
      return response(authority(session));
    }
    if (request.path === '/api/claude/sessions')
      return response({schemaVersion:1, backend:'claude', sessions:[...recordsByRef.values()]
        .filter(record => record.backend !== 'opencode'), hasMore:false, status:'complete'});
    if (request.path === '/api/claude/state') {
      if (!record) throw Error('FixtureProtocolError: no state for ' + request.url);
      return response({...record, schemaVersion:1, backend:'claude',
        liveState:{state:'ready', native_session_state:'idle', primary_turn_open:false,
          pending_message_uuids:[], settings_unverified:false}});
    }
    if (request.path === '/api/claude/send') {
      const body = request.body;
      const to = recordsByRef.get(body.targetRef);
      if (!to) throw Error('FixtureProtocolError: no Send destination');
      const receipt = {execution_id:to.executionId, generation:to.generation,
        message_uuid:body.messageUuid, original:body.original, submitted:body.submitted,
        durable:true, acknowledged:true, status:'acknowledged'};
      receipts.set(body.messageUuid, receipt); posts.push(request);
      return response({...to, schemaVersion:1, backend:'claude', receipt});
    }
    if (request.path === '/api/claude/receipt')
      return response({...record, schemaVersion:1, backend:'claude',
        receipt:receipts.get(request.query.messageUuid) || null});
    if (request.path === '/api/opencode/manager') {
      if (!record) throw Error('FixtureProtocolError: no OpenCode Manager for ' + request.url);
      const sid = record.sessionId || record.id;
      return response({schemaVersion:1, backend:'opencode', sessionId:sid,
        target:{backend:'opencode', sessionId:sid, witness:record.witness},
        title:record.title, agent:'manager', directory:'/fixture/manager-sessions',
        createdAt:1792000000000, capabilities:{send:true, control:true, context:true},
        busy:false, context:{status:'unknown'}});
    }
    if (request.path === '/api/opencode/manager-models')
      return response({schemaVersion:1, backend:'opencode', models:[]});
    throw Error('FixtureProtocolError: unmodelled request ' + request.url);
  }
  f.ctx.fetch = async (input, options = {}) => {
    const url = new URL(String(input), origin);
    const request = {sequence:++sequence, url:url.pathname + url.search, path:url.pathname,
      query:Object.fromEntries(url.searchParams), method:options.method || 'GET',
      body:options.body ? JSON.parse(options.body) : null, signal:options.signal};
    requests.push(request);
    try {
      const at = rules.findIndex(rule => rule.match(request));
      if (at >= 0) {
        const rule = rules.splice(at, 1)[0];
        rule.request = request; rule.entered.resolve(request);
        // Deliberately ignore abort: the product's E5 check must reject stale answers.
        const answer = await rule.gate.promise;
        if (answer !== undefined) return answer;
      }
      return await transport(request);
    } catch (error) {
      if (String(error.message).startsWith('FixtureProtocolError')) errors.push(error.message);
      throw error;
    }
  };
  const hold = match => {
    const rule = {match, entered:deferred(), gate:deferred()};
    rules.push(rule); holds.push(rule);
    return {entered:rule.entered.promise, release:answer => rule.gate.resolve(answer),
      reject:error => rule.gate.reject(error), get request() { return rule.request; }};
  };
  const receive = data => f.api.handleTargetMessage({data, source:child, origin});
  const targetMessage = (target, extra = {}) => ({schemaVersion:1, type:'target',
    clientId:'u41-frame', editorId:f.api.state.editorId, actionId:'u41-action-' + (++action),
    actionRevision:action, targetRevision:f.api.state.targetRevision, ...intentOf(target), ...extra});
  const intent = (target, revision = 1, clientId = 'u41-frame') => {
    assert.equal(typeof f.ctx.opcTargetIntent, 'function',
      'U41 requires the top-level opcTargetIntent bridge before initialization');
    return f.ctx.opcTargetIntent({clientId, selectionRevision:revision,
      target:target === null ? null : intentOf(target)});
  };
  t?.after(async () => {
    for (const rule of holds) rule.gate.resolve();
    await drain(2);
    assert.deepEqual(errors, [], 'The editor fixture reached only modelled inert routes');
  });
  return Object.assign(f, {origin, child, requests, messages, posts, errors, listeners,
    recordsByRef, receipts, register, hold, receive, targetMessage, intent});
}

async function frame(t) {
  const f = await D.fixture(t, {source:'host-stored', rows:531, references:true,
    beforeCreate(context) { vm.runInNewContext(readAsset('manager-order.js'), context); }});
  const ready = (descriptor, letter, number) => Object.assign(descriptor, {
    schemaVersion:1, backend:'claude', source:'host', role:'Manager', displayRole:'manager',
    roleFacts:{role:'Manager', provenance:'host', isManager:true, isMain:true},
    id:'cc-' + descriptor.uuid, runtime:'claude', native_id:descriptor.uuid, is_manager:true,
    executionId:'cc-' + descriptor.uuid, generation:1, targetRef:'cc-' + descriptor.uuid,
    storeRef:'S'.repeat(32), scopeRef:descriptor.scopes[0].scopeRef,
    title:'Manager-Session-' + number, sessionLabel:'Manager-Session-' + number,
    display_name:'Manager-Session-' + number, seat:null, holds_seat:false, is_primary:false,
    state:'open', process:'alive', shows:'alive', close_requested_at:null, turn:'idle', turn_live:false,
    lifecycle:'live', cwd:'/fixture/manager-sessions',
    capabilities:{history:true, nativeInput:true, controls:true, reconnect:true},
    leafRef:null, leafUuid:null, fileEpoch:null, contextIdentity:null, scope:'main'});
  f.A = ready(f.sample.descriptor, 'A', 410);
  f.B = ready(f.peer.descriptor, 'B', 411);
  // The reader owns cloned fixture rows; its pages must offer each rewritten row's own targetRef.
  for (const data of f.wire.datasets.values()) {
    const row = [f.A, f.B].find(row => row.sessionRef === data.descriptor.sessionRef);
    if (row) data.descriptor.targetRef = row.targetRef;
  }
  f.api.state.inventory = [f.A, f.B];
  f.api.state.managerFamilyRows = {claude:[f.A, f.B], opencode:[]};
  f.api.state.viewOnly = null;
  f.api.inventory(true);
  return f;
}

function connect(e, f, {bridge = true} = {}) {
  const parent = f.doc.defaultView.parent;
  const original = parent.postMessage;
  const work = [];
  if (bridge && typeof e.ctx.opcTargetIntent === 'function') parent.opcTargetIntent = e.ctx.opcTargetIntent;
  else delete parent.opcTargetIntent;
  e.child.postMessage = (data, targetOrigin) => {
    e.messages.push({data:copy(data), origin:targetOrigin});
    setImmediate(() => f.api.targetMessage({data, source:parent, origin:f.origin}));
  };
  // The actual frame and editor agree on one inert origin.
  e.ctx.origin = f.origin; e.ctx.location = {origin:f.origin};
  e.origin = f.origin;
  e.receive = data => e.api.handleTargetMessage({data, source:e.child, origin:f.origin});
  parent.postMessage = (data, targetOrigin) => {
    original(data, targetOrigin);
    setImmediate(() => {
      const promise = e.api.handleTargetMessage({data, source:e.child, origin:f.origin});
      work.push(Promise.resolve(promise));
    });
  };
  e.child.opcCurrentManager = {read:f.api.currentManager, open:f.api.openCurrentManager};
  return {work, async settled() { await drain(); await Promise.all(work); await drain(); }};
}

// T49 shares the piece check's real draft store and structure lane between both acceptance files.
function withDrafts(f) {
  vm.runInContext(readAsset('edit-records.js') + '\n' + readAsset('drafts.js'), f.ctx);
  f.box.style.setProperty = (key, value) => { f.box.style[key] = value; };
  vm.runInContext(`
    drafts = opcDrafts.create({prefix:'pane_drafts_v1', page:state.pageEpoch});
    shownDraft = drafts.load($('transcript').value).id;
    this.u41Drafts = drafts;
  `, f.ctx);
  return f.ctx.u41Drafts;
}

function backgroundStructure(f) {
  const provider = deferred(), entered = deferred(), fetch = f.ctx.fetch;
  const emptyPass = () => ({ok:true,json:async()=>({schemaVersion:1,text:'[]'})});
  f.ctx.fetch = async (input, options) => {
    if (String(input) === '/api/note-writer') {
      entered.resolve(); return provider.promise;
    }
    return fetch(input, options);
  };
  vm.runInContext(readAsset('structure-pass.js'), f.ctx);
  f.ctx.u41StructureClock = 0;
  vm.runInContext(`
    startStructure({now:() => u41StructureClock});
    this.u41StructureTest = {send:sendWithStructure, gate:sendGate, lane:structure};
  `, f.ctx);
  const owners = f.ctx.u41StructureTest;
  return {entered:entered.promise, release:() => provider.resolve(emptyPass()),
    send:owners.send, gate:owners.gate, lane:owners.lane,
    start(id) {
      owners.lane.landed(id);
      f.ctx.u41StructureClock = 9001;
      owners.lane.tick();
      assert.equal(owners.lane.running()?.final, false, 'This is the ordinary idle background pass');
    }};
}

module.exports = {editor, frame, connect, manager, authority, intentOf, response, deferred, drain, turn, copy,
  withDrafts, backgroundStructure};
