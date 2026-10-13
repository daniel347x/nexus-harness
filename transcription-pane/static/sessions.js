/* Read-only history. One editor/target receiver and one server mailbox remain authoritative. */
(() => {
  'use strict';
  const PAGE_BYTES = 8 * 1024 * 1024, WINDOW_BYTES = 16 * 1024 * 1024, WINDOW_EVENTS = 200, BOOKMARKS = 256;
  const ref = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(value);
  const bytes = value => new TextEncoder().encode(value).length;
  const id = () => globalThis.crypto?.randomUUID?.() || ('history-' + Date.now() + '-' + Math.random().toString(36).slice(2));
  // @beacon[
  //   id=opc-pane@createClaudeHistory,
  //   slice_labels=opc-pane,opc-codenomad-tools,
  //   kind=ast,
  //   comment=Read-only paged keyed Claude history with bounded viewport/cursor state; explicit target ACK and deliberate coalesced Inspect reuse the existing editor and mailbox, never row-body reads.,
  // ]
  function createClaudeHistory(doc = document) {
    const $ = name => doc.getElementById(name), clientId = id();
    const state = { session:null, scope:null, leaf:null, epoch:null, target:null, generation:0, listGeneration:0,
      listCursor:null, listBack:[], listNext:null, listAbort:null, abort:null, loading:false,
      pages:[], pageAt:-1, rows:new Map(), order:[], used:0, delta:null, next:null, firstCursor:null,
      accepted:null, pending:null, failed:null, clickSequence:0, queued:null, posting:false, mailbox:null,
      newCount:0, targetAction:null, targetSequence:0, channel:null, blocked:false, pollBusy:false, nextPoll:0, failures:0 };
    function message(name, text, error=false) { $(name).textContent = text; $(name).dataset.error = String(error); }
    function element(tag, text, cls) { const node = doc.createElement(tag); if (text !== undefined) node.textContent=text; if(cls)node.className=cls; return node; }
    async function json(url, options = {}) {
      const ctrl = new AbortController(), abort = () => ctrl.abort();
      options.signal?.addEventListener('abort',abort,{once:true});
      if (options.signal?.aborted) ctrl.abort();
      const timer=setTimeout(abort,12000);
      try {
        const response=await fetch(url,{...options,signal:ctrl.signal,cache:'no-store'});
        let text='';
        if (response.body?.getReader) {
          const reader=response.body.getReader(), decoder=new TextDecoder('utf-8',{fatal:true}); let total=0;
          try { while(true) { const part=await reader.read(); if(part.done)break; total+=part.value.byteLength;
            if(total>PAGE_BYTES)throw new Error('history response limit; not cropped'); text+=decoder.decode(part.value,{stream:true}); }
            text+=decoder.decode();
          } catch(e) { await reader.cancel().catch(()=>{}); throw e; }
        } else { text=await response.text(); if(bytes(text)>PAGE_BYTES)throw new Error('history response limit; not cropped'); }
        if(ctrl.signal.aborted)throw new Error('history request cancelled or timed out');
        const data=JSON.parse(text);
        if(!response.ok) { const e=new Error(data.error || ('HTTP '+response.status)); e.code=response.status; e.status=data.status; throw e; }
        return data;
      } finally {clearTimeout(timer);options.signal?.removeEventListener('abort',abort);}
    }
    function envelope(data) { if(!data || data.schemaVersion!==1 || data.backend!=='claude')throw new Error('wrong history schema/backend'); }
    function controls() {
      $('history-target').disabled=!state.target || state.blocked;
      $('history-reload').disabled=!state.session;
      $('history-more').disabled=!state.next || state.loading || state.blocked;
      $('history-older').disabled=state.pageAt<=0 || state.loading || state.blocked;
      $('history-latest').disabled=!state.session || state.loading || state.blocked;
      $('sessions-more').disabled=!state.listNext; $('sessions-prev').disabled=!state.listBack.length;
      $('history-window').textContent=`${state.order.length} resident events · ${state.used} stored view bytes · bounded ${WINDOW_EVENTS} events / 16 MiB. ${state.pages[0]?.cursor ? 'Older checkpoints evicted: Reload then page forward to reach earlier history. ' : ''}Older/later pages remain available; eviction never changes the held call.`;
    }
    async function list(cursor=null, back=false) {
      const generation=++state.listGeneration; state.listAbort?.abort(); state.listAbort=new AbortController();
      try {
        const data=await json('/api/claude/sessions'+(cursor?'?cursor='+encodeURIComponent(cursor):''),{signal:state.listAbort.signal});
        if(generation!==state.listGeneration)return; envelope(data);
        if(!Array.isArray(data.sessions) || data.sessions.length>100 || (data.hasMore && !ref(data.nextCursor)))throw new Error('invalid inventory page');
        if(cursor && data.hasMore && data.nextCursor===cursor)throw new Error('inventory cursor did not advance; refresh scan');
        if(!back && cursor)state.listBack.push(state.listCursor); else if(!cursor && !back)state.listBack=[];
        if(state.listBack.length>BOOKMARKS)state.listBack.shift();
        state.listCursor=cursor;state.listNext=data.hasMore?data.nextCursor:null;
        const fragment=doc.createDocumentFragment(), groups=new Map();
        for(const row of data.sessions) {
          if(!ref(row.sessionRef) || !Array.isArray(row.scopes))throw new Error('invalid session identity');
          const workspace=row.cwd || 'unknown'; let group=groups.get(workspace);
          if(!group){group=element('div');group.append(element('h3',workspace));groups.set(workspace,group);fragment.append(group);}
          const button=element('button',`${row.title || row.uuid} · ${row.uuid} · ${row.source} · ${row.status} · read-only/unbound`);
          button.onclick=()=>void browse(row); group.append(button);
        }
        $('sessions-list').replaceChildren(fragment);
        message('sessions-status',`${data.status} · ${data.sessions.length} on this page${data.hasMore?' · More sessions available':''}\n`+(data.diagnostics||[]).map(x=>x.status||x.error).join('\n'));
      } catch(e) {if(generation===state.listGeneration)message('sessions-status','List unavailable: '+e.message+' · Refresh starts a new scan.',true);}
      controls();
    }
    function reset() {
      state.abort?.abort();state.generation++;state.loading=false;state.blocked=false;
      state.epoch=null;state.leaf=null;state.target=null;state.pages=[];state.pageAt=-1;state.delta=null;state.next=null;
      state.rows.clear();state.order=[];state.used=0;state.newCount=0;state.accepted=null;state.pending=null;state.failed=null;state.queued=null;
      $('history-events').replaceChildren();$('history-viewport').scrollTop=0; controls();
    }
    async function browse(session, scope=null, leaf=null) {
      reset();state.session=session;state.scope=scope || session.scopes.find(x=>x.label==='main') || session.scopes[0];
      $('history-title').textContent=session.title || session.uuid;
      $('history-source').textContent=`${session.uuid} · ${session.source} · ${session.cwd} · read-only / live-unqualified`;
      const scopes=doc.createDocumentFragment();for(const item of session.scopes){const opt=element('option',item.label);opt.value=item.scopeRef;scopes.append(opt);}
      $('history-scope').replaceChildren(scopes);$('history-scope').value=state.scope?.scopeRef || '';
      if(!state.scope){message('history-status','No supported scope; inspect inventory diagnostics.',true);return;}
      state.leaf=leaf; await page(null,'initial');
    }
    function address(cursor) {
      const q=new URLSearchParams({sessionRef:state.session.sessionRef,scopeRef:state.scope.scopeRef});
      if(state.epoch)q.set('fileEpoch',state.epoch);
      if(cursor)q.set('cursor',cursor);else if(state.leaf)q.set('leafRef',state.leaf);
      return '/api/claude/events?'+q;
    }
    function anchor() {
      const viewport=$('history-viewport'), top=viewport.getBoundingClientRect().top;
      for(const key of state.order){const row=state.rows.get(key);if(!row.node.hidden && row.node.getBoundingClientRect().bottom>top)return {key,y:row.node.getBoundingClientRect().top};}
      return null;
    }
    function restoreAnchor(saved) { const row=saved&&state.rows.get(saved.key); if(row)$('history-viewport').scrollTop+=row.node.getBoundingClientRect().top-saved.y; }
    function atLatest() {const v=$('history-viewport');return v.scrollHeight-v.scrollTop-v.clientHeight<24;}
    function mark() {
      for(const row of state.rows.values())for(const call of row.calls){
        const key=call.key,node=call.node;
        node.classList.toggle('accepted',state.accepted?.key===key);node.classList.toggle('pending',state.pending?.key===key);node.classList.toggle('failed',state.failed===key);
        node.setAttribute('aria-pressed',String(state.accepted?.key===key));
      }
    }
    function makeRow(event, epoch) {
      if(!ref(event.recordRef) || !Array.isArray(event.calls || []))throw new Error('invalid event identity');
      const node=element('article',undefined,'history-event'), label=element('div',`${event.kind} · ${event.uuid || event.recordRef} · ${event.status}`,'event-label');node.append(label);
      const prose=element('pre',typeof event.text==='string'?event.text:`Stored body unavailable · ${event.status} · ${event.bodyBytes || event.textBytes || 'unknown'} bytes`,'event-prose');node.append(prose);
      const calls=[];
      for(const c of event.calls || []) {
        if(!ref(c.callRef) || !Number.isSafeInteger(c.block))throw new Error('invalid call witness');
        const key=JSON.stringify([state.session.sessionRef,state.scope.scopeRef,epoch,event.recordRef,c.block,c.id,c.callRef]);
        const button=element('button',undefined,'tool-bar'); button.type='button';button.setAttribute('aria-label','Inspect '+c.name+' · '+c.status);
        button.append(element('span',`${c.name} · ${c.status}`,'tool-title'),element('span',opcToolPreview.preview(c.previewData,c.name,{descriptor:true}),'tool-preview'));
        const sizes=element('span',undefined,'tool-sizes');
        for(const [name,value] of [['In',c.inputBytes],['Out',c.outputBytes]]) {
          const caption=element('span',name+' stored: '+opcToolText.size(value),'tool-size');
          caption.title='KiB = 1024 UTF-8 bytes of retained raw Copy, not tokens or lost originals';opcToolText.emphasizeToolSize(caption,value);sizes.append(caption);
        }
        button.append(sizes);button.onclick=()=>inspect({key,callRef:c.callRef,fileEpoch:epoch});node.append(button);calls.push({key,node:button,id:c.id,block:c.block,name:c.name});
      }
      if(calls.length)node.classList.add('has-tools');
      if(event.orphanResults?.length)node.append(element('p','Orphan tool results: '+event.orphanResults.join(', ')));
      return {node,calls,size:2*bytes(JSON.stringify(event)),signature:JSON.stringify(event)};
    }
    // @beacon[
    //   id=opc-pane@reconcileHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Reconcile by record/epoch keys, preserve prepend pixel anchor and scrolled-up append; bounded eviction exposes checkpoint reload without changing inspection.,
    // ]
    function reconcile(events, mode, epoch) {
      const saved=anchor(), follow=atLatest(), added=[];
      for(const event of events) {
        const key=event.recordRef, signature=JSON.stringify(event), old=state.rows.get(key);
        if(old?.signature===signature)continue; // unchanged mounted prose/selection never repainted
        const row=makeRow(event,epoch);
        if(old){old.node.replaceWith(row.node);state.used-=old.size;}else added.push(key);
        state.rows.set(key,row);state.used+=row.size;
      }
      if(mode==='older')state.order=[...added,...state.order];else state.order.push(...added);
      const host=$('history-events');
      if(mode==='older'){for(const key of [...added].reverse())host.prepend(state.rows.get(key).node);}else for(const key of added)host.append(state.rows.get(key).node);
      // Keep the currently visible anchor when possible, evict the far edge instead.
      while(state.order.length>WINDOW_EVENTS || state.used>WINDOW_BYTES){
        let last=mode==='older'; if(!last && state.order[0]===saved?.key)last=true;
        const key=last?state.order.pop():state.order.shift(),row=state.rows.get(key);state.used-=row.size;row.node.remove();state.rows.delete(key);
      }
      if(mode==='delta' && !follow)state.newCount+=added.length;
      if((mode==='delta'&&follow)||mode==='latest')$('history-viewport').scrollTop=$('history-viewport').scrollHeight;else restoreAnchor(saved);
      mark(); controls();
    }
    function summaryUpdates(updates) {
      const saved=anchor();
      for(const update of updates || []) {
        const row=state.rows.get(update.recordRef);
        const call=row?.calls.find(c=>c.id===update.id&&c.block===update.block);
        if(!call)continue; // no off-viewport body/row cache
        if(!['stored','error','pending-or-missing','ambiguous'].includes(update.status) ||
           (update.outputBytes!==null && (!Number.isSafeInteger(update.outputBytes)||update.outputBytes<0)))throw new Error('invalid call summary update');
        const saved=JSON.parse(row.signature),entry=saved.calls.find(c=>c.id===update.id&&c.block===update.block);
        entry.status=update.status;entry.outputBytes=update.outputBytes;
        const signature=JSON.stringify(saved),size=2*bytes(signature);state.used+=size-row.size;row.size=size;row.signature=signature;
        call.node.children[0].textContent=`${call.name} · ${update.status}`;
        call.node.setAttribute('aria-label','Inspect '+call.name+' · '+update.status);
        const caption=call.node.children[2].children[1];caption.textContent='Out stored: '+opcToolText.size(update.outputBytes);opcToolText.emphasizeToolSize(caption,update.outputBytes);
      }
      while(state.used>WINDOW_BYTES || state.order.length>WINDOW_EVENTS) {
        const key=state.order[0]===saved?.key?state.order.pop():state.order.shift(),row=state.rows.get(key);
        state.used-=row.size;row.node.remove();state.rows.delete(key);
      }
      restoreAnchor(saved);
    }
    async function page(cursor=null,mode='forward',bookmark=null) {
      if(state.loading || !state.session || !state.scope || state.blocked)return;
      const generation=state.generation;state.loading=true;state.abort=new AbortController();controls();
      try {
        const data=await json(address(cursor),{signal:state.abort.signal});if(generation!==state.generation)return;envelope(data);
        if(data.sessionRef!==state.session.sessionRef || data.scopeRef!==state.scope.scopeRef || !ref(data.fileEpoch) ||
          (state.epoch && data.fileEpoch!==state.epoch) || !Array.isArray(data.events) || data.events.length>100 || (data.hasMore&&!ref(data.nextCursor)))throw Object.assign(new Error('history identity/FileEpoch changed; reload/reselect'),{code:409});
        state.epoch=data.fileEpoch;state.leaf=data.leafRef;state.target=state.scope.label==='main'?data.targetRef:null;
        const branches=doc.createDocumentFragment(),choose=element('option','Choose an explicit main leaf','');choose.value='';branches.append(choose);
        for(const b of data.branches || []) {const opt=element('option',b.uuid);opt.value=b.leafRef;branches.append(opt);}
        $('history-leaf').replaceChildren(branches);$('history-leaf').value=data.status==='ambiguous'?'':data.leafRef;
        $('history-leaf').disabled=state.scope.label!=='main';
        reconcile(data.events,mode,data.fileEpoch);
        summaryUpdates(data.summaryUpdates);
        const checkpoint={cursor,next:data.hasMore?data.nextCursor:null,epoch:data.fileEpoch};
        if(mode!=='delta') {
          if(bookmark!==null)state.pageAt=bookmark;else {state.pages.splice(state.pageAt+1);state.pages.push(checkpoint);state.pageAt=state.pages.length-1;}
          if(state.pages.length>BOOKMARKS){state.pages.shift();state.pageAt--;}
        }
        state.next=checkpoint.next;state.delta=data.deltaCursor;state.failures=0;state.nextPoll=Date.now()+3000;
        const limit=data.indexLimit;
        message('history-status',`${data.status} · ${data.change} · ${state.newCount} new events${data.hasMore?' · Later pages available':''}\n`+
          (limit ? `${limit.message} Indexed ${limit.indexedRecords} records / ${limit.indexedBytes} source bytes of ${limit.sourceBytes}.\n` : '')+
          `Traces: ${(data.traces||[]).join(', ') || 'none'}\n`+(data.diagnostics||[]).map(d=>`${d.offset}: ${d.status}`).join('\n'),data.status==='ambiguous'||!!limit);
      } catch(e) {if(generation===state.generation){
        if([400,403,404,409,413].includes(e.code) || /schema|identity|limit/.test(e.message))state.blocked=true;
        state.nextPoll=Date.now()+Math.min(15000,3000*++state.failures);message('history-status','History unavailable: '+e.message+' · Last visible page retained. Reload/reselect for identity boundaries.',true);
      }} finally {if(generation===state.generation){state.loading=false;controls();}}
    }
    async function latest() {
      const generation=state.generation;state.newCount=0;
      // Yield between bounded pages. No first-N/age cutoff; evicted history stays reloadable.
      while(state.next && !state.blocked && generation===state.generation){const next=state.next;await page(next,'latest');if(generation!==state.generation)return;if(state.next===next){message('history-status','Paging did not advance or is unavailable; last page retained. Reload/reselect before continuing.',true);break;}await new Promise(resolve=>setTimeout(resolve,0));}
      if(generation===state.generation){$('history-viewport').scrollTop=$('history-viewport').scrollHeight;
        $('history-status').textContent=$('history-status').textContent.replace(/\b[0-9]+ new events/,'0 new events');}
    }
    async function mailbox() {
      const data=await json('/api/tool-selection');
      if(!ref(data.epoch) || !Number.isSafeInteger(data.revision))throw new Error('invalid mailbox cursor');
      if(state.mailbox?.epoch===data.epoch && data.revision<state.mailbox.revision)return data;
      state.mailbox={epoch:data.epoch,revision:data.revision};
      if(state.accepted && (state.accepted.epoch!==data.epoch || state.accepted.revision!==data.revision || data.selection?.callRef!==state.accepted.callRef)) {state.accepted=null;mark();message('inspect-status','Held call closed or replaced; click deliberately to select again.');}
      return data;
    }
    function inspect(call) {
      const action={...call,generation:state.generation,sequence:++state.clickSequence,observedAt:Date.now()};
      state.queued=action;state.pending=action;state.accepted=null;state.failed=null;mark();
      message('inspect-status','Inspect pending · not yet accepted');void relay();
    }
    async function relay() {
      if(state.posting)return;state.posting=true;
      try {while(state.queued){const action=state.queued;state.queued=null;
        try {
          const data=await json('/api/claude/inspect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({schemaVersion:1,backend:'claude',callRef:action.callRef,fileEpoch:action.fileEpoch,selectorId:clientId,sequence:action.sequence,observedAt:action.observedAt})});
          if(action.generation!==state.generation || action.sequence!==state.clickSequence)continue;
          if(data.selection?.backend!=='claude' || data.selection.callRef!==action.callRef || data.selection.fileEpoch!==action.fileEpoch || data.selection.selectorId!==clientId || data.selection.sequence!==action.sequence)throw new Error('Inspect ACK identity changed');
          const current=await mailbox();
          if(action.generation!==state.generation || action.sequence!==state.clickSequence)continue;
          if(current.epoch!==data.epoch || current.revision!==data.revision || current.selection?.callRef!==action.callRef)throw new Error('Inspect closed or replaced before ACK');
          state.accepted={...action,epoch:data.epoch,revision:data.revision};state.pending=null;
          message('inspect-status','Exact call accepted in the existing inspector; target unchanged');
        } catch(e) {if(action.generation===state.generation&&action.sequence===state.clickSequence){state.pending=null;state.accepted=null;state.failed=action.key;message('inspect-status','Inspect not accepted: '+e.message+' · Click deliberately to retry.',true);}}
        mark();
      }} finally {state.posting=false;}
    }
    function finishTarget(text,error) {clearTimeout(state.targetAction?.timer);state.targetAction=null;message('target-status',text,error);}
    function targetMessage(event) {
      const m=event.data,a=state.targetAction;if(!a || !m || m.schemaVersion!==1 || m.clientId!==clientId)return;
      if(m.type==='presence' && m.requestId===a.id && !a.editorId && typeof m.editorId==='string' && Number.isSafeInteger(m.targetRevision)) {
        a.editorId=m.editorId;clearTimeout(a.timer);
        a.timer=setTimeout(()=>finishTarget('Target ACK timed out; application unknown, not claimed. Check the editor before another deliberate action.',true),13000);
        state.channel.postMessage({schemaVersion:1,type:'target',clientId,editorId:m.editorId,actionId:a.id,actionRevision:a.sequence,targetRevision:m.targetRevision,targetRef:a.ref});
      } else if(m.type==='ack' && m.editorId===a.editorId && m.actionId===a.id && m.actionRevision===a.sequence && typeof m.applied==='boolean') {
        finishTarget((m.applied?'Target applied: ':'Target not applied: ')+(m.reason||'explicit editor ACK'),!m.applied);
      }
    }
    function useTarget() {
      if(!state.target || state.blocked)return;
      if(!state.channel){message('target-status','Target not applied: same-origin channel unavailable. Open the editor.',true);return;}
      clearTimeout(state.targetAction?.timer);const action={id:id(),sequence:++state.targetSequence,ref:state.target,editorId:null};state.targetAction=action;
      action.timer=setTimeout(()=>finishTarget('Target not applied: no editor answered. Open one editor on this same origin, then click again.',true),1500);
      message('target-status','Waiting for editor presence; target not yet applied');state.channel.postMessage({schemaVersion:1,type:'hello',clientId,requestId:action.id});
    }
    async function poll() {
      if(state.pollBusy || doc.hidden)return;state.pollBusy=true;
      try {
        if(state.accepted)try{await mailbox();}catch(e){state.accepted=null;mark();message('inspect-status','Mailbox unavailable; accepted highlight withheld: '+e.message,true);}
        if(state.delta && !state.next && !state.loading && !state.blocked && Date.now()>=state.nextPoll)await page(state.delta,'delta');
      } finally {state.pollBusy=false;}
    }
    function wire() {
      $('sessions-refresh').onclick=()=>void list();$('sessions-more').onclick=()=>void list(state.listNext);
      $('sessions-prev').onclick=()=>void list(state.listBack.pop() ?? null,true);
      $('history-scope').onchange=()=>void browse(state.session,state.session.scopes.find(x=>x.scopeRef===$('history-scope').value));
      $('history-leaf').onchange=()=>void browse(state.session,state.scope,$('history-leaf').value || null);
      $('history-reload').onclick=()=>void browse(state.session,state.scope);$('history-target').onclick=useTarget;
      $('history-more').onclick=()=>void page(state.next);
      $('history-older').onclick=()=>{const at=state.pageAt-1;if(at>=0)void page(state.pages[at].cursor,'older',at);};
      $('history-latest').onclick=()=>void latest();
      $('history-tools').onchange=()=>{const saved=anchor();$('history-events').classList.toggle('tools-only',$('history-tools').checked);restoreAnchor(saved);};
      $('history-density').onchange=()=>$('history-events').style.setProperty('--preview-lines',$('history-density').value==='5'?'5':'3');
      try{if(typeof BroadcastChannel==='function'){state.channel=new BroadcastChannel('pane-target-v1');state.channel.onmessage=targetMessage;}}catch(_){/* visible failure on deliberate action */}
      controls();
    }
    wire();return {list,browse,page,latest,inspect,poll,useTarget,targetMessage,state,controls,reconcile};
  }
  globalThis.opcClaudeHistory=Object.freeze({create:createClaudeHistory,limits:{PAGE_BYTES,WINDOW_BYTES,WINDOW_EVENTS,BOOKMARKS}});
  if(typeof document!=='undefined' && document.getElementById('sessions-list')) {
    const history=createClaudeHistory();void history.list();setInterval(()=>void history.poll(),3000);
  }
})();
