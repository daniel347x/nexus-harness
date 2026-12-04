'use strict';

// @beacon[
//   id=opc-pane@phoneManager,
//   slice_labels=opc-pane,opc-conversation,
//   kind=ast,
  //   comment=Actual phone page owner with optional C13 reader clock and limit dependencies; default IO and scheduling remain late and fixtures isolated. One conversation-selection owner routes choices under the latest press. Final user Desk messages use the shared compact ruling links without changing source Copy or Manager input. Chat status discloses clipping; Send keeps its transport witness and checked release. Running is a lazy view of the shared desktop strip with a separate inventory frame and changes no Manager or draft. Session-start words and their alternate persist through C8 until an accepted launch holds their exact opening.,
// ]
const phoneManager = (({reader,clock:timers,limits={}} = {}) => {
  const hostClock=timers || globalThis, Date=hostClock.Date || globalThis.Date, performance=hostClock.performance || globalThis.performance;
  // Default lookup remains late, as before C13; only explicit fixture dependencies are captured.
  const fetch=reader ? reader.fetch.bind(reader) : (...args)=>globalThis.fetch(...args);
  const setTimeout=timers ? timers.setTimeout?.bind(timers) : (...args)=>globalThis.setTimeout(...args),
    clearTimeout=timers ? timers.clearTimeout?.bind(timers) : (...args)=>globalThis.clearTimeout(...args),
    setInterval=timers ? timers.setInterval?.bind(timers) : (...args)=>globalThis.setInterval(...args),
    clearInterval=timers ? timers.clearInterval?.bind(timers) : (...args)=>globalThis.clearInterval(...args);
  const requestAnimationFrame=timers ? timers.requestAnimationFrame?.bind(timers) : (...args)=>globalThis.requestAnimationFrame(...args),
    cancelAnimationFrame=timers ? timers.cancelAnimationFrame?.bind(timers) : (...args)=>globalThis.cancelAnimationFrame(...args);
  const TAIL_PROSE=limits.tailProse ?? 80;
  const $ = id => document.getElementById('m-' + id);
  const runningStrip=globalThis.opcToolReading?.runningTools?.($('running-tools'),document);
  const NS = 'pane_m_v1:', KEYS = {draft:NS+'draft', target:NS+'target', original:NS+'original', send:NS+'send:', control:NS+'control:', launch:NS+'launch', noContext:NS+'no_context', selectionEpoch:NS+'selection_epoch', selectionMarker:NS+'selection_marker', ocTarget:NS+'target:opencode:', claudeNames:NS+'claude_manager_names', thinkingRound:NS+'thinking_current_round', thinkingFull:NS+'thinking_full_height'};
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
  const OC_SID = /^ses_[A-Za-z0-9]{8,64}$/;
  // The lead's shared server-journal mechanics (static/opencode-manager.js). Absent (an old fixture or an older
  // page) only disables first-class OpenCode Managers; native Claude Managers keep working exactly as before.
  const ocApi = globalThis.opcOpenCodeManager?.create({prefix:NS+'manager',reclaim:keep=>prunePhoneJournals({all:true,keep})}) || null;
  // The text box's own Send state (status-toast.js): on while a Send to the selected Manager is on its way (renderJournals,
  // from Send's own hold), "delivered" a moment on its receipt. Absent with an older status-toast.js: no cue, as before.
  const sendCue = globalThis.opcStatusToast?.sendCue?.($('draft')) || null;

  // A Manager row's backend and the one identity this page selects it by: a Claude executionId, an OpenCode ses_ id.
  // Never an OpenCode id in Claude execution fields: every Claude-only adapter stays behind backend==='claude'.
  function backendOf(row) { return row?.backend === 'opencode' || OC_SID.test(row?.sessionId || '') ? 'opencode' : 'claude'; }
  function mid(row) { return !row ? null : backendOf(row) === 'opencode' ? (row.sessionId || row.id || null) : row.executionId || null; }
  function ocTarget(t) { return t && backendOf(t) === 'opencode' ? {backend:'opencode',sessionId:t.sessionId,witness:t.witness} : null; }
  function ocReady(t) { return !!ocApi && !!t && backendOf(t) === 'opencode' && !!t.witness && ocApi.valid(ocTarget(t)) && t.capabilities?.send === true; }
  function ocKnown(row) { return backendOf(row) === 'opencode' && row.kind === 'manager' && row.manager === true && OC_SID.test(row.id || row.sessionId || ''); }
  function ocName(model) {
    if (!model || typeof model !== 'object') return 'model unknown';
    const label = typeof model.name === 'string' && model.name ? model.name : [model.providerID, model.id].filter(Boolean).join('/') || 'model unknown';
    return label + (model.variant ? ' · ' + model.variant : '');
  }
  function noContext() { return setting(KEYS.noContext,'false') === 'true'; }
  function selectionToken(id) { return !id ? null : (OC_SID.test(id) ? 'opencode:' : 'claude:')+id; }
  function createdMs(row) {
    const n=Number(row.createdAt);
    return n>0 ? (backendOf(row)==='opencode' && n<100000000000 ? n*1000 : n) : Date.parse(row.createdAt) || 0;
  }
  // The names a Manager row is known by, as the desktop reads them (sessions.js managerKey): an OpenCode Manager's
  // title; a Claude Manager's label, then its title. They order the chips and name ↳ New sub-session.
  function managerNames(row) { return backendOf(row) === 'opencode' ? [row.title] : [row.sessionLabel,row.title]; }
  // The Claude Managers' names from the last good Claude read, kept on this phone for ↳ alone: a page loaded while the
  // Claude host is down lists no Claude chip, yet the newest primary is usually a Claude Manager. Display names only,
  // never an identity or a target; written only when they change.
  function rememberClaudeNames(rows) {
    const value=JSON.stringify(rows.filter(t=>backendOf(t) === 'claude').map(managerNames).slice(0,200));
    if (value === state.claudeNamesSaved) return;
    try { write(KEYS.claudeNames,value); state.claudeNamesSaved=value; } catch (_) { /* ↳ then names from the chips alone */ }
  }
  function rememberedClaudeNames() {
    try {
      const names=JSON.parse(read(KEYS.claudeNames) || '[]');
      return Array.isArray(names) ? names.filter(n=>Array.isArray(n) && n.every(x=>x == null || typeof x === 'string')) : [];
    } catch (_) { return []; }
  }
  // The chip strip's order, the desktop Manager Sessions' own (manager-order.js): by Manager-Session number, highest
  // first, each primary followed by its sub-sessions (so the newest primary is always the leftmost chip), both
  // backends together; liveness never moves a chip. A page without manager-order.js keeps newest created first.
  function managerOrder(a,b) {
    const compare=globalThis.opcManagerOrder?.compare;
    if (!compare) return createdMs(b)-createdMs(a) || String(mid(a)).localeCompare(String(mid(b)));
    const key=row=>({names:managerNames(row), created:createdMs(row), id:mid(row)});
    return compare(key(a),key(b));
  }
  // A Manager's last activity in seconds, from what the list already carries: a Claude row's host activity stamp,
  // its transcript's last turn or its creation; an OpenCode row's update, idle or creation time. null = unknown.
  function lastActive(row) {
    const stamps=backendOf(row) === 'opencode' ? [row.updatedAt,row.idleAt,row.createdAt] :
      [row.liveState?.last_activity_at,row.turnFacts?.lastAt,row.createdAt];
    const known=stamps.filter(n=>typeof n === 'number' && Number.isFinite(n) && n > 0).map(n=>n > 100000000000 ? n/1000 : n);
    return known.length ? Math.max(...known) : null;
  }
  // Open: a Claude Manager neither sleeping nor ended (live, getting ready); an OpenCode Manager while busy.
  function openManager(row) { return backendOf(row) === 'opencode' ? row.busy === true : !['sleeping','ended'].includes(row.lifecycle); }
  // The chips shown (manager-order.js recent): active within STRIP_DAYS, open, the newest Manager-Session number
  // (primary and sub-sessions) and the selected one; state.managers itself stays whole for selection and ↳ names.
  function stripRows() {
    const recent=globalThis.opcManagerOrder?.recent; if (!recent) return state.managers;
    return recent(state.managers.map(row=>({row,names:managerNames(row),lastActive:lastActive(row),open:openManager(row),
      keep:mid(row) === state.selected})),Date.now()/1000).map(item=>item.row);
  }
  const RESYNC = new Set(['stale','stale-epoch','stale-generation','gap','reload-required','changed-index','generation','target-mismatch','view-only','exit']);
  // A slow or failed conversation read never blanks the messages on screen, and it stays silent: this quiet line
  // shows only once the conversation has not caught up after CATCHING_UP_SHOW_MS (its coming and going every few
  // seconds moved the chat), and clears itself with the next good read (SLOW_READ_MS: a read still unanswered after
  // this long counts as catching up too).
  const CATCHING_UP = 'Catching up … the messages on screen stay; newer ones follow by themselves.', SLOW_READ_MS = 4000, CATCHING_UP_SHOW_MS = 30000;
  // The facade's per-read damage witness (a top-level Boolean on the events page): this conversation's stored rows
  // could not be read, so the page shows what the raw log still yields. It is a quiet line of its own beside
  // "Catching up", never a warning, and never a reason to blank rows, disable a button or change Send/Refine.
  const DAMAGED_ROWS = 'stored rows for this conversation are damaged; showing what the raw log allows';
  const REFUSED = new Set([400,403,404,405,409,413]);
  const DEFAULT_MODELS = opcRefineResolver.DEFAULT_MODELS;
  const state = {managers:[], target:null, selected:null, selectionRevision:0, selectionEpoch:0, selectionMarker:null, draftRevision:0, page:crypto.randomUUID(), bootDraft:null,
    journals:new Map(), receiptBusy:new Set(), badJournals:new Map(), chat:null, listBusy:false, pollBusy:false, sending:false, checking:false,
    refineAbort:null, follow:true, stripDriving:false, stripConvAt:null, scrollIntent:-Infinity, scrollMoved:-Infinity, roundsMoved:-Infinity, nextList:0, config:new Map(), view:'chat', maximized:null, refineViewMode:'context', refineViewSeq:0,
    // Tool reading preferences: page-local, defaults after every reload, as on the desktop.
    toolView:{input:'readable',output:'readable'}, wrap:true, launch:null,
    contexts:new Map(), contextNext:new Map(), contextBusy:new Set(), usage:null, usageError:null, usageBusy:false, usageNext:0, stripUsageNext:0,
    // A non-Manager session opened read-only from Programs (Read ›): it owns the conversation panel while
    // open; state.selected/target/chat, the draft, journals, Refine and Re-check stay with the Manager.
    viewing:null, ocActivityBusy:false, ocActivityNext:0, observeNext:0,
    // Press and hold a Manager chip: its model/thinking sheet (tune) and the latest control per execution.
    tune:null, controls:new Map(), controlBusy:new Set(), interruptSending:false,
    // First-class OpenCode Managers: their measured Context reads, the shared journal's last read error, and the
    // slower state cadence (the fast activity read carries busy).
    ocContexts:new Map(), ocContextNext:new Map(), ocContextBusy:new Set(), ocJournalError:null, ocNextState:0, ocControlNext:new Map()};
  const selection=globalThis.opcConversationSelection.createConversationSelection({
    resolveBinding:(identity,scope)=>conversationReader().resolveBinding(identity,scope),
    present:phonePresent,targetOwner:{choose:phoneChoose}});
  // Several drafts (drafts.js): the box shows the active one, each Refine and Send keeps the draft it started on. null on
  // a page without drafts.js, or when its storage cannot load: then the box is the one draft, exactly as before.
  const composerProblems=new Map();
  let drafts=globalThis.opcDrafts ? opcDrafts.create({prefix:NS+'drafts',page:state.page,
    recoverOriginals:handOriginals,onStorageError:(error,failure)=>{
      rememberStorageFailure({kind:'main draft recovery',...failure});
      composerProblem('Draft recovery: '+error.message,failure?.draftId ?? null,'storage');
    }}) : null;
  let shownDraft=null, legacyOriginal='';
  // Reply automatic Sends alone wait on the existing Send/receipt owners. A second tap on that draft joins its one Send.
  const replySends=new Set(), replySendWaiters=new Set();
  // A plain Send that finds another Send's POST still in flight waits here (phoneSend), woken when it settles.
  const sendWaiters=new Set();
  // A Send's wait wakes when any in-flight Send settles: the waiters go one by one, oldest first.
  function wakeSendWaiters() { const waiting=[...sendWaiters]; sendWaiters.clear(); for (const wake of waiting) wake(); }
  // Each draft's running Refine (key: draft id; null without drafts): its controller and the button that shows Cancel.
  const jobs=new Map();
  let structure=null, chunking=0;  // the 🧱 structure lane (phoneStructure) and the chunks on their way in (deliverDictated)
  let dictation=null, sendGate=null;  // 🎙 (dictation.js), and the wait before a Send with its ✕ Cancel send (opcStructure.gate)

  // quiet: a routine Refine/Send progress note (data-toast="quiet"). No note pops up, quiet or not: status-toast.js keeps
  // each in the hidden status node and ⋯ → Status messages, an error marking ⋯ red; the box shows a Send (sendCue).
  function notice(text, error=false, id='status', quiet=false) {
    const node=$(id);
    // An unchanged polling note must not replace its text node and discard a native selection.
    if (node.textContent !== text) node.textContent = text;
    node.dataset.error = String(error);
    if (quiet && !error) node.dataset.toast='quiet'; else delete node.dataset.toast;
  }
  // The per-attempt reason, not a read of the shared status line.
  function sendStopped(reason, error=true) {
    if (error) composerProblem(reason);
    notice(reason,error);
    return { reason };
  }
  function read(key) { return localStorage.getItem(key); }
  function write(key, value) {
    try {
      if(globalThis.opcBrowserStorage) return opcBrowserStorage.write(localStorage,key,value,keep=>{
        prunePhoneJournals({all:true,keep});
        ocApi?.prune?.({all:true,keep});
      });
      localStorage.setItem(key, value);
      if (read(key) !== value) throw new Error('browser storage readback failed');
    } catch (e) {
      rememberStorageFailure({kind:'verified browser write',key,attemptedBytes:2*(key.length+value.length)});
      if (globalThis.opcBrowserStorage) throw e;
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
    try {
      write(key,value);
      // A successful thinking write is shared with other panes; only a failed write
      // needs the page-local overlay (which the actual Refine also reads).
      if (key === opcRefineResolver.KEYS.think) state.config.delete(key);
      return true;
    }
    catch (e) { notice('Setting is only on this page: '+e.message,true,'setup-status'); return false; }
  }
  // The one resolver's storage adapter for this page (refine-settings.js): reads honour the
  // in-page config overlay, writes go through saveSetting so a failed store still lands on
  // this page and says so. No local default table or fallback remains in m.js.
  const resolverStorage = {
    getItem: (key) => setting(key, null),
    setItem: (key, value) => { if (!saveSetting(key, value)) throw new Error('browser storage failed'); },
    removeItem: (key) => { state.config.delete(key); try { localStorage.removeItem(key); } catch (_) {} },
  };
  // @beacon[
  //   id=opc-pane@phoneSaveDraft,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Verified phone draft mirror with its exact draft identity revision and write time. A later reload can distinguish a newer same-draft mirror from an older durable edit version; target and selection ownership are unchanged.,
  // ]
  function saveDraft(text=$('draft').value) {
    // The saved draft belongs to the selected target: a Claude executionId (never an OpenCode ses_ id here), and the
    // backend-qualified selection key separately for the OpenCode journal's exact-target checks.
    write(KEYS.draft,JSON.stringify({schemaVersion:1,target:state.selected,
      executionId:OC_SID.test(state.selected || '') ? null : (state.selected || null),text,
      owner:state.selected || null,selectionToken:selectionToken(state.selected),draftRevision:state.draftRevision,selectionEpoch:state.selectionEpoch,
      writer:state.page,revisionToken:crypto.randomUUID(),
      ...(drafts ? {draftId:drafts.activeId(),draftRev:draftRev(drafts.activeId()),updatedAt:Date.now()} : {})}));
  }
  // @beacon[
  //   id=opc-pane@phoneComposerProblem,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One persistent inline composer problem per draft with a storage or operation cause and its own compact diagnostic Copy. It only paints existing failures: no hold target timer poll storage confirmation or transport. Routine progress cannot hide a failure; a verified save or successful retry clears its own cause.,
  // ]
  function composerProblem(message,id=drafts ? drafts.activeId() : null,kind='operation') {
    if (message) composerProblems.set(id,{message:String(message),kind,failure:state.lastStorageFailure || null});
    else if (!kind || composerProblems.get(id)?.kind === kind) composerProblems.delete(id);
    const node=$('composer-problem'); if (!node) return;
    const active=drafts ? drafts.activeId() : null, problem=composerProblems.get(active) || composerProblems.get(null);
    const words=node.querySelector('.m-problem-text') || node;
    words.textContent=problem?.message || ''; node.hidden=!problem;
  }
  // Nothing already sent goes anywhere twice unless Dan plainly asks for it. One plain question by the composer line
  // when an ordinary Send would re-send exactly delivered words this phone could not clear: Yes sends them again as a
  // new message, No — or dismissing the question — sends nothing. Nothing is remembered: every tap of Send on those
  // words asks again. It never widens to another draft, changed words, or a later new message (m.js clearSent/drafts.sent
  // keep the exact-match rule; the settled acknowledged journal record is the only evidence, no second store).
  let composerAsk=null;
  function askResend(info) {
    if (composerAsk) { if (composerAsk.draftId === info.draftId) return composerAsk.promise; dismissResendQuestion(); }
    let answer; const promise=new Promise(resolve=>{answer=resolve;});
    const row=$('composer-question');
    const ask={draftId:info.draftId,words:info.words ?? null,promise,
      settle(choice){ if (composerAsk!==ask) return; composerAsk=null;
        document.removeEventListener('pointerdown',outside,true);
        controls?.abort();
        if (row) row.hidden=true; answer(choice); }};
    const outside=event=>{ if (composerAsk===ask && !row?.contains?.(event.target)) ask.settle('no'); };
    let controls=null;
    if (row) {
      const text=row.querySelector('.m-question-text');
      if (text) text.textContent=info.message;
      row.hidden=false;
      controls=new AbortController();
      $('question-yes')?.addEventListener('click',()=>ask.settle('yes'),{signal:controls.signal});
      $('question-no')?.addEventListener('click',()=>ask.settle('no'),{signal:controls.signal});
      document.addEventListener('pointerdown',outside,true);
    }
    composerAsk=ask;
    return promise;
  }
  function dismissResendQuestion(){ composerAsk?.settle('no'); }
  function rememberStorageFailure(failure) {
    state.lastStorageFailure={...failure,at:new Date().toISOString()};
    state.storageFailures=[...(state.storageFailures || []).slice(-7),state.lastStorageFailure];
  }
  // @beacon[
  //   id=opc-pane@phoneFailureDiagnostics,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Copies the retained bounded Finish trace with size-only origin storage numbers and the last eight failed writer identities so a failed mark cannot hide the preceding journal failure. No draft words error payloads credentials or stored values enter this report. Uses the existing report and inline Copy owner with no archive or Send.,
  // ]
  function phoneFailureDiagnostics() {
    const id=drafts ? drafts.activeId() : null, problem=composerProblems.get(id) || composerProblems.get(null);
    const report=phoneDiagnosticReport(dictation?.diagnostics?.() || [],'');
    const storage=globalThis.opcBrowserStorage?.measure(localStorage) || {complete:false};
    return report.text+'\n\nStorage diagnostics (UTF-16 key and value byte estimate; no stored values):\n'+
      JSON.stringify({problemKind:problem?.kind || null,lastFailedWrite:problem?.failure || state.lastStorageFailure || null,
        recentFailedWrites:state.storageFailures || [],storage},null,2);
  }
  // @beacon[
  //   id=opc-pane@phoneChangedDraft,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Apply the existing input revision then independently attempt the draft version and verified mirror. A version failure no longer skips the mirror or its quota recovery. Failed persistence stays visible inline and in Status without blocking editing. A clean save retries a delivered Send's failed local cleanup; an edit ends the re-send question once the words change.,
  // ]
  function changedDraft() {
    // A delivered draft whose cleanup failed is protected only while its words are still the delivered words: an
    // edit ends the question, exactly as it ends a Send's exact-clear eligibility (Leg 9).
    if (composerAsk && composerAsk.draftId === (drafts ? drafts.activeId() : null) &&
        draftText(composerAsk.draftId) !== composerAsk.words) dismissResendQuestion();
    state.draftRevision++;
    const errors=[];
    try { drafts?.setText(drafts.activeId(),$('draft').value); } catch (e) { errors.push(e.message); }
    try { saveDraft(); } catch (e) { errors.push(e.message); }
    if (errors.length) {
      const problem='Draft is visible but not fully saved. Copy it before reloading. '+[...new Set(errors)].join(' ');
      composerProblem(problem,undefined,'storage'); notice(problem,true);
    } else {
      composerProblem(null,undefined,'storage'); composerProblem(null,null,'storage');
      // A clean save is storage allowing again: retry a delivered Send's failed local cleanup (Leg 9).
      retryUnclearedSends();
    }
    fitDraft(); renderOlder();
  }
  // @beacon[
  //   id=opc-pane@deliverDictated,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone main box's adapter to the one shared dictated delivery function: its existing draft id routing persistence and chunking exclusion then ordinary phoneRefine of the explicit region. Finish bindings detached drafts Scribe doubt and existing apply-or-park stay on phoneRefine; no duplicated append flow or second Refine job.,
  // ]
  async function deliverDictated(text, id, doubted=null, binding=null) {
    const words=String(text || '').trim(); if (!words) return 'empty';
    const key=drafts ? (id && drafts.get(id) ? id : drafts.activeId()) : null;
    if (drafts && id && key !== id) notice('🎙 The draft this recording began on is gone: its words went to the end of the draft in the box.',true);
    return opcDictationFlow.deliver({
      selectChunk:true,
      text:draftText, box:id=>!drafts || id === drafts.activeId() ? $('draft') : null,
      write:(id,text)=>{ if (drafts && id !== drafts.activeId()) drafts.setText(id,text);
        else { $('draft').value=text; changedDraft(); markBreakButton(); } },
      busy:id=>jobs.has(id), chunking:(id,on)=>{ chunking+=on ? 1 : -1; }, landed:id=>structure?.landed(id),
      refine:(id,region,spans,origin)=>paneActivity('refine',()=>phoneRefine('refine',false,null,null,{id,...region},spans,origin?.target))(),
    },words,key,doubted,binding);
  }
  // 🎙's Finish and send (paused, a tap on 📤 beside the box or the hold menu's item), once every chunk is in and refined:
  // the final structure pass (Send waits for it; Send now ends the wait; ✕ Cancel send ends it with nothing sent), then the
  // ordinary Send of that draft.
  const dictatedTargets=new Map();
  // @beacon[
  //   id=opc-pane@captureDictatedTarget,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Capture the composer Manager synchronously at Finish-and-send or Structure-pass-then-Send. The opaque binding lives only through this finish and its pass; it never chooses a conversation or becomes persisted authority. An absent target stays absent rather than following a later selection.,
  // ]
  function captureDictatedTarget(id) {
    const binding={target:state.target ? {...state.target} : {},selectionRevision:state.selectionRevision};
    dictatedTargets.set(id,binding); return binding;
  }
  function releaseDictatedTarget(id,binding,pass) {
    const done=()=>{if (dictatedTargets.get(id) === binding) dictatedTargets.delete(id);};
    if (pass) void Promise.resolve(pass).then(done,done); else done();
  }
  function finishDictated(id,binding) {
    if (binding) dictatedTargets.set(id,binding);
    const pass=structure?.finalPass(id,binding);
    releaseDictatedTarget(id,binding,pass); return pass;
  }
  // @beacon[
  //   id=opc-pane@sendDictated,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Finish-and-send keeps the Manager captured at the tap through its final structure request then the ordinary origin-bound Send. The gate waits on that same pass with its existing Send now and Cancel semantics. Temporary context retires when the pass settles even if its Send wait was cancelled; nothing retargets the composer.,
  // ]
  function sendDictated(id,binding=captureDictatedTarget(id)) {
    dictatedTargets.set(id,binding);
    const send=paneActivity('send',()=>phoneSend(false,id,false,binding.target)),pass=structure?.finalPass(id,binding);
    releaseDictatedTarget(id,binding,pass);
    return sendGate ? sendGate.dictated(id,send,pass) : pass ? Promise.resolve(pass).then(send) : send();
  }
  // ✕ Cancel send (#m-send-cancel, in the box's column where 📤 or ⌨ sat; sendGate) while a Send waits: first 🎙's last
  // chunks (dictation.js options.pending: its cancelSend makes that recording's finish a plain Finish), then the final
  // structure pass. The gate's waits are the one record of what waits: its chunks-phase wait on the shown draft (or the
  // oldest) puts SENDING_TEXT in the bar (gateShown), so the line goes the moment that wait ends, however it ends.
  const SENDING_TEXT='📤 Sends once the last chunk is in and refined …';
  function dictationPending(id, on) { sendGate?.chunks(id,on,()=>dictation?.cancelSend(id)); }
  // The gate's shown wait (structure-pass.js gate show): ✕ Cancel send while any, and the chunks phase's line.
  function gateShown(pending) {
    const x=$('send-cancel'); if (x) x.hidden=!pending;
    if (pending?.phase === 'chunks') structureBar(SENDING_TEXT);
    else if ($('structure')?.querySelector('.m-structure-text')?.textContent === SENDING_TEXT) structureBar('');
  }

  // @beacon[
  //   id=opc-pane@phoneStructure,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone structure lane retains its busy chunk Refine and Send exclusions idle scheduling anchored edits and final pass. A Finish-and-send pass uses its explicit captured Manager context rather than whichever conversation is selected later. Idle work during that finish uses the same temporary binding. Existing Send now Cancel send flash and Undo remain the same.,
  // ]
  function phoneStructure() {
    return opcStructure.lane({ active:()=>drafts ? drafts.activeId() : null, text:draftText, busy:structureBusy, write:structureWrite,
      request:structureRequest, applied:structureApplied, say:(text,error)=>notice(text,error,'status',!error) });
  }
  function structureBusy(id) { return chunking > 0 || jobs.has(id) || !!state.sending || drafts?.live(id)?.mark === 'sending'; }
  async function structureRequest(id, text, signal, binding=null) {
    const resolved=phoneResolved(), p=resolved.provider, apiKey=setting('refine_'+p+'_api_key','').trim(),
      t=(binding || dictatedTargets.get(id))?.target || state.target;
    if (!apiKey) throw new Error('no Refine key on this phone');
    const omit=noContext() || !t || (!registered(t) && !ocReady(t));
    const ctx=omit ? null : await refineContext(t,state.selectionRevision,signal,resolved.budget*1024).catch(()=>null);
    const request=opcStructure.request({ parts:shapedParts(resolved), history:ctx ? ctx.text : '', historyBoundaries:ctx ? historyBoundaries(ctx) : [], draft:text });
    return opcRefineCore.callWithRetry({provider:p,model:resolved.model,apiKey,thinking:resolved.thinking,outputTokens:resolved.outputTokens,
      system:request.system,user:request.user,anthropicUser:request.anthropicUser,routerCache:true,
      cacheKey:'structure:'+(!ctx ? 'no-context' : backendOf(t) === 'opencode' ? 'opencode:'+t.sessionId : 'claude:'+(t.executionId||t.uuid)),signal});
  }
  // Applied edits keep the caret and selection; a box scrolled to its end stays at its end.
  function structureWrite(id, text, map) {
    if (drafts && id !== drafts.activeId()) { drafts.setText(id,text); return; }
    const box=$('draft'), a=box.selectionStart, b=box.selectionEnd, end=box.scrollHeight-box.clientHeight-box.scrollTop<2, top=box.scrollTop;
    box.value=text; changedDraft(); markBreakButton();
    if (map) box.setSelectionRange(map(a),map(b)); else box.setSelectionRange(text.length,text.length);
    box.scrollTop=end ? box.scrollHeight : top;
  }
  function structureBar(text, {now=null,undo=false}={}) {
    const bar=$('structure'); if (!bar) return;
    clearTimeout(structureBar.timer);
    bar.hidden=!text; bar.querySelector('.m-structure-text').textContent=text || '';
    $('structure-now').hidden=!now; $('structure-now').onclick=now;
    $('structure-undo').hidden=!undo;
    if (undo) structureBar.timer=setTimeout(()=>structureBar(''),60000);
  }
  function structureApplied(id, info) {
    notice('🧱 Structure pass: '+info.summary+(info.skipped.length ? ' ('+info.skipped.length+' skipped)' : '')+'.',false,'status',true);
    if (drafts && id !== drafts.activeId()) return;
    const box=$('draft'); box.classList.remove('m-structured'); void box.offsetWidth; box.classList.add('m-structured');
    setTimeout(()=>box.classList.remove('m-structured'),1600);
    structureBar('🧱 '+info.summary,{undo:true});
  }
  // The row's Send waits for the pass on its draft (one running when Send is pressed: sendGate shows the time left with Send
  // now and ✕ Cancel send; a second Send tap meanwhile is Send now), then sends.
  function sendWithStructure() { return sendGate ? sendGate.send(drafts ? drafts.activeId() : null,()=>phoneSend()) : phoneSend(); }
  // ---- The draft a Refine or Send was started on, wherever the box is now (drafts.js); without drafts, the one box.
  function draftText(id) { return !drafts || id === drafts.activeId() ? $('draft').value : drafts.get(id)?.text ?? null; }
  function draftRev(id) { return drafts ? drafts.get(id)?.rev ?? -1 : state.draftRevision; }
  function draftSame(id, rev, text) {
    if (!drafts) return rev === state.draftRevision && $('draft').value === text;
    const d=drafts.get(id);
    return !!d && d.rev === rev && d.text === text && (id !== drafts.activeId() || $('draft').value === text);
  }
  // Wait only for the keyboard's composition to commit (or this Refine's Cancel), never on a timer.
  function waitForDraftComposition(box, signal) {
    return new Promise(resolve => {
      const done=()=>{ box.removeEventListener('compositionend',done); signal.removeEventListener('abort',done); resolve(); };
      box.addEventListener('compositionend',done,{once:true});
      signal.addEventListener('abort',done,{once:true});
      if (signal.aborted) done();
    });
  }
  // A note about a draft the box no longer shows names it by its colour.
  function draftWho(id) {
    if (!drafts || id === drafts.activeId() || drafts.list().length < 2) return '';
    const name=drafts.nameOf(id); return name[0].toUpperCase()+name.slice(1)+' draft · ';
  }
  // A Send's exact receipt clears the draft it sent, by id, even after another draft took the box; only that draft
  // unchanged since the Send (its own revision and text). If the box showed it, the box moves to the empty draft.
  // The optional probe (Leg 9) tells a caller why a clear did not happen: drafts.sent fills failure with 'changed',
  // 'witness', 'hand-off', 'read', 'removal' or 'retained'. The last four are cleanup failures on unchanged
  // delivered words; the boolean contract is unchanged for every caller that passes no probe (app.js).
  function clearSent(id, rev, text, witness, probe) {
    if (!drafts?.get(id) || (id === drafts.activeId() && $('draft').value !== text)) { if (probe) probe.failure='changed'; return false; }
    const release = words => handOriginals(words);
    const ack = witness && witness.key ? { ...witness, release } : { release };
    if (!drafts.sent(id,rev,text,ack,probe)) return false;
    showActiveDraft(); return true;
  }
  // A delivered Send's local cleanup can fail for storage while its words are still the delivered words. Those are
  // delivered-but-uncleared: never "text retained", never sendable without the one plain question, retried when
  // storage allows. 'changed'/'witness' keep today's text-retained reading.
  const CLEAR_FAILURES=new Set(['hand-off','read','removal','retained']);
  const CLEAR_REASONS={'hand-off':'the Last-originals hand-off did not complete','read':'a draft version could not be read',
    'removal':'a draft version could not be removed','retained':'a version still holds the acknowledged words'};
  function clearFailureReason(probe,before=0) {
    let reason=(probe.failure && CLEAR_REASONS[probe.failure]) || 'the draft could not be cleared';
    const recent=(state.storageFailures || []).slice(before).at(-1);
    if (recent?.key) reason+=' ('+recent.key+')';
    return reason;
  }
  // Delivered-but-uncleared evidence, by the settled acknowledged journal record's own draft id and exact words: the
  // record carries the marker; there is no second store. An ordinary Send of exactly those words on that same draft
  // finds it here and asks; another draft, changed words or a later new message never do.
  function deliveredUnclearedSend(id,words) {
    if (!drafts || !id || typeof words !== 'string' || !words.trim()) return null;
    const op=[...state.journals.values()].find(op=>op.uncleared && op.state === 'settled' && op.receipt?.acknowledged === true &&
      op.witness?.draftId === id && op.original === words);
    if (op) return {manager:op.target.title,at:op.createdAt,reason:op.uncleared.reason};
    const rec=ocApi && ocEntries('send').find(rec=>rec.uncleared && !rec.notSent && !rec.releasedAt &&
      ocApi.acknowledged(rec) && rec.draftId === id && rec.intent?.original === words);
    return rec ? {manager:rec.intent?.target?.title || 'its Manager',at:rec.createdAt,reason:rec.uncleared.reason} : null;
  }
  // The one plain question before re-sending delivered-but-uncleared words. True: the Send may go on (an explicit
  // Yes); false: it must stop (No, or dismissed). Nothing is remembered between taps.
  async function resendAsked(id,original) {
    const delivered=deliveredUnclearedSend(id,original);
    if (!delivered) return true;
    const choice=await askResend({draftId:id,words:original,
      message:'These exact words were already delivered to '+delivered.manager+' ('+new Date(delivered.at).toLocaleTimeString()+
        '); this phone could not clear them: '+delivered.reason+'. Send them again as a new message?'});
    if (choice === 'yes') return true;
    notice(draftWho(id)+'Not sent again: this message was already delivered to '+delivered.manager+'.',false,'status',true);
    return false;
  }
  // The cleanup retry (Leg 9): the next successful draft save (changedDraft) or the next reload (phoneStart), by the
  // Send's own exact-match rule. Words that changed, or belong to another draft or tab, are never touched — the
  // marker's protection ends with them. A success clears the draft as after any delivered Send and drops the marker,
  // so the record becomes ordinary finished history again.
  function retryUnclearedSends() {
    if (!drafts) return;
    for (const op of [...state.journals.values()]) {
      if (!op.uncleared || op.state !== 'settled' || op.receipt?.acknowledged !== true || !op.witness?.draftId) continue;
      const id=op.witness.draftId;
      if (drafts.get(id) && draftText(id) === op.original && !clearSent(id,op.witness.draftRev,op.original,op.witness.draftWitness)) continue;
      delete op.uncleared; try { saveJournal(op); } catch (_) { /* retried at the next save or reload */ }
      composerProblem(null,id,'delivery');
    }
    if (!ocApi) return;
    for (const rec of ocEntries('send')) {
      if (!rec.uncleared || rec.notSent || rec.releasedAt || !ocApi.acknowledged(rec) || !rec.draftId) continue;
      const id=rec.draftId;
      if (drafts.get(id) && draftText(id) === rec.intent?.original && !clearSent(id,rec.draftRev,rec.intent.original,rec.draftWitness)) continue;
      try { ocApi.save({...rec,uncleared:undefined}); } catch (_) { /* retried at the next save or reload */ }
      composerProblem(null,id,'delivery');
    }
  }
  // @beacon[
  //   id=opc-pane@phoneShowActiveDraft,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one owner of the box showing the active draft (after a switch, ＋, a delete, Restore, a sent draft, an Undo Refine or another tab's change). A live 🎙 recording follows the box from here (dictation.js follow), first, before any painting, so no painter's failure can keep the next words out of the box's draft (the recorder also re-reads the box at every chunk boundary, toBox): what was said before lands in the draft it was said into, the rest in the box's draft; a pill whose finish will still send stays frozen and the recording stays where it is, saying so.,
  // ]
  function showActiveDraft() {
    if (!drafts) return;
    const d=drafts.active(), box=$('draft'), moved=shownDraft !== d.id || box.value !== d.text;
    if (moved) {
      box.value=d.text; box.classList.remove('m-refined'); box.setSelectionRange(d.text.length,d.text.length); box.scrollTop=box.scrollHeight;
      shownDraft=d.id; state.draftRevision++;
      try { saveDraft(); } catch (e) { notice('Draft is visible but not saved: '+e.message,true); }
    }
    if (dictation?.target?.() != null) dictation.note?.('box shows',{to:d.id,moved});  // the recorder's trace (server-kept)
    const following=dictation?.follow?.();
    if (following) void following.then(result=>{
      if (result !== 'busy' || !drafts) return;
      const at=dictation.target();
      notice('🎙 Still recording into the '+drafts.nameOf(at)+' draft: the one in the box is finishing its Send. Tap the '+drafts.nameOf(at)+' pill to see the words.',false);
    });
    if (moved) fitDraft();
    syncRefine();
  }
  // The box wears the active draft's colour, flashing while that draft refines; Last original is that draft's.
  function paintDraftBox() {
    if (!drafts) return;
    const box=$('draft'), d=drafts.active(); if (!d) return;
    box.style.setProperty('--dr-box',drafts.colorOf(d.id)); box.dataset.draftColor=drafts.nameOf(d.id);
    box.dataset.draftRefining=String(jobs.has(d.id));
    $('original').value=d.alt?.kind === 'original' ? d.alt.text : d.alt ? '' : legacyOriginal;
    composerProblem(null,d.id,'paint');
  }
  // The Refine controls show the active draft's own Refine: Refine… (the row's one Refine button, Leg 11) reads Cancel
  // while any Refine runs on that draft; inside its menu, Refine or After --- reads Cancel where that one runs.
  const REFINE_LABELS={refine:'Refine','refine-break':'After ---'};
  function paintComposerWarning(level=opcRefineResolver.thinkingFor(resolverStorage).thinking) {
    for (const id of Object.keys(REFINE_LABELS)) opcRefineCore.thinkingWarning($(id)?.dataset.busy === 'true' ? '' : level,$(id));
    opcRefineCore.thinkingWarning(state.refineAbort ? '' : level,$('refine-menu'));
    opcRefineCore.thinkingWarning(level,$('ras-refine'),$('ras-break'),$('structure-pass'),$('structure-send'));
  }
  function syncRefine() {
    const job=jobs.get(drafts ? drafts.activeId() : null);
    state.refineAbort=job?.controller || null;
    for (const [id,text] of Object.entries(REFINE_LABELS)) { const b=$(id); b.textContent=job?.button === id ? 'Cancel' : text; b.dataset.busy=String(job?.button === id); }
    const menu=$('refine-menu'); if (menu) { menu.textContent=job ? 'Cancel' : 'Refine…'; menu.dataset.busy=String(!!job); }
    paintComposerWarning(); markBreakButton(); paintDraftBox(); renderOlder();
  }
  // @beacon[
  //   id=opc-pane@phoneSwitchDraft,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A draft chip's tap or ＋ puts that draft (or the empty one) in the box; every Refine and Send keeps running on the draft it started on, so switching never cancels or redirects one. Works in every view and while Chat shows a viewed session (the box always belongs to the selected Manager).,
  // ]
  function switchDraft(id) {
    if (!drafts) return;
    if (id === null) { try { drafts.openEmpty(); } catch (e) { return notice(e.message,true); } }
    else if (!drafts.switchTo(id)) return;
    showActiveDraft();
  }
  // A chip's menu handles swap, copy and restore; the menu and ✕ share the same delete action.
  async function draftAction(kind, id) {
    try {
      if (kind === 'swap') {
        if (jobs.has(id)) return notice('This draft is refining; wait for it or cancel it first. Text kept.',true);
        const d=drafts.swapAlt(id); showActiveDraft();
        notice(d?.alt?.kind === 'refined' ? 'Undo Refine: the text before it is back; the refined text is one tap away in the same menu.' : 'The refined text is in the draft; the text before it stays in the same menu.');
      } else if (kind === 'copy') {
        await navigator.clipboard.writeText(drafts.get(id)?.text || ''); notice('Draft copied.');
      } else if (kind === 'delete') {
        jobs.get(id)?.controller.abort();
        drafts.remove(id, { release: words => handOriginals(words) }); showActiveDraft();
        notice(drafts.deleted() ? 'Draft deleted. Restore deleted draft above the box recovers the last deleted draft with words.' : 'Draft deleted.');
      } else if (kind === 'restore') {
        const back=drafts.restoreDeleted(); showActiveDraft();  // a deleted ↩ reply goes back to Reply (reply.js restore), not into the box
        notice(back?.kind === 'reply' ? 'Deleted reply restored: its ↩ chip is back after ＋.' : 'Deleted draft restored.');
      }
    } catch (e) { notice('Draft not changed: '+e.message,true); }
  }
  // Layout viewport, never the keyboard's visualViewport: an iPad stays an iPad with its keyboard up.
  const compactDraft=window.matchMedia('(max-width: 499px), (max-height: 499px)');
  // @beacon[
  //   id=opc-pane@phoneFitDraft,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Normal phone-sized layout (either layout viewport dimension below 500 CSS px) keeps three scrolling lines regardless of dictation length; larger layouts retain content autosizing to the CSS cap. Maximize owns its own height. Preserve newest-message following and keyboard-shell home without using keyboard-height guesses.,
  // ]
  function fitDraft() {
    const box=$('draft'), scroll=$('conversation'), follow=state.follow;
    if (state.maximized === 'draft') { box.style.height=''; return; }
    if (compactDraft.matches) box.style.height=''; // the CSS media query owns the fixed compact height
    else { box.style.height='auto'; box.style.height=(box.scrollHeight+2)+'px'; }
    if (follow) scroll.scrollTop=scroll.scrollHeight;
    thumbStrip?.fit();  // keep the keyboard shell at home, including an iPad's growing box
  }
  function readOriginalList() {
    const raw = read(KEYS.original);
    if (!raw) return [];
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.every(e => e && typeof e.text === 'string' && typeof e.at === 'string')) return parsed;
    } catch (_) { /* a legacy single string */ }
    return [{ text: raw, action: 'legacy', at: new Date(0).toISOString() }];
  }
  function newestOriginal(raw) {
    if (!raw) return '';
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed[0] && typeof parsed[0].text === 'string') return parsed[0].text;
    } catch (_) { /* legacy single string */ }
    return raw;
  }
  // The existing pane_m_v1:original family, as a bounded list (10 / 2 MiB, newest first, de-duplicated), after a
  // legacy single string is read in. A failed write leaves the previous value. Returns false when the hand-off did not stick.
  function handOriginals(words) {
    try {
      let next = readOriginalList();
      for (const text of words) {
        if (typeof text !== 'string' || !text) continue;
        next = [{ text, action: 'Send', at: new Date().toISOString() }, ...next.filter(e => e.text !== text)].slice(0, 10);
        while (next.length > 1 && JSON.stringify(next).length * 2 > 2 * 1024 * 1024) next.pop();
      }
      const encoded = JSON.stringify(next);
      if (encoded.length * 2 > 2 * 1024 * 1024) return false;
      write(KEYS.original, encoded);
      const kept=read(KEYS.original) === encoded;
      if (kept) legacyOriginal=newestOriginal(encoded);
      return kept;
    } catch (_) { return false; }
  }
  function retainOriginal(text) {
    // With drafts the draft's own stored text is the backup until Refine applies; the version before an applied Refine
    // then stays with the draft (its menu's Undo Refine). Send-ACK hands those words to pane_m_v1:original (handOriginals).
    if (drafts) return '';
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
  function conversationReader() { const api=globalThis.opcConversationReader; if (!api) throw new Error('conversation-reader.js is not loaded'); return api; }
  function envelope(data, t=null, backend='claude') {
    try { conversationReader().normalizePage(data, {backend, ...(t ? {targetRef: t.targetRef, executionId: t.executionId, generation: t.generation} : {})}); }
    catch (e) { throw Object.assign(new Error('Manager response identity/schema mismatch; draft retained'), {outcome: e.outcome}); }
    if (t && data.uuid !== t.uuid) throw Object.assign(new Error('Manager response identity/schema mismatch; draft retained'), {outcome: 'changedBinding'});
    return data;
  }
  async function request(url, body, {signal, budget=12000, backend='claude', onTransport}={}) {
    // This observes HTTP, never cancels host work or permits a repeated Send.
    const controller = new AbortController(), cancel = () => controller.abort();
    signal?.addEventListener('abort',cancel,{once:true});
    if (signal?.aborted) cancel();
    // budget null sets no browser timer: an unjournaled required POST the server waits out a host restart for.
    const timer = budget === null ? null : setTimeout(cancel,budget);
    try {
      const transport = reader ? fetch : globalThis.fetch.bind(globalThis), options = {method:body === undefined ? 'GET' : 'POST',cache:'no-store',signal:controller.signal,
        ...(body === undefined ? {} : {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})};
      // All local preparation is done. Invocation (even if it throws synchronously) is
      // possibly posted, not evidence the host received it. Callee entry alone is not this witness.
      onTransport?.();
      const response = await transport(url,options);
      const data = JSON.parse(await response.text());
      const classified = conversationReader().classifyTransport(response.status, data && typeof data === 'object' ? data : null);
      if (!response.ok || classified.outcome === 'changedBinding' || classified.outcome === 'missing') {
        const e = new Error(data.message || data.error || 'HTTP '+response.status);
        e.status=classified.httpStatus; e.code=classified.serverStatus; e.httpStatus=classified.httpStatus; e.serverStatus=classified.serverStatus; e.outcome=classified.outcome;
        throw e;
      }
      envelope(data,null,backend);
      return data;
    } finally { clearTimeout(timer); signal?.removeEventListener('abort',cancel); }
  }
  // Where a conversation's pages and tool bodies are read, and whose pages they must be: the selected
  // Manager (exact execution and generation, unchanged), a viewed Claude session (its host execution,
  // else the transcript handle it was opened with), a viewed OpenCode session (its ses_ id) or a 📦 History
  // conversation (its archived key; read-only by nature, its tools a one-line preview with no body to read).
  const claudeEvents=(chat,q)=>'/api/claude/events?'+new URLSearchParams({sessionRef:chat.sessionRef,scopeRef:chat.scopeRef,...q});
  const claudeTool=(chat,callRef,fileEpoch)=>'/api/claude/tool-record?'+new URLSearchParams({callRef,fileEpoch});
  const READERS={
    manager:{backend:'claude',events:claudeEvents,tool:claudeTool,
      same:(chat,data)=>data.source === 'host' && data.role === 'Manager' && data.executionId === chat.executionId && data.generation === chat.generation},
    claude:{backend:'claude',events:claudeEvents,tool:claudeTool,
      same:(chat,data)=>chat.executionId ? data.source === 'host' && data.executionId === chat.executionId : !data.executionId && data.sessionRef === chat.sessionRef},
    opencode:{backend:'opencode',events:(chat,q)=>'/api/opencode/events?'+new URLSearchParams({id:chat.sessionRef,...q}),
      tool:(chat,callRef,fileEpoch)=>'/api/opencode/tool-record?'+new URLSearchParams({id:chat.sessionRef,callRef,fileEpoch}),
      same:(chat,data)=>data.source === 'opencode' && data.sessionRef === chat.sessionRef},
    history:{backend:'history',events:(chat,q)=>'/api/history/events?'+new URLSearchParams({key:chat.key,...q}),tool:null,
      same:(chat,data)=>data.source === 'history' && data.sessionRef === chat.sessionRef}};
  const HISTORY_KEY=/^(?:claude:cc-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:\/agent-[A-Za-z0-9_-]{1,256})?|opencode:ses_[A-Za-z0-9]{8,64})$/;
  // A chat's resident window, by row position (seq): every position from top to hi that was read is on screen
  // (or invisible: a tool result, a reminder); keep holds the live tail's trim back to that position (phonePage).
  const WINDOW={top:null,hi:null,keep:null,paging:false};
  // The conversation on screen: the viewed session's while one is open, else the Manager's.
  function shown() { return state.viewing ? state.viewing.chat : state.chat; }
  // Catching up, one episode per conversation: silent until it has lasted CATCHING_UP_SHOW_MS, then the quiet line;
  // a good page of the shown conversation ends it (caughtUp). A resync's episode (chat null) passes to the chat
  // that replaces the kept one; another conversation starts its own.
  let catchingUpEpisode=null;
  function catchingUp(chat, since=Date.now()) {
    if (catchingUpEpisode && chat && catchingUpEpisode.chat && catchingUpEpisode.chat !== chat) caughtUp();
    if (!catchingUpEpisode) catchingUpEpisode={chat,since,timer:null};
    else if (chat && !catchingUpEpisode.chat) catchingUpEpisode.chat=chat;
    const episode=catchingUpEpisode, wait=episode.since+CATCHING_UP_SHOW_MS-Date.now();
    if (wait <= 0) { notice(CATCHING_UP,false,'read-status'); return; }
    if (!episode.timer) episode.timer=setTimeout(()=>{ episode.timer=null;
      if (catchingUpEpisode === episode && (!episode.chat || shown() === episode.chat) && $('messages')?.childElementCount) notice(CATCHING_UP,false,'read-status'); },wait);
  }
  function caughtUp() { if (catchingUpEpisode?.timer) clearTimeout(catchingUpEpisode.timer); catchingUpEpisode=null; }
  // The damaged-rows note gets its own quiet span beside the read status (.m-lines-text hides an empty one), made
  // on first use: no markup or CSS of its own, and it can never overwrite what "Catching up" says.
  let damagedNode=null;
  function damagedLine() {
    if (damagedNode) return damagedNode;
    const read=$('read-status'), host=read?.parentNode; if (!host) return null;
    damagedNode=document.createElement('span'); damagedNode.id='m-damaged-status'; damagedNode.setAttribute('role','status');
    host.insertBefore(damagedNode,read.nextSibling);
    return damagedNode;
  }
  // The shown conversation's own read observation: the note stands until a successful page of the same conversation
  // says the rows are readable (or another conversation is shown); a failed read leaves it, and the rows, alone.
  function paintDamaged() {
    const node=damagedLine(); if (!node) return;
    text(node,shown()?.damaged ? DAMAGED_ROWS : '');
  }
  // origin (with drafts): a Send bound to the Manager its job began on (RA&S, Reply's automatic Send), not to the selection.
  // @beacon[
  //   id=opc-pane@frozenIntent,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Freeze one Send draft and its actual destination identity. Bound sends pass their captured Manager rather than the current selection; ordinary and opening sends keep the selected default. Selection revisions remain separate and origin alone keeps the existing selection-independent draft guard. The strict journal validator is unchanged.,
  // ]
  function frozenIntent(id=drafts ? drafts.activeId() : null, origin=false, executionId=state.selected) {
    return {page:state.page,selectionRevision:state.selectionRevision,draftRevision:state.draftRevision,executionId,
      ...(drafts ? {draftId:id,draftRev:draftRev(id),draftWitness:drafts.witnessOf?.(id) || null} : {}),...(origin && drafts ? {origin:true} : {})};
  }
  // The witness names its draft: that draft unchanged (its own revision and text), wherever the box is now. An origin-bound
  // witness asks nothing about the selection: its page and its own draft only.
  function unchanged(witness, text) {
    if (witness.origin) return witness.page === state.page && draftSame(witness.draftId,witness.draftRev,text);
    if (witness.page !== state.page || witness.selectionRevision !== state.selectionRevision || witness.executionId !== state.selected) return false;
    if (drafts && witness.draftId) return draftSame(witness.draftId,witness.draftRev,text);
    return witness.draftRevision === state.draftRevision && $('draft').value === text;
  }
  function guard(witness,text,replyCurrent=null) {
    if (!unchanged(witness,text) || replyCurrent && !replyCurrent()) throw new Error('Manager or text changed; message not sent, draft kept');
  }
  const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));
  // @beacon[
  //   id=opc-pane@phoneStateThroughGap,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The read-only preflight of a required Send or control: waits only while conversation-reader classifyGap says the host cannot answer, with no elapsed cutoff, and check throws the moment the text or Manager moves. The wait stays here; no POST ever comes through here.,
  // ]
  async function stateThroughGap(t, check) {
    for (;;) {
      check();
      try { return envelope(await request('/api/claude/state?'+query(t)),t); }
      catch (e) { if (!conversationReader().classifyGap(e).wait) throw e; }
      notice('Waiting for the Claude host · nothing sent yet · choosing another Manager cancels this');
      await delay(2000);
    }
  }
  // The desktop's PaneActivity lease (app.js paneActivity), on the phone: a sendBeacon lease so `start.sh restart`
  // waits for work the server cannot see between journal and receipt (and a Refine's provider call). Fire-and-forget;
  // it never delays or fails the work, and the tab closing drops the lease.
  function paneActivity(kind, work) {
    return async function(...args) {
      // A lease belongs to the real pane page on its HTTP(S) origin; an about:/srcdoc document (the offline fixtures, or
      // any non-origin embed) cannot hold a start.sh restart and skips the beacon without changing the work.
      if (!/^https?:$/.test(globalThis.location?.protocol || '')) return work.apply(this,args);
      const beacon=globalThis.navigator?.sendBeacon?.bind(globalThis.navigator);
      if (typeof beacon !== 'function' || typeof Blob !== 'function') return work.apply(this,args);
      const id=globalThis.crypto?.randomUUID?.() || 'activity-'+Date.now()+'-'+Math.random().toString(36).slice(2);
      const post=active=>{ try { beacon('/api/pane-activity',new Blob([JSON.stringify({schemaVersion:1,id,kind,active})],{type:'text/plain'})); } catch (_) {} };
      post(true);
      // The server's lease lasts 180 s (a Refine's two-minute deadline plus its +30 s), so no renewal timer is needed
      // for the phone's operations; the finally lands the release even when the work throws.
      try { return await work.apply(this,args); }
      finally { post(false); }
    };
  }

  // One line of chips in managerOrder (by Manager-Session number, each primary before its sub-sessions), cut to the
  // last week (stripRows): a context gauge for open/closed, the full name on hover. Claude and OpenCode Managers
  // share the strip; the selection key is the row's own native identity (executionId, or an OpenCode ses_ id).
  // @beacon[
  //   id=opc-pane@phoneRenderList,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Draws the /m chip strip in managerOrder from stripRows (one-week cutoff, open/newest/selected kept), reusing chips by native id; gauges and halt flags stay local. Shares the selected Manager and existing full Manager summaries with Programs so its whole family stays at the top, without targeting or draft changes.,
  // ]
  function renderList() {
    const container=$('managers'), old=new Map([...container.children].filter(n=>n.dataset.executionId).map(n=>[n.dataset.executionId,n]));
    for (const row of stripRows()) {
      const key=mid(row); if (!key) continue;
      let button=old.get(key);
      if (!button) {
        button=element('button',undefined,'m-manager'); button.type='button'; button.dataset.executionId=key;
        const index=element('span',undefined,'m-index'); index.setAttribute('aria-hidden','true');
        button.append(element('span',undefined,'m-dot'),index,element('span',undefined,'m-halt-flag'),element('span',undefined,'m-name'));
        // A tap selects; a press and hold opens the model/thinking sheet and swallows that tap.
        button.addEventListener('click',()=>{ if (button.holdFired) { button.holdFired=false; return; } selectManager(button.dataset.executionId); });
        phoneHoldManager(button);
      }
      button.dataset.backend=backendOf(row);
      markManager(button,row);
      // While a session is viewed, the Manager underneath is held (outlined), not pressed.
      button.setAttribute('aria-pressed',String(key === state.selected && !state.viewing));
      button.dataset.held=String(key === state.selected && !!state.viewing);
      container.append(button); old.delete(key);
    }
    for (const button of old.values()) button.remove();
    renderViewerChip(container);
    renderTarget();
    if (state.tune) renderTune();
    syncProgramManager();
  }
  // @beacon[
  //   id=opc-pane@phoneRenderTarget,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The target chip at the right end of the draft chips: the selected Manager as the strip shows it (gauge, bold Manager-Session index, elided name; markManager), shown outside Chat and in Chat while another session is viewed, because the one composer always talks to the selected Manager (state.target). Its tap (phoneStart) goes to Chat, and in Chat brings that Manager's own conversation back (leaveViewer). Display only: no selection, read or draft change.,
  // ]
  function renderTarget() {
    renderOlder();
    const chip=$('target'); if (!chip) return;
    const row=!state.selected ? null : state.managers.find(t=>mid(t) === state.selected) || (mid(state.target) === state.selected ? state.target : null);
    chip.hidden=!row || (state.view === 'chat' && !state.viewing);
    if (chip.hidden) return;
    if (!chip.firstChild) {
      const index=element('span',undefined,'m-index'); index.setAttribute('aria-hidden','true');
      chip.append(element('span',undefined,'m-dot'),index,element('span',undefined,'m-halt-flag'),element('span',undefined,'m-name'));
    }
    markManager(chip,row);
    const name=row.title || mid(row), back=state.view === 'chat';
    chip.title='Send and Refine… go to '+name+' · tap: '+(back ? 'show its conversation' : 'Chat');
    chip.setAttribute('aria-label',chip.title);
  }
  // ---- The banner on an older Manager (older-manager.js), above the one text box in every view.
  // Can the composer's Send reach this Manager: live, reconnecting on Send, still starting, or an OpenCode Manager.
  function takesSend(t) { return backendOf(t) === 'opencode' ? !!mid(t) : writable(t) || reconnectable(t) || (registered(t) && t.lifecycle === 'pending'); }
  // @beacon[
  //   id=opc-pane@phoneOlderView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The older-Manager banner's read-only facts follow the selected Send target rather than Read view. The current Manager is the strip's first in Programs order across both backends; an ended target Send cannot reconnect gets none. Pending Send Refine or selection offers nothing; otherwise only the unsent draft or navigation is offered and delivered-message text is never read.,
  // ]
  function olderView() {
    const lib=globalThis.opcOlderManager, t=state.target, row=state.managers[0];
    if (!lib || !row || !takesSend(t)) return null;
    const verdict=lib.judge(globalThis.opcManagerOrder,managerNames(t),managerNames(row));
    if (!verdict) return null;
    const active=drafts ? drafts.activeId() : null, draft=$('draft').value;
    const busy=!!(state.sending || state.refineAbort || jobs.size || drafts?.live(active)?.mark === 'sending' || pending(t) || ocPending(backendOf(t) === 'opencode' ? t : null));
    return {verdict,row,choice:lib.offer({draft,busy})};
  }
  function renderOlder() {
    globalThis.opcReply?.refreshDestination?.();
    const lib=globalThis.opcOlderManager, node=$('older');
    if (!lib || !node) return;
    const view=state.managerMove ? null : olderView();
    const painted=lib.paint(node,state.managerMove ? lib.words(state.managerMove,null,{compact:true,moving:true}) :
      view && lib.words(view.verdict,takesSend(view.row) ? view.choice : null,{compact:true}));
    if (painted) fitDraft();  // the composer changed height: the keyboard shell's home, and Following's end
  }
  // @beacon[
  //   id=opc-pane@phoneMoveToCurrent,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The older-Manager banner acts on touch lift and selects the current Manager through selectManager as its chip does. Only an unsent draft uses ordinary phoneSend; an empty box navigates without sending or staging anything. It adds no Send route journal or receipt; the existing move lock prevents a second tap and the box keeps focus and its view.,
  // ]
  async function phoneMoveToCurrent() {
    const view=state.managerMove ? null : olderView();
    if (!view?.choice || !takesSend(view.row)) return;
    const {choice,verdict,row}=view;
    const id=drafts ? drafts.activeId() : null;
    state.managerMove=verdict; renderOlder();
    try {
      const selecting=selectManager(mid(row));  // bound before its first await, so this Send has the current Manager
      if (choice.kind !== 'go') await phoneSend(false,id);
      await selecting;
    } catch (e) { notice('Not moved to '+verdict.current+': '+e.message+' · your words are kept',true); }
    finally { state.managerMove=null; renderOlder(); }
  }
  // @beacon[
  //   id=opc-pane@syncProgramManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Shares the phone's selected Manager and picker summaries plus maximize/header and on-screen state with the lazy Programs sidebar on selection/list updates and frame load; visibility lets short flips keep folds and ten-minute returns collapse. No new reads targeting or draft mutation.,
  // ]
  function syncProgramManager() {
    const frame=$('programs-frame');
    if(!state.programManagerWired){frame.addEventListener('load',syncProgramManager);state.programManagerWired=true;}
    const row=state.managers.find(t=>mid(t) === state.selected) || (mid(state.target) === state.selected ? state.target : null);
    try { const sidebar=frame.contentWindow?.opcSidebar;sidebar?.shown?.(state.view==='programs');sidebar?.selectManager?.(row,state.managers);sidebar?.compactHeader?.(state.maximized==='programs'); } catch (_) { /* frame not ready yet; its load retries */ }
  }
  // A chip's context share, from what the page already holds: the selected Claude Manager's own newest measured
  // figure (its chat pages and the Context view), else the list row's lastContext (the host's last completed call);
  // an OpenCode Manager's from its own state read or the Context view. {percent, tokens} or null; never a fetch.
  function chipContext(row) {
    let tokens=null, window=null;
    if (backendOf(row) === 'opencode') {
      const c=(mid(state.target) === mid(row) ? state.target?.context : null) || state.ocContexts?.get(mid(row))?.context;
      if (c && Number.isSafeInteger(c.usedTokens)) { tokens=c.usedTokens; window=c.window; }
    } else {
      const seen=state.contexts.get(row.executionId)?.last, listed=row.lastContext;
      if (seen) { tokens=seen.occupancy_tokens; window=seen.window_tokens; }
      else if (listed && Number.isSafeInteger(listed.tokens)) { tokens=listed.tokens; window=listed.window; }
    }
    if (!Number.isSafeInteger(tokens) || tokens < 0) return null;
    return {tokens,percent:Number.isSafeInteger(window) && window > 0 ? Math.min(100,100*tokens/window) : null};
  }
  // Claude chips use their actual generation's login, never the new-work default's quota. GPT retains its plan reading.
  // The weekly window is 0 below QUOTA_SHADE_FROM % used, rising smoothly to 1 at QUOTA_SHADE_FULL %.
  const QUOTA_SHADE_FROM=65, QUOTA_SHADE_FULL=95;
  // @beacon[
  //   id=opc-pane@phoneQuotaShade,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Display-only weekly quota shading for the actual generation login or ChatGPT model family. Native annual evidence expires on its own clock and must match the viewed label and revision. No per-chip read or change to measured context.,
  // ]
  function quotaShade(row) {
    const model=typeof row?.model === 'string' ? row.model : row?.model ? [row.model.providerID,row.model.id].join('/') : '';
    const family=backendOf(row) === 'opencode' ? (/^openai\//.test(model) ? 'chatgpt' : null) : 'claude';
    const label=row?.account?.label;
    const accounts=family === 'claude' ? window.OCAccounts?.get($('account'))?.state : null;
    const cached=family === 'claude' && label ? accounts?.quotas.get(label) : null;
    const data=family === 'claude' ? (cached?.claude?.account?.label === label && label ? cached :
      label && state.usage?.claude?.account?.label === label ? state.usage : null) : state.usage;
    const reading=family ? data?.[family] : null;
    if (!reading || (!reading.ok && !reading.stale)) return null;
    let now=Date.now()/1000;
    const annual=family === 'claude' && reading.source === window.OCAccounts?.ANNUAL_SOURCE && !!reading.source;
    if (annual) {
      const drift=Math.max(0, (Date.now()-data.receivedAt)/1000);
      now=data.now+drift;
      if (!reading.ok || !window.OCAccounts.annualQuotaMatches(reading,label,accounts?.status) ||
          !window.OCAccounts.annualQuotaCurrent(reading,now,Number.isFinite(data.ageSeconds) ? data.ageSeconds+drift : null)) return null;
    }
    const windows=Array.isArray(reading.windows) ? reading.windows : [];
    const level=w => {
      if (!w || typeof w.percent !== 'number' || !Number.isFinite(w.percent)) return null;
      const resets=typeof w.resets_at === 'number' ? w.resets_at : typeof w.resets_at === 'string' ? Date.parse(w.resets_at)/1000 : NaN;
      if (annual && (!Number.isFinite(resets) || resets <= now)) return null;
      if (Number.isFinite(resets) && resets <= now) return 0; // reset since the reading: nothing to show
      return Math.max(0,Math.min(1,(w.percent-QUOTA_SHADE_FROM)/(QUOTA_SHADE_FULL-QUOTA_SHADE_FROM)));
    };
    const weekly=level(windows.find(w=>w?.kind === 'weekly_all') || windows.find(w=>/^weekly$/i.test(String(w?.label || ''))));
    return weekly === null ? null : {family,weekly};
  }
  // @beacon[
  //   id=opc-pane@phoneMarkManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Manager chip context gauge index weekly quota shading name and halt with its actual generation login on hover; never infer login from the new-work default. Existing live/closed context and quota shading remain display only.,
  // ]
  function markManager(button,row) {
    const opencode=backendOf(row) === 'opencode';
    const life=opencode ? 'opencode' : row.lifecycle || row.status || 'observing', name=row.title || mid(row);
    const halt=opencode ? '' : haltLine(row.executionId === state.target?.executionId ? state.target : row,true);
    const open=!opencode && openManager(row), context=chipContext(row), percent=context?.percent ?? null;
    const words=(open ? 'live' : 'closed')+(percent === null ? (context ? ' · '+tokenCount(context.tokens)+' context' : '') :
      (open ? ' · ' : ' · last ')+Math.round(percent)+'%'+(open ? ' context' : ''));
    const gauge=button.firstChild;
    gauge.dataset.life=life; gauge.dataset.open=String(open); gauge.dataset.known=String(percent !== null);
    if (percent === null) gauge.style.removeProperty('--gauge-fill'); else gauge.style.setProperty('--gauge-fill',percent.toFixed(1));
    gauge.title=words; gauge.setAttribute('role','img'); gauge.setAttribute('aria-label',words);
    const shade=quotaShade(row);
    if (shade) button.dataset.quota=shade.family; else delete button.dataset.quota;
    if (shade?.weekly) button.style.setProperty('--quota-week',shade.weekly.toFixed(3)); else button.style.removeProperty('--quota-week');
    // The Manager-Session index, drawn by CSS beside the gauge and never elided (on an iPhone the name's end, where the
    // number is, is what elides); the name itself stays the chip's text and accessible name.
    const index=globalThis.opcManagerOrder?.index?.(...managerNames(row)) || null, flag=button.querySelector('.m-halt-flag');
    if (index) button.dataset.index=index; else delete button.dataset.index;
    button.querySelector('.m-index').dataset.index=index || '';
    text(button.lastChild,name); text(flag,halt ? '⛔' : ''); flag.hidden=!halt; button.dataset.halted=String(!!halt);
    button.title=(halt ? halt+'\n' : '')+name+' · '+words+' · '+(opencode ? 'OpenCode Manager' : life === 'sleeping' ? 'sleeping · reconnects on Send' : life)+' · press and hold: model and thinking';
    if(!opencode && row.account?.label)button.title+=' · actual login '+row.account.label+(row.account.identity?.email?' ('+row.account.identity.email+')':'');
  }
  // The viewed session's own chip, first in the strip: its role, its name and ✕ (back to the Manager).
  function renderViewerChip(container) {
    const v=state.viewing; let chip=container.querySelector('.m-viewer');
    if (!v) { chip?.remove(); return; }
    if (!chip) {
      chip=element('span',undefined,'m-manager m-viewer'); chip.setAttribute('aria-pressed','true');
      const close=element('button','✕','m-viewer-close'); close.type='button';
      close.title='Close this read-only view: back to your Manager'; close.setAttribute('aria-label',close.title);
      close.addEventListener('click',()=>void leaveViewer());
      chip.append(element('span',undefined,'m-viewer-role'),element('span',undefined,'m-name'),close);
    }
    text(chip.children[0],v.label); text(chip.children[1],v.title); chip.title=v.label+' · '+v.title+' · read-only';
    if (container.firstChild !== chip) container.prepend(chip);
  }
  function renderViewerState() {
    const v=state.viewing;
    const working=viewerActivity().busy;
    $('title').textContent=v.title; $('state').dataset.busy=String(working === true);
    // The chip is narrow on a phone; the state line carries the whole name.
    $('state').textContent='Read-only · '+v.label+': '+v.title+(v.backend === 'history' ? ' · 📦 archived' : working === true ? ' · Working' : working === false ? ' · idle' : ' · activity unknown');
    renderHalt(haltLine(v,v.label === 'Manager'));
  }
  // A session halted for a usage-limit lockout: the one line quota-halt.js words from its live state (this generation's
  // quota_halt), else ''. A Manager's says Send reconnects it; any other role's, its Conductor.
  function haltLine(row,manager) {
    const words=globalThis.opcQuotaHalt, halt=words?.active(row?.liveState,Number.isSafeInteger(row?.generation) ? row.generation : null);
    return halt ? words.line(halt,{manager}) : '';
  }
  // @beacon[
  //   id=opc-pane@phoneHaltBanner,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone Chat's ⛔ usage-limit halt banner under the state line, for the selected Manager or the viewed session: shown while its own generation carries quota_halt, hidden once the next accepted input clears it.,
  // ]
  function renderHalt(line) {
    const node=$('halt'); if (!node) return;
    if (node.textContent !== line) node.textContent=line;
    node.hidden=!line;
  }
  function renderState(data) {
    renderInterrupt(); renderTarget();
    // A viewed session owns Chat's title and state line; the composer still talks to the selected Manager (the target chip).
    if (state.viewing) { renderViewerState(); $('recheck').disabled=state.checking || !writable(state.target); renderJournals(); return; }
    const t=state.target, opencode=backendOf(t) === 'opencode';
    $('title').textContent=t?.title || (state.selected ? 'Manager unavailable' : 'Choose a Manager');
    const live=data?.liveState || t?.liveState;
    const working=opencode ? openCodeLive().busy === true : !!t && t.lifecycle !== 'sleeping' && busy(live);
    $('state').dataset.busy=String(working);
    $('state').textContent=!t ? (state.selected ? '' : 'Tap a Manager to read it') : opencode ?
      'OpenCode Manager · '+(working ? 'Working' : openCodeLive().busy === false ? 'idle' : 'activity unknown')+
        (t.model ? ' · '+ocName(t.model) : '') :
      (t.lifecycle === 'sleeping' ? 'Sleeping · Send reconnects this Manager' : working ? 'Working' :
        t.lifecycle === 'live' ? (live ? 'Live · idle' : 'Live') : t.lifecycle === 'pending' ? 'Getting ready · Send waits for it' : t.lifecycle || 'Observing')+
      (live?.settings_unverified && !live?.settings_mismatch ? ' · settings unverified (Send still goes through)' : '')+
      (live?.settings_mismatch ? ' · '+(live.settings_gate?.disclosure || live.settings_disclosure || 'settings differ; Re-check settings reads the applied values') : '');
    renderHalt(opencode ? '' : t ? haltLine({...t,liveState:live},true) : '');
    const chip=t && $('managers').querySelector('[data-execution-id="'+mid(t)+'"]');
    const listed=chip && state.managers.find(row=>mid(row) === mid(t)); if (listed) markManager(chip,listed);
    $('recheck').disabled=state.checking || !writable(t);
    renderJournals();
  }
  // @beacon[
  //   id=opc-pane@phoneBindManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Binds the selected Claude Manager and, when its targetRef/generation/sessionRef changed (or forced), a fresh chat for it. A resync, or the same Manager's own new generation or handles unforced (a sleeping Manager reconnected by a Send), keeps the messages on screen and swaps them only at the fresh chat's first page, keeping Dan's reading place (phoneReadChat); a deliberate rebind (a chip, ⤒ First, ↓ Latest, back from a viewed session) starts at the newest.,
  // ]
  function bindManager(row, force=false) {
    const old=state.target, prior=state.chat;
    state.target={...row,backend:'claude',scope:'main'};
    if (force || !old || backendOf(old) !== 'claude' || ['targetRef','generation','sessionRef'].some(k=>old[k] !== row[k])) {
      state.chat={revision:(state.chat?.revision || 0)+1,rows:new Map(),reader:READERS.manager,sessionRef:row.sessionRef,
        scopeRef:mainScope(row),
        executionId:row.executionId,generation:row.generation,fileEpoch:null,delta:null,next:null,lo:null,earlierEnd:null,seek:true,busy:false,loaded:false,start:false,...WINDOW};
      // A viewed session owns the panel: the Manager's fresh chat waits underneath, read when it comes back.
      // A resync, or this same Manager's new generation unforced, keeps the messages on screen until the fresh chat's
      // first page arrives (phoneReadChat swaps, keeping Dan's reading place).
      const same=!force && !!old && !!prior && backendOf(old) === 'claude' && old.executionId === row.executionId && $('messages').childElementCount > 0;
      if (!state.viewing) { if (state.keepRows || same) keepShown(state.keepRows ? state.keptChat : prior); else clearConversation(); }
    }
    renderState();
  }
  // An OpenCode Manager's conversation is the same READERS.opencode conversation the viewer already renders; a
  // validated state read supplies its witness, and until then the chat is readable but Send refuses without one.
  function bindOpenCode(row, force=false, deliberate=false) {
    const old=state.target, sessionId=mid(row); if (!sessionId) return;
    const changed=!old || backendOf(old) !== 'opencode' || old.sessionId !== sessionId;
    if (changed) state.ocNextState=0;
    const saved=savedOpenCodeTarget(sessionId);
    state.target={...row,backend:'opencode',sessionId,scope:'main',witness:deliberate ? null : row.witness || saved?.witness || null,
      capabilities:{send:true,control:true,context:true,...(row.capabilities || {})}};
    if (force || changed || !state.chat || state.chat.reader !== READERS.opencode) {
      state.chat={revision:(state.chat?.revision || 0)+1,rows:new Map(),reader:READERS.opencode,viewer:false,label:'Manager',you:'You',
        sessionRef:sessionId,scopeRef:'main',executionId:null,generation:null,fileEpoch:null,delta:null,next:null,lo:null,earlierEnd:null,seek:true,busy:false,loaded:false,start:false,...WINDOW};
      if (!state.viewing) { if (state.keepRows) keepShown(state.keptChat); else clearConversation(); }
    }
    renderState();
  }
  function mainScope(row) { return (row.scopes?.find(s=>s.label === 'main') || row.scopes?.[0])?.scopeRef; }
  // The fresh chat swaps the rows on screen only at its first page; `prior` is the chat that painted them (a swap still
  // pending hands on its own), so the swap can find the row Dan reads among them.
  function keepShown(prior) { state.chat.swap=true; state.chat.prior=prior?.swap ? prior.prior : prior || null; }
  function clearConversation() {
    if (shown()) thinkingMemory(shown()); // same-conversation paging/resync keeps choices; another conversation starts fresh
    stripLog?.record('conversation-clear');
    state.follow=true; $('latest').hidden=true; $('first').setAttribute('aria-pressed','false'); $('messages').replaceChildren(); sweepDiffs(); notice('Loading recent messages…',false,'read-status'); paintDamaged();
  }
  function phoneIdentity(s) {
    let projection,sessionKey;
    if (s.backend === 'history') { projection='history'; sessionKey=s.key; }
    else if (backendOf(s) === 'opencode') { projection='opencode'; sessionKey='opencode:'+(s.sessionRef || s.id || mid(s)); }
    else {
      projection=s.source === 'host' || s.executionId ? 'host' : 'native';
      const id=mid(s),uuid=s.uuid || (typeof id === 'string' && id.startsWith('cc-') ? id.slice(3) : null);
      const parent=s.agentId ? s.parentUuid : uuid;
      sessionKey=parent ? 'claude:cc-'+parent+(s.agentId ? '/agent-'+s.agentId : '') : null;
    }
    return {projection,sessionKey,scope:'main',leaf:null};
  }
  // @beacon[
  //   id=opc-pane@phoneChoose,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The selection owner's synchronous target handoff: retain native launch handback and draft writes, publish its revision and cross-tab marker, then deliberately bind the chosen Manager before any chat or state read.,
  // ]
  function phoneChoose({target,selectionRevision}) {
    const row=target.session,executionId=mid(row);
    if (state.launch && state.launch.runtime !== 'opencode' && executionId !== 'cc-'+state.launch.uuid) {
      if (state.launch.opening) openingNotSent('cc-'+state.launch.uuid,state.launch.opening,'you chose another Manager first');
      delete state.launch.opening; // a readiness watcher must not hand the same text back again
      forgetNativeLaunch(state.launch); state.launch=null; renderNewManager();
    }
    state.viewing=null;
    state.selected=executionId; state.selectionRevision=selectionRevision;
    state.selectionEpoch=(state.selectionEpoch || 0)+1;
    state.selectionMarker=crypto.randomUUID();
    try { write(KEYS.target,executionId); write(KEYS.selectionEpoch,String(state.selectionEpoch)); write(KEYS.selectionMarker,state.selectionMarker); saveDraft(); } catch (e) { notice('Selection/draft only on this page: '+e.message,true); }
    if (backendOf(row) === 'opencode') { state.ocNextState=0; bindOpenCode(row,true,true); }
    else bindManager(row,true);
    renderList();
    $('managers').querySelector('[aria-pressed="true"]')?.scrollIntoView?.({block:'nearest',inline:'nearest'});
  }
  // @beacon[
  //   id=opc-pane@phoneSelectManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A chip choice goes through the shared selection owner: its synchronous handoff binds identity and one revision before deferred chat and state reads. The selected-Manager return is itself a press — it begins an intent before it leaves only the viewer, so a held Show is superseded; deliberate chip rebinds remain at the newest.,
  // ]
  async function selectManager(executionId) {
    const row=state.managers.find(t=>mid(t) === executionId); if (!row) return;
    // A Manager chip always leaves a viewed session; the Manager underneath comes back as it was left.
    if (state.viewing && executionId === state.selected) { selection.begin('view'); return leaveViewer(); }
    const identity=phoneIdentity(row),viewId=globalThis.opcConversationSelection.viewIdOf(identity);
    return selection.chooseManager({...identity,viewId,session:row,facts:row,kind:'manager'});
  }
  // @beacon[
  //   id=opc-pane@phoneLoadManagers,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Cold-loads and completes the host Manager inventory cursor chain, then merges the genuine OpenCode Manager rows (kind manager / manager true, never a title) from GET /api/opencode/programs?role=Manager, the list's Manager rows alone (a server without it answers 400 and is read whole), so both runtimes share one chip strip in managerOrder (Manager-Session number highest first, each primary before its sub-sessions; liveness never reorders). A saved/selected Manager is rebound by its own id whatever the window shows: an OpenCode ses_ id is revalidated through GET /api/opencode/manager even when absent from the list. A good Claude read's Manager names are kept on the phone for ↳ (rememberClaudeNames). Refresh never wakes or selects a successor; a ＋ New Manager launch is adopted the moment its own id exists, and choosing another Manager meanwhile wins.,
  // ]
  async function phoneLoadManagers() {
    if (state.listBusy) return;
    state.listBusy=true;
    try {
      const rows=new Map(); let cursor=null, claudeError=null;
      try {
        do {
          const data=await request('/api/claude/sessions?'+new URLSearchParams({role:'Manager',...(cursor ? {cursor} : {})}));
          if (!Array.isArray(data.sessions)) throw new Error('Manager inventory missing');
          for (const row of data.sessions) if (registered(row)) rows.set(row.executionId,{...row,backend:'claude'});
          renderList(); notice(data.status === 'discovering' ? 'Discovering Managers…' : '',false,'list-status');
          cursor=data.hasMore ? data.nextCursor : null;
          if (data.hasMore && !cursor) throw new Error('Manager inventory continuation missing');
        } while (cursor);
      } catch (e) { claudeError=e; }
      state.claudeListError=claudeError ? claudeError.message : null;
      if (!claudeError) rememberClaudeNames([...rows.values()]);
      // A Claude inventory failure must never hide first-class OpenCode Managers or drop the native cached/partial
      // rows: keep the last native list and continue with the independent OpenCode read.
      if (claudeError) for (const t of state.managers) if (backendOf(t) === 'claude' && !rows.has(mid(t))) rows.set(mid(t),t);
      // Genuine OpenCode Managers: the same read-only programs inventory Programs shows, filtered by the server's
      // actual manager/manager-gpt authority (an unavailable read never removes the Claude Managers already listed).
      // Only its Manager rows (role=Manager, a few KB, not the whole multi-megabyte list) on this every-few-seconds
      // read; a pane server from before that query answers 400 and is read whole until its restart.
      let ocError=null;
      if (ocApi) {
        try {
          let data;
          try { data=await ocApi.request('programs?role=Manager'); }
          catch (e) { if (e.status !== 400) throw e; data=await ocApi.request('programs'); }
          if (data.status === 'complete' && Array.isArray(data.sessions)) {
            for (const row of data.sessions) if (ocKnown(row)) rows.set(row.id,{...row,backend:'opencode',sessionId:row.id});
          } else if (data.status === 'unavailable') ocError=data.error || 'OpenCode inventory unavailable';
        } catch (e) { ocError=e.message; }
      }
      state.managers=[...rows.values()].sort(managerOrder);
      renderList();
      if (state.selected) {
        const row=rows.get(state.selected);
        if (row) {
          if (backendOf(row) === 'opencode') {
            if (backendOf(state.target) === 'opencode' && mid(state.target) === mid(row))
              state.target={...state.target,title:row.title || state.target.title};
            else bindOpenCode(row);
          } else bindManager(row);
        } else if (OC_SID.test(state.selected) && ocApi) {
          // A saved OpenCode Manager must stay revalidatable by its full ses_ id, whatever the list window shows.
          const adopted=await revalidateOpenCodeManager(state.selected);
          if (adopted && backendOf(state.target) === 'opencode' && state.target.sessionId === adopted.id &&
              state.target.witness && adopted.witness !== state.target.witness) {
            if (!state.viewing) notice('Selected OpenCode Manager creation/directory witness changed; keeping the validated target.',true,'read-status');
          } else if (adopted) { rows.set(adopted.id,adopted); state.managers=[...rows.values()].sort(managerOrder); renderList(); bindOpenCode(adopted,true); }
          else if (!state.viewing) notice('Selected OpenCode Manager is unavailable; retrying the same session id.',true,'read-status');
        } else if (!claudeError) {
          // A failed Claude read is not evidence that its selected Manager disappeared; keep the native target/chat.
          state.target=null; state.chat=null; renderState();
          if (!state.viewing) notice('Selected Manager is unavailable; retrying the same execution.',true,'read-status');
        }
      }
      const notes=[];
      if (claudeError) notes.push('Claude Managers unavailable: '+claudeError.message);
      if (ocError) notes.push('OpenCode Managers unavailable: '+ocError);
      if (notes.length) notice(notes.join(' · ')+' · retrying',true,'list-status');
      else if (!state.managers.length) notice('No Managers found.',false,'list-status');
      if (state.launch?.runtime === 'opencode') adoptOcLaunched();
      else if (state.launch?.phase === 'waiting') adoptLaunched(rows);
      state.nextList=Date.now()+((state.launch?.phase === 'waiting' || state.launch?.runtime === 'opencode') ? 1000 : (claudeError || ocError) ? 2000 : 5000);
    } catch (e) {
      notice('Managers unavailable: '+e.message+' · retrying',true,'list-status');
      state.nextList=e.outcome === 'changedBinding' ? 0 : Date.now()+2000;
    } finally { state.listBusy=false; }
  }
  // The exact manager state for one ses_ id, or null when the id is not an owned root Manager: the saved-target leg
  // that does not depend on any list window or on the programs inventory.
  function savedOpenCodeTarget(sid) {
    try { const t=JSON.parse(read(KEYS.ocTarget+sid) || 'null'); return ocApi?.valid(t) && t.sessionId === sid ? t : null; }
    catch (_) { return null; }
  }
  function rememberOpenCodeTarget(target) {
    try { write(KEYS.ocTarget+target.sessionId,JSON.stringify(target)); }
    catch (e) { notice('Manager witness only on this page: '+e.message,true); }
  }
  async function revalidateOpenCodeManager(sid, {deliberate=false}={}) {
    if (!ocApi || !OC_SID.test(sid || '')) return null;
    try {
      const data=await ocApi.request('manager?'+new URLSearchParams({id:sid}));
      if (!ocApi.valid(data.target) || data.target.sessionId !== sid || data.capabilities?.send !== true) return null;
      const saved=savedOpenCodeTarget(sid);
      if (!deliberate && saved && !ocApi.same(saved,data.target)) return null;
      return {...data,id:sid,backend:'opencode',sessionId:sid,kind:'manager',manager:true,role:'Manager',witness:data.target.witness};
    } catch (_) { return null; }
  }
  // @beacon[
  //   id=opc-pane@phoneResync,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The selected Manager's handles went void (stale, stale-epoch, stale-generation, gap, reload-required …): reads the Manager list again and rebinds the same Manager, keeping the messages on screen (and the chat that painted them) until its fresh first page arrives; phoneReadChat's swap then keeps Dan's reading place, or the end while Following. Recorded in ⋯ → Strip diagnostics.,
  // ]
  async function resync(reason) {
    // The messages on screen stay until the same conversation's fresh first page has arrived: a slow or failed
    // read (or the server's replay retry answering stale-epoch) never blanks them.
    const kept=!state.viewing && $('messages')?.childElementCount > 0;
    if (!state.viewing) { if (kept) catchingUp(null); else notice('Reconnecting to the same conversation: '+reason,false,'read-status'); }
    stripLog?.record('resync',undefined,{reason:String(reason).slice(0,160),kept});
    state.keptChat=kept ? state.chat : null; state.chat=null; state.keepRows=kept;
    try {
      await phoneLoadManagers();
      if (state.target && !state.chat) {
        if (backendOf(state.target) === 'opencode') bindOpenCode(state.target,true);
        else bindManager(state.target,true);
      }
    } finally { state.keepRows=false; state.keptChat=null; }
  }
  // The Programs view's open-session message, checked field by field before it addresses anything.
  function viewerSession(d) {
    const s=d?.session, str=(v,max=4096)=>typeof v === 'string' && !!v && v.length <= max, opt=k=>str(s[k]) ? s[k] : null;
    if (d?.type !== 'open-session' || d.schemaVersion !== 1 || !s || typeof s !== 'object') return null;
    const title=str(s.title,400) ? s.title : null, label=str(s.label,40) ? s.label : null;
    // Its program core, when the sender knows it: a display hint for the ★ list's This program (setContext), never identity.
    const program=/^[A-Z0-9]{6}$/.test(s.program || '') ? s.program : null;
    // Recorded role facts only, and only when the sender supplied them. A label or title is not one of them.
    const facts={};
    for (const [name,max] of [['role',40],['displayRole',40],['roleSource',80],['ocRole',40],['kind',40]]) {
      if (str(s[name],max)) facts[name]=s[name];
    }
    if (s.archivedBackend === 'opencode' || s.archivedBackend === 'claude') facts.archivedBackend=s.archivedBackend;
    if (s.backend === 'opencode') return /^ses_[A-Za-z0-9]{8,64}$/.test(s.id || '') ?
      {backend:'opencode',sessionRef:s.id,scopeRef:'main',executionId:null,title:title || s.id,label:label || 'OpenCode',program,...facts} : null;
    // 📦 History: an archived conversation by its key and the handles its row carries; never promoted, never a Send target.
    if (s.backend === 'history') return HISTORY_KEY.test(s.key || '') && str(s.sessionRef) && str(s.scopeRef) ?
      {backend:'history',key:s.key,sessionRef:s.sessionRef,scopeRef:s.scopeRef,executionId:null,title:title || s.key,label:label || 'History',program,...facts} : null;
    if (s.backend !== 'claude' || !str(s.sessionRef) || !str(s.scopeRef)) return null;
    return {backend:'claude',sessionRef:s.sessionRef,scopeRef:s.scopeRef,executionId:opt('executionId'),uuid:opt('uuid'),source:opt('source'),
      parentUuid:opt('parentUuid'),agentId:opt('agentId'),title:title || 'Session '+String(s.uuid || '').slice(0,8),label:label || 'Session',program,...facts};
  }
  // Recorded role facts, never a label, title or Send capability. Unknown is not Manager.
  function recordedManager(s) { return globalThis.opcConversationSelection.roleFactsOf(s).isManager; }
  // @beacon[
  //   id=opc-pane@phoneOpenSession,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A Programs Read or conversation Show adapts its descriptor into the one selection owner: a viewed open presents synchronously and refreshes missing role facts without gating it, and every open it hands over is read-only to the composer (target, drafts and Send stay). A listed Manager that is not the selected one opens as a viewed session through managerView's own descriptor, never a selection; the selected one only leaves an open viewer. An unlisted OpenCode Manager's Read › keeps its read-only view and adds its chip, chosen only by Dan. History always uses its archived key and reader.,
  // ]
  function phoneOpenSession(message, {readOnly=false,intent=null}={}) {
    let s=viewerSession(message); if (!s) return;
    const manager=readOnly ? null : s.backend === 'opencode' ? state.managers.find(t=>backendOf(t) === 'opencode' && mid(t) === s.sessionRef) :
      s.executionId && state.managers.find(t=>backendOf(t) === 'claude' && mid(t) === s.executionId);
    showPhoneView('chat');
    if (manager) {
      if (mid(manager) === state.selected) { if (state.viewing) void leaveViewer(); return; }
      s=viewerSession(managerView(manager)); if (!s) return;
      readOnly=true;
    }
    const identity=phoneIdentity(s),viewId=globalThis.opcConversationSelection.viewIdOf(identity);
    return selection.chooseView({...identity,viewId,session:s,facts:s,promote:!readOnly},{readOnly:true,intent});
  }
  // @beacon[
  //   id=opc-pane@phonePresent,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Presentation adapter for the selection owner: defer Manager reads until its synchronous target handoff binds, present viewed sessions immediately with their existing reader, and apply a refreshed descriptor only to that same viewed object.,
  // ]
  function phonePresent(p) {
    if (p.phase === 'descriptor') {
      if (state.viewing === p.target.session) {
        state.viewing.role=p.descriptor.roleFacts.role;
        state.viewing.roleSource=p.descriptor.roleFacts.provenance;
        if (p.descriptor.program !== null) state.viewing.program=p.descriptor.program;
        renderState();
      }
    } else if (p.phase === 'open') {
      if (p.target.kind === 'manager') return Promise.resolve().then(()=>Promise.all([phoneReadChat(),observeState()]));
      const s=p.target.session;
      state.viewing=s; bindViewer(); renderList(); renderState();
      $('managers').querySelector('.m-viewer')?.scrollIntoView?.({block:'nearest',inline:'nearest'});
      void phoneReadChat();
      if (s.backend === 'opencode' && p.target.promote) void promoteOpenCodeViewer(s);
    }
  }
  // Read › on an OpenCode session the inventory did not list: one GET-only validation decides. A genuine Manager
  // adds its chip to the strip, and the read-only view stays open on that conversation (Dan chooses it by its chip);
  // a worker, Conductor or subagent stays read-only. A changed selection revision or another chip tap cancels.
  async function promoteOpenCodeViewer(s) {
    const revision=state.selectionRevision;
    const row=await revalidateOpenCodeManager(s.sessionRef,{deliberate:true});
    if (!row || state.viewing !== s || state.selectionRevision !== revision) return;
    if (!state.managers.some(t=>mid(t) === row.id)) state.managers=[...state.managers,row].sort(managerOrder);
    renderList();
  }
  // @beacon[
  //   id=opc-pane@phoneOpenInView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A handle tapped anywhere on /m (handle-links.js; the Programs frame calls it through its parent with where the tap came from) opens in the View tab as Node, a fresh root of View's history: origin {from:'programs', active, position} for a session row's socket, else {from:'outside', where:'Chat'}. A View frame not loaded yet starts at /glimpse.html?handle=…&from=…&active=…&where=…, a loaded one gets opcGlimpseView.openHandle, one still loading gets it on load. Chat, the draft and the Manager stay as they are.,
  // ]
  function phoneOpenInView(handle,origin={from:'outside',where:'Chat'}) {
    const frame=$('glimpse-frame'), view=()=>{ try { return frame.contentWindow?.opcGlimpseView || null; } catch (_) { return null; } };
    if (!frame.getAttribute('src')) {
      const query=new URLSearchParams({handle});
      for (const key of ['from','active','where']) if (typeof origin?.[key] === 'string' && origin[key]) query.set(key,origin[key]);
      if (origin?.turn) query.set('turn',JSON.stringify(origin.turn));
      frame.src='/glimpse.html?'+query;
    }
    else if (view()) void view().openHandle(handle,'node',origin);
    else frame.addEventListener('load',()=>void view()?.openHandle(handle,'node',origin),{once:true});
    showPhoneView('glimpse');
  }
  // The Programs frame's list (sessions.js opcSidebar) for View's root widget, its frame loaded in the background if
  // Programs was never opened (the same reads Programs makes); null if it is not up within waitMs.
  async function programsSidebar(waitMs=20000) {
    const frame=$('programs-frame'), started=Date.now();
    if (!frame.getAttribute('src') && !frame.hasAttribute('srcdoc')) frame.src='/m-programs.html';
    for (;;) {
      try { const api=frame.contentWindow?.opcSidebar; if (api) return api; } catch (_) { return null; }
      if (Date.now()-started > waitMs) return null;
      await new Promise(resolve=>setTimeout(resolve,100));
    }
  }
  // View asks where a socket sits (its root widget's cards) …
  async function phoneProgramPosition(handle,active=null) { const api=await programsSidebar(); return api ? api.positionWhenReady(handle,active) : null; }
  // @beacon[
  //   id=opc-pane@phoneRevealSession,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=View's root widget: a line tapped (not its handle) shows that session or program in Programs: the Programs tab comes up and its list opens only the ancestors needed, scrolls the row into view and flashes it (sessions.js reveal); View stays as it was for the way back.,
  // ]
  async function phoneRevealSession(key) {
    showPhoneView('programs');
    const api=await programsSidebar(); if (!api) return false;
    return api.reveal(key);  // the frame is on screen now; a list not drawn yet shows it on the redraw that draws it
  }
  // The conversation turn a handle was tapped in (Chat: the Manager's, or a viewed session's): its session, its row's
  // position and UUID, user / assistant / thinking / tool and, in a tool, input or output. View keeps it on its root.
  function turnAt(node) {
    const chat=shown(), article=node?.closest?.('article.m-row'); if (!chat || !article) return null;
    const row=[...chat.rows.values()].find(r=>r.node === article); if (!row || !Number.isSafeInteger(row.event?.seq)) return null;
    const v=state.viewing, manager=!v && state.managers.find(t=>mid(t) === state.selected);
    const session=v ? {kind:'viewer',title:v.title,label:v.label,descriptor:{backend:v.backend,id:v.backend === 'opencode' ? v.sessionRef : undefined,key:v.key,sessionRef:v.sessionRef,scopeRef:v.scopeRef,
      executionId:v.executionId,uuid:v.uuid,source:v.source,parentUuid:v.parentUuid,agentId:v.agentId,title:v.title,label:v.label}} :
      manager ? {kind:'manager',executionId:backendOf(manager) === 'claude' ? manager.executionId : null,
        opencodeSessionId:backendOf(manager) === 'opencode' ? mid(manager) : null,title:manager.title || mid(manager),label:'Manager'} : null;
    if (!session) return null;
    const tool=node.closest('details.m-tool'), call=tool ? [...row.calls.entries()].find(([,c])=>c.node === tool) : null;
    const thinking=[...row.thinking.values()].some(b=>b.node.contains(node));
    const part=tool ? (node.closest('pre.m-io')?.getAttribute('aria-label') || '').replace(/^Tool /,'') || null : null;
    return {session,seq:row.event.seq,uuid:row.event.uuid || null,role:row.event.kind,kind:call ? 'tool' : thinking ? 'thinking' : row.event.kind,
      call:call ? call[0] : null,tool:call ? call[1].data?.name || null : null,part:part === 'input' || part === 'output' ? part : null,time:row.event.time ?? null};
  }
  // @beacon[
  //   id=opc-pane@phoneShowTurn,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Every View or rounds Show is read-only under one press intent, shared with the starred-item resolver when supplied. Reject an older cross-frame press before changing the view, and check after every page or viewer return before scrolling or flashing. Exact keyed and positional jumps keep their existing reader and tool behavior without selecting a Manager or changing drafts or Send.,
  // ]
  async function phoneShowTurn(turn,intent=null) {
    if (intent) { if (!selection.current(intent)) return false; }
    else {
      if (Number.isFinite(turn?.pressedAt) && turn.pressedAt < selection.snapshot().lastPressAt) return false;
      intent=selection.begin('show');
    }
    if (!turn?.session || !Number.isSafeInteger(turn.seq)) return false;
    if (state.view !== 'chat') showPhoneView('chat'); else if (state.maximized === 'draft') setMaximized(null);
    const s=turn.session, key=typeof turn.key === 'string' ? turn.key : null;
    const keyed=r=>r.event.star?.key === key || (r.event.calls || []).some(c=>c.star?.key === key);
    const find=chat=>[...(chat?.rows.values() || [])].find(r=>key ? keyed(r) : turn.uuid ? r.event.uuid === turn.uuid : r.event.seq === turn.seq);
    if (s.kind === 'manager') {
      const id=s.executionId || s.opencodeSessionId, row=id && state.managers.find(t=>mid(t) === id);
      if (!row) { notice('That Manager is no longer listed.',true,'read-status'); return false; }
      if (state.selected === id) {
        if (state.viewing) { await leaveViewer(); if (!selection.current(intent)) return false; }
      }
      else if (!(state.viewing && (state.viewing.executionId === id || state.viewing.sessionRef === id))) phoneOpenSession(managerView(row),{readOnly:true,intent});
    } else if (!(state.viewing && state.viewing.sessionRef === s.descriptor?.sessionRef)) {
      phoneOpenSession({type:'open-session',schemaVersion:1,session:s.descriptor},{readOnly:true,intent});
      if (!state.viewing) { notice('That conversation cannot be opened from here.',true,'read-status'); return false; }
    }
    let chat=shown();
    if (!find(chat)) {
      if (!rebindShown()) return false;
      chat=shown(); chat.start=true; chat.from=Math.max(0,turn.seq-20); chat.seek=false; state.follow=false;
      await phoneReadChat();
      if (!selection.current(intent)) return false;
      // A byte-bounded page can end before the freshly located row; continue rendering until it is reached.
      while (key && !find(shown()) && shown() === chat && chat.start) {
        const paged=await phonePage(1);
        if (!selection.current(intent)) return false;
        if (!paged) break;
      }
    }
    const row=find(shown());
    if (!row) { notice(key ? 'That starred item is not in this conversation any more; its saved copy stays in the ★ list.' : 'That turn is not in this conversation any more.',true,'read-status'); return false; }
    const call=key ? [...row.calls.values()].find(c=>c.data?.star?.key === key) || null : turn.call ? row.calls.get(turn.call) : null;
    if (call && !call.node.open && (!key || shown()?.reader.tool)) { call.node.open=true; call.node.dispatchEvent(new Event('toggle')); }
    const target=call ? (turn.part ? call.node.querySelector('pre.m-io[aria-label="Tool '+turn.part+'"]') || call.node : call.node) : row.node;
    const box=$('conversation'), r=target.getBoundingClientRect(), part=readingPart(), room=part.bottom-part.top;
    box.scrollTop+=Math.round(r.top-part.top-Math.max(8,(room-Math.min(r.height,room))/2));
    state.follow=false; thumbStrip?.reading(); offerLatest(shown());
    const lit=key && call ? call.node : row.node;  // a starred call flashes its own bar
    lit.classList.remove('m-flash'); void lit.offsetWidth; lit.classList.add('m-flash');
    setTimeout(()=>lit.classList.remove('m-flash'),2600);
    return true;
  }
  // The part of the conversation Dan reads in: what of it the keyboard shell leaves on screen (thumbStrip's part) while
  // that is up, else the scroller's own box. phoneShowTurn centres the row it shows in it; readingPlace reads its middle.
  function readingPart() {
    const box=$('conversation'), c=box.getBoundingClientRect(), on=thumbStrip?.part();
    return on && on.bottom-on.top > 40 ? on : {top:c.top+box.clientTop,bottom:c.top+box.clientTop+box.clientHeight};
  }
  // @beacon[
  //   id=opc-pane@phoneJumpToProse,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Aligns the resident message prose on a double tap or the assistant card on a third tap to the visible top above the keyboard. Uses the normal Following check and holds the new reading line without fetching a page or toggling the message.,
  // ]
  function phoneJumpToProse(target) {
    const box=$('conversation'), from=box.scrollTop;
    box.scrollTop=Math.round(from+target.getBoundingClientRect().top-readingPart().top);
    if (box.scrollTop !== from) {
      state.stripConvAt=box.scrollTop; state.scrollIntent=-INTENT_MS;
      followCheck(); thumbStrip?.reading();
    }
  }
  // Dan's place in the conversation, where the rounds sheet opens (seen-latest.js placeRounds): the row across the middle
  // of what he reads (readingPart, where a round tapped in the sheet lands), else the last row above that line, else the
  // first; {seq, epoch}, or null with no row on screen. Under the maximized text box (the conversation not displayed),
  // the place it had as the box was maximized (setMaximized).
  function readingPlace() {
    const chat=shown(); if (!chat?.rows.size) return null;
    if (!$('conversation').getClientRects().length) return state.maximized && state.readingPlace?.chat === chat ? state.readingPlace.at : null;
    const part=readingPart(), line=(part.top+part.bottom)/2;
    let above=null, below=null;
    for (const row of chat.rows.values()) {
      if (!row.node.isConnected || !Number.isSafeInteger(row.event?.seq)) continue;
      const r=row.node.getBoundingClientRect(); if (!r.height) continue;  // a row not displayed
      if (r.top <= line) { if (!above || row.event.seq > above.event.seq) above=row; }
      else if (!below || row.event.seq < below.event.seq) below=row;
    }
    const row=above || below;
    return row ? {seq:row.event.seq,epoch:chat.fileEpoch ?? null} : null;
  }
  // A listed Manager as Read ›'s open-session message, so the ★ list can show it read-only (never selected).
  function knownProgram(row) {
    const core=row?.program || row?.lineage?.program;
    return /^[A-Z0-9]{6}$/.test(core || '') ? core : null;
  }
  function managerView(row) {
    const program=knownProgram(row);
    const session=backendOf(row) === 'opencode' ? {backend:'opencode',id:mid(row),title:row.title || mid(row),label:'Manager',program,
      kind:typeof row.kind === 'string' ? row.kind : null,role:typeof row.role === 'string' ? row.role : null,ocRole:typeof row.ocRole === 'string' ? row.ocRole : null} :
      {backend:'claude',sessionRef:row.sessionRef,scopeRef:mainScope(row),executionId:row.executionId,uuid:row.uuid,source:row.source || 'host',title:row.title || mid(row),label:'Manager',program,
        role:typeof row.role === 'string' ? row.role : null,displayRole:typeof row.displayRole === 'string' ? row.displayRole : null,roleSource:typeof row.roleSource === 'string' ? row.roleSource : null};
    return {type:'open-session',schemaVersion:1,session};
  }
  // The shown conversation's canonical session key, as the ☆ keys carry it (the desktop's starKey grammar, without
  // 'session:'): the ★ list's This conversation compares it with each entry's session. Never sent or used as identity.
  function conversationKey() {
    const chat=shown(), v=state.viewing; if (!chat) return null;
    if (chat.reader.backend === 'history') return HISTORY_KEY.test(chat.key || '') ? chat.key : null;
    if (chat.reader.backend === 'opencode') return OC_SID.test(chat.sessionRef || '') ? 'opencode:'+chat.sessionRef : null;
    const uuid=v ? (v.agentId ? v.parentUuid : v.uuid) : state.target?.uuid;
    if (!UUID.test(uuid || '') || (v?.agentId && !/^[A-Za-z0-9_-]{1,256}$/.test(v.agentId))) return null;
    return 'claude:cc-'+uuid+(v?.agentId ? '/agent-'+v.agentId : '');
  }
  // @beacon[
  //   id=opc-pane@phoneShowItem,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone ★ list's read-only jump under one press intent: discover copies, check the intent after every await including rejected reads and listed-Manager misses, then resolve the key in the exact destination backend/address before opening through phoneShowTurn, preferring the on-screen copy then a listed Manager, live OpenCode, a live Claude conversation by its exact binding read, then History. A live Claude open carries the binding's recorded role (an unknown role stays non-Manager) and program (else the star's saved one); a live OpenCode open carries the star's saved program and no invented role; a History open carries the resolver's recorded role and known program. A superseded intent tries no further reader and shows no notice. It never selects a Manager or changes the draft. A forget tombstone opens History instead. Saved seq is never transferred between readers; only the stamped item can flash, with no store change.,
  // ]
  async function phoneShowItem(key, entry) {
    const intent=selection.begin('show');
    let where;
    try { where=await opcItemStars.resolve(key); }
    catch (e) {
      if (!selection.current(intent)) return false;
      showPhoneView('chat'); notice('Cannot find that starred item: '+e.message,true,'read-status'); return false;
    }
    if (!selection.current(intent)) return false;
    const title=entry?.label?.title || null, label=entry?.label?.role || null, attempted=new Set();let missing=false,failure=null;
    const show=async(session,reader)=>{
      const address=JSON.stringify(reader);if(attempted.has(address))return false;attempted.add(address);
      let found;
      try { found=await opcItemStars.resolve(key,reader); }
      catch(e) { if (!selection.current(intent)) return false; failure=e.message;return false; }
      if (!selection.current(intent)) return false;
      if (!Number.isSafeInteger(found.seq)) {
        if(found.available && found.complete)missing=true;
        else if(found.available || (found.error && !['missing','stale','stale-epoch','stale-generation'].includes(found.status)))failure=found.error || 'the conversation reader has not supplied its whole history';
        return false;
      }
      return phoneShowTurn({session,seq:found.seq,key,readOnly:true},intent);
    };
    const view=descriptor=>show({kind:'viewer',descriptor},{backend:descriptor.backend,
      address:descriptor.backend === 'history' ? [descriptor.key] : descriptor.backend === 'opencode' ? [descriptor.id || descriptor.sessionRef] : [descriptor.sessionRef,descriptor.scopeRef]});
    const manager=row=>show({kind:'manager',executionId:backendOf(row) === 'claude' ? mid(row) : null,
      opencodeSessionId:backendOf(row) === 'opencode' ? mid(row) : null},{backend:backendOf(row),
      address:backendOf(row) === 'opencode' ? [mid(row)] : [row.sessionRef,mainScope(row)]});
    if (where.session && where.session === conversationKey() && (!where.trimmed || shown()?.reader.backend === 'history')) {
      if(state.viewing) { if(await view(state.viewing))return true; }
      else if(state.target && await manager(state.target))return true;
      if (!selection.current(intent)) return false;
    }
    const savedProgram=/^[A-Z0-9]{6}$/.test(entry?.label?.program || '') ? entry.label.program : null;
    const live=where.live;
    if (live?.backend === 'opencode') {
      const row=state.managers.find(t=>backendOf(t) === 'opencode' && mid(t) === live.id);
      if (row && await manager(row))return true;
      if (!selection.current(intent)) return false;
      if (await view({backend:'opencode',id:live.id,sessionRef:live.id,title:title || live.id,label:label || 'OpenCode',program:savedProgram}))return true;
      if (!selection.current(intent)) return false;
    }
    if (live?.backend === 'claude') {
      const listed=!live.agentId && state.managers.find(t=>backendOf(t) === 'claude' && mid(t) === live.executionId);
      if (listed && await manager(listed))return true;
      if (!selection.current(intent)) return false;
      const r=await selection.resolveExact({projection: live.executionId ? 'host' : 'native',
        sessionKey: 'claude:cc-' + live.uuid + (live.agentId ? '/agent-' + live.agentId : ''), scope: 'main'}, {intent});
      if (!selection.current(intent)) return false;
      if (r && r.outcome === 'ok' && await view({backend:'claude',sessionRef:r.binding.sessionRef,scopeRef:r.binding.scopeRef,
        executionId:r.binding.executionId ?? null,uuid:live.agentId ? null : live.uuid,parentUuid:live.agentId ? live.uuid : null,agentId:live.agentId || null,
        source:live.executionId ? 'host' : 'native',title:title || r.descriptor.title || live.uuid,label:label || 'Session',
        program:r.descriptor.program || savedProgram,role:r.descriptor.roleFacts.role === 'unknown' ? null : r.descriptor.roleFacts.role,
        roleSource:r.descriptor.roleFacts.provenance}))return true;
      if (!selection.current(intent)) return false;
    }
    if (where.history) {
      const h=where.history, saved=/^[A-Z0-9]{6}$/.test(entry?.label?.program || '') ? entry.label.program : null;
      const program=/^[A-Z0-9]{6}$/.test(h.program || '') ? h.program : saved;
      if (await view({backend:'history',key:h.key,sessionRef:h.sessionRef,scopeRef:h.scopeRef,
        title:title || h.title || h.key,label:label || 'History',program,
        role:typeof h.role === 'string' ? h.role : null,displayRole:typeof h.displayRole === 'string' ? h.displayRole : null,
        roleSource:typeof h.roleSource === 'string' ? h.roleSource : null,kind:typeof h.kind === 'string' ? h.kind : null,
        ocRole:typeof h.ocRole === 'string' ? h.ocRole : null,archivedBackend:h.archivedBackend === 'opencode' || h.archivedBackend === 'claude' ? h.archivedBackend : null}))return true;
    }
    if (!selection.current(intent)) return false;
    if(state.view !== 'chat')showPhoneView('chat');
    notice(failure ? 'Cannot find that starred item: '+failure : missing ?
      'That starred item is not in this conversation any more; its saved copy stays in the ★ list.' :
      'That conversation is not available any more; its saved copy stays in the ★ list.',true,'read-status');
    return false;
  }
  function bindViewer() {
    const v=state.viewing;
    v.chat={revision:(v.chat?.revision || 0)+1,rows:new Map(),reader:READERS[v.backend],viewer:true,label:v.label,you:v.agentId ? 'Prompt' : 'You',
      sessionRef:v.sessionRef,scopeRef:v.scopeRef,executionId:v.executionId,key:v.key ?? null,fileEpoch:null,delta:null,next:null,lo:null,earlierEnd:null,seek:true,busy:false,loaded:false,start:false,...WINDOW};
    clearConversation();
  }
  // ✕ on the viewed chip (or the Manager underneath tapped): that Manager comes back as it was left —
  // the same selection, draft and Send state, its conversation read fresh. Nothing is selected anew.
  async function leaveViewer() {
    if (!state.viewing) return;
    state.viewing=null;
    if (state.target) { if (backendOf(state.target) === 'opencode') bindOpenCode(state.target,true); else bindManager(state.target,true); }
    else { clearConversation(); notice('',false,'read-status'); }
    renderList(); renderState();
    await phoneReadChat();
  }
  // @beacon[
  //   id=opc-pane@phoneResyncViewer,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A viewed session whose handles went void (pane restart, rebuilt index): OpenCode rereads the same ses_ tail and 📦 History the same archived key (a re-archived conversation's new epoch); Claude scans the whole session list once (no role filter) for the same host execution, else source + UUID, a subagent under its parent by agent id, then reads it fresh; not listed retries every 10 s, never another session.,
  // ]
  async function phoneResyncViewer(reason='') {
    const v=state.viewing; if (!v || v.finding || Date.now() < (v.retryAt || 0)) return;
    notice('Reconnecting to the same conversation'+(reason ? ': '+reason : '')+' …',false,'read-status');
    if (v.backend === 'opencode' || v.backend === 'history') { bindViewer(); return; }  // same ses_ id / archived key: no list
    v.chat=null; v.finding=true;
    try {
      const row=await findClaudeSession(v);
      if (state.viewing !== v) return;
      if (!row) { v.retryAt=Date.now()+10000; notice(v.title+' is not listed right now; trying again · ✕ returns to your Manager.',true,'read-status'); return; }
      Object.assign(v,{sessionRef:row.sessionRef,scopeRef:mainScope(row),executionId:typeof row.executionId === 'string' ? row.executionId : null,retryAt:0});
      bindViewer();
    } catch (e) {
      if (state.viewing === v) { v.retryAt=Date.now()+5000; notice('Reconnecting failed: '+e.message+' · retrying',true,'read-status'); }
    } finally { v.finding=false; }
  }
  async function findClaudeSession(v) {
    const rows=[]; let cursor=null, pages=0;
    do {
      const data=await request('/api/claude/sessions'+(cursor ? '?'+new URLSearchParams({cursor}) : ''));
      if (!Array.isArray(data.sessions)) throw new Error('session list missing');
      rows.push(...data.sessions); cursor=data.hasMore ? data.nextCursor : null;
    } while (cursor && ++pages < 40);
    const primary=rows.filter(r=>r?.role !== 'subagent' && Array.isArray(r.scopes));
    // anySource (a ★ item's conversation, known by its uuid alone): the host execution first, else its transcript.
    if (!v.agentId) return primary.filter(r=>v.executionId ? r.executionId === v.executionId : r.uuid === v.uuid && (v.anySource || r.source === v.source))
      .sort((a,b)=>Number(b.source === 'host')-Number(a.source === 'host') || (b.generation || 0)-(a.generation || 0))[0] || null;
    const parent=primary.filter(r=>r.uuid === v.parentUuid).sort((a,b)=>Number(b.source === 'host')-Number(a.source === 'host'))[0];
    for (let next=null, i=0; parent && i<64; i++) {
      const data=await request('/api/claude/subagents?'+new URLSearchParams({sessionRef:parent.sessionRef,...(next ? {cursor:next} : {})}));
      const hit=(data.sessions || []).find(r=>r?.agentId === v.agentId && r.parentUuid === v.parentUuid && Array.isArray(r.scopes));
      if (hit) return hit;
      if (!data.hasMore || !data.nextCursor) break;
      next=data.nextCursor;
    }
    return null;
  }
  async function observeState() {
    const t=state.target, revision=state.selectionRevision; if (!t) return;
    if (backendOf(t) === 'opencode') return observeOpenCodeState(t,revision);
    try {
      const data=envelope(await request('/api/claude/state?'+query(t)),t);
      if (revision !== state.selectionRevision || state.target?.targetRef !== t.targetRef) return;
      if (data.source !== 'host' || data.role !== 'Manager') throw new Error('not a host Manager');
      state.target={...t,capabilities:data.capabilities,lifecycle:data.lifecycle,liveState:data.liveState,liveStateAt:Date.now()}; renderState(data);
    } catch (e) {
      if (revision !== state.selectionRevision) return;
      if (RESYNC.has(e.code)) await resync(e.message);
      else if (!state.viewing) notice('Manager state unavailable: '+e.message+' · retrying',true,'state');
    }
  }
  // An OpenCode Manager's exact state: the server revalidates root Manager authority and returns the target witness
  // (creation time + directory). Its measured context and busy fact are kept apart from Claude's liveState; the fast
  // activity read keeps busy fresher between these reads, and a context read is never Send authority.
  async function observeOpenCodeState(t,revision) {
    if (!ocApi) return notice('OpenCode Manager support is not loaded on this page; reload it.',true,'state');
    if (Date.now() < (state.ocNextState || 0)) return;
    try {
      const data=await ocApi.request('manager?'+new URLSearchParams({id:t.sessionId}));
      if (revision !== state.selectionRevision || state.target?.sessionId !== t.sessionId) return;
      if (!ocApi.valid(data.target) || data.target.sessionId !== t.sessionId || data.capabilities?.send !== true)
        throw new Error('OpenCode Manager identity/authority did not validate');
      if (t.witness && data.target.witness !== t.witness)
        throw new Error('OpenCode Manager creation/directory witness changed; keeping the validated target');
      const target={...t,...data,backend:'opencode',sessionId:t.sessionId,target:undefined,witness:data.target.witness,
        busy:typeof data.busy === 'boolean' ? data.busy : null,busyAt:Number.isFinite(data.observedAt) ? data.observedAt*1000 : Date.now(),
        model:data.model || t.model,agent:data.agent || t.agent,capabilities:data.capabilities,context:data.context || null};
      delete target.target;
      state.target=target;
      rememberOpenCodeTarget(data.target);
      const row=state.managers.find(r=>backendOf(r) === 'opencode' && mid(r) === t.sessionId);
      if (row) Object.assign(row,{title:data.title || row.title,model:data.model ?? row.model,agent:data.agent ?? row.agent,busy:data.busy,busyAt:target.busyAt});
      state.ocNextState=Date.now()+10000;
      renderState(data);
    } catch (e) {
      if (revision !== state.selectionRevision) return;
      state.ocNextState=Date.now()+3000;
      if (e.outcome === 'changedBinding') await resync(e.message);
      else notice('OpenCode Manager state unavailable: '+e.message+' · retrying',true,'state');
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
  const CALL_FLAGS={'not-final-fragment':'streaming',streaming:'streaming','pending-or-missing':'pending',error:'error',ambiguous:'ambiguous'};
  const PENDING=new Set(['not-final-fragment','streaming','pending-or-missing']);
  const MAXIMIZE='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const RESTORE='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  // A busy fact older than this is no longer evidence of anything running: the conversation and the
  // Manager's state are each read about once a second while visible, and an absent read is unknown.
  const BUSY_FACT_MS=15000;
  function clockTime(seconds) {
    if (!Number.isFinite(seconds)) return '';
    const date=new Date(seconds*1000), today=new Date(Date.now()).toDateString() === date.toDateString();
    return date.toLocaleString([],today ? {hour:'numeric',minute:'2-digit'} : {month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
  }
  // The clipboard, falling back to a hidden selected textarea and execCommand where the browser refuses it.
  async function writeClipboard(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* the fallback below */ }
    const area=document.createElement('textarea'); area.value=text; area.setAttribute('readonly','');
    area.style.position='fixed'; area.style.top='0'; area.style.opacity='0'; document.body.append(area);
    area.select(); area.setSelectionRange(0,text.length);
    let ok=false; try { ok=document.execCommand('copy'); } catch (_) { /* reported by the caller */ }
    area.remove(); return ok;
  }
  // Copy buttons: selecting text in a small scroller is hard on an iPhone.
  function copyButton(label, source, title) {
    const button=element('button',label,'m-copy'); button.type='button'; button.title=title; button.setAttribute('aria-label',title);
    button.addEventListener('click',async event=>{
      event.preventDefault(); event.stopPropagation();
      const value=source(); if (typeof value !== 'string') return;
      button.textContent=await writeClipboard(value) ? 'Copied' : 'Copy failed';
      clearTimeout(button.timer); button.timer=setTimeout(()=>{button.textContent=label;},1500);
    });
    return button;
  }
  // Below the text box, Refine setup and Last original share one row: a toggle opens its own panel
  // below the row and closes the other; null closes both.
  const EXTRAS={setup:'setup',original:'original-panel'};
  function setExtra(open) {
    for (const [key,panel] of Object.entries(EXTRAS)) {
      $(panel).hidden=key !== open; $(key+'-toggle').setAttribute('aria-expanded',String(key === open));
    }
  }
  // Last original → Copy: the whole original in one tap, instead of iOS's select-and-drag.
  async function copyOriginal() {
    const button=$('original-copy'), text=$('original').value;
    button.textContent=!text ? 'Nothing yet' : await writeClipboard(text) ? '✓ Copied' : 'Copy failed';
    clearTimeout(button.timer); button.timer=setTimeout(()=>{button.textContent='Copy';},1500);
  }
  // The desktop inspector's three reading states per region, as one switch: Readable = Pretty JSON +
  // Readable text, Pretty = Pretty JSON only, Raw = the exact stored text. Page-wide, like the desktop's.
  const TOOL_VIEWS=[['readable','Readable','Readable text: multiline JSON string values as documents, Markdown-looking text rendered (each block has Rendered / Source). Copy is unchanged.'],
    ['pretty','Pretty','Pretty JSON: the exact JSON tokens, indented. Copy is unchanged.'],['raw','Raw','The exact stored text']];
  // The desktop's shared argument preview, re-presented as "key: value" pairs when it is a whole object.
  function previewNodes(data) {
    const json=opcToolPreview.preview(data.previewData,data.name,{descriptor:true});
    try {
      const value=JSON.parse(json);
      if (value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length)
        return Object.entries(value).flatMap(([key,v],i)=>[...(i ? [document.createTextNode('  ·  ')] : []),
          element('span',key+': ','m-k'),document.createTextNode(typeof v === 'string' ? v : JSON.stringify(v))]);
    } catch (_) {}
    return [document.createTextNode(json)];
  }
  function sizeLabel(node, prefix, value) {
    text(node,Number.isSafeInteger(value) ? prefix+' '+opcToolText.size(value) : '');
    opcToolText.emphasizeToolSize(node,Number.isSafeInteger(value) ? value : null);
  }
  // @beacon[
  //   id=opc-pane@phoneToolNode,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One phone tool bar: a details whose summary (name, flag, time and sizes, preview, the call's 📝 and ☆, then the call's note line) opens it onto its top row (status, ☆, ↩ reply to this call: phoneReply, shown while the call has a stamped star, gold while a reply waits, kept out of the closed bar so it stays one line; Wrap, Refresh), the recorded diff and input/output. Both ☆ are the same call's stamped star (item-stars.js button: its tap is preventDefault + stopPropagation, so it never opens or closes the bar); the 📝 just before the summary's ☆ (item-stars.js noteButton: only while the call is starred with no note yet, one tap to the Edit Note window) and the note line (item-stars.js noteLine: a starred or retained call's note, shown while the bar is closed, ✎ to edit) swallow their own taps the same way, so reading, selecting or tapping them never toggles the bar; an archived bar never opens.,
  // ]
  function toolNode(chat, call) {
    const node=element('details',undefined,'m-tool'), summary=element('summary'), line=element('span',undefined,'m-tool-line');
    const name=element('span',undefined,'m-tool-name'), flag=element('span',undefined,'m-tool-flag'), sizes=element('span',undefined,'m-tool-sizes');
    const preview=element('span',undefined,'m-tool-preview'), inSize=element('span',undefined,'m-size'), outSize=element('span',undefined,'m-size');
    // How long it took, then its stored input and output sizes, then ☆ this call (its tap never toggles the bar).
    const took=element('span',undefined,'m-took'); took.hidden=true;
    const stars=globalThis.opcItemStars ? [opcItemStars.button(()=>call.data?.star,'m-star m-tool-star'),opcItemStars.button(()=>call.data?.star,'m-star m-tool-star')] : [];
    // 📝 just before the summary's ☆ while the call is starred with no note yet; the call's note, last in the summary so it
    // shows while the bar is closed.
    const noteHint=()=>({kind:'call',tool:call.data?.name,status:call.data?.status});
    const addNote=stars.length ? globalThis.opcItemStars.noteButton?.(()=>call.data?.star,noteHint,'opc-item-note-add m-note-add m-tool-note-add') || null : null;
    const note=globalThis.opcItemStars?.noteLine?.(()=>call.data?.star,noteHint,'m-tool-note') || null;
    line.append(name,flag); sizes.append(took,inSize,outSize,...(addNote ? [addNote] : []),...stars.slice(0,1)); summary.append(line,sizes,preview,...(note ? [note] : []));
    const body=element('div',undefined,'m-tool-body'), top=element('div',undefined,'m-tool-top'), status=element('span',undefined,'m-tool-status');
    // Its state as one emoji in a fixed-width slot, then the call's time (toolStatus).
    const mark=element('span',undefined,'m-tool-mark'), when=element('span',undefined,'m-tool-when'); mark.setAttribute('role','img'); status.append(mark,when);
    const wrap=element('button','Wrap','m-small m-wrap'); wrap.type='button'; wrap.setAttribute('aria-pressed',String(state.wrap));
    wrap.title='Wrap long lines in every tool view. Off keeps each line whole and scrolls sideways; Copy is unchanged.';
    wrap.addEventListener('click',()=>setToolWrap(!state.wrap));
    const refresh=element('button','Refresh','m-small'); refresh.type='button';
    // ↩ reply to this call (reply.js): in the opened bar's top row beside its ☆, so the closed bar keeps its one line; no star needed, gold
    // while it has a reply waiting (paintCallReply).
    const reply=globalThis.opcReply ? element('button','↩','m-reply m-tool-reply') : null;
    if (reply) { reply.type='button'; reply.hidden=true; reply.title='Reply to this tool call: say what you are answering, and the Manager gets it with a summary of this call';
      reply.setAttribute('aria-label','Reply to this tool call'); reply.addEventListener('click',event=>{ event.preventDefault(); event.stopPropagation(); phoneReply(chat,null,call); }); }
    top.append(status,...stars.slice(1),...(reply ? [reply] : []),wrap,refresh); body.append(top);
    call.stars=stars; call.note=note; call.addNote=addNote; call.reply=reply;
    // The recorded diff's place, above Input and Output: paintDiff mounts the shared reader here once a snapshot carries one.
    const diffHost=element('div',undefined,'m-diff'); diffHost.hidden=true; body.append(diffHost);
    const io={};
    for (const kind of ['input','output']) {
      const head=element('div',undefined,'m-io-head'), size=element('span',undefined,'m-io-size'), modes=element('span',undefined,'m-modes');
      modes.setAttribute('role','group'); modes.setAttribute('aria-label',(kind === 'input' ? 'Input' : 'Output')+' view'); modes.hidden=true;
      for (const [mode,label,title] of TOOL_VIEWS) {
        const button=element('button',label); button.type='button'; button.dataset.mode=mode; button.title=title;
        button.addEventListener('click',()=>setToolView(kind,mode)); modes.append(button);
      }
      const copy=copyButton('Copy',()=>call.snapshot?.[kind],'Copy the exact stored '+kind); copy.className='m-small';
      head.append(element('span',kind,'m-io-label'),size,modes,copy);
      const caption=element('div',undefined,'m-io-caption'), view=element('pre',undefined,'m-io');
      view.tabIndex=0; view.setAttribute('aria-label','Tool '+kind);
      // Rendered / Source choices of this region's Markdown blocks survive repaints.
      body.append(head,caption,view); io[kind]={size,modes,copy,caption,view,choices:new Set()};
    }
    node.append(summary,body);
    Object.assign(call,{node,name,flag,took,inSize,outSize,preview,status,mark,when,io,diffHost,diffValue:null}); toolStatus(call,'unread','');
    // 📦 An archived call is its one-line preview: the bar never opens onto an input or output it does not have.
    if (!chat.reader.tool) { node.classList.add('m-tool-archived'); summary.title='Archived: a one-line preview of this call'; summary.addEventListener('click',e=>e.preventDefault()); }
    node.addEventListener('toggle',()=>{
      if (!node.open) return;
      call.reveal=true; phoneReadTool(chat,call); revealTool(call);
    });
    refresh.addEventListener('click',()=>phoneReadTool(chat,call));
    return call;
  }
  // An opened call stays in view and pauses following, so the next poll does not scroll it away.
  function revealTool(call) {
    const scroll=$('conversation'), r=call.node.getBoundingClientRect(), c=scroll.getBoundingClientRect();
    if (r.bottom > c.bottom) scroll.scrollTop+=Math.min(r.bottom-c.bottom+6,r.top-c.top-6);
    followCheck();
  }
  // @beacon[
  //   id=opc-pane@phonePaintTool,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Paints an opened phone tool: first its recorded diff through the shared diff reader (diff-view.js, via paintDiff: mounted once, updated in place, Auto inline at phone width), then input and output through the desktop inspector's shared reading view (tool-reading.js): Readable / Pretty / Raw per region, the desktop's captions, Rendered / Source Markdown blocks; the switch shows only where it changes something, and a text selection defers the repaint (the diff reader defers its own).,
  // ]
  function paintTool(call) {
    const s=call.snapshot; if (!s) return;
    paintDiff(call,s.diff ?? null);
    let deferred=false;
    for (const kind of ['input','output']) {
      const io=call.io[kind], value=s[kind], stored=typeof value === 'string', view=call.views[kind], mode=state.toolView[kind];
      const count=Number.isSafeInteger(s[kind+'Bytes']) ? s[kind+'Bytes'] : stored ? opcToolText.bytes(value) : null;
      text(io.size,stored ? opcToolText.size(count) : s[kind+'Availability'] || 'unavailable');
      io.copy.disabled=!stored;
      const shown=opcToolReading.regionView(view,stored ? value : '',mode !== 'raw',mode === 'readable',stored ? count : null);
      // Plain text reads the same in all three views: no switch and no caption for it.
      const choices=stored && (view.reason !== 'non-JSON' || !!opcToolReading.regionView(view,value,true,true,count).pieces);
      io.modes.hidden=!choices;
      for (const button of io.modes.children) button.setAttribute('aria-pressed',String(button.dataset.mode === mode));
      text(io.caption,stored && (choices || view.reason === 'format limit') ? shown.caption.replace(/^ · /,'') : '');
      io.view.dataset.missing=String(!stored);
      if (!opcToolReading.paint(io.view,stored ? shown.text : 'Not available · '+(s[kind+'Availability'] || 'unknown'),
        stored ? shown.pieces : null,io.choices)) deferred=true;
    }
    // Never repaint under a text selection Dan is making; selectionchange catches up.
    call.deferred=deferred;
  }
  // Tool bars holding a shared diff reader, so Wrap reaches them and a bar leaving the page stops its reader.
  const diffCalls=new Set();
  // A snapshot's normalized diff (A1's, as served) into the one shared reader above Input and Output: mounted on the
  // first snapshot that carries one, then updated in place (unchanged data keeps its code, scroll, layout choice and
  // a live selection; changed data under a selection waits for it to end). Only a new snapshot object is passed again;
  // null hides the place. Without the reader script the raw readers below stay, under a note saying so.
  function paintDiff(call, value) {
    if (value === call.diffValue) return;
    if (!call.node.isConnected) { dropDiff(call); return; }
    const host=call.diffHost; call.diffValue=value; host.hidden=value === null;
    if (value === null) { call.diffReader?.destroy(); call.diffReader=null; host.replaceChildren(); diffCalls.delete(call); return; }
    if (!globalThis.opcDiffView) { host.replaceChildren(element('p','Diff display unavailable (diff-view.js did not load) · Input and Output below are unchanged','m-diff-note')); return; }
    try {
      if (call.diffReader) call.diffReader.update(value);
      else { host.replaceChildren(); call.diffReader=opcDiffView.mount(host,value,{layout:'auto',wrap:state.wrap}); diffCalls.add(call); }
    } catch (e) {
      call.diffReader?.destroy(); call.diffReader=null; diffCalls.delete(call);
      host.replaceChildren(element('p','Diff display unavailable: '+e.message+' · Input and Output below are unchanged','m-diff-note'));
    }
  }
  function dropDiff(call) {
    call.diffReader?.destroy(); call.diffReader=null; call.diffValue=null; diffCalls.delete(call);
    call.diffHost.replaceChildren(); call.diffHost.hidden=true;
  }
  // Bars trimmed, gone from their row or left behind by a chat switch: their readers stop observers and pending Show all.
  function sweepDiffs() { for (const call of diffCalls) if (!call.node.isConnected) dropDiff(call); }
  function eachTool(fn) {
    for (const row of shown()?.rows.values() || []) for (const call of row.calls.values()) if (call.snapshot) fn(call);
  }
  function setToolView(kind, mode) { state.toolView[kind]=mode; eachTool(paintTool); }
  // One Wrap for every tool view, the diffs included (CSS only: no repaint, a selection survives).
  function setToolWrap(on) {
    state.wrap=on; $('messages').classList.toggle('m-nowrap',!on);
    for (const call of diffCalls) call.diffReader?.setWrap(on);
    for (const button of $('messages').querySelectorAll('.m-wrap')) button.setAttribute('aria-pressed',String(on));
  }
  // An opened tool's status: one emoji in a fixed-width slot, then the call's time. While a live call refreshes, the emoji
  // flips between 📖 (a read in flight) and ⏳ (no result yet) and the time beside it stays as it was, so the line never
  // re-wraps and the panes under it never jump. The words are the slot's label and the line's title.
  const TOOL_STATES={unread:['·','not read yet'],reading:['📖','reading the stored input and output'],pending:['⏳','pending: no result stored yet'],
    streaming:['✍️','streaming: its input is still arriving'],stored:['✅','complete'],error:['❌','error'],ambiguous:['❔','ambiguous'],
    failed:['⚠️','tool read unavailable']};
  const SNAPSHOT_STATES={stored:'stored','pending-or-missing':'pending','not-final-fragment':'streaming',streaming:'streaming',error:'error',ambiguous:'ambiguous'};
  function toolStatus(call, state, detail, notes) {
    const [emoji,word]=TOOL_STATES[state] || ['❔','status '+(state || 'unknown')];
    text(call.mark,emoji); call.mark.setAttribute('aria-label',word); call.status.dataset.state=state || 'unknown';
    text(call.when,detail); call.status.title=[word,notes,detail].filter(Boolean).join(' · ');
  }
  // @beacon[
  //   id=opc-pane@phoneReadTool,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=An opened phone tool bar reads its conversation reader's exact callRef/fileEpoch snapshot (Claude /api/claude/tool-record, OpenCode /api/opencode/tool-record; never the inspector mailbox), computes the desktop's reading views once per snapshot and paints its recorded diff (the same snapshot's normalized diff field, no further fetch) above input and output with copy buttons; its status line is one emoji in a fixed-width slot (toolStatus: 📖 reading, ⏳ pending, ✅ complete …, the word as its title) and the call's Eastern date and time and, when the result's time is stored, how long it took, kept while a read runs so a live call's refresh never re-wraps the line; open live calls refresh until settled and stale replies cannot cross conversations.,
  // ]
  async function phoneReadTool(chat, call) {
    if (shown() !== chat || !call.node.open || !chat.reader.tool) return;
    if (call.busy) { call.again=true; return; } // A Refresh tap during a read is never lost.
    const callRef=call.data.callRef, fileEpoch=chat.fileEpoch;
    // The time stays beside the reading mark (before the first read, the time the conversation page gave the call).
    const known=call.timeText ?? opcToolReading.callTimeText(Number.isFinite(call.data.time) ? call.data.time*1000 : NaN,
      Number.isFinite(call.data.resultTime) ? call.data.resultTime*1000 : NaN);
    call.busy=true; call.refresh=false; toolStatus(call,'reading',known); call.status.dataset.error='false';
    try {
      const snapshot=await request(chat.reader.tool(chat,callRef,fileEpoch),undefined,{budget:30000,backend:chat.reader.backend});
      if (shown() !== chat || call.data.callRef !== callRef || chat.fileEpoch !== fileEpoch) return;
      if (snapshot.callRef !== callRef || snapshot.fileEpoch !== fileEpoch) throw new Error('Tool snapshot identity changed');
      const input=typeof snapshot.input === 'string' ? snapshot.input : '', output=typeof snapshot.output === 'string' ? snapshot.output : '';
      // The desktop's views, computed once per fetched text (not on each poll or switch).
      if (call.views?.inputText !== input || call.views?.outputText !== output)
        call.views={...opcToolReading.snapshotViews(input,output),inputText:input,outputText:output};
      call.snapshot=snapshot; paintTool(call);
      // The call's time in Eastern time, and how long it took when its result's time is stored too.
      const when=opcToolReading.callTimeText(Number.isFinite(snapshot.time) ? snapshot.time*1000 : NaN,
        Number.isFinite(snapshot.resultTime) ? snapshot.resultTime*1000 : NaN);
      call.timeText=when;
      toolStatus(call,snapshot.inputFinal === false ? 'streaming' : SNAPSHOT_STATES[snapshot.status] || snapshot.status,when,
        [snapshot.inputFinal === false ? 'input still streaming' : '',snapshot.live && !snapshot.terminal ? 'updating: this view refreshes itself' : ''].filter(Boolean).join(' · '));
      call.status.dataset.error='false';
      if (call.reveal) { call.reveal=false; revealTool(call); }
    } catch (e) {
      if (shown() !== chat || call.data.callRef !== callRef) return;
      toolStatus(call,'failed','Tool read unavailable: '+e.message+' · tap Refresh to retry.'); call.status.dataset.error='true';
    } finally {
      call.busy=false;
      if (call.again) { call.again=false; phoneReadTool(chat,call); }
    }
  }
  function toolViews(chat, row, event) {
    const calls=new Map();
    for (const data of event.calls || []) {
      const key=JSON.stringify([data.block,data.id]);
      const call=row.calls.get(key) || toolNode(chat,{});
      if (call.data?.callRef !== data.callRef || call.data?.status !== data.status || call.data?.outputBytes !== data.outputBytes) call.refresh=true;
      if (call.data && call.data.callRef !== data.callRef) call.timeText=undefined;
      call.data=data;
      for (const star of call.stars || []) opcItemStars.paint(star,data.star);
      if (call.note) opcItemStars.paintNote(call.note);
      if (call.addNote) opcItemStars.paintNote(call.addNote);
      paintCallReply(call);
      call.startMs=Number.isFinite(data.time) && data.time > 0 ? data.time*1000 : null;
      call.endMs=Number.isFinite(data.resultTime) ? data.resultTime*1000 : null;
      text(call.name,data.name || 'Tool');
      text(call.flag,data.status === 'stored' ? '' : CALL_FLAGS[data.status] || data.status || 'unknown');
      call.node.classList.toggle('pending',PENDING.has(data.status)); call.node.classList.toggle('failed',data.status === 'error');
      // Its stored total now; refreshToolRunning replaces it with a ticking elapsed time while it runs.
      paintToolTime(call);
      sizeLabel(call.inSize,'in',data.inputBytes); sizeLabel(call.outSize,'out',data.outputBytes);
      const signature=JSON.stringify([data.name,data.previewData]);
      if (signature !== call.previewSignature) { call.preview.replaceChildren(...previewNodes(data)); call.previewSignature=signature; }
      calls.set(key,call);
    }
    for (const [key,call] of row.calls) if (!calls.has(key)) call.node.remove();
    row.calls=calls;
  }
  // The shown conversation's running evidence, the same fact its state line reads: a viewed session's
  // own page busy flag (OpenCode busy/idle; a Claude viewer its live state), else the Manager's host live
  // state. Unknown, a sleeping Manager, an absent live state or a fact older than its read window is
  // never busy.
  function chatWorking() {
    if(state.viewing)return viewerActivity().busy===true;
    if(shown()?.readError)return false;
    const fresh=at=>!Number.isFinite(at) || Date.now()-at <= BUSY_FACT_MS;
    const t=state.target;
    if(backendOf(t)==='opencode')return openCodeLive().busy===true;
    return !!t && t.lifecycle !== 'sleeping' && busy(t.liveState) && fresh(t.liveStateAt);
  }
  // The shown OpenCode conversation's busy/current-call evidence: the viewed session's, or a selected OpenCode
  // Manager's (the fast activity read first, then the state read's fact). A stale/error/absent fact is unknown.
  function openCodeLive(now=Date.now()) {
    if (state.viewing) return viewerActivity(now);
    const t=state.target;
    if (backendOf(t) !== 'opencode') return {busy:null};
    const fast=t.activity,latest=fast && (!Number.isFinite(t.busyAt) || fast.at>t.busyAt)?fast:
      {busy:t.busy,at:t.busyAt,calls:state.chat?.runningCalls,error:state.chat?.readError};
    return {...latest,busy:latest.error || !Number.isFinite(latest.at) || now-latest.at>BUSY_FACT_MS?null:latest.busy};
  }
  // One collapsed call's time cell in place: its stored total once finished, or a whole-second elapsed
  // time while it runs ("12s so far"); an unknown start, a clock before it or a missing stored end stays
  // blank. Text and title only: no body rebuild, scroll move or read.
  function paintToolTime(call, now=Date.now()) {
    const node=call.took; if (!node) return;
    const start=Number.isFinite(call.startMs) ? call.startMs : null, running=call.running === true;
    const took=running ? start !== null ? opcToolReading.elapsedText(start,now) : '' :
      start !== null && Number.isFinite(call.endMs) ? opcToolReading.callDuration(start,call.endMs) : '';
    text(node,running && took ? took+' so far' : took); node.hidden=!took;
    node.title=running ? (took ? 'Running for '+took+': from the call to now' : start !== null ? 'Running now: its elapsed time is unavailable' :
      'Running now: its start time is not recorded') : took ? 'Took '+took+': from the call to its stored result' : '';
  }
  // @beacon[
  //   id=opc-pane@refreshPhoneToolRunning,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone current-tool strip and yellow elapsed-time rows use fresh busy evidence plus pending/streaming state after the last receipt, for a viewed OpenCode session and the selected OpenCode Manager; idle, unknown, failed reads and terminal calls never claim running. Ticks change only classes/time cells, not bodies, scroll or requests.,
  // ]
  function refreshToolRunning(now=Date.now()) {
    const shownChat=shown();
    if(state.viewing)renderViewerState();
    const current=shownChat?.reader?.backend === 'opencode' ? openCodeLive(now) : null;
    runningStrip?.update(current?.calls,current ? current.busy : false,current?.at,current?.error,now);
    if (state.view !== 'chat') return;
    const chat=shown(); if (!chat) return;
    const working=chatWorking(), receipt=Number.isInteger(chat.receiptSeq) ? chat.receiptSeq : null;
    for (const row of chat.rows.values()) for (const call of row.calls.values()) {
      const data=call.data, seq=row.event?.seq;
      const running=!!data && PENDING.has(data.status) && working &&
        (receipt === null || (Number.isInteger(seq) && seq > receipt));
      call.running=running; call.node.classList.toggle('running',running);
      paintToolTime(call,now);
    }
  }
  function viewerActivity(now=Date.now()) {
    const v=state.viewing;if(!v)return {busy:null};
    const fast=v.activity,latest=fast && (!Number.isFinite(v.busyAt) || fast.at>v.busyAt)?fast:
      {busy:v.busy,at:v.busyAt,calls:v.chat?.runningCalls,error:v.chat?.readError};
    return {...latest,busy:latest.error || !Number.isFinite(latest.at) || now-latest.at>BUSY_FACT_MS?null:latest.busy};
  }
  // @beacon[
  //   id=opc-pane@phoneOpenCodeActivity,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone Chat reads the fast OpenCode busy/current-call snapshot independently of history loading, for a viewed session or the selected OpenCode Manager; exact conversation identity and source timestamps win, stale failures say unknown, and no call body or Send state is touched.,
  // ]
  async function phoneOpenCodeActivity() {
    const v=state.viewing, chat=shown();
    const sid=v?.backend === 'opencode' ? v.sessionRef : (!v && backendOf(state.target) === 'opencode' ? state.target.sessionId : null);
    if(state.view!=='chat' || !sid || chat?.reader?.backend!=='opencode' || state.ocActivityBusy || Date.now()<state.ocActivityNext)return;
    state.ocActivityBusy=true;
    try {
      const d=await request('/api/opencode/activity',undefined,{backend:'opencode'});
      if(state.viewing!==v || (v ? v.sessionRef : state.target?.sessionId)!==sid)return;
      if(d.status!=='complete' || !Array.isArray(d.active) || !Array.isArray(d.sessions) || !Number.isFinite(d.observedAt))throw new Error(d.error || 'OpenCode activity unavailable');
      const row=d.sessions.find(r=>r.id===sid), activity={busy:d.active.includes(sid),at:d.observedAt*1000,
        calls:row?.toolStatus==='unavailable'?null:row?.runningCalls || [],error:d.stale?(d.error || 'activity refresh failed'):null};
      if (v) v.activity=activity;
      else if (backendOf(state.target) === 'opencode' && state.target.sessionId === sid)
        state.target={...state.target,activity,busy:activity.busy,busyAt:activity.at};
    } catch(e) {
      if(state.viewing===v && v) v.activity={...(v.activity || {at:0,busy:null}),error:e.message};
      else if(!v && backendOf(state.target) === 'opencode' && state.target.sessionId === sid)
        state.target={...state.target,activity:{...(state.target.activity || {at:0,busy:null}),error:e.message}};
    }
    finally {state.ocActivityBusy=false;state.ocActivityNext=Date.now()+2000;
      if((v && state.viewing===v) || (!v && backendOf(state.target) === 'opencode' && state.target.sessionId === sid)) { refreshToolRunning(); renderState(); }}
  }
  function currentRoundThinking() { return setting(KEYS.thinkingRound,'true') !== 'false'; }
  // One shown conversation's disclosure memory, outside its disposable chat/rows. Stable identities survive fresh
  // server handles, First/Latest and row eviction; changing conversations (or reloading the page) forgets it.
  function thinkingMemory(chat) {
    const v=chat.viewer ? state.viewing : null;
    const conversation=JSON.stringify([chat.reader.backend,chat.executionId || v?.uuid || chat.key || chat.sessionRef,v?.agentId || null]);
    if (state.thinkingMemory?.conversation !== conversation)
      state.thinkingMemory={conversation,latestUser:null,choices:new Map()};
    return state.thinkingMemory;
  }
  // A ⋯ menu switch: lit while on, its row naming the mode in force and what a tap changes.
  function menuSwitch(button, on, label, caption, title) {
    button.setAttribute('aria-pressed',String(on));
    text(button.querySelector('.m-menu-label'),label); text(button.querySelector('small'),caption);
    button.title=title; button.setAttribute('aria-label',title);
  }
  function thinkingButton() {
    const on=currentRoundThinking();
    menuSwitch($('thinking-mode'),on,on ? 'Thinking: current round' : 'Thinking: keep open',
      on ? 'This round open, earlier ones folded · tap for keep open' : 'Every block open, your collapses kept · tap for current round',
      on ? 'Thinking: current round (ON). Opens this round and folds earlier rounds. Tap for keep open (OFF).' :
        'Thinking: keep open (OFF). Opens every block; your collapses stay. Tap for current round (ON).');
  }
  function fullThinking() { return setting(KEYS.thinkingFull,'false') === 'true'; }
  // ↕ full height (m.css body[data-thinking-height]): how tall an open block is, beside 🧠's which blocks are open.
  function thinkingHeightButton() {
    const on=fullThinking();
    document.body.dataset.thinkingHeight=on ? 'full' : 'box';
    menuSwitch($('thinking-height'),on,on ? 'Thinking: full height' : 'Thinking: scroll box',
      on ? 'Open blocks show all their text · tap for a scroll box' : 'Open blocks scroll inside 40% of the screen · tap for full height',
      on ? 'Thinking height: full height (ON). An open block shows all its text. Tap for a scroll box (OFF).' :
        'Thinking height: scroll box (OFF). An open block scrolls inside 40% of the screen. Tap for full height (ON).');
  }
  // @beacon[
  //   id=opc-pane@phoneThinkingHeight,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=⋯ → ↕ Thinking height: flips the saved full-height switch (an open block shows all its text with no inner scroller, its Thinking row sticky; OFF is the 40% scroll box) without opening or folding anything. The text being read stays put on screen: the first visible line of the thinking block at the view's top (or of a box scrolled by hand) keeps its place, else the reading anchor; Following stays at the end.,
  // ]
  function toggleThinkingHeight() {
    const chat=shown(), follow=state.follow, anchor=readingAnchor(), box=$('conversation'), view=box.getBoundingClientRect();
    const inView=n=>{ const r=n.getBoundingClientRect(); return r.bottom > view.top && r.top < view.bottom; };
    const pre=(anchor?.node.matches('details.m-thinking[open]') ? anchor.node.querySelector(':scope > pre') : null) ||
      [...$('messages').querySelectorAll('details.m-thinking[open] > pre')].find(p=>p.scrollTop > 0 && inView(p)) || null;
    // The block's first line in view: its offset in the text and its place on screen.
    const held=pre && (r=>({at:pre.scrollTop+Math.max(0,view.top-r.top),y:Math.max(r.top,view.top)}))(pre.getBoundingClientRect());
    saveSetting(KEYS.thinkingFull,fullThinking() ? 'false' : 'true'); thinkingHeightButton();
    if (!chat) return;
    if (follow) box.scrollTop=box.scrollHeight;
    else if (held) {
      if (!fullThinking()) pre.scrollTop=held.at;  // back in its box, the box opens at that line
      const to=Math.round(box.scrollTop+pre.getBoundingClientRect().top+held.at-pre.scrollTop-held.y);
      if (Math.abs(to-box.scrollTop) >= 1) box.scrollTop=to;
    } else keepAnchor(anchor);
    offerLatest(chat);
  }
  // @beacon[
  //   id=opc-pane@phoneThinkingMode,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone thinking disclosures: default current-round opens every block after the newest known user message and folds older rounds; a new user message expires hand choices only in this mode. Keep-open defaults every block open and retains hand collapses. Conversation/row/block memory survives First/Latest and fresh rows; mode changes deliberately reapply defaults, never fetch or change events.,
  // ]
  function applyThinkingMode(chat, ordered) {
    const memory=thinkingMemory(chat), current=currentRoundThinking();
    const user=ordered.findLast(row=>row.event.kind === 'user');
    if (user && (memory.latestUser === null || user.event.seq > memory.latestUser)) {
      // Keep the newest known boundary even when paging back to an earlier window. A tool-result carrier has no
      // prose row and cannot start a round. Every assistant step, tool and final answer after this user belongs to it.
      if (current) memory.choices.clear();
      memory.latestUser=user.event.seq;
    }
    for (const row of ordered) for (const block of row.thinking.values()) {
      const open=memory.choices.get(block.key) ?? (!current || memory.latestUser === null || row.event.seq > memory.latestUser);
      if (block.node.open !== open) block.node.open=open;
    }
  }
  function toggleThinkingMode() {
    const chat=shown(), follow=state.follow, anchor=readingAnchor();
    saveSetting(KEYS.thinkingRound,currentRoundThinking() ? 'false' : 'true'); thinkingButton();
    if (!chat) return;
    thinkingMemory(chat).choices.clear();
    applyThinkingMode(chat,[...chat.rows.values()].sort((a,b)=>a.event.seq-b.event.seq));
    if (follow) $('conversation').scrollTop=$('conversation').scrollHeight; else keepAnchor(anchor);
    offerLatest(chat);
  }
  // Thinking summaries, keyed independently of their DOM nodes; blocks with no stored text stay out of the way.
  function thinkingViews(chat, row, event) {
    const blocks=new Map();
    for (const data of event.thinking || []) {
      if (data.availability !== 'stored' || typeof data.text !== 'string' || !data.text) continue;
      let block=row.thinking.get(data.blockIndex);
      if (!block) {
        const node=element('details',undefined,'m-thinking'), summary=element('summary'), body=element('pre');
        const key=JSON.stringify([thinkingMemory(chat).conversation,row.key,data.blockIndex]);
        node.append(summary,body); block={node,summary,body,key};
        // Own the native summary's activation (keyboard Enter/Space also clicks it), so the anchor is captured
        // BEFORE layout changes. No asynchronous toggle event can mistake an automatic fold for a hand choice.
        summary.addEventListener('click',event=>{
          event.preventDefault();
          if (shown() !== chat) return;
          const follow=state.follow, anchor=readingAnchor(), open=!node.open, box=$('conversation');
          // Folded from its sticky Thinking row (full height), a block begun above the view comes to rest at its top.
          const above=!open && node.getBoundingClientRect().top < box.getBoundingClientRect().top;
          thinkingMemory(chat).choices.set(key,open); node.open=open;
          if (follow) box.scrollTop=box.scrollHeight;
          else if (above) box.scrollTop=Math.round(box.scrollTop+node.getBoundingClientRect().top-box.getBoundingClientRect().top);
          else keepAnchor(anchor);
          offerLatest(chat);
        });
      }
      text(block.summary,'Thinking'+(data.streaming ? ' · streaming' : ''));
      text(block.body,data.text);
      blocks.set(data.blockIndex,block);
    }
    for (const [key,block] of row.thinking) if (!blocks.has(key)) block.node.remove();
    row.thinking=blocks;
  }
  function hasThinking(event) {
    return (event.thinking || []).some(b=>b.availability === 'stored' && typeof b.text === 'string' && !!b.text);
  }
  // @beacon[
  //   id=opc-pane@phoneMakeRow,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One phone message row: its head (role, time, 📝 add a note, ☆ star, ● read, ↩ reply: phoneReply, 🔊 read aloud with its rewrite thinking warning, ⧉ copy), the message's note line under it and prose. The ☆ (item-stars.js button) shows only on a row whose reader stamped a settled star, saves that exact message in one tap with no confirmation, and never opens, scrolls or refocuses anything; the 📝 just before it (item-stars.js noteButton) shows only while the message is starred with no note yet and opens the Edit Note window in one tap; the ● after it shows only on a Manager conversation's finished reply (paintRead: ● red unread, ○ dim read, one tap toggling its round), sized like the ☆ so the head never grows, its twin made here for the reply's bottom right (placeReadEnd); the ↩ after it has its own twin there too, an assistant message's ↩ at the end of the reply, just left of the ● or alone where that round has no circle (row.replyEnd, the head's own phoneReply, gold while a reply waits: paintReply); the note line (item-stars.js noteLine) shows only while that star has a note, starred or retained, its ✎ opening the Edit Note window (applyEvents repaints all three with the row),
  // ]
  function makeRow(chat, key) {
    const row={key,node:element('article',undefined,'m-row'),head:element('div',undefined,'m-head'),role:element('span',undefined,'m-role'),
      time:element('span',undefined,'m-time'),body:element('div',undefined,'m-prose'),calls:new Map(),thinking:new Map()};
    row.speak=element('button','🔊','m-speak'); row.speak.type='button';
    row.speak.title='Read this message aloud (rewritten for listening; a second tap replays it)'; row.speak.setAttribute('aria-label','Read this message aloud');
    row.speak.addEventListener('click',event=>{ event.preventDefault(); event.stopPropagation(); phoneReadAloud(chat,row.event); });
    globalThis.opcReadAloud?.warnRewrite(row.speak, readAloudThinking);
    // ☆ this message: the stamped star (none while it streams), one tap; 📝 just before it while the message is starred
    // with no note yet (one tap to the Edit Note window), so the ☆ never moves.
    const noteHint=()=>({kind:'message',role:row.event?.kind === 'user' ? 'user' : 'assistant',text:prose(row.event || {}) && !row.event.partial ? row.event.text : ''});
    row.star=globalThis.opcItemStars?.button(()=>row.event?.star,'m-star') || null;
    row.addNote=row.star && globalThis.opcItemStars?.noteButton?.(()=>row.event?.star,noteHint,'opc-item-note-add m-note-add') || null;
    // ● read/unread after the ☆ on a Manager's finished reply (paintRead): sized like the ☆, so the head never grows. Its
    // twin sits at the reply's bottom right (row.readEnd in its room row.readRoom, placed by placeReadEnd), so a long
    // reply is marked where it ends: the same round, state and toggle.
    const readDot=className=>{ const dot=element('button','',className); dot.type='button'; dot.hidden=true;
      dot.addEventListener('click',event=>{ event.preventDefault(); event.stopPropagation(); toggleRead(row); }); return dot; };
    row.read=globalThis.opcMarks ? readDot('m-read') : null;
    row.readEnd=row.read ? readDot('m-read m-read-end') : null;
    // ↩ reply to this turn (reply.js): the reply view over the whole screen, no star needed; lit while it has a reply waiting (paintReply).
    row.reply=globalThis.opcReply ? element('button','↩','m-reply') : null;
    if (row.reply) { row.reply.type='button'; row.reply.hidden=true; row.reply.title='Reply to this message: say what you are answering, and the Manager gets it with a summary of this turn'; row.reply.setAttribute('aria-label','Reply to this message');
      row.reply.addEventListener('click',event=>{ event.preventDefault(); event.stopPropagation(); phoneReply(chat,row.event); }); }
    // Its twin where the reply ends, just left of the ●, so a long reply is answered where it was read: the head's own ↩
    // (phoneReply, the same open path) and its gold waiting state (paintReply shows it on an assistant message with a stamped
    // star, beside the ● or alone where that round has no circle).
    row.replyEnd=row.reply ? element('button','↩','m-reply m-reply-end') : null;
    if (row.replyEnd) { row.replyEnd.type='button'; row.replyEnd.hidden=true; row.replyEnd.title=row.reply.title; row.replyEnd.setAttribute('aria-label','Reply to this message');
      row.replyEnd.addEventListener('click',event=>{ event.preventDefault(); event.stopPropagation(); phoneReply(chat,row.event); }); }
    // One room ends the reply's last line of text, holding both bottom controls: ↩ left, ● right.
    row.readRoom=(row.readEnd || row.replyEnd) ? element('span',undefined,'m-read-room') : null;
    if (row.readRoom) row.readRoom.append(...(row.replyEnd ? [row.replyEnd] : []),...(row.readEnd ? [row.readEnd] : []));
    row.head.append(row.role,row.time,...(row.addNote ? [row.addNote] : []),...(row.star ? [row.star] : []),...(row.read ? [row.read] : []),...(row.reply ? [row.reply] : []),row.speak,copyButton('⧉',()=>row.event?.text,'Copy this message'));
    // Its note, under the head (shown only while it has one).
    row.note=globalThis.opcItemStars?.noteLine?.(()=>row.event?.star,noteHint,'m-note') || null;
    chat.rows.set(key,row); return row;
  }
  // The ● after a reply's ☆ and its twin at the reply's bottom right: shown when its item key is in the shared
  // readReplies index (state.readKeys, from the last recount; a Manager conversation only): ● red while unread,
  // ○ dim while read; a tap on either toggles the round, and both repaint here together.
  // @beacon[
  //   id=opc-pane@phonePaintRead,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Projects existing read and star marks onto cosmetic message attributes, with no note tint, and paints both read circles from readReplies. Reveals a header carrying its circle without reclassifying tools; classify keeps it shown and paintReads holds the reading line across its first reveal. Toggles and last-line reply/read geometry stay unchanged.,
  // ]
  function paintRead(row) {
    if (!row) return;
    const entry=readEntry(row);
    // Presentation only; an absent read mark stays absent, including every non-Manager conversation.
    if (typeof entry?.read === 'boolean') {
      const value=String(entry.read); if (row.node.dataset.messageRead !== value) row.node.dataset.messageRead=value;
    } else delete row.node.dataset.messageRead;
    row.node.toggleAttribute('data-message-starred',row.event?.kind === 'assistant' && row.event.isMeta !== true &&
      prose(row.event) && !!row.event.star && globalThis.opcItemStars?.isStarred?.(row.event.star.key) === true);
    const dot=row.read; if (!dot) return;
    const on=!!entry, before=row.readOn;
    if (on && row.head.hidden) row.head.hidden=false;
    const title=entry?.read ? 'Read: tap to mark this round unread' : 'Unread: tap to mark this round read';
    for (const each of [dot,row.readEnd]) {
      if (each.hidden === on) each.hidden=!on; if (!on) continue;
      text(each,entry.read ? '○' : '●'); each.dataset.read=String(entry.read); each.setAttribute('aria-pressed',String(entry.read));
      if (each.title !== title) { each.title=title; each.setAttribute('aria-label',title); }
    }
    row.readOn=on;
    // The room is placed only when this circle's own state changed (or a re-render dropped it), never on every recount.
    if (before !== on || !row.readRoom?.isConnected) placeReadEnd(row);
  }
  // @beacon[
  //   id=opc-pane@phonePlaceReadEnd,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The reply's end: one room (an empty inline box as wide as its bottom controls, m.css .m-read-room) holding the ↩ (just left) and then the ●, goes at the very end of the reply's last line of text (readEndHost: a paragraph or heading, a list's last item, a quote's last block), so they take that line's free space and the reply grows by one line only when the line has none; under a closing code block, table, board or rule it is a line of its own, never inside the scroll area. Both controls sit out of the flow at the right edge of the room's line, the ↩ offset left by the ●'s width only while that circle is shown, so no line above it rewraps. The room is out of the reply while neither is shown, and put back after a re-render replaced the prose; paintRead and paintReply call this with their own state.,
  // ]
  function placeReadEnd(row) {
    const room=row.readRoom; if (!room) return;
    const readOn=!!row.readEnd && !row.readEnd.hidden, replyOn=!!row.replyEnd && !row.replyEnd.hidden;
    if (!readOn && !replyOn) { if (room.isConnected) room.remove(); return; }
    if (room.dataset.read !== String(readOn)) room.dataset.read=String(readOn);
    if (room.dataset.reply !== String(replyOn)) room.dataset.reply=String(replyOn);
    const host=readEndHost(row.body), at=host || row.body, block=!host;
    if (room.classList.contains('m-read-block') !== block) room.classList.toggle('m-read-block',block);
    if (at.lastChild !== room) at.append(room);
  }
  // Where the reply's last line of text ends: down the last children (blank text and the room itself skipped), the block
  // whose last content is inline (the prose itself for plain text); null when a code block, table, board or rule ends it.
  function readEndHost(body) {
    for (let host=body;;) {
      let last=host.lastChild;
      while (last && (last.nodeType === 3 ? !last.data.trim() : last.nodeType !== 1 || last.classList.contains('m-read-room'))) last=last.previousSibling;
      if (!last) return host === body ? null : host;
      if (last.nodeType === 3 || /^(A|B|BR|CODE|DEL|EM|I|S|SPAN|STRONG)$/.test(last.tagName)) return host;
      if (/^(P|H[1-6])$/.test(last.tagName)) return last;
      if (!/^(UL|OL|LI|BLOCKQUOTE)$/.test(last.tagName)) return null;
      host=last;
    }
  }
  // A row's entry in the read index (state.readKeys, from the last recount) by its item key; null without one.
  const readEntry=row=>{ const key=row.event?.star?.key; return typeof key === 'string' ? state.readKeys?.get(key) || null : null; };
  // A head paintRead shows for the first time (its circle just came: the read store's first answer, a batch read in above)
  // grows the conversation above the line Dan reads after that line was kept, and iOS WebKit has no scroll anchoring:
  // the line is held across it (Following: the end), as applyEvents' own height changes are (keepAnchor).
  function paintReads(chat) {
    const rows=[...chat?.rows?.values() || []], shows=chat === shown() && rows.some(row=>row.read && row.head.hidden && readEntry(row));
    const follow=state.follow, anchor=shows && !follow ? readingAnchor() : null;
    for (const row of rows) paintRead(row);
    if (!shows) return;
    const box=$('conversation');
    if (follow) box.scrollTop=box.scrollHeight; else keepAnchor(anchor);
  }
  function toggleRead(row) {
    const chat=shown(), reads=roundReads(chat), key=row.event?.star?.key, entry=key && state.readKeys?.get(key);
    if (reads && entry) void reads.set(key,!entry.read);
  }
  // @beacon[
  //   id=opc-pane@phoneReply,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the one Reply view from a message head or tool bar's stamped key and ref, without starring it. Passes the source's History flag, and the call's name and preview for a tool call. Reply owns the older-Manager choice and keeps source and destination distinct.,
  // ]
  function phoneReply(chat, event, call = null) {
    const star=call ? call.data?.star : event?.star, title=state.viewing?.title || state.target?.title || '';
    if (!star) return;
    const archived=chat.reader === READERS.history;
    if (call) globalThis.opcReply?.open({star,archived,who:'call',tool:call.data?.name || '',speaker:chat.label || 'Manager',time:call.data?.time ?? null,title,text:'',
      excerpt:call.preview?.textContent || ''});
    else globalThis.opcReply?.open({star,archived,who:event.kind === 'user' ? 'user' : 'assistant',speaker:chat.label || 'Manager',time:event.time,
      title,text:typeof event.text === 'string' ? event.text : ''});
  }
  // ↩ shows on a settled message (it has a stamped star, as ☆), gold while that turn has a reply waiting; and on each of its tool bars.
  // Its twin at the reply's end shows on the same condition for an assistant message (Dan answers where he finished reading),
  // carrying the same gold waiting state; the room moves with it (placeReadEnd).
  function paintReply(row) {
    if (!row?.reply) return;
    const key=row.event?.star?.key, on=!!(row.head && key), waiting=String(on && opcReply.waiting(key)), end=on && row.event?.kind === 'assistant';
    const was=row.replyEnd ? !row.replyEnd.hidden : false;
    row.reply.hidden=!on; row.reply.dataset.waiting=waiting;
    if (row.replyEnd) { row.replyEnd.hidden=!end; if (row.replyEnd.dataset.waiting !== waiting) row.replyEnd.dataset.waiting=waiting; }
    // The room moves only when this control's own state changed (or a re-render dropped it): never on every poll.
    if (row.replyEnd && (was !== end || !row.readRoom?.isConnected)) placeReadEnd(row);
    for (const call of row.calls?.values() || []) paintCallReply(call);
  }
  // A tool bar's ↩ shows while the call has a stamped star (its input is final, as its ☆), gold while it has a reply waiting.
  function paintCallReply(call) {
    if (!call?.reply) return;
    const key=call.data?.star?.key;
    call.reply.hidden=!key; call.reply.dataset.waiting=String(!!key && opcReply.waiting(key));
  }
  function speakable(event) { return !!globalThis.opcReadAloud && prose(event) && !event.partial && /^[A-Za-z0-9_.:-]{1,200}$/.test(event.uuid || ''); }
  // @beacon[
  //   id=opc-pane@phoneReadAloud,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone's 🔊 beside a message's copy button: read-aloud.js's full-screen player for that message, with this device's Refine settings and the conversation's prose before it (the Manager's or a viewed session's main path; any OpenCode session), and its ✓ Read & next / Next unread (phoneReadAloudNext).,
  // ]
  function phoneReadAloud(chat, event) {
    if (!event || !speakable(event)) return;
    opcReadAloud.open({...readAloudSpec(chat,event),next:phoneReadAloudNext(chat,event)});
  }
  // The player's spec in Chat: native identity, raw event time, text, speaker and context read; no caption parsing.
  // The player's spec in Chat: native identity, raw event time, text, speaker and context read; no caption parsing.
  // settings is a thin delegate of the one resolution (model, thinking, history and budget). The API key stays this page's read.
  // Playback rate, Auto-play and spoken lead-ins are the player's own choices, not fields here.
  function readAloudSpec(chat, event) {
    const oc=chat.reader.backend === 'opencode', who=chat.label || 'Manager';
    const conversation=oc ? chat.sessionRef : ((chat.viewer ? state.viewing?.uuid : state.target?.uuid) || 'claude');
    return {backend:oc ? 'opencode' : 'claude',conversation,message:event.uuid,part:'text',text:event.text,time:event.time,
      speaker:event.kind === 'user' ? 'the user' : 'the assistant ('+who+')',
      title:[event.kind === 'user' ? (chat.you || 'You') : who,clockTime(event.time)].filter(Boolean).join(' · '),
      contextQuery:oc ? {backend:'opencode',id:chat.sessionRef} : chat.targetRef ? {backend:'claude',targetRef:chat.targetRef} : null,
      contextNote:'no conversation context (this view has no main conversation path)',
      settings:()=>{ const r=phoneResolved(); return {provider:r.provider,model:r.model,
        apiKey:(setting('refine_'+r.provider+'_api_key','') || '').trim(),
        thinking:r.thinking,historyMode:r.historyMode,budgetKb:r.budget}; }};
  }
  // @beacon[
  //   id=opc-pane@phoneReadAloudNext,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The player's ✓ Read & next and Next unread on the phone (read-aloud.js spec.next), from this page's own rounds ledger (state.rounds) and read store (roundReads): shown only in a Manager conversation (managerChat, D1) while the message read belongs to a finished round of the conversation still in Chat (seen-latest.js roundOf); state also answers the unread replies left besides it (the pill's state.rounds.total, less this round while unread) for Next unread · N more, the unread replies after it alone (seen-latest.js unreadBelow) for the spoken lead-in, and names the upcoming reply that prepare builds the reading of, for the player to make ready one reply ahead (no mark, no ↩, no jump). go marks that round read through the store (✓ Read & next; Next unread leaves it), takes seen-latest.js nextUnread (after it, else the oldest unread before it, said on the player's note line; none: All read), reads the reply whole (its row, else wholeText by position above the loaded window), opens it in the player and brings the conversation to that round (phoneJumpRound; no read state changes). Never touches the draft, its focus or the keyboard shell.,
  // ]
  function phoneReadAloudNext(chat, event) {
    const conversation=thinkingMemory(chat).conversation, uuid=event.uuid;
    const here=()=>{ const c=shown(); return c && thinkingMemory(c).conversation === conversation ? c : null; };  // a resync's fresh chat too
    const openable=entry=>/^[A-Za-z0-9_.:-]{1,200}$/.test(entry.info.reply?.uuid || '');
    // found's reply as its reading opens: the text whole (its row, else wholeText by position) and its own spec.next.
    const reading=async(at,found)=>{
      const reply=found.entry.info.reply, row=[...at.chat.rows.values()].find(r=>r.event?.uuid === reply.uuid);
      const text=typeof row?.event?.text === 'string' ? row.event.text : await wholeText(at.chat,reply);
      const next={kind:'assistant',uuid:reply.uuid,seq:reply.seq,time:reply.time,text};
      return {...readAloudSpec(at.chat,next),next:phoneReadAloudNext(at.chat,next)};
    };
    // The message's round now, in the conversation still in Chat with its read store; null hides the buttons.
    const current=()=>{
      const c=here(), reads=c ? roundReads(c) : null; if (!reads) return null;
      const row=[...c.rows.values()].find(r=>r.event?.uuid === uuid);
      const entry=globalThis.opcSeenLatest?.roundOf?.(state.rounds,{uuid,node:row?.node || null});
      return entry && typeof entry.read === 'boolean' && entry.info.readKey ? {chat:c,reads,entry} : null;
    };
    return {
      // more: the unread replies left besides this one, from the pill's own count (state.rounds.total), less this round while unread.
      // below: the unread replies after this one only (seen-latest.js unreadBelow), the count the spoken lead-in says.
      // upcoming: the reply Next unread would play now (its uuid), the one the player prepares ahead.
      state() { const at=current(), found=at && opcSeenLatest.nextUnread(state.rounds,at.entry.id,openable);
        return at ? {read:at.entry.read,next:!!found,upcoming:found ? found.entry.info.reply.uuid : null,
          more:Math.max(0,(state.rounds?.total || 0)-(at.entry.read === false ? 1 : 0)),below:opcSeenLatest.unreadBelow(state.rounds,at.entry.id)} : null; },
      // The reading Next unread would open now, without marking, opening or moving anything: pre-fetching's target.
      async prepare() { const at=current(), found=at && opcSeenLatest.nextUnread(state.rounds,at.entry.id,openable); return found ? reading(at,found) : null; },
      async go({markCurrent=false,open}={}) {
        const at=current(); if (!at) throw new Error('this round is no longer in the conversation on screen');
        const marked=markCurrent && at.entry.read === false; if (marked) void at.reads.set(at.entry.info.readKey,true);
        const found=opcSeenLatest.nextUnread(state.rounds,at.entry.id,openable);
        if (!found) return (marked ? '✓ Marked read · ' : '')+'All read';
        const next=await reading(at,found);
        const notice=[marked && '✓ Marked the last one read',found.wrapped && 'No more after this one: going back to the oldest unread'].filter(Boolean).join(' · ');
        if (open(next,notice) && here()) phoneJumpRound(found.entry.id);
        return '';
      }};
  }
  // @beacon[
  //   id=opc-pane@phoneClassify,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The desktop's turn roles on the phone: your messages green, final answers red (the last genuine prose before your next message or the round's end-of-turn receipt, so a wake-up round's tools never turn the reply before it orange, and a metadata row never becomes that answer), mid-round prose dim orange, tool records blue and thinking-only records quiet; labels name the actual speaker. Applies the phone's current-round/keep-open thinking rule over the same ordered rows, and lays out the window for the rounds (chat.roundItems: displayed rows with their node, star and isMeta, roundItem, plus chat.marks, in conversation order).,
  // ]
  function classify(ordered, chat) {
    const who=chat.label || 'Manager', you=chat.you || 'You';
    // Receipts end rounds (seen-latest.js): a reply before one stays final whatever the next round does first.
    const marks=[...(chat.marks?.values() || [])], ends=marks.filter(m=>m.kind === 'result').map(m=>m.seq).sort((a,b)=>a-b);
    let toolsAhead=false, end=ends.length-1;
    for (let i=ordered.length-1;i>=0;i--) {
      const row=ordered[i], event=row.event;
      for (; end >= 0 && ends[end] > event.seq; end--) toolsAhead=false;
      let kind;
      if (event.kind === 'user') { kind='m-user'; toolsAhead=false; }
      else if (row.calls.size) { kind='m-tools'; toolsAhead=true; }
      else if (prose(event)) kind=event.isMeta===true || toolsAhead || event.partial ? 'm-mid' : 'm-final';
      else kind='m-thinking-row';
      if (row.kind !== kind) { row.node.className='m-row '+kind; row.kind=kind; }
      text(row.role,kind === 'm-user' ? you : event.partial ? who+' · writing…' : who);
      // A head carrying its read circle (paintRead: text beside calls) stays shown: hidden here at every poll and shown
      // again after the reading place was kept, it threw the iPhone up the conversation by those heads' height each time.
      row.head.hidden=!['m-user','m-final','m-mid'].includes(kind) && !row.readOn;
    }
    applyThinkingMode(chat,ordered);
    chat.roundItems=[...ordered.map(({event,node})=>roundItem(event,node)),...marks].sort((a,b)=>a.seq-b.seq);
  }
  // One displayed row as the rounds read it (seen-latest.js rounds): with its node, or (phoneOutline) none, shown instead.
  // A lean row's text stops at 2000 characters: its end is the row's textEnd, unknown (null) from a server without it.
  // full: an ordinary History outline page, whose text is complete, not a lean cut. keys: every item key it carries (its
  // own and its calls'), by which the pill's notes badge places noted entries (seen-latest.js noted).
  const roundItem=(event,node,full=false)=>({seq:event.seq,kind:event.kind,uuid:event.uuid || null,time:event.time,text:event.text,
    partial:!!event.partial,calls:event.calls?.length || 0,receipt:null,turnEnd:typeof event.turnEnd === 'string' ? event.turnEnd : null,runId:null,star:event.star || null,
    ...(event.isMeta===true ? {isMeta:true} : {}),...(typeof event.originKind === 'string' ? {originKind:event.originKind} : {}),
    keys:[event.star?.key,...(Array.isArray(event.calls) ? event.calls.map(call=>call?.star?.key) : [])].filter(key=>typeof key === 'string'),node,...(node ? {} : {shown:true,
      ...(typeof event.textEnd === 'string' ? {end:event.textEnd} : typeof event.text === 'string' && event.text.length >= 2000 ? {end:full ? event.text.slice(-600) : null} : {})})});
  // Events that show no row but matter to the rounds: the receipt that ends one; what woke one (an OpenCode notice,
  // a Claude task with its run id). A tool-result carrier says nothing about rounds.
  const MARKS=new Set(['result','task','synthetic','system']);
  const markItem=event=>({seq:event.seq,kind:event.kind,uuid:event.uuid || null,time:event.time,calls:0,node:null,
    ...(event.isMeta===true ? {isMeta:true} : {}),...(typeof event.originKind === 'string' ? {originKind:event.originKind} : {}),
    text:typeof event.text === 'string' ? event.text.slice(0,2000) : '',receipt:event.receipt || null,turnEnd:typeof event.turnEnd === 'string' ? event.turnEnd : null,runId:event.runId || null});
  // A row the conversation shows: your prose, or the assistant's prose, tool calls or stored thinking.
  const visibleRow=event=>event.kind === 'user' ? prose(event) : event.kind === 'assistant' && (prose(event) || !!event.calls?.length || hasThinking(event));
  // A row's key in its chat: its native uuid where it has one (the same across a resync), else its record.
  const eventKey=(chat, event)=>event.uuid ? (event.scope || 'main')+':'+event.uuid : event.recordRef || chat.fileEpoch+':'+event.seq;
  // Answers the rows it created or repainted, for the seen tracker (trackRows).
  function applyEvents(chat, events, summaries=[]) {
    const touched=new Set();
    for (const event of [...events,...summaries.filter(update=>Array.isArray(update.calls))]) {
      // The end-of-turn receipt barrier: a call before the newest result row is not running, whatever
      // its stored status says. The row itself stays out of the conversation (as on the desktop), kept as a mark.
      if (event.kind === 'result' && Number.isInteger(event.seq)) chat.receiptSeq=Math.max(chat.receiptSeq ?? -1,event.seq);
      const key=eventKey(chat,event);
      let row=chat.rows.get(key) || [...chat.rows.values()].find(r=>r.event.recordRef && r.event.recordRef === event.recordRef);
      if (!visibleRow(event)) {
        if (row) { row.node.remove(); chat.rows.delete(row.key); }
        if ((MARKS.has(event.kind) || typeof event.turnEnd === 'string') && Number.isSafeInteger(event.seq) && (!event.scope || event.scope === 'main')) (chat.marks ||= new Map()).set(key,markItem(event));
        continue;
      }
      chat.marks?.delete(key);
      row=row || makeRow(chat,key);
      row.event=event; row.body.hidden=!prose(event); row.speak.hidden=!speakable(event);
      if (row.star) opcItemStars.paint(row.star,event.star);
      if (row.note) opcItemStars.paintNote(row.note);
      if (row.addNote) opcItemStars.paintNote(row.addNote);
      paintReply(row);
      if (row.text !== event.text || row.partial !== !!event.partial) {
        row.body.dataset.partial=String(!!event.partial);
        const source=typeof event.text === 'string' ? event.text : '';
        // OpenCode's labelled meta rows (an unknown part, a malformed tool) stay plain text, as on the desktop.
        if (event.partial) row.body.textContent=source; else opcMessageMarkdown.render(row.body,source,!(chat.reader.backend === 'opencode' && event.isMeta === true),{desk:event.kind === 'user' && event.isMeta !== true});
        row.text=event.text; row.partial=!!event.partial;
        placeReadEnd(row);  // the room goes back after a re-render replaced the prose
      }
      text(row.time,clockTime(event.time));
      toolViews(chat,row,event); thinkingViews(chat,row,event);
      place(row.node,[row.head,...(row.note ? [row.note] : []),...[...row.thinking.values()].map(b=>b.node),row.body,...[...row.calls.values()].map(c=>c.node)]);
      touched.add(row);
    }
    // The desktop reader can finish an older call through metadata alone; never
    // fetch a collapsed body just to update its status or size.
    const changed=new Set();
    for (const update of summaries) {
      if (Array.isArray(update.calls)) continue;
      const row=[...chat.rows.values()].find(row=>row.event.recordRef === update.recordRef);
      if (!row) continue;
      row.event={...row.event,calls:(row.event.calls || []).map(call=>call.id === update.id && call.block === update.block ? {...call,...update} : call)};
      changed.add(row);
    }
    for (const row of changed) { toolViews(chat,row,row.event); touched.add(row); }
    const ordered=[...chat.rows.values()].sort((a,b)=>a.event.seq-b.event.seq);
    // The live tail keeps its recent-prose window (80 by default), including the tools between its turns; a tool-only
    // tail must not evict the latest readable exchange. Nothing at or after keep goes (earlier pages Dan
    // loaded, or the window he is reading above the newest), and ⤒ First's pages keep everything read:
    // what he loaded stays while this conversation is open (only a fresh chat starts the trim again).
    const proseRows=ordered.filter(row=>prose(row.event));
    let cutoff=chat.start ? undefined : proseRows.at(-TAIL_PROSE)?.event.seq;
    if (cutoff !== undefined && chat.keep !== null) cutoff=Math.min(cutoff,chat.keep);
    for (const row of ordered) if (cutoff !== undefined && row.event.seq < cutoff) { row.node.remove(); chat.rows.delete(row.key); }
    for (const [key,mark] of chat.marks || []) if (cutoff !== undefined && mark.seq < cutoff) chat.marks.delete(key);
    if (cutoff !== undefined) chat.top=Math.max(chat.top ?? cutoff,cutoff);
    const kept=ordered.filter(row=>chat.rows.has(row.key));
    classify(kept,chat);
    place($('messages'),kept.map(row=>row.node));
    sweepDiffs();
    refreshToolRunning();
    for (const row of kept) for (const call of row.calls.values())
      if (call.node.open && (call.refresh || call.snapshot?.live && !call.snapshot.terminal)) phoneReadTool(chat,call);
    return [...touched].filter(row=>chat.rows.has(row.key));
  }
  // @beacon[
  //   id=opc-pane@phoneFirst,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=⤒ First: the desktop's toFirst on the phone. With the conversation's first row already loaded (⤒ First read down to the newest, or paged up to it) it scrolls to the top in place: nothing read, every loaded row kept. Otherwise it rebinds the conversation on screen (the Manager, or a viewed session) with a fresh chat that reads ONE page from fromSeq 0 (bounded like any page) and holds still, scrolled to the top, so the opening prompt can be copied; scrolling down past its end loads the next pages (phonePage) until the newest, where it becomes the live tail with everything loaded kept; ↓ Latest (phoneLatest) from inside that window rebinds the ordinary live tail at once.,
  // ]
  async function phoneFirst() {
    const loaded=shown();
    if (loaded?.top === 0) { $('conversation').scrollTop=0; followCheck(); thumbStrip?.reading(); return; }  // in place: a re-read would drop it all
    if (!rebindShown()) return;
    const chat=shown(); chat.start=true; chat.seek=false; state.follow=false;
    $('first').setAttribute('aria-pressed','true');
    notice('Opening the conversation’s first message…',false,'read-status');
    await phoneReadChat();
  }
  function rebindShown() {
    if (state.viewing) bindViewer();
    else if (state.target) {
      if (backendOf(state.target) === 'opencode') bindOpenCode(state.target,true);
      else bindManager(state.target,true);
    } else return false;
    return true;
  }
  // The newest message, Following (the rounds pop-up's ↓ Latest). No round's read state changes: rounds passed over
  // stay as Dan marked them (seen-latest.js).
  function phoneLatest() {
    const chat=shown();
    // A conversation read to its end has no live tail. Stay on what is loaded; do not rebind or re-read.
    if (chat?.terminal) { const n=$('conversation'); n.scrollTop=n.scrollHeight; followCheck(); return; }
    if (chat?.start && rebindShown()) { void phoneReadChat(); return; }
    const n=$('conversation'); n.scrollTop=n.scrollHeight; followCheck();
  }
  function followCheck() {
    // Near the end counts as following, except while the thumb strip drives the conversation: there only the very end
    // does (within the pixel a scroller may snap), so the poll's follow never pulls a drag back as it leaves the newest message.
    // Following again releases nothing: what Dan loaded stays while this conversation is open (applyEvents' keep).
    const n=$('conversation'), chat=shown(); state.follow=!chat?.start && n.scrollHeight-n.clientHeight-n.scrollTop<(state.stripDriving ? 2 : 32);
    offerLatest(chat);
  }
  // @beacon[
  //   id=opc-pane@phonePage,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Scrolling past either end of what is loaded reads the next batch that way, so no stretch of a long conversation is out of reach (the desktop's loadOlder/loadNewer on the phone; edgePage is the trigger). Up: the rows just above the oldest one on screen, by position (fromSeq, stepping on until they meet it), read at once but placed above only when Dan's own scroll is still (scrollStill: mid-drag or mid-fling iOS owns the position and the anchoring write was lost, throwing him up the conversation), with the reading position anchored; the live tail then keeps them (chat.keep) while the conversation stays open, Following again included. Down, after ⤒ First or a turn opened from View: the rows after the newest loaded, by position; past the conversation's last row the view becomes the live tail (that page's delta cursor), everything loaded kept. One read at a time, serialized with the poll's; rows it loads count as seen; a failed read says so and the next scroll retries.,
  // ]
  async function phonePage(direction) {
    const chat=shown();
    if (!chat || chat.paging || !chat.loaded || chat.readError || !chat.sessionRef || !chat.scopeRef) return 0;
    if (direction < 0 ? !(chat.top > 0) : !(chat.start && Number.isSafeInteger(chat.hi))) return 0;
    chat.paging=true;
    try {
      for (let i=0; chat.busy && i<400; i++) await delay(25);  // the poll's read in flight finishes first
      if (shown() !== chat || chat.busy) return 0;
      chat.busy=true;
      try {
        notice(direction < 0 ? 'Loading earlier messages…' : 'Loading later messages…',false,'read-status');
        const added=direction < 0 ? await pageEarlier(chat) : await pageLater(chat);
        if (shown() === chat) notice(chat.start ? (chat.from ? 'The turn you came from · ↓ Latest returns to the newest.' : 'First messages · ↓ Latest returns to the newest.') : '',false,'read-status');
        return added;
      } finally { chat.busy=false; }
    } catch (e) {
      if (shown() !== chat) return 0;
      if (e.outcome === 'changedBinding') await resyncChat(chat,e.message);
      else notice((direction < 0 ? 'Earlier' : 'Later')+' messages unavailable: '+e.message+' · scroll again to retry',true,'read-status');
      return 0;
    } finally { chat.paging=false; }
  }
  // One page by position, checked like the poll's pages (against `epoch`: the chat's, or a fresh first page's before the
  // swap takes it); null once the conversation on screen changed.
  async function pageAt(chat, fromSeq, epoch=chat.fileEpoch) {
    const data=await request(chat.reader.events(chat,{fromSeq,...(epoch ? {fileEpoch:epoch} : {})}),undefined,{backend:chat.reader.backend});
    if (shown() !== chat) return null;
    if (!chat.reader.same(chat,data)) throw new Error('Conversation '+(chat.viewer ? '' : 'Manager ')+'identity mismatch');
    if (epoch && data.fileEpoch !== epoch) { const e=new Error('conversation epoch changed'); e.code='stale-epoch'; e.outcome='changedBinding'; throw e; }
    if (!Array.isArray(data.events)) throw new Error('conversation rows missing');
    chat.damaged=data.rowsUnreadable===true; paintDamaged(); // the same per-read witness, on a paging read
    return data;
  }
  const PAGE_ROWS=limits.pageRows ?? 100;  // C13 can inject a smaller page; the shipped readers' bound stays 100.
  // The rows just above position `end`, read whole (a page can stop short of its bound), so the window never has a gap:
  // {from, events}; null once the conversation on screen changed. Rows that do not come back whole throw (the history
  // changed under it: no gap, never spin).
  async function batchAbove(chat, end, epoch=chat.fileEpoch) {
    const from=Math.max(0,end-PAGE_ROWS), events=[];
    let at=from;
    while (at < end) {
      const data=await pageAt(chat,at,epoch); if (!data) return null;
      const rows=data.events.filter(e=>Number.isSafeInteger(e.seq) && e.seq >= at && e.seq < end);
      if (!rows.length) break;
      events.push(...rows); at=rows.at(-1).seq+1;
    }
    if (at < end) throw new Error('the rows above did not come back whole');
    return {from,events};
  }
  // The batch just above the oldest row on screen, read whole before any of it is shown; a batch of rows that show
  // nothing (tool results) reads on to the next one. It is placed when the conversation is still (scrollStill), so the
  // anchoring write is never made mid-fling.
  async function pageEarlier(chat) {
    for (let batch=0; batch<20 && chat.top > 0; batch++) {
      const above=await batchAbove(chat,chat.top); if (!above) return 0;
      const {from,events}=above;
      if (!await scrollStill(chat)) return 0;  // placed once Dan's own scroll is still (scrollStill)
      const anchor=readingAnchor();
      if (!chat.start) chat.keep=from;  // the live tail keeps them while Dan reads up here
      chat.top=from;
      const touched=applyEvents(chat,events);
      keepAnchor(anchor); trackRows(touched,false); offerLatest(chat);
      if (touched.length) return touched.length;
    }
    return 0;
  }
  // The page after the newest row loaded (⤒ First's window); at the conversation's end the view joins the live tail.
  async function pageLater(chat) {
    const from=chat.hi+1, data=await pageAt(chat,from); if (!data) return 0;
    const events=data.events.filter(e=>Number.isSafeInteger(e.seq) && e.seq >= from);
    const anchor=readingAnchor();
    if (events.length) chat.hi=Math.max(...events.map(e=>e.seq));
    const touched=applyEvents(chat,events);
    keepAnchor(anchor); trackRows(touched,false);
    const normalized=conversationReader().normalizePage(data,{backend:chat.reader.backend,sessionRef:chat.sessionRef,scopeRef:chat.scopeRef,epoch:chat.fileEpoch||undefined,page:true,fromSeq:from});
    if (conversationReader().isTerminalHistory(normalized)) {
      Object.assign(chat,{start:false,from:undefined,delta:null,next:null,seek:false,terminal:true,keep:chat.top});
      $('first').setAttribute('aria-pressed','false');
      followCheck();
    } else if (data.status !== 'indexing' && normalized.deltaCursor && (!events.length || normalized.coverage.newerKnown === false)) {
      // The newest-row fact comes from rows ahead (the reader's newerKnown, the server's rowsAhead), never from a
      // metadata-only continuation, so the page that brings the newest row joins the live tail.
      Object.assign(chat,{start:false,from:undefined,delta:normalized.deltaCursor,next:null,seek:false,keep:chat.top});
      $('first').setAttribute('aria-pressed','false');
      followCheck();
    }
    offerLatest(chat);
    return touched.length;
  }
  // @beacon[
  //   id=opc-pane@phoneReadingAnchor,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The reading anchor keepAnchor holds: the row at the top of what is on screen of the conversation (its box clipped to the screen and, keyboard up, to the shell's frame, which the box can begin above), its first part still in view (head, a thinking block, the prose, a tool) and where they sit, relative to the box. pastThinking (a read that may bring Dan's own message, whose round fold closes every open thinking block): an open thinking block there is passed over for the next part in view, so its fold cannot take what he reads with it.,
  // ]
  // Rows placed above the anchor leave the reading position, and a thinking block folding or growing above its part in
  // the same row (a full-height one can be screens tall) moves nothing either. Anchored on an open block his own message
  // then folded, the reply Dan read under it jumped up a whole turn (Manager-Session-243, 14:08).
  function readingAnchor(pastThinking=false) {
    const box=$('conversation').getBoundingClientRect(), seen=thumbStrip?.part?.(), on=seen && seen.bottom > seen.top;
    const line=on ? seen.top : box.top, end=on ? seen.bottom : box.bottom;
    let first=null;
    for (const row of $('messages').children) {
      const r=row.getBoundingClientRect(); if (r.bottom <= line) continue;
      const parts=[...row.children].filter(n=>{ const p=n.getBoundingClientRect(); return p.height > 0 && p.bottom > line; });
      const at=node=>({node,y:node.getBoundingClientRect().top-box.top,row,rowY:r.top-box.top});
      if (!first) { first=at(parts[0] || row); if (!pastThinking) return first; }
      else if (r.top >= end) break;  // nothing after the open blocks is in view: they are what he reads
      const part=parts.find(n=>!n.matches('details.m-thinking[open]'));
      if (part) return at(part);
    }
    return first;
  }
  // Where Dan reads the conversation on screen, by its row's own key (the native uuid, the same in a resync's fresh rows):
  // readingAnchor's row and part, where they sit. Null while Following, in ⤒ First's window or with nothing on screen,
  // so such a resync starts at the newest, as before.
  function heldPlace(chat) {
    if (!chat || state.follow || chat.start) return null;
    const anchor=readingAnchor(true), row=anchor && [...chat.rows.values()].find(r=>r.node === anchor.row);
    if (!row) return null;
    return {key:row.key,seq:row.event.seq,part:anchor.node === anchor.row ? -1 : [...anchor.row.children].indexOf(anchor.node),
      kind:anchor.node.className,y:anchor.y,rowY:anchor.rowY};
  }
  // That place among the fresh rows, for keepAnchor: the same row (its part at the same index when it is the same kind of
  // part), else the first row from its old position on.
  function placedAnchor(chat, place) {
    const row=chat.rows.get(place.key) || [...chat.rows.values()].filter(r=>r.event.seq >= place.seq).sort((a,b)=>a.event.seq-b.event.seq)[0];
    if (!row) return null;
    const part=row.key === place.key && place.part >= 0 ? row.node.children[place.part] : null;
    return part?.className === place.kind ? {node:part,y:place.y,row:row.node,rowY:place.rowY} : {node:row.node,y:place.rowY,row:row.node,rowY:place.rowY};
  }
  // A fresh first page can stop below the row Dan reads (a long Manager turn is many rows): the rows between are read by
  // position before the swap, the kept messages still on screen, so his row is there when they give way. Bounded; [] when
  // it is not found (or the read fails short of a resync), null once another conversation took the screen.
  const PLACE_BATCHES=5;
  async function rowsToPlace(chat, data, place) {
    const has=events=>events.some(e=>eventKey(chat,e) === place.key), seqs=data.events.map(e=>e.seq).filter(Number.isSafeInteger);
    if (!seqs.length || has(data.events)) return [];
    const rows=[];
    try {
      for (let batch=0, end=Math.min(...seqs); batch<PLACE_BATCHES && end > 0; batch++) {
        const above=await batchAbove(chat,end,data.fileEpoch); if (!above) return null;
        rows.unshift(...above.events); end=above.from;
        if (has(above.events)) return rows;
      }
    } catch (e) { if (e.outcome === 'changedBinding') throw e; }
    return [];
  }
  // Writes only when the row actually moved: on iOS even a same-place write is computed from the page's late copy of the
  // position, so mid-scroll it would pull the view back. A part gone from its row falls back to the row.
  function keepAnchor(anchor) {
    if (!anchor) return;
    const [node,y]=anchor.node.isConnected && anchor.node.parentNode === anchor.row ? [anchor.node,anchor.y] : [anchor.row,anchor.rowY];
    if (!node.isConnected) return;
    const box=$('conversation');  // whole pixels: WebKit drops a scroll position's fraction
    const to=Math.round(box.scrollTop+node.getBoundingClientRect().top-box.getBoundingClientRect().top-y);
    if (Math.abs(to-box.scrollTop) >= 1) box.scrollTop=to;
  }
  // While Dan's own scroll is moving (a finger dragging, a fling gliding on, the wheel), iOS WebKit owns the scroll position
  // and the page only sees it late: a write then is lost or lands off, and with rows just placed above it threw him up the
  // conversation, and edgePage, still near the top, read batch after batch (Manager-Session-237). Resolves true once nothing
  // has moved the conversation for STILL_MS (a resting finger counts as still); false if another conversation took the screen.
  const STILL_MS=150;
  function scrollStill(chat) {
    return new Promise(resolve=>{
      const check=()=>{
        if (shown() !== chat) return resolve(false);
        const wait=STILL_MS-(performance.now()-state.scrollMoved);
        if (wait <= 0) resolve(true); else setTimeout(check,Math.max(16,wait));
      };
      check();
    });
  }
  // Only Dan's own scrolling pages (a touch, the wheel, keys, the thumb strip), never the page's own scroll writes;
  // a touch pushing against an end pages even where no scroll event comes.
  const EDGE_PX=480, INTENT_MS=3000;
  function edgePage() {
    const chat=shown(), n=$('conversation');
    if (!chat || chat.paging || state.view !== 'chat' || (!state.stripDriving && performance.now()-state.scrollIntent > INTENT_MS)) return;
    if (n.scrollTop < EDGE_PX && chat.top > 0) void phonePage(-1);
    else if (chat.start && n.scrollHeight-n.clientHeight-n.scrollTop < EDGE_PX) void phonePage(1);
  }
  // The rows' and rounds' seen-ness (seen-latest.js), one tracker for the conversation scroller whatever it shows; nothing
  // becomes seen while the conversation is not on the screen (the maximized text box, another view, a hidden page, the
  // rounds sheet over it). A final reply is classify's m-final (prose, settled, no tool call after it before your next
  // message or its receipt).
  function seen() {
    return state.seen || (state.seen=globalThis.opcSeenLatest?.create($('conversation'),{onChange:()=>offerLatest(shown()),
      isFinal:node=>node.classList.contains('m-final'),displayed:()=>!roundsOpen()}) ||
      {track:()=>false,quiet(){},below:()=>0,tally:()=>({count:0,final:0}),rounds:()=>NO_ROUNDS});
  }
  // @beacon[
  //   id=opc-pane@managerChat,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=D1's one condition on the phone, for the viewed session and the selected target alike: is the conversation in Chat a Manager's? opcConversationSelection.roleFactsOf decides from recorded role facts only (the server's recorded role, else the row's recorded role fields: a 📦 History copy's archived role, an OpenCode Manager's kind, the ★ list's managerView row), never the target's mere existence, a label, a Manager-looking title or a Send capability. A recorded worker stays non-Manager whatever displayRole says, and a role that cannot be told is not a Manager: no dots, nothing unread. Stars and notes are unaffected.,
  // ]
  function managerChat() { return globalThis.opcConversationSelection.roleFactsOf(state.viewing || state.target || null).isManager; }
  // The rounds' read state (marks.js round-reads) for the conversation in Chat: only a Manager conversation (managerChat),
  // watched by the first stamped item key on the page; null anywhere else, so nothing there is unread and no dot shows.
  function roundReads(chat) {
    const store=globalThis.opcMarks?.kind?.('round-reads'); if (!store) return null;
    const key=chat && managerChat() ? (chat.roundItems || []).find(item=>typeof item.star?.key === 'string')?.star.key : null;
    store.watch(key || null);
    return key && store && !store.gone?.() && (store.available || store.status?.() === 'unavailable') ? store : null;
  }
  const NO_ROUNDS=Object.freeze({above:0,below:0,total:0,streaming:false,working:false,fresh:false,first:null,rounds:[],live:null});
  // The shown conversation's rounds (seen-latest.js rounds), kept per conversation (thinkingMemory's identity, so a resync,
  // ⤒ First, ↓ Latest or a turn opened from View keeps them), with a Claude conversation's pending background tasks, so a
  // wake-up names its task by run id even from a server that sends task rows without one. History uses the same engine
  // with its archived backend's stored/inferred ends; all its rounds are seen, none under way.
  function chatRounds(chat) {
    if (!chat?.roundItems) { state.pillReads=false; return NO_ROUNDS; }
    const live=chat.reader.backend === 'claude' ? (chat.viewer ? state.viewing?.liveState : state.target?.liveState) : null, tasks=live?.background_tasks;
    const key=thinkingMemory(chat).conversation, reads=roundReads(chat);
    state.pillReads=!!reads;  // the pill counts this conversation's unread rounds (pillUnread: its Programs row takes the total)
    // A live Manager conversation reads its outline in the background as it opens, so unread rounds older than the
    // resident window count on the pill too (History reads its outline when the sheet opens).
    if (reads && chat.reader.backend !== 'history') void phoneOutline(chat,true);
    return seen().rounds(key,chat.roundItems,{epoch:chat.fileEpoch,end:!chat.start && chat.reader.backend !== 'history',history:chat.reader.backend === 'history' ? (chat.key.startsWith('opencode:') ? 'opencode' : 'claude') : null,outline:state.outlines?.get(key)?.view,
      tasks:tasks && typeof tasks === 'object' && !tasks.status ? Object.values(tasks) : [],reads});
  }
  // @beacon[
  //   id=opc-pane@phoneOutline,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The rounds sheet's whole-conversation outline through visibleRow, roundItem and markItem: live readers use lean pages up to the resident window (on past it after a position read), read in the background as a Manager conversation opens (chatRounds) so unread rounds older than the window count on the pill, and again when the sheet opens; History reads ordinary fromSeq pages through the archive's end when the sheet opens, never lean=1. Node-less items retain stored turnEnd and existing item stars, and chatRounds feeds the shared rounds engine. Retained only in the existing per-conversation outline for this page; changes no conversation row, scroll or read state. Settled (arrived, or its read ended) it lets Mark all read act. A live old server's 400 quietly leaves its loaded rounds; a failed background read waits for the next opening,
  // ]
  async function phoneOutline(chat, background=false) {
    if (!chat?.loaded || !chat.sessionRef || !chat.scopeRef || !Number.isSafeInteger(chat.top)) return;
    const hist=chat.reader.backend === 'history', key=thinkingMemory(chat).conversation, outlines=state.outlines ||= new Map();
    let o=outlines.get(key);
    if (!o || o.epoch !== chat.fileEpoch) o={epoch:chat.fileEpoch,end:0,items:[],view:null,reading:false,unsupported:false};
    outlines.delete(key); outlines.set(key,o); while (outlines.size > 8) outlines.delete(outlines.keys().next().value);
    if (o.reading || o.unsupported || hist && o.complete || background && o.failed) return;  // a failed background read waits for the sheet
    const stop=()=>hist || chat.start ? Infinity : chat.top;
    if (o.end >= stop()) { if (!o.ready) { o.ready=true; if (roundsOpen()) paintRoundsSheet(); } return; }  // nothing older than the window
    o.reading=true; let grew=false;
    try {
      while ((roundsOpen() || background) && shown() === chat && o.end < stop()) {
        const data=await request(chat.reader.events(chat,{fromSeq:o.end,...(hist ? {} : {lean:1}),...(o.epoch ? {fileEpoch:o.epoch} : {})}),undefined,{backend:chat.reader.backend});
        if (shown() !== chat || !chat.reader.same(chat,data) || data.fileEpoch !== o.epoch || !Array.isArray(data.events)) break;
        const rows=data.events.filter(e=>Number.isSafeInteger(e?.seq) && e.seq >= o.end);
        for (const event of rows) {
          const item=visibleRow(event) ? roundItem(event,null,hist) : (MARKS.has(event.kind) || typeof event.turnEnd === 'string') && (!event.scope || event.scope === 'main') ? markItem(event) : null;
          if (item) o.items.push(item);
        }
        if (rows.length) { o.end=rows.at(-1).seq+1; grew=true; }
        if (!rows.length || (data.rowsAhead ?? data.hasMore) === false) { o.complete=true; break; }  // the conversation's newest row
      }
    } catch (e) { if (e.status === 400) o.unsupported=true; else o.failed=true; }  // an old pane server has no lean pages: the loaded rounds stay
    finally {
      o.reading=false; o.ready=o.ready || o.complete || o.unsupported || o.end >= stop() || shown() !== chat; o.tried=true;
      // A new object: rounds() takes each once. An open sheet's earliest unread round may be among them (aimRounds).
      if (grew) { o.view={epoch:o.epoch,end:o.end,items:o.items.slice()}; if (roundsOpen()) state.roundsAimDue=true; if (shown()) offerLatest(shown()); }
      else if (roundsOpen()) paintRoundsSheet();
    }
  }
  // Mark all read waits for the whole conversation's rounds: the outline arrived, or its read ended (failed included).
  function outlineSettled(chat) {
    const o=chat && state.outlines?.get(thinkingMemory(chat).conversation);
    return !!o && (o.ready || o.tried && !o.reading);
  }
  // @beacon[
  //   id=opc-pane@phonePillUnread,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The Programs frame's way to the Chat pill (opcPillUnread): {key, total} for the live Manager conversation Chat shows, its pill's unread rounds once its outline has settled, so that conversation's Programs row shows exactly the pill's number (sessions.js unreadOf); null for History, a non-Manager conversation, no read state or an outline still loading. Read only.,
  // ]
  function pillUnread() {
    const chat=shown();
    if (!chat || !state.pillReads || chat.reader.backend === 'history' || !outlineSettled(chat)) return null;
    const key=conversationKey(); return key ? {key,total:state.rounds?.total || 0} : null;
  }
  // @beacon[
  //   id=opc-pane@phoneRounds,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The Rounds pill's tap (and the maximized text box's rounds pill's), always (even for one round, or none): the rounds sheet over the visible screen (seen-latest.js paintRounds over state.rounds): every round of the conversation the ledger knows (the rounds not on the page as their outline arrives: phoneOutline), oldest first, each of your messages its own row in your messages' green, then the round's reply row, and the one under way, every row previewing its message's start and end; in a Manager conversation each finished reply row's read dot in a 36 px left gutter (● unread, ○ read, one tap toggling it), an unread round marked as one unit (ringed red on a deep red ground) and the head counting the list itself (roundsHead: ↑N ●N ↓N unread rounds above, in and below the list's view, recounted as it scrolls; red while any round is unread), a tap on it bringing the first unread round into view; the round last jumped to marked ↩; opened at the earliest unread round while any is unread (both list modes), else where Dan is in the conversation (seen-latest.js placeOpening: placeRounds at 'first', else at readingPlace), else on the newest; until Dan touches the sheet an earlier unread round its outline brings is placed the same way (aimRounds). A row jumps to its message or round (phoneJumpRound; no read state changes); with an item-stars store each row has its own ☆ and the head a ★-only filter (starredRounds: only individually starred rows, plus every unread round's rows: open threads), repainted on the stores' notices; ↓ Latest is the old jump to the newest (phoneLatest); Mark all read (with a store, once the outline is in) marks every unread round read, its Undo an inline control beside the button for 10 s (no floating toast), the sheet left open for it; Close, the backdrop or Escape only close. Nothing under it moves. Repainted in place from offerLatest while open. As tall as its rows (at most m.css's cap), fitted and placed by that rule afresh at opening and at each ★ tap (fitRounds) and kept while open; a sheet kept shorter than rows that join it later grows to fit them (growRounds). Taps never move focus while the keyboard is up (wirePasteSelection) and hold the keyboard shell still (wireThumbStrip),
  // ]
  const roundsOpen=()=>$('rounds')?.hidden === false;
  // @beacon[
  //   id=opc-pane@phoneSetRounds,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Opens the existing phone Rounds sheet and shares its fit and outline placement across both pills. The unread pill retains the ordinary opening; the notes pill turns on the star filter and aims at the first listed note until the user touches the sheet.,
  // ]
  function setRounds(open, firstNote=false) {
    if (!$('rounds') || (open === roundsOpen() && !firstNote)) return;
    const panel=$('rounds-panel'), list=$('rounds-list');
    if (firstNote) state.roundsStarred=true;
    state.roundsAim=false;
    state.roundsPlace=open ? (firstNote ? 'note' : readingPlace()) : null;
    $('rounds').hidden=!open; state.roundsShown=open ? new Set() : null; panel.style.height='';
    if (open) list.replaceChildren();
    // A ☆ set anywhere (here, on the message, a rollback) repaints the open list (opcItemStars, when there is one).
    state.roundsUnsubscribe?.(); state.roundsUnsubscribe=open ? globalThis.opcItemStars?.subscribe?.(()=>{ if (roundsOpen()) paintRoundsSheet(); }) || null : null;
    offerLatest(shown());  // paints the open sheet
    if (!open) { clearTimeout(state.roundsGrow); return; }
    state.roundsTouch=false;
    void phoneOutline(shown());  // the rounds not on the page join the list as their outline arrives
    fitRounds();
  }
  // The open sheet fitted afresh, its whole list just painted anew (opening, a ★ filter tap), so nothing is under a finger:
  // as tall as its rows, at most m.css's cap, then kept while it stays open (a round arriving grows the list inside it;
  // only growRounds lets a sheet kept shorter than its rows grow); and the list's own scroll, never the page's: at the
  // earliest unread round while any is unread (in either list mode: the ★ view never hides one), else at Dan's place in
  // the conversation as the sheet opened (seen-latest.js placeOpening: placeRounds at 'first', else over
  // state.roundsPlace: the listed row nearest at or above it, else the first below, near the top with the rows after it in
  // view), else the newest. Until Dan touches the sheet, an earlier unread round its outline brings is placed the same way
  // (state.roundsAim, aimRounds).
  function fitRounds() {
    const panel=$('rounds-panel'), list=$('rounds-list');
    clearTimeout(state.roundsGrow); panel.style.height='';
    panel.style.height=Math.ceil(panel.getBoundingClientRect().height)+'px';
    if (globalThis.opcSeenLatest) opcSeenLatest.placeOpening(list,state.roundsPlace); else list.scrollTop=list.scrollHeight;
    roundsHead(); state.roundsAim=true; state.roundsAimDue=false;
  }
  // The outline's rounds read in above the open sheet (phoneOutline marks the aim due; growRounds lets the sheet grow to
  // them first): while Dan has not touched the sheet since it was placed (a finger, the wheel, a key: state.roundsAim), the
  // original target (first unread or first note) is placed as the opening would have.
  function aimRounds() {
    if (!state.roundsAimDue) return;
    state.roundsAimDue=false;
    const list=$('rounds-list');
    if (!roundsOpen() || !state.roundsAim || (state.roundsPlace !== 'note' &&
        (!state.rounds?.first || !list.querySelector('[data-state="first"]')))) return;
    globalThis.opcSeenLatest?.placeOpening?.(list,state.roundsPlace); roundsHead();
  }
  // Rows joining a sheet kept shorter than its rows (the outline's rounds read after it opened, a ★ view's few rows joined
  // by more, a round finishing): it grows to its fitted height, never shrinks; the row in view stays where it was as far
  // as the list's own scroll takes up the growth (always for the outline's rounds, which arrive above it). Never while Dan
  // touches or scrolls the sheet: it waits until the sheet has been still for STILL_MS, so nothing moves under a finger.
  function growRounds() {
    const panel=$('rounds-panel'), list=$('rounds-list'), kept=parseFloat(panel.style.height);
    if (!roundsOpen() || !kept || list.scrollHeight <= list.clientHeight+1) { aimRounds(); return; }  // not fitted yet, or every row fits
    clearTimeout(state.roundsGrow);
    if (state.roundsTouch || performance.now()-state.roundsMoved < STILL_MS) { state.roundsGrow=setTimeout(growRounds,STILL_MS); return; }
    const scroll=list.scrollTop; panel.style.height='';
    const grow=Math.max(0,Math.ceil(panel.getBoundingClientRect().height)-kept);
    panel.style.height=kept+grow+'px';
    // Its bottom stays put and its top rises: the list's scroll comes down by as much (written only when it moved).
    const to=Math.max(0,scroll-grow); if (Math.abs(list.scrollTop-to) >= 1) list.scrollTop=to;
    roundsHead(); aimRounds();
  }
  // The sheet's head counts the list itself (seen-latest.js listSummary): its unread rounds above, in and below the list's
  // view, in the pill's look (↑N ●N ↓N), recounted at each paint, at its fitting and placing, and as the list scrolls.
  function roundsHead(s=state.rounds || NO_ROUNDS) {
    const lib=globalThis.opcSeenLatest, head=$('rounds-summary'); if (!head) return;
    const said=lib?.listSummary ? lib.listSummary($('rounds-list'),s) : {text:lib ? lib.summary(s) : '',label:''};
    text(head,said.text); if (said.label) head.setAttribute('aria-label',said.label); else head.removeAttribute('aria-label');
  }
  // @beacon[
  //   id=opc-pane@phonePaintRoundsSheet,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Paints the existing phone Rounds sheet through the shared painter with independent OR'd Desk/star/note choices. Keeps existing counts placement note behavior marks and commands; the header choices are presentation only.,
  // ]
  function paintRoundsSheet() {
    const s=state.rounds || NO_ROUNDS, lib=globalThis.opcSeenLatest, store=globalThis.opcItemStars?.available ? globalThis.opcItemStars : null, only=!!store && !!state.roundsStarred;
    const chat=shown(), reads=roundReads(chat), opened=state.roundsOpened?.key === (chat && thinkingMemory(chat).conversation) ? state.roundsOpened.id : null;
    const listed=lib ? lib.paintRounds($('rounds-list'),s,{shown:state.roundsShown,jump:phoneJumpRound,stars:{store,only},desk:!!state.roundsDesk,notedOnly:!!state.roundsNoted,reads,opened,you:chat?.you || 'You',
      hold:globalThis.opcItemStars?.readWhole ? phoneRoundWhole : null,onNoteLayout:()=>{ roundsHead(); growRounds(); }}) : 0;
    $('rounds-empty').hidden=listed > 0; roundsHead(s);
    if (s.total) $('rounds-summary').dataset.unseen='true'; else delete $('rounds-summary').dataset.unseen;  // red while any round is unread
    // Mark all read: only with a store, once the whole conversation's rounds are in (its outline arrived or failed).
    const all=$('rounds-seen'); if (all) { all.hidden=!reads; all.disabled=!reads || !outlineSettled(chat) || !s.total; }
    text($('rounds-empty'),only || state.roundsDesk || state.roundsNoted ? 'No row matches these choices.' : shown()?.reader.backend === 'history' ? 'No finished round in this conversation.' : 'No finished round here yet.');
    const filter=$('rounds-starred'); if (filter) { filter.hidden=!store; filter.setAttribute('aria-pressed',String(only)); }
    $('rounds-desk')?.setAttribute('aria-pressed',String(!!state.roundsDesk));
    $('rounds-noted')?.setAttribute('aria-pressed',String(!!state.roundsNoted));
    if (state.roundsPlace === 'note' && state.roundsAim) state.roundsAimDue=true;
    growRounds();
  }
  // The ★-only filter (shown only with an item-stars store): the open list starts over with individually starred rows (and
  // every unread round, which the filter never hides), or all, in a sheet fitted afresh to them and placed again as it
  // opened, at the earliest unread round else Dan's place (fitRounds): turning ★ off after a few starred rows gives every
  // round the sheet's whole height again.
  function starredRounds(filter = 'starred') {
    const key = filter === 'desk' ? 'roundsDesk' : filter === 'noted' ? 'roundsNoted' : 'roundsStarred';
    state[key]=!state[key];
    if (!roundsOpen()) return;
    if (state.roundsPlace === 'note') state.roundsPlace=readingPlace();
    state.roundsShown=new Set(); $('rounds-list').replaceChildren(); $('rounds-panel').style.height=''; paintRoundsSheet(); fitRounds();
  }
  // A round tapped in the sheet: it closes, and phoneShowTurn shows the round's row (its final reply; without one its last
  // row; the round under way: its first reply row), or, for one of Dan's message rows (message: {seq, uuid}), that
  // message: an instant scroll from where he is; no round's read state changes; a row no longer loaded is read again
  // around its position. A maximized text box gives the conversation back first.
  function phoneJumpRound(id, message=null) {
    const s=state.rounds || NO_ROUNDS, entry=id === 'live' ? null : s.rounds.find(e=>e.id === id), at=message || (id === 'live' ? s.live : entry?.info);
    const chat=shown(), node=(id === 'live' ? s.live?.node : entry?.node) || null;
    if (id !== 'live' && chat) state.roundsOpened={key:thinkingMemory(chat).conversation,id};  // the sheet's ↩ last opened (page memory)
    setRounds(false);
    if (!chat || !at) return;
    const any=node?.isConnected ? node : [...chat.rows.values()].find(row=>row.node.isConnected)?.node, turn=any && turnAt(any);
    if (turn) void phoneShowTurn({...turn,seq:at.seq,uuid:at.uuid || null,call:null,part:null});
  }
  // @beacon[
  //   id=opc-pane@phoneRoundWhole,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=A press-and-hold on a rounds-sheet row (seen-latest.js paintRounds' hold): that message whole (Dan's, or the round's reply) in the ★ list's full-screen reader over the sheet (item-stars.js readWhole lent #m-stars: Rendered · Source, Wrap, Copy, the item's ☆, 📝 and note with ✎), the sheet left open under it exactly as it was; Close or Escape returns to it. Its text: the row on the page when it is resident, else one ordinary page of the conversation read from its position (wholeText; the lean outline cuts long text). Nothing in the conversation, the draft or the keyboard moves.,
  // ]
  function phoneRoundWhole(target) {
    const chat=shown(), stars=globalThis.opcItemStars, item=target?.item; if (!chat || !stars?.readWhole || !item) return;
    const row=[...chat.rows.values()].find(r=>item.uuid ? r.event?.uuid === item.uuid : r.event?.seq === item.seq);
    stars.readWhole({host:$('stars'),text:typeof row?.event?.text === 'string' ? row.event.text : wholeText(chat,item),star:item.star,
      entry:{role:item.role,time:item.time,seq:item.seq,uuid:item.uuid},back:'Back to the rounds list (Escape)'});
  }
  // One message's whole text read by its position (one ordinary page from its seq), checked by its uuid (else its seq in
  // the same file epoch): the rounds sheet's rows above the loaded window come from the lean outline, which cuts long text.
  async function wholeText(chat, item) {
    const data=await request(chat.reader.events(chat,{fromSeq:item.seq,...(chat.fileEpoch ? {fileEpoch:chat.fileEpoch} : {})}),undefined,{backend:chat.reader.backend});
    const event=(Array.isArray(data?.events) ? data.events : []).find(e=>item.uuid ? e?.uuid === item.uuid : e?.seq === item.seq && data.fileEpoch === chat.fileEpoch);
    if (typeof event?.text !== 'string') throw new Error('that message is not in this conversation any more');
    return event.text;
  }
  // Rows a read created or repainted. live: they came from the live tail (the delta), Following or not, so a new row (or
  // a seen row that grew) whose end is not on a displayed screen is new; everything else (the opening read, continuation
  // pages, earlier history filled in above) is born seen. Answers whether new material arrived.
  function trackRows(rows, live) {
    let arrived=false;
    for (const row of rows) arrived=seen().track(row.node,{live,version:JSON.stringify(row.event)}) || arrived;
    return arrived;
  }
  // @beacon[
  //   id=opc-pane@offerLatest,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The always-visible Rounds pill and maximized draft pill use the shared ledger's unread counts and arrival cues. readReplies supplies one message-key index for header and bottom read dots, including text beside calls; paintReads reveals their existing message header without changing tool classification. The notes badge counts noted items. Both pills open the one rounds sheet, repainted here while open; Manager eligibility, marks, arrival pulse and viewport counts stay with their existing owners.,
  // ]
  function offerLatest(chat) {
    const badge=$('latest'), rounds=state.rounds=chatRounds(chat); // also quiets the round under way's rows whose end is on screen now
    // Each finished round's read state by its reply's item key, for the ● after that reply's ☆ (paintReads).
    state.readKeys=globalThis.opcSeenLatest?.readReplies?.(rounds) || new Map();
    paintReads(chat);
    badge.hidden=!chat?.rows.size;
    if (globalThis.opcSeenLatest) opcSeenLatest.paintBadge(badge,badge.hidden ? null : rounds,'Rounds');
    // The yellow notes badge: the conversation's noted entries by place, over the same window and outline as the rounds.
    const notes=$('notes');
    if (notes && globalThis.opcSeenLatest?.paintNotes) opcSeenLatest.paintNotes(notes,badge.hidden ? null : seen().noted?.(chat.roundItems || [],
      {epoch:chat.fileEpoch,outline:state.outlines?.get(thinkingMemory(chat).conversation)?.view,notes:globalThis.opcItemStars}));
    // The maximized text box's own pill (m.css shows it only there): the same rounds counted without layout ("2 new ⋯").
    const pill=$('rounds-pill');
    if (pill) { pill.hidden=!chat?.rows.size;
      if (globalThis.opcSeenLatest) opcSeenLatest.paintBadge(pill,pill.hidden ? null : rounds,'Rounds',{compact:true}); }
    if (roundsOpen()) paintRoundsSheet();
  }
  // @beacon[
  //   id=opc-pane@phoneReadChat,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Reads the shown conversation through its exact backend reader: tail/deltas and checked resync retain keyed rows and disclosure choices, anchoring the paused row even when earlier thinking folds; Following stays at the end; that anchor is taken at the top of what is on screen and past an open thinking block there, so the round fold Dan's own message brings never moves the reply he reads. Slow/failed reads keep the messages and stay silent, the quiet catching-up line showing only once the conversation has not caught up for 30 s; a resync (or the same Manager's new generation) swaps only after a fresh page and, read above the newest, keeps the reading place: the row read, by its uuid (heldPlace; read in above that page first when it stops short, rowsToPlace), back where it was once Dan's scroll is still, not Following. First and positional paging keep the window reachable, rowsUnreadable adds only its own quiet note, OpenCode carries fresh running-call evidence, and reading never changes Send targeting.,
  // ]
  async function phoneReadChat() {
    if (state.viewing && !state.viewing.chat) return phoneResyncViewer();
    const chat=shown(); if (!chat || chat.busy || !chat.sessionRef || !chat.scopeRef || chat.start && chat.loaded) return;
    // An archived conversation never changes: once its newest page is read, only Dan's own paging reads it again.
    if (chat.reader.backend === 'history' && chat.loaded && !chat.next && !(chat.seek && chat.lo > 0)) return;
    chat.busy=true;
    const readStart=Date.now();
    const slow=setTimeout(()=>{ if (shown() === chat && chat.busy && $('messages')?.childElementCount) catchingUp(chat,readStart); },SLOW_READ_MS);
    try {
      const params={};
      if (chat.start) params.fromSeq=chat.from ?? 0;  // ⤒ First, or a turn View jumps back to (phoneShowTurn)
      else if (chat.next) params.cursor=chat.next;
      else if (chat.loaded && chat.seek && chat.lo > 0) {
        params.fromSeq=Math.max(0,chat.lo-100); chat.earlierEnd=chat.lo;
      }
      else if (chat.delta) params.cursor=chat.delta;
      if (chat.fileEpoch) params.fileEpoch=chat.fileEpoch;
      // The live tail: the delta, and the continuation pages of a delta that had more.
      const fromTail=!chat.start && params.fromSeq === undefined && params.cursor !== undefined &&
        (params.cursor === chat.delta || (chat.tailChain && params.cursor === chat.next));
      const data=await request(chat.reader.events(chat,params),undefined,{backend:chat.reader.backend});
      if (shown() !== chat) return;
      if (!chat.reader.same(chat,data)) throw new Error('Conversation '+(chat.viewer ? '' : 'Manager ')+'identity mismatch');
      if (chat.fileEpoch && data.fileEpoch !== chat.fileEpoch) { await resyncChat(chat,'conversation epoch changed'); return; }
      if (!Array.isArray(data.events)) throw new Error('conversation rows missing');
      chat.readError=null;
      // A resync's kept messages give way only now, and Dan's reading place with them: the row he reads (read in above this
      // page first if it stops short of it), once his own scroll is still, goes back where it was, not Following.
      let place=null, earlier=[];
      if (chat.swap) {
        if (heldPlace(chat.prior)) {
          earlier=await rowsToPlace(chat,data,heldPlace(chat.prior));
          if (!earlier || !await scrollStill(chat)) return;
          place=heldPlace(chat.prior);  // where he is now: he may have scrolled meanwhile
        }
        stripLog?.record('resync-swap',undefined,{held:!!place,earlier:earlier.length});
        chat.swap=false; chat.prior=null; clearConversation();
        if (place) state.follow=false;
      }
      // This read's own damage witness: an ordinary page or an old host clears the note, a failed read leaves it.
      chat.damaged=data.rowsUnreadable===true; paintDamaged();
      if (chat.viewer) {
        state.viewing.busy=chat.reader.backend === 'opencode' ? (typeof data.busy === 'boolean' ? data.busy : null) : data.liveState ? busy(data.liveState) : null;
        state.viewing.busyAt=Number.isFinite(data.observedAt)?data.observedAt*1000:Date.now();
        if (chat.reader.backend !== 'opencode') { state.viewing.liveState=data.liveState || null; if (Number.isSafeInteger(data.generation)) state.viewing.generation=data.generation; }
        renderViewerState();
      } else if (chat.reader.backend === 'claude') rememberContext(chat.executionId,data.contextReadout);
      if(chat.reader.backend==='opencode')chat.runningCalls=Array.isArray(data.runningCalls)?data.runningCalls:null;
      chat.fileEpoch=data.fileEpoch; chat.sessionRef=data.sessionRef; chat.scopeRef=data.scopeRef;
      if (chat.reader.backend !== 'opencode') chat.targetRef=typeof data.targetRef === 'string' && data.targetRef ? data.targetRef : null; // Read Aloud's context path
      const pageFacts=conversationReader().normalizePage(data,{backend:chat.reader.backend,sessionRef:data.sessionRef,scopeRef:data.scopeRef,epoch:data.fileEpoch,page:true});
      if (conversationReader().isTerminalHistory(pageFacts)) { chat.terminal=true; chat.start=false; chat.delta=null; chat.next=null; }
      else { chat.delta=data.deltaCursor || chat.delta; chat.next=data.hasMore && !chat.start ? data.nextCursor : null; }
      chat.tailChain=fromTail && !!chat.next;
      const scroll=$('conversation'), top=scroll.scrollTop, anchor=!state.follow && !chat.start ? readingAnchor(true) : null;
      const events=earlier.length ? [...earlier,...data.events] : data.events, positions=events.map(e=>e.seq).filter(Number.isSafeInteger);
      if (positions.length) { chat.top=Math.min(chat.top ?? Infinity,...positions); chat.hi=Math.max(chat.hi ?? -1,...positions); }
      // Read above the newest, the window holds still, and what it holds stays while the conversation is open.
      if (!state.follow && !chat.start && chat.keep === null && chat.top !== null) chat.keep=chat.top;
      const touched=applyEvents(chat,[...events,...(data.eventUpdates || [])],data.summaryUpdates || []);
      const previousLo=chat.lo;
      if (positions.length) chat.lo=Math.min(chat.lo ?? Infinity,...positions);
      // An earlier read need only reach the tail already seen, not scan it again.
      if (chat.earlierEnd !== null && positions.length && Math.max(...positions) >= chat.earlierEnd-1) {
        chat.next=null; chat.earlierEnd=null;
      }
      const kinds=new Set([...chat.rows.values()].filter(r=>prose(r.event)).map(r=>r.event.kind));
      chat.seek=!chat.start && !(kinds.has('user') && kinds.has('assistant')) && (chat.lo === null || chat.lo > 0) &&
        !(chat.lo === null && !data.hasMore && data.status === 'complete');
      // The opening page is read once; an index still being built is read again on the next poll.
      chat.loaded=!chat.start || chat.rows.size > 0 || data.status !== 'indexing';
      if (chat.start) scroll.scrollTop=0; else if (state.follow) scroll.scrollTop=scroll.scrollHeight;
      else { if (scroll.scrollTop !== top) scroll.scrollTop=top; keepAnchor(anchor || place && placedAnchor(chat,place)); }  // no write mid-fling unless something moved
      if (place) stripLog?.record('resync-place',undefined,{found:chat.rows.has(place.key)});
      const arrived=trackRows(touched,fromTail);
      offerLatest(chat);
      for (const pill of [$('latest'),$('rounds-pill')]) if (arrived && pill?.dataset?.unseen) opcSeenLatest.pulseBadge(pill);
      caughtUp();
      notice(chat.start && chat.rows.size ? (chat.from ? 'The turn you came from · ↓ Latest returns to the newest.' : 'First messages · ↓ Latest returns to the newest.') : chat.seek ? 'Looking for the latest conversation before tool activity…' : data.status === 'indexing' ? 'Loading conversation…' :
        chat.rows.size ? '' : 'No prose messages in this conversation yet.',false,'read-status');
      // Keep the cold path quick, including a tail made entirely of tools. Yield between pages.
      const progressed=chat.lo !== previousLo || (chat.next && chat.next !== params.cursor) ||
        (params.fromSeq === undefined && (data.events.length || data.eventUpdates?.length));
      if (progressed && (chat.next || (chat.seek && chat.lo > 0))) setTimeout(()=>phoneReadChat(),0);
    } catch (e) {
      if (shown() !== chat) return;
      chat.readError=e.message;refreshToolRunning();
      if (e.outcome === 'changedBinding') await resyncChat(chat,e.message);
      // Slow or unanswered (a 5xx, a timed-out request, the network): the messages on screen stay, silently until
      // the conversation has not caught up for CATCHING_UP_SHOW_MS. A refusal or a page that failed its checks
      // (another execution, missing rows) says why, as before.
      else if ($('messages')?.childElementCount && ((Number.isInteger(e.status) && e.status >= 500) || ['AbortError','TypeError'].includes(e.name)))
        catchingUp(chat,readStart);
      else notice('Conversation unavailable: '+e.message+' · retrying',true,'read-status');
    } finally { clearTimeout(slow); chat.busy=false; }
  }
  function resyncChat(chat, reason) { return chat.viewer ? phoneResyncViewer(reason) : resync(reason); }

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
  //   comment=Budgets finished phone Sends to 512 KiB and at most 50 whole records on load and save; quota recovery frees finished records oldest first and retries the write once. Unresolved or unreadable records and any ACK still needing draft handling are never pruned; drafts and Last original are untouched.,
  // ]
  function prunePhoneJournals({all=false,keep=null}={}) {
    const finished=[];
    for (let i=0;i<localStorage.length;i++) {
      const key=localStorage.key(i); if (!key?.startsWith(KEYS.send)) continue;
      const raw=read(key); let op;
      try { op=JSON.parse(raw); } catch (_) { continue; }
      if (journalValid(op,key) && ['settled','refused','released'].includes(op.state) &&
          !(op.receipt?.acknowledged && !op.handledAck) && !op.uncleared) finished.push({key,raw,op,at:op.createdAt});
    }
    finished.sort((a,b)=>b.op.createdAt-a.op.createdAt || a.key.localeCompare(b.key));
    const held=finished.find(entry=>entry.key===keep);
    let used=held?2*(held.key.length+held.raw.length):0,count=held?1:0;
    const expired=finished.filter(entry=>{
      if(entry.key===keep) return false;
      used+=2*(entry.key.length+entry.raw.length);count++;
      return all || count>50 || used>512*1024;
    }).reverse();
    for (const {key,raw,op} of expired) {
      if (read(key) !== raw) continue; // Another tab's newer, possibly unresolved record wins.
      localStorage.removeItem(key); state.journals.delete(op.messageUuid);
    }
  }
  function saveJournal(op) {
    const key=KEYS.send+op.messageUuid, raw=read(key), prior=raw ? JSON.parse(raw) : null;
    prunePhoneJournals({keep:key}); // Never remove the same UUID's checked disposition while updating it.
    // Phone storage is per UUID, not a desktop generation slot. A stale receipt or catch
    // retains the checked disposition recorded by another same-origin tab for this UUID.
    if (prior?.state === 'released') Object.assign(op,{state:'released',releasedAt:prior.releasedAt});
    if (prior?.handledAck) op.handledAck=true;
    // The in-memory record leads the durable one: a local save failure after a real ACK (Leg 9) leaves the settled
    // evidence, its receipt, in memory so the delivery is never reclassified as an uncertain reply.
    state.journals.set(op.messageUuid,op);
    write(key,JSON.stringify(op));
    prunePhoneJournals({keep:key});
  }
  function restoreJournals() {
    try {
      for (let i=0;i<localStorage.length;i++) {
        const key=localStorage.key(i); if (!key?.startsWith(KEYS.send)) continue;
        const raw=read(key);
        try {
          const op=JSON.parse(raw); if (!journalValid(op,key)) throw new Error('invalid record');
          state.journals.set(op.messageUuid,op);
        } catch (_) { state.badJournals.set(key,raw); }
      }
      prunePhoneJournals();
    } catch (e) { notice('Phone journal could not be read: '+e.message+' · a new Send must still save its journal.',true); }
    renderJournals();
  }
  function pending(t) {
    return [...state.journals.values()].find(op=>op.target.executionId === t?.executionId && !['settled','refused','released'].includes(op.state));
  }
  async function releaseSend(messageUuid) {
    let op=state.journals.get(messageUuid); if (!op || ['settled','refused','released'].includes(op.state)) return;
    if (!await opcStatusToast.confirmHeldSend({identity:'Claude · '+op.target.title+' · '+op.target.executionId+
        ' / g'+op.target.generation+' · message '+op.messageUuid,reason:op.note || 'Delivery receipt unresolved.'})) return;
    restoreJournals(); // Include another tab's evidence/disposition observed while the explanation was open.
    op=state.journals.get(messageUuid) || op;
    const updated={...op,state:'released',releasedAt:Date.now(),note:'Local hold released after checking; never resent. Original and receipts retained; host work is not cancelled.'};
    try { saveJournal(updated); notice(updated.note); renderJournals(); }
    catch (e) { notice('Release not saved: '+e.message+' · draft retained',true); }
  }

  // ---- First-class OpenCode Managers: the shared device journal (static/opencode-manager.js) owns the durable
  // records; this page owns the target, draft and draft-clearing rules. Keys are backend/target/operation qualified.
  const OC_PREFIX=NS+'manager:opencode:';
  // The phone's read of the shared journal: one unreadable record is set aside (shown raw by ocBadRecords) and never
  // hides or holds a valid operation; the shared client's own strict entries() stays the protocol authority.
  function ocEntries(kind, target=null) {
    if (!ocApi) return [];
    const out=[];
    for (let i=0;i<localStorage.length;i++) {
      const key=localStorage.key(i); if (!key?.startsWith(OC_PREFIX)) continue;
      let rec; try { rec=JSON.parse(read(key)); } catch (_) { continue; }
      if (!rec?.operationId || !rec.intent || !['send','control','launch'].includes(rec.kind)) continue;
      if (kind && rec.kind !== kind) continue;
      if (target && !ocApi.same(rec.intent.target,target)) continue;
      out.push(rec);
    }
    return out.sort((a,b)=>(a.createdAt || 0)-(b.createdAt || 0));
  }
  function ocPending(t) {
    const sid=mid(t) || (OC_SID.test(state.selected || '') ? state.selected : null); if (!ocApi || !sid) return null;
    // Match the backend-qualified target id, not a witness that may not be read yet on reload: an unresolved Send
    // must hold its own target from the first paint.
    return ocEntries('send').find(r=>r.intent?.target?.sessionId === sid && !r.notSent && !r.releasedAt &&
      !ocApi.acknowledged(r) && r.receipt?.state !== 'failed') || null;
  }
  // Every unreadable shared record in raw copyable form: shown and set aside, never a Send hold.
  function ocBadRecords() {
    const out=[];
    if (!ocApi) return out;
    for (let i=0;i<localStorage.length;i++) {
      const key=localStorage.key(i); if (!key?.startsWith(OC_PREFIX)) continue;
      const raw=read(key);
      try {
        const rec=JSON.parse(raw);
        if (!rec?.operationId || !rec.intent || !['send','control','launch'].includes(rec.kind) ||
            (rec.kind !== 'launch' && !ocApi.valid(rec.intent.target))) throw new Error('invalid record');
      } catch (_) { out.push([key,raw]); }
    }
    return out;
  }
  function ocSendNote(record) {
    const r=record.receipt, status=r?.state, ack=ocApi.acknowledged(record);
    if (record.notSent) return 'Not sent before transport: '+record.notSent.reason+' · draft and original retained.';
    if (record.releasedAt) return 'Released after checking; never resent. Original retained.';
    if (record.error && record.phase === 'uncertain' && !r) return 'This Send could not be prepared or posted: '+record.error+' Original retained.';
    if (r?.state === 'conflict') return 'OpenCode admitted this operation with different target/body evidence; not acknowledged. Check the conversation; original retained.';
    if (r?.state === 'failed') return 'OpenCode refused this operation'+(r.detail ? ': '+r.detail : '')+'; original retained.';
    if (r?.state === 'prepared') return 'The pane holds this intent; no native Send evidence yet. Checking this operation only; never resending.';
    if (ack) return record.uncleared ? 'Delivered (exact native receipt); this phone could not clear the draft: '+record.uncleared.reason+' · Send asks before sending these words again.' :
      status === 'pending' ? 'Durably pending in the Manager’s inbox; it is taken at its next step boundary.' : 'Delivered (exact native receipt).';
    if (r?.state === 'uncertain') return (r.detail || 'Receipt uncertain')+' · checking this operation only, never resending.';
    return 'Accepted by the pane; waiting for exact native evidence (this operation only).';
  }
  // The one rule for clearing an OpenCode Send's draft: exact native evidence, the unchanged same backend target and
  // witness, the same page's draft revision (or an exact restored draft after a reload), and the persisted draft still
  // holding that exact original. A delayed ACK for another target can satisfy none of it.
  // @beacon[
  //   id=opc-pane@ocDraftClearable,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one rule for clearing an OpenCode Send's phone draft: exact native evidence (the shared journal's acknowledged receipt), the unchanged same backend target witness, the same page's draft revision or an exact restored draft after reload, and a persisted draft still holding that exact original. A delayed ACK for another target satisfies none of it.,
  // ]
  function ocDraftClearable(record, snap={}) {
    const target=record?.intent?.target;
    if (!ocApi || !record || !target || record.releasedAt || !ocApi.acknowledged(record)) return false;
    if (snap.selected !== target.sessionId || mid(snap.currentTarget) !== target.sessionId ||
        snap.currentTarget?.witness !== target.witness) return false;
    if (snap.draftValue !== record.intent.original) return false;
    const saved=snap.saved;
    if (!saved || (saved.target ?? saved.executionId) !== snap.selected || saved.text !== record.intent.original) return false;
    if (record.savedDraftToken && (saved.revisionToken !== record.savedDraftToken || saved.writer !== record.page)) return false;
    if (record.selectionMarker && (snap.selectionMarker !== record.selectionMarker || snap.storedSelectionMarker !== record.selectionMarker)) return false;
    const restored=record.page !== snap.page;
    if (restored) {
      // A reload may clear only the exact boot-restored draft, not edited text, not an away-and-back selection, and not
      // a different tab's draft. Boot captures the restored text, owner and the revision/epoch it was restored with.
      const boot=snap.boot;
      if (!boot || boot.text !== snap.draftValue || boot.owner !== snap.selected ||
          (boot.ownerToken && boot.ownerToken !== selectionToken(snap.selected)) ||
          (saved.owner && saved.owner !== snap.selected) ||
          (saved.selectionEpoch != null && Number.isSafeInteger(saved.selectionEpoch) && saved.selectionEpoch !== snap.selectionEpoch) ||
          boot.draftRevision !== snap.draftRevision || boot.selectionRevision !== snap.selectionRevision ||
          (Number.isSafeInteger(boot.selectionEpoch) && boot.selectionEpoch !== snap.selectionEpoch) ||
          (Number.isSafeInteger(record.selectionEpoch) && record.selectionEpoch !== snap.selectionEpoch) ||
          (Number.isSafeInteger(saved.draftRevision) && saved.draftRevision !== boot.draftRevision)) return false;
      return true;
    }
    // Same page: the exact Send witness (revision + epoch + unchanged text) is required.
    if (record.page !== snap.page || record.selectionRevision !== snap.selectionRevision ||
        record.draftRevision !== snap.draftRevision) return false;
    if (Number.isSafeInteger(record.selectionEpoch) && record.selectionEpoch !== snap.selectionEpoch) return false;
    return true;
  }
  // @beacon[
  //   id=opc-pane@phoneApplyOcReceipt,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Exact OpenCode evidence clears only its unchanged same-target draft (an origin-bound Send's draft by id, whatever is selected) or exact restored phone draft. A draft whose words changed after Send stays on its chip and is not described as cleared; that rule is drafts.sent's, shared with the Claude receipt. A clear that fails for storage marks the record delivered-but-uncleared (delivered with its clear failure, never text retained; a later Send of those exact words asks, and the next save or reload retries). A checked release retires this operation's UI progress too: a late poll keeps its stored receipt without clearing words or replacing newer Send status. Normal waiting/pending/delivered-with-clear stays quiet; current failures and sent-but-kept outcomes remain visible.,
  // ]
  function phoneApplyOcReceipt(record,{quiet=false}={}) {
    if (record.releasedAt) { renderJournals(); return record; } // Shared poll/execute already retained its exact evidence.
    const ack=ocApi.acknowledged(record), target=record.intent?.target, r=record.receipt;
    let note=ocSendNote(record);
    let updated=record;
    // Routine (no toast): waiting for evidence, pending in the inbox, delivered. Stops and doubts are Dan's to see.
    let routine=!record.notSent && !record.releasedAt && !(record.error && record.phase === 'uncertain' && !r) && !['conflict','failed','uncertain'].includes(r?.state);
    if (ack && !record.notSent && !record.releasedAt && !record.handledAck && target) {
      if (target.sessionId === state.selected) sendCue?.delivered();
      let saved=null; try { saved=JSON.parse(read(KEYS.draft) || 'null'); } catch (_) {}
      let text=note;
      if (drafts && record.draftId) {
        // The draft it sent, by id: the same Manager and witness, and that draft unchanged since the Send.
        // An origin-bound Send's draft clears by its own identity, whatever is selected now.
        const same=record.origin || (state.selected === target.sessionId && mid(state.target) === target.sessionId && state.target?.witness === target.witness);
        const storageFailuresBefore=(state.storageFailures || []).length, probe={failure:null};
        let uncleared=null;
        if (same && clearSent(record.draftId,record.draftRev,record.intent.original,record.draftWitness,probe)) text+=' Unchanged draft cleared; original retained in the journal.';
        else if (probe.failure && CLEAR_FAILURES.has(probe.failure)) {
          // Delivered, and this phone could not clear the draft (Leg 9, the OpenCode sibling): never "text retained";
          // a later Send of exactly those words asks first, and the next successful save or reload retries the clear.
          const reason=clearFailureReason(probe,storageFailuresBefore);
          uncleared={reason,at:Date.now()};
          text+=' Delivered to '+(target.title || 'its Manager')+'; this phone could not clear the draft: '+reason+
            '. Send asks before sending these words again; the next successful save or reload clears them.';
          drafts.mark(record.draftId,'sent');
          composerProblem('Delivered to '+(target.title || 'its Manager')+' · this phone could not clear the draft: '+reason+
            ' · Send asks before sending these words again.',record.draftId,'delivery');
          routine=false;
        }
        else { text+=' Draft/Manager changed; text retained.'; drafts.clearLive(record.draftId); routine=false; }
        if (uncleared) record={...record,uncleared};
      } else if (ocDraftClearable(record,{currentTarget:state.target,selected:state.selected,page:state.page,
          selectionRevision:state.selectionRevision,draftRevision:state.draftRevision,draftValue:$('draft').value,
          selectionEpoch:state.selectionEpoch,selectionMarker:state.selectionMarker,storedSelectionMarker:read(KEYS.selectionMarker),boot:state.bootDraft,saved})) {
        try {
          saveDraft(''); $('draft').value=''; state.draftRevision++; fitDraft();
          text+=' Unchanged draft cleared; original retained in the journal.';
        } catch (e) { text+=' Draft could not be saved as cleared: '+e.message+'; text retained.'; routine=false; }
      } else { text+=' Draft/Manager changed; text retained.'; routine=false; }
      updated=ocApi.save({...record,handledAck:true,note:text});
      note=text;
    } else if (record.note !== note) {
      updated=ocApi.save({...record,note});
    }
    if (drafts && record.draftId && (record.notSent || ['conflict','failed'].includes(record.receipt?.state))) drafts.mark(record.draftId,'failed',note);
    if (!quiet || ack) {
      const failure=!!record.notSent || ['conflict','failed'].includes(record.receipt?.state);
      if (target?.sessionId === state.selected) notice(note,failure,'status',routine);
      else if (ack) notice((record.intent?.target?.sessionId || 'An OpenCode Manager')+': '+note,failure,'status',routine);
    }
    renderJournals();
    return updated;
  }
  async function releaseOcSend(operationId) {
    const rec=ocEntries('send').find(r=>r.operationId === operationId); if (!rec) return;
    if (!await opcStatusToast.confirmHeldSend({identity:'OpenCode · '+rec.intent.target.sessionId+' · operation '+rec.operationId+
        (rec.nativeId ? ' · message '+rec.nativeId : ''),reason:rec.error || rec.receipt?.detail || rec.receipt?.state || 'Delivery receipt unresolved.'})) return;
    try {
      ocApi.release(rec);
      if (state.sending?.operationId === rec.operationId) { state.sending=false; wakeSendWaiters(); }
      notice('Local hold released after checking; never resent. Original and receipts retained; host work is not cancelled.'); renderJournals();
    }
    catch (e) { notice('Release not saved: '+e.message+' · draft retained',true); }
  }
  async function pollOpenCodeReceipts() {
    if (!ocApi) return;
    for (const rec of ocEntries('send')) {
      if (rec.notSent || rec.releasedAt || rec.handledAck || state.receiptBusy.has('oc:'+rec.operationId)) continue;
      if (ocApi.acknowledged(rec)) { try { phoneApplyOcReceipt(rec,{quiet:true}); } catch (e) { rec.note='Receipt observation unavailable: '+e.message+' · same operation only, never resend'; } continue; }
      if (['failed','conflict'].includes(rec.receipt?.state)) continue;
      state.receiptBusy.add('oc:'+rec.operationId);
      try { phoneApplyOcReceipt(await ocApi.poll(rec),{quiet:true}); }
      catch (e) { rec.note='Receipt observation unavailable: '+e.message+' · same operation only, never resend'; }
      finally { state.receiptBusy.delete('oc:'+rec.operationId); }
    }
  }
  // A short diagnostic fingerprint, not a receipt witness or a security hash. UTF-8 bytes, including replacement of lone surrogates.
  function phoneCopyFingerprint(text) {
    const bytes=new TextEncoder().encode(text); let hash=0x811c9dc5;
    for (const byte of bytes) hash=Math.imul(hash^byte,0x01000193)>>>0;
    return {chars:text.length,utf8Bytes:bytes.length,hash:'fnv1a32:'+hash.toString(16).padStart(8,'0')};
  }
  // JSON.parse on WebKit does not always name a position. This syntax-only walk locates it without exposing its error message.
  function phoneJsonErrorPosition(raw) {
    let at=0;
    const fail=()=>{throw at;}, space=()=>{while (/[ \t\r\n]/.test(raw[at] || '\0')) at++;};
    function string() {
      if (raw[at++] !== '"') { at--; fail(); }
      while (at<raw.length) {
        const code=raw.charCodeAt(at), char=raw[at++];
        if (char === '"') return;
        if (code<32) { at--; fail(); }
        if (char === '\\') {
          const escape=raw[at++];
          if (escape === 'u') { for (let i=0;i<4;i++,at++) if (!/[a-fA-F0-9]/.test(raw[at] || ' ')) fail(); }
          else if (!escape || !'"\\/bfnrt'.includes(escape)) { at=Math.min(at-1,raw.length); fail(); }
        }
      }
      at=raw.length; fail();
    }
    function value() {
      space(); const char=raw[at];
      if (char === '"') return string();
      if (char === '{' || char === '[') {
        const object=char === '{', end=object ? '}' : ']'; at++; space();
        if (raw[at] === end) { at++; return; }
        for (;;) {
          if (object) { string(); space(); if (raw[at] !== ':') fail(); at++; }
          value(); space();
          if (raw[at] === end) { at++; return; }
          if (raw[at] !== ',') fail(); at++; space();
        }
      }
      for (const word of ['true','false','null']) if (char === word[0]) {
        for (const letter of word) { if (raw[at] !== letter) fail(); at++; } return;
      }
      const number=raw.slice(at).match(/^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/);
      if (!number) fail(); at+=number[0].length;
    }
    try { value(); space(); if (at !== raw.length) fail(); } catch (position) { return typeof position === 'number' ? position : null; }
    return null;
  }
  // @beacon[
  //   id=opc-pane@phoneJournalReport,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Read-only investigation copy of an unreadable phone or OpenCode record: exact existing detector verdict and field checks plus typed identity state and receipt facts. Message and unknown values become UTF-8 size shape and short fingerprints; malformed JSON gets a structure-only error excerpt. Never changes validation storage holds or drafts and never copies credentials or raw message text.,
  // ]
  function phoneJournalReport(kind, key, raw) {
    raw=String(raw ?? '');
    const phone=kind === 'phone Send', type=value=>value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value;
    const measuredStrings=new Map();
    const shape=value=>{
      if (value === undefined) return {type:'missing'};
      if (typeof value === 'string' && measuredStrings.has(value)) return measuredStrings.get(value);
      const text=typeof value === 'string' ? value : JSON.stringify(value);
      const answer={type:type(value),...phoneCopyFingerprint(text),...(Array.isArray(value) ? {items:value.length} :
        value && typeof value === 'object' ? {fields:Object.keys(value).length} : {})};
      if (typeof value === 'string') measuredStrings.set(value,answer);
      return answer;
    };
    const enums=new Set(['host','claude','opencode','Manager','send','control','launch','pending','uncertain','accepted','settled','refused','released',
      'preparing','prepared','executing','observed','not-sent','receipt-missing','delivered','acknowledged','withheld','cancelled','complete','applied','failed','conflict']);
    const meta=value=>{
      if (value === null || typeof value === 'boolean' || typeof value === 'number' && Number.isFinite(value)) return value;
      if (typeof value === 'string' && (enums.has(value) || UUID.test(value) && value.length===36 ||
          /^cc-[a-f0-9-]{36}$/i.test(value) || /^ses_[A-Za-z0-9]{8,64}$/.test(value))) return value;
      return shape(value);
    };
    const project=(value,fields)=>Object.fromEntries(fields.filter(field=>value && Object.hasOwn(value,field)).map(field=>
      [field,['targetRef','title'].includes(field) ? shape(value[field]) : meta(value[field])]));
    const result={report:'Send record investigation v1',family:phone ? 'phone Send' : 'OpenCode Manager',record:phoneCopyFingerprint(raw)};
    // A malformed storage key is evidence too, not a reason to copy an arbitrary string.
    result.key=/^pane_m_v1:(?:send:[a-f0-9-]{36}|manager:opencode:(?:send|control|launch):(?:ses_[A-Za-z0-9]{8,64}|new):[a-f0-9-]{36})$/i.test(key) ? key : shape(key);
    let op;
    try { op=JSON.parse(raw); }
    catch (_) {
      const position=phoneJsonErrorPosition(raw), start=Math.max(0,(position ?? 0)-96), end=Math.min(raw.length,start+192);
      // All words/digits and non-structural punctuation are masked, including keys, credentials and message text.
      const excerpt=raw.slice(start,end).replace(/[^{}\[\]":, \t\r\n]/g,'·');
      result.parse={valid:false,position,positionUnit:'UTF-16 offset',excerptStart:start,excerpt,
        excerptPolicy:'Structure only; all other characters are masked.'};
      result.omitted='Raw text and parser error wording omitted; they can contain message text or credentials.';
      return {text:JSON.stringify(result,null,2),data:result};
    }
    result.parse={valid:true};
    const body=phone ? op : op?.intent, target=body?.target, witness=phone ? op?.witness : op;
    result.schemaVersion=meta(body?.schemaVersion);
    result.target=project(target,['schemaVersion','backend','source','role','uuid','executionId','generation','targetRef','sessionId','witness','title']);
    for (const field of phone ? ['messageUuid','createdAt','state'] : ['operationId','kind','nativeId','createdAt','phase','state'])
      result[field]=meta(op?.[field]);
    result.witness=project(witness,['page','executionId','selectionRevision','draftRevision','origin','draftId','draftRev','selected','sessionId','selectionEpoch']);
    const original=body?.original, submitted=body?.submitted, strings=typeof original === 'string' && typeof submitted === 'string';
    result.messages={original:shape(original),submitted:shape(submitted),originalEqualsSubmitted:strings ? original === submitted : null,
      submittedEqualsOriginalTrim:strings ? submitted === original.trim() : null};
    result.receipt=project(op?.receipt,['durable','acknowledged','started','completed','queued','delivered','cancelled','uncertain','withheld','status','state']);
    result.disposition=project(op,['steer','handledAck','notSent','releasedAt','opening','handledLaunch','adopted','receiptMissingAt']);
    const version=phone ? witness?.draftWitness : op?.draftWitness;
    if (version) {
      result.draftVersion={container:shape(version),value:shape(version.value)};
      if (typeof version.value === 'string') try {
        const draft=JSON.parse(version.value);
        result.draftVersion.valueJsonValid=true;
        if (draft && typeof draft === 'object') {
          result.draftVersion.contents=Object.fromEntries(['base','text','original','parked'].filter(field=>Object.hasOwn(draft,field)).map(field=>[field,shape(draft[field])]));
          result.draftVersion.currentEqualsOriginal=typeof draft.text === 'string' && typeof original === 'string' ? draft.text === original : null;
        } else result.draftVersion.valueShape=shape(draft);
      } catch (_) { result.draftVersion.valueJsonValid=false; }
    }
    const checks=phone ? {
      schemaVersion:op?.schemaVersion === 1,'target.source':target?.source === 'host','target.role':target?.role === 'Manager',
      'target.uuid':UUID.test(target?.uuid),'target.executionId':!!target && target.executionId === 'cc-'+target.uuid,
      'target.generation':Number.isSafeInteger(target?.generation) && target.generation>0,
      'target.targetRef':typeof target?.targetRef === 'string' && !!target.targetRef,
      messageUuid:UUID.test(op?.messageUuid),key:key === KEYS.send+op?.messageUuid,
      original:typeof original === 'string',submitted:typeof submitted === 'string',
      'submitted === original.trim()':strings && submitted === original.trim(),'submitted nonempty':!!submitted,
      createdAt:Number.isFinite(op?.createdAt),'witness.page':typeof witness?.page === 'string',
      'witness.selectionRevision':Number.isSafeInteger(witness?.selectionRevision),'witness.draftRevision':Number.isSafeInteger(witness?.draftRevision),
      'witness.executionId':!!witness && !!target && witness.executionId === target.executionId,
      state:['pending','uncertain','accepted','settled','refused','released'].includes(op?.state)
    } : {
      operationId:!!op?.operationId,intent:!!body,kind:['send','control','launch'].includes(op?.kind),
      'intent.target':op?.kind === 'launch' || !!ocApi?.valid(target)
    };
    result.validation={validator:phone ? 'journalValid' : 'ocBadRecords set-aside checks',
      valid:phone ? !!journalValid(op,key) : Object.values(checks).every(Boolean),checks};
    const bulk=[];
    const fieldName=name=>/^[\w.]{1,80}$/.test(name) ? name : 'field '+phoneCopyFingerprint(name).hash;
    function fields(value,path='',depth=0) {
      if (!value || typeof value !== 'object') return;
      for (const [field,child] of Object.entries(value)) {
        const name=path ? path+'.'+field : field;
        if (depth<2 && ['target','witness','intent','receipt'].includes(field) && child && typeof child === 'object') fields(child,name,depth+1);
        else bulk.push({field:fieldName(name),...shape(child)});
      }
    }
    fields(op); bulk.sort((a,b)=>b.utf8Bytes-a.utf8Bytes);
    result.bulk=bulk.slice(0,8); result.otherFields= Math.max(0,bulk.length-result.bulk.length);
    result.omitted='Message text, titles, opaque references, unknown values and credentials omitted; sizes, shapes and hashes describe the largest fields. Full raw text remains a separate local view, not a Copy choice.';
    return {text:JSON.stringify(result,null,2),data:result};
  }
  // @beacon[
  //   id=opc-pane@renderJournals,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Repaint existing Send holds without changing their rules. Set-aside records keep stable disclosures and compact Copy summaries. A fully settled acknowledged handled phone record alone offers deliberate confirmed Dismiss through dismissBadJournal, and its line reads as old delivered history (oldRecordLine), dimmed, not as a failure; unresolved records never do and keep the Unreadable wording. Full raw text remains local only and no display action sends.,
  // ]
  function renderJournals() {
    for (const wake of replySendWaiters) wake(); replySendWaiters.clear();
    // Send is locked from the press until that Send's outcome is known (its exact ACK, a refusal, a failure before the
    // POST) or Dan releases it through the immediately accessible explanation beside Send; a reload
    // restores the same lock from the journal. Each backend/target holds only its own Send. R&S is a Send too: it shares
    // this hold (so it never pays for a Refine whose Send would only be refused); its Refine alone never holds anything.
    const ocPendingTarget=(backendOf(state.target) === 'opencode' || OC_SID.test(state.selected || '')) ? state.target : null;
    const ocHeld=ocPendingTarget ? ocPending(ocPendingTarget) : null, claudeHeld=pending(state.target);
    $('send').disabled=$('ras-refine').disabled=$('ras-break').disabled=$('structure-send').disabled=!!state.sending || !!claudeHeld || !!ocHeld;
    renderOlder();
    // The box shows the same Send on its way until its acknowledgement; a busy Manager's queued steer has already arrived
    // where it waits (its delivered cue lit), a Send the host withheld or cannot vouch for is on its way no more (its status
    // says so), and an OpenCode conflict is an error the toast shows instead.
    const queued=op=>op.steer && op.receipt?.queued && !op.receipt.uncertain && op.receipt.status !== 'uncertain' && !op.receipt.cancelled;
    sendCue?.sending(state.sending || (!!claudeHeld && !queued(claudeHeld) && !undeliveredReceipt(claudeHeld.receipt)) || (!!ocHeld && ocHeld.receipt?.state !== 'conflict'));
    const releases=$('release'); releases.replaceChildren();
    for (const op of state.journals.values()) {
      if (op.target.executionId === state.selected && !['settled','refused','released'].includes(op.state)) {
        const button=document.createElement('button'); button.type='button'; button.textContent='Release held Send…';
        button.setAttribute('aria-haspopup','dialog'); button.title='Message '+op.messageUuid+' · '+(op.note || 'Delivery receipt unresolved.');
        button.addEventListener('click',()=>void releaseSend(op.messageUuid)); releases.append(button);
      }
    }
    if (ocApi && (backendOf(state.target) === 'opencode' || OC_SID.test(state.selected || ''))) for (const rec of ocEntries('send').filter(r=>r.intent?.target?.sessionId === (mid(state.target) || state.selected))) {
      if (rec.notSent || rec.releasedAt || ocApi.acknowledged(rec) || rec.receipt?.state === 'failed') continue;
      const button=document.createElement('button'); button.type='button'; button.textContent='Release held Send…';
      button.setAttribute('aria-haspopup','dialog'); button.title='OpenCode operation '+rec.operationId+' · '+(rec.error || rec.receipt?.state || 'Receipt unresolved.');
      button.addEventListener('click',()=>void releaseOcSend(rec.operationId)); releases.append(button);
    }
    const unreadable=$('unreadable'), existing=new Map([...unreadable.children].map(node=>[node.dataset.recordKey,node])), kept=new Set();
    const records=[...[...state.badJournals].map(([key,raw])=>['phone Send',key,raw]),...ocBadRecords().map(([key,raw])=>['OpenCode Manager',key,raw])];
    for (const [kind,key,raw] of records) {
      const id=JSON.stringify([kind,key]); kept.add(id);
      let details=existing.get(id);
      if (!details) {
        details=document.createElement('details'); details.dataset.recordKey=id; details.setAttribute('data-opc-no-handles','');
        const summary=document.createElement('summary'), label=document.createElement('span'), text=document.createElement('textarea'),
          full=document.createElement('details'), fullLabel=document.createElement('summary'), rawText=document.createElement('textarea');
        label.className='m-record-label';
        text.readOnly=true; text.rows=12; text.className='m-record-summary'; text.setAttribute('aria-label','Small investigation summary: '+key);
        fullLabel.textContent='Full raw record (local only; larger; not copied)';
        rawText.readOnly=true; rawText.rows=12; rawText.className='m-record-raw'; rawText.setAttribute('aria-label','Full unreadable '+kind+' record: '+key);
        full.append(fullLabel,rawText);
        const copy=globalThis.opcStatusToast?.copyControl(()=>text.value,document);
        if (copy) { const button=copy.element.querySelector('button'); button.textContent='Copy summary'; button.title='Copy the small investigation summary; message text and credentials are omitted'; }
        summary.append(label); if (copy) summary.append(copy.element);
        details.append(summary,text,full); unreadable.append(details);
      }
      const text=details.querySelector('.m-record-summary'), rawText=details.querySelector('.m-record-raw'), value=raw ?? '';
      if (rawText.value !== value || !text.value) { rawText.value=value; text.value=phoneJournalReport(kind,key,value).text; }
      // A finished, delivered record an earlier page version wrote in a shape this one does not read (the 11-20 bound
      // Send's witness, J8MXLL Leg 6) is history, not a failure: it says so, quietly, beside its Dismiss.
      const finished=kind === 'phone Send' && dismissibleBadJournal(key,value), label=details.querySelector('.m-record-label');
      const wording=finished ? oldRecordLine(key,value) : 'Unreadable '+kind+' record set aside (does not hold Send): '+key;
      if (label && label.textContent !== wording) label.textContent=wording;
      details.dataset.finished=String(finished);
      let dismiss=details.querySelector('.m-record-dismiss');
      if (finished) {
        if (!dismiss) {
          dismiss=document.createElement('button'); dismiss.type='button'; dismiss.className='m-record-dismiss'; dismiss.textContent='Dismiss';
          dismiss.title='Delete this finished acknowledged record from this browser; nothing is resent';
          dismiss.addEventListener('click',event=>{ event.preventDefault(); event.stopPropagation(); dismissBadJournal(key,rawText.value); });
          details.querySelector('summary').append(dismiss);
        }
      } else dismiss?.remove();
    }
    for (const [id,node] of existing) if (!kept.has(id)) node.remove();
  }
  function oldRecordLine(key,raw) {
    let at=null; try { at=JSON.parse(raw)?.createdAt; } catch (_) { /* dismissible records parse */ }
    const day=Number.isFinite(at) ? ' ('+new Date(at).toLocaleDateString([], {month:'short',day:'numeric'})+')' : '';
    return 'Old record of a message already delivered'+day+', kept aside: an earlier version of this page wrote it in a form this one '+
      'does not read. Nothing is pending and it holds no Send; Dismiss removes it. '+key;
  }
  function dismissibleBadJournal(key,raw) {
    try {
      if (read(key) !== raw) return false;
      const op=JSON.parse(raw), known=state.journals.get(op.messageUuid);
      const finished=value=>value?.state === 'settled' && value.receipt?.durable === true &&
        value.receipt.acknowledged === true && value.handledAck === true;
      return UUID.test(op.messageUuid) && key === KEYS.send+op.messageUuid && finished(op) && (!known || finished(known));
    } catch (_) { return false; }
  }
  // @beacon[
  //   id=opc-pane@dismissBadJournal,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Dan may deliberately confirm deletion of one exact set-aside phone record that is settled acknowledged durable and already handled. Rechecks the same bytes and finished state after confirmation; pending uncertain changed unreadable and unhandled records stay. Deletes no draft and invokes no Send or receipt operation.,
  // ]
  function dismissBadJournal(key,raw) {
    if (!dismissibleBadJournal(key,raw) || read(key) !== raw) return;
    if (!confirm('Dismiss this finished, acknowledged Send record from this browser? Nothing will be resent.')) return;
    try {
      if (read(key) !== raw || !dismissibleBadJournal(key,raw)) { renderJournals(); return; }
      localStorage.removeItem(key);
      if (read(key) !== null) throw new Error('The finished record could not be removed');
      const op=JSON.parse(raw);
      state.badJournals.delete(key); state.journals.delete(op.messageUuid); renderJournals();
    } catch (error) { composerProblem('Could not dismiss the finished record: '+error.message); notice(error.message,true); }
  }
  // @beacon[
  //   id=opc-pane@phoneApplyReceipt,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Matches durable host identity UUID original and submitted evidence with the current stored disposition. Exact ACK and safe queued steer keep their existing draft-clear rules; edits and released late evidence stay. An exact ACK whose local cleanup fails for storage marks the record delivered-but-uncleared: delivered with its clear failure and inline problem, never text retained, retried at the next save or reload, and a later Send of those exact words asks before any second POST. Withheld or uncertain replies retain the existing hold and never resend.,
  // ]
  function phoneApplyReceipt(op, data) {
    // A deliberate release may have landed while this read was in flight. An uncleared marker set in memory (a
    // local save that failed after the delivery, Leg 9) survives the storage readback, like any checked disposition.
    const prior=state.journals.get(op.messageUuid) || op;
    const key=KEYS.send+prior.messageUuid, raw=read(key);
    if (raw) { const saved=JSON.parse(raw); if (journalValid(saved,key)) op={...saved,...(prior.uncleared && !saved.uncleared ? {uncleared:prior.uncleared} : {})}; }
    else op=prior;
    envelope(data,op.target);
    const r=data.receipt;
    if (!r) { op.note='Receipt not found yet; querying this UUID only, never resending.'; saveJournal(op); return; }
    if (r.execution_id !== op.target.executionId || r.generation !== op.target.generation || r.message_uuid !== op.messageUuid ||
        r.original !== op.original || r.submitted !== op.submitted || r.durable !== true)
      throw new Error('Exact receipt mismatch; never clear or resend');
    const receipt={durable:true,...Object.fromEntries(['acknowledged','started','completed','queued','delivered','cancelled','uncertain','withheld'].map(k=>[k,r[k] === true])),status:r.status};
    const queued=op.steer && receipt.queued && !receipt.uncertain && r.status !== 'uncertain' && !receipt.cancelled;
    const released=op.state === 'released', undelivered=!released && undeliveredReceipt(receipt);
    op.receipt=receipt;
    if (!released) op.state=receipt.acknowledged || receipt.completed || receipt.cancelled ? 'settled' : 'accepted';
    // Settled without delivery evidence (cancelled, completed with no ACK) or released: the draft's → mark goes.
    if (drafts && op.witness?.draftId && op.state !== 'accepted' && !(receipt.acknowledged || (op.steer && receipt.queued))) drafts.clearLive(op.witness.draftId);
    op.note=released ? 'Released; receipt observed, never resent.' : receipt.acknowledged ? 'Delivered (exact replay ACK).' :
      receipt.cancelled ? 'Cancelled before delivery; text retained, never resent.' :
      undelivered === 'withheld' ? 'Not delivered: the host withheld it, so nothing reached the Manager; never resent. Release held Send…, then send it again.' :
      undelivered ? 'May not have reached the Manager: the host cannot tell; never resent. Check the conversation; if it is not there, Release held Send…, then send it again.' :
      queued ? 'Queued for the busy Manager at its next tool step.' :
      receipt.completed ? 'Completed; no exact ACK, text retained.' : 'Durably accepted; awaiting exact replay ACK.';
    // Routine (no toast): accepted and waiting, queued, delivered. A stop, an uncertain receipt or a kept draft is Dan's to see;
    // the host's withheld or uncertain answer is an error (⋯ red).
    let routine=!undelivered && !released && !receipt.cancelled && !receipt.uncertain && r.status !== 'uncertain' && (receipt.acknowledged || queued || !receipt.completed);
    saveJournal(op);
    if (!released && (receipt.acknowledged || queued) && !op.handledAck) {
      if (op.target.executionId === state.selected) sendCue?.delivered();
      const restored=op.witness.page !== state.page;
      const same=state.selected === op.target.executionId && $('draft').value === op.original &&
        (restored || unchanged(op.witness,op.original));
      if (drafts && op.witness.draftId) {
        // The draft it sent, by id (its own revision is stored, so a reload changes nothing): same Manager, that draft unchanged.
        // An origin-bound Send's draft clears by its own identity, whatever is selected now.
        const storageFailuresBefore=(state.storageFailures || []).length, probe={failure:null};
        if ((op.witness.origin || state.selected === op.target.executionId) && clearSent(op.witness.draftId,op.witness.draftRev,op.original,op.witness.draftWitness,probe))
          op.note+=' Unchanged draft cleared; original retained in the journal.';
        else if (probe.failure && CLEAR_FAILURES.has(probe.failure)) {
          // Delivered, and this phone could not clear the draft (Leg 9). Never "text retained": the message went, the
          // words still stand, and a later Send of exactly them asks first. The next successful save or reload retries.
          const reason=clearFailureReason(probe,storageFailuresBefore);
          op.uncleared={reason,at:Date.now()};
          op.note+=' Delivered to '+op.target.title+'; this phone could not clear the draft: '+reason+
            '. Send asks before sending these words again; the next successful save or reload clears them.';
          drafts.mark(op.witness.draftId,'sent');
          composerProblem('Delivered to '+op.target.title+' · this phone could not clear the draft: '+reason+
            ' · Send asks before sending these words again.',op.witness.draftId,'delivery');
          routine=false;
        }
        else { op.note+=' Draft/Manager changed; text retained.'; drafts.clearLive(op.witness.draftId); routine=false; }
      } else if (same) {
        // Do not clobber changed persisted text from another phone tab either.
        const saved=JSON.parse(read(KEYS.draft) || 'null');
        if (saved?.executionId === state.selected && saved.text === op.original) {
          saveDraft(''); $('draft').value=''; state.draftRevision++; fitDraft();
          op.note+=' Unchanged draft cleared; original retained in the journal.';
        } else { op.note+=' Stored draft differs; text retained.'; routine=false; }
      } else { op.note+=' Draft/Manager changed; text retained.'; routine=false; }
      op.handledAck=true; saveJournal(op);
      // The inline problem stays while the delivered draft remains uncleared (Leg 9); only a successful clear, retry
      // or changed words end it.
      if (!op.uncleared) composerProblem(null,op.witness?.draftId ?? null,null);
    }
    if (op.target.executionId === state.selected) notice(op.note,!!undelivered,'status',routine);
    renderJournals();
  }
  // The host's own answer that a Send did not, or may not, reach the Manager (item 108): 'withheld' when it wrote nothing to
  // it (a host crash or a storage failure stopped it; it is never sent later), 'uncertain' when it may have arrived and the
  // host cannot tell. Read from the host's receipt; neither is ever resent, and the hold stays until Release held Send….
  function undeliveredReceipt(receipt) {
    return !receipt || receipt.acknowledged || receipt.completed || receipt.cancelled ? '' :
      receipt.withheld ? 'withheld' : receipt.status === 'uncertain' ? 'uncertain' : '';
  }
  async function pollReceipts() {
    for (const op of state.journals.values()) {
      if ((op.state === 'settled' && !(op.receipt?.acknowledged && !op.handledAck)) || ['refused','released'].includes(op.state) || state.receiptBusy.has(op.messageUuid)) continue;
      state.receiptBusy.add(op.messageUuid);
      try { phoneApplyReceipt(op,await request('/api/claude/receipt?'+query(op.target,{messageUuid:op.messageUuid}))); }
      catch (e) {
        op.note='Receipt observation unavailable: '+e.message+' · same UUID only, never resend';
        try { saveJournal(op); } catch (_) { /* Preserve the existing durable record and visible words. */ }
      }
      finally { state.receiptBusy.delete(op.messageUuid); }
    }
    await pollOpenCodeReceipts();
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
    notice('Reconnecting to '+t.title+'…',false,'status',true);
    let record;
    try { record=await request('/api/claude/reconnect',identity(t),{budget:null}); }
    catch (e) {
      if (!REFUSED.has(e.status)) await phoneLoadManagers(); // Lost reconnect is not a Send. Rediscover; no automatic reconnect/Send retry.
      throw e;
    }
    guard(witness,original);
    if (record.executionId !== t.executionId || record.uuid !== t.uuid || record.role !== 'Manager' || record.previousGeneration !== t.generation ||
        !Number.isSafeInteger(record.generation) || record.generation < t.generation || typeof record.targetRef !== 'string' || !record.targetRef)
      throw new Error('Reconnect identity/generation mismatch; message not sent');
    return awaitReady({...t,...record,source:'host',capabilities:{...t.capabilities,...record.capabilities}},witness,original,'Connecting to '+t.title);
  }
  // Observes the Send's Manager until its native input is ready: after a reconnect, or while a
  // Manager is still starting (a fresh ＋ New Manager). An edit or another Manager cancels the Send.
  async function awaitReady(live, witness, original, label) {
    for (;;) {
      guard(witness,original);
      try {
        const data=envelope(await request('/api/claude/state?'+query(live)),live);
        guard(witness,original);
        live={...live,lifecycle:data.lifecycle,capabilities:data.capabilities,liveState:data.liveState};
        // Ready: the selection takes its new generation; a bound Send to another Manager leaves the selection alone.
        if (writable(live)) { if (state.selected === live.executionId) { state.target=live; renderState(data); state.nextList=0; } return live; }
        notice(label+' · '+(data.lifecycle || 'waiting for native readiness')+' · edit or choose another Manager to cancel this Send',false,'status',true);
      } catch (e) {
        guard(witness,original);
        if (REFUSED.has(e.status)) throw e;
        notice(label+': '+e.message+' · observing, no message sent');
      }
      await delay(2000);
    }
  }
  // @beacon[
  //   id=opc-pane@phoneSend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Ordinary phone Send keeps its existing waits authority checks and one journaled POST. Both wait and native journal witnesses name this Send destination even while another Manager is selected. A Send of exactly delivered-but-uncleared words asks once before any second POST (Yes is the only re-send). An exact ACK followed by a failed local receipt save stays delivered with its save failure and keeps querying the same UUID never uncertain. OpenCode retains its adapter and receipts release and draft clearing retain their existing owners. Existing stops also paint the inline composer problem; no dispatch rule changes.,
  // ]
  async function phoneSend(chained=false, id=drafts ? drafts.activeId() : null, automatic=false, origin=null, replyCurrent=null) {
    // An origin (RA&S's Refine, Reply's chain at → Send) binds this Send to the Manager its job began on: a later selection
    // never retargets or stops it, and it waits for a Send in flight or unresolved there, as Reply's automatic Send does.
    const bound=!!(origin && drafts), waits=automatic || bound;
    if (replySends.has(id)) return;
    if (waits) replySends.add(id);
    try {
    // Its Manager: the selection's own fresh row while that conversation is still selected (a reconnect may have moved its
    // generation), else the Manager it began on.
    const home=()=>!bound ? state.target : state.selected === mid(origin) && mid(state.target) === mid(origin) &&
      (!origin.witness || origin.witness === state.target.witness) ? state.target : origin;
    if (waits) {
      const original=draftText(id), witness=frozenIntent(id,bound,mid(home())); let announced=false;
      try {
        restoreJournals();
        for (;;) {
          guard(witness,original,replyCurrent);
          const t=home(), prior=backendOf(t) === 'opencode' ? ocPending(t) : pending(t);
          if (!state.sending && !prior) break;
          if (!announced) {
            const note=automatic ? 'Reply waiting for the earlier Send; it sends automatically once that settles.' :
              'Refined; waiting for the earlier Send, then it sends by itself to '+(t?.title || 'its Manager')+'.';
            drafts?.mark(id,'refined',note); notice(draftWho(id)+note,false,'status',true); announced=true;
          }
          // No new poll or elapsed cutoff: the existing Send finally/receipt render wakes us, even with Reply closed.
          await new Promise(wake=>replySendWaiters.add(wake));
        }
      } catch (e) { const refused=automatic || replyCurrent ? 'Reply not sent: ' : 'Refine & Send: not sent: '; drafts?.mark(id,'failed',refused+e.message); composerProblem(refused+e.message,id); notice(draftWho(id)+refused+e.message,true); return { reason: e.message }; }
    }
    // The selected Manager (state.target), or a bound Send's own: a viewed session never receives Send, and never stops one either.
    if (!drafts || id === drafts.activeId()) $('draft').classList.remove('m-refined');
    // One POST at a time, never a silent drop (Leg 18): a Send that finds another Send's POST still in flight waits for
    // it to settle and then goes, on its own draft, to its own Manager.
    if (state.sending) {
      notice(draftWho(id)+'Waiting for the earlier Send; this one goes by itself once it settles.',false,'status',true);
      try {
        while (state.sending) await new Promise(wake=>sendWaiters.add(wake));
      } catch (e) { return sendStopped('Send wait failed: '+e.message); }
    }
    let t=home();
    if (backendOf(t) === 'opencode') return await openCodeSend(id,bound ? t : null,replyCurrent);
    if (!registered(t)) return sendStopped('Choose a listed Manager; draft kept.');
    const original=draftText(id) ?? '', submitted=original.trim(); if (!submitted) return sendStopped('Nothing to send.',false);
    restoreJournals();
    const prior=pending(t);
    if (prior) { const reason='Earlier Send '+prior.messageUuid.slice(0,8)+' was unresolved; check its receipt before sending again.';
      composerProblem(reason,id);
      notice(draftWho(id)+reason,true); if (chained) drafts?.mark(id,'failed',reason); await pollReceipts(); return { reason }; }
    // Dan's rule (Leg 9): nothing already sent goes anywhere twice unless he plainly asks. An ordinary Send of exactly
    // the delivered words of this same draft — a delivery this phone could not clear — asks once, on screen; Yes sends
    // a new message with a new UUID, No or dismissing sends nothing. Nothing is remembered: every tap asks again.
    if (!await resendAsked(id,original)) return { reason:'already delivered; ask again to re-send', alreadyDelivered:true };
    const witness=frozenIntent(id,bound,mid(t)); let op, posted=false;
    state.sending=true; renderState();
    try {
      if (reconnectable(t)) t=await reconnect(t,witness,original);
      const data=await stateThroughGap(t,()=>guard(witness,original,replyCurrent));
      guard(witness,original,replyCurrent);
      if (data.source !== 'host' || data.role !== 'Manager') throw new Error('Host Manager authority missing');
      t={...t,lifecycle:data.lifecycle,capabilities:data.capabilities,liveState:data.liveState};
      if (!writable(t) && data.lifecycle === 'pending') t=await awaitReady(t,witness,original,'Waiting for '+t.title+' to be ready');
      if (!writable(t)) throw new Error(t.reconnectBlocked || 'Manager native input is not ready; draft kept');
      const recoveryNote=retainOriginal(original), messageUuid=crypto.randomUUID();
      if (read(KEYS.send+messageUuid) !== null) throw new Error('Message UUID already has a journal; nothing sent');
      op={schemaVersion:1,target:{...identity(t),source:'host',role:'Manager',uuid:t.uuid,title:t.title},
        messageUuid,original,submitted,createdAt:Date.now(),state:'pending',witness,
        ...(busy(t.liveState) ? {steer:true} : {})};
      saveJournal(op);
      // No await between the durable readback, final input witness and the sole POST.
      guard(witness,original,replyCurrent); drafts?.mark(id,'sending'); renderJournals();
      const reply=await request('/api/claude/send',{...identity(t),messageUuid,original,submitted,...(op.steer ? {steer:true} : {})},{onTransport:()=>{ posted=true; }});
      phoneApplyReceipt(op,reply);
      if (recoveryNote) notice($('status').textContent+' '+recoveryNote,true);
      if (t.liveState?.settings_unverified && !t.liveState?.settings_mismatch) notice($('status').textContent+' · settings unverified (Send still goes through)');
      const receipt=reply.receipt;
      if (!receipt?.acknowledged && receipt?.cancelled) return { reason: 'the host reports this message was cancelled before delivery' };
      if (!receipt || !receipt.acknowledged && (receipt.uncertain || receipt.status === 'uncertain' || receipt.withheld || (receipt.completed && !(op.steer && receipt.queued))))
        return { reason: 'the host did not confirm delivery of message '+messageUuid.slice(0,8), uncertain: true };
    } catch (e) {
      if (op) {
        // The settled in-memory record with its exact ACK (the receipt-apply write failed after the delivery, Leg 9)
        // is the evidence: the delivery is never reclassified as an uncertain reply, and the same UUID keeps being
        // queried while its journal save is retried at each poll.
        const live=state.journals.get(op.messageUuid) || op;
        const delivered=!!posted && live?.receipt?.acknowledged === true && live.state === 'settled' && !live.releasedAt;
        op=live;
        try { const key=KEYS.send+op.messageUuid,saved=JSON.parse(read(key) || 'null'); if (journalValid(saved,key) && !delivered) op=saved; } catch (_) { /* Keep the local record if recovery cannot be read. */ }
        if (delivered) {
          op.notSent=false;
          op.note='Delivered (exact replay ACK) to '+op.target.title+'; this phone could not save the receipt: '+e.message+
            ' · querying this UUID only, never resending';
          if (drafts && op.witness?.draftId && draftText(op.witness.draftId) === op.original) {
            // The delivered words are still standing: the re-send question protects them until the save and clear land.
            op.uncleared={reason:'the receipt could not be saved locally: '+e.message,at:Date.now()};
            drafts.mark(op.witness.draftId,'sent');
            composerProblem(op.note,op.witness.draftId,'delivery');
          }
          try { saveJournal(op); } catch (_) { /* The evidence stays in memory; the next poll retries the save. */ }
          renderJournals();
          notice(draftWho(id)+op.note,true);
          return { reason:'delivered; the receipt could not be saved locally: '+e.message, delivered:true };
        }
        op.notSent=!posted;
        if (op.state !== 'released') {
          op.state=!posted || REFUSED.has(e.status) ? 'refused' : 'uncertain';
          op.note=(posted ? (op.state === 'refused' ? 'Host refused: ' : 'Reply uncertain; querying same UUID only, never resending: ') : 'Not posted: ')+e.message;
        } else op.note+=' Latest reply: '+e.message;
        try { saveJournal(op); } catch (_) { /* Visible draft and any existing journal stay intact. */ }
      }
      // An uncertain reply stays → (its receipt decides); anything else is a stop on this draft.
      if (op?.state !== 'uncertain') drafts?.mark(id,'failed',op?.note || 'Not sent: '+e.message);
      notice(draftWho(id)+(op?.note || 'Not sent: '+e.message)+' · draft kept',true);
      composerProblem((op?.note || 'Not sent: '+e.message)+' · draft kept',id);
      if (!posted && RESYNC.has(e.code)) await resync(e.message);
      return { reason: e.message, uncertain: posted && !REFUSED.has(e.status) };
    } finally { state.sending=false; wakeSendWaiters(); renderState(); }
    } finally { if (waits) replySends.delete(id); }
  }

  // @beacon[
  //   id=opc-pane@phoneOpenCodeSend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone OpenCode Send validates the exact target and draft before its one journal and execute. Bound authority and the explicit Reply choice guard stay in place. A Send of exactly delivered-but-uncleared words asks once before any second POST. An execute acknowledged before a failed local receipt save stays delivered with its save failure and keeps checking the same operation never uncertain. Existing catch reasons also paint the inline problem; checked release receipts draft clearing and dispatch remain unchanged.,
  // ]
  async function openCodeSend(id=drafts ? drafts.activeId() : null, origin=null, replyCurrent=null) {
    const original=draftText(id) ?? '', submitted=original.trim();
    if (!submitted) return sendStopped('Nothing to send.',false);
    if (!ocApi) return sendStopped('OpenCode Manager support is not loaded on this page; reload it. Draft kept.');
    // origin: phoneSend's bound Send (RA&S, Reply's automatic Send) to the OpenCode Manager its job began on; no selection
    // is checked or changed for it.
    let t=origin || state.target;
    if (backendOf(t) !== 'opencode' || !t.sessionId) return sendStopped('Choose a listed Manager; draft kept.');
    restoreJournals();
    const prior=ocPending(t);
    if (prior) { const reason='The earlier OpenCode Send was unresolved; check its receipt before sending again.';
      notice(draftWho(id)+reason,true); await pollOpenCodeReceipts(); return { reason }; }
    // Dan's rule (Leg 9), the OpenCode sibling: an ordinary Send of exactly the delivered words of this same draft —
    // a delivery this phone could not clear — asks once, on screen; Yes sends a new operation, No or dismissing
    // sends nothing. Nothing is remembered: every tap asks again.
    if (!await resendAsked(id,original)) return { reason:'already delivered; ask again to re-send', alreadyDelivered:true };
    const revision=state.selectionRevision, page=state.page, draftRevision=state.draftRevision, rev=draftRev(id),
      selectionEpoch=state.selectionEpoch, selected=state.selected, witnessBefore=t?.witness;
    let savedDraftToken=null;
    // The saved draft (KEYS.draft) is the box's; a draft sent from the background has its own stored record instead.
    if (!drafts || id === drafts.activeId()) try { saveDraft(original); savedDraftToken=JSON.parse(read(KEYS.draft)).revisionToken; } catch (_) { /* journal still retains the full original; no draft clear */ }
    const flight={operationId:null}; state.sending=flight; renderState();
    let record=null, posted=false;
    try {
      // Revalidate immediately before the durable intent: a changed Manager, selection epoch, draft revision or text
      // cancels before anything is stored; a changed creation/directory witness is a changed target, never adopted.
      const data=await ocApi.request('manager?'+new URLSearchParams({id:t.sessionId}));
      const moved=()=>replyCurrent && !replyCurrent() ||
        !origin && (revision !== state.selectionRevision || state.selected !== selected || state.selectionEpoch !== selectionEpoch);
      if (moved()) throw new Error('Manager changed; message not sent, draft kept');
      if (!draftSame(id,rev,original) || (!drafts && state.draftRevision !== draftRevision)) throw new Error('Text changed; message not sent, draft kept');
      if (!ocApi.valid(data.target) || data.target.sessionId !== t.sessionId || data.capabilities?.send !== true)
        throw new Error('OpenCode Manager authority missing; message not sent, draft kept');
      if (witnessBefore && data.target.witness !== witnessBefore)
        throw new Error('OpenCode Manager creation/directory witness changed; this is a different target, not sent');
      t={...t,...data,backend:'opencode',sessionId:t.sessionId,target:undefined,witness:data.target.witness,
        busy:typeof data.busy === 'boolean' ? data.busy : null,busyAt:Number.isFinite(data.observedAt) ? data.observedAt*1000 : Date.now(),
        capabilities:data.capabilities,context:data.context || null};
      delete t.target;
      if (!origin || state.selected === t.sessionId) { state.target=t; renderState(data); rememberOpenCodeTarget(data.target); }
      const recoveryNote=retainOriginal(original);
      const local={page:state.page,selectionRevision:revision,draftRevision,selected,
        selectionEpoch,selectionMarker:state.selectionMarker,savedDraftToken,backend:'opencode',sessionId:t.sessionId,witness:t.witness,
        ...(drafts ? {draftId:id,draftRev:rev,draftWitness:drafts.witnessOf?.(id) || null} : {}),...(origin && drafts ? {origin:true} : {})};
      record=await ocApi.begin('send',{target:ocTarget(t),original,submitted,delivery:'steer'},local);
      flight.operationId=record.operationId;
      // No await between the persisted intent's readback and the single execute request.
      if (moved() || (!drafts && state.draftRevision !== draftRevision) || !draftSame(id,rev,original) ||
          (!origin && witnessBefore && state.target?.witness !== witnessBefore)) {
        ocApi.notSent(record,'Manager or text changed before POST');
        return sendStopped('Manager or text changed before sending; draft kept.');
      }
      drafts?.mark(id,'sending'); renderJournals(); posted=true; // execute owns the actual transport witness
      const result=await ocApi.execute(record); // one upstream POST; a lost reply is polled, never reposted
      record=result; // the catch reads execute's own receipt as its delivery evidence (Leg 9)
      if (result.releasedAt) return; // The journal retained late evidence; no old page/draft progress owns the UI now.
      const applied=phoneApplyOcReceipt(result);
      if (ocApi.acknowledged(result) && !applied?.uncleared) composerProblem(null,id,null);
      if (recoveryNote) notice($('status').textContent+' '+recoveryNote,true);
      if (result.notSent) return { reason: result.notSent.reason };
      if (['failed','conflict','uncertain'].includes(result.receipt?.state) || !result.receipt && result.phase === 'uncertain')
        return { reason: result.error || result.receipt?.detail || 'OpenCode did not confirm delivery', uncertain: true };
    } catch (e) {
      // The OpenCode sibling of phoneSend's catch (Leg 9): an execute whose native receipt already acknowledged the
      // delivery is never reclassified as an uncertain reply when the local journal write fails after it. The same
      // operation keeps being checked; nothing is re-POSTed.
      const delivered=!!posted && !!record && !record.releasedAt && ocApi.acknowledged(record);
      const held=delivered && drafts && record.draftId && draftText(record.draftId) === record.intent?.original;
      const note=delivered ? 'Delivered (exact native receipt) to '+(t.title || 'its Manager')+'; this phone could not save the receipt: '+e.message+' · checking this operation only, never resending'
        : (posted ? 'Reply uncertain; checking this operation only, never resending: ' : 'Not sent: ')+e.message;
      if (record) { try {
        record=!posted ? ocApi.notSent(record,e.message)
          : delivered ? ocApi.save({...record,note,...(held ? {uncleared:{reason:'the receipt could not be saved locally: '+e.message,at:Date.now()}} : {})})
          : ocApi.save({...record,note,error:e.message,phase:'uncertain'});
      } catch (_) { if (delivered && held) record.uncleared={reason:'the receipt could not be saved locally: '+e.message,at:Date.now()}; } }
      if (record?.releasedAt || state.sending !== flight) return;
      if (delivered) {
        if (held) { drafts.mark(record.draftId,'sent'); composerProblem(note,record.draftId,'delivery'); }
        notice(draftWho(id)+note,true);
        return { reason: e.message, delivered: true };
      }
      if (!posted) drafts?.mark(id,'failed',note);
      notice(draftWho(id)+note+' · draft kept',true);
      composerProblem(note+' · draft kept',id);
      return { reason: e.message, uncertain: posted };
      if (!posted && e.outcome === 'changedBinding') await resync(e.message);
    } finally { if (state.sending === flight) state.sending=false; wakeSendWaiters(); renderState(); renderJournals(); }
  }

  // Thin delegates to the one resolver (refine-settings.js): the names and return shapes
  // stay, so U11's passage (refineContext/phoneRefine and its own reads) needs no edit.
  function phoneResolved() { return opcRefineResolver.resolveRefineSettings(resolverStorage, 'm'); }
  function readAloudThinking() { return opcRefineResolver.thinkingFor(resolverStorage).thinking; }
  function shapedParts(resolved) {
    const p=resolved.parts;
    return {system:p.system, context:p.context, transcription:p.transcription, finalfence:p.finalfence};
  }
  function provider() { return phoneResolved().provider; }
  function model(p) {
    return opcRefineResolver.modelFor(resolverStorage, p).model;
  }
  function parts() {
    const resolved = opcRefineResolver.resolveRefineSettings(resolverStorage, 'm').parts;
    return {system:resolved.system, context:resolved.context, transcription:resolved.transcription, finalfence:resolved.finalfence};
  }
  function paintThinking() {
    const level=opcRefineResolver.thinkingFor(resolverStorage).thinking;
    $('thinking').value=level;
    paintComposerWarning(level);
    for (const which of Object.keys(ADDED)) paintAddedWarning(which,level);
  }
  function showSetup() {
    const p=provider(); $('provider').value=p; $('model').value=model(p); $('key').value=setting('refine_'+p+'_api_key','');
    paintThinking();
    $('no-context').checked=noContext();
  }
  // Beneath a completed Refine's line, at xhigh or max: the red reminder of that costly level; the next notice replaces it.
  function remindThinking(level) {
    // It goes the way of its line: under a quiet Refined/Send note, Status messages only (no toast); under an error, in its toast.
    const text=opcRefineCore.thinkingReminder(level); if (text) $('status').append(element('span',text,'m-think-warn'));
  }
  // The passage Refine cleans: the selection, or the whole box when nothing is selected (opcRefineCore.passage).
  function refinePassage(box) { return opcRefineCore.passage(box.value,box.selectionStart,box.selectionEnd); }
  // @beacon[
  //   id=opc-pane@breakPassage,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The After --- button uses the shared rule (opcRefineCore.passage with afterBreak).,
  // ]
  function breakPassage(box) { return opcRefineCore.passage(box.value,box.selectionStart,box.selectionEnd,true); }
  // After --- only looks unavailable while the box holds a selection (aria-disabled, never disabled): a missed iOS
  // selection event can then never lock it, and its tap keeps the pointerdown guard that preserves the range.
  function markBreakButton() {
    const box=$('draft'), button=$('refine-break');
    button.setAttribute('aria-disabled',String(box.selectionEnd > box.selectionStart));
  }
  // A Manager's main conversation, read and checked as Refine requires it: the whole conversation by default (no byte
  // budget), an explicitly chosen Budgeted history, or nothing at all by explicit no-context choice. The OpenCode read
  // is the guarded server route (whole = paged to exhaustion, never glance text or resident rows).
  function sameManagerTarget(t) {
    if (backendOf(t) === 'opencode')
      return state.selected === t.sessionId && state.target?.sessionId === t.sessionId && state.target?.witness === t.witness;
    // Execution id alone is not a process witness: bindManager adopts a new generation or targetRef
    // for this same execution without bumping selectionRevision. leafRef/fileEpoch/leafUuid are not
    // compared here; a live turn moves those, and the frozen pin below is what judges the prefix.
    return state.selected === t.executionId && state.target?.executionId === t.executionId &&
      state.target?.generation === t.generation && state.target?.targetRef === t.targetRef;
  }
  // A Refine still bound to Manager t. With drafts a job keeps the Manager it began on: selecting another never stops it (the
  // host's own reads judge t), while t's own conversation still selected must still be t (a new generation discards, as ever).
  // Without drafts (one box), the selection that began it must still hold.
  function originHolds(t, selection) {
    if (!drafts) return selection === state.selectionRevision && sameManagerTarget(t);
    return state.selected !== mid(t) || sameManagerTarget(t);
  }
  // The context read's frozen-prefix witness. Production host context always carries it; a missing or
  // incomplete one means this Refine cannot prove the pin, so it must not apply.
  function hostContextPin(ctx) {
    const witness=ctx?.sourceWitness;
    if (witness?.kind !== 'claude-host') return null;
    return ['leafRef','fileEpoch','contextIdentity'].every(k=>typeof witness[k] === 'string' && witness[k]) ? witness : null;
  }
  // Desktop revalidateRefineTarget's host pin, at the phone's existing checkpoints. Not a new owner:
  // the one context service's validateSnapshot, the captured target, and the context read's own witness.
  // leafUuid is not compared: the frozen path's last row can be the reply still streaming. budget null
  // adds no deadline.
  async function revalidatePhonePin(t, pin, signal) {
    if (signal?.aborted) throw new Error('Refine cancelled');
    // With drafts the job keeps its own Manager (originHolds); without, the selection must still be t.
    if (drafts ? !originHolds(t) : state.selected !== t.executionId || state.target?.executionId !== t.executionId ||
        state.target?.generation !== t.generation || state.target?.targetRef !== t.targetRef)
      throw Object.assign(new Error('Manager process changed; text kept'),{stale:true});
    if (!pin) throw new Error('Claude frozen context pin missing; text kept');
    await contextService().validateSnapshot({sourceWitness:pin},t,{signal});
    // Ledger CV-100: a Cancel that lands while the pin read still answers stops the Refine.
    if (signal?.aborted) throw new Error('Refine cancelled');
  }
  // One page-side context service inside the phone's Manager: the phone's own transport gives a context read
  // a 60 s observer budget (a whole long Manager conversation can take longer than request()'s 12 s default, which
  // surfaced as a raw "Fetch is aborted"), says so plainly when it runs out, and keeps budget:null for the pin read.
  const REFINE_CONTEXT_READ_MS=60000;
  let contextServiceInstance = null;
  function contextService() {
    return contextServiceInstance || (contextServiceInstance = opcContextService.create(
      {claude:async (url,{signal,pin})=>{
        if (pin) return request(url,undefined,{signal,budget:null});
        try { return await request(url,undefined,{signal,budget:REFINE_CONTEXT_READ_MS}); }
        catch (e) {
          if (e?.name === 'AbortError' && !signal?.aborted) throw new Error('Claude context read timed out after '+REFINE_CONTEXT_READ_MS/1000+' s (a very long conversation or a busy host); text kept');
          throw e;
        }
      }}));
  }
  async function refineContext(t, revision, signal, budgetBytes=null) {
    // The shared budget, in bytes: a fresh or invalid saved value is 50 KiB, so a fresh phone stays byte-identical.
    const bytes=budgetBytes == null ? opcRefineResolver.budgetFor(resolverStorage).budget * 1024 : budgetBytes;
    if (backendOf(t) === 'opencode') {
      if (!ocReady(t)) throw new Error('OpenCode Manager identity is not validated yet; text kept');
      const mode=contextMode(), ctx=await ocApi.context(ocTarget(t),mode,bytes,signal);
      if (!originHolds(t,revision)) throw new Error('Selected Manager changed; text kept');
      return ctx;
    }
    // A Claude target the phone reads is a host one; anything else is refused before any read.
    if (t?.source !== 'host') throw new Error('Selected Manager context mismatch; text kept');
    const mode=contextMode();
    return contextService().readConversation({backend:'claude', target:t, targetRevision:revision}, {mode, budgetBytes:bytes}, {signal});
  }
  // The shared history setting: whole conversation unless Budgeted history was explicitly chosen. Reads the one
  // resolver (U32's), so an invalid saved value reads as the default rather than blocking Refine.
  function contextMode() { return phoneResolved().historyMode; }
  // Optional cache-placement hints: the core checks UTF-16 ends and falls back to text-only
  // partitioning if absent/malformed, never blocking Refine or changing conversation prose.
  function historyBoundaries(ctx) {
    return Array.isArray(ctx?.historyBoundaries) ? ctx.historyBoundaries : [];
  }
  // The core formats the provider's own reported cache tokens; a router reports none, so nothing is invented.
  function cacheLine(cache) { return typeof opcRefineCore.cacheSummary === 'function' ? (opcRefineCore.cacheSummary(cache) || '') : ''; }
  // The last successful Refine's cache counters and cost, kept in this browser and shown at the top of Refine setup
  // until the next Refine replaces it (the status line is overwritten by the next Send).
  function showLastRefine() {
    const el=$('last-refine'); if (!el) return;
    let line=''; try { line=read(NS+'last_refine') || ''; } catch (_) {}
    el.textContent=line; el.hidden=!line;
  }
  function recordLastRefine(cache, result) {
    const c=result && typeof result.cost === 'number' ? result.cost*100 : null;
    const cost=c === null ? '' : ' · '+(result.estimated ? '≈' : '')+(c < 1 ? c.toFixed(2) : c.toFixed(1))+'¢';
    const when=new Date().toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});
    try { write(NS+'last_refine','Last Refine ('+when+'): '+(cache || 'no cache counters from this provider')+cost); } catch (_) {}
    showLastRefine();
  }
  showLastRefine();
  // @beacon[
  //   id=opc-pane@phoneRefineRequest,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one phone Refine request assembly (chat history with its per-block boundaries, draft before/after a selection, prompt parts) through opcRefineCore.buildRequest; phoneRefine sends it and the Refine-context View's Full prompt shows it, so the two never drift. doubt (a 🎙 chunk's DOUBTED WORDS block, doubtedWords) goes as buildRequest's one `between` block, after the history (not cached); without it the request is exactly as before.,
  // ]
  function refineRequest(passage, history, boundaries=[], partSet=null, doubt='') {
    const {original,usingSelection,start,end,transcription}=passage;
    return opcRefineCore.buildRequest({transcription,history,historyBoundaries:history.trim() ? boundaries : [],parts:partSet || parts(),
      draftBefore:usingSelection ? original.slice(0,start) : '',draftAfter:usingSelection ? original.slice(end) : '',
      ...(doubt ? {between:[{text:doubt}]} : {})});
  }
  // @beacon[
  //   id=opc-pane@phoneDoubtedWords,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Compatibility delegate to opcRefineCore.doubtedWords so the phone main Refine uses the same Scribe doubt template and span checks as every other scope. Its existing phoneRefine caller and marker-removal seam stay unchanged.,
  // ]
  function doubtedWords(transcription, spans) {
    return opcRefineCore.doubtedWords(transcription,spans);
  }
  // A Refine result never keeps a ⟦ ⟧ mark the DOUBTED WORDS block put in front of the model (unless the passage had one).
  const unmarkDoubted=(text,doubt,passage)=>opcRefineCore.unmarkDoubted(text,doubt,passage);
  // @beacon[
  //   id=opc-pane@phoneRefine,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone Refine remains one job per draft with its existing pin target exact-passage apply edit parking composition caret Undo and no-context rules. Finish bindings and the unapplied-chunk downgrade stay unchanged. Its existing stops and persistence failures also paint the inline composer problem; a successful applied retry clears it.,
  // ]
  async function phoneRefine(mode, chained=false, resolved=null, chain=null, forDraft=null, doubted=null, origin=null) {
    // forDraft (Leg 18): a Refine of a draft the box does not show — a detached turn's chunk (deliverDictated). Its id,
    // its whole text and the passage's span come in already; every read, guard and apply below is by that id, and the
    // box is touched only if it happens to show that draft again when the result lands.
    // doubted: a 🎙 chunk's words ElevenLabs doubted, offsets into that chunk (the passage); see doubtedWords.
    if (!forDraft) $('draft').classList.remove('m-refined');
    // Each draft refines on its own: a Refine button on a draft whose Refine runs cancels it; any other draft may start one.
    const id=forDraft ? forDraft.id : (drafts ? drafts.activeId() : null);
    if (jobs.has(id)) { jobs.get(id).controller.abort(); return 'cancelled'; }
    const sinceBreak=mode === 'break', button=chained ? 'refine-send' : sinceBreak ? 'refine-break' : 'refine';
    // RA&S marks its notes as its own; a stop adds that nothing was sent and stays on screen (an error) until Dan is back.
    // A note about a draft the box no longer shows starts with its colour.
    // Its progress and success notes are quiet (Status messages, no toast: the box's ring already pulses while it refines);
    // a backup warning riding on one makes it toast, as do a cancel and every stop.
    const say=(text,error=false,quiet=false)=>notice(draftWho(id)+(chained ? 'Refine & Send · '+text : text),error,'status',quiet);
    const stop=(text,error=false)=>{ composerProblem(text,id); notice(draftWho(id)+(chained ? 'Refine & Send stopped · '+text+' Nothing sent.' : text),error || chained); };
    const box=$('draft'), passage=forDraft ? opcRefineCore.passage(forDraft.value,forDraft.start,forDraft.end)
      : (sinceBreak ? breakPassage(box) : refinePassage(box)), {original,usingSelection,start,end,transcription}=passage, t=origin || state.target, selection=state.selectionRevision,
      rev=draftRev(id), omit=noContext(), doubt=doubtedWords(transcription,doubted);
    // With drafts this job is bound to t: the explicit Finish Manager for a late chunk, otherwise the selection at start.
    // Selecting another never stops or retargets it; RA&S sends to t (chain.origin). The one-box selection guard is unchanged.
    const holds=()=>drafts ? omit || originHolds(t,selection) : selection === state.selectionRevision && (omit || sameManagerTarget(t));
    if (chain) chain.origin=t && {...t};
    if (!original.trim()) { stop('Nothing to Refine.'); return 'refused'; }
    if (!transcription.trim()) { stop(passage.sinceBreak ? 'Nothing after the last break line (---, ... or …); text kept.' : 'The selection is empty; text kept.'); return 'refused'; }
    if (!omit && !registered(t) && !ocReady(t)) { stop('Choose a validated Manager for Refine; text kept.',true); return 'refused'; }
    if (backendOf(t) === 'opencode' && !noContext() && !ocReady(t)) { stop('This OpenCode Manager is not validated yet; text kept.',true); return 'refused'; }
    resolved=resolved || phoneResolved();
    const p=resolved.provider, apiKey=setting('refine_'+p+'_api_key','').trim(), thinking=resolved.thinking;
    const stated=text=>resolved && opcRefineResolver.substitutionNote(resolved) ? text+' · '+opcRefineResolver.substitutionNote(resolved) : text;
    if (!apiKey) { if (!forDraft) { setExtra('setup'); $('key').focus(); } stop('Enter or import your Refine key. Reading and Send need no key.'); return 'refused'; }
    const backupNote=retainOriginal(original), controller=new AbortController();
    jobs.set(id,{controller,button}); drafts?.mark(id,'refining'); syncRefine();
    say((omit ? 'Refining without conversation context (explicit choice)…' : 'Reading this Manager’s context…')+(backupNote ? ' '+backupNote : ''),false,!backupNote);
    try {
      const ctx=omit ? null : await refineContext(t,selection,controller.signal,resolved.budget*1024);
      const pin=!omit && backendOf(t) === 'claude' ? hostContextPin(ctx) : null;
      if (controller.signal.aborted) throw new Error('Refine cancelled');
      // Checkpoint 1: the host pin, before any provider call. A known-stale pin discards; an outage fails.
      // OpenCode and explicit no-context do not take this read.
      if (!omit && backendOf(t) === 'claude') {
        try { await revalidatePhonePin(t,pin,controller.signal); }
        catch (e) {
          if (controller.signal.aborted) throw new Error('Refine cancelled');
          if (e?.stale) throw Object.assign(e,{discarded:true});
          throw e;
        }
      }
      if (!holds() || (chained && !draftSame(id,rev,original)))
        throw Object.assign(new Error('Manager or text changed; Refine not applied'),{discarded:true});
      const requestText=refineRequest(passage,ctx ? ctx.text : '',ctx ? historyBoundaries(ctx) : [],shapedParts(resolved),doubt);
      say((omit ? 'Refining without conversation context' : 'Refining with this Manager’s context')+'…'+(backupNote ? ' '+backupNote : ''),false,!backupNote);
      const result=await opcRefineCore.callWithRetry({provider:p,model:resolved.model,apiKey,thinking,outputTokens:resolved.outputTokens,
        system:requestText.system,user:requestText.user,anthropicUser:requestText.anthropicUser,routerCache:true,
        cacheKey:omit ? 'no-context' : backendOf(t) === 'opencode' ? 'opencode:'+t.sessionId : 'claude:'+(t.executionId||t.uuid),signal:controller.signal});
      if (controller.signal.aborted) throw new Error('Refine cancelled; text kept');
      const cleaned=unmarkDoubted(result.text.replace(/\s+$/,''),doubt,transcription), orig=original.slice(start,end);
      let next=original.slice(0,start)+cleaned+original.slice(end);
      const here=()=>!drafts || id === drafts.activeId();
      const matchIn=text=>{
        if (chained || typeof text !== 'string' || orig.trim().length < 80 || (orig.match(/\S+/g) || []).length < 12) return -1;
        const at=text.indexOf(orig);
        return at < 0 || text.indexOf(orig,at+1) !== -1 ? -1 : at;
      };
      // Checkpoint 2: the same pin, after inference and before apply. A known-stale result follows the
      // existing park (never presented as current). An outage fails with the words left as they are,
      // except an edited draft, which takes that same edit park (the desktop's order: edited first).
      let stalePin=false, pinValid=true;
      do {
        while (!chained && here() && state.draftComposing && !controller.signal.aborted) await waitForDraftComposition(box,controller.signal);
        if (!omit && backendOf(t) === 'claude') {
          try { await revalidatePhonePin(t,pin,controller.signal); }
          catch (e) {
            if (controller.signal.aborted) throw new Error('Refine cancelled; text kept');
            if (e?.stale) stalePin=true;
            else if (!(drafts && !draftSame(id,rev,original))) throw e;
            pinValid=false;  // an edited draft's outage still parks; it cannot take the new apply path
          }
        }
      } while (pinValid && !chained && here() && state.draftComposing && !controller.signal.aborted);
      if (controller.signal.aborted) throw new Error('Refine cancelled; text kept');
      // One synchronous current-text read, exact match, replacement and store transition, wherever this draft is.
      const before=draftText(id), changed=!draftSame(id,rev,original), at=changed && pinValid && holds() ? matchIn(before) : -1;
      if (stalePin || !pinValid || !holds() || (changed && at < 0)) {
        // An edit keeps the edits and parks the finished result in that draft's menu. A known-stale pin
        // uses the same park and is never applied or sent; without drafts the box is simply left. The
        // stopped mark names what actually happened, so a stale pin never claims an edit that did not occur.
        let kept='';
        try { if (drafts?.get(id)) { const parkedCause=draftSame(id,rev,original) ? 'the Manager or its frozen context changed' : 'an edit';
          drafts.transition(id,{alt:{text:next,kind:'refined'}});
          drafts.mark(id,'failed','Refine finished after '+parkedCause+': its result is in the menu');
          kept=' The result waits in its menu (hold the draft’s chip): Use Refine result.'; } } catch (_) {}
        stop(stated('Refine completed, but the Manager or text changed'+(stalePin ? ', or its frozen context' : '')+'; your text was kept.'+kept)); remindThinking(thinking); return 'discarded';
      }
      // Its own draft gets the result, wherever the box is: the box itself when it shows that draft.
      if (changed) next=before.slice(0,at)+cleaned+before.slice(at+orig.length);
      if (here()) {
        const {selectionStart,selectionEnd,selectionDirection,scrollTop,scrollLeft}=box;
        if (changed) {
          const end=at+orig.length, map=pos=>pos <= at ? pos : pos >= end ? pos+cleaned.length-orig.length : at+cleaned.length;
          box.setRangeText(cleaned,at,end,'preserve');
          // Native 'preserve' alone can highlight the replacement when the caret was inside it.
          box.setSelectionRange(map(selectionStart),map(selectionEnd),selectionDirection);
        } else box.value=next;
        state.draftRevision++;
        try { saveDraft(next); } catch (e) { composerProblem('Draft is visible but not saved: '+e.message,id,'storage'); notice('Draft is visible but not saved: '+e.message,true); }
        fitDraft();
        // After --- is the trailing block too: its parser leaves surrounding blank space outside the replacement.
        if (changed) { box.scrollTop=scrollTop; box.scrollLeft=scrollLeft; }
        else if (end === original.length || passage.sinceBreak) {
          box.setSelectionRange(box.value.length,box.value.length);
          box.scrollTop=box.scrollHeight;  // no focus(): Refine must not open the keyboard just to show the end
        } else { box.setSelectionRange(start,start+cleaned.length); box.classList.add('m-refined'); }
      }
      if (drafts) { drafts.transition(id,{text:next,alt:{text:before,kind:'original'}}); drafts.mark(id,chained ? null : 'refined'); }
      composerProblem(null,id,'operation');
      const cache=cacheLine(result.cache); // the provider's actual cache reads/writes, never an estimate
      recordLastRefine(cache,result);
      say(stated((passage.sinceBreak ? 'Refined the part after the last break line (---, ... or …).' : usingSelection ? 'Refined selection.' : 'Refined.')+(changed ? ' The result landed; your later edits were kept.' : '')+(cache ? ' '+cache : '')+' Full original is in Last original.'+(backupNote ? ' '+backupNote : '')+(chained ? ' Sending…' : '')),false,!backupNote);
      remindThinking(thinking);
      return 'applied';
    } catch (e) {
      if (controller.signal.aborted) { say('Refine cancelled; text kept.'+(chained ? ' Nothing sent.' : '')); return 'cancelled'; }
      stop(stated('Refine failed: '+e.message+' · text kept'+(chained ? '.' : '; tap Refine to retry.')),true);
      drafts?.mark(id,'failed','Refine failed: '+e.message);
      return e.discarded ? 'discarded' : 'failed';
    }
    finally { jobs.delete(id); if (drafts?.get(id)?.mark === 'refining') drafts.mark(id,null); syncRefine(); }
  }
  // While R&S runs the screen stays awake, where the browser offers a Screen Wake Lock (iOS 18.4+ in a browser tab), so the
  // phone's own auto-lock cannot pause the page's provider call before the Send. The chain's outcome releases it, never a
  // timer. The browser drops it while the page is hidden (Dan locks the phone, or leaves Chrome): coming back while R&S still
  // runs takes it again. Without one, or refused, R&S runs exactly the same.
  function holdScreenAwake() {
    let held=true, lock=null, asking=false;
    const take=()=>{
      if (!held || asking || document.hidden || (lock && !lock.released) || typeof navigator.wakeLock?.request !== 'function') return;
      asking=true;
      try {
        navigator.wakeLock.request('screen').then(l=>{ asking=false; if (held) lock=l; else l.release().catch(()=>{}); },()=>{ asking=false; });
      } catch (_) { asking=false; }
    };
    document.addEventListener('visibilitychange',take); take();
    return ()=>{ held=false; document.removeEventListener('visibilitychange',take); lock?.release().catch(()=>{}); lock=null; };
  }
  // @beacon[
  //   id=opc-pane@phoneRefineAndSend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=RA&S, so Dan can choose and walk away (or work in another draft meanwhile): Refine…'s two Refine-then-Send choices (setRefineMenu: Refine, then Send · After ---, then Send) run this at once with the passage, mode 'refine' (Refine's: the selection, else the whole box) or 'break' (After ---'s: the selection, else the text after the last --- line, else the whole box; the default). phoneRefine(mode, chained) refines it and, only when it applied its result, the ordinary phoneSend sends THAT draft whole once to the Manager its Refine began on (chain.origin, whatever is selected now; waiting for a Send in flight there; Claude or OpenCode, journalled, reconnecting or steering as ever). Refine's own checks are the only stops, each saying nothing was sent; no confirmation. Its two choices share Send's hold (renderJournals), and Refine… is Cancel while its Refine runs (a tap then cancels, no menu). Holds the screen awake for the chain (holdScreenAwake); its wiring holds one pane-activity lease across both steps.,
  // ]
  async function phoneRefineAndSend(mode='break') {
    // The draft it began on is the one it sends, even after the box moved to another draft meanwhile.
    // The snapshot is this job's, taken before the first await; the reminder uses that thinking, not a later read.
    const resolved=phoneResolved(), id=drafts ? drafts.activeId() : null, release=holdScreenAwake(), chain={};
    try {
      if (await phoneRefine(mode,true,resolved,chain) !== 'applied') return;
      // To the Manager its Refine began on (chain.origin), even after another was selected meanwhile.
      await phoneSend(true,id,false,chain.origin);
      remindThinking(resolved.thinking);
    } finally { release(); }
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

  // Press and hold a Manager chip: that Manager's model and thinking in a bottom sheet, the desktop's
  // Apply model / Apply thinking (app.js controlClaude) at phone size: a fresh state read refuses a
  // busy Manager, the caller requestId is saved and read back before one POST /api/claude/control
  // (set_model / apply_effort), and only the host's applied readback is ever called applied. A lost
  // reply queries that request's receipt, never repeats it. The option lists are index.html's.
  const HOLD_MS=480, HOLD_SLOP=10, CONTROL_POLL_MS=2000, TUNE_READ_MS=2000;
  const CONTROL_SETTLED=new Set(['refused','failed','unverified','mismatch','mismatched','unsupported','superseded']);
  // @beacon[
  //   id=opc-pane@phoneHoldManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Press and hold (480 ms, finger still) on a Manager chip opens its model/thinking sheet without selecting it: the chip's following tap is swallowed, a scroll or lift cancels, iOS callout/selection is off in CSS; a right-click or Android long-press contextmenu opens it too.,
  // ]
  function phoneHoldManager(button) {
    let timer=null, start=null;
    const cancel=()=>{ clearTimeout(timer); timer=null; button.dataset.holding='false'; };
    button.addEventListener('pointerdown',event=>{
      button.holdFired=false; cancel();
      if (!event.isPrimary || event.button !== 0) return;
      start={x:event.clientX,y:event.clientY}; button.dataset.holding='true';
      timer=setTimeout(()=>{
        timer=null; button.dataset.holding='false'; button.holdFired=true;
        navigator.vibrate?.(12);
        phoneOpenTune(button.dataset.executionId);
      },HOLD_MS);
    });
    button.addEventListener('pointermove',event=>{
      if (timer && start && Math.hypot(event.clientX-start.x,event.clientY-start.y) > HOLD_SLOP) cancel();
    });
    for (const kind of ['pointerup','pointercancel','pointerleave']) button.addEventListener(kind,()=>{ if (timer) cancel(); });
    button.addEventListener('contextmenu',event=>{
      event.preventDefault();
      if (!timer && !button.holdFired) phoneOpenTune(button.dataset.executionId); // a mouse right-click
    });
  }
  function tuneRow(tune=state.tune) { return tune ? state.managers.find(t=>mid(t) === tune.executionId) || null : null; }
  function ocTuneRow(tune=state.tune) { return tune && tune.backend === 'opencode' ? state.managers.find(t=>mid(t) === tune.executionId) || null : null; }
  function ocModelKey(model) { return model && typeof model === 'object' ? [model.providerID,model.id].filter(Boolean).join('/') : ''; }
  function ocModelById(models, applied) {
    return (models || []).find(m=>m.providerID === applied?.providerID && (m.id === applied?.id)) || null;
  }
  function ocTuneApplied(tune=state.tune) {
    const row=ocTuneRow(tune), data=tune?.data;
    if (!row) return null;
    if (data?.target && data.target.sessionId === mid(row)) return data.model || null;
    return row.model || null;
  }
  // The one model reference the sheet would set now, or null when nothing changed. It always rides the real catalog
  // model object's providerID/id, with the chosen (or applied) variant when that model has one.
  function ocTuneVariant(tune, applied, variants, modelPicked) {
    if (tune.picked.variant) return tune.pick.variant;
    if (modelPicked) return variants.includes(tune.pick.variant) ? tune.pick.variant : variants[0] || null;
    return applied?.variant && variants.includes(applied.variant) ? applied.variant : null;
  }
  function ocTuneChange(tune=state.tune) {
    const applied=ocTuneApplied(tune); if (!tune) return null;
    const modelPicked=!!(tune.pick.model && tune.picked.model);
    const model=modelPicked ? tune.pick.model : ocModelById(tune.models,applied);
    if (!model || !model.providerID || !model.id) return null;
    const variants=Object.keys(model.variants || {});
    const variant=ocTuneVariant(tune,applied,variants,modelPicked);
    const ref={providerID:model.providerID,id:model.id,...(variant && variants.includes(variant) ? {variant} : {})};
    const changed=!applied || applied.providerID !== ref.providerID || applied.id !== ref.id ||
      (applied.variant || null) !== (ref.variant || null);
    return changed ? ref : null;
  }
  // The model/thinking sheet for an OpenCode Manager: the shared searchable subscription-labelled saved/recent
  // picker over its real location-specific catalog and that model's thinking variants. It reads actual applied settings and
  // never invents a Claude effort. A setter applies while the Manager is busy (native affects future calls).
  function renderOcTune() {
    const tune=state.tune; if (!tune) return;
    const row=ocTuneRow(tune), applied=ocTuneApplied(tune);
    $('tune-efforts').hidden=true; $('tune-model-box').hidden=true; $('tune-effort-label').hidden=true;
    $('tune-oc').hidden=false;
    text($('tune-for'),row?.title || tune.executionId);
    const line=$('tune-now'), ref=ocTuneChange(tune);
    const verdict=tune.readError || !tune.data ? 'pending' : 'applied';
    text(line,tune.readError ? 'Settings unavailable: '+tune.readError : !tune.data ? 'Reading its model…' :
      (applied ? ocName(applied) : 'Model unknown')+' · '+(verdict === 'applied' ? 'applied' : 'unknown'));
    line.dataset.state=verdict;
    // The catalog select keeps the chosen model selected; option values are the ORIGINAL tune.models indexes, so the
    // display sort never changes which model pickOcModel reads. An applied model the catalog misses still shows.
    const select=$('tune-oc-model');
    const models=(tune.models || []).map((m,i)=>({m,i})).sort((a,b)=>String(a.m.name || a.m.id).localeCompare(String(b.m.name || b.m.id)));
    const signature=models.map(e=>ocModelKey(e.m)).join('|')+'#applied:'+ocModelKey(applied);
    const picker=globalThis.opcModelPicker?.mount(select,{optionValue:(m,i)=>String(i)});
    const chosen=tune.pick.model || ocModelById(tune.models,applied);
    if (picker) picker.update(tune.models,chosen);
    else if (select.dataset.signature !== signature) {
      select.replaceChildren();
      for (const {m,i} of models) {
        const option=element('option',(m.name || m.id || m.providerID)+' · '+m.providerID);
        option.value=String(i); option.dataset.key=ocModelKey(m); select.append(option);
      }
      if (!models.length) select.append(element('option','Reading the catalog…'));
      select.dataset.signature=signature;
    }
    const chosenOption=models.find(e=>chosen && e.m.providerID === chosen.providerID && e.m.id === chosen.id);
    if (!picker && chosenOption) select.value=String(chosenOption.i);
    const variants=Object.keys(chosen?.variants || {});
    const vbox=$('tune-oc-variants');
    const choices=[{value:'',label:'Default'},...variants.map(v=>({value:v,label:v}))];
    const vkey=(chosen ? ocModelKey(chosen) : '')+'#'+choices.map(c=>c.value).join('|')+'#'+(tune.pick.variant || applied?.variant || '');
    if (vbox.dataset.signature !== vkey) {
      vbox.replaceChildren(...choices.map(c=>{ const b=element('button',c.label); b.type='button'; b.setAttribute('role','radio'); b.dataset.value=c.value; return b; }));
      vbox.dataset.signature=vkey;
    }
    const variant=ocTuneVariant(tune,applied,variants,!!(tune.pick.model && tune.picked.model));
    for (const b of vbox.children) {
      b.setAttribute('aria-checked',String(b.dataset.value === (variant || '')));
      b.dataset.current=String(verdict === 'applied' && b.dataset.value === (applied?.variant || ''));
      b.disabled=tune.busy;
    }
    text($('tune-oc-variants-empty'),variants.length ? '' : (chosen ? 'This model has no separate thinking levels; Default is its model setting.' : ''));
    const apply=$('tune-apply');
    text(apply,tune.busy ? 'Applying…' : ref ? 'Apply model · '+ocName(ref) : 'Nothing to apply');
    const block=!row ? 'This Manager is no longer listed.' : '';
    apply.disabled=tune.busy || !!block || !ref;
    notice(block,false,'tune-note');
    notice(tune.status,tune.error,'tune-status');
  }
  async function readOcTune(tune) {
    const row=ocTuneRow(tune); if (!row || !ocApi) return;
    tune.reading=true;
    try {
      const data=await ocApi.request('manager?'+new URLSearchParams({id:mid(row)}));
      if (state.tune !== tune) return;
      if (!ocApi.valid(data.target) || data.target.sessionId !== mid(row)) throw new Error('Manager identity changed');
      tune.data=data; tune.readError=null;
      if (!tune.models.length) {
        const list=await ocApi.request('manager-models?'+new URLSearchParams({id:mid(row)}));
        if (state.tune === tune && Array.isArray(list.models)) tune.models=list.models;
      }
    } catch (e) { if (state.tune === tune) { tune.readError=e.message; tune.data=null; } }
    finally { tune.reading=false; tune.next=Date.now()+TUNE_READ_MS; }
    if (state.tune === tune) renderTune();
  }
  function pickOcModel(index) {
    const tune=state.tune; if (!tune || tune.busy) return;
    if (index === '') return;
    const model=(tune.models || [])[Number(index)]; if (!model) return;
    tune.pick.model=model; tune.picked.model=true; tune.picked.variant=false;
    const variants=Object.keys(model.variants || {});
    tune.pick.variant=variants.includes(ocTuneApplied(tune)?.variant) ? ocTuneApplied(tune).variant : variants[0] || null;
    tune.status=''; tune.error=false; renderTune();
  }
  function pickOcVariant(value) {
    const tune=state.tune; if (!tune || tune.busy || value === undefined) return;
    tune.pick.variant=value || null; tune.picked.variant=true; tune.status=''; tune.error=false; renderTune();
  }
  // @beacon[
  //   id=opc-pane@applyOcTune,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The held chip's OpenCode model/variant setter uses its own validated witness, even without selecting that Manager; selection/sheet changes before execute cancel the prepared intent. One journaled native setter works while busy, readback alone reports applied, and lost replies never repeat it.,
  // ]
  async function applyOcTune() {
    const tune=state.tune; if (!tune || tune.busy) return;
    const row=ocTuneRow(tune), ref=ocTuneChange(tune); if (!row || !ref) return;
    const revision=state.selectionRevision, epoch=state.selectionEpoch, selected=state.selected,
      witnessBefore=tune.data?.target?.witness || row.witness || savedOpenCodeTarget(mid(row))?.witness, sid=mid(row);
    tune.busy=true; tune.status='Applying '+ocName(ref)+'…'; tune.error=false; renderTune();
    try {
      const data=await ocApi.request('manager?'+new URLSearchParams({id:sid}));
      if (state.tune !== tune || revision !== state.selectionRevision || epoch !== state.selectionEpoch || selected !== state.selected)
        throw new Error('Manager changed while the model change was being prepared; not submitted');
      if (!ocApi.valid(data.target) || data.target.sessionId !== sid) throw new Error('Manager identity changed');
      if (witnessBefore && data.target.witness !== witnessBefore)
        throw new Error('Manager creation/directory witness changed; not this target');
      tune.data=data;
      const target={backend:'opencode',sessionId:sid,witness:data.target.witness};
      const local={page:state.page,selectionRevision:revision,draftRevision:state.draftRevision,selected,
        selectionEpoch:state.selectionEpoch,backend:'opencode',sessionId:sid,witness:data.target.witness};
      const rec=await ocApi.begin('control',{target,operation:'set_model',model:ref},local);
      if (state.tune !== tune || revision !== state.selectionRevision || epoch !== state.selectionEpoch || state.selected !== selected ||
          (witnessBefore && tune.data?.target?.witness !== data.target.witness)) {
        ocApi.release(rec); // never execute a prepare made for another selection
        return notice('Manager changed before the model setter was sent; not applied. The old intent is retained.',true);
      }
      const out=await ocApi.execute(rec);
      tune.status=ocControlNote(out); tune.error=ocControlError(out);
      if (out.receipt?.state === 'applied') {
        tune.picked.model=false; tune.picked.variant=false;
        if (state.tune === tune) { tune.data={...data,model:out.receipt.readback || ref}; }
      }
      if (ocControlSettled(out)) { try { ocApi.save({...out,handledOutcome:true,note:tune.status}); } catch (_) {} }
      tune.next=0;
    } catch (e) {
      if (state.tune === tune) { tune.status='Not submitted: '+e.message+' · nothing changed.'; tune.error=true; }
      if (e.outcome === 'changedBinding') state.nextList=0;
    } finally {
      tune.busy=false; tune.next=0;
      if (state.tune === tune) { renderTune(); void readTune(); }
    }
  }
  function modelName(id) {
    const option=id ? [...$('tune-models').children].find(b=>b.dataset.value === id) : null;
    return option ? option.textContent : id || 'Model unknown';
  }
  // The desktop badge's rule (app.js renderClaudeManager): applied only when the effective readback
  // and the host's control state agree; unverified when the host cannot confirm; else pending.
  function settingsReadback(live, error=false) {
    const a=live?.controls_effective;
    const verified=!error && !!a && typeof a.model === 'string' && !!a.model && typeof a.effort === 'string' && !!a.effort &&
      live.setting_control_state === 'applied' && !live.setting_control_pending && !live.settings_mismatch;
    const unverified=!error && !verified && live?.settings_unverified === true && !live.settings_mismatch;
    return {model:typeof a?.model === 'string' && a.model ? a.model : null, effort:typeof a?.effort === 'string' && a.effort ? a.effort : null,
      verdict:verified ? 'applied' : unverified ? 'unverified' : 'pending'};
  }
  // Interrupt has its own slot so an uncertain settings change never holds an emergency stop or loses its receipt.
  function controlSlot(t, operation) { return t.executionId+(operation === 'interrupt' ? ':interrupt' : ''); }
  function pendingControl(t, operation=null) {
    if (!t) return null;
    const slots=operation === 'interrupt' ? [controlSlot(t,'interrupt')] : [controlSlot(t),controlSlot(t,'interrupt')];
    return slots.map(key=>state.controls.get(key)).find(op=>op && op.target.generation === t.generation && !op.settled && !op.refused) || null;
  }
  function controlLabel(op) { return op.operation === 'interrupt' ? 'Interrupt' : op.operation === 'set_model' ? 'Model '+modelName(op.value) : 'Thinking '+op.value; }
  function controlError(op) { return !!op.refused || (op.settled && !op.receipt?.applied && !(op.operation === 'interrupt' && op.receipt?.state === 'replied')); }
  function controlNote(op) {
    const r=op.receipt, label=controlLabel(op);
    if (op.operation === 'interrupt') {
      if (controlError(op)) return 'Interrupt failed: '+(op.error || r?.disclosure || r?.state || 'refused by the host')+'.';
      if (r?.state === 'replied') return "Interrupted the Manager's turn at "+new Date(op.repliedAt).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',hour12:false})+'. Send it a note about what happened.';
      return 'Interrupt requested · waiting for the host'+(op.error ? ': '+op.error : '')+'; this request is checked, never repeated. Your draft stays.';
    }
    if (op.refused) return label+' not applied: '+(op.error || 'refused by the host')+' · nothing changed.';
    if (r?.applied) return label+' applied and verified'+(r.effective ? ' · readback: '+modelName(r.effective.model)+' · thinking '+(r.effective.effort || 'unknown') : '')+'.';
    if (op.settled) return label+' not applied: '+(r?.state || 'settled')+(r?.disclosure ? ' · '+r.disclosure : '')+'.';
    return label+' requested · waiting for Claude Code’s applied readback'+(op.error ? ' ('+op.error+')' : '')+'; this request is checked, never repeated.';
  }
  function saveControl(op) { const slot=controlSlot(op.target,op.operation); write(KEYS.control+slot,JSON.stringify(op)); state.controls.set(slot,op); }
  function restoreControls() {
    try {
      for (let i=0;i<localStorage.length;i++) {
        const key=localStorage.key(i); if (!key?.startsWith(KEYS.control)) continue;
        try {
          const op=JSON.parse(read(key));
          if (op?.schemaVersion === 1 && registered(op.target) && key === KEYS.control+controlSlot(op.target,op.operation) && UUID.test(op.requestId) &&
              (op.operation === 'interrupt' || (['set_model','apply_effort'].includes(op.operation) && typeof op.value === 'string')))
            state.controls.set(controlSlot(op.target,op.operation),op);
        } catch (_) { /* An unreadable record stays in storage; it never holds a control. */ }
      }
    } catch (_) {}
  }
  // The desktop's receipt rule: a setter awaits applied readback; Interrupt's native replied ends the
  // control request, not background work or proof of turn settlement. Terminal failures settle either.
  function applyControlReceipt(op, r) {
    if (!r) { op.error='receipt not found yet'; saveControl(op); return; }
    if (r.request_id !== op.requestId || r.generation !== op.target.generation) throw new Error('control receipt mismatch');
    const status=String(r.state || r.status || '');
    op.receipt={state:status,applied:r.applied === true,disclosure:typeof r.disclosure === 'string' ? r.disclosure.slice(0,400) : '',
      effective:r.effective && typeof r.effective === 'object' ? {model:typeof r.effective.model === 'string' ? r.effective.model : null,
        effort:typeof r.effective.effort === 'string' ? r.effective.effort : null} : null};
    op.settled=r.applied === true || CONTROL_SETTLED.has(status) || (op.operation === 'interrupt' && status === 'replied'); op.error=null;
    if (op.operation === 'interrupt' && status === 'replied') op.repliedAt=op.repliedAt || Date.now();
    saveControl(op);
  }
  async function pollControls() {
    for (const op of state.controls.values()) {
      if (op.settled || op.refused || state.controlBusy.has(op.requestId) || Date.now() < (op.nextPoll || 0)) continue;
      state.controlBusy.add(op.requestId); op.nextPoll=Date.now()+CONTROL_POLL_MS;
      try {
        const data=envelope(await request('/api/claude/control-receipt?'+query(op.target,{requestId:op.requestId})),op.target);
        applyControlReceipt(op,data.controlReceipt);
        if (op.settled) {
          if (op.operation === 'interrupt') {
            notice((op.target.executionId === state.selected ? '' : (op.target.title || op.target.executionId)+': ')+controlNote(op),controlError(op));
            void Promise.all([observeState(),phoneReadChat()]);
          } else if (state.tune?.executionId === op.target.executionId) {
            const tune=state.tune; tune.status=controlNote(op); tune.error=!op.receipt?.applied; tune.next=0;
            if (op.receipt?.applied) tune.picked[op.operation === 'set_model' ? 'model' : 'effort']=false;
          }
          else notice((op.target.title || op.target.executionId)+': '+controlNote(op),!op.receipt?.applied);
        }
      } catch (e) { op.error='receipt observation failed: '+e.message; }
      finally { state.controlBusy.delete(op.requestId); }
    }
    await pollOcControls();
    if (state.tune) renderTune();
    renderInterrupt();
  }
  // OpenCode Manager controls: the shared client's control entries, one set_model or interrupt operation each.
  // An interrupt has its own record, so an uncertain model change never holds the emergency stop.
  function ocControlsFor(t) { return t && backendOf(t) === 'opencode' ? ocEntries('control').filter(r=>r.intent?.target?.sessionId === mid(t)) : []; }
  function ocControlSettled(rec) {
    if (!rec || rec.releasedAt) return true;
    const r=rec.receipt;
    if (!r) return false;
    if (['failed','conflict','applied'].includes(r.state)) return true;
    if (rec.intent?.operation === 'interrupt' && typeof r.interrupted === 'boolean') return true;
    return false;
  }
  function ocPendingControl(t, operation=null) {
    return ocControlsFor(t).find(rec=>!ocControlSettled(rec) && (!operation || rec.intent?.operation === operation)) || null;
  }
  function ocControlError(rec) {
    if (!rec) return false;
    return ['failed','conflict','uncertain'].includes(rec.receipt?.state);
  }
  function ocControlNote(rec) {
    if (!rec) return '';
    const r=rec.receipt, operation=rec.intent?.operation;
    if (operation === 'interrupt') {
      if (r?.state === 'failed' || r?.state === 'conflict') return 'Interrupt failed: '+(r.detail || 'the pane refused this operation')+'.';
      if (r?.interrupted === true) return 'Native accepted the interrupt at '+new Date((r.repliedAt || Date.now()/1000)*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',hour12:false})+'; cleanup and tools may still be settling. Send it a note about what happened.';
      if (r?.interrupted === false) return 'Native reports nothing interrupted.';
      return 'Interrupt requested; this operation is checked, never repeated. Your draft stays.';
    }
    if (r?.state === 'applied') return 'Model applied and verified · '+ocName(r.readback || rec.intent?.model)+'. It affects future calls, not a call already running.';
    if (r?.state === 'failed' || r?.state === 'conflict') return 'Model not applied: '+(r.detail || 'the pane refused this operation')+'.';
    if (r?.state === 'uncertain') return 'Model change uncertain; checking this operation only, never repeating it.';
    return 'Model change requested · waiting for the session readback; this operation is checked, never repeated.';
  }
  async function pollOcControls() {
    if (!ocApi) return;
    for (const rec of ocEntries('control')) {
      if (rec.handledOutcome || ocControlSettled(rec) || state.controlBusy.has('oc:'+rec.operationId) ||
          Date.now() < (state.ocControlNext.get(rec.operationId) || 0)) continue;
      state.ocControlNext.set(rec.operationId,Date.now()+CONTROL_POLL_MS);
      state.controlBusy.add('oc:'+rec.operationId);
      try {
        const out=await ocApi.poll(rec);
        if (ocControlSettled(out) && !out.handledOutcome) {
          const note=ocControlNote(out), failure=ocControlError(out);
          if (state.tune?.executionId === out.intent?.target?.sessionId) { state.tune.status=note; state.tune.error=failure; state.tune.next=0; }
          else notice(note,failure);
          ocApi.save({...out,handledOutcome:true,note});
          if (out.intent?.operation === 'interrupt') void Promise.all([observeState(),phoneReadChat()]);
        }
      } catch (e) { /* A missing receipt stays query-only; the record is retained. */ }
      finally { state.controlBusy.delete('oc:'+rec.operationId); }
    }
  }
  function renderInterrupt() {
    const t=state.target, opencode=backendOf(t) === 'opencode';
    const waiting=opencode ? ocPendingControl(t,'interrupt') : pendingControl(t,'interrupt'), working=opencode ? null : busy(t?.liveState);
    // An OpenCode Manager has no idle-only refusal: the native interrupt is available on a validated target.
    $('interrupt').disabled=state.interruptSending || !!waiting ||
      (opencode ? !ocReady(t) : !writable(t) || !working);
    text($('interrupt-caption'),state.interruptSending ? 'Requesting Interrupt…' : waiting ? 'Interrupt requested · checking its receipt' :
      opencode ? (!ocReady(t) ? 'Choose a validated OpenCode Manager first' : "Stop the Manager's current turn now") :
      !registered(t) ? 'Choose a Manager first' : !writable(t) ? 'Nothing to interrupt: the Manager is not running' :
      !working ? 'Nothing to interrupt: the Manager is idle' : "Stop the Manager's current turn now");
  }
  // @beacon[
  //   id=opc-pane@phoneInterrupt,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The composer menu's no-confirm emergency Interrupt for a Claude Manager: fresh state and exact selected Manager/generation, one saved native control intent, existing receipt polling (replied is acknowledged, not background settlement), timestamped status and normal refresh. Never reconnects/closes a session or changes the draft; Send stays independent. A selected OpenCode Manager takes phoneInterruptOpenCode instead (one native interrupt, no idle gate). Its state preflight waits out a host gap (stateThroughGap); a POST is never repeated.,
  // ]
  async function phoneInterrupt() {
    setMoreMenu(false);
    const t=state.target && {...state.target}, revision=state.selectionRevision;
    if (backendOf(t) === 'opencode') return phoneInterruptOpenCode(t);
    if (!registered(t)) return notice('Choose a Manager to interrupt.');
    if (state.interruptSending) return;
    const previous=pendingControl(t,'interrupt');
    if (previous) { notice(controlNote(previous),controlError(previous)); void pollControls(); return; }
    let op, posted=false;
    state.interruptSending=true; renderInterrupt();
    try {
      const unmoved=()=>{
        if (state.selectionRevision !== revision || state.target?.targetRef !== t.targetRef || state.target?.generation !== t.generation)
          throw new Error('selected Manager changed; Interrupt not submitted');
      };
      const data=await stateThroughGap(t,unmoved);
      unmoved();
      if (data.source !== 'host' || data.role !== 'Manager') throw new Error('host Manager authority missing');
      state.target={...t,capabilities:data.capabilities,lifecycle:data.lifecycle,liveState:data.liveState,liveStateAt:Date.now()}; renderState(data);
      if (!writable(state.target) || !busy(data.liveState)) return notice('Nothing to interrupt: the Manager is idle.');
      op={schemaVersion:1,target:{...identity(t),source:'host',role:'Manager',uuid:t.uuid,title:t.title},requestId:crypto.randomUUID(),
        operation:'interrupt',createdAt:Date.now(),settled:false};
      saveControl(op);
      posted=true;
      const reply=envelope(await request('/api/claude/control',{...identity(t),requestId:op.requestId,operation:'interrupt',
        reason:'Explicit phone pane operator Interrupt'}),t);
      applyControlReceipt(op,reply.controlReceipt);
      notice(controlNote(op),controlError(op));
    } catch (e) {
      if (op && posted) {
        op.refused=REFUSED.has(e.status); op.error=e.message;
        try { saveControl(op); } catch (_) {}
      }
      notice(op && posted ? controlNote(op) : 'Interrupt not submitted: '+e.message,true);
      if (RESYNC.has(e.code)) state.nextList=0;
    } finally {
      if (op) op.nextPoll=Date.now()+CONTROL_POLL_MS;
      state.interruptSending=false; renderInterrupt();
      void Promise.all([observeState(),phoneReadChat()]);
    }
  }
  // @beacon[
  //   id=opc-pane@phoneInterruptOpenCode,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The composer menu's no-confirm Interrupt for a validated OpenCode Manager: a fresh GET-only authority/witness read, one saved control intent (operation interrupt, no model), ONE native interrupt request and then only receipt queries of that same operation; there is no idle-only gate, no retry and no reconnect, the draft and Send stay independent, and an uncertain reply is never repeated against a later turn.,
  // ]
  async function phoneInterruptOpenCode(t) {
    if (state.interruptSending) return;
    const revision=state.selectionRevision, epoch=state.selectionEpoch, selected=state.selected,
      witnessBefore=state.target?.witness, sid=t.sessionId || mid(t);
    const previous=ocPendingControl(t,'interrupt');
    if (previous) { notice(ocControlNote(previous),ocControlError(previous)); void pollOcControls(); return; }
    state.interruptSending=true; renderInterrupt();
    try {
      if (!ocApi) throw new Error('OpenCode Manager support is not loaded');
      const data=await ocApi.request('manager?'+new URLSearchParams({id:sid}));
      if (revision !== state.selectionRevision || epoch !== state.selectionEpoch || selected !== state.selected || mid(state.target) !== sid)
        throw new Error('selected Manager changed; Interrupt not submitted');
      if (!ocApi.valid(data.target) || data.target.sessionId !== sid) throw new Error('OpenCode Manager authority missing');
      if (witnessBefore && data.target.witness !== witnessBefore)
        throw new Error('OpenCode Manager creation/directory witness changed; Interrupt not submitted');
      state.target={...state.target,...data,backend:'opencode',sessionId:sid,target:undefined,witness:data.target.witness,
        busy:typeof data.busy === 'boolean' ? data.busy : null,busyAt:Number.isFinite(data.observedAt) ? data.observedAt*1000 : Date.now(),
        context:data.context || null};
      delete state.target.target;
      renderState(data);
      const local={page:state.page,selectionRevision:revision,draftRevision:state.draftRevision,selected,
        selectionEpoch:epoch,backend:'opencode',sessionId:sid,witness:data.target.witness};
      const rec=await ocApi.begin('control',{target:{backend:'opencode',sessionId:sid,witness:data.target.witness},operation:'interrupt',model:null},local);
      if (revision !== state.selectionRevision || epoch !== state.selectionEpoch || selected !== state.selected ||
          (witnessBefore && state.target?.witness !== data.target.witness)) {
        ocApi.release(rec);
        return notice('Manager changed before the Interrupt was sent; not submitted.',true);
      }
      const out=await ocApi.execute(rec);
      const note=ocControlNote(out);
      notice(note,ocControlError(out));
      if (ocControlSettled(out)) { try { ocApi.save({...out,handledOutcome:true,note}); } catch (_) {} }
      state.ocControlNext.set(out.operationId,Date.now()+CONTROL_POLL_MS);
    } catch (e) {
      notice('Interrupt not submitted: '+e.message,true);
      if (e.outcome === 'changedBinding') state.nextList=0;
    } finally {
      state.interruptSending=false; renderInterrupt();
      void Promise.all([observeState(),phoneReadChat()]);
    }
  }
  function phoneOpenTune(executionId) {
    const row=state.managers.find(t=>mid(t) === executionId); if (!row) return;
    setMoreMenu(false); setChatMenu(false); setNewForm(false); $('draft').blur();
    const backend=backendOf(row);
    if (state.tune?.executionId !== executionId || state.tune?.backend !== backend)
      state.tune={executionId,backend,data:null,error:false,readError:null,
        pick:backend === 'opencode' ? {model:null,variant:null} : {model:null,effort:null},
        picked:backend === 'opencode' ? {model:false,variant:false} : {model:false,effort:false},
        models:[],next:0,reading:false,busy:false,status:''};
    $('tune').hidden=false; document.body.classList.add('m-tune-open');
    renderTune(); void readTune();
  }
  function closeTune() { state.tune=null; $('tune').hidden=true; document.body.classList.remove('m-tune-open'); }
  async function readTune() {
    const tune=state.tune, row=tuneRow(tune);
    if (!tune || !row || tune.reading || Date.now() < tune.next) return;
    if (tune.backend === 'opencode') return readOcTune(tune);
    tune.reading=true;
    try {
      const data=envelope(await request('/api/claude/state?'+query(row)),row);
      if (state.tune === tune) { tune.data=data; tune.readError=null; }
    } catch (e) { if (state.tune === tune) { tune.data=null; tune.readError=e.message; } }
    finally { tune.reading=false; tune.next=Date.now()+TUNE_READ_MS; }
    if (state.tune === tune) renderTune();
  }
  // What Apply would do now, or why it waits.
  function tunePlan(tune=state.tune) {
    const row=tuneRow(tune), data=tune?.data?.targetRef === row?.targetRef ? tune.data : null;
    const live=data ? {...row,lifecycle:data.lifecycle,capabilities:data.capabilities,liveState:data.liveState} : row;
    const now=settingsReadback(live?.liveState,!!tune?.readError);
    const block=!row ? 'This Manager is no longer listed.' :
      tune.busy ? '' :
      ['sleeping','ended'].includes(live.lifecycle) ? 'Sleeping: send it a message to wake it, then change its model or thinking.' :
      live.lifecycle === 'pending' ? 'Still starting: its model and thinking can be changed once it is ready.' :
      !writable(live) ? 'Its controls are not available right now.' :
      pendingControl(row) ? 'The last change is still waiting for its readback; it is checked, never repeated.' :
      state.sending ? 'A Send is in flight; try again in a moment.' :
      busy(live.liveState) ? 'Working on its own turn: try again when the turn finishes.' : '';
    const changes=[];
    // A field Dan touched counts even when it equals an unverified value; untouched fields follow the readback.
    const changed=key=>tune?.pick[key] && (tune.pick[key] !== now[key] || (tune.picked[key] && now.verdict !== 'applied'));
    if (changed('model')) changes.push({operation:'set_model',value:tune.pick.model});
    if (changed('effort')) changes.push({operation:'apply_effort',value:tune.pick.effort});
    return {row,live,now,block,changes};
  }
  function renderTune() {
    const tune=state.tune; if (!tune) return;
    if (tune.backend === 'opencode') return renderOcTune();
    const ocBox=$('tune-oc'); if (ocBox) ocBox.hidden=true;
    $('tune-efforts').hidden=false; $('tune-model-box').hidden=false; $('tune-effort-label').hidden=false;
    // Untouched choices follow the readback first, so the plan below compares the current picks.
    const follow=tunePlan(tune).now;
    for (const key of ['model','effort']) if (!tune.picked[key] && follow[key]) tune.pick[key]=follow[key];
    const {row,now,block,changes}=tunePlan(tune);
    text($('tune-for'),row?.title || tune.executionId);
    const line=$('tune-now');
    text(line,tune.readError ? 'Settings unavailable: '+tune.readError : !tune.data && !row?.liveState ? 'Reading its settings…' :
      (now.model ? modelName(now.model) : 'Model unknown')+' · thinking '+(now.effort || 'unknown')+' · '+
      (now.verdict === 'applied' ? 'applied' : now.verdict === 'unverified' ? '⚠ settings unverified' : 'pending'));
    line.dataset.state=tune.readError ? 'pending' : now.verdict;
    // An applied model this phone does not list still shows as itself (the desktop adds an option too).
    const models=$('tune-models');
    if (now.model && ![...models.children].some(b=>b.dataset.value === now.model)) {
      const extra=element('button',now.model); extra.type='button'; extra.setAttribute('role','radio'); extra.dataset.value=now.model; models.append(extra);
    }
    for (const [group,key] of [[$('tune-efforts'),'effort'],[models,'model']]) for (const b of group.children) {
      b.setAttribute('aria-checked',String(b.dataset.value === tune.pick[key]));
      b.dataset.current=String(now.verdict === 'applied' && b.dataset.value === now[key]);
      b.disabled=tune.busy;
    }
    text($('tune-model-name'),modelName(tune.pick.model));
    const apply=$('tune-apply'), effort=changes.find(c=>c.operation === 'apply_effort'), model=changes.find(c=>c.operation === 'set_model');
    text(apply,tune.busy ? 'Applying…' : model && effort ? 'Apply model, then thinking' : model ? 'Apply model · '+modelName(model.value) :
      effort ? 'Apply thinking · '+effort.value : 'Nothing to apply');
    apply.disabled=tune.busy || !!block || !changes.length;
    notice(block,false,'tune-note');
    notice(tune.status,tune.error,'tune-status');
  }
  function pickTune(key, value) {
    const tune=state.tune; if (!tune || tune.busy || !value) return;
    tune.pick[key]=value; tune.picked[key]=true; tune.status=''; tune.error=false; renderTune();
  }
  // One native control, as the desktop's controlClaude sends it.
  async function phoneControl(tune, operation, value) {
    const t={...tuneRow(tune)};
    if (!registered(t)) throw new Error('this Manager is no longer listed');
    const open=()=>{ if (state.tune !== tune) throw new Error('sheet closed'); };
    const data=await stateThroughGap(t,open);
    open();
    if (data.source !== 'host' || data.role !== 'Manager') throw new Error('host Manager authority missing');
    tune.data=data;
    if (!writable({...t,capabilities:data.capabilities})) throw new Error('its controls are not available ('+(data.lifecycle || 'not ready')+')');
    if (busy(data.liveState)) throw new Error('the Manager is busy with its own turn; try again when it finishes');
    if (pendingControl(t)) throw new Error('the previous change is still pending; it is checked, never repeated');
    const op={schemaVersion:1,target:{...identity(t),source:'host',role:'Manager',uuid:t.uuid,title:t.title},requestId:crypto.randomUUID(),
      operation,value,createdAt:Date.now(),settled:false};
    saveControl(op); // saved and read back before the POST; a storage failure posts nothing
    try {
      const reply=envelope(await request('/api/claude/control',{...identity(t),requestId:op.requestId,operation,
        ...(operation === 'set_model' ? {model:value} : {effort:value})}),t);
      applyControlReceipt(op,reply.controlReceipt);
    } catch (e) {
      op.refused=REFUSED.has(e.status); op.error=e.message;
      try { saveControl(op); } catch (_) {}
    }
    op.nextPoll=Date.now()+CONTROL_POLL_MS;
    return op;
  }
  // @beacon[
  //   id=opc-pane@phoneApplyTune,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The sheet's Apply for a Claude Manager: the changed model and/or thinking as the desktop's set_model / apply_effort controls (model first; thinking only once the model is verified applied), each after a fresh not-busy state read with its requestId saved before the POST; the sheet reports applied only from the host's readback, pending ones are polled by receipt. An OpenCode sheet takes applyOcTune (one catalog model+variant intent, no busy refusal). Each state preflight waits out a host gap (stateThroughGap); a POST is never repeated.,
  // ]
  async function phoneApplyTune() {
    const tune=state.tune; if (!tune || tune.busy) return;
    if (tune.backend === 'opencode') return applyOcTune();
    const plan=tunePlan(tune); if (plan.block || !plan.changes.length) return;
    tune.busy=true; tune.status='Applying '+plan.changes.map(c=>c.operation === 'set_model' ? 'model '+modelName(c.value) : 'thinking '+c.value).join(', then ')+'…'; tune.error=false;
    renderTune();
    try {
      let last=null;
      for (const [i,change] of plan.changes.entries()) {
        const key=change.operation === 'set_model' ? 'model' : 'effort';
        // A model switch can move the thinking level with it: skip a thinking change it already made.
        if (last?.receipt?.effective?.[key] === change.value) { tune.picked[key]=false; continue; }
        const op=last=await phoneControl(tune,change.operation,change.value);
        if (state.tune !== tune) return;
        tune.status=controlNote(op); tune.error=!!op.refused || (op.settled && !op.receipt?.applied);
        // An applied choice is no longer a local edit: that field follows the readback again. A pending,
        // refused or unapplied one stays shown as chosen (Apply retries it once nothing is pending).
        if (op.receipt?.applied) tune.picked[key]=false;
        if (!op.receipt?.applied) {
          if (i < plan.changes.length-1 && !op.refused && !op.settled) tune.status+=' Thinking waits until the model shows applied; then tap Apply again.';
          break;
        }
      }
    } catch (e) {
      if (state.tune === tune) { tune.status='Not submitted: '+e.message+' · nothing changed.'; tune.error=true; }
      if (RESYNC.has(e.code)) state.nextList=0;
    } finally {
      tune.busy=false; tune.next=0;
      if (state.tune === tune) { renderTune(); void readTune(); }
    }
  }
  // ⋯ More: the rarely used actions in a small menu above the button row. One composer menu at a time: every caller
  // that closes this one (a view change, a sheet opening, a tap elsewhere) closes Refine…'s too.
  function setMoreMenu(open) {
    if (open) renderInterrupt();
    $('more-menu').hidden=!open; $('more').setAttribute('aria-expanded',String(open));
    $('refine-choices').hidden=true; $('refine-menu').setAttribute('aria-expanded','false');
  }
  // @beacon[
  //   id=opc-pane@setChatMenu,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The chat row's ⋯ (between ⤒ First and maximize, which stay in the row): a drop-down holding ＋ New Manager, ↳ new sub-session, the 🧠 current-round/keep-open switch and the ↕ full-height switch, each with its own id and handler. A launch item closes it as its form opens; a switch keeps it open, lit or not, showing the new mode. A tap outside, Escape, ⋯ again, a view change or the model sheet closes it.,
  // ]
  function setChatMenu(open) {
    $('chat-menu').hidden=!open; $('chat-more').setAttribute('aria-expanded',String(open));
  }
  // @beacon[
  //   id=opc-pane@setRefineMenu,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Refine…'s pop-up (Leg 11: the bottom row is Refine… · ⋯ · Send · maximize), the ⋯ menu's kind, over the text box and moving nothing: a tap on Refine… opens its six choices, unless a Refine is running on this draft (Refine… reads Cancel, and that tap cancels it). On the left each action alone, on the right the same then Send: Refine and After --- (phoneRefine, as their buttons were), Refine, then Send and After ---, then Send (phoneRefineAndSend, as RA&S was, held as Send is), Structure pass (structurePassNow: one pass over the whole draft now) and Structure pass, then Send (sendDictated: the pass, then Send, with Send now and ✕ Cancel send). A choice closes it, then runs; a tap outside, Escape, the button again or ⋯ closes it. Its items take the ⋯ items' ordinary click, the press hold and the live-keyboard range guard (wirePasteSelection); Refine… itself acts on its lift (wireTapOnLift).,
  // ]
  function setRefineMenu(open) {
    setMoreMenu(false);
    $('refine-choices').hidden=!open; $('refine-menu').setAttribute('aria-expanded',String(open));
  }
  // Refine… → Structure pass: one pass over the whole draft now (the final pass's rule, whatever the length, after any pass
  // in flight); its edits land as any pass's do (the flash, the bar's ↶). Nothing is sent.
  async function structurePassNow() {
    const id=drafts ? drafts.activeId() : null;
    if (!structure) { notice('🧱 The structure pass is not available on this page: reload it.',true); return 'refused'; }
    if (!String(draftText(id) || '').trim()) { notice('🧱 Nothing to structure: the draft is empty.'); return 'empty'; }
    notice('🧱 Structure pass: reviewing the whole draft…',false,'status',true);
    const out=await structure.finalPass(id);
    if (out?.outcome === 'current') notice('🧱 The draft is as the last structure pass left it: nothing more to do.',false,'status',true);
    return out?.outcome;
  }
  // ＋ New Manager: the desktop's New Manager (app.js openNewManager / launchNewManager /
  // adoptLaunchedManager), phone-sized: the same defaults route, the same one launch request and
  // reply checks, the same lost-reply rule. The new Manager is selected in the chip row as soon as
  // the list carries it, before it has any message; the first Send waits for it to be ready.
  const LAUNCH_WATCH_MS=10*60*1000;
  const ocLaunch={models:[],agents:[],agent:'manager',mcp:null,loaded:false,reading:false,error:null};
  // The choices stay in the launch's box after it closes; its status lives outside both boxes.
  function newStatus(value, error=false) { notice(value,error,$('new-choices')?.parentNode === $('sub-choices-slot') ? 'sub-status' : 'new-status'); }
  // ＋ New Manager and ↳ share ONE set of runtime/model/thinking controls (#m-new-choices): it moves into the box
  // being opened, so a sub-session offers exactly New Manager's choices. One box is open at a time.
  function placeChoices(slot) {
    const choices=$('new-choices'), home=$(slot);
    if (choices && home && choices.parentNode !== home) home.append(choices);
  }
  function newRuntime() { return $('new-runtime')?.value === 'opencode' ? 'opencode' : 'claude'; }
  function ocLaunchModel() {
    const raw=$('new-oc-model')?.value, i=Number(raw);
    return raw !== '' && raw != null && Number.isInteger(i) ? ocLaunch.models[i] || null : null;
  }
  function newRef() {
    const model=ocLaunchModel(); if (!model) return null;
    const variant=$('new-oc-variant')?.value || '';
    return {providerID:model.providerID,id:model.id,...(variant ? {variant} : {})};
  }
  function newChoice() {
    if (newRuntime() === 'opencode') {
      text($('new-choice'), ($('new-agent')?.value || ocLaunch.agent || 'manager')+' · '+(newRef() ? ocName(newRef()) : 'choose a model'));
      return;
    }
    text($('new-choice'),($('new-model').value.trim() || 'claude-opus-5-5')+' · '+($('new-effort').value || 'xhigh'));
  }
  // Runtime choice: the native Claude form fields or the real OpenCode catalog/persona fields, one at a time.
  function showRuntimePanels() {
    const open=newRuntime() === 'opencode';
    $('new-claude-fields').hidden=open; $('new-oc-fields').hidden=!open;
    if (open && !ocLaunch.loaded && !ocLaunch.reading) void loadOcLaunchDefaults();
    if (state.launch) renderNewManager();
    newChoice();
  }
  function fillOcLaunchVariants() {
    const select=$('new-oc-variant'), model=ocLaunchModel(), variants=model ? Object.keys(model.variants || {}) : [], previous=select.value;
    if (globalThis.opcModelPicker && !model) { newChoice(); return; }
    select.replaceChildren(element('option','model default'));
    select.firstChild.value='';
    for (const v of variants) { const option=element('option',v); option.value=v; select.append(option); }
    const picker=globalThis.opcModelPicker?.get($('new-oc-model'));
    const modelKey=ocModelKey(model), saved=select.dataset.model !== modelKey || picker?.canDefault() ? picker?.preferredVariant() : null;
    select.value=saved ?? (variants.includes(previous) ? previous : variants.includes('medium') ? 'medium' : variants[0] || '');
    select.dataset.model=modelKey;
    newChoice();
  }
  // @beacon[
  //   id=opc-pane@loadOcLaunchDefaults,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone New Manager and Sub-session share the real workspace catalog and a searchable subscription-labelled saved/recent picker with original catalog indexes and coupled thinking; persona and MCP information retain their existing launch semantics.,
  // ]
  async function loadOcLaunchDefaults() {
    if (!ocApi || ocLaunch.reading || ocLaunch.loaded) return;
    ocLaunch.reading=true;
    try {
      const data=await ocApi.request('launch-defaults');
      ocLaunch.models=Array.isArray(data.models) ? data.models.filter(m=>m && m.providerID && m.id) : [];
      ocLaunch.agents=Array.isArray(data.agents) ? data.agents.filter(a=>typeof a === 'string') : [];
      ocLaunch.agent=typeof data.agent === 'string' ? data.agent : 'manager';
      ocLaunch.mcp=Array.isArray(data.mcp) ? data.mcp : data.mcp || null;
      ocLaunch.loaded=true; ocLaunch.error=null;
      const agent=$('new-agent'), previousAgent=agent.value;
      agent.replaceChildren();
      for (const name of (ocLaunch.agents.length ? ocLaunch.agents : ['manager','manager-gpt'])) { const option=element('option',name); option.value=name; agent.append(option); }
      agent.value=ocLaunch.agents.includes(previousAgent) ? previousAgent : ocLaunch.agent;
      const model=$('new-oc-model');
      const picker=globalThis.opcModelPicker?.mount(model,{optionValue:(m,i)=>String(i),changed:()=>fillOcLaunchVariants()});
      if (picker) picker.update(ocLaunch.models);
      else {
        model.replaceChildren();
        for (const [i,m] of ocLaunch.models.entries()) {
          const option=element('option',(m.name || m.id)+(m.providerID ? ' · '+m.providerID : ''));
          option.value=String(i); model.append(option);
        }
        if (!ocLaunch.models.length) { const option=element('option','No catalog model available'); option.value=''; model.append(option); }
      }
      fillOcLaunchVariants();
      const mcp=$('new-mcp');
      text(mcp,ocLaunch.mcp === null ? 'MCP state was not reported for this workspace; it is information only.' :
        ocLaunch.mcp.length ? 'MCP: '+ocLaunch.mcp.map(r=>r.name+(r.status ? ' ('+r.status+')' : '')).join(', ')+' · tools connect on its first turn in this folder.' :
        'No MCP servers are configured for this workspace.');
    } catch (e) {
      ocLaunch.error=e.message;
      newChoice();
      if (newRuntime() === 'opencode') newStatus('OpenCode launch defaults unavailable: '+e.message+' · type and Start remain yours; nothing is sent.',true);
    } finally { ocLaunch.reading=false; }
  }
  function setNewForm(open) {
    $('new-form').hidden=!open; $('new').setAttribute('aria-expanded',String(open));
    if (open) restoreAdded('new');
  }
  function renderNewManager() {
    const launching=state.launch?.phase === 'launching' &&
      (state.launch.runtime === 'opencode' ? newRuntime() === 'opencode' : newRuntime() === 'claude');
    // Native Claude keeps its original rule: only an in-flight native launch disables Start. An unresolved OC launch
    // holds Start only while the OpenCode runtime is the one shown; switching to Claude is never held by it.
    const ocHeld=state.launch?.runtime === 'opencode' && newRuntime() === 'opencode';
    // A form's Start/Send also waits while its own added box refines, as the composer's Send waits for its Refine.
    $('new-start').disabled=launching || ocHeld || addedRuns.has('new'); text($('new-start'),launching ? 'Starting…' : 'Start');
    $('new').dataset.busy=String(!!state.launch); $('chat-more').dataset.busy=String(!!state.launch);  // ＋ pulses inside ⋯, so ⋯ does too
    if ($('sub-send')) { $('sub-send').disabled=state.launch?.phase === 'launching' || addedRuns.has('sub'); text($('sub-send'),state.launch?.phase === 'launching' ? 'Starting…' : 'Send'); }
    for (const which of Object.keys(ADDED)) paintAdded(which);
  }
  // @beacon[
  //   id=opc-pane@phoneSaveNativeLaunch,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Persists a native launch's exact UUID and edited opening before its POST; reload only watches that UUID. Its opening stays here through adoption/readiness until the Send journal owns it or it is handed back to a draft.,
  // ]
  function saveNativeLaunch(launch) {
    try { write(KEYS.launch,JSON.stringify({uuid:launch.uuid,name:launch.name,started:launch.started,phase:launch.phase,
      selectionRevision:launch.selectionRevision,...(typeof launch.opening === 'string' ? {opening:launch.opening} : {})})); }
    catch (e) { notice('Launch first message is kept on this page but could not be saved: '+e.message,true); }
  }
  function forgetNativeLaunch(launch) {
    try { if (JSON.parse(read(KEYS.launch) || 'null')?.uuid === launch?.uuid) localStorage.removeItem(KEYS.launch); }
    catch (_) { /* a retained watch is query-only */ }
  }
  function restoreNativeLaunch() {
    try {
      const saved=JSON.parse(read(KEYS.launch) || 'null');
      if (!saved || state.launch) return;
      if (UUID.test(saved.uuid || '') && typeof saved.name === 'string' && ['launching','waiting'].includes(saved.phase))
        state.launch={...saved,phase:'waiting',selectionRevision:state.selectionRevision};
      else { if (typeof saved.opening === 'string') openingNotSent(null,saved.opening,'the saved launch watch ended'); forgetNativeLaunch(saved); }
    } catch (_) { /* retain unreadable storage rather than deleting Dan's words */ }
  }
  async function phoneOpenNewManager() {
    setMoreMenu(false); setChatMenu(false); setSubForm(false); placeChoices('new-choices-slot'); setNewForm(true); showRuntimePanels();
    subStatus('');
    void loadFirstMessages(true).catch(e=>newStatus('Default first messages unavailable ('+e.message+'); a launch now sends none.',true));
    if (state.launch) return; // its own status line is already saying how the launch goes
    newStatus('A fresh conversation with today’s Manager prompt; its first message goes out when it is ready.'+(state.target ? ' '+state.target.title+' keeps running untouched.' : ''));
    try {
      const d=await request('/api/claude/launch-defaults');
      if (!$('new-name').value) $('new-name').value=typeof d.name === 'string' ? d.name : '';
      if (typeof d.model === 'string' && !$('new-model').dataset.chosen) $('new-model').value=d.model;
      if (typeof d.effort === 'string' && !$('new-effort').dataset.chosen) $('new-effort').value=d.effort;
    } catch (e) { if (!$('new-name').value) newStatus('Suggested name unavailable ('+e.message+'); type one, e.g. Manager-Session-183.',true); }
    newChoice();
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone native launch closes its New Manager or ↳ box synchronously and persists its UUID/opening before one POST; reload observes without repeating it. A positively accepted launch clears only the captured session-start words once that exact opening is verified in its local launch record; uncertain or failed launches and later edits keep them. Refusal or replacement hands the edited opening back, waiting retains it through adoption/readiness for the one Send route. A late reply names a choice made meanwhile rather than claiming the new Manager is being selected. given = {name, opening, sub} from ↳.,
  // ]
  async function phoneLaunchManager(given={}) {
    if (state.launch && state.launch.runtime !== 'opencode' && state.launch.phase === 'launching') return false;
    if (newRuntime() === 'opencode') return phoneLaunchOpenCode(given);
    const setForm=given.sub ? setSubForm : setNewForm;
    // Free entry: any model the host's own launch rule accepts (a new release needs no phone change).
    const name=String(given.name ?? $('new-name').value).trim(), model=$('new-model').value.trim() || 'claude-opus-5-5', effort=$('new-effort').value || 'xhigh';
    if (!name) { newStatus('Type a name first, e.g. Manager-Session-183.',true); return false; }
    if (!globalThis.crypto?.randomUUID) { newStatus('This browser cannot allocate a session UUID; nothing was launched.',true); return false; }
    $('new-name').blur();
    const launch={uuid:crypto.randomUUID(),name,model,effort,phase:'launching',started:Date.now(),selectionRevision:state.selectionRevision};
    setForm(false);
    if (state.launch?.opening) {
      openingNotSent(null,state.launch.opening,'another launch took its place');
      delete state.launch.opening; forgetNativeLaunch(state.launch);
    }
    state.launch=launch; renderNewManager();
    const added=captureAdded(given.sub ? 'sub' : 'new');
    const opening=given.opening ?? await newOpening(name);
    if (opening) launch.opening=opening;
    saveNativeLaunch(launch);
    newStatus('Starting '+name+' …'+(state.target ? ' '+state.target.title+' keeps running untouched.' : ''));
    let accepted=false;
    try {
      const data=await request('/api/claude/launch-manager',{schemaVersion:1,backend:'claude',nativeUuid:launch.uuid,name,model,effort},{budget:null});
      if (data.uuid !== launch.uuid || data.executionId !== 'cc-'+launch.uuid) throw new Error('the launch answered a different session; nothing selected');
      launch.phase='waiting'; accepted=true;
      newStatus(name+' started'+(data.hostStarted ? ' (the Claude host was not running, so it was started first)' : '')+
        (state.selectionRevision === launch.selectionRevision ? ' · selecting it…' : ' · not selected because you chose another Manager.'));
    } catch (e) {
      if (e.status === 502 || e.name === 'AbortError') {
        // The request may be with the host already; the browser UUID makes a repeat harmless.
        launch.phase='waiting';
        newStatus('No reply yet ('+e.message+'). If the launch went through, '+name+' appears in the list and is selected automatically.');
      } else {
        launch.phase='failed';
        setForm(true);
        newStatus('New Manager not started: '+e.message+' · nothing changed; your draft and current Manager are kept.',true);
      }
    }
    if (launch.phase === 'failed' && state.launch === launch) {
      if (launch.opening) openingNotSent(null,launch.opening,'the launch was refused');
      forgetNativeLaunch(launch); state.launch=null;
    } else if (state.launch === launch) saveNativeLaunch(launch);
    if (accepted && state.launch === launch) {
      let saved=null; try { saved=JSON.parse(read(KEYS.launch) || 'null'); } catch (_) { /* words stay in their box */ }
      clearAddedAtLaunch(added,opening,saved?.uuid === launch.uuid && saved?.opening === opening);
    }
    renderNewManager();
    if (launch.phase === 'waiting') { state.nextList=0; await phoneLoadManagers(); }
    return launch.phase === 'waiting';
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchOpenCodeManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone OpenCode launch closes its New Manager or ↳ box before preparation and journals one exact create intent; a created receipt remembers its model/thinking in shared recent models without holding adoption. Only a created launch whose stored journal holds the exact opening clears its captured session-start words; later edits and failed or uncertain launches keep them. Refusal returns its opening without overwriting a draft; lost replies remain query-only. given = {name, opening, sub} from ↳.,
  // ]
  async function phoneLaunchOpenCode(given={}) {
    // A native launch in flight owns the one launch slot; an OpenCode launch owns it only while still launching. A
    // Claude runtime is free to start even if an OpenCode launch is unresolved (it is never held by that).
    if (state.launch && state.launch.runtime !== 'opencode') return false;
    if (state.launch?.runtime === 'opencode') { if (state.launch.phase !== 'launching') await adoptOcLaunched(); return false; }
    if (!ocApi) { newStatus('OpenCode Manager support is not loaded on this page; reload it. Nothing was started.',true); return false; }
    const name=String(given.name ?? $('new-name').value).trim(), agent=$('new-agent').value || 'manager', ref=newRef();
    if (!name) { newStatus('Type a name first, e.g. Manager-Session-183.',true); return false; }
    if (!ref) { newStatus('Choose an available model from the catalog first; nothing is started.',true); return false; }
    const setForm=given.sub ? setSubForm : setNewForm;
    $('new-name').blur();
    const launch={runtime:'opencode',name,agent,model:ref,phase:'launching',started:Date.now(),
      selectionRevision:state.selectionRevision,selectionEpoch:state.selectionEpoch,selectionMarker:state.selectionMarker,selected:state.selected,page:state.page,
      operationId:null,nativeId:null,record:null,polling:false};
    setForm(false);
    state.launch=launch; renderNewManager();
    const added=captureAdded(given.sub ? 'sub' : 'new');
    const opening=given.opening ?? await newOpening(name);
    if (opening) launch.opening=opening;
    newStatus('Starting '+name+' · OpenCode · '+agent+' · '+ocName(ref)+'.'+(opening ? ' Its first message goes out once it is selected.' : ' No opening turn is sent.')+(state.target ? ' '+state.target.title+' keeps running untouched.' : ''));
    let pendingLaunch=null;
    try {
      const record=await ocApi.begin('launch',{name,agent,model:ref},{
        page:state.page,selectionRevision:state.selectionRevision,draftRevision:state.draftRevision,selected:state.selected,
        selectionEpoch:state.selectionEpoch,selectionMarker:state.selectionMarker,backend:'opencode',sessionId:null,...(opening ? {opening} : {})});
      pendingLaunch={...launch,operationId:record.operationId,nativeId:record.nativeId,record,phase:'waiting'};
      if (state.launch === launch) state.launch=pendingLaunch;
      renderNewManager();
      const executed=await ocApi.execute(record);
      if (state.launch !== pendingLaunch) {
        ocApi.save({...executed,handledLaunch:true,note:'New Manager intent retained; a newer launch owns selection.'}); return;
      }
      state.launch={...state.launch,record:executed}; renderNewManager();
      if (executed.receipt?.state === 'created') {
        const held=ocApi.entries('launch').some(record=>record.operationId === executed.operationId && record.opening === opening);
        clearAddedAtLaunch(added,opening,held);
        await adoptOpenCodeLaunch(executed); return true;
      }
      if (['failed','conflict'].includes(executed.receipt?.state)) {
        setForm(true);
        if (launch.opening) openingNotSent(null,launch.opening,'the OpenCode launch failed');
        state.launch=null; renderNewManager();
        newStatus('New Manager not started: '+(executed.receipt?.detail || executed.receipt?.state)+' · nothing changed; your draft and current Manager are kept.',true);
        return false;
      }
      newStatus('Launch intent saved; the same operation is checked for its created receipt — never a second conversation.');
      return true;
    } catch (e) {
      setForm(true);
      if (state.launch === launch || state.launch === pendingLaunch) {
        if (launch.opening) openingNotSent(null,launch.opening,'the OpenCode launch did not finish');
        state.launch=null;
      } renderNewManager();
      newStatus('New Manager not started: '+e.message+' · saved intents are query-only; your draft and current Manager are kept.',true);
      return false;
    }
  }
  // @beacon[
  //   id=opc-pane@phoneAdoptOpenCodeLaunch,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Records a created OpenCode model/thinking once in shared recent choices then adopts that exact Manager unless a newer selection won; cancelled adoption returns its opening to a draft. The saved witness and first message survive reload until the one Send journal owns them.,
  // ]
  async function adoptOpenCodeLaunch(record) {
    if (state.launch?.operationId && record?.operationId && state.launch.operationId !== record.operationId) return;
    const launch=state.launch || {}, sid=record?.nativeId, target=record?.receipt?.target;
    const opening=typeof record.opening === 'string' && record.opening.trim() ? record.opening : null;
    if (!ocApi.valid(target) || target.sessionId !== sid) return notice('The launch answered a session whose exact identity did not verify; nothing selected. This intent is checked, never created again.',true);
    if (!record.modelChoiceRemembered) {
      globalThis.opcModelPicker?.remember(record.intent.model);
      record={...record,modelChoiceRemembered:true}; ocApi.save(record);
    }
    // Another tab's persisted selection epoch/target is authority too: never adopt into a selection this tab has not
    // seen (the same page can have two open phone tabs).
    const storedEpoch=Math.max(0,parseInt(read(KEYS.selectionEpoch) || '0',10) || 0), storedTarget=read(KEYS.target);
    if (storedEpoch !== state.selectionEpoch || (storedTarget && storedTarget !== state.selected) ||
         (launch.selectionMarker && (launch.selectionMarker !== state.selectionMarker || read(KEYS.selectionMarker) !== launch.selectionMarker))) {
      if (opening) openingNotSent(sid,opening,'another tab chose another Manager first');
      state.launch=null; renderNewManager();
      try { ocApi.save({...record,handledLaunch:true,note:'Another tab changed the selection; not adopted.'}); } catch (_) {}
      if (!opening) notice(launch.name+' started ('+sid+'); it was not selected because another tab changed the selection.');
      return;
    }
    const chosen=state.selected, revision=state.selectionRevision, epoch=state.selectionEpoch;
    const sameTarget=launch.selected === chosen;
    const sameRevision=launch.selectionRevision == null || launch.selectionRevision === revision;
    const sameEpoch=!Number.isSafeInteger(launch.selectionEpoch) || launch.selectionEpoch === epoch;
    if (!sameTarget || !sameRevision || !sameEpoch) {
      if (opening) openingNotSent(sid,opening,'you chose another Manager first');
      state.launch=null; renderNewManager();
      try { ocApi.save({...record,handledLaunch:true,note:'Another Manager/selection was chosen; not adopted.'}); } catch (_) {}
      if (!opening) notice(launch.name+' started ('+sid+'); it was not selected because you chose another Manager.');
      return;
    }
    let row=await revalidateOpenCodeManager(sid);
    if (!row) row={id:sid,backend:'opencode',sessionId:sid,kind:'manager',manager:true,role:'Manager',title:launch.name,
      agent:launch.agent,model:launch.model,witness:target.witness,busy:false};
      if (state.selectionEpoch !== epoch || state.selectionRevision !== revision || state.selected !== chosen ||
         (launch.selectionMarker && read(KEYS.selectionMarker) !== launch.selectionMarker)) {
      if (opening) openingNotSent(sid,opening,'the Manager choice changed during validation');
      if (state.launch === launch) state.launch=null; renderNewManager();
      try { ocApi.save({...record,handledLaunch:true,note:'Selection changed during identity revalidation; not adopted.'}); } catch (_) {}
      if (!opening) notice(launch.name+' started ('+sid+'); it was not selected because the Manager choice changed during validation.');
      return;
    }
    if (!state.managers.some(t=>mid(t) === sid)) state.managers=[...state.managers,row].sort(managerOrder);
    newStatus(''); setNewForm(false); renderList();
    await selectManager(sid);
    // Self-adoption updates the existing selection witness; a reload during readiness is still this
    // launch, not a new deliberate choice. Keep it unhandled until Send journals or hands back.
    const selectedRecord={...record,selected:state.selected,selectionEpoch:state.selectionEpoch,
      selectionMarker:state.selectionMarker,selectionRevision:state.selectionRevision};
    ocApi.save(selectedRecord);
    notice(launch.name+' is selected · '+(opening ? 'sending its first message…' : 'no opening turn was sent.'));
    launch.polling=true; // the one adoption owns readiness until Send journals or hands back
    if (opening) await phoneSendOpeningOpenCode(sid,opening,selectedRecord);
    else ocApi.save({...selectedRecord,handledLaunch:true});
    if (state.launch === launch) state.launch=null; renderNewManager(); $('new-name').value='';
  }
  // @beacon[
  //   id=opc-pane@adoptOcLaunched,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone query-only OpenCode launch observer: created receipts use existing adoption; explicit absent pane receipts retire this watch with creation unknown and hand back its opening once. Transient reads retain the same watch; no create or Send replay.,
  // ]
  async function adoptOcLaunched() {
    const launch=state.launch;
    if (!launch || launch.runtime !== 'opencode' || launch.phase === 'launching' || launch.polling) return;
    launch.polling=true;
    try {
      const record=launch.record || ocEntries('launch').find(r=>r.operationId === launch.operationId);
      if (!record) return;
      const out=await ocApi.poll(record);
      launch.record=out;
      if (out.handledLaunch || out.releasedAt) {
        if (state.launch === launch) state.launch=null; renderNewManager(); return;
      }
      if (out.receipt?.state === 'created') await adoptOpenCodeLaunch(out);
      else if (out.receiptMissingAt) {
        ocApi.save({...out,handledLaunch:true});
        if (state.launch === launch) state.launch=null; renderNewManager();
        const why='the pane launch receipt is missing; creation is unknown. Check Manager Sessions before sending';
        if (out.opening || launch.opening) openingNotSent(out.nativeId,out.opening || launch.opening,why,false,'Saved first message');
        else notice('OpenCode launch receipt missing · stopped checking this saved launch; creation is unknown. Check Manager Sessions before starting another.');
      }
       else if (['failed','conflict'].includes(out.receipt?.state)) {
        if (out.opening || launch.opening) openingNotSent(null,out.opening || launch.opening,'the OpenCode launch failed');
        ocApi.save({...out,handledLaunch:true});
        if (state.launch === launch) state.launch=null; renderNewManager();
        newStatus('New Manager not started: '+(out.receipt?.detail || out.receipt?.state)+' · nothing changed.',true);
      }
    } finally { launch.polling=false; }
  }
  // @beacon[
  //   id=opc-pane@restoreOpenCodeLaunch,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Restores a persisted OpenCode launch for query-only adoption of its exact ses_ id, including while its first message waits for readiness; failed or superseded launches return their opening to a draft, never overwrite Dan's draft or repeat create.,
  // ]
  // A launch persisted before a reload: poll/adopt the same native ses_ id only when the user did not choose another
  // Manager since; an unresolved intent is never re-created and never URLs a different session.
  function restoreOpenCodeLaunch() {
    if (!ocApi) return;
    try {
      const records=ocApi.entries('launch').filter(r=>!r.handledLaunch);
      const rec=records.at(-1); if (!rec) return;
      if (['failed','conflict'].includes(rec.receipt?.state)) {
        if (rec.opening) openingNotSent(rec.nativeId,rec.opening,'the OpenCode launch failed');
        ocApi.save({...rec,handledLaunch:true}); return;
      }
      const sameEpoch=(!Number.isSafeInteger(rec.selectionEpoch) || rec.selectionEpoch === state.selectionEpoch) &&
        (!rec.selectionMarker || rec.selectionMarker === state.selectionMarker);
      if (!sameEpoch || (rec.selected ?? null) !== (state.selected ?? null)) {
        if (rec.opening) openingNotSent(rec.nativeId,rec.opening,'you chose another Manager first');
        ocApi.save({...rec,handledLaunch:true,note:'Another Manager/selection was chosen; this launch was not adopted after reload.'});
        return;
      }
      state.launch={runtime:'opencode',name:rec.intent?.name,agent:rec.intent?.agent,model:rec.intent?.model,phase:'waiting',
        started:rec.createdAt,selectionRevision:null,selectionEpoch:rec.selectionEpoch ?? null,selectionMarker:rec.selectionMarker ?? null,selected:rec.selected ?? null,page:rec.page,
        operationId:rec.operationId,nativeId:rec.nativeId,record:rec,polling:false};
    } catch (_) { /* renderJournals shows an unreadable record */ }
  }

  // @beacon[
  //   id=opc-pane@phoneAdoptLaunched,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Selects a native launch as soon as its row appears and hands its opening to phoneSendOpening; its persisted copy stays through readiness until the Send journal owns it. A missing/failed row or choosing another Manager hands the text back to a Sendable draft, never over Dan's other draft.,
  // ]
  function adoptLaunched(rows) {
    const launch=state.launch, row=rows.get('cc-'+launch.uuid);
    if (launch.adopting) return;
    if (state.selectionRevision !== launch.selectionRevision) {
      if (launch.opening) openingNotSent('cc-'+launch.uuid,launch.opening,'you chose another Manager first');
      forgetNativeLaunch(launch); state.launch=null; renderNewManager();
      return newStatus(launch.name+' was not selected because you chose another Manager.');
    }
    if (!row) {
      if (Date.now()-launch.started > LAUNCH_WATCH_MS) {
        if (launch.opening) openingNotSent(null,launch.opening,launch.name+' did not appear in the Manager list');
        forgetNativeLaunch(launch);
        state.launch=null; renderNewManager();
        newStatus(launch.name+' did not appear in the Manager list; check: bash scripts/claude_host.sh call list',true);
      }
      return;
    }
    if (row.lifecycle === 'ended' || ['launch_failed','launch_blocked','exited'].includes(row.state)) {
      if (launch.opening) openingNotSent(row.executionId,launch.opening,launch.name+' did not start ('+String(row.state)+')');
      forgetNativeLaunch(launch); state.launch=null; renderNewManager();
      return newStatus(launch.name+' did not start ('+String(row.state)+'). The host’s incidents for it say why; your draft and Manager are unchanged.',true);
    }
    launch.adopting=true; $('new-name').value='';
    newStatus(''); setNewForm(false);
    void selectManager(row.executionId);
    notice(launch.name+' is selected'+(launch.opening ? ' · its first message goes out as soon as it is ready.' :
      writable(row) ? ' and ready for your first message.' : ' · starting up; your first Send waits until it is ready.'));
    if (launch.opening) void phoneSendOpening(row.executionId,launch.opening,launch);
    else { forgetNativeLaunch(launch); state.launch=null; renderNewManager(); } // no opening to hand off
  }
  // Dan's default first messages (GET/POST /api/claude/first-messages): one saved copy for the phone and the desktop,
  // read fresh for every launch (the last good copy if that read fails); fill puts them in New Manager's editor.
  async function loadFirstMessages(fill=false) {
    let data;
    try { data=await request('/api/claude/first-messages'); }
    catch (e) { if (state.firstMessages && !fill) return state.firstMessages; throw e; }
    if (typeof data.manager !== 'string' || typeof data.subSession !== 'string') throw new Error('first-message reply schema invalid');
    state.firstMessages=data;
    if (fill && $('first-manager')) { $('first-manager').value=data.manager; $('first-sub').value=data.subSession; }
    return data;
  }
  async function saveFirstMessages(restore) {
    try {
      const body=restore ? {manager:'',subSession:''} : {manager:$('first-manager').value,subSession:$('first-sub').value};
      const data=await request('/api/claude/first-messages',{schemaVersion:1,backend:'claude',...body});
      if (typeof data.manager !== 'string' || typeof data.subSession !== 'string') throw new Error('first-message reply schema invalid');
      state.firstMessages=data; $('first-manager').value=data.manager; $('first-sub').value=data.subSession;
      newStatus(restore ? 'Default first messages restored.' : 'Default first messages saved, for the phone and the desktop.');
    } catch (e) { newStatus('Default first messages not saved: '+e.message,true); }
  }
  // A ＋ New Manager launch's first message: the saved default with its number filled in, unless unticked, then Dan's own
  // paragraphs from the box under it (firstOpening; empty: the default alone, as before; unticked or unavailable: the
  // paragraphs alone). Unavailable: the launch goes ahead without one, and says so.
  async function newOpening(name) {
    const added=$('new-added')?.value || '';
    let text='';
    if ($('new-opening')?.checked !== false) {
      try {
        const order=globalThis.opcManagerOrder; if (!order?.opening) throw new Error('manager-order.js is not loaded');
        text=order.opening((await loadFirstMessages()).manager,name);
      } catch (e) { notice('First message unavailable ('+e.message+'); '+name+' starts '+(added.trim() ? 'with your paragraphs alone.' : 'without one.'),true); }
    }
    const opening=firstOpening(text,added);
    return opening.trim() ? opening : null;
  }
  // The first message with the words Dan added in the form's own box (manager-order.js firstMessage, one rule for both pages).
  function firstOpening(text, added, sub=false) {
    const order=globalThis.opcManagerOrder;
    if (order?.firstMessage) return order.firstMessage(text,added,sub);
    return added.trim() ? (text.trim() ? text.replace(/\s+$/,'')+'\n\n' : '')+added.trim() : text;
  }
  function setSubForm(open) {
    if (!$('sub-form')) return;
    $('sub-form').hidden=!open; $('new-sub').setAttribute('aria-expanded',String(open));
    if (open) restoreAdded('sub');
  }
  function subStatus(value, error=false) { notice(value,error,'sub-status'); }
  // @beacon[
  //   id=opc-pane@phoneOpenNewSub,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone ↳ names the newest primary's next letter (also remembered Claude names when its host is down), opens the saved first-message draft and restores the reason's own C8 words and Undo alternate (focused, with Refine, After ---, ⋯ and RA&S: phoneRefineAdded) with New Manager's shared runtime/model/thinking controls and clears the other box's external status. Send uses New Manager's launch and this text as its first message; the crisis route can be OpenCode/GPT.,
  // ]
  async function phoneOpenNewSub() {
    setMoreMenu(false); setChatMenu(false); setNewForm(false); placeChoices('sub-choices-slot'); setSubForm(true); subStatus(''); showRuntimePanels();
    notice('',false,'new-status');
    // Claude host down and no Claude chip listed: number from the Claude Managers this phone last saw as well.
    const remembered=state.claudeListError && !state.managers.some(t=>backendOf(t) === 'claude') ? rememberedClaudeNames() : [];
    const order=globalThis.opcManagerOrder, names=state.managers.map(managerNames).concat(remembered), next=order?.nextSub?.(names), form=$('sub-form');
    if (!next) {
      text($('sub-title'),'New sub-session'); form.dataset.name='';
      return subStatus(names.some(n=>order?.parse?.(...n)) ? 'The newest Manager-Session has no letter left after z.' :
        'No numbered Manager-Session in the list yet: nothing to start a sub-session of.',true);
    }
    text($('sub-title'),'Sub-session '+next.id+' of '+next.parent);
    const box=$('sub-text');
    if (form.dataset.name !== next.name || !box.value.trim()) {
      try { box.value=order.opening((await loadFirstMessages()).subSession,next.name); }
      catch (e) { return subStatus('Sub-session first message unavailable: '+e.message,true); }
    }
    form.dataset.name=next.name;
    // An OpenCode catalog failure already said so here (newStatus writes this box while it is open): keep it in view.
    if ($('sub-status').dataset.error !== 'true')
      subStatus((remembered.length ? 'Claude Managers are unavailable, so the number also counts the ones this phone last saw. ' : '')+
        'Say the reason in its own box (Refine, After --- and RA&S work there as in the text box), choose the runtime, model and thinking, then Send: it starts '+next.name+' with the first message and your reason after it.');
    // Dan dictates the reason into its own box (a page without it: at the end of the first message, as before).
    const words=$('sub-added') || box;
    words.focus(); try { words.setSelectionRange(words.value.length,words.value.length); } catch (_) { /* focus is enough */ }
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchNewSub,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Sub-session Send uses the selected runtime with its box as close/refusal-reopen owner; its first message is the (editable) opening with the reason from its own box after the colon (firstOpening; an empty reason box: the opening exactly as before). The persisted launch owns that text while waiting, then the one Send journal or a handed-back draft owns it, including after reload and when Dan's main draft is nonempty. The launch path clears the captured reason only after a verified accepted hand-off; a failed or uncertain launch keeps it.,
  // ]
  async function phoneLaunchNewSub() {
    const form=$('sub-form'), name=form.dataset.name, reason=$('sub-added'), opening=firstOpening($('sub-text').value,reason?.value || '',true);
    if (!name) return subStatus('Open ↳ again: no sub-session is named yet.',true);
    if (!opening.trim()) return subStatus('The first message is empty; nothing was started.',true);
    $('sub-text').blur(); reason?.blur(); subStatus('');
    if (await phoneLaunchManager({name,opening,sub:true})) { if (form.hidden) { $('sub-text').value=''; form.dataset.name=''; } }
    // The launch's own refusal is already in this box (newStatus); one said elsewhere (the page's status) is copied in.
    else if ($('sub-status').dataset.error !== 'true')
      subStatus('Not started.'+($('status').dataset.error === 'true' && $('status').textContent ? ' '+$('status').textContent : ''),true);
  }
  // ＋ New Manager's Start: the ordinary launch owns the verified hand-off of its captured paragraphs.
  async function phoneLaunchNewBox() {
    return await phoneLaunchManager();
  }
  // ---- The words Dan adds when he starts a session: ↳'s reason and ＋'s paragraphs, each in its own box under the first
  // message, with the text box's Refine, After ---, ⋯ (Paste, Undo Refine) and RA&S; the form's Send/Start is its Send.
  // One more ordinary host of phoneRefine's pieces: the shared passage rule (refinePassage, breakPassage), the selected
  // Manager's context read and checks (refineContext, sameManagerTarget, and phoneRefine's two frozen-pin checkpoints), refineRequest and opcRefineCore.callWithRetry with
  // this browser's settings. The first message itself never goes to Refine; the drafts, their jobs and Send are untouched.
  const ADDED={sub:{what:'the reason',start:'Send',send:'sub-send',status:'sub-status'},new:{what:'your paragraphs',start:'Start',send:'new-start',status:'new-status'}};
  // Each box's running Refine ({controller, mode, chained}) and its one other version ({text, kind}: 'original' = before its last
  // applied Refine, ⋯ → Undo Refine; 'refined' = a result that came after an edit, or the refined text after Undo: Use Refine result).
  const addedRuns=new Map(), addedAlt=new Map();
  // Each box's one 🎙 chunk-and-structure adapter (dictation-flow.js) and its one structure lane: chunks append to this
  // box and Refine their own passage, and every Finish structures the whole box; nothing here sends or starts a launch.
  const addedFlows=new Map(), addedLanes=new Map();
  // These are ordinary C8 tuples in the existing draft prefix, not another store or an index. Their non-pill target
  // keys are outside drafts.js's hex draft ids, so they never create a pill or replace its Restore slot.
  const addedEdits=new Map();
  let addedRecords=null, addedOwner=null;
  function addedRecordOwner() {
    if (addedRecords) return addedRecords;
    addedOwner=state.page;
    try {
      const key=NS+'drafts~tab';
      addedOwner=sessionStorage.getItem(key) || state.page;
      sessionStorage.setItem(key,addedOwner);
    } catch (_) { /* the same page-id fallback as the main drafts owner */ }
    const storage={
      get length(){return localStorage.length;},key:index=>localStorage.key(index),
      getItem:key=>localStorage.getItem(key),removeItem:key=>localStorage.removeItem(key),
      setItem:(key,value)=>write(key,value),
    };
    addedRecords=globalThis.opcEditRecords?.create({prefix:NS+'drafts:',storage,tabId:addedOwner,legacy:()=>null,
      // This host never retires another host's records, including exact Send snapshots. Its own superseded tuple
      // is released below only after the complete successor reads back, just as drafts.js's retirePast does.
      referenced:()=>true});
    return addedRecords;
  }
  function addedRecord(which) {
    const owner=addedRecordOwner(); if (!owner) return null;
    const held=addedEdits.get(which);
    if (held) return owner.read(held.record.id) || held;
    const entries=owner.read({targetKind:'main',key:'session-start:'+which,includeResolved:true});
    const chosen=entries.find(entry=>entry.record.owner === addedOwner) || entries[0];
    if (!chosen) return null;
    const entry=chosen.record.owner === addedOwner ? owner.restore(chosen,{claim:true}) || chosen : chosen;
    addedEdits.set(which,entry);
    return entry;
  }
  function restoreAdded(which) {
    const box=$(which+'-added'); if (!box) return;
    const entry=addedRecord(which);
    if (entry) {
      box.value=entry.record.text;
      const record=entry.record;
      if (typeof record.original === 'string') addedAlt.set(which,{text:record.original,kind:'original'});
      else if (typeof record.parked === 'string') addedAlt.set(which,{text:record.parked,kind:'refined'});
      else addedAlt.delete(which);
    }
    paintAdded(which);
  }
  // @beacon[
  //   id=opc-pane@phoneSaveAdded,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Persist one phone session-start box and its Undo or parked alternate through C8's existing API and draft prefix. Uses the main drafts per-tab owner, claims exact own versions on reload and only copies a foreign version on an edit. Every edit and dictated write saves synchronously with the existing quota-aware browser writer. Only a verified successor releases its own superseded tuples; memory-only failures keep the visible words and report in the form without holding Start or Send. No pill index Restore slot recorder or receipt changes.,
  // ]
  function saveAdded(which) {
    const box=$(which+'-added'), owner=addedRecordOwner(); if (!box || !owner) return;
    const previous=addedRecord(which), alt=addedAlt.get(which);
    if (!previous && !box.value && !alt) return;
    const patch={text:box.value,base:null,original:alt?.kind === 'original' ? alt.text : null,parked:alt?.kind === 'refined' ? alt.text : null};
    const mine=previous?.record.owner === addedOwner;
    const result=mine ? owner.transition(previous.record.id,patch) : owner.begin({targetKind:'main',key:'session-start:'+which,...patch});
    if (!result) return;
    addedEdits.set(which,result);
    if (result.outcome === 'memoryOnly') {
      addedSay(which,'These words are visible but not saved. Browser storage is full or unavailable; copy them before reloading.',true);
      return;
    }
    if (result.witness) {
      for (const entry of owner.read({targetKind:'main',key:'session-start:'+which,includeResolved:true}))
        if (entry.record.owner === addedOwner && entry.record.id === result.record.id && entry.record.rev < result.record.rev && entry.witness)
          owner.clear(entry.record.id,entry.witness,{released:true});
    }
  }
  function captureAdded(which) {
    const box=$(which+'-added');
    return {which,text:box?.value || '',alt:JSON.stringify(addedAlt.get(which) || null)};
  }
  function clearAddedAtLaunch(captured,opening,held) {
    if (!held || !captured || !opening || !opening.includes(captured.text.trim())) return;
    const box=$(captured.which+'-added');
    if (!box || box.value !== captured.text || JSON.stringify(addedAlt.get(captured.which) || null) !== captured.alt) return;
    box.value=''; addedAlt.delete(captured.which);
    saveAdded(captured.which); paintAdded(captured.which);
  }
  function addedSay(which, value, error=false) { notice(value,error,ADDED[which].status); }
  function setAddedMenu(which, open=null) {
    for (const name of ['more','ras']) {
      const menu=$(which+'-'+name+'-menu'); if (menu) menu.hidden=open !== name;
      $(which+'-'+name)?.setAttribute('aria-expanded',String(open === name));
    }
  }
  // Its buttons follow its own run, as the text box's do: the pressed Refine or After --- reads Cancel, RA&S reads Cancel while
  // its chain refines, and otherwise RA&S shares the form's Start/Send hold (renderNewManager).
  function paintAddedWarning(which,level=opcRefineResolver.thinkingFor(resolverStorage).thinking) {
    const run=addedRuns.get(which);
    if (!$(which+'-added')) return;
    const warn=(part,cancelling)=>opcRefineCore.thinkingWarning(cancelling ? '' : level,$(which+'-'+part));
    warn('refine',run && !run.chained && run.mode === 'refine');
    warn('after',run && !run.chained && run.mode === 'break');
    warn('ras',run?.chained);
    opcRefineCore.thinkingWarning(level,$(which+'-ras-refine'),$(which+'-ras-break'));
  }
  function paintAdded(which) {
    if (!$(which+'-added')) return;
    const run=addedRuns.get(which), alt=addedAlt.get(which), held=!!$(ADDED[which].send)?.disabled;
    for (const [part,mode,label] of [['refine','refine','Refine'],['after','break','After ---']]) {
      const button=$(which+'-'+part); if (!button) continue;
      const mine=!!run && !run.chained && run.mode === mode;
      text(button,mine ? 'Cancel' : label); button.disabled=!!run && !mine;
    }
    const ras=$(which+'-ras');
    if (ras) { text(ras,run?.chained ? 'Cancel' : 'RA&S'); ras.disabled=run ? !run.chained : held; }
    const undo=$(which+'-undo');
    if (undo) { undo.hidden=!alt; text(undo,alt?.kind === 'refined' ? 'Use Refine result' : 'Undo Refine'); undo.disabled=!!run; }
    if (run) setAddedMenu(which);
    paintAddedWarning(which);
  }
  // The box's one dictated write: save each chunk or structure result through C8, keeping caret and selection.
  function phoneAddedWrite(which, text, map) {
    const box=$(which+'-added'); if (!box) return;
    if (!map) box.value=text;
    else {
      const a=box.selectionStart, b=box.selectionEnd, end=box.scrollHeight-box.clientHeight-box.scrollTop<2, top=box.scrollTop;
      box.value=text;
      try { box.setSelectionRange(map(a),map(b)); box.scrollTop=end ? box.scrollHeight : top; } catch (_) { /* not focusable */ }
    }
    saveAdded(which);
  }
  function phoneAddedLane(which) {
    const held=addedLanes.get(which); if (held) return held;
    if (!globalThis.opcStructure || !globalThis.opcRefineCore) return null;
    const lane=opcStructure.lane({
      active:()=>which,
      enabled:()=>!$(which+'-form')?.hidden,
      text:()=>{ const box=$(which+'-added'); return box ? box.value : null; },
      busy:()=>!!addedFlows.get(which)?.busy(which) || addedRuns.has(which) || !!$(ADDED[which].send)?.disabled,
      write:(id,text,map)=>phoneAddedWrite(which,text,map),
      request:(id,text,signal)=>phoneRefineAdded(which,'structure',false,{value:text,start:0,end:text.length},null,signal),
      say:(text,error)=>addedSay(which,text,error),
    });
    addedLanes.set(which,lane);
    return lane;
  }
  // @beacon[
  //   id=opc-pane@phoneAddedFlow,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mount the one chunk-and-structure adapter (dictation-flow.js opcDictationFlow.create) on a phone session-start box: this box's id text write and box, its own Refine busy, phoneRefineAdded for the chunk's exact region and Scribe doubt, and phoneAddedLane (one opcStructure.lane over this box's text alone) for every finish. Plain Finish only: no finish action here, so nothing is sent or started; the form's own Start/Send and its Close (which stops capture) stay unchanged.,
  // ]
  function phoneAddedFlow(which) {
    const box=$(which+'-added'); if (!box || !globalThis.opcDictationFlow || !globalThis.opcDictation) return null;
    const held=addedFlows.get(which); if (held) return held;
    const flow=opcDictationFlow.create({
      doc:box.ownerDocument,
      id:()=>which,
      text:()=>{ const live=$(which+'-added'); return live ? live.value : null; },
      write:(id,text,map)=>phoneAddedWrite(which,text,map),
      box:()=>$(which+'-added'),
      busy:()=>addedRuns.has(which),
      refine:(id,region,doubted)=>paneActivity('refine',()=>phoneRefineAdded(which,'refine',false,region,doubted))(),
      structure:()=>phoneAddedLane(which),
      notice:(text,error)=>addedSay(which,text,error),
      awake:holdScreenAwake,
    });
    addedFlows.set(which,flow);
    flow.guard($(ADDED[which].send));
    return flow;
  }
  // @beacon[
  //   id=opc-pane@phoneRefineAdded,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone Refine of a session-start box (which = 'sub' | 'new'): the shared passage or After --- rule, selected Manager context and frozen-pin checks at both checkpoints, refineRequest and callWithRetry with the activation settings. Explicit no-context and OpenCode take no pin read. A complete result applies only to an unchanged box, keeping its original for Undo; an edit or stale second pin parks the result, and an outage fails except when edited. saveAdded persists the complete current and alternate tuple after apply or park. A dictated chunk uses its exact region and Scribe doubt with keepCaret, never selecting the result. Structure mode returns this box's raw structure result to phoneAddedLane without changing the box or Undo here. RA&S starts only after an applied result; the main drafts and Send are untouched. Resolves applied, cancelled, discarded, failed or refused.,
  // ]
  async function phoneRefineAdded(which, mode='refine', chained=false, region=null, doubted=null, signal=null) {
    const host=ADDED[which], box=$(which+'-added'); if (!host || !box) return 'refused';
    const structureMode=mode === 'structure';
    if (!structureMode) {
      const running=addedRuns.get(which);
      if (running) { running.controller.abort(); return 'cancelled'; }
    }
    const lead=chained ? 'Refine & '+host.start+' · ' : '', stopped=chained ? 'Refine & '+host.start+' stopped · ' : '', after=chained ? ' Nothing started.' : '';
    const stop=(value,error=true)=>{ if (structureMode) throw new Error(value); addedSay(which,(chained ? 'Refine & '+host.start+' stopped · ' : '')+value+after,error); return 'refused'; };
    // A 🎙 chunk is an exact region of the box it just wrote; anything else is the shared passage rule (caret or selection).
    const passage=region ? opcRefineCore.passage(region.value,region.start,region.end) : mode === 'break' ? breakPassage(box) : refinePassage(box), {original,usingSelection,start,end,transcription}=passage;
    const t=state.target, selection=state.selectionRevision, omit=noContext();
    // Bound to the Manager selected now, as phoneRefine is: selecting another meanwhile neither stops nor retargets it.
    const holds=()=>drafts ? omit || originHolds(t,selection) : selection === state.selectionRevision && (omit || sameManagerTarget(t));
    if (!original.trim()) return stop('Nothing to Refine yet.',chained);
    if (!transcription.trim()) return stop((passage.sinceBreak ? 'Nothing after the last break line (---, ... or …)' : 'The selection is empty')+'; your words are kept.');
    if (!omit && !registered(t) && !ocReady(t)) return stop('Refine reads the selected Manager’s conversation as its context: choose a validated Manager, or Refine without conversation context (Refine setup) · your words are kept.');
    if (backendOf(t) === 'opencode' && !omit && !ocReady(t)) return stop('This OpenCode Manager is not validated yet · your words are kept.');
    const resolved=phoneResolved(), p=resolved.provider, apiKey=setting('refine_'+p+'_api_key','').trim(), thinking=resolved.thinking;
    const sub=opcRefineResolver.substitutionNote(resolved), stated=text=>sub ? text+' · '+sub : text;
    if (!apiKey) return stop('Refine needs its key: Chat → Refine setup (under the text box) · your words are kept.');
    const what=region ? 'the dictated chunk' : passage.sinceBreak ? 'the part after the last break line (---, ... or …)' : usingSelection ? 'the selection' : host.what;
    const doubt=doubtedWords(transcription,doubted);
    // This box's structure pass (phoneAddedLane): the same settings, validation and context read, then STRUCTURE MODE's
    // request; its raw result is the lane's (it applies the edits and owns Undo), so the box and ⋯ are untouched here.
    if (structureMode) {
      const controller=new AbortController();
      if (signal) { if (signal.aborted) controller.abort(); else signal.addEventListener('abort',()=>controller.abort(),{once:true}); }
      const ctx=omit ? null : await refineContext(t,selection,controller.signal,resolved.budget*1024).catch(()=>null);
      if (controller.signal.aborted) throw new Error('Structure pass cancelled');
      const request=opcStructure.request({parts:shapedParts(resolved),history:ctx ? ctx.text : '',historyBoundaries:ctx ? historyBoundaries(ctx) : [],draft:transcription});
      return await opcRefineCore.callWithRetry({provider:p,model:resolved.model,apiKey,thinking,outputTokens:resolved.outputTokens,
        system:request.system,user:request.user,anthropicUser:request.anthropicUser,routerCache:true,
        cacheKey:'structure:'+(omit ? 'no-context' : backendOf(t) === 'opencode' ? 'opencode:'+t.sessionId : 'claude:'+(t.executionId||t.uuid)),signal:controller.signal});
    }
    const controller=new AbortController();
    addedRuns.set(which,{controller,mode,chained}); renderNewManager();
    try {
      addedSay(which,lead+'Refining '+what+(omit ? ' without conversation context (explicit choice)…' : '… reading this Manager’s context'));
      const ctx=omit ? null : await refineContext(t,selection,controller.signal,resolved.budget*1024);
      if (controller.signal.aborted) throw new Error('Refine cancelled');
      // Checkpoint 1: phoneRefine's pin, before any provider call. OpenCode and explicit no-context take no read.
      // A known-stale pin is the box's existing stop (refused, words kept); an outage fails, words kept.
      const pin=!omit && backendOf(t) === 'claude' ? hostContextPin(ctx) : null;
      if (!omit && backendOf(t) === 'claude') {
        try { await revalidatePhonePin(t,pin,controller.signal); }
        catch (e) {
          if (controller.signal.aborted) throw new Error('Refine cancelled');
          if (e?.stale) return stop('the selected Manager changed · your words are kept.');
          throw e;
        }
      }
      if (!holds()) throw new Error('the selected Manager changed');
      const request=refineRequest(passage,ctx ? ctx.text : '',ctx ? historyBoundaries(ctx) : [],shapedParts(resolved),doubt);
      addedSay(which,lead+'Refining '+what+(omit ? ' without conversation context' : ' with this Manager’s context')+'…');
      const result=await opcRefineCore.callWithRetry({provider:p,model:resolved.model,apiKey,thinking,outputTokens:resolved.outputTokens,system:request.system,user:request.user,anthropicUser:request.anthropicUser,
        routerCache:true,cacheKey:omit ? 'no-context' : backendOf(t) === 'opencode' ? 'opencode:'+t.sessionId : 'claude:'+(t.executionId||t.uuid),signal:controller.signal});
      if (controller.signal.aborted) throw new Error('Refine cancelled');
      const cleaned=unmarkDoubted(String(result.text).replace(/\s+$/,''),doubt,transcription), next=original.slice(0,start)+cleaned+original.slice(end), cache=cacheLine(result.cache);
      if (!cleaned.trim()) throw new Error('the provider answered with no text');
      recordLastRefine(cache,result);
      // Checkpoint 2: the same pin, after inference and before apply. A stale pin, a changed Manager or
      // selection, or an edit takes the existing park and never applies. An outage fails, except an edited
      // box, which takes that same park (L1's order).
      let stalePin=false;
      const edited=()=>box.value !== original;
      if (!omit && backendOf(t) === 'claude') {
        try { await revalidatePhonePin(t,pin,controller.signal); }
        catch (e) {
          if (controller.signal.aborted) throw new Error('Refine cancelled');
          if (e?.stale) stalePin=true;
          else if (!edited()) throw e;
        }
      }
      let outcome='applied';
      const changed=edited();
      if (stalePin || !holds() || changed) {
        // The existing park: edits stay, or the words stay, and the finished result waits in ⋯. Never applied.
        addedAlt.set(which,{text:next,kind:'refined'}); outcome='discarded';
        addedSay(which,stated(stopped+(changed
          ? 'Refined, but '+host.what+' changed meanwhile: your edits stay, and the result waits in ⋯ → Use Refine result.'
          : 'Refined, but the selected Manager or its frozen context changed: your words are kept, and the result waits in ⋯ → Use Refine result.')+after),true);
      } else {
        if (region) {
          // A dictated chunk: typing may have moved the caret while it ran, so the caret is kept and the result never selected.
          if (globalThis.opcDictationFlow?.keepCaret) opcDictationFlow.keepCaret(box,original,next,start,end); else box.value=next;
        } else {
          box.value=next;
          if (end === original.length || passage.sinceBreak) { box.setSelectionRange(next.length,next.length); box.scrollTop=box.scrollHeight; }
          else box.setSelectionRange(start,start+cleaned.length);
        }
        addedAlt.set(which,{text:original,kind:'original'});
        addedSay(which,stated(lead+'Refined '+what+'.'+(cache ? ' '+cache : '')+(chained ? ' Starting…' : ' ⋯ → Undo Refine puts back your words.')));
      }
      saveAdded(which);
      const warn=opcRefineCore.thinkingReminder(thinking); if (warn) $(host.status).append(element('span',warn,'m-think-warn'));
      return outcome;
    } catch (e) {
      if (controller.signal.aborted) { addedSay(which,lead+'Refine cancelled; your words are kept.'+after); return 'cancelled'; }
      addedSay(which,stated(stopped+'Refine failed: '+e.message+' · your words are kept.'+after),true);
      return 'failed';
    } finally { addedRuns.delete(which); renderNewManager(); }
  }
  // @beacon[
  //   id=opc-pane@phoneRefineAddedAndSend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone RA&S of a session-start box: its menu's Refine, then Send/Start ('refine') or After ---, then Send/Start ('break') runs phoneRefineAdded chained and, only when that Refine applied its result, the form's own launch (↳: phoneLaunchNewSub; ＋: phoneLaunchNewBox), which starts the new sub-session or Manager with the first message and the refined words; never the composer's Send or its selected Manager. Refine's stops start nothing; a launch already starting starts nothing and says so. Holds the screen awake for the chain (holdScreenAwake); its wiring holds one pane-activity lease across both steps.,
  // ]
  async function phoneRefineAddedAndSend(which, mode='refine') {
    const release=holdScreenAwake();
    try {
      if (await phoneRefineAdded(which,mode,true) !== 'applied') return;
      if ($(ADDED[which].send)?.disabled) return addedSay(which,'Refined; nothing started: a launch is already starting · tap '+ADDED[which].start+' once it is done.',true);
      return which === 'sub' ? await phoneLaunchNewSub() : await phoneLaunchNewBox();
    } finally { release(); }
  }
  // ⋯ → Undo Refine or Use Refine result: the box and its other version change places, as a draft chip's menu swaps them.
  function swapAdded(which) {
    const box=$(which+'-added'), alt=addedAlt.get(which);
    if (!box || !alt || addedRuns.has(which)) return;
    addedAlt.set(which,{text:box.value,kind:alt.kind === 'original' ? 'refined' : 'original'});
    box.value=alt.text; paintAdded(which);
    addedSay(which,alt.kind === 'original' ? 'Undo Refine: your words from before it are back; ⋯ → Use Refine result brings the refined text back.' : 'The refined text is back; ⋯ → Undo Refine puts back your words.');
    saveAdded(which);
  }
  // The two boxes' buttons and menus (phoneStart): a press on them keeps the box's focus and the keyboard up, as the text
  // box's action row does; a tap outside, Escape (phoneStart's) or a run closes its pop-up.
  function wireAdded() {
    for (const which of Object.keys(ADDED)) {
      const node=part=>$(which+'-'+part), box=node('added'); if (!box) continue;
      restoreAdded(which);
      box.addEventListener('input',()=>saveAdded(which));
      for (const part of ['refine','after','more','ras','ras-refine','ras-break','paste','undo']) node(part)?.addEventListener('pointerdown',event=>event.preventDefault());
      node('refine').addEventListener('click',paneActivity('refine',()=>phoneRefineAdded(which,'refine')));
      node('after').addEventListener('click',paneActivity('refine',()=>phoneRefineAdded(which,'break')));
      const chain=paneActivity('launch',mode=>phoneRefineAddedAndSend(which,mode));
      node('more').addEventListener('click',()=>setAddedMenu(which,node('more-menu').hidden ? 'more' : null));
      node('ras').addEventListener('click',()=>addedRuns.get(which)?.chained ? void phoneRefineAdded(which) : setAddedMenu(which,node('ras-menu').hidden ? 'ras' : null));
      for (const [part,mode] of [['ras-refine','refine'],['ras-break','break']])
        node(part).addEventListener('click',()=>{ setAddedMenu(which); if (!node('ras').disabled && !addedRuns.has(which)) return chain(mode); });
      node('paste').addEventListener('click',()=>{
        const pasting=phonePaste({box,say:(value,error)=>addedSay(which,value,error)});
        setAddedMenu(which); return pasting.then(()=>saveAdded(which));
      });
      node('undo').addEventListener('click',()=>{ setAddedMenu(which); swapAdded(which); });
      document.addEventListener('pointerdown',event=>{
        if ((!node('more-menu').hidden || !node('ras-menu').hidden) && !event.target.closest?.('#m-'+which+'-more, #m-'+which+'-more-menu, #m-'+which+'-ras, #m-'+which+'-ras-menu')) setAddedMenu(which);
      },true);
      paintAdded(which);
      // 🎙 This box's own recorder (dictation-flow.js phoneAddedFlow): its mic, ⏎ and finish menu sit beside the box. A
      // chunk appends here and Refines its own passage, and Finish structures this box; Start/Send stay the form's own,
      // and its Close stops capture (the last chunk still lands and is structured).
      const flow=phoneAddedFlow(which);
      if (flow?.controls && flow.controls.parentNode !== box.parentNode) box.parentNode?.insertBefore(flow.controls,box.nextSibling);
      node('close')?.addEventListener('click',()=>{ void phoneAddedFlow(which)?.close(); });
    }
  }
  // A first message that could not go out: a Sendable draft, never over Dan's existing words.
  function openingNotSent(id, text, why, error=true, label='First message not sent') {
    const box=$('draft'); let where;
    if (!box.value.trim()) { box.value=text; changedDraft(); where='it is in the text box: tap Send'; }
    else {
      if (drafts) try { const d=drafts.stage(text); where='it is on the '+drafts.nameOf(d.id)+' draft chip: select it and tap Send; your draft is kept'; } catch (_) { /* keep it visible below */ }
      if (!where) {
        const sub=$('sub-text'); sub.value=sub.value && sub.value !== text ? sub.value+'\n\n'+text : text;
        if (!$('sub-form').dataset.name) $('sub-form').dataset.name=state.launch?.name || state.target?.title || '';
        setSubForm(true);
        where='it is in the reopened ↳ Sub-session box; your draft is kept';
      }
    }
    notice(label+': '+why+' · '+where,error);
  }
  // @beacon[
  //   id=opc-pane@phoneSendOpening,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone launch's first message, never the draft: waits for native input with its launch copy persisted, then hands it to one journaled Send; ACK clears nothing. Choosing away, a refusal or watch expiry returns a Sendable draft, using a chip when Dan's draft is nonempty. A host gap restarts the readiness watch.,
  // ]
  async function phoneSendOpening(executionId, text, launch=null) {
    try {
    let started=Date.now();
    for (;;) {
      if (launch && !launch.opening) return; // selecting away already handed it back
      if (state.selected !== executionId) return openingNotSent(executionId,text,'you chose another Manager first');
      let t=state.target;
      if (registered(t) && t.executionId === executionId && !state.sending) {
        try {
          const data=envelope(await request('/api/claude/state?'+query(t)),t);
          if (state.selected === executionId && !state.sending) {
            if (data.lifecycle === 'ended' || ['launch_failed','launch_blocked','exited'].includes(data.liveState?.state))
              return openingNotSent(executionId,text,'the new Manager ended before its first message');
            t={...t,lifecycle:data.lifecycle,capabilities:data.capabilities,liveState:data.liveState};
            if (writable(t)) { state.target=t; renderState(data); return await postOpening(t,text,launch); }
          }
        } catch (e) {
          if (REFUSED.has(e.status)) return openingNotSent(executionId,text,e.message);
          if (e.status === 502 || e.name === 'AbortError') started=Date.now();  // a host gap is not a slow start
        }
      }
      if (Date.now()-started > LAUNCH_WATCH_MS) return openingNotSent(executionId,text,'it was not ready after ten minutes');
      await delay(2000);
    }
    } finally {
      if (launch) {
        forgetNativeLaunch(launch);
        if (state.launch === launch) { state.launch=null; renderNewManager(); } // Send or openingNotSent owns it now
      }
    }
  }
  async function postOpening(t, text, launch=null) {
    restoreJournals();
    if (pending(t)) return openingNotSent(t.executionId,text,'an earlier Send to it is unresolved');
    state.sending=true; renderState();
    let op, posted=false;
    try {
      const messageUuid=crypto.randomUUID();
      op={schemaVersion:1,target:{...identity(t),source:'host',role:'Manager',uuid:t.uuid,title:t.title},messageUuid,original:text,submitted:text.trim(),
        createdAt:Date.now(),state:'pending',witness:frozenIntent(),opening:true,handledAck:true};
      saveJournal(op); posted=true;
      if (launch) forgetNativeLaunch(launch); // the same-ID Send journal now owns the text, before the POST
      phoneApplyReceipt(op,await request('/api/claude/send',{...identity(t),messageUuid,original:op.original,submitted:op.submitted}));
      notice('First message to '+t.title+': '+(state.journals.get(messageUuid)?.note || 'sent'));
    } catch (e) {
      if (op) {
        op.state=!posted || REFUSED.has(e.status) ? 'refused' : 'uncertain';
        op.note=(op.state === 'refused' ? 'Host refused the first message: ' : 'Reply uncertain; querying same UUID only, never resending: ')+e.message;
        try { saveJournal(op); } catch (_) { /* the notice below says what happened */ }
      }
      if (!op || op.state === 'refused') openingNotSent(t.executionId,text,e.message);
      else notice('First message uncertain: '+e.message+' · querying its receipt only, never resent',true);
    } finally { state.sending=false; wakeSendWaiters(); renderState(); renderJournals(); }
  }
  // @beacon[
  //   id=opc-pane@phoneSendOpeningOpenCode,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Waits for the selected OpenCode Manager with its first message in the launch journal, then hands it to one Send intent before marking launch handled. Its operation-qualified local flight retires on checked release while HTTP waits; late evidence cannot replace a later Send's progress or owner. ACK clears no main draft; refusal or changed target hands words back without overwriting.,
  // ]
  async function phoneSendOpeningOpenCode(sid, text, launchRecord=null) {
    try {
    const started=Date.now();
    while (state.selected === sid && !(ocReady(state.target) && state.target.sessionId === sid && !state.sending)) {
      if (Date.now()-started > 60000) break;
      await delay(1000);
    }
    const t=state.target;
    if (state.selected !== sid || !ocReady(t) || t.sessionId !== sid || state.sending)
      return openingNotSent(sid,text,'the new Manager was not the free Send target');
    const flight={operationId:null}; state.sending=flight; renderState();
    try {
      const preparing=ocApi.begin('send',{target:ocTarget(t),original:text,submitted:text.trim(),delivery:'steer'},{page:state.page,
        selectionRevision:state.selectionRevision,draftRevision:state.draftRevision,selected:sid,selectionEpoch:state.selectionEpoch,
        selectionMarker:state.selectionMarker,backend:'opencode',sessionId:sid,witness:t.witness,opening:true,handledAck:true});
      if (launchRecord) ocApi.save({...launchRecord,handledLaunch:true}); // begin saved the text before its first await
      const record=await preparing;
      flight.operationId=record.operationId;
      const result=await ocApi.execute(record);
      if (result.releasedAt || state.sending !== flight) return; // Shared execute retained the exact late receipt, not ownership of B's UI.
      phoneApplyOcReceipt(result);
      notice('First message '+(ocApi.acknowledged(result) ? 'delivered' : (result.receipt?.state || 'uncertain')+' · checking this operation only, never resent'));
    } catch (e) { if (state.sending === flight) openingNotSent(sid,text,e.message); }
    finally { if (state.sending === flight) { state.sending=false; wakeSendWaiters(); } renderState(); renderJournals(); }
    } finally { if (launchRecord) ocApi.save({...launchRecord,handledLaunch:true}); }
  }
  function closeRefineView() {
    state.refineViewSeq++; $('refine-sheet').hidden=true; document.body.classList.remove('m-sheet-open');
  }
  // @beacon[
  //   id=opc-pane@phoneRefineView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone Refine-context View (⋯ → What Refine sends): a full-screen sheet drawn by the shared refine-view.js over this Manager's context read exactly as Refine reads it (whole/budgeted guarded prose for either backend), or the same full prompt with no history under an explicit no-context choice; a failed read shows why and offers no prompt; opens at the end and sends nothing. The detail line shows the resolved model and thinking, and any substitution the resolver made.,
  // ]
  async function phoneRefineView() {
    setMoreMenu(false);
    const box=$('draft'), passage=refinePassage(box), t=state.target, revision=state.selectionRevision, seq=++state.refineViewSeq, resolved=phoneResolved(), p=resolved.provider;
    const sub=opcRefineResolver.substitutionNote(resolved);
    $('refine-sheet').hidden=false; document.body.classList.add('m-sheet-open'); box.blur(); // reading, not typing
    text($('rv-for'),t?.title || '');
    const label=$('provider').querySelector('option[value="'+p+'"]')?.textContent || p;
    const paint=(ctx, note, omitted=false)=>{
      if (seq !== state.refineViewSeq) return; // closed, or opened again meanwhile
      let built=null, failure='';
      try { built=refineRequest(passage,ctx ? ctx.text : '',ctx ? historyBoundaries(ctx) : []); } catch (e) { failure='Refine would stop here: '+e.message; }
      opcRefineView.render($('rv-body'),{mode:state.refineViewMode,history:ctx ? ctx.text : null,historyNote:note,
        historyDetail:Number.isSafeInteger(ctx?.turns) ? ctx.turns+' prose turns' : '',usingSelection:passage.usingSelection,
        draftBefore:built ? built.draftBefore : passage.original.slice(0,passage.start),draftAfter:built ? built.draftAfter : passage.original.slice(passage.end),
        // An explicit no-context Refine still has a full prompt to show; a failed read does not run at all.
        request:(ctx || omitted) ? built : null,promptNote:(ctx || omitted) ? failure : note,
        promptDetail:label+' · '+resolved.model+' · thinking '+resolved.thinking+(sub ? ' · '+sub : '')+(passage.transcription.trim() ? '' : ' · nothing to refine yet')},
        {onMode:mode=>{state.refineViewMode=mode;}});
    };
    if (noContext()) return paint(null,'Conversation context omitted by explicit choice; Close returns to the same draft.',true);
    if (!registered(t) && !ocReady(t)) return paint(null,'Choose a validated Manager: Refine reads its conversation as context.');
    if (backendOf(t) === 'opencode' && !ocReady(t)) return paint(null,'This OpenCode Manager is not validated yet; close and open this view to read again.');
    paint(null,'Reading this Manager’s context…');
    try { paint(await refineContext(t,revision)); }
    catch (e) { paint(null,'Context not read: '+e.message+'. Refine does not run without it; close and open this view to read again, or choose Refine without conversation context in Refine setup.'); }
  }
  // Context view: the desktop's context gauge for each live Manager (and the selected one), and
  // Dan's subscription allotments from the pane's cached `oc.sh usage --json` reading.
  // STRIP_USAGE_MS: the Chat view's own slower read of the same cached /api/usage, so the chips' quota shading is current
  // without opening Context (the server's shared cache admits at most one provider read per account per 2 minutes).
  const CONTEXT_MS=10000, USAGE_MS=15000, USAGE_PENDING_MS=3000, USAGE_STALE_SECONDS=300, STRIP_USAGE_MS=90000;
  // Tokens as the desktop's context line reads them: 294246 -> 294K, 1000000 -> 1M.
  const tokenCount=value => value >= 1000000 ? (Math.round(value/100000)/10)+'M' : value >= 1000 ? Math.round(value/1000)+'K' : String(value);
  function contextRows() {
    return state.managers.filter(t=>backendOf(t) === 'claude' && (t.executionId === state.selected || !['sleeping','ended'].includes(t.lifecycle)))
      .sort((a,b)=>Number(b.executionId === state.selected)-Number(a.executionId === state.selected));
  }
  // OpenCode Managers have their own measured native readout (newest assistant call's input + cache + output +
  // reasoning), kept in its own section and never mixed with Claude's gauge or the account allotments.
  function ocContextRows() {
    return state.managers.filter(t=>backendOf(t) === 'opencode' && OC_SID.test(t.sessionId || ''))
      .sort((a,b)=>Number(b.sessionId === state.selected)-Number(a.sessionId === state.selected));
  }
  // The desktop gauge's rule: keep the last measured figure for the conversation; a newer
  // unknown read keeps its reason beside it, never a guess.
  function rememberContext(executionId, readout) {
    if (!readout || typeof readout !== 'object' || typeof readout.state !== 'string') return;
    const measured=readout.state === 'measured' && Number.isSafeInteger(readout.occupancy_tokens) && readout.occupancy_tokens >= 0;
    state.contexts.set(executionId,{last:measured ? readout : state.contexts.get(executionId)?.last || null,newest:readout});
    // The chip's gauge follows the same figure.
    const chip=$('managers')?.querySelector('[data-execution-id="'+executionId+'"]'), listed=chip && state.managers.find(row=>mid(row) === executionId);
    if (listed) markManager(chip,listed);
  }
  // @beacon[
  //   id=opc-pane@phoneReadContexts,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Context view: reads each live (or selected) Claude Manager's desktop contextReadout every 10 s from an exact-execution events page that starts past the last row (no rows, the same figure the desktop gauge shows), and each OpenCode Manager's own measured native context from GET /api/opencode/manager in a separate section; the open chat's own pages feed Claude's figure too, and an OpenCode unknown stays unknown without ever blocking Send.,
  // ]
  async function phoneReadContexts() {
    const now=Date.now();
    await Promise.all(contextRows().map(async t=>{
      const scopeRef=(t.scopes?.find(s=>s.label === 'main') || t.scopes?.[0])?.scopeRef;
      if (!t.sessionRef || !scopeRef || state.contextBusy.has(t.executionId) || now < (state.contextNext.get(t.executionId) || 0)) return;
      state.contextBusy.add(t.executionId);
      try {
        const data=await request('/api/claude/events?'+new URLSearchParams({sessionRef:t.sessionRef,scopeRef,fromSeq:String(Number.MAX_SAFE_INTEGER)}));
        if (data.source !== 'host' || data.role !== 'Manager' || data.executionId !== t.executionId) throw new Error('context identity mismatch');
        rememberContext(t.executionId,data.contextReadout);
      } catch (e) {
        state.contexts.set(t.executionId,{last:state.contexts.get(t.executionId)?.last || null,newest:{state:'unavailable',reason:e.message}});
        if (e.outcome === 'changedBinding') state.nextList=0; // reissued handles arrive with the next Manager list
      } finally { state.contextBusy.delete(t.executionId); state.contextNext.set(t.executionId,Date.now()+CONTEXT_MS); }
    }));
    await Promise.all(ocContextRows().map(async t=>{
      const key='oc:'+t.sessionId;
      if (!ocApi || state.contextBusy.has(key) || now < (state.ocContextNext.get(key) || 0)) return;
      state.contextBusy.add(key);
      try {
        const data=await ocApi.request('manager?'+new URLSearchParams({id:t.sessionId}));
        if (!ocApi.valid(data.target) || data.target.sessionId !== t.sessionId) throw new Error('context identity mismatch');
        state.ocContexts.set(t.sessionId,{context:data.context || null,title:data.title,model:data.model,readAt:Date.now()});
      } catch (e) {
        const old=state.ocContexts.get(t.sessionId) || {};
        state.ocContexts.set(t.sessionId,{...old,error:e.message,readAt:Date.now()});
      } finally { state.contextBusy.delete(key); state.ocContextNext.set(key,Date.now()+CONTEXT_MS); }
    }));
    renderContext();
  }
  // @beacon[
  //   id=opc-pane@phoneReadUsage,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The default/active usage poll (every 15 s in Context, every 90 s in Chat) supplies Claude banked resets and the chips' quota shading (each landed reading repaints the strip); the separate native GPT controller owns viewed-account quota and banked resets so late default polls cannot overwrite it. Ordinary reads never force and deliberate Refresh remains cache/backoff bounded.,
  // ]
  async function phoneReadUsage(force=false) {
    if (state.usageBusy || (!force && Date.now() < state.usageNext)) return;
    state.usageBusy=true;
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),12000);
    try {
      const response=await fetch('/api/usage'+(force ? '?refresh=1' : ''),{cache:'no-store',signal:controller.signal});
      const data=JSON.parse(await response.text());
      if (!response.ok || data?.schemaVersion !== 1 || data.backend !== 'usage') throw new Error(data?.error || 'HTTP '+response.status);
      state.usage={...data,receivedAt:Date.now()}; state.usageError=null;
    } catch (e) { state.usageError=e.name === 'AbortError' ? 'the pane did not answer' : e.message; }
    finally {
      clearTimeout(timer); state.usageBusy=false;
      state.usageNext=Date.now()+(state.usage?.refreshing ? USAGE_PENDING_MS : USAGE_MS);
    }
    renderContext(); renderList(); // the chips' quota shading follows the same reading
  }
  function percentText(value) { return Number.isFinite(value) ? Math.round(value)+'%' : '—'; }
  function ago(seconds) {
    return seconds < 45 ? 'just now' : seconds < 90 ? '1 min ago' : seconds < 3600 ? Math.round(seconds/60)+' min ago' :
      seconds < 86400 ? (Math.round(seconds/360)/10)+' h ago' : Math.round(seconds/86400)+' d ago';
  }
  function span(seconds) {
    const m=Math.max(0,Math.round(seconds/60)), d=Math.floor(m/1440), h=Math.floor(m%1440/60);
    return d ? d+'d '+h+'h' : h ? h+'h'+(m%60 ? ' '+(m%60)+'m' : '') : (m%60)+'m';
  }
  // "resets 9:00 PM · in 2h 31m" (a weekday or date when it is not today), from the PC's clock.
  function resetText(value, now, recorded=false) {
    const at=typeof value === 'number' ? value : typeof value === 'string' ? Date.parse(value)/1000 : NaN;
    if (!Number.isFinite(at)) return 'reset time unknown';
    const date=new Date(at*1000), days=(at-now)/86400, today=new Date(now*1000).toDateString() === date.toDateString();
    const when=date.toLocaleString([],today ? {hour:'numeric',minute:'2-digit'} : days < 6 ? {weekday:'short',hour:'numeric',minute:'2-digit'} :
      {month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
    return (recorded ? 'recorded reset ' : 'resets ')+when+(at > now ? ' · in '+span(at-now) : '');
  }
  function windowLabel(label) { const text=String(label || 'window'); return text[0].toUpperCase()+text.slice(1); }
  function planLabel(plan) { const max=/max_(\d+)x/i.exec(plan || ''); return max ? 'Max '+max[1]+'×' : plan || ''; }
  function meterNode({fill=null,known='true',dot=null,label,sub='',percent='',amount='',selected=false,flag='',title=''}) {
    const node=element('div',undefined,'m-meter'), main=element('span',undefined,'m-meter-main'), figures=element('span',undefined,'m-meter-figures');
    let lead;
    if (dot !== null) { lead=element('span',undefined,'m-dot-state'); lead.dataset.on=String(dot); }
    else {
      lead=element('span',undefined,'m-gauge'); lead.dataset.known=fill === null && known === 'true' ? 'false' : known;
      if (fill !== null) lead.style.setProperty('--gauge-fill',Math.max(0,Math.min(100,fill)).toFixed(1));
      lead.setAttribute('role','img'); lead.setAttribute('aria-label',label+': '+(percent || 'unknown'));
    }
    main.append(element('span',label,'m-meter-label'));
    for (const line of [sub].flat()) if (line) main.append(element('span',line,'m-meter-sub'));
    if (percent) figures.append(element('span',percent,'m-meter-percent'));
    if (amount) figures.append(element('span',amount,'m-meter-amount'));
    node.append(lead,main,figures);
    if (selected) node.dataset.selected='true';
    if (flag) node.dataset.flag=flag;
    if (title) node.title=title;
    return node;
  }
  function noteNode(value, flag='') { const node=element('div',value,'m-note'); if (flag) node.dataset.flag=flag; return node; }
  // Rebuilt only when what it shows changed, so a once-a-second tick never churns the DOM.
  function fillMeters(container, nodes) {
    const key=nodes.map(n=>n.outerHTML).join('');
    if (container.renderKey !== key) { container.replaceChildren(...nodes); container.renderKey=key; }
  }
  // Banked rate-limit resets, one entry per source that reports them, each reading carrying a
  // reset_credits list of the same shape (a Claude grant adds count and clears).
  // GPT banked resets belong to the viewed native account in OCChatGPTAccounts, not this default poll.
  const BANKED_SOURCES=[{name:'Claude (active account)',reading:u=>u?.claude?.source &&
    u.claude.source === window.OCAccounts?.ANNUAL_SOURCE ? u.claude.monthly : u?.claude}];
  const WEEKDAYS=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
  const CLEARS={seven_day:'weekly'};
  // "Thu 10-22 15:24": the phone's local time, to the minute.
  function minuteStamp(seconds) {
    const d=new Date(seconds*1000), two=n=>String(n).padStart(2,'0');
    return WEEKDAYS[d.getDay()]+' '+two(d.getMonth()+1)+'-'+two(d.getDate())+' '+two(d.getHours())+':'+two(d.getMinutes());
  }
  // @beacon[
  //   id=opc-pane@bankedResetNodes,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Banked resets are monthly detail; an annual fallback keeps any retained list on the monthly banked observation, not the frame clock. Preserve the separate stale marker, grant expiry and primary or banked retry notes.,
  // ]
  function bankedResetNodes(u, now, waiting) {
    const nodes=[], at=c=>Number.isFinite(c?.expires_at) ? c.expires_at : Infinity, count=c=>Number.isInteger(c.count) && c.count > 0 ? c.count : 1;
    const retryText=r=>{ const at=Number.isFinite(r?.retry_at) ? r.retry_at : r?.reset_credits_retry_at;
      const left=Number.isFinite(at) ? at-now : null; return left !== null && left > 0 ? ' · next read in '+span(left) : ''; };
    for (const source of BANKED_SOURCES) {
      const r=source.reading(u), credits=r?.reset_credits, stale=!!r?.stale || !!r?.reset_credits_stale;
      if (!r) { nodes.push(noteNode(source.name+': '+waiting)); continue; }
      if (!Array.isArray(credits)) {
        if (r.rate_limited || r.reset_credits_rate_limited) {
          // A backoff is not a failed read to shout about: the provider's quiet note and its gate.
          const note=r.reset_credits_note || r.note;
          nodes.push(noteNode(source.name+': banked resets not read yet'+(note ? ' — '+note : '')+retryText(r)));
        } else {
          nodes.push(noteNode(source.name+': banked resets '+(r.ok || stale ? 'could not be read' : 'unknown · '+(r.error || 'reading unavailable'))+
            (r.reset_credits_error ? ' · '+r.reset_credits_error : ''),'error'));
        }
        continue;
      }
      const bankedAt=Number.isFinite(r.reset_credits_observed_at) ? r.reset_credits_observed_at : null;
      const bankedAge=bankedAt !== null ? Math.max(0, now-bankedAt) : Number.isFinite(r.reset_credits_age_seconds) ? r.reset_credits_age_seconds : null;
      const ageNote=bankedAge !== null && bankedAge >= 60 ? ' · banked list read '+ago(bankedAge) : '';
      const live=credits.filter(c=>c && at(c) > now).sort((a,b)=>at(a)-at(b)), total=live.reduce((n,c)=>n+count(c),0);
      nodes.push(noteNode(source.name+' · '+(total ? total+' available' : 'none banked')+(stale ? ' · as of the last reading' : '')+ageNote+retryText(r),stale ? 'stale' : ''));
      for (const c of live) {
        const known=at(c) !== Infinity, left=known ? at(c)-now : null, urgent=known && left < 86400;
        const clears=Array.isArray(c.clears) && c.clears.length ? 'clears '+c.clears.map(k=>CLEARS[k] || String(k).replace(/_/g,' ')).join(' + ') : '';
        const held=c.paused || c.usable_now === false ? 'held · not usable right now' : '';
        nodes.push(meterNode({dot:urgent ? 'urgent' : true,label:(count(c) > 1 ? count(c)+'× ' : '')+(known ? minuteStamp(at(c)) : 'expiry unknown'),
          percent:known ? 'in '+span(left) : '',
          sub:[urgent ? '⚠ use it within 24 h or lose it' : '',clears,held],flag:urgent ? 'urgent' : stale ? 'stale' : '',
          title:source.name+' banked reset'+(c.title ? ' · '+c.title : '')+(known ? ' · expires '+new Date(at(c)*1000).toString() : '')+
            (Number.isFinite(c.granted_at) ? ' · granted '+minuteStamp(c.granted_at) : '')}));
      }
    }
    return nodes;
  }
  // @beacon[
  //   id=opc-pane@ocManagerMeter,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Context view's OpenCode Manager meter: the newest measured assistant call's input + cache read + cache write + output + reasoning against that model's window, with its basis and as-of time; unknown never becomes zero or a blocker, and it is a separate row from Claude's gauge and the account allotments.,
  // ]
  function ocManagerMeter(t) {
    const known=state.ocContexts.get(t.sessionId), c=known?.context, selected=t.sessionId === state.selected;
    const label=t.title || t.sessionId, err=known?.error;
    if (!known) return meterNode({known:'false',label,selected,percent:'—',sub:'reading…'});
    if (!c) return meterNode({known:'false',label,selected,percent:'—',
      sub:err ? 'context read failed: '+String(err).slice(0,120) : 'no measured assistant call yet'});
    const used=Number.isFinite(c.usedTokens) && c.usedTokens >= 0 ? c.usedTokens : null;
    const window=Number.isFinite(c.window) && c.window > 0 ? c.window : null;
    const share=used !== null && window ? Math.min(100,100*used/window) : null;
    const at=Number.isFinite(c.measuredAt) && c.measuredAt > 0 ? ' · as of '+clockTime(c.measuredAt) : '';
    const basis=typeof c.basis === 'string' && c.basis ? c.basis : 'newest assistant call';
    return meterNode({known:used === null ? 'false' : window ? 'true' : 'tokens',fill:share,label,selected,
      percent:share === null ? '—' : Math.round(share)+'%',
      amount:used === null ? '—' : tokenCount(used)+' / '+(window ? tokenCount(window) : '?'),
      sub:'OpenCode · '+basis, flag:err ? 'stale' : '',
      title:'OpenCode context '+(used === null ? 'unknown' : used.toLocaleString('en-US')+' tokens')+
        (window ? ' of '+window.toLocaleString('en-US')+(share !== null ? ' ('+share.toFixed(1)+'%)' : '') : ' · window unknown')+at+
        (err ? ' · last read failed: '+String(err).slice(0,120) : '')});
  }
  function managerMeter(t) {
    const known=state.contexts.get(t.executionId), r=known?.last, newest=known?.newest, selected=t.executionId === state.selected;
    const label=(t.title || t.executionId)+(t.account?.label ? ' · login '+t.account.label : ''), sleeping=t.lifecycle === 'sleeping' ? 'sleeping · ' : '';
    if (!r) return meterNode({known:'false',label,selected,percent:'—',
      sub:sleeping+(newest ? 'no figure yet'+(newest.reason ? ': '+String(newest.reason).slice(0,120) : '') : 'reading…')});
    const tokens=r.occupancy_tokens, window=Number.isSafeInteger(r.window_tokens) && r.window_tokens > 0 ? r.window_tokens : null;
    const share=window ? Math.min(100,100*tokens/window) : null, stale=newest !== r && newest?.state !== 'measured';
    const at=Number.isFinite(r.measured_at) && r.measured_at > 0 ? ' · as of '+clockTime(r.measured_at) : '';
    return meterNode({known:window ? 'true' : 'tokens',fill:share,label,selected,percent:share === null ? '—' : Math.round(share)+'%',
      amount:tokenCount(tokens)+' / '+(window ? tokenCount(window) : '?'),
      sub:sleeping ? 'sleeping' : stale ? 'last known figure · newest read unknown' : '', flag:stale ? 'stale' : '',
      title:'Context '+tokens.toLocaleString('en-US')+' tokens'+(window ? ' of '+window.toLocaleString('en-US')+' ('+share.toFixed(1)+'%)' : ' · window unknown')+at+
        ' · last completed model call (input + cache)'+(stale && newest?.reason ? ' · newest read: '+String(newest.reason).slice(0,120) : '')});
  }
  // @beacon[
  //   id=opc-pane@renderPhoneContext,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone Context composes Manager meters active-Claude banked resets and each provider controller's own viewed-account quota; the default poll never paints GPT quota plan or banked labels. Stale or failed-current readings have a boxed 18px orange foot, and stale banked resets are boxed orange above their grants. No selection or native action.,
  // ]
  function renderContext() {
    if (state.view !== 'context') return;
    fillMeters($('context-managers'),contextRows().map(managerMeter));
    const ocSection=$('context-opencode'); if (ocSection) fillMeters(ocSection,ocContextRows().map(ocManagerMeter));
    const u=state.usage, now=u ? u.now+(Date.now()-u.receivedAt)/1000 : Date.now()/1000;
    const waiting=!u ? (state.usageError ? 'Allotments unavailable: '+state.usageError : 'Reading allotments…') : 'Reading allotments…';
    // Both subscription controllers own their viewed login; no default/late poll can repaint it.
    window.OCAccounts?.get($('account'))?.paintQuota();
    window.OCChatGPTAccounts?.get($('chatgpt-account'))?.paintQuota();
    fillMeters($('banked'),bankedResetNodes(u,now,waiting));
    const age=Number.isFinite(u?.ageSeconds) ? u.ageSeconds+(Date.now()-u.receivedAt)/1000 : null;
    const old=age !== null && age > USAGE_STALE_SECONDS, failed=u?.error || (u && state.usageError);
    const wait=Number.isFinite(u?.retryAt) ? Math.max(0, u.retryAt-now) : null;
    $('usage-status').parentNode.dataset.stale=String(!!(old || failed));
    text($('usage-status'),u?.refreshing && age === null ? 'Reading the providers…' :
      age === null ? (failed ? 'Not read: '+failed : '') :
      (old || failed ? 'STALE · do not trust this as current · reading is '+ago(age).replace(/ ago$/,'')+' old' : 'Updated '+ago(age))+(u.refreshing ? ' · updating…' : '')+
      (wait !== null ? ' · waiting out the Claude rate limit · next read in '+span(wait) : '')+(failed ? ' · last refresh failed: '+failed : ''));
  }
  // Outside Chat the composer still talks to the selected Manager: its state is read every few seconds there, so Interrupt
  // and the target chip stay honest (Chat reads it on every poll). Send re-reads it before it posts anyway.
  const OBSERVE_AWAY_MS=3000;
  function observeAway() {
    if (Date.now() < state.observeNext) return;
    state.observeNext=Date.now()+OBSERVE_AWAY_MS; void observeState();
  }
  async function poll() {
    if (state.pollBusy) return;
    state.pollBusy=true;
    try {
      // Programs and View are pages in frames and ★ Starred reads its own store: here only the receipts and controls the
      // Managers need, and the selected Manager's state for the composer under them.
      if (state.view === 'programs' || state.view === 'glimpse' || state.view === 'starred' || state.view === 'running') { await pollReceipts(); pollControls(); observeAway(); return; }
      if (Date.now() >= state.nextList) await phoneLoadManagers();
      // A slow old receipt must not hold up the current conversation's read cadence.
      pollReceipts(); pollControls(); if (state.tune) void readTune();
      if (state.view === 'context') { void phoneReadContexts(); void phoneReadUsage(); renderContext(); observeAway(); return; }
      // The chips' quota shading: one cached usage read per STRIP_USAGE_MS (poll runs only while the page is visible).
      if (Date.now() >= state.stripUsageNext) { state.stripUsageNext=Date.now()+STRIP_USAGE_MS; void phoneReadUsage(); }
      // A viewed session's page carries its own state; the selected Manager is observed too, since the box talks to it.
      await Promise.all([phoneReadChat(),observeState()]);
    } finally { state.pollBusy=false; }
  }
  const PHONE_VIEWS=['chat','programs','running','starred','context','glimpse'];
  let phoneRunningPane=null;
  // @beacon[
  //   id=opc-pane@phoneRunningPane,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Mounts the one shared Running component from the lazy desktop inventory frame, without changing phone Programs. Its visible ⋯ and hold menu use that frame's existing star, pin, seal and selection owners, with the phone note editor and selection host passed through. Details, View session and Show in Programs keep their existing paths; hiding pauses reads. No new route, projector or store.,
  // ]
  function mountPhoneRunning() {
    const source=$('running-source');
    if(!phoneRunningPane) {
      phoneRunningPane=globalThis.opcRunningStrip?.mount(document,{
        rootId:'m-running-strip',frame:()=>source,enabled:()=>true,
        visible:()=>state.view==='running' && !document.hidden,touch:true,revealPane:()=>{},
        showEntry:phoneRevealSession,
        entryAction:(key,action,host)=>source.contentWindow?.opcSidebar?.runningAction?.(key,action,globalThis.opcNoteEditor,host),
        openEntry:key=>source.contentWindow?.opcSidebar?.openRunning?.(key,session=>{
          void phoneOpenSession({schemaVersion:1,type:'open-session',session});
        })
      });
      source.addEventListener('load',()=>{
        try { source.contentWindow?.opcSidebar?.shown?.(false); } catch (_) { /* the next strip tick reads a loaded source */ }
        phoneRunningPane?.tick(true);
      });
    }
    if(!source.getAttribute('src'))source.src='/sessions?embedded=1';
    phoneRunningPane?.tick(true);
  }
  // The composer (and Refine setup below it) stays under every view; body[data-view] lets the keyboard shell lay out as Chat's
  // or as the dock (m.css). Switching to another view lowers the keyboard, whichever view it goes to (Wispr keeps listening;
  // ⌨ brings it back); Chat asked for while it is already showing (Read ›, Show in conversation) keeps it, as before.
  // Programs stays mounted: tell its shared fold owner when it leaves/returns, never refold it here.
  // @beacon[
  //   id=opc-pane@showPhoneView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone's six view buttons share this switch: preserves the Manager/draft, closes transient controls and lowers the keyboard on a different view. Programs and View stay lazy and mounted; Running mounts the shared desktop list and pauses its reads on exit, taking the area below the view bar while its composer/extras are hidden only by CSS. Returning to any original view restores the same composer and behavior. The existing Programs visibility owner still receives its own shown state.,
  // ]
  function showPhoneView(view) {
    stripLog?.record('view-request:'+view);
    setMaximized(null); setMoreMenu(false); setChatMenu(false); closeTune(); setRounds(false);
    if (view !== state.view) $('draft').blur();
    if (state.view === 'starred' && view !== 'starred') {
      globalThis.opcItemStars?.listShown?.(false);
    }
    state.view=view; document.body.dataset.view=view;
    $('chat-view').hidden=view !== 'chat'; $('programs').hidden=view !== 'programs'; $('context').hidden=view !== 'context';
    $('glimpse').hidden=view !== 'glimpse'; $('starred').hidden=view !== 'starred'; $('running').hidden=view !== 'running';
    for (const name of PHONE_VIEWS) $('view-'+name).setAttribute('aria-pressed',String(view === name));
    $('view-'+view).scrollIntoView?.({block:'nearest',inline:'nearest'});
    renderTarget(); state.observeNext=0;
    if (view === 'programs') {
      const frame=$('programs-frame'); if (!frame.getAttribute('src')) frame.src='/m-programs.html';
      syncProgramManager();
    } else if (view === 'running') {
      mountPhoneRunning();
    } else if (view === 'glimpse') {
      // The View page loads once, on the first tap, and stays mounted (its document, scroll and choices kept); it reads
      // nothing until Dan chooses, and nothing at all while hidden. Shown again, a maximized View takes the screen again.
      const frame=$('glimpse-frame'); if (!frame.getAttribute('src')) frame.src='/glimpse.html';
      else { try { frame.contentWindow?.opcGlimpseView?.shown?.(); } catch (_) { /* not loaded yet: it asks by itself */ } }
    } else if (view === 'starred') {
      starredList();
    } else if (view === 'context') {
      state.contextNext.clear(); state.ocContextNext.clear(); state.nextList=0; renderContext(); void phoneReadUsage(); void window.OCAccounts?.get($('account'))?.refresh(false);
      void window.OCChatGPTAccounts?.get($('chatgpt-account'))?.refresh(); void poll();
    } else { state.nextList=0; void poll(); }
    try { $('programs-frame').contentWindow?.opcSidebar?.shown?.(view==='programs'); } catch (_) { /* lazy frame load synchronizes it */ }
    phoneRunningPane?.tick(true);
    stripLog?.record('view-shown:'+view);
  }
  // The frame's height as last applied (--m-viewport-height) and when: the strip log shows it, so a paste says whether the
  // frame still stands at a keyboard's height after the keyboard has gone.
  let frameSet=null;
  function updatePhoneViewport() {
    const viewport=window.visualViewport, style=document.documentElement.style, height=viewport?.height || window.innerHeight;
    style.setProperty('--m-viewport-top',(viewport?.offsetTop || 0)+'px');
    // Under a pressed text-box button the shell keeps its height (the chat is one screen tall, so a resize would move the
    // button); it follows the screen's top only, and the tap's end applies the rest (wireThumbStrip letGo).
    if (thumbStrip?.held()) { stripLog?.record('viewport-held',undefined,{height,frame:frameSet?.height ?? null}); return; }
    style.setProperty('--m-viewport-height',height+'px'); frameSet={height,at:performance.now()};
    document.body.dataset.keyboard=String(window.innerHeight-height > 120);
    thumbStrip?.fit();  // the keyboard shell keeps the text box and its buttons at home as the keyboard comes and goes
    stripLog?.record('viewport-fit');
  }
  // The keyboard shell's handle (wireThumbStrip), so maximize can hand the shell back.
  let thumbStrip=null;
  // @beacon[
  //   id=opc-pane@phoneThumbStrip,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Owns the phone keyboard shell and strip, in every view: in Chat as before, outside Chat as the dock (m.css: the same lifecycle, the page keeps its width with no strip, the view's panel exactly filling the screen above the composer at home from the composer block fit() publishes, ⌄ blurring; no strip drag, reading-line hold or frame scroll writes there). ⌨ (resume, synchronously inside its tap's own trusted pointerup and click, its pointerdown cancelled so the draft keeps any focus it has): never a blur, the caret and the box's inner scroll go to the draft's end, then focus() for WebKit to raise the keyboard; the shell follows the measured keyboard, not any focus (the dismissal stays remembered, so iOS's own refocus at the tap moves nothing, until fit() sees the visual viewport shrink below its height at the tap, then opens at home with the end pinned), so a tap that brings no keyboard leaves ⌨ and no strip. Focus opens at the draft's existing position without rewrapping its text; measured viewport contraction brings it home. Home reached with the keyboard (an opening at home, ⌨'s included, or a tap's shell meeting it as the frame resizes) holds through the keyboard's settling until Dan's own press, wheel or touch (homePin): a scroll of the frame he did not make (iOS's own as the keyboard rises) no longer takes it off home, so every later resize brings the box home, as the reply sheet follows the visual viewport. After contraction, FULL viewport height ends the shell even if activeElement stays the draft; that dismissal survives late focus notifications until a fresh draft press or measured keyboard reopening. Viewport-only reopening keeps the prior reading line and the last unobscured document position, not the keyboard-panned window. No guessed keyboard height, timer or forced focus/blur. stripScroll joins frame, conversation and rows above, downward flicks resting at home; native lower-row slides still reveal the views. Independently preserves the conversation's current top reading line at every shell boundary and after fit/viewport/page-scroll, with visualViewport.pageTop less window.scrollY for WebKit and Chrome; real intent releases it and Following pins the end. Draft end-pin only follows actual size/pan changes, never the focus tap; navigation, scrolling, selection, mid-text input or blur releases it, and earlier carets in tall editors stay native. Composer/view/Latest/rounds-sheet presses, a conversation ☆ or ● and the ★ sheet's keep geometry through blur and viewport changes until their tap is done, and whatever ends the tap always ends the press: its click (heard in the capture phase, before a handler such as ●'s or ☆'s can stop it), the action row's lift (wireTapOnLift acts there or declines it, and a declined lift gets no click), any touch lift beyond a tap's slop (liftStayed, the keyboard's pan reset allowed for), cancellation or the next press elsewhere; so a press whose click never comes no longer holds the keyboard-up frame after the keyboard has gone. A blur during the press that no focus followed ends the shell at its release, even with the draft still reported active. wireTapOnLift alone owns action-row lift activation. No synthetic view activation or iOS scroll reversal. A change of the page's own width (a rotation, an iPad's window; never a height, never the shell's narrowing) makes the line last remembered as the conversation scrolled the held line (widthChanged), kept through every later resize with no timer, unless Following or Dan's own scroll is moving (nothing written then); a conversation off the screen waits for Chat's return. Its handle gives the part of the conversation on the screen and retakes the held reading line after a deliberate jump (phoneShowTurn). Diagnostics expose measured keyboard dismissal plus press (its control and age)/home/hold and scroll writers.,
  // ]
  function wireThumbStrip() {
    const strip=$('thumb'), box=$('draft'), view=$('scroll'), conv=$('conversation');
    // The finger on the screen (client coordinates follow the layout viewport, which iOS moves under the keyboard);
    // the shell sits on the screen, so this is also the finger on the shell.
    const screenY=event=>event.clientY-(window.visualViewport?.offsetTop || 0);
    const room=node=>Math.max(0,node.scrollHeight-node.clientHeight);
    // The shell scroller's two landmarks: the chat filling the screen (its top at the top), and home (the text box and
    // its buttons at the bottom of the screen); whole pixels, which every engine's scroller can reach exactly.
    const viewTop=()=>view.getBoundingClientRect().top+view.clientTop;
    const chatAt=()=>Math.min(room(view),Math.max(0,Math.round(view.scrollTop+$('chat').getBoundingClientRect().top-viewTop())));
    const homeAt=()=>Math.min(room(view),Math.max(0,Math.round(view.scrollTop+$('composer').getBoundingClientRect().bottom+8-viewTop()-view.clientHeight)));
    // settle: the frame's height when a tap's focus opened the shell away from home (home follows once it resizes: the
    // keyboard); press: a finger on one of the text box's buttons, holding the shell still (below); hold: the line at the
    // top of what Dan sees of the conversation, kept the top line as the keyboard comes and goes (below).
    let shell=false, home=true, drag=null, glide=0, glideRun=0, carry=0, pageScroll=0, settle=null, press=null, hold=null;
    // homePin: the shell came home with the keyboard (it opened there, ⌨ included, or a tap's shell met it as the frame resized)
    // and stays home through the keyboard's settling, until Dan's own press, wheel or touch (letLineGo) or the shell's next change
    // (stop): a scroll of its frame he did not make (iOS's own, as the keyboard rises) leaves home as it is, so every later resize
    // brings the box home, as the reply sheet, which IS the visual viewport, follows it. Without it one such scroll left the box
    // below the keyboard for good: the chat is one screen tall, so each later resize kept it exactly as far below (303).
    let homePin=false;
    // Focus is not keyboard visibility on iOS: hide can retain activeElement, emit blur, or later re-emit focus.
    // Remember a MEASURED contraction/full-height return, not event order or a guessed keyboard-size threshold.
    // Only a fresh press in the draft (before caret placement) or another contraction starts it again.
    let keyboardSeen=false, keyboardHidden=false;
    // ⌨ asked for the keyboard (resume): the visual viewport's height at its tap, against which the keyboard is measured
    // (Chrome on iOS shrinks innerHeight with the keyboard, so the comparison with innerHeight never sees it there), and
    // when it is measured the shell opens at home rather than where the box was.
    let resumed=false, resumeFrom=0;
    // The draft's INNER scroll, independent of shell home and the conversation's reading line. Remember the end before
    // focus can scroll it; re-pin only after the viewport/box changes size, never under the caret-placing focus tap.
    // No scroll-event correction (which would fight native scrolling), focus, caret write or timed retry.
    let draftEnd=false, draftTap=null, draftOpening=null;
    const draftAtEnd=()=>room(box)-box.scrollTop <= 1;
    const draftViewport=()=>window.visualViewport?.height || window.innerHeight;
    const releaseDraftEnd=()=>{ draftEnd=false; draftTap=null; };
    box.addEventListener('pointerdown',event=>{
      releaseDraftEnd();
      if (document.activeElement !== box && event.isPrimary && event.button === 0) draftTap=draftAtEnd();
      if (event.isPrimary && event.button === 0) {
        keyboardSeen=!!window.visualViewport && window.visualViewport.height < window.innerHeight; keyboardHidden=false; resumed=false;
        if (document.activeElement === box && !shell) { pageScroll=window.scrollY; sync(true,true); }
      }
    },{passive:true});
    for (const kind of ['touchmove','wheel','pointercancel']) box.addEventListener(kind,releaseDraftEnd,{passive:true});
    box.addEventListener('keydown',event=>{ if (/^(Arrow|Page|Home|End)/.test(event.key)) releaseDraftEnd(); });
    // The opening tap may land a few characters short on the last line: that collapsed caret must not cancel its pin.
    // A range, a second tap, navigation or typing elsewhere is deliberate. Input capture precedes changedDraft's fit.
    const draftSelection=()=>{ if (document.activeElement === box && box.selectionStart !== box.selectionEnd) releaseDraftEnd(); };
    box.addEventListener('select',draftSelection); document.addEventListener('selectionchange',draftSelection);
    box.addEventListener('input',()=>{ if (box.selectionEnd !== box.value.length) releaseDraftEnd(); },{capture:true});
    function goHome() {
      const was=view.scrollTop; view.scrollTop=homeAt(); home=homePin=true;
      if (view.scrollTop !== was) stripLog?.record('go-home',undefined,{from:was,to:view.scrollTop});
    }
    function stop() {
      glideRun++; cancelAnimationFrame(glide); glide=0; carry=0; drag=null; settle=null; homePin=false; delete strip.dataset.pressed; state.stripDriving=false;
    }
    // The reading line. Opening or closing the shell narrows or widens the content by the strip's width (every row
    // rewraps, about 13 % taller or shorter) and moves the chat (one screen tall, home), and the keyboard then shrinks
    // the screen and iOS pans or scrolls the page under it; the conversation's scrollTop stays the same number, so
    // uncorrected it would point turns away from what Dan was reading, thousands of pixels on a long conversation (Safari
    // before 27 has no scroll anchoring, and on an iPhone with iOS 27 none acted either). So at every opening and every
    // closing the line at the top of what he sees of the conversation is taken afresh (the block it is in and how far
    // down that block) and kept the top line through every change that follows: the shell's own (sync, off, fit: home,
    // the box), each of the keyboard's resizes and pans as it comes or goes, and the page scrolling under it (iOS scrolls
    // it back as the keyboard leaves). Each put-back measures the page as it is then, so however many viewport events
    // iOS sends, in whatever order, the line ends at the top of what is on screen of the conversation, the same line
    // every time. Dan's own touch, press or wheel anywhere lets it go, and a conversation following its newest message
    // keeps following instead. Only the conversation's own scrollTop moves.
    // The screen in client coordinates (getBoundingClientRect's), which engines measure from different places: Chrome
    // from the layout viewport, so the screen's top is visualViewport.offsetTop; iOS WebKit from the visual viewport
    // itself, so it is 0 (with the keyboard up an iPhone reports offsetTop 340 and window.scrollY 340, and the frame
    // over the screen reads 0). Where the visual viewport sits in the document less the document's scroll is the
    // screen's top in both.
    function screenNow() {
      const vv=window.visualViewport, top=!vv ? 0 : Number.isFinite(vv.pageTop) ? vv.pageTop-window.scrollY : vv.offsetTop || 0;
      return {top,bottom:top+(vv?.height || window.innerHeight)};
    }
    // The part of the conversation on the screen: its box clipped to the screen and, with the shell on, to its frame.
    function seenPart() {
      const c=conv.getBoundingClientRect(), s=screenNow(), f=shell ? $('page').getBoundingClientRect() : s, top=c.top+conv.clientTop;
      return {top:Math.max(top,s.top,f.top),bottom:Math.min(top+conv.clientHeight,s.bottom,f.bottom)};
    }
    // The line at the top of that part (1 px in): the innermost block there, and how far down that block it is.
    function readingLine(following=state.follow) {
      if (following || state.view !== 'chat') return null;
      const part=seenPart(), y=part.top+1;
      if (!(part.bottom > part.top)) return null;
      const row=[...$('messages').children].find(n=>n.getBoundingClientRect().bottom > y); if (!row) return null;
      let node=row;  // the innermost block on that line (a deeper block comes later in document order)
      for (const n of row.querySelectorAll('p,li,pre,table,blockquote,h1,h2,h3,h4,h5,h6,summary,.m-head')) {
        const r=n.getBoundingClientRect(); if (r.height > 0 && r.top <= y && r.bottom > y) node=n;
      }
      const r=node.getBoundingClientRect();
      return {node,fraction:(y-r.top)/Math.max(1,r.height)};
    }
    // The held line back at the top of what is on screen of the conversation now (1 px in, as it was taken).
    function keepReading() {
      if (!hold) return;
      if (state.follow || !hold.node.isConnected) { hold=null; return; }  // following wins; a row repainted away is gone
      const part=seenPart(), r=hold.node.getBoundingClientRect();
      if (!(part.bottom > part.top) || !r.height) return;  // the conversation is not on the screen (a maximized panel, another view)
      const move=Math.round(r.top+hold.fraction*r.height-part.top-1);  // whole pixels: WebKit drops a scroll position's fraction
      if (!move) return;
      const at=conv.scrollTop; conv.scrollTop=at+move;
      if (conv.scrollTop !== at) stripLog?.record('hold:'+Math.round(conv.scrollTop-at));
    }
    // The shell belongs to the draft's keyboard session, not activeElement alone. A measured hide stays dismissed even
    // if iOS later re-emits draft focus during a control tap. A fresh draft press permits opening before keyboard resize.
    // In the combined view (not maximized; any view, a viewed session's Chat included), it opens at
    // home, or, for the box's own focus (keep), exactly where the box already is. The reading line is taken afresh first
    // (one still held from an earlier change stays only while the conversation is not on the screen to take it from)
    // and put back once the shell has changed (opening at home, where the box was, or closing).
    function sync(focused, keep=false) {
      focused=focused && !keyboardHidden;
      const was=keep && !shell ? box.getBoundingClientRect().top : null, on=focused && !state.maximized;
      if (on !== shell) hold=readingLine() || (state.follow ? null : hold);
      document.body.dataset.thumb=focused ? 'on' : '';
      if (on === shell) return;
      shell=on; stop(); stripLog?.record(on ? 'shell-on' : 'shell-off');
      if (on && was === null) goHome();
      else if (on) {
        const at=view.scrollTop;
        view.scrollTop+=box.getBoundingClientRect().top-was;
        if (view.scrollTop !== at) stripLog?.record('sync-keep',undefined,{from:at,to:view.scrollTop});
        home=homePin=Math.abs(view.scrollTop-homeAt()) < 2; if (!home) settle=view.clientHeight;
      }
      keepReading();
    }
    function off() {
      stripLog?.record('off-enter');
      const was=shell; sync(false);
      if (was && pageScroll) {
        const from=window.scrollY; window.scrollTo(0,pageScroll); keepReading();
        stripLog?.record('off-page-scroll',undefined,{from,to:window.scrollY,requested:pageScroll});
      }
      stripLog?.record('off-done');
    }
    // A tap that focuses the box places its caret at the finger's point in the layout as the browser finds it then, which
    // on iOS can be after this handler and after the next task. So the shell moves nothing under the finger: the box's
    // text keeps its width (m.css: its right padding holds the strip's room until the shell takes it) and the box keeps
    // its place on the screen; home comes when the keyboard resizes the frame.
    box.addEventListener('focus',()=>{
      draftEnd=draftTap ?? draftAtEnd(); draftTap=null;
      draftOpening={viewport:draftViewport(),top:window.visualViewport?.offsetTop || 0,height:box.clientHeight,resized:false};
      if (press?.blurred) { press.blurred=false; stripLog?.record('press-refocus'); }  // focus came back: no blur to apply
      if (!shell) pageScroll=window.scrollY; sync(true,true);
    });
    box.addEventListener('blur',()=>{
      releaseDraftEnd(); draftOpening=null; resumed=false;
      if (press) { press.blurred=true; stripLog?.record('press-blur'); }
      else { stripLog?.record('blur-off'); off(); }
    });
    // A finger on a text-box button (or its release link), a top view button, Latest or the rounds sheet holds the shell until that tap is done: no
    // home keeping (the status line changing size), no new frame height (the keyboard resizing; updatePhoneViewport) and
    // no shell going off on a blur moves the button between the touch and the click, which iOS hit-tests again where the
    // finger lifted. With the top row revealed by a native slide, off() would also restore the document's pre-focus scroll
    // and throw that row off screen before Programs/Context got their click. Keep that same press lifetime for both rows;
    // their ordinary click still owns the action. Whatever ends a tap ends its press: the click (heard before any handler
    // can stop it, as ● and ☆ do), the action row's lift (wireTapOnLift acts there, and a lift it declines gets no click:
    // disabled, or the finger moved off), any lift that moved beyond a tap's slop, a cancelled native scroll, or the next
    // press elsewhere. Otherwise a press whose click never came held the keyboard-up frame after the keyboard had gone
    // (Dan's RA&S tap after a dictation: a blank band where the keyboard was). A blur during the press that no focus
    // followed ends the shell then, even if iOS still reports the draft active (as a blur with no press does).
    function letGo(event) {
      const held=press;
      press=null; if (!held) return;
      stripLog?.record('press-release:'+(event?.type || 'other'),undefined,{target:held.target,heldMs:Math.round(performance.now()-held.at),blurred:held.blurred});
      if (held.blurred) off();
      updatePhoneViewport();  // the screen's size now, then fit
    }
    document.addEventListener('pointerdown',event=>{
      if (shell && event.target.closest?.('#m-composer button, #m-composer a, #m-views button, #m-latest, #m-notes, #m-rounds, #m-messages .m-reply, #m-messages .m-star, #m-messages .m-read, #m-stars, #m-starred')) {
        // A press on a held control while another is held takes the hold over: its own lift or click now ends it.
        const lift=event.pointerType !== 'mouse' && event.isPrimary && !!event.target.closest(LIFT_CONTROLS), node=event.target.closest('[id]');
        press={blurred:!!press?.blurred,id:event.pointerId,touch:event.pointerType !== 'mouse',lift,x:event.clientX,y:event.clientY,pan:pressPan(),
          at:performance.now(),target:node?.id || event.target.tagName?.toLowerCase() || '-'};
        stripLog?.record('press-start',undefined,{target:press.target,pointerType:event.pointerType,lift});
      } else letGo(event);
    },true);
    document.addEventListener('click',letGo,true);
    // The lift (after wireTapOnLift's own capture-phase decision): a touch press with no click to come lets go now.
    document.addEventListener('pointerup',event=>{
      const held=press; if (!held || !held.touch || event.pointerId !== held.id) return;
      if (held.lift || !liftStayed(held,event)) letGo(event);
      else stripLog?.record('press-lift',undefined,{target:held.target,waiting:'click'});
    });
    for (const node of [$('composer'),$('views'),$('latest'),$('notes'),$('rounds'),$('messages'),$('stars'),$('starred')]) node.addEventListener('pointercancel',letGo);
    // One continuous scroll through the combined view read as one document (+ toward the text box, − toward the oldest
    // message): the shell first brings the chat to fill the screen, then the conversation scrolls to its end, then the
    // shell goes on. Each part hands on exactly what it did not move (scrollers snap to whole pixels, WebKit's always);
    // a fraction held back inside a part is carried into the next move, and at the very end nothing is carried, so
    // reversing moves at once. Answers whether there was any way left to go.
    function stripScroll(delta) {
      let want=delta+carry, open=false, convMoved=false; carry=0;
      const chat=chatAt(), stages=want > 0 ? [[view,chat],[conv,room(conv)],[view,room(view)]] : [[view,chat],[conv,0],[view,0]];
      for (const [node,limit] of stages) {
        const at=node.scrollTop, left=limit-at;
        if (left*want <= 0 || Math.abs(left) < .5) continue;  // nothing left this way in this part
        const whole=Math.abs(want) >= Math.abs(left);
        node.scrollTop=whole ? limit : at+want;
        const got=node.scrollTop-at;
        open=true; convMoved=convMoved || (node === conv && got !== 0); want-=got;
        if (!whole) { carry=want; break; }
      }
      // At once, before a poll can act on a stale follow; the scroll event this write raises comes later (after the lift,
      // when the strip no longer drives) and must not decide again by the looser rule (the conversation's scroll listener).
      if (convMoved) { followCheck(); state.stripConvAt=conv.scrollTop; }
      home=Math.abs(view.scrollTop-homeAt()) < 2;
      return open;
    }
    // How far a scroll toward the bottom still is from home (0 at or past it).
    function untilHome() {
      const at=view.scrollTop, end=homeAt(), chat=chatAt();
      return at >= end-.5 ? 0 : Math.max(0,chat-at)+room(conv)-conv.scrollTop+end-Math.max(at,chat);
    }
    strip.addEventListener('pointerdown',event=>{
      event.preventDefault();  // a press must not move focus: the editor keeps its keyboard and range until a tap
      stop(); hold=null;  // Dan scrolls himself now
      const y=screenY(event);
      drag={id:event.pointerId,start:y,y,moved:false,samples:[[event.timeStamp,y]]}; state.stripDriving=true;
      try { strip.setPointerCapture(event.pointerId); } catch {}
      strip.dataset.pressed='true'; stripLog?.record('down',y);
    });
    strip.addEventListener('pointermove',event=>{
      if (!drag || event.pointerId !== drag.id) return;
      const y=screenY(event);
      if (drag.moved || Math.abs(y-drag.start) >= 8) {
        drag.moved=true; stripScroll(drag.y-y); drag.y=y;
        drag.samples.push([event.timeStamp,y]); if (drag.samples.length > 8) drag.samples.shift();
      }
      stripLog?.record('move',y);
    });
    const end=(event,cancelled)=>{
      if (!drag || event.pointerId !== drag.id) return;
      const done=drag, y=screenY(event); drag=null; delete strip.dataset.pressed; stripLog?.record(cancelled ? 'cancel' : 'up',y);
      if (cancelled || !done.moved) { state.stripDriving=false; if (!cancelled) box.blur(); return; }
      // A flick glides on, slowing like a native scroll, until it stops or meets the end; one toward the bottom from
      // above home comes to rest there, with the text box and its buttons in view, rather than sliding past them. Each
      // glide is its own run: a new press or the shell's end (stop) retires it at its next frame.
      const recent=done.samples.filter(([t])=>event.timeStamp-t <= 100), [t0,y0]=recent[0] || [event.timeStamp,y];
      let speed=event.timeStamp > t0 ? (y0-y)/(event.timeStamp-t0) : 0, last=performance.now();
      const run=++glideRun, bounded=speed > 0 && untilHome() > 0;
      const step=now=>{
        if (run !== glideRun) return;
        const dt=Math.min(32,now-last); last=now;
        const d=speed*dt, toHome=bounded ? untilHome() : Infinity, arrive=d >= toHome; speed*=Math.pow(.996,dt);
        const open=stripScroll(arrive ? toHome : d); stripLog?.record('glide');
        if (!open || arrive || Math.abs(speed) < .03) { glide=0; state.stripDriving=false; return; }
        glide=requestAnimationFrame(step);
      };
      if (Math.abs(speed) > .15) glide=requestAnimationFrame(step); else state.stripDriving=false;
    };
    strip.addEventListener('pointerup',event=>end(event,false)); strip.addEventListener('pointercancel',event=>end(event,true));
    // Belt and braces for WebKit: the strip's own touch never pans anything underneath (its drags are routed above).
    strip.addEventListener('touchmove',event=>event.preventDefault(),{passive:false});
    // A touch on the shell's content scrolls it natively; home is wherever that leaves it. A scroll he did not make while
    // the keyboard settles (homePin) leaves home as it is.
    view.addEventListener('scroll',()=>{ if (shell && !drag && !glide && !homePin) home=Math.abs(view.scrollTop-homeAt()) < 2; },{passive:true});
    // Dan's own doing lets the reading line go, and the home the keyboard's settling keeps (homePin): a press anywhere in the
    // page (a tap into the box comes before its focus, which takes the line afresh), the wheel, a touch moving, a key in the
    // conversation; the next opening or closing holds the line he is on then.
    const letLineGo=()=>{ hold=null; homePin=false; };
    for (const kind of ['pointerdown','wheel']) document.addEventListener(kind,letLineGo,{capture:true,passive:true});
    conv.addEventListener('touchstart',letLineGo,{passive:true}); view.addEventListener('touchmove',letLineGo,{passive:true}); conv.addEventListener('keydown',letLineGo);
    // Kept in place as the layout changes: home stays home (the keyboard arriving or leaving, the text box growing, a
    // status line), a conversation that follows its newest message keeps following when its box resizes, and otherwise
    // a held reading line stays the top line of what is on screen of the conversation, the shell on or off (the keyboard
    // leaving after the shell has gone). The viewport and the text box call it directly; the observer catches everything
    // else. A shell opened where the box was goes home once the frame resizes; under a pressed button nothing moves until
    // that tap is done (letGo).
    function fit() {
      const viewport=window.visualViewport;
      if (viewport && !press) {
        if (viewport.height < window.innerHeight && (shell || document.activeElement === box)) {
          keyboardSeen=true;
          if (keyboardHidden) {
            keyboardHidden=false; // pageScroll was sampled WITHOUT the keyboard, not from its new visual-viewport pan
            keepReading(); // finish the existing line in this measured viewport before sampling the opening boundary anew
            const after=resumed; resumed=false;
            sync(true,!after); stripLog?.record('keyboard-reopened',undefined,{via:after ? 'kbd' : 'viewport'});
          }
        } else if (resumed && keyboardHidden && document.activeElement === box && viewport.height < resumeFrom) {
          // ⌨'s keyboard, measured against the height at its tap: the shell opens at home with the end pinned. keyboardSeen
          // stays as it was: where innerHeight follows the keyboard the hide below must not take this for a dismissal.
          keyboardHidden=false; resumed=false; keepReading();
          sync(true,false); stripLog?.record('keyboard-reopened',undefined,{via:'kbd',from:resumeFrom,to:viewport.height});
        } else if (viewport.height >= window.innerHeight && keyboardSeen && !keyboardHidden) {
          // Finish the existing reading hold in the newly measured viewport BEFORE taking the closing boundary anew.
          keepReading(); keyboardHidden=true; stripLog?.record('keyboard-hidden'); off();
        }
      }
      if (state.follow && room(conv)-conv.scrollTop > .5) conv.scrollTop=conv.scrollHeight;
      if (press) return;
      // The dock's panel height (m.css): the composer, the gap above it and home's 8 px. Not under a pressed button.
      const block=Math.round($('composer').getBoundingClientRect().height+16)+'px', root=document.documentElement.style;
      if (root.getPropertyValue('--m-composer-block') !== block) root.setProperty('--m-composer-block',block);
      if (shell && settle !== null && Math.abs(view.clientHeight-settle) > .5) { settle=null; home=homePin=true; }
      if (shell && home && !drag && !glide) {
        const at=homeAt();
        if (Math.abs(view.scrollTop-at) > .5) {
          const from=view.scrollTop; view.scrollTop=at; stripLog?.record('fit-home',undefined,{from,to:view.scrollTop});
        }
      }
      if (!drag && !glide) keepReading();
      if (draftEnd && draftOpening && document.activeElement === box && box.clientHeight > 0) {
        const viewport=draftViewport(), top=window.visualViewport?.offsetTop || 0, height=box.clientHeight;
        draftOpening.resized ||= viewport !== draftOpening.viewport || top !== draftOpening.top || height !== draftOpening.height;
        Object.assign(draftOpening,{viewport,top,height});
        // A compact box shows only the last three lines. In a tall editor a tap can choose text far above the end:
        // leave its native caret scroll alone rather than pin that caret off screen when the keyboard shrinks it.
        if (draftOpening.resized && !draftAtEnd() && (compactDraft.matches && state.maximized !== 'draft' || !box.value.slice(box.selectionEnd).trim())) {
          const was=box.scrollTop; box.scrollTop=box.scrollHeight;
          stripLog?.record('draft-pin:'+Math.round(box.scrollTop-was));
        }
      }
    }
    if (typeof ResizeObserver === 'function') { const keep=new ResizeObserver(fit); keep.observe(view); keep.observe($('composer')); keep.observe(conv); keep.observe(box); }
    // The page's own width changing (a rotation, an iPad's window split or resized) rewraps every row as the shell does, but
    // unannounced: by the time anything here runs the layout has moved, and going wider the browser may already have clamped
    // scrollTop, whose scroll event can come first and, at the very end, read as Following. So the line at the top is
    // remembered as the conversation scrolls, and the change makes it the held line: put back before paint, again by fit
    // however many resizes follow, until Dan's own touch lets it go (block and fraction mean the same at any width, so
    // there and back does not creep, and the next change holds it again). Only the page's width triggers it: never a
    // height (the keyboard), never the conversation's width (the shell narrows that and holds its own line). A
    // conversation off the screen waits for Chat to come back. While Dan's scroll moves iOS owns the position: nothing is
    // written (WIDTH_STILL_MS, not STILL_MS: a rotation can stall the page, and a page that has heard nothing for 150 ms
    // may only be stalled while the fling goes on). A spurious change finds the line where it is and writes nothing.
    // Following stays fit's.
    const WIDTH_STILL_MS=500;
    let line=null, pageWidth=document.documentElement.clientWidth;
    function widthChanged() {
      const width=document.documentElement.clientWidth;
      if (width === pageWidth || !conv.clientWidth) return false;
      pageWidth=width;
      if (!state.follow && !drag && !glide && performance.now()-state.scrollMoved >= WIDTH_STILL_MS && (hold ||= line)) {
        line=hold; keepReading();
        // Neither the clamp's scroll event nor this write's is Dan's scroll: already judged (no Following), no page read.
        state.stripConvAt=conv.scrollTop; state.scrollIntent=-INTENT_MS;
        stripLog?.record('width-hold',undefined,{width,top:conv.scrollTop});
      }
      return true;
    }
    // Ahead of the page's own scroll listener (phoneStart), so a clamp arriving first is taken for what it is; and so ahead
    // of its followCheck: the line is taken whatever Following says, and Following is judged at the change.
    conv.addEventListener('scroll',()=>{ if (!widthChanged()) line=hold || readingLine(false) || line; },{passive:true});
    if (typeof ResizeObserver === 'function') { const turned=new ResizeObserver(widthChanged); turned.observe(document.documentElement); turned.observe(conv); }
    // The page scrolling under the conversation moves what is on screen of it (iOS scrolls the page back as the keyboard
    // leaves, after the shell has gone): the held line goes back to the top.
    window.addEventListener('scroll',()=>{
      // A no-keyboard page-reveal gesture may change the document's own place while the draft stays active.
      // Read it there for a viewport-only reopening; never save iOS's keyboard pan as that document position.
      if (!shell && (!window.visualViewport || window.visualViewport.height >= window.innerHeight)) pageScroll=window.scrollY;
      if (hold && !press && !drag && !glide) keepReading();
    },{passive:true});
    // ⌨ Keyboard at the end, run synchronously inside the tap's own trusted events (phoneStart: its pointerup as the finger
    // lifts, and its click if iOS sends one): WebKit raises the software keyboard only for a focus made while the
    // user's tap is being handled (no await, timer or animation frame between). Dan's capture (2026-11-01T20:10Z) showed
    // why the first ⌨ failed: iOS had kept the draft focused with the keyboard down; the tap made the page active again and
    // iOS re-sent the draft's focus by itself 26 ms after the touchend; that focus alone opened the keyboard-up layout,
    // which hid ⌨ under the finger, and iOS then sent no click, so the click-only focus never ran. Now: never a blur (⌨'s
    // pointerdown is cancelled so its press cannot take the draft's focus either), the caret and the box's inner scroll go
    // to the end, then focus(): a blurred draft gets a real focus inside the tap, a draft still focused gets the refocus
    // WebKit raises its keyboard again for. And the shell follows the MEASURED keyboard, not any focus: the dismissal stays
    // remembered (so iOS's own refocus moves nothing and the click is not lost) until fit() sees the visual viewport shrink
    // below its height at the tap, which opens the shell at home with the end pinned (and the reading line held); a tap
    // that brings no keyboard leaves ⌨ and no strip, exactly as before it. A later finger tap in the box still puts the
    // caret where it lands, and Chat's ordinary tap in the box is unchanged.
    function resume(event) {
      if (shell) return;  // the keyboard is already measured and the shell open: nothing more to ask for
      const before=document.activeElement === box;
      if (!resumed) {
        releaseDraftEnd(); keyboardHidden=true; resumed=true; resumeFrom=draftViewport();
        hold=readingLine() || (state.follow ? null : hold);
      }
      const toEnd=()=>{ const end=box.value.length; box.setSelectionRange(end,end); box.scrollTop=box.scrollHeight; };
      toEnd();
      box.focus();
      toEnd();  // an engine that restores an earlier caret on focus: the end again, before anything is painted
      draftEnd=true; draftOpening={viewport:resumeFrom,top:window.visualViewport?.offsetTop || 0,height:box.clientHeight,resized:false};
      stripLog?.record('kbd-end',undefined,{event:event?.type || '-',trusted:event?.isTrusted ?? null,target:event?.target?.id || '-',
        prevented:event?.defaultPrevented ?? null,focusedBefore:before,focusedAfter:document.activeElement === box,from:resumeFrom});
    }
    // part: what is on the screen of the conversation now; reading: the conversation was moved on purpose (a jump), so a
    // line held through the keyboard's coming and going is the one at the top now.
    return {sync:()=>{ stripLog?.record('shell-sync'); sync(document.activeElement === box); },fit,held:()=>!!press,resume,
      part:seenPart,reading:()=>{ if (hold) hold=readingLine(); },
      diagnostics:()=>({shell,home,homePin,settle,pageScroll,press:press ? (press.blurred ? 'blurred' : 'held') : '-',pressOn:press?.target ?? null,
        pressMs:press ? Math.round(performance.now()-press.at) : null,hold:!!hold,draftEnd,keyboardSeen,keyboardHidden,resumed,resumeFrom})};
  }
  // Where the screen sat in the page at a press (the visual viewport's offsetTop and pageTop, and window.scrollY), so its
  // lift can be read against it: as the keyboard hides during a press iOS resets that pan (all three fall back to 0), and a
  // lift read across the reset can report a point moved by the pan although the finger stayed (Dan's RA&S tap, Chrome on iOS).
  function pressPan() {
    const vv=window.visualViewport;
    return [vv?.offsetTop || 0,Number.isFinite(vv?.pageTop) ? vv.pageTop : window.scrollY,window.scrollY];
  }
  // A lift within 12 px of its press, as the events report it or with the pan's measured change since the press undone
  // (either way: the lift may be read before or after the page moves). No guessed height; a finger that really moved
  // beyond a tap's slop is not a tap (iOS cancels a touch that pans).
  function liftStayed(down, event) {
    const now=pressPan(), dx=event.clientX-down.x, dy=event.clientY-down.y;
    return [0,...now.map((at,i)=>at-down.pan[i])].some(shift=>Math.hypot(dx,dy-shift) <= 12 || Math.hypot(dx,dy+shift) <= 12);
  }
  // The controls that act on a touch's lift, before the keyboard shell can come or go under the finger: the action row and
  // the held-Send release directly below it, and the older-Manager banner's one tap.
  const LIFT_CONTROLS='#m-actions > button, #m-release > button, #m-older-move';
  // @beacon[
  //   id=opc-pane@phoneTapOnLift,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The text box's action row (Refine, After ---, ⋯, RA&S, Send), its held-Send release button and the older-Manager banner's one tap (LIFT_CONTROLS) act when a touch lifts, before iOS's late click can miss a keyboard-shifted control. A lift within the existing 12px slop (liftStayed, including measured pan correction) clicks its captured button once; the following compat click is swallowed once. Its click or a declined lift releases the keyboard shell's press hold. wirePasteSelection retains the live-keyboard range; full-height controls, mouse, keyboard and VoiceOver keep native focus/click behavior. Opt-in strip diagnostics still record declined lifts and swallowed late clicks.,
  // ]
  function wireTapOnLift() {
    let tap=null, swallowUntil=0;
    document.addEventListener('pointerdown',event=>{
      swallowUntil=0;  // a new touch: the last lift's click is not coming any more
      const button=event.pointerType !== 'mouse' && event.isPrimary ? event.target.closest?.(LIFT_CONTROLS) : null;
      tap=button ? {button,id:event.pointerId,x:event.clientX,y:event.clientY,pan:pressPan()} : null;
    },true);
    document.addEventListener('pointercancel',()=>{ tap=null; },true);
    document.addEventListener('pointerup',event=>{
      const t=tap; tap=null;
      if (!t || event.pointerId !== t.id) return;
      // A touch that went down on the button and lifted in place is a tap on it (iOS cancels one that pans), even where the
      // finger crossed its edge (iOS's own click would take it) or iOS moved the page under it as the keyboard hid.
      if (t.button.disabled || !liftStayed(t,event)) {
        stripLog?.record('action-lift-declined',event.clientY,{target:t.button.id,disabled:t.button.disabled,x:event.clientX,y:event.clientY,downX:t.x,downY:t.y});
        return;
      }
      stripLog?.record('action-lift',event.clientY,{target:t.button.id,x:event.clientX,y:event.clientY,downX:t.x,downY:t.y});
      t.button.click();  // its own click handler, now, before anything moves; its click lets the shell's press go (letGo)
      swallowUntil=performance.now()+1000;
    },true);
    window.addEventListener('click',event=>{
      if (!swallowUntil) return;
      const late=performance.now() < swallowUntil; swallowUntil=0;
      if (late) {
        stripLog?.record('action-late-click-swallowed',event.clientY,{target:event.target?.id || event.target?.tagName,x:event.clientX,y:event.clientY});
        event.preventDefault(); event.stopImmediatePropagation();
      }
    },true);
  }
  // ⋯ → Strip diagnostics (or ?thumbdebug=1): null until switched on for this page load.
  let stripLog=null;
  // @beacon[
  //   id=opc-pane@phoneStripLog,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Passive on-device keyboard-shell diagnostics, off until ⋯ → Strip diagnostics or ?thumbdebug=1. Format 2 retains interaction/input/focus/press/view and shell-owner milestones since recording began, with continuous geometry only for the last 10 s, preserving arrival order even at equal clock ticks. Window capture/bubble rows distinguish original target/hit, native event provenance and focus before/after app handlers; snapshots include the actual views/Programs boxes, draft length (never text), selected view, saved page scroll and press/home/hold ownership (a held press names its control and how long it has been held), and the frame's height as last applied with the log ms it was set, beside the existing viewport/scroller/caret columns. A press records its start (control, pointer type, whether the action row's lift owns it), each held viewport change, its lift (acted, declined or waiting for the click) and its release (by what, after how long, whether a blur was applied), so a paste says how a press ended or that it never did. Existing shell writes name their from/to and call site. ⌨ records each trusted event that ran it (type, trusted, target, prevented, draft focused before and after, the viewport height at the tap) and, 1.5 s after the first, whether the visual viewport shrank below that height (the keyboard came), the focus, the shell's state and whether ⌨ still shows; the measured reopening says whether ⌨ asked for it. A row on a strip pill names it (draft or ↩ reply, pick or ✕), contextmenu is recorded, and the strip's chip menu records its opening (box, items, whether its first item is on screen and hit-testable) and closing, so a hold that seems to do nothing on the phone says which it was. No input/focus/scroll behavior change, request or stored log.,
  // ]
  function phoneStripLog() {
    const recent=[], milestones=[], t0=performance.now(), KEEP_MS=10000, n=v=>Number.isFinite(v) ? String(Math.round(v*10)/10) : '-';
    let frames=0, until=0, order=0;
    const identity=node=>node?.id || (node?.tagName ? node.tagName.toLowerCase()+(node.closest?.('[id]')?.id ? '@'+node.closest('[id]').id : '') : '-');
    const bounds=node=>{ const r=node.getBoundingClientRect(); return [r.left,r.top,r.width,r.height].map(v=>Math.round(v*10)/10); };
    const prune=now=>{ while (recent.length && (recent.length > 4000 || now-recent[0][0] > KEEP_MS)) recent.shift(); };
    const record=(kind, finger, detail={}, milestone=false)=>{
      const now=performance.now(), vv=window.visualViewport, view=$('scroll'), conv=$('conversation'), box=$('draft');
      const shellBox=$('page').getBoundingClientRect(), stripBox=$('thumb').getBoundingClientRect();
      // frame: the height the frame was last given (--m-viewport-height) and this log's ms when it was (a press holds it).
      const info={view:state.view,focus:identity(document.activeElement),draftLength:box.value.length,documentY:document.scrollingElement?.scrollTop,
        views:bounds($('views')),programs:bounds($('view-programs')),shellState:thumbStrip?.diagnostics(),
        frame:frameSet ? [Math.round(frameSet.height*10)/10,Math.round(frameSet.at-t0)] : null,...detail};
      (milestone ? milestones : recent).push([now,[n(now-t0),kind,n(finger),n(view.scrollTop),n(view.scrollHeight-view.clientHeight),n(conv.scrollTop),n(conv.scrollHeight-conv.clientHeight),
        n(window.scrollY),n(vv?.offsetTop),n(vv?.height),n(vv?.pageTop),n(window.innerHeight),n(shellBox.top),n(shellBox.height),n(stripBox.top),n(stripBox.height),
        state.follow ? 'follow' : '-',document.body.dataset.thumb === 'on' ? (state.maximized ? 'maximized' : 'shell') : '-',
        n(box.scrollTop),n(box.scrollHeight-box.clientHeight),n(box.selectionStart),n(box.selectionEnd)].join(' ')+' | '+JSON.stringify(info),order++]);
      prune(now);
    };
    // Every frame while a drag or glide runs, and a little after it: what the screen did between the events.
    const frame=()=>{ record('frame'); frames=performance.now() < until ? requestAnimationFrame(frame) : 0; };
    window.visualViewport?.addEventListener('resize',()=>record('vv-resize')); window.visualViewport?.addEventListener('scroll',()=>record('vv-scroll'));
    window.addEventListener('scroll',()=>record('window-scroll'),{passive:true});
    $('scroll').addEventListener('scroll',()=>record('view-scroll'),{passive:true});
    $('conversation').addEventListener('scroll',()=>record('conv-scroll'),{passive:true});
    $('draft').addEventListener('scroll',()=>record('draft-scroll'),{passive:true});
    // Window capture runs before the document's press handler and the draft's blur/input handlers, even when recording
    // was enabled later. Bubble sees their effects. No preventDefault, focus, caret, scroll or activation writes here.
    const eventRow=(event,phase)=>{
      const point=event.changedTouches?.[0] || event, x=point.clientX, y=point.clientY;
      const detail={target:identity(event.target),related:identity(event.relatedTarget),trusted:event.isTrusted,defaultPrevented:event.defaultPrevented};
      // A press on a strip pill names the pill: a draft's or a ↩ reply's, its pick or its ✕ (what a hold on a real phone delivers).
      const pill=event.target?.closest?.('.dr-pill');
      if (pill) detail.pill=(pill.querySelector('.opc-reply-chip') ? 'reply' : 'draft')+':'+(event.target.closest('.dr-delete') ? 'delete' : 'pick');
      if (Number.isFinite(x) && Number.isFinite(y)) Object.assign(detail,{x,y,hit:identity(document.elementFromPoint(x,y)),pointerType:event.pointerType || (event.changedTouches ? 'touch' : 'mouse'),
        targetBox:event.target?.getBoundingClientRect ? bounds(event.target) : null});
      if ('inputType' in event) Object.assign(detail,{inputType:event.inputType,dataLength:typeof event.data === 'string' ? event.data.length : null,composing:event.isComposing});
      record(event.type+':'+phase,y,detail,true);
    };
    for (const kind of ['pointerdown','pointerup','pointercancel','touchstart','touchend','touchcancel','mousedown','mouseup','click','contextmenu','focus','blur','focusin','focusout','beforeinput','input','paste']) {
      window.addEventListener(kind,event=>eventRow(event,'capture'),{capture:true,passive:true});
      if (kind !== 'focus' && kind !== 'blur') window.addEventListener(kind,event=>eventRow(event,'bubble'),{passive:true});
    }
    // The strip's chip menu (drafts.js, a pill's hold): when it opens, where, its items, and whether its first item is on screen and can
    // be hit there; and when it closes. A hold that 'does nothing' then says whether no menu opened or one opened out of sight.
    let menuShown=false;
    new MutationObserver(()=>{
      const menu=$('composer').querySelector('.dr-menu');
      if (!!menu === menuShown) return;
      menuShown=!!menu;
      if (!menu) return record('chip-menu-closed',undefined,{},true);
      const first=menu.querySelector('button'), r=first?.getBoundingClientRect(), x=r ? r.left+r.width/2 : NaN, y=r ? r.top+r.height/2 : NaN;
      const bottom=(window.visualViewport?.offsetTop || 0)+(window.visualViewport?.height ?? window.innerHeight);
      record('chip-menu-open',y,{box:bounds(menu),items:[...menu.querySelectorAll('button')].map(b=>b.textContent.slice(0,28)),
        firstOnScreen:!!r && r.top >= 0 && r.bottom <= bottom,firstHit:Number.isFinite(x) && !!first.contains(document.elementFromPoint(x,y))},true);
    }).observe($('composer'),{childList:true,subtree:true});
    record('start',undefined,{},true);
    return {
      record(kind, finger, detail) {
        record(kind,finger,detail,!/^(move|glide|hold:|draft-pin:)/.test(kind)); until=Math.max(until,performance.now()+600);
        if (!frames) frames=requestAnimationFrame(frame);
        // ⌨: one more row 1.5 s after its tap, so a paste alone says whether the keyboard came back (a record, nothing else).
        if (kind === 'kbd-end') setTimeout(()=>{
          const vv=window.visualViewport;
          const tapHeight=detail?.from ?? null;
          record('kbd-after-1.5s',undefined,{keyboardCame:!!vv && tapHeight !== null && vv.height < tapHeight,heightAtTap:tapHeight,vvHeight:vv?.height ?? null,
            innerHeight:window.innerHeight,focus:document.activeElement?.id || '-',thumb:document.body.dataset.thumb || '-',kbdShown:!!$('kbd')?.getClientRects().length},true);
        },1500);
      },
      text:()=>{
        prune(performance.now()); const rows=[...milestones,...recent].sort((a,b)=>a[2]-b[2]);
        return ['Thumb strip diagnostics · '+new Date(Date.now()).toISOString()+' · format 2 · '+milestones.length+' interaction rows since recording began; '+recent.length+' geometry rows, the last '+KEEP_MS/1000+' s',navigator.userAgent,
        'screen '+screen.width+'x'+screen.height+' @'+devicePixelRatio+' · window '+innerWidth+'x'+innerHeight+' · standalone '+(navigator.standalone === true)+
          ' · visualViewport '+!!window.visualViewport,
        'columns: ms event finger viewTop viewMax convTop convMax windowY vvTop vvHeight vvPageTop innerHeight shellTop shellHeight stripTop stripHeight follow mode draftTop draftMax caretStart caretEnd | JSON (view, focus, draftLength, documentY, views/Programs [left,top,width,height], shellState (press: held/blurred, its control, ms held), frame [height, ms set]; event target/hit/provenance, input type/length only)',
        ...rows.map(row=>row[1])].join('\n');
      }};
  }
  function startStripLog() {
    if (stripLog) return;
    stripLog=phoneStripLog();
    const item=$('strip-log'); item.lastChild.textContent='Open a snapshot and copy it; strip recording is on';
  }
  // @beacon[
  //   id=opc-pane@phoneDiagnosticReport,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Builds a few-KB Send investigation copy without dropping a retained Finish event: dictionary-pack values then emit only changed columns and lossless millisecond offsets from one ISO clock. Presence and change masks preserve missing versus null and outcome arrays use runs. Strip interaction and geometry detail stays in the explicit Full log choice; the previous 30 KiB ceiling remains for unusually diverse traces. No draft or clipboard writes.,
  // ]
  function phoneDiagnosticReport(trace, strip) {
    const cap=30*1024, target=8*1024, size=text=>new TextEncoder().encode(text).length;
    const columns=[...new Set(trace.flatMap(row=>Object.keys(row)))], strings=[], indexes=new Map();
    const intern=value=>{ if (!indexes.has(value)) { indexes.set(value,strings.length); strings.push(value); } return indexes.get(value); };
    const timed=trace.length>0 && trace.every(row=>typeof row.at === 'string' && Number.isFinite(Date.parse(row.at)) && new Date(row.at).toISOString() === row.at);
    const baseAt=timed ? trace[0].at : null, baseMs=timed ? Date.parse(baseAt) : 0;
    const stringColumns=columns.filter(key=>!(timed && key === 'at') && trace.some(row=>typeof row[key] === 'string'));
    const arrayStringColumns=columns.filter(key=>trace.some(row=>Array.isArray(row[key])));
    let previous=[];
    const rows=trace.map(row=>{
      const cells=columns.map(key=>{
        const value=row[key];
        if (timed && key === 'at') return Date.parse(value)-baseMs;
        if (typeof value === 'string') return intern(value);
        if (Array.isArray(value)) {
          const items=value.map(intern), runs=[];
          for (const item of items) { const last=runs.at(-1); if (last?.[0] === item) last[1]++; else runs.push([item,1]); }
          return JSON.stringify({runs}).length<JSON.stringify(items).length ? {runs} : items;
        }
        return value ?? null;
      });
      const present=columns.reduce((mask,key,index)=>mask+(Object.hasOwn(row,key) ? 2**index : 0),0);
      const changed=columns.reduce((mask,key,index)=>mask+((present&2**index) &&
        (previous[index] === undefined || JSON.stringify(cells[index]) !== JSON.stringify(previous[index])) ? 2**index : 0),0);
      previous=cells.map((cell,index)=>(present&2**index) ? cell : undefined);
      return [present,changed,...cells.filter((_,index)=>changed&2**index)];
    });
    const marker='Finish and send diagnostics (this page; no audio or draft text):\n';
    const packed={format:'Finish trace v2',rowMasks:['present','changed'],
      decode:'Masks use column bits. Values follow changed columns in order; other present columns keep their prior value. Absent columns disappear. String columns index strings; array values may use runs. At is baseAt plus milliseconds when baseAt is non-null.',
      baseAt,columns,stringColumns,arrayStringColumns,strings,rows};
    const lead=marker+JSON.stringify(packed);
    const all=strip.split('\n').filter(line=>/^\d+(?:\.\d+)? /.test(line));
    const full=marker+JSON.stringify(trace,null,2)+'\n\nFull strip diagnostics:\n'+strip;
    const tail='\n\nRecent strip interactions: 0 of '+all.length+' copied; all interaction and geometry detail omitted. '+
      'The complete retained Finish trace is above. Full log is the separate unabridged choice.';
    if (size(lead)>cap-512) return {text:'The complete retained Finish trace exceeds the compact copy budget. Choose Full log to view and copy it explicitly; no trace was deleted.',full,cap,target};
    return {text:lead+tail,full,cap,target};
  }
  // @beacon[
  //   id=opc-pane@phoneStripDiagnostics,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One diagnostics tap opens a stable investigation-sized Finish trace with no event loss. Copy writes synchronously in its click and reports Copying then Copied size or manual selection. Full log including strip geometry remains an explicit larger choice; reopening resets to the small report and no action writes to a message draft.,
  // ]
  function phoneStripDiagnostics() {
    setMoreMenu(false);
    startStripLog();
    const report=phoneDiagnosticReport(dictation?.diagnostics?.() || [],stripLog.text());
    const dialog=$('strip-log-box'), area=$('strip-log-text'), status=$('strip-log-status');
    const kb=text=>(new TextEncoder().encode(text).length/1024).toFixed(1);
    area.value=report.text; status.textContent='Snapshot: '+kb(area.value)+' KB. Tap Copy; nothing is sent or pasted into your draft.';
    $('strip-log-copy').onclick=()=>{
      status.textContent='Copying…';
      const failed=()=>{status.textContent='Clipboard unavailable. Select the text below and copy it by hand.';};
      try {
        const text=area.value, writing=navigator.clipboard.writeText(text); // inside this click, before any await
        Promise.resolve(writing).then(()=>{status.textContent='Copied '+kb(text)+' KB. Paste it where you choose; nothing was submitted.';},failed);
      } catch (_) { failed(); }
    };
    $('strip-log-full').onclick=()=>{
      area.value=report.full;
      status.textContent='Full log: '+kb(area.value)+' KB, unabridged. Tap Copy only if you want this larger snapshot.';
    };
    $('strip-log-close').onclick=()=>dialog.close();
    if (!dialog.open) dialog.showModal();
  }
  // @beacon[
  //   id=opc-pane@phoneMaximize,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Independent text box/chat/programs/★ Starred maximize toggles reuse mounted DOM over the visual viewport without moving the reader; maximized Chat, Programs, ★ Starred and View's image lightbox cover the composer (m.css; View's own maximize is phoneViewMaximized, which keeps it), and the text box's own maximize works from every view (its ⌨ hidden, its margin doing that job); Programs synchronizes its Show-row restore button and hides header extras including live scope. The lightbox/card hooks retain their whole-screen ownership and the text box its scroll runway and thumb margin.,
  // ]
  function setMaximized(kind) {
    const previous=state.maximized;
    if (kind && !previous) state.normalScroll=window.scrollY;
    // The conversation leaves the screen under the maximized text box: the rounds sheet opened from its pill opens where Dan was.
    if (kind === 'draft' && previous !== 'draft') { const at=readingPlace(); state.readingPlace=at ? {chat:shown(),at} : null; }
    state.maximized=kind; document.body.classList.toggle('m-maximized',!!kind); document.body.dataset.maximized=kind || '';
    const panels={draft:'composer',chat:'chat',programs:'programs',starred:'starred'}, names={draft:'text box',chat:'chat',programs:'programs',starred:'★ Starred'};
    for (const name of Object.keys(panels)) {
      const on=name === kind, button=$(name+'-max'), label=on ? 'Restore the normal view' : 'Maximize '+names[name];
      $(panels[name]).classList.toggle('m-maximized-panel',on); button.innerHTML=on ? RESTORE : MAXIMIZE;
      button.setAttribute('aria-pressed',String(on)); button.setAttribute('aria-label',label); button.title=label;
    }
    $('glimpse').classList.toggle('m-maximized-panel',kind === 'glimpse');
    try { $('programs-frame').contentWindow?.opcSidebar?.compactHeader?.(kind==='programs'); } catch (_) { /* lazy frame load synchronizes it */ }
    if (kind !== 'draft') $('composer').scrollTop=0;
    updatePhoneViewport();
    // Maximizing never opens the keyboard by itself; tap into the text to type.
    if (kind && kind !== 'draft') $('draft').blur();
    thumbStrip?.sync();  // the keyboard shell steps aside for a maximized panel and comes back, at home, after it
    fitDraft();
    requestAnimationFrame(()=>{
      if (state.follow) { const n=$('conversation'); n.scrollTop=n.scrollHeight; }
      if (previous && !state.maximized) window.scrollTo(0,state.normalScroll || 0);
    });
  }
  // View's image lightbox asks for the whole screen while it is open (its frame calls parent.opcViewImmersive): the top bar
  // and the tab row go away, and come back when it closes. Only while View is the tab on screen.
  function phoneViewImmersive(on) {
    if (on) { if (state.view === 'glimpse' && state.maximized !== 'glimpse') setMaximized('glimpse'); }
    else if (state.maximized === 'glimpse') setMaximized(null);
    return state.maximized === 'glimpse';
  }
  // @beacon[
  //   id=opc-pane@phoneViewMaximized,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=View maximized by its own button (its frame calls parent.opcViewMaximized): body data-view-max, so while View is the tab the top bar and tabs go (m.css) and View takes their room, with the text box and its buttons kept under it, Dan's dictation box while reading. Not a panel maximize (setMaximized): the page keeps its ordinary layout and keyboard shell. The lightbox's whole screen (opcViewImmersive) may take over meanwhile; View asks again when it closes and whenever the View tab is shown.,
  // ]
  function phoneViewMaximized(on) {
    if (on) document.body.dataset.viewMax = 'true'; else delete document.body.dataset.viewMax;
    return document.body.dataset.viewMax === 'true';
  }
  // @beacon[
  //   id=opc-pane@phoneStarredList,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone's ★ view, its own tab beside Chat and Programs with the one composer under it: the shared list (item-stars.js openList) mounted in #m-starred on the first show and left mounted, #m-stars its large reader's full-screen overlay, its maximize in the list's head; the browser keeps its mounted scrollers without capture or replay; shown again it catches up (listShown). This conversation is the conversation in Chat (conversationKey: a viewed session while one is open, else the selected Manager), named under it as Chat's title names it; This program a viewed session's program; Show in conversation is phoneShowItem's read-only reveal, which goes to Chat. The tab is hidden while the pane server has no item stars.,
  // ]
  function starredList() {
    const stars=globalThis.opcItemStars; if (!stars?.available) return false;
    // The conversation Chat shows, by the name its title shows (display only).
    const name=()=>{ const t=state.target; return state.viewing ? state.viewing.title : t ? t.title || t.sessionLabel || mid(t) : null; };
    if (!stars.listOpen()) return stars.openList({host:$('starred'),overlay:$('stars'),corner:$('starred-max'),
      here:()=>({session:conversationKey(),program:state.viewing?.program || null,title:name()}),show:(key,entry)=>phoneShowItem(key,entry)});
    stars.listShown(true);
    return true;
  }
  // @beacon[
  //   id=opc-pane@phoneStarred,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the phone's ★ view and aims the shared list at the requested scope: This conversation from the phone menu or All from the Programs menu. The notes pill goes to Rounds instead.,
  // ]
  function phoneStarred(scope=null,kind='starred') {
    setMoreMenu(false);
    if (!globalThis.opcItemStars?.available) return false;
    if (state.view !== 'starred') showPhoneView('starred');
    return opcItemStars.aimList({scope,kind});
  }
  // Programs' own 📇 sheet, not View: lend the frame the full viewport and restore only our own maximize.
  let cardsMaximized=false;
  function phoneProgramCards(on) {
    if(on) {
      if(state.view!=='programs')return false;
      if(!document.body.classList.contains('m-program-cards'))cardsMaximized=!state.maximized;
      if(!state.maximized)setMaximized('programs');
      document.body.classList.add('m-program-cards');
    } else {
      document.body.classList.remove('m-program-cards');
      if(cardsMaximized && state.maximized==='programs')setMaximized(null);
      cardsMaximized=false;
    }
    return document.body.classList.contains('m-program-cards');
  }
  // @beacon[
  //   id=opc-pane@phonePaste,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The ⋯ → Paste tap reads the clipboard (Safari's own Paste bubble is the only prompt) and selects exactly the pasted passage for Refine: at a cursor it pastes there; a selection (the passage just pasted or refined) is never replaced, the new passage follows it as its own paragraph; no keyboard is opened. The text box's by default; a session-start box's ⋯ passes its own box and status line (box, say).,
  // ]
  async function phonePaste({box=$('draft'), say=(value,error)=>notice(value,error)}={}) {
    const main=box === $('draft');
    let pending;
    try { pending=navigator.clipboard.readText(); } // Must start inside the tap's user activation, before any await.
    catch (e) { return say('Clipboard paste unavailable: '+e.message+' · use the iPhone’s Paste menu instead; text kept.',true); }
    const original=box.value, start=box.selectionStart, end=box.selectionEnd;
    try {
      const pasted=(await pending).replace(/\r\n?/g,'\n');
      if (!pasted) return say('Clipboard is empty.');
      // If Dan edited while Safari's Paste bubble was up, paste at his current range.
      const value=box.value, same=value === original, a=same ? start : box.selectionStart, at=same ? end : box.selectionEnd;
      const before=value.slice(0,at), appending=a !== at || at === value.length;
      const gap=!appending || !before.trim() || before.endsWith('\n\n') ? '' : before.endsWith('\n') ? '\n' : '\n\n';
      box.setRangeText(gap+pasted,at,at,'end'); box.setSelectionRange(at+gap.length,at+gap.length+pasted.length);
      if (main) { changedDraft(); markBreakButton(); }
      if (at === value.length) box.scrollTop=box.scrollHeight;
      say('Pasted and selected · Refine cleans just this passage.');
    } catch (e) { say('Clipboard paste unavailable: '+e.message+' · use the iPhone’s Paste menu instead; text kept.',true); }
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
    // Keep Safari's live-keyboard range on action taps, but activeElement can remain the draft AFTER hide-keyboard.
    // At measured full height leave the control's native focus default alone; preventing it can revive that old draft
    // focus on iOS. This owner never calls draft.focus(), and wireTapOnLift still owns action-row lift activation.
    // The maximized text box's rounds pill and the rounds sheet too: opened mid-dictation, any tap in it (a round, Close,
    // the backdrop) keeps the text box as it was. Refine…'s choices as well: the range they refine is the box's. So do
    // ⋯ → ★ Starred and the notes badge (until the ★ view lowers it), a ☆ in the conversation (a message head, a tool bar) and the ★ view's and its large reader's
    // buttons; a tap into the list's filter or note field still takes the keyboard there. The older-Manager banner's one tap too.
    const keepKeyboard=event=>{
      const viewport=window.visualViewport;
      if (event.target.closest?.('input, textarea, select')) return;
      if (document.activeElement === box && (!viewport || viewport.height < window.innerHeight)) event.preventDefault();
    };
    for (const action of ['paste','refine-menu','refine','refine-break','ras-refine','ras-break','structure-pass','structure-send','draft-max','more','interrupt','refine-view','teams','strip-log','rounds-pill','rounds','stars-open','stars','starred','notes','older-move'])
      $(action).addEventListener('pointerdown',keepKeyboard);
    $('messages').addEventListener('pointerdown',event=>{ if (event.target.closest?.('.m-star, .m-read, .m-reply')) keepKeyboard(event); });
    // Draft controls keep the keyboard up, on the same box.
    $('composer').addEventListener('pointerdown',event=>{ if (event.target.closest?.('.dr-row, .dr-menu, .dr-actions')) keepKeyboard(event); });
    // After --- follows the selection through the events the box and the document already fire; no polling.
    for (const kind of ['input','select','focus','blur']) box.addEventListener(kind,markBreakButton);
    document.addEventListener('selectionchange',markBreakButton);
    markBreakButton();
  }
  // Keep the status text live and untouched, including the damaged span inserted after the first read.
  function wireChatStatusDisclosure() {
    const toggle=$('lines-toggle'), row=toggle?.parentElement, line=$('lines-text');
    if (!row || !line) return;
    const expanded=()=>toggle.getAttribute('aria-expanded') === 'true';
    // Measure against the whole row, not against the narrower text box after the arrow appears.
    const refresh=()=>{ toggle.hidden=!expanded() && line.scrollWidth <= row.clientWidth; };
    row.addEventListener('click',()=>{
      if (toggle.hidden) return;
      toggle.setAttribute('aria-expanded',String(!expanded()));
      refresh();
    });
    new MutationObserver(refresh).observe(line,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:['data-busy']});
    new ResizeObserver(refresh).observe(row);
    refresh();
  }
  // @beacon[
  //   id=opc-pane@phoneStart,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Restore phone drafts journals and controls and mount the failure-local diagnostic Copy. Loaded own histories recover through the existing originals holder before retirement. A newer same-draft mirror is compared with the loaded snapshot before any stopped-mark repair can change its writer. An index failure leaves the strip usable and reports inline; existing target binding selection gestures and view owners stay unchanged.,
  // ]
  async function phoneStart() {
    const problemCopy=globalThis.opcStatusToast?.copyControl(phoneFailureDiagnostics,document);
    if (problemCopy && $('composer-problem')) {
      problemCopy.element.querySelector('button').textContent='Copy diagnostics';
      $('composer-problem').querySelector('.m-problem-copy')?.append(document.createTextNode(' '),problemCopy.element);
    }
    $('draft').addEventListener('compositionstart',()=>{ state.draftComposing=true; });
    $('draft').addEventListener('compositionend',()=>{ state.draftComposing=false; });
    try {
      state.selected=read(KEYS.target);
      state.selectionEpoch=Math.max(0,parseInt(read(KEYS.selectionEpoch) || '0',10) || 0);
      state.selectionMarker=read(KEYS.selectionMarker);
      const saved=JSON.parse(read(KEYS.draft) || 'null');
      state.bootMirror=saved;
      if (saved && typeof saved.text === 'string') {
        $('draft').value=saved.text;
        state.draftRevision=Number.isSafeInteger(saved.draftRevision) ? saved.draftRevision : 0;
        state.bootDraft={text:saved.text,owner:saved.target ?? saved.executionId ?? null,
          ownerToken:saved.selectionToken ?? selectionToken(saved.target ?? saved.executionId ?? null),
          draftRevision:state.draftRevision,selectionRevision:state.selectionRevision,selectionEpoch:state.selectionEpoch};
      }
      legacyOriginal=newestOriginal(read(KEYS.original) || ''); $('original').value=legacyOriginal;
    } catch (e) { notice('Phone draft recovery unavailable: '+e.message,true); }
    // The drafts: the old single draft becomes the first (yellow) one; the box shows the active draft as it was left.
    if (!$('drafts')) drafts=null;  // a page without the chip row (an older m.html) keeps one draft
    if (drafts) {
      try {
        const d=drafts.load($('draft').value); shownDraft=d.id;
        const mirror=state.bootMirror;
        if (mirror?.draftId === d.id && typeof mirror.text === 'string' && mirror.text !== d.text &&
            mirror.writer === d.loadedWriter && Number.isFinite(mirror.updatedAt) &&
            (mirror.updatedAt > d.loadedAt || mirror.updatedAt === d.loadedAt && mirror.draftRev > d.loadedRev)) {
          try { drafts.setText(d.id,mirror.text); }
          catch (error) { composerProblem('Recovered draft is visible but not saved: '+error.message,d.id,'storage'); }
        }
        if ($('draft').value !== d.text) $('draft').value=d.text;
        opcDrafts.mount($('drafts'),drafts,{pick:switchDraft,add:()=>switchDraft(null),act:(kind,id)=>void draftAction(kind,id),
          menuAfter:$('chips-row') || $('drafts'),activeActions:true});
        drafts.onChange(what=>{ if (what === 'sync' && drafts.activeId() !== shownDraft) showActiveDraft(); else paintDraftBox(); });
        drafts.onChange(renderOlder);
        window.addEventListener('storage',event=>drafts?.sync(event));
        syncRefine();
      } catch (e) { drafts=null; $('drafts').hidden=true; notice('Drafts unavailable ('+e.message+'); the box keeps one draft as before.',true); }
    } else if ($('drafts')) $('drafts').hidden=true;
    restoreJournals(); retryUnclearedSends(); restoreControls(); restoreOpenCodeLaunch(); restoreNativeLaunch(); showSetup(); fitDraft(); setMaximized(null);
    compactDraft.addEventListener('change',fitDraft);
    if (new URLSearchParams(location.search).get('thumbdebug') === '1') startStripLog();
    wirePasteSelection();
    $('paste').addEventListener('click',()=>{const pasting=phonePaste(); setMoreMenu(false); return pasting;}); // the clipboard read starts first
    for (const key of Object.keys(EXTRAS)) $(key+'-toggle').addEventListener('click',()=>setExtra($(EXTRAS[key]).hidden ? key : null));
    $('original-copy').addEventListener('click',()=>void copyOriginal());
    for (const view of PHONE_VIEWS) $('view-'+view).addEventListener('click',()=>showPhoneView(view));
    $('usage-refresh').addEventListener('click',()=>void phoneReadUsage(true));
    for (const kind of ['draft','chat','programs','starred']) $(kind+'-max').addEventListener('click',()=>setMaximized(state.maximized === kind ? null : kind));
    wireChatStatusDisclosure();
    // The maximized text box's thumb margin: a tap hides the keyboard (iOS does not blur on its own); a drag scrolls the panel.
    $('draft-margin').addEventListener('click',()=>$('draft').blur());
    // The box's reserved column: ⌨ (keyboard down) puts the caret at the end of the active draft and raises the keyboard
    // (wireThumbStrip resume); ⌄ (keyboard up outside Chat, the dock) hides it, as the strip's tap does in Chat.
    // ⌨'s press is cancelled so the tap never takes focus from the draft (on iOS a press on a button blurs the focused
    // field); the focus happens synchronously in the tap's own trusted events: its pointerup as the finger lifts (iOS may
    // send no click after it; a pointer listener, not a touch one, which would change how the page takes touches) and its
    // click (a mouse, the keyboard, VoiceOver, or a touch whose click does come).
    $('kbd').addEventListener('pointerdown',event=>event.preventDefault());
    $('kbd').addEventListener('pointerup',event=>{ if (event.pointerType !== 'mouse') thumbStrip?.resume(event); });
    $('kbd').addEventListener('click',event=>thumbStrip?.resume(event));
    $('kbd-hide').addEventListener('click',()=>$('draft').blur());
    // 🎙, the big square beside the pills (dictation.js): this page's own microphone, no keyboard needed. Since Leg 8 it
    // starts, pauses (⏸: the chunk so far goes) and resumes (▶). Beside the box one button by the state: ⌨; ⏎ while
    // recording (sends a chunk that lands, in order, at the end of the draft the recording began on and goes on to Refine:
    // deliverDictated); 📤 while paused (a tap is Finish and send: sendDictated; a press and hold opens its finish menu:
    // Finish and send · Finish, nothing sent · Cancel). No press takes the focus, as ⌨'s doesn't.
    // 🧱 The background structure pass on the main box (phoneStructure): idle passes after landed chunks, the final pass at
    // every 🎙 finish (Finish and send and Send wait for it in #m-structure, with Send now), ↶ for the last pass; while a
    // Send waits, ✕ Cancel send beside the box (sendGate, structure-pass.js opcStructure.gate).
    structure=globalThis.opcStructure && globalThis.opcRefineCore ? phoneStructure() : null;
    $('structure-undo')?.addEventListener('click',()=>{
      const id=drafts ? drafts.activeId() : null;
      if (!structure?.undo(id)) notice('🧱 ↶ no longer applies: the draft changed above what the pass edited.',true);
      structureBar('');
    });
    sendGate=structure ? opcStructure.gate({lane:structure,bar:structureBar,say:text=>notice(text,false,'status',true),
      boxId:()=>drafts ? drafts.activeId() : null,show:gateShown}) : null;
    $('send-cancel')?.addEventListener('pointerdown',event=>event.preventDefault());  // the draft keeps its focus
    $('send-cancel')?.addEventListener('click',()=>void sendGate?.cancel());
    if (globalThis.opcDictation && $('mic')) dictation=opcDictation.create({button:$('mic'),notice:(text,error)=>{ if (error) composerProblem(text); notice(text,error,'status',!error); },
      deliver:deliverDictated,send:sendDictated,finished:finishDictated,captureSend:captureDictatedTarget,pending:dictationPending,draftId:()=>drafts ? drafts.activeId() : null,awake:holdScreenAwake,
      targetId:()=>state.selected,  // passive diagnostic identity only; dictation never chooses or validates a target
      targetLifecycle:()=>state.target?.lifecycle ?? null,
      began:id=>drafts?.hold(id),ended:id=>drafts?.unhold(id),
      // Frozen for 🎙 (a start, or a live recording following the box): a pill whose finish will still send, or whose
      // Send waits at the gate. A plain finish still draining (a Finish, a cancelled send, a part left by ＋) is not.
      busyDraft:id=>!!dictation?.sendingOn?.(id) || !!sendGate?.waitingOn(id),
      ownBox:node=>node === $('draft'),menu:{root:$('mic-menu'),finish:$('mic-finish'),send:$('mic-finish-send'),cancel:$('mic-cancel')},
      pauseButton:$('mic-pause'),keyboardButton:$('kbd')});
    else if ($('mic')) $('mic').hidden=true;
    // The target chip (renderTarget): Chat, or, in Chat while another session is viewed, the selected Manager's own conversation.
    $('target').addEventListener('click',()=>{ if (state.view !== 'chat') showPhoneView('chat'); else if (state.viewing) void leaveViewer(); });
    thumbStrip=wireThumbStrip();  // the combined view's equivalent: the keyboard shell and its strip while the text box has focus
    wireTapOnLift();  // Refine…, ⋯ and Send act on a touch's lift, before the shell can come or go under the finger
    // ⋯ → Strip diagnostics, or /m?thumbdebug=1 recording from the start.
    $('strip-log').addEventListener('click',()=>void phoneStripDiagnostics());
    window.visualViewport?.addEventListener('resize',updatePhoneViewport); window.visualViewport?.addEventListener('scroll',updatePhoneViewport);
    window.addEventListener('resize',updatePhoneViewport); updatePhoneViewport();
    // Refine… (setRefineMenu) opens its six choices; while a Refine runs on this draft it reads Cancel and the tap cancels it,
    // as each Refine button's did. A choice closes the menu first (capture), then runs: Refine and After --- as their
    // buttons did; the then Send ones held as Send is (Send's hold), one lease across the Refine or the pass and the Send.
    const refineNow=paneActivity('refine',()=>phoneRefine());
    $('refine-menu').addEventListener('click',()=>state.refineAbort ? void refineNow() : setRefineMenu($('refine-choices').hidden));
    $('refine-choices').addEventListener('click',()=>setRefineMenu(false),true);
    $('refine').addEventListener('click',refineNow);
    $('refine-break').addEventListener('click',paneActivity('refine',()=>phoneRefine('break'))); $('send').addEventListener('click',paneActivity('send',sendWithStructure));
    const rasChain=paneActivity('send',phoneRefineAndSend);
    for (const [id,mode] of [['ras-refine','refine'],['ras-break','break']])
      $(id).addEventListener('click',()=>{ if (!$(id).disabled) return rasChain(mode); });
    $('structure-pass').addEventListener('click',()=>void structurePassNow());
    $('structure-send').addEventListener('click',()=>{ if (!$('structure-send').disabled) return sendDictated(drafts ? drafts.activeId() : null); });
    $('more').addEventListener('click',()=>setMoreMenu($('more-menu').hidden));
    // ⋯ → ★ Starred, shown once the pane server has item stars; a star carries this conversation's display hints. The ★ tab
    // stands in the row from the start and leaves if there are none; tapped before the store answers, it fills then.
    $('stars-open').addEventListener('click',()=>phoneStarred('conversation'));
    void (globalThis.opcItemStars?.ready || Promise.resolve(false)).then(ok=>{ $('stars-open').hidden=!ok; $('view-starred').hidden=!ok; if (ok && state.view === 'starred') starredList(); });
    // The Edit Note window (note-editor.js; the Programs frame opens it here): the whole visible screen above the keyboard;
    // its RA&S holds the screen awake while it refines and saves, as the text box's RA&S does.
    globalThis.opcNoteEditor?.configure({sheet:true,setup:'Chat → Refine setup (under the text box)',awake:holdScreenAwake,
      notify:(text,error)=>notice(text,error)});  // a background RA&S outcome: Status messages (red ⋯ on error), never a floating toast
    globalThis.opcItemStars?.setNotifier?.((text,error)=>notice(text,error));  // a star/note failure: same line, no toast
    globalThis.opcMarksNote=(text,error)=>notice(text,error);  // marks write failures and the unavailable condition
    // The reply view (reply.js): the same whole-screen layout; its message is one ordinary draft sent by the ordinary Send, a stopped
    // Send leaving it on a chip. Its ↩ chips sit at the end of the draft row, and a reply changing repaints the heads' ↩.
    globalThis.opcReply?.configure({sheet:true,setup:'Chat → Refine setup (under the text box)',prefix:NS+'replies:',host:{
      target:()=>{ const t=state.target; if (!t) return null; const id=mid(t); return {session:OC_SID.test(id || '') ? 'opencode:'+id : 'claude:'+id,name:t.title || 'the Manager'}; },
      // The selected Manager as a chain's origin: its Send then goes there whatever is selected later.
      origin:()=>state.target ? {...state.target} : null,
      managerPair(session) {
        const row=state.managers[0], here=state.managers.find(t=>selectionToken(mid(t)) === session) ||
          (selectionToken(mid(state.target)) === session ? state.target : null);
        const choice=t=>({session:selectionToken(mid(t)),names:managerNames(t),row:t});
        return here && row ? {here:choice(here),current:choice(row)} : null;
      },
      async managerOrigin(row) {
        if (backendOf(row) !== 'opencode') return {...row,scope:'main'};
        const data=await ocApi.validate(mid(row));
        return {...row,...data.target};
      },
      send(text, {automatic=false, origin=null, originals=null, replyCurrent=null} = {}) {
        if (!drafts) throw new Error('drafts are unavailable on this page');
        const alt=originals && originals.length ? {text:originals.join('\n\n'),kind:'original'} : null;
        const d=drafts.stage(text, alt);
        // Said once as its chip appears: it is its own draft, sent by id, so the box, ＋ and dictation cannot touch it (drafts.stage).
        notice('↩ Reply sending by itself from its '+drafts.nameOf(d.id)+' chip · your box is untouched: keep dictating, ＋ is safe.');
        return {id:d.id,store:drafts,outcome:paneActivity('send',phoneSend)(true,d.id,automatic,origin,replyCurrent)};
      }}});
    if (drafts) globalThis.opcReply?.shelf($('drafts'));
    globalThis.opcReply?.subscribe(()=>{ for (const row of shown()?.rows?.values() || []) paintReply(row); });
    globalThis.opcItemStars?.setContext(()=>{
      const v=state.viewing, t=state.target, index=t ? globalThis.opcManagerOrder?.index?.(...managerNames(t)) : null;
      const program=v ? v.program || undefined : knownProgram(t) || undefined;
      return v ? {title:v.title,role:recordedManager(v) ? 'Manager' : v.label || null,program} : t ? {title:t.title || mid(t),role:'Manager',managerSession:index || undefined,program} : null;
    });
    // A note line (item-stars.js noteLine) changing a row from a store change alone keeps Following at the newest message,
    // and otherwise the line being read where it is.
    globalThis.opcItemStars?.holdReading?.({scroller:()=>$('conversation'),following:()=>state.follow,
      pin:()=>{ const n=$('conversation'); n.scrollTop=n.scrollHeight; }});
    $('interrupt').addEventListener('click',paneActivity('control',phoneInterrupt));
    $('older-move').addEventListener('click',paneActivity('send',phoneMoveToCurrent));
    $('status-history').addEventListener('click',()=>setMoreMenu(false)); // status-toast.js opens the log without changing the draft
    $('recheck').addEventListener('click',()=>{setMoreMenu(false); void phoneRecheck();});
    $('refine-view').addEventListener('click',()=>void phoneRefineView());
    $('teams').addEventListener('click',()=>setMoreMenu(false));  // teams-break.js opens its popover
    $('rv-close').addEventListener('click',closeRefineView);
    // The model/thinking sheet: a fresh touch outside it (not the hold's own lift) or Close dismisses it.
    $('tune-close').addEventListener('click',closeTune);
    $('tune-backdrop').addEventListener('pointerdown',event=>{event.preventDefault(); closeTune();});
    $('tune-apply').addEventListener('click',paneActivity('control',phoneApplyTune));
    for (const [group,key] of [['tune-efforts','effort'],['tune-models','model']])
      $(group).addEventListener('click',event=>pickTune(key,event.target.closest?.('button')?.dataset.value));
    $('tune-oc-model').addEventListener('change',()=>pickOcModel($('tune-oc-model').value));
    $('tune-oc-variants').addEventListener('click',event=>pickOcVariant(event.target.closest?.('button')?.dataset.value));
    // ⋯ in the chat row (setChatMenu): its launch items close it as they open (or close) their forms.
    $('chat-more').addEventListener('click',()=>setChatMenu($('chat-menu').hidden));
    $('new').addEventListener('click',()=>{ setChatMenu(false); return $('new-form').hidden ? void phoneOpenNewManager() : setNewForm(false); });
    $('new-close').addEventListener('click',()=>setNewForm(false));
    $('new-sub').addEventListener('click',()=>{ setChatMenu(false); return $('sub-form').hidden ? void phoneOpenNewSub() : setSubForm(false); });
    $('sub-close').addEventListener('click',()=>setSubForm(false));
    $('sub-form').addEventListener('submit',event=>{event.preventDefault(); void paneActivity('launch',phoneLaunchNewSub)();});
    $('first-save').addEventListener('click',()=>void saveFirstMessages(false));
    $('first-restore').addEventListener('click',()=>void saveFirstMessages(true));
    $('new-form').addEventListener('submit',event=>{event.preventDefault(); void paneActivity('launch',phoneLaunchNewBox)();});
    wireAdded();  // ↳'s reason and ＋'s paragraphs: their boxes' Refine, After ---, ⋯ and RA&S
    $('new-runtime').addEventListener('change',()=>{showRuntimePanels();});
    $('new-agent').addEventListener('change',()=>newChoice());
    $('new-oc-model').addEventListener('change',()=>fillOcLaunchVariants());
    $('new-oc-variant').addEventListener('change',()=>{globalThis.opcModelPicker?.get($('new-oc-model'))?.hold();newChoice();});
    for (const id of ['new-model','new-effort']) for (const kind of ['input','change'])
      $(id).addEventListener(kind,()=>{$(id).dataset.chosen='1'; newChoice();});
    // The menu closes on any tap outside it; Escape closes the menu, then the View, then New Manager.
    document.addEventListener('pointerdown',event=>{if (!$('more-menu').hidden && !event.target.closest?.('#m-more-menu, #m-more')) setMoreMenu(false);},true);
    document.addEventListener('pointerdown',event=>{if (!$('refine-choices').hidden && !event.target.closest?.('#m-refine-choices, #m-refine-menu')) setRefineMenu(false);},true);
    document.addEventListener('pointerdown',event=>{if (!$('chat-menu').hidden && !event.target.closest?.('#m-chat-menu, #m-chat-more')) setChatMenu(false);},true);
    document.addEventListener('keydown',event=>{
      if (event.key !== 'Escape') return;
      const addedMenu=Object.keys(ADDED).find(which=>$(which+'-more-menu')?.hidden === false || $(which+'-ras-menu')?.hidden === false);
      if (addedMenu) setAddedMenu(addedMenu); else if (roundsOpen()) setRounds(false); else if (!$('more-menu').hidden) setMoreMenu(false); else if (!$('refine-choices').hidden) setRefineMenu(false); else if (!$('chat-menu').hidden) setChatMenu(false); else if (!$('tune').hidden) closeTune(); else if (!$('refine-sheet').hidden) closeRefineView(); else if (!$('new-form').hidden) setNewForm(false);
      else if (!$('sub-form').hidden) setSubForm(false);
    });
    $('provider').addEventListener('change',()=>{saveSetting('refine_provider',$('provider').value);showSetup();});
    $('key').addEventListener('change',()=>saveSetting('refine_'+provider()+'_api_key',$('key').value.trim()));
    $('model').addEventListener('change',()=>saveSetting('refine_'+provider()+'_model',$('model').value.trim()));
    opcRefineCore.watchThinkingWarning(paintThinking);
    $('thinking').addEventListener('change',()=>{saveSetting(opcRefineResolver.KEYS.think,$('thinking').value);opcRefineCore.thinkingChanged();});
    $('no-context').addEventListener('change',()=>{saveSetting(KEYS.noContext,$('no-context').checked ? 'true' : 'false');for (const job of jobs.values()) job.controller.abort();});
    // Scrolling near either end of what is loaded reads the next batch that way (phonePage), on Dan's own scrolling only;
    // the batch above is placed once the conversation is still (scrollMoved: any scroll, a moving finger, the wheel).
    const conversation=$('conversation'), intent=()=>{ state.scrollIntent=performance.now(); }, moved=()=>{ state.scrollMoved=performance.now(); };
    for (const kind of ['touchstart','touchend','wheel','pointerdown']) conversation.addEventListener(kind,intent,{passive:true});
    conversation.addEventListener('wheel',moved,{passive:true});
    conversation.addEventListener('keydown',event=>{ if (['ArrowUp','ArrowDown','PageUp','PageDown','Home','End',' '].includes(event.key)) intent(); });
    conversation.addEventListener('touchmove',()=>{ intent(); moved(); edgePage(); },{passive:true});
    // A scroll event at exactly the place the thumb strip left the conversation is the strip's own, already judged at
    // once (stripScroll); the first scroll anywhere else judges following again.
    conversation.addEventListener('scroll',()=>{
      moved();
      if (state.stripConvAt === null || conversation.scrollTop !== state.stripConvAt) { state.stripConvAt=null; followCheck(); }
      edgePage();
    },{passive:true});
    globalThis.opcSeenLatest?.wireMessageDoubleTap?.(conversation,'.m-row','.m-prose',phoneJumpToProse,
      row=>row.matches('.m-final,.m-mid,.m-tools') ? row : null);
    // Outdoor glare mode (glare.js) grows the text: a conversation following its newest message keeps following it.
    window.addEventListener('opc-glare',()=>{if (state.follow) { const n=$('conversation'); n.scrollTop=n.scrollHeight; }});
    document.addEventListener('selectionchange',()=>eachTool(call=>{if (call.deferred) paintTool(call);}));
    // The Rounds pill always opens the rounds sheet (setRounds); its own ↓ Latest is the jump to the newest; Close, the
    // backdrop (the sheet opened on a click, so no earlier tap's click can land on it) and Escape only close.
    for (const id of ['latest','rounds-pill']) $(id).addEventListener('click',()=>setRounds(true));
    $('notes').addEventListener('click',()=>setRounds(true,true));
    // A note saved, changed or deleted anywhere (the ★ store's own reads and writes) recounts the notes badge.
    globalThis.opcItemStars?.subscribe?.(()=>{ if (shown()) offerLatest(shown()); });
    for (const id of ['rounds-close','rounds-backdrop']) $(id).addEventListener('click',()=>setRounds(false));
    $('rounds-latest').addEventListener('click',()=>{ setRounds(false); phoneLatest(); });
    // Mark all read keeps the sheet open (Dan, 2026-11-21): its Undo is the inline control beside this button for ten
    // seconds — no floating toast over the view buttons. Close, the backdrop or Escape still close it.
    $('rounds-seen').addEventListener('click',()=>{ const chat=shown(), reads=roundReads(chat), s=state.rounds;
      if (chat) void globalThis.opcSeenLatest?.markAllRead?.(document,s,reads,seen(),$('rounds-seen')); });
    // Read/unread changes (here, on the other device, a rollback) repaint the pill, the open sheet and the dots.
    globalThis.opcMarks?.kind?.('round-reads').subscribe(()=>{ if (shown()) offerLatest(shown()); });
    $('rounds-starred')?.addEventListener('click',starredRounds);
    $('rounds-desk')?.addEventListener('click',()=>starredRounds('desk'));
    $('rounds-noted')?.addEventListener('click',()=>starredRounds('noted'));
    // The head's red "N unread": a tap brings the first unread round into the list's view (seen-latest.js placeRounds).
    $('rounds-summary').addEventListener('click',()=>{ if (roundsOpen() && state.rounds?.total) { globalThis.opcSeenLatest?.placeRounds($('rounds-list'),'first'); roundsHead(); } });
    // A finger on the open sheet, or its list still moving (a drag, a fling, the wheel): growRounds waits.
    $('rounds').addEventListener('touchstart',()=>{ state.roundsTouch=true; },{passive:true});
    // Dan's own hand on the sheet (a finger, a press, the wheel, a key) ends the opening's aim: an outline arriving later
    // never moves the list from where he took it (aimRounds; a ★ tap places it afresh and aims again).
    for (const kind of ['pointerdown','touchstart','wheel','keydown']) $('rounds').addEventListener(kind,()=>{ state.roundsAim=false; },{passive:true,capture:true});
    for (const kind of ['touchend','touchcancel']) $('rounds').addEventListener(kind,event=>{ state.roundsTouch=event.touches.length > 0; state.roundsMoved=performance.now(); },{passive:true});
    $('rounds-list').addEventListener('scroll',()=>{ state.roundsMoved=performance.now(); if (roundsOpen()) roundsHead(); },{passive:true});
    $('first').addEventListener('click',()=>void phoneFirst());
    thinkingButton(); $('thinking-mode').addEventListener('click',toggleThinkingMode);
    thinkingHeightButton(); $('thinking-height').addEventListener('click',toggleThinkingHeight);
    // Only the Programs view (the same-origin sidebar frame) opens a session here.
    window.addEventListener('message',event=>{
      if (event.source !== $('programs-frame').contentWindow || event.origin !== window.origin) return;
      phoneOpenSession(event.data);
    });
    document.addEventListener('visibilitychange',()=>{phoneRunningPane?.tick();if (!document.hidden) { state.nextList=0; poll(); }});
    // The clock: the visible tool rows' elapsed times tick once a second in place, then the ordinary
    // poll (its own cadence is unchanged).
    setInterval(()=>{if (!document.hidden) { refreshToolRunning(); void phoneOpenCodeActivity(); poll(); renderOlder(); }},1000);
    await poll();
  }
  return {start:phoneStart,loadManagers:phoneLoadManagers,selectManager,bindManager,readChat:phoneReadChat,observeState,
    paste:phonePaste,refine:paneActivity('refine',()=>phoneRefine()),refineBreak:paneActivity('refine',()=>phoneRefine('break')),send:paneActivity('send',()=>phoneSend()),refineSend:paneActivity('send',phoneRefineAndSend),interrupt:paneActivity('control',phoneInterrupt),recheck:phoneRecheck,refineView:phoneRefineView,closeRefineView,poll,pollReceipts,releaseSend,showView:showPhoneView,
    readContexts:phoneReadContexts,readUsage:phoneReadUsage,quotaShade,openNewManager:phoneOpenNewManager,launchManager:paneActivity('launch',phoneLaunchManager),openNewSub:phoneOpenNewSub,launchNewSub:paneActivity('launch',phoneLaunchNewSub),first:phoneFirst,latest:phoneLatest,
    openSession:phoneOpenSession,openInView:phoneOpenInView,programPosition:phoneProgramPosition,revealSession:phoneRevealSession,turnAt,showTurn:phoneShowTurn,rounds:setRounds,
    openCodeActivity:phoneOpenCodeActivity,leaveViewer,openTune:phoneOpenTune,closeTune,applyTune:paneActivity('control',phoneApplyTune),readTune,pollControls,maximize:setMaximized,viewImmersive:phoneViewImmersive,viewMaximized:phoneViewMaximized,programCards:phoneProgramCards,state,
    starred:phoneStarred,showItem:phoneShowItem,conversationKey,pillUnread,drafts:()=>drafts,switchDraft,deliverDictated,
    // Pure rules for the targeted Node checks: backend identity, the draft-clear evidence rule and control evidence.
    rules:{backendOf,mid,ocTarget,ocDraftClearable,ocSendNote,ocControlNote,ocControlSettled,ocPendingControl,ocTuneChange,noContext,createdMs,managerOrder,managerNames,viewerSession,recordedManager,managerChat,roundItem,phoneDiagnosticReport,phoneJournalReport,READERS}};
})(document.currentScript?.conversationDependencies);
document.currentScript?.conversationDependencies?.observe?.(phoneManager);
// handle-links.js: a handle tapped here (Chat) opens in the View tab, its conversation turn the root; the Programs frame
// passes its own origin.
globalThis.opcOpenInView=(handle,origin)=>phoneManager.openInView(handle,origin?.from ? origin :
  {from:'outside',where:'Chat',...(phoneManager.turnAt(origin?.node) ? {turn:phoneManager.turnAt(origin.node)} : {})});
// View's root widget (its frame): where a socket sits, and show a session in Programs.
globalThis.opcProgramPosition=(handle,active)=>phoneManager.programPosition(handle,active);
globalThis.opcRevealSession=key=>phoneManager.revealSession(key);
globalThis.opcShowTurn=turn=>phoneManager.showTurn(turn);
// View's image lightbox (its frame): the whole screen while it is open; View maximized by its own button, the same.
globalThis.opcViewImmersive=on=>phoneManager.viewImmersive(!!on);
globalThis.opcViewMaximized=on=>phoneManager.viewMaximized(!!on);
globalThis.opcProgramsMaximized=on=>phoneManager.maximize(on?'programs':null);
globalThis.opcProgramCards=on=>phoneManager.programCards(!!on);
// Programs' global ⋯ → ★ Starred (its frame): the ★ sheet here, over every view, at All.
globalThis.opcStarredList=scope=>phoneManager.starred(scope || 'all');
// Programs' Manager rows (its frame): the Chat pill's unread rounds for the conversation Chat shows.
globalThis.opcPillUnread=()=>phoneManager.pillUnread();

phoneManager.start();
