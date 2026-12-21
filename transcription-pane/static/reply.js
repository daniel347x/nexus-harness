/* Reply is a shared One-Pass Two-Box view and adapter set on the page composer.
 * One uncropped speaking-box pill holds Dan's exact words; chunk Refine and Structure run
 * unchanged, then the Block Planner returns a compact JSON plan so pills assemble byte-exact
 * from the snapshot. No Reply store, no multi-pill split, no R/A/B, no Short/Full, no picker. */
(() => {
  'use strict';
  const EXCERPT = 160;
  const config = { sheet: false, setup: 'the editor’s ⚙ Refine settings (desktop)', host: null };
  const texts = new Map(), listeners = new Set();
  let view = null, subscribed = false, lastRequest = null, lastPlanRequest = null, lastStructureRequest = null;
  const engine = () => globalThis.opcNoteEditor.engine;
  const composer = () => globalThis.opcComposer.get();
  const boxOf = key => 'reply:' + key;
  const state = () => composer().state();
  const pills = box => (state().order[box] || []).map(id => state().pills[id]).filter(Boolean);
  const shown = box => state().pills[state().shown[box]] || null;
  async function catalogReady() { try { await globalThis.opcModelDescriptors?.ready?.(); } catch (_) {} }
  const clock = seconds => Number.isFinite(seconds) && seconds > 0
    ? new Date(seconds * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
    : (typeof seconds === 'string' && !isNaN(Date.parse(seconds))
      ? new Date(seconds).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '');
  const toolOf = t => typeof t.tool === 'string' ? t.tool : '';
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };

  function descriptor(key) {
    const box = boxOf(key), meta = state().boxes[box]?.meta;
    if (!meta) return null;
    return {
      key, box, ref: meta.ref, turn: meta.turn, destination: meta.destination,
      get pill() { return shown(box); },
      get plan() { return shown(box)?.meta?.plan || null; },
      get selectedById() { return shown(box)?.meta?.selectedById || {}; },
      get activeBlockId() { return shown(box)?.meta?.activeBlockId || null; },
    };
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
    if (view?.key === r.key) { view.twoBox.status.textContent = text; view.twoBox.status.dataset.error = String(!!error); }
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
    if (wholeConversation && (!data || data.unavailable)) {
      throw new Error('the whole source conversation could not be read' + (why || data?.unavailable ? ': ' + (why || data.unavailable) : ''));
    }
    const part = data?.availability === 'oversize' ? ' · only part of this turn could be read: it is over the reader’s limit'
      : data?.completeness?.status === 'partial' ? ' · only part of this turn could be read: ' + (data.completeness.reason || 'the reader could not prove both ends')
        : data?.completeness === 'preview' ? ' · only a preview of this turn could be read' : '';
    return {
      history: data?.history || '',
      historyBoundaries: data?.historyBoundaries,
      after: data?.after || '',
      item: data?.item || texts.get(r.key) || '',
      why,
      kind: r.turn.who === 'call' || data?.kind === 'call' ? 'call' : r.turn.who === 'user' ? 'user' : 'assistant',
      said: engine().contextSaid(context, data) + (why ? ' · ' + why : '') + part,
    };
  }

  const quoted = text => String(text).trim().split('\n').map(line => line.trim() ? '> ' + line : '>').join('\n');

  // @beacon[
  //   id=opc-pane@replySection,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=One Reply section with earlier-turn provenance and quoted summary, attributing user-role turns from recorded message sender (only app:oc-manager-app is 'my message'). Words-only blocks send only Dan's text. Called deterministically by opcBlockPlanner.buildReplySubmission at Send time.,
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
  //   comment=Register Reply's one-pass backgroundStructure + autoPlan composer ports (refine, structure, plan, send). Chunk Refine and Structure share the exact parts.system + REPLY_EMOJI_GRANT cached prefix; Block Planner runs through opcBlockPlanner.buildRequest/assemble with 1h caching and <previous-plan> reuse; Send delivers frozen submittedPayload via buildReplySubmission with retained sendId and replySegments.,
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
      else E.notify('Reply · ' + turnName(r) + ': ' + text, { error });
    };
    const ports = {
      backgroundStructure: true,
      autoPlan: true,
      capture: () => choiceOf(r),
      async refine(context) {
        const core = globalThis.opcRefineCore, settings = E.refineSettings(), region = context.job.region;
        if (settings.provider !== 'anthropic' && !settings.apiKey) throw new Error('Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '.');
        if (!region.transcription.trim()) throw new Error('The selection is empty; your text is unchanged.');
        const what = region.usingSelection ? 'the selection' : 'the whole text';
        said(r, 'Refining ' + what + '… reading its conversation');
        const turn = await readTurn(r, settings, context.signal);
        said(r, 'Refining ' + what + '… ' + turn.said);
        const block = core.replyContext({ turn: turn.item, after: turn.after, call: turn.kind === 'call' });
        const doubt = context.job.kind === 'chunk' ? core.doubtedWords(region.transcription, context.doubted) : '';
        const parts = E.refineParts();
        const request = core.buildRequest({
          transcription: region.transcription,
          parts: { ...parts, system: parts.system + '\n\n' + REPLY_EMOJI_GRANT },
          history: turn.history,
          historyBoundaries: turn.historyBoundaries,
          draftBefore: region.usingSelection ? context.text.slice(0, region.start) : '',
          draftAfter: region.usingSelection ? context.text.slice(region.end) : '',
          between: [...block.between, ...(doubt ? [{ text: doubt }] : [])],
        });
        lastRequest = request;
        const result = await core.callWithRetry({
          provider: settings.provider, model: settings.model, apiKey: settings.apiKey,
          thinking: settings.thinking, outputTokens: settings.outputTokens,
          system: request.system, user: request.user, anthropicUser: request.anthropicUser,
          routerCache: true, signal: context.signal,
        });
        const paid = E.spent(result);
        afterJob(context, p => {
          if (!p) return;
          if (p.note) said(r, p.note, /failed:/i.test(p.note));
          else said(r, 'Refined ' + what + ' ' + (turn.said.startsWith('(') ? turn.said : '(' + turn.said + ')') + paid + '.');
        });
        return core.unmarkDoubted(String(result.text).replace(/\s+$/, ''), doubt, region.transcription);
      },
      async structure(context) {
        const core = globalThis.opcRefineCore, settings = E.refineSettings();
        if (settings.provider !== 'anthropic' && !settings.apiKey) throw new Error('no Refine key on this device');
        const turn = await readTurn(r, settings, context.signal);
        const between = core.replyContext({ turn: turn.item, after: turn.after, call: turn.kind === 'call' }).between.slice(0, -1);
        const parts = E.refineParts();
        // Match Reply's refine system prompt (+ REPLY_EMOJI_GRANT) so both share one cached prefix.
        const request = opcStructure.request({
          core,
          parts: { ...parts, system: parts.system + '\n\n' + REPLY_EMOJI_GRANT },
          history: turn.history,
          historyBoundaries: turn.historyBoundaries || [],
          draft: context.text,
          between,
        });
        lastStructureRequest = request;
        const result = await core.callWithRetry({
          provider: settings.provider, model: settings.model, apiKey: settings.apiKey,
          thinking: settings.thinking, outputTokens: settings.outputTokens,
          system: request.system, user: request.user, anthropicUser: request.anthropicUser,
          routerCache: true, signal: context.signal,
        });
        E.spent(result);
        const ops = opcStructure.parseOps(result.text);
        if (!ops) throw new Error('The structure pass returned no usable operations; words stay.');
        return ops;
      },
      async plan(context) {
        const core = globalThis.opcRefineCore, planner = globalThis.opcBlockPlanner, settings = E.refineSettings();
        if (settings.provider !== 'anthropic' && !settings.apiKey) throw new Error('Refine isn’t set up on this device yet: enter your Refine key in ' + config.setup + '.');
        const choice = context.to || choiceOf(r), started = Date.now();
        const snapshotText = typeof context.job.base === 'string' ? context.job.base : context.text;
        said(r, 'Planning topic pills… reading the turn’s conversation');
        const turn = await readTurn(r, settings, context.signal, choice.toCurrent);
        if (!turn.item.trim()) throw new Error('the turn could not be read' + (turn.why ? ': ' + turn.why : ''));
        const prevPlan = context.plan?.invalidateReuse ? null : (context.plan || null);
        const request = planner.buildRequest({
          core,
          surface: 'reply',
          turn,
          draft: snapshotText,
          prevPlan,
          wholeConversation: choice.toCurrent,
        });
        lastPlanRequest = request;
        said(r, 'Planning topic pills… ' + (turn.kind === 'call' && !choice.toCurrent ? E.callSaid(turn) : turn.said));
        const reply = await core.callWithRetry({
          provider: settings.provider, model: settings.model, apiKey: settings.apiKey,
          thinking: settings.thinking, outputTokens: settings.outputTokens,
          system: request.system, user: request.user, anthropicUser: request.anthropicUser,
          responseKind: 'writer', routerCache: true, signal: context.signal,
        });
        const paid = E.spent(reply);
        const assembled = planner.assemble(snapshotText, reply.text, prevPlan, {
          surface: 'reply',
          isCall: turn.kind === 'call',
        });
        if (!assembled.ok) throw new Error('The block planner answered with no usable plan (' + assembled.reason + '); your words stay.');
        afterJob(context, p => {
          if (p?.note) return report(p.note, /failed/i.test(p.note));
          const seconds = Math.max(1, Math.round((Date.now() - started) / 1000));
          const count = assembled.plan.blocks.length;
          const kept = assembled.plan.keptCount ? ' (' + assembled.plan.keptCount + ' kept)' : '';
          report('Planned ' + count + (count === 1 ? ' pill' : ' pills') + ' in ' + seconds + ' s' + kept + paid + '.');
        });
        return { plan: assembled.plan };
      },
      async send(context) {
        if (!context.to?.target) throw new Error(context.to?.toCurrent ? 'The current Manager is not listed; your words stay.' : 'Choose a Manager first; your words stay.');
        const to = await readyTarget(context.to);
        if (!to) throw new Error('The Manager’s target could not be read; your words stay.');
        const sub = context.submittedPayload || { plan: context.plan, selectedById: context.selectedById || {} };
        const formatted = globalThis.opcBlockPlanner.buildReplySubmission({
          plan: sub.plan,
          selectedById: sub.selectedById,
          replyDescriptor: descriptor(r.key) || r,
          target: context.to.target,
          formatSection: section,
        });
        if (!formatted.count) throw new Error('No pills selected to send; hold a pill to include it, then try again.');
        return config.host.deliver({ ...context, to, text: formatted.text, replySegments: formatted.replySegments });
      },
    };
    for (const kind of ['refine', 'structure', 'plan', 'send']) {
      const run = ports[kind];
      ports[kind] = async context => {
        const release = E.holdAwake();
        try {
          if (kind !== 'send') {
            await catalogReady();
            if (context.signal.aborted) throw Object.assign(new Error('cancelled'), { userCanceled: true });
          }
          return await run(context);
        } catch (error) {
          if (!context.signal.aborted && !error.userCanceled) {
            afterJob(context, p => { if (p?.note) report(p.note, true); });
          }
          throw error;
        } finally { release(); }
      };
    }
    c.register(r.box, ports);
  }

  // @beacon[
  //   id=opc-pane@replySend,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Reply Send flushes recording and dispatches one Send on the speaking-box pill: clean boxes deliver selected pills immediately with zero LLM calls, dirty boxes run one final structure+plan pass first, and failed Sends retry the frozen submittedPayload under the same retained sendId.,
  // ]
  function send(r) {
    const c = composer(), p = shown(r.box);
    if (!p) return;
    if (state().stack.at(-1) === r.box && state().recorder.mode !== 'off') c.finish({ send: false });
    if (p.phase === 'failed' && p.sendId && p.meta?.submittedPayload) return c.send(p.id);
    const out = c.send(p.id, { to: choiceOf(r) });
    if (out.refused) said(r, out.refused, true);
    return out;
  }

  function keep(event) { if (!config.sheet || engine().keyboardUp(view?.twoBox?.textarea)) event.preventDefault(); }
  function wireLift() {
    engine().liftTaps(event => {
      const on = view && config.sheet && engine().keyboardUp(view.twoBox.textarea) && view.twoBox.layer.contains(event.target);
      const control = on ? event.target.closest?.('a, button, label, .opc-reply-help-sheet') : null;
      return control && control.tagName !== 'A' && !control.closest?.('.opc-dictation-controls')
        && !control.classList.contains('opc-note-kbd') && !control.classList.contains('opc-plan-pill') ? control : null;
    });
  }

  function closeHelp() { if (view?.help) { view.help.remove(); view.help = null; } }
  // @beacon[
  //   id=opc-pane@replyHelp,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Phone help sheet for One-Pass Reply: explains the uncropped speaking box, automatic structure + block planning, tap-to-view vs press-and-hold toggle on topic pills, and the two controls (Record and refine, Send).,
  // ]
  function showHelp() {
    if (!view || !config.sheet) return;
    if (view.help) return closeHelp();
    const sheet = el('div', 'opc-reply-help-sheet'), list = el('dl', 'opc-reply-help-list');
    list.append(
      el('dt', '', '🎙 Record and refine'),
      el('dd', '', 'Dictate in chunks (ElevenLabs Scribe). Each chunk refines as you go; when idle, headings and topic pills update automatically without re-refining your words.'),
      el('dt', '', 'Topic pills'),
      el('dd', '', 'Selected by default. Tap a pill to preview its quote summary and your exact words above the speaking box. Press and hold a pill to include or exclude it.'),
      el('dt', '', 'Send'),
      el('dd', '', 'Sends all included pills as one reply. If nothing changed since the last plan, Send goes immediately; otherwise it runs one quick final pass first.'),
    );
    if (view.message?.grow) list.append(el('dt', '', '⤢ / ⤡'), el('dd', '', view.message.grow.title));
    sheet.setAttribute('role', 'note');
    sheet.append(
      el('p', 'opc-reply-help-close', 'Tap to close'),
      el('h3', 'opc-reply-help-title', 'One-pass Reply'),
      el('p', 'opc-reply-help-lead', 'Speak or edit anywhere in the bottom box; it always holds all your words. Any unplaced line lands in a final visible pill so nothing is lost.'),
      list,
      el('p', '', 'Failed or uncertain Send keeps its words, destination and saved id; Send again reuses that id. Nothing restarts automatically after reload.'),
    );
    sheet.addEventListener('pointerdown', keep);
    sheet.addEventListener('click', closeHelp);
    view.help = sheet;
    view.twoBox.panel.append(sheet);
  }

  function helpButton() {
    const button = el('button', 'opc-note-button opc-reply-help', '?');
    button.type = 'button';
    button.setAttribute('aria-label', 'What each button does here');
    button.addEventListener('pointerdown', keep);
    button.addEventListener('click', showHelp);
    return button;
  }

  // @beacon[
  //   id=opc-pane@replyPaint,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Paints Reply-specific destination switch, status line, and pending attribute on top of opcBlockPlanner.mountTwoBox.,
  // ]
  function paint() {
    if (!view) return;
    const r = descriptor(view.key);
    if (!r || !state().stack.includes(r.box)) { close(false); return; }
    const choice = choiceOf(r);
    view.destination.hidden = !choice.verdict && !choice.toCurrent;
    view.destinationSwitch.textContent = 'Target older Manager: ' + (choice.toCurrent ? 'off' : 'on');
    view.destinationSwitch.setAttribute('aria-checked', String(!choice.toCurrent));
    view.destinationName.textContent = choice.target ? 'Send to ' + choice.target.name : 'The current Manager is not listed.';
    const p = shown(r.box);
    if (p?.note && !p.work.length) {
      view.twoBox.status.textContent = p.note;
      view.twoBox.status.dataset.error = String(/failed|not sent|no pills/i.test(p.note));
    }
    view.twoBox.layer.dataset.pending = String(pills(r.box).some(x => x.phase === 'waiting' || x.phase === 'sending'));
  }

  // @beacon[
  //   id=opc-pane@opcReply.open,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Opens the shared One-Pass Two-Box Reply view (opcBlockPlanner.mountTwoBox) over one speaking-box core pill on desktop and /m. Resolves user-role speaker strictly from recorded sender/senderLabel, preserves older-Manager switch with invalidatePlan, messageView with phone grow/keyboard/help, Alt+R and Ctrl/Cmd+Enter shortcuts, and retained-id delivery.,
  // ]
  function open({ star, archived, who = 'assistant', speaker = '', sender, senderLabel = '', time = null, title = '', text = '', excerpt = '', tool = '' } = {}) {
    if (typeof star?.key !== 'string' || !star.key.startsWith('item:') || !document.body || !globalThis.opcNoteEditor?.engine || !globalThis.opcBlockPlanner?.mountTwoBox) return false;
    if (view) close();
    const resolved = resolveTurnSpeaker(who, speaker, sender, senderLabel);
    const c = composer(), key = star.key, box = boxOf(key), old = state().boxes[box]?.meta;
    c.openBox(box, 'reply', null, 'Reply', old || {
      key,
      ref: star.ref || null,
      turn: {
        who: resolved.who,
        speaker: resolved.speaker,
        ...(resolved.sender ? { sender: resolved.sender } : {}),
        time,
        title,
        session: key.slice(5, key.lastIndexOf('@')),
        excerpt: String(text || excerpt).replace(/\s+/g, ' ').trim().slice(0, EXCERPT),
        ...(tool ? { tool } : {}),
        ...(archived ? { archived: true } : {}),
      },
    });
    if (old && (archived !== undefined || text) && !!old.turn.archived !== !!archived) {
      c.boxMeta(box, { turn: { ...old.turn, archived: !!archived } });
    }
    if (text) texts.set(key, text);
    const r = descriptor(key);
    register(r);
    if (!subscribed) { subscribed = true; c.subscribe(() => { for (const fn of listeners) fn(); }); }

    const destination = el('div', 'opc-reply-destination');
    const destinationSwitch = el('button', 'opc-note-button opc-reply-destination-switch');
    destinationSwitch.type = 'button';
    destinationSwitch.setAttribute('role', 'switch');
    destinationSwitch.setAttribute('aria-label', 'Target older Manager');
    destinationSwitch.addEventListener('pointerdown', keep);
    destinationSwitch.addEventListener('click', () => {
      c.boxMeta(box, { destination: { toCurrent: !choiceOf(r).toCurrent } });
      const p = shown(box);
      if (p) c.invalidatePlan(p.id);
    });
    const destinationName = el('strong', 'opc-reply-destination-name');
    destination.append(el('div', 'opc-reply-destination-text', 'This is an older Manager session. Do you still want to target it?'), destinationSwitch, destinationName);

    const help = config.sheet ? helpButton() : null;
    // messageView needs the textarea reference; mountTwoBox creates textarea inside, so we wire a lightweight proxy or attach after?
    // Even cleaner: create messageView with a getter or pass box after! Wait: messageView uses `box` only inside event handlers,
    // so let's pass a tiny boxHolder or create messageView with a forward ref! Actually let's check messageView: it reads `box` inside pointerdown/click/grow handlers, never synchronously at construction.
    let boxRef = null;
    const message = engine().messageView({
      key,
      ref: r.ref,
      text: texts.get(key),
      excerpt: r.turn.excerpt,
      get box() { return boxRef; },
      sheet: config.sheet,
      onText: t => texts.set(key, t),
    });

    const twoBox = globalThis.opcBlockPlanner.mountTwoBox({
      composer: c,
      boxId: box,
      surface: 'reply',
      sheet: config.sheet,
      engine: engine(),
      title: '↩ Replying to ' + turnName(r),
      placeholder: r.turn.who === 'call' ? 'Speak or type your reply about this tool call…' : 'Speak or type your reply…',
      deleteLabel: 'Delete reply',
      deleteClass: 'opc-reply-delete',
      closeClass: 'opc-reply-close',
      sendLabel: 'Send',
      finishLabel: 'Finish and send',
      showDelete: () => true,
      onDelete: () => {
        const p = shown(box);
        if (p) c.dispatch({ type: 'delete', pill: p.id, confirmed: true });
      },
      onClose: () => close(),
      onSend: () => send(r),
      messageView: message,
      topExtra: help ? [help] : [],
      abovePills: destination,
      onNotice: (t, err) => said(r, t, err),
      statusText: (s, p, waitingPill) => {
        const kept = p?.phase === 'failed' ? p : (s.order[box] || []).map(id => s.pills[id]).find(x => x.phase === 'failed');
        return kept && !waitingPill ? c.status(kept.id) : p ? c.status(p.id) : '';
      },
      onInput: closeHelp,
      onKey: event => {
        if (event.key === 'Escape' && view?.help) {
          event.preventDefault(); event.stopPropagation(); closeHelp(); return true;
        }
        return false;
      },
      onPaintExtra: () => { if (view) paint(); },
    });
    boxRef = twoBox.textarea;

    view = { key, box, twoBox, message, destination, destinationSwitch, destinationName, help: null };
    document.body.classList.add('opc-note-open');
    document.body.append(twoBox.layer);
    paint();
    try { twoBox.textarea.focus({ preventScroll: true }); } catch (_) {}
    return true;
  }

  function close(closeCore = true) {
    const current = view;
    if (!current) return false;
    view = null;
    closeHelp();
    if (closeCore && state().stack.includes(boxOf(current.key))) composer().closeBox(boxOf(current.key));
    current.twoBox.destroy();
    if (!document.querySelector('.opc-note-editor')) {
      document.body.classList.remove('opc-note-open');
      if (!config.sheet) config.host?.focus?.();
    }
    return true;
  }

  function waiting(key) {
    if (!globalThis.opcComposer) return false;
    return pills(boxOf(key)).some(p => p.text.trim() || p.work.length || (p.meta?.plan?.blocks?.length > 0));
  }

  if (globalThis.addEventListener && globalThis.opcNoteEditor?.engine) {
    wireLift();
    globalThis.opcRefineCore.watchThinkingWarning(() => { if (view) view.twoBox.paint(); });
  }
  try { globalThis.opcModelDescriptors?.subscribe?.(() => { if (view) view.twoBox.paint(); }); } catch (_) {}

  globalThis.opcReply = Object.freeze({
    open,
    close,
    isOpen: () => !!view,
    refreshDestination: () => { if (view) paint(); },
    shortcut(kind) {
      if (!view) return;
      if (kind === 'refine') {
        const c = composer(), p = shown(view.box);
        if (!p) return;
        if (['refine', 'chunk'].includes(p.work[0]?.kind)) c.cancelRefine(p.id);
        else c.refine(p.id, { selectionStart: view.twoBox.textarea.selectionStart, selectionEnd: view.twoBox.textarea.selectionEnd });
      } else if (!view.twoBox.go.disabled) {
        view.twoBox.go.click();
      }
    },
    configure({ sheet, setup, host } = {}) {
      if (typeof sheet === 'boolean') config.sheet = sheet;
      if (setup) config.setup = setup;
      if (host) config.host = host;
    },
    waiting,
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    reply: descriptor,
    keys: () => Object.values(state().boxes).filter(b => b.kind === 'reply' && waiting(b.meta.key)).map(b => b.meta.key),
    request: () => lastRequest,
    planRequest: () => lastPlanRequest,
    structureRequest: () => lastStructureRequest,
    planning: key => pills(boxOf(key)).some(p => p.work.some(j => j.kind === 'plan')),
    text: () => view?.twoBox?.textarea.value ?? null,
    section,
  });
})();
