/* Size-only origin diagnostics, typed-record wrapping and one quota-recovery attempt. Journal owners decide what is disposable. */
'use strict';
(function(root) {
  const FINISHED_BYTES=512*1024, FINISHED_COUNT=50;
  // The origin's key families are the server's declaration (GET /api/app/metadata, storage_families); this file keeps
  // no list of its own, so a renamed key family moves in one place.
  function appMetadata() {
    const holder=root.opcAppMetadata;
    if(!holder || typeof holder!=='object') throw new Error('browser-storage.js: app metadata is not loaded; app-metadata.js must run before any storage consumer');
    const payload=typeof holder.get==='function'?holder.get():holder;
    if(!payload || typeof payload!=='object') throw new Error('browser-storage.js: app metadata is empty');
    return payload;
  }
  // Explicit matches keep declaration order; the declared fallback family takes only keys no explicit family matched.
  function families() {
    const declared=appMetadata().storage_families;
    if(!Array.isArray(declared)) throw new Error('browser-storage.js: app metadata carries no storage_families');
    return declared.map(family=>{
      const exact=[].concat(family?.exact || []), prefixes=[].concat(family?.prefixes || []);
      return {label:family?.label,fallback:family?.fallback===true,
        matches:key=>exact.includes(key) || prefixes.some(prefix=>key.startsWith(prefix))};
    });
  }
  const bytes=(key,value)=>2*(key.length+value.length);
  // @beacon[
  //   id=opc-pane@measureBrowserStorage,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=Counts origin-local key and value UTF-16 bytes by kind without returning text or secrets, classifying through the server's storage_families (exact keys, prefixes and its one fallback) read at call time; unreadable storage is explicitly partial. Beside it, wrapRecord/unwrapRecord read and write the typed version-1 browser record and hand a pre-cutover plain record back untouched, so an unsent draft is never dropped. Marks live on the server and add no browser-local cache here.,
  // ]
  function measure(storage) {
    const list=families();
    const kinds=Object.fromEntries(list.map(({label})=>[label,{keys:0,bytes:0}]));
    let totalBytes=0,complete=true;
    try {
      for(let i=0;i<storage.length;i++) {
        const key=storage.key(i); if(typeof key!=='string') continue;
        const value=storage.getItem(key); if(typeof value!=='string') { complete=false;continue; }
        const kind=(list.find(family=>family.matches(key)) || list.find(family=>family.fallback)).label,size=bytes(key,value);
        kinds[kind].keys++;kinds[kind].bytes+=size;totalBytes+=size;
      }
    } catch(_) { complete=false; }
    return {totalBytes,kinds,complete};
  }
  // The typed record a new browser-local write uses: its kind, its own id, the marks target it belongs to, the server
  // revision it was written against, and its payload. Pure data; nothing here reads or rewrites stored text.
  function wrapRecord(kind,id,targetRef,revision,payload) {
    return {schema_version:1,record_kind:kind,record_id:id,target_ref:targetRef,revision,payload};
  }
  // Read one stored record without loss. A version-1 record comes back as it was written (its kind checked against
  // expectedKind when one is given); an explicitly versioned record must be version 1. Older unversioned draft JSON
  // (or the plain words) written before this
  // cutover — comes back as a schema_version 0 record still carrying its own payload, so an unsent Dan draft is read,
  // not discarded: `(unwrapped.payload ?? unwrapped).text` is the draft either way.
  function unwrapRecord(raw,expectedKind) {
    let parsed=raw;
    if(typeof raw==='string') { try { parsed=JSON.parse(raw); } catch(_) { parsed=raw; } }
    if(parsed && typeof parsed==='object' && Object.prototype.hasOwnProperty.call(parsed,'schema_version')) {
      if(parsed.schema_version!==1) throw new Error('browser storage record has unsupported schema_version '+parsed.schema_version);
      if(expectedKind!=null && parsed.record_kind!==expectedKind)
        throw new Error('browser storage record '+parsed.record_id+' is '+parsed.record_kind+', not '+expectedKind);
      return parsed;
    }
    return {schema_version:0,record_kind:expectedKind || (parsed && typeof parsed==='object' ? parsed.record_kind || null : null),payload:parsed,legacy:true};
  }
  function describe(storage) {
    const report=measure(storage),size=value=>(value/1024).toFixed(1)+' KiB';
    return 'Storage use (UTF-16 key + value estimate'+(report.complete?'':', partial; some storage could not be read')+'): '+
      size(report.totalBytes)+' total; '+Object.entries(report.kinds).filter(([,kind])=>kind.keys)
        .sort((a,b)=>b[1].bytes-a[1].bytes).map(([name,kind])=>name+' '+size(kind.bytes)+' ('+kind.keys+' keys)').join('; ')+'.';
  }
  function failure(storage,error) {
    return new Error('Browser storage is full or unavailable. Copy your draft and Last original somewhere safe; '+
      'do not clear site data while any Send is unresolved. '+describe(storage)+' '+(error?.message || String(error)));
  }
  const quota=error=>error?.name==='QuotaExceededError' || error?.name==='NS_ERROR_DOM_QUOTA_REACHED' || error?.code===22 || error?.code===1014;
  // @beacon[
  //   id=opc-pane@writeBrowserStorage,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=Writes and verifies exact bytes before returning; only a quota error invokes the caller's finished-journal collector and retries once. Remaining failures report size-only storage kinds beside the existing draft-copy guidance; no transport or draft deletion.,
  // ]
  function write(storage,key,value,reclaim=null) {
    const attempt=()=>{
      storage.setItem(key,value);
      if(storage.getItem(key)!==value) throw new Error('browser storage readback failed');
    };
    try { attempt(); }
    catch(error) {
      if(quota(error) && reclaim) {
        try { reclaim(key);attempt();return; }
        catch(retry) { throw failure(storage,retry); }
      }
      throw failure(storage,error);
    }
  }
  // Newest first, whole records only. This budgets disposable history, never the size of a Send.
  function expired(entries,{all=false,keep=null}={}) {
    const held=entries.find(entry=>entry.key===keep);
    let used=held?bytes(held.key,held.raw):0,count=held?1:0;
    return entries.sort((a,b)=>b.at-a.at || a.key.localeCompare(b.key)).filter(entry=>{
      if(entry.key===keep) return false;
      used+=bytes(entry.key,entry.raw);count++;
      return all || used>FINISHED_BYTES || count>FINISHED_COUNT;
    }).reverse(); // Free oldest first; the current write's kept record is never a collection target.
  }
  const api={measure,describe,failure,write,expired,wrapRecord,unwrapRecord,bytes,quota,FINISHED_BYTES,FINISHED_COUNT};
  root.opcBrowserStorage=api;
  if(typeof module!=='undefined') module.exports=api;
})(globalThis);
