// The marks layer in the browser: the one client of /api/marks/<kind> (server.py _marks_route, marks.py KINDS), shared by
// the phone (/m) and the desktop viewer. Kind-agnostic: the route comes from the kind's name and a key is checked by its
// prefix only. Two shapes, declared in SHAPES: a sharded kind (round-reads) addresses one conversation's document by any
// stamped item key in it (`of=`), so pages never build or parse a key; a single-document kind (view-saved, and U2's
// marks) is one permanent document of valued entries, read whole. One refresh cadence for every kind it serves (every
// 10 s while the page is visible, with `rev`; on becoming visible; and each own write's reply); writes are optimistic
// and serialized; a failure restores the previous value, tells the subscribers again and shows one short note; a 404 (an
// older pane server) makes a kind unavailable for good. A later kind is a declaration in SHAPES, not a new client.
(function () {
  'use strict';
  const CADENCE_MS = 10000, BATCH = 2000, kinds = new Map();
  // Each kind's shape, and what its failure note calls it. A name not listed here is a single-document kind.
  const SHAPES = Object.freeze({
    'round-reads': {shape: 'sharded', what: 'Read state'},
    'view-saved': {shape: 'document', prefix: 'view:', what: 'Saved view change'},
  });
  let timer = null, noteNode = null, noteTimer = null;

  async function call(url, init) {
    const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', ...init});
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = {error: 'unreadable reply'}; }
    if (!response.ok) { const e = new Error(data.error || 'HTTP ' + response.status); e.status = response.status; e.code = data.status; throw e; }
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

  // @beacon[
  //   id=opc-pane@opcMarks.kind,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=One mark kind's client: opcMarks.kind(name) answers a single-document kind's client (document(), e.g. view-saved) or, for round-reads (sharded per conversation), this: watch(ofKey) addresses the conversation in view by any stamped item key in it (another conversation drops the previous one's data; null watches none); since(), explicit(key) and isRead(key, time) answer from memory (an explicit entry wins, else unread from since on, read before it or when since or the time is unknown); set(key, read) and setMany({key: true|false|null}) write optimistically, serialized, the reply adopted (pending writes stay on top), a failure restored with one short note; setMany answers the previous explicit values for Undo. subscribe(fn) hears every change. available only once the server answered; a 404 makes it false for good.,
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
    function isRead(key, time) {
      const entry = entries.get(key);
      if (entry) return entry.read;
      return !(Number.isFinite(since) && Number.isFinite(time) && time >= since);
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
    const api = {available: false, watch, since: () => since, explicit, isRead, set, setMany, subscribe, refresh,
      session: () => session, name};
    kinds.set(name, api);
    return api;
  }
  // @beacon[
  //   id=opc-pane@opcMarks.document,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=A single-document kind's client (the marks layer's second shape; view-saved first, U2's marks next): the whole document read at once and on the shared cadence with rev; get(key) (a copy, or null), has, keys, entries(); set(key, value) replaces an entry whole and remove(key) deletes it, both optimistic and serialized, the reply adopted (pending writes stay on top), a failure restored with one short note; subscribe(fn) hears every change. available only once the server answered; a 404 makes it false for good. Keys are entity keys, checked by the kind's prefix only; values are the kind's own JSON, which the server validates and stamps.,
  // ]
  function documentKind(name, spec) {
    const route = '/api/marks/' + encodeURIComponent(name), entries = new Map(), pending = new Map(), listeners = new Set();
    let revision = null, gone = false, writes = 0, chain = Promise.resolve();
    const copy = value => value === null || value === undefined ? null : JSON.parse(JSON.stringify(value));
    const fits = key => typeof key === 'string' && key.length > 0 && key.length <= 512 && (!spec.prefix || key.startsWith(spec.prefix));
    const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
    function emit() { for (const fn of [...listeners]) { try { fn(); } catch (e) { console.error('marks listener', e); } } }
    function apply(key, value) { if (value === null) entries.delete(key); else entries.set(key, copy(value)); }
    // The server's document; pending writes stay on top until their own reply.
    function adopt(data) {
      if (!object(data?.entries)) return false;
      revision = typeof data.revision === 'string' ? data.revision : null;
      entries.clear();
      for (const [key, value] of Object.entries(data.entries)) if (fits(key) && object(value)) entries.set(key, value);
      for (const [key, value] of pending) apply(key, value);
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
      for (const key of keys) { pending.set(key, changes[key]); apply(key, changes[key]); }
      emit();
      const run = chain.then(async () => {
        try {
          for (let i = 0; i < keys.length; i += 100) {
            const part = Object.fromEntries(keys.slice(i, i + 100).map(key => [key, changes[key]]));
            const data = await call(route, {method: 'POST', headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({schemaVersion: 1, set: part})});
            writes++;
            for (const key of Object.keys(part)) if (pending.get(key) === part[key]) pending.delete(key);
            adopt(data); emit();
          }
          return true;
        } catch (e) {
          for (const key of keys) {
            if (pending.get(key) !== changes[key]) continue;
            pending.delete(key);
            const was = before.get(key); if (was) entries.set(key, was); else entries.delete(key);
          }
          writes++; emit();
          showNote(spec.what + ' not saved: ' + (e.message || 'unknown error'));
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
    function subscribe(fn) {
      if (typeof fn !== 'function') return () => {};
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    }
    const api = {available: false, shape: 'document', name, get, has: key => entries.has(key), keys: () => [...entries.keys()],
      entries: () => Object.fromEntries([...entries].map(([key, value]) => [key, copy(value)])), set, remove, subscribe, refresh};
    kinds.set(name, api);
    startCadence(); void refresh();
    return api;
  }
  function startCadence() {
    if (timer || typeof setInterval === 'undefined') return;
    timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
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
