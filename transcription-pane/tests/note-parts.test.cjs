// A note's typed parts in plain Node, no page: note-editor.js now takes them only from the server's typed WriterResult
// (note_parts with kind, authorship_source, text and source_refs), validated against the server's own declared kinds,
// sources (opcAppMetadata.note_parts, GET /api/app/metadata), with labels from the same payload. No label line, --- separator or envelope header
// is parsed here any more: a reply without typed parts stays a plain note, as it came.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {getMetadata, inject} = require('./_app_metadata_fixture.cjs');
const read = file => fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');

const ctx = {TextEncoder, console};
ctx.globalThis = ctx;
vm.createContext(ctx);
// The page's boot loader seam: the server's own note_parts descriptors, never a mirror in this test.
inject(ctx);
vm.runInContext(read('refine-defaults.js') + '\n' + read('refine-settings.js') + '\n' + read('block-planner.js') + '\n' + read('note-editor.js'), ctx);
const E = ctx.opcNoteEditor.engine, P = ctx.opcNoteEditor.noteParts;
const REAL = getMetadata().note_parts;
const plain = value => JSON.parse(JSON.stringify(value));

function withParts(parts, run) {
  const previous = ctx.opcAppMetadata;
  const payload = {...getMetadata(), note_parts: parts};
  ctx.opcAppMetadata = {get: () => payload, ready: async () => payload, ...payload};
  try { return run(); } finally { ctx.opcAppMetadata = previous; }
}

test('typed parts use the declared kinds and sources, with dynamic display labels rather than a label gate', () => {
  const part = {kind: 'dan', authorship_source: 'human_typed', text: 'His own words.', source_refs: [{kind: 'item'}]};
  assert.deepEqual(plain(E.validNoteParts([part])), [part], 'a declared kind, source and label is one typed part');
  assert.deepEqual(plain(E.validNoteParts([{...part, source_refs: undefined}])[0].source_refs), [], 'source refs default to none');
  for (const raw of [null, undefined, [], 'text', [{}], [{...part, text: 7}]]) assert.equal(E.validNoteParts(raw), null, JSON.stringify(raw));
  // The server may declare other kinds, sources and labels; the page validates against that declaration, not a fixed list.
  withParts({...REAL, kinds: [...REAL.kinds, 'custom_part'], sources: [...REAL.sources, 'custom_src'],
    labels: {...REAL.labels, custom_part: 'Custom part'}}, () => {
    const custom = {kind: 'custom_part', authorship_source: 'custom_src', text: 'A custom part.', source_refs: []};
    assert.deepEqual(plain(E.validNoteParts([custom])), [custom]);
    assert.equal(E.validNoteParts([{...custom, kind: 'undeclared'}]), null, 'an undeclared kind is not one');
    assert.equal(E.validNoteParts([{...custom, authorship_source: 'invented'}]), null, 'an undeclared source is not one');
    assert.equal(P.labels.custom_part, 'Custom part');
  });
  withParts({...REAL, kinds: [...REAL.kinds, 'unlabelled']}, () => {
    const custom = {kind: 'unlabelled', authorship_source: 'human_typed', text: 'No display label yet.', source_refs: []};
    assert.deepEqual(plain(E.validNoteParts([custom])), [custom], 'a missing display label does not refuse typed text');
  });
  // Back to the real payload: the custom kind is no longer declared.
  assert.equal(E.validNoteParts([{kind: 'custom_part', authorship_source: 'human_typed', text: 'x', source_refs: []}]), null,
    'the declaration is read at call time, never snapshotted');
  assert.deepEqual(REAL.kinds, ['dan', 'summary', 'overview']);
  assert.deepEqual(REAL.sources, ['human_typed', 'writer_structured', 'model_verified']);
  assert.deepEqual(Object.keys(REAL.labels).sort(), ['dan', 'overview', 'summary']);
  assert.equal(REAL.note_limit, 16000);
});

test('a plain reply is joined as it came, with no envelope, no seal and no invented authorship', () => {
  const blocks = ["**Topic summary:**\nFirst topic.", "**Dan's words:**\nHis own words."];
  assert.equal(P.join(blocks), blocks.join('\n\n---\n\n'), 'a note\'s blocks keep the --- separators OK has always used');
  assert.equal(E.writerNoteText(blocks), P.join(blocks));
  assert.equal(P.join(['A tool call: Bash\n\nOutput:\n12 passed'], 'call'), 'A tool call: Bash\n\nOutput:\n12 passed', 'a call stays its one block');
  assert.equal(P.join([...blocks], 'call'), blocks.join('\n\n'), 'a call never gains a --- inside it');
  // The retired envelope/seal/label-check surface is gone: authorship is never inferred from a note's own words.
  for (const name of ['seal', 'strict', 'blocks', 'header', 'envelope', 'digest', 'parts']) assert.equal(P[name], undefined, name);
  assert.equal(Object.hasOwn(E, 'strictParts'), false);
  assert.equal(Object.hasOwn(E, 'strictNoteParts'), false);
  assert.equal(P.join(["**Topic summary:**\nFirst."]), "**Topic summary:**\nFirst.", 'no checksum header is prefixed to a plain reply');
});

test('the note limit is the server\'s, read at call time, and no copy of it lives in note-editor.js', () => {
  const source = read('note-editor.js');
  assert.doesNotMatch(source, /\bconst\s+LIMIT\s*=\s*16000\b/, 'no local note limit');
  assert.match(source, /noteParts\(\)\.note_limit/, 'the note limit is read from opcAppMetadata.note_parts');
  withParts({...REAL, note_limit: 9876}, () => {
    assert.equal(ctx.opcAppMetadata.get().note_parts.note_limit, 9876);
  });
});
