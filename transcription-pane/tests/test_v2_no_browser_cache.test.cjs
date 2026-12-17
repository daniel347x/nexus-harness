'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const V2_DIR = path.resolve(__dirname, '../../manager-v2/static');

test('manager-v2/static has zero decisionCache, cardCache, reportsCache, programsRev, or managersFetchedAt', () => {
  const forbidden = [
    /\bdecisionCache\b/,
    /\bcardCache\b/,
    /\breportsCache\b/,
    /\bprogramsRev\b/,
    /\bmanagersFetchedAt\b/,
    /\bRoom\.decision\b/,
    /:9912\b/,
  ];
  const hits = [];
  for (const ent of fs.readdirSync(V2_DIR, { withFileTypes: true })) {
    if (!ent.isFile()) continue;
    const lines = fs.readFileSync(path.join(V2_DIR, ent.name), 'utf8').split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      for (const re of forbidden) {
        if (re.test(lines[i])) hits.push(`${ent.name}:${i + 1} matched ${re}: ${lines[i].trim()}`);
      }
    }
  }
  assert.deepEqual(hits, []);
});

test('createMarksClient reads /api/v2/managers and /api/v2/decisions/<id> fresh on every call', async () => {
  const sandbox = { globalThis: {} };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(fs.readFileSync(path.join(V2_DIR, 'v2-marks-client.js'), 'utf8'), sandbox);

  const calls = [];
  const fetchImpl = async (url, opts) => {
    calls.push({ url, cache: opts?.cache });
    if (url === '/api/v2/managers') {
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, managers: [{ id: 'cc-1', display_name: `Mgr-${calls.length}` }] }),
      };
    }
    if (url.startsWith('/api/v2/decisions/')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, available: true, id: 'DR-20261215-001', seq: calls.length }),
      };
    }
    throw new Error('Unexpected fetch: ' + url);
  };

  const client = sandbox.opcV2Marks.createMarksClient({ fetchImpl, doc: null });
  const m1 = await client.fetchManagers();
  const m2 = await client.fetchManagers();
  assert.equal(m1.managers[0].display_name, 'Mgr-1');
  assert.equal(m2.managers[0].display_name, 'Mgr-2');

  const d1 = await client.fetchDecision('DR-20261215-001');
  const d2 = await client.fetchDecision('DR-20261215-001');
  assert.equal(d1.seq, 3);
  assert.equal(d2.seq, 4);
  assert.equal(calls.length, 4);
  assert.ok(calls.every(c => c.cache === 'no-store'));
});
