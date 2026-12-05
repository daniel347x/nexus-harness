'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {phone, tick} = require('./composer-phone-feedback-fixture.cjs');
const {read} = require('./dictation-scopes-fixture.cjs');

test('ordinary failed snapshot typing exposes current size-only evidence and Copy starts inside its click without Send or edits', async () => {
  const f = phone(), words = 'Private fixture words must never enter the investigation copy.';
  const write = f.ctx.localStorage.setItem;
  f.ctx.localStorage.setItem = (key, value) => {
    if (key === 'pane_composer_v1') throw new Error('Fixture composer snapshot is full');
    return write(key, value);
  };
  f.type(words);
  assert.equal(f.el('m-composer-problem').hidden, false);
  assert.equal(f.ctx.phone.state.lastStorageFailure.key, 'pane_composer_v1');
  const before = JSON.stringify(f.c.state()), urls = f.urls.slice();

  // Execute the production read-only report function with the actual phone's
  // composer, state and storage. This is not startup or DOM visibility proof.
  const source = read('m.js'), start = source.indexOf('  function phoneFailureDiagnostics() {');
  const end = source.indexOf('\n  // @beacon[', start);
  assert.ok(start >= 0 && end > start);
  vm.runInContext(read('browser-storage.js'), f.ctx);
  const report = vm.runInContext('(function(composer, composerProblems, mainPill, state) {\n' +
    source.slice(start, end) + '\nreturn phoneFailureDiagnostics;\n})', f.ctx)(
      f.c, new Map(), () => f.id, f.ctx.phone.state);
  let pressing = false, copied = null, duringPress = false;
  f.ctx.document.defaultView = {navigator: {clipboard: {writeText(text) {
    copied = text; duringPress = pressing; return Promise.resolve();
  }}}};
  const copySource = read('status-toast.js');
  vm.runInContext(copySource.slice(0, copySource.indexOf('const paneStatus=')), f.ctx);
  const control = f.ctx.opcStatusToast.copyControl(report, f.ctx.document);
  pressing = true; control.element.querySelector('.pane-copy-button').click(); pressing = false;
  assert.equal(duringPress, true);
  await tick();
  assert.equal(control.element.querySelector('.pane-copy-feedback').textContent, 'Copied');

  const divider = '\n\nStorage diagnostics (UTF-16 key and value byte estimate; no stored values):\n';
  const [traceText, storageText] = copied.split(divider);
  assert.equal(JSON.stringify(JSON.parse(traceText)), JSON.stringify(f.c.diagnostics()));
  const evidence = JSON.parse(storageText);
  assert.equal(evidence.lastFailedWrite.kind, 'composer snapshot');
  assert.equal(evidence.lastFailedWrite.key, 'pane_composer_v1');
  assert.equal(evidence.lastFailedWrite.error, 'Fixture composer snapshot is full');
  assert.ok(evidence.lastFailedWrite.at);
  assert.equal(evidence.storage.complete, true);
  assert.ok(evidence.storage.totalBytes > 0);
  for (const kind of Object.values(evidence.storage.kinds)) {
    assert.deepEqual(Object.keys(kind).sort(), ['bytes', 'keys']);
    assert.equal(typeof kind.bytes, 'number'); assert.equal(typeof kind.keys, 'number');
  }
  assert.ok(Buffer.byteLength(copied) < 12000);
  for (const secret of [words, 'offline-not-a-key', 'refine_anthropic_api_key']) assert.equal(copied.includes(secret), false);
  assert.equal(JSON.stringify(f.c.state()), before);
  assert.deepEqual(f.urls, urls);
  assert.equal(f.sends.length, 0); assert.equal(f.providers.length, 0);
  await f.c.destroy();
});
