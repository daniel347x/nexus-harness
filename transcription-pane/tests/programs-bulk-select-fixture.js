/* Selecting several programs in Programs and applying one ⋯ action to all of them (sessions.js selectMode, bulkRun):
   the actual shared sidebar, its CSS and marks.js, local-file-shaped data and an inert HTTP fake. No live process or
   user storage. The fake keeps the cards fixture's shapes (program-cards-fixture.js): stars at /api/pins, pins at
   /api/showcase behind the marks layer's legacy shim, the cards' clear/restore and one fake seal queue. */
(async()=>{
  const checks=[],check=(name,ok)=>{checks.push({name,passed:!!ok});if(!ok)throw Error(name);};
  const sleep=ms=>new Promise(r=>setTimeout(r,ms)),until=async(fn,name)=>{for(let i=0;i<200;i++){if(fn())return;await sleep(10);}throw Error(name+' did not settle');};
  const phone=document.body.dataset.phone==='true';
  const output=()=>{document.getElementById('results').textContent=JSON.stringify({passed:checks.filter(c=>c.passed).length,failed:checks.filter(c=>!c.passed).length,checks},null,2);};
  try {
    const now=Date.now()/1000,U=n=>String(n).padStart(8,'0')+'-0000-4000-8000-000000000000';
    const fx=window.bulkFixture={calls:[],outer:[],errors:[],confirms:0,pins:{},showcase:{},programs:[],rows:[],store:new Map(),
      seals:{sealed:{},reopened:[],queue:{paused:null,entries:[]}},sealSeq:0,scan:null};
    fx.sealBlock=()=>({sealed:fx.seals.sealed,reopened:fx.seals.reopened,queue:fx.seals.queue&&{...fx.seals.queue,as_of:Date.now()/1000},scan_as_of:fx.scan?.as_of ?? null});
    // Twelve programs (8 is full, the others quick). ★ on 1-10; 📌 on 2 and 3; 5 is running; 9 owes Dan something; 10 has no card but the status scan
    // says it finished; 11 is neither starred nor pinned; 12 is sealed already.
    const C=i=>'BULK'+String(i).padStart(2,'0');
    for(let i=1;i<=12;i++) {
      const core=C(i);
      if(i<=10)fx.pins['program:'+core]={pinned_at:now-1000+i};
      if(i===2 || i===3)fx.showcase['program:'+core]={pinned_at:now-500+i};
      fx.programs.push({core,title:'Bulk program '+i,kind:i===8?'full':'quick',group:i===9?'needs_you':i===5?'running':i===10?'unjudged':'forgettable',reason:'fixture',live:i===5,sealed:i===12,mark:null,
        starred:i<=10,root:'[ap:'+core+']',card:i===10?null:U(i),from_workflowy_at:now-400,purpose:i===10?null:{text:'Purpose '+i,at:now-900,by:'Manager',rev:1},
        result:i===10 || i===5?null:{text:'Done '+i,at:now-400,by:'Conductor -001',state:'done'},
        owed:i===10?null:{items:i===9?['Dan: choose the next step.']:[],at:now-400,by:'Conductor -001'}});
      fx.rows.push({uuid:U(i),executionId:'cc-'+U(i),sessionRef:'ref'+i,generation:1,source:'host',role:'conductor',displayRole:'conductor',roleSource:'host',
        title:'[ap:'+core+']-001 · ⚡ Bulk program '+i,cwd:'/fixture',createdAt:now-2000+i,lifecycle:i===5?'live':'ended',state:i===5?'ready':'exited',
        capabilities:{nativeInput:false},scopes:[{label:'main',scopeRef:'main'}],liveState:{primary_turn_open:i===5,background_tasks:{}},
        lineage:{program:core,kind:'conductor',conductorN:1,quickProgram:i!==8,managerSession:'326',title:'[ap:'+core+']-001 · ⚡ Bulk program '+i}});
    }
    fx.pins['program:'+C(3)].mark='keep'; // a mixed Keep selection, independent of whether a local card exists
    fx.seals.sealed[C(12)]={sealed_at:Date.UTC(2026,10,20,12),seal:'[ap:SEAL12]',via:'app:desktop',outcome:'completed'};
    const T=Math.floor(now)-60,scanRow=(core,word,extra={})=>({core,root:'[ap:'+core+']',title:core,kind:'quick',status:word,word,finished:word==='Finished',finish:false,
      accepts:false,reopened:false,archived:false,pointer:null,owed:[],session_stars:0,error:null,as_of:T,...extra});
    fx.scan={as_of:T,running:false,error:null,notes_as_of:T,seal_notes:[],programs:[scanRow(C(10),'Finished',{accepts:true}),scanRow(C(11),'Halted'),scanRow(C(9),'Halted',{owed:['Dan: choose the next step.']})]};
    const names=['needs_you','running','forgettable','unjudged'];
    fx.snapshot=core=>({schemaVersion:1,as_of:Date.now()/1000,card_cores:fx.programs.filter(p=>p.card).map(p=>p.core),seals:fx.sealBlock(),
      ...(core?{program:{...fx.programs.find(p=>p.core===core),starred:!!fx.pins['program:'+core]}}:{groups:names.map(key=>({key,programs:fx.programs.filter(p=>p.group===key&&fx.pins['program:'+p.core]).map(p=>({...p,starred:true}))}))})});
    const base=new URL('../static/',location.href),read=async p=>await (await fetch(new URL(p,base))).text()+
      (p==='conversation.js'?await fetch(new URL('conversation-rounds.js',base)).then(async r=>{if(r.status===404)return '';if(!r.ok)throw Error('Rounds loader response: '+r.status);return '\n'+await r.text();}):'')+
      (p==='conversation.js'||p==='sessions.css'?await fetch(new URL(p==='conversation.js'?'conversation-presenter.js':'conversation-presenter.css',base)).then(async r=>r.ok?'\n'+await r.text():''):'');
    const [html,css,rowProjection,conversationReader,selection,model,viewer,order,phoneCss,glare,marksJs,shim]=await Promise.all([phone?'m-programs.html':'sessions.html','sessions.css','conversation-row.js','conversation-reader.js','conversation.js','conversation-selection.js','sessions.js','manager-order.js','m-programs.css','glare.css',
      'marks.js','../tests/marks-legacy-shim.js'].map(read));
    const core=await (await fetch(new URL('../../chrome-extension/codenomad-session-watcher/tool-preview-core.js',base))).text();
    const mock=`
      const fixture=parent.bulkFixture;addEventListener('error',e=>fixture.errors.push(e.message));addEventListener('unhandledrejection',e=>fixture.errors.push(String(e.reason)));
      window.setInterval=()=>0;window.BroadcastChannel=class{postMessage(){}};window.confirm=()=>{fixture.confirms++;return true;};
      Object.defineProperty(window,'localStorage',{value:{getItem:k=>fixture.store.get(k)||null,setItem:(k,v)=>fixture.store.set(k,v),removeItem:k=>fixture.store.delete(k)}});
      window.fetch=async(url,options={})=>{
        const u=new URL(url,'http://fixture'),method=options.method||'GET',args=options.body?JSON.parse(options.body):null;fixture.calls.push([String(url),method,args]);
        let data;
        if(u.pathname==='/api/program-cards')data=fixture.snapshot(u.searchParams.get('core'));
        else if(u.pathname==='/api/program-cards/clear'){
          const cleared=[];for(const core of args.cores){const key='program:'+core;if(fixture.pins[key]){cleared.push({core,...fixture.pins[key]});delete fixture.pins[key];}}
          data={schemaVersion:1,cleared,pins:fixture.pins};
        }else if(u.pathname==='/api/program-cards/restore'){
          for(const entry of args.cleared){const {core,...pin}=entry;fixture.pins['program:'+core]??=pin;}data={schemaVersion:1,restored:args.cleared,pins:fixture.pins};
        }else if(u.pathname==='/api/program-seal'&&method==='GET')data={schemaVersion:1,...fixture.sealBlock(),scan:fixture.scan};
        else if(u.pathname==='/api/program-seal'&&method==='POST'){
          // The one server queue, faked: a press only queues; the test moves entries on as the worker would.
          const q=fixture.seals.queue,entry=(core,action,extra)=>({id:'seal'+(++fixture.sealSeq),core,action,via:args.via,outcome:null,clear_star:false,batch:null,
            state:'queued',queued_at:Date.now()/1000,started_at:null,ended_at:null,message:null,reply:null,...extra});
          let result;
          if(args.action==='seal'){const batch=args.batch?'batch'+(++fixture.sealSeq):null;
            result={queued:args.items.map(item=>entry(item.core,'seal',{outcome:item.outcome,clear_star:!!item.clear_star,batch}))};q.entries.push(...result.queued);}
          else if(args.action==='release'||args.action==='release_revoke'){const batch=args.batch?'batch'+(++fixture.sealSeq):null;
            result={queued:args.items.map(item=>entry(item.core,args.action,{batch}))};q.entries.push(...result.queued);}
          else if(args.action==='cancel'){result={cancelled:q.entries.filter(e=>e.state==='queued'&&((args.ids||[]).includes(e.id)||args.batch&&e.batch===args.batch)).map(e=>{e.state='cancelled';return e.id;})};}
          else if(args.action==='dismiss'){q.entries=q.entries.filter(e=>!args.ids.includes(e.id));result={dismissed:true};}
          else result={};
          data={schemaVersion:1,...result,...fixture.sealBlock()};
        }else if(u.pathname==='/api/pins'){
          if(args){if(Object.hasOwn(args,'mark')){if(fixture.pins[args.key]){if(args.mark)fixture.pins[args.key].mark=args.mark;else delete fixture.pins[args.key].mark;}}
            else if(args.pinned)fixture.pins[args.key]??={pinned_at:Date.now()/1000};else delete fixture.pins[args.key];}
          data={schemaVersion:1,pins:fixture.pins};}
        else if(u.pathname==='/api/showcase'){if(args){if(args.pinned)fixture.showcase[args.key]??={pinned_at:Date.now()/1000};else delete fixture.showcase[args.key];}data={schemaVersion:1,showcase:fixture.showcase};}
        else if(u.pathname==='/api/claude/sessions')data={schemaVersion:1,backend:'claude',sessions:fixture.rows,hasMore:false,status:'complete'};
        else if(u.pathname==='/api/opencode/programs')data={schemaVersion:1,backend:'opencode',status:'complete',sessions:[],observedAt:Date.now()/1000};
        else if(u.pathname==='/api/claude/turns')data={schemaVersion:1,backend:'claude',turnFacts:null};
        else data={schemaVersion:1,status:'unavailable',backend:'opencode',error:'not needed',sessions:[]};
        return new Response(JSON.stringify(data));};`;
    // Above the shim: what the marks layer itself posts (one POST /api/marks/<kind> per bulk write), before the shim
    // splits it into the legacy fakes' one-key calls.
    const outer='window.fetch=(inner=>async(url,options={})=>{fixture.outer.push([String(url),options.method||"GET",options.body?JSON.parse(options.body):null]);return inner(url,options);})(window.fetch);';
    const frame=document.getElementById('bulk-page'),safe=s=>s.replace(/<\/script/gi,'<\\/script');
    const ready=new Promise(r=>frame.onload=r);
    frame.srcdoc=html.replace(/<link[^>]+>/g,'').replace(/<script[^>]*src="[^"]+"><\/script>/g,'')
      .replace('</head>',()=>'<style>'+css+(phone?phoneCss+glare:'')+'</style></head>')
      .replace('</body>',()=>[mock,shim+'\nwindow.fetch=legacyMarks(window.fetch);'+outer,core,order,marksJs,rowProjection,conversationReader,selection,model,viewer.replace("if(typeof document!=='undefined'","if(false && typeof document!=='undefined'"),
        'window.api=opcClaudeHistory.create(document);api.state.inventory=fixture.rows;api.state.inventoryAt=Date.now();api.state.oc={rows:[],status:"complete",observedAt:Date.now()};api.inventory();'].map(s=>'<script>'+safe(s)+'</script>').join('')+'</body>');
    await ready;await sleep(30);
    const w=frame.contentWindow,d=frame.contentDocument,api=w.api;
    // A press as Dan makes it: a ⋯ item opens its menu first; on the phone a touch down and lift, then the click.
    const press=node=>{if(!node)throw Error('missing press target');const panel=node.closest('.sidebar-menu-panel');if(panel?.hidden)panel.parentElement.querySelector('.sidebar-menu-toggle').click();
      check('action is visibly reachable',node.checkVisibility());
      if(phone){node.dispatchEvent(new w.PointerEvent('pointerdown',{bubbles:true,pointerType:'touch'}));node.dispatchEvent(new w.PointerEvent('pointerup',{bubbles:true,pointerType:'touch'}));
        for(let n=node;n;n=n.parentElement)n.dispatchEvent(new w.PointerEvent('pointerleave',{bubbles:false,pointerType:'touch'}));}
      node.click();};
    await api.loadStars();await api.loadShowcase();await api.loadProgramCards();
    await until(()=>!api.state.seals.scanBusy && api.state.seals.scanRows.size===3,'status scan read');api.inventory(true);
    await until(()=>d.querySelector('#sessions-list .session-group > h3'),'list sections');
    for(const key of [...api.state.sections.collapsed])d.querySelector('[data-group="'+key+'"] > h3')?.click();
    const refresh=async()=>{await api.loadProgramCards();api.inventory(true);await sleep(20);};
    const settled=name=>until(()=>!api.state.seals.pending.size&&!api.state.cards.pending.size&&!api.state.select.busy,name);
    const group=key=>d.querySelector('.session-group[data-group="'+key+'"]');
    const head=core=>d.querySelector('.program-head[data-anchor="p:'+core+'"]'),box=core=>head(core)?.querySelector('.program-select');
    const ticked=core=>box(core)?.getAttribute('aria-checked')==='true';
    const selectAll=key=>group(key)?.querySelector(':scope > h3 .section-select');
    const bar=()=>d.getElementById('sessions-select-bar'),barText=()=>bar()?.textContent || '';
    // What a ⋯ item visibly says: its glyph, then the menu's ::after (its data-menu-label).
    const seen=n=>n?[n.textContent,w.getComputedStyle(n,'::after').content.replace(/^"(.*)"$/u,'$1')].filter(s=>s && s!=='none' && s!=='normal').join(' '):null;
    const bulk=what=>d.querySelector('[data-bulk="'+what+'"]'),offered=()=>[...d.querySelectorAll('[data-bulk]')].map(seen);
    const marksPosts=kind=>fx.outer.filter(([u,m])=>u==='/api/marks/'+kind&&m==='POST');
    const lastSeal=()=>fx.calls.filter(([u,m])=>u==='/api/program-seal'&&m==='POST').at(-1)?.[2];
    const sorted=list=>JSON.stringify([...list].sort());
    // ---- Entering: global ⋯ → ☑ Select programs; every program head gets a tick box, every program section Select all.
    const enter=d.getElementById('sessions-select-mode');
    check('global ⋯ offers ☑ Select programs beside ⟳ and 📇',seen(enter)==='☑ Select programs'&&enter.closest('.sidebar-menu-panel')===d.querySelector('.program-cards-open').closest('.sidebar-menu-panel'));
    check('outside selection no program head draws a tick box and no bar shows',!d.querySelector('.program-select')&&!bar());
    press(enter);
    check('selecting shows the bar above the list (outside the scrolling list) with its count and Done',!!bar()&&!d.getElementById('sessions-list').contains(bar())&&barText().includes('0 selected')&&!!bar().querySelector('.select-bar-done'));
    check('every drawn program head has a tick box; stubs have none',[1,4,6,7,8,9,10,11,12].every(i=>!!box(C(i)))&&!d.querySelector('.session-stub .program-select'));
    check('Favorite programs, 📌 Pinned, Running now and Quick programs each offer Select all N shown for the rows they draw',
      selectAll('programs:favorite')?.textContent==='Select all 7 shown'&&selectAll('programs:showcase')?.textContent==='Select all 2 shown'&&
      selectAll('programs:running')?.textContent==='Select all 1 shown'&&selectAll('programs:quick')?.textContent==='Select all 2 shown');
    if(phone){const r=box(C(1)).getBoundingClientRect(),s=selectAll('programs:favorite').getBoundingClientRect();
      check('phone tick boxes and Select all are thumb-sized',r.width>=40&&r.height>=44&&s.height>=30);
      check('phone: the tick box shares the name’s line',Math.abs(r.top-head(C(1)).querySelector('.name-text').getBoundingClientRect().top)<24);
      check('phone: the bar’s buttons are thumb-sized',bar().querySelector('.select-bar-done').getBoundingClientRect().height>=44);}
    // ---- Select all shown, then untick the few to keep.
    const headingClosed=()=>api.state.sections.collapsed.has('programs:favorite');
    press(selectAll('programs:favorite'));
    check('one tap ticks every favorite shown, without folding the section',[1,4,6,7,8,9,10].every(i=>ticked(C(i)))&&barText().includes('7 selected')&&!headingClosed()&&
      selectAll('programs:favorite').textContent==='Unselect all 7 shown');
    press(box(C(1)));
    check('a tap on one box unticks just that program',!ticked(C(1))&&ticked(C(4))&&barText().includes('6 selected')&&selectAll('programs:favorite').textContent==='Select all 7 shown');
    const oldHead=head(C(4));api.inventory(true);
    check('ticks are kept by program, not by DOM node: a full repaint draws them again',head(C(4))!==oldHead&&[4,6,7,8,9,10].every(i=>ticked(C(i)))&&!ticked(C(1))&&barText().includes('6 selected'));
    press(selectAll('programs:showcase'));
    check('Pinned’s Select all adds its two',ticked(C(2))&&ticked(C(3))&&barText().includes('8 selected'));
    // ---- The Actions menu: one item per action that applies, each saying how many of the selection it changes.
    check('Actions ▾ offers each action with its count; a mixed pin selection offers Pin 6 of 8 and Unpin 2 of 8; Seal and accept only where ⋯ would ['+offered().join(' | ')+']',
      JSON.stringify(offered())===JSON.stringify(['☆ Unstar 8','✓ Keep 7 of 8','↩ Remove Keep 1 of 8','📌 Pin 6 of 8','📌 Unpin 2 of 8','🔒 Seal 8','📤 Release 8','✓ Seal and accept 7 of 8'])&&
      bar().querySelector('.sidebar-menu-toggle').textContent==='Actions ▾');
    const releaseHelp=bulk('release').title,selectedKinds=()=>new Set([...api.state.select.cores].map(core=>fx.programs.find(p=>p.core===core).kind));
    check('mixed full and quick selections get the shared Release explanation, not a false promise that quick pages leave daily',
      selectedKinds().has('full')&&selectedKinds().has('quick')&&
      ['For full programs','two-day grace','For quick programs, Release moves no pages at the daily archive',
        'Keep, not Release, prevents automatic sealing', 'manual archive cut'].every(text=>releaseHelp.includes(text)));
    press(bar().querySelector('.select-bar-none'));press(box(C(8)));
    check('a full-only selection retains Release and the same accurate explanation',
      selectedKinds().size===1&&selectedKinds().has('full')&&bulk('release').title===releaseHelp&&offered().includes('📤 Release 1'));
    press(bar().querySelector('.select-bar-none'));press(box(C(2)));
    check('a quick-only selection retains Release without changing eligibility, with the daily limit and Keep explained',
      selectedKinds().size===1&&selectedKinds().has('quick')&&bulk('release').title===releaseHelp&&offered().includes('📤 Release 1'));
    press(bar().querySelector('.select-bar-none'));for(const i of [2,3,4,6,7,8,9,10])press(box(C(i)));
    check('reading the explanations writes no action and restores the mixed selection',
      api.state.select.cores.size===8&&!fx.calls.some(([,method])=>method==='POST'));
    const keepStars=JSON.parse(JSON.stringify(fx.pins)),markWrites=marksPosts('stars').length,
      queueWrites=fx.calls.filter(([u,m])=>u==='/api/program-seal'&&m==='POST').length;
    press(bulk('keep'));await settled('bulk Keep');api.inventory(true);
    const keepCalls=marksPosts('stars').slice(markWrites);
    check('bulk Keep deepens the existing card action once per eligible star, leaving the already-kept one alone',
      keepCalls.length===7&&keepCalls.every(([, ,body])=>Object.keys(body.set).length===1&&Object.values(body.set)[0].mark==='keep')&&
      !keepCalls.some(([, ,body])=>Object.hasOwn(body.set,'program:'+C(3)))&&
      [2,3,4,6,7,8,9,10].every(i=>fx.pins['program:'+C(i)].mark==='keep'&&fx.pins['program:'+C(i)].pinned_at===keepStars['program:'+C(i)].pinned_at)&&
      !bulk('keep')&&offered().includes('↩ Remove Keep 8'));
    press(bulk('unkeep'));await settled('bulk Remove Keep');api.inventory(true);
    check('bulk Remove Keep removes only the mark, keeps ticks and leaves the seal queue untouched',
      [2,3,4,6,7,8,9,10].every(i=>!fx.pins['program:'+C(i)].mark&&fx.pins['program:'+C(i)].pinned_at===keepStars['program:'+C(i)].pinned_at&&ticked(C(i)))&&
      offered().includes('✓ Keep 8')&&!bulk('unkeep')&&
      fx.calls.filter(([u,m])=>u==='/api/program-seal'&&m==='POST').length===queueWrites);
    // ---- Pin / Unpin: one marks write each, of exactly the keys it names.
    let posts=marksPosts('showcase').length;press(bulk('pin'));await settled('bulk Pin');await until(()=>!d.querySelector('.program-head[data-anchor="p:'+C(4)+'"]')?.closest('[data-group="programs:favorite"]'),'pinned rows move');
    const pinBody=marksPosts('showcase').at(-1)?.[2];
    check('Pin posts one showcase write of the six unpinned programs, never the pinned two',marksPosts('showcase').length===posts+1&&
      sorted(Object.keys(pinBody.set))===sorted([4,6,7,8,9,10].map(i=>'program:'+C(i)))&&Object.values(pinBody.set).every(v=>JSON.stringify(v)==='{}'));
    check('all eight are pinned, they now draw in 📌 Pinned, and they stay ticked',[2,3,4,6,7,8,9,10].every(i=>!!fx.showcase['program:'+C(i)]&&ticked(C(i))&&!!head(C(i))?.closest('[data-group="programs:showcase"]'))&&barText().includes('8 selected'));
    check('then Actions offers Unpin 8 and no Pin',offered().includes('📌 Unpin 8')&&!bulk('pin'));
    posts=marksPosts('showcase').length;press(bulk('unpin'));await settled('bulk Unpin');await until(()=>!Object.keys(fx.showcase).length,'unpinned');api.inventory(true);
    const unpinBody=marksPosts('showcase').at(-1)?.[2];
    check('Unpin posts one write removing all eight',marksPosts('showcase').length===posts+1&&Object.keys(unpinBody.set).length===8&&Object.values(unpinBody.set).every(v=>v===null)&&offered().includes('📌 Pin 8'));
    // ---- Seal and accept: one batch of exactly the programs whose ⋯ offers it, through the server's one queue.
    const VIA=phone?'app:phone':'app:desktop',accepted=[2,3,4,6,7,8,10].map(C);
    press(bulk('release'));await settled('bulk Release');api.inventory(true);
    const releaseBody=lastSeal(),released=fx.seals.queue.entries.filter(e=>e.batch===api.state.select.batch);
    check('Release posts one batch for all eight eligible programs, including the unfinished one, with no seal fields',
      releaseBody.action==='release'&&releaseBody.via===VIA&&releaseBody.batch===true&&
      sorted(releaseBody.items.map(i=>i.core))===sorted([2,3,4,6,7,8,9,10].map(C))&&releaseBody.items.every(i=>Object.keys(i).join()==='core'));
    check('queued releases leave no duplicate Release or Seal in Actions',!bulk('release')&&!bulk('seal')&&barText().includes('Queued 8'));
    released[0].state='running';await refresh();
    check('the release batch says Releasing, not Sealing',barText().includes('Releasing 1 of 8'));
    press(bar().querySelector('.select-bar-cancel'));await settled('cancel queued releases');
    Object.assign(released[0],{state:'done',ended_at:Date.now()/1000,reply:{ok:true},message:'Release recorded.'});await refresh();
    check('the completed release keeps stars and ticks and exposes only the receipt-backed Undo',
      barText().includes('Released 1 of 1')&&offered().includes('↩ Revoke release 1 of 8')&&
      [2,3,4,6,7,8,9,10].every(i=>!!fx.pins['program:'+C(i)]&&ticked(C(i))));
    press(bulk('release_revoke'));await settled('bulk Revoke release');
    const revoked=fx.seals.queue.entries.at(-1);
    check('bulk Revoke release includes only the known successful app receipt',
      lastSeal().action==='release_revoke'&&lastSeal().via===VIA&&JSON.stringify(lastSeal().items)===JSON.stringify([{core:released[0].core}]));
    Object.assign(revoked,{state:'done',ended_at:Date.now()/1000+1,reply:{ok:true}});await refresh();
    check('revoke completion removes its Undo without sealing anything',!bulk('release_revoke')&&offered().includes('📤 Release 8')&&barText().includes('Revoked release 1 of 1'));
    press(bulk('accept'));await settled('bulk Seal and accept');api.inventory(true);
    const acceptBody=lastSeal();
    check('Seal and accept posts one batch: completed, no star cleared, the owing program left out',acceptBody.action==='seal'&&acceptBody.via===VIA&&acceptBody.batch===true&&
      sorted(acceptBody.items.map(i=>i.core))===sorted(accepted)&&acceptBody.items.every(i=>i.outcome==='completed'&&i.clear_star===false));
    const batch=fx.seals.queue.entries.filter(e=>e.batch===api.state.select.batch);
    check('the bar says Queued 7 with Cancel, each row says Queued, and Actions now offers Seal 1 of 8 (the one left)',barText().includes('Queued 7')&&!!bar().querySelector('.select-bar-cancel')&&
      head(C(4)).parentElement.querySelector(':scope > .program-seal-line')?.textContent.includes('Queued')&&offered().includes('🔒 Seal 1 of 8')&&!bulk('accept'));
    Object.assign(batch[0],{state:'running',started_at:Date.now()/1000});await refresh();
    check('progress follows the queue: Sealing 1 of 7',barText().includes('Sealing 1 of 7'));
    press(bar().querySelector('.select-bar-cancel'));await until(()=>batch.slice(1).every(e=>e.state==='cancelled')&&barText().includes('Sealing 1 of 1'),'batch Cancel');
    check('Cancel takes back the not-started rest of that batch only',JSON.stringify(lastSeal())===JSON.stringify({schemaVersion:1,action:'cancel',batch:batch[0].batch})&&batch[0].state==='running');
    Object.assign(batch[0],{state:'done',ended_at:Date.now()/1000,reply:{ok:true,result:'sealed',outcome:'completed',star:null,message:'Sealed'}});
    fx.seals.sealed[batch[0].core]={sealed_at:Date.now(),seal:'[ap:SEAL00]',via:VIA,outcome:'completed'};await refresh();
    check('a finished batch says Sealed 1 of 1, and the sealed one leaves both seal items',barText().includes('Sealed 1 of 1')&&offered().includes('🔒 Seal 7 of 8')&&offered().includes('✓ Seal and accept 6 of 8'));
    // ---- Seal (stopped): the rest, one batch; a refusal stays on its own row.
    press(bulk('seal'));await settled('bulk Seal');api.inventory(true);
    const sealBody=lastSeal(),rest=[2,3,4,6,7,8,9,10].map(C).filter(c=>c!==batch[0].core);
    check('Seal posts one batch of every unsealed selected program, stopped',sealBody.batch===true&&sorted(sealBody.items.map(i=>i.core))===sorted(rest)&&sealBody.items.every(i=>i.outcome==='stopped'&&i.clear_star===false));
    const second=fx.seals.queue.entries.filter(e=>e.batch===api.state.select.batch),refusedCore=second[0].core;
    for(const e of second){if(e===second[0])Object.assign(e,{state:'refused',ended_at:Date.now()/1000,message:'Running: can’t seal while it runs.',reply:{ok:false,result:'refused',refusal:{class:'running'},star:null}});
      else{Object.assign(e,{state:'done',ended_at:Date.now()/1000,reply:{ok:true,result:'sealed',outcome:'stopped',star:null}});fx.seals.sealed[e.core]={sealed_at:Date.now(),seal:'[ap:SEAL00]',via:VIA,outcome:'stopped'};}}
    await refresh();
    check('the finished batch counts its refusal, which stays on its own row',barText().includes('Sealed 6 of 7 · 1 not sealed')&&
      head(refusedCore).parentElement.querySelector(':scope > .program-seal-line .program-seal-refusal')?.textContent.includes('can’t seal while it runs'));
    check('sealing kept every star (the ⋯ seals never clear one) and every tick',[2,3,4,6,7,8,9,10].every(i=>!!fx.pins['program:'+C(i)])&&barText().includes('8 selected'));
    // ---- Unstar: the cards' Clear of exactly the starred selected programs, with its exact Undo in the bar.
    const before=JSON.parse(JSON.stringify(fx.pins));press(bulk('unstar'));await settled('bulk Unstar');api.inventory(true);
    const clearBody=fx.calls.filter(([u,m])=>u==='/api/program-cards/clear'&&m==='POST').at(-1)?.[2];
    check('Unstar posts one clear of exactly the eight',sorted(clearBody.cores)===sorted([2,3,4,6,7,8,9,10].map(C))&&[2,3,4,6,7,8,9,10].every(i=>!fx.pins['program:'+C(i)])&&!!fx.pins['program:'+C(1)]);
    check('they leave Favorite programs but stay ticked where they now draw; the bar offers Undo',!head(C(4))?.closest('[data-group="programs:favorite"]')&&ticked(C(4))&&ticked(C(9))&&
      barText().includes('8 selected')&&barText().includes('Unstarred 8')&&!!bar().querySelector('.select-bar-undo-button')&&offered().includes('★ Star 8'));
    press(bar().querySelector('.select-bar-undo-button'));await until(()=>[2,3,4,6,7,8,9,10].every(i=>!!fx.pins['program:'+C(i)])&&!api.state.cards.pending.size,'bulk Undo');api.inventory(true);
    check('Undo restores every star with its original fields and leaves the bar',[2,3,4,6,7,8,9,10].every(i=>JSON.stringify(fx.pins['program:'+C(i)])===JSON.stringify(before['program:'+C(i)]))&&
      !bar().querySelector('.select-bar-undo-button'));
    // ---- Star (the symmetric item): one stars write of the unstarred selected program.
    press(box(C(11)));check('ticking an unstarred program offers Star 1 of 9 beside Unstar 8 of 9',offered().includes('★ Star 1 of 9')&&offered().includes('☆ Unstar 8 of 9'));
    check('Keep counts only active stars, not the unstarred selected program',offered().includes('✓ Keep 8 of 9'));
    posts=marksPosts('stars').length;press(bulk('star'));await settled('bulk Star');await until(()=>!!fx.pins['program:'+C(11)],'Star');
    check('Star posts one stars write of that program alone',marksPosts('stars').length===posts+1&&JSON.stringify(marksPosts('stars').at(-1)[2].set)===JSON.stringify({['program:'+C(11)]:{}}));
    // ---- Select none, Done, and ⋯ → ☑ Select on one row.
    press(bar().querySelector('.select-bar-none'));check('Select none unticks everything and keeps selecting',barText().includes('0 selected')&&!!box(C(4))&&!d.querySelector('.program-select[aria-checked="true"]'));
    press(bar().querySelector('.select-bar-done'));
    check('Done leaves selection: no bar, no tick boxes, the global item says Select programs again',!bar()&&!d.querySelector('.program-select')&&seen(d.getElementById('sessions-select-mode'))==='☑ Select programs');
    press(head(C(6)).querySelector('.program-select-item'));
    check('a program row’s ⋯ → ☑ Select starts selecting with that program ticked',!!bar()&&barText().includes('1 selected')&&ticked(C(6))&&!ticked(C(4)));
    press(bar().querySelector('.select-bar-done'));
    check('no confirmation dialog anywhere',fx.confirms===0);
    check('no page errors',fx.errors.length===0);
    const allowed=(u,m)=>m!=='POST' || ['/api/pins','/api/showcase','/api/program-cards/clear','/api/program-cards/restore','/api/program-seal'].includes(u);
    check('no write but stars, pins, the cards’ clear/restore and the seal queue',fx.calls.every(([u,m])=>allowed(new URL(u,'http://fixture').pathname,m)));
    document.body.dataset.testPassed='true';
  } catch(e) {checks.push({name:'exception',passed:false,error:String(e.stack||e)});document.body.dataset.testPassed='false';}
  output();
})();
