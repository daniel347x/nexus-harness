// 💾 The backup warning box (static/backup-warning.js), offline: its five-minute rule and both pages' markup.
// No fetch, no real timer, no browser: a fake clock, fake readings and a small DOM double.
const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');

const box = require(path.join(__dirname, '../static/backup-warning.js'));
const MIN = 60 * 1000;
const red = (problems = ['no good run for 52 min (limit 45 min)'], extra = {}) => ({
  ok: true, backup: { ok: true, state: 'red', problems, lastSuccessAt: '2026-11-24T09:08:00Z', ...extra },
  history: { ok: true, captureState: 'ok' } });
const green = () => ({ ok: true, backup: { ok: true, state: 'ok', problems: [] }, history: { ok: true, captureState: 'ok' } });
const failed = () => ({ ok: false, backup: { ok: false, error: 'oc.sh backup status --json gave no output (no exit: stopped)' } });

test('no box before five unbroken minutes of red, one after, and it goes at the first good reading', () => {
  const watch = box.createWatch();
  for (let m = 0; m <= 4; m++) {
    watch.observe(red(), m * MIN);
    assert.deepEqual(watch.visible(m * MIN), [], `minute ${m}`);
  }
  assert.deepEqual(watch.visible(5 * MIN - 1), []);
  assert.equal(watch.nextChange(4 * MIN), MIN, 'the page repaints when the five minutes end');
  watch.observe(red(), 5 * MIN);
  assert.equal(watch.visible(5 * MIN).length, 1);
  watch.observe(green(), 6 * MIN);
  assert.deepEqual(watch.visible(6 * MIN), []);
  for (let m = 7; m <= 11; m++) watch.observe(red(), m * MIN);
  assert.deepEqual(watch.visible(11 * MIN), [], 'a cleared problem starts its five minutes again');
  watch.observe(red(), 12 * MIN);
  assert.equal(watch.visible(12 * MIN).length, 1);
});

test('a failed or unreadable read never shows a box by itself, nor keeps an old one up', () => {
  const watch = box.createWatch();
  for (let m = 0; m <= 30; m++) {
    watch.observe(m % 2 ? failed() : null, m * MIN);
    assert.deepEqual(watch.visible(m * MIN), []);
  }
  watch.observe(red(), 31 * MIN);
  for (let m = 32; m <= 40; m++) watch.observe(failed(), m * MIN);
  assert.deepEqual(watch.visible(40 * MIN), [], 'red once, then only failed reads: unknown, not a problem');
  const shown = box.createWatch();
  for (let m = 0; m <= 5; m++) shown.observe(red(), m * MIN);
  assert.equal(shown.visible(5 * MIN).length, 1);
  shown.observe(failed(), 6 * MIN);
  assert.equal(shown.visible(6 * MIN).length, 1, 'one late read does not hide a real problem');
  assert.deepEqual(shown.visible(5 * MIN + box.STALE_MS + 1), [], 'but a box never outlives its readings');
});

test('a gap in the readings restarts the five minutes', () => {
  const watch = box.createWatch();
  watch.observe(red(), 0);
  watch.observe(red(), 4 * MIN);  // four minutes without a reading: not unbroken
  assert.deepEqual(watch.visible(6 * MIN), []);
  watch.observe(red(), 9 * MIN);
  assert.deepEqual(watch.visible(9 * MIN), [], 'the gap broke it: since is 9, not 0');
});

test('the box says what is wrong in Dan\'s terms, with History\'s capture as its own line', () => {
  const words = box.problemsOf(red(['no good run for 52 min (limit 45 min)', 'alarm latched since 2026-11-24T07:30:00Z: x',
    'verify 20261129T1045Z-verify failed: B: quick_check', 'Library: no daily set for 30 h (limit 26 h)', 'group F has no good copy']));
  assert.match(words[0], /^No good backup run since .+ \(52 min \(limit 45 min\)\)$/);
  assert.match(words[1], /alarm is latched.*oc\.sh backup ack/);
  assert.match(words[2], /^The weekly verify failed/);
  assert.match(words[3], /^The Library copy: no daily set/);
  assert.equal(words[4], 'group F has no good copy');
  const history = box.problemsOf({ ok: true, backup: { ok: true, state: 'ok', problems: [] },
    history: { ok: true, captureState: 'stale', captureAgeMinutes: 61.4 } });
  assert.deepEqual(history, ["History's 15-minute capture is stale (last 61 min ago): oc.sh history status"]);
  assert.deepEqual(box.problemsOf(green()), []);
});

// ---- the mount, on a desktop-shaped and a phone-shaped page

function element(tag) {
  const node = { tagName: tag, attributes: {}, children: [], hidden: false, textContent: '', className: '', parent: null,
    setAttribute(k, v) { this.attributes[k] = String(v); }, getAttribute(k) { return this.attributes[k] ?? null; },
    append(...kids) { for (const k of kids) { k.parent = this; this.children.push(k); } },
    replaceChildren(...kids) { this.children = []; this.append(...kids); },
    after(other) { const list = this.parent.children; other.parent = this.parent; list.splice(list.indexOf(this) + 1, 0, other); },
    get text() { return [this.textContent, ...this.children.map(c => c.text)].join(' ').trim(); } };
  return node;
}

function page(shape) {
  const header = element('header');
  header.setAttribute('id', shape === 'phone' ? 'm-top' : 'top');
  const claude = element('div');
  claude.setAttribute('data-claude-login-header', '');
  header.append(claude);
  const all = () => { const out = []; const walk = n => { out.push(n); n.children.forEach(walk); }; walk(header); return out; };
  const doc = { createElement: element,
    querySelector(selector) { const key = selector.slice(1, -1); return all().find(n => key in n.attributes) || null; } };
  return { doc, header };
}

async function drive(shape) {
  const { doc, header } = page(shape);
  let clock = 0, readings = [], timers = [];
  const mounted = box.mount(doc, { fetchJson: async () => { const next = readings.shift(); if (next instanceof Error) throw next; return next; },
    now: () => clock, every: () => 0, later: (fn, ms) => timers.push([clock + ms, fn]), cancel: () => {} });
  assert.equal(header.children[1], mounted.box, 'the box sits right after the Claude header, in the same header');
  assert.equal(mounted.box.className, 'claude-login-header backup-warning');
  const read = async (body, at) => { clock = at; readings.push(body); await mounted.poll(); };
  await new Promise(r => setTimeout(r, 0));
  await read(new Error('network down'), 0);
  assert.equal(mounted.box.hidden, true, 'a failed read shows nothing');
  for (let m = 1; m <= 5; m++) {
    await read(red(), m * MIN);
    assert.equal(mounted.box.hidden, m < 6, `minute ${m}`);
  }
  await read(red(), 6 * MIN);
  assert.equal(mounted.box.hidden, false);
  const row = mounted.box.children[0];
  assert.equal(row.className, 'claude-login-warning');
  assert.match(row.text, /WSL backup needs attention.*No good backup run.*oc\.sh backup status/);
  await read(green(), 7 * MIN);
  assert.equal(mounted.box.hidden, true, 'quiet as soon as the backup is fine');
  assert.equal(box.mount(doc, {}), null, 'one box per page');
}

test('desktop: none before five minutes, one after, none from a failed read', () => drive('desktop'));
test('phone /m: the same rule in the phone header', () => drive('phone'));
