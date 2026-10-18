'use strict';

const phoneManager = (() => {
  const $ = id => document.getElementById('m-' + id);
  const NS = 'pane_m_v1:', KEYS = {draft:NS+'draft', target:NS+'target', original:NS+'original', send:NS+'send:'};
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
  const RESYNC = new Set(['stale','stale-epoch','stale-generation','gap','reload-required','changed-index','generation','target-mismatch','view-only','exit']);
  const REFUSED = new Set([400,403,404,405,409,413]);
  const IMPORTABLE = /^refine_(provider|think_level|dictionary|system_prompt|context_preamble|transcription_preamble|final_fence|(anthropic|openrouter|deepinfra)_(api_key|model|models_list))$/;
  const DEFAULT_MODELS = {anthropic:'claude-opus-5-5', openrouter:'anthropic/claude-opus-5.5', deepinfra:'zai-org/GLM-5.2'};
  const state = {managers:[], target:null, selected:null, selectionRevision:0, draftRevision:0, page:crypto.randomUUID(),
    journals:new Map(), receiptBusy:new Set(), badJournals:new Map(), chat:null, listBusy:false, pollBusy:false, sending:false, checking:false,
    refineAbort:null, follow:true, nextList:0, config:new Map()};

  function notice(text, error=false, id='status') { $(id).textContent = text; $(id).dataset.error = String(error); }
  function read(key) { return localStorage.getItem(key); }
  function write(key, value) {
    try {
      localStorage.setItem(key, value);
      if (read(key) !== value) throw new Error('browser storage readback failed');
    } catch (e) {
      throw new Error('Browser storage is full or unavailable. Copy your draft and Last original somewhere safe; '+
        'do not clear site data while any Send is unresolved. '+e.message);
    }
  }
  function setting(key, fallback=null) {
    if (state.config.has(key)) return state.config.get(key);
    try { return read(key) ?? fallback; } catch (_) { return fallback; }
  }
  function saveSetting(key, value) {
    state.config.set(key,value);
    try { write(key,value); return true; }
    catch (e) { notice('Setting is only on this page: '+e.message,true,'setup-status'); return false; }
  }
  function saveDraft(text=$('draft').value) {
    write(KEYS.draft,JSON.stringify({schemaVersion:1,executionId:state.selected,text}));
  }
  function changedDraft() {
    state.draftRevision++;
    try { saveDraft(); } catch (e) { notice('Draft is visible but not saved: '+e.message,true); }
  }
  function retainOriginal(text) {
    $('original').value = text;
    try { write(KEYS.original,text); return ''; }
    catch (e) { return 'Original remains in Last original on this page; browser backup failed: '+e.message; }
  }
  function registered(t) {
    return !!t && t.source === 'host' && t.role === 'Manager' && UUID.test(t.uuid) &&
      t.executionId === 'cc-'+t.uuid && Number.isSafeInteger(t.generation) && t.generation > 0 && typeof t.targetRef === 'string' && !!t.targetRef;
  }
  function writable(t) { return registered(t) && t.capabilities?.nativeInput === true && t.capabilities?.controls === true; }
  function reconnectable(t) { return registered(t) && ['sleeping','ended'].includes(t.lifecycle) && t.capabilities?.reconnect === true; }
  function identity(t) { return {schemaVersion:1,backend:'claude',targetRef:t.targetRef,executionId:t.executionId,generation:t.generation}; }
  function query(t, extra={}) {
    const {schemaVersion,backend,...fields} = identity(t);
    return new URLSearchParams({...fields,...extra}).toString();
  }
  function envelope(data, t=null) {
    if (!data || data.schemaVersion !== 1 || data.backend !== 'claude' ||
        (t && ['targetRef','executionId','generation','uuid'].some(k=>data[k] !== t[k])))
      throw new Error('Manager response identity/schema mismatch; draft retained');
    return data;
  }
  async function request(url, body, {signal, budget=12000}={}) {
    // This observes HTTP, never cancels host work or permits a repeated Send.
    const controller = new AbortController(), cancel = () => controller.abort();
    signal?.addEventListener('abort',cancel,{once:true});
    if (signal?.aborted) cancel();
    const timer = setTimeout(cancel,budget);
    try {
      const response = await fetch(url,{method:body === undefined ? 'GET' : 'POST',cache:'no-store',signal:controller.signal,
        ...(body === undefined ? {} : {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
      const data = JSON.parse(await response.text());
      if (!response.ok) { const e = new Error(data.message || data.error || 'HTTP '+response.status); e.status=response.status; e.code=data.status; throw e; }
      envelope(data);
      if (RESYNC.has(data.status)) { const e = new Error(data.error || data.status); e.code=data.status; throw e; }
      return data;
    } finally { clearTimeout(timer); signal?.removeEventListener('abort',cancel); }
  }
  function frozenIntent() { return {page:state.page,selectionRevision:state.selectionRevision,draftRevision:state.draftRevision,executionId:state.selected}; }
  function unchanged(witness, text) {
    return witness.page === state.page && witness.selectionRevision === state.selectionRevision &&
      witness.draftRevision === state.draftRevision && witness.executionId === state.selected && $('draft').value === text;
  }
  function guard(witness,text) { if (!unchanged(witness,text)) throw new Error('Manager or text changed; message not sent, draft kept'); }
  const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));

  function renderList() {
    const container=$('managers'), old=new Map([...container.children].map(n=>[n.dataset.executionId,n]));
    for (const row of state.managers) {
      let button=old.get(row.executionId);
      if (!button) {
        button=document.createElement('button'); button.type='button'; button.className='m-manager'; button.dataset.executionId=row.executionId;
        button.addEventListener('click',()=>selectManager(button.dataset.executionId));
      }
      button.replaceChildren(document.createTextNode(row.title || row.executionId));
      const detail=document.createElement('small'); detail.textContent=row.lifecycle === 'sleeping' ? 'sleeping · reconnects on Send' : (row.lifecycle || row.status || 'observing');
      button.append(detail); button.setAttribute('aria-pressed',String(row.executionId === state.selected)); container.append(button); old.delete(row.executionId);
    }
    for (const button of old.values()) button.remove();
  }
  function renderState(data) {
    const t=state.target;
    $('title').textContent=t?.title || (state.selected ? 'Manager unavailable' : 'Choose a Manager');
    const live=data?.liveState || t?.liveState;
    $('state').textContent=!t ? '' : (t.lifecycle === 'sleeping' ? 'Sleeping · Send reconnects this Manager' : t.lifecycle || 'Observing')+
      (live?.settings_unverified && !live?.settings_mismatch ? ' · settings unverified (Send still goes through)' : '')+
      (live?.settings_mismatch ? ' · '+(live.settings_gate?.disclosure || live.settings_disclosure || 'settings differ; Re-check settings reads the applied values') : '');
    $('send').disabled=state.sending;
    $('recheck').disabled=state.checking || !writable(t);
    renderJournals();
  }
  function bindManager(row, force=false) {
    const old=state.target;
    state.target={...row,scope:'main'};
    if (force || !old || ['targetRef','generation','sessionRef'].some(k=>old[k] !== row[k])) {
      state.chat={revision:(state.chat?.revision || 0)+1,rows:new Map(),sessionRef:row.sessionRef,
        scopeRef:(row.scopes?.find(s=>s.label === 'main') || row.scopes?.[0])?.scopeRef,
        executionId:row.executionId,generation:row.generation,fileEpoch:null,delta:null,next:null,lo:null,earlierEnd:null,seek:true,busy:false,loaded:false};
      state.follow=true; $('messages').replaceChildren(); notice('Loading recent messages…',false,'read-status');
    }
    renderState();
  }
  async function selectManager(executionId) {
    const row=state.managers.find(t=>t.executionId === executionId); if (!row) return;
    state.selected=executionId; state.selectionRevision++;
    try { write(KEYS.target,executionId); saveDraft(); } catch (e) { notice('Selection/draft only on this page: '+e.message,true); }
    bindManager(row,true); renderList();
    await Promise.all([phoneReadChat(),observeState()]);
  }
  // @beacon[
  //   id=opc-pane@phoneLoadManagers,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Cold-loads and completes the host Manager inventory cursor chain newest first; refresh/reissued handles rebind only the saved same execution and never wake or select a successor.,
  // ]
  async function phoneLoadManagers() {
    if (state.listBusy) return;
    state.listBusy=true;
    try {
      const rows=new Map(); let cursor=null;
      do {
        const data=await request('/api/claude/sessions?'+new URLSearchParams({role:'Manager',...(cursor ? {cursor} : {})}));
        if (!Array.isArray(data.sessions)) throw new Error('Manager inventory missing');
        for (const row of data.sessions) if (registered(row)) rows.set(row.executionId,row);
        const created=row=>Number(row.createdAt) || Date.parse(row.createdAt) || 0;
        state.managers=[...rows.values()].sort((a,b)=>created(b)-created(a) || a.executionId.localeCompare(b.executionId));
        renderList(); notice(data.status === 'discovering' ? 'Discovering Managers…' : '',false,'list-status');
        if (state.selected && rows.has(state.selected)) bindManager(rows.get(state.selected));
        cursor=data.hasMore ? data.nextCursor : null;
        if (data.hasMore && !cursor) throw new Error('Manager inventory continuation missing');
      } while (cursor);
      if (state.selected && !rows.has(state.selected)) {
        state.target=null; state.chat=null; renderState(); notice('Selected Manager is unavailable; retrying the same execution.',true,'read-status');
      }
      if (!rows.size) notice('No host-registered Claude Code Managers found.',false,'list-status');
      state.nextList=Date.now()+5000;
    } catch (e) {
      notice('Managers unavailable: '+e.message+' · retrying',true,'list-status');
      state.nextList=RESYNC.has(e.code) ? 0 : Date.now()+2000;
    } finally { state.listBusy=false; }
  }
  async function resync(reason) {
    notice('Reconnecting to the same conversation: '+reason,false,'read-status');
    state.chat=null;
    await phoneLoadManagers();
    if (state.target && !state.chat) bindManager(state.target,true);
  }
  async function observeState() {
    const t=state.target, revision=state.selectionRevision; if (!t) return;
    try {
      const data=envelope(await request('/api/claude/state?'+query(t)),t);
      if (revision !== state.selectionRevision || state.target?.targetRef !== t.targetRef) return;
      if (data.source !== 'host' || data.role !== 'Manager') throw new Error('not a host Manager');
      state.target={...t,capabilities:data.capabilities,lifecycle:data.lifecycle,liveState:data.liveState}; renderState(data);
    } catch (e) {
      if (revision !== state.selectionRevision) return;
      if (RESYNC.has(e.code)) await resync(e.message);
      else notice('Manager state unavailable: '+e.message+' · retrying',true,'state');
    }
  }
  function prose(event) {
    return typeof event.text === 'string' && !!event.text.trim() &&
      (event.kind === 'user' || event.kind === 'assistant');
  }
  function element(tag, text, className) {
    const node=document.createElement(tag);
    if (text !== undefined) node.textContent=text;
    if (className) node.className=className;
    return node;
  }
  function text(node, value) { if (node.textContent !== value) node.textContent=value; }
  function place(container, nodes) {
    let next=container.firstChild;
    for (const node of nodes) {
      if (node !== next) container.insertBefore(node,next);
      next=node.nextSibling;
    }
  }
  // @beacon[
  //   id=opc-pane@phoneReadTool,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=An opened phone disclosure reads the desktop reader's exact callRef/fileEpoch snapshot without selecting its global inspector; open live calls refresh until settled and stale replies cannot cross conversations.,
  // ]
  async function phoneReadTool(chat, call) {
    if (state.chat !== chat || call.busy || !call.node.open) return;
    const callRef=call.data.callRef, fileEpoch=chat.fileEpoch;
    call.busy=true; call.refresh=false; text(call.status,'Reading stored input/output…');
    try {
      const snapshot=await request('/api/claude/tool-record?'+new URLSearchParams({callRef,fileEpoch}));
      if (state.chat !== chat || call.data.callRef !== callRef || chat.fileEpoch !== fileEpoch) return;
      if (snapshot.callRef !== callRef || snapshot.fileEpoch !== fileEpoch) throw new Error('Tool snapshot identity changed');
      for (const kind of ['input','output']) {
        const value=snapshot[kind];
        text(call[kind],typeof value === 'string' ? value : 'Not available · '+(snapshot[kind+'Availability'] || 'unknown'));
      }
      call.snapshot=snapshot;
      text(call.status,(snapshot.inputFinal === false ? 'Streaming input · ' : '')+(snapshot.status || 'status unknown'));
      call.status.dataset.error='false';
    } catch (e) {
      if (state.chat !== chat || call.data.callRef !== callRef) return;
      text(call.status,'Tool read unavailable: '+e.message+' · tap Refresh to retry.'); call.status.dataset.error='true';
    } finally { call.busy=false; }
  }
  function toolViews(chat, row, event) {
    const calls=new Map();
    for (const data of event.calls || []) {
      const key=JSON.stringify([data.block,data.id]);
      let call=row.calls.get(key);
      if (!call) {
        const node=element('details',undefined,'m-tool'), summary=element('summary'), label=element('span'), preview=element('span',undefined,'m-tool-preview');
        const body=element('div',undefined,'m-tool-body'), status=element('div',undefined,'m-tool-status');
        const input=element('pre','Not read yet'), output=element('pre','Not read yet'), refresh=element('button','Refresh'); refresh.type='button';
        summary.append(label,preview); body.append(status,element('h3','Input (stored)'),input,element('h3','Output (stored)'),output,refresh); node.append(summary,body);
        call={node,label,preview,status,input,output};
        node.addEventListener('toggle',()=>{if (node.open) phoneReadTool(chat,call);});
        refresh.addEventListener('click',()=>phoneReadTool(chat,call));
      }
      if (call.data?.callRef !== data.callRef || call.data?.status !== data.status || call.data?.outputBytes !== data.outputBytes) call.refresh=true;
      call.data=data;
      text(call.label,(data.name || 'Tool')+' · '+(data.status || 'unknown'));
      const signature=JSON.stringify([data.name,data.previewData]);
      if (signature !== call.previewSignature) {
        text(call.preview,opcToolPreview.preview(data.previewData,data.name,{descriptor:true})); call.previewSignature=signature;
      }
      calls.set(key,call);
    }
    for (const [key,call] of row.calls) if (!calls.has(key)) call.node.remove();
    row.calls=calls;
    const thinking=new Map(), notes={omitted:'omitted',redacted:'redacted','body-limit':'too large to show · body-limit'};
    for (const data of event.thinking || []) {
      const key=data.blockIndex;
      let block=row.thinking.get(key);
      if (!block) {
        const node=element('details',undefined,'m-thinking'), summary=element('summary'), body=element('pre');
        node.append(summary,body); block={node,summary,body};
      }
      const stored=data.availability === 'stored' && typeof data.text === 'string';
      text(block.summary,'Thinking summary'+(stored ? data.streaming ? ' · streaming' : '' : ' · '+(notes[data.availability] || 'availability unknown')));
      text(block.body,stored ? data.text : 'Summary '+(notes[data.availability] || 'availability unknown')+'.');
      thinking.set(key,block);
    }
    for (const [key,block] of row.thinking) if (!thinking.has(key)) block.node.remove();
    row.thinking=thinking;
    place(row.node,[row.role,...[...thinking.values()].map(b=>b.node),row.body,...[...calls.values()].map(c=>c.node)]);
  }
  function applyEvents(chat, events, summaries=[]) {
    for (const event of [...events,...summaries.filter(update=>Array.isArray(update.calls))]) {
      const key=event.uuid ? (event.scope || 'main')+':'+event.uuid : event.recordRef || chat.fileEpoch+':'+event.seq;
      let row=chat.rows.get(key) || [...chat.rows.values()].find(r=>r.event.recordRef && r.event.recordRef === event.recordRef);
      const visible=['user','assistant'].includes(event.kind) && (prose(event) || event.calls?.length || event.thinking?.length);
      if (!visible) { if (row) { row.node.remove(); chat.rows.delete(row.key); } continue; }
      if (!row) {
        const node=document.createElement('article'), role=document.createElement('div'), body=document.createElement('div');
        role.className='m-role'; body.className='m-prose'; node.append(role,body); row={key,node,role,body,calls:new Map(),thinking:new Map()}; chat.rows.set(key,row);
      }
      row.event=event; row.role.textContent=event.kind === 'user' ? 'You' : 'Manager';
      row.node.className=event.kind === 'user' ? 'm-user' : 'm-assistant'; row.body.hidden=!prose(event);
      if (row.text !== event.text || row.partial !== !!event.partial) {
        row.body.dataset.partial=String(!!event.partial);
        const source=typeof event.text === 'string' ? event.text : '';
        if (event.partial) row.body.textContent=source; else opcMessageMarkdown.render(row.body,source,true);
        row.text=event.text; row.partial=!!event.partial;
      }
      toolViews(chat,row,event);
    }
    // The desktop reader can finish an older call through metadata alone; never
    // fetch a collapsed body just to update its status or argument preview.
    const changed=new Set();
    for (const update of summaries) {
      if (Array.isArray(update.calls)) continue;
      const row=[...chat.rows.values()].find(row=>row.event.recordRef === update.recordRef);
      if (!row) continue;
      row.event={...row.event,calls:(row.event.calls || []).map(call=>call.id === update.id && call.block === update.block ? {...call,...update} : call)};
      changed.add(row);
    }
    for (const row of changed) toolViews(chat,row,row.event);
    const ordered=[...chat.rows.values()].sort((a,b)=>a.event.seq-b.event.seq);
    // Keep the existing recent-prose window, including the tools between its turns.
    // A tool-only tail must not evict the latest readable exchange.
    const cutoff=ordered.filter(row=>prose(row.event)).at(-80)?.event.seq;
    for (const row of ordered) if (cutoff !== undefined && row.event.seq < cutoff) { row.node.remove(); chat.rows.delete(row.key); }
    place($('messages'),ordered.filter(row=>chat.rows.has(row.key)).map(row=>row.node));
    for (const row of chat.rows.values()) for (const call of row.calls.values())
      if (call.node.open && (call.refresh || call.snapshot?.live && !call.snapshot.terminal)) phoneReadTool(chat,call);
  }
  // @beacon[
  //   id=opc-pane@phoneReadChat,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Reads exact-execution tail/delta/continuations and preceding prose behind tool-only tails; keyed Markdown/tool/thinking rows retain disclosures and paused scroll, summary-only tool completions and same-execution stale recovery.,
  // ]
  async function phoneReadChat() {
    const chat=state.chat; if (!chat || chat.busy || !chat.sessionRef || !chat.scopeRef) return;
    chat.busy=true;
    try {
      const params={sessionRef:chat.sessionRef,scopeRef:chat.scopeRef};
      if (chat.next) params.cursor=chat.next;
      else if (chat.loaded && chat.seek && chat.lo > 0) {
        params.fromSeq=Math.max(0,chat.lo-100); chat.earlierEnd=chat.lo;
      }
      else if (chat.delta) params.cursor=chat.delta;
      if (chat.fileEpoch) params.fileEpoch=chat.fileEpoch;
      const data=await request('/api/claude/events?'+new URLSearchParams(params));
      if (state.chat !== chat) return;
      if (data.source !== 'host' || data.role !== 'Manager' || data.executionId !== chat.executionId || data.generation !== chat.generation)
        throw new Error('Conversation Manager identity mismatch');
      if (chat.fileEpoch && data.fileEpoch !== chat.fileEpoch) { await resync('conversation epoch changed'); return; }
      if (!Array.isArray(data.events)) throw new Error('conversation rows missing');
      chat.fileEpoch=data.fileEpoch; chat.sessionRef=data.sessionRef; chat.scopeRef=data.scopeRef;
      chat.delta=data.deltaCursor || chat.delta; chat.next=data.hasMore ? data.nextCursor : null;
      const scroll=$('conversation'), top=scroll.scrollTop;
      applyEvents(chat,[...data.events,...(data.eventUpdates || [])],data.summaryUpdates || []);
      const positions=data.events.map(e=>e.seq).filter(Number.isSafeInteger);
      const previousLo=chat.lo;
      if (positions.length) chat.lo=Math.min(chat.lo ?? Infinity,...positions);
      // An earlier read need only reach the tail already seen, not scan it again.
      if (chat.earlierEnd !== null && positions.length && Math.max(...positions) >= chat.earlierEnd-1) {
        chat.next=null; chat.earlierEnd=null;
      }
      const kinds=new Set([...chat.rows.values()].filter(r=>prose(r.event)).map(r=>r.event.kind));
      chat.seek=!(kinds.has('user') && kinds.has('assistant')) && (chat.lo === null || chat.lo > 0) &&
        !(chat.lo === null && !data.hasMore && data.status === 'complete');
      chat.loaded=true;
      if (state.follow) scroll.scrollTop=scroll.scrollHeight; else scroll.scrollTop=top;
      notice(chat.seek ? 'Looking for the latest conversation before tool activity…' : data.status === 'indexing' ? 'Loading conversation…' :
        chat.rows.size ? '' : 'No prose messages in this conversation yet.',false,'read-status');
      // Keep the cold path quick, including a tail made entirely of tools. Yield between pages.
      const progressed=chat.lo !== previousLo || (chat.next && chat.next !== params.cursor) ||
        (params.fromSeq === undefined && (data.events.length || data.eventUpdates?.length));
      if (progressed && (chat.next || (chat.seek && chat.lo > 0))) setTimeout(()=>phoneReadChat(),0);
    } catch (e) {
      if (state.chat !== chat) return;
      if (RESYNC.has(e.code)) await resync(e.message);
      else notice('Conversation unavailable: '+e.message+' · retrying',true,'read-status');
    } finally { chat.busy=false; }
  }

  function journalValid(op, key) {
    return op?.schemaVersion === 1 && registered(op.target) && UUID.test(op.messageUuid) &&
      key === KEYS.send+op.messageUuid && typeof op.original === 'string' && typeof op.submitted === 'string' &&
      op.submitted === op.original.trim() && !!op.submitted && Number.isFinite(op.createdAt) &&
      typeof op.witness?.page === 'string' && Number.isSafeInteger(op.witness.selectionRevision) && Number.isSafeInteger(op.witness.draftRevision) &&
      op.witness.executionId === op.target.executionId && ['pending','uncertain','accepted','settled','refused','released'].includes(op.state);
  }
  // @beacon[
  //   id=opc-pane@prunePhoneJournals,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Retains the newest 50 finished phone Sends from live storage; unresolved or unreadable records and ACKs still needing draft handling are never pruned.,
  // ]
  function prunePhoneJournals() {
    const finished=[];
    for (let i=0;i<localStorage.length;i++) {
      const key=localStorage.key(i); if (!key?.startsWith(KEYS.send)) continue;
      const raw=read(key); let op;
      try { op=JSON.parse(raw); } catch (_) { continue; }
      if (journalValid(op,key) && ['settled','refused','released'].includes(op.state) &&
          !(op.state === 'settled' && op.receipt?.acknowledged && !op.handledAck)) finished.push({key,raw,op});
    }
    finished.sort((a,b)=>b.op.createdAt-a.op.createdAt || a.key.localeCompare(b.key));
    for (const {key,raw,op} of finished.slice(50)) {
      if (read(key) !== raw) continue; // Another tab's newer, possibly unresolved record wins.
      localStorage.removeItem(key); state.journals.delete(op.messageUuid);
    }
  }
  function saveJournal(op) {
    prunePhoneJournals(); // Free an existing backlog before attempting the durable write.
    const key=KEYS.send+op.messageUuid; write(key,JSON.stringify(op)); state.journals.set(op.messageUuid,op);
    prunePhoneJournals();
  }
  function restoreJournals() {
    try {
      for (let i=0;i<localStorage.length;i++) {
        const key=localStorage.key(i); if (!key?.startsWith(KEYS.send)) continue;
        const raw=read(key);
        try {
          const op=JSON.parse(raw); if (!journalValid(op,key)) throw new Error('invalid record');
          if (!state.journals.has(op.messageUuid)) state.journals.set(op.messageUuid,op);
        } catch (_) { state.badJournals.set(key,raw); }
      }
      prunePhoneJournals();
    } catch (e) { notice('Phone journal could not be read: '+e.message+' · a new Send must still save its journal.',true); }
    renderJournals();
  }
  function pending(t) {
    return [...state.journals.values()].find(op=>op.target.executionId === t?.executionId && !['settled','refused','released'].includes(op.state));
  }
  function releaseSend(messageUuid) {
    const op=state.journals.get(messageUuid); if (!op || ['settled','refused','released'].includes(op.state)) return;
    const updated={...op,state:'released',releasedAt:Date.now(),note:'Deliberately released after checking; never resent. Original retained.'};
    try { saveJournal(updated); notice(updated.note); renderJournals(); }
    catch (e) { notice('Release not saved: '+e.message+' · draft retained',true); }
  }
  function renderJournals() {
    const releases=$('release'); releases.replaceChildren();
    const lines=[];
    for (const op of state.journals.values()) {
      lines.push((op.target.title || op.target.executionId)+' · '+op.messageUuid+' · '+(op.note || op.state));
      if (op.target.executionId === state.selected && !['settled','refused','released'].includes(op.state) && Date.now()-op.createdAt >= 30000) {
        const link=document.createElement('a'); link.href='#'; link.textContent='I checked — release it';
        link.addEventListener('click',e=>{e.preventDefault();releaseSend(op.messageUuid);});
        const p=document.createElement('p'); p.append(document.createTextNode('Send '+op.messageUuid.slice(0,8)+' is unresolved. Check the conversation, then '),link); releases.append(p);
      }
    }
    $('receipts').textContent=lines.join('\n');
    $('unreadable').replaceChildren();
    for (const [key,raw] of state.badJournals) {
      const details=document.createElement('details'), summary=document.createElement('summary'), text=document.createElement('textarea');
      summary.textContent='Unreadable phone Send record set aside (does not hold Send): '+key;
      text.readOnly=true; text.value=raw ?? ''; text.rows=5; details.append(summary,text); $('unreadable').append(details);
    }
  }
  // @beacon[
  //   id=opc-pane@phoneApplyReceipt,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Matches exact durable host UUID/generation/original/submitted evidence; only ACK or safe queued steer clears an unchanged same-Manager draft after verified persistence, including exact restored text on reload, never after release.,
  // ]
  function phoneApplyReceipt(op, data) {
    // A deliberate release may have landed while this read was in flight.
    op=state.journals.get(op.messageUuid) || op;
    envelope(data,op.target);
    const r=data.receipt;
    if (!r) { op.note='Receipt not found yet; querying this UUID only, never resending.'; saveJournal(op); return; }
    if (r.execution_id !== op.target.executionId || r.generation !== op.target.generation || r.message_uuid !== op.messageUuid ||
        r.original !== op.original || r.submitted !== op.submitted || r.durable !== true)
      throw new Error('Exact receipt mismatch; never clear or resend');
    const receipt={durable:true,...Object.fromEntries(['acknowledged','started','completed','queued','delivered','cancelled','uncertain'].map(k=>[k,r[k] === true])),status:r.status};
    const queued=op.steer && receipt.queued && !receipt.uncertain && r.status !== 'uncertain' && !receipt.cancelled;
    const released=op.state === 'released';
    op.receipt=receipt;
    if (!released) op.state=receipt.acknowledged || receipt.completed || receipt.cancelled ? 'settled' : 'accepted';
    op.note=released ? 'Released; receipt observed, never resent.' : receipt.acknowledged ? 'Delivered (exact replay ACK).' :
      receipt.cancelled ? 'Cancelled before delivery; text retained, never resent.' : queued ? 'Queued for the busy Manager at its next tool step.' :
      receipt.completed ? 'Completed; no exact ACK, text retained.' : 'Durably accepted; awaiting exact replay ACK.';
    saveJournal(op);
    if (!released && (receipt.acknowledged || queued) && !op.handledAck) {
      const restored=op.witness.page !== state.page;
      const same=state.selected === op.target.executionId && $('draft').value === op.original &&
        (restored || unchanged(op.witness,op.original));
      if (same) {
        // Do not clobber changed persisted text from another phone tab either.
        const saved=JSON.parse(read(KEYS.draft) || 'null');
        if (saved?.executionId === state.selected && saved.text === op.original) {
          saveDraft(''); $('draft').value=''; state.draftRevision++;
          op.note+=' Unchanged draft cleared; original retained in the journal.';
        } else op.note+=' Stored draft differs; text retained.';
      } else op.note+=' Draft/Manager changed; text retained.';
      op.handledAck=true; saveJournal(op);
    }
    if (op.target.executionId === state.selected) notice(op.note);
    renderJournals();
  }
  async function pollReceipts() {
    for (const op of state.journals.values()) {
      if ((op.state === 'settled' && !(op.receipt?.acknowledged && !op.handledAck)) || ['refused','released'].includes(op.state) || state.receiptBusy.has(op.messageUuid)) continue;
      state.receiptBusy.add(op.messageUuid);
      try { phoneApplyReceipt(op,await request('/api/claude/receipt?'+query(op.target,{messageUuid:op.messageUuid}))); }
      catch (e) { op.note='Receipt observation unavailable: '+e.message+' · same UUID only, never resend'; }
      finally { state.receiptBusy.delete(op.messageUuid); }
    }
    renderJournals();
  }
  function busy(live) {
    if (!live) return false;
    const native=live.native_session_state, closed=live.primary_turn_open === false;
    const ownPermission=live.pending_native_requests && Object.values(live.pending_native_requests).some(r=>!r || typeof r.agent_id !== 'string');
    return !!(live.pending_message_uuids?.length || live.native_retry_active ||
      (['running','requires_action'].includes(native) && !closed) || Number(live.native_queued_turns)>0 || ownPermission ||
      (live.native_state_required && !['idle','running','requires_action'].includes(native)));
  }
  async function reconnect(t, witness, original) {
    notice('Reconnecting to '+t.title+'…');
    let record;
    try { record=await request('/api/claude/reconnect',identity(t),{budget:60000}); }
    catch (e) {
      if (!REFUSED.has(e.status)) await phoneLoadManagers(); // Lost reconnect is not a Send. Rediscover; no automatic reconnect/Send retry.
      throw e;
    }
    guard(witness,original);
    if (record.executionId !== t.executionId || record.uuid !== t.uuid || record.role !== 'Manager' || record.previousGeneration !== t.generation ||
        !Number.isSafeInteger(record.generation) || record.generation < t.generation || typeof record.targetRef !== 'string' || !record.targetRef)
      throw new Error('Reconnect identity/generation mismatch; message not sent');
    let live={...t,...record,source:'host',capabilities:{...t.capabilities,...record.capabilities}};
    for (;;) {
      guard(witness,original);
      try {
        const data=envelope(await request('/api/claude/state?'+query(live)),live);
        guard(witness,original);
        live={...live,lifecycle:data.lifecycle,capabilities:data.capabilities,liveState:data.liveState};
        if (writable(live)) { state.target=live; renderState(data); state.nextList=0; return live; }
        notice('Connecting to '+t.title+' · '+(data.lifecycle || 'waiting for native readiness')+' · edit or choose another Manager to cancel this Send');
      } catch (e) {
        guard(witness,original);
        if (REFUSED.has(e.status)) throw e;
        notice('Connecting to '+t.title+': '+e.message+' · observing, no message sent');
      }
      await delay(2000);
    }
  }
  // @beacon[
  //   id=opc-pane@phoneSend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Deliberate Send clears the Refine cue, validates host state, reconnects sleeping Managers and steers busy own turns; full original/identity/revision/UUID is saved before one POST, with uncertain outcomes query-only and same-execution holds releasable.,
  // ]
  async function phoneSend() {
    $('draft').classList.remove('m-refined');
    if (state.sending) return;
    let t=state.target;
    if (!registered(t)) return notice('Choose a listed Manager; draft kept.',true);
    const original=$('draft').value, submitted=original.trim(); if (!submitted) return notice('Nothing to send.');
    restoreJournals();
    const prior=pending(t);
    if (prior) { notice('Previous Send '+prior.messageUuid.slice(0,8)+' is unresolved; checking its receipt only. Draft kept.',true); await pollReceipts(); return; }
    const witness=frozenIntent(); let op, posted=false;
    state.sending=true; renderState();
    try {
      if (reconnectable(t)) t=await reconnect(t,witness,original);
      guard(witness,original);
      const data=envelope(await request('/api/claude/state?'+query(t)),t);
      guard(witness,original);
      if (data.source !== 'host' || data.role !== 'Manager') throw new Error('Host Manager authority missing');
      t={...t,lifecycle:data.lifecycle,capabilities:data.capabilities,liveState:data.liveState};
      if (!writable(t)) throw new Error(t.reconnectBlocked || 'Manager native input is not ready; draft kept');
      const recoveryNote=retainOriginal(original), messageUuid=crypto.randomUUID();
      if (read(KEYS.send+messageUuid) !== null) throw new Error('Message UUID already has a journal; nothing sent');
      op={schemaVersion:1,target:{...identity(t),source:'host',role:'Manager',uuid:t.uuid,title:t.title},
        messageUuid,original,submitted,createdAt:Date.now(),state:'pending',witness,
        ...(busy(data.liveState) ? {steer:true} : {})};
      saveJournal(op);
      // No await between the durable readback, final input witness and the sole POST.
      guard(witness,original); posted=true;
      const reply=await request('/api/claude/send',{...identity(t),messageUuid,original,submitted,...(op.steer ? {steer:true} : {})});
      phoneApplyReceipt(op,reply);
      if (recoveryNote) notice($('status').textContent+' '+recoveryNote,true);
      if (data.liveState?.settings_unverified && !data.liveState?.settings_mismatch) notice($('status').textContent+' · settings unverified (Send still goes through)');
    } catch (e) {
      if (op) {
        op.state=!posted || REFUSED.has(e.status) ? 'refused' : 'uncertain';
        op.note=(posted ? (op.state === 'refused' ? 'Host refused: ' : 'Reply uncertain; querying same UUID only, never resending: ') : 'Not posted: ')+e.message;
        try { saveJournal(op); } catch (_) { /* Visible draft and any existing journal stay intact. */ }
      }
      notice((op?.note || 'Not sent: '+e.message)+' · draft kept',true);
      if (!posted && RESYNC.has(e.code)) await resync(e.message);
    } finally { state.sending=false; renderState(); }
  }

  function provider() { const p=setting('refine_provider','anthropic'); return Object.hasOwn(DEFAULT_MODELS,p) ? p : 'anthropic'; }
  function model(p) {
    const saved=setting('refine_'+p+'_model'); if (saved?.trim()) return saved;
    try { const models=JSON.parse(setting('refine_'+p+'_models_list','[]')); if (Array.isArray(models) && typeof models[0] === 'string' && models[0].trim()) return models[0]; } catch (_) {}
    return DEFAULT_MODELS[p];
  }
  function dictionary() {
    const terms=JSON.parse(setting('refine_dictionary','[]'));
    if (!Array.isArray(terms) || terms.some(t=>typeof t !== 'string')) throw new Error('Dictionary must be a JSON array of spellings; edit it in Refine setup');
    return terms;
  }
  function parts() {
    const part=(key,def,required) => { const saved=setting(key); return saved === null || (required && !saved.includes(required)) ? def : saved; };
    return {system:part('refine_system_prompt',REFINE_DEFAULT_SYSTEM_PROMPT),context:part('refine_context_preamble',REFINE_DEFAULT_CONTEXT_PREAMBLE,'{{context}}'),
      transcription:part('refine_transcription_preamble',REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE,'{{transcription}}'),finalfence:part('refine_final_fence',REFINE_DEFAULT_FINAL_FENCE)};
  }
  function showSetup() {
    const p=provider(); $('provider').value=p; $('model').value=model(p); $('key').value=setting('refine_'+p+'_api_key','');
    $('thinking').value=setting('refine_think_level','medium'); $('dictionary').value=setting('refine_dictionary','[]');
  }
  function importSettings() {
    try {
      const data=JSON.parse($('import').value);
      if (!data || Array.isArray(data) || typeof data !== 'object') throw new Error('Paste a settings JSON object');
      let count=0, saved=true;
      for (const [key,value] of Object.entries(data)) if (IMPORTABLE.test(key) && typeof value === 'string') { saved=saveSetting(key,value) && saved; count++; }
      showSetup(); $('import').value=''; notice('Imported '+count+' Refine settings (dictionary included when exported).'+
        (saved ? '' : ' Browser storage failed; some settings are only on this page.'),!saved,'setup-status');
    } catch (e) { notice('Import not applied: '+e.message,true,'setup-status'); }
  }
  // @beacon[
  //   id=opc-pane@phoneRefine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Selection-or-whole-box Refine retains the full original and Manager context, delegates history/draft/dictionary assembly and provider completion to opcRefineCore, then splices complete unchanged-input output and lights the editor.,
  // ]
  async function phoneRefine() {
    $('draft').classList.remove('m-refined');
    if (state.refineAbort) { state.refineAbort.abort(); return; }
    const box=$('draft'), original=box.value, t=state.target, selection=state.selectionRevision;
    if (!original.trim()) return notice('Nothing to Refine.');
    const usingSelection=box.selectionEnd > box.selectionStart;
    const start=usingSelection ? box.selectionStart : 0, end=usingSelection ? box.selectionEnd : original.length;
    const transcription=original.slice(start,end);
    if (!transcription.trim()) return notice('The selection is empty; text kept.');
    if (!registered(t)) return notice('Choose a Manager for its conversation context; text kept.',true);
    const p=provider(), apiKey=setting('refine_'+p+'_api_key','').trim();
    if (!apiKey) { $('setup').open=true; $('key').focus(); return notice('Enter or import your Refine key. Reading and Send need no key.'); }
    const backupNote=retainOriginal(original), controller=new AbortController(); state.refineAbort=controller; $('refine').textContent='Cancel Refine';
    notice('Reading this Manager’s context…'+(backupNote ? ' '+backupNote : ''));
    try {
      const revision=selection;
      const ctx=await request('/api/claude/context?'+new URLSearchParams({targetRef:t.targetRef,targetRevision:revision,budgetBytes:51200}),undefined,{signal:controller.signal});
      if (ctx.status !== 'stored' || ctx.source !== 'host' || ctx.targetRef !== t.targetRef || ctx.executionId !== t.executionId ||
          ctx.generation !== t.generation || ctx.targetRevision !== revision || typeof ctx.text !== 'string' || (ctx.scope && ctx.scope !== 'main'))
        throw new Error('Selected Manager context mismatch; text kept');
      if (controller.signal.aborted) throw new Error('Refine cancelled');
      if (state.selected !== t.executionId || selection !== state.selectionRevision || box.value !== original) throw new Error('Manager or text changed; Refine not applied');
      const requestText=opcRefineCore.buildRequest({transcription,history:ctx.text,dictionaryTerms:dictionary(),parts:parts(),
        draftBefore:usingSelection ? original.slice(0,start) : '',draftAfter:usingSelection ? original.slice(end) : ''});
      notice('Refining with this Manager’s context and your dictionary…'+(backupNote ? ' '+backupNote : ''));
      const result=await opcRefineCore.callWithRetry({provider:p,model:model(p),apiKey,thinking:setting('refine_think_level','medium'),
        system:requestText.system,user:requestText.user,signal:controller.signal});
      if (controller.signal.aborted) throw new Error('Refine cancelled; text kept');
      if (state.selected !== t.executionId || selection !== state.selectionRevision || box.value !== original)
        return notice('Refine completed, but the Manager or text changed; your text was kept.');
      const cleaned=result.text.replace(/\s+$/,'');
      box.value=original.slice(0,start)+cleaned+original.slice(end); changedDraft();
      box.setSelectionRange(start,start+cleaned.length); box.classList.add('m-refined');
      notice((usingSelection ? 'Refined selection.' : 'Refined.')+' Full original is in Last original.'+(backupNote ? ' '+backupNote : ''));
    } catch (e) { notice((controller.signal.aborted ? 'Refine cancelled; text kept.' : 'Refine failed: '+e.message+' · text kept; tap Refine to retry.'),!controller.signal.aborted); }
    finally { state.refineAbort=null; $('refine').textContent='Refine'; }
  }
  // @beacon[
  //   id=opc-pane@phoneRecheck,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One fresh get_settings request reads applied model/effort and clears a matching stale host hold, even busy or settings-held; no setters or Send, then ordinary state observation.,
  // ]
  async function phoneRecheck() {
    const t=state.target; if (!writable(t) || state.checking) return;
    state.checking=true; renderState();
    try {
      const data=envelope(await request('/api/claude/control',{...identity(t),requestId:crypto.randomUUID(),operation:'get_settings'}),t), r=data.settingsReadback || {};
      notice(r.applied ? 'Settings re-checked: '+(r.model || 'model unknown')+' · thinking '+(r.effort || 'unknown')+
        (r.blocks_send ? ' · still held: '+(r.gate?.disclosure || r.disclosure || 'host settings hold') : ' · verified, Send is open') :
        'Settings re-check did not verify: '+(r.disclosure || r.state || 'no readback')+' · try again',!r.applied || !!r.blocks_send);
    } catch (e) { notice('Settings re-check failed: '+e.message+' · nothing was changed',true); }
    finally { state.checking=false; await observeState(); renderState(); }
  }
  async function poll() {
    if (state.pollBusy) return;
    state.pollBusy=true;
    try {
      if (Date.now() >= state.nextList) await phoneLoadManagers();
      // A slow old receipt must not hold up the current conversation's read cadence.
      pollReceipts();
      await Promise.all([phoneReadChat(),observeState()]);
    } finally { state.pollBusy=false; }
  }
  function wirePasteSelection() {
    const box=$('draft'); let paste=null;
    const capture=()=>{paste={value:box.value,start:box.selectionStart,end:box.selectionEnd};};
    box.addEventListener('paste',capture);
    box.addEventListener('beforeinput',event=>{
      if (event.inputType === 'insertFromPaste') { if (!paste) capture(); }
      else paste=null;
    });
    box.addEventListener('input',()=>{
      changedDraft();
      const before=paste; paste=null; if (!before) return;
      // Let the browser perform its native paste (including undo and newline normalization).
      // The length delta excludes the replaced selection, so repeated text is unambiguous.
      const value=box.value, end=value.length-(before.value.length-before.end), revision=state.draftRevision;
      if (end < before.start || value.slice(0,before.start) !== before.value.slice(0,before.start) || value.slice(end) !== before.value.slice(before.end)) return;
      setTimeout(()=>{if (box.value === value && state.draftRevision === revision) box.setSelectionRange(before.start,end);},0);
    });
    // A touch on Refine must not discard Safari's textarea range before its click.
    $('refine').addEventListener('pointerdown',event=>{if (document.activeElement === box) event.preventDefault();});
  }
  // @beacon[
  //   id=opc-pane@phoneStart,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Starts the independent phone page without setup, restores only its namespaced draft/selection/recovery/UUID records, selects native pasted passages and wires three actions plus visibility refresh.,
  // ]
  async function phoneStart() {
    try {
      state.selected=read(KEYS.target);
      const saved=JSON.parse(read(KEYS.draft) || 'null'); if (saved && typeof saved.text === 'string') $('draft').value=saved.text;
      $('original').value=read(KEYS.original) || '';
    } catch (e) { notice('Phone draft recovery unavailable: '+e.message,true); }
    restoreJournals(); showSetup();
    wirePasteSelection();
    $('refine').addEventListener('click',phoneRefine); $('send').addEventListener('click',phoneSend); $('recheck').addEventListener('click',phoneRecheck);
    $('provider').addEventListener('change',()=>{saveSetting('refine_provider',$('provider').value);showSetup();});
    $('key').addEventListener('change',()=>saveSetting('refine_'+provider()+'_api_key',$('key').value.trim()));
    $('model').addEventListener('change',()=>saveSetting('refine_'+provider()+'_model',$('model').value.trim()));
    $('thinking').addEventListener('change',()=>saveSetting('refine_think_level',$('thinking').value));
    $('dictionary').addEventListener('change',()=>{
      try { const terms=JSON.parse($('dictionary').value); if (!Array.isArray(terms) || terms.some(t=>typeof t !== 'string')) throw new Error('expected an array of spellings');
        saveSetting('refine_dictionary',$('dictionary').value); notice('Dictionary saved.',false,'setup-status'); }
      catch (e) { notice('Dictionary not saved: '+e.message,true,'setup-status'); }
    });
    $('import').addEventListener('change',importSettings);
    $('conversation').addEventListener('scroll',()=>{const n=$('conversation');state.follow=n.scrollHeight-n.clientHeight-n.scrollTop<32;});
    document.addEventListener('visibilitychange',()=>{if (!document.hidden) { state.nextList=0; poll(); }});
    setInterval(()=>{if (!document.hidden) poll();},1000);
    await poll();
  }
  return {start:phoneStart,loadManagers:phoneLoadManagers,selectManager,readChat:phoneReadChat,observeState,
    refine:phoneRefine,send:phoneSend,recheck:phoneRecheck,poll,pollReceipts,releaseSend,state};
})();

phoneManager.start();
