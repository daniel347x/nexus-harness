/* Reply is a view and adapters on the page composer. Instruction, blocks and words
 * spoken meanwhile are pills in its one snapshot. No Reply store, holding box,
 * recorder, lane, expiry, tab merge or second Send queue. The source-backed writer
 * and section composer retain the landed words-only contract [ap:VN7U34].
 * Witnessed emoji-only agent feedback is an ordinary checked words block, never
 * source attribution or a second Send path [ap:BLE9XB]. */
(() => {
  'use strict';
  const BREAK = '\n\n---\n\n', WRITER_LIMIT = 8 * 1024 * 1024, EXCERPT = 160;
  const config = { sheet: false, setup: 'the editor’s ⚙ Refine settings (desktop)', host: null };
  const texts = new Map(), listeners = new Set();
  let view = null, subscribed = false, lastWrite = null, lastRequest = null, lastStructureRequest = null;
  const engine = () => globalThis.opcNoteEditor.engine;
  const composer = () => globalThis.opcComposer.get();
  const boxOf = key => 'reply:' + key;
  const state = () => composer().state();
  const pills = box => (state().order[box] || []).map(id => state().pills[id]).filter(Boolean);
  // Every model-bearing click waits for the catalog's own answer, then resolves the model, cap and
  // saved thinking level it names; an unanswered catalog leaves explicit saved values usable and the
  // core's callOnce refuses a missing one visibly against /api/app/metadata.
  async function catalogReady() { try { await globalThis.opcModelDescriptors?.ready?.(); } catch (_) {} }
  function writerChoiceRefusal(settings) {
    const missing = [!settings?.model && 'model', !settings?.thinking && 'thinking'].filter(Boolean).join(' and ') || 'model or thinking';
    const status = globalThis.opcModelDescriptors?.state?.status || 'unavailable';
    return 'Claude can’t write this reply: the writer has no ' + missing.replace(' and ', ' and no ') + ' chosen' + (status === 'ready'
      ? ' — choose one in the note editor’s writer settings (⚙ beside ✍️ Short or ✍️ Full).'
      : ' — the model catalog (/api/app/metadata) has not answered, so the writer choices are unavailable. Retry the catalog in ⚙ Refine settings, or choose a saved writer model there.');
  }
   const instruction = box => {
     const list = pills(box), current = state().pills[state().shown[box]];
     return current?.role === 'instruction' ? current
       : list.find(p => p.role === 'instruction' && p.phase === 'waiting') || list.filter(p => p.role === 'instruction').at(-1);
   };
  const shown = box => state().pills[state().shown[box]];
  const running = box => pills(box).some(p => p.work.length);
  const headingOf = text => String(text || '').replace(/^\s*#{1,6}[ \t]+/, '').split('\n')[0];
  const clock = seconds => Number.isFinite(seconds) && seconds > 0 ? new Date(seconds * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '';
  const toolOf = t => typeof t.tool === 'string' ? t.tool : '';
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  function descriptor(key) {
    const box = boxOf(key), meta = state().boxes[box]?.meta;
    if (!meta) return null;
    return { key, box, ref: meta.ref, turn: meta.turn, destination: meta.destination,
      get instruction() { return instruction(box); },
      get pills() { return pills(box).filter(p => p.role !== 'instruction').map(p => Object.freeze({ ...p, ...p.meta })); },
      get active() { return state().shown[box]; } };
  }
  function resolveTurnSpeaker(who, speaker, sender, senderLabel) {
    if (who !== 'user') return { who, speaker };
    const raw = typeof sender === 'string' ? sender.trim() : '';
    if (raw === 'app:oc-manager-app') return { who: 'user', speaker: speaker || 'You', sender: raw };
    const label = typeof senderLabel === 'string' && senderLabel.trim() ? senderLabel.trim()
      : (raw && raw !== 'not recorded' ? raw : '');
    return { who: 'sender', speaker: label, sender: raw || 'not recorded' };
  }
  function turnName(r) {
    const t = r.turn, when = clock(t.time);
    const who = t.who === 'user' ? 'your message'
      : t.who === 'sender' ? (t.speaker ? t.speaker + '’s message' : 'an earlier message')
      : t.who === 'call' ? 'the ' + (toolOf(t) ? toolOf(t) + ' ' : '') + 'tool call'
      : (t.speaker || 'the assistant') + '’s reply';
    return who + (when ? ' · ' + when : '');
  }
  const said = (r, text, error = false) => {
    if (view?.key === r.key) { view.status.textContent = text; view.status.dataset.error = String(error); }
    else if (error) engine().notify('Reply · ' + turnName(r) + ': ' + text, { error });
  };
  const choiceOf = r => replyDestination(descriptor(r.key) || r);
  const readyTarget = async choice => {
    if (choice.row) return config.host.managerOrigin(choice.row);
    return choice.origin || config.host?.origin?.() || null;
  };
  // @beacon[
  //   id=opc-pane@replyDestination,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Keep the existing Reply destination choice between the source Manager and Programs top Manager. Capture this choice in the core at the tap; later selection never redirects a waiting Reply. An explicit current choice has no fallback to an older composer target.,
  // ]
  function replyDestination(r) {
    const host = config.host, pair = r.turn.archived ? null : host?.managerPair?.(r.turn.session);
    const verdict = pair && globalThis.opcOlderManager?.judge(globalThis.opcManagerOrder, pair.here.names, pair.current.names);
    const toCurrent = !r.turn.archived && r.destination?.toCurrent === true;
    if (!verdict) return { toCurrent, target: toCurrent ? null : host?.target?.() || null, origin: host?.origin?.() || null };
    const picked = toCurrent ? pair.current : pair.here;
    return { verdict, toCurrent, row: picked.row, target: { session: picked.session, name: 'Manager-Session-' + (toCurrent ? verdict.current : verdict.here) } };
  }
  function contextOf(r, wholeConversation = false) {
    return { context: { item: r.key, ref: r.ref, whole: true, ...(wholeConversation ? { surroundings: 'whole' } : {}) } };
  }
  async function readTurn(r, settings, signal, wholeConversation = false) {
    let data = null, why = '';
    const context = contextOf(r, wholeConversation);
    try { data = await engine().noteConversation(context, settings, signal); }
    catch (e) { if (signal.aborted) throw e; why = e.message || 'unknown error'; }
    if (signal.aborted) throw Object.assign(new Error('cancelled'), { userCanceled: true });
    if (wholeConversation && (!data || data.unavailable)) throw new Error('the whole source conversation could not be read' + (why || data?.unavailable ? ': ' + (why || data.unavailable) : ''));
    const part = data?.availability === 'oversize' ? ' · only part of this turn could be read: it is over the reader’s limit'
      : data?.completeness?.status === 'partial' ? ' · only part of this turn could be read: ' + (data.completeness.reason || 'the reader could not prove both ends')
        : data?.completeness === 'preview' ? ' · only a preview of this turn could be read' : '';
    return { history: data?.history || '', historyBoundaries: data?.historyBoundaries, after: data?.after || '', item: data?.item || texts.get(r.key) || '', why,
      kind: r.turn.who === 'call' || data?.kind === 'call' ? 'call' : r.turn.who === 'user' ? 'user' : 'assistant',
      said: engine().contextSaid(context, data) + (why ? ' · ' + why : '') + part };
  }
  function splitDraft(block) {
    const own = block.split('\n', 1)[0].trim() === REPLY_WORDS_MARK;
    if (own) block = block.includes('\n') ? block.slice(block.indexOf('\n') + 1).trimStart() : '';
    const hit = new RegExp('(^|[^`\'"‘“])' + REPLY_DRAFT_MARK + '(?![`\'"’”])').exec(block);
    if (!hit) return { summary: block, draft: '', ...(own ? { kind: 'words' } : {}) };
    const at = hit.index + hit[1].length;
    return { summary: block.slice(0, at).replace(/\s+$/, ''), draft: block.slice(at + REPLY_DRAFT_MARK.length).trim(), ...(own ? { kind: 'words' } : {}) };
  }
  function writerReasoning(text) {
    const raw = text.replace(/`+[^`\r\n]*`+/g, '');
    return /(?:^|[\r\n])[ \t]*(?:>[ \t]*)*<\/?thinking_mode(?=[ \t\r\n/>]|$)/i.test(raw) ||
      /<thinking_mode(?:[ \t]+[^<>\r\n]*)?>[\s\S]*?<\/thinking_mode[ \t]*>/i.test(raw);
  }
  const reasoningBlock = b => writerReasoning(b.summary) || writerReasoning(b.draft);
  // @beacon[
  //   id=opc-pane@replyWriterBlocks,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=The source-accounting boundary keeps exact captured words and explicitly removed directions. Bare machine markers separate witnessed emoji-only feedback into one checked words block; an existing trailing emoji suppresses another and cannot be removed. Unmatched source stays in order and calls combine related summaries only. The core instruction owns its source until acknowledgement.,
  // ]
  function writerBlocks(text, source, call = false) {
    // A generated answer has a distinct carrier, never the source-quotation grammar. Keycaps are emoji; bare digits and prose are not.
    const emojiLine = value => {
      if (typeof value !== 'string') return '';
      const line = value.trim(), symbols = line.replace(/[ \t]/g, '');
      return /^(?:[0-9#*]\uFE0F?\u20E3|[\p{Extended_Pictographic}\p{Emoji_Presentation}\uFE0F\u200D\u{1F3FB}-\u{1F3FF}])+$/u.test(symbols)
        && /[\p{Extended_Pictographic}\p{Emoji_Presentation}]|[0-9#*]\uFE0F?\u20E3/u.test(symbols) ? line : '';
    };
    const quotes = value => {
      try { const list = JSON.parse(value); return Array.isArray(list) && list.every(s => typeof s === 'string' && s.trim()) ? list : []; }
      catch (_) { return value.trim() ? [value.trim()] : []; }
    };
    // Both machine markers are unambiguous on a bare line. The sealed writer may omit a repeated NOTE-BLOCK before them.
    const machineBoundary = new RegExp('(?=^(?:' + REPLY_FEEDBACK_MARK + '|' + REPLY_OMIT_MARK + ')[ \\t]*\\r?$)', 'm');
    const raw = writerReasoning(text) ? [] : engine().parseBlocks(text).flatMap(part => part.split(machineBoundary).map(p => p.trim()).filter(Boolean)),
      removed = [], blocks = [];
    const tail = source.trimEnd().split('\n').at(-1), existingAnswer = emojiLine(tail);
    let feedback = null;
    for (const part of raw) {
      const mark = part.split('\n', 1)[0].trim();
      if (mark === REPLY_FEEDBACK_MARK) {
        try {
          const value = JSON.parse(part.slice(part.indexOf('\n') + 1)), answer = emojiLine(value?.answer);
          if (!feedback && answer && Object.keys(value).sort().join(',') === 'answer,request' &&
              typeof value.request === 'string' && value.request.trim() && source.includes(value.request))
            feedback = { request: value.request, answer };
        } catch (_) { /* unusable feedback adds no answer, never a default rating */ }
      } else if (mark === REPLY_OMIT_MARK) {
        try {
          const list = JSON.parse(part.slice(part.indexOf('\n') + 1));
          if (Array.isArray(list) && list.every(s => typeof s === 'string' && s.trim())) removed.push(...list);
        } catch (_) { /* unusable removal evidence removes nothing */ }
      } else {
        const block = splitDraft(part);
        if (block.summary.trim() && !reasoningBlock(block)) blocks.push({ ...block, passages: quotes(block.draft) });
      }
    }
    if (call) {
      const related = blocks.filter(b => b.kind !== 'words');
      if (related.length > 1) {
        const passages = related.flatMap(b => b.passages);
        const joined = { summary: related.map(b => b.summary).join('\n\n'), draft: passages.length ? JSON.stringify(passages) : '', passages };
        blocks.splice(0, blocks.length, joined, ...blocks.filter(b => b.kind === 'words'));
      }
    }
    const claims = [], overlaps = (start, end, list = claims) => list.some(c => start < c.end && end > c.start);
    const locate = passages => {
      const found = []; let from = 0;
      for (const passage of passages) {
        let at = source.indexOf(passage, from);
        while (at >= 0 && (overlaps(at, at + passage.length) || overlaps(at, at + passage.length, found))) at = source.indexOf(passage, at + 1);
        if (at < 0) return [];
        found.push({ start: at, end: at + passage.length }); from = at + passage.length;
      }
      return found;
    };
    for (const block of blocks) claims.push(...locate(block.passages).map(c => ({ ...c, block })));
    // A draft wins over removal. Neither an existing trailing emoji nor the witnessed feedback request is a removable direction.
    const protectedSource = [
      ...(existingAnswer ? [{ start: source.lastIndexOf(existingAnswer), end: source.trimEnd().length }] : []),
      ...(feedback ? [{ start: source.indexOf(feedback.request), end: source.indexOf(feedback.request) + feedback.request.length }] : []),
    ];
    for (const passage of removed)
      claims.push(...locate([passage]).filter(c => !overlaps(c.start, c.end, protectedSource)).map(c => ({ ...c, omit: true })));
    claims.sort((a, b) => a.start - b.start);
    const result = [], fallback = { summary: '### Your words', kind: 'words' };
    const append = (block, words) => {
      if (!words.trim()) return;
      const last = result.at(-1);
      if (last?._block === block) last.draft += '\n\n' + words.trim();
      else result.push({ summary: block.summary, ...(block.kind === 'words' ? { kind: 'words' } : {}), draft: words.trim(), _block: block });
    };
    let at = 0;
    for (const claim of claims) { append(fallback, source.slice(at, claim.start)); if (!claim.omit) append(claim.block, source.slice(claim.start, claim.end)); at = claim.end; }
    append(fallback, source.slice(at));
    for (const block of blocks) if (!claims.some(c => c.block === block) && !block.draft.trim()) {
      const next = result.findIndex(b => blocks.indexOf(b._block) > blocks.indexOf(block));
      result.splice(next < 0 ? result.length : next, 0, { summary: block.summary, draft: '', ...(block.kind === 'words' ? { kind: 'words' } : {}), _block: block });
    }
    const materialized = result.map(({ _block, ...block }) => block);
    if (feedback && !existingAnswer) materialized.push({ summary: '### Reply agent feedback', kind: 'words', draft: feedback.answer });
    return materialized;
  }
  function blocksRequest(key, turn, asked, mode, kind, wholeConversation = false) {
    const request = engine().writerRequest({ context: { item: key } }, turn, asked,
      { system: REPLY_WRITER_SYSTEM_ADDITION, existing: REPLY_WRITER_EXISTING_PREAMBLE, callReminder: REPLY_WRITER_CALL_REMINDER,
        item: REPLY_WRITER_ITEM_PREAMBLE, task: REPLY_WRITER_TASK,
        rules: REPLY_WRITER_RULES, mode, kind, kinds: REPLY_WRITER_KINDS, wholeConversation });
    if (wholeConversation) request.system += '\n\nThis reply goes to a different Manager session that has not seen the source conversation. ' +
      'Give each related summary block a full, self-contained summary of its topic from the entire source conversation, before and after the replied-to turn, not just the nearby turns. ' +
      'Use relevant facts in the <after> section too; it contains the later conversation in this mode. Attribute the old Manager’s words to the source, not to the recipient. ' +
      'Keep only summaries concise in Short mode. Words-only blocks have no summary. Use the conversation around a tool call as context for its one summary block. ' +
      'Keep Dan’s exact source passages, their order and the removed-directions list unchanged; never summarize, expand or rewrite his message.';
    return request;
  }
  const quoted = text => String(text).trim().split('\n').map(line => line.trim() ? '> ' + line : '>').join('\n');
  // @beacon[
  //   id=opc-pane@replySection,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=One Reply section with the existing earlier-turn provenance and quoted summary, attributing user-role turns from recorded message sender (only app:oc-manager-app is 'my message'; Desk, watches, jobs, agents and unrecorded senders render as non-Dan messages). Words-only blocks send only Dan's text. The core joins these sections after contributing jobs settle and records quote/dan replySegments; there is no nested main-draft handoff or second Send slot.,
  // ]
  function section(r, pill, target) {
    if (pill.kind === 'words') return pill.text.trim();
    const t = r.turn, own = !!target?.session && t.session === target.session, when = clock(t.time), call = t.who === 'call', mine = t.who === 'user', otherSender = t.who === 'sender';
    const tool = toolOf(t) ? '`' + toolOf(t) + '` ' : '', from = t.speaker || 'the assistant';
    const who = mine ? 'my message'
      : otherSender ? (t.speaker ? 'the message from ' + t.speaker : 'an earlier message (sender not recorded)')
      : call ? (own ? 'your ' + tool + 'tool call' : 'the ' + tool + 'tool call from ' + from)
      : own ? 'your reply' : 'the reply from ' + from;
    const where = own ? 'in this conversation' : 'in another conversation' + (t.title ? ', “' + t.title + '”' : '') + ' (session `' + t.session.replace(/^(claude|opencode):/, '') + '`)';
    const lines = ['**↩ REPLY TO AN EARLIER ' + (call ? 'TOOL CALL' : 'MESSAGE') + '.** This ' + (mine ? 'follows up on ' : 'answers ') + who + (when ? ' of ' + when : '') + ' ' + where + ', not your latest message.'];
    if (t.excerpt) lines.push((call ? 'Its input began: “' : 'It began: “') + t.excerpt + '”');
    lines.push('Turn id: `' + r.key + '`', '', '**Summary of what I am ' + (mine ? 'following up on' : 'replying to') + ':**', '', quoted(pill.summary), '', '**User says:**', '', pill.text.trim());
    return lines.join('\n');
  }
  // @beacon[
  //   id=opc-pane@replyComposerPorts,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Register Reply Refine structure writer and delivery on the page core. Claude cleanup needs no browser key and uses the same subscription writer as block writing; routers retain keys. readTurn derives Reply writer kind strictly from resolved r.turn.who and data.kind === 'call' (never subjectKind's role-header regex) so non-Dan or unrecorded turns never receive REPLY_WRITER_USER_ADDITION. Saved model thinking prompts context source accounting emoji feedback cancellation and actual completion reporting keep their owners, even with Reply closed. Writer completion never acknowledges Send; no second words store or queue lives here.,
  // ]
  function register(r) {
    const c = composer(), E = engine();
    const afterJob = (context, finished) => {
      const hasJob = s => s.pills[context.pill]?.work.some(job => job.id === context.job.id);
      if (context.signal.aborted || !hasJob(c.state())) return;
      let stop = () => {};
      stop = c.subscribe(s => {
        if (hasJob(s)) return;
        stop();
        if (!context.signal.aborted) finished(s.pills[context.pill]);
      });
    };
    const report = (text, error = false) => {
      if (view?.key === r.key) said(r, text, error);
      else E.notify('Reply · ' + turnName(r) + ': ' + text, {error});
    };
    const ports = {
      capture: () => choiceOf(r),
      finishAction: p => ({ write: p.role === 'instruction' }),
      async refine(context) {
        const core = globalThis.opcRefineCore, settings = E.refineSettings(), region = context.job.region;
        if (settings.provider !== 'anthropic' && !settings.apiKey) throw new Error('Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '.');
        if (!region.transcription.trim()) throw new Error(region.sinceBreak ? 'Nothing after the last break line; your text is unchanged.' : 'The selection is empty; your text is unchanged.');
        const what = region.sinceBreak ? 'the part after the last break line (---, ... or …)' : region.usingSelection ? 'the selection' : 'the whole text';
        said(r, 'Refining ' + what + '… reading its conversation');
        const turn = await readTurn(r, settings, context.signal), meta = state().pills[context.pill]?.meta || {};
        said(r, 'Refining ' + what + '… ' + turn.said);
        const block = core.replyContext({ turn: turn.item, after: turn.after, summary: meta.kind === 'words' ? '' : meta.summary || '', call: turn.kind === 'call', message: meta.kind === 'words' });
        const doubt = context.job.kind === 'chunk' ? core.doubtedWords(region.transcription, context.doubted) : '';
        const parts = E.refineParts();
        const request = core.buildRequest({ transcription: region.transcription, parts: { ...parts, system: parts.system + '\n\n' + REPLY_EMOJI_GRANT }, history: turn.history, historyBoundaries: turn.historyBoundaries,
          draftBefore: region.usingSelection ? context.text.slice(0, region.start) : '', draftAfter: region.usingSelection ? context.text.slice(region.end) : '',
          between: [...block.between, ...(doubt ? [{ text: doubt }] : [])] });
        lastRequest = request;
        const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey,
          thinking: settings.thinking,
          outputTokens: settings.outputTokens,
          system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true, signal: context.signal });
        const paid = E.spent(result);
        // Presentation observes the real job boundary. A dropped or cancelled
        // answer must not be called applied, and this listener owns no words.
        afterJob(context, p => {
          if (!p) return;
          if (p.note) said(r, p.note, /failed:/i.test(p.note));
          else said(r, 'Refined ' + what + ' ' + (turn.said.startsWith('(') ? turn.said : '(' + turn.said + ')') + paid + '.');
        });
        return core.unmarkDoubted(String(result.text).replace(/\s+$/, ''), doubt, region.transcription);
      },
      async structure(context) {
        const core = globalThis.opcRefineCore, settings = E.refineSettings(), turn = await readTurn(r, settings, context.signal);
        if (settings.provider !== 'anthropic' && !settings.apiKey) throw new Error('no Refine key on this device');
        const between = core.replyContext({ turn: turn.item, after: turn.after, call: turn.kind === 'call' }).between.slice(0, -1);
        const request = opcStructure.request({ core, parts: E.refineParts(), history: turn.history, historyBoundaries: turn.historyBoundaries || [], draft: context.text, between });
        lastStructureRequest = request;
        const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey,
          thinking: settings.thinking,
          outputTokens: settings.outputTokens,
          system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true, signal: context.signal });
        E.spent(result);
        const ops=opcStructure.parseOps(result.text);
        if (!ops) throw new Error('The structure pass returned no usable operations; words stay.');
        return ops;
      },
      async write(context) {
        const settings = E.writerSettings(), choice = context.to || choiceOf(r), started = Date.now(), mode = context.job.mode;
        // A saved model and thinking are what /api/note-writer receives; an unanswered catalog with
        // no explicit pair is refused by name instead of posted as undefined.
        if (!settings.ready || !settings.model || !settings.thinking) throw new Error(writerChoiceRefusal(settings));
        const label = E.writerLabel(settings);
        said(r, 'Claude is writing ' + (r.turn.who === 'call' ? 'a ' + mode + ' block' : mode + ' blocks') + ' (' + label + ')… reading the turn’s conversation');
        const turn = await readTurn(r, E.refineSettings(), context.signal, choice.toCurrent);
        if (!turn.item.trim()) throw new Error('the turn could not be read' + (turn.why ? ': ' + turn.why : ''));
        const request = blocksRequest(r.key, turn, context.text, mode, turn.kind, choice.toCurrent);
        lastWrite = request;
        const body = JSON.stringify({ schemaVersion: 1, system: request.system, user: request.user, model: settings.model, effort: settings.thinking });
        if (E.utf8Size(body) > WRITER_LIMIT) throw new Error('the turn and its conversation are over the 8 MiB one call can take; choose Budgeted history or reply to a smaller turn');
        const call = turn.kind === 'call';
        said(r, 'Claude is writing ' + (call ? 'a ' + mode + ' block' : mode + ' blocks') + ' (' + label + ') ' +
          (call && !choice.toCurrent ? E.callSaid(turn) : turn.said) + ', ' +
          E.sizeSaid(E.utf8Size(request.system) + E.utf8Size(request.user)) + ' in all… it usually takes under a minute.');
        const response = await fetch('/api/note-writer', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal: context.signal, headers: { 'Content-Type': 'application/json' }, body });
        let reply = null; try { reply = await response.json(); } catch (_) {}
        if (!response.ok || reply?.schemaVersion !== 1 || typeof reply.text !== 'string') throw new Error(reply?.error || 'HTTP ' + response.status);
        const blocks = writerBlocks(reply.text, context.text, turn.kind === 'call');
        if (!blocks.length) throw new Error('Claude answered with no usable blocks; your instruction stays.');
        afterJob(context, p => {
          if (p?.note) return report(p.note, /failed:/i.test(p.note));
          const seconds = Math.max(1, Math.round((Date.now() - started) / 1000));
          const done = blocks.length === 1 ? 'One ' + mode + ' block, in ' + seconds + ' s: open its pill, read your words, then Send.'
            : 'Claude wrote ' + blocks.length + ' ' + mode + ' blocks in ' + seconds + ' s: check the ones you are replying to, then OK.';
          report(done);
        });
        return blocks.map(({ summary, draft, kind }) => ({ text: draft, meta: { summary, ...(kind ? { kind } : {}), ticked: true, chosen: context.job.through || blocks.length === 1,
          ...(draft && kind !== 'words' ? { unread: true } : {}), cleanedVersion: 0,
          prefix: kind === 'words' ? '' : section(r, { summary, text: '' }, choice.target) } }));
      },
      async send(context) {
        if (!context.to?.target) throw new Error(context.to?.toCurrent ? 'The current Manager is not listed; your words stay.' : 'Choose a Manager first; your words stay.');
        const to = await readyTarget(context.to);
        if (!to) throw new Error('The Manager’s target could not be read; your words stay.');
        return config.host.deliver({ ...context, to });
      },
    };
    for (const kind of ['refine','structure','write','send']) {
      const run=ports[kind];
      ports[kind]=async context=>{
        const release=E.holdAwake();
        try {
          // Refine, structure and the writer wait for the catalog's own answer; Send carries no model.
          if (kind !== 'send') {
            await catalogReady();
            if (context.signal.aborted) throw Object.assign(new Error('cancelled'), { userCanceled: true });
          }
          return await run(context);
        }
        catch (error) {
          if (!context.signal.aborted && !error.userCanceled)
            afterJob(context, p => { if (p?.note) report(p.note, true); });
          throw error;
        } finally { release(); }
      };
    }
    c.register(r.box,ports);
  }
  const actionable = p => p && p.role !== 'instruction' && (p.text.trim() || p.work.some(j => j.kind === 'chunk')) && p.meta?.ticked !== false && !p.meta?.unread;
  function scope(mode) {
    const b = view?.box;
    return { selectionStart: b?.selectionStart || 0, selectionEnd: b?.selectionEnd || 0, afterBreak: mode === 'break' };
  }
  const preparedInstruction = r => {
    const p=instruction(r.box);return p ? {pill:p.id,version:p.version || 0} : null;
  };
  // @beacon[
  //   id=opc-pane@replyRefineAndBlocks,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=RA&B queues the chosen passage then the Short or Full writer on the instruction's core list. UI activation carries only its pill/version fact to reuse completed cleanup; omitted or stale preparation takes ordinary Refine. Flush recording first. Through captures the destination and closes the view while core work continues; Cancel preserves source and later words.,
  // ]
  async function refineAndBlocks(r, passage = 'break', mode = 'short', through = false, prepared = null) {
    const c = composer(), p = instruction(r.box);
    if (!p) return 'refused';
    if (p.phase === 'waiting') { c.cancelSend(p.id); return 'cancelled'; }
    if (!p.text.trim() && !p.work.some(j => j.kind === 'chunk')) { said(r,'Nothing to Refine yet. Use Short or Full for the whole turn.');return 'refused'; }
    if (state().stack.at(-1) === r.box && state().recorder.mode !== 'off') c.finish({ send: false });
    const matches=prepared?.pill===p.id && prepared.version===(p.version || 0);
    const out = c.write(p.id, { ...scope(passage), mode, through,
      refineFirst: !(matches && p.meta?.cleanedVersion === (p.version || 0) && p.text.trim()), reuseClean: matches, to: choiceOf(r) });
    if (out.refused) { said(r, out.refused, true); return 'refused'; }
    if (through && view?.key === r.key) close();
    await c.settled(); return state().pills[p.id]?.note ? 'stopped' : 'written';
  }
  function writeBlocks(r, mode = 'short', through = false) {
    const p = instruction(r.box); if (!p) return;
    if (p.phase === 'waiting') return composer().cancelSend(p.id);
    if (state().stack.at(-1) === r.box && state().recorder.mode !== 'off') composer().finish({ send: false });
    return composer().write(p.id, { mode, through, to: choiceOf(r) });
  }
  // @beacon[
  //   id=opc-pane@replySend,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
   //   comment=Reply Send flushes recording and stamps section prefixes from the destination captured at this tap. Core work joins chosen read pills after their jobs settle and uses one retained-id Send slot. Failed submissions retry the same words id and destination. The existing reasoning refusal names the visible Delete pill control. The primary go action still waits for the open block picker. No main-draft staging; the explicit deferred non-Manager desktop handoff is the only transfer exception.,
  // ]
  function send(r, refineFirst = false, mode = 'whole') {
    const c = composer(), choice = choiceOf(r);
    if (state().stack.at(-1) === r.box && state().recorder.mode !== 'off') c.finish({ send: false });
    const list = pills(r.box).filter(actionable);
    const retry = shown(r.box);
    if (retry?.phase === 'failed' && retry.sendId) return c.send(retry.id);
    if (!list.length) return said(r, 'Nothing to send yet: open a block and say what you want about it.');
    if (list.some(p => p.meta?.kind !== 'words' && (writerReasoning(p.meta?.summary || '') ||
      p.meta?.cleanedVersion === (p.version || 0) && writerReasoning(p.text)))) {
      return said(r, 'Not sent: a pill contains the writer’s reasoning. Copy any of your words you want to keep, then use Delete pill and try Short or Full again.', true);
    }
    for (const p of list) {
      if (!p.meta?.submitted) c.annotate(p.id, { prefix: p.meta?.kind === 'words' || !p.meta?.summary ? '' : section(r, { summary: p.meta.summary, text: '' }, choice.target) });
      if (refineFirst && p.meta?.cleanedVersion !== (p.version || 0)) c.refine(p.id, { ...(p.id === state().shown[r.box] ? scope(mode) : { afterBreak: mode === 'break' }), continuation: true });
    }
    const out = c.send(list[0].id, { to: choice });
    if (out.refused) said(r, out.refused, true);
    return out;
  }
  function goReply(r) {
    if (view?.key === r.key && view.picker) return;
    return shown(r.box)?.role === 'instruction' ? writeBlocks(r) : send(r);
  }
  function keep(event) { if (!config.sheet || engine().keyboardUp(view?.box)) event.preventDefault(); }
  function wireLift() {
    engine().liftTaps(event => {
      const on = view && config.sheet && engine().keyboardUp(view.box) && view.layer.contains(event.target);
      const control = on ? event.target.closest?.('a, button, label, .opc-reply-help-sheet') : null;
      return control && control.tagName !== 'A' && !control.closest?.('.opc-dictation-controls') && !control.classList.contains('opc-note-kbd') ? control : null;
    });
  }
  const HELP = {
    instruction: {
      title: 'Asking for summary blocks',
      lead: 'Use 🎙 Record for ElevenLabs dictation; Wispr Flow remains separate typed input. Say what you are replying to, or leave the box empty for one block per topic. Short and Full change the summaries, never your source words. Words said while the writer runs have their own pill. Pause and tap 📤 to continue to Short blocks; hold 📤 → Finish only stops and structures.',
    },
    pill: {
      title: 'Replying to this block',
      lead: 'Tap a pill, read its draft and add your words, then Send. ✎ on a pill is a draft of your words: it goes with Send once you have opened a draft here. Uncheck a pill to keep it for later. Words-only blocks send just your words, without a summary. Pause and tap 📤 to finish the chunks and structure, then use this same Reply Send.',
    },
    picker: {
      title: 'Choosing your blocks',
      lead: 'Check each block you want to reply to. ✎ under a block is a draft of your words. Unchecked blocks stay recoverable on their own pills; words said meanwhile stay on their separate pill, never poured into a generated block.',
    },
  };
  const helpStep = () => view.picker ? 'picker' : shown(boxOf(view.key))?.role === 'instruction' ? 'instruction' : 'pill';
  function closeHelp() { if (view?.help) { view.help.remove(); view.help = null; } }
  // @beacon[
  //   id=opc-pane@replyHelp,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Phone help projects the current instruction block or picker actions with their live labels and descriptions. It keeps focus and closes on input Escape or a changed pill/step. No holding owner or stored help state; desktop retains its hover descriptions.,
  // ]
  function showHelp() {
    if (!view || !config.sheet) return;
    if (view.help) return closeHelp();
    const step = helpStep(), words = HELP[step], sheet = el('div', 'opc-reply-help-sheet'), list = el('dl', 'opc-reply-help-list');
    const controls = step === 'picker' ? [view.picker.querySelector('.opc-note-picker-ok'), view.picker.querySelector('.opc-note-picker-cancel')]
      : [view.go, view.full, view.chain, view.refine, view.after, view.undo,
        ...(step === 'pill' ? [view.tickRow, view.more] : []), view.message.grow, view.remove, view.restore, view.shut];
    for (const control of controls) if (control && !control.hidden)
      list.append(el('dt', '', control.textContent.trim()), el('dd', '', control.title));
    sheet.dataset.step = step; sheet.setAttribute('role', 'note');
    sheet.append(el('p', 'opc-reply-help-close', 'Tap to close'), el('h3', 'opc-reply-help-title', words.title),
      el('p', 'opc-reply-help-lead', words.lead), list,
      el('p', '', 'Failed or uncertain Send keeps its words, destination and id. Explicit Send again reuses that id; nothing restarts after reload. Snapshot failure never blocks typing or Send. If a reload restores old words without their id after storage failed through delivery, a later Send can duplicate them.'));
    sheet.addEventListener('pointerdown', keep); sheet.addEventListener('click', closeHelp);
    view.help = sheet; view.panel.append(sheet);
  }
  function helpButton() {
    const button = el('button', 'opc-note-button opc-reply-help', '?');
    button.type = 'button'; button.setAttribute('aria-label', 'What each button does here');
    button.addEventListener('pointerdown', keep); button.addEventListener('click', showHelp);
    return button;
  }
  // @beacon[
  //   id=opc-pane@replyPaint,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Project core pills into Reply's controls headings read marks summary destination and pending state after the shared binding paints, preserving the ElevenLabs Scribe microphone tooltip and keeping an empty block pill focused when a stopped through-writer awaits words. THINK_LEVELS is guarded as a live array so pre-catalog paint has no TypeError and the Refine level stands in for the chain warning; opcModelDescriptors.subscribe repaints when the catalog settles. New drafts read from their head with an end caret; later numeric positions stay in the shared view. Keep contextual help focus accessible menus thinking disclosures and shown-pill Delete state. No words work list or Send owner lives here.,
  // ]
  function paint() {
    if (!view) return;
    const r = descriptor(view.key), p = shown(r.box), writer = instruction(r.box);
    if (!state().stack.includes(r.box)) { close(false); return; }
    const beforeStep = helpStep(), changedPill = view.shownPill !== p?.id;
    if (changedPill) view.message.top();
    if (p?.role === 'block' && !view.readPills.has(p.id)) {
      // A new draft is read from its head even though the caret is ready at its
      // end. The shared binding remembers later numeric positions on return.
      view.box.scrollTop = 0; view.readPills.add(p.id);
    }
    view.shownPill = p?.id;
    const made = pills(r.box).filter(p => p.role === 'block' && !p.meta?.chosen), group = made.map(p => p.id).join('|');
    if (!view.picking && made.length > 1 && group !== view.sheetGroup) {
      view.sheetGroup = group; showPicker(r, made);
    }
    if (view.help && (changedPill || beforeStep !== helpStep())) closeHelp();
    if (p?.id !== writer?.id && p?.role !== 'block' && writer?.note && !writer.work.length && !p?.text.trim() && !p?.work.length) {
      composer().tapPill(writer.id); return;
    }
    if (!view.picker && p?.meta?.unread) { composer().annotate(p.id, { unread: false }); return; }
    const isInstruction = p?.role === 'instruction', job = p?.work[0], writing = writer?.work.some(j => j.kind === 'write');
    if (writer?.note && !writer.work.length) { view.status.textContent = writer.note; view.status.dataset.error = String(/failed/i.test(writer.note)); }
    view.card.hidden = !p?.meta?.summary;
    if (config.sheet) view.message.lead.hidden = view.card.hidden;
    if (!view.card.hidden) engine().drawBlock(view.summary, p.meta.summary);
    const waiting = pills(r.box).some(p => p.phase === 'waiting'), failed=pills(r.box).some(p=>p.phase==='failed');
    view.structureBar.hidden = !waiting && !failed && !p?.work.length && !p?.note && p?.undo == null;
    view.tickRow.hidden = isInstruction || !p;
    view.tick.checked = !!p?.text.trim() && p.meta?.ticked !== false; view.tick.disabled = !p?.text.trim();
    view.go.textContent = isInstruction ? writing ? 'Stop Claude' : '✍️ Short' : 'Send' + (pills(r.box).filter(actionable).length ? ' · ' + pills(r.box).filter(actionable).length : '');
    view.go.disabled = !state().owner || !isInstruction && !pills(r.box).some(actionable);
    view.full.hidden = !isInstruction;
    view.menu.classList.toggle('opc-reply-rab-menu',isInstruction);
    for (const row of view.rabRows) row.hidden = !isInstruction;
    view.rasRefine.hidden = view.rasBreak.hidden = isInstruction;
    const manualRefine = job?.kind === 'refine', refining = ['refine', 'chunk'].includes(job?.kind);
    view.chain.textContent = manualRefine || writer?.phase === 'waiting' && isInstruction ? 'Cancel' : isInstruction ? 'RA&B' : 'RA&S';
    view.box.dataset.ring = String(p?.role === 'block');
    view.box.dataset.refining = String(refining);
    if (view.mic) {
      const micTitle = view.mic.title ?? '';
      const micBase = micTitle === view.micTitled ? view.micBaseTitle : micTitle;
      view.micBaseTitle = micBase; view.micTitled = micBase + ' · ElevenLabs Scribe';
      view.mic.title = view.micTitled;
    }
    // The shared view owns these nodes and their actions. Reply supplies only
    // the summary-based label and read/tick presentation of its current pills.
    for (const item of pills(r.box)) {
      const chip = view.strip.querySelector('[data-id="' + item.id + '"]');
      if (!chip || item.role !== 'block') continue;
      chip.classList.add('opc-reply-pill');
      const summary = item.meta?.summary || '', name = headingOf(summary);
      chip.querySelector('.dr-label').textContent = globalThis.opcDrafts?.label?.(name || summary) || (name || summary).slice(0, 32);
      const busy = item.work.length || ['waiting', 'sending', 'failed'].includes(item.phase);
      if (!busy && !item.note) {
        chip.querySelector('.dr-mark').textContent = item.meta?.unread ? '✎' : actionable(item) ? '✓' : '';
        chip.dataset.mark = item.meta?.unread ? 'draft' : actionable(item) ? 'goes' : '';
      }
      chip.title = (item.meta?.unread ? 'A draft of your words: tap to read it, and it goes with Send.\n' : '') +
        summary.replace(/^\s*#{1,6}[ \t]+/, '').replace(/[`*_]/g, '').slice(0, 200);
    }
    view.refine.textContent = manualRefine && !job.afterBreak ? 'Cancel' : 'Refine';
    view.after.textContent = manualRefine && job.afterBreak ? 'Cancel' : 'After ---';
    view.refine.disabled = manualRefine && !!job.afterBreak;
    view.after.disabled = manualRefine && !job.afterBreak;
    // Undo/Redo is presentation of the one swap, not another saved text. The
    // existing metadata-only trace identifies public Undo, typing and job
    // completion even when a touch acts on lift rather than on a later click.
    const last = composer().diagnostics().at(-1);
    if (last && last.n !== view.undoEvent) {
      view.undoEvent = last.n;
      if (last.event === 'undo') {
        if (view.undoFaces.has(last.pill)) view.undoFaces.delete(last.pill);
        else view.undoFaces.add(last.pill);
      } else if (last.event === 'type' || last.event === 'jobDone') view.undoFaces.delete(last.pill);
    }
    view.undo.textContent = view.undoFaces.has(p?.id) ? 'Redo' : 'Undo';
    view.undo.title = view.undoFaces.has(p?.id) ? 'Put the refined text back.' : 'Put back the whole text from before the last Refine.';
    view.remove.disabled = !state().owner || ['waiting', 'sending'].includes(p?.phase);
    view.remove.title = 'Delete only this pill. Its words stay in the one Restore slot; other pills are untouched.';
    const ordinary = isInstruction ? 'the instruction you will give Claude' : 'your words about this block';
    view.refine.title = manualRefine && !job.afterBreak ? 'Stop this Refine; your words stay and nothing sends.'
      : 'Tidy ' + ordinary + (isInstruction ? ', including what you want to ask' : '') + ': the selection, else the whole text; the turn and its conversation go as context. ' +
        (isInstruction ? 'This only tidies your words; nothing goes to that agent until ✍️ Short or ✍️ Full.' : 'Nothing is sent yet.');
    view.after.title = manualRefine && job.afterBreak ? 'Stop this Refine; your words stay and nothing sends.'
      : 'Tidy only the text after the last break line (---, ... or …) or the selection. ' +
        (isInstruction ? 'Nothing goes to that agent until ✍️ Short or ✍️ Full.' : 'Nothing is sent yet.');
    view.chain.title = view.chain.textContent === 'Cancel' ? manualRefine ? 'Stop this Refine; your words stay and nothing sends.' : 'Stop this waiting continuation; nothing is sent and your words stay.'
      : isInstruction ? 'Refine and Blocks in one tap: Refine → Short blocks, Refine → Full blocks, After --- → Short blocks, After --- → Full blocks. Refine cleans the selection, else the whole instruction. After --- cleans the selection, else its last passage outside code fences. The writer uses the complete instruction with only that passage replaced. Full keeps the full summary. → Send beside a choice goes on to Send only if every block has words and no words arrived meanwhile. Close keeps the work running; later words have their own pill.'
        : 'Choose Refine, then Send, or After ---, then Send. EVERY checked pill goes together after its own work; the passage choice applies to the pill shown here.';
    const destination = choiceOf(r).target?.name || 'the Manager';
    view.go.title = isInstruction ? 'Ask Claude for SHORT summary blocks on your subscription (exactly one for a tool call, none if all your words are unrelated). Leave the box empty for one block per topic, or say what you want to ask. Claude drafts your words for that block from your exact source; where that is not clear, its box stays empty. Read the drafts before Send. Nothing is sent yet.'
      : 'Once you have read the drafts, every pill with a check mark goes to ' + destination + ' as one message. Failed Send keeps its words and retained id; only acknowledgement removes them.';
    view.full.title = 'Ask Claude for FULL summary blocks, one block per topic, on your subscription. Keep all source words; nothing is sent yet.';
    view.tickRow.title = 'A checked pill goes with Send. Open a draft to read it; uncheck it to hold it back for a later message.';
    view.chain.setAttribute('aria-haspopup', 'menu'); view.chain.setAttribute('aria-expanded', String(!view.menu.hidden));
    for (const row of view.rabRows) for (let i = 0; i < row.children.length; i++) {
      const control = row.children[i], passage = control.className.includes('rab-whole') ? 'Selection, else the whole instruction' : 'Selection, else after the last break line (---, ... or …), else the whole instruction';
      const mode = control.className.includes('-short') ? 'Short' : 'Full';
      control.title = i === 0 ? passage + '; then write blocks exactly as ✍️ ' + mode + ' does.'
        : (control.className.includes('rab-whole') ? 'Refine' : 'After ---') + ' → ' + mode + ' blocks → Send: the same, then Send with no further tap if every block has words and nothing arrived meanwhile. This view closes at admission; Close never stops the work.';
    }
    const E = engine(), core = globalThis.opcRefineCore, refineLevel = E.refineSettings().thinking;
    core.thinkingWarning(refineLevel, view.refine, view.after);
    const writerLevel = E.writerSettings().thinking;
    core.thinkingWarning(isInstruction ? writerLevel : '', view.go, view.full);
    // Before the catalog settles THINK_LEVELS is [], so both indexes are -1 and the Refine level
    // stands in: no TypeError, no invented writer level, and the pickers repaint on subscribe.
    const levels = Array.isArray(core.THINK_LEVELS) ? core.THINK_LEVELS : [];
    const chainLevel = isInstruction && levels.indexOf(writerLevel) > levels.indexOf(refineLevel) ? writerLevel : refineLevel;
    core.thinkingWarning(chainLevel, view.chain);
    for (const row of view.rabRows) core.thinkingWarning(chainLevel, ...row.children);
    view.undo.hidden = p?.undo == null;
    view.box.placeholder = isInstruction ? (r.turn.who === 'call' ? 'What do you want to ask about this call? Leave it blank for one block.' : 'What do you want to ask? Leave it blank for one block per topic.') : 'Your words for this block, or another topic.';
    const choice = choiceOf(r); view.destination.hidden = !choice.verdict && !choice.toCurrent;
    view.destinationSwitch.textContent = 'Target older Manager: ' + (choice.toCurrent ? 'off' : 'on');
    view.destinationSwitch.setAttribute('aria-checked', String(!choice.toCurrent));
    view.destinationName.textContent = choice.target ? 'Send to ' + choice.target.name : 'The current Manager is not listed.';
    view.layer.dataset.pending = String(r.pills.some(p => p.phase === 'waiting' || p.phase === 'sending'));
  }
  function showPicker(r, made) {
    closeHelp();
    view.picker?.remove();
    const sheet = el('div', 'opc-note-picker'), list = el('div', 'opc-note-picker-list'), actions = el('div', 'opc-note-picker-actions');
    const ticks = made.map(p => {
      const row = el('label', 'opc-note-block'), tick = el('input'), body = el('div', 'opc-note-block-text opc-note-md');
      tick.type = 'checkbox'; tick.checked = p.meta?.kind === 'words';
      engine().drawBlock(body, p.meta?.summary || 'Your words');
      const column = el('div', 'opc-reply-block'); column.append(body);
      if (p.text) column.append(el('p', 'opc-reply-block-draft', '✎ ' + p.text));
      row.append(tick, column); list.append(row); return tick;
    });
    const ok = el('button', 'opc-note-button opc-note-picker-ok', 'OK'), cancel = el('button', 'opc-note-button opc-note-picker-cancel', 'Cancel');
    ok.type = cancel.type = 'button';
    ok.title = 'Make a pill for each checked block. Open a draft to read and edit it before Send. Unchecked blocks stay recoverable; meanwhile words stay on their own pill.';
    cancel.title = 'Close these choices; your instruction stays and every block and meanwhile pill stays recoverable. Nothing is sent.';
    sheet.addEventListener('pointerdown', keep);
    const count = () => { const n = ticks.filter(t => t.checked).length; ok.textContent = 'OK · ' + n + ' of ' + made.length; ok.disabled = !n; };
    for (const tick of ticks) tick.addEventListener('change', count);
    count();
    const finish = () => { closeHelp(); sheet.remove(); if (view) { view.picker = null; view.box.focus(); paint(); } };
    ok.addEventListener('click', () => {
      let first = null;
      if (view) view.picking = true;
      try {
        made.forEach((p, i) => { composer().annotate(p.id, { ticked: ticks[i].checked, chosen: true }); if (ticks[i].checked && !first) first = p; });
        if (first) composer().tapPill(first.id);
      } finally { if (view) view.picking = false; }
      finish();
    });
    cancel.addEventListener('click', () => { const p = instruction(r.box); if (p) composer().tapPill(p.id); finish(); });
    sheet.setAttribute('role', 'dialog'); sheet.setAttribute('aria-label', 'Claude’s blocks');
    if (config.sheet) actions.append(helpButton());
    actions.append(cancel, ok); sheet.append(el('p', 'opc-note-picker-head', 'What are you replying to? Check one or more.'), list, actions);
    view.picker = sheet; view.work.append(sheet);
  }
  // @beacon[
  //   id=opc-pane@opcReply.open,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Open the shared Reply view over core instruction block and meanwhile-word pills with four RA&B choice buttons paired beside four .opc-reply-rab-send → Send buttons, viewport-clamped RA&B/RA&S popup menus, and phone strip .opc-reply-tick-words hiding. Resolves user-role speaker identity strictly from recorded message sender/senderLabel (only explicit sender === 'app:oc-manager-app' opens as 'my message'; absent or unrecorded sender fails closed to 'not recorded', never inferred as Dan). Keep source provenance older/current Manager choice contextual phone help accessible menus read marks and the existing picker/keyboard focus. Surface paint runs after the shared binding; no extra text owner. Closing preserves work and cleans view listeners; manual Refine keeps Cancel and billed work.,
  // ]
  function open({ star, archived, who = 'assistant', speaker = '', sender, senderLabel = '', time = null, title = '', text = '', excerpt = '', tool = '' } = {}) {
    if (typeof star?.key !== 'string' || !star.key.startsWith('item:') || !document.body || !globalThis.opcNoteEditor?.engine) return false;
    if (view) close();
    const resolved = resolveTurnSpeaker(who, speaker, sender, senderLabel);
    const c = composer(), key = star.key, box = boxOf(key), old = state().boxes[box]?.meta;
    c.openBox(box, 'reply', null, 'Reply', old || { key, ref: star.ref || null,
      turn: { who: resolved.who, speaker: resolved.speaker, ...(resolved.sender ? { sender: resolved.sender } : {}), time, title, session: key.slice(5, key.lastIndexOf('@')), excerpt: String(text || excerpt).replace(/\s+/g, ' ').trim().slice(0, EXCERPT), ...(tool ? { tool } : {}), ...(archived ? { archived: true } : {}) } });
    if (old && (archived !== undefined || text) && !!old.turn.archived !== !!archived)
      c.boxMeta(box, {turn: {...old.turn, archived: !!archived}});
    if (text) texts.set(key, text);
    const r = descriptor(key); register(r);
    if (!subscribed) { subscribed = true; c.subscribe(() => { for (const fn of listeners) fn(); }); }
    const layer = el('div', 'opc-note-editor opc-reply'), panel = el('div', 'opc-note-panel'), work = config.sheet ? panel : el('div', 'opc-note-work');
    layer.dataset.layout = config.sheet ? 'sheet' : 'panel'; layer.dataset.message = 'true'; panel.dataset.message = 'small';
    layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', 'Reply');
    const button = (text, cls) => { const b = el('button', 'opc-note-button ' + cls, text); b.type = 'button'; b.addEventListener('pointerdown', keep); return b; };
    const top = el('div', 'opc-note-top'), shut = button('✕', 'opc-reply-close'), remove = button('Delete pill', 'opc-reply-delete'), help = config.sheet ? helpButton() : null;
    shut.title = 'Close Reply, keeping its words and any work already running.';
    top.append(el('h2', 'opc-note-title', '↩ Replying to ' + turnName(r))); if (help) top.append(help); top.append(remove, shut);
    const destination = el('div', 'opc-reply-destination'), destinationSwitch = button('', 'opc-reply-destination-switch'), destinationName = el('strong', 'opc-reply-destination-name');
    destinationSwitch.setAttribute('role', 'switch'); destinationSwitch.setAttribute('aria-label', 'Target older Manager');
    destination.append(el('div', 'opc-reply-destination-text', 'This is an older Manager session. Do you still want to target it?'), destinationSwitch, destinationName);
    const boxElement = el('textarea', 'opc-note-text'); boxElement.spellcheck = true; boxElement.setAttribute('autocapitalize', 'sentences'); boxElement.setAttribute('aria-label', 'Your words');
    const message = engine().messageView({ key, ref: r.ref, text: texts.get(key), excerpt: r.turn.excerpt, box: boxElement, sheet: config.sheet, onText: text => texts.set(key, text) });
    const strip = el('div', 'dr-row opc-reply-pills'), card = el('div', 'opc-reply-card'), cardHead = el('div','opc-reply-card-head'), summary = el('div', 'opc-reply-summary opc-note-md');
    strip.addEventListener('pointerdown', keep);
    const tickRow = el('label', 'opc-reply-tick'), tick = el('input'); tick.type = 'checkbox'; tickRow.append(tick, el('span', 'opc-reply-tick-words', ' goes with Send')); tickRow.addEventListener('pointerdown', keep); cardHead.append(tickRow);card.append(cardHead);
    (config.sheet ? message.lead : card).append(summary);
    const entry = engine().textEntry(boxElement, config.sheet), actions = el('div', 'opc-note-actions'), tools = el('span', 'opc-note-tools'), end = el('span', 'opc-note-end');
    const controls = opcComposerView.controls(document, { finishSend: true, finishLabel: 'Continue Reply' });
    const refine = button('Refine', 'opc-note-refine'), after = button('After ---', 'opc-note-after'), undo = button('Undo', 'opc-note-undo');
    const chain = button('RA&B', 'opc-note-ras'), full = button('✍️ Full', 'opc-note-write-full opc-reply-full'), go = button('✍️ Short', 'opc-note-save');
    const menu = el('span', 'opc-note-ras-menu'), slot = el('span','opc-note-ras-slot'), rabRows = []; menu.hidden = true;
    const setMenu = show => {
      menu.hidden = !show; chain.setAttribute('aria-expanded', String(!!show)); menu.style.transform = '';
      menu.style.maxHeight = show && shown(box)?.role === 'instruction'
        ? Math.max(0, chain.getBoundingClientRect().top - panel.getBoundingClientRect().top - 14) + 'px' : '';
      if (show) {
        const rect = menu.getBoundingClientRect(), left = globalThis.visualViewport?.offsetLeft || 0, width = globalThis.visualViewport?.width || globalThis.innerWidth;
        const shift = Math.max(left + 8 - rect.left, Math.min(0, left + width - 8 - rect.right));
        if (shift) menu.style.transform = 'translateX(' + shift + 'px)';
      }
    };
    const rasRefine = button('Refine, then Send', 'opc-note-ras-refine'), rasBreak = button('After ---, then Send', 'opc-note-ras-break');
    for (const [passage, label] of [['whole', 'Refine'], ['break', 'After ---']]) for (const mode of ['short', 'full']) {
      const row = el('div','opc-reply-rab-row');
      for (const through of [false, true]) {
        const item = button(through ? '→ Send' : label + ' → ' + (mode === 'short' ? 'Short' : 'Full') + ' blocks', (through ? 'opc-reply-rab-send' : 'opc-note-ras-choice') + ' opc-reply-rab-' + passage + '-' + mode + (through ? '-send' : ''));
        item.addEventListener('click', () => { setMenu(false); void refineAndBlocks(r, passage, mode, through, preparedInstruction(r)); });
        row.append(item);
      }
      menu.append(row);rabRows.push(row);
    }
    menu.append(rasRefine, rasBreak);
    slot.append(menu,chain);tools.append(controls.node, refine, after, undo); end.append(slot, full, go); actions.append(tools, end);
    const status = el('div', 'opc-note-status'), workStatus = el('div', 'opc-structure-text'), cancel = button('✕ Cancel send', 'opc-structure-cancel'), restore = button('Restore deleted pill', 'dr-restore');
    restore.title = 'Restore only the last deleted pill from the one bin slot.';
    status.setAttribute('role', 'status'); workStatus.setAttribute('role', 'status');
    const structureBar = el('div','opc-structure-bar');structureBar.append(workStatus,cancel);
    const owner = el('div'), takeBack = button('Take the pills back', 'opc-composer-take-back');
    if (config.sheet) { const band=el('div','opc-reply-strip');band.append(strip,card);panel.append(top, destination, band, message.node, entry.node, structureBar, restore, owner, takeBack, status, actions); }
    else { work.append(top, destination, strip, card, entry.node, structureBar, restore, owner, takeBack, status, actions); panel.append(message.node, work); }
    layer.append(panel);
    view = { key, layer, panel, work, strip, box: boxElement, entry, message, status, structureBar, card, summary, tickRow, tick, go, full, chain, refine, after, undo, remove, restore, shut, mic: controls.microphone,
      undoFaces: new Set(), undoEvent: null, readPills: new Set(), destination, destinationSwitch, destinationName, menu, rabRows, rasRefine, rasBreak };
    const binding = opcComposerView.mount({ composer: c, box, textarea: boxElement, strip, ...controls, undoButton: undo, restoreButton: restore,
      cancelSend: cancel, ownerStatus: owner, takeBack, status: workStatus, notice: (text, error) => said(r, text, error),
      statusText:(s,p,waiting)=>{
        const kept=p?.phase==='failed' ? p : (s.order[box] || []).map(id=>s.pills[id]).find(p=>p.phase==='failed');
        return kept && !waiting ? c.status(kept.id)+' · Kept in the '+kept.color+' pill.' : p ? c.status(p.id) : '';
      },
      onFinish: send => c.finish({ send, write: shown(box)?.role === 'instruction' }) });
    view.binding = binding;
    view.more = strip.querySelector('.dr-add');
    view.stopPaint = c.subscribe(paint);
    shut.addEventListener('click', () => close());
    remove.addEventListener('click', () => c.dispatch({ type: 'delete', pill: state().shown[box], confirmed: true }));
    destinationSwitch.addEventListener('click', () => c.boxMeta(box, { destination: { toCurrent: !choiceOf(r).toCurrent } }));
    tick.addEventListener('change', () => c.annotate(state().shown[box], { ticked: tick.checked }));
    const doRefine = mode => { const p = shown(box); if (!p) return; if (p.work[0]?.kind === 'refine') return c.cancelRefine(p.id); return c.refine(p.id, scope(mode)); };
    refine.addEventListener('click', () => doRefine('whole')); after.addEventListener('click', () => doRefine('break'));
    full.addEventListener('click', () => writeBlocks(r, 'full')); go.addEventListener('click', () => goReply(r));
    chain.addEventListener('click', () => {
      const p = shown(box), source = instruction(box);
      if (p?.work[0]?.kind === 'refine') c.cancelRefine(p.id);
      else if (source?.phase === 'waiting') c.cancelSend(source.id);
      else { setMenu(menu.hidden); paint(); }
    });
    rasRefine.addEventListener('click', () => { setMenu(false); send(r, true); }); rasBreak.addEventListener('click', () => { setMenu(false); send(r, true, 'break'); });
    view.onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); if (view.help) closeHelp(); else if (!menu.hidden) { setMenu(false); paint(); } else if (view.picker) view.picker.querySelector('.opc-note-picker-cancel').click(); else close(); }
      else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); event.stopPropagation(); go.click(); }
      else if (engine().refineKey(event)) { event.preventDefault(); event.stopPropagation(); refine.click(); }
    };
    window.addEventListener('keydown', view.onKey, true);
    view.onPress = event => { if (!menu.hidden && !slot.contains(event.target)) { setMenu(false); paint(); } };
    layer.addEventListener('pointerdown', view.onPress);
    boxElement.addEventListener('pointerdown', view.onPress);
    boxElement.addEventListener('input', closeHelp);
    document.body.classList.add('opc-note-open'); document.body.append(layer); paint();
    try { boxElement.focus({ preventScroll: true }); } catch (_) {}
    return true;
  }
  function close(closeCore = true) {
    const current = view; if (!current) return false;
    view = null;
    if (closeCore && state().stack.includes(boxOf(current.key))) composer().closeBox(boxOf(current.key));
    current.stopPaint(); current.binding.destroy(); current.message.abort(); current.entry.abort();
    current.layer.removeEventListener('pointerdown', current.onPress); current.box.removeEventListener('pointerdown', current.onPress);
    window.removeEventListener('keydown', current.onKey, true); current.layer.remove();
    if (!document.querySelector('.opc-note-editor')) { document.body.classList.remove('opc-note-open'); if (!config.sheet) config.host?.focus?.(); }
    return true;
  }
  function waiting(key) {
    if (!globalThis.opcComposer) return false;
    return pills(boxOf(key)).some(p => p.text.trim() || p.work.length || p.role === 'block');
  }
  if (globalThis.addEventListener && globalThis.opcNoteEditor?.engine) {
    wireLift();
    globalThis.opcRefineCore.watchThinkingWarning(paint);
  }
  // The catalog may settle after this page's first paint: repaint an open Reply then (before that,
  // the live getters answer their empty shapes and paint guards THINK_LEVELS === []).
  try { globalThis.opcModelDescriptors?.subscribe?.(() => { if (view) paint(); }); } catch (_) {}
  globalThis.opcReply = Object.freeze({
    open, close, isOpen: () => !!view, refreshDestination: paint,
    shortcut(kind) { if (view) (kind === 'refine' ? view.refine : view.go).click(); },
    configure({ sheet, setup, host } = {}) { if (typeof sheet === 'boolean') config.sheet = sheet; if (setup) config.setup = setup; if (host) config.host = host; },
    // Main-strip Reply chips are LATER. The turn's gold Reply marker is the entry point.
    waiting,
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    reply: descriptor, keys: () => Object.values(state().boxes).filter(b => b.kind === 'reply' && waiting(b.meta.key)).map(b => b.meta.key),
    request: () => lastRequest, writeRequest: () => lastWrite, blocksRequest, structureRequest: () => lastStructureRequest,
    writing: key => pills(boxOf(key)).some(p => p.work.some(j => j.kind === 'write')),
    text: () => view?.box.value ?? null, section, writerBlocks,
  });
})();
