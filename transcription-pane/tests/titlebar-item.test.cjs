// 🧬 The one compact title-bar item (static/titlebar-item.js), offline: the shared mount every item uses.
// No fetch, no real timer, no browser: a small DOM double, injected readers, and the real style.css rules read from disk.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const STATIC = path.join(__dirname, '../static');
const shared = require(path.join(STATIC, 'titlebar-item.js'));
const ps = require(path.join(STATIC, 'page-source.js'));
const box = require(path.join(STATIC, 'backup-warning.js'));
const native = require(path.join(STATIC, 'native-warning.js'));

const C0 = '1'.repeat(40);
const C1 = '2'.repeat(40);
const N0 = '3'.repeat(40);
const T0 = Date.UTC(2026, 11, 8, 12, 0);
const MIN = 60 * 1000;
const RED = { ok: true, backup: { ok: true, state: 'red', problems: ['no good run for 52 min (limit 45 min)'] },
  history: { ok: true, captureState: 'ok' } };
const NATIVE = { ok: true, reading: { schema: 1, at: T0 / 1000, inventory: 'abc123', items: [
  { key: 'service:manager-app', kind: 'service', say: 'The Manager App holds 8 name(s) its declaration does not account for.' }],
  unread: [], runtimes: {} } };

function matches(node, selector) {
  if (selector.startsWith('[')) return selector.slice(1, -1) in node.attributes;
  if (selector.startsWith('.')) return String(node.className).split(' ').includes(selector.slice(1));
  return node.tagName === selector.toUpperCase();
}

function element(tag) {
  const listeners = new Map();
  const node = {
    tagName: tag.toUpperCase(), id: '', attributes: {}, children: [], hidden: false, textContent: '',
    className: '', title: '', style: {}, parent: null, focused: false,
    setAttribute(k, v) { const s = String(v); this.attributes[k] = s; if (k === 'id') this.id = s; },
    getAttribute(k) { return k === 'id' ? (this.id || this.attributes[k] || null) : (this.attributes[k] ?? null); },
    append(...kids) { for (const k of kids) { k.parent = this; this.children.push(k); } },
    replaceChildren(...kids) { this.children = []; this.append(...kids); },
    after(other) { const list = this.parent.children; other.parent = this.parent; list.splice(list.indexOf(this) + 1, 0, other); },
    contains(target) { if (target === this) return true; return this.children.some(c => c.contains(target)); },
    querySelector(selector) {
      for (const child of this.children) {
        if (matches(child, selector)) return child;
        const found = child.querySelector(selector);
        if (found) return found;
      }
      return null;
    },
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of listeners.get(event.type) || []) fn(event); },
    click() { this.dispatchEvent({ type: 'click', target: this, stopPropagation() {} }); },
    focus() { this.focused = true; },
    getBoundingClientRect() { return { left: 120, right: 300, top: 6, bottom: 38, width: 180, height: 26 }; },
    get text() { return [this.textContent, ...this.children.map(c => c.text)].join(' ').trim(); },
  };
  return node;
}

function makeDoc(shape, metas = {}) {
  const docListeners = new Map();
  const winListeners = new Map();
  const header = element('header');
  header.setAttribute('id', shape === 'phone' ? 'm-top' : 'top');
  let toggles = null;
  let claude = null;
  if (shape === 'desktop') {
    toggles = element('span');
    toggles.setAttribute('id', 'pane-toggles');
    header.append(toggles);
  }
  if (shape !== 'iframe') {
    claude = element('div');
    claude.setAttribute('data-claude-login-header', '');
    header.append(claude);
  }
  const outside = element('main');
  const all = () => { const out = []; const walk = n => { out.push(n); n.children.forEach(walk); }; walk(header); return out; };
  const win = {
    innerWidth: 1400, innerHeight: 900,
    addEventListener(type, fn) { if (!winListeners.has(type)) winListeners.set(type, []); winListeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of winListeners.get(event.type) || []) fn(event); },
  };
  const doc = {
    createElement: element,
    defaultView: win,
    activeElement: null,
    documentElement: { clientWidth: 1400, clientHeight: 900 },
    addEventListener(type, fn) { if (!docListeners.has(type)) docListeners.set(type, []); docListeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of docListeners.get(event.type) || []) fn(event); },
    querySelector(selector) {
      const meta = selector.match(/^meta\[name="([^"]+)"\]$/);
      if (meta) {
        if (!(meta[1] in metas)) return null;
        const value = metas[meta[1]];
        return { content: value, getAttribute: k => (k === 'content' ? value : null) };
      }
      if (selector.startsWith('#') && !selector.startsWith('[')) {
        const id = selector.slice(1);
        return all().find(n => n.id === id) || null;
      }
      return all().find(n => matches(n, selector)) || null;
    },
  };
  return { doc, win, header, toggles, claude, outside };
}

const metas = () => ({
  'opc-companion-commit': C0, 'opc-nexus-commit': N0, 'opc-page-restart-required': '1',
  'opc-latest-companion-commit': C1,
});

// Every item mounted on one page, in the order index.html's script tags load them, each with an inert reader.
// The backup item is driven to its five unbroken red minutes so its box is genuinely shown, as it is in the App.
async function mountAll(doc) {
  const pageSource = ps.mount(doc);
  const clock = { at: T0 };
  const backup = box.mount(doc, { fetchJson: async () => RED, now: () => clock.at, every: () => 0,
    later: () => 0, cancel: () => {} });
  const nativeItem = native.mountNativeWarning(doc, { fetchJson: async () => NATIVE, every: () => 0 });
  for (let m = 0; m <= 5; m++) { clock.at = T0 + m * MIN; await backup.poll(); }
  await new Promise(r => setImmediate(r));
  return { pageSource, backup, native: nativeItem };
}

const nextOf = (header, node) => header.children[header.children.indexOf(node) + 1];

test('the three items mount in page source → backup → runtime compatibility order, right of #pane-toggles, sharing one set of classes', async () => {
  const { doc, header, toggles } = makeDoc('desktop', metas());
  const { pageSource, backup, native: nativeItem } = await mountAll(doc);
  assert.equal(nextOf(header, toggles), pageSource.box, 'page source first, right after the pane toggles');
  assert.equal(nextOf(header, pageSource.box), backup.box);
  assert.equal(nextOf(header, backup.box), nativeItem.box, 'runtime compatibility last, never between two others');
  for (const item of [pageSource, backup, nativeItem]) assert.equal(item.box.className, 'backup-warning backup-warning-bar');
  for (const [item, key] of [[pageSource, 'page-source'], [backup, 'backup-warning'], [nativeItem, 'native-warning']]) {
    assert.equal(item.box.getAttribute('data-' + key), '', key + ' box attribute');
    assert.equal(item.trigger.getAttribute('data-' + key + '-toggle'), '', key + ' trigger attribute');
    assert.equal(item.panel.getAttribute('data-' + key + '-panel'), '', key + ' panel attribute');
    assert.equal(item.panel.id, key + '-panel');
    assert.equal(item.panel.getAttribute('role'), 'region');
    assert.ok(item.panel.getAttribute('aria-label'));
    assert.equal(item.trigger.getAttribute('aria-controls'), key + '-panel');
    assert.equal(item.trigger.getAttribute('aria-expanded'), 'false');
    assert.equal(item.trigger.className, 'mini backup-warning-toggle');
  }
  assert.equal(pageSource.box.getAttribute('data-page-source'), '', 'the page-source box standardizes on data-page-source');
  assert.equal(pageSource.box.hidden, false, 'page source shows eagerly');
  assert.equal(backup.box.hidden, false, 'the backup item is shown by its own five minutes');
  assert.equal(nativeItem.box.hidden, false, 'runtime compatibility shows at its first good reading with items');
  assert.equal(pageSource.panel.hidden && backup.panel.hidden && nativeItem.panel.hidden, true, 'every overlay starts closed');
  assert.equal(shared.mount(doc, { key: 'page-source', closedText: 'a', openText: 'b', closedTitle: 'c', openTitle: 'd', label: 'e' }), null,
    'one box per key per page');
});

test('each item opens and closes its own overlay, with its own panel and its own open state', async () => {
  const { doc } = makeDoc('desktop', metas());
  const { pageSource, backup, native: nativeItem } = await mountAll(doc);
  pageSource.trigger.click();
  assert.equal(pageSource.panel.hidden, false);
  assert.equal(backup.panel.hidden, true);
  assert.equal(nativeItem.panel.hidden, true);
  assert.equal(pageSource.trigger.getAttribute('aria-expanded'), 'true');
  assert.equal(pageSource.trigger.textContent, '↻ App restart needed ▴');
  backup.trigger.click();
  assert.equal(backup.panel.hidden, false);
  assert.equal(pageSource.panel.hidden, false, 'each item keeps its own open state; opening one is not the other\'s business');
  assert.equal(backup.trigger.textContent, '💾 Backup needs attention ▴');
  nativeItem.trigger.click();
  assert.equal(nativeItem.panel.hidden, false);
  assert.equal(nativeItem.trigger.textContent, '🧬 Runtime compatibility needs review ▴');
  assert.match(nativeItem.panel.text, /Runtime compatibility needs review/);
  assert.equal(nativeItem.panel.querySelector('code').textContent, 'oc.sh native status');
  // Clicking the trigger again closes only that item.
  backup.trigger.click();
  assert.equal(backup.panel.hidden, true);
  assert.equal(backup.trigger.getAttribute('aria-expanded'), 'false');
  assert.equal(backup.trigger.textContent, '💾 Backup needs attention ▾');
  assert.equal(pageSource.panel.hidden, false);
  assert.equal(nativeItem.panel.hidden, false);
});

test('the one copy of positionPanel is here, and style.css keeps the fixed overlay and the one-line compact item', () => {
  const files = fs.readdirSync(STATIC).filter(f => f.endsWith('.js'));
  const owners = files.filter(f => fs.readFileSync(path.join(STATIC, f), 'utf8').includes('function positionPanel'));
  assert.deepEqual(owners, ['titlebar-item.js'], 'NP6: the mount is the only copy');
  const css = fs.readFileSync(path.join(STATIC, 'style.css'), 'utf8');
  assert.match(css, /\.backup-warning-bar \{[^}]*display: inline-flex/, 'the box sits on the one header row');
  assert.match(css, /\.backup-warning-bar\[hidden\], \.backup-warning-panel\[hidden\] \{ display: none; \}/);
  assert.match(css, /\.backup-warning-toggle \{[^}]*white-space: nowrap;[^}]*overflow: hidden;[^}]*text-overflow: ellipsis;/);
  assert.match(css, /\.backup-warning-panel \{\n\s*position: fixed;/, 'the expanded row is an overlay out of flow');
});

test('/m: no trigger and no panel, the row mounts inside the box after [data-claude-login-header]', async () => {
  const { doc, header, claude } = makeDoc('phone', metas());
  const { pageSource, backup, native: nativeItem } = await mountAll(doc);
  assert.equal(nextOf(header, claude), pageSource.box);
  assert.equal(nextOf(header, pageSource.box), backup.box);
  assert.equal(nextOf(header, backup.box), nativeItem.box);
  for (const item of [pageSource, backup, nativeItem]) {
    assert.equal(item.box.className, 'claude-login-header backup-warning');
    assert.equal(item.trigger, undefined, 'the phone mount omits the trigger (undefined, never null)');
    assert.equal(item.panel, undefined, 'the phone mount omits the panel');
    assert.equal(item.box.children.length, 1, 'the row is mounted directly in the box');
  }
  const raw = shared.mount(doc, { key: 'probe', closedText: 'a', openText: 'b', closedTitle: 'c', openTitle: 'd', label: 'e' });
  assert.equal(raw.trigger, undefined);
  assert.equal(raw.panel, undefined);
  assert.equal(raw.setOpen(true), undefined, 'setOpen stays callable on /m and does nothing without a panel');
  assert.equal(pageSource.box.children[0].getAttribute('data-login-mode'), 'app-restart');
  assert.equal(nativeItem.box.children[0].getAttribute('data-login-mode'), 'native-surface');
});

test('no anchor, or a key already on the page, mounts nothing', () => {
  const { doc } = makeDoc('iframe');
  const params = { closedText: 'a', openText: 'b', closedTitle: 'c', openTitle: 'd', label: 'e' };
  assert.equal(shared.mount(doc, { key: 'probe', ...params }), null);
  const { doc: desktop } = makeDoc('desktop', metas());
  assert.ok(shared.mount(desktop, { key: 'probe', ...params }));
  assert.equal(shared.mount(desktop, { key: 'probe', ...params }), null);
});

test('/m: an item that names a button of the page mounts its row in a modal that button opens, nothing in the header', () => {
  const { doc, header } = makeDoc('phone');
  const button = element('button'), caption = element('span');
  button.setAttribute('data-probe-open', '');
  caption.setAttribute('data-titlebar-caption', '');
  button.append(caption);
  header.append(button);
  doc.body = element('body');
  const make = doc.createElement;
  doc.createElement = tag => {
    const node = make(tag);
    if (tag === 'dialog') Object.assign(node, { open: false, showModal() { this.open = true; },
      close() { this.open = false; this.dispatchEvent({ type: 'close', target: this }); } });
    return node;
  };
  const params = { key: 'probe', closedText: 'a', openText: 'b', closedTitle: 'c', openTitle: 'd', label: 'Probe status', sheetTrigger: '[data-probe-open]' };
  const before = header.children.length, item = shared.mount(doc, params);
  assert.equal(header.children.length, before, 'no row in the header');
  assert.equal(item.box.parent, doc.body);
  assert.equal(item.trigger, button);
  const row = element('div');
  item.show(row);
  assert.equal(item.box.open, false, 'a repaint never opens it');
  assert.equal(item.panel.children[0], row);
  item.setCaption('Holding · 2');
  assert.equal(caption.textContent, 'Holding · 2');
  button.click();
  assert.equal(item.box.open, true);
  assert.equal(button.getAttribute('aria-expanded'), 'true');
  item.box.dispatchEvent({ type: 'click', target: row });
  assert.equal(item.box.open, true, 'a tap inside leaves it open');
  item.box.dispatchEvent({ type: 'click', target: item.box });
  assert.equal(item.box.open, false, 'a tap on the backdrop closes it');
  assert.equal(button.getAttribute('aria-expanded'), 'false');
  // The desktop ignores sheetTrigger: the same compact button and overlay as every other item.
  const { doc: desktop } = makeDoc('desktop');
  const compact = shared.mount(desktop, params);
  assert.equal(compact.box.className, 'backup-warning backup-warning-bar');
  assert.equal(compact.setCaption, undefined);
});
