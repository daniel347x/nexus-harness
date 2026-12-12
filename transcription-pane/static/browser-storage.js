/* Size-only origin diagnostics and one quota-recovery attempt. Journal owners decide what is disposable. */
'use strict';
(function(root) {
  const FINISHED_BYTES=512*1024, FINISHED_COUNT=50;
  const families=[
    ['Phone Send journals',key=>key.startsWith('pane_m_v1:send:')],
    ['Phone draft mirror',key=>key==='pane_m_v1:draft'],
    ['Phone originals',key=>key==='pane_m_v1:original'],
    ['Main draft edit records',key=>key.startsWith('pane_m_v1:drafts') || key.startsWith('pane_drafts_v1')],
    ['OpenCode journals',key=>key.startsWith('pane_m_v1:manager:opencode:') || key.startsWith('pane_manager_v1:opencode:')],
    ['Phone controls',key=>key.startsWith('pane_m_v1:control:')],
    ['Note edit records',key=>key.startsWith('opc_note_draft_v1:')],
    ['Reply drafts',key=>key.startsWith('pane_reply') || key.startsWith('pane_m_v1:reply')],
    ['Desktop Send journals',key=>key.startsWith('pane_claude_send_v1')],
    ['Desktop controls',key=>key.startsWith('pane_claude_control_v1')],
    ['Desktop drafts and originals',key=>['pane_draft','pane_manager_draft_v1','pane_last_sent','pane_originals_v1'].includes(key) || key.startsWith('pane_manager_original_v1:')],
    ['View history',key=>key.startsWith('pane_view_history_v1:')],
    ['Journal exports',key=>key.startsWith('pane_claude_journal_quarantine_v1')],
    ['Settings and other',()=>true],
  ];
  const bytes=(key,value)=>2*(key.length+value.length);
  // @beacon[
  //   id=opc-pane@measureBrowserStorage,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=Counts origin-local key and value UTF-16 bytes by kind without returning text or secrets; unreadable storage is explicitly partial. Marks live on the server and add no browser-local cache here.,
  // ]
  function measure(storage) {
    const kinds=Object.fromEntries(families.map(([name])=>[name,{keys:0,bytes:0}]));
    let totalBytes=0,complete=true;
    try {
      for(let i=0;i<storage.length;i++) {
        const key=storage.key(i); if(typeof key!=='string') continue;
        const value=storage.getItem(key); if(typeof value!=='string') { complete=false;continue; }
        const kind=families.find(([,matches])=>matches(key))[0],size=bytes(key,value);
        kinds[kind].keys++;kinds[kind].bytes+=size;totalBytes+=size;
      }
    } catch(_) { complete=false; }
    return {totalBytes,kinds,complete};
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
  const api={measure,describe,failure,write,expired,bytes,quota,FINISHED_BYTES,FINISHED_COUNT};
  root.opcBrowserStorage=api;
  if(typeof module!=='undefined') module.exports=api;
})(globalThis);
