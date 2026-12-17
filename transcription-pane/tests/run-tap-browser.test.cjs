'use strict';
// Execute the maintained driver at its CDP boundary: no browser, server or filesystem writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

async function observeDriver(suite, chromeArg = '/chrome') {
  const commands = [], launches = [], writes = new Map(), kills = [];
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
  const driverFile = path.join(__dirname, 'run_tap_browser.cjs');
  const process = {argv: ['node', driverFile, 'http://fixture.test/phone.html',
    '/receipts', '/profile', chromeArg, suite, '30000'], env: {BASE_ENV: '1'}};
  const source = fs.readFileSync(driverFile, 'utf8');
  await vm.runInNewContext(source, {
    __dirname,
    require(name) {
      if (name === 'node:fs') return {writeFileSync: (file, bytes) => writes.set(file, bytes)};
      if (name === 'node:path') return path;
      if (name === 'node:child_process') return {spawn: (...args) => { launches.push(args); return {kill(sig) { kills.push(sig); }}; }};
      throw Error(`Unexpected dependency: ${name}`);
    },
    process, WebSocket: Socket, queueMicrotask, setTimeout,
    fetch: async () => ({json: async () => [{type: 'page', webSocketDebuggerUrl: 'ws://fixture.test'}]}),
    console: {log() {}, error(message) { throw Error(message); }},
  });
  assert.equal(process.exitCode, undefined);
  assert.equal(closed, true);
  assert.equal(launches.length, 1);
  assert.equal(launches[0][0], 'bash');
  assert.equal(launches[0][1][0], path.resolve(__dirname, '../../scripts/headless_chrome.sh'));
  assert.equal(launches[0][1][1], '--full-chrome');
  assert.equal(launches[0][1].some(arg => arg.startsWith('--headless')), false);
  assert.equal(launches[0][1].some(arg => arg.startsWith('--user-data-dir')), false);
  assert.equal(launches[0][1].at(-1), 'about:blank');
  if (path.basename(chromeArg) === 'headless_chrome.sh') {
    assert.equal(launches[0][2].env.OC_CHROME_BIN, undefined);
  } else {
    assert.equal(launches[0][2].env.OC_CHROME_BIN, chromeArg);
  }
  assert.deepEqual(kills, ['SIGTERM']);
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

test('wrapper path launches scripts/headless_chrome.sh directly without OC_CHROME_BIN override', async () => {
  const wrapper = path.resolve(__dirname, '../../scripts/headless_chrome.sh');
  await observeDriver('phone-caret', wrapper);
});

test('Windows chrome.exe binary is refused before spawning', async () => {
  await assert.rejects(
    () => observeDriver('phone-caret', '/mnt/c/Program Files/Google/Chrome/Application/chrome.exe'),
    /refusing Windows browser binary/,
  );
});
