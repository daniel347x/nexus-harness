/* Actual /m main composer, driven the way Dan uses it: the complete production m.html in a same-origin frame,
 * every production script and stylesheet discovered from that page in document order, CDP device metrics and
 * trusted touch taps (window.tapAt from run_phone_device_browser.cjs), inert browser audio and inert HTTP.
 *
 * A scenario is one fresh complete page boot (as phone-pills does); a "reload" is a second complete boot on the
 * same word store, so the page's real stored-snapshot path runs. Type is delivered through the page's own
 * textarea input event; every tap is a trusted CDP touch.
 *
 * What is real: the production page bytes, the shared composer and its view, the main textarea/strip/recorder
 * controls, the real public opcComposer.get() state, the real Claude request body and the exact-ACK matcher.
 * What stands in: /api/dictation (controlled words), the OpenRouter response (controlled Refine/structure text),
 * browser audio (fake stream/worklet), and a fixture-native Claude receipt ledger. The ledger models the server's
 * durable exact-receipt mechanism — one semantic delivery per messageUuid — but it is a stand-in, NOT a live
 * provider, native host or physical-device proof.
 *
 * The fixture never touches phoneManager, the retired drafts API, a product test hook or a substitute core:
 * ordinary actions go through the page's own controls; opcComposer.get() is used only to observe state.
 */
(async () => {
  'use strict';
  const checks = [], observations = [], errors = [], requests = [], passes = [];
  let discovered = {scripts: [], styles: []}, deliveries = [];
  const check = (name, passed, info) => {
    checks.push({name, passed: !!passed, ...(info === undefined ? {} : {info})});
    if (!passed) throw Error(name + (info === undefined ? '' : ' · ' + JSON.stringify(info)));
  };
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const until = async (fn, what, n = 1600, step = 5) => {
    for (let i = 0; i < n; i++) {
      let ok = false; try { ok = !!fn(); } catch (_) { ok = false; }
      if (ok) return;
      await sleep(step);
    }
    throw Error((typeof what === 'function' ? what() : what) + ' did not settle.');
  };
  const clone = value => JSON.parse(JSON.stringify(value));
  const safe = text => String(text).replace(/<\/script/gi, '<\\/script');
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
  const KEY = 'pane_composer_v1';
  const transcription = text => {
    let best = null;
    for (const match of String(text).matchAll(/<transcription>/g)) {
      const end = String(text).indexOf('</transcription>', match.index); if (end < 0) continue;
      const span = end - match.index, value = String(text).slice(match.index + 15, end).trim();
      if (!best || span < best.span) best = {span, value};
    }
    return best ? best.value : '';
  };
  const claudeFields = body => ({schemaVersion: body.schemaVersion, backend: body.backend, targetRef: body.targetRef,
    executionId: body.executionId, generation: body.generation, messageUuid: body.messageUuid,
    original: body.original, submitted: body.submitted});

  try {
    const initial = document.getElementById('phone'); initial?.remove();
    check('the fixture is not on a production pane origin', !['9911', '9899'].includes(location.port));
    check('the trusted device driver is present', window.nativeTouchDriver === true);
    if (!window.ConversationHarness) throw Error('conversation-harness.cjs did not load.');
    const H = window.ConversationHarness;

    // ---- Discovery: the complete actual m.html, and its production styles/scripts in document order.
    const staticBase = new URL('../static/', location.href);
    const sharedBase = new URL('../../chrome-extension/codenomad-session-watcher/', staticBase);
    const cache = new Map();
    const asset = async name => {
      const clean = String(name).replace(/^\//, '');
      if (cache.has(clean)) return cache.get(clean);
      const url = new URL(clean, ['tool-record-text.js', 'tool-preview-core.js'].includes(clean) ? sharedBase : staticBase);
      if (url.origin !== location.origin) throw Error('Fixture assets must stay on the isolated origin: ' + name);
      const response = await fetch(url);
      if (!response.ok) throw Error('Missing fixture asset: ' + clean);
      const text = await response.text(); cache.set(clean, text); return text;
    };
    const markup = new DOMParser().parseFromString(await asset('m.html'), 'text/html');
    const styleLinks = [...markup.querySelectorAll('link[rel="stylesheet"]')].map(link => ({href: link.getAttribute('href'), text: null}));
    for (const link of [...markup.querySelectorAll('link')]) link.remove();
    const scriptSpecs = [...markup.scripts].map(script => ({src: script.getAttribute('src'), text: script.textContent}));
    for (const script of [...markup.scripts]) script.remove();
    for (const style of styleLinks) style.text = await asset(style.href);
    for (const spec of scriptSpecs) if (spec.src) spec.text = await asset(spec.src);
    discovered = {scripts: scriptSpecs.map(spec => spec.src || '(inline)'), styles: styleLinks.map(style => style.href)};
    const headHtml = markup.head.innerHTML, bodyHtml = markup.body.innerHTML;
    const bodyAttrs = [...markup.body.attributes].map(attr => ' ' + attr.name + '="' + attr.value + '"').join('');
    const before = (a, b) => discovered.scripts.indexOf(a) >= 0 && discovered.scripts.indexOf(b) >= 0 && discovered.scripts.indexOf(a) < discovered.scripts.indexOf(b);
    const styleBefore = (a, b) => discovered.styles.indexOf(a) >= 0 && discovered.styles.indexOf(b) >= 0 && discovered.styles.indexOf(a) < discovered.styles.indexOf(b);

    check('the actual m.html was fetched, not a stub', markup.title === 'Managers' && !!markup.getElementById('m-page') &&
      !!markup.getElementById('m-draft') && !!markup.getElementById('m-drafts') && !!markup.getElementById('m-mic') &&
      !!markup.getElementById('m-mic-pause') && !!markup.getElementById('m-send-cancel') && !!markup.getElementById('m-send'));
    check('every production script and style was discovered from m.html in document order', discovered.styles[0] === '/m.css' &&
      styleBefore('/m.css', '/dictation-flow.css') && styleBefore('/dictation-flow.css', '/reply.css') && discovered.scripts.length >= 40 &&
      scriptSpecs.find(spec => spec.src === '/m.js')?.text.length > 100000 &&
      scriptSpecs.find(spec => spec.src === '/composer-core.js')?.text.includes('function reduce'),
      {scripts: discovered.scripts.length, styles: discovered.styles.length, firstStyle: discovered.styles[0]});
    check('the composer stack is discovered in its production order', before('/dictation.js', '/composer-core.js') &&
      before('/composer-core.js', '/composer.js') && before('/composer.js', '/composer-view.js') &&
      before('/composer-view.js', '/phone-composer.js') && before('/phone-composer.js', '/composer-delivery.js') &&
      before('/composer-delivery.js', '/m.js') && before('/m.js', '/view-frame.js'));

    // ---- Inert host and provider: the fixture's one manager row and closed reader.
    const source = H.makeScaleFixture({source: 'host-stored', rows: 18});
    const descriptor = source.descriptor;
    const reader = H.makeReader({fixtures: [source]});
    const transport = reader.actor('phone', 'composer-phone');
    const SEED = {refine_provider: 'openrouter', refine_openrouter_api_key: 'inert-fixture-only'};

    // ---- Fixture state: per-boot page contexts, persistent word stores, and the stand-in native receipt ledger.
    const stores = new Map(), boots = new Map(), ledger = new Map();
    let frame = null, active = null, bootSeq = 0, sizeToken = 0;

    const ensureStore = (id, seed) => {
      if (!stores.has(id)) stores.set(id, {map: new Map(Object.entries(seed || {})), fail: false});
      return stores.get(id);
    };
    const teardown = () => {
      if (active) {
        for (const error of active.errors) errors.push(active.bootId + ': ' + error);
        boots.delete(active.bootId); active = null;
      }
      if (frame) { frame.remove(); frame = null; }
    };

    const provider = async (ctx, rawBody) => {
      const body = JSON.parse(rawBody || '{}');
      const raw = (body.messages || []).map(message => typeof message.content === 'string' ? message.content
        : (message.content || []).map(part => part.text || '').join('\n')).join('\n');
      const structure = /STRUCTURE MODE/.test(raw), passage = transcription(raw);
      passes.push({boot: ctx.bootId, kind: structure ? 'structure' : 'refine', passage: passage.slice(0, 160)});
      if (structure) {
        if (ctx.holdStructure) await new Promise(resolve => ctx.structureWaiters.push(resolve));
        const reply = ctx.structureReply != null ? ctx.structureReply : '[]';
        ctx.structureReply = null;
        return JSON.stringify({choices: [{finish_reason: 'stop', message: {content: typeof reply === 'string' ? reply : JSON.stringify(reply)}}]});
      }
      if (ctx.holdRefine) await new Promise(resolve => ctx.refineWaiters.push(resolve));
      const found = /raw chunk (\d+)/.exec(passage);
      const content = ctx.refineReply || ('Refined ' + (found ? 'chunk ' + found[1] : 'passage') + ' prose.');
      ctx.refineReply = null;
      return JSON.stringify({choices: [{finish_reason: 'stop', message: {content}}]});
    };

    const pageRequest = async (bootId, href, init) => {
      const ctx = boots.get(bootId); if (!ctx) throw Error('A closed fixture page made a request.');
      const url = new URL(href);
      if (url.host === 'openrouter.ai') {
        requests.push({boot: bootId, method: init.method, url: url.href, external: true});
        return {status: 200, body: await provider(ctx, init.body || '{}')};
      }
      if (url.origin !== location.origin) throw Error('No live transport permitted: ' + href);
      const path = url.pathname, method = init.method;
      requests.push({boot: bootId, method, path, query: url.search.slice(1)});
      if (method === 'POST' && path === '/api/dictation') {
        const n = ++ctx.dictationCount;
        if (ctx.holdDictation) await new Promise(resolve => ctx.dictationWaiters.push(resolve));
        const text = ctx.dictationTexts?.shift?.() || ('raw chunk ' + n + ' words');
        ctx.dictations.push({n, text, audio: init.audio || 0});
        return {status: 200, body: JSON.stringify({text, seconds: 1})};
      }
      if (method === 'POST' && path === '/api/claude/send') {
        const body = JSON.parse(init.body || '{}');
        ctx.sendBodies.push(body);
        let entry = ledger.get(body.messageUuid);
        if (!entry) {
          entry = {record: {execution_id: body.executionId, generation: body.generation, message_uuid: body.messageUuid,
            original: body.original, submitted: body.submitted, durable: true, acknowledged: true, status: 'acknowledged'},
            deliveries: 1, posts: 1, bodies: [clone(body)]};
          ledger.set(body.messageUuid, entry);
        } else { entry.posts++; entry.bodies.push(clone(body)); }
        const receipt = {...entry.record};
        if (ctx.corruptNext) { Object.assign(receipt, ctx.corruptNext); ctx.corruptNext = null; }
        if (ctx.holdSends > 0) { ctx.holdSends--; await new Promise(resolve => ctx.sendWaiters.push(resolve)); }
        return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'claude', ...clone(descriptor), receipt})};
      }
      if (method === 'GET' && path === '/api/claude/receipt') {
        const id = url.searchParams.get('messageUuid'), entry = ledger.get(id);
        return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'claude', ...clone(descriptor),
          receipt: entry ? entry.record : null})};
      }
      if (path === '/api/pane-activity') return {status: 200, body: '{}'};
      if (method !== 'GET') throw Error('Unexpected fixture mutation: ' + path);
      const response = await transport.fetch(path + url.search, {method: 'GET'});
      return {status: response.status, body: await response.text()};
    };

    const fx = {
      origin: location.origin,
      request: (bootId, href, init) => pageRequest(bootId, href, init),
      store: id => stores.get(id).map,
      storageFails: id => stores.get(id).fail,
      confirm: (bootId, message) => { const ctx = boots.get(bootId); ctx.asks.push(String(message)); return !!ctx.answer; },
      errors: bootId => boots.get(bootId).errors,
    };
    window.fx = fx;

    const MOCK = `(function(){
      const BOOT = "__BOOT__", STORE = "__STORE__";
      const fx = parent.fx, errors = fx.errors(BOOT);
      addEventListener('error', function(event){ errors.push(String(event.message || (event.target && event.target.src) || 'resource error')); });
      addEventListener('unhandledrejection', function(event){ errors.push('rejection: ' + String(event.reason && (event.reason.stack || event.reason.message) || event.reason)); });
      const store = fx.store(STORE);
      function guard(){ if (fx.storageFails(STORE)) throw new Error('fixture quota exceeded'); }
      Object.defineProperty(window, 'localStorage', {configurable: true, value: {
        get length(){ return store.size; },
        key: function(i){ const keys = Array.from(store.keys()); return i < keys.length ? keys[i] : null; },
        getItem: function(k){ return store.has(String(k)) ? store.get(String(k)) : null; },
        setItem: function(k, v){ guard(); store.set(String(k), String(v)); },
        removeItem: function(k){ guard(); store.delete(String(k)); },
        clear: function(){ store.clear(); }
      }});
      const session = new Map();
      Object.defineProperty(window, 'sessionStorage', {configurable: true, value: {
        get length(){ return session.size; },
        key: function(i){ const keys = Array.from(session.keys()); return i < keys.length ? keys[i] : null; },
        getItem: function(k){ return session.has(String(k)) ? session.get(String(k)) : null; },
        setItem: function(k, v){ session.set(String(k), String(v)); },
        removeItem: function(k){ session.delete(String(k)); },
        clear: function(){ session.clear(); }
      }});
      Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
        readText: function(){ return Promise.resolve(''); }, writeText: function(){ return Promise.resolve(); }
      }});
      const track = {readyState: 'live', muted: false, stop: function(){ this.readyState = 'ended'; }, addEventListener: function(){}};
      Object.defineProperty(navigator, 'mediaDevices', {configurable: true, value: {getUserMedia: function(){
        return Promise.resolve({getTracks: function(){ return [track]; }, getAudioTracks: function(){ return [track]; }});
      }}});
      function Context(){ this.state = 'running'; this.destination = {}; this.audioWorklet = {addModule: function(){ return Promise.resolve(); }}; }
      Context.prototype.resume = function(){ return Promise.resolve(); };
      Context.prototype.close = function(){ this.state = 'closed'; return Promise.resolve(); };
      Context.prototype.createMediaStreamSource = function(){ return {connect: function(){}, disconnect: function(){}}; };
      Context.prototype.createGain = function(){ return {gain: {value: 1}, connect: function(){}, disconnect: function(){}}; };
      function Worklet(){ const self = this;
        this.port = {postMessage: function(message){ if (message === 'flush') queueMicrotask(function(){ self.port.onmessage && self.port.onmessage({data: 'done'}); }); }, onmessage: null};
        window.__dictNode = this;
      }
      Worklet.prototype.connect = function(){}; Worklet.prototype.disconnect = function(){};
      window.AudioContext = Context; window.webkitAudioContext = Context; window.AudioWorkletNode = Worklet;
      window.confirm = function(message){ return fx.confirm(BOOT, String(message)); };
      window.fetch = async function(input, options){
        options = options || {};
        const url = new URL(String(input), fx.origin);
        const init = {method: String(options.method || 'GET').toUpperCase(),
          body: typeof options.body === 'string' ? options.body : null,
          audio: options.body && typeof options.body !== 'string' ? Number(options.body.byteLength || 0) : 0};
        const reply = await fx.request(BOOT, url.href, init);
        return new Response(reply.body, {status: reply.status, headers: {'Content-Type': 'application/json'}});
      };
    })();`;
    const mockScript = (bootId, storeId) => MOCK.replace('"__BOOT__"', JSON.stringify(bootId)).replace('"__STORE__"', JSON.stringify(storeId));
    const buildSrcdoc = (bootId, storeId) => '<!doctype html><html lang="en"><head>' +
      '<base href="' + staticBase.href + '">' + headHtml +
      styleLinks.map(style => '<style>' + style.text + '</style>').join('\n') + '</head>' +
      '<body' + bodyAttrs + '>' + bodyHtml +
      '<script>' + safe(mockScript(bootId, storeId)) + '</script>' +
      scriptSpecs.map(spec => '<script>' + safe(spec.text) + '</script>').join('\n') +
      '</body></html>';

    // ---- One complete page boot (a fresh boot on an existing store is the page's reload path).
    const spawn = async ({width, height, storeId}) => {
      if (frame) teardown();
      await applySize(width, height);
      ensureStore(storeId, SEED);
      const ctx = {bootId: ++bootSeq, storeId, asks: [], answer: true, dictationCount: 0, dictationTexts: [],
        dictations: [], dictationWaiters: [], structureWaiters: [], refineWaiters: [], sendWaiters: [], sendBodies: [],
        holdDictation: false, holdStructure: false, holdRefine: false, holdSends: 0, corruptNext: null,
        structureReply: null, refineReply: null, errors: []};
      boots.set(ctx.bootId, ctx); active = ctx;
      frame = document.createElement('iframe'); frame.id = 'phone'; frame.title = 'Actual phone page at the emulated device';
      document.body.append(frame);
      frame.srcdoc = buildSrcdoc(ctx.bootId, storeId);
      await new Promise(resolve => { frame.onload = resolve; });
      const w = frame.contentWindow, d = w.document;
      await until(() => w.opcComposer && d.getElementById('m-drafts') && !d.getElementById('m-drafts').hidden && d.querySelector('#m-drafts .dr-add'),
        () => 'the complete phone page and its composer mount · ' + JSON.stringify({errors: ctx.errors,
          status: d.getElementById('m-status')?.textContent || ''}), 2400);
      await until(() => d.querySelector('#m-managers button'),
        () => 'the Manager chip · ' + JSON.stringify({errors: ctx.errors, list: d.getElementById('m-list-status')?.textContent || ''}), 2400);
      const api = {frame, w, d, ctx, bootId: ctx.bootId, el: id => d.getElementById('m-' + id)};
      api.c = w.opcComposer.get();
      api.store = stores.get(storeId).map;
      return api;
    };
    const applySize = async (width, height) => {
      const token = ++sizeToken;
      window.deviceRequest = {width, height, mobile: true, token};
      await until(() => window.deviceApplied === token, 'device metrics ' + width + ' × ' + height);
      await until(() => window.innerWidth === width && window.innerHeight === height, 'device viewport ' + width + ' × ' + height, 800);
      await new Promise(resolve => requestAnimationFrame(() => resolve()));
      await new Promise(resolve => requestAnimationFrame(() => resolve()));
    };
    const frames = api => new Promise(resolve => api.w.requestAnimationFrame(() => resolve()));

    // ---- Visible and touch-reachable, not just present.
    const measure = (api, node, options = {}) => {
      const minW = options.minW ?? 24, minH = options.minH ?? 24;
      if (!node) return {exists: false, visible: false, reachable: false};
      const w = api.w, r = node.getBoundingClientRect(), style = w.getComputedStyle(node), vv = w.visualViewport;
      const left = vv?.offsetLeft || 0, top = vv?.offsetTop || 0,
        right = left + (vv?.width || w.innerWidth), bottom = top + (vv?.height || w.innerHeight);
      let visible = !node.hidden && style.display !== 'none' && style.visibility === 'visible' && Number(style.opacity) > 0 &&
        r.width >= minW && r.height >= minH && r.left >= left - 1 && r.top >= top - 1 && r.right <= right + 1 && r.bottom <= bottom + 1;
      const clipped = [];
      for (let parent = node.parentElement; parent; parent = parent.parentElement) {
        const ps = w.getComputedStyle(parent), rootStyle = w.getComputedStyle(w.document.documentElement);
        // CSS propagates an overflowing body's scrollport to the viewport when
        // the root's overflow is visible. Its zero-height layout box is not the
        // used clip for fixed descendants; keep testing the actual viewport.
        const viewportClip = parent === w.document.documentElement || parent === w.document.body &&
          rootStyle.overflowX === 'visible' && rootStyle.overflowY === 'visible';
        const box = viewportClip ? {left, top, right, bottom} : parent.getBoundingClientRect();
        if (ps.display === 'none' || ps.visibility === 'hidden' || parent.hidden) visible = false;
        const bounds = {tag: parent.tagName, id: parent.id, className: parent.className, top: box.top, bottom: box.bottom,
          left: box.left, right: box.right, overflowX: ps.overflowX, overflowY: ps.overflowY, viewportClip};
        if (/(hidden|clip|scroll|auto)/.test(ps.overflowY) && (r.top < box.top - 1 || r.bottom > box.bottom + 1)) clipped.push(bounds);
        if (/(hidden|clip|scroll|auto)/.test(ps.overflowX) && (r.left < box.left - 1 || r.right > box.right + 1)) clipped.push(bounds);
      }
      const hit = w.document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return {exists: true, visible: visible && !clipped.length, reachable: !!(hit && (hit === node || node.contains(hit))),
        width: Math.round(r.width), height: Math.round(r.height), x: Math.round(r.left), y: Math.round(r.top), clipped};
    };
    const control = (api, name, node, options) => {
      const result = measure(api, node, options); observations.push({name, ...result});
      check(name + ' is visible and touch-reachable', result.exists && result.visible && result.reachable, result);
      return result;
    };
    const tap = async (api, node) => {
      node.scrollIntoView({block: 'nearest', inline: 'nearest'}); await frames(api); await sleep(20);
      const r = node.getBoundingClientRect(), f = api.frame.getBoundingClientRect();
      window.tapped = false;
      window.tapAt = {x: Math.round(f.left + r.left + r.width / 2), y: Math.round(f.top + r.top + r.height / 2), kind: 'touch'};
      await until(() => window.tapped === true, 'the trusted tap on ' + (node.id || node.className || node.tagName));
      await frames(api); await frames(api);
    };
    const type = async (api, text) => {
      const box = api.el('draft'); box.focus(); box.value = text;
      box.dispatchEvent(new api.w.Event('input', {bubbles: true}));
      await frames(api);
      const id = api.c.state().shown.main;
      await until(() => api.c.state().pills[id]?.text === text, 'the typed words');
      return id;
    };
    const say = (api, samples = 16000) => {
      const node = api.w.__dictNode; if (!node) throw Error('the fake audio worklet node is missing.');
      const data = new api.w.Int16Array(samples);
      for (let i = 0; i < samples; i++) data[i] = (i % 7) - 3;
      node.port.onmessage({data});
    };
    const statusLine = api => (api.d.querySelector('#m-structure .m-structure-text')?.textContent || '').trim();
    const statusShown = api => { const node = api.d.getElementById('m-structure'); return !!node && !node.hidden && node.getClientRects().length > 0; };
    const chip = (api, id) => api.d.querySelector('#m-drafts .dr-chip[data-id="' + id + '"]');
    const cross = (api, id) => { const pick = chip(api, id); return pick ? pick.parentElement.querySelector(':scope > .dr-delete') : null; };
    const releaseDictation = (api, index = 0) => {
      const waiter = api.ctx.dictationWaiters.splice(index, 1)[0];
      if (!waiter) throw Error('no held dictation response is waiting at ' + index + '.');
      waiter();
    };
    const checkClaudeBody = (name, body) => {
      check(name + ' · the body is an actual Claude Send request',
        JSON.stringify(Object.keys(body).sort()) === '["backend","executionId","generation","messageUuid","original","schemaVersion","submitted","targetRef"]' &&
        body.schemaVersion === 1 && body.backend === 'claude' && body.targetRef === descriptor.targetRef &&
        body.executionId === 'cc-' + descriptor.uuid && body.generation === 1 && UUID.test(body.messageUuid) &&
        body.submitted === body.original.trim(), body);
    };
    const choose = async api => {
      const pick = api.d.querySelector('#m-managers button');
      control(api, 'the Manager chip', pick, {minW: 40, minH: 24});
      await tap(api, pick);
      await until(() => api.d.querySelector('#m-managers button[aria-pressed="true"]') && /Live/.test(api.el('state').textContent),
        'the selected live Manager');
    };
    const waitRestored = async api => {
      await until(() => api.d.querySelector('#m-managers button[aria-pressed="true"]') && /Live/.test(api.el('state').textContent),
        'the restored live Manager', 2400);
    };
    const sendReady = async api => { const send = api.el('send'); await until(() => !send.disabled, 'the Send button available', 2400); return send; };

    // ---- 1 · Record → pause → ＋ → resume into the fresh pill; nothing before the audio answer; each turn's Send.
    const coreFlow = async width => {
      const prefix = width + ' × 748';
      const api = await spawn({width, height: 748, storeId: 'core-' + width});
      api.ctx.holdDictation = true;
      await choose(api);
      check(prefix + ' · the complete actual phone page is the page under test', api.d.title === 'Managers' &&
        !!api.d.getElementById('m-page') && !!api.el('draft') && !!api.el('drafts') && !!api.el('mic') &&
        !!api.el('mic-pause') && !!api.el('send-cancel') && !!api.el('send'));
      const mic = api.el('mic');
      control(api, prefix + ' · Record', mic, {minW: 40, minH: 34});
      await tap(api, mic);
      await until(() => mic.dataset.state === 'recording', 'Recording', 2400);
      say(api);
      await tap(api, mic);
      await until(() => api.c.state().recorder.mode === 'paused', 'Pause', 2400);
      const first = api.c.state().shown.main;
      check(prefix + ' · Pause cuts the chunk but enters nothing before its audio answer is released',
        api.el('draft').value === '' && api.c.state().pills[first].text === '' &&
        api.c.state().pills[first].work.some(job => job.kind === 'chunk'), api.c.state().pills[first]);
      check(prefix + ' · the visible status line names the chunk still coming',
        statusShown(api) && /chunk 1/i.test(statusLine(api)), statusLine(api));
      await until(() => api.ctx.dictationWaiters.length === 1, 'the held chunk answer', 2400);
      releaseDictation(api, 0);
      api.ctx.holdDictation = false;
      await until(() => api.c.state().pills[first].text === 'Refined chunk 1 prose.', 'chunk 1 refined', 2400);
      check(prefix + ' · the released answer lands and is refined in the first pill',
        api.c.state().pills[first].text === 'Refined chunk 1 prose.' && api.el('draft').value === 'Refined chunk 1 prose.');
      const plus = api.d.querySelector('#m-drafts .dr-add');
      control(api, prefix + ' · ＋', plus, {minW: 24, minH: 24});
      await tap(api, plus);
      const second = api.c.state().shown.main;
      check(prefix + ' · ＋ opens a fresh empty pill', second !== first && api.c.state().pills[second]?.text === '' && api.el('draft').value === '');
      await tap(api, mic);
      await until(() => mic.dataset.state === 'recording', 'Resume', 2400);
      check(prefix + ' · ▶ resumes the same recorder into the fresh pill', api.c.state().shown.main === second);
      say(api);
      await tap(api, mic);
      await until(() => api.c.state().recorder.mode === 'paused', 'Pause after resume', 2400);
      await until(() => api.c.state().pills[second].text === 'Refined chunk 2 prose.', 'chunk 2 refined', 2400);
      check(prefix + ' · the resumed turn\'s words land in the fresh pill',
        api.c.state().pills[second].text === 'Refined chunk 2 prose.' && api.el('draft').value === 'Refined chunk 2 prose.');
      check(prefix + ' · the first pill keeps its own words', api.c.state().pills[first].text === 'Refined chunk 1 prose.');
      const finish = api.el('mic-pause');
      control(api, prefix + ' · 📤 Finish and send', finish, {minW: 40, minH: 34});
      await tap(api, finish);
      await until(() => api.ctx.sendBodies.length === 1, 'the fresh pill\'s Send', 3000);
      checkClaudeBody(prefix + ' · Send', api.ctx.sendBodies[0]);
      check(prefix + ' · 📤 sends only the fresh pill\'s words', api.ctx.sendBodies[0].submitted === 'Refined chunk 2 prose.');
      check(prefix + ' · the first pill stays unsent with its own words',
        !!api.c.state().pills[first] && api.c.state().pills[first].text === 'Refined chunk 1 prose.');
      await until(() => !api.c.state().pills[second], 'the sent pill clearing', 2400);
      check(prefix + ' · the acknowledged Send clears only its words',
        !api.c.state().pills[second] && !!api.c.state().pills[first]);
      check(prefix + ' · no page error in the record → pause → ＋ → resume flow', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();
    };

    // ---- 2 · ✕ on words asks once; cancel keeps, confirm deletes, Restore brings back; an empty pill asks nothing.
    const deleteFlow = async () => {
      const prefix = '375 × 748';
      const api = await spawn({width: 375, height: 748, storeId: 'delete'});
      await choose(api);
      const id = await type(api, 'Words that must not vanish.');
      const del = cross(api, id);
      control(api, prefix + ' · the pill\'s ✕', del, {minW: 18, minH: 18});
      api.ctx.answer = false;
      await tap(api, del);
      await until(() => api.ctx.asks.length >= 1, 'the delete question');
      check(prefix + ' · ✕ on words asks once, naming the words',
        api.ctx.asks.length === 1 && /Delete the yellow pill \(5 words\)\?/.test(api.ctx.asks[0]) &&
        /Words that must not vanish/.test(api.ctx.asks[0]), api.ctx.asks);
      check(prefix + ' · cancel keeps the pill and its words',
        api.c.state().pills[id]?.text === 'Words that must not vanish.' && api.el('draft').value === 'Words that must not vanish.');
      check(prefix + ' · one tap is one question', api.ctx.asks.length === 1);
      api.ctx.answer = true;
      await tap(api, del);
      await until(() => !api.c.state().order.main.includes(id), 'the confirmed delete', 2400);
      check(prefix + ' · OK removes it from the strip and keeps the one Restore slot',
        !chip(api, id) && api.c.state().bin === id && api.ctx.asks.length === 2);
      const restore = api.d.querySelector('.dr-restore');
      control(api, prefix + ' · Restore deleted draft', restore, {minW: 40, minH: 24});
      await tap(api, restore);
      await until(() => api.c.state().pills[id], 'Restore', 2400);
      check(prefix + ' · Restore brings the pill and its words back, asking nothing',
        api.c.state().pills[id].text === 'Words that must not vanish.' && api.el('draft').value === 'Words that must not vanish.' &&
        api.ctx.asks.length === 2);
      const plus = api.d.querySelector('#m-drafts .dr-add');
      await tap(api, plus);
      const empty = api.c.state().shown.main;
      check(prefix + ' · ＋ gives an empty pill', api.c.state().pills[empty].text === '');
      const asked = api.ctx.asks.length, emptyCross = cross(api, empty);
      control(api, prefix + ' · the empty pill\'s ✕', emptyCross, {minW: 18, minH: 18});
      await tap(api, emptyCross);
      await until(() => !api.c.state().order.main.includes(empty), 'the empty pill delete');
      check(prefix + ' · an empty pill\'s ✕ does not ask', api.ctx.asks.length === asked && !chip(api, empty));
      check(prefix + ' · no page error in the delete flow', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();
    };

    // ---- 3 · A waiting Send's line clears on Cancel send while the last held chunk still lands; a later Send goes once.
    const cancelWaiting = async () => {
      const prefix = '428 × 748';
      const api = await spawn({width: 428, height: 748, storeId: 'cancel-waiting'});
      api.ctx.holdDictation = true;
      await choose(api);
      const mic = api.el('mic');
      await tap(api, mic);
      await until(() => mic.dataset.state === 'recording', 'Recording', 2400);
      say(api);
      await tap(api, mic);
      await until(() => api.c.state().recorder.mode === 'paused', 'Pause', 2400);
      const id = api.c.state().shown.main;
      const finish = api.el('mic-pause');
      control(api, prefix + ' · 📤 Finish and send', finish, {minW: 40, minH: 34});
      await tap(api, finish);
      await until(() => api.c.state().pills[id]?.phase === 'waiting', 'the waiting Send', 2400);
      const cancel = api.el('send-cancel');
      control(api, prefix + ' · ✕ Cancel send', cancel, {minW: 24, minH: 24});
      check(prefix + ' · the waiting Send line is visible on the composer',
        statusShown(api) && /Sends once the last chunk is in and refined|Waiting to send/i.test(statusLine(api)), statusLine(api));
      check(prefix + ' · the Send is recorded as waiting, nothing posted yet',
        api.ctx.sendBodies.length === 0 && /Waiting to send/i.test(api.c.status(id)));
      await tap(api, cancel);
      await until(() => api.c.state().pills[id].phase === 'writing' && !api.c.state().pills[id].work.some(job => job.kind === 'send'),
        'Cancel send', 2400);
      check(prefix + ' · Cancel send removes the Send and its stale line',
        !/Sends once the last chunk is in and refined|Waiting to send/i.test(statusLine(api)), statusLine(api));
      check(prefix + ' · the cancel control hides with its wait', cancel.hidden && api.ctx.sendBodies.length === 0);
      await until(() => api.ctx.dictationWaiters.length === 1, 'the held chunk answer', 2400);
      releaseDictation(api, 0);
      api.ctx.holdDictation = false;
      await until(() => api.c.state().pills[id].text === 'Refined chunk 1 prose.', 'the last chunk after Cancel', 3600);
      await until(() => api.c.state().pills[id].work.length === 0, 'the remaining structure pass', 3600);
      check(prefix + ' · the last chunk still lands after Cancel send',
        api.c.state().pills[id].text === 'Refined chunk 1 prose.' && api.ctx.sendBodies.length === 0);
      const landed = chip(api, id);
      control(api, prefix + ' · the landed pill', landed, {minW: 20, minH: 20});
      await tap(api, landed);
      await until(() => api.c.state().shown.main === id, 'show the landed pill');
      check(prefix + ' · its landed words are visible in the box', api.el('draft').value === 'Refined chunk 1 prose.');
      const send = await sendReady(api);
      control(api, prefix + ' · Send', send, {minW: 40, minH: 30});
      await tap(api, send);
      await until(() => api.ctx.sendBodies.length === 1, 'the later explicit Send', 3600);
      checkClaudeBody(prefix + ' · the later explicit Send', api.ctx.sendBodies[0]);
      check(prefix + ' · the cancelled Send sent nothing; the explicit tap sends once',
        api.ctx.sendBodies.length === 1 && api.ctx.sendBodies[0].submitted === 'Refined chunk 1 prose.');
      check(prefix + ' · no page error in the Cancel send flow', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();
    };

    // ---- 4 · Two recorded turns finish independently; the second records and refines while the first Send is unresolved.
    const twoTurns = async () => {
      const prefix = '375 × 748';
      const api = await spawn({width: 375, height: 748, storeId: 'two-turns'});
      api.ctx.holdDictation = true;
      await choose(api);
      const mic = api.el('mic');
      await tap(api, mic);
      await until(() => api.el('mic').dataset.state === 'recording', 'turn 1 recording', 2400);
      say(api);
      await tap(api, mic);
      await until(() => api.c.state().recorder.mode === 'paused', 'turn 1 paused', 2400);
      const first = api.c.state().shown.main;
      await until(() => api.ctx.dictationWaiters.length === 1, 'turn 1 audio request');
      api.ctx.holdDictation = false; releaseDictation(api, 0);
      await until(() => api.c.state().pills[first].text === 'Refined chunk 1 prose.', 'turn 1 words', 2400);
      api.ctx.holdSends = 1;
      await tap(api, api.el('mic-pause'));
      await until(() => api.c.state().pills[first].phase === 'sending' && api.ctx.sendBodies.length === 1, 'turn 1 sending', 3000);
      checkClaudeBody(prefix + ' · turn 1', api.ctx.sendBodies[0]);
      check(prefix + ' · turn 1 finishes and sends on its own', api.ctx.sendBodies[0].submitted === 'Refined chunk 1 prose.');
      const fresh = api.c.state().shown.main;
      check(prefix + ' · after a Send the box offers a fresh pill', fresh !== first && api.c.state().pills[fresh]?.text === '');
      await tap(api, mic);
      await until(() => api.el('mic').dataset.state === 'recording', 'turn 2 recording while turn 1 sends', 2400);
      check(prefix + ' · a second recording starts while the first Send is still on its way',
        api.c.state().pills[first].phase === 'sending');
      say(api);
      await tap(api, mic);
      await until(() => api.c.state().recorder.mode === 'paused', 'turn 2 paused', 2400);
      const second = api.c.state().shown.main;
      await until(() => api.c.state().pills[second].text === 'Refined chunk 2 prose.', 'turn 2 words', 2400);
      check(prefix + ' · turn 2\'s words land in their own pill, independently of turn 1',
        second !== first && api.c.state().pills[second].text === 'Refined chunk 2 prose.');
      check(prefix + ' · turn 1 keeps its own words while turn 2 is written',
        api.c.state().pills[first].text === 'Refined chunk 1 prose.');
      await tap(api, api.el('mic-pause'));
      await until(() => api.c.state().pills[second].phase === 'waiting', 'turn 2 waiting', 2400);
      check(prefix + ' · turn 2\'s Send waits behind turn 1',
        api.ctx.sendBodies.length === 1 && /another pill is on its way/.test(api.c.status(second)));
      api.ctx.sendWaiters.shift()?.();
      await until(() => api.ctx.sendBodies.length === 2, 'turn 2 posted', 3600);
      await until(() => !api.c.state().pills[first] && !api.c.state().pills[second], 'both turns delivered', 3600);
      checkClaudeBody(prefix + ' · turn 2', api.ctx.sendBodies[1]);
      const ids = api.ctx.sendBodies.map(body => body.messageUuid);
      check(prefix + ' · both turns finish independently, each with its own id and words',
        api.ctx.sendBodies[0].submitted === 'Refined chunk 1 prose.' && api.ctx.sendBodies[1].submitted === 'Refined chunk 2 prose.' &&
        ids[0] !== ids[1] && ledger.get(ids[0]).deliveries === 1 && ledger.get(ids[1]).deliveries === 1);
      check(prefix + ' · no page error in two independent turns', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();
    };

    // ---- 5 · A typed second Send waits behind the first, one at a time, with its own captured pill and id.
    const typedSecondSend = async () => {
      const prefix = '428 × 748';
      const api = await spawn({width: 428, height: 748, storeId: 'second-send'});
      await choose(api);
      const first = await type(api, 'First message.');
      await tap(api, api.d.querySelector('#m-drafts .dr-add'));
      const second = await type(api, 'Second message.');
      check(prefix + ' · two typed pills hold their own words',
        api.c.state().pills[first].text === 'First message.' && api.c.state().pills[second].text === 'Second message.');
      const firstChip = chip(api, first);
      control(api, prefix + ' · the first pill', firstChip, {minW: 20, minH: 20});
      await tap(api, firstChip);
      await until(() => api.c.state().shown.main === first, 'show the first pill');
      api.ctx.holdSends = 1;
      const send = await sendReady(api);
      control(api, prefix + ' · Send', send, {minW: 40, minH: 30});
      await tap(api, send);
      await until(() => api.c.state().pills[first].phase === 'sending' && api.ctx.sendBodies.length === 1, 'the first Send', 3000);
      checkClaudeBody(prefix + ' · the first Send', api.ctx.sendBodies[0]);
      const secondChip = chip(api, second);
      await tap(api, secondChip);
      await until(() => api.c.state().shown.main === second, 'show the second pill');
      await sendReady(api);
      await tap(api, send);
      await until(() => api.c.state().pills[second].phase === 'waiting', 'the second Send waiting', 2400);
      check(prefix + ' · the second Send stays queued behind the first',
        api.ctx.sendBodies.length === 1 && /another pill is on its way/.test(api.c.status(second)));
      check(prefix + ' · the second pill keeps its words while it waits',
        api.c.state().pills[second].text === 'Second message.');
      api.ctx.sendWaiters.shift()?.();
      await until(() => api.ctx.sendBodies.length === 2, 'the second Send posted', 3600);
      await until(() => !api.c.state().pills[first] && !api.c.state().pills[second], 'both Sends cleared', 3600);
      check(prefix + ' · each Send carries its own pill and id',
        api.ctx.sendBodies[0].submitted === 'First message.' && api.ctx.sendBodies[1].submitted === 'Second message.' &&
        api.ctx.sendBodies[0].messageUuid !== api.ctx.sendBodies[1].messageUuid);
      check(prefix + ' · no page error in the held second Send', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();
    };

    // ---- 6 · A changed receipt field is refused by the real exact matcher; the retained id's exact receipt then clears.
    const exactAck = async () => {
      const prefix = '375 × 748';
      const api = await spawn({width: 375, height: 748, storeId: 'exact-ack'});
      await choose(api);
      const id = await type(api, 'Exact words.');
      api.ctx.corruptNext = {submitted: 'tampered words'};
      const send = await sendReady(api);
      control(api, prefix + ' · Send', send, {minW: 40, minH: 30});
      await tap(api, send);
      await until(() => api.c.state().pills[id].phase === 'failed', 'the mismatched receipt', 3600);
      check(prefix + ' · a changed receipt field is refused; words and the retained id stay',
        api.c.state().pills[id].text === 'Exact words.' && api.c.state().pills[id].phase === 'failed' &&
        /Exact receipt mismatch/.test(api.c.status(id)) && typeof api.c.state().pills[id].sendId === 'string', api.c.status(id));
      const first = api.ctx.sendBodies[0], failedChip = chip(api, id);
      check(prefix + ' · the visible pill marks the failure',
        failedChip?.querySelector('.dr-mark')?.textContent === '!' && /Exact receipt mismatch/.test(failedChip.title),
        failedChip?.title);
      await tap(api, failedChip);
      await until(() => api.c.state().shown.main === id, 'show the failed pill');
      await sendReady(api);
      await tap(api, send);
      await until(() => !api.c.state().pills[id], 'the exact retry acknowledged', 3600);
      const entry = ledger.get(first.messageUuid);
      check(prefix + ' · the retry posts the same messageUuid again',
        entry.posts === 2 && entry.bodies[1].messageUuid === first.messageUuid);
      check(prefix + ' · the saved exact receipt acknowledges; one semantic delivery stands',
        entry.deliveries === 1 &&
        JSON.stringify(claudeFields(entry.bodies[0])) === JSON.stringify(claudeFields(entry.bodies[1])));
      check(prefix + ' · no page error in the exact-ACK probe', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();
    };

    // ---- 7 · Reload while Sending: a fresh complete page boot reads the stored sending snapshot as Failed/may-have-arrived;
    //          the next explicit Send reuses its retained id and the stand-in ledger admits one semantic delivery.
    const reloadWhileSending = async () => {
      const prefix = '428 × 748', storeId = 'reload-sending';
      const api = await spawn({width: 428, height: 748, storeId});
      await choose(api);
      const id = await type(api, 'Reload words.');
      await until(() => api.store.get(KEY), 'the first snapshot');
      api.ctx.holdSends = 1;
      const send = await sendReady(api);
      control(api, prefix + ' · Send', send, {minW: 40, minH: 30});
      await tap(api, send);
      await until(() => api.c.state().pills[id].phase === 'sending' && api.ctx.sendBodies.length === 1, 'the Send on its way', 3000);
      checkClaudeBody(prefix + ' · the sending attempt', api.ctx.sendBodies[0]);
      const stored = JSON.parse(api.store.get(KEY)), saved = stored.snapshot.pills.find(pill => pill.id === id);
      check(prefix + ' · the snapshot written before the adapter call carries the words and the retained id',
        saved?.text === 'Reload words.' && UUID.test(saved?.sendId || ''), saved);
      const firstId = saved.sendId;
      teardown();
      const next = await spawn({width: 428, height: 748, storeId});
      await waitRestored(next);
      const restored = next.c.state().pills[id];
      check(prefix + ' · reload while Sending restores the words as Failed',
        !!restored && restored.text === 'Reload words.' && restored.phase === 'failed', restored);
      check(prefix + ' · it says the message may have arrived and keeps the same id',
        restored.sendId === firstId && /may have arrived/i.test(next.c.status(id)), next.c.status(id));
      const failed = chip(next, id);
      control(next, prefix + ' · the restored Failed pill', failed, {minW: 20, minH: 20});
      await tap(next, failed);
      await until(() => next.c.state().shown.main === id, 'show the restored Failed pill');
      check(prefix + ' · the restored line says may have arrived', /may have arrived/i.test(statusLine(next)), statusLine(next));
      check(prefix + ' · the restored box is editable and Send is available',
        !next.el('draft').readOnly && !next.el('send').disabled);
      const retry = await sendReady(next);
      control(next, prefix + ' · the restored Send', retry, {minW: 40, minH: 30});
      await tap(next, retry);
      await until(() => !next.c.state().pills[id], 'the retained-id retry', 3600);
      const entry = ledger.get(firstId);
      check(prefix + ' · the next explicit Send reuses the retained messageUuid',
        entry.posts === 2 && entry.bodies[1].messageUuid === firstId);
      check(prefix + ' · exactly one semantic delivery for that id · fixture-native receipt ledger stand-in, not a live provider',
        entry.deliveries === 1);
      check(prefix + ' · both posts carry the same actual Claude request fields',
        JSON.stringify(claudeFields(entry.bodies[0])) === JSON.stringify(claudeFields(entry.bodies[1])));
      check(prefix + ' · no page error after the reload', next.ctx.errors.length === 0, next.ctx.errors);
      teardown();
    };

    // ---- 8 · The accepted storage-failure/reload limitation: durable words without an id, all later writes fail through an
    //          acknowledged Send, reload restores the old snapshot, and a later user Send mints a new id that can duplicate.
    const storageFailureDuplicate = async () => {
      const prefix = '375 × 748', storeId = 'storage-gap';
      const api = await spawn({width: 375, height: 748, storeId});
      await choose(api);
      const id = await type(api, 'Durable words without an id.');
      await until(() => {
        try { return JSON.parse(api.store.get(KEY)).snapshot.pills.some(pill => pill.id === id && pill.text === 'Durable words without an id.'); }
        catch (_) { return false; }
      }, 'the durable snapshot with the words');
      const durable = api.store.get(KEY), saved = JSON.parse(durable).snapshot.pills.find(pill => pill.id === id);
      check(prefix + ' · the words are durable with no Send id yet',
        saved?.text === 'Durable words without an id.' && saved.sendId === null, saved);
      stores.get(storeId).fail = true;
      const send = await sendReady(api);
      control(api, prefix + ' · Send', send, {minW: 40, minH: 30});
      await tap(api, send);
      await until(() => api.ctx.sendBodies.length === 1, 'the acknowledged Send', 3600);
      await until(() => !api.c.state().pills[id], 'the words cleared after the ACK', 3600);
      checkClaudeBody(prefix + ' · the Send under the failed store', api.ctx.sendBodies[0]);
      check(prefix + ' · Send is not gated by the failing store', !api.c.state().pills[id]);
      check(prefix + ' · every later write fails through the acknowledged delivery', api.store.get(KEY) === durable);
      check(prefix + ' · the failed save is shown, not silent',
        /could not be saved for reload/.test(api.el('status').textContent), api.el('status').textContent);
      const firstId = api.ctx.sendBodies[0].messageUuid;
      await sleep(60);
      teardown();
      // Storage still fails after the full page reboot. Its old token is not a live
      // second-tab claim and must not prevent typing or this later explicit Send.
      const next = await spawn({width: 375, height: 748, storeId});
      await waitRestored(next);
      const restored = next.c.state().pills[id];
      check(prefix + ' · reload restores the old snapshot: the words, without an id',
        next.el('draft').value === 'Durable words without an id.' && restored?.text === 'Durable words without an id.' &&
        restored.sendId === null, restored);
      const reseeded = JSON.parse(next.store.get(KEY)).snapshot.pills.find(pill => pill.id === id);
      check(prefix + ' · the restored snapshot is still the pre-Send one, without an id',
        reseeded?.text === 'Durable words without an id.' && reseeded.sendId === null, reseeded);
      const retry = await sendReady(next);
      control(next, prefix + ' · the later Send', retry, {minW: 40, minH: 30});
      await tap(next, retry);
      await until(() => next.ctx.sendBodies.length === 1, 'the duplicate Send', 3600);
      checkClaudeBody(prefix + ' · the later Send', next.ctx.sendBodies[0]);
      const secondId = next.ctx.sendBodies[0].messageUuid;
      check(prefix + ' · ACCEPTED STORAGE/RELOAD GAP · a later Send mints a new id and can duplicate this message',
        secondId !== firstId && ledger.get(firstId).deliveries === 1 && ledger.get(secondId).deliveries === 1 &&
        next.ctx.sendBodies[0].submitted === 'Durable words without an id.', {firstId, secondId});
      check(prefix + ' · no persistence gate or alternate words store',
        [...next.store.keys()].every(key => key !== 'pane_m_v1:drafts' && !key.startsWith('pane_m_v1:send:') && !/mirror/i.test(key)),
        [...next.store.keys()]);
      check(prefix + ' · no page error in the storage-failure case', next.ctx.errors.length === 0, next.ctx.errors);
      teardown();
    };

    // ---- 9 · An explicit manual Structure pass, then Send waits for the structure answer before its one captured Send.
    const manualStructure = async () => {
      const prefix = '428 × 748';
      const api = await spawn({width: 428, height: 748, storeId: 'manual-structure'});
      await choose(api);
      const id = await type(api, 'Manual words for structure.');
      api.ctx.holdStructure = true;
      const menu = api.el('refine-menu');
      control(api, prefix + ' · Refine…', menu, {minW: 40, minH: 30});
      await tap(api, menu);
      await until(() => !api.el('refine-choices').hidden, 'the Refine choices', 2400);
      const structureSend = api.el('structure-send');
      control(api, prefix + ' · Structure pass, then Send', structureSend, {minW: 40, minH: 30});
      await tap(api, structureSend);
      await until(() => api.ctx.structureWaiters.length === 1, 'the structure request', 3600);
      check(prefix + ' · Structure pass, then Send waits for the structure answer',
        api.c.state().pills[id].phase === 'waiting' &&
        api.c.state().pills[id].work.some(job => job.kind === 'structure' && job.stage === 'running') &&
        api.ctx.sendBodies.length === 0);
      check(prefix + ' · the wait names the structure pass', /structure/i.test(api.c.status(id)), api.c.status(id));
      api.ctx.structureReply = [{op: 'format', find: 'Manual words for structure.', replace: '**Manual words for structure.**'}];
      api.ctx.holdStructure = false;
      api.ctx.structureWaiters.shift()?.();
      await until(() => api.ctx.sendBodies.length === 1, 'the Send after the structure', 3600);
      const body = api.ctx.sendBodies[0];
      checkClaudeBody(prefix + ' · the structured Send', body);
      check(prefix + ' · the Send carries the structured words, not the pre-pass text',
        body.submitted === '**Manual words for structure.**', body.submitted);
      check(prefix + ' · exactly one delivery', ledger.get(body.messageUuid).deliveries === 1);
      await until(() => !api.c.state().pills[id], 'the structured Send cleared', 3600);
      check(prefix + ' · no page error in the manual structure wait', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();
    };

    try {
      await coreFlow(428);
      await coreFlow(375);
      await deleteFlow();
      await cancelWaiting();
      await twoTurns();
      await typedSecondSend();
      await exactAck();
      await reloadWhileSending();
      await storageFailureDuplicate();
      await manualStructure();
    } finally {
      teardown();
    }

    check('only the declared inert routes were used (no live provider, host or process)',
      requests.every(row => row.external || row.method === 'GET' || row.path === '/api/dictation' || row.path === '/api/claude/send'),
      requests.filter(row => !(row.external || row.method === 'GET' || row.path === '/api/dictation' || row.path === '/api/claude/send')));
    check('no page script threw an uncaught error', errors.length === 0, errors);
    deliveries = [...ledger.values()].map(entry => ({id: entry.record.message_uuid, deliveries: entry.deliveries,
      posts: entry.posts, words: entry.record.submitted}));
  } catch (error) {
    checks.push({name: 'FIXTURE · ' + (error.stack || String(error)), passed: false});
  }

  const failed = checks.filter(entry => !entry.passed).length;
  const results = document.getElementById('results');
  results.textContent = JSON.stringify({checks, passed: checks.length - failed, failed, observations, errors, requests, passes,
    deliveries, scripts: discovered.scripts, styles: discovered.styles,
    evidence: 'Complete actual m.html in a same-origin frame at CDP device metrics with trusted touches; inert dictation, ' +
      'provider and transport; a fixture-native Claude receipt ledger stands in for the durable native receipt store. ' +
      'Not a live provider, native host, process or physical-device proof.'}, null, 2);
  document.body.dataset.testPassed = String(checks.length > 0 && failed === 0);
})();
