'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {inject} = require('./_app_metadata_fixture.cjs');

const STATIC = path.join(__dirname, '../static');
const readerJs = fs.readFileSync(path.join(STATIC, 'conversation-reader.js'), 'utf8');
const selectionJs = fs.readFileSync(path.join(STATIC, 'conversation-selection.js'), 'utf8');
const conversationJs = [
  'conversation-row.js', 'conversation.js', 'conversation-rounds.js',
].map(f => fs.readFileSync(path.join(STATIC, f), 'utf8')).join('\n');
const presenterJs = fs.readFileSync(path.join(STATIC, 'conversation-presenter.js'), 'utf8');
const sharedJs = fs.readFileSync(path.join(__dirname, '../../chrome-extension/codenomad-session-watcher/tool-record-text.js'), 'utf8');
const coreJs = fs.readFileSync(path.join(__dirname, '../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'), 'utf8');
const sessionsJs = fs.readFileSync(path.join(STATIC, 'sessions.js'), 'utf8');
const sessionsHtml = fs.readFileSync(path.join(STATIC, 'sessions.html'), 'utf8');
const toolInspectorJs = fs.readFileSync(path.join(STATIC, 'tool-inspector.js'), 'utf8');

function makeFixture({metaOverride = null, cardsPayload = null} = {}) {
  const elements = new Map();
  class Node {
    constructor(tag = 'div') {
      this.tag = tag;
      this.children = [];
      this.parentNode = null;
      this.dataset = {};
      this.attributes = {};
      this.scrollTop = 0;
      this.clientHeight = 200;
      this.hidden = false;
      this.value = '';
      this.content = '';
      this.className = '';
      this.style = {setProperty: (k, v) => { this.attributes[k] = v; }};
      const classes = new Set();
      this.classList = {
        add: (...ks) => ks.forEach(k => classes.add(k)),
        remove: (...ks) => ks.forEach(k => classes.delete(k)),
        contains: k => classes.has(k),
        toggle: (k, v) => {
          const on = v === undefined ? !classes.has(k) : !!v;
          on ? classes.add(k) : classes.delete(k);
          return on;
        },
      };
    }
    set textContent(v) { this.content = String(v ?? ''); this.replaceChildren(); }
    get textContent() { return this.content + this.children.map(c => c.textContent).join(''); }
    append(...nodes) {
      for (const n of nodes) {
        if (!n) continue;
        if (typeof n === 'string') { this.content += n; continue; }
        if (n.tag === 'fragment') { this.append(...[...n.children]); continue; }
        n.remove();
        n.parentNode = this;
        this.children.push(n);
      }
    }
    insertBefore(node, ref) {
      if (ref == null) { this.append(node); return node; }
      const idx = this.children.indexOf(ref);
      if (idx < 0) { this.append(node); return node; }
      node.remove();
      this.children.splice(idx, 0, node);
      node.parentNode = this;
      return node;
    }
    prepend(node) { node.remove(); node.parentNode = this; this.children.unshift(node); }
    replaceChildren(...nodes) {
      for (const c of this.children) c.parentNode = null;
      this.children = [];
      this.append(...nodes);
    }
    remove() {
      if (this.parentNode) {
        const i = this.parentNode.children.indexOf(this);
        if (i >= 0) this.parentNode.children.splice(i, 1);
        this.parentNode = null;
      }
    }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return this.attributes[k] ?? null; }
    removeAttribute(k) { delete this.attributes[k]; }
    toggleAttribute(k, f) { const on = f === undefined ? this.getAttribute(k) == null : !!f; on ? this.setAttribute(k, '') : this.removeAttribute(k); return on; }
    addEventListener() {}
    removeEventListener() {}
    hidePopover() {}
    matches() { return false; }
    contains(other) {
      let cur = other;
      while (cur) { if (cur === this) return true; cur = cur.parentNode; }
      return false;
    }
    closest() { return null; }
    getBoundingClientRect() { return {top: 0, bottom: 100, height: 100}; }
    _walk(pred, out = []) {
      for (const c of this.children) {
        if (pred(c)) out.push(c);
        c._walk(pred, out);
      }
      return out;
    }
    querySelectorAll(sel) {
      if (sel.startsWith('.')) {
        const cls = sel.slice(1);
        return this._walk(n => n.className.split(/\s+/).includes(cls) || n.classList.contains(cls));
      }
      if (sel.startsWith('#')) {
        const id = sel.slice(1);
        return this._walk(n => n.id === id);
      }
      return this._walk(n => n.tag === sel);
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  }
  const body = new Node('body');
  const el = id => {
    if (!elements.has(id)) {
      const found = body.querySelector('#' + id);
      if (found) return found;
      const n = new Node();
      n.id = id;
      elements.set(id, n);
    }
    return elements.get(id);
  };
  const doc = {
    hidden: false,
    body,
    documentElement: new Node('html'),
    getElementById: id => body.querySelector('#' + id) || el(id),
    createElement: tag => new Node(tag),
    createTextNode: text => { const n = new Node('#text'); n.content = String(text ?? ''); return n; },
    createDocumentFragment: () => new Node('fragment'),
    querySelector: sel => body.querySelector(sel),
    querySelectorAll: sel => body.querySelectorAll(sel),
    addEventListener() {},
    removeEventListener() {},
    defaultView: {
      location: {origin: 'http://127.0.0.1:9911', search: ''},
      addEventListener() {},
    },
  };
  const ctx = {
    TextEncoder, TextDecoder, AbortController, URLSearchParams, Response, Date,
    setTimeout: () => 0, clearTimeout() {}, setInterval() {},
    BroadcastChannel: class { postMessage() {} },
    fetch: async url => {
      if (url.startsWith('/api/program-cards') && cardsPayload) {
        return new Response(JSON.stringify(cardsPayload));
      }
      return new Response(JSON.stringify({schemaVersion: 1, backend: 'claude', sessions: [], hasMore: false, status: 'complete'}));
    },
  };
  const realMeta = inject(ctx);
  if (metaOverride) {
    const merged = {...realMeta, ...metaOverride};
    ctx.opcAppMetadata = {get: () => merged, ready: async () => merged, ...merged};
  }
  vm.runInNewContext(
    readerJs + '\n' + conversationJs + '\n' + sharedJs + '\n' + coreJs + '\n' + presenterJs + '\n' + selectionJs + '\n' + sessionsJs,
    ctx,
  );
  ctx.document = doc;
  const api = ctx.opcClaudeHistory.create(doc);
  return {api, doc, body};
}

test('sessions.js filters structured owed.items to state===open of ANY owner and formats labels via opcAppMetadata', () => {
  const {api, body} = makeFixture({
    metaOverride: {
      note_parts: {labels: {dan: 'Dan-Meta', summary: 'Summary'}},
      standing_agents: [{id: 'allocator', name: 'Allocator-Meta', status_words: ['covering']}],
      stamp_rows: {
        roles: [
          {seat_role_id: 'manager', display_label: 'Manager-Meta', display_group: 'manager'},
          {seat_role_id: 'conductor', display_label: 'Conductor-Meta', display_group: 'conductor'},
        ],
        role_colors: {},
      },
    },
  });
  const now = 1797085000;
  const progOpenMixed = {
    core: 'PROGA1',
    root: '[ap:PROGA1]',
    title: 'Program with open manager + closed dan owed',
    kind: 'full',
    group: 'forgettable',
    reason: 'done; nothing owed to Dan',
    starred: true,
    updated_at: now,
    purpose: {text: 'Ship clean cutover', at: now - 300, by: 'Manager', rev: 1},
    result: {text: 'Done', at: now - 100, by: 'Conductor -001', state: 'done'},
    owed: {
      at: now - 50,
      items: [
        {id: 'o1', text: 'already closed item', owners: ['dan'], state: 'closed', action_kind: 'action', urgency: 'normal'},
        {id: 'o2', text: 'check manager queue', owners: ['manager'], state: 'open', action_kind: 'action', urgency: 'normal'},
        {id: 'o3', text: 'approve rollout together', owners: ['dan', 'manager'], state: 'open', action_kind: 'decision', urgency: 'high'},
        {id: 'o4', text: 'rebalance pool', owners: ['allocator'], state: 'open', action_kind: 'action', urgency: 'normal'},
      ],
    },
  };
  const progClosedOnly = {
    core: 'PROGB2',
    root: '[ap:PROGB2]',
    title: 'Program with only closed owed items',
    kind: 'quick',
    group: 'forgettable',
    reason: 'done; nothing owed',
    starred: true,
    purpose: {text: 'Quick check', at: now - 200, by: 'Manager', rev: 1},
    result: {text: 'All green', at: now - 100, by: 'Conductor -001', state: 'done'},
    owed: {
      items: [
        {id: 'c1', text: 'finished review', owners: ['dan'], state: 'done', action_kind: 'action', urgency: 'normal'},
      ],
    },
  };
  api.state.seals.data = {sealed: {}, reopened: [], queue: {paused: null, entries: []}};
  api.state.cards.data = {
    schemaVersion: 1,
    as_of: now,
    groups: [{key: 'needs_you', programs: [progOpenMixed, progClosedOnly]}],
  };
  api.state.cards.byCore.set('PROGA1', progOpenMixed);
  api.state.cards.byCore.set('PROGB2', progClosedOnly);
  api.openProgramCards(null);

  const cards = body.querySelectorAll('.program-card');
  assert.equal(cards.length, 2);

  const cardA = cards.find(c => c.dataset.core === 'PROGA1');
  const textA = cardA.textContent;
  assert.ok(!textA.includes('already closed item'), 'closed owed item must be hidden');
  assert.ok(textA.includes('Manager-Meta: check manager queue'), 'manager-only open item must display using metadata label');
  assert.ok(textA.includes('Dan-Meta + Manager-Meta: approve rollout together'), 'joint owners must format via metadata');
  assert.ok(textA.includes('Allocator-Meta: rebalance pool'), 'standing agent owner must format via metadata');
  assert.ok(!textA.includes('from Workflowy'), 'stale from Workflowy caption must be dropped');
  assert.ok(cardA.querySelector('.program-card-source').textContent.startsWith('updated '), 'source caption should show updated clock');
  const buttonsA = cardA.querySelectorAll('button').map(b => b.textContent);
  assert.ok(buttonsA.includes('Accept it') && buttonsA.includes('Just stop it'), 'open owed item selects Accept it / Just stop it');

  const cardB = cards.find(c => c.dataset.core === 'PROGB2');
  const textB = cardB.textContent;
  assert.ok(!textB.includes('finished review'), 'closed item must be excluded');
  const partsB = cardB.querySelectorAll('.program-card-part');
  const owedPartB = partsB.find(p => p.querySelector('h3')?.textContent === 'Owed');
  assert.equal(owedPartB.querySelector('.program-card-text').textContent, 'none');
  const buttonsB = cardB.querySelectorAll('button').map(b => b.textContent);
  assert.ok(buttonsB.includes('Seal & clear'), 'closed-only owed items treat card as nothing owed');
});

test('sessions.js formats real app_metadata.build_metadata() owed owners cleanly without hardcoding', () => {
  const {api} = makeFixture();
  assert.equal(
    api.formatOwedItem({owners: ['dan'], state: 'open', text: 'choose rollout'}),
    'Dan: choose rollout',
  );
  assert.equal(
    api.formatOwedItem({owners: ['dan', 'manager'], state: 'open', text: 'review together'}),
    'Dan + Manager: review together',
  );
  assert.equal(
    api.formatOwedItem({owners: ['allocator'], state: 'open', text: 'rebalance'}),
    'Allocator: rebalance',
  );
  assert.equal(
    api.formatOwedItem({owners: ['unlisted_actor'], state: 'open', text: 'raw fallback'}),
    'unlisted_actor: raw fallback',
  );
});

test('sessions.js renders server-projected row.wait (cc-, ses_, agy-), row.wake, and row.display.shortTitle', () => {
  const {api} = makeFixture();
  const row = {
    source: 'host',
    executionId: 'agy-11111111-1111-4111-8111-111111111111',
    uuid: '11111111-1111-4111-8111-111111111111',
    title: '[ap:TE5SN4]-001 ▸ ⚡ quick worker · raw title',
    display: {shortTitle: 'Projected Short Title'},
    liveState: {
      wait: [
        {kind: 'doorbell', target_session_id: 'agy-22222222-2222-4222-8222-222222222222', blocking: false, started_at: 1797085000},
        {kind: 'doorbell', target_session_id: 'ses_abc123456789', blocking: false, started_at: 1797085000},
        {kind: 'doorbell', target_session_id: 'cc-33333333-3333-4333-8333-333333333333', blocking: false, started_at: 1797085000},
      ],
      wake: {kind: 'oc_seat_wait', status: 'in_wake', summary: 'waiting on agy helper'},
    },
  };
  assert.equal(api.displayName(row), 'Projected Short Title');
  const waits = api.waitsOf(row);
  assert.equal(waits.length, 3);
  assert.deepEqual(waits.map(w => w.target_session_id), [
    'agy-22222222-2222-4222-8222-222222222222',
    'ses_abc123456789',
    'cc-33333333-3333-4333-8333-333333333333',
  ]);
  assert.equal(waits[0].wake.status, 'in_wake');
  assert.match(api.waitDescription(waits[0]), /waits on/);
});

test('D-62 V2 Leg 9 direct-mount boundary is preserved alongside T3-P2b metadata bootstrap', () => {
  assert.match(sessionsJs, /\bfunction wireV2Direct\b/);
  assert.doesNotMatch(sessionsJs, /\bresumeV1Conversation\b/);
  assert.doesNotMatch(sessionsJs, /v2-conversation-frame|v2-rounds-frame/);
  assert.match(toolInspectorJs, /\bfunction showV2Tool\b/);
  assert.match(sessionsHtml, /\/app-metadata\.js/);
  assert.match(sessionsHtml, /data-opc-defer/);
  assert.match(sessionsHtml, /\/v2\/v2-widgets\.css/);
  assert.match(sessionsHtml, /id="v2-conv-host"/);
  assert.match(sessionsHtml, /id="v2-rounds-host"/);
  assert.match(sessionsHtml, /\/v2\/v2-conversation-core\.js/);
  assert.doesNotMatch(sessionsHtml, /v2-conversation-frame|v2-rounds-frame/);
});
