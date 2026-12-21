/* A box is a view of the composer, never a text store or another recorder. */
(function (root) {
  'use strict';
  const COLOR = { yellow: '#f5c518', blue: '#63a7ff', green: '#6acb80', pink: '#ee86b1',
    orange: '#efa451', violet: '#b499ed', teal: '#5fc5c4', red: '#ed7b78' };
  const label = text => text.trim().replace(/\s+/g, ' ').slice(0, 32) || 'Empty';
  function controls(doc, { finishSend = false, finishLabel = 'Finish and send', idleLabel = 'Record' } = {}) {
    const node = doc.createElement('span'); node.className = 'opc-dictation-controls';
    if (finishSend) node.dataset.finishAction = 'true';
    const button = (text, cls) => {
      const b = doc.createElement('button'); b.type = 'button'; b.className = 'opc-note-button ' + cls; b.textContent = text; return b;
    };
    const microphone = button('🎙 ' + idleLabel, 'opc-dictation-mic'), chunkButton = button('⏎', 'opc-dictation-chunk');
    microphone.dataset.idleLabel = idleLabel;
    const menu = doc.createElement('span'); menu.className = 'opc-dictation-menu'; menu.hidden = true;
    const send = button(finishLabel, 'opc-dictation-send'), finish = button('Finish', 'opc-dictation-finish'),
      cancel = button('Cancel', 'opc-dictation-cancel');
    send.hidden = !finishSend; menu.append(send, finish, cancel); node.append(microphone, chunkButton, menu);
    return { node, microphone, chunkButton, finishSend, finishMenu: { root: menu, send, finish, cancel } };
  }
  // @beacon[
  //   id=opc-pane@mountComposerBox,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
   //   comment=One textarea strip recorder controls and derived status view for any composer box. Numeric per-pill positions preserve a background passage selection; a completed whole-text Refine leaves an end caret even when it changes nothing. A closed acknowledged view clears only its old words. Cancel reads this box's waiting Send or writer after it advances. Hardware opening and shared tap ownership stay. No text store queue or second recorder.,
  // ]
  function mount(options) {
    const c = options.composer, box = options.box, textarea = options.textarea;
    const doc = options.document || textarea.ownerDocument, chips = new Map(), disposers = [];
    const positions = new Map(), workSeen = new Map();
    const wire = (el, action, extra = {}) => {
      if (el) disposers.push(root.opcDictation.wireButton(el, action, { document: doc, ...options.input, ...extra }));
    };
    const shown = () => c.state().shown[box];
    const waiting = s => {
      const here = s.pills[s.shown[box]];
      return here?.phase === 'waiting' ? here : (s.order[box] || []).map(id => s.pills[id]).find(p => p.phase === 'waiting' && p.work.some(j => j.kind === 'send' || j.kind === 'write'));
    };
    const act = fn => { const out = fn(); if (out?.refused && !out.ask) options.notice?.(out.refused, false); return out; };
    const button = (className, text) => {
      const el = doc.createElement('button'); el.type = 'button'; el.className = className; el.textContent = text; return el;
    };
    const plus = options.strip ? button('dr-add', '＋') : null;
    if (plus) { plus.title = 'New pill'; plus.setAttribute('aria-label', 'New pill'); options.strip.append(plus); wire(plus, () => act(() => c.plus(box))); }
    let visible = null, previousJob = null;
    const input = () => act(() => c.type(shown(), textarea.value));
    textarea.addEventListener('input', input);
    disposers.push(() => textarea.removeEventListener('input', input));
    const failed = () => Object.values(c.state().chunks).filter(chunk => chunk.status === 'failed');
    const finish = send => {
      if (options.finishMenu?.root) options.finishMenu.root.hidden = true;
      return act(() => options.onFinish ? options.onFinish(send) : c.finish({ send }));
    };
    wire(options.microphone, long => {
      const mode = c.state().recorder.mode, chunks = failed();
      if (mode === 'off' && chunks.length) {
        for (const chunk of chunks) act(() => long ? c.discardChunk(chunk.n) : c.retryChunk(chunk.n));
      } else act(() => mode === 'recording' ? c.pause() : mode === 'paused' ? c.resume() : c.record());
    });
    wire(options.chunkButton, () => c.state().recorder.mode === 'recording' ? act(() => c.chunk()) : finish(options.finishSend !== false), {
      holdable: () => c.state().recorder.mode === 'paused',
      onHold: () => { if (options.finishMenu?.root) options.finishMenu.root.hidden = false; },
    });
    wire(options.finishMenu?.send, () => finish(true));
    wire(options.finishMenu?.finish, () => finish(false));
    wire(options.finishMenu?.cancel, () => { options.finishMenu.root.hidden = true; });
     wire(options.cancelSend, () => act(() => c.cancelSend(waiting(c.state())?.id || shown())));
    wire(options.deleteButton, () => act(() => c.delete(shown())));
    wire(options.restoreButton, () => act(() => c.restore()));
    wire(options.undoButton, () => act(() => c.undo(shown())));
    wire(options.sendButton, () => act(() => c.send(shown())));
    wire(options.takeBack, () => act(() => c.takeBack()));

    function makePill(id) {
      const pill = doc.createElement('span'); pill.className = 'dr-pill';
      const pick = button('dr-chip dr-pick', ''), text = doc.createElement('span'), mark = doc.createElement('span');
      text.className = 'dr-label'; mark.className = 'dr-mark'; mark.setAttribute('aria-hidden', 'true');
      const remove = button('dr-delete', '✕');
      pick.dataset.id = id; pick.append(text, mark); pill.append(pick, remove);
      // These close over an id only, never another copy of the pill's words.
      // A strip action runs on its click, before it can remove its own node. The
      // recorder's lift/ghost-click rule above is for its disappearing controls.
      const tap = () => act(() => c.tapPill(id)), erase = () => act(() => c.delete(id));
      pick.addEventListener('click', tap); remove.addEventListener('click', erase);
      return { pill, pick, text, mark, remove, stop() {
        pick.removeEventListener('click', tap); remove.removeEventListener('click', erase);
      } };
    }
    function paint(s) {
      const p = s.pills[s.shown[box]], frozen = p && ['waiting', 'sending'].includes(p.phase);
      if (visible && visible !== p?.id && doc.activeElement === textarea) {
        positions.set(visible, { from: textarea.selectionStart, to: textarea.selectionEnd, top: textarea.scrollTop });
      }
      // Observe every pill's numeric job geometry, including a hidden pill whose
      // result lands while this textarea shows another one. No text is retained.
      for (const id of [...(s.order[box] || []), ...(s.bin && s.pills[s.bin]?.box === box ? [s.bin] : [])]) {
        const item = s.pills[id], head = item.work[0], prior = workSeen.get(id), position = positions.get(id);
        if (id !== p?.id && position && prior?.job && head?.id !== prior.job &&
            prior.version !== item.version && !item.note && prior.start != null) {
          const end = Math.max(prior.start, prior.end + item.text.length - prior.length);
          positions.set(id, { ...position, from: Math.min(item.text.length, prior.start), to: Math.min(item.text.length, end) });
        }
        const region = ['refine', 'chunk'].includes(head?.kind) ? head.region : null;
        workSeen.set(id, { job: head?.id, start: region?.start, end: region?.end,
          length: item.text.length, version: item.version });
      }
      for (const id of positions.keys()) if (!s.pills[id]) positions.delete(id);
      for (const id of workSeen.keys()) if (!s.pills[id]) workSeen.delete(id);
      let resized = false;
      if (p && (visible !== p.id || textarea.value !== p.text)) {
        const moved = visible !== p.id, before = textarea.value, a = textarea.selectionStart, b = textarea.selectionEnd, top = textarea.scrollTop;
        const position = moved ? positions.get(p.id) : null;
        let from = moved ? Math.min(p.text.length, position?.from ?? p.text.length) : Math.min(a, p.text.length),
          to = moved ? Math.min(p.text.length, position?.to ?? p.text.length) : Math.min(b, p.text.length);
        if (!moved) {
          const head = p.work[0], chunk = head?.kind === 'chunk' && head.stage === 'cleaning' && head.region;
          if (doc.activeElement === textarea && a === b && b === before.length) from = to = p.text.length;
          else if (chunk && p.text.startsWith(before) && doc.activeElement !== textarea) { from = head.region.start; to = head.region.end; }
           else if (previousJob?.kind === 'refine' && previousJob.id !== head?.id && previousJob.region &&
               !previousJob.region.usingSelection && previousJob.region.start === 0 && previousJob.region.end === before.length && !p.note) {
             from = to = p.text.length;
           } else if (previousJob?.id !== head?.id && previousJob?.region) {
            const { start, end } = previousJob.region, delta = p.text.length - before.length;
            const map = pos => pos <= start ? pos : pos >= end ? pos + delta : start + Math.max(0, end - start + delta);
            from = Math.min(p.text.length, map(a)); to = Math.min(p.text.length, map(b));
          }
        }
        textarea.value = p.text;
        textarea.setSelectionRange(from, to);
        textarea.scrollTop = moved ? position?.top ?? textarea.scrollHeight : top;
        resized = true;
      } else if (!p && textarea.value) {
        textarea.value = '';
        textarea.setSelectionRange(0, 0);
        resized = true;
      }
      if (!resized && p && visible === p.id && previousJob?.kind === 'refine' &&
          previousJob.id !== p.work[0]?.id && previousJob.region && !previousJob.region.usingSelection &&
          previousJob.region.start === 0 && previousJob.region.end === p.text.length && !p.note) {
        textarea.setSelectionRange(p.text.length, p.text.length);
      }
      textarea.readOnly = !s.owner || !!frozen;
      if (p) {
        textarea.style.setProperty('--dr-box', COLOR[p.color]); textarea.dataset.draftColor = p.color;
        textarea.dataset.draftRefining = String(['refine', 'chunk'].includes(p.work[0]?.kind) && ['running', 'cleaning'].includes(p.work[0]?.stage));
      }
      if (options.strip) {
        const ids = s.order[box] || [], wanted = new Set(ids);
        for (const [id, chip] of chips) if (!wanted.has(id)) { chip.stop(); chip.pill.remove(); chips.delete(id); }
        for (const id of ids) if (!chips.has(id)) chips.set(id, makePill(id));
        let next = plus;
        for (const id of [...ids].reverse()) {
          const node = chips.get(id).pill;
          if (node.parentNode !== options.strip || node.nextSibling !== next) options.strip.insertBefore(node, next);
          next = node;
        }
        for (const id of ids) {
          const item = s.pills[id], chip = chips.get(id), phase = item.phase;
          chip.pill.style.setProperty('--dr', COLOR[item.color]); chip.text.textContent = label(item.text);
          const problem = phase === 'failed' || phase === 'writing' && !item.work.length && !!item.note;
          chip.mark.textContent = problem ? '!' : phase === 'sending' ? '→' : phase === 'waiting' ? '…' : item.work.length ? '⟳' : '';
          chip.pick.dataset.mark = problem ? 'failed' : phase === 'writing' && item.work.length ? 'refining' : phase;
          chip.pick.setAttribute('aria-pressed', String(s.shown[box] === id));
          chip.pick.setAttribute('aria-label', item.color + ' pill: ' + label(item.text));
          chip.pick.title = c.status(id); chip.pick.disabled = !s.owner;
          chip.remove.disabled = !s.owner || ['waiting', 'sending'].includes(phase);
          chip.remove.setAttribute('aria-label', 'Delete the ' + item.color + ' pill');
        }
        plus.disabled = !s.owner;
        const node = chips.get(p?.id)?.pill;
        if (node && visible !== p.id && options.strip.scrollWidth > options.strip.clientWidth) {
          const left = node.offsetLeft, right = left + node.offsetWidth;
          if (left < options.strip.scrollLeft || right > options.strip.scrollLeft + options.strip.clientWidth) options.strip.scrollLeft = Math.max(0, left - 24);
        }
      }
      if (options.status) options.status.textContent = options.statusText ? options.statusText(s, p, waiting(s)) : p ? c.status(p.id) : '';
      if (options.recorderStatus) options.recorderStatus.textContent = c.recorderLine();
      if (options.ownerStatus) {
        options.ownerStatus.hidden = s.owner;
        options.ownerStatus.textContent = s.owner ? '' : 'The pills are open in another tab. Take them back to write here.';
      }
      if (options.takeBack) options.takeBack.hidden = s.owner;
      if (options.cancelSend) options.cancelSend.hidden = !waiting(s);
      if (options.restoreButton) options.restoreButton.hidden = !s.bin;
      if (options.undoButton) options.undoButton.disabled = !s.owner || !!frozen || p?.undo == null;
      if (options.deleteButton) options.deleteButton.disabled = !s.owner || !!frozen;
      if (options.sendButton) options.sendButton.disabled = !s.owner || !!frozen;
      const mode = s.recorder.mode, hasFailure = failed().length > 0;
      if (options.microphone) {
        options.microphone.disabled = !s.owner;
        options.microphone.textContent = s.recorder.starting ? '🎙' : mode === 'recording' ? '⏸' : mode === 'paused' ? '▶' : hasFailure ? '↻' : '🎙' + (options.microphone.dataset.idleLabel ? ' ' + options.microphone.dataset.idleLabel : '');
        options.microphone.dataset.state = s.recorder.starting ? 'starting' : mode === 'off' ? (hasFailure ? 'failed' : 'idle') : mode;
        const title = mode === 'off' && hasFailure ? 'A chunk failed. Tap ↻ to retry; hold ↻ to discard it. Its audio stays on the server.' : c.recorderLine();
        options.microphone.title = title;
        options.microphone.setAttribute('aria-label', title);
      }
      if (options.chunkButton) {
        options.chunkButton.hidden = mode === 'off'; options.chunkButton.disabled = !s.owner;
        options.chunkButton.textContent = mode === 'paused' ? (options.finishSend === false ? '■' : '📤') : '⏎';
        options.chunkButton.dataset.state = mode;
        options.chunkButton.title = mode === 'paused' ? 'Finish · hold: finish without sending' : 'Submit this chunk and keep recording';
      }
      if (options.keyboardButton) options.keyboardButton.hidden = mode !== 'off';
      visible = p?.id || null;
      const head = p?.work[0];
      previousJob = head && ['chunk', 'refine'].includes(head.kind) ? { id: head.id, kind: head.kind, region: head.region } : null;
      // Geometry callbacks must see the completed strip/status/control paint.
      if (resized) options.resized?.();
    }
    const unsubscribe = c.subscribe(paint);
    return { paint: () => paint(c.state()), destroy() {
      unsubscribe(); for (const stop of disposers) stop();
      for (const chip of chips.values()) { chip.stop(); chip.pill.remove(); }
      chips.clear(); positions.clear(); workSeen.clear(); plus?.remove();
    } };
  }
  root.opcComposerView = Object.freeze({ mount, controls, COLOR });
  if (typeof module === 'object' && module.exports) module.exports = root.opcComposerView;
})(typeof globalThis !== 'undefined' ? globalThis : this);
