// The marks layer's legacy kinds (stars, showcase, bookmarks, session-notes) over a fixture's own fakes of the routes they
// replaced: legacyMarks(fetch) answers GET|POST /api/marks/<kind> as marks.py's LegacyKind does (the envelope with a
// revision and rev answering unchanged; POST {schemaVersion, set: {key: value | null}} one key at a time), by asking the
// fixture's fake of /api/pins, /api/showcase, /api/bookmarks or /api/session-notes, so the fixture keeps its data, its
// write rules and its call log. Every other request goes to the fixture's fetch unchanged. That the server's kinds write
// the very bytes the old routes wrote is test_marks_legacy.py's twin check; this is only the fixtures' transport.
(function (global) {
  const ROUTES = {stars: ['/api/pins', 'pins'], showcase: ['/api/showcase', 'showcase'], bookmarks: ['/api/bookmarks', 'bookmarks'],
    'session-notes': ['/api/session-notes', 'notes']};
  const hash = text => { let h = 0x811c9dc5; for (let i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; } return h.toString(36); };
  const reply = (status, body) => {
    const text = JSON.stringify(body);
    return typeof Response === 'function' ? new Response(text, {status, headers: {'Content-Type': 'application/json'}})
      : {ok: status < 400, status, text: async () => text, json: async () => JSON.parse(text)};
  };
  const read = async response => { const text = typeof response.text === 'function' ? await response.text() : JSON.stringify(await response.json()); return text ? JSON.parse(text) : {}; };
  function legacyMarks(inner) {
    return async function (url, opts = {}) {
      const u = new URL(String(url), 'http://fixture'), m = /^\/api\/marks\/([a-z-]+)$/.exec(u.pathname), route = m && ROUTES[m[1]];
      if (!route) return inner(url, opts);
      const kind = m[1], [path, payload] = route;
      // The fixture's answer as the kind's envelope; its own refusals pass as they are.
      const envelope = async response => {
        if (!response || !response.ok) return response;
        const data = await read(response), entries = data && data[payload];
        if (!entries || typeof entries !== 'object' || Array.isArray(entries)) return reply(502, {schemaVersion: 1, status: 'read-failure', error: 'no ' + payload});
        return reply(200, {schemaVersion: 1, kind, revision: hash(JSON.stringify(entries)), entries});
      };
      if ((opts.method || 'GET') === 'GET') {
        const answer = await envelope(await inner(path, {}));
        // recoverRead's uncached=1 must see the fixture's current bytes, even when rev still matches.
        if (u.searchParams.get('uncached') === '1') return answer;
        const rev = u.searchParams.get('rev');
        if (rev && answer.ok) { const data = await read(answer); return data.revision === rev ? reply(200, {schemaVersion: 1, kind, revision: rev, unchanged: true}) : reply(200, data); }
        return answer;
      }
      const body = JSON.parse(opts.body);
      let answer = null;
      for (const [key, value] of Object.entries(body.set || {})) {
        // Session notes: the modern caller sends exact {text, base?, operationId, retry?}. The fixture's
        // legacy /api/session-notes fake still stores {note}. Translate only that known shape. A value
        // with neither text nor note is refused here; it is not turned into a successful empty write.
        // Stars, showcase and bookmarks keep their existing translation.
        let legacy;
        if (kind === 'session-notes') {
          if (value === null) legacy = {key, note: ''};
          else if (value && typeof value === 'object' && typeof value.text === 'string') legacy = {key, note: value.text};
          else if (value && typeof value === 'object' && typeof value.note === 'string') legacy = {key, note: value.note};
          else return reply(400, {schemaVersion: 1, status: 'bad', error: 'session note needs exact text'});
        } else legacy = kind === 'stars' && value && Object.prototype.hasOwnProperty.call(value, 'mark') ? {key, mark: value.mark} : {key, pinned: value !== null};
        answer = await inner(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({schemaVersion: 1, ...legacy})});
        if (!answer || !answer.ok) return answer;
      }
      return envelope(answer);
    };
  }
  global.legacyMarks = legacyMarks;
  if (typeof module !== 'undefined' && module.exports) module.exports = legacyMarks;
})(typeof globalThis !== 'undefined' ? globalThis : this);
