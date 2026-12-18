/* The shared composer, lifted from [ap:TPY8UI].
 * Pure state and effects: no DOM, audio, network, storage or clock. Every surface owns
 * only a view and an adapter. R1–R12 name the accepted rules where they act.
 * Load refine-core.js and structure-pass.js first. Their pure passage and edit rules
 * are the same ones the existing editors use; no second Refine/structure algorithm.
 */
(function (root) {
  'use strict';

  const COLORS = ['yellow', 'blue', 'green', 'pink', 'orange', 'violet', 'teal', 'red'];
  const KINDS = Object.freeze({
    main:  { multi: true,  label: 'Main chat',      verb: 'send',   going: 'sending to', done: 'Delivered', closes: false },
    reply: { multi: true,  label: 'Reply',          verb: 'send',   going: 'sending to', done: 'Delivered', closes: true },
    note:  { multi: false, label: 'Note',           verb: 'save',   going: 'saving to',  done: 'Saved', closes: true, allowEmpty: true },
    boom:  { multi: false, label: 'Boom answer',    verb: 'answer', going: 'answering',  done: 'Answered', closes: true },
    sub:   { multi: false, label: '↳ reason',       verb: 'start',  going: 'starting',   done: 'Started', closes: true, allowEmpty: true },
    new:   { multi: false, label: '＋ New Manager', verb: 'start',  going: 'starting',   done: 'Started', closes: true, allowEmpty: true },
  });
  const FROZEN = new Set(['waiting', 'sending']);
  const WORLD = new Set(['heard', 'heardFailed', 'jobDone', 'jobFailed', 'micReady', 'reload', 'otherTab', 'takeBack']);
  const clone = x => JSON.parse(JSON.stringify(x));
  const words = t => String(t || '').trim() ? String(t).trim().split(/\s+/).length : 0;
  const front = s => s.stack[s.stack.length - 1];
  const kindOf = (s, box) => KINDS[s.boxes[box].kind];
  const destination = to => typeof to === 'string' ? to : to?.title || to?.label || to?.executionId || to?.id || 'its destination';

  function initial({ selected = null } = {}) {
    const s = {
      nextPill: 1, nextChunk: 1, nextSend: 1, nextJob: 1,
      boxes: { main: { id: 'main', kind: 'main', title: 'Main chat', to: null } },
      stack: ['main'], order: { main: [] }, shown: { main: null }, pills: {}, chunks: {},
      recorder: { mode: 'off', heard: '', audio: false },
      bin: null, sendingNow: null, recent: [], selected, owner: true,
    };
    showFresh({ s, effects: [], notes: [] }, 'main');
    return s;
  }
  function name(s, id) {
    const p = s.pills[id]; if (!p) return 'pill';
    const b = s.boxes[p.box];
    if (!KINDS[b.kind].multi) return b.title;
    return (b.kind === 'main' ? '' : b.title + ' · ') + p.color + ' pill' + (p.role === 'instruction' ? ' (instruction)' : '');
  }
  // R1 and R7: this is the only current text; a changed text no longer names the old Send.
  function setText(p, text) {
    if (p.text === text) return;
    p.text = text; p.sendId = null; p.note = ''; p.version = (p.version || 0) + 1;
    if (p.meta?.submitted && Array.isArray(p.meta?.replySegments)) {
      p.meta = { ...p.meta, replySegments: p.meta.replySegments.some(seg => seg?.kind === 'quote') ? [] : null };
    }
    if (p.phase === 'failed') { p.phase = 'writing'; p.note = ''; p.to = null; }
  }
  function newPill(ctx, box) {
    const s = ctx.s, id = 'p' + s.nextPill++;
    const used = new Set(Object.values(s.pills).filter(p => p.box === box).map(p => p.color));
    const color = COLORS.find(c => !used.has(c)) || COLORS[(s.nextPill - 2) % COLORS.length];
    s.pills[id] = { id, box, color, role: null, text: '', undo: null, phase: 'writing', to: null, sendId: null, work: [], note: '' };
    s.order[box].push(id);
    return id;
  }
  // R11: a hidden empty pill with no work goes; the instruction is still a Reply's entry point.
  function sweep(ctx, box) {
    const s = ctx.s;
    for (const id of [...s.order[box]]) {
      const p = s.pills[id];
      const keepInstruction = p.role === 'instruction' && !s.order[box].some(x => x !== id && s.pills[x]?.role === 'instruction');
      if (id !== s.shown[box] && p.phase === 'writing' && !p.text.trim() && !p.work.length && !keepInstruction && !p.meta?.summary) {
        s.order[box] = s.order[box].filter(x => x !== id); delete s.pills[id];
      }
    }
  }
  function show(ctx, box, id) { ctx.s.shown[box] = id; sweep(ctx, box); }
  function showFresh(ctx, box) { const id = newPill(ctx, box); show(ctx, box, id); return id; }
  // R12: every open box shows a pill.
  function ensureShown(ctx, box) {
    const s = ctx.s, id = s.shown[box], list = s.order[box];
    if (id && list.includes(id)) return id;
    if (list.length) { show(ctx, box, list[list.length - 1]); return s.shown[box]; }
    const fresh = showFresh(ctx, box);
    if (s.boxes[box].kind === 'reply') s.pills[fresh].role = 'instruction';
    return fresh;
  }
  function ensureInstruction(ctx, box) {
    const s = ctx.s;
    if (s.boxes[box].kind !== 'reply' || s.order[box].some(id => s.pills[id].role === 'instruction')) return;
    const current = s.pills[s.shown[box]];
    const source = current.text || current.work.length || current.role || current.sendId || current.meta?.summary ? newPill(ctx, box) : current.id;
    s.pills[source].role = 'instruction';
  }
  // An ordinary note writer keeps its one shown pill. Cuts queue behind that
  // writer; a through writer closes at admission and follows the usual fresh rule.
  const noteWriting = (s, p) => s.boxes[p.box].kind === 'note' && p.work.some(j => j.kind === 'write' && !j.through);
  // R2 and R3: the sole answer to where the next words go. The recorder owns no destination.
  function pillForWords(ctx) {
    const s = ctx.s, box = front(s), id = ensureShown(ctx, box);
    if (!FROZEN.has(s.pills[id].phase) || noteWriting(s, s.pills[id])) return id;
    const fresh = showFresh(ctx, box);
    ctx.notes.push('The ' + name(s, id) + ' is frozen; a fresh ' + name(s, fresh) + ' takes the new words.');
    return fresh;
  }
  const target = (s, box) => s.boxes[box].kind === 'main' ? s.selected : s.boxes[box].to;
  function enqueue(ctx, p, job) { p.work.push({ id: 'j' + ctx.s.nextJob++, ...job }); }
  const joinedBy = (s, id) => Object.values(s.pills).some(p => p.work.some(j => j.kind === 'send' && j.parts?.includes(id)));

  function cut(ctx, why) {
    const s = ctx.s, r = s.recorder;
    if (r.mode !== 'recording' || (!r.heard.trim() && !r.audio)) return null;
    const pill = pillForWords(ctx), n = s.nextChunk++;
    // The shell holds the PCM, not another text or destination. `audio` is prototype input
    // for pure walkthroughs; a real recorder reports only the presence of buffered frames.
    s.chunks[n] = { n, pill, audio: r.heard.trim(), status: 'transcribing', text: null, doubted: null };
    r.heard = ''; r.audio = false;
    enqueue(ctx, s.pills[pill], { kind: 'chunk', n, stage: 'waiting' });
    ctx.effects.push({ do: 'transcribe', chunk: n, pill });
    ctx.notes.push('Chunk ' + n + ' is cut (' + why + ') and stamped with the ' + name(s, pill) + '.');
    return n;
  }
  function beforeFrontChange(ctx, why) { if (ctx.s.recorder.mode === 'recording') cut(ctx, why); }

  // R4: exactly one ordered work list per pill. Transcription can return out of order;
  // only the head of this list may append words or start a provider/writer/Send.
  // @beacon[
  //   id=opc-pane@composerPump,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Advances one pill's ordered work list: lands a ready chunk at the end and starts its Refine, joins Reply contributor pills into one Send while recording structured quote/dan replySegments from each pill's prefix and Dan words (never text parsing; post-join edits invalidate quoted segments to []), or starts a Refine/structure/writer job, taking each job's base as it starts. When the list drains in a box whose surface opts in (ctx.backgroundStructure, the /m main box), a pill with chunk words landed since its last structure pass queues one background structure pass; chunks cut meanwhile wait behind it. No timer.,
  // ]
  function pump(ctx, id) {
    const s = ctx.s;
    for (;;) {
      const p = s.pills[id]; if (!p) return;
      const job = p.work[0];
      if (!job) {
        if (p.phase === 'waiting' && !joinedBy(s, id)) p.phase = 'writing';
        // The background pass: a box whose surface opts in structures its pill once every chunk that
        // landed since the last pass has drained (an empty work list holds no cut, transcribing or
        // cleaning chunk). Chunks cut meanwhile queue behind it, so its base never goes stale under them.
        if (p.chunkedSinceStructure && p.phase === 'writing' && s.owner && s.order[p.box]?.includes(id) &&
            !joinedBy(s, id) && ctx.backgroundStructure?.(s.boxes[p.box])) {
          enqueue(ctx, p, { kind: 'structure', stage: 'queued', background: true });
          ctx.notes.push('Every chunk in the ' + name(s, id) + ' is in; its background structure pass starts.');
          continue;
        }
        return;
      }
      if (job.kind === 'chunk') {
        if (job.stage === 'cleaning') return;
        const c = s.chunks[job.n];
        if (!c || c.status !== 'ready') return;
        if (!c.text) {
          p.work.shift(); delete s.chunks[job.n];
          ctx.notes.push('Chunk ' + job.n + ': no speech heard; nothing added.');
          continue;
        }
        const before = p.text.replace(/\s+$/, ''), prefix = before ? before + '\n\n' : '';
        setText(p, prefix + c.text);
        p.chunkedSinceStructure = true; // in-memory only (never in the snapshot): a reload starts nothing
        job.stage = 'cleaning'; job.base = p.text;
        job.region = root.opcRefineCore.passage(p.text, prefix.length, p.text.length);
        job.passage = job.region.transcription;
        ctx.effects.push({ do: 'run', pill: id, job: 'chunk', jobId: job.id });
        ctx.notes.push('Chunk ' + job.n + ' lands in the ' + name(s, id) + '; its chunk Refine starts.');
        return;
      }
      if (job.kind === 'send') {
        if (job.stage === 'sending') return;
        // A Reply joins only after every contributing pill has finished its own list.
        // Moving an already-running chunk to another pill would lose its callback owner.
        if (job.parts) {
          if (job.parts.some(x => s.pills[x]?.work.length)) return;
          const contributors = [p, ...job.parts.map(id => s.pills[id]).filter(Boolean)];
          const sources = contributors.flatMap(x => x.meta?.sources || []);
          const segments = [];
          let hasQuote = false, invalidated = false;
          for (const x of contributors) {
            if (x.meta?.submitted) {
              if (Array.isArray(x.meta.replySegments)) {
                if (!x.meta.replySegments.length) invalidated = true;
                for (const seg of x.meta.replySegments) {
                  if (seg?.kind === 'quote') hasQuote = true;
                  segments.push(clone(seg));
                }
              } else if (x.text.trim()) {
                segments.push({ kind: 'dan', text: x.text.trim() });
              }
            } else {
              const pre = String(x.meta?.prefix || '').trim();
              const words = x.text.trim();
              if (pre) { hasQuote = true; segments.push({ kind: 'quote', text: pre }); }
              if (words) segments.push({ kind: 'dan', text: words });
            }
          }
          const sections = contributors.map(x => x.meta?.submitted ? x.text : (x.meta?.prefix || '') + x.text.trim());
          setText(p, sections.filter(Boolean).join('\n\n---\n\n'));
          p.meta = { kind: 'words', submitted: true, sources, ...(invalidated ? { replySegments: [] } : hasQuote ? { replySegments: segments } : {}) };
          for (const part of job.parts) {
             const x = s.pills[part]; if (!x) continue;
            s.order[x.box] = s.order[x.box].filter(y => y !== x.id); delete s.pills[x.id];
          }
          delete job.parts;
        }
        // R5: only one Send on its way per page. The next one's head remains queued.
        if (s.sendingNow && s.sendingNow !== id) return;
        if (ctx.sendBlocked) { job.stage = 'admission'; return; }
        // Confirmed note Delete is an empty Save. Capture every preceding job's
        // completed words in the existing Undo exactly when this Send can start.
        if (job.empty && s.boxes[p.box].kind === 'note') {
          if (p.text !== '') { p.undo = p.text; setText(p, ''); }
          delete job.empty;
        }
        if (!p.text.trim() && !kindOf(s, p.box).allowEmpty) {
          p.work.shift(); p.phase = 'writing'; p.to = null;
          ctx.notes.push('The ' + name(s, id) + ' had nothing to ' + kindOf(s, p.box).verb + '; it is back to writing.');
          continue;
        }
        // R7: the shell supplies crypto.randomUUID; tests may inject a deterministic source.
        if (!p.sendId) p.sendId = ctx.sendId ? ctx.sendId() : 'm' + s.nextSend++;
        job.stage = 'sending'; p.phase = 'sending'; s.sendingNow = id;
        ctx.effects.push({ do: 'run', pill: id, job: 'send', jobId: job.id, to: clone(p.to), sendId: p.sendId });
        ctx.notes.push('The ' + name(s, id) + ' is on its way to ' + destination(p.to) + '.');
        return;
      }
      if (job.kind === 'refine' && job.reuseClean && p.meta?.cleanedVersion === (p.version || 0)) {
        p.work.shift(); continue;
      }
      if (job.kind === 'refine' && job.reuseClean && !p.text.trim()) { p.work.shift(); continue; }
      if (job.stage === 'running') return;
      job.stage = 'running'; job.base = p.text;
      if (job.kind === 'structure') delete p.chunkedSinceStructure; // any pass covers every chunk landed so far
      if (job.kind === 'refine') {
        job.region = root.opcRefineCore.passage(p.text, job.selectionStart, job.selectionEnd, job.afterBreak);
        job.passage = job.region.transcription;
      }
      ctx.effects.push({ do: 'run', pill: id, job: job.kind, jobId: job.id });
      return;
    }
  }
  function startNextSend(ctx) {
    const s = ctx.s;
    for (const id of Object.keys(s.pills)) {
      if (s.sendingNow) return;
      const j = s.pills[id].work[0];
      if (j && j.kind === 'send' && ['queued', 'admission'].includes(j.stage)) pump(ctx, id);
    }
  }
  function closeBoxNow(ctx, box, sending) {
    const s = ctx.s;
    s.stack = s.stack.filter(x => x !== box);
    for (const id of [...s.order[box]]) {
      const p = s.pills[id];
      if (p.phase === 'writing' && !p.text.trim() && !p.work.length && !p.meta?.summary) {
        s.order[box] = s.order[box].filter(x => x !== id); delete s.pills[id];
      }
    }
    if (!s.order[box].includes(s.shown[box])) s.shown[box] = s.order[box][0] || null;
    ctx.notes.push('The ' + s.boxes[box].title + ' closes' + (sending ? '; its work continues in the background.' : '; its words stay.'));
  }
  function removeFromBox(ctx, id) {
    const s = ctx.s, p = s.pills[id];
    s.order[p.box] = s.order[p.box].filter(x => x !== id);
    if (s.shown[p.box] === id) {
      s.shown[p.box] = null;
      if (s.stack.includes(p.box)) ensureShown(ctx, p.box);
    }
  }
  // R3 and R6: freeze, capture the tap's destination, move the box on immediately.
  function beginSend(ctx, id, opts = {}) {
    const s = ctx.s, p = s.pills[id], kind = kindOf(s, p.box);
    if (FROZEN.has(p.phase)) return 'The ' + name(s, id) + ' is already ' + p.phase + '.';
    if (!kind.allowEmpty && !p.text.trim() && !p.work.some(j => j.kind === 'chunk')) return 'There is nothing to ' + kind.verb + '.';
    if (['sub', 'new', 'boom'].includes(s.boxes[p.box].kind) && p.sendId && opts.to !== undefined) {
      const keys = s.boxes[p.box].kind === 'boom' ? ['handle', 'answerAgent', 'researchAgent']
        : ['name', 'sub', 'runtime', 'opening', 'defaultOpening', 'agent', 'model', 'effort'];
      const choices = to => JSON.stringify(keys.map(key => to?.[key] ?? null));
      if (choices(p.to) !== choices(opts.to)) { p.sendId = null; p.to = null; }
    }
    // An uncertain retry is the same Send, including its destination, not a new message
    // with the same id to whichever Manager happens to be selected after a reload.
    if (!p.sendId) p.to = clone(opts.to === undefined ? target(s, p.box) : opts.to);
    delete p.finishOnly; // an ordinary explicit Send is still usable after refused chunk cleanup
    p.phase = 'waiting'; p.note = '';
    if (opts.refineFirst) enqueue(ctx, p, { kind: 'refine', stage: 'queued', continuation: true,
      selectionStart: opts.selectionStart, selectionEnd: opts.selectionEnd, afterBreak: !!opts.afterBreak });
    enqueue(ctx, p, { kind: 'send', stage: 'queued', ...(opts.parts ? { parts: opts.parts } : {}),
      ...(opts.empty && s.boxes[p.box].kind === 'note' ? { empty: true } : {}) });
    if (kind.closes) { if (s.stack.includes(p.box)) closeBoxNow(ctx, p.box, true); }
    else if (s.shown[p.box] === id) showFresh(ctx, p.box);
    pump(ctx, id);
    return null;
  }
  // Reply's non-instruction pills go as one reply, with --- between them.
  function sendPill(ctx, id, opts) {
    const s = ctx.s;
    let p = s.pills[id];
    if (s.boxes[p.box].kind === 'reply' && !FROZEN.has(p.phase) && !p.sendId) {
      const parts = s.order[p.box].map(x => s.pills[x]).filter(x => x.role !== 'instruction' && x.phase === 'writing' &&
        x.meta?.ticked !== false && !x.meta?.unread && (x.text.trim() || x.work.length));
      if (parts.length) {
        p = parts[0];
        for (const x of parts.slice(1)) {
          x.phase = 'waiting';
        }
        opts = { ...opts, parts: parts.slice(1).map(x => x.id) };
        show(ctx, p.box, p.id);
      }
    }
    return beginSend(ctx, p.id, opts);
  }
  function beginWrite(ctx, p, opts) {
    const s = ctx.s;
    p.phase = 'waiting'; p.note = ''; p.to = clone(opts.to ?? target(s, p.box) ?? 'the block writer');
    if (opts.refineFirst) enqueue(ctx, p, { kind: 'refine', stage: 'queued', continuation: true, afterBreak: !!opts.afterBreak, reuseClean: !!opts.reuseClean,
      selectionStart: opts.selectionStart, selectionEnd: opts.selectionEnd });
    enqueue(ctx, p, { kind: 'write', stage: 'queued', mode: opts.mode || 'short', through: !!opts.through });
    if (s.boxes[p.box].kind === 'note') {
      if (opts.through && s.stack.includes(p.box)) closeBoxNow(ctx, p.box, true);
    } else if (s.shown[p.box] === p.id) {
      const fresh = showFresh(ctx, p.box);
      ctx.notes.push('The ' + name(s, p.id) + ' is frozen; a fresh ' + name(s, fresh) + ' takes the new words.');
    }
    pump(ctx, p.id);
  }

  // @beacon[
  //   id=opc-pane@composerReduce,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=The one pure composer reducer for every box pill recorder chunk and work list. Reply Plus preserves older source; writers advance to separate meanwhile words, and a stopped RA&B -> Send gap focuses the first empty block pill with stopped/did-not-send wording. Cancelling a joined Reply Refine releases sibling parts and aborts their continuation Refines. Take-back fills still-open known boxes from current words without restoring deleted pills. Note writing queues cuts and through closes at admission. One Undo empty Save recoverable Delete captured choices retained ids acknowledgement isolation and desktop admission keep their owners. backgroundStructure(box) names the boxes whose drained chunks start one background structure pass (the /m main box). No automatic reload work or alternate words store.,
  // ]
  function reduce(state, e, { sendId, sendBlocked = false, backgroundStructure = null } = {}) {
    const s = clone(state), ctx = { s, notes: [], effects: [], sendId, sendBlocked, backgroundStructure }, r = s.recorder;
    const no = (refused, ask = null) => ({ state, effects: [], notes: [], refused, ask });
    const pillOf = id => s.pills[id] || null;
    if (!s.owner && !WORLD.has(e.type)) return no('The pills are open in another tab. Take them back to write here.');
    switch (e.type) {
      case 'receive': {
        const box = e.box || 'main';
        if (!s.boxes[box]) return no('That box is not registered.');
        const id = newPill(ctx, box), p = s.pills[id];
        p.text = String(e.text || ''); p.sendId = e.sendId || null; p.to = clone(e.to ?? null);
        if (e.send) {
          const why = beginSend(ctx, id, { to: e.to });
          if (why) return no(why);
        }
        break;
      }
      case 'type': {
        const p = pillOf(e.pill); if (!p) return no('No such pill.');
        if (FROZEN.has(p.phase)) return no('This pill is ' + p.phase + '; use ✕ Cancel send while it waits.');
        setText(p, e.text); break;
      }
      case 'annotate': {
        const p = pillOf(e.pill); if (!p) return no('No such pill.');
        p.meta = { ...p.meta, ...clone(e.meta || {}) }; break;
      }
      case 'boxMeta': {
        const b = s.boxes[e.box]; if (!b) return no('No such box.');
        b.meta = { ...b.meta, ...clone(e.meta || {}) }; break;
      }
      case 'refine': {
        const p = pillOf(e.pill); if (!p) return no('No such pill.');
        if (FROZEN.has(p.phase)) return no('This pill is ' + p.phase + '.');
        if (!p.text.trim()) return no('Nothing to refine.');
        p.note = '';
        enqueue(ctx, p, { kind: 'refine', stage: 'queued', selectionStart: e.selectionStart, selectionEnd: e.selectionEnd, afterBreak: !!e.afterBreak, ...(e.continuation ? { continuation: true } : {}) });
        pump(ctx, p.id); break;
      }
      case 'cancelRefine': {
        const p = pillOf(e.pill), job = p?.work[0];
        if (!job || !['refine', 'chunk'].includes(job.kind) || !['running', 'cleaning'].includes(job.stage)) return no('Nothing is refining on this pill.');
        ctx.effects.push({ do: 'abort', jobId: job.id });
        p.work.shift();
        if (job.kind === 'chunk') delete s.chunks[job.n];
        for (const owner of Object.values(s.pills)) {
          if (owner.id !== p.id && !owner.work.some(j => j.kind === 'send' && j.parts?.includes(p.id))) continue;
          const parts = owner.work.filter(j => j.kind === 'send').flatMap(j => j.parts || []);
          owner.work = owner.work.filter(j => !['send', 'write'].includes(j.kind) && !j.continuation);
          owner.phase = 'writing'; if (!owner.sendId) owner.to = null;
          for (const id of parts) {
            const q = s.pills[id]; if (!q) continue;
            if (q.work[0]?.continuation && q.work[0].kind === 'refine' && q.work[0].stage === 'running') {
              ctx.effects.push({ do: 'abort', jobId: q.work[0].id }); q.work.shift();
            }
            q.work = q.work.filter(j => !j.continuation);
            if (q.phase === 'waiting') q.phase = 'writing';
          }
        }
        p.note = 'Refine cancelled; words kept. Nothing sent.';
        ctx.notes.push(p.note); pump(ctx, p.id); startNextSend(ctx); break;
      }
      case 'structure': {
        const p = pillOf(e.pill); if (!p) return no('No such pill.');
        if (FROZEN.has(p.phase)) return no('This pill is ' + p.phase + '.');
        if (e.send && front(s) === p.box && s.shown[p.box] === p.id) beforeFrontChange(ctx, 'Structure and Send');
        if (!p.text.trim() && !p.work.length) return no('Nothing to structure.');
        p.note = '';
        enqueue(ctx, p, { kind: 'structure', stage: 'queued' });
        if (e.send) { const why = sendPill(ctx, p.id, { to: e.to }); if (why) return no(why); }
        else pump(ctx, p.id);
        break;
      }
      case 'undo': {
        const p = pillOf(e.pill); if (!p) return no('No such pill.');
        if (FROZEN.has(p.phase)) return no('This pill is ' + p.phase + '.');
        if (p.undo == null) return no('Nothing to undo.');
        const was = p.text; setText(p, p.undo); p.undo = was; break;
      }
      case 'plus': {
        const box = e.box || front(s), cur = pillOf(s.shown[box]);
        if (!kindOf(s, box).multi) return no('This box holds one text; it has no ＋.');
        const buffered = front(s) === box && r.mode === 'recording' && (r.audio || r.heard.trim());
        if (s.boxes[box].kind !== 'reply' && cur && cur.phase === 'writing' && !cur.text.trim() && !cur.work.length && cur.role !== 'instruction' && !buffered) return no('The box already shows an empty pill.');
        if (front(s) === box) beforeFrontChange(ctx, '＋');
        if (s.boxes[box].kind === 'reply') {
          const empty = s.order[box].map(id => s.pills[id]).find(p => p.role === 'instruction' &&
            p.phase === 'writing' && !p.text.trim() && !p.work.length);
          if (empty) show(ctx, box, empty.id);
          else s.pills[showFresh(ctx, box)].role = 'instruction';
        } else showFresh(ctx, box);
        break;
      }
      case 'tapPill': {
        const p = pillOf(e.pill); if (!p || !s.order[p.box].includes(p.id)) return no('That pill is not in a strip.');
        if (s.shown[p.box] === p.id) return no('The box already shows that pill.');
        if (front(s) === p.box) beforeFrontChange(ctx, 'a pill tap');
        show(ctx, p.box, p.id); break;
      }
      case 'delete': {
        const p = pillOf(e.pill); if (!p || !s.order[p.box].includes(p.id)) return no('That pill is not in a strip.');
        if (FROZEN.has(p.phase)) return no('This pill is ' + p.phase + '; cancel its Send first.');
        const buffered = front(s) === p.box && s.shown[p.box] === p.id && r.mode === 'recording' && (r.audio || r.heard.trim());
        // R10: the only confirmation. A cut not yet transcribed also holds words.
        if ((p.text.trim() || p.work.length || buffered) && !e.confirmed) {
          return no('A pill with words asks first.', 'Delete the ' + name(s, p.id) + ' (' + words(p.text) + ' words' + (p.work.length || buffered ? ', more on the way' : '') + ')?' +
            (p.text.trim() ? '\n\n' + p.text.trim().slice(0, 240) : ''));
        }
        if (front(s) === p.box && s.shown[p.box] === p.id) beforeFrontChange(ctx, '✕');
        if (s.bin && s.pills[s.bin]) {
          for (const c of Object.values(s.chunks)) if (c.pill === s.bin) delete s.chunks[c.n];
          delete s.pills[s.bin];
        }
        removeFromBox(ctx, p.id); s.bin = p.id; break;
      }
      case 'restore': {
        if (!s.bin || !s.pills[s.bin]) return no('The bin is empty.');
        const p = s.pills[s.bin]; s.bin = null; s.order[p.box].push(p.id);
        if (s.stack.includes(p.box)) {
          if (front(s) === p.box) beforeFrontChange(ctx, 'Restore');
          show(ctx, p.box, p.id);
        }
        break;
      }
      case 'openBox': {
        const id = e.box;
        if (id === 'main') return no('The main chat box is always open.');
        if (!s.boxes[id]) {
          s.boxes[id] = { id, kind: e.kind, title: e.title || KINDS[e.kind].label, to: e.to ?? null, ...(e.meta ? { meta: clone(e.meta) } : {}) };
          s.order[id] = []; s.shown[id] = null;
        }
        if (front(s) === id) return no('That box is already in front.');
        beforeFrontChange(ctx, 'a box opening');
        s.stack = s.stack.filter(x => x !== id).concat(id);
        const pid = ensureShown(ctx, id), b = s.boxes[id];
        // A background save/start or Reply writer does not stop later words on reopen.
        const replyWriter = b.kind === 'reply' && s.pills[pid].role === 'instruction' && s.pills[pid].work.some(j => j.kind === 'write');
        if ((!KINDS[b.kind].multi || replyWriter) && FROZEN.has(s.pills[pid].phase) && !noteWriting(s, s.pills[pid])) showFresh(ctx, id);
        ensureInstruction(ctx, id);
        break;
      }
      case 'closeBox': {
        const id = e.box || front(s);
        if (id === 'main') return no('The main chat box cannot close.');
        if (!s.stack.includes(id)) return no('That box is not open.');
        if (front(s) === id) beforeFrontChange(ctx, 'a box closing');
        closeBoxNow(ctx, id, false); break;
      }
      case 'record':
        if (r.mode !== 'off') return no('The microphone is already ' + r.mode + '.');
        for (const p of Object.values(s.pills)) delete p.finishOnly;
        r.mode = 'recording'; r.heard = ''; r.audio = false; r.starting = true;
        ctx.effects.push({ do: 'mic', what: 'start' }); break;
      case 'micReady':
        r.starting = false; break;
      case 'say':
        if (r.mode !== 'recording') return no('The microphone is ' + r.mode + '.');
        if (e.words) r.heard = (r.heard + ' ' + e.words).trim();
        if (e.audio) r.audio = true;
        break;
      case 'chunk':
        if (r.mode !== 'recording') return no('⏎ works while recording.');
        if (!cut(ctx, '⏎')) return no('Nothing has been recorded since the last cut.');
        break;
      case 'pause':
        if (r.mode !== 'recording') return no('Pause works while recording.');
        cut(ctx, '⏸'); r.mode = 'paused'; ctx.effects.push({ do: 'mic', what: 'pause' }); break;
      case 'resume':
        if (r.mode !== 'paused') return no('Resume works while paused.');
        r.mode = 'recording'; ctx.effects.push({ do: 'mic', what: 'resume' }); break;
      case 'finish': {
        if (r.mode === 'off') return no('Nothing is recording.');
        const n = cut(ctx, e.send ? '📤 Finish and send' : 'Finish');
        r.mode = 'off'; r.starting = false; ctx.effects.push({ do: 'mic', what: 'stop' });
        const id = n ? s.chunks[n].pill : s.shown[front(s)], p = s.pills[id];
        if (!p || FROZEN.has(p.phase) && !noteWriting(s, p)) break;
        const finishOnly = !!p.finishOnly; delete p.finishOnly;
        if (p.text.trim() || p.work.length) enqueue(ctx, p, { kind: 'structure', stage: 'queued' });
        if (e.send && !finishOnly && noteWriting(s, p)) {
          p.work.find(j => j.kind === 'write').through = true;
          p.to = clone(e.to === undefined ? target(s, p.box) : e.to);
          closeBoxNow(ctx, p.box, true);
        } else if (e.send && !finishOnly && e.write && p.role === 'instruction') beginWrite(ctx, p, { to: e.to, mode: 'short', refineFirst: true, reuseClean: true });
        else if (e.send && !finishOnly) { const why = sendPill(ctx, id, { to: e.to }); if (why) ctx.notes.push(why); }
        else {
          if (e.send && finishOnly) p.note += ' Finish only; nothing was sent. Tap Send when ready.';
          pump(ctx, id);
        }
        break;
      }
      case 'send': {
        const p = pillOf(e.pill); if (!p) return no('No such pill.');
        if (FROZEN.has(p.phase)) return no('This pill is already ' + p.phase + '.');
        if (front(s) === p.box && s.shown[p.box] === p.id) beforeFrontChange(ctx, 'Send');
        const why = sendPill(ctx, p.id, { to: e.to, refineFirst: !!e.refineFirst, afterBreak: !!e.afterBreak,
          selectionStart: e.selectionStart, selectionEnd: e.selectionEnd, empty: !!e.empty });
        if (why) return no(why);
        break;
      }
      case 'cancelSend': {
        const p = pillOf(e.pill); if (!p) return no('No such pill.');
        if (p.phase === 'sending') return no('It is already on its way.');
        if (p.phase !== 'waiting') return no('Nothing is waiting to send.');
        const parts = p.work.find(j => j.kind === 'send')?.parts || [];
        for (const j of p.work) if (j.kind === 'write') ctx.effects.push({ do: 'abort', jobId: j.id });
        p.work = p.work.filter(j => j.kind !== 'send' && j.kind !== 'write' && !(j.continuation && j.stage === 'queued'));
        for (const id of parts) if (s.pills[id]) s.pills[id].phase = 'writing';
        p.phase = 'writing'; if (!p.sendId) p.to = null; pump(ctx, p.id); break;
      }
      case 'write': {
        const p = pillOf(e.pill); if (!p) return no('No such pill.');
        const kind = s.boxes[p.box].kind;
        if (kind !== 'note' && (kind !== 'reply' || p.role !== 'instruction')) return no('The writer works on a note or Reply instruction.');
        if (FROZEN.has(p.phase)) return no('This pill is already waiting.');
        if (front(s) === p.box && s.shown[p.box] === p.id) beforeFrontChange(ctx, '✍️');
        beginWrite(ctx, p, e); break;
      }
      case 'select': s.selected = e.manager ?? null; break;
      case 'heard': {
        const c = s.chunks[e.chunk];
        if (!c || c.status !== 'transcribing') return no('That chunk is not waiting for its words.');
        c.status = 'ready'; c.text = e.text || ''; c.doubted = e.doubted || null;
        pump(ctx, c.pill); break;
      }
      case 'heardFailed': {
        const c = s.chunks[e.chunk];
        if (!c || c.status !== 'transcribing') return no('That chunk is not being transcribed.');
        c.status = 'failed'; break;
      }
      case 'retryChunk': {
        const c = s.chunks[e.chunk];
        if (!c || c.status !== 'failed') return no('That chunk has not failed.');
        c.status = 'transcribing'; ctx.effects.push({ do: 'transcribe', chunk: c.n, pill: c.pill }); break;
      }
      case 'discardChunk': {
        const c = s.chunks[e.chunk];
        if (!c || c.status !== 'failed') return no('Only a failed chunk can be discarded.');
        const p = s.pills[c.pill];
        if (p) p.work = p.work.filter(j => !(j.kind === 'chunk' && j.n === c.n));
        delete s.chunks[c.n]; if (p) pump(ctx, p.id); break;
      }
      case 'jobDone':
      case 'jobFailed': {
        const p = pillOf(e.pill), job = p && p.work[0];
        if (!job || !['cleaning', 'running', 'sending'].includes(job.stage) || (e.jobId && e.jobId !== job.id)) return no('That job is no longer running on this pill.');
        const ok = e.type === 'jobDone'; p.work.shift();
        if (job.kind === 'chunk' || job.kind === 'refine') {
          if (ok && p.text === job.base) {
            const cleanPrefix = !job.region.start || p.meta?.cleanedVersion === (p.version || 0) - (job.kind === 'chunk' ? 1 : 0);
            p.undo = p.text;
            const { start, end } = job.region;
            setText(p, p.text.slice(0, start) + e.result + p.text.slice(end));
            if (cleanPrefix && end === job.base.length) p.meta = { ...p.meta, cleanedVersion: p.version || 0 };
          } else {
            p.note = ok ? 'The Refine result did not apply; words kept.' : 'Refine failed: ' + (e.reason || 'no result') + ' · words kept.';
            ctx.notes.push(p.note);
            if (job.kind === 'chunk' && r.mode !== 'off') p.finishOnly = true;
            for (const owner of Object.values(s.pills)) {
              if (owner.id !== p.id && !owner.work.some(j => j.kind === 'send' && j.parts?.includes(p.id))) continue;
              const sends = owner.work.filter(j => j.kind === 'send'), parts = sends.flatMap(j => j.parts || []);
              owner.work = owner.work.filter(j => !['send', 'write'].includes(j.kind) && !j.continuation);
              owner.phase = 'writing'; if (!owner.sendId) owner.to = null;
              if (job.kind === 'chunk' && sends.length) owner.note = p.note + ' Finish only; nothing was sent. Tap Send when ready.';
              for (const id of parts) if (s.pills[id]?.phase === 'waiting') s.pills[id].phase = 'writing';
            }
          }
          if (job.kind === 'chunk') delete s.chunks[job.n];
        } else if (job.kind === 'structure') {
          if (ok && p.text === job.base) {
            const { edits } = root.opcStructure.plan(p.text, e.result);
            if (edits.length) {
              const note = p.note, clean = p.meta?.cleanedVersion === (p.version || 0);
              p.undo = p.text; setText(p, root.opcStructure.apply(p.text, edits).text);
              if (clean) p.meta = { ...p.meta, cleanedVersion: p.version || 0 };
              p.note = note; // formatting does not turn a refused cleanup's Finish into a successful Send
            }
          } else ctx.notes.push('The structure result did not apply; the words stay.');
        } else if (job.kind === 'write' && s.boxes[p.box].kind === 'note') {
          const applied = ok && typeof e.result === 'string' && p.text === job.base;
          if (applied) {
            p.undo = p.text; setText(p, e.result);
            if (job.through) enqueue(ctx, p, { kind: 'send', stage: 'queued' });
          } else {
            p.note = ok && typeof e.result === 'string' ? 'The note writer result did not apply; words kept.'
              : 'The note writer failed: ' + (e.reason || 'no usable text') + ' · words kept.';
            ctx.notes.push(p.note);
          }
          if (!applied || !job.through) { p.phase = 'writing'; if (!p.sendId) p.to = null; }
        } else if (job.kind === 'write') {
          if (ok) {
            const available = s.pills[s.shown[p.box]];
            const laterWords = available && available.id !== p.id && (available.text.trim() || available.work.length);
            const reuse = available && available.role !== 'instruction' && available.phase === 'writing' && !available.text.trim() && !available.work.length;
            const made = (e.result || []).map((block, index) => {
              const id = index === 0 && reuse ? available.id : newPill(ctx, p.box), made = s.pills[id];
              made.text = typeof block === 'string' ? block : block.text;
              made.role = 'block';
              made.meta = { ...clone(typeof block === 'string' ? {} : block.meta || {}),
                sources: [{ pill: p.id, version: p.version || 0 }] };
              return id;
            });
            const rest = s.order[p.box].filter(x => !made.includes(x));
            let at = rest.indexOf(p.id) + 1; while (at < rest.length && s.pills[rest[at]].role === 'block') at++;
            rest.splice(at, 0, ...made); s.order[p.box] = rest;
            const gap = job.through && !laterWords ? made.find(id => !s.pills[id].text.trim()) : null;
            if (gap) show(ctx, p.box, gap);
            else if (made.length && s.stack.includes(p.box) && !laterWords) show(ctx, p.box, made[0]);
            if (job.through && made.length && !laterWords && made.every(id => s.pills[id].text.trim())) {
              for (const id of made) if (s.pills[id].meta) delete s.pills[id].meta.unread;
              sendPill(ctx, made[0], { to: p.to });
            } else if (job.through) {
              p.note = laterWords ? 'RA&B → Send stopped and did not send: your later words stay in their own pill. The blocks wait for your Send.'
                : 'RA&B → Send stopped and did not send: a block still needs your words. Nothing was sent.';
              ctx.notes.push(p.note);
            }
          } else {
            p.note = 'The block writer failed: ' + (e.reason || 'no result') + ' · the instruction stays.';
            ctx.notes.push(p.note);
          }
          if (!p.work.length) { p.phase = 'writing'; p.to = null; }
        } else if (job.kind === 'send') {
          s.sendingNow = null;
          if (ok) {
            s.recent = [{ id: p.id, color: p.color, box: p.box, to: p.to, sendId: p.sendId, already: !!e.result?.already }].concat(s.recent).slice(0, 5);
            if (s.boxes[p.box].kind === 'reply') {
              for (const x of s.order[p.box].map(id => s.pills[id]).filter(x => x.role === 'instruction' && !x.work.length)) {
                const sources = p.meta?.sources;
                const stillNeeded = s.order[p.box].some(id => id !== p.id && s.pills[id]?.meta?.sources?.some(source =>
                  source.pill === x.id && source.version === (x.version || 0)));
                if (!stillNeeded && (!sources || sources.some(source => source.pill === x.id && source.version === (x.version || 0)))) {
                  removeFromBox(ctx, x.id); delete s.pills[x.id];
                }
              }
            }
            removeFromBox(ctx, p.id); delete s.pills[p.id];
            if (s.bin === p.id) s.bin = null;
          } else {
            p.phase = 'failed'; p.note = e.reason || 'not acknowledged';
            p.work = p.work.filter(j => j.kind !== 'send');
          }
          startNextSend(ctx); break;
        }
        if (job.kind !== 'write' && !p.work.length && p.phase === 'waiting' && !joinedBy(s, p.id)) p.phase = 'writing';
        pump(ctx, p.id); startNextSend(ctx); break;
      }
      case 'sendAdmission':
        startNextSend(ctx); break;
      case 'reload':
        return { state: fromSnapshot(snapshot(s)), effects: [{ do: 'save' }], notes: ['Words restored; nothing runs by itself. In-flight chunks do not land after reload.'], refused: null, ask: null };
      case 'otherTab':
        s.owner = false; r.mode = 'off'; r.heard = ''; r.audio = false; r.starting = false; break;
      case 'takeBack':
        if (s.owner) return no('This tab already owns the pills.');
        s.owner = true;
        for (const box of s.stack) { ensureShown(ctx, box); ensureInstruction(ctx, box); }
        break;
      default: return no('Unknown action ' + e.type + '.');
    }
    // R11 also runs after asynchronous work: a silent cut can leave an empty pill
    // whose view was changed while its packet was still on the way.
    for (const box of Object.keys(s.boxes)) sweep(ctx, box);
    ctx.effects.push({ do: 'save' });
    return { state: s, effects: ctx.effects, notes: ctx.notes, refused: null, ask: null };
  }

  // @beacon[
  //   id=opc-pane@composerSnapshot,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=The composer's one detached snapshot. Keeps words Undo destination saved send id and Reply section/source metadata with box order shown pills and the one bin. No work audio recorder session or old storage format is persisted.,
  // ]
  function snapshot(s) {
    const pills = Object.values(s.pills).map(p => ({ id: p.id, box: p.box, color: p.color, role: p.role, text: p.text, undo: p.undo,
      phase: p.phase, to: p.to, sendId: p.sendId, note: p.note, ...(p.meta ? { meta: p.meta } : {}), ...(p.version ? { version: p.version } : {}) }));
    const boxes = { main: s.boxes.main }; for (const p of pills) boxes[p.box] = s.boxes[p.box];
    return clone({ v: 1, pills, boxes, order: s.order, shown: s.shown, bin: s.bin, nextPill: s.nextPill, nextSend: s.nextSend, selected: s.selected });
  }
  function fromSnapshot(snap) {
    const s = initial({ selected: snap.selected });
    s.pills = {}; s.order = {}; s.shown = {}; s.boxes = {};
    for (const [id, b] of Object.entries(snap.boxes)) { s.boxes[id] = clone(b); s.order[id] = []; s.shown[id] = null; }
    for (const p of snap.pills) {
      const q = { ...clone(p), work: [] };
      if (q.phase === 'waiting') { q.phase = 'writing'; if (!q.sendId) q.to = null; q.note = 'It was waiting when the page reloaded. Tap Send again.'; }
      if (q.phase === 'sending') { q.phase = 'failed'; q.note = 'It may have arrived. Send again uses the same saved id.'; }
      s.pills[q.id] = q;
    }
    for (const [box, ids] of Object.entries(snap.order)) s.order[box] = ids.filter(id => s.pills[id]);
    s.bin = snap.bin && s.pills[snap.bin] ? snap.bin : null;
    s.nextPill = snap.nextPill; s.nextSend = snap.nextSend;
    for (const [box, id] of Object.entries(snap.shown)) if (s.order[box]?.includes(id)) s.shown[box] = id;
    ensureShown({ s, notes: [], effects: [] }, 'main');
    return s;
  }
  function jobWords(s, p, j) {
    if (j.kind === 'chunk') {
      const c = s.chunks[j.n];
      if (j.stage === 'cleaning') return '✨ cleaning chunk ' + j.n;
      if (c?.status === 'failed') return '↻ chunk ' + j.n + ' failed (tap ↻; the rest waits)';
      if (c?.status === 'ready') return 'chunk ' + j.n + ' is back, waiting its turn';
      return '🎙 chunk ' + j.n + ' transcribing';
    }
    if (j.kind === 'refine') return j.stage === 'running' ? '✨ Refine running' : 'Refine';
    if (j.kind === 'structure') return (j.stage === 'running' ? '🧱 structure pass running' : 'structure pass') + (j.background ? ' (between chunks)' : '');
    if (j.kind === 'write') {
      const writer = s.boxes[p.box].kind === 'note' ? 'note writer' : 'block writer';
      return j.stage === 'running' ? '✍️ ' + writer + ' running' : writer;
    }
    if (j.kind === 'send' && j.stage === 'admission') return 'send (waits for the earlier Send; one at a time)';
    if (j.kind === 'send' && s.sendingNow && s.sendingNow !== p.id) return 'send (waits: another pill is on its way; one at a time)';
    return KINDS[s.boxes[p.box].kind].verb;
  }
  function status(s, id) {
    const p = s.pills[id]; if (!p) return '';
    if (p.phase === 'sending') return '→ On its way to ' + destination(p.to) + '…';
    if (p.phase === 'failed') return '! Not sent: ' + p.note;
    const [head, ...rest] = p.work;
    const then = rest.length ? ' · then ' + rest.map(j => jobWords(s, p, j)).join(' → ') : '';
    if (p.phase === 'waiting') return '📤 Waiting to ' + (p.to === 'the block writer' ? 'write blocks' : KINDS[s.boxes[p.box].kind].verb + ' to ' + destination(p.to)) +
      (head ? ': now ' + jobWords(s, p, head) : '') + then;
    return !head ? p.note || (p.text.trim() ? 'Writing · nothing in the background' : 'Empty') : jobWords(s, p, head) + then;
  }
  function recorderLine(s) {
    const r = s.recorder, id = s.shown[front(s)], p = s.pills[id];
    const where = p && FROZEN.has(p.phase) ? 'a fresh pill (the ' + name(s, id) + ' is ' + p.phase + ')' : 'the ' + name(s, id);
    return (r.mode === 'off' ? 'Off · the next recording writes into ' : r.mode === 'paused' ? 'Paused (▶ PAUSED) · on ▶, words go to ' : 'Recording · words go to ') + where + '.';
  }
  const legal = (s, e) => !reduce(s, e).refused;
  root.ComposerCore = Object.freeze({ initial, reduce, snapshot, fromSnapshot, status, recorderLine, legal, name, front, KINDS, COLORS });
  if (typeof module === 'object' && module.exports) module.exports = root.ComposerCore;
})(typeof globalThis !== 'undefined' ? globalThis : this);
