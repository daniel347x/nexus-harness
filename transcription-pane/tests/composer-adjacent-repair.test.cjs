const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {createRequire} = require('node:module');
const {phone} = require('./composer-phone-feedback-fixture.cjs');

function notices(f) {
  const node = f.el('m-status'), get = f.ctx.document.getElementById.bind(f.ctx.document), writes = [];
  const observed = new Proxy(node, {
    set(target, key, value) {
      if (key === 'textContent') writes.push(String(value));
      return Reflect.set(target, key, value);
    },
  });
  f.ctx.document.getElementById = id => id === 'm-status' ? observed : get(id);
  return writes;
}

test('ordinary phone Refine emits its completion notice before later Send replaces it', async () => {
  const f = phone(), writes = notices(f);
  f.ctx.phone.state.config.set('refine_think_level', 'max');
  f.type('Raw ordinary words.');
  await f.ctx.phone.refine(); await f.c.settled();
  assert.ok(writes.some(text => text.startsWith('Refined.')), JSON.stringify(writes));
});

test('phone RA&S emits a Refined completion notice for Status history as well as its Sending notice', async () => {
  const f = phone(), writes = notices(f);
  f.ctx.phone.state.config.set('refine_think_level', 'max');
  f.type('Raw through words.');
  await f.ctx.phone.refineSend('whole'); await f.c.settled();
  assert.equal(f.sends.length, 1);
  assert.ok(writes.some(text => text.startsWith('Sending.')), JSON.stringify(writes));
  assert.ok(writes.some(text => text.startsWith('Refined.')), JSON.stringify(writes));
});

function openCodePhone() {
  // Reuse the real inert phone fixture, adding only the production OpenCode
  // dependency before m.js initializes its adapter. No product body is changed.
  const filename = path.join(__dirname, 'composer-phone-feedback-fixture.cjs');
  const localRequire = createRequire(filename), module = {exports: {}};
  const load = name => {
    const found = localRequire(name);
    if (name !== './dictation-scopes-fixture.cjs') return found;
    return {...found, read(file) {
      return file === 'm.js' ? found.read('opencode-manager.js') +
        '\n; const initialInertFetch = globalThis.fetch; globalThis.fetch = (...args) => ' +
        'globalThis.adjacentTransport ? globalThis.adjacentTransport(...args) : initialInertFetch(...args);\n;\n' +
        found.read(file).replace('  registerPhoneComposers();',
          '  globalThis.mountMainForTest = mountMainComposer;\n  registerPhoneComposers();') : found.read(file);
    }};
  };
  vm.runInThisContext('(function(require,module,exports){\n' + fs.readFileSync(filename, 'utf8') + '\n})',
    {filename})(load, module, module.exports);
  const f = module.exports.phone(), sid = 'ses_' + 'a'.repeat(12) + 'A'.repeat(14), witness = 'a'.repeat(64);
  const target = {backend: 'opencode', sessionId: sid, witness}, intents = [], posts = [], admissions = [];
  const records = new Map(), writes = notices(f);
  const env = data => ({schemaVersion: 1, backend: 'opencode', ...data});
  const json = data => ({ok: true, status: 200, text: async () => JSON.stringify(data), json: async () => data});
  f.ctx.adjacentTransport = async (url, options = {}) => {
    const u = new URL(String(url), 'http://127.0.0.1:18001'), body = options.body && JSON.parse(options.body);
    if (u.pathname === '/api/opencode/manager') return json(env({target, sessionId: sid, title: 'OpenCode A',
      agent: 'manager', model: {providerID: 'fixture', id: 'fixture'}, directory: '/w/manager-sessions',
      busy: true, capabilities: {send: true, control: true, context: true}}));
    if (u.pathname === '/api/opencode/intent') {
      intents.push(body);
      const rec = {operationId: body.operationId, intent: body, kind: body.kind, state: 'prepared',
        nativeId: 'msg_' + '1'.repeat(26), acknowledged: false};
      records.set(body.operationId, rec); return json(env(rec));
    }
    if (u.pathname === '/api/opencode/send') {
      posts.push(body);
      admissions.push(JSON.parse(f.store.get('pane_composer_v1')).snapshot);
      const rec = records.get(body.operationId);
      return json(env({...rec, state: 'pending', acknowledged: true, detail: 'Exact native pending evidence'}));
    }
    throw new Error('Unexpected inert OpenCode route ' + u.pathname);
  };
  f.ctx.phone.state.target = target; f.ctx.phone.state.selected = sid;
  // Expose and invoke the unchanged existing mount in this inert DOM. This is
  // the real Delivered subscriber that the simpler provider fixture omits.
  const create = f.ctx.document.createElement.bind(f.ctx.document);
  f.ctx.document.createElement = tag => { const n = create(tag); n.after = () => {}; return n; };
  f.el('m-chips-row').after = () => {};
  const line = create('span'); line.className = 'm-structure-text'; f.el('m-structure').append(line);
  f.ctx.mountMainForTest();
  return {...f, target, intents, posts, admissions, writes};
}

test('the exact pending OpenCode steer clears only its acknowledged pill and preserves its admission evidence', async () => {
  const f = openCodePhone(), words = 'Long dictated original 雪 with everything, no crop.';
  f.type(words); await f.ctx.phone.send(); await f.c.settled();
  assert.equal(f.posts.length, 1, JSON.stringify({notices: f.writes, pills: f.c.state().pills}));
  const intent = f.intents[0], admitted = f.admissions[0].pills.filter(p => p.sendId === intent.operationId);
  assert.equal(admitted.length, 1); assert.equal(admitted[0].text, words);
  assert.equal(f.el('m-draft').value, '');
  assert.equal(f.posts[0].operationId, intent.operationId);
  assert.equal(intent.original, words);
  assert.equal(Object.values(f.c.state().pills).some(p => p.sendId === intent.operationId), false);
  assert.equal(f.c.state().recent[0].sendId, intent.operationId);
  assert.equal(f.el('m-status').textContent, 'Delivered.');
});
