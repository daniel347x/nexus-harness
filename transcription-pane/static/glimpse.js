'use strict';

// The View page (glimpse.html, also /m's View tab): a NEXUS document through the pane's /api/glimpse routes,
// painted by the extension's shared renderer (GlimpseMd, served at /nexus-md/). This page holds only the request,
// the Markdown it got back and the view/find state; it has no parser, escaper or search compiler of its own.
const glimpseView = (() => {
  const BOUND = 200, BATCH = 200;   // top-level rendered blocks mounted at first, and per Show all step
  const $ = id => document.getElementById('g-' + id);
  const state = {view: 'rendered', how: 'node', specKind: 'parcel', headingsChoice: null, selection: null, current: null, held: null,
    error: null, seq: 0, busy: false, find: {query: '', regex: null, error: '', count: 0, current: -1},
    painted: '', paintMs: 0, rest: null, total: 0, mountToken: null, catalog: null};
  const fmt = n => Number(n || 0).toLocaleString('en-US');
  const clock = iso => { const t = new Date(iso); return Number.isNaN(t.getTime()) ? String(iso) : t.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'}); };
  const pause = () => new Promise(resolve => setTimeout(resolve, 0));
  function note(text, error = false) { const n = $('note'); n.textContent = text || ''; n.dataset.error = String(!!error); }
  // A phone (narrow screen) or the /m frame: broad scopes open compact.
  function narrowPage() { return window.parent !== window || !!window.matchMedia?.('(max-width: 700px)').matches; }

  // ---- the request: one of B2's {kind, value, options}; the daemon resolves and composes it
  function options() {
    const o = {headings_only: $('headings').checked}, sort = $('sort').value, recent = $('recent').value.trim();
    if (sort !== 'none') { o.sort_by = sort; o.sort_direction = $('direction').value; }
    if (recent) o.recent = recent;
    return o;
  }
  function applied(o) {
    const parts = [o.headings_only ? 'headings only' : 'full'];
    if (o.recent) parts.push('recent ' + o.recent);
    if (o.sort_by && o.sort_by !== 'none') parts.push('by ' + o.sort_by + ', ' + (o.sort_direction === 'asc' ? 'oldest first' : 'newest first'));
    return parts.join(' · ');
  }
  // A choice from the catalog, the handle presets or the spec box. Its default (compact for broad scopes on a
  // phone, the body for a node or symbols) applies unless Headings only was set by hand; then it renders.
  function choose(selection) {
    if (state.headingsChoice === null) $('headings').checked = narrowPage() && !selection.body;
    return render(selection);
  }
  // @beacon[
  //   id=opc-pane@glimpseRender,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The View page's one render request: POSTs B2's {kind, value, options} to /api/glimpse/render (never the cache refresh); the newest choice wins (an older reply is dropped), a success holds the exact Markdown and paints it, a failure keeps the last document labelled last successful with the error in plain words.,
  // ]
  async function render(selection, request = {kind: selection.kind, value: selection.value, options: options()}) {
    const seq = ++state.seq;
    state.selection = selection; state.current = {selection, request}; state.busy = true;
    $('doc').dataset.busy = 'true'; note('Rendering ' + selection.label + '…'); showStatus();
    let data;
    try {
      const response = await fetch('/api/glimpse/render', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(request)});
      data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!response.ok) throw new Error(data.error || 'HTTP ' + response.status);
      if (typeof data.markdown !== 'string') throw new Error('the reply carried no Markdown');
    } catch (e) {
      if (seq !== state.seq) return false;  // a newer choice is in flight or already shown
      state.busy = false; state.error = {label: selection.label, message: e.message};
      $('doc').dataset.busy = 'false'; note(''); showStatus();
      return false;
    }
    if (seq !== state.seq) return false;
    state.held = {markdown: data.markdown, bytes: data.bytes, renderedAt: data.renderedAt, request: data.request || request, label: selection.label, selection};
    state.error = null; state.busy = false;
    if (data.markdown.length > 512 * 1024) { note('Painting ' + fmt(data.bytes) + ' bytes…'); await pause(); if (seq !== state.seq) return false; }
    note('');
    $('doc').dataset.busy = 'false';
    $('scroll').scrollTop = 0; $('scroll').scrollLeft = 0;
    paintHeld();
    $('pick').open = false;  // the chooser folds to its one-line summary (the current document); a tap reopens it
    return true;
  }
  // Refresh: the current request again, exactly (no cache refresh, no new options).
  function refresh() { return state.current ? render(state.current.selection, state.current.request) : Promise.resolve(false); }
  // Full: this scope without headings-only or a recent window (a one-off; the next choice takes its own default).
  function full() {
    const selection = state.held?.selection || state.selection; if (!selection) return Promise.resolve(false);
    $('headings').checked = false; $('recent').value = ''; state.headingsChoice = null;
    return render(selection);
  }
  function applyOptions() { $('direction').hidden = $('sort').value === 'none'; if (state.selection) void render(state.selection); }

  // ---- paint: the shared renderer's HTML, straight into the document (no sanitizer, no escaping, no frame)
  // @beacon[
  //   id=opc-pane@glimpsePaint,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Paints the held Markdown through GlimpseMd.toHtml (Rendered, or Source with the shared find marks and count) and puts that exact HTML in the document; a document past 200 top-level blocks mounts its first 200 with a counted Show all, never cutting the held Markdown.,
  // ]
  function paintHeld() {
    const held = state.held, doc = $('doc');
    if (!held) return;
    if (!globalThis.GlimpseMd) { doc.textContent = 'Cannot paint: the shared renderer did not load (see above). Copy MD still copies the Markdown.'; showStatus(); return; }
    const started = performance.now();
    const html = GlimpseMd.toHtml(held.markdown, {view: state.view, contentFormat: 'markdown', findRegex: state.find.regex,
      onSearchState: s => { state.find.count = s.count; state.find.current = s.current; }});
    state.painted = html;
    mountHtml(html);
    state.paintMs = Math.round(performance.now() - started);
    showFind(); showStatus();
  }
  function take(holder, count) {
    const part = document.createDocumentFragment(); let n = 0;
    while (holder.firstChild && (n < count || holder.firstChild.nodeType !== 1)) { if (holder.firstChild.nodeType === 1) n++; part.append(holder.firstChild); }
    return part;
  }
  function mountHtml(html) {
    const doc = $('doc'), holder = document.createElement('div');
    state.mountToken = {};  // stops an unfinished Show all of the previous paint
    holder.innerHTML = html;
    state.total = holder.children.length;
    doc.replaceChildren(take(holder, BOUND));
    state.rest = holder.firstChild ? holder : null;
    showMore();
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

  // ---- Rendered | Source and Source find (the shared compiler's grammar; marks and count from sourceHtml)
  function setView(view) {
    if (view !== 'rendered' && view !== 'source') return;
    state.view = view;
    $('rendered').setAttribute('aria-pressed', String(view === 'rendered')); $('source').setAttribute('aria-pressed', String(view === 'source'));
    $('scroll').scrollTop = 0;
    paintHeld(); showFind();
    if (view === 'source') revealCurrent();
  }
  function setFind(query) {
    const compiled = globalThis.GlimpseMd ? GlimpseMd.compileSourceSearch(query) : {ok: false, error: 'renderer missing'};
    state.find.query = query;
    state.find.error = compiled.ok ? '' : (compiled.error || 'bad query');
    state.find.regex = compiled.ok ? compiled.regex : null;
    state.find.count = 0; state.find.current = -1;
    if (state.view !== 'source' && query.trim()) setView('source');  // find is Source find
    else { paintHeld(); revealCurrent(); }
    showFind();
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

  // ---- status: what is shown, from which request, and when; never a stale document passed off as new
  function showStatus() {
    const held = state.held, asof = $('asof');
    if (held) {
      const o = held.request.options || {};
      asof.textContent = (state.error ? 'Last successful: ' : '') + held.label + ' · Rendered at ' + clock(held.renderedAt) +
        ' · daemon cache snapshot · ' + applied(o) + ' · ' + fmt(held.bytes) + ' bytes';
      asof.dataset.last = String(!!state.error);
      const compact = [o.headings_only && 'headings only', o.recent && 'recent ' + o.recent].filter(Boolean);
      $('compact').hidden = !compact.length;
      $('compact-text').textContent = 'Compact view: ' + compact.join(' · ') + ', not the whole document.';
      $('current').textContent = held.label;
    } else if (!state.error && !state.busy) asof.textContent = 'Choose a Dock or a slice group, or paste a handle.';
    else asof.textContent = '';
    $('error').hidden = !state.error;
    $('error').textContent = state.error ? '⚠ ' + state.error.label + ' · ' + state.error.message : '';
    $('copy').disabled = !held;
    $('refresh').disabled = !state.current;
  }

  // ---- Copy MD: the whole held Markdown, exactly as the daemon returned it
  function copy() {
    const held = state.held;
    if (!held) return note('Nothing rendered yet.');
    const text = held.markdown, done = () => note('Copied the whole Markdown · ' + fmt(held.bytes) + ' bytes');
    const fallback = () => {
      const area = document.createElement('textarea'); area.value = text; area.setAttribute('readonly', ''); area.style.position = 'fixed'; area.style.opacity = '0';
      document.body.append(area); area.select(); let ok = false;
      try { ok = document.execCommand('copy'); } catch (_) { /* reported below */ }
      area.remove(); if (ok) done(); else note('Copy unavailable in this browser · use Source and select the text', true);
    };
    try { navigator.clipboard.writeText(text).then(done, fallback); } catch (_) { fallback(); }
  }

  // ---- Refresh cache: only on this tap; one attempt, never repeated; the reply says what happened
  async function refreshCache() {
    const button = $('cache'); button.disabled = true; note('Asking the daemon to refresh its cache…');
    try {
      const response = await fetch('/api/glimpse/cache-refresh', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
      const data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (response.status === 429) note('Cache refresh was tried less than 30 s ago · try again in ' + data.retryAfterSeconds + ' s', true);
      else if (!response.ok) note('Cache refresh failed: ' + (data.error || 'HTTP ' + response.status), true);
      else note('Cache refreshed at ' + clock(data.completedAt) + ' · tap Refresh to render from it');
    } catch (e) { note('No reply from the cache refresh (' + e.message + ') · it may or may not have run; it was not repeated', true); }
    finally { button.disabled = false; }
  }

  // ---- the catalog (favorite Docks, slice groups): read once; a failure never blocks a pasted handle
  function fill(id, rows, prompt) {
    const select = $(id), first = document.createElement('option'); first.value = ''; first.textContent = prompt;
    select.replaceChildren(first, ...rows.map((row, i) => { const option = document.createElement('option'); option.value = String(i); option.textContent = row.name; return option; }));
  }
  async function readCatalog() {
    const status = $('catalog-status'), errors = $('catalog-errors');
    try {
      const response = await fetch('/api/glimpse/catalog');
      const data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!response.ok) throw new Error(data.error || 'HTTP ' + response.status);
      state.catalog = {docks: data.docks || [], groups: data.groups || []};
      fill('dock', state.catalog.docks, state.catalog.docks.length ? 'Choose a Dock…' : 'No favorite Docks listed');
      fill('group', state.catalog.groups, state.catalog.groups.length ? 'Choose a slice group…' : 'No slice groups listed');
      errors.textContent = (data.errors || []).map(e => (e.source === 'groups' ? 'Slice groups' : 'Docks') + ' unavailable: ' + e.error).join('\n');
      status.textContent = fmt(state.catalog.docks.length) + ' favorite Docks · ' + fmt(state.catalog.groups.length) + ' slice groups' +
        ((data.errors || []).length ? ' · some unavailable (see below)' : '');
    } catch (e) {
      state.catalog = {docks: [], groups: []};
      status.textContent = 'Docks and groups unavailable · a pasted handle still works';
      errors.textContent = 'Catalog: ' + e.message;
    }
  }

  // ---- the shared renderer's files: a plain message naming what failed, never a substitute renderer
  function checkAssets() {
    const failed = [...(window.glimpseAssetFailures || [])];
    if (!globalThis.GlimpseMd && !failed.some(u => u.includes('glimpse-md-render.js'))) failed.push('/nexus-md/glimpse-md-render.js (GlimpseMd missing)');
    if (!globalThis.marked && !failed.some(u => u.includes('marked.min.js'))) failed.push('/nexus-md/marked.min.js (marked missing)');
    if (!failed.length) return;
    const box = $('assets'); box.hidden = false;
    box.textContent = 'The shared renderer files did not all load: ' + failed.join(', ') + '.\nThe pane serves them from the NEXUS checkout set as ' +
      'nexus_checkout in ~/.config/opencode-companion/pane-glimpse.json; fix that, then restart the pane (bash transcription-pane/start.sh restart).';
    for (const url of failed) {
      if (!url.startsWith('/nexus-md/') || url.includes(' ')) continue;
      fetch(url).then(r => (r.ok ? null : r.json())).then(d => { if (d?.error) box.textContent += '\n' + url + ': ' + d.error; }).catch(() => {});
    }
  }

  // ---- the chooser: catalog picks render at once; a pasted handle reads as Node, Subtree or Dock; a spec is
  // sent as the Parcel or the Estate chosen here (never guessed)
  function pick(id) {
    const select = $(id), row = (id === 'dock' ? state.catalog?.docks : state.catalog?.groups)?.[Number(select.value)];
    if (select.value === '' || !row) return;
    $(id === 'dock' ? 'group' : 'dock').value = '';
    void choose(id === 'dock' ? {label: 'Dock · ' + row.name, kind: 'parcel', value: {dock: row.handle}, body: false}
      : {label: 'Group · ' + row.name, kind: 'parcel', value: {group: row.handle}, body: false});
  }
  function renderHandle() {
    const handle = $('handle').value.trim(), how = state.how;
    if (!handle) { note('Paste a handle first.'); return Promise.resolve(false); }
    const name = {node: 'Node', subtree: 'Subtree', dock: 'Dock'}[how];
    return choose({label: name + ' · ' + handle, kind: 'parcel', value: {[how]: handle}, body: how === 'node'});
  }
  function bodyParcel(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
    if (value.ref && value.kind === 'node' && value.how !== 'subtree') return true;
    const keys = Object.keys(value).filter(k => !['alias', 'title', 'root'].includes(k));
    return keys.length === 1 && (keys[0] === 'node' || keys[0] === 'symbols');
  }
  function renderSpec() {
    const text = $('spec').value.trim(), kind = state.specKind;
    if (!text) { note('Type a parcel or an estate first.'); return Promise.resolve(false); }
    let value = text;
    if (text.startsWith('{')) { try { const parsed = JSON.parse(text); if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) value = parsed; } catch (_) { /* sent as typed; the pane says what is wrong */ } }
    const short = text.length > 60 ? text.slice(0, 57) + '…' : text;
    return choose({label: (kind === 'estate' ? 'Estate · ' : 'Parcel · ') + short, kind, value, body: kind === 'parcel' && bodyParcel(value)});
  }
  function radio(group, attr, value) { for (const b of group.querySelectorAll('[role="radio"]')) b.setAttribute('aria-checked', String(b.dataset[attr] === value)); }

  // @beacon[
  //   id=opc-pane@glimpseStart,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Starts the View page: names any shared renderer file that failed to load, reads the Dock/group catalog once (a failure leaves the pasted-handle and spec inputs working) and wires the chooser, options, Rendered/Source, Source find, Copy MD, Refresh, Refresh cache, Full and Show all. No polling and no automatic render or cache refresh.,
  // ]
  function glimpseStart() {
    checkAssets();
    $('dock').addEventListener('change', () => pick('dock'));
    $('group').addEventListener('change', () => pick('group'));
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
    $('rendered').addEventListener('click', () => setView('rendered'));
    $('source').addEventListener('click', () => setView('source'));
    $('find').addEventListener('input', () => setFind($('find').value));
    $('find').addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); navigate(event.shiftKey ? -1 : 1); } });
    $('prev').addEventListener('click', () => navigate(-1));
    $('next').addEventListener('click', () => navigate(1));
    $('copy').addEventListener('click', copy);
    $('refresh').addEventListener('click', () => void refresh());
    $('cache').addEventListener('click', () => void refreshCache());
    $('full').addEventListener('click', () => void full());
    $('show-all').addEventListener('click', () => void showAll());
    showFind(); showStatus();
    return readCatalog();
  }
  return {start: glimpseStart, state, choose, render, refresh, full, refreshCache, copy, setView, setFind, navigate, showAll, readCatalog,
    renderHandle, renderSpec, BOUND, BATCH};
})();
globalThis.opcGlimpseView = glimpseView;
glimpseView.start();
