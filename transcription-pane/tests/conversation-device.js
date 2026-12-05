/* Physical-device companion to C13: actual m.html at TOP LEVEL, not a keyboard/viewport stand-in iframe. */
// @beacon[
//   id=opc-pane-tests@startConversationDeviceFixture,
//   slice_labels=opc-pane,opc-conversation,
//   kind=ast,
//   comment=Boots exact phone markup/assets at top level over invented C13 data and a closed memory transport; provides held inert Refine and raw device export without reading real storage or contacting a provider.,
// ]
async function startConversationDeviceFixture(){
  'use strict';
  const H=ConversationHarness,assetFetch=window.fetch.bind(window),base=new URL('../static/',location.href),
    shared=new URL('../../chrome-extension/codenomad-session-watcher/',base),q=new URLSearchParams(location.search),checks=[],events=[];
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  const until=async(fn,what)=>{for(let i=0;i<800;i++){if(fn())return;await sleep(5);}throw Error(what+' did not settle');};
  const check=(name,passed)=>{checks.push({name,passed:!!passed});if(!passed)throw Error(name);};
  const asset=async name=>{
    name=name.replace(/^\//,'');
    const url=new URL(name,['tool-record-text.js','tool-preview-core.js'].includes(name)?shared:base);
    if(url.origin!==location.origin)throw Error('fixture assets must stay on their isolated origin');
    const response=await assetFetch(url);if(!response.ok)throw Error('fixture asset missing: '+name);return response.text();
  };
  let api=null,reader=null,storage=null,fixture=null;
  const snapshot=()=>{
    const chat=api?.state.viewing?.chat || api?.state.chat,box=document.querySelector('.opc-note-text'),
      marks=[...(chat?.marks?.values() || [])].map(e=>({rowId:e.uuid,seq:e.seq,kind:e.kind}));
    return {at:Date.now(),environment:{userAgent:navigator.userAgent,width:innerWidth,height:innerHeight,
      visualViewport:visualViewport?{width:visualViewport.width,height:visualViewport.height,offsetTop:visualViewport.offsetTop}:null,
      headless:navigator.userAgent.includes('HeadlessChrome'),evidence:'Raw reported environment; headless Chrome is not iPhone/WebKit proof'},
      rows:[...(chat?.rows.values() || [])].map(row=>({rowId:row.event.uuid,seq:row.event.seq,itemKey:row.event.star?.key || null,
        sourceText:row.event.text,head:row.head?.getBoundingClientRect().toJSON(),connected:row.node.isConnected,
        controls:[...row.head.querySelectorAll('button')].map(b=>({text:b.textContent,title:b.title,disabled:b.disabled,box:b.getBoundingClientRect().toJSON()}))})),
      boundaryRows:marks,coverage:chat?.model?{...chat.model.snapshot().coverage}:chat?{lo:chat.top,hi:chat.hi,keep:chat.keep,start:chat.start}:null,following:api?.state.follow,
      accounting:{fixtureSourceBytes:fixture?.accountedBytes ?? null,sourceArraysResidentInHarness:true,
        residentRowJsonBytes:chat?[...chat.rows.values()].reduce((sum,row)=>sum+2*H.bytes(row.event),0):null,productionAccountingAvailable:false},
      scroll:{top:document.getElementById('m-conversation')?.scrollTop},focus:{tag:document.activeElement?.tagName,id:document.activeElement?.id},
      note:{open:!!box,readOnly:box?.readOnly ?? null,text:box?.value ?? null,selectionStart:box?.selectionStart ?? null,selectionEnd:box?.selectionEnd ?? null},
      storage:storage?.snapshot(),requests:reader?.requests.map(r=>({id:r.id,path:r.path,query:r.query,method:r.method,at:r.at,deliveredAt:r.deliveredAt,status:r.status,error:r.error,rule:r.rule})),
      pending:reader?[...reader.pending.keys()]:[]};
  };
  try{
    check('isolated device fixture never runs on production 9911/9899',!['9911','9899'].includes(location.port));
    const manifest=await(await assetFetch(new URL('fixtures/conversation/manifest.json',location.href))).json(),
      source=q.get('source') || 'host-stored',rows=Number(q.get('rows') || 531),scale=manifest.scales.find(s=>s.rows===rows),
      count=Number(q.get('items') || 3000);
    fixture=H.makeScaleFixture({source,rows,accountedBytes:scale?.accountedBytes ?? 16*1024*1024});
    const library=await H.makeLibraryFixture({count,fixture});
    reader=H.makeReader({fixtures:[fixture],library,origin:location.origin});
    storage=H.makeStorage({refine_provider:'openrouter',refine_openrouter_api_key:'inert-fixture-only',refine_openrouter_model:'anthropic/claude-opus-5.5'});
    const markup=new DOMParser().parseFromString(await asset('m.html'),'text/html'),scripts=[...markup.querySelectorAll('script')].map(s=>({src:s.getAttribute('src'),text:s.textContent}));
    for(const script of markup.querySelectorAll('script'))script.remove();
    for(const link of [...markup.querySelectorAll('link')]){
      if(link.rel==='stylesheet'){const style=markup.createElement('style');style.textContent=await asset(link.getAttribute('href'));link.replaceWith(style);}else link.remove();
    }
    const baseTag=markup.createElement('base');baseTag.href=base.href;markup.head.prepend(baseTag);
    document.documentElement.innerHTML=markup.documentElement.innerHTML;
    Object.defineProperty(window,'localStorage',{configurable:true,value:storage});
    Object.defineProperty(window,'sessionStorage',{configurable:true,value:H.makeStorage()});
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>events.push({type:'fixture-copy',text})}});
    window.fetch=(input,options)=>String(input)==='https://openrouter.ai/api/v1/chat/completions'?
      reader.actor('phone','physical-fixture').fetch('/__fixture__/refine',options):reader.actor('phone','physical-fixture').fetch(input,options);
    for(const spec of scripts){
      const script=document.createElement('script');script.textContent=spec.src?await asset(spec.src):spec.text;
      if(/(?:^|\/)m\.js$/.test(spec.src || ''))script.conversationDependencies={reader:reader.actor('phone','physical-fixture'),observe:value=>api=value};
      document.body.append(script);
    }
    await until(()=>api,'actual top-level phone facade');
    const opened=await H.runTrace({trace:[{type:'open'},{type:'observe',expect:{all:{rowIds:fixture.oracles.cold.phone}}}],reader,presenters:[{id:'phone',dispatch:async()=>{
      api.openSession({schemaVersion:1,type:'open-session',session:{...fixture.descriptor,label:fixture.descriptor.role,key:fixture.sessionKey}},{readOnly:true});
      await until(()=>api.state.viewing?.chat.loaded&&!api.state.viewing.chat.busy,'actual fixture rows');
    },snapshot}]});
    check('the top-level phone rows match the independent fixture oracle',opened.passed);
    const initial=snapshot();check('actual top-level phone presenter mounted its native fixture rows',api.state.viewing.chat.rows.size>0);
    check('the fixture touched no live process/provider and has no network fallback',reader.requests.every(r=>r.method==='GET'));
    for(const type of ['beforeinput','input','focusin','focusout','selectionchange'])document.addEventListener(type,event=>{
      events.push({type,at:Date.now(),target:event.target?.id || event.target?.className || '',inputType:event.inputType || null,
        noteText:document.querySelector('.opc-note-text')?.value ?? null,readOnly:document.querySelector('.opc-note-text')?.readOnly ?? null});
    },true);
    const panel=document.createElement('details');panel.style.cssText='position:fixed;right:2px;top:2px;z-index:100000;background:#fff;color:#111;max-width:95vw;padding:4px;font:13px sans-serif';
    panel.innerHTML='<summary>Fixture · invented data only</summary><p>No live data, no paid call. Actual phone page at top level.</p>';
    const button=(text,run)=>{const b=document.createElement('button');b.textContent=text;b.onclick=run;panel.append(b);return b;};
    button('Open fixture note; hold its next Refine',async()=>{
      await opcItemStars.ready;reader.plan({id:'device-refine',path:'/__fixture__/refine',hold:true});
      opcItemStars.editNote(fixture.events.find(e=>e.star)?.star.key);panel.open=false;
    });
    button('Release inert Refine',()=>{const held=[...reader.pending.values()].find(p=>p.request.path==='/__fixture__/refine');if(held)reader.release(held.request.id);});
    button('Snapshot',()=>events.push({type:'snapshot',value:snapshot()}));
    button('Export raw fixture evidence',async()=>{
      const evidence={fixtureSha256:await H.hashFixture(fixture),fixture:{source,rows,accountedBytes:fixture.accountedBytes,items:count},initial,final:snapshot(),events,
        limitations:'No live IO or paid provider. This records the current head, not a fabricated future canonical head.'};
      const blob=new Blob([JSON.stringify(evidence,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');
      a.href=url;a.download='conversation-device-baseline.json';a.click();URL.revokeObjectURL(url);
    });
    document.body.append(panel);
    const results=document.createElement('pre');results.id='results';results.hidden=true;results.textContent=JSON.stringify({passed:checks.length,failed:0,checks,fixtureSha256:await H.hashFixture(fixture),environment:initial.environment});document.body.append(results);
    window.conversationFixtureEvidence={deviceReady:true,fixtureSha256:await H.hashFixture(fixture),initial,physicalMeasurement:'unperformed until Dan supplies an exported observation'};
    document.body.dataset.testPassed='true';
  }catch(error){
    checks.push({name:String(error.stack || error),passed:false});let results=document.getElementById('results');if(!results){results=document.createElement('pre');results.id='results';document.body.append(results);}
    results.textContent=JSON.stringify({passed:checks.filter(c=>c.passed).length,failed:checks.filter(c=>!c.passed).length,checks},null,2);document.body.dataset.testPassed='false';
  }
}
startConversationDeviceFixture();
