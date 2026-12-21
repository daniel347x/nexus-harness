/* Actual markup/module adapters for C13. This file reads/dispatches; it does not classify, page or paint rows. */
(async function conversationFixtureScenario() {
  'use strict';
  const scenario=document.currentScript?.dataset.scenario || 'smoke';
  const H=ConversationHarness, checks=[],observations=[],runs=[],timings=[],availability=[],errors=[],u22Evidence=[];
  const check=(name,passed,detail)=>{checks.push({name,passed:!!passed,...(detail===undefined?{}:{detail})});if(!passed)throw Error(name);};
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const until=async(fn,what,attempts=600)=>{for(let i=0;i<attempts;i++){const value=fn();if(value)return value;await sleep(5);}throw Error(what+' did not settle');};
  const base=new URL('../static/',location.href), sharedBase=new URL('../static/',base),cache=new Map();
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

  async function loadActualPage(frame,name,{reader,storage,observe,host,tab,limits={},onAsset}) {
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
    w.fetch=(input,options)=>{
      const url=String(input);
      if(url.startsWith('/api/item-stars/note-context')){
        const q=Object.fromEntries(new URL(url,location.href).searchParams),key=q.key||'',session=key.startsWith('session:');
        const item='A message from the assistant:\nThe noted item, whole.',history='[USER]\nEarlier turn.\n\n[ASSISTANT]\nEarlier answer.',after='[USER]\nA later turn.';
        return Promise.resolve(new Response(JSON.stringify({schemaVersion:1,key,kind:session?'session':'message',item:session?'':item,
          history,historyBoundaries:[{id:'h1',end:history.length}],historyTurns:1,historyBytes:history.length,
          after:session?'':after,afterTurns:session?0:1,afterBytes:session?0:after.length,users:1,readAt:10,availability:'full',completeness:'full',
          conversation:{backend:'claude',seq:session?null:7},unavailable:null}),{status:200,headers:{'Content-Type':'application/json'}}));
      }
      if(url!=='https://openrouter.ai/api/v1/chat/completions')return transport.fetch(input,options);
      const raw=String(options?.body||'');
      return transport.fetch('/__fixture__/refine',options).then(async res=>{
        const data=await res.json().catch(()=>({}));
        const body=JSON.parse(raw||'{}'),content=body?.messages?.at(-1)?.content;
        const user=typeof content==='string'?content:(Array.isArray(content)?content.map(p=>p.text||'').join(''):'');
        let text=data?.choices?.[0]?.message?.content ?? 'Refined fixture note — complete inert response.';
        if(user.includes('STRUCTURE MODE'))text='[]';
        else if(user.includes('<numbered-draft>')){
          const m=user.match(/<numbered-draft>\n([\s\S]*?)\n<\/numbered-draft>/);
          const lines=m?m[1].split('\n'):[],count=Math.max(1,lines.length);
          const draft=m?lines.map(line=>line.replace(/^\d+ \| ?/,'')).join('\n').trim():'';
          const glue=draft?[{find:draft,replace:'Refined fixture note — complete inert response.'}]:[];
          text=JSON.stringify({blocks:[{id:'b1',kind:'words',heading:'Note',ranges:[[1,count]],glue}],omit:[],feedback:null});
        }
        return new Response(JSON.stringify({choices:[{finish_reason:'stop',message:{content:text}}]}),{status:res.status||200,headers:{'Content-Type':'application/json'}});
      });
    };
    // Startup's lazy frame request is recorded, then this same actual frame is populated by loadActualPage.
    // Nothing navigates to a production route or substitutes another page.
    const sessions=d.getElementById('claude-sessions-frame');
    if(sessions){let requested='';Object.defineProperty(sessions,'src',{configurable:true,get:()=>requested,set:value=>{requested=String(value);}});}
    // U26 mounts the actual Programs frame with inert IO, using the same lazy
    // navigation witness as the editor's sessions frame.
    const programs=onAsset&&d.getElementById('m-programs-frame');
    if(programs){let requested='';Object.defineProperty(programs,'src',{configurable:true,get:()=>requested,set:value=>{requested=String(value);}});}
    for(const spec of scripts){
      const script=d.createElement('script');
      if(spec.src)script.textContent=await asset(spec.src);else script.textContent=spec.text;
      if(/(?:^|\/)(?:sessions|m)\.js$/.test(spec.src || ''))script.conversationDependencies={reader:transport,clock,limits,observe};
      d.body.append(script); // Exact asset bytes; no production source-string substitution.
      if(spec.src)onAsset?.(w,spec.src);
    }
    return {w,d,clock,disconnect:local.disconnect};
  }

  async function measureConversationWindow() {
    const rows=Number(new URLSearchParams(location.search).get('rows'));
    if(rows!==5700 && rows!==8700)throw Error('Select exactly one desktop window size: 5,700 or 8,700 rows.');
    const started=performance.now(),bytesTarget=15.5*1024*1024,
      sample={source:'opencode',rows,pages:[],scroll:[],yields:[],progress:[]};
    window.conversationFixtureEvidence={samples:[sample],errors,environment:{userAgent:navigator.userAgent,
      engine:'isolated headless desktop Chrome',origin:location.origin,transport:'in-memory source fixture',acceptanceThreshold:null}};
    // Record the active step separately so a partial receipt names both the stalled
    // operation and the last operation that actually returned.
    const begin=(phase,identity={})=>{
      const start=performance.now();
      sample.current={phase,elapsedMs:start-started,...identity};
      return start;
    };
    const finish=(start,detail={})=>{
      const end=performance.now();
      const entry={...sample.current,...detail,elapsedMs:end-started,ms:end-start};
      sample.progress.push(entry);
      sample.current=null;
      return entry;
    };
    let actor;
    try{
      let start=begin('fixture generation');
      const fixture=H.makeScaleFixture({source:'opencode',rows,accountedBytes:bytesTarget,seed:'conversation-u20-mn3-v1'});
      sample.fixtureBytes=fixture.accountedBytes;
      finish(start,{fixtureBytes:sample.fixtureBytes});
      start=begin('fixture hash');
      sample.sha256=await H.hashFixture(fixture);
      finish(start,{sha256:sample.sha256});
      start=begin('reader');
      const reader=H.makeReader({fixtures:[fixture],origin:location.origin});
      finish(start);
      const io=()=>{
        sample.reads=reader.requests.filter(request=>request.lane==='read').length;
        sample.writes=reader.requests.filter(request=>request.method==='POST').length;
        return {reads:sample.reads,writes:sample.writes};
      };
      const observeRun=run=>{
        sample.resident=run.accounting;sample.coverage=run.coverage;
        return {hi:run.coverage.hi,bytes:run.accounting.residentBytes,rows:run.accounting.residentRows};
      };
      start=begin('mount');
      actor=await mountConversationShell({device:'desktop',id:'window-'+rows,reader});
      sample.mountMs=finish(start).ms;
      const api=actor.api,scroller=actor.d.getElementById('history-viewport');
      start=begin('open');
      await api.openOpenCode(fixture.descriptor.id);
      // Take the cost before any observation of the model or reader.
      const opened=finish(start);
      Object.assign(opened,observeRun(api.conversationSnapshot()),io());
      sample.openMs=opened.ms;sample.openRows=opened.rows;
      start=begin('First bridge');
      await api.toFirst();
      const first=finish(start);
      Object.assign(first,observeRun(api.conversationSnapshot()),io());
      sample.firstMs=first.ms;
      for(let run=api.conversationSnapshot();run.next;run=api.conversationSnapshot()){
        const index=sample.pages.length+1;
        // The in-memory transport can otherwise chain page calls through microtasks
        // and leave the existing CDP observer no task turn. Do not charge this wait to paging.
        start=begin('yield before page',{index});
        await sleep(0);
        sample.yields.push(finish(start));
        start=begin('page',{index});
        const added=await api.loadNewer();
        const page=finish(start,{added}),next=api.conversationSnapshot();
        Object.assign(page,observeRun(next),io());
        sample.pages.push(page);
        if(next.next===run.next || next.lastError)break;
      }
      const run=api.conversationSnapshot();
      observeRun(run);
      start=begin('DOM counts');
      sample.domNodes=actor.d.querySelectorAll('*').length;
      sample.rowNodes=actor.d.querySelectorAll('#history-events > article').length;
      finish(start,{domNodes:sample.domNodes,rowNodes:sample.rowNodes});
      start=begin('heap');
      sample.heapBytes=actor.w.performance.memory?.usedJSHeapSize ?? null;
      finish(start,{heapBytes:sample.heapBytes});
      for(const fraction of [0.25,0.5,0.75]){
        start=begin('scroll',{fraction});
        scroller.scrollTop=(scroller.scrollHeight-scroller.clientHeight)*fraction;
        await new Promise(resolve=>actor.w.requestAnimationFrame(()=>actor.w.requestAnimationFrame(resolve)));
        const scroll=finish(start);
        scroll.top=scroller.scrollTop;
        sample.scroll.push(scroll);
      }
      io();
      check('MN3 desktop '+rows+' fixture rows stay resident below the byte stop',
        run.accounting.residentRows===rows&&run.coverage.lo===0&&run.coverage.hi===rows-1&&sample.rowNodes===rows&&sample.writes===0);
      finish(begin('collected'));
    }finally{actor?.dispose();}
  }

  // @beacon[
  //   id=opc-pane-tests@mountConversationShell,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Mounts real editor/sessions or phone/Programs with fixture dependencies and direct-parent wiring; can capture the first native page before a later Following settle and waits for the exact validated destination generation before a scheduled Send. An opt-in note action performs the real Take back before typing; other non-owner note cases remain read-only.,
  // ]
  async function mountConversationShell({device,id,reader,storage=H.makeStorage(),limits={},programs=false,onAsset}) {
    const frame=document.createElement('iframe');frame.className='fixture-shell'+(device==='phone'?' fixture-phone':'');frame.title='Actual '+device+' fixture '+id;document.body.append(frame);
    let api=null,editor=null,view=null,programView=null,w,d;
    async function boot(){
    if(device==='desktop'){
      storage.setItem('pane_backend_v1','claude');
      editor=await loadActualPage(frame,'index.html',{reader,storage,host:'desktop-editor',tab:id});
      const child=editor.d.getElementById('claude-sessions-frame');
      view=await loadActualPage(child,'sessions.html',{reader,storage,host:device,tab:id,limits,observe:value=>api=value,onAsset});
    }else{
      view=await loadActualPage(frame,'m.html',{reader,storage,host:device,tab:id,limits,observe:value=>api=value,onAsset});
      if(programs){const child=view.d.getElementById('m-programs-frame');let programsApi;
        programView=await loadActualPage(child,'m-programs.html',{reader,storage,host:'phone-programs',tab:id,onAsset,observe:value=>programsApi=value});
        programView.api=programsApi;
      }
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
        const state=api.state,c=chat(),raw=device==='desktop'?state.order.map(key=>state.rows.get(key)).filter(Boolean):[...(c?.rows.values() || [])].sort((a,b)=>a.event.seq-b.event.seq),composer=device==='phone'?w.opcComposer.get().state():null;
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
          draftRecords:device==='phone'?HClone((composer.order.main || []).map(id=>composer.pills[id]).filter(Boolean)):HClone(editor?.w.eval('drafts?.list() || []') || []),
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
    const adapter={id,device,frame,get w(){return w;},get d(){return d;},get api(){return api;},storage,reader,get clock(){return view.clock;},get editor(){return editor;},get programView(){return programView;},settle,snapshot:snapshotConversationShell,
      async dispatch(action){
        const started=performance.now();
        if(action.type==='paneReset'){
          const source=selected?.source;view.disconnect();editor?.disconnect();api=null;await boot();if(source)await adapter.dispatch({type:'open',source});
        }else if(action.type==='open'){
          selected=reader.datasets.get(action.source);if(!selected)throw Error('fixture source not selected');
          const row=HClone(selected.descriptor);
          if(device==='desktop'){
            const session=selected.source==='opencode'?api.openCodeSession(row):row;
            // This fixture action starts a fresh scripted page/epoch, like Reload; a product reselect now attaches.
            await api.browse(session,null,null,{readOnly:true,reload:true});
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
          const doc=device==='desktop'?editor.d:d;let box=await until(()=>doc.querySelector('.opc-note-text'),'actual Edit Note window');
          if(action.takeBack===true){
            doc.querySelector('.opc-note-editor .opc-composer-take-back').click();
            box=await until(()=>{const input=doc.querySelector('.opc-note-text');return input&&!input.readOnly?input:null;},'explicit note Take back');
          }
          if(action.text!==undefined){box.value=action.text;box.dispatchEvent(new box.ownerDocument.defaultView.Event('input',{bubbles:true}));}
        }else if(action.type==='noteSave'||action.type==='noteCancel'||action.type==='noteRefine'||action.type==='noteRAS'){
          const doc=device==='desktop'?editor.d:d;
          const twoBox=!!doc.querySelector('.opc-note-editor.opc-two-box');
          if(action.type==='noteRefine'&&twoBox){
            // The chat-turn note's Two-Box keeps manual Refine on the Alt+R shortcut only.
            const box=doc.querySelector('.opc-note-text');if(!box)throw Error('actual note text box missing');
            box.dispatchEvent(new box.ownerDocument.defaultView.KeyboardEvent('keydown',{key:'r',altKey:true,bubbles:true,cancelable:true}));
          }else if(action.type==='noteRAS'&&twoBox){
            // The chat-turn note's Two-Box Save runs the same background structure -> plan -> save flow.
            const button=doc.querySelector('.opc-note-save');if(!button)throw Error('actual note action missing: .opc-note-save');button.click();
          }else{
            const selector={noteSave:'.opc-note-save',noteCancel:twoBox?'.opc-note-close':'.opc-note-cancel',noteRefine:'.opc-note-refine',noteRAS:'.opc-note-ras'}[action.type];
            const button=doc.querySelector(selector);if(!button)throw Error('actual note action missing: '+selector);button.click();
            if(action.type==='noteRAS')doc.querySelector('.opc-note-ras-refine').click();
          }
          await sleep(10);
        }
        else if(action.type==='note'){
          const store=w.opcItemStars;await store.saveNote(action.key,action.text);await sleep(10);
        }else throw Error('unmodelled actual presenter action: '+action.type);
        timings.push({actor:id,source:selected?.source,action:action.type,ms:performance.now()-started});
      },dispose(){view.disconnect();editor?.disconnect();programView?.disconnect();frame.remove();}
    };
    return adapter;
  }
  function HClone(value){return JSON.parse(JSON.stringify(value));}

  // @beacon[
  //   id=opc-pane-tests@checkMessageDoubleTap,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Trusted inputs on both real presenters exercise immediate prose landing, third-tap assistant header landing, ordinary disclosures and the native hold path.,
  // ]
  async function checkMessageDoubleTap(){
    const measurements=[];
    for(const device of ['phone','desktop']){
      const phone=device==='phone',fixture=H.makeScaleFixture({source:'host-stored',rows:13});
      const token=device;
      window.deviceRequest={width:phone?390:1400,height:phone?844:1000,mobile:phone,token};
      await until(()=>window.deviceApplied===token,'device layout');
      const reply=fixture.events[12];
      reply.text='## The real reply starts here\n\n'+('Paragraph with more words to read.\n\n').repeat(40);
      reply.textBytes=H.bytes(reply.text);
      reply.thinking[0].text=('Selectable thinking text with more words.\n').repeat(38);
      const note=('Plain note text with several selectable words.\n\n').repeat(60), key=reply.star.key;
      const library={entries:{[key]:{starred:true,kind:'message',role:'assistant',session:fixture.sessionKey,
        time:reply.time,note,excerpt:'The real reply starts here'}},bodies:{}};
      const reader=H.makeReader({fixtures:[fixture],origin:location.origin,library});
      const actor=await mountConversationShell({device,id:'gesture-'+device,reader});
      try{
        await actor.dispatch({type:'open',source:fixture.source});
        const {w,d,api}=actor,box=d.getElementById(phone?'m-conversation':'history-viewport');
        const rows=phone?(api.state.viewing?.chat || api.state.chat).rows:api.state.rows;
        const row=seq=>[...rows.values()].find(r=>(r.event?.seq ?? r.seq)===seq);
        const body=r=>phone?r.body:r.prose;
        const thinking=row(12).node.querySelector('details'),pre=thinking.querySelector('pre'),summary=thinking.querySelector('summary');
        const top=()=>box.getBoundingClientRect().top+box.clientTop;
        const jumpOffset=r=>body(r).getBoundingClientRect().top-top();
        const place=(n,offset)=>{box.scrollTop+=n.getBoundingClientRect().top-top()-offset;};
        const tap=async(n,count,holdMs=0)=>{
          let x=n.getBoundingClientRect().left+20,y=n.getBoundingClientRect().top+9;
          const hit=d.elementFromPoint(x,y);
          if(!n.contains(hit))throw Error(device+' tap must hit '+n.tagName+'.'+n.className+' at '+x+','+y+'; hit '+hit?.tagName+'.'+hit?.className);
          for(let win=w;win!==window;win=win.parent){
            const f=win.frameElement,r=f.getBoundingClientRect();x+=r.left+f.clientLeft;y+=r.top+f.clientTop;
          }
          window.tapped=false;window.tapAt={x:Math.round(x),y:Math.round(y),kind:phone?'touch':'mouse',count,holdMs};
          await until(()=>window.tapped,device+' trusted input');await sleep(60);
        };
        thinking.open=true;await sleep(100);
        place(pre,70);await sleep(100);
        const original=box.scrollTop,scale=w.visualViewport.scale;
        const selections=[];
        d.addEventListener('selectionchange',()=>{const text=w.getSelection().toString();if(text)selections.push(text);});
        await tap(pre,1);
        check(device+': one tap in open thinking does not jump',Math.abs(box.scrollTop-original)<2);
        await sleep(380);
        await tap(pre,2);
        measurements.push({device,initialOffset:jumpOffset(row(12)),scale:w.visualViewport.scale});
        check(device+': double tap from open thinking aligns the actual reply with the visible top',Math.abs(jumpOffset(row(12)))<=1 && thinking.open,measurements.at(-1));
        check(device+': no selection flash or zoom, and Following pauses like a reading scroll',
          selections.length===0 && w.getSelection().isCollapsed && w.visualViewport.scale===scale && !api.state.follow);
        for(const [where,target] of [['thinking',pre],['reply',body(row(12)).querySelector('p')]]){
          place(target,75);await sleep(400);
          await tap(target,3);
          const cardOffset=row(12).node.getBoundingClientRect().top-top();
          const header=(phone?row(12).head:row(12).label).getBoundingClientRect();
          measurements.push({device,where,cardOffset,headerHeight:header.height});
          check(device+': a third tap from '+where+' lands the same assistant card with its header visible',
            Math.abs(cardOffset)<=1 && header.height>0 && header.top>=top()-1 && thinking.open,measurements.at(-1));
        }
        check(device+': the third tap also leaves selection and zoom alone',
          selections.length===0 && w.getSelection().isCollapsed && w.visualViewport.scale===scale);
        place(pre,70);await sleep(400);await tap(pre,2);
        const feed=reader.datasets.get(fixture.source).events;
        feed.push({...feed[10],seq:13,uuid:'new-fixture-user',recordRef:'new-fixture-record',star:null});
        await actor.dispatch({type:'read'});
        if(phone){
          check('phone: a new prompt folds earlier thinking without moving the landed prose',
            !thinking.open && Math.abs(jumpOffset(row(12)))<=1);
        }
        place(summary,95);await sleep(380);
        const before=thinking.open;
        await tap(summary,1);
        check(device+': the thinking disclosure still toggles on a single tap',thinking.open!==before);
        await sleep(380);
        await tap(summary,2);
        check(device+': two taps on the disclosure toggle twice without jumping to prose',thinking.open!==before && Math.abs(jumpOffset(row(12)))>30);
        w.getSelection().removeAllRanges(); // The disclosure keeps its native mouse behavior, including any text selection.
        place(body(row(10)),100);await sleep(400);
        await tap(body(row(10)).firstElementChild,2);
        check(device+': the green user card lands on its own message',Math.abs(jumpOffset(row(10)))<=1,
          {offset:jumpOffset(row(10)),selection:w.getSelection().toString()});
        if(phone){
          place(body(row(12)),100);await sleep(420);
          const paragraph=body(row(12)).querySelector('p'),beforeHold=box.scrollTop,holdEvents=[];
          for(const type of ['touchstart','touchend','touchcancel','contextmenu','selectstart'])
            box.addEventListener(type,e=>holdEvents.push({type,trusted:e.isTrusted,event:e}));
          await tap(paragraph,2,780);
          check('phone: a tap followed by a hold does not jump',Math.abs(box.scrollTop-beforeHold)<2);
          const pair=holdEvents.splice(0).map(({type,trusted,event})=>({type,trusted,prevented:event.defaultPrevented}));
          await sleep(420);
          await tap(paragraph,1,850);
          const single=holdEvents.map(({type,trusted,event})=>({type,trusted,prevented:event.defaultPrevented}));
          const selection=w.getSelection().toString();
          check('phone: a plain hold and a hold after a tap leave native selection events uncancelled', [pair,single].every(sequence=>
            sequence.some(e=>e.type==='selectstart' && e.trusted) && sequence.every(e=>!e.prevented)),
          {pair,single,selection});
          // Desktop Chrome emits selectstart but does not reproduce the phone's native long-press selection UI.
          // Verify that this exact prose remains selectable, and an existing selection never jumps.
          const range=d.createRange();range.selectNodeContents(paragraph);w.getSelection().removeAllRanges();w.getSelection().addRange(range);
          const selected=w.getSelection().toString();
          await tap(paragraph,2);
          check('phone: a selected range blocks a prose jump',selected.trim().length>0 && Math.abs(box.scrollTop-beforeHold)<2);
        }
        w.getSelection().removeAllRanges();
        box.scrollTop=box.scrollHeight;await sleep(400);
        const end=box.scrollTop,height=box.scrollHeight;
        box.scrollTop=end-12;await sleep(80);
        await tap(body(row(13)).firstElementChild,2);
        check(device+': a short last message clamps to the natural bottom without adding space',
          jumpOffset(row(13))>30 && Math.abs(box.scrollTop-end)<2 && box.scrollHeight===height,
          {offset:jumpOffset(row(13)),top:box.scrollTop,end});
        d.getElementById(phone?'m-notes':'history-notes-badge').click();
        const roundsList=d.getElementById(phone?'m-rounds-list':'history-rounds-list');
        const roundFold=()=>roundsList.querySelector('.round-note-fold:has(.round-note:not([hidden]))');
        const checkNote=async(list,fold,label)=>{
          await until(()=>fold()?.open,label+' expanded note');
          const target=fold().querySelectorAll('.opc-note-md p')[12];
          list.dispatchEvent(new w.WheelEvent('wheel',{bubbles:true}));  // End the opening aim before the simulated reader scroll.
          list.scrollTop+=Math.round(target.getBoundingClientRect().top-list.getBoundingClientRect().top-54);
          await sleep(400);
          if(phone){
            const native=[];
            const observe=e=>native.push(e);
            list.addEventListener('selectstart',observe);list.addEventListener('touchend',observe);
            await tap(target,2,780);
            check(label+': a tap then a hold leaves the note open and the native text selection path uncancelled',
              fold().open && native.some(e=>e.isTrusted && e.type==='selectstart') && native.every(e=>!e.defaultPrevented));
            list.removeEventListener('selectstart',observe);list.removeEventListener('touchend',observe);
            w.getSelection().removeAllRanges();
            await sleep(400);
          }
          await tap(target,2);
          const preview=fold().querySelector('.opc-note-preview'), p=preview.getBoundingClientRect(), l=list.getBoundingClientRect();
          check(label+': a trusted double tap deep in the note collapses it and returns to its preview',
            !fold().open && p.height>0 && p.top>=l.top-1 && p.bottom<=l.bottom+1 && w.getSelection().isCollapsed);
          await sleep(400);await tap(preview,1);
          check(label+': one tap on the preview expands it again',fold().open);
        };
        await checkNote(roundsList,roundFold,device+' Rounds');
        d.getElementById(phone?'m-rounds-close':'history-rounds-close').click();
        await actor.dispatch({type:'stars'});
        const starred=d.getElementById(phone?'m-starred':'stars-pane');
        await checkNote(starred.querySelector('.opc-stars-items'),()=>starred.querySelector('.opc-stars-note-fold'),device+' Starred');
        check(device+': gesture does not write marks or stars',reader.mutations.length===0 &&
          reader.requests.every(r=>r.method==='GET'));
      }finally{actor.dispose();}
    }
    check('the two actual presenters reported no uncaught errors',errors.length===0,errors);
    return {measurements,environment:'Trusted CDP input in isolated Chrome; not physical iPhone or Safari.'};
  }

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
          const notePost=reader.requests.findLast(r=>r.tab===id&&r.method==='POST'&&r.path===H.ITEM_FAVORITES&&r.body?.key===key);
          const noteCommit=reader.mutations.find(m=>m.request===notePost?.id&&m.kind==='item');
          sample.raw.push({actor:id,metric:'note-save-and-repaint',ms:performance.now()-saveStart,exactWords:actor.snapshot().notes[key]===note,
            localKeys:actor.storage.snapshot().keys,localSerializedBytes:actor.storage.snapshot().serializedBytes,
            request:notePost?.id,path:notePost?.path,ack:notePost?.noteSave,committed:noteCommit?.committed.note});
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
            first.rows.length>0&&coverage(complete).size===scale.rows&&reader.library.entries[key].note===note&&
            notePost?.body.text===note&&notePost.status===200&&notePost.reply?.current===note&&
            typeof notePost.reply.snapshotRevision==='string'&&noteCommit?.committed.note===note);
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

  // @beacon[
  //   id=opc-pane-tests@measureCapturedReadOperations,
  //   slice_labels=opc-pane,opc-conversation,opc-rounds,opc-marks,
  //   kind=ast,
  //   comment=Actual-shell MN6 schedule: a 2001-key captured round-reads setMany whose first committed chunk is held, a disjoint second-tab marks.set and an unrelated held inert Refine beside a switch to a Manager B, then owner-bound receipt Undo from B; releasing that Refine saves the unrelated note through the ordinary setter on the captured wire (text, the base the buffer began from, operationId), leaving marks and B shards unchanged; a later host generation renewal while a chunk is held proves the remaining chunk and a marks refresh, and a pane remount observes committed marks while explicitly not reusing the destroyed page receipt.,
  // ]
  async function measureCapturedReadOperations(){
    const fixtures=H.SOURCES.map(source=>H.makeScaleFixture({source,rows:120})),library=await H.makeLibraryFixture({count:8,fixture:fixtures[0]}),
      reader=H.makeReader({fixtures,library,origin:location.origin}),settings={refine_provider:'openrouter',refine_openrouter_api_key:'inert',refine_openrouter_model:'anthropic/claude-opus-5.5'},
      shared=H.makeStorage(settings),actors=[],stage={};
    const A=fixtures.find(f=>f.source==='host-stored'),B=fixtures.find(f=>f.source==='host-replay'),
      aKey=A.events.find(e=>e.star)?.star.key,bKey=B.events.find(e=>e.star)?.star.key,
      capturedKeys=Array.from({length:2001},(_,i)=>'item:'+A.sessionKey+'@mn6_captured_'+i),
      falseKey=capturedKeys[0],absentKey=capturedKeys[1],independentKey=A.events.filter(e=>e.star)[1].star.key,
      noteKey=Object.keys(library.entries)[5],refined='Refined fixture note — complete inert response.';
    // Fixture server store: one captured explicit false, all other captured keys absent (previous null).
    reader.marks.set('round-reads:'+A.sessionKey,{entries:{[falseKey]:{read:false,at:1792400100}},revision:1});
    const bounded=(promise,what,ms=15000)=>Promise.race([promise,new Promise((_,reject)=>setTimeout(()=>reject(Error('MN6 '+what+' did not settle (fixture bounded wait)')),ms))]),
      storeOf=actor=>actor.w.opcMarks?.kind?.('round-reads') || null,
      marksPostRows=()=>reader.requests.filter(r=>r.method==='POST'&&r.path==='/api/marks/round-reads')
        .map(r=>({request:r.id,tab:r.tab,host:r.host,owner:r.body?.session ?? null,keys:Object.keys(r.body?.set || {}).length,rule:r.rule,status:r.status,delivered:Number.isFinite(r.deliveredAt)})),
      marksPosts=()=>reader.requests.filter(r=>r.method==='POST'&&r.path==='/api/marks/round-reads').length,
      aShard=()=>reader.marks.get('round-reads:'+A.sessionKey),
      shardSummary=()=>{const doc=aShard();return doc?Object.fromEntries(Object.entries(doc.entries).map(([key,value])=>[key,value.read])):{}};
    const receiptSummary=receipt=>receipt?{operationId:receipt.operationId,session:receipt.session,ok:receipt.ok,state:receipt.state,disposition:receipt.disposition,
      keys:receipt.keys.length,chunks:receipt.chunks.map(chunk=>({index:chunk.index,keys:chunk.keys.length,state:chunk.state,disposition:chunk.disposition,attempts:chunk.attempts,error:chunk.error})),
      committedChunks:[...receipt.committedChunks],
      previousValueCounts:receipt.previousValues?{true:Object.values(receipt.previousValues).filter(value=>value===true).length,
        false:Object.values(receipt.previousValues).filter(value=>value===false).length,none:Object.values(receipt.previousValues).filter(value=>value===null).length}:null,
      capturedSample:receipt.previousValues?{[falseKey]:receipt.previousValues[falseKey],[absentKey]:receipt.previousValues[absentKey]}:null}:null;
    const ensure=async(actor,sessionKey,key,what)=>{
      await until(()=>!!storeOf(actor),what,4000);
      const store=storeOf(actor);
      if(store.session()!==sessionKey)store.watch(key);
      if(!store.available)await store.refresh();
      await until(()=>store.session()===sessionKey&&store.available,what,4000);
      return store;
    };
    try{
      window.conversationFixtureEvidence={runs,observations,timings,availability,errors,phase:'captured-read-operations:mount'};
      const desktop=await mountConversationShell({device:'desktop',id:'tab-A',reader,storage:shared});actors.push(desktop);
      const other=await mountConversationShell({device:'desktop',id:'tab-B',reader,storage:shared});actors.push(other);
      const phone=await mountConversationShell({device:'phone',id:'phone-A',reader,storage:H.makeStorage(settings)});actors.push(phone);
      check('MN6 actual desktop sessions frame is the direct child of its actual editor parent',desktop.w.frameElement.id==='claude-sessions-frame'&&desktop.w.parent===desktop.editor.w&&desktop.w.origin===desktop.editor.w.origin);
      check('MN6 the second desktop tab shares the first tab actual origin storage',desktop.storage===other.storage&&other.storage.snapshot().entries.pane_backend_v1==='claude');
      check('MN6 the phone is the actual m.html shell, not a native iPhone claim',phone.device==='phone'&&phone.frame.classList.contains('fixture-phone')&&typeof phone.w.opcMarks?.kind==='function');
      for(const actor of actors)await actor.dispatch({type:'open',source:'host-stored'});
      const aStore=await ensure(desktop,A.sessionKey,aKey,'MN6 tab-A actual marks watch A');
      await ensure(other,A.sessionKey,aKey,'MN6 tab-B actual marks watch A');
      await ensure(phone,A.sessionKey,aKey,'MN6 phone actual marks watch A');
      await until(()=>aStore.explicit(falseKey)?.read===false,'MN6 seeded explicit false adopted by the actual A client',2000);
      check('MN6 the actual round-reads facade exposes receipt undo and reconcile beside its boolean set and setMany',typeof aStore.undo==='function'&&
        typeof aStore.reconcile==='function'&&typeof aStore.setMany==='function'&&typeof aStore.set==='function');
      stage.before=marksPosts();
      window.conversationFixtureEvidence.phase='captured-read-operations:held-captured-set';
      reader.plan({id:'mn6-captured-chunk-0',lane:'ack',tab:desktop.id,path:'/api/marks/round-reads',hold:true});
      const capturedPending=aStore.setMany(Object.fromEntries(capturedKeys.map(key=>[key,true])));
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='mn6-captured-chunk-0'),'MN6 first captured chunk committed and held',4000);
      const capturedHeld=[...reader.pending.values()].find(p=>p.request.rule==='mn6-captured-chunk-0').request,heldDoc=aShard();
      check('MN6 first 2000-key captured chunk is committed before its ACK is held',capturedHeld.body.session===A.sessionKey&&Object.keys(capturedHeld.body.set).length===2000&&
        heldDoc&&Object.keys(heldDoc.entries).length===2000&&heldDoc.entries[falseKey]?.read===true&&
        reader.mutations.some(m=>m.request===capturedHeld.id&&Object.keys(m.body.set).length===2000));
      const independent=await storeOf(other).set(independentKey,true);
      await until(()=>aShard()?.entries[independentKey]?.read===true,'MN6 second desktop tab disjoint mark committed during the held ACK',2000);
      const independentRequest=reader.requests.filter(r=>r.method==='POST'&&r.path==='/api/marks/round-reads'&&r.tab===other.id&&r.body?.session===A.sessionKey).at(-1);
      check('MN6 a disjoint actual marks.set from the second tab commits on A while the initiator ACK is held',independent===true&&!!independentRequest&&
        Object.keys(independentRequest.body.set).length===1&&independentRequest.body.set[independentKey]===true);
      window.conversationFixtureEvidence.phase='captured-read-operations:held-refine';
      await desktop.dispatch({type:'noteOpen',key:noteKey,text:'MN6 note before inert Refine'});
      reader.plan({id:'mn6-refine',path:'/__fixture__/refine',tab:desktop.id,hold:true});
      await desktop.dispatch({type:'noteRAS'});
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='mn6-refine'),'MN6 unrelated note inert Refine held',4000);
      const refineHeld=[...reader.pending.values()].find(p=>p.request.rule==='mn6-refine').request,noteView=desktop.snapshot().noteEditor;
      check('MN6 actual note editor RA&S holds one inert Refine request on an unrelated note while A marks are held',refineHeld.path==='/__fixture__/refine'&&
        refineHeld.tab===desktop.id,{noteEditorOpen:noteView.open,pendingNoteWork:noteView.pending.length});
      window.conversationFixtureEvidence.phase='captured-read-operations:switch-to-B';
      await desktop.dispatch({type:'open',source:'host-replay'});
      const bStore=await ensure(desktop,B.sessionKey,bKey,'MN6 initiating view B actual marks watch');
      const bPaint=()=>{const snapshot=desktop.snapshot(),store=storeOf(desktop);return {session:store?.session() || null,viewId:snapshot.viewId,
        explicitA:[falseKey,absentKey,independentKey].map(key=>store?.explicit(key) || null),
        allCapturedAbsent:capturedKeys.every(key=>!store?.explicit(key)),
        rowsB:snapshot.rows.every(row=>!row.itemKey || row.itemKey.startsWith('item:'+B.sessionKey+'@')),
        roundsB:snapshot.rounds.entries.every(entry=>!entry.readKey || entry.readKey.startsWith('item:'+B.sessionKey+'@'))};};
      const bPaintBefore=bPaint();
      check('MN6 the switched A client paints only B: no captured A key is explicit and both rows and rounds are B',bPaintBefore.session===B.sessionKey&&
        bPaintBefore.explicitA.every(value=>value===null)&&bPaintBefore.allCapturedAbsent&&bPaintBefore.rowsB&&bPaintBefore.roundsB);
      const bWrites=()=>reader.requests.filter(r=>r.method==='POST'&&r.path==='/api/marks/round-reads'&&r.body?.session===B.sessionKey);
      window.conversationFixtureEvidence.phase='captured-read-operations:release-captured';
      const requestsBeforeRelease=reader.requests.length;
      reader.release('mn6-captured-chunk-0');
      const capturedReceipt=await bounded(capturedPending,'MN6 accepted captured operation finish');
      const capturedChunk2=reader.requests.find(r=>r.method==='POST'&&r.path==='/api/marks/round-reads'&&r.tab===desktop.id&&Object.keys(r.body?.set || {}).length===1&&
        capturedKeys.some(key=>Object.hasOwn(r.body.set,key)));
      check('MN6 the released ACK lets the remaining 1-key captured chunk finish from the now-B client',capturedReceipt?.ok===true&&capturedReceipt.chunks.length===2&&
        capturedReceipt.chunks.map(chunk=>chunk.keys.length).join(',')==='2000,1'&&capturedReceipt.chunks.every(chunk=>chunk.state==='confirmed')&&
        capturedReceipt.committedChunks.join(',')==='0,1'&&!!capturedChunk2&&reader.requests.indexOf(capturedChunk2)>=requestsBeforeRelease);
      check('MN6 all 2001 captured keys plus the independent mark are committed after the held chunk finishes',capturedKeys.every(key=>aShard()?.entries[key]?.read===true)&&
        aShard()?.entries[independentKey]?.read===true&&Object.keys(aShard()?.entries || {}).length===2002);
      const bPaintAfterRelease=bPaint();
      check('MN6 finishing A chunks writes no B shard and paints no A entry in B',bWrites().length===0&&!reader.marks.has('round-reads:'+B.sessionKey)&&
        JSON.stringify(bPaintBefore)===JSON.stringify(bPaintAfterRelease));
      stage.afterCaptured=marksPosts();
      window.conversationFixtureEvidence.phase='captured-read-operations:undo-from-B';
      const undoReceipt=await bounded(bStore.undo(capturedReceipt),'MN6 Undo from B'),
        undoAfterShard=aShard(),undoShardCount=Object.keys(undoAfterShard?.entries || {}).length;
      check('MN6 the captured receipt kept its bool/null previous values',capturedReceipt.previousValues?.[falseKey]===false&&capturedReceipt.previousValues?.[absentKey]===null&&capturedReceipt.previousValues?.[capturedKeys[100]]===null);
      check('MN6 undo(receipt) from B restores captured false and absence without touching the independent mark',undoReceipt?.ok===true&&undoReceipt.session===A.sessionKey&&
        undoReceipt.committedChunks.join(',')==='0,1'&&undoAfterShard?.entries[falseKey]?.read===false&&
        !Object.hasOwn(undoAfterShard?.entries || {},absentKey)&&capturedKeys.slice(2).every(key=>!Object.hasOwn(undoAfterShard?.entries || {},key))&&
        undoAfterShard?.entries[independentKey]?.read===true&&undoShardCount===2);
      const bPaintAfterUndo=bPaint();
      check('MN6 Undo from B stays owner-bound: no B shard POST and an unchanged B paint',bWrites().length===0&&!reader.marks.has('round-reads:'+B.sessionKey)&&
        JSON.stringify(bPaintBefore)===JSON.stringify(bPaintAfterUndo));
      stage.afterUndo=marksPosts();
      const phoneStore=await ensure(phone,A.sessionKey,aKey,'MN6 actual phone marks rewatch A');
      await phoneStore.refresh();
      await until(()=>phoneStore.explicit(falseKey)?.read===false,'MN6 actual phone refresh sees the restored false/absence',2000);
      check('MN6 the actual phone sees the restored false/absence and the independent mark on A',phoneStore.session()===A.sessionKey&&
        phoneStore.explicit(absentKey)===null&&phoneStore.explicit(independentKey)?.read===true);
      window.conversationFixtureEvidence.phase='captured-read-operations:release-refine';
      const marksBeforeRefine=JSON.stringify({shard:shardSummary(),b:bPaint()});
      const noteBeforeRelease=reader.library.entries[noteKey]?.note ?? null;
      reader.release('mn6-refine');
      await until(()=>reader.library.entries[noteKey].note===refined,'MN6 actual note save after inert Refine',6000);
      await sleep(10);
      const notePosts=reader.requests.filter(r=>r.method==='POST'&&r.path===H.ITEM_FAVORITES&&r.body?.key===noteKey);
      const notePost=notePosts.at(-1),posted=notePost?.body;
      // U05 wire, not legacy {note}: the last setter POST for this key carries the refined words as text, the base this buffer began from, and an operationId.
      check('MN6 the released inert Refine saves the unrelated actual note through its ordinary setter',reader.library.entries[noteKey].note===refined&&
        posted?.key===noteKey&&posted.text===refined&&posted.base===noteBeforeRelease&&
        typeof posted.operationId==='string'&&posted.operationId.length>0&&!Object.hasOwn(posted,'note')&&
        notePost.status===200&&notePost.reply?.outcome==='applied'&&notePost.reply.current===refined&&
        notePost.reply.snapshotRevision===notePost.reply.revision&&
        reader.mutations.some(m=>m.request===notePost.id&&m.kind==='item'&&m.committed.note===refined));
      check('MN6 the unrelated note save leaves every mark unchanged and writes no B shard',marksBeforeRefine===JSON.stringify({shard:shardSummary(),b:bPaint()})&&bWrites().length===0);
      window.conversationFixtureEvidence.phase='captured-read-operations:renewal-held';
      await desktop.dispatch({type:'open',source:'host-stored'});
      const renewalStore=await ensure(desktop,A.sessionKey,aKey,'MN6 tab-A A watch before Manager renewal');
      await desktop.settle();
      const renewalKeys=Array.from({length:2001},(_,i)=>'item:'+A.sessionKey+'@mn6_renew_'+i);
      reader.plan({id:'mn6-renewal-chunk-0',lane:'ack',tab:desktop.id,path:'/api/marks/round-reads',hold:true});
      const renewalPending=renewalStore.setMany(Object.fromEntries(renewalKeys.map(key=>[key,true])));
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='mn6-renewal-chunk-0'),'MN6 renewal first chunk committed and held',4000);
      const renewalHeldRequest=[...reader.pending.values()].find(p=>p.request.rule==='mn6-renewal-chunk-0').request,renewal=reader.renew('host-stored',{generation:2});
      check('MN6 the current host Manager generation renews while the first captured chunk is held after commit',renewal.generation===2&&
        reader.datasets.get('host-stored').descriptor.generation===2&&Object.keys(renewalHeldRequest.body.set).length===2000&&
        Object.keys(aShard()?.entries || {}).length===2002,{fixtureGeneration:renewal.generation});
      // The actual page, not just the fixture dataset, must present the renewed process generation before the ACK releases.
      await desktop.dispatch({type:'open',source:'host-stored'});
      await until(()=>desktop.api.state.session?.generation===2,'MN6 actual desktop adopts the renewed Manager generation',4000);
      const presenterGenerationAfterRenewal=desktop.snapshot().processGeneration;
      check('MN6 the actual desktop presenter holds the renewed Manager process generation before the held ACK is released',presenterGenerationAfterRenewal===2,
        {fixtureGeneration:renewal.generation,presenterGeneration:presenterGenerationAfterRenewal});
      reader.release('mn6-renewal-chunk-0');
      const renewalReceipt=await bounded(renewalPending,'MN6 renewed captured operation finish');
      const renewalChunk2=reader.requests.find(r=>r.method==='POST'&&r.path==='/api/marks/round-reads'&&r.tab===desktop.id&&Object.keys(r.body?.set || {}).length===1&&
        renewalKeys.some(key=>Object.hasOwn(r.body.set,key)));
      check('MN6 the accepted remaining renewal chunk survives the host generation renewal',renewalReceipt?.ok===true&&renewalReceipt.chunks.length===2&&
        renewalReceipt.chunks.map(chunk=>chunk.keys.length).join(',')==='2000,1'&&renewalReceipt.committedChunks.join(',')==='0,1'&&!!renewalChunk2&&
        renewalKeys.every(key=>aShard()?.entries[key]?.read===true));
      window.conversationFixtureEvidence.phase='captured-read-operations:refresh-after-renewal';
      await desktop.settle();
      if(renewalStore.session()!==A.sessionKey)renewalStore.watch(aKey);
      await desktop.dispatch({type:'markRefresh'});
      await until(()=>renewalStore.explicit(renewalKeys[0])?.read===true&&renewalStore.explicit(renewalKeys[2000])?.read===true,
        'MN6 actual marks refresh sees both renewed chunks after the Manager renewal',4000);
      check('MN6 actual marks refresh after renewal reads both chunks and the pre-renewal captured marks',renewalStore.explicit(renewalKeys[0])?.read===true&&
        renewalStore.explicit(renewalKeys[2000])?.read===true&&renewalStore.explicit(falseKey)?.read===false&&renewalStore.explicit(independentKey)?.read===true);
      stage.afterRenewal=marksPosts();
      window.conversationFixtureEvidence.phase='captured-read-operations:pane-reset';
      await desktop.dispatch({type:'paneReset'});
      const remounted=await ensure(desktop,A.sessionKey,aKey,'MN6 remounted page actual marks watch A');
      await remounted.refresh();
      await until(()=>remounted.explicit(renewalKeys[0])?.read===true&&remounted.explicit(renewalKeys[2000])?.read===true&&
        remounted.explicit(falseKey)?.read===false&&remounted.explicit(independentKey)?.read===true,'MN6 remounted actual page observes committed marks',6000);
      const receiptDurability={persisted:false,recovered:false,
        note:'No receipt was durably persisted or recovered across the pane reset; only the fixture store marks are observed. This fixture asserts no same-client receipt gate; a valid captured receipt belongs to its captured session, not to the page that witnessed it.'};
      check('MN6 pane reset observes committed marks from the fixture store and reports no durably persisted or recovered receipt',
        renewalKeys.every(key=>aShard()?.entries[key]?.read===true)&&aShard()?.entries[falseKey]?.read===false&&
        aShard()?.entries[independentKey]?.read===true,{receiptDurability,freshStoreObserved:remounted.session()===A.sessionKey});
      const marksRows=marksPostRows(),counts={capturedKeys:capturedKeys.length,capturedChunkSizes:[2000,1],
        capturedSetPosts:stage.afterCaptured-stage.before-1,independentMarkPosts:1,
        undoPosts:stage.afterUndo-stage.afterCaptured,renewalSetPosts:stage.afterRenewal-stage.afterUndo,
        totalMarksPosts:marksRows.length,postsToB:bWrites().length,
        aMarksEntriesAfterUndo:undoShardCount,aMarksEntriesAfterRenewal:Object.keys(aShard()?.entries || {}).length,
        renewedProcessGeneration:{fixture:renewal.generation,presenter:presenterGenerationAfterRenewal},
        views:{initiator:'host-stored',switchedTo:'host-replay'}};
      observations.push({matrix:'MN6-captured-read-operations',bPaintBefore,bPaintAfterRelease,bPaintAfterUndo,receiptDurability,
        phaseCounts:{before:stage.before,afterUndo:stage.afterUndo,afterRenewal:stage.afterRenewal},boundedWaits:'observer-only fixture waits; no production deadline'});
      availability.push({measurement:'MN6',status:'partial',performed:'Actual desktop parent/sessions, a second same-origin desktop tab on shared makeStorage and the actual phone shell over the C13 in-memory fixture transport: held-after-commit 2001-key captured set, disjoint cross-tab set, held inert Refine, A to B switch, receipt Undo from B, actual presenter generation consumption, marks refresh and pane remount.',
        unperformed:'Fixture Chrome only: no native iPhone/WebKit, no production server or durable process-loss/publication claim; no receipt was durably persisted or recovered across the pane reset.'});
      return {counts,receiptDurability,commands:{marks:marksRows,notes:reader.requests.filter(r=>r.method==='POST'&&r.path===H.ITEM_FAVORITES)
          .map(r=>({request:r.id,tab:r.tab,host:r.host,path:r.path,key:r.body?.key || null,text:typeof r.body?.text==='string'?r.body.text.slice(0,80):null,
            base:typeof r.body?.base==='string'?r.body.base.slice(0,80):null,operationId:typeof r.body?.operationId==='string'?r.body.operationId:null,
            status:r.status,ack:r.noteSave})),
          refine:reader.requests.filter(r=>r.path==='/__fixture__/refine').map(r=>({request:r.id,tab:r.tab,host:r.host,status:r.status,delivered:Number.isFinite(r.deliveredAt)}))},
        receipts:{captured:receiptSummary(capturedReceipt),undo:receiptSummary(undoReceipt),renewal:receiptSummary(renewalReceipt)},
        namedChecks:checks.map(({name,passed})=>({name,passed})),
        limitations:'Actual desktop parent/sessions, second same-origin desktop tab on shared makeStorage and actual phone shell, all over the C13 in-memory fixture transport. Fixture Chrome only; not native iPhone/WebKit and not a process-loss or durable-publication claim. No receipt was durably persisted or recovered across the pane reset; only the fixture store marks are observed, and no same-client receipt gate is asserted.'};
    }finally{for(const actor of actors)actor.dispose();}
  }

  async function measureKeyedStars() {
    const params=new URLSearchParams(location.search),count=Number(params.get('count')||3000),
      device=params.get('device')||'desktop',source=params.get('source')||'host-stored',longNoteEvery=250,program='U19MN1';
    const fixture=H.makeScaleFixture({source,rows:531}),library=await H.makeLibraryFixture({count,fixture,longNoteEvery});
    fixture.descriptor.program=program;
    for(const entry of Object.values(library.entries))entry.label.program=program;
    const librarySha256=await H.hashFixture(library),fixtureSha256=await H.hashFixture(fixture);
    const reader=H.makeReader({fixtures:[fixture],library,origin:location.origin}),id='u19-'+device,raw=[];
    const evidence=window.conversationFixtureEvidence={count,device,source,longNoteEvery,librarySha256,fixtureSha256,raw,
      environment:{userAgent:navigator.userAgent,transport:'C13 inert fixture',threshold:null}};
    const witness=r=>r&&{id:r.id,path:r.path,method:r.method,status:r.status,at:r.at,deliveredAt:r.deliveredAt,rule:r.rule};
    const paint=async()=>{for(let n=0;n<2;n++)await new Promise(r=>requestAnimationFrame(r));};
    reader.plan({id:'cold-stars',tab:id,host:device,path:H.ITEM_FAVORITES,method:'GET',hold:true});
    const actor=await mountConversationShell({device,id,reader});
    try{
      await actor.dispatch({type:'open',source,captureFirstPage:source==='host-replay'});
      const {api,w,d}=actor,stars=w.opcItemStars,host=d.getElementById(device==='phone'?'m-starred':'stars-list');
      if(device==='phone'&&api.state.viewing)api.state.viewing.program=program;
      if(device==='desktop')api.state.session.program=program;
      const head=scope=>host.querySelector('[data-scope="'+scope+'"]'),rows=()=>[...host.querySelectorAll('.opc-stars-item')];
      const key=fixture.events[1].star.key, row=()=>host.querySelector('[data-key="'+key+'"]'), now=()=>performance.now();
      const cold=now();
      if(device==='phone')api.starred('all');else api.openStars('all');
      const first=await until(()=>[...reader.pending.values()].find(p=>p.request.rule==='cold-stars')?.request,'held cold list reply');
      reader.release('cold-stars');
      await until(()=>host.querySelectorAll('.opc-stars-item').length===count,'first whole list');
      await paint();
      raw.push({metric:'first-usable-starred',ms:now()-cold,receipt:witness(first),count:rows().length});
      for(const scope of ['all','conversation','program']){
        const before=now(),button=head(scope);
        check(device+' '+count+' '+scope+': scope is offered',!!button&&!button.hidden);
        button.click();await paint();
        const nodes=rows(),keys=new Set(nodes.map(node=>node.dataset.key)),items=host.querySelector('.opc-stars-items');
        const keySetMatches=keys.size===count&&Object.keys(library.entries).every(k=>keys.has(k));
        items.scrollTop=items.scrollHeight;await paint();
        const end=nodes.at(-1)?.getBoundingClientRect(),frame=items.getBoundingClientRect();
        check(device+' '+count+' '+scope+': every exact key remains mounted and the last row is reachable',
          nodes.length===count&&keySetMatches&&end.top<frame.bottom&&end.bottom>frame.top);
        raw.push({metric:'scope-reconcile',scope,ms:now()-before,rows:nodes.length});
        row().scrollIntoView({block:'nearest'});
        const beforeEdit=row(),peer=rows().find(node=>node!==beforeEdit),text='Exact MN1 note '+scope;
        const start=now(),saved=await stars.saveNote(key,text);
        await until(()=>row()?.querySelector('.opc-stars-note-text')?.textContent.trim()===text,'note is visible on the exact row');await paint();
        const post=reader.requests.findLast(r=>r.method==='POST'&&r.path===H.ITEM_FAVORITES&&r.body?.key===key);
        raw.push({metric:'note-save-and-repaint',scope,ms:now()-start,receipt:witness(post),sameRow:row()===beforeEdit,samePeer:peer.isConnected});
        check(device+' '+count+' '+scope+': exact saved note and ACK',saved?.ok!==false&&reader.library.entries[key].note===text&&post?.status===200);
        const n=reader.requests.length,showStart=now();
        row().querySelector('.opc-stars-heading > .opc-stars-show').click();
        await until(()=>actor.snapshot().rows.some(r=>r.itemKey===key&&r.flash),'Show flashes the exact key');await paint();
        raw.push({metric:'show-by-permanent-key',scope,ms:now()-showStart,receipts:reader.requests.slice(n).filter(r=>r.path==='/api/item-stars/resolve').map(witness)});
        if(device==='phone')api.starred(null);
      }
      evidence.errors=errors;
    } finally { actor.dispose(); }
  }

  // U25 uses these same actual-shell loaders. No presenter, navigation or tracker is
  // implemented in the fixture. The optional module is observed only if it exists.
  async function u25Acceptance(geometryOnly=false) {
    checks.push(...(window.u25PriorChecks || []));
    const evidence={cases:[],registrations:[],readerRequests:[],environment:'Isolated actual desktop shells; not iPhone or layout timing evidence.'};
    const report=(id,name,passed,detail={},failureKind='behavioral red')=>{
      const row={name:'U25 '+id+' '+name,passed:!!passed,detail,...(passed?{}:{failureKind})};
      checks.push(row);evidence.cases.push(row);return row.passed;
    };
    const arm=async(id,name,body)=>{
      try{await body((passed,detail={},kind)=>report(id,name,passed,detail,kind));}
      catch(error){report(id,name,false,{error:String(error.stack || error)},'fixture failure');}
      finally{for(const a of mounted)for(const panel of a.d.querySelectorAll('.opc-item-menu:popover-open'))panel.hidePopover();}
    };
    const frames=async(actor,n=2)=>{for(let i=0;i<n;i++)await new Promise(resolve=>actor.w.requestAnimationFrame(resolve));};
    const data=H.makeScaleFixture({source:'host-stored',rows:geometryOnly?140:28,seed:'u25-acceptance-v1'});
    data.descriptor.realRole='manager';
    for(const event of data.events){
      if(event.kind==='assistant'&&event.text)Object.assign(event,{semanticKind:'assistant',prose:{availability:'stored',hasProse:true}});
      if(event.kind==='user')Object.assign(event,{semanticKind:'user',prose:{availability:'stored',hasProse:true}});
    }
    const library=await H.makeLibraryFixture({count:28,fixture:data}),reader=H.makeReader({fixtures:[data],library,origin:location.origin});
    const storage=H.makeStorage({refine_provider:'openrouter',refine_openrouter_api_key:'inert',refine_openrouter_model:'anthropic/claude-opus-5.5'});
    const instances=[],bindings=[],registrations=[],raSpecs=[],audio=[],waiters=new Set();
    let waitingKey=null,trackerOwner=null,actor,other;
    const onAsset=(w,name)=>{
      if(!w.u25Boundary){
        const original=w.fetch.bind(w),config={configured:true,voiceId:'fixture',voiceName:'Fixture voice',modelId:'fixture',playbackRate:1,chunkChars:1000};
        w.u25Boundary={audioHeld:false,audioRelease:null};
        w.Audio=class {
          constructor(){this._src='';this.readyState=0;this.duration=3;this.currentTime=0;this.paused=true;this.listeners={};this.playbackRate=1;audio.push(this);}
          get src(){return this._src;}
          set src(value){this._src=value;this.readyState=0;if(value)w.queueMicrotask(()=>{this.readyState=1;for(const fn of this.listeners.loadedmetadata || [])fn();});}
          addEventListener(type,fn){(this.listeners[type] ||= []).push(fn);}
          removeEventListener(type,fn){this.listeners[type]=(this.listeners[type] || []).filter(item=>item!==fn);}
          play(){this.paused=false;this.onplay?.();return Promise.resolve();}
          pause(){this.paused=true;this.onpause?.();}
          removeAttribute(){this._src='';}load(){}
        };
        w.fetch=async(input,init)=>{
          const url=new URL(String(input),location.href);
          if(url.pathname==='/api/read-aloud/settings')return new w.Response(JSON.stringify({schemaVersion:1,backend:'read-aloud',...config,
            key:{set:true,masked:'fixture'},voices:[],models:[],rewrite:{provider:null,model:null,thinking:null}}));
          if(url.pathname==='/api/read-aloud/item'&&(!init?.method||init.method==='GET')){
            const key=Object.fromEntries(url.searchParams),text='An inert saved reading.';
            return new w.Response(JSON.stringify({schemaVersion:1,backend:'read-aloud',found:true,config,
              item:{id:'u25-audio-'+key.message,key,sourceHash:'0'.repeat(64),text,chunks:[{index:0,text,chars:text.length,seconds:3}],
                createdAt:1,complete:true,voice:null,meta:{model:'fixture',thinking:'medium',passes:1,contextTurns:0,contextBytes:0,cost:0}}}));
          }
          if(url.pathname==='/api/read-aloud/audio'){
            if(w.u25Boundary.audioHeld)await new Promise(resolve=>{w.u25Boundary.audioRelease=resolve;});
            return new w.Response(new w.Blob(['inert audio'],{type:'audio/mpeg'}),{headers:{'Content-Type':'audio/mpeg','X-Read-Aloud-Seconds':'3'}});
          }
          return original(input,init);
        };
      }
      if(/\/item-stars\.js$/.test(name)){
        const original=w.opcItemStars,wrapped={...original};
        for(const key of ['button','noteButton','noteLine','itemMenu'])wrapped[key]=(...args)=>{
          const node=original[key](...args);bindings.push({key,get:args[0],node});return node;
        };
        w.opcItemStars=Object.freeze(wrapped);
      }
      if(/\/read-aloud\.js$/.test(name)){
        const original=w.opcReadAloud;
        w.opcReadAloud=Object.freeze({...original,open(spec){raSpecs.push(spec);return original.open(spec);}});
      }
      if(/\/conversation-presenter\.js$/.test(name)){
        const lib=w.opcConversationPresenter;
        if(!lib)return; // The separate export assertion reports this exact absence.
        w.opcConversationPresenter=Object.freeze({...lib,createConversationPresenter(options){
          const calls=[],owner=lib.createConversationPresenter({...options,replyOpener(row){
            calls.push({method:'replyOpener',row});return options.replyOpener(row);
          }});
          const instance={owner,calls,options};instances.push(instance);
          const forwarded={...owner};
          for(const method of ['mountRow','upsertRow','paintRow','disposeView'])forwarded[method]=(...args)=>{
            calls.push({method,args});return owner[method](...args);
          };
          return Object.freeze(forwarded);
        }});
      }
      if(/\/seen-latest\.js$/.test(name)){
        const lib=w.opcSeenLatest;
        w.opcSeenLatest=Object.freeze({...lib,create(viewport,options){
          const tracker=lib.create(viewport,options),forward={...tracker};
          trackerOwner=tracker;
          if(typeof tracker.attach==='function')forward.attach=node=>{registrations.push({kind:'attach',node});return tracker.attach(node);};
          forward.track=(node,args)=>{const entry={kind:'track',node,args:{...args}};registrations.push(entry);entry.result=tracker.track(node,args);return entry.result;};
          return Object.freeze(forward);
        }});
      }
    };
    const mounted=[];
    const mount=async(id,shared=storage)=>{
      const result=await mountConversationShell({device:'desktop',id,reader,storage:shared,onAsset});
      mounted.push(result);
      const reply=result.editor.w.opcReply;
      if(reply)result.editor.w.opcReply=Object.freeze({...reply,waiting:key=>key===waitingKey||reply.waiting(key),
        subscribe(fn){waiters.add(fn);const stop=reply.subscribe(fn);return()=>{waiters.delete(fn);stop?.();};}});
      await result.dispatch({type:'open',source:data.source});
      await result.dispatch({type:'markRefresh'});
      return result;
    };
    const rowOf=(a,event)=>a.api.state.rows.get(event.recordRef);
    const actualData=()=>reader.datasets.get(data.source);
    const itemRef=seq=>{
      const d=actualData().descriptor;
      return 'r1.'+btoa(JSON.stringify(['claude',[d.sessionRef,d.scopeRef],seq])).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
    };
    const event=(seq,text,extra={})=>{
      const native='u25_message_'+seq;
      return {seq,uuid:native,recordRef:'u25_record_'+seq,kind:'assistant',scope:'main',status:'stored',time:1792400000+seq,
        text,textBytes:H.bytes(text ?? ''),partial:false,calls:[],thinking:[],semanticKind:'assistant',
        prose:{availability:typeof text==='string'?'stored':'unavailable',hasProse:true},
        star:{key:'item:'+data.sessionKey+'@'+native,ref:itemRef(seq)},...extra};
    };
    const next=(text,extra={})=>event(actor.api.conversationSnapshot().coverage.hi+1,text,extra);
    const publish=(record,mode='delta',a=actor)=>{
      if(typeof record.text==='string')record={...record,textBytes:H.bytes(record.text)};
      actualData().events[record.seq]=HClone(record);actualData().revision++;
      a.api.reconcile([record],mode,actualData().epoch);
      return rowOf(a,record);
    };
    const select=(a,node)=>{
      const selection=a.w.getSelection(),range=a.d.createRange();range.selectNodeContents(node);
      selection.removeAllRanges();selection.addRange(range);a.d.dispatchEvent(new a.w.Event('selectionchange'));
      return selection;
    };
    const release=a=>{a.w.getSelection().removeAllRanges();a.api.flushRepaints();};
    const proseText=row=>{
      const copy=row.prose.cloneNode(true);for(const node of copy.querySelectorAll('.event-read-room,.code-copy'))node.remove();
      return copy.textContent;
    };
    const renderedText=text=>{
      const node=actor.d.createElement('div');actor.w.opcMessageMarkdown.render(node,text,true);return node.textContent;
    };
    const posts=()=>reader.requests.filter(request=>request.method==='POST'&&request.path==='/api/marks/round-reads');
    const instance=()=>instances.find(item=>item.options.itemActions===actor.w.opcItemStars)||instances.at(-1);
    const ownerGate=(id,name)=>{
      if(!actor.w.opcConversationPresenter){report(id,name,false,{reason:'opcConversationPresenter is absent at the base'},'interface absent');return false;}
      if(!instance()){report(id,name,false,{reason:'actual desktop did not call the common factory'});return false;}
      return true;
    };
    const menu=async(row,label)=>{
      const button=row.more || row.node.querySelector('.event-more');
      if(!button)return {button:null,panel:null,action:null};
      const old=actor.d.getElementById(button.getAttribute('popovertarget'));
      if(!old?.matches(':popover-open'))button.click();await frames(actor);
      const panel=actor.d.getElementById(button.getAttribute('popovertarget'));
      return {button,panel,action:[...(panel?.children || [])].find(node=>node.textContent===label)};
    };
    try{
      actor=await mount('u25-A');
      const w=actor.w,d=actor.d,box=d.getElementById('history-viewport');
      if(geometryOnly){
        const future=w.opcConversationPresenter;
        await arm('P2.10','a page above preserves the exact paused reading-place pixel',async check=>{
          const e={...actualData().events[81],text:Array.from({length:45},(_,i)=>'Reading paragraph '+i+'. Exact words stay on this line.').join('\n\n')};
          const view=publish(e),line=view.prose.querySelectorAll('p')[10] || view.prose;
          actor.api.setFollow(false,{byScroll:true});
          box.scrollTop+=line.getBoundingClientRect().top-(box.getBoundingClientRect().top+box.clientHeight/2);
          box.dispatchEvent(new w.Event('scroll'));await frames(actor);
          const before=line.getBoundingClientRect().top,marks=posts().length,node=view.node;
          await actor.api.loadOlder();await frames(actor);
          check(line.isConnected&&view.node===node&&line.getBoundingClientRect().top===before&&!actor.api.state.follow&&posts().length===marks,
            {before,after:line.getBoundingClientRect().top,lo:actor.api.conversationSnapshot().coverage.lo});
        });
        await arm('P2.11','Following remains pinned through an arrival and body growth',async check=>{
          actor.api.setFollow(true,{byScroll:true});const e=next('Following arrival'),view=publish(e);await frames(actor);
          const first=box.scrollHeight-box.clientHeight-box.scrollTop;
          publish({...e,text:e.text+'\n\n'+'Growth stays pinned. '.repeat(100)});await frames(actor);
          check(actor.api.state.follow&&first<=1&&box.scrollHeight-box.clientHeight-box.scrollTop<=1&&view.node.isConnected,
            {first,gap:box.scrollHeight-box.clientHeight-box.scrollTop});
        });
        await arm('P5.47','a real width observer initiates no read or mark',async check=>{
          actor.api.setFollow(false,{byScroll:true});
          const before=reader.requests.filter(request=>request.tab===actor.id&&request.lane==='read').length,marks=posts().length,width=w.innerWidth;
          w.frameElement.style.setProperty('width',(width-40)+'px','important');await frames(actor,3);
          check(w.innerWidth!==width&&reader.requests.filter(request=>request.tab===actor.id&&request.lane==='read').length===before&&posts().length===marks,
            {beforeWidth:width,afterWidth:w.innerWidth});
        });
        const fixture=next('A fixed plain line for the head.'),row=publish(fixture);
        actor.editor.w.eval("paneToggles('sidebar', false)");
        d.documentElement.classList.add('hide-stars','hide-view');
        const programs=actor.editor.d.querySelector('[data-pane-toggle="sidebar"]');
        report('setup','Programs toggle is off and its child pane is hidden before the head matrix',
          programs.getAttribute('aria-pressed')==='false'&&d.documentElement.classList.contains('hide-sidebar'),
          {programsPressed:programs.getAttribute('aria-pressed'),childHidden:d.documentElement.classList.contains('hide-sidebar')},'fixture failure');
        const glare=d.createElement('style');glare.textContent=await asset('glare.css');d.head.append(glare);
        const rectOf=node=>{const r=node.getBoundingClientRect();return [r.left,r.top,r.width,r.height];};
        const geometry=()=>({head:rectOf(row.label),rail:row.node.querySelector('.opc-rail')?[...row.node.querySelector('.opc-rail').children].map(rectOf):[],
          prose:row.prose.getBoundingClientRect().top-row.node.getBoundingClientRect().top});
        const constant=(before,after)=>JSON.stringify(before)===JSON.stringify(after);
        for(const px of [375,390])for(const glareOn of [false,true]){
          w.frameElement.style.setProperty('width',px+'px','important');
          w.frameElement.style.setProperty('min-width',px+'px','important');
          w.frameElement.style.setProperty('max-width',px+'px','important');
          d.documentElement.dataset.glare=glareOn?'on':'off';
          actor.api.setFollow(false,{byScroll:true});box.scrollTop=0;await frames(actor);
          const cell=px+' px, '+(glareOn?'glare':'normal');
          report('P5.11','metadata and six default rail slots · '+cell,
            !row.node.querySelector('.event-label .event-copy')&&
            [...row.label.children].slice(0,3).map(node=>node.className).join('|')==='event-role|event-model|event-meta'&&
            row.label.lastElementChild?.classList.contains('opc-rail')&&row.label.lastElementChild.children.length===6,
            {headChildren:[...row.label.children].map(node=>node.className)});
          await arm('P5.13','inapplicable slots reserve space without focus · '+cell,async check=>{
            if(!ownerGate('P5.13','reserved slot prerequisite · '+cell))return;
            const rail=row.label.querySelector('.opc-rail'),all=[...rail.children],empty=all.filter(node=>node.classList.contains('opc-rail-empty'));
            check(all.length===6&&all.every(node=>node.getBoundingClientRect().width===all[0].getBoundingClientRect().width)&&
              empty.every(node=>node.tagName==='SPAN'&&node.getAttribute('aria-hidden')==='true'&&!node.hasAttribute('tabindex')&&node.tabIndex<0&&node.onclick===null),
              {slotWidths:all.map(node=>node.getBoundingClientRect().width),empty:empty.length});
          });
          const transition=async(id,name,change)=>{
            await arm(id,name+' · '+cell,async check=>{
              if(!ownerGate(id,'head transition prerequisite · '+cell))return;
              const before=geometry();await change();await frames(actor);const after=geometry();
              check(constant(before,after),{before,after});
            });
          };
          await transition('P5.16','settle does not grow the head',async()=>{
            publish({...fixture,partial:true,star:undefined});await frames(actor);
            const before=geometry();publish(fixture);await frames(actor);
            report('P5.16','partial-to-final boxes · '+cell,constant(before,geometry()),{before,after:geometry()});
          });
          await transition('P5.17','mark state does not grow the head',async()=>{
            const store=w.opcMarks.kind('round-reads');store.watch(fixture.star.key);await store.refresh();await store.set(fixture.star.key,false);
          });
          await transition('P5.18','menu state does not grow the head',async()=>{
            const opened=await menu(row,'Copy text');report('P5.18','menu has the active Copy text action · '+cell,!!opened.action);
            opened.panel?.hidePopover();
          });
          await transition('P5.19','Reply waiting cue does not grow the head',async()=>{
            waitingKey=fixture.star.key;for(const fn of waiters)fn();await frames(actor);
            report('P5.19','head and end share waiting · '+cell,row.reply?.dataset.waiting==='true'&&row.replyEnd?.dataset.waiting==='true');
            waitingKey=null;for(const fn of waiters)fn();
          });
          await transition('P5.20','Read Aloud waiting and playing do not grow the head',async()=>{
            w.u25Boundary.audioHeld=true;row.speak.click();
            await until(()=>w.u25Boundary.audioRelease,'inert audio synthesis is held');
            const during=geometry();w.u25Boundary.audioHeld=false;w.u25Boundary.audioRelease();w.u25Boundary.audioRelease=null;
            await until(()=>audio.some(node=>!node.paused),'actual player is playing inert audio');
            report('P5.20','waiting and playing boxes · '+cell,constant(during,geometry()));
            w.opcReadAloud.close();
          });
        }
        // These cases use actual fitting and overflowing last lines, never a
        // handcrafted end-room implementation.
        for(const ending of ['A short final line.','- Last list item','## Last heading','> Last quote',
          '```text\ncode\n```','| A | B |\n|---|---|\n| x | y |',
          '```fen\n8/8/8/8/8/8/8/K6k w - - 0 1\n```','---']){
          await arm(/```|\|---|^---/.test(ending)?'P5.34':'P5.33','common end room for '+ending.split('\n')[0],async check=>{
            const e=next(ending),view=publish(e);await actor.dispatch({type:'markRefresh'});
            const store=w.opcMarks.kind('round-reads');await store.set(e.star.key,false);await frames(actor);
            const room=view.readRoom,host=w.opcConversationPresenter?.readEndHost(view.prose);
            if(!room?.isConnected){check(false,{reason:'end room is unavailable'},future?'behavioral red':'interface absent');return;}
            const blocks=[...view.prose.querySelectorAll('p,li,h1,h2,blockquote,pre,table,figure,hr')];
            const before=blocks.map(node=>[node,node.getBoundingClientRect().width,node.getBoundingClientRect().height]);
            const width=room.getBoundingClientRect().width;
            await store.set(e.star.key,true);await frames(actor);
            check(view.prose.querySelectorAll('.event-read-room').length===1&&
              (!view.replyEnd||!view.readEnd||view.replyEnd.compareDocumentPosition(view.readEnd)&w.Node.DOCUMENT_POSITION_FOLLOWING)&&
              width===room.getBoundingClientRect().width&&before.every(([node,x,y])=>node.getBoundingClientRect().width===x&&node.getBoundingClientRect().height===y)&&
              (!host||host.contains(room)),{width,afterWidth:room.getBoundingClientRect().width,roomParent:room.parentNode.tagName});
            report('P5.35','read and unread preserve room width and earlier block geometry',width===room.getBoundingClientRect().width,
              {width,afterWidth:room.getBoundingClientRect().width});
          });
        }
        await arm('P5.33b','a full ordinary last line drops one line without earlier rewrap',async check=>{
          const e=next('Earlier line.\n\n'+('Final ordinary words '.repeat(14))),view=publish(e);await actor.dispatch({type:'markRefresh'});await frames(actor);
          const room=view.readRoom;if(!room){check(false,{reason:'no end room'},'interface absent');return;}
          const para=view.prose.querySelector('p:last-child'),oldWidth=view.prose.style.width,measure=()=>{
            const range=d.createRange();range.selectNodeContents(para.firstChild);
            return [...range.getClientRects()].map(r=>[r.top,r.left,r.right]);
          };
          let witness=null;
          for(let width=240;width>=160;width--){
            view.prose.style.width=width+'px';await frames(actor,1);
            const withRoom=measure(),height=para.getBoundingClientRect().height,where=room.getBoundingClientRect();
            room.remove();const without=measure(),plainHeight=para.getBoundingClientRect().height;
            para.append(room);
            if(height>plainHeight&&where.top>=without.at(-1)?.[0]&&JSON.stringify(withRoom)===JSON.stringify(without)){
              witness={withRoom,without,height,plainHeight,line:without[1][0]-without[0][0]};break;
            }
          }
          view.prose.style.width=oldWidth;
          check(!!witness&&JSON.stringify(witness.withRoom)===JSON.stringify(witness.without)&&
            witness.height-witness.plainHeight===witness.line,{witness});
        });
        return;
      }

      await arm('P5.2','actual desktop uses the frozen keyed presenter owner',async check=>{
        if(!ownerGate('P5.2','actual presenter factory prerequisite'))return;
        const found=instance(),e=next('Keyed source'),row=publish(e),node=row.node;
        publish({...e,text:'Current keyed source'});check(Object.isFrozen(found.owner)&&
          Object.keys(found.owner).sort().join('|')==='disposeView|mountRow|paintRow|upsertRow'&&rowOf(actor,e)===row&&row.node===node&&row.facts.prose.source==='Current keyed source');
      });
      await arm('P5.3','actual desktop paint reuses unchanged content nodes',async check=>{
        if(!ownerGate('P5.3','actual painter prerequisite'))return;
        const e=next('Unchanged source'),row=publish(e),node=row.prose.firstChild;
        publish({...e,status:'future-cosmetic'});check(row.prose.firstChild===node&&instance().calls.some(call=>call.method==='paintRow'));
      });
      await arm('P5.7','controls bind once and their getters read refreshed refs',async check=>{
        if(!ownerGate('P5.7','common binding prerequisite'))return;
        const e=HClone(actualData().events[1]),row=rowOf(actor,e),before=bindings.filter(binding=>binding.node&&row.node.contains(binding.node));
        const freshRef='r1.'+btoa(JSON.stringify(['claude',['u25_refreshed_session',actualData().descriptor.scopeRef],e.seq]))
          .replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
        try{
          publish({...e,star:{...e.star,ref:freshRef}});
          const after=bindings.filter(binding=>binding.node&&row.node.contains(binding.node));
          check(before.length>0&&after.length===before.length&&after.every(binding=>binding.get()?.key===e.star.key&&binding.get()?.ref===freshRef)&&
            after.filter(binding=>binding.key==='itemMenu').length===1);
        }finally{publish(e);}
        const tool=HClone(actualData().events[4]),callKey=tool.calls[0].star.key,toolView=rowOf(actor,tool);
        const freshCallRef='r1.'+btoa(JSON.stringify(['claude',['u25_refreshed_session',actualData().descriptor.scopeRef],tool.seq]))
          .replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
        const original=bindings.filter(binding=>binding.node&&toolView.node.contains(binding.node)&&binding.get()?.key===callKey);
        try{
          publish({...tool,calls:tool.calls.map(call=>({...call,star:{...call.star,ref:freshCallRef}}))});
          const after=bindings.filter(binding=>binding.node&&toolView.node.contains(binding.node)&&binding.get()?.key===callKey);
          check(original.length>0&&after.length===original.length&&after.every(binding=>binding.get()?.ref===freshCallRef));
        }finally{publish(tool);}
      });
      await arm('P5.12','calls share the common slots without a round-dot action',async check=>{
        const row=rowOf(actor,actualData().events[4]),line=row.calls[0]?.line;
        check(!!line?.querySelector('.opc-rail')&&line.querySelectorAll('.opc-rail-slot').length===6&&
          !line.querySelector('button.event-read,button.opc-read'),{line:line?.className});
      });
      await arm('P2.8','observer delivery and its following frame are inside the registration witness',async check=>{
        const arms=[];
        for(const legacy of [false,true]){
          const trace={legacy,ops:[],geometry:[],allGeometry:[],callbackReads:[],callbacks:0,inside:false,armed:false};
          let activeCallback=null;
          let callbackDelivered;const delivered=new Promise(resolve=>callbackDelivered=resolve);
          const install=(win,name)=>{
            onAsset(win,name);
            if(!/\/seen-latest\.js$/.test(name))return;
            for(const method of ['getBoundingClientRect','getClientRects']){
              const original=win.Element.prototype[method];
              win.Element.prototype[method]=function(...args){
                if(trace.armed)trace.allGeometry.push({method,tag:this.tagName,owner:trace.inside?'observer':'caller or following frame'});
                if(trace.inside){
                  const read={method,tag:this.tagName,className:this.className};
                  trace.geometry.push(read);activeCallback.reads.push(read);
                }
                return original.apply(this,args);
              };
            }
            const height=Object.getOwnPropertyDescriptor(win.HTMLElement.prototype,'offsetHeight');
            Object.defineProperty(win.HTMLElement.prototype,'offsetHeight',{...height,get(){
              if(trace.armed)trace.allGeometry.push({method:'offsetHeight',tag:this.tagName,owner:trace.inside?'observer':'caller or following frame'});
              if(trace.inside){
                const read={method:'offsetHeight',tag:this.tagName,className:this.className};
                trace.geometry.push(read);activeCallback.reads.push(read);
              }
              return height.get.call(this);
            }});
            const Native=win.IntersectionObserver;
            win.IntersectionObserver=class extends Native{
              constructor(fn,options){super(entries=>{
                const callback={index:++trace.callbacks,reads:[],beganInsideWitness:trace.armed,endedInsideWitness:false};
                trace.callbackReads.push(callback);activeCallback=callback;
                trace.inside=true;trace.ops.push('observer begin');
                try{fn(entries);}finally{
                  callback.endedInsideWitness=trace.armed;
                  trace.inside=false;activeCallback=null;trace.ops.push('observer end');callbackDelivered();
                }
              },options);}
            };
            if(legacy){
              const lib=win.opcSeenLatest;
              win.opcSeenLatest=Object.freeze({...lib,create(...args){const tracker=lib.create(...args),copy={...tracker};delete copy.attach;return Object.freeze(copy);}});
            }
          };
          const probe=await mountConversationShell({device:'desktop',id:legacy?'u25-observer-legacy':'u25-observer',reader,storage:H.makeStorage(),onAsset:install});
          mounted.push(probe);const start=posts().length,baseline=JSON.stringify([...reader.marks]);trace.armed=true;
          await probe.dispatch({type:'open',source:data.source});await delivered;await frames(probe);
          trace.ops.push('following frame');trace.armed=false;
          trace.callerAttach=registrations.filter(entry=>entry.kind==='attach'&&entry.node.ownerDocument===probe.d).length;
          trace.markWrites=posts().length-start;trace.baselineUnchanged=JSON.stringify([...reader.marks])===baseline;
          arms.push(trace);probe.dispose();mounted.splice(mounted.indexOf(probe),1);
        }
        const inventory=reads=>reads.reduce((counts,read)=>{counts[read.method]=(counts[read.method]||0)+1;return counts;},{});
        const noNewReads=(current,compatibility)=>{
          const allowed=inventory(compatibility.reads);
          return Object.entries(inventory(current.reads)).every(([method,count])=>count<=(allowed[method]||0));
        };
        check(arms.every(trace=>trace.callbacks>0&&trace.ops.at(-1)==='following frame'&&trace.markWrites===0&&trace.baselineUnchanged&&
          trace.callbackReads.length===trace.callbacks&&trace.callbackReads.every(callback=>callback.beganInsideWitness&&callback.endedInsideWitness)&&
          trace.callbackReads.reduce((count,callback)=>count+callback.reads.length,0)===trace.geometry.length)&&
          arms[0].callbackReads.every(callback=>arms[1].callbackReads.some(compatibility=>noNewReads(callback,compatibility)))&&arms[0].callerAttach>0,
          {arms});
        evidence.registrations.push({case:'P2.8',arms});
      });
      await arm('P2.15','pages publish before a held next read and keep the last good run on failure',async check=>{
        const large=H.makeScaleFixture({source:'host-stored',rows:235,seed:'u25-progressive'});
        large.descriptor.realRole='manager';const r=H.makeReader({fixtures:[large],origin:location.origin});
        const a=await mountConversationShell({device:'desktop',id:'u25-progress',reader:r});mounted.push(a);
        await a.dispatch({type:'open',source:large.source});
        const before=a.api.conversationSnapshot(),nodes=[...a.api.state.rows.values()].map(row=>row.node);
        r.plan({id:'u25-next-page',tab:a.id,lane:'read',hold:true});
        const first=a.api.toFirst();await until(()=>[...r.pending.values()].some(p=>p.request.rule==='u25-next-page'),'next page is held');
        const held=a.api.conversationSnapshot();
        const stayed=held.modelId===before.modelId&&nodes.every(node=>node.isConnected);
        r.release('u25-next-page');await first;
        const final=a.api.conversationSnapshot();
        check(stayed&&final.coverage.lo===0&&final.order.length===235&&r.mutations.length===0,
          {before:before.order.length,held:held.order.length,after:final.order.length,coverage:final.coverage});
      });
      for(const [id,record,pattern] of [
        ['P5.36',next('Repeated answer',{kind:'result',semanticKind:'receipt',prose:{availability:'stored',hasProse:false},star:undefined,receipt:{subtype:'success'}}),/End of turn/],
        ['P5.37',null,null],['P5.38',null,/Stored body unavailable/],['P5.39',null,/\(omitted\)/]]){
        await arm(id,'typed content retains its labelled meaning',async check=>{
          if(id==='P5.37'){
            const views=[];
            for(const kind of ['system','shell','task','future-kind']){
              const e=next('Labelled '+kind,{kind,semanticKind:kind==='future-kind'?'unknown':kind,prose:{availability:'stored',hasProse:false},star:undefined});
              const row=publish(e);views.push(row.node.textContent.includes(kind)||row.facts.semanticKind===kind);
            }check(views.every(Boolean));return;
          }
          const e=record?{...record,seq:actor.api.conversationSnapshot().coverage.hi+1}:
            id==='P5.38'?next(null,{status:'response-limit',textBytes:9000000,bodyBytes:9000400,limitBytes:8388608}):
            next('Words beside omitted thinking',{thinking:[{blockIndex:0,availability:'omitted',streaming:false,text:null}]});
          const row=publish(e);
          check(pattern.test(row.node.textContent)&&(id!=='P5.38'||row.node.textContent.includes('9000400'))&&
            (id!=='P5.36'||!row.node.querySelector('.event-prose')),{text:row.node.textContent.slice(0,200)});
        });
      }
      await arm('P5.40','an unavailable C2 assistant keeps its answer role and placeholder',async check=>{
        const e=next(null,{textBytes:9000000,bodyBytes:9000000,status:'response-limit'}),row=publish(e);
        check(row.facts.display.role==='assistant'&&row.facts.prose.hasProse&&row.node.classList.contains('turn-final')&&/unavailable/i.test(row.node.textContent));
      });
      await arm('P5.25','Copy text reads current exact source while selected DOM stays old',async check=>{
        const original=HClone(actualData().events[1]),row=rowOf(actor,original);
        const selection=select(actor,row.prose),current={...original,text:'# Current row source\n\nExact **Markdown**, Unicode 🌱 and trailing space. '};
        const words=selection.toString(),{anchorNode,anchorOffset,focusNode,focusOffset}=selection;
        try{
          publish(current);
          const opened=await menu(row,'Copy text');
          if(!opened.action){check(false,{reason:'Copy text is absent from the row menu'});return;}
          const before=reader.requests.length;storage.removeItem('fixture_copied');opened.action.click();
          await until(()=>storage.getItem('fixture_copied')!==null,'row-source copy completed');
          const read=reader.requests.slice(before).some(request=>request.method==='GET'&&
            (request.query.fromSeq===String(current.seq)||request.query.ref===current.star.ref));
          const selectionWitness={words:selection.toString()===words,anchorNode:selection.anchorNode===anchorNode,
            anchorOffset:selection.anchorOffset===anchorOffset,focusNode:selection.focusNode===focusNode,focusOffset:selection.focusOffset===focusOffset};
          check(storage.getItem('fixture_copied')===current.text&&Object.values(selectionWitness).every(Boolean),
            {copied:storage.getItem('fixture_copied'),expected:current.text,rowReadObserved:read,selectionWitness,
              selectionBefore:words,selectionAfter:selection.toString(),
              offsetsBefore:[anchorOffset,focusOffset],offsetsAfter:[selection.anchorOffset,selection.focusOffset]});
        }finally{release(actor);}
      });
      await arm('P5.25','an unavailable displayed body still copies by row read, never the placeholder',async check=>{
        const text='Exact row source never mounted or saved before this action. 🌱\n';
        const unavailable=next(null,{status:'response-limit',textBytes:H.bytes(text),bodyBytes:9000000,limitBytes:8388608});
        const row=publish(unavailable);
        // The ordinary page was body-limited; the subsequent exact row read can
        // return its source. No source words enter the model or saved-copy index.
        actualData().events[unavailable.seq]={...unavailable,text,prose:{availability:'stored',hasProse:true}};
        const opened=await menu(row,'Copy text');
        if(!opened.action){check(false,{reason:'unavailable-body row has no Copy text action'});return;}
        storage.removeItem('fixture_copied');opened.action.click();
        await until(()=>storage.getItem('fixture_copied')!==null,'unavailable row copy completed');
        check(storage.getItem('fixture_copied')===text&&!storage.getItem('fixture_copied').includes('Stored body unavailable'));
      });
      await arm('P5.26','Copy for Manager remains a distinct annotated action',async check=>{
        const source=actualData().events[1],row=rowOf(actor,source),opened=await menu(row,'Copy for Manager');
        if(!opened.action){check(false,{reason:'Copy for Manager label is absent'});return;}
        storage.removeItem('fixture_copied');opened.action.click();await until(()=>storage.getItem('fixture_copied')!==null,'annotated copy completed');
        const copied=storage.getItem('fixture_copied');
        check(copied!==source.text&&copied.includes(source.star.key)&&copied.startsWith('**'),{heading:copied.split('\n')[0]});
      });
      await arm('P5.27','row Copy is not the whole saved-item reader',async check=>{
        const source=actualData().events[1],row=rowOf(actor,source),opened=await menu(row,'Copy text');
        if(!opened.action){check(false,{reason:'row Copy text prerequisite is absent'});return;}
        const saved=reader.library.bodies[reader.library.entries[source.star.key].hash].text;
        storage.removeItem('fixture_copied');opened.action.click();await until(()=>storage.getItem('fixture_copied')!==null,'row copy completed');
        check(storage.getItem('fixture_copied')===source.text&&source.text!==saved,{source:source.text,saved});
      });
      await arm('P5.25','calls, metadata and receipts do not offer Copy text',async check=>{
        const call=rowOf(actor,actualData().events[4]).calls[0],callMenu=await menu(call,'Copy text');
        callMenu.panel?.hidePopover();const observed=[!callMenu.action];
        for(const kind of ['system','task','future-kind','result']){
          const e=next('Recorded '+kind,{kind,semanticKind:kind==='result'?'receipt':kind==='future-kind'?'unknown':kind,
            prose:{availability:'stored',hasProse:false},star:undefined});
          const row=publish(e),opened=await menu(row,'Copy text');observed.push(!opened.action);opened.panel?.hidePopover();
        }
        check(observed.every(Boolean));
      });
      await arm('P5.25','a failed row read reports Copy failed and copies no placeholder',async check=>{
        const text='Unread source for the explicit row-read failure case.';
        const unavailable=next(null,{status:'response-limit',textBytes:H.bytes(text),bodyBytes:9000000,limitBytes:8388608}),row=publish(unavailable);
        actualData().events[unavailable.seq]={...unavailable,text,prose:{availability:'stored',hasProse:true}};
        const opened=await menu(row,'Copy text');
        if(!opened.action){check(false,{reason:'Copy text is absent before the failed-read arm'});return;}
        const readStart=reader.requests.length;
        reader.plan({id:'u25-copy-read-failure',tab:actor.id,lane:'read',fail:'inert row read failed'});
        storage.removeItem('fixture_copied');opened.action.click();
        await until(()=>/Copy failed/.test(d.body.textContent),'the existing Copy failure report');
        const failedRead=reader.requests.slice(readStart).find(request=>request.rule==='u25-copy-read-failure'&&
          request.tab===actor.id&&request.source===data.source&&request.method==='GET'&&request.lane==='read'&&
          request.query.fromSeq===String(unavailable.seq)&&request.error==='inert row read failed');
        check(storage.getItem('fixture_copied')===null&&/Copy failed/.test(d.body.textContent)&&!!failedRead,
          {failedReadReached:!!failedRead,expectedRow:{key:unavailable.star.key,seq:unavailable.seq,uuid:unavailable.uuid},
            failedRead:failedRead?{id:failedRead.id,source:failedRead.source,tab:failedRead.tab,query:failedRead.query,error:failedRead.error}:null});
      });
      await arm('P5.28','a delayed star keeps the exact key and ref captured before a view switch',async check=>{
        release(actor);
        const e=HClone(actualData().events[1]),row=rowOf(actor,e);
        await w.opcItemStars.set(row.starData,false);
        const before=reader.requests.length;
        reader.plan({id:'u25-held-star',tab:actor.id,path:H.ITEM_FAVORITES,match:request=>request.method==='POST',hold:true});
        row.star.click();
        await until(()=>[...reader.pending.values()].some(item=>item.request.rule==='u25-held-star'),'captured star ACK is held');
        const second=H.makeScaleFixture({source:'host-replay',rows:13,seed:'u25-other-view'});
        reader.datasets.set(second.source,second);
        await actor.dispatch({type:'open',source:second.source});
        reader.release('u25-held-star');await frames(actor);
        const requests=reader.requests.slice(before).filter(request=>request.method==='POST'&&request.path===H.ITEM_FAVORITES);
        check(requests.length===1&&requests[0].body.key===e.star.key&&requests[0].body.ref===row.starData.ref&&
          actor.api.state.session.sessionRef===second.descriptor.sessionRef,{requests:requests.map(request=>request.body)});
        await actor.dispatch({type:'open',source:data.source});
      });
      await arm('P5.29','head, end and menu use the same Reply opener and exact row',async check=>{
        if(!ownerGate('P5.29','common Reply callback prerequisite'))return;
        const e=actualData().events[1],row=rowOf(actor,e),found=instance(),before=found.calls.filter(call=>call.method==='replyOpener').length;
        const close=()=>actor.editor.d.querySelector('.opc-reply-close')?.click();
        row.reply.click();await frames(actor);close();
        row.replyEnd.click();await frames(actor);close();
        const opened=await menu(row,'↩ Reply');
        if(!opened.action){check(false,{reason:'menu Reply is absent'});return;}
        opened.action.click();await frames(actor);close();
        const calls=found.calls.filter(call=>call.method==='replyOpener').slice(before);
        check(calls.length===3&&calls.every(call=>call.row===row)&&row.starData.key===e.star.key);
      });
      const held=next('Selected old prefix',{partial:true,model:'old-model',effort:'medium',
        thinking:[{blockIndex:0,availability:'stored',streaming:false,text:'Selected old reasoning'}]});
      const heldStamp=held.star;delete held.star;
      let heldRow=publish(held),latest;
      await arm('P5.41','facts advance while selected prose remains mounted',async check=>{
        const selection=select(actor,heldRow.prose),node=heldRow.prose.firstChild;
        latest={...held,star:heldStamp,text:'Current settled reader words',partial:false,model:'new-model',effort:'high'};
        publish(latest);
        check(heldRow.facts.partial===false&&heldRow.facts.prose.source===latest.text&&
          selection.toString()===held.text&&heldRow.prose.firstChild===node);
      });
      await arm('P5.41','the whole-message reader consumes current source, not the held prefix',async check=>{
        d.getElementById('history-latest-badge').click();await frames(actor);
        const list=d.getElementById('history-rounds-list'),entry=[...list.children].find(node=>
          node.noteItem?.key===heldStamp.key||node.querySelector('.round-read')?.readKey===heldStamp.key);
        if(!entry){check(false,{reason:'the current represented row is not in the actual Rounds host'},'unreached');return;}
        entry.querySelector('.round-jump').dispatchEvent(new w.MouseEvent('contextmenu',{bubbles:true,cancelable:true}));
        await until(()=>d.getElementById('item-stars').querySelector('.opc-stars-reader'),'whole-message reader opened');
        storage.removeItem('fixture_copied');d.getElementById('item-stars').querySelector('.opc-stars-copy-saved').click();
        await until(()=>storage.getItem('fixture_copied')!==null,'whole-message reader exact Copy');
        const content=storage.getItem('fixture_copied');
        check(content===latest.text,{expected:latest.text,actual:content});
        d.body.dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
        d.getElementById('history-rounds-close').click();await frames(actor);
      });
      await arm('P5.41','row Read Aloud consumes current reader words while selected DOM stays held',async check=>{
        if(heldRow.speak.hidden){check(false,{reason:'the current settled Read Aloud control is not painted during the hold'});return;}
        const before=raSpecs.length;heldRow.speak.click();
        await until(()=>raSpecs.length>before,'actual row Read Aloud opener');
        check(raSpecs.at(-1).message===held.uuid&&raSpecs.at(-1).text===latest.text,
          {expected:latest.text,actual:raSpecs.at(-1).text});
        w.opcReadAloud.close();
      });
      await arm('P5.41','Read and next preparation reads the current held reply without marking',async check=>{
        const entries={};
        for(const row of actualData().events)if(row?.star&&row.kind==='assistant')
          entries[row.star.key]={read:row.star.key!==heldStamp.key,at:1};
        reader.marks.set('round-reads:'+data.sessionKey,{entries,revision:100});
        await actor.dispatch({type:'markRefresh'});
        const previous=rowOf(actor,actualData().events[1]),before=raSpecs.length,marks=posts().length;
        previous.speak.click();await until(()=>raSpecs.length>before,'previous actual Read Aloud opener');
        const spec=raSpecs.at(-1),adapter=spec.playlist || spec.next,prepared=await adapter?.prepare();
        check(prepared?.message===held.uuid&&prepared.text===latest.text&&posts().length===marks,
          {expected:latest.text,actual:prepared?.text,target:prepared?.message});
        w.opcReadAloud.close();
      });
      await arm('P5.43','unselected head and tools update while selected prose stays held',async check=>{
        const before=heldRow.meta?.textContent;
        const selection=w.getSelection(),words=selection.toString(),{anchorNode,anchorOffset,focusNode,focusOffset}=selection;
        latest={...latest,time:latest.time+100,model:'latest-model',effort:'xhigh'};
        publish(latest);
        const selectionWitness={words:selection.toString()===words,anchorNode:selection.anchorNode===anchorNode,
          anchorOffset:selection.anchorOffset===anchorOffset,focusNode:selection.focusNode===focusNode,focusOffset:selection.focusOffset===focusOffset};
        check(proseText(heldRow)===held.text&&heldRow.meta?.textContent!==before&&heldRow.model?.textContent.includes('latest-model')&&
          Object.values(selectionWitness).every(Boolean),
          {caption:heldRow.meta?.textContent,model:heldRow.model?.textContent,captionBefore:before,
            heldWords:held.text,proseWords:proseText(heldRow),selectionWitness,
            selectionBefore:words,selectionAfter:selection.toString(),
            offsetsBefore:[anchorOffset,focusOffset],offsetsAfter:[selection.anchorOffset,selection.focusOffset]});
      });
      await arm('P5.45','release paints only the newest selected-row version',async check=>{
        latest={...latest,text:'Newest released words'};publish(latest);release(actor);await frames(actor);
        check(rowOf(actor,held)===heldRow&&proseText(heldRow)===renderedText('Newest released words')&&!heldRow.deferred,
          {painted:proseText(heldRow),deferred:!!heldRow.deferred});
      });
      await arm('P5.42','selected thinking remains visible across the body limit until release',async check=>{
        const block=heldRow.thinking[0];block.node.open=true;await frames(actor);
        const selection=select(actor,block.body),text=selection.toString();
        if(!text){check(false,{reason:'the opened thinking block has no selectable fixture words'},'fixture failure');return;}
        const limited={...latest,text:null,textBytes:9000000,status:'response-limit',prose:{availability:'unavailable',hasProse:true},
          thinking:[{blockIndex:0,availability:'body-limit',streaming:false,text:null}]};
        publish(limited);const kept=selection.toString()===text&&block.node.isConnected&&block.body.textContent===text;
        release(actor);await frames(actor);
        check(kept&&heldRow.facts.prose.availability==='unavailable'&&/unavailable/i.test(heldRow.prose.textContent),
          {kept,availability:heldRow.facts.prose.availability,painted:proseText(heldRow)});
      });
      await arm('P5.54','background RA&S paints its current note without disturbing selected words or reading place',async check=>{
        const e=actualData().events[1],row=rowOf(actor,e),key=e.star.key;
        await actor.dispatch({type:'noteOpen',key,text:'A note refined through the inert background path.'});
        reader.plan({id:'u25-background-refine',tab:actor.id,path:'/__fixture__/refine',hold:true});
        await actor.dispatch({type:'noteRAS'});
        await until(()=>[...reader.pending.values()].some(item=>item.request.rule==='u25-background-refine'),'actual background Refine is held');
        w.focus();actor.api.setFollow(false,{byScroll:true});
        box.scrollTop+=row.prose.getBoundingClientRect().top-box.getBoundingClientRect().top;
        const selection=select(actor,row.prose),words=selection.toString(),where=row.prose.getBoundingClientRect().top,focus=d.activeElement,marks=posts().length;
        reader.release('u25-background-refine');
        await until(()=>reader.mutations.some(item=>item.kind==='item'&&item.key===key&&item.committed.note?.includes('Refined fixture note')),'background note save completed');
        await w.opcItemStars.refresh();await frames(actor);
        check(selection.toString()===words&&d.activeElement===focus&&row.prose.getBoundingClientRect().top===where&&
          row.note.textContent.includes('Refined fixture note')&&posts().length===marks,
          {where,after:row.prose.getBoundingClientRect().top,note:w.opcItemStars.noteOf(key)});
        release(actor);
      });
      await arm('P5.44','unchanged disclosure and focused tool nodes survive metadata updates',async check=>{
        const e=HClone(actualData().events[4]),row=rowOf(actor,e),call=row.calls[0],node=call.node;
        node.focus();publish({...e,time:e.time+1});
        check(row.calls[0].node===node&&d.activeElement===node&&node.isConnected);
      });
      await arm('P5.46','an old epoch highlight is not transferred to a new source',async check=>{
        const row=rowOf(actor,actualData().events[1]),old=row.node;
        old.classList.add('reveal-flash');
        reader.renew(data.source);await actor.dispatch({type:'open',source:data.source});
        check(!old.isConnected&&!d.querySelector('.reveal-flash')&&posts().length===0);
      });
      other=await mount('u25-B',storage);
      await arm('P5.48','two actual tabs converge on the exact explicit marked row',async check=>{
        const e=actualData().events[1],key=e.star.key;
        const store=w.opcMarks.kind('round-reads'),value=store.explicit(key)?.read!==true,before=posts().length;
        await store.set(key,value);await other.dispatch({type:'markRefresh'});
        check(posts().length===before+1&&posts().at(-1).body.set[key]===value&&
          other.w.opcMarks.kind('round-reads').explicit(key)?.read===value,
          {value,actual:other.w.opcMarks.kind('round-reads').explicit(key),writes:posts().slice(before).map(request=>request.body)});
      });
      for(const [id,name,mark] of [['P5.49','streaming selection then receipt',false],['P5.50','streaming selection then mark',true],['P5.51','repeated deferred updates',false]]){
        await arm(id,name,async check=>{
          const e=next('Held matrix words',{partial:true}),stamp=e.star;delete e.star;
          const row=publish(e),selection=select(actor,row.prose),node=row.prose.firstChild;
          for(const text of ['First deferred words','Latest deferred words'])publish({...e,star:stamp,text,partial:false});
          const before=posts().length;
          if(mark){
            const store=other.w.opcMarks.kind('round-reads'),key=actualData().events[1].star.key;
            await store.set(key,store.explicit(key)?.read!==true);
          }
          else publish(next('',{kind:'result',semanticKind:'receipt',prose:{availability:'stored',hasProse:false},star:undefined,receipt:{subtype:'success'}}));
          const kept=selection.toString()===e.text&&row.prose.firstChild===node&&row.facts.prose.source==='Latest deferred words';
          release(actor);
          check(kept&&proseText(row)===renderedText('Latest deferred words')&&posts().length===before+(mark?1:0),
            {kept,painted:proseText(row),writes:posts().length-before});
        });
      }
      await arm('P5.52','tools settling preserve exact call identity and focus',async check=>{
        const original=HClone(actualData().events[4]),row=rowOf(actor,original),call=row.calls[0];
        call.node.focus();publish({...original,calls:original.calls.map(item=>({...item,status:'stored',outputBytes:1234}))});
        check(row.calls[0]===call&&d.activeElement===call.node&&call.node.isConnected&&row.facts.callItems[0].callRef===original.calls[0].callRef);
      });
      await arm('P5.53','an unavailable body stays labelled through ref and metadata updates',async check=>{
        const e=next(null,{status:'response-limit',textBytes:9000000,bodyBytes:9000000}),row=publish(e),node=row.node;
        publish({...e,time:e.time+1});check(row.node===node&&/Stored body unavailable/.test(node.textContent)&&node.textContent.includes('9000000'));
      });
      await arm('P5.53','held OpenCode prose that settles empty stays visible until release',async check=>{
        const oc=H.makeScaleFixture({source:'opencode',rows:13,seed:'u25-held-opencode'});
        const e=oc.events[1];Object.assign(e,{semanticKind:'assistant',prose:{availability:'stored',hasProse:true}});
        reader.datasets.set(oc.source,oc);await actor.dispatch({type:'open',source:oc.source});
        const row=rowOf(actor,e),selection=select(actor,row.prose),words=selection.toString(),node=row.prose.firstChild;
        const empty={...e,text:'',textBytes:0,prose:{availability:'stored',hasProse:false}};
        reader.datasets.get(oc.source).events[e.seq]=empty;actor.api.reconcile([empty],'delta',oc.epoch);
        const kept=selection.toString()===words&&row.prose.firstChild===node&&row.prose.getClientRects().length>0;
        const current=row.facts.prose.hasProse===false;
        release(actor);await frames(actor);
        check(kept&&current&&row.prose.textContent!==words,{kept,current});
        await actor.dispatch({type:'open',source:data.source});
      });
      await arm('P5.66','docked Rounds keep their nodes, scroll, open state and focus',async check=>{
        const toggle=actor.editor.d.querySelector('[data-pane-toggle="rounds"]');
        if(!toggle){check(false,{reason:'actual dock toggle is absent'},'unreached');return;}
        if(toggle.getAttribute('aria-pressed')!=='true')toggle.click();
        await frames(actor);actor.api.roundsHost();await frames(actor);
        const panel=d.getElementById('history-rounds'),list=d.getElementById('history-rounds-list');
        const nodes=[...list.children];list.scrollTop=Math.min(30,list.scrollHeight-list.clientHeight);
        const top=list.scrollTop,focus=d.activeElement,parentFocus=actor.editor.d.activeElement,marks=posts().length;
        const key=actualData().events[11].star.key,target=[...list.children].find(node=>
          node.noteItem?.key===key||node.querySelector('.round-read')?.readKey===key);
        if(!target){check(false,{reason:'the addressed reply is absent from the actual dock'},'unreached');return;}
        target.querySelector('.round-jump').click();await frames(actor);
        check(toggle.getAttribute('aria-pressed')==='true'&&!panel.hidden&&nodes.length>0&&
          nodes.every((node,i)=>list.children[i]===node)&&list.scrollTop===top&&d.activeElement===focus&&
          actor.editor.d.activeElement===parentFocus&&posts().length===marks,
          {pressed:toggle.getAttribute('aria-pressed'),hidden:panel.hidden,nodes:nodes.length,
            sameNodes:nodes.every((node,i)=>list.children[i]===node),top,afterTop:list.scrollTop,
            sameFocus:d.activeElement===focus,sameParentFocus:actor.editor.d.activeElement===parentFocus,writes:posts().length-marks});
        toggle.click();await frames(actor);
      });
      for(const [id,name,renew] of [
        ['P5.55','pane handle renewal',()=>reader.restart(data.source)],
        ['P5.56','generation renewal',()=>reader.renew(data.source,{epoch:actualData().epoch,generation:actualData().descriptor.generation+1})],
        ['P5.57','epoch renewal',()=>reader.renew(data.source,{generation:actualData().descriptor.generation})]]){
        await arm(id,name+' resync keeps selected DOM, current facts and exact identity',async check=>{
          release(actor);
          const original=HClone(actualData().events[1]),row=rowOf(actor,original),node=row.node;
          w.focus();actor.api.setFollow(false,{byScroll:true});
          const selection=select(actor,row.prose),words=selection.toString(),before=posts().length,delta=actor.api.state.delta;
          const modelId=actor.api.conversationSnapshot().modelId;
          renew();
          const text='Current words after '+name+'.',current={...actualData().events[1],text,textBytes:H.bytes(text)};
          actualData().events[1]=current;
          reader.plan({id:'u25-refused-'+id,tab:actor.id,path:'/api/claude/events',status:409,
            reply:{schemaVersion:1,backend:'claude',status:'stale',error:'Inert renewal of this exact source'}});
          await actor.api.page(delta,'delta');
          await actor.api.resync();await frames(actor);
          const active=rowOf(actor,current),run=actor.api.conversationSnapshot();
          const kept=active===row&&active.node===node&&selection.toString()===words;
          const facts=active?.facts.prose.source===current.text;
          release(actor);await frames(actor);
          check(kept&&facts&&run.modelId===modelId&&run.epoch===actualData().epoch&&
            proseText(active)===renderedText(current.text)&&posts().length===before,
            {kept,facts,modelId,afterModel:run.modelId,epoch:run.epoch,expectedEpoch:actualData().epoch,
              painted:active?proseText(active):null,resyncPending:!!actor.api.conversationSnapshot().renewal});
        });
      }
      await arm('P5.58','header and end dots write the same exact round once per tap',async check=>{
        await actor.dispatch({type:'markRefresh'});const e=actualData().events[1],row=rowOf(actor,e),before=posts().length;
        if(!row.read||!row.readEnd||row.read.hidden){check(false,{reason:'captured reply dots are absent'},'unreached');return;}
        row.read.click();await frames(actor);row.readEnd.click();await frames(actor);
        const sent=posts().slice(before);
        check(sent.length===2&&sent.every(request=>request.body.session===data.sessionKey&&
          Object.keys(request.body.set).join()===e.star.key)&&row.read.textContent===row.readEnd.textContent,{sent:sent.map(request=>request.body)});
      });
      await arm('P5.59','non-command scroll, jump, Following, reload and observation write no marks',async check=>{
        const before=posts().length;box.scrollTop=0;box.dispatchEvent(new w.Event('scroll'));await frames(actor);
        await actor.dispatch({type:'show',rowId:actualData().events[1].uuid});
        actor.api.setFollow(true,{byScroll:true});await frames(actor);
        await actor.dispatch({type:'paneReset'});await frames(actor);
        check(posts().length===before);
      });
      await arm('P5.60','unavailable marks keep the last good list and controls',async check=>{
        await actor.dispatch({type:'markRefresh'});
        const store=actor.w.opcMarks.kind('round-reads'),known=JSON.stringify(store.explicit(actualData().events[1].star.key));
        reader.plan({id:'u25-marks-unavailable',tab:actor.id,path:'/api/marks/round-reads',status:503});
        await store.refresh();
        check(store.status()==='unavailable'&&JSON.stringify(store.explicit(actualData().events[1].star.key))===known&&
          [...actor.api.state.rows.values()].some(row=>row.read&&!row.read.hidden),
          {status:store.status(),known,actual:store.explicit(actualData().events[1].star.key)});
      });
      await arm('P5.61','a genuine marks-kind 404 hides controls without a mark',async check=>{
        const before=posts().length,store=actor.w.opcMarks.kind('round-reads');
        reader.plan({id:'u25-marks-gone',tab:actor.id,path:'/api/marks/round-reads',status:404});
        await store.refresh();await frames(actor);
        check(store.gone()&&[...actor.api.state.rows.values()].every(row=>!row.read||row.read.hidden)&&posts().length===before);
      });
      await arm('P5.4','disposed actual rows ignore later public paint and upsert calls',async check=>{
        if(!ownerGate('P5.4','actual dispose prerequisite'))return;
        const e=actualData().events[1],row=rowOf(actor,e),record=actor.api.conversationSnapshot().rowsById.get(row.key),owner=instance().owner;
        owner.disposeView(row);const html=row.node.outerHTML;
        owner.paintRow(row,record.rendered,record.renderedEpoch);owner.upsertRow(row,record);
        check(!row.node.isConnected&&row.node.outerHTML===html);
      });
      report('P5.68','actual integration globals and source keys remain available',
        ['opcClaudeHistory','opcSidebar','opcShowTurn','opcCurrentManager','opcDesktopView'].every(key=>!!actor.w[key])&&reader.mutations.every(item=>item.kind!=='inert-send'));
      report('P5.70','actual shell reports no unexpected loader errors',errors.length===0,{errors},'fixture failure');
    }finally{
      for(const {request} of reader.pending.values())reader.release(request.id);
      for(const a of mounted){try{a.w.opcReadAloud?.close();}finally{a.dispose();}}
      evidence.readerRequests=reader.requests.map(request=>({id:request.id,tab:request.tab,path:request.path,method:request.method,body:request.body,status:request.status}));
      window.conversationFixtureEvidence={u25:evidence,timings:window.u25PriorTimings || {}};
    }
  }

  if(scenario==='u25-acceptance'||scenario==='u25-geometry'){
    try{await u25Acceptance(scenario==='u25-geometry');}
    catch(error){checks.push({name:'U25 actual-shell fixture setup',passed:false,failureKind:'fixture failure',detail:String(error.stack || error)});}
    const result={passed:checks.filter(item=>item.passed).length,failed:checks.filter(item=>!item.passed).length,checks,...window.conversationFixtureEvidence};
    window.testResults=result;document.getElementById('results').textContent=JSON.stringify(result,null,2);
    document.body.dataset.testPassed=String(result.failed===0);return;
  }

  async function u22RenewalFaults() {
    const observed=new WeakMap();
    const clone=value=>JSON.parse(JSON.stringify(value));
    const frame=async actor=>{for(let i=0;i<2;i++)await new Promise(resolve=>actor.w.requestAnimationFrame(resolve));};
    const fixtureError=message=>{const error=Error(message);error.name='FixtureProtocolError';throw error;};
    function onAsset(w,src) {
      if(!/(?:^|\/)conversation\.js$/.test(src))return;
      const factory=w.opcConversation,watch={model:null,patches:[],open:0,close:0,resync:0};
      observed.set(w,watch);
      w.opcConversation={...factory,createConversation(...args){
        const model=factory.createConversation(...args);watch.model=model;
        model.subscribe(patch=>watch.patches.push(patch));
        const api={...model,open(...values){watch.open++;return model.open(...values);},
          close(...values){watch.close++;return model.close(...values);}};
        if(typeof model.resync==='function')api.resync=(...values)=>{watch.resync++;return model.resync(...values);};
        return api;
      }};
    }
    function sample(source,rows=1290,prepare) {
      const value=H.makeScaleFixture({source,rows,seed:'u22-real-frame-acceptance-v1'});
      for(const event of value.events) {
        if(source==='history'){event.aliases=[event.uuid];event.uuid='h_bbbbbbbbbbbb_'+event.seq;}
        event.rowId=event.uuid;event.recordRef='u22_wire_'+source.replaceAll('-','_')+'_'+event.seq;
      }
      prepare?.(value);return value;
    }
    async function setup(context,{source='host-stored',rows=1290,prepare,reader,storage,full=true,notes=false}={}) {
      const input=sample(source,rows,prepare);
      const library=notes?await H.makeLibraryFixture({count:8,fixture:input}):undefined;
      const wire=reader || H.makeReader({fixtures:[input],origin:location.origin,...(library?{library}:{})});
      const ancillary=[],transforms=[],nativeActor=wire.actor.bind(wire);
      if(!reader)wire.actor=(host,tab)=>{
        const transport=nativeActor(host,tab);
        return {fetch:async(input,options={})=>{
          const url=new URL(String(input),location.origin);
          // Explicitly unavailable ancillary fixtures, never a catch-all route.
          if(['/api/program-cards/progress','/api/history/trimmed'].includes(url.pathname)) {
            ancillary.push({host,tab,path:url.pathname,query:Object.fromEntries(url.searchParams),method:options.method || 'GET',status:404});
            return new Response(JSON.stringify({schemaVersion:1,status:'missing',error:'Fixture endpoint is unavailable'}),{status:404});
          }
          if((options.method || 'GET').toUpperCase()==='GET'&&
            ['/api/backup/status','/api/standing-agents','/api/read-aloud/settings'].includes(url.pathname)) {
            ancillary.push({host,tab,path:url.pathname,query:Object.fromEntries(url.searchParams),method:'GET',status:503});
            return new Response(JSON.stringify({schemaVersion:1,available:false,status:'unavailable',
              error:'Fixture ancillary endpoint is unavailable'}),{status:503});
          }
          const response=await transport.fetch(input,options),body=await response.text();
          let reply;try{reply=JSON.parse(body);}catch(_){return new Response(body,{status:response.status});}
          for(const transform of transforms){const changed=transform({path:url.pathname,query:Object.fromEntries(url.searchParams)},reply);if(changed!==undefined)reply=changed;}
          return new Response(JSON.stringify(reply),{status:response.status});
        }};
      };
      const settings={refine_provider:'openrouter',refine_openrouter_api_key:'inert',refine_openrouter_model:'anthropic/claude-opus-5.5'};
      const actor=await mountConversationShell({device:'desktop',id:'u22-'+context.id+'-'+context.actors.length,
        reader:wire,storage:storage || H.makeStorage(settings),onAsset});
      context.actors.push(actor);context.readers.add(wire);
      const f={actor,wire,data:wire.datasets.get(source),source,ancillary,transforms,watch:observed.get(actor.w),
        fixtureSha256:await H.hashFixture(input),box:actor.d.getElementById('history-viewport'),
        path:'/api/'+(source==='host-stored'||source==='host-replay'?'claude':source)+'/events'};
      context.fixtures.push(f);
      await actor.dispatch({type:'open',source});
      if(full){await actor.api.toFirst();await actor.api.latest();}
      actor.api.setFollow(false,{byScroll:true});await frame(actor);
      valid(f);
      if(full&&actor.api.conversationSnapshot().order.length!==rows)fixtureError('The actual frame did not prepare the declared full resident load');
      return f;
    }
    function valid(f) {
      const bad=f.wire.requests.filter(request=>/FixtureProtocolError|unmodelled fixture route/.test(request.error || ''));
      if(bad.length)fixtureError('An unmodelled fixture route was reached: '+bad.map(request=>request.path).join(', '));
      const uncaught=errors.filter(error=>error.tab===f.actor.id);
      if(uncaught.length)fixtureError('The actual frame reported an uncaught loader or fixture error: '+JSON.stringify(uncaught));
    }
    function capture(f) {
      const run=f.actor.api.conversationSnapshot(),watch=f.watch;
      return {actor:f.actor.id,modelId:run.modelId,viewId:run.viewId,coverage:clone(run.coverage),follow:clone(run.follow),
        requestAt:f.wire.requests.length,patchAt:watch.patches.length,open:watch.open,close:watch.close,
        rows:Array.from(run.order,key=>{const row=run.rowsById.get(key);return {key,rowId:row.event.rowId,seq:row.seq,
          node:f.actor.api.state.rows.get(key)?.node};})};
    }
    function evidence(f,before) {
      const run=f.actor.api.conversationSnapshot();
      return {actor:f.actor.id,fixtureSha256:f.fixtureSha256,modelId:run.modelId,viewId:run.viewId,coverage:clone(run.coverage),follow:clone(run.follow),
        originalRows:before.rows.length,residentRows:run.order.length,
        survivingNodes:before.rows.filter(row=>{const current=run.rowsById.get(row.key);
          return current?.event.rowId===row.rowId&&f.actor.api.state.rows.get(row.key)?.node===row.node&&row.node.isConnected;}).length,
        calls:{open:f.watch.open-before.open,close:f.watch.close-before.close},
        requests:f.wire.requests.slice(before.requestAt).map(request=>({path:request.path,query:request.query,method:request.method,
          status:request.status,error:request.error,rule:request.rule})),
        keys:before.rows.map(row=>({key:row.key,rowId:row.rowId,nodeId:nodeId(row.node)}))};
    }
    function survivors(f,before,removed=[]) {
      const run=f.actor.api.conversationSnapshot(),gone=new Set(removed);
      return run.modelId===before.modelId&&run.viewId===before.viewId&&before.rows.filter(row=>!gone.has(row.rowId)).every(row=>{
        const current=run.rowsById.get(row.key);
        return current&&current.event.rowId===row.rowId&&f.actor.api.state.rows.get(row.key)?.node===row.node&&row.node.isConnected;
      });
    }
    function negatives(f,before) {
      return f.watch.open===before.open&&f.watch.close===before.close&&
        !f.watch.patches.slice(before.patchAt).some(patch=>patch.phase==='close'||patch.remove.some(row=>row.reason==='close'))&&
        f.wire.requests.slice(before.requestAt).filter(request=>request.path===f.path&&request.status===200)
          .every(request=>request.query.fromSeq!==undefined||request.query.cursor);
    }
    function renew(f,change,{generation}={}) {
      f.wire.renew(f.source,{generation});
      const d=f.data.descriptor;
      if(d.backend==='claude'){d.sessionRef+='_fresh';d.scopeRef+='_fresh';d.scopes=[{label:'main',scopeRef:d.scopeRef}];}
      change?.(f.data.events);
      f.data.events.forEach((event,seq)=>{event.seq=seq;event.recordRef='u22_fresh_'+f.data.revision+'_'+seq;});
    }
    const pending=(f,id)=>[...f.wire.pending.values()].find(value=>value.request.rule===id);
    async function start(f,plan) {
      f.wire.plan({id:'u22-initial-gap',path:f.path,tab:f.actor.id,status:409,
        reply:{schemaVersion:1,backend:f.data.descriptor.backend,status:'stale-epoch',error:'Fixture service handles were reissued'}});
      plan?.();
      await f.actor.api.page(f.actor.api.state.delta || {fromSeq:f.actor.api.conversationSnapshot().coverage.lo},'delta');
      Promise.resolve(f.actor.api.resync()).catch(error=>errors.push({tab:f.actor.id,error:String(error)}));
    }
    async function complete(f) {
      await until(()=>{valid(f);const run=f.actor.api.conversationSnapshot();return !run.loading&&run.epoch===f.data.epoch&&
        (!Object.hasOwn(run,'renewal')||run.renewal===null);},'the actual frame renewal');
      await frame(f.actor);valid(f);
    }
    const row=(f,id)=>{const run=f.actor.api.conversationSnapshot(),record=Array.from(run.rowsById.values()).find(record=>record.event.rowId===id);
      return record?f.actor.api.state.rows.get(record.key):null;};
    function textPoint(f,id) {
      const view=row(f,id),body=view?.prose;
      if(!body?.isConnected)return null;
      const walker=f.actor.d.createTreeWalker(body,f.actor.w.NodeFilter.SHOW_TEXT);
      let text;while((text=walker.nextNode()))if(text.textContent.trim())break;
      if(!text)return null;
      const range=f.actor.d.createRange();range.setStart(text,0);range.setEnd(text,Math.min(1,text.length));
      const bounds=range.getBoundingClientRect(),box=f.box.getBoundingClientRect();
      return {rowId:id,part:text.textContent,offset:0,y:bounds.top-box.top,height:bounds.height,
        visible:bounds.height>0&&bounds.bottom>box.top&&bounds.top<box.bottom};
    }
    async function place(f,id) {
      f.actor.api.setFollow(false,{byScroll:true});
      f.actor.frame.scrollIntoView({block:'start'});
      const view=row(f,id);if(!view?.node.isConnected)fixtureError('The declared semantic row is not mounted');
      view.node.scrollIntoView({block:'center'});
      await frame(f.actor);
      await until(()=>view.prose?.textContent.trim(),'the actual lazy reading body');
      const point=textPoint(f,id);if(!point)fixtureError('The declared semantic reading part is not painted');
      f.box.dispatchEvent(new f.actor.w.WheelEvent('wheel',{deltaY:1,bubbles:true}));
      f.box.scrollTop+=point.y-f.box.clientHeight/2;
      f.box.dispatchEvent(new f.actor.w.Event('scroll'));
      await frame(f.actor);
      const placed=textPoint(f,id);if(!placed?.visible)fixtureError('The actual semantic reading line is not visible before renewal');
      return placed;
    }
    function effects(f) {
      const s=f.actor.snapshot(),entries=s.storage.entries;
      return {target:s.target,draftText:s.draftText,draftRecords:s.draftRecords,
        protectedStorage:Object.fromEntries(Object.entries(entries).filter(([key])=>/journal|draft|original|last.?sent/i.test(key))),
        marks:clone([...f.wire.marks]),notes:clone(f.wire.library.entries)};
    }
    const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
    async function arm(id,title,body) {
      const context={id,actors:[],readers:new Set(),fixtures:[],oracles:[]};
      const entry={id,name:'U22-'+id+' · '+title,status:'running',startedMs:performance.now(),oracles:context.oracles};
      u22Evidence.push(entry);
      const report=(name,passed,detail,kind='behavioral red')=>{
        const result={name:entry.name+' · '+name,passed:!!passed,...(detail===undefined?{}:{detail}),...(!passed?{failureKind:kind}:{})};
        checks.push(result);context.oracles.push(result);return !!passed;
      };
      try{await body(context,report);for(const f of context.fixtures)valid(f);
        entry.status=context.oracles.every(result=>result.passed)?'preserved behavior passed':'behavioral red';
      }catch(error){entry.status='fixture failure';report('fixture boundary',false,String(error.stack || error),'fixture failure');}
      finally {
        entry.finishedMs=performance.now();
        for(const f of context.fixtures)if(f.before)entry[f.actor.id]=evidence(f,f.before);
        for(const wire of context.readers)for(const {request} of [...wire.pending.values()])wire.release(request.id,{fail:'Fixture cleanup'});
        for(const actor of context.actors)actor.dispose();
        window.conversationFixtureEvidence={...(window.conversationFixtureEvidence || {}),u22Renewal:u22Evidence};
      }
    }
    async function ordinary(id,title,{source='host-stored',index=110,first=false,change,prepare,representation=false}={}) {
      await arm(id,title,async(context,report)=>{
        const f=await setup(context,{source,prepare});
        if(first){await f.actor.api.toFirst();await frame(f.actor);}
        const idBefore=f.data.events[index].rowId;
        if(first)await until(()=>textPoint(f,idBefore)?.visible,'the actual First reading part');
        const point=first?textPoint(f,idBefore):await place(f,idBefore);
        if(!point?.visible)fixtureError('The original reading part is not visible');
        if(id==='A41')f.actor.api.setFollow(false,{byScroll:true});
        const before=f.before=capture(f);
        renew(f,change,{generation:representation?2:undefined});
        if(representation)f.transforms.push((request,reply)=>request.path===f.path&&reply.events?{...reply,rowSource:'fallback'}:undefined);
        if(id==='A41'){
          const follow=f.actor.api.conversationSnapshot().follow;
          report('Following is paused immediately before the gap',follow.on===false&&follow.paused===true,{follow},'fixture failure');
        }
        await start(f);await complete(f);
        report('every surviving model key and actual mounted node remains',survivors(f,before),evidence(f,before));
        report('there is no close open reset or newest-page read',negatives(f,before));
        const after=textPoint(f,idBefore);
        report('the same unchanged semantic line keeps its whole-pixel position',!!after&&after.part===point.part&&Math.abs(after.y-point.y)<=1,
          {before:point,after},after?'behavioral red':'unreached');
        report('Following remains paused',f.actor.api.conversationSnapshot().follow.on===false);
      });
    }
    const swap=events=>{[events[41],events[42]]=[events[42],events[41]];};
    await arm('A31','a newer reading scroll is not undone by renewal',async(context,report)=>{
      const f=await setup(context),early=await place(f,f.data.events[110].rowId),before=f.before=capture(f);
      renew(f,swap);
      await start(f,()=>f.wire.plan({id:'u22-held-scroll',tab:f.actor.id,path:f.path,match:request=>request.query.fromSeq!==undefined,hold:true,ignoreAbort:true}));
      await until(()=>pending(f,'u22-held-scroll'),'the old repair page is held');
      const chosen=await place(f,f.data.events[611].rowId);
      if(chosen.rowId===early.rowId)fixtureError('The newer scroll must choose another semantic part');
      f.wire.release('u22-held-scroll');await complete(f);
      report('the original loaded survivor set stays mounted',survivors(f,before),evidence(f,before));
      const after=textPoint(f,chosen.rowId);
      report('the newer semantic line stays on its actual pixel',!!after&&after.part===chosen.part&&Math.abs(after.y-chosen.y)<=1,
        {chosen,after},after?'behavioral red':'unreached');
      report('the newer reading pause is not overwritten',!f.actor.api.conversationSnapshot().follow.on&&negatives(f,before));
    });
    await arm('A38','pure renewal makes no mark journal draft process provider or Send action',async(context,report)=>{
      const f=await setup(context);
      await f.actor.dispatch({type:'chooseManager'});await frame(f.actor);
      await f.actor.dispatch({type:'draft',text:'Exact unsent words during a read-only renewal'});
      await until(()=>{
        const active=f.actor.editor.w.eval('drafts.activeId()'),record=f.actor.snapshot().draftRecords.find(record=>record.id===active);
        let witness;try{witness=JSON.parse(f.actor.storage.getItem('pane_manager_draft_v1') || 'null');}catch(_){return false;}
        return record?.text==='Exact unsent words during a read-only renewal'&&
          f.actor.storage.getItem('pane_draft')===record.text&&witness?.page===record.owner;
      },'the deliberately typed draft has completed its ordinary compatibility autosave');
      const before=f.before=capture(f),owned=effects(f),at=f.wire.mutations.length;
      renew(f);await start(f);await complete(f);
      const afterEffects=effects(f);
      report('the actual composer target drafts originals journals marks and notes are unchanged',same(afterEffects,owned),
        {before:owned,after:afterEffects});
      report('the interval contains only GET reads and no action command',f.wire.mutations.length===at&&
        [...f.wire.requests.slice(before.requestAt),...f.ancillary].every(request=>request.method==='GET')&&
        !f.wire.requests.slice(before.requestAt).some(request=>/\/(?:send|control|interrupt|launch|reconnect|target)$/.test(request.path)||request.path==='/__fixture__/refine'));
      report('matching renewal retains every mounted row',survivors(f,before)&&negatives(f,before),evidence(f,before));
    });
    await ordinary('A39','an anchor more than 500 rows above the tail keeps its line',{change:events=>events.splice(41,0,
      {...clone(events[41]),rowId:'u22_early_insert',uuid:'u22_early_insert',aliases:[]})});
    await ordinary('A40','a middle reading part survives a host representation and generation renewal',{index:611,change:swap,representation:true});
    await ordinary('A41','a paused newest row stays paused through OpenCode topology renewal',{source:'opencode',index:1289,change:swap,
      prepare:value=>Object.assign(value.events[1289],{kind:'assistant',isMeta:false,receipt:null,text:'The newest genuine fixture reply.',
        textBytes:H.bytes('The newest genuine fixture reply.')})});
    await ordinary('A42','First stays at its first semantic part through a History epoch remap',{source:'history',index:0,first:true,change:swap});
    await arm('A43','Following remains pinned while matching renewal and tail growth complete',async(context,report)=>{
      const f=await setup(context);await f.actor.api.latest();await frame(f.actor);
      const before=f.before=capture(f);renew(f);
      let pages=0,metadata=null;
      f.transforms.push((request,reply)=>{
        if(metadata===null&&!request.query.lean&&!request.query.targetRef&&request.path===f.path&&reply.events?.at(-1)?.seq===1289) {
          metadata=reply.deltaCursor;
          if(!metadata)fixtureError('The matching tail must supply a real issued metadata cursor');
          return {...reply,hasMore:true,rowsAhead:false,nextCursor:metadata};
        }
      });
      await start(f,()=>f.wire.plan({id:'u22-follow-final',tab:f.actor.id,path:f.path,
        match:request=>!request.query.lean&&++pages===13,hold:true,ignoreAbort:true}));
      await until(()=>pending(f,'u22-follow-final'),'the final matching Following repair page is held');
      report('the full original run remains readable while the page is held',survivors(f,before));
      f.wire.release('u22-follow-final');await complete(f);
      await f.actor.api.latest();
      report('the actual metadata continuation is drained before the next row',!!metadata&&
        f.wire.requests.slice(before.requestAt).some(request=>request.query.cursor===metadata),
        {metadata,cursorReads:f.wire.requests.slice(before.requestAt).filter(request=>request.query.cursor).map(request=>request.query.cursor)});
      const appended={...clone(f.data.events[1281]),seq:1290,rowId:'u22_follow_arrival',uuid:'u22_follow_arrival',
        recordRef:'u22_follow_arrival_ref',text:'A genuine row after the matching renewal.'};
      appended.textBytes=H.bytes(appended.text);
      appended.star={...appended.star,key:'item:'+f.data.sessionKey+'@u22_follow_arrival'};
      f.data.events.push(appended);
      await f.actor.api.page(f.actor.api.state.delta,'delta');await frame(f.actor);
      report('Following accepts the actual next row without a tail reopen',survivors(f,before)&&negatives(f,before)&&
        !!row(f,appended.rowId)&&f.actor.api.conversationSnapshot().follow.on,evidence(f,before));
      report('the actual viewport stays pinned to its last pixel',Math.abs(f.box.scrollHeight-f.box.scrollTop-f.box.clientHeight)<=1,
        {top:f.box.scrollTop,height:f.box.scrollHeight,clientHeight:f.box.clientHeight});
    });
    await arm('A44','a proven removed anchor moves to its surviving semantic neighbour',async(context,report)=>{
      const f=await setup(context);await f.actor.api.toFirst();await frame(f.actor);
      const before=f.before=capture(f),removed=f.data.events[0].rowId,neighbour=f.data.events[1].rowId;
      renew(f,events=>events.splice(0,1));await start(f);await complete(f);
      report('only the proven removed row leaves and every other node survives',survivors(f,before,[removed])&&!row(f,removed),evidence(f,before));
      report('the removal is published as sourceRemoved',f.watch.patches.slice(before.patchAt).flatMap(patch=>patch.remove)
        .some(value=>value.rowId===before.rows[0].key&&value.reason==='sourceRemoved'));
      const point=textPoint(f,neighbour);
      report('the unique next semantic neighbour is visibly anchored',!!point?.visible,{neighbour,point},point?'behavioral red':'unreached');
      report('the reading pause stays off Following',!f.actor.api.conversationSnapshot().follow.on&&negatives(f,before));
    });
    for(const remap of [false,true])await arm('A45','two desktop tabs renew independently without crossing their loads · '+(remap?'remap':'matching control'),async(context,report)=>{
      const a=await setup(context,{rows:531}),b=await setup(context,{rows:531,reader:a.wire});
      await place(a,a.data.events[111].rowId);await place(b,b.data.events[311].rowId);
      a.before=capture(a);b.before=capture(b);
      renew(a,remap?swap:null);
      a.wire.plan({id:'u22-tab-A-held',tab:a.actor.id,path:a.path,match:request=>request.query.fromSeq!==undefined,hold:true,ignoreAbort:true});
      await start(a);await until(()=>pending(a,'u22-tab-A-held'),'tab A is held while B renews');
      await start(b);await complete(b);
      const bFacts={viewId:b.actor.api.conversationSnapshot().viewId,epoch:b.actor.api.conversationSnapshot().epoch,
        target:b.actor.snapshot().target,draft:b.actor.snapshot().draftText};
      a.wire.release('u22-tab-A-held');await complete(a);
      report('both independent model identities and complete node sets survive',a.watch.model!==b.watch.model&&
        survivors(a,a.before)&&survivors(b,b.before)&&negatives(a,a.before)&&negatives(b,b.before),
        {a:evidence(a,a.before),b:evidence(b,b.before)});
      report('A late reply replaces no B view epoch target or draft',same(bFacts,{viewId:b.actor.api.conversationSnapshot().viewId,
        epoch:b.actor.api.conversationSnapshot().epoch,target:b.actor.snapshot().target,draft:b.actor.snapshot().draftText}));
    });
    await arm('A46','independent host transports cannot exchange renewal facts',async(context,report)=>{
      const a=await setup(context,{rows:531}),b=await setup(context,{rows:531,prepare:value=>{
        const oldKey=value.sessionKey;
        value.descriptor.uuid='55555555-5555-4555-8555-555555555555';value.descriptor.executionId='cc-'+value.descriptor.uuid;
        value.sessionKey='claude:'+value.descriptor.executionId;
        value.viewId=value.source+':'+value.sessionKey;
        for(const event of value.events)for(const holder of [event,...event.calls])
          if(holder.star)holder.star.key=holder.star.key.replace(oldKey,value.sessionKey);
        value.descriptor.sessionRef='u22_second_host';value.descriptor.scopeRef='u22_second_host_scope';
        value.descriptor.scopes=[{label:'main',scopeRef:value.descriptor.scopeRef}];
      }});
      a.before=capture(a);b.before=capture(b);
      renew(b,null,{generation:3});
      b.wire.plan({id:'u22-host-B-held',tab:b.actor.id,path:b.path,match:request=>request.query.fromSeq!==undefined,hold:true,ignoreAbort:true});
      await start(b);await until(()=>pending(b,'u22-host-B-held'),'the second host read is held');
      // Invalidate A only when its intended stale-epoch response can be armed in the same task.
      // Otherwise A's real poll can see an unmodelled missing handle while we await B's held read.
      renew(a,null,{generation:2});
      await start(a);await complete(a);b.wire.release('u22-host-B-held');await complete(b);
      report('each actual model retains only its own nodes binding and epoch',survivors(a,a.before)&&survivors(b,b.before)&&
        a.actor.api.conversationSnapshot().binding.sessionRef===a.data.descriptor.sessionRef&&
        b.actor.api.conversationSnapshot().binding.sessionRef===b.data.descriptor.sessionRef&&a.wire!==b.wire,
        {a:evidence(a,a.before),b:evidence(b,b.before)});
    });
    await arm('A47','an existing background note save survives renewal without extra actions',async(context,report)=>{
      const f=await setup(context,{rows:531,notes:true}),key=Object.keys(f.wire.library.entries)[1];
      await f.actor.dispatch({type:'draft',text:'Unrelated exact dictation while the owned note refines'});
      await f.actor.dispatch({type:'noteOpen',key,text:'An owned note awaiting its inert Refine'});
      f.wire.plan({id:'u22-owned-refine',path:'/__fixture__/refine',tab:f.actor.id,hold:true});
      await f.actor.dispatch({type:'noteRAS'});
      await until(()=>pending(f,'u22-owned-refine'),'the actual note editor has a held inert Refine');
      const before=f.before=capture(f),draft=f.actor.snapshot().draftText,target=f.actor.snapshot().target,at=f.wire.mutations.length;
      renew(f);await start(f);await complete(f);f.wire.release('u22-owned-refine');
      await until(()=>f.wire.library.entries[key].note==='Refined fixture note — complete inert response.','the captured note saves through its ordinary setter');
      const mutations=f.wire.mutations.slice(at);
      report('only the already requested owned note saves once',mutations.length===1&&mutations[0].kind==='item'&&mutations[0].key===key&&
        f.wire.requests.filter(request=>request.path==='/__fixture__/refine').length===1);
      report('renewal leaves the unrelated draft target marks and loaded nodes alone',f.actor.snapshot().draftText===draft&&
        same(f.actor.snapshot().target,target)&&survivors(f,before)&&negatives(f,before)&&
        !mutations.some(mutation=>mutation.kind==='round-reads'),evidence(f,before));
    });
    for(const hold of ['selected words','focused control and disclosure'])await arm('A48','existing selected words and focused controls survive remapping · '+hold,async(context,report)=>{
      const f=await setup(context),event=f.data.events[hold==='selected words'?111:114],view=row(f,event.rowId);
      await place(f,f.data.events[111].rowId);
      let selected,words,anchor,offset,control,disclosure;
      if(hold==='selected words'){
        f.actor.w.focus();const range=f.actor.d.createRange();range.selectNodeContents(view.prose);
        selected=f.actor.w.getSelection();selected.removeAllRanges();selected.addRange(range);
        words=selected.toString();anchor=selected.anchorNode;offset=selected.anchorOffset;
        if(!words)fixtureError('The selected-words fixture must hold a real native text selection');
      }else{
        control=view.calls[0]?.node;disclosure=row(f,f.data.events[112].rowId)?.thinking[0]?.node;
        if(!control||!disclosure)fixtureError('The actual focused tool and disclosure controls must exist');
        disclosure.open=true;control.focus();
        if(f.actor.d.activeElement!==control)fixtureError('The actual tool control did not receive focus');
      }
      const before=f.before=capture(f);
      renew(f,events=>{swap(events);if(hold==='selected words'){events[111].text='Current words after the held-row remap.';
          events[111].textBytes=H.bytes(events[111].text);}
        else events[114].calls[0].outputBytes++;});
      await start(f);await complete(f);
      report('every surviving row keeps its actual node through the remap',survivors(f,before)&&negatives(f,before),evidence(f,before));
      if(selected){
        report('the selected native words and exact selection endpoints remain',selected.toString()===words&&selected.anchorNode===anchor&&selected.anchorOffset===offset);
        const current=row(f,event.rowId);
        report('current facts are readable while old selected words are held',current?.facts.prose.source==='Current words after the held-row remap.',
          undefined,current?'behavioral red':'unreached');
        selected.removeAllRanges();f.actor.api.flushRepaints();await frame(f.actor);
        report('release paints the current source words',!!current?.prose.textContent.includes('Current words after the held-row remap.'),
          undefined,current?'behavioral red':'unreached');
      }else report('the surviving focused tool and open disclosure stay mounted',f.actor.d.activeElement===control&&control.isConnected&&disclosure.isConnected&&disclosure.open);
    });
    await arm('A49','several rows sharing one item key keep their own identities during renewal',async(context,report)=>{
      let key;
      const f=await setup(context,{source:'history',prepare:value=>{
        key='item:'+value.sessionKey+'@native_shared_message';
        for(const event of value.events.slice(41,44)){event.aliases=['native_shared_message'];event.star={...event.star,key};}
      }}),before=f.before=capture(f);
      const first=f.watch.model.lookupItem(key).key;
      renew(f,events=>events.splice(40,0,{...clone(events[40]),rowId:'u22_item_insert',uuid:'u22_item_insert',aliases:[]}));
      await start(f);await complete(f);
      report('all split parts keep distinct model keys and actual nodes',survivors(f,before)&&negatives(f,before),evidence(f,before));
      report('item lookup still reaches its earliest resident carrier',f.watch.model.lookupItem(key)?.key===first);
      report('renewal writes no mark or permanent key',f.wire.mutations.length===0);
    });
  }
  if(scenario==='faults')await u22RenewalFaults();

  try{
    check('fixture origin is ephemeral loopback, never production',/^http:\/\/(?:127\.0\.0\.1|localhost):\d+$/.test(location.origin)&&!['9911','9899'].includes(location.port));
    const manifest=await(await fetch('fixtures/conversation/manifest.json')).json(),traceFile=await(await fetch('fixtures/conversation/traces.json')).json();
    if(scenario==='u19-stars-scale'){
      await measureKeyedStars();
    }else if(scenario==='double-tap'){
      window.conversationFixtureEvidence=await checkMessageDoubleTap();
    }else if(scenario==='window-scale'){
      await measureConversationWindow();
    }else if(scenario==='baseline'){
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
      const residentShow=desktop.snapshot(),target=residentShow.rows.find(row=>row.kind==='assistant'&&row.sourceText);
      const showStart=reader.requests.length;
      await desktop.dispatch({type:'show',rowId:target.rowId});
      const showRequests=reader.requests.slice(showStart).filter(request=>request.tab===desktop.id);
      const shown=desktop.snapshot();
      check('U21 desktop resident positional Show flashes its exact row without reading or writing marks',
        shown.rows.some(row=>row.rowId===target.rowId&&row.flash)&&
        residentShow.rows.every(row=>shown.rows.some(next=>next.rowId===row.rowId))&&
        !showRequests.some(request=>request.lane==='read'||request.method==='POST'&&request.path.startsWith('/api/marks')));
      for(const actor of actors)reader.plan({id:'short-'+actor.id,lane:'read',tab:actor.id,short:7,partial:true});
      await drive([{type:'first'}]);
      observations.push({matrix:'short-partial-pages',snapshots:actors.map(a=>a.snapshot())});
      check('actual presenters consumed scheduled byte-short/partial page envelopes',actors.every(a=>reader.requests.some(r=>r.rule==='short-'+a.id&&r.reply.events.length===7&&r.reply.status==='indexing')));
      await drive([{type:'open',source:'host-stored'}]);
      // U11 independent-storage target proof, [ap:V3LNJI]: two real phone inputs
      // share the fixture server and Manager, not a writable same-origin words
      // owner. Native ownership/take-back is proved separately under R2.
      // The transport above now carries the real /api/claude/context and the pinned events targetInfo wire,
      // so these run the shipped phoneRefine/phoneRefineAndSend end to end with an inert provider.
      window.conversationFixtureEvidence.phase='faults:u11-two-tabs';
      const independentSeed=Object.fromEntries(Object.entries(phone.storage.snapshot().entries).filter(([key])=>key!=='pane_composer_v1'));
      const phoneBStorage=H.makeStorage(independentSeed),readKeys={A:new Set(),B:new Set()},aWritesAt=phone.storage.log.length;
      const originalAGet=phone.w.localStorage.getItem,originalBGet=phoneBStorage.getItem;
      phone.w.localStorage.getItem=key=>{readKeys.A.add(String(key));return originalAGet.call(phone.w.localStorage,key);};
      phoneBStorage.getItem=key=>{readKeys.B.add(String(key));return originalBGet.call(phoneBStorage,key);};
      const phoneB=await mountConversationShell({device:'phone',id:'phone-B',reader,storage:phoneBStorage});
      const pinReads=tab=>reader.requests.filter(r=>r.tab===tab&&r.method==='GET'&&r.path==='/api/claude/events'&&r.query.targetRef&&r.query.leafRef);
      const sendsOf=tab=>reader.requests.filter(r=>r.tab===tab&&r.method==='POST'&&r.path==='/api/claude/send');
      const phoneCore=actor=>actor.w.opcComposer.get();
      const activeDraft=(actor,id=phoneCore(actor).state().shown.main)=>phoneCore(actor).state().pills[id];
      const savedPhonePill=(actor,id)=>JSON.parse(actor.w.localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p=>p.id===id);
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
      const backgroundDraft=phone.snapshot().draftText;
      await desktop.dispatch({type:'first',source:'host-stored'});
      check('U21 a desktop First can land while the other actor’s RA&S remains held and keeps its words',
        desktop.snapshot().coverage.lo===0&&phone.snapshot().draftText===backgroundDraft&&
        [...reader.pending.values()].some(p=>p.request.rule==='u11-provider-i')&&sendsOf(phone.id).length===0);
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
      const reconnectPill=activeDraft(phone).id;
      reader.plan({id:'u11-provider-ii',path:'/__fixture__/refine',tab:phone.id,hold:true});
      const rasA2=phone.api.refineSend('refine');
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-provider-ii'),'(ii) tab A provider held');
      await phoneB.dispatch({type:'draft',text:'Tab B reconnect words'});
      await phoneB.dispatch({type:'send'});
      reader.renew('host-stored',{generation:2});
      reader.release('u11-provider-ii');
      await rasA2;await phoneCore(phone).settled();await sleep(200);
      const parkedOverReconnect=activeDraft(phone,reconnectPill);
      check('(ii) another tab reconnecting the generation: A not applied, RA&S sends nothing, words and original kept',
        sendsOf(phone.id).length===1&&savedPhonePill(phone,reconnectPill).text==='Tab A words over a reconnect'&&
        parkedOverReconnect.text==='Tab A words over a reconnect'&&
        parkedOverReconnect.phase==='writing'&&!('alt' in parkedOverReconnect)&&!!parkedOverReconnect.note&&
        pinReads(phone.id).at(-1).status===409);
      // (iii) Each tab keeps its own selection and draft through the other's Refine.
      await phone.dispatch({type:'inventory'});
      await until(()=>phone.api.state.target?.generation===2,'(iii) A rebound to the current generation');
      await phone.dispatch({type:'draft',text:'A refining while B untouched'});
      const appliedPill=activeDraft(phone).id;
      reader.plan({id:'u11-provider-iii',path:'/__fixture__/refine',tab:phone.id,hold:true});
      const refineA3=phone.api.refine();
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-provider-iii'),'(iii) A provider held');
      const bBefore={selected:phoneB.api.state.selected,active:phoneCore(phoneB).state().shown.main,
        text:activeDraft(phoneB)?.text ?? null,box:phoneB.snapshot().draftText,sends:sendsOf(phoneB.id).length};
      reader.release('u11-provider-iii');
      const appliedThree=await refineA3;await phoneCore(phone).settled();
      const bAfter={selected:phoneB.api.state.selected,active:phoneCore(phoneB).state().shown.main,
        text:activeDraft(phoneB)?.text ?? null,box:phoneB.snapshot().draftText,sends:sendsOf(phoneB.id).length};
      check('(iii) through the other tab’s Refine a tab keeps its own selection, active draft and box ['+
        JSON.stringify([appliedThree,bBefore,bAfter])+']',
        activeDraft(phone,appliedPill).text==='Refined fixture note — complete inert response.'&&
        activeDraft(phone,appliedPill).undo==='A refining while B untouched'&&JSON.stringify(bBefore)===JSON.stringify(bAfter));
      // Pane reset during the pin read: hold checkpoint 2, restart the fixture host, answer the way the
      // restarted server answers an old handle (the real 409 body), then rebind through the list and Refine fresh.
      window.conversationFixtureEvidence.phase='faults:u11-pane-reset';
      await phone.dispatch({type:'draft',text:'Words across a pane restart'});
      const resetPill=activeDraft(phone).id;
      reader.plan({id:'u11-provider-iv',path:'/__fixture__/refine',tab:phone.id,hold:true});
      const rasA4=phone.api.refineSend('refine');
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-provider-iv'),'(reset) A provider held');
      reader.plan({id:'u11-pin-iv',path:'/api/claude/events',tab:phone.id,match:r=>!!r.query.targetRef&&!!r.query.leafRef,hold:true});
      reader.release('u11-provider-iv');
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='u11-pin-iv'),'(reset) checkpoint-2 pin read held');
      reader.restart('host-stored');
      reader.release('u11-pin-iv',{reply:{schemaVersion:1,status:'stale',error:'host handle expired; reselect'},status:409});
      await rasA4;await phoneCore(phone).settled();await sleep(200);
      const parkedOverReset=activeDraft(phone,resetPill);
      check('pane reset during the pin read: not applied, nothing sent, words kept, honest stopped mark ['+
        JSON.stringify(parkedOverReset?.phase)+' · '+JSON.stringify(parkedOverReset?.note)+']',
        sendsOf(phone.id).length===1&&savedPhonePill(phone,resetPill).text==='Words across a pane restart'&&
        parkedOverReset.text==='Words across a pane restart'&&
        !('alt' in parkedOverReset)&&parkedOverReset.phase==='writing'&&/host handle expired; reselect/.test(parkedOverReset.note)&&
        !/after an edit/.test(parkedOverReset.note)&&pinReads(phone.id).at(-1).status===409);
      await phone.dispatch({type:'inventory'});
      await until(()=>phone.api.state.target?.targetRef===managerRef(),'(reset) phone rebound to the reissued handle');
      phoneCore(phone).tapPill(resetPill);
      const rasFresh=phone.api.refineSend('refine');
      await rasFresh;
      await until(()=>sendsOf(phone.id).length===2,'(reset) fresh RA&S sent');
      check('after the rebind a fresh Refine applies and sends normally, with no extra step ['+
        JSON.stringify(sendsOf(phone.id).at(-1).body.original)+']',
        sendsOf(phone.id).length===2&&sendsOf(phone.id).at(-1).body.original==='Refined fixture note — complete inert response.');
      observations.push({matrix:'u11-two-tabs-pane-reset',after:{A:phone.snapshot(),B:phoneB.snapshot()},
        proof:'independent-storage target proof',seededNonComposerKeys:Object.keys(independentSeed),
        storageKeys:{A:{read:[...readKeys.A],written:[...new Set(phone.storage.log.slice(aWritesAt).map(row=>row.key))]},
          B:{read:[...readKeys.B],written:[...new Set(phoneBStorage.log.map(row=>row.key))]}},
        pinReads:pinReads(phone.id).map(r=>({status:r.status,rule:r.rule})),sends:sendsOf(phone.id).map(r=>r.body.original)});
      phone.w.localStorage.getItem=originalAGet;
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
      const seeded=reader.requests.find(r=>r.tab===desktop.id&&r.method==='GET'&&r.path===H.ITEM_FAVORITES&&r.reply?.entries);
      const seededEntries=Object.values(seeded?.reply.entries || {}),seedCounts={request:seeded?.id,path:seeded?.path,
        entries:seededEntries.length,active:seededEntries.filter(e=>e.starred===true).length,noted:seededEntries.filter(e=>e.note).length,
        projectedActive:Object.keys(library.entries).filter(key=>desktop.w.opcItemStars.isStarred(key)).length,
        projectedNoted:desktop.w.opcItemStars.noted().length};
      check('item-favorites serves and projects the seeded Library, including retained notes',
        seeded?.status===200&&seedCounts.entries===8&&seedCounts.active===6&&seedCounts.noted===8&&
        seedCounts.projectedActive===6&&seedCounts.projectedNoted===8,seedCounts);
      reader.plan({id:'note-A',lane:'ack',tab:desktop.id,path:H.ITEM_FAVORITES,hold:true});
      const writeA=desktop.dispatch({type:'note',key,text:'A exact overlapping saved note'});
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='note-A'),'note A committed, ACK held');
      const heldA=[...reader.pending.values()].find(p=>p.request.rule==='note-A').request,
        committedA=reader.mutations.find(m=>m.request===heldA.id&&m.kind==='item'),
        pendingA=reader.pending.size,undeliveredA=heldA.deliveredAt===undefined;
      await other.dispatch({type:'note',key,text:'B exact overlapping saved note'});
      reader.release('note-A');await writeA;
      observations.push({probe:'MN5-overlap',server:reader.library.entries[key].note,desktop:desktop.snapshot(),other:other.snapshot(),
        pending:pendingA,undelivered:undeliveredA,request:heldA.id,path:heldA.path,ack:heldA.noteSave,commit:committedA});
      check('two actual note setters overlap before ACK and captured commands remain observable',reader.mutations.filter(m=>m.body?.key===key).length===2&&
        reader.library.entries[key].note==='B exact overlapping saved note'&&pendingA>0&&undeliveredA&&
        committedA?.committed.note==='A exact overlapping saved note'&&heldA.reply?.current==='A exact overlapping saved note'&&
        typeof heldA.reply.snapshotRevision==='string'&&!reader.pending.has(heldA.id));
      reader.plan({id:'lost-note',lane:'ack',tab:phone.id,path:H.ITEM_FAVORITES,hold:true});
      const lost=phone.dispatch({type:'note',key,text:'Phone words, ACK lost'}).then(()=>false,()=>true);
      await until(()=>[...reader.pending.values()].some(p=>p.request.rule==='lost-note'),'phone note committed, ACK held');
      const heldLost=[...reader.pending.values()].find(p=>p.request.rule==='lost-note').request,
        committedLost=reader.mutations.find(m=>m.request===heldLost.id&&m.kind==='item'),
        pendingLost=reader.pending.size,undeliveredLost=heldLost.deliveredAt===undefined;
      reader.release('lost-note',{fail:'fixture ACK lost'});
      check('lost ACK rejects a real setter completion while isolated Library keeps committed words',await lost&&
        reader.library.entries[key].note==='Phone words, ACK lost'&&pendingLost>0&&undeliveredLost&&
        committedLost?.committed.note==='Phone words, ACK lost'&&heldLost.noteSave?.current==='Phone words, ACK lost'&&
        heldLost.error==='fixture ACK lost'&&!heldLost.reply&&!reader.pending.has(heldLost.id),
        {request:heldLost.id,path:heldLost.path,pending:pendingLost,undelivered:undeliveredLost,computedAck:heldLost.noteSave,commit:committedLost});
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
      await desktop.dispatch({type:'noteOpen',key,text:'A note waiting for background Refine',takeBack:true});
      await until(()=>!other.editor.w.opcComposer.get().state().owner,'former note owner observes Take back');
      observations.push({probe:'background-note-explicit-take-back',owner:desktop.editor.w.opcComposer.get().state().owner,
        formerOwner:other.editor.w.opcComposer.get().state().owner,note:desktop.snapshot().noteEditor});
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
      const smallPhone=await mountConversationShell({device:'phone',id:'small-phone-bound',reader,limits:{maxWindowBytes:24000,pageRows:10}});
      await smallPhone.dispatch({type:'open',source:'host-stored'});
      const boundedPhone=(smallPhone.api.state.viewing?.chat || smallPhone.api.state.chat)?.model?.snapshot();
      check('injected phone byte bound keeps one contiguous accounted run without a source patch',!!boundedPhone&&boundedPhone.accounting.residentBytes<=24000&&
        boundedPhone.order.length===boundedPhone.coverage.hi-boundedPhone.coverage.lo+1);smallPhone.dispose();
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
      await until(()=>phone.snapshot().outline.some(o=>o.unsupported),'actual phone lean-400 observation');
      observations.push({probe:'MN9-lean400',phase:'lean400:before-fallback',snapshots:actors.map(a=>a.snapshot()),legacyPhoneFallback:false});
      check('lean-400 remains explicit actual-builder baseline evidence, not a counterfeit complete outline',actors.every(a=>reader.requests.some(r=>r.rule==='lean400-'+a.id&&r.status===400)));
      await u24FaultCase('outline interruption keeps the last good reply and its read witness',[desktop,other],async report=>{
        const outline=failedOutlines[0].outline.find(o=>o.failed&&o.end>=100);
        const reply=reader.datasets.get('host-replay').events[1];
        report('failure after progress keeps the exact old reply witness',outline?.rows.some(r=>r.rowId===reply.uuid&&r.readKey===reply.star.key));
        const retried=observations.findLast(o=>o.probe==='MN9-outline-fail-retry')?.after[0].outline.find(o=>o.end>=outline?.end);
        report('supported pages after the failed continuation preserve its old key',retried?.rows.some(r=>r.rowId===reply.uuid&&r.readKey===reply.star.key)&&
          reader.requests.some(r=>r.tab===desktop.id&&r.source==='host-replay'&&r.query.lean==='1'&&r.query.fromSeq==='100'&&r.status===200));
        const fallback=phone.snapshot();
        report('a lean 400 does not publish a complete empty outline',fallback.outline.some(o=>o.unsupported&&!o.complete)&&fallback.rows.length>0);
      });
      for(const actor of actors)actor.dispose();
      availability.push({measurement:'MN5',status:'partial',why:'Actual browser setter/editor/storage interleavings over an in-memory fixture Library; not proof of production file-lock publication or durable kept-version semantics.'});
      window.conversationFixtureEvidence={runs,observations,timings,availability,errors,environment:{userAgent:navigator.userAgent,origin:location.origin,deviceEvidence:'headless desktop Chrome only'}};
    }else if(scenario==='captured-read-operations'){
      const mn6=await measureCapturedReadOperations();
      window.conversationFixtureEvidence={runs,observations,timings,availability,errors,mn6,phase:'captured-read-operations:complete',
        environment:{userAgent:navigator.userAgent,origin:location.origin,deviceEvidence:'headless fixture Chrome only; not native iPhone/WebKit; no process-loss durability claim'}};
    }else{
    const fixtures=H.SOURCES.map(source=>H.makeScaleFixture({source,rows:120})),reader=H.makeReader({fixtures,origin:location.origin});
    const desktop=await mountConversationShell({device:'desktop',id:'desktop-A',reader});
    const phone=await mountConversationShell({device:'phone',id:'phone-A',reader,programs:true});
    check('actual desktop sessions frame has its actual same-origin editor as direct parent',desktop.w.frameElement.id==='claude-sessions-frame'&&desktop.w.parent===desktop.editor.w&&desktop.w.origin===desktop.editor.w.origin);
    check('actual phone page direct-mounts the shared V2 Programs pane',!!phone.d.getElementById('m-programs-host'));
    for(const source of H.SOURCES){
      const trace=traceFile.common.map(action=>({...action,source}));
      const fixture=reader.datasets.get(source);
      // Observe each presenter's own first useful page. The shared settle after
      // both opens can otherwise let a native Following poll replace that sample.
      const open=trace.shift();
      const cold=await Promise.all([desktop,phone].map(async actor=>{
        const snapshot=await actor.dispatch({...open,captureFirstPage:true});
        return H.observePresenter({id:actor.id,snapshot:()=>snapshot},
          {viewId:fixture.viewId,rowIds:fixture.oracles.cold[actor.device],words:fixture.oracles.cold.words,
            paintedContains:fixture.oracles.cold.paintedContains,coverage:{lo:fixture.oracles.cold.lo,hi:fixture.oracles.cold.hi}});
      }));
      trace.push({type:'observe',expect:{all:{viewId:reader.datasets.get(source).viewId,draftText:'Unsent fixture words — not a Send.'}}});
      const result=await H.runTrace({trace,presenters:[desktop,phone],reader,clock:desktop.clock});
      runs.push({source,cold,...result});observations.push(...cold,...result.observations);
      check(source+': the same trace drives both actual presenters and records rows/coverage/words',
        cold.every(o=>o.passed)&&result.passed&&result.observations.every(o=>o.snapshot.rows.length&&o.snapshot.rows.every(r=>r.connected)));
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
  // Keep the underlying C13 snapshot and trace oracles unchanged. These observers read the actual views.
  async function u24FaultCase(name, actors, body){
    const report=(detail,passed,failureKind='behavioral red')=>checks.push({
      name:'U24: '+name+' · '+detail,passed:!!passed,...(passed?{}:{failureKind})
    });
    const desktop=actors.filter(actor=>actor.device==='desktop');
    const projection=desktop.length>0&&desktop.every(actor=>typeof actor.w.opcConversationRow?.projectEvent==='function');
    report('desktop projection export',projection,'interface absent');
    try{await body(report,projection);}catch(error){report(String(error.stack || error),false,'unperformed');}
  }
  if(scenario==='faults'){
      const sample=H.makeScaleFixture({source:'host-stored',rows:13});
    const source=sample.source, original=sample.events.at(-1), noteKey=sample.events[1].star.key;
    const latest={...original,text:'Settled U24 reply',textBytes:H.bytes('Settled U24 reply'),partial:false,
      semanticKind:'assistant',prose:{availability:'stored',hasProse:true}};
    const partial={...latest,text:'Selected U24 prefix',textBytes:H.bytes('Selected U24 prefix'),partial:true,star:null};
    sample.events[partial.seq]=partial;
    const library=await H.makeLibraryFixture({count:8,fixture:sample});
    const reader24=H.makeReader({fixtures:[sample],library,origin:location.origin});
    const settings={refine_provider:'openrouter',refine_openrouter_api_key:'inert',refine_openrouter_model:'anthropic/claude-opus-5.5'};
    const storage=H.makeStorage(settings),actors24=[];
    const pane24=async (device,id,opts={})=>{
      const actor=await mountConversationShell({device,id,reader:reader24,storage,...opts});
      actors24.push(actor);return actor;
    };
    const replyPage=(fixture,events,fields={})=>({schemaVersion:1,backend:'claude',source:fixture.descriptor.source,
      sessionRef:fixture.descriptor.sessionRef,scopeRef:fixture.descriptor.scopeRef,fileEpoch:fixture.epoch,
      executionId:fixture.descriptor.executionId,generation:fixture.descriptor.generation,targetRef:fixture.descriptor.targetRef,
      status:'complete',change:'append',hasMore:false,rowsAhead:false,events,eventUpdates:[],summaryUpdates:[],branches:[],...fields});
    const clear=actor=>{actor.w.getSelection().removeAllRanges();actor.api.flushRepaints();};
    try{
      const a=await pane24('desktop','u24-tab-A'), b=await pane24('desktop','u24-tab-B'),
        phone=await pane24('phone','u24-phone',{storage:H.makeStorage(settings)});
      await u24FaultCase('a held desktop tab and other viewers agree on facts during background RA&S',[a,b,phone],async(report,projection)=>{
        await Promise.all([a,b,phone].map(actor=>actor.dispatch({type:'open',source})));
        await b.dispatch({type:'draft',text:'Independent draft while the reply settles'});
        const draftWords='Independent draft while the reply settles',
          draftBefore=Object.entries(storage.snapshot().entries).filter(([,value])=>value.includes(draftWords));
        await a.dispatch({type:'noteOpen',key:noteKey,text:'U24 note awaiting background Refine',takeBack:true});
        await until(()=>!b.editor.w.opcComposer.get().state().owner,'U24 former note owner observes Take back');
        const draftAfter=storage.snapshot().entries;
        observations.push({probe:'U24-background-note-explicit-take-back',owner:a.editor.w.opcComposer.get().state().owner,
          formerOwner:b.editor.w.opcComposer.get().state().owner,draftBefore,
          draftAfter:Object.fromEntries(draftBefore.map(([key])=>[key,draftAfter[key]])),visibleDraft:b.snapshot().draftText});
        if(!a.editor.w.opcComposer.get().state().owner||!draftBefore.length||
            !draftBefore.every(([key,value])=>draftAfter[key]===value)||b.snapshot().draftText!==draftWords)
          throw Error('U24 explicit note Take back changed the former owner’s exact main draft');
        reader24.plan({id:'u24-note-refine',path:'/__fixture__/refine',tab:a.id,hold:true});
        await a.dispatch({type:'noteRAS'});
        await until(()=>[...reader24.pending.values()].some(p=>p.request.rule==='u24-note-refine'),'U24 inert note Refine');
        a.api.setFollow(false,{byScroll:true});
        const row=a.api.state.rows.get(partial.recordRef),range=a.d.createRange(),selection=a.w.getSelection();
        range.selectNodeContents(row.prose);selection.addRange(range);
        const anchor=selection.anchorNode,offset=selection.anchorOffset,words=selection.toString();
        const meta={uuid:'u24-c13-meta',recordRef:'u24-c13-meta',seq:partial.seq+1,kind:'assistant',isMeta:true,originKind:'future-part',
          semanticKind:'meta',prose:{availability:'stored',hasProse:false},text:'Recorded detail only',textBytes:H.bytes('Recorded detail only'),calls:[],thinking:[]};
        const receipt={uuid:'u24-c13-result',recordRef:'u24-c13-result',seq:partial.seq+2,kind:'result',semanticKind:'receipt',
          prose:{availability:'stored',hasProse:false},text:'',textBytes:0,calls:[],thinking:[],receipt:{subtype:'success',is_error:false}};
        const view=reader24.datasets.get(source);
        reader24.change(source,{finalize:[latest],insert:[{at:meta.seq,event:meta},{at:receipt.seq,event:receipt}]});
        for(const actor of [a,b,phone]){
          const cursor=actor.device==='desktop'?actor.api.state.delta:null;
          reader24.plan({id:'u24-settle-'+actor.id,tab:actor.id,lane:'read',source,hold:true,
            match:r=>!r.query.lean&&!r.query.targetRef&&(!cursor||r.query.cursor===cursor),
            short:2});
        }
        const reads=Promise.all([a,b,phone].map(actor=>actor.dispatch({type:'read'})));
        await until(()=>[a,b,phone].every(actor=>[...reader24.pending.values()].some(p=>p.request.rule==='u24-settle-'+actor.id)),
          'U24 independent reply reads held');
        const release=actor=>{
          const p=[...reader24.pending.values()].find(p=>p.request.rule==='u24-settle-'+actor.id);
          // Keep the real fixture cursor valid while supplying the resident replacement in the live envelope.
          const ordinary=reader24.requests.findLast(r=>r.tab===actor.id&&r.path==='/api/claude/events'&&r.reply?.deltaCursor);
          reader24.release(p.request.id,{reply:replyPage(view,[meta,receipt],{eventUpdates:[latest],deltaCursor:ordinary?.reply.deltaCursor || null})});
        };
        release(b);release(phone);release(a);await reads;
        const proseText=row=>{
          const copy=row.prose.cloneNode(true);for(const node of copy.querySelectorAll('.event-read-room,.code-copy'))node.remove();
          return copy.textContent;
        };
        report('only the held tab keeps its exact selected words and mounted body',words===partial.text&&selection.toString()===words&&
          selection.anchorNode===anchor&&selection.anchorOffset===offset&&proseText(row)===partial.text&&
          b.api.state.rows.get(partial.recordRef)?.copySource===latest.text);
        const observe=actor=>{
          const r=actor.api.state.rows.get(partial.recordRef),f=r?.facts,items=actor.api.state.roundItems || [];
          return {partial:f?.partial,stamp:f?.star?.key || null,availability:f?.prose?.availability,
            read:actor.snapshot().rounds.entries.find(entry=>entry.uuid===latest.uuid)?.readKey,
            end:items.find(item=>item.uuid===receipt.uuid)?.receipt?.subtype,meta:items.find(item=>item.uuid===meta.uuid)?.star || null};
        };
        const at=observe(a),bt=observe(b);
        report('the unheld desktop has the exact settled item fact',bt.partial===false&&bt.stamp===latest.star.key);
        report('the held desktop has the same current settled item fact',at.partial===false&&at.stamp===latest.star.key);
        report('both existing rounds consumers see the exact reply and a distinct receipt',at.end==='success'&&bt.end==='success'&&
          at.read===latest.star.key&&bt.read===latest.star.key&&at.meta===null&&bt.meta===null);
        if(projection)report('stored availability is the same in both desktop fact views',at.availability==='stored'&&bt.availability==='stored');
        const settled=phone.snapshot().rounds.entries.find(entry=>entry.uuid===latest.uuid);
        report('phone retains the same settled round read witness',settled?.readKey===latest.star.key);
        availability.push({measurement:'U24 phone facts during a hold',status:'unperformed',why:'Phone projection belongs to U30; the fixture compares settled round observations only.'});
        report('neither the projection nor the held job has made a write',reader24.mutations.length===0);
        reader24.release('u24-note-refine');
        await until(()=>reader24.library.entries[noteKey].note==='Refined fixture note — complete inert response.','U24 inert note saved');
        report('only the captured note is saved and the other draft is untouched',reader24.mutations.length===1&&
          reader24.mutations[0].kind==='item'&&reader24.mutations[0].key===noteKey&&
          b.snapshot().draftText==='Independent draft while the reply settles');
        clear(a);
      });
      await u24FaultCase('progressive pages keep place and seen cues with an independent read mark',[a],async(report,projection)=>{
        const view=reader24.datasets.get(source),api=a.api,base=view.events;
        const initial=base.slice(0,4),more=base.slice(4,8);
        const expanded={...initial[1],text:'History words tall enough to preserve a real reading anchor.\n\n'.repeat(36)};
        expanded.textBytes=H.bytes(expanded.text);initial[1]=expanded;
        const nextRef='u24-later-page',deltaRef='u24-delta';
        reader24.plan({id:'u24-first-page',tab:a.id,lane:'read',source,match:r=>!r.query.lean&&!r.query.targetRef&&!r.query.cursor,
          reply:replyPage(view,initial,{hasMore:true,rowsAhead:true,nextCursor:nextRef,deltaCursor:deltaRef,change:'snapshot'})});
        await api.browse(view.descriptor,null,null,{readOnly:true,reload:true});api.setFollow(false,{byScroll:true});
        const anchor=api.state.rows.get(expanded.recordRef),viewport=a.d.getElementById('history-viewport');
        const range=a.d.createRange(),selection=a.w.getSelection();
        viewport.scrollTop=0;range.selectNodeContents(anchor.prose);selection.addRange(range);
        const offset=anchor.node.getBoundingClientRect().top-viewport.getBoundingClientRect().top;
        const settled={...expanded,model:'claude-opus-5-5',effort:'high',text:'Accepted replacement'};
        settled.textBytes=H.bytes(settled.text);
        reader24.plan({id:'u24-next-page',tab:a.id,lane:'read',source,match:r=>r.query.cursor===nextRef,hold:true,
          reply:replyPage(view,more,{eventUpdates:[settled],deltaCursor:deltaRef})});
        const reads=reader24.mutations.length,pending=api.page(api.state.next,'forward');
        await until(()=>[...reader24.pending.values()].some(p=>p.request.rule==='u24-next-page'),'U24 progressive page held');
        const progressiveBefore=api.state.rows.size===4&&anchor.prose.textContent.includes('History words')&&
          api.state.rows.get(expanded.recordRef)===anchor;
        const disclosure=api.state.rows.get(initial[2].recordRef)?.thinking?.[0]?.node;
        const wasOpen=disclosure?.open;
        report('first page is usable while the next response is still held',api.state.rows.size===4&&anchor.prose.textContent.includes('History words')&&
          api.state.rows.get(expanded.recordRef)===anchor);
        reader24.release('u24-next-page');await pending;
        const historical=api.state.rows.get(more[0].recordRef);
        report('next page extends contiguous coverage without moving the selected row',api.state.rows.size===8&&api.conversationSnapshot().coverage.hi===7&&
          anchor.deferred&&selection.toString().includes('History words')&&
          Math.abs(anchor.node.getBoundingClientRect().top-viewport.getBoundingClientRect().top-offset)<1);
        checks.push({name:'P3.12 progressive pages preserve the reading place selection and disclosure',
          passed:progressiveBefore&&api.conversationSnapshot().coverage.hi===7&&api.state.rows.get(expanded.recordRef)===anchor&&
            selection.toString().includes('History words')&&Math.abs(anchor.node.getBoundingClientRect().top-viewport.getBoundingClientRect().top-offset)<1&&
            (!disclosure||disclosure.open===wasOpen&&disclosure.isConnected)&&reader24.mutations.length===reads,
          disclosureWitness:!!disclosure,openDisclosureWitness:wasOpen===true});
        if(projection)report('the first row adopts current model and source while the inserted page is visible',anchor.facts.model===settled.model&&
          anchor.facts.effort===settled.effort&&anchor.facts.prose.source===settled.text&&historical.node.isConnected);
        report('historical arrival is born seen without a read mutation',api.state.seen.isSeen(historical.node)&&reader24.mutations.length===reads);
        const arriving={...base[8],kind:'assistant',isMeta:false,partial:true,text:'Live words below the viewport',textBytes:H.bytes('Live words below the viewport'),star:null};
        reader24.plan({id:'u24-live-arrival',tab:a.id,lane:'read',source,match:r=>r.query.cursor===deltaRef,reply:replyPage(view,[arriving],{deltaCursor:deltaRef})});
        await api.page(api.state.delta,'delta');
        const live=api.state.rows.get(arriving.recordRef);
        report('offscreen live arrival remains unseen, not marked read',live?.node.getBoundingClientRect().top>viewport.getBoundingClientRect().bottom&&
          !api.state.seen.isSeen(live.node)&&api.state.seen.below()>0&&api.state.rounds.working&&reader24.mutations.length===reads);
        viewport.scrollTop=viewport.scrollHeight;api.controls();
        report('bringing the live row end on screen quiets the cue without marking it read',api.state.seen.isSeen(live.node)&&
          !api.state.rounds.working&&reader24.mutations.length===reads);
        await a.dispatch({type:'mark',key:expanded.star.key,read:true});
        const marks=reader24.mutations.slice(reads);
        report('one explicit read writes only its captured key',marks.length===1&&marks[0].kind==='round-reads'&&
          Object.keys(marks[0].committed.entries).length===1&&marks[0].committed.entries[expanded.star.key]?.read===true);
        clear(a);
      });
    }catch(error){checks.push({name:'U24: actual fault fixture setup · '+String(error.stack || error),passed:false,failureKind:'unperformed'});}
    finally {
      for(const actor of actors24)actor.dispose();
      for(const {request} of reader24.pending.values())reader24.release(request.id);
    }
  }
  if(scenario==='faults')await u26RoundsFaults();

  async function u26RoundsFaults() {
    const results=[],observed=new WeakMap();
    function report(name,passed,detail,failureKind='behavioral red'){
      const record={name,passed:!!passed,detail,...(passed?{}:{failureKind})};
      results.push(record);checks.push(record);
    }
    async function arm(name,body){
      try{await body();}catch(error){report(name,false,{reason:error.message},'unperformed');}
    }
    const gate=(name,win,detail)=>{
      if(observed.get(win)?.loaded)return true;
      report(name,false,{reason:'module absent: conversation-rounds.js',...detail},'interface absent');
      return false;
    };
    function onAsset(win,src){
      if(/(?:^|\/)conversation\.js$/.test(src)){
        const modelAPI=win.opcConversation, watch={loaded:false,created:[],patches:[]};
        if(typeof modelAPI?.createConversation!=='function')throw Error('Actual model export not loaded');
        observed.set(win,watch);
        win.opcConversation={...modelAPI,createConversation(...args){
          const model=modelAPI.createConversation.apply(this,args);
          model.subscribe(patch=>watch.patches.push({phase:patch.phase,coverage:{...patch.coverage},
            prepend:patch.prepend?.length,append:patch.append?.length,remove:patch.remove?.length}));
          return model;
        }};
      }
      if(!/(?:^|\/)conversation-rounds\.js$/.test(src))return;
      const slot=Object.getOwnPropertyNames(win).find(key=>{
        const value=Object.getOwnPropertyDescriptor(win,key)?.value;
        return typeof value?.createConversationRounds==='function'&&typeof value?.toRoundItem==='function';
      });
      if(!slot)throw Error('Rounds script loaded without the C6 exports');
      const api=win[slot], watch=observed.get(win) || {created:[],patches:[]};
      watch.loaded=true;observed.set(win,watch);
      win[slot]={...api,createConversationRounds(...args){
        const instance=api.createConversationRounds.apply(this,args);
        watch.created.push({instance,model:args[0]?.model});return instance;
      }};
    }
    async function mount(device,id,reader,extra={}){
      return mountConversationShell({device,id,reader,onAsset,...extra});
    }
    const marksRoute='/api/marks/round-reads';
    const panel=a=>a.d.getElementById('history-rounds');
    const list=a=>a.d.getElementById('history-rounds-list');
    const rows=a=>Array.from(a.d.querySelectorAll('#history-events > article'));
    const entries=a=>Array.from(list(a).children);
    const ledger=a=>a.api.state.rounds;
    const openPanel=a=>{if(panel(a).hidden)a.d.getElementById('history-latest-badge').click();};
    const frames=async a=>{for(let i=0;i<2;i++)await new Promise(resolve=>a.w.requestAnimationFrame(resolve));};
    const pending=(r,id)=>[...r.pending.values()].some(p=>p.request.rule===id);
    const response=(r,id)=>r.requests.find(q=>q.rule===id&&q.deliveredAt!==undefined);
    const reads=(r,id)=>r.requests.filter(q=>q.tab===id&&q.lane==='read');
    const marksWrites=r=>r.requests.filter(q=>q.path===marksRoute&&q.method==='POST');
    const roundKeys=fixture=>fixture.events.filter(e=>e.kind==='assistant'&&e.star&&!e.partial).map(e=>e.star.key);
    function moduleInstance(w,viewer){
      const instances=observed.get(w)?.created || [];
      if(!viewer)return instances.at(-1)?.instance;
      const liveModel=viewer.api.conversationSnapshot().modelId;
      return instances.findLast(({model})=>model?.snapshot().modelId===liveModel)?.instance;
    }
    function showCounts(view){
      const {d,api}=view;
      for(const key of [...api.state.sections.collapsed])d.querySelector(`[data-group="${key}"] > h3`)?.click();
      api.detailFlush();
    }
    const badgeText=view=>view.d.querySelector('.session-item .unread-count, #sessions-pinned-fold .unread-count')?.textContent ?? '';
    const sample=H.makeScaleFixture({source:'host-stored',rows:134});
    sample.descriptor.realRole='manager';
    sample.descriptor.turnFacts={lastAt:sample.events.at(-1).time};
    const resolver=()=>H.makeReader({fixtures:[sample],origin:location.origin});
    const label='P4.19 MN9 lean 400 falls back to ordinary coverage';
    const failureFacts=r=>r.requests.filter(q=>q.rule?.startsWith('u26-')).map(q=>({rule:q.rule,host:q.host,path:q.path,status:q.status,
      fromSeq:q.query.fromSeq,lean:q.query.lean,delivered:q.deliveredAt!==undefined}));
    function fallbackPlan(r,tab,host,viewer=false){
      const start=q=>q.query.fromSeq==='0'&&(!viewer||!!q.query.fileEpoch);
      r.plan({id:'u26-lean-400',tab,host,lane:'read',source:sample.source,lean:true,match:start,status:400,error:'fixture lean unsupported'});
      r.plan({id:'u26-hold-fallback',tab,host,lane:'read',source:sample.source,
        match:q=>start(q)&&!q.query.lean,hold:true,...(viewer?{}:{short:4})});
    }
    const held400=async (r,id)=>until(()=>response(r,'u26-lean-400')?.status===400||false,id+' actual lean response');
    function ordinaryReached(r,id,endPositions=[]){
      const fault=response(r,'u26-lean-400'),trail=r.requests.slice(r.requests.indexOf(fault)+1)
        .filter(q=>q.tab===id&&q.host===fault.host&&q.source===fault.source&&q.lane==='read'&&q.query.fromSeq!==undefined),
        positions=new Set(endPositions);
      for(const q of trail)for(const event of q.reply?.events || [])positions.add(event.seq);
      return trail.some(q=>q.query.fromSeq==='0'&&!q.query.lean&&q.status===200)&&
        trail.every(q=>!q.query.lean)&&sample.events.every(e=>positions.has(e.seq));
    }

    await arm(label+' · desktop',async()=>{
      const r=resolver(),id='u26-desktop-fallback';
      fallbackPlan(r,id,'desktop',true);
      const a=await mount('desktop',id,r);
      try{
        await a.dispatch({type:'open',source:sample.source});openPanel(a);
        await held400(r,'desktop');
        const baseline={journal:failureFacts(r),resident:rows(a).length,rounds:entries(a).length};
        if(!gate(label+' · desktop',a.w,baseline))return;
        await until(()=>pending(r,'u26-hold-fallback'),'desktop first ordinary outline page held');
        const held=entries(a), before=moduleInstance(a.w,a);
        report(label+' · desktop before fallback',held.length>0&&before?.outline().state==='unsupported'&&before.total().complete===false,
          {journal:failureFacts(r),keys:held.map(li=>li.dataset.key)});
        r.release('u26-hold-fallback');
        await until(()=>moduleInstance(a.w,a)?.total().complete,'desktop fallback complete');
        const found=entries(a).filter(li=>li.querySelector('button.round-read')).map(li=>li.dataset.round);
        report(label+' · desktop',ordinaryReached(r,id,a.snapshot().rows.map(e=>e.seq))&&
          roundKeys(sample).every(key=>found.includes(key))&&held.every(li=>entries(a).includes(li))&&marksWrites(r).length===0,
          {journal:failureFacts(r),found});
        report('P4.2 desktop Rounds delegates without an independent feeder · actual consumer',
          !!moduleInstance(a.w,a)&&moduleInstance(a.w,a).rounds().total===ledger(a).total);
      }finally{if(pending(r,'u26-hold-fallback'))r.release('u26-hold-fallback');a.dispose();}
    });

    await arm(label+' · Programs',async()=>{
      const r=resolver(),id='u26-programs-fallback';
      fallbackPlan(r,id,'phone-programs');
      for(let i=0;i<34;i++)r.plan({id:'u26-short-ordinary-'+i,tab:id,host:'phone-programs',lane:'read',source:sample.source,
        match:q=>q.query.fromSeq!==undefined&&!q.query.lean,short:4});
      const a=await mount('phone',id,r,{programs:true,storage:H.makeStorage({pane_sidebar_pinned_open:'true'})});
      try{
        a.d.getElementById('m-view-programs').click();
        const view=a.programView;
        await until(()=>view.api?.state.inventory?.length,'actual Programs inventory');
        view.api.selectManagerFamily(view.api.state.inventory[0],view.api.state.inventory);
        // Use the actual flat Manager view. A folded family bar is above the
        // scroll viewport used to admit ordinary detail reads.
        const filter=view.d.getElementById('sessions-role');
        filter.value='manager';filter.dispatchEvent(new view.w.Event('change',{bubbles:true}));
        showCounts(view);
        await until(()=>view.d.querySelector('#sessions-list .session-open')?.getClientRects().length,'visible Manager row in Programs');
        view.d.querySelector('#sessions-list .session-open').scrollIntoView({block:'nearest'});
        view.api.detailFlush();
        try{await held400(r,'Programs');}
        catch(error){
          const requests=r.requests.filter(q=>q.path===marksRoute||q.lane==='read');
          report(label+' · Programs',false,{reason:error.message,requests:requests.slice(-10),
            visible:!a.d.getElementById('m-programs').hidden,managers:view.d.querySelectorAll('.session-item').length,
            pending:[...view.api.state.detailWanted.keys()],running:[...view.api.state.detailRunning],
            outerPill:a.w.opcPillUnread?.(),shownFrame:!view.w.frameElement.closest('[hidden]'),
            row:rect(view.d.querySelector('#sessions-list .session-open')),
            scroller:rect(view.d.getElementById('sessions-scroll'))},'unperformed');
          return;
        }
        if(!gate(label+' · Programs',view.w,{journal:failureFacts(r),badge:badgeText(view)})){
          gate('P4.36 phone Programs does not replace a complete total with unproved Chat data',view.w);
          gate('P4.3 both Programs shells use the same membership owner · phone Programs consumer',view.w);
          return;
        }
        await until(()=>pending(r,'u26-hold-fallback'),'Programs first ordinary outline page held');
        const before=moduleInstance(view.w)?.total();
        report(label+' · Programs before fallback',before?.complete===false&&marksWrites(r).length===0,
          {journal:failureFacts(r),badge:badgeText(view)});
        r.release('u26-hold-fallback');
        const want=String(roundKeys(sample).length);
        await until(()=>badgeText(view)===want,'actual Programs complete badge');
        report(label+' · Programs',ordinaryReached(r,id)&&marksWrites(r).length===0,
          {journal:failureFacts(r),badge:badgeText(view)});
        report('P4.3 both Programs shells use the same membership owner · phone Programs consumer',
          moduleInstance(view.w)?.total().complete===true&&moduleInstance(view.w).total().unread===Number(want));
        report('P4.22 short pages beyond the old Programs walk ceiling retain every round',
          reads(r,id).filter(q=>q.rule?.startsWith('u26-short-ordinary-')&&q.status===200).length>25&&
          ordinaryReached(r,id)&&badgeText(view)===want);
        const partialAt=r.requests.length,phoneLean=()=>r.requests.slice(partialAt).filter(q=>q.tab===id&&q.host==='phone'&&
          q.source===sample.source&&q.lane==='read'&&q.query.lean==='1'&&
          q.query.sessionRef===sample.descriptor.sessionRef&&q.query.scopeRef===sample.descriptor.scopeRef);
        const leanFacts=()=>phoneLean().map(q=>({id:q.id,rule:q.rule,fromSeq:q.query.fromSeq,status:q.status,
          delivered:q.deliveredAt!==undefined}));
        let beforeRetry,afterRetry,reason,failedEnd;
        try{
          r.plan({id:'u26-phone-partial',tab:id,host:'phone',lane:'read',source:sample.source,lean:true,
            status:503,error:'fixture Chat outline interrupted'});
          await a.dispatch({type:'open',source:sample.source});
          await until(()=>response(r,'u26-phone-partial')?.status===503,'P4.36 part 1 Chat outline failure');
          const chat=await until(()=>a.w.opcPillUnread?.(),'P4.36 part 1 Chat publishes its unproved pill');
          const fault=response(r,'u26-phone-partial'),failedRecord=a.snapshot().outline.find(o=>o.failed&&!o.reading);
          failedEnd=failedRecord?.end;
          a.d.getElementById('m-view-programs').click();
          view.api.inventory();
          await frames(a);
          const firstReads=phoneLean(),firstOwner=moduleInstance(view.w)?.total();
          beforeRetry={chat,programs:badgeText(view),owner:firstOwner,failedEnd,phoneReads:leanFacts(),marks:marksWrites(r).length};
          beforeRetry.passed=chat.key===sample.sessionKey&&String(chat.total)!==want&&
            firstReads.length===1&&firstReads[0]===fault&&fault.status===503&&Number.isSafeInteger(failedEnd)&&
            beforeRetry.programs===want&&firstOwner?.complete===true&&firstOwner.unread===Number(want)&&beforeRetry.marks===0;

          a.d.getElementById('m-view-chat').click();
          await until(()=>a.api.state.view==='chat'&&!a.d.getElementById('m-chat-view').hidden,'P4.36 part 2 page Chat control');
          await a.dispatch({type:'rounds'});
          const retriedChat=await until(()=>{
            const retry=phoneLean()[1],pill=a.w.opcPillUnread?.();
            return retry?.query.fromSeq===String(failedEnd)&&retry.status===200&&retry.deliveredAt!==undefined&&
              pill?.total===Number(want)&&pill;
          },'P4.36 part 2 retry from the failed end completes the Chat pill');
          a.d.getElementById('m-view-programs').click();
          view.api.inventory();
          await frames(a);
          const finalOwner=moduleInstance(view.w)?.total();
          afterRetry={chat:retriedChat,programs:badgeText(view),owner:finalOwner,phoneReads:leanFacts(),marks:marksWrites(r).length};
          afterRetry.passed=retriedChat.key===sample.sessionKey&&String(retriedChat.total)===want&&afterRetry.programs===want&&
            finalOwner?.complete===true&&finalOwner.unread===Number(want)&&afterRetry.marks===0;
        }catch(error){reason=error.message;}
        report('P4.36 phone Programs does not replace a complete total with unproved Chat data',
          beforeRetry?.passed&&afterRetry?.passed,
          {failedPart:!beforeRetry?.passed?'part 1 before the retry':!afterRetry?.passed?'part 2 after the retry':null,
            beforeRetry,afterRetry,complete:want,failedEnd,phoneReads:leanFacts(),reason});
      }finally{if(pending(r,'u26-hold-fallback'))r.release('u26-hold-fallback');a.dispose();}
    });

    function domJournal(a){
      const w=a.w,ops=[],undo=[];
      let flushMutations=()=>{};
      const identify=n=>{
        if(n?.nodeType!==1)return null;
        if(n.matches('.seen-end'))return {kind:'sentinel',id:nodeId(n.parentElement)};
        const row=n.closest('#history-events > article');
        if(row)return {kind:'row',id:nodeId(row)};
        const li=n.closest('#history-rounds-list > li');
        if(li)return {kind:'list',id:nodeId(li)};
        return n.id==='history-viewport'||n.id==='history-rounds-list'?{kind:'host',id:n.id}:null;
      };
      function wrap(proto,prop,action){
        const descriptor=Object.getOwnPropertyDescriptor(proto,prop);
        if(!descriptor)return;
        let next;
        if(typeof descriptor.value==='function'){
          next={...descriptor,value:function(...args){
            if(action==='geometry')flushMutations();
            const who=identify(this);
            if(who)ops.push({...who,action,prop,sentinel:args.some(x=>x?.nodeType===1&&x.matches('.seen-end'))});
            return Reflect.apply(descriptor.value,this,args);
          }};
        }else if(descriptor.get){
          next={...descriptor,get:function(){
            if(action==='geometry')flushMutations();
            const who=identify(this);if(who)ops.push({...who,action,prop});
            return Reflect.apply(descriptor.get,this,[]);
          }};
        }else return;
        Object.defineProperty(proto,prop,next);
        undo.push(()=>Object.defineProperty(proto,prop,descriptor));
      }
      for(const method of ['getBoundingClientRect','getClientRects','clientHeight','clientWidth','scrollHeight','scrollWidth'])
        wrap(w.Element.prototype,method,'geometry');
      for(const method of ['offsetHeight','offsetWidth','offsetTop','offsetLeft'])wrap(w.HTMLElement.prototype,method,'geometry');
      for(const method of ['append','prepend','replaceChildren','insertBefore','remove','removeChild','setAttribute','removeAttribute','toggleAttribute']){
        wrap(w.Element.prototype,method,'write');wrap(w.Node.prototype,method,'write');
      }
      for(const method of ['querySelector','querySelectorAll','getAttribute','children'])wrap(w.Element.prototype,method,'visit');
      // Mutation records complement property coverage, including dataset/text writes.
      const mutationObserver=new w.MutationObserver(records=>trackMutations(records));
      const trackMutations=records=>{for(const r of records){const who=identify(r.target);if(who)ops.push({...who,action:'mutation',prop:r.attributeName || r.type});}};
      flushMutations=()=>trackMutations(mutationObserver.takeRecords());
      mutationObserver.observe(a.d.getElementById('history-events'),{subtree:true,attributes:true,childList:true});
      mutationObserver.observe(list(a),{subtree:true,attributes:true,childList:true});
      return {ops,finish(){trackMutations(mutationObserver.takeRecords());mutationObserver.disconnect();for(const restore of undo.reverse())restore();}};
    }
    const page=(view,events,extra={})=>({schemaVersion:1,backend:view.descriptor.backend,source:view.descriptor.source,
      sessionRef:view.descriptor.sessionRef,scopeRef:view.descriptor.scopeRef,fileEpoch:view.epoch,role:view.descriptor.role,
      executionId:view.descriptor.executionId,generation:view.descriptor.generation,targetRef:view.descriptor.targetRef,
      status:'complete',change:'append',events,eventUpdates:[],summaryUpdates:[],branches:[],rowsAhead:false,hasMore:false,...extra});

    await arm('P4.18 MN9 outline failure keeps progress and a successful retry clears it',async()=>{
      const wide=H.makeScaleFixture({source:'host-stored',rows:244});
      wide.descriptor.realRole='manager';wide.descriptor.turnFacts={lastAt:wide.events.at(-1).time};
      const r=H.makeReader({fixtures:[wide],origin:location.origin}),id='u26-outline',a=await mount('desktop',id,r);
      const view=r.datasets.get(wide.source),want=String(roundKeys(view).length),writes=marksWrites(r).length;
      const names={
        gap:'P4.17 outline coverage never jumps a missing position or joins a foreign projection',
        fail:'P4.18 MN9 outline failure keeps progress and a successful retry clears it',
        epoch:'P4.20 MN9 a held old-epoch outline does not complete the new epoch',
        tail:'P4.21 MN9 a growing tail advances coverage without claiming a stale end',
        total:'P4.23 partial desktop pill cannot overwrite a complete Programs total',
        start:'P4.24 live Manager opens start outline and other views use list open',
        identity:'P4.6 round coverage keys on stable conversation projection and scope',
      };
      const current=()=>moduleInstance(a.w,a);
      const watched=q=>!!q.query.of&&q.method==='GET';
      const outlineAt=(q,seq)=>q.query.fromSeq===String(seq)&&!!q.query.fileEpoch;
      let afterComplete=0;
      const active=()=>r.requests.slice(afterComplete).filter(q=>q.tab===id&&q.lane==='read'&&q.query.lean&&q.query.fileEpoch);
      const open=async()=>{await a.dispatch({type:'open',source:wide.source});openPanel(a);await frames(a);};
      const release=id=>{if(pending(r,id))r.release(id);};
      try{
        await until(()=>a.api.state.inventory?.length,'desktop Programs inventory');
        showCounts(a);
        await until(()=>badgeText(a)===want,'complete off-selection Programs baseline');
        afterComplete=r.requests.length;
        r.plan({id:'u26-held-marks',tab:id,path:marksRoute,match:watched,hold:true});
        r.plan({id:'u26-fail-after-prefix',tab:id,lane:'read',lean:true,match:q=>outlineAt(q,100),hold:true,
          status:503,error:'fixture outline interrupted after a contiguous prefix'});
        await a.dispatch({type:'open',source:wide.source});await frames(a);
        try{await until(()=>pending(r,'u26-held-marks')||active().length>0,'live Manager open observation');}
        finally{release('u26-held-marks');}
        await until(()=>active().some(q=>q.query.fromSeq==='0'),'selected outline starts in background');
        report(names.start,panel(a).hidden&&active().length>0,{unopened:panel(a).hidden,background:active().map(q=>q.url)});
        openPanel(a);
        await until(()=>pending(r,'u26-fail-after-prefix'),'second outline page held after real prefix');
        const heldRows=entries(a), heldCount=badgeText(a);
        release('u26-fail-after-prefix');
        await until(()=>current()?.outline().state==='failed'||a.snapshot().outline.some(o=>o.failed),'actual failed outline');
        const failed=current()?.outline() || a.snapshot().outline.find(o=>o.failed);
        const failedTotal=current()?.total().complete ?? !!a.api.state.pillUnread;
        const retainedOnError=heldRows.length>0&&heldRows.every(li=>entries(a).includes(li));
        report(names.total,heldCount===want&&badgeText(a)===want&&!failedTotal,{want,heldCount,observed:badgeText(a),failedTotal});
        if(!panel(a).hidden)a.d.getElementById('history-rounds-close').click();
        openPanel(a);
        await until(()=>active().some(q=>q.query.fromSeq==='100'&&q.status===200),'retry the missing extent');
        await frames(a);
        const after=current()?.outline() || a.snapshot().outline.find(o=>!o.reading);
        report(names.fail,!failedTotal&&retainedOnError&&after&&!after.failed&&!after.error&&after.state!=='failed'&&
          active().filter(q=>q.query.fromSeq==='0').length===1&&marksWrites(r).length===writes,
          {failedState:failed?.state || failed?.failed,afterState:after?.state || after?.failed,requests:failureFacts(r)});

        if(!observed.get(a.w)?.loaded){
          for(const name of [names.gap,names.epoch,names.tail,names.identity])gate(name,a.w);
          return;
        }
        await until(()=>current()?.total().complete,'current full outline before epoch and tail cases');
        const key=HClone(current().total().key);
        const oldEpoch=view.epoch;
        r.renew(view.source,{generation:view.descriptor.generation+1});
        view.descriptor.title='The same Manager renamed';
        const gapEpoch=view.epoch;
        r.plan({id:'u26-gap',tab:id,lane:'read',lean:true,match:q=>outlineAt(q,0),reply:page(view,
          view.events.slice(0,32).filter(e=>e.seq!==3),{lean:true})});
        r.plan({id:'u26-gap-retry',tab:id,lane:'read',lean:true,match:q=>outlineAt(q,3)&&q.query.fileEpoch===gapEpoch,hold:true});
        await open();
        await until(()=>response(r,'u26-gap'),'gapped outline delivered');
        await until(()=>pending(r,'u26-gap-retry')||current().outline().state==='completeThrough',
          'gapped outline retry held or invalid completion');
        const gap=current().outline(),gapHeld=pending(r,'u26-gap-retry');
        // A foreground retry is reading, but retains the failed flag and prefix until its held page arrives.
        const gapBefore={failed:gap.failed,end:gap.end,seqs:gap.items.map(item=>item.seq),complete:current().total().complete,
          pillPublished:a.api.state.pillUnread?.key===wide.sessionKey,marks:marksWrites(r).length};
        release('u26-gap-retry');
        if(gapHeld)await until(()=>current().total().complete,'gapped outline retry complete');
        const gapAfter={state:gap.state,end:gap.end,completeThrough:gap.completeThrough,seqs:gap.items.map(item=>item.seq),
          complete:current().total().complete,fromSeq:active().filter(q=>q.query.fileEpoch===gap.epoch).map(q=>Number(q.query.fromSeq))};
        const gapOK=gapHeld&&gapBefore.failed===true&&gapBefore.end===3&&JSON.stringify(gapBefore.seqs)==='[0,1,2]'&&
          gapBefore.complete===false&&!gapBefore.pillPublished&&gapBefore.marks===writes&&
          gapAfter.fromSeq[1]===3&&!gapAfter.fromSeq.includes(4)&&gapAfter.state==='completeThrough'&&gapAfter.complete===true&&
          gapAfter.end===gapAfter.completeThrough&&gapAfter.end>=Math.min(...a.snapshot().rows.map(e=>e.seq))&&
          gapAfter.seqs.length===gapAfter.end&&gapAfter.seqs.every((seq,index)=>seq===index);

        r.renew(view.source);
        const foreignEpoch=view.epoch,foreignScope='fixture-foreign-scope',
          foreignEvents=view.events.slice(0,32).map(e=>({...e,uuid:foreignScope+':'+e.uuid}));
        r.plan({id:'u26-foreign-outline',tab:id,lane:'read',lean:true,match:q=>outlineAt(q,0),reply:page(view,
          foreignEvents,{scopeRef:foreignScope,lean:true})});
        r.plan({id:'u26-foreign-retry',tab:id,lane:'read',lean:true,match:q=>outlineAt(q,0)&&q.query.fileEpoch===foreignEpoch,hold:true});
        await open();
        await until(()=>response(r,'u26-foreign-outline'),'foreign outline delivered');
        await until(()=>pending(r,'u26-foreign-retry')||current().outline().state==='completeThrough',
          'foreign outline retry held or invalid completion');
        const foreign=current().outline(),foreignHeld=pending(r,'u26-foreign-retry');
        const foreignBefore={failed:foreign.failed,end:foreign.end,seqs:foreign.items.map(item=>item.seq),
          complete:current().total().complete,pillPublished:a.api.state.pillUnread?.key===wide.sessionKey,marks:marksWrites(r).length};
        release('u26-foreign-retry');
        if(foreignHeld)await until(()=>current().total().complete,'own projection retry complete');
        const foreignAfter={state:foreign.state,end:foreign.end,completeThrough:foreign.completeThrough,
          seqs:foreign.items.map(item=>item.seq),complete:current().total().complete,
          fromSeq:active().filter(q=>q.query.fileEpoch===foreign.epoch).map(q=>Number(q.query.fromSeq)),
          foreignItems:foreign.items.filter(item=>item.uuid?.startsWith(foreignScope+':')).map(item=>item.uuid)};
        const foreignOK=foreignHeld&&foreignBefore.failed===true&&foreignBefore.end===0&&foreignBefore.seqs.length===0&&
          foreignBefore.complete===false&&!foreignBefore.pillPublished&&foreignBefore.marks===writes&&
          foreignAfter.fromSeq[1]===foreignBefore.end&&foreignAfter.state==='completeThrough'&&foreignAfter.complete===true&&
          foreignAfter.end===foreignAfter.completeThrough&&foreignAfter.end>=Math.min(...a.snapshot().rows.map(e=>e.seq))&&
          foreignAfter.seqs.length===foreignAfter.end&&foreignAfter.seqs.every((seq,index)=>seq===index)&&
          foreignAfter.foreignItems.length===0&&foreign.items.every((item,index)=>item.uuid===view.events[index].uuid);
        report(names.gap,gapOK&&foreignOK&&marksWrites(r).length===writes,
          {gap:{held:gapHeld,before:gapBefore,after:gapAfter},foreign:{held:foreignHeld,scopeRef:foreignScope,before:foreignBefore,after:foreignAfter}});

        r.renew(view.source);
        r.plan({id:'u26-old-epoch',tab:id,lane:'read',lean:true,match:q=>outlineAt(q,100),hold:true});
        await open();
        await until(()=>pending(r,'u26-old-epoch'),'old epoch continuation held');
        r.renew(view.source);
        r.plan({id:'u26-new-epoch-head',tab:id,lane:'read',lean:true,match:q=>outlineAt(q,0),hold:true});
        await open();
        await until(()=>pending(r,'u26-new-epoch-head'),'current epoch head held');
        release('u26-old-epoch');await frames(a);
        const notCompletedFromOld=!current().total().complete;
        release('u26-new-epoch-head');
        await until(()=>current()?.total().complete,'current epoch complete');
        report(names.epoch,notCompletedFromOld&&current().total().unread===roundKeys(view).length&&
          view.epoch!==oldEpoch&&marksWrites(r).length===writes,{epoch:view.epoch,requests:failureFacts(r)});
        report(names.identity,key!=null&&JSON.stringify(current().total().key)===JSON.stringify(key),
          {before:key,after:current().total().key,scope:'same stable identity despite renewed bindings and title'});

        const prior=current().total().unread,newRows=H.makeScaleFixture({source:wide.source,rows:wide.events.length+10}).events.slice(wide.events.length);
        view.events.push(...newRows);
        const next=a.api.state.delta;
        r.plan({id:'u26-held-tail',tab:id,lane:'read',match:q=>q.query.cursor===next,hold:true});
        const advancing=a.api.page(next,'delta');
        await until(()=>pending(r,'u26-held-tail'),'growth held at actual tail');
        const retained=entries(a),stillKnown=current().total().unread===prior;
        release('u26-held-tail');await advancing;await frames(a);
        report(names.tail,stillKnown&&current().total().complete&&current().total().unread===roundKeys(view).length&&
          retained.every(li=>entries(a).includes(li))&&marksWrites(r).length===writes,
          {before:prior,after:current().total(),expected:roundKeys(view).length});

        // Same permanent item stamps in a different projection are not outline
        // coverage from the live run. Keep the existing ordinary archive read.
        const archived=H.makeScaleFixture({source:'history',rows:wide.events.length});
        archived.sessionKey=view.sessionKey;
        archived.descriptor.key=view.sessionKey;
        archived.descriptor.archived.key=view.sessionKey;
        archived.descriptor.uuid=view.descriptor.uuid;
        archived.events=view.events.filter(e=>e.kind!=='result').map((e,seq)=>({...e,seq}));
        r.datasets.set('history',archived);
        await a.dispatch({type:'open',source:'history'});openPanel(a);
        await until(()=>current()?.outline().state==='completeThrough','same identity archive outline complete');
        report(names.identity+' · archive projection does not take the live coverage key',
          JSON.stringify(current().total().key)!==JSON.stringify(key)&&
          reads(r,id).some(q=>q.source==='history'&&!q.query.lean&&q.query.fromSeq==='0')&&marksWrites(r).length===writes,
          {live:key,archive:current().total().key});
      }finally{
        for(const {request} of r.pending.values())r.release(request.id);
        a.dispose();
      }
    });

    await arm('P3.1 actual page registration does not alternate writes and geometry per row',async()=>{
      const library=await H.makeLibraryFixture({count:10,fixture:sample,longNoteEvery:100});
      const r=H.makeReader({fixtures:[sample],origin:location.origin,library}),a=await mount('desktop','u26-work',r);
      try{
        await a.dispatch({type:'open',source:sample.source});openPanel(a);
        await until(()=>entries(a).length>0,'mounted actual Rounds entries');await frames(a);
        const pre=domJournal(a);
        try{a.api.controls();pre.ops.push({action:'controls returned'});await frames(a);}finally{pre.finish();}
        const visited=pre.ops.filter(op=>op.kind==='row'||op.kind==='list');
        report('P3.2 an unchanged pill pass visits and mutates no row or list entry',visited.length===0,
          {operations:visited.slice(0,12),observed:visited.length,pureVisitWitness:false});
        const head=a.d.getElementById('history-rounds-summary');
        const pill=a.d.getElementById('history-latest-badge'),beforeHead=head.textContent,beforePill=pill.textContent;
        const viewport=a.d.getElementById('history-viewport'),beforePlace=viewport.scrollTop;
        list(a).scrollTop=list(a).scrollHeight;
        list(a).dispatchEvent(new a.w.Event('scroll'));await frames(a);
        report('P3.8 list head counts its own viewport independently of the pill',
          list(a).scrollTop>0&&head.textContent!==beforeHead&&pill.textContent===beforePill&&viewport.scrollTop===beforePlace,
          {beforeHead,afterHead:head.textContent,beforePill,afterPill:pill.textContent});
        if(!panel(a).hidden)a.d.getElementById('history-rounds-close').click();
        const retained=new Set(rows(a).map(nodeId)),before=a.api.conversationSnapshot().coverage;
        const trace=domJournal(a);
        try{await a.api.toFirst();trace.ops.push({action:'First returned'});await frames(a);}finally{trace.finish();}
        const newKeys=new Set(rows(a).map(nodeId).filter(id=>!retained.has(id)));
        const sentinels=trace.ops.map((op,i)=>({...op,i})).filter(op=>op.action==='write'&&op.sentinel&&newKeys.has(op.id));
        const samples=trace.ops.map((op,i)=>({...op,i})).filter(op=>op.action==='geometry'&&newKeys.has(op.id));
        const split=sentinels.at(-1)?.i ?? -1;
        const flushes=sentinels.slice(0,-1).filter((op,i)=>trace.ops.slice(op.i+1,sentinels[i+1].i)
          .some(read=>read.action==='geometry'&&(newKeys.has(read.id)||read.id==='history-viewport')));
        // One bounded host flush is not the per-row chain. Count alternating
        // write groups, including geometry on a row end or the scroller.
        report('P3.1 actual page registration does not alternate writes and geometry per row',before.lo>0&&
          a.api.conversationSnapshot().coverage.lo===0&&newKeys.size>1&&sentinels.length>1&&
          flushes.length<2,
          {changed:newKeys.size,markerWrites:sentinels,samples,geometryBetweenMarkerWrites:flushes.map(op=>op.id),
            lastMarker:split,patches:observed.get(a.w)?.patches.slice(-8),frameOperations:trace.ops.slice(-12)});

        await arm('P3.3 page insert replace and removal visit only the changed round seam · replacement',async()=>{
          openPanel(a);await frames(a);
          const view=r.datasets.get(sample.source),reply=view.events[11],before=entries(a),target=reply.star.key;
          const eligible=new Set(before.filter(li=>li.dataset.round===target).map(nodeId)),delta=a.api.state.delta;
          const replacement={...reply,text:'Exact replacement prose on the represented reply',textBytes:48};
          replacement.textBytes=H.bytes(replacement.text);
          r.plan({id:'u26-replace-seam',tab:a.id,lane:'read',match:q=>q.query.cursor===delta,
            reply:page(view,[],{deltaCursor:delta,eventUpdates:[replacement]})});
          const trace=domJournal(a);
          try{await a.api.page(delta,'delta');await frames(a);}finally{trace.finish();}
          const unchanged=trace.ops.filter(op=>op.kind==='list'&&op.action!=='geometry'&&!eligible.has(op.id));
          const landed=entries(a).some(li=>li.dataset.round===target&&li.textContent.includes(replacement.text));
          report('P3.3 page insert replace and removal visit only the changed round seam · replacement',
            eligible.size>0&&landed&&unchanged.length===0&&before.every(li=>entries(a).includes(li)),
            {target,affected:[...eligible],landed,received:!!response(r,'u26-replace-seam'),
              unchangedOperations:unchanged.length,pureVisitWitness:false,example:unchanged.slice(0,8)});
        });

        await arm('P3.7 a note delta updates the one conversation badge without scanning unrelated rows',async()=>{
          openPanel(a);await frames(a);
          const store=a.w.opcItemStars,key=Object.keys(library.entries).find(item=>entries(a).some(li=>li.noteItem?.key===item));
          if(!key)throw Error('fixture note has no listed carrier');
          const before=entries(a),affected=new Set(before.filter(li=>li.noteItem?.key===key).map(nodeId));
          const noteBadge=a.d.getElementById('history-notes-badge'),beforeBadge=noteBadge.textContent;
          const noteCount=text=>[...text.matchAll(/[↑●↓](\d+)/g)].reduce((total,m)=>total+Number(m[1]),0);
          const expectedCount=Object.values(library.entries).filter(e=>e.session===sample.sessionKey&&e.note).length;
          const trace=domJournal(a),words='Exact changed Rounds note from the isolated Library';
          try{await store.saveNote(key,words);await frames(a);}finally{trace.finish();}
          const other=trace.ops.filter(op=>op.kind==='list'&&op.action!=='geometry'&&!affected.has(op.id));
          const saved=r.mutations.filter(m=>m.kind==='item'&&m.key===key&&m.committed.note===words);
          report('P3.7 a note delta updates the one conversation badge without scanning unrelated rows',
            saved.length===1&&!noteBadge.hidden&&noteCount(beforeBadge)===expectedCount&&noteCount(noteBadge.textContent)===expectedCount&&
            entries(a).some(li=>li.noteItem?.key===key&&li.textContent.includes(words))&&other.length===0,
            {saved:saved.length,otherVisits:other.length,affected:[...affected],expectedCount,beforeBadge,afterBadge:noteBadge.textContent,pureVisitWitness:false});
        });

        await arm('P3.13 an interrupted page walk leaves the last readable run and round list',async()=>{
          const view=r.datasets.get(sample.source),ranged=80,oldCursor=a.api.state.delta;
          if(!panel(a).hidden)a.d.getElementById('history-rounds-close').click();
          r.plan({id:'u26-short-open',tab:a.id,lane:'read',match:q=>!q.query.lean&&!q.query.cursor,
            reply:page(view,view.events.slice(0,ranged),{hasMore:true,rowsAhead:true,nextCursor:'u26-owed-page',deltaCursor:oldCursor})});
          await a.dispatch({type:'open',source:sample.source});openPanel(a);
          const kept=rows(a),before=a.api.conversationSnapshot().coverage,keys=ledger(a)?.rounds.map(e=>e.info?.readKey);
          const markCount=marksWrites(r).length;
          r.plan({id:'u26-page-failure',tab:a.id,lane:'read',match:q=>q.query.cursor==='u26-owed-page',
            status:503,error:'fixture ordinary page unavailable'});
          await a.api.loadNewer();await frames(a);
          report('P3.13 an interrupted page walk leaves the last readable run and round list',
            response(r,'u26-page-failure')?.status===503&&kept.length>0&&kept.every((n,i)=>rows(a)[i]===n)&&
            JSON.stringify(a.api.conversationSnapshot().coverage)===JSON.stringify(before)&&
            JSON.stringify(ledger(a)?.rounds.map(e=>e.info?.readKey))===JSON.stringify(keys)&&marksWrites(r).length===markCount,
            {before,after:a.api.conversationSnapshot().coverage,requests:failureFacts(r)});
        });
      }finally{a.dispose();}
    });

    await arm('P3.3 page insert replace and removal visit only the changed round seam · append and eviction',async()=>{
      const data=H.makeScaleFixture({source:'host-stored',rows:130});
      data.descriptor.realRole='manager';
      const r=H.makeReader({fixtures:[data],origin:location.origin}),id='u26-seam';
      // The injected model fixture bound makes a real remove patch reachable.
      // The test neither prescribes a production limit nor asserts an eviction count.
      const a=await mount('desktop',id,r,{limits:{maxResidentRows:80}});
      try{
        await a.dispatch({type:'open',source:data.source});
        a.api.setFollow(false,{byScroll:true});
        openPanel(a);await until(()=>entries(a).length>20,'populated list before the append');await frames(a);
        list(a).dispatchEvent(new a.w.WheelEvent('wheel',{bubbles:true}));
        const modelBefore=a.api.conversationSnapshot();
        const old={lo:modelBefore.coverage.lo,hi:modelBefore.coverage.hi,count:modelBefore.order.length};
        const stableKeys=new Set(data.events.filter(e=>e.seq>=old.lo+20&&e.seq<=old.hi-20).map(e=>e.star?.key).filter(Boolean));
        const peers=entries(a).filter(li=>stableKeys.has(li.dataset.round));
        const peerIds=new Set(peers.map(nodeId)),watch=observed.get(a.w),beforePatch=watch.patches.length;
        const view=r.datasets.get(data.source),next=a.api.state.delta;
        const added=H.makeScaleFixture({source:data.source,rows:data.events.length+10}).events.slice(data.events.length);
        view.events.push(...added);
        const beforeWrites=marksWrites(r).length,trace=domJournal(a);
        try{await a.api.page(next,'delta');await frames(a);}finally{trace.finish();}
        const hit=trace.ops.filter(op=>op.kind==='list'&&op.action!=='geometry'&&peerIds.has(op.id));
        const patches=watch.patches.slice(beforePatch),after=a.api.conversationSnapshot().coverage;
        const reached=patches.some(p=>p.phase==='rows'&&p.append>0&&p.remove>0);
        report('P3.3 page insert replace and removal visit only the changed round seam · append and eviction',
          reached&&peers.length>0&&peers.every(li=>entries(a).includes(li))&&after.hi>old.hi&&
          hit.length===0&&marksWrites(r).length===beforeWrites,
          {old,after,patches,peerEntries:peers.length,peerOperations:hit.length,example:hit.slice(0,8),pureVisitWitness:false},
          reached&&peers.length?'behavioral red':'unperformed');
      }finally{a.dispose();}
    });

    await arm('P4.15 MN9 History names its wake without a receipt or live read · actual archive',async()=>{
      const hist=H.makeScaleFixture({source:'history',rows:120});
      const wake=hist.events[0],reply=hist.events[1];
      hist.descriptor.realRole='manager';
      Object.assign(wake,{kind:'task',text:'<task-notification><summary>Background command &quot;archive check&quot; completed</summary></task-notification>'});
      delete wake.star;
      // History has no live receipts or a live route for this archived projection.
      hist.events.forEach(e=>{if(e.kind==='result'){e.kind='system';delete e.receipt;}});
      const r=H.makeReader({fixtures:[hist],origin:location.origin}),a=await mount('desktop','u26-archive',r);
      try{
        await a.dispatch({type:'open',source:hist.source});
        const before=reads(r,a.id).length;openPanel(a);
        await until(()=>entries(a).some(li=>li.dataset.round===reply.star.key),'receipt-less History reply in the real list');
        const rendered=entries(a).find(li=>li.dataset.round===reply.star.key);
        const outline=reads(r,a.id).slice(before);
        report('P4.15 MN9 History names its wake without a receipt or live read · actual archive',
          rendered.textContent.includes('archive check')&&!ledger(a)?.live&&outline.length>0&&outline.every(q=>q.path==='/api/history/events'&&!q.query.lean)&&
          r.requests.every(q=>q.method!=='POST'&&q.path!=='/api/claude/state'),
          {key:reply.star.key,reads:outline.map(q=>q.url)});
        report('P4.24 live Manager opens start outline and other views use list open · ordinary archive',
          reads(r,a.id).slice(0,before).every(q=>q.query.fromSeq!=='0')&&
          outline.some(q=>q.path==='/api/history/events'&&q.query.fromSeq==='0'&&!q.query.lean));
      }finally{a.dispose();}
    });

    await arm('P4.16 MN9 limit rows retain boundary identity and represented key · actual viewer',async()=>{
      const data=H.makeScaleFixture({source:'host-stored',rows:13});
      data.descriptor.realRole='manager';
      const held=data.events[11],notice=data.events[8];
      // The response-limit substitution from conversation_rows.limit_row leaves
      // the existing native stamp and byte witness. The Python test exercises
      // that producer, not the inert transport in this browser arm.
      Object.assign(held,{status:'response-limit',text:null,semanticKind:'assistant',
        prose:{availability:'unavailable',hasProse:true},bodyBytes:9000000,limitBytes:8388608});
      Object.assign(notice,{semanticKind:'system',prose:{availability:'stored',hasProse:false}});
      const r=H.makeReader({fixtures:[data],origin:location.origin}),a=await mount('desktop','u26-limit',r);
      try{
        await a.dispatch({type:'open',source:data.source});
        await a.dispatch({type:'markRefresh'});
        openPanel(a);await frames(a);
        const record=a.api.conversationSnapshot().rowsById.get(held.recordRef) || a.api.state.rows.get(held.recordRef);
        const represented=ledger(a)?.rounds.find(e=>e.info?.readKey===held.star.key);
        const delivered=reads(r,a.id).some(q=>q.reply?.events?.some(e=>e.seq===held.seq&&e.status==='response-limit'));
        report('P4.16 MN9 limit rows retain boundary identity and represented key · actual viewer',
          delivered&&record?.seq===held.seq&&represented?.info?.seq===held.seq&&
          entries(a).some(li=>li.querySelector('button.round-read')?.readKey===held.star.key)&&marksWrites(r).length===0,
          {delivered,resident:record?.seq,represented:represented?.info?.seq,expected:held.seq,key:held.star.key});
      }finally{a.dispose();}
    });

    await arm('P4.32 MN9 two viewers converge on the same explicit marked round',async()=>{
      const data=H.makeScaleFixture({source:'host-stored',rows:13});data.descriptor.realRole='manager';
      const library=await H.makeLibraryFixture({count:8,fixture:data});
      const r=H.makeReader({fixtures:[data],origin:location.origin,library}),
        storage=H.makeStorage({refine_provider:'openrouter',refine_openrouter_api_key:'inert',refine_openrouter_model:'anthropic/claude-opus-5.5'});
      const a=await mount('desktop','u26-tab-A',r,{storage}),b=await mount('desktop','u26-tab-B',r,{storage});
      const key=data.events[1].star.key,noteKey=Object.keys(library.entries).find(k=>k!==key&&library.entries[k].role==='assistant');
      r.marks.set('round-reads:'+data.sessionKey,{entries:{[key]:{read:false,at:1}},revision:1});
      const dot=actor=>entries(actor).map(li=>li.querySelector('button.round-read')).find(button=>button?.readKey===key);
      try{
        await Promise.all([a,b].map(actor=>actor.dispatch({type:'open',source:data.source})));
        for(const actor of [a,b]){
          await actor.dispatch({type:'markRefresh'});openPanel(actor);await frames(actor);
        }
        if(dot(a)?.textContent!=='●'||dot(b)?.textContent!=='●'){
          report('P4.32 MN9 two viewers converge on the same explicit marked round',false,
            {reason:'initial captured dot not rendered',viewers:[a,b].map(actor=>({id:actor.id,hidden:panel(actor).hidden,
              entries:entries(actor).length,markStatus:actor.w.opcMarks.kind('round-reads').status(),ledger:ledger(actor)?.rounds.map(e=>[e.info.readKey,e.read])}))},'unperformed');
          return;
        }
        dot(a).click();
        await until(()=>marksWrites(r).some(q=>q.status===200),'one explicit dot publication');
        await b.dispatch({type:'markRefresh'});
        const posts=marksWrites(r);
        report('P4.32 MN9 two viewers converge on the same explicit marked round',
          posts.length===1&&posts[0].tab===a.id&&posts[0].body.session===data.sessionKey&&
          JSON.stringify(posts[0].body.set)===JSON.stringify({[key]:true})&&
          dot(a)?.textContent==='○'&&dot(b)?.textContent==='○');

        await arm('P4.33 MN9 background RA&S repaints the exact retained note without altering marks',async()=>{
          await a.dispatch({type:'noteOpen',key:noteKey,text:'A fixture note while the other tab is reading',takeBack:true});
          await until(()=>!b.editor.w.opcComposer.get().state().owner,'MN9 former note owner observes Take back');
          observations.push({probe:'P4.33-background-note-explicit-take-back',owner:a.editor.w.opcComposer.get().state().owner,
            formerOwner:b.editor.w.opcComposer.get().state().owner,note:a.snapshot().noteEditor});
          r.plan({id:'u26-ras',tab:a.id,path:'/__fixture__/refine',hold:true});
          await a.dispatch({type:'noteRAS'});
          await until(()=>pending(r,'u26-ras'),'background fixture Refine held');
          const kept=entries(b),before=marksWrites(r).length,beforeNote=b.w.opcItemStars.noteOf(noteKey);
          r.release('u26-ras');
          await until(()=>r.mutations.some(m=>m.kind==='item'&&m.key===noteKey&&m.committed.note!==beforeNote),'one exact background note save');
          await b.w.opcItemStars.refresh();await frames(b);
          const changed=r.mutations.filter(m=>m.kind==='item');
          report('P4.33 MN9 background RA&S repaints the exact retained note without altering marks',
            kept.length>0&&kept.every((node,i)=>entries(b)[i]===node)&&changed.length===1&&
            changed[0].key===noteKey&&b.w.opcItemStars.noteOf(noteKey)===changed[0].committed.note&&
            entries(b).some(li=>li.noteItem?.key===noteKey&&li.textContent.includes(changed[0].committed.note))&&
            marksWrites(r).length===before&&dot(b)?.textContent==='○');
        });
        await arm('P4.34 MN9 pane restart preserves stamped reads and does not certify an old outline',async()=>{
          const before=marksWrites(r).length,oldFrame=a.w;
          r.restart(data.source);await a.dispatch({type:'paneReset'});openPanel(a);
          await until(()=>dot(a)?.textContent==='○','committed read on actual remount');
          report('P4.34 MN9 pane restart preserves stamped reads and does not certify an old outline · retained stamp',
            a.w!==oldFrame&&marksWrites(r).length===before&&ledger(a)?.rounds.some(e=>e.info?.readKey===key&&e.read===true),
            {certificateFromStaleRequest:'not exercised in this remount control'});
          const name='P4.34 MN9 pane restart preserves stamped reads and does not certify an old outline · held old response';
          if(!gate(name,a.w))return;
          const view=r.datasets.get(data.source);
          view.events=H.makeScaleFixture({source:data.source,rows:134}).events;
          r.renew(data.source);
          const oldEpoch=view.epoch,old='u26-before-restart',fresh='u26-after-restart';
          const beginning=q=>q.query.fromSeq==='0'&&!!q.query.fileEpoch;
          r.plan({id:old,tab:a.id,lane:'read',lean:true,match:beginning,hold:true});
          await a.dispatch({type:'open',source:data.source});openPanel(a);
          await until(()=>pending(r,old),'old outline page held before restart');
          r.restart(data.source);r.renew(data.source);
          r.plan({id:fresh,tab:a.id,lane:'read',lean:true,match:beginning,hold:true});
          await a.dispatch({type:'paneReset'});openPanel(a);
          await until(()=>pending(r,fresh),'new outline page held after restart');
          const now=()=>moduleInstance(a.w,a);
          const oldStillPending=pending(r,old);
          if(oldStillPending)r.release(old);
          await frames(a);
          const stayedPartial=now()?.total().complete===false;
          r.release(fresh);
          await until(()=>now()?.total().complete&&dot(a)?.textContent==='○','current outline and retained stamped read');
          report(name,stayedPartial&&a.api.conversationSnapshot().epoch!==oldEpoch&&marksWrites(r).length===before,
            {oldStillPending,stayedPartial,oldEpoch,currentEpoch:a.api.conversationSnapshot().epoch,journal:failureFacts(r)});
        });
        await arm('P4.31 only recorded Manager conversations get round read state · unknown role',async()=>{
          const view=r.datasets.get(data.source),before=r.requests.length,marks=marksWrites(r).length;
          view.descriptor.role='unknown';view.descriptor.displayRole='unknown';delete view.descriptor.realRole;
          await b.dispatch({type:'open',source:data.source});openPanel(b);await frames(b);
          const asks=r.requests.slice(before).filter(q=>q.tab===b.id&&q.path===marksRoute&&q.query.of);
          report('P4.31 only recorded Manager conversations get round read state · unknown role',
            b.api.state.session?.role==='unknown'&&entries(b).length>0&&!dot(b)&&
            !list(b).querySelector('button.round-read')&&!!list(b).querySelector('.round-star')&&
            ledger(b)?.total===0&&asks.length===0&&marksWrites(r).length===marks,
            {title:view.descriptor.title,role:b.api.state.session?.role,watchedReads:asks.length});
        });
      }finally{
        for(const {request} of r.pending.values())r.release(request.id);
        a.dispose();b.dispose();
      }
    });

    // T26b adds independent P3 boundaries. All T26 bodies, waits and predicates above stay unchanged.
    async function p3Dock(a){
      const toggle=a.editor.d.querySelector('[data-pane-toggle="rounds"]');
      if(!toggle)throw Error('The actual editor has no Rounds toggle');
      if(toggle.getAttribute('aria-pressed')!=='true')toggle.click();
      await until(()=>a.api.state.roundsDocked&&entries(a).length,'actual docked list');
      list(a).dispatchEvent(new a.w.WheelEvent('wheel',{bubbles:true}));
      await frames(a);
    }
    const p3Posts=r=>r.requests.filter(q=>q.method==='POST');
    const p3Rows=a=>new Map([...a.api.state.rows.values()].map(row=>[nodeId(row.node),row]));
    const p3Window=a=>a.api.conversationSnapshot().order.join('\n');
    function p3Data(count=134){
      const data=H.makeScaleFixture({source:'host-stored',rows:count,seed:'u26-p3-acceptance'});
      data.descriptor.realRole='manager';
      return data;
    }

    await arm('P3.18 a conversation scroll repaints no list entry and writes no row',async()=>{
      const data=p3Data(),r=H.makeReader({fixtures:[data],origin:location.origin}),a=await mount('desktop','p3-scroll',r);
      try{
        await a.dispatch({type:'open',source:data.source});a.api.setFollow(false,{byScroll:true});await p3Dock(a);
        const v=a.d.getElementById('history-viewport'),kept=entries(a),top=list(a).scrollTop,
          focus=a.d.activeElement,posts=p3Posts(r).length,window=p3Window(a);
        const trace=domJournal(a);
        try{v.scrollTop=Math.floor((v.scrollHeight-v.clientHeight)*0.45);await frames(a);}finally{trace.finish();}
        const forbidden=trace.ops.filter(op=>op.kind==='list'||op.kind==='row'&&(op.action==='write'||op.action==='mutation'));
        report('P3.18 a conversation scroll repaints no list entry and writes no row',
          v.scrollTop>0&&p3Window(a)===window&&kept.every((li,i)=>entries(a)[i]===li)&&
          list(a).scrollTop===top&&a.d.activeElement===focus&&p3Posts(r).length===posts&&forbidden.length===0,
          {forbidden:forbidden.length,example:forbidden.slice(0,12),
            allowedRowVisits:trace.ops.filter(op=>op.kind==='row'&&(op.action==='visit'||op.action==='geometry')).length});
      }finally{a.dispose();}
    });

    await arm('P3.22 one mark change repaints only the conversation rows that carry its read key',async()=>{
      const data=p3Data(44),r=H.makeReader({fixtures:[data],origin:location.origin}),a=await mount('desktop','p3-one-mark',r);
      try{
        await a.dispatch({type:'open',source:data.source});await frames(a);
        const map=p3Rows(a),target=[...map.values()].find(row=>row.starData?.key&&a.api.state.readKeys?.has(row.starData.key));
        if(!target)throw Error('A real conversation read-key carrier is required');
        const key=target.starData.key,allowed=new Set([...map].filter(([,row])=>row.starData?.key===key).map(([id])=>id)),
          client=a.w.opcMarks.kind('round-reads'),value=!a.api.state.readKeys.get(key).read,posts=p3Posts(r).length;
        const trace=domJournal(a);
        try{await client.set(key,value);await frames(a);}finally{trace.finish();}
        const peers=trace.ops.filter(op=>op.kind==='row'&&!allowed.has(op.id));
        const writes=p3Posts(r).slice(posts);
        report('P3.22 one mark change repaints only the conversation rows that carry its read key',
          allowed.size>0&&[...map.values()].filter(row=>row.starData?.key===key).every(row=>
            row.read?.dataset.read===String(value)&&(!row.readEnd||row.readEnd.dataset.read===String(value)))&&
          writes.length===1&&writes[0].path===marksRoute&&JSON.stringify(writes[0].body.set)===JSON.stringify({[key]:value})&&peers.length===0,
          {key,allowed:[...allowed],peerOperations:peers.length,example:peers.slice(0,12),writes:writes.map(q=>({path:q.path,body:q.body}))});
      }finally{a.dispose();}
    });

    await arm('P3.23 a read-state notice reads no noted row and leaves the notes badge as it was',async()=>{
      const data=p3Data(44),library=await H.makeLibraryFixture({count:10,fixture:data,longNoteEvery:100}),
        r=H.makeReader({fixtures:[data],origin:location.origin,library}),a=await mount('desktop','p3-notes-key',r);
      try{
        await a.dispatch({type:'open',source:data.source});await frames(a);
        const map=p3Rows(a),noted=new Set([...map].filter(([,row])=>row.starData?.key&&a.w.opcItemStars.noteOf(row.starData.key)).map(([id])=>id)),
          badge=a.d.getElementById('history-notes-badge'),before={text:badge.textContent,hidden:badge.hidden},
          entry=ledger(a).rounds.find(entry=>entry.info.readKey),posts=p3Posts(r).length;
        if(noted.size<2||before.hidden)throw Error('The real fixture must have multiple mounted noted rows');
        const trace=domJournal(a);
        try{await a.w.opcMarks.kind('round-reads').set(entry.info.readKey,!entry.read);await frames(a);}finally{trace.finish();}
        const geometry=trace.ops.filter(op=>op.kind==='row'&&op.action==='geometry'&&noted.has(op.id)),
          writes=p3Posts(r).slice(posts);
        report('P3.23 a read-state notice reads no noted row and leaves the notes badge as it was',
          badge.textContent===before.text&&badge.hidden===before.hidden&&geometry.length===0&&writes.length===1&&writes[0].path===marksRoute,
          {before,after:{text:badge.textContent,hidden:badge.hidden},noted:[...noted],geometry:geometry.length,example:geometry.slice(0,12)});
      }finally{a.dispose();}
    });

    // Keep the authorized facade cost visible, rather than dropping every operation on a star-shaped node.
    // The original domJournal supplies the count. This second observer only attributes its mutation records.
    function p3FacadeJournal(a,registered){
      const trace=domJournal(a),w=a.w,restore=[],mutations=[],facade=[];
      const who=node=>{
        if(node?.nodeType!==1)return null;
        const row=node.closest('#history-events > article'),li=node.closest('#history-rounds-list > li');
        return row?{kind:'row',id:nodeId(row)}:li?{kind:'list',id:nodeId(li)}:null;
      };
      const take=(records,own=false)=>{
        for(const record of records){const at=who(record.target);if(at)mutations.push({...at,prop:record.attributeName||record.type,facade:own});}
      };
      const observer=new w.MutationObserver(records=>take(records));
      for(const root of [a.d.getElementById('history-events'),list(a)])observer.observe(root,{subtree:true,attributes:true,childList:true});
      const inPaint=()=>{const stack=String(new Error().stack);return /\bat paint \(/.test(stack)&&/\bat paintAll \(/.test(stack)&&/\bat emit \(/.test(stack);};
      function call(node,member,fn,args){
        take(observer.takeRecords());
        const own=inPaint(),start=trace.ops.length;
        const result=Reflect.apply(fn,node,args);
        if(own){
          facade.push({...who(node),target:nodeId(node),member});
          for(let i=start;i<trace.ops.length;i++)if(trace.ops[i].action!=='mutation')trace.ops[i].facade=true;
        }
        take(observer.takeRecords(),own);
        return result;
      }
      for(const node of registered){
        const original=node.setAttribute;
        node.setAttribute=function(name,...args){
          if(name==='aria-pressed'||name==='aria-label')return call(this,name,original,[name,...args]);
          return original.call(this,name,...args);
        };
        restore.push(()=>{delete node.setAttribute;});
        for(const member of ['hidden','textContent','title']){
          let proto=node,descriptor;
          while(proto&&!(descriptor=Object.getOwnPropertyDescriptor(proto,member)))proto=Object.getPrototypeOf(proto);
          if(!descriptor?.set||!descriptor?.get)continue;
          const own=Object.getOwnPropertyDescriptor(node,member);
          Object.defineProperty(node,member,{configurable:true,get(){return descriptor.get.call(this);},
            set(value){return call(this,member,descriptor.set,[value]);}});
          restore.push(()=>own?Object.defineProperty(node,member,own):delete node[member]);
        }
        const tokens=node.classList,own=Object.getOwnPropertyDescriptor(tokens,'toggle'),toggle=tokens.toggle;
        tokens.toggle=function(token,...args){
          if(token!=='opc-starred')return toggle.call(this,token,...args);
          return call(node,'opc-starred',function(...values){return toggle.apply(tokens,values);},[token,...args]);
        };
        restore.push(()=>own?Object.defineProperty(tokens,'toggle',own):delete tokens.toggle);
      }
      return {ops:trace.ops,facade,finish(){
        trace.finish();take(observer.takeRecords());observer.disconnect();
        for(const undo of restore.reverse())undo();
        const raw=trace.ops.filter(op=>op.action==='mutation'&&(op.kind==='row'||op.kind==='list'));
        if(raw.length!==mutations.length||raw.some((op,i)=>op.kind!==mutations[i].kind||op.id!==mutations[i].id||op.prop!==mutations[i].prop))
          throw Error('Facade mutation attribution differs from the original domJournal');
        raw.forEach((op,i)=>{if(mutations[i].facade)op.facade=true;});
      }};
    }

    await arm('P3.21 one star change touches only that item row and its list entries',async()=>{
      const data=p3Data(44),registered=new Set(),library={schemaVersion:1,entries:{},bodies:{}};
      // Seed every represented message so any picked target can save, without adding initial stars or notes.
      for(const event of data.events.filter(event=>event.star?.key)){
        const body={schemaVersion:1,kind:'message',text:event.text,availability:'full'},hash=await H.hashFixture(body);
        library.entries[event.star.key]={kind:'message',role:event.kind,session:data.sessionKey,time:event.time,
          starred:false,availability:'full',hash};
        library.bodies[hash]=body;
      }
      const r=H.makeReader({fixtures:[data],origin:location.origin,library});
      const capture=(w,src)=>{
        onAsset(w,src);
        if(!/(?:^|\/)item-stars\.js$/.test(src))return;
        const store=w.opcItemStars;
        w.opcItemStars={...store,button(...args){const node=store.button.apply(this,args);registered.add(node);return node;},
          itemMenu(...args){const node=store.itemMenu.apply(this,args);registered.add(node);return node;}};
        Object.defineProperty(w.opcItemStars,'available',{get:()=>store.available});
      };
      const a=await mount('desktop','p3-one-star',r,{onAsset:capture});
      try{
        await a.dispatch({type:'open',source:data.source});await p3Dock(a);
        const map=p3Rows(a),target=[...map.values()].find(row=>row.starData?.key&&row.speakEvent?.kind==='assistant');
        if(!target)throw Error('A represented conversation item is required');
        const item=target.starData,key=item.key,rowIds=new Set([...map].filter(([,row])=>row.starData?.key===key).map(([id])=>id)),
          listIds=new Set(entries(a).filter(li=>li.noteItem?.key===key).map(nodeId)),kept=entries(a),posts=p3Posts(r).length,
          top=list(a).scrollTop,focus=a.d.activeElement,value=!a.w.opcItemStars.isStarred(key);
        const trace=p3FacadeJournal(a,registered);
        try{await a.w.opcItemStars.set(item,value);await frames(a);}finally{trace.finish();}
        const counted=trace.ops.filter(op=>(op.kind==='row'||op.kind==='list')&&!op.facade),
          peers=counted.filter(op=>op.kind==='row'?!rowIds.has(op.id):!listIds.has(op.id)),writes=p3Posts(r).slice(posts);
        report('P3.21 one star change touches only that item row and its list entries',
          a.w.opcItemStars.isStarred(key)===value&&listIds.size>0&&peers.length===0&&
          kept.every((li,i)=>entries(a)[i]===li)&&list(a).scrollTop===top&&a.d.activeElement===focus&&
          writes.length===1&&writes[0].path==='/api/marks/item-favorites'&&writes[0].body.key===key,
          {key,affectedRows:[...rowIds],affectedEntries:[...listIds],peerOperations:peers.length,example:peers.slice(0,12),
            facadePaint:{count:trace.facade.length,journalOperations:trace.ops.filter(op=>op.facade).length,example:trace.facade.slice(0,12)}});
      }finally{a.dispose();}
    });

    await arm('P3.24 a changed list pass reads list geometry in one batch after its writes',async()=>{
      const data=p3Data(),r=H.makeReader({fixtures:[data],origin:location.origin}),a=await mount('desktop','p3-list-phases',r);
      try{
        await a.dispatch({type:'open',source:data.source});a.api.setFollow(false,{byScroll:true});await p3Dock(a);
        list(a).scrollTop=Math.floor(list(a).scrollHeight/2);await frames(a);
        const view=r.datasets.get(data.source),old=entries(a),next=a.api.state.delta,
          added=H.makeScaleFixture({source:data.source,rows:data.events.length+10}).events.slice(data.events.length);
        const overflow=added.find(event=>event.kind==='assistant'&&event.star);
        overflow.text=Array.from({length:9},(_,i)=>'Changed preview line '+i+'.').join('\n');overflow.textBytes=H.bytes(overflow.text);
        view.events.push(...added);
        const lib=a.w.opcSeenLatest,calls=[],posts=p3Posts(r).length;
        a.w.opcSeenLatest={...lib,paintRounds(...args){
          if(args[0]!==list(a))return lib.paintRounds.apply(this,args);
          const trace=domJournal(a);
          try{return lib.paintRounds.apply(this,args);}finally{trace.finish();calls.push(trace.ops);}
        }};
        try{await a.api.page(next,'delta');await frames(a);}finally{a.w.opcSeenLatest=lib;}
        const details=calls.map(ops=>{
          const work=ops.filter(op=>op.kind==='list'||op.kind==='host'),first=work.findIndex(op=>op.action==='write'||op.action==='mutation');
          const after=first<0?[]:work.slice(first),geometry=after.filter(op=>op.action==='geometry');
          let batches=0,reading=false;
          for(const op of after){
            if(op.action==='geometry'){if(!reading)batches++;reading=true;}
            else if(op.action==='write'||op.action==='mutation')reading=false;
          }
          return {firstWrite:first,postWriteGeometry:geometry.length,batches,
            order:after.filter(op=>['write','mutation','geometry'].includes(op.action)).slice(-24)};
        });
        report('P3.24 a changed list pass reads list geometry in one batch after its writes',
          entries(a).length>old.length&&old.every(li=>entries(a).includes(li))&&
          details.some(pass=>pass.firstWrite>=0&&pass.postWriteGeometry>0)&&details.every(pass=>pass.batches<=1)&&p3Posts(r).length===posts,
          {invocations:details,arrived:overflow.uuid,oldEntries:old.length,newEntries:entries(a).length});
      }finally{a.dispose();}
    });

    await arm('P3.19 an amber cue still clears through the observer when nothing else changes',async()=>{
      const observations=[];
      for(const mode of ['ordinary scroll','observer without scroll']){
        const data=p3Data(3);
        for(const event of data.events){event.text='Short fixture prose '+event.seq+'.';event.textBytes=H.bytes(event.text);}
        data.events[2].thinking[0].text=('An existing thinking block above the live arrival.\n\n').repeat(90);
        const r=H.makeReader({fixtures:[data],origin:location.origin}),notice={count:0,results:[]};
        // Existing explicit reads leave the live cue, rather than unread red, visible on the actual pill.
        r.marks.set('round-reads:'+data.sessionKey,{revision:1,entries:Object.fromEntries(
          data.events.filter(event=>event.kind==='assistant'&&event.star).map(event=>[event.star.key,{read:true,at:1}]))});
        const capture=(w,src)=>{
          onAsset(w,src);
          if(!/(?:^|\/)seen-latest\.js$/.test(src))return;
          const lib=w.opcSeenLatest;
          w.opcSeenLatest={...lib,create(viewport,options={}){return lib.create.call(this,viewport,{...options,
            onChange(...args){
              notice.count++;const result=options.onChange?.(...args);
              if(notice.snapshot)notice.results.push(notice.snapshot());
              return result;
            }});}};
        };
        const a=await mount('desktop','p3-cue-'+observations.length,r,{onAsset:capture});
        notice.snapshot=()=>({working:ledger(a)?.working,fresh:ledger(a)?.fresh,
          unseen:a.d.getElementById('history-latest-badge').dataset.unseen||'',sameItems:a.api.state.roundItems===notice.items});
        try{
          await a.dispatch({type:'open',source:data.source});a.api.setFollow(false,{byScroll:true});
          const thinking=a.api.state.rows.get(data.events[2].recordRef)?.thinking?.[0]?.node,
            v=a.d.getElementById('history-viewport');
          if(!thinking)throw Error('An actual thinking disclosure is required');
          thinking.open=true;v.scrollTop=0;await frames(a);
          const view=r.datasets.get(data.source),next=a.api.state.delta,base=H.makeScaleFixture({source:data.source,rows:data.events.length+1}).events[data.events.length],
            arriving={...base,kind:'assistant',originKind:'assistant',isMeta:false,partial:true,star:null,
              text:'A live unfinished arrival below the expanded thinking.',textBytes:55,thinking:[],calls:[]};
          arriving.textBytes=H.bytes(arriving.text);view.events.push(arriving);
          r.plan({id:'p3-arrival-'+mode,tab:a.id,lane:'read',match:q=>q.query.cursor===next,
            reply:page(view,[arriving],{deltaCursor:next})});
          await a.api.page(next,'delta');await frames(a);
          const live=a.api.state.rows.get(arriving.recordRef),end=live.node.querySelector('.seen-end'),badge=a.d.getElementById('history-latest-badge'),
            before={amber:ledger(a).working&&badge.dataset.unseen==='true',fresh:ledger(a).fresh,
              unseen:badge.dataset.unseen||'',notices:notice.count,resultCount:notice.results.length},posts=p3Posts(r).length;
          notice.items=a.api.state.roundItems;
          let scrolls=0;const scrolled=()=>scrolls++;v.addEventListener('scroll',scrolled);
          if(mode==='ordinary scroll')v.scrollTop=v.scrollHeight;else thinking.open=false;
          await frames(a);
          const bounds=end.getBoundingClientRect(),viewport=v.getBoundingClientRect(),entered=bounds.top<=viewport.bottom+4&&bounds.bottom>=viewport.top;
          if(entered)await until(()=>!ledger(a).working||mode==='observer without scroll'&&scrolls>0,'actual cue clears after the layout change');
          v.removeEventListener('scroll',scrolled);
          const reachable=mode==='ordinary scroll'||entered&&scrolls===0;
          const callbacks=notice.results.slice(before.resultCount),cleared=!ledger(a).working&&!ledger(a).fresh&&!badge.dataset.unseen;
          observations.push({mode,before,entered,scrolls,notices:notice.count-before.notices,reachable,
            cleared,unseen:badge.dataset.unseen||'',callbacks,posts:p3Posts(r).length-posts,
            passed:reachable&&before.amber&&before.fresh&&cleared&&a.api.state.roundItems===notice.items&&p3Posts(r).length===posts&&
              (mode==='ordinary scroll'||notice.count>before.notices&&callbacks.some(call=>!call.working&&!call.fresh&&!call.unseen&&call.sameItems))});
        }finally{a.dispose();}
      }
      const observer=observations[1];
      if(!observer.reachable)report('P3.19 observer-only arm · end enters without a viewport scroll event',false,observer,'unreachable');
      report('P3.19 an amber cue still clears through the observer when nothing else changes',
        observations[0].passed&&(!observer.reachable||observer.passed),
        {arms:observations.map(observation=>({...observation,status:observation.reachable?(observation.passed?'passed':'failed'):'unreachable'}))});
    });

    await arm('P3.20 an outline that settles without new rows still updates Mark all read and the Programs total',async()=>{
      const data=p3Data(),r=H.makeReader({fixtures:[data],origin:location.origin}),id='p3-settled-empty';
      const ordinary='p3-retained-ordinary',end=data.events.length;
      // The Programs/provisional walk and the selected current-epoch walk are independent.
      // Hold both starts so the former cannot consume the latter's terminal fault.
      r.plan({id:'p3-provisional-outline-held',tab:id,lane:'read',lean:true,
        match:q=>q.query.fromSeq==='0'&&!q.query.fileEpoch,hold:true});
      r.plan({id:'p3-current-outline-held',tab:id,lane:'read',lean:true,
        match:q=>q.query.fromSeq==='0'&&!!q.query.fileEpoch,hold:true});
      r.plan({id:'p3-initial-window',tab:id,lane:'read',match:q=>!q.query.lean&&!q.query.cursor,hold:true,
        reply:page(data,data.events.slice(0,80),{change:'snapshot',hasMore:true,rowsAhead:true,nextCursor:ordinary,deltaCursor:'p3-retained-delta'})});
      r.plan({id:'p3-outline-prefix',tab:id,lane:'read',lean:true,match:q=>q.query.fromSeq==='100',
        reply:page(data,data.events.slice(100),{lean:true,hasMore:true,rowsAhead:true,nextCursor:'p3-end-probe'})});
      r.plan({id:'p3-end-failed',tab:id,lane:'read',lean:true,match:q=>q.query.fromSeq===String(end),status:503,error:'Fixture final outline probe interrupted'});
      const a=await mount('desktop',id,r);
      try{
        const opening=a.dispatch({type:'open',source:data.source});
        await until(()=>pending(r,'p3-initial-window'),'initial ordinary page held before Following can walk it');
        a.api.setFollow(false,{byScroll:true});r.release('p3-initial-window');await opening;openPanel(a);
        await until(()=>pending(r,'p3-current-outline-held'),'selected current outline start held');
        const started=[...a.api.state.outlines.values()].find(o=>o.epoch===a.api.state.epoch);
        if(!started?.reading||started.end!==0||started.view)throw Error('The held selected outline must be the current owner at position zero');
        r.release('p3-current-outline-held');
        await until(()=>response(r,'p3-end-failed'),'retained full prefix before the empty retry');
        await frames(a);
        const outline=[...a.api.state.outlines.values()].find(o=>o.epoch===a.api.state.epoch&&o.end===end);
        if(!outline?.view||outline.reading||outline.ready||!outline.failed)
          throw Error('The current outline must retain the failed terminal probe and its full prefix: '+JSON.stringify({
            found:!!outline,view:!!outline?.view,reading:outline?.reading,ready:outline?.ready,failed:outline?.failed,
            next:a.api.state.next,coverage:a.api.conversationSnapshot().coverage}));
        a.d.getElementById('history-rounds-close').click();
        r.plan({id:'p3-empty-end-held',tab:id,lane:'read',lean:true,match:q=>q.query.fromSeq===String(end),hold:true,
          reply:page(data,[],{lean:true,hasMore:false,rowsAhead:false,nextCursor:null})});
        openPanel(a);await until(()=>pending(r,'p3-empty-end-held'),'current terminal outline retry held');
        const current=[...a.api.state.outlines.values()].find(o=>o===outline);
        if(!current?.reading||current.ready)throw Error('The held retry must be the current unsettled outline');
        a.api.controls();await frames(a);
        const button=a.d.getElementById('history-rounds-seen'),before={disabled:button.disabled,rows:p3Window(a),view:current.view,
          items:a.api.state.roundItems,pill:a.api.state.pillUnread,marks:marksWrites(r).length,posts:p3Posts(r).length};
        r.release('p3-empty-end-held');await until(()=>!current.reading,'terminal no-row retry settles');
        a.api.controls();showCounts(a);await frames(a);
        const pill=a.api.state.pillUnread,actual=ledger(a).total;
        report('P3.20 an outline that settles without new rows still updates Mark all read and the Programs total',
          !before.disabled&&!before.pill&&!button.disabled&&current.complete&&current.view===before.view&&a.api.state.roundItems===before.items&&
          p3Window(a)===before.rows&&!!pill&&pill.key===a.api.conversationKey()&&pill.total===actual&&badgeText(a)===String(actual)&&actual>0&&
          marksWrites(r).length===before.marks&&p3Posts(r).length===before.posts,
          {beforeDisabled:before.disabled,beforePill:before.pill,afterDisabled:button.disabled,complete:current.complete,terminalResponse:response(r,'p3-empty-end-held')?.reply?.events?.length,
            rowsUnchanged:p3Window(a)===before.rows,outlineViewUnchanged:current.view===before.view,pill,total:actual,programs:badgeText(a)});
      }finally{
        for(const {request} of r.pending.values())r.release(request.id);
        a.dispose();
      }
    });

    // T26e adopts the P32 checker's two actual-layout arms, with fixture polling held.
    await arm("P3.30 a row-layout change with no scroll keeps the pill's counts",async()=>{
      const arms=[],equal=(a,b)=>JSON.stringify(a)===JSON.stringify(b),
        counts=s=>({above:s.above,here:Math.max(0,s.total-s.above-s.below),below:s.below,total:s.total}),
        geometry=v=>({top:v.scrollTop,height:v.clientHeight,width:v.clientWidth});
      for(const mode of ['saved note','thinking disclosure']){
        const data=p3Data(40);
        for(const event of data.events)if(event.text){
          event.text='Short fixture prose for row '+event.seq+'.';event.textBytes=H.bytes(event.text);
        }
        data.events[2].thinking[0].text='Thinking with enough actual text to move reply ends.\n\n'.repeat(80);
        const library=await H.makeLibraryFixture({count:data.events.length,fixture:data});
        for(const entry of Object.values(library.entries))delete entry.note;
        const r=H.makeReader({fixtures:[data],library,origin:location.origin}),
          probe={ledger:0,list:0,dots:0,intervalsHeld:0},capture=(w,src)=>{
            onAsset(w,src);
            if(!/(?:^|\/)seen-latest\.js$/.test(src))return;
            const lib=w.opcSeenLatest;
            w.opcSeenLatest={...lib,create(...args){
              const tracker=lib.create.apply(this,args);
              return {...tracker,rounds(...input){
                probe.ledger++;probe.input=input;probe.fresh=()=>tracker.rounds.apply(tracker,input);
                return tracker.rounds.apply(tracker,input);
              }};
            },paintRounds(...args){probe.list++;return lib.paintRounds.apply(this,args);}};
            // The existing loader owns this clock. Hold only its recurring fixture callbacks,
            // before the exact sessions asset consumes the dependency; no asset is text-patched.
            const body=w.document.body,append=body.append;
            body.append=function(...nodes){
              for(const node of nodes)if(node.conversationDependencies){
                const clock=node.conversationDependencies.clock;
                node.conversationDependencies.clock={...clock,setInterval(){probe.intervalsHeld++;return 0;},clearInterval(){}};
                body.append=append;
              }
              return append.apply(this,nodes);
            };
          };
        const a=await mount('desktop','p3-layout-'+arms.length,r,{onAsset:capture});
        try{
          await a.dispatch({type:'open',source:data.source});await a.w.opcItemStars.ready;
          a.api.setFollow(false,{byScroll:true});
          const v=a.d.getElementById('history-viewport'),pill=a.d.getElementById('history-latest-badge');
          for(const row of a.api.state.rows.values()){
            for(const block of row.thinking||[])block.node.open=false;
            const toggle=row.node.toggleAttribute;
            row.node.toggleAttribute=function(...args){if(args[0]==='data-message-starred')probe.dots++;return toggle.apply(this,args);};
          }
          v.scrollTop=0;await frames(a);openPanel(a);await frames(a);
          await until(()=>![...a.api.state.outlines.values()].some(outline=>outline.reading),'P3.30 outline settled');
          a.api.controls();await frames(a);
          const event=data.events[mode==='saved note'?1:2],
            row=[...a.api.state.rows.values()].find(row=>row.seq===event.seq),
            before={geometry:geometry(v),counts:counts(ledger(a)),pill:pill.textContent,bottom:row.node.getBoundingClientRect().bottom,
              items:a.api.state.roundItems,key:a.api.state.passKeys?.ledger?.slice(),posts:p3Posts(r).length,
              readMarks:marksWrites(r).length,reads:r.requests.filter(q=>q.lane==='read').length},
            view=v.getBoundingClientRect(),target=row.node.getBoundingClientRect();
          if(!probe.fresh||!probe.intervalsHeld||!before.counts.here||target.bottom<=view.top||target.bottom>=view.bottom)
            throw Error('The real tracker, held polling and an on-screen unread reply are required');
          probe.ledger=probe.list=probe.dots=0;
          const words='A real note paragraph that makes the first reply taller.\n\n'.repeat(50);
          if(mode==='saved note')await a.w.opcItemStars.saveNote(event.star.key,words);
          else row.thinking[0].node.open=true;
          await frames(a);a.api.controls();await frames(a);
          const displayed=counts(ledger(a)),actualPill=pill.textContent,operations={ledger:probe.ledger,row:probe.dots,list:probe.list},
            expected=counts(probe.fresh()),expectedPill=[expected.above&&'↑'+expected.above,expected.here&&'●'+expected.here,expected.below&&'↓'+expected.below].filter(Boolean).join(' '),
            after={geometry:geometry(v),counts:displayed,pill:actualPill,bottom:row.node.getBoundingClientRect().bottom},
            posts=p3Posts(r).slice(before.posts),kept=entries(a),listTop=list(a).scrollTop,focus=a.d.activeElement;
          probe.ledger=probe.list=probe.dots=0;
          const trace=domJournal(a);
          try{a.api.controls();}finally{trace.finish();}
          const control={ledger:probe.ledger,row:probe.dots,list:probe.list,
            entryOperations:trace.ops.filter(op=>op.kind==='row'||op.kind==='list').length};
          const layoutPassed=equal(before.geometry,after.geometry)&&after.bottom>before.bottom&&
            !equal(before.counts,expected)&&equal(displayed,expected)&&actualPill===expectedPill&&
            a.api.state.roundItems===before.items&&r.requests.filter(q=>q.lane==='read').length===before.reads&&
            marksWrites(r).length===before.readMarks&&
            (mode==='saved note'?a.w.opcItemStars.noteOf(event.star.key)===words&&posts.length===1&&posts[0].path==='/api/marks/item-favorites':
              row.thinking[0].node.open&&posts.length===0),
            controlPassed=Object.values(control).every(value=>value===0)&&kept.every((entry,i)=>entries(a)[i]===entry)&&
              list(a).scrollTop===listTop&&a.d.activeElement===focus;
          arms.push({mode,passed:layoutPassed&&controlPassed,layoutPassed,controlPassed,
            before:{geometry:before.geometry,counts:before.counts,pill:before.pill,bottom:before.bottom},after,expected,expectedPill,
            sameLedgerKey:before.key?before.key.every((value,i)=>value===a.api.state.passKeys.ledger[i]):null,
            operations,control,intervalsHeld:probe.intervalsHeld,markWrites:marksWrites(r).length-before.readMarks,
            posts:posts.map(q=>({path:q.path,body:q.body}))});
        }finally{a.dispose();}
      }
      report("P3.30 a row-layout change with no scroll keeps the pill's counts",arms.length===2&&arms.every(arm=>arm.passed),{arms});
    });

    const evidence=window.conversationFixtureEvidence || {};
    window.conversationFixtureEvidence={...evidence,u26Rounds:results};
  }
  const evidence=window.conversationFixtureEvidence,failed=checks.filter(c=>!c.passed).length;
  document.getElementById('results').textContent=JSON.stringify({passed:checks.length-failed,failed,checks,...evidence,u22Renewal:u22Evidence},null,2);
  document.body.dataset.testPassed=String(checks.length>0&&failed===0);
})();
