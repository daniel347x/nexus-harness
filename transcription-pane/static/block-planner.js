/* Shared One-Pass Block Planner (pure core + shared Two-Box UI) for Reply and Chat-Turn Notes.
 * Used identically on desktop (sheet: false) and phone /m (sheet: true).
 * Load refine-defaults.js, refine-core.js, and structure-pass.js first.
 *
 * The speaking box holds Dan's exact words and is never cropped. After each structure pass,
 * the Block Planner receives a line-numbered snapshot and returns ONLY a compact JSON plan
 * (line ranges, optional tiny break-cleanup glue, and quote summaries or "keep"). The App
 * deterministically assembles each pill from snapshotText's exact lines, so Dan's wording
 * stays byte-exact by construction and any unplaced line lands in a final visible pill.
 */
(function (root) {
  'use strict';

  const MAX_GLUE_PER_BLOCK = 6;
  const MAX_GLUE_FIND_WORDS = 32;
  const MAX_GLUE_ADDED_WORDS = 8;
  const RESERVED_IDS = new Set(['__unplaced__', '__feedback__']);

  const normalizeText = text => String(text ?? '').replace(/\r\n?/g, '\n');
  const fill = (template, values) => String(template ?? '').replace(/\{\{(\w+)\}\}/g, (whole, name) => Object.hasOwn(values, name) ? values[name] : whole);
  const anchorWords = text => (String(text ?? '').toLowerCase().match(/[\p{L}\p{N}]+/gu) || []).length;

  function writerReasoning(text) {
    const raw = String(text ?? '').replace(/`+[^`\r\n]*`+/g, '');
    return /(?:^|[\r\n])[ \t]*(?:>[ \t]*)*<\/?thinking_mode(?=[ \t\r\n/>]|$)/i.test(raw) ||
      /<thinking_mode(?:[ \t]+[^<>\r\n]*)?>[\s\S]*?<\/thinking_mode[ \t]*>/i.test(raw);
  }

  // Keycaps and emoji sequences count as emoji-only; bare digits and prose do not.
  function emojiLine(value) {
    if (typeof value !== 'string') return '';
    const line = value.trim(), symbols = line.replace(/[ \t]/g, '');
    return /^(?:[0-9#*]\uFE0F?\u20E3|[\p{Extended_Pictographic}\p{Emoji_Presentation}\uFE0F\u200D\u{1F3FB}-\u{1F3FF}])+$/u.test(symbols)
      && /[\p{Extended_Pictographic}\p{Emoji_Presentation}]|[0-9#*]\uFE0F?\u20E3/u.test(symbols) ? line : '';
  }

  function splitCallParts(item) {
    const text = String(item || ''), IN = '\n\nInput:\n', OUT = '\n\nOutput:\n';
    const inAt = text.indexOf(IN), outAt = text.indexOf(OUT, inAt < 0 ? 0 : inAt + IN.length);
    const headEnd = inAt >= 0 ? inAt : outAt >= 0 ? outAt : text.length;
    return {
      head: text.slice(0, headEnd),
      input: inAt >= 0 ? text.slice(inAt + IN.length, outAt >= 0 ? outAt : text.length) : '',
      output: outAt >= 0 ? text.slice(outAt + OUT.length) : '',
    };
  }

  function numberLines(snapshotText) {
    const snap = normalizeText(snapshotText);
    if (!snap) return '';
    return snap.split('\n').map((line, i) => line ? (i + 1) + ' | ' + line : (i + 1) + ' |').join('\n');
  }

  function compactPreviousPlan(prevPlan) {
    if (!prevPlan || !Array.isArray(prevPlan.blocks)) return [];
    return prevPlan.blocks
      .filter(b => b && typeof b.id === 'string' && !b.isFallback && !b.isFeedback)
      .map(b => ({
        id: b.id,
        kind: b.kind === 'related' ? 'related' : 'words',
        heading: b.heading || '',
        ...(b.kind === 'related' && b.summary ? { summary: b.summary } : {}),
        ranges: Array.isArray(b.ranges) ? b.ranges.map(r => [r[0], r[1]]) : [],
      }));
  }

  // @beacon[
  //   id=opc-pane@opcBlockPlanner.buildRequest,
  //   slice_labels=opc-composer,opc-pane,
  //   kind=ast,
  //   comment=Builds one Block Planner inference request through opcRefineCore.buildRequest: dedicated planner system prompt from refine-defaults.js, turn-delimited <chat-history>, stable turn/item block(s) carrying the single 1h cache mark (plus <chat-after> when wholeConversation), and volatile <chat-after>, compact <previous-plan>, and 1-based <numbered-draft> after the cache boundary.,
  // ]
  function buildRequest({ core = root.opcRefineCore, surface = 'reply', turn = {}, draft = '', prevPlan = null, wholeConversation = false } = {}) {
    const snapshotText = normalizeText(draft);
    const numbered = numberLines(snapshotText);
    const isNote = surface === 'note';
    const turnKind = turn?.kind === 'call' ? 'call' : turn?.kind === 'user' ? 'user' : 'assistant';

    let system = BLOCK_PLANNER_SYSTEM_PROMPT + (isNote ? BLOCK_PLANNER_NOTE_ADDITION : BLOCK_PLANNER_REPLY_ADDITION);
    if (turnKind === 'user') system += isNote ? BLOCK_PLANNER_USER_TURN_ADDITION.note : BLOCK_PLANNER_USER_TURN_ADDITION.reply;
    else if (turnKind === 'call') system += BLOCK_PLANNER_CALL_ADDITION;
    if (!isNote && wholeConversation) system += BLOCK_PLANNER_WHOLE_CONV_ADDITION;

    const includeConversation = turnKind !== 'call' || !!wholeConversation;
    const history = includeConversation ? String(turn?.history || '') : '';
    const historyBoundaries = history.trim() && Array.isArray(turn?.historyBoundaries) ? turn.historyBoundaries : [];
    const itemText = String(turn?.item || '');
    const afterText = includeConversation ? String(turn?.after || '') : '';
    const between = [];

    if (turnKind === 'call') {
      const { head, input, output } = splitCallParts(itemText);
      if (input.trim()) between.push({ text: fill(NOTE_WRITER_CALL_INPUT_PREAMBLE, { input }), stable: true });
      if (head.trim()) between.push({ text: fill(BLOCK_PLANNER_CALL_PREAMBLE, { subject: head }), stable: true });
      if (output.trim()) between.push({ text: fill(NOTE_WRITER_CALL_OUTPUT_PREAMBLE, { output }), stable: true });
    } else if (itemText.trim()) {
      between.push({
        text: isNote
          ? fill(REFINE_NOTE_ITEM_PREAMBLE, { noted_item: itemText })
          : fill(REPLY_TURN_PREAMBLE, { turn: itemText }),
        stable: true,
      });
    }

    if (afterText.trim() && wholeConversation) {
      between.push({
        text: fill(isNote ? REFINE_NOTE_AFTER_ITEM_PREAMBLE : REPLY_AFTER_TURN_PREAMBLE, { chat_after: afterText }),
        stable: true,
      });
    }

    if (afterText.trim() && !wholeConversation) {
      between.push({
        text: fill(isNote ? REFINE_NOTE_AFTER_ITEM_PREAMBLE : REPLY_AFTER_TURN_PREAMBLE, { chat_after: afterText }),
        stable: false,
      });
    }

    const prevCompact = compactPreviousPlan(prevPlan);
    if (prevCompact.length) {
      between.push({
        text: fill(BLOCK_PLANNER_PREV_PLAN_PREAMBLE, { previous_plan: JSON.stringify(prevCompact, null, 2) }),
        stable: false,
      });
    }

    const built = core.buildRequest({
      transcription: numbered,
      history,
      historyBoundaries,
      between,
      parts: {
        system,
        context: REFINE_DEFAULT_CONTEXT_PREAMBLE,
        transcription: BLOCK_PLANNER_DRAFT_PREAMBLE,
        finalfence: BLOCK_PLANNER_FINAL_FENCE,
      },
    });
    return { ...built, snapshotText };
  }

  function parsePlan(rawText) {
    const text = String(rawText ?? '');
    if (writerReasoning(text)) return { ok: false, reason: 'reasoning leakage in planner response' };
    const from = text.indexOf('{'), to = text.lastIndexOf('}');
    if (from < 0 || to <= from) return { ok: false, reason: 'no JSON object in planner response' };
    let parsed;
    try { parsed = JSON.parse(text.slice(from, to + 1)); }
    catch (_) { return { ok: false, reason: 'invalid JSON in planner response' }; }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) || !Array.isArray(parsed.blocks)) {
      return { ok: false, reason: 'planner JSON missing blocks array' };
    }
    for (const block of parsed.blocks) {
      if (!block || typeof block !== 'object') continue;
      if (typeof block.heading === 'string' && writerReasoning(block.heading)) return { ok: false, reason: 'reasoning leakage in block heading' };
      if (typeof block.summary === 'string' && writerReasoning(block.summary)) return { ok: false, reason: 'reasoning leakage in block summary' };
      if (Array.isArray(block.glue)) {
        for (const g of block.glue) {
          if (g && (writerReasoning(g.find || '') || writerReasoning(g.replace || ''))) {
            return { ok: false, reason: 'reasoning leakage in block glue' };
          }
        }
      }
    }
    return { ok: true, plan: parsed };
  }

  function teamsBreakSpans(text) {
    const spans = [];
    const paired = /^[ \t]*===MESSAGE_BREAK===[ \t]*$[\s\S]*?^[ \t]*===END_BREAK===[ \t]*$/gm;
    for (const m of text.matchAll(paired)) spans.push({ start: m.index, end: m.index + m[0].length });
    const marker = /^[ \t]*===(?:MESSAGE_BREAK|END_BREAK)===[ \t]*$/gm;
    for (const m of text.matchAll(marker)) {
      const start = m.index, end = start + m[0].length;
      if (!spans.some(sp => start >= sp.start && end <= sp.end)) spans.push({ start, end });
    }
    return spans;
  }

  function applyGlue(text, glueList, structure = root.opcStructure) {
    const list = Array.isArray(glueList) ? glueList : [];
    if (!text || !list.length) return { text, applied: 0, skipped: [] };
    const locate = structure?.locate;
    if (typeof locate !== 'function') return { text, applied: 0, skipped: list.map(g => ({ ...g, why: 'no locator' })) };
    const protectedSpans = teamsBreakSpans(text);
    const accepted = [], skipped = [];
    const capped = list.slice(0, MAX_GLUE_PER_BLOCK);
    if (list.length > MAX_GLUE_PER_BLOCK) {
      for (const extra of list.slice(MAX_GLUE_PER_BLOCK)) skipped.push({ ...extra, why: 'over glue cap' });
    }
    for (const g of capped) {
      if (!g || typeof g.find !== 'string' || typeof g.replace !== 'string' || !g.find || g.find === g.replace) {
        skipped.push({ find: g?.find, replace: g?.replace, why: 'invalid glue entry' });
        continue;
      }
      const findWords = anchorWords(g.find), replaceWords = anchorWords(g.replace);
      if (findWords > MAX_GLUE_FIND_WORDS) {
        skipped.push({ ...g, why: 'find too long' });
        continue;
      }
      if (replaceWords - findWords > MAX_GLUE_ADDED_WORDS) {
        skipped.push({ ...g, why: 'adds too many words' });
        continue;
      }
      const at = locate(text, g.find, text.length);
      if (at.why) {
        skipped.push({ ...g, why: at.why });
        continue;
      }
      if (protectedSpans.some(sp => at.start < sp.end && sp.start < at.end)) {
        skipped.push({ ...g, why: 'touches teams break' });
        continue;
      }
      if (accepted.some(e => at.start < e.end && e.start < at.end)) {
        skipped.push({ ...g, why: 'overlaps another' });
        continue;
      }
      accepted.push({ start: at.start, end: at.end, find: g.find, replace: g.replace });
    }
    if (!accepted.length) return { text, applied: 0, skipped };
    let out = text;
    for (const e of [...accepted].sort((a, b) => b.start - a.start)) {
      out = out.slice(0, e.start) + e.replace + out.slice(e.end);
    }
    // Trim only leading/trailing blank lines left if glue removed a full boundary line.
    const trimmedLines = trimBlankLines(out.split('\n'));
    return { text: trimmedLines.join('\n'), applied: accepted.length, skipped };
  }

  function trimBlankLines(lineArray) {
    let start = 0, end = lineArray.length;
    while (start < end && !lineArray[start].trim()) start++;
    while (end > start && !lineArray[end - 1].trim()) end--;
    return lineArray.slice(start, end);
  }

  function normalizeRanges(rawRanges, lineCount) {
    if (!Array.isArray(rawRanges) || lineCount <= 0) return [];
    const out = [];
    for (const pair of rawRanges) {
      if (!Array.isArray(pair) || pair.length < 2) continue;
      const s = pair[0], e = pair[1];
      if (!Number.isInteger(s) || !Number.isInteger(e) || s < 1 || s > lineCount || e < s) continue;
      out.push([s, Math.min(e, lineCount)]);
    }
    return out;
  }

  function lineSpanForSubstring(snap, needle) {
    const at = snap.indexOf(needle);
    if (at < 0) return [];
    const end = at + needle.length;
    const matched = [];
    let pos = 0, ln = 1;
    for (const line of snap.split('\n')) {
      const lineStart = pos, lineEnd = pos + line.length;
      if (lineEnd > at && lineStart < end) matched.push(ln);
      pos = lineEnd + 1;
      ln++;
    }
    return matched;
  }

  function fallbackPlan(snapshotText) {
    const snap = normalizeText(snapshotText);
    const lines = snap ? snap.split('\n') : [];
    const trimmed = trimBlankLines(lines);
    const danText = trimmed.join('\n');
    const blocks = danText.trim() ? [{
      id: '__unplaced__',
      kind: 'words',
      heading: 'Your words',
      summary: '',
      danText,
      ranges: lines.length ? [[1, lines.length]] : [],
      glueApplied: 0,
      glueSkipped: [],
      keptSummary: false,
      isFallback: true,
    }] : [];
    return {
      snapshotText: snap,
      lineCount: lines.length,
      blocks,
      omittedRanges: [],
      hasUnplaced: blocks.length > 0,
      keptCount: 0,
    };
  }

  // @beacon[
  //   id=opc-pane@opcBlockPlanner.assemble,
  //   slice_labels=opc-composer,opc-pane,
  //   kind=ast,
  //   comment=Deterministically materializes a Block Planner JSON reply against immutable snapshotText: rejects reasoning leakage, collapses multi-related tool-call blocks, enforces single-owner 1..N line claiming with exact verbatim slices, applies bounded break-only glue through opcStructure.locate (never touching Teams breaks), resolves summary:"keep" from prevPlan (degrading unknown keep to words), protects trailing emoji and feedback requests from omit, places any unclaimed substantive line into a final verbatim __unplaced__ pill, and reconciles default-selected pill choices.,
  // ]
  function assemble(snapshotText, rawText, prevPlan = null, {
    surface = 'reply',
    isCall = false,
    prevSelectedById = {},
    prevActiveId = null,
    structure = root.opcStructure,
  } = {}) {
    const snap = normalizeText(snapshotText);
    const lines = snap ? snap.split('\n') : [];
    const N = lines.length;

    const parsed = parsePlan(rawText);
    if (!parsed.ok) return { ok: false, reason: parsed.reason };

    const prevById = new Map();
    for (const pb of prevPlan?.blocks || []) {
      if (pb && typeof pb.id === 'string' && pb.id && !pb.isFallback && !pb.isFeedback) prevById.set(pb.id, pb);
    }

    const usedIds = new Set();
    let autoSeq = 1;
    const allocId = candidate => {
      const clean = typeof candidate === 'string' ? candidate.trim() : '';
      if (clean && !RESERVED_IDS.has(clean) && !usedIds.has(clean)) {
        usedIds.add(clean);
        return clean;
      }
      while (usedIds.has('b' + autoSeq)) autoSeq++;
      const id = 'b' + autoSeq++;
      usedIds.add(id);
      return id;
    };

    const rawBlocks = [];
    for (let i = 0; i < parsed.plan.blocks.length; i++) {
      const b = parsed.plan.blocks[i];
      if (!b || typeof b !== 'object') continue;
      const id = allocId(b.id);
      let kind = b.kind === 'related' ? 'related' : 'words';
      const heading = String(b.heading ?? '').replace(/^\s*#{1,6}[ \t]+/, '').replace(/\s+/g, ' ').trim() || ('Topic ' + (i + 1));
      let summary = '', keptSummary = false;
      if (kind === 'related') {
        const rawSummary = typeof b.summary === 'string' ? b.summary.trim() : '';
        if (rawSummary === 'keep') {
          const prev = prevById.get(id);
          if (prev && prev.kind === 'related' && typeof prev.summary === 'string' && prev.summary.trim()) {
            summary = prev.summary;
            keptSummary = true;
          } else {
            // Fail closed: unknown id or no prior summary degrades to words-only (preserving Dan's lines verbatim).
            kind = 'words';
            summary = '';
          }
        } else if (rawSummary) {
          summary = rawSummary;
        } else {
          kind = 'words';
          summary = '';
        }
      }
      rawBlocks.push({
        id,
        kind,
        heading,
        summary,
        keptSummary,
        ranges: normalizeRanges(b.ranges, N),
        glue: Array.isArray(b.glue) ? b.glue : [],
      });
    }

    // Tool-call collapse: at most one related block; words blocks stay separate.
    if (isCall) {
      const related = rawBlocks.filter(b => b.kind === 'related');
      if (related.length > 1) {
        const firstIdx = rawBlocks.indexOf(related[0]);
        const merged = {
          id: related[0].id,
          kind: 'related',
          heading: related[0].heading,
          summary: related.map(b => b.summary).filter(Boolean).join('\n\n'),
          keptSummary: related.every(b => b.keptSummary),
          ranges: related.flatMap(b => b.ranges),
          glue: related.flatMap(b => b.glue),
        };
        const collapsed = [];
        for (let i = 0; i < rawBlocks.length; i++) {
          if (i === firstIdx) collapsed.push(merged);
          else if (rawBlocks[i].kind !== 'related') collapsed.push(rawBlocks[i]);
        }
        rawBlocks.splice(0, rawBlocks.length, ...collapsed);
      }
    }

    // Protected lines: trailing emoji-only line and witnessed feedback request line(s).
    const protectedLines = new Set();
    let existingEmojiLine = 0;
    for (let ln = N; ln >= 1; ln--) {
      if (lines[ln - 1].trim()) {
        if (emojiLine(lines[ln - 1])) {
          existingEmojiLine = ln;
          protectedLines.add(ln);
        }
        break;
      }
    }

    let validFeedback = null;
    if (surface === 'reply' && !existingEmojiLine && parsed.plan.feedback && typeof parsed.plan.feedback === 'object' && !Array.isArray(parsed.plan.feedback)) {
      const fb = parsed.plan.feedback;
      const answer = emojiLine(fb.answer);
      if (answer && typeof fb.request === 'string' && fb.request.trim() && snap.includes(fb.request)) {
        validFeedback = { request: fb.request, answer };
        for (const ln of lineSpanForSubstring(snap, fb.request)) protectedLines.add(ln);
      }
    }

    // Single-owner line claiming across blocks (1..N).
    const claimed = new Uint8Array(N + 1); // 0 = unclaimed, 1 = block, 2 = omitted
    const assembledBlocks = [];

    for (const block of rawBlocks) {
      const runs = [];
      for (const [s, e] of block.ranges) {
        let runStart = 0;
        for (let ln = s; ln <= e; ln++) {
          if (claimed[ln] === 0) {
            claimed[ln] = 1;
            if (!runStart) runStart = ln;
          } else if (runStart) {
            runs.push([runStart, ln - 1]);
            runStart = 0;
          }
        }
        if (runStart) runs.push([runStart, e]);
      }

      // Merge immediately adjacent runs in the same block so contiguous ranges never gain a synthetic blank line.
      const mergedRuns = [];
      for (const [s, e] of runs) {
        const last = mergedRuns.at(-1);
        if (last && last[1] + 1 === s) last[1] = e;
        else mergedRuns.push([s, e]);
      }

      const sliceParts = [];
      for (const [s, e] of mergedRuns) {
        const trimmed = trimBlankLines(lines.slice(s - 1, e));
        if (trimmed.length) sliceParts.push(trimmed.join('\n'));
      }
      const rawSlice = sliceParts.join('\n\n');
      const glueOut = rawSlice && block.glue.length ? applyGlue(rawSlice, block.glue, structure) : { text: rawSlice, applied: 0, skipped: [] };

      if (!glueOut.text.trim() && !(block.kind === 'related' && block.summary.trim())) continue;

      assembledBlocks.push({
        id: block.id,
        kind: block.kind,
        heading: block.heading,
        summary: block.summary,
        danText: glueOut.text,
        ranges: mergedRuns,
        glueApplied: glueOut.applied,
        glueSkipped: glueOut.skipped,
        keptSummary: block.keptSummary,
      });
    }

    // Omit pass: only unclaimed, non-protected lines (block claims always win).
    const omittedRanges = [];
    for (const [s, e] of normalizeRanges(parsed.plan.omit, N)) {
      let runStart = 0;
      for (let ln = s; ln <= e; ln++) {
        if (claimed[ln] === 0 && !protectedLines.has(ln)) {
          claimed[ln] = 2;
          if (!runStart) runStart = ln;
        } else if (runStart) {
          omittedRanges.push([runStart, ln - 1]);
          runStart = 0;
        }
      }
      if (runStart) omittedRanges.push([runStart, e]);
    }

    // No words lost: every remaining unclaimed substantive line lands in a final visible verbatim pill.
    const unplacedSegs = [];
    let segStart = 0;
    for (let ln = 1; ln <= N; ln++) {
      if (claimed[ln] === 0) {
        if (!segStart) segStart = ln;
      } else if (segStart) {
        unplacedSegs.push([segStart, ln - 1]);
        segStart = 0;
      }
    }
    if (segStart) unplacedSegs.push([segStart, N]);

    const unplacedParts = [], unplacedRanges = [];
    for (const [s, e] of unplacedSegs) {
      let a = s, b = e;
      while (a <= b && !lines[a - 1].trim()) a++;
      while (b >= a && !lines[b - 1].trim()) b--;
      if (a <= b) {
        unplacedRanges.push([a, b]);
        unplacedParts.push(lines.slice(a - 1, b).join('\n'));
      }
    }
    if (unplacedParts.length) {
      assembledBlocks.push({
        id: '__unplaced__',
        kind: 'words',
        heading: 'Your remaining words',
        summary: '',
        danText: unplacedParts.join('\n\n'),
        ranges: unplacedRanges,
        glueApplied: 0,
        glueSkipped: [],
        keptSummary: false,
        isFallback: true,
      });
    }

    // Witnessed emoji feedback (Reply only).
    if (validFeedback) {
      assembledBlocks.push({
        id: '__feedback__',
        kind: 'words',
        heading: 'Reply agent feedback',
        summary: '',
        danText: validFeedback.answer,
        ranges: [],
        glueApplied: 0,
        glueSkipped: [],
        keptSummary: false,
        isFeedback: true,
      });
    }

    // Selection & viewed-pill reconciliation (selected by default!).
    const selectedById = {};
    for (const b of assembledBlocks) {
      selectedById[b.id] = Object.hasOwn(prevSelectedById || {}, b.id) ? !!prevSelectedById[b.id] : true;
    }
    const activeBlockId = prevActiveId && assembledBlocks.some(b => b.id === prevActiveId)
      ? prevActiveId
      : (assembledBlocks[0]?.id ?? null);

    return {
      ok: true,
      plan: {
        snapshotText: snap,
        lineCount: N,
        blocks: assembledBlocks,
        omittedRanges,
        hasUnplaced: assembledBlocks.some(b => b.isFallback),
        keptCount: assembledBlocks.filter(b => b.keptSummary).length,
      },
      selectedById,
      activeBlockId,
    };
  }

  function formatSummaryWithHeading(heading, summary) {
    const clean = String(summary || '').trim();
    if (!clean) return '';
    if (/^\s*#{1,6}[ \t]+/.test(clean)) return clean;
    return '### ' + String(heading || 'Topic').trim() + '\n' + clean;
  }

  function buildReplySubmission({ plan, selectedById = {}, replyDescriptor, target = null, formatSection = root.opcReply?.section } = {}) {
    const blocks = Array.isArray(plan?.blocks) ? plan.blocks : [];
    const chosen = blocks.filter(b => selectedById[b.id] !== false && typeof b.danText === 'string' && b.danText.trim());
    if (!chosen.length) return { text: '', replySegments: null, count: 0 };

    const sections = [], segments = [];
    let hasQuote = false;
    for (const b of chosen) {
      const dan = b.danText.trim();
      if (b.kind === 'related' && b.summary && b.summary.trim()) {
        if (typeof formatSection !== 'function') throw new Error('Reply section formatter unavailable.');
        const headedSummary = formatSummaryWithHeading(b.heading, b.summary);
        const prefix = formatSection(replyDescriptor, { summary: headedSummary, text: '' }, target);
        hasQuote = true;
        segments.push({ kind: 'quote', text: prefix.trim() });
        segments.push({ kind: 'dan', text: dan });
        sections.push(formatSection(replyDescriptor, { summary: headedSummary, text: dan }, target));
      } else {
        segments.push({ kind: 'dan', text: dan });
        sections.push(dan);
      }
    }
    return {
      text: sections.join('\n\n---\n\n'),
      replySegments: hasQuote ? segments : null,
      count: chosen.length,
    };
  }

  function readNotePartsMeta(override) {
    if (override) return override;
    const m = typeof root.opcAppMetadata?.get === 'function' ? root.opcAppMetadata.get() : root.opcAppMetadata;
    return m?.note_parts || null;
  }

  function buildNoteSubmission({ plan, selectedById = {}, isCall = false, notePartsMeta = null } = {}) {
    const meta = readNotePartsMeta(notePartsMeta);
    const blocks = Array.isArray(plan?.blocks) ? plan.blocks : [];
    const chosen = blocks.filter(b => selectedById[b.id] !== false && ((b.danText && b.danText.trim()) || (b.summary && b.summary.trim())));
    if (!chosen.length) {
      const limit = meta?.note_limit;
      return { text: '', parts: null, count: 0, overLimit: false, limit };
    }

    const sep = isCall ? '\n\n' : '\n\n---\n\n';
    const hasRelated = chosen.some(b => b.kind === 'related' && b.summary && b.summary.trim());
    const parts = [];
    let text = '';

    if (hasRelated) {
      for (let i = 0; i < chosen.length; i++) {
        const b = chosen[i];
        if (i > 0) parts.push({ kind: 'summary', authorship_source: 'writer_structured', text: sep, source_refs: [] });
        const dan = String(b.danText || '').trim();
        if (b.kind === 'related' && b.summary && b.summary.trim()) {
          const sumBody = formatSummaryWithHeading(b.heading, b.summary);
          const header = '**Topic summary:**\n' + sumBody + (dan ? "\n\n**Dan's words:**\n" : '');
          parts.push({ kind: 'summary', authorship_source: 'writer_structured', text: header, source_refs: [] });
          if (dan) parts.push({ kind: 'dan', authorship_source: 'human_typed', text: dan, source_refs: [] });
        } else {
          parts.push({ kind: 'summary', authorship_source: 'writer_structured', text: "**Dan's words:**\n", source_refs: [] });
          parts.push({ kind: 'dan', authorship_source: 'human_typed', text: dan, source_refs: [] });
        }
      }
      text = parts.map(p => p.text).join('');
    } else {
      text = chosen.map(b => String(b.danText || '').trim()).filter(Boolean).join(sep);
      parts.push({ kind: 'dan', authorship_source: 'human_typed', text, source_refs: [] });
    }

    const limit = meta?.note_limit;
    const overLimit = typeof limit === 'number' && text.length > limit;
    const validParts = meta && Array.isArray(meta.kinds) && Array.isArray(meta.sources)
      ? (parts.every(p => meta.kinds.includes(p.kind) && meta.sources.includes(p.authorship_source)) ? parts : null)
      : parts;
    return { text, parts: validParts, count: chosen.length, overLimit, limit };
  }

  const TYPING_IDLE_MS = 1500;
  const HOLD_MS = 450;
  const HOLD_SLOP = 12;
  const PILL_COLORS = ['#63a7ff', '#6acb80', '#efa451', '#b499ed', '#5fc5c4', '#ee86b1', '#f5c518', '#ed7b78'];

  function wirePlanPill(chip, { onTap, onToggle, holdMs = HOLD_MS, holdSlop = HOLD_SLOP, timers = root, keepFocus = null } = {}) {
    let press = null, swallowClick = false;
    const clear = () => {
      if (press?.timer) timers.clearTimeout(press.timer);
      press = null;
    };
    const onDown = event => {
      if (event.isPrimary === false || (typeof event.button === 'number' && event.button > 0)) return;
      if (keepFocus?.(event)) event.preventDefault();
      swallowClick = false;
      clear();
      const rec = { id: event.pointerId, x: event.clientX || 0, y: event.clientY || 0, held: false, moved: false, timer: null };
      rec.timer = timers.setTimeout(() => {
        if (press !== rec || rec.moved) return;
        rec.held = true;
        swallowClick = true;
        onToggle?.();
      }, holdMs);
      press = rec;
    };
    const onMove = event => {
      if (!press || (press.id !== undefined && event.pointerId !== undefined && event.pointerId !== press.id)) return;
      if (Math.hypot((event.clientX || 0) - press.x, (event.clientY || 0) - press.y) > holdSlop) {
        press.moved = true;
        clear();
      }
    };
    const onCancel = () => clear();
    const onUp = event => {
      const rec = press;
      clear();
      if (!rec || (rec.id !== undefined && event.pointerId !== undefined && event.pointerId !== rec.id)) return;
      if (rec.held || rec.moved) return;
      if (Math.hypot((event.clientX || 0) - rec.x, (event.clientY || 0) - rec.y) > holdSlop) return;
      swallowClick = true;
      onTap?.();
    };
    const onContext = event => {
      event.preventDefault();
      clear();
      swallowClick = true;
      onToggle?.();
    };
    const onClick = event => {
      if (swallowClick && event.detail !== 0) {
        swallowClick = false;
        event.preventDefault();
        return;
      }
      swallowClick = false;
      onTap?.();
    };
    const onKey = event => {
      if (event.key === ' ') { event.preventDefault(); onToggle?.(); }
      else if (event.key === 'Enter') { event.preventDefault(); onTap?.(); }
    };
    chip.addEventListener('pointerdown', onDown);
    chip.addEventListener('pointermove', onMove);
    chip.addEventListener('pointercancel', onCancel);
    chip.addEventListener('pointerup', onUp);
    chip.addEventListener('contextmenu', onContext);
    chip.addEventListener('click', onClick);
    chip.addEventListener('keydown', onKey);
    return () => {
      clear();
      chip.removeEventListener('pointerdown', onDown);
      chip.removeEventListener('pointermove', onMove);
      chip.removeEventListener('pointercancel', onCancel);
      chip.removeEventListener('pointerup', onUp);
      chip.removeEventListener('contextmenu', onContext);
      chip.removeEventListener('click', onClick);
      chip.removeEventListener('keydown', onKey);
    };
  }

  // @beacon[
  //   id=opc-pane@opcBlockPlanner.mountTwoBox,
  //   slice_labels=opc-composer,opc-pane,
  //   kind=ast,
  //   comment=Shared desktop and phone /m Two-Box UI for Reply and Chat-Turn Note: horizontally scrollable planned-pill strip (default selected; tap views, 450 ms hold or right-click toggles, >12 px swipe cancels), read-only active-pill preview above one uncropped editable speaking box with 1.5 s typing debounce and structure violet flash, and only two bottom controls (Record and refine + Send/Save). No dummy pill, no R/A/B, no Short/Full, no After ---, no picker.,
  // ]
  function mountTwoBox(options) {
    const {
      composer: c,
      boxId,
      surface = 'reply',
      sheet = false,
      document: doc = root.document,
      engine,
      title = '',
      subtitle = '',
      placeholder = '',
      deleteLabel = surface === 'reply' ? 'Delete reply' : 'Delete note',
      deleteClass = surface === 'reply' ? 'opc-reply-delete' : 'opc-note-delete',
      closeClass = surface === 'reply' ? 'opc-reply-close' : 'opc-note-close',
      sendLabel = surface === 'reply' ? 'Send' : 'Save',
      finishLabel = surface === 'reply' ? 'Finish and send' : 'Finish and save',
      showDelete = () => true,
      onDelete = null,
      onClose = () => {},
      onSend = () => {},
      onRefineShortcut = null,
      allowEmptySend = () => false,
      messageView = null,
      topExtra = [],
      abovePills = null,
      onNotice = () => {},
      statusText = null,
      onPaintExtra = null,
      noteLimit = null,
      timers = root,
      typingIdleMs = TYPING_IDLE_MS,
      holdMs = HOLD_MS,
      holdSlop = HOLD_SLOP,
    } = options;

    const el = (tag, cls, text) => {
      const n = doc.createElement(tag);
      if (cls) n.className = cls;
      if (text !== undefined) n.textContent = text;
      return n;
    };
    const keepFocus = event => {
      if (!sheet || engine?.keyboardUp?.(textarea)) { event?.preventDefault?.(); return true; }
      return false;
    };
    const button = (label, cls, action) => {
      const b = el('button', 'opc-note-button ' + cls, label);
      b.type = 'button';
      b.addEventListener('pointerdown', keepFocus);
      if (action) b.addEventListener('click', action);
      return b;
    };

    const layer = el('div', 'opc-note-editor opc-two-box' + (surface === 'reply' ? ' opc-reply' : ''));
    const panel = el('div', 'opc-note-panel');
    const work = sheet ? panel : el('div', 'opc-note-work');
    layer.dataset.layout = sheet ? 'sheet' : 'panel';
    layer.dataset.surface = surface;
    layer.setAttribute('role', 'dialog');
    layer.setAttribute('aria-modal', 'true');
    layer.setAttribute('aria-label', surface === 'reply' ? 'Reply' : String(title || 'Note'));

    const top = el('div', 'opc-note-top');
    const titleEl = el('h2', 'opc-note-title', String(title));
    const deleteButton = button(deleteLabel, deleteClass, () => onDelete?.());
    const closeButton = button('✕', closeClass, () => onClose?.());
    closeButton.title = surface === 'reply'
      ? 'Close Reply, keeping its words and any work already running.'
      : 'Close without saving; your words stay in the composer.';
    top.append(titleEl);
    for (const extra of topExtra || []) if (extra) top.append(extra);
    top.append(deleteButton, closeButton);

    const whereEl = subtitle ? el('p', 'opc-note-where', String(subtitle)) : null;

    const pillStrip = el('div', 'opc-plan-pills dr-row');
    pillStrip.setAttribute('role', 'toolbar');
    pillStrip.setAttribute('aria-label', 'Planned topic pills');
    pillStrip.hidden = true;

    const preview = el('section', 'opc-plan-preview');
    preview.setAttribute('aria-label', 'Selected pill preview');
    preview.hidden = true;
    const previewHead = el('div', 'opc-plan-preview-head');
    const previewTitle = el('strong', 'opc-plan-preview-title');
    const previewBadge = el('span', 'opc-plan-preview-badge');
    const previewUpdating = el('span', 'opc-plan-preview-updating', 'Updating pills…');
    previewUpdating.hidden = true;
    previewHead.append(previewTitle, previewBadge, previewUpdating);
    const previewBody = el('div', 'opc-plan-preview-body');
    preview.append(previewHead, previewBody);
    preview.addEventListener('pointerdown', event => {
      if (sheet && engine?.keyboardUp?.(textarea) && !event.target.closest?.('a')) event.preventDefault();
    });

    const textarea = el('textarea', 'opc-note-text');
    textarea.spellcheck = true;
    textarea.setAttribute('autocapitalize', 'sentences');
    textarea.setAttribute('aria-label', surface === 'reply' ? 'Your words' : 'Note');
    if (placeholder) textarea.placeholder = placeholder;
    if (Number.isInteger(noteLimit) && noteLimit > 0) textarea.maxLength = noteLimit;

    const entry = engine?.textEntry ? engine.textEntry(textarea, sheet) : { node: textarea, abort() {} };
    const status = el('div', 'opc-note-status');
    status.setAttribute('role', 'status');
    const local = el('small', 'opc-note-local');
    local.setAttribute('role', 'status');
    const workStatus = el('div', 'opc-structure-text');
    workStatus.setAttribute('role', 'status');
    const undo = button('Undo', 'opc-note-undo', () => {
      const p = currentPill();
      if (!p) return;
      const out = c.undo(p.id);
      if (out.refused) onNotice(out.refused, true);
    });
    const cancel = button('✕ Cancel ' + (surface === 'reply' ? 'send' : 'save'), 'opc-structure-cancel');
    const structureBar = el('div', 'opc-structure-bar');
    structureBar.append(workStatus, undo, cancel);
    const restore = button('Restore deleted draft', 'dr-restore');
    restore.title = 'Restore the last deleted draft from the one bin slot.';
    const ownerStatus = el('p', 'opc-composer-owner');
    const takeBack = button('Take back', 'opc-composer-take-back');

    const actions = el('div', 'opc-note-actions');
    const tools = el('span', 'opc-note-tools');
    const end = el('span', 'opc-note-end');
    const controls = root.opcComposerView.controls(doc, {
      finishSend: true,
      finishLabel,
      idleLabel: 'Record and refine',
    });
    const go = button(sendLabel, 'opc-note-save', () => {
      cancelTypingTimer();
      onSend?.();
    });
    tools.append(controls.node);
    end.append(go);
    actions.append(tools, end);

    if (messageView?.node) {
      layer.dataset.message = 'true';
      panel.dataset.message = 'small';
    }
    work.append(top);
    if (whereEl) work.append(whereEl);
    if (abovePills) work.append(abovePills);
    if (sheet && messageView?.node) work.append(messageView.node);
    work.append(pillStrip, preview, entry.node, structureBar, restore, ownerStatus, takeBack, local, status, actions);
    if (!sheet) {
      if (messageView?.node) panel.append(messageView.node);
      panel.append(work);
    }
    layer.append(panel);

    let typingTimer = null;
    const cancelTypingTimer = () => {
      if (typingTimer) { timers.clearTimeout(typingTimer); typingTimer = null; }
    };
    const currentPill = () => {
      const s = c.state();
      return s.pills[s.shown[boxId]] || null;
    };
    const schedulePlanAfterTyping = () => {
      cancelTypingTimer();
      typingTimer = timers.setTimeout(() => {
        typingTimer = null;
        const s = c.state(), p = s.pills[s.shown[boxId]];
        if (!s.owner || !p || p.phase !== 'writing' || p.work.length) return;
        if (!p.text.trim()) return;
        if (p.text === p.meta?.plan?.snapshotText) return;
        c.planTrigger(p.id);
      }, typingIdleMs);
    };
    const onInput = () => {
      schedulePlanAfterTyping();
      options.onInput?.();
    };
    textarea.addEventListener('input', onInput);

    const binding = root.opcComposerView.mount({
      composer: c,
      box: boxId,
      textarea,
      ...controls,
      restoreButton: restore,
      cancelSend: cancel,
      ownerStatus,
      takeBack,
      status: workStatus,
      notice: (text, error) => onNotice(text, error),
      statusText,
      onFinish: send => {
        cancelTypingTimer();
        c.finish({ send });
      },
    });

    const chipEntries = new Map();
    let lastPreviewKey = '';
    let lastStructureEvent = null;
    let flashTimer = null;
    let undoEventSeen = null;
    let undoFaceRedo = false;

    const effectiveBlocks = p => {
      if (!p) return { blocks: [], selectedById: {}, activeBlockId: null, isFallbackOnly: false };
      if (p.meta?.plan && Array.isArray(p.meta.plan.blocks) && p.meta.plan.blocks.length) {
        return {
          blocks: p.meta.plan.blocks,
          selectedById: p.meta.selectedById || {},
          activeBlockId: p.meta.activeBlockId || p.meta.plan.blocks[0]?.id || null,
          isFallbackOnly: false,
        };
      }
      if (p.text.trim()) {
        const fb = fallbackPlan(p.text);
        return {
          blocks: fb.blocks,
          selectedById: { __unplaced__: true },
          activeBlockId: fb.blocks[0]?.id || null,
          isFallbackOnly: true,
        };
      }
      return { blocks: [], selectedById: {}, activeBlockId: null, isFallbackOnly: false };
    };

    const renderPreviewBody = block => {
      previewBody.textContent = '';
      if (!block) return;
      if (block.kind === 'related' && block.summary) {
        const quote = el('div', 'opc-plan-quote');
        quote.append(el('div', 'opc-plan-quote-caption', surface === 'reply' ? 'Summary of earlier turn:' : 'Topic summary:'));
        const summaryEl = el('div', 'opc-plan-quote-text opc-note-md');
        const headed = formatSummaryWithHeading(block.heading, block.summary);
        if (engine?.drawBlock) engine.drawBlock(summaryEl, headed);
        else summaryEl.textContent = headed;
        quote.append(summaryEl);
        previewBody.append(quote);
      } else {
        const caption = block.isFallback ? 'Unplaced lines · kept verbatim'
          : block.isFeedback ? 'Reply agent feedback'
          : 'New topic · your words only';
        previewBody.append(el('div', 'opc-plan-words-caption', caption));
      }
      if (block.danText) {
        previewBody.append(el('div', 'opc-plan-dan-words', block.danText));
      }
    };

    const els = {
      layer, panel, work, top, titleEl, deleteButton, closeButton, pillStrip, preview, previewTitle,
      previewBadge, previewUpdating, previewBody, textarea, entry, status, local, workStatus, undo,
      cancel, structureBar, restore, ownerStatus, takeBack, actions, controls, go,
      microphone: controls.microphone,
    };

    function paint(s) {
      const p = s.pills[s.shown[boxId]] || null;
      const head = p?.work[0] || null;
      const frozen = !!p && ['waiting', 'sending'].includes(p.phase);
      const planning = !!p && p.work.some(j => j.kind === 'structure' || j.kind === 'plan');

      // Violet flash on structure apply (observed from metadata-only composer diagnostics).
      const lastDiag = c.diagnostics?.().at(-1);
      if (lastDiag && lastDiag.n !== lastStructureEvent) {
        lastStructureEvent = lastDiag.n;
        if (lastDiag.pill === p?.id && lastDiag.event === 'jobDone' && lastDiag.outcome &&
            (lastDiag.outcome[0] === 'structure' || lastDiag.outcome[0] === 'background-structure') &&
            lastDiag.outcome[1] === 'changed') {
          textarea.classList.remove('opc-structured');
          void textarea.offsetWidth;
          textarea.classList.add('opc-structured');
          timers.clearTimeout(flashTimer);
          flashTimer = timers.setTimeout(() => textarea.classList.remove('opc-structured'), 1600);
        }
        if (lastDiag.pill === p?.id && lastDiag.n !== undoEventSeen) {
          undoEventSeen = lastDiag.n;
          if (lastDiag.event === 'undo') undoFaceRedo = !undoFaceRedo;
          else if (lastDiag.event === 'type' || lastDiag.event === 'jobDone') undoFaceRedo = false;
        }
      }

      // Render planned pills (no dummy pill, no +, no per-pill x).
      const { blocks, selectedById, activeBlockId, isFallbackOnly } = effectiveBlocks(p);
      pillStrip.hidden = !blocks.length;
      const wanted = new Set(blocks.map(b => b.id));
      for (const [id, entryChip] of chipEntries) {
        if (!wanted.has(id)) { entryChip.stop(); entryChip.node.remove(); chipEntries.delete(id); }
      }
      let nextNode = null;
      for (let i = blocks.length - 1; i >= 0; i--) {
        const b = blocks[i];
        let entryChip = chipEntries.get(b.id);
        if (!entryChip) {
          const chip = el('button', 'opc-plan-pill dr-chip');
          chip.type = 'button';
          chip.dataset.blockId = b.id;
          const mark = el('span', 'opc-plan-pill-mark');
          mark.setAttribute('aria-hidden', 'true');
          const label = el('span', 'opc-plan-pill-label dr-label');
          chip.append(mark, label);
          const blockId = b.id;
          const stop = wirePlanPill(chip, {
            holdMs,
            holdSlop,
            timers,
            keepFocus,
            onTap: () => {
              const cur = currentPill();
              if (!cur || isFallbackOnly) return;
              c.annotate(cur.id, { activeBlockId: blockId });
            },
            onToggle: () => {
              const cur = currentPill();
              if (!cur || isFallbackOnly) return;
              c.togglePlanPill(cur.id, blockId);
            },
          });
          entryChip = { node: chip, mark, label, stop };
          chipEntries.set(b.id, entryChip);
        }
        if (entryChip.node.parentNode !== pillStrip || entryChip.node.nextSibling !== nextNode) {
          pillStrip.insertBefore(entryChip.node, nextNode);
        }
        nextNode = entryChip.node;
      }

      let selectedCount = 0;
      let activeBlock = null;
      blocks.forEach((b, idx) => {
        const entryChip = chipEntries.get(b.id);
        if (!entryChip) return;
        const isSelected = selectedById[b.id] !== false;
        const isActive = b.id === activeBlockId || (!activeBlockId && idx === 0);
        if (isSelected && (b.danText?.trim() || (surface === 'note' && b.summary?.trim()))) selectedCount++;
        if (isActive) activeBlock = b;
        entryChip.node.style.setProperty('--plan-pill-color', PILL_COLORS[idx % PILL_COLORS.length]);
        entryChip.node.dataset.kind = b.kind;
        entryChip.node.dataset.selected = String(isSelected);
        entryChip.node.dataset.active = String(isActive);
        entryChip.node.dataset.fallback = String(!!b.isFallback);
        entryChip.node.setAttribute('aria-pressed', String(isActive));
        entryChip.mark.textContent = isSelected ? '✓' : '○';
        entryChip.label.textContent = b.heading || ('Topic ' + (idx + 1));
        entryChip.node.title = (isSelected ? 'Included' : 'Excluded') + ' · tap to view, hold' + (sheet ? '' : ' or right-click') + ' to ' + (isSelected ? 'exclude' : 'include');
        entryChip.node.disabled = !s.owner || frozen;
      });

      // Read-only preview above speaking box (never blanked while updating!).
      preview.hidden = !activeBlock;
      previewUpdating.hidden = !planning;
      if (activeBlock) {
        const isSelected = selectedById[activeBlock.id] !== false;
        previewTitle.textContent = activeBlock.heading || 'Topic';
        previewBadge.textContent = isSelected ? 'Included' : 'Excluded (hold pill to include)';
        previewBadge.dataset.selected = String(isSelected);
        const key = [activeBlock.id, activeBlock.kind, activeBlock.heading, activeBlock.summary, activeBlock.danText, !!activeBlock.isFallback, !!activeBlock.isFeedback].join('\u0000');
        if (key !== lastPreviewKey) {
          lastPreviewKey = key;
          renderPreviewBody(activeBlock);
          previewBody.scrollTop = 0;
        }
      }

      // Status / structure bar (hidden when idle).
      const boxPills = (s.order[boxId] || []).map(id => s.pills[id]).filter(Boolean);
      const waiting = boxPills.some(x => x.phase === 'waiting');
      const failed = boxPills.some(x => x.phase === 'failed');
      undo.hidden = p?.undo == null;
      undo.disabled = !s.owner || frozen || p?.undo == null;
      undo.textContent = undoFaceRedo ? 'Redo' : 'Undo';
      undo.title = undoFaceRedo ? 'Put the changed text back.' : 'Undo the last Refine or structure edit.';
      structureBar.hidden = !waiting && !failed && !p?.work.length && !p?.note && p?.undo == null;
      local.textContent = c.storageError?.() ? 'not kept locally' : '';
      local.hidden = !local.textContent;

      // Delete button visibility and state.
      deleteButton.hidden = !showDelete(s, p);
      deleteButton.disabled = !s.owner || frozen;

      // ElevenLabs Scribe tooltip on microphone.
      if (controls.microphone) {
        const micTitle = controls.microphone.title ?? '';
        const micBase = micTitle === els.micTitled ? els.micBaseTitle : micTitle;
        els.micBaseTitle = micBase;
        els.micTitled = micBase + ' · ElevenLabs Scribe';
        controls.microphone.title = els.micTitled;
      }

      // Two controls: Record and refine + Send/Save.
      const hasText = !!p?.text.trim() || !!p?.work.some(j => j.kind === 'chunk');
      const dirty = !!p && hasText && p.text !== p.meta?.plan?.snapshotText;
      const canEmptySave = !hasText && allowEmptySend(s, p);
      const canGo = !!s.owner && !frozen && (canEmptySave || (hasText && (dirty || selectedCount > 0 || !!(p?.sendId && p?.meta?.submittedPayload))));
      go.disabled = !canGo;
      if (canEmptySave) go.textContent = sendLabel;
      else if (selectedCount > 0) go.textContent = sendLabel + ' · ' + selectedCount;
      else go.textContent = sendLabel;

      const refineLevel = engine?.refineSettings?.().thinking || '';
      root.opcRefineCore?.thinkingWarning?.(refineLevel, controls.microphone);

      onPaintExtra?.(s, p, els, { blocks, selectedById, activeBlock, selectedCount, planning, dirty });
    }

    const onKey = event => {
      if (options.onKey?.(event, els) === true) return;
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation();
        onClose?.();
      } else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault(); event.stopPropagation();
        if (!go.disabled) go.click();
      } else if (engine?.refineKey?.(event)) {
        event.preventDefault(); event.stopPropagation();
        if (onRefineShortcut) onRefineShortcut(els);
        else {
          const p = currentPill();
          if (!p) return;
          if (['refine', 'chunk'].includes(p.work[0]?.kind)) c.cancelRefine(p.id);
          else c.refine(p.id, { selectionStart: textarea.selectionStart, selectionEnd: textarea.selectionEnd });
        }
      }
    };
    const win = doc.defaultView || root;
    win.addEventListener?.('keydown', onKey, true);

    const stopPaint = c.subscribe(paint);

    function destroy() {
      cancelTypingTimer();
      timers.clearTimeout(flashTimer);
      stopPaint();
      binding.destroy();
      textarea.removeEventListener('input', onInput);
      win.removeEventListener?.('keydown', onKey, true);
      for (const entryChip of chipEntries.values()) { entryChip.stop(); entryChip.node.remove(); }
      chipEntries.clear();
      entry.abort?.();
      messageView?.abort?.();
      layer.remove();
    }

    return { ...els, paint: () => paint(c.state()), cancelTypingTimer, destroy };
  }

  root.opcBlockPlanner = Object.freeze({
    MAX_GLUE_PER_BLOCK,
    MAX_GLUE_FIND_WORDS,
    MAX_GLUE_ADDED_WORDS,
    TYPING_IDLE_MS,
    HOLD_MS,
    HOLD_SLOP,
    normalizeText,
    numberLines,
    compactPreviousPlan,
    buildRequest,
    parsePlan,
    applyGlue,
    assemble,
    fallbackPlan,
    buildReplySubmission,
    buildNoteSubmission,
    writerReasoning,
    emojiLine,
    splitCallParts,
    wirePlanPill,
    mountTwoBox,
  });

  if (typeof module === 'object' && module.exports) module.exports = root.opcBlockPlanner;
})(typeof globalThis !== 'undefined' ? globalThis : this);
