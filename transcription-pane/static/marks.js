// The marks layer in the browser: the one client of /api/marks/<kind> (server.py _marks_route, marks.py KINDS), shared by
// the phone (/m) and the desktop viewer. Kind-agnostic: the route comes from the kind's name and a key is checked by its
// prefix only. Two shapes, declared in SHAPES: a sharded kind (round-reads) addresses one conversation's document by any
// stamped item key in it (`of=`), so pages never build or parse a key (a read without watching, peek, names the
// conversation by the session key the page already holds: `session=`); a single-document kind (view-saved, and the marks
// that predate the layer: stars, showcase, bookmarks, session-notes, view-roots) is one permanent document of valued
// entries, read whole. One refresh cadence for every kind it serves (every 10 s while the page, and any frame it sits
// in, is shown, with `rev`; on becoming visible; and each own write's reply); writes are optimistic and serialized; a
// document failure restores the previous value; sharded operations retain per-chunk receipts and captured Undo even
// after navigation or uncertain delivery. Failures show one short note; a 404 (an older pane
// server) makes a kind unavailable for good. A later kind is a declaration in SHAPES, not a new client.
(function () {
  'use strict';
  const CADENCE_MS = 10000, BATCH = 2000, kinds = new Map();
  // Each kind's shape, its key prefix (or prefixes), and what its failure note calls it. A name not listed here is a
  // single-document kind.
  const SHAPES = Object.freeze({
    'round-reads': {shape: 'sharded', what: 'Read state'},
    'view-saved': {shape: 'document', prefix: 'view:', what: 'Saved view change', project(value, current) {
      // A note command overlays its current saved copy, not its wire fields. Only the server stamps times.
      if (Object.keys(value).every(field => ['text', 'note', 'base', 'operationId', 'retry'].includes(field))
          && ('text' in value || 'note' in value)) {
        return current ? {...current, note: value.text ?? value.note} : null;
      }
      const {whole, ...entry} = value;  // whole is transport intent, never saved-entry state
      return entry;
    }},
    'stars': {shape: 'document', prefix: ['program:', 'session:'], what: 'Star'},
    'showcase': {shape: 'document', prefix: ['program:', 'session:'], what: 'Pin'},
    'bookmarks': {shape: 'document', prefix: 'program:', what: 'Bookmark'},
    'session-notes': {shape: 'document', prefix: 'session:', what: 'Session note', project(value, current) {
      if (value && typeof value === 'object' && ('text' in value || 'note' in value)
          && Object.keys(value).every(field => ['text', 'note', 'base', 'operationId', 'retry'].includes(field))) {
        const note = value.text ?? value.note;
        return note ? {...(current || {}), note} : null;
      }
      return value;
    }},
    'view-roots': {shape: 'document', prefix: 'view:', what: 'Recent roots change'},
    'model-choices': {shape: 'document', prefix: 'model:', what: 'Model choice', project(value, current) {
      const next = {...(current || {pinned: false})};
      if ('pinned' in value) next.pinned = value.pinned;
      if (value.used) {
        next.usedAt = Date.now() / 1000;
        if (value.variant) next.variant = value.variant; else delete next.variant;
      }
      return next;
    }},
  });
  let timer = null, noteNode = null, noteTimer = null;

  async function call(url, init) {
    const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', ...init});
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = {error: 'unreadable reply'}; }
    if (!response.ok) { const e = new Error(data.error || 'HTTP ' + response.status); e.status = response.status; e.code = data.status; e.data = data; throw e; }
    return data;
  }
  function showNote(text) {
    if (typeof document === 'undefined' || !document.body) return;
    if (!noteNode) {
      noteNode = document.createElement('div'); noteNode.className = 'opc-star-note opc-marks-note'; noteNode.setAttribute('role', 'status');
      document.body.append(noteNode);
    }
    noteNode.textContent = text; noteNode.dataset.error = 'true'; noteNode.hidden = false;
    clearTimeout(noteTimer); noteTimer = setTimeout(() => { noteNode.hidden = true; }, 6000);
  }
  const valid = value => value && typeof value === 'object' && typeof value.read === 'boolean' && Number.isFinite(value.at);
  // The read rule of one conversation's round-reads, watched or peeked alike: an explicit entry wins, else unread from
  // since on, read before it or when since or the time is unknown.
  function readRule(entries, since, key, time) {
    const entry = entries.get(key);
    if (entry) return entry.read;
    return !(Number.isFinite(since) && Number.isFinite(time) && time >= since);
  }

  // @beacon[
  //   id=opc-pane@opcMarks.kind,
  //   slice_labels=opc-pane,opc-rounds,opc-marks,
  //   kind=ast,
  //   comment=One marks client: document kinds delegate to documentKind; round-reads separates watched paint from captured session operations. set keeps its boolean result; setMany answers an operation receipt with original setters and previous bool/null values plus confirmed/uncertain chunks. Navigation never cancels accepted chunks. undo(receipt) restores attempted chunks to their captured session from any view; setMany(receipt) is the legacy Undo adapter. A failed ACK gets one owner-bound read reconciliation; reconcile(receipt) explicitly resubmits remaining original setters without toggling or a retry timer. Pending command tokens overlay only their own watched shard. Existing read rule, peek, availability and cadence remain.,
  // ]
  function kind(name) {
    if (kinds.has(name)) return kinds.get(name);
    const spec = SHAPES[name] || {shape: 'document', what: 'Change'};
    if (spec.shape === 'document') return documentKind(name, spec);
    const route = '/api/marks/' + encodeURIComponent(name), entries = new Map(), pending = new Map(), listeners = new Set();
    let of = null, session = null, since = null, revision = null, gone = false, generation = 0, writes = 0, sequence = 0, chain = Promise.resolve();
    const running = new WeakMap();
    const operationPrefix = globalThis.crypto?.randomUUID?.() || Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
    const isReceipt = value => typeof value?.operationId === 'string' && typeof value?.session === 'string' &&
      Array.isArray(value.chunks) && value.previousValues && typeof value.previousValues === 'object';
    // A key's conversation by prefix only: item:<session key>@<message>[/<call>] (neither part holds an '@').
    const sessionOf = key => typeof key === 'string' && key.startsWith('item:') && key.lastIndexOf('@') > 5 ? key.slice(5, key.lastIndexOf('@')) : null;
    const mine = key => !!session && sessionOf(key) === session;
    function emit() { for (const fn of [...listeners]) { try { fn(); } catch (e) { console.error('marks listener', e); } } }
    function apply(key, value) { if (value === null) entries.delete(key); else entries.set(key, {read: value, at: Date.now() / 1000}); }
    // The server's document for the watched conversation; pending writes stay on top until their own reply.
    function adopt(data) {
      if (data?.session !== session) return false;
      since = Number.isFinite(data.since) ? data.since : null;
      revision = typeof data.revision === 'string' ? data.revision : null;
      entries.clear();
      for (const [key, value] of Object.entries(data.reads || {})) if (mine(key) && valid(value)) entries.set(key, {read: value.read, at: value.at});
      for (const [key, commands] of pending) if (mine(key)) apply(key, commands[commands.length - 1].changes[key]);
      return true;
    }
    async function refresh() {
      if (gone || !of) return;
      const want = of, gen = generation, seen = writes;
      try {
        const query = {of: want}; if (revision) query.rev = revision;
        const data = await call(route + '?' + new URLSearchParams(query));
        if (gen !== generation || seen !== writes) return;  // another conversation, or an own write answered since
        const first = !api.available; api.available = true;
        if (data.unchanged) { if (first) emit(); return; }
        if (adopt(data) || first) emit();
      } catch (e) {
        if (e.status === 404) { gone = true; api.available = false; entries.clear(); pending.clear(); emit(); }
      }
    }
    // The conversation in view, by any stamped item key in it; the same conversation keeps its data, another starts over
    // (null: none). Pages call it from their own recount, so it tells no subscriber; the first reply does.
    function watch(ofKey) {
      const next = sessionOf(ofKey);
      if (next === session) { if (next) of = ofKey; return; }
      generation++; of = next ? ofKey : null; session = next; since = null; revision = null; entries.clear();
      if (next) { startCadence(); void refresh(); }
    }
    function explicit(key) { const entry = entries.get(key); return entry ? {read: entry.read, at: entry.at} : null; }
    function isRead(key, time) { return readRule(entries, since, key, time); }
    // @beacon[
    //   id=opc-marks@roundReadsPeek,
    //   slice_labels=opc-pane,opc-rounds,opc-marks,
    //   kind=ast,
    //   comment=A non-watching read of ANY conversation's round-reads shard, for the Programs rows' unread counts: GET ?session=<session key>[&rev=R] through the same route, answering {session, since, revision, marked (explicit read:false entries), isRead(key, time)} by the watched client's own rule (readRule), {unchanged, revision} while R matches, {unsupported} from a server without session= (400), or null on any other failure; a 404 makes the kind unavailable for good. Never touches the watched conversation, its cadence or its subscribers.,
    // ]
    async function peek(sessionKey, rev = null) {
      if (gone || typeof sessionKey !== 'string' || !/^(?:claude|opencode):/.test(sessionKey)) return null;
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
        if (e.status === 404) { gone = true; api.available = false; entries.clear(); pending.clear(); emit(); }
        return e.status === 400 ? {unsupported: true} : null;
      }
    }
    // One immutable setter plan and mutable chunk ledger, owned by the captured session, not the watched generation.
    function operation(owner, changes) {
      const keys = Object.keys(changes), chunks = [];
      for (let i = 0; i < keys.length; i += BATCH) {
        const part = Object.freeze(keys.slice(i, i + BATCH));
        chunks.push({index: chunks.length, keys: part, set: Object.freeze(Object.fromEntries(part.map(key => [key, changes[key]]))),
          state: 'queued', disposition: null, attempts: 0, error: null});
      }
      return {operationId: operationPrefix + ':' + (++sequence), session: owner, keys: Object.freeze(keys), set: Object.freeze({...changes}),
        chunks, committedChunks: [], state: 'queued', disposition: 'confirmed', ok: false};
    }
    // Retire this submission's tokens only; a later identical setter still owns its optimistic value.
    function retire(command, keys) {
      for (const key of keys) {
        const rest = (pending.get(key) || []).filter(token => token !== command);
        if (rest.length) pending.set(key, rest); else pending.delete(key);
      }
    }
    // One POST per existing BATCH, serialized with all writes. Only painting is generation-fenced. No automatic resend:
    // a lost ACK is checked once against its captured shard; an unresolved chunk stays uncertain in the returned ledger.
    function post(result) {
      if (running.has(result)) return running.get(result);
      const gen = generation, owner = result.session, chunks = result.chunks.filter(chunk => chunk.state !== 'confirmed');
      const changes = Object.fromEntries(chunks.flatMap(chunk => Object.entries(chunk.set))), command = {changes};
      const before = new Map(Object.keys(changes).map(key => [key, entries.get(key) || null]));
      let lastData = null;
      for (const key of Object.keys(changes)) {
        pending.set(key, [...(pending.get(key) || []), command]);
        if (mine(key)) apply(key, changes[key]);
      }
      if (owner === session) { writes++; emit(); }
      const paint = data => { if (gen === generation && owner === session) { writes++; if (adopt(data)) emit(); } };
      const run = chain.then(async () => {
        result.state = 'inFlight';
        try {
          for (const chunk of chunks) {
            chunk.state = 'inFlight'; chunk.attempts++; chunk.error = null;
            let data;
            try {
              data = await call(route, {method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({schemaVersion: 1, session: owner, set: chunk.set})});
              if (data?.session !== owner || !data.reads || typeof data.reads !== 'object') throw new Error('unreadable read-state acknowledgement');
              chunk.state = 'confirmed'; chunk.disposition = 'confirmed';
            } catch (e) {
              chunk.error = e.message || 'unknown error';
              // Validation/origin/method rejection precedes mutation. A store/transport/reply failure can follow commit.
              chunk.state = [400, 403, 404, 405, 413].includes(e.status) ? 'rejected' : 'uncertain';
              chunk.disposition = chunk.state === 'uncertain' ? 'uncertain' : 'confirmed';
              if (chunk.state === 'uncertain') {
                try {
                  data = await call(route + '?' + new URLSearchParams({of: chunk.keys[0]}));
                  if (data?.session === owner && data.reads && chunk.keys.every(key => chunk.set[key] === null ?
                    !Object.prototype.hasOwnProperty.call(data.reads, key) : valid(data.reads[key]) && data.reads[key].read === chunk.set[key])) {
                    chunk.state = 'confirmed'; chunk.disposition = 'confirmed'; chunk.reconciled = true;
                  }
                } catch (_) { /* Preserve uncertainty and the original setter/Undo values; no retry loop. */ }
              }
            }
            retire(command, chunk.keys);
            if (chunk.state === 'confirmed' && !result.committedChunks.includes(chunk.index)) result.committedChunks.push(chunk.index);
            if (data?.session === owner && data.reads && typeof data.reads === 'object') { lastData = data; paint(data); }
            if (chunk.state !== 'confirmed') break;
          }
        } finally {
          retire(command, Object.keys(changes));
          if (gen === generation && owner === session) {
            if (lastData) paint(lastData);
            else {
              for (const key of Object.keys(changes)) if (!pending.has(key)) {
                const was = before.get(key); if (was) entries.set(key, was); else entries.delete(key);
              }
              writes++; emit();
            }
          }
          result.ok = result.chunks.every(chunk => chunk.state === 'confirmed');
          result.disposition = result.chunks.some(chunk => chunk.state === 'uncertain') ? 'uncertain' : 'confirmed';
          result.state = result.ok ? 'confirmed' : result.disposition === 'uncertain' ? 'uncertain' : 'partial';
          if (!result.ok) {
            const count = result.chunks.filter(chunk => chunk.state === 'confirmed').reduce((n, chunk) => n + chunk.keys.length, 0);
            const reason = result.chunks.find(chunk => chunk.error && chunk.state !== 'confirmed')?.error || 'unknown error';
            showNote(spec.what + ': ' + count + ' confirmed; ' + (result.disposition === 'uncertain' ? 'completion uncertain' : 'remaining changes not saved') + ': ' + reason);
          }
          // A renewed A view needs a current snapshot, never an old A ACK. B is neither painted nor refreshed by A.
          if (owner === session && (!result.ok || gen !== generation)) void refresh();
          running.delete(result);
        }
        return result;
      });
      chain = run.catch(() => false);
      running.set(result, run);
      return run;
    }
    function set(key, read) {
      if (!api.available || !mine(key) || typeof read !== 'boolean') return Promise.resolve(false);
      const before = explicit(key);
      if (before?.read === read && !pending.has(key)) return Promise.resolve(true);
      return post(operation(session, {[key]: read})).then(result => result.ok);
    }
    // Several known keys accepted in the watched conversation. Every outcome retains the captured previous bool/null
    // values and chunk ledger. Passing that receipt back is the old setMany(previous) adapter, now owner-bound too.
    async function setMany(map) {
      if (isReceipt(map)) return undo(map);
      const keys = Object.keys(map || {}).filter(key => mine(key) && (map[key] === null || typeof map[key] === 'boolean'));
      if (!api.available || !keys.length) return null;
      const result = operation(session, Object.fromEntries(keys.map(key => [key, map[key]])));
      result.previousValues = Object.freeze(Object.fromEntries(keys.map(key => [key, explicit(key)?.read ?? null])));
      return post(result);
    }
    // Undo confirmed or possibly committed chunks only, including explicit absence. Never re-enter watcher filtering.
    function undo(receipt) {
      if (!isReceipt(receipt)) return Promise.resolve(null);
      const keys = receipt.chunks.filter(chunk => chunk.state === 'confirmed' || chunk.state === 'uncertain').flatMap(chunk => chunk.keys);
      if (!keys.length) return Promise.resolve(null);
      return post(operation(receipt.session, Object.fromEntries(keys.map(key => [key, receipt.previousValues[key]]))));
    }
    // Deliberate reconciliation of this operation only: confirmed chunks stay committed; remaining chunks use their
    // original setters, original owner and original previous values, regardless of the current watched display.
    function reconcile(receipt) {
      return isReceipt(receipt) ? post(receipt) : Promise.resolve(null);
    }
    function subscribe(fn) {
      if (typeof fn !== 'function') return () => {};
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    }
    const api = {available: false, watch, since: () => since, explicit, isRead, set, setMany, undo, reconcile, subscribe, refresh, peek,
      session: () => session, name};
    kinds.set(name, api);
    return api;
  }
  // @beacon[
  //   id=opc-pane@opcMarks.document,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=A single-document kind's shared client reads the whole document with rev and serializes optimistic writes. Saved-note and session-note commands project note text onto the complete entry; wire fields and C8 result fields never become entry state or global meta. noteResult is the last captured operation's outcome, not a kind-wide cache. Pending commands stay ordered per key until their own ACK. lookup of a versions object lacking entries is not adopted. Failure restores the previous value. A plain-read 404 makes the kind unavailable.,
  // ]
  function documentKind(name, spec) {
    const route = '/api/marks/' + encodeURIComponent(name), entries = new Map(), pending = new Map(), listeners = new Set();
    const prefixes = [].concat(spec.prefix || []);
    let revision = null, gone = false, writes = 0, sent = 0, latest = 0, extras = {}, lastError = '', lastReceived = true, lastNoteSave = null, chain = Promise.resolve();
    const copy = value => value === null || value === undefined ? null : JSON.parse(JSON.stringify(value));
    const fits = key => typeof key === 'string' && key.length > 0 && key.length <= 512 && (!prefixes.length || prefixes.some(p => key.startsWith(p)));
    const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
    function emit() { for (const fn of [...listeners]) { try { fn(); } catch (e) { console.error('marks listener', e); } } }
    function apply(key, value) {
      const next = value === null ? null : spec.project ? spec.project(copy(value), entries.get(key)) : copy(value);
      if (next === null) entries.delete(key); else entries.set(key, next);
    }
    function retire(key, command) {
      const rest = (pending.get(key) || []).filter(item => item !== command);
      if (rest.length) pending.set(key, rest); else pending.delete(key);
    }
    // The server's document; pending writes stay on top until their own reply. The reply's own fields beside the envelope
    // (view-roots: the list's limit, limits and notedMax) are kept for meta(); a one-off answer (opened) is not.
    function adopt(data) {
      if (!object(data?.entries)) return false;
      revision = typeof data.revision === 'string' ? data.revision : null;
      const {schemaVersion, kind: _kind, revision: _revision, entries: _entries, opened, status, error,
        outcome, current, keptVersionId, snapshotRevision, noteSaves, unchanged, ...rest} = data;
      extras = rest;
      entries.clear();
      for (const [key, value] of Object.entries(data.entries)) if (fits(key) && object(value)) entries.set(key, value);
      for (const [key, commands] of pending) for (const command of commands) apply(key, command.value);
      return true;
    }
    async function refresh() {
      if (gone) return;
      const seen = writes;
      try {
        const data = await call(route + (revision ? '?' + new URLSearchParams({rev: revision}) : ''));
        if (seen !== writes) return;  // an own write answered since: its reply is newer
        const first = !api.available; api.available = true;
        if (data.unchanged) { if (first) emit(); return; }
        if (adopt(data) || first) emit();
      } catch (e) {
        if (e.status === 404) { gone = true; api.available = false; entries.clear(); pending.clear(); emit(); }
      }
    }
    // One POST per batch of at most 100 keys (the server's max_keys), in order, after every earlier write.
    function post(changes) {
      const keys = Object.keys(changes), before = new Map(keys.map(key => [key, entries.has(key) ? copy(entries.get(key)) : null]));
      // Keep in-flight commands in this existing pending owner: a later note must not hide a queued whole trail
      // when a refresh or an earlier ACK rebuilds the projection. They are not a cache, retry log or replay authority.
      const commands = new Map(keys.map(key => [key, {value: changes[key]}]));
      for (const key of keys) {
        pending.set(key, [...(pending.get(key) || []), commands.get(key)]); apply(key, changes[key]);
      }
      emit();
      const run = chain.then(async () => {
        try {
          for (let i = 0; i < keys.length; i += 100) {
            const part = Object.fromEntries(keys.slice(i, i + 100).map(key => [key, changes[key]]));
            const data = await call(route, {method: 'POST', headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({schemaVersion: 1, set: part})});
            writes++;
            for (const key of Object.keys(part)) retire(key, commands.get(key));
            adopt(data); emit();
            if (data.noteSaves) lastNoteSave = data.noteSaves;
            else if (data.outcome) lastNoteSave = Object.fromEntries(Object.keys(part).map(key => [key, {
              outcome: data.outcome, current: data.current, snapshotRevision: data.snapshotRevision,
              ...(data.keptVersionId ? {keptVersionId: data.keptVersionId} : {})}]));
          }
          return true;
        } catch (e) {
          for (const key of keys) {
            const last = pending.get(key)?.at(-1) === commands.get(key);
            retire(key, commands.get(key));
            if (!last) continue;
            const was = before.get(key); if (was) entries.set(key, was); else entries.delete(key);
          }
          writes++; emit(); lastError = e.message || 'unknown error';
          lastReceived = e.received === false || e.status === 0 ? false : e.name !== 'TypeError';
          showNote(spec.what + ' not saved: ' + lastError);
          void refresh();
          return false;
        }
      });
      chain = run.catch(() => false);
      return run;
    }
    function get(key) { return entries.has(key) ? copy(entries.get(key)) : null; }
    function set(key, value) {
      if (!api.available || !fits(key) || !object(value)) return Promise.resolve(false);
      return post({[key]: copy(value)});
    }
    function remove(key) {
      if (!api.available || !fits(key)) return Promise.resolve(false);
      if (!entries.has(key) && !pending.has(key)) return Promise.resolve(true);
      return post({[key]: null});
    }
    const failed = e => ({ok: false, status: e.status || 0, data: e.data || null, error: e.message || 'unknown error'});
    // A change in the kind's own grammar (view-roots: Recent roots' ops), posted as is; the caller orders its own changes.
    // The reply is adopted unless a later one already was; answers {ok, status, data, error} and never throws.
    async function send(body, {keepalive = false} = {}) {
      const mine = ++sent;
      try {
        const data = await call(route, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
          ...(keepalive ? {keepalive: true} : {})});
        writes++;
        if (mine > latest) { latest = mine; const first = !api.available; api.available = true; if (adopt(data) || first) emit(); }
        return {ok: true, status: 200, data, error: ''};
      } catch (e) { return failed(e); }
    }
    // One read now, without rev and with the kind's own query fields (view-roots: key=<root key>, that root's whole inner
    // history as opened), answered as send's; adopted unless an own write answered since. A 404 to a plain read (an older
    // pane server) makes the kind unavailable for good; to a read with fields it only answers that read.
    async function lookup(fields = {}) {
      const seen = writes;
      try {
        const query = new URLSearchParams(fields).toString(), data = await call(route + (query ? '?' + query : ''));
        if (seen === writes) { const first = !api.available; api.available = true; if (adopt(data) || first) emit(); }
        return {ok: true, status: 200, data, error: ''};
      } catch (e) {
        if (e.status === 404 && !Object.keys(fields).length) { gone = true; api.available = false; entries.clear(); pending.clear(); emit(); }
        return failed(e);
      }
    }
    function subscribe(fn) {
      if (typeof fn !== 'function') return () => {};
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    }
    const api = {available: false, shape: 'document', name, get, has: key => entries.has(key), keys: () => [...entries.keys()],
      entries: () => Object.fromEntries([...entries].map(([key, value]) => [key, copy(value)])), set, remove, subscribe, refresh,
      send, lookup, noteResult: () => copy(lastNoteSave), meta: () => copy(extras), gone: () => gone, error: () => lastError,
      received: () => lastReceived};
    kinds.set(name, api);
    startCadence(); void refresh();
    return api;
  }
  function startCadence() {
    if (timer || typeof setInterval === 'undefined') return;
    timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      // A frame the page around keeps hidden (/m's Programs or View while another view shows) reads nothing either.
      try { if (globalThis.frameElement?.closest?.('[hidden]')) return; } catch (_) { /* a cross-origin parent: read on */ }
      for (const api of kinds.values()) void api.refresh();
    }, CADENCE_MS);
  }
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') for (const api of kinds.values()) void api.refresh();
    });
  }
  globalThis.opcMarks = Object.freeze({kind, CADENCE_MS});
})();
