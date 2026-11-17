/* Actual markup/module adapters for C13. This file reads/dispatches; it does not classify, page or paint rows. */
(async function conversationFixtureScenario() {
  'use strict';
  const scenario=document.currentScript?.dataset.scenario || 'smoke';
  const H=ConversationHarness, checks=[],observations=[],runs=[],timings=[],availability=[],errors=[];
  const check=(name,passed,detail)=>{checks.push({name,passed:!!passed,...(detail===undefined?{}:{detail})});if(!passed)throw Error(name);};
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const until=async(fn,what,attempts=600)=>{for(let i=0;i<attempts;i++){const value=fn();if(value)return value;await sleep(5);}throw Error(what+' did not settle');};
  const base=new URL('../static/',location.href), sharedBase=new URL('../../chrome-extension/codenomad-session-watcher/',base),cache=new Map();
  const asset=async name=>{
    name=name.replace(/^\//,'');
    if(!cache.has(name))cache.set(name,(async()=>{
      const root=['tool-record-text.js','tool-preview-core.js'].includes(name)?sharedBase:base;
      const response=await fetch(new URL(name,root));if(!response.ok)throw Error('fixture asset missing: '+name);return response.text();
    })());
    return cache.get(name);
  };
  const nodes=new WeakMap();let nodeSequence=0;
  const nodeId=node=>{if(!node)return null;if(!nodes.has(node))nodes.set(node,'mounted_'+(++nodeSequence));return nodes.get(node);};
  const rect=node=>{if(!node)return null;const r=node.getBoundingClientRect();return {top:r.top,left:r.left,width:r.width,height:r.height,bottom:r.bottom,right:r.right};};
  const realClock=w=>({Date:w.Date,performance:w.performance,now:()=>w.Date.now(),setTimeout:w.setTimeout.bind(w),clearTimeout:w.clearTimeout.bind(w),
    setInterval:w.setInterval.bind(w),clearInterval:w.clearInterval.bind(w),requestAnimationFrame:w.requestAnimationFrame.bind(w),cancelAnimationFrame:w.cancelAnimationFrame.bind(w)});

  async function loadActualPage(frame,name,{reader,storage,observe,host,tab,limits={}}) {
    const parsed=new DOMParser().parseFromString(await asset(name),'text/html');
    const scripts=[...parsed.querySelectorAll('script')].map(s=>({src:s.getAttribute('src'),text:s.textContent}));
    for(const script of parsed.querySelectorAll('script'))script.remove();
    for(const link of [...parsed.querySelectorAll('link')]){
      if(link.rel==='stylesheet'){const style=parsed.createElement('style');style.textContent=await asset(link.getAttribute('href'));link.replaceWith(style);}
      else link.remove();
    }
    const b=parsed.createElement('base');b.href=base.href;parsed.head.prepend(b);
    const ready=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
    frame.srcdoc='<!doctype html>'+parsed.documentElement.outerHTML;await ready;
    const w=frame.contentWindow,d=w.document,transport=reader.actor(host,tab),clock=realClock(w);
    w.addEventListener('error',e=>errors.push({host,tab,error:e.message || e.target?.src || 'resource error'}));
    w.addEventListener('unhandledrejection',e=>errors.push({host,tab,error:String(e.reason?.stack || e.reason)}));
    const local=storage.connect(host+':'+tab,change=>{
      const event=new w.Event('storage');for(const [key,value]of Object.entries({...change,storageArea:local,url:location.href}))Object.defineProperty(event,key,{value});w.dispatchEvent(event);
    });
    Object.defineProperty(w,'localStorage',{configurable:true,value:local});
    Object.defineProperty(w,'sessionStorage',{configurable:true,value:H.makeStorage()});
    Object.defineProperty(w.navigator,'clipboard',{configurable:true,value:{writeText:async text=>storage.setItem('fixture_copied',text),readText:async()=>''}});
    w.confirm=()=>true;
    // This exact provider URL becomes an in-memory fixture event, never a network request.
    // Every other nonfixture origin is rejected by makeReader.
    w.fetch=(input,options)=>String(input)==='https://openrouter.ai/api/v1/chat/completions'?
      transport.fetch('/__fixture__/refine',options):transport.fetch(input,options);
    // Startup's lazy frame request is recorded, then this same actual frame is populated by loadActualPage.
    // Nothing navigates to a production route or substitutes another page.
    const sessions=d.getElementById('claude-sessions-frame');
    if(sessions){let requested='';Object.defineProperty(sessions,'src',{configurable:true,get:()=>requested,set:value=>{requested=String(value);}});}
    for(const spec of scripts){
      const script=d.createElement('script');
      if(spec.src)script.textContent=await asset(spec.src);else script.textContent=spec.text;
      if(/(?:^|\/)(?:sessions|m)\.js$/.test(spec.src || ''))script.conversationDependencies={reader:transport,clock,limits,observe};
      d.body.append(script); // Exact asset bytes; no production source-string substitution.
    }
    return {w,d,clock,disconnect:local.disconnect};
  }

  // @beacon[
  //   id=opc-pane-tests@mountConversationShell,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Mounts real editor/sessions or phone/Programs with fixture dependencies and direct-parent wiring; can capture the first native page before a later Following settle and waits for the exact validated destination generation before a scheduled Send.,
  // ]
  async function mountConversationShell({device,id,reader,storage=H.makeStorage(),limits={},programs=false}) {
    const frame=document.createElement('iframe');frame.className='fixture-shell'+(device==='phone'?' fixture-phone':'');frame.title='Actual '+device+' fixture '+id;document.body.append(frame);
    let api=null,editor=null,view=null,w,d;
    async function boot(){
    if(device==='desktop'){
      storage.setItem('pane_backend_v1','claude');
      editor=await loadActualPage(frame,'index.html',{reader,storage,host:'desktop-editor',tab:id});
      const child=editor.d.getElementById('claude-sessions-frame');
      view=await loadActualPage(child,'sessions.html',{reader,storage,host:device,tab:id,limits,observe:value=>api=value});
    }else{
      view=await loadActualPage(frame,'m.html',{reader,storage,host:device,tab:id,limits,observe:value=>api=value});
      if(programs){const child=view.d.getElementById('m-programs-frame');await loadActualPage(child,'m-programs.html',{reader,storage,host:'phone-programs',tab:id});}
    }
    await until(()=>api,'actual presenter facade');
    ({w,d}=view);
    }
    await boot();
    const el=name=>d.getElementById(device==='phone'?'m-'+name:name);
    const chat=()=>device==='phone'?(api.state.viewing?.chat || api.state.chat):null;
    const settle=async()=>{
      await until(()=>device==='phone'?chat()?.loaded&&!chat()?.busy&&!chat()?.paging:!!api.state.session&&!api.state.loading,'actual rows');
      await sleep(10);
    };
    let selected=null;
      // @beacon[
      //   id=opc-pane-tests@snapshotConversationShell,
      //   slice_labels=opc-pane,opc-conversation,
      //   kind=ast,
      //   comment=Observes real keyed state and mounted nodes including raw words coverage accounting outline focus scroll flash drafts target commands and receipts; missing phone accounting stays explicitly unavailable.,
      // ]
      function snapshotConversationShell(){
        const state=api.state,c=chat(),raw=device==='desktop'?state.order.map(key=>state.rows.get(key)).filter(Boolean):[...(c?.rows.values() || [])].sort((a,b)=>a.event.seq-b.event.seq);
        const actualSession=device==='desktop'?state.session:c;
        const actual=[...reader.datasets.values()].find(f=>f.descriptor.sessionRef===actualSession?.sessionRef&&
          f.descriptor.backend===(device==='desktop'?state.session?.backend==='history'?'history':state.session?.backend==='opencode'?'opencode':'claude':c?.reader.backend));
        const rows=raw.map(row=>{
          const event=device==='desktop'?JSON.parse(row.signature):row.event;
          return {rowId:event.uuid || event.recordRef,recordRef:event.recordRef,seq:event.seq,itemKey:event.star?.key || null,
            nodeId:nodeId(row.node),connected:row.node.isConnected,hidden:row.node.hidden,sourceText:event.text,paintedText:row.node.textContent,
            rect:rect(row.node),flash:row.node.classList.contains(device==='phone'?'m-flash':'reveal-flash'),calls:(event.calls || []).map(call=>({id:call.id,key:call.star?.key || null})),
            kind:event.kind,partial:!!event.partial};
        });
        const scroller=el(device==='phone'?'conversation':'history-viewport'),active=d.activeElement;
        const error=device==='desktop'?state.readError?.message || state.resyncWarn?.message || null:c?.readError || (el('read-status')?.dataset.error==='true'?el('read-status').textContent:null);
        const epoch=device==='desktop'?state.epoch:c?.fileEpoch;
        const outline=[...(state.outlines?.values() || [])].filter(o=>o.epoch===epoch).map(o=>({ready:!!o.ready,reading:!!o.reading,tried:!!o.tried,
          complete:!!o.complete,failed:!!o.failed,unsupported:!!o.unsupported,end:o.end,
          rows:(o.items || []).map(item=>({seq:item.seq,rowId:item.uuid || null,kind:item.kind,readKey:item.star?.key || null}))}));
        return {viewId:actual?.viewId || null,source:actual?.source || null,sessionKey:api.conversationKey(),
          rows,boundaryRows:device==='phone'?[...(c?.marks?.values() || [])].map(row=>({rowId:row.uuid,seq:row.seq,kind:row.kind,sourceText:row.text,nodeId:null})):[],
          coverage:{lo:device==='desktop'?raw[0]?.seq ?? null:c?.top ?? null,hi:device==='desktop'?raw.at(-1)?.seq ?? null:c?.hi ?? null,
            atStart:device==='desktop'?api.atStart():c?.top===0,forward:device==='desktop'?state.next:c?.next,delta:device==='desktop'?state.delta:c?.delta},
          accounting:{residentRowJsonBytes:raw.reduce((n,row)=>n+2*H.bytes(device==='desktop'?row.signature:row.event),0),
            productionUsed:device==='desktop'?state.used:null,productionAccountingAvailable:device==='desktop'},
          epoch:device==='desktop'?state.epoch:c?.fileEpoch,
          viewGeneration:device==='desktop'?state.generation:c?.revision ?? null,
          processGeneration:device==='desktop'?state.session?.generation ?? null:state.viewing?null:c?.generation ?? state.target?.generation ?? null,
          status:error?'unavailable':rows.length?'ok':'empty',error,outline,follow:state.follow,
          scroll:{top:scroller?.scrollTop,height:scroller?.scrollHeight,clientHeight:scroller?.clientHeight},
          focus:{id:active?.id || '',tag:active?.tagName || '',selectionStart:active?.selectionStart ?? null,selectionEnd:active?.selectionEnd ?? null},
          target:device==='phone'?{selected:state.selected,executionId:state.target?.executionId || null}:editor?HClone(editor.w.eval('({backend:state.backend,targetRevision:state.targetRevision,claudeTarget:state.claudeTarget,ocManagerTarget:state.ocManagerTarget})')):null,
          draftText:(device==='phone'?el('draft'):editor?.d.getElementById('transcript'))?.value || '',storage:storage.snapshot(),
          draftRecords:device==='phone'?HClone(api.drafts()?.list() || []):HClone(editor?.w.eval('drafts?.list() || []') || []),
          reads:reader.requests.filter(r=>r.tab===id&&r.method==='GET').length,writes:reader.requests.filter(r=>r.tab===id&&r.method==='POST').length,
          noteEditor:(()=>{const doc=device==='desktop'?editor.d:d,box=doc.querySelector('.opc-note-text');return {open:!!box,text:box?.value ?? null,readOnly:box?.readOnly ?? null,
            pending:(device==='desktop'?editor.w:w).opcNoteEditor?.pending?.() || []};})(),
          notes:Object.fromEntries(Object.keys(reader.library.entries).slice(0,20).map(key=>[key,w.opcItemStars?.noteOf(key)])),
          marks:Object.fromEntries((actual?.events || []).filter(e=>e.star).slice(0,20).map(e=>[e.star.key,w.opcMarks?.kind('round-reads').explicit(e.star.key)])),
          stars:{items:d.querySelectorAll('.opc-stars-item').length,shown:!!w.opcItemStars?.listShown?.(),count:d.querySelector('.opc-stars-count')?.textContent || ''},
          commands:reader.mutations.filter(m=>reader.requests.find(r=>r.id===m.request)?.tab===id),receipts:reader.receipts.filter(r=>reader.requests.find(q=>q.id===r.request)?.tab===id),
          rounds:{total:state.rounds?.total ?? null,items:state.rounds?.rounds?.length ?? null,
            entries:(state.rounds?.rounds || []).map(entry=>({id:entry.id,seq:entry.info?.seq,uuid:entry.info?.uuid,readKey:entry.info?.readKey,readTime:entry.info?.readTime,read:entry.read}))}};
      }
    const adapter={id,device,frame,get w(){return w;},get d(){return d;},get api(){return api;},storage,reader,get clock(){return view.clock;},get editor(){return editor;},settle,snapshot:snapshotConversationShell,
      async dispatch(action){
        const started=performance.now();
        if(action.type==='paneReset'){
          const source=selected?.source;view.disconnect();editor?.disconnect();api=null;await boot();if(source)await adapter.dispatch({type:'open',source});
        }else if(action.type==='open'){
          selected=reader.datasets.get(action.source);if(!selected)throw Error('fixture source not selected');
          const row=HClone(selected.descriptor);
          if(device==='desktop'){
            const session=selected.source==='opencode'?api.openCodeSession(row):row;
            await api.browse(session,null,null,{readOnly:true});
          }else{
            const session={...row,label:row.role,id:row.id,key:selected.sessionKey};
            api.openSession({schemaVersion:1,type:'open-session',session},{readOnly:true});
          }
          if(action.captureFirstPage){
            // Observe the initial useful native page, not a later poll reached by the generic settle delay.
            await until(()=>device==='desktop'?api.state.rows.size>0:chat()?.loaded&&chat()?.rows.size>0,'first actual page');
            const first=adapter.snapshot();timings.push({actor:id,source:selected.source,action:action.type,ms:performance.now()-started});return first;
          }
          await settle();
        }else if(action.type==='draft'){
          const box=device==='phone'?el('draft'):editor.d.getElementById('transcript');box.value=action.text;box.dispatchEvent(new box.ownerDocument.defaultView.Event('input',{bubbles:true}));
        }else if(action.type==='first'){await(device==='desktop'?api.toFirst():api.first());await settle();}
        else if(action.type==='later'){
          if(device==='desktop')await api.loadNewer();
          else {const scroller=el('conversation');scroller.dispatchEvent(new w.Event('touchstart'));scroller.scrollTop=scroller.scrollHeight;scroller.dispatchEvent(new w.Event('scroll'));await sleep(180);}
          await settle();
        }else if(action.type==='older'){
          if(device==='desktop')await api.loadOlder();
          else {const scroller=el('conversation');scroller.dispatchEvent(new w.Event('touchstart'));scroller.scrollTop=0;scroller.dispatchEvent(new w.Event('scroll'));await sleep(180);}
          await settle();
        }else if(action.type==='latest'){await(device==='desktop'?api.latest():api.latest());await settle();}
        else if(action.type==='poll'){await api.poll();await settle();}
        else if(action.type==='read'){await(device==='desktop'?api.page(api.state.delta,'delta'):api.readChat());await sleep(10);}
        else if(action.type==='inventory'){await(device==='desktop'?api.list():api.loadManagers());}
        else if(action.type==='validate'){await(device==='desktop'?api.useTarget():api.observeState());await sleep(10);}
        else if(action.type==='chooseManager'){
          if(device==='desktop'){api.useTarget();await until(()=>editor.w.eval('state.claudeTarget?.executionId')===selected.descriptor.executionId&&
            editor.w.eval('state.claudeTarget?.generation')===selected.descriptor.generation,'actual validated Send destination and generation');}
          else await api.selectManager(selected.descriptor.executionId);
        }
        else if(action.type==='send'){await(device==='phone'?api.send():editor.w.eval('send()'));await sleep(10);}
        else if(action.type==='switchDraft'){if(device==='phone')api.switchDraft(action.id);else editor.w.eval('switchDraft('+JSON.stringify(action.id)+')');}
        else if(action.type==='stars'){await w.opcItemStars.ready;if(device==='desktop')api.openStars('all');else api.starred('all');await sleep(10);}
        else if(action.type==='showItem'){await(device==='desktop'?api.showStar(action.key,reader.library.entries[action.key]):api.showItem(action.key,reader.library.entries[action.key]));await settle();}
        else if(action.type==='showResident'||action.type==='show'){
          const snap=adapter.snapshot(),event=action.rowId?selected.events.find(e=>e.uuid===action.rowId):selected.events.find(e=>e.uuid===snap.rows.find(r=>r.kind==='assistant'&&r.sourceText)?.rowId);
          if(!event)throw Error('fixture Show row absent');
          const session=device==='desktop'?undefined:{kind:'viewer',descriptor:{...selected.descriptor,label:'Fixture',key:selected.sessionKey}};
          const turn=device==='desktop'?{session:{kind:'claude',sessionRef:selected.descriptor.sessionRef,scopeRef:selected.descriptor.scopeRef,uuid:selected.descriptor.uuid},seq:event.seq,uuid:event.uuid}:
            {session,seq:event.seq,uuid:event.uuid,readOnly:true};
          if(device==='desktop'){
            // turnAt supplies the actual production session grammar for resident and far positional Show.
            const resident=api.state.rows.values().next().value;
            const actual=resident?api.turnAt(resident.node):null;
            if(!actual)throw Error('actual turn descriptor unavailable');
            await api.showTurn({...actual,seq:event.seq,uuid:event.uuid,readOnly:true});
          }else await api.showTurn(turn);
          await settle();
        }else if(action.type==='rounds'){
          if(device==='desktop'){if(action.reopen&&api.state.roundsShown)el('history-latest-badge').click();if(!api.state.roundsShown)el('history-latest-badge').click();}
          else {if(action.reopen)api.rounds(false);api.rounds(true);}
          await sleep(10);
        }else if(action.type==='quota')storage.fail(action.message);
        else if(action.type==='storageRecover')storage.recover();
        else if(action.type==='mark'){
          const marks=w.opcMarks.kind('round-reads');marks.watch(action.key);await until(()=>marks.available,'actual marks reader');await marks.set(action.key,action.read);
        }else if(action.type==='markRefresh')await w.opcMarks.kind('round-reads').refresh();
        else if(action.type==='noteOpen'){
          await w.opcItemStars.ready;w.opcItemStars.editNote(action.key);
          const doc=device==='desktop'?editor.d:d,box=await until(()=>doc.querySelector('.opc-note-text'),'actual Edit Note window');
          if(action.text!==undefined){box.value=action.text;box.dispatchEvent(new box.ownerDocument.defaultView.Event('input',{bubbles:true}));}
        }else if(action.type==='noteSave'||action.type==='noteCancel'||action.type==='noteRefine'||action.type==='noteRAS'){
          const doc=device==='desktop'?editor.d:d;
          const selector={noteSave:'.opc-note-save',noteCancel:'.opc-note-cancel',noteRefine:'.opc-note-refine',noteRAS:'.opc-note-ras'}[action.type];
          const button=doc.querySelector(selector);if(!button)throw Error('actual note action missing: '+selector);button.click();
          if(action.type==='noteRAS')doc.querySelector('.opc-note-ras-refine').click();
          await sleep(10);
        }
        else if(action.type==='note'){
          const store=w.opcItemStars;await store.saveNote(action.key,action.text);await sleep(10);
        }else throw Error('unmodelled actual presenter action: '+action.type);
        timings.push({actor:id,source:selected?.source,action:action.type,ms:performance.now()-started});
      },dispose(){view.disconnect();editor?.disconnect();frame.remove();}
    };
    return adapter;
  }
  function HClone(value){return JSON.parse(JSON.stringify(value));}

  // @beacon[
  //   id=opc-pane-tests@measureOriginLocalBaseline,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Records total origin-local keys and serialized bytes after repeated actual note saves view choices generation renewals and inert journalled Sends on both shells; exact unsent words and corrupted-snapshot sensitivity are checked without pruning or inventing retirement eligibility.,
  // ]
  async function measureOriginLocalBaseline(){
    const fixtures=H.SOURCES.map(source=>H.makeScaleFixture({source,rows:120})),library=await H.makeLibraryFixture({count:8,fixture:fixtures[0]}),
      reader=H.makeReader({fixtures,library,origin:location.origin}),samples=[],actors=[];
    const valid=sample=>sample.keys===Object.keys(sample.entries).length&&sample.serializedBytes===H.bytes(Object.entries(sample.entries))&&
      sample.protectedWords.every(words=>Object.values(sample.entries).some(value=>value.includes(words)));
    const capture=(actor,phase,cycle,protectedWords=[])=>{
      const state=actor.storage.snapshot(),sample={actor:actor.id,phase,cycle,...state,protectedWords,
        protectedKeys:Object.keys(state.entries).filter(key=>protectedWords.some(words=>state.entries[key].includes(words))),
        eligibleResolvedCount:null,eligibility:'unclassified raw baseline; owning U06/U07/U23/U41/U35 transition semantics decide eligibility, never prune to improve this count'};
      samples.push(sample);check(actor.id+' '+phase+' '+cycle+': exact total keys/bytes and protected words are observed',valid(sample));return sample;
    };
    try{
      for(const device of ['desktop','phone'])actors.push(await mountConversationShell({device,id:'local-'+device,reader}));
      for(const actor of actors)capture(actor,'boot',0);
      for(let cycle=1;cycle<=3;cycle++){
        if(cycle>1)reader.renew('host-stored',{generation:cycle});
        for(const actor of actors){
          // All view choices remain read-only; only the explicit Manager choice grants Send authority.
          const trace=H.SOURCES.map(source=>({type:'open',source}));trace.push({type:'open',source:'host-stored'},{type:'inventory'},{type:'chooseManager'});
          runs.push(await H.runTrace({trace,presenters:[actor],reader,clock:actor.clock}));
          const key=fixtures[0].events[1].star.key,note='Settled origin-count note '+cycle+' '+actor.id;
          await actor.dispatch({type:'noteOpen',key,text:note});await actor.dispatch({type:'noteSave'});
          await until(()=>reader.library.entries[key].note===note&&!actor.snapshot().noteEditor.open,'local-count note save');
          const submitted='Settled inert Send '+cycle+' '+actor.id,before=reader.requests.filter(r=>r.tab===actor.id&&r.path==='/api/claude/send').length;
          await actor.dispatch({type:'draft',text:submitted});await actor.dispatch({type:'send'});
          const posts=reader.requests.filter(r=>r.tab===actor.id&&r.path==='/api/claude/send');
          check(actor.id+' '+cycle+': ordinary Send made one exact inert POST',posts.length===before+1&&posts.at(-1).body.original===submitted&&posts.at(-1).status===200);
          const words='Protected unsent origin-count words '+cycle+' '+actor.id;await actor.dispatch({type:'draft',text:words});
          capture(actor,'settled-save-choice-generation-send',cycle,[words]);
        }
      }
      for(const actor of actors){
        const sample=samples.findLast(sample=>sample.actor===actor.id),badCount={...sample,keys:0},badWords={...sample,
          entries:Object.fromEntries(Object.entries(sample.entries).map(([key,value])=>[key,value.replaceAll(sample.protectedWords[0],'lost fixture words')]))};
        badWords.serializedBytes=H.bytes(Object.entries(badWords.entries));
        check(actor.id+': origin observer rejects counterfeit zero counts and missing protected words',!valid(badCount)&&!valid(badWords));
      }
      check('origin-count baseline reported no uncaught actual-page errors',errors.length===0,errors);
      return {samples,requests:reader.requests.map(r=>({id:r.id,tab:r.tab,path:r.path,method:r.method,status:r.status,body:r.body})),
        limitations:'Three settled cycles per shell over separate fixture stores; raw total keys/bytes, not zero-eligible-residue proof or a durability claim. Uncertain ACK/original schedules remain the separate fault probes.'};
    }finally{for(const actor of actors)actor.dispose();}
  }

  // @beacon[
  //   id=opc-pane-tests@measureConversationBaseline,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Records actual-shell timings with held source inventory and raw retention probes; native captures its zero-start page then real Show prepares its bridge, and phone Latest is observed through existing Following to the actual end, not just API return. No product latency threshold or future retention pass.,
  // ]
  async function measureConversationBaseline(manifest){
    const measurements=[],fixtureHashes=[],probes=[];
    const selectedCase=new URLSearchParams(location.search);
    window.conversationFixtureEvidence={measurements,fixtureHashes,probes,timings,availability,errors,phase:'fixture-generation'};
    const coverage=snapshot=>new Set([...snapshot.rows,...snapshot.boundaryRows,...snapshot.outline.flatMap(o=>o.rows)].map(r=>r.seq));
    const requestSummary=reader=>reader.requests.map(r=>({id:r.id,tab:r.tab,host:r.host,path:r.path,query:r.query,method:r.method,at:r.at,deliveredAt:r.deliveredAt,status:r.status,error:r.error,
      rule:r.rule,rows:r.reply?.events?.map(e=>({rowId:e.uuid,seq:e.seq,key:e.star?.key || null})),body:r.body}));
    for(const source of H.SOURCES)for(const scale of manifest.scales){
      if(selectedCase.has('source')&&selectedCase.get('source')!==source)continue;
      if(selectedCase.has('rows')&&Number(selectedCase.get('rows'))!==scale.rows)continue;
      const generationStart=performance.now(),fixture=H.makeScaleFixture({source,...scale}),
        libraryCount=scale.rows===531?3000:10000,library=await H.makeLibraryFixture({count:libraryCount,fixture}),
        reader=H.makeReader({fixtures:[fixture],library,origin:location.origin}),sample={source,rows:scale.rows,libraryCount,
          accountedBytes:fixture.accountedBytes,fixtureGenerationMs:performance.now()-generationStart,raw:[],observations:[]};
      measurements.push(sample);
      fixtureHashes.push({source,rows:scale.rows,sha256:await H.hashFixture(fixture),librarySha256:await H.hashFixture(library),accountedBytes:fixture.accountedBytes});
      const actors=[];
      try{
        for(const device of ['desktop','phone']){
          const id='baseline-'+device,started=performance.now();
          sample.phase=device+':mount';
          const inventoryPath=source==='opencode'?'/api/opencode/programs':'/api/claude/sessions',
            inventoryHost=source==='opencode'?device:null;
          reader.plan({id:'inventory-'+id,lane:'inventory',path:inventoryPath,host:inventoryHost,tab:id,hold:true});
          const actor=await mountConversationShell({device,id,reader});actors.push(actor);
          const boot=performance.now()-started,openStart=performance.now(),initial=await actor.dispatch({type:'open',source,captureFirstPage:source==='host-replay'});
          const first=initial || actor.snapshot();sample.raw.push({actor:id,metric:'first-useful-selected-screen',kind:'cold-page-and-model',bootMs:boot,openMs:performance.now()-openStart,totalMs:performance.now()-started,
            rows:first.rows.length,inventoryStillHeld:[...reader.pending.values()].some(p=>p.request.rule==='inventory-'+id),inventoryPath,inventoryHost,heap:performance.memory?.usedJSHeapSize ?? null});
          sample.observations.push({phase:'first-screen',actor:id,snapshot:first});
          check(source+' '+scale.rows+' '+device+': cold rows match the independent fixture oracle',H.observePresenter({id,snapshot:()=>first},
            {viewId:fixture.viewId,rowIds:fixture.oracles.cold[device],words:fixture.oracles.cold.words,paintedContains:fixture.oracles.cold.paintedContains,
              coverage:{lo:fixture.oracles.cold.lo,hi:fixture.oracles.cold.hi}}).passed);
          if(source==='opencode')check(source+' '+scale.rows+' '+device+': selected rows publish while actual OpenCode inventory is held',
            first.rows.length>0&&[...reader.pending.values()].some(p=>p.request.rule==='inventory-'+id&&p.request.path===inventoryPath&&p.request.host===inventoryHost));
          if([...reader.pending.values()].some(p=>p.request.rule==='inventory-'+id))reader.release('inventory-'+id);
          sample.phase=device+':outline';const outlineStart=performance.now();await actor.dispatch({type:'rounds'});
          await until(()=>coverage(actor.snapshot()).size===fixture.events.length,'observed full outline plus resident coverage');
          const complete=actor.snapshot();sample.raw.push({actor:id,metric:'complete-outline-plus-resident',ms:performance.now()-outlineStart,observedPositions:coverage(complete).size,
            outline:complete.outline.map(({rows,...state})=>({...state,observedRows:rows.length}))});
          sample.observations.push({phase:'outline',actor:id,snapshot:complete});
          if(source==='host-replay'){
            // The native reader opens chronologically, unlike the other readers' tail defaults.
            // Use the presenter's real Show to establish a far unloaded target, never fabricated state/rows.
            const target=fixture.events.findLast(event=>event.kind==='assistant'&&event.text),start=performance.now();
            sample.phase=device+':bridge-preparation';await actor.dispatch({type:'show',rowId:target.uuid});
            const prepared=actor.snapshot();
            sample.raw.push({actor:id,metric:'unloaded-bridge-preparation',ms:performance.now()-start,targetRowId:target.uuid,targetSeq:target.seq,
              targetObserved:prepared.rows.some(row=>row.rowId===target.uuid),coverage:prepared.coverage});
            sample.observations.push({phase:'bridge-preparation',actor:id,snapshot:prepared});
          }
          if(source==='host-stored'){
            reader.plan({id:'authority-'+id,lane:'validation',path:'/api/claude/target',tab:id,hold:true});
            if(device==='desktop'){
              await actor.dispatch({type:'validate'});
              await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='authority-'+id),'baseline authority held');
              sample.observations.push({phase:'authority-held',actor:id,snapshot:actor.snapshot()});reader.release('authority-'+id);
            }
          }
          sample.phase=device+':Starred';const starsStart=performance.now();await actor.dispatch({type:'stars'});
          await until(()=>actor.snapshot().stars.items===libraryCount,'actual whole Starred list');
          sample.raw.push({actor:id,metric:'first-usable-starred',ms:performance.now()-starsStart,items:actor.snapshot().stars.items});
          const key=fixture.events[1].star.key,note='A measured exact note edit '+source+' '+scale.rows+' '+device;
          sample.phase=device+':note-open';const noteStart=performance.now();await actor.dispatch({type:'noteOpen',key,text:note});
          sample.raw.push({actor:id,metric:'note-edit-window',ms:performance.now()-noteStart,focus:actor.snapshot().focus});
          sample.phase=device+':note-save';const saveStart=performance.now();await actor.dispatch({type:'noteSave'});
          await until(()=>reader.library.entries[key].note===note&&!actor.snapshot().noteEditor.open,'actual note save and close');
          sample.raw.push({actor:id,metric:'note-save-and-repaint',ms:performance.now()-saveStart,exactWords:actor.snapshot().notes[key]===note,
            localKeys:actor.storage.snapshot().keys,localSerializedBytes:actor.storage.snapshot().serializedBytes});
          sample.phase=device+':Show';const before=actor.snapshot(),showStart=performance.now();await actor.dispatch({type:'showItem',key});const after=actor.snapshot();
          sample.raw.push({actor:id,metric:'show-by-permanent-key',ms:performance.now()-showStart,found:after.rows.some(r=>r.itemKey===key&&r.flash)});
          const lost=before.rows.filter(r=>!after.rows.some(n=>n.rowId===r.rowId)).map(r=>r.rowId);
          probes.push({id:'MN2-'+source+'-'+device+'-'+scale.rows,metric:'far-Show-retains-prior-load',distance:Math.max(0,before.coverage.lo-1),met:lost.length===0,
            lostRows:lost,priorRows:before.rows.map(r=>r.rowId),afterRows:after.rows.map(r=>r.rowId),productionFixApplied:false});
          sample.observations.push({phase:'far-Show',actor:id,before,after});
          actor.w.opcItemStars.closeList();
          for(let repeat=0;repeat<2;repeat++){
            const start=performance.now();await actor.dispatch({type:'open',source});sample.raw.push({actor:id,metric:'selected-screen-reopen',kind:'warm-reopen',repeat,ms:performance.now()-start});
          }
          // First/Latest remain probes: a successful action does not establish the later retention contract.
          sample.phase=device+':First';const firstBefore=actor.snapshot(),firstStart=performance.now();await actor.dispatch({type:'first'});const firstAfter=actor.snapshot();
          probes.push({id:'MN2-First-'+source+'-'+device+'-'+scale.rows,met:firstBefore.rows.every(r=>firstAfter.rows.some(n=>n.rowId===r.rowId)),
            ms:performance.now()-firstStart,before:firstBefore.rows.map(r=>r.rowId),after:firstAfter.rows.map(r=>r.rowId),coverage:firstAfter.coverage});
          sample.phase=device+':Latest';const latestStart=performance.now();await actor.dispatch({type:'latest'});
          const apiReturnMs=performance.now()-latestStart,atApiReturn=actor.snapshot();
          if(source==='host-replay'&&device==='phone'){
            sample.phase=device+':Latest-following-to-end';sample.latestProgress={expectedEnd:fixture.events.length-1,apiReturnMs,apiReturnCoverage:atApiReturn.coverage};
            // Observation only: leave the shipped Following/paging cadence untouched. The ordinary
            // API returns before this chronological reader reaches the end; it is not an end-time.
            await until(()=>(actor.api.state.viewing?.chat || actor.api.state.chat)?.hi===fixture.events.length-1,'native phone Latest actual end',6000);
            await actor.settle();
          }
          const latest=actor.snapshot();
          if(source==='host-replay'&&device==='phone'){
            sample.raw.push({actor:id,metric:'latest-through-actual-end',ms:performance.now()-latestStart,apiReturnMs,apiReturnCoverage:atApiReturn.coverage,
              actualEnd:latest.coverage.hi,expectedEnd:fixture.events.length-1});
            check(source+' '+scale.rows+' phone: Latest timing observes the actual source end, not an API-return sample',latest.coverage.hi===fixture.events.length-1);
            sample.observations.push({phase:'Latest-actual-end',actor:id,before:firstAfter,atApiReturn,after:latest});
          }
          probes.push({id:'MN2-Latest-'+source+'-'+device+'-'+scale.rows,met:firstAfter.rows.every(r=>latest.rows.some(n=>n.rowId===r.rowId)),
            ms:performance.now()-latestStart,apiReturnMs,actualEndObserved:latest.coverage.hi===fixture.events.length-1,
            before:firstAfter.rows.map(r=>r.rowId),after:latest.rows.map(r=>r.rowId),coverage:latest.coverage});
          check(source+' '+scale.rows+' '+device+': baseline observations use real rows and exact note words, not a latency threshold',
            first.rows.length>0&&coverage(complete).size===scale.rows&&reader.library.entries[key].note===note);
          actor.dispose();
        }
        sample.requests=requestSummary(reader);sample.storage=actors.map(a=>({actor:a.id,...a.storage.snapshot()}));sample.phase='collected';
      }finally{sample.requests=requestSummary(reader);for(const actor of actors)actor.dispose();}
    }
    availability.push({measurement:'MN1',status:'partial',performed:'Actual desktop and phone-style Chrome, all four sources at 531/965/1290 rows with 3k/10k Library entries; raw cold-page/model and warm-reopen UI timings, outline, Starred, note and Show.',
      unperformed:'Native producer cold index/IO, real iPhone/WebKit and retirement eligibility proof. Raw repeated settled edit/choice/generation/Send key and byte counts are collected separately by conversation-local-state. Fixture IO is memory-only; asset cache is warm after first case. No real-device or end-to-end seconds assurance.'},
      {measurement:'MN3',status:'unperformed',why:'No real iPhone or representative WebKit attached; an hour of synthetic Following and phone memory/scroll cannot be inferred from Chrome.',collector:'Conductor / isolated WebKit or Dan session'},
      {measurement:'MN4',status:'unperformed',why:'Canonical future head and real iPhone normal/glare/keyboard/still-scroll geometry have not been measured; current Chrome markup cannot certify it.',collector:'Conductor with Dan before U25/U30'},
      {measurement:'MN10',status:'unperformed',why:'No iPhone/Wispr native input source attached; synthetic input cannot establish loss/queue/misplacement.',collector:'Dan / Conductor isolated-device session'});
    return {measurements,probes,fixtureHashes};
  }

  try{
    check('fixture origin is ephemeral loopback, never production',/^http:\/\/(?:127\.0\.0\.1|localhost):\d+$/.test(location.origin)&&!['9911','9899'].includes(location.port));
    const manifest=await(await fetch('fixtures/conversation/manifest.json')).json(),traceFile=await(await fetch('fixtures/conversation/traces.json')).json();
    if(scenario==='baseline'){
      const baseline=await measureConversationBaseline(manifest);
      window.conversationFixtureEvidence={...baseline,timings,availability,errors,environment:{userAgent:navigator.userAgent,origin:location.origin,
        engine:'headless desktop Chrome',phoneEvidence:'phone-style Chrome only, not iPhone/WebKit',transport:'in-memory fixture Library and protocol slices',acceptanceThreshold:null}};
    }else if(scenario==='local-state'){
      const localState=await measureOriginLocalBaseline();
      window.conversationFixtureEvidence={localState,runs,timings,availability,errors,environment:{userAgent:navigator.userAgent,origin:location.origin,
        engine:'headless desktop Chrome',transport:'in-memory fixture Library; separate desktop/phone origin-store adapters',acceptanceThreshold:null}};
    }else if(scenario==='faults'){
      const fixtures=H.SOURCES.map(source=>H.makeScaleFixture({source,rows:120})),library=await H.makeLibraryFixture({count:8,fixture:fixtures[0]}),
        reader=H.makeReader({fixtures,library,origin:location.origin}),settings={refine_provider:'openrouter',refine_openrouter_api_key:'inert',refine_openrouter_model:'anthropic/claude-opus-5.5'},
        shared=H.makeStorage(settings);
      window.conversationFixtureEvidence={runs,observations,timings,availability,errors,requests:reader.requests,phase:'faults:mount'};
      for(const tab of ['tab-A','tab-B','phone-A'])reader.plan({id:'inventory-'+tab,lane:'inventory',tab,path:'/api/claude/sessions',hold:true});
      const desktop=await mountConversationShell({device:'desktop',id:'tab-A',reader,storage:shared}),
        other=await mountConversationShell({device:'desktop',id:'tab-B',reader,storage:shared}),
        phone=await mountConversationShell({device:'phone',id:'phone-A',reader,storage:H.makeStorage(settings)});
      const actors=[desktop,other,phone],drive=async trace=>{const result=await H.runTrace({trace,presenters:actors,reader,clock:desktop.clock});runs.push(result);observations.push(...result.observations);return result;};
      window.conversationFixtureEvidence.phase='faults:held-reads';
      await drive([{type:'open',source:'host-stored'}]);
      check('actual selected rows can be observed while both tab and phone inventories are held',actors.every(a=>a.snapshot().rows.length)&&
        ['tab-A','tab-B','phone-A'].every(tab=>[...reader.pending.values()].some(p=>p.request.rule==='inventory-'+tab)));
      for(const tab of ['tab-A','tab-B','phone-A'])reader.release('inventory-'+tab);
      await drive([{type:'draft',text:'Words before held read'}]);
      const before=new Map(actors.map(actor=>[actor.id,actor.snapshot()]));
      for(const actor of actors)reader.plan({id:'held-'+actor.id,lane:'read',tab:actor.id,hold:true});
      const held=drive([{type:'read',await:false,id:'held-reads'},{type:'draft',text:'New words while read is held'},{type:'join',id:'held-reads'}]);
      await until(()=>actors.every(actor=>[...reader.pending.values()].some(p=>p.request.rule==='held-'+actor.id)),'all actual reads held');
      reader.release('held-phone-A');reader.release('held-tab-B');reader.release('held-tab-A');await held;
      await until(()=>actors.every(a=>!a.api.state.loading&&!a.api.state.viewing?.chat.busy),'held actual reads delivered');
      check('held/reordered reads interleave real draft input on two tabs and two device hosts',actors.every(a=>a.snapshot().draftText==='New words while read is held')&&
        actors.every(a=>H.observePresenter(a,{viewId:before.get(a.id).viewId,rowIds:before.get(a.id).rows.map(r=>r.rowId)}).passed));
      for(const actor of actors)reader.plan({lane:'read',tab:actor.id,error:'Scheduled page failure'});
      await drive([{type:'read'}]);
      const errorObservations=actors.map(a=>H.observePresenter(a,{containsRows:before.get(a.id).rows.map(r=>r.rowId)}));observations.push(...errorObservations);
      check('scheduled HTTP failures retain the actual last-good row identities',errorObservations.every(o=>o.passed));
      check('fixture receipts record nonempty errors rather than a successful empty page',reader.requests.filter(r=>r.reply?.error==='Scheduled page failure').length===3&&
        reader.requests.filter(r=>r.reply?.error==='Scheduled page failure').every(r=>r.status===503&&r.reply.events===undefined));
      for(const actor of actors)reader.plan({id:'short-'+actor.id,lane:'read',tab:actor.id,short:7,partial:true});
      await drive([{type:'first'}]);
      observations.push({matrix:'short-partial-pages',snapshots:actors.map(a=>a.snapshot())});
      check('actual presenters consumed scheduled byte-short/partial page envelopes',actors.every(a=>reader.requests.some(r=>r.rule==='short-'+a.id&&r.reply.events.length===7&&r.reply.status==='indexing')));
      await drive([{type:'open',source:'host-stored'}]);
      // U11 Leg 2 · two actual phone tabs on one fixture host, and a pane reset during the pin read.
      // The transport above now carries the real /api/claude/context and the pinned events targetInfo wire,
      // so these run the shipped phoneRefine/phoneRefineAndSend end to end with an inert provider.
      window.conversationFixtureEvidence.phase='faults:u11-two-tabs';
      const phoneB=await mountConversationShell({device:'phone',id:'phone-B',reader,storage:phone.storage});
      const pinReads=tab=>reader.requests.filter(r=>r.tab===tab&&r.method==='GET'&&r.path==='/api/claude/events'&&r.query.targetRef&&r.query.leafRef);
      const sendsOf=tab=>reader.requests.filter(r=>r.tab===tab&&r.method==='POST'&&r.path==='/api/claude/send');
      const activeDraft=actor=>actor.api.drafts().get(actor.api.drafts().activeId());
      await phoneB.dispatch({type:'open',source:'host-stored'});
      await phone.dispatch({type:'chooseManager'});
      await phoneB.dispatch({type:'chooseManager'});
      const managerRef=()=>reader.datasets.get('host-stored').descriptor.targetRef;
      await until(()=>phone.api.state.target?.targetRef===managerRef()&&phoneB.api.state.target?.targetRef===managerRef(),'both phone tabs bound to the host Manager');
      // (i) Tab B appends to the same Manager while tab A's Refine is held at the provider.
      await phone.dispatch({type:'draft',text:'Tab A raw words while B works'});
      reader.plan({id:'u11-provider-i',path:'/__fixture__/refine',tab:phone.id,hold:true});
      const rasA=phone.api.refineSend('refine');
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-provider-i'),'(i) tab A provider held');
      // Dan's real timing: the phone's own list refresh rebinds the target underneath the held Refine.
      const targetBeforeRefresh=phone.api.state.target;
      await phone.dispatch({type:'inventory'});
      await until(()=>phone.api.state.target&&phone.api.state.target!==targetBeforeRefresh,'(i) list refresh rebound the target');
      check('(i) a phoneLoadManagers refresh rebinds a fresh row with the same execution, generation and targetRef',
        phone.api.state.target.executionId===targetBeforeRefresh.executionId&&
        phone.api.state.target.generation===targetBeforeRefresh.generation&&
        phone.api.state.target.targetRef===targetBeforeRefresh.targetRef);
      await phoneB.dispatch({type:'draft',text:'Tab B speaks while A refines'});
      await phoneB.dispatch({type:'send'});
      const bSendsAfterAppend=sendsOf(phoneB.id).length;
      reader.change('host-stored',{insert:[{at:reader.datasets.get('host-stored').events.length,
        event:{...fixtures[0].events[0],uuid:'appended_by_tab_b',recordRef:'appended_by_tab_b'}}]});
      reader.release('u11-provider-i');
      await rasA;
      await until(()=>sendsOf(phone.id).length===1,'(i) tab A RA&S sent once');
      check('(i) another tab appending to the same Manager: A applies and its RA&S sends exactly once ['+
        JSON.stringify(sendsOf(phone.id)[0].body.original)+']',
        bSendsAfterAppend===1&&sendsOf(phone.id).length===1&&
        sendsOf(phone.id)[0].body.original==='Refined fixture note — complete inert response.'&&
        pinReads(phone.id).every(r=>r.status===200));
      // (ii) Tab B's Send reconnects the Manager to a new generation while tab A's Refine is held.
      await phone.dispatch({type:'draft',text:'Tab A words over a reconnect'});
      reader.plan({id:'u11-provider-ii',path:'/__fixture__/refine',tab:phone.id,hold:true});
      const rasA2=phone.api.refineSend('refine');
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-provider-ii'),'(ii) tab A provider held');
      await phoneB.dispatch({type:'draft',text:'Tab B reconnect words'});
      await phoneB.dispatch({type:'send'});
      reader.renew('host-stored',{generation:2});
      reader.release('u11-provider-ii');
      await rasA2;await sleep(200);
      const parkedOverReconnect=activeDraft(phone);
      check('(ii) another tab reconnecting the generation: A not applied, RA&S sends nothing, words and original kept',
        sendsOf(phone.id).length===1&&phone.snapshot().draftText==='Tab A words over a reconnect'&&
        parkedOverReconnect.text==='Tab A words over a reconnect'&&
        parkedOverReconnect.alt?.text==='Refined fixture note — complete inert response.'&&
        pinReads(phone.id).at(-1).status===409);
      // (iii) Each tab keeps its own selection and draft through the other's Refine.
      await phone.dispatch({type:'inventory'});
      await until(()=>phone.api.state.target?.generation===2,'(iii) A rebound to the current generation');
      await phone.dispatch({type:'draft',text:'A refining while B untouched'});
      reader.plan({id:'u11-provider-iii',path:'/__fixture__/refine',tab:phone.id,hold:true});
      const refineA3=phone.api.refine();
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-provider-iii'),'(iii) A provider held');
      const bBefore={selected:phoneB.api.state.selected,active:phoneB.api.drafts().activeId(),
        text:activeDraft(phoneB)?.text ?? null,box:phoneB.snapshot().draftText,sends:sendsOf(phoneB.id).length};
      reader.release('u11-provider-iii');
      const appliedThree=await refineA3;
      const bAfter={selected:phoneB.api.state.selected,active:phoneB.api.drafts().activeId(),
        text:activeDraft(phoneB)?.text ?? null,box:phoneB.snapshot().draftText,sends:sendsOf(phoneB.id).length};
      check('(iii) through the other tab’s Refine a tab keeps its own selection, active draft and box ['+
        JSON.stringify([appliedThree,bBefore,bAfter])+']',
        appliedThree==='applied'&&JSON.stringify(bBefore)===JSON.stringify(bAfter));
      // Pane reset during the pin read: hold checkpoint 2, restart the fixture host, answer the way the
      // restarted server answers an old handle (the real 409 body), then rebind through the list and Refine fresh.
      window.conversationFixtureEvidence.phase='faults:u11-pane-reset';
      await phone.dispatch({type:'draft',text:'Words across a pane restart'});
      reader.plan({id:'u11-provider-iv',path:'/__fixture__/refine',tab:phone.id,hold:true});
      const rasA4=phone.api.refineSend('refine');
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-provider-iv'),'(reset) A provider held');
      reader.plan({id:'u11-pin-iv',path:'/api/claude/events',tab:phone.id,match:r=>!!r.query.targetRef&&!!r.query.leafRef,hold:true});
      reader.release('u11-provider-iv');
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-pin-iv'),'(reset) checkpoint-2 pin read held');
      reader.restart('host-stored');
      reader.release('u11-pin-iv',{reply:{schemaVersion:1,status:'stale',error:'host handle expired; reselect'},status:409});
      await rasA4;await sleep(200);
      const parkedOverReset=activeDraft(phone);
      check('pane reset during the pin read: not applied, nothing sent, words kept, honest stopped mark ['+
        JSON.stringify(parkedOverReset?.mark)+' · '+JSON.stringify(parkedOverReset?.note)+']',
        sendsOf(phone.id).length===1&&phone.snapshot().draftText==='Words across a pane restart'&&
        parkedOverReset.text==='Words across a pane restart'&&
        parkedOverReset.alt?.text==='Refined fixture note — complete inert response.'&&
        parkedOverReset.mark==='failed'&&/Manager or its frozen context changed/.test(parkedOverReset.note)&&
        !/after an edit/.test(parkedOverReset.note)&&pinReads(phone.id).at(-1).status===409);
      await phone.dispatch({type:'inventory'});
      await until(()=>phone.api.state.target?.targetRef===managerRef(),'(reset) phone rebound to the reissued handle');
      const rasFresh=phone.api.refineSend('refine');
      await rasFresh;
      await until(()=>sendsOf(phone.id).length===2,'(reset) fresh RA&S sent');
      check('after the rebind a fresh Refine applies and sends normally, with no extra step ['+
        JSON.stringify(sendsOf(phone.id).at(-1).body.original)+']',
        sendsOf(phone.id).length===2&&sendsOf(phone.id).at(-1).body.original==='Refined fixture note — complete inert response.');
      observations.push({matrix:'u11-two-tabs-pane-reset',after:{A:phone.snapshot(),B:phoneB.snapshot()},
        pinReads:pinReads(phone.id).map(r=>({status:r.status,rule:r.rule})),sends:sendsOf(phone.id).map(r=>r.body.original)});
      phoneB.dispose();
      await drive([{type:'open',source:'host-stored'}]);
      reader.plan({id:'authority-A',lane:'validation',tab:desktop.id,path:'/api/claude/target',hold:true});
      await desktop.dispatch({type:'validate'});
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='authority-A'),'actual parent target validation held');
      await desktop.dispatch({type:'draft',text:'Words while authority validates'});
      observations.push({matrix:'held-validation',snapshot:desktop.snapshot()});reader.release('authority-A');
      await until(()=>desktop.editor.w.eval('state.claudeTarget?.executionId')===fixtures[0].descriptor.executionId,'held validation applied to actual parent');
      await desktop.dispatch({type:'draft',text:'A exact submitted Send words'});
      const draftId=desktop.editor.w.eval('drafts.activeId()');
      await until(()=>other.snapshot().draftRecords.some(record=>record.id===draftId),'other actual tab sees the same draft');
      await other.dispatch({type:'switchDraft',id:draftId});
      reader.plan({id:'send-A',lane:'ack',path:'/api/claude/send',tab:desktop.id,hold:true});
      const sending=desktop.dispatch({type:'send'});
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='send-A'),'real journalled Send POST with ACK held');
      shared.holdEvents('desktop-editor:'+desktop.id);
      await other.dispatch({type:'draft',text:'B newer exact draft before A ACK'});
      const draftBeforeAck={A:desktop.snapshot(),B:other.snapshot()};
      reader.release('send-A');await sending;
      const draftAfterAck={A:desktop.snapshot(),B:other.snapshot()};shared.releaseEvents('desktop-editor:'+desktop.id);await sleep(10);
      observations.push({probe:'MN5-exact-Send-ACK-vs-newer-tab-draft',before:draftBeforeAck,after:draftAfterAck,afterStorageEvents:{A:desktop.snapshot(),B:other.snapshot()},
        future_no_loss:JSON.stringify(shared.snapshot().entries).includes('B newer exact draft before A ACK')?'met':'KNOWN-FAILING'});
      check('exact Send evidence is exercised through one real journalled POST, never a re-POST',
        // The phone tabs' own journalled Sends (U11's two-tab cases) are separate actors; this counts tab A.
        reader.requests.filter(r=>r.tab===desktop.id&&r.path==='/api/claude/send'&&r.method==='POST').length===1&&
        reader.requests.find(r=>r.rule==='send-A').body.original==='A exact submitted Send words');
      for(const [offset,action]of [[2,'noteCancel'],[3,'noteSave']]){
        const draftKey=Object.keys(library.entries)[offset],words='Same-note B unsent exact words before A '+action;
        await desktop.dispatch({type:'noteOpen',key:draftKey,text:'A same-note words before '+action});
        await other.dispatch({type:'noteOpen',key:draftKey,text:words});
        const before={A:desktop.snapshot(),B:other.snapshot()};await desktop.dispatch({type:action});
        observations.push({probe:'MN5-owned-note-draft-'+action,before,after:{A:desktop.snapshot(),B:other.snapshot()},
          future_no_loss:JSON.stringify(shared.snapshot().entries).includes(words)?'met':'KNOWN-FAILING'});
        await other.dispatch({type:'noteCancel'});
      }
      const key=Object.keys(library.entries)[1];
      window.conversationFixtureEvidence.phase='faults:notes-marks';
      await until(()=>actors.every(a=>a.w.opcItemStars.available),'actual item-store clients');
      reader.plan({id:'note-A',lane:'ack',tab:desktop.id,path:'/api/item-stars',hold:true});
      const writeA=desktop.dispatch({type:'note',key,text:'A exact overlapping saved note'});
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='note-A'),'note A committed, ACK held');
      await other.dispatch({type:'note',key,text:'B exact overlapping saved note'});
      reader.release('note-A');await writeA;
      observations.push({probe:'MN5-overlap',server:reader.library.entries[key].note,desktop:desktop.snapshot(),other:other.snapshot()});
      check('two actual note setters overlap before ACK and captured commands remain observable',reader.mutations.filter(m=>m.body?.key===key).length===2&&reader.library.entries[key].note==='B exact overlapping saved note');
      reader.plan({id:'lost-note',lane:'ack',tab:phone.id,path:'/api/item-stars',hold:true});
      const lost=phone.dispatch({type:'note',key,text:'Phone words, ACK lost'}).then(()=>false,()=>true);
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='lost-note'),'phone note committed, ACK held');
      reader.release('lost-note',{fail:'fixture ACK lost'});check('lost ACK rejects a real setter completion while isolated Library keeps committed words',await lost&&reader.library.entries[key].note==='Phone words, ACK lost');
      const readKey=fixtures[0].events[1].star.key;
      reader.plan({id:'mark-A',lane:'ack',tab:desktop.id,path:'/api/marks/round-reads',hold:true});
      const mark=desktop.dispatch({type:'mark',key:readKey,read:true});
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='mark-A'),'mark A committed, ACK held');
      await phone.dispatch({type:'mark',key:readKey,read:false});reader.release('mark-A');await mark;
      await drive([{type:'markRefresh'}]);observations.push({probe:'MN5-marks-reply-race',snapshots:actors.map(a=>a.snapshot()),mutations:HClone(reader.mutations)});
      check('two actor mark publication/reply interleaving is recorded, not sequential two-path execution',reader.mutations.filter(m=>m.kind==='round-reads').length===2);
      reader.plan({id:'old-marks-refresh',path:'/api/marks/round-reads',tab:desktop.id,hold:true});
      const oldRefresh=desktop.dispatch({type:'markRefresh'});
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='old-marks-refresh'),'older actual marks refresh held');
      await other.dispatch({type:'mark',key:readKey,read:true});await desktop.dispatch({type:'markRefresh'});
      const freshMarks=desktop.snapshot();reader.release('old-marks-refresh');await oldRefresh;
      observations.push({probe:'MN5-marks-refresh-reorder',newerReply:freshMarks,olderArrivesLast:desktop.snapshot(),
        future_latest_read:desktop.w.opcMarks.kind('round-reads').explicit(readKey)?.read===true});
      await desktop.dispatch({type:'noteOpen',key,text:'A note waiting for background Refine'});
      reader.plan({id:'background-refine',path:'/__fixture__/refine',tab:desktop.id,hold:true});
      await desktop.dispatch({type:'noteRAS'});
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='background-refine'),'inert background Refine request');
      await phone.dispatch({type:'draft',text:'Dictated while a different note refines'});
      reader.release('background-refine');
      await until(()=>reader.library.entries[key].note==='Refined fixture note — complete inert response.','background actual note save');
      observations.push({matrix:'inert-background-ras',snapshots:actors.map(a=>a.snapshot())});
      check('background RA&S uses the actual note editor and ordinary setter with no live provider transport',
        reader.requests.some(r=>r.path==='/__fixture__/refine')&&phone.snapshot().draftText==='Dictated while a different note refines');
      await phone.dispatch({type:'quota'});await phone.dispatch({type:'draft',text:'Exact visible words despite quota'});
      observations.push({matrix:'quota-failing-storage',snapshot:phone.snapshot()});
      check('quota failure leaves actual visible draft words intact',phone.snapshot().draftText==='Exact visible words despite quota');await phone.dispatch({type:'storageRecover'});
      const small=await mountConversationShell({device:'desktop',id:'small-bound',reader,limits:{maxResidentRows:12,maxWindowBytes:16*1024*1024}});
      await small.dispatch({type:'open',source:'host-stored'});check('injected desktop resident bound reaches actual trim without source rewriting',small.snapshot().rows.length===12);small.dispose();
      const smallPhone=await mountConversationShell({device:'phone',id:'small-phone-bound',reader,limits:{tailProse:6,pageRows:10}});
      await smallPhone.dispatch({type:'open',source:'host-stored'});
      check('injected phone bound reaches its actual existing tail rule without a source patch',smallPhone.snapshot().rows.filter(r=>r.sourceText?.trim()).length===6);smallPhone.dispose();
      const old=actors.map(a=>a.snapshot());
      window.conversationFixtureEvidence.phase='faults:renewal';
      reader.renew('host-stored',{generation:2});reader.change('host-stored',{remove:[fixtures[0].events[21].uuid],
        insert:[{at:1,event:{...fixtures[0].events[0],uuid:'inserted_during_renewal',recordRef:'inserted_during_renewal'}}],
        finalize:[{uuid:fixtures[0].events[22].uuid,text:'Finalized during renewal',partial:false}]});
      await drive([{type:'read'}]);await sleep(50);
      observations.push({probe:'MN7-renewal-insert-delete-finalize',before:old,after:actors.map(a=>a.snapshot())});
      check('fixture renewal changes epoch/generation and native data without restarting a live service',reader.datasets.get('host-stored').descriptor.generation===2&&reader.datasets.get('host-stored').events.some(e=>e.uuid==='inserted_during_renewal'));
      await drive([{type:'paneReset'},{type:'observe'}]);
      check('pane reset remounts actual pages over the same isolated Library and recoverable storage',actors.every(a=>a.snapshot().rows.length&&a.snapshot().viewId===fixtures[0].viewId));
      reader.datasets.set('host-replay',H.makeScaleFixture({source:'host-replay',rows:531}));
      window.conversationFixtureEvidence.phase='faults:native-outline';
      for(const actor of actors)reader.plan({id:'outline-fail-'+actor.id,lane:'read',tab:actor.id,source:'host-replay',lean:true,
        match:r=>r.query.fromSeq==='100',error:'fixture outline failed after real progress'});
      await drive([{type:'open',source:'host-replay'}]);
      // A chronological phone open already knows its prefix: real Show must create the unloaded
      // prefix before this outline-failure schedule can exercise that read on all three hosts.
      const outlineTarget=reader.datasets.get('host-replay').events.findLast(event=>event.kind==='assistant'&&event.text);
      await drive([{type:'show',rowId:outlineTarget.uuid},{type:'rounds'}]);
      await until(()=>actors.every(a=>a.snapshot().outline.some(o=>o.failed)),'actual outline failures after progress');
      const failedOutlines=actors.map(a=>a.snapshot());
      await drive([{type:'rounds',reopen:true}]);
      await until(()=>actors.every(a=>a.snapshot().outline.some(o=>o.end>=a.snapshot().coverage.lo&&!o.reading)),'actual outline retry progress');
      observations.push({probe:'MN9-outline-fail-retry',before:failedOutlines,after:actors.map(a=>a.snapshot()),
        future_failure_cleared:actors.every(a=>a.snapshot().outline.every(o=>!o.failed))});
      check('actual row builders and outline retry retain source progress after the scheduled failure',actors.every(a=>reader.requests.some(r=>r.rule==='outline-fail-'+a.id&&r.status===503)));
      reader.datasets.set('opencode',H.makeScaleFixture({source:'opencode',rows:531}));
      window.conversationFixtureEvidence.phase='faults:lean400';
      for(const actor of actors)reader.plan({id:'lean400-'+actor.id,lane:'read',tab:actor.id,source:'opencode',lean:true,error:'fixture lean unsupported',status:400});
      await drive([{type:'open',source:'opencode'},{type:'rounds'}]);
      await until(()=>actors.every(a=>a.snapshot().outline.some(o=>o.unsupported)),'actual lean-400 observation');
      observations.push({probe:'MN9-lean400',snapshots:actors.map(a=>a.snapshot()),future_full_outline:false});
      check('lean-400 remains explicit actual-builder baseline evidence, not a counterfeit complete outline',actors.every(a=>reader.requests.some(r=>r.rule==='lean400-'+a.id&&r.status===400)));
      for(const actor of actors)actor.dispose();
      availability.push({measurement:'MN5',status:'partial',why:'Actual browser setter/editor/storage interleavings over an in-memory fixture Library; not proof of production file-lock publication or durable kept-version semantics.'});
      window.conversationFixtureEvidence={runs,observations,timings,availability,errors,environment:{userAgent:navigator.userAgent,origin:location.origin,deviceEvidence:'headless desktop Chrome only'}};
    }else{
    const fixtures=H.SOURCES.map(source=>H.makeScaleFixture({source,rows:120})),reader=H.makeReader({fixtures,origin:location.origin});
    const desktop=await mountConversationShell({device:'desktop',id:'desktop-A',reader});
    const phone=await mountConversationShell({device:'phone',id:'phone-A',reader,programs:true});
    check('actual desktop sessions frame has its actual same-origin editor as direct parent',desktop.w.frameElement.id==='claude-sessions-frame'&&desktop.w.parent===desktop.editor.w&&desktop.w.origin===desktop.editor.w.origin);
    check('actual phone Programs frame uses the shared actual sidebar',!!phone.d.getElementById('m-programs-frame')?.contentWindow.opcSidebar);
    for(const source of H.SOURCES){
      const trace=traceFile.common.map(action=>({...action,source}));
      const fixture=reader.datasets.get(source);
      trace.splice(1,0,{type:'observe',expect:Object.fromEntries([desktop,phone].map(actor=>[actor.id,
        {viewId:fixture.viewId,rowIds:fixture.oracles.cold[actor.device],words:fixture.oracles.cold.words,paintedContains:fixture.oracles.cold.paintedContains,
          coverage:{lo:fixture.oracles.cold.lo,hi:fixture.oracles.cold.hi}}]))});
      trace.push({type:'observe',expect:{all:{viewId:reader.datasets.get(source).viewId,draftText:'Unsent fixture words — not a Send.'}}});
      const result=await H.runTrace({trace,presenters:[desktop,phone],reader,clock:desktop.clock});
      runs.push({source,...result});observations.push(...result.observations);
      check(source+': the same trace drives both actual presenters and records rows/coverage/words',result.passed&&result.observations.every(o=>o.snapshot.rows.length&&o.snapshot.rows.every(r=>r.connected)));
      check(source+': each action was dispatched identically to desktop and phone',
        JSON.stringify(result.dispatches.filter(x=>x.actor===desktop.id).map(x=>x.action.type))===JSON.stringify(result.dispatches.filter(x=>x.actor===phone.id).map(x=>x.action.type)));
    }
    await Promise.all([desktop,phone].map(actor=>actor.dispatch({type:'open',source:'history'})));
    for(const actor of [desktop,phone]){
      const fixture=reader.datasets.get('history'),oracle={viewId:fixture.viewId,rowIds:fixture.oracles.cold[actor.device]};
      check(actor.id+': observer accepts the actual mounted rows before corruption',H.observePresenter(actor,oracle).passed);
      for(const [name,corrupt]of [
        ['dropped-row',s=>({...s,rows:s.rows.slice(1)})],
        ['changed-conversation',s=>({...s,viewId:'counterfeit:other-conversation'})],
        ['false-empty-on-error',s=>({...s,rows:[],status:'empty',error:'held read failed'})]
      ])check(actor.id+': observer rejects a '+name+' corruption of real presenter output',!H.observePresenter({id:actor.id,snapshot:()=>corrupt(actor.snapshot())},oracle).passed);
    }
    check('read-only traces made no Send/provider or marks writes',reader.mutations.length===0&&reader.requests.every(r=>r.method==='GET'));
    check('actual modules reported no uncaught errors',errors.length===0,errors);
    availability.push({measurement:'MN1',status:'unperformed',scope:'real-scale actual-presenter timing distributions',why:'Scale data and shared actual-shell path established; extended measurements are not this initial smoke trace.'},
      {measurement:'MN3',status:'unperformed',why:'No real iPhone or representative WebKit attached; Chrome is not relabelled phone memory proof.',collector:'Conductor / isolated device session'},
      {measurement:'MN4',status:'unperformed',why:'Real iPhone 375/390 normal/glare, keyboard and still-scroll need isolated-device collection.',collector:'Dan / Conductor'},
      {measurement:'MN10',status:'unperformed',why:'Wispr native input and iOS read-only note behavior cannot be established by synthetic Chrome events.',collector:'Dan / Conductor'});
    const fixtureHashes=[];
    for(const source of H.SOURCES)for(const scale of manifest.scales){const fixture=H.makeScaleFixture({source,...scale});fixtureHashes.push({source,rows:scale.rows,accountedBytes:fixture.accountedBytes,sha256:await H.hashFixture(fixture)});}
    window.conversationFixtureEvidence={runs,observations,timings,availability,fixtureHashes,errors,environment:{userAgent:navigator.userAgent,origin:location.origin,deviceEvidence:'headless desktop Chrome only'}};
    desktop.dispose();phone.dispose();
    }
  }catch(error){checks.push({name:error.stack || error.message,passed:false});window.conversationFixtureEvidence={...window.conversationFixtureEvidence,runs,observations,timings,availability,errors,stopped:String(error.stack || error)};}
  const evidence=window.conversationFixtureEvidence,failed=checks.filter(c=>!c.passed).length;
  document.getElementById('results').textContent=JSON.stringify({passed:checks.length-failed,failed,checks,...evidence},null,2);
  document.body.dataset.testPassed=String(checks.length>0&&failed===0);
})();
