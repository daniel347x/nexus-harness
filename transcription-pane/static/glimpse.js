'use strict';

// The View page (glimpse.html, also /m's View tab): a NEXUS document through the pane's /api/glimpse routes,
// painted by the extension's shared renderer (GlimpseMd, pinned under /src/nexus/<commit>/). This page holds the request,
// the Markdown it got back, the daemon's rows and render spec with it, and the view/find state; it has no parser,
// escaper, search compiler, row builder or row painter of its own (the row list is GlimpseMd.renderRowList).
// What is shown is one entry of its history (view-history.js): a root from outside View or its pickers, then the
// handles tapped in the document.
const glimpseView = (() => {
  const BOUND = 200, BATCH = 200;   // top-level rendered blocks mounted at first, and per Show all step
  const ROW_BOUND = 200;            // rows shown at first in the row list (display only; every row is painted and held)
  const $ = id => document.getElementById('g-' + id);
  const state = {view: 'rendered', how: 'node', specKind: 'parcel', headingsChoice: null, selection: null, current: null, held: null,
    error: null, seq: 0, busy: false, find: {query: '', regex: null, error: '', count: 0, current: -1},
    painted: '', paintMs: 0, rest: null, total: 0, mountToken: null, catalog: null, rowsAll: false,
    // the rendered document's images (GlimpseLightbox.collect's groups), whether it is a gallery, what /api/files/meta said
    // of each local path, the open lightbox and the open side by side; its live gallery lines (folders, globs), what
    // /api/files/list said of each, and the files a fresh listing already sized
    images: null, imageOnly: false, imagesUnavailable: false, imageMeta: new Map(), lightbox: null, compare: null,
    live: [], listings: new Map(), listedNow: new Set()};
  let history = null;  // view-history.js, created at start
  const fmt = n => Number(n || 0).toLocaleString('en-US');
  const clock = iso => { const t = new Date(iso); return Number.isNaN(t.getTime()) ? String(iso) : t.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'}); };
  const pause = () => new Promise(resolve => setTimeout(resolve, 0));
  function note(text, error = false, writer = false) { const n = $('note'); n.textContent = text || ''; n.dataset.error = String(!!error); n.dataset.writer = String(!!writer); }
  // Marks failures (a saved-view write, the unavailable condition) land on View's own inline note line — the marks
  // layer's client shares this page (Dan, 2026-11-21: no floating toast over the pane buttons).
  globalThis.opcMarksNote = (text, error) => note(text, error);
  // A phone (narrow screen) or the /m frame: broad scopes open compact. The desktop View pane is a frame too, but wide.
  const embed = document.documentElement?.dataset?.viewEmbed || (window.parent !== window ? 'framed' : 'page');
  function narrowPage() { return (window.parent !== window && embed !== 'desktop') || !!window.matchMedia?.('(max-width: 700px)').matches; }
  // The page around this frame (/m, the desktop sessions page) answers where a socket sits and shows a session in its list.
  const around = (() => { try { return window.parent !== window ? window.parent : null; } catch (_) { return null; } })();
  const aroundFn = name => { try { return typeof around?.[name] === 'function' ? around[name].bind(around) : null; } catch (_) { return null; } };
  let hostShown = !around, pageFrozen = false, pageDeparted = false, pendingRefresh = null;
  let attachedOpenReadAloud = null;
  const refreshVisible = () => hostShown && !document.hidden && !pageFrozen && !pageDeparted;
  const refreshPoint = () => ({wall: Date.now(), mono: performance.now()});
  function refreshElapsed(start, now = refreshPoint()) {
    const values = [now.wall - start.wall, now.mono - start.mono];
    return [...values, start.wall, start.mono, now.wall, now.mono].every(n => Number.isFinite(n) && n >= 0) ? Math.max(...values) : null;
  }
  const positiveRefresh = facts => facts && (facts.mapJobs > 0 || facts.cache !== 'idle' || facts.finalCachePending);
  function refreshPayload(data) {
    if (!data || data.schemaVersion !== 1 || data.freshForMs !== 5000 ||
        !['recent', 'old', 'unavailable'].includes(data.availability) ||
        !(data.brokerInstance === null || typeof data.brokerInstance === 'string')) return false;
    if (data.availability === 'unavailable') return data.facts === null && data.source === null;
    const f = data.facts, s = data.source;
    return !!data.brokerInstance && s && typeof s.producerInstance === 'string' && !!s.producerInstance &&
      Number.isSafeInteger(s.sequence) && s.sequence > 0 && typeof s.observedAt === 'string' &&
      Number.isFinite(Date.parse(s.observedAt)) && typeof data.receivedAt === 'string' &&
      Number.isFinite(Date.parse(data.receivedAt)) && f && Number.isSafeInteger(f.mapJobs) && f.mapJobs >= 0 &&
      ['idle', 'queued', 'running'].includes(f.cache) && typeof f.finalCachePending === 'boolean' &&
      typeof data.ageMsUpperBound === 'number' && Number.isFinite(data.ageMsUpperBound) && data.ageMsUpperBound >= 0;
  }

  // @beacon[
  //   id=opc-view@watch-pending-refresh,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=The sole pending-render observer owns one status GET visibility epochs sequence and incarnation fences original clocks and the broker's latest sample shown with its own observedAt; no locally computed age ever reclassifies it, and stale results cannot affect another request. It updates only shared inline status and can abort only status traffic never rendering.,
  // ]
  function watchPendingRefresh(seq) {
    let epoch = 0, serial = 0, timer = null, controller = null;
    let sample = null, lastPositive = null, available = false, needsRead = true, active = false;
    let broker = null, producer = null;
    const retiredBrokers = new Set(), retiredProducers = new Set();
    const current = () => pendingRefresh === owner && state.seq === seq && state.busy;
    const owns = (e, s = serial) => current() && active && refreshVisible() && epoch === e && serial === s;
    const historic = () => lastPositive
      ? 'NEXUS last reported refresh activity at ' + lastPositive.source.observedAt + '; current refresh status is unavailable. View is still waiting.'
      : 'Refresh status is unavailable while View waits.';
    const clearTimers = () => { clearTimeout(timer); timer = null; };
    function pauseRead() {
      epoch++; serial++; active = false; needsRead = true; available = false;
      clearTimers();
      controller?.abort(); controller = null;
    }
    function adopt(data) {
      if (!refreshPayload(data)) { available = false; return; }
      if (data.brokerInstance) {
        if (retiredBrokers.has(data.brokerInstance)) return;
        if (broker && broker !== data.brokerInstance) {
          retiredBrokers.add(broker); producer = null; sample = lastPositive = null;
        }
        broker = data.brokerInstance;
      }
      if (data.availability === 'unavailable') { available = false; return; }
      const identity = data.brokerInstance + '\0' + data.source.producerInstance;
      if (retiredProducers.has(identity)) return;
      if (producer && producer !== data.source.producerInstance) {
        retiredProducers.add(broker + '\0' + producer); sample = lastPositive = null;
      }
      producer = data.source.producerInstance;
      if (sample && data.source.sequence < sample.source.sequence) return;
      // One sequence reporting two different samples is the broker contradicting itself: nothing is shown from it.
      if (sample && data.source.sequence === sample.source.sequence &&
          (data.source.observedAt !== sample.source.observedAt || data.receivedAt !== sample.receivedAt)) {
        available = false; return;
      }
      sample = data;
      if (positiveRefresh(data.facts)) lastPositive = sample;
      available = true; needsRead = false;
    }
    async function poll() {
      const e = epoch, s = ++serial, start = refreshPoint();
      if (!owns(e, s) || controller) return;
      controller = new AbortController();
      const signal = controller.signal;
      try {
        const response = await fetch('/api/glimpse/refresh-activity', {signal});
        const data = await response.json();
        if (!owns(e, s)) return;
        if (!response.ok) available = false; else adopt(data);
      } catch (_) {
        if (!owns(e, s)) return;
        available = false;
      } finally {
        if (owns(e, s)) {
          controller = null;
          showStatus();
          const elapsed = refreshElapsed(start);
          timer = setTimeout(() => { if (owns(e, s)) void poll(); }, elapsed === null ? 1000 : Math.max(0, 1000 - elapsed));
        }
      }
    }
    const owner = {
      text() {
        if (!current()) return '';
        if (!available || needsRead || !refreshVisible()) return historic();
        const f = sample.facts;
        const state = f.mapJobs > 0 ? 'a map refresh in progress'
          : f.cache !== 'idle' ? 'cache refresh work ' + (f.cache === 'queued' ? 'queued' : 'running')
          : f.finalCachePending ? 'final cache work pending' : '';
        if (!state) return '';
        return 'NEXUS reports ' + state + '; View is still waiting. Status observed ' + sample.source.observedAt + '.';
      },
      visibility(force = false) {
        if (!current()) return;
        const visible = refreshVisible();
        if (force || visible !== active) {
          pauseRead();
          if (visible) { active = true; void poll(); }
          showStatus();
        }
      },
      stop() {
        if (pendingRefresh !== owner) return;
        pauseRead(); pendingRefresh = null;
      },
    };
    pendingRefresh = owner;
    owner.visibility(true);
    return owner;
  }

  // ---- the request: one of B2's {kind, value, options}; the daemon resolves and composes it
  // Order: Saved order sends nothing (the scope's own: a group's saved sort, else the outline); Document order sends
  // sort_by 'none' (the outline, whatever was saved); a date sort carries its direction.
  const dated = sort => sort === 'created' || sort === 'modified';
  // Include archives (Options, off by default) is sent only when on: include_archives true, never a false.
  function options() {
    const o = {headings_only: $('headings').checked}, sort = $('sort').value, recent = $('recent').value.trim();
    if (dated(sort)) { o.sort_by = sort; o.sort_direction = $('direction').value; }
    else if (sort === 'none') o.sort_by = 'none';
    if (recent) o.recent = recent;
    if ($('archives').checked) o.include_archives = true;
    return o;
  }
  // A parcel also asks for its row list (the daemon's rows and resolved spec, beside the same Markdown); an estate never,
  // and an estate sends headings_only only when Dan ticked it: each parcel keeps its own default read ({node} its body,
  // {dock} headings), as the estate grammar defines.
  function requestOptions(kind) {
    if (kind === 'parcel') return {...options(), include_rows: true};
    const o = options();
    if (!o.headings_only) delete o.headings_only;
    return o;
  }
  function applied(o, archives = o.include_archives) {
    const parts = [o.headings_only === undefined ? 'each parcel\'s own read' : o.headings_only ? 'headings only' : 'full'];
    if (o.recent) parts.push('recent ' + o.recent);
    if (dated(o.sort_by)) parts.push('by ' + o.sort_by + ', ' + (o.sort_direction === 'asc' ? 'oldest first' : 'newest first'));
    else if (o.sort_by === 'none') parts.push('document order');
    if (archives) parts.push('archives included');
    return parts.join(' · ');
  }
  // The daemon's footer for archived subtrees it left out ("📦 9 archived subtree(s) under this scope were left out;
  // include_archives=true includes them …"): from the reply's count, its notices, or the end of a plain Markdown reply.
  const ARCHIVES_LINE = /📦\s*(\d+)\s+archived subtree\(s\)[^\n]*left out/;
  function archivesLeftOut(data, notices) {
    if (Number.isInteger(data.archives_left_out)) return data.archives_left_out;
    if (Number.isSafeInteger(data.archivesLeftOut) && data.archivesLeftOut > 0) return data.archivesLeftOut;
    const line = notices.find(n => ARCHIVES_LINE.test(n)) || ARCHIVES_LINE.exec(String(data.markdown).slice(-2000))?.[0];
    const count = line ? Number(ARCHIVES_LINE.exec(line)[1]) : 0;
    return count > 0 ? count : 0;
  }
  // ---- Recent roots' store: the pane server's one list for the phone and the desktop (view_roots.py), handed to the
  // history: the marks layer's view-roots kind (marks.js over /api/marks/view-roots, on its shared cadence, so a root the
  // other device opens shows up in an open list), or, on a page without marks.js, Recent roots' own route
  // (/api/view/roots). Every answer is {ok, status, data} with data in the list's shape ({schemaVersion 1, limit, limits,
  // notedMax, roots: [card], opened?}): data only when it is the store's own, so a pane server from before the list (its
  // static 404, a 405 for a POST) reads as missing, never as an error. get(key) reads one listed root's whole inner
  // history without a visit (a saved view's ★ copies it); subscribe(fn) hears the list whenever the kind's cadence or
  // any of its answers changes it.
  async function rootsCall(method, body = null, {keepalive = false, key = null} = {}) {
    try {
      const response = await fetch('/api/view/roots' + (key ? '?' + new URLSearchParams({key}) : ''), method === 'GET' ? {} :
        {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body), ...(keepalive ? {keepalive: true} : {})});
      const data = await response.json().catch(() => null);
      return {ok: response.ok, status: response.status, data: data?.schemaVersion === 1 ? data : null, error: data?.error?.message || data?.error || ''};
    } catch (e) { return {ok: false, status: 0, data: null, error: e.message}; }
  }
  const legacyRoots = {read: () => rootsCall('GET'), write: (body, options) => rootsCall('POST', body, options),
    describe: keys => rootsCall('POST', {schemaVersion: 1, op: 'describe', keys}), get: key => rootsCall('GET', null, {key})};
  function markRoots(kind) {
    // The kind's envelope ({entries: {'view:<root key>': card}, limit, limits, notedMax}) in the list's shape.
    const listOf = (envelope, meta) => ({schemaVersion: 1, ...meta,
      roots: Object.entries(envelope).filter(([k]) => k.startsWith('view:')).map(([k, card]) => ({...card, key: k.slice(5)}))});
    const current = () => listOf(kind.entries(), kind.meta());
    // A refused change on a store that answered before (a root no longer listed: 404 missing) carries the list as Recent
    // roots' own route did, so the history says why; a kind the server does not know (its restart pending) carries none.
    const answer = reply => {
      if (reply.ok) {
        const data = reply.data, out = listOf(data.entries || {}, {limit: data.limit, limits: data.limits, notedMax: data.notedMax});
        if (data.opened) out.opened = data.opened;
        for (const field of ['outcome', 'current', 'keptVersionId', 'snapshotRevision', 'noteSaves']) if (field in data) out[field] = data[field];
        return {ok: true, status: 200, data: out, error: ''};
      }
      const known = kind.available && !kind.gone() && reply.status > 0;
      return {ok: false, status: reply.status, error: reply.error,
        data: known && reply.data?.status ? {...current(), status: reply.data.status, error: reply.error} : null};
    };
    return {read: () => kind.lookup().then(answer), write: (body, options) => kind.send(body, options).then(answer),
      describe: keys => kind.send({schemaVersion: 1, op: 'describe', keys}).then(answer), get: key => kind.lookup({key}).then(answer),
      subscribe: fn => kind.subscribe(() => {
        const readError = kind.status?.() === 'error';
        return fn(kind.gone() ? {ok: false, status: 404, data: null, error: ''}
          : kind.available ? {ok: true, status: 200, data: current(), error: readError ? 'unavailable' : ''}
          : {ok: false, status: 0, data: null, error: readError ? 'unavailable' : ''});
      })};
  }
  const rootsKind = globalThis.opcMarks?.kind?.('view-roots') || null;
  const rootsStore = rootsKind ? markRoots(rootsKind) : legacyRoots;
  // Saved views: the marks layer's view-saved kind (marks.js), and the Edit Note window for their notes: this page's, or
  // the page around's (/m and the desktop sidebar page load note-editor.js; the window then covers the whole screen).
  const savedViews = () => globalThis.opcMarks?.kind?.('view-saved') || null;
  const noteWindow = () => {
    if (globalThis.opcNoteEditor?.open) return globalThis.opcNoteEditor;
    try { return around && around !== globalThis && around.opcNoteEditor?.open ? around.opcNoteEditor : null; } catch (_) { return null; }
  };
  // A choice from the catalog, the handle presets or the spec box. Its default (compact for broad scopes on a
  // phone, the body for a node or symbols, each parcel's own read for an estate) applies unless Headings only was set
  // by hand; then it renders.
  function choose(selection) {
    if (state.headingsChoice === null) $('headings').checked = selection.kind !== 'estate' && narrowPage() && !selection.body;
    const done = render(selection);
    paintPickers();  // the chosen Dock or group is marked in its picker (a handle marks neither)
    return done;
  }
  // The controller keeps its existing history selections; only this boundary constructs the typed wire request.
  // Complex single-parcel specs use the estate ref grammar, with include_rows preserving their run projection.
  function typedRenderRequest(request) {
    const options = request.options || {}, value = request.value;
    if (request.kind === 'estate') return {kind: 'estate', ref: typeof value === 'string' ? value : JSON.stringify(value), options};
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      const keys = Object.keys(value);
      for (const kind of ['node', 'subtree', 'dock', 'group']) {
        if (keys.length === 1 && typeof value[kind] === 'string') return {kind, ref: value[kind], options};
      }
      for (const kind of ['tags', 'symbols']) {
        if (keys.length === 2 && Array.isArray(value[kind]) && typeof value.root === 'string') {
          return {kind, [kind]: value[kind], root: value.root, options};
        }
      }
    }
    return {kind: 'estate', ref: typeof value === 'string' ? value : JSON.stringify(value), options};
  }

  // @beacon[
  //   id=opc-pane@glimpseRender,
  //   slice_labels=opc-pane,opc-view,opc-app-surface,
  //   kind=ast,
  //   comment=Desktop and phone send one discriminated render_request and hold its typed resolution and notices beside exact Markdown and rows. Existing history, latest-request fences, named estates and Refresh retain their owners; independent refresh observation starts alongside the POST and cannot settle or abort it.,
  // ]
  async function render(selection, request = {kind: selection.kind, value: selection.value, options: requestOptions(selection.kind)}) {
    closeWriter();
    pendingRefresh?.stop();
    const seq = ++state.seq;
    state.selection = selection; state.current = {selection, request}; state.busy = true;
    $('doc').dataset.busy = 'true'; $('rows').dataset.busy = 'true'; note('Rendering ' + selection.label + '…'); showStatus();
    let data;
    try {
      const responsePromise = fetch('/api/glimpse/render', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({render_request: typedRenderRequest(request)})});
      watchPendingRefresh(seq);
      const response = await responsePromise;
      data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!response.ok) throw new Error(data.error?.message || data.error || 'HTTP ' + response.status);
      if (typeof data.markdown !== 'string') throw new Error('the reply carried no Markdown');
    } catch (e) {
      if (seq !== state.seq) return false;  // a newer choice is in flight or already shown
      pendingRefresh?.stop();
      state.busy = false; state.error = {label: selection.label, message: e.message};
      $('doc').dataset.busy = 'false'; $('rows').dataset.busy = 'false'; note(''); showStatus();
      return false;
    }
    if (seq !== state.seq) return false;
    pendingRefresh?.stop();
    // One reply, held whole: its Markdown, its rows (absent from an old daemon: no list; [] is an empty list), its spec
    // and the daemon's own status lines for it (shown beside the document, never spliced into the Markdown).
    const held = {markdown: data.markdown, bytes: data.bytes, renderedAt: data.renderedAt, request, label: data.view_resolution?.title || selection.label, selection,
      resolution: data.view_resolution || null, rootSummary: data.root_summary || null,
      rows: Array.isArray(data.rows) ? data.rows : null, spec: data.render_spec && typeof data.render_spec === 'object' ? data.render_spec : null,
      notices: Array.isArray(data.notices) ? data.notices.map(line => typeof line === 'string' ? line : line?.message)
        .filter(line => typeof line === 'string' && line.trim()) : []};
    held.dates = documentDates(held);  // held with this reply; Source/Find/image paints never walk the outline again
    held.view = selection.view || held.request.options || {};
    held.archives = held.request.options?.include_archives === true;
    held.archivesLeftOut = held.archives ? 0 : archivesLeftOut(data, held.notices);
    // A handle read as Node that is a named estate shows that estate (its history entry keeps the node's own name); asked
    // for the node itself (raw), it says it is one.
    held.parcels = selection.bare && !selection.focus ? estateParcels(held) : 0;
    if (held.parcels && !selection.raw) {
      if (selection.entry) history?.rendered(selection.entry, held);
      const shown = await render(estateSelection(selection, held, held.parcels));
      if (shown || state.seq !== seq + 1 || !state.error) return shown;
      // The estate itself could not be rendered: the node, with that error kept above it (its line offers the estate again)
      const failed = state.error, again = await render({...selection, raw: true});
      if (again && !state.error) { state.error = failed; showStatus(); }
      return again;
    }
    // The same gallery again (Refresh, the archives switch) stays on its contact sheet; a new one opens by itself.
    const shownAgain = state.held?.selection === selection && (state.images?.length || 0) > 0;
    state.held = held; state.error = null; state.busy = false;
    if (selection.entry && !selection.estateOf && !selection.focus) history?.rendered(selection.entry, held);
    if (data.markdown.length > 512 * 1024) { note('Painting ' + fmt(data.bytes) + ' bytes…'); await pause(); if (seq !== state.seq) return false; }
    note('');
    $('doc').dataset.busy = 'false'; $('rows').dataset.busy = 'false';
    $('scroll').scrollTop = 0; $('scroll').scrollLeft = 0;
    state.lightbox?.close(); state.compare?.close();
    const sized = paintHeld(true);
    if (!shownAgain) void autoOpen(seq, sized);
    paintRows(!!selection.base);  // a tap keeps the list where it was; a new document starts it at the top
    return true;
  }
  // Refresh: the current request again, exactly (no cache refresh, no new options).
  function refresh() { return state.current ? render(state.current.selection, state.current.request) : Promise.resolve(false); }
  // Full: this scope without headings-only or a recent window (a one-off; the next choice takes its own default).
  // After a row tap, Full and the options apply to the chosen document itself (its whole list), not to the tapped row.
  // A pasted render specification's own `since` window goes too (the request without it; the history entry keeps it).
  function full() {
    const current = state.held?.selection || state.selection, selection = current?.base || current; if (!selection) return Promise.resolve(false);
    $('headings').checked = false; $('recent').value = ''; state.headingsChoice = null;
    const value = selection.value;
    if (value && typeof value === 'object' && !Array.isArray(value) && value.since != null) {
      const {since, ...whole} = value;
      return render({...selection, value: whole});
    }
    return render(selection);
  }
  function applyOptions() { $('direction').hidden = !dated($('sort').value); if (state.selection) void render(state.selection.base || state.selection); }
  // Include archives on or off (the Options switch, or the one tap beside the daemon's footer): the current request again,
  // exactly, with only include_archives changed (a tapped row stays the tapped row); later choices keep the switch.
  function setArchives(on) {
    $('archives').checked = !!on;
    const now = state.current;
    if (!now) { showStatus(); return Promise.resolve(false); }
    const request = JSON.parse(JSON.stringify(now.request));
    request.options = {...(request.options || {})};
    if (on) request.options.include_archives = true; else delete request.options.include_archives;
    return render(now.selection, request);
  }
  // The held reply's own content format: a pasted raw_text specification is painted as plain text, as the dock does.
  function contentFormat(held) {
    const value = held.request?.value, asked = value && typeof value === 'object' ? value.content_format : null;
    return (held.spec?.content_format || asked) === 'raw_text' ? 'raw_text' : 'markdown';
  }

  // ---- paint: the shared renderer's HTML, straight into the document (no sanitizer, no escaping, no frame)
  // @beacon[
  //   id=opc-pane@glimpsePaint,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Paints the held Markdown through GlimpseMd.toHtml (Rendered, or Source with the shared find marks and count; a raw_text spec as plain text) and mounts that HTML from an inert parse: in Rendered its local image paths become /files/ URLs before any request, live folder/glob lines are expanded from their listings, paragraphs of images become contact sheets and the images are collected in heading groups for the lightbox (prepareImages); a document past 200 top-level blocks mounts its first 200 with a counted Show all, never cutting the held Markdown. Then settleImages: the live lines listed (/api/files/list: all again on a fresh reply, else those not listed yet) and the document painted again if that changed it, then the images' sizes read (readImageMeta; every path a listing did not size on a fresh reply, else only unknown ones); returns that promise, its .listed once the listing is painted. The row list is not repainted here (paintRows, once per reply).,
  // ]
  function paintHeld(fresh = false) {
    return paintDocument() ? settleImages(fresh) : Promise.resolve(false);
  }
  function paintDocument() {
    const held = state.held, doc = $('doc');
    if (!held) return false;
    if (!globalThis.GlimpseMd) { doc.textContent = 'Cannot paint: the shared renderer did not load (see above). Copy MD still copies the Markdown.'; showStatus(); return false; }
    const started = performance.now();
    const html = GlimpseMd.toHtml(held.markdown, {view: state.view, contentFormat: contentFormat(held), findRegex: state.find.regex,
      onSearchState: s => { state.find.count = s.count; state.find.current = s.current; }});
    state.painted = html;
    mountHtml(html);
    state.paintMs = Math.round(performance.now() - started);
    showFind(); showStatus(); showImages();
    return true;
  }
  // After a paint: the live gallery lines listed (on a fresh reply every one again, a folder an agent has just added to;
  // else only those not listed yet), the document painted again when that changed it (its scroll kept), then the sizes.
  // The promise resolves with the size read; its .listed once the listing is painted.
  function settleImages(fresh) {
    const held = state.held, current = () => state.held === held;
    if (fresh) state.listedNow = new Set();
    const asked = (state.live || []).filter(path => fresh || !state.listings.has(path)).slice(0, 256);
    const listed = (asked.length ? readListings(asked) : Promise.resolve(false)).then(changed => {
      if (changed && current() && state.view === 'rendered') { const box = $('scroll'), top = box.scrollTop; paintDocument(); box.scrollTop = top; }
      return changed;
    });
    const sized = listed.then(() => (current() ? readImageMeta(fresh) : false));
    sized.listed = listed;
    return sized;
  }
  function take(holder, count) {
    const part = document.createDocumentFragment(); let n = 0;
    while (holder.firstChild && (n < count || holder.firstChild.nodeType !== 1)) { if (holder.firstChild.nodeType === 1) n++; part.append(holder.firstChild); }
    return part;
  }
  function mountHtml(html) {
    const doc = $('doc'), parse = document.createElement('template');
    state.mountToken = {};  // stops an unfinished Show all of the previous paint
    // An inert parse (a template's content): nothing in it loads until it is mounted, so no image is ever requested at
    // the raw path its note names.
    parse.innerHTML = html;
    const holder = parse.content || parse;
    prepareImages(holder);
    state.total = holder.children.length;
    doc.replaceChildren(take(holder, BOUND));
    state.rest = holder.firstChild ? holder : null;
    showMore();
  }

  // ---- images: the lightbox module beside the shared renderer (GlimpseLightbox, /nexus-md/glimpse-lightbox.js, with the
  // vendored PhotoSwipe) maps, groups and shows them; this page supplies the /files/ URLs, the sizes and the chip
  const lightboxApi = () => globalThis.GlimpseLightbox || null;
  const filesUrl = path => '/files' + path.split('/').map(encodeURIComponent).join('/');
  // The whole document (the part past the 200-block bound included), before it goes live: local paths to /files/…,
  // each live folder/glob line as the files it listed (a line not listed yet waits as its labelled tile), contact sheets,
  // the heading groups, and whether it is nothing but images. Source and raw_text show no images.
  function prepareImages(holder) {
    const lb = lightboxApi();
    state.images = null; state.imageOnly = false; state.imagesUnavailable = false; state.live = [];
    if (state.view !== 'rendered' || !state.held || contentFormat(state.held) !== 'markdown') return;
    if (!lb) { state.imagesUnavailable = !!holder.querySelector?.('img'); return; }
    lb.mapImages(holder, filesUrl);
    if (typeof lb.livePaths === 'function') {
      state.live = lb.livePaths(holder);
      if (state.live.length) lb.expandLive(holder, path => state.listings.get(path) || null, filesUrl);
    }
    lb.sheets(holder);
    state.images = lb.collect(holder);
    state.imageOnly = state.images.length > 0 && lb.imageOnly(holder);
    if (state.imageMeta.size) lb.applySizes(holder, path => state.imageMeta.get(path));
  }
  const imageCount = () => (state.images || []).reduce((n, group) => n + group.images.length, 0);
  // The chip beside the status lines (never folded with the Controls): 🖼️ 145 images · 3 groups; a tap opens the lightbox.
  // Beside it on a wide page, ⧉ Side by side for a document with two groups or more.
  function nexusAssetPrefix() {
    const commit = document.querySelector?.('meta[name="opc-nexus-commit"]')?.content?.trim() || '';
    return /^[0-9a-f]{40}$/.test(commit) ? `/src/nexus/${commit}/` : '/src/nexus/';
  }
  function isNexusAssetUrl(url) {
    return typeof url === 'string' && /^\/src\/nexus\/[0-9a-f]{40}\//.test(url);
  }
  function showImages() {
    const count = imageCount(), groups = state.images?.length || 0;
    $('images').hidden = !count && !state.imagesUnavailable;
    $('images-open').hidden = !count;
    $('images-compare').hidden = !compareOffered();
    $('images-text').textContent = count ? fmt(count) + (count === 1 ? ' image' : ' images') + (groups > 1 ? ' · ' + fmt(groups) + ' groups' : '') : '';
    const cut = state.live.map(path => state.listings.get(path)).filter(Boolean), more = cut.some(listing => listing.truncated);
    $('images-note').textContent = state.imagesUnavailable ? `🖼️ The image lightbox did not load (${nexusAssetPrefix()}glimpse-lightbox.js): the pane server needs its restart once.`
      : more ? ' The folders and globs list ' + fmt(cut.reduce((n, l) => n + (l.total || l.files.length), 0)) + ' images; the first ' + fmt(cut.reduce((n, l) => n + l.files.length, 0)) + ' are shown.' : '';
  }
  // Each local image's existence and size (POST /api/files/meta, one call per document): sizes the lightbox before a
  // slide opens and turns a missing file into a labelled tile. A failed read leaves the lightbox to measure each image.
  // On a fresh reply every path is read again, except the files its live listings have just sized.
  async function readImageMeta(all) {
    const paths = [...new Set((state.images || []).flatMap(group => group.images.map(image => image.path)).filter(Boolean))]
      .filter(path => all ? !state.listedNow.has(path) : !state.imageMeta.has(path));
    if (!paths.length) return true;
    try {
      const response = await fetch('/api/files/meta', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({paths})});
      const data = await response.json().catch(() => null);
      if (!response.ok || !Array.isArray(data?.files)) return false;
      for (const row of data.files) if (row && typeof row.path === 'string') state.imageMeta.set(row.path, row);
    } catch (_) { return false; }
    const lb = lightboxApi(), lookup = path => state.imageMeta.get(path);
    lb?.applySizes($('doc'), lookup);
    if (state.rest) lb?.applySizes(state.rest, lookup);
    state.lightbox?.refresh();
    return true;
  }
  // @beacon[
  //   id=opc-pane@glimpseReadListings,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Lists the document's live gallery lines (a folder ending in /, or a glob such as …/shots/*.png) in one POST /api/files/list: each line's listing is held by its path (the image files in the pane's natural name order, an empty list, or the error its tile shows; a pane server without the route says it needs its restart once), each listed file's row is its size for the lightbox; resolves whether what the document shows changed, so settleImages paints it again only then.,
  // ]
  async function readListings(paths) {
    let rows = null, failure = '';
    try {
      const response = await fetch('/api/files/list', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({paths})});
      const data = await response.json().catch(() => null);
      if (response.ok && Array.isArray(data?.lists)) rows = data.lists;
      else failure = response.status === 404 ? 'could not list it: the pane server needs its restart once' : 'could not list it: ' + (data?.error || 'HTTP ' + response.status);
    } catch (e) { failure = 'could not list it: ' + e.message; }
    let changed = false;
    paths.forEach((path, i) => {
      const row = rows ? rows.find(r => r?.path === path) || rows[i] : null;
      const files = Array.isArray(row?.files) ? row.files.filter(f => f && typeof f.path === 'string') : [];
      const listing = row ? {files, total: Number(row.total) || files.length, truncated: row.truncated === true, error: row.error || ''} : {files: [], total: 0, truncated: false, error: failure || 'could not list it'};
      for (const file of files) { state.imageMeta.set(file.path, file); state.listedNow.add(file.path); }
      const before = state.listings.get(path), names = l => l.files.map(f => f.path).join('\n') + '\n' + l.error;
      if (!before || names(before) !== names(listing)) changed = true;
      state.listings.set(path, listing);
    });
    return changed;
  }
  // A new document that is nothing but images (a gallery) opens straight into the lightbox, once its live folders are
  // listed and its sizes are in; Back then lands on its contact sheet. Not while this page is out of sight.
  async function autoOpen(seq, sized) {
    if (state.view !== 'rendered') return false;
    await sized.listed;  // a live folder's images are part of what the gallery holds
    if (seq !== state.seq || !state.imageOnly) return false;
    await sized;  // every image's size is in; nothing opens on a guess after a fixed wait
    const visible = !document.hidden && (document.documentElement?.clientHeight || 0) > 0;
    if (seq !== state.seq || !state.imageOnly || state.lightbox?.isOpen() || !visible) return false;
    return openLightbox(0);
  }
  // @beacon[
  //   id=opc-pane@glimpseOpenLightbox,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens View's image lightbox (GlimpseLightbox.open, PhotoSwipe) at image index on the document's collected groups as one sequence (from the chip, a tap on an image or tile, or a gallery's automatic opening), sized from /api/files/meta; on /m it asks the page around for the whole screen (opcViewImmersive true, then false; a maximized View then asks for it again, opcViewMaximized), Back closes it (its own history entry) and the last image seen is scrolled into view on the contact sheet; an open lightbox just moves there. Without the library it says so.,
  // ]
  function openLightbox(index = 0) {
    const lb = lightboxApi(), groups = state.images;
    if (!lb || !groups?.length) return false;
    if (state.lightbox?.isOpen()) { state.lightbox.goTo(index); return true; }
    const immersive = aroundFn('opcViewImmersive'), whole = embed === 'phone' ? aroundFn('opcViewMaximized') : null;
    // Closing gives /m's screen back; a maximized View takes it again at once.
    state.lightbox = lb.open(groups, {start: index, sizes: image => (image.path ? state.imageMeta.get(image.path) : null),
      onImmersive: on => { immersive?.(on); if (!on && maximizedNow()) whole?.(true); }, onClose: (_last, image) => revealImage(image)});
    if (!state.lightbox) note(`The image lightbox could not open: its library (${nexusAssetPrefix()}photoswipe/photoswipe.umd.min.js) did not load; the pane server needs its restart once.`, true);
    return !!state.lightbox;
  }
  // Side by side is a wide screen's: offered on the desktop (never on a phone or in /m's frame) for two groups or more.
  function compareOffered() { return typeof lightboxApi()?.compare === 'function' && (state.images?.length || 0) >= 2 && !narrowPage(); }
  // @beacon[
  //   id=opc-pane@glimpseOpenCompare,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens View's side-by-side viewer (GlimpseLightbox.compare; the ⧉ Side by side button beside the 🖼️ chip, offered on a wide page only, never on a phone or in /m's frame, for a document of two groups or more, live folders and estates included) on the document's collected groups, the first two or three shown, sized from /api/files/meta; a click on a panel's image opens it in View's own lightbox over it (openLightbox), whose Back and Esc return to the panels; a new document closes it.,
  // ]
  function openCompare() {
    if (!compareOffered()) return false;
    if (state.compare?.isOpen()) return true;
    state.lightbox?.close();
    const viewer = lightboxApi().compare(state.images, {sizes: image => (image.path ? state.imageMeta.get(image.path) : null),
      onOpen: index => openLightbox(index), onClose: () => { if (state.compare === viewer) state.compare = null; }});
    state.compare = viewer;
    return !!viewer;
  }
  // Back on the contact sheet, the last image seen is on screen (scrolled inside the document only, never the page).
  function revealImage(image) {
    const el = image?.element, box = $('scroll');
    if (!el?.isConnected || !box.contains?.(el)) return;
    const r = el.getBoundingClientRect(), b = box.getBoundingClientRect();
    if (r.top < b.top || r.bottom > b.bottom) box.scrollTop += r.top - b.top - (box.clientHeight - r.height) / 2;
  }
  async function showAll() {
    const token = state.mountToken, doc = $('doc');
    while (state.rest?.firstChild && state.mountToken === token) {
      doc.append(take(state.rest, BATCH)); showMore(true);
      await pause();  // yield between batches: the page stays responsive
    }
    if (state.mountToken === token) { state.rest = null; showMore(); }
  }
  function showMore(working = false) {
    const more = $('more'), shown = $('doc').children.length;
    more.hidden = !state.rest;
    $('more-text').textContent = 'Showing ' + fmt(shown) + ' of ' + fmt(state.total) + ' blocks' + (working ? '…' : ' · the whole document is held; Copy MD copies all of it');
    $('show-all').disabled = working;
  }

  // ---- the row list: the daemon's rows painted by the extension's own painter; a tap renders that row's focused view
  // @beacon[
  //   id=opc-pane@glimpseRows,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Paints the held reply's daemon rows above the document with GlimpseMd.renderRowList only (the held spec's sort for timestamps and day lines; the rendered focus selected by its full uuid/ancestor_path/occurrence identity); no list without rows or without the shared export. Every row is painted; past 200 the later rows are hidden with a counted Show all (display only, no fetch). A tap renders that row's focus through the same render and asks for its body on a phone's default compact view; hand-ticked Headings only or a wide page keeps the spec's setting.,
  // ]
  function paintRows(keepScroll = false) {
    const held = state.held, box = $('rows-box'), list = $('rows'), painter = globalThis.GlimpseMd?.renderRowList;
    if (!held?.rows || typeof painter !== 'function') { box.hidden = true; list.replaceChildren(); $('rows-more').hidden = true; paintSplits(); return; }
    const top = keepScroll ? list.scrollTop : 0, focus = held.selection.focus, rows = held.rows;
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    const index = focus ? rows.findIndex(r => r.uuid === focus.uuid && r.occurrence === focus.occurrence && same(r.ancestor_path, focus.ancestor_path)) : -1;
    painter(list, rows, {sortBy: held.spec?.sort_by || held.request.options?.sort_by || 'none',
      sortDir: held.spec?.sort_direction || held.request.options?.sort_direction || 'asc',
      selected: new Set(index < 0 ? [] : [index]), primary: index, onClick: i => tapRow(held, i)});
    box.hidden = false;
    $('rows-count').textContent = fmt(rows.length) + (rows.length === 1 ? ' node' : ' nodes');
    list.scrollTop = top;
    boundRows();
    paintSplits();
  }
  // The first ROW_BOUND rows show; the later painted rows and day lines are hidden, never removed or left unpainted.
  function boundRows() {
    const rows = state.held?.rows || [], over = rows.length > ROW_BOUND, cut = over && !state.rowsAll ? rows[ROW_BOUND - 1]._rowEl : null;
    let after = false;
    for (const node of $('rows').children) { node.hidden = after; if (node === cut) after = true; }
    $('rows-more').hidden = !over;
    $('rows-more-text').textContent = state.rowsAll ? 'Showing all ' + fmt(rows.length) + ' nodes' : 'Showing ' + fmt(ROW_BOUND) + ' of ' + fmt(rows.length) + ' nodes';
    $('rows-all').textContent = state.rowsAll ? 'Show first ' + fmt(ROW_BOUND) : 'Show all';
  }
  function toggleAllRows() { state.rowsAll = !state.rowsAll; boundRows(); }
  // A tap: deep-copy the held spec and replace focus with the daemon's occurrence triple. A phone's default compact
  // view also asks for the body; hand-ticked Headings only or a wide page keeps the spec's setting. Same render and list.
  function tapRow(held, index) {
    const row = held.rows[index];
    if (!row) return;
    if (!held.spec) { note('This list came without a render specification, so a row cannot be opened from it.', true); return; }
    const focus = JSON.parse(JSON.stringify({mode: 'row', uuid: row.uuid, ancestor_path: row.ancestor_path, occurrence: row.occurrence}));
    const value = JSON.parse(JSON.stringify(held.spec)); value.focus = focus;
    if (narrowPage() && state.headingsChoice !== true) value.headings_only = false;
    // Labels describe the focused request; the checkbox remains the chosen base document's option.
    const view = {...held.view, headings_only: value.headings_only};
    const base = held.selection.base || held.selection, name = String(row.name ?? row.text ?? '').trim() || '(untitled)';
    void render({label: base.label + ' › ' + name, kind: 'parcel', value: base.value, body: base.body, base, focus, view},
      {kind: 'parcel', value, options: {include_rows: true, ...($('archives').checked ? {include_archives: true} : {})}});
  }

  // ---- Rendered | Source (⋯) and Source find (its bar; the shared compiler's grammar; marks and count from sourceHtml)
  function setView(view) {
    if (view !== 'rendered' && view !== 'source') return;
    state.view = view;
    if (view === 'rendered') state.find.toSource = false;  // chosen by hand: closing Find leaves it be
    $('scroll').scrollTop = 0;
    paintHeld(); showFind(); paintMenu();
    if (view === 'source') revealCurrent();
  }
  function setFind(query) {
    const compiled = globalThis.GlimpseMd ? GlimpseMd.compileSourceSearch(query) : {ok: false, error: 'renderer missing'};
    state.find.query = query;
    state.find.error = compiled.ok ? '' : (compiled.error || 'bad query');
    state.find.regex = compiled.ok ? compiled.regex : null;
    state.find.count = 0; state.find.current = -1;
    if (state.view !== 'source' && query.trim()) { setView('source'); state.find.toSource = true; }  // find is Source find
    else { paintHeld(); revealCurrent(); }
    showFind();
  }
  // @beacon[
  //   id=opc-pane@glimpseFind,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens or closes View's Find bar (⋯ → Find), the one row under the header row (kept in Maximized): its query typed switches to Source with the shared find marks, ‹ › and Enter / Shift+Enter step through the matches with a count; Done or Escape closes it, clearing the query and going back to Rendered when Find was what showed Source.,
  // ]
  function openFind(open = true) {
    $('findbar').hidden = !open;
    if (open) { $('find').focus?.(); return true; }
    const back = state.find.toSource;
    $('find').value = ''; setFind('');
    if (back) setView('rendered');
    applySplits();
    return false;
  }
  function navigate(dir) {
    const f = state.find;
    if (state.view !== 'source') { if (!f.regex) return; setView('source'); }
    if (!f.regex || f.count <= 0) return;
    let i = f.current + (dir < 0 ? -1 : 1);
    if (i < 0) i = f.count - 1;
    if (i >= f.count) i = 0;
    f.current = i;
    const marks = $('doc').querySelectorAll('mark.glimpse-dock-src-hit');
    marks.forEach(m => m.classList.remove('glimpse-dock-src-hit--current'));
    marks[i]?.classList.add('glimpse-dock-src-hit--current');
    reveal(marks[i]); showFind();
  }
  function revealCurrent() { if (state.view === 'source' && state.find.current >= 0) reveal($('doc').querySelectorAll('mark.glimpse-dock-src-hit')[state.find.current]); }
  // Scroll the match into the middle of the document (and of its own sideways scroller), never the page.
  function reveal(node) {
    if (!node) return;
    const box = $('scroll'), r = node.getBoundingClientRect(), b = box.getBoundingClientRect();
    box.scrollTop += r.top - b.top - (box.clientHeight - r.height) / 2;
    // Sideways only when the match lies past the block's first screen width; otherwise lines keep their start.
    const pre = node.closest('pre');
    if (pre && pre.scrollWidth > pre.clientWidth) {
      const x = r.left - pre.getBoundingClientRect().left + pre.scrollLeft;
      pre.scrollLeft = x + r.width < pre.clientWidth - 16 ? 0 : x - pre.clientWidth / 3;
    }
  }
  function showFind() {
    const f = state.find, count = $('count');
    count.dataset.error = String(!!f.error);
    count.textContent = f.error ? f.error : !f.query.trim() ? '' : state.view !== 'source' ? 'Source' :
      f.count ? (f.current + 1) + ' / ' + fmt(f.count) : f.regex ? 'no matches' : '';
    $('prev').disabled = $('next').disabled = !(f.regex && (state.view !== 'source' || f.count > 0));
  }

  // @beacon[
  //   id=opc-pane@glimpseDocumentDates,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Date caption from the existing daemon rows' own cache timestamps: one node's created/modified or the earliest/latest across every rendered node including heading scaffolding. Focus uses occurrence-exact rows and their preorder spine/subtree; a single root-row means the whole document, multi-focus the selected covering subtrees. No new lookup, source parsing or row reconstruction; row-less estates/old replies omit dates and missing endpoints remain unknown.,
  // ]
  function documentDates(held) {
    const rows = held?.rows;
    if (!rows?.length) return '';  // estates, raw text and an old daemon carry no dated rows
    const focus = held.spec ? held.spec.focus : held.request?.value?.focus;
    let shown = rows;
    if (focus && (focus.mode === 'row' || focus.mode === 'rows')) {
      const picks = focus.mode === 'rows' ? focus.rows : [focus];
      if (picks?.length) {
        const indices = picks.map(pick => rows.findIndex(row => row.uuid === pick.uuid && row.occurrence === pick.occurrence &&
          JSON.stringify(row.ancestor_path) === JSON.stringify(pick.ancestor_path)));
        if (indices.some(i => i < 0)) return '';  // no exact occurrence: don't date a different document
        // The daemon deliberately treats one TOP-LEVEL row as no focus, including the other top-level roots. A
        // mode:rows selection of top-level roots instead keeps only those roots' subtrees (materializer semantics).
        if (!(focus.mode === 'row' && rows[indices[0]].ancestor_path.length === 0)) {
          const keep = new Set();
          for (const index of indices) {
            const depth = rows[index].depth;
            // Contiguous descendants of THIS occurrence, not every repeated uuid/path elsewhere in the outline.
            for (let i = index; i < rows.length && (i === index || rows[i].depth > depth); i++) keep.add(i);
            // Its actual preorder ancestor spine (nearest preceding row at each shallower depth).
            for (let i = index - 1, above = depth; i >= 0 && above > 0; i--) {
              if (rows[i].depth < above) { keep.add(i); above = rows[i].depth; }
            }
          }
          shown = rows.filter((_row, i) => keep.has(i));
        }
      }
    }
    const known = value => typeof value === 'number' && Number.isFinite(value) && !Number.isNaN(new Date(value * 1000).getTime());
    if (!shown.some(row => known(row.created) || known(row.modified))) return '';
    const endpoint = (key, earliest) => {
      if (!shown.every(row => known(row[key]))) return 'unknown';
      const seconds = shown.reduce((at, row) => earliest ? Math.min(at, row[key]) : Math.max(at, row[key]), earliest ? Infinity : -Infinity);
      return new Date(seconds * 1000).toLocaleString([], {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZoneName: 'short'});
    };
    const several = new Set(shown.map(row => row.uuid)).size > 1;
    return (several ? 'Earliest created ' : 'Created ') + endpoint('created', true) + ' · ' +
      (several ? 'Latest modified ' : 'Modified ') + endpoint('modified', false);
  }

  // ---- status: what is shown, from which request, and when (the as-of line, in Options); never a stale document passed off as new
  // @beacon[
  //   id=opc-pane@glimpseStatus,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=Shared held-document and pending-refresh presenter: preserve size dates errors notices and last-successful semantics; one dedicated refresh line paints the current watcher's latest broker sample with its own observedAt in normal and Maximized modes without reparsing content changing focus or settling a render.,
  // ]
  function showStatus() {
    const refresh = $('refresh-status'), refreshText = pendingRefresh?.text() || '';
    if (refresh.textContent !== refreshText) refresh.textContent = refreshText;
    refresh.hidden = !refreshText;
    const held = state.held, asof = $('asof');
    $('size').hidden = !held;
    $('size').textContent = held ? (held.bytes / 1024).toFixed(1) + ' KB' : '';
    const dates = held?.dates || '';
    $('dates').hidden = !dates;
    $('dates').textContent = dates;
    if (held) {
      const o = held.view || held.request.options || {};
      asof.textContent = (state.error ? 'Last successful: ' : '') + held.label + ' · Rendered at ' + clock(held.renderedAt) +
        ' · daemon cache snapshot · ' + applied(o) + ' · ' + fmt(held.bytes) + ' bytes';
      asof.dataset.last = String(!!state.error);
      const compact = [o.headings_only && 'headings only', o.recent && 'recent ' + o.recent].filter(Boolean);
      $('compact').hidden = !compact.length;
      $('compact-text').textContent = 'Compact view: ' + compact.join(' · ') + ', not the whole document.';
    } else if (!state.error && !state.busy) asof.textContent = 'Choose a Dock or a slice group, or paste a handle.';
    else asof.textContent = '';
    // The as-of line sits in Options; the error itself says the document on screen is the last successful one.
    $('error').hidden = !state.error;
    $('error').textContent = state.error ? '⚠ ' + state.error.label + ' · ' + state.error.message + (held ? '\nStill showing the last successful: ' + held.label : '') : '';
    // The daemon's status lines, but its agent-facing archives footer becomes the plain line with its one tap below.
    const notices = (held?.notices || []).filter(line => !ARCHIVES_LINE.test(line));
    $('notices').hidden = !notices.length;
    $('notices').textContent = notices.join('\n');
    const left = held?.archivesLeftOut || 0, included = !!held?.archives;
    $('arch').hidden = !(left || included);
    $('arch-text').textContent = included ? '📦 Archives included (read-only, marked 📦)' : '📦 ' + fmt(left) + ' archived subtree' + (left === 1 ? ' was' : 's were') + ' left out';
    $('arch-toggle').textContent = included ? 'Leave them out' : 'Include them';
    // A named estate opened from its handle: what it is, and one tap to the node itself (or back to the estate)
    const estate = held?.selection?.estateOf, rawEstate = held?.selection?.raw && held.parcels;
    const parcels = n => fmt(n) + (n === 1 ? ' parcel' : ' parcels');
    $('estate').hidden = !(estate || rawEstate);
    $('estate-text').textContent = estate ? '🏛️ Estate · ' + estate.name + ' · ' + parcels(estate.parcels)
      : rawEstate ? '🏛️ This node is a named estate (its note lists ' + parcels(held.parcels) + ')' : '';
    $('estate-toggle').textContent = estate ? 'Show the node' : 'Show the estate';
    paintEmpty();
    paintMax();
    paintMenu();
    syncReadAloud();
  }

  // ---- Copy MD: the whole held Markdown, exactly as the daemon returned it
  function copyText(text, done, failed) {
    const fallback = () => {
      const area = document.createElement('textarea'); area.value = text; area.setAttribute('readonly', ''); area.style.position = 'fixed'; area.style.opacity = '0';
      document.body.append(area); area.select(); let ok = false;
      try { ok = document.execCommand('copy'); } catch (_) { /* reported below */ }
      area.remove(); if (ok) done(); else failed();
    };
    try { navigator.clipboard.writeText(text).then(done, fallback); } catch (_) { fallback(); }
  }
  function copy() {
    const held = state.held;
    if (!held) return note('Nothing rendered yet.');
    copyText(held.markdown, () => note('Copied the whole Markdown · ' + fmt(held.bytes) + ' bytes'),
      () => note('Copy unavailable in this browser · use Source and select the text', true));
  }

  // ---- the panels ⋯ opens (Paste a handle or spec, Options), each its own sheet dropped under the header row; and the
  // empty View: nothing shown yet, its main choices one tap each. One level of folding at most: no fold inside a panel.
  const PANELS = ['paste', 'opts'];
  // Under the header row (or the top of the frame while it is away): a dropped sheet's panel starts there.
  function dropTop() { const row = $('hist-nav').getBoundingClientRect?.(); return Math.round((row?.height ? row.bottom : 4) + 4); }
  // @beacon[
  //   id=opc-pane@glimpseOpenPanel,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens one of the panels View's ⋯ menu (and the empty View) leads to, dropped under the header row over the document: paste (a handle read as Node, Subtree or Dock, or a parcel or estate spec; rendering one closes it) or opts (Options: the as-of line, then Headings only, Include archives, order, direction and recent, which re-render at once while it stays open). Opening one closes the menu, the other panel and Recent roots; Close, the backdrop or Escape close it. On a keyboard device the panel's first field takes the focus.,
  // ]
  function openPanel(name) {
    if (!PANELS.includes(name)) return false;
    toggleMenu(false); history?.closeAll(); closePanels();
    const panel = $(name);
    panel.style?.setProperty?.('--g-drop-top', dropTop() + 'px');
    panel.hidden = false;
    if (!globalThis.matchMedia?.('(pointer: coarse)').matches) (name === 'paste' ? $('handle') : $('headings')).focus?.();  // a keyboard at hand; never a phone's
    return true;
  }
  const panelOpen = () => PANELS.find(name => !$(name).hidden) || null;
  function closePanels() { for (const name of PANELS) $(name).hidden = true; }
  // A new root chosen by hand (a picker row, a pasted handle, a spec): its panel closes and the document takes the room.
  function chosenHere(rendering) { closePanels(); return rendering; }
  // Nothing shown yet (no document, none on its way): the empty View offers Recent roots, Saved views, Docks, Slice groups and Paste.
  function paintEmpty() { $('empty').hidden = !!state.held || state.busy; }
  // The outline's default: folded to one line on a phone (a frame or screen under 600 px wide), open on the iPad and the
  // desktop; a tap on its line folds or opens it for the rest of the page's life.
  const phoneWidth = () => !!globalThis.matchMedia?.('(max-width: 599px)').matches;

  // ---- the two modes: View as it is (the header row, the outline, the status lines, the document) and Maximized (the
  // document fills View; only the header row stays, ⋯ and Find included). Maximize sits at the right of the header row,
  // kept on this device; it applies while a document is shown. In /m it asks the page around for its own screen
  // (opcViewMaximized: the top bar and tabs away, the text box kept), as the image lightbox does (opcViewImmersive).
  const MAX_KEY = 'pane_view_max_v1:' + embed;
  const MAXIMIZE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const RESTORE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const maxed = {on: (() => { try { return globalThis.localStorage?.getItem(MAX_KEY) === '1'; } catch (_) { return false; } })(), shown: null};
  const maximizedNow = () => maxed.on && !!state.held;
  function paintMax() {
    const now = maximizedNow(), button = $('max'), page = document.documentElement;
    if (page?.dataset) page.dataset.viewMax = String(now);
    const label = maxed.on ? 'Restore: the outline and the status lines again' : 'Maximize: only this row and the document';
    if (button.getAttribute('aria-pressed') !== String(maxed.on)) button.innerHTML = maxed.on ? RESTORE : MAXIMIZE;
    button.setAttribute('aria-pressed', String(maxed.on)); button.setAttribute('aria-label', label);
    button.title = label + (maxed.on ? '' : ' (the same button brings everything back)');
    if (now === maxed.shown) return;
    maxed.shown = now;
    if (embed === 'phone') aroundFn('opcViewMaximized')?.(now);
    applySplits();
  }
  // @beacon[
  //   id=opc-pane@glimpseToggleMaximized,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=View's remembered maximize switch keeps the header document and dedicated refresh line while ordinary status and outline hide; errors and writer notes retain their exceptions. Applied with a held document; the phone host gives View extra room without moving the composer.,
  // ]
  function toggleMaximized(on = !maxed.on) {
    maxed.on = !!on;
    try { globalThis.localStorage?.setItem(MAX_KEY, maxed.on ? '1' : '0'); } catch (_) { /* this page only */ }
    history?.closeAll();
    paintMax();
    return maxed.on;
  }
  // /m shows the View tab again (its whole-screen frame may have been given back meanwhile): a maximized View asks again.
  function shown(on = true) {
    hostShown = !!on;
    pendingRefresh?.visibility();
    if (hostShown) { maxed.shown = null; paintMax(); }
  }

  // ---- ⋯ View's menu, on the header row beside maximize, so in every mode (Maximized too) every control is one tap
  // away: where to go (Recent roots, Saved views, Boom, Desk decisions, Docks, Slice groups, Paste a handle or spec), then this view (where it lives, find its writer, Find,
  // Source, Copy MD, Refresh, Options). Source closes the menu to uncover the document; Copy MD keeps it open to show
  // its receipt. The others close it and open their own sheet or panel.
  const menuOpen = () => !$('menu').hidden;
  function paintMenu() {
    const source = state.view === 'source', outer = history?.outer?.status;
    $('menu-open').setAttribute('aria-expanded', String(menuOpen()));
    $('menu-roots').hidden = !outer || outer === 'off';
    $('menu-writer').hidden = $('menu-where').hidden = !nodeHandle();
    $('menu-source').setAttribute('aria-checked', String(source));
    $('menu-source-label').textContent = source ? 'Rendered' : 'Source';
    $('menu-source-note').textContent = source ? 'back to the rendered document' : 'the Markdown itself';
    $('menu-find').disabled = $('menu-copy').disabled = !state.held;
    $('menu-refresh').disabled = !state.current;
  }
  // @beacon[
  //   id=opc-pane@glimpseToggleMenu,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=View's ⋯ menu, dropped from the header row (kept in Maximized): Recent roots, ★ Saved views, 💥 Boom, ⚖️ Desk decisions, Docks, Slice groups, Paste; then this view: Save / Save again, Where it lives, Find the conversation that wrote this (the same nodeHandle visibility), Find, Source ⇄ Rendered (closes to uncover the document), Copy MD (keeps its receipt open), Refresh, Options and standalone ☀. Items keep their whole wrapped height and a menu taller than the frame scrolls inside itself. Outside press Escape or ⋯ close; Up/Down navigate.,
  // ]
  function toggleMenu(open = !menuOpen(), {focus = false} = {}) {
    if (open) {
      history?.closeAll(); closePanels();
      // Dropped from the ⋯ button: the panel starts just under its row and lines up with its right edge.
      const button = $('menu-open').getBoundingClientRect?.(), page = document.documentElement?.clientWidth || globalThis.innerWidth || 0;
      $('menu').style?.setProperty?.('--g-menu-top', Math.round((button?.bottom || 0) + 4) + 'px');
      $('menu').style?.setProperty?.('--g-menu-right', Math.max(8, Math.round(page - (button?.right || page))) + 'px');
      $('menu-copy-note').textContent = 'the whole Markdown';
    }
    $('menu').hidden = !open;
    paintMenu();
    if (open && focus) [...($('menu').querySelectorAll?.('[role^="menuitem"]') || [])].find(b => !b.hidden && !b.disabled)?.focus?.();
    if (!open && focus) $('menu-open').focus?.();
    return open;
  }
  // What ⋯ (and the empty View's buttons) lead to.
  function menuAct(act) {
    const close = () => toggleMenu(false);
    if (act === 'roots') { close(); closePanels(); history?.openRoots(); }
    else if (act === 'saved') { close(); closePanels(); history?.openRoots('saved'); }
    else if (act === 'boom') { close(); openBoom(); }
    else if (act === 'desk') { close(); openDesk(); }
    else if (act === 'docks' || act === 'groups') { close(); closePanels(); openSheet(act === 'docks' ? 'dock' : 'group'); }
    else if (act === 'paste') openPanel('paste');
    else if (act === 'options') openPanel('opts');
    else if (act === 'aloud') openReadAloud();
    else if (act === 'where') { close(); void showAncestors(); }
    else if (act === 'writer') { close(); void findWriter(); }
    else if (act === 'find') { close(); openFind(true); }
    else if (act === 'source') { close(); setView(state.view === 'source' ? 'rendered' : 'source'); }
    else if (act === 'copy') {
      const held = state.held, said = $('menu-copy-note');
      if (!held) return;
      copyText(held.markdown, () => { said.textContent = '✓ Copied · ' + fmt(held.bytes) + ' bytes'; note('Copied the whole Markdown · ' + fmt(held.bytes) + ' bytes'); },
        () => { said.textContent = 'Copy unavailable here: use Source and select the text'; });
    }
    else if (act === 'refresh') { close(); void refresh(); }
  }
  // @beacon[
  //   id=opc-pane@glimpseWireMenu,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Wire View's one actions menu through its owning buttons: clicks on nested labels and receipt notes dispatch the button action (never source-label or copy-note). The empty View's Recent roots, Saved views, Boom, Docks, Slice groups and Paste call the same actions. The same controls serve desktop and phone in normal and Maximized modes; sheets, outside clicks and keyboard navigation retain their owners.,
  // ]
  function wireMenu() {
    $('menu-open').addEventListener('click', event => toggleMenu(!menuOpen(), {focus: event.detail === 0}));
    $('menu').addEventListener('click', event => {
      if (event.target === $('menu')) return void toggleMenu(false);
      const item = event.target.closest?.('button[id^="g-menu-"]');
      if (item && !item.disabled) menuAct(item.id.slice('g-menu-'.length));
    });
    // The empty View's own buttons: the same places, one tap each
    for (const act of ['roots', 'saved', 'boom', 'docks', 'groups', 'paste']) $('empty-' + act).addEventListener('click', () => menuAct(act));
    for (const name of PANELS) {
      $(name + '-close').addEventListener('click', closePanels);
      $(name).addEventListener('click', event => { if (event.target === $(name)) closePanels(); });
    }
    $('menu').addEventListener('keydown', event => {
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
      const items = [...$('menu').querySelectorAll('[role^="menuitem"]')].filter(b => !b.hidden && !b.disabled), at = items.indexOf(document.activeElement);
      event.preventDefault();
      items[(at + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus();
    });
  }

  // ---- the divider between the outline and the document. A thumb or a mouse drags it (pointer capture; touch-action none
  // on the handle), the keys move it (Up/Down 5%, Home/End). It sets the outline's max-height, so a short outline takes only
  // its own height and the document the rest; a drag stops at the content's own height and keeps the document 64 px.
  // Remembered on this device as a fraction of the page's height (localStorage pane_view_splits_v1:‹embed›).
  const SPLIT_KEY = 'pane_view_splits_v1:' + embed, MIN_PART = 40, MIN_DOC = 64;
  const SPLITS = {rows: {target: 'rows', prop: '--g-rows-max'}};
  const splits = (() => { try { const v = JSON.parse(globalThis.localStorage?.getItem(SPLIT_KEY) || '{}'); return v && typeof v === 'object' && !Array.isArray(v) ? v : {}; } catch (_) { return {}; } })();
  const pageHeight = () => $('page').clientHeight || 0;
  const boxHeight = node => node.getBoundingClientRect?.().height || 0;
  function setSplit(name, px) { $('page').style.setProperty?.(SPLITS[name].prop, Math.round(px) + 'px'); }
  // The stored fractions, as px of this page's height; then the document keeps its 64 px (a rotation, a smaller frame).
  function applySplits() {
    const h = pageHeight(); if (!h) return;
    for (const name of Object.keys(SPLITS)) { const f = Number(splits[name]); if (f > 0 && f < 1) setSplit(name, Math.max(MIN_PART, f * h)); }
    fitSplits();
  }
  // The outline gives way; nothing stored changes.
  function fitSplits() {
    let deficit = MIN_DOC - boxHeight($('scroll'));
    if (!pageHeight() || deficit <= 0) return;
    for (const name of Object.keys(SPLITS)) {
      const target = $(SPLITS[name].target), h = boxHeight(target), cut = Math.min(deficit, Math.max(0, h - MIN_PART));
      if (target.hidden || cut <= 0) continue;
      setSplit(name, h - cut); deficit -= cut;
      if (deficit <= 0) break;
    }
  }
  // The divider shows only beside what it sizes: an outline shown and unfolded.
  function paintSplits() {
    $('rows-split').hidden = $('rows-box').hidden || !$('rows-box').open;
    fitSplits();
  }
  // @beacon[
  //   id=opc-pane@glimpseSplitDivider,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=View's horizontal divider between the outline and the document, for a thumb on iOS WebKit or a mouse: pointer capture on a 26 px handle with touch-action none, the drag setting the outline's max-height in px (at least 40, at most the content's own height and what keeps the document 64 px), Up/Down 5% steps and Home/End; the result is remembered per device as a fraction of the page height.,
  // ]
  function splitDivider(name) {
    const divider = $(name + '-split'), target = () => $(SPLITS[name].target);
    let drag = null;
    // How tall the target may get now: its content's own height, and what leaves the document MIN_DOC.
    const natural = node => (node.scrollHeight || 0) + Math.max(0, (node.offsetHeight || 0) - (node.clientHeight || 0));
    const limit = () => { const node = target(), h = boxHeight(node); return Math.max(MIN_PART, Math.min(natural(node) || h, h + Math.max(0, boxHeight($('scroll')) - MIN_DOC))); };
    const set = px => { const value = Math.max(MIN_PART, Math.min(limit(), px)); setSplit(name, value); divider.setAttribute('aria-valuenow', String(Math.round(value))); return value; };
    const save = px => {
      const h = pageHeight(); if (!h) return;
      splits[name] = Math.round(px / h * 1000) / 1000;
      try { globalThis.localStorage?.setItem(SPLIT_KEY, JSON.stringify(splits)); } catch (_) { /* this page only */ }
    };
    const finish = () => {
      if (!drag) return;
      const px = drag.px; drag = null;
      divider.classList.remove('dragging'); document.body?.classList?.remove('g-dragging');
      if (px !== null) save(px);
    };
    divider.addEventListener('pointerdown', event => {
      if (event.button) return;  // the main button; a touch or a pen reports 0
      event.preventDefault(); divider.focus?.({preventScroll: true});
      try { divider.setPointerCapture?.(event.pointerId); } catch (_) { /* the drag still works over the handle */ }
      drag = {id: event.pointerId, y: event.clientY, start: boxHeight(target()), max: limit(), px: null};
      divider.classList.add('dragging'); document.body?.classList?.add('g-dragging');
    });
    divider.addEventListener('pointermove', event => {
      if (!drag || drag.id !== event.pointerId) return;
      event.preventDefault();
      drag.px = Math.max(MIN_PART, Math.min(drag.max, drag.start + event.clientY - drag.y));
      setSplit(name, drag.px); divider.setAttribute('aria-valuenow', String(Math.round(drag.px)));
    });
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) divider.addEventListener(type, finish);
    divider.addEventListener('keydown', event => {
      const h = pageHeight(), now = boxHeight(target());
      let px = null;
      if (event.key === 'ArrowUp' || event.key === 'ArrowDown') px = now + (event.key === 'ArrowUp' ? -1 : 1) * h * 0.05;
      else if (event.key === 'Home') px = MIN_PART;
      else if (event.key === 'End') px = limit();
      if (px === null) return;
      event.preventDefault(); save(set(px));
    });
  }

  // ---- the catalog (favorite Docks, slice groups): read once; a failure never blocks a pasted handle. Its errors show
  // under the document's status lines. The Dock list's two switches (All Docks, Local Docks, on its sheet) are remembered
  // on this device and re-read the Docks alone.
  const DOCKS_KEY = 'pane_view_dock_list_v1:' + embed;
  const dockList = (() => { try { const v = JSON.parse(globalThis.localStorage?.getItem(DOCKS_KEY) || '{}'); return {all: v?.all === true, local: v?.local === true}; } catch (_) { return {all: false, local: false}; } })();
  state.docksShown = {all: false, local: false};  // what the Dock list on screen is (the catalog's: the favorites)
  const dockLabel = shown => (shown.all ? 'All' : 'Favorite') + (shown.local ? ' + local' : '') + ' Docks';
  // @beacon[
  //   id=opc-pane@glimpseReadCatalog,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=Read the startup Dock and slice-group inventory through its own App request and paint picker errors without gating a pasted node render. Remembered Dock switches may then read Docks again. This is inventory metadata rather than refresh-job status and it owns no polling cadence.,
  // ]
  async function readCatalog() {
    const errors = $('catalog-errors');
    try {
      const response = await fetch('/api/glimpse/catalog');
      const data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!response.ok) throw new Error(data.error?.message || data.error || 'HTTP ' + response.status);
      state.catalog = {docks: data.docks || [], groups: data.groups || []};
      errors.textContent = Array.isArray(data.notices) && data.notices.length
        ? data.notices.map(e => typeof e === 'string' ? e : e.message).filter(Boolean).join('\n')
        : (data.errors || []).map(e => (e.source === 'groups' ? 'Slice groups' : 'Docks') + ' unavailable: ' + (e.error?.message || e.error)).join('\n');
    } catch (e) {
      state.catalog = {docks: [], groups: []};
      errors.textContent = 'Docks and slice groups unavailable (a pasted handle still works) · ' + e.message;
    }
    paintPickers();
    if (dockList.all || dockList.local) await readDocks();
  }
  // @beacon[
  //   id=opc-pane@glimpseReadDocks,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Re-reads View's Dock list as the full-screen picker's switches ask (POST /api/glimpse/docks {all, local}: dock.list favorites_only false and/or include_local, rows with depth and ⭐/Ⓛ marks) and repaints both Dock pickers; the newest read wins; a failure keeps the list on screen, puts the switches back to what it is and says so (a 404 means the pane server still needs its restart).,
  // ]
  async function readDocks() {
    const seq = ++sheet.reads, asked = {...dockList};
    sheet.status = 'Reading ' + dockLabel(asked) + '…'; paintSheet();
    let error = '';
    try {
      const response = await fetch('/api/glimpse/docks', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(asked)});
      const data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!response.ok) throw new Error((data.error?.message || data.error || 'HTTP ' + response.status) + (response.status === 404 ? ' (this list needs the pane server restarted once)' : ''));
      if (seq !== sheet.reads) return false;
      if (data.errors?.length) error = data.errors.map(e => e.error).join('\n');
      else { state.catalog = {...(state.catalog || {groups: []}), docks: Array.isArray(data.docks) ? data.docks : []}; state.docksShown = asked; }
    } catch (e) {
      if (seq !== sheet.reads) return false;
      error = e.message;
    }
    if (error) { Object.assign(dockList, state.docksShown); saveDockList(); }
    sheet.status = error ? '⚠ ' + dockLabel(asked) + ' unavailable, still showing ' + dockLabel(state.docksShown) + ': ' + error : '';
    if (state.catalog) paintPickers(); else paintSheet();
    return !error;
  }
  function saveDockList() { try { globalThis.localStorage?.setItem(DOCKS_KEY, JSON.stringify(dockList)); } catch (_) { /* this page only */ } }
  function setDockList(key, on) { dockList[key] = !!on; saveDockList(); return readDocks(); }

  // ---- the two pickers (view-pickers.js), each its own sheet (⋯ → Docks, Slice groups): Docks nested under their parent
  // Docks, slice groups in the extension's pipe hierarchy; the open slice-group sections are remembered on this device, as
  // the extension remembers them per session
  const OPEN_KEY = 'pane_view_group_sections_v1';
  const openSections = (() => { try { const v = JSON.parse(globalThis.localStorage?.getItem(OPEN_KEY) || '[]'); return new Set(Array.isArray(v) ? v.filter(p => typeof p === 'string') : []); } catch (_) { return new Set(); } })();
  function toggleSection(path) {
    if (openSections.has(path)) openSections.delete(path); else openSections.add(path);
    try { globalThis.localStorage?.setItem(OPEN_KEY, JSON.stringify([...openSections])); } catch (_) { /* not remembered */ }
    paintPickers();
  }
  // The chosen document's Dock or group (its base, after a row tap), marked in its picker.
  function chosen(key) { const s = state.selection?.base || state.selection, v = s?.value; return v && typeof v === 'object' && typeof v[key] === 'string' ? v[key] : null; }
  // The picker's sheet, when open, from the catalog (paintSheet; the catalog read, the Dock switches and a section opened
  // or closed all come through here).
  function paintPickers() {
    if (!state.catalog || !globalThis.opcViewPickers) return;
    paintSheet();
  }

  // ---- a picker's sheet (the whole frame, so the whole phone screen): the list in big rows, a filter, for the Docks the
  // two switches; a tap renders it and closes the sheet (Close, the backdrop or Escape close it too)
  const sheet = {kind: 'dock', filter: '', expandAll: false, reads: 0, status: ''};
  // @beacon[
  //   id=opc-pane@glimpsePickerSheet,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens View's Dock or slice-group picker over the whole frame (⋯ → Docks / Slice groups, or the empty View's buttons), painted by view-pickers.js paintDocks/paintGroups as the Chrome extension nests them (the Docks as the switches last read them, ⭐ marked on an all-Docks list and Ⓛ on a local one; the remembered open slice-group sections, toggleSection): big wrapped rows scrolled to the current Dock or group, a name filter (a Dock keeps the Docks it nests under; groups open every section), the Dock switches All Docks and Local Docks (readDocks) and Open every section for groups; a row tap closes it and renders that pick as a fresh root.,
  // ]
  function openSheet(kind) {
    sheet.kind = kind === 'group' ? 'group' : 'dock'; sheet.filter = ''; $('psheet-filter').value = '';
    $('psheet').hidden = false;
    paintSheet();
    $('psheet-list').querySelector?.('[aria-current="true"]')?.scrollIntoView?.({block: 'center'});
    if (!globalThis.matchMedia?.('(pointer: coarse)').matches) $('psheet-filter').focus?.();  // a keyboard at hand; never a phone's
  }
  function closeSheet() { $('psheet').hidden = true; }
  function paintSheet() {
    if ($('psheet').hidden || !globalThis.opcViewPickers) return;
    const dock = sheet.kind === 'dock', list = $('psheet-list'), catalog = state.catalog || {docks: [], groups: []}, q = sheet.filter.trim();
    $('psheet-docks').hidden = !dock; $('psheet-groups').hidden = dock;
    $('docks-all').checked = dockList.all; $('docks-local').checked = dockList.local; $('groups-open').checked = sheet.expandAll;
    let shown, total;
    if (dock) {
      const filter = opcViewPickers.dockFilter(catalog.docks, q);
      opcViewPickers.paintDocks(list, catalog.docks, {selected: chosen('dock'), marks: {favorite: state.docksShown.all, local: state.docksShown.local}, filter,
        onPick: i => { closeSheet(); void pick('dock', i); }});
      $('psheet-title').textContent = dockLabel(state.docksShown);
      total = catalog.docks.length; shown = filter ? filter.matches.size : total;
    } else {
      opcViewPickers.paintGroups(list, catalog.groups, {selected: chosen('group'), expanded: openSections, expandAll: sheet.expandAll, filter: q,
        onPick: i => { closeSheet(); void pick('group', i); }, onToggle: toggleSection});
      $('psheet-title').textContent = 'Slice groups';
      const leaves = catalog.groups.filter(g => !opcViewPickers.parseSliceGroupName(g.name).isExpander);
      total = leaves.length; shown = q ? leaves.filter(g => String(g.name || '').toLowerCase().includes(q.toLowerCase())).length : total;
    }
    $('psheet-count').textContent = (q ? fmt(shown) + ' of ' : '') + fmt(total);
    $('psheet-status').textContent = sheet.status || (!state.catalog ? 'Reading the catalog…' : q && !shown ? 'Nothing matches “' + q + '”.' : '');
  }
  // Keep the full real name and description already read by the picker; its short group label is source information.
  function pick(kind, index) {
    const row = (kind === 'dock' ? state.catalog?.docks : state.catalog?.groups)?.[Number(index)];
    if (!row || !history) return Promise.resolve(false);
    const metadata = {name: opcViewHistory.middle(row.name, opcViewHistory.NAME_MAX), description: opcViewHistory.descriptionLine(row.description),
      ...(typeof row.description === 'string' ? {metadataVersion: 1} : {})};
    return chosenHere(history.reroot({pick: kind, selection: kind === 'dock' ? {...metadata, label: 'Dock · ' + row.name, kind: 'parcel', value: {dock: row.handle}, body: false}
      : {...metadata, label: 'Slice group · ' + opcViewPickers.groupLabel(row.name), kind: 'parcel', value: {group: row.handle}, body: false}}));
  }

  // ---- the shared renderer's files: a plain message naming what failed, never a substitute renderer
  function checkAssets() {
    const failed = [...(window.glimpseAssetFailures || [])];
    const prefix = nexusAssetPrefix();
    if (!globalThis.GlimpseMd && !failed.some(u => u.includes('glimpse-md-render.js'))) failed.push(`${prefix}glimpse-md-render.js (GlimpseMd missing)`);
    if (!globalThis.marked && !failed.some(u => u.includes('marked.min.js'))) failed.push(`${prefix}marked.min.js (marked missing)`);
    if (!failed.length) return;
    const box = $('assets'); box.hidden = false;
    box.textContent = 'The shared renderer files did not all load: ' + failed.join(', ') + '.\nThe pane serves them from published NEXUS origin/main; ' +
      'restart the pane (bash transcription-pane/start.sh restart) if the asset snapshot is unavailable.';
    for (const url of failed) {
      if (!isNexusAssetUrl(url) || url.includes(' ')) continue;
      fetch(url).then(r => (r.ok ? null : r.json())).then(d => { if (d?.error) box.textContent += '\n' + url + ': ' + d.error; }).catch(() => {});
    }
  }

  // ---- the chooser: catalog picks render at once; a pasted handle reads as Node, Subtree or Dock; a spec is
  // sent as the Parcel or the Estate chosen here (never guessed)
  // One history entry on screen: a pick's own selection, or a handle read as Node, Subtree or Dock (into the handle box).
  // A handle read as Node is bare: its node decides, so a named estate renders as that estate (render).
  function renderEntry(entry) {
    if (entry.selection) return choose({...entry.selection, entry: entry.id});
    const how = ['node', 'subtree', 'dock'].includes(entry.how) ? entry.how : 'node';
    state.how = how; $('handle').value = entry.handle; radio($('handle-form'), 'how', how);
    return choose({label: {node: 'Node', subtree: 'Subtree', dock: 'Dock'}[how] + ' · ' + entry.handle, kind: 'parcel', value: {[how]: entry.handle}, body: how === 'node',
      entry: entry.id, ...(how === 'node' ? {bare: true} : {})});
  }
  // The handle box (a pasted handle): a fresh history rooted at it.
  function renderHandle() {
    const handle = $('handle').value.trim();
    if (!handle) { note('Paste a handle first.'); return Promise.resolve(false); }
    const ruling = rulingIdOf(handle);
    if (ruling) return openDesk(ruling);  // a Desk ruling: its card, never a node read
    return chosenHere(history.reroot({handle, how: state.how, origin: {from: 'pasted'}}));
  }
  // @beacon[
  //   id=opc-pane@glimpseOpenHandle,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=One handle ingress for the desktop phone URL and View bridges: an outside handle roots the existing history as Node unless another read is requested; a View-origin handle adds an entry. renderEntry and choose reach the shared render owner while origins retain their Programs or conversation facts. Desk ruling ids open the existing Desk sheet instead of a Workflowy render.,
  // ]
  function openHandle(handle, how = 'node', origin = null) {
    const h = String(handle || '').trim();
    if (!h) return Promise.resolve(false);
    const ruling = rulingIdOf(h);
    if (ruling) return openDesk(ruling);  // a Desk ruling: its card in ⚖️ Desk decisions, never a Workflowy node
    const read = ['node', 'subtree', 'dock'].includes(how) ? how : 'node';
    if (origin?.from === 'view') return history.push(h, read);
    closeBoom(); closeDesk();
    return history.reroot({handle: h, how: read, origin: origin || {from: 'outside'}});
  }
  // This View shown again (the desktop's 📄 View switch or link): a history another View of this page context changed
  // since (the desktop pane and its OpenCode-mode sheet share one) is taken up and its current entry rendered.
  function resume() {
    void history?.readOuter();  // Recent roots again: the other device may have added to them
    const again = history?.sync();
    return again ? renderEntry(again) : Promise.resolve(false);
  }
  // @beacon[
  //   id=opc-pane@glimpseReturnPoint,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Captures one plain-data return point for the surrounding frame host: the existing trail, held reply, render options and reading position; no document, window, callback or second navigation history is retained.,
  // ]
  function returnPoint() {
    const controls = Object.fromEntries(['headings', 'archives', 'sort', 'direction', 'recent'].map(id =>
      [id, ['headings', 'archives'].includes(id) ? $(id).checked : $(id).value]));
    return JSON.parse(JSON.stringify({trail: history.snapshot(true), held: state.held, view: state.view, how: state.how,
      headingsChoice: state.headingsChoice, controls, rowsAll: state.rowsAll, rowsOpen: $('rows-box').open,
      full: !state.rest, top: $('scroll').scrollTop, left: $('scroll').scrollLeft, rowsTop: $('rows').scrollTop}));
  }
  // Restore through the existing painters, not a new render request: Back works even while the daemon is unavailable.
  // @beacon[
  //   id=opc-view@restore-return-point,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=Restores the existing report return point through held-document painters without a render; first retires pending refresh observation and invalidates the old render sequence so neither a late status nor an old body can overwrite the restored reading.,
  // ]
  async function restorePoint(point) {
    pendingRefresh?.stop();
    const seq = ++state.seq;
    state.busy = false; state.error = null;
    $('doc').dataset.busy = 'false'; $('rows').dataset.busy = 'false';
    history.restore(point.trail);
    state.held = point.held; state.selection = point.held?.selection || null;
    state.current = point.held ? {selection: point.held.selection, request: point.held.request} : null;
    state.view = point.view; state.how = point.how; state.headingsChoice = point.headingsChoice; state.rowsAll = point.rowsAll;
    for (const [id, value] of Object.entries(point.controls)) {
      if (typeof value === 'boolean') $(id).checked = value; else $(id).value = value;
    }
    $('rows-box').open = point.rowsOpen;
    await paintHeld();
    if (seq !== state.seq) return;
    paintRows();
    if (point.full) await showAll();
    if (seq !== state.seq) return;
    $('scroll').scrollTop = point.top; $('scroll').scrollLeft = point.left; $('rows').scrollTop = point.rowsTop;
  }
  // A handle tapped on this page (handle-links.js): in Boom's sheet a fresh root (fromBoom); in the root's pop-up a new
  // root (its card's session the active one; the root's own handle just shows the root again), anywhere else in View a new entry.
  function openFromPage(handle, context = null) {
    const ruling = rulingIdOf(handle);
    if (ruling) return openDesk(ruling);  // a Desk ruling tapped anywhere in View: its card, never a node
    const node = context?.node || null;
    if (node?.closest?.('#g-boom')) return fromBoom(handle);
    if (node?.closest?.('#g-desk')) return fromDesk(handle);
    if (node?.closest?.('#g-anc')) { closeAncestors(); return history.push(handle, 'node'); }  // an ancestor, opened in View
    if (history.inPosition(node)) {
      const root = history.root(), key = opcViewHistory.handleKey;
      if (root && !root.selection && key(root.handle) && key(root.handle) === key(handle)) return history.go(0);
      return history.reroot({handle, how: 'node', origin: {from: 'position', active: history.positionSession(node)}});
    }
    return history.push(handle, 'node');
  }
  function bodyParcel(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
    if (value.ref && value.kind === 'node' && value.how !== 'subtree') return true;
    const keys = Object.keys(value).filter(k => !['alias', 'title', 'root'].includes(k));
    return keys.length === 1 && (keys[0] === 'node' || keys[0] === 'symbols');
  }

  // ---- named estates: a node whose note is wholly parcel lines (estates [ap:D2XQXO], skill [ap:CDE6YO] §8), recognised
  // as the daemon's estate grammar recognises one parcel per line (glimpse_estate_payload's _parse_note_lines with
  // simple_form's validity): blank lines are fine, a leading "↩ moved from" / "↩ derived from" provenance is inert, the
  // note may be one fenced block or one whole JSON payload (a Saved-Tabs export); a bare name must be a slice group the
  // catalog lists (else, without a catalog, the node stays a node). One other line, and it is a plain node: never the
  // daemon's tolerant scan for JSON inside prose.
  const PARCEL_FORMS = ['group', 'dock', 'tags', 'symbols', 'node', 'subtree'], BLOB_KEYS = ['kind', 'group_id', 'root_uuid', 'lightning', 'selection'];
  const PARCEL_SETTINGS = ['roles', 'read', 'load', 'note', 'view', 'entries'], SPEC_KINDS = ['raw_root', 'slice', 'slice_override', 'lightning_rod'];
  const PARCEL_HANDLE = /^(?:\[ap:[A-Za-z0-9]+\]|\[[0-9a-f]{8}(?:[0-9a-f-]*[0-9a-f])?\]|[0-9a-f]{8}(?:[0-9a-f-]*[0-9a-f])?)$/i;
  const isObject = v => !!v && typeof v === 'object' && !Array.isArray(v), filled = v => typeof v === 'string' && !!v.trim();
  function looseJson(text) {
    try { return {ok: true, value: JSON.parse(text)}; } catch (_) { /* below */ }
    if (text.includes('\u00a0')) { try { return {ok: true, value: JSON.parse(text.replace(/\u00a0/g, ' '))}; } catch (_) { /* not JSON */ } }
    return {ok: false};
  }
  // A bare string: a handle (in a note it can only be a Dock; the daemon says so if it is not), else a slice-group name
  // the catalog lists (its id, its whole name, or its short name after the last |); a path or URI is never a parcel.
  function bareParcel(text, groups) {
    const s = String(text).trim();
    if (!s || s.includes('://') || /^[/~]/.test(s) || s.includes('\\')) return false;
    if (PARCEL_HANDLE.test(s)) return true;
    const low = s.toLowerCase(), short = name => String(name || '').split('|').pop().trim().toLowerCase();
    return (groups || []).some(g => g.handle === s || String(g.name || '').trim().toLowerCase() === low || short(g.name) === low);
  }
  // One decoded entry, valid as the daemon's _coerce_entry takes it: a qualified parcel (short, or the long {ref, kind}),
  // {lens}, a {spec} wrapper, a bare render_spec blob, or a string.
  function parcelEntry(v, groups) {
    if (typeof v === 'string') return bareParcel(v, groups);
    if (!isObject(v)) return false;
    const has = k => Object.prototype.hasOwnProperty.call(v, k), keys = Object.keys(v), kind = String(v.kind ?? '').trim().toLowerCase();
    if (has('ref') || kind === 'file' || kind === 'uri') {
      if (PARCEL_SETTINGS.some(has) || !['slice_group', 'dock', 'node'].includes(kind) || !filled(v.ref) || keys.some(k => !['ref', 'kind', 'how', 'descend', 'alias'].includes(k))) return false;
      if (has('how') && (kind !== 'node' || !['note', 'subtree'].includes(String(v.how).trim().toLowerCase()))) return false;
      return !has('descend') || kind === 'dock' && typeof v.descend === 'boolean';
    }
    if (has('lens')) return isObject(v.lens) && keys.every(k => ['lens', 'alias', 'title'].includes(k));
    const forms = PARCEL_FORMS.filter(has);
    if (has('descend') && !has('dock')) return false;
    if (forms.length && BLOB_KEYS.some(has)) return false;
    if (isObject(v.spec)) return true;
    if (!forms.length) return SPEC_KINDS.includes(kind) || ['group_id', 'root_uuid', 'lightning', 'selection'].some(k => v[k] != null);
    if (forms.length > 1 || PARCEL_SETTINGS.some(has)) return false;
    const form = forms[0], value = v[form];
    const allowed = form === 'group' ? ['group', 'alias', 'title', 'url'] : form === 'node' || form === 'subtree' ? [form, 'alias']
      : form === 'dock' ? ['dock', 'alias', 'descend', 'recursive'] : [form, 'alias', 'root'];
    if (keys.some(k => !allowed.includes(k))) return false;
    if (form === 'tags' || form === 'symbols') return Array.isArray(value) && value.length > 0 && value.every(filled) && filled(v.root);
    if (form === 'dock' && ['descend', 'recursive'].some(k => has(k) && typeof v[k] !== 'boolean')) return false;
    return filled(value);
  }
  // How many parcels a note lists, or 0 when it is not wholly a named estate.
  // @beacon[
  //   id=opc-pane@glimpseEstateLines,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Whether a node's note is wholly a named estate, as the daemon's one-parcel-per-line grammar reads it: blank lines and a leading ↩ provenance skipped, one whole fenced block or one whole JSON payload (a Saved-Tabs export) allowed, then every line a parcel (a qualified short or long form, {lens}, {spec}, a render_spec blob, a handle, or a slice-group name the catalog lists; never a path or URI); returns the parcel count, 0 for a plain node (one other line is enough; no tolerant scan for JSON inside prose).,
  // ]
  function estateLines(note, groups) {
    const lines = String(note || '').split(/\r?\n/);
    let start = 0;
    while (start < lines.length && (!lines[start].trim() || /^↩ (?:moved|derived) from /.test(lines[start]))) start++;
    let text = lines.slice(start).join('\n').trim();
    const fence = /^```[ \t]*[A-Za-z0-9_+.-]*[ \t]*\r?\n([\s\S]*?)```$/.exec(text);
    if (fence) text = fence[1].trim();
    if (!text) return 0;
    const whole = looseJson(text);  // one JSON value, a pretty-printed payload (a Saved-Tabs export) included, is not lines
    if (whole.ok && Array.isArray(whole.value)) return whole.value.length && whole.value.some(e => parcelEntry(e, groups)) ? whole.value.length : 0;
    if (whole.ok && isObject(whole.value)) return parcelEntry(whole.value, groups) ? 1 : 0;
    let count = 0;
    for (const raw of text.split('\n')) {
      const line = raw.trim();
      if (!line) continue;
      const json = looseJson(line);
      if (!json.ok && /[{[]/.test(line) && !PARCEL_HANDLE.test(line)) return 0;  // braces that are not JSON: prose
      if (Array.isArray(json.value) || !parcelEntry(json.ok ? json.value : line, groups)) return 0;
      count++;
    }
    return count;
  }
  // The parcels a Node read's note lists (the reply is "# ‹its name›" then the note), or 0.
  function estateParcels(held) {
    const markdown = String(held?.markdown || ''), name = /^#[ \t][^\n]*(?:\n|$)/.exec(markdown);
    return estateLines(name ? markdown.slice(name[0].length) : markdown, state.catalog?.groups || []);
  }
  // The estate a Node read named: the daemon's glimpse.estate on that node (its uuid, from the reply's row), labelled
  // Estate · ‹its name›; the node read stays at hand for one tap back (estateOf.node).
  // @beacon[
  //   id=opc-pane@glimpseEstateSelection,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The re-render of a tapped or pasted handle whose Node read is a named estate (render calls it when estateParcels counts parcels and Dan did not ask for the node itself): kind estate on the node's uuid, so the daemon renders every parcel with its own default read (no headings_only unless ticked), labelled Estate · ‹the node's name› with the parcel count; the history entry keeps the node's name, and the estate line's one tap (toggleEstate) shows the raw node or comes back. A gallery estate opens straight into the lightbox like a gallery node.,
  // ]
  function estateSelection(node, held, parcels) {
    const name = opcViewHistory.nameFrom(held) || node.value?.node || '';
    const handle = held.rows?.[0]?.uuid || node.value?.node;
    const {raw: _raw, ...plain} = node;
    return {label: 'Estate · ' + name, kind: 'estate', value: handle, body: false, entry: node.entry,
      estateOf: {node: plain, name, parcels, handle}};
  }
  // One tap: from the estate to the node itself (its note as written), or back.
  function toggleEstate() {
    const held = state.held, selection = held?.selection;
    if (selection?.estateOf) return choose({...selection.estateOf.node, raw: true});
    if (selection?.raw && held.parcels) return choose(estateSelection(selection, held, held.parcels));
    return Promise.resolve(false);
  }
  function renderSpec() {
    const text = $('spec').value.trim(), kind = state.specKind;
    if (!text) { note('Type a parcel or an estate first.'); return Promise.resolve(false); }
    let value = text;
    if (text.startsWith('{')) { try { const parsed = JSON.parse(text); if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) value = parsed; } catch (_) { /* sent as typed; the pane says what is wrong */ } }
    const short = opcViewHistory.middle(text);
    return chosenHere(history.reroot({pick: kind === 'estate' ? 'estate' : 'parcel',
      selection: {label: (kind === 'estate' ? 'Estate · ' : 'Parcel · ') + short, kind, value, body: kind === 'parcel' && bodyParcel(value)}}));
  }
  function radio(group, attr, value) { for (const b of group.querySelectorAll('[role="radio"]')) b.setAttribute('aria-checked', String(b.dataset[attr] === value)); }

  // ---- where the node on screen lives: its ancestors, the daemon's node.ancestors chain (F3: H1 = the root, ⚓ ⭐ Ⓛ 🗺️ 📄
  // markers, the leaf UUID), painted by the shared renderer in a pop-up over View
  // The one node the document is about: a tapped row, else a Node / Subtree / Dock handle (picked, pasted or opened from
  // outside, or a parcel naming one), else a formal spec's raw root, else a named estate's own node; a slice group, a tag
  // or symbol selection or an estate typed as a spec has none.
  function nodeHandle(held = state.held) {
    const selection = held?.selection;
    if (!selection) return null;
    if (typeof selection.focus?.uuid === 'string' && selection.focus.uuid) return selection.focus.uuid;
    if (['node', 'subtree', 'dock'].includes(held.resolution?.kind) && held.resolution.canonical_handle) {
      return held.resolution.canonical_handle;
    }
    if (selection.estateOf) return selection.estateOf.handle || null;  // a named estate shown: where its node lives
    const value = (selection.base || selection).value;
    if (!value || typeof value !== 'object' || Array.isArray(value) || selection.kind === 'estate') return null;
    for (const key of ['node', 'subtree', 'dock']) if (typeof value[key] === 'string' && value[key].trim()) return value[key].trim();
    if (typeof value.ref === 'string' && value.ref.trim() && (value.kind === 'node' || value.kind === 'dock')) return value.ref.trim();
    if (typeof value.root_uuid === 'string' && value.root_uuid && !value.group_id && !value.group_name && !value.lightning) return value.root_uuid;
    return null;
  }
  const anc = {seq: 0, key: null, markdown: '', uuids: 'leaf'};
  // @beacon[
  //   id=opc-pane@glimpseAncestors,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The where button (beside the root card, shown while one node is rendered: nodeHandle) opens View's ancestors pop-up: POST /api/glimpse/ancestors {handle, uuids} reads the daemon's node.ancestors F3 Markdown (Leaf UUID, or Every level for a UUID under each ancestor) and paints it with GlimpseMd.toHtml; the newest read wins, the same chain is not read twice, a failure says why (a 404: the pane server still needs its restart); Copy copies the Markdown; a handle tapped in it opens in View and closes it.,
  // ]
  async function showAncestors(uuids = anc.uuids) {
    const handle = nodeHandle();
    if (!handle) return false;
    $('anc').hidden = false;
    anc.uuids = uuids === 'every-level' ? 'every-level' : 'leaf'; radio($('anc'), 'uuids', anc.uuids);
    $('anc-title').textContent = 'Where ' + opcViewHistory.shortHandle(handle) + ' lives';
    const key = handle + ' ' + anc.uuids;
    if (key === anc.key && anc.markdown) return true;  // already on screen
    const seq = ++anc.seq, doc = $('anc-doc');
    anc.key = key; anc.markdown = '';
    $('anc-status').textContent = 'Reading where it lives…'; doc.dataset.busy = 'true';
    try {
      const response = await fetch('/api/glimpse/ancestors', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({handle, uuids: anc.uuids})});
      const data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!response.ok) throw new Error((data.error?.message || data.error || 'HTTP ' + response.status) + (response.status === 404 ? ' (this needs the pane server restarted once)' : ''));
      if (typeof data.markdown !== 'string') throw new Error('the reply carried no Markdown');
      if (seq !== anc.seq) return false;
      anc.markdown = data.markdown;
    } catch (e) {
      if (seq !== anc.seq) return false;
      anc.key = null; doc.dataset.busy = 'false';
      $('anc-status').textContent = '⚠ Could not read where it lives: ' + e.message;
      return false;
    }
    $('anc-status').textContent = ''; doc.dataset.busy = 'false';
    if (globalThis.GlimpseMd) doc.innerHTML = GlimpseMd.toHtml(anc.markdown, {view: 'rendered', contentFormat: 'markdown', findRegex: null});
    else doc.textContent = anc.markdown;
    $('anc-scroll').scrollTop = 0;
    return true;
  }
  function closeAncestors() { $('anc').hidden = true; }
  function copyAncestors() {
    if (!anc.markdown) return;
    copyText(anc.markdown, () => { $('anc-status').textContent = 'Copied the ancestor chain'; },
      () => { $('anc-status').textContent = 'Copy unavailable in this browser · select the text'; });
  }

  let writerSeq = 0;
  const writer = {handle: null, documentSeq: null, data: null};
  function closeWriter() { $('writer').hidden = true; ++writerSeq; }
  function paintWriters(data) {
    const list = $('writer-list');
    list.replaceChildren();
    const stamp = value => value ? new Date(value * 1000).toLocaleString() : 'time unavailable';
    const size = value => Number.isFinite(value) ? fmt(value) + ' bytes' : 'size unavailable';
    for (const candidate of data.candidates || []) {
      const card = document.createElement('div');
      card.className = 'g-pos-card';
      const button = (label, detail, call = null) => {
        const b = document.createElement('button'), name = document.createElement('span'), meta = document.createElement('small');
        b.type = 'button'; b.className = 'g-writer-open' + (call ? ' g-writer-call' : '');
        name.textContent = label; meta.textContent = detail; b.append(name, meta);
        b.addEventListener('click', () => void findWriter({candidate: candidate.id, ...(call ? {call: call.key} : {})}));
        card.append(b);
      };
      button(candidate.title || candidate.id, [candidate.backend, candidate.id, 'Created ' + stamp(candidate.created),
        candidate.archived ? '📦 History' : ''].filter(Boolean).join(' · '));
      for (const call of candidate.calls || []) {
        button(call.verb || 'Writing call', stamp(call.time || call.writtenAt) + ' · Input ' + size(call.inputBytes) +
          ' · Output ' + size(call.outputBytes), call);
      }
      const detail = [candidate.callsNote, candidate.callCount > (candidate.calls || []).length ?
        fmt(candidate.callCount - (candidate.calls || []).length) + ' more writing calls not shown.' : ''].filter(Boolean).join(' ');
      if (detail) { const hint = document.createElement('small'); hint.textContent = detail; card.append(hint); }
      list.append(card);
    }
    $('writer-foot').textContent = [
      data.omittedCandidates ? fmt(data.omittedCandidates) + ' more candidate conversations not shown.' : '',
      data.omittedCalls ? fmt(data.omittedCalls) + ' more writing calls not shown (about 50 total matches).' : '',
      data.sources ? 'Searched: ' + data.sources : '',
      ...(data.warnings || [])
    ].filter(Boolean).join('\n');
  }
  // @beacon[
  //   id=opc-pane@glimpseFindWriter,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=View's writer lookup keeps conversation choices and their cheap writing-call facts in an ordinary View sheet until Find again or a new document. Ambiguous results never auto-open; a row requests that candidate and optional call key, then uses the unchanged read-only opcShowTurn bridge. A sole candidate still opens directly. Each press is stamped before its request; newer presses, Close and document changes beat late replies. No history, saved-view, target or draft writes.,
  // ]
  async function findWriter(choice = {}) {
    const pressedAt = Date.now();
    const handle = nodeHandle(), held = state.held, seq = ++writerSeq;
    if (!handle) return false;
    toggleMenu(false); closePanels(); history?.closeAll(); closeSheet(); closeAncestors(); closeBoom(); closeDesk();
    $('writer').hidden = false;
    $('writer-title').textContent = 'Writing conversations for ' + opcViewHistory.shortHandle(handle);
    const say = text => {
      const line = String(text).replace(/\s+/g, ' ').trim();
      $('writer-status').textContent = line; note(line, false, true);
    };
    const current = () => seq === writerSeq && held === state.held && handle === nodeHandle() && !state.busy;
    if (!choice.refresh && !choice.candidate && writer.documentSeq === state.seq && writer.handle === handle && writer.data?.candidates?.length) {
      say('Choose a conversation or a writing call. Find again reads the sources again.');
      return true;
    }
    if (!choice.candidate) {
      writer.handle = handle; writer.documentSeq = state.seq; writer.data = null;
      $('writer-list').replaceChildren(); $('writer-foot').textContent = '';
    }
    say('Finding the writing conversation for ' + handle + '…');
    try {
      const response = await fetch('/api/glimpse/writer', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({handle, ...(choice.candidate ? {candidate: choice.candidate} : {}), ...(choice.call ? {call: choice.call} : {})})});
      const data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!current()) return false;
      if (!response.ok) throw new Error((data.error?.message || data.error || 'HTTP ' + response.status) + (response.status === 404 ? ' (this needs the pane server restarted once)' : ''));
      if (!choice.candidate) { writer.data = data; paintWriters(data); }
      if (data.found && data.ambiguous && !choice.candidate) {
        say(data.message || 'Several candidate conversations; choose one from the list.'); return true;
      }
      if (!data.found || !data.turn) { say(data.message || 'No writing conversation found for ' + handle + '.'); return false; }
      const show = aroundFn('opcShowTurn');
      if (!show) { say('This page cannot open the writing conversation for ' + handle + '; open View in the Manager App.'); return false; }
      const opened = await show({...data.turn, readOnly: true, pressedAt});
      if (!current()) return false;
      say(opened ? data.message || 'Opened the writing conversation for ' + handle + '.' : 'Could not open the writing conversation for ' + handle + '.');
      if (opened) closeWriter();
      return !!opened;
    } catch (error) {
      if (current()) say('Could not find the writing conversation for ' + handle + ': ' + error.message);
      return false;
    }
  }

  // ---- 💥 Boom (⋯ → Boom, or the empty View): boom.js's component in a sheet over the whole frame, mounted the first time it
  // opens and kept while closed (its list, selection and payloads), so opening it again is instant. This page is only its
  // host: the component never reaches View's history, and a handle it opens (its 📄 button, or a handle tapped in a
  // program's text: openFromPage) closes the sheet and roots View there, as a pick does. No request until it opens.
  let boom = null;
  const boomOpen = () => !$('boom').hidden;
  // @beacon[
  //   id=opc-pane@glimpseOpenBoom,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens View's Boom sheet over the whole frame (⋯ → Boom, the empty View's Boom): closes the menu, panels, Recent roots and the pickers, mounts opcBoom once into #g-boom-host (transport POST /api/boom, open = fromBoom, close = closeBoom, dense on the desktop) and shows it, which reads the list again; without boom.js it says so in the sheet. closeBoom hides it and stops its clock; fromBoom closes it and opens the handle as a fresh root (openHandle, origin outside · where Boom), never touching drafts, the Send target or the conversation.,
  // ]
  function openBoom() {
    toggleMenu(false); closePanels(); history?.closeAll(); closeSheet(); closeAncestors();
    $('boom').hidden = false;
    syncReadAloud();
    if (!boom) {
      const api = globalThis.opcBoom;
      if (!api?.mount) { $('boom-host').textContent = 'Boom did not load (/boom.js): reload the page; the pane serves it from transcription-pane/static.'; return false; }
      boom = api.mount($('boom-host'), {open: fromBoom, close: closeBoom, dense: embed === 'desktop'});
    }
    void boom.show();
    return true;
  }
  function closeBoom() { $('boom').hidden = true; boom?.hide(); syncReadAloud(); }
  function fromBoom(handle) {
    closeBoom();
    return openHandle(handle, 'node', {from: 'outside', where: 'Boom'});
  }

  // ---- ⚖️ The Desk's decisions (⋯ → Desk decisions): desk-history.js's component in a sheet over the whole frame, hosted
  // exactly as Boom is (mounted the first time it opens, kept while closed with its filters and readings; no request
  // until it opens). Read-only: a handle it opens (a card's 📄 program, or a handle tapped in a ruling's text:
  // openFromPage) closes the sheet and roots View there.
  let desk = null;
  const deskOpen = () => !$('desk').hidden;
  // A Desk ruling's own id (DR-YYYYMMDD-NNN, the suffix one or more digits — the parser's grammar, so four past 999; any
  // case) is the deep link's handle; nothing else routes to a ruling.
  function rulingIdOf(value) {
    const id = String(value || '').trim().toUpperCase();
    return /^DR-\d{8}-\d+$/.test(id) ? id : '';
  }
  const deskStorage = {
    getItem: key => { try { return globalThis.localStorage?.getItem(key) ?? null; } catch (_) { return null; } },
    setItem: (key, value) => { try { globalThis.localStorage?.setItem(key, value); } catch (_) { /* this page only */ } },
  };
  // @beacon[
  //   id=opc-pane@glimpseOpenDesk,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens View's read-only Desk decisions sheet, closing the other View panels and mounting opcDeskHistory once. openDesk(DR-…) selects One and reads only that exact ruling, cleared of incompatible filters, placed and highlighted on desktop, phone or cold start. A normal open uses the component's window defaults and held non-window filters. closeDesk stops its clock; fromDesk opens a handle as a fresh root. Never changes a ruling, draft, Send target or conversation.,
  // ]
  function openDesk(ruling = null) {
    toggleMenu(false); closePanels(); history?.closeAll(); closeSheet(); closeAncestors(); closeBoom();
    $('desk').hidden = false;
    syncReadAloud();
    if (!desk) {
      const api = globalThis.opcDeskHistory;
      if (!api?.mount) { $('desk-host').textContent = 'The Desk\'s decisions did not load (/desk-history.js): reload the page; the pane serves it from transcription-pane/static.'; return false; }
      desk = api.mount($('desk-host'), {open: fromDesk, close: closeDesk, storage: deskStorage, dense: embed === 'desktop'});
    }
    const id = rulingIdOf(ruling);
    if (id) return desk.reveal(id);
    void desk.show();
    return true;
  }
  function closeDesk() { $('desk').hidden = true; desk?.hide(); syncReadAloud(); }
  function fromDesk(handle) {
    closeDesk();
    return openHandle(handle, 'node', {from: 'outside', where: 'Desk decisions'});
  }

  // @beacon[
  //   id=opc-read-aloud@glimpseReadAloud,
  //   slice_labels=opc-pane,opc-view,opc-read-aloud,
  //   kind=span,
  //   comment=View-to-host Read Aloud capability bridge (attachReadAloud, readAloudSpecFor): accepts a host-injected synchronous opener without looking up window.parent.opcReadAloud or loading a second player; admits only one rendered Anchor Point (resolution.kind === 'node', canonical_handle, non-empty markdown, !imageOnly, !selection.focus, !selection.estateOf, Boom and Desk hidden) with semantic identity 'wf:node:<uuid>' and exact numeric row.modified (or null), cleared on pagehide.,
  // ]
  function readAloudSpecFor(held = state.held) {
    if (typeof attachedOpenReadAloud !== 'function') return null;
    if (boomOpen() || deskOpen()) return null;
    if (!held || typeof held.markdown !== 'string' || !held.markdown.trim() || state.imageOnly) return null;
    if (held.resolution?.kind !== 'node') return null;
    const handle = typeof held.resolution.canonical_handle === 'string' ? held.resolution.canonical_handle.trim() : '';
    if (!handle) return null;
    if (held.selection?.focus || held.selection?.estateOf) return null;
    const rows = Array.isArray(held.rows) ? held.rows : [];
    const match = rows.find(row => row && row.uuid === handle);
    const modifiedAt = typeof match?.modified === 'number' && Number.isFinite(match.modified) ? match.modified : null;
    const title = (typeof held.resolution.title === 'string' && held.resolution.title.trim()) || held.label || handle;
    return { identity: 'wf:node:' + handle, title, text: held.markdown, modifiedAt, gatheredTags: false };
  }
  function syncReadAloud() {
    const hide = !readAloudSpecFor();
    const btn = $('aloud'), menuBtn = $('menu-aloud');
    if (btn) btn.hidden = hide;
    if (menuBtn) menuBtn.hidden = hide;
  }
  function attachReadAloud(openFn) {
    attachedOpenReadAloud = typeof openFn === 'function' ? openFn : null;
    syncReadAloud();
    return !!attachedOpenReadAloud;
  }
  function openReadAloud() {
    toggleMenu(false);
    const docSpec = readAloudSpecFor();
    if (!docSpec || typeof attachedOpenReadAloud !== 'function') return false;
    return attachedOpenReadAloud(docSpec);
  }
  // @beacon-close[
  //   id=opc-read-aloud@glimpseReadAloud,
  // ]

  // @beacon[
  //   id=opc-pane@glimpseStart,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=Starts the same View and existing history catalog and controls in each host; visibility freeze resume and page lifecycle invalidate only pending refresh callbacks. A framed observer waits for actual host shown state; render and catalog stay independent with no cache refresh or background sampler.,
  // ]
  function glimpseStart() {
    checkAssets();
    const position = aroundFn('opcProgramPosition'), reveal = aroundFn('opcRevealSession'), showTurn = aroundFn('opcShowTurn');
    history = opcViewHistory.create({doc: document, storageKey: 'pane_view_history_v1:' + embed, render: renderEntry, position, reveal, showTurn,
      revealPlace: embed === 'desktop' ? 'the sidebar' : 'Programs', roots: rootsStore, device: embed, note,
      saved: savedViews(), editor: noteWindow, closeMenu: () => toggleMenu(false)});
    $('max').addEventListener('click', () => toggleMaximized());
    $('aloud')?.addEventListener('click', () => { openReadAloud(); });
    wireMenu();
    // Leaving the page (a reload, the tab closed or hidden): the inner history's last change still reaches Recent roots,
    // and any host-injected Read Aloud callback is detached cleanly.
    globalThis.addEventListener?.('pagehide', () => { attachedOpenReadAloud = null; pageDeparted = true; pendingRefresh?.stop(); showStatus(); void history.flushOuter(true); });
    globalThis.addEventListener?.('pageshow', () => {
      pageDeparted = false;
      if (state.busy && !pendingRefresh) watchPendingRefresh(state.seq); else pendingRefresh?.visibility(true);
    });
    document.addEventListener?.('visibilitychange', () => { pendingRefresh?.visibility(true); if (document.hidden) void history.flushOuter(true); });
    document.addEventListener?.('freeze', () => { pageFrozen = true; pendingRefresh?.visibility(true); });
    document.addEventListener?.('resume', () => { pageFrozen = false; pendingRefresh?.visibility(true); });
    $('rows-box').open = !phoneWidth();  // the outline: one line on a phone, open on the iPad and the desktop
    $('handle-form').addEventListener('submit', event => { event.preventDefault(); void renderHandle(); });
    $('handle-form').querySelector('.g-seg').addEventListener('click', event => {
      const how = event.target.closest?.('[data-how]')?.dataset.how; if (how) { state.how = how; radio($('handle-form'), 'how', how); }
    });
    $('spec-box').querySelector('.g-seg').addEventListener('click', event => {
      const kind = event.target.closest?.('[data-kind]')?.dataset.kind; if (kind) { state.specKind = kind; radio($('spec-box'), 'kind', kind); }
    });
    $('spec-render').addEventListener('click', () => void renderSpec());
    $('headings').addEventListener('change', () => { state.headingsChoice = $('headings').checked; applyOptions(); });
    $('sort').addEventListener('change', applyOptions);
    $('direction').addEventListener('change', applyOptions);
    $('recent').addEventListener('change', applyOptions);
    $('find').addEventListener('input', () => setFind($('find').value));
    $('find').addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); navigate(event.shiftKey ? -1 : 1); }
      else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation?.(); openFind(false); }
    });
    $('prev').addEventListener('click', () => navigate(-1));
    $('next').addEventListener('click', () => navigate(1));
    $('find-close').addEventListener('click', () => openFind(false));
    $('full').addEventListener('click', () => void full());
    $('show-all').addEventListener('click', () => void showAll());
    $('rows-all').addEventListener('click', toggleAllRows);
    $('archives').addEventListener('change', () => void setArchives($('archives').checked));
    $('arch-toggle').addEventListener('click', () => void setArchives(!state.held?.archives));
    // The divider, kept in its place when the frame changes size (a rotation, the desktop pane's column)
    $('rows-box').addEventListener('toggle', paintSplits);
    splitDivider('rows');
    globalThis.addEventListener?.('resize', () => { applySplits(); showImages(); });  // ⧉ only while the page is wide
    $('psheet-close').addEventListener('click', closeSheet);
    $('psheet').addEventListener('click', event => { if (event.target === $('psheet')) closeSheet(); });
    $('psheet-filter').addEventListener('input', () => { sheet.filter = $('psheet-filter').value; paintSheet(); });
    $('docks-all').addEventListener('change', () => void setDockList('all', $('docks-all').checked));
    $('docks-local').addEventListener('change', () => void setDockList('local', $('docks-local').checked));
    $('groups-open').addEventListener('change', () => { sheet.expandAll = $('groups-open').checked; paintSheet(); });
    // Where the node on screen lives
    // Images: a tap on one (or its tile) opens the lightbox there, the chip at the first; a broken one becomes a labelled tile
    lightboxApi()?.wire($('doc'), {onOpen: index => openLightbox(index)});
    $('images-open').addEventListener('click', () => openLightbox(0));
    $('images-compare').addEventListener('click', () => openCompare());
    // A named estate: one tap to the node itself, or back
    $('estate-toggle').addEventListener('click', () => void toggleEstate());
    $('anc-close').addEventListener('click', closeAncestors);
    $('writer-close').addEventListener('click', closeWriter);
    $('writer-refresh').addEventListener('click', () => void findWriter({refresh: true}));
    $('writer').addEventListener('click', event => { if (event.target === $('writer')) closeWriter(); });
    $('anc-copy').addEventListener('click', copyAncestors);
    $('anc').addEventListener('click', event => { if (event.target === $('anc')) closeAncestors(); });
    $('anc').querySelector('.g-seg').addEventListener('click', event => { const uuids = event.target.closest?.('[data-uuids]')?.dataset.uuids; if (uuids) void showAncestors(uuids); });
    document.addEventListener?.('keydown', event => {
      if (event.key !== 'Escape') return;
      if (menuOpen()) toggleMenu(false, {focus: true}); else if (!$('writer').hidden) closeWriter(); else if (boomOpen()) closeBoom(); else if (deskOpen()) closeDesk(); else if (!$('anc').hidden) closeAncestors(); else if (!$('psheet').hidden) closeSheet();
      else if (panelOpen()) closePanels(); else if (!$('findbar').hidden && !event.defaultPrevented) openFind(false);
    });
    showFind(); showStatus(); applySplits();
    const search = globalThis.location?.search || '', asked = search ? new URLSearchParams(search) : null;
    const returning = aroundFn('opcTakeViewReturn')?.(window.frameElement);
    if (returning) void restorePoint(returning);
    else if (asked?.get('handle')) {
      const origin = {from: asked.get('from') || 'outside'};
      for (const k of ['active', 'where']) if (asked.get(k)) origin[k] = asked.get(k);
      try { const turn = JSON.parse(asked.get('turn') || 'null'); if (turn && typeof turn === 'object') origin.turn = turn; } catch (_) { /* no turn */ }
      void openHandle(asked.get('handle'), asked.get('how') || 'node', origin);
    } else { const again = history.restore(); if (again) void renderEntry(again); }
    void history.startOuter();  // Recent roots, read once: a cold start can go straight back to one
    return readCatalog();
  }
  return {start: glimpseStart, state, choose, render, refresh, full, openPanel, closePanels, panelOpen, openFind, menuAct, toggleMaximized, maximized: () => maxed.on, shown, toggleMenu, menuOpen, copy, setView, setFind, navigate, showAll, readCatalog, pick, paintPickers,
    renderHandle, openHandle, openFromPage, resume, returnPoint, restorePoint, renderSpec, toggleAllRows, setArchives, openSheet, closeSheet, readDocks, setDockList, showAncestors, closeAncestors,
    nodeHandle, findWriter, closeWriter, applySplits, openLightbox, openCompare, toggleEstate, estateLines, openBoom, closeBoom, boomOpen, boom: () => boom, history: () => history, BOUND, BATCH, ROW_BOUND,
    openDesk, closeDesk, deskOpen, desk: () => desk, attachReadAloud, readAloudSpecFor};
})();
globalThis.opcGlimpseView = glimpseView;
globalThis.opcOpenInView = (handle, context) => glimpseView.openFromPage(handle, context);  // a handle tapped on this page: an entry, or a new root from the pop-up
glimpseView.start();
