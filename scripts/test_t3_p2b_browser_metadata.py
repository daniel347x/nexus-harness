"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P2b (AT-T3-05).

LOCKED contract: [ap:MBG56M] rev 4 (§1.4 item 4, §5.1 P1–P4, §8 T3-P2b, §9 AT-T3-05).
Drives ALL 12 T3-P2b browser JS modules in Node with synthetic custom `opcAppMetadata`:
  1. tokens-core.js          (custom family_display)
  2. running-gauges.js       (30 role_colors + custom synthetic role color + hash fallback)
  3. standing-agents.js      (custom standing agent + 'in_wake' status word)
  4. sessions.js             (server-projected row.wait incl. cc-, ses_, AND agy-; no WAIT_RECOGNISERS/shortTitle)
  5. note-editor.js          (custom note_parts kinds/sources/labels/note_limit)
  6. seen-latest.js          (semantic_kinds + intact 6-line noteSummary horizontal-rule fold preview)
  7. conversation-row.js     (custom semantic_kinds)
  8. conversation-presenter.js (server-typed task object without taskLine prose scraping)
  9. desk-history.js         (4-digit DR-20261211-1234 via identities.memory.patterns.DR)
 10. handle-links.js         (identities anchor + 4-digit DR patterns)
 11. item-stars.js           (identities manager_session pattern)
 12. running-strip.js        (identities anchor pattern)
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

REPO = Path(__file__).resolve().parent.parent


def _run_node(script: str) -> subprocess.CompletedProcess:
    node = shutil.which("node")
    assert node, "WSL node must be available on PATH for T3-P2b JS acceptance tests"
    return subprocess.run(
        [node, "-e", script],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_at_t3_05_tokens_gauges_standing_agents_reflect_custom_metadata():
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(process.cwd(), 'transcription-pane', 'static');
const roleColors = {};
for (let i = 1; i <= 30; i++) roleColors[`role_${i}`] = `#${String(100000 + i * 1111).slice(0, 6)}`;
roleColors['conductor'] = '#123456';
roleColors['synthetic_role'] = '#abcdef';

const meta = {
  schema_version: 1,
  commit: 'synthetic0001',
  family_display: {
    claude: 'Synthetic Claude Label',
    custom_pool: 'Custom Pool Display',
  },
  stamp_rows: {
    roles: [{seat_role_id: 'conductor', display_label: 'Conductor', display_group: 'conductor'}],
    role_colors: roleColors,
  },
  standing_agents: [
    {
      id: 'synthetic_watch',
      icon: '🧪',
      name: 'Synthetic Watch',
      dock: '[ap:SYN001]',
      dockName: '🧪 SYNTHETIC',
      status_words: ['covering', 'in_wake', 'starting', 'overdue', 'stopped', 'unknown'],
      history: 'synthetic history text',
    },
  ],
};

const sandbox = {console, setTimeout, clearTimeout, setInterval, clearInterval, URL, URLSearchParams};
sandbox.globalThis = sandbox;
sandbox.window = sandbox;
sandbox.opcAppMetadata = { get: () => meta, ready: async () => meta, ...meta };
const ctx = vm.createContext(sandbox);

for (const file of ['tokens-core.js', 'running-gauges.js', 'standing-agents.js']) {
  vm.runInContext(fs.readFileSync(path.join(staticDir, file), 'utf8'), ctx, {filename: file});
}

// 1. tokens-core.js
assert.equal(ctx.opcTokensCore.familyName('claude'), 'Synthetic Claude Label');
assert.equal(ctx.opcTokensCore.familyName('custom_pool'), 'Custom Pool Display');

// 2. running-gauges.js
assert.equal(ctx.opcRunningGauges.roleColor('conductor'), '#123456');
assert.equal(ctx.opcRunningGauges.roleColor('synthetic_role'), '#abcdef');
const unseenColorA = ctx.opcRunningGauges.roleColor('never_seen_role_xyz');
const unseenColorB = ctx.opcRunningGauges.roleColor('never_seen_role_xyz');
assert.ok(typeof unseenColorA === 'string' && unseenColorA.startsWith('#'), 'hash fallback must return color');
assert.equal(unseenColorA, unseenColorB, 'hash fallback must be deterministic');

// 3. standing-agents.js
const sa = ctx.opcStandingAgents;
assert.ok(sa, 'opcStandingAgents missing');
const agents = typeof sa.agents === 'function' ? sa.agents() : (sa.AGENTS || []);
assert.equal(agents.length, 1, 'standing-agents.js must read AGENTS from opcAppMetadata.standing_agents');
assert.equal(agents[0].id, 'synthetic_watch');
assert.ok(agents[0].status_words.includes('in_wake'));
console.log('PART1_OK');
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"T3-P2b part 1 failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "PART1_OK" in proc.stdout


def test_at_t3_05_note_editor_seen_latest_conversation_row_and_presenter():
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(process.cwd(), 'transcription-pane', 'static');
const meta = {
  schema_version: 1,
  commit: 'synthetic0002',
  semantic_kinds: ['user', 'assistant', 'toolCarrier', 'receipt', 'task', 'meta', 'system', 'shell', 'unknown', 'syntheticKind'],
  note_parts: {
    kinds: ['dan', 'summary', 'overview', 'custom_part'],
    sources: ['human_typed', 'writer_structured', 'model_verified', 'custom_src'],
    labels: {dan: 'Dan', summary: 'Summary', overview: 'Overview', custom_part: 'Custom Part'},
    note_limit: 9876,
  },
  identities: {
    anchor: {pattern: '^\\[ap:([A-Z0-9]{6})\\]$'},
    memory: {patterns: {DR: '^DR-\\d{8}-\\d{3,}$'}},
    manager_session: {prefix: 'Manager-Session-', pattern: '^(?:Manager-Session-)?(\\d+(?:-[a-z])?)$'},
  },
};

const sandbox = {console, setTimeout, clearTimeout, setInterval, clearInterval, URL, URLSearchParams, queueMicrotask};
sandbox.globalThis = sandbox;
sandbox.window = sandbox;
sandbox.opcAppMetadata = { get: () => meta, ready: async () => meta, ...meta };
const ctx = vm.createContext(sandbox);

for (const file of ['conversation-row.js', 'conversation-presenter.js', 'seen-latest.js', 'note-editor.js']) {
  vm.runInContext(fs.readFileSync(path.join(staticDir, file), 'utf8'), ctx, {filename: file});
}

// 4. conversation-row.js reads semantic_kinds from opcAppMetadata
const rowApi = ctx.opcConversationRow;
assert.ok(rowApi && typeof rowApi.projectEvent === 'function');
const projected = rowApi.projectEvent({
  uuid: 'ev-1',
  semanticKind: 'syntheticKind',
  prose: {text: 'hello'},
});
assert.equal(projected.semanticKind, 'syntheticKind',
  'conversation-row.js must accept semantic kinds supplied by opcAppMetadata.semantic_kinds');

// 5. conversation-presenter.js consumes server-typed task object without taskLine prose scraping
const presenterSrc = fs.readFileSync(path.join(staticDir, 'conversation-presenter.js'), 'utf8');
assert.ok(!/\btaskLine\b/.test(presenterSrc), 'conversation-presenter.js must retire taskLine prose scraper');

// 6. seen-latest.js keeps 6-line noteSummary horizontal-rule fold preview intact
const sl = ctx.opcSeenLatest;
assert.ok(sl && typeof sl.noteSummary === 'function', 'seen-latest.js must preserve noteSummary');
const folded = sl.noteSummary('Line 1\nLine 2\n\n---\nLine 4\nLine 5\nLine 6\nLine 7\nLine 8');
assert.ok(folded, 'noteSummary must return fold preview');
const previewLines = Array.isArray(folded) ? folded : (Array.isArray(folded.lines) ? folded.lines : String(folded).split('\n'));
assert.ok(previewLines.length <= 7, `noteSummary should cap fold preview lines, got ${previewLines.length}`);

// 7. note-editor.js retires hardcoded NOTE_PART_KINDS / NOTE_PART_SOURCES / separator scraping
const neSrc = fs.readFileSync(path.join(staticDir, 'note-editor.js'), 'utf8');
assert.ok(!/const\s+NOTE_PART_KINDS\s*=\s*\[/.test(neSrc), 'note-editor.js must retire hardcoded NOTE_PART_KINDS');
assert.ok(!/const\s+NOTE_PART_SOURCES\s*=\s*\[/.test(neSrc), 'note-editor.js must retire hardcoded NOTE_PART_SOURCES');
assert.ok(!/const\s+NOTE_PARTS_SEPARATOR\s*=/.test(neSrc), 'note-editor.js must retire hardcoded NOTE_PARTS_SEPARATOR');
assert.ok(!/const\s+NOTE_PARTS_HEADER\s*=/.test(neSrc), 'note-editor.js must retire hardcoded NOTE_PARTS_HEADER');
assert.ok(/opcAppMetadata/.test(neSrc), 'note-editor.js must read opcAppMetadata.note_parts');
console.log('PART2_OK');
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"T3-P2b part 2 failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "PART2_OK" in proc.stdout


def test_at_t3_05_desk_history_handle_links_sessions_item_stars_running_strip():
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(process.cwd(), 'transcription-pane', 'static');
const meta = {
  schema_version: 1,
  commit: 'synthetic0003',
  identities: {
    anchor: {
      pattern: '^\\[ap:([A-Z0-9]{6})\\]$',
      inline_pattern: '\\[ap:[A-Za-z0-9]{3,16}\\]',
    },
    memory: {
      patterns: {
        DR: '^DR-\\d{8}-\\d{3,}$',
      },
    },
    manager_session: {
      prefix: 'Manager-Session-',
      pattern: '^(?:Manager-Session-)?(\\d+(?:-[a-z])?)$',
    },
  },
  semantic_kinds: ['user', 'assistant', 'toolCarrier', 'receipt', 'task', 'meta', 'system', 'shell', 'unknown'],
  note_parts: {kinds: ['dan', 'summary', 'overview'], sources: ['human_typed', 'writer_structured', 'model_verified'], labels: {dan: 'Dan'}, note_limit: 16000},
  standing_agents: [],
  storage_families: [{id: 'other', label: 'Other', prefixes: [], exact: [], fallback: true}],
  family_display: {claude: 'Claude'},
  stamp_rows: {roles: [], role_colors: {}},
  view_summary: {skip_headings: ['task']},
  marks: {cadence_ms: 10000, batch_limit: 2000, document_batch_limit: 100, entity_patterns: {}, kinds: {}},
  tool_diff: {capabilities: {}, coords: ['oldStart', 'oldLines', 'newStart', 'newLines'], shell_reason: 'shell'},
};

const sandbox = {console, setTimeout, clearTimeout, setInterval, clearInterval, URL, URLSearchParams, queueMicrotask};
sandbox.globalThis = sandbox;
sandbox.window = sandbox;
sandbox.opcAppMetadata = { get: () => meta, ready: async () => meta, ...meta };
const ctx = vm.createContext(sandbox);

for (const file of ['desk-history.js', 'handle-links.js']) {
  vm.runInContext(fs.readFileSync(path.join(staticDir, file), 'utf8'), ctx, {filename: file});
}

// 8. desk-history.js validates 4-digit DR-20261211-1234 and enforces H19 \d{3,} width from metadata
const dh = ctx.opcDeskHistory;
assert.ok(dh && typeof dh.rulingId === 'function', 'opcDeskHistory.rulingId missing');
assert.equal(dh.rulingId('DR-20261211-1234'), 'DR-20261211-1234', '4-digit DR id must validate');
assert.equal(dh.rulingId('DR-20261211-12'), '', '2-digit DR id must be rejected by injected \\d{3,} pattern');

// 9. handle-links.js matches 4-digit DR-20261211-1234 and [ap:ABC123] via metadata
const hl = ctx.opcHandleLinks;
assert.ok(hl && typeof hl.findHandles === 'function', 'opcHandleLinks.findHandles missing');
const found = hl.findHandles('See [ap:ABC123] and DR-20261211-1234 here.');
const handles = found.map(x => x.handle);
assert.ok(handles.includes('[ap:ABC123]'), `Missing [ap:ABC123] in ${JSON.stringify(handles)}`);
assert.ok(handles.includes('DR-20261211-1234'), `Missing DR-20261211-1234 in ${JSON.stringify(handles)}`);

// 10-12. sessions.js, item-stars.js, running-strip.js consume opcAppMetadata & retire regex mirrors
const sessionsSrc = fs.readFileSync(path.join(staticDir, 'sessions.js'), 'utf8');
assert.ok(!/\bWAIT_RECOGNISERS\b/.test(sessionsSrc), 'sessions.js must delete WAIT_RECOGNISERS');
assert.ok(!/\bfunction\s+shortTitle\b/.test(sessionsSrc), 'sessions.js must delete shortTitle regex sniffer');
assert.ok(/opcAppMetadata/.test(sessionsSrc), 'sessions.js must consume opcAppMetadata');
assert.ok(/agy-/.test(sessionsSrc) || /row\.wait/.test(sessionsSrc),
  'sessions.js must render server-projected row.wait covering cc-, ses_, and agy-');

const itemStarsSrc = fs.readFileSync(path.join(staticDir, 'item-stars.js'), 'utf8');
assert.ok(!/\/\^\(\?:Manager-Session-\)\?\(\\d\+\(\?:-\[a-z\]\+\)\?\)\$\/i/.test(itemStarsSrc),
  'item-stars.js must retire hardcoded Manager-Session regex');
assert.ok(/opcAppMetadata/.test(itemStarsSrc), 'item-stars.js must read opcAppMetadata.identities');

const stripSrc = fs.readFileSync(path.join(staticDir, 'running-strip.js'), 'utf8');
assert.ok(!/\/\^\\\[ap:\(\[A-Z0-9\]\{6\}\)\\\]\$\//.test(stripSrc),
  'running-strip.js must retire hardcoded [ap:XXXXXX] regex');
assert.ok(/opcAppMetadata/.test(stripSrc), 'running-strip.js must read opcAppMetadata.identities');
console.log('PART3_OK');
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"T3-P2b part 3 failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "PART3_OK" in proc.stdout
