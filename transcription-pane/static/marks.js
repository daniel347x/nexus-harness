// The marks layer in the browser: the one client of /api/marks/<kind> (server.py _marks_route, marks.py KINDS), shared by
// the phone (/m) and the desktop viewer. Its declarative inventory — each kind's shape, key prefixes and what its failure
// note calls it, plus the page cadence and the two batch sizes — comes from the one App metadata payload
// (app-metadata.js, GET /api/app/metadata) at each public method's entry, never at load (the page boot loader must be able
// to finish first), and this file keeps no fallback copy of it. Only behavior stays here: the five client-side hooks.
// Kind-agnostic otherwise: the route comes from the kind's name. Two shapes share one ordered core (openKind): a sharded
// kind (round-reads) addresses one conversation's document by any stamped item key in it (`of=`), so pages never build or
// parse a key (a read without watching, peek, names the conversation by the session key the page already holds:
// `session=`); a single-document kind (view-saved, item-tags, and the marks that predate the layer: stars, showcase,
// bookmarks, session-notes, view-roots, model-choices) is one permanent document of valued entries, read whole. One
// refresh cadence for the page (every metadata cadence_ms while the page, and any frame it sits in, is shown, with `rev`;
// on becoming visible; and each own write's reply). A read asked during a GET shares that turn's follow-up; a superseded
// GET stays outstanding and cannot repaint. A late reply cannot repaint over a newer one. A failed read keeps the last
// good document, says so once on the host's status line and reports its kind's status as `error`, so no surface can
// present that document as current — never an empty success, never a quiet poll. Only a 404 makes a kind gone.
// recoverRead asks the server to bypass its stat witness. Writes stay usable unless the kind is gone.
// Operations keep their captured owner through watch changes. A later kind is a declaration in the server's KINDS, not a
// new client.
(function () {
  'use strict';
  const kinds = new Map();
  // The one App metadata payload, read at a public method's entry: never at load, and never copied into a fallback here.
  function appMetadata() {
    const holder = globalThis.opcAppMetadata;
    if (!holder || typeof holder !== 'object') throw new Error('marks.js: app metadata is not loaded; app-metadata.js must run before any marks consumer');
    const payload = typeof holder.get === 'function' ? holder.get() : holder;
    if (!payload || typeof payload !== 'object' || !payload.marks || typeof payload.marks !== 'object') throw new Error('marks.js: app metadata carries no marks descriptors');
    return payload;
  }
  // The page's polling cadence and the server's two batch limits, from the same payload marks.py declares.
  function limits() {
    const marks = appMetadata().marks;
    return {cadence: marks.cadence_ms, batch: marks.batch_limit, documents: marks.document_batch_limit};
  }
  // The key grammars the server declares for its entity kinds (marks.py ENTITY), part of the client's metadata surface.
  // Keys stay accepted by their declared prefixes, as they always were; nothing here imposes a second key validator.
  function entityPatterns() {
    return {...appMetadata().marks.entity_patterns};
  }
  // The five client-side code hooks, keyed by the kind names the server declares. Behavior never travels as metadata.
  // Each kind's key prefixes and failure label come from the payload; only these projections stay code.
  const HOOKS = Object.freeze({
    'view-saved': { project(value, current) {
      // A note command overlays its current saved copy, not its wire fields. Only the server stamps times.
      if (Object.keys(value).every(field => ['text', 'note', 'base', 'operationId', 'retry', 'parts'].includes(field))
          && ('text' in value || 'note' in value)) {
        return current ? {...current, note: value.text ?? value.note} : null;
      }
      const {whole, ...entry} = value;  // whole is transport intent, never saved-entry state
      return entry;
    }},
    'session-notes': { project(value, current) {
      if (value && typeof value === 'object' && ('text' in value || 'note' in value)
          && Object.keys(value).every(field => ['text', 'note', 'base', 'operationId', 'retry', 'parts'].includes(field))) {
        const note = value.text ?? value.note;
        return note ? {...(current || {}), note} : null;
      }
      return value;
    }},
    'item-favorites': { project(value, current) {
      // A command paints the entry the page should show until the reply. starred is client-only.
      if (!value || typeof value !== 'object') return current || null;
      if (value.starred === true) {
        const base = current && current.starred !== false ? current : (current || {});
        return {...base, starred: true, pending: true};
      }
      if (value.starred === false) {
        if (value.note === '' || !current || !current.note) return null;
        const next = {...current, starred: false};
        delete next.pending;
        return next;
      }
      // A note command does not change the row until the reply. An in-flight save must leave the
      // rounds queue where it was; the editor's Saving line is the pending signal.
      if ('text' in value || 'note' in value) return current || null;
      return current || null;
    }, writeBody(_op, chunk) {
      const key = chunk.keys[0];
      return {schemaVersion: 1, key, ...chunk.set[key]};
    }, normalize(data) {
      if (!data || data.entries || data.unchanged || !data.stars) return data;
      const entries = {};
      for (const [key, entry] of Object.entries(data.stars)) if (entry && typeof entry === 'object') entries[key] = {...entry, starred: true};
      for (const [key, entry] of Object.entries(data.retainedNoted || {})) if (entry && typeof entry === 'object' && !entries[key]) entries[key] = {...entry, starred: false};
      return {...data, entries, retainedNotes: data.retainedNotes || {}, retainedNoted: data.retainedNoted || {}};
    }},
    'model-choices': { project(value, current) {
      const next = {...(current || {pinned: false})};
      if ('pinned' in value) next.pinned = value.pinned;
      if (value.used) {
        next.usedAt = Date.now() / 1000;
        if (value.variant) next.variant = value.variant; else delete next.variant;
      }
      // Every other plain field a command carries (saved, or one a later page adds) stays on the projected entry;
      // pinned, used and variant keep their own handling above.
      for (const [field, entry] of Object.entries(value)) {
        if (field === 'pinned' || field === 'used' || field === 'variant') continue;
        next[field] = entry;
      }
      return next;
    }},
    // Shared item and saved-view tags (item-tags.js): partial commands project the same stored shape. An entity's
    // add/remove lists apply to its tag list, tags sets it whole (Undo), and an emptied list leaves no entry; a tag's
    // name or colour overlays its entry. Only the server stamps created.
    'item-tags': { project(value, current) {
      if (!value || typeof value !== 'object') return current || null;
      if (Array.isArray(value.tags)) return value.tags.length ? {tags: [...value.tags]} : null;
      if ('add' in value || 'remove' in value) {
        const gone = new Set(value.remove || []), tags = (current?.tags || []).filter(id => !gone.has(id));
        for (const id of value.add || []) if (!tags.includes(id)) tags.push(id);
        return tags.length ? {tags} : null;
      }
      return {...(current || {}), ...value};
    }},
  });
  // One kind's metadata descriptor plus its code hooks; a kind the payload does not declare is a loud error, never a default.
  function descriptor(name) {
    const declared = appMetadata().marks.kinds?.[name];
    if (!declared || typeof declared !== 'object') throw new Error('marks.js: app metadata declares no mark kind ' + JSON.stringify(String(name)));
    return {shape: declared.shape, prefix: [].concat(declared.prefixes || []), what: declared.what, ...(HOOKS[name] || {})};
  }
  let timer = null;
  const REJECTED = [400, 403, 404, 405, 413];

  async function call(url, init) {
    const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', ...init});
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = {error: 'unreadable reply'}; }
    if (!response.ok) { const e = new Error(data.error || 'HTTP ' + response.status); e.status = response.status; e.code = data.status; e.data = data; throw e; }
    return data;
  }
  // A read or write failure line for the host page's own status surface (Dan, 2026-11-21: no floating marks banner):
  // /m's notice() (Status messages, the red ⋯), the sessions frame's notice() under the list, View's own note line.
  // Set globalThis.opcMarksNote = fn after load; without it the console keeps the reason. No floating toast anywhere.
  function showNote(text) { hostNote(text, true); }
  function hostNote(text, error) {
    const fn = globalThis.opcMarksNote;
    if (typeof fn === 'function') { try { fn(text, error); return; } catch (_) { /* the host's line, never ours */ } }
    try { console.warn('marks: ' + text); } catch (_) { /* no console */ }
  }
  const valid = value => value && typeof value === 'object' && typeof value.read === 'boolean' && Number.isFinite(value.at);
  // The read rule of one conversation's round-reads, watched or peeked alike: an explicit entry wins, else unread from
  // since on, read before it or when since or the time is unknown.
  function readRule(entries, since, key, time) {
    const entry = entries.get(key);
    if (entry) return entry.read;
    return !(Number.isFinite(since) && Number.isFinite(time) && time >= since);
  }
  const failed = e => ({ok: false, status: e.status || 0, data: e.data || null, error: e.message || 'unknown error'});
  const classify = e => REJECTED.includes(e.status) ? 'rejected' : 'uncertain';

  // One read lane per kind. A read asked while a GET is already in flight is not answered by that earlier GET:
  // the calls of one turn share one follow-up, launched without waiting for the earlier GET to settle. The earlier
  // GET stays outstanding (it is not aborted) and is fenced when it lands: it cannot clear the newer read, launch or
  // settle the newer waiters, mark the kind unavailable, or advance the fence. A reply adopts only when it still owns
  // the lane, its ticket is still the newest, and no own write has answered since it started. Anything else is
  // discarded, so a late reply cannot repaint.
  function scheduleRead(lane, {recover = false, fields = null} = {}) {
    if (lane.gone || !lane.canRead()) return Promise.resolve({ok: false, status: lane.gone ? 404 : 0, data: null, error: '', adopted: false});
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    const job = {recover: !!recover, fields: fields || null, resolve};
    if (lane.inflight) {
      const fresh = !lane.queued;
      if (fresh) lane.queued = {recover: false, fields: null, waiters: []};
      lane.queued.waiters.push(resolve);
      if (job.recover) { lane.queued.recover = true; lane.queued.fields = job.fields; }
      else if (job.fields && !lane.queued.recover) lane.queued.fields = job.fields;
      // After this turn, so a synchronous burst shares the one follow-up, and without waiting for the GET in flight.
      if (fresh) Promise.resolve().then(() => launchFollowUp(lane));
      return promise;
    }
    launchRead(lane, job);
    return promise;
  }
  function launchFollowUp(lane) {
    const queued = lane.queued;
    if (!queued) return;
    lane.queued = null;
    if (lane.gone || !lane.canRead()) {
      const missed = {ok: false, status: lane.gone ? 404 : 0, data: null, error: '', adopted: false};
      for (const wait of queued.waiters) wait(missed);
      return;
    }
    // Replaces lane.inflight. The GET already in flight is superseded, not aborted, and stays outstanding.
    launchRead(lane, {recover: queued.recover, fields: queued.fields, resolve: ok => { for (const wait of queued.waiters) wait(ok); }});
  }
  function launchRead(lane, job) {
    job.seq = ++lane.readSeq;
    job.seen = lane.writes;
    job.gen = lane.generation;
    job.scope = lane.scope();
    lane.inflight = job;
    const query = lane.query(job);
    lane.fetch(lane.route + (query ? '?' + query : '')).then(
      data => finishRead(lane, job, {ok: true, data}),
      error => finishRead(lane, job, {ok: false, error}));
  }
  function finishRead(lane, job, result) {
    const ownsLane = lane.inflight === job;
    if (ownsLane) lane.inflight = null;
    // A superseded GET must not take the newer read's follow-up or clear its inflight.
    const queued = ownsLane ? lane.queued : null;
    if (ownsLane) lane.queued = null;
    const current = ownsLane && job.seq >= lane.adoptedSeq && job.seen === lane.writes && job.gen === lane.generation && job.scope === lane.scope();
    let adopted = false;
    if (current && result.ok) {
      lane.adoptedSeq = job.seq;
      adopted = lane.onRead(result.data, job) !== false;
    } else if (current && !result.ok) {
      lane.adoptedSeq = job.seq;
      lane.onReadError(result.error, job);
    }
    const answer = result.ok
      ? {ok: true, status: 200, data: result.data, error: '', adopted}
      : {ok: false, status: result.error.status || 0, data: result.error.data || null, error: result.error.message || 'unknown error', adopted: false};
    job.resolve(answer);
    if (queued && !lane.gone && lane.canRead()) {
      const follow = {recover: queued.recover, fields: queued.fields, resolve: ok => { for (const wait of queued.waiters) wait(ok); }};
      launchRead(lane, follow);
    } else if (queued) {
      const missed = {ok: false, status: lane.gone ? 404 : 0, data: null, error: '', adopted: false};
      for (const wait of queued.waiters) wait(missed);
    }
  }

  // One operation lane. Chunks, captured previous values and the owner stay with the operation; watch changes which
  // generation may paint, never which operation may finish. A lost acknowledgement is reconciled once against the
  // captured shard. No resend loop.
  function deliver(lane, op, strategy) {
    if (lane.running.has(op)) return lane.running.get(op);
    const gen = lane.generation;
    const chunks = op.chunks.filter(chunk => chunk.state !== 'confirmed');
    strategy.optimistic(op, chunks, gen);
    const run = lane.chain.then(async () => {
      op.state = 'inFlight';
      let lastData = null;
      try {
        for (const chunk of chunks) {
          chunk.state = 'inFlight'; chunk.attempts++; chunk.error = null;
          let data = null;
          try {
            data = await lane.fetch(lane.route, {method: 'POST', headers: {'Content-Type': 'application/json'},
              body: JSON.stringify(strategy.body(op, chunk))});
            if (!strategy.accept(data, op, chunk)) throw new Error(strategy.unreadable);
            chunk.state = 'confirmed'; chunk.disposition = 'confirmed';
          } catch (e) {
            chunk.error = e.message || 'unknown error';
            chunk.state = classify(e);
            chunk.disposition = chunk.state === 'uncertain' ? 'uncertain' : 'confirmed';
            if (chunk.state === 'uncertain') {
              const proved = await strategy.reconcile(op, chunk);
              if (proved) { chunk.state = 'confirmed'; chunk.disposition = 'confirmed'; chunk.reconciled = true; data = proved; }
            }
            strategy.onError(e, op, chunk);
          }
          if (chunk.state === 'confirmed') strategy.retireChunk(op, chunk);
          if (chunk.state === 'confirmed' && !op.committedChunks.includes(chunk.index)) op.committedChunks.push(chunk.index);
          if (data && strategy.paintable(data, op)) { lastData = data; strategy.paint(data, gen, op, chunk); }
          if (chunk.state !== 'confirmed') break;
        }
      } finally {
        strategy.finish(op, chunks, gen, lastData);
        lane.running.delete(op);
      }
      return op;
    });
    lane.chain = run.catch(() => false);
    lane.running.set(op, run);
    return run;
  }

  function chunksOf(changes, size) {
    const keys = Object.keys(changes), chunks = [];
    for (let i = 0; i < keys.length; i += size) {
      const part = Object.freeze(keys.slice(i, i + size));
      chunks.push({index: chunks.length, keys: part,
        set: Object.freeze(Object.fromEntries(part.map(key => [key, changes[key]]))),
        state: 'queued', disposition: null, attempts: 0, error: null});
    }
    return chunks;
  }

  // @beacon[
  //   id=opc-pane@opcMarks.openKind,
  //   slice_labels=opc-pane,opc-marks,opc-rounds,opc-app-surface,
  //   kind=ast,
  //   comment=The one ordered marks core for both client forms; the kind's descriptor (shape, key prefixes, failure label and batch size) arrives hydrated from the App metadata payload, never from a fallback here. Item favourites assemble revisioned pages within one existing read job and adopt only the complete same-revision document; a moved revision restarts the assembly and a superseded job stops fetching. The unchanged envelope and every existing adoption fence stay in place. A read asked during a GET shares one follow-up launched without waiting for the earlier GET; the superseded GET cannot repaint clear the newer lane settle its waiters or advance the fence. A failed read keeps the last good document only as last-good, reports its kind as error and says so once on the host's status line; only a 404 makes the kind gone, and a check after an unsettled write that cannot be made is said too. Keyed replies without a list leave status entries and the order fence alone. Failed writes reread without rev; recoverRead bypasses the stat witness. Operations keep their captured owner chunks and previous values through watch changes.,
  // ]
  function openKind(name, spec) {
    const sharded = spec.shape === 'sharded';
    const route = '/api/marks/' + encodeURIComponent(name);
    const entries = new Map(), pending = new Map(), listeners = new Set();
    const prefixes = [].concat(spec.prefix || []);
    const lane = {
      route, entries, pending, gone: false, writes: 0, generation: 0, readStatus: 'loading', available: false,
      readSeq: 0, adoptedSeq: 0, inflight: null, queued: null, chain: Promise.resolve(), running: new WeakMap(),
      of: null, session: null, since: null, revision: null, extras: {}, lastError: '', lastReceived: true, lastNoteSave: null,
      sent: 0, latestSend: 0, lastOp: null,
      scope: () => sharded ? lane.session : '',
      canRead: () => sharded ? !!lane.of : true,
      fetch: call,
    };
    const copy = value => value === null || value === undefined ? null : JSON.parse(JSON.stringify(value));
    const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
    const fits = key => typeof key === 'string' && key.length > 0 && key.length <= 512 && (!prefixes.length || prefixes.some(p => key.startsWith(p)));
    const sessionOf = key => typeof key === 'string' && key.startsWith('item:') && key.lastIndexOf('@') > 5 ? key.slice(5, key.lastIndexOf('@')) : null;
    const mine = key => !!lane.session && sessionOf(key) === lane.session;
    let sequence = 0;
    const operationPrefix = globalThis.crypto?.randomUUID?.() || Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
    function emit() { for (const fn of [...listeners]) { try { fn(); } catch (e) { console.error('marks listener', e); } } }
    function markGone() {
      lane.gone = true; lane.available = false; lane.readStatus = 'unavailable';
      entries.clear(); pending.clear(); emit();
    }
    // A read that failed is not the same fact as a read that never happened: the kind says `error` until a read
    // succeeds, keeps the last good document only as the last good one, and the host's status line hears about the
    // change once, with the server's own words. Nothing here calls the old list current.
    function noteReadFailure(error) {
      if (lane.gone) return;
      const message = (error && error.message) || 'unknown error';
      const first = lane.readStatus !== 'error';
      lane.readStatus = 'error';
      emit();
      if (first) showNote(spec.what + ' could not be read (' + message + ') — the last list is shown and is not current');
    }
    function applyDocument(key, value) {
      const next = value === null ? null : spec.project ? spec.project(copy(value), entries.get(key)) : copy(value);
      if (next === null) entries.delete(key); else entries.set(key, next);
    }
    function adoptDocument(data) {
      if (!object(data?.entries)) return false;
      lane.revision = typeof data.revision === 'string' ? data.revision : null;
      const {schemaVersion, kind: _kind, revision: _revision, entries: _entries, opened, status, error,
        outcome, current, keptVersionId, snapshotRevision, noteSaves, unchanged, operation, uncached, ...rest} = data;
      lane.extras = rest;
      entries.clear();
      for (const [key, value] of Object.entries(data.entries)) if (fits(key) && object(value)) entries.set(key, value);
      for (const [key, commands] of pending) for (const command of commands) applyDocument(key, command.value);
      return true;
    }
    function applyRead(key, value) { if (value === null) entries.delete(key); else entries.set(key, {read: value, at: Date.now() / 1000}); }
    function adoptShard(data) {
      if (data?.session !== lane.session) return false;
      lane.since = Number.isFinite(data.since) ? data.since : null;
      lane.revision = typeof data.revision === 'string' ? data.revision : null;
      entries.clear();
      for (const [key, value] of Object.entries(data.reads || {})) if (mine(key) && valid(value)) entries.set(key, {read: value.read, at: value.at});
      for (const [key, commands] of pending) if (mine(key)) applyRead(key, commands[commands.length - 1].changes[key]);
      return true;
    }
    function acceptRead(data) {
      const first = !lane.available;
      if (data.unchanged) { lane.available = true; lane.readStatus = 'ok'; if (first) emit(); return true; }
      const adopted = sharded ? adoptShard(data) : adoptDocument(spec.normalize ? spec.normalize(data) : data);
      if (!adopted) { noteReadFailure(new Error('the reply carried no readable list')); return false; }
      lane.available = true; lane.readStatus = 'ok'; emit(); return true;
    }
    lane.query = job => {
      const params = new URLSearchParams();
      if (sharded && lane.of) params.set('of', lane.of);
      if (job.fields) for (const [key, value] of Object.entries(job.fields)) if (value !== undefined && value !== null) params.set(key, value);
      if (job.recover) params.set('uncached', '1');
      else if (!job.fields && lane.revision) params.set('rev', lane.revision);
      return params.toString();
    };
    if (name === 'item-favorites') {
      // Keep the whole walk inside launchRead's one job. finishRead remains the sole adoption owner.
      lane.fetch = async (initial, init) => {
        if (init?.method && init.method !== 'GET') return call(initial, init);
        const job = lane.inflight;
        let url = initial, assembled = null;
        for (;;) {
          let page = await call(url);
          if (lane.inflight !== job || job.seen !== lane.writes || job.gen !== lane.generation || job.scope !== lane.scope())
            return page;  // finishRead's unchanged fence refuses this superseded or pre-write answer.
          if (page?.unchanged) return page;
          page = spec.normalize ? spec.normalize(page) : page;
          if (!object(page?.entries)) throw new Error('unreadable item favourites page');
          if (!assembled || assembled.revision !== page.revision) {
            assembled = {...page, entries: {...page.entries}, retainedNotes: {...(page.retainedNotes || {})},
              retainedNoted: {...(page.retainedNoted || {})}};
          } else {
            Object.assign(assembled.entries, page.entries);
            Object.assign(assembled.retainedNotes, page.retainedNotes || {});
            Object.assign(assembled.retainedNoted, page.retainedNoted || {});
          }
          assembled.nextAfter = page.nextAfter || null;
          if (!assembled.nextAfter) return assembled;
          const params = new URLSearchParams(initial.split('?')[1] || '');
          params.delete('uncached'); // The first page already performed the deliberate fresh read.
          params.set('rev', page.revision);
          params.set('after', assembled.nextAfter);
          url = route + '?' + params;
        }
      };
    }
    lane.onRead = data => acceptRead(data);
    lane.onReadError = (error, job) => {
      const keyed = job.fields && Object.keys(job.fields).length;
      // A 404 for a keyed lookup answers that key; a 404 for the list makes the kind gone.
      if (error.status === 404 && !keyed) { markGone(); return; }
      if (error.status === 404) return;
      noteReadFailure(error);
    };
    function refresh() { return scheduleRead(lane, {}); }
    function recoverRead(fields) { return scheduleRead(lane, {recover: true, fields: fields || null}); }
    function operation(owner, changes, size) {
      const keys = Object.keys(changes);
      const committed = [];
      const op = {kind: name, entity: sharded ? owner : null, session: owner, operationId: operationPrefix + ':' + (++sequence),
        keys: Object.freeze(keys), set: Object.freeze({...changes}), chunks: chunksOf(changes, size),
        previousValues: null, committedChunks: committed, completedChunks: committed,
        state: 'queued', disposition: 'confirmed', ok: false};
      lane.lastOp = op;
      return op;
    }
    const isReceipt = value => typeof value?.operationId === 'string' && typeof value?.session === 'string' &&
      Array.isArray(value.chunks) && value.previousValues && typeof value.previousValues === 'object';

    if (sharded) {
      function explicit(key) { const entry = entries.get(key); return entry ? {read: entry.read, at: entry.at} : null; }
      function watch(ofKey) {
        const next = sessionOf(ofKey);
        if (next === lane.session) { if (next) lane.of = ofKey; return; }
        lane.generation++; lane.of = next ? ofKey : null; lane.session = next; lane.since = null; lane.revision = null; entries.clear();
        if (next) { lane.readStatus = 'loading'; startCadence(); void refresh(); }
      }
      function retire(command, keys) {
        for (const key of keys) {
          const rest = (pending.get(key) || []).filter(token => token !== command);
          if (rest.length) pending.set(key, rest); else pending.delete(key);
        }
      }
      const strategy = {
        unreadable: 'unreadable read-state acknowledgement',
        optimistic(op, chunks, gen) {
          const changes = Object.fromEntries(chunks.flatMap(chunk => Object.entries(chunk.set)));
          const command = {changes};
          op._command = command;
          op._before = new Map(Object.keys(changes).map(key => [key, entries.get(key) || null]));
          for (const key of Object.keys(changes)) {
            pending.set(key, [...(pending.get(key) || []), command]);
            if (mine(key)) applyRead(key, changes[key]);
          }
          if (op.session === lane.session) { lane.writes++; emit(); }
        },
        body: (op, chunk) => ({schemaVersion: 1, session: op.session, set: chunk.set}),
        accept: (data, op) => data?.session === op.session && data.reads && typeof data.reads === 'object',
        async reconcile(op, chunk) {
          try {
            const data = await call(route + '?' + new URLSearchParams({of: chunk.keys[0]}));
            if (data?.session === op.session && data.reads && chunk.keys.every(key => chunk.set[key] === null
              ? !Object.prototype.hasOwnProperty.call(data.reads, key)
              : valid(data.reads[key]) && data.reads[key].read === chunk.set[key])) return data;
          } catch (e) {
            // The one check could not be made. The change stays uncertain, and the failure is said rather than
            // returned as a bare "not proven": a reader must be able to tell the two apart.
            showNote(spec.what + ': the check after an unsettled write failed (' + ((e && e.message) || 'unknown error') + ') — the change stays uncertain');
          }
          return null;
        },
        onError() {},
        retireChunk: (op, chunk) => retire(op._command, chunk.keys),
        paintable: (data, op) => data?.session === op.session && data.reads && typeof data.reads === 'object',
        paint(data, gen, op) {
          if (gen === lane.generation && op.session === lane.session) { lane.writes++; if (adoptShard(data)) { lane.available = true; lane.readStatus = 'ok'; emit(); } }
        },
        finish(op, chunks, gen, lastData) {
          const changes = Object.fromEntries(chunks.flatMap(chunk => Object.entries(chunk.set)));
          retire(op._command, Object.keys(changes));
          if (gen === lane.generation && op.session === lane.session) {
            if (lastData) strategy.paint(lastData, gen, op);
            else {
              for (const key of Object.keys(changes)) if (!pending.has(key)) {
                const was = op._before.get(key); if (was) entries.set(key, was); else entries.delete(key);
              }
              lane.writes++; emit();
            }
          }
          op.ok = op.chunks.every(chunk => chunk.state === 'confirmed');
          op.disposition = op.chunks.some(chunk => chunk.state === 'uncertain') ? 'uncertain' : 'confirmed';
          op.state = op.ok ? 'confirmed' : op.disposition === 'uncertain' ? 'uncertain' : 'partial';
          if (!op.ok) {
            const count = op.chunks.filter(chunk => chunk.state === 'confirmed').reduce((n, chunk) => n + chunk.keys.length, 0);
            const reason = op.chunks.find(chunk => chunk.error && chunk.state !== 'confirmed')?.error || 'unknown error';
            showNote(spec.what + ': ' + count + ' confirmed; ' + (op.disposition === 'uncertain' ? 'completion uncertain' : 'remaining changes not saved') + ': ' + reason);
          }
          // A failed or uncertain write re-reads without rev (CV-161 / CV-173 J1). A watch change still refreshes.
          if (op.session === lane.session && !op.ok) void recoverRead();
          else if (op.session === lane.session && gen !== lane.generation) void refresh();
        },
      };
      function post(result) { return deliver(lane, result, strategy); }
      function set(key, read) {
        if (lane.gone || !mine(key) || typeof read !== 'boolean') return Promise.resolve(false);
        const before = explicit(key);
        if (before?.read === read && !pending.has(key)) return Promise.resolve(true);
        return post(operation(lane.session, {[key]: read}, limits().batch)).then(result => result.ok);
      }
      async function setMany(map) {
        if (isReceipt(map)) return undo(map);
        const keys = Object.keys(map || {}).filter(key => mine(key) && (map[key] === null || typeof map[key] === 'boolean'));
        if (lane.gone || !keys.length) return null;
        const result = operation(lane.session, Object.fromEntries(keys.map(key => [key, map[key]])), limits().batch);
        result.previousValues = Object.freeze(Object.fromEntries(keys.map(key => [key, explicit(key)?.read ?? null])));
        return post(result);
      }
      function undo(receipt) {
        if (!isReceipt(receipt)) return Promise.resolve(null);
        const keys = receipt.chunks.filter(chunk => chunk.state === 'confirmed' || chunk.state === 'uncertain').flatMap(chunk => chunk.keys);
        if (!keys.length) return Promise.resolve(null);
        return post(operation(receipt.session, Object.fromEntries(keys.map(key => [key, receipt.previousValues[key]])), limits().batch));
      }
      function reconcile(receipt) { return isReceipt(receipt) ? post(receipt) : Promise.resolve(null); }
      // A read without watching, named by the session key the page already holds. Its failures are answers, not a
      // silent absence: a kind gone (404) and a shape the server refuses (400) keep their own forms, and every other
      // failure is said on the host's status line and returned as {ok: false, status, error} so the caller can tell
      // "no read-state" from "the read itself failed".
      async function peek(sessionKey, rev = null) {
        if (lane.gone || typeof sessionKey !== 'string' || !/^(?:claude|opencode):/.test(sessionKey)) return null;
        try {
          const data = await call(route + '?' + new URLSearchParams({session: sessionKey, ...(rev ? {rev} : {})}));
          const revision = typeof data.revision === 'string' ? data.revision : null;
          if (data.unchanged) return {unchanged: true, revision};
          if (data.session !== sessionKey) return null;
          const held = new Map(), at = Number.isFinite(data.since) ? data.since : null;
          for (const [key, value] of Object.entries(data.reads || {})) if (sessionOf(key) === sessionKey && valid(value)) held.set(key, {read: value.read, at: value.at});
          return {session: sessionKey, since: at, revision, marked: [...held.values()].filter(entry => !entry.read).length,
            isRead: (key, time) => readRule(held, at, key, time)};
        } catch (e) {
          if (e.status === 404) { markGone(); return null; }
          if (e.status === 400) return {unsupported: true};
          const message = (e && e.message) || 'unknown error';
          showNote(spec.what + ': could not read this conversation\'s read-state (' + message + ')');
          return {ok: false, status: e.status || 0, error: message};
        }
      }
      const api = {available: false, watch, since: () => lane.since, explicit, isRead: (key, time) => readRule(entries, lane.since, key, time),
        set, setMany, undo, reconcile, refresh, recoverRead, peek, status: () => lane.readStatus, session: () => lane.session, name,
        gone: () => lane.gone, writesUsable: () => !lane.gone, listKnown: () => lane.available,
        subscribe(fn) { if (typeof fn !== 'function') return () => {}; listeners.add(fn); return () => { listeners.delete(fn); }; }};
      Object.defineProperty(api, 'available', {get: () => lane.available, set: value => { lane.available = value; }});
      kinds.set(name, api);
      return api;
    }

    function retireOne(key, command) {
      const rest = (pending.get(key) || []).filter(item => item !== command);
      if (rest.length) pending.set(key, rest); else pending.delete(key);
    }
    const docStrategy = {
      unreadable: 'unreadable marks acknowledgement',
      optimistic(op, chunks) {
        const changes = Object.fromEntries(chunks.flatMap(chunk => Object.entries(chunk.set)));
        const commands = new Map(Object.keys(changes).map(key => [key, {value: changes[key]}]));
        op._commands = commands;
        op._before = new Map(Object.keys(changes).map(key => [key, entries.has(key) ? copy(entries.get(key)) : null]));
        let changed = false;
        for (const key of Object.keys(changes)) {
          const before = entries.has(key) ? JSON.stringify(entries.get(key)) : null;
          pending.set(key, [...(pending.get(key) || []), commands.get(key)]);
          applyDocument(key, changes[key]);
          const after = entries.has(key) ? JSON.stringify(entries.get(key)) : null;
          if (before !== after) changed = true;
        }
        // A note command projects to the current entry: no row change until the reply, so a held
        // save does not move the rounds queue. A star still paints at once.
        if (changed) emit();
      },
      body: (op, chunk) => spec.writeBody ? spec.writeBody(op, chunk) : ({schemaVersion: 1, set: chunk.set}),
      accept: data => object((spec.normalize ? spec.normalize(data) : data)?.entries),
      async reconcile() { return null; },
      onError(e) { lane.lastError = e.message || 'unknown error'; lane.lastReceived = e.received === false || e.status === 0 ? false : e.name !== 'TypeError'; },
      retireChunk(op, chunk) { for (const key of chunk.keys) retireOne(key, op._commands.get(key)); },
      paintable: data => object((spec.normalize ? spec.normalize(data) : data)?.entries),
      paint(data, _gen, _op, chunk) {
        data = spec.normalize ? spec.normalize(data) : data;
        lane.writes++;
        if (adoptDocument(data)) { lane.available = true; lane.readStatus = 'ok'; }
        if (data.noteSaves) lane.lastNoteSave = data.noteSaves;
        else if (data.outcome) lane.lastNoteSave = Object.fromEntries(chunk.keys.map(key => [key, {
          outcome: data.outcome, current: data.current, snapshotRevision: data.snapshotRevision,
          ...(data.keptVersionId ? {keptVersionId: data.keptVersionId} : {})}]));
        emit();
      },
      finish(op, chunks, _gen, lastData) {
        if (!lastData) {
          const changes = Object.fromEntries(chunks.flatMap(chunk => Object.entries(chunk.set)));
          for (const key of Object.keys(changes)) {
            const command = op._commands.get(key);
            const last = pending.get(key)?.at(-1) === command;
            retireOne(key, command);
            if (!last) continue;
            const was = op._before.get(key); if (was) entries.set(key, was); else entries.delete(key);
          }
          lane.writes++; emit();
        }
        op.ok = op.chunks.every(chunk => chunk.state === 'confirmed');
        op.disposition = op.chunks.some(chunk => chunk.state === 'uncertain') ? 'uncertain' : 'confirmed';
        op.state = op.ok ? 'confirmed' : op.disposition === 'uncertain' ? 'uncertain' : 'partial';
        if (!op.ok) {
          showNote(spec.what + ' not saved: ' + (lane.lastError || 'unknown error'));
          // Full read, no rev: a lost reply must not freeze the rollback behind unchanged (CV-161).
          void recoverRead();
        }
      },
    };
    function postDocument(changes) {
      const op = operation(null, changes, limits().documents);
      op.previousValues = Object.freeze(Object.fromEntries(Object.keys(changes).map(key => [key, entries.has(key) ? copy(entries.get(key)) : null])));
      return deliver(lane, op, docStrategy);
    }
    function set(key, value) {
      if (lane.gone || !fits(key) || !object(value)) return Promise.resolve(false);
      return postDocument({[key]: copy(value)}).then(result => result.ok);
    }
    function remove(key) {
      if (lane.gone || !fits(key)) return Promise.resolve(false);
      if (!entries.has(key) && !pending.has(key)) return Promise.resolve(true);
      return postDocument({[key]: null}).then(result => result.ok);
    }
    // Several keys in one ordered operation ({key: value | null}; chunks of the metadata document batch limit, one POST
    // each, the server's one promised batch per POST): one optimistic paint, then its receipt (ok, chunks,
    // previousValues), as undo answers.
    function setMany(map) {
      const keys = Object.keys(map || {}).filter(key => fits(key) && (map[key] === null || object(map[key])));
      if (lane.gone || !keys.length) return Promise.resolve(null);
      return postDocument(Object.fromEntries(keys.map(key => [key, copy(map[key])])));
    }
    function undo(receipt) {
      if (typeof receipt?.operationId !== 'string' || !Array.isArray(receipt.chunks) || !receipt.previousValues) return Promise.resolve(null);
      const keys = receipt.chunks.filter(chunk => chunk.state === 'confirmed' || chunk.state === 'uncertain').flatMap(chunk => chunk.keys);
      if (!keys.length) return Promise.resolve(null);
      return postDocument(Object.fromEntries(keys.map(key => [key, receipt.previousValues[key]])));
    }
    async function send(body, {keepalive = false} = {}) {
      const mineSend = ++lane.sent;
      const seq = ++lane.readSeq;
      try {
        const data = await call(route, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
          ...(keepalive ? {keepalive: true} : {})});
        lane.writes++;
        // The write reply is newer than a read that started before it. Adopt it, and fence that read out.
        if (mineSend > lane.latestSend) {
          lane.latestSend = mineSend;
          if (seq > lane.adoptedSeq) lane.adoptedSeq = seq;
          const first = !lane.available; lane.available = true; lane.readStatus = 'ok';
          if (adoptDocument(data) || first) emit();
        }
        return {ok: true, status: 200, data, error: ''};
      } catch (e) { return failed(e); }
    }
    // A keyed reply with no list (kept versions: no entries object, no reads) answers the caller and touches nothing
    // else: not the order fence, not status, not the entries. A list read already in flight is then adopted as if this
    // lookup had not happened. A reply that does carry the list, including an unchanged poll, is adopted under the same
    // fence as a refresh. The answer stays {ok, status, data, error}; it never throws, and a keyed 404 does not make the kind gone.
    async function lookup(fields = {}) {
      const keyed = Object.keys(fields).length > 0;
      if (lane.gone && !keyed) return {ok: false, status: 404, data: null, error: 'unavailable'};
      const seq = ++lane.readSeq;
      const seen = lane.writes;
      const gen = lane.generation;
      const scope = lane.scope();
      try {
        const query = new URLSearchParams(fields).toString();
        const data = await call(route + (query ? '?' + query : ''));
        const listed = sharded ? (object(data?.reads) || !!data?.unchanged) : (object(data?.entries) || !!data?.unchanged);
        if (listed) {
          const current = seq >= lane.adoptedSeq && seen === lane.writes && gen === lane.generation && scope === lane.scope();
          if (current) { lane.adoptedSeq = seq; acceptRead(data); }
        }
        return {ok: true, status: 200, data, error: ''};
      } catch (e) {
        if (e.status === 404 && !keyed) markGone();
        return failed(e);
      }
    }
    const api = {available: false, shape: 'document', name,
      get: key => entries.has(key) ? copy(entries.get(key)) : null, has: key => entries.has(key), keys: () => [...entries.keys()],
      entries: () => Object.fromEntries([...entries].map(([key, value]) => [key, copy(value)])),
      set, remove, setMany, undo, refresh, recoverRead, send, lookup, status: () => lane.readStatus,
      noteResult: () => copy(lane.lastNoteSave), meta: () => copy(lane.extras), gone: () => lane.gone,
      writesUsable: () => !lane.gone, listKnown: () => lane.available,
      error: () => lane.lastError, received: () => lane.lastReceived, receipt: () => lane.lastOp,
      subscribe(fn) { if (typeof fn !== 'function') return () => {}; listeners.add(fn); return () => { listeners.delete(fn); }; }};
    Object.defineProperty(api, 'available', {get: () => lane.available, set: value => { lane.available = value; }});
    kinds.set(name, api);
    startCadence(); void refresh();
    return api;
  }

  // @beacon[
  //   id=opc-pane@opcMarks.kind,
  //   slice_labels=opc-pane,opc-rounds,opc-marks,opc-app-surface,
  //   kind=ast,
  //   comment=The public marks client. Each kind's shape, key prefixes, failure label and batch size come from the App metadata payload at call time (a loud error when it is absent or undeclared, never a fallback), so a new kind is a server KINDS declaration, not a client edit. Document kinds forward to documentKind; every kind is the one ordered core. set keeps its boolean result; setMany answers an operation receipt with original setters and previous bool/null values plus confirmed/uncertain chunks. Navigation never cancels accepted chunks. undo(receipt) restores attempted chunks to their captured session from any view; setMany(receipt) is the legacy Undo adapter. A failed read keeps the last good document only as last-good and reports error, said on the host's status line; only a 404 refuses writes. writesUsable and listKnown are separate. recoverRead bypasses the stat witness. Existing read rule, peek, availability and cadence remain.,
  // ]
  function kind(name) {
    if (kinds.has(name)) return kinds.get(name);
    const spec = descriptor(name);
    if (spec.shape === 'document') return documentKind(name, spec);
    return openKind(name, spec);
  }
  // @beacon[
  //   id=opc-pane@opcMarks.document,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Forwards a single-document kind to the one ordered core. No refresh loop, timer or adoption of its own (the page cadence comes from the App metadata payload): the core reads with rev, keeps last-good on a failed read (a 503 stays transient, never gone), and serializes optimistic writes. set/remove answer a boolean; setMany({key: value | null}) is one ordered operation of several keys (one optimistic paint, one POST per metadata document batch) answering its receipt, which undo takes. Saved-note and session-note commands (text, base, operationId, retry, and typed parts) project note text onto the complete entry without clobbering its metadata.,
  // ]
  function documentKind(name, spec) {
    return openKind(name, spec);
  }
  function startCadence() {
    // Only a page polls: without a document there is no visibility to obey and nothing to repaint, so no timer is left behind.
    if (timer || typeof document === 'undefined' || typeof setInterval === 'undefined') return;
    timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      // A frame the page around keeps hidden (/m's Programs or View while another view shows) reads nothing either.
      try { if (globalThis.frameElement?.closest?.('[hidden]')) return; } catch (_) { /* a cross-origin parent: read on */ }
      for (const api of kinds.values()) void api.refresh();
    }, limits().cadence);
  }
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') for (const api of kinds.values()) void api.refresh();
    });
  }
  // The one public surface. CADENCE_MS and entityPatterns() read the metadata payload at call time, never a literal here.
  globalThis.opcMarks = Object.freeze({kind, entityPatterns, get CADENCE_MS() { return limits().cadence; }});
})();
