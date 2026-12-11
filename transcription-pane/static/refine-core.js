/* Shared browser Refine engine. Load refine-defaults.js first; callers own settings, context and UI. */
(() => {
  'use strict';
  const ENDPOINT = {
    anthropic: 'https://api.anthropic.com/v1/messages',
    openrouter: 'https://openrouter.ai/api/v1/chat/completions',
    deepinfra: 'https://api.deepinfra.com/v1/openai/chat/completions',
  };
  // Direct API list prices, $/MTok input/output/cache read (not routed-provider prices).
  const ANTHROPIC_PRICING = [
    [/^claude-opus-5-5$/, [4, 20, 0.20]],
    [/^claude-opus-(?:4-[5-8]|5)$/, [5, 25, 0.50]],
    [/^claude-(?:opus-4(?:-1)?|3-opus)$/, [15, 75, 1.50]],
    [/^claude-sonnet-5-5$/, [2, 10, 0.10]],
    [/^claude-sonnet-5$/, [2, 10, 0.20]],
    [/^claude-(?:sonnet-4(?:-[56])?|3(?:-[57])?-sonnet)$/, [3, 15, 0.30]],
    [/^claude-haiku-4-5$/, [1, 5, 0.10]],
    [/^claude-3-5-haiku$/, [0.80, 4, 0.08]],
  ];
  const ANTHROPIC_CACHE = Object.freeze({ type: 'ephemeral', ttl: '1h' });
  const CACHE_LIFETIME_MS = 60 * 60 * 1000;
  // One placement hint per logical target; never retains prompt text or an API key.
  const cacheMemo = new Map();
  const MAX_TOKENS = 8192;

  // @beacon[
  //   id=opc-pane@refineOutputPolicy,
  //   slice_labels=opc-agents-prompts,
  //   kind=ast,
  //   comment=Returns Refine output token defaults and ceilings, hardcoding 128000 for Anthropic-direct claude-opus-5-5 versus 8192/65536 defaults beside hardcoded THINK_LEVELS and COSTLY_THINKING.,
  // ]
  function refineOutputPolicy(p, model) {
    // Manager verified the Anthropic-direct Opus 5.5 catalogue: 1M context / 128,000 output.
    // Do not infer this allowance for aliases, routed models, or other providers/models.
    return p === 'anthropic' && model === 'claude-opus-5-5'
      ? { defaultTokens: 128000, maxTokens: 128000 }
      : { defaultTokens: MAX_TOKENS, maxTokens: 65536 };
  }
  // The Refine thinking choices, lowest first; the API's own names. Both routers accept xhigh/max in their enum
  // (OpenRouter maps a level a model lacks to its nearest), so the routed clamp below only reshapes low/medium/high.
  const THINK_LEVELS = Object.freeze(['low', 'medium', 'high', 'xhigh', 'max']);
  // A Refine completed at a costly level says so beneath its completion line (phone and desktop alike), so the
  // setting is not left on by mistake; high and below say nothing.
  const COSTLY_THINKING = Object.freeze({ xhigh: 'extra high', max: 'max' });
  function thinkingReminder(level) { return Object.hasOwn(COSTLY_THINKING, level) ? 'Reminder: you are currently set to ' + COSTLY_THINKING[level] : ''; }
  // @beacon[
  //   id=opc-pane@thinkingWarning,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Pre-click Refine warning shared by the composer, session-start boxes, notes, replies and Read Aloud. Projects the caller's resolved level to orange at xhigh, heavier red at max, and no marker otherwise. Only draws; never gates a call and does not change the completion reminder.,
  // ]
  function thinkingWarning(level, ...buttons) {
    const color = level === 'xhigh' ? 'orange' : level === 'max' ? 'red' : '';
    for (const button of buttons) {
      if (!button?.dataset) continue;
      if (color) button.dataset.refineWarning = color;
      else delete button.dataset.refineWarning;
    }
    return color;
  }
  // Storage events cover other tabs and frames, not the writer's own window. A local
  // signal also covers per-page settings if browser storage cannot be written.
  const THINKING_CHANGE = 'opc-refine-thinking-change';
  function thinkingChanged(win = globalThis) { win?.dispatchEvent?.(new Event(THINKING_CHANGE)); }
  function watchThinkingWarning(paint) {
    globalThis.addEventListener?.(THINKING_CHANGE, paint);
    globalThis.addEventListener?.('pageshow', paint);
    globalThis.addEventListener?.('storage', e => {
      const settings = globalThis.opcRefineResolver;
      if (e.key === null || e.key === settings?.KEYS?.think || e.key === settings?.WRITER_KEYS?.thinking) paint();
    });
  }
  // @beacon[
  //   id=opc-pane@thinkClampFor,
  //   slice_labels=opc-agents-prompts,
  //   kind=ast,
  //   comment=Clamps routed Refine thinking levels via hardcoded model-name regexes (qwen high to xhigh; kimi-k3, glm-5.3+, glm-6+ and deepseek medium to low).,
  // ]
  function thinkClampFor(model, level) {
    const m = String(model || '').toLowerCase();
    if (/qwen/.test(m)) return level === 'high' ? 'xhigh' : level;
    if (/kimi-k3|kimi[-_.]?k[-_.]?3|glm-5[-._][3-9]|glm-[6-9]|deepseek/.test(m)) return level === 'medium' ? 'low' : level;
    return level;
  }
  function substitute(text, map) { let out = text; for (const k in map) out = out.split(k).join(map[k]); return out; }

  // @beacon[
  //   id=opc-pane@buildRefineRequest,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Assemble unchanged prompt text plus Anthropic history blocks from UTF16 boundaries; cache before the closing history wrapper and volatile draft/transcription; the fixed read-only wrappers around the target are Refine's draft before/after by default, or the caller's own (Read Aloud: the message spoken so far / the rest still to rewrite; a note: the note before/after the selection). `between`: read-only blocks after the history and before the draft, in order (a note's noted item, the chat after it, NOTE MODE: noteContext); a leading run marked stable joins the cached prefix, whose one breakpoint then moves from the history's end to the end of that run. No page state or target cropping; the deprecated protected-terms block is gone (Dan's ruling, 2026-11-01).,
  // ]
  function buildRequest({ transcription, parts, history = '', historyBoundaries, draftBefore = '', draftAfter = '', wrappers = null, between = [] }) {
    history = history.trim() ? history : '';
    draftBefore = draftBefore.trim() ? draftBefore : '';
    draftAfter = draftAfter.trim() ? draftAfter : '';
    // Each wrapper is [preamble, its placeholder]: what comes before the target, then what follows it.
    const [beforeWrap, beforeSlot] = wrappers?.before || [REFINE_DRAFT_BEFORE_PREAMBLE, '{{draft_before}}'];
    const [afterWrap, afterSlot] = wrappers?.after || [REFINE_DRAFT_AFTER_PREAMBLE, '{{draft_after}}'];
    const context = history ? substitute(parts.context, { '{{context}}': history }) + '\n\n' : '';
    const middle = (Array.isArray(between) ? between : []).filter(block => typeof block?.text === 'string' && block.text.trim());
    let stable = 0;  // the length of the leading stable run, each block with its separator
    for (const block of middle) { if (!block.stable) break; stable += block.text.length + 2; }
    const user = context + middle.map(block => block.text + '\n\n').join('')
      + (draftBefore ? substitute(beforeWrap, { [beforeSlot]: draftBefore }) + '\n\n' : '')
      + substitute(parts.transcription, { '{{transcription}}': transcription }) + '\n\n'
      + (draftAfter ? substitute(afterWrap, { [afterSlot]: draftAfter }) + '\n\n' : '')
      + parts.finalfence;
    const placeholder = parts.context.indexOf('{{context}}');
    const prefix = history ? (placeholder < 0 ? context : parts.context.slice(0, placeholder) + history) : '';
    let anthropicUser = [];
    if (prefix.trim()) {
      if (placeholder >= 0) {
        const ends = Array.isArray(historyBoundaries) ? historyBoundaries.map(b => b?.end) : [];
        // Old callers can still supply a string alone. Bad optional boundary metadata changes
        // only cache placement, never the text sent or permission to Refine.
        const valid = ends.length && ends.at(-1) === history.length && ends.every((end, i) =>
          Number.isSafeInteger(end) && end > (i ? ends[i - 1] : 0) &&
          !(end < history.length && /[\uD800-\uDBFF]/.test(history[end - 1]) && /[\uDC00-\uDFFF]/.test(history[end])));
        let start = 0;
        const turns = valid ? ends.map(end => { const text = history.slice(start, end); start = end; return text; })
          : history.split(/(?=\n\n---\n\n\[(?:USER|ASSISTANT)\]\n)/);
        turns[0] = parts.context.slice(0, placeholder) + turns[0];
        anthropicUser = turns.map(text => ({ type: 'text', text }));
      } else anthropicUser = [{ type: 'text', text: prefix }];
      anthropicUser.at(-1).cache_control = { ...ANTHROPIC_CACHE };
    }
    // Separators belong to the following block. The closing wrapper cannot be cached on
    // the last history turn: it would move when history grows and destroy that boundary.
    const from = anthropicUser.length ? prefix.length : 0;
    if (stable) {
      // A note's history ends at its item and never grows, and the item never changes: the cached prefix runs through
      // the stable blocks instead (still one breakpoint here, so at most three with the system's and the memo's).
      const to = context.length + stable - 2;
      if (anthropicUser.length) delete anthropicUser.at(-1).cache_control;
      anthropicUser.push({ type: 'text', text: user.slice(from, to), cache_control: { ...ANTHROPIC_CACHE } });
      anthropicUser.push({ type: 'text', text: user.slice(to) });
    } else anthropicUser.push({ type: 'text', text: user.slice(from) });
    return { system: parts.system, user, anthropicUser, transcription, history, draftBefore, draftAfter, between: middle.map(block => block.text) };
  }

  // @beacon[
  //   id=opc-pane@noteRefineContext,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The Edit Note window's request wrappers for buildRequest: `between` = THE NOTED ITEM (stable, so cached with the history before it), CHAT AFTER THE ITEM, then NOTE MODE (always: the text is a note Dan writes for himself about the item or session, not a message to another agent; same cleanup, the emoji line kept; heading guidance for notes in place of the lead-heading rule), and `wrappers` = the note before / after the selection. Fixed read-only wrappers from refine-defaults.js, never editable parts, so saved prompt overrides keep working. kind: item (its item read, else unread), session (shown: its whole conversation went as the chat history, named by its title; else not shown) or view (a View note: its Refine reads no context, and NOTE MODE names a View history). A session's note has no between block before NOTE MODE, so its cache breakpoint stays at the history's end, as the main Refine's.,
  // ]
  function noteContext({ item = '', after = '', kind = 'item', shown = false, title = '' } = {}) {
    item = String(item || ''); after = String(after || '');
    const name = String(title || '').replace(/\s+/g, ' ').trim();
    const subject = kind === 'view' ? REFINE_NOTE_SUBJECTS.view : kind === 'session' ? (shown ? substitute(REFINE_NOTE_SUBJECTS.sessionShown, { '{{session_name}}': name ? ' “' + name + '”' : '' }) : REFINE_NOTE_SUBJECTS.session)
      : item.trim() ? REFINE_NOTE_SUBJECTS.item : REFINE_NOTE_SUBJECTS.unread;
    const between = [];
    if (item.trim()) between.push({ text: substitute(REFINE_NOTE_ITEM_PREAMBLE, { '{{noted_item}}': item }), stable: true });
    if (after.trim()) between.push({ text: substitute(REFINE_NOTE_AFTER_ITEM_PREAMBLE, { '{{chat_after}}': after }) });
    between.push({ text: substitute(REFINE_NOTE_MODE_PREAMBLE, { '{{note_subject}}': subject }) });
    return { between, wrappers: { before: [REFINE_NOTE_BEFORE_PREAMBLE, '{{draft_before}}'], after: [REFINE_NOTE_AFTER_PREAMBLE, '{{draft_after}}'] } };
  }

  // @beacon[
  //   id=opc-pane@replyRefineContext,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The Reply view's standard Refine context: stable replied turn or call, chat after it, then REPLY MODE. The instruction can mix agent directions and Dan's message. A summary or explicit message flag selects his message mode, including words-only new-topic pills with no summary. Fixed wrappers preserve saved cleanup parts.,
  // ]
  function replyContext({ turn = '', after = '', summary = '', call = false, message = false } = {}) {
    turn = String(turn || ''); after = String(after || ''); summary = String(summary || '');
    const between = [];
    if (turn.trim()) between.push({ text: substitute(call === true ? REPLY_TURN_CALL_PREAMBLE : REPLY_TURN_PREAMBLE, { '{{turn}}': turn }), stable: true });
    if (after.trim()) between.push({ text: substitute(REPLY_AFTER_TURN_PREAMBLE, { '{{chat_after}}': after }) });
    between.push({ text: summary.trim() || message ? substitute(REPLY_MODE_MESSAGE, { '{{summary}}': summary }) : REPLY_MODE_INSTRUCTION });
    return { between };
  }

  // @beacon[
  //   id=opc-pane@refinePassage,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one rule for what Refine cleans in a text box, shared by desktop and phone (including session-start boxes), Edit Note and Reply: a non-empty selection wins; otherwise afterBreak (After ---) takes the text after the last line that is only --- or three dots (... or …), outside ``` / ~~~ fences. It leaves surrounding blank lines in place and treats the text above as draft-before context. Without a break it takes the whole text.,
  // ]
  function passage(text, selectionStart, selectionEnd, afterBreak = false) {
    const original = String(text ?? ''), usingSelection = Number.isInteger(selectionStart) && Number.isInteger(selectionEnd) && selectionEnd > selectionStart;
    const start = usingSelection ? selectionStart : 0, end = usingSelection ? selectionEnd : original.length;
    const whole = { original, usingSelection, start, end, transcription: original.slice(start, end) };
    if (!afterBreak || usingSelection) return whole;
    let at = -1, offset = 0, fence = null;
    for (const line of original.split('\n')) {
      const mark = /^ {0,3}(`{3,}|~{3,})/.exec(line)?.[1];
      if (fence) { if (mark && mark[0] === fence[0] && mark.length >= fence.length && !line.trim().slice(mark.length)) fence = null; }
      else if (mark) fence = mark;
      else if (/^[ \t]*(?:---|\.{3}|…)[ \t]*\r?$/.test(line)) at = Math.min(offset + line.length + 1, original.length);
      offset += line.length + 1;
    }
    if (at < 0) return whole;
    const rest = original.slice(at), from = at + rest.length - rest.trimStart().length, to = Math.max(from, original.trimEnd().length);
    return { original, usingSelection: true, sinceBreak: true, start: from, end: to, transcription: original.slice(from, to) };
  }

  // The provider verifies real prefix identity. This small checksum is only a placement hint:
  // an edited/cropped/repartitioned prefix must not inherit an old breakpoint by array index.
  function prefixFingerprint(blocks, end = blocks.length - 1) {
    let a = 2166136261, b = 2246822519;
    for (let i = 0; i <= end; i++) {
      const text = blocks[i].text, framed = text.length + ':' + text;
      for (let j = 0; j < framed.length; j++) {
        const code = framed.charCodeAt(j);
        a = Math.imul(a ^ code, 16777619); b = Math.imul(b ^ code, 3266489917);
      }
    }
    return (a >>> 0).toString(36) + ':' + (b >>> 0).toString(36) + ':' + (end + 1);
  }

  // @beacon[
  //   id=opc-pane@anthropicRefinePrompt,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One-hour system/current-history breakpoints plus an unexpired matching previous-end memo; three markers maximum and all prompt text is sent on a miss; the memo contains no prose or credentials.,
  // ]
  function anthropicPrompt({ system, user, anthropicUser, cacheKey, model, thinking }, at) {
    const blocks = (anthropicUser || [{ type: 'text', text: user }]).map(block => ({ ...block,
      ...(block.cache_control ? { cache_control: { ...ANTHROPIC_CACHE } } : {}) }));
    const end = blocks.reduce((last, block, index) => block.cache_control ? index : last, -1);
    const key = typeof cacheKey === 'string' && cacheKey ? cacheKey : null;
    const scope = JSON.stringify([model, thinking, prefixFingerprint([{ text: system || '' }])]);
    const previous = key && cacheMemo.get(key);
    if (end >= 0 && previous && previous.scope === scope && at - previous.at < CACHE_LIFETIME_MS &&
        previous.end < end && prefixFingerprint(blocks, previous.end) === previous.fingerprint) {
      blocks[previous.end].cache_control = { ...ANTHROPIC_CACHE };
    }
    const memo = key && end >= 0 ? { key, scope, end, at, fingerprint: prefixFingerprint(blocks, end) } : null;
    return { system: system?.trim() ? [{ type: 'text', text: system, cache_control: { ...ANTHROPIC_CACHE } }] : system,
      messages: [{ role: 'user', content: blocks }], memo };
  }

  function anthropicRates(model, usage) {
    const m = String(model || '').toLowerCase().replace(/-\d{8}$/, '');
    if (m === 'claude-haiku-5-5') {
      const writes = usage.cache_creation_input_tokens ?? ((usage.cache_creation?.ephemeral_5m_input_tokens || 0)
        + (usage.cache_creation?.ephemeral_1h_input_tokens || 0));
      return (usage.input_tokens || 0) + (usage.cache_read_input_tokens || 0) + writes > 100000
        ? [0.50, 2.50, 0.05] : [0.10, 0.50, 0.01];
    }
    return ANTHROPIC_PRICING.find(([pattern]) => pattern.test(m))?.[1] || null;
  }

  // @beacon[
  //   id=opc-pane@estimateAnthropicRefineCost,
  //   slice_labels=opc-pane,opc-agents-prompts,
  //   kind=ast,
  //   comment=Direct-model UI display cost estimate from hardcoded ANTHROPIC_PRICING regexes and the claude-haiku-5-5 100K tier with separate 1.25x five-minute and 2x one-hour writes; never double-charge aggregate creation tokens, and unknown models remain unpriced rather than blocked.,
  // ]
  function estimateAnthropicCost(model, usage) {
    if (!usage) return null;
    const rates = anthropicRates(model, usage);
    if (!rates) return null;
    const [inPer, outPer, readPer] = rates;
    const writes5m = usage.cache_creation?.ephemeral_5m_input_tokens || 0;
    const writes1h = usage.cache_creation?.ephemeral_1h_input_tokens || 0;
    const unspecified = Math.max(0, (usage.cache_creation_input_tokens || 0) - writes5m - writes1h);
    return ((usage.input_tokens || 0) * inPer + (usage.output_tokens || 0) * outPer
      + (usage.cache_read_input_tokens || 0) * readPer
      + (writes5m * 1.25 + (writes1h + unspecified) * 2) * inPer) / 1e6;
  }

  // @beacon[
  //   id=opc-pane@refineCacheSummary,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Compact per-call measured cache read/write counts for desktop cost and phone completion lines; absent provider counters stay unknown, routers have no added readout.,
  // ]
  function cacheSummary(cache) {
    if (!cache) return '';
    const count = value => typeof value !== 'number' ? '—' : value < 1000 ? String(value)
      : (Math.round(value / 100) / 10) + 'K';
    return 'cache: read ' + count(cache.read) + ' · wrote ' + count(cache.write);
  }
  function incompleteResponse(reason) {
    const e = new Error('Refine output not accepted (' + reason + '). Original intact in the box/recovery. For an output limit, increase the Refine output budget deliberately or refine smaller selections.');
    e.noRetry = true; // a semantic failure is not a network error; never pay for automatic retries
    return e;
  }
  // @beacon[
  //   id=opc-pane@instructionEcho,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Every provider call refuses an answer that writes out its own instructions: three or more of the system prompt's long lines verbatim, or a <thinking_mode> tag at a line start. A model once returned the whole Refine system prompt inside Dan's cleaned message; refused, the original stays in the box.,
  // ]
  function instructionEcho(text, system) {
    if (/(?:^|[\r\n])[ \t>]*<\/?thinking_mode(?=[ \t\r\n/>]|$)/i.test(text)) return true;
    const flat = s => String(s ?? '').replace(/\s+/g, ' ').trim(), out = flat(text);
    let hits = 0;
    for (const line of new Set(String(system ?? '').split(/\r?\n/).map(flat).filter(l => l.length >= 80))) {
      if (out.includes(line) && ++hits >= 3) return true;
    }
    return false;
  }
  function responseText(p, j) {
    if (!j || j.error) throw incompleteResponse('provider error/invalid response');
    if (j.status && j.status !== 'completed') throw incompleteResponse('status ' + j.status);
    if (j.incomplete_details) throw incompleteResponse('incomplete response');
    if (p === 'anthropic') {
      if (j.stop_reason !== 'end_turn') throw incompleteResponse('stop_reason ' + (j.stop_reason || 'missing'));
      if (!Array.isArray(j.content) || j.content.some((b) => b?.type === 'refusal' || (b?.type !== 'text' && b?.type !== 'thinking' && b?.type !== 'redacted_thinking'))) {
        throw incompleteResponse('refusal/unsupported content');
      }
      const text = j.content.filter((b) => b?.type === 'text').map((b) => b.text).join('');
      if (j.content.some((b) => b?.type === 'text' && typeof b.text !== 'string') || !text.trim()) throw incompleteResponse('empty/invalid text');
      return text;
    }
    const c = j.choices?.[0];
    if (c?.finish_reason !== 'stop') throw incompleteResponse('finish_reason ' + (c?.finish_reason || 'missing'));
    // OpenRouter may expose the underlying provider stop reason in addition to its normalized one.
    if (c.native_finish_reason && !['stop', 'end_turn', 'stop_sequence', 'STOP'].includes(c.native_finish_reason)) throw incompleteResponse('native_finish_reason ' + c.native_finish_reason);
    if (c.message?.refusal || c.message?.tool_calls?.length || c.message?.function_call) throw incompleteResponse('refusal/tool response');
    const text = c.message?.content;
    if (typeof text !== 'string' || !text.trim()) throw incompleteResponse('empty/invalid text');
    return text;
  }

  // @beacon[
  //   id=opc-pane@readAnthropicStream,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Shared per-call Anthropic SSE buffer by block index; merge cumulative usage including cache-TTL buckets and require terminal message_stop/end_turn; malformed partial error or aborted streams never permit paid continuation.,
  // ]
  async function readAnthropicStream(resp, ctrl) {
    if (resp.headers?.get('Content-Type')?.toLowerCase().split(';')[0].trim() !== 'text/event-stream' || !resp.body?.getReader) {
      throw incompleteResponse('Anthropic streaming response unavailable');
    }
    let reader;
    try { reader = resp.body.getReader(); } catch (err) { throw incompleteResponse('unreadable Anthropic stream'); }
    const decoder = new TextDecoder('utf-8', { fatal: true });
    const blocks = new Map();
    let message = null, terminal = false, finalDelta = false;
    let line = '', afterCR = false, eventName = '', data = [];
    const checkAbort = () => { if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError'); };
    const mergeUsage = (usage, initial = false) => {
      if (!usage || typeof usage !== 'object' || !Number.isInteger(usage.output_tokens) || usage.output_tokens < 0 ||
          (initial && (!Number.isInteger(usage.input_tokens) || usage.input_tokens < 0))) throw incompleteResponse('missing/invalid stream usage');
      for (const k of ['input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens']) {
        if (usage[k] !== undefined && (!Number.isInteger(usage[k]) || usage[k] < 0)) throw incompleteResponse('invalid stream token usage');
      }
      for (const k of ['ephemeral_5m_input_tokens', 'ephemeral_1h_input_tokens']) {
        const value = usage.cache_creation?.[k];
        if (value !== undefined && (!Number.isInteger(value) || value < 0)) throw incompleteResponse('invalid stream cache usage');
      }
      const creation = { ...message.usage.cache_creation, ...usage.cache_creation };
      message.usage = { ...message.usage, ...usage }; // cumulative counters overwrite, never add deltas
      if (Object.keys(creation).length) message.usage.cache_creation = creation;
    };
    const dispatch = () => {
      const name = eventName, raw = data.join('\n'); eventName = ''; data = [];
      if (name === 'ping') return;
      // Anthropic documents future event types; ignore unknown event names, not known malformed events.
      if (name && !['message_start', 'content_block_start', 'content_block_delta', 'content_block_stop', 'message_delta', 'message_stop', 'error', 'message'].includes(name)) return;
      if (!raw) { if (name) throw incompleteResponse('empty stream event'); return; }
      let e;
      try { e = JSON.parse(raw); } catch (err) { throw incompleteResponse('malformed stream JSON'); }
      if (!e || typeof e.type !== 'string' || (name && name !== 'message' && name !== e.type)) throw incompleteResponse('stream event type mismatch');
      if (e.type === 'error') throw incompleteResponse('stream error ' + (e.error?.type || 'unknown'));
      if (e.type === 'ping') return;
      if (!['message_start', 'content_block_start', 'content_block_delta', 'content_block_stop', 'message_delta', 'message_stop'].includes(e.type)) return;
      if (terminal) throw incompleteResponse('event after message_stop');
      if (e.type === 'message_start') {
        if (message || !e.message || e.message.role !== 'assistant' || !Array.isArray(e.message.content) || e.message.content.length) throw incompleteResponse('invalid/duplicate message_start');
        message = { ...e.message, content: [], usage: {} }; mergeUsage(e.message.usage, true); return;
      }
      if (!message) throw incompleteResponse('stream event before message_start');
      if (e.type === 'message_delta') {
        if ([...blocks.values()].some((b) => !b.stopped) || !e.delta || typeof e.delta !== 'object') throw incompleteResponse('premature/invalid message_delta');
        Object.assign(message, e.delta); mergeUsage(e.usage);
        if (e.delta.stop_reason != null) {
          if (finalDelta) throw incompleteResponse('duplicate terminal message_delta');
          finalDelta = true;
          if (e.delta.stop_reason !== 'end_turn') throw incompleteResponse('stop_reason ' + e.delta.stop_reason);
        }
        return;
      }
      if (e.type === 'message_stop') {
        if (!finalDelta || message.stop_reason !== 'end_turn' || [...blocks.values()].some((b) => !b.stopped)) throw incompleteResponse('message_stop without complete output');
        terminal = true; return;
      }
      if (finalDelta || !Number.isInteger(e.index) || e.index < 0) throw incompleteResponse('invalid stream block order/index');
      if (e.type === 'content_block_start') {
        const block = e.content_block;
        if (blocks.has(e.index) || !block || !['text', 'thinking', 'redacted_thinking'].includes(block.type) ||
            (block.type === 'text' && typeof block.text !== 'string')) throw incompleteResponse('invalid/unsupported/refusal stream block');
        // Keep text only. Thinking/signatures are validated but never accumulated into the textarea.
        blocks.set(e.index, { type: block.type, text: block.type === 'text' ? [block.text] : [], stopped: false }); return;
      }
      const block = blocks.get(e.index);
      if (!block || block.stopped) throw incompleteResponse('delta/stop for absent or closed block');
      if (e.type === 'content_block_stop') { block.stopped = true; return; }
      const delta = e.delta;
      if (block.type === 'text' && delta?.type === 'text_delta' && typeof delta.text === 'string') block.text.push(delta.text);
      else if (block.type === 'text' && delta?.type === 'citations_delta' && delta.citation) { /* not transcription text */ }
      else if (block.type === 'thinking' && ((delta?.type === 'thinking_delta' && typeof delta.thinking === 'string') ||
          (delta?.type === 'signature_delta' && typeof delta.signature === 'string'))) { /* deliberately not retained */ }
      else throw incompleteResponse('unsupported/invalid stream delta');
    };
    const onLine = (value) => {
      if (!value) { dispatch(); return; }
      if (value.startsWith(':')) return;
      const colon = value.indexOf(':'), field = colon < 0 ? value : value.slice(0, colon);
      let v = colon < 0 ? '' : value.slice(colon + 1); if (v.startsWith(' ')) v = v.slice(1);
      if (field === 'event') eventName = v; else if (field === 'data') data.push(v);
    };
    const decodeLines = (text) => {
      for (const ch of text) {
        if (afterCR) { afterCR = false; if (ch === '\n') continue; }
        if (ch === '\r' || ch === '\n') { onLine(line); line = ''; afterCR = ch === '\r'; }
        else line += ch;
      }
    };
    const cancel = () => { reader.cancel().catch(() => {}); };
    ctrl.signal.addEventListener('abort', cancel, { once: true });
    try {
      checkAbort();
      for (;;) {
        const chunk = await reader.read(); checkAbort();
        if (chunk.done) { decodeLines(decoder.decode()); break; }
        decodeLines(decoder.decode(chunk.value, { stream: true }));
      }
      if (line || eventName || data.length) throw incompleteResponse('unterminated SSE frame/EOF');
      if (!terminal) throw incompleteResponse('stream EOF before message_stop');
      const ordered = [...blocks.entries()].sort(([a], [b]) => a - b);
      if (ordered.some(([index], i) => index !== i)) throw incompleteResponse('missing stream block');
      message.content = ordered.map(([, b]) => ({ type: b.type, ...(b.type === 'text' ? { text: b.text.join('') } : {}) }));
      return message;
    } catch (err) {
      if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError');
      if (err.noRetry) throw err;
      // Once streaming starts, EOF/read/UTF-8 failure is not permission for a second paid generation.
      throw incompleteResponse('stream interrupted/invalid encoding');
    } finally {
      ctrl.signal.removeEventListener('abort', cancel);
      try { await reader.cancel(); } catch (err) { /* already closed/errored */ }
      reader.releaseLock();
    }
  }

  // @beacon[
  //   id=opc-pane@callOnce,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Shared provider call with terminal buffering and measured cache counts; Anthropic uses one-hour system/previous/current history breakpoints and model-specific costs while routers retain string prompts unless routerCache is set (Refine on desktop and phone, and Read Aloud's passes: a Claude model through OpenRouter gets the system/history breakpoints in content parts, and a router's cached-token counts are read); deadlines and thinking remain caller-owned.,
  // ]
  async function callOnce(options) {
    const { provider: p, model, apiKey, system, user, anthropicUser, cacheKey, thinking: lvl = 'medium', routerCache = false,
      outputTokens = refineOutputPolicy(p, model).defaultTokens,
      controller: ctrl = new AbortController(), signal, deadline, now = () => Date.now(),
      fetch: transport = (...args) => globalThis.fetch(...args),
      setInterval: startInterval = (...args) => globalThis.setInterval(...args),
      clearInterval: stopInterval = (...args) => globalThis.clearInterval(...args) } = options;
    // Controllers preserve the PC's reason_ flags; a separate caller signal means user cancellation.
    const cancel = () => { ctrl.reason_ = 'user'; ctrl.abort(); };
    if (signal && signal !== ctrl.signal) {
      if (signal.aborted) cancel(); else signal.addEventListener('abort', cancel, { once: true });
    }
    const timer = deadline ? startInterval(() => {
      if (ctrl.signal.aborted) return stopInterval(timer);
      const end = deadline();
      if (end && now() >= end) { ctrl.reason_ = 'timeout'; ctrl.abort(); stopInterval(timer); }
    }, 500) : null;
    try {
      if (p === 'openrouter' || p === 'deepinfra') {
        // Through OpenRouter a Claude model caches only at Anthropic's own breakpoints, sent in content parts (DeepInfra
        // caches a repeated prefix by itself); Read Aloud asks for them, since each pass re-sends the same history.
        const parts = routerCache && p === 'openrouter' && /^anthropic\//.test(String(model)) && Array.isArray(anthropicUser) && !!system?.trim();
        const messages = parts
          ? [{ role: 'system', content: [{ type: 'text', text: system, cache_control: { ...ANTHROPIC_CACHE } }] },
            { role: 'user', content: anthropicUser.map(block => ({ type: 'text', text: block.text, ...(block.cache_control ? { cache_control: { ...ANTHROPIC_CACHE } } : {}) })) }]
          : [{ role: 'system', content: system }, { role: 'user', content: user }];
        const b = { model, max_tokens: outputTokens, messages, usage: { include: true } };
        if (p === 'openrouter') b.reasoning = { effort: thinkClampFor(model, lvl) }; else b.reasoning_effort = thinkClampFor(model, lvl);
        const resp = await transport(ENDPOINT[p], {
          method: 'POST', signal: ctrl.signal,
          headers: { Authorization: 'Bearer ' + apiKey, 'Content-Type': 'application/json', 'X-Title': 'Transcription Control (OpenCode pane)' },
          body: JSON.stringify(b),
        });
        const j = await resp.json().catch(() => null);
        if (!resp.ok) { const e = new Error((j && j.error && (j.error.message || j.error)) || 'HTTP ' + resp.status); e.status = resp.status; throw e; }
        if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError');
        const txt = responseText(p, j);
        if (instructionEcho(txt, system)) throw incompleteResponse('it wrote out its own instructions');
        const cost = j.usage ? (typeof j.usage.estimated_cost === 'number' ? j.usage.estimated_cost : (typeof j.usage.cost === 'number' ? j.usage.cost : null)) : null;
        const details = routerCache && j.usage?.prompt_tokens_details;
        return { text: txt, cost, estimated: false,
          ...(details ? { cache: { read: Number.isInteger(details.cached_tokens) ? details.cached_tokens : null,
            write: Number.isInteger(details.cache_write_tokens) ? details.cache_write_tokens : null } } : {}) };
      }
      const prompt = anthropicPrompt({ system, user, anthropicUser, cacheKey, model, thinking: lvl }, now());
      const b = { model, max_tokens: outputTokens, stream: true, system: prompt.system, messages: prompt.messages };
      const m = String(model).toLowerCase();
      if (/claude-3|claude-(opus|sonnet|haiku)-4-[0-5](?![0-9])/.test(m)) {
        const budget = { low: 4096, medium: 10240, high: 20480, xhigh: 32768, max: 49152 }[lvl] || 10240;
        b.thinking = { type: 'enabled', budget_tokens: budget };
        b.max_tokens += budget; // reserve the selected text allowance separately from fixed thinking
      } else {
        b.thinking = { type: 'adaptive' };
        // Opus/Sonnet 4.6 accept max but not xhigh: step down to high rather than draw a 400.
        b.output_config = { effort: lvl === 'xhigh' && /claude-(opus|sonnet)-4-6(?![0-9])/.test(m) ? 'high' : lvl };
      }
      const resp = await transport(ENDPOINT.anthropic, {
        method: 'POST', signal: ctrl.signal,
        headers: { 'x-api-key': apiKey, 'anthropic-version': '2023-06-01', 'anthropic-dangerous-direct-browser-access': 'true', 'Content-Type': 'application/json' },
        body: JSON.stringify(b),
      });
      if (!resp.ok) {
        const j = await resp.json().catch(() => null);
        const e = new Error((j && j.error && (j.error.message || j.error.type)) || 'HTTP ' + resp.status); e.status = resp.status; throw e;
      }
      const j = await readAnthropicStream(resp, ctrl);
      if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError');
      const txt = responseText(p, j);
      if (instructionEcho(txt, system)) throw incompleteResponse('it wrote out its own instructions');
      // A failed stream leaves the last successful hint intact. Completion ordering cannot
      // replace a newer call's hint with an older overlapping call's end.
      if (prompt.memo && (!cacheMemo.has(prompt.memo.key) || cacheMemo.get(prompt.memo.key).at <= prompt.memo.at)) {
        const { key, ...memo } = prompt.memo; cacheMemo.set(key, memo);
      }
      const usage = j.usage;
      const writes = usage.cache_creation_input_tokens ?? (usage.cache_creation
        ? (usage.cache_creation.ephemeral_5m_input_tokens || 0) + (usage.cache_creation.ephemeral_1h_input_tokens || 0) : null);
      return { text: txt, cost: estimateAnthropicCost(model, usage), estimated: true,
        cache: { read: usage.cache_read_input_tokens ?? null, write: writes } };
    } catch (err) {
      if (err && err.name === 'AbortError') {
        const e = new Error(ctrl.reason_ === 'user' ? 'Refine canceled.' : 'Refine timed out.');
        e.userCanceled = ctrl.reason_ === 'user'; e.wasAbort = ctrl.reason_ !== 'user'; throw e;
      }
      throw err;
    } finally {
      if (timer !== null) stopInterval(timer);
      if (signal && signal !== ctrl.signal) signal.removeEventListener('abort', cancel);
    }
  }

  // @beacon[
  //   id=opc-pane@retryRefineRequest,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The single existing Refine retry policy: bounded pre-stream network and HTTP transient backoff; never retry semantic or started-stream failure or cancellation and never escalate output or switch models.,
  // ]
  async function callWithRetry(options) {
    const delays = [500, 1000, 2000, 4000, 8000];
    const sleep = options.setTimeout || ((...args) => globalThis.setTimeout(...args));
    let networkTries = 0, lastErr = null;
    for (let attempt = 0; attempt <= delays.length; attempt++) {
      try { return await callOnce(options); } catch (err) {
        lastErr = err;
        if (err.userCanceled || err.wasAbort || err.noRetry) throw err;
        const isNetwork = err.status === undefined;
        const transient = isNetwork || err.status === 429 || (err.status >= 500 && err.status <= 599);
        if (!transient || attempt === delays.length) throw err;
        if (isNetwork && ++networkTries > 2) throw err;
        await new Promise((res) => sleep(res, delays[attempt]));
        if (options.controller?.signal.aborted || options.signal?.aborted) throw err;
      }
    }
    throw lastErr || new Error('Refine request failed');
  }

  // @beacon[
  //   id=opc-pane@doubtedWords,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One Scribe doubt block for every Refine scope: validate ordered UTF-16 spans against the exact chunk and show each among five surrounding words through the fixed template in refine-defaults.js. Invalid spans add nothing. unmarkDoubted removes echoed doubt marks only when the original passage had none.,
  // ]
  function doubtedWords(transcription, spans) {
    if (!Array.isArray(spans) || !spans.length || typeof REFINE_DOUBTED_WORDS_PREAMBLE !== 'string') return '';
    const text = String(transcription ?? ''), tokens = [...text.matchAll(/\S+/g)].map(m => [m.index, m.index + m[0].length]), lines = [];
    let past = 0;
    for (const s of spans.slice(0, 60)) {
      if (!s || !Number.isInteger(s.start) || !Number.isInteger(s.end) || s.start < past || s.end <= s.start || s.end > text.length
        || typeof s.text !== 'string' || text.slice(s.start, s.end) !== s.text || /[⟦⟧\n]/.test(s.text)) continue;
      const first = tokens.findIndex(t => t[1] > s.start);
      if (first < 0) continue;
      let last = first; while (last + 1 < tokens.length && tokens[last + 1][0] < s.end) last++;
      const from = tokens[Math.max(0, first - 5)][0], to = Math.max(s.end, tokens[Math.min(tokens.length - 1, last + 5)][1]);
      lines.push('- ' + ((from > 0 ? '…' : '') + text.slice(from, s.start) + '⟦' + s.text + '⟧' + text.slice(s.end, to) + (to < text.length ? '…' : '')).replace(/\s+/g, ' '));
      past = s.end;
    }
    return lines.length ? REFINE_DOUBTED_WORDS_PREAMBLE.replace('{{doubted_words}}', () => lines.join('\n')) : '';
  }
  const unmarkDoubted = (text, doubt, passage) => doubt && !/[⟦⟧]/.test(passage) ? text.replace(/[⟦⟧]/g, '') : text;

  globalThis.opcRefineCore = Object.freeze({ buildRequest, noteContext, replyContext, passage, callOnce, callWithRetry, doubtedWords, unmarkDoubted,
    refineOutputPolicy, thinkClampFor, THINK_LEVELS, thinkingReminder, thinkingWarning, thinkingChanged, watchThinkingWarning, responseText, incompleteResponse,
    readAnthropicStream, estimateAnthropicCost, cacheSummary });
})();
