const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const read = file => fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
const app = read('app.js');
// Exact production entry bodies, not replacements for them. The surrounding desktop IO functions
// (apiJson, refreshRoomState, renderTarget) are inert protocol endpoints in this closed Node proof.
const direct = app.slice(app.indexOf('function replyTargetRef('), app.indexOf('let lastCurrentManager'));
const postSend = app.slice(app.indexOf('async function postSendBody('), app.indexOf('async function refreshRoomState('));
const exactly = 'Exact desktop Reply words. 😀';

function fixture(backend) {
  const storage = new Map(), observations = [], accepted = [], roomRefreshes = [];
  const target = backend === 'claude'
    ? {backend: 'claude', executionId: 'cc-fixture', uuid: 'fixture-uuid', generation: 1, targetRef: 'fixture-target', role: 'Manager', source: 'host'}
    : {backend: 'opencode', sessionId: 'ses_123456789abcABCDEFGHIJKLMN', witness: 'a'.repeat(64)};
  const expectedTarget = 'session:' + (backend === 'claude' ? 'fixture-target' : 'ses_123456789abcABCDEFGHIJKLMN');
  let endpoint = async payload => { accepted.push(payload); return {message: {id: 'msg_123456789abcABCDEFGHIJKLMN'}}; };
  const ctx = {
    console, crypto: webcrypto, AbortController, URLSearchParams, DOMException, setTimeout, clearTimeout,
    localStorage: {getItem: k => storage.get(k) || null, setItem: (k, v) => storage.set(k, v)},
    addEventListener() {}, removeEventListener() {},
    send() { return Promise.resolve({reason: null}); },
    renderTarget() {},
    refreshRoomState: async sid => { roomRefreshes.push(sid); },
    apiJson: async (url, body) => { observations.push({url, body}); if (url !== '/api/send') throw new Error('unexpected ' + url); return endpoint(body); },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(['refine-core.js', 'structure-pass.js', 'opencode-manager.js', 'composer-core.js', 'composer.js', 'composer-delivery.js'].map(read).join('\n;\n'), ctx);
  vm.runInContext(direct + '\n' + postSend, ctx);
  const core = ctx.opcComposer.get();
  core.openBox('reply:desktop', 'reply', null);
  core.register('reply:desktop', {capture: () => target, send: context => ctx.deliverCoreReply(context)});
  const id = core.receive(exactly, {box: 'reply:desktop'}).pill;
  return {ctx, core, id, target, expectedTarget, observations, accepted, roomRefreshes,
    setEndpoint(fn) { endpoint = fn; }, storage};
}

for (const backend of ['claude', 'opencode']) {
  for (const outcome of ['success', 'failure']) {
    test('desktop Reply ' + backend + ' waits for the earlier main Send ' + outcome + ' without changing its synchronous call or promise', async () => {
      const f = fixture(backend), receiver = {}, argument = {id: 'legacy-main'}, calls = [];
      let resolve, reject;
      const original = new Promise((yes, no) => { resolve = yes; reject = no; });
      f.ctx.send = function (...args) { calls.push({receiver: this, args}); return original; };
      f.ctx.wireReplyAdmission();
      const returned = f.ctx.send.call(receiver, argument, 'unchanged');
      assert.equal(returned, original);
      assert.equal(calls.length, 1, 'the original runs in the same tick');
      assert.equal(calls[0].receiver, receiver);
      assert.equal(calls[0].args[0], argument);
      assert.equal(calls[0].args[1], 'unchanged');
      f.core.send(f.id);
      const waiting = f.core.state().pills[f.id];
      assert.equal(waiting.phase, 'waiting');
      assert.equal(waiting.sendId, null);
      assert.equal(waiting.text, exactly);
      assert.match(f.core.status(f.id), /waits for the earlier Send/);
      assert.equal(f.observations.length, 0);
      assert.equal(f.accepted.length, 0);
      const before = JSON.parse(f.storage.get('pane_composer_v1')).snapshot.pills.find(p => p.id === f.id);
      assert.equal(before.sendId, null);
      const answer = outcome === 'success' ? {exact: 'legacy result'} : new Error('inert main failure');
      if (outcome === 'success') { resolve(answer); assert.equal(await returned, answer); }
      else { reject(answer); await assert.rejects(returned, error => error === answer); }
      await f.core.settled();
      assert.equal(f.accepted.length, 1);
      assert.equal(f.observations.filter(x => x.url === '/api/send').length, 1);
      assert.deepEqual(Object.keys(f.observations[0].body).sort(), ['messageUuid', 'original', 'reply_segments', 'submitted', 'target'].sort());
      assert.equal(f.observations[0].body.target, f.expectedTarget);
      assert.equal(f.observations[0].body.original, exactly);
      assert.equal(f.observations[0].body.submitted, exactly);
      assert.equal(f.core.state().pills[f.id], undefined);
      assert.equal(vm.runInContext('desktopSendCompletion', f.ctx), null);
      assert.deepEqual(f.roomRefreshes, [f.expectedTarget.slice('session:'.length)], 'one live Room refresh after the 200 acknowledgement');
    });
  }
  test('desktop Reply ' + backend + ' retains id and words after a refused send; an acknowledged retry removes only that pill with the same retained id', async () => {
    const f = fixture(backend);
    let attempt = 0, finish;
    f.setEndpoint(async payload => {
      attempt++;
      if (attempt === 1) throw new Error('Send failed: HTTP 502');
      finish = payload; f.accepted.push(payload);
      return {message: {id: 'msg_123456789abcABCDEFGHIJKLMN'}};
    });
    f.core.send(f.id); await f.core.settled();
    const failed = f.core.state().pills[f.id];
    assert.equal(failed.phase, 'failed'); assert.equal(failed.text, exactly); assert.ok(failed.sendId);
    assert.match(failed.note, /Send failed: HTTP 502/);
    assert.equal(f.accepted.length, 0); assert.equal(f.roomRefreshes.length, 0);
    const before = failed.sendId;
    f.core.send(f.id); await f.core.settled();
    assert.equal(f.core.state().pills[f.id], undefined); assert.equal(f.accepted.length, 1);
    assert.equal(finish.messageUuid, before, 'the retry sends the same retained messageUuid');
    assert.equal(finish.target, f.expectedTarget);
    const ids = f.observations.map(x => x.body.messageUuid);
    assert.ok(ids.every(id => id === before));
  });
}

test('deliverCoreReply refuses a Reply with no session target or no retained send id before any endpoint call', async () => {
  const f = fixture('opencode');
  await assert.rejects(f.ctx.deliverCoreReply({to: null, text: exactly, sendId: 'keep-id'}), /Reply target names no session; words stay\./);
  await assert.rejects(f.ctx.deliverCoreReply({to: f.target, text: exactly}), /Reply needs its retained send id; words stay\./);
  assert.equal(f.observations.length, 0);
});

test('desktop wireReplyAdmission repaints renderTarget while a core Reply owns sendingNow and exposes coreSending', async () => {
  const f = fixture('claude');
  let finishSend, repaints = [];
  f.setEndpoint(async payload => {
    await new Promise(r => { finishSend = r; });
    return {message: {id: 'msg_123456789abcABCDEFGHIJKLMN'}};
  });
  const baseRender = f.ctx.renderTarget;
  f.ctx.renderTarget = () => {
    repaints.push(vm.runInContext('typeof coreSending === "function" ? coreSending() : null', f.ctx));
    baseRender();
  };
  f.ctx.wireReplyAdmission();
  f.core.send(f.id);
  for (let i = 0; i < 10 && !finishSend; i++) await new Promise(r => setImmediate(r));
  assert.ok(finishSend, 'Reply delivery entered the endpoint');
  assert.equal(repaints.at(-1), true, 'renderTarget saw coreSending()===true when Reply entered sendingNow');
  finishSend();
  await f.core.settled();
  assert.equal(repaints.at(-1), false, 'renderTarget saw coreSending()===false after Reply settled');
  assert.equal(f.core.state().pills[f.id], undefined);
});
