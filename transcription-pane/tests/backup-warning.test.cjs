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

test('degraded and unaccounted keep the emergency box quiet', () => {
  const degraded = (extra = {}) => ({ ok: true, backup: {
    ok: true, state: 'degraded', problems: [], notices: [{ code: 'degraded_capture', group: 'A' }],
    unaccountedCount: 3, lastSuccessAt: '2026-11-24T09:58:00Z', ...extra },
  history: { ok: true, captureState: 'ok' } });
  assert.deepEqual(box.problemsOf(degraded()), [], 'a degraded verdict is not a problem to show');
  assert.deepEqual(box.problemsOf(degraded({ state: 'ok', unaccountedCount: 12 })), [],
    'unaccounted_count on an ok verdict is not a problem either');
  const watch = box.createWatch();
  for (let m = 0; m <= 30; m++) {
    watch.observe(degraded(), m * MIN);
    assert.deepEqual(watch.visible(m * MIN), [], `minute ${m}`);
  }
  watch.observe(degraded({ state: 'ok', unaccountedCount: 12 }), 31 * MIN);
  assert.deepEqual(watch.visible(31 * MIN), []);
});

// ---- the mount, on a desktop-shaped and a phone-shaped page

function element(tag) {
  const listeners = new Map();
  const node = { tagName: tag, id: '', attributes: {}, children: [], hidden: false, textContent: '', className: '',
    title: '', style: {}, parent: null, focused: false,
    setAttribute(k, v) { const s = String(v); this.attributes[k] = s; if (k === 'id') this.id = s; },
    getAttribute(k) { return k === 'id' ? (this.id || this.attributes[k] || null) : (this.attributes[k] ?? null); },
    append(...kids) { for (const k of kids) { k.parent = this; this.children.push(k); } },
    replaceChildren(...kids) { this.children = []; this.append(...kids); },
    after(other) { const list = this.parent.children; other.parent = this.parent; list.splice(list.indexOf(this) + 1, 0, other); },
    contains(target) { if (target === this) return true; return this.children.some(c => c.contains(target)); },
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of listeners.get(event.type) || []) fn(event); },
    focus() { this.focused = true; },
    get text() { return [this.textContent, ...this.children.map(c => c.text)].join(' ').trim(); } };
  return node;
}

function page(shape) {
  const listeners = new Map();
  const header = element('header');
  header.setAttribute('id', shape === 'phone' ? 'm-top' : 'top');
  let toggles = null;
  if (shape === 'desktop') {
    toggles = element('span');
    toggles.setAttribute('id', 'pane-toggles');
    header.append(toggles);
  }
  const claude = element('div');
  claude.setAttribute('data-claude-login-header', '');
  header.append(claude);
  const outside = element('main');
  const all = () => { const out = []; const walk = n => { out.push(n); n.children.forEach(walk); }; walk(header); return out; };
  const doc = { createElement: element,
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of listeners.get(event.type) || []) fn(event); },
    querySelector(selector) {
      if (selector.startsWith('#')) { const id = selector.slice(1); return all().find(n => n.id === id) || null; }
      const key = selector.slice(1, -1); return all().find(n => key in n.attributes) || null;
    } };
  return { doc, header, toggles, claude, outside };
}

async function driveDesktop() {
  const { doc, header, toggles, outside } = page('desktop');
  let clock = 0, readings = [], timers = [];
  const mounted = box.mount(doc, { fetchJson: async () => { const next = readings.shift(); if (next instanceof Error) throw next; return next; },
    now: () => clock, every: () => 0, later: (fn, ms) => timers.push([clock + ms, fn]), cancel: () => {} });
  assert.equal(header.children[0], toggles);
  assert.equal(header.children[1], mounted.box, 'desktop item sits right after #pane-toggles in the title bar');
  assert.equal(mounted.box.className, 'backup-warning backup-warning-bar');
  assert.equal(mounted.panel.hidden, true, 'overlay starts closed');
  const read = async (body, at) => { clock = at; readings.push(body); await mounted.poll(); };
  await new Promise(r => setTimeout(r, 0));
  await read(new Error('network down'), 0);
  assert.equal(mounted.box.hidden, true, 'a failed read shows nothing');
  const fiveProblems = ['p1', 'p2', 'p3', 'no good run for 52 min (limit 45 min)', 'p5'];
  for (let m = 1; m <= 5; m++) {
    await read(red(fiveProblems), m * MIN);
    assert.equal(mounted.box.hidden, m < 6, `minute ${m}`);
  }
  await read(red(fiveProblems), 6 * MIN);
  assert.equal(mounted.box.hidden, false);
  assert.equal(mounted.trigger.textContent, '💾 Backup needs attention ▾');
  assert.equal(mounted.trigger.getAttribute('aria-expanded'), 'false');
  assert.equal(mounted.panel.hidden, true, 'starts collapsed to one compact title-bar button');
  // Click trigger opens the amber overlay with all details, "and 1 more", and oc.sh backup status.
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  assert.equal(mounted.panel.hidden, false);
  assert.equal(mounted.trigger.getAttribute('aria-expanded'), 'true');
  assert.equal(mounted.trigger.textContent, '💾 Backup needs attention ▴');
  const row = mounted.panel.children[0];
  assert.equal(row.className, 'claude-login-warning');
  assert.match(row.text, /WSL backup needs attention.*No good backup run.*and 1 more.*oc\.sh backup status/);
  // Clicking inside the panel keeps it open; a live red refresh while open keeps it open and updates text.
  doc.dispatchEvent({ type: 'pointerdown', target: row });
  assert.equal(mounted.panel.hidden, false, 'clicking inside the overlay does not close it');
  await read(red(['only one problem']), 6.5 * MIN);
  assert.equal(mounted.panel.hidden, false, 'poll update preserves open state');
  assert.match(mounted.panel.text, /only one problem/);
  // Clicking trigger again closes it.
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  assert.equal(mounted.panel.hidden, true);
  assert.equal(mounted.trigger.getAttribute('aria-expanded'), 'false');
  assert.equal(mounted.trigger.textContent, '💾 Backup needs attention ▾');
  // Reopen, then click away closes it.
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  assert.equal(mounted.panel.hidden, false);
  doc.dispatchEvent({ type: 'pointerdown', target: outside });
  assert.equal(mounted.panel.hidden, true, 'clicking away closes the overlay');
  // Reopen, then Escape closes it and restores focus to trigger.
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  mounted.trigger.focused = false;
  doc.dispatchEvent({ type: 'keydown', key: 'Escape' });
  assert.equal(mounted.panel.hidden, true, 'Escape closes the overlay');
  assert.equal(mounted.trigger.focused, true, 'Escape returns focus to trigger');
  // Reopen, then a green reading closes the panel and hides the title-bar item.
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  assert.equal(mounted.panel.hidden, false);
  await read(green(), 7 * MIN);
  assert.equal(mounted.panel.hidden, true);
  assert.equal(mounted.box.hidden, true, 'quiet as soon as the backup is fine');
  assert.equal(box.mount(doc, {}), null, 'one box per page');
}

async function drivePhone() {
  const { doc, header } = page('phone');
  let clock = 0, readings = [], timers = [];
  const mounted = box.mount(doc, { fetchJson: async () => { const next = readings.shift(); if (next instanceof Error) throw next; return next; },
    now: () => clock, every: () => 0, later: (fn, ms) => timers.push([clock + ms, fn]), cancel: () => {} });
  assert.equal(header.children[1], mounted.box, 'the phone box sits right after the Claude header, in the same header');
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

test('desktop: compact title-bar item right of #pane-toggles, expandable overlay, five-minute rule', driveDesktop);
test('phone /m: unchanged full amber box under the phone header', drivePhone);
