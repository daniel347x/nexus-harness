/* U28 actual-page fixture support. Reuses C13's exact loader and desktop adapter
 * without running an inherited scenario or editing either shared fixture.
 * Only inert IO, storage, input delivery and passive observations live here.
 */
(() => {
  'use strict';
  const H = ConversationHarness;
  const clone = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  let fixtureSource;
  async function loaders(doc = document) {
    fixtureSource ||= await (await fetch('conversation-harness-browser.js')).text();
    const first = fixtureSource.indexOf('  const scenario=');
    const prefixEnd = fixtureSource.indexOf('  async function measureConversationWindow()');
    const mount = fixtureSource.indexOf('  async function mountConversationShell(');
    const mountEnd = fixtureSource.indexOf('  async function checkMessageDoubleTap()');
    if (first < 0 || prefixEnd < first || mount < prefixEnd || mountEnd < mount)
      throw Error('The existing C13 loader/desktop adapter seam is unavailable');
    return new Function('document', fixtureSource.slice(first, prefixEnd) +
      fixtureSource.slice(mount, mountEnd) +
      '\nreturn {mountConversationShell,loadActualPage,until,sleep,errors,timings};')(doc);
  }
  const must = (condition, message, detail) => {
    if (!condition) throw Object.assign(Error(message), {detail});
  };
  const frame = w => new Promise(resolve => w.requestAnimationFrame(resolve));
  async function frames(w = window, count = 2) {
    for (let i = 0; i < count; i++) await frame(w);
  }
  function managerPeer() {
    const sample = H.makeScaleFixture({source:'host-stored', rows:531, seed:'u28-peer-v1'});
    const uuid = '55555555-5555-4555-8555-555555555555';
    sample.sessionKey = 'claude:cc-' + uuid;
    sample.viewId = 'host-stored:' + sample.sessionKey;
    Object.assign(sample.descriptor, {uuid, executionId:'cc-' + uuid,
      sessionRef:'u28_peer_session'.padEnd(32, 'p'), scopeRef:'u28_peer_scope'.padEnd(32, 's'),
      targetRef:'u28_peer_target'.padEnd(32, 't'), title:'Manager-Session-902',
      sessionLabel:'Manager-Session-902', createdAt:1792401000});
    sample.descriptor.scopes = [{label:'main', scopeRef:sample.descriptor.scopeRef}];
    for (const event of sample.events) {
      event.uuid = 'peer_' + event.uuid;
      event.recordRef = 'peer_' + event.recordRef;
      if (event.star) event.star.key = 'item:' + sample.sessionKey + '@' + event.uuid;
      for (const call of event.calls || []) if (call.star)
        call.star.key = 'item:' + sample.sessionKey + '@' + event.uuid + '/' + call.id;
    }
    return sample;
  }
  function instrument(models, counts, patches) {
    return (w, source) => {
      if (!/(?:^|\/)conversation\.js$/.test(source)) return;
      const factory = w.opcConversation;
      w.opcConversation = {...factory, createConversation(config) {
        const model = factory.createConversation(config);
        models.push(model);
        model.subscribe(patch => patches.push({phase:patch.phase, mode:patch.mode,
          remove:clone(patch.remove), coverage:clone(patch.coverage)}));
        return {...model,
          open(...args) { counts.open++; return model.open(...args); },
          close(...args) { counts.close++; return model.close(...args); },
          resync(...args) { counts.resync++; return model.resync(...args); }};
      }};
    };
  }
  async function create({rows = 1290, libraryCount = 32, prepare} = {}) {
    const samples = H.SOURCES.map(source => H.makeScaleFixture({source, rows, seed:'u28-desktop-v1'}));
    prepare?.(samples);
    const library = await H.makeLibraryFixture({count:libraryCount, fixture:samples[0]});
    const primary = H.makeReader({fixtures:samples, library, origin:location.origin});
    const peerWire = H.makeReader({fixtures:[managerPeer()], origin:location.origin});
    const peer = peerWire.datasets.get('host-stored');
    primary.datasets.set('u28-peer', peer);
    const actors = [], extraErrors = [], fixtureRequests = [];
    let mail = {epoch:'u28-mail', revision:0, selection:null};
    const actorForPeer = (query, body) => query.targetRef === peer.descriptor.targetRef ||
      query.sessionRef === peer.descriptor.sessionRef || query.executionId === peer.descriptor.executionId ||
      query.sessionKey === peer.sessionKey || body?.targetRef === peer.descriptor.targetRef;
    const reader = {...primary, actor(host, tab) {
      return {fetch:(input, options = {}) => {
        const url = new URL(String(input), location.href);
        const query = Object.fromEntries(url.searchParams), body = options.body ? JSON.parse(options.body) : null;
        const answer = (data, status = 200) => {
          fixtureRequests.push({host, tab, path:url.pathname, query, method:options.method || 'GET',
            body, at:Date.now(), reply:clone(data), status});
          return Promise.resolve(new Response(JSON.stringify(data), {status}));
        };
        if (['/api/backup/status', '/api/history/trimmed', '/api/standing-agents',
          '/api/read-aloud/settings'].includes(url.pathname))
          return answer({schemaVersion:1, status:'missing',
            error:'This optional fixture surface is unavailable'}, 404);
        if (url.pathname === '/api/history/programs')
          return answer({schemaVersion:1, backend:'history',
            status:'empty', units:[], claude:[], opencode:[], hasMore:false});
        if (url.pathname === '/api/history/sessions' && query.keys) {
          const data = samples.find(sample => sample.source === 'history' && sample.sessionKey === query.keys);
          return answer({schemaVersion:1, backend:'history',
            claude:data ? [data.descriptor] : [], opencode:[], missing:data ? [] : [query.keys]});
        }
        if (url.pathname === '/api/claude/inspect') {
          const data = [...primary.datasets.values()].find(sample =>
            sample.events.some(event => event.calls?.some(call => call.callRef === body.callRef)));
          const event = data?.events.find(event => event.calls?.some(call => call.callRef === body.callRef));
          const call = event?.calls.find(call => call.callRef === body.callRef), row = data?.descriptor;
          must(call, 'The inert Inspect address belongs to a fixture call');
          const identity = {storeRef:row.storeRef, sessionRef:row.sessionRef, scopeRef:row.scopeRef,
            leafRef:null, recordRef:event.recordRef, sessionUuid:row.uuid, scope:'main',
            leafUuid:null, recordUuid:event.uuid, recordHash:'f'.repeat(64), blockIndex:call.block,
            callId:call.id, callRef:call.callRef, fileEpoch:body.fileEpoch};
          mail = {schemaVersion:1, backend:'claude', epoch:mail.epoch, revision:mail.revision + 1,
            selection:{...body, source:'host', identity, toolName:call.name,
              workspaceName:'U28 inert workspace', sessionTitle:row.title}};
          return answer(mail);
        }
        if (url.pathname === '/api/tool-selection') return answer(mail);
        if (url.pathname === '/api/tool-selection/clear') {
          if (body.epoch === mail.epoch && body.revision === mail.revision)
            mail = {...mail, revision:mail.revision + 1, selection:null};
          return answer(mail);
        }
        if (url.pathname === '/api/tool-record') {
          const selection = mail.selection;
          must(selection, 'The inert snapshot belongs to the selected fixture call');
          const input = '{"path":"/fixture/u28"}', output = 'Exact stored U28 tool output.';
          return answer({schemaVersion:1, backend:'claude', epoch:mail.epoch, revision:mail.revision,
            selection, identity:selection.identity, provenance:'host-durable-feed',
            snapshot:{schemaVersion:1, backend:'claude', callRef:selection.callRef,
              fileEpoch:selection.fileEpoch, provenance:'host-durable-feed', live:false,
              terminal:true, inputFinal:true, status:'completed', input, output,
              inputAvailability:'stored', outputAvailability:'stored',
              inputBytes:H.bytes(input), outputBytes:H.bytes(output)}});
        }
        const wire = actorForPeer(query, body) ? peerWire : primary;
        return wire.actor(host, tab).fetch(input, options).then(async response => {
          // The shared C13 pinned-page actor omits the ordinary complete status.
          // The real desktop validator requires it. Supply that wire fact here,
          // without touching the shared fixture or replacing any validator.
          if (response.ok && url.pathname === '/api/claude/events' && query.targetRef && query.leafRef) {
            const data = await response.json();
            if (!data.status) data.status = 'complete';
            const record = wire.requests.findLast(request => request.host === host && request.tab === tab &&
              request.path === url.pathname && request.query.leafRef === query.leafRef);
            if (record) record.reply = clone(data);
            return new Response(JSON.stringify(data), {status:response.status});
          }
          return response;
        });
      }};
    }};
    const world = {
      reader, primary, peerWire, peer, samples, actors, extraErrors,
      get requests() { return [...primary.requests, ...peerWire.requests, ...fixtureRequests].sort((a, b) => a.at - b.at); },
      get errors() {
        return [...extraErrors, ...actors.flatMap(actor => actor.u28.loader.errors),
          ...[...primary.requests, ...peerWire.requests].filter(request =>
            /FixtureProtocolError/.test(request.error || '')).map(request => request.error)];
      },
      async mount(id, {doc = document, storage = H.makeStorage(), hidden = false} = {}) {
        if (hidden) storage.setItem('pane_hidden_panes_v1', JSON.stringify(['conversation']));
        const loader = await loaders(doc), models = [], counts = {open:0, close:0, resync:0}, patches = [];
        const actor = await loader.mountConversationShell({device:'desktop', id, reader, storage,
          onAsset:instrument(models, counts, patches)});
        actor.u28 = {loader, models, counts, patches, storage, get model() { return models[0]; }};
        actors.push(actor);
        await loader.until(() => !actor.api.state.inventoryBusy && !actor.api.state.ocBusy,
          'the initial inventory actors');
        pause(actor);
        return actor;
      },
      async reloadFrame(actor) {
        const loader = actor.u28.loader, models = [], patches = [], counts = {open:0, close:0, resync:0};
        let api;
        const view = await loader.loadActualPage(actor.editor.d.getElementById('claude-sessions-frame'),
          'sessions.html', {reader, storage:actor.storage, host:'desktop', tab:actor.id,
            observe:value => api = value, onAsset:instrument(models, counts, patches)});
        await loader.until(() => api, 'the reloaded actual sessions facade');
        const replacement = {id:actor.id, device:'desktop', frame:actor.frame, w:view.w, d:view.d,
          api, editor:actor.editor, storage:actor.storage, dispose:() => {
            view.disconnect(); actor.dispose();
          }};
        replacement.u28 = {loader, models, counts, patches, storage:actor.storage, get model() { return models[0]; }};
        actors.splice(actors.indexOf(actor), 1, replacement);
        pause(replacement);
        return replacement;
      },
      async open(actor, source = 'host-stored', {full = false, manager = false} = {}) {
        await actor.dispatch({type:'open', source});
        if (manager) await actor.api.browse(actor.api.state.session, actor.api.state.scope, null, {readOnly:false});
        if (manager) {
          actor.api.state.viewOnly = null;
          const row = managerButton(actor, actor.api.state.session);
          must(row, 'The actual Programs conversation control is mounted');
          await press(row);
        }
        if (full) {
          await actor.api.toFirst();
          await actor.api.latest();
        }
        pause(actor);
        return capture(actor);
      },
      async settled(actor) {
        await actor.u28.loader.until(() => !actor.api.state.loading && !actor.api.state.navPending &&
          !actor.api.state.edgeBusy && !actor.api.conversationSnapshot().renewal,
        'the actual model and navigation to settle', 4000);
        await frames(actor.w);
        pause(actor);
      },
      renew(source) {
        primary.renew(source);
        const data = primary.datasets.get(source);
        if (data.descriptor.backend === 'claude') {
          data.descriptor.sessionRef += '_fresh';
          data.descriptor.scopeRef += '_fresh';
          data.descriptor.scopes = data.descriptor.scopes.map(scope => ({...scope, scopeRef:scope.scopeRef + '_fresh'}));
        }
        return data;
      },
      dispose() {
        for (const actor of actors) actor.dispose();
      },
    };
    return world;
  }
  function pause(actor) {
    // Fixture scheduling inputs only: keep independent side lanes out of a
    // measured operation. The poll tests explicitly make their conversation due.
    const state = actor.api.state;
    for (const key of ['nextPoll', 'inventoryNextPoll', 'ocNextPoll', 'hostActivityNextPoll',
      'ocActivityNextPoll', 'ocManagerNextPoll', 'childNextPoll', 'glanceNextPoll'])
      state[key] = Number.MAX_SAFE_INTEGER;
    state.cards.nextPoll = state.cards.progressNextPoll = Number.MAX_SAFE_INTEGER;
  }
  function capture(actor) {
    const run = actor.api.conversationSnapshot(), viewport = actor.d.getElementById('history-viewport');
    const editor = actor.editor.w.eval('({backend:state.backend,claudeTarget:state.claudeTarget,' +
      'ocManagerTarget:state.ocManagerTarget,targetRevision:state.targetRevision})');
    return {
      model:actor.u28.model, modelId:run.modelId, viewId:run.viewId, binding:clone(run.binding),
      coverage:clone(run.coverage), accounting:clone(run.accounting), follow:clone(run.follow),
      reading:clone(run.reading), scroll:viewport.scrollTop, counts:{...actor.u28.counts},
      patchAt:actor.u28.patches.length, editor:clone(editor),
      draft:actor.editor.d.getElementById('transcript').value,
      active:actor.editor.d.activeElement,
      rows:Array.from(run.order, key => {
        const record = actor.u28.model.lookupRow(key);
        return {key, uuid:record.event.uuid, seq:record.seq, text:record.event.text,
          node:actor.api.state.rows.get(key)?.node};
      }),
    };
  }
  function retained(actor, before, {pending = false, reading = false, exactBytes = false} = {}) {
    const after = capture(actor), run = actor.api.conversationSnapshot();
    const lost = before.rows.filter(row => !actor.u28.model.lookupRow(row.key));
    const changed = before.rows.filter(row => actor.api.state.rows.get(row.key)?.node !== row.node ||
      !row.node?.isConnected);
    const detail = {beforeRows:before.rows.length, afterRows:after.rows.length,
      lost:lost.slice(0, 6).map(row => row.key), changedNodes:changed.slice(0, 6).map(row => row.key),
      beforeCoverage:before.coverage, afterCoverage:after.coverage,
      beforeCounts:before.counts, afterCounts:after.counts};
    must(after.model === before.model && after.modelId === before.modelId && after.viewId === before.viewId,
      'The existing model and view identity stay attached', detail);
    must(!lost.length && !changed.length, 'Every previously resident row and node stays loaded', detail);
    must(after.counts.open === before.counts.open && after.counts.close === before.counts.close,
      'In-place work never closes or opens the model', detail);
    must(!actor.u28.patches.slice(before.patchAt).some(patch => patch.phase === 'close'),
      'No blank close is published', detail);
    must(run.coverage.lo <= before.coverage.lo && run.coverage.hi >= before.coverage.hi,
      'The retained range is not replaced by a fresh window', detail);
    must(run.accounting.residentRows === run.order.length && run.accounting.residentBytes > 0,
      'The one model still accounts for its full resident range', detail);
    if (exactBytes) must(after.accounting.residentBytes === before.accounting.residentBytes,
      'Unchanged payload bytes remain accounted', detail);
    if (pending) must(JSON.stringify(after.follow) === JSON.stringify(before.follow) &&
      JSON.stringify(after.coverage) === JSON.stringify(before.coverage),
    'Pending renewal keeps coverage and the paused or Following choice', detail);
    if (reading) must(Math.abs(after.scroll - before.scroll) <= 1,
      'Pending or failed renewal keeps the reading place', {...detail, before:before.scroll, after:after.scroll});
    return detail;
  }
  function managerButton(actor, row) {
    const token = row.executionId || row.uuid || row.id;
    const open = [...actor.d.querySelectorAll('.session-open')].find(node =>
      String(node.dataset.anchor).includes(token));
    return open?.closest('.session-item')?.querySelector('.session-conversation');
  }
  async function chooseFamily(actor, row) {
    const name = actor.d.getElementById('history-session-name');
    await press(name);
    const menu = actor.d.getElementById('history-manager-family');
    const identity = actor.api.identityOf(row);
    // The actual title/label is used as input only; identity must agree with the
    // resulting opened view. This does not depend on P1's new dataset field.
    const button = [...menu.children].find(node =>
      node.dataset.identity === identity || node.textContent === (row.sessionLabel || row.title));
    must(button, 'The real family menu offers the requested member');
    await press(button);
    await actor.u28.loader.until(() => actor.api.identityOf(actor.api.state.session) === identity &&
      !actor.api.state.loading, 'the real family choice');
    return actor.api.state.session;
  }
  let token = 0;
  async function input(kind, value) {
    const id = ++token;
    window[kind + 'Request'] = {...value, token:id};
    const {until} = await loaders();
    await until(() => window[kind + 'Applied'] === id, 'trusted ' + kind + ' input', 2000);
  }
  async function press(node) {
    must(node?.isConnected, 'The actual trusted press target is connected');
    node.scrollIntoView({block:'nearest'});
    let w = node.ownerDocument.defaultView;
    while (w.frameElement) { w.frameElement.scrollIntoView({block:'nearest'}); w = w.parent; }
    await frames(window, 1);
    let box = node.getBoundingClientRect(), x = box.left + box.width / 2, y = box.top + box.height / 2;
    w = node.ownerDocument.defaultView;
    while (w !== window && w.frameElement) {
      box = w.frameElement.getBoundingClientRect(); x += box.left; y += box.top; w = w.parent;
    }
    for (const action of ['move', 'press', 'release']) await input('mouse', {action, x, y});
  }
  const held = (world, id) => [...world.primary.pending.values()].find(value => value.request.rule === id);
  async function reconnectHeld(world, actor, id, {pending, success, control = false} = {}) {
    world.primary.plan({id, tab:actor.id, hold:true, ignoreAbort:true, match:request =>
      request.path === '/api/conversation/binding' ||
      /^\/api\/(?:claude|opencode|history)\/events$/.test(request.path) && !request.query.lean});
    let operation;
    if (control) {
      actor.d.getElementById('ribbon-reconnect').click();
      operation = actor.u28.loader.until(() => !actor.api.state.reconnecting,
        'the actual ribbon Reconnect to finish', 4000);
    } else operation = actor.api.reconnect();
    try {
      await actor.u28.loader.until(() => held(world, id), 'the real Reconnect request is held');
      await pending?.();
      world.primary.release(id);
      await operation;
      await world.settled(actor);
      await success?.();
    } finally {
      if (held(world, id)) world.primary.release(id);
      await operation;
    }
  }
  function showTurn(actor, seq, {uuid, epoch} = {}) {
    const resident = actor.api.state.rows.values().next().value;
    const turn = actor.api.turnAt(resident.node);
    must(turn, 'The actual turn producer supplies its own descriptor');
    return {...turn, seq, uuid:uuid === undefined ? null : uuid,
      ...(epoch === undefined ? {} : {epoch}), readOnly:true};
  }
  function report(checks, observations = {}) {
    const result = {passed:checks.filter(check => check.passed).length,
      failed:checks.filter(check => !check.passed).length, checks, ...observations};
    document.getElementById('results').textContent = JSON.stringify(result, null, 2);
    document.body.dataset.testPassed = String(checks.length > 0 && result.failed === 0);
    return result;
  }
  globalThis.U28 = {H, clone, loaders, must, frames, create, pause, capture, retained,
    managerButton, chooseFamily, press, input, held, reconnectHeld, showTurn, report};
})();
