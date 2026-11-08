// A stand-in for the pane server's Recent roots (view_roots.py) in the Node and browser fixtures: the same changes
// (visit, open, save, note, remove, limit), cards, order and replies, kept in memory (test_view_roots.py checks the real
// store). handle(method, body[, key]) answers {status, body} as /api/view/roots would (a GET with a key: that root's whole
// inner history as opened, changing nothing), mark(method, params, body) as /api/marks/view-roots does; log keeps every
// read and change.
(function (global) {
  function viewRootsFake({clock = null, metadata = null} = {}) {
    let tick = 1000;
    const now = clock || (() => ++tick);
    const db = {limit: 30, roots: []}, log = [];
    let revision = 0;
    const copy = v => JSON.parse(JSON.stringify(v));
    const used = r => Math.max(r.visited || 0, r.saved || 0);
    const brief = e => e ? {handle: e.handle, how: e.how, name: e.name} : null;
    const card = r => ({key: r.key, root: copy(r.entries[0]), count: r.entries.length, cursor: r.cursor, at: r.cursor ? brief(r.entries[r.cursor]) : null,
      last: r.entries.length > 1 ? brief(r.entries.at(-1)) : null, note: r.note, device: r.device || null, created: r.created, visited: r.visited, saved: r.saved});
    function keep() {
      const ordered = [...db.roots].sort((a, b) => used(b) - used(a));
      db.roots = ordered.slice(0, db.limit).concat(ordered.slice(db.limit).filter(r => r.note));
    }
    const list = () => ({schemaVersion: 1, limit: db.limit, limits: [10, 20, 30, 50, 100], notedMax: null, roots: [...db.roots].sort((a, b) => used(b) - used(a)).map(card)});
    function handle(method, body, key = null) {
      log.push(method === 'GET' ? (key ? {op: 'read', key} : {op: 'read'}) : copy(body));
      if (method !== 'GET') revision++;
      if (method === 'GET' && key) {
        const r = db.roots.find(x => x.key === key);
        if (!r) return {status: 404, body: {...list(), status: 'missing', error: 'that root is no longer in the list'}};
        return {status: 200, body: {...list(), opened: {key: r.key, entries: copy(r.entries), cursor: r.cursor, note: r.note}}};
      }
      if (method === 'GET') return {status: 200, body: list()};
      if (body.op === 'describe') {
        for (const r of db.roots.filter(r => body.keys.includes(r.key))) {
          if (r.entries[0].metadataVersion === 1) continue;
          const fields = metadata?.(copy(r.entries[0]), r.key);
          if (fields) Object.assign(r.entries[0], fields, {metadataVersion: 1});
        }
        return {status: 200, body: list()};
      }
      const keepMetadata = (before, after) => {
        if (before?.metadataVersion === 1 && after.metadataVersion !== 1)
          for (const k of ['name', 'description', 'metadataVersion']) if (k in before) after[k] = before[k];
        return after;
      };
      const t = now(), found = db.roots.find(r => r.key === body.key);
      let opened = null;
      if (body.op === 'visit') {
        opened = found || {key: body.key, entries: [], cursor: 0, note: '', created: t};
        if (found) opened.entries[0] = keepMetadata(found.entries[0], copy(body.root)); else { opened.entries = [copy(body.root)]; db.roots.push(opened); }
        opened.visited = t; opened.device = body.device || opened.device;
      } else if (body.op === 'open') {
        if (!found) return {status: 404, body: {...list(), status: 'missing', error: 'that root is no longer in the list'}};
        found.visited = t; found.device = body.device || found.device; opened = found;
      } else if (body.op === 'save') {
        const r = found || (db.roots.push({key: body.key, note: '', created: t, visited: t}), db.roots.at(-1));
        const entries = copy(body.entries); entries[0] = keepMetadata(r.entries?.[0], entries[0]);
        Object.assign(r, {entries, cursor: body.cursor, saved: t, device: body.device || r.device});
      } else if (body.op === 'note') {
        if (!found) return {status: 404, body: {...list(), status: 'missing', error: 'that root is no longer in the list'}};
        // Modern text is exact. Legacy note keeps the store's outer trim.
        found.note = 'text' in body ? String(body.text) : String(body.note ?? '').trim();
      } else if (body.op === 'remove') db.roots = db.roots.filter(r => r.key !== body.key);
      else if (body.op === 'limit') db.limit = body.limit;
      else return {status: 400, body: {schemaVersion: 1, status: 'schema', error: 'op is visit, open, save, note, remove or limit'}};
      keep();
      const out = list();
      if (opened && db.roots.includes(opened)) out.opened = {key: opened.key, entries: copy(opened.entries), cursor: opened.cursor, note: opened.note};
      return {status: 200, body: out};
    }
    // The same store as the marks layer's view-roots kind answers it (/api/marks/view-roots, marks.py ViewRootsKind): the
    // list as the envelope (entries keyed view:<root key>, in its order, beside limit, limits and notedMax), a revision
    // every change moves (rev answering unchanged), ?key= adding that root's opened inner history, POST {set} noting or
    // removing roots, and every other change in the list's own op grammar. params: the request's URLSearchParams.
    function envelope(reply) {
      const out = {schemaVersion: 1, kind: 'view-roots', revision: String(revision), limit: reply.limit, limits: reply.limits, notedMax: reply.notedMax,
        entries: Object.fromEntries(reply.roots.map(({key, ...card}) => ['view:' + key, card]))};
      if (reply.opened) out.opened = reply.opened;
      return out;
    }
    const refused = r => ({status: r.status, body: {schemaVersion: 1, status: r.body.status, error: r.body.error}});
    function mark(method, params, body) {
      const key = params?.get?.('key') || null, rev = params?.get?.('rev') || null;
      if (method === 'GET' && !key && rev === String(revision)) return {status: 200, body: {schemaVersion: 1, kind: 'view-roots', revision: String(revision), unchanged: true}};
      let r;
      if (method === 'GET') r = handle('GET', null, key);
      else if (body?.set) {
        for (const [k, v] of Object.entries(body.set)) {
          r = handle('POST', v === null ? {op: 'remove', key: k.slice(5)} : {op: 'note', key: k.slice(5), ...v});
          if (r.status !== 200) break;
        }
      } else r = handle('POST', body);
      return r.status === 200 ? {status: 200, body: envelope(r.body)} : refused(r);
    }
    return {db, log, handle, list, mark};
  }
  global.viewRootsFake = viewRootsFake;
  if (typeof module !== 'undefined' && module.exports) module.exports = viewRootsFake;
})(typeof globalThis !== 'undefined' ? globalThis : this);
