'use strict';
// Opt-in timings of the phone page's Rounds sheet (/m), for the iPad investigation (quick [ap:9G1UDD]): headless Chrome and
// WebKit open, fill and close the sheet in well under a second at iPad and iPhone sizes, so where the iPad's seconds go has
// to be measured on the iPad itself. /m?timing=1 turns it on for this browser (remembered: pane_m_v1:rounds_timing) and
// /m?timing=0 turns it off. Off, nothing here runs. On, a one-line ⏱ readout at the top of the screen says how long the last
// open, fill and close took (taps pass through it); Copy puts the whole report, where the time went, on the clipboard.
// It only watches (capture-phase listeners, observers, a frame clock, Resource Timing, a read of the page's outline state):
// it changes nothing the page does.

// @beacon[
//   id=opc-pane@roundsTiming,
//   slice_labels=opc-pane,opc-rounds,
//   kind=ast,
//   comment=Opt-in (/m?timing=1, remembered per browser; ?timing=0 off) Rounds sheet timings on the phone page, watch only: a press on the Rounds pill begins an open, on Close / outside / ↓ Latest / Escape a close; finger lift, click, the sheet's hidden flip (the page's own work done), the next two frames, rows filling in, the conversation's reads and the outline still reading, frame-clock stalls (also the 30 s before) and viewport/mutation counts are timed against it. The ⏱ readout shows the last open and close; Copy gives the whole report with device facts. Off, it returns at once.,
// ]
function roundsTiming() {
  const KEY = 'pane_m_v1:rounds_timing';
  let on = false;
  try {
    const asked = new URLSearchParams(location.search).get('timing');
    if (asked === '1') localStorage.setItem(KEY, '1'); else if (asked === '0') localStorage.removeItem(KEY);
    on = localStorage.getItem(KEY) === '1';
  } catch (_) { on = false; }
  if (!on) return null;

  const STALL_MS = 50, SETTLE_MS = 2000, FILL_CAP_MS = 120000, KEEP = 12, RING = 300, BEFORE_MS = 30000, NO_CHANGE_MS = 60000;
  const now = () => performance.now(), round = ms => Math.round(ms), sec = ms => (ms / 1000).toFixed(ms < 10000 ? 2 : 1) + ' s';
  const $ = id => document.getElementById(id);
  const stalls = [], seenChanges = [], measures = [], eventReads = [];  // frame-clock gaps, page shown/hidden, results, reads
  let cur = null, readout = null, frameLast = 0, frameOn = false, paintTimer = 0, openedAt = null, openScrolls = 0;  // the sheet open since
  const counts = () => ({viewport: 0, resize: 0, rootStyle: 0, body: 0, conversation: 0, list: 0, listScroll: 0});
  let tally = counts();
  const page = () => { try { return globalThis.phoneManager || (typeof phoneManager !== 'undefined' ? phoneManager : null); } catch (_) { return null; } };
  const outlines = () => { try { return [...(page()?.state?.outlines?.values() || [])]; } catch (_) { return []; } };
  const outlineReading = () => outlines().some(o => o.reading);

  // The frame clock: every gap over STALL_MS between two frames is a stall (WebKit has no long-task API).
  function frame(t) {
    if (frameLast && t - frameLast > STALL_MS) { stalls.push([frameLast, t - frameLast]); if (stalls.length > RING) stalls.shift(); }
    frameLast = t;
    if (document.visibilityState === 'visible') requestAnimationFrame(frame); else { frameOn = false; frameLast = 0; }
  }
  function startFrames() { if (!frameOn && document.visibilityState === 'visible') { frameOn = true; frameLast = 0; requestAnimationFrame(frame); } }
  document.addEventListener('visibilitychange', () => {
    seenChanges.push([now(), document.visibilityState]); if (seenChanges.length > 40) seenChanges.shift(); startFrames();
  });
  startFrames();
  const stallsIn = (from, to) => {
    const s = stalls.filter(([at, gap]) => at + gap > from && at < to);
    return {count: s.length, totalMs: round(s.reduce((n, [, gap]) => n + gap, 0)), maxMs: round(Math.max(0, ...s.map(([, gap]) => gap)))};
  };
  // The conversation's own reads (its window, the outline's lean pages, History pages), kept by an observer: the Resource
  // Timing buffer itself fills up on a page that polls.
  try {
    new PerformanceObserver(list => {
      for (const e of list.getEntries()) if (/\/api\/(claude|opencode|history)\/events/.test(e.name)) {
        eventReads.push({name: e.name, start: e.startTime, end: e.responseEnd}); if (eventReads.length > RING) eventReads.shift();
      }
    }).observe({type: 'resource', buffered: true});
  } catch (_) { /* no Resource Timing: reads stay unknown */ }
  const reads = (from, to) => eventReads.filter(e => e.end >= from && e.start <= to).map(e => ({
    path: e.name.replace(location.origin, '').replace(/([?&](sessionRef|scopeRef|targetRef|fileEpoch|cursor|key)=)[^&]*/g, '$1…').slice(0, 120),
    startMs: round(e.start - from), ms: round(e.end - e.start)}));
  const sheet = () => $('m-rounds'), list = () => $('m-rounds-list'), shown = () => sheet()?.hidden === false;
  const rows = () => list()?.childElementCount || 0;

  function begin(kind, how, event) {
    if (cur && !cur.done) finish(cur, kind === 'close' ? filling(cur) : 'superseded');
    tally = counts();
    const m = cur = {kind, how, at: new Date().toISOString(), down: event.timeStamp || now(), rowsStart: rows(), fillAt: null, rowSteps: []};
    if (kind === 'close' && openedAt !== null) m.sheetOpen = {ms: round(m.down - openedAt), stalls: stallsIn(openedAt, m.down), listScrolls: openScrolls};
    if (kind === 'open') m.before = {
      shownAgoMs: (() => { const v = [...seenChanges].reverse().find(([, s]) => s === 'visible'); return v ? round(m.down - v[0]) : null; })(),
      stalls: stallsIn(m.down - BEFORE_MS, m.down)};
    setTimeout(() => { if (m === cur && !m.done && m.flip === undefined) finish(m, 'no change'); }, NO_CHANGE_MS);
    startFrames(); paint();
  }
  const at = (event, selector) => event.target instanceof Element && event.target.closest(selector);
  // A row's own press (a scroll starts on one) is not a close: a row tap jumps, which is not measured here.
  function press(event) {
    if (!shown() && at(event, '#m-latest, #m-rounds-pill')) begin('open', at(event, '#m-rounds-pill') ? 'maximized pill' : 'Rounds pill', event);
    else if (shown() && at(event, '#m-rounds-close')) begin('close', 'Close', event);
    else if (shown() && at(event, '#m-rounds-latest')) begin('close', '↓ Latest', event);
    else if (shown() && at(event, '#m-rounds-backdrop')) begin('close', 'outside', event);
    else return;
    cur.pressId = event.target.closest('[id]')?.id;
  }
  // One finger press arrives as pointerdown and touchstart: the second of the pair is the same press.
  const dedupe = handler => event => { if (cur && !cur.done && event.timeStamp - cur.down < 400 && cur.pressId === event.target?.closest?.('[id]')?.id) return; handler(event); };
  addEventListener('touchstart', dedupe(press), {capture: true, passive: true});
  addEventListener('pointerdown', dedupe(press), {capture: true, passive: true});
  addEventListener('keydown', event => { if (event.key === 'Escape' && shown() && !(cur && !cur.done)) begin('close', 'Escape', event); }, true);
  const lift = event => { if (cur && !cur.done && cur.lift === undefined && cur.flip === undefined) cur.lift = event.timeStamp; };
  addEventListener('touchend', lift, {capture: true, passive: true});
  addEventListener('pointerup', lift, {capture: true, passive: true});
  addEventListener('click', event => {
    if (cur && !cur.done && cur.click === undefined && cur.flip === undefined) { cur.click = event.timeStamp; cur.clickSeen = now(); }
  }, true);

  // The sheet's hidden flips inside the page's own tap handler (setRounds); this observer runs once that whole task is done.
  function flipped() {
    const m = cur; if (!m || m.done || m.flip !== undefined || shown() !== (m.kind === 'open')) return;
    m.flip = now();
    requestAnimationFrame(() => { m.frame1 = now(); requestAnimationFrame(() => {
      m.frame2 = now(); m.rowsAtFrame = rows();
      if (m.kind === 'open') { openedAt = m.frame2; openScrolls = 0; } else openedAt = null;
      paint(); settle(m);
    }); });
  }
  function settle(m) {
    if (m !== cur || m.done) return;
    if (m.kind === 'open' && shown()) {
      const last = Math.max(m.frame2, m.fillAt || 0, ...reads(m.down, now()).map(r => m.down + r.startMs + r.ms));
      if (now() - m.down < FILL_CAP_MS && (outlineReading() || now() - last < SETTLE_MS)) { setTimeout(() => settle(m), 250); return; }
    }
    finish(m, m.kind === 'open' && !shown() ? filling(m) : m.kind === 'open' && outlineReading() ? 'still reading at ' + sec(FILL_CAP_MS) : 'settled');
  }
  // An open cut short by its close: still filling only if rows were still arriving or the outline was still being read.
  const filling = m => m.kind === 'open' && (outlineReading() || m.fillAt && now() - m.fillAt < SETTLE_MS) ? 'closed while filling' : 'settled';
  function finish(m, end) {
    if (m.done) return;
    m.done = true;
    if (end === 'no change') { paint(); return; }  // a press that neither opened nor closed the sheet (a drag, a refused tap)
    const until = m.kind === 'open' ? Math.max(m.frame2 || now(), m.fillAt || 0) : (m.frame2 || now()), o = outlines();
    const result = {kind: m.kind, how: m.how, at: m.at, end,
      totalMs: m.frame2 ? round(m.frame2 - m.down) : null,                                      // finger down → the frame after the change
      fingerMs: m.lift !== undefined ? round(m.lift - m.down) : null,                           // finger down → finger up
      busyMs: m.clickSeen !== undefined ? round(m.clickSeen - (m.lift ?? m.click)) : null,      // finger up → the page ran the tap
      workMs: m.flip !== undefined && m.clickSeen !== undefined ? round(m.flip - m.clickSeen) : null,  // the page's own work for it
      paintMs: m.frame2 && m.flip !== undefined ? round(m.frame2 - m.flip) : null,              // its change → the second frame after
      rowsStart: m.rowsStart, rowsAtFrame: m.rowsAtFrame ?? null, rowsFinal: rows(),
      fillMs: m.kind === 'open' && m.fillAt ? round(m.fillAt - m.down) : null, rowSteps: m.rowSteps.slice(0, 20),
      reads: reads(m.down, until + 1), stalls: stallsIn(m.down, until), counts: {...tally}, before: m.before || null, sheetOpen: m.sheetOpen || null,
      outline: o.map(x => ({items: x.items?.length ?? null, end: x.end ?? null, reading: !!x.reading, ready: !!x.ready, complete: !!x.complete, failed: !!x.failed, unsupported: !!x.unsupported}))};
    measures.push(result); if (measures.length > KEEP) measures.shift();
    paint();
  }
  // Counters during a measurement, and the rows filling in.
  const mo = new MutationObserver(records => {
    for (const r of records) {
      if (r.target === sheet() && r.attributeName === 'hidden') { flipped(); continue; }
      if (!cur || cur.done || readout?.contains(r.target)) continue;
      if (r.target === document.documentElement) tally.rootStyle++;
      else if (list()?.contains(r.target)) tally.list++;
      else if ($('m-messages')?.contains(r.target)) tally.conversation++;
      else tally.body++;
    }
    const m = cur;
    if (m && !m.done && m.kind === 'open' && m.flip !== undefined) {
      const n = rows(), last = m.rowSteps.at(-1);
      if (!last || last[1] !== n) { m.rowSteps.push([round(now() - m.down), n]); if (m.frame2) m.fillAt = now(); }
    }
  });
  globalThis.visualViewport?.addEventListener('resize', () => { if (cur && !cur.done) tally.viewport++; });
  globalThis.visualViewport?.addEventListener('scroll', () => { if (cur && !cur.done) tally.viewport++; });
  addEventListener('resize', () => { if (cur && !cur.done) tally.resize++; });
  addEventListener('scroll', event => {
    if (event.target !== list()) return;
    if (cur && !cur.done) tally.listScroll++;
    if (shown()) openScrolls++;
  }, {capture: true, passive: true});

  // ---- the readout
  function line(r) {
    if (!r) return '';
    const head = (r.kind === 'open' ? 'Open' : 'Close (' + r.how + ')') + ' ' + (r.totalMs !== null ? sec(r.totalMs) : '…');
    const why = [r.fingerMs !== null && 'finger ' + sec(r.fingerMs), r.busyMs !== null && 'busy ' + sec(r.busyMs), r.workMs !== null && 'work ' + sec(r.workMs),
      r.paintMs !== null && 'paint ' + sec(r.paintMs)].filter(Boolean).join(' · ');
    const fill = r.kind === 'open' ? ' | rows ' + (r.rowsAtFrame ?? '?') + '→' + r.rowsFinal + (r.fillMs !== null ? ', filled ' + sec(r.fillMs) : '') +
      (r.reads.length ? ', ' + r.reads.length + ' reads (slowest ' + sec(Math.max(...r.reads.map(x => x.ms))) + ')' : '') + (r.end !== 'settled' ? ', ' + r.end : '') : '';
    const st = r.stalls.count ? ' | ' + r.stalls.count + ' stalls, ' + sec(r.stalls.totalMs) + ' (longest ' + sec(r.stalls.maxMs) + ')' : ' | no stalls';
    const before = r.before && r.before.stalls.count ? ' | before it: ' + sec(r.before.stalls.totalMs) + ' stalled' +
      (r.before.shownAgoMs !== null ? ', page shown ' + sec(r.before.shownAgoMs) + ' earlier' : '') : '';
    const open = r.sheetOpen ? ' | while open ' + sec(r.sheetOpen.ms) + ': ' + r.sheetOpen.listScrolls + ' list scrolls, ' + sec(r.sheetOpen.stalls.totalMs) + ' stalled' : '';
    return head + (why ? ' (' + why + ')' : '') + fill + st + before + open;
  }
  // One short line (taps pass through it to the page): the last open (and its busy part), fill and close, or what is running.
  function short() {
    const last = kind => [...measures].reverse().find(r => r.kind === kind), o = last('open'), c = last('close'), m = cur && !cur.done ? cur : null;
    if (m) return '⏱ ' + (m.kind === 'open' ? 'opening' : 'closing') + '… ' + sec(now() - m.down) + (m.kind === 'open' && m.flip !== undefined ? ' · ' + rows() + ' rows' : '');
    if (!o && !c) return '⏱ Rounds timing on: tap the Rounds pill';
    return '⏱ ' + [o && 'open ' + (o.totalMs !== null ? sec(o.totalMs) : '?') + (o.busyMs >= 250 ? ' (busy ' + sec(o.busyMs) + ')' : ''),
      o && o.fillMs !== null && 'filled ' + sec(o.fillMs), c && 'close ' + (c.totalMs !== null ? sec(c.totalMs) : '?'),
      (o?.stalls.totalMs || 0) + (c?.stalls.totalMs || 0) + (c?.sheetOpen?.stalls.totalMs || 0) > 0 &&
        'stalls ' + sec((o?.stalls.totalMs || 0) + (c?.stalls.totalMs || 0) + (c?.sheetOpen?.stalls.totalMs || 0))].filter(Boolean).join(' · ');
  }
  function paint() {
    if (!readout) return;
    const lines = readout.querySelector('.rt-lines'), m = cur && !cur.done;
    lines.textContent = short();
    const last = kind => [...measures].reverse().find(r => r.kind === kind);
    readout.title = [line(last('open')), line(last('close'))].filter(Boolean).join('\n');
    if (m && !paintTimer) paintTimer = setTimeout(() => { paintTimer = 0; paint(); }, 500);
  }
  function facts() {
    const vv = globalThis.visualViewport, media = q => { try { return matchMedia(q).matches; } catch (_) { return null; } }, st = page()?.state;
    return {userAgent: navigator.userAgent, platform: navigator.platform, maxTouchPoints: navigator.maxTouchPoints, standalone: navigator.standalone ?? null,
      window: [innerWidth, innerHeight], screen: [screen.width, screen.height], devicePixelRatio,
      visualViewport: vv ? [round(vv.width), round(vv.height), vv.scale, round(vv.offsetTop)] : null,
      phoneLayout: media('(max-width: 499px), (max-height: 499px)'), coarse: media('(pointer: coarse)'), hover: media('(hover: hover)'),
      body: {...document.body.dataset}, active: document.activeElement?.id || document.activeElement?.tagName || null,
      elements: document.getElementsByTagName('*').length, messages: $('m-messages')?.childElementCount ?? null, rows: rows(),
      ledgerRounds: st?.rounds?.rounds?.length ?? null, follow: st?.follow ?? null};
  }
  function report() {
    return JSON.stringify({roundsTiming: 1, page: location.pathname, taken: new Date().toISOString(), facts: facts(), measures,
      stallsLast60s: stallsIn(now() - 60000, now()), visibility: seenChanges.map(([t, s]) => [round(t - now()), s])}, null, 1);
  }
  async function copy(button) {
    const text = report();
    let ok = false;
    try { await navigator.clipboard.writeText(text); ok = true; } catch (_) {
      const area = document.createElement('textarea'); area.value = text; area.setAttribute('readonly', ''); area.style.cssText = 'position:fixed;opacity:0';
      document.body.append(area); area.select(); try { ok = document.execCommand('copy'); } catch (__) { ok = false; } area.remove();
    }
    button.textContent = ok ? '✓ Copied' : 'Copy failed'; setTimeout(() => { button.textContent = 'Copy'; }, 1500);
  }
  function mount() {
    const style = document.createElement('style'); style.id = 'm-rounds-timing-style';
    style.textContent = '#m-rounds-timing{position:fixed;z-index:80;left:4px;top:calc(var(--m-viewport-top,0px) + 2px);max-width:calc(100vw - 8px);' +
      'display:flex;gap:6px;align-items:center;padding:2px 2px 2px 6px;border:1px solid #6b778b;border-radius:8px;background:rgba(18,22,30,.9);color:#e4e8ef;' +
      'font:11.5px/1.3 ui-monospace,SFMono-Regular,Menlo,monospace;pointer-events:none}' +
      '#m-rounds-timing .rt-lines{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}' +
      '#m-rounds-timing button{flex:none;height:24px;padding:0 8px;font:12px system-ui,sans-serif;border:1px solid #6b778b;border-radius:6px;background:#283d5b;color:#fff;pointer-events:auto}';
    document.head.append(style);
    readout = document.createElement('div'); readout.id = 'm-rounds-timing'; readout.setAttribute('role', 'status'); readout.setAttribute('data-opc-no-handles', '');
    const lines = document.createElement('div'); lines.className = 'rt-lines';
    const button = document.createElement('button'); button.type = 'button'; button.textContent = 'Copy';
    button.addEventListener('click', () => void copy(button));
    readout.append(lines, button); document.body.append(readout);
    mo.observe(document.documentElement, {attributes: true, attributeFilter: ['style']});
    mo.observe(document.body, {attributes: true, childList: true, characterData: true, subtree: true});
    paint();
  }
  if (document.body) mount(); else document.addEventListener('DOMContentLoaded', mount, {once: true});
  return Object.freeze({report, measures: () => measures.slice(), facts});
}
globalThis.opcRoundsTiming = roundsTiming();
