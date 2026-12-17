// 💾 The backup warning (static/backup-warning.js), offline: stateless GRACE_MS on the native startedAt, a
// timestamp-less red at once, read errors as their own visible status-read error, and both pages' markup.
// No fetch, no real timer, no browser: a fake clock, fake readings and a small DOM double.
const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');

const box = require(path.join(__dirname, '../static/backup-warning.js'));
const MIN = 60 * 1000;
const startedAt = (ms) => ({ text: 'no good run for 52 min (limit 45 min)', startedAt: ms });
const red = (problems = [{ text: 'no good run for 52 min (limit 45 min)', startedAt: 0 }], extra = {}) => ({
  ok: true, backup: { ok: true, state: 'red', problems, lastSuccessAt: '2026-11-24T09:08:00Z', ...extra },
  history: { ok: true, capture_state: 'ok' } });
const timestampless = (problems = ['no good run for 52 min (limit 45 min)']) => red(problems);
const green = () => ({ ok: true, backup: { ok: true, state: 'ok', problems: [] }, history: { ok: true, capture_state: 'ok' } });
const failedBody = () => ({ ok: false, backup: { ok: false, error: 'oc.sh backup status --json gave no output (no exit: stopped)' } });

test('an owner-recorded startedAt waits five minutes; a timestamp-less red shows at once and a good reading clears it', () => {
  const start = 1792000000000;
  const one = red([startedAt(start)]);
  assert.deepEqual(box.shownProblems(one, start), [], 'nothing at the recorded start');
  assert.deepEqual(box.shownProblems(one, start + 5 * MIN - 1), [], 'not before five unbroken minutes');
  assert.equal(box.nextChange(one, start + 4 * MIN), start + 5 * MIN, 'the page repaints when the five minutes end');
  assert.equal(box.shownProblems(one, start + 5 * MIN).length, 1, 'shown at the five-minute mark');
  assert.deepEqual(box.visible(box.problemsOf(green()), start + 6 * MIN), []);

  const immediate = timestampless();
  const problems = box.problemsOf(immediate);
  assert.deepEqual(problems, [{ text: 'no good run for 52 min (limit 45 min)', startedAt: null }]);
  assert.deepEqual(box.shownProblems(immediate, 0), problems, 'a present problem with no recorded onset shows immediately');
  assert.equal(box.nextChange(immediate, 0), Infinity, 'no timer is needed for an entry already visible');
});

test('a future recorded start waits for its own five minutes; an absent or unreadable start is null', () => {
  const BASE = 1792000000000;
  const future = red([{ text: 'will be a problem', startedAt: BASE + 200 * MIN }]);
  assert.deepEqual(box.shownProblems(future, BASE + 100 * MIN), []);
  assert.equal(box.nextChange(future, BASE + 100 * MIN), BASE + 205 * MIN);
  const secondsEntry = { text: 'seconds', startedAt: BASE / 1000 }; // epoch seconds normalize to milliseconds
  assert.deepEqual(box.problemsOf(red([secondsEntry])), [{ text: 'seconds', startedAt: BASE }]);
  const isoEntry = { text: 'iso', startedAt: '2026-11-24T09:08:00Z' };
  assert.equal(box.problemsOf(red([isoEntry]))[0].startedAt, Date.parse('2026-11-24T09:08:00Z'));
  for (const bad of [null, undefined, '', 'not-a-date', 0, -5, NaN]) {
    assert.equal(box.problemsOf(red([{ text: 'x', startedAt: bad }]))[0].startedAt, null, String(bad));
  }
});

test('a failed read is its own status-read error, never a backup verdict; red with no entries still names a problem', () => {
  const error = new Error('network down');
  assert.equal(box.readError(null, error), 'network down');
  assert.equal(box.readError(null, null), 'the pane answered no reading');
  assert.equal(box.readError({ ok: false, error: 'server down' }, null), 'server down');
  assert.equal(box.readError({ ok: false }, null), 'the status read did not answer ok');
  assert.equal(box.readError({ ok: true, backup: { ok: false, error: 'backup unavailable' } }, null), 'backup unavailable');
  assert.equal(box.readError({ ok: true, history: { ok: false, error: 'history unavailable' } }, null), 'history unavailable');
  assert.equal(box.readError(green(), null), null);
  assert.deepEqual(box.problemsOf({ ok: true, backup: { ok: true, state: 'red', problems: [] }, history: { ok: true, capture_state: 'ok' } }),
    [{ text: 'The backup reports a problem', startedAt: null }]);
});

test('the reading says what is wrong in Dan\'s terms; History\'s capture warns, while never stays quiet', () => {
  const BASE = 1792000000000;
  const problems = box.problemsOf(red([
    { text: 'no good run for 52 min (limit 45 min)', startedAt: BASE },
    { text: 'alarm latched since 2026-11-24T07:30:00Z: x', startedAt: BASE },
    { text: 'verify 20261129T1045Z-verify failed: B: quick_check', startedAt: BASE },
    { text: 'Library: no daily set for 30 h (limit 26 h)', startedAt: BASE },
    { text: '', startedAt: BASE },
  ]));
  assert.equal(problems.length, 4, 'blank entries are dropped');
  assert.equal(problems[0].text, 'no good run for 52 min (limit 45 min)');
  assert.equal(problems[3].text, 'Library: no daily set for 30 h (limit 26 h)');
  assert.equal(problems[0].startedAt, BASE);
  const history = box.problemsOf({ ok: true, backup: { ok: true, state: 'ok', problems: [] },
    history: { ok: true, capture_state: 'stale', startedAt: BASE } });
  assert.deepEqual(history, [{ text: "History's 15-minute capture is stale: oc.sh history status", startedAt: BASE }]);
  const failed = box.problemsOf({ ok: true, backup: { ok: true, state: 'ok', problems: [] },
    history: { ok: true, capture_state: 'failed' } });
  assert.deepEqual(failed, [{ text: "History's 15-minute capture is failed: oc.sh history status", startedAt: null }]);
  for (const capture of ['ok', 'never']) {
    assert.deepEqual(box.problemsOf({ ok: true, backup: { ok: true, state: 'ok', problems: [] },
      history: { ok: true, capture_state: capture } }), [], capture + ' stays quiet');
  }
  // A degraded or ok verdict never raises a problem, whatever unaccounted count it carries.
  const degraded = (extra = {}) => ({ ok: true, backup: { ok: true, state: 'degraded', problems: [], notices: [{ code: 'degraded_capture', group: 'A' }], unaccountedCount: 3, ...extra },
    history: { ok: true, capture_state: 'ok' } });
  assert.deepEqual(box.problemsOf(degraded()), []);
  assert.deepEqual(box.problemsOf(degraded({ state: 'ok', unaccountedCount: 12 })), []);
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
  const doc = { createElement: element, hidden: false, documentElement: { clientWidth: 1280, clientHeight: 800 },
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of listeners.get(event.type) || []) fn(event); },
    querySelector(selector) {
      if (selector.startsWith('#')) { const id = selector.slice(1); return all().find(n => n.id === id) || null; }
      const key = selector.slice(1, -1); return all().find(n => key in n.attributes) || null;
    } };
  return { doc, header, toggles, claude, outside };
}

const NOW = 1792000000000;

async function driveDesktop() {
  const { doc, header, toggles, outside } = page('desktop');
  let clock = NOW, readings = [], timers = [];
  const mounted = box.mount(doc, { fetchJson: async () => { const next = readings.shift(); if (next instanceof Error) throw next; return next; },
    now: () => clock, every: () => 0, later: (fn, ms) => { timers.push([clock + ms, fn]); return timers.length; }, cancel: () => {} });
  assert.equal(header.children[0], toggles);
  assert.equal(header.children[1], mounted.box, 'desktop item sits right after #pane-toggles in the title bar');
  assert.equal(mounted.box.className, 'backup-warning backup-warning-bar');
  assert.equal(mounted.panel.hidden, true, 'overlay starts closed');
  const read = async (body, at) => { clock = at; readings.push(body); await mounted.poll(); };
  await new Promise(r => setTimeout(r, 0));
  // A failed read shows its own distinct status-read error at once, never as a backup verdict.
  await read(new Error('network down'), NOW);
  assert.equal(mounted.box.hidden, false);
  let row = mounted.panel.children[0];
  assert.equal(row.getAttribute('data-login-mode'), 'backup-read-error');
  assert.equal(row.getAttribute('data-read-error'), 'true');
  assert.match(row.text, /Backup status could not be read[\s\S]*network down/);
  // A body answering not-ok in a part is also a read error, distinct from a red backup.
  await read({ ok: true, backup: { ok: false, error: 'backup status read failed' } }, NOW + 1000);
  row = mounted.panel.children[0];
  assert.equal(row.getAttribute('data-login-mode'), 'backup-read-error');
  assert.match(row.text, /Backup status could not be read[\s\S]*backup status read failed/);
  // A timestamp-less red shows immediately.
  const fiveProblems = [{ text: 'p1' }, { text: 'p2' }, { text: 'p3' }, { text: 'no good run for 52 min (limit 45 min)' }, { text: 'p5' }];
  await read(red(fiveProblems), NOW + 2000);
  assert.equal(mounted.box.hidden, false);
  assert.equal(mounted.trigger.textContent, '💾 Backup needs attention ▾');
  assert.equal(mounted.trigger.getAttribute('aria-expanded'), 'false');
  assert.equal(mounted.panel.hidden, true, 'starts collapsed to one compact title-bar button');
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  assert.equal(mounted.panel.hidden, false);
  assert.equal(mounted.trigger.getAttribute('aria-expanded'), 'true');
  assert.equal(mounted.trigger.textContent, '💾 Backup needs attention ▴');
  row = mounted.panel.children[0];
  assert.equal(row.className, 'claude-login-warning');
  assert.equal(row.getAttribute('data-login-mode'), 'backup');
  assert.match(row.text, /WSL backup needs attention.*no good run for 52 min.*and 1 more.*oc\.sh backup status/);
  doc.dispatchEvent({ type: 'pointerdown', target: row });
  assert.equal(mounted.panel.hidden, false, 'clicking inside the overlay does not close it');
  await read(red([{ text: 'only one problem' }]), NOW + 3000);
  assert.equal(mounted.panel.hidden, false, 'poll update preserves open state');
  assert.match(mounted.panel.text, /only one problem/);
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  assert.equal(mounted.panel.hidden, true);
  assert.equal(mounted.trigger.getAttribute('aria-expanded'), 'false');
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  assert.equal(mounted.panel.hidden, false);
  doc.dispatchEvent({ type: 'pointerdown', target: outside });
  assert.equal(mounted.panel.hidden, true, 'clicking away closes the overlay');
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  mounted.trigger.focused = false;
  doc.dispatchEvent({ type: 'keydown', key: 'Escape' });
  assert.equal(mounted.panel.hidden, true, 'Escape closes the overlay');
  assert.equal(mounted.trigger.focused, true, 'Escape returns focus to trigger');
  // A green reading closes the panel and hides the title-bar item.
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger });
  assert.equal(mounted.panel.hidden, false);
  await read(green(), NOW + 4000);
  assert.equal(mounted.panel.hidden, true);
  assert.equal(mounted.box.hidden, true, 'quiet as soon as the backup is fine');
  assert.equal(box.mount(doc, {}), null, 'one box per page');
}

async function driveDesktopGrace() {
  const { doc } = page('desktop');
  let clock = NOW, timers = [], readings = [];
  const mounted = box.mount(doc, { fetchJson: async () => readings.shift(),
    now: () => clock, every: () => 0, later: (fn, ms) => { timers.push([clock + ms, fn]); return timers.length; }, cancel: () => {} });
  const read = async (body, at) => { clock = at; readings.push(body); await mounted.poll(); };
  await new Promise(r => setTimeout(r, 0));
  const firing = [];
  // A red with a recorded start one minute ago stays hidden, and schedules the repaint for its five-minute mark.
  await read(red([startedAt(clock - MIN)]), clock);
  assert.equal(mounted.box.hidden, true, 'a problem recorded one minute ago waits');
  assert.equal(timers.length, 1);
  assert.equal(timers[0][0], NOW - MIN + 5 * MIN);
  firing.push(...timers.splice(0));
  // Move to the five-minute mark and fire the scheduled repaint: it shows without a fresh network read.
  clock = firing[0][0];
  firing.shift()[1]();
  assert.equal(mounted.box.hidden, false, 'the scheduled repaint shows the five-minute-old problem');
  assert.match(mounted.panel.children[0].text, /no good run for 52 min/);
  // A red's subsequent poll with the same reading keeps it shown.
  await read(red([startedAt(NOW - MIN)]), clock);
  assert.equal(mounted.box.hidden, false);
  // capture 'never' stays quiet even when the backup is red-free.
  await read({ ok: true, backup: { ok: true, state: 'ok', problems: [] }, history: { ok: true, capture_state: 'never' } }, clock);
  assert.equal(mounted.box.hidden, true);
  // capture 'failed' warns, with its own startedAt grace.
  await read({ ok: true, backup: { ok: true, state: 'ok', problems: [] }, history: { ok: true, capture_state: 'failed', startedAt: clock - MIN } }, clock);
  assert.equal(mounted.box.hidden, true, 'History capture failure waits its own recorded five minutes');
  clock += 4 * MIN;
  const pending = timers.splice(0);
  for (const [, fn] of pending) fn();
  assert.equal(mounted.box.hidden, false);
  assert.match(mounted.panel.children[0].text, /History's 15-minute capture is failed: oc\.sh history status/);
}

async function drivePhone() {
  const { doc, header } = page('phone');
  let clock = NOW, readings = [], timers = [];
  const mounted = box.mount(doc, { fetchJson: async () => { const next = readings.shift(); if (next instanceof Error) throw next; return next; },
    now: () => clock, every: () => 0, later: (fn, ms) => { timers.push([clock + ms, fn]); return timers.length; }, cancel: () => {} });
  assert.equal(header.children[1], mounted.box, 'the phone box sits right after the Claude header, in the same header');
  assert.equal(mounted.box.className, 'claude-login-header backup-warning');
  const read = async (body, at) => { clock = at; readings.push(body); await mounted.poll(); };
  await new Promise(r => setTimeout(r, 0));
  await read(new Error('network down'), NOW);
  assert.equal(mounted.box.hidden, false, 'a failed read shows its own status-read error on the phone too');
  assert.equal(mounted.box.children[0].getAttribute('data-login-mode'), 'backup-read-error');
  await read(red(), NOW + 1000);
  assert.equal(mounted.box.hidden, false);
  const row = mounted.box.children[0];
  assert.equal(row.className, 'claude-login-warning');
  assert.match(row.text, /WSL backup needs attention.*no good run for 52 min.*oc\.sh backup status/);
  await read(green(), NOW + 2000);
  assert.equal(mounted.box.hidden, true, 'quiet as soon as the backup is fine');
  assert.equal(box.mount(doc, {}), null, 'one box per page');
}

test('desktop: compact title-bar item right of #pane-toggles, expandable overlay, stateless real-start rule', driveDesktop);
test('desktop: a recorded start waits its five minutes and the scheduled repaint shows it; capture never stays quiet', driveDesktopGrace);
test('phone /m: full amber box under the phone header, read error and immediate timestamp-less red', drivePhone);
