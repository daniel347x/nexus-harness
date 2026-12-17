'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const SESSIONS_JS = path.resolve(__dirname, '../static/sessions.js');

test('sessions.js has zero browser RAM TTL authority, cards long-poll hold, or bare-UUID prefix construction', () => {
  const src = fs.readFileSync(SESSIONS_JS, 'utf8');
  const forbidden = [
    /\bv2HostAuthority\b/,
    /\bV2_HOST_AUTHORITY_TTL_MS\b/,
    /\bisHostAuthorityFresh\b/,
    /\bCARDS_HOLD_SECONDS\b/,
    /\bCARDS_TIMEOUT_MS\b/,
    /\bcomposerCardsLoop\b/,
    /\bwatchComposer\b/,
    /\bleaveHeld\b/,
    /\bv2BootTimer\b/,
    /\bfallbackAgyUuid\b/,
    /\bbudgetMs\b/,
    /\/api\/cards\b/,
    /\/api\/claude\/target\b/,
    /\breadHostAuthority\b/,
    /\blisting_revision\b/,
    /'cc-'\s*\+/,
    /"cc-"\s*\+/,
    /'agy-'\s*\+/,
    /"agy-"\s*\+/,
    /antigravity:agy-/,
    /startsWith\s*\(\s*['"](?:cc-|agy-|ses_)/,
    /:9912\b/,
  ];
  const hits = [];
  const lines = src.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    for (const re of forbidden) {
      if (re.test(lines[i])) hits.push(`sessions.js:${i + 1} matched ${re}: ${lines[i].trim()}`);
    }
  }
  assert.deepEqual(hits, []);
});
