/* U29 uses the actual phone assets and the existing C13 wire/clock/data harness.
 * This file supplies hosts and observations, never a conversation model or reader. */
(function (root, build) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = build(root, true);
  else root.U29Phone = Object.freeze(build(root, false));
})(globalThis, function (root, node) {
  'use strict';
  const copy = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const H = node ? require('./conversation-harness.cjs') : root.ConversationHarness;

  async function createNodePhone({server, limits = {}} = {}) {
    const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
    const {webcrypto} = require('node:crypto');
    const {makeDocument, Storage, phoneServer} = require('./u23-phone-fixture.cjs');
    server ||= phoneServer();
    const document = makeDocument(), storage = new Storage(), clock = H.makeClock();
    const enrich = element => {
      if (!Object.hasOwn(element, 'childElementCount')) Object.defineProperty(element, 'childElementCount', {
        get: () => element.children.filter(child => child.tagName !== '#TEXT').length,
      });
      if (!element.after) element.after = (...nodes) => {
        const parent = element.parentNode, next = element.nextSibling;
        if (parent) for (const node of nodes) parent.insertBefore(
          typeof node === 'string' ? document.createTextNode(node) : node, next);
      };
      return element;
    };
    const getElement = document.getElementById.bind(document), createElement = document.createElement.bind(document);
    document.getElementById = id => enrich(getElement(id));
    document.createElement = tag => enrich(createElement(tag));
    const timers = new Map(), scheduleTimeout = clock.setTimeout, cancelTimeout = clock.clearTimeout;
    clock.setTimeout = (fn, ms, ...args) => {
      const id = scheduleTimeout(fn, ms, ...args);
      timers.set(id, {fn: () => fn(...args), ms});
      return id;
    };
    clock.clearTimeout = id => { timers.delete(id); cancelTimeout(id); };
    for (const id of ['m-thinking-mode', 'm-thinking-height']) {
      const label = document.createElement('span');
      label.className = 'm-menu-label';
      document.getElementById(id).append(label, document.createElement('small'));
    }
    const events = new Map(), errors = [];
    const context = {
      console, URL, URLSearchParams, TextEncoder, TextDecoder, AbortController, DOMException,
      Response, Event, crypto: webcrypto, document, localStorage: storage, sessionStorage: new Storage(),
      innerWidth: 390, innerHeight: 844, scrollY: 0, scrollTo() {}, visualViewport: null,
      performance: clock.performance, Date: clock.Date,
      setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
      setInterval: clock.setInterval, clearInterval: clock.clearInterval,
      requestAnimationFrame: clock.requestAnimationFrame, cancelAnimationFrame: clock.cancelAnimationFrame,
      setImmediate, queueMicrotask,
      navigator: {clipboard: {writeText: async () => {}, readText: async () => ''}, sendBeacon: null},
      location: {protocol: 'http:', href: 'http://pane.test/m', origin: 'http://pane.test', search: ''},
      matchMedia: () => ({matches: false, addEventListener() {}, addListener() {}}),
      getComputedStyle: () => ({lineHeight: '22px', fontSize: '16px', getPropertyValue: () => ''}),
      addEventListener(type, listener) { events.set(type, [...(events.get(type) || []), listener]); },
      removeEventListener() {}, dispatchEvent() {},
      MutationObserver: class { observe() {} disconnect() {} },
      ResizeObserver: class { observe() {} disconnect() {} },
      fetch: (url, options) => server.handle(url, options),
    };
    let api;
    document.currentScript = {conversationDependencies: {
      reader: {fetch: context.fetch}, clock, limits, observe: value => { api = value; },
    }};
    vm.createContext(context);
    vm.runInContext('globalThis.window = globalThis;', context);
    for (const name of [
      'conversation-reader.js', 'conversation.js', 'refine-defaults.js', 'refine-settings.js',
      'refine-core.js', 'context-service.js', 'opencode-manager.js', 'manager-order.js',
      'message-markdown.js', 'conversation-selection.js',
      'structure-pass.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js',
      'phone-composer.js', 'composer-delivery.js',
    ]) vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', name), 'utf8'), context, {filename: name});
    // The automatic start remains in the exact production bytes.
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/m.js'), 'utf8'), context, {filename: 'm.js'});
    const settle = async () => {
      for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve));
    };
    await settle();
    return {api, context, document, storage, server, clock, timers, errors, settle,
      el: id => document.getElementById('m-' + id),
      dispose() {
        api.state.chat?.model?.close();
        api.state.viewing?.chat?.model?.close();
      }};
  }

  function fixture({source = 'host-stored', rows = 1290, prose = false, manager = false, seed = 'u29-acceptance-v1'} = {}) {
    const value = H.makeScaleFixture({source, rows, seed});
    for (const event of value.events) event.rowId = event.uuid;
    if (prose) for (const event of value.events) {
      Object.assign(event, {kind: event.seq % 10 === 0 ? 'user' : 'assistant', isMeta: false,
        text: 'ROW ' + event.seq + ' keeps these exact conversation words. '.repeat(3),
        calls: [], thinking: []});
      delete event.receipt;
      delete event.turnEnd;
      event.textBytes = H.bytes(event.text);
    }
    if (manager && source === 'opencode') Object.assign(value.descriptor, {
      kind: 'manager', manager: true, role: 'Manager', displayRole: 'manager',
      title: 'Manager-Session-901', sessionId: value.descriptor.sessionRef,
    });
    // An independent input oracle: the mixed fixture declares slots 8/9 to be
    // invisible boundaries; the prose-only fixture explicitly replaces every slot.
    value.visibleIds = value.events.filter(event => prose || event.seq % 10 < 8).map(event => event.uuid);
    value.accountedBytes = value.events.reduce((sum, event) => sum + 2 * H.bytes(event), 0);
    return value;
  }

  function environment(fixtures = [fixture()]) {
    const clock = H.makeClock(), routes = new Map(), pageFacts = new Map();
    for (const value of fixtures) if (value.source === 'host-stored') pageFacts.set(value.source, {rowSource: 'host'});
    const wire = H.makeReader({fixtures, clock, origin: location.origin});
    const actors = [], evidence = {fixtures: fixtures.map(value => ({source: value.source,
      rows: value.events.length, bytes: value.accountedBytes})), observations: [], errors: []};
    return {clock, wire, routes, pageFacts, actors, evidence,
      data: source => wire.datasets.get(source),
      async dispose() { for (const actor of actors) actor.dispose(); }};
  }

  const assets = new Map();
  async function asset(name) {
    name = name.replace(/^\//, '');
    if (!assets.has(name)) assets.set(name, (async () => {
      const base = new URL('../static/', location.href);
      const shared = new URL('../../chrome-extension/codenomad-session-watcher/', base);
      const url = new URL(name, ['tool-record-text.js', 'tool-preview-core.js'].includes(name) ? shared : base);
      const response = await fetch(url);
      if (!response.ok) throw Error('U29 fixture asset is unavailable: ' + name);
      return response.text();
    })());
    return assets.get(name);
  }

  const nodeIds = new WeakMap();
  let nextNode = 0;
  const nodeId = value => {
    if (!value) return null;
    if (!nodeIds.has(value)) nodeIds.set(value, ++nextNode);
    return nodeIds.get(value);
  };

  async function mount(env, {id = 'phone', limits = {}, geometry = false, storage = H.makeStorage()} = {}) {
    const frame = document.createElement('iframe');
    frame.className = 'u29-phone';
    frame.title = 'Actual U29 phone fixture ' + id;
    document.body.append(frame);
    const markup = new DOMParser().parseFromString(await asset('m.html'), 'text/html');
    const scripts = [...markup.querySelectorAll('script')].map(element => ({src: element.getAttribute('src'), text: element.textContent}));
    for (const element of markup.querySelectorAll('script')) element.remove();
    for (const element of [...markup.querySelectorAll('link')]) {
      if (element.rel === 'stylesheet') {
        const style = markup.createElement('style');
        style.textContent = await asset(element.getAttribute('href'));
        element.replaceWith(style);
      } else element.remove();
    }
    const style = markup.createElement('style');
    style.textContent = '*, *::before, *::after { overflow-anchor: none !important; }';
    markup.head.append(style);
    const base = markup.createElement('base');
    base.href = new URL('../static/', location.href).href;
    markup.head.prepend(base);
    const ready = new Promise(resolve => frame.addEventListener('load', resolve, {once: true}));
    frame.srcdoc = '<!doctype html>' + markup.documentElement.outerHTML;
    await ready;
    const w = frame.contentWindow, d = w.document, transport = env.wire.actor('phone', id);
    let viewport = null;
    if (geometry) {
      const rect = w.Element.prototype.getBoundingClientRect;
      viewport = new w.EventTarget();
      Object.assign(viewport, {height: w.innerHeight, width: w.innerWidth, offsetTop: 0, offsetLeft: 0, scale: 1});
      const layoutY = () => d.scrollingElement?.scrollTop || 0;
      Object.defineProperty(viewport, 'pageTop', {get: () => layoutY() + viewport.offsetTop});
      w.Element.prototype.getBoundingClientRect = function () {
        const value = rect.call(this);
        return new w.DOMRect(value.x, value.y - viewport.offsetTop, value.width, value.height);
      };
      for (const key of ['scrollY', 'pageYOffset']) Object.defineProperty(w, key, {configurable: true, get: () => viewport.pageTop});
      Object.defineProperty(w, 'visualViewport', {configurable: true, value: viewport});
    }
    const clock = geometry ? {
      Date: w.Date, performance: w.performance, now: () => w.Date.now(),
      setTimeout: w.setTimeout.bind(w), clearTimeout: w.clearTimeout.bind(w),
      setInterval: w.setInterval.bind(w), clearInterval: w.clearInterval.bind(w),
      requestAnimationFrame: w.requestAnimationFrame.bind(w), cancelAnimationFrame: w.cancelAnimationFrame.bind(w),
    } : {...env.clock, requestAnimationFrame: w.requestAnimationFrame.bind(w),
      cancelAnimationFrame: w.cancelAnimationFrame.bind(w)};
    let api, source, disposed = false, emptyFrames = 0;
    const errors = [], mutations = [], patches = [], removals = [];
    const domObserver = new w.MutationObserver(records => {
      for (const record of records) if (record.target === d.getElementById('m-messages')) {
        for (const removed of record.removedNodes) if (removed.nodeType === 1)
          removals.push({nodeId: nodeId(removed), at: clock.performance.now()});
      }
      if (api && source && !d.getElementById('m-messages').childElementCount) mutations.push({type: 'empty', at: clock.performance.now()});
    });
    domObserver.observe(d.getElementById('m-messages'), {childList: true});
    w.addEventListener('error', event => errors.push(String(event.message || 'resource error')));
    w.addEventListener('unhandledrejection', event => errors.push(String(event.reason?.stack || event.reason)));
    const local = storage.connect('u29:' + id, change => {
      const event = new w.Event('storage');
      for (const [key, value] of Object.entries({...change, storageArea: local, url: location.href}))
        Object.defineProperty(event, key, {value});
      w.dispatchEvent(event);
    });
    Object.defineProperty(w, 'localStorage', {configurable: true, value: local});
    Object.defineProperty(w, 'sessionStorage', {configurable: true, value: H.makeStorage()});
    Object.defineProperty(w.navigator, 'clipboard', {configurable: true, value: {
      writeText: async text => mutations.push({type: 'copy', text}), readText: async () => '',
    }});
    const inertFetch = async (input, options = {}) => {
      const provider = String(input) === 'https://openrouter.ai/api/v1/chat/completions';
      const url = new URL(provider ? '/__fixture__/refine' : String(input), location.href);
      const route = env.routes.get(url.pathname), reply = route?.(Object.fromEntries(url.searchParams), options, id);
      if (reply) env.wire.plan({path: url.pathname, tab: id, reply: reply.data ?? reply,
        status: Number.isInteger(reply.status) ? reply.status : 200});
      const facts = copy(env.pageFacts.get(source?.source)), requestAt = env.wire.requests.length;
      const response = await transport.fetch(provider ? '/__fixture__/refine' : input, options);
      if (!facts || !url.pathname.endsWith('/events') || !response.ok) return response;
      const body = {...await response.json(), ...facts};
      // Keep C13's own request-time record when adding a declared envelope fact.
      env.wire.requests[requestAt].reply = copy(body);
      return new w.Response(JSON.stringify(body), {status: response.status});
    };
    w.fetch = inertFetch;
    // Startup records the lazy Programs request without opening another document.
    for (const name of ['m-programs-frame', 'm-running-source']) {
      const element = d.getElementById(name);
      if (element) {
        let requested = '';
        Object.defineProperty(element, 'src', {configurable: true, get: () => requested,
          set: value => { requested = String(value); }});
      }
    }
    const loaded = new Set();
    for (const spec of scripts) {
      if (/(?:^|\/)m\.js$/.test(spec.src || '') && !loaded.has('conversation.js')) {
        const model = d.createElement('script');
        model.textContent = await asset('conversation.js');
        d.body.append(model);
        loaded.add('conversation.js');
      }
      const script = d.createElement('script');
      script.textContent = spec.src ? await asset(spec.src) : spec.text;
      if (/(?:^|\/)m\.js$/.test(spec.src || '')) script.conversationDependencies = {
        reader: {fetch: inertFetch}, clock, limits, observe: value => { api = value; },
      };
      d.body.append(script);
      if (spec.src) loaded.add(spec.src.replace(/^\//, ''));
    }
    const el = name => d.getElementById('m-' + name);
    const chat = () => api.state.viewing ? api.state.viewing.chat : api.state.chat;
    const reads = () => env.wire.requests.filter(request => request.tab === id && request.lane === 'read' && request.query.lean !== '1');
    const writes = () => env.wire.requests.filter(request => request.tab === id && request.method === 'POST');
    const advance = async ms => {
      if (geometry) await sleep(ms);
      else await env.clock.advance(ms);
      await sleep(0);
    };
    const until = async (predicate, label = 'fixture state', {ticks = false} = {}) => {
      for (let turn = 0; turn < 1600; turn++) {
        const value = predicate();
        if (value) return value;
        if (errors.length) throw Error('U29 fixture error: ' + errors.join('; '));
        await advance(ticks ? 1000 : 16);
      }
      throw Error('U29 fixture did not settle: ' + label);
    };
    const finish = async (promise, label = 'phone action') => {
      let ended = false, failure, answer;
      Promise.resolve(promise).then(value => { ended = true; answer = value; }, error => { ended = true; failure = error; });
      await until(() => ended, label);
      if (failure) throw failure;
      return answer;
    };
    const settle = async () => {
      await until(() => chat()?.loaded && !chat()?.busy && !chat()?.paging && !chat()?.paintDue && !chat()?.swap, 'published phone rows');
      await advance(0);
    };
    function snapshot() {
      const current = chat(), model = current?.model?.snapshot(), c = el('conversation'), composer = w.opcComposer.get().state();
      const rowList = [...(current?.rows.values() || [])].map(row => ({
        key: row.key, rowId: row.event.rowId ?? row.event.uuid ?? row.event.recordRef,
        uuid: row.event.uuid, seq: row.event.seq, kind: row.event.kind, text: row.event.text,
        nodeId: nodeId(row.node), connected: row.node.isConnected,
        flashed: row.node.classList.contains('m-flash'), top: row.node.getBoundingClientRect().top,
      })).sort((a, b) => a.seq - b.seq);
      return copy({modelId: model?.modelId ?? null, viewId: model?.viewId ?? null,
        rows: rowList, marks: [...(current?.marks || [])].map(([key, event]) => ({key, ...event, node: undefined})),
        modelRows: model?.order.map(key => ({key, ...model.rowsById.get(key).event})) ?? null,
        coverage: model?.coverage ?? {lo: current?.top ?? null, hi: current?.hi ?? null,
          atStart: current?.top === 0, atEnd: !current?.start},
        accounting: model?.accounting ?? null, epoch: current?.fileEpoch ?? null,
        renewal: model?.renewal ?? null, following: api.state.follow,
        scroll: {top: c.scrollTop, height: c.scrollHeight, client: c.clientHeight},
        anchor: anchor(), selected: api.state.selected, target: api.state.target?.executionId ?? api.state.target?.sessionId ?? null,
        draft: el('draft').value, activeDraft: composer.shown.main ?? null,
        drafts: (composer.order.main || []).map(id => copy(composer.pills[id])).filter(Boolean), focus: d.activeElement?.id ?? '',
        selection: [el('draft').selectionStart, el('draft').selectionEnd],
        reads: reads().length, writes: writes().length, emptyFrames, mutations: [...mutations], errors});
    }
    function anchor() {
      const box = el('conversation'), rect = box.getBoundingClientRect(), page = el('page').getBoundingClientRect();
      const top = Math.max(0, rect.top + box.clientTop, d.body.dataset.thumb === 'on' ? page.top : 0);
      for (const row of [...(chat()?.rows.values() || [])].sort((left, right) => left.event.seq - right.event.seq)) {
        if (!row.node.isConnected || row.node.getBoundingClientRect().bottom <= top + 1) continue;
        const part = [...row.node.children].find(element => {
          const r = element.getBoundingClientRect();
          return r.height > 0 && r.bottom > top + 1;
        }) || row.node;
        return {key: row.key, uuid: row.event.uuid, seq: row.event.seq,
          part: part.className, y: part.getBoundingClientRect().top - top,
          rowY: row.node.getBoundingClientRect().top - top, nodeId: nodeId(row.node)};
      }
      return null;
    }
    const host = {id, env, frame, w, d, api, clock, storage, errors, patches, removals, mutations,
      get source() { return source?.source ?? null; },
      el, chat, reads, writes, advance, until, finish, settle, snapshot, anchor,
      async open(selectedSource, {manager = false, firstPage = false, jump = null, allowError = false} = {}) {
        source = env.data(selectedSource);
        if (!source) throw Error('U29 source is absent: ' + selectedSource);
        if (manager) {
          await finish(api.loadManagers(), 'Manager inventory');
          const sid = source.descriptor.executionId || source.descriptor.id;
          await finish(api.selectManager(sid), 'Manager choice');
        } else {
          const descriptor = {...copy(source.descriptor), label: source.descriptor.role || 'Session'};
          api.openSession({schemaVersion: 1, type: 'open-session', session: descriptor}, {readOnly: true});
          if (Number.isSafeInteger(jump)) await finish(api.showTurn({
            session: {kind: 'viewer', descriptor}, seq: jump,
            uuid: source.events[jump].uuid, readOnly: true,
          }), 'cold exact Show');
        }
        await until(() => chat()?.rows.size || chat()?.loaded || allowError && chat()?.readError, 'first useful phone page');
        const current = chat();
        if (current.model && !current.u29Observed) {
          current.u29Observed = true;
          current.model.subscribe(patch => patches.push(copy({...patch, result: undefined, pageResults: undefined})));
        }
        if (!firstPage && !(allowError && chat()?.readError)) {
          if (source.source === 'host-replay') await until(
            () => snapshot().coverage.hi === source.events.length - 1,
            'chronological source reaches its newest row', {ticks: true});
          await settle();
        }
        return snapshot();
      },
      async earlier() {
        const box = el('conversation');
        box.dispatchEvent(new w.Event('touchstart'));
        box.scrollTop = 0;
        box.dispatchEvent(new w.Event('scroll'));
        await advance(180);
        await settle();
      },
      async later() {
        const box = el('conversation');
        box.dispatchEvent(new w.Event('touchstart'));
        box.scrollTop = box.scrollHeight;
        box.dispatchEvent(new w.Event('scroll'));
        await advance(180);
        await settle();
      },
      async whole() {
        // A finite declared action trace for the 1,290-row fixture, not a second pager.
        for (let press = 0; press < 14 && host.snapshot().coverage.lo > 0; press++) await host.earlier();
        await settle();
      },
      async first() { await finish(api.first(), 'First'); await settle(); },
      async latest() { await finish(api.latest(), 'Latest'); await settle(); },
      async read() { await finish(api.readChat(), 'conversation read'); await advance(0); },
      async tick() { await advance(1000); },
      async show(event, {key = null, descriptor = null} = {}) {
        const session = managerSession();
        const turn = {session: descriptor ? {kind: 'viewer', descriptor} : session,
          seq: event.seq, uuid: event.uuid, ...(key ? {key} : {}), readOnly: true};
        const result = await finish(api.showTurn(turn), 'exact Show');
        await settle();
        return result;
      },
      async place(seq, offset = -30) {
        const row = [...chat().rows.values()].find(value => value.event.seq === seq);
        if (!row) throw Error('U29 reading row is absent: ' + seq);
        const box = el('conversation');
        box.dispatchEvent(new w.Event('touchstart'));
        const top = Math.max(0, box.getBoundingClientRect().top + box.clientTop,
          d.body.dataset.thumb === 'on' ? el('page').getBoundingClientRect().top : 0);
        box.scrollTop += Math.round(row.node.getBoundingClientRect().top - top - offset);
        box.dispatchEvent(new w.Event('scroll'));
        await advance(180);
        return anchor();
      },
      async observed(promise) {
        const before = snapshot(), startReads = reads().length, startRemovals = removals.length, startMutations = mutations.length;
        const result = await finish(promise, 'observed phone operation');
        await settle();
        return {before, after: snapshot(), result, reads: copy(reads().slice(startReads)),
          removed: copy(removals.slice(startRemovals)), mutations: copy(mutations.slice(startMutations))};
      },
      viewport(height, top = 0) {
        if (!viewport) throw Error('This host has no injected iPhone viewport');
        Object.assign(viewport, {height, width: w.innerWidth, offsetTop: top});
        viewport.dispatchEvent(new w.Event('resize'));
        viewport.dispatchEvent(new w.Event('scroll'));
      },
      dispose() {
        disposed = true;
        domObserver.disconnect();
        chat()?.model?.close();
        api.state.chat?.model?.close();
        local.disconnect();
        frame.remove();
      },
    };
    function managerSession() {
      const viewing = api.state.viewing;
      if (viewing) return {kind: 'viewer', descriptor: {...copy(source.descriptor),
        sessionRef: viewing.sessionRef, scopeRef: viewing.scopeRef, id: viewing.backend === 'opencode' ? viewing.sessionRef : undefined,
        key: viewing.key, label: viewing.label}};
      const row = api.state.target;
      return {kind: 'manager', executionId: row.executionId || null, opencodeSessionId: row.sessionId || row.id || null};
    }
    function sample() {
      if (disposed) return;
      if (source && chat()?.loaded && !el('messages').childElementCount) emptyFrames++;
      w.requestAnimationFrame(sample);
    }
    w.requestAnimationFrame(sample);
    env.actors.push(host);
    await until(() => api, 'actual phone facade');
    // Finish startup without choosing a conversation.
    await until(() => !api.state.pollBusy && !api.state.listBusy, 'phone startup');
    return host;
  }

  function sameSurvivors(before, after, removed = [], changed = []) {
    const absent = new Set(removed), updated = new Set(changed), byId = new Map(after.rows.map(row => [row.uuid, row]));
    return before.rows.filter(row => !absent.has(row.uuid)).every(row => {
      const current = byId.get(row.uuid);
      return current && current.connected && current.nodeId === row.nodeId && (updated.has(row.uuid) || current.text === row.text);
    });
  }

  function held(before, after, tolerance = 2) {
    return !!before && !!after && before.uuid === after.uuid && before.part === after.part &&
      Math.abs(before.y - after.y) <= tolerance;
  }

  function serviceGap(host, {generation, sameEpoch = false, handles = false, rowSource = null,
    transform = null, trigger = 'read'} = {}) {
    const env = host.env, source = host.source, data = env.data(source);
    const old = copy(data.descriptor), oldEpoch = data.epoch;
    transform?.(data);
    env.wire.renew(source, {generation, ...(sameEpoch ? {epoch: oldEpoch} : {})});
    if (rowSource) env.pageFacts.set(source, {rowSource});
    if (handles && data.descriptor.backend === 'claude') {
      Object.assign(data.descriptor, {sessionRef: 'u29_session_' + data.revision, scopeRef: 'u29_scope_' + data.revision,
        targetRef: ('u29_target_' + data.revision).padEnd(32, 'r')});
      data.descriptor.scopes = [{label: 'main', scopeRef: data.descriptor.scopeRef}];
    }
    const path = '/api/' + (source === 'history' ? 'history' : source === 'opencode' ? 'opencode' : 'claude') + '/events';
    if (handles && data.descriptor.backend === 'claude') env.wire.plan({path,
      match: request => request.query.lean !== '1' && request.query.sessionRef === old.sessionRef,
      reply: {schemaVersion: 1, backend: 'claude', status: 'stale', error: 'Fixture pane handles were reissued'}, status: 409});
    const gate = 'u29_fresh_' + host.id + '_' + data.revision;
    env.wire.plan({id: gate, path, tab: host.id, match: request =>
      request.query.lean !== '1' && !request.query.fileEpoch && !request.query.cursor,
      hold: true, ignoreAbort: true});
    const gap = {source, path, gate, epoch: data.epoch, oldEpoch, old, descriptor: copy(data.descriptor),
      readsAt: host.reads().length, removalsAt: host.removals.length, mutationsAt: host.mutations.length,
      chat: host.chat(), task: null};
    gap.task = trigger === 'inventory' ? host.api.loadManagers() : trigger === 'earlier' ? host.earlier() : host.api.readChat();
    Promise.resolve(gap.task).catch(error => host.errors.push(String(error.stack || error)));
    return gap;
  }

  async function heldGap(host, gap) {
    await host.until(() => [...host.env.wire.pending.values()].some(value => value.request.rule === gap.gate),
      'the first fresh repair answer is held', {ticks: true});
    return host.snapshot();
  }

  async function completeGap(host, gap) {
    host.env.wire.release(gap.gate);
    await host.finish(gap.task, 'the triggering read');
    await host.until(() => host.chat()?.fileEpoch === gap.epoch && host.chat()?.loaded &&
      !host.chat()?.model?.snapshot().renewal && !host.chat()?.swap && !host.chat()?.paintDue,
    'in-place repair has published', {ticks: true});
    await host.settle();
    return host.snapshot();
  }

  function caseRunner(env) {
    const checks = [];
    const record = (id, clause, name, passed, detail) => checks.push({
      id, clause, name: id + ' · ' + name, passed: !!passed, ...(detail === undefined ? {} : {detail: copy(detail)}),
    });
    return {checks, record,
      async run(id, clause, name, action) {
        try {
          const result = await action();
          record(id, clause, name, result === true || result?.passed === true, result?.detail ?? result);
        } catch (error) { record(id, clause, name, false, {error: String(error.stack || error)}); }
      },
      finish() {
        const result = {passed: checks.filter(check => check.passed).length,
          failed: checks.filter(check => !check.passed).length, checks, evidence: env.evidence,
          environment: {userAgent: navigator.userAgent, evidence: 'Isolated Chrome fixture, not native iPhone or WebKit proof'}};
        document.getElementById('results').textContent = JSON.stringify(result, null, 2);
        document.body.dataset.testPassed = String(result.failed === 0 && checks.length > 0);
        root.conversationFixtureEvidence = result;
        return result;
      }};
  }

  return {copy, sleep, fixture, environment, mount, sameSurvivors, held, serviceGap, heldGap, completeGap,
    caseRunner, createNodePhone};
});
