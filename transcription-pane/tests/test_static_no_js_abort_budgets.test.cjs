'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const REPO = path.resolve(__dirname, '../..');
const ROOTS = [
  path.join(REPO, 'transcription-pane/static'),
  path.join(REPO, 'manager-v2/static'),
];

function walkStaticFiles(dir, out = []) {
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    if (ent.name === 'vendor') continue;
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) walkStaticFiles(full, out);
    else if (/\.(js|cjs|mjs|html)$/i.test(ent.name)) out.push(full);
  }
  return out;
}

const FORBIDDEN_PATTERNS = [
  { name: 'setTimeout abort/cancel/timedOut/finishTarget', re: /setTimeout\s*\([^)]*(?:abort|cancel|timedOut|finishTarget)/ },
  { name: 'AbortSignal.timeout', re: /AbortSignal\.timeout/ },
  { name: 'budgetMs', re: /\bbudgetMs\b/ },
  { name: 'budget = 12000', re: /\bbudget\s*=\s*12000\b/ },
  { name: 'TIMEOUT_MS', re: /\bTIMEOUT_MS\b/ },
  { name: 'TITLE_MS', re: /\bTITLE_MS\b/ },
  { name: 'LAUNCH_WATCH_MS', re: /\bLAUNCH_WATCH_MS\b/ },
  { name: '10-minute wall-clock timer', re: /10\s*\*\s*60\s*\*\s*1000/ },
  { name: 'REFINE_CONTEXT_READ_MS', re: /\bREFINE_CONTEXT_READ_MS\b/ },
  { name: 'refineDeadlineMs', re: /\brefineDeadlineMs\b/ },
  { name: 'refineTimeoutEnd', re: /\brefineTimeoutEnd\b/ },
  { name: 'plus30-btn', re: /plus30-btn/ },
  { name: 'CLIPBOARD_MS', re: /\bCLIPBOARD_MS\b/ },
  { name: 'startInterval(', re: /\bstartInterval\s*\(/ },
  { name: 'passDeadline', re: /\bpassDeadline\b/ },
];

test('first-party static JS/HTML has zero JS abort budgets or unapproved wall-clock timers', () => {
  const files = ROOTS.flatMap(r => walkStaticFiles(r));
  assert.ok(files.length > 20, 'expected first-party static files');
  const violations = [];
  for (const file of files) {
    const rel = path.relative(REPO, file);
    const lines = fs.readFileSync(file, 'utf8').split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      for (const { name, re } of FORBIDDEN_PATTERNS) {
        if (re.test(lines[i])) {
          violations.push(`${rel}:${i + 1} matched ${name}: ${lines[i].trim()}`);
        }
      }
    }
  }
  assert.deepEqual(violations, []);
});
