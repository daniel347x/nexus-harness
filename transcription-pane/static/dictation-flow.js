/* One recorder adapter for every editable Refine scope. The recorder owns audio and ordering; each host keeps its
 * existing Refine job, text/recovery owner, structure lane and finish action. No draft store or provider pipeline here. */
(() => {
  'use strict';
  const pause = (timers, ms) => new Promise(done => timers.setTimeout(done, ms));
  // The main phone box also uses this adapter directly before its recorder is mounted (its existing callable seam).
  async function deliver(o, text, id, doubted, binding) {
    const words = String(text || '').trim(); if (!words) return 'empty';
    o.chunking?.(id, true);
    try {
      while (o.busy?.(id)) await pause(o.timers || globalThis, 50);
      const before = o.text(id);
      if (before == null) { o.notice?.('🎙 The box this recording began on is gone; its recording is kept on the pane server.', true); return 'gone'; }
      const prefix = String(before).trimEnd(), start = prefix ? prefix.length + 2 : 0, next = (prefix ? prefix + '\n\n' : '') + words;
      const box = o.box?.(id), a = box?.selectionStart, b = box?.selectionEnd,
        typing = box && (box.ownerDocument || globalThis.document)?.activeElement === box;
      o.write(id, next);
      if (box) {
        const end = b >= prefix.length;
        if (typing) box.setSelectionRange(end ? next.length : a, end ? next.length : b);
        else if (o.selectChunk) box.setSelectionRange(start, next.length);
        box.scrollTop = box.scrollHeight;
      }
      return await o.refine(id, { value: next, start, end: next.length }, doubted, binding);
    } finally { o.chunking?.(id, false); o.landed?.(id); }
  }
  // @beacon[
  //   id=opc-pane@dictationFlowCreate,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mount the one ordered chunk adapter on an existing text owner: append and persist each chunk then call that scope's ordinary Refine with its exact region and Scribe doubt. Generated controls share the main recorder's paused and hold-to-finish presentation and visibly name the idle Record action; the existing recorder owns every transition and live Help. Every finish drains into the existing structure lane before the host's optional stage action. Controls and playback share opcDictation; no second Refine job or unsent-words store.,
  // ]
  function create(o) {
    const timers = o.timers || globalThis, say = o.notice || (() => {}), chunks = new Map();
    const lane = () => typeof o.structure === 'function' ? o.structure() : o.structure;
    const gate = () => typeof o.gate === 'function' ? o.gate() : o.gate;
    let recorder, controls = null;
    if (!o.button) {
      const doc = o.doc || document, node = doc.createElement('span');
      node.className = 'opc-dictation-controls';
      if (o.finish) node.dataset.finishAction = 'true';
      const button = (text, cls) => {
        const b = doc.createElement('button'); b.type = 'button'; b.className = 'opc-note-button ' + cls; b.textContent = text; return b;
      };
      const mic = button('🎙 Record', 'opc-dictation-mic'), chunk = button('⏎', 'opc-dictation-chunk');
      mic.dataset.idleLabel = 'Record';
      const menu = doc.createElement('span'); menu.className = 'opc-dictation-menu'; menu.hidden = true;
      const send = button(o.finishLabel || 'Finish and send', 'opc-dictation-send');
      const finish = button('Finish', 'opc-dictation-finish'), cancel = button('Cancel', 'opc-dictation-cancel');
      send.hidden = !o.finish;
      menu.append(send, finish, cancel); node.append(mic, chunk, menu);
      controls = { node, button: mic, pauseButton: chunk, menu: { root: menu, send, finish, cancel } };
    }
    const busy = id => (chunks.get(id) || 0) > 0;
    async function deliverChunk(text, id, doubted, binding) {
      chunks.set(id, (chunks.get(id) || 0) + 1);
      try { return await deliver(o, text, id, doubted, binding); }
      finally {
        const left = (chunks.get(id) || 1) - 1; if (left) chunks.set(id, left); else chunks.delete(id);
        lane()?.landed(id);
      }
    }
    function finalPass(id, binding) { return o.finalPass ? o.finalPass(id, binding) : lane()?.finalPass(id, binding); }
    async function finish(id, binding) {
      const pass = finalPass(id, binding);
      return gate() ? gate().dictated(id, () => o.finish(id, binding), pass)
        : (await pass, o.finish(id, binding));
    }
    recorder = globalThis.opcDictation.create({
      ...o.recorder, ...(controls || {}), button: o.button || controls.button,
      pauseButton: o.pauseButton || controls?.pauseButton, keyboardButton: o.keyboardButton,
      menu: o.menu || controls?.menu, notice: say, draftId: o.id,
      document: o.doc || controls?.button.ownerDocument,
      ownBox: node => node === o.box?.(o.id()), awake: o.awake,
      busyDraft: id => (!!o.finish && recorder?.draining(id)) || !!o.busyRecording?.(id),
      busyMessage: '🎙 This box’s finish is still on its way; its words are kept. Start the next recording when it finishes.',
      began: o.began, ended: o.ended, captureSend: o.captureFinish,
      pending: (id, on) => { gate()?.chunks(id, on, () => recorder.cancelSend(id)); o.pending?.(id, on); },
      deliver: deliverChunk, finished: finalPass, send: o.finish ? finish : null, finishLabel: o.finishLabel,
    });
    const hasWork = () => ['starting', 'recording', 'paused'].includes(recorder.state()) || recorder.pending() || recorder.draining(o.id());
    const before = action => hasWork() ? Promise.resolve(recorder.finish(false, 'scope')).then(() => recorder.settled()).then(action) : action();
    return {
      recorder, controls: controls?.node || null, deliver: deliverChunk, busy,
      finish: (send = false) => recorder.finish(send, 'scope'),
      flush: async () => { await recorder.finish(false, 'scope'); await recorder.settled(); },
      before,
      guard: button => button?.addEventListener('click', event => {
        if (!hasWork()) return;
        event.preventDefault(); event.stopImmediatePropagation();
        void before(() => button.click());
      }, true),
      close: () => recorder.preparePlayback(),
      destroy: () => recorder.destroy(),
      draining: id => recorder.draining(id), state: () => recorder.state(),
    };
  }
  // Shared UI-only transform for a dictated chunk. Scope owners still decide apply versus park and publish the text.
  function keepCaret(box, before, next, start, end) {
    if (!box) return;
    const a = box.selectionStart, b = box.selectionEnd, top = box.scrollTop;
    const atEnd = box.scrollHeight - box.clientHeight - top < 2, delta = next.length - before.length;
    const map = p => p <= start ? p : p >= end ? p + delta : start + Math.max(0, end - start + delta);
    box.value = next; box.setSelectionRange(map(a), map(b)); box.scrollTop = atEnd ? box.scrollHeight : top;
  }
  globalThis.opcDictationFlow = Object.freeze({ create, deliver, keepCaret });
})();
