/* Actual shared renderer/CSS, local-file-shaped data and inert HTTP. No live process or user storage. */
(async()=>{
  const checks=[],check=(name,ok)=>{checks.push({name,passed:!!ok});if(!ok)throw Error(name);};
  const sleep=ms=>new Promise(r=>setTimeout(r,ms)),until=async(fn,name)=>{for(let i=0;i<200;i++){if(fn())return;await sleep(10);}throw Error(name+' did not settle');};
  const phone=document.body.dataset.phone==='true',shot=new URLSearchParams(location.search).get('shot');
  const output=()=>{document.getElementById('results').textContent=JSON.stringify({passed:checks.filter(c=>c.passed).length,failed:checks.filter(c=>!c.passed).length,checks},null,2);};
  const stop=name=>{if(shot!==name)return false;document.body.dataset.testPassed='true';output();return true;};
  try {
    const now=Date.now()/1000,U=n=>String(n).padStart(8,'0')+'-0000-4000-8000-000000000000';
    const fx=window.cardsFixture={calls:[],errors:[],pins:{},programs:[],rows:[],max:[],holdFresh:false,releaseFresh:null,holdList:false,releaseList:null,holdRestore:false,releaseRestore:null,failWrite:false,store:new Map(),
      pauses:{},confirms:0,
      seals:{sealed:{},reopened:[],queue:{paused:null,entries:[]}},sealSeq:0,allRows:[]}; // allRows: live only under Everything live
    // The seals block the ten-second cards answer and every seal POST carry (server _seal_block).
    fx.sealBlock=()=>({sealed:fx.seals.sealed,reopened:fx.seals.reopened,queue:fx.seals.queue&&{...fx.seals.queue,as_of:Date.now()/1000},scan_as_of:fx.scan?.as_of ?? null});
    fx.scan=null; // the server's status scan (GET /api/program-seal), set by the seal-filter checks
    window.opcProgramCards=on=>{fx.max.push(on);return on;};
    for(let i=1;i<=25;i++) {
      const core='CARD'+String(i).padStart(2,'0'),group=i<=3?'needs_you':i===4?'running':i<25?'forgettable':'unjudged';
      fx.pins['program:'+core]={pinned_at:now-1000+i};
      fx.programs.push({core,title:['Repair the launch path','Read the account switch result','Choose the rollout order','Build the program cards'][i-1] || 'Finished program '+i,
        kind:'quick',group,originalGroup:group,reason:group==='needs_you'?'owed':group==='running'?'no result yet':group==='forgettable'?'done; nothing owed':'no card',
        live:i===4,sealed:false,mark:null,starred:true,root:'[ap:'+core+']',card:i===25?null:U(i),from_workflowy_at:now-400,
        purpose:i===25?null:{text:'Keep the work easy to scan on Dan’s desktop and phone. This is the purpose of program '+i+'.',at:now-900,by:'Manager',rev:1},
        progress:i===25?null:{text:'~40% · Leg 3 of 5: the App rows',at:now-600,by:'Conductor -001'},
        result:i===4 || i===25?null:{text:'The change is landed and checked. Dan can read this result without leaving his conversation.',at:now-400,by:'Conductor -001',state:'done'},
        owed:i===25?null:{items:i<=3?[{id:'owed-'+i,text:'try the result and choose the next step.',owners:['dan'],state:'open',action_kind:'action',urgency:'normal'}]:[],at:now-400,by:'Conductor -001'}});
      fx.rows.push({uuid:U(i),executionId:'cc-'+U(i),sessionRef:'ref'+i,generation:1,source:'host',role:'conductor',displayRole:'conductor',roleSource:'host',
        title:'[ap:'+core+']-001 · ⚡ '+fx.programs.at(-1).title,cwd:'/fixture',createdAt:now-2000+i,lifecycle:i===4?'live':'ended',state:i===4?'ready':'exited',
        capabilities:{nativeInput:false},scopes:[{label:'main',scopeRef:'main'}],liveState:{primary_turn_open:i===4,background_tasks:{}},
        lineage:{program:core,kind:'conductor',conductorN:1,quickProgram:true,managerSession:'232',title:'[ap:'+core+']-001 · ⚡ '+fx.programs.at(-1).title}});
    }
    const names=['needs_you','running','paused','forgettable','unjudged'];
    fx.snapshot=core=>({schemaVersion:1,as_of:Date.now()/1000,card_cores:fx.programs.filter(p=>p.card).map(p=>p.core),seals:fx.sealBlock(),
      pauses:{...fx.pauses},
      ...(core?{program:{...fx.programs.find(p=>p.core===core),starred:!!fx.pins['program:'+core]}}:{groups:names.map(key=>({key,programs:fx.programs.filter(p=>p.group===key&&fx.pins['program:'+p.core]).map(p=>({...p,starred:true}))}))})});
    const base=new URL('../static/',location.href),read=async p=>(p==='conversation.js'?await fetch(new URL('conversation-row.js',base)).then(async r=>r.ok?(await r.text())+'\n':''):'')+await (await fetch(new URL(p,base))).text()+
      (p==='conversation.js'?await fetch(new URL('conversation-rounds.js',base)).then(async r=>{if(r.status===404)return '';if(!r.ok)throw Error('Rounds loader response: '+r.status);return '\n'+await r.text();}):'')+
      (p==='conversation.js'||p==='sessions.css'?await fetch(new URL(p==='conversation.js'?'conversation-presenter.js':'conversation-presenter.css',base)).then(async r=>r.ok?'\n'+await r.text():''):'');
    const [html,css,conversationReader,selection,model,viewer,order,phoneCss,glare,marksJs,shim]=await Promise.all([phone?'m-programs.html':'sessions.html','sessions.css','conversation-reader.js','conversation.js','conversation-selection.js','sessions.js','manager-order.js','m-programs.css','glare.css',
      'marks.js','../tests/marks-legacy-shim.js'].map(read));
    const core=await (await fetch(new URL('../../chrome-extension/codenomad-session-watcher/tool-preview-core.js',base))).text();
    const mock=`
      const fixture=parent.cardsFixture;addEventListener('error',e=>fixture.errors.push(e.message));addEventListener('unhandledrejection',e=>fixture.errors.push(String(e.reason)));
      const fixtureMeta={schema_version:1,commit:'fixture',note_parts:{labels:{dan:'Dan',summary:'Summary'}},standing_agents:[{id:'allocator',name:'Allocator'},{id:'inbox',name:'Inbox'}],stamp_rows:{roles:[{seat_role_id:'manager',display_label:'Manager'},{seat_role_id:'conductor',display_label:'Conductor'}],role_colors:{}},identities:{anchor:{pattern:'^\\\\[ap:([A-Z0-9]{6})\\\\]$',inline_pattern:'\\\\[ap:[A-Z0-9]{6}\\\\]'},manager_session:{prefix:'Manager-Session-',pattern:'^(?:Manager-Session-)?(\\\\d+(?:-[a-z])?)$'},memory:{patterns:{DR:'^DR-\\\\d{8}-\\\\d{3,}$'}}},semantic_kinds:['user','assistant','toolCarrier','receipt','task','meta','system','shell','unknown']};
      window.opcAppMetadata={get:()=>fixtureMeta,ready:async()=>fixtureMeta,...fixtureMeta};
      window.setInterval=()=>0;window.BroadcastChannel=class{postMessage(){}};
      window.confirm=()=>{fixture.confirms++;return true;};
      Object.defineProperty(window,'localStorage',{value:{getItem:k=>fixture.store.get(k)||null,setItem:(k,v)=>fixture.store.set(k,v),removeItem:k=>fixture.store.delete(k)}});
      window.fetch=async(url,options={})=>{
        const u=new URL(url,'http://fixture'),method=options.method||'GET',args=options.body?JSON.parse(options.body):null;fixture.calls.push([String(url),method,args]);
        if(fixture.failWrite&&method==='POST')return new Response(JSON.stringify({error:'fixture write failed'}),{status:503});
        let data;
        if(u.pathname==='/api/program-cards'){
          if(u.searchParams.has('fresh')){
            if(fixture.holdFresh)await new Promise(resolve=>fixture.releaseFresh=resolve);
            const p=fixture.programs.find(p=>p.core===u.searchParams.get('core'));p.purpose.text='Hand-edited purpose, healed locally';p.purpose.at=Date.now()/1000;p.updated_at=p.purpose.at;
          }
          data=fixture.snapshot(u.searchParams.get('core'));
          if(!u.searchParams.has('core')&&fixture.holdList){fixture.holdList=false;await new Promise(resolve=>fixture.releaseList=resolve);}
        }else if(u.pathname==='/api/program-cards/clear'){
          const cleared=[];for(const core of args.cores){const key='program:'+core;if(fixture.pins[key]){cleared.push({core,...fixture.pins[key]});delete fixture.pins[key];}}
          data={schemaVersion:1,cleared,pins:fixture.pins};
        }else if(u.pathname==='/api/program-cards/restore'){
          if(fixture.holdRestore)await new Promise(resolve=>fixture.releaseRestore=resolve);
          for(const entry of args.cleared){const {core,...pin}=entry;fixture.pins['program:'+core]??=pin;}data={schemaVersion:1,restored:args.cleared,pins:fixture.pins};
        }else if(u.pathname==='/api/program-seal'&&method==='GET'){data={schemaVersion:1,...fixture.sealBlock(),scan:fixture.scan};
        }else if(u.pathname==='/api/program-seal'&&method==='POST'){
          // A fake of the one server queue: a press only queues; the test moves entries on as the worker would.
          const q=fixture.seals.queue,entry=(core,action,extra)=>({id:'seal'+(++fixture.sealSeq),core,action,via:args.via,outcome:null,clear_star:false,batch:null,
            state:'queued',queued_at:Date.now()/1000,started_at:null,ended_at:null,message:null,reply:null,...extra});
          let result;
          if(args.action==='seal'){const batch=args.batch?'batch'+(++fixture.sealSeq):null;
            result={queued:args.items.map(item=>entry(item.core,'seal',{outcome:item.outcome,clear_star:!!item.clear_star,batch}))};q.entries.push(...result.queued);}
          else if(args.action==='release'||args.action==='release_revoke'||args.action==='pause'||args.action==='unpause'){
            result={queued:args.items.map(item=>entry(item.core,args.action))};q.entries.push(...result.queued);}
          else if(args.action==='unseal'){result={unseal:args.cores.map(core=>entry(core,'reopen'))};q.entries.push(...result.unseal);}
          else if(args.action==='cancel'){result={cancelled:q.entries.filter(e=>e.state==='queued'&&((args.ids||[]).includes(e.id)||args.batch&&e.batch===args.batch)).map(e=>{e.state='cancelled';return e.id;})};}
          else if(args.action==='resume'){q.paused=null;result={resumed:true};}
          else if(args.action==='dismiss'){q.entries=q.entries.filter(e=>!args.ids.includes(e.id));result={dismissed:true};}
          data={schemaVersion:1,...result,...fixture.sealBlock()};
        }else if(u.pathname==='/api/pins'){
          if(args&&Object.hasOwn(args,'mark')){const p=fixture.programs.find(p=>'program:'+p.core===args.key);if(fixture.pins[args.key]){
            if(args.mark)fixture.pins[args.key].mark=args.mark;else delete fixture.pins[args.key].mark;
            p.mark=args.mark;p.group=args.mark?'needs_you':p.originalGroup;p.reason=args.mark?'kept':'done; nothing owed';}}
          else if(args){if(args.pinned)fixture.pins[args.key]??={pinned_at:Date.now()/1000};else delete fixture.pins[args.key];}
          data={schemaVersion:1,pins:fixture.pins};
        }else if(u.pathname==='/api/claude/sessions')data={schemaVersion:1,backend:'claude',sessions:u.searchParams.get('view')==='all'?[...fixture.rows,...fixture.allRows]:fixture.rows,hasMore:false,status:'complete'};
        else if(u.pathname==='/api/opencode/programs')data={schemaVersion:1,backend:'opencode',status:'complete',sessions:[],observedAt:Date.now()/1000};
        else if(u.pathname==='/api/claude/turns')data={schemaVersion:1,backend:'claude',turnFacts:null};
        else data={schemaVersion:1,status:'unavailable',backend:'opencode',error:'not needed',sessions:[]};
        return new Response(JSON.stringify(data));};`;
    const frame=document.getElementById('cards-page'),safe=s=>s.replace(/<\/script/gi,'<\\/script');
    const ready=new Promise(r=>frame.onload=r);
    frame.srcdoc=html.replace(/<link[^>]+>/g,'').replace(/<script[^>]*src="[^"]+"><\/script>/g,'')
      .replace('</head>',()=>'<style>'+css+(phone?phoneCss+glare:'')+'</style></head>')
      .replace('</body>',()=>[mock,shim+'\nwindow.fetch=legacyMarks(window.fetch);',core,order,marksJs,conversationReader,selection,model,viewer.replace("if(typeof document!=='undefined'","if(false && typeof document!=='undefined'"),
        'window.api=opcClaudeHistory.create(document);api.state.inventory=fixture.rows;api.state.inventoryAt=Date.now();api.state.oc={rows:[],status:"complete",observedAt:Date.now()};api.inventory();'].map(s=>'<script>'+safe(s)+'</script>').join('')+'</body>');
    await ready;await sleep(30);
    const w=frame.contentWindow,d=frame.contentDocument,api=w.api,style=n=>w.getComputedStyle(n);
    const press=node=>{if(!node)throw Error('missing press target');const panel=node.closest('.sidebar-menu-panel');if(panel?.hidden)panel.parentElement.querySelector('.sidebar-menu-toggle').click();check('action is visibly reachable',node.checkVisibility());if(phone){node.dispatchEvent(new w.PointerEvent('pointerdown',{bubbles:true,pointerType:'touch'}));
      check('a touch press never acts before lift',node.isConnected);node.dispatchEvent(new w.PointerEvent('pointerup',{bubbles:true,pointerType:'touch'}));
      for(let n=node;n;n=n.parentElement)n.dispatchEvent(new w.PointerEvent('pointerleave',{bubbles:false,pointerType:'touch'}));}
      check('the tap target stays mounted through lift',node.isConnected);node.click();};
    await api.loadStars();await api.loadProgramCards();api.inventory();
    // A fresh page folds Programs' home sections (README "Open/closed choices", 3dabcd2/4b1ae2a); this fixture browses the
    // program rows below them, so open every folded section by hand, as Dan would.
    await until(()=>d.querySelector('#sessions-list .session-group > h3'),'list sections');
    for(const key of [...api.state.sections.collapsed])d.querySelector('[data-group="'+key+'"] > h3')?.click();
    const head=core=>d.querySelector('.program-head[data-anchor="p:'+core+'"]');
    const overlay=()=>d.getElementById('program-cards-overlay'),body=()=>d.querySelector('.program-cards-body');
    const card=core=>d.querySelector('.program-card[data-core="'+core+'"]'),action=(core,what)=>card(core)?.querySelector('.program-card-'+what);
    const star=core=>head(core).querySelector('.session-star');
    check('all four server groups colour stars, running stays ordinary gold',style(star('CARD01')).color==='rgb(255, 141, 141)'&&style(star('CARD04')).color==='rgb(232, 189, 88)'&&style(star('CARD05')).color==='rgb(123, 219, 161)'&&star('CARD25').dataset.cardGroup==='unjudged');
    check('📇 exists only with a local card',!!head('CARD01').querySelector('.program-card-open')&&!head('CARD25').querySelector('.program-card-open'));
    check('◉ stays exposed; star and card are original program menu actions',head('CARD01').querySelector('.program-fold').checkVisibility()&&star('CARD01').closest('.sidebar-menu-panel')===head('CARD01').querySelector('.program-card-open').closest('.sidebar-menu-panel'));
    if(!phone)check('desktop program name stays on one line',style(head('CARD01').querySelector('.name-text')).whiteSpace==='nowrap');
    if(stop('sidebar'))return;
    fx.holdFresh=true;
    const selected=api.state.session,stored=JSON.stringify([...fx.store]),before=fx.calls.length;
    press(head('CARD01').querySelector('.program-card-open'));
    check('the single card paints cached text synchronously, outside the rebuilding list',!!overlay()&&body().textContent.includes('purpose of program 1')&&!d.getElementById('sessions-list').contains(overlay()));
    check('the popup prints Progress immediately after Purpose with its text and writer',
      [...card('CARD01').querySelectorAll('.program-card-part h3')].map(n=>n.textContent).join(',')==='Purpose,Progress,Result,Owed'&&
      card('CARD01').textContent.includes('~40% · Leg 3 of 5: the App rows')&&card('CARD01').textContent.includes('Conductor -001'));
    check('Keep and Clear stay usable during the fresh read',!action('CARD01','keep').disabled&&!action('CARD01','clear').disabled);
    await until(()=>fx.releaseFresh,'fresh read starts');fx.holdFresh=false;fx.releaseFresh();await until(()=>body().textContent.includes('Hand-edited purpose'),'fresh heal');
    check('fresh text updates in place with its engine updated stamp (no Workflowy caption)',body().textContent.includes('updated ')&&!body().textContent.includes('from Workflowy')&&fx.calls.slice(before).filter(([u])=>u.includes('fresh=1')).length===1);
    check('opening does not select, open View or write View history',api.state.session===selected&&JSON.stringify([...fx.store])===stored&&!fx.calls.slice(before).some(([u])=>/glimpse|view\/roots|events/.test(u)));
    if(phone){const r=overlay().getBoundingClientRect();check('phone sheet covers the frame, parent asked for the full screen',r.top===0&&r.left===0&&Math.abs(r.width-390)<1&&Math.abs(r.height-844)<1&&fx.max.at(-1)===true);
      check('Keep and Clear are thumb-sized',action('CARD01','keep').getBoundingClientRect().height>=44&&action('CARD01','clear').getBoundingClientRect().width>=48);
      d.documentElement.dataset.glare='on';check('glare brightens card stamps and lifts small type',style(card('CARD01').querySelector('.program-card-source')).color==='rgb(227, 232, 239)'&&parseFloat(style(card('CARD01').querySelector('.program-card-source')).fontSize)>=14);delete d.documentElement.dataset.glare;}
    if(stop('single'))return;
    d.dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));check('Esc closes, without changing the conversation',!overlay()&&api.state.session===selected);
    press(d.querySelector('.program-cards-open'));check('Cards lists all 25 favorites without a cap',d.querySelectorAll('.program-card').length===25);
    check('groups stay in server order',[...d.querySelectorAll('.program-cards-group')].map(n=>n.dataset.group).join(',')==='needs_you,running,forgettable,unjudged');
    check('Needs you is whole, Running has Purpose and Progress, forgettable and unjudged collapsed',!card('CARD01').classList.contains('collapsed')&&!card('CARD04').textContent.includes('Not yet recorded')&&card('CARD04').textContent.includes('~40% · Leg 3 of 5: the App rows')&&card('CARD05').classList.contains('collapsed')&&card('CARD25').classList.contains('collapsed'));
    if(stop('cards'))return;
    press(card('CARD05').querySelector('.program-card-name'));check('a tap expands the one-line card',!card('CARD05').classList.contains('collapsed')&&card('CARD05').textContent.includes('The change is landed'));
    const freshCalls=fx.calls.filter(([u])=>u.includes('fresh=1')).length;
    fx.programs[0].result.text='A newer locally written Result';await api.list();await until(()=>body().textContent.includes('A newer locally written Result'),'list-cycle refresh');
    check('existing list cycle updates the open popup locally, no Workflowy read',fx.calls.filter(([u])=>u.includes('fresh=1')).length===freshCalls);
    fx.programs[0].result.text='Latest local card while the inventory and conversation wait';
    api.state.inventoryBusy=api.state.pollBusy=true;api.state.sidebarNextPoll=0;await api.poll();
    await until(()=>body().textContent.includes('Latest local card while'),'local refresh bypasses slow readers');
    check('the existing poll clock refreshes local cards even while inventory and conversation are in flight',fx.calls.filter(([u])=>u.includes('fresh=1')).length===freshCalls);
    api.state.inventoryBusy=api.state.pollBusy=false;
    const held=card('CARD01');overlay().dispatchEvent(new w.PointerEvent('pointerdown',{bubbles:true,pointerType:'touch'}));
    fx.programs[0].purpose.text='A card update held while a finger is down';await api.loadProgramCards();
    check('background card arrival never rebuilds under a finger',card('CARD01')===held&&!held.textContent.includes('held while'));
    overlay().dispatchEvent(new w.PointerEvent('pointerup',{bubbles:true,pointerType:'touch'}));await sleep(300);
    check('the deferred update paints after lift',body().textContent.includes('held while a finger'));
    body().scrollTop=150;await sleep(250);
    const edge=body().getBoundingClientRect().top,anchor=[...body().querySelectorAll('.program-card')].find(n=>n.getBoundingClientRect().bottom>edge),anchorCore=anchor.dataset.core,anchorTop=anchor.getBoundingClientRect().top;
    fx.programs[0].purpose.text+='\nA taller paragraph above the reader.\nAnother line.\nAnother line.';await api.loadProgramCards();
    check('refresh preserves the same reading anchor within WebKit whole-pixel slack',Math.abs(card(anchorCore).getBoundingClientRect().top-anchorTop)<=2);
    body().scrollTop=0;await sleep(250);
    fx.holdList=true;const olderRead=api.loadProgramCards();await until(()=>fx.releaseList,'overlapping list read');
    press(action('CARD05','keep'));await until(()=>fx.pins['program:CARD05'].mark==='keep'&&!api.state.cards.pending.size,'Keep ACK');
    fx.releaseList();await olderRead;
    await until(()=>card('CARD05').dataset.group==='needs_you','Keep group');
    check('Keep uses pins mark and displays the server regroup',action('CARD05','keep').getAttribute('aria-pressed')==='true'&&fx.calls.some(([u,m,b])=>u==='/api/pins'&&m==='POST'&&b.mark==='keep'));
    check('the existing card Keep also changes its program menu to Remove Keep',
      head('CARD05').querySelector('.program-keep')?.dataset.menuLabel==='Remove Keep');
    check('a stale in-flight list cannot swallow the post-action local refresh',card('CARD05').dataset.group==='needs_you');
    press(action('CARD05','keep'));await until(()=>!fx.pins['program:CARD05'].mark&&!api.state.cards.pending.size,'unkeep ACK');await until(()=>card('CARD05').dataset.group==='forgettable','unkeep group');
    check('Keep again removes only the mark',fx.pins['program:CARD05'].pinned_at===now-995);
    check('the card undo restores the ordinary menu Keep action',
      head('CARD05').querySelector('.program-keep')?.dataset.menuLabel==='Keep');
    const originals=JSON.parse(JSON.stringify(fx.pins)),saw=fx.snapshot().groups.find(g=>g.key==='forgettable').programs.map(p=>p.core),clearAll=d.querySelector('.program-cards-clear-all');
    // Another favorite arrives and one shown recommendation changes AFTER the rendered N: clear exactly what was seen.
    fx.programs.push({...fx.programs[5],core:'EXTRA1',title:'Arrived after the view'});fx.pins['program:EXTRA1']={pinned_at:now};fx.programs[4].group='needs_you';
    press(clearAll);await until(()=>api.state.cards.undo.length&&!api.state.cards.pending.size,'Clear all ACK');
    const posted=fx.calls.filter(([u,m])=>u==='/api/program-cards/clear'&&m==='POST').at(-1)[2];
    check('Clear all N sends exactly the rendered cores, never a re-evaluated group',JSON.stringify(posted.cores)===JSON.stringify(saw)&&!Object.hasOwn(posted,'group')&&saw.every(c=>!fx.pins['program:'+c])&&!!fx.pins['program:EXTRA1']);
    fx.holdRestore=true;press(d.querySelector('.program-card-undo-button'));await until(()=>fx.releaseRestore,'restore in flight');
    // Every ★ write is one ordered chain now (the marks layer's, and the page's own starWrite): a Keep pressed while the
    // Undo's restore is in flight queues behind it and cannot finish first.
    press(action('CARD01','keep'));await sleep(20);
    check('another star action pressed while Undo waits queues behind it and never re-enables the Undo',api.state.cards.undoBusy&&d.querySelector('.program-card-undo-button').disabled&&!fx.pins['program:CARD01'].mark);
    fx.holdRestore=false;fx.releaseRestore();await until(()=>!api.state.cards.undo.length&&!api.state.cards.pending.size,'Undo and the queued Keep ACK');
    await until(()=>fx.pins['program:CARD01']?.mark==='keep','the queued Keep after the Undo');
    check('Undo restores every original pinned_at',saw.every(c=>JSON.stringify(fx.pins['program:'+c])===JSON.stringify(originals['program:'+c])));
    await until(()=>card('CARD01'),'card after undo');press(action('CARD01','clear'));await until(()=>api.state.cards.undo.length&&!api.state.cards.pending.size,'single Clear ACK');
    check('each card has Clear, which only unstars',!fx.pins['program:CARD01']&&fx.programs.some(p=>p.core==='CARD01'));
    api.openProgramCards('CARD01');await until(()=>api.state.cards.byCore.get('CARD01')?.starred===false,'unstarred single card');
    press(action('CARD01','keep'));await until(()=>!api.state.cards.pending.size,'unstarred Keep');
    check('an unstarred card stays readable and Keep never invents a star',!fx.pins['program:CARD01']&&card('CARD01').textContent.includes('Not starred'));
    // Dan, 2026-11-21: the Undo is one inline row in the Cards overlay's top, no bottom toast; closing the overlay
    // keeps the undo itself, and reopening shows the row again.
    api.closeProgramCards();check('the Undo survives closing the popup in state (its row lives in the overlay)',api.state.cards.undo.length>0&&!d.querySelector('#program-card-undo')&&!d.querySelector('#program-toasts'));
    api.openProgramCards('CARD01');await sleep(20);check('reopening the overlay shows the Undo row again',!!d.querySelector('.program-card-undo-button'));
    press(d.querySelector('.program-card-undo-button'));await until(()=>!!fx.pins['program:CARD01']&&!api.state.cards.pending.size,'reopened-overlay Undo');
    api.openProgramCards('CARD01');await sleep(20);fx.failWrite=true;press(action('CARD01','keep'));await until(()=>!api.state.cards.pending.size,'failed Keep');
    check('failed action leaves the card visible and buttons available',!!card('CARD01')&&!action('CARD01','keep').disabled&&!action('CARD01','clear').disabled);fx.failWrite=false;
    if(!phone){overlay().click();check('a desktop click outside closes the pop-over',!overlay());}else{api.closeProgramCards();check('closing the phone sheet restores its parent hook',fx.max.at(-1)===false);}
    // ---- Sealing from the app: every press is one POST /api/program-seal; the ten-second cards answer carries the rest.
    const VIA=phone?'app:phone':'app:desktop',SEALED_AT=Date.UTC(2026,9,28,12),MARKER='🔒 sealed Oct 28 · ';
    const lastSeal=()=>fx.calls.filter(([u,m])=>u==='/api/program-seal'&&m==='POST').at(-1)?.[2];
    const entryOf=(core,action='seal')=>fx.seals.queue.entries.findLast(e=>e.core===core&&e.action===action);
    const settled=name=>until(()=>!api.state.seals.pending.size&&!api.state.cards.pending.size,name);
    // The phone sheet holds a repaint for ~220 ms after a touch lifts (finger-held refreshes), so wait that out there.
    const refresh=async()=>{await api.loadProgramCards();api.inventory(true);await sleep(phone?300:20);};
    const menuItem=(core,what)=>head(core)?.querySelector('[data-seal-action="'+what+'"]');
    // What a ⋯ item visibly says: its own text, then the menu's ::after (its data-menu-label).
    const seen=n=>n?[n.textContent,w.getComputedStyle(n,'::after').content.replace(/^"(.*)"$/u,'$1')].filter(s=>s && s!=='none' && s!=='normal').join(' '):null;
    const rowLine=core=>head(core)?.parentElement.querySelector(':scope > .program-seal-line'),cardLine=core=>card(core)?.querySelector('.program-seal-line');
    // No seal ever toasts (Dan, 2026-11-18), and no bottom stack exists any more (Dan, 2026-11-21): any toast-shaped
    // node at all — seal or card — is a failure.
    const toasts=()=>[...d.querySelectorAll('.program-seal-toast, #program-toasts > *, .program-card-undo:not(button), .rounds-toast, .opc-star-note')];
    // A program whose seal cleared its ★ leaves the ★ list; its row, and ⋯ Unseal, are under Show → 🔒 Sealed.
    const sealedView=async on=>{const show=d.getElementById('sessions-role');if(on)sealedView.was=show.value;show.value=on?'seal:sealed':sealedView.was;
      show.dispatchEvent(new w.Event('change'));await until(()=>!api.state.seals.scanBusy,'scan read');api.inventory(true);await sleep(phone?300:20);};
    const reply=(outcome,extra={})=>({ok:true,result:'sealed',outcome,seal:'[ap:SEAL00]',placement:'root',root_archived:false,writes:3,warnings:[],refusal:null,star:null,message:'Sealed',...extra});
    // As the worker would: an entry finishes; a done seal joins the index, a done reopen leaves it for Seal again.
    const finish=(e,state,answer)=>{Object.assign(e,{state,started_at:Date.now()/1000-2,ended_at:Date.now()/1000,reply:answer,message:answer?.message??null});
      if(state==='done'&&e.action==='seal'){fx.seals.sealed[e.core]={sealed_at:SEALED_AT,seal:'[ap:SEAL00]',via:e.via,outcome:answer.outcome};fx.seals.reopened=fx.seals.reopened.filter(c=>c!==e.core);}
      if(state==='done'&&e.action==='reopen'){delete fx.seals.sealed[e.core];fx.seals.reopened.push(e.core);}};
    await refresh();
    const keepBefore=JSON.stringify(fx.pins['program:CARD05']),keepPosts=fx.calls.filter(([u,m])=>u==='/api/pins'&&m==='POST').length,
      sealPosts=fx.calls.filter(([u,m])=>u==='/api/program-seal'&&m==='POST').length;
    check('a program menu explains the existing Keep mark and its limits beside Seal and Release',
      seen(menuItem('CARD05','program-keep'))==='✓ Keep'&&
      /Needs you.*daily archive.*does not pin Workflowy pages.*manual Seal or Release/.test(menuItem('CARD05','program-keep').title));
    press(menuItem('CARD05','program-keep'));await settled('menu Keep');await refresh();
    check('menu Keep uses the card mark route, preserves the star and changes the server card group',
      fx.pins['program:CARD05'].mark==='keep'&&fx.pins['program:CARD05'].pinned_at===JSON.parse(keepBefore).pinned_at&&
      api.state.cards.byCore.get('CARD05').group==='needs_you'&&seen(menuItem('CARD05','program-keep'))==='↩ Remove Keep'&&
      fx.calls.filter(([u,m])=>u==='/api/pins'&&m==='POST').length===keepPosts+1&&
      fx.calls.filter(([u,m])=>u==='/api/program-seal'&&m==='POST').length===sealPosts);
    press(menuItem('CARD05','program-keep'));await settled('menu Remove Keep');await refresh();
    check('Remove Keep restores the exact star entry and ordinary grouping without sealing or releasing',
      JSON.stringify(fx.pins['program:CARD05'])===keepBefore&&api.state.cards.byCore.get('CARD05').group==='forgettable'&&
      fx.calls.filter(([u,m])=>u==='/api/program-seal'&&m==='POST').length===sealPosts);
    const keptStar=fx.pins['program:CARD05'];delete fx.pins['program:CARD05'];await api.loadStars();api.inventory(true);
    check('an unstarred program has no ineffective Keep item',!menuItem('CARD05','program-keep'));
    fx.pins['program:CARD05']=keptStar;await api.loadStars();await refresh();
    check('quick-program Release stays beside Seal and explains the full-program grace, daily quick-program limit, Keep and manual cut',
      seen(menuItem('CARD02','program-release'))==='📤 Release'&&!!menuItem('CARD02','program-seal')&&
      fx.programs.find(p=>p.core==='CARD02').kind==='quick'&&
      ['For full programs','already-frozen','two-day grace','unfinished and pinned pages stay','later work cancels the release',
        'For quick programs, Release moves no pages at the daily archive','Keep, not Release, prevents automatic sealing of a done quick program',
        "manual archive cut can still use a quick program's release"].every(text=>menuItem('CARD02','program-release').title.includes(text))&&
      !menuItem('CARD02','program-release-revoke'));
    press(menuItem('CARD02','program-release'));await settled('Release');api.inventory(true);
    check('Release posts one core and the actual device through the seal route, with no seal outcome or star write',
      JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'release',via:VIA,items:[{core:'CARD02'}]})&&
      rowLine('CARD02')?.textContent.includes('Release queued')&&!menuItem('CARD02','program-release')&&!menuItem('CARD02','program-seal'));
    Object.assign(entryOf('CARD02','release'),{state:'running'});await refresh();
    check('Release progress is not called Sealing',rowLine('CARD02')?.querySelector('.program-seal-state')?.textContent==='Releasing…');
    finish(entryOf('CARD02','release'),'done',{ok:true,message:'Release recorded.'});await refresh();
    check('the successful queue receipt offers Revoke release as Undo without sealing or clearing its star',
      seen(menuItem('CARD02','program-release-revoke'))==='↩ Revoke release'&&!!menuItem('CARD02','program-seal')&&
      !fx.seals.sealed.CARD02&&!!fx.pins['program:CARD02']&&rowLine('CARD02')?.textContent.includes('Release recorded here'));
    press(menuItem('CARD02','program-release-revoke'));await settled('Revoke release');api.inventory(true);
    check('Revoke release posts through the same route with the same device',
      JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'release_revoke',via:VIA,items:[{core:'CARD02'}]})&&
      rowLine('CARD02')?.textContent.includes('Revoke release queued'));
    finish(entryOf('CARD02','release_revoke'),'done',{ok:true,message:'Release revoked.'});await refresh();
    check('a successful revoke removes that Undo and leaves ordinary Release and Seal available',
      !menuItem('CARD02','program-release-revoke')&&!!menuItem('CARD02','program-release')&&!!menuItem('CARD02','program-seal')&&!rowLine('CARD02'));
    press(menuItem('CARD02','program-release'));await settled('Release on an older daemon');
    finish(entryOf('CARD02','release'),'refused',{ok:false,refusal:{class:'unavailable'},message:'The daemon has no node.freeze.release yet'});await refresh();
    check('an unavailable release verb is a plain refusal on the existing row, not a crash or a known release',
      rowLine('CARD02')?.textContent.includes('no node.freeze.release yet')&&!menuItem('CARD02','program-release-revoke'));
    press(rowLine('CARD02').querySelector('.program-seal-dismiss'));await settled('dismiss Release refusal');api.inventory(true);
    check('⋯ offers Seal, plus Seal and accept only where the card says done with nothing owed, each item saying its words once',seen(menuItem('CARD06','program-seal'))==='🔒 Seal'&&
      seen(menuItem('CARD06','program-seal-accept'))==='✓ Seal and accept'&&!!menuItem('CARD02','program-seal')&&!menuItem('CARD02','program-seal-accept')&&!menuItem('CARD06','program-unseal'));
    check('a running program still offers Seal: the script refuses it plainly',!!menuItem('CARD04','program-seal'));
    check('the seal items join the same program menu as ★ and 📇',menuItem('CARD06','program-seal').closest('.sidebar-menu-panel')===star('CARD06').closest('.sidebar-menu-panel'));
    press(menuItem('CARD02','program-seal'));await settled('⋯ Seal');api.inventory(true);
    check('⋯ Seal posts exactly one stopped seal from this device',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'seal',via:VIA,items:[{core:'CARD02',outcome:'stopped',clear_star:false}]}));
    check('a queued press says Queued with Cancel on its row, and ⋯ offers no second Seal',rowLine('CARD02')?.textContent.includes('Queued')&&!!rowLine('CARD02').querySelector('.program-seal-cancel')&&!menuItem('CARD02','program-seal'));
    check('a queued seal does not gate the independent existing Keep mark',!!menuItem('CARD02','program-keep')&&!menuItem('CARD02','program-keep').disabled);
    const cancelled=entryOf('CARD02').id;press(rowLine('CARD02').querySelector('.program-seal-cancel'));await settled('Cancel');api.inventory(true);
    check('Cancel posts that entry and the row clears',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'cancel',ids:[cancelled]})&&!rowLine('CARD02')&&!!menuItem('CARD02','program-seal'));
    press(menuItem('CARD06','program-seal-accept'));await settled('Seal and accept');
    check('⋯ Seal and accept posts outcome completed',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'seal',via:VIA,items:[{core:'CARD06',outcome:'completed',clear_star:false}]}));
    Object.assign(entryOf('CARD06'),{state:'running',started_at:Date.now()/1000});await refresh();
    check('a running press says Sealing…, with no Cancel',rowLine('CARD06')?.textContent.includes('Sealing…')&&!rowLine('CARD06').querySelector('.program-seal-cancel'));
    finish(entryOf('CARD06'),'done',reply('completed'));await refresh();
    check('a sealed row carries the marker (no trim date while its ★ holds it), and ⋯ offers Unseal instead of Seal',rowLine('CARD06')?.querySelector('.program-seal-marker')?.textContent===MARKER+'completed'&&
      seen(menuItem('CARD06','program-unseal'))==='🔓 Unseal'&&!menuItem('CARD06','program-seal')&&!menuItem('CARD06','program-seal-accept')&&!menuItem('CARD06','program-release'));
    check('a finished press raises no toast: the row’s 🔒 marker is the feedback',!toasts().length);
    await refresh();check('the next ten-second answer raises none either, and the finished id is remembered for a reload',!toasts().length&&JSON.parse(fx.store.get('pane_seal_seen') || '[]').includes(entryOf('CARD06').id));
    press(menuItem('CARD06','program-unseal'));await settled('⋯ Unseal');api.inventory(true);
    check('⋯ Unseal posts the core from this device, and its row says Unseal queued',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'unseal',via:VIA,cores:['CARD06']})&&rowLine('CARD06')?.textContent.includes('Unseal queued'));
    finish(entryOf('CARD06','reopen'),'done',{ok:true,result:'reopened',outcome:null,refusal:null,star:null,message:'Unsealed. It can be resumed again.'});await refresh();
    check('a reopened program offers Seal again and no marker, with no toast',seen(menuItem('CARD06','program-seal'))==='🔒 Seal again'&&!rowLine('CARD06')&&!toasts().length);
    press(menuItem('CARD06','program-seal'));await settled('Seal again');
    check('Seal again is an ordinary stopped seal',JSON.stringify(lastSeal().items)===JSON.stringify([{core:'CARD06',outcome:'stopped',clear_star:false}]));
    api.inventory(true);press(rowLine('CARD06').querySelector('.program-seal-cancel'));await settled('cancel Seal again');
    // 📇 Cards: Seal & clear, Accept it / Just stop it, a refusal row; the row's ⋯ Unseal as the seal's Undo, its star put back.
    press(d.querySelector('.program-cards-open'));await until(()=>card('CARD07'),'Cards open');
    check('a plain card offers Seal & clear beside Keep and Clear; an Owed card offers Accept it and Just stop it instead',
      !!action('CARD07','seal')&&!!action('CARD07','keep')&&!!action('CARD07','clear')&&!action('CARD02','seal')&&!!action('CARD02','accept')&&!!action('CARD02','stop'));
    if(phone)check('the card seal buttons are thumb-sized',action('CARD02','accept').getBoundingClientRect().height>=44&&action('CARD07','seal').getBoundingClientRect().height>=44);
    const pin7=JSON.parse(JSON.stringify(fx.pins['program:CARD07']));
    press(action('CARD07','seal'));await settled('Seal & clear');
    check('Seal & clear posts outcome auto with clear_star',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'seal',via:VIA,items:[{core:'CARD07',outcome:'auto',clear_star:true}]}));
    check('its card says Queued with Cancel and offers no second seal',cardLine('CARD07')?.textContent.includes('Queued')&&!!cardLine('CARD07').querySelector('.program-seal-cancel')&&!action('CARD07','seal'));
    delete fx.pins['program:CARD07'];finish(entryOf('CARD07'),'done',reply('completed',{star:{key:'program:CARD07',entry:pin7}}));await refresh();
    check('the finished Seal & clear raises no toast, and the card leaves Cards with its star',!toasts().length&&!card('CARD07'));
    api.closeProgramCards();await refresh();await sealedView(true);
    const undoItem=()=>seen(menuItem('CARD07','program-unseal'));try{await until(()=>undoItem()==='🔓 Unseal and restore ★','Unseal and restore');}catch(_){}
    check('its Undo is the row’s ⋯ under 🔒 Sealed, which says it puts back the ★ the seal cleared ['+undoItem()+']',undoItem()==='🔓 Unseal and restore ★');
    press(menuItem('CARD07','program-unseal'));await until(()=>!!fx.pins['program:CARD07'],'⋯ Unseal restores the star');await settled('⋯ Unseal and restore');
    const restored=fx.calls.filter(([u,m])=>u==='/api/program-cards/restore'&&m==='POST').at(-1)[2];
    check('⋯ Unseal posts an Unseal, then puts back the star the seal cleared with its original fields',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'unseal',via:VIA,cores:['CARD07']})&&
      restored.schemaVersion===1&&restored.cleared.length===1&&restored.cleared[0].core==='CARD07'&&restored.cleared[0].pinned_at===pin7.pinned_at&&JSON.stringify(fx.pins['program:CARD07'])===JSON.stringify(pin7)&&!toasts().length);
    await sealedView(false);press(d.querySelector('.program-cards-open'));await until(()=>card('CARD04'),'Cards open again');
    press(action('CARD04','seal'));await settled('Seal & clear on a running card');
    const running='Running: Conductor -001 cc-'+U(4)+' (1 background task). Can’t seal while it runs. Ask a Manager to stop it.',refused=entryOf('CARD04').id;
    finish(entryOf('CARD04'),'refused',{ok:false,result:'refused',outcome:null,refusal:{class:'running',message:running},star:null,message:running});await refresh();
    check('a refusal is a small row on its card and its program row, with the plain message and ✕, and no toast',cardLine('CARD04')?.querySelector('.program-seal-refusal')?.textContent.includes(running)&&
      !!cardLine('CARD04').querySelector('.program-seal-dismiss')&&rowLine('CARD04')?.querySelector('.program-seal-refusal')?.textContent.includes(running)&&!toasts().length&&!!fx.pins['program:CARD04']);
    press(cardLine('CARD04').querySelector('.program-seal-dismiss'));await settled('dismiss');api.inventory(true);
    check('✕ posts dismiss for that entry and the row leaves the card and the program row',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'dismiss',ids:[refused]})&&!cardLine('CARD04')&&!rowLine('CARD04'));
    press(action('CARD02','accept'));await settled('Accept it');
    check('Accept it posts completed with clear_star',JSON.stringify(lastSeal().items)===JSON.stringify([{core:'CARD02',outcome:'completed',clear_star:true}]));
    press(cardLine('CARD02').querySelector('.program-seal-cancel'));await settled('cancel Accept it');
    press(action('CARD03','stop'));await settled('Just stop it');
    check('Just stop it posts stopped with clear_star',JSON.stringify(lastSeal().items)===JSON.stringify([{core:'CARD03',outcome:'stopped',clear_star:true}]));
    const pin3=JSON.parse(JSON.stringify(fx.pins['program:CARD03']));delete fx.pins['program:CARD03'];
    finish(entryOf('CARD03'),'done',reply('stopped',{star:{key:'program:CARD03',entry:pin3}}));await refresh();
    check('a stopped seal that cleared its star raises no toast and leaves Cards',!toasts().length&&!card('CARD03'));
    api.closeProgramCards();
    press(menuItem('CARD25','program-seal'));await settled('⋯ Seal of an unfinished program');
    finish(entryOf('CARD25'),'done',reply('stopped'));await refresh();
    check('a stopped seal of an unfinished program raises no toast either: its row shows 🔒',!toasts().length&&!!rowLine('CARD25')?.querySelector('.program-seal-marker')?.textContent.startsWith('🔒 sealed'));
    // Seal & clear all N: one batch of exactly the rendered forgettable cores, and no toast when all of it has finished.
    fx.seals.sealed={};fx.seals.reopened=[];fx.seals.queue.entries=[];await refresh();
    press(d.querySelector('.program-cards-open'));await until(()=>d.querySelector('.program-cards-seal-all'),'Seal all button');
    const rendered=[...d.querySelectorAll('.program-cards-group[data-group="forgettable"] .program-card')].map(n=>n.dataset.core);
    check('Seal & clear all N sits beside Clear all N forgettable and counts the rendered cards',rendered.length>3&&d.querySelector('.program-cards-seal-all').textContent==='Seal & clear all '+rendered.length&&!!d.querySelector('.program-cards-clear-all'));
    press(d.querySelector('.program-cards-seal-all'));await settled('Seal all');
    const all=lastSeal(),batch=fx.seals.queue.entries.filter(e=>e.batch);
    check('Seal & clear all N posts one batch of exactly the rendered cores, auto with clear_star',all.action==='seal'&&all.via===VIA&&all.batch===true&&
      JSON.stringify(all.items)===JSON.stringify(rendered.map(core=>({core,outcome:'auto',clear_star:true})))&&batch.length===rendered.length&&new Set(batch.map(e=>e.batch)).size===1);
    // As the script does with clear_star: each finished seal takes its star off and returns it for Undo.
    const cleared=(e,outcome)=>{const pin=fx.pins['program:'+e.core];delete fx.pins['program:'+e.core];finish(e,'done',reply(outcome,{star:{key:'program:'+e.core,entry:pin}}));};
    for(const e of batch.slice(0,-1))cleared(e,'completed');await refresh();
    check('a Seal all raises no toast while any of it is still queued',!toasts().length&&cardLine(rendered.at(-1))?.textContent.includes('Queued')&&!d.querySelector('.program-cards-seal-all'));
    cleared(batch.at(-1),'stopped');await refresh();
    // Its Undo, one program at a time: each row's ⋯ Unseal and restore ★ (under 🔒 Sealed, now that their ★ are gone).
    check('a finished Seal all raises no toast',!toasts().length);
    api.closeProgramCards();await sealedView(true);
    // Every one with live rows (a card with no session, like EXTRA1, has no program row to list).
    const listed=rendered.filter(core=>fx.rows.some(r=>r.lineage?.program===core));
    const undoRows=()=>listed.filter(core=>head(core)),restoring=()=>undoRows().every(core=>seen(menuItem(core,'program-unseal'))==='🔓 Unseal and restore ★');
    try{await until(()=>{api.inventory(true);return undoRows().length===listed.length&&restoring();},'Seal all rows');}catch(_){}
    check('each program the Seal all sealed offers ⋯ Unseal and restore ★ under 🔒 Sealed ['+undoRows().length+' of '+listed.length+' rows; not listed: '+
      listed.filter(core=>!head(core)).join(',')+']',listed.length>3&&undoRows().length===listed.length&&restoring());
    await sealedView(false);press(d.querySelector('.program-cards-open'));await until(()=>d.querySelector('.program-cards-top'),'Cards open again');
    // A paused queue: one bar at the top of Programs and in the Cards pop-up, with Resume.
    fx.seals.queue.paused={class:'account',at:Date.now()/1000,message:'Seals are paused: Workflowy refused for the account (WFB(3)). Nothing is re-sent by itself; press Resume when it clears.'};await refresh();
    check('a paused queue shows one bar at the top of Programs and one in the Cards pop-up, each with its words and Resume',d.querySelectorAll('.program-seal-paused').length===2&&
      d.getElementById('sessions-seal-paused')?.textContent.includes('Workflowy refused for the account')&&!!d.querySelector('#sessions-seal-paused .program-seal-resume')&&!!d.querySelector('.program-cards-top .program-seal-paused .program-seal-resume'));
    press(d.querySelector('.program-cards-top .program-seal-resume'));await until(()=>!d.querySelector('.program-seal-paused'),'Resume clears both bars');
    check('Resume posts resume',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'resume'}));
    api.closeProgramCards();
    fx.failWrite=true;press(menuItem('CARD02','program-seal'));await settled('a failed seal request');fx.failWrite=false;api.inventory(true);
    check('a failed seal request says so and leaves Seal available',d.getElementById('sessions-notice').textContent.startsWith('Seal request was not saved')&&!!menuItem('CARD02','program-seal'));
    const queue=fx.seals.queue;fx.seals.queue=null;fx.seals.sealed={CARD02:{sealed_at:SEALED_AT,seal:'[ap:SEAL00]',via:VIA,outcome:'stopped'}};await refresh();
    check('with the server’s queue not running, the marker and Keep stay but no queue action is offered',
      !!rowLine('CARD02')?.querySelector('.program-seal-marker')&&!!menuItem('CARD02','program-keep')&&
      !d.querySelector('[data-seal-action]:not(.program-keep)'));
    fx.seals.queue=queue;fx.seals.sealed={};await refresh();
    // ---- The Show menu's seal filters over the status scan, Seal all shown, and the seal-record rows.
    const T=Math.floor(Date.now()/1000)-60,sealedAs={sealed_at:SEALED_AT,seal:'[ap:SEAL00]',via:'app:desktop',outcome:'stopped'};
    const hm=s=>{const at=new Date(s*1000),t=at.toTimeString().slice(0,5);return at.toDateString()===new Date().toDateString()?t:at.toLocaleDateString('en-US',{month:'short',day:'numeric'})+' '+t;};
    for(const p of fx.programs)fx.pins['program:'+p.core]??={pinned_at:now-500};
    for(const core of ['CARD05','CARD06','CARD24'])delete fx.pins['program:'+core];await api.loadStars();
    fx.seals={sealed:{CARD16:sealedAs,CARD17:sealedAs,CARD18:sealedAs,CARD20:sealedAs,GONE01:sealedAs},reopened:[],queue:{paused:null,entries:[]}};
    const scanRow=(core,word,extra={})=>({core,root:'[ap:'+core+']',title:fx.programs.find(p=>p.core===core)?.title || core,kind:'quick',status:word,word,finished:word==='Finished',finish:false,
      accepts:false,reopened:false,archived:false,pointer:null,owed:[],session_stars:0,error:null,as_of:T,...extra});
    fx.scan={as_of:T,running:false,error:null,notes_as_of:T,programs:[scanRow('CARD01','Finished',{owed:['Dan: try the result and choose the next step.']}),
      scanRow('CARD02','Halted'),scanRow('CARD03','Stopped midway'),scanRow('CARD04','Finished'),scanRow('CARD05','Finished',{accepts:true}),scanRow('CARD06','Finished'),
      ...['CARD07','CARD08','CARD09','CARD10','CARD11','CARD12','CARD13','CARD14','CARD15','CARD19'].map(core=>scanRow(core,'Finished',{accepts:true,archived:core==='CARD12'})),
      scanRow('CARD21','No result recorded'),scanRow('CARD22','Status unknown',{finish:true,status:'sealed in Workflowy · index line missing'}),scanRow('CARD23','Root unreadable'),
      scanRow('CARD24','Finished',{archived:true,session_stars:2}),scanRow('SCAN01','Finished',{accepts:true,archived:true,session_stars:1,title:'A finished program outside the window'}),
      scanRow('SCAN02','Halted',{owed:['Dan: answer — which rollout first?'],title:'A halted program outside the window'})],
      seal_notes:[{core:'CARD20',seal:'[ap:SEAL20]',state:'ok',note_archived:false,root_archived:true},{core:'CARD18',seal:'[ap:SEAL18]',state:'missing',note_archived:false,root_archived:false},
        {core:'CARD17',seal:'[ap:SEAL17]',state:'lost',note_archived:null,root_archived:true},{core:'CARD16',seal:'[ap:SEAL16]',state:'ok',note_archived:true,root_archived:true}]};
    const role=d.getElementById('sessions-role'),scanned=async()=>{await until(()=>!api.state.seals.scanBusy,'scan read');api.inventory(true);await sleep(phone?300:20);};
    const choose=async value=>{role.value=value;role.dispatchEvent(new w.Event('change'));await scanned();};
    const rescan=async()=>{await api.loadProgramCards();await scanned();};
    const group=()=>d.querySelector('.session-group[data-group="programs:seal"]'),sealHeadText=()=>group()?.querySelector('.seal-filter-head')?.textContent || '';
    const members=()=>[...(group()?.querySelectorAll('.program-head') || [])].map(n=>n.dataset.anchor.replace(/^(p|scan):/,''));
    const scanHead=core=>d.querySelector('.program-head[data-anchor="scan:'+core+'"]'),lineOf=core=>(head(core) || scanHead(core))?.parentElement.querySelector(':scope > .program-seal-line');
    const statusOf=core=>lineOf(core)?.querySelector('.program-seal-status')?.textContent,itemOf=(core,what)=>(head(core) || scanHead(core))?.querySelector('[data-seal-action="'+what+'"]');
    // Counted from here: the 🔒 Sealed visits above (the seal Undo checks) read it already, with no scan yet.
    const scanGets=()=>fx.calls.filter(([u,m])=>u==='/api/program-seal'&&m==='GET').length,getsBefore=scanGets();
    await rescan();
    check('a newer status scan is read once, by GET /api/program-seal, when the cards answer says it finished',scanGets()===getsBefore+1&&api.state.seals.scanRows.size===fx.scan.programs.length);
    check('the Show menu offers the three seal filters',['seal:unfinished','seal:finished','seal:sealed'].every(v=>!!role.querySelector('option[value="'+v+'"]'))&&
      role.querySelector('option[value="seal:finished"]').textContent==='🔓 Finished, not sealed');
    check('🗄️ record archived shows on a program row wherever the scan says its root is archived (no status word outside a seal filter)',lineOf('CARD12')?.textContent.includes('🗄️ record archived')&&
      !lineOf('CARD12').querySelector('.program-seal-status'));
    check('⋯ Seal and accept also shows when only the scan row says finished; Finish replaces Seal for a seal missing its index line',
      !!itemOf('CARD01','program-seal-accept')&&seen(itemOf('CARD22','program-seal'))==='Finish'&&!itemOf('CARD22','program-seal-accept')&&!itemOf('CARD02','program-seal-accept'));
    const calls=fx.calls.length;await choose('seal:unfinished');
    check('choosing a seal filter reads the scan once more',fx.calls.slice(calls).filter(([u,m])=>u==='/api/program-seal'&&m==='GET').length===1);
    check('⏳ Not finished: every unsealed program not Finished, ★ shown, a live one Running, a scan-only one drawn too',
      JSON.stringify(members().sort())===JSON.stringify(['CARD02','CARD03','CARD04','CARD21','CARD22','CARD23','CARD25','SCAN02'])&&!!scanHead('SCAN02'));
    check('each row shows its status word and as of; Running and an unscanned program carry no as of',statusOf('CARD02')==='Halted · as of '+hm(T)&&statusOf('CARD04')==='Running'&&
      statusOf('CARD25')==='Status unknown'&&statusOf('CARD22')==='sealed in Workflowy · index line missing · as of '+hm(T));
    check('Owed lines show on the row, and a scan-only row has ⋯ with Seal',lineOf('SCAN02')?.querySelector('.program-seal-owed')?.textContent==='Owed: Dan: answer — which rollout first?'&&
      seen(itemOf('SCAN02','program-seal'))==='🔒 Seal');
    check('⏳ has no Seal all, and its header says what it shows and when the status is from',!group().querySelector('.seal-filter-all')&&sealHeadText().includes('status as of '+hm(T))&&
      sealHeadText().includes('8 shown')&&!sealHeadText().includes('starred hidden'));
    await choose('seal:finished');
    const shown=members();
    check('🔓 Finished, not sealed: Finished programs not sealed, ★ hidden by default and counted in the header',
      JSON.stringify([...shown].sort())===JSON.stringify(['CARD05','CARD06','CARD24','SCAN01'])&&sealHeadText().includes('4 shown · 11 starred hidden'));
    check('🗄️ and the scan-only row’s ⋯ Seal and accept show in 🔓',lineOf('SCAN01')?.textContent.includes('🗄️ record archived')&&lineOf('CARD24')?.textContent.includes('🗄️ record archived')&&
      !!itemOf('SCAN01','program-seal-accept'));
    press(group().querySelector('.seal-filter-starred'));api.inventory(true);
    check('the ★ toggle shows the starred ones too',members().length===15&&sealHeadText().includes('15 shown')&&group().querySelector('.seal-filter-starred').textContent==='Hide starred');
    press(group().querySelector('.seal-filter-starred'));api.inventory(true);
    press(group().querySelector('.seal-filter-all'));
    check('Seal all shown opens one preview line, nothing sent: accepted, stopped and the session-star clause',sealHeadText().includes('Seal 4: 2 accepted, 2 stopped · 2 carry session stars.')&&
      group().querySelector('.seal-filter-go')?.textContent==='Seal 4'&&!!group().querySelector('.seal-filter-back')&&!fx.seals.queue.entries.length);
    press(group().querySelector('.seal-filter-back'));
    check('Cancel closes the preview without sending',!!group().querySelector('.seal-filter-all')&&!group().querySelector('.seal-filter-preview')&&!fx.seals.queue.entries.length);
    for(const row of fx.scan.programs)row.session_stars=0;fx.scan.as_of=T+30;await rescan();
    press(group().querySelector('.seal-filter-all'));
    check('with no session stars the preview drops that clause',sealHeadText().includes('Seal 4: 2 accepted, 2 stopped.')&&!sealHeadText().includes('session stars'));
    press(group().querySelector('.seal-filter-go'));await settled('Seal all shown');api.inventory(true);
    check('Seal N posts one auto batch of exactly the rows shown, no clear_star',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'seal',via:VIA,batch:true,items:shown.map(core=>({core,outcome:'auto'}))}));
    const sealAll=fx.seals.queue.entries.filter(e=>e.batch);
    check('the header shows the batch queued, with Cancel',group().querySelector('.seal-filter-progress')?.textContent.startsWith('Queued 4')&&!!group().querySelector('.seal-filter-cancel'));
    Object.assign(sealAll[0],{state:'running',started_at:Date.now()/1000});await refresh();
    check('progress shows in the header as Sealing X of N',group().querySelector('.seal-filter-progress')?.textContent.startsWith('Sealing 1 of 4'));
    // A press with no core has nothing pending to wait on: wait for its answer to reach the header.
    press(group().querySelector('.seal-filter-cancel'));await until(()=>{api.inventory(true);return sealAll.slice(1).every(e=>e.state==='cancelled')&&
      group().querySelector('.seal-filter-progress')?.textContent.startsWith('Sealing 1 of 1');},'the cancel answer');
    check('Cancel mid-run cancels the not-started rest of that batch',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'cancel',batch:sealAll[0].batch})&&
      sealAll.slice(1).every(e=>e.state==='cancelled')&&sealAll[0].state==='running'&&group().querySelector('.seal-filter-progress')?.textContent.startsWith('Sealing 1 of 1'));
    finish(sealAll[0],'done',reply('completed'));await refresh();
    check('when the batch finishes the header returns to Seal all shown, and no toast appears',!group().querySelector('.seal-filter-progress')&&!members().includes(sealAll[0].core)&&!toasts().length);
    fx.scan.error='the status scan passed its deadline';await choose('seal:finished');
    check('a failed scan says so once in the header and the list stays',sealHeadText().includes('status from '+hm(T+30)+'; the last scan failed')&&members().length===3);
    fx.scan.error=null;
    await choose('seal:sealed');
    check('🔒 Sealed: the sealed programs in the live list, and one line for the rest',JSON.stringify(members().sort())===JSON.stringify(['CARD16','CARD17','CARD18','CARD20',sealAll[0].core].sort())&&
      sealHeadText().includes('1 more outside this time window, or only in 📦 History'));
    check('a sealed ★ program: marker without a trim date, 🗄️ for its archived root, and 🔓 Unseal',lineOf('CARD20')?.querySelector('.program-seal-marker')?.textContent===MARKER+'stopped'&&
      lineOf('CARD20').textContent.includes('🗄️ record archived')&&!!itemOf('CARD20','program-unseal'));
    check('A8: a missing seal record says Ask a Manager and offers no Unseal',lineOf('CARD18')?.querySelector('.program-seal-marker')?.textContent==='🔒 seal record missing · Ask a Manager'&&
      !itemOf('CARD18','program-unseal')&&!itemOf('CARD18','program-seal'));
    check('C8: a lost seal record offers Seal again in place of Unseal',lineOf('CARD17')?.querySelector('.program-seal-marker')?.textContent==='🔒 seal record lost · Seal again'&&
      seen(itemOf('CARD17','program-seal'))==='🔒 Seal again'&&!itemOf('CARD17','program-unseal'));
    check('a seal note archived with its program says it can’t be unsealed, and offers no Unseal',lineOf('CARD16')?.textContent.includes('Archived with the program: can’t be unsealed. A program ★ or Keep keeps its conversations live.')&&
      !itemOf('CARD16','program-unseal'));
    // F1: an archived program sealed from 🔓 as a scan-only row: its conversations are live but older than Last 7 days, so
    // 🔒 is one tap (Show everything live) from its ⋯ → 🔓 Unseal; Ask a Manager is said only of the History-only rest.
    fx.seals.sealed.SCAN01=sealedAs;fx.scan.programs=fx.scan.programs.filter(row=>row.core!=='SCAN01');fx.scan.as_of=T+60;
    fx.scan.seal_notes.push({core:'SCAN01',seal:'[ap:SEAL01]',state:'ok',note_archived:false,root_archived:true});
    fx.allRows=[{...fx.rows[5],uuid:U(90),executionId:'cc-'+U(90),sessionRef:'ref90',createdAt:now-40*86400,title:'[ap:SCAN01]-001 · ⚡ A finished program outside the window',
      lineage:{...fx.rows[5].lineage,program:'SCAN01',managerSession:'150',title:'[ap:SCAN01]-001 · ⚡ A finished program outside the window'}}];
    await rescan();await choose('seal:sealed');
    check('F1: under Last 7 days 🔒 counts the program sealed outside the window, offers Show everything live, and never says Ask a Manager',
      api.setView()==='week'&&!members().includes('SCAN01')&&sealHeadText().includes('2 more outside this time window, or only in 📦 History')&&
      !sealHeadText().includes('Ask a Manager')&&!!group().querySelector('.seal-filter-widen'));
    press(group().querySelector('.seal-filter-widen'));
    await until(()=>api.state.listView==='all'&&api.state.oc.view==='all','Everything live read whole');api.inventory(true);await sleep(phone?300:20);
    check('F1: that one tap shows Everything live, where the program’s ⋯ offers 🔓 Unseal; Ask a Manager only for the one with no live conversations',
      api.setView()==='all'&&role.value==='seal:sealed'&&members().includes('SCAN01')&&seen(itemOf('SCAN01','program-unseal'))==='🔓 Unseal'&&
      lineOf('SCAN01')?.textContent.includes('🗄️ record archived')&&!group().querySelector('.seal-filter-widen')&&
      sealHeadText().includes('1 more only in 📦 History, with no live conversations: to unseal one, Ask a Manager'));
    press(itemOf('SCAN01','program-unseal'));await settled('F1 Unseal');
    check('F1: its ⋯ Unseal posts that core from this device',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'unseal',via:VIA,cores:['SCAN01']}));
    api.inventory(true);press(lineOf('SCAN01').querySelector('.program-seal-cancel'));await settled('cancel F1 Unseal');
    await api.setView('week');await choose('seal:sealed');
    press(itemOf('CARD17','program-seal'));await settled('C8 Seal again');
    check('C8’s Seal again is a stopped seal press',JSON.stringify(lastSeal().items)===JSON.stringify([{core:'CARD17',outcome:'stopped',clear_star:false}]));
    role.value='all';role.dispatchEvent(new w.Event('change'));await scanned();
    press(d.querySelector('.program-cards-open'));await until(()=>card('CARD12'),'Cards with the scan');
    check('🗄️ also shows on the card, and a sealed ★ card has the marker without a trim date and no seal buttons',cardLine('CARD12')?.textContent.includes('🗄️ record archived')&&
      cardLine('CARD20')?.querySelector('.program-seal-marker')?.textContent===MARKER+'stopped'&&!action('CARD20','seal')&&!action('CARD20','accept'));
    api.closeProgramCards();
    // ---- U03 P4 · paused programs: the row marker, ⋯ Pause / Unpause, the Paused card group and the two filters.
    const PAUSE_SINCE=Date.UTC(2026,11,5,18)/1000,PAUSE_DAY=new Date(PAUSE_SINCE*1000).toLocaleDateString('en-US',{month:'short',day:'numeric'});
    const pauseRefresh=async()=>{await api.loadProgramCards(true);api.inventory(true);await sleep(20);};
    const pauseProgram=(core,title,kind,group,extra={})=>({core,title,kind,group,originalGroup:group,
      reason:group==='paused'?'paused since '+PAUSE_DAY:group==='forgettable'?'done; nothing owed':'no result yet',
      live:false,sealed:false,mark:null,starred:true,root:'[ap:'+core+']',card:U(180+extra.n),from_workflowy_at:now-300,
      purpose:{text:'Purpose of '+title,at:now-900,by:'Manager',rev:1},progress:null,
      result:{text:'Result of '+title,at:now-500,by:'Conductor -001',state:'done'},
      owed:{items:[],at:now-500,by:'Conductor -001'},...extra});
    fx.programs.push(
      pauseProgram('PAUSQ1','Paused quick program','quick','paused',{n:1,reason:'paused since '+PAUSE_DAY+' · halted · Which rollout first?',
        result:{text:'Halted: which rollout first?',at:now-500,by:'Conductor -001',state:'halted'},
        owed:{items:['Dan: answer — which rollout first?'],at:now-500,by:'Conductor -001'}}),
      pauseProgram('PAUSF1','Paused full program','full','paused',{n:2}),
      pauseProgram('IDLE01','Idle quick program','quick','forgettable',{n:3}),
      pauseProgram('BUSY01','Busy quick program','quick','running',{n:4,live:true,result:null,owed:null}));
    for(const program of fx.programs.slice(-4))fx.pins['program:'+program.core]={pinned_at:now-400};
    const pauseRow=(n,core,title,quick,busy)=>({uuid:U(300+n),executionId:'cc-'+U(300+n),sessionRef:'paused'+n,generation:1,source:'host',role:'conductor',
      displayRole:'conductor',roleSource:'host',title:'[ap:'+core+']-001 · ⚡ '+title,cwd:'/fixture',createdAt:now-800+n,
      lifecycle:busy?'live':'ended',state:busy?'ready':'exited',capabilities:{nativeInput:false},scopes:[{label:'main',scopeRef:'main'}],
      liveState:{primary_turn_open:busy,background_tasks:{},last_activity_at:busy?now:now-600},
      turnFacts:{status:'complete',firstAt:now-800+n,lastAt:busy?now:now-600},
      lineage:{program:core,kind:'conductor',conductorN:1,quickProgram:quick,managerSession:'232',title:'[ap:'+core+']-001 · ⚡ '+title}});
    fx.rows.push(pauseRow(1,'PAUSQ1','Paused quick program',true,false),pauseRow(2,'PAUSF1','Paused full program',false,false),
      pauseRow(3,'IDLE01','Idle quick program',true,false),pauseRow(4,'BUSY01','Busy quick program',true,true));
    Object.assign(fx.pauses,{PAUSQ1:{since:PAUSE_SINCE,by:'Dan',via:VIA,why:null,underlying:'halted'},
      PAUSF1:{since:PAUSE_SINCE,by:'Dan',via:VIA,why:null,underlying:'done'}});
    fx.seals.queue.entries.push({id:'sealrelease1',core:'PAUSF1',action:'release',via:VIA,outcome:null,clear_star:false,batch:null,
      state:'done',queued_at:now-300,started_at:now-290,ended_at:now-280,message:'Release recorded.',reply:{ok:true,result:'released'}});
    await api.loadStars();await api.list();await api.loadProgramCards();
    for(const key of [...api.state.sections.collapsed])d.querySelector('[data-group="'+key+'"] > h3')?.click();
    api.inventory(true);await sleep(20);
    // The status scan's word still says Finished for the paused programs: the JS must never believe it.
    fx.scan.programs.push(scanRow('PAUSQ1','Finished',{status:'Paused',finished:false,kind:'quick'}),
      scanRow('PAUSF1','Finished',{status:'Paused',finished:false,kind:'full'}));
    fx.scan.as_of=T+120;await rescan();
    check('a paused program draws its row marker from the cards answer, and its parked question shows',
      rowLine('PAUSQ1')?.querySelector('.program-pause-marker')?.textContent==='⏸ paused · since '+PAUSE_DAY+' · its question waits');
    check('the pause marker sits below the program head, outside its tap target',
      !!rowLine('PAUSQ1')&&!head('PAUSQ1').contains(rowLine('PAUSQ1'))&&
      !!(head('PAUSQ1').compareDocumentPosition(rowLine('PAUSQ1'))&4));
    check('a paused full program shows the plain pause marker',
      rowLine('PAUSF1')?.querySelector('.program-pause-marker')?.textContent==='⏸ paused · since '+PAUSE_DAY);
    check('the cards answer keeps every pause in state.cards.pauses (core → since, by, via, why, underlying)',
      Object.prototype.toString.call(api.state.cards.pauses)==='[object Map]'&&api.state.cards.pauses.get('PAUSQ1')?.underlying==='halted'&&
      api.state.cards.pauses.get('PAUSQ1')?.by==='Dan'&&api.state.cards.pauses.get('PAUSQ1')?.via===VIA&&
      typeof api.state.cards.pauses.get('PAUSQ1')?.since==='number'&&api.state.cards.pauses.get('PAUSF1')?.underlying==='done'&&
      !api.state.cards.pauses.has('IDLE01'));
    check('an unpaused program carries no pause marker',!rowLine('IDLE01')?.querySelector('.program-pause-marker'));
    const pauseSealOrder=core=>[...(head(core)?.querySelectorAll('.sidebar-menu-panel [data-seal-action]')||[])].map(n=>n.dataset.sealAction);
    check('a paused program’s ⋯ leads with Unpause, then Keep and Seal, never Pause or Seal and accept',
      JSON.stringify(pauseSealOrder('PAUSQ1'))===JSON.stringify(['program-unpause','program-keep','program-seal'])&&
      seen(menuItem('PAUSQ1','program-unpause'))==='▶ Unpause'&&
      menuItem('PAUSQ1','program-unpause').title==='Lift the pause: it starts nothing; the program reads as it did before.'&&
      !menuItem('PAUSQ1','program-seal-accept')&&!menuItem('PAUSQ1','program-pause')&&!!menuItem('PAUSQ1','program-seal'));
    check('a paused quick program offers no Release while paused',
      !menuItem('PAUSQ1','program-release')&&!menuItem('PAUSQ1','program-release-revoke'));
    check('a paused full program keeps Release and its receipt’s Revoke release in ⋯',
      JSON.stringify(pauseSealOrder('PAUSF1'))===JSON.stringify(['program-unpause','program-keep','program-seal','program-release','program-release-revoke'])&&
      seen(menuItem('PAUSF1','program-release'))==='📤 Release'&&seen(menuItem('PAUSF1','program-release-revoke'))==='↩ Revoke release'&&
      !menuItem('PAUSF1','program-seal-accept')&&!menuItem('PAUSF1','program-pause'));
    check('an unsealed program’s ⋯ keeps today’s items and ends with an enabled Pause',
      JSON.stringify(pauseSealOrder('IDLE01'))===JSON.stringify(['program-keep','program-seal','program-release','program-seal-accept','program-pause'])&&
      seen(menuItem('IDLE01','program-pause'))==='⏸ Pause'&&!menuItem('IDLE01','program-pause').disabled&&
      menuItem('IDLE01','program-pause').title==='Set this program aside: it is never sealed by age or offered for seal, and nothing it waits on you for is closed. Release still works on a full program; your own Seal ends the pause.');
    check('Pause is disabled while a member of the program is working, and says why',
      !!menuItem('BUSY01','program-pause')&&menuItem('BUSY01','program-pause').disabled&&
      menuItem('BUSY01','program-pause').title==='Working now: pause it once its work stops');
    check('Pause is disabled when the status scan says the program’s record has left Workflowy',
      !!menuItem('CARD12','program-pause')&&menuItem('CARD12','program-pause').disabled&&
      menuItem('CARD12','program-pause').title==='Its record has left Workflowy: new work is a new program');
    press(d.querySelector('.program-cards-open'));await until(()=>card('PAUSQ1')&&card('PAUSF1'),'Cards with paused programs');
    check('a paused card says Paused · since … · by Dan, and its parked question waits',
      card('PAUSQ1').querySelector('.program-card-status').textContent==='Paused · since '+PAUSE_DAY+' · by Dan · its question waits'&&
      card('PAUSF1').querySelector('.program-card-status').textContent==='Paused · since '+PAUSE_DAY+' · by Dan');
    check('the paused cards sit in the Paused group, after Running, collapsed by default like forgettable',
      card('PAUSQ1').dataset.group==='paused'&&card('PAUSF1').dataset.group==='paused'&&
      [...d.querySelectorAll('.program-cards-group')].map(n=>n.dataset.group).join(',')==='needs_you,running,paused,forgettable,unjudged'&&
      d.querySelector('.program-cards-group[data-group="paused"] h2')?.textContent==='Paused · 2'&&
      card('PAUSQ1').classList.contains('collapsed')&&card('PAUSF1').classList.contains('collapsed'));
    check('the counts line includes Paused 2',d.querySelector('.program-cards-counts')?.textContent.includes('Paused 2'));
    check('a paused card has no seal buttons; Keep and Clear stay',
      !action('PAUSQ1','seal')&&!action('PAUSQ1','accept')&&!action('PAUSQ1','stop')&&!!action('PAUSQ1','keep')&&!!action('PAUSQ1','clear'));
    check('Seal & clear all never counts a paused card',
      (()=>{const cores=[...d.querySelectorAll('.program-cards-group[data-group="forgettable"] .program-card')].map(n=>n.dataset.core);
        const sealAll=d.querySelector('.program-cards-seal-all'),count=Number((sealAll?.textContent||'').match(/(\d+)\s*$/u)?.[1]);
        return !!sealAll&&!cores.includes('PAUSQ1')&&!cores.includes('PAUSF1')&&count>0&&count<=cores.length;})());
    api.closeProgramCards();
    press(menuItem('IDLE01','program-pause'));await settled('⋯ Pause');api.inventory(true);
    check('⋯ Pause posts one pause for that core from this device, with no dialog',
      JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'pause',via:VIA,items:[{core:'IDLE01'}]})&&!fx.confirms);
    check('a queued pause says Pause queued with Cancel on its row',
      rowLine('IDLE01')?.textContent.includes('Pause queued')&&!!rowLine('IDLE01').querySelector('.program-seal-cancel'));
    Object.assign(entryOf('IDLE01','pause'),{state:'running',started_at:Date.now()/1000});await pauseRefresh();
    check('a running pause says Pausing… with no Cancel',
      rowLine('IDLE01')?.querySelector('.program-seal-state')?.textContent==='Pausing…'&&!rowLine('IDLE01').querySelector('.program-seal-cancel'));
    const pauseRefusal='Working now: pause it once its work stops';
    Object.assign(entryOf('IDLE01','pause'),{state:'refused',ended_at:Date.now()/1000,message:pauseRefusal,
      reply:{ok:false,result:'refused',refusal:{class:'working',message:pauseRefusal}}});
    await pauseRefresh();
    check('a refused pause says its message with ✕ on the row, as Release does',
      rowLine('IDLE01')?.querySelector('.program-seal-refusal .program-seal-message')?.textContent===pauseRefusal&&
      !!rowLine('IDLE01').querySelector('.program-seal-dismiss'));
    Object.assign(entryOf('IDLE01','pause'),{state:'uncertain',message:'Couldn’t confirm the pause.'});await pauseRefresh();
    check('an uncertain pause shows its message with ✕ too',
      rowLine('IDLE01')?.textContent.includes('Couldn’t confirm the pause.')&&!!rowLine('IDLE01').querySelector('.program-seal-dismiss'));
    press(rowLine('IDLE01').querySelector('.program-seal-dismiss'));await settled('dismiss pause refusal');
    check('✕ dismisses that pause row',!rowLine('IDLE01')?.querySelector('.program-seal-refusal'));
    await choose('seal:unfinished');
    check('⏳ Not finished lists a paused program with its pause marker, even when its scan word still says Finished',
      members().includes('PAUSQ1')&&members().includes('PAUSF1')&&
      lineOf('PAUSQ1')?.querySelector('.program-pause-marker')?.textContent==='⏸ paused · since '+PAUSE_DAY+' · its question waits');
    await choose('seal:finished');
    check('🔓 Finished, not sealed never lists a paused program, even when its scan word still says Finished',
      !members().includes('PAUSQ1')&&!members().includes('PAUSF1'));
    role.value='all';role.dispatchEvent(new w.Event('change'));await scanned();
    press(menuItem('PAUSQ1','program-unpause'));await settled('⋯ Unpause');api.inventory(true);
    check('⋯ Unpause posts one unpause for that core from this device',
      JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'unpause',via:VIA,items:[{core:'PAUSQ1'}]}));
    check('a queued unpause says Unpause queued with Cancel, beside the pause marker it lifts',
      rowLine('PAUSQ1')?.textContent.includes('Unpause queued')&&!!rowLine('PAUSQ1').querySelector('.program-seal-cancel')&&
      rowLine('PAUSQ1')?.querySelector('.program-pause-marker')?.textContent==='⏸ paused · since '+PAUSE_DAY+' · its question waits');
    const pauseUnpauseId=entryOf('PAUSQ1','unpause').id;
    press(rowLine('PAUSQ1').querySelector('.program-seal-cancel'));await settled('cancel Unpause');
    check('Cancel takes the queued unpause back through the same route',
      JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'cancel',ids:[pauseUnpauseId]}));
    press(menuItem('PAUSQ1','program-unpause'));await settled('Unpause again');
    Object.assign(entryOf('PAUSQ1','unpause'),{state:'running',started_at:Date.now()/1000});await pauseRefresh();
    check('a running unpause says Unpausing… with no Cancel',
      rowLine('PAUSQ1')?.querySelector('.program-seal-state')?.textContent==='Unpausing…'&&!rowLine('PAUSQ1').querySelector('.program-seal-cancel'));
    Object.assign(entryOf('PAUSQ1','unpause'),{state:'done',ended_at:Date.now()/1000,message:'Unpaused.',
      reply:{ok:true,result:'unpaused',outcome:null,refusal:null,star:null}});
    delete fx.pauses.PAUSQ1;
    Object.assign(fx.programs.find(p=>p.core==='PAUSQ1'),{group:'forgettable',reason:'done; nothing owed'});
    await pauseRefresh();
    check('once the ten-second answer no longer carries the pause, the marker clears and ⋯ offers Pause again',
      !rowLine('PAUSQ1')?.querySelector('.program-pause-marker')&&!api.state.cards.pauses.has('PAUSQ1')&&
      !!menuItem('PAUSQ1','program-pause')&&!menuItem('PAUSQ1','program-unpause'));
    check('no page errors',fx.errors.length===0);
    // Exactly GET and POST /api/program-seal are allowed besides the star writes; every other seal, launch or View call stays forbidden.
    const allowed=(u,m)=>u==='/api/program-seal'&&m==='GET' || m==='POST'&&['/api/pins','/api/program-cards/clear','/api/program-cards/restore','/api/program-seal'].includes(u);
    check('no card-text write, launch or View request; no seal call but GET and POST /api/program-seal',!fx.calls.some(([u,m])=>!allowed(u,m)&&(/seal|launch|view\/roots|glimpse/.test(u)||m==='POST')));
    document.body.dataset.testPassed='true';
  } catch(e) {checks.push({name:'exception',passed:false,error:String(e.stack||e)});document.body.dataset.testPassed='false';}
  output();
})();
