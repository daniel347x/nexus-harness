// The marks layer in the browser: the one client of /api/marks/<kind> (server.py _marks_route, marks.py KINDS), shared by
// the phone (/m) and the desktop viewer. Kind-agnostic: the route comes from the kind's name and a key is checked by its
// prefix only. Two shapes, declared in SHAPES: a sharded kind (round-reads) addresses one conversation's document by any
// stamped item key in it (`of=`), so pages never build or parse a key (a read without watching, peek, names the
// conversation by the session key the page already holds: `session=`); a single-document kind (view-saved, and the marks
// that predate the layer: stars, showcase, bookmarks, session-notes, view-roots) is one permanent document of valued
// entries, read whole. One refresh cadence for every kind it serves (every 10 s while the page, and any frame it sits
// in, is shown, with `rev`; on becoming visible; and each own write's reply); writes are optimistic and serialized; a
// failure restores the previous value, tells the subscribers again and shows one short note; a 404 (an older pane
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
  //   comment=One mark kind's client: opcMarks.kind(name) answers a single-document kind's client (documentKind: view-saved, stars, showcase, bookmarks, session-notes, view-roots) or, for round-reads (sharded per conversation), this: watch(ofKey) addresses the conversation in view by any stamped item key in it (another conversation drops the previous one's data; null watches none); since(), explicit(key) and isRead(key, time) answer from memory (an explicit entry wins, else unread from since on, read before it or when since or the time is unknown); set(key, read) and setMany({key: true|false|null}) write optimistically, serialized, the reply adopted (pending writes stay on top), a failure restored with one short note; setMany answers the previous explicit values for Undo. subscribe(fn) hears every change. peek(sessionKey, rev) reads any conversation's shard by its session key without watching it (roundReadsPeek: the Programs rows' counts). available only once the server answered; a 404 makes it false for good.,
  // ]
  function kind(name) {
    if (kinds.has(name)) return kinds.get(name);
    const spec = SHAPES[name] || {shape: 'document', what: 'Change'};
    if (spec.shape === 'document') return documentKind(name, spec);
    const route = '/api/marks/' + encodeURIComponent(name), entries = new Map(), pending = new Map(), listeners = new Set();
    let of = null, session = null, since = null, revision = null, gone = false, generation = 0, writes = 0, chain = Promise.resolve();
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
      for (const [key, value] of pending) apply(key, value);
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
      generation++; of = next ? ofKey : null; session = next; since = null; revision = null; entries.clear(); pending.clear();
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
    // One POST per batch of at most BATCH keys, in order, after every earlier write; answers true when all landed.
    function post(changes) {
      const gen = generation, owner = session, keys = Object.keys(changes), before = new Map(keys.map(key => [key, entries.get(key) || null]));
      for (const key of keys) { pending.set(key, changes[key]); apply(key, changes[key]); }
      emit();
      const run = chain.then(async () => {
        try {
          for (let i = 0; i < keys.length; i += BATCH) {
            const part = Object.fromEntries(keys.slice(i, i + BATCH).map(key => [key, changes[key]]));
            const data = await call(route, {method: 'POST', headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({schemaVersion: 1, session: owner, set: part})});
            if (gen !== generation) return false;
            writes++;
            for (const key of Object.keys(part)) if (pending.get(key) === part[key]) pending.delete(key);
            adopt(data); emit();
          }
          return true;
        } catch (e) {
          if (gen !== generation) return false;
          for (const key of keys) {
            if (pending.get(key) !== changes[key]) continue;
            pending.delete(key);
            const was = before.get(key); if (was) entries.set(key, was); else entries.delete(key);
          }
          writes++; emit();
          showNote(SHAPES[name].what + ' not saved: ' + (e.message || 'unknown error'));
          void refresh();
          return false;
        }
      });
      chain = run.catch(() => false);
      return run;
    }
    function set(key, read) {
      if (!api.available || !mine(key) || typeof read !== 'boolean') return Promise.resolve(false);
      const before = explicit(key);
      if (before?.read === read && !pending.has(key)) return Promise.resolve(true);
      return post({[key]: read});
    }
    // Several keys in one write (Mark all read; its Undo writes back what this answered): the previous explicit
    // values, null where there was none, or null when nothing could be written.
    async function setMany(map) {
      const keys = Object.keys(map || {}).filter(key => mine(key) && (map[key] === null || typeof map[key] === 'boolean'));
      if (!api.available || !keys.length) return null;
      const previous = Object.fromEntries(keys.map(key => [key, explicit(key)?.read ?? null]));
      const ok = await post(Object.fromEntries(keys.map(key => [key, map[key]])));
      return ok ? previous : null;
    }
    function subscribe(fn) {
      if (typeof fn !== 'function') return () => {};
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    }
    const api = {available: false, watch, since: () => since, explicit, isRead, set, setMany, subscribe, refresh, peek,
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
