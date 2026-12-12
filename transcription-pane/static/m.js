'use strict';

// @beacon[
//   id=opc-pane@phoneManager,
//   slice_labels=opc-pane,opc-v2,opc-v2-toggle,
//   kind=ast,
//   comment=Phone /m direct-mount shell: mounts shared V2 Conversation (#m-messages) and unified Rounds+Starred (#m-rounds) with zero iframes, drives #m-managers from GET /api/v2/managers with on-demand :9911 Send/control authority (GET /api/claude/target?executionId= and GET /api/opencode/manager?id=), preserves wireThumbStrip/keepKeyboard/glare/composer/Dictation/Refine/Send/Reply/NoteEditor/ReadAloud/Tune/Programs/Running/Context/View, and degrades calmly on :9912 HTTP 503. Model controls subscribe to live descriptors and model-dependent clicks await readiness while explicit saved choices remain usable during failure.,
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
  const $ = id => document.getElementById('m-' + id);
  const runningStrip=globalThis.opcToolReading?.runningTools?.($('running-tools'),document);
  const NS = 'pane_m_v1:', KEYS = {target:NS+'target', control:NS+'control:', launch:NS+'composer-launch', noContext:NS+'no_context', selectionEpoch:NS+'selection_epoch', selectionMarker:NS+'selection_marker', ocTarget:NS+'target:opencode:', claudeNames:NS+'claude_manager_names', thinkingRound:NS+'thinking_current_round', thinkingFull:NS+'thinking_full_height'};
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
  const OC_SID = /^ses_[A-Za-z0-9]{8,64}$/;
  // The lead's shared server-journal mechanics (static/opencode-manager.js). Absent (an old fixture or an older
  // page) only disables first-class OpenCode Managers; native Claude Managers keep working exactly as before.
  const ocApi = globalThis.opcOpenCodeManager?.create({prefix:NS+'composer-operations'}) || null;
  // The text box's own Send state (status-toast.js): on while a Send to the selected Manager is on its way (renderJournals,
  // from Send's own hold), "delivered" a moment on its receipt. Absent with an older status-toast.js: no cue, as before.
  const sendCue = globalThis.opcStatusToast?.sendCue?.($('draft')) || null;

  // A Manager row's backend and the one identity this page selects it by: a host executionId (cc-/agy-) or an OpenCode ses_ id.
  // Never an OpenCode id in host execution fields; Claude and Antigravity (Neon) share the host bridge with explicit backend.
  function isHostBackend(b) { return b === 'claude' || b === 'antigravity'; }
  function backendOf(row) {
    return row?.backend === 'opencode' || OC_SID.test(row?.sessionId || '') ? 'opencode'
      : row?.backend === 'antigravity' || (typeof row?.executionId === 'string' && row.executionId.startsWith('agy-')) ? 'antigravity'
      : 'claude';
  }
  function isHost(row) { return isHostBackend(backendOf(row)); }
  function launchExecutionId(launch) { return (launch?.runtime === 'antigravity' ? 'agy-' : 'cc-') + launch.uuid; }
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
  function selectionToken(id) { return !id ? null : (OC_SID.test(id) ? 'opencode:' : String(id).startsWith('agy-') ? 'antigravity:' : 'claude:')+id; }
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
    const value=JSON.stringify(rows.filter(t=>isHost(t)).map(managerNames).slice(0,200));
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
  // A Manager's last activity in seconds, from what the list already carries: a Claude row's host activity stamp
  // or its creation; an OpenCode row's update, idle or creation time. Host lists carry no transcript turn facts.
  function lastActive(row) {
    const stamps=backendOf(row) === 'opencode' ? [row.updatedAt,row.idleAt,row.createdAt] :
      [row.liveState?.last_activity_at,row.createdAt];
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
  const REFUSED = new Set([400,403,404,405,409,413]);
  const state = {managers:[], target:null, selected:null, selectionRevision:0, selectionEpoch:0, selectionMarker:null, draftRevision:0, page:crypto.randomUUID(),
    listBusy:false, pollBusy:false, checking:false,
    stripDriving:false, stripConvAt:null, scrollIntent:-Infinity, scrollMoved:-Infinity, nextList:0, config:new Map(), view:'chat', maximized:null, refineViewMode:'context', refineViewSeq:0,
    launch:null,
    contexts:new Map(), contextNext:new Map(), contextBusy:new Set(), usage:null, usageError:null, usageBusy:false, usageNext:0, stripUsageNext:0,
    // A non-Manager session opened read-only from Programs (Read ›) or V2 Rounds All: it owns the conversation panel
    // while open; state.selected/target, the draft, Refine and Re-check stay with the selected Manager.
    viewing:null, ocActivityBusy:false, ocActivityNext:0, observeNext:0,
    // Press and hold a Manager chip: its model/thinking sheet (tune) and the latest control per execution.
    tune:null, controls:new Map(), controlBusy:new Set(), interruptSending:false,
    // First-class OpenCode Managers: their measured Context reads, the shared journal's last read error, and the
    // slower state cadence (the fast activity read carries busy).
    ocContexts:new Map(), ocContextNext:new Map(), ocContextBusy:new Set(), ocJournalError:null, ocNextState:0, ocControlNext:new Map(),
    // Direct-mounted V2 runtime state (marks client, conversation, rounds+starred sheet, 503 bootstrap retry).
    v2Unavailable:false, v2Unread:0, v2ManagersAt:0, v2LastError:null};
  let v2MarksClient=null, v2ConvCtrl=null, v2RoundsCtrl=null, v2BootTimer=null;
  // Following (state.follow) delegates to the direct-mounted V2 conversation controller.
  Object.defineProperty(state,'follow',{enumerable:true,configurable:true,
    get:()=>v2ConvCtrl ? !!v2ConvCtrl.getState().follow : true,
    set:v=>{ v2ConvCtrl?.setFollow?.(!!v); }});
  const composerProblems=new Map();
  const composer=opcComposer.get({notice:(message,error)=>notice(message,error),awake:holdScreenAwake,
    storageFailure:rememberStorageFailure});
  const mainPill=()=>composer.state().shown.main;
  Object.defineProperty(state,'sending',{get:()=>!!composer.state().sendingNow});
  function refiningPill(box='main') {
    const s=composer.state(), current=s.pills[s.shown[box]];
    const runs=p=>p && ['refine','chunk'].includes(p.work[0]?.kind) && ['running','cleaning'].includes(p.work[0]?.stage);
    return runs(current) ? current : (s.order[box] || []).map(id=>s.pills[id]).find(p=>p.phase === 'waiting' && runs(p));
  }

  function capturedManager() { return state.target ? {...state.target} : null; }
  function coreSendHolds(context) {
    const p=composer.state().pills[context.pill];
    if (!composer.state().owner || !p || p.sendId !== context.sendId || p.text !== context.text)
      throw new Error('This Send no longer owns its pill; words stay.');
  }
  const delivery=opcComposerDelivery.create({
    async claudeReady(target,context) {
      let t=target;
      if (!t || !isHost(t) || !t.executionId) throw new Error('Choose a listed Manager; words stay.');
      const current=state.target?.executionId===t.executionId && state.target?.uuid===t.uuid ? state.target
        : state.managers.find(row=>row.executionId===t.executionId && row.uuid===t.uuid);
      if (current && current.targetRef && (!t.targetRef || Number(current.generation) >= Number(t.generation || 0))) {
        t={...t,targetRef:current.targetRef,generation:current.generation,lifecycle:current.lifecycle,
          capabilities:current.capabilities,...(current.sessionRef ? {sessionRef:current.sessionRef} : {}),
          ...(current.scopeRef ? {scopeRef:current.scopeRef} : {})};
      }
      // On-demand :9911 authority bind when targetRef is missing or stale (e.g. fresh reload or :9911 restart).
      if (!registered(t)) {
        coreSendHolds(context);
        t=await ensureHostAuthority(t.executionId,{force:true});
        coreSendHolds(context);
      }
      if (!registered(t)) throw new Error('Choose a listed Manager; words stay.');
      const witness={composer:context};
      if (reconnectable(t)) t=await reconnect(t,witness,context.text);
      let data;
      try {
        data=await stateThroughGap(t,()=>coreSendHolds(context));
      } catch (e) {
        // Stale :9911 handle on read-only preflight (before any POST /api/claude/send): mint once on demand and retry.
        if (RESYNC.has(e.code)) {
          coreSendHolds(context);
          t=await ensureHostAuthority(t.executionId,{force:true});
          coreSendHolds(context);
          if (reconnectable(t)) t=await reconnect(t,witness,context.text);
          data=await stateThroughGap(t,()=>coreSendHolds(context));
        } else throw e;
      }
      if (data.source !== 'host' || data.role !== 'Manager') throw new Error('Host Manager authority missing');
      t={...t,lifecycle:data.lifecycle,capabilities:data.capabilities,liveState:data.liveState};
      if (!writable(t) && t.lifecycle === 'pending') t=await awaitReady(t,witness,context.text,'Waiting for '+t.title+' to be ready');
      if (!writable(t)) throw new Error(t.reconnectBlocked || 'Manager native input is not ready; words stay.');
      if (!composer.storageError()) notice('Sending'+(t.liveState?.settings_unverified ? ' · host settings unverified' : '')+'.',false,'status',true);
      return t;
    },
    claudeRequest:(url,body,context)=>{coreSendHolds(context);return request(url,body,{budget:body ? null : 12000,backend:backendOf(context?.to || body)});},
    claudeReceipt:phoneApplyReceipt,
    busy,
    openCodeReady:async (target,context)=>{
      coreSendHolds(context);
      const data=await ocApi.validate(target.sessionId);
      coreSendHolds(context);return data;
    },
    openCodeRequest:(path,body)=>opcOpenCodeManager.request(path,body),
    openCodeReceipt:phoneApplyOcReceipt,
    delay:ms=>delay(ms),
  });

  // @beacon[
  //   id=opc-pane@mountMainComposer,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Mount main words strip controls and derived status on the shared composer. Existing context pin provider and delivery owners are ports. Waiting status, failed-pill status and Cancel read the same box after it advances; exact acknowledgement paints the existing delivered cue and status history preserving the host settings-unverified disclosure and any active snapshot failure notice. Idle state lives on the pill while work failure and Undo use the status line. The labelled Delete stays direct and a pill's cross asks once. No old word store mirror lane or journal is loaded.,
  // ]
  function mountMainComposer() {
    const actions=element('div',undefined,'dr-actions'), del=element('button','Delete draft','dr-active-delete'),
      restore=element('button','Restore deleted draft','dr-restore');
    del.type=restore.type='button';actions.append(del,restore);($('chips-row') || $('drafts')).after(actions);
    const owner=element('div'), take=element('button','Take the pills back');take.type='button';actions.after(owner,take);
    $('structure').hidden=false;$('structure-now').hidden=true;
    const view=opcComposerView.mount({composer,box:'main',textarea:$('draft'),strip:$('drafts'),
      microphone:$('mic'),chunkButton:$('mic-pause'),keyboardButton:$('kbd'),cancelSend:$('send-cancel'),
      restoreButton:restore,undoButton:$('structure-undo'),ownerStatus:owner,takeBack:take,
      status:$('structure').querySelector('.m-structure-text'),resized:fitDraft,
      statusText:(s,p,waiting)=>{
        if (waiting?.work.some(j=>j.kind==='chunk')) return '📤 Sends once the last chunk is in and refined …';
        if (waiting) return composer.status(waiting.id);
        const kept=p?.phase==='failed' ? p : (!p?.work.length && !p?.note && p?.undo==null ? (s.order.main || []).map(id=>s.pills[id]).find(x=>x?.phase==='failed') : null);
        return kept && kept.id!==p?.id ? composer.status(kept.id)+' · Kept in the '+kept.color+' pill.' : p ? composer.status(p.id) : '';
      },
      finishMenu:{root:$('mic-menu'),finish:$('mic-finish'),send:$('mic-finish-send'),cancel:$('mic-cancel')},
      notice:(message,error)=>notice(message,error)});
    del.addEventListener('click',()=>composer.dispatch({type:'delete',pill:mainPill(),confirmed:true}));
    let acknowledged=null,painted=null;
    composer.subscribe(s=>{
      const p=s.pills[s.shown.main], waiting=(s.order.main || []).some(id=>s.pills[id]?.phase==='waiting'),
        failed=(s.order.main || []).some(id=>s.pills[id]?.phase==='failed');
      if (painted!==p?.id) $('draft').classList.remove('m-refined');
      painted=p?.id;
      $('original').value=p?.undo || '';
      // Idle is already visible on its pill. Keep the work/failure/Undo line, not
      // an extra blank toolbar between the conversation and the words.
      $('structure').hidden=!waiting && !failed && !p?.work.length && p?.undo==null && !p?.note;
      $('structure-undo').hidden=p?.undo == null;
      del.disabled=!s.owner || ['waiting','sending'].includes(p?.phase);
      const latest=s.recent.find(row=>row.box==='main');
      if (latest && latest.sendId !== acknowledged) {
        acknowledged=latest.sendId;sendCue?.delivered();
        if (!composer.storageError()) notice('Delivered'+($('status').textContent.includes('settings unverified') ? ' · host settings unverified' : '')+'.');
      }
      renderComposerSend();syncRefine();
    });
    return view;
  }
  // @beacon[
  //   id=opc-pane@phoneComposerPorts,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
   //   comment=Bind shared composer jobs to the existing phone settings context pin provider and structure engines. Each job keeps its captured context and signal; completion records provider counters and the thinking reminder without hiding a snapshot failure. A successful zero-edit structure response keeps the existing nothing-to-change feedback only while its captured words and job still match. No words work list recorder or Send slot lives here.,
  // ]
  function phoneComposerPorts() {
    const ports=opcPhoneComposer.create({
      resolve:phoneResolved,target:capturedManager,noContext,
      refineTarget:context=>context.to?.launch ? context.to.manager : context.to || capturedManager(),
      key:p=>{const key=setting('refine_'+p+'_api_key','').trim();if (!key) throw new Error('Enter or import your Refine key. Reading and Send need no key.');return key;},
      context:(target,settings,context)=>refineContext(target,state.selectionRevision,context.signal,settings.budget*1024),
      validatePin:(target,history,context)=>revalidatePhonePin(target,hostContextPin(history),context.signal),
      parts:shapedParts,boundaries:history=>history ? historyBoundaries(history) : [],
      refineRequest,structureRequest,
      completed:(result,settings)=>{
        recordLastRefine(cacheLine(result.cache),result);
        const substitution=opcRefineResolver.substitutionNote(settings);
        if (!composer.storageError()) {
          if (substitution) notice(substitution);
          remindThinking(settings.thinking);
        }
      },
    });
    return {...ports,async structure(context) {
      const ops=await ports.structure(context), p=composer.state().pills[context.pill];
      if (p?.text===context.text && p.work[0]?.id===context.job.id && !composer.storageError()) {
        const {edits,skipped}=opcStructure.plan(context.text,ops);
        if (!edits.length) notice('🧱 Structure pass: nothing to change'+(skipped.length ? ' ('+skipped.length+' skipped)' : '')+'.');
      }
      return ops;
    }};
  }
  // @beacon[
  //   id=opc-pane@registerPhoneComposers,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Bind the real phone context provider delivery and launch adapters once independently of DOM mounts. Main and opening Sends share retained-id transport; reason and New Manager use captured launch choices and acknowledge only a held opening. Views never own an adapter queue or another word store.,
  // ]
  function registerPhoneComposers() {
    const ports=phoneComposerPorts();
    composer.register('main',{...ports,capture:capturedManager,
      refine:paneActivity('refine',ports.refine),structure:paneActivity('refine',ports.structure),
      send:paneActivity('send',delivery.send)});
    for (const which of Object.keys(ADDED)) composer.register(which,{...ports,capture:()=>captureLaunch(which),
      refine:paneActivity('refine',ports.refine),structure:paneActivity('refine',ports.structure),
      send:paneActivity('launch',async context=>{
        const opening=which==='sub' ? firstOpening(context.to.opening,context.text,true) :
          await newOpening(context.to.name,context.text,context.to.defaultOpening);
        return phoneLaunchManager({...context.to,sendId:context.sendId,opening});
      })});
  }
  function waitCorePill(id) {
    return new Promise(resolve=>{
      let done=false,stop=null;
      const inspect=s=>{
        const p=s.pills[id];
        if (!s.owner) {
          done=true;stop?.();resolve({reason:'The pills are open in another tab; that tab keeps the words.',retainedId:p?.sendId,uncertain:!!p?.sendId});return;
        }
        if (p && !['failed','writing'].includes(p.phase)) return;
        if (p?.work.some(j=>j.kind==='send')) return;
        done=true;stop?.();resolve(!p ? {acknowledged:true} : {reason:p.note || 'Send cancelled',retainedId:p.sendId,uncertain:p.phase==='failed' && !!p.sendId});
      };
      stop=composer.subscribe(inspect);if (done) stop();
    });
  }
  function coreStructure(send=false) {
    return composer.dispatch({type:'structure',pill:mainPill(),send,...(send ? {to:capturedManager()} : {})});
  }

  // quiet: a routine Refine/Send progress note (data-toast="quiet"). No note pops up, quiet or not: status-toast.js keeps
  // each in the hidden status node and ⋯ → Status messages, an error marking ⋯ red; the box shows a Send (sendCue).
  function notice(text, error=false, id='status', quiet=false) {
    const node=$(id);
    const reminder=id==='status' ? node.querySelector('.m-think-warn') : null;
    // An unchanged polling note must not replace its text node and discard a native selection.
    if (node.textContent !== text && node.textContent !== text+(reminder ? ' '+reminder.textContent : '')) {
      node.textContent = text+(reminder ? ' ' : '');
      if (reminder) node.append(reminder);
    }
    node.dataset.error = String(error);
    if (quiet && !error) node.dataset.toast='quiet'; else delete node.dataset.toast;
  }
  function read(key) { return localStorage.getItem(key); }
  function write(key, value) {
    try {
      if(globalThis.opcBrowserStorage) return opcBrowserStorage.write(localStorage,key,value);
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
  //   comment=Save main words through the one composer only. A healthy exact match needs no type event or snapshot write on Manager selection. A failed snapshot is retried even for unchanged words so a recovered store can retain an acknowledged clear before reload. Changed words still reach the core; no mirror old key persistence gate or selection owner is added.,
  // ]
  function saveDraft(text=$('draft').value) {
    const id=mainPill();
    if (composer.state().pills[id]?.text === text && !composer.storageError()) return;
    return composer.type(id,text);
  }
  // @beacon[
  //   id=opc-pane@phoneComposerProblem,
  //   slice_labels=opc-pane,
  //   kind=ast,
   //   comment=Paint the existing inline Copy diagnostics panel from the active snapshot failure or an actual core pill problem. The page-wide save failure stays visible across pill changes and clears on recovery. No old draft record hold confirmation or second failure store; Copy uses the bounded trace without words or credentials.,
  // ]
  function composerProblem(message,id=mainPill(),kind='operation') {
    if (message) composerProblems.set(id,{message:String(message),kind,failure:state.lastStorageFailure || null});
    else if (!kind || composerProblems.get(id)?.kind === kind) composerProblems.delete(id);
    const node=$('composer-problem'); if (!node) return;
    const failure=composer.storageError();
    const problem=failure ? {message:'Composer words remain on this page, but could not be saved for reload: '+failure,
      kind:'storage',failure:state.lastStorageFailure} : composerProblems.get(mainPill()) || composerProblems.get(null);
    const words=node.querySelector('.m-problem-text') || node;
    words.textContent=problem?.message || ''; node.hidden=!problem;
  }
  function rememberStorageFailure(failure) {
    state.lastStorageFailure={...failure,at:new Date().toISOString()};
    state.storageFailures=[...(state.storageFailures || []).slice(-7),state.lastStorageFailure];
  }
  // @beacon[
  //   id=opc-pane@phoneFailureDiagnostics,
  //   slice_labels=opc-pane,
  //   kind=ast,
   //   comment=Copies the shared composer's bounded event trace with size-only browser storage measurements and recent writer failures. No words credentials or stored values enter the report; no journal or second recorder is consulted.,
  // ]
  function phoneFailureDiagnostics() {
    const problem=composerProblems.get(mainPill()) || composerProblems.get(null);
    const trace=JSON.stringify(composer.diagnostics(),null,2);
    const storage=globalThis.opcBrowserStorage?.measure(localStorage) || {complete:false};
    return trace+'\n\nStorage diagnostics (UTF-16 key and value byte estimate; no stored values):\n'+
      JSON.stringify({problemKind:problem?.kind || null,lastFailedWrite:problem?.failure || state.lastStorageFailure || null,
        recentFailedWrites:state.storageFailures || [],storage},null,2);
  }
  // @beacon[
  //   id=opc-pane@phoneChangedDraft,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone input event writes only the shown core pill then preserves the existing keyboard geometry. Snapshot failure remains nonblocking; no old mirror version or re-send question is maintained.,
  // ]
  function changedDraft() {
    state.draftRevision++;
    saveDraft();
    fitDraft(); renderOlder();
  }
  async function structureRequest(id, text, signal, binding=null) {
    await globalThis.opcModelDescriptors?.ready?.();
    const resolved=phoneResolved(), p=resolved.provider, apiKey=setting('refine_'+p+'_api_key','').trim(),
      t=binding ? binding.target : state.target;
    if (!resolved.model) throw new Error('Structure pass unavailable: no model and no catalog (/api/app/metadata) · Retry the catalog in Refine setup');
    if (!apiKey) throw new Error('no Refine key on this phone');
    const omit=noContext() || !t || (!isHost(t) && !ocReady(t));
    const ctx=omit ? null : await refineContext(t,state.selectionRevision,signal,resolved.budget*1024).catch(()=>null);
    const request=opcStructure.request({ parts:shapedParts(resolved), history:ctx ? ctx.text : '', historyBoundaries:ctx ? historyBoundaries(ctx) : [], draft:text });
    return opcRefineCore.callWithRetry({provider:p,model:resolved.model,apiKey,thinking:resolved.thinking,outputTokens:resolved.outputTokens,
      system:request.system,user:request.user,anthropicUser:request.anthropicUser,routerCache:true,
      cacheKey:'structure:'+(!ctx ? 'no-context' : backendOf(t) === 'opencode' ? 'opencode:'+t.sessionId : 'claude:'+(t.executionId||t.uuid)),signal});
  }
  // Text reads are always by core pill id, never by a mirror or the currently painted textarea.
  function draftText(id) { return composer.state().pills[id || mainPill()]?.text ?? null; }
  // The Refine controls show the active draft's own Refine: Refine… (the row's one Refine button, Leg 11) reads Cancel
  // while any Refine runs on that draft; inside its menu, Refine or After --- reads Cancel where that one runs.
  const REFINE_LABELS={refine:'Refine','refine-break':'After ---'};
  function paintComposerWarning(level=opcRefineResolver.thinkingFor(resolverStorage).thinking) {
    for (const id of Object.keys(REFINE_LABELS)) opcRefineCore.thinkingWarning($(id)?.dataset.busy === 'true' ? '' : level,$(id));
    opcRefineCore.thinkingWarning(refiningPill() ? '' : level,$('refine-menu'));
    opcRefineCore.thinkingWarning(level,$('ras-refine'),$('ras-break'),$('structure-pass'),$('structure-send'));
  }
  function syncRefine() {
    const p=refiningPill(), job=p?.work[0];
    for (const [id,label] of Object.entries(REFINE_LABELS)) {
      const active=!!job && (id==='refine-break') === !!job.afterBreak;
      const button=$(id);button.textContent=active ? 'Cancel' : label;button.dataset.busy=String(active);
    }
    const menu=$('refine-menu');menu.textContent=job ? 'Cancel' : 'Refine…';menu.dataset.busy=String(!!job);
    paintComposerWarning();markBreakButton();renderOlder();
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
    const box=$('draft'), scroll=v2ConvCtrl?.viewport || $('conversation'), follow=state.follow;
    if (state.maximized === 'draft') { box.style.height=''; return; }
    if (compactDraft.matches) box.style.height=''; // the CSS media query owns the fixed compact height
    else { box.style.height='auto'; box.style.height=(box.scrollHeight+2)+'px'; }
    if (follow && scroll) scroll.scrollTop=scroll.scrollHeight;
    thumbStrip?.fit();  // keep the keyboard shell at home, including an iPad's growing box
  }
  function registered(t) {
    if (!t || t.source !== 'host' || t.role !== 'Manager' || !UUID.test(t.uuid)) return false;
    const prefix = backendOf(t) === 'antigravity' ? 'agy-' : 'cc-';
    return t.executionId === prefix+t.uuid && Number.isSafeInteger(t.generation) && t.generation > 0 && typeof t.targetRef === 'string' && !!t.targetRef;
  }
  function writable(t) { return registered(t) && t.capabilities?.nativeInput === true && (backendOf(t) === 'antigravity' || t.capabilities?.controls === true); }
  function hasControls(t) { return writable(t) && t.capabilities?.controls === true; }
  function reconnectable(t) { return registered(t) && t.gone !== true && ['sleeping','ended'].includes(t.lifecycle) && t.capabilities?.reconnect === true; }
  function identity(t) { return {schemaVersion:1,backend:backendOf(t),targetRef:t.targetRef,executionId:t.executionId,generation:t.generation}; }
  function query(t, extra={}) {
    const {schemaVersion,backend,...fields} = identity(t);
    return new URLSearchParams({...fields,...extra}).toString();
  }
  function classifyTransport(httpStatus, body) {
    const http=Number.isInteger(httpStatus) ? httpStatus : 0;
    const okObj=!!body && typeof body === 'object' && !Array.isArray(body);
    if (body != null && !okObj) return {outcome:'unavailable',httpStatus:http,serverStatus:null,error:'invalid protocol data'};
    const serverStatus=okObj && typeof body.status === 'string' ? body.status : null;
    const error=okObj && typeof (body.error || body.message) === 'string' ? (body.error || body.message) : null;
    let outcome='unavailable';
    if (serverStatus === 'missing' || http === 404) outcome='missing';
    else if (RESYNC.has(serverStatus)) outcome='changedBinding';
    else if (http >= 200 && http < 300) outcome='ok';
    return {outcome,httpStatus:http,serverStatus,error};
  }
  function classifyGap(error) {
    if (!error || typeof error !== 'object') return {wait:false,outcome:'unavailable'};
    const http=Number.isInteger(error.httpStatus) ? error.httpStatus : error.status;
    const aborted=error.name === 'AbortError';
    return {wait:http === 502 || aborted === true,outcome:typeof error.outcome === 'string' ? error.outcome : (http === 502 || aborted ? 'unavailable' : null)};
  }
  function envelope(data, t=null, backend=null) {
    const expected = backend ?? (t ? backendOf(t) : 'claude');
    if (!data || typeof data !== 'object' || Array.isArray(data) || data.schemaVersion !== 1 || typeof data.backend !== 'string')
      throw Object.assign(new Error('Manager response identity/schema mismatch; draft retained'), {outcome:'unavailable'});
    if (typeof data.status === 'string' && RESYNC.has(data.status))
      throw Object.assign(new Error(data.error || data.status), {outcome:'changedBinding',code:data.status});
    if ((expected && data.backend !== expected) ||
        (t && (data.targetRef !== t.targetRef || data.executionId !== t.executionId || data.generation !== t.generation || data.uuid !== t.uuid)))
      throw Object.assign(new Error('Manager response identity/schema mismatch; draft retained'), {outcome:'changedBinding'});
    return data;
  }
  async function request(url, body, {signal, budget=12000, backend, onTransport}={}) {
    const expectedBackend = backend ?? (body && (body.backend === 'claude' || body.backend === 'antigravity') ? body.backend : 'claude');
    let timedOut=false;
    // This observes HTTP, never cancels host work or permits a repeated Send.
    const controller = new AbortController(), cancel = () => controller.abort();
    signal?.addEventListener('abort',cancel,{once:true});
    if (signal?.aborted) cancel();
    // budget null sets no browser timer: an unjournaled required POST the server waits out a host restart for.
    const timer = budget === null ? null : setTimeout(()=>{timedOut=true;cancel();},budget);
    try {
      const transport = reader ? fetch : globalThis.fetch.bind(globalThis), options = {method:body === undefined ? 'GET' : 'POST',cache:'no-store',signal:controller.signal,
        ...(body === undefined ? {} : {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})};
      // All local preparation is done. Invocation (even if it throws synchronously) is
      // possibly posted, not evidence the host received it. Callee entry alone is not this witness.
      onTransport?.();
      const response = await transport(url,options);
      const data = JSON.parse(await response.text());
      const classified = classifyTransport(response.status, data && typeof data === 'object' ? data : null);
      if (!response.ok || classified.outcome === 'changedBinding' || classified.outcome === 'missing') {
        const e = new Error(data.message || data.error || 'HTTP '+response.status);
        e.status=classified.httpStatus; e.code=classified.serverStatus; e.httpStatus=classified.httpStatus; e.serverStatus=classified.serverStatus; e.outcome=classified.outcome;
        throw e;
      }
      envelope(data,null,expectedBackend);
      return data;
    } catch(e) {
      if(timedOut)throw Object.assign(new Error('the App did not answer in '+budget/1000+' s'),{name:'AbortError'});
      throw e;
    } finally { clearTimeout(timer); signal?.removeEventListener('abort',cancel); }
  }
  const HISTORY_KEY=/^(?:claude:cc-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:\/agent-[A-Za-z0-9_-]{1,256})?|antigravity:agy-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|opencode:ses_[A-Za-z0-9]{8,64})$/;
  function guard(witness) { return coreSendHolds(witness.composer); }
  const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));
  // @beacon[
  //   id=opc-pane@phoneStateThroughGap,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The read-only preflight of a required Send or control: waits only while classifyGap says the host cannot answer (HTTP 502 or AbortError), with no elapsed cutoff, and check throws the moment the text or Manager moves. The wait stays here; no POST ever comes through here.,
  // ]
  async function stateThroughGap(t, check) {
    for (;;) {
      check();
      try { return envelope(await request('/api/claude/state?'+query(t),undefined,{backend:backendOf(t)}),t); }
      catch (e) { if (!classifyGap(e).wait) throw e; }
      notice('Waiting for the Claude host · nothing sent yet.');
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
  function takesSend(t) {
    if (!t) return false;
    if (backendOf(t) === 'opencode') return !!mid(t);
    if (writable(t) || reconnectable(t) || (registered(t) && t.lifecycle === 'pending')) return true;
    // Unselected /api/v2/managers rows mint their :9911 targetRef on demand; Room lifecycle + resumable govern eligibility.
    return !!t.executionId && t.gone !== true &&
      (['live','pending','sleeping'].includes(t.lifecycle) || t.closedResumable === true || t.resumable === true ||
        t.canReceiveNow?.ok === true || t.canReceiveNow?.resume === true);
  }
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
    const s=composer.state(), draft=s.pills[s.shown.main]?.text || '';
    const busy=!!s.sendingNow || (s.order.main || []).some(id=>s.pills[id].work.length > 0);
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
    const id=mainPill();
    state.managerMove=verdict; renderOlder();
    try {
      const selecting=selectManager(mid(row));  // bound before its first await, so this Send has the current Manager
      if (choice.kind !== 'go') await phoneSend(id);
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
  //   comment=Display-only weekly quota shading for the actual generation login or typed openai provider (row.model.providerID or row.providerID), matching the account-wide weekly window by typed kind/scope. Native annual evidence expires on its own clock and must match the viewed label and revision. No per-chip read or change to measured context.,
  // ]
  function quotaShade(row) {
    const provider=row?.model && typeof row.model === 'object' ? row.model.providerID : row?.providerID;
    const family=backendOf(row) === 'opencode' ? (provider === 'openai' ? 'chatgpt' : null) : 'claude';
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
    const weekly=level(windows.find(w=>w?.kind === 'weekly_all' || w?.kind === 'seven_day' || (w?.kind === 'weekly' && w?.scope !== 'model')));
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
    const statusWord=open ? 'live' : row.gone === true ? 'gone' : row.closedResumable === true ? 'closed · resumable' : 'closed';
    const words=statusWord+(percent === null ? (context ? ' · '+tokenCount(context.tokens)+' context' : '') :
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
    $('state').textContent='Read-only · '+v.label+': '+v.title+(v.backend === 'history' ? ' · 📦 archived' : v.gone === true ? ' · gone' : v.closedResumable === true ? ' · closed · resumable' : working === true ? ' · Working' : working === false ? ' · idle' : ' · activity unknown');
    renderHalt(haltLine(v,v.label === 'Manager'));
  }
  // A session halted for a usage-limit lockout: the one line quota-halt.js words from its live state (this generation's
  // quota_halt), else ''. A Manager's says Send reconnects it; any other role's, its Conductor.
  function haltLine(row,manager) {
    const words=globalThis.opcQuotaHalt; if (!words) return '';
    const live=row?.liveState || (row?.display?.quota_halt ? {quota_halt:row.display.quota_halt} : null);
    const halt=words.active(live,Number.isSafeInteger(row?.generation) ? row.generation : null);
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
    if (state.viewing) { renderViewerState(); $('recheck').disabled=state.checking || !hasControls(state.target); renderComposerSend(); return; }
    const t=state.target, opencode=backendOf(t) === 'opencode', agy=backendOf(t) === 'antigravity';
    $('title').textContent=t?.title || (state.selected ? 'Manager unavailable' : 'Choose a Manager');
    const live=data?.liveState || t?.liveState;
    const working=opencode ? openCodeLive().busy === true : !!t && t.lifecycle !== 'sleeping' && busy(live);
    $('state').dataset.busy=String(working);
    const isGone=t?.gone === true || data?.gone === true;
    const isClosedResumable=!isGone && (t?.closedResumable === true || data?.closedResumable === true);
    $('state').textContent=!t ? (state.selected ? '' : 'Tap a Manager to read it') : opencode ?
      'OpenCode Manager · '+(working ? 'Working' : openCodeLive().busy === false ? 'idle' : 'activity unknown')+
        (t.model ? ' · '+ocName(t.model) : '') :
      (agy ? 'Neon · ' : '')+
      (isGone ? 'gone · cannot be resumed' : isClosedResumable ? 'closed · resumable · Send reconnects this Manager' :
        t.lifecycle === 'sleeping' ? 'Sleeping · Send reconnects this Manager' : working ? 'Working' :
        t.lifecycle === 'live' ? (live ? (agy ? 'Live · idle (idle Send only)' : 'Live · idle') : 'Live') : t.lifecycle === 'pending' ? 'Getting ready · Send waits for it' : t.lifecycle || 'Observing')+
      (live?.settings_unverified && !live?.settings_mismatch ? ' · settings unverified (Send still goes through)' : '')+
      (live?.settings_mismatch ? ' · '+(live.settings_gate?.disclosure || live.settings_disclosure || 'settings differ; Re-check settings reads the applied values') : '');
    renderHalt(opencode ? '' : t ? haltLine({...t,liveState:live},true) : '');
    const chip=t && $('managers').querySelector('[data-execution-id="'+mid(t)+'"]');
    const listed=chip && state.managers.find(row=>mid(row) === mid(t)); if (listed) markManager(chip,listed);
    $('recheck').disabled=state.checking || !hasControls(t);
    renderComposerSend();
  }
  // ---- V2 direct-mount canonical identity, /api/v2/managers mapping, and on-demand :9911 authority ----
  function v2CanonicalId(rowOrId) {
    if (!rowOrId) return null;
    if (typeof rowOrId === 'string') {
      const s=rowOrId.trim();
      if (!s) return null;
      if (globalThis.opcV2Marks?.extractId) return globalThis.opcV2Marks.extractId(s);
      if (OC_SID.test(s) || /^(?:cc|agy)-[0-9a-f-]{36}$/i.test(s)) return s.startsWith('ses_') ? s : s.toLowerCase();
      const bare=UUID.exec(s); return bare ? 'cc-'+bare[0].toLowerCase() : null;
    }
    if (rowOrId.backend === 'history' && typeof rowOrId.key === 'string') return v2CanonicalId(rowOrId.key);
    if (backendOf(rowOrId) === 'opencode') return mid(rowOrId) || rowOrId.sessionRef || null;
    if (typeof rowOrId.executionId === 'string' && rowOrId.executionId) return rowOrId.executionId.toLowerCase();
    const uid=rowOrId.agentId ? rowOrId.parentUuid : rowOrId.uuid;
    if (UUID.test(uid || '')) return (backendOf(rowOrId) === 'antigravity' ? 'agy-' : 'cc-')+uid.toLowerCase();
    return v2CanonicalId(rowOrId.sessionRef || rowOrId.id || null);
  }
  function v2SubjectToItemKey(subject) {
    if (typeof subject !== 'string' || !subject.startsWith('turn:')) return null;
    const rest=subject.slice('turn:'.length);
    if (rest.startsWith('ses_')) return 'opencode:'+rest;
    if (rest.startsWith('agy-')) return 'antigravity:'+rest;
    if (rest.startsWith('cc-')) return 'claude:'+rest;
    return null;
  }
  function activeV2SessionId() {
    if (state.viewing) return v2CanonicalId(state.viewing);
    if (state.target) return v2CanonicalId(state.target);
    return v2CanonicalId(state.selected);
  }
  function syncV2ActiveSession() {
    const sid=activeV2SessionId();
    v2ConvCtrl?.setSession?.(sid);
    v2RoundsCtrl?.setSession?.(sid);
    updatePhoneRoundsPill();
  }
  function v2ManagerRow(raw, prev=null) {
    if (!raw || typeof raw !== 'object') return null;
    const id=typeof raw.id === 'string' ? raw.id.trim() : ''; if (!id) return null;
    const runtime=raw.runtime === 'opencode' || OC_SID.test(id) ? 'opencode'
      : raw.runtime === 'antigravity' || id.startsWith('agy-') ? 'antigravity' : 'claude';
    const display=raw.display && typeof raw.display === 'object' ? raw.display : {};
    const canReceive=raw.can_receive_now && typeof raw.can_receive_now === 'object' ? raw.can_receive_now : null;
    const title=String(raw.display_name || raw.title || raw.tenure_title || raw.manager_session || id);
    const sessionLabel=raw.manager_session || raw.tenure_title || raw.title || null;
    const createdAt=Number.isFinite(raw.started_at) ? raw.started_at : (Number.isFinite(raw.recency) ? raw.recency : 0);
    const updatedAt=Number.isFinite(raw.recency) ? raw.recency : createdAt;
    if (runtime === 'opencode') {
      const ctxRaw=raw.context && typeof raw.context === 'object' ? raw.context : null;
      const used=ctxRaw && Number.isSafeInteger(ctxRaw.usedTokens ?? ctxRaw.occupancy_tokens) ? (ctxRaw.usedTokens ?? ctxRaw.occupancy_tokens) : null;
      const win=ctxRaw && Number.isSafeInteger(ctxRaw.window ?? ctxRaw.window_tokens) ? (ctxRaw.window ?? ctxRaw.window_tokens) : null;
      const context=used !== null ? {usedTokens:used,window:win,measuredAt:ctxRaw.measuredAt ?? ctxRaw.measured_at ?? null,basis:ctxRaw.basis || ctxRaw.source || 'Room context'} : (prev?.context || null);
      if (context) state.ocContexts.set(id,{context,title,model:prev?.model || null,readAt:Date.now()});
      const rawModel=display.actual_model;
      const model=prev?.model || (rawModel && typeof rawModel === 'object' ? rawModel : typeof rawModel === 'string' && rawModel ? {id:rawModel} : null);
      return {...(prev || {}),id,sessionId:id,backend:'opencode',kind:'manager',manager:true,role:'Manager',title,
        managerSession:raw.manager_session || null,createdAt,updatedAt,
        busy:typeof raw.turn_live === 'boolean' ? raw.turn_live : (prev?.busy ?? null),
        canReceiveNow:canReceive,resumable:raw.resumable === true,display,
        ...(model ? {model} : {}),...(context ? {context} : {}),
        witness:prev?.witness || null,
        capabilities:prev?.capabilities || {send:true,control:true,context:true}};
    }
    const rawUuid=id.replace(/^(?:cc-|agy-)/i,'').toLowerCase();
    const uuid=UUID.test(rawUuid) ? rawUuid : (prev?.uuid || null);
    const generation=Number.isSafeInteger(raw.generation) ? raw.generation : (prev?.generation ?? null);
    // Preserve :9911 minted handles only when Room did not advance past prev.generation.
    const keepAuth=!!prev && prev.executionId === id && typeof prev.targetRef === 'string' && !!prev.targetRef &&
      (generation === null || !Number.isSafeInteger(prev.generation) || Number(prev.generation) >= Number(generation));
    const gone=raw.state === 'closed' && raw.resumable !== true && canReceive?.resume !== true;
    const closedResumable=!gone && raw.state === 'closed' && (raw.resumable === true || canReceive?.resume === true);
    const lifecycle=raw.state === 'starting' ? 'pending' : raw.state === 'open' ? 'live' : closedResumable ? 'sleeping' : 'ended';
    const quotaHalt=display.quota_halt && typeof display.quota_halt === 'object' ? display.quota_halt : null;
    const prevLive=keepAuth && prev.liveState && typeof prev.liveState === 'object' ? prev.liveState : null;
    const prevFresh=prevLive && Number.isFinite(prev.liveStateAt) && (Date.now()-prev.liveStateAt) < 5000;
    const liveState=prevLive ? {
      ...prevLive,
      ...(quotaHalt ? {quota_halt:quotaHalt} : {}),
      ...(updatedAt ? {last_activity_at:Math.max(Number(prevLive.last_activity_at) || 0,updatedAt)} : {}),
      ...(!prevFresh && typeof raw.turn_live === 'boolean' ? (runtime === 'antigravity'
        ? {own_turn:raw.turn_live ? 'running' : 'idle',active_response:raw.turn_live}
        : {native_session_state:raw.turn_live ? 'running' : 'idle',...(raw.turn_live ? {} : {pending_message_uuids:[]})}) : {}),
    } : {
      backend:runtime,
      ...(updatedAt ? {last_activity_at:updatedAt} : {}),
      ...(quotaHalt ? {quota_halt:quotaHalt} : {}),
      ...(display.actual_model ? {actual_model:display.actual_model} : {}),
      ...(display.actual_effort ? {actual_effort:display.actual_effort} : {}),
      ...(raw.turn_live ? (runtime === 'antigravity' ? {own_turn:'running'} : {native_session_state:'running'}) : {}),
    };
    const ctxRaw=raw.context && typeof raw.context === 'object' ? raw.context : null;
    let lastContext=prev?.lastContext || null;
    if (ctxRaw && Number.isSafeInteger(ctxRaw.occupancy_tokens) && ctxRaw.occupancy_tokens >= 0) {
      const win=Number.isSafeInteger(ctxRaw.window_tokens) && ctxRaw.window_tokens > 0 ? ctxRaw.window_tokens : null;
      lastContext={tokens:ctxRaw.occupancy_tokens,window:win,measuredAt:ctxRaw.measured_at ?? null};
      state.contexts.set(id,{last:{state:ctxRaw.state || 'measured',occupancy_tokens:ctxRaw.occupancy_tokens,window_tokens:win,
        measured_at:ctxRaw.measured_at ?? null,model:ctxRaw.model || display.actual_model || null},
        newest:{state:ctxRaw.state || 'measured',occupancy_tokens:ctxRaw.occupancy_tokens,window_tokens:win,measured_at:ctxRaw.measured_at ?? null}});
    }
    const account=raw.account && typeof raw.account === 'object' ? raw.account : (prev?.account || null);
    return {
      ...(keepAuth ? {targetRef:prev.targetRef,sessionRef:prev.sessionRef,scopeRef:prev.scopeRef,scopes:prev.scopes,
        capabilities:prev.capabilities,liveStateAt:prev.liveStateAt,reconnectBlocked:prev.reconnectBlocked ?? null} : {}),
      source:'host',backend:runtime,role:'Manager',executionId:id,uuid,
      generation:keepAuth && Number(prev.generation) > Number(generation || 0) ? prev.generation : generation,
      title,sessionLabel,managerSession:raw.manager_session || null,
      lifecycle:keepAuth && raw.state === 'open' && prev.lifecycle ? prev.lifecycle : lifecycle,
      state:raw.phase || raw.state || lifecycle,phase:raw.phase || raw.state || null,
      turnLive:raw.turn_live === true,resumable:raw.resumable === true,closedResumable,gone,
      canReceiveNow:canReceive,display,account,lastContext,liveState,createdAt,updatedAt,
    };
  }
  const authorityInFlight=new Map();
  // @beacon[
  //   id=opc-pane@phoneEnsureHostAuthority,
  //   slice_labels=opc-pane,opc-v2-toggle,
  //   kind=ast,
  //   comment=Mints fresh :9911 control-lane Send/Refine/Tune/Interrupt authority (targetRef, sessionRef, scopeRef, generation, capabilities, lifecycle, liveState) for one Claude or Antigravity/Neon Manager strictly on demand via GET /api/claude/target?executionId=<id>, zero list polling.,
  // ]
  async function ensureHostAuthority(executionId, {force=false}={}) {
    if (typeof executionId !== 'string' || !executionId || OC_SID.test(executionId)) return null;
    if (!force && authorityInFlight.has(executionId)) return authorityInFlight.get(executionId);
    const existing=state.managers.find(r=>r.executionId === executionId) || (state.target?.executionId === executionId ? state.target : null);
    if (!force && registered(existing)) return existing;
    const expectedBackend=executionId.startsWith('agy-') ? 'antigravity' : 'claude';
    const work=(async ()=>{
      const data=await request('/api/claude/target?'+new URLSearchParams({executionId}),undefined,{backend:expectedBackend});
      const info=data.targetInfo || data;
      const scopeRef=data.scopeRef || info.scopeRef || null;
      const merged={
        ...(existing || {}),
        source:'host',
        backend:data.backend || info.backend || expectedBackend,
        role:info.role || data.role || 'Manager',
        executionId:data.executionId || executionId,
        uuid:info.uuid || existing?.uuid || executionId.replace(/^(?:cc-|agy-)/i,'').toLowerCase(),
        generation:data.generation,
        targetRef:data.targetRef,
        sessionRef:data.sessionRef || info.sessionRef || null,
        scopeRef,
        scopes:scopeRef ? [{scopeRef,label:'main'}] : (existing?.scopes || []),
        scope:'main',
        title:existing?.title || info.title || executionId,
        lifecycle:info.lifecycle || existing?.lifecycle || 'live',
        state:info.state || existing?.state || 'live',
        capabilities:info.capabilities || existing?.capabilities || null,
        liveState:info.liveState || data.liveState || existing?.liveState || null,
        liveStateAt:Date.now(),
        reconnectBlocked:info.reconnectBlocked ?? null,
        archived:info.archived === true,
        gone:info.archived === true && info.capabilities?.reconnect !== true && !existing?.resumable,
        closedResumable:info.archived === true && info.capabilities?.reconnect === true,
      };
      const idx=state.managers.findIndex(r=>r.executionId === executionId);
      if (idx >= 0) state.managers[idx]={...state.managers[idx],...merged};
      if (state.selected === executionId) {
        state.target=state.target?.executionId === executionId ? {...state.target,...merged} : merged;
        renderList(); renderState(merged);
      }
      return merged;
    })();
    authorityInFlight.set(executionId,work);
    try { return await work; }
    finally { if (authorityInFlight.get(executionId) === work) authorityInFlight.delete(executionId); }
  }
  // @beacon[
  //   id=opc-pane@phoneBindManager,
  //   slice_labels=opc-pane,opc-v2-toggle,
  //   kind=ast,
  //   comment=Binds the selected host Manager (Claude or Antigravity/Neon) onto state.target while preserving already-minted :9911 handles at the same generation, and switches the direct-mounted V2 Conversation and Rounds controllers to its canonical session id.,
  // ]
  function bindManager(row, force=false) {
    const old=state.target, rowBackend=backendOf(row);
    const keepOldAuth=!force && !!old && backendOf(old) === rowBackend && old.executionId === row.executionId &&
      typeof old.targetRef === 'string' && !!old.targetRef && !row.targetRef &&
      (!Number.isSafeInteger(row.generation) || Number(old.generation) >= Number(row.generation));
    state.target={...(keepOldAuth ? {targetRef:old.targetRef,sessionRef:old.sessionRef,scopeRef:old.scopeRef,scopes:old.scopes,
      capabilities:old.capabilities,liveState:old.liveState,liveStateAt:old.liveStateAt,reconnectBlocked:old.reconnectBlocked} : {}),
      ...row,backend:rowBackend,scope:'main'};
    if (!state.viewing) syncV2ActiveSession();
    renderState();
  }
  // An OpenCode Manager binds by its ses_ id; validated witness arrives on demand via GET /api/opencode/manager?id=.
  function bindOpenCode(row, force=false, deliberate=false) {
    const old=state.target, sessionId=mid(row); if (!sessionId) return;
    const changed=!old || backendOf(old) !== 'opencode' || old.sessionId !== sessionId;
    if (changed) state.ocNextState=0;
    const saved=savedOpenCodeTarget(sessionId);
    state.target={...row,backend:'opencode',sessionId,scope:'main',witness:deliberate ? null : row.witness || saved?.witness || null,
      capabilities:{send:true,control:true,context:true,...(row.capabilities || {})}};
    if (!state.viewing) syncV2ActiveSession();
    renderState();
  }
  function mainScope(row) { return (row?.scopes?.find(s=>s.label === 'main') || row?.scopes?.[0])?.scopeRef || row?.scopeRef || null; }
  // @beacon[
  //   id=opc-pane@phoneSelectManager,
  //   slice_labels=opc-pane,opc-v2-toggle,
  //   kind=ast,
  //   comment=Selects a Manager chip synchronously: leaves any read-only viewer, persists selection and draft, switches direct-mounted V2 Conversation and Rounds to that session, and binds :9911 Send/control authority strictly on demand via GET /api/claude/target?executionId= or GET /api/opencode/manager?id=.,
  // ]
  async function selectManager(executionId) {
    const row=state.managers.find(t=>mid(t) === executionId); if (!row) return;
    if (state.viewing && executionId === state.selected) return leaveViewer();
    if (state.launch && state.launch.runtime !== 'opencode' && executionId !== launchExecutionId(state.launch)) {
      if (state.launch.opening) openingNotSent(launchExecutionId(state.launch),state.launch.opening,'you chose another Manager first');
      delete state.launch.opening;
      forgetNativeLaunch(state.launch); state.launch=null; renderNewManager();
    }
    state.viewing=null;
    state.selected=executionId;
    state.selectionRevision=(state.selectionRevision || 0)+1;
    state.selectionEpoch=(state.selectionEpoch || 0)+1;
    state.selectionMarker=crypto.randomUUID();
    try { write(KEYS.target,executionId); write(KEYS.selectionEpoch,String(state.selectionEpoch)); write(KEYS.selectionMarker,state.selectionMarker); saveDraft(); }
    catch (e) { notice('Selection/draft only on this page: '+e.message,true); }
    if (backendOf(row) === 'opencode') {
      state.ocNextState=0;
      bindOpenCode(row,true,true);
    } else {
      bindManager(row,true);
    }
    renderList();
    $('managers').querySelector('[aria-pressed="true"]')?.scrollIntoView?.({block:'nearest',inline:'nearest'});
    const revision=state.selectionRevision;
    if (backendOf(row) === 'opencode') {
      void observeOpenCodeState(state.target,revision);
    } else {
      void ensureHostAuthority(executionId,{force:true}).then(bound=>{
        if (bound && state.selectionRevision === revision && state.selected === executionId) void observeState();
      }).catch(e=>{
        if (state.selectionRevision === revision && !state.viewing) notice('Manager authority unavailable: '+e.message+' · retrying on Send',true,'state');
      });
    }
  }
  // @beacon[
  //   id=opc-pane@phoneLoadManagers,
  //   slice_labels=opc-pane,opc-v2,opc-v2-toggle,
  //   kind=ast,
  //   comment=Loads #m-managers exclusively from GET /api/v2/managers (zero /api/claude/sessions or /api/opencode/programs polling), preserving :9911 authority fields at the same generation, minting on-demand :9911 authority for the selected Manager when absent, and retaining already-loaded chips and saved localStorage selection during a :9912 HTTP 503 restart so composer, Send, Refine, Reply, Tune, Programs, and View remain 100% operational.,
  // ]
  async function phoneLoadManagers() {
    if (state.listBusy) return;
    state.listBusy=true;
    try {
      const prevById=new Map(state.managers.map(r=>[mid(r),r]).filter(([k])=>!!k));
      if (state.target && mid(state.target) && !prevById.has(mid(state.target))) prevById.set(mid(state.target),state.target);
      const transport=reader ? fetch : globalThis.fetch.bind(globalThis);
      let resp=null, data=null, unavail=false, errMsg=null;
      try {
        resp=await transport('/api/v2/managers',{cache:'no-store'});
        if (resp.status === 502 || resp.status === 503 || resp.status === 504) {
          unavail=true;
          errMsg='Manager App V2 unavailable (restarting?) — keeping loaded Managers · Send stays ready.';
        } else {
          data=await resp.json().catch(()=>null);
          if (!resp.ok || !data || data.ok === false || !Array.isArray(data.managers)) {
            errMsg=data?.error || ('HTTP '+resp.status);
          }
        }
      } catch (e) {
        unavail=true;
        errMsg='Manager App V2 unavailable (restarting?) — keeping loaded Managers · Send stays ready.';
      }
      if (unavail || errMsg) {
        state.v2Unavailable=unavail;
        state.v2LastError=errMsg;
        // On a cold reload during a :9912 restart, bind the saved localStorage selection directly via :9911 so Send still works!
        if (state.selected && (!state.target || (!registered(state.target) && !ocReady(state.target)))) {
          if (OC_SID.test(state.selected) && ocApi) {
            const adopted=await revalidateOpenCodeManager(state.selected);
            if (adopted) {
              if (!state.managers.some(r=>mid(r) === adopted.id)) state.managers=[...state.managers,adopted].sort(managerOrder);
              bindOpenCode(adopted); renderList();
            }
          } else if (/^(?:cc|agy)-/i.test(state.selected)) {
            void ensureHostAuthority(state.selected).then(bound=>{
              if (bound && !state.managers.some(r=>mid(r) === bound.executionId)) {
                state.managers=[...state.managers,bound].sort(managerOrder); renderList();
              }
            }).catch(()=>{});
          }
        }
        notice(errMsg,!unavail,'list-status');
        state.nextList=Date.now()+3000;
        return;
      }
      state.v2Unavailable=false; state.v2LastError=null; state.v2ManagersAt=Date.now();
      const rows=new Map();
      for (const raw of data.managers) {
        const id=typeof raw?.id === 'string' ? raw.id.trim() : '';
        const mapped=v2ManagerRow(raw,prevById.get(id) || null);
        if (mapped) rows.set(mid(mapped),mapped);
      }
      state.managers=[...rows.values()].sort(managerOrder);
      rememberClaudeNames(state.managers);
      renderList();
      if (state.selected) {
        const row=rows.get(state.selected);
        if (row) {
          if (backendOf(row) === 'opencode') {
            if (backendOf(state.target) === 'opencode' && mid(state.target) === mid(row)) {
              state.target={...state.target,title:row.title || state.target.title,busy:row.busy ?? state.target.busy};
              renderState();
            } else {
              bindOpenCode(row);
              void observeOpenCodeState(state.target,state.selectionRevision);
            }
          } else {
            const keepNewer=state.target && isHost(state.target) && state.target.executionId === row.executionId &&
              state.target.targetRef && Number(state.target.generation) > Number(row.generation || 0);
            if (!keepNewer) bindManager(row);
            if (!registered(state.target)) void ensureHostAuthority(row.executionId).catch(()=>{});
          }
        } else if (OC_SID.test(state.selected) && ocApi) {
          const adopted=await revalidateOpenCodeManager(state.selected);
          if (adopted && backendOf(state.target) === 'opencode' && state.target.sessionId === adopted.id &&
              state.target.witness && adopted.witness !== state.target.witness) {
            if (!state.viewing) notice('Selected OpenCode Manager creation/directory witness changed; keeping the validated target.',true,'read-status');
          } else if (adopted) {
            rows.set(adopted.id,adopted); state.managers=[...rows.values()].sort(managerOrder); renderList(); bindOpenCode(adopted,true);
          } else if (!state.viewing) {
            notice('Selected OpenCode Manager is unavailable; retrying the same session id.',true,'read-status');
          }
        } else if (/^(?:cc|agy)-/i.test(state.selected)) {
          // Saved host Manager not in recent window: bind on demand via :9911 if still registered.
          const bound=await ensureHostAuthority(state.selected).catch(()=>null);
          if (bound) {
            rows.set(bound.executionId,bound); state.managers=[...rows.values()].sort(managerOrder); renderList(); bindManager(bound);
          } else {
            state.target=null; renderState();
            if (!state.viewing) notice('Selected Manager is unavailable; retrying the same execution.',true,'read-status');
          }
        }
      }
      notice(state.managers.length ? '' : 'No Managers found.',false,'list-status');
      if (state.launch?.runtime === 'opencode') adoptOcLaunched();
      else if (state.launch?.phase === 'waiting') adoptLaunched(rows);
      state.nextList=Date.now()+(state.launch ? 1000 : 5000);
    } catch (e) {
      notice('Managers unavailable: '+e.message+' · retrying',true,'list-status');
      state.nextList=Date.now()+3000;
    } finally { state.listBusy=false; }
  }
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
  // The Programs view's open-session message, checked field by field before it addresses anything.
  function viewerSession(d) {
    const s=d?.session, str=(v,max=4096)=>typeof v === 'string' && !!v && v.length <= max, opt=k=>str(s[k]) ? s[k] : null;
    if (d?.type !== 'open-session' || d.schemaVersion !== 1 || !s || typeof s !== 'object') return null;
    const title=str(s.title,400) ? s.title : null, label=str(s.label,40) ? s.label : null;
    const program=/^[A-Z0-9]{6}$/.test(s.program || '') ? s.program : null;
    const facts={};
    for (const [name,max] of [['role',40],['displayRole',40],['roleSource',80],['ocRole',40],['kind',40]]) {
      if (str(s[name],max)) facts[name]=s[name];
    }
    if (s.archivedBackend === 'opencode' || s.archivedBackend === 'claude') facts.archivedBackend=s.archivedBackend;
    if (s.backend === 'opencode') return /^ses_[A-Za-z0-9]{8,64}$/.test(s.id || '') ?
      {backend:'opencode',sessionRef:s.id,scopeRef:'main',executionId:null,title:title || s.id,label:label || 'OpenCode',program,...facts} : null;
    if (s.backend === 'history') return HISTORY_KEY.test(s.key || '') ?
      {backend:'history',key:s.key,sessionRef:opt('sessionRef') || s.key,scopeRef:opt('scopeRef') || 'main',executionId:null,title:title || s.key,label:label || 'History',program,...facts} : null;
    if (!isHostBackend(s.backend)) return null;
    const execId=opt('executionId'), uid=opt('uuid');
    if (!execId && !uid && !str(s.sessionRef)) return null;
    return {backend:s.backend,sessionRef:opt('sessionRef'),scopeRef:opt('scopeRef') || 'main',executionId:execId,uuid:uid,source:opt('source'),
      parentUuid:opt('parentUuid'),agentId:opt('agentId'),title:title || 'Session '+String(uid || execId || '').slice(0,8),label:label || 'Session',program,...facts};
  }
  function recordedManager(s) {
    if (!s || typeof s !== 'object') return false;
    return s.role === 'Manager' || s.kind === 'manager' || s.manager === true;
  }
  function managerChat() { return recordedManager(state.viewing || state.target || null); }
  // @beacon[
  //   id=opc-pane@phoneOpenSession,
  //   slice_labels=opc-pane,opc-v2-toggle,
  //   kind=ast,
  //   comment=Opens a Programs or Running session descriptor read-only into the direct-mounted V2 Conversation while leaving the selected Manager, draft, Refine, and Send untouched. Tapping the already-selected Manager leaves the viewer; an unlisted OpenCode Manager adds its chip on demand without switching selection.,
  // ]
  function phoneOpenSession(message, {readOnly=false}={}) {
    let s=viewerSession(message); if (!s) return;
    const sid=v2CanonicalId(s);
    const manager=readOnly ? null : state.managers.find(t=>mid(t) === sid);
    showPhoneView('chat');
    if (manager) {
      if (mid(manager) === state.selected) { if (state.viewing) void leaveViewer(); return; }
      s={backend:backendOf(manager),executionId:isHost(manager) ? manager.executionId : null,uuid:manager.uuid || null,
        sessionRef:mid(manager),scopeRef:'main',title:manager.title || mid(manager),label:'Manager',role:'Manager',program:knownProgram(manager)};
    }
    state.viewing=s;
    renderList(); renderState(); syncV2ActiveSession();
    $('managers').querySelector('.m-viewer')?.scrollIntoView?.({block:'nearest',inline:'nearest'});
    if (s.backend === 'opencode' && !readOnly) void promoteOpenCodeViewer(s);
  }
  async function promoteOpenCodeViewer(s) {
    const revision=state.selectionRevision;
    const row=await revalidateOpenCodeManager(s.sessionRef,{deliberate:true});
    if (!row || state.viewing !== s || state.selectionRevision !== revision) return;
    if (!state.managers.some(t=>mid(t) === row.id)) state.managers=[...state.managers,row].sort(managerOrder);
    renderList();
  }
  function selectManagerOrViewFromV2(rawSid, {keepComposerTarget=false}={}) {
    const canonical=v2CanonicalId(rawSid); if (!canonical) return;
    if (state.view !== 'chat') showPhoneView('chat');
    const listed=state.managers.find(t=>mid(t) === canonical);
    if (listed && !keepComposerTarget) {
      if (state.selected === canonical) { if (state.viewing) void leaveViewer(); else syncV2ActiveSession(); }
      else void selectManager(canonical);
      return;
    }
    if (listed && state.selected === canonical) { if (state.viewing) void leaveViewer(); return; }
    const backend=OC_SID.test(canonical) ? 'opencode' : canonical.startsWith('agy-') ? 'antigravity' : 'claude';
    const uuid=backend === 'opencode' ? null : canonical.replace(/^(?:cc-|agy-)/,'');
    state.viewing={backend,sessionRef:canonical,scopeRef:'main',executionId:backend === 'opencode' ? null : canonical,uuid,
      title:listed?.title || canonical,label:listed ? 'Manager' : 'Session',role:listed ? 'Manager' : null};
    renderList(); renderState(); syncV2ActiveSession();
  }
  // @beacon[
  //   id=opc-pane@phoneOpenInView,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=Phone handle ingress opens the View tab through the same glimpse.html controller as desktop: load a lazy frame with handle and origin or call its mounted openHandle. Programs and conversation provenance travel with that root. The phone host starts no render RPC of its own and keeps Chat draft and Manager selection intact.,
  // ]
  function phoneOpenInView(handle,origin={from:'outside',where:'Chat'}) {
    const frame=$('glimpse-frame'), view=()=>{ try { return frame.contentWindow?.opcGlimpseView || null; } catch (_) { return null; } };
    if (!frame.getAttribute('src')) {
      const query=new URLSearchParams({handle});
      for (const key of ['from','active','where']) if (typeof origin?.[key] === 'string' && origin[key]) query.set(key,origin[key]);
      if (origin?.turn) query.set('turn',JSON.stringify(origin.turn));
      const viewUrl='/glimpse.html?'+query;
      frame.src=globalThis.opcSource?.frameUrl?.(viewUrl) ?? viewUrl;
    }
    else if (view()) void view().openHandle(handle,'node',origin);
    else frame.addEventListener('load',()=>void view()?.openHandle(handle,'node',origin),{once:true});
    showPhoneView('glimpse');
  }
  async function programsSidebar(waitMs=20000) {
    const frame=$('programs-frame'), started=Date.now();
    if (!frame.getAttribute('src') && !frame.hasAttribute('srcdoc')) frame.src=globalThis.opcSource?.frameUrl?.('/m-programs.html') ?? '/m-programs.html';
    for (;;) {
      try { const api=frame.contentWindow?.opcSidebar; if (api) return api; } catch (_) { return null; }
      if (Date.now()-started > waitMs) return null;
      await new Promise(resolve=>setTimeout(resolve,100));
    }
  }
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
    return api.reveal(key);
  }
  // Conversation turn provenance when a Workflowy handle is tapped inside the direct-mounted V2 Conversation.
  function turnAt(node) {
    const article=node?.closest?.('article.v2-turn'); if (!article) return null;
    const seq=Number(article.dataset.seq); if (!Number.isSafeInteger(seq)) return null;
    const sid=activeV2SessionId(); if (!sid) return null;
    const v=state.viewing, manager=!v && state.managers.find(t=>mid(t) === state.selected);
    const session=v ? {kind:'viewer',title:v.title,label:v.label,descriptor:{backend:v.backend,id:v.backend === 'opencode' ? v.sessionRef : undefined,key:v.key,sessionRef:v.sessionRef,scopeRef:v.scopeRef,
      executionId:v.executionId,uuid:v.uuid,source:v.source,parentUuid:v.parentUuid,agentId:v.agentId,title:v.title,label:v.label}} :
      manager ? {kind:'manager',executionId:isHost(manager) ? manager.executionId : null,
        opencodeSessionId:backendOf(manager) === 'opencode' ? mid(manager) : null,title:manager.title || mid(manager),label:'Manager'} : null;
    if (!session) return null;
    const role=article.dataset.role || 'assistant';
    return {session,sessionId:sid,subject:article.dataset.subject || null,seq,uuid:null,role,kind:role,call:null,tool:null,part:null,time:null};
  }
  // @beacon[
  //   id=opc-pane@phoneShowTurn,
  //   slice_labels=opc-pane,opc-v2-conversation,
  //   kind=ast,
  //   comment=Jumps the direct-mounted V2 Conversation to a turn requested by View or Rounds, switching to Chat and restoring a maximized draft first, without selecting a different Manager when reading a non-Manager session.,
  // ]
  async function phoneShowTurn(turn) {
    if (!turn) return false;
    if (state.view !== 'chat') showPhoneView('chat');
    else if (state.maximized === 'draft') setMaximized(null);
    const s=turn.session;
    const rawId=turn.sessionId || s?.executionId || s?.opencodeSessionId || s?.descriptor?.executionId || s?.descriptor?.id || s?.descriptor?.key || s?.descriptor?.sessionRef || activeV2SessionId();
    const canonical=v2CanonicalId(rawId);
    if (!canonical) { notice('That conversation cannot be opened from here.',true,'read-status'); return false; }
    if (canonical !== activeV2SessionId()) {
      selectManagerOrViewFromV2(canonical,{keepComposerTarget:true});
    }
    const seq=Number.isSafeInteger(turn.seq) ? turn.seq : null;
    const subject=typeof turn.subject === 'string' && turn.subject ? turn.subject : null;
    if (v2ConvCtrl) {
      v2ConvCtrl.jumpToTurn({sessionId:canonical,subject,seq});
      thumbStrip?.reading?.();
      return true;
    }
    notice('Manager App V2 unavailable (restarting?) — retrying…',false,'read-status');
    return false;
  }
  function readingPart() {
    const box=v2ConvCtrl?.viewport || $('conversation'), c=box.getBoundingClientRect(), on=thumbStrip?.part();
    return on && on.bottom-on.top > 40 ? on : {top:c.top+box.clientTop,bottom:c.top+box.clientTop+box.clientHeight};
  }
  function knownProgram(row) {
    const core=row?.program || row?.lineage?.program;
    return /^[A-Z0-9]{6}$/.test(core || '') ? core : null;
  }
  function conversationKey() {
    const sid=activeV2SessionId(); if (!sid) return null;
    if (OC_SID.test(sid)) return 'opencode:'+sid;
    if (sid.startsWith('agy-')) return 'antigravity:'+sid;
    if (sid.startsWith('cc-')) return 'claude:'+sid;
    return sid;
  }
  async function phoneShowItem(key, entry) {
    const sid=v2CanonicalId(entry?.session_id || key);
    if (!sid) return false;
    const seq=Number.isSafeInteger(entry?.seq) ? entry.seq : null;
    const subject=typeof entry?.subject === 'string' ? entry.subject : null;
    return phoneShowTurn({sessionId:sid,subject,seq});
  }
  async function leaveViewer() {
    if (!state.viewing) return;
    state.viewing=null;
    renderList(); renderState(); syncV2ActiveSession();
  }
  // ---- Unified V2 Rounds + Starred bottom sheet (#m-rounds) & top controls ----
  const roundsOpen=()=>$('rounds')?.hidden === false;
  // @beacon[
  //   id=opc-pane@phoneSetRounds,
  //   slice_labels=opc-pane,opc-rounds,opc-v2-rounds,
  //   kind=ast,
  //   comment=Opens or closes the phone #m-rounds bottom sheet hosting direct-mounted mountV2Rounds (doing double duty as Starred across This conversation and All scopes), syncing visible polling state and optional initial scope without moving the composer or keyboard.,
  // ]
  function setRounds(open, scope=null) {
    if (!$('rounds')) return;
    const wantOpen=!!open;
    const requestedScope=scope === 'all' ? 'all' : scope === 'conversation' ? 'conversation' : null;
    if (requestedScope && v2RoundsCtrl?.setScope) v2RoundsCtrl.setScope(requestedScope);
    if (wantOpen === roundsOpen()) {
      if (wantOpen && v2RoundsCtrl) v2RoundsCtrl.refresh(true);
      return;
    }
    $('rounds').hidden=!wantOpen;
    v2ConvCtrl?.setRoundsOpenState?.(wantOpen);
    v2RoundsCtrl?.setVisible?.(wantOpen);
    if (wantOpen && v2RoundsCtrl) v2RoundsCtrl.setSession(activeV2SessionId());
  }
  function updatePhoneRoundsPill() {
    const sid=activeV2SessionId();
    const unread=v2ConvCtrl?.turnsList ? v2ConvCtrl.turnsList.querySelectorAll('.v2-turn[data-unread="true"]').length : 0;
    state.v2Unread=unread;
    const badge=$('latest'), pill=$('rounds-pill');
    if (badge) {
      badge.hidden=!sid;
      text(badge,unread > 0 ? unread+' unread · Rounds' : 'Rounds');
      if (unread > 0) badge.dataset.unseen='true'; else delete badge.dataset.unseen;
      badge.setAttribute('aria-label',unread > 0 ? unread+' unread rounds — open Rounds and Starred' : 'Open Rounds and Starred');
    }
    if (pill) {
      pill.hidden=!sid;
      text(pill,unread > 0 ? unread+' new ⋯' : 'Rounds');
      if (unread > 0) pill.dataset.unseen='true'; else delete pill.dataset.unseen;
    }
  }
  // @beacon[
  //   id=opc-pane@phonePillUnread,
  //   slice_labels=opc-pane,opc-rounds,opc-v2-rounds,
  //   kind=ast,
  //   comment=Exposes {key, total} unread assistant rounds from the direct-mounted V2 Conversation for the Programs frame's Manager row badge; null when no Manager conversation is active or V2 is unavailable.,
  // ]
  function pillUnread() {
    if (state.v2Unavailable || !managerChat()) return null;
    const key=conversationKey();
    return key ? {key,total:state.v2Unread || 0} : null;
  }
  function phoneFirst() {
    if (!v2ConvCtrl) return;
    v2ConvCtrl.setFollow(false);
    if (v2ConvCtrl.viewport) v2ConvCtrl.viewport.scrollTop=0;
    $('first')?.setAttribute('aria-pressed','true');
    thumbStrip?.reading?.();
  }
  function phoneLatest() {
    if (!v2ConvCtrl) return;
    v2ConvCtrl.jumpLatest();
    $('first')?.setAttribute('aria-pressed','false');
    thumbStrip?.reading?.();
  }
  // ---- Phone V2 direct-mount callbacks (tool inline <details>, opcNoteEditor, opcReply, opcReadAloud, rulings) ----
  // @beacon[
  //   id=opc-pane@phoneV2InspectTool,
  //   slice_labels=opc-pane,opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Inline expandable <details> tool-card inspector for phone /m direct-mounted V2 Conversation: fetches GET /api/v2/sessions/<id>/tools/<call_id> on tap with formatted Input/Output, Copy buttons, and calm 503/unavailable error recovery.,
  // ]
  function phoneV2InspectTool({sessionId,tool,card}) {
    if (!card || !sessionId || !tool?.id) return false;
    const existing=card.querySelector(':scope > details.v2-phone-tool-details');
    if (existing) { existing.remove(); return true; }
    const det=element('details',undefined,'v2-phone-tool-details');
    det.open=true;
    const sum=element('summary',(tool.name || 'Tool')+' · details');
    const body=element('div',undefined,'v2-phone-tool-body');
    const status=element('div','Loading tool call…','v2-phone-tool-status');
    body.append(status);
    det.append(sum,body);
    card.append(det);
    const load=async ()=>{
      text(status,'Loading tool call…');
      try {
        const url='/api/v2/sessions/'+encodeURIComponent(sessionId)+'/tools/'+encodeURIComponent(tool.id);
        const data=v2MarksClient?.fetchJson
          ? await v2MarksClient.fetchJson(url)
          : await (async ()=>{
              const r=await (reader ? fetch : globalThis.fetch.bind(globalThis))(url,{cache:'no-store'});
              if (r.status === 502 || r.status === 503 || r.status === 504) throw Object.assign(new Error('Manager App V2 unavailable (restarting?) — tap Refresh to retry.'),{unavailable:true,status:r.status});
              const d=await r.json().catch(()=>({ok:false,error:'HTTP '+r.status}));
              if (!r.ok || d.ok === false) throw new Error(d.error || 'HTTP '+r.status);
              return d;
            })();
        if (!det.isConnected) return;
        const callData=data?.tool || data || {};
        body.replaceChildren();
        const bar=element('div',undefined,'v2-phone-tool-bar');
        const st=element('span',callData.status || tool.status || 'stored','v2-phone-tool-status');
        const refreshBtn=element('button','Refresh','v2-mini'); refreshBtn.type='button';
        refreshBtn.addEventListener('click',e=>{ e.preventDefault(); e.stopPropagation(); void load(); });
        bar.append(st,refreshBtn);
        body.append(bar);
        for (const [label,rawVal] of [['Input',callData.input ?? callData.arguments ?? null],['Output',callData.output ?? callData.result ?? null]]) {
          const formatted=rawVal === null || rawVal === undefined ? ''
            : typeof rawVal === 'string' ? rawVal
            : (()=>{ try { return JSON.stringify(rawVal,null,2); } catch (_) { return String(rawVal); } })();
          const hdr=element('div',undefined,'v2-phone-tool-io-head');
          const lbl=element('span',label+(formatted ? ' · '+formatted.length+' chars' : ' · empty'),'v2-phone-tool-io-label');
          const copyBtn=copyButton('Copy',()=>formatted,'Copy tool '+label.toLowerCase());
          copyBtn.disabled=!formatted;
          hdr.append(lbl,copyBtn);
          const pre=element('pre',formatted || '(empty)','v2-phone-tool-io');
          body.append(hdr,pre);
        }
      } catch (e) {
        if (!det.isConnected) return;
        body.replaceChildren();
        const msg=element('div',e?.unavailable ? 'Manager App V2 unavailable (restarting?) — tap Refresh to retry.' : 'Tool detail unavailable: '+(e?.message || String(e)),'v2-phone-tool-error');
        const retryBtn=element('button','Refresh','v2-mini'); retryBtn.type='button';
        retryBtn.addEventListener('click',ev=>{ ev.preventDefault(); ev.stopPropagation(); void load(); });
        body.append(msg,retryBtn);
      }
    };
    void load();
    return true;
  }
  // @beacon[
  //   id=opc-pane@phoneV2EditNote,
  //   slice_labels=opc-pane,opc-v2,opc-v2-rounds,
  //   kind=ast,
  //   comment=Bridges V2 Conversation and Rounds 📝/✎ clicks onto the phone's shared opcNoteEditor (preserving dictation, Refine, Refine-and-Save, and C8 base/merge/displaced semantics — omitting expected_version when base is supplied, sending action set on base clear, and surfacing merged/displaced via afterSave) persisting through v2MarksClient.postMark.,
  // ]
  function phoneV2EditNote(item) {
    const editor=globalThis.opcNoteEditor;
    if (!editor || !item?.subject || !v2MarksClient) return false;
    const itemKey=v2SubjectToItemKey(item.subject);
    const existingNote=typeof item.note === 'string' ? item.note : '';
    const title='📝 Note · '+(item.role === 'user' ? 'You' : 'Assistant')+(item.session_name ? ' · '+item.session_name : '');
    const subtitle=item.session_name || item.session_id || item.subject;
    return editor.open({
      title,subtitle,text:existingNote,base:existingNote,key:itemKey || item.subject,
      context:itemKey ? {item:itemKey} : null,
      message:{text:item.text || '',excerpt:item.excerpt || ''},
      save:async (noteText,capture)=>{
        const cap=(capture && typeof capture === 'object' && typeof capture.text === 'string')
          ? capture : {text:String(noteText ?? ''),base:existingNote};
        const bodyText=String(cap.text ?? '');
        const hasBase=typeof cap.base === 'string';
        // Omit expected_version when base is supplied (matching desktopV2EditNote / V1 item-stars.js) so
        // MarkStore.put_note runs C8 3-way merge, 'displaced' keep-both, retry=true idempotency, and repeat saves without HTTP 409.
        const payload={
          subject:item.subject,kind:'note',
          action:(!bodyText.trim() && !hasBase) ? 'clear' : 'set',
          value:bodyText,
          ...(hasBase ? {base:cap.base} : {}),
          ...(typeof cap.operationId === 'string' && cap.operationId ? {operation_id:cap.operationId} : {}),
          ...(cap.retry === true ? {retry:true} : {}),
          ...(Array.isArray(cap.parts) && cap.parts.length ? {parts:cap.parts} : {}),
        };
        const res=await v2MarksClient.postMark(payload);
        return res || true;
      },
      afterSave:res=>{
        if (res?.outcome === 'merged') {
          notice('Note merged with a concurrent edit (prior version kept in Room).');
        } else if (res?.outcome === 'displaced' || res?.kept_version_id) {
          notice('Note saved; a concurrent edit was kept as a version in Room.');
        }
      },
    });
  }
  // @beacon[
  //   id=opc-pane@phoneV2Reply,
  //   slice_labels=opc-pane,opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Bridges V2 Conversation ↩ turn reply clicks directly onto the phone's shared opcReply composer sheet.,
  // ]
  function phoneV2Reply(turn) {
    const rv=globalThis.opcReply;
    if (!rv || !turn?.subject) return false;
    const itemKey=v2SubjectToItemKey(turn.subject);
    if (!itemKey) return false;
    const sid=turn.session_id || activeV2SessionId() || '';
    const backend=OC_SID.test(sid) ? 'opencode' : sid.startsWith('agy-') ? 'antigravity' : 'claude';
    const refObj=backend === 'opencode' ? {backend,id:sid} : {backend,uuid:sid.replace(/^(?:cc-|agy-)/,'')};
    return rv.open({
      star:{key:itemKey,ref:refObj},
      archived:state.viewing?.backend === 'history',
      who:turn.role === 'user' ? 'user' : 'assistant',
      speaker:turn.role === 'user' ? 'You' : 'Assistant',
      time:turn.ts ? new Date(turn.ts).toISOString() : null,
      title:state.viewing ? state.viewing.title : (state.target?.title || turn.session_name || sid),
      text:turn.text || turn.excerpt || '',
    });
  }
  // @beacon[
  //   id=opc-pane@phoneV2ReadAloud,
  //   slice_labels=opc-pane,opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Bridges V2 Conversation and Rounds 🔊 clicks onto the phone's shared opcReadAloud player using phoneResolved Refine settings and active Manager context query when bound.,
  // ]
  function phoneV2ReadAloud(turnOrItem) {
    if (!globalThis.opcReadAloud?.open || !turnOrItem) return false;
    const textBody=String(turnOrItem.text || turnOrItem.excerpt || '').trim();
    if (!textBody) return false;
    const sid=turnOrItem.session_id || activeV2SessionId() || '';
    const backend=OC_SID.test(sid) ? 'opencode' : sid.startsWith('agy-') ? 'antigravity' : 'claude';
    const convId=backend === 'opencode' ? sid : sid.replace(/^(?:cc-|agy-)/,'');
    const msgId=(typeof turnOrItem.subject === 'string' && turnOrItem.subject.includes('@'))
      ? turnOrItem.subject.split('@').slice(1).join('@') : String(turnOrItem.seq ?? '');
    const sameTarget=!state.viewing && state.target && mid(state.target) === sid;
    const contextQuery=backend === 'opencode' ? {backend:'opencode',id:sid}
      : (sameTarget && state.target.targetRef ? {backend,targetRef:state.target.targetRef} : null);
    const who=turnOrItem.role === 'user' ? 'user' : 'assistant';
    const whoName=state.viewing ? state.viewing.title : (state.target?.title || turnOrItem.session_name || 'Manager');
    return globalThis.opcReadAloud.open({
      backend,conversation:convId || backend,message:msgId,part:'text',text:textBody,
      time:turnOrItem.ts ? Math.floor(turnOrItem.ts/1000) : null,
      speaker:who === 'user' ? 'the user' : 'the assistant ('+whoName+')',
      title:[who === 'user' ? 'You' : whoName,turnOrItem.ts ? clockTime(turnOrItem.ts/1000) : ''].filter(Boolean).join(' · '),
      contextQuery,
      contextNote:contextQuery ? '' : 'no conversation context (this view has no main conversation path)',
      settings:()=>{ const r=phoneResolved(); return {provider:r.provider,model:r.model,
        apiKey:(setting('refine_'+r.provider+'_api_key','') || '').trim(),
        thinking:r.thinking,historyMode:r.historyMode,budgetKb:r.budget}; },
    });
  }
  async function phoneV2OpenDecision(rulingId, anchorOrData) {
    if (!rulingId || !v2MarksClient) return;
    // Rounds pane already renders its inline .v2-desk-disclosure and passes (rulingId, data); Conversation passes (rulingId, rowEl).
    if (!anchorOrData || typeof anchorOrData.querySelector !== 'function') return;
    const existing=anchorOrData.querySelector('.v2-desk-disclosure');
    if (existing) { existing.remove(); return; }
    const box=element('div','Loading '+rulingId+'…','v2-desk-disclosure');
    anchorOrData.append(box);
    try {
      const data=await v2MarksClient.fetchDecision(rulingId);
      if (!box.isConnected) return;
      const d=data?.decision || data || {};
      const lines=[d.title || rulingId,d.ruling || d.summary || d.outcome || '',d.status ? 'Status: '+d.status : ''].filter(Boolean);
      text(box,lines.join(' · ') || rulingId);
    } catch (e) {
      if (box.isConnected) text(box,'Ruling unavailable: '+(e?.message || String(e)));
    }
  }
  // @beacon[
  //   id=opc-pane@wirePhoneV2Direct,
  //   slice_labels=opc-pane,opc-v2,opc-v2-toggle,opc-v2-conversation,opc-v2-rounds,
  //   kind=ast,
  //   comment=Direct-mounts shared V2 Conversation into #m-messages (showManagersDropdown:false, zero iframes) and unified Rounds+Starred into #m-rounds-host sharing one opcV2Marks client, wires wireThumbStrip beforePatch/afterPatch + viewport attachment and phone callbacks, and recovers cleanly from :9912 HTTP 503 at bootstrap via /api/v2/health polling and dynamic stylesheet/script injection (inserting /v2/v2-widgets.css before /glare.css).,
  // ]
  function wirePhoneV2Direct() {
    const convHost=$('messages'), roundsHost=$('rounds-host');
    const showBootUnavailable=(msg)=>{
      const textMsg=msg || 'Manager App V2 unavailable (restarting?) — retrying…';
      for (const host of [convHost,roundsHost]) {
        if (!host) continue;
        let box=host.querySelector('.v2-boot-unavail');
        if (!box) { box=element('div',textMsg,'v2-boot-unavail'); box.setAttribute('role','status'); host.replaceChildren(box); }
        else text(box,textMsg);
      }
    };
    const loadScriptSequential=(src)=>new Promise((resolve,reject)=>{
      const s=document.createElement('script');
      s.src=src;
      s.onload=()=>resolve();
      s.onerror=()=>reject(new Error('Failed to load '+src));
      (document.head || document.body || document.documentElement).append(s);
    });
    const ensureV2Stylesheet=()=>{
      const href='/v2/v2-widgets.css';
      const existing=[...document.querySelectorAll('link[rel="stylesheet"]')].find(l=>(l.getAttribute('href') || '').split('?')[0] === href);
      if (existing) existing.remove();
      const link=document.createElement('link');
      link.rel='stylesheet';
      link.href=href+'?r='+Date.now();
      // Keep /v2/v2-widgets.css BEFORE /glare.css so outdoor glare overrides always win!
      const glare=[...document.querySelectorAll('link[rel="stylesheet"]')].find(l=>/\/glare\.css(?:$|\?)/.test(l.getAttribute('href') || ''));
      if (glare && glare.parentNode) glare.parentNode.insertBefore(link,glare);
      else (document.head || document.documentElement).append(link);
    };
    const mountDirect=()=>{
      if (!globalThis.opcV2Marks || !globalThis.opcV2Conversation || !globalThis.opcV2Rounds) return false;
      if (v2BootTimer) { clearInterval(v2BootTimer); v2BootTimer=null; }
      if (!v2MarksClient) {
        v2MarksClient=globalThis.opcV2Marks.createMarksClient({doc:document});
        v2MarksClient.subscribe(ev=>{
          if (ev.type === 'availability') {
            state.v2Unavailable=!!ev.unavailable;
          } else if (ev.type === 'marks' || ev.type === 'session_marks') {
            updatePhoneRoundsPill();
          }
        });
      }
      if (convHost && !v2ConvCtrl) {
        convHost.replaceChildren();
        v2ConvCtrl=globalThis.opcV2Conversation.mountV2Conversation(convHost,{
          marksClient:v2MarksClient,
          sessionId:activeV2SessionId(),
          visible:state.view === 'chat',
          showManagersDropdown:false,
          showPasteForm:false,
          showNewButtons:false,
          showRoundsToggle:false,
          showUnreadControls:true,
          callbacks:{
            beforePatch:()=>{ thumbStrip?.beforePatch?.(); },
            afterPatch:({follow})=>{
              thumbStrip?.afterPatch?.(follow);
              updatePhoneRoundsPill();
            },
            onSelectSession:sid=>selectManagerOrViewFromV2(sid),
            onInspectTool:phoneV2InspectTool,
            onEditNote:phoneV2EditNote,
            onReply:globalThis.opcReply ? phoneV2Reply : null,
            onReadAloud:globalThis.opcReadAloud?.open ? phoneV2ReadAloud : null,
            onOpenView:(handle,orig)=>phoneOpenInView(handle,orig || {from:'conversation',where:'Chat'}),
            onOpenDecision:phoneV2OpenDecision,
          },
        });
        thumbStrip?.attachViewport?.(v2ConvCtrl.viewport);
      }
      if (roundsHost && !v2RoundsCtrl) {
        roundsHost.replaceChildren();
        v2RoundsCtrl=globalThis.opcV2Rounds.mountV2Rounds(roundsHost,{
          marksClient:v2MarksClient,
          sessionId:activeV2SessionId(),
          visible:roundsOpen(),
          callbacks:{
            onSelectSession:sid=>selectManagerOrViewFromV2(sid),
            onJumpTurn:({sessionId,subject,seq})=>{
              if (state.view !== 'chat') showPhoneView('chat');
              else if (state.maximized === 'draft') setMaximized(null);
              const canonical=v2CanonicalId(sessionId || activeV2SessionId());
              if (canonical && canonical !== activeV2SessionId()) selectManagerOrViewFromV2(canonical);
              v2ConvCtrl?.jumpToTurn({sessionId:canonical || activeV2SessionId(),subject:subject || null,seq:typeof seq === 'number' ? seq : null});
              thumbStrip?.reading?.();
            },
            onAfterJump:()=>{ setRounds(false); },
            onJumpLatest:()=>{ setRounds(false); phoneLatest(); },
            onEditNote:phoneV2EditNote,
            onReadAloud:globalThis.opcReadAloud?.open ? phoneV2ReadAloud : null,
            onOpenView:(handle,orig)=>phoneOpenInView(handle,orig || {from:'rounds',where:'Rounds'}),
            onOpenDecision:phoneV2OpenDecision,
          },
        });
      }
      updatePhoneRoundsPill();
      return true;
    };
    if (!mountDirect()) {
      state.v2Unavailable=true;
      showBootUnavailable('Manager App V2 unavailable (restarting?) — retrying…');
      let bootInFlight=false;
      const tryBoot=async ()=>{
        if (bootInFlight || document.hidden) return;
        if (mountDirect()) return;
        bootInFlight=true;
        try {
          const transport=reader ? fetch : globalThis.fetch.bind(globalThis);
          const resp=await transport('/api/v2/health',{cache:'no-store'});
          if (!resp.ok) return;
          ensureV2Stylesheet();
          const bust='?r='+Date.now();
          if (typeof globalThis.v2RenderMarkdown !== 'function') await loadScriptSequential('/v2/markdown.js'+bust);
          if (!globalThis.opcV2Marks) await loadScriptSequential('/v2/v2-marks-client.js'+bust);
          if (!globalThis.opcV2Conversation) await loadScriptSequential('/v2/v2-conversation-core.js'+bust);
          if (!globalThis.opcV2Rounds) await loadScriptSequential('/v2/v2-rounds-pane.js'+bust);
          if (mountDirect()) {
            state.v2Unavailable=false;
            state.nextList=0;
            void phoneLoadManagers();
          }
        } catch (_) {
          showBootUnavailable('Manager App V2 unavailable (restarting?) — retrying…');
        } finally { bootInFlight=false; }
      };
      v2BootTimer=setInterval(()=>void tryBoot(),3000);
    }
  }
  // @beacon[
  //   id=opc-pane@observePhoneManagerState,
  //   slice_labels=opc-pane,opc-composer,opc-v2-toggle,
  //   kind=ast,
  //   comment=Read the selected Manager's :9911 state route when already bound and apply it only to that still-current binding; on a stale :9911 handle re-mints authority on demand via ensureHostAuthority instead of polling /api/claude/sessions.,
  // ]
  async function observeState() {
    const t=state.target, revision=state.selectionRevision; if (!t) return;
    if (backendOf(t) === 'opencode') return observeOpenCodeState(t,revision);
    if (!registered(t)) return;
    try {
      const data=envelope(await request('/api/claude/state?'+query(t),undefined,{backend:backendOf(t)}),t);
      if (revision !== state.selectionRevision || !sameManagerTarget(t)) return;
      if (data.source !== 'host' || data.role !== 'Manager') throw new Error('not a host Manager');
      state.target={...t,capabilities:data.capabilities,lifecycle:data.lifecycle,liveState:data.liveState,liveStateAt:Date.now()}; renderState(data);
    } catch (e) {
      if (revision !== state.selectionRevision) return;
      if (RESYNC.has(e.code)) { void ensureHostAuthority(t.executionId,{force:true}).catch(()=>{}); }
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
      if (e.outcome === 'changedBinding') { state.nextList=0; void phoneLoadManagers(); }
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
  // The shown OpenCode conversation's busy/current-call evidence: the viewed session's, or a selected OpenCode
  // Manager's (the fast activity read first, then the state read's fact). A stale/error/absent fact is unknown.
  function openCodeLive(now=Date.now()) {
    if (state.viewing) return viewerActivity(now);
    const t=state.target;
    if (backendOf(t) !== 'opencode') return {busy:null};
    const fast=t.activity, latest=fast && (!Number.isFinite(t.busyAt) || fast.at > t.busyAt) ? fast :
      {busy:t.busy,at:t.busyAt,calls:null,error:null};
    return {...latest,busy:latest.error || !Number.isFinite(latest.at) || now-latest.at > BUSY_FACT_MS ? null : latest.busy};
  }
  function viewerActivity(now=Date.now()) {
    const v=state.viewing; if (!v) return {busy:null};
    const fast=v.activity, latest=fast && (!Number.isFinite(v.busyAt) || fast.at > v.busyAt) ? fast :
      {busy:v.busy,at:v.busyAt,calls:null,error:null};
    return {...latest,busy:latest.error || !Number.isFinite(latest.at) || now-latest.at > BUSY_FACT_MS ? null : latest.busy};
  }
  // @beacon[
  //   id=opc-pane@refreshPhoneToolRunning,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Updates the phone OpenCode current-tool strip from fresh busy evidence for a viewed OpenCode session or the selected OpenCode Manager.,
  // ]
  function refreshToolRunning(now=Date.now()) {
    if (state.viewing) renderViewerState();
    const isOc=state.viewing ? state.viewing.backend === 'opencode' : backendOf(state.target) === 'opencode';
    const current=isOc ? openCodeLive(now) : null;
    runningStrip?.update(current?.calls,current ? current.busy : false,current?.at,current?.error,now);
  }
  // @beacon[
  //   id=opc-pane@phoneOpenCodeActivity,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone Chat reads the fast OpenCode busy/current-call snapshot independently of V2 turn rendering, for a viewed OpenCode session or the selected OpenCode Manager.,
  // ]
  async function phoneOpenCodeActivity() {
    const v=state.viewing;
    const sid=v?.backend === 'opencode' ? v.sessionRef : (!v && backendOf(state.target) === 'opencode' ? state.target.sessionId : null);
    if (state.view !== 'chat' || !sid || state.ocActivityBusy || Date.now() < state.ocActivityNext) return;
    state.ocActivityBusy=true;
    try {
      const d=await request('/api/opencode/activity',undefined,{backend:'opencode'});
      if (state.viewing !== v || (v ? v.sessionRef : state.target?.sessionId) !== sid) return;
      if (d.status !== 'complete' || !Array.isArray(d.active) || !Array.isArray(d.sessions) || !Number.isFinite(d.observedAt)) throw new Error(d.error || 'OpenCode activity unavailable');
      const row=d.sessions.find(r=>r.id === sid), activity={busy:d.active.includes(sid),at:d.observedAt*1000,
        calls:row?.toolStatus === 'unavailable' ? null : row?.runningCalls || [],error:d.stale ? (d.error || 'activity refresh failed') : null};
      if (v) v.activity=activity;
      else if (backendOf(state.target) === 'opencode' && state.target.sessionId === sid)
        state.target={...state.target,activity,busy:activity.busy,busyAt:activity.at};
    } catch (e) {
      if (state.viewing === v && v) v.activity={...(v.activity || {at:0,busy:null}),error:e.message};
      else if (!v && backendOf(state.target) === 'opencode' && state.target.sessionId === sid)
        state.target={...state.target,activity:{...(state.target.activity || {at:0,busy:null}),error:e.message}};
    } finally {
      state.ocActivityBusy=false; state.ocActivityNext=Date.now()+2000;
      if ((v && state.viewing === v) || (!v && backendOf(state.target) === 'opencode' && state.target.sessionId === sid)) { refreshToolRunning(); renderState(); }
    }
  }

  // ---- First-class OpenCode Managers: the shared device journal (static/opencode-manager.js) owns the durable
  // records; this page owns the target, draft and draft-clearing rules. Keys are backend/target/operation qualified.
  const OC_PREFIX=NS+'composer-operations:opencode:';
  // The phone's read of the shared journal: one unreadable record is set aside and never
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
  // @beacon[
  //   id=opc-pane@phoneApplyOcReceipt,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Core Send calls return the unchanged shared exact OpenCode acknowledgement rule without writing a browser Send record or clearing another pill.,
  // ]
  function phoneApplyOcReceipt(record) {
    return opcOpenCodeManager.acknowledged(record);
  }
  // @beacon[
  //   id=opc-pane@renderComposerSend,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Paint phone Send availability and the existing in-flight cue from the core's shown pill owner phase and page Send slot.,
  // ]
  function renderComposerSend() {
    const s=composer.state(),p=s.pills[s.shown.main], frozen=p && ['waiting','sending'].includes(p.phase);
    $('send').disabled=$('ras-refine').disabled=$('ras-break').disabled=$('structure-send').disabled=!s.owner || !!frozen;
    sendCue?.sending((s.order.main || []).some(id=>['waiting','sending'].includes(s.pills[id].phase)));
    $('release').replaceChildren();$('unreadable').replaceChildren();
  }
  // @beacon[
  //   id=opc-pane@phoneApplyReceipt,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Core Send calls validate the existing envelope and exact execution generation UUID original submitted and durable receipt fields through the shared matcher then return acknowledgement to the core.,
  // ]
  function phoneApplyReceipt(op, data) {
    envelope(data,op.target);
    return opcComposerDelivery.claudeAcknowledgement(op,data);
  }
  function busy(live) {
    if (!live) return false;
    if (live.backend === 'antigravity') {
      return !!(live.pending_message_uuids?.length || live.own_turn === 'running' || live.own_turn === 'starting' ||
        live.active_response || live.phase === 'running' || live.phase === 'starting' || live.ready === false ||
        live.wake_pending === true);
    }
    const native=live.native_session_state, closed=live.primary_turn_open === false;
    const ownPermission=live.pending_native_requests && Object.values(live.pending_native_requests).some(r=>!r || typeof r.agent_id !== 'string');
    return !!(live.pending_message_uuids?.length || live.native_retry_active ||
      (['running','requires_action'].includes(native) && !closed) || Number(live.native_queued_turns)>0 || ownPermission ||
      (live.native_state_required && !['idle','running','requires_action'].includes(native)));
  }
  async function reconnect(t, witness, original) {
    notice('Reconnecting to '+t.title+'…',false,'status',true);
    let record;
    try { record=await request('/api/claude/reconnect',identity(t),{budget:null,backend:backendOf(t)}); }
    catch (e) {
      if (!REFUSED.has(e.status)) await phoneLoadManagers(); // Lost reconnect is not a Send. Rediscover; no automatic reconnect/Send retry.
      throw e;
    }
    guard(witness,original);
    if (record.executionId !== t.executionId || record.uuid !== t.uuid || record.role !== 'Manager' || record.previousGeneration !== t.generation ||
        !Number.isSafeInteger(record.generation) || record.generation < t.generation || typeof record.targetRef !== 'string' || !record.targetRef)
      throw new Error('Reconnect identity/generation mismatch; message not sent');
    return awaitReady({...t,...record,source:'host',backend:backendOf(t),capabilities:{...t.capabilities,...record.capabilities}},witness,original,'Connecting to '+t.title);
  }
  // Observes the captured Send's Manager until its native input is ready:
  // after reconnect or during launch. Later words and selection do not retarget it.
  async function awaitReady(live, witness, original, label) {
    for (;;) {
      guard(witness,original);
      try {
        const data=envelope(await request('/api/claude/state?'+query(live),undefined,{backend:backendOf(live)}),live);
        guard(witness,original);
        live={...live,lifecycle:data.lifecycle,capabilities:data.capabilities,liveState:data.liveState};
        // Ready: the selection takes its new generation; a bound Send to another Manager leaves the selection alone,
        // while keeping the manager row fresh so any waiting pill for this execution adopts the reconnected identity.
        if (writable(live)) {
          const i=state.managers.findIndex(r=>r.executionId === live.executionId && r.uuid === live.uuid);
          if (i >= 0) state.managers[i]={...state.managers[i],targetRef:live.targetRef,generation:live.generation,
            lifecycle:live.lifecycle,capabilities:live.capabilities,...(live.sessionRef ? {sessionRef:live.sessionRef} : {})};
          if (state.selected === live.executionId) { state.target=live; renderState(data); state.nextList=0; }
          return live;
        }
        notice(label+' · '+(data.lifecycle || 'waiting for native readiness')+' · destination captured at Send',false,'status',true);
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
  //   comment=The phone Send tap captures the existing resolved Manager once and freezes that core pill. The core owns its ordered wait one page Send slot and retained id; the real Claude/OpenCode adapters own transport and exact acknowledgement. No browser Send journal mirror or re-send question remains on this path.,
  // ]
  async function phoneSend(id=mainPill(), to=undefined) {
    const out=composer.send(id,to === undefined ? {} : {to});
    if (out.refused) { notice(out.refused,true);return {reason:out.refused}; }
    return waitCorePill(id);
  }

  // @beacon[
  //   id=opc-pane@receiveMainPill,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Hand a Reply section or launch opening to a real main core pill without moving the pill in front or replacing Dan's words. The core's receive event owns this transfer and its optional retained opening id. Captured delivery uses the same adapter and page Send slot; no legacy draft facade or second words owner.,
  // ]
  function receiveMainPill(text,to,{send=false,sendId=null}={}) {
    const out=composer.receive(text,{box:'main',to,send,sendId});
    if (out.refused) throw new Error(out.refused);
    const id=out.pill;
    return {id,composer,...(send ? {outcome:waitCorePill(id)} : {})};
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
    const levels=[...opcRefineCore.THINK_LEVELS];
    if (level && !levels.includes(level)) levels.push(level);
    if (typeof $('thinking').replaceChildren === 'function') $('thinking').replaceChildren(...levels.map(value=>{
      const option=element('option',globalThis.opcModelDescriptors?.models?.efforts.labels[value] || value); option.value=value; return option;
    }));
    $('thinking').value=level || '';
    paintComposerWarning(level);
    for (const which of Object.keys(ADDED)) paintAddedWarning(which,level);
  }
  function paintModelCatalogHint(host) {
    const descriptor=globalThis.opcModelDescriptors?.state;
    if (!host?.querySelector || !host.append || !host.ownerDocument?.createElement) return;
    let hint=host.querySelector('.model-catalog-status');
    if (descriptor?.status === 'ready') { hint?.remove(); return; }
    if (!hint) { hint=element('span','','model-catalog-status dim'); host.append(hint); }
    hint.textContent=descriptor?.status === 'loading' ? 'Loading model catalog…'
      : 'Model catalog unavailable ('+(descriptor?.error || '/api/app/metadata')+') · saved selections remain usable. ';
    if (descriptor?.status !== 'loading') {
      const button=element('button','Retry'); button.type='button';
      button.onclick=()=>void globalThis.opcModelDescriptors.retry(); hint.append(button);
    }
  }
  function paintProviderChoices() {
    const providers=opcRefineResolver.PROVIDERS;
    if (Object.keys(providers).length && typeof $('provider').replaceChildren === 'function')
      $('provider').replaceChildren(...Object.entries(providers).map(([key,row])=>{ const option=element('option',row.label); option.value=key; return option; }));
  }
  function showSetup() {
    paintProviderChoices();
    const p=provider(); $('provider').value=p || ''; $('model').value=model(p) || ''; $('key').value=setting('refine_'+p+'_api_key','');
    paintThinking();
    paintModelCatalogHint($('setup'));
    $('no-context').checked=noContext();
  }
  // The existing costly-level reminder belongs to the completed work and follows
  // its Sending/error notices too. notice retains the same span for the status log.
  function remindThinking(level) {
    const node=$('status'), current=node.querySelector('.m-think-warn'), text=opcRefineCore.thinkingReminder(level);
    if (!text) current?.remove();
    else if (current) current.textContent=text;
    else node.append(' ',element('span',text,'m-think-warn'));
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
  // A core job keeps the Manager it began on: selecting another never stops it.
  // If that same Manager is still selected, its process witness must still hold.
  function originHolds(t, selection) {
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
  // A later global selection or bindManager generation is not this job's witness. The server must
  // still validate its captured context and generation. leafUuid is not compared: the frozen path's
  // last row can be the reply still streaming. budget null adds no deadline.
  async function revalidatePhonePin(t, pin, signal) {
    if (signal?.aborted) throw new Error('Refine cancelled');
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
    // A host target the phone reads is Claude or Antigravity; mint :9911 targetRef on demand if missing.
    if (t?.source !== 'host' && !isHost(t)) throw new Error('Selected Manager context mismatch; text kept');
    if (!registered(t) && t?.executionId) {
      const bound=await ensureHostAuthority(t.executionId,{force:true});
      if (bound) Object.assign(t,bound);
    }
    if (!registered(t)) throw new Error('Selected Manager context authority unavailable; text kept');
    const mode=contextMode();
    return contextService().readConversation({backend:backendOf(t), target:t, targetRevision:revision}, {mode, budgetBytes:bytes}, {signal});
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
   //   comment=Queue the actual selection or After-break passage on its core pill preserving the empty-passage no-provider outcome. A repeated action cancels that job neutrally through its signal without changing words or sending. Completion observes only that job and keeps the existing success or failure wording counters thinking reminder and passage cue without certifying a dropped answer. Whole and tail results leave the caret at the actual end without focus. Existing context pin and provider owners stay ports; core owns apply Undo and failure.,
  // ]
  async function phoneRefine(mode='refine') {
    $('draft').classList.remove('m-refined');
    const running=refiningPill();
    if (running) { const out=composer.cancelRefine(running.id);notice('Refine cancelled; words kept. Nothing sent.');return out; }
    // A Refine tap waits for the catalog's own answer: its model and output policy decide this request.
    await globalThis.opcModelDescriptors?.ready?.();
    const raced=refiningPill();
    if (raced) { const out=composer.cancelRefine(raced.id);notice('Refine cancelled; words kept. Nothing sent.');return out; }
    const box=$('draft'),id=mainPill(),passage=opcRefineCore.passage(draftText(id),box.selectionStart,box.selectionEnd,mode==='break');
    if (!passage.transcription.trim()) {
      const refused=passage.sinceBreak ? 'Nothing after the last break line (---, ... or …); text kept.' :
        !passage.original.trim() ? 'Nothing to Refine.' : 'The selection is empty; text kept.';
      notice(refused,true);return {refused};
    }
    const settings=phoneResolved();
    if (!settings.model) { notice('Refine unavailable: no model and no catalog (/api/app/metadata) · Retry the catalog in Refine setup, or type a model; text kept.',true); return {refused:'no model'}; }
    const out=composer.refine(id,{
      selectionStart:box.selectionStart,selectionEnd:box.selectionEnd,afterBreak:mode === 'break'});
    if (out.refused) { notice(out.refused,true);return out; }
    observePhoneRefine(id,settings);
    return out;
  }
  // @beacon[
  //   id=opc-pane@observePhoneRefine,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Project applied-only completion from the captured core Refine job into the existing phone notice and Status history for manual Refine and RA&S. Keep passage cues on the same shown pill and the max reminder; dropped cancelled or refused work never claims success and snapshot failure stays visible. No text work or delivery owner.,
  // ]
  function observePhoneRefine(id,settings) {
    let job=composer.state().pills[id]?.work.findLast(j=>j.kind==='refine');
    if (!job) return;
    const box=$('draft');
    {
      let stop=null,done=false;
      const observe=s=>{
        const p=s.pills[id];
        const running=p?.work.find(j=>j.id===job.id);
        if (s.owner && running) { job=running;return; }
        done=true;stop?.();
        if (s.owner && p && !p.note && p.undo===job.base && !composer.storageError()) {
          const region=job.region;
          if (s.shown.main===id) {
            const middle=region?.usingSelection && !region.sinceBreak && region.end<job.base.length;
            box.classList.toggle('m-refined',!!middle);
            if (middle) box.setSelectionRange(region.start,region.end+p.text.length-job.base.length);
            else { box.setSelectionRange(p.text.length,p.text.length);box.scrollTop=box.scrollHeight; }
          }
          notice((region?.sinceBreak ? 'Refined the part after the last break line (---, ... or …).' :
            region?.usingSelection ? 'Refined selection.' : 'Refined.')+' '+
            [opcRefineResolver.substitutionNote(settings),$('last-refine').textContent].filter(Boolean).join(' · '));
          remindThinking(settings.thinking);
        } else if (s.owner && p?.note?.startsWith('Refine failed:') && !composer.storageError())
          notice(p.note.replace(/ · words kept\.$/,' · text kept.'),true);
      };
      stop=composer.subscribe(observe);if(done)stop();
    }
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
   //   comment=The phone RA&S tap applies the existing empty-passage rule before capturing the Manager and queueing Refine then Send on the same pill. An admitted job records ordinary Refine progress so equal consecutive completions remain distinct in the existing status history; the same max reminder follows completion and Sending. The core owns the wait and retained id. User Cancel stays neutral; provider failure stays red. A stopped Refine with no Send id keeps Nothing sent feedback; uncertain delivery never claims that. Snapshot failure stays visible. No extra persistence gate or Send owner.,
  // ]
  async function phoneRefineAndSend(mode='break') {
    const passage=opcRefineCore.passage(draftText(mainPill()),$('draft').selectionStart,$('draft').selectionEnd,mode==='break');
    if (!passage.transcription.trim()) return phoneRefine(mode);
    const box=$('draft'),pill=mainPill(),settings=phoneResolved(),release=holdScreenAwake();
    try {
      const out=composer.send(pill,{refineFirst:true,selectionStart:box.selectionStart,selectionEnd:box.selectionEnd,afterBreak:mode === 'break'});
      if (out.refused) {notice(out.refused,true);return {reason:out.refused};}
      if (!composer.storageError()) notice('Refining…',false,'status',true);
      observePhoneRefine(pill,settings);
      const outcome=await waitCorePill(pill);
      if (composer.state().owner && outcome.reason && !outcome.retainedId) {
        const cancelled=outcome.reason==='Refine cancelled; words kept. Nothing sent.';
        notice(cancelled ? outcome.reason : outcome.reason+' · Nothing sent.',!cancelled);
      }
      return outcome;
    } finally { release(); }
  }
  // @beacon[
  //   id=opc-pane@phoneRecheck,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One fresh get_settings request reads applied model/effort and clears a matching stale host hold, even busy or settings-held; no setters or Send, then ordinary state observation.,
  // ]
  async function phoneRecheck() {
    let t=state.target;
    if (t && isHost(t) && !registered(t) && t.executionId) {
      try { t=await ensureHostAuthority(t.executionId,{force:true}); } catch (e) { return notice('Settings re-check failed: '+e.message,true); }
    }
    if (!hasControls(t) || state.checking) return;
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
    if (live?.backend === 'antigravity') {
      const verified=!error && live.choices?.verified === true;
      const model=typeof live.actual_model === 'string' && live.actual_model ? live.actual_model :
        typeof live.choices?.model === 'string' && live.choices.model ? live.choices.model :
        typeof live.model === 'string' && live.model ? live.model : null;
      const effort=typeof live.actual_effort === 'string' && live.actual_effort ? live.actual_effort :
        typeof live.choices?.effort === 'string' && live.choices.effort ? live.choices.effort :
        typeof live.effort === 'string' && live.effort ? live.effort : null;
      return {model, effort, verdict:verified ? 'applied' : 'pending'};
    }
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
            void observeState(); v2ConvCtrl?.refresh?.(true);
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
          if (out.intent?.operation === 'interrupt') { void observeState(); v2ConvCtrl?.refresh?.(true); }
        }
      } catch (e) { /* A missing receipt stays query-only; the record is retained. */ }
      finally { state.controlBusy.delete('oc:'+rec.operationId); }
    }
  }
  function renderInterrupt() {
    const t=state.target, opencode=backendOf(t) === 'opencode', agy=backendOf(t) === 'antigravity';
    const waiting=opencode ? ocPendingControl(t,'interrupt') : pendingControl(t,'interrupt'), working=opencode ? null : (t?.turnLive === true || busy(t?.liveState));
    const hostCanControl=!opencode && !!t?.executionId && !agy && t.gone !== true && !['sleeping','ended'].includes(t.lifecycle) && (registered(t) ? hasControls(t) : t.lifecycle === 'live');
    // An OpenCode Manager has no idle-only refusal: the native interrupt is available on a validated target.
    $('interrupt').disabled=state.interruptSending || !!waiting ||
      (opencode ? !ocReady(t) : !hostCanControl || !working);
    text($('interrupt-caption'),state.interruptSending ? 'Requesting Interrupt…' : waiting ? 'Interrupt requested · checking its receipt' :
      opencode ? (!ocReady(t) ? 'Choose a validated OpenCode Manager first' : "Stop the Manager's current turn now") :
      !t?.executionId ? 'Choose a Manager first' : agy ? 'Interrupt is not supported for this Neon Manager' :
      !hostCanControl ? 'Nothing to interrupt: the Manager is not running' :
      !working ? 'Nothing to interrupt: the Manager is idle' : "Stop the Manager's current turn now");
  }
  // @beacon[
  //   id=opc-pane@phoneInterrupt,
  //   slice_labels=opc-pane,opc-v2-toggle,
  //   kind=ast,
  //   comment=The composer menu's no-confirm emergency Interrupt for a Claude Manager: mints :9911 authority on demand via GET /api/claude/target?executionId= when missing/stale, runs fresh state preflight, saves one native control intent and polls its receipt. OpenCode takes phoneInterruptOpenCode; Neon reports controls unavailable.,
  // ]
  async function phoneInterrupt() {
    setMoreMenu(false);
    let t=state.target && {...state.target}; const revision=state.selectionRevision;
    if (backendOf(t) === 'opencode') return phoneInterruptOpenCode(t);
    if (!t?.executionId) return notice('Choose a Manager to interrupt.');
    if (backendOf(t) === 'antigravity') return notice('Interrupt is not supported for this Neon Manager.');
    if (state.interruptSending) return;
    if (!registered(t)) {
      try { t=await ensureHostAuthority(t.executionId,{force:true}); }
      catch (e) { return notice('Interrupt not submitted: '+e.message,true); }
      if (state.selectionRevision !== revision) return notice('Interrupt not submitted: selected Manager changed.',true);
    }
    if (!registered(t)) return notice('Choose a Manager to interrupt.');
    if (!hasControls(t)) return notice('Interrupt is not supported for this Manager.');
    const previous=pendingControl(t,'interrupt');
    if (previous) { notice(controlNote(previous),controlError(previous)); void pollControls(); return; }
    let op, posted=false;
    state.interruptSending=true; renderInterrupt();
    try {
      const unmoved=()=>{
        if (state.selectionRevision !== revision || state.target?.targetRef !== t.targetRef || state.target?.generation !== t.generation)
          throw new Error('selected Manager changed; Interrupt not submitted');
      };
      let data;
      try { data=await stateThroughGap(t,unmoved); }
      catch (e) {
        if (RESYNC.has(e.code)) {
          t=await ensureHostAuthority(t.executionId,{force:true});
          if (state.selectionRevision !== revision) throw new Error('selected Manager changed; Interrupt not submitted');
          data=await stateThroughGap(t,unmoved);
        } else throw e;
      }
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
      void observeState(); v2ConvCtrl?.refresh?.(true);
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
      void observeState(); v2ConvCtrl?.refresh?.(true);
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
    const tune=state.tune; let row=tuneRow(tune);
    if (!tune || !row || tune.reading || Date.now() < tune.next) return;
    if (tune.backend === 'opencode') return readOcTune(tune);
    tune.reading=true;
    try {
      if (!registered(row)) {
        row=await ensureHostAuthority(row.executionId,{force:true});
        if (state.tune !== tune || !row) return;
      }
      let data;
      try {
        data=envelope(await request('/api/claude/state?'+query(row),undefined,{backend:backendOf(row)}),row);
      } catch (e) {
        if (RESYNC.has(e.code)) {
          row=await ensureHostAuthority(row.executionId,{force:true});
          if (state.tune !== tune || !row) return;
          data=envelope(await request('/api/claude/state?'+query(row),undefined,{backend:backendOf(row)}),row);
        } else throw e;
      }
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
      !hasControls(live) ? (backendOf(live) === 'antigravity' ? 'Runtime model/thinking controls are not supported for this Neon Manager; idle Send remains available.' : 'Its controls are not available right now.') :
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
    let t={...tuneRow(tune)};
    if (!registered(t) && t.executionId) {
      t=await ensureHostAuthority(t.executionId,{force:true});
      if (state.tune !== tune) throw new Error('sheet closed');
    }
    if (!registered(t)) throw new Error('this Manager is no longer listed');
    const open=()=>{ if (state.tune !== tune) throw new Error('sheet closed'); };
    const data=await stateThroughGap(t,open);
    open();
    if (data.source !== 'host' || data.role !== 'Manager') throw new Error('host Manager authority missing');
    tune.data=data;
    if (!hasControls({...t,capabilities:data.capabilities})) throw new Error(backendOf(t) === 'antigravity' ? 'runtime controls are not supported for this Neon Manager' : 'its controls are not available ('+(data.lifecycle || 'not ready')+')');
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
  //   comment=The chat row's ⋯ (between ⤒ First and maximize): a drop-down holding ＋ New Manager and ↳ new sub-session; launch items close it as their form opens, and outside tap, Escape, view change or model sheet close it.,
  // ]
  function setChatMenu(open) {
    $('chat-menu').hidden=!open; $('chat-more').setAttribute('aria-expanded',String(open));
  }
  // @beacon[
  //   id=opc-pane@setRefineMenu,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Refine…'s pop-up (Leg 11: the bottom row is Refine… · ⋯ · Send · maximize), the ⋯ menu's kind, over the text box and moving nothing: a tap on Refine… opens its six choices, unless a Refine is running on this draft (Refine… reads Cancel, and that tap cancels it). On the left each action alone, on the right the same then Send: Refine and After --- (phoneRefine, as their buttons were), Refine, then Send and After ---, then Send (phoneRefineAndSend, as RA&S was, held as Send is), Structure pass (structurePassNow: one pass over the whole draft now) and Structure pass, then Send (the pass, then the ordinary Send). A choice closes it, then runs; a tap outside, Escape, the button again or ⋯ closes it. Its items take the ⋯ items' ordinary click, the press hold and the live-keyboard range guard (wirePasteSelection); Refine… itself acts on its lift (wireTapOnLift).,
  // ]
  function setRefineMenu(open) {
    setMoreMenu(false);
    $('refine-choices').hidden=!open; $('refine-menu').setAttribute('aria-expanded',String(open));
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
  function newRuntime() {
    const v=$('new-runtime')?.value;
    return v === 'opencode' ? 'opencode' : v === 'antigravity' ? 'antigravity' : 'claude';
  }
  function ocLaunchModel() {
    const raw=$('new-oc-model')?.value, i=Number(raw);
    return raw !== '' && raw != null && Number.isInteger(i) ? ocLaunch.models[i] || null : null;
  }
  function newRef() {
    const model=ocLaunchModel(); if (!model) return null;
    const variant=$('new-oc-variant')?.value || '';
    return {providerID:model.providerID,id:model.id,...(variant ? {variant} : {})};
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchDefaults,
  //   slice_labels=opc-agents-prompts,
  //   kind=ast,
  //   comment=The phone New Manager form's one launch-defaults read: the App's own /api/claude/launch-defaults when it answered, else the live model catalog's projection (opcModelDescriptors.state.models claude_max or antigravity slice); null model, null effort and empty lists when neither answered, so nothing invents a model id, an effort or a suggestion.,
  // ]
  function phoneLaunchDefaults(runtime) {
    const agy=runtime === 'antigravity';
    const app=state.launchDefaults || null, fromApp=app ? (agy ? app.antigravity || null : app) : null;
    const catalog=globalThis.opcModelDescriptors?.state?.models || null;
    const block=catalog ? (agy ? catalog.antigravity || null : catalog.claude_max || null) : null;
    const models=Array.isArray(fromApp?.models) && fromApp.models.length ? fromApp.models.filter(m=>typeof m === 'string')
      : agy ? (block?.models && typeof block.models === 'object' ? Object.keys(block.models) : [])
        : (Array.isArray(block?.launch_suggestions) ? block.launch_suggestions.map(s=>typeof s === 'string' ? s : s?.id).filter(Boolean) : []);
    const efforts=Array.isArray(fromApp?.efforts) && fromApp.efforts.length ? fromApp.efforts.filter(e=>typeof e === 'string')
      : agy ? (Array.isArray(block?.models?.[block?.launch_default?.model]?.efforts) ? block.models[block.launch_default.model].efforts : [])
        : (Array.isArray(catalog?.efforts?.canonical) ? catalog.efforts.canonical : []);
    return {model:(typeof fromApp?.model === 'string' && fromApp.model) || block?.launch_default?.model || null,
      effort:(typeof fromApp?.effort === 'string' && fromApp.effort) || block?.launch_default?.effort || null,models,efforts};
  }
  // @beacon[
  //   id=opc-pane@applyPhoneNativeChoices,
  //   slice_labels=opc-agents-prompts,
  //   kind=ast,
  //   comment=Populates phone New Manager Claude and Antigravity model suggestions and defaults from the App's /api/claude/launch-defaults read or the live catalog in opcModelDescriptors.state.models (phoneLaunchDefaults); when neither answered the inputs stay freely editable, the suggestion list keeps no invented model and only the typed value is used.,
  // ]
  function applyPhoneNativeChoices(runtime) {
    const modelEl=$('new-model'), effortEl=$('new-effort'), listEl=$('new-models');
    const d=phoneLaunchDefaults(runtime);
    if (listEl && typeof listEl.replaceChildren === 'function') {
      listEl.replaceChildren(...d.models.map(m=>{ const o=element('option',m); o.value=m; return o; }));
    }
    if (modelEl && modelEl.dataset.runtime !== runtime) {
      modelEl.dataset.runtime=runtime; delete modelEl.dataset.chosen;
      if (d.model) modelEl.value=d.model;  // no default: the typed value stays, never a guessed id
    } else if (modelEl && !modelEl.value.trim() && !modelEl.dataset.chosen && d.model) modelEl.value=d.model;
    if (effortEl && effortEl.dataset.runtime !== runtime) {
      effortEl.dataset.runtime=runtime; delete effortEl.dataset.chosen;
      if (d.effort) effortEl.value=d.effort;
    } else if (effortEl && !effortEl.value.trim() && !effortEl.dataset.chosen && d.effort) effortEl.value=d.effort;
    paintModelCatalogHint($('new-form'));
  }
  function newChoice() {
    const rt=newRuntime();
    if (rt === 'opencode') {
      text($('new-choice'), ($('new-agent')?.value || ocLaunch.agent || 'manager')+' · '+(newRef() ? ocName(newRef()) : 'choose a model'));
      return;
    }
    const d=phoneLaunchDefaults(rt);
    text($('new-choice'),($('new-model').value.trim() || d.model || 'type a model')+' · '+($('new-effort').value || d.effort || 'type an effort'));
  }
  // Runtime choice: the native host form fields (Claude or Neon) or the real OpenCode catalog/persona fields, one at a time.
  function showRuntimePanels() {
    const rt=newRuntime(), open=rt === 'opencode';
    $('new-claude-fields').hidden=open; $('new-oc-fields').hidden=!open;
    if (open && !ocLaunch.loaded && !ocLaunch.reading) void loadOcLaunchDefaults();
    else if (!open) applyPhoneNativeChoices(rt);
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
    if (open) composer.openBox('new','new',null);
    else if (composer.state().stack.includes('new')) composer.closeBox('new');
  }
  function renderNewManager() {
    const launching=state.launch?.phase === 'launching' &&
      (state.launch.runtime === 'opencode' ? newRuntime() === 'opencode' : newRuntime() !== 'opencode');
    // Native Claude keeps its original rule: only an in-flight native launch disables Start. An unresolved OC launch
    // holds Start only while the OpenCode runtime is the one shown; switching to Claude is never held by it.
    const ocHeld=state.launch?.runtime === 'opencode' && newRuntime() === 'opencode';
    // Refine and Start share the core's list; a running Refine does not block the Start tap.
    $('new-start').disabled=launching || ocHeld || !composer.state().owner; text($('new-start'),launching ? 'Starting…' : 'Start');
    $('new').dataset.busy=String(!!state.launch); $('chat-more').dataset.busy=String(!!state.launch);  // ＋ pulses inside ⋯, so ⋯ does too
    if ($('sub-send')) { $('sub-send').disabled=state.launch?.phase === 'launching' || !composer.state().owner; text($('sub-send'),state.launch?.phase === 'launching' ? 'Starting…' : 'Send'); }
    for (const which of Object.keys(ADDED)) paintAdded(which);
  }
  // @beacon[
  //   id=opc-pane@phoneSaveNativeLaunch,
  //   slice_labels=opc-pane,
  //   kind=ast,
   //   comment=Persists a native launch's retained UUID opening and opening-send id. This is the accepted launch handoff not an alternate unsent input store; adoption transfers its opening to a real core pill. Reload only watches the same launch and never reads the old launch or draft keys.,
  // ]
  function saveNativeLaunch(launch) {
    try { write(KEYS.launch,JSON.stringify({uuid:launch.uuid,name:launch.name,started:launch.started,phase:launch.phase,
      selectionRevision:launch.selectionRevision,openingSendId:launch.openingSendId,
      ...(launch.runtime === 'antigravity' ? {runtime:'antigravity'} : {}),
      ...(typeof launch.opening === 'string' ? {opening:launch.opening} : {})})); }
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
      state.launchDefaults=d;
      if (!$('new-name').value) {
        $('new-name').value=typeof d.name === 'string' ? d.name : '';
        if ($('new-form')?.dataset) $('new-form').dataset.managerSession=typeof d.managerSession === 'string' ? d.managerSession : '';
      } else if ($('new-form')?.dataset && !$('new-form').dataset.managerSession && typeof d.managerSession === 'string') {
        $('new-form').dataset.managerSession=d.managerSession;
      }
      const defaults=phoneLaunchDefaults(newRuntime());
      if (typeof defaults.model === 'string' && !$('new-model').dataset.chosen) $('new-model').value=defaults.model;
      if (typeof defaults.effort === 'string' && !$('new-effort').dataset.chosen) $('new-effort').value=defaults.effort;
    } catch (e) { if (!$('new-name').value) newStatus('Suggested name unavailable ('+e.message+'); type one, e.g. Manager-Session-183.',true); }
    newChoice();
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Native Start (Claude or Antigravity/Neon) uses the core's captured name runtime model effort typed managerSession and retained UUID. Only positive launch acceptance plus an exact held opening returns acknowledgement to the core; uncertain or failed launches keep the form's words and an immediate refusal also hands its unsent opening to a Sendable main pill without touching the current draft. Existing adoption and selection rules stay. The opening later uses its retained id through the core Send slot.,
  // ]
  async function phoneLaunchManager(given={}) {
    if (state.launch && state.launch.runtime !== 'opencode' && state.launch.phase === 'launching') return false;
    const runtime=given.runtime || newRuntime();
    if (runtime === 'opencode') return phoneLaunchOpenCode(given);
    // A Start tap waits for the catalog's own answer, so the launch reads real defaults or none at all.
    await globalThis.opcModelDescriptors?.ready?.();
    const launchBackend=runtime === 'antigravity' ? 'antigravity' : 'claude';
    const setForm=given.sub ? setSubForm : setNewForm;
    // Free entry: any model the host's own launch rule accepts (a new release needs no phone change).
    const defaults=phoneLaunchDefaults(runtime);
    const name=String(given.name ?? $('new-name').value).trim(),
      model=given.model || $('new-model').value.trim() || defaults.model || '',
      effort=given.effort || $('new-effort').value || defaults.effort || '',
      managerSession=String(('managerSession' in given ? given.managerSession : (given.sub ? $('sub-form') : $('new-form'))?.dataset?.managerSession) || '').trim() || undefined;
    if (!name) { newStatus('Type a name first, e.g. Manager-Session-183.',true); return false; }
    if (!model) { newStatus('Nothing started: no model is typed and the model catalog (/api/app/metadata) answered no launch defaults · type the model and effort, or Retry the catalog in Refine setup.',true); return false; }
    if (!globalThis.crypto?.randomUUID) { newStatus('This browser cannot allocate a session UUID; nothing was launched.',true); return false; }
    $('new-name').blur();
    const launch={uuid:given.sendId || crypto.randomUUID(),runtime:launchBackend,name,model,effort,phase:'launching',started:Date.now(),
      openingSendId:given.openingSendId || crypto.randomUUID(),selectionRevision:state.selectionRevision};
    setForm(false);
    if (state.launch?.opening) {
      openingNotSent(null,state.launch.opening,'another launch took its place');
      delete state.launch.opening; forgetNativeLaunch(state.launch);
    }
    state.launch=launch; renderNewManager();
    const opening=given.opening ?? await newOpening(name);
    if (opening) launch.opening=opening;
    saveNativeLaunch(launch);
    newStatus('Starting '+name+' …'+(state.target ? ' '+state.target.title+' keeps running untouched.' : ''));
    let accepted=false, held=false;
    try {
      const data=await request('/api/claude/launch-manager',{schemaVersion:1,backend:launchBackend,nativeUuid:launch.uuid,name,model,effort,...(managerSession ? {managerSession} : {})},{budget:null,backend:launchBackend});
      if (data.uuid !== launch.uuid || data.executionId !== launchExecutionId(launch)) throw new Error('the launch answered a different session; nothing selected');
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
      held=saved?.uuid === launch.uuid && (!opening || saved?.opening === opening);
    }
    renderNewManager();
    if (launch.phase === 'waiting') { state.nextList=0; await phoneLoadManagers(); }
    return {acknowledged:accepted && held,reason:accepted && held ? null : 'The launch did not acknowledge a held opening; words stay.'};
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchOpenCodeManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=OpenCode Start prepares and executes the captured launch with the core's retained operation id, forwarding any typed managerSession from captureLaunch or the active launch form into begin('launch', ...). Only a created exact receipt and held opening acknowledge the input pill. Failed or uncertain creation leaves its words on the core and an immediate failure or refusal also hands its unsent opening to a Sendable main pill without touching the current draft; query-only adoption later hands the opening and its separate retained Send id to the same page Send slot.,
  // ]
  async function phoneLaunchOpenCode(given={}) {
    // A native launch in flight owns the one launch slot; an OpenCode launch owns it only while still launching. A
    // Claude runtime is free to start even if an OpenCode launch is unresolved (it is never held by that).
    if (state.launch && state.launch.runtime !== 'opencode') return false;
    if (state.launch?.runtime === 'opencode') {
      if (given.sendId && state.launch.operationId === given.sendId && state.launch.record) {
        const record=await ocApi.poll(state.launch.record);
        state.launch.record=record;
        const held=record.receipt?.state==='created' && record.opening===given.opening;
        if (held) void adoptOpenCodeLaunch(record);
        return {acknowledged:held,reason:held ? null : 'Launch creation is not confirmed; words stay.'};
      }
      if (state.launch.phase !== 'launching') void adoptOcLaunched();
      return false;
    }
    if (!ocApi) { newStatus('OpenCode Manager support is not loaded on this page; reload it. Nothing was started.',true); return false; }
    const name=String(given.name ?? $('new-name').value).trim(), agent=given.agent || $('new-agent').value || 'manager',
      ref=given.model === undefined ? newRef() : given.model,
      managerSession=String(('managerSession' in given ? given.managerSession : (given.sub ? $('sub-form') : $('new-form'))?.dataset?.managerSession) || '').trim() || undefined;
    if (!name) { newStatus('Type a name first, e.g. Manager-Session-183.',true); return false; }
    if (!ref) { newStatus('Choose an available model from the catalog first; nothing is started.',true); return false; }
    const setForm=given.sub ? setSubForm : setNewForm;
    $('new-name').blur();
    const launch={runtime:'opencode',name,agent,model:ref,phase:'launching',started:Date.now(),
      selectionRevision:state.selectionRevision,selectionEpoch:state.selectionEpoch,selectionMarker:state.selectionMarker,selected:state.selected,page:state.page,
      operationId:null,nativeId:null,record:null,polling:false};
    setForm(false);
    state.launch=launch; renderNewManager();
    const opening=given.opening ?? await newOpening(name);
    if (opening) launch.opening=opening;
    newStatus('Starting '+name+' · OpenCode · '+agent+' · '+ocName(ref)+'.'+(opening ? ' Its first message goes out once it is selected.' : ' No opening turn is sent.')+(state.target ? ' '+state.target.title+' keeps running untouched.' : ''));
    let pendingLaunch=null;
    try {
      const record=await ocApi.begin('launch',{name,agent,model:ref,...(managerSession ? {managerSession} : {})},{
        page:state.page,selectionRevision:state.selectionRevision,draftRevision:state.draftRevision,selected:state.selected,
        selectionEpoch:state.selectionEpoch,selectionMarker:state.selectionMarker,backend:'opencode',sessionId:null,
        openingSendId:given.openingSendId || crypto.randomUUID(),...(opening ? {opening} : {})},given.sendId);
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
        void adoptOpenCodeLaunch(executed);
        return {acknowledged:held,reason:held ? null : 'The launch did not hold its opening; words stay.'};
      }
      if (['failed','conflict'].includes(executed.receipt?.state)) {
        setForm(true);
        if (launch.opening) openingNotSent(null,launch.opening,'the OpenCode launch failed');
        state.launch=null; renderNewManager();
        newStatus('New Manager not started: '+(executed.receipt?.detail || executed.receipt?.state)+' · nothing changed; your draft and current Manager are kept.',true);
        return false;
      }
      newStatus('Launch intent saved; the same operation is checked for its created receipt — never a second conversation.');
      return {acknowledged:false,reason:'Launch creation is not confirmed; words stay.'};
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
   //   comment=Records a created OpenCode model/thinking once then adopts the exact Manager under the existing selection rules. Cancelled adoption hands its opening to a core pill; accepted adoption queues it through the same core Send slot and retained opening id. The launch holds the opening until that handoff.,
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
    if (state.launch === launch) state.launch=null; renderNewManager(); $('new-name').value=''; if ($('new-form')?.dataset) $('new-form').dataset.managerSession='';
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
   //   comment=Selects a native launch when its row appears under the existing selection rule. Its persisted accepted opening stays through readiness until a core pill owns the retained-id Send. Missing or failed launch and choosing away hand words to another core pill without replacing Dan's current one.,
  // ]
  function adoptLaunched(rows) {
    const launch=state.launch, launchId=launchExecutionId(launch), row=rows.get(launchId);
    if (launch.adopting) return;
    if (state.selectionRevision !== launch.selectionRevision) {
      if (launch.opening) openingNotSent(launchId,launch.opening,'you chose another Manager first');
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
    if (row.lifecycle === 'ended' || ['launch_failed','launch_blocked','exited','setup_failed','setup failed'].includes(row.state)) {
      if (launch.opening) openingNotSent(row.executionId,launch.opening,launch.name+' did not start ('+String(row.state)+')');
      forgetNativeLaunch(launch); state.launch=null; renderNewManager();
      return newStatus(launch.name+' did not start ('+String(row.state)+'). The host’s incidents for it say why; your draft and Manager are unchanged.',true);
    }
    launch.adopting=true; $('new-name').value=''; if ($('new-form')?.dataset) $('new-form').dataset.managerSession='';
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
  async function newOpening(name,added='',include=true) {
    let text='';
    if (include) {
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
    if (open) composer.openBox('sub','sub',null);
    else if (composer.state().stack.includes('sub')) composer.closeBox('sub');
  }
  function subStatus(value, error=false) { notice(value,error,'sub-status'); }
  // @beacon[
  //   id=opc-pane@phoneOpenNewSub,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone sub-session opening keeps the newest-primary naming template, retains remembered Claude names when an App list read fails without declaring the host down, and shares runtime/model/thinking choices. Its reason is a core box with the shared recorder Refine After-break Undo and RA&S; closing cuts before returning to the front box. Start captures the opening and launch choices without reading an old input store; OpenCode/GPT remains available.,
  // ]
  async function phoneOpenNewSub() {
    setMoreMenu(false); setChatMenu(false); setNewForm(false); placeChoices('sub-choices-slot'); setSubForm(true); subStatus(''); showRuntimePanels();
    notice('',false,'new-status');
    // A failed /api/v2/managers read and no Claude chip listed: also use the names this phone last saw.
    const remembered=state.v2LastError && !state.managers.some(t=>backendOf(t) === 'claude') ? rememberedClaudeNames() : [];
    const order=globalThis.opcManagerOrder, names=state.managers.map(managerNames).concat(remembered), next=order?.nextSub?.(names), form=$('sub-form');
    if (!next) {
      text($('sub-title'),'New sub-session'); form.dataset.name=''; form.dataset.managerSession='';
      return subStatus(names.some(n=>order?.parse?.(...n)) ? 'The newest Manager-Session has no letter left after z.' :
        'No numbered Manager-Session in the list yet: nothing to start a sub-session of.',true);
    }
    text($('sub-title'),'Sub-session '+next.id+' of '+next.parent);
    const box=$('sub-text');
    if (form.dataset.name !== next.name || !box.value.trim()) {
      try { box.value=order.opening((await loadFirstMessages()).subSession,next.name); }
      catch (e) { return subStatus('Sub-session first message unavailable: '+e.message,true); }
    }
    form.dataset.name=next.name; form.dataset.managerSession=next.id || '';
    // An OpenCode catalog failure already said so here (newStatus writes this box while it is open): keep it in view.
    if ($('sub-status').dataset.error !== 'true')
      subStatus((remembered.length ? state.v2LastError+' · the number also counts the Managers this phone last saw. ' : '')+
        'Say the reason in its own box (Refine, After --- and RA&S work there as in the text box), choose the runtime, model and thinking, then Send: it starts '+next.name+' with the first message and your reason after it.');
    // Dan dictates the reason into its own box (a page without it: at the end of the first message, as before).
    const words=$('sub-added') || box;
    words.focus(); try { words.setSelectionRange(words.value.length,words.value.length); } catch (_) { /* focus is enough */ }
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchNewSub,
  //   slice_labels=opc-pane,
  //   kind=ast,
   //   comment=Sub-session Send captures the named sub-session editable opening runtime and model at the tap then queues its core reason behind existing chunk and Refine work. The launch acknowledgement alone removes those words once the opening is held. Failed or uncertain launch leaves the same core pill and retained id.,
  // ]
  async function phoneLaunchNewSub() {
    return submitLaunch('sub');
  }
  // ＋ New Manager's Start: the ordinary launch owns the verified hand-off of its captured paragraphs.
  async function phoneLaunchNewBox() {
    return submitLaunch('new');
  }
  // Session-start inputs are ordinary single-text core boxes. The editable first-message
  // template is captured with the launch choices; only the added words go through Refine.
  const ADDED={sub:{what:'the reason',start:'Send',send:'sub-send',status:'sub-status'},new:{what:'your paragraphs',start:'Start',send:'new-start',status:'new-status'}};
  function addedSay(which, value, error=false) { notice(value,error,ADDED[which].status); }
  function setAddedMenu(which, open=null) {
    for (const name of ['more','ras']) {
      const menu=$(which+'-'+name+'-menu'); if (menu) menu.hidden=open !== name;
      $(which+'-'+name)?.setAttribute('aria-expanded',String(open === name));
    }
  }
  function captureLaunch(which) {
    const sub=which==='sub', form=$(sub ? 'sub-form' : 'new-form'), name=String((sub ? form.dataset.name : $('new-name').value) || '').trim(), runtime=newRuntime();
    const managerSession=String(form?.dataset?.managerSession || '').trim() || undefined;
    const template=sub ? $('sub-text').value : null, defaults=runtime === 'opencode' ? null : phoneLaunchDefaults(runtime);
    return {launch:true,title:name,name,sub,runtime,opening:template,defaultOpening:!sub && $('new-opening')?.checked !== false,
      ...(managerSession ? {managerSession} : {}),
      openingSendId:crypto.randomUUID(),manager:capturedManager(),
      ...(runtime==='opencode' ? {agent:$('new-agent').value || 'manager',model:newRef()} :
        {model:$('new-model').value.trim() || defaults?.model || '',effort:$('new-effort').value || defaults?.effort || ''})};
  }
  function submitLaunch(which, {refineFirst=false,afterBreak=false}={}) {
    if (!globalThis.crypto?.randomUUID) {
      const why='This browser cannot allocate a session UUID; nothing was launched.';
      addedSay(which,why,true);
      return Promise.resolve({reason:why});
    }
    if (!composer.state().boxes[which]) composer.openBox(which,which,null);
    const pill=composer.state().shown[which], box=$(which+'-added'), to=captureLaunch(which);
    const out=composer.send(pill,{to,refineFirst,afterBreak,selectionStart:box.selectionStart,selectionEnd:box.selectionEnd});
    if (out.refused) { addedSay(which,out.refused,true);return Promise.resolve({reason:out.refused}); }
    if (!out.state.stack.includes(which)) (which==='sub' ? setSubForm : setNewForm)(false);
    const release=refineFirst ? holdScreenAwake() : ()=>{};
    return waitCorePill(pill).then(result=>{
      const s=composer.state(), failed=s.pills[pill], current=s.pills[s.shown[which]];
      // A refusal can reopen the form while its old pill is still Sending. Once
      // it becomes Failed, show those kept words unless Dan already wrote anew.
      if (result.reason && failed?.phase==='failed' && !$(which+'-form').hidden &&
          current?.id!==pill && current?.phase==='writing' && !current.text && !current.work.length) composer.tapPill(pill);
      return result;
    }).finally(release);
  }
  function paintAddedWarning(which,level=opcRefineResolver.thinkingFor(resolverStorage).thinking) {
    const job=refiningPill(which)?.work[0];
    for (const part of ['refine','after','ras','ras-refine','ras-break'])
      opcRefineCore.thinkingWarning(job ? '' : level,$(which+'-'+part));
  }
  function paintAdded(which) {
    const s=composer.state(), p=s.pills[s.shown[which]], running=refiningPill(which);
    for (const [part,after,label] of [['refine',false,'Refine'],['after',true,'After ---']]) {
      const button=$(which+'-'+part);if (!button) continue;
      const active=running && !!running.work[0].afterBreak === after;
      text(button,active ? 'Cancel' : label);button.disabled=!s.owner;
    }
    const undo=$(which+'-undo');if (undo) {undo.hidden=p?.undo == null;undo.disabled=!s.owner || ['waiting','sending'].includes(p?.phase);text(undo,'Undo Refine');}
    const ras=$(which+'-ras');if (ras) {text(ras,running?.phase==='waiting' ? 'Cancel' : 'RA&S');ras.disabled=!s.owner;}
    paintAddedWarning(which);
  }
  // @beacon[
  //   id=opc-pane@mountLaunchComposers,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Mount reason and New Manager on the one core snapshot recorder and work list. Their existing inline work line also presents the shell's nonblocking snapshot error while a form is open. Closing synchronously hides the form and updates its toggle button's aria-expanded. Launch owners receive captured choices and cleaned words; only held-opening acknowledgement removes input. Close cuts and returns recording to the front box without a private flow store lane or alternate text.,
  // ]
  function mountLaunchComposers() {
    for (const which of Object.keys(ADDED)) {
      const box=$(which+'-added');if (!box) continue;
      const controls=opcComposerView.controls(document), status=element('div',undefined,'opc-structure-text');
      box.after(controls.node,status);
      opcComposerView.mount({composer,box:which,textarea:box,...controls,status,
        statusText:(s,p)=>{
          const error=composer.storageError();status.dataset.error=String(!!error);
          return error ? 'Composer words remain on this page, but could not be saved for reload: '+error : p ? composer.status(p.id) : '';
        },
        notice:(message,error)=>addedSay(which,message,error)});
      let micBaseTitle=null, micTitled=null;
      composer.subscribe(()=>{
        const current=controls.microphone.title ?? '';
        const base=current === micTitled ? micBaseTitle : current;
        micBaseTitle=base; micTitled=base+' · ElevenLabs Scribe';
        controls.microphone.title=micTitled;
      });
      const refine=after=>{
        setAddedMenu(which);
        const running=refiningPill(which);
        const out=running ? composer.cancelRefine(running.id) : composer.refine(composer.state().shown[which],{
          selectionStart:box.selectionStart,selectionEnd:box.selectionEnd,afterBreak:after});
        if (out.refused) addedSay(which,out.refused,true);
      };
      for (const part of ['refine','after','more','ras','ras-refine','ras-break','paste','undo'])
        $(which+'-'+part)?.addEventListener('pointerdown',event=>event.preventDefault());
      $(which+'-refine').addEventListener('click',()=>refine(false));
      $(which+'-after').addEventListener('click',()=>refine(true));
      $(which+'-more').addEventListener('click',()=>setAddedMenu(which,$(which+'-more-menu').hidden ? 'more' : null));
      $(which+'-ras').addEventListener('click',()=>refiningPill(which)?.phase==='waiting' ? refine(false) : setAddedMenu(which,$(which+'-ras-menu').hidden ? 'ras' : null));
      for (const [part,afterBreak] of [['ras-refine',false],['ras-break',true]])
        $(which+'-'+part).addEventListener('click',()=>{setAddedMenu(which);void submitLaunch(which,{refineFirst:true,afterBreak});});
      $(which+'-undo').addEventListener('click',()=>{setAddedMenu(which);composer.undo(composer.state().shown[which]);});
      $(which+'-paste').addEventListener('click',()=>{
        const pasted=phonePaste({box,say:(message,error)=>addedSay(which,message,error)});setAddedMenu(which);
        return pasted.then(()=>composer.type(composer.state().shown[which],box.value));
      });
      document.addEventListener('pointerdown',event=>{
        if (!event.target.closest?.('#m-'+which+'-more, #m-'+which+'-more-menu, #m-'+which+'-ras, #m-'+which+'-ras-menu')) setAddedMenu(which);
      },true);
    }
    composer.subscribe(s=>{
      for (const which of Object.keys(ADDED)) {
        const form=$(which+'-form');
        if (form && !form.hidden && !s.stack.includes(which)) {
          form.hidden=true;
          $(which==='sub' ? 'new-sub' : 'new')?.setAttribute('aria-expanded','false');
        }
        paintAdded(which);
      }
    });
  }
  function openingNotSent(id,text,why,error=true,label='First message not sent') {
    const staged=receiveMainPill(text,null);
    notice(label+': '+why+' · its words are on the '+composer.state().pills[staged.id].color+' pill. Your box is untouched.',error);
  }
  async function postOpening(t,text,launch=null) {
    const staged=receiveMainPill(text,t,{send:true,sendId:launch?.openingSendId || null});
    if (launch) forgetNativeLaunch(launch);
    return staged.outcome;
  }
  async function phoneSendOpeningOpenCode(sid,text,launchRecord=null) {
    try {
      const t=state.target;
      if (state.selected!==sid || !ocReady(t) || t.sessionId!==sid)
        return openingNotSent(sid,text,'the new Manager was not the Send target');
      const staged=receiveMainPill(text,t,{send:true,sendId:launchRecord?.openingSendId || null});
      if (launchRecord) ocApi.save({...launchRecord,handledLaunch:true});
      return await staged.outcome;
    } finally { if (launchRecord) ocApi.save({...launchRecord,handledLaunch:true}); }
  }
  // @beacon[
  //   id=opc-pane@phoneSendOpening,
  //   slice_labels=opc-pane,
  //   kind=ast,
   //   comment=The accepted launch owns its opening through the existing native-readiness watch. Readiness hands it to a real core pill with its retained opening id and one Send slot. Choosing away refusal or existing watch expiry returns a core pill without replacing the text in front. No browser Send journal is used.,
  // ]
  async function phoneSendOpening(executionId, text, launch=null) {
    try {
    let started=Date.now();
    for (;;) {
      if (launch && !launch.opening) return; // selecting away already handed it back
      if (state.selected !== executionId) return openingNotSent(executionId,text,'you chose another Manager first');
      let t=state.target;
      if (t && isHost(t) && t.executionId === executionId && !registered(t)) {
        t=await ensureHostAuthority(executionId,{force:true}).catch(()=>t);
      }
      if (registered(t) && t.executionId === executionId && !state.sending) {
        try {
          const data=envelope(await request('/api/claude/state?'+query(t),undefined,{backend:backendOf(t)}),t);
          if (state.selected === executionId && !state.sending) {
            if (data.lifecycle === 'ended' || ['launch_failed','launch_blocked','exited','setup_failed','setup failed'].includes(data.liveState?.state))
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
    if (!t || (!isHost(t) && !ocReady(t))) return paint(null,'Choose a validated Manager: Refine reads its conversation as context.');
    if (backendOf(t) === 'opencode' && !ocReady(t)) return paint(null,'This OpenCode Manager is not validated yet; close and open this view to read again.');
    paint(null,'Reading this Manager’s context…');
    try { paint(await refineContext({...t},revision)); }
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
  //   slice_labels=opc-pane,opc-v2-toggle,
  //   kind=ast,
  //   comment=Context view reads Claude/Neon Manager occupancy directly from /api/v2/managers (zero /api/claude/events fan-out) and refreshes OpenCode Manager meters via GET /api/opencode/manager?id= on its 10 s cadence.,
  // ]
  async function phoneReadContexts() {
    const now=Date.now();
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
  //   slice_labels=opc-pane,opc-neon-usage,
  //   kind=ast,
  //   comment=Poll the shared usage route for Claude banked resets, strip shading and the cached Neon batch every 15 s in Context or 90 s in Chat; viewed GPT quota stays with its own controller and explicit refresh uses the existing server cache policy.,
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
  //   slice_labels=opc-pane,opc-neon-usage,
  //   kind=ast,
  //   comment=Phone Context composes Manager meters, active-Claude banked resets, each provider controller's own viewed-account quota and the read-only Neon room-left rows from the same cached default usage reading. The default poll never paints GPT quota plan or banked labels. Stale or failed-current readings have a boxed 18px orange foot, and stale banked resets are boxed orange above their grants. No selection or native action.,
  // ]
  function renderContext() {
    if (state.view !== 'context') return;
    fillMeters($('context-managers'),contextRows().map(managerMeter));
    const ocSection=$('context-opencode'); if (ocSection) fillMeters(ocSection,ocContextRows().map(ocManagerMeter));
    const u=state.usage, now=u ? u.now+(Date.now()-u.receivedAt)/1000 : Date.now()/1000;
    const neonSection=$('neon');
    if (neonSection) fillMeters(neonSection, window.OCAccounts?.neonRows ? window.OCAccounts.neonRows(u?.neon,now) :
      [noteNode('Neon: unknown — this page has no Neon renderer; reload the App.')]);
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
  // Outside Chat the composer still talks to the selected Manager: OpenCode keeps its own modest witness read;
  // Claude and Neon Managers get live state & context from /api/v2/managers and mint :9911 authority on demand.
  const OBSERVE_AWAY_MS=3000;
  function observeAway() {
    if (!state.target || isHost(state.target)) return;
    if (Date.now() < state.observeNext) return;
    state.observeNext=Date.now()+OBSERVE_AWAY_MS; void observeState();
  }
  // @beacon[
  //   id=opc-host-callers@phoneManager.poll,
  //   slice_labels=opc-host-callers,opc-v2-toggle,
  //   kind=ast,
  //   comment=Phone poll clock: refreshes #m-managers from GET /api/v2/managers (5 s cadence, zero /api/claude/sessions or /api/opencode/programs loops), polls pending control receipts and open #m-tune sheet, refreshes usage/context meters, and observes OpenCode Manager witness; V2 Conversation and Rounds run their own direct-mount pollers.,
  // ]
  async function poll() {
    if (state.pollBusy) return;
    state.pollBusy=true;
    try {
      if (state.view === 'programs' || state.view === 'glimpse' || state.view === 'running') {
        if (Date.now() >= state.nextList) void phoneLoadManagers();
        pollControls(); observeAway(); return;
      }
      if (Date.now() >= state.nextList) await phoneLoadManagers();
      pollControls(); if (state.tune) void readTune();
      if (state.view === 'context') { void phoneReadContexts(); void phoneReadUsage(); renderContext(); observeAway(); return; }
      if (Date.now() >= state.stripUsageNext) { state.stripUsageNext=Date.now()+STRIP_USAGE_MS; void phoneReadUsage(); }
      if (state.target && backendOf(state.target) === 'opencode') await observeState();
    } finally { state.pollBusy=false; }
  }
  const PHONE_VIEWS=['chat','programs','running','context','glimpse'];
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
    if(!source.getAttribute('src'))source.src=globalThis.opcSource?.frameUrl?.('/sessions?embedded=1') ?? '/sessions?embedded=1';
    phoneRunningPane?.tick(true);
  }
  // The composer (and Refine setup below it) stays under every view; body[data-view] lets the keyboard shell lay out as Chat's
  // or as the dock (m.css). Switching to another view lowers the keyboard, whichever view it goes to (Wispr keeps listening;
  // ⌨ brings it back); Chat asked for while it is already showing (Read ›, Show in conversation) keeps it, as before.
  // Programs stays mounted: tell its shared fold owner when it leaves/returns, never refold it here.
  // @beacon[
  //   id=opc-pane@showPhoneView,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=The phone view switch preserves Manager draft and existing keyboard controls; lazy View loads and every hide or show notify the shared shown seam using current state even on late load. Programs and Running keep their owners and no phone-specific refresh observer or renderer is added.,
  // ]
  function showPhoneView(view) {
    if (!PHONE_VIEWS.includes(view)) view='chat';
    stripLog?.record('view-request:'+view);
    setMaximized(null); setMoreMenu(false); setChatMenu(false); closeTune(); setRounds(false);
    if (view !== state.view) $('draft').blur();
    state.view=view; document.body.dataset.view=view;
    $('chat-view').hidden=view !== 'chat'; $('programs').hidden=view !== 'programs'; $('context').hidden=view !== 'context';
    $('glimpse').hidden=view !== 'glimpse'; $('running').hidden=view !== 'running';
    for (const name of PHONE_VIEWS) $('view-'+name)?.setAttribute('aria-pressed',String(view === name));
    $('view-'+view)?.scrollIntoView?.({block:'nearest',inline:'nearest'});
    v2ConvCtrl?.setVisible?.(view === 'chat');
    renderTarget(); state.observeNext=0;
    if (view === 'programs') {
      const frame=$('programs-frame'); if (!frame.getAttribute('src')) frame.src=globalThis.opcSource?.frameUrl?.('/m-programs.html') ?? '/m-programs.html';
      syncProgramManager();
    } else if (view === 'running') {
      mountPhoneRunning();
    } else if (view === 'glimpse') {
      const frame=$('glimpse-frame');
      if (!frame._opcRefreshVisibility) {
        frame._opcRefreshVisibility=true;
        frame.addEventListener('load',()=>{try{frame.contentWindow?.opcGlimpseView?.shown?.(state.view==='glimpse');}catch(_){/* report navigation */}});
      }
      if (!frame.getAttribute('src')) frame.src=globalThis.opcSource?.frameUrl?.('/glimpse.html') ?? '/glimpse.html';
    } else if (view === 'context') {
      state.contextNext.clear(); state.ocContextNext.clear(); state.nextList=0; renderContext(); void phoneReadUsage(); void window.OCAccounts?.get($('account'))?.refresh(false);
      void window.OCChatGPTAccounts?.get($('chatgpt-account'))?.refresh(); void poll();
    } else { state.nextList=0; void poll(); }
    try { $('glimpse-frame').contentWindow?.opcGlimpseView?.shown?.(view==='glimpse'); } catch (_) { /* lazy frame or report */ }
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
    const strip=$('thumb'), box=$('draft'), view=$('scroll'), convFallback=$('conversation');
    const convBox=()=>v2ConvCtrl?.viewport || convFallback;
    const turnsBox=()=>v2ConvCtrl?.turnsList || $('messages');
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
      const cNode=convBox(), c=cNode.getBoundingClientRect(), s=screenNow(), f=shell ? $('page').getBoundingClientRect() : s, top=c.top+cNode.clientTop;
      return {top:Math.max(top,s.top,f.top),bottom:Math.min(top+cNode.clientHeight,s.bottom,f.bottom)};
    }
    // The line at the top of that part (1 px in): the innermost block there, and how far down that block it is.
    function readingLine(following=state.follow) {
      if (following || state.view !== 'chat') return null;
      const part=seenPart(), y=part.top+1;
      if (!(part.bottom > part.top)) return null;
      const list=turnsBox();
      const row=[...(list?.children || [])].find(n=>n.getBoundingClientRect().bottom > y); if (!row) return null;
      let node=row;  // the innermost block on that line (a deeper block comes later in document order)
      for (const n of row.querySelectorAll('p,li,pre,table,blockquote,h1,h2,h3,h4,h5,h6,summary,.v2-turn-head,.m-head')) {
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
      const cNode=convBox(), at=cNode.scrollTop; cNode.scrollTop=at+move;
      if (cNode.scrollTop !== at) stripLog?.record('hold:'+Math.round(cNode.scrollTop-at));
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
      if (shell && event.target.closest?.('#m-composer button, #m-composer a, #m-views button, #m-latest, #m-rounds, #m-messages .v2-mark-btn, #m-messages .v2-read-btn, #m-messages .v2-reply-btn, #m-messages .m-reply, #m-messages .m-star, #m-messages .m-read')) {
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
    for (const node of [$('composer'),$('views'),$('latest'),$('rounds'),$('messages')].filter(Boolean)) node.addEventListener('pointercancel',letGo);
    function stripScroll(delta) {
      let want=delta+carry, open=false, convMoved=false; carry=0;
      const cNode=convBox(), chat=chatAt(), stages=want > 0 ? [[view,chat],[cNode,room(cNode)],[view,room(view)]] : [[view,chat],[cNode,0],[view,0]];
      for (const [node,limit] of stages) {
        const at=node.scrollTop, left=limit-at;
        if (left*want <= 0 || Math.abs(left) < .5) continue;  // nothing left this way in this part
        const whole=Math.abs(want) >= Math.abs(left);
        node.scrollTop=whole ? limit : at+want;
        const got=node.scrollTop-at;
        open=true; convMoved=convMoved || (node === cNode && got !== 0); want-=got;
        if (!whole) { carry=want; break; }
      }
      if (convMoved) {
        v2ConvCtrl?.setFollow?.(room(cNode)-cNode.scrollTop < (state.stripDriving ? 2 : 32));
        state.stripConvAt=cNode.scrollTop;
      }
      home=Math.abs(view.scrollTop-homeAt()) < 2;
      return open;
    }
    // How far a scroll toward the bottom still is from home (0 at or past it).
    function untilHome() {
      const cNode=convBox(), at=view.scrollTop, end=homeAt(), chat=chatAt();
      return at >= end-.5 ? 0 : Math.max(0,chat-at)+room(cNode)-cNode.scrollTop+end-Math.max(at,chat);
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
    convFallback.addEventListener('touchstart',letLineGo,{passive:true}); view.addEventListener('touchmove',letLineGo,{passive:true}); convFallback.addEventListener('keydown',letLineGo);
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
      const cNode=convBox();
      if (state.follow && cNode && room(cNode)-cNode.scrollTop > .5) cNode.scrollTop=cNode.scrollHeight;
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
    const keepResize=typeof ResizeObserver === 'function' ? new ResizeObserver(fit) : null;
    if (keepResize) { keepResize.observe(view); keepResize.observe($('composer')); keepResize.observe(convFallback); keepResize.observe(box); }
    const WIDTH_STILL_MS=500;
    let line=null, pageWidth=document.documentElement.clientWidth, patchHold=null;
    function widthChanged() {
      const cNode=convBox(), width=document.documentElement.clientWidth;
      if (width === pageWidth || !cNode?.clientWidth) return false;
      pageWidth=width;
      if (!state.follow && !drag && !glide && performance.now()-state.scrollMoved >= WIDTH_STILL_MS && (hold ||= line)) {
        line=hold; keepReading();
        state.stripConvAt=cNode.scrollTop; state.scrollIntent=-3000;
        stripLog?.record('width-hold',undefined,{width,top:cNode.scrollTop});
      }
      return true;
    }
    const turnedResize=typeof ResizeObserver === 'function' ? new ResizeObserver(widthChanged) : null;
    if (turnedResize) { turnedResize.observe(document.documentElement); turnedResize.observe(convFallback); }
    const attachedViewports=new WeakSet();
    function attachViewport(vp) {
      if (!vp || attachedViewports.has(vp)) return;
      attachedViewports.add(vp);
      vp.addEventListener('touchstart',letLineGo,{passive:true});
      vp.addEventListener('keydown',letLineGo);
      vp.addEventListener('scroll',()=>{ state.scrollMoved=performance.now(); if (!widthChanged()) line=hold || readingLine(false) || line; },{passive:true});
      keepResize?.observe(vp);
      turnedResize?.observe(vp);
    }
    attachViewport(convFallback);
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
      attachViewport,
      beforePatch:()=>{ patchHold=state.follow ? null : readingLine(false); },
      afterPatch:follow=>{
        const cNode=convBox();
        if (follow && cNode) { cNode.scrollTop=cNode.scrollHeight; state.stripConvAt=cNode.scrollTop; }
        else if (patchHold && patchHold.node.isConnected) { const prev=hold; hold=patchHold; keepReading(); hold=prev; }
        patchHold=null;
      },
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
      const now=performance.now(), vv=window.visualViewport, view=$('scroll'), conv=v2ConvCtrl?.viewport || $('conversation'), box=$('draft');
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
  //   comment=Opens a stable snapshot of core event facts and the existing thumb-strip geometry. Copy starts inside its click and reports Copying then Copied size or manual selection. Full log uses that complete captured snapshot rather than an absent legacy Finish report. No action writes to a message pill.,
  // ]
  function phoneStripDiagnostics() {
    setMoreMenu(false);
    startStripLog();
    const report={text:JSON.stringify(composer.diagnostics(),null,2)+'\n\n'+stripLog.text(),trace:composer.diagnostics()};
    report.full=report.text;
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
  //   comment=Independent text box/chat/programs maximize toggles reuse mounted DOM over the visual viewport without moving the reader; maximized Chat, Programs and View's image lightbox cover the composer, and the text box's maximize works from every view.,
  // ]
  function setMaximized(kind) {
    const previous=state.maximized;
    if (kind && !previous) state.normalScroll=window.scrollY;
    state.maximized=kind; document.body.classList.toggle('m-maximized',!!kind); document.body.dataset.maximized=kind || '';
    const panels={draft:'composer',chat:'chat',programs:'programs'}, names={draft:'text box',chat:'chat',programs:'programs'};
    for (const name of Object.keys(panels)) {
      const on=name === kind, button=$(name+'-max'), label=on ? 'Restore the normal view' : 'Maximize '+names[name];
      if (!button || !$(panels[name])) continue;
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
      if (state.follow) { const n=v2ConvCtrl?.viewport || $('conversation'); if (n) n.scrollTop=n.scrollHeight; }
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
  //   id=opc-pane@phoneStarred,
  //   slice_labels=opc-pane,opc-v2-rounds,
  //   kind=ast,
  //   comment=Opens the unified V2 Rounds & Starred bottom sheet (#m-rounds) at the requested scope (All by default, or This conversation); replaces the retired #m-starred tab.,
  // ]
  function phoneStarred(scope=null) {
    setMoreMenu(false);
    setRounds(true,scope === 'conversation' ? 'conversation' : 'all');
    return true;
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
    for (const action of ['paste','refine-menu','refine','refine-break','ras-refine','ras-break','structure-pass','structure-send','draft-max','more','interrupt','refine-view','teams','strip-log','rounds-pill','rounds','stars-open','older-move'])
      $(action)?.addEventListener('pointerdown',keepKeyboard);
    $('messages').addEventListener('pointerdown',event=>{ if (event.target.closest?.('.v2-mark-btn, .v2-read-btn, .v2-reply-btn, .m-star, .m-read, .m-reply')) keepKeyboard(event); });
    // A Manager pick while typing keeps the same live keyboard and range;
    // selection still belongs to the chip's existing click and hold handlers.
    $('managers').addEventListener('pointerdown',event=>{ if (event.target.closest?.('.m-manager')) keepKeyboard(event); });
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
   //   comment=Start main reason New Manager and shared Reply on one composer recorder and Send slot. Reply's host delivers its own core submission directly rather than staging another main pill. Only selection control and accepted-launch metadata restore outside the core; retired word stores are untouched. Conversation and keyboard owners stay unchanged.,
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
    } catch (e) { notice('Phone selection preferences unavailable: '+e.message,true); }
    $('drafts').hidden=false;
    mountMainComposer();
    restoreControls(); restoreOpenCodeLaunch(); restoreNativeLaunch(); showSetup(); fitDraft(); setMaximized(null);
    compactDraft.addEventListener('change',fitDraft);
    if (new URLSearchParams(location.search).get('thumbdebug') === '1') startStripLog();
    wirePasteSelection();
    $('paste').addEventListener('click',()=>{const pasting=phonePaste(); setMoreMenu(false); return pasting;}); // the clipboard read starts first
    for (const key of Object.keys(EXTRAS)) $(key+'-toggle').addEventListener('click',()=>setExtra($(EXTRAS[key]).hidden ? key : null));
    $('original-copy').addEventListener('click',()=>void copyOriginal());
    for (const view of PHONE_VIEWS) $('view-'+view).addEventListener('click',()=>showPhoneView(view));
    $('usage-refresh').addEventListener('click',()=>void phoneReadUsage(true));
    for (const kind of ['draft','chat','programs']) $(kind+'-max')?.addEventListener('click',()=>setMaximized(state.maximized === kind ? null : kind));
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
    // The one composer view mounted above owns the recorder, final structure job
    // and Cancel send presentation; no per-draft lane or recorder is mounted here.
    // The target chip (renderTarget): Chat, or, in Chat while another session is viewed, the selected Manager's own conversation.
    $('target').addEventListener('click',()=>{ if (state.view !== 'chat') showPhoneView('chat'); else if (state.viewing) void leaveViewer(); });
    thumbStrip=wireThumbStrip();  // the combined view's equivalent: the keyboard shell and its strip while the text box has focus
    wirePhoneV2Direct();  // direct-mount shared V2 Conversation (#m-messages) and unified Rounds+Starred (#m-rounds-host), zero iframes
    wireTapOnLift();  // Refine…, ⋯ and Send act on a touch's lift, before the shell can come or go under the finger
    // ⋯ → Strip diagnostics, or /m?thumbdebug=1 recording from the start.
    $('strip-log').addEventListener('click',()=>void phoneStripDiagnostics());
    window.visualViewport?.addEventListener('resize',updatePhoneViewport); window.visualViewport?.addEventListener('scroll',updatePhoneViewport);
    window.addEventListener('resize',updatePhoneViewport); updatePhoneViewport();
    // Refine… (setRefineMenu) opens its six choices; while a Refine runs on this draft it reads Cancel and the tap cancels it,
    // as each Refine button's did. A choice closes the menu first (capture), then runs: Refine and After --- as their
    // buttons did; the then Send ones held as Send is (Send's hold), one lease across the Refine or the pass and the Send.
    const refineNow=paneActivity('refine',()=>phoneRefine());
    $('refine-menu').addEventListener('click',()=>refiningPill() ? void refineNow() : setRefineMenu($('refine-choices').hidden));
    $('refine-choices').addEventListener('click',()=>setRefineMenu(false),true);
    $('refine').addEventListener('click',refineNow);
    $('refine-break').addEventListener('click',paneActivity('refine',()=>phoneRefine('break'))); $('send').addEventListener('click',paneActivity('send',()=>phoneSend()));
    const rasChain=paneActivity('send',phoneRefineAndSend);
    for (const [id,mode] of [['ras-refine','refine'],['ras-break','break']])
      $(id).addEventListener('click',()=>{ if (!$(id).disabled) return rasChain(mode); });
    $('structure-pass').addEventListener('click',()=>coreStructure());
    $('structure-send').addEventListener('click',()=>coreStructure(true));
    $('more').addEventListener('click',()=>setMoreMenu($('more-menu').hidden));
    // ⋯ → ★ Rounds & Starred opens the unified V2 Rounds+Starred bottom sheet at All scope.
    $('stars-open')?.addEventListener('click',()=>phoneStarred('all'));
    // The Edit Note window (note-editor.js; the Programs frame and V2 Conversation/Rounds open it here).
    globalThis.opcNoteEditor?.configure({sheet:true,setup:'Chat → Refine setup (under the text box)',awake:holdScreenAwake,
      notify:(text,error)=>notice(text,error)});
    globalThis.opcMarksNote=(text,error)=>notice(text,error);
    // Reply owns pills on this same page core. Its adapter goes directly to delivery:
    // no main-pill staging behind the Send slot, and its turn marker reopens kept words.
    globalThis.opcReply?.configure({sheet:true,setup:'Chat → Refine setup (under the text box)',prefix:NS+'replies:',host:{
      target:()=>{ const t=state.target; if (!t) return null; const id=mid(t); return {session:OC_SID.test(id || '') ? 'opencode:'+id : 'claude:'+id,name:t.title || 'the Manager'}; },
      origin:()=>state.target ? {...state.target} : null,
      managerPair(session) {
        const row=state.managers[0], here=state.managers.find(t=>selectionToken(mid(t)) === session) ||
          (selectionToken(mid(state.target)) === session ? state.target : null);
        const choice=t=>({session:selectionToken(mid(t)),names:managerNames(t),row:t});
        return here && row ? {here:choice(here),current:choice(row)} : null;
      },
      async managerOrigin(row) {
        if (backendOf(row) !== 'opencode') {
          if (!registered(row) && row?.executionId) {
            const bound=await ensureHostAuthority(row.executionId,{force:true});
            if (bound) return {...bound,scope:'main'};
          }
          return {...row,scope:'main'};
        }
        const data=await ocApi.validate(mid(row));
        return {...row,...data.target};
      },
      deliver:paneActivity('send',delivery.send)}});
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
    mountLaunchComposers();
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
    // The catalog may settle after this page's first paint: repaint the thinking warnings, the Refine setup
    // model suggestion and the New Manager suggestion list (the stored key and any typed text stay untouched).
    globalThis.opcModelDescriptors?.subscribe?.(()=>{
      paintThinking();
      if ($('setup') && !$('setup').hidden) {
        paintProviderChoices();
        const p=provider(); $('provider').value=p || '';
        if (document.activeElement !== $('model')) $('model').value=model(p) || '';
        paintModelCatalogHint($('setup'));
      }
      if (newRuntime() !== 'opencode' && $('new-model')) applyPhoneNativeChoices(newRuntime());
    });
    $('thinking').addEventListener('change',()=>{saveSetting(opcRefineResolver.KEYS.think,$('thinking').value);opcRefineCore.thinkingChanged();});
    $('no-context').addEventListener('change',()=>{
      saveSetting(KEYS.noContext,$('no-context').checked ? 'true' : 'false');
      for (const p of Object.values(composer.state().pills))
        if (p.box==='main' && ['refine','chunk'].includes(p.work[0]?.kind) && ['running','cleaning'].includes(p.work[0]?.stage)) composer.cancelRefine(p.id);
    });
    // The Rounds pill and maximized draft pill open the unified V2 Rounds & Starred bottom sheet (#m-rounds).
    for (const id of ['latest','rounds-pill']) $(id)?.addEventListener('click',()=>setRounds(true));
    for (const id of ['rounds-close','rounds-backdrop']) $(id)?.addEventListener('click',()=>setRounds(false));
    $('first')?.addEventListener('click',()=>void phoneFirst());
    // Only the Programs view (the same-origin sidebar frame) opens a session here.
    window.addEventListener('message',event=>{
      if (event.source !== $('programs-frame').contentWindow || event.origin !== window.origin) return;
      phoneOpenSession(event.data);
    });
    document.addEventListener('visibilitychange',()=>{
      phoneRunningPane?.tick();
      if (!document.hidden) { state.nextList=0; void poll(); v2ConvCtrl?.refresh?.(true); }
    });
    setInterval(()=>{if (!document.hidden) { refreshToolRunning(); void phoneOpenCodeActivity(); poll(); renderOlder(); }},1000);
    await poll();
  }
  registerPhoneComposers();
  composer.subscribe(()=>composerProblem(null,mainPill(),'paint'));
  return {start:phoneStart,loadManagers:phoneLoadManagers,selectManager,bindManager,ensureHostAuthority,readChat:()=>v2ConvCtrl?.refresh?.(true),observeState,
    paste:phonePaste,refine:paneActivity('refine',()=>phoneRefine()),refineBreak:paneActivity('refine',()=>phoneRefine('break')),send:paneActivity('send',()=>phoneSend()),refineSend:paneActivity('send',phoneRefineAndSend),interrupt:paneActivity('control',phoneInterrupt),recheck:phoneRecheck,refineView:phoneRefineView,closeRefineView,poll,showView:showPhoneView,
    readContexts:phoneReadContexts,readUsage:phoneReadUsage,quotaShade,openNewManager:phoneOpenNewManager,launchManager:paneActivity('launch',phoneLaunchNewBox),openNewSub:phoneOpenNewSub,launchNewSub:paneActivity('launch',phoneLaunchNewSub),first:phoneFirst,latest:phoneLatest,
    openSession:phoneOpenSession,openInView:phoneOpenInView,programPosition:phoneProgramPosition,revealSession:phoneRevealSession,turnAt,showTurn:phoneShowTurn,rounds:setRounds,
    openCodeActivity:phoneOpenCodeActivity,leaveViewer,openTune:phoneOpenTune,closeTune,applyTune:paneActivity('control',phoneApplyTune),readTune,pollControls,maximize:setMaximized,viewImmersive:phoneViewImmersive,viewMaximized:phoneViewMaximized,programCards:phoneProgramCards,state,
    starred:phoneStarred,showItem:phoneShowItem,conversationKey,pillUnread,
    v2Direct:()=>({marks:v2MarksClient,conv:v2ConvCtrl,rounds:v2RoundsCtrl}),
    // Pure rules for the targeted Node checks: backend identity, V2 manager mapping, and control evidence.
    rules:{backendOf,mid,ocTarget,ocControlNote,ocControlSettled,ocPendingControl,ocTuneChange,noContext,createdMs,managerOrder,managerNames,viewerSession,recordedManager,managerChat,v2ManagerRow,v2CanonicalId,v2SubjectToItemKey,phoneDiagnosticReport}};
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
