/* Shared browser inference owner. Refine and block writers retain their distinct output contracts. Load refine-defaults.js first. */
(() => {
  'use strict';
  const ENDPOINT = {
    anthropic: '/api/note-writer',
    openrouter: 'https://openrouter.ai/api/v1/chat/completions',
    deepinfra: 'https://api.deepinfra.com/v1/openai/chat/completions',
  };
  // Read descriptors only when called: standalone imports never touch a page or the network.
  const models = () => globalThis.opcModelDescriptors?.models ?? null;
  const emptyLevels = Object.freeze([]);
  function isTransportProvider(p) { return Object.hasOwn(ENDPOINT, p); }
  const ANTHROPIC_CACHE = Object.freeze({ type: 'ephemeral', ttl: '1h' });

  // @beacon[
  //   id=opc-pane@refineOutputPolicy,
  //   slice_labels=opc-agents-prompts,
  //   kind=ast,
  //   comment=Reads Refine output defaults and exact or prefix overrides from the live models descriptor; absent metadata returns null so saved caps remain unvalidated rather than acquiring a fallback ceiling.,
  // ]
  function refineOutputPolicy(p, model) {
    const policies = models()?.refine.output_policies;
    if (!policies) return null;
    const policy = policies.overrides.find(row => row.provider === p &&
      (row.model === model || (row.model_prefix && String(model || '').startsWith(row.model_prefix)))) || policies.default;
    return { defaultTokens: policy.default_tokens, maxTokens: policy.max_tokens };
  }
  // The descriptor owns effort order and which levels warrant a completion reminder.
  function thinkingReminder(level) {
    const reminders = models()?.efforts.costly_reminder;
    return reminders && Object.hasOwn(reminders, level) ? 'Reminder: you are currently set to ' + reminders[level] : '';
  }
  // @beacon[
  //   id=opc-pane@thinkingWarning,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Draws the shared pre-click warning from live costly-reminder membership and canonical effort order; the first costly level is orange and later levels red, while unavailable metadata clears the marker without gating any call.,
  // ]
  function thinkingWarning(level, ...buttons) {
    const efforts = models()?.efforts;
    const costly = efforts?.canonical.filter(key => Object.hasOwn(efforts.costly_reminder, key)) || emptyLevels;
    const index = costly.indexOf(level);
    const color = index < 0 ? '' : index === 0 ? 'orange' : 'red';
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
      if (e.key === null || e.key === settings?.KEYS?.think) paint();
    });
  }
  // @beacon[
  //   id=opc-pane@thinkClampFor,
  //   slice_labels=opc-agents-prompts,
  //   kind=ast,
  //   comment=Applies live descriptor substring or family-prefix thinking rules in catalog order; missing metadata passes the saved level through unchanged without model-name guesses.,
  // ]
  function thinkClampFor(model, level) {
    const m = String(model || '').toLowerCase();
    for (const rule of models()?.refine.think_clamps || []) {
      const matches = rule.tokens.some(token => rule.match_kind === 'substring'
        ? m.includes(token.toLowerCase())
        : m.split('/').some(part => part.replace(/[_.]/g, '-').startsWith(token.toLowerCase().replace(/[_.]/g, '-'))));
      if (matches && level === rule.from) return rule.to;
    }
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
  //   comment=Refine cleanup refuses an answer that writes out its own instructions: three or more long system lines verbatim or a thinking_mode tag at a line start. Block writers use their explicitly selected writer response contract and existing source-accounting parser instead of treating writer syntax as cleaned dictation.,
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
      // note_writer accepts only a completed native call and returns its text, never a partial stream.
      if (j.schemaVersion !== 1 || typeof j.text !== 'string' || !j.text.trim()) throw incompleteResponse('empty/invalid subscription reply');
      return j.text;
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
  //   id=opc-pane@callOnce,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One inference transport for Refine and both block writers. The selected provider owns endpoint model thinking output allowance billing and cancellation; only selected Claude uses /api/note-writer, sending one typed user field (semantic {text, cache?: true} block array when anthropicUser is present with zero CLI TTL policy, else plain user string for non-block callers). The explicit responseKind keeps cleanup echo checking with Refine and block source accounting with the writer. Server note_parts pass through unchanged for the note owner to validate. No alternate provider or request timer.,
  // ]
  async function callOnce(options, dependencies = {}) {
    const { provider: p, model, apiKey, system, user, anthropicUser, responseKind = 'refine',
      thinking: lvl = models()?.claude_max.note_writer.default.effort ?? null, routerCache = false,
      outputTokens = refineOutputPolicy(p, model)?.defaultTokens ?? null,
      controller: ctrl = new AbortController(), signal,
      fetch: transport = dependencies.transport || ((...args) => globalThis.fetch(...args)) } = options;
    if (!isTransportProvider(p) || typeof model !== 'string' || !model.trim() ||
        typeof lvl !== 'string' || !lvl.trim()) {
      const error = new Error('GET /api/app/metadata unavailable or selection incomplete; select a provider, model and thinking. Retry the model catalog.');
      error.noRetry = true;
      throw error;
    }
    // Controllers preserve the PC's reason_ flags; a separate caller signal means user cancellation.
    const cancel = () => { ctrl.reason_ = 'user'; ctrl.abort(); };
    if (signal && signal !== ctrl.signal) {
      if (signal.aborted) cancel(); else signal.addEventListener('abort', cancel, { once: true });
    }
    try {
      if (p === 'openrouter' || p === 'deepinfra') {
        // Through OpenRouter a Claude model caches only at Anthropic's own breakpoints, sent in content parts (DeepInfra
        // caches a repeated prefix by itself); Read Aloud asks for them, since each pass re-sends the same history.
        const parts = routerCache && p === 'openrouter' && /^anthropic\//.test(String(model)) && Array.isArray(anthropicUser) && !!system?.trim();
        const messages = parts
          ? [{ role: 'system', content: [{ type: 'text', text: system, cache_control: { ...ANTHROPIC_CACHE } }] },
            { role: 'user', content: anthropicUser.map(block => ({ type: 'text', text: block.text, ...(block.cache_control ? { cache_control: { ...ANTHROPIC_CACHE } } : {}) })) }]
          : [{ role: 'system', content: system }, { role: 'user', content: user }];
        const b = { model, ...(Number.isInteger(outputTokens) ? { max_tokens: outputTokens } : {}), messages, usage: { include: true } };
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
        if (responseKind !== 'writer' && instructionEcho(txt, system)) throw incompleteResponse('it wrote out its own instructions');
        const cost = j.usage ? (typeof j.usage.estimated_cost === 'number' ? j.usage.estimated_cost : (typeof j.usage.cost === 'number' ? j.usage.cost : null)) : null;
        const details = routerCache && j.usage?.prompt_tokens_details;
        return { text: txt, cost, estimated: false,
          ...(details ? { cache: { read: Number.isInteger(details.cached_tokens) ? details.cached_tokens : null,
            write: Number.isInteger(details.cache_write_tokens) ? details.cache_write_tokens : null } } : {}) };
      }
      const effort = lvl === 'xhigh' && /claude-(opus|sonnet)-4-6(?![0-9])/.test(model) ? 'high' : lvl;
      const userPayload = Array.isArray(anthropicUser) && anthropicUser.length
        ? anthropicUser.map(block => ({ text: block.text, ...(block.cache_control ? { cache: true } : {}) }))
        : user;
      const resp = await transport(ENDPOINT.anthropic, {
        method: 'POST', cache: 'no-store', credentials: 'same-origin', signal: ctrl.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ schemaVersion: 1, system, user: userPayload, model, effort,
          ...(Number.isInteger(outputTokens) ? { outputTokens } : {}) }),
      });
      const j = await resp.json().catch(() => null);
      if (!resp.ok) {
        const e = new Error(j?.error || 'HTTP ' + resp.status); e.status = resp.status; throw e;
      }
      if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError');
      const txt = responseText(p, j);
      if (responseKind !== 'writer' && instructionEcho(txt, system)) throw incompleteResponse('it wrote out its own instructions');
      return { text: txt, cost: null, estimated: false, ...(j.note_parts ? { note_parts: j.note_parts } : {}),
        cache: { read: j.usage?.cache_read_input_tokens ?? null, write: j.usage?.cache_creation_input_tokens ?? null } };
    } catch (err) {
      if (err && err.name === 'AbortError') {
        // Only an abort reaches here: Dan's Cancel, or the caller stopping its own controller. No timer ends a call.
        const e = new Error(ctrl.reason_ === 'user' ? 'Refine canceled.' : 'Refine stopped.');
        e.userCanceled = ctrl.reason_ === 'user'; e.wasAbort = ctrl.reason_ !== 'user'; throw e;
      }
      throw err;
    } finally {
      if (signal && signal !== ctrl.signal) signal.removeEventListener('abort', cancel);
    }
  }

  // @beacon[
  //   id=opc-pane@retryRefineRequest,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one bounded retry policy around every Refine transport: 500/1000/2000/4000/8000 ms after HTTP 429 or 5xx, at most two extra tries for a network failure, and Dan's Cancel aborts at once. Never retried: a cancellation, an owner abort, an incomplete selection or a completed answer; nothing is narrowed by provider.,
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
    refineOutputPolicy, thinkClampFor, isTransportProvider,
    get THINK_LEVELS() { return models()?.efforts.canonical ?? emptyLevels; },
    thinkingReminder, thinkingWarning, thinkingChanged, watchThinkingWarning, responseText, incompleteResponse, cacheSummary });
})();
