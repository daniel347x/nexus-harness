// Supplemental P10 regressions; the guarded acceptance files remain unchanged.
// Exercise the real phone shell and item-stars client through inert fixture routes.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {UUID, phoneServer, phoneRules} = require('./u23-phone-fixture.cjs');

test('U23-P10 · a rejected discovery stays silent after a newer chip press', async () => {
  const server = phoneServer();
  const a = server.addClaude({uuid: UUID(601)});
  const b = server.addClaude({uuid: UUID(602)});
  const f = phoneRules(server, {itemStars: true});
  f.api.state.managers = [a, b];
  await f.api.selectManager(a.executionId);
  const gate = server.hold('/api/item-stars/resolve');
  server.fail('/api/item-stars/resolve');
  const showing = f.api.showItem('item:claude:cc-' + a.uuid + '@msg-rejected', {});
  await f.until(() => gate.matched, 'the held discovery');
  await f.api.selectManager(b.executionId);
  f.api.state.view = 'programs';
  const before = f.el('read-status').textContent;
  gate.release();

  assert.equal(await showing, false);
  assert.equal(f.api.state.view, 'programs', 'a stale rejection never switches back to Chat');
  assert.equal(f.el('read-status').textContent, before, 'a stale rejection publishes no notice');
  assert.equal(f.api.state.selected, b.executionId);
  assert.equal(f.api.state.target.executionId, b.executionId);
  assert.equal(server.count('/api/item-stars/resolve'), 1, 'no later reader is tried');
});

test('U23-P10 · a current rejected discovery keeps the existing failure notice', async () => {
  const server = phoneServer();
  const a = server.addClaude({uuid: UUID(603)});
  const f = phoneRules(server, {itemStars: true});
  f.api.state.managers = [a];
  await f.api.selectManager(a.executionId);
  f.api.state.view = 'programs';
  server.fail('/api/item-stars/resolve');

  assert.equal(await f.api.showItem('item:claude:cc-' + a.uuid + '@msg-current', {}), false);
  assert.equal(f.api.state.view, 'chat', 'the current failure retains the existing Chat status route');
  assert.match(f.el('read-status').textContent, /Cannot find that starred item:/);
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.api.state.target.executionId, a.executionId);
});
