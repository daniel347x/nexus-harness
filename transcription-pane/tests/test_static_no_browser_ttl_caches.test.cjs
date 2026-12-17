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
    else if (/\.(js|cjs|mjs)$/i.test(ent.name)) out.push(full);
  }
  return out;
}

const FORBIDDEN_TTL_PATTERNS = [
  { name: 'liveStateAt', re: /\bliveStateAt\b/ },
  { name: 'prevFresh', re: /\bprevFresh\b/ },
  { name: 'BUSY_FACT_MS', re: /\bBUSY_FACT_MS\b/ },
  { name: 'openCodeLive', re: /\bopenCodeLive\b/ },
  { name: 'managersFetchedAt', re: /\bmanagersFetchedAt\b/ },
  { name: 'STALE_SECONDS', re: /\bSTALE_SECONDS\b/ },
  { name: 'USAGE_STALE_SECONDS', re: /\bUSAGE_STALE_SECONDS\b/ },
  { name: 'STALE_MS', re: /\bSTALE_MS\b/ },
  { name: 'armExpiry', re: /\barmExpiry\b/ },
  { name: 'age > 5000', re: /age\s*>\s*5000/ },
  { name: 'freshnessMs', re: /\bfreshnessMs\b/ },
  { name: 'EVIDENCE_DAY', re: /\bEVIDENCE_DAY\b/ },
  { name: 'age > 300', re: /age\s*>\s*300/ },
  { name: 'age >= 3600', re: /age\s*>=\s*3600/ },
  { name: 'age > maxAge', re: /age\s*>\s*maxAge/ },
];

test('first-party static JS has zero browser RAM TTL caches or freshness-TTL gates', () => {
  const files = ROOTS.flatMap(r => walkStaticFiles(r));
  assert.ok(files.length > 20, 'expected first-party static JS files');
  const violations = [];
  for (const file of files) {
    const rel = path.relative(REPO, file);
    const lines = fs.readFileSync(file, 'utf8').split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      for (const { name, re } of FORBIDDEN_TTL_PATTERNS) {
        if (re.test(lines[i])) {
          violations.push(`${rel}:${i + 1} matched ${name}: ${lines[i].trim()}`);
        }
      }
    }
  }
  assert.deepEqual(violations, []);
});
