/* Actual row owners, markup and styles on both devices. Only IO is fake; no live host or user storage. */
(async () => {
  const checks=[],check=(name,ok)=>{checks.push({name,passed:!!ok});if(!ok)throw Error(name);};
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const until=async(fn,name)=>{for(let i=0;i<300;i++){if(fn())return;await sleep(10);}throw Error(name+' did not settle');};
  const base=new URL('../static/',location.href),safe=text=>text.replace(/<\/script/gi,'<\\/script');
  const assets=Object.fromEntries(await Promise.all([
    'sessions.html','m-programs.html','index.html','m.html','sessions.css','m-programs.css','style.css','m.css',
    'program-reports.css','running-strip.css','running-strip.js','sessions.js','manager-order.js','marks.js',
    'conversation-row.js','conversation-reader.js','conversation.js','conversation-selection.js','conversation-rounds.js',
    'conversation-presenter.js','conversation-presenter.css','handle-links.js','../tests/marks-legacy-shim.js'
  ].map(async name=>[name,await (await fetch(new URL(name,base))).text()])));
  const output=()=>{document.getElementById('results').textContent=JSON.stringify({
    passed:checks.filter(c=>c.passed).length,failed:checks.filter(c=>!c.passed).length,checks
  },null,2);};
  try {
    for(const phone of [false,true]) {
      const label=phone?'Phone':'Desktop',now=Date.now()/1000,U=n=>String(n).padStart(8,'0')+'-0000-4000-8000-000000000000';
      const items=[
        {id:'RPT001',name:('The landed report 雪: recognizing the complete long report name on a small phone while keeping direct Tailscale links, its View record and identifier available without hiding any of the words. ').repeat(3).trim(),
          address:'https://workstation1.tailnet42a.ts.net:8505/r/RPT001/?fixture=exact#section',created_at:Date.parse('2026-07-15T12:34:56Z')/1000},
        {id:'RPT002',name:'The report still under way',since:'05:45',created_at:Date.parse('2026-01-15T12:34:56Z')/1000},
        {earlier:3},{text:'A hand-edited line with <b>literal markup</b>.'},
        {id:'RPT004',name:'A report without an address or time'}
      ];
      items.push(...Array.from({length:7},(_,i)=>({id:'RPT'+String(i+5).padStart(3,'0'),
        name:'Another complete report name '+(i+5)+' about the running program and its automatically generated HTML report',
        address:'https://workstation1.tailnet42a.ts.net:8505/r/RPT'+String(i+5).padStart(3,'0')+'/'})));
      const fx=window.reportFixture={now:now*1000,errors:[],calls:[],copies:[],opens:[],sourceOpens:[],store:new Map(),oldServer:false,failProgress:false};
      fx.programs=['FULLAA','DONEAA','NONEAA','OLDROW'].map((core,i)=>({
        core,title:label+' program '+core,kind:i===0?'full':'quick',group:i===0?'running':'forgettable',starred:i===0,
        card:U(i+10),root:'[ap:'+core+']',purpose:{text:'Read reports from each program row.',at:now-600,by:'Fixture'},
        progress:{text:i===0?'~40% · the App':'100% · done',at:now-100,by:'Conductor -001'},
        reports:i===2?null:{items,at:now-100,by:'oc.sh html'},result:{text:'Finished.',state:'done'},owed:{items:[]}
      }));
      fx.rows=fx.programs.map((p,i)=>({
        uuid:U(i+1),executionId:'cc-'+U(i+1),sessionRef:'session-'+i,generation:1,source:'host',role:'conductor',displayRole:'conductor',roleSource:'host',
        title:'[ap:'+p.core+']-001 · '+p.title,cwd:'/fixture',createdAt:now-3600,
        lifecycle:i===0?'live':'ended',state:i===0?'ready':'exited',scopes:[{label:'main',scopeRef:'main'}],capabilities:{nativeInput:false},
        liveState:{primary_turn_open:i===0,background_tasks:{},last_activity_at:now-(i===3?100000:60)},
        turnFacts:{status:'complete',firstAt:now-3600,lastAt:now-60},
        lineage:{program:p.core,kind:'conductor',conductorN:1,quickProgram:i!==0,title:p.title}
      }));
      const mock=`
        const fixture=top.reportFixture;Date.now=()=>fixture.now;window.setInterval=()=>0;window.BroadcastChannel=class{postMessage(){}};
        addEventListener('error',event=>fixture.errors.push(event.message));addEventListener('unhandledrejection',event=>fixture.errors.push(String(event.reason)));
        Object.defineProperty(window,'localStorage',{value:{getItem:key=>fixture.store.get(key)||null,setItem:(key,value)=>fixture.store.set(key,value),removeItem:key=>fixture.store.delete(key)}});
        Object.defineProperty(navigator,'clipboard',{value:{writeText:async value=>fixture.copies.push(value)},configurable:true});
        window.fetch=async(url,options={})=>{
          const u=new URL(String(url),'http://fixture');fixture.calls.push(String(url));let data;
          const p=fixture.programs.find(p=>p.core===u.searchParams.get('core'));
          if(u.pathname==='/api/claude/sessions')data={schemaVersion:1,backend:'claude',status:'complete',hasMore:false,listWindowDays:7,sessions:u.searchParams.get('role')==='Manager'?[]:fixture.rows};
          else if(u.pathname==='/api/opencode/programs')data={schemaVersion:1,backend:'opencode',status:'complete',observedAt:fixture.now/1000,sessions:[]};
          else if(u.pathname==='/api/opencode/activity')data={schemaVersion:1,backend:'opencode',status:'complete',observedAt:fixture.now/1000,active:[],sessions:[]};
          else if(u.pathname==='/api/claude/turns')data={schemaVersion:1,backend:'claude',turnFacts:fixture.rows.find(r=>r.uuid===u.searchParams.get('uuid'))?.turnFacts};
          else if(u.pathname==='/api/program-cards')data={schemaVersion:1,as_of:fixture.now/1000,card_cores:fixture.programs.map(p=>p.core),
            ...(p?{program:p}:{groups:['needs_you','running','forgettable','unjudged'].map(key=>({key,programs:fixture.programs.filter(p=>p.starred&&p.group===key)})),
              ...(fixture.oldServer?{}:{reports:Object.fromEntries(fixture.programs.filter(p=>p.reports).map(p=>[p.core,p.reports.items]))})})};
          else if(u.pathname==='/api/program-cards/progress'){
            if(fixture.failProgress)return new Response('{}',{status:503});
            const selected=fixture.programs.filter(p=>u.searchParams.get('cores').split(',').includes(p.core));
            data={schemaVersion:1,as_of:fixture.now/1000,progress:Object.fromEntries(selected.map(p=>[p.core,p.progress])),
              ...(fixture.oldServer?{}:{reports:Object.fromEntries(selected.filter(p=>p.reports).map(p=>[p.core,p.reports.items]))})};
          }else if(u.pathname==='/api/pins')data={schemaVersion:1,pins:{'program:FULLAA':{pinned_at:1}}};
          else if(u.pathname==='/api/showcase')data={schemaVersion:1,showcase:{}};
          else if(u.pathname==='/api/bookmarks')data={schemaVersion:1,bookmarks:{'program:FULLAA':{pinned_at:1}}};
          else if(u.pathname==='/api/session-notes')data={schemaVersion:1,notes:{}};
          else return new Response('{}',{status:404});
          return new Response(JSON.stringify(data));
        };`;
      const sourcePage=(html)=>html.replace(/<link[^>]+>/g,'').replace(/<script[^>]*src="[^"]+"><\/script>/g,'')
        .replace('</head>',()=>'<style>'+assets['sessions.css']+assets['m-programs.css']+assets['conversation-presenter.css']+assets['program-reports.css']+'</style></head>')
        .replace('</body>',()=>[mock,assets['../tests/marks-legacy-shim.js']+'\nwindow.fetch=legacyMarks(window.fetch);',
          assets['manager-order.js'],assets['marks.js'],assets['conversation-row.js'],assets['conversation-reader.js'],assets['conversation.js'],
          assets['conversation-selection.js'],assets['conversation-rounds.js'],assets['conversation-presenter.js'],
          'document.currentScript.conversationDependencies={observe:history=>fixture.api=history};\n'+assets['sessions.js'],assets['handle-links.js']
        ].map(s=>'<script>'+safe(s)+'</script>').join('')+'</body>');
      const frame=document.getElementById('report-page');frame.style.width=phone?'390px':'1400px';frame.style.height='1000px';
      const ready=new Promise(resolve=>frame.onload=resolve);
      frame.srcdoc=assets[phone?'m.html':'index.html'].replace(/<link[^>]+>/g,'').replace(/<script[^>]*src="[^"]+"><\/script>/g,'')
        .replace('</head>',()=>'<style>'+assets[phone?'m.css':'style.css']+assets['running-strip.css']+assets['program-reports.css']+'</style></head>')
        .replace('</body>',()=>'<script>window.setInterval=()=>0;Date.now=()=>top.reportFixture.now;window.opcOpenInView=handle=>top.reportFixture.opens.push(handle);Object.defineProperty(navigator,"clipboard",{value:{writeText:async value=>top.reportFixture.copies.push(value)},configurable:true});<\/script><script>'+safe(assets['handle-links.js'])+'</script></body>');
      await ready;
      const w=frame.contentWindow,d=frame.contentDocument;d.body.classList.add('claude-mode');
      if(phone){d.body.dataset.view='running';d.getElementById('m-running').hidden=false;}
      const source=d.getElementById(phone?'m-running-source':'claude-sessions-frame');
      source.style.cssText='position:absolute;width:0;height:0;border:0;visibility:hidden';
      for(let ancestor=source;ancestor;ancestor=ancestor.parentElement)ancestor.hidden=false;
      const sourceReady=new Promise(resolve=>source.onload=resolve);source.srcdoc=sourcePage(assets['sessions.html']);await sourceReady;
      const api=fx.api;await api.list();await api.ocList();await api.loadStars();await api.loadBookmarks();await api.loadProgramCards();api.inventory(true);
      const hiddenView=source.contentDocument.getElementById('desktop-view-frame');hiddenView.src='about:blank';
      await sleep(20);hiddenView.contentWindow.opcGlimpseView={openHandle:handle=>fx.sourceOpens.push(handle)};
      const root=d.getElementById(phone?'m-running-strip':'running-strip');if(!phone)root.id='report-strip';
      const script=d.createElement('script');script.textContent=assets['running-strip.js'];d.body.append(script);
      const strip=w.opcRunningStrip.mount(d,{rootId:root.id,frame:()=>source,enabled:()=>true,touch:phone,storage:null,gauges:null,openEntry:()=>{throw Error('Report tap opened the row');}});
      const row=core=>root.querySelector('.rs-line[data-key="p:'+core+'"]'),popup=()=>d.getElementById('program-reports-popup');
      const mouse=async(action,node)=>{
        const outer=frame.getBoundingClientRect(),at=node.getBoundingClientRect(),token=label+'-'+Math.random();
        window.mouseRequest={action,x:outer.left+at.left+at.width/2,y:outer.top+at.top+at.height/2,token};
        await until(()=>window.mouseApplied===token,'trusted mouse input');
      };
      const external=(surface,where)=>{
        const list=surface.querySelector('.program-reports-list') || surface;
        const link=list.querySelector('a.program-report-name');
        check(label+' '+where+' links to the exact card address in a new external tab',
          link?.getAttribute('href')===items[0].address&&link.target==='_blank'&&link.getAttribute('rel')==='noopener');
        const opened=fx.opens.length;let nativeAllowed=false;
        // Assert the App permits ordinary anchor navigation, then prevent the fixture contacting the real report server.
        link.addEventListener('click',event=>{nativeAllowed=!event.defaultPrevented;event.preventDefault();},{once:true});link.click();
        check(label+' '+where+' external link needs no View step or navigation wrapper',nativeAllowed&&fx.opens.length===opened);
        check(label+' '+where+' retains a separate View option and identifier',
          !!list.querySelector('button.program-report-view')&&list.querySelector('.program-report-id').textContent==='[ap:RPT001]');
        check(label+' '+where+' missing addresses stay explicit without invented links',
          list.querySelectorAll('.program-report-unavailable').length===2&&
          [...list.querySelectorAll('.program-report-writing')].every(row=>row.textContent.includes('Address unavailable')&&!row.querySelector('a'))&&
          !list.textContent.includes('undefined'));
      };
      const readable=(surface,where)=>{
        const list=surface.querySelector('.program-reports-list'),name=list.querySelector('.program-report-name'),owner=list.ownerDocument.defaultView;
        const style=owner.getComputedStyle(name),at=name.getBoundingClientRect(),room=list.getBoundingClientRect();
        check(label+' '+where+' gives the complete long name its own wrapping row',
          name.textContent===items[0].name&&style.whiteSpace==='normal'&&style.overflow!=='hidden'&&
          (!style.webkitLineClamp||style.webkitLineClamp==='none')&&name.scrollHeight<=name.clientHeight+1&&
          at.width>=room.width-2&&at.height>parseFloat(style.lineHeight)*2);
        check(label+' '+where+' report list has no horizontal overflow',list.scrollWidth<=list.clientWidth+1);
        const dates=list.querySelectorAll('.program-report-created');
        check(label+' '+where+' creation times use New York winter and summer offsets with explicit ET',
          dates[0].textContent==='Created Jul 15, 2026, 08:34:56 ET'&&dates[0].getAttribute('datetime')==='2026-07-15T12:34:56.000Z'&&
          dates[1].textContent==='Created Jan 15, 2026, 07:34:56 ET'&&dates[1].getAttribute('datetime')==='2026-01-15T12:34:56.000Z');
        check(label+' '+where+' old reports without creation metadata stay honest',dates[2].textContent==='Creation time unavailable'&&!dates[2].hasAttribute('datetime'));
        check(label+' '+where+' lists ten reports with the earlier count and hand edit intact',
          list.querySelectorAll('.program-report-name').length===10&&list.querySelectorAll('li').length===12&&
          list.textContent.includes('+3 earlier, tagged #prog-html under this program'));
      };
      const before=fx.calls.length;
      check(label+' snapshot supplies reports for running, finished and old unstarred programs',
        api.runningItems().items[0].reports.length===12 && api.recentItems().items.find(p=>p.key==='p:DONEAA').reports.length===12 && api.state.cards.reports.get('OLDROW').length===12);
      check(label+' report controls are sibling buttons inside the marks, never nested in the entry button',
        row('FULLAA').querySelector('.rs-row-marks .rs-reports') && !row('FULLAA').querySelector('.rs-entry button'));
      check(label+' no report icon for an empty Reports part',row('NONEAA').querySelector('.rs-reports').hidden);
      for(const core of ['FULLAA','DONEAA']) {
        const button=row(core).querySelector('.rs-reports');button.click();
        check(label+' '+core+' reports open in the visible document, not the zero-sized source',popup()?.matches(':popover-open')&&!source.contentDocument.getElementById('program-reports-popup'));
        check(label+' report popup is separate from the Running details card',root.querySelector('.rs-card').hidden&&!root.querySelector('.rs-card .program-reports-list'));
        check(label+' list preserves every item and literal hand-edited text',popup().querySelectorAll('li').length===12&&popup().textContent.includes('<b>literal markup</b>')&&!popup().querySelector('b'));
        external(popup(),core==='FULLAA'?'Running row':'Recently finished row');
        readable(popup(),core==='FULLAA'?'Running row':'Recently finished row');
        check(label+' unfinished report is gray, includes its time and still opens its record',
          popup().querySelector('.program-report-writing').textContent.includes('being written since 05:45')&&
          w.getComputedStyle(popup().querySelector('.program-report-writing .program-report-name')).color===w.getComputedStyle(popup().querySelector('.program-report-writing')).color);
        check(label+' earlier reports remain a text line',popup().querySelectorAll('li')[2].textContent==='+3 earlier, tagged #prog-html under this program');
        const r=popup().getBoundingClientRect();check(label+' popup fits its visible host',r.left>=0&&r.right<=w.innerWidth+1&&r.top>=0&&r.bottom<=w.innerHeight+1);
        if(!phone)check('Desktop report popup uses twice the former width when space permits',r.width>=700&&r.width<=720);
        const id=popup().querySelector('.program-report-id'),openedBefore=fx.opens.length;
        await mouse('press',id);await mouse('release',id);await sleep(0);
        check(label+' identifier stays visible and copies on tap',fx.copies.at(-1)==='[ap:RPT001]'&&id.textContent==='[ap:RPT001]');
        check(label+' clickable handles do not intercept the copy button',fx.opens.length===openedBefore);
        popup().querySelector('button.program-report-view').click();await sleep(20);
        check(label+' report opens through the visible host View bridge, not the hidden inventory View',
          fx.opens.at(-1)==='[ap:RPT001]'&&fx.sourceOpens.length===0);
        button.click();popup().querySelector('.program-report-writing button.program-report-view').click();await sleep(20);
        check(label+' a report still being written opens its ordinary Anchor Point',fx.opens.at(-1)==='[ap:RPT002]');
      }
      if(phone) {
        frame.style.width='320px';frame.style.height='568px';await sleep(50);
        row('FULLAA').querySelector('.rs-reports').click();const panel=popup(),at=panel.getBoundingClientRect();
        check('Phone report popup fits a small viewport without horizontal overflow',
          at.width<=320&&at.left>=0&&at.right<=320&&at.top>=0&&at.bottom<=568&&panel.scrollWidth<=panel.clientWidth+1);
        readable(panel,'small viewport');
        panel.scrollTop=panel.scrollHeight;const last=panel.querySelector('li:last-child').getBoundingClientRect(),close=panel.querySelector('header button').getBoundingClientRect();
        check('Phone long report list scrolls to the last item while Close stays reachable',
          panel.scrollTop>0&&last.bottom<=at.bottom+1&&last.bottom>at.top&&close.top>=at.top&&close.bottom<=at.bottom);
        panel.querySelector('header button').click();await sleep(20);frame.style.width='390px';frame.style.height='1000px';await sleep(50);
      }
      check(label+' icons and list rendering make no extra API reads',fx.calls.length===before);
      if(!phone) {
        const button=row('FULLAA').querySelector('.rs-reports');
        button.dispatchEvent(new w.PointerEvent('pointerenter',{pointerType:'mouse'}));await sleep(60);
        check('Desktop hover waits before opening reports',!popup());await sleep(100);
        check('Desktop hover opens reports after the existing dwell',popup()?.matches(':popover-open'));
        popup().hidePopover();await sleep(20);
      }
      // A report landing rides the existing progress read; no separate report request is allowed.
      fx.programs[1].reports.items=[{id:'RPT003',name:'Just landed',address:'https://example.invalid/r/RPT003/'}];
      fx.now+=11000;api.runningItems();await api.poll();await until(()=>api.state.cards.reports.get('DONEAA')?.[0]?.id==='RPT003','progress and reports');strip.tick(true);
      row('DONEAA').querySelector('.rs-reports').click();check(label+' progress cadence refreshes finished report items',popup().textContent.includes('Just landed'));popup().hidePopover();await sleep(20);
      fx.failProgress=true;fx.now+=11000;api.runningItems();await api.poll();await sleep(30);
      check(label+' a failed progress read retains report items',api.state.cards.reports.get('DONEAA')[0].id==='RPT003');
      strip.stop();
      // Programs uses its own actual page, with the same list function and normal View bridge.
      const programs=d.createElement('iframe');programs.style.cssText='width:'+(phone?'390px':'900px')+';height:844px;border:0';d.body.append(programs);
      const programsReady=new Promise(resolve=>programs.onload=resolve);programs.srcdoc=sourcePage(assets[phone?'m-programs.html':'sessions.html']);await programsReady;
      const pApi=fx.api,pd=programs.contentDocument,pw=programs.contentWindow;await pApi.list();await pApi.ocList();await pApi.loadStars();await pApi.loadBookmarks();await pApi.loadProgramCards();pApi.inventory(true);
      if(!phone) {
        const viewFrame=pd.getElementById('desktop-view-frame');viewFrame.src='about:blank';await sleep(20);
        viewFrame.contentWindow.opcGlimpseView={openHandle:handle=>fx.opens.push(handle)};
      }
      for(const key of [...pApi.state.sections.collapsed])pd.querySelector('[data-group="'+key+'"] > h3')?.click();
      const head=core=>pd.querySelector('.program-head[data-anchor="p:'+core+'"]');
      check(label+' Programs shows the icon beside the bookmark',head('FULLAA').querySelector('.program-bookmark-mark').nextElementSibling.className==='program-reports-open');
      check(label+' Programs includes old unstarred reports without another read',!!head('OLDROW').querySelector('.program-reports-open'));
      const icon=head('FULLAA').querySelector('.program-reports-open'),expanded=head('FULLAA').getAttribute('aria-expanded');
      icon.click();check(label+' Programs report icon never folds its row',head('FULLAA').getAttribute('aria-expanded')===expanded);
      const pp=()=>pd.getElementById('program-reports-popup');check(label+' Programs uses the same list markup',pp().querySelectorAll('li').length===12);
      external(pp(),'Programs row');
      readable(pp(),'Programs row');
      const listMarkup=pp().querySelector('.program-reports-list').outerHTML;
      const openedFromPrograms=fx.opens.length;pp().querySelector('button.program-report-view').click();await sleep(20);
      check(label+' Programs opens the report through the existing openHandle bridge',fx.opens.length===openedFromPrograms+1&&fx.opens.at(-1)==='[ap:RPT001]');
      pApi.openProgramCards('FULLAA');await sleep(30);
      const card=pd.querySelector('.program-card');
      check(label+' card Reports sits between Result and Owed',[...card.querySelectorAll('.program-card-part h3')].map(n=>n.textContent).join(',')==='Purpose,Progress,Result,Reports,Owed');
      check(label+' card uses the exact same report list',card.querySelector('.program-reports-list').outerHTML===listMarkup);
      external(card,'Card');
      readable(card,'Card');
      if(phone) {
        programs.style.width='320px';programs.style.height='568px';await sleep(50);
        readable(card,'small card viewport');const body=pd.querySelector('.program-cards-body');
        check('Phone card Reports section wraps and scrolls within a small viewport',body.scrollWidth<=body.clientWidth+1&&body.scrollHeight>body.clientHeight);
        programs.style.width='390px';programs.style.height='844px';await sleep(50);
      }
      const cardId=card.querySelector('.program-report-id');cardId.click();await sleep(0);
      check(label+' card identifier copying is retained',fx.copies.at(-1)==='[ap:RPT001]'&&cardId.textContent==='[ap:RPT001]');
      card.querySelector('button.program-report-view').click();
      check(label+' opening a report from the card uncovers View',!pd.getElementById('program-cards-overlay')&&fx.opens.at(-1)==='[ap:RPT001]');
      // Current local report metadata works in History too; it makes no live read to draw the icon.
      pApi.state.archive={units:[]};pApi.inventory(true);
      check(label+' History program rows retain the Reports icon',!!head('OLDROW')?.querySelector('.program-reports-open'));
      pApi.state.cards.byCore.set('OLDROW',{...fx.programs.find(p=>p.core==='OLDROW')});
      fx.programs.find(p=>p.core==='OLDROW').reports=null;await pApi.loadProgramCards();pApi.inventory(true);
      check(label+' removing unstarred reports removes the icon without removing the program',!!head('OLDROW')&&!head('OLDROW').querySelector('.program-reports-open'));
      check(label+' no report-specific route or unexpected script error',!fx.calls.some(url=>/api\/reports|\/report\//.test(url))&&fx.errors.length===0);
      programs.remove();
    }
    document.body.dataset.testPassed='true';output();
  } catch(error) {
    checks.push({name:'fixture completed',passed:false,error:error.stack||String(error),details:window.reportFixture?.errors});output();document.body.dataset.testPassed='false';
  }
})();
