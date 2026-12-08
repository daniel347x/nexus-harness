// ↻ Manager App page-source helper (static/page-source.js), offline:
// iframe commit pinning (opcSource.frameUrl) and desktop / phone / iframe restart notice mounting.
const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');

const ps = require(path.join(__dirname, '../static/page-source.js'));

const C0 = '1'.repeat(40);
const C1 = '2'.repeat(40);
const N0 = '3'.repeat(40);
const N1 = '4'.repeat(40);

function element(tag) {
  const listeners = new Map();
  const node = {
    tagName: tag.toUpperCase(),
    id: '',
    attributes: {},
    children: [],
    hidden: false,
    textContent: '',
    className: '',
    title: '',
    style: {},
    parent: null,
    focused: false,
    setAttribute(k, v) { const s = String(v); this.attributes[k] = s; if (k === 'id') this.id = s; },
    getAttribute(k) { return k === 'id' ? (this.id || this.attributes[k] || null) : (this.attributes[k] ?? null); },
    append(...kids) { for (const k of kids) { k.parent = this; this.children.push(k); } },
    replaceChildren(...kids) { this.children = []; this.append(...kids); },
    after(other) { const list = this.parent.children; other.parent = this.parent; list.splice(list.indexOf(this) + 1, 0, other); },
    contains(target) { if (target === this) return true; return this.children.some(c => c.contains(target)); },
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of listeners.get(event.type) || []) fn(event); },
    focus() { this.focused = true; },
    getBoundingClientRect() { return { left: 120, bottom: 38 }; },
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
  if (shape === 'desktop' || shape === 'phone') {
    claude = element('div');
    claude.setAttribute('data-claude-login-header', '');
    header.append(claude);
  }
  const outside = element('main');
  const all = () => {
    const out = [];
    const walk = n => { out.push(n); n.children.forEach(walk); };
    walk(header);
    return out;
  };
  const win = {
    innerWidth: 1200,
    innerHeight: 800,
    addEventListener(type, fn) { if (!winListeners.has(type)) winListeners.set(type, []); winListeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of winListeners.get(event.type) || []) fn(event); },
  };
  const doc = {
    createElement: element,
    defaultView: win,
    activeElement: null,
    documentElement: { clientWidth: 1200, clientHeight: 800 },
    addEventListener(type, fn) { if (!docListeners.has(type)) docListeners.set(type, []); docListeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of docListeners.get(event.type) || []) fn(event); },
    querySelector(selector) {
      const m = selector.match(/^meta\[name="([^"]+)"\]$/);
      if (m) {
        if (!(m[1] in metas)) return null;
        const val = metas[m[1]];
        return { content: val, getAttribute(k) { return k === 'content' ? val : null; } };
      }
      if (selector.startsWith('#')) {
        const id = selector.slice(1);
        return all().find(n => n.id === id) || null;
      }
      const key = selector.slice(1, -1);
      return all().find(n => key in n.attributes) || null;
    },
  };
  return { doc, win, header, toggles, claude, outside };
}

test('frameUrl appends _c and _n from meta, preserves query/hash, is idempotent, and leaves URLs untouched without meta', () => {
  const { doc: noMeta } = makeDoc('desktop', {});
  assert.equal(ps.frameUrl('/glimpse.html', noMeta), '/glimpse.html');
  assert.equal(ps.frameUrl('/sessions?embedded=1', noMeta), '/sessions?embedded=1');

  const { doc: withMeta } = makeDoc('desktop', {
    'opc-companion-commit': C0,
    'opc-nexus-commit': N0,
  });
  assert.equal(ps.frameUrl('/glimpse.html', withMeta), `/glimpse.html?_c=${C0}&_n=${N0}`);
  assert.equal(ps.frameUrl('/sessions?embedded=1', withMeta), `/sessions?embedded=1&_c=${C0}&_n=${N0}`);
  assert.equal(ps.frameUrl('/glimpse.html?handle=abc#top', withMeta), `/glimpse.html?handle=abc&_c=${C0}&_n=${N0}#top`);
  const once = ps.frameUrl('/tokens.html?embedded=1&live=1', withMeta);
  assert.equal(ps.frameUrl(once, withMeta), once);
});

test('desktop mounts compact amber toggle right of #pane-toggles, expands overlay with details, and closes on toggle/outside/Escape/iframe blur', () => {
  const { doc: cleanDoc, header: cleanHeader } = makeDoc('desktop', {
    'opc-companion-commit': C0,
    'opc-nexus-commit': N0,
  });
  assert.equal(ps.mount(cleanDoc), null);
  assert.equal(cleanHeader.children.length, 2, 'no notice node when restart is not required');

  const files = [
    'transcription-pane/server.py',
    'scripts/program_cards.py',
    'scripts/oc_meta.py',
    'scripts/oc_seal_ledger.py',
    'transcription-pane/pane_program_cards.py',
  ];
  const { doc, win, header, toggles, outside } = makeDoc('desktop', {
    'opc-companion-commit': C0,
    'opc-nexus-commit': N0,
    'opc-page-restart-required': '1',
    'opc-latest-companion-commit': C1,
    'opc-latest-nexus-commit': N1,
    'opc-changed-server-files': files.join(','),
  });
  const mounted = ps.mount(doc);
  assert.ok(mounted);
  assert.equal(header.children.indexOf(mounted.box), header.children.indexOf(toggles) + 1);
  assert.match(mounted.box.className, /backup-warning-bar/);
  assert.equal(mounted.trigger.getAttribute('aria-expanded'), 'false');
  assert.equal(mounted.trigger.textContent, '↻ App restart needed ▾');
  assert.equal(mounted.panel.hidden, true);

  // Clicking trigger opens overlay and shows commits, up to 4 files + "and 1 more", and restart command.
  mounted.trigger.dispatchEvent({ type: 'click', stopPropagation() {} });
  assert.equal(mounted.trigger.getAttribute('aria-expanded'), 'true');
  assert.equal(mounted.trigger.textContent, '↻ App restart needed ▴');
  assert.equal(mounted.panel.hidden, false);
  const panelText = mounted.panel.text;
  assert.match(panelText, new RegExp(C0.slice(0, 8)));
  assert.match(panelText, new RegExp(C1.slice(0, 8)));
  assert.match(panelText, new RegExp(N0.slice(0, 8) + ' → ' + N1.slice(0, 8)));
  assert.match(panelText, /scripts\/program_cards\.py/);
  assert.match(panelText, /and 1 more/);
  assert.match(panelText, /transcription-pane\/start\.sh restart --max 1800/);

  // Outside click closes overlay.
  doc.dispatchEvent({ type: 'pointerdown', target: outside });
  assert.equal(mounted.panel.hidden, true);

  // Escape closes overlay and returns focus to trigger.
  mounted.setOpen(true);
  assert.equal(mounted.panel.hidden, false);
  doc.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {}, stopPropagation() {} });
  assert.equal(mounted.panel.hidden, true);
  assert.equal(mounted.trigger.focused, true);

  // Iframe focus blur closes overlay.
  mounted.setOpen(true);
  doc.activeElement = { tagName: 'IFRAME' };
  win.dispatchEvent({ type: 'blur' });
  assert.equal(mounted.panel.hidden, true);
});

test('phone /m mounts .claude-login-warning[data-login-mode="app-restart"] after [data-claude-login-header] and iframes mount nothing', () => {
  const { doc: phoneDoc, header: phoneHeader, claude } = makeDoc('phone', {
    'opc-companion-commit': C0,
    'opc-nexus-commit': N0,
    'opc-page-restart-required': '1',
    'opc-latest-companion-commit': C1,
    'opc-changed-server-files': 'scripts/program_cards.py',
  });
  const phoneMounted = ps.mount(phoneDoc);
  assert.ok(phoneMounted);
  assert.equal(phoneHeader.children.indexOf(phoneMounted.box), phoneHeader.children.indexOf(claude) + 1);
  assert.equal(phoneMounted.trigger, undefined);
  const row = phoneMounted.box.children[0];
  assert.equal(row.className, 'claude-login-warning');
  assert.equal(row.getAttribute('data-login-mode'), 'app-restart');
  assert.match(row.text, /scripts\/program_cards\.py/);
  assert.match(row.text, /transcription-pane\/start\.sh restart --max 1800/);

  // Iframe page (neither #pane-toggles nor [data-claude-login-header]): mounts nothing.
  const { doc: iframeDoc } = makeDoc('iframe', {
    'opc-companion-commit': C0,
    'opc-nexus-commit': N0,
    'opc-page-restart-required': '1',
    'opc-latest-companion-commit': C1,
    'opc-changed-server-files': 'scripts/program_cards.py',
  });
  assert.equal(ps.mount(iframeDoc), null);
});
