/* Actual /m main composer, driven the way Dan uses it: the complete production m.html in a same-origin frame,
 * every production script and stylesheet discovered from that page in document order, CDP device metrics and
 * trusted touch taps (window.tapAt from run_phone_device_browser.cjs), inert browser audio and inert HTTP.
 *
 * A scenario is one fresh complete page boot (as phone-pills does); a "reload" is a second complete boot on the
 * same word store, so the page's real stored-snapshot path runs. Type is delivered through the page's own
 * textarea input event; every tap is a trusted CDP touch.
 *
 * What is real: the production page bytes, the shared composer and its view, the main textarea/strip/recorder
 * controls, the real public opcComposer.get() state, the real Claude and OpenCode request bodies, the exact-ACK
 * matchers and the real composer-delivery.js adapters.
 * What stands in: /api/dictation (controlled words), the OpenRouter response (controlled Refine/structure text),
 * browser audio (fake stream/worklet), a fixture-native Claude receipt ledger, and closed models of the two
 * destination routes the page already calls — the Claude reconnect (identity/generation hand-off) and the OpenCode
 * manager/intent/execute/receipt pair. Each models its own durable owner's rules (one semantic delivery per messageUuid
 * for Claude; one native id and one claim per operationId for OpenCode), and each is a stand-in, NOT a live provider,
 * native host or physical-device proof. The added Managers are invented rows of the same protocols the harness serves.
 *
 * The fixture never touches phoneManager, the retired drafts API, a product test hook or a substitute core:
 * ordinary actions go through the page's own controls; opcComposer.get() is used only to observe state.
 */
(async () => {
  'use strict';
  const checks = [], observations = [], errors = [], requests = [], passes = [], matrix = [], failureDiagnostics = [];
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

    // ---- Added Managers of the page's own protocols: invented rows with closed models of the routes the page
    // already calls. Claude keeps one receipt per messageUuid and reconnects by re-issuing that execution's handle;
    // OpenCode keeps one prepared intent per operationId, one native id and one committed delivery, and answers
    // repeated reads from that record. Each models its own durable owner's rule; neither is a live host or provider.
    const makeClaudeManager = spec => {
      const host = {uuid: spec.uuid, title: spec.title, index: spec.index, slot: spec.slot || spec.index, lifecycle: spec.lifecycle || 'live',
        generation: 1, round: 0, receipts: new Map(), posts: 0, opens: 0};
      host.targetRef = ('fixture_target_' + host.slot).padEnd(32, 't');
      host.ready = () => host.lifecycle !== 'sleeping';
      host.descriptor = () => ({backend: 'claude', source: 'host', sessionRef: 'fixture_session_' + host.slot,
        scopeRef: 'fixture_scope_' + host.slot, uuid: host.uuid, title: host.title,
        sessionLabel: host.title, role: 'Manager', displayRole: 'manager', scope: 'main',
        generation: host.generation, scopes: [{label: 'main', scopeRef: 'fixture_scope_' + host.slot}],
        createdAt: Math.floor(Date.now() / 1000) - 120, cwd: '/fixture/conversation', lifecycle: host.lifecycle,
        executionId: 'cc-' + host.uuid, targetRef: host.targetRef, storeRef: ('fixture_store_' + host.slot).padEnd(32, 's'),
        capabilities: {history: true, nativeInput: host.ready(), controls: host.ready(), subagents: false, reconnect: true}});
      return host;
    };
    const witnessFor = sid => createHashHex(sid);
    // A 64-hex witness the page's OpenCode validator accepts (`/^[a-f0-9]{64}$/`), derived from the session id.
    function createHashHex(text) {
      let a = 0x811c9dc5, b = 0x01000193;
      for (const ch of String(text)) { a = (a ^ ch.charCodeAt(0)) >>> 0; a = (a * 16777619) >>> 0; b = (b + ch.charCodeAt(0) * 31) >>> 0; }
      let out = '';
      for (let i = 0; i < 8; i++) out += (((a = (a * 1103515245 + 12345) >>> 0) ^ (b = (b * 2654435761) >>> 0)) >>> 0).toString(16).padStart(8, '0');
      return out.slice(0, 64);
    }
    const makeOpenCodeManager = spec => ({
      row: {id: spec.sessionId, backend: 'opencode', sessionId: spec.sessionId, kind: 'manager', manager: true,
        role: 'Manager', displayRole: 'manager', title: spec.title, sessionLabel: spec.title, agent: 'manager',
        model: {providerID: 'openrouter', id: 'deepseek/flash', variant: 'medium'}, witness: spec.witness,
        location: {directory: '/fixture/managers'}, directory: '/fixture/managers', busy: false,
        createdAt: Math.floor(Date.now() / 1000) - 200},
      ops: new Map(), deliveries: [],
    });
    // The OpenCode server's own receipt shape: the exact intent echoed back, the one native id minted at
    // preparation, and a state that only leaves `prepared` when that id's one semantic delivery was committed.
    const enrichOc = record => ({...record, acknowledged: record.acknowledged === true || record.state === 'delivered'});
    // One short invented conversation, in the shapes the page's own readers accept (the harness's row shape).
    const conversationRows = (backend, title) => {
      const base = 1792400000, native = backend === 'opencode' ? 'msg_' : 'native_';
      const words = (kind, n) => kind === 'user' ? 'Dan asks about ' + title + ' ' + n + '.'
        : 'The Manager answers ' + title + ' ' + n + ' with a concrete fact.';
      return ['user', 'assistant', 'user', 'assistant'].map((kind, seq) => ({
        uuid: native + 'fixture_' + seq, recordRef: 'record_fixture_' + seq, seq, scope: 'main', kind, status: 'stored',
        text: words(kind, seq), textBytes: words(kind, seq).length * 2, time: base + seq, partial: false,
        calls: [], thinking: [], isMeta: false, originKind: kind, model: kind === 'assistant' ? 'claude-opus-5-5' : null,
        effort: null}));
    };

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
      const path = url.pathname, method = init.method, q = url.searchParams;
      requests.push({boot: bootId, method, path, query: url.search.slice(1)});
      if (method === 'POST' && path === '/api/dictation') {
        const n = ++ctx.dictationCount;
        if (ctx.holdDictation) await new Promise(resolve => ctx.dictationWaiters.push(resolve));
        const text = ctx.dictationTexts?.shift?.() || ('raw chunk ' + n + ' words');
        ctx.dictations.push({n, text, audio: init.audio || 0});
        return {status: 200, body: JSON.stringify({text, seconds: 1})};
      }
      if (method === 'GET' && path === '/api/item-stars/note-context') {
        const event = source.events.find(row => row.star?.key === q.get('key')) || source.events.at(-1);
        return {status: 200, body: JSON.stringify({schemaVersion: 1, kind: 'message', key: event.star.key,
          item: 'ASSISTANT\n' + event.text, history: '[USER]\nEarlier fixture context.', after: '',
          historyBytes: 32, historyBoundaries: []})};
      }
      if (method === 'POST' && path === '/api/note-writer') {
        ctx.writerBodies.push(JSON.parse(init.body || '{}'));
        if (!ctx.writerReplies.length) throw Error('No inert Reply writer answer was supplied.');
        return {status: 200, body: JSON.stringify({schemaVersion: 1, text: ctx.writerReplies.shift()})};
      }
      if (method === 'POST' && path === '/api/claude/send') {
        const body = JSON.parse(init.body || '{}');
        ctx.sendBodies.push(body);
        const host = [...ctx.claude.values()].find(h => body.executionId === 'cc-' + h.uuid);
        if (host) {
          // The host refuses a handle or generation it does not hold: this is the same refusal the page's
          // exact acknowledgement path already knows, so a stale capture is proved here, not merely assumed.
          if (body.generation !== host.generation || body.targetRef !== host.targetRef)
            return {status: 409, body: JSON.stringify({schemaVersion: 1, backend: 'claude', status: 'target-mismatch',
              error: 'fixture Send witness mismatch'})};
          // A held host: the request is received and its answer is late, exactly as holdSends models for the harness row.
          if (ctx.holdSends > 0) { ctx.holdSends--; await new Promise(resolve => ctx.sendWaiters.push(resolve)); }
          host.posts++;
          let entry = host.receipts.get(body.messageUuid);
          if (!entry) {
            entry = {execution_id: body.executionId, generation: body.generation, message_uuid: body.messageUuid,
              original: body.original, submitted: body.submitted, durable: true, acknowledged: true, status: 'acknowledged'};
            host.receipts.set(body.messageUuid, entry);
          }
          if (ctx.holdSends > 0) { ctx.holdSends--; await new Promise(resolve => ctx.sendWaiters.push(resolve)); }
          return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'claude', ...host.descriptor(), receipt: {...entry}})};
        }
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

      // ---- Added Claude Managers: the page's own inventory, state, reconnect and receipt routes, answered from
      // this fixture's model of that Manager. An empty ctx.claude list leaves every one of them untouched.
      if (ctx.claude.size) {
        const all = [...ctx.claude.values()];
        const posted = method === 'POST' && init.body ? JSON.parse(init.body) : {};
        const host = all.find(h => q.get('executionId') === 'cc-' + h.uuid || q.get('uuid') === h.uuid ||
          q.get('targetRef') === h.targetRef || posted.executionId === 'cc-' + h.uuid || posted.uuid === h.uuid ||
          posted.targetRef === h.targetRef);
        if (path === '/api/claude/context' && host) {
          const text = '[' + host.title + '] the prose this Refine may read.', bytes = new TextEncoder().encode(text).length;
          return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'claude', targetRef: host.targetRef,
            targetRevision: Number(q.get('targetRevision')), storeRef: host.descriptor().storeRef,
            sessionRef: 'fixture_session_' + host.slot, scopeRef: 'fixture_scope_' + host.slot,
            leafRef: 'fixture_leaf_' + host.uuid, fileEpoch: 'fixture_epoch_' + host.uuid, leafUuid: null, indexRevision: 1,
            executionId: 'cc-' + host.uuid, generation: host.generation, source: 'host', rowSource: 'host',
            authority: 'live', archived: false, contextIdentity: 'fixture_context_' + host.uuid, text, bytes,
            turns: 1, users: 0, historyMode: q.get('historyMode') || 'whole', historyBoundaries: [],
            readAt: Math.floor(Date.now() / 1000), exclusions: [], status: 'stored'})};
        }
        if (path === '/api/claude/context' && host) {
          const text = '[' + host.title + '] the prose this Refine may read.';
          return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'claude', targetRef: host.targetRef,
            targetRevision: Number(q.get('targetRevision')), storeRef: host.descriptor().storeRef,
            sessionRef: 'fixture_session_' + host.slot, scopeRef: 'fixture_scope_' + host.slot,
            leafRef: 'fixture_leaf_' + host.uuid, fileEpoch: 'fixture_epoch_' + host.uuid, leafUuid: null, indexRevision: 1,
            executionId: 'cc-' + host.uuid, generation: host.generation, source: 'host', rowSource: 'host',
            authority: 'live', archived: false, contextIdentity: 'fixture_context_' + host.uuid, text,
            bytes: new TextEncoder().encode(text).length, turns: 1, users: 0, historyMode: q.get('historyMode') || 'whole',
            historyBoundaries: [], readAt: Math.floor(Date.now() / 1000), exclusions: [], status: 'stored'})};
        }
        if (path === '/api/claude/state' && host) {
          if (q.get('targetRef') && q.get('targetRef') !== host.targetRef)
            return {status: 409, body: JSON.stringify({schemaVersion: 1, backend: 'claude', status: 'stale', error: 'fixture target witness missing'})};
          return {status: 200, body: JSON.stringify({schemaVersion: 1, ...host.descriptor(), status: 'ready',
            targetInfo: host.descriptor(), liveState: {native_session_state: 'idle', primary_turn_open: false},
            pendingReceipts: [], incidents: []})};
        }
        if (path === '/api/claude/reconnect' && host && method === 'POST') {
          const body = JSON.parse(init.body || '{}');
          ctx.reconnects.push({executionId: body.executionId, generation: body.generation, boot: bootId});
          if (body.executionId !== 'cc-' + host.uuid || body.generation !== host.generation)
            return {status: 409, body: JSON.stringify({schemaVersion: 1, backend: 'claude', status: 'target-mismatch', error: 'fixture reconnect witness mismatch'})};
          // A held reconnect is still the page's own reconnect route: only the new generation's answer is late.
          if (ctx.holdReconnect > 0) {
            ctx.holdReconnect--;
            await new Promise(resolve => ctx.reconnectWaiters.push(resolve));
          }
          // A restart re-issues the handle (the generation the page holds moves), so the native target's
          // targetRef changes while the execution identity is retained.
          const previous = host.generation;
          host.generation += 1; host.lifecycle = 'live'; host.opens++;
          host.targetRef = ('fixture_target_' + host.slot + '_r' + host.opens).padEnd(32, 'r');
          const d = host.descriptor();
          return {status: 200, body: JSON.stringify({schemaVersion: 1, ...d, previousGeneration: previous,
            capabilities: d.capabilities, liveState: {native_session_state: 'idle', primary_turn_open: false}})};
        }
        if (path === '/api/claude/sessions') {
          const response = await transport.fetch(path + url.search, {method: 'GET'});
          const data = JSON.parse(await response.text());
          data.sessions = [...(data.sessions || []), ...[...ctx.claude.values()].map(h => h.descriptor())]
            .sort((a, b) => b.createdAt - a.createdAt);
          return {status: response.status, body: JSON.stringify(data)};
        }
      }

      // ---- Added OpenCode Managers: inventory, the exact manager read, and the intent/execute/receipt trio the
      // real adapter and the real page's OpenCode owner already speak. One prepared intent per operationId, one native
      // id, one semantic delivery; repeated reads answer from the same record and never re-post.
      if (ctx.openCode.size) {
        const oc = [...ctx.openCode.values()];
        if (path === '/api/opencode/programs') {
          const response = await transport.fetch(path + url.search, {method: 'GET'});
          const data = JSON.parse(await response.text());
          data.sessions = [...(data.sessions || []), ...oc.map(m => clone(m.row))];
          return {status: response.status, body: JSON.stringify(data)};
        }
        if (path === '/api/opencode/manager') {
          const m = oc.find(x => x.row.sessionId === q.get('id'));
          if (m) return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode',
            target: {backend: 'opencode', sessionId: m.row.sessionId, witness: m.row.witness}, sessionId: m.row.sessionId,
            title: m.row.title, agent: m.row.agent, model: m.row.model, directory: m.row.directory,
            createdAt: m.row.createdAt, busy: false, observedAt: Math.floor(Date.now() / 1000),
            capabilities: {send: true, control: true, context: true}})};
        }
        if (path === '/api/opencode/intent' && method === 'POST') {
          const body = JSON.parse(init.body || '{}'), prior = ctx.ocOps.get(body.operationId);
          if (prior) {
            if (JSON.stringify(prior.intent) !== JSON.stringify(body))
              return {status: 409, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', error: 'intent conflict'})};
            return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', ...enrichOc(prior)})};
          }
          const record = {operationId: body.operationId, kind: body.kind, intent: body, state: 'prepared',
            nativeId: 'msg_' + String(ctx.ocNextId++).padStart(12, '0') + 'PINNEDFIXTURE0', acceptedAt: 1, acknowledged: false};
          ctx.ocOps.set(body.operationId, record);
          return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', ...enrichOc(record)})};
        }
        if (path === '/api/opencode/send' && method === 'POST') {
          const body = JSON.parse(init.body || '{}'), prior = ctx.ocOps.get(body.operationId);
          if (!prior) return {status: 404, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', error: 'missing intent'})};
          if (prior.state !== 'prepared') return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', ...enrichOc(prior)})};
          if (ctx.holdOcSends > 0) { ctx.holdOcSends--; await new Promise(resolve => ctx.sendWaiters.push(resolve)); }
          // The durable claim: this operation's one native delivery is committed before the reply goes out.
          prior.state = 'delivered'; prior.acknowledged = true;
          ctx.ocDeliveries.push({operationId: prior.operationId, nativeId: prior.nativeId,
            sessionId: prior.intent.target.sessionId, text: prior.intent.submitted});
          if (ctx.loseOcReply) {
            ctx.loseOcReply = false;
            await new Promise(resolve => ctx.ocReplyWaiters.push(resolve));
            return {status: 503, body: JSON.stringify({schemaVersion: 1, backend: 'opencode',
              error: 'Fixture service connection lost after its native delivery'})};
          }
          return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', ...enrichOc(prior)})};
        }
        if (path === '/api/opencode/receipt') {
          const record = ctx.ocOps.get(q.get('operationId'));
          return record ? {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', ...enrichOc(record)})}
            : {status: 404, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', error: 'missing'})};
        }
        if (path === '/api/opencode/activity') {
          return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', active: [],
            sessions: oc.map(m => ({id: m.row.sessionId, runningCalls: []})), status: 'complete',
            observedAt: Math.floor(Date.now() / 1000)})};
        }
        if (path === '/api/opencode/context') {
          const m = oc.find(x => x.row.sessionId === q.get('id'));
          if (!m) return {status: 409, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', error: 'not a fixture manager'})};
          const text = '[' + m.row.title + '] the prose this Refine may read.';
          return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode',
            target: {backend: 'opencode', sessionId: m.row.sessionId, witness: m.row.witness}, text,
            bytes: new TextEncoder().encode(text).length, historyMode: q.get('historyMode') || 'whole',
            historyBoundaries: [], users: 0, turns: 1, contextHash: 'fixture_' + m.row.sessionId})};
        }
        if (path === '/api/opencode/events') {
          const m = oc.find(x => x.row.sessionId === q.get('id'));
          if (!m) return {status: 404, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', status: 'missing', error: 'fixture conversation missing'})};
          return {status: 200, body: JSON.stringify({schemaVersion: 1, backend: 'opencode', source: 'opencode',
            sessionRef: m.row.sessionId, scopeRef: 'main', fileEpoch: 'fixture_epoch_' + m.row.sessionId,
            events: conversationRows('opencode', m.row.title), eventUpdates: [], summaryUpdates: [], branches: [], traces: [],
            diagnostics: [], status: 'complete', change: 'snapshot', hasMore: false, nextCursor: null, deltaCursor: null,
            rowsAhead: false, busy: false, runningCalls: [], liveState: {native_session_state: 'idle', primary_turn_open: false}})};
        }
      }

      // The added Claude Managers' own conversation pages, in the shape the page's reader already expects.
      if (ctx.claude.size) {
        const host = [...ctx.claude.values()].find(h => 'fixture_session_' + h.slot === q.get('sessionRef') ||
          q.get('targetRef') === h.targetRef || q.get('executionId') === 'cc-' + h.uuid);
        if (path === '/api/claude/events' && host) {
          const d = host.descriptor();
          const targetInfo = {...d, leafRef: 'fixture_leaf_' + host.uuid, fileEpoch: 'fixture_epoch_' + host.uuid,
            leafUuid: null, contextIdentity: 'fixture_context_' + host.uuid};
          return {status: 200, body: JSON.stringify({schemaVersion: 1, ...d, fileEpoch: 'fixture_epoch_' + host.uuid,
            targetRef: host.targetRef, leafRef: null, targetInfo,
            events: conversationRows('claude', host.title), eventUpdates: [],
            summaryUpdates: [], branches: [], traces: [], diagnostics: [], status: 'complete', change: 'snapshot',
            hasMore: false, nextCursor: null, deltaCursor: null, rowsAhead: false,
            liveState: {native_session_state: 'idle', primary_turn_open: false}, busy: false})};
        }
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
      // phone-keyboard-reading.html's Chrome-coordinate visualViewport model:
      // layout height stays fixed while the on-screen keyboard contracts the
      // measured viewport. No shell state or focus is written by this model.
      let keyboard = 0;
      const vv = new EventTarget();
      vv.offsetTop = 0; vv.offsetLeft = 0; vv.width = innerWidth; vv.height = innerHeight; vv.scale = 1;
      Object.defineProperty(vv, 'pageTop', {get: () => (document.scrollingElement?.scrollTop || 0) + vv.offsetTop});
      window.__vv = (height, top = 0) => {
        const was = window.scrollY; keyboard = height; vv.width = innerWidth; vv.height = height || innerHeight;
        const moved = vv.offsetTop !== top; vv.offsetTop = top;
        vv.dispatchEvent(new Event('resize')); if (moved) vv.dispatchEvent(new Event('scroll'));
        if (window.scrollY !== was) dispatchEvent(new Event('scroll'));
      };
      Object.defineProperty(window, 'visualViewport', {configurable: true, value: vv});
      addEventListener('resize', () => window.__vv(keyboard, vv.offsetTop));
      document.addEventListener('focusout', event => {
        if (event.target.id === 'm-draft') window.__vv(0);
      });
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
    // `claude` and `openCode` name the added Managers to install for this boot, as invented rows of the page's own
    // protocols. Their records live in the boot's ctx, so a later boot starts every one of them fresh.
    const spawn = async ({width, height, storeId, claude = [], openCode = []}) => {
      if (frame) teardown();
      await applySize(width, height);
      ensureStore(storeId, SEED);
      const ctx = {bootId: ++bootSeq, storeId, asks: [], answer: true, dictationCount: 0, dictationTexts: [],
        dictations: [], dictationWaiters: [], structureWaiters: [], refineWaiters: [], sendWaiters: [], sendBodies: [],
        holdDictation: false, holdStructure: false, holdRefine: false, holdSends: 0, corruptNext: null,
        structureReply: null, refineReply: null, errors: [], writerBodies: [], writerReplies: [],
        // The added Managers each scenario installs before its boot (invented rows, closed models).
        claude: new Map(), openCode: new Map(), reconnects: [],
        holdReconnect: 0, reconnectWaiters: [],
        ocOps: new Map(), ocDeliveries: [], holdOcSends: 0, ocNextId: 1, loseOcReply: false, ocReplyWaiters: []};
      for (const spec of claude) ctx.claude.set(spec.uuid, makeClaudeManager(spec));
      for (const spec of openCode) ctx.openCode.set(spec.sessionId, makeOpenCodeManager(spec));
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
      // Match phone-keyboard-reading's p.focus / IPHONE sequence: a fresh
      // deliberate draft press, then the measured contraction and bottom pan.
      // A retained activeElement alone is not a fresh keyboard-opening press.
      const box = api.el('draft');
      await tap(api, box);
      api.w.__vv(411, api.w.innerHeight - 411);
      await until(() => api.d.body.dataset.thumb === 'on' &&
        api.w.getComputedStyle(api.el('page')).position === 'fixed', 'the measured keyboard shell');
      box.value = text;
      box.dispatchEvent(new api.w.Event('input', {bubbles: true}));
      await frames(api);
      const id = api.c.state().shown.main;
      await until(() => api.c.state().pills[id]?.text === text, 'the typed words');
      return id;
    };
    // Read the existing public diagnostics UI after a failure, without changing
    // the assertion or exporting private shell state. The pre-UI geometry is
    // retained because opening the diagnostics is itself an ordinary press.
    const captureFailure = async (api, error) => {
      const vv = api.w.visualViewport;
      const record = {error: String(error), before: {
        active: api.d.activeElement?.id, thumb: api.d.body.dataset.thumb,
        viewport: {height: vv.height, top: vv.offsetTop, layoutHeight: api.w.innerHeight},
        page: api.el('page').getBoundingClientRect().toJSON(), scrollTop: api.el('scroll').scrollTop
      }};
      failureDiagnostics.push(record);
      try {
        if (api.el('more-menu').hidden) await tap(api, api.el('more'));
        await until(() => !api.el('more-menu').hidden, 'the existing diagnostics menu');
        await tap(api, api.el('strip-log'));
        await until(() => api.el('strip-log-box').open && api.el('strip-log-text').value, 'the existing Strip snapshot');
        record.snapshot = api.el('strip-log-text').value;
        await tap(api, api.el('strip-log-full'));
        record.full = api.el('strip-log-text').value;
      } catch (diagnosticError) { record.captureError = String(diagnosticError); }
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

    // ---- 10 · Conversation view grant [ap:659ZIP]: the real Manager chip saves changed words that no input event
    //          announced, while an exactly matching shown pill costs no core type event and no snapshot write.
    const selectionSavesWords = async () => {
      const prefix = '375 × 748', storeId = 'selection-saves';
      const first = {uuid: 'aaaaaaaa-1111-4111-8111-111111111111', title: 'Manager-Session-355', index: 355};
      const other = {uuid: 'bbbbbbbb-2222-4222-8222-222222222222', title: 'Manager-Session-354', index: 354};
      const api = await spawn({width: 375, height: 748, storeId, claude: [first, other]});
      const chipOf = spec => api.d.querySelector('#m-managers button[data-execution-id="cc-' + spec.uuid + '"]');
      await until(() => chipOf(first) && chipOf(other), 'both invented Manager chips', 3000);
      const chipFirst = chipOf(first);
      chipFirst.scrollIntoView({block: 'nearest', inline: 'nearest'}); await frames(api);
      control(api, prefix + ' · a Manager chip', chipFirst, {minW: 40, minH: 24});
      await tap(api, chipFirst);
      await until(() => api.el('title').textContent.includes('Manager-Session-355'), 'the first Manager selected', 3000);
      // The changed case: the real textarea's value moves with no input event, immediately before the trusted chip tap.
      const words = 'Words typed where no input event arrives.';
      const typeEvents = () => api.c.diagnostics().filter(row => row.event === 'type').length;
      const pill = api.c.state().shown.main, eventsBefore = typeEvents(), snapshotBefore = api.store.get(KEY);
      check(prefix + ' · the words are on the real textarea with the core pill still empty',
        api.el('draft').value === '' && api.c.state().pills[pill].text === '');
      api.el('draft').value = words;
      check(prefix + ' · the box now shows the words while no event carried them to the core',
        api.el('draft').value === words && api.c.state().pills[pill].text === '' &&
        typeEvents() === eventsBefore);
      const chipOther = chipOf(other);
      chipOther.scrollIntoView({block: 'nearest', inline: 'nearest'}); await frames(api);
      control(api, prefix + ' · the other Manager chip', chipOther, {minW: 40, minH: 24});
      await tap(api, chipOther);
      await until(() => api.c.state().pills[pill]?.text === words, 'the chip tap saving the changed words', 3000);
      check(prefix + ' · the chip tap saves the changed words into the shown core pill',
        api.c.state().pills[pill].text === words && api.el('draft').value === words, api.c.state().pills[pill]);
      const savedChanged = JSON.parse(api.store.get(KEY)).snapshot.pills.find(row => row.id === pill);
      check(prefix + ' · the saved pane_composer_v1 snapshot holds those words', savedChanged?.text === words, savedChanged);
      check(prefix + ' · the changed selection costs exactly one core type event and one snapshot write',
        typeEvents() === eventsBefore + 1 && api.store.get(KEY) !== snapshotBefore,
        {before: eventsBefore, after: typeEvents()});
      // The unchanged case: the shown pill already holds the box's exact words, so a chip tap adds neither.
      await until(() => api.el('title').textContent.includes('Manager-Session-354'), 'the other Manager selected', 3000);
      const samePill = api.c.state().shown.main, eventsSame = typeEvents(), snapshotSame = api.store.get(KEY);
      check(prefix + ' · the shown pill and box already hold exactly those words',
        api.c.state().pills[samePill].text === words && api.el('draft').value === words);
      chipFirst.scrollIntoView({block: 'nearest', inline: 'nearest'}); await frames(api);
      await tap(api, chipFirst);
      await until(() => api.el('title').textContent.includes('Manager-Session-355'), 'the first Manager selected again', 3000);
      check(prefix + ' · an exactly matching shown pill emits no core type event',
        typeEvents() === eventsSame && api.c.state().pills[samePill]?.text === words,
        {before: eventsSame, after: typeEvents()});
      check(prefix + ' · and writes no new snapshot for the same words', api.store.get(KEY) === snapshotSame);
      check(prefix + ' · no page error in the selection-saves-words probe', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();
    };

    // ---- 11 · Destination equivalence: the Manager captured at the tap, through a selection change during a held
    //           Send and during a structure wait, and through a reconnect mid-Send, on the real Claude and OpenCode
    //           adapters. The added Managers are invented rows; the fixture's models of their routes are stand-ins.
    const destinationMatrix = async (sub = false) => {
      const prefix = '428 × 748 · ' + (sub ? 'sub-session' : 'primary Manager'), suffix = sub ? '-a' : '';
      const primaryA = {uuid: 'cccccccc-3333-4333-8333-333333333333', title: 'Manager-Session-353', index: 353};
      const primaryB = {uuid: 'dddddddd-4444-4444-8444-444444444444', title: 'Manager-Session-352', index: 352, lifecycle: 'sleeping'};
      const claudeA = sub ? {...primaryA, uuid: 'eeeeeeee-5555-4555-8555-555555555555', title: primaryA.title + suffix, slot: '353a'} : primaryA;
      const claudeB = sub ? {...primaryB, uuid: 'ffffffff-6666-4666-8666-666666666666', title: primaryB.title + suffix, slot: '352a'} : primaryB;
      const primarySidA = 'ses_fixtureAAAAAAA1111', primarySidB = 'ses_fixtureBBBBBBB2222';
      const sidA = primarySidA + (sub ? 'a' : ''), sidB = primarySidB + (sub ? 'a' : '');
      const ocTitleA = 'Manager-Session-351' + suffix, ocTitleB = 'Manager-Session-350' + suffix;
      const api = await spawn({width: 428, height: 748, storeId: 'destination' + suffix,
        claude: [...(sub ? [primaryA, primaryB] : []), claudeA, claudeB], openCode: [
          {sessionId: sidA, title: ocTitleA, witness: witnessFor(sidA)},
          {sessionId: sidB, title: ocTitleB, witness: witnessFor(sidB)}]});
      const chipOf = (surface, id) => surface.d.querySelector('#m-managers button[data-execution-id="' + id + '"]');
      const select = async (surface, spec, title, what) => {
        const chip = chipOf(surface, 'cc-' + spec.uuid);
        chip.scrollIntoView({block: 'nearest', inline: 'nearest'}); await frames(surface);
        control(surface, prefix + ' · ' + what, chip, {minW: 40, minH: 24});
        await tap(surface, chip);
        await until(() => surface.el('title').textContent.includes(title), what + ' selected', 3000);
      };
      await until(() => api.d.querySelectorAll('#m-managers button').length >= 5, 'the four invented chips', 3000);
      if (sub) check(prefix + ' · Claude sub-session has its own root identity and follows its primary in the real strip',
        claudeA.uuid !== primaryA.uuid && chipOf(api, 'cc-' + primaryA.uuid)?.nextElementSibling === chipOf(api, 'cc-' + claudeA.uuid) &&
        api.ctx.claude.get(claudeA.uuid).targetRef !== api.ctx.claude.get(primaryA.uuid).targetRef);
      // 1 · Claude, held Send: the pill freezes with claudeA captured; the strip then moves to claudeB.
      await select(api, claudeA, claudeA.title, 'the first Claude Manager chip');
      check(prefix + ' · the page shows the captured Claude Manager as selected before the Send',
        chipOf(api, 'cc-' + claudeA.uuid)?.getAttribute('aria-pressed') === 'true' &&
        api.el('title').textContent === claudeA.title, {title: api.el('title').textContent});
      const firstPill = await type(api, 'Held Claude words.');
      api.ctx.holdSends = 1;
      const send = await sendReady(api);
      control(api, prefix + ' · Send', send, {minW: 40, minH: 30});
      await tap(api, send);
      await until(() => api.ctx.sendBodies.length === 1 && api.c.state().pills[firstPill].phase === 'sending', 'the held Claude Send', 3000);
      check(prefix + ' · Claude destination · the tap captured the first Manager',
        api.ctx.sendBodies[0].executionId === 'cc-' + claudeA.uuid && api.ctx.sendBodies[0].generation === 1 &&
        api.ctx.sendBodies[0].submitted === 'Held Claude words.' &&
        api.ctx.sendBodies[0].targetRef === api.ctx.claude.get(claudeA.uuid).targetRef, api.ctx.sendBodies[0]);
      await select(api, claudeB, claudeB.title, 'the sleeping Claude Manager chip');
      check(prefix + ' · the sleeping Manager chip names its lifecycle',
        /Sleeping/.test(api.el('state').textContent), api.el('state').textContent);
      const heldPill = await type(api, 'Held words after the selection moved.');
      api.ctx.sendWaiters.shift()?.();
      await until(() => !api.c.state().pills[firstPill], 'the held Claude Send acknowledged', 3600);
      check(prefix + ' · Claude destination · the acknowledged Send clears only its own pill and held its Manager',
        !api.c.state().pills[firstPill] && api.ctx.sendBodies.length === 1 &&
        api.c.state().pills[heldPill].text === 'Held words after the selection moved.',
        {sent: api.ctx.sendBodies.map(body => body.executionId), held: api.c.state().pills[heldPill]?.text});
      matrix.push({surface: sub ? 'sub-session' : 'primary Manager', backend: 'claude', event: 'held Send',
        executionId: api.ctx.sendBodies[0].executionId, passed: true});
      // 2 · Claude, reconnect mid-Send: the sleeping Manager's own Send reconnects first, and the page's delivery
      //     carries the handle the reconnect issued rather than the one captured before it.
      const reconnectPill = await type(api, 'Words for the sleeping Manager.');
      const sleepingHandle = api.ctx.claude.get(claudeB.uuid).targetRef;
      api.ctx.holdReconnect = 1;
      const reconnectSend = await sendReady(api);
      control(api, prefix + ' · Send to the sleeping Manager', reconnectSend, {minW: 40, minH: 30});
      await tap(api, reconnectSend);
      await until(() => api.ctx.reconnectWaiters.length === 1, 'the reconnect in flight', 3600);
      const reconnectAt = api.ctx.reconnects.at(-1);
      check(prefix + ' · Claude destination · a sleeping Manager reconnects before its Send',
        reconnectAt?.executionId === 'cc-' + claudeB.uuid && reconnectAt.generation === 1, reconnectAt);
      await select(api, claudeA, claudeA.title, 'the other Claude Manager during reconnect');
      const laterClaude = await type(api, 'Later words during the Claude reconnect.');
      api.ctx.reconnectWaiters.shift()?.();
      await until(() => api.ctx.sendBodies.length === 2 && !api.c.state().pills[reconnectPill], 'the reconnected Send acknowledged', 5000);
      check(prefix + ' · Claude destination · the Send carries the reconnect\'s freshened handle and the same execution',
        api.ctx.sendBodies[1].executionId === 'cc-' + claudeB.uuid &&
        api.ctx.sendBodies[1].targetRef === api.ctx.claude.get(claudeB.uuid).targetRef &&
        api.ctx.sendBodies[1].targetRef !== sleepingHandle &&
        api.ctx.sendBodies[1].submitted === 'Words for the sleeping Manager.', api.ctx.sendBodies[1]);
      check(prefix + ' · Claude destination · the earlier acknowledgement never clears words typed during reconnect',
        api.c.state().shown.main === laterClaude &&
        api.c.state().pills[laterClaude]?.text === 'Later words during the Claude reconnect.' &&
        chipOf(api, 'cc-' + claudeA.uuid)?.getAttribute('aria-pressed') === 'true');
      matrix.push({surface: sub ? 'sub-session' : 'primary Manager', backend: 'claude', event: 'reconnect mid-Send',
        executionId: api.ctx.sendBodies[1].executionId, passed: true});
      // 3 · Claude, structure wait: claudeA is captured; the strip moves to claudeB while the pass runs.
      await select(api, claudeA, claudeA.title, 'the first Claude Manager chip again');
      const structured = await type(api, 'Claude structured words.');
      api.ctx.holdStructure = true;
      const menu = api.el('refine-menu');
      control(api, prefix + ' · Refine…', menu, {minW: 40, minH: 30});
      await tap(api, menu);
      await until(() => !api.el('refine-choices').hidden, 'the Refine choices', 2400);
      const structureSend = api.el('structure-send');
      control(api, prefix + ' · Structure pass, then Send', structureSend, {minW: 40, minH: 30});
      await tap(api, structureSend);
      await until(() => api.ctx.structureWaiters.length === 1, 'the structure request', 3600);
      check(prefix + ' · Claude destination · the structured Send waits as a waiting pill with two posts behind it',
        api.c.state().pills[structured].phase === 'waiting' && api.ctx.sendBodies.length === 2);
      await select(api, claudeB, claudeB.title, 'the second Claude Manager chip during the structure wait');
      api.ctx.structureReply = [];
      api.ctx.holdStructure = false;
      api.ctx.structureWaiters.shift()?.();
      await until(() => api.ctx.sendBodies.length === 3, 'the structured Send after the selection change', 3600);
      check(prefix + ' · Claude destination · a selection change during a structure wait never retargets the Send',
        api.ctx.sendBodies[2].executionId === 'cc-' + claudeA.uuid &&
        api.ctx.sendBodies[2].submitted === 'Claude structured words.', api.ctx.sendBodies[2]);
      matrix.push({surface: sub ? 'sub-session' : 'primary Manager', backend: 'claude', event: 'structure wait',
        executionId: api.ctx.sendBodies[2].executionId, passed: true});
      check(prefix + ' · Claude destination · no page error in the Claude cells', api.ctx.errors.length === 0, api.ctx.errors);
      teardown();

      // 4 · OpenCode, held Send: sidA captured at the tap, then the strip moves to sidB.
      const oc = await spawn({width: 428, height: 748, storeId: 'destination-oc' + suffix, claude: [claudeA], openCode: [
        ...(sub ? [{sessionId: primarySidA, title: 'Manager-Session-351', witness: witnessFor(primarySidA)}] : []),
        {sessionId: sidA, title: ocTitleA, witness: witnessFor(sidA)},
        {sessionId: sidB, title: ocTitleB, witness: witnessFor(sidB)}]});
      const ocSelect = async (sid, title, what) => {
        const chip = chipOf(oc, sid);
        chip.scrollIntoView({block: 'nearest', inline: 'nearest'}); await frames(oc);
        control(oc, prefix + ' · ' + what, chip, {minW: 40, minH: 24});
        const seen = () => requests.filter(row => row.boot === oc.bootId && row.path === '/api/opencode/manager' &&
          String(row.query || '').includes('id=' + sid)).length;
        const before = seen();
        await tap(oc, chip);
        try {
          await until(() => oc.el('title').textContent.includes(title), () => what + ' selected · ' + JSON.stringify({
            title: oc.el('title').textContent, pressed: oc.d.querySelector('#m-managers [aria-pressed="true"]')?.dataset.executionId,
            rect: chip.getBoundingClientRect().toJSON(), frame: oc.frame.getBoundingClientRect().toJSON(),
            active: oc.d.activeElement?.id, errors: oc.ctx.errors
          }), 3000);
        } catch (error) {
          await captureFailure(oc, error);
          throw error;
        }
        // The page's own state read revalidates this Manager's witness before any Send may use it.
        await until(() => seen() > before, what + ' validated by its own state read', 4000);
        await frames(oc);
      };
      await until(() => chipOf(oc, sidA) && chipOf(oc, sidB), 'the OpenCode Manager chips', 3000);
      await captureFailure(oc, 'Diagnostic trace armed before the OpenCode destination cells');
      await tap(oc, oc.el('strip-log-close'));
      if (sub) check(prefix + ' · OpenCode sub-session has a distinct root id and follows its primary in the real strip',
        sidA !== primarySidA && chipOf(oc, primarySidA)?.nextElementSibling === chipOf(oc, sidA));
      await ocSelect(sidA, ocTitleA, 'the first OpenCode Manager chip');
      const ocPill = await type(oc, 'Held OpenCode words.');
      oc.ctx.holdOcSends = 1;
      const ocSend = await sendReady(oc);
      control(oc, prefix + ' · OpenCode Send', ocSend, {minW: 40, minH: 30});
      await tap(oc, ocSend);
      await until(() => oc.ctx.ocOps.size === 1 && oc.c.state().pills[ocPill].phase === 'sending', 'the held OpenCode Send', 5000);
      const prepared = [...oc.ctx.ocOps.values()][0];
      check(prefix + ' · OpenCode destination · the tap captured the first Manager in its exact intent',
        prepared.intent.target.sessionId === sidA && prepared.intent.submitted === 'Held OpenCode words.' &&
        prepared.intent.delivery === 'steer', prepared.intent);
      await ocSelect(sidB, ocTitleB, 'the second OpenCode Manager chip');
      const ocHeld = await type(oc, 'OpenCode words after the selection moved.');
      oc.ctx.sendWaiters.shift()?.();
      await until(() => !oc.c.state().pills[ocPill], 'the held OpenCode Send acknowledged', 5000);
      check(prefix + ' · OpenCode destination · Acknowledgement clears only its own pill; one delivery to the tap\'s session',
        !oc.c.state().pills[ocPill] && oc.ctx.ocDeliveries.length === 1 &&
        oc.ctx.ocDeliveries[0].sessionId === sidA && oc.ctx.ocDeliveries[0].text === 'Held OpenCode words.' &&
        oc.c.state().pills[ocHeld].text === 'OpenCode words after the selection moved.', oc.ctx.ocDeliveries);
      matrix.push({surface: sub ? 'sub-session' : 'primary Manager', backend: 'opencode', event: 'held Send',
        sessionId: sidA, passed: true});
      // 5 · OpenCode, structure wait: capture sidA, then move to sidB while the pass runs.
      // The keyboard-up inter-cell pick also misses on main (the identical
      // diagnostic probe is retained). Under [ap:74MM8C], use Dan's ordinary
      // keyboard dismissal before choosing this cell's Manager and typing.
      if (oc.w.visualViewport.height < oc.w.innerHeight) {
        control(oc, prefix + ' · Hide keyboard before the next destination cell', oc.el('thumb'), {minW: 24, minH: 24});
        await tap(oc, oc.el('thumb'));
        await until(() => oc.w.visualViewport.height === oc.w.innerHeight && oc.d.body.dataset.thumb !== 'on',
          'the page keyboard dismissal and measured return');
      }
      await ocSelect(sidA, ocTitleA, 'the first OpenCode Manager chip again');
      const ocStruct = await type(oc, 'OpenCode structured words.');
      oc.ctx.holdStructure = true;
      control(oc, prefix + ' · OpenCode Refine…', oc.el('refine-menu'), {minW: 40, minH: 30});
      await tap(oc, oc.el('refine-menu'));
      await until(() => !oc.el('refine-choices').hidden, 'the OpenCode Refine choices', 2400);
      control(oc, prefix + ' · OpenCode Structure pass, then Send', oc.el('structure-send'), {minW: 40, minH: 30});
      await tap(oc, oc.el('structure-send'));
      await until(() => oc.ctx.structureWaiters.length === 1, 'the OpenCode structure request', 5000);
      check(prefix + ' · OpenCode destination · the structured Send waits as a waiting pill with one delivery posted',
        oc.c.state().pills[ocStruct].phase === 'waiting' && oc.ctx.ocDeliveries.length === 1);
      await ocSelect(sidB, ocTitleB, 'the second OpenCode Manager chip again');
      oc.ctx.structureReply = [];
      oc.ctx.holdStructure = false;
      oc.ctx.structureWaiters.shift()?.();
      await until(() => oc.ctx.ocDeliveries.length === 2, 'the OpenCode structured Send', 6000);
      check(prefix + ' · OpenCode destination · a selection change during a structure wait never retargets the Send',
        oc.ctx.ocDeliveries[1].sessionId === sidA && oc.ctx.ocDeliveries[1].text === 'OpenCode structured words.',
        oc.ctx.ocDeliveries[1]);
      check(prefix + ' · OpenCode destination · one operation id and one native id per delivery',
        new Set(oc.ctx.ocDeliveries.map(row => row.operationId)).size === oc.ctx.ocDeliveries.length &&
        new Set(oc.ctx.ocDeliveries.map(row => row.nativeId)).size === oc.ctx.ocDeliveries.length,
        oc.ctx.ocDeliveries);
      matrix.push({surface: sub ? 'sub-session' : 'primary Manager', backend: 'opencode', event: 'structure wait',
        sessionId: sidA, passed: true});
      // 6 · OpenCode has no native-process reconnect route. Recover its service
      // connection after an execute reply was lost, then explicitly retry the
      // retained pill through validate/intent. The saved ACK must prevent a
      // second execute or semantic delivery even after selection changes.
      await until(() => !oc.c.state().pills[ocStruct], 'the structured OpenCode ACK');
      await ocSelect(sidA, ocTitleA, 'the first OpenCode Manager before its service gap');
      const ocGap = await type(oc, 'Words delivered before the service connection broke.');
      oc.ctx.loseOcReply = true;
      await tap(oc, await sendReady(oc));
      await until(() => oc.ctx.ocReplyWaiters.length === 1, 'the execute reply lost after native delivery');
      const gapId = oc.c.state().pills[ocGap].sendId, gapRecord = clone(oc.ctx.ocOps.get(gapId));
      await ocSelect(sidB, ocTitleB, 'the other OpenCode Manager during the service gap');
      const laterOc = await type(oc, 'Later words during the OpenCode service gap.');
      oc.ctx.ocReplyWaiters.shift()();
      await until(() => oc.c.state().pills[ocGap]?.phase === 'failed', 'the failed OpenCode reply');
      check(prefix + ' · OpenCode reconnect · failed reply keeps exact words, retained id and captured session',
        oc.c.state().pills[ocGap]?.text === gapRecord.intent.original &&
        oc.c.state().pills[ocGap].sendId === gapId && oc.c.state().pills[ocGap].to.sessionId === sidA);
      const postsBeforeRetry = requests.filter(row => row.boot === oc.bootId && row.method === 'POST' && row.path === '/api/opencode/send').length;
      const retryChip = chip(oc, ocGap);
      control(oc, prefix + ' · the retained OpenCode pill', retryChip, {minW: 24, minH: 24});
      await tap(oc, retryChip);
      await tap(oc, await sendReady(oc));
      await until(() => !oc.c.state().pills[ocGap], 'the retained OpenCode receipt acknowledged after reconnect');
      check(prefix + ' · OpenCode reconnect · service recovery reuses the exact intent and its saved native id',
        JSON.stringify(oc.ctx.ocOps.get(gapId).intent) === JSON.stringify(gapRecord.intent) &&
        oc.ctx.ocOps.get(gapId).nativeId === gapRecord.nativeId);
      check(prefix + ' · OpenCode reconnect · repeated preparation reads its ACK without another execute or semantic delivery',
        requests.filter(row => row.boot === oc.bootId && row.method === 'POST' && row.path === '/api/opencode/send').length === postsBeforeRetry &&
        oc.ctx.ocDeliveries.filter(row => row.operationId === gapId).length === 1 &&
        oc.ctx.ocDeliveries.find(row => row.operationId === gapId).sessionId === sidA &&
        oc.ctx.ocDeliveries.find(row => row.operationId === gapId).text === gapRecord.intent.submitted);
      check(prefix + ' · OpenCode reconnect · the earlier acknowledgement never clears later words on their fresh pill',
        oc.c.state().pills[laterOc]?.text === 'Later words during the OpenCode service gap.' &&
        chipOf(oc, sidB)?.getAttribute('aria-pressed') === 'true');
      matrix.push({surface: sub ? 'sub-session' : 'primary Manager', backend: 'opencode', event: 'reconnect mid-Send',
        sessionId: sidA, retainedId: gapId, passed: true});
      check(prefix + ' · OpenCode destination · no page error in the OpenCode cells', oc.ctx.errors.length === 0, oc.ctx.errors);
      teardown();
    };

    // ---- 12 · The current Reply surface owns its pending marker and recoverable words. No old Reply record
    // is imported and no main-strip chip is fabricated. Reopen through the real turn, write blocks, refuse an
    // acknowledgement, reload, then explicitly retry through the actual Claude adapter with the retained id.
    const replyCoreRecovery = async width => {
      const prefix = width + ' px · Reply core recovery', storeId = 'reply-recovery-' + width;
      let api = await spawn({width, height: 748, storeId});
      await choose(api);
      const opener = surface => [...surface.d.querySelectorAll('.m-head .m-reply:not([hidden])')].at(-1);
      await until(() => opener(api), 'the actual turn Reply control');
      control(api, prefix + ' · turn Reply', opener(api), {minW: 24, minH: 24});
      await tap(api, opener(api));
      const box = () => api.d.querySelector('.opc-reply textarea');
      const button = selector => api.d.querySelector('.opc-reply ' + selector);
      await until(() => box(), 'the current Reply instruction');
      const replyBox = api.c.state().stack.at(-1), instructionId = api.c.state().shown[replyBox];
      const request = 'Reply agent, give one emoji.', words = 'Keep these Reply words. ' + request;
      box().value = words;
      box().dispatchEvent(new api.w.Event('input', {bubbles: true}));
      await until(() => api.c.state().pills[instructionId]?.text === words, 'the real Reply input event');
      await tap(api, button('.opc-reply-close'));
      check(prefix + ' · the turn has its real pending marker, without a main-strip Reply chip',
        opener(api).dataset.waiting === 'true' && !api.d.querySelector('#m-drafts [data-reply]'));
      check(prefix + ' · closed Reply words live in their own pill and the one snapshot',
        api.c.state().pills[instructionId]?.text === words &&
        JSON.parse(api.store.get(KEY)).snapshot.pills.find(p => p.id === instructionId)?.text === words &&
        api.el('draft').value === '');
      api = await spawn({width, height: 748, storeId});
      await choose(api);
      await until(() => opener(api)?.dataset.waiting === 'true', 'the restored turn pending marker');
      await tap(api, opener(api));
      await until(() => box()?.value === words, 'Reply reopening its own words after reload');
      check(prefix + ' · reload starts no writer or Send and reopens the exact current-surface words',
        api.ctx.writerBodies.length === 0 && api.ctx.sendBodies.length === 0 &&
        api.c.state().shown[replyBox] === instructionId && box().value === words);
      api.ctx.writerReplies.push('<<<NOTE-BLOCK>>>\n<<<REPLY-WORDS>>>\n### Your words\n<<<REPLY-DRAFT>>>\n' +
        JSON.stringify([words]) + '\n<<<REPLY-FEEDBACK>>>\n' + JSON.stringify({request, answer: '👍'}));
      control(api, prefix + ' · Short writer', button('.opc-note-save'), {minW: 40, minH: 30});
      await tap(api, button('.opc-note-save'));
      await until(() => button('.opc-note-picker-ok'), 'the real Reply block picker');
      check(prefix + ' · writer completion keeps the instruction owner and checks both words-only blocks',
        api.c.state().pills[instructionId]?.text === words &&
        [...api.d.querySelectorAll('.opc-reply .opc-note-picker-list input')].length === 2 &&
        [...api.d.querySelectorAll('.opc-reply .opc-note-picker-list input')].every(tick => tick.checked) &&
        api.ctx.sendBodies.length === 0);
      await tap(api, button('.opc-note-picker-ok'));
      await until(() => !button('.opc-note-picker'), 'the chosen words-only blocks');
      check(prefix + ' · feedback is an ordinary core words block, not a new Send field',
        Object.values(api.c.state().pills).some(p => p.box === replyBox && p.meta?.kind === 'words' && p.text === '👍'));
      api.ctx.corruptNext = {durable: false};
      control(api, prefix + ' · joined Reply Send', button('.opc-note-save'), {minW: 40, minH: 30});
      await tap(api, button('.opc-note-save'));
      await until(() => api.ctx.sendBodies.length === 1 &&
        Object.values(api.c.state().pills).some(p => p.box === replyBox && p.phase === 'failed'), 'the refused Reply acknowledgement');
      const body = api.ctx.sendBodies[0], failedPill = Object.values(api.c.state().pills).find(p => p.box === replyBox && p.sendId === body.messageUuid);
      checkClaudeBody(prefix + ' · actual adapter request', body);
      check(prefix + ' · exact source and supplied emoji join once, with no carrier or generated summary',
        body.submitted === words + '\n\n---\n\n👍' && !body.submitted.includes('<<<'));
      check(prefix + ' · a mismatched acknowledgement keeps Reply words, id and captured destination',
        failedPill?.phase === 'failed' && failedPill.text === body.original && failedPill.sendId === body.messageUuid &&
        failedPill.to.target.session === 'claude:' + body.executionId);
      api = await spawn({width, height: 748, storeId});
      await choose(api);
      await until(() => opener(api)?.dataset.waiting === 'true', 'the failed Reply marker after reload');
      await tap(api, opener(api));
      await until(() => box(), 'the failed Reply view');
      const kept = api.c.state().pills[failedPill.id], failedChip = button('.dr-chip[data-id="' + failedPill.id + '"]');
      control(api, prefix + ' · failed Reply pill', failedChip, {minW: 24, minH: 24});
      await tap(api, failedChip);
      check(prefix + ' · failed Reply reload keeps its own recoverable words and starts nothing',
        box().value === body.original && kept.sendId === body.messageUuid && api.ctx.sendBodies.length === 0);
      await tap(api, button('.opc-note-save'));
      await until(() => !api.c.state().pills[failedPill.id], 'the explicit retained-id Reply acknowledgement');
      check(prefix + ' · explicit Reply retry reuses its exact id, words and destination',
        api.ctx.sendBodies.length === 1 &&
        JSON.stringify(claudeFields(api.ctx.sendBodies[0])) === JSON.stringify(claudeFields(body)));
      check(prefix + ' · exact ACK removes its accounted source and records one semantic delivery',
        !api.c.state().pills[instructionId] && ledger.get(body.messageUuid).deliveries === 1);
      check(prefix + ' · no page error in current Reply recovery', api.ctx.errors.length === 0, api.ctx.errors);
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
      await selectionSavesWords();
      await destinationMatrix();
      await destinationMatrix(true);
      check('all twelve destination cells completed through the actual page adapters',
        matrix.length === 12 && new Set(matrix.map(row => [row.surface, row.backend, row.event].join(' / '))).size === 12, matrix);
      await replyCoreRecovery(428);
      await replyCoreRecovery(375);
    } finally {
      teardown();
    }

    check('only the declared inert routes were used (no live provider, host or process)',
      requests.every(row => row.external || row.method !== 'POST' || ['/api/dictation', '/api/claude/send', '/api/claude/reconnect',
        '/api/opencode/intent', '/api/opencode/send', '/api/note-writer'].includes(row.path)),
      requests.filter(row => !(row.external || row.method !== 'POST' || ['/api/dictation', '/api/claude/send', '/api/claude/reconnect',
        '/api/opencode/intent', '/api/opencode/send', '/api/note-writer'].includes(row.path))));
    check('no page script threw an uncaught error', errors.length === 0, errors);
    deliveries = [...ledger.values()].map(entry => ({id: entry.record.message_uuid, deliveries: entry.deliveries,
      posts: entry.posts, words: entry.record.submitted}));
  } catch (error) {
    checks.push({name: 'FIXTURE · ' + (error.stack || String(error)), passed: false});
  }

  const failed = checks.filter(entry => !entry.passed).length;
  const results = document.getElementById('results');
  results.textContent = JSON.stringify({checks, passed: checks.length - failed, failed, observations, errors, requests, passes,
    deliveries, matrix, failureDiagnostics, scripts: discovered.scripts, styles: discovered.styles,
    evidence: 'Complete actual m.html in a same-origin frame at CDP device metrics with trusted touches; inert dictation, ' +
      'provider and transport; a fixture-native Claude receipt ledger stands in for the durable native receipt store, ' +
      'and closed models of the Claude reconnect and OpenCode intent/execute/receipt routes stand in for those durable ' +
      'owners. Not a live provider, native host, process or physical-device proof.'}, null, 2);
  document.body.dataset.testPassed = String(checks.length > 0 && failed === 0);
})();
