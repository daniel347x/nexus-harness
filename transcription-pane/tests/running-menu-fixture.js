/* The actual strip in each device's markup, against the real sessions and marks owners in a zero-sized inventory frame.
   Only IO is fake. No pane server, host, saved browser profile, seal script or live mark is used. */
(async () => {
  const checks = [], check = (name, ok) => { checks.push({name, passed: !!ok}); if (!ok) throw Error(name); };
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const until = async (fn, name) => { for (let i = 0; i < 200; i++) { if (fn()) return; await sleep(10); } throw Error(name + ' did not settle'); };
  const base = new URL('../static/', location.href), read = async name => (await fetch(new URL(name, base))).text();
  const safe = text => text.replace(/<\/script/gi, '<\\/script');
  const output = () => { document.getElementById('results').textContent = JSON.stringify({
    passed: checks.filter(c => c.passed).length, failed: checks.filter(c => !c.passed).length, checks
  }, null, 2); };
  try {
    const names = ['sessions.html', 'index.html', 'm.html', 'style.css', 'm.css', 'running-strip.css', 'running-strip.js',
      'sessions.css', 'conversation-row.js', 'conversation-reader.js', 'conversation.js', 'conversation-selection.js', 'conversation-rounds.js',
      'conversation-presenter.js', 'conversation-presenter.css', 'sessions.js', 'marks.js', 'manager-order.js', '../tests/marks-legacy-shim.js'];
    const assets = Object.fromEntries(await Promise.all(names.map(async name => [name, await read(name)])));
    for (const phone of [false, true]) {
      const label = phone ? 'Phone' : 'Desktop', now = Date.now() / 1000, uuid = n => String(n).padStart(8, '0') + '-0000-4000-8000-000000000000';
      const fx = window.runningMenuFixture = {now: now * 1000, calls: [], outer: [], errors: [], opens: [], reveals: [], paneReads: [], confirms: 0, pauses: {},
        store: new Map(), pins: {'program:FULLAA': {pinned_at: now - 200, mark: 'keep'}, 'program:DONEAA': {pinned_at: now - 100}},
        showcase: {'program:FULLAA': {pinned_at: now - 300}}, notes: {}, sealSeq: 0,
        seals: {sealed: {}, reopened: [], queue: {paused: null, entries: []}}};
      fx.rows = [['FULLAA', false, true], ['QUICKA', true, true], ['DONEAA', true, false]].map(([core, quick, busy], i) => ({
        uuid: uuid(i + 1), executionId: 'cc-' + uuid(i + 1), sessionRef: 'session-' + i, generation: 1,
        source: 'host', role: 'conductor', displayRole: 'conductor', roleSource: 'host',
        title: '[ap:' + core + ']-001 · ' + label + ' program ' + core, cwd: '/fixture', createdAt: now - 3600,
        lifecycle: busy ? 'live' : 'ended', state: busy ? 'ready' : 'exited', scopes: [{label: 'main', scopeRef: 'main'}],
        capabilities: {nativeInput: false}, liveState: {primary_turn_open: busy, background_tasks: {}, last_activity_at: busy ? now : now - 60},
        turnFacts: {status: 'complete', firstAt: now - 3600, lastAt: busy ? now : now - 60},
        lineage: {program: core, kind: 'conductor', conductorN: 1, quickProgram: quick, title: label + ' program ' + core}
      }));
      fx.rows.push({...fx.rows[0], uuid: uuid(4), executionId: 'cc-' + uuid(4), sessionRef: 'worker', role: 'worker', displayRole: 'quick-worker',
        title: 'Freestanding worker', lineage: {kind: 'seat', quick: true, title: 'Freestanding worker'}});
      fx.programs = ['FULLAA', 'QUICKA', 'DONEAA'].map(core => ({core, title: label + ' program ' + core, kind: core === 'FULLAA' ? 'full' : 'quick',
        group: core === 'QUICKA' ? 'running' : 'forgettable', card: uuid(20), root: '[ap:' + core + ']', starred: !!fx.pins['program:' + core],
        result: core === 'QUICKA' ? null : {state: 'done', text: 'Finished'}, owed: {items: []}, purpose: {text: 'Fixture purpose'}}));
      fx.sealBlock = () => ({sealed: fx.seals.sealed, reopened: fx.seals.reopened, queue: fx.seals.queue, scan_as_of: null});
      fx.snapshot = core => ({schemaVersion: 1, as_of: now, card_cores: fx.programs.map(p => p.core), seals: fx.sealBlock(), pauses: {...fx.pauses},
        ...(core ? {program: fx.programs.find(p => p.core === core)} : {groups: ['needs_you', 'running', 'paused', 'forgettable', 'unjudged'].map(key => ({
          key, programs: fx.programs.filter(p => p.group === key && fx.pins['program:' + p.core])
        }))})});
      const mock = `
        const fixture=top.runningMenuFixture; Date.now=()=>fixture.now; window.setInterval=()=>0;
        addEventListener('error',event=>fixture.errors.push(event.message));
        addEventListener('unhandledrejection',event=>fixture.errors.push(String(event.reason)));
        window.BroadcastChannel=class{postMessage(){}};window.confirm=()=>{fixture.confirms++;return true;};
        Object.defineProperty(window,'localStorage',{value:{getItem:key=>fixture.store.get(key)||null,setItem:(key,value)=>fixture.store.set(key,value),removeItem:key=>fixture.store.delete(key)}});
        window.fetch=async(url,options={})=>{
          const u=new URL(String(url),'http://fixture'),method=options.method||'GET',args=options.body?JSON.parse(options.body):null;
          fixture.calls.push([u.pathname,method,args]);let data;
          if(u.pathname==='/api/claude/sessions')data={schemaVersion:1,backend:'claude',status:'complete',hasMore:false,listWindowDays:7,sessions:u.searchParams.get('role')==='Manager'?[]:fixture.rows};
          else if(u.pathname==='/api/opencode/programs')data={schemaVersion:1,backend:'opencode',status:'complete',observedAt:fixture.now/1000,sessions:[]};
          else if(u.pathname==='/api/opencode/activity')data={schemaVersion:1,backend:'opencode',status:'complete',observedAt:fixture.now/1000,active:[],sessions:[]};
          else if(u.pathname==='/api/claude/turns')data={schemaVersion:1,backend:'claude',turnFacts:fixture.rows.find(row=>row.uuid===u.searchParams.get('uuid'))?.turnFacts||null};
          else if(u.pathname==='/api/program-cards')data=fixture.snapshot(u.searchParams.get('core'));
          else if(u.pathname==='/api/program-cards/progress')data={schemaVersion:1,as_of:fixture.now/1000,progress:{}};
          else if(u.pathname==='/api/program-cards/clear'){
            const cleared=[];for(const core of args.cores){const key='program:'+core;if(fixture.pins[key]){cleared.push({core,...fixture.pins[key]});delete fixture.pins[key];}}
            data={schemaVersion:1,cleared,pins:fixture.pins};
          }else if(u.pathname==='/api/program-cards/restore'){
            for(const {core,...pin} of args.cleared)fixture.pins['program:'+core]??=pin;
            data={schemaVersion:1,restored:args.cleared,pins:fixture.pins};
          }else if(u.pathname==='/api/program-seal'){
            let result={};const q=fixture.seals.queue;
            if(method==='POST'){
              if(args.action==='seal'){
                const batch=args.batch?'batch'+(++fixture.sealSeq):null;
                result.queued=args.items.map(item=>({id:'seal'+(++fixture.sealSeq),core:item.core,action:'seal',state:'queued',batch,via:args.via,
                  outcome:item.outcome,clear_star:item.clear_star,queued_at:fixture.now/1000}));q.entries.push(...result.queued);
              }else if(args.action==='release'||args.action==='release_revoke'||args.action==='pause'||args.action==='unpause'){
                const batch=args.batch?'batch'+(++fixture.sealSeq):null;
                result.queued=args.items.map(item=>({id:'seal'+(++fixture.sealSeq),core:item.core,action:args.action,state:'queued',batch,via:args.via,
                  queued_at:fixture.now/1000}));q.entries.push(...result.queued);
              }else if(args.action==='cancel')for(const entry of q.entries){if(entry.state==='queued'&&((args.ids||[]).includes(entry.id)||args.batch===entry.batch))entry.state='cancelled';}
              else if(args.action==='unseal')for(const core of args.cores)delete fixture.seals.sealed[core];
              else if(args.action==='dismiss')q.entries=q.entries.filter(entry=>!args.ids.includes(entry.id));
              else if(args.action==='resume')q.paused=null;
            }
            data={schemaVersion:1,...result,...fixture.sealBlock(),scan:{as_of:null,programs:[],seal_notes:[]}};
          }else if(['/api/pins','/api/showcase','/api/session-notes'].includes(u.pathname)){
            if(fixture.failPin && u.pathname==='/api/showcase' && method==='POST')return new Response(JSON.stringify({error:'Fixture pin write failed'}),{status:503});
            const name=u.pathname==='/api/pins'?'pins':u.pathname==='/api/showcase'?'showcase':'notes',entries=fixture[name];
            if(args){if(u.pathname==='/api/pins'&&Object.hasOwn(args,'mark')){
              if(entries[args.key]){if(args.mark)entries[args.key].mark=args.mark;else delete entries[args.key].mark;}
            }else if(args.pinned)entries[args.key]??={pinned_at:fixture.now/1000};else delete entries[args.key];}
            data={schemaVersion:1,[name]:entries};
          }else return new Response('{}',{status:404});
          return new Response(JSON.stringify(data));
        };`;
      const sourcePage = assets['sessions.html'].replace(/<link[^>]+>/g, '').replace(/<script[^>]*src="[^"]+"><\/script>/g, '')
        .replace('</head>', () => '<style>' + assets['sessions.css'] + assets['conversation-presenter.css'] + '</style></head>')
        .replace('</body>', () => [mock, assets['../tests/marks-legacy-shim.js'] + '\nwindow.fetch=legacyMarks(window.fetch);\n' +
          'window.fetch=(inner=>async(url,options={})=>{fixture.outer.push([String(url),options.method||"GET",options.body?JSON.parse(options.body):null]);return inner(url,options);})(window.fetch);',
          assets['manager-order.js'], assets['marks.js'], assets['conversation-row.js'], assets['conversation-reader.js'], assets['conversation.js'],
          assets['conversation-selection.js'], assets['conversation-rounds.js'], assets['conversation-presenter.js'],
          'document.currentScript.conversationDependencies={observe:history=>fixture.history=history};\n' + assets['sessions.js']
        ].map(source => '<script>' + safe(source) + '</script>').join('') + '</body>');
      const frame = document.getElementById('running-page'); frame.style.width = phone ? '390px' : '1400px'; frame.style.height = phone ? '844px' : '1000px';
      const ready = new Promise(resolve => frame.onload = resolve);
      frame.srcdoc = assets[phone ? 'm.html' : 'index.html'].replace(/<link[^>]+>/g, '').replace(/<script[^>]*src="[^"]+"><\/script>/g, '')
        .replace('</head>', () => '<style>' + assets[phone ? 'm.css' : 'style.css'] + assets['running-strip.css'] + '</style></head>')
        .replace('</body>', () => '<script>window.setInterval=()=>0;Date.now=()=>top.runningMenuFixture.now;window.fetch=()=>{top.runningMenuFixture.paneReads.push("unexpected API read");throw Error("The strip must not fetch");};<\/script></body>');
      await ready;
      const w = frame.contentWindow, d = frame.contentDocument;
      d.body.classList.add('claude-mode');
      if (phone) { d.body.dataset.view = 'running'; d.getElementById('m-running').hidden = false; }
      const source = d.getElementById(phone ? 'm-running-source' : 'claude-sessions-frame');
      source.style.cssText = 'position: absolute; width: 0; height: 0; border: 0; visibility: hidden;';
      const sourceReady = new Promise(resolve => source.onload = resolve); source.srcdoc = sourcePage; await sourceReady;
      const api = fx.history;
      if (!api) throw Error(label + ' source failed to load: ' + fx.errors.join(' · '));
      await api.list(); await api.ocList();
      await until(() => api.state.inventoryAt && api.state.oc.status === 'complete', label + ' inventory');
      await api.loadStars(); await api.loadShowcase(); await api.loadProgramCards(); await api.loadSessionNotes(); api.inventory(true);
      let root = d.getElementById(phone ? 'm-running-strip' : 'running-strip');
      if (!phone) root.id = 'running-menu-strip';
      const script = d.createElement('script'); script.textContent = assets['running-strip.js']; d.body.append(script);
      let shown = true;
      const stripOptions = {rootId: root.id, frame: () => source, enabled: () => true, visible: () => shown, gauges: null, storage: null, touch: phone,
        revealPane: pane => fx.reveals.push(pane), openEntry: key => source.contentWindow.opcSidebar.openRunning(key, row => fx.opens.push(row)),
        ...(phone ? {showEntry: key => fx.reveals.push(key),
          entryAction: (key, action, host) => source.contentWindow.opcSidebar.runningAction(key, action, null, host)} : {})};
      let strip = w.opcRunningStrip.mount(d, stripOptions);
      const row = core => root.querySelector('.rs-line[data-key="p:' + core + '"]'), menu = () => root.querySelector('.rs-card');
      const action = name => menu().querySelector('[data-action="' + name + '"]');
      const click = node => { if (!node) throw Error(label + ' missing click target'); node.click(); };
      const mouse = async (action, node) => {
        const outer = frame.getBoundingClientRect(), at = node?.getBoundingClientRect();
        const token = label + '-mouse-' + Math.random();
        window.mouseRequest = {action, x: at ? outer.left + at.left + at.width / 2 : 5,
          y: at ? outer.top + at.top + at.height / 2 : 5, token};
        await until(() => window.mouseApplied === token, label + ' trusted mouse input');
      };
      const placement = (core, detail) => {
        const dot = row(core).querySelector('.rs-menu').getBoundingClientRect(), popup = menu().getBoundingClientRect(), pane = root.getBoundingClientRect();
        const low = Math.max(4, pane.left + 4), high = Math.min(w.innerWidth - 4, pane.right - 4);
        const left = Math.max(low, Math.min(dot.right - popup.width, high - popup.width));
        const top = dot.bottom + 2 + popup.height > w.innerHeight ? Math.max(4, dot.top - popup.height - 2) : dot.bottom + 2;
        check(label + ' entry menu anchors to the pressed dots ' + detail,
          Math.abs(popup.left - left) <= 1 && Math.abs(popup.top - top) <= 1 &&
          popup.left >= low - 1 && popup.right <= high + 1 && popup.top >= 3 && popup.bottom <= w.innerHeight + 1);
      };
      const settle = async () => { await until(() => !api.state.seals.pending.size && !api.state.cards.pending.size && !api.state.select.busy, label + ' action'); await sleep(5); strip.tick(true); };
      const refresh = async () => { await api.loadProgramCards(true); strip.tick(true); };
      const show = core => { click(row(core).querySelector('.rs-menu')); check(label + ' menu is visible', !menu().hidden && menu().getAttribute('role') === 'menu'); };
      const post = path => fx.calls.filter(([url, method]) => url === path && method === 'POST');
      const marks = kind => fx.outer.filter(([url, method]) => url === '/api/marks/' + kind && method === 'POST');
      const bar = () => root.querySelector('.program-select-bar');
      const bulk = what => { click(bar().querySelector('.sidebar-menu-toggle')); const panel = d.querySelector('.rs-bulk-menu:not([hidden])');
        check(label + ' shared bulk menu is in the visible document', !!panel && panel.ownerDocument === d && panel.getBoundingClientRect().width > 0);
        click(panel.querySelector('[data-bulk="' + what + '"]')); };
      check(label + ' both lists have visible sibling menu buttons, not nested buttons',
        root.querySelectorAll('.rs-menu').length === 4 && root.querySelectorAll('.rs-line').length === 4 && !root.querySelector('button button'));
      check(label + ' unsealed entries have no name-side lock', [...root.querySelectorAll('.rs-name')].every(name =>
        !w.getComputedStyle(name, '::before').content.includes('🔒')));
      const dot = row('FULLAA').querySelector('.rs-menu');
      await mouse('move', dot); await mouse('press', dot); await mouse('release', dot);
      placement('FULLAA', 'after a real click');
      strip.tick(true); placement('FULLAA', 'after the next repaint');
      await mouse('move', null);
      const neutral = w.getComputedStyle(action('star')).backgroundColor;
      await mouse('move', action('star'));
      const hovered = action('star').matches(':hover'), hoverColor = w.getComputedStyle(action('star')).backgroundColor;
      check(label + ' entry actions visibly highlight under a real mouse ' + JSON.stringify({hovered, neutral, hoverColor}),
        hovered && hoverColor !== neutral);
      await mouse('move', null); action('star').focus();
      const keyToken = label + '-focus';
      window.keyRequest = {key: 'Tab', code: 'Tab', token: keyToken};
      await until(() => window.keyApplied === keyToken, label + ' trusted keyboard input');
      check(label + ' entry actions visibly highlight at keyboard focus',
        action('pin').matches(':focus-visible') && w.getComputedStyle(action('pin')).backgroundColor !== neutral);
      d.dispatchEvent(new w.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
      click(row('DONEAA').querySelector('.rs-menu')); placement('DONEAA', 'on Recently finished');
      d.dispatchEvent(new w.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
      const program = api.state.tree.programs.find(program => program.core === 'FULLAA'), originalTitle = program.title;
      program.title = 'A long program title with readable words and an unbroken tail ' + 'LongTitle'.repeat(35); strip.tick(true);
      if (!phone) { root.style.maxWidth = '280px'; root.style.marginLeft = '20px'; }
      click(row('FULLAA').querySelector('.rs-menu')); placement('FULLAA', 'with a long title in a narrow pane');
      check(label + ' long titles stay inside a bounded readable menu',
        menu().getBoundingClientRect().width <= 361 && menu().scrollWidth <= menu().clientWidth + 1 &&
        menu().querySelector('.rs-card-title').textContent === program.title);
      d.dispatchEvent(new w.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
      root.style.maxWidth = root.style.marginLeft = ''; program.title = originalTitle; strip.tick(true);
      if (phone) {
        const target = row('FULLAA'), at = target.getBoundingClientRect();
        const finger = type => target.dispatchEvent(new w.PointerEvent(type, {bubbles: true, isPrimary: true, button: 0,
          pointerType: 'touch', pointerId: 7, clientX: at.left + 15, clientY: at.top + 15}));
        finger('pointerdown'); await sleep(470); finger('pointerup'); click(target.querySelector('.rs-entry'));
        check('Phone press and hold still opens the same entry menu', !menu().hidden && menu().getAttribute('role') === 'menu');
        placement('FULLAA', 'after a phone hold and its release tap');
        d.dispatchEvent(new w.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
      }
      show('FULLAA');
      check(label + ' program menu adds Release beside the existing seal and selection actions', !!action('star') && !!action('pin') && !!action('program-seal') && !!action('program-release') &&
        !!action('program-seal-accept') && !!action('select') && !!action('programs') && !fx.opens.length);
      const releaseHelp=action('program-release').title;
      check(label + ' full-program Running menu receives the actual shared Release explanation',
        fx.programs.find(p=>p.core==='FULLAA').kind==='full'&&
        ['For full programs','two-day grace','For quick programs, Release moves no pages at the daily archive',
          'Keep, not Release, prevents automatic sealing','manual archive cut'].every(text=>releaseHelp.includes(text)));
      show('QUICKA');
      check(label + ' quick-program Running menu keeps Release enabled with the daily-archive limit and Keep distinction',
        fx.programs.find(p=>p.core==='QUICKA').kind==='quick'&&action('program-release').title===releaseHelp&&!action('program-release').disabled);
      show('FULLAA');
      const held = action('star'); strip.tick(true);
      check(label + ' a repaint preserves the focused menu button', action('star') === held);
      action('star').focus(); d.dispatchEvent(new w.KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}));
      check(label + ' arrow keys move through the one menu', d.activeElement === action('pin'));
      d.dispatchEvent(new w.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
      check(label + ' Escape closes only the menu and returns focus', menu().hidden && d.activeElement === row('FULLAA').querySelector('.rs-menu'));
      const keepAt=fx.pins['program:FULLAA'].pinned_at,queueBeforeKeep=post('/api/program-seal').length;
      show('FULLAA');
      check(label + ' Running exposes the existing mark as Remove Keep', action('program-keep')?.textContent.includes('Remove Keep'));
      click(action('program-keep'));await settle();
      check(label + ' Running Remove Keep leaves the original star intact', !fx.pins['program:FULLAA'].mark&&fx.pins['program:FULLAA'].pinned_at===keepAt);
      show('FULLAA');click(action('program-keep'));await settle();
      check(label + ' Running Keep uses the same card mark, never the seal queue',
        fx.pins['program:FULLAA'].mark==='keep'&&fx.pins['program:FULLAA'].pinned_at===keepAt&&post('/api/program-seal').length===queueBeforeKeep);
      const beforeUnstar=marks('stars').length;
      show('FULLAA'); click(action('star')); await settle();
      check(label + ' one Unstar uses the existing marks owner', !fx.pins['program:FULLAA'] && marks('stars').length === beforeUnstar+1);
      show('FULLAA'); click(action('star')); await settle();
      show('FULLAA'); click(action('pin')); await settle();
      check(label + ' Pin toggles through the existing showcase owner', !fx.showcase['program:FULLAA'] && marks('showcase').length === 1);
      const worker = root.querySelector('.rs-line[data-kind="quick-worker"]'); click(worker.querySelector('.rs-menu'));
      check(label + ' freestanding workers retain Star and Pin but no seal or program selection', !!action('star') && !!action('pin') && !action('program-seal') && !action('select'));
      click(action('details')); check(label + ' Details uses the existing full card', !menu().hidden && menu().getAttribute('role') === 'dialog');
      d.dispatchEvent(new w.PointerEvent('pointerdown', {bubbles: true}));
      show('FULLAA'); click(action('program-seal')); await settle();
      let request = post('/api/program-seal').at(-1)[2];
      check(label + ' single Seal uses the same queue and correct device', request.via === (phone ? 'app:phone' : 'app:desktop') &&
        JSON.stringify(request.items) === JSON.stringify([{core: 'FULLAA', outcome: 'stopped', clear_star: false}]));
      check(label + ' the original Queued and Cancel line appears in the strip', row('FULLAA').querySelector('.program-seal-state')?.textContent === 'Queued');
      click(row('FULLAA').querySelector('.program-seal-cancel')); await settle();
      check(label + ' single Cancel uses the existing seal control', fx.seals.queue.entries[0].state === 'cancelled');
      show('DONEAA'); click(action('program-seal-accept')); await settle();
      const accepted = fx.seals.queue.entries.at(-1);
      check(label + ' Recently finished Seal and accept is completed without clearing its star', accepted.outcome === 'completed' && !accepted.clear_star && !!fx.pins['program:DONEAA']);
      Object.assign(accepted, {state: 'done', reply: {star: null}}); fx.seals.sealed.DONEAA = {sealed_at: fx.now, outcome: 'completed'}; await refresh();
      // Exercise the actual sealControl markup, not a parsed prose prefix, in both Running lists and on both devices.
      fx.seals.sealed.FULLAA = {sealed_at: fx.now, outcome: 'stopped'}; await refresh();
      for (const state of ['ok', 'lost', 'missing', 'archived']) {
        for (const core of ['FULLAA', 'DONEAA']) api.state.seals.notes.set(core, {
          state: state === 'archived' ? 'ok' : state, note_archived: state === 'archived', root_archived: state === 'archived'
        });
        api.inventory(true); strip.tick(true); strip.tick(true);
        for (const core of ['FULLAA', 'DONEAA']) {
          const node = row(core), name = node.querySelector('.rs-name'), seal = node.querySelector('.rs-seal'),
            marker = seal.querySelector('.program-seal-marker'), lock = marker.querySelector('.program-seal-lock'),
            before = w.getComputedStyle(name, '::before').content, at = name.getBoundingClientRect();
          const range = d.createRange(); range.setStart(name.firstChild, 0); range.setEnd(name.firstChild, 1);
          const textAt = range.getBoundingClientRect(), detail = ' for ' + core + ' with ' + state + ' seal record';
          check(label + ' shared marker keeps exactly one lock and its original text' + detail,
            marker.querySelectorAll('.program-seal-lock').length === 1 && lock.textContent === '🔒' &&
            (state === 'lost' ? marker.textContent === '🔒 seal record lost · Seal again' :
              state === 'missing' ? marker.textContent === '🔒 seal record missing · Ask a Manager' :
                marker.textContent.startsWith('🔒 sealed ') && marker.textContent.includes(core === 'FULLAA' ? 'stopped' : 'completed')));
          const visibleLocks = [...node.querySelectorAll('.program-seal-lock')].filter(icon =>
            w.getComputedStyle(icon).display !== 'none').length + (before.split('🔒').length - 1);
          check(label + ' shows the lock exactly once in its existing device placement' + detail,
            visibleLocks === 1 && (phone ?
              !before.includes('🔒') && w.getComputedStyle(lock).display === 'inline' && lock.getBoundingClientRect().width > 0 &&
                Math.abs(textAt.left - at.left) < 1 :
              before.includes('🔒') && textAt.left > at.left && w.getComputedStyle(lock).display === 'none' &&
                lock.getClientRects().length === 0 && !marker.innerText.includes('🔒')));
          check(label + ' seal information and wrapping remain in the original grey row' + detail,
            marker.innerText.trim() === (phone ? marker.textContent : marker.textContent.slice('🔒'.length).trim()) &&
            w.getComputedStyle(seal).color === w.getComputedStyle(node.querySelector('.rs-state')).color &&
            w.getComputedStyle(marker.parentElement).flexWrap === 'wrap' &&
            (state !== 'archived' || seal.textContent.includes('Archived with the program: can’t be unsealed. ★ keeps its conversations.')));
          if (!phone) check('Desktop keeps the accepted seal/name column alignment' + detail,
            Math.abs(seal.getBoundingClientRect().left - at.left) < 1 &&
            Math.abs(marker.getBoundingClientRect().left - at.left) < 1 &&
            seal.getBoundingClientRect().right <= node.getBoundingClientRect().right + 1);
          // A Programs section may be folded; render its same shared line in that document to inspect its actual styles.
          const programLine = source.contentWindow.opcSidebar.runningControls('p:' + core, 'line');
          source.contentDocument.body.append(programLine);
          const programMarker = programLine.querySelector('.program-seal-marker');
          check(label + ' Programs keeps the original inline lock and exact marker text' + detail,
            programMarker?.textContent === marker.textContent &&
            source.contentWindow.getComputedStyle(programMarker.querySelector('.program-seal-lock')).display === 'inline');
          programLine.remove();
        }
      }
      delete fx.seals.sealed.FULLAA;
      for (const core of ['FULLAA', 'DONEAA']) api.state.seals.notes.delete(core);
      await refresh();
      show('DONEAA'); click(action('program-unseal')); await settle();
      check(label + ' Unseal reuses the program control', !fx.seals.sealed.DONEAA && post('/api/program-seal').at(-1)[2].action === 'unseal');
      check(label + ' Unseal removes the name-side lock on the ordinary repaint',
        !w.getComputedStyle(row('DONEAA').querySelector('.rs-name'), '::before').content.includes('🔒') &&
        !row('DONEAA').querySelector('.program-seal-lock'));
      show('FULLAA'); click(action('program-release')); await settle();
      request = post('/api/program-seal').at(-1)[2];
      check(label + ' Running Release posts the actual host device, including the phone inventory frame',
        request.action === 'release' && request.via === (phone ? 'app:phone' : 'app:desktop') &&
        JSON.stringify(request.items) === JSON.stringify([{core:'FULLAA'}]));
      const released = fx.seals.queue.entries.at(-1);
      released.state = 'running'; await refresh();
      check(label + ' Running shows the shared release progress', row('FULLAA').textContent.includes('Releasing…'));
      Object.assign(released, {state:'done', ended_at:fx.now/1000, reply:{ok:true}}); await refresh();
      show('FULLAA'); click(action('program-release-revoke')); await settle();
      check(label + ' Running Revoke release is the same queue-backed Undo',
        post('/api/program-seal').at(-1)[2].action === 'release_revoke' &&
        post('/api/program-seal').at(-1)[2].via === (phone ? 'app:phone' : 'app:desktop'));
      Object.assign(fx.seals.queue.entries.at(-1), {state:'done', ended_at:fx.now/1000+1, reply:{ok:true}}); await refresh();
      show('FULLAA'); click(action('select')); await settle();
      click(row('QUICKA').querySelector('.program-select')); strip.tick(true);
      click(row('DONEAA').querySelector('.program-select')); strip.tick(true);
      check(label + ' Running and Recently finished share the Programs selection and one hosted bar',
        [...api.state.select.cores].sort().join() === 'DONEAA,FULLAA,QUICKA' && bar()?.textContent.includes('3 selected') &&
        api.state.select.bar === bar() && !source.contentDocument.getElementById('sessions-select-bar') && !worker.querySelector('.program-select'));
      check(label + ' Running Actions carries the same explanation for its mixed full and quick selection',
        bar().querySelector('[data-bulk="release"]')?.title===releaseHelp);
      click(bar().querySelector('.sidebar-menu-toggle'));
      let panel = d.querySelector('.rs-bulk-menu:not([hidden])'), first = panel.firstElementChild;
      first.focus(); panel.dispatchEvent(new w.KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}));
      check(label + ' the original bulk menu uses its current document for keyboard navigation', d.activeElement === first.nextElementSibling);
      d.dispatchEvent(new w.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
      check(label + ' Escape closes the shared bulk menu in its host document', !d.querySelector('.rs-bulk-menu:not([hidden])'));
      click(bar().querySelector('.sidebar-menu-toggle')); shown = false; strip.tick();
      check(label + ' leaving Running closes its portal without clearing selection', !d.querySelector('.rs-bulk-menu:not([hidden])') && api.state.select.cores.size === 3);
      shown = true; strip.tick(true);
      let writes = marks('showcase').length; bulk('pin'); await settle();
      check(label + ' bulk Pin makes one marks batch for all selected programs', marks('showcase').length === writes + 1 && Object.keys(marks('showcase').at(-1)[2].set).length === 3);
      writes = marks('showcase').length; bulk('unpin'); await settle();
      check(label + ' bulk Unpin makes one marks batch', marks('showcase').length === writes + 1 && !Object.keys(fx.showcase).length);
      fx.failPin = true; bulk('pin'); await settle();
      check(label + ' a failed bulk mark surfaces the original Programs error without inventing a save',
        !Object.keys(fx.showcase).length && !!bar().querySelector('.select-bar-problem') &&
        bar().querySelector('.select-bar-problem').textContent === source.contentDocument.getElementById('sessions-notice').textContent);
      fx.failPin = false;
      writes = marks('stars').length; bulk('star'); await settle();
      check(label + ' bulk Star uses the existing one-write batch', marks('stars').length === writes + 1 && !!fx.pins['program:QUICKA']);
      const original = JSON.parse(JSON.stringify(fx.pins)); bulk('unstar'); await settle();
      check(label + ' bulk Unstar uses the cards Clear and exposes its exact Undo', post('/api/program-cards/clear').length === 1 &&
        post('/api/program-cards/clear')[0][2].cores.length === 3 && bar().textContent.includes('Unstarred 3') && api.state.select.cores.size === 3);
      click(bar().querySelector('.select-bar-undo-button')); await settle();
      const sortedEntries = entries => JSON.stringify(Object.entries(entries).sort(([a], [b]) => a.localeCompare(b)));
      check(label + ' Undo restores the original whole star entries', sortedEntries(fx.pins) === sortedEntries(original) && post('/api/program-cards/restore').length === 1);
      const beforeKeepBatch=post('/api/program-seal').length,keepBatchAt=JSON.parse(JSON.stringify(fx.pins));
      bulk('keep');await settle();
      check(label + ' Running Actions Keep uses the shared card owner for every eligible selected star',
        ['FULLAA','QUICKA','DONEAA'].every(core=>fx.pins['program:'+core].mark==='keep'&&fx.pins['program:'+core].pinned_at===keepBatchAt['program:'+core].pinned_at)&&api.state.select.cores.size===3);
      bulk('unkeep');await settle();
      check(label + ' Running Actions Remove Keep leaves all stars and the queue alone',
        ['FULLAA','QUICKA','DONEAA'].every(core=>!fx.pins['program:'+core].mark)&&post('/api/program-seal').length===beforeKeepBatch);
      bulk('release'); await settle(); request = post('/api/program-seal').at(-1)[2];
      check(label + ' Running Actions Release uses one eligible batch and the host device',
        request.action === 'release' && request.batch === true && request.items.length === 3 &&
        request.items.every(item => Object.keys(item).join() === 'core') &&
        request.via === (phone ? 'app:phone' : 'app:desktop'));
      click(bar().querySelector('.select-bar-cancel')); await settle();
      bulk('accept'); await settle(); request = post('/api/program-seal').at(-1)[2];
      const batch = fx.seals.queue.entries.filter(entry => entry.batch === api.state.select.batch);
      check(label + ' bulk accept is one eligible batch with shared progress', request.batch === true && request.items.map(item => item.core).sort().join() === 'DONEAA,FULLAA' &&
        request.items.every(item => item.outcome === 'completed' && !item.clear_star) && bar().textContent.includes('Queued 2'));
      batch[0].state = 'running'; await refresh();
      check(label + ' progress follows the existing queue', bar().textContent.includes('Sealing 1 of 2'));
      click(bar().querySelector('.select-bar-cancel')); await settle();
      check(label + ' bulk Cancel takes back only the not-started rest', batch[0].state === 'running' && batch[1].state === 'cancelled');
      Object.assign(batch[0], {state: 'refused', message: 'Running: cannot seal while it runs.'}); await refresh();
      check(label + ' a seal refusal stays on the original program status line', row(batch[0].core).textContent.includes('cannot seal while it runs.') && bar().textContent.includes('1 not sealed'));
      bulk('seal'); await settle(); request = post('/api/program-seal').at(-1)[2];
      check(label + ' bulk Seal uses one stopped batch and keeps stars', request.batch === true && request.items.length === 3 &&
        request.items.every(item => item.outcome === 'stopped' && item.clear_star === false) && Object.keys(fx.pins).length === 3);
      if (phone) for (const width of [320, 375, 390, 430]) {
        frame.style.width = width + 'px'; await sleep(15); strip.tick(true);
        check('Phone controls remain thumb-sized and contained at ' + width + ' px',
          [...root.querySelectorAll('.rs-menu, .program-select')].every(node => node.getBoundingClientRect().width >= 44 && node.getBoundingClientRect().height >= 44) &&
          root.getBoundingClientRect().right <= width + 1);
        check('Phone selected rows keep names above the controls in both lists at ' + width + ' px',
          [...root.querySelectorAll('.rs-line')].every(node => {
            const name = node.querySelector('.rs-name').getBoundingClientRect(), dots = node.querySelector('.rs-menu').getBoundingClientRect();
            return dots.top >= name.bottom - 1 && Math.abs(name.right - node.getBoundingClientRect().right + 5) <= 1;
          }));
        check('Phone seal status stays below the name and control rows at ' + width + ' px',
          [...root.querySelectorAll('.rs-seal:not([hidden])')].every(node =>
            node.getBoundingClientRect().top >= node.parentElement.querySelector('.rs-menu').getBoundingClientRect().bottom - 1 &&
            node.scrollWidth <= node.clientWidth + 1));
        for (const control of root.querySelectorAll('.program-select, .rs-seal:not([hidden]) button')) {
          control.scrollIntoView({block: 'center'}); await sleep(5);
          const at = control.getBoundingClientRect(), hit = d.elementFromPoint(at.left + at.width / 2, at.top + at.height / 2);
          check('Phone shared checkbox or seal control remains reachable at ' + width + ' px',
            at.width >= 44 && at.height >= 44 && (control === hit || control.contains(hit)));
        }
      }
      click(bar().querySelector('.select-bar-none')); strip.tick(true);
      check(label + ' Select none keeps the same mode', api.state.select.on && !api.state.select.cores.size && bar().textContent.includes('0 selected'));
      click(bar().querySelector('.select-bar-done')); strip.tick(true);
      check(label + ' Done clears the original selection and removes its hosted UI', !api.state.select.on && !bar() && !root.querySelector('.program-select'));

      // The four finished filters use actual Programs entries and marks, never a fake runningEntry adapter.
      const endedRow = (n, name, seconds, lineage) => ({...fx.rows[2], uuid: uuid(n), executionId: 'cc-' + uuid(n), sessionRef: 'finished-' + n,
        title: name, liveState: {primary_turn_open: false, background_tasks: {}, last_activity_at: now - seconds},
        turnFacts: {status: 'complete', firstAt: now - 3600, lastAt: now - seconds}, lineage});
      fx.rows.push(endedRow(30, 'Finished full program', 90, {program: 'DONFUL', kind: 'conductor', conductorN: 1, quickProgram: false, title: 'Finished full program'}),
        endedRow(31, 'Another finished quick program', 100, {program: 'DONTWO', kind: 'conductor', conductorN: 1, quickProgram: true, title: 'Another finished quick program'}));
      for (let i = 0; i < 7; i++) fx.rows.push({...endedRow(40 + i, 'Newer unmarked worker ' + i, i + 1,
        {kind: 'seat', quick: true, title: 'Newer unmarked worker ' + i}), role: 'worker', displayRole: 'quick-worker'});
      fx.rows.push({...endedRow(50, 'Marked finished worker', 120, {kind: 'seat', quick: true, title: 'Marked finished worker'}),
        role: 'worker', displayRole: 'quick-worker'});
      await api.list(); api.inventory(true);
      const finished = source.contentWindow.opcSidebar.recent().items, markedWorker = finished.find(item => item.name === 'Marked finished worker');
      if (!markedWorker) throw Error(label + ' finished worker is missing from the actual Programs inventory');
      const workerMark = api.runningEntry(markedWorker.key).markKey;
      fx.pins[workerMark] = {pinned_at: now};
      fx.showcase = {'program:DONFUL': {pinned_at: now}, [workerMark]: {pinned_at: now}};
      await api.loadStars(); await api.loadShowcase(); strip.tick();
      const recentKeys = () => [...root.querySelectorAll('.rs-recent-list .rs-line')].map(node => node.dataset.key);
      const runningKeys = () => [...root.querySelector('.rs-list').children].filter(node => node.matches('.rs-line')).map(node => node.dataset.key);
      const filterButton = () => root.querySelector('.rs-recent-kinds'), summaryR = () => root.querySelector('.rs-recent-summary');
      const count = value => { const select = root.querySelector('.rs-recent-count'); select.value = String(value); select.dispatchEvent(new w.Event('change')); };
      const choose = label => { for (let i = 0; i < 4 && filterButton().textContent !== label; i++) click(filterButton()); };
      const expectKeys = (name, expected) => check(label + ' ' + name, JSON.stringify(recentKeys()) === JSON.stringify(expected));
      const allKeys = finished.map(item => item.key), programs = finished.filter(item => ['full', 'quick'].includes(item.kind)).map(item => item.key);
      const pinned = finished.filter(item => api.runningEntry(item.key)?.pinned).map(item => item.key);
      const favorites = finished.filter(item => api.runningEntry(item.key)?.starred).map(item => item.key);
      const liveBefore = runningKeys();
      count(30);
      for (const [current, next, expected] of [['All', 'Programs', allKeys], ['Programs', 'Pinned', programs],
        ['Pinned', 'Favorites', pinned], ['Favorites', 'All', favorites]]) {
        if (current !== 'All') click(filterButton());
        check(label + ' one button names ' + current + ' and its next filter ' + next,
          filterButton().textContent === current && filterButton().title.includes('Recently finished: ' + current) &&
          filterButton().title.includes('to show ' + next) && filterButton().getAttribute('aria-label') === filterButton().title &&
          !filterButton().hasAttribute('aria-pressed') && root.querySelectorAll('.rs-recent-kinds').length === 1);
        expectKeys(current + ' lists exactly its matching rows', expected);
        check(label + ' ' + current + ' does not filter Running', JSON.stringify(runningKeys()) === JSON.stringify(liveBefore));
      }
      check(label + ' mark filters include programs and freestanding workers',
        pinned.includes('p:DONFUL') && pinned.includes(markedWorker.key) && favorites.includes('p:DONEAA') && favorites.includes(markedWorker.key));
      count(1); choose('All'); expectKeys('All caps at its newest unmarked worker', [allKeys[0]]);
      choose('Pinned'); expectKeys('Pinned filters before the cap, reaching an older program', [pinned[0]]);
      check(label + ' the filtered count is honest before the cap', summaryR().textContent === '· 1 of 2 in 1d');
      choose('Favorites'); expectKeys('Favorites filters before the cap', [favorites[0]]);

      count(30);
      show('DONEAA'); click(action('star')); await settle();
      check(label + ' Unstar in the finished menu drops a favorite on its action repaint', !recentKeys().includes('p:DONEAA') && menu().hidden);
      await api.runningAction('p:DONEAA', 'star'); strip.tick();
      check(label + ' a Programs star adds a hidden candidate on an ordinary repaint', recentKeys().includes('p:DONEAA'));
      await api.runningAction('p:DONEAA', 'star'); strip.tick();
      check(label + ' a Programs unstar drops it on an ordinary repaint', !recentKeys().includes('p:DONEAA'));
      await api.runningAction('p:DONEAA', 'star'); strip.tick();

      // Selecting through the same hosted bar must keep picks that a filter makes invisible.
      choose('Programs'); show('DONEAA'); click(action('select')); await settle();
      click(row('DONTWO').querySelector('.program-select')); strip.tick();
      choose('Pinned');
      check(label + ' cycling filters keeps selected programs in the original hidden-selection count',
        [...api.state.select.cores].sort().join() === 'DONEAA,DONTWO' && bar().querySelector('.select-bar-hidden')?.textContent.includes('2 not shown'));
      choose('All');
      check(label + ' returning to All reveals the same selected checkboxes',
        row('DONEAA').querySelector('.program-select').getAttribute('aria-checked') === 'true' &&
        row('DONTWO').querySelector('.program-select').getAttribute('aria-checked') === 'true');
      click(bar().querySelector('.select-bar-done')); strip.tick();

      // A fresh component mount uses the same device preference, including both legacy boolean spellings.
      const pref = 'pane_running_recent_programs_only';
      const remount = data => {
        strip.stop();
        const replacement = root.cloneNode(true);
        replacement.querySelector('.rs-selection')?.remove(); replacement.querySelector('.rs-list').replaceChildren();
        replacement.querySelector('.rs-card').hidden = true; root.replaceWith(replacement); root = replacement;
        const storage = {getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value)};
        strip = w.opcRunningStrip.mount(d, {...stripOptions, storage});
        return data;
      };
      for (const [saved, expected] of [['true', 'Programs'], ['false', 'All'], [null, 'All']]) {
        const data = new Map([['pane_running_recent_count', '30'], ...(saved === null ? [] : [[pref, saved]])]);
        remount(data);
        check(label + ' legacy stored ' + (saved ?? 'absent') + ' still means ' + expected,
          filterButton().textContent === expected && data.get(pref) === (saved ?? undefined));
        expectKeys('legacy ' + (saved ?? 'absent') + ' keeps the original rows', expected === 'Programs' ? programs : allKeys);
      }
      const device = remount(new Map([['pane_running_recent_count', '30']]));
      for (const [current, next] of [['Programs', 'pinned'], ['Pinned', 'favorites'], ['Favorites', 'all'], ['All', 'programs']]) {
        click(filterButton());
        check(label + ' cycling remembers ' + current + ' in the original preference', device.get(pref) === current.toLowerCase());
        remount(device);
        check(label + ' a remount restores ' + current, filterButton().textContent === current && filterButton().title.includes('to show ' + next[0].toUpperCase() + next.slice(1)));
      }
      check(label + ' filter memory adds no storage table', [...device.keys()].sort().join() === ['pane_running_recent_count', pref].sort().join());

      // Marks can finish arriving after Recently finished is already painted. Only the existing tick runs here.
      choose('Pinned');
      const savedShowcase = fx.showcase;
      fx.showcase = {}; await api.loadShowcase(); strip.tick();
      check(label + ' an empty Pinned result keeps its reachable filter and honest line',
        recentKeys().length === 0 && filterButton().checkVisibility() && summaryR().textContent === '· none pinned in 1d');
      fx.showcase = savedShowcase; await api.loadShowcase(); strip.tick();
      expectKeys('late pin facts fill an already empty filter without forcing a paint', pinned);
      choose('Favorites');
      const savedPins = fx.pins;
      fx.pins = {}; await api.loadStars(); strip.tick();
      check(label + ' an empty Favorites result keeps its reachable filter and honest line',
        recentKeys().length === 0 && filterButton().checkVisibility() && summaryR().textContent === '· no favorites in 1d');
      fx.pins = savedPins; await api.loadStars(); strip.tick();
      expectKeys('late star facts fill an already empty filter without forcing a paint', favorites);
      for (const width of phone ? [375, 390] : [1400]) {
        frame.style.width = width + 'px'; await sleep(15);
        for (const state of ['Programs', 'Pinned', 'Favorites', 'All']) {
          choose(state);
          filterButton().scrollIntoView({block: 'nearest'}); await sleep(15);
          const at = filterButton().getBoundingClientRect(), hit = d.elementFromPoint(at.left + at.width / 2, at.top + at.height / 2);
          check(label + ' ' + state + ' filter is on screen and clickable at ' + width + ' px ' +
            JSON.stringify({button: at.toJSON(), hit: hit?.className, list: root.querySelector('.rs-list').getBoundingClientRect().toJSON()}),
            at.left >= 0 && at.right <= w.innerWidth + 1 && at.width > 0 && (!phone || at.height >= 44) && hit === filterButton());
        }
      }
      // Header preferences and admission use the actual shared Programs owner, including rows beyond the former 40-program truncation.
      const hideKey = 'pane_running_recent_hide_sealed', hideSealed = () => root.querySelector('.rs-recent-hide-sealed');
      choose('Programs'); count(100);
      check(label + ' Hide sealed is off by default between the kind filter and count choice',
        hideSealed()?.textContent === 'Hide sealed' && hideSealed().getAttribute('aria-pressed') === 'false' && !device.has(hideKey) &&
        filterButton().nextElementSibling === hideSealed() && hideSealed().nextElementSibling === root.querySelector('.rs-recent-count'));
      check(label + ' the count keeps its old choices and adds Show 50 and Show 100',
        [...root.querySelector('.rs-recent-count').options].map(option => option.value).join() === '1,3,5,10,30,50,100');
      const scaleCore = i => 'SCL' + String(i).padStart(3, '0');
      for (let i = 0; i < 150; i++) {
        fx.rows.push(endedRow(200 + i, 'Scale program ' + i, 200 + i,
          {program: scaleCore(i), kind: 'conductor', conductorN: 1, quickProgram: true, title: 'Scale program ' + i}));
        if (i < 40) fx.seals.sealed[scaleCore(i)] = {sealed_at: fx.now, outcome: 'completed'};
      }
      fx.rows.push(endedRow(999, 'An older finished program', 7200,
        {program: 'SCL999', kind: 'conductor', conductorN: 1, quickProgram: true, title: 'An older finished program'}));
      await api.list(); await api.loadProgramCards(true);
      api.state.seals.notes.set(scaleCore(0), {state: 'lost', root_archived: true});
      api.state.seals.notes.set(scaleCore(1), {state: 'missing', root_archived: false});
      api.state.seals.notes.set(scaleCore(2), {state: 'ok', note_archived: true, root_archived: true});
      api.inventory(true); strip.tick(true);
      const heldRecent = source.contentWindow.opcSidebar.recent().items, heldPrograms = heldRecent.filter(item => ['full', 'quick'].includes(item.kind));
      const sealed = item => item.key.startsWith('p:') && !!fx.seals.sealed[item.key.slice(2)];
      const unsealed = heldPrograms.filter(item => !sealed(item)), activeKeys = runningKeys();
      check(label + ' the existing loaded source supplies more than 100 finished programs without its old pre-filter truncation', heldPrograms.length > 100);
      expectKeys('Show 100 displays exactly the first 100 programs with Hide sealed off', heldPrograms.slice(0, 100).map(item => item.key));
      check(label + ' the off summary counts sealed and unsealed rows together', summaryR().textContent === '· 100 of ' + heldPrograms.length + ' in 1d');
      const callsBeforeHide = fx.calls.length;
      click(hideSealed());
      expectKeys('Hide sealed filters before Show 100 so older useful rows fill its slots', unsealed.slice(0, 100).map(item => item.key));
      check(label + ' Hide sealed includes lost, missing and archived seal records and updates the total',
        !recentKeys().some(key => [0, 1, 2].map(i => 'p:' + scaleCore(i)).includes(key)) &&
        summaryR().textContent === '· 100 of ' + unsealed.length + ' in 1d' && device.get(hideKey) === 'true' &&
        hideSealed().getAttribute('aria-pressed') === 'true' && fx.calls.length === callsBeforeHide);
      remount(device);
      check(label + ' Hide sealed on and Show 100 survive a remount through the existing preference mechanism',
        hideSealed().getAttribute('aria-pressed') === 'true' && root.querySelector('.rs-recent-count').value === '100' &&
        root.querySelectorAll('.rs-recent-hide-sealed').length === 1);
      expectKeys('persisted Hide sealed still fills the same 100 slots', unsealed.slice(0, 100).map(item => item.key));
      count(50); remount(device);
      expectKeys('Show 50 works and is remembered', unsealed.slice(0, 50).map(item => item.key));
      check(label + ' Show 50 has an honest filtered summary and saved count',
        summaryR().textContent === '· 50 of ' + unsealed.length + ' in 1d' && device.get('pane_running_recent_count') === '50');
      count(100);
      const range = root.querySelector('.rs-recent-range'); range.value = '1h'; range.dispatchEvent(new w.Event('change'));
      const inHour = unsealed.filter(item => item.endedAt >= fx.now / 1000 - 3600);
      expectKeys('the date window still applies before the larger count', inHour.slice(0, 100).map(item => item.key));
      check(label + ' the date-window summary excludes the older program', summaryR().textContent === '· 100 of ' + inHour.length + ' in 1h');
      range.value = '1d'; range.dispatchEvent(new w.Event('change'));
      fx.pins['program:' + scaleCore(0)] = fx.pins['program:' + scaleCore(50)] = {pinned_at: now};
      fx.showcase['program:' + scaleCore(0)] = fx.showcase['program:' + scaleCore(50)] = {pinned_at: now};
      await api.loadStars(); await api.loadShowcase(); strip.tick();
      for (const kind of ['Pinned', 'Favorites', 'All', 'Programs']) {
        choose(kind);
        const matching = heldRecent.filter(item => !sealed(item) && (kind === 'Programs' ? ['full', 'quick'].includes(item.kind) :
          kind === 'Pinned' ? api.runningEntry(item.key)?.pinned : kind === 'Favorites' ? api.runningEntry(item.key)?.starred : true));
        expectKeys('Hide sealed composes with ' + kind + ' before the count', matching.slice(0, 100).map(item => item.key));
      }
      fx.seals.sealed[scaleCore(50)] = {sealed_at: fx.now, outcome: 'stopped'};
      await api.loadProgramCards(true); strip.tick();
      check(label + ' a newly sealed row disappears on an ordinary repaint without changing the preference', !recentKeys().includes('p:' + scaleCore(50)));
      delete fx.seals.sealed[scaleCore(50)]; await api.loadProgramCards(true); strip.tick();
      check(label + ' an Unseal restores its row on an ordinary repaint', recentKeys().includes('p:' + scaleCore(50)));
      click(hideSealed()); remount(device);
      check(label + ' Hide sealed off is remembered and restores the existing warning markers',
        hideSealed().getAttribute('aria-pressed') === 'false' && device.get(hideKey) === 'false' &&
        row(scaleCore(0)).querySelector('.program-seal-marker').textContent === '🔒 seal record lost · Seal again' &&
        row(scaleCore(1)).querySelector('.program-seal-marker').textContent === '🔒 seal record missing · Ask a Manager');
      show(scaleCore(0)); click(action('select')); await settle();
      click(hideSealed());
      check(label + ' hiding a selected sealed row preserves its original selection and hidden count',
        api.state.select.cores.has(scaleCore(0)) && !row(scaleCore(0)) && bar().querySelector('.select-bar-hidden')?.textContent.includes('1 not shown'));
      click(hideSealed());
      check(label + ' restoring sealed rows restores the same checked selection', row(scaleCore(0)).querySelector('.program-select').getAttribute('aria-checked') === 'true');
      click(bar().querySelector('.select-bar-done')); strip.tick();
      const fold = root.querySelector('.rs-recent-toggle'); click(fold); click(hideSealed());
      check(label + ' the Hide sealed choice does not expand a folded Recently finished list', fold.getAttribute('aria-expanded') === 'false' && root.querySelector('.rs-recent-list').hidden);
      click(fold);
      check(label + ' the folded list expands back to its filtered count', recentKeys().length === 100 && hideSealed().getAttribute('aria-pressed') === 'true');
      check(label + ' the new controls never filter Running', JSON.stringify(runningKeys()) === JSON.stringify(activeKeys));
      for (const width of phone ? [320, 375, 390, 430] : [1000, 1400]) {
        frame.style.width = width + 'px'; await sleep(20);
        for (const control of [filterButton(), hideSealed(), root.querySelector('.rs-recent-count'), root.querySelector('.rs-recent-range')]) {
          control.scrollIntoView({block: 'nearest'}); await sleep(10);
          const at = control.getBoundingClientRect(), hit = d.elementFromPoint(at.left + at.width / 2, at.top + at.height / 2);
          check(label + ' header control ' + control.className + ' stays reachable at ' + width + ' px',
            at.left >= 0 && at.right <= w.innerWidth + 1 && (!phone || at.height >= 44) && (hit === control || control.contains(hit)));
        }
      }
      // ---- U03 P4 · paused programs: the shared Running menu, their markers and the bulk eligibility.
      const PAUSE_SINCE=Date.UTC(2026,11,5,18)/1000,PAUSE_DAY=new Date(PAUSE_SINCE*1000).toLocaleDateString('en-US',{month:'short',day:'numeric'}),
        PAUSE_VIA=phone?'app:phone':'app:desktop';
      const pausedFor=(core,title,full)=>({core,title,kind:full?'full':'quick',group:'paused',reason:'paused since '+PAUSE_DAY,live:false,
        sealed:false,mark:null,starred:true,root:'[ap:'+core+']',card:uuid(90+fx.programs.length),
        purpose:{text:'Fixture purpose',at:now-900,by:'Manager',rev:1},progress:null,
        result:{state:'done',text:'Finished',at:now-400,by:'Fixture'},owed:{items:[],at:now-400,by:'Fixture'}});
      fx.programs.push(pausedFor('PAUSEF','Paused full program',true),pausedFor('PAUSEQ','Paused quick program',false),
        {...pausedFor('IDLEQQ','Idle quick program',false),group:'forgettable',reason:'done; nothing owed'});
      fx.pins['program:PAUSEF']={pinned_at:now-300};fx.pins['program:IDLEQQ']={pinned_at:now-290};
      const pauseEnded=(n,core,title,quick)=>({...fx.rows[2],uuid:uuid(90+n),executionId:'cc-'+uuid(90+n),sessionRef:'paused-'+n,
        title:'[ap:'+core+']-001 · ⚡ '+title,createdAt:now-1800,lifecycle:'ended',state:'exited',
        liveState:{primary_turn_open:false,background_tasks:{},last_activity_at:now-6-n},
        turnFacts:{status:'complete',firstAt:now-1800,lastAt:now-6-n},
        lineage:{program:core,kind:'conductor',conductorN:1,quickProgram:quick,title:title}});
      fx.rows.push(pauseEnded(1,'PAUSEF','Paused full program',false),pauseEnded(2,'PAUSEQ','Paused quick program',true),pauseEnded(3,'IDLEQQ','Idle quick program',true));
      Object.assign(fx.pauses,{PAUSEF:{since:PAUSE_SINCE,by:'Dan',via:PAUSE_VIA,why:null,underlying:'done'},
        PAUSEQ:{since:PAUSE_SINCE,by:'Dan',via:PAUSE_VIA,why:null,underlying:'done'}});
      fx.seals.queue.entries=[];
      await api.loadStars();await api.list();await api.loadProgramCards(true);strip.tick(true);
      const pauseOrder=()=>[...menu().querySelectorAll('[data-action]')].map(node=>node.dataset.action).filter(name=>name.startsWith('program-'));
      check(label+' a paused program’s row carries the pause marker from the cards answer',
        row('PAUSEF')?.querySelector('.program-pause-marker')?.textContent==='⏸ paused · since '+PAUSE_DAY);
      show('PAUSEF');
      check(label+' a paused full program’s Running menu leads with Unpause, keeps Release, and offers no Pause or Seal and accept',
        pauseOrder()[0]==='program-unpause'&&pauseOrder().includes('program-seal')&&pauseOrder().includes('program-release')&&
        !pauseOrder().includes('program-pause')&&!pauseOrder().includes('program-seal-accept')&&
        action('program-unpause')?.textContent==='▶ Unpause'&&
        action('program-unpause')?.title==='Lift the pause: it starts nothing; the program reads as it did before.');
      show('PAUSEQ');
      check(label+' a paused quick program’s Running menu offers no Release while paused',
        pauseOrder()[0]==='program-unpause'&&!pauseOrder().includes('program-release')&&!pauseOrder().includes('program-release-revoke')&&
        !pauseOrder().includes('program-pause')&&!pauseOrder().includes('program-seal-accept')&&!!action('program-unpause'));
      show('IDLEQQ');
      check(label+' an unsealed program’s Running menu ends with an enabled Pause',
        pauseOrder().at(-1)==='program-pause'&&!action('program-pause')?.disabled&&action('program-pause')?.textContent==='⏸ Pause'&&
        action('program-pause')?.title==='Set this program aside: it is never sealed by age or offered for seal, and nothing it waits on you for is closed. Release still works on a full program; your own Seal ends the pause.');
      click(action('program-pause'));await settle();
      const pauseRequest=post('/api/program-seal').at(-1)[2];
      check(label+' Running Pause posts one pause for that core from this device, with no dialog',
        pauseRequest.action==='pause'&&pauseRequest.via===PAUSE_VIA&&JSON.stringify(pauseRequest.items)===JSON.stringify([{core:'IDLEQQ'}])&&!fx.confirms);
      check(label+' a queued pause says Pause queued with Cancel on its row',
        row('IDLEQQ')?.querySelector('.program-seal-state')?.textContent==='Pause queued'&&!!row('IDLEQQ').querySelector('.program-seal-cancel'));
      const pausedEntry=fx.seals.queue.entries.at(-1);
      Object.assign(pausedEntry,{state:'running',started_at:fx.now/1000});await refresh();
      check(label+' a running pause says Pausing… with no Cancel',
        row('IDLEQQ')?.querySelector('.program-seal-state')?.textContent==='Pausing…'&&!row('IDLEQQ').querySelector('.program-seal-cancel'));
      const pauseMessage='Working now: pause it once its work stops';
      Object.assign(pausedEntry,{state:'refused',ended_at:fx.now/1000,message:pauseMessage,reply:{ok:false,result:'refused',refusal:{class:'working',message:pauseMessage}}});await refresh();
      check(label+' a refused pause shows its message with ✕ on the row',
        row('IDLEQQ')?.textContent.includes(pauseMessage)&&!!row('IDLEQQ').querySelector('.program-seal-dismiss'));
      click(row('IDLEQQ').querySelector('.program-seal-dismiss'));await settle();
      check(label+' ✕ dismisses that pause row',!row('IDLEQQ')?.querySelector('.program-seal-dismiss'));
      show('QUICKA');
      check(label+' Pause is disabled while a member is working, with the working title',
        !!action('program-pause')&&action('program-pause').disabled&&action('program-pause').title==='Working now: pause it once its work stops');
      // Bulk (the selection bar's Actions): the paused programs are selected beside an idle one.
      show('PAUSEF');click(action('select'));await settle();
      for(const core of ['PAUSEQ','IDLEQQ'])click(row(core).querySelector('.program-select'));
      strip.tick(true);
      check(label+' the paused full, paused quick and idle programs are selected for the bulk check',
        [...api.state.select.cores].sort().join()==='IDLEQQ,PAUSEF,PAUSEQ');
      click(bar().querySelector('.sidebar-menu-toggle'));
      const pausePanel=d.querySelector('.rs-bulk-menu:not([hidden])'),bulkItem=what=>pausePanel?.querySelector('[data-bulk="'+what+'"]');
      check(label+' bulk Actions never counts a paused program in Seal and accept nor a paused quick one in Release, and has no Pause',
        !!bulkItem('accept')&&bulkItem('accept').dataset.menuLabel==='Seal and accept 1 of 3'&&
        !!bulkItem('release')&&bulkItem('release').dataset.menuLabel==='Release 2 of 3'&&
        ![...pausePanel.querySelectorAll('[data-bulk]')].some(node=>/pause/i.test(node.dataset.bulk+' '+(node.dataset.menuLabel||''))));
      click(bulkItem('accept'));await settle();
      const pauseAccept=post('/api/program-seal').at(-1)[2];
      check(label+' bulk Seal and accept posts only the unpaused eligible program',
        pauseAccept.batch===true&&pauseAccept.items.map(item=>item.core).join()==='IDLEQQ'&&pauseAccept.items.every(item=>item.outcome==='completed'));
      click(bar().querySelector('.select-bar-done'));strip.tick(true);
      show('PAUSEF');click(action('program-unpause'));await settle();
      const unpauseRequest=post('/api/program-seal').at(-1)[2];
      check(label+' Running Unpause posts one unpause for that core from this device',
        unpauseRequest.action==='unpause'&&unpauseRequest.via===PAUSE_VIA&&JSON.stringify(unpauseRequest.items)===JSON.stringify([{core:'PAUSEF'}]));
      check(label+' a queued unpause says Unpause queued, beside the pause marker it will lift',
        row('PAUSEF')?.querySelector('.program-seal-state')?.textContent==='Unpause queued'&&
        row('PAUSEF')?.querySelector('.program-pause-marker')?.textContent==='⏸ paused · since '+PAUSE_DAY&&!!row('PAUSEF').querySelector('.program-seal-cancel'));
      const unpauseEntry=fx.seals.queue.entries.at(-1);
      click(row('PAUSEF').querySelector('.program-seal-cancel'));await settle();
      check(label+' Cancel takes the queued unpause back through the same route',
        unpauseEntry.state==='cancelled'&&post('/api/program-seal').at(-1)[2].action==='cancel');
      show('PAUSEF');click(action('program-unpause'));await settle();
      Object.assign(fx.seals.queue.entries.at(-1),{state:'running',started_at:fx.now/1000});await refresh();
      check(label+' a running unpause says Unpausing… with no Cancel',
        row('PAUSEF')?.querySelector('.program-seal-state')?.textContent==='Unpausing…'&&!row('PAUSEF').querySelector('.program-seal-cancel'));
      Object.assign(fx.seals.queue.entries.at(-1),{state:'done',ended_at:fx.now/1000,message:'Unpaused.',reply:{ok:true,result:'unpaused'}});
      delete fx.pauses.PAUSEF;fx.programs.find(program=>program.core==='PAUSEF').group='forgettable';
      await api.loadProgramCards(true);strip.tick(true);
      show('PAUSEF');
      check(label+' after the unpause the marker clears and the menu offers Pause again',
        !row('PAUSEF')?.querySelector('.program-pause-marker')&&!!action('program-pause')&&!action('program-unpause'));
      check(label+' no new transport, confirmation or page error', !fx.paneReads.length && !fx.confirms && !fx.errors.length);
      strip.stop();
    }
    document.body.dataset.testPassed = 'true';
  } catch (error) {
    checks.push({name: 'Exception', passed: false, error: String(error.stack || error), sourceErrors: window.runningMenuFixture?.errors});
    document.body.dataset.testPassed = 'false';
  }
  output();
})();
