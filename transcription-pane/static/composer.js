/* The composer's thin IO shell. Surface adapters supply context and delivery, not
 * stores, queues or Send state. The top page owns it; same-origin frames borrow it.
 */
(function (root) {
  'use strict';
  const KEY = 'pane_composer_v1';
  const CUTS = new Set(['plus', 'tapPill', 'delete', 'restore', 'openBox', 'closeBox', 'chunk', 'pause', 'finish', 'send', 'structure', 'write']);
  const copy = x => JSON.parse(JSON.stringify(x));
  function freeze(value) {
    if (value && typeof value === 'object' && !Object.isFrozen(value)) {
      Object.freeze(value); for (const child of Object.values(value)) freeze(child);
    }
    return value;
  }

  // @beacon[
  //   id=opc-pane@createComposer,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=One page's composer shell: nonblocking snapshot writes precede effects; one tab token, recorder and surface adapter set own work. Forwards backgroundStructure and autoPlan adapter flags into core.reduce, routes plan jobs to adapter.plan, forwards plan/selectedById/submittedPayload onto jobContext, and exposes planTrigger/invalidatePlan/togglePlanPill. Cancel and lost ownership invalidate callbacks; only explicit adapter acknowledgement removes Send words.,
  // ]
  function create(options = {}) {
    const core = options.core || root.ComposerCore, win = options.window || root;
    const storage = options.storage === undefined ? win.localStorage : options.storage;
    const uuid = options.uuid || (() => win.crypto.randomUUID());
    const now = options.now || (() => new Date().toISOString());
    const notice = options.notice || (() => {});
    const owner = uuid(), subscribers = new Set(), adapters = new Map(Object.entries(options.adapters || {}));
    const audio = new Map(), pending = new Set(), controllers = new Map(), log = [];
    let state, epoch = 0, destroyed = false, eventNumber = 0, recorder = options.recorder || null;
    let saving = false, lastStorageError = null, claimed = false;
    let admission = null, admissionWait = null;

    function stored() {
      const raw = storage?.getItem(KEY);
      return raw ? JSON.parse(raw) : null;
    }
    function load() {
      try {
        const saved = stored();
        return saved?.snapshot ? core.fromSnapshot(saved.snapshot) : core.initial({ selected: options.selected ?? null });
      } catch (error) {
        notice('Composer storage could not be read: ' + error.message + '. This page can still write.', true);
        return core.initial({ selected: options.selected ?? null });
      }
    }
    state = freeze(load());
    function persist() {
      if (!state.owner || destroyed || saving) return;
      saving = true;
      try {
        storage?.setItem(KEY, JSON.stringify({ v: 1, owner, snapshot: core.snapshot(state) }));
        if (!storage) throw new Error('browser storage is unavailable');
        lastStorageError = null; claimed = true;
      } catch (error) {
        options.storageFailure?.({kind: 'composer snapshot', key: KEY, error: error.message});
        if (lastStorageError !== error.message) {
          lastStorageError = error.message;
          notice('Composer words remain on this page, but could not be saved for reload: ' + error.message, true);
        }
      } finally { saving = false; }
    }
    const adapterFor = box => adapters.get(box.id) || adapters.get(box.kind) || {};
    function updateView(fn) {
      try { fn(state); }
      catch (error) { notice('Composer view could not update: ' + (error?.message || error), true); }
    }
    function publish() { for (const fn of subscribers) updateView(fn); }
    // What a finished text job did to its pill, by the reducer's own rule (it applies only while the pill
    // still holds job.base): changed, unchanged (applied, the same words came back), dropped or failed,
    // with the passage and answer lengths. Counts and states only, never words.
    function jobOutcome(event, out, before) {
      if (out.refused || !['jobDone', 'jobFailed'].includes(event.type)) return null;
      const was = before.pills[event.pill], job = was?.work[0];
      if (!job || !['chunk', 'refine', 'structure', 'plan'].includes(job.kind)) return null;
      if (job.kind === 'plan') {
        const outcome = event.type === 'jobFailed' ? 'failed' : 'planned';
        const blocks = Array.isArray(event.result?.plan?.blocks) ? event.result.plan.blocks.length
          : Array.isArray(event.result?.blocks) ? event.result.blocks.length : null;
        return [job.background ? 'background-plan' : 'plan', outcome, typeof job.base === 'string' ? job.base.length : null, blocks];
      }
      const outcome = event.type === 'jobFailed' ? 'failed' : was.text !== job.base ? 'dropped'
        : (state.pills[event.pill]?.version || 0) !== (was.version || 0) ? 'changed' : 'unchanged';
      return [job.background ? 'background-structure' : job.kind, outcome, typeof job.passage === 'string' ? job.passage.length : null,
        typeof event.result === 'string' ? event.result.length : Array.isArray(event.result) ? event.result.length : null];
    }
    function trace(event, out, before) {
      const pill = event.pill || before.shown[core.front(before)], p = state.pills[pill] || before.pills[pill];
      // Never copy a destination object: it can also carry opening words or
      // surface settings. Only these non-secret identity fields enter the log.
      const to = p?.to, target = to?.origin || to?.row || to?.manager || to?.target || to;
      const destination = target && typeof target === 'object' ? Object.fromEntries(
        ['backend', 'source', 'executionId', 'sessionId', 'uuid', 'session', 'role', 'scope']
          .filter(key => typeof target[key] === 'string').map(key => [key, target[key]])) : null;
      const outcome = jobOutcome(event, out, before);
      log.push({ n: ++eventNumber, at: now(), event: event.type, pill: pill || null, box: p?.box || core.front(state),
        mode: state.recorder.mode, phase: p?.phase || null, work: p?.work.map(j => [j.kind, j.stage]) || [],
        destination, refused: !!out.refused, ...(outcome ? { outcome } : {}) });
      if (log.length > 200) log.shift();
    }
    function observe(promise) {
      const work = Promise.resolve(promise).catch(error => notice('Composer effect failed: ' + (error?.message || error), true));
      pending.add(work); work.finally(() => pending.delete(work));
      return work;
    }
    function live(mine) { return !destroyed && epoch === mine && state.owner; }
    function watchAdmission(promise) {
      const waiting = () => Object.values(state.pills).some(p => p.work[0]?.kind === 'send' && p.work[0].stage === 'admission');
      if (!promise || promise === admissionWait || !waiting()) return;
      admissionWait = promise;
      const mine = epoch, resume = () => {
        if (admissionWait === promise) admissionWait = null;
        if (live(mine) && waiting()) dispatch({ type: 'sendAdmission' });
      };
      observe(Promise.resolve(promise).then(resume, resume));
    }
    function jobContext(effect, signal) {
      const p = state.pills[effect.pill], job = p?.work[0], box = p && state.boxes[p.box];
      if (!job || job.id !== effect.jobId) return null;
      return Object.freeze({ ...freeze({ pill: p.id, box: copy(box), text: p.text, job: copy(job), to: copy(p.to), sendId: p.sendId,
        ...(Array.isArray(p.meta?.replySegments) ? { replySegments: copy(p.meta.replySegments) } : {}),
        ...(p.meta?.plan ? { plan: copy(p.meta.plan) } : {}),
        ...(p.meta?.selectedById ? { selectedById: copy(p.meta.selectedById) } : {}),
        ...(p.meta?.submittedPayload ? { submittedPayload: copy(p.meta.submittedPayload) } : {}),
        doubted: job.kind === 'chunk' ? copy(state.chunks[job.n]?.doubted || null) : null }), signal });
    }
    function runJob(effect) {
      const controller = new AbortController(), context = jobContext(effect, controller.signal); if (!context) return;
      controllers.set(effect.jobId, controller);
      const mine = epoch, adapter = adapterFor(context.box);
      const kind = context.job.kind === 'chunk' ? 'refine' : context.job.kind;
      const current = () => live(mine) && state.pills[context.pill]?.work[0]?.id === context.job.id;
      observe(Promise.resolve().then(() => {
        if (!current()) return;
        return adapter[kind](context);
      }).then(result => {
        if (!current()) return;
        // This is the acknowledgement boundary, not mere completion of a fetch.
        // Each adapter proves and names its own receipt semantics.
        if (kind === 'send' && result?.acknowledged !== true) throw new Error(result?.reason || 'Delivery was not acknowledged; it may have arrived.');
        dispatch({ type: 'jobDone', pill: context.pill, jobId: context.job.id, result });
      }).catch(error => {
        if (current()) {
          notice((kind === 'send' ? 'Send failed or uncertain: ' : 'The ' + kind + ' stopped: ') + (error?.message || error) + ' · words kept.', true);
          dispatch({ type: 'jobFailed', pill: context.pill, jobId: context.job.id, reason: error?.message || String(error) });
        }
      }).finally(() => controllers.delete(effect.jobId)));
    }
    function transcribe(effect) {
      const mine = epoch;
      // cut() posts the worklet boundary synchronously, before any box changes again.
      // A retry already has its PCM; it never cuts the microphone a second time.
      const packet = audio.has(effect.chunk) ? audio.get(effect.chunk) : Promise.resolve(recorder.cut());
      audio.set(effect.chunk, packet);
      observe(Promise.resolve(packet).then(async body => {
        if (!live(mine)) return;
        if (!body) return { text: '' };
        return recorder.transcribe(body, { trace: traceHeader(effect.chunk) });
      }).then(reply => {
        if (live(mine)) dispatch({ type: 'heard', chunk: effect.chunk, text: reply?.text || '', doubted: reply?.doubted || null });
      }).catch(error => {
        if (!live(mine)) return;
        notice('Chunk ' + effect.chunk + ' did not come back: ' + (error?.message || error) + '. Tap ↻ to try it again.', true);
        dispatch({ type: 'heardFailed', chunk: effect.chunk });
      }));
    }
    function microphone(effect) {
      if (!recorder) return;
      const mine = epoch;
      try {
        const task = effect.what === 'start' ? recorder.start() : effect.what === 'resume' ? recorder.resume()
          : effect.what === 'pause' ? recorder.pause() : recorder.stop();
        if (effect.what === 'start' && !task?.then && live(mine)) dispatch({ type: 'micReady' });
        observe(Promise.resolve(task).then(() => {
          if (effect.what === 'start' && task?.then && live(mine)) dispatch({ type: 'micReady' });
        }).catch(error => {
          if (!live(mine)) return;
          notice('The microphone could not continue: ' + (error?.message || error), true);
          if (state.recorder.mode !== 'off') dispatch({ type: 'finish', send: false });
        }));
      } catch (error) {
        notice('The microphone could not continue: ' + (error?.message || error), true);
        if (state.recorder.mode !== 'off') dispatch({ type: 'finish', send: false });
      }
    }
    function effects(rows) {
      for (const effect of rows) {
        if (effect.do === 'run') runJob(effect);
        else if (effect.do === 'abort') controllers.get(effect.jobId)?.abort();
        else if (effect.do === 'transcribe') transcribe(effect);
        else if (effect.do === 'mic') microphone(effect);
      }
      for (const id of audio.keys()) if (!state.chunks[id]) audio.delete(id);
    }
    function loseOwnership() {
      if (!state.owner) return;
      epoch++;
      for (const controller of controllers.values()) controller.abort();
      state = freeze(core.reduce(state, { type: 'otherTab' }).state);
      audio.clear();
      if (recorder) observe(Promise.resolve(recorder.stop()).then(() => recorder.release?.()));
      publish();
    }
    function dispatch(event) {
      if (destroyed) return { state, effects: [], notes: [], refused: 'This composer has closed.', ask: null };
      const entering = epoch;
      if (state.owner && claimed) {
        try { const saved = stored(); if (saved?.owner && saved.owner !== owner) loseOwnership(); }
        catch (_) { /* An unavailable store does not stop editing or Send. */ }
      }
      // Until this page has saved its own claim, the loaded token can be a dead
      // pre-reload owner. Failed storage must not turn that token into a gate.
      // A real new claim still arrives through the storage-event owner below.
      if (epoch !== entering && ['heard', 'heardFailed', 'jobDone', 'jobFailed', 'micReady'].includes(event.type))
        return { state, effects: [], notes: [], refused: 'That callback belongs to the previous tab owner.', ask: null };
      // The engine owns only PCM. Mark buffered audio in the core before a cut, so the
      // reducer alone stamps the destination. No per-box recorder follows a draft.
      if (state.owner && state.recorder.mode === 'recording' && CUTS.has(event.type) && recorder?.hasAudio()) {
        state = freeze(core.reduce(state, { type: 'say', audio: true }).state);
      }
      const priorSend = admission?.();
      // The surface that owns a box's adapter decides backgroundStructure and autoPlan.
      const before = state, out = core.reduce(state, event, { sendId: uuid, sendBlocked: !!priorSend,
        backgroundStructure: box => adapterFor(box).backgroundStructure === true,
        autoPlan: box => adapterFor(box).autoPlan === true });
      if (!out.refused) state = freeze(out.state);
      trace(event, out, before);
      if (!out.refused && state.owner) persist(); // the saved send id precedes its first adapter call
      publish();
      if (!out.refused && state.owner) effects(out.effects);
      if (!out.refused && state.owner) watchAdmission(priorSend);
      return { ...out, state };
    }
    function capture(pill, supplied) {
      if (supplied !== undefined) return supplied;
      const p = state.pills[pill], box = p && state.boxes[p.box];
      return box ? adapterFor(box).capture?.() ?? (box.kind === 'main' ? state.selected : box.to) : null;
    }
    function traceHeader(chunk) {
      const c = state.chunks[chunk];
      const snapshot = { v: 1, chunk, chunkDraft: c?.pill || null, tries: 0, state: state.recorder.mode,
        box: state.shown[core.front(state)], rec: null, manager: null,
        queue: Object.values(state.chunks).slice(0, 12).map(c => [c.n, c.pill, c.status]), records: [],
        rows: log.slice(-24).map(row => [row.at.slice(11, 23), null, row.pill, row.pill, row.event,
          { mode: row.mode, phase: row.phase, work: row.work, destination: row.destination, refused: row.refused,
            ...(row.outcome ? { outcome: row.outcome } : {}) }]) };
      let text = encodeURIComponent(JSON.stringify(snapshot));
      while (text.length > 15000 && snapshot.rows.length) { snapshot.rows.shift(); text = encodeURIComponent(JSON.stringify(snapshot)); }
      return text;
    }
    function changed(event) {
      if (event.key !== KEY) return;
      try {
        // Storage events are queued tasks, so their old claim may already have
        // been superseded by this document's explicit take-back.
        let saved;
        try { saved = stored(); }
        catch (_) { saved = event.newValue ? JSON.parse(event.newValue) : null; }
        if (saved?.owner && saved.owner !== owner) loseOwnership();
      } catch (_) { /* A malformed storage event carries no ownership claim. */ }
    }
    win.addEventListener?.('storage', changed);
    persist(); // opening this page takes ownership; no old keys are read or removed
    const api = {
      state: () => state,
      subscribe(fn) { subscribers.add(fn); updateView(fn); return () => subscribers.delete(fn); },
      register(boxOrKind, adapter) { adapters.set(boxOrKind, adapter); return () => { if (adapters.get(boxOrKind) === adapter) adapters.delete(boxOrKind); }; },
      registerAdmission(pendingSend) { admission = pendingSend; },
      dispatch,
      receive(text, opts = {}) {
        const pill = 'p' + state.nextPill;
        return { ...dispatch({ type: 'receive', text, ...opts }), pill };
      },
      openBox: (box, kind, to, title, meta) => dispatch({ type: 'openBox', box, kind, to, title, meta }),
      annotate: (pill, meta) => dispatch({ type: 'annotate', pill, meta }),
      boxMeta: (box, meta) => dispatch({ type: 'boxMeta', box, meta }),
      closeBox: box => dispatch({ type: 'closeBox', box }),
      plus: box => dispatch({ type: 'plus', box }),
      tapPill: pill => dispatch({ type: 'tapPill', pill }),
      type: (pill, text) => dispatch({ type: 'type', pill, text }),
      delete(pill) {
        const out = dispatch({ type: 'delete', pill });
        if (!out.ask) return out;
        const confirm = options.confirm || win.confirm?.bind(win);
        return confirm?.(out.ask) ? dispatch({ type: 'delete', pill, confirmed: true }) : out;
      },
      restore: () => dispatch({ type: 'restore' }),
      undo: pill => dispatch({ type: 'undo', pill }),
      refine: (pill, scope = {}) => dispatch({ type: 'refine', pill, ...scope }),
      cancelRefine: pill => dispatch({ type: 'cancelRefine', pill }),
      planTrigger: pill => dispatch({ type: 'planTrigger', pill }),
      invalidatePlan: pill => dispatch({ type: 'invalidatePlan', pill }),
      togglePlanPill: (pill, blockId) => dispatch({ type: 'togglePlanPill', pill, blockId }),
      send: (pill, opts = {}) => dispatch({ type: 'send', pill, ...opts, to: capture(pill, opts.to) }),
      cancelSend: pill => dispatch({ type: 'cancelSend', pill }),
      write: (pill, opts = {}) => dispatch({ type: 'write', pill, ...opts, to: capture(pill, opts.to) }),
      record: () => dispatch({ type: 'record' }),
      pause: () => dispatch({ type: 'pause' }),
      resume: () => dispatch({ type: 'resume' }),
      chunk: () => dispatch({ type: 'chunk' }),
      finish(opts = {}) {
        const pill = state.shown[core.front(state)];
        const p = state.pills[pill], box = p && state.boxes[p.box];
        const action = opts.send && box ? adapterFor(box).finishAction?.(p) || {} : {};
        return dispatch({ type: 'finish', ...opts, ...action, ...(opts.send ? { to: capture(pill, opts.to) } : {}) });
      },
      select: manager => dispatch({ type: 'select', manager }),
      retryChunk: chunk => dispatch({ type: 'retryChunk', chunk }),
      discardChunk: chunk => dispatch({ type: 'discardChunk', chunk }),
      takeBack() {
        if (state.owner && claimed) {
          try { const saved = stored(); if (saved?.owner && saved.owner !== owner) loseOwnership(); }
          catch (_) { /* Unavailable storage does not become a new ownership gate. */ }
        }
        if (state.owner) return dispatch({ type: 'takeBack' });
        const open = state.stack, latest = load();
        epoch++; audio.clear(); claimed = false;
        state = freeze({ ...latest, owner: false, stack: open.filter(box => latest.boxes[box]) });
        return dispatch({ type: 'takeBack' });
      },
      status: pill => core.status(state, pill),
      recorderLine: () => core.recorderLine(state),
      storageError: () => lastStorageError,
      diagnostics: () => copy(log),
      traceHeader,
      async settled() { while (pending.size) await Promise.all([...pending]); },
      async destroy() {
        if (state.owner && state.recorder.mode !== 'off') api.finish({ send: false });
        await api.settled();
        destroyed = true; epoch++;
        await recorder?.destroy?.();
        win.removeEventListener?.('storage', changed); subscribers.clear(); audio.clear();
      },
    };
    if (!recorder && options.makeRecorder) recorder = options.makeRecorder(api);
    if (!recorder && root.opcDictation?.engine) recorder = root.opcDictation.engine({
      ...options.audio, notice, awake: options.awake,
      onStop: () => { if (state.recorder.mode !== 'off') return api.finish({ send: false }); },
      onCut: () => { if (state.recorder.mode === 'recording') api.chunk(); },
      beforePlayback: () => { if (state.recorder.mode !== 'off') return api.finish({ send: false }); },
    });
    return Object.freeze(api);
  }
  let pageComposer = null;
  function get(options) {
    try { if (root.parent && root.parent !== root && root.parent.opcComposer) return root.parent.opcComposer.get(options); }
    catch (_) { /* A standalone frame is another tab owner, not a cross-origin bridge. */ }
    return pageComposer || (pageComposer = create(options));
  }
  root.opcComposer = Object.freeze({ create, get, KEY });
  if (typeof module === 'object' && module.exports) module.exports = root.opcComposer;
})(typeof globalThis !== 'undefined' ? globalThis : this);
