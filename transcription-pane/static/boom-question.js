/* Boom questions are views and ports on the page composer. The existing program
 * bridge is the only destination: no Manager Send, buffer store or own recorder. */
(() => {
  'use strict';
  let view = null;
  const engine = () => globalThis.opcNoteEditor.engine;
  const composer = () => globalThis.opcComposer.get();
  const boxOf = handle => 'boom:' + handle;
  const el = (tag, cls, text) => {
    const node = document.createElement(tag); if (cls) node.className = cls; if (text != null) node.textContent = text; return node;
  };
  const shown = box => { const s = composer().state(); return s.pills[s.shown[box]]; };
  const say = (r, words, error = false) => {
    if (view?.boxId === r.boxId) { view.status.textContent = words; view.status.dataset.error = String(error); }
    else if (error) engine().notify('Boom · ' + r.handle + ': ' + words, { error });
  };

  // @beacon[
  //   id=opc-pane@refineBoomQuestion,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Register program-only Refine final structure and Answer ports on the one composer. Captured words and cast live with the core pill; the retained send id reaches the existing Boom callback. Provider results never publish into a separate buffer or parked store.,
  // ]
  function register(r, submit) {
    const c = composer(), E = engine(), core = globalThis.opcRefineCore;
    async function request(context, structure = false) {
      const settings = E.refineSettings(), region = context.job.region;
      if (!settings.apiKey) throw new Error('Enter your Refine key in the App’s Refine settings; the question is unchanged.');
      if (!structure && !region.transcription.trim()) throw new Error('The selected passage is empty; the question is unchanged.');
      let program = null;
      try {
        program = await globalThis.opcContextService.create().readProgram(r.handle,
          { mode: settings.historyMode, budgetBytes: settings.budgetKb * 1024 }, { signal: context.signal });
      } catch (error) { if (context.signal.aborted) throw error; }
      const history = program?.text || '', said = history ? 'with this program’s standing account or card' : 'without program context (unavailable)';
      say(r, (structure ? 'Structuring' : 'Refining') + ' the question ' + said + '…');
      const doubt = context.job.kind === 'chunk' ? core.doubtedWords(region.transcription, context.doubted) : '';
      const built = structure ? opcStructure.request({ core, parts: E.refineParts(), history,
        historyBoundaries: program?.historyBoundaries || [], draft: context.text })
        : core.buildRequest({ transcription: region.transcription, parts: E.refineParts(), history,
          historyBoundaries: program?.historyBoundaries || [],
          draftBefore: region.usingSelection ? context.text.slice(0, region.start) : '',
          draftAfter: region.usingSelection ? context.text.slice(region.end) : '',
          ...(doubt ? { between: [{ text: doubt }] } : {}) });
      if (view?.boxId === r.boxId) view.request = built;
      const release = E.holdAwake();
      try {
        const result = await core.callWithRetry({ provider: settings.provider, model: settings.model, apiKey: settings.apiKey,
          thinking: settings.thinking, ...(Number.isInteger(settings.outputTokens) ? { outputTokens: settings.outputTokens } : {}),
          system: built.system, user: built.user, anthropicUser: built.anthropicUser, routerCache: true,
          cacheKey: (structure ? 'structure:' : '') + 'boom:' + r.handle, signal: context.signal });
        const paid = E.spent(result);
        if (context.signal.aborted) throw new Error('Refine cancelled; your words are kept.');
        if (structure) {
          const ops = opcStructure.parseOps(result.text);
          if (!ops) throw new Error('The structure pass returned no usable operations; words stay.');
          return ops;
        }
        say(r, 'Refined ' + said + paid);
        return core.unmarkDoubted(String(result.text).trimEnd(), doubt, region.transcription);
      } finally { release(); }
    }
    c.register(r.boxId, {
      capture: () => ({ handle: r.handle, title: r.handle,
        answerAgent: view?.boxId === r.boxId ? view.answerSelect?.value || '' : '',
        researchAgent: view?.boxId === r.boxId ? view.gatherSelect?.value || '' : '' }),
      refine: context => request(context),
      structure: context => request(context, true),
      async send(context) {
        say(r, 'Sending this question directly to ' + context.to.handle + '…');
        const result = await submit(context.text, context.sendId,
          { answerAgent: context.to.answerAgent, researchAgent: context.to.researchAgent });
        if (result === false || result?.ok === false) throw new Error(result?.error || 'The question was not confirmed.');
        say(r, 'The question boom is running. Its answer will appear in the program’s list.');
        return { acknowledged: true };
      },
    });
  }

  function refine(r, afterBreak = false) {
    const c = composer(), p = shown(r.boxId);
    if (!p) return;
    if (['refine', 'chunk'].includes(p.work[0]?.kind)) return c.cancelRefine(p.id);
    const out = c.refine(p.id, { selectionStart: view.box.selectionStart, selectionEnd: view.box.selectionEnd, afterBreak });
    if (out.refused) say(r, out.refused, true);
  }
  // @beacon[
  //   id=opc-pane@submitBoomQuestion,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Capture the program and cast at Answer and queue the existing bridge in the core Send slot. Recording Finish uses that same adapter after chunks and final structure. Closing the presentation never acknowledges or clears words; failed and uncertain answers remain for explicit retained-id retry.,
  // ]
  function send(r) {
    const c = composer(), p = shown(r.boxId);
    if (c.state().stack.at(-1) === r.boxId && c.state().recorder.mode !== 'off') return c.finish({ send: true });
    if (!p) return;
    const out = c.send(p.id);
    if (out.refused) say(r, out.refused, true);
    return out;
  }
  function paint() {
    if (!view) return;
    const c = composer(), s = c.state(), v = view, p = shown(v.boxId);
    if (!s.stack.includes(v.boxId)) { close(false); return; }
    v.retained.paint(s);
    v.takeBack.hidden = s.owner;
    if (p && v.castPill !== p.id) {
      for (const [select, key] of [[v.answerSelect, 'answerAgent'], [v.gatherSelect, 'researchAgent']]) {
        if (!select) continue;
        for (const option of select.querySelectorAll('.boom-question-kept-cast')) option.remove();
        const choice = p.to?.[key] || '';
        if (choice && ![...select.querySelectorAll('option')].some(option => option.value === choice)) {
          const kept = el('option', 'boom-question-kept-cast', 'Kept request · ' + choice);
          kept.value = choice; select.append(kept);
        }
        select.value = choice;
      }
      v.castPill = p.id;
    }
    const micTitle = v.microphone.title ?? '';
    const micBase = micTitle === v.micTitled ? v.micBaseTitle : micTitle;
    v.micBaseTitle = micBase; v.micTitled = micBase + ' · ElevenLabs Scribe';
    v.microphone.title = v.micTitled;
    v.refine.textContent = ['refine', 'chunk'].includes(p?.work[0]?.kind) ? 'Cancel Refine' : 'Refine';
    v.undo.hidden = p?.undo == null;
    if (p?.note) { v.status.textContent = c.status(p.id); v.status.dataset.error = String(!!p.note); }
    globalThis.opcRefineCore.thinkingWarning(engine().refineSettings().thinking, v.refine, v.after);
  }
  function close(closeBox = true) {
    const v = view; if (!v) return false;
    view = null;
    if (closeBox !== false) composer().closeBox(v.boxId);
    v.unwatch?.(); v.mount.destroy(); v.entry.abort();
    window.removeEventListener('keydown', v.onKey, true); v.layer.remove();
    if (!document.querySelector('.opc-note-editor')) document.body.classList.remove('opc-note-open');
    v.opener?.focus?.({ preventScroll: true });
    return true;
  }

  function castBlock(cast) {
    const box = el('div', 'boom-question-cast');
    box.append(el('p', 'boom-question-cast-note',
      'Choices apply when this starts a new question boom. The same question answered within the hour, or one already building, returns its original agents; reopening a stored answer or a running boom never changes them.'));
    const out = { box, answerSelect: null, gatherSelect: null };
    if (cast?.error) {
      box.append(el('p', 'boom-question-cast-note', 'Model choices are unavailable right now (' + cast.error + '); the boom’s defaults will answer.'));
      return out;
    }
    if (!cast?.entries) return out;
    const makeSelect = (role, label) => {
      const select = el('select', 'boom-question-cast-select'); select.setAttribute('aria-label', label);
      const d = cast.defaults?.[role], def = el('option', null, d ? (d.runnable === false ? 'Default — not runnable: ' + d.reason
        : 'Default · ' + [d.model, d.level].filter(Boolean).join(' ')) : 'Default');
      def.value = ''; if (d?.runnable === false) def.disabled = true; select.append(def);
      let group = null, model = null;
      for (const row of cast.entries) {
        if (row.model !== model) { model = row.model; group = document.createElement('optgroup'); group.label = model; select.append(group); }
        const opt = el('option', null, row.level || 'provider default'); opt.value = row.agent; opt.title = row.agent; group.append(opt);
      }
      return select;
    };
    const answerLabel = el('label', 'boom-question-cast-role', 'Answering agent'), gatherLabel = el('label', 'boom-question-cast-role', 'Question gatherer');
    out.answerSelect = makeSelect('answerer', 'Answering agent model and thinking level');
    out.gatherSelect = makeSelect('gatherer', 'Question gatherer model and thinking level');
    answerLabel.append(out.answerSelect); gatherLabel.append(out.gatherSelect); box.append(answerLabel, gatherLabel);
    if (cast.companyFacing) box.append(el('p', 'boom-question-cast-note', 'Company-facing program: only non-Chinese models are offered.'));
    return out;
  }
  // @beacon[
  //   id=opc-pane@openBoomQuestion,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Open one program question pill on the core with existing context and cast controls. Reopen reload and retained-pill selection restore that pill's captured cast; only an explicit later choice changes it. Refine Undo recorder Finish Answer and Cancel use shared core events. No old buffer is imported and only the existing Boom bridge receives Answer.,
  // ]
  function open({ handle, title = handle, submit, sheet = false, cast = null } = {}) {
    if (typeof submit !== 'function') return false;
    if (view) close();
    const r = { handle, boxId: boxOf(handle) }, c = composer();
    c.openBox(r.boxId, 'boom', { handle, title }, title); register(r, submit);
    const layer = el('div', 'opc-note-editor boom-question'), panel = el('div', 'opc-note-panel');
    layer.dataset.layout = sheet ? 'sheet' : 'panel'; layer.dataset.opcNoHandles = '';
    layer.setAttribute('role', 'dialog'); layer.setAttribute('aria-modal', 'true'); layer.setAttribute('aria-label', 'Ask a new question');
    const box = el('textarea', 'opc-note-text'); box.spellcheck = true;
    box.placeholder = 'Ask about this program. Send goes directly to its question boom, not to the Manager.';
    box.setAttribute('aria-label', 'Question'); box.setAttribute('autocapitalize', 'sentences');
    const button = (words, cls, action) => {
      const b = el('button', 'opc-note-button ' + cls, words); b.type = 'button';
      b.addEventListener('pointerdown', event => { if (!sheet || engine().keyboardUp(box)) event.preventDefault(); });
      b.addEventListener('click', action); return b;
    };
    const top = el('div', 'opc-note-top'), entry = engine().textEntry(box, sheet), status = el('div', 'opc-note-status');
    status.setAttribute('role', 'status');
    const refineButton = button('Refine', 'boom-question-refine', () => refine(r));
    const after = button('After ---', 'boom-question-after', () => refine(r, true));
    const undo = button('Undo Refine', 'boom-question-undo', () => c.undo(shown(r.boxId)?.id));
    const sendButton = button('Send question', 'opc-note-save boom-question-send', () => send(r));
    const cancelSend = button('Cancel answer', 'opc-structure-cancel', () => {
      const p = (c.state().order[r.boxId] || []).map(id => c.state().pills[id]).find(p => p.phase === 'waiting');
      if (p) c.cancelSend(p.id);
    });
    const closeButton = button('Close', 'boom-question-close', () => close());
    const ownerStatus = el('p', 'opc-composer-owner'), takeBack = button('Take back', 'opc-composer-take-back', () => {
      c.takeBack();
      if (!view) open({ handle, title, submit, sheet, cast });
    });
    top.append(el('h2', 'opc-note-title', 'Ask a new question'), closeButton);
    const actions = el('div', 'opc-note-actions'), controls = opcComposerView.controls(document, { finishSend: true, finishLabel: 'Answer question' });
    actions.append(controls.node, refineButton, after, undo, sendButton);
    panel.append(top, el('p', 'opc-note-where', title + ' · ' + handle + ' · bypasses the Manager'));
    const castUI = cast === null ? {} : castBlock(cast); if (castUI.box) panel.append(castUI.box);
    const retained = engine().retainedPills(c, r.boxId);
    panel.append(retained.node, entry.node, ownerStatus, takeBack, status, cancelSend, actions); layer.append(panel);
    const onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); close(); }
      else if ((event.key === 'Enter' && (event.ctrlKey || event.metaKey)) || (event.key === 'F4' && !event.ctrlKey && !event.altKey) || (event.key === 'F11' && event.shiftKey)) {
        event.preventDefault(); event.stopImmediatePropagation(); send(r);
      } else if (engine().refineKey(event)) { event.preventDefault(); event.stopImmediatePropagation(); refine(r); }
    };
    view = { ...r, retained, takeBack, microphone: controls.microphone, box, layer, entry, status, refine: refineButton, after, undo, send: sendButton, sheet, onKey,
      opener: document.activeElement, answerSelect: castUI.answerSelect, gatherSelect: castUI.gatherSelect };
    view.mount = opcComposerView.mount({ composer: c, box: r.boxId, textarea: box, ...controls, cancelSend, ownerStatus,
      notice: (text, error) => say(r, text, error) });
    view.unwatch = c.subscribe(paint);
    window.addEventListener('keydown', onKey, true);
    document.body.classList.add('opc-note-open'); document.body.append(layer);
    box.focus({ preventScroll: true }); box.setSelectionRange(box.value.length, box.value.length);
    return true;
  }
  if (globalThis.opcNoteEditor?.engine) engine().liftTaps(event => {
    const v = view;
    if (!v?.sheet || !engine().keyboardUp(v.box) || !v.layer.contains(event.target)) return null;
    const control = event.target.closest?.('.opc-note-button');
    return control && !control.closest?.('.opc-dictation-controls') && !control.classList.contains('opc-note-kbd') ? control : null;
  });
  globalThis.opcBoomQuestion = Object.freeze({ open, close, isOpen: () => !!view, request: () => view?.request || null });
})();
