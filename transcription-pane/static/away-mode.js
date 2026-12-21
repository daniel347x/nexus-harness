/* Shared desktop/phone away surface. The emergency checkbox is a deliberate Send choice,
 * independent of away status availability. It stores no away, count, presence or delivery fact.
 */
(function (root) {
  'use strict';
  const controllers = new WeakMap();
  const POLL_MS = 60000;
  const errorText = value => {
    if (typeof value === 'string') return value;
    if (value?.error && typeof value.error === 'object')
      return [value.error.code, value.error.message].filter(Boolean).join(': ') || JSON.stringify(value.error);
    return [value?.code, value?.message || value?.error].filter(Boolean).join(': ') || 'The reading is unavailable';
  };
  const countText = value => Number.isInteger(value) && value >= 0 ? String(value) : 'not known';
  // @beacon[
  //   id=opc-pane@captureEmergency,
  //   slice_labels=opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=Read the page's explicit emergency Send checkbox at capture time on desktop and phone. No status read is required and no browser-local away authority or persistence is created.,
  // ]
  function captureEmergency(doc) {
    const choice = doc.querySelector('[data-away-emergency]');
    return choice ? choice.checked === true : undefined;
  }
  // @beacon[
  //   id=opc-pane@readingView,
  //   slice_labels=opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=Present the single product status envelope without reconstructing hold, writer or recovery facts. Shared counts remain distinct; unit, writer and report diagnostics retain their labelled envelopes, exact errors and per-input sources.,
  // ]
  function readingView(answer) {
    if (!answer || answer.ok !== true) throw new Error(String(errorText(answer)));
    const data = answer.data;
    if (!data || !['not_holding', 'holding', 'catching_up'].includes(data.mode))
      throw new Error('The away mode was not recorded');
    const title = data.mode === 'holding' ? 'Holding · ' + countText(data.held_count)
      : data.mode === 'catching_up' ? 'Catching up' : 'Not holding';
    const lines = ['Control revision: ' + (data.revision ?? 'not recorded')];
    if (data.mode === 'catching_up') {
      lines.push('Active batch: ' + countText(data.member_count) + ' messages through M-' + (data.through ?? 'not known'),
        'Arrivals since release: ' + countText(data.arrived_since_release),
        'Pending batch aliases: ' + countText(data.pending_batch_aliases));
    }
    const diagnostics = [
      ['Unit · oc-catch-up.service', data.unit],
      ['Writers · job:oc-catch-up', data.writers],
      ['Report · Mail state', data.report_message],
    ].map(([source, reading]) => source + '\n' + (reading == null ? 'Not recorded' : JSON.stringify(reading, null, 2)));
    if (data.unit?.ok === true && [1, 'exited'].includes(data.unit.exec_main_code) &&
        data.unit.exec_main_status === 2)
      lines.push('Unit exit status 2: terminal PARTIAL for this invocation.');
    return {title, lines, diagnostics};
  }
  // @beacon[
  //   id=opc-pane@mountAwayMode,
  //   slice_labels=opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=One desktop/phone status display over GET /api/away/status and OCTitleBarItem.mount. Read on mount, visibility and one visible-page 60-second cadence; failed reads replace current mode with Away status unavailable. Phone placement stays outside the warning stack and the independent emergency choice never needs this reading.,
  // ]
  function mountAwayMode(doc, {fetchStatus, every = (fn, ms) => setInterval(fn, ms)} = {}) {
    if (controllers.has(doc)) return controllers.get(doc);
    const shared = root.OCTitleBarItem || (typeof require === 'function' ? require('./titlebar-item.js') : null);
    const item = shared?.mount(doc, {key:'away-mode',closedText:'Mail hold ▾',openText:'Mail hold ▴',
      closedTitle:'Show Manager Mail hold status',openTitle:'Hide Manager Mail hold status',label:'Manager Mail hold status'});
    if (!item) return null;
    const slot = doc.querySelector('[data-away-status-slot]');
    if (slot) slot.append(item.box);
    const read = fetchStatus || (async () => {
      const response = await root.fetch('/api/away/status', {cache:'no-store',credentials:'same-origin'});
      const answer = await response.json();
      if (!response.ok && answer?.ok !== false) throw new Error('HTTP ' + response.status);
      return answer;
    });
    let sequence = 0, caption = 'Away status unavailable';
    const paintCaption = () => {
      if (item.trigger) item.trigger.textContent = caption +
        (item.trigger.getAttribute('aria-expanded') === 'true' ? ' ▴' : ' ▾');
    };
    item.trigger?.addEventListener('click', paintCaption);
    function paint(view) {
      caption = view.title;
      const row = doc.createElement('div');
      row.setAttribute('data-away-reading', '');
      row.style.cssText = 'white-space:normal;overflow-wrap:anywhere;';
      const heading = doc.createElement('strong');
      heading.textContent = view.title;
      row.append(heading);
      for (const text of view.lines) {
        const line = doc.createElement('div');
        line.textContent = text;
        row.append(line);
      }
      if (view.diagnostics.length) {
        const details = doc.createElement('details'), summary = doc.createElement('summary'), body = doc.createElement('pre');
        summary.textContent = 'Source details';
        body.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere;max-height:240px;overflow:auto;';
        body.textContent = view.diagnostics.join('\n\n');
        details.append(summary, body);
        row.append(details);
      }
      item.show(row);
      paintCaption();
    }
    async function poll() {
      const own = ++sequence;
      try {
        const answer = await read();
        if (own === sequence) paint(readingView(answer));
      } catch (error) {
        if (own === sequence) paint({title:'Away status unavailable',lines:[String(error.message || error)],diagnostics:[]});
      }
    }
    const controller = {...item,poll};
    controllers.set(doc,controller);
    void poll();
    every(() => { if (doc.hidden !== true) return poll(); },POLL_MS);
    doc.addEventListener('visibilitychange', () => { if (doc.hidden !== true) void poll(); });
    return controller;
  }
  root.OCAwayMode = Object.freeze({ captureEmergency, readingView, mountAwayMode, POLL_MS });
  if (typeof module === 'object' && module.exports) module.exports = root.OCAwayMode;
  else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mountAwayMode(document));
    else mountAwayMode(document);
  }
})(typeof window !== 'undefined' ? window : globalThis);
