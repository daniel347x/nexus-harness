'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'rounds-map.html'), 'utf8');
const start = source.indexOf('    // [ap:PA76DF]');
const end = source.indexOf("    el('rounds-starred').click();el('rounds-close').click();", start);
assert.ok(start >= 0 && end > start);
const wrapped = source.slice(start, end);
const original = wrapped.slice(wrapped.indexOf("    check('phone ★ height:"), wrapped.indexOf('    } catch (error)'));

function run(code, passing) {
  const checks = [], reads = {height: 0, row: 0}, state = {
    roundsTouch: false, roundsMoved: 400, roundsGrow: 12, roundsAim: true, roundsAimDue: true,
  };
  const context = vm.createContext({checks,
    check(name, passed) { checks.push({name, passed: !!passed}); if (!passed) throw new Error(name); },
    panel: {style: {height: '293px'}},
    api: {state: new Proxy(state, {set() { throw new Error('Diagnostic state is read-only'); }})},
    w: {performance: {now: () => 500}}, opened: 293, r29: 500, oneRow: 100,
    list: {scrollHeight: 664, clientHeight: passing ? 664 : 163},
    height() { reads.height++; return passing ? 742 : 293; },
    cap: () => 742, items: () => 'read:R02,read:R03,read:R29', mine: () => true,
    li: () => ({getBoundingClientRect() { reads.row++; return {top: 500}; }}),
  });
  let thrown;
  try { vm.runInContext(code, context); } catch (error) { thrown = error.message; }
  return {checks, reads, thrown};
}

test('round growth failure details retain the exact old name predicate failure and geometry-read count', () => {
  const before = run(original, false), after = run(wrapped, false);
  assert.equal(after.checks.length, 1);
  assert.equal(after.checks[0].name, before.checks[0].name);
  assert.equal(after.checks[0].passed, before.checks[0].passed);
  assert.equal(after.thrown, before.thrown);
  assert.deepEqual(after.reads, before.reads);
  assert.deepEqual(JSON.parse(JSON.stringify(after.checks[0].details)), {
    inlineHeight: '293px', roundsTouch: false, roundsMoved: 400, stillFor: 100,
    growPending: true, roundsAim: true, roundsAimDue: true,
  });
});

test('round growth success adds no diagnostic detail or extra geometry read', () => {
  const before = run(original, true), after = run(wrapped, true);
  assert.equal(after.thrown, undefined);
  assert.deepEqual(after.checks, before.checks);
  assert.deepEqual(after.reads, before.reads);
  assert.equal(after.checks[0].details, undefined);
});
