/* Actual U41 editor/frame pages with inert route actors and passive observations.
 * The bridge, window messages, validation and Send owners are never replaced.
 */
(() => {
  'use strict';
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const frames = async (count = 2) => {
    for (let i = 0; i < count; i++) await new Promise(resolve => {
      if (!document.hidden) return requestAnimationFrame(resolve);
      // A second headless tab can hide the harness. Drain a browser task rather
      // than awaiting a paint that a hidden document is not promised to receive.
      const channel = new MessageChannel();
      channel.port1.onmessage = () => { channel.port1.close(); channel.port2.close(); resolve(); };
      channel.port2.postMessage(null);
    });
  };
  async function until(predicate, what) {
    for (const end = Date.now() + 8000; Date.now() < end; await sleep(10)) {
      if (predicate()) return;
    }
    throw Error('Fixture observation did not settle: ' + what);
  }
  const safe = source => source.replace(/<\/script/gi, '<\\/script');
  const scripts = sources => sources.map(source => '<script>' + safe(source) + '<\/script>').join('');
  const ref = letter => letter.repeat(32);
  function manager(letter, number) {
    const n = number === 410 ? '1' : '2';
    const uuid = n.repeat(8) + '-' + n.repeat(4) + '-4' + n.repeat(3) + '-8' +
      n.repeat(3) + '-' + n.repeat(12);
    return {schemaVersion:1, backend:'claude', source:'host', role:'Manager', displayRole:'manager',
      uuid, executionId:'cc-' + uuid, generation:1, targetRef:ref(letter),
      sessionRef:ref(letter.toLowerCase()), storeRef:ref('s'), scopeRef:ref('m'),
      leafRef:ref('l'), fileEpoch:ref('e'), leafUuid:null, contextIdentity:null, scope:'main',
      title:'Manager-Session-' + number, sessionLabel:'Manager-Session-' + number,
      cwd:'/fixture/manager-sessions', createdAt:1792000000 + number, lifecycle:'live', state:'ready',
      capabilities:{history:true, nativeInput:true, controls:true, reconnect:true},
      scopes:[{label:'main', scopeRef:ref('m')}]};
  }
  function authority(row) {
    const targetInfo = {...row, status:'authority', leafRef:null, fileEpoch:null,
      leafUuid:null, contextIdentity:null};
    return {schemaVersion:1, backend:'claude', source:'host', status:'authority',
      targetRef:row.targetRef, sessionRef:row.sessionRef, scopeRef:row.scopeRef,
      executionId:row.executionId, generation:row.generation, role:row.role, targetInfo};
  }
  async function create() {
    const base = new URL('../static/', location.href);
    const names = ['index.html', 'sessions.html', 'sessions.css', 'conversation-reader.js',
      'refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js',
      'refine-view.js', 'opencode-manager.js', 'browser-storage.js', 'drafts.js',
      'manager-order.js', 'older-manager.js', 'app.js', 'conversation-row.js',
      'conversation.js', 'conversation-rounds.js', 'conversation-presenter.js',
      'conversation-presenter.css', 'conversation-selection.js', 'tool-reading.js',
      'sessions.js'];
    const assets = Object.fromEntries(await Promise.all(names.map(async name => {
      const reply = await fetch(new URL(name, base));
      if (!reply.ok) throw Error('Fixture asset is unavailable: ' + name);
      return [name, await reply.text()];
    })));
    const sharedBase = new URL('../../chrome-extension/codenomad-session-watcher/', base);
    for (const name of ['tool-record-text.js', 'tool-preview-core.js']) {
      const reply = await fetch(new URL(name, sharedBase));
      if (!reply.ok) throw Error('Fixture shared asset is unavailable: ' + name);
      assets[name] = await reply.text();
    }
    const A = manager('A', 410), B = manager('B', 411);
    const world = {A, B, rows:[A, B], stores:new Map(), traces:[], errors:[], posts:[],
      receipts:new Map(), holds:[], confirms:0, sequence:0, clicks:[], pages:[]};
    world.emit = (owner, event, detail = {}) => {
      const row = {sequence:++world.sequence, at:performance.now(), owner, event, ...detail};
      world.traces.push(row); return row;
    };
    world.hold = match => {
      let release, entered;
      const gate = {match, used:false, entered:new Promise(resolve => { entered = resolve; }),
        waiting:new Promise(resolve => { release = resolve; }), release:answer => release(answer),
        mark:request => entered(request)};
      world.holds.push(gate); return gate;
    };
    const rowFor = query => world.rows.find(row => row.targetRef === query.targetRef ||
      row.sessionRef === query.sessionRef || row.executionId === query.executionId);
    const env = value => ({schemaVersion:1, backend:'claude', ...value});
    world.transport = async (owner, kind, input, options = {}) => {
      const url = new URL(String(input), location.href), query = Object.fromEntries(url.searchParams);
      const request = {path:url.pathname, query, method:options.method || 'GET',
        body:options.body ? JSON.parse(options.body) : null, kind, owner};
      world.emit(owner, 'request', {...request, body:undefined});
      const gate = world.holds.find(gate => !gate.used && gate.match(request));
      let override;
      if (gate) {
        gate.used = true; gate.request = request; gate.mark(request);
        override = await gate.waiting; // Only the endpoint actor waits; validation remains real.
      }
      const row = rowFor(query);
      let data, status = 200;
      if (override) { data = override.data; status = override.status || 200; }
      else if (url.pathname === '/api/claude/sessions')
        data = env({sessions:world.rows, status:'complete', hasMore:false});
      else if (url.pathname === '/api/claude/target') {
        if (!row) throw Error('Fixture authority target is not modelled');
        data = authority(row);
      } else if (url.pathname === '/api/claude/events') {
        if (!row) throw Error('Fixture conversation target is not modelled');
        const events = Array.from({length:531}, (_, seq) => ({seq, recordRef:'record-' + seq,
          uuid:row.uuid + '-message-' + seq, kind:seq % 2 ? 'assistant' : 'user',
          status:'stored', scope:'main', calls:[],
          text:'U41 ' + row.title + ' conversation row ' + seq + '\n\n' +
            'A complete inert conversation paragraph. '.repeat(4)})).slice(-80);
        data = env({...row, status:'complete', change:'snapshot', events, eventUpdates:[],
          hasMore:false, nextCursor:null, deltaCursor:ref('d'), branches:[], traces:[],
          diagnostics:[], targetInfo:row, liveState:{state:'ready', primary_turn_open:false}});
      } else if (url.pathname === '/api/claude/state') {
        if (!row) throw Error('Fixture Manager state is not modelled');
        data = env({...row, liveState:{state:'ready', native_session_state:'idle',
          primary_turn_open:false, pending_message_uuids:[], settings_unverified:false}});
      } else if (url.pathname === '/api/claude/send') {
        const body = request.body, destination = world.rows.find(row => row.targetRef === body.targetRef);
        if (!destination) throw Error('Fixture Send target is not modelled');
        const receipt = {execution_id:destination.executionId, generation:destination.generation,
          message_uuid:body.messageUuid, original:body.original, submitted:body.submitted,
          durable:true, acknowledged:true, status:'acknowledged'};
        world.posts.push({owner, ...request}); world.receipts.set(body.messageUuid, receipt);
        world.emit(owner, 'send', {targetRef:body.targetRef, executionId:body.executionId});
        data = env({...destination, receipt});
      } else if (url.pathname === '/api/claude/receipt')
        data = env({...row, receipt:world.receipts.get(query.messageUuid) || null});
      else if (url.pathname === '/api/claude/turns') data = env({turnFacts:null});
      else if (url.pathname === '/api/claude/subagents')
        data = env({sessions:[], status:'complete', hasMore:false});
      else if (url.pathname === '/api/opencode/programs' || url.pathname === '/api/opencode/activity')
        data = {schemaVersion:1, backend:'opencode', sessions:[], active:[], status:'complete', observedAt:Date.now() / 1000};
      else if (url.pathname === '/api/pins') data = {schemaVersion:1, pins:{}};
      else if (url.pathname === '/api/showcase') data = {schemaVersion:1, showcase:{}};
      else if (url.pathname === '/api/bookmarks') data = {schemaVersion:1, bookmarks:{}};
      else if (url.pathname === '/api/session-notes') data = {schemaVersion:1, notes:{}};
      else if (url.pathname === '/api/tool-selection') data = {schemaVersion:1, epoch:'mail', revision:0, selection:null};
      else if (url.pathname === '/api/pane-activity') data = {};
      else if (url.pathname.startsWith('/api/program-cards') ||
        url.pathname === '/api/history/trimmed' || url.pathname === '/api/usage') {
        status = 404; data = {schemaVersion:1, status:'missing', error:'The inert optional endpoint is unavailable'};
      } else {
        const message = 'Unmodelled inert browser route: ' + url.pathname;
        world.errors.push(message); throw Error(message);
      }
      world.emit(owner, 'response', {path:url.pathname, query, method:request.method, status,
        rows:Array.isArray(data?.events) ? data.events.length : null});
      return new Response(JSON.stringify(data), {status, headers:{'Content-Type':'application/json'}});
    };
    window.u41World = world;
    function mock(owner, kind) {
      return `{
        const world=top.opener?.u41World || top.u41World;
        window.fixture={owner:${JSON.stringify(owner)},kind:${JSON.stringify(kind)},world};
        window.fetch=(input,options)=>world.transport(fixture.owner,fixture.kind,input,options);
        const store=world.stores.get(fixture.owner);
        Object.defineProperty(window,'localStorage',{configurable:true,value:{
          get length(){return store.size;},key:index=>[...store.keys()][index]??null,
          getItem:key=>store.get(key)??null,setItem:(key,value)=>store.set(key,String(value)),
          removeItem:key=>store.delete(key)}});
        window.setInterval=()=>0;
        window.confirm=()=>{world.confirms++;throw Error('U41 must not ask a confirmation');};
        Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async()=>{}}});
        addEventListener('error',event=>world.errors.push(fixture.owner+': '+event.message));
        addEventListener('unhandledrejection',event=>world.errors.push(fixture.owner+': '+String(event.reason?.message||event.reason)));
        addEventListener('message',event=>{
          const m=event.data;if(m?.schemaVersion===1&&['hello','presence','target','ack'].includes(m.type))
            world.emit(fixture.owner,'message',{type:m.type,clientId:m.clientId??null,
              requestId:m.requestId??null,editorId:m.editorId??null,actionId:m.actionId??null,
              actionRevision:m.actionRevision??null,targetRevision:m.targetRevision??null,
              applied:m.applied??null,origin:event.origin,source:fixture.kind==='frame'?
                (event.source===parent?'parent':'other'):
                (event.source===document.getElementById('claude-sessions-frame')?.contentWindow?'frame':'other')});
        });
      }`;
    }
    async function editor(owner, host = document.body) {
      if (!world.stores.has(owner)) world.stores.set(owner, new Map([['pane_backend_v1', 'claude']]));
      const node = host.ownerDocument.createElement('iframe');
      node.style.cssText = 'display:block;width:1380px;height:930px;border:0';
      host.append(node);
      const ownerCode = assets['app.js'].replace(/main\(\);\s*$/, '') +
        '\nfixture.api={state,wire,setBackend,paneToggles,initializeTargetState,acceptClaudeTarget,send,saveDraft,draftChanged,renderTarget};wire();setBackend("claude");';
      const markup = assets['index.html'].replace('<head>', '<head><base href="' + base.href + '">')
        .replace(/<script\b[^>]*src="[^"]+"><\/script>/g, '')
        .replace(/(<iframe\b[^>]*\bsrc=")[^"]+/g, '$1about:blank')
        .replace(/(href=")\/(?!\/)/g, '$1' + base.href)
        .replace('</body>', () => scripts([mock(owner, 'editor'), ...[
          'refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js',
          'refine-view.js', 'opencode-manager.js', 'browser-storage.js', 'drafts.js',
          'manager-order.js', 'older-manager.js', 'conversation-reader.js'].map(name => assets[name]), ownerCode]) + '</body>');
      const ready = new Promise(resolve => { node.onload = resolve; });
      node.srcdoc = markup; await ready;
      const win = node.contentWindow, api = win.fixture?.api;
      if (!api) throw Error('The real editor did not evaluate');
      api.paneToggles('tool', false); api.paneToggles('sidebar', true);
      const page = {owner, node, win, doc:win.document, api, child:win.document.getElementById('claude-sessions-frame')};
      world.pages.push(page); return page;
    }
    async function mountFrame(page) {
      const owner = page.owner + '-frame';
      if (!world.stores.has(owner)) world.stores.set(owner, new Map());
      const shell = assets['sessions.js'].replace("if(typeof document!=='undefined'", "if(false && typeof document!=='undefined'");
      const markup = assets['sessions.html'].replace(/<link[^>]+>/g, '')
        .replace(/<script\b[^>]*src="[^"]+"><\/script>/g, '')
        .replace('</head>', '<style>' + assets['sessions.css'] + '\n' + assets['conversation-presenter.css'] + '</style></head>')
        .replace('</body>', () => scripts([mock(owner, 'frame'), ...[
          'tool-record-text.js', 'tool-preview-core.js', 'tool-reading.js', 'manager-order.js',
          'conversation-reader.js', 'conversation-row.js', 'conversation.js', 'conversation-rounds.js',
          'conversation-presenter.js', 'conversation-selection.js'].map(name => assets[name]), shell,
          'fixture.api=opcClaudeHistory.create(document);window.opcCurrentManager={read:fixture.api.currentManager,open:fixture.api.openCurrentManager};']) + '</body>');
      const ready = new Promise(resolve => { page.child.onload = resolve; });
      page.child.srcdoc = markup; await ready;
      page.frame = page.child.contentWindow; page.frameApi = page.frame.fixture?.api;
      if (!page.frameApi) throw Error('The real frame did not evaluate');
      page.frame.addEventListener('message', event => {
        const m = event.data;
        if (m?.type === 'presence') world.emit(owner, 'presence handled', {
          startup:m.clientId === null && m.requestId === null, editorId:m.editorId,
          targetRevision:m.targetRevision, direct:event.source === page.win && event.origin === location.origin,
          sent:page.frameApi.state.targetAction?.sent === true});
      });
      await page.frameApi.list(); await page.frameApi.ocList(); await frames();
      let mounted = false;
      const observeRows = () => {
        const rows = page.frame.document.getElementById('history-events')?.children.length || 0;
        if (!mounted && rows) {
          mounted = true;
          world.emit(owner, 'first rows mounted', {rows,
            sessionRef:page.frameApi.state.session?.sessionRef || null});
        }
        if (!mounted && page.node.isConnected) page.frame.requestAnimationFrame(observeRows);
      };
      page.frame.requestAnimationFrame(observeRows);
      return page;
    }
    function recordStartupOnBlank(page) {
      page.child.contentWindow.addEventListener('message', event => {
        const m = event.data;
        if (m?.type === 'presence' && m.clientId === null && m.requestId === null)
          world.emit(page.owner + '-blank', 'startup presence', {editorId:m.editorId,
            targetRevision:m.targetRevision, direct:event.source === page.win, origin:event.origin});
      });
    }
    let token = 0;
    async function press(node) {
      if (!node) throw Error('The actual browser click target is missing');
      node.scrollIntoView({block:'nearest'}); await frames(1);
      let rect = node.getBoundingClientRect(), x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
      let win = node.ownerDocument.defaultView;
      while (win !== window && win.frameElement) {
        rect = win.frameElement.getBoundingClientRect(); x += rect.left; y += rect.top; win = win.parent;
      }
      for (const action of ['move', 'press', 'release']) {
        const id = ++token; window.mouseRequest = {action, x, y, token:id};
        await until(() => window.mouseApplied === id, 'trusted mouse ' + action);
      }
    }
    function managerButton(page, target) {
      const rows = [...page.frame.document.querySelectorAll('.session-item')];
      const row = rows.find(node => node.querySelector('.name-text')?.textContent === target.title &&
        node.querySelector('.session-conversation'));
      return row?.querySelector('.session-conversation');
    }
    async function choose(page, target) {
      const button = managerButton(page, target);
      if (!button) throw Error('The fixture Manager row is not rendered: ' + target.title);
      button.addEventListener('click', event => {
        const pending = page.api.state.pendingTarget;
        const observation = {owner:page.owner, trusted:event.isTrusted, targetRef:target.targetRef,
          pending:pending ? {clientId:pending.clientId, selectionRevision:pending.selectionRevision,
            target:{...pending.target}, failed:pending.failed} : null,
          oldAuthority:page.api.state.claudeTarget?.targetRef || page.api.state.ocManagerTarget?.sessionId || null};
        world.clicks.push(observation); world.emit(page.owner, 'Manager click handled', observation);
      }, {once:true});
      await press(button); return world.clicks.at(-1);
    }
    function type(page, words) {
      const box = page.doc.getElementById('transcript'); box.value = words;
      box.dispatchEvent(new page.win.Event('input', {bubbles:true})); page.api.saveDraft();
    }
    async function send(page) {
      const button = page.doc.getElementById('send-btn');
      button.addEventListener('click', event => world.emit(page.owner, 'Send click',
        {trusted:event.isTrusted, pending:page.api.state.pendingTarget?.target || null}), {once:true});
      await press(button);
    }
    function close(page) { page.node.remove(); }
    function receipt(page, begin) {
      return {page:page.owner, editorId:page.api.state.editorId,
        authority:page.api.state.claudeTarget?.targetRef || null, targetRevision:page.api.state.targetRevision,
        trace:world.traces.slice(begin), firstRows:world.traces.slice(begin).find(row =>
          row.owner === page.owner + '-frame' && row.event === 'response' && row.path === '/api/claude/events'),
        validations:world.traces.slice(begin).filter(row => row.event === 'request' && row.path === '/api/claude/target')};
    }
    return {world, editor, mountFrame, recordStartupOnBlank, choose, send, type, press, close,
      receipt, until, frames, sleep};
  }
  globalThis.U41Browser = {create};
})();
