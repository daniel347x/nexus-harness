/* Actual shared renderer/CSS, local-file-shaped data and inert HTTP. No live process or user storage. */
(async()=>{
  const checks=[],check=(name,ok)=>{checks.push({name,passed:!!ok});if(!ok)throw Error(name);};
  const sleep=ms=>new Promise(r=>setTimeout(r,ms)),until=async(fn,name)=>{for(let i=0;i<200;i++){if(fn())return;await sleep(10);}throw Error(name+' did not settle');};
  const phone=document.body.dataset.phone==='true',shot=new URLSearchParams(location.search).get('shot');
  const output=()=>{document.getElementById('results').textContent=JSON.stringify({passed:checks.filter(c=>c.passed).length,failed:checks.filter(c=>!c.passed).length,checks},null,2);};
  const stop=name=>{if(shot!==name)return false;document.body.dataset.testPassed='true';output();return true;};
  try {
    const now=Date.now()/1000,U=n=>String(n).padStart(8,'0')+'-0000-4000-8000-000000000000';
    const fx=window.cardsFixture={calls:[],errors:[],pins:{},programs:[],rows:[],max:[],holdFresh:false,releaseFresh:null,holdList:false,releaseList:null,holdRestore:false,releaseRestore:null,failWrite:false,store:new Map()};
    window.opcProgramCards=on=>{fx.max.push(on);return on;};
    for(let i=1;i<=25;i++) {
      const core='CARD'+String(i).padStart(2,'0'),group=i<=3?'needs_you':i===4?'running':i<25?'forgettable':'unjudged';
      fx.pins['program:'+core]={pinned_at:now-1000+i};
      fx.programs.push({core,title:['Repair the launch path','Read the account switch result','Choose the rollout order','Build the program cards'][i-1] || 'Finished program '+i,
        kind:'quick',group,originalGroup:group,reason:group==='needs_you'?'owed':group==='running'?'no result yet':group==='forgettable'?'done; nothing owed':'no card',
        live:i===4,sealed:false,mark:null,starred:true,root:'[ap:'+core+']',card:i===25?null:U(i),from_workflowy_at:now-400,
        purpose:i===25?null:{text:'Keep the work easy to scan on Dan’s desktop and phone. This is the purpose of program '+i+'.',at:now-900,by:'Manager',rev:1},
        result:i===4 || i===25?null:{text:'The change is landed and checked. Dan can read this result without leaving his conversation.',at:now-400,by:'Conductor -001',state:'done'},
        owed:i===25?null:{items:i<=3?['Dan: try the result and choose the next step.']:[],at:now-400,by:'Conductor -001'}});
      fx.rows.push({uuid:U(i),executionId:'cc-'+U(i),sessionRef:'ref'+i,generation:1,source:'host',role:'conductor',displayRole:'conductor',roleSource:'host',
        title:'[ap:'+core+']-001 · ⚡ '+fx.programs.at(-1).title,cwd:'/fixture',createdAt:now-2000+i,lifecycle:i===4?'live':'ended',state:i===4?'ready':'exited',
        capabilities:{nativeInput:false},scopes:[{label:'main',scopeRef:'main'}],liveState:{primary_turn_open:i===4,background_tasks:{}},
        lineage:{program:core,kind:'conductor',conductorN:1,quickProgram:true,managerSession:'232',title:'[ap:'+core+']-001 · ⚡ '+fx.programs.at(-1).title}});
    }
    const names=['needs_you','running','forgettable','unjudged'];
    fx.snapshot=core=>({schemaVersion:1,as_of:Date.now()/1000,card_cores:fx.programs.filter(p=>p.card).map(p=>p.core),
      ...(core?{program:{...fx.programs.find(p=>p.core===core),starred:!!fx.pins['program:'+core]}}:{groups:names.map(key=>({key,programs:fx.programs.filter(p=>p.group===key&&fx.pins['program:'+p.core]).map(p=>({...p,starred:true}))}))})});
    const base=new URL('../static/',location.href),read=async p=>(await fetch(new URL(p,base))).text();
    const [html,css,js,order,phoneCss,glare]=await Promise.all([phone?'m-programs.html':'sessions.html','sessions.css','sessions.js','manager-order.js','m-programs.css','glare.css'].map(read));
    const core=await (await fetch(new URL('../../chrome-extension/codenomad-session-watcher/tool-preview-core.js',base))).text();
    const mock=`
      const fixture=parent.cardsFixture;addEventListener('error',e=>fixture.errors.push(e.message));addEventListener('unhandledrejection',e=>fixture.errors.push(String(e.reason)));
      window.setInterval=()=>0;window.BroadcastChannel=class{postMessage(){}};
      Object.defineProperty(window,'localStorage',{value:{getItem:k=>fixture.store.get(k)||null,setItem:(k,v)=>fixture.store.set(k,v),removeItem:k=>fixture.store.delete(k)}});
      window.fetch=async(url,options={})=>{
        const u=new URL(url,'http://fixture'),method=options.method||'GET',args=options.body?JSON.parse(options.body):null;fixture.calls.push([String(url),method,args]);
        if(fixture.failWrite&&method==='POST')return new Response(JSON.stringify({error:'fixture write failed'}),{status:503});
        let data;
        if(u.pathname==='/api/program-cards'){
          if(u.searchParams.has('fresh')){
            if(fixture.holdFresh)await new Promise(resolve=>fixture.releaseFresh=resolve);
            const p=fixture.programs.find(p=>p.core===u.searchParams.get('core'));p.purpose.text='Hand-edited purpose, healed locally';p.from_workflowy_at=Date.now()/1000;
          }
          data=fixture.snapshot(u.searchParams.get('core'));
          if(!u.searchParams.has('core')&&fixture.holdList){fixture.holdList=false;await new Promise(resolve=>fixture.releaseList=resolve);}
        }else if(u.pathname==='/api/program-cards/clear'){
          const cleared=[];for(const core of args.cores){const key='program:'+core;if(fixture.pins[key]){cleared.push({core,...fixture.pins[key]});delete fixture.pins[key];}}
          data={schemaVersion:1,cleared,pins:fixture.pins};
        }else if(u.pathname==='/api/program-cards/restore'){
          if(fixture.holdRestore)await new Promise(resolve=>fixture.releaseRestore=resolve);
          for(const entry of args.cleared){const {core,...pin}=entry;fixture.pins['program:'+core]??=pin;}data={schemaVersion:1,restored:args.cleared,pins:fixture.pins};
        }else if(u.pathname==='/api/pins'){
          if(args&&Object.hasOwn(args,'mark')){const p=fixture.programs.find(p=>'program:'+p.core===args.key);if(fixture.pins[args.key]){
            if(args.mark)fixture.pins[args.key].mark=args.mark;else delete fixture.pins[args.key].mark;
            p.mark=args.mark;p.group=args.mark?'needs_you':p.originalGroup;p.reason=args.mark?'kept':'done; nothing owed';}}
          else if(args){if(args.pinned)fixture.pins[args.key]??={pinned_at:Date.now()/1000};else delete fixture.pins[args.key];}
          data={schemaVersion:1,pins:fixture.pins};
        }else if(u.pathname==='/api/claude/sessions')data={schemaVersion:1,backend:'claude',sessions:fixture.rows,hasMore:false,status:'complete'};
        else if(u.pathname==='/api/opencode/programs')data={schemaVersion:1,backend:'opencode',status:'complete',sessions:[],observedAt:Date.now()/1000};
        else if(u.pathname==='/api/claude/turns')data={schemaVersion:1,backend:'claude',turnFacts:null};
        else data={schemaVersion:1,status:'unavailable',backend:'opencode',error:'not needed',sessions:[]};
        return new Response(JSON.stringify(data));};`;
    const frame=document.getElementById('cards-page'),safe=s=>s.replace(/<\/script/gi,'<\\/script');
    const ready=new Promise(r=>frame.onload=r);
    frame.srcdoc=html.replace(/<link[^>]+>/g,'').replace(/<script[^>]*src="[^"]+"><\/script>/g,'')
      .replace('</head>',()=>'<style>'+css+(phone?phoneCss+glare:'')+'</style></head>')
      .replace('</body>',()=>[mock,core,order,js.replace("if(typeof document!=='undefined'","if(false && typeof document!=='undefined'"),
        'window.api=opcClaudeHistory.create(document);api.state.inventory=fixture.rows;api.state.inventoryAt=Date.now();api.state.oc={rows:[],status:"complete",observedAt:Date.now()};api.inventory();'].map(s=>'<script>'+safe(s)+'</script>').join('')+'</body>');
    await ready;await sleep(30);
    const w=frame.contentWindow,d=frame.contentDocument,api=w.api,style=n=>w.getComputedStyle(n);
    const press=node=>{if(!node)throw Error('missing press target');const panel=node.closest('.sidebar-menu-panel');if(panel?.hidden)panel.parentElement.querySelector('.sidebar-menu-toggle').click();check('action is visibly reachable',node.checkVisibility());if(phone){node.dispatchEvent(new w.PointerEvent('pointerdown',{bubbles:true,pointerType:'touch'}));
      check('a touch press never acts before lift',node.isConnected);node.dispatchEvent(new w.PointerEvent('pointerup',{bubbles:true,pointerType:'touch'}));
      for(let n=node;n;n=n.parentElement)n.dispatchEvent(new w.PointerEvent('pointerleave',{bubbles:false,pointerType:'touch'}));}
      check('the tap target stays mounted through lift',node.isConnected);node.click();};
    await api.loadStars();await api.loadProgramCards();api.inventory();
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
    check('Keep and Clear stay usable during the fresh read',!action('CARD01','keep').disabled&&!action('CARD01','clear').disabled);
    await until(()=>fx.releaseFresh,'fresh read starts');fx.holdFresh=false;fx.releaseFresh();await until(()=>body().textContent.includes('Hand-edited purpose'),'fresh heal');
    check('fresh text updates in place with its Workflowy stamp',body().textContent.includes('from Workflowy,')&&fx.calls.slice(before).filter(([u])=>u.includes('fresh=1')).length===1);
    check('opening does not select, open View or write View history',api.state.session===selected&&JSON.stringify([...fx.store])===stored&&!fx.calls.slice(before).some(([u])=>/glimpse|view\/roots|events/.test(u)));
    if(phone){const r=overlay().getBoundingClientRect();check('phone sheet covers the frame, parent asked for the full screen',r.top===0&&r.left===0&&Math.abs(r.width-390)<1&&Math.abs(r.height-844)<1&&fx.max.at(-1)===true);
      check('Keep and Clear are thumb-sized',action('CARD01','keep').getBoundingClientRect().height>=44&&action('CARD01','clear').getBoundingClientRect().width>=48);
      d.documentElement.dataset.glare='on';check('glare brightens card stamps and lifts small type',style(card('CARD01').querySelector('.program-card-source')).color==='rgb(227, 232, 239)'&&parseFloat(style(card('CARD01').querySelector('.program-card-source')).fontSize)>=14);delete d.documentElement.dataset.glare;}
    if(stop('single'))return;
    d.dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));check('Esc closes, without changing the conversation',!overlay()&&api.state.session===selected);
    press(d.querySelector('.program-cards-open'));check('Cards lists all 25 favorites without a cap',d.querySelectorAll('.program-card').length===25);
    check('groups stay in server order',[...d.querySelectorAll('.program-cards-group')].map(n=>n.dataset.group).join(',')==='needs_you,running,forgettable,unjudged');
    check('Needs you is whole, Running purpose-only, forgettable and unjudged collapsed',!card('CARD01').classList.contains('collapsed')&&!card('CARD04').textContent.includes('Not yet recorded')&&card('CARD05').classList.contains('collapsed')&&card('CARD25').classList.contains('collapsed'));
    if(stop('cards'))return;
    press(card('CARD05').querySelector('.program-card-name'));check('a tap expands the one-line card',!card('CARD05').classList.contains('collapsed')&&card('CARD05').textContent.includes('The change is landed'));
    const freshCalls=fx.calls.filter(([u])=>u.includes('fresh=1')).length;
    fx.programs[0].result.text='A newer locally written Result';await api.list();await until(()=>body().textContent.includes('A newer locally written Result'),'list-cycle refresh');
    check('existing list cycle updates the open popup locally, no Workflowy read',fx.calls.filter(([u])=>u.includes('fresh=1')).length===freshCalls);
    fx.programs[0].result.text='Latest local card while the inventory and conversation wait';
    api.state.inventoryBusy=api.state.pollBusy=true;api.state.cards.nextPoll=0;await api.poll();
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
    check('a stale in-flight list cannot swallow the post-action local refresh',card('CARD05').dataset.group==='needs_you');
    press(action('CARD05','keep'));await until(()=>!fx.pins['program:CARD05'].mark&&!api.state.cards.pending.size,'unkeep ACK');await until(()=>card('CARD05').dataset.group==='forgettable','unkeep group');
    check('Keep again removes only the mark',fx.pins['program:CARD05'].pinned_at===now-995);
    const originals=JSON.parse(JSON.stringify(fx.pins)),saw=fx.snapshot().groups.find(g=>g.key==='forgettable').programs.map(p=>p.core),clearAll=d.querySelector('.program-cards-clear-all');
    // Another favorite arrives and one shown recommendation changes AFTER the rendered N: clear exactly what was seen.
    fx.programs.push({...fx.programs[5],core:'EXTRA1',title:'Arrived after the view'});fx.pins['program:EXTRA1']={pinned_at:now};fx.programs[4].group='needs_you';
    press(clearAll);await until(()=>api.state.cards.undo.length&&!api.state.cards.pending.size,'Clear all ACK');
    const posted=fx.calls.filter(([u,m])=>u==='/api/program-cards/clear'&&m==='POST').at(-1)[2];
    check('Clear all N sends exactly the rendered cores, never a re-evaluated group',JSON.stringify(posted.cores)===JSON.stringify(saw)&&!Object.hasOwn(posted,'group')&&saw.every(c=>!fx.pins['program:'+c])&&!!fx.pins['program:EXTRA1']);
    fx.holdRestore=true;press(d.querySelector('.program-card-undo-button'));await until(()=>fx.releaseRestore,'restore in flight');
    press(action('CARD01','keep'));await until(()=>fx.pins['program:CARD01'].mark==='keep'&&!api.state.cards.pending.has('CARD01'),'another Keep while Undo waits');
    check('another completed action never re-enables an in-flight Undo',api.state.cards.undoBusy&&d.querySelector('.program-card-undo-button').disabled);
    fx.holdRestore=false;fx.releaseRestore();await until(()=>!api.state.cards.undo.length&&!api.state.cards.pending.size,'Undo ACK');
    check('Undo restores every original pinned_at',saw.every(c=>JSON.stringify(fx.pins['program:'+c])===JSON.stringify(originals['program:'+c])));
    await until(()=>card('CARD01'),'card after undo');press(action('CARD01','clear'));await until(()=>api.state.cards.undo.length&&!api.state.cards.pending.size,'single Clear ACK');
    check('each card has Clear, which only unstars',!fx.pins['program:CARD01']&&fx.programs.some(p=>p.core==='CARD01'));
    api.openProgramCards('CARD01');await until(()=>api.state.cards.byCore.get('CARD01')?.starred===false,'unstarred single card');
    press(action('CARD01','keep'));await until(()=>!api.state.cards.pending.size,'unstarred Keep');
    check('an unstarred card stays readable and Keep never invents a star',!fx.pins['program:CARD01']&&card('CARD01').textContent.includes('Not starred'));
    api.closeProgramCards();check('Undo survives closing the popup',!!d.querySelector('.program-card-undo-button'));
    press(d.querySelector('.program-card-undo-button'));await until(()=>!!fx.pins['program:CARD01']&&!api.state.cards.pending.size,'closed-popup Undo');
    api.openProgramCards('CARD01');await sleep(20);fx.failWrite=true;press(action('CARD01','keep'));await until(()=>!api.state.cards.pending.size,'failed Keep');
    check('failed action leaves the card visible and buttons available',!!card('CARD01')&&!action('CARD01','keep').disabled&&!action('CARD01','clear').disabled);fx.failWrite=false;
    if(!phone){overlay().click();check('a desktop click outside closes the pop-over',!overlay());}else{api.closeProgramCards();check('closing the phone sheet restores its parent hook',fx.max.at(-1)===false);}
    check('no page errors',fx.errors.length===0);
    check('no card-text write, seal, launch or View request',!fx.calls.some(([u,m])=>/seal|launch|view\/roots|glimpse/.test(u)||m==='POST'&&!['/api/pins','/api/program-cards/clear','/api/program-cards/restore'].includes(u)));
    document.body.dataset.testPassed='true';
  } catch(e) {checks.push({name:'exception',passed:false,error:String(e.stack||e)});document.body.dataset.testPassed='false';}
  output();
})();
