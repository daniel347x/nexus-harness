const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const protocol = require('../static/opencode-manager.js');

test('the OpenCode page initial Send returns the real server envelope with the same exact pending receipt', async () => {
  const html = fs.readFileSync(process.env.COMPOSER_OPENCODE_PAGE_SOURCE ||
    path.join(__dirname, 'phone-opencode-managers.html'), 'utf8');
  const enrichBody = html.slice(html.indexOf('      const enrich=rec=>{'), html.indexOf('      const managerState='));
  const branchStart = html.indexOf("}else if(u.pathname==='/api/opencode/send'){");
  const branch = html.slice(branchStart + "}else if(u.pathname==='/api/opencode/send'){".length,
    html.indexOf("}else if(u.pathname==='/api/opencode/launch-manager'){", branchStart));
  const handler = Function('fx', 'body', 'env', 'json', 'snapshotAt',
    enrichBody + '\nlet data;\n' + branch + '\nreturn json(data);');
  const target = {backend: 'opencode', sessionId: 'ses_' + 'a'.repeat(12) + 'A'.repeat(14), witness: 'a'.repeat(64)};
  const text = 'Long dictated original 雪 with everything, no crop.', operationId = 'fixture-pending-operation';
  const intent = {schemaVersion: 1, backend: 'opencode', operationId, kind: 'send', target,
    original: text, submitted: text, delivery: 'steer'};
  const record = {operationId, intent, kind: 'send', state: 'prepared',
    nativeId: 'msg_' + '1'.repeat(12) + 'S' + '1'.repeat(13), acceptedAt: 1792584000, acknowledged: false};
  const fx = {ops: new Map([[operationId, record]]), sendAdmissions: [], sendPosts: [],
    messages: new Map(), holdAck: new Set(), busy: true, seq: 0};
  const env = data => ({schemaVersion: 1, backend: 'opencode', ...data});
  const json = (data, status = 200) => ({ok: status === 200, status, json: async () => data});
  const result = await protocol.request('send', {schemaVersion: 1, backend: 'opencode', operationId}, undefined,
    async (url, options) => {
      assert.equal(url, '/api/opencode/send');
      return handler(fx, JSON.parse(options.body), env, json, () => ({pills: []}));
    });
  assert.equal(result.schemaVersion, 1);
  assert.equal(result.backend, 'opencode');
  assert.equal(result.state, 'pending');
  assert.equal(result.acknowledged, true);
  assert.equal(result.detail, 'Exact native pending evidence');
  assert.deepEqual(result.intent, intent);
  protocol.verify(record, result);
  assert.equal(protocol.acknowledged({...record, receipt: result}), true);
  assert.equal(fx.sendPosts.length, 1);
  assert.equal(fx.sendAdmissions[0].operationId, operationId);
  assert.equal(fx.messages.get(record.nativeId).text, text);
});
