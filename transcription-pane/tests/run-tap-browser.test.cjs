'use strict';
// Execute the maintained driver at its CDP boundary: no browser, server or filesystem writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

async function observeDriver(suite) {
  const commands = [], launches = [], writes = new Map();
  const checks = {passed: 1, failed: 0, checks: [{passed: true, message: 'fixture complete'}]};
  const dom = '<html><body data-test-passed="true"></body></html>';
  let focusAcknowledged = false, navigationFocusAcknowledged = false, closed = false;
  class Socket {
    constructor() { this.listeners = new Map(); }
    addEventListener(type, listener) {
      this.listeners.set(type, listener);
      if (type === 'open') queueMicrotask(listener);
    }
    send(raw) {
      const command = JSON.parse(raw);
      commands.push(command);
      if (command.method === 'Page.navigate') navigationFocusAcknowledged = focusAcknowledged;
      let result = {};
      if (command.method === 'Runtime.evaluate') {
        const expression = command.params.expression;
        const value = expression === 'document.body?.dataset.testPassed' ? 'true' :
          expression === 'document.documentElement.outerHTML' ? dom :
          expression === 'JSON.parse(document.getElementById("results").textContent)' ? checks : undefined;
        assert.notEqual(value, undefined, `Unexpected evaluation: ${expression}`);
        result = {result: {value}};
      }
      queueMicrotask(() => {
        if (command.method === 'Emulation.setFocusEmulationEnabled') focusAcknowledged = true;
        this.listeners.get('message')({data: JSON.stringify({id: command.id, result})});
      });
    }
    close() { closed = true; }
  }
  const process = {argv: ['node', 'run_tap_browser.cjs', 'http://fixture.test/phone.html',
    '/receipts', '/profile', '/chrome', suite, '30000']};
  const source = fs.readFileSync(path.join(__dirname, 'run_tap_browser.cjs'), 'utf8');
  await vm.runInNewContext(source, {
    require(name) {
      if (name === 'node:fs') return {writeFileSync: (file, bytes) => writes.set(file, bytes)};
      if (name === 'node:path') return path;
      if (name === 'node:child_process') return {spawn: (...args) => { launches.push(args); return {kill() {}}; }};
      throw Error(`Unexpected dependency: ${name}`);
    },
    process, WebSocket: Socket, queueMicrotask, setTimeout,
    fetch: async () => ({json: async () => [{type: 'page', webSocketDebuggerUrl: 'ws://fixture.test'}]}),
    console: {log() {}, error(message) { throw Error(message); }},
  });
  assert.equal(process.exitCode, undefined);
  assert.equal(closed, true);
  assert.equal(launches.length, 1);
  assert.equal(launches[0][1][0], '--headless=new');
  assert.equal(launches[0][1].at(-1), 'about:blank');
  assert.equal(writes.get(path.join('/receipts', suite + '.dom')), dom);
  assert.deepEqual(JSON.parse(writes.get(path.join('/receipts', suite + '.json'))), checks);
  return {commands, navigationFocusAcknowledged};
}

test('phone-manager establishes document focus before navigation and awaits its acknowledgement', async () => {
  const {commands, navigationFocusAcknowledged} = await observeDriver('phone-manager');
  assert.deepEqual(commands.slice(0, 4).map(command => command.method), [
    'Page.enable', 'Runtime.enable', 'Emulation.setFocusEmulationEnabled', 'Page.navigate',
  ]);
  assert.deepEqual(commands[2].params, {enabled: true});
  assert.equal(navigationFocusAcknowledged, true);
  assert.equal(commands.filter(command => command.method.startsWith('Emulation.')).length, 1);
});

for (const suite of ['phone-opencode-managers', 'phone-caret']) {
  test(`${suite} retains the existing unfocused real-frame driver sequence`, async () => {
    const {commands, navigationFocusAcknowledged} = await observeDriver(suite);
    assert.deepEqual(commands.map(command => command.method), [
      'Page.enable', 'Runtime.enable', 'Page.navigate',
      'Runtime.evaluate', 'Runtime.evaluate', 'Runtime.evaluate', 'Browser.close',
    ]);
    assert.equal(navigationFocusAcknowledged, false);
  });
}
