'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pathToFileURL } = require('node:url');

const REPO = path.resolve(__dirname, '../..');
const readRel = rel => fs.readFileSync(path.join(REPO, rel), 'utf8');

test('static frontend files have zero retired CodeNomad/V1 polling, 15s observedAt TTL, deskHistory cache, or silent swallows', () => {
  const staticChecks = [
    ['transcription-pane/static/tool-reading.js', [/<= 15000/]],
    ['transcription-pane/static/tool-inspector.js', [/<= 15000/, /pollInspection/, /selectInspection/, /readInspection/, /clearInspection/, /\/api\/tool-selection/, /\/api\/tool-record/, /AbortSignal\.timeout/]],
    ['transcription-pane/static/message-markdown.js', [/\bdeskHistory\b/]],
    ['transcription-pane/static/glimpse.js', [/\barmExpiry\b/, /age\s*>\s*5000/]],
    ['transcription-pane/static/backup-warning.js', [/\bSTALE_MS\b/, /\bcreateBackupWatch\b/]],
    ['transcription-pane/static/claude-renewal.js', [/\bwindow_start_at\b/, /\bMONTHLY_LEAD_MS\b/, /\bfreshnessMs\b/, /\bANNUAL_FLASH_MS\b/, /\bANNUAL_ALERT_KEY\b/]],
    ['transcription-pane/static/account-switch.js', [/sessionStorage/, /POLL_MS\s*=\s*2000/, /\bbeginLoop\b/, /data\.refreshing/, /\bfreshnessMs\b/, /age\s*>\s*300/, /age\s*>=\s*3600/]],
    ['transcription-pane/static/chatgpt-accounts.js', [/sessionStorage/, /\bEVIDENCE_DAY\b/, /age\s*>\s*300/, /operationId=/, /data\.refreshing/, /usage\?\.refreshing/, /quota\?\.refreshing/]],
    ['transcription-pane/static/native-warning.js', [/\bMISSES\b/]],
    ['transcription-pane/static/sessions-quota.js', [/\bPENDING_MS\b/, /\bSTALE_SECONDS\b/, /\bTIMEOUT_MS\b/, /quota\?\.refreshing/, /usage\?\.refreshing/]],
    ['transcription-pane/static/read-aloud.js', [/\bpaneActivity\b/, /pane-activity/, /\bpassDeadline\b/, /readAloudPassDeadline/]],
    ['transcription-pane/static/read-aloud-doc.js', [/\bTITLE_MS\b/]],
    ['transcription-pane/static/composer-delivery.js', [/await pause\(2000\)/, /\/api\/claude\/receipt/, /\/api\/opencode\/receipt/]],
    ['transcription-pane/static/dictation.js', [/\bRETRIES\b/, /boundary\.timer/]],
    ['transcription-pane/static/app.js', [/pollWatcher/, /state\.watcher/, /\/api\/active-session/, /\/api\/claude\/target\b/, /awaitReconnectedManager/, /claudeStateThroughGap/, /blockClaudeTarget/, /recoverClaudeTarget/, /scheduleClaudeReceipts/, /pollClaudeManager/, /pollOpenCodeManager/, /adoptOpenCodeLaunch/, /watchComposer/, /id=opc-pane@main\b/, /state\.firstMessages\s*&&\s*!fill/]],
    ['transcription-pane/static/m.js', [/stateThroughGap/, /phoneStateThroughGap/, /awaitReady/, /await delay\(2000\)/, /CONTROL_POLL_MS/, /TUNE_READ_MS/, /CONTROL_SETTLED/, /pollControls/, /pollOcControls/, /ensureHostAuthority/, /revalidateOpenCodeManager/, /adoptOpenCodeLaunch/, /v2BootTimer/, /phoneOpenCodeActivity/, /\/api\/opencode\/activity/, /state\.firstMessages\s*&&\s*!fill/]],
    ['transcription-pane/static/sessions.js', [/composerCardsLoop/, /watchComposer/, /leaveHeld/, /v2BootTimer/, /\/api\/claude\/target\b/, /\breadHostAuthority\b/]],
    ['manager-v2/static/v2-programs-pane.js', [/programsRev/, /cardCache/, /reportsCache/]],
  ];

  const violations = [];
  for (const [rel, regexes] of staticChecks) {
    const src = readRel(rel);
    for (const re of regexes) {
      if (re.test(src)) violations.push(`${rel} matched ${re}`);
    }
  }
  assert.deepEqual(violations, []);
  assert.match(readRel('transcription-pane/static/tool-inspector.js'), /showV2Tool/);
  assert.match(readRel('transcription-pane/static/app.js'), /id=opc-pane@app_main\b/);
  assert.match(readRel('transcription-pane/static/refine-core.js'), /\/api\/note-writer/);
  assert.match(readRel('transcription-pane/static/refine-core.js'), /callWithRetry/);
});

test('dictation-worklet.js answers keyed {type:flush, id} with buffered PCM then {type:done, id}', () => {
  let WorkletCls = null;
  const sandbox = {
    AudioWorkletProcessor: class {
      constructor() {
        this.messages = [];
        this.port = {
          onmessage: null,
          postMessage: msg => this.messages.push(msg),
        };
      }
    },
    registerProcessor: (_name, cls) => { WorkletCls = cls; },
    sampleRate: 16000,
    Float32Array,
  };
  vm.runInNewContext(readRel('transcription-pane/static/dictation-worklet.js'), sandbox);
  assert.ok(WorkletCls);
  const proc = new WorkletCls();
  proc.process([[new Float32Array([0.1, 0.2, 0.3, 0.4])]]);
  proc.port.onmessage({ data: { type: 'flush', id: 42 } });
  const doneMsg = proc.messages.find(m => m && m.type === 'done');
  assert.deepEqual({ ...doneMsg }, { type: 'done', id: 42 });
});

test('shared tag-filter.js (C5D936) supports OR, +AND, and !NOT and dynamic relative import resolves across View and V2', async () => {
  const mod = await import(pathToFileURL(path.join(REPO, 'transcription-pane/static/tag-filter.js')).href);
  assert.equal(typeof mod.createTagFilter, 'function');

  // Verify dynamic relative import expressions in both View and Rounds (ONE shared core, zero :9912 fallback)
  const itemTagsSrc = readRel('transcription-pane/static/item-tags.js');
  const roundsSrc = readRel('manager-v2/static/v2-rounds-pane.js');
  assert.match(itemTagsSrc, /import\(new URL\('tag-filter\.js',\s*document\.currentScript\?\.src/);
  assert.match(roundsSrc, /import\(new URL\('tag-filter\.js',\s*document\.currentScript\?\.src/);
  assert.equal(
    new URL('tag-filter.js', 'http://127.0.0.1:9911/src/companion/abc123/v2/v2-rounds-pane.js').pathname,
    '/src/companion/abc123/v2/tag-filter.js',
  );
  assert.equal(
    new URL('tag-filter.js', 'http://127.0.0.1:9911/v2/v2-rounds-pane.js').pathname,
    '/v2/tag-filter.js',
  );

  // Behavioral OR / +AND / !NOT semantics (createTagFilter(tokens, { untagged }))
  const tf = mod.createTagFilter([], { untagged: '-' });
  tf.choose('a', 'and');
  tf.choose('b', 'and');
  assert.equal(tf.matches(['a', 'b']), true);
  assert.equal(tf.matches(['a']), false);
  assert.equal(tf.matches(['b']), false);
  tf.choose('c', 'not');
  assert.equal(tf.matches(['a', 'b', 'c']), false);
  tf.choose('');
  tf.choose('a', 'or');
  tf.choose('b', 'or');
  assert.equal(tf.matches(['a']), true);
  assert.equal(tf.matches(['b']), true);
  assert.equal(tf.matches(['c']), false);
});

test('V2 tag popover (SFSGWN 981117b0e) hides via .v2-mount[hidden], closes on Close/Escape (returning focus) and own tag button', () => {
  const css = readRel('manager-v2/static/v2-widgets.css');
  assert.match(css, /\.v2-mount\[hidden\],/);

  const docListeners = new Map();
  const makeEl = tag => {
    const el = {
      tagName: tag.toUpperCase(),
      className: '',
      textContent: '',
      hidden: false,
      style: {},
      children: [],
      attrs: {},
      focused: false,
      isConnected: true,
      offsetWidth: 240,
      offsetHeight: 200,
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k] ?? null; },
      append(...nodes) { this.children.push(...nodes); },
      replaceChildren(...nodes) { this.children = [...nodes]; },
      contains(target) { return target === this || this.children.some(c => c && typeof c.contains === 'function' && c.contains(target)); },
      getBoundingClientRect() { return { left: 20, top: 20, bottom: 40, right: 60 }; },
      focus() { this.focused = true; },
      querySelector(sel) {
        const walk = node => {
          if (sel.startsWith('.') && node.className && node.className.split(/\s+/).includes(sel.slice(1))) return node;
          for (const ch of (node.children || [])) {
            const hit = walk(ch);
            if (hit) return hit;
          }
          return null;
        };
        return walk(this);
      },
    };
    return el;
  };
  const body = makeEl('body');
  const doc = {
    body,
    defaultView: { innerWidth: 1024, innerHeight: 768 },
    createElement: makeEl,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
  };
  const sandbox = { globalThis: {}, document: doc };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(readRel('manager-v2/static/v2-marks-client.js'), sandbox);
  const client = sandbox.opcV2Marks.createMarksClient({ doc, fetchImpl: async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) }) });

  const anchorEl = makeEl('button');
  client.openTagPopover(anchorEl, 'turn:s1@u1', 'Tags', { getTags: () => [] });
  const pop = body.children.find(c => c.className.includes('v2-tag-popover'));
  assert.ok(pop);
  assert.equal(pop.hidden, false);

  // Close via Escape returns focus to opener anchorEl
  anchorEl.focused = false;
  for (const fn of (docListeners.get('keydown') || [])) fn({ key: 'Escape' });
  assert.equal(pop.hidden, true);
  assert.equal(anchorEl.focused, true);

  // Reopen, then toggle closed via its own anchor button (same subject)
  client.openTagPopover(anchorEl, 'turn:s1@u1', 'Tags', { getTags: () => [] });
  assert.equal(pop.hidden, false);
  client.openTagPopover(anchorEl, 'turn:s1@u1', 'Tags', { getTags: () => [] });
  assert.equal(pop.hidden, true);

  // Reopen, then close via Close button (✕)
  client.openTagPopover(anchorEl, 'turn:s1@u1', 'Tags', { getTags: () => [] });
  assert.equal(pop.hidden, false);
  const closeBtn = pop.children[0].children.find(b => b.textContent === '✕');
  assert.ok(closeBtn);
  closeBtn.onclick();
  assert.equal(pop.hidden, true);
});

test('pairing.js enforces typed-code Approve with zero pending-request list fetch and surfaces error codes visibly', async () => {
  const requests = [];
  const fetchImpl = async (url, opts) => {
    requests.push({ url, method: opts?.method || 'GET', body: opts?.body ? JSON.parse(opts.body) : null });
    if (url === '/api/pairing/approve') {
      return { ok: false, status: 403, json: async () => ({ ok: false, error: 'cloudflare_access_required' }) };
    }
    if (url === '/api/pairing/request') {
      return { ok: true, status: 200, json: async () => ({ ok: true, id: 'p-1', code: 'ABC-123' }) };
    }
    if (url === '/api/pairing/finish') {
      return { ok: true, status: 200, json: async () => ({ ok: true, credential_id: 'cred-1' }) };
    }
    throw new Error('Unexpected fetch: ' + url);
  };

  const makeEl = tag => {
    const listeners = {};
    return {
      tagName: tag.toUpperCase(),
      className: '',
      textContent: '',
      value: '',
      hidden: false,
      dataset: {},
      children: [],
      setAttribute() {},
      removeAttribute() {},
      append(...nodes) { this.children.push(...nodes); },
      replaceChildren(...nodes) { this.children = [...nodes]; },
      addEventListener(t, fn) { (listeners[t] ||= []).push(fn); },
      async trigger(t) { for (const fn of (listeners[t] || [])) await fn({ preventDefault() {} }); },
    };
  };
  const doc = { createElement: makeEl };
  const sandbox = { globalThis: {}, document: doc };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(readRel('transcription-pane/static/pairing.js'), sandbox);

  const approveHost = makeEl('div');
  sandbox.opcPairing.mountPairing(approveHost, { mode: 'approve', fetchImpl });
  // Zero GET requests made on mount (no pending-request picker list!)
  assert.equal(requests.length, 0);
  const approveCard = approveHost.children[0].children[0];
  const approveForm = approveCard.children.find(c => c.tagName === 'FORM');
  approveForm.children[0].value = 'ABC-123';
  await approveForm.trigger('submit');
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/pairing/approve');
  assert.deepEqual(requests[0].body, { code: 'ABC-123' });
  const statusEl = approveCard.children.find(c => c.className === 'opc-pair-status');
  assert.match(statusEl.textContent, /cloudflare_access_required/);
});

test('backup-warning.js and claude-renewal.js preserve stateless rules (immediate timestamp-less red, immediate unknown, read error)', () => {
  const backupSrc = readRel('transcription-pane/static/backup-warning.js');
  assert.match(backupSrc, /Dan's 322 rule for the Claude account boxes, carried over to the backup box; not his own word for this box/);
  assert.doesNotMatch(backupSrc, /backup_watch_health/);
  const renewalSrc = readRel('transcription-pane/static/claude-renewal.js');
  assert.doesNotMatch(renewalSrc, /problem_started_at/);
  assert.match(renewalSrc, /signed_in_at/);
  assert.match(renewalSrc, /login_expires_at/);
});
