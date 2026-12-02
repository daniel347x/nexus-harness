/* Shared protocol/journal mechanics only. app.js and m.js retain target, draft and UI ownership. */
'use strict';
(function(root) {
  const same=(a,b)=>!!a && !!b && a.backend === 'opencode' && b.backend === 'opencode' &&
    ['sessionId','witness'].every(k=>a[k] === b[k]);
  const canonical=value=>JSON.stringify(value && typeof value === 'object' ?
    Array.isArray(value) ? value.map(v=>JSON.parse(canonical(v))) : Object.fromEntries(Object.keys(value).sort().map(k=>[k,JSON.parse(canonical(value[k]))])) : value);
  const valid=t=>t?.backend === 'opencode' && /^ses_[A-Za-z0-9]{8,64}$/.test(t.sessionId || '') && /^[a-f0-9]{64}$/.test(t.witness || '');
  async function request(path,body,signal,fetcher=root.fetch.bind(root),onTransport) {
    const url='/api/opencode/'+path, options={method:body === undefined ? 'GET' : 'POST',cache:'no-store',signal,
      ...(body === undefined ? {} : {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})};
    onTransport?.(); // all request preparation is complete; invocation is not proof of host delivery
    const response=await fetcher(url,options);
    const data=await response.json();
    if (!response.ok) { const e=new Error(data.error || 'OpenCode HTTP '+response.status); e.status=response.status; e.data=data; throw e; }
    if (data?.schemaVersion !== 1 || data.backend !== 'opencode') throw new Error('OpenCode response schema/backend mismatch');
    return data;
  }
  // @beacon[
  //   id=opc-pane@createOpenCodeManagerJournal,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Shared device-local OpenCode intent journal: full originals and one execute POST, with proven local pre-execute/transport failures durably not sent and non-holding; possibly-posted outcomes and recovered records only query the same native id. Finished history is bounded by bytes and count and may free space before one quota-write retry; unhandled ACKs, unresolved intents and uncleared delivered sends (the re-send question's evidence) never collect. Explicit missing pane launch receipts retain their existing durable observation retirement. Device adapters keep target/draft and checked-release UI ownership.,
  // ]
  function createOpenCodeManagerJournal({prefix,storage=root.localStorage,fetch:fetcher=root.fetch.bind(root),reclaim=null}={}) {
    const base=prefix+':opencode:', req=(path,body,signal,onTransport)=>request(path,body,signal,fetcher,onTransport);
    const executable=new Set(); // Only this page's successful begin may make its one execute POST.
    function prune({all=false,keep=null}={}) {
      if(!root.opcBrowserStorage) return;
      const finished=[];
      for(let i=0;i<storage.length;i++) {
        const name=storage.key(i); if(!name?.startsWith(base)) continue;
        const raw=storage.getItem(name);let record;
        try { record=JSON.parse(raw); } catch(_) { continue; }
        if(!record?.operationId || !record.intent || !['send','control','launch'].includes(record.kind) ||
            record.intent.schemaVersion!==1 || record.intent.backend!=='opencode' ||
            record.intent.operationId!==record.operationId || record.intent.kind!==record.kind ||
            record.kind!=='launch' && !valid(record.intent.target) ||
            key(record)!==name || !Number.isFinite(record.createdAt)) continue;
        if(record.kind==='send' && acknowledged(record) && !record.handledAck) continue;
        // An uncleared delivered send (m.js Leg 9) is the re-send question's evidence while its draft still holds the
        // exact acknowledged words: it is not finished history and never collects here.
        const done=record.kind==='send' ? record.notSent || record.releasedAt || record.receipt?.state==='failed' || record.receipt?.state==='delivered' && acknowledged(record) && record.handledAck && !record.uncleared :
          record.kind==='launch' ? record.handledLaunch && (record.adopted || record.receiptMissingAt || ['failed','conflict'].includes(record.receipt?.state)) :
          ['applied','failed'].includes(record.receipt?.state);
        if(done) finished.push({key:name,raw,at:record.createdAt});
      }
      for(const entry of root.opcBrowserStorage.expired(finished,{all,keep})) {
        if(storage.getItem(entry.key)===entry.raw) storage.removeItem(entry.key);
      }
    }
    function key(record) { return base+record.kind+':'+(record.intent.target?.sessionId || 'new')+':'+record.operationId; }
    function current(record) {
      const raw=storage.getItem(key(record)), saved=raw ? JSON.parse(raw) : record;
      if (canonical(saved.intent) !== canonical(record.intent)) throw new Error('OpenCode journal intent conflict; original retained');
      return saved;
    }
    function save(record) {
      const name=key(record), old=storage.getItem(name), prior=old ? JSON.parse(old) : null;
      prune({keep:name});
      if (prior) {
        if (canonical(prior.intent) !== canonical(record.intent)) throw new Error('OpenCode journal intent conflict; original retained');
        record={...record,...(prior.releasedAt ? {releasedAt:prior.releasedAt} : {}),
          ...(prior.handledAck ? {handledAck:true} : {}),...(prior.adopted ? {adopted:true} : {}),
          ...(prior.handledLaunch ? {handledLaunch:true} : {}),...(prior.receiptMissingAt ? {receiptMissingAt:prior.receiptMissingAt} : {}),
          ...(prior.notSent ? {notSent:prior.notSent,phase:'not-sent'} : {})};
      }
      const raw=JSON.stringify(record);
      if(root.opcBrowserStorage) root.opcBrowserStorage.write(storage,name,raw,keep=>{prune({all:true,keep});reclaim?.(keep);});
      else {
        storage.setItem(name,raw);
        if (storage.getItem(name) !== raw) throw new Error('OpenCode journal readback failed; full draft retained');
      }
      prune({keep:name});
      return record;
    }
    function entries(kind=null,target=null) {
      const result=[];
      for (let i=0;i<storage.length;i++) {
        const name=storage.key(i); if (!name?.startsWith(base)) continue;
        if (kind && !name.startsWith(base+kind+':')) continue;
        if (target && !(kind ? [kind] : ['send','control','launch']).some(k=>name.startsWith(base+k+':'+target.sessionId+':'))) continue;
        const record=JSON.parse(storage.getItem(name));
        if (!record?.operationId || !record.intent || !['send','control','launch'].includes(record.kind))
          throw new Error('OpenCode recovery record unreadable; preserve/export browser data before releasing it');
        if ((!kind || record.kind === kind) && (!target || same(record.intent.target,target))) result.push(record);
      }
      return result.sort((a,b)=>(a.createdAt || 0)-(b.createdAt || 0));
    }
    function verify(record,data) {
      if (data.operationId !== record.operationId || data.kind !== record.kind || canonical(data.intent) !== canonical(record.intent) ||
          (record.nativeId && data.nativeId !== record.nativeId) ||
          (record.kind === 'send' && !/^msg_[a-f0-9]{12}[A-Za-z0-9]{14}$/.test(data.nativeId || '')) ||
          (record.kind === 'launch' && !/^ses_[a-f0-9]{12}[A-Za-z0-9]{14}$/.test(data.nativeId || '')))
        throw new Error('OpenCode receipt does not match the exact intent/native id; not acknowledged');
      return data;
    }
    function compact(data) {
      const {intent,...receipt}=data;
      return {...receipt,intentRef:data.operationId}; // Exact body was verified; retain it ONCE in record.intent.
    }
    function observed(record,data) {
      verify(record,data);
      return save({...record,nativeId:data.nativeId,receipt:compact(data),phase:'observed',error:null});
    }
    async function begin(kind,fields,witness={}) {
      const operationId=root.crypto.randomUUID();
      const intent={schemaVersion:1,backend:'opencode',operationId,kind,...fields};
      let record={operationId,kind,intent,...witness,createdAt:Date.now(),phase:'preparing'};
      try {
        record=save(record);
        const data=verify(record,await req('intent',intent));
        record=save({...record,nativeId:data.nativeId,receipt:compact(data),phase:'prepared'});
        executable.add(operationId);
      } catch (e) {
        // /intent only prepares; even a lost preparation reply cannot have executed this Send.
        if (kind === 'send') notSent(record,e.message);
        else save({...record,phase:'uncertain',error:e.message});
        throw e;
      }
      return record;
    }
    async function poll(record) {
      record=current(record);
      if (record.receiptMissingAt || record.notSent) return record;
      try { return observed(record,await req('receipt?'+new URLSearchParams({operationId:record.operationId}))); }
      catch (e) {
        record=current(record); // retain another tab's receipt/disposition that arrived while this GET was in flight
        // This is the pane journal's absence, NOT proof that the native create never happened.
        const missing=record.kind === 'launch' && !acknowledged(record) && !['failed','conflict'].includes(record.receipt?.state) &&
          e.status === 404 && e.data?.schemaVersion === 1 && e.data.backend === 'opencode' && e.data.status === 'missing';
        return save({...record,error:e.message,phase:missing ? 'receipt-missing' : 'uncertain',...(missing ? {receiptMissingAt:Date.now()} : {})});
      }
    }
    async function execute(record) {
      const authorized=executable.has(record.operationId);
      let posted=false;
      try {
        record=current(record);
        if (record.notSent || record.releasedAt) return record;
        // A recovered/observed prepared record never executes automatically. Only this begin's caller may do it.
        if (record.receiptMissingAt || record.phase !== 'prepared' || !executable.has(record.operationId)) return poll(record);
        executable.delete(record.operationId);
        record=save({...record,phase:'posting'});
        const path={send:'send',launch:'launch-manager',control:'control'}[record.kind];
        return observed(record,await req(path,{schemaVersion:1,backend:'opencode',operationId:record.operationId},undefined,()=>{ posted=true; }));
      } catch (e) {
        // Only this page's unused begin authority proves a new execution has not happened.
        // A recovered/repeated execute's local read failure says nothing about an earlier POST.
        if (record.kind === 'send' && authorized && !posted) return notSent(record,e.message);
        record=save({...record,phase:'uncertain',error:e.message});
        return poll(record);  // a missing receipt is uncertainty, never a second POST
      }
    }
    function acknowledged(record) {
      const r=record?.receipt;
      return !!r && r.acknowledged === true && !['conflict','uncertain','prepared','accepted'].includes(r.state) &&
        (r.intentRef === record.operationId || r.intent && canonical(r.intent) === canonical(record.intent)) && r.nativeId === record.nativeId;
    }
    function pending(target) {
      return entries('send',target).find(r=>!r.notSent && !r.releasedAt && !acknowledged(r) && r.receipt?.state !== 'failed') || null;
    }
    function release(record) { return save({...current(record),releasedAt:Date.now()}); }
    // A local failure before execute's transport is different from Dan's checked release and from host refusal.
    // Retain the complete intent/native id and any preparation receipt; no observation can turn it into a retry.
    function notSent(record,reason) {
      executable.delete(record.operationId);
      return save({...record,phase:'not-sent',notSent:{at:Date.now(),reason},error:reason});
    }
    async function validate(sid,signal) {
      const data=await req('manager?'+new URLSearchParams({id:sid}),undefined,signal);
      if (!valid(data.target) || data.target.sessionId !== sid || data.capabilities?.send !== true)
        throw new Error('OpenCode Manager identity/authority did not validate');
      return data;
    }
    // The journal's own transport, kept so an injected fetcher still serves; the one context service
    // owns the query and the reply checks.
    async function context(target,mode='whole',budget=51200,signal) {
      return root.opcContextService.create({opencode:(url,o)=>req(url.slice('/api/opencode/'.length),undefined,o.signal)})
        .readConversation({backend:'opencode',target},{mode,budgetBytes:budget},{signal});
    }
    try { prune(); } catch(_) { /* Unavailable storage keeps its records; the next deliberate write reports why. */ }
    return {request:req,save,entries,begin,execute,poll,acknowledged,pending,release,notSent,validate,context,same,valid,prune};
  }
  function contextLabel(c) {
    if (!c || c.usedTokens == null) return 'OpenCode context unknown';
    return 'OpenCode context '+(c.window ? (100*c.usedTokens/c.window).toFixed(1)+'% · ' : '')+
      c.usedTokens.toLocaleString()+(c.window ? ' / '+c.window.toLocaleString() : ' · window unknown')+
      ' · '+c.basis+(c.measuredAt ? ' · as of '+new Date(c.measuredAt).toLocaleString() : '');
  }
  const api={create:createOpenCodeManagerJournal,request,same,valid,contextLabel};
  root.opcOpenCodeManager=api;
  if (typeof module !== 'undefined') module.exports=api;
})(globalThis);
