const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
const start = app.indexOf('async function resolveTarget() {');
const end = app.indexOf('\nfunction renderTarget()', start);
assert.ok(start >= 0 && end > start);

test('late followed-session GET cannot overwrite a newer manual target', async () => {
  let mode = 'follow', release;
  const state = { target: null, watcher: { sessionId: 'ses_followed', title: 'followed', age_s: 1 } };
  const ctx = {
    state, ls: { get: () => mode }, K: { targetMode: 'mode' },
    oc: () => new Promise(resolve => { release = resolve; }),
    renderTarget() {}, refreshContext() {}, $: () => ({}),
  };
  vm.createContext(ctx); vm.runInContext(app.slice(start, end), ctx);
  const pending = ctx.resolveTarget();
  mode = 'ses_manual'; state.target = { id: 'ses_manual', title: 'manual' };
  release({ data: { title: 'old followed title', agent: 'manager' } }); await pending;
  assert.equal(state.target.id, 'ses_manual'); assert.equal(state.target.title, 'manual');
});
test('late session GET cannot overwrite a target replaced during the request', async () => {
  let release;
  const state = { target: null, watcher: { sessionId: 'ses_first', age_s: 1 } };
  const ctx = {
    state, ls: { get: () => 'follow' }, K: { targetMode: 'mode' },
    oc: () => new Promise(resolve => { release = resolve; }),
    renderTarget() {}, refreshContext() {}, $: () => ({}),
  };
  vm.createContext(ctx); vm.runInContext(app.slice(start, end), ctx);
  const pending = ctx.resolveTarget(); state.target = { id: 'ses_second', title: 'newer' };
  release({ data: { title: 'older' } }); await pending;
  assert.equal(state.target.id, 'ses_second'); assert.equal(state.target.title, 'newer');
});
