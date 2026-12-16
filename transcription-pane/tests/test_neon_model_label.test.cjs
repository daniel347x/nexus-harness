'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO = path.resolve(__dirname, '../..');

function readRel(rel) {
  return fs.readFileSync(path.join(REPO, rel), 'utf8');
}

test('Neon models display confirmed at setup across V2, desktop, and phone surfaces', () => {
  const sandbox = { globalThis: {} };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(readRel('manager-v2/static/v2-marks-client.js'), sandbox);
  assert.equal(typeof sandbox.opcV2Marks.formatModelLabel, 'function');
  assert.match(sandbox.opcV2Marks.formatModelLabel('gemini-4-neon', 'antigravity'), /confirmed at setup/i);
  assert.equal(sandbox.opcV2Marks.formatModelLabel('claude-opus-5-5', 'claude'), 'claude-opus-5-5');

  for (const rel of [
    'manager-v2/static/v2-marks-client.js',
    'manager-v2/static/v2-conversation-core.js',
    'transcription-pane/static/app.js',
    'transcription-pane/static/m.js',
    'transcription-pane/static/sessions.js',
  ]) {
    const src = readRel(rel);
    assert.match(src, /confirmed at setup|formatModelLabel/i, `${rel} must label Neon models confirmed at setup`);
  }
});

test('zero shadow delivery journal keys or claudeNames cache exist in static JS', () => {
  const staticDir = path.join(REPO, 'transcription-pane/static');
  const forbidden = [
    /\bpane_claude_send_v1\b/,
    /\bpane_claude_control_v1\b/,
    /\bpane_claude_launch_v1\b/,
    /\bpane_claude_account_switch_v1\b/,
    /\bpane_claude_journal_quarantine_v1\b/,
    /\bpane_claude_journal_disposition_v1\b/,
    /\bpane_claude_login_alerts_v1\b/,
    /\bpane_claude_annual_alerts_v1\b/,
    /pane_manager_v1:opencode/,
    /pane_m_v1:control/,
    /pane_m_v1:send/,
    /pane_m_v1:composer-launch/,
    /pane_m_v1:composer-operations/,
    /pane_m_v1:manager:opencode/,
    /\bclaudeNames\b/,
    /\brememberClaudeNames\b/,
    /\bcreateOpenCodeManagerJournal\b/,
  ];
  const violations = [];
  for (const ent of fs.readdirSync(staticDir, { withFileTypes: true })) {
    if (!ent.isFile() || !ent.name.endsWith('.js')) continue;
    const text = fs.readFileSync(path.join(staticDir, ent.name), 'utf8');
    for (const re of forbidden) {
      if (re.test(text)) violations.push(`${ent.name} matched ${re}`);
    }
  }
  assert.deepEqual(violations, []);
});
