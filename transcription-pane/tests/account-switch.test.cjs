// The Claude account control, offline: a VM/DOM double of the actual static/account-switch.js.
// No fetch, no credentials, no real timer, no browser.
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/account-switch.js'), 'utf8');
const renewalFile = path.join(__dirname, '../static/claude-renewal.js');
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

test('default-only Use is independent of a pending restart and lost replies never repost', async () => {
  const page=boot({body:accounts({operation:operation('waiting')}), routes:[
    {status:200,body:accounts({operation:operation('waiting')})},
    {status:200,body:{operation:operation('waiting')}},
    new Error('lost response'), {status:200,body:accounts({selected:'work',operation:operation('waiting')})}
  ]});
  await tick();
  const control=page.api.get(page.ui.root);
  await control.use('work');
  const posts=page.requests.filter(r=>r.method==='POST');
  assert.equal(posts.length,1);
  assert.equal(posts[0].url,'/api/claude/account-default');
  assert.deepEqual(posts[0].body,{schemaVersion:1,backend:'claude',account:'work'});
  assert.equal(page.ui.current.textContent,'Work');
  assert.equal(control.state.pendingId,'op-1');
});

test('a historical successful switch never overrides the current selected label', async () => {
  const app = boot({ body: accounts({ selected: 'personal', operation: operation('active', 'work') }) });
  await tick();
  assert.equal(app.ui.current.textContent, 'Personal');
  assert.match(app.ui.status.textContent, /work active/i); // historical outcome, never today's selection ring
  assert.equal(app.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(app.ui.work.getAttribute('data-active'), 'false');
});

test('a late pre-choice status cannot undo the new default ring', async () => {
  let oldReply;
  const page=boot({routes:[{status:200,body:accounts()},
    () => new Promise(resolve => { oldReply=resolve; }),
    {status:200,body:{action:'default_only',changed:true}},
    {status:200,body:accounts({selected:'work',epoch:5})}]});
  await tick();
  const control=page.api.get(page.ui.root), older=control.refresh(false);
  await tick();
  await control.use('work');
  assert.equal(page.ui.current.textContent,'Work');
  oldReply({status:200,body:accounts({selected:'personal',epoch:4})});
  await older;
  assert.equal(page.ui.current.textContent,'Work');
  assert.equal(page.requests.filter(r=>r.method==='POST').length,1);
});

function element(attrs = {}) {
  const styles = new Map();
  return {
    attrs: { ...attrs }, textContent: '', title: '', disabled: false, hidden: false, listeners: {}, children: [], className: '',
    style: { setProperty(name, value) { styles.set(name, String(value)); }, getPropertyValue(name) { return styles.get(name) ?? ''; } },
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; delete this[name]; },
    addEventListener(name, handler) { this.listeners[name] = handler; },
    append(...nodes) { this.children.push(...nodes); },
    insertBefore(node, before) { const at=this.children.indexOf(before); this.children.splice(at < 0 ? this.children.length : at,0,node); node.parentNode=this; },
    replaceChildren(...nodes) { this.children = nodes; },
    get outerHTML() { return this.className + this.textContent + this.children.map(n=>n.outerHTML).join(''); },
    classList: { values: new Set(), toggle(name, on) { if(on)this.values.add(name);else this.values.delete(name); }, contains(name) { return this.values.has(name); } },
  };
}

function panel() {
  const current = element();
  const identity = element();
  const status = element();
  const personal = element({ 'data-account': 'personal' });
  const work = element({ 'data-account': 'work' });
  const buttons = [personal, work];
  const buttonRow = element();
  personal.parentNode = buttonRow;
  work.parentNode = buttonRow;
  buttonRow.appendChild = function (node) { this.children.push(node); buttons.push(node); };
  const viewing = element(), switchButton = element(), cancel = element(), quotas = element(), quotaStatus = element(), refresh = element();
  const renewalControls = element();
  const neonRowsHost = element();
  const neon = {
    attrs: {},
    querySelector(selector) { return selector === '[data-neon-rows]' ? neonRowsHost : null; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
  };
  switchButton.parentNode = buttonRow;
  const parts = {
    '[data-account-current]': current,
    '[data-account-identity]': identity,
    '[data-account-status]': status,
    '[data-account-viewing]': viewing,
    '[data-account-switch]': switchButton,
    '[data-account-cancel]': cancel,
    '[data-account-quotas]': quotas,
    '[data-account-quota-status]': quotaStatus,
    '[data-account-refresh]': refresh,
    '[data-account-renewal-controls]': renewalControls,
  };
  const root = {
    attrs: {},
    querySelector(selector) { return parts[selector] || null; },
    querySelectorAll(selector) { return selector === 'button[data-account]' ? buttons : []; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
  return { root, current, identity, status, personal, work, buttons, buttonRow, viewing, switchButton, cancel, quotas, quotaStatus,
    refresh, renewalControls, header: element(), neon, neonRows: neonRowsHost };
}

function accounts({ selected = 'personal', epoch = 4, available = true, installed = true, operation = null, error = null,
  third = false } = {}) {
  const rows = [
    { label: 'personal', enrolled: true, identity: { email: 'personal@example.test', plan: 'max' }, active: selected === 'personal' },
    { label: 'work', enrolled: true, identity: { email: 'work@example.test', plan: 'max' }, active: selected === 'work' },
  ];
  if (third) rows.push({ label: 'third', enrolled: true, identity: { email: 'third@example.test', plan: 'max' }, active: selected === 'third' });
  return {
    schemaVersion: 1, backend: 'claude-accounts', status: available ? 'ready' : 'unavailable',
    installed, available, labels: third ? ['personal', 'work', 'third'] : ['personal', 'work'],
    selected: available ? { label: selected, epoch, identity: { email: selected + '@example.test', plan: 'max' } } : null,
    accounts: rows,
    operation, error,
  };
}

function operation(phase, account = 'work', detail = '') {
  return { id: 'op-1', account, fromAccount: 'personal', phase, detail,
    startedAt: 1, updatedAt: 2, finishedAt: phase === 'active' ? 3 : null, durationSeconds: 2, canCancel: phase === 'waiting' };
}

function quota(label, percent = label === 'work' ? 12 : 76) {
  return { schemaVersion: 1, backend: 'usage', now: Date.now()/1000, ageSeconds: 120, refreshing: false,
    claude: { ok:true, account:{label}, windows:[{kind:'weekly_all',label:'weekly',percent,resets_at:Date.now()/1000+7200},
      {kind:'weekly_scoped',label:'Fable weekly',percent:56,resets_at:Date.now()/1000+172800}] } };
}

const meterNow = 1800000000;
function annualQuota() {
  const wire = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures/claude-annual-meter.json'), 'utf8'));
  return { schemaVersion: 1, backend: 'usage', now: meterNow, ageSeconds: wire.claude.age_seconds, claude: wire.claude };
}

function quotaLimited(label) {
  const now = Date.now()/1000;
  return { schemaVersion: 1, backend: 'usage', now, ageSeconds: 700, refreshing: false, retryAt: now + 600,
    claude: { ok:false, stale:true, rate_limited:true, retry_at: now + 600, observed_at: now - 700,
      note:'Claude quota refresh is waiting for the provider\'s retry time; last reading kept.',
      error:'usage endpoint: HTTP 429', account:{label},
      windows:[{kind:'weekly_all',label:'weekly',percent:88,resets_at:now+3600},{kind:'weekly_scoped',label:'Fable weekly',percent:12,resets_at:now+86400}] } };
}

function quotaNoGood(label) {
  const now = Date.now()/1000;
  return { schemaVersion: 1, backend: 'usage', now, ageSeconds: null, refreshing: false, retryAt: now + 600,
    claude: { ok:false, stale:false, rate_limited:true, retry_at: now + 600,
      note:'Claude quota refresh is waiting for the provider\'s retry time. No reading yet.',
      error:'usage endpoint: HTTP 429', account:{label} } };
}

test('Neon room-left rows are read-only and come from an already-fetched usage response', async () => {
  const now = 1800000000;
  const neon = { accounts: [
    { id: 'neon:personal', provider: 'neon', ok: true, status: 'ok', stale: false, source: 'agy usage --json',
      observed_at: now - 900, age_seconds: 900, error: null,
      account: { label: 'personal', identity: 'personal@example.test', active: true, binding: 'operator label', plan: 'Ultra $200 (assumed)' },
      windows: [{ id: 'weekly', label: 'weekly', kind: 'weekly', unit: 'usd', used: 12, limit: 20, remaining: 8,
        percent_used: 40, resets_at: now + 7200, reset_semantics: 'timestamp', scope: 'product', model: null },
        { id: '5h', label: '5h', kind: 'rolling_5h', unit: 'percent', used: null, limit: 100, remaining: null,
          percent_used: null, resets_at: now - 600, reset_semantics: 'timestamp', scope: 'account', model: null }],
      provider_data: { measurement: 'native', observation_state: 'current', expired_windows: ['5h'],
        observed_windows: [{ id: 'weekly', label: 'weekly', kind: 'weekly', unit: 'usd', used: 12, limit: 20,
          remaining: 8, percent_used: 40, resets_at: now + 7200, reset_semantics: 'timestamp', scope: 'product', model: null },
          { id: '5h', label: '5h', kind: 'rolling_5h', unit: 'percent', used: 20, limit: 100, remaining: 80,
            percent_used: 20, resets_at: now - 600, reset_semantics: 'timestamp', scope: 'account', model: null }],
        next_read_at: now + 2700, manual_reading: null, reset_sources: { weekly: 'native quota read' },
        attribution: { kind: 'operator_declared', label: 'personal', declared_at: now - 86400, identity: null } } },
    { id: 'neon:host', provider: 'neon', ok: true, status: 'ok', stale: false, source: 'local usage estimate',
      observed_at: now - 3600, age_seconds: 3600, error: null,
      account: { label: 'host', identity: null, active: null, binding: 'Account identity unknown', plan: 'Ultra $200 (assumed)' },
      windows: [{ id: 'five_hour', label: 'five_hour (estimated)', kind: 'rolling_5h', unit: 'usd', used: 9, limit: 20,
        remaining: 11, percent_used: 45, resets_at: now + 1800, reset_semantics: 'timestamp', scope: 'product', model: null }],
      provider_data: { measurement: 'pooled_estimate', observation_state: 'pooled', expired_windows: [],
        next_read_at: now + 2700, manual_reading: null, reset_sources: { five_hour: 'Google hand reading' } } },
    { id: 'neon:work', provider: 'neon', ok: false, status: 'stale', stale: true, source: 'agy usage --json',
      observed_at: now - 7200, age_seconds: 7200, error: null,
      account: { label: 'work', identity: null, active: null, binding: 'operator label', plan: null },
      windows: [{ id: 'weekly', label: 'weekly', kind: 'weekly', unit: 'percent', used: null, limit: 100,
        remaining: null, percent_used: null, resets_at: now + 3600, reset_semantics: 'timestamp', scope: 'account', model: null }],
      provider_data: { measurement: 'native', observation_state: 'historical', expired_windows: [],
        observed_windows: [{ id: 'weekly', label: 'weekly', kind: 'weekly', unit: 'percent', used: 55, limit: 100,
          remaining: 45, percent_used: 55, resets_at: now + 3600, reset_semantics: 'timestamp', scope: 'account', model: null }],
        next_read_at: null, manual_reading: null, reset_sources: null } },
  ], generated_at: now - 60, refreshing: false, error: null, next_read_at: now + 2700 };
  const page = boot({ quotaRoute: (label) => ({ status: 200, body: { ...quota(label), neon } }) });
  let text = '';
  for (let i = 0; i < 30 && !/60% left/.test(text); i++) {
    await tick();
    text = page.ui.neonRows.children.map(node => node.outerHTML).join('|');
  }
  assert.match(text, /60% left/);
  assert.match(text, /80% left at last observation/);
  assert.match(text, /reset passed/);
  assert.match(text, /45% left at last observation/);
  assert.match(text, /historical/);
  assert.match(text, /current room unknown/);
  assert.match(text, /native last reading/);
  assert.match(text, /pooled estimated equivalent room/);
  assert.match(text, /not cash and not a named account/);
  assert.match(text, /room unknown/);
  assert.match(text, /operator-declared as personal/);
  assert.match(text, /not native identity verification/);
  assert.match(text, /operator-declared active login/);
  assert.match(text, /agy acp --login/);
  assert.match(text, /subscriptions use neon:LABEL --mode record/);
  assert.match(text, /Next native Neon read/);
  const before = page.requests.length, posts = page.requests.filter(request => request.method !== 'GET').length;
  page.api.get(page.ui.root).paintQuota();
  await tick();
  assert.equal(page.requests.length, before, 'Neon paint adds no request');
  assert.equal(posts, 0, 'Neon offers no switch or write');
  assert.equal(page.ui.neon.attrs['data-stale'], 'false');
  const missing = page.api.neonRows(undefined, now).map(node => node.outerHTML).join('|');
  assert.match(missing, /unknown/, 'an old server or missing block stays visibly unknown');
  const made = page.api.neonRows(neon, now);
  assert.equal(made.some(node => /button/i.test(String(node.className))), false, 'the builder creates no controls');
});

function boot({ routes, storage = new Map(), body = accounts(), quotaRoute, statusRoute, renewalRoute, clock } = {}) {
  const ui = panel();
  const requests = [], events = [], timers = [];
  let nextTimer = 1;
  const replies = routes ? [...routes] : [];
  const document = {
    readyState: 'complete',
    querySelectorAll(selector) { return selector === '[data-oc-accounts]' ? [ui.root] : []; },
    querySelector(selector) {
      if (selector === '[data-neon-accounts]') return ui.neon;
      return renewalRoute && selector === '[data-claude-login-header]' ? ui.header : null;
    },
    createElement() { return element(); },
    addEventListener() {},
    dispatchEvent(event) { events.push(event); return true; },
  };
  const sessionStorage = {
    getItem: (key) => (storage.has(key) ? storage.get(key) : null),
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
  };
  const context = {
    window: { crypto: { randomUUID: renewalRoute ? randomUUID : () => 'op-1' }, addEventListener() {} },
    Date: clock ? class extends Date { static now() { return clock.now; } } : Date,
    document,
    sessionStorage,
    CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = init && init.detail; },
    fetch: async (url, options) => {
      const payload = options?.body ? JSON.parse(options.body) : null;
      const safeBody = payload && Object.fromEntries(Object.entries(payload).filter(([name]) => name !== 'code'));
      requests.push({ url, method: options?.method || 'GET', body: safeBody });
      if (url.startsWith('/api/usage')) {
        const label = new URL(url, 'http://fixture').searchParams.get('account');
        const reply = quotaRoute ? await quotaRoute(label, url) : {status:200,body:quota(label)};
        return {ok:reply.status===200,status:reply.status,json:async()=>reply.body};
      }
      const next = replies.shift();
      const answer = url === '/api/claude/account-renewal' && renewalRoute ? await renewalRoute(payload) :
        url.startsWith('/api/claude/accounts') && statusRoute ? await statusRoute() :
        await (typeof next === 'function' ? next(url, options) : next);
      if (answer instanceof Error) throw answer;
      const reply = answer || { status: 200, body: body };
      return { ok: reply.status >= 200 && reply.status < 300, status: reply.status, json: async () => reply.body };
    },
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.push({ id, fn, ms }); return id; },
    clearTimeout: (id) => {
      const index = timers.findIndex((entry) => entry && entry.id === id);
      if (index !== -1) timers[index] = null;
    },
  };
  vm.createContext(context);
  if (renewalRoute && fs.existsSync(renewalFile)) vm.runInContext(fs.readFileSync(renewalFile, 'utf8'), context);
  vm.runInContext(source, context);
  return { ui, requests, events, storage, timers, api: context.window.OCAccounts,
    // The control's 2 s switch poll only: the 60 s idle refresh never runs in these tests.
    fire: async (maxMs = 5000) => {
      const index = timers.findIndex((entry) => entry && entry.ms <= maxMs);
      const entry = index === -1 ? null : timers.splice(index, 1)[0];
      if (entry) await entry.fn();
      await tick();
    } };
}

const EARLY = Date.parse('2027-06-01T12:30:00Z');
const DAY = 24 * 60 * 60 * 1000;
const LEAD = 3 * DAY;
const RUNBOOK = 'https://workflowy.com/#/a1b2c3d4e5f6';
const AUTH_LINK = 'https://claude.com/cai/oauth/authorize?code=true&state=fixture';
const date = ms => new Date(ms).toISOString();
function healthReply(now, { selected = 'personal', early = EARLY, state = 'expiring', verified = true,
  age = 0, available = true, omitThird = false, annual = null, workAnnual = null } = {}) {
  const body = accounts({ third: !omitThird, selected, available });
  const login = (cutoff, phase, proof) => ({ window_start_at: date(cutoff), expires_at: date(cutoff + 3 * 86400000),
    state: phase, verified: proof, runbook_url: RUNBOOK });
  for (const row of body.accounts) {
    row.login = row.label === 'third' ? login(early, state, verified) : login(EARLY + 30 * 86400000, 'ready', true);
    row.annual_enrollment = row.label === 'third' ? annual : row.label === 'work' ? workAnnual : null;
  }
  return { status: 200, body: { ...body, now: now / 1000, login_observed_at: now / 1000 - age } };
}

const warningFor = (page, label, mode = 'monthly') =>
  page.ui.header.children[0]?.children.find(row => row.getAttribute('data-login-label') === label &&
    (row.getAttribute('data-login-mode') || 'monthly') === mode);

// claude-renewal.js GRACE_MS: a warning box shows only once its condition has held five minutes.
const GRACE = 5 * 60 * 1000;
const warningClock = page => {
  const pending = page.timers.filter(entry => entry?.fn.name === 'paintWarnings');
  assert.equal(pending.length, 1, 'one existing clock owns the next warning change');
  return pending[0];
};
async function afterGrace(page, clock) {
  const entry = warningClock(page);
  assert.equal(entry.ms, GRACE, 'the waiting box is due exactly five minutes after its condition began');
  clock.now += entry.ms;
  entry.fn();
  await tick();
}

test('login warning crosses the exact early cutoff minus three days and only newer named health can clear it', async () => {
  const clock = { now: EARLY - LEAD - 1 };
  let reply = healthReply(clock.now, { state: 'ready' }), hold;
  const page = boot({ clock, renewalRoute: () => { throw new Error('Unexpected renewal'); },
    statusRoute: () => typeof reply === 'function' ? reply() : reply });
  await tick();
  assert.equal(page.ui.header.hidden, true, 'the header mounts, but is quiet just before the threshold');
  assert.equal(warningFor(page, 'third'), undefined);
  clock.now += 1;
  await page.fire(1);
  assert.equal(warningFor(page, 'third'), undefined, 'the crossing waits five minutes before its box shows');
  await afterGrace(page, clock);
  assert.equal(warningFor(page, 'third')?.getAttribute('data-flashing'), 'true');
  assert.match(warningFor(page, 'third').outerHTML, /Claude third.*2027-06-01 12:30:00 UTC.*2027-06-04 12:30:00 UTC/);
  assert.equal(warningFor(page, 'third').children[1].children[1].href, RUNBOOK);
  assert.equal(page.requests.filter(row => row.url === '/api/claude/accounts').length, 1, 'clock crossing makes no read');

  const control = page.api.get(page.ui.root);
  const later = EARLY + 30 * 86400000;
  reply = () => new Promise(resolve => { hold = resolve; });
  const olderRequest = control.refresh(false);
  reply = healthReply(++clock.now, { selected: 'work' });
  await control.refresh(false);
  hold(healthReply(clock.now, { early: later, state: 'ready' }));
  await olderRequest;
  assert.equal(warningFor(page, 'third').getAttribute('data-flashing'), 'true');
  assert.equal(control.state.shown, 'work');

  for (const scenario of [
    { age: 120, early: later, state: 'ready' },
    { omitThird: true, selected: 'work' },
    { available: false },
    { early: later, state: 'ready', verified: false },
    { early: EARLY, state: 'ready' },
  ]) {
    reply = healthReply(++clock.now, scenario);
    await control.refresh(false);
    assert.equal(warningFor(page, 'third').getAttribute('data-flashing'), 'true');
  }
  reply = healthReply(++clock.now, { available: false });
  const reload = boot({ clock, body: reply.body, storage: page.storage, renewalRoute: () => {} });
  await tick();
  assert.equal(reload.ui.header.hidden, true, 'a reload that cannot read status starts its own five minutes');
  await afterGrace(reload, clock);
  assert.match(warningFor(reload, 'third').outerHTML, /unknown.*Last known.*2027-06-01/);
  assert.equal(warningFor(reload, 'third').getAttribute('data-flashing'), 'true');
  assert.equal(warningFor(reload, 'personal')?.getAttribute('data-flashing'), 'false');
  reply = healthReply(++clock.now, { early: later, state: 'ready' });
  await control.refresh(false);
  assert.equal(warningFor(page, 'third'), undefined);
  assert.equal(page.ui.header.hidden, true);
});

test('a status read that fails or answers late shows no box until the problem has held five minutes', async () => {
  const clock = { now: EARLY - 10 * DAY };
  let reply = healthReply(clock.now, { state: 'ready' });
  const page = boot({ clock, renewalRoute: () => { throw new Error('Unexpected renewal'); },
    statusRoute: () => typeof reply === 'function' ? reply() : reply });
  await tick();
  const control = page.api.get(page.ui.root);
  const labels = () => (page.ui.header.children[0]?.children || []).map(row => row.getAttribute('data-login-label'));
  async function read(next, ms = 60000) {
    clock.now += ms;
    reply = typeof next === 'function' ? next : healthReply(clock.now, next);
    await control.refresh(false);
  }
  assert.equal(page.ui.header.hidden, true);

  // A pane restart (the read itself fails), then a good read: nothing ever shows.
  await read(() => new Error('fixture: the pane is restarting'));
  assert.equal(page.ui.header.hidden, true, 'one failed read shows no box');
  assert.equal(warningClock(page).ms, GRACE);
  await read({ state: 'ready' });
  assert.equal(page.ui.header.hidden, true);

  // Unavailable or stale status for four minutes, then good: still nothing, and the wait starts again.
  for (const next of [{ available: false }, { age: 120, state: 'ready' }, { available: false }, { available: false }]) {
    await read(next);
    assert.equal(page.ui.header.hidden, true, 'under five minutes of unknown status shows nothing');
  }
  await read({ state: 'ready' });
  await read({ available: false });
  assert.equal(warningClock(page).ms, GRACE, 'a cleared condition begins its five minutes again');

  // Unknown for the whole five minutes: every label's box appears on the clock, without another read.
  await read({ available: false }, 4 * 60000);
  assert.equal(page.ui.header.hidden, true);
  const reads = page.requests.filter(row => row.url === '/api/claude/accounts').length;
  const due = warningClock(page);
  assert.equal(due.ms, 60000);
  clock.now += due.ms;
  due.fn();
  assert.deepEqual(labels(), ['personal', 'work', 'third']);
  assert.ok(page.ui.header.children[0].children.every(row => /sign-in health unknown/.test(row.outerHTML) &&
    row.getAttribute('data-flashing') === 'false'));
  assert.equal(page.requests.filter(row => row.url === '/api/claude/accounts').length, reads);
  await read({ state: 'ready' }, 1000);
  assert.equal(page.ui.header.hidden, true, 'a good read clears every box at once');
  assert.deepEqual(labels(), []);

  // A fresh reading of a signed-out login is certain: its box shows at once, and stays through a failed read.
  await read({ state: 'signed_out', verified: false });
  assert.deepEqual(labels(), ['third']);
  assert.match(warningFor(page, 'third').outerHTML, /Claude third · signed out/);
  await read({ available: false });
  assert.deepEqual(labels(), ['third'], 'the shown box stays; the other labels wait their five minutes');
  assert.match(warningFor(page, 'third').outerHTML, /sign-in health unknown.*Last known/);
});

test('annual warning grows on the existing clock and clears only for a newer named annual revision', async () => {
  const deadline = EARLY + DAY;
  const clock = { now: deadline - 14 * DAY - 1 };
  const enrollment = (end, digit) => ({ phase: 'stored', minted_at: date(end - 365 * DAY),
    deadline: date(end), warn_at: date(end - 14 * DAY), revision: digit.repeat(32) });
  const annual = enrollment(deadline, '1'), workAnnual = enrollment(deadline, '2');
  let reply = healthReply(clock.now, { state: 'ready', annual, workAnnual });
  const page = boot({ clock, statusRoute: () => typeof reply === 'function' ? reply() : reply,
    renewalRoute: () => { throw new Error('Unexpected renewal'); } });
  const named = (label = 'third') => warningFor(page, label, 'annual');
  await tick();
  assert.equal(page.ui.header.hidden, true);
  clock.now++;
  await page.fire(1);
  assert.equal(named(), undefined, 'the fourteen-day crossing waits five minutes before its box shows');
  await afterGrace(page, clock);
  assert.equal(named()?.getAttribute('data-flashing'), 'false', 'annual glow starts fourteen days early without flashing');
  assert.match(named().outerHTML, /Claude third.*renew annual token.*Estimated deadline 2027-06-02 12:30:00 UTC/);
  assert.equal(named('work')?.getAttribute('data-flashing'), 'false');
  assert.equal(warningFor(page, 'third'), undefined, 'an early annual warning does not start the monthly alert');
  const glow = () => Number(named().style.getPropertyValue('--claude-annual-glow'));
  let previous = glow();
  assert.ok(previous > 0 && previous < 0.25, 'the first glow is faint');
  const glowStart = deadline - 14 * DAY;
  function nextWarningDay() {
    for (;;) {
      const pending = warningClock(page);
      clock.now += pending.ms;
      pending.fn();
      if ((clock.now - glowStart) % DAY === 0) return;
      // Only a newly waiting box (the monthly crossing on day 10) adds a step between warning days.
      assert.equal(pending.ms, GRACE);
    }
  }
  const firstRow = named();
  for (let day = 1; day < 12; day++) {
    nextWarningDay();
    assert.equal(named().getAttribute('data-flashing'), 'false');
    assert.ok(glow() > previous, `day ${day} has a stronger glow`);
    previous = glow();
    if (day === 1) assert.equal(named(), firstRow, 'a visual step does not replace the focused action');
  }
  assert.equal(warningFor(page, 'third').getAttribute('data-flashing'), 'true', 'monthly urgency stays separate');
  nextWarningDay();
  assert.equal(clock.now, deadline - 2 * DAY);
  assert.equal(named().getAttribute('data-flashing'), 'true', 'the last 48 hours begin with full flashing');
  assert.equal(named().style.getPropertyValue('--claude-annual-glow'), '');
  assert.equal(page.requests.filter(row => row.url === '/api/claude/accounts').length, 1);

  const control = page.api.get(page.ui.root);
  async function refresh(options) {
    reply = healthReply(++clock.now, { annual, workAnnual, ...options });
    await control.refresh(false);
  }
  clock.now = deadline;
  await refresh({ annual: { ...annual, phase: 'expired' } });
  assert.match(named().outerHTML, /past its estimated deadline/);
  const replacement = enrollment(deadline + 365 * DAY, '4');
  const workReplacement = enrollment(deadline + 365 * DAY, '3');
  await refresh({ early: EARLY + 30 * DAY, state: 'ready', workAnnual: workReplacement });
  assert.equal(warningFor(page, 'third'), undefined, 'monthly renewal only clears monthly');
  assert.equal(named('work'), undefined, 'the unrelated annual renewal only clears its own label');
  assert.equal(named().getAttribute('data-flashing'), 'true');
  for (const options of [
    { annual: replacement, age: 120 },
    { annual: { ...replacement, revision: annual.revision } },
    { annual: { ...replacement, minted_at: annual.minted_at } },
    { annual: { phase: 'not_enrolled' } },
    { annual: { ...replacement, deadline: null } },
    { available: false },
  ]) {
    await refresh({ workAnnual: workReplacement, ...options });
    assert.equal(named().getAttribute('data-flashing'), 'true');
    assert.match(named().outerHTML, /unknown.*Last known.*2027-06-02/);
  }
  const reload = boot({ clock, body: reply.body, storage: page.storage, renewalRoute: () => {} });
  await tick();
  assert.equal(warningFor(reload, 'third', 'annual'), undefined, 'an unread reload waits its own five minutes');
  await afterGrace(reload, clock);
  assert.equal(warningFor(reload, 'third', 'annual')?.getAttribute('data-flashing'), 'true');
  assert.equal(warningFor(reload, 'work', 'annual'), undefined);

  let release;
  reply = () => new Promise(resolve => { release = resolve; });
  const older = control.refresh(false);
  await refresh({ workAnnual: workReplacement });  // Latest read still has the old third revision.
  release(healthReply(clock.now, { annual: replacement }));
  await older;
  assert.equal(named().getAttribute('data-flashing'), 'true', 'late reply cannot clear the warning');
  await refresh({ annual: replacement, workAnnual: workReplacement });
  assert.equal(named(), undefined);
  assert.ok(warningFor(page, 'third'), 'annual renewal only clears annual');
  await refresh({ workAnnual: workReplacement });
  assert.equal(named(), undefined, 'an older annual revision cannot rearm');
});

test('a revoked annual token is immediate, names the re-mint and monthly fallback, and clears only on a newer revision', async () => {
  const deadline = EARLY + 100 * DAY, clock = { now: deadline - 200 * DAY };
  const enrollment = (end, digit) => ({ phase: 'stored', minted_at: date(end - 365 * DAY),
    deadline: date(end), warn_at: date(end - 14 * DAY), revision: digit.repeat(32) });
  const revoked = { ...enrollment(deadline, '1'), phase: 'revoked' };
  let reply = healthReply(clock.now, { state: 'ready', annual: enrollment(deadline, '1') });
  const page = boot({ clock, statusRoute: () => reply, renewalRoute: () => { throw new Error('Unexpected renewal'); } });
  await tick();
  const control = page.api.get(page.ui.root), named = () => warningFor(page, 'third', 'annual');
  assert.equal(named(), undefined, 'a stored token far from its deadline is quiet');
  reply = healthReply(++clock.now, { state: 'ready', annual: revoked });
  await control.refresh(false);
  assert.ok(named(), 'a fresh revoked reading shows at once, without the five-minute wait or the deadline window');
  assert.equal(named().getAttribute('data-flashing'), 'false', 'revoked is a steady warning, not the final-48-hour flash');
  assert.match(named().outerHTML, /Claude third · annual token revoked/);
  assert.match(named().outerHTML, /New work uses this account's verified monthly sign-in\./);
  assert.match(named().outerHTML, /oc\.sh claude_accounts setup-token third/);
  assert.equal(named().children[1].children[0].textContent, 'Renew annual token');
  assert.equal(named().children[1].children[0].getAttribute('aria-label'), 'Renew annual token for third');
  assert.equal(named().children[1].children[1].href, RUNBOOK);
  assert.ok(Number(named().style.getPropertyValue('--claude-annual-glow')) > 0, 'revoked keeps a visible steady glow');
  control.select('third');
  const status = page.ui.renewalControls.children[2].textContent;
  assert.match(status, /Annual token revoked/);
  assert.match(status, /verified monthly sign-in/);
  assert.match(status, /oc\.sh claude_accounts setup-token third/);
  assert.match(status, /Estimated end \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC/);
});

test('monthly renewal or the same annual revision cannot clear a revoked annual token', async () => {
  const deadline = EARLY + 100 * DAY, clock = { now: deadline - 200 * DAY };
  const enrollment = (end, digit) => ({ phase: 'stored', minted_at: date(end - 365 * DAY),
    deadline: date(end), warn_at: date(end - 14 * DAY), revision: digit.repeat(32) });
  const revoked = { ...enrollment(deadline, '1'), phase: 'revoked' };
  let reply = healthReply(clock.now, { state: 'ready', annual: revoked, early: EARLY + 300 * DAY });
  const page = boot({ clock, statusRoute: () => reply, renewalRoute: () => { throw new Error('Unexpected renewal'); } });
  await tick();
  const control = page.api.get(page.ui.root), named = () => warningFor(page, 'third', 'annual');
  assert.ok(named(), 'the revoked annual box starts from the fresh read');
  reply = healthReply(++clock.now, { state: 'ready', annual: revoked, early: EARLY + 400 * DAY });
  await control.refresh(false);
  assert.ok(named(), 'a renewed monthly sign-in cannot clear the annual revocation');
  reply = healthReply(++clock.now, { state: 'ready', annual: enrollment(deadline, '1'), early: EARLY + 400 * DAY });
  await control.refresh(false);
  assert.ok(named(), 'the same annual revision reported stored cannot clear its revocation');
  assert.match(named().outerHTML, /annual token revoked/);
  control.select('third');
  assert.match(page.ui.renewalControls.children[2].textContent, /Annual token revoked/);
  reply = healthReply(++clock.now, { state: 'ready', annual: enrollment(deadline + 365 * DAY, '2'),
    early: EARLY + 400 * DAY });
  await control.refresh(false);
  assert.equal(named(), undefined, 'a newer revision from a re-mint clears it');
  assert.equal(page.ui.header.hidden, true);
  reply = healthReply(++clock.now, { state: 'ready', annual: revoked, early: EARLY + 400 * DAY });
  await control.refresh(false);
  assert.equal(named(), undefined, 'the old revoked revision cannot rearm after the re-mint');
});

test('the pane\'s revoked prose replaces the built-in fallback wording', async () => {
  const deadline = EARLY + 100 * DAY, clock = { now: deadline - 200 * DAY };
  const enrollment = (end, digit) => ({ phase: 'stored', minted_at: date(end - 365 * DAY),
    deadline: date(end), warn_at: date(end - 14 * DAY), revision: digit.repeat(32) });
  const revoked = { ...enrollment(deadline, '1'), phase: 'revoked' };
  let reply = healthReply(clock.now, { state: 'ready', annual: revoked });
  const page = boot({ clock, statusRoute: () => reply, renewalRoute: () => { throw new Error('Unexpected renewal'); } });
  await tick();
  const control = page.api.get(page.ui.root), named = () => warningFor(page, 'third', 'annual');
  assert.ok(named());
  // The pane's prose, when supplied, is what the box shows; the built-in wording is only a fallback.
  reply = healthReply(++clock.now, { state: 'ready',
    annual: { ...revoked, warning: 'Claude third: the annual token was revoked; new work uses the same account\'s verified monthly sign-in; re-mint with oc.sh claude_accounts setup-token third.' } });
  await control.refresh(false);
  assert.match(named().outerHTML, /the annual token was revoked; new work uses the same account's verified monthly sign-in/);
  assert.doesNotMatch(named().outerHTML, /New work uses this account's verified monthly sign-in\./,
    'the supplied prose replaces the fallback, not duplicates it');
});

test('one labelled private surface handles monthly and annual pastes without treating replies as warning clearance', async () => {
  const clock = { now: EARLY - LEAD + 1000 }, secret = randomUUID() + '#' + randomUUID();
  let outcome = 'failed', received = 0, exact = true, annualMeta = null, loseReply;
  const page = boot({ clock, statusRoute: () => healthReply(++clock.now, { annual: annualMeta }), renewalRoute: payload => {
    const { action, account, flowId, mode } = payload;
    const body = { label: account, flowId, mode, phase: 'cancelled' };
    if (action === 'start') Object.assign(body, { phase: 'awaiting_code', authorization_url: AUTH_LINK });
    if (action === 'paste') {
      received++;
      exact &&= payload.code === secret;
      if (outcome === 'lose') return new Promise((_, reject) => { loseReply = reject; });
      body.phase = outcome;
      if (outcome === 'stored') {
        annualMeta = { phase: 'stored', minted_at: date(clock.now), deadline: date(clock.now + 365 * 86400000) };
        body.deadline = annualMeta.deadline;
      }
    }
    return { status: 200, body };
  } });
  await tick();
  const warning = () => warningFor(page, 'third');
  await afterGrace(page, clock);
  assert.ok(warning(), 'the named header must be mounted');
  const panel = page.ui.header.children[1], [top, message, authorize, form] = panel.children;
  const [field] = form.children;
  const start = () => warning().children[1].children[0].listeners.click();
  const paste = () => field.listeners.paste({ clipboardData: { getData: () => secret }, preventDefault() {} });
  const close = () => top.children[1].listeners.click();
  const control = page.api.get(page.ui.root);
  await start();
  assert.equal(authorize.href, AUTH_LINK);
  assert.equal(authorize.textContent, 'Open authorization for third · third@example.test ↗');
  assert.equal(top.children[0].textContent, 'Renew Claude sign-in · third · third@example.test');
  control.select('work');
  assert.equal(top.children[0].textContent, 'Renew Claude sign-in · third · third@example.test');
  assert.equal(authorize.textContent, 'Open authorization for third · third@example.test ↗');
  close();
  assert.equal(panel.hidden, true);
  assert.equal(warning().getAttribute('data-flashing'), 'true');
  assert.equal(authorize.href, undefined);
  await start();
  paste();
  paste();
  await tick();
  assert.equal(received, 1);
  assert.ok(exact, 'only the private code is sent');
  assert.match(message.textContent, /not verified/);
  assert.equal(warning().getAttribute('data-flashing'), 'true');
  assert.equal(field.value, '');
  assert.ok(!JSON.stringify([...page.storage]).includes(secret) && !page.ui.header.outerHTML.includes(secret));

  outcome = 'verified'; // An uncorroborated success flag is not verification.
  await start();
  paste();
  await tick();
  assert.match(message.textContent, /not verified/);
  assert.equal(warning().getAttribute('data-flashing'), 'true');

  outcome = 'lose';
  await start();
  paste();
  const lost = page.requests.at(-1).body.flowId;
  close();
  loseReply(new Error('fixture lost the response'));
  await tick();
  assert.equal(panel.hidden, true);
  assert.equal(warning().getAttribute('data-flashing'), 'true');
  assert.equal(page.requests.filter(row => row.body?.flowId === lost && row.body.action === 'paste').length, 1);
  assert.equal(page.requests.filter(row => row.body?.flowId === lost && row.body.action === 'close').length, 1);

  control.select('third');
  outcome = 'stored';
  await page.ui.renewalControls.children[1].listeners.click();
  assert.equal(top.children[0].textContent, 'Set up annual Claude token · third · third@example.test');
  assert.equal(authorize.textContent, 'Open authorization for third · third@example.test ↗');
  assert.equal(authorize.href, AUTH_LINK);
  paste();
  await tick();
  assert.match(message.textContent, /stored locally.*did not verify the account or model access/);
  assert.match(page.ui.renewalControls.children[2].textContent, /Minted.*Estimated end/);
  assert.equal(warning().getAttribute('data-flashing'), 'true');
  assert.equal(received, 4);
  const posts = page.requests.filter(row => row.method === 'POST');
  assert.ok(posts.every(row => row.url === '/api/claude/account-renewal' && row.body.account === 'third' &&
    Object.keys(row.body).sort().join('|') === 'account|action|backend|flowId|mode|schemaVersion'));
  assert.equal(posts.filter(row => row.body.action === 'paste' && row.body.mode === 'annual').length, 1);
  assert.ok(page.requests.every(row => !row.url.includes('renew=1')));
});

test('the mount rings the active login, selects its view and keeps both view buttons enabled', async () => {
  const page = boot();
  await tick();
  assert.equal(page.ui.current.textContent, 'Personal');
  assert.equal(page.ui.identity.textContent, 'personal@example.test · max');
  assert.equal(page.ui.personal.getAttribute('aria-pressed'), 'true');
  assert.equal(page.ui.work.getAttribute('aria-pressed'), 'false');
  assert.equal(page.ui.personal.disabled, false, 'the active account can be viewed');
  assert.equal(page.ui.work.disabled, false);
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(page.ui.switchButton.disabled, false);
  assert.equal(page.ui.status.textContent, '');
});

test('active-change: Claude quota follows a changed new-work default, retaining deliberate comparisons between changes', async () => {
  const page=boot({routes:[{status:200,body:accounts()},
    {status:200,body:accounts({selected:'work'})},
    {status:200,body:accounts({selected:'work'})},
    new Error('temporary status outage'),
    {status:200,body:accounts({selected:'work'})},
    {status:200,body:accounts({selected:'personal'})}]});
  await tick();const control=page.api.get(page.ui.root);
  await control.refresh(false);await tick();
  assert.equal(control.state.shown,'work');assert.match(page.ui.quotas.outerHTML,/12% used/);
  page.ui.personal.listeners.click();await tick();
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'),'true');
  assert.match(page.ui.viewing.textContent,/NOT the default for new work/);
  assert.equal(page.ui.work.getAttribute('data-active'),'true');
  assert.equal(page.ui.personal.getAttribute('aria-pressed'),'true');
  await control.refresh(false);await tick();assert.equal(control.state.shown,'personal');
  await control.refresh(false);await tick();
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'),'false');
  await control.refresh(false);await tick();assert.equal(control.state.shown,'personal','same default after an outage does not erase the comparison');
  await control.refresh(false);await tick();assert.equal(page.ui.root.getAttribute('data-viewing-inactive'),'false');
  assert.equal(page.requests.filter(r=>r.method==='POST').length,0);
});

test('active-change: Claude Use follows its public default readback without restarting or changing quota selection authority', async () => {
  const page=boot({routes:[{status:200,body:accounts()},
    {status:200,body:{action:'default_only',changed:true}},
    {status:200,body:accounts({selected:'work'})}]});
  await tick();const control=page.api.get(page.ui.root);
  await control.use('work');await tick();
  assert.equal(control.state.shown,'work');assert.equal(page.ui.work.getAttribute('aria-pressed'),'true');
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'),'false');
  const posts=page.requests.filter(r=>r.method==='POST');assert.equal(posts.length,1);
  assert.equal(posts[0].url,'/api/claude/account-default');
});

test('only explicit Switch posts the label and ID; active ring stays through waiting and switching', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    { status: 202, body: { schemaVersion: 1, backend: 'claude-accounts', operation: operation('waiting') } },
    { status: 200, body: { status: 'operation', operation: operation('switching') } },
    { status: 200, body: { status: 'operation', operation: operation('active') } },
    { status: 200, body: accounts({ selected: 'work', epoch: 5, operation: operation('active') }) },
  ] });
  await tick();
  page.ui.work.listeners.click();
  await tick();
  assert.equal(page.requests.filter(r=>r.method==='POST').length,0);
  assert.match(page.ui.viewing.textContent,/Viewing Work · work@example\.test quota\nNOT the default for new work · Personal is default for new work/);
  page.ui.switchButton.listeners.click();
  await tick();
  const post = page.requests.find((request) => request.method === 'POST');
  assert.deepEqual(post.body, { schemaVersion: 1, backend: 'claude', account: 'work', operationId: 'op-1' });
  assert.deepEqual(Object.keys(post.body).sort(), ['account', 'backend', 'operationId', 'schemaVersion']);
  assert.equal(page.ui.personal.disabled, false);
  assert.equal(page.ui.work.disabled, false);
  assert.equal(page.ui.switchButton.disabled, true);
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(page.ui.cancel.hidden, false);
  assert.match(page.ui.status.textContent, /Waiting for running Claude work to finish/);

  await page.fire();
  assert.match(page.ui.status.textContent, /Switching to Work/);
  assert.match(page.ui.status.textContent,/Too late to cancel/);
  assert.equal(page.ui.cancel.hidden,true);
  await page.fire();
  assert.match(page.ui.status.textContent, /Historical restart: Work active/);
  assert.equal(page.events.at(-1).type, 'oc-account-switch');
  assert.equal(page.events.at(-1).detail.phase, 'active');
  assert.equal(page.events.at(-1).detail.account, 'work');
  assert.equal(page.storage.has('pane_claude_account_switch_v1'), false);
  assert.equal(page.ui.work.getAttribute('aria-pressed'), 'true');
});

test('a lost POST reply polls the same operation instead of posting twice', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    new Error('socket closed'),
    { status: 200, body: { status: 'operation', operation: operation('active') } },
    { status: 200, body: accounts({ selected: 'work', epoch: 5 }) },
  ] });
  await tick();
  page.ui.work.listeners.click();
  page.ui.switchButton.listeners.click();
  await tick();
  const posts = page.requests.filter((request) => request.method === 'POST');
  assert.equal(posts.length, 1);
  const poll = page.requests.find((request) => request.url.includes('operationId='));
  assert.match(poll.url, /operationId=op-1$/);
  await tick();
  assert.match(page.ui.status.textContent, /Historical restart: Work active/);
});

test('a reload reads the operation its tab remembered instead of posting again', async () => {
  const storage = new Map([['pane_claude_account_switch_v1', JSON.stringify({ id: 'op-1' })]]);
  const page = boot({ storage, routes: [
    { status: 200, body: accounts() },
    { status: 200, body: { status: 'operation', operation: operation('switching') } },
  ] });
  await tick();
  assert.equal(page.requests.filter((request) => request.method === 'POST').length, 0);
  assert.ok(page.requests.some(r=>r.url==='/api/claude/account-switch?operationId=op-1'));
  assert.match(page.ui.status.textContent, /Switching to Work/);
});

test('an unavailable selector disables switching, not viewing, and says why', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts({ available: false, installed: false, error: 'the claude_accounts command is not installed in this checkout' }) },
  ] });
  await tick();
  assert.equal(page.ui.personal.disabled, false);
  assert.equal(page.ui.work.disabled, false);
  assert.equal(page.ui.switchButton.disabled,true);
  assert.equal(page.ui.current.textContent, '—');
  assert.match(page.ui.status.textContent, /not installed/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'unavailable');
});

test('before the one-time enrollment it says how to enrol, and starts nothing', async () => {
  const page = boot({ routes: [{ status: 200, body: {
    schemaVersion: 1, backend: 'claude-accounts', status: 'ready', installed: true, available: true,
    labels: ['personal', 'work'], selected: { label: 'default', epoch: 0, identity: { email: 'dan@example.test', plan: 'max' } },
    accounts: [{ label: 'default', enrolled: true, identity: { email: 'dan@example.test', plan: 'max' }, active: true }],
    operation: null, error: null } }] });
  await tick();
  assert.equal(page.ui.current.textContent, 'Default');
  assert.equal(page.ui.personal.disabled, false);
  assert.equal(page.ui.work.disabled, false);
  assert.equal(page.ui.switchButton.disabled,false);
  assert.match(page.ui.status.textContent, /no other Claude account is enrolled yet/);
  assert.match(page.ui.status.textContent, /enroll ‹label› --email ‹email›/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'unconfigured');
  assert.equal(page.requests.filter((request) => request.method === 'POST').length, 0);
});

test('a refused switch says nothing was signalled', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    { status: 202, body: { operation: operation('waiting') } },
    { status: 200, body: { operation: operation('refused', 'work',
      'the host stayed busy and nothing was signalled; personal is still active') } },
    { status: 200, body: accounts() },
  ] });
  await tick();
  page.ui.work.listeners.click();
  page.ui.switchButton.listeners.click();
  await tick();
  await page.fire();
  assert.match(page.ui.status.textContent, /nothing was signalled/);
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(page.ui.root.getAttribute('data-phase'), 'refused');
  assert.equal(page.storage.has('pane_claude_account_switch_v1'), false);
});

test('viewing either account uses its own quota and reset; green and orange remain independent', async () => {
  const page = boot(); await tick();
  page.ui.work.listeners.click(); await tick();
  assert.match(page.ui.quotas.outerHTML,/12% used/);
  assert.match(page.ui.quotas.outerHTML,/Resets in 2h/);
  assert.match(page.ui.quotaStatus.textContent,/Work quota · read 2 min ago/);
  assert.equal(page.ui.work.getAttribute('aria-pressed'),'true');
  assert.equal(page.ui.work.getAttribute('data-active'),'false');
  assert.equal(page.ui.personal.getAttribute('data-active'),'true');
  page.ui.personal.listeners.click(); await tick();
  assert.match(page.ui.quotas.outerHTML,/76% used/);
  assert.equal(page.requests.filter(r=>r.method==='POST').length,0);
});

test('late quota for the other account never replaces the viewed account', async () => {
  let release;
  const page=boot({quotaRoute:label=>label==='work'?new Promise(resolve=>release=()=>resolve({status:200,body:quota(label)})):
    Promise.resolve({status:200,body:quota(label)})});
  await tick();page.ui.work.listeners.click();page.ui.personal.listeners.click();
  release();await tick();
  assert.match(page.ui.quotas.outerHTML,/76% used/);
  assert.doesNotMatch(page.ui.quotas.outerHTML,/12% used/);
});

test('viewing either account never forces a provider read; only the Refresh button asks', async () => {
  const page = boot();
  await tick();
  page.ui.personal.listeners.click(); await tick();
  page.ui.work.listeners.click(); await tick();
  const usage = page.requests.filter(r => r.url.startsWith('/api/usage'));
  assert.ok(usage.length >= 2);
  assert.ok(usage.every(r => !r.url.includes('refresh=1')), 'opening or toggling only reads the cache');
  page.ui.refresh.listeners.click(); await tick();
  assert.ok(page.requests.some(r => r.url === '/api/usage?account=work&refresh=1&renew=1'), 'the one deliberate Refresh asks');
});

test('a needs-login status retains historical Claude numbers and its account-named failure', async () => {
  const body = accounts();
  body.accounts.find(row => row.label === 'work').enrolled = false;
  const page = boot({ body, quotaRoute: label => {
    const data = quota(label);
    if (label === 'work') Object.assign(data.claude, {ok:false, stale:true, needs_login:true,
      error:'Claude account work needs login: native renewal failed'});
    return {status:200, body:data};
  }});
  await tick();
  page.api.get(page.ui.root).select('work');
  await tick();
  assert.equal(page.ui.work.disabled, false, 'historical viewing stays available');
  assert.match(page.ui.quotas.outerHTML, /12% used/);
  assert.match(page.ui.quotas.outerHTML, /work needs login/);
  assert.match(page.ui.quotas.children[0].className, /account-quota-stale/);
  assert.equal(page.requests.filter(r => r.method === 'POST').length, 0);
});

test('stale Claude quota is a prominent orange warning readable beside an inactive comparison', async () => {
  const page = boot({ quotaRoute: label => ({ status: 200, body: quotaLimited(label) }) });
  await tick();
  page.ui.work.listeners.click(); await tick();
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'), 'true');
  assert.match(page.ui.viewing.textContent, /NOT the default for new work/);
  const notice = page.ui.quotas.children[0];
  assert.ok(notice, 'the stale warning is the first quota row');
  assert.ok(String(notice.className).split(' ').includes('account-quota-stale'), 'stale uses the shared prominent notice class');
  assert.ok(String(notice.className).split(' ').includes('account-quota-note'));
  assert.match(notice.textContent, /Stale: the last reading/);
  assert.match(page.ui.quotas.outerHTML, /88% used/);
  assert.match(page.ui.quotas.outerHTML, /12% used/);
  assert.equal(page.ui.quotas.getAttribute('data-stale'), 'true');
  assert.match(page.ui.quotaStatus.textContent, /stale/);
});

test('only the explicit Claude Refresh carries renew=1; every passive path stays read-only', async () => {
  const page = boot();
  await tick();
  const control = page.api.get(page.ui.root);
  const usage = () => page.requests.filter(request => request.url.startsWith('/api/usage'));
  assert.ok(usage().length >= 2, 'opening the panel warms both accounts read-only');
  assert.ok(usage().every(request => !request.url.includes('renew=1')), 'opening never renews');
  page.ui.work.listeners.click(); await tick();
  assert.ok(usage().every(request => !request.url.includes('renew=1')), 'tapping an account never renews');
  await control.refresh(false); await tick();
  assert.ok(usage().every(request => !request.url.includes('renew=1')), 'ordinary status polls never renew');
  await control.use('work'); await tick();
  assert.ok(usage().every(request => !request.url.includes('renew=1')), 'Use/default follow-up never renews');
  page.ui.refresh.listeners.click(); await tick();
  assert.deepEqual(usage().filter(request => request.url.includes('renew=1')).map(request => request.url),
    ['/api/usage?account=work&refresh=1&renew=1'], 'only the deliberate Refresh asks for a renewal');
});

test('a deliberate Refresh during an in-flight passive read queues exactly one renewal', async () => {
  let release = null, deferredWork = false;
  const page = boot({ quotaRoute: (label, url) => {
    if (label === 'work' && !deferredWork) {
      deferredWork = true;
      return new Promise(resolve => { release = () => resolve({ status: 200, body: quota('work') }); });
    }
    return { status: 200, body: quota(label) };
  } });
  await tick();
  for (let i = 0; i < 20 && !release; i++) await tick();
  assert.ok(release, 'the passive work read is in flight');
  page.ui.work.listeners.click(); await tick();
  page.ui.refresh.listeners.click();
  page.ui.refresh.listeners.click();
  assert.equal(page.requests.filter(request => request.url.includes('renew=1')).length, 0,
    'no renewal is sent while the passive read owns the account');
  release(); await tick(); await tick();
  const renewals = page.requests.filter(request => request.url.includes('renew=1'));
  assert.equal(renewals.length, 1, 'the deliberate intent is coalesced into one renewal');
  assert.equal(renewals[0].url, '/api/usage?account=work&refresh=1&renew=1');
});

test('a rate-limited Claude reading keeps its stale windows, says why and waits before asking again', async () => {
  const page = boot({ quotaRoute: label => ({ status: 200, body: quotaLimited(label) }) });
  await tick();
  const text = page.ui.quotas.outerHTML;
  assert.match(text, /88% used/);
  assert.match(text, /12% used/);
  assert.match(text, /Stale: the last reading/);
  assert.match(text, /Rate limited: next read in/);
  assert.match(page.ui.quotaStatus.textContent, /rate limited · next read in/);
  assert.match(page.ui.refresh.textContent, /^Waiting · /);
  page.ui.refresh.listeners.click(); await tick();
  assert.match(page.ui.refresh.textContent, /^Waiting · /, 'a manual Refresh during a live backoff says it is waiting');
  assert.doesNotMatch(page.ui.quotas.outerHTML, /Quota unavailable/);
});

test('a 429 before any Claude reading is a quiet note with the retry countdown, never unknown windows', async () => {
  const page = boot({ quotaRoute: label => ({ status: 200, body: quotaNoGood(label) }) });
  await tick();
  const text = page.ui.quotas.outerHTML;
  assert.match(text, /Quota unavailable: Claude quota refresh is waiting for the provider's retry time\. No reading yet\./);
  assert.match(text, /next read in/);
  assert.doesNotMatch(text, /0% used/);
  assert.match(page.ui.quotaStatus.textContent, /rate limited · next read in/);
  assert.match(page.ui.refresh.textContent, /^Waiting · /);
});

test('a foreign quota label is never displayed and a passed reset never shows its old percentage', async () => {
  const page=boot({quotaRoute:label=>({status:200,body:quota(label==='work'?'personal':label)})});
  await tick();page.ui.work.listeners.click();await tick();
  assert.match(page.ui.quotas.outerHTML,/account label mismatch/);
  const old=quota('personal');old.claude.windows[0].resets_at=old.now-1;
  const expired=boot({quotaRoute:()=>({status:200,body:old})});await tick();
  assert.match(expired.ui.quotas.outerHTML,/Reset passed · new reading needed/);
  assert.doesNotMatch(expired.ui.quotas.outerHTML,/76%/);
  const passed=expired.ui.quotas.children.find(row=>row.outerHTML.includes('Reset passed'));
  assert.ok(String(passed.children[2].className).split(' ').includes('account-quota-reset-passed'),'a passed reset uses the orange inline marker');
});

test('weekly-only readings show both weekly windows; either missing weekly stays unknown', async () => {
  const without=(label,keep)=>{const q=quota(label);q.claude.windows=q.claude.windows.filter(w=>keep.includes(w.label));return q;};
  const page=boot({quotaRoute:label=>({status:200,body:without(label,['weekly','Fable weekly'])})});
  await tick();
  assert.doesNotMatch(page.ui.quotas.outerHTML,/5-hour|— used/);
  assert.match(page.ui.quotas.outerHTML,/Weekly.*76% used.*Fable weekly.*56% used/);
  const weeklyOnly=boot({quotaRoute:label=>({status:200,body:without(label,['weekly'])})});
  await tick();
  assert.doesNotMatch(weeklyOnly.ui.quotas.outerHTML,/5-hour/);
  assert.match(weeklyOnly.ui.quotas.outerHTML,/Fable weekly.*— used.*Reset time unknown/);
  const scopedOnly=boot({quotaRoute:label=>({status:200,body:without(label,['Fable weekly'])})});
  await tick();
  assert.match(scopedOnly.ui.quotas.outerHTML,/Weekly.*— used.*Reset time unknown.*Fable weekly.*56% used/);
  assert.doesNotMatch(scopedOnly.ui.quotas.outerHTML,/5-hour/);
  const relabeled=boot({quotaRoute:label=>{const q=quota(label);q.claude.windows=[
    {kind:'weekly_all',label:'All-models cap',percent:44,resets_at:Date.now()/1000+7200},
    {kind:'weekly_scoped',label:'Mythos cap',percent:19,resets_at:Date.now()/1000+172800}];return {status:200,body:q};}});
  await tick();
  assert.match(relabeled.ui.quotas.outerHTML,/Weekly.*44% used.*Fable weekly.*19% used/);
});

test('annual fallback shows the inactive label, native clocks and separately stale monthly detail', async () => {
  const clock = { now: meterNow * 1000 }, body = accounts({third: true}), data = annualQuota();
  const row = body.accounts.find(row => row.label === 'third');
  row.enrolled = false;
  row.annual_enrollment = { phase: 'stored', revision: data.claude.credential_binding.revision };
  const page = boot({body, clock, quotaRoute: label => ({status: 200, body: label === 'third' ? data : quota(label)})});
  await tick();
  const control = page.api.get(page.ui.root);
  control.select('third'); await tick();
  const text = () => page.ui.quotas.outerHTML;
  const at = seconds => new Date(seconds * 1000).toLocaleString([],
    {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit', timeZoneName: 'short'});
  const monthly = data.claude.monthly;
  assert.match(text(), /Annual fallback.*Weekly.*41% used.*Resets in.*Five-hour.*20% used/);
  assert.match(text(), /Monthly details stale.*Fable weekly.*13% used.*Recorded reset/);
  assert.match(text(), /Native overage: allowed.*provider state, not spend/);
  assert.match(text(), /Third needs monthly sign-in/);
  assert.ok(text().includes('Monthly spend: USD 4.50 at last reading · stale · as of ' + at(monthly.observed_at)));
  assert.ok(text().includes('Monthly cap: USD 10.00 at last reading · stale · as of ' + at(monthly.observed_at)));
  assert.ok(text().includes('Banked resets: 1 at last reading · stale · as of ' + at(monthly.reset_credits_observed_at)));
  assert.match(text(), /Banked resets: 1.*next expiry/);
  assert.ok(text().includes('rate-limit frame · as of ' + at(data.claude.observed_at)));
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'), 'true');

  const reads = page.requests.length;
  clock.now += 114000;  // Exactly 120 seconds after the native observation, before either reset.
  control.paintQuota();
  assert.doesNotMatch(text(), /41% used|20% used|Native overage: allowed/);
  assert.match(text(), /No current annual quota reading/);
  assert.match(text(), /Fable weekly.*13% used/);
  assert.equal(page.requests.length, reads, 'using the current paint clock does not add a poll');
  assert.ok(page.requests.every(r => r.method === 'GET' && !r.url.includes('renew=1')));
});

test('every viewed Claude account shows its own monthly banked count, next expiry and observation without extra reads', async () => {
  const counts = {personal: 3, work: 1, third: 1}, clock = {now: meterNow * 1000};
  const page = boot({body: accounts({third: true}), clock, quotaRoute: label => {
    const data = quota(label);
    data.now = meterNow;
    Object.assign(data.claude, {observed_at: meterNow - 10,
      reset_credits: [{count: counts[label], expires_at: meterNow + 7200}],
      reset_credits_observed_at: meterNow - 600, reset_credits_age_seconds: 600});
    return {status: 200, body: data};
  }});
  await tick();
  const control = page.api.get(page.ui.root);
  const preloaded = page.requests.filter(r => r.url.startsWith('/api/usage')).length;
  assert.equal(preloaded, 3, 'the existing preload reads every enrolled label');
  const stamp = seconds => new Date(seconds * 1000).toLocaleString([],
    {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit', timeZoneName: 'short'});
  const expiry = new Date((meterNow + 7200) * 1000).toLocaleString([],
    {weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short'});
  for (const label of ['personal', 'work', 'third']) {
    control.select(label); await tick();
    const banked = page.ui.quotas.children.find(row => row.textContent.startsWith('Banked resets:'));
    assert.equal(banked.textContent, 'Banked resets: ' + counts[label] + ' · as of ' + stamp(meterNow - 600) +
      ' · next expiry ' + expiry);
    assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
    assert.equal(page.ui.root.getAttribute('data-viewing-inactive'), String(label !== 'personal'));
  }
  const reads = page.requests.length;
  control.paintQuota();
  assert.equal(page.requests.length, reads, 'painting banked detail never polls');
  assert.equal(page.requests.filter(r => r.url.startsWith('/api/usage')).length, preloaded + 3,
    'only the existing preload and three account taps read quota');
  assert.ok(page.requests.every(r => r.method === 'GET' && !/refresh=1|renew=1/.test(r.url)));
  for (const file of ['index.html', 'm.html']) {
    const html = fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
    assert.match(html, /data-account-quotas/);
    assert.match(html, /src="\/?account-switch\.js"/, file + ' uses the same banked painter');
  }
});

test('banked grants use their hourly clock, remove expired counts and choose the earliest live expiry', async () => {
  const clock = {now: meterNow * 1000};
  const page = boot({clock, quotaRoute: label => {
    const data = quota(label);
    data.now = meterNow;
    Object.assign(data.claude, {stale: true, observed_at: meterNow - 900,
      reset_credits: [{count: 2, expires_at: meterNow + 7200}, {count: 20, expires_at: meterNow},
        {count: 1, expires_at: meterNow + 3600}],
      reset_credits_observed_at: meterNow - 3500, reset_credits_age_seconds: 3500});
    return {status: 200, body: data};
  }});
  await tick();
  const banked = () => page.ui.quotas.children.find(row => row.textContent.startsWith('Banked resets:'));
  assert.match(banked().textContent, /^Banked resets: 3 · as of/);
  assert.doesNotMatch(banked().textContent, /stale/, 'monthly quota expiry does not expire a banked observation early');
  const expiry = new Date((meterNow + 3600) * 1000).toLocaleString([],
    {weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short'});
  assert.ok(banked().textContent.endsWith('next expiry ' + expiry));
  const reads = page.requests.length, original = banked().textContent;
  clock.now += 100000;
  page.api.get(page.ui.root).paintQuota();
  assert.match(banked().textContent, /^Banked resets: 3 at last reading · stale · as of/);
  assert.equal(banked().className, 'account-quota-note account-quota-stale-inline');
  assert.ok(banked().textContent.includes(original.split(' · as of ')[1]), 'a repaint never restamps the observation');
  assert.equal(page.requests.length, reads);
});

for (const [name, credits, expected] of [
  ['empty list', [], /^Banked resets: 0 · as of/],
  ['missing list', null, /^Banked resets: unknown$/],
  ['invalid count', [{count: null, expires_at: meterNow + 3600}], /^Banked resets: unknown$/],
  ['missing expiry', [{count: 2, expires_at: null}], /^Banked resets: 2 · as of.*next expiry unknown$/],
]) test('banked reset ' + name + ' remains distinct from unknown or zero', async () => {
  const page = boot({clock: {now: meterNow * 1000}, quotaRoute: label => {
    const data = quota(label); data.now = meterNow;
    Object.assign(data.claude, {reset_credits: credits, reset_credits_observed_at: meterNow - 60});
    return {status: 200, body: data};
  }});
  await tick();
  const banked = page.ui.quotas.children.find(row => row.textContent.startsWith('Banked resets:'));
  assert.match(banked.textContent, expected);
});

for (const status of ['ok', 'unknown']) test('annual fallback keeps banked resets when monthly quota status is ' + status, async () => {
  const data = annualQuota(), body = accounts({third: true}), clock = {now: meterNow * 1000};
  Object.assign(data.claude.monthly, {status, stale: false, reset_credits_stale: false,
    reset_credits_rate_limited: true, reset_credits_retry_at: meterNow + 600});
  body.accounts.find(row => row.label === 'third').annual_enrollment = {
    phase: 'stored', revision: data.claude.credential_binding.revision};
  const page = boot({body, clock, quotaRoute: label => ({status: 200, body: label === 'third' ? data : quota(label)})});
  await tick();
  page.api.get(page.ui.root).select('third'); await tick();
  assert.match(page.ui.quotas.outerHTML, /Banked resets: 1 at last reading · stale · as of.*next expiry.*banked read rate limited · next read in 10 min/);
  const reads = page.requests.length;
  page.api.get(page.ui.root).paintQuota();
  assert.equal(page.requests.length, reads, 'a banked backoff adds no retry owner or provider request');
});

test('annual quota held across a revision change cannot paint the old response', async () => {
  const data = annualQuota(), body = accounts({third: true});
  const row = body.accounts.find(row => row.label === 'third');
  row.annual_enrollment = {phase: 'stored', revision: data.claude.credential_binding.revision};
  let release;
  const page = boot({body, clock: {now: meterNow * 1000}, quotaRoute: label => {
    if (label !== 'third') return {status: 200, body: quota(label)};
    if (!release) return new Promise(resolve => { release = () => resolve({status: 200, body: data}); });
    const next = annualQuota();
    next.claude.credential_binding.revision = row.annual_enrollment.revision;
    next.claude.windows = [{...next.claude.windows[0], percent: 72}];
    next.claude.monthly = {status: 'unknown', stale: false};
    return {status: 200, body: next};
  }});
  await tick();
  assert.ok(release);
  const control = page.api.get(page.ui.root);
  control.select('third');
  row.annual_enrollment.revision = 'b'.repeat(32);
  await control.refresh(false);
  release(); await tick();
  assert.match(page.ui.quotas.outerHTML, /annual revision mismatch/);
  assert.doesNotMatch(page.ui.quotas.outerHTML, /41%|20%/);
  control.select('third'); await tick();
  assert.match(page.ui.quotas.outerHTML, /72% used.*Monthly details unknown/);
  assert.match(page.ui.quotas.outerHTML, /Banked resets: unknown.*Monthly spend: unknown.*Monthly cap: unknown/);
  assert.doesNotMatch(page.ui.quotas.outerHTML, /Five-hour|0% used|USD 0/);
  assert.ok(page.requests.every(r => r.method === 'GET' && !r.url.includes('renew=1')));
});

test('Cancel while waiting is terminal, leaves Personal ringed and immediately re-enables Switch', async () => {
  const cancelled=operation('cancelled','work','Switch cancelled; personal is still active');
  const page=boot({routes:[{status:200,body:accounts({operation:operation('waiting')})},
    {status:200,body:{operation:operation('waiting')}},{status:200,body:{operation:cancelled}},
    {status:200,body:accounts({operation:cancelled})}]});
  await tick();page.ui.work.listeners.click();await tick();
  assert.equal(page.ui.cancel.hidden,false);
  page.ui.cancel.listeners.click();await tick();
  const posts=page.requests.filter(r=>r.method==='POST');
  assert.equal(posts.length,1);assert.equal(posts[0].url,'/api/claude/account-switch/cancel');
  assert.deepEqual(posts[0].body,{schemaVersion:1,backend:'claude',operationId:'op-1'});
  assert.equal(page.ui.personal.getAttribute('data-active'),'true');
  assert.equal(page.ui.switchButton.disabled,false);assert.equal(page.ui.cancel.hidden,true);
  assert.match(page.ui.status.textContent,/cancelled/);
});

test('a lost Cancel reply recovers that operation, never posting a new switch', async () => {
  const page=boot({routes:[{status:200,body:accounts({operation:operation('waiting')})},
    {status:200,body:{operation:operation('waiting')}},new Error('reply lost'),
    {status:200,body:{operation:operation('cancelled','work','Cancelled')}},
    {status:200,body:accounts({operation:operation('cancelled','work','Cancelled')})}]});
  await tick();page.ui.cancel.listeners.click();await tick();
  assert.equal(page.requests.filter(r=>r.method==='POST').length,1);
  assert.equal(page.ui.root.getAttribute('data-phase'),'cancelled');
  assert.equal(page.storage.has('pane_claude_account_switch_v1'),false);
});

test('a slow pre-Cancel status read cannot resurrect a cancelled wait', async () => {
  let release;
  const cancelled=operation('cancelled','work','Cancelled');
  const page=boot({routes:[{status:200,body:accounts({operation:operation('waiting')})},
    ()=>new Promise(resolve=>release=()=>resolve({status:200,body:{operation:operation('waiting')}})),
    {status:200,body:{operation:cancelled}},{status:200,body:accounts({operation:cancelled})}]});
  // Route answers can themselves be asynchronous, like a real slow GET.
  await tick();page.ui.cancel.listeners.click();await tick();
  if(release)release();await tick();
  assert.equal(page.ui.root.getAttribute('data-phase'),'cancelled');
  assert.equal(page.ui.cancel.hidden,true);
});

test('recovery receipts keep unknown/starting query-only and show failed switch/old restored without a target ring', async () => {
  const storage = new Map([['pane_claude_account_switch_v1', JSON.stringify({ id: 'op-1' })]]);
  const restored = { ...operation('restored', 'work', 'Switch failed; personal service restored. Manager pending; notice scheduled.'), canCancel: false };
  const page = boot({ storage, routes: [
    { status: 200, body: accounts({ operation: operation('unknown', 'work', 'evidence pending') }) },
    { status: 200, body: { operation: operation('starting', 'work', 'Old personal replacement starting; Manager pending; notice pending.') } },
    { status: 200, body: { operation: restored } },
    { status: 200, body: accounts({ operation: restored }) },
  ] });
  await tick();
  assert.equal(page.ui.root.getAttribute('data-phase'), 'starting');
  assert.match(page.ui.status.textContent, /Replacement starting; not ready yet/);
  assert.equal(storage.has('pane_claude_account_switch_v1'), true);
  assert.equal(page.ui.cancel.hidden, true);
  await page.fire();
  assert.equal(page.ui.root.getAttribute('data-phase'), 'restored');
  assert.match(page.ui.status.textContent, /Switch failed; personal service restored/);
  assert.match(page.ui.status.textContent, /Manager pending; notice scheduled/);
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(page.ui.work.getAttribute('data-active'), 'false');
  assert.equal(page.requests.filter(r => r.method === 'POST').length, 0);
});

test('a third enrolled label gets its own view button, quota and explicit Switch', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts({ third: true }) },
    { status: 202, body: { schemaVersion: 1, backend: 'claude-accounts', operation: operation('waiting', 'third') } },
  ], quotaRoute: label => ({ status: 200, body: quota(label, 21) }) });
  await tick();
  const third = page.ui.buttons.find(button => button.getAttribute('data-account') === 'third');
  assert.ok(third, 'the server-reported third label is offered');
  assert.equal(third.textContent, 'Third · third@example.test', 'the named label and its own email are visible');
  assert.equal(page.ui.personal.textContent, 'Personal · personal@example.test · default for new work');
  assert.equal(page.ui.work.textContent, 'Work · work@example.test');
  assert.equal(third.getAttribute('aria-pressed'), 'false');
  third.listeners.click();
  await tick();
  assert.match(page.ui.viewing.textContent, /Viewing Third · third@example\.test quota\nNOT the default for new work · Personal is default for new work/);
  assert.match(page.ui.quotas.outerHTML, /21% used/, 'the third account reads its own quota');
  assert.equal(page.ui.switchButton.disabled, false, 'Switch is offered for the viewed non-active account');
  assert.equal(page.ui.switchButton.textContent, 'Move everything now (restart) · Third · third@example.test');
  assert.equal(page.ui.buttonRow.children.find(button => button.getAttribute('data-account-default') !== null).textContent,
    'Use Third · third@example.test for new work');
  assert.equal(page.requests.filter(request => request.url.startsWith('/api/claude/accounts')).length, 1);
  page.ui.switchButton.listeners.click();
  await tick();
  const post = page.requests.find(request => request.method === 'POST');
  assert.deepEqual(post.body, { schemaVersion: 1, backend: 'claude', account: 'third', operationId: 'op-1' });
});

test('a missing Claude row email leaves its label usable without borrowing the default email', async () => {
  const body = accounts({ third: true });
  delete body.accounts[2].identity.email;
  const page = boot({ body });
  await tick();
  const third = page.ui.buttons.find(button => button.getAttribute('data-account') === 'third');
  assert.equal(third.textContent, 'Third');
  third.listeners.click();
  await tick();
  assert.match(page.ui.viewing.textContent, /^Viewing Third quota/);
  assert.equal(page.ui.switchButton.textContent, 'Move everything now (restart) · Third');
  assert.equal(page.ui.switchButton.disabled, false);
});

test('the selected third label drives the default view, never a fixed personal default', async () => {
  const page = boot({ body: accounts({ selected: 'third', third: true }) });
  await tick();
  assert.equal(page.ui.current.textContent, 'Third');
  assert.equal(page.ui.identity.textContent, 'third@example.test · max');
  const third = page.ui.buttons.find(button => button.getAttribute('data-account') === 'third');
  assert.equal(third.getAttribute('aria-pressed'), 'true');
  assert.equal(third.getAttribute('data-active'), 'true');
  assert.equal(page.ui.personal.getAttribute('data-active'), 'false');
  assert.equal(page.ui.switchButton.disabled, false, 'restart may move older processes to the same default');
});

test('every non-active enrolled account is a Switch destination, without a three-account cap', async () => {
  const body = accounts({ third: true });
  body.accounts.push({ label: 'fourth-4', enrolled: true, identity: {} });
  body.labels.push('fourth-4');
  for (const label of ['work', 'third', 'fourth-4']) {
    const page = boot({ body, routes: [
      { status: 200, body },
      { status: 202, body: { operation: operation('waiting', label) } },
    ] });
    await tick();
    page.ui.buttons.find(button => button.getAttribute('data-account') === label).listeners.click();
    assert.equal(page.ui.switchButton.disabled, false, label);
    page.ui.switchButton.listeners.click();
    await tick();
    assert.equal(page.requests.find(request => request.method === 'POST').body.account, label);
  }
});

test('new enrollments appear on refresh and static labels absent from status stay hidden', async () => {
  const third = accounts({ third: true, selected: 'third' });
  const onlyThird = { ...third, accounts: third.accounts.filter(row => row.label === 'third'), labels: ['third'] };
  const page = boot({ routes: [{ status: 200, body: onlyThird }, { status: 200, body: third }] });
  await tick();
  assert.equal(page.ui.personal.hidden, true);
  assert.equal(page.ui.work.hidden, true);
  assert.equal(page.ui.current.textContent, 'Third');
  await page.api.get(page.ui.root).refresh(false);
  await tick();
  assert.equal(page.ui.personal.hidden, false);
  assert.equal(page.ui.work.hidden, false);
  assert.equal(page.ui.buttons.filter(button => button.getAttribute('data-account') === 'third').length, 1);
  page.ui.work.listeners.click();
  assert.equal(page.ui.switchButton.textContent, 'Move everything now (restart) · Work · work@example.test');
  assert.equal(page.ui.switchButton.disabled, false);
});

test('already selected says service unchecked and recovery-required exposes the same-ID command', async () => {
  const selected = boot({ body: accounts({ operation: { ...operation('active', 'personal'), alreadyActive: true,
    service: { state: 'unchecked' } } }) });
  await tick();
  assert.match(selected.ui.status.textContent, /already selected then; service not checked/);
  const required = boot({ body: accounts({ operation: { ...operation('recovery_required', 'work', 'Work selected; startup failed.'),
    recoverCommand: 'bash scripts/claude_restart.sh --recover op-1' } }) });
  await tick();
  assert.match(required.ui.status.textContent, /--recover op-1/);
  assert.equal(required.requests.filter(r => r.method === 'POST').length, 0);
});
