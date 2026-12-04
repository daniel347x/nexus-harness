const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('the retained legacy recovery fixture only exports functions at load and never reads storage or imports into the core', () => {
  const ctx = {};
  let storageReads = 0, coreReads = 0;
  Object.defineProperty(ctx, 'localStorage', { get() { storageReads++; throw new Error('No storage access at load.'); } });
  Object.defineProperty(ctx, 'opcComposer', { get() { coreReads++; throw new Error('No composer access at load.'); } });
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'note-owned-recovery.js'), 'utf8'), ctx);
  assert.equal(storageReads, 0); assert.equal(coreReads, 0);
  assert.equal(typeof ctx.noteRecoveryFixture.latest, 'function');
  for (const name of ['runOwnedNoteRecovery', 'runProtectedSourceSettlement', 'runTakeOverSettlement']) assert.equal(typeof ctx[name], 'function');
});
