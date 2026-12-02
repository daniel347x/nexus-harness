// A program's shape, drawn by hand as SVG (spec [ap:VXED27] §8, §25 MA; Conversation view's terms [ap:WYIEQK]): the JSON
// Meta answers for one program (GET /api/program-shape, read by the sidebar while a Running card is pinned) becomes one
// row per line, one bar per leg coloured by its status, the Conductors' tenures as dashed ticks, a time axis, and one
// plain line of text that says what runs now. Pure: it reads nothing but the shape it is given, keeps no timer and
// builds every node with DOM calls (no markup strings), so a title can never inject anything.
(() => {
  const SVG = 'http://www.w3.org/2000/svg';
  const COLOURS = Object.freeze({done: '#2e7d32', continues: '#1565c0', partial: '#ef6c00', failed: '#c62828',
    superseded: '#757575', running: '#6a1b9a', dispatched: '#9e9e9e'});
  const WIDTH = 600, LABEL = 150, ROW = 16, TOP = 22, AXIS = 14, MAX_LANES = 30;
  const STEPS = [900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800];
  const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const pad = n => String(n).padStart(2, '0');
  function clock(t, step) {
    const d = new Date(t * 1000);
    return step >= 86400 ? (d.getMonth() + 1) + '/' + d.getDate() : pad(d.getHours()) + ':' + pad(d.getMinutes());
  }
  function span(seconds) {
    const m = Math.max(0, Math.round(seconds / 60));
    return m < 60 ? m + 'm' : m < 1440 ? Math.floor(m / 60) + 'h ' + (m % 60) + 'm' : Math.floor(m / 1440) + 'd ' + Math.floor(m % 1440 / 60) + 'h';
  }
  function node(doc, tag, attrs = {}, text) {
    const n = doc.createElementNS ? doc.createElementNS(SVG, tag) : doc.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function html(doc, tag, text, cls) {
    const n = doc.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n;
  }
  // The lanes to draw: every line, or the MAX_LANES with the newest activity (in their own order), with what was left out.
  function lanesOf(shape) {
    const lanes = (Array.isArray(shape?.lanes) ? shape.lanes : []).filter(l => l && Array.isArray(l.legs));
    if (lanes.length <= MAX_LANES) return {lanes, hidden: 0};
    const last = l => Math.max(0, ...l.legs.map(g => num(g.landed) ?? num(g.started) ?? num(g.dispatched) ?? 0));
    const keep = new Set([...lanes].sort((a, b) => last(b) - last(a)).slice(0, MAX_LANES));
    return {lanes: lanes.filter(l => keep.has(l)), hidden: lanes.length - MAX_LANES};
  }
  // The section: a heading line ending in the time of Meta's answer (as of HH:MM, local; none when the shape carries
  // none), so a slow or failed re-read shows; the SVG and the one line of text. Answers a div (never throws on a
  // malformed shape).
  function render(doc, shape) {
    const box = html(doc, 'div', undefined, 'rs-shape');
    const {lanes, hidden} = lanesOf(shape);
    const legs = lanes.flatMap(l => l.legs.map(g => ({...g, line: l.name})));
    const open = legs.filter(g => g.status === 'running' || g.status === 'dispatched');
    const asOf = num(shape?.as_of);
    const head = 'Shape · ' + lanes.length + ' line' + (lanes.length === 1 ? '' : 's') + ' · ' + legs.length + ' leg' + (legs.length === 1 ? '' : 's') +
      (open.length ? ' · ' + open.length + ' open' : '') + (hidden ? ' · ' + hidden + ' older lines not drawn' : '') +
      (asOf !== null ? ' · as of ' + clock(asOf, 0) : '');
    box.append(html(doc, 'div', head, 'rs-shape-head'));
    if (!legs.length) {
      box.append(html(doc, 'div', typeof shape?.coverage === 'string' ? shape.coverage : 'No legs recorded yet.', 'rs-shape-note'));
      return box;
    }
    const times = [num(shape.t0), ...legs.map(g => num(g.dispatched)), ...(shape.tenures || []).map(t => num(t?.from))].filter(t => t !== null);
    const start = Math.min(...times), end = Math.max(num(shape.as_of) ?? 0, ...legs.map(g => num(g.landed) ?? 0), start + 60);
    const scale = (WIDTH - LABEL - 6) / (end - start), x = t => LABEL + (t - start) * scale;
    const height = TOP + ROW * lanes.length + AXIS;
    const svg = node(doc, 'svg', {viewBox: `0 0 ${WIDTH} ${height}`, width: '100%', role: 'img', class: 'rs-shape-svg',
      'aria-label': (shape.name || shape.program || 'the program') + ' as it ran: ' + lanes.length + ' lines, ' + legs.length + ' legs'});
    const step = STEPS.find(s => (end - start) / s <= 6) || STEPS.at(-1);
    for (let t = Math.ceil(start / step) * step; t <= end; t += step) {
      svg.append(node(doc, 'line', {x1: x(t).toFixed(1), y1: TOP - 4, x2: x(t).toFixed(1), y2: height - AXIS, stroke: 'currentColor', 'stroke-opacity': 0.18}));
      svg.append(node(doc, 'text', {x: x(t).toFixed(1), y: height - 3, 'font-size': 9, fill: 'currentColor', 'fill-opacity': 0.7, 'text-anchor': 'middle'}, clock(t, step)));
    }
    for (const tenure of shape.tenures || []) {
      const from = num(tenure?.from); if (from === null) continue;
      const n = Number.isSafeInteger(tenure.n) ? '-' + String(tenure.n).padStart(3, '0') : 'Conductor';
      const tick = node(doc, 'g', {class: 'rs-shape-tenure'});
      tick.append(node(doc, 'line', {x1: x(from).toFixed(1), y1: 10, x2: x(from).toFixed(1), y2: height - AXIS, stroke: 'currentColor', 'stroke-opacity': 0.5, 'stroke-dasharray': '2,3'}),
        node(doc, 'text', {x: (x(from) + 2).toFixed(1), y: 12, 'font-size': 9, fill: 'currentColor', 'fill-opacity': 0.8}, n),
        node(doc, 'title', {}, 'Conductor ' + n + ' from ' + clock(from, 0)));
      svg.append(tick);
    }
    lanes.forEach((lane, i) => {
      const y = TOP + i * ROW;
      svg.append(node(doc, 'text', {x: 2, y: y + 11, 'font-size': 10, fill: 'currentColor'}, String(lane.name || '(no line)').slice(0, 26)));
      for (const g of lane.legs) {
        const from = num(g.dispatched) ?? start, to = Math.max(num(g.landed) ?? end, from + 60);
        const status = typeof g.status === 'string' ? g.status : 'dispatched';
        const what = (g.merge !== undefined && g.merge !== null ? 'merge ' + g.merge : 'Leg ' + (g.n ?? '?')) + ' · ' + (g.socket ? '[ap:' + g.socket + ']' : 'no socket') +
          ' · ' + status + ' · ' + clock(from, 0) + (num(g.landed) !== null ? ' → ' + clock(g.landed, 0) : ' → now') + ' (' + span(to - from) + ')';
        const bar = node(doc, 'rect', {x: x(from).toFixed(1), y: y + 2, width: Math.max(2, x(to) - x(from)).toFixed(1), height: ROW - 5, rx: 2,
          fill: COLOURS[status] || COLOURS.dispatched, class: 'rs-shape-leg', 'data-status': status});
        bar.append(node(doc, 'title', {}, what));
        svg.append(bar);
      }
    });
    box.append(svg);
    box.append(html(doc, 'div', open.length ? 'Open now: ' + open.slice(0, 6).map(g => (g.line || '(no line)') + ' · Leg ' + (g.n ?? '?') + ' (' + g.status + ')').join('; ') +
      (open.length > 6 ? '; and ' + (open.length - 6) + ' more' : '') : 'Nothing open now.', 'rs-shape-note'));
    return box;
  }
  globalThis.opcProgramShape = Object.freeze({render, lanesOf, COLOURS});
})();
