const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', 'static');
const plain = v => JSON.parse(JSON.stringify(v));

function loadEnv() {
  const ctx = {
    console,
    Date,
    Math,
    JSON,
    RegExp,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Set,
    Map,
    Uint8Array,
    Error,
    TypeError,
    SyntaxError,
    Promise,
    AbortController,
    DOMException,
    URLSearchParams,
    setTimeout,
    clearTimeout,
  };
  ctx.globalThis = ctx;
  ctx.window = ctx;
  vm.createContext(ctx);
  for (const file of ['refine-defaults.js', 'refine-core.js', 'structure-pass.js', 'block-planner.js']) {
    vm.runInContext(fs.readFileSync(path.join(STATIC, file), 'utf8'), ctx, { filename: file });
  }
  return ctx;
}

const NOTE_META = Object.freeze({
  kinds: ['dan', 'summary', 'overview'],
  sources: ['human_typed', 'writer_structured', 'model_verified'],
  labels: { dan: "**Dan's words:**", topic: '**Topic summary:**', overview: '**Opening overview:**' },
  note_limit: 16000,
});

function fakeReplySection(r, pill) {
  if (pill.kind === 'words') return pill.text.trim();
  const quoted = String(pill.summary).trim().split('\n').map(l => l.trim() ? '> ' + l : '>').join('\n');
  return [
    '**↩ REPLY TO AN EARLIER MESSAGE.** Turn id: `' + r.key + '`',
    '',
    '**Summary of what I am replying to:**',
    '',
    quoted,
    '',
    '**User says:**',
    '',
    pill.text.trim(),
  ].join('\n');
}

test('numberLines normalizes CRLF and preserves empty lines with 1-based numbers', () => {
  const { opcBlockPlanner } = loadEnv();
  const numbered = opcBlockPlanner.numberLines('## Heading\r\nFirst line\r\n\r\n  indented');
  assert.equal(numbered, '1 | ## Heading\n2 | First line\n3 |\n4 |   indented');
});

test('MANDATORY: Dan wording is preserved byte-exact across headings, code blocks, punctuation, repeats, and Unicode', () => {
  const { opcBlockPlanner } = loadEnv();
  const block1Exact = [
    '## Keep the structure agent — exact!',
    'Don\'t touch "quotes", \'apostrophes\', `inline_code()`, or em—dashes…',
    'Repeat repeat: yes yes, keep every word!',
    '',
    '```python',
    'def keep_exact(x: str) -> str:',
    '    return f"🚀 {x} · 日本語 · café"',
    '```',
  ].join('\n');
  const block2Exact = [
    '## Mobile /m scroll jump (café & naïve)',
    '1. Open View on iOS Safari.',
    '2. Scroll to middle — never jump back to line 1.',
  ].join('\n');
  const snapshot = block1Exact + '\n\n' + block2Exact;

  const planJson = JSON.stringify({
    blocks: [
      { id: 'b1', kind: 'related', heading: 'Structure agent', summary: 'You proposed merging structure into planner.', ranges: [[1, 8]], glue: [] },
      { id: 'b2', kind: 'words', heading: 'Mobile View scroll', ranges: [[10, 12]], glue: [] },
    ],
    omit: [],
    feedback: null,
  });

  const out = opcBlockPlanner.assemble(snapshot, planJson, null, { surface: 'reply' });
  assert.equal(out.ok, true);
  assert.equal(out.plan.hasUnplaced, false);
  assert.equal(out.plan.blocks.length, 2);
  assert.equal(out.plan.blocks[0].danText, block1Exact);
  assert.equal(out.plan.blocks[1].danText, block2Exact);

  // Byte-exact through Reply submission
  const replySub = opcBlockPlanner.buildReplySubmission({
    plan: out.plan,
    selectedById: out.selectedById,
    replyDescriptor: { key: 'item:claude:s1@m1' },
    formatSection: fakeReplySection,
  });
  assert.equal(replySub.count, 2);
  assert.equal(replySub.replySegments.filter(s => s.kind === 'dan').map(s => s.text).join('\n\n'), block1Exact + '\n\n' + block2Exact);
  assert.ok(replySub.text.includes(block1Exact));
  assert.ok(replySub.text.includes(block2Exact));

  // Byte-exact through Note submission (parts concatenate byte-for-byte to text)
  const noteSub = opcBlockPlanner.buildNoteSubmission({
    plan: out.plan,
    selectedById: out.selectedById,
    notePartsMeta: NOTE_META,
  });
  assert.equal(noteSub.parts.map(p => p.text).join(''), noteSub.text);
  assert.deepEqual(
    plain(noteSub.parts.filter(p => p.kind === 'dan').map(p => p.text)),
    [block1Exact, block2Exact]
  );
});

test('MANDATORY: unplaced lines always land verbatim in a final visible __unplaced__ pill', () => {
  const { opcBlockPlanner } = loadEnv();
  const snapshot = [
    '## Topic A',
    'First placed paragraph.',
    '',
    'Forgotten middle line with `code()` and 🚀.',
    '',
    'Second forgotten middle line.',
    '',
    '## Topic B',
    'Placed topic B.',
    '',
    'Forgotten trailing thought.',
  ].join('\n');

  const planJson = JSON.stringify({
    blocks: [
      { id: 'b1', kind: 'related', heading: 'Topic A', summary: 'Summary A.', ranges: [[1, 2]], glue: [] },
      { id: 'b2', kind: 'related', heading: 'Topic B', summary: 'Summary B.', ranges: [[8, 9]], glue: [] },
    ],
    omit: [],
    feedback: null,
  });

  const out = opcBlockPlanner.assemble(snapshot, planJson, null, { surface: 'reply' });
  assert.equal(out.ok, true);
  assert.equal(out.plan.hasUnplaced, true);
  const last = out.plan.blocks.at(-1);
  assert.equal(last.id, '__unplaced__');
  assert.equal(last.kind, 'words');
  assert.equal(last.isFallback, true);
  assert.equal(out.selectedById.__unplaced__, true);
  // Preserves blank line between lines 4 and 6, and joins separated segment at line 11 with \n\n
  assert.equal(
    last.danText,
    'Forgotten middle line with `code()` and 🚀.\n\nSecond forgotten middle line.\n\nForgotten trailing thought.'
  );
  assert.deepEqual(plain(last.ranges), [[4, 6], [11, 11]]);

  // Even when planner returns empty blocks & empty omit, nothing is lost
  const allUnplaced = opcBlockPlanner.assemble(snapshot, JSON.stringify({ blocks: [], omit: [], feedback: null }), null);
  assert.equal(allUnplaced.ok, true);
  assert.equal(allUnplaced.plan.blocks.length, 1);
  assert.equal(allUnplaced.plan.blocks[0].id, '__unplaced__');
  assert.equal(allUnplaced.plan.blocks[0].danText, snapshot);
});

test('glue edits apply at topic breaks, skip oversized/ambiguous/overlapping, and never touch Teams-break blocks', () => {
  const { opcBlockPlanner } = loadEnv();
  const teamsBlock = [
    '===MESSAGE_BREAK===',
    'Teams sender said: By the way, keep this exact.',
    '===END_BREAK===',
  ].join('\n');
  const snapshot = [
    'By the way, on the phone View jumped to the top.',
    'Repeat phrase. Repeat phrase.',
    teamsBlock,
    'Short note.',
  ].join('\n');

  const planJson = JSON.stringify({
    blocks: [{
      id: 'b1',
      kind: 'words',
      heading: 'Mixed glue checks',
      ranges: [[1, 6]],
      glue: [
        // Valid break cleanup
        { find: 'By the way, on the phone View', replace: 'On the phone View' },
        // Ambiguous (occurs twice) -> skipped
        { find: 'Repeat phrase.', replace: 'Changed.' },
        // Touches Teams break -> skipped!
        { find: 'Teams sender said: By the way, keep this exact.', replace: 'Keep this exact.' },
        // Adds too many words (> 8 net added) -> skipped
        { find: 'Short note.', replace: 'Short note with one two three four five six seven eight nine extra words.' },
        // Over 32 find words -> skipped
        { find: Array.from({ length: 34 }, (_, i) => 'w' + i).join(' '), replace: 'tiny' },
      ],
    }],
    omit: [],
    feedback: null,
  });

  const out = opcBlockPlanner.assemble(snapshot, planJson, null);
  assert.equal(out.ok, true);
  const b = out.plan.blocks[0];
  assert.equal(b.glueApplied, 1);
  assert.equal(b.glueSkipped.length, 4);
  assert.ok(b.glueSkipped.some(s => s.why === 'touches teams break'));
  assert.ok(b.glueSkipped.some(s => s.why === 'not unique'));
  assert.ok(b.glueSkipped.some(s => s.why === 'adds too many words'));
  assert.ok(b.glueSkipped.some(s => s.why === 'find too long'));
  assert.ok(b.danText.startsWith('On the phone View jumped to the top.'));
  assert.ok(b.danText.includes(teamsBlock));
});

test('summary:"keep" reuses prior summary, unknown keep degrades to words, and selection persists across passes', () => {
  const { opcBlockPlanner } = loadEnv();
  const snap1 = 'Line one about retry.\nLine two about UI.';
  const pass1 = opcBlockPlanner.assemble(snap1, JSON.stringify({
    blocks: [
      { id: 'b1', kind: 'related', heading: 'Retry fix', summary: 'You proposed retry backoff.', ranges: [[1, 1]], glue: [] },
      { id: 'b2', kind: 'words', heading: 'UI tweak', ranges: [[2, 2]], glue: [] },
    ],
    omit: [],
    feedback: null,
  }));
  assert.equal(pass1.ok, true);
  assert.deepEqual(plain(pass1.selectedById), { b1: true, b2: true });

  // Dan deselects b2 and views b2, then appends a new line
  const snap2 = snap1 + '\nMore about retry.\nBrand new topic.';
  const pass2 = opcBlockPlanner.assemble(snap2, JSON.stringify({
    blocks: [
      { id: 'b1', kind: 'related', heading: 'Retry fix', summary: 'keep', ranges: [[1, 1], [3, 3]], glue: [] },
      { id: 'b2', kind: 'related', heading: 'UI tweak', summary: 'keep', ranges: [[2, 2]], glue: [] }, // prior was words -> degrade!
      { id: 'b3', kind: 'related', heading: 'Unknown keep', summary: 'keep', ranges: [[4, 4]], glue: [] }, // unknown id -> degrade!
    ],
    omit: [],
    feedback: null,
  }), pass1.plan, { prevSelectedById: { b1: true, b2: false }, prevActiveId: 'b2' });

  assert.equal(pass2.ok, true);
  assert.equal(pass2.plan.keptCount, 1);
  assert.equal(pass2.plan.blocks[0].kind, 'related');
  assert.equal(pass2.plan.blocks[0].summary, 'You proposed retry backoff.');
  assert.equal(pass2.plan.blocks[0].keptSummary, true);
  assert.equal(pass2.plan.blocks[0].danText, 'Line one about retry.\n\nMore about retry.');
  // Degraded blocks stay words-only verbatim
  assert.equal(pass2.plan.blocks[1].kind, 'words');
  assert.equal(pass2.plan.blocks[1].summary, '');
  assert.equal(pass2.plan.blocks[2].kind, 'words');
  assert.equal(pass2.plan.blocks[2].danText, 'Brand new topic.');
  // Selection preserved for b1/b2, new b3 defaults selected
  assert.deepEqual(plain(pass2.selectedById), { b1: true, b2: false, b3: true });
  assert.equal(pass2.activeBlockId, 'b2');
});

test('overlapping range clipping, omit protection (block claims, trailing emoji, feedback request), and emoji feedback', () => {
  const { opcBlockPlanner } = loadEnv();
  const snapWithFeedback = [
    'Just focus on the retry section.',
    'Yes, keep the retry backoff as proposed.',
    'Block planner, rate this idea with an emoji please.',
  ].join('\n');

  const out = opcBlockPlanner.assemble(snapWithFeedback, JSON.stringify({
    blocks: [
      { id: 'b1', kind: 'related', heading: 'Retry', summary: 'Retry summary.', ranges: [[2, 2]], glue: [] },
      // Overlaps line 2 -> must clip to line 3 only!
      { id: 'b2', kind: 'words', heading: 'Side ask', ranges: [[2, 3]], glue: [] },
    ],
    // Attempts to omit line 1 (allowed), line 2 (claimed -> ignored), and line 3 (feedback request -> protected!)
    omit: [[1, 3]],
    feedback: { request: 'rate this idea with an emoji please.', answer: '👍🔥' },
  }), null, { surface: 'reply' });

  assert.equal(out.ok, true);
  assert.equal(out.plan.blocks.length, 3);
  assert.equal(out.plan.blocks[0].danText, 'Yes, keep the retry backoff as proposed.');
  assert.equal(out.plan.blocks[1].danText, 'Block planner, rate this idea with an emoji please.');
  assert.equal(out.plan.blocks[2].id, '__feedback__');
  assert.equal(out.plan.blocks[2].danText, '👍🔥');
  assert.deepEqual(plain(out.plan.omittedRanges), [[1, 1]]);

  // Existing trailing emoji line is protected from omit and suppresses duplicate feedback
  const snapWithEmoji = 'Meta direction.\nMy real point.\n🎉';
  const out2 = opcBlockPlanner.assemble(snapWithEmoji, JSON.stringify({
    blocks: [{ id: 'b1', kind: 'words', heading: 'Point', ranges: [[2, 2]], glue: [] }],
    omit: [[1, 1], [3, 3]],
    feedback: { request: 'My real point.', answer: '👍' },
  }), null, { surface: 'reply' });
  assert.equal(out2.ok, true);
  assert.equal(out2.plan.blocks.some(b => b.isFeedback), false);
  // Line 3 was protected from omit and unclaimed -> lands in __unplaced__
  assert.equal(out2.plan.blocks.at(-1).id, '__unplaced__');
  assert.equal(out2.plan.blocks.at(-1).danText, '🎉');

  // Note surface ignores feedback
  const outNote = opcBlockPlanner.assemble(snapWithFeedback, JSON.stringify({
    blocks: [{ id: 'b1', kind: 'words', heading: 'All', ranges: [[2, 3]], glue: [] }],
    omit: [[1, 1]],
    feedback: { request: 'rate this idea with an emoji please.', answer: '👍' },
  }), null, { surface: 'note' });
  assert.equal(outNote.plan.blocks.some(b => b.isFeedback), false);
});

test('tool-call collapse merges multiple related blocks and keeps words blocks separate', () => {
  const { opcBlockPlanner } = loadEnv();
  const snap = 'About input.\nAbout output.\nUnrelated thought.';
  const out = opcBlockPlanner.assemble(snap, JSON.stringify({
    blocks: [
      { id: 'b1', kind: 'related', heading: 'Call input', summary: 'Ran bash command.', ranges: [[1, 1]], glue: [] },
      { id: 'b2', kind: 'words', heading: 'Side note', ranges: [[3, 3]], glue: [] },
      { id: 'b3', kind: 'related', heading: 'Call output', summary: 'Exited 1 with error.', ranges: [[2, 2]], glue: [] },
    ],
    omit: [],
    feedback: null,
  }), null, { surface: 'reply', isCall: true });

  assert.equal(out.ok, true);
  assert.equal(out.plan.blocks.length, 2);
  assert.equal(out.plan.blocks[0].id, 'b1');
  assert.equal(out.plan.blocks[0].kind, 'related');
  assert.equal(out.plan.blocks[0].summary, 'Ran bash command.\n\nExited 1 with error.');
  assert.equal(out.plan.blocks[0].danText, 'About input.\nAbout output.');
  assert.equal(out.plan.blocks[1].id, 'b2');
  assert.equal(out.plan.blocks[1].kind, 'words');
  assert.equal(out.plan.blocks[1].danText, 'Unrelated thought.');
});

test('reasoning leakage and invalid JSON fail closed without crashing', () => {
  const { opcBlockPlanner } = loadEnv();
  const r1 = opcBlockPlanner.assemble('Hi', '<thinking_mode>plan</thinking_mode>\n{"blocks":[]}');
  assert.equal(r1.ok, false);
  const r2 = opcBlockPlanner.assemble('Hi', 'not json at all');
  assert.equal(r2.ok, false);
  const r3 = opcBlockPlanner.assemble('Hi', JSON.stringify({
    blocks: [{ id: 'b1', kind: 'related', heading: 'H', summary: '<thinking_mode>leak</thinking_mode>', ranges: [[1, 1]] }],
  }));
  assert.equal(r3.ok, false);
});

test('buildRequest places single 1h cache mark at stable boundary and sends compact previous-plan after it', () => {
  const { opcBlockPlanner } = loadEnv();
  const t1 = '[USER]\nHello';
  const t2 = '\n\n---\n\n[ASSISTANT]\nWorld';
  const history = t1 + t2;
  const boundaries = [{ end: t1.length }, { end: history.length }];

  const prevPlan = {
    blocks: [
      { id: 'b1', kind: 'related', heading: 'Old topic', summary: 'Prior summary.', danText: 'VERY LONG DAN TEXT THAT MUST NOT REPEAT', ranges: [[1, 2]] },
      { id: '__unplaced__', kind: 'words', heading: 'Your remaining words', danText: 'fallback', ranges: [[3, 3]], isFallback: true },
    ],
  };

  // Live Reply request
  const req = opcBlockPlanner.buildRequest({
    surface: 'reply',
    turn: { history, historyBoundaries: boundaries, item: 'Assistant: Proposal A and B', after: 'Later turn', kind: 'assistant' },
    draft: 'First line\nSecond line',
    prevPlan,
    wholeConversation: false,
  });

  const cachedBlocks = req.anthropicUser.filter(b => b.cache_control);
  assert.equal(cachedBlocks.length, 1);
  assert.deepEqual(plain(cachedBlocks[0].cache_control), { type: 'ephemeral', ttl: '1h' });
  assert.ok(cachedBlocks[0].text.includes('<replied-turn>'));
  assert.ok(!cachedBlocks[0].text.includes('<chat-after>'));
  const tail = req.anthropicUser.at(-1).text;
  assert.ok(tail.includes('<chat-after>'));
  assert.ok(tail.includes('<previous-plan>'));
  assert.ok(tail.includes('Prior summary.'));
  assert.ok(!tail.includes('VERY LONG DAN TEXT THAT MUST NOT REPEAT'));
  assert.ok(!tail.includes('__unplaced__'));
  assert.ok(tail.includes('1 | First line\n2 | Second line'));
  assert.equal(req.snapshotText, 'First line\nSecond line');

  // wholeConversation=true moves <chat-after> into the cached stable run and adds whole-conv instruction
  const wholeReq = opcBlockPlanner.buildRequest({
    surface: 'reply',
    turn: { history, historyBoundaries: boundaries, item: 'Assistant: Proposal A', after: 'Later turn', kind: 'assistant' },
    draft: 'Line 1',
    wholeConversation: true,
  });
  const wholeCached = wholeReq.anthropicUser.filter(b => b.cache_control);
  assert.equal(wholeCached.length, 1);
  assert.ok(wholeCached[0].text.includes('<replied-turn>'));
  assert.ok(wholeCached[0].text.includes('<chat-after>'));
  assert.ok(wholeReq.system.includes('WHOLE SOURCE CONVERSATION'));

  // Tool call with wholeConversation=false omits history and caches call input+subject+output
  const callReq = opcBlockPlanner.buildRequest({
    surface: 'note',
    turn: { history, historyBoundaries: boundaries, item: 'Bash (error)\n\nInput:\n{"cmd":"ls"}\n\nOutput:\nfail', after: 'Later', kind: 'call' },
    draft: 'Why did it fail?',
    wholeConversation: false,
  });
  assert.equal(callReq.history, '');
  const callCached = callReq.anthropicUser.filter(b => b.cache_control);
  assert.equal(callCached.length, 1);
  assert.ok(callCached[0].text.includes('<input>'));
  assert.ok(callCached[0].text.includes('<subject>'));
  assert.ok(callCached[0].text.includes('<output>'));
  assert.ok(callReq.system.includes('AT MOST ONE RELATED BLOCK'));
  assert.ok(callReq.system.includes('CHAT-TURN NOTE'));
});

test('Note submission supports hint-only summary notes, words-only notes without label clutter, and enforces note_limit', () => {
  const { opcBlockPlanner } = loadEnv();
  // Hint-only note (Veto Tolerated item 2): omit hint + related block with ranges: []
  const hintPlan = opcBlockPlanner.assemble('retry bug', JSON.stringify({
    blocks: [{ id: 'b1', kind: 'related', heading: 'Retry bug', summary: 'Retry backoff dropped 429s.', ranges: [], glue: [] }],
    omit: [[1, 1]],
    feedback: null,
  }), null, { surface: 'note' });
  assert.equal(hintPlan.ok, true);
  assert.equal(hintPlan.plan.hasUnplaced, false);
  const hintSub = opcBlockPlanner.buildNoteSubmission({ plan: hintPlan.plan, selectedById: hintPlan.selectedById, notePartsMeta: NOTE_META });
  assert.equal(hintSub.count, 1);
  assert.equal(hintSub.parts.length, 1);
  assert.equal(hintSub.parts[0].kind, 'summary');
  assert.equal(hintSub.text, '**Topic summary:**\n### Retry bug\nRetry backoff dropped 429s.');
  assert.equal(hintSub.parts.map(p => p.text).join(''), hintSub.text);

  // Words-only note: zero label clutter, single human_typed dan part
  const wordsPlan = opcBlockPlanner.assemble('Just my own thought.', JSON.stringify({
    blocks: [{ id: 'b1', kind: 'words', heading: 'Own thought', ranges: [[1, 1]], glue: [] }],
    omit: [],
    feedback: null,
  }), null, { surface: 'note' });
  const wordsSub = opcBlockPlanner.buildNoteSubmission({ plan: wordsPlan.plan, selectedById: wordsPlan.selectedById, notePartsMeta: NOTE_META });
  assert.equal(wordsSub.text, 'Just my own thought.');
  assert.deepEqual(plain(wordsSub.parts), [{ kind: 'dan', authorship_source: 'human_typed', text: 'Just my own thought.', source_refs: [] }]);

  // Tool call separator is \n\n and note_limit detection works
  const bigSub = opcBlockPlanner.buildNoteSubmission({
    plan: { blocks: [{ id: 'b1', kind: 'words', heading: 'Big', summary: '', danText: 'x'.repeat(200) }] },
    selectedById: { b1: true },
    isCall: true,
    notePartsMeta: { ...NOTE_META, note_limit: 100 },
  });
  assert.equal(bigSub.overLimit, true);
});

test('refine-defaults retires REPLY_WRITER_* and REPLY_MODE_INSTRUCTION/MESSAGE while keeping NOTE_WRITER_* and REFINE_STRUCTURE_*', () => {
  const ctx = loadEnv();
  for (const retired of [
    'REPLY_WRITER_SYSTEM_ADDITION', 'REPLY_WRITER_ITEM_PREAMBLE', 'REPLY_WRITER_EXISTING_PREAMBLE',
    'REPLY_WRITER_TASK', 'REPLY_WRITER_RULES', 'REPLY_WRITER_CALL_REMINDER',
    'REPLY_WRITER_USER_ADDITION', 'REPLY_WRITER_CALL_ADDITION', 'REPLY_WRITER_CALL_PREAMBLE',
    'REPLY_WRITER_KINDS', 'REPLY_DRAFT_MARK', 'REPLY_WORDS_MARK', 'REPLY_OMIT_MARK',
    'REPLY_FEEDBACK_MARK', 'REPLY_MODE_INSTRUCTION', 'REPLY_MODE_MESSAGE',
  ]) {
    assert.equal(vm.runInContext(`typeof ${retired}`, ctx), 'undefined', `${retired} should be deleted`);
  }
  for (const kept of [
    'REFINE_DEFAULT_SYSTEM_PROMPT', 'REFINE_STRUCTURE_MODE_PREAMBLE', 'NOTE_WRITER_SYSTEM_PROMPT',
    'REPLY_MODE_SPEAKING', 'BLOCK_PLANNER_SYSTEM_PROMPT', 'BLOCK_PLANNER_WHOLE_CONV_ADDITION',
  ]) {
    assert.equal(vm.runInContext(`typeof ${kept}`, ctx), 'string', `${kept} should exist`);
  }
  const rc = ctx.opcRefineCore.replyContext({ turn: 'Assistant turn', after: 'Later' });
  assert.equal(rc.between.length, 3);
  assert.equal(rc.between[0].stable, true);
  assert.ok(rc.between[2].text.includes('speaking a reply'));
});
