/* Desktop sidebar allotments. The subscription owner supplies the one usage reply.
 * A failed HTTP read retains the last accepted reply with the named error. */
(() => {
  'use strict';
  const POLL_MS = 60000;
  const EXPECTED = {claude: ['weekly', 'Fable weekly'], chatgpt: ['weekly']};
  const PROVIDERS = {claude: 'Claude', chatgpt: 'GPT'};
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const epoch = value => typeof value === 'number' ? value : typeof value === 'string' ? Date.parse(value) / 1000 : NaN;
  const percentText = value => Math.round(value) + '%';
  function shortLabel(label) {
    const text=String(label || '').trim();
    return /^weekly$/i.test(text) ? 'wk' : text.replace(/\s+weekly$/i, '') || '?';
  }
  function leftText(at, now) {
    if (!Number.isFinite(at) || at <= now) return null;
    const m = Math.ceil((at - now) / 60), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60);
    return d ? {major: d + ' d', minor: h ? h + ' h' : ''} :
      h ? {major: h + ' h', minor: m % 60 ? m % 60 + ' min' : ''} : {major: m + ' min', minor: ''};
  }
  const stamp = value => finite(value) ? new Date(value * 1000).toLocaleString() : 'time not known';
  const planLabel = plan => String(plan || '').replace(/^.*max_(\d+)x$/i, 'Max $1×');

  // @beacon[
  //   id=opc-pane@quotaGauges,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Sidebar gauges read the active Claude and ChatGPT registry ids from the one usage reply and display live windows or dated saved figures with stored percentages retained after reset. Missing active identity stays not known and saved_error is named beside every reading.,
  // ]
  function quotaGauges(u, now, fetchError = null) {
    const out = [];
    for (const provider of Object.keys(PROVIDERS)) {
      const id = u?.providers?.find(p => p.provider === provider)?.active;
      const reading = id && u?.accounts?.find(a => a.id === id && a.provider === provider);
      const saved = reading?.status !== 'ok' && reading?.saved;
      const current = reading?.status === 'ok' ? reading : saved;
      const issues = [fetchError && 'last refresh failed: ' + fetchError,
        u?.saved_error && 'saved readings unavailable: ' + u.saved_error].filter(Boolean);
      const missing = !u ? fetchError ? 'allotments unavailable: ' + fetchError : 'reading the allotments…' :
        !reading ? 'active login not known' : (reading.status + (reading.error ? ': ' + reading.error : '') + ' · not read');
      const windows = current?.windows?.length ? current.windows : EXPECTED[provider].map(label => ({label}));
      for (const w of windows) {
        const raw = w.raw?.window || w;
        const label = raw.label || w.window || w.id || 'window', reset = epoch(w.resets_at);
        const percent = finite(w.percent_used) ? w.percent_used : null;
        const observed = saved ? w.observed_at : reading?.observed_at;
        const clock = finite(observed) ? 'read ' + stamp(observed) : 'sampled ' + stamp(w.last_sampled_at);
        const history = saved ? 'saved · ' + clock : clock;
        const resetLine = Number.isFinite(reset) ? saved && reset <= now ?
          'Read at that time before the reset at ' + stamp(reset) + '; has not been read since.' :
          'resets ' + stamp(reset) : 'reset time unknown';
        const models = Object.entries(reading?.models || {}).map(([model, m]) => model + ': ' +
          (m.available === true ? 'available now' : m.available === false ? 'not available' : 'availability not known'));
        out.push({provider, key: label, label: shortLabel(label), percent, left: percent === null ? null : leftText(reset, now),
          state: percent === null ? 'unknown' : saved ? 'saved' : 'known',
          title: [PROVIDERS[provider] + (reading?.account?.plan ? ' ' + planLabel(reading.account.plan) : '') + ' · ' + label + ' window',
            current ? percent === null ? 'figure not known' : percentText(100 - percent) + ' left · ' + percentText(percent) + ' used' : missing,
            ...(current ? [resetLine, history] : []), ...models, ...issues,
            'Click the row to read the providers now.'].join('\n')});
      }
    }
    return out;
  }
  function el(doc, tag, cls, text) { const n = doc.createElement(tag); n.className = cls; if (text) n.textContent = text; return n; }
  function paint(bar, gauges) {
    const key = gauges.map(g => g.provider + ':' + g.key).join('|'), doc = bar.ownerDocument;
    if (bar.dataset.layout !== key) {
      const groups = [];
      for (const provider of Object.keys(PROVIDERS)) {
        const group = el(doc, 'span', 'quota-group'); group.dataset.provider = provider;
        group.append(el(doc, 'span', 'quota-provider', PROVIDERS[provider]));
        for (const g of gauges.filter(g => g.provider === provider)) {
          const node = el(doc, 'span', 'quota-gauge'); node.setAttribute('role', 'img');
          const left = el(doc, 'span', 'quota-left');
          left.append(el(doc, 'span', 'quota-left-major'), el(doc, 'span', 'quota-left-minor'));
          node.append(el(doc, 'span', 'quota-pie'), el(doc, 'span', 'quota-label'), el(doc, 'span', 'quota-pct'), left);
          group.append(node);
        }
        groups.push(group);
      }
      bar.replaceChildren(...groups); bar.dataset.layout = key;
    }
    const nodes = bar.querySelectorAll('.quota-gauge');
    gauges.forEach((g, i) => {
      const node = nodes[i]; node.dataset.state = g.state; node.title = g.title;
      if (g.percent === null) node.style.removeProperty('--quota-fill'); else node.style.setProperty('--quota-fill', g.percent.toFixed(1));
      node.querySelector('.quota-label').textContent = g.label;
      node.querySelector('.quota-pct').textContent = g.percent === null ? '?' : percentText(g.percent);
      const left = node.querySelector('.quota-left'); left.hidden = !g.left;
      left.firstChild.textContent = g.left?.major || ''; left.lastChild.textContent = g.left?.minor ? ' ' + g.left.minor : '';
      node.setAttribute('aria-label', g.title.split('\n').slice(0, 2).join(': '));
    });
  }
  // @beacon[
  //   id=opc-pane@createQuotaBar,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Read the default usage reply every sixty seconds while visible and on explicit click. Validate its version and backend and keep the accepted reply visible after a named HTTP failure; no retired refresh flag or cache envelope.,
  // ]
  function createQuotaBar(bar, {fetch = globalThis.fetch, doc = bar.ownerDocument} = {}) {
    const state = {usage: null, error: null, busy: false, timer: 0, due: 0};
    function render() { paint(bar, quotaGauges(state.usage, Date.now() / 1000, state.error)); bar.dataset.busy = String(state.busy); }
    function schedule() { clearTimeout(state.timer); state.due = Date.now() + POLL_MS; state.timer = setTimeout(tick, POLL_MS); }
    function tick() { if (doc.hidden === true) schedule(); else void read(); }
    async function read(force = false) {
      if (state.busy) return;
      if (!force && doc.hidden === true) { schedule(); return; }
      state.busy = true; render();
      try {
        const response = await fetch('/api/usage', {cache: 'no-store'}), data = JSON.parse(await response.text());
        if (!response.ok || data?.schemaVersion !== 1 || data.backend !== 'usage') throw new Error(data?.error || 'HTTP ' + response.status);
        state.usage = data; state.error = null;
      } catch (e) { state.error = String(e.message || e); }
      finally { state.busy = false; }
      schedule(); render();
    }
    bar.addEventListener('click', () => void read(true));
    bar.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); void read(true); } });
    doc.addEventListener('visibilitychange', () => { if (doc.hidden !== true && Date.now() >= state.due) void read(); });
    setInterval(render, 30000); render(); void read();
    return {read, render};
  }
  globalThis.opcQuotaBar = Object.freeze({quotaGauges, shortLabel, leftText});
  if (typeof document !== 'undefined' && document.getElementById('quota-bar')) createQuotaBar(document.getElementById('quota-bar'));
})();
