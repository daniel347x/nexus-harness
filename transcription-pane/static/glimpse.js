'use strict';

// The View page (glimpse.html, also /m's View tab): a NEXUS document through the pane's /api/glimpse routes,
// painted by the extension's shared renderer (GlimpseMd, served at /nexus-md/). This page holds only the request,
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
    painted: '', paintMs: 0, rest: null, total: 0, mountToken: null, catalog: null, rowsAll: false};
  let history = null;  // view-history.js, created at start
  const fmt = n => Number(n || 0).toLocaleString('en-US');
  const clock = iso => { const t = new Date(iso); return Number.isNaN(t.getTime()) ? String(iso) : t.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'}); };
  const pause = () => new Promise(resolve => setTimeout(resolve, 0));
  function note(text, error = false) { const n = $('note'); n.textContent = text || ''; n.dataset.error = String(!!error); }
  // A phone (narrow screen) or the /m frame: broad scopes open compact. The desktop View pane is a frame too, but wide.
  const embed = document.documentElement?.dataset?.viewEmbed || (window.parent !== window ? 'framed' : 'page');
  function narrowPage() { return (window.parent !== window && embed !== 'desktop') || !!window.matchMedia?.('(max-width: 700px)').matches; }
  // The page around this frame (/m, the desktop sessions page) answers where a socket sits and shows a session in its list.
  const around = (() => { try { return window.parent !== window ? window.parent : null; } catch (_) { return null; } })();
  const aroundFn = name => { try { return typeof around?.[name] === 'function' ? around[name].bind(around) : null; } catch (_) { return null; } };

  // ---- the request: one of B2's {kind, value, options}; the daemon resolves and composes it
  // Order: Saved order sends nothing (the scope's own: a group's saved sort, else the outline); Document order sends
  // sort_by 'none' (the outline, whatever was saved); a date sort carries its direction.
  const dated = sort => sort === 'created' || sort === 'modified';
  function options() {
    const o = {headings_only: $('headings').checked}, sort = $('sort').value, recent = $('recent').value.trim();
    if (dated(sort)) { o.sort_by = sort; o.sort_direction = $('direction').value; }
    else if (sort === 'none') o.sort_by = 'none';
    if (recent) o.recent = recent;
    return o;
  }
  // A parcel also asks for its row list (the daemon's rows and resolved spec, beside the same Markdown); an estate never.
  function requestOptions(kind) { return kind === 'parcel' ? {...options(), include_rows: true} : options(); }
  function applied(o) {
    const parts = [o.headings_only ? 'headings only' : 'full'];
    if (o.recent) parts.push('recent ' + o.recent);
    if (dated(o.sort_by)) parts.push('by ' + o.sort_by + ', ' + (o.sort_direction === 'asc' ? 'oldest first' : 'newest first'));
    else if (o.sort_by === 'none') parts.push('document order');
    return parts.join(' · ');
  }
  // A choice from the catalog, the handle presets or the spec box. Its default (compact for broad scopes on a
  // phone, the body for a node or symbols) applies unless Headings only was set by hand; then it renders.
  function choose(selection) {
    if (state.headingsChoice === null) $('headings').checked = narrowPage() && !selection.body;
    const done = render(selection);
    paintPickers();  // the chosen Dock or group is marked in its picker (a handle marks neither)
    return done;
  }
  // @beacon[
  //   id=opc-pane@glimpseRender,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The View page's one render request (a choice, an option, Full, Refresh or a row tap): POSTs B2's {kind, value, options} to /api/glimpse/render, a parcel with include_rows (never the cache refresh); the newest request wins (an older reply is dropped), a success holds the exact Markdown with the daemon's rows, render spec and status lines (notices, shown as status, never in the Markdown) from that one reply and paints document and row list, a failure keeps the last document and list labelled last successful with the error in plain words.,
  // ]
  async function render(selection, request = {kind: selection.kind, value: selection.value, options: requestOptions(selection.kind)}) {
    const seq = ++state.seq;
    state.selection = selection; state.current = {selection, request}; state.busy = true;
    $('doc').dataset.busy = 'true'; $('rows').dataset.busy = 'true'; note('Rendering ' + selection.label + '…'); showStatus();
    let data;
    try {
      const response = await fetch('/api/glimpse/render', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(request)});
      data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!response.ok) throw new Error(data.error || 'HTTP ' + response.status);
      if (typeof data.markdown !== 'string') throw new Error('the reply carried no Markdown');
    } catch (e) {
      if (seq !== state.seq) return false;  // a newer choice is in flight or already shown
      state.busy = false; state.error = {label: selection.label, message: e.message};
      $('doc').dataset.busy = 'false'; $('rows').dataset.busy = 'false'; note(''); showStatus();
      return false;
    }
    if (seq !== state.seq) return false;
    // One reply, held whole: its Markdown, its rows (absent from an old daemon: no list; [] is an empty list), its spec
    // and the daemon's own status lines for it (shown beside the document, never spliced into the Markdown).
    const held = {markdown: data.markdown, bytes: data.bytes, renderedAt: data.renderedAt, request: data.request || request, label: selection.label, selection,
      rows: Array.isArray(data.rows) ? data.rows : null, spec: data.render_spec && typeof data.render_spec === 'object' ? data.render_spec : null,
      notices: Array.isArray(data.notices) ? data.notices.filter(line => typeof line === 'string' && line.trim()) : []};
    held.view = selection.view || held.request.options || {};
    state.held = held; state.error = null; state.busy = false;
    if (selection.entry) history?.rendered(selection.entry, held);
    if (data.markdown.length > 512 * 1024) { note('Painting ' + fmt(data.bytes) + ' bytes…'); await pause(); if (seq !== state.seq) return false; }
    note('');
    $('doc').dataset.busy = 'false'; $('rows').dataset.busy = 'false';
    $('scroll').scrollTop = 0; $('scroll').scrollLeft = 0;
    paintHeld();
    paintRows(!!selection.base);  // a tap keeps the list where it was; a new document starts it at the top
    $('pick').open = false;  // the chooser folds to its one-line summary (the current document); a tap reopens it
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
  //   comment=Paints the held Markdown through GlimpseMd.toHtml (Rendered, or Source with the shared find marks and count; a raw_text spec as plain text) and puts that exact HTML in the document; a document past 200 top-level blocks mounts its first 200 with a counted Show all, never cutting the held Markdown. The row list is not repainted here (paintRows, once per reply).,
  // ]
  function paintHeld() {
    const held = state.held, doc = $('doc');
    if (!held) return;
    if (!globalThis.GlimpseMd) { doc.textContent = 'Cannot paint: the shared renderer did not load (see above). Copy MD still copies the Markdown.'; showStatus(); return; }
    const started = performance.now();
    const html = GlimpseMd.toHtml(held.markdown, {view: state.view, contentFormat: contentFormat(held), findRegex: state.find.regex,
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

  // ---- the row list: the daemon's rows painted by the extension's own painter; a tap renders that row's focused view
  // @beacon[
  //   id=opc-pane@glimpseRows,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Paints the held reply's daemon rows above the document with GlimpseMd.renderRowList only (the held spec's sort for timestamps and day lines; the rendered focus selected by its full uuid/ancestor_path/occurrence identity); no list without rows or without the shared export. Every row is painted; past 200 the later rows are hidden with a counted Show all (display only, no fetch). A tap renders that row's focus through the same render and asks for its body on a phone's default compact view; hand-ticked Headings only or a wide page keeps the spec's setting.,
  // ]
  function paintRows(keepScroll = false) {
    const held = state.held, box = $('rows-box'), list = $('rows'), painter = globalThis.GlimpseMd?.renderRowList;
    if (!held?.rows || typeof painter !== 'function') { box.hidden = true; list.replaceChildren(); $('rows-more').hidden = true; return; }
    const top = keepScroll ? list.scrollTop : 0, focus = held.selection.focus, rows = held.rows;
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    const index = focus ? rows.findIndex(r => r.uuid === focus.uuid && r.occurrence === focus.occurrence && same(r.ancestor_path, focus.ancestor_path)) : -1;
    painter(list, rows, {sortBy: held.spec?.sort_by || held.request.options?.sort_by || 'none',
      sortDir: held.spec?.sort_direction || held.request.options?.sort_direction || 'asc',
      selected: new Set(index < 0 ? [] : [index]), primary: index, onClick: i => tapRow(held, i)});
    box.hidden = false;
    $('rows-count').textContent = fmt(rows.length) + (rows.length === 1 ? ' row' : ' rows');
    list.scrollTop = top;
    boundRows();
  }
  // The first ROW_BOUND rows show; the later painted rows and day lines are hidden, never removed or left unpainted.
  function boundRows() {
    const rows = state.held?.rows || [], over = rows.length > ROW_BOUND, cut = over && !state.rowsAll ? rows[ROW_BOUND - 1]._rowEl : null;
    let after = false;
    for (const node of $('rows').children) { node.hidden = after; if (node === cut) after = true; }
    $('rows-more').hidden = !over;
    $('rows-more-text').textContent = state.rowsAll ? 'Showing all ' + fmt(rows.length) + ' rows' : 'Showing ' + fmt(ROW_BOUND) + ' of ' + fmt(rows.length) + ' rows';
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
      {kind: 'parcel', value, options: {include_rows: true}});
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
      const o = held.view || held.request.options || {};
      asof.textContent = (state.error ? 'Last successful: ' : '') + held.label + ' · Rendered at ' + clock(held.renderedAt) +
        ' · daemon cache snapshot · ' + applied(o) + ' · ' + fmt(held.bytes) + ' bytes';
      asof.dataset.last = String(!!state.error);
      const compact = [o.headings_only && 'headings only', o.recent && 'recent ' + o.recent].filter(Boolean);
      $('compact').hidden = !compact.length;
      $('compact-text').textContent = 'Compact view: ' + compact.join(' · ') + ', not the whole document.';
      $('current').textContent = held.label;
    } else if (!state.error && !state.busy) asof.textContent = 'Choose a Dock or a slice group, or paste a handle.';
    else asof.textContent = '';
    // The as-of line sits in the controls; with them closed, the error itself says the document is the last successful one.
    $('error').hidden = !state.error;
    $('error').textContent = state.error ? '⚠ ' + state.error.label + ' · ' + state.error.message + (held ? '\nStill showing the last successful: ' + held.label : '') : '';
    const notices = held?.notices || [];
    $('notices').hidden = !notices.length;
    $('notices').textContent = notices.join('\n');
    $('copy').disabled = !held;
    $('refresh').disabled = !state.current;
    paintControls();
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

  // ---- the controls: one thin bar over the chooser, the toolbar and the as-of line (the history rows above it never
  // fold). Open or closed is remembered on this device; while nothing is shown (and no render is on its way) it stands
  // open by itself, until a tap says otherwise. A root from outside View never opens it.
  const CTL_KEY = 'pane_view_controls_open_v1:' + embed;
  const ctl = {open: (() => { try { return globalThis.localStorage?.getItem(CTL_KEY) === '1'; } catch (_) { return false; } })(), tappedEmpty: false};
  const empty = () => !state.held && !state.busy;
  function controlsShown() { return ctl.open || (empty() && !ctl.tappedEmpty); }
  function paintControls() {
    const shown = controlsShown();
    $('ctl-body').hidden = !shown;
    $('ctl-toggle').setAttribute('aria-expanded', String(shown));
  }
  function toggleControls(open = !controlsShown()) {
    ctl.open = !!open;
    if (empty()) ctl.tappedEmpty = true;
    try { globalThis.localStorage?.setItem(CTL_KEY, ctl.open ? '1' : '0'); } catch (_) { /* not remembered */ }
    paintControls();
    return ctl.open;
  }
  // A new root chosen in the chooser (a picker row, a pasted handle, a spec): what is rendered was changed by hand, so
  // the bar folds away and the document takes the room (the chooser itself folds after every render, as before).
  function chosenHere(rendering) { if (ctl.open) toggleControls(false); else paintControls(); return rendering; }

  // ---- the catalog (favorite Docks, slice groups): read once; a failure never blocks a pasted handle. Its errors show
  // under the document's status lines, outside the controls bar, so a closed bar never hides them.
  async function readCatalog() {
    const errors = $('catalog-errors');
    try {
      const response = await fetch('/api/glimpse/catalog');
      const data = await response.json().catch(() => ({error: 'HTTP ' + response.status + ' with no readable reply'}));
      if (!response.ok) throw new Error(data.error || 'HTTP ' + response.status);
      state.catalog = {docks: data.docks || [], groups: data.groups || []};
      errors.textContent = (data.errors || []).map(e => (e.source === 'groups' ? 'Slice groups' : 'Docks') + ' unavailable: ' + e.error).join('\n');
    } catch (e) {
      state.catalog = {docks: [], groups: []};
      errors.textContent = 'Docks and groups unavailable (a pasted handle still works) · ' + e.message;
    }
    $('dock-count').textContent = fmt(state.catalog.docks.length);
    $('group-count').textContent = fmt(state.catalog.groups.filter(g => !opcViewPickers.parseSliceGroupName(g.name).isExpander).length);
    paintPickers();
  }

  // ---- the two pickers (view-pickers.js): Docks nested under their parent Docks, slice groups in the extension's pipe
  // hierarchy; the open slice-group sections are remembered on this device, as the extension remembers them per session
  const OPEN_KEY = 'pane_view_group_sections_v1';
  const openSections = (() => { try { const v = JSON.parse(globalThis.localStorage?.getItem(OPEN_KEY) || '[]'); return new Set(Array.isArray(v) ? v.filter(p => typeof p === 'string') : []); } catch (_) { return new Set(); } })();
  function toggleSection(path) {
    if (openSections.has(path)) openSections.delete(path); else openSections.add(path);
    try { globalThis.localStorage?.setItem(OPEN_KEY, JSON.stringify([...openSections])); } catch (_) { /* not remembered */ }
    paintPickers();
  }
  // The chosen document's Dock or group (its base, after a row tap), marked in its picker.
  function chosen(key) { const s = state.selection?.base || state.selection, v = s?.value; return v && typeof v === 'object' && typeof v[key] === 'string' ? v[key] : null; }
  // @beacon[
  //   id=opc-pane@glimpsePaintPickers,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Repaints View's two pickers from the catalog read once (view-pickers.js paintDocks/paintGroups): the current Dock or group marked, the remembered open slice-group sections; a row tap picks (pick), an expander tap opens or closes its section (toggleSection, kept in localStorage). Opening one picker closes the other.,
  // ]
  function paintPickers() {
    if (!state.catalog || !globalThis.opcViewPickers) return;
    opcViewPickers.paintDocks($('dock'), state.catalog.docks, {selected: chosen('dock'), onPick: i => pick('dock', i)});
    opcViewPickers.paintGroups($('group'), state.catalog.groups, {selected: chosen('group'), expanded: openSections, onPick: i => pick('group', i), onToggle: toggleSection});
  }
  // A pick from the catalog starts a fresh history rooted at it (its root card names the Dock or the group: a group by
  // its short name, as the extension's compact surfaces name it).
  function pick(kind, index) {
    const row = (kind === 'dock' ? state.catalog?.docks : state.catalog?.groups)?.[Number(index)];
    if (!row || !history) return Promise.resolve(false);
    return chosenHere(history.reroot({pick: kind, selection: kind === 'dock' ? {label: 'Dock · ' + row.name, kind: 'parcel', value: {dock: row.handle}, body: false}
      : {label: 'Group · ' + opcViewPickers.groupLabel(row.name), kind: 'parcel', value: {group: row.handle}, body: false}}));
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
  // One history entry on screen: a pick's own selection, or a handle read as Node, Subtree or Dock (into the handle box).
  function renderEntry(entry) {
    if (entry.selection) return choose({...entry.selection, entry: entry.id});
    const how = ['node', 'subtree', 'dock'].includes(entry.how) ? entry.how : 'node';
    state.how = how; $('handle').value = entry.handle; radio($('handle-form'), 'how', how);
    return choose({label: {node: 'Node', subtree: 'Subtree', dock: 'Dock'}[how] + ' · ' + entry.handle, kind: 'parcel', value: {[how]: entry.handle}, body: how === 'node', entry: entry.id});
  }
  // The handle box (a pasted handle): a fresh history rooted at it.
  function renderHandle() {
    const handle = $('handle').value.trim();
    if (!handle) { note('Paste a handle first.'); return Promise.resolve(false); }
    return chosenHere(history.reroot({handle, how: state.how, origin: {from: 'pasted'}}));
  }
  // @beacon[
  //   id=opc-pane@glimpseOpenHandle,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A handle opened from outside View (handle-links.js through /m or the desktop pane, or ?handle=…&how=…&from=…&active=…&turn=…): a fresh history rooted at it, read as Node unless told otherwise; origin says where it came from ({from:'programs', active: the tapped session's id} for a session row's socket; {from:'outside', where, turn} for a conversation, turn being the conversation turn it was tapped in, which then roots the history; a socket found by the page around shows its program position either way). origin.from 'view' (a handle tapped in this page's own document) adds an entry instead.,
  // ]
  function openHandle(handle, how = 'node', origin = null) {
    const h = String(handle || '').trim();
    if (!h) return Promise.resolve(false);
    const read = ['node', 'subtree', 'dock'].includes(how) ? how : 'node';
    if (origin?.from === 'view') return history.push(h, read);
    return history.reroot({handle: h, how: read, origin: origin || {from: 'outside'}});
  }
  // This View shown again (the desktop's 📄 View switch or link): a history another View of this page context changed
  // since (the desktop pane and its OpenCode-mode sheet share one) is taken up and its current entry rendered.
  function resume() {
    const again = history?.sync();
    return again ? renderEntry(again) : Promise.resolve(false);
  }
  // A handle tapped on this page (handle-links.js): in the root's pop-up a new root (its card's session the active one;
  // the root's own handle just shows the root again), anywhere else in View a new entry.
  function openFromPage(handle, context = null) {
    const node = context?.node || null;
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
  function renderSpec() {
    const text = $('spec').value.trim(), kind = state.specKind;
    if (!text) { note('Type a parcel or an estate first.'); return Promise.resolve(false); }
    let value = text;
    if (text.startsWith('{')) { try { const parsed = JSON.parse(text); if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) value = parsed; } catch (_) { /* sent as typed; the pane says what is wrong */ } }
    const short = text.length > 60 ? text.slice(0, 57) + '…' : text;
    return chosenHere(history.reroot({pick: kind === 'estate' ? 'estate' : 'parcel',
      selection: {label: (kind === 'estate' ? 'Estate · ' : 'Parcel · ') + short, kind, value, body: kind === 'parcel' && bodyParcel(value)}}));
  }
  function radio(group, attr, value) { for (const b of group.querySelectorAll('[role="radio"]')) b.setAttribute('aria-checked', String(b.dataset[attr] === value)); }

  // @beacon[
  //   id=opc-pane@glimpseStart,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Starts the View page: names any shared renderer file that failed to load, reads the Dock/group catalog once (a failure leaves the pasted-handle and spec inputs working), creates its history (view-history.js, keyed by the page around: phone, desktop or the page itself, with the page around's position and reveal answers; its two rows always at the top) and wires the thin Controls bar folding the chooser, toolbar and as-of line (remembered per device, open by itself while nothing is shown), the chooser (the two pickers, one open at a time), options, Rendered/Source, Source find, Copy MD, Refresh, Full, the document's Show all and the row list's Show all; a ?handle=…[&how=node|subtree|dock][&from=…&active=…&where=…] in the URL (a handle tapped before the View page loaded) is rendered at once as a fresh root, as Node by default; otherwise the stored history's current entry is shown again (one render). No polling, no other automatic render and no cache refresh.,
  // ]
  function glimpseStart() {
    checkAssets();
    const position = aroundFn('opcProgramPosition'), reveal = aroundFn('opcRevealSession'), showTurn = aroundFn('opcShowTurn');
    history = opcViewHistory.create({doc: document, storageKey: 'pane_view_history_v1:' + embed, render: renderEntry, position, reveal, showTurn,
      revealPlace: embed === 'desktop' ? 'the sidebar' : 'Programs'});
    // One picker open at a time: the list gets the room.
    for (const [box, other] of [['dock-box', 'group-box'], ['group-box', 'dock-box']])
      $(box).addEventListener('toggle', () => { if ($(box).open) $(other).open = false; });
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
    $('ctl-toggle').addEventListener('click', () => toggleControls());
    $('full').addEventListener('click', () => void full());
    $('show-all').addEventListener('click', () => void showAll());
    $('rows-all').addEventListener('click', toggleAllRows);
    showFind(); showStatus();
    const search = globalThis.location?.search || '', asked = search ? new URLSearchParams(search) : null;
    if (asked?.get('handle')) {
      const origin = {from: asked.get('from') || 'outside'};
      for (const k of ['active', 'where']) if (asked.get(k)) origin[k] = asked.get(k);
      try { const turn = JSON.parse(asked.get('turn') || 'null'); if (turn && typeof turn === 'object') origin.turn = turn; } catch (_) { /* no turn */ }
      void openHandle(asked.get('handle'), asked.get('how') || 'node', origin);
    } else { const again = history.restore(); if (again) void renderEntry(again); }
    return readCatalog();
  }
  return {start: glimpseStart, state, choose, render, refresh, full, toggleControls, controlsShown, copy, setView, setFind, navigate, showAll, readCatalog, pick, paintPickers,
    renderHandle, openHandle, openFromPage, resume, renderSpec, toggleAllRows, history: () => history, BOUND, BATCH, ROW_BOUND};
})();
globalThis.opcGlimpseView = glimpseView;
globalThis.opcOpenInView = (handle, context) => glimpseView.openFromPage(handle, context);  // a handle tapped on this page: an entry, or a new root from the pop-up
glimpseView.start();
