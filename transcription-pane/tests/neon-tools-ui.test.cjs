/* Desktop and mobile (/m) client contract checks for Neon tool calls.
 * Exercises the actual production conversation-reader.js normalizer without a visible browser. The retired
 * V1 desktop tool-inspector flow over /api/tool-selection and /api/tool-record is covered by the on-demand V2
 * tool inspection tests; this file keeps the Neon backend acceptance contract the reader still owns. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const STATIC = path.join(__dirname, '../static');
const convReader = require(path.join(STATIC, 'conversation-reader.js'));

test('phone /m conversation-reader accepts Neon /api/claude/tool-record snapshot with backend=antigravity', () => {
  const snap = {
    schemaVersion: 1, backend: 'antigravity', callRef: 'agycall_1', fileEpoch: 'agy1_abc123',
    input: '{"verb":"read"}', output: 'Full verified original body',
    inputBytes: 15, outputBytes: 27, status: 'stored',
    inputAvailability: 'stored', outputAvailability: 'stored',
    caption: 'stored', artifactRef: null, inputFinal: true, live: true, terminal: true,
    time: 1796646400, resultTime: null, provenance: 'host-agy-stored',
    outputProvenance: 'retained original tool result; SHA-256 and size verified against its retention record; model receipt is not asserted',
  };
  const result = convReader.normalizePage(snap, { backend: 'antigravity' });
  assert.equal(result.outcome, 'ok');
  assert.equal(result.actualView.backend, 'antigravity');
  // A mismatched Claude envelope on an antigravity reader must still be rejected.
  assert.throws(() => convReader.normalizePage({ ...snap, backend: 'claude' }, { backend: 'antigravity' }),
    err => err.outcome === 'changedBinding');
});
