// Four-tab proof's browser (test_four_tab_proof.py starts and stops it): the Linux headless Chromium
// (chrome-headless-shell) over CDP, N real tabs of the App kept open for a fixed span of real time.
// Never a visible window, never Dan's Chrome or profile, never port 9911: every URL is the run's own scratch pane.
// Usage: node four_tab_browser.cjs CHROME PROFILE DEBUG_PORT SECONDS OUT_JSON TABS_JSON [WARM_SECONDS]
//   TABS_JSON: [{"name": "desktop-1", "url": "http://127.0.0.1:P/", "storage": {"key": "value"}, "phone": false}, ...]
//   WARM_SECONDS: every tab is opened, then kept loading this long before the measured span starts (steadyFrom).
const fs = require('node:fs'), {spawn} = require('node:child_process');
const [chromePath, profile, debugPort, seconds, out, tabsJson, warmArg] = process.argv.slice(2);
const warm = Math.max(0, Number(warmArg || 0));
const tabs = JSON.parse(tabsJson), base = 'http://127.0.0.1:' + debugPort;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const chrome = spawn(chromePath, ['--headless', '--no-first-run', '--no-default-browser-check', '--disable-gpu',
  '--user-data-dir=' + profile, '--remote-debugging-port=' + debugPort, '--window-size=1400,1000',
  // Every tab is its own visible page: no background throttling may stand in for a hidden tab.
  '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
  '--disable-backgrounding-occluded-windows', 'about:blank'], {stdio: ['ignore', 'ignore', 'pipe']});
fs.writeFileSync(out + '.pid', String(chrome.pid));  // the runner stops this one browser by PID if this driver dies
let chromeLog = '';
chrome.stderr.on('data', d => { if (chromeLog.length < 20000) chromeLog += d; });

class Tab {
  constructor(spec, target) { this.spec = spec; this.target = target; this.seq = 0; this.pending = new Map(); }
  async open() {
    this.ws = new WebSocket(this.target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { this.ws.addEventListener('open', resolve, {once: true});
      this.ws.addEventListener('error', reject, {once: true}); });
    this.ws.addEventListener('message', e => { const x = JSON.parse(e.data), p = this.pending.get(x.id);
      if (p) { this.pending.delete(x.id); x.error ? p.reject(Error(JSON.stringify(x.error))) : p.resolve(x.result); } });
  }
  call(method, params = {}) {
    return new Promise((resolve, reject) => { const id = ++this.seq; this.pending.set(id, {resolve, reject});
      this.ws.send(JSON.stringify({id, method, params})); });
  }
  async evaluate(expression) {
    const r = await this.call('Runtime.evaluate', {expression, returnByValue: true});
    return r.exceptionDetails ? {error: r.exceptionDetails.text} : r.result.value;
  }
}

const VISIBILITY = `(() => { const doc = document, frames = [...doc.querySelectorAll('iframe')].map(f => {
  let hidden = null; try { hidden = f.contentDocument ? f.contentDocument.hidden : null; } catch (_) {}
  return {id: f.id, src: f.getAttribute('src'), inHidden: !!f.closest('[hidden]'), docHidden: hidden}; });
  return {at: Date.now(), href: location.href, hidden: doc.hidden, state: doc.visibilityState, frames}; })()`;

(async () => {
  const report = {started: Date.now(), warm, seconds: Number(seconds), tabs: [], samples: [], error: null};
  try {
    const end = Date.now() + 20000;
    while (true) {
      try { await (await fetch(base + '/json/version')).json(); break; }
      catch (e) { if (Date.now() > end) throw Error('headless browser did not start: ' + chromeLog.slice(-2000)); await sleep(100); }
    }
    const open = [];
    for (const spec of tabs) {
      const target = await (await fetch(base + '/json/new?about:blank', {method: 'PUT'})).json();
      const tab = new Tab(spec, target); await tab.open(); open.push(tab);
      await tab.call('Page.enable'); await tab.call('Runtime.enable');
      await tab.call('Emulation.setFocusEmulationEnabled', {enabled: true});
      if (spec.phone) await tab.call('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 3, mobile: true});
      const seed = Object.entries(spec.storage || {}).map(([k, v]) => `localStorage.setItem(${JSON.stringify(k)}, ${JSON.stringify(v)});`).join('');
      if (seed) await tab.call('Page.addScriptToEvaluateOnNewDocument', {source: `try { ${seed} } catch (_) {}`});
      await tab.call('Page.navigate', {url: spec.url});
      report.tabs.push({name: spec.name, url: spec.url, opened: Date.now()});
    }
    // Every tab has been opened: let them load and settle (the App's first full lists) before the measured span,
    // so a steady state is exactly SECONDS long and the first walk's pages are never counted as steady polls.
    report.opened = Date.now();
    if (warm) await sleep(warm * 1000);
    report.steadyFrom = Date.now();
    const stop = report.steadyFrom + Number(seconds) * 1000;
    while (Date.now() < stop) {
      await sleep(Math.min(10000, Math.max(0, stop - Date.now())));
      report.samples.push(await Promise.all(open.map(async t => ({tab: t.spec.name, ...(await t.evaluate(VISIBILITY))}))));
    }
    report.ended = Date.now();
    try { const version = await (await fetch(base + '/json/version')).json(); const browser = new Tab({}, {webSocketDebuggerUrl: version.webSocketDebuggerUrl});
      await browser.open(); await Promise.race([browser.call('Browser.close'), sleep(5000)]); } catch (_) { /* killed below */ }
  } catch (e) { report.error = String(e.stack || e); process.exitCode = 1; }
  finally {
    report.chromeLog = chromeLog.slice(-4000);
    fs.writeFileSync(out, JSON.stringify(report, null, 2) + '\n');
    await sleep(500); if (chrome.exitCode === null) chrome.kill('SIGKILL');
  }
})();
