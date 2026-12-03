/* A question's own host of the App's standard editor pieces. No Manager selection, target, Send or journal adapter
 * is called here. textEntry, settings, prompts, passage selection, provider calls and the phone recorder are shared
 * with the existing editors; the only different destination is the program's Boom bridge. */
(() => {
  'use strict';
  const buffers = new Map();
  let view = null, records = null, recorder = null, flow = null, structure = null;
  const engine = () => globalThis.opcNoteEditor.engine;
  const el = (tag, cls, text) => {
    const node = document.createElement(tag); if (cls) node.className = cls; if (text != null) node.textContent = text; return node;
  };
  const storage = () => { try { return globalThis.localStorage; } catch (_) { return null; } };
  const edits = () => records ||= globalThis.opcEditRecords.create({ prefix: 'pane_boom_question_v1:', storage });
  function buffer(handle) {
    if (buffers.has(handle)) return buffers.get(handle);
    const candidates = edits().automaticCandidates(edits().read({ key: handle }));
    const record = candidates[0] ? edits().restore(candidates[0], { consume: false })
      : edits().begin({ targetKind: 'note', key: handle, base: '', text: '' });
    const r = { handle, record, text: record.record.text, original: record.record.original, parked: record.record.parked,
      run: null, sending: false, submit: null, operation: null, status: '' };
    buffers.set(handle, r); return r;
  }
  function keep(r, patch = {}) {
    Object.assign(r, patch);
    r.record = edits().transition(r.record.record.id, { text: r.text, original: r.original, parked: r.parked });
    if (r.record.outcome === 'memoryOnly') say(r, 'These words are kept on this page only; browser storage is unavailable.', true);
  }
  function say(r, words, error = false) {
    r.status = words; r.error = error;
    if (view?.buffer === r) { view.status.textContent = words; view.status.dataset.error = String(error); }
  }
  function paint(r) {
    if (view?.buffer !== r) return;
    view.refine.textContent = r.run ? 'Cancel Refine' : 'Refine';
    view.after.disabled = !!r.run; view.send.disabled = r.sending || !!r.run;
    view.send.textContent = r.sending ? 'Sending…' : 'Send question';
    view.undo.hidden = r.original == null && r.parked == null;
    view.undo.textContent = r.parked != null ? 'Use Refine result' : 'Undo Refine';
    globalThis.opcRefineCore.thinkingWarning(engine().refineSettings().thinking, view.refine, view.after);
  }
  const sync = r => { if (view?.buffer === r && r.text !== view.box.value) keep(r, { text: view.box.value }); };

  // @beacon[
  //   id=opc-pane@refineBoomQuestion,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The existing Boom question Refine for manual passages and shared dictated regions, with one Scribe doubt block and marker cleanup. Structure mode uses this same program-context settings and provider call but returns edits to opcStructure rather than applying JSON as prose. Complete normal output still applies or parks through its existing edit owner; never Manager history.,
  // ]
  async function refine(r, mode = 'refine', region = null, doubted = null, signal = null) {
    if (r.run) { r.run.controller.abort(); return 'cancelled'; }
    sync(r);
    const core = globalThis.opcRefineCore, settings = engine().refineSettings();
    if (!settings.apiKey) { say(r, 'Enter your Refine key in the App’s Refine settings; the question is unchanged.', true); return 'refused'; }
    const box = view?.buffer === r ? view.box : null;
    const passage = core.passage(r.text, region?.start ?? box?.selectionStart ?? 0,
      region?.end ?? box?.selectionEnd ?? 0, mode === 'break');
    if (!passage.transcription.trim()) return 'refused';
    const controller = new AbortController(), run = { controller };
    if (signal) { if (signal.aborted) controller.abort(); else signal.addEventListener('abort', () => controller.abort(), { once: true }); }
    r.run = run; if (mode !== 'structure') keep(r, { original: passage.original }); paint(r);
    say(r, 'Reading this program’s context…');
    try {
      let context = null;
      try {
        context = await globalThis.opcContextService.create().readProgram(r.handle,
          { mode: settings.historyMode, budgetBytes: settings.budgetKb * 1024 }, { signal: controller.signal });
      } catch (error) { if (controller.signal.aborted) throw error; }
      const history = context?.text || '', said = history ? 'with this program’s standing account or card' : 'without program context (unavailable)';
      say(r, 'Refining the question ' + said + '…');
      const doubt = region && mode !== 'structure' ? core.doubtedWords(passage.transcription, doubted) : '';
      const request = mode === 'structure' ? opcStructure.request({ core, parts: engine().refineParts(), history,
        historyBoundaries: context?.historyBoundaries || [], draft: passage.original }) : core.buildRequest({ transcription: passage.transcription, parts: engine().refineParts(), history,
        historyBoundaries: context?.historyBoundaries || [],
        draftBefore: passage.usingSelection ? passage.original.slice(0, passage.start) : '',
        draftAfter: passage.usingSelection ? passage.original.slice(passage.end) : '',
        ...(doubt ? { between: [{ text: doubt }] } : {}) });
      r.request = request;
      const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey,
        thinking: settings.thinking, ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
        system: request.system, user: request.user, anthropicUser: request.anthropicUser, routerCache: true,
        cacheKey: 'boom:' + r.handle, signal: controller.signal });
      const paid = engine().spent(result);
      if (controller.signal.aborted) return 'cancelled';
      if (mode === 'structure') return result;
      sync(r);
      const cleaned = core.unmarkDoubted(String(result.text).trimEnd(), doubt, passage.transcription);
      const next = passage.original.slice(0, passage.start) + cleaned + passage.original.slice(passage.end);
      const applied = r.text === passage.original;
      keep(r, applied ? { text: next, parked: null } : { parked: next });
      if (applied && view?.buffer === r) {
        if (region) opcDictationFlow.keepCaret(view.box, passage.original, next, passage.start, passage.end);
        else { view.box.value = next; const end = passage.start + cleaned.length; view.box.setSelectionRange(end, end); }
      }
      if (applied && (region || passage.usingSelection || passage.sinceBreak)) structure?.landed(r.handle);
      say(r, (applied ? 'Refined ' : 'Refine result is waiting; your later edits are kept. ') + said + paid);
      return applied ? 'applied' : 'parked';
    } catch (error) {
      say(r, controller.signal.aborted ? 'Refine cancelled; your words are kept.' : 'Refine failed: ' + error.message + '. Your words are kept.', true);
      return controller.signal.aborted ? 'cancelled' : 'failed';
    } finally { if (r.run === run) r.run = null; paint(r); }
  }

  // @beacon[
  //   id=opc-pane@submitBoomQuestion,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Submit the existing question and cast to its program callback after the shared recorder has drained and structured its chunks. Recorder completion calls the same submission without waiting on itself. Stable question-and-cast operation ids receipt handling unchanged-text clearing and failed-word retention keep their existing owners; never the Manager's Send.,
  // ]
  async function send(r, drained = false) {
    if (!drained && flow) return flow.before(() => send(r, true));
    sync(r);
    if (r.sending) return;
    if (r.run) { say(r, 'Refine is still running; send the question once it has finished.'); return; }
    r.sending = true; paint(r);
    try {
      if (!r.text.trim()) { say(r, 'Dictate or type a question first.'); return; }
      const submitted = r.text;
      const cast = view?.buffer === r ? { answer: view.answerSelect?.value || '', research: view.gatherSelect?.value || '' }
        : { answer: '', research: '' };
      r.operation = r.operation?.text === submitted && r.operation.answer === cast.answer && r.operation.research === cast.research
        ? r.operation : { id: crypto.randomUUID(), text: submitted, answer: cast.answer, research: cast.research };
      say(r, 'Sending this question directly to ' + r.handle + '…');
      await r.submit(submitted, r.operation.id, { answerAgent: r.operation.answer, researchAgent: r.operation.research });
      sync(r);
      if (r.text === submitted) {
        keep(r, { text: '', original: null, parked: null });
        if (view?.buffer === r) view.box.value = '';
      }
      r.operation = null; say(r, 'The question boom is running. Its answer will appear in the program’s list.');
      if (view?.buffer === r) close();
    } catch (error) { say(r, 'The question was not confirmed: ' + error.message + '. Your words are kept; retry uses the same request.', true); }
    finally { r.sending = false; paint(r); }
  }

  // This recorder is another instance of dictation.js, not another microphone implementation. Its captured draft id
  // is a program handle, so chunks finishing after Close still land in that program's own buffer.
  // @beacon[
  //   id=opc-pane@boomQuestionMicrophone,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mount the one shared dictation adapter on the existing program question buffer on both desktop and phone. Ordinary question Refine handles every exact chunk and Scribe doubt; the existing structure engine runs idle and final passes from program-only context. Finish-and-send reaches only the existing Boom submit callback. All recorders share the module playback handoff.,
  // ]
  function microphone() {
    if (flow) return flow;
    structure = globalThis.opcStructure?.lane({
      active: () => view?.buffer.handle, text: id => { const r = buffers.get(id); if (r) sync(r); return r?.text ?? null; },
      busy: id => !!buffers.get(id)?.run || !!buffers.get(id)?.sending || flow?.busy(id),
      write: (id, text, map) => {
        const r = buffers.get(id); if (!r) return;
        const box = view?.buffer === r ? view.box : null, a = box?.selectionStart, b = box?.selectionEnd, top = box?.scrollTop;
        keep(r, { text });
        if (box) { box.value = text; box.setSelectionRange(map ? map(a) : text.length, map ? map(b) : text.length); box.scrollTop = top; }
      },
      request: (id, text, signal) => refine(buffers.get(id), 'structure', { value: text, start: 0, end: text.length }, null, signal),
      say: (text, error) => { if (view) say(view.buffer, text, error); },
    });
    flow = opcDictationFlow.create({
      id: () => view?.buffer.handle, text: id => { const r = buffers.get(id); if (r) sync(r); return r?.text ?? null; },
      box: id => view?.buffer.handle === id ? view.box : null,
      write: (id, text) => { const r = buffers.get(id); if (!r) return; keep(r, { text }); if (view?.buffer === r) view.box.value = text; },
      busy: id => !!buffers.get(id)?.run || !!buffers.get(id)?.sending,
      refine: (id, region, doubted) => { const r = buffers.get(id); return r ? refine(r, 'refine', region, doubted) : 'gone'; },
      structure, finish: id => { const r = buffers.get(id); return r ? send(r, true) : undefined; },
      notice: (words, error) => { if (view) say(view.buffer, words, error); },
      awake: () => engine().holdAwake(),
    });
    recorder = flow.recorder;
    return flow;
  }

  function close() {
    const v = view; if (!v) return false;
    sync(v.buffer); view = null;
    void flow?.close();
    v.entry.abort(); window.removeEventListener('keydown', v.onKey, true); v.layer.remove();
    if (!document.querySelector('.opc-note-editor')) document.body.classList.remove('opc-note-open');
    v.opener?.focus?.({ preventScroll: true });
    return true;
  }

  // The cast block: one native select per role, options grouped by model, each option one level with the agent name
  // as its value, Default preselected. The offered entries and the resolved defaults come from the server (the
  // bridge's cast mode, built from the CLI's own registry); nothing is kept here between requests.
  function castBlock(cast) {
    const box = el('div', 'boom-question-cast');
    box.append(el('p', 'boom-question-cast-note',
      'Choices apply when this starts a new question boom. The same question answered within the hour, or one already building, returns its original agents; reopening a stored answer or a running boom never changes them.'));
    const out = {box, answerSelect: null, gatherSelect: null};
    if (cast?.error) {
      box.append(el('p', 'boom-question-cast-note', 'Model choices are unavailable right now (' + cast.error + '); the boom’s defaults will answer.'));
      return out;
    }
    if (!cast?.entries) return out;
    const makeSelect = (role, label) => {
      const select = el('select', 'boom-question-cast-select');
      select.setAttribute('aria-label', label);
      const d = cast.defaults?.[role];
      const def = el('option', null, d ? (d.runnable === false ? 'Default — not runnable: ' + d.reason
        : 'Default · ' + [d.model, d.level].filter(Boolean).join(' ')) : 'Default');
      def.value = '';
      if (d?.runnable === false) def.disabled = true;
      select.append(def);
      let group = null, model = null;
      for (const row of cast.entries) {
        if (row.model !== model) { model = row.model; group = document.createElement('optgroup'); group.label = model; select.append(group); }
        const opt = el('option', null, row.level || 'provider default');
        opt.value = row.agent; opt.title = row.agent; group.append(opt);
      }
      return select;
    };
    const answerLabel = el('label', 'boom-question-cast-role', 'Answering agent');
    const gatherLabel = el('label', 'boom-question-cast-role', 'Question gatherer');
    out.answerSelect = makeSelect('answerer', 'Answering agent model and thinking level');
    out.gatherSelect = makeSelect('gatherer', 'Question gatherer model and thinking level');
    answerLabel.append(out.answerSelect); gatherLabel.append(out.gatherSelect);
    box.append(answerLabel, gatherLabel);
    if (cast.companyFacing) box.append(el('p', 'boom-question-cast-note', 'Company-facing program: only non-Chinese models are offered.'));
    return out;
  }

  // @beacon[
  //   id=opc-pane@openBoomQuestion,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Open a program-only question composer using the existing note editor's textEntry and visual shell, shared Refine settings and provider core, and the unchanged phone dictation recorder. It owns only its program buffer and submit callback; no Manager target or Send adapter is called. The window's cast block offers a model and thinking level per role from the server's fresh cast list, Default preselected, and explains that choices apply only to a new question boom. Close keeps unsent words through the existing edit-record owner. Send shortcuts are captured inside this window and submit only to Boom.,
  // ]
  function open({ handle, title = handle, submit, sheet = false, cast = null } = {}) {
    if (typeof submit !== 'function') return false;
    if (view) close();
    const r = buffer(handle); r.submit = submit;
    const layer = el('div', 'opc-note-editor boom-question'), panel = el('div', 'opc-note-panel');
    layer.dataset.layout = sheet ? 'sheet' : 'panel'; layer.dataset.opcNoHandles = '';
    layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', 'Ask a new question');
    const top = el('div', 'opc-note-top'), heading = el('h2', 'opc-note-title', 'Ask a new question');
    const button = (words, cls, action) => {
      const b = el('button', 'opc-note-button ' + cls, words); b.type = 'button';
      b.addEventListener('pointerdown', event => { if (!sheet || engine().keyboardUp(box)) event.preventDefault(); });
      b.addEventListener('click', action); return b;
    };
    const box = el('textarea', 'opc-note-text'); box.value = r.text; box.spellcheck = true;
    box.placeholder = 'Ask about this program. Send goes directly to its question boom, not to the Manager.';
    box.setAttribute('aria-label', 'Question'); box.setAttribute('autocapitalize', 'sentences');
    const entry = engine().textEntry(box, sheet), status = el('div', 'opc-note-status');
    status.setAttribute('role', 'status'); status.textContent = r.status;
    const refineButton = button('Refine', 'boom-question-refine', () => void refine(r));
    const after = button('After ---', 'boom-question-after', () => void refine(r, 'break'));
    const undo = button('Undo Refine', 'boom-question-undo', () => {
      sync(r); const old = r.text, next = r.parked ?? r.original;
      if (next == null) return;
      keep(r, { text: next, original: old, parked: null }); box.value = next; paint(r);
    });
    const sendButton = button('Send question', 'opc-note-save boom-question-send', () => {
      if (recorder && ['recording', 'paused', 'starting'].includes(recorder.state())) void recorder.finish(true, 'send');
      else void send(r);
    });
    const closeButton = button('Close', 'boom-question-close', close);
    top.append(heading, closeButton);
    const actions = el('div', 'opc-note-actions'); actions.append(refineButton, after, undo, sendButton);
    panel.append(top, el('p', 'opc-note-where', title + ' · ' + handle + ' · bypasses the Manager'));
    let answerSelect = null, gatherSelect = null;
    if (cast !== null) {
      const built = castBlock(cast);
      panel.append(built.box);
      answerSelect = built.answerSelect; gatherSelect = built.gatherSelect;
    }
    panel.append(entry.node, status, actions);
    layer.append(panel);
    const onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); close(); }
      else if ((event.key === 'Enter' && (event.ctrlKey || event.metaKey)) || (event.key === 'F4' && !event.ctrlKey && !event.altKey) || (event.key === 'F11' && event.shiftKey)) {
        event.preventDefault(); event.stopImmediatePropagation(); sendButton.click();
      } else if (engine().refineKey(event)) { event.preventDefault(); event.stopImmediatePropagation(); refineButton.click(); }
    };
    view = { buffer: r, box, layer, entry, status, refine: refineButton, after, undo, send: sendButton, sheet, onKey,
      opener: document.activeElement, answerSelect, gatherSelect };
    box.addEventListener('input', () => keep(r, { text: box.value }));
    window.addEventListener('keydown', onKey, true);
    document.body.classList.add('opc-note-open'); document.body.append(layer);
    if (globalThis.opcDictationFlow?.create) {
      microphone();
      actions.prepend(flow.controls);
    }
    paint(r); box.focus({ preventScroll: true }); box.setSelectionRange(box.value.length, box.value.length);
    return true;
  }
  if (globalThis.opcNoteEditor?.engine) engine().liftTaps(event => {
    const v = view;
    if (!v?.sheet || !engine().keyboardUp(v.box) || !v.layer.contains(event.target)) return null;
    const control = event.target.closest?.('.opc-note-button');
    return control && !control.closest?.('.opc-dictation-controls') && !control.classList.contains('opc-note-kbd') ? control : null;
  });
  globalThis.opcBoomQuestion = Object.freeze({ open, close, isOpen: () => !!view, request: () => view?.buffer.request || null });
})();
