/* Read-only live/history viewer. One editor/target receiver and one server mailbox remain authoritative. */
(() => {
  'use strict';
  const {createConversation,DEFAULT_LIMITS}=globalThis.opcConversation;
  const {projectEvent}=globalThis.opcConversationRow;
  // Sidebar: host summaries are paged independently of on-demand native history. Each group lists
  // GROUP_PAGE sessions at a time behind its own "show more"; optional row details are viewport-only.
  const GROUP_PAGE = 30;
  // Conversation: ▲/▼ clicks queue up to NAV_QUEUE moves;
  // scrolling within EDGE_PX of either end loads the next batch that way.
  const NAV_QUEUE = 20, EDGE_PX = 160;
  // Program tree: PROGRAM_PAGE programs per home group behind "show more" (favorites unpaged); expander choices (program,
  // Conductor, seat) persist by stable key; OpenCode program rows refresh every OC_POLL_MS on their own.
  const PROGRAM_PAGE = 12, LINEAGE_OPEN = 'pane_lineage_open', LINEAGE_OPEN_MAX = 1000, OC_POLL_MS = 15000, CALL_TURNS = 32;
  // The programs whose heading auto toggle is on (autoFold), remembered in this browser.
  const PROGRAM_AUTO = 'pane_program_auto', PROGRAM_AUTO_MAX = 200;
  // A short trip out of Programs keeps its folds; ten continuous minutes off screen starts fresh.
  const PROGRAMS_AWAY_MS = 10 * 60 * 1000;
  // Busy/tool evidence must not wait for the full inventory's background scan.
  const OC_ACTIVITY_MS = 2000, OC_EVIDENCE_MS = 15000;
  // A selected, server-validated OpenCode Manager refreshes its own readback (activity, model, context) on this lane.
  const OC_MANAGER_MS = 2000;
  // A row's glance (💬, either backend) is read when it opens, then again every GLANCE_POLL_MS while it stays open (at
  // most GLANCE_POLL_MAX open glances, one read at a time); never as part of the list's own reads.
  const GLANCE_POLL_MS = 5000, GLANCE_POLL_MAX = 8, CLAUDE_UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
  // A 📦 History session key (history_archive.SESSION_KEY): a Claude session or subagent, or an OpenCode ses_ id.
  const HISTORY_KEY = /^(?:claude:cc-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:\/agent-[A-Za-z0-9_-]{1,256})?|antigravity:agy-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|opencode:ses_[A-Za-z0-9]{8,64})$/;
  const SIDEBAR_SECTIONS = 'pane_sidebar_sections';
  // Sealing from the app: the finished seal entries this browser has already seen (never twice, across reloads), newest
  // kept; no seal ever toasts (the row's 🔒 is the feedback); trims start 7 days after a seal.
  const SEAL_SEEN = 'pane_seal_seen', SEAL_SEEN_MAX = 400, SEAL_TRIM_MS = 7 * 86400000;
  // A finished seal entry whose reply says it sealed: the seal ⋯ Unseal undoes, its cleared ★ included.
  const SEAL_UNDOABLE = new Set(['sealed', 'resealed', 'finished']);
  // The Show menu's sealing entries (live list; 📦 History keeps only its read-only 🔒 Sealed).
  const SEAL_FILTERS = Object.freeze({'seal:unfinished': '⏳ Not finished', 'seal:finished': '🔓 Finished, not sealed', 'seal:sealed': '🔒 Sealed'});
  // Phone Programs only: the pinned Manager family shown in full ('true') instead of folded to one line (the default).
  const PINNED_OPEN = 'pane_sidebar_pinned_open';
  // Desktop Programs: reclaim header space without changing the list or the editor-owned forms.
  const COMPACT_HEADER = 'pane_sidebar_compact_header';
  // "Open in CodeNomad": the request's state is read every FOCUS_POLL_MS until it is done, failed or expired.
  const FOCUS_POLL_MS = 700, FOCUS_FINAL = ['done','failed','expired','superseded'];
  // The session list's width (percent of the page), dragged on its divider and remembered in this browser.
  const SIDE_WIDTH = 'pane_sidebar_width', SIDE_DEFAULT = 34, SIDE_MIN = 16, SIDE_MAX = 70;
  // The page's column dividers (sideDivider): the session list's width, and Rounds/Starred/View measured from the right.
  const COLUMNS = Object.freeze({side: {divider: 'sessions-divider', property: '--side-width', key: SIDE_WIDTH, initial: SIDE_DEFAULT, min: SIDE_MIN, max: SIDE_MAX, state: 'sideWidth'},
    view: {divider: 'view-divider', property: '--view-width', key: 'pane_view_width_v1', initial: 40, min: 16, max: 70, state: 'viewWidth', fromRight: true},
    stars: {divider: 'stars-divider', property: '--stars-width', key: 'pane_stars_width_v1', initial: 34, min: 16, max: 70, state: 'starsWidth', fromRight: true},
    rounds: {divider: 'rounds-divider', property: '--rounds-width', key: 'pane_rounds_width_v1', initial: 34, min: 16, max: 70, state: 'roundsWidth', fromRight: true}});
  // This tab's last accepted Inspect and the conversation it was clicked in (sessionStorage: survives a reload, not the tab).
  const HELD_CALL = 'pane_tool_held';
  // Subagent groups Dan folded by hand (session|turn|agent keys, newest last, bounded).
  const GROUPS_CLOSED = 'pane_subagent_groups_closed', GROUPS_CLOSED_MAX = 300;
  // A resync warns only after this long of real failures (or when the conversation is not listed).
  const RESYNC_WARN_MS = 30000;
  // A history read still unanswered after this long counts as catching up; the rows on screen stay.
  const SLOW_READ_MS = 4000;
  // Catching up is silent: its line coming and going under the rows moved the whole conversation every few
  // seconds. Only a conversation that has not caught up after this long shows it, the failure worth seeing.
  const CATCHING_UP_SHOW_MS = 30000;
  // Quiet host information only, carried by the same list/delta answer, never a work gate.
  const HOST_LAG_BUSY_MS = 1000;
  // The facade's per-read damage witness (a top-level Boolean on the events page): the host's stored rows for this
  // execution could not be read, so the viewer shows what the raw log still yields. It is a quiet line of its own
  // beside the edge's, never a warning, never replacing "Catching up", and never a reason to blank or disable rows.
  const DAMAGED_ROWS = 'stored rows for this conversation are damaged; showing what the raw log allows';
  const ref = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(value);
  const bytes = value => new TextEncoder().encode(value).length;
  const id = () => globalThis.crypto?.randomUUID?.() || ('history-' + Date.now() + '-' + Math.random().toString(36).slice(2));
  const PANE_TAB_ID = globalThis.opcPaneTabId ??= id(); // diagnostics only, one id per page load, never stored
  // Tokens as the context line reads them: 294246 -> 294K, 1000000 -> 1M. Display only.
  const tokenCount = value => value >= 1000000 ? (Math.round(value / 100000) / 10) + 'M' : value >= 1000 ? Math.round(value / 1000) + 'K' : String(value);
  // Decimal MB, matching how Dan reads the raw stream sizes; source bytes only.
  const megabytes = value => (value / 1000000).toFixed(1) + ' MB';
  // Wire vocabulary used by both the native reader and the host call join. New
  // display statuses are not identity failures: retain the event, label unknown.
  const CALL_STATUS = Object.freeze({'not-final-fragment':'streaming (not-final fragment)',streaming:'streaming',stored:'stored',error:'error','pending-or-missing':'pending-or-missing',ambiguous:'ambiguous'});
  // @beacon[
  //   id=opc-pane@createClaudeHistory,
  //   slice_labels=opc-pane,opc-codenomad-tools,
  //   kind=ast,
  //   comment=Viewer and Programs adapter: injects desktop transport, selection-owned exact binding renewal and geometry into the shared model and paints its patches. One conversation-selection owner routes opens, starred Shows, reconnects and the synchronous Manager target handoff under the latest press, attaching an already shown view without resetting it. Programs, Rounds and owned scroll writes stay in the shell; the model owns renewal, reads and the exact destination of deliberate jumps.,
  // ]
  function createClaudeHistory(doc = document, {reader,clock:timers,limits={}} = doc.currentScript?.conversationDependencies || {}) {
    // C13 dependencies only: default IO/scheduling keep the original late browser lookup.
    // Explicit fixture dependencies stay owned by their reader/clock, not later window substitutions.
    const hostClock=timers || globalThis, Date=hostClock.Date || globalThis.Date, performance=hostClock.performance || globalThis.performance;
    // The one selection owner's pure half (conversation-selection.js): every page and sandbox loads it before this shell.
    const {roleFactsOf,describe}=globalThis.opcConversationSelection;
    const fetch=reader ? reader.fetch.bind(reader) : (...args)=>globalThis.fetch(...args);
    const setTimeout=timers ? timers.setTimeout?.bind(timers) : (...args)=>globalThis.setTimeout(...args),
      clearTimeout=timers ? timers.clearTimeout?.bind(timers) : (...args)=>globalThis.clearTimeout(...args),
      setInterval=timers ? timers.setInterval?.bind(timers) : (...args)=>globalThis.setInterval(...args),
      clearInterval=timers ? timers.clearInterval?.bind(timers) : (...args)=>globalThis.clearInterval(...args);
    const requestAnimationFrame=timers ? timers.requestAnimationFrame?.bind(timers) : (...args)=>globalThis.requestAnimationFrame(...args),
      cancelAnimationFrame=timers ? timers.cancelAnimationFrame?.bind(timers) : (...args)=>globalThis.cancelAnimationFrame(...args);
    const $ = name => doc.getElementById(name), clientId = id();
    const sidebarOnly=doc.body?.dataset?.view === 'programs';
    // Retain these actual controls when a redraw moves them out of the empty child footer into row metadata.
    const childControls={refresh:$('subagents-refresh'),more:$('subagents-more')};
    const view = doc.defaultView, parentEditor = view?.frameElement?.id === 'claude-sessions-frame' && view.parent !== view ? view.parent : null;
    const origin = view?.origin || view?.location?.origin;
    const runningStrip=globalThis.opcToolReading?.runningTools?.($('running-tools'),doc);
    const state = { session:null, scope:null, leaf:null, target:null, generation:0, listGeneration:0,
      listAbort:null, groupShown:new Map(), renaming:null, navQueue:Promise.resolve(), navPending:0, edgeBusy:false,
      accepted:null, pending:null, failed:null, clickSequence:0, queued:null, posting:false, mailbox:null, held:storedHeld(), callTurns:new Map(),
      newCount:0, targetAction:null, targetSequence:0, channel:null, blocked:false, pollBusy:false, nextPoll:0, failures:0,
      readsRev:0, starsRev:0, cueRev:0,
      renewalSince:null, resyncWarn:null, catchingUp:null, rowsUnreadable:false,
      inventory:[], nativeHistory:[], nativeHistoryLoaded:false, listWindowDays:null, view:'week', viewSupported:{claude:true,opencode:true}, archive:null, sourceGeneration:0,
      stars:{}, starsAvailable:null, starRevision:0, starWrites:0, starChain:Promise.resolve(), liveState:null, incidents:[], incidentsKnown:false, incidentOverflow:false, targetInfo:null, observationError:null,
      showcase:{},
      bookmarks:{}, sessionNotes:{}, sessionNotesAvailable:null,
      cards:{data:null,byCore:new Map(),cores:new Set(),busy:false,again:false,nextPoll:Date.now()+10000,available:null,popup:null,pending:new Set(),undo:[],undoBusy:false,
        progress:new Map(),progressNextPoll:0,progressBusy:false,
        pauses:new Map()}, // U03: Program Core's pauses in force, core → {since, by, via, why, underlying}, from the cards answer
      seals:{data:null,seen:new Set(storedList(SEAL_SEEN)),pending:new Set(),
        scan:null,scanRows:new Map(),notes:new Map(),scanTried:undefined,scanBusy:false,scanAgain:false,scanError:null,showStarred:false,preview:null},
      // Selecting several programs (selectMode): ticked program cores, never DOM nodes, so a repaint keeps them.
      select:{on:false,cores:new Set(),drawn:new Set(),busy:'',batch:null,undo:null,host:null,bar:null,hostDrawn:new Set()},
      contextReadout:null, sourceProgress:null, warnings:new Set(), childParent:null, children:[], childNext:null,
      childBusy:false, childGeneration:0, childNextPoll:0, childPaged:false, inventoryBusy:false, inventoryNextPoll:Date.now()+3000,
      listVersion:null, sidebarNextPoll:0,
      cardsActive:false, cardsVersion:null, cardsById:new Map(), cardsAbort:null, cardsTimer:null, cardsIdsKey:'', cardsLoopGen:0,
      sessionCard:null, cardEventsDue:false, composerCardId:null, composerCardListener:null,
      hostActivity:new Map(), hostActivityFailure:null, claudeObservation:null, opencodeObservation:null,
      scrollIntent:0, readingWidth:0, readingOwnTop:null, expanded:new Set(), collapsed:new Set(), childCache:new Map(),
      activity:new Map(), subagentActivity:new Map(), agents:new Map(), runs:new Map(), groupClosed:new Set(storedList(GROUPS_CLOSED)), activityHidden:false, parentLive:null, parentLiveAt:0,
      oc:{rows:[],status:'loading',error:null,stale:false}, ocBusy:false, ocGeneration:0, ocAbort:null, ocNextPoll:0, glances:new Map(), glanceBusy:new Set(), glancePolling:false, glanceNextPoll:0, glanceLarge:null, ocTurns:new Map(), lineageOpen:storedPairs(LINEAGE_OPEN), foldOpen:new Map(), nativeAll:new Set(),
      ocActivity:null, ocActivityBusy:false, ocActivityNextPoll:0, ocActivityAgain:false,
      ocManagerBusy:false, ocManagerNextPoll:0,
      tele:new Map(), teleReads:new Map(), teleWanted:null, teleOpen:new Set(), teleWidth:null, teleRetry:false,
      detailWanted:new Map(), detailRunning:new Set(), claudeTurns:new Map(), hostActivityAt:0, pillUnread:null,
      focus:null, focusBusy:false, focusNextPoll:0,
      tree:null, treeDefaults:new Map(), placed:new Map(), sidebarHover:false, foldRoots:new Map(), auto:new Set(storedList(PROGRAM_AUTO)), autoSeen:new Map(),
      treeCycle:'collapsed', collapseSeeded:new Set(), programsVisible:null, programsAwayAt:null, programsPageHidden:false,
      programsPaneShown:!doc.documentElement?.classList?.contains('hide-sidebar') && !view?.frameElement?.closest?.('[hidden]'),
      sections:storedSections(), activeOnly:new Map(), unfolded:new Set(), pinnedOpen:sidebarOnly && storedOpen(PINNED_OPEN), pinnedFold:null,
      listAnchor:null, listHint:null, listTouch:false, listTouchAt:0, listPress:false, listPressAt:0, listHeldAt:0, listScrolledAt:0, listOwnTop:null, listSlack:0, listSlackTop:null, listSettle:null };
    const views=new Map(), rowIdsByNode=new WeakMap(), readingGeometry=new WeakMap();
    let pendingReadingWrite=null;
    let anchorResidual=0; // restoreAnchor's current sub-pixel margin-top on #history-events, in CSS px (|value| < 1)
    const pageReader=conversationReader().createConversationReader({fetch:pageTransport,includeEnvelope:true});
    const model=createConversation({reader:{read:(...a)=>pageReader.read(...a),
      resolveBinding:(identity,scope)=>selection.renewCurrentBinding(identity,scope,{intent:selection.snapshot().intent})},limits,clock:{now:()=>Date.now()},
      schedule:ms=>new Promise(resolve=>setTimeout(resolve,ms)),anchorHost:{capture:anchor,
        selected:key=>views.has(key) && selected(views.get(key).node),
        protected:key=>views.has(key) && protectedRow(views.get(key)),
        defer:(key,event)=>views.has(key) && (selected(views.get(key).node)||removesFocusedTool(views.get(key),event)),
        warn,callStatus}});
    const selection=globalThis.opcConversationSelection.createConversationSelection({
      resolveBinding:(identity,scope)=>pageReader.resolveBinding(identity,scope),
      present:presentSelection,targetOwner:{choose:chooseTarget,settle:settleTarget},
      itemReader:globalThis.opcItemStars || null});
    // The one Rounds owner of this viewer (conversation-rounds.js, C6): membership from the model's rows, the outline,
    // read state and totals; this shell supplies only its transport, geometry and repaint.
    const roundsOwner=globalThis.opcConversationRounds?.createConversationRounds({model,descriptor:roundsDescriptor,
      marks:()=>globalThis.opcMarks?.kind?.('round-reads') || null,host:roundsHostFacts()}) || null;
    Object.defineProperty(state,'roundItems',{enumerable:true,configurable:true,get:()=>roundsOwner?.items() ?? null});
    state.outlines=roundsOwner?.outlines || new Map();
    const snapshot=model.snapshot, rowView=key=>views.get(model.lookupRow(key)?.key);
    // Compatibility queries, not a separately synchronized run. The view map stores painter state.
    // Direct state kept on the desktop (MasterSpec §4.15), each family by name:
    // Read through the model (C3): the loop's keys order, identities, pages, pageAt, delta, next,
    // rowsAhead, indexingContinuation, epoch, loading, loadingMode, dropped and tailEvicted, and the
    // read-only getters defined beside it: used (accounting.residentBytes), readError (lastError),
    // reading (readingGeometry by snapshot().reading), follow (follow.on), followPaused
    // (follow.paused) and selectionPause (follow.selection). They are queries, not state of their own.
    // Cadence adapter: nextPoll, failures, pollBusy, generation (the shell's own fence for its side
    // reads), blocked and blockedReason (a refused read pauses this source's cadence until a renewal
    // or Reconnect). Their only writers: the state initializer, reset, presentView, pageStatus,
    // pageFailure, adoptRenewal, the model.subscribe callback and poll (with the callbacks inside it,
    // such as its onStalled).
    // Status-line presentation of model observations: catchingUp, renewalSince, resyncWarn,
    // rowsUnreadable and observationError, written only by the state initializer, reset, pageStatus,
    // pageFailure, pageDisclosures, adoptRenewal and the model.subscribe callback. reconnect writes
    // none of these fields, nor a cadence field: a renewal's commit clears them through adoptRenewal.
    // Adapter bodies under C3's Replaces names: latest awaits only model.resync (when a renewal is
    // pending) and model.latest, then writes reading and presentation state only (pendingReadingWrite,
    // newCount, rememberReading, ribbon, the status text); toFirst awaits only model.first, then
    // writes reading geometry only (the viewport's scrollTop, lastJump, rememberReading, ribbon);
    // reset is the new-view presentation adapter, called only by presentView, with model.close() its
    // one owner call, then adapter and presentation fields and the DOM clear, clearing a timer and
    // starting none. The mechanical rule each one meets: no loop that reads; no fetch, json or reader
    // call; no setTimeout or setInterval; every await is of a model.* call; no assignment to a
    // read-through key, a mark or a draft.
    // Reading adapter: readingPoint and readingResized (middle, innermost block on a width change),
    // rememberReading/restoreReading and restoreAnchor.
    // Rounds host adapter: roundsHost and roundsPanel, with the U44 adapters kept: pane_rounds_pane_v1
    // (app.js), rounds-on (app.js, sessions.css), the second #history-rounds host (sessions.html),
    // roundsHost and opcDesktopView.changed → roundsHost.
    // Thin delegates to their one owner, each defined exactly once in this file: page, reconcile,
    // loadOlder, loadNewer, resync and historyRounds. Absent, with no second implementation:
    // placeNew, trim, olderBySeq, fromStart, adopt, rekey and first-cursor.
    for(const key of ['order','identities','pages','pageAt','delta','next','rowsAhead','indexingContinuation','epoch','loading','loadingMode','dropped','tailEvicted'])
      Object.defineProperty(state,key,{get:()=>snapshot()[key]});
    Object.defineProperties(state,{rows:{get:()=>views},used:{get:()=>snapshot().accounting.residentBytes},
      readError:{get:()=>snapshot().lastError},reading:{get:()=>readingGeometry.get(snapshot().reading) ?? null},follow:{get:()=>snapshot().follow.on},
      followPaused:{get:()=>snapshot().follow.paused},selectionPause:{get:()=>snapshot().follow.selection}});
    function message(name, text, error=false) { $(name).textContent = text; $(name).dataset.error = String(error); }
    // @beacon[
    //   id=opc-pane@paintHostLoad,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One neutral desktop/phone sidebar caption from the existing inventory's optional hostLoad: queued/running conversations take precedence, otherwise lag above one second; no load, clear debt, History or an unobserved first page hides it, with no request, dialog or disabled control.,
    // ]
    function paintHostLoad(load) {
      const line=$('sessions-host-load');if(!line)return;
      const sets=Number.isSafeInteger(load?.rows_behind_sets) && load.rows_behind_sets>0?load.rows_behind_sets:0;
      const lag=typeof load?.loop_lag_ms_max_60s==='number' && Number.isFinite(load.loop_lag_ms_max_60s)?load.loop_lag_ms_max_60s:0;
      const text=state.archive?'':sets?`host catching up · ${sets} conversations`:lag>HOST_LAG_BUSY_MS?`host busy · lag ${(lag/1000).toFixed(1)} s`:'';
      line.textContent=text;line.title=text;line.hidden=!text;
    }
    // @beacon[
    //   id=opc-pane@paintReaping,
    //   slice_labels=opc-pane,opc-programs,
    //   kind=ast,
    //   comment=Paint shared desktop and phone reaping telemetry using numeric close/release counts and boolean durability faults, never Room lists; active faults and unavailable evidence remain prominent and non-green outside History.,
    // ]
    function paintReaping(reaping) {
      const line=$('sessions-reaping');if(!line)return;
      if(!state.archive && (!reaping || typeof reaping!=='object') && paintReaping.lastFault) {
        reaping={...paintReaping.lastFault,available:false};
      }
      if(state.archive || !reaping || typeof reaping!=='object') {
        line.textContent='';line.title='';line.hidden=true;return;
      }
      let text=typeof reaping.line==='string' && reaping.line.trim()?reaping.line.trim():'';
      if(!text) {
        const res=reaping.resident, past=reaping.past_grace;
        const resN=res && typeof res==='object' && !Array.isArray(res)
          ? Object.values(res).reduce((a,b)=>a+(Number.isFinite(b)?b:0),0)
          : Number.isSafeInteger(res)?res:null;
        const pastN=past && typeof past==='object'
          ? (Number.isSafeInteger(past.count)?past.count:null)
          : Number.isSafeInteger(past)?past:null;
        const items=Number.isSafeInteger(reaping.items_open)?reaping.items_open:null;
        const oldest=typeof reaping.oldest_item_s==='number' && Number.isFinite(reaping.oldest_item_s)?reaping.oldest_item_s:null;
        const age=oldest!==null?Math.round(oldest)+' s':items===0?'none':'unknown';
        text=`Reaping: resident ${resN!==null?resN:'unknown'} · past grace ${pastN!==null?pastN:'unknown'} · watch items ${items!==null?items:'unknown'} · oldest ${age}`;
      }
      const warnings=[];
      if(Number.isSafeInteger(reaping.close_stuck) && reaping.close_stuck>0)warnings.push(`close stuck ${reaping.close_stuck}`);
      if(Number.isSafeInteger(reaping.release_stuck) && reaping.release_stuck>0)warnings.push(`release stuck ${reaping.release_stuck}`);
      if(reaping.host_durability_unhealthy===true)warnings.push('host durability unhealthy');
      if(reaping.available===false)warnings.push('close evidence unavailable');
      const degraded=warnings.length>0 || reaping.degraded===true;
      paintReaping.lastFault=degraded?reaping:null;
      if(warnings.length)text+=' · ⚠ '+warnings.join(' · ');
      const details=[text];
      if(reaping.closes_in_flight && typeof reaping.closes_in_flight==='object' && !Array.isArray(reaping.closes_in_flight)) {
        const counts=Object.entries(reaping.closes_in_flight).filter(([,v])=>Number.isSafeInteger(v)).map(([k,v])=>`${k}: ${v}`);
        if(counts.length)details.push('terminating · '+counts.join(', '));
      }
      if(reaping.resident && typeof reaping.resident==='object' && !Array.isArray(reaping.resident)) {
        const parts=Object.entries(reaping.resident).filter(([,v])=>Number.isFinite(v) && v>0).map(([k,v])=>`${k}: ${v}`);
        if(parts.length)details.push('resident by class · '+parts.join(', '));
      }
      if(reaping.past_grace && typeof reaping.past_grace==='object' && Number.isSafeInteger(reaping.past_grace.without_item)) {
        details.push('past grace without item: '+reaping.past_grace.without_item);
      }
      line.style.color=degraded?'#d58b17':'';
      line.style.fontWeight=degraded?'700':'';
      line.setAttribute('role','status');
      line.textContent=text;line.title=details.join('\n');line.hidden=!text && !degraded;
    }
    function warn(field) { if(!state.warnings.has(field)){state.warnings.add(field);globalThis.console?.warn?.('History display metadata unavailable: '+field);} }
    function listField(value,field) {if(value==null)return [];if(Array.isArray(value))return value;warn(field);return [];}
    function count(value,field) {if(value==null)return null;if(Number.isSafeInteger(value)&&value>=0)return value;warn(field);return null;}
    function callStatus(value) {if(Object.hasOwn(CALL_STATUS,value))return CALL_STATUS[value];warn('call status');return 'unknown';}
    function element(tag, text, cls) { const node = doc.createElement(tag); if (text !== undefined) node.textContent=text; if(cls)node.className=cls; return node; }
    function storedList(key) { try{const v=JSON.parse(doc.defaultView?.localStorage?.getItem(key) || '[]');return Array.isArray(v)?v.filter(x=>typeof x==='string'):[];}catch(_){return [];} }
    function storedPairs(key) { try{const v=JSON.parse(doc.defaultView?.localStorage?.getItem(key) || '[]');return new Map(Array.isArray(v)?v.filter(x=>Array.isArray(x)&&typeof x[0]==='string'&&typeof x[1]==='boolean'):[]);}catch(_){return new Map();} }
    function storeList(key,values) { try{doc.defaultView?.localStorage?.setItem(key,JSON.stringify(values));}catch(_){/* display preference only */} }
    function storedOpen(key) { try{return doc.defaultView?.localStorage?.getItem(key)==='true';}catch(_){return false;} }
    function storedHeld() { try{const v=JSON.parse(doc.defaultView?.sessionStorage?.getItem(HELD_CALL) || 'null');return v && ref(v.epoch) && Number.isSafeInteger(v.revision) && typeof v.conversation==='string'?v:null;}catch(_){return null;} }
    function holdIn(held) { state.held=held;try{const s=doc.defaultView?.sessionStorage;if(held)s?.setItem(HELD_CALL,JSON.stringify(held));else s?.removeItem(HELD_CALL);}catch(_){/* this tab only; a reload forgets it */} }
    function storedSections() {
      try{const value=JSON.parse(doc.defaultView?.localStorage?.getItem(SIDEBAR_SECTIONS) || '{}');
        if(!value || typeof value!=='object' || Array.isArray(value))return {collapsed:new Set(),activeOnly:new Set()};
        const keys=list=>new Set(Array.isArray(list)?list.filter(key=>typeof key==='string'):[]);
        return {collapsed:keys(value.collapsed),activeOnly:keys(value.activeOnly)};
      }catch(_){return {collapsed:new Set(),activeOnly:new Set()};}
    }
    function storeSections() {
      try{doc.defaultView?.localStorage?.setItem(SIDEBAR_SECTIONS,JSON.stringify({collapsed:[...state.sections.collapsed],activeOnly:[...state.sections.activeOnly]}));}catch(_){/* display preference only */}
    }
    // Human-readable time for an epoch-seconds stamp: 21:58:03 today, otherwise Oct 14 21:58.
    function clock(seconds) {
      if(typeof seconds!=='number' || !Number.isFinite(seconds) || seconds<=0)return '';
      const d=new Date(seconds*1000),hms=d.toTimeString().slice(0,8);
      return d.toDateString()===new Date(Date.now()).toDateString()?hms:d.toLocaleDateString('en-US',{month:'short',day:'numeric'})+' '+hms.slice(0,5);
    }
    // Dan's full turn time: "Mon, Dec 4th, 2026 3:07 PM ET" in the browser's zone (US zones
    // read ET/CT/MT/PT, others keep their short name). timeOnly drops the date part.
    function fullTime(seconds,{timeOnly=false,timeZone}={}) {
      if(typeof seconds!=='number' || !Number.isFinite(seconds) || seconds<=0)return '';
      try {
        const parts={};for(const p of new Intl.DateTimeFormat('en-US',{weekday:'short',month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',hour12:true,timeZoneName:'short',...(timeZone?{timeZone}:{})}).formatToParts(new Date(seconds*1000)))parts[p.type]=p.value;
        const day=Number(parts.day),suffix=day%100>=11&&day%100<=13?'th':['th','st','nd','rd'][day%10]||'th';
        const zone=String(parts.timeZoneName || '').replace(/^([ECMP])[SD]T$/,'$1T');
        const time=parts.hour+':'+parts.minute+' '+String(parts.dayPeriod || '').toUpperCase()+(zone?' '+zone:'');
        return timeOnly?time:`${parts.weekday}, ${parts.month} ${day}${suffix}, ${parts.year} ${time}`;
      } catch(_) {return clock(seconds);}
    }
    async function pageTransport(url, options = {}, responseLimit = snapshot().limits.pageBytes) {
      let timedOut=false;
      const ctrl = new AbortController(), abort = () => ctrl.abort(), {budgetMs=12000,...fetchOptions}=options;
      if(url.startsWith('/api/claude/sessions'))fetchOptions.headers={...fetchOptions.headers,'X-Pane-Tab':PANE_TAB_ID};
      options.signal?.addEventListener('abort',abort,{once:true});
      if (options.signal?.aborted) ctrl.abort();
      const timer=setTimeout(()=>{timedOut=true;abort();},budgetMs);
      try {
        const response=await fetch(url,{...fetchOptions,signal:ctrl.signal,cache:'no-store'});
        let text='';
        if (response.body?.getReader) {
          const reader=response.body.getReader(), decoder=new TextDecoder('utf-8',{fatal:true}); let total=0;
          try { while(true) { const part=await reader.read(); if(part.done)break; total+=part.value.byteLength;
            if(total>responseLimit)throw new Error('history response limit; not cropped'); text+=decoder.decode(part.value,{stream:true}); }
            text+=decoder.decode();
          } catch(e) { await reader.cancel().catch(()=>{}); throw e; }
        } else { text=await response.text(); if(bytes(text)>responseLimit)throw new Error('history response limit; not cropped'); }
        if(ctrl.signal.aborted)throw Object.assign(new Error('history request cancelled'),{name:'AbortError'});
        return {ok:response.ok,status:response.status,text:()=>text};
      } catch(e) {
        if(timedOut)throw Object.assign(new Error('the App did not answer in '+budgetMs/1000+' s'),{name:'AbortError'});
        throw e;
      } finally {clearTimeout(timer);options.signal?.removeEventListener('abort',abort);}
    }
    async function json(url,options,responseLimit) {
      const response=await pageTransport(url,options,responseLimit),data=JSON.parse(await response.text());
      if(!response.ok) { const classified=conversationReader().classifyTransport(response.status, data && typeof data==='object' ? data : null); const e=new Error(data.error || ('HTTP '+response.status)); e.code=classified.httpStatus; e.status=classified.serverStatus; e.httpStatus=classified.httpStatus; e.serverStatus=classified.serverStatus; e.outcome=classified.outcome; throw e; }
      return data;
    }
    // An OpenCode conversation object (openCodeSession): its server-validated Manager facts are the only
    // thing that can make it a Send/control target; otherwise it is view-only. A name or inventory row
    // never grants that by itself.
    function isOpenCode(row) { return row?.backend==='opencode'; }
    function isAntigravity(row) { return !!row && (row.backend==='antigravity' || (typeof row.executionId==='string' && row.executionId.startsWith('agy-')) || (typeof row.key==='string' && row.key.startsWith('antigravity:'))); }
    function hostBackend(row) { return isAntigravity(row) ? 'antigravity' : 'claude'; }
    function rowBackend(it) { return it?.backend === 'opencode' ? 'opencode' : hostBackend(it?.row); }
    function backendName(backend) { return backend === 'antigravity' ? 'Neon' : backend === 'opencode' ? 'OpenCode' : 'Claude Code'; }
    // A 📦 History row (/api/history/*): an ended conversation as archived; no live evidence ever applies to it.
    function archived(row) { return row?.storeRef==='history'; }
    // A row or session that claims to be a genuine root Manager: the server's program rows mark one with
    // manager:true/kind:manager; a bare ses_ id is checked by its full id instead.
    function openCodeManagerClaim(row) {
      return !!row && (row.manager===true || !!row.manager || row.kind==='manager' || row.role==='Manager' || row.ocRole==='manager');
    }
    // The server witness of the validated Manager this conversation targets (never invented locally).
    function openCodeManagerTarget(row) {
      if(!isOpenCode(row) || !row?.manager || row.managerIdentityChanged)return null;
      const target=row.manager.target;
      return target && target.backend==='opencode' && target.sessionId===row.id &&
        typeof target.witness==='string' && /^[a-f0-9]{64}$/.test(target.witness) ? target : null;
    }
    function openCodeManagerModel(model) {
      return model && typeof model==='object' && typeof model.providerID==='string' && typeof model.id==='string' ?
        model.providerID+'/'+model.id+(model.variant?' · '+model.variant:'') : null;
    }
    // OpenCode Manager readback, labelled exactly as the server measured it: measured / unknown-window /
    // unknown. Never a Claude figure, a session cumulative total or an assumed window.
    function openCodeContextText(context) {
      const c=context;
      if(!c || typeof c!=='object')return 'context unknown';
      const tokens=Number.isSafeInteger(c.usedTokens) && c.usedTokens>=0 ? c.usedTokens : null;
      if(tokens===null)return 'context unknown'+(typeof c.basis==='string'&&c.basis?' ('+c.basis+')':'');
      const window=Number.isSafeInteger(c.window) && c.window>0 ? c.window : null;
      const at=typeof c.measuredAt==='number' && Number.isFinite(c.measuredAt) && c.measuredAt>0 ? ' · as of '+clock(c.measuredAt/1000) : '';
      const basis=typeof c.basis==='string'&&c.basis?' · '+c.basis:'';
      return 'context '+tokenCount(tokens)+(window?' / '+tokenCount(window)+' ('+Math.round(100*tokens/window)+'%)':' · window unknown')+at+basis;
    }
    // Inventory, subagent and Claude history pages expect Claude; only an OpenCode conversation page expects OpenCode.
    function conversationReader() { const api=globalThis.opcConversationReader; if(!api)throw new Error('conversation-reader.js is not loaded'); return api; }
    // Schema and backend only. Page identity, end and gap class live in conversation-reader.js.
    function envelope(data,backend='claude') { try { conversationReader().normalizePage(data,{backend}); } catch(e) { throw Object.assign(new Error('wrong history schema/backend'),{outcome:e.outcome==='changedBinding'?'unavailable':e.outcome}); } }
    // The registry role: the only role that carries authority (Send, controls, targeting).
    function role(row) { return row.parentUuid && row.role==='subagent' ? 'subagent' : row.source!=='host' ? 'history' : ['manager','conductor','worker','helper','base'].includes(String(row.role).toLowerCase()) ? String(row.role).toLowerCase() : 'unknown'; }
    const ROLE_BADGE=Object.freeze({manager:'Manager',conductor:'Conductor','conductor-fork':'🍴 Conductor fork','lead-seat':'Lead seat','quick-worker':'Quick worker',helper:'Helper',worker:'Worker',base:'Base',subagent:'Subagent',history:'History',unknown:'Unknown host role'});
    // The real role for the sidebar badge, filter and the Manager group (display only): the
    // server's displayRole (host registry role refined by seat labels; a host twin's role for its
    // native transcript; else the working folder), never a name. Older rows fall back to role().
    function realRole(row) {
      const plain=role(row);
      return plain!=='subagent' && Object.hasOwn(ROLE_BADGE,row?.displayRole) && row.displayRole!=='subagent' ? row.displayRole : plain;
    }
    function roleLabel(row) { return isOpenCode(row) ? ROLE_BADGE[row.ocRole] || 'OpenCode session' : ROLE_BADGE[realRole(row)]; }
    function roleSource(row) {
      if(isOpenCode(row))return row.ocRole?'OpenCode session · role from its launch labels':'OpenCode session · not listed in the sidebar (opened by its id)';
      return {host:'role from the host registry',
        'host-twin':'the native transcript of a host session; role from its host record',
        folder:'role from its working folder (no host record)'}[row?.roleSource] ||
        (role(row)==='subagent'?'native subagent of a listed session':row?.source==='host'?'role from the host registry':'no host record: role unknown');
    }
    // Lifecycle and authority are Claude host facts: an OpenCode conversation has none of them, also
    // through the selected-state fallbacks (state.liveState / targetInfo) a Claude view left behind.
    function writable(row) { return !isOpenCode(row) && row?.source==='host' && role(row)==='manager' && !ended(row) && row.capabilities?.nativeInput===true && (isAntigravity(row) || row.capabilities?.controls===true); }
    function ended(row) { return !isOpenCode(row) && (row?.lifecycle==='ended' || row?.lifecycle==='sleeping' || ['exited','exited_draining','launch_failed','setup failed','stopped','collected'].includes(row?.state) || ['exited','exited_draining','launch_failed','setup failed','stopped','collected'].includes(state.liveState?.state) && row===state.session); }
    // A collected conversation sleeps, not ended: nothing is lost and the next Send
    // reconnects it. Proved-ended registered Managers keep the same reconnect Send path.
    // A trimmed one (a host tombstone, row.trimmed: History's trim forgot it) neither sleeps nor reconnects: its
    // conversation is in 📦 History only.
    function goneRow(row) { return !isOpenCode(row) && (row?.gone===true || row?.cardPhase==='gone' || row?.phase==='gone'); }
    function closedResumableRow(row) { return !isOpenCode(row) && !goneRow(row) && row?.trimmed!==true && row?.closedResumable===true; }
    function sleeping(row) { return !isOpenCode(row) && !goneRow(row) && row?.trimmed!==true && (row?.lifecycle==='sleeping' || row?.close_reason==='collected' || (row===state.session && state.liveState?.close_reason==='collected')); }
    function reconnectable(row) { return !isOpenCode(row) && !goneRow(row) && row?.source==='host' && row.trimmed!==true && role(row)==='manager' && ended(row) && row.capabilities?.reconnect===true; }
    function successor(row) { return isOpenCode(row) ? null : row?.successor || state.targetInfo?.successor || state.inventory.find(r=>writable(r) && isAntigravity(r)===isAntigravity(row) && (isAntigravity(row) || r.cwd===row?.cwd) && r.executionId!==row.executionId); }
    // This Manager's own page said its host answered but its Manager list did not in time (targetInfo.successorUnknown,
    // [ap:BQKQDF] 116(a)): only with no successor named, and never as "no live Manager".
    function endedText(row) { const live=successor(row),info=state.targetInfo;const replacement=live?' The live Manager is '+(live.title || live.executionId)+'.':
        info?.successorUnknown===true && info.executionId===row?.executionId?' The Claude host did not answer its Manager list in time (the list may still be building, or the host is slow), so the live Manager cannot be named yet; the list refreshes automatically.':
        ' No live Manager in this workspace is ready yet; the list refreshes automatically.';
      if(goneRow(row))return 'This session is gone (its records were forgotten); it cannot be resumed.'+replacement;
      if(row?.trimmed===true)return 'This Manager was trimmed into 📦 History; Send cannot reconnect it.'+replacement;
      if(closedResumableRow(row))return 'This session is closed · resumable.'+replacement+(role(row)==='manager'?' Send to it reconnects the conversation.':'');
      if(row?.capabilities?.reconnect!==true && typeof row?.reconnectBlocked==='string' && row.reconnectBlocked)
        return 'This Manager has ended and Send cannot reconnect it: '+row.reconnectBlocked+replacement;
      return sleeping(row) ? 'This Manager is sleeping (reconnects on Send).'+replacement : 'This Manager has ended.'+replacement+' Send to it reconnects the conversation.'; }
    function evidence(value) { return value===undefined || value===null ? 'unknown' : typeof value==='string' ? value : JSON.stringify(value); }
    // The context figure rides the same page responses as the conversation; it is the
    // last completed model call's prompt (input + cache read + cache creation, no output)
    // with its honest as-of time, or an explicit unknown — never a byte ratio or a guess.
    // A Gemini 4 Neon (Antigravity) readout carries planning_reference.tokens (498,303: the highest occupancy whose
    // recall was verified intact) and advisory (its landing target): its agents plan against the reference, not the
    // 1 MiB window the host reports, and native compaction empties the context near 512K whatever that window says.
    // The share is taken of the reference when the readout has one, else of the reported window; never an assumed one.
    function contextWindow(readout) {
      const reference=readout?.planning_reference?.tokens;
      if(Number.isSafeInteger(reference) && reference>0)return reference;
      return Number.isSafeInteger(readout?.window_tokens) && readout.window_tokens>0 ? readout.window_tokens : null;
    }
    function contextCompacted(readout) {
      return Number.isSafeInteger(readout?.context_epoch) && readout.context_epoch>0;
    }
    // A measured Neon figure's hover line: what its share is of, the window the host reported and the advisory
    // landing target. '' for every other session, so their hover is byte for byte what it was.
    function contextNote(readout) {
      if(!readout || typeof readout!=='object' || readout.state!=='measured' || contextWindow(readout)!==readout.planning_reference?.tokens)return '';
      const reference=readout.planning_reference.tokens,advisory=readout.advisory && typeof readout.advisory==='object' ? readout.advisory : {};
      const reported=Number.isSafeInteger(readout.window_tokens) && readout.window_tokens>0 ? readout.window_tokens : null;
      const target=Number.isSafeInteger(advisory.target_tokens) && advisory.target_tokens>0 ? advisory.target_tokens : null;
      return ' · share of the Neon planning reference '+tokenCount(reference)+' tokens (native compaction fires near 512K)'+
        (reported?' · reported window '+reported.toLocaleString('en-US')+' tokens ('+(reported>=1000000?(reported/1000000).toFixed(2)+'M':tokenCount(reported))+')':'')+
        (target?' · advisory landing target '+tokenCount(target)+' tokens ('+Math.round(100*target/reference)+'%)':'');
    }
    function contextText() {
      const readout=state.contextReadout;
      if(!state.session || !readout || typeof readout!=='object')return '';
      if(readout.state==='measured' && Number.isSafeInteger(readout.occupancy_tokens) && readout.occupancy_tokens>=0) {
        // Measured tokens are shown even when the native window is not available yet;
        // the fraction appears only with a real window, never an assumed one.
        const window=contextWindow(readout);
        const percent=window? ' ('+Math.min(100,Math.round(100*readout.occupancy_tokens/window))+'%)' : '';
        const at=typeof readout.measured_at==='number' && Number.isFinite(readout.measured_at) && readout.measured_at>0
          ? ' · as of '+new Date(readout.measured_at*1000).toTimeString().slice(0,5) : '';
        return ' · context '+tokenCount(readout.occupancy_tokens)+(window?' / '+tokenCount(window)+percent:'')+at+(contextCompacted(readout)?' · ⚡ compacted':'');
      }
      const reason=typeof readout.reason==='string'&&readout.reason?': '+readout.reason.slice(0,160):'';
      return ' · context unknown'+reason;
    }
    // @beacon[
    //   id=opc-pane@contextGauge,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The status bar's context pie: keeps the last measured Claude figure by the viewer's stable conversation identity across reissued handles/generations, never another session or subagent. A validated OpenCode Manager shows its own per-Manager server readback (measured or unknown-window, with basis and as-of) and never a Claude figure; an unvalidated OpenCode conversation shows its latest job segment's tokens from the Programs pane's telemetry entry (state.tele, read at paint time; tokens only, the entry has no window), else unknown. A Gemini 4 Neon figure takes its share of the readout's planning_reference tokens, not the reported 1 MiB window, and its hover says so.,
    // ]
    function contextGauge() {
      const node=$('context-gauge');if(!node)return;
      const readout=state.contextReadout,session=identityOf(state.session);
      if(session && !isOpenCode(state.session) && readout?.state==='measured' && Number.isSafeInteger(readout.occupancy_tokens) && readout.occupancy_tokens>=0)
        state.lastContext={...readout,identity:session};
      const known=session && !isOpenCode(state.session) && state.lastContext?.identity===session ? state.lastContext : null;
      const set=(kind,title,fill)=>{if(node.dataset)node.dataset.known=kind;node.title=title;node.setAttribute?.('aria-label',title);
        if(fill==null)node.style?.removeProperty?.('--gauge-fill');else node.style?.setProperty?.('--gauge-fill',fill.toFixed(1));};
      if(archived(state.session))return set('false','Context: none · an archived conversation has no live context',null);
      if(isOpenCode(state.session)) {
        const manager=state.session?.manager;
        if(!manager) {
          const entry=state.tele.get(state.session.id),last=Array.isArray(entry?.segments)?entry.segments.at(-1):null,tokens=Number.isSafeInteger(last?.endTokens)&&last.endTokens>=0?last.endTokens:null;
          if(tokens===null)return set('false','Context: unknown · OpenCode conversations report no context figure here',null);
          const at=typeof last.tEnd==='number' && Number.isFinite(last.tEnd) && last.tEnd>0 ? clock(last.tEnd/1000) : '';
          const title='Context '+tokens.toLocaleString('en-US')+' tokens · window unknown'+(at?' · as of '+at:'')+" · from the Programs pane's telemetry";
          return set('tokens',title,null);
        }
        const c=manager.context||{};
        const tokens=Number.isSafeInteger(c.usedTokens) && c.usedTokens>=0 ? c.usedTokens : null;
        if(tokens===null)return set('false','Context: unknown · OpenCode Manager reported no measured call yet'+(typeof c.basis==='string'&&c.basis?' ('+c.basis+')':''),null);
        const window=Number.isSafeInteger(c.window) && c.window>0 ? c.window : null,percent=window?Math.min(100,100*tokens/window):null;
        const at=typeof c.measuredAt==='number' && Number.isFinite(c.measuredAt) && c.measuredAt>0 ? clock(c.measuredAt/1000) : '';
        const title='Context '+tokens.toLocaleString('en-US')+' tokens'+(window?' of '+window.toLocaleString('en-US')+' ('+percent.toFixed(1)+'%)':' · window unknown')+
          (at?' · as of '+at:'')+' · OpenCode Manager, newest measured assistant call'+(typeof c.basis==='string'&&c.basis?' · '+c.basis:'');
        return set(window?'true':'tokens',title,percent);
      }
      if(!known)return set('false','Context: no figure known yet'+(session && typeof readout?.reason==='string' && readout.reason?' ('+readout.reason.slice(0,160)+')':''),null);
      const tokens=known.occupancy_tokens,window=contextWindow(known);
      const at=typeof known.measured_at==='number' && Number.isFinite(known.measured_at) && known.measured_at>0 ? ' · as of '+clock(known.measured_at) : '';
      const stale=known!==readout && readout?.state!=='measured' ? ' · newest read unknown'+(readout?.reason?': '+String(readout.reason).slice(0,120):'')+' (showing the last known figure)' : '';
      const percent=window ? Math.min(100,100*tokens/window) : null;
      const title='Context '+tokens.toLocaleString('en-US')+' tokens'+(window?' of '+window.toLocaleString('en-US')+' ('+percent.toFixed(1)+'%)':' · window unknown')+
        at+' · last completed model call (input + cache)'+(known.source?' · '+known.source:'')+stale+contextNote(known);
      set(window?'true':'tokens',title,percent);
    }
    // @beacon[
    //   id=opc-pane@managerRowGauge,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=A Claude Manager row's context gauge where its green live dot was (the /m chips' twin): live (writable) is the status-bar pie in a green ring, a plain green dot while no share is known; closed is a gray ring, filled gray with the last share only when the list row's lastContext already carries it. The on-screen session's own last measured figure wins; nothing is fetched for it.,
    // ]
    function managerGauge(row) {
      const open=writable(row),node=element('span',undefined,'manager-gauge'),session=identityOf(row);
      const seen=session && state.lastContext?.identity===session ? state.lastContext : null,listed=row.lastContext;
      const tokens=seen ? seen.occupancy_tokens : listed?.tokens,window=seen ? seen.window_tokens : listed?.window;
      const known=Number.isSafeInteger(tokens) && tokens>=0,percent=known && Number.isSafeInteger(window) && window>0 ? Math.min(100,100*tokens/window) : null;
      const words=(open?'live':'closed')+(percent===null?(known?' · '+tokenCount(tokens)+' context':''):(open?' · ':' · last ')+Math.round(percent)+'%'+(open?' context':''));
      node.dataset.open=String(open);node.dataset.known=String(percent!==null);
      if(percent!==null)node.style?.setProperty?.('--gauge-fill',percent.toFixed(1));
      node.title=words;node.setAttribute?.('role','img');node.setAttribute?.('aria-label',words);
      return node;
    }
    function sourceText() {
      const progress=state.sourceProgress;
      if(!progress || typeof progress!=='object' || !Number.isSafeInteger(progress.indexedBytes) || progress.indexedBytes<0)return '';
      const label=progress.kind==='host-raw'?'raw stream':progress.kind==='native-transcript'?'transcript':'source';
      return megabytes(progress.indexedBytes)+(Number.isSafeInteger(progress.sourceBytes)&&progress.sourceBytes>=0?' / '+megabytes(progress.sourceBytes):'')+' indexed ('+label+')';
    }
    // @beacon[
    //   id=opc-pane@renderClaudeActivity,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Desktop conversation ribbon names the viewed session beside its context pie; a Manager's name opens its Programs family through openManagerRow with no pane change. The single activity line omits routine activity words and background count; hover adds its whole text without losing the existing evidence. With nothing selected it offers newestManagerRow through the same deliberate open path; press/focus targets stay mounted through repaints. Phone Chat stays separate.,
    // ]
    function activity(now=Date.now()) {
      haltBanner(now);
      const banner=$('history-activity');if(!banner)return;
      const row=state.session,live=state.liveState ?? row?.liveState,observed=live?.activity;
      const name=$('history-session-name');if(name){const label=row?sessionName(row):'';text(name,label);name.title=label;name.hidden=!label;paintManagerFamily(name,row);}
      const offered=!row && !sidebarOnly?newestManagerRow():null;
      banner.dataset.offer=String(!!offered);
      if(offered) {
        // Keep the actual press/focus target mounted: the clock and list both repaint this bar.
        let button=$('history-manager-offer');
        if(!button){button=element('button');button.id='history-manager-offer';button.type='button';banner.replaceChildren(button);}
        text(button,'Click here to select '+(isOpenCode(offered)?offered.title:displayName(offered)));
        button.onclick=()=>openManagerRow(offered);
        banner.dataset.state='unknown';banner.dataset.context='none';
        banner.title='No conversation selected. Open this Manager and select it as the validated Send / Refine target, just like its row in Programs.';
        contextGauge();return;
      }
      if(archived(row)) {
        const label='📦 Archived conversation · read-only';
        text(banner,label);banner.dataset.state='archived';banner.dataset.context='none';
        banner.title=label+'\nRead from 📦 History: prompts, answers and a one-line preview of each tool call as they were archived. Nothing live is observed for it.';
        contextGauge();return;
      }
      if(isOpenCode(row)) {
        const fact=ocEvidence(row),at=fact.at ?? state.ocObservedAt,busy=fact.busy,manager=row?.manager;
        const age=Number.isFinite(at)?Math.max(0,Math.floor((now-at)/1000))+' s ago':'not read yet';
        const label=(fact.error?'last read failed: '+String(fact.error).slice(0,160)+' · last good read '+age:'read '+age)+
          (manager?' · '+openCodeContextText(manager.context)+' · target validated':' · view only');
        text(banner,label);banner.dataset.state=busy===true?'busy':busy===false?'idle':'unknown';
        contextGauge();
        banner.dataset.context=manager?(Number.isSafeInteger(manager.context?.usedTokens)?'measured':'unknown'):'none';
        banner.title=label+'\n'+(manager?'OpenCode Manager readback (server validated by its creation and folder witness): busy/idle is observed separately, and context is the newest measured assistant call of this Manager only — never a Claude figure or a global quota.':
          'OpenCode reports only busy or idle; following reads it every '+(busy===true?'second':'3 seconds')+'.');
        return;
      }
      let label='Choose a session';
      if(row && role(row)==='subagent')label='Native subagent transcript';
      else if(row && row.source!=='host')label='Stored history';
      else if(row) {
        const offline=!!state.observationError || ['offline','disconnected','exited','stopped','failed'].includes(live?.state);
        if(goneRow(row))label='gone';
        else if(closedResumableRow(row))label=reconnectable(row)?'closed · resumable (reconnects on Send)':'closed · resumable';
        else if(ended(row))label=sleeping(row)?'sleeping (reconnects on Send)':endedText(row);
        else label=offline?'Offline / observation unavailable':'';
        const at=observed?.lastEventAt;
        // WSL host and Windows browser wall clocks can differ by milliseconds.
        // Small forward skew displays zero; a genuinely future timestamp is unknown.
        label+=(label?' · ':'')+(typeof at==='number'&&Number.isFinite(at)&&at>0&&at*1000<=now+5000?'last event '+Math.max(0,Math.floor((now-at*1000)/1000))+' s ago':'last event time unknown');
        // The host could not confirm this session's model and thinking level; its Sends still go through.
        if(live?.settings_unverified===true && !live.settings_mismatch)label+=' · ⚠ settings unverified';
      }
      const fullLabel=label+contextText();
      text(banner,fullLabel);banner.dataset.state=state.observationError?'unknown':observed?.state || 'unknown';
      contextGauge();
      banner.dataset.context=state.contextReadout?.state || 'none';
      const evidence=typeof state.contextReadout?.label==='string'?state.contextReadout.label:'';
      // A Neon figure's hover adds what its share is of (the planning reference, the reported window, the landing target).
      const note=contextNote(state.contextReadout);
      banner.title=evidence?fullLabel+'\n'+evidence:fullLabel;if(note)banner.title+='\n'+note;
    }
    // A host session halted for a usage-limit lockout (quota-halt.js words it): {halt,line} from liveOf's newest
    // record of this generation, else null. A Manager's line says Send reconnects it; any other role's, its Conductor.
    function haltOf(row,now=Date.now()) {
      const words=globalThis.opcQuotaHalt;
      if(!words || !row || row.source!=='host' || role(row)==='subagent')return null;
      const halt=words.active(liveOf(row),row.generation);
      return halt?{halt,line:words.line(halt,{manager:role(row)==='manager',now})}:null;
    }
    // @beacon[
    //   id=opc-pane@haltBanner,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The conversation's ⛔ usage-limit halt banner under the activity banner: shown while the selected host session's own generation carries quota_halt (one line: window, reset or reset since, what to do), hidden once the next accepted input clears it.,
    // ]
    function haltBanner(now=Date.now()) {
      const node=$('history-halt');if(!node)return;
      const found=isOpenCode(state.session)?null:haltOf(state.session,now),line=found?.line || '';
      if(node.dataset.line===line)return;
      node.dataset.line=line;node.hidden=!line;text(node,line);
    }
    // Sidebar names: the Manager-Session number when the reader found one, else a real
    // title, else a short UUID. The full UUID stays on hover and behind a copy control.
    function sessionName(row) {
      if(isOpenCode(row))return row.title || row.id; // its recorded title, else the bare ses_ id
      if(typeof row?.sessionLabel==='string' && row.sessionLabel)return row.sessionLabel;
      if(typeof row?.title==='string' && row.title && row.title!==row.uuid)return row.title;
      return 'Session '+String(row?.uuid || 'unknown').slice(0,8);
    }
    // The row's second line (line 1 carries the role word). Inside a program the program row
    // already names its Manager Session. A trimmed host row (row.trimmed) says so instead of ended: its live
    // conversation is gone (the page opens empty) and it is kept in 📦 History.
    function sessionStatus(row,inProgram=false) {
      if(isOpenCode(row))return 'opencode · '+(row.busy===true?'busy':row.busy===false?'idle':'activity unknown')+' · view only';
      return (row.source==='host' && goneRow(row) ? 'host · gone' :
        row.source==='host' && row.trimmed===true ? 'host · trimmed into 📦 History' :
        row.source==='host' && closedResumableRow(row) ? 'host · closed · resumable'+(reconnectable(row)?' · Send reconnects it':' · history / context only') :
        `${row.source} · ${row.source==='host' ? ended(row)?(sleeping(row)?'sleeping (reconnects on Send)':'ended'):writable(row)?'live':evidence(row.state ?? row.status) : evidence(row.status)}${writable(row)?' · Send ready':reconnectable(row)?' · Send reconnects it':' · history / context only'}`)+
        (typeof row.managerSession==='string' && realRole(row)!=='manager' && !inProgram?' · for Manager-Session-'+row.managerSession:'')+
        (hostActivityFailure(row)?' · activity unknown ('+hostActivityFailure(row)+')':'');
    }
    // A row's name without the title prefixes the oc_* scripts write ("[ap:CORE]-001 ▸ ⚡ quick worker ·", a
    // programless quick fork's "Manager-Session-NNN ▸ ⚡ quick fork worker ·"): the tree, the breadcrumb or
    // the row's own line already says all of that. A fork keeps one mark: it holds the Manager's conversation, which
    // nothing else on its row says. The mark is what it did, never its title: 🚜 once it launched a program
    // (`launched`: a listed Conductor names it launched_by), else 🍴, the hint's `▸ 🚜 forklift ·` title included.
    // A sub-session's prefix (Manager-Session-084-b) goes too.
    // A Conductor's fork of itself ("[ap:CORE]-NNN ▸ 🍴 Conductor fork · ‹returns›") keeps only what returned: its badge says the rest.
    function shortTitle(text,launched=false) {
      const tail=String(text || '').replace(/^\s*\[ap:[A-Z0-9]+\](?:-\d{3})?\s*(?:·|▸)?\s*/,'').replace(/^\s*Manager-Session-\d{1,6}(?:-[A-Za-z])?\s*(?=▸)/,'').replace(/^\s*▸\s*/,'');
      const fork=/^(?:🚜\s*forklift|(?:⚡\s*)?(?:quick\s+)?fork worker)\s*·\s*([\s\S]*)$/i.exec(tail);
      if(fork)return fork[1].trim()?(launched?'🚜 ':'🍴 ')+fork[1].trim():'';
      return tail.replace(/^(?:🍴\s*Conductor fork|(?:⚡\s*)?(?:quick\s+)?(?:worker|helper|seat))\s*·\s*/i,'').trim();
    }
    // Whether the sidebar tree marks this session as one that launched a program (lineageTree).
    function launchedSession(row) { return state.tree?.byId.get(row?.executionId || row?.id)?.launched===true; }
    // A name chosen with ✎ rename wins exactly as typed; a host seat's script title loses its prefixes.
    function displayName(row,launched=launchedSession(row)) {
      const name=sessionName(row);
      if(isOpenCode(row))return shortTitle(name,launched) || name;
      return row?.nameSource==='chosen' || row?.source!=='host' ? name : shortTitle(name,launched) || name;
    }
    function conductorName(n,title,programTitle,entry) {
      const own=shortTitle(title).replace(/^⚡\s*/,'');
      return (Number.isSafeInteger(n)?'-'+String(n).padStart(3,'0'):'number unknown')+(own && own!==programTitle?' · '+own:'')+(entry==='resume'?' · resumed':'');
    }
    // Role then name (desktop ellipsis, phone inline wrapping), with its count immediately after the name, before activity flags.
    function nameLine(roleName,name,waiting=null,waitingText='waiting',under=null) {
      const line=element('span',undefined,'session-name'),word=element('span',(ROLE_BADGE[roleName] || 'Unknown')+':','role-word');
      word.dataset.role=roleName;line.append(word,element('span',name,'name-text'));
      if(under)line.append(under);
      // Background Waiting is distinct from busy; a foreground helper-wait flag can accompany the spinner.
      if(waiting){const flag=element('span',waitingText,'waiting-flag');flag.title=waiting;line.append(flag);}
      return line;
    }
    // A row's meaning only when it says more than its code (IMPL.primary · builds something new; CONDUCTOR alone).
    function launchMeaning(code,label) {
      if(typeof label!=='string' || !label.trim())return null;
      const words=text=>String(text).toLowerCase().split(/[^a-z0-9]+/).filter(w=>w && !['of','a','an','the','and','or'].includes(w)).map(w=>w.replace(/s$/,''));
      const own=new Set(words(code));return words(label).every(w=>own.has(w))?null:label.trim();
    }
    // @beacon[
    //   id=opc-pane@launchLine,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The programs pane's role line, the second line of a worker, lead seat, helper or quick-worker entry: its launch row (the codebook row its launch was stamped with, or its backfilled history row; the server's LaunchRows puts it on the listed row as launchRow) in its own colour, with the row's short meaning where that says more than the code. Conductors and Managers have none (their role word says it); no recorded row shows nothing, never a guess. Display only.,
    // ]
    function launchLine(launch,roleName) {
      if(!launch || typeof launch.code!=='string' || !launch.code.trim() || roleName==='conductor' || roleName==='manager')return null;
      const line=element('span',undefined,'launch-row'),meaning=launchMeaning(launch.code,launch.label);
      line.append(element('span',launch.code.trim(),'launch-code'));if(meaning)line.append(element('span',' · '+meaning,'launch-meaning'));
      line.title='Launch row '+launch.code.trim()+(typeof launch.label==='string' && launch.label?': '+launch.label:'')+'\n'+
        (launch.source==='read'?'Read from its history (the usage ledger’s backfilled row)':'From its launch stamp')+' · oc.sh stamp --rows lists every row';
      return line;
    }
    function backendChip(backend) {
      const chip=element('span',backend==='opencode'?'OpenCode':backend==='antigravity'?'Neon':'Claude Code','backend-chip');chip.dataset.backend=backend;
      chip.title=backend==='opencode'?(sidebarOnly?'An OpenCode session: tap for a glance; its Read conversation › opens the whole conversation in Chat':'An OpenCode session: click to read its whole conversation here (view only); 💬 opens a quick glance'):
        backend==='antigravity'?(sidebarOnly?'A Neon (Antigravity) session: Read › opens its conversation in Chat (read-only)':'A Neon (Antigravity) session: click to open its conversation here'):
        sidebarOnly?'A Claude Code session: Read › opens its conversation in Chat (read-only)':'A Claude Code session: click to open its conversation here';return chip;
    }
    const shortModel=model=>typeof model==='string' && model?model.split('/').at(-1):null;
    // A recorded model id as Dan reads it: claude-opus-5-5 → Opus 5.5, claude-fable-5-2 → Fable 5.2,
    // claude-3-5-sonnet-20241022 → Sonnet 3.5. Any other id is shown exactly as recorded.
    function modelName(id) {
      if(typeof id!=='string' || !id)return null;
      const cap=s=>s.charAt(0).toUpperCase()+s.slice(1);
      let m=/^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/.exec(id);
      if(m)return cap(m[1])+' '+m[2]+(m[3]!==undefined?'.'+m[3]:'');
      m=/^claude-(\d+)(?:-(\d{1,2}))?-([a-z]+)(?:-\d{8})?$/.exec(id);
      return m?cap(m[3])+' '+m[1]+(m[2]!==undefined?'.'+m[2]:''):id;
    }
    const LEVEL_ORDER=['minimal','low','medium','high','xhigh','max'];
    // @beacon[
    //   id=opc-pane@turnFactsParts,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Sidebar model/thinking facts: the models (up to three, else "multiple models") and levels a session's own turns recorded, from the server's fully read transcript ledger only; levels only when every turn recorded one, nothing at all while unread.,
    // ]
    function factsParts(facts) {
      if(!facts || facts.status!=='complete' || facts.modelsComplete!==true || !Array.isArray(facts.models) || !facts.models.length)return null;
      const names=[...new Set(facts.models.map(modelName).filter(Boolean))];
      const rank=level=>{const i=LEVEL_ORDER.indexOf(level);return i<0?LEVEL_ORDER.length:i;};
      const levels=facts.levelsComplete===true && Array.isArray(facts.levels) ? [...new Set(facts.levels.filter(l=>typeof l==='string' && l))].sort((a,b)=>rank(a)-rank(b)) : [];
      return {models:names.length>3?'multiple models':names.join(', '),levels:levels.length<=3?levels:[],
        title:'Recorded by its own turns: '+facts.models.join(', ')+(levels.length?' · thinking '+levels.join(', '):' · thinking level not recorded for every turn')};
    }
    // Eastern time for the sidebar hover, DST-correct: "Thu Oct 15, 7:02 PM ET" (a past year is named).
    function easternTime(seconds) {
      if(typeof seconds!=='number' || !Number.isFinite(seconds) || seconds<=0)return null;
      try {
        const zone='America/New_York',parts={};
        for(const p of new Intl.DateTimeFormat('en-US',{timeZone:zone,weekday:'short',month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',hour12:true}).formatToParts(new Date(seconds*1000)))parts[p.type]=p.value;
        const year=new Intl.DateTimeFormat('en-US',{timeZone:zone,year:'numeric'}).format(new Date(Date.now()));
        return `${parts.weekday} ${parts.month} ${parts.day}${parts.year!==year?', '+parts.year:''}, ${parts.hour}:${parts.minute} ${String(parts.dayPeriod || '').toUpperCase()} ET`;
      } catch(_) {return null;}
    }
    // @beacon[
    //   id=opc-pane@turnTimes,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The first two sidebar hover lines: first and latest turn in Eastern time, before the existing details; unread or unrecorded ends say unknown. Program estimates disclose their inventory-only basis on the new meters.,
    // ]
    function turnTimes(firstAt,lastAt,why='unknown') {
      const first=easternTime(firstAt),last=easternTime(lastAt);
      return (first?'First: '+first:'first turn: '+why)+'\n'+(last?'Last: '+last:'last turn: '+why);
    }
    // A Claude row's turn times, from its fully read transcript ledger (turnFacts).
    function claudeTurnTimes(row) {
      const f=row?.turnFacts;
      return turnTimes(f?.firstAt,f?.lastAt,f?.status==='scanning'?'unknown (transcript still being read)':'unknown');
    }
    // "2026-10-18 23:52 ET": Eastern (America/New_York, so EDT/EST), 24-hour; unknown → null.
    function easternStamp(seconds) {
      if(typeof seconds!=='number' || !Number.isFinite(seconds) || seconds<=0)return null;
      try {
        const p={};for(const x of new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date(seconds*1000)))p[x.type]=x.value;
        return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute} ET`;
      } catch(_) {return null;}
    }
    // @beacon[
    //   id=opc-pane@rowTimes,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The "(first 2026-10-08 21:14 ET · last 2026-10-18 23:52 ET)" parenthetical in Eastern time: on a session row's status line right of its models (its own first and latest turn), and on a program row's meta line (earliest start and latest activity from programFacts, a disclosed host or stamp fallback when the turn ledger is missing); an end not known yet reads "—"; nothing at all while neither is known. Wraps only between its two halves, so a narrow list moves it down instead of cutting the models or a time.,
    // ]
    function rowTimes(firstAt,lastAt,hover,basis='Its own first and latest turn (a prompt, answer, tool call or result), Eastern time') {
      const first=easternStamp(firstAt),last=easternStamp(lastAt);
      if(!first && !last)return null;
      // Two unbreakable halves: a row too narrow for the whole wraps between them, never inside a time.
      const span=element('span',undefined,'session-times');
      span.append(element('span','(first '+(first || '—')+' ·','times-part'),element('span',' '),element('span','last '+(last || '—')+')','times-part'));
      span.title=hover+'\n'+basis;
      return span;
    }
    const dollars=value=>typeof value==='number' && Number.isFinite(value) && value>=0?'$'+value.toFixed(value<1?3:2):null;
    // The desktop ⊟'s first-state tooltip (sessions.html carries the same text before the first render).
    const COLLAPSE_TITLE='Close every program and freestanding tree (what is inside them stays as it was) and fold the home sections; Running now stays open. Click again for only what is running';
    // The home section of the freestanding forest (quick workers and helpers outside any program, both backends).
    const QUICK_SECTION=Object.freeze({key:'folder:quick-worker',label:'Quick workers and helpers · quick-worker',
      title:'Quick workers a Manager started outside any program, Claude Code and OpenCode, newest first, each helper under its lead (a helper whose lead is not listed sits at section level, with a note); a transcript with no host record is listed here when its working folder is quick-worker.'});
    // A Manager's forklifts: its forks that launched a program (whatever the call's --forklift hint), right after Quick
    // workers. The key and label stay: collapse state is stored under the key.
    const FORKLIFT_SECTION=Object.freeze({key:'folder:forklifts',label:'Forklifts',
      title:'Forks of a Manager that launched one or more programs (🚜). Each program is listed under Quick or Full programs, exactly as without a forklift.'});
    const MANAGER_SECTION=Object.freeze({key:'managers',label:'Manager Sessions',
      title:'Manager conversations on Claude Code or OpenCode: by Manager-Session number, highest first, each primary followed by its sub-sessions (a first); names without a number last, newest first. A green dot marks the live ones; it never moves a row. Native registry roles and actual OpenCode root Manager agents decide who is listed; a name only orders, never confers authority.'});
    const MANAGER_FOLDER_SECTION=Object.freeze({key:'folder:manager-sessions',label:'manager-sessions folder · not Managers',title:'Sessions in the manager-sessions working folder that are not identified as Managers.'});
    const OTHER_SECTION=Object.freeze({key:'other',label:'Other',title:'Every other session outside a program or the recognised Manager/quick-worker groups; each row keeps its working folder on hover.'});
    // Section filters are a projection of the whole view, never another placement policy.
    const RUNNING_FILTER='section:programs:running';
    const sectionKey=filter=>filter.startsWith('section:')?filter.slice(8):null;
    const wholeFilter=filter=>filter==='all' || filter==='showcase' || !!sectionKey(filter);
    // Structural home groups: true Managers, quick workers and helpers, the manager-sessions
    // workspace, then one catch-all. The role decides; the working folder only where no role is
    // known (label-less history). Arbitrary folder names never create sections or need an allowlist.
    // @beacon[
    //   id=opc-pane@groupOf,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The shared home-section definitions for standalone rows and section filters: actual Manager inventory or native role places Managers together quick workers/helpers keep their section and folders classify other rows. A Manager's own subagent tree stays with it never among quick workers.,
    // ]
    function groupOf(row) {
      const real=isOpenCode(row) && row.kind==='manager'?'manager':realRole(row);
      if(real==='manager')return MANAGER_SECTION;
      if(real==='quick-worker' || real==='helper')return QUICK_SECTION;
      const cwd=String(row.cwd || 'unknown'),leaf=cwd.split(/[\\/]/).filter(Boolean).at(-1) || cwd;
      if(leaf==='quick-worker')return QUICK_SECTION;
      if(leaf==='manager-sessions')return MANAGER_FOLDER_SECTION;
      return OTHER_SECTION;
    }
    // @beacon[
    //   id=opc-pane@forestSection,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The home section of a freestanding tree, by its root: an OpenCode Manager's subagent tree stays with the Managers; a root that launched a program (lineageTree's mark: a listed Conductor's launched_by names it) gets Forklifts, whatever its title or --forklift hint; every other one, Quick workers. The program a forklift launches is placed by its own registry, never under it.,
    // ]
    function forestSection(it) {
      let root=it;while(root.parent)root=root.parent;
      if(root.backend==='opencode' && root.lin.kind==='manager')return MANAGER_SECTION;
      return root.launched?FORKLIFT_SECTION:QUICK_SECTION;
    }
    // @beacon[
    //   id=opc-pane@liveOf,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Merge canonical observations by source clock: OpenCode's fast Room projection may supersede its slow inventory, never its native busy facts. Host same-generation activity and selected or watched-parent reads keep their existing precedence; older reads cannot relight work.,
    // ]
    function liveOf(row) {
      if(!row)return {};
      let listed={...row,...(row.liveState && typeof row.liveState==='object' ? row.liveState : {})},at=state.inventoryAt||0;
      if(isOpenCode(row) || typeof row.id==='string' && row.id.startsWith('ses_')) {
        const activity=state.ocActivity,projection=activity?.projections?.[row.id];
        if(projection?.projected===true && !activity.error && Number.isFinite(activity.observedAt) &&
            Date.now()-activity.observedAt<=OC_EVIDENCE_MS &&
            activity.observedAt>=(state.oc.observedAt || 0))listed={...listed,...projection};
        return listed;
      }
      const observed=state.hostActivity.get(row.executionId),fresh=observed?.row;
      if(row.source==='host' && fresh && fresh.generation===row.generation && observed.at>at){listed={...listed,...fresh.liveState};at=observed.at;}
      if(state.session?.sessionRef===row.sessionRef && state.liveState && (state.liveStateAt||0)>=at)return {...listed,...state.liveState};
      if(state.childParent && role(state.childParent)!=='subagent' && role(row)!=='subagent' && identityOf(state.childParent)===identityOf(row) &&
          state.parentLive && (state.parentLiveAt||0)>=at)return {...listed,...state.parentLive};
      return listed;
    }
    function hostActivityFailure(row) {
      const failed=state.hostActivityFailure;if(row?.source!=='host' || archived(row))return null;
      // An explicit server observation outranks local age: a degraded feed's concrete reasons are the answer.
      const obs=state.claudeObservation;
      if(obs && typeof obs.status==='string' && (obs.status==='unknown' ||
          (obs.status==='stale' && obs.coverage?.[hostBackend(row)]!=='ok')))
        return (Array.isArray(obs.reasons)?obs.reasons.filter(Boolean):[]).join('; ') || 'Room observation degraded';
      const selected=state.session?.sessionRef===row.sessionRef?state.liveStateAt || 0:0;
      const parent=identityOf(state.childParent)===identityOf(row)?state.parentLiveAt || 0:0;
      const observed=state.hostActivity.get(row.executionId),same=observed?.row?.generation===row.generation?observed:null;
      const at=Math.max(state.inventoryAt || 0,same?.at || 0,selected,parent);
      if(same?.error && same.at>=Math.max(state.inventoryAt || 0,selected,parent))return same.error;
      if(failed && at<=failed.at)return failed.error;
      return !at?'loading current activity':Date.now()-at>OC_EVIDENCE_MS?'last observation stale; refreshing':null;
    }
    // @beacon[
    //   id=opc-pane@activeNow,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Claude busy primitive for sidebarActivity: only Room's server-projected turn_live/phase (running/starting/recovering) light it; a missing or canonical-unknown projection stays unknown and is never recomputed from raw primary_turn_open or pending_message_uuids. Streamed activity, process_kept and subagents never light it. A host feed whose server observation is unknown, or stale for this row's backend, arrives as hostActivityFailure and keeps the row not-busy.,
    // ]
    // One rule: Room's projected turn is the only turn authority. Raw host evidence is not a
    // fallback; without a projection the answer is unknown. Streamed activity is not a turn signal.
    function activeNow(row) {
      if(row?.source!=='host' || ended(row) || hostActivityFailure(row))return false;
      const live=liveOf(row);
      // Room is the only authority: a row with no projection (or a canonical unknown) stays
      // unknown, never a guess from raw primary_turn_open / pending_message_uuids.
      return live.projected===true && live.turn_live===true && live.phase!=='unknown' && live.phase!=='waiting';
    }
    // Background tasks still open, from the same newest host evidence as the busy primitive.
    function backgroundCount(row) {
      if(hostActivityFailure(row))return null;
      const tasks=liveOf(row).background_tasks;
      return tasks && typeof tasks==='object' && !Array.isArray(tasks) && !tasks.status ? Object.keys(tasks).length : 0;
    }
    // @beacon[
    //   id=opc-pane@waitingNow,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Claude waiting primitive for sidebarActivity: only Room's server-projected phase 'waiting' (a Neon bg-wait with an empty pending list and no primary_turn_open still waits); a missing or canonical-unknown projection stays unknown and is never recomputed from background_tasks. host fields from liveOf only, never streamed activity.,
    // ]
    function waitingNow(row) {
      if(row?.source!=='host' || ended(row) || activeNow(row))return false;
      const live=liveOf(row);
      // The projected phase is the only authority; no background_tasks recomputation stands in.
      return live.projected===true && live.turn_live===true && live.phase==='waiting';
    }

    // @beacon[
    //   id=opc-pane@WAIT_RECOGNISERS,
    //   slice_labels=opc-pane,
    //   kind=span,
    //   comment=Owned-script wait recognisers shared by Claude background tasks and OpenCode owned shells/foreground calls; literal executable argv and shell/env/timeout wrappers distinguish actual waits from echoed examples. Background seat waits are doorbells; foreground waits stay busy.,
    // ]
    const WAIT_RECOGNISERS=Object.freeze([
      {kind:'doorbell', flag:'🔔 Doorbell', pattern:/\boc(?:_seat\.(?:sh|py)["']?\s+wait|\.sh["']?\s+seat\s+wait)\s+["']?((?:cc-|ses_)[A-Za-z0-9_-]+)/, note:'not blocking: wakes when that session stops'},
      {kind:'map-refresh', flag:'🗺️ Map refresh', pattern:/\boc_map_refresh\.sh["']?\s+["']?([0-9A-Fa-f-]{8,36})/, note:'the governed source-map refresh'},
    ]);
    // Identify our executable argv, not an echoed command or a test fixture string. This is a
    // display recogniser, not a shell evaluator: dynamic variables simply have no named target.
    function commandWaits(command) {
      const found=[],segments=[];let words=[],word='',quote=null,started=false;
      const token=()=>{if(started)words.push(word);word='';started=false;};
      const segment=()=>{token();if(words.length)segments.push(words);words=[];};
      for(let i=0;i<command.length;i++) {
        const c=command[i];
        if(c==='\\' && quote!=="'" && i+1<command.length){word+=command[++i];started=true;continue;}
        if(quote){if(c===quote)quote=null;else word+=c;continue;}
        if(c==='"' || c==="'"){quote=c;started=true;continue;}
        if(c==='#' && !started){while(i<command.length && command[i]!=='\n')i++;segment();continue;}
        if(';|&()\n'.includes(c)){segment();continue;}
        if(/\s/.test(c)){token();continue;}
        word+=c;started=true;
      }
      segment();
      const base=s=>String(s || '').split(/[\\/]/).at(-1),assignment=s=>/^[A-Za-z_]\w*=/.test(s || '');
      for(let args of segments) {
        args=[...args];while(assignment(args[0]) || ['do','then','exec','command'].includes(args[0]))args.shift();
        if(base(args[0])==='env') {
          args.shift();while(args.length && (args[0].startsWith('-') || assignment(args[0]))) {
            const flag=args.shift();if(['-u','--unset','-C','--chdir'].includes(flag))args.shift();
          }
        }
        if(base(args[0])==='timeout') {
          args.shift();while(args[0]?.startsWith('-')){const flag=args.shift();if(['-s','--signal','-k','--kill-after'].includes(flag))args.shift();}
          args.shift();
        }
        if(['bash','sh','python','python3'].includes(base(args[0]))) {
          args.shift();let nested=false;
          while(args[0]?.startsWith('-')){const flag=args.shift();if(/^-[a-z]*c[a-z]*$/.test(flag)){nested=true;break;}}
          if(nested){if(args[0] && args[0]!==command)found.push(...commandWaits(args[0]));continue;}
        }
        const executable=base(args[0]);if(!['oc.sh','oc_seat.sh','oc_seat.py','oc_map_refresh.sh'].includes(executable))continue;
        const invocation=[executable,...args.slice(1)].join(' ');
        for(const recogniser of WAIT_RECOGNISERS){const match=invocation.match(recogniser.pattern);if(match)found.push({recogniser,match});}
      }
      return found;
    }
    // @beacon-close[
    //   id=opc-pane@WAIT_RECOGNISERS,
    // ]
    function waitsOf(row) {
      const oc=typeof row?.id==='string' && row.id.startsWith('ses_');
      const tasks=oc ?
        ocEvidence(row).shells.map(shell=>({started_at:shell.time,tool_input:{command:shell.command,name:'shell'}})) :
        row?.source==='host'?liveOf(row).background_tasks:null;
      if(!tasks || typeof tasks!=='object' || (!oc && Array.isArray(tasks)) || tasks.status)return [];
      return Object.values(tasks).map(task=>{
        const command=typeof task?.tool_input?.command==='string'?task.tool_input.command:'';
        const recognised=commandWaits(command)[0];
        return {task,recogniser:recognised?.recogniser || null,match:recognised?.match || null};
      });
    }
    // Newer evidence wins, never the completion time of the slow inventory request. Unknown is
    // not idle: keep the last observation available on hover, but don't spin it forever.
    function ocEvidence(row) {
      if(archived(row))return {busy:false,calls:[],shells:[],at:null,error:null,stale:false}; // as archived: idle, nothing to observe
      const a=state.ocActivity,now=Date.now();let fact=null;
      if(a){const detail=a.sessions.get(row.id);fact={busy:a.active.has(row.id),at:a.observedAt,error:a.error,calls:detail?.toolStatus==='unavailable'?null:detail?.runningCalls || [],toolStatus:detail?.toolStatus};}
      if(ocSelected(row.id) && Number.isFinite(state.ocObservedAt) && (!fact || state.ocObservedAt>=fact.at))
        fact={busy:state.ocBusyFact,at:state.ocObservedAt,error:state.observationError,calls:state.ocRunningCalls || []};
      if(!fact){const error=ocSelected(row.id) && state.observationError || state.oc.error;
        const at=state.oc.observedAt,stale=state.oc.stale || error || !Number.isFinite(at) || now-at>OC_EVIDENCE_MS;
        fact={busy:stale?null:typeof row.busy==='boolean'?row.busy:null,calls:[],at,error,stale:!!stale};}
      const stale=!!fact.stale || !!fact.error || !Number.isFinite(fact.at) || now-fact.at>OC_EVIDENCE_MS;
      // Shells have their OWN source clock. A newer conversation busy read must
      // not erase an idle owner's independently observed long-lived shell.
      const detail=a?.sessions.get(row.id),scope=a?.shellLocations?.get(row.directory ?? null);
      const shellAt=Number.isFinite(detail?.shellObservedAt)?detail.shellObservedAt*1000:scope?.observedAt*1000;
      const shellError=a?.shellLocations ? a.error || (detail?.runningShells?.length?null:scope?.status!=='complete'?
        scope?.error || 'shell location not checked yet':null) || (!Number.isFinite(shellAt) || now-shellAt>OC_EVIDENCE_MS?'shell observation stale; refreshing':null) : null;
      const shells=!shellError && Number.isFinite(shellAt) && now-shellAt<=OC_EVIDENCE_MS && Array.isArray(detail?.runningShells)?detail.runningShells:[];
      return {...fact,busy:stale?null:fact.busy,calls:stale?[]:fact.calls,stale,shells,shellAt,shellError};
    }
    function ocBusy(it) { return ocEvidence(it.row).busy===true; }
    function blockingWaits(row) {
      const fact=ocEvidence(row);
      if(fact.busy!==true)return [];
      return (Array.isArray(fact.calls)?fact.calls:[]).flatMap(call=>typeof call.command==='string'?commandWaits(call.command).map(wait=>({...wait,call,blocking:true})):[]);
    }
    function waitTarget(sid) {
      const oc=state.oc.rows.find(r=>r.id===sid),row=state.inventory.find(r=>r.executionId===sid) || oc;
      return {row,oc,name:row?(oc?shortTitle(row.title) || row.title || sid:displayName(row)):sid};
    }
    function waitDescription(wait) {
      const {recogniser,match}=wait;
      if(recogniser.kind==='map-refresh')return '🗺️ map refresh of folder '+match[1].slice(0,8)+(wait.blocking?' · blocking foreground call':'')+' · since '+(clock(wait.call?.time ?? wait.task?.started_at) || 'not recorded');
      const sid=match[1],{row,oc,name}=waitTarget(sid),word=row?(oc?ROLE_BADGE[nodeRole({backend:'opencode',row})]:roleLabel(row)):'not listed';
      const core=row?.lineage?.program || row?.program,free=!!state.tree?.byId.get(sid)?.home.forest;
      return '🔔 waits on '+(row || wait.blocking?name:'not listed')+' · '+word+(wait.blocking?' · '+sid:'')+' · '+(core?'[ap:'+core+']':free?'no program':'program not recorded')+' · '+
        (row?.socket?'socket '+row.socket:'socket not recorded')+' — '+(wait.blocking?'blocking foreground wait: this session stays busy until the command returns':recogniser.note);
    }
    // Separate links below the row, not interactive controls nested inside its open button.
    function waitLinks(waits) {
      const seen=new Set(),box=element('div',undefined,'session-waits');
      for(const wait of waits) {
        if(wait.recogniser?.kind!=='doorbell' || seen.has(wait.match[1]))continue;
        const sid=wait.match[1];seen.add(sid);const {row,oc,name}=waitTarget(sid);
        const link=element('span','↳ '+name,'wait-target');link.title=waitDescription(wait);
        const open=sid.startsWith('ses_')?{backend:'opencode',id:sid,title:row?.title || sid,label:'OpenCode'}:row?claudeOpen(row,displayName(row)):null;
        if(sidebarOnly && open) {
          const chip=readChip(open,'↳ '+name,'wait-target');chip.title=link.title;box.append(chip);
        } else {
          if(open)pressable(link,()=>{showPane('conversation');sid.startsWith('ses_')?void openOpenCode(oc || sid):void browse(row);});
          box.append(link);
        }
      }
      return seen.size?box:null;
    }
    const OC_WAITING_NOTE='Its own turn is idle; this waiting state is a best guess from busy or waiting work in its launch descendants, not proof of an explicit join.';
    // @beacon[
    //   id=opc-pane@sidebarActivity,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One activity map drives badges, counts and Running now from canonical Room projections; stale OpenCode evidence stays disclosed and quiet. A known-idle projected OpenCode parent with active descendants is explicitly waiting by best effort, never quiet with an inferred flag; raw busy cannot revive unknown work. A host row under a degraded observation carries own:'unknown', unknown:true and the server's reason with any:false, never quiet and never busy.,
    // ]
    function sidebarActivity(tree,roots) {
      const map=new Map(),parents=new Set();
      const entry=(own='quiet',kids={busy:0,waiting:0},agents=0)=>({own,kids,agents,any:own!=='quiet' || kids.busy+kids.waiting+agents>0});
      // state.inventory's subagent rows by parent UUID, in list order: one pass over the list as it stands for this call,
      // so nativeAgents reads each parent's rows instead of scanning the whole list once per session. Never kept.
      const subagentsOf=new Map();
      for(const r of state.inventory)if(role(r)==='subagent'){const rows=subagentsOf.get(r.parentUuid);if(rows)rows.push(r);else subagentsOf.set(r.parentUuid,[r]);}
      const nativeAgents=parent=>{
        const identity=identityOf(parent),running=runningAgents(parent);parents.add(identity);
        const rows=[...(subagentsOf.get(parent.uuid) || []),
          ...(state.childCache.get(parent.sessionRef)?.rows || []),...(identityOf(state.childParent)===identity?state.children:[])];
        const ids=new Set([...running,...rows.map(r=>r.agentId).filter(id=>typeof id==='string')]);
        for(const id of ids)map.set('a:'+identity+':'+id,entry(running.has(id)?'busy':'quiet'));
        return running.size;
      };
      const sumKids=children=>{
        const kids={busy:0,waiting:0};
        for(const child of children){const e=map.get(child.key);kids.busy+=Number(e.own==='busy')+e.kids.busy+e.agents;kids.waiting+=Number(e.own==='waiting')+e.kids.waiting;}
        return kids;
      };
      const visit=it=>{
        for(const child of it.children)visit(child);
        const fact=it.backend==='opencode'?ocEvidence(it.row):null;
        const ocLive=it.backend==='opencode'?liveOf(it.row):null;
        const inferred=!!fact && !fact.stale && ocLive.projected===true && ocLive.phase!=='unknown' &&
          ocLive.turn_live===false && it.children.some(c=>map.get(c.key).any);
        // The descendant guess applies only to a canonically idle parent. Unknown is not idle.
        const ocOwn=!fact?null:(!fact.stale && ocLive.projected===true && ocLive.phase!=='unknown'
          ? (ocLive.turn_live===true ? (ocLive.phase==='waiting'?'waiting':'busy') : inferred?'waiting':'quiet')
          : 'quiet');   // no projection: unknown, never the native busy fact
        const own=fact ? ocOwn :
          activeNow(it.row)?'busy':waitingNow(it.row)?'waiting':'quiet';
        const kids=sumKids(it.children),agents=it.backend==='claude'?nativeAgents(it.row):0;
        // A degraded host feed is its own state: not busy, not waiting, and never quietly healthy.
        const failure=hostActivityFailure(it.row);
        map.set(it.key,failure?{own:'unknown',kids,agents,any:false,unknown:true,error:failure}:{...entry(own,kids,agents),inferred});
      };
      for(const p of tree.programs){for(const it of p.top)visit(it);map.set(p.key,entry('quiet',sumKids(p.top)));}
      for(const it of tree.forest?.top || [])visit(it);
      for(const row of roots){
        const own=activeNow(row)?'busy':waitingNow(row)?'waiting':'quiet',agents=nativeAgents(row),failure=hostActivityFailure(row);
        map.set('r:'+identityOf(row),failure?{own:'unknown',kids:{busy:0,waiting:0},agents,any:false,unknown:true,error:failure}:entry(own,undefined,agents));
      }
      // The watched native list may be detached (its parent is not in this inventory).
      if(state.childParent && !parents.has(identityOf(state.childParent)))nativeAgents(state.childParent);
      return map;
    }
    function activityOf(key) { return state.activity.get(key) || {own:'quiet',kids:{busy:0,waiting:0},agents:0,any:false}; }
    function rollupBadge(entry,{treeHidden,agentsHidden}) {
      const busy=(treeHidden?entry.kids.busy:0)+(agentsHidden?entry.agents:0),waiting=treeHidden?entry.kids.waiting:0;
      if(!busy && !waiting)return null;
      const text=[busy?busy+' busy':null,waiting?waiting+' waiting':null].filter(Boolean).join(' · '),badge=element('span',text,'rollup-badge');
      badge.dataset.state=waiting?'waiting':'busy';
      badge.title='Under this row: '+text+'. Busy = the yellow spinner (a turn is open). Waiting = its turn is closed while a background task runs (not blocked).';
      // Backend provenance only: counts/states still come exclusively from the activity entries.
      if(treeHidden && [...(state.tree?.byId.values() || [])].some(it=>activityOf(it.key).inferred &&
          (state.tree.ancestors.get(it.key) || []).some(key=>activityOf(key)===entry)))badge.title+=' OpenCode waiting is a best guess.';
      return badge;
    }
    // A session's identity that survives a pane-server restart (its handles do not): the host
    // execution, else the transcript (source + UUID), a subagent by its parent and agent. An
    // OpenCode conversation is its ses_ id, decided before any Claude role logic; an archived one on screen is its key.
    function identityOf(row) {
      if(!row)return null;
      if(row.backend==='history')return 'history:'+row.key;
      if(isOpenCode(row))return 'opencode:'+row.id;
      if(role(row)==='subagent')return typeof row.agentId==='string'?'sub:'+row.parentUuid+':'+row.agentId:'ref:'+row.sessionRef;
      return row.source==='host' && typeof row.executionId==='string' ? 'host:'+row.executionId : 'native:'+row.source+':'+row.uuid;
    }
    // The row whose conversation is on screen, also after a restart re-issued every handle.
    function isSelected(row) { return !!state.session && !!row && isOpenCode(state.session)===isOpenCode(row) && (state.session.sessionRef===row.sessionRef || identityOf(state.session)===identityOf(row)); }
    // One conversation, one find-again star: History's permanent key is the live key too.
    function starKey(row) {
      if(archived(row) && HISTORY_KEY.test(row.archived?.key || ''))return 'session:'+row.archived.key;
      if(isOpenCode(row) && /^ses_[A-Za-z0-9]+$/.test(row.id || ''))return 'session:opencode:'+row.id;
      const uuid=role(row)==='subagent'?row.parentUuid:row.uuid;
      if(!CLAUDE_UUID.test(uuid || ''))return null;
      if(isAntigravity(row))return 'session:antigravity:agy-'+uuid;
      if(role(row)==='subagent')return /^[A-Za-z0-9_-]+$/.test(row.agentId || '')?'session:claude:cc-'+uuid+'/agent-'+row.agentId:null;
      return 'session:claude:cc-'+uuid;
    }
    // Positive evidence only, frozen before the live list is cleared. An absent mark means unknown, not trimmed.
    function alsoLive(key) {
      if(!state.archive?.liveUnits?.has(key))return null;
      const mark=element('span',' · also live','history-also-live');
      mark.title="Also present in this browser's last loaded live list; not a new availability check. No marker does not mean trimmed.";
      return mark;
    }
    // Visual pins deliberately share only the canonical identity grammar with ★, never its store or writes.
    function showcaseKey(entry) { return entry.key.startsWith('p:')?'program:'+entry.core:entry.node?.backend==='opencode'?'session:opencode:'+entry.node.row.id:starKey(entry.row || entry.node?.row); }
    function showcaseButton(key) {
      if(state.archive || !key)return null;
      const on=Object.hasOwn(state.showcase,key),button=element('span','📌','session-showcase');
      button.classList.toggle('showcased',on);button.dataset.showcase=key;
      button.title=(on?'Unpin from Pinned':'Pin to Pinned')+' · visual only; stars and cards stay unchanged';
      button.setAttribute('aria-label',on?'Unpin from Pinned':'Pin to Pinned');button.setAttribute('aria-pressed',String(on));
      pressable(button,()=>void toggleShowcase(key));return button;
    }
    // The rows' marks, one opcMarks kind each (null on a page without marks.js: no ★, 📌, 🔖 or 📝 controls).
    const marks=globalThis.opcMarks?{stars:opcMarks.kind('stars'),showcase:opcMarks.kind('showcase'),bookmarks:opcMarks.kind('bookmarks'),notes:opcMarks.kind('session-notes')}:null;
    // @beacon[
    //   id=opc-marks@sidebarMarks,
    //   slice_labels=opc-pane,opc-marks,
    //   kind=ast,
    //   comment=The Programs rows' marks (★ stars, 📌 pins, 🔖 bookmarks, 📝 session notes) on the marks layer: one opcMarks kind each, one client and one cadence. adoptMarks copies each kind into the rows' view. starsAvailable and sessionNotesAvailable stay true while a read is unavailable, so the controls stay and the last list remains; false only for an older server's 404. A seal or Cards Clear/Undo re-reads with recoverRead.,
    // ]
    function adoptMarks() {
      if(!marks)return;
      const known=kind=>kind.gone()?false:(kind.available || kind.status?.()==='unavailable')?true:null;
      state.stars=marks.stars.entries();state.starsAvailable=known(marks.stars);
      state.showcase=marks.showcase.entries();state.bookmarks=marks.bookmarks.entries();
      state.sessionNotes=marks.notes.entries();state.sessionNotesAvailable=known(marks.notes);
    }
    if(marks)for(const kind of Object.values(marks))kind.subscribe(()=>{adoptMarks();inventory();});
    // A read now (a seal that cleared stars, a card's Clear or Undo; callers of the page's API): the kind's own read, with rev.
    // A read now after an out-of-band write (a seal, Cards Clear or Undo): recoverRead, so a same-stamp restore is visible.
    const readNow=kind=>kind?.recoverRead?.() || kind?.refresh?.();
    const loadStars=()=>readNow(marks?.stars),loadShowcase=()=>readNow(marks?.showcase),loadBookmarks=()=>readNow(marks?.bookmarks),loadSessionNotes=()=>readNow(marks?.notes);
    // @beacon[
    //   id=opc-pane@toggleShowcase,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Live-list visual pin/unpin through the marks layer's showcase kind (Library sidebar-showcase.json): optimistic, serialized and rolled back with one short note by marks.js; History offers no pin. No favorites/card or program-record mutation.,
    // ]
    async function toggleShowcase(key) {
      if(state.archive || !marks)return;
      const done=Object.hasOwn(state.showcase,key)?marks.showcase.remove(key):marks.showcase.set(key,{});
      inventory(true);await done;inventory(true);
    }
    function bookmarkButton(key) {
      const on=Object.hasOwn(state.bookmarks,key),button=element('span','🔖','program-bookmark');
      button.dataset.bookmark=key;button.dataset.menuLabel=on?'Remove bookmark':'Bookmark';
      button.title=(on?'Remove bookmark':'Bookmark this program')+' · find it again, live or in History; no Cards, live-list or trimming effect';
      button.setAttribute('aria-label',button.dataset.menuLabel);button.setAttribute('aria-pressed',String(on));
      pressable(button,()=>void toggleBookmark(key));return button;
    }
    // @beacon[
    //   id=opc-pane@toggleBookmark,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=Shared live/History program bookmark toggle through the marks layer's bookmarks kind (Library program-bookmarks.json): optimistic, serialized and rolled back with one short note by marks.js; source switches never cancel a find-again mark. No stars cards showcase membership or trim writes.,
    // ]
    async function toggleBookmark(key) {
      if(!marks)return;
      const done=Object.hasOwn(state.bookmarks,key)?marks.bookmarks.remove(key):marks.bookmarks.set(key,{});
      inventory(true);await done;inventory(true);
    }
    function sessionNote(key) {
      const note=key && Object.hasOwn(state.sessionNotes,key)?state.sessionNotes[key]?.note:null;
      return typeof note==='string'?note:'';
    }
    // @beacon[
    //   id=opc-pane@saveSessionNote,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=The Edit Note window's Save for a session note, live and History alike, through the marks layer's session-notes kind. Forwards the captured base, exact text and operation id (retry when the editor says so); an empty note is that same save, not a base-less remove. The row shows the projected note, then the store's answer, so a kept-both current replaces an optimistic submitted text. A failure restores the row and rejects. No star, Cards or live-list effect.,
    // ]
    function sessionNoteId() {
      try{if(globalThis.crypto?.randomUUID)return globalThis.crypto.randomUUID();}catch(_){/* no UUID */}
      return 'op-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,12);
    }
    function sessionCapture(key,textOrCapture) {
      if(textOrCapture && typeof textOrCapture==='object' && typeof textOrCapture.text==='string')return textOrCapture;
      return {text:String(textOrCapture ?? ''),base:sessionNote(key),operationId:sessionNoteId(),retry:false};
    }
    function sessionBody(capture) {
      const body={text:String(capture.text ?? '')};
      if(typeof capture.base==='string')body.base=capture.base;
      if(typeof capture.operationId==='string' && capture.operationId)body.operationId=capture.operationId;
      if(capture.retry===true)body.retry=true;
      if(Array.isArray(capture.parts) && capture.parts.length)body.parts=capture.parts;
      return body;
    }
    async function saveSessionNote(key,textOrCapture) {
      if(typeof key!=='string' || !key.startsWith('session:'))throw Error('this row has no permanent session key');
      if(!marks)throw Error('session notes need the page reloaded');
      const capture=sessionCapture(key,textOrCapture),body=sessionBody(capture);
      const done=marks.notes.set(key,body);inventory(true);
      const saved=await done;inventory(true);
      if(!saved){const error=Error(marks.notes.error() || 'the note was not saved');error.received=marks.notes.received?.() !== false;throw error;}
      const result=marks.notes.noteResult?.()?.[key];
      if(result?.keptVersionId || result?.outcome==='keptBoth' || result?.outcome==='merged'){
        globalThis.opcNoteEditor?.noteAvailability?.(key);void globalThis.opcNoteEditor?.loadVersions?.(key);
      }
      return result || true;
    }
    // The Edit Note window (note-editor.js): this page's own; the phone's Programs frame asks /m around it, as for ★ Starred.
    function noteEditor() {
      if(!sidebarOnly && globalThis.opcNoteEditor?.open)return globalThis.opcNoteEditor;
      try{return view?.parent && view.parent!==view && view.parent.opcNoteEditor?.open?view.parent.opcNoteEditor:globalThis.opcNoteEditor || null;}catch(_){return globalThis.opcNoteEditor || null;}
    }
    // A session note on its way: the window's status for its key ('pending' while an RA&S refines and saves it in the
    // background, then 'done' briefly), painted on the row's note block by noteBlock at every draw. A change redraws the
    // tree (one subscription to the window, which may be /m's around this frame; dropped as this page goes).
    function noteStatus(key) {
      const editor=noteEditor();
      if(editor?.subscribe && editor!==state.noteWatched){
        try{state.noteUnwatch?.();}catch(_){/* the previous window's page is gone */}
        state.noteWatched=editor;state.noteUnwatch=editor.subscribe(changed=>{if(typeof changed==='string' && changed.startsWith('session:'))inventory();});
      }
      try{return key && editor?.status?String(editor.status(key) || ''):'';}catch(_){return '';}
    }
    view?.addEventListener?.('pagehide',()=>{try{state.noteUnwatch?.();}catch(_){/* gone */}state.noteWatched=state.noteUnwatch=null;});
    // @beacon[
    //   id=opc-pane@openSessionNote,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=⋯ → 📝 Note and the note's ✎ open the shared Edit Note window on a permanent session key, live or History. Its context is that session and Save stays saveSessionNote. The optional editor lets the phone Running list use /m's whole-screen window rather than its hidden inventory frame's editor; ordinary Programs callers keep their existing editor. Versions and captured-base saves use the same marks client.,
    // ]
    function openSessionNote(key,title,editor=noteEditor()) {
      if(!editor || !key)return false;
      const versions=()=>marks.notes.lookup({key,versions:'1'}).then(reply=>reply?.ok?reply.data:Promise.reject(Error(reply?.error || 'versions unavailable')));
      editor.registerVersions?.(key,versions);
      return editor.open({title:'📝 Note · '+(title || 'session'),subtitle:'Shown on this session in Programs, desktop and phone, live and in 📦 History; an empty note removes it.',
        text:sessionNote(key),key,context:{session:key,title:title || ''},save:(text,capture)=>saveSessionNote(key,capture || text),versions});
    }
    // ⋯ → 📝 Note (Edit note when there is one), beside Star: the only way in for a row with no note yet.
    function noteButton(key,title) {
      if(!key || !key.startsWith('session:') || state.sessionNotesAvailable!==true || !noteEditor())return null;
      const has=!!sessionNote(key),button=element('span','📝','session-note-edit');
      button.dataset.noteEdit=key;button.dataset.menuLabel=has?'📝 Edit note':'📝 Note';
      button.title=(has?'Edit this session’s note':'Add a note to this session')+' · shown on its row, desktop and phone; independent of the star';
      button.setAttribute('aria-label',button.dataset.menuLabel);
      pressable(button,()=>openSessionNote(key,title));return button;
    }
    // @beacon[
    //   id=opc-pane@noteBlock,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The one drawing of a session's note, for all three row builders on desktop and phone, live and History: yellow, whole, rendered as Markdown with its line breaks kept, selectable, its links opening in a new tab; its ✎ opens the Edit Note window. An empty current note is not invented. A quiet versions count shows when a read has one. While an RA&S runs the block carries data-note-pending, and a session with no note yet shows a dim line saying its note is on its way. Null when the session has no note, no versions count and none is on its way.,
    // ]
    function noteBlock(key,anchor,title) {
      const note=sessionNote(key),pending=noteStatus(key);
      const versions=(()=>{try{return globalThis.opcNoteEditor?.versionLabel?.(globalThis.opcNoteEditor.versionState?.(key)) || '';}catch(_){return '';}})();
      if(!note && pending!=='pending' && !versions)return null;
      const block=element('div',undefined,'session-note-block');block.dataset.noteKey=key;block.dataset.anchor=anchor+':note';
      if(pending)block.dataset.notePending=pending;
      const text=element('div',undefined,'session-note-text');
      if(!note && pending==='pending'){text.classList.add('opc-note-coming');text.textContent='Note on its way: refining and saving…';block.append(text);return block;}
      if(note){if(globalThis.opcItemStars?.renderNote)globalThis.opcItemStars.renderNote(text,note);else text.textContent=note;block.append(text);}
      if(versions){const count=element('button',versions,'opc-note-versions-btn');count.type='button';count.title='Exact kept versions of this note';pressable(count,()=>openSessionNote(key,title));block.append(count);}
      if(state.sessionNotesAvailable===true && noteEditor()){
        const pencil=element('span',undefined,'session-note-pencil');pencil.title='Edit this note';pencil.setAttribute('aria-label','Edit note');
        pressable(pencil,()=>openSessionNote(key,title));block.append(pencil);
      }
      return block;
    }
    // @beacon[
    //   id=opc-pane@starButton,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Shared live/History session Star or Unstar control with canonical keys and margin marks; program stars remain live-only with their existing card-group colours. History never offers a program-star write.,
    // ]
    function starButton(key,program=false) {
      if(!key || state.archive && (program || !key.startsWith('session:')) || state.starsAvailable!==true)return null;
      const on=Object.hasOwn(state.stars,key),button=element('span',on?'★':'☆','session-star');
      button.classList.toggle('starred',on);button.dataset.star=key;
      if(!program)button.dataset.menuLabel=on?'Unstar':'Star';
      const card=program && state.cards.byCore.get(key.slice(8));if(on && card)button.dataset.cardGroup=card.group;
      button.title=(on?'Unstar':'Star')+' this '+(program?'program · shown in Favorite programs when not running · keeps its whole unit in the live list':'session · find this conversation again, live or in History');
      if(on && card)button.title+='\n'+CARD_GROUP_NAMES[card.group]+' · '+card.reason;
      button.setAttribute('aria-label',(on?'Unstar':'Star')+' '+(program?'program':'session'));button.setAttribute('aria-pressed',String(on));
      pressable(button,()=>void toggleStar(key));return button;
    }
    // A display-only margin mark and the row's small yellow border (holder: the whole row, sessions.css session-starred),
    // not another toggle or star store. The original control goes in ⋯.
    function sessionStar(line,key,holder) {
      const control=starButton(key);
      if(control?.classList.contains('starred')){
        const mark=element('span','★','session-star-mark');mark.title='Starred session · Unstar in ⋯';mark.setAttribute('aria-label','Starred session');line.prepend(mark);
        holder.classList.add('session-starred');
      }
      return control;
    }
    // Every ★-changing write in order (a toggle, Keep, a card's Clear or its Undo), as the per-key queues did;
    // loadProgramCards takes no card answer while one is under way (starWrites) or once a newer one began (starRevision).
    function starWrite(run) {
      ++state.starRevision;state.starWrites++;
      const done=state.starChain.then(run,run);state.starChain=done.catch(()=>{});
      return done.finally(()=>{state.starWrites--;});
    }
    // @beacon[
    //   id=opc-pane@toggleStar,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Toggle the same canonical session/subagent star in live or History through the marks layer's stars kind (SessionPins' unchanged session-pins.json: a program's off/on restores its retained entry whole); program stars stay live-only. Optimistic, in order with Keep and the cards' Clear/Undo (starWrite), rolled back with one short note by marks.js; an older pane's 404 hides stars only.,
    // ]
    async function toggleStar(key) {
      if(!marks || state.archive && !key?.startsWith('session:'))return;
      const saved=await starWrite(()=>Object.hasOwn(state.stars,key)?marks.stars.remove(key):marks.stars.set(key,{}));
      if(saved){void list();void ocList();}
      inventory();void loadProgramCards(true);
    }
    const CARD_GROUP_NAMES={needs_you:'Needs you',running:'Running',paused:'Paused',forgettable:'Finished and forgettable',unjudged:'Not yet judged'};
    // @beacon[
    //   id=opc-pane@loadProgramCards,
    //   slice_labels=opc-programs,opc-host-callers,
    //   kind=ast,
    //   comment=The one ten-second local card reader sends its held revision and walks 100-core pages into one same-revision document before painting. An unchanged answer retains the existing cards seals and pauses; a changed revision restarts the walk. Star writes still fence card adoption and the open single card keeps its local refresh.,
    // ]
    async function loadProgramCards(afterWrite=false) {
      const cards=state.cards;if(cards.available===false)return;
      if(cards.busy){if(afterWrite)cards.again=true;return;}
      cards.busy=true;cards.nextPoll=Date.now()+10000;const revision=state.starRevision;
      try {
        let data=null,after=null,held=afterWrite?null:cards.revision;
        do {
          const params=new URLSearchParams();
          if(held)params.set('rev',held);
          if(after)params.set('after',after);
          const page=await json('/api/program-cards'+(params.size?'?'+params:''),{},Infinity);
          if(page?.schemaVersion!==1)throw Error('invalid cards schema');
          if(page.unchanged) {
            if(after || !cards.data || page.revision!==cards.revision)throw Error('invalid cards revision');
            data=null;break;
          }
          if(!Array.isArray(page.groups))throw Error('invalid cards schema');
          // A changed publication answers its first page: discard the incomplete earlier walk.
          if(!data || page.revision!==data.revision) {
            data={...page,groups:page.groups.map(group=>({...group,programs:[...group.programs]})),
              card_cores:[...(page.card_cores || [])],reports:{...(page.reports || {})},pauses:{...(page.pauses || {})},
              seals:page.seals?{...page.seals,sealed:{...(page.seals.sealed || {})},reopened:[...(page.seals.reopened || [])],
                queue:page.seals.queue?{...page.seals.queue,entries:[...(page.seals.queue.entries || [])]}:null}:null};
          } else {
            for(const group of page.groups) {
              let target=data.groups.find(value=>value.key===group.key);
              if(!target){target={key:group.key,programs:[]};data.groups.push(target);}
              target.programs.push(...group.programs);
            }
            data.card_cores.push(...(page.card_cores || []));
            Object.assign(data.reports,page.reports || {});Object.assign(data.pauses,page.pauses || {});
            if(page.seals) {
              Object.assign(data.seals.sealed,page.seals.sealed || {});
              data.seals.reopened.push(...(page.seals.reopened || []));
              if(page.seals.queue) {
                data.seals.queue ??={...page.seals.queue,entries:[]};
                data.seals.queue.entries.push(...(page.seals.queue.entries || []));
              }
            }
          }
          held=page.revision;after=page.nextAfter || null;
        } while(after);
        cards.available=true;
        if(data){sealUpdate(data.seals);pauseUpdate(data.pauses);}
        if(revision!==state.starRevision || state.starWrites)return;
        if(data) {
          cards.data=data;cards.revision=data.revision;cards.cores=new Set(data.card_cores || []);
          for(const group of data.groups)for(const program of group.programs)cards.byCore.set(program.core,program);
          // This index rides the pages, including unstarred and History programs.
          if(data.reports && typeof data.reports==='object' && !Array.isArray(data.reports))cards.reports=new Map(Object.entries(data.reports));
          else {
            cards.reports ??=new Map();
            for(const group of data.groups)for(const program of group.programs)cards.reports.set(program.core,program.reports?.items || null);
          }
        }
        // A single open card may not be a favorite, but follows the same ten-second LOCAL cycle.
        if(cards.popup?.core) {
          const core=cards.popup.core,one=await json('/api/program-cards?core='+encodeURIComponent(core),{},Infinity);
          if(revision===state.starRevision && one.program?.core===core){cards.byCore.set(core,one.program);cards.reports.set(core,one.program.reports?.items || null);}
        }
        if(data || cards.popup?.core){paintProgramCards();inventory();}
      } catch(e) {if(e.code===404)cards.available=false;/* retain every last usable card on failure */}
      finally {cards.busy=false;if(cards.again){cards.again=false;void loadProgramCards();}}
    }
    // @beacon[
    //   id=opc-pane@loadProgramProgress,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The Running strip's progress and Reports items travel together on its existing ten-second local-card request for active and recently finished programs. No Workflowy read or new poll; a 404 waits five minutes and other failures keep the last good lines and reports.,
    // ]
    async function loadProgramProgress() {
      const cards=state.cards,tree=state.tree;
      if(cards.progressBusy || sidebarOnly || state.archive || !tree || !state.stripReadAt || Date.now()-state.stripReadAt>=15000)return;
      const cores=[...new Set([...tree.programs.filter(p=>activityOf(p.key).any).map(p=>p.core),...recentPrograms().map(p=>p.core)])].slice(0,64);
      if(!cores.length){cards.progress=new Map();return;}
      cards.progressBusy=true;cards.progressNextPoll=Date.now()+10000;
      try {
        const data=await json('/api/program-cards/progress?cores='+cores.join(','),{},Infinity);
        if(data?.schemaVersion!==1 || !data.progress || typeof data.progress!=='object' || Array.isArray(data.progress))throw Error('invalid progress schema');
        cards.progress=new Map(Object.entries(data.progress));
        cards.reports ??=new Map();
        if(data.reports && typeof data.reports==='object' && !Array.isArray(data.reports))
          for(const core of cores)cards.reports.set(core,data.reports[core] || null);
      } catch(e) {if(e.code===404)cards.progressNextPoll=Date.now()+300000;/* a pane server without the route is asked again in five minutes; any other failure keeps the last lines */}
      finally {cards.progressBusy=false;}
    }
    function cardButton(label,cls,action) {
      const button=element('button',label,cls);button.type='button';pressable(button,action);return button;
    }
    // @beacon[
    //   id=opc-pane@programShape,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=A program's shape for the Running strip's pinned card (spec VXED27 §25 MA, Conversation view's terms WYIEQK): one GET /api/program-shape for one core, Meta's answer, asked by the strip when the card is pinned and again when its repaint finds that program's facts changed (opcSidebar.programShape); no timer, no cache, no walk, never a conversation path.,
    // ]
    function programShape(core) {
      if(!/^[A-Z0-9]{6}$/.test(core || ''))return Promise.reject(new Error('no program core'));
      return json('/api/program-shape?program='+core,{budgetMs:8000},1024*1024+4096);
    }
    // @beacon[
    //   id=opc-pane@programReports,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The one Reports list for cards and both row icons: full wrapping names link directly to stored addresses, creation metadata is shown in New York with ET and an honest unknown for old items, View uses the existing host bridge, and IDs copy. Missing addresses and unfinished start times stay explicit; earlier and hand-edited lines stay text. An anchor opens the wide responsive native popover in its visible document; no read or store.,
    // ]
    function programReports(reports,anchor=null) {
      if(anchor && !anchor.isConnected)return null;
      const host=anchor?.ownerDocument || doc,win=host.defaultView || view;
      const list=host.createElement('ul');list.className='program-reports-list';list.setAttribute('data-opc-no-handles','');
      const createdFormat=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
      for(const item of reports || []) {
        const row=host.createElement('li');
        if(item.id) {
          const name=host.createElement(item.address?'a':'span');name.className='program-report-name';name.textContent=item.name;
          if(item.address){name.href=item.address;name.target='_blank';name.rel='noopener';name.onclick=event=>event.stopPropagation();}
          const record=host.createElement('button');record.type='button';record.className='program-report-view';record.textContent='View';
          record.title='Open report record in View';record.setAttribute('aria-label','Open '+item.name+' in View');
          record.onclick=event=>{
            event.stopPropagation();
            const popup=list.closest('.program-reports-popup');popup?.hidePopover();
            if(list.closest('.program-cards-overlay'))closeProgramCards();
            const handle='[ap:'+item.id+']';
            if(typeof win?.opcOpenInView==='function')win.opcOpenInView(handle);
            else openInView(handle);
          };
          if(!item.address) {
            row.className='program-report-writing';
            const unavailable=host.createElement('span');unavailable.className='program-report-unavailable';
            unavailable.textContent='Address unavailable'+(item.since?' · being written since '+item.since:'');
            row.append(unavailable);
          }
          const id=host.createElement('button');id.type='button';id.className='program-report-id';
          id.textContent='[ap:'+item.id+']';id.title='Copy '+id.textContent;id.setAttribute('aria-label',id.title);
          id.onclick=async event=>{
            event.stopPropagation();
            const value='[ap:'+item.id+']';
            try {await win.navigator.clipboard.writeText(value);}
            catch(_) {
              const area=host.createElement('textarea');area.value=value;host.body.append(area);area.select();
              try {if(!host.execCommand('copy'))id.title='Could not copy '+value;}catch(_){id.title='Could not copy '+value;}
              area.remove();
            }
          };
          const date=Number.isFinite(item.created_at)?new Date(item.created_at*1000):null,known=date && Number.isFinite(date.getTime());
          const created=host.createElement(known?'time':'span');created.className='program-report-created';
          created.textContent=known?'Created '+createdFormat.format(date)+' ET':'Creation time unavailable';
          if(known)created.dateTime=date.toISOString();
          row.prepend(name,created);row.append(id,record);
        } else row.textContent=Object.hasOwn(item,'earlier')?'+'+item.earlier+' earlier, tagged #prog-html under this program':item.text;
        list.append(row);
      }
      if(!anchor)return list;
      const old=host.getElementById('program-reports-popup'),same=old?.reportAnchor===anchor;
      old?.hidePopover();old?.remove();if(same || !reports?.length)return null;
      const popup=host.createElement('section');popup.id='program-reports-popup';popup.className='program-reports-popup';
      popup.popover='auto';popup.reportAnchor=anchor;popup.setAttribute('aria-label','HTML reports');
      const head=host.createElement('header'),title=host.createElement('strong'),close=host.createElement('button');
      title.textContent='HTML reports';close.type='button';close.textContent='✕';close.setAttribute('aria-label','Close HTML reports');
      close.onclick=()=>popup.hidePopover();head.append(title,close);popup.append(head,list);host.body.append(popup);
      anchor.setAttribute('aria-expanded','true');
      popup.addEventListener('toggle',event=>{if(event.newState==='closed'){anchor.setAttribute('aria-expanded','false');popup.remove();}});
      popup.showPopover();
      const at=anchor.getBoundingClientRect(),width=popup.offsetWidth,height=popup.offsetHeight;
      popup.style.left=Math.max(4,Math.min(at.left,win.innerWidth-width-4))+'px';
      popup.style.top=(at.bottom+2+height>win.innerHeight?Math.max(4,at.top-height-2):at.bottom+2)+'px';
      return popup;
    }
    function closeProgramCards() {
      const popup=state.cards.popup;if(!popup)return;
      clearTimeout(popup.timer);state.cards.popup=null;$('program-cards-overlay')?.remove();
      doc.removeEventListener?.('keydown',programCardsKey,true);
      if(sidebarOnly)try{view.parent?.opcProgramCards?.(false);}catch(_){}
      if(popup.opener?.isConnected)popup.opener.focus?.({preventScroll:true});
    }
    function programCardsKey(event) {if(event.key==='Escape' && state.cards.popup){event.preventDefault?.();event.stopPropagation?.();closeProgramCards();}}
    // @beacon[
    //   id=opc-pane@openProgramCards,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Shared Purpose/Progress/Result/Owed reader: one program or live favorites outside the sidebar without switching conversation/View. History opens only a single current local card read-only with no fresh heal or star actions; live opens retain fail-soft healing. Desktop pop-over phone sheet and refresh anchors stay shared.,
    // ]
    function openProgramCards(core=null) {
      if(state.archive && !core)return;
      closeProgramCards();
      const popup={core,readOnly:!!state.archive,expanded:new Set(),shown:null,touch:false,scrolled:0,timer:null,opener:doc.activeElement};state.cards.popup=popup;
      if(sidebarOnly)try{view.parent?.opcProgramCards?.(true);}catch(_){}
      const overlay=element('div',undefined,'program-cards-overlay');overlay.id='program-cards-overlay';
      const panel=element('section',undefined,'program-cards-panel'),top=element('header',undefined,'program-cards-top'),body=element('div',undefined,'program-cards-body');
      panel.setAttribute('role','dialog');panel.setAttribute('aria-modal','true');panel.setAttribute('aria-label',core?'Program card':'Favorite program cards');
      overlay.append(panel);panel.append(top,body);doc.body.append(overlay);
      overlay.onclick=event=>{if(event.target===overlay)closeProgramCards();};
      const settle=()=>{popup.touch=false;popup.scrolled=Date.now();clearTimeout(popup.timer);popup.timer=setTimeout(()=>paintProgramCards(),220);};
      overlay.addEventListener('pointerdown',event=>{if(event.pointerType==='touch')popup.touch=true;},true);
      overlay.addEventListener('touchstart',()=>{popup.touch=true;},{passive:true});
      for(const event of ['pointerup','pointercancel','touchend','touchcancel'])overlay.addEventListener(event,settle,{passive:true});
      body.addEventListener('scroll',()=>{popup.scrolled=Date.now();clearTimeout(popup.timer);popup.timer=setTimeout(()=>paintProgramCards(),220);},{passive:true});
      doc.addEventListener?.('keydown',programCardsKey,true);paintProgramCards(true);
      if(core) {
        // Paint the already-read favorite synchronously, or fetch just this unstarred card locally first.
        void (async()=>{
          try {
            const local=await json('/api/program-cards?core='+encodeURIComponent(core),{},Infinity);
            if(state.cards.popup!==popup)return;
            if(local.program)state.cards.byCore.set(core,local.program);paintProgramCards();
            if(popup.readOnly)return; // History reads the current local card, never edits or heals it.
            const fresh=await json('/api/program-cards?core='+encodeURIComponent(core)+'&fresh=1',{},Infinity);
            if(state.cards.popup!==popup)return;
            if(fresh.program)state.cards.byCore.set(core,fresh.program);paintProgramCards();
          } catch(error) {if(state.cards.popup===popup){popup.error=error.message;paintProgramCards();}/* local text and stamp stay visible */}
        })();
      } else if(!state.cards.data)void loadProgramCards();
    }
    // A paused card's status (U03 §6.9): Paused · since Dec 5 · by Dan (+ · its question waits); the server's reason if
    // the pauses block has not caught up with its group.
    function pausedCardStatus(program) {
      const pause=pauseOf(program.core);
      if(!pause || typeof pause.since!=='number')return 'Paused · '+program.reason;
      return 'Paused · since '+sealDay(pause.since*1000)+' · by '+(pause.by || 'Dan')+(pause.underlying==='halted'?' · its question waits':'');
    }
    function paintProgramCards(force=false) {
      const cards=state.cards,popup=cards.popup,overlay=$('program-cards-overlay');if(!popup || !overlay)return;
      const selection=view?.getSelection?.(),selecting=selection && !selection.isCollapsed && overlay.contains(selection.anchorNode);
      if(!force && (popup.touch || Date.now()-popup.scrolled<200 || selecting)) {
        clearTimeout(popup.timer);popup.timer=setTimeout(()=>paintProgramCards(),250);return;
      }
      const readOnly=popup.readOnly || !!state.archive,groups=popup.core?[{key:'single',programs:[cards.byCore.get(popup.core)].filter(Boolean)}]:cards.data?.groups || [];
      const seals=state.seals.data,shown=JSON.stringify([groups,[...popup.expanded],[...cards.pending],popup.error,readOnly,
        cards.undo.map(u=>u.length),cards.undoBusy,
        seals?[seals.sealed,seals.reopened,seals.queue?.paused,seals.queue?.entries,[...state.seals.pending]]:null,[...cards.pauses]]); // not the queue's as_of
      const body=overlay.querySelector('.program-cards-body'),top=overlay.querySelector('.program-cards-top');
      if(shown===popup.shown){const stamp=top.querySelector('.program-cards-asof');if(stamp)stamp.textContent='as of '+(clock(cards.data?.as_of) || 'now');return;}popup.shown=shown;
      const oldTop=body.scrollTop,edge=body.getBoundingClientRect().top;
      const anchor=[...body.querySelectorAll('.program-card')].find(n=>n.getBoundingClientRect().bottom>edge);
      const reading=anchor?{core:anchor.dataset.core,offset:anchor.getBoundingClientRect().top-edge}:null;
      const focused=doc.activeElement?.closest?.('[data-card-action]');
      const focus=focused && overlay.contains(focused)?[focused.dataset.core,focused.dataset.cardAction]:null;
      const title=element('strong',popup.core?'📇 Program card'+(readOnly?' · read-only':''):'📇 Cards · Favorite programs','program-cards-title');
      const close=cardButton('✕','program-cards-close',closeProgramCards);close.setAttribute('aria-label','Close program cards');
      top.replaceChildren(title,close);
      // The clear's Undo (Dan, 2026-11-21: no bottom toast — it sat there until dismissed): one inline row in this
      // overlay's own top, beside Clear all, while an undo exists. Closing the overlay keeps it; reopening shows it.
      const undoable=cards.undo.at(-1);
      if(!state.archive && undoable){
        const row=element('div',undefined,'program-cards-undo');
        const undo=cardButton('Undo','program-card-undo-button',()=>{if(state.archive || cards.undoBusy)return;cards.undoBusy=true;undo.disabled=true;void changeProgramCards('restore',undoable.map(p=>p.core),undoable);});
        undo.id='program-card-undo';undo.disabled=cards.undoBusy;
        row.append(element('span','Cleared '+undoable.length+' star'+(undoable.length===1?'':'s')),undo);top.append(row);
      }
      if(!popup.core) {
        top.append(element('div',groups.map(g=>CARD_GROUP_NAMES[g.key]+' '+g.programs.length).join(' · '),'program-cards-counts'));
        // Capture the rendered cores, NOT a group to be re-evaluated when the request arrives.
        const cores=(groups.find(g=>g.key==='forgettable')?.programs || []).map(p=>p.core);
        if(!readOnly && cores.length){const clear=cardButton('Clear all '+cores.length+' forgettable','program-cards-clear-all',()=>void changeProgramCards('clear',cores));
          clear.disabled=cores.some(core=>cards.pending.has(core));top.append(clear);}
        // One Seal all batch of exactly the rendered forgettable cores not already sealed or on their way.
        const sealable=cores.filter(core=>{const facts=sealFacts(core);return facts && !facts.sealed && !facts.active;});
        if(!readOnly && sealable.length){const all=cardButton('Seal & clear all '+sealable.length,'program-cards-seal-all',
          ()=>void sealPost({action:'seal',via:SEAL_VIA,batch:true,items:sealable.map(core=>({core,outcome:'auto',clear_star:true}))},sealable));
          all.title='Seal each of these finished programs (completed when its card says done with nothing owed) and clear its star';
          all.disabled=sealable.some(core=>cards.pending.has(core) || state.seals.pending.has(core));top.append(all);}
      }
      const paused=readOnly?null:sealPausedBar();if(paused)top.append(paused);
      top.append(element('span','as of '+(clock(cards.data?.as_of) || 'now'),'program-cards-asof'));
      const fragment=doc.createDocumentFragment();
      for(const group of groups) {
        if(!group.programs.length)continue;
        const section=element('section',undefined,'program-cards-group');section.dataset.group=group.key;
        if(group.key!=='single')section.append(element('h2',CARD_GROUP_NAMES[group.key]+' · '+group.programs.length));
        const grid=element('div',undefined,'program-cards-grid');
        for(const program of group.programs) {
          const collapsed=!popup.core && ['paused','forgettable','unjudged'].includes(group.key) && !popup.expanded.has(program.core);
          const card=element('article',undefined,'program-card');card.dataset.core=program.core;card.dataset.group=program.group;card.classList.toggle('collapsed',collapsed);
          const head=element('div',undefined,'program-card-head');
          const name=cardButton((collapsed?'▸ ':'')+program.title,'program-card-name',()=>{if(popup.expanded.has(program.core))popup.expanded.delete(program.core);else popup.expanded.add(program.core);paintProgramCards(true);});
          name.setAttribute('aria-expanded',String(!collapsed));name.title=program.root;head.append(name);card.append(head);
          card.append(element('div',readOnly?'Current card · not an archived snapshot':(program.group==='paused'?pausedCardStatus(program):
            CARD_GROUP_NAMES[program.group]+' · '+program.reason)+(program.starred===false?' · Not starred':''),'program-card-status'));
          const sealLine=sealControl(program.core,'line',program);if(sealLine)card.append(sealLine);
          const content=element('div',undefined,'program-card-content');
          const part=(label,value,caption)=>{const block=element('section',undefined,'program-card-part');block.append(element('h3',label));
            if(caption)block.append(element('div',caption,'program-card-stamp'));block.append(typeof value==='string'?element('div',value,'program-card-text'):value);content.append(block);};
          const stamp=p=>p?[clock(p.at),p.by,p.rev?'rev '+p.rev:null].filter(Boolean).join(' · '):'';
          part('Purpose',program.purpose?.text || 'No card yet',stamp(program.purpose));
          if(program.progress)part('Progress',program.progress.text,stamp(program.progress));
          if(popup.core || group.key!=='running') {
            part('Result',program.result?.text || 'No result yet',stamp(program.result));
          } else content.append(element('div','No current result yet','program-card-stamp'));
          if(program.reports?.items?.length)part('Reports',programReports(program.reports.items),stamp(program.reports));
          if(popup.core || group.key!=='running')part('Owed',program.owed ? program.owed.items.join('\n') || 'none':'Not yet recorded',stamp(program.owed));
          content.append(element('div','from Workflowy, '+(clock(program.from_workflowy_at) || 'time not recorded'),'program-card-source'));card.append(content);
          const actions=element('div',undefined,'program-card-actions');
          for(const [action,label] of readOnly?[]:[['keep',program.mark==='keep'?'Kept ✓':'Keep'],['clear','Clear']]) {
            const button=cardButton(label,'program-card-'+action,()=>void changeProgramCards(action,[program.core]));
            button.dataset.cardAction=action;button.dataset.core=program.core;button.disabled=cards.pending.has(program.core);
            if(action==='keep')button.setAttribute('aria-pressed',String(program.mark==='keep'));actions.append(button);
          }
          if(!readOnly)actions.append(...sealControl(program.core,'card',program));
          if(!readOnly)card.append(actions);grid.append(card);
        }
        section.append(grid);fragment.append(section);
      }
      if(!groups.some(g=>g.programs.length))fragment.append(element('p',popup.core?(popup.error?'Local card unavailable: '+popup.error:'Reading local card…'):cards.data?'No favorite programs':'Reading local cards…','program-cards-empty'));
      body.replaceChildren(fragment);body.scrollTop=oldTop;
      if(reading){const next=[...body.querySelectorAll('.program-card')].find(n=>n.dataset.core===reading.core);
        if(next)body.scrollTop+=next.getBoundingClientRect().top-body.getBoundingClientRect().top-reading.offset;}
      if(focus){const next=[...body.querySelectorAll('[data-card-action]')].find(n=>n.dataset.core===focus[0] && n.dataset.cardAction===focus[1]);next?.focus?.({preventScroll:true});}
    }
    // A card's Keep (the marks layer's stars kind: {mark} on an active star only, Keep never inventing a star) or its Clear
    // and Undo (the card routes, which unstar or restar whole entries in the same ★ file, after which the stars kind reads
    // it again), in order with every other ★ write (starWrite). The clear reply's reconciled entries are the whole
    // retained stars of requested cores an earlier clear had already removed (a lost reply's evidence), so Undo keeps
    // its exact entries either way. No second store or JS grouping rule.
    async function changeProgramCards(action,cores,cleared=null) {
      if(state.archive || !marks)return;
      const cards=state.cards,keys=cores.map(core=>'program:'+core),cardUndo=action==='restore' && cards.undo.includes(cleared); // not ⋯ Unseal's ★
      for(const core of cores)cards.pending.add(core);paintProgramCards(true);
      try {
        if(action==='keep') {
          const key=keys[0];
          const saved=await starWrite(()=>{const entry=state.stars[key];return marks.stars.set(key,{...(entry || {}),mark:entry?.mark==='keep'?null:'keep'});});
          if(saved && !marks.stars.has(key))notice('Not starred: Keep marks an existing favorite. Use ★ to star it.');
          return;
        }
        const body=action==='clear'?{schemaVersion:1,cores}:{schemaVersion:1,cleared};
        const data=await starWrite(()=>state.archive?null:json('/api/program-cards/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)},Infinity));
        if(data===null)return;if(data?.schemaVersion!==1 || !data.pins)throw Error('invalid pins schema');
        await loadStars();
        if(action==='clear'){const entries=[...(data.cleared||[]),...(data.reconciled||[])];if(entries.length)cards.undo.push(entries);}
        if(action==='restore' && cards.undo.at(-1)===cleared)cards.undo.pop();
      } catch(e) {notice('Card action was not saved: '+e.message,true);}
      finally {
        for(const core of cores)cards.pending.delete(core);
        if(cardUndo)cards.undoBusy=false;paintProgramCards(true);inventory();
        await loadProgramCards(true);void list();void ocList();
      }
    }
    // ------------------------------------------------------------- sealing from the app
    // The seal facts (the index's sealed and reopened programs) and the one server queue ride the ten-second cards answer
    // as `seals`; a press posts /api/program-seal and the server's queue runs the seal script. No poll of its own.
    const SEAL_VIA=sidebarOnly?'app:phone':'app:desktop';
    const KEEP_TITLE='Mark this starred program as Keep: an otherwise finished card stays in Needs you, and the daily archive will not automatically seal a done quick program. This does not pin Workflowy pages or block a manual Seal or Release.';
    const UNKEEP_TITLE='Remove only the Keep mark, leaving its star and program records unchanged. Normal card grouping and automatic quick-program sealing rules apply again.';
    const RELEASE_TITLE="For full programs, let finished, already-frozen pages leave Workflowy at the daily archive after a two-day grace; unfinished and pinned pages stay, and later work cancels the release. For quick programs, Release moves no pages at the daily archive: they leave whole when sealed. Keep, not Release, prevents automatic sealing of a done quick program. A manual archive cut can still use a quick program's release.";
    const REVOKE_RELEASE_TITLE='Undo the last Release recorded here for pages that have not moved. Later work may already have cancelled it; this is an app receipt, not a fresh release status check.';
    // Dan's ⏸ (U03 [ap:2UPBBM] §6.9): one press each, no confirmation; the writer refuses in the same words.
    const PAUSE_TITLE='Set this program aside: it is never sealed by age or offered for seal, and nothing it waits on you for is closed. Release still works on a full program; your own Seal ends the pause.';
    const UNPAUSE_TITLE='Lift the pause: it starts nothing; the program reads as it did before.';
    const PAUSE_BUSY_TITLE='Working now: pause it once its work stops';
    const PAUSE_ARCHIVED_TITLE='Its record has left Workflowy: new work is a new program';
    // Program Core's pauses in force ride the ten-second cards answer as `pauses` (pane_program_cards.snapshot): the one
    // source of every ⏸ here. Nothing in the browser decides a pause; a missing or malformed block reads as none.
    function pauseUpdate(block) {
      state.cards.pauses=new Map(block && typeof block==='object' && !Array.isArray(block)?Object.entries(block).filter(([,p])=>p && typeof p==='object'):[]);
    }
    const pauseOf=core=>state.cards.pauses?.get(core) || null;
    // quick or full, for a paused program's ⋯ (no Release on a paused quick one): the status scan's record, else the
    // card's, else the Programs tree's launch stamp; null when none says.
    function programKind(core,program=state.cards.byCore.get(core)) {
      const kind=state.seals.scanRows.get(core)?.kind || program?.kind || state.tree?.programs.find(p=>p.core===core)?.kind;
      return kind==='quick' || kind==='full'?kind:null;
    }
    // The row's own activity: a member of the program busy now (the busy count Programs and Running already show).
    const programBusy=core=>activityOf('p:'+core).kids.busy>0;
    // ⏸ paused · since Dec 5 (+ · its question waits), Program Core's words (U03 §5.5), in its own span on the row line.
    function pauseMarker(pause) {
      const at=typeof pause.since==='number' && Number.isFinite(pause.since)?pause.since*1000:null,day=at?sealDay(at):'?',halted=pause.underlying==='halted';
      const marker=element('span','⏸ paused · since '+day+(halted?' · its question waits':''),'program-pause-marker');
      marker.title=['Paused by '+(pause.by || 'Dan')+' since '+day+(pause.via?' (via '+pause.via+')':''),pause.why?'Why: '+pause.why:null,
        halted?'Its question waits on its card and comes back to Needs you when you unpause.':null,
        'Never sealed by age or offered for seal. ▶ Unpause is in ⋯.'].filter(Boolean).join('\n');
      return marker;
    }
    const sealDay=ms=>new Date(ms).toLocaleDateString('en-US',{month:'short',day:'numeric'});
    // A status's "as of": 14:20 today, else Oct 14 14:20 (clock without the seconds).
    const asOf=seconds=>{const at=clock(seconds);return at.length===8?at.slice(0,5):at;};
    // A card that says finished with nothing owed (the one rule's `completed` half; the script checks it again at the press).
    const cardDone=program=>program?.result?.state==='done' && !!program.owed && !program.owed.items?.length;
    // One program's seal facts and its last successful Release receipt as Undo, not a second release-status store.
    function sealFacts(core) {
      const seals=state.seals.data;if(!seals)return null;
      const entries=(seals.queue?.entries || []).filter(e=>e.core===core);
      const release=entries.filter(e=>e.state==='done' && e.reply?.ok && ['release','release_revoke'].includes(e.action))
        .sort((a,b)=>(a.ended_at || 0)-(b.ended_at || 0)).at(-1);
      return {sealed:seals.sealed[core] || null,reopened:seals.reopened.includes(core),
        active:entries.findLast(e=>e.state==='queued' || e.state==='running') || null,
        release:release?.action==='release'?release:null,
        problems:entries.filter(e=>e.state==='refused' || e.state==='uncertain')};
    }
    // @beacon[
    //   id=opc-pane@sealControl,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The one program-action control for Programs and the shared Running strip: ⋯ offers Keep / Remove Keep on an active program star through the existing card action, independently of the seal queue. Release sits beside an unsealed program's Seal and Revoke release is the retained queue receipt's Undo, not a fresh release-status claim. U03 ⏸: an unsealed, unpaused program's ⋯ ends with ⏸ Pause (disabled, with the writer's words, while a member is busy or its record has left Workflowy); a paused one (Program Core's pauses from the cards answer) offers ▶ Unpause first, then Keep, its own 🔒 Seal and, for a full program only, Release and Revoke release, never Seal and accept; one press each through the seal queue, no confirmation. Its row line carries ⏸ paused · since … in its own span and its card no seal buttons. The sealed marker names Keep or a program star as the trim hold and dates eligibility from the later of the seal and Keep activation. Existing seal/card/status owners and actual device labels stay shared; no new store, poll or route.,
    // ]
    function sealControl(core,place,program=state.cards.byCore.get(core),inList=false,via=SEAL_VIA) {
      // Seal and Release need the live list and a running queue; Keep below uses only the existing stars owner.
      const facts=sealFacts(core),seals=state.seals,live=!state.archive && !!seals.data?.queue,pause=pauseOf(core);
      const archivedAt=state.archive?.units.find(u=>u.program===core)?.sealedAt; // 📦 History's own record of the seal (seconds)
      // The status scan's row (an unsealed program) or its hourly seal-note row (a sealed one).
      const row=seals.scanRows.get(core),note=facts?.sealed?seals.notes.get(core):null;
      // In ⋯ the button keeps only its glyph and data-menu-label its words: the menu's ::after prints those once (🔒 Seal).
      const press=(label,cls,action,title)=>{
        const [glyph,words]=place==='menu'?/^(\S+) (.+)$/u.exec(label)?.slice(1) || ['',label]:[label];
        const button=cardButton(glyph,cls,action);button.dataset.sealAction=cls;button.dataset.core=core;button.disabled=seals.pending.has(core);
        if(place==='menu')button.dataset.menuLabel=words;if(place==='card')button.dataset.cardAction=cls;if(title)button.title=title;return button;
      };
      // Keep has the card's active-star semantics, not the seal queue's availability or lifecycle restrictions.
      const keep=[],star=state.stars['program:'+core];
      if(place==='menu' && !state.archive && marks && state.starsAvailable===true && star) {
        const kept=star.mark==='keep',button=press(kept?'↩ Remove Keep':'✓ Keep','program-keep',
          ()=>changeProgramCards('keep',[core]),kept?UNKEEP_TITLE:KEEP_TITLE);
        button.disabled=state.cards.pending.has(core);button.setAttribute('aria-pressed',String(kept));keep.push(button);
      }
      if(!facts && !(place==='line' && (archivedAt || pause)))return place==='line'?null:keep;
      const seal=(outcome,clear=false)=>()=>sealPost({action:'seal',via,items:[{core,outcome,clear_star:clear}]},[core]);
      if(place==='menu') {
        if(!live || facts.active)return keep;
        if(facts.sealed) {
          if(note?.state==='lost')return [...keep,press('🔒 Seal again','program-seal',seal('stopped'),'Its seal record was lost with the archived program: seal it again, with a new record')];
          if(note?.state==='missing' || note?.note_archived)return keep; // Ask a Manager, or it can't be unsealed: its line says which
          const star=sealClearedStar(core);
          return [...keep,press(star?'🔓 Unseal and restore ★':'🔓 Unseal','program-unseal',()=>sealUnseal(core,star,via),
            'Reopen this program: it can be resumed again, and its conversations no longer trim'+(star?'. The ★ its seal cleared comes back.':''))];
        }
        if(row?.finish)return [...keep,press('Finish','program-seal',seal('auto'),'Sealed in Workflowy, but the seal index has no line for it: finish that seal')];
        const sealItem=press(facts.reopened?'🔒 Seal again':'🔒 Seal','program-seal',seal('stopped'),'Seal it as stopped (no verdict): its legs stop, and its live conversations trim from 7 days on');
        const release=[press('📤 Release','program-release',()=>sealPost({action:'release',via,items:[{core}]},[core]),RELEASE_TITLE),
          facts.release?press('↩ Revoke release','program-release-revoke',()=>sealPost({action:'release_revoke',via,items:[{core}]},[core]),REVOKE_RELEASE_TITLE):null];
        // Paused (U03): ▶ Unpause first; Dan's own Seal still works and ends the pause; Release only for a full program
        // (a quick one sheds nothing before its seal); never Seal and accept, never an offer.
        if(pause)return [press('▶ Unpause','program-unpause',()=>sealPost({action:'unpause',via,items:[{core}]},[core]),UNPAUSE_TITLE),
          ...keep,sealItem,...(programKind(core,program)==='full'?release:[])].filter(Boolean);
        const pauseItem=press('⏸ Pause','program-pause',()=>sealPost({action:'pause',via,items:[{core}]},[core]),PAUSE_TITLE);
        const refused=programBusy(core)?PAUSE_BUSY_TITLE:row?.archived?PAUSE_ARCHIVED_TITLE:null; // the writer's own refusals
        if(refused){pauseItem.disabled=true;pauseItem.title=refused;}
        return [...keep,sealItem,...release,
          cardDone(program) || row?.finished?press('✓ Seal and accept','program-seal-accept',seal('completed'),'Seal it as completed: its record says finished'):null,
          pauseItem].filter(Boolean);
      }
      if(place==='card') {
        if(!live || facts.active || facts.sealed || pause)return []; // a paused card offers no seal buttons (U03)
        if(program?.owed?.items?.length)return [press('Accept it','program-card-accept',seal('completed',true),'Seal it as completed and clear its star'),
          press('Just stop it','program-card-stop',seal('stopped',true),'Seal it as stopped and clear its star')];
        return [press('Seal & clear','program-card-seal',seal('auto',true),'Seal it (completed when its card says done with nothing owed, else stopped) and clear its star')];
      }
      // The line, outside the row's tap target: the marker, the record's state, in a seal filter the status, then (live only)
      // the press on its way and any refusal.
      const line=element('div',undefined,'program-seal-line');line.dataset.core=core;
      if(facts?.sealed || archivedAt) {
        const at=facts?.sealed?facts.sealed.sealed_at:archivedAt*1000,held=Object.hasOwn(state.stars,'program:'+core); // the index's ms; a program ★ or Keep holds trimming
        const marker=element('span',undefined,'program-seal-marker');
        marker.append(element('span','🔒','program-seal-lock'),doc.createTextNode(note?.state==='lost'?' seal record lost · Seal again':note?.state==='missing'?' seal record missing · Ask a Manager':
          [' sealed'+(at?' '+sealDay(at):''),facts?.sealed?.outcome,at && !held?'trim eligible from '+sealDay(at+SEAL_TRIM_MS)+' or 7 days after Keep-rule activation, whichever is later':null].filter(Boolean).join(' · ')));
        line.append(marker);
        if(note?.note_archived && note.state!=='lost')line.append(element('span','Archived with the program: can’t be unsealed. A program ★ or Keep keeps its conversations live.','program-seal-note'));
      }
      if(pause && !facts?.sealed)line.append(pauseMarker(pause)); // U03: beside where a seal marker sits
      if(facts?.sealed?note?.root_archived:row?.archived)line.append(element('span','🗄️ record archived','program-seal-archived'));
      const status=inList && state.sealStatus?.get(core);
      if(status) {
        line.append(element('span',status.status+(status.asOf?' · as of '+asOf(status.asOf):''),'program-seal-status'));
        for(const owed of status.owed)line.append(element('span','Owed: '+owed,'program-seal-owed'));
      }
      if(!facts)return line; // 📦 History's own marker only
      if(live && !facts.sealed && facts.release) {
        const receipt=element('span','Release recorded here · Undo in ⋯','program-release-receipt');
        receipt.title=REVOKE_RELEASE_TITLE;line.append(receipt);
      }
      const active=live && facts.active;
      if(active) {
        const row=element('span',undefined,'program-seal-progress'),reopen=active.action==='reopen',
          releasing=active.action==='release',revoking=active.action==='release_revoke',
          pausing=active.action==='pause',unpausing=active.action==='unpause';
        row.append(element('span',active.state==='running'?(reopen?'Unsealing…':releasing?'Releasing…':revoking?'Revoking release…':
          pausing?'Pausing…':unpausing?'Unpausing…':'Sealing…'):
          (reopen?'Unseal queued':releasing?'Release queued':revoking?'Revoke release queued':
            pausing?'Pause queued':unpausing?'Unpause queued':'Queued'),'program-seal-state'));
        if(active.message)row.append(element('span',active.message,'program-seal-message'));
        if(active.state==='queued')row.append(press('Cancel','program-seal-cancel',()=>sealPost({action:'cancel',ids:[active.id]},[core]),'Take this press back before it starts'));
        line.append(row);
      }
      for(const e of live?facts.problems:[]) {
        const row=element('span',undefined,'program-seal-refusal');
        const what=e.action==='pause' || e.action==='unpause'?'pause':'seal';
        row.append(element('span',e.message || (e.state==='uncertain'?'Couldn’t confirm the '+what+'.':'The '+what+' was refused.'),'program-seal-message'),
          press('✕','program-seal-dismiss',()=>sealPost({action:'dismiss',ids:[e.id]},[core]),'Dismiss this row'));
        line.append(row);
      }
      return line.children.length?line:null;
    }
    // Every seal write: one same-origin POST to the queue, whose answer carries the same seals block as the cards answer.
    async function sealPost(body,cores=[]) {
      if(state.archive)return null;
      const seals=state.seals;for(const core of cores)seals.pending.add(core);sealRepaint();
      try {
        const data=await json('/api/program-seal',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({schemaVersion:1,...body})},Infinity);
        if(data?.schemaVersion!==1)throw Error('invalid seal schema');
        sealUpdate(data);return data;
      } catch(e) {notice((body.action==='release' || body.action==='release_revoke'?'Release':body.action==='pause'?'Pause':
        body.action==='unpause'?'Unpause':'Seal')+' request was not saved: '+e.message,true);return null;}
      finally {for(const core of cores)seals.pending.delete(core);sealRepaint();}
    }
    function sealRepaint() {paintProgramCards(true);inventory();}
    // The seals block (cards answer or a seal POST): keep it, re-read stars once a newly finished seal cleared one, and
    // refresh the paused bar. No seal ever toasts: the row's own Queued / Sealing… / 🔒 line is the feedback, and ⋯ Unseal
    // is the Undo (sealUnseal). A server without the block shows no seal control.
    function sealUpdate(block) {
      const seals=state.seals;
      if(!block || !block.sealed || typeof block.sealed!=='object' || !Array.isArray(block.reopened)){seals.data=null;paintSealPaused();return;}
      seals.data={sealed:block.sealed,reopened:block.reopened,queue:block.queue || null}; // null: the server's queue isn't running
      const entries=seals.data.queue?.entries || [],open=e=>e.state==='queued' || e.state==='running';let stars=false,fresh=false;
      for(const e of entries) {
        if(open(e) || seals.seen.has(e.id) || e.batch && entries.some(x=>x.batch===e.batch && open(x)))continue;
        seals.seen.add(e.id);fresh=true;
        if(e.state==='done' && e.reply?.star)stars=true;
      }
      if(seals.seen.size>SEAL_SEEN_MAX)seals.seen=new Set([...seals.seen].slice(-SEAL_SEEN_MAX));
      if(fresh)storeList(SEAL_SEEN,[...seals.seen]);
      if(stars)void loadStars();
      // A newer status scan finished on the server: read it once (a failed read waits for the next newer scan).
      if(block.scan_as_of && block.scan_as_of!==seals.scanTried && !seals.scanBusy){seals.scanTried=block.scan_as_of;void loadSealScan();}
      paintSealPaused();paintSelectBar(); // a bulk seal's progress moves with the queue, even while the list is held
    }
    // @beacon[
    //   id=opc-pane@loadSealScan,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Reads GET /api/program-seal (the seals block plus the server's ten-minute status scan: one row per unsealed program, hourly seal-note rows) only when the cards answer's scan_as_of moves or a seal filter is chosen; never asks for a rescan and has no poll of its own. A failed read keeps the last scan.,
    // ]
    async function loadSealScan() {
      const seals=state.seals;if(seals.scanBusy){seals.scanAgain=true;return;}
      seals.scanBusy=true;
      try {
        const data=await json('/api/program-seal',{},Infinity);
        if(data?.schemaVersion!==1)throw Error('invalid seal schema');
        seals.scanTried=data.scan_as_of;seals.scanError=null;
        if(data.scan && Array.isArray(data.scan.programs)) {
          seals.scan=data.scan;seals.scanRows=new Map(data.scan.programs.map(row=>[row.core,row]));
          seals.notes=new Map((Array.isArray(data.scan.seal_notes)?data.scan.seal_notes:[]).map(note=>[note.core,note]));
        }
        sealUpdate(data);
      } catch(e) {seals.scanError=e.message;}
      finally {seals.scanBusy=false;if(seals.scanAgain){seals.scanAgain=false;void loadSealScan();}else sealRepaint();}
    }
    // @beacon[
    //   id=opc-pane@sealGroup,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One seal filter's membership: ⏳ Not finished and 🔓 Finished, not sealed take every unsealed program the app knows (live program rows plus scan rows, whatever the time window; a live or busy member makes it Running; Program Core's pause from the cards answer makes it Paused, in ⏳ with its marker and never in 🔓, U03), 🔓 hiding ★ programs unless shown; 🔒 Sealed takes the index's sealed programs in the live list and counts the rest as elsewhere, which sealHead offers to reach through Everything live (in 📦 History, the loaded units with sealedAt). Scan-only programs draw as scanProgramRow; each row's status word, as of and Owed go to state.sealStatus.,
    // ]
    function sealGroup(filter,tree) {
      const seals=state.seals,sealed=seals.data?.sealed || {},live=new Map(tree.programs.map(p=>[p.core,p])),status=new Map();state.sealStatus=status;
      const group={key:'programs:seal',label:SEAL_FILTERS[filter],seal:filter,programs:[],scanOnly:[],entries:[],shown:[],hidden:0,elsewhere:0,
        title:filter==='seal:sealed'?(state.archive?'📦 History units whose program was sealed; read-only.':'Sealed programs in the live list, with 🔓 Unseal in ⋯.'):
          'Every unsealed program the app knows, whatever the time window: its live rows, or the status scan’s row. Status words come from the scan; anything live or busy is Running.'};
      if(filter==='seal:sealed') {
        const cores=new Set(state.archive?state.archive.units.filter(u=>u.sealedAt && u.program).map(u=>u.program):Object.keys(sealed));
        group.programs=tree.programs.filter(p=>cores.has(p.core));
        if(!state.archive)group.elsewhere=[...cores].filter(core=>!live.has(core)).length;
      } else for(const core of new Set([...live.keys(),...seals.scanRows.keys()])) {
        if(Object.hasOwn(sealed,core))continue;
        const p=live.get(core),row=seals.scanRows.get(core),running=!!p && (p.live || p.active),paused=!!pauseOf(core);
        // Program Core's pause (the cards answer, ten seconds fresh) outranks the half-hourly scan's word: never Finished
        const word=paused?'Paused':running?'Running':row?.word || 'Status unknown';
        if((word==='Finished')!==(filter==='seal:finished'))continue;
        if(filter==='seal:finished' && !seals.showStarred && Object.hasOwn(state.stars,'program:'+core)){group.hidden++;continue;}
        status.set(core,{status:paused || running?word:row?.status || word,asOf:paused || running?null:row?.as_of || null,owed:Array.isArray(row?.owed)?row.owed:[]});
        if(p)group.programs.push(p);else group.scanOnly.push(row);
      }
      group.programs.sort((a,b)=>Number(b.live)-Number(a.live) || b.newest-a.newest);
      group.shown=[...group.programs.map(p=>p.core),...group.scanOnly.map(row=>row.core)];
      return group;
    }
    // @beacon[
    //   id=opc-pane@sealHead,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=A seal filter's header: the scan's as of (or "status from …; the last scan failed", never a blank list), N shown · M starred hidden with the ★ toggle, and in 🔓 Seal all shown: one preview line (Seal N: a accepted, b stopped · s carry session stars) whose Seal N posts one auto batch of exactly the rows shown, then Sealing X of N with Cancel for the not-started rest. 🔒 Sealed counts the sealed programs not in the list: under a narrower window "outside this time window, or only in 📦 History" with Show everything live (one tap, setView all, where ⋯ Unseal reaches them); under Everything live "only in 📦 History … Ask a Manager" once both live lists were read whole for it (listView, oc.view), else "not listed yet". Seal presses live only.,
    // ]
    function sealHead(group) {
      const seals=state.seals,filter=group.seal,scan=seals.scan,head=element('div',undefined,'seal-filter-head'),n=group.shown.length;
      const line=(text,cls)=>{const node=element('div',undefined,'seal-filter-line'+(cls?' '+cls:''));node.append(element('span',text));head.append(node);return node;};
      if(filter!=='seal:sealed')line(scan?.as_of?(scan.error?'status from '+asOf(scan.as_of)+'; the last scan failed':'status as of '+asOf(scan.as_of)):
        scan?.error?'No status yet: the last scan failed':seals.scanError?'Status unavailable: '+seals.scanError:scan?'The first status scan hasn’t finished yet':'Reading status…','seal-filter-scan');
      if(filter==='seal:sealed') {
        // The sealed programs not in this list: a narrower window may hide live ones, so one tap widens it to Everything live,
        // where ⋯ unseals them. Only once that list is read whole are the rest known to have no live conversations.
        const more=group.elsewhere,whole=state.listView==='all' && state.oc.view==='all';
        const count=line(state.archive?n+' sealed among the loaded History units':n+' sealed'+(!more?'':state.view!=='all'?' · '+more+' more outside this time window, or only in 📦 History':
          whole?' · '+more+' more only in 📦 History, with no live conversations: to unseal one, Ask a Manager':' · '+more+' more not listed yet: Everything live hasn’t finished loading'),'seal-filter-count');
        if(more && state.view!=='all')count.append(cardButton('Show everything live','seal-filter-widen',()=>void setView('all')));
        return head;
      }
      const count=line(n+' shown'+(group.hidden?' · '+group.hidden+' starred hidden':''),'seal-filter-count');
      if(filter==='seal:finished')count.append(cardButton(seals.showStarred?'Hide starred':'Show starred','seal-filter-starred',()=>{seals.showStarred=!seals.showStarred;seals.preview=null;inventory(true);}));
      if(filter!=='seal:finished' || state.archive || !seals.data?.queue)return head;
      // Seal all shown: a running batch's progress, else the one preview line, else the button.
      const entries=seals.data.queue.entries || [],open=e=>e.state==='queued' || e.state==='running';
      const batch=[...new Set(entries.filter(e=>e.batch && open(e)).map(e=>e.batch))].at(-1);
      if(batch) {
        const all=entries.filter(e=>e.batch===batch && e.state!=='cancelled'),started=all.filter(e=>e.state!=='queued').length;
        line(started?'Sealing '+started+' of '+all.length:'Queued '+all.length,'seal-filter-progress').append(
          cardButton('Cancel','seal-filter-cancel',()=>void sealPost({action:'cancel',batch})));
      } else if(seals.preview?.filter===filter) {
        const {cores,accepted,stars}=seals.preview;
        line('Seal '+cores.length+': '+accepted+' accepted, '+(cores.length-accepted)+' stopped'+(stars?' · '+stars+(stars===1?' carries':' carry')+' session stars':'')+'.','seal-filter-preview').append(
          cardButton('Seal '+cores.length,'seal-filter-go',()=>{seals.preview=null;void sealPost({action:'seal',via:SEAL_VIA,batch:true,items:cores.map(core=>({core,outcome:'auto'}))},cores);}),
          cardButton('Cancel','seal-filter-back',()=>{seals.preview=null;inventory(true);}));
      } else {
        const cores=group.shown.filter(core=>!sealFacts(core)?.active);
        if(cores.length)head.append(cardButton('Seal all shown','seal-filter-all',()=>{const rows=cores.map(core=>seals.scanRows.get(core));
          seals.preview={filter,cores,accepted:rows.filter(row=>row?.accepts).length,stars:rows.filter(row=>row?.session_stars>0).length};inventory(true);}));
      }
      return head;
    }
    // A program the status scan knows but the live list doesn't (outside the time window): its title, status and ⋯.
    function scanProgramRow(row) {
      const box=element('div',undefined,'program scan-only'),head=element('div',undefined,'program-head'),title=element('span',undefined,'program-title');
      head.dataset.anchor='scan:'+row.core;title.append(element('span',row.title || row.core,'name-text'));
      const rare=[];
      if(state.cards.cores.has(row.core)){const card=cardButton('📇','program-card-open',()=>openProgramCards(row.core));card.setAttribute('aria-label','Open program card');rare.push(card);}
      rare.push(...sealControl(row.core,'menu'),selectItem(row.core));
      if(state.select.on && !state.archive){title.prepend(selectBox(row.core));title.classList.add('with-select');box.classList.toggle('program-selected',state.select.cores.has(row.core));}
      if(rare.some(Boolean))title.append(overflowMenu(rare,'Program actions','program-menu'));
      head.append(title,element('span',['[ap:'+row.core+']',row.kind==='full'?'full program':row.kind==='quick'?'quick program':'program','no sessions in the live list'].join(' · '),'program-meta'));
      head.title=(row.title || row.core)+'\n[ap:'+row.core+'] · known to the status scan; none of its sessions is in the live list (outside the time window, or only in 📦 History)';
      box.append(head);const line=sealControl(row.core,'line',undefined,true);if(line)box.append(line);
      return box;
    }
    // The ★ entry this program's newest seal cleared, from its finished queue entry (the queue keeps its last 400), while the
    // program has no ★ now; null when it cleared none, or an unseal finished after it. What ⋯ Unseal puts back.
    function sealClearedStar(core) {
      if(Object.hasOwn(state.stars,'program:'+core))return null;
      for(const e of [...(state.seals.data?.queue?.entries || [])].reverse()) {
        if(e.core!==core || e.state!=='done')continue;
        if(e.action==='reopen')return null;
        if(e.action==='seal' && SEAL_UNDOABLE.has(e.reply?.result))return e.reply?.star?.entry?{...e.reply.star.entry,core}:null;
      }
      return null;
    }
    // ⋯ Unseal, the seal's only Undo now that no seal toasts: the unseal through the queue, then, once it is saved, the ★
    // the seal cleared (sealClearedStar, read when the menu was built) restored through the card route.
    async function sealUnseal(core,star,via=SEAL_VIA) {
      const answer=await sealPost({action:'unseal',via,cores:[core]},[core]);
      if(answer && star && !Object.hasOwn(state.stars,'program:'+core))await changeProgramCards('restore',[core],[star]);
      return answer;
    }
    // The queue's pause (an account refusal, two deadlines, the seals Dock unwritable): its own words and Resume.
    function sealPausedBar() {
      const paused=!state.archive && state.seals.data?.queue?.paused;if(!paused)return null;
      const bar=element('div',undefined,'program-seal-paused');bar.setAttribute('role','status');
      bar.append(element('span','⏸ '+(paused.message || 'Seals are paused.')),cardButton('Resume','program-seal-resume',()=>void sealPost({action:'resume'})));
      return bar;
    }
    // One bar at the top of Programs; rebuilt only when its words change, so a tap on Resume is never rebuilt away.
    function paintSealPaused() {
      const old=$('sessions-seal-paused'),bar=sealPausedBar(),anchor=$('sessions-notice');
      if(old && bar && old.dataset.message===bar.textContent)return;
      old?.remove();if(!bar || !anchor)return;
      bar.id='sessions-seal-paused';bar.dataset.message=bar.textContent;anchor.after(bar);
    }
    // ------------------------------------------------------------- selecting several programs: one ⋯ action for all of them
    // @beacon[
    //   id=opc-pane@selectMode,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One program selection for Programs and the shared desktop/phone Running strip, live-only. Ticks stay in state.select.cores across repaints, folds and section moves. An optional host re-homes the same paintSelectBar with counted Actions, Select none, Done, queued seal progress / Cancel and Unstar / Undo; it never copies the selection or the action paths. Programs' own controls return the bar to Programs. Done clears the ticks.,
    // ]
    function selectMode(on,core=null,host=null) {
      const select=state.select;
      if(on && (state.archive || !marks))return;
      if(select.host!==host){closeActionMenu();select.bar?.remove();select.bar=null;}
      select.host=on?host:null;
      select.on=!!on;
      if(on && core)select.cores.add(core);
      if(!on){select.cores.clear();select.batch=null;select.undo=null;}
      paintSelectBar();inventory(true);
    }
    function selectTick(cores,on) {
      for(const core of cores)if(on)state.select.cores.add(core);else state.select.cores.delete(core);
      paintSelectBar();inventory(true);
    }
    // A program head's tick box while selecting (programBlock, scanProgramRow); drawn: the cores this render shows.
    function selectBox(core) {
      const on=state.select.cores.has(core),box=element('span',on?'✓':'','program-select');
      box.dataset.select=core;box.title=(on?'Unselect':'Select')+' this program for the Actions above the list';
      pressable(box,()=>selectTick([core],!on));
      box.setAttribute('role','checkbox');box.setAttribute('aria-checked',String(on));box.setAttribute('aria-label',(on?'Unselect':'Select')+' program '+core);
      state.select.drawn.add(core);return box;
    }
    // ⋯ → ☑ Select on a program row: selection mode with this program ticked; while selecting, its tick toggles.
    function selectItem(core,host=null) {
      if(state.archive || !marks)return null;
      const on=state.select.on && state.select.host===host && state.select.cores.has(core);
      const item=cardButton('☑','program-select-item',()=>state.select.on && state.select.host===host?selectTick([core],!on):selectMode(true,core,host));
      item.dataset.menuLabel=on?'Unselect':'Select';
      item.title=on?'Unselect this program':'Select several programs, starting with this one, then apply one action to all of them';
      return item;
    }
    // A section heading's Select all N shown while selecting: the program rows this render draws in it (cores, filled as
    // they are drawn; paint() once they are), so a long Favorite programs list is ticked in one tap.
    function sectionSelect(cores) {
      const control=element('span',undefined,'section-select');control.hidden=true;
      pressable(control,()=>selectTick(cores,!cores.every(core=>state.select.cores.has(core))));
      control.paint=()=>{
        const n=cores.length,all=n>0 && cores.every(core=>state.select.cores.has(core));
        control.hidden=!n;control.textContent=(all?'Unselect all ':'Select all ')+n+' shown';control.setAttribute('aria-pressed',String(all));
        control.title=all?'Unselect every program shown in this section':'Select every program shown in this section (not its stubs): unselect the few to keep, then choose one of the Actions';
      };
      return control;
    }
    // What each bulk action would do for the ticked programs, from the facts the row's own ⋯ reads: ★ and 📌 from the
    // marks; Seal for every program its ⋯ offers a seal (Finish for a seal missing its index line, Seal again for a
    // lost seal record), none already queued or sealing; Seal and accept only where its ⋯ offers it (cardDone, or the
    // status scan says finished), never for a paused program. Release uses the same unsealed, not-queued set, excluding a
    // half-written seal and a paused quick program (U03: its ⋯ offers none). There is no bulk Pause.
    // Keep / Remove Keep use the card's existing active-star mark, independently of seal facts.
    function bulkPlan() {
      const seals=state.seals,live=!state.archive && !!seals.data?.queue;
      const plan={total:state.select.cores.size,unstar:[],star:[],keep:[],unkeep:[],pin:[],unpin:[],seal:[],release:[],release_revoke:[],accept:[],busy:0};
      for(const core of state.select.cores) {
        if(state.starsAvailable===true)(Object.hasOwn(state.stars,'program:'+core)?plan.unstar:plan.star).push(core);
        const star=state.stars['program:'+core];
        if(!state.archive && marks && state.starsAvailable===true && star && !state.cards.pending.has(core))
          (star.mark==='keep'?plan.unkeep:plan.keep).push(core);
        if(marks)(Object.hasOwn(state.showcase,'program:'+core)?plan.unpin:plan.pin).push(core);
        const facts=live?sealFacts(core):null;if(!facts)continue;
        if(facts.active){plan.busy++;continue;}
        const row=seals.scanRows.get(core);
        if(facts.sealed){if(seals.notes.get(core)?.state==='lost')plan.seal.push({core,outcome:'stopped'});continue;}
        if(row?.finish){plan.seal.push({core,outcome:'auto'});continue;}
        plan.seal.push({core,outcome:'stopped'});
        const paused=!!pauseOf(core); // Dan's ⏸ (U03): never offered for seal; a quick one sheds nothing before its seal
        if(!paused || programKind(core)==='full'){plan.release.push({core});if(facts.release)plan.release_revoke.push({core});}
        if(!paused && (cardDone(state.cards.byCore.get(core)) || row?.finished))plan.accept.push({core,outcome:'completed'});
      }
      return plan;
    }
    // @beacon[
    //   id=opc-pane@bulkRun,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One bulk action owner for Programs and the shared Running strip. Keep / Remove Keep call the existing card Keep toggle for each eligible active star, rechecking the intended mark before each call; Unstar uses the cards' exact Clear / Undo. Star and Pin / Unpin use existing marks batches. Seal, Seal and accept, Release and Revoke release keep the same queue, progress, Cancel and host device. No new Keep writer or store, no confirmation; ticks stay for another action.,
    // ]
    async function bulkRun(what) {
      const select=state.select,targets=bulkPlan()[what];
      if(!targets?.length || select.busy || state.archive || !marks)return;
      select.busy=what;paintSelectBar();
      try {
        if(what==='unstar') {
          const before=state.cards.undo.at(-1);await changeProgramCards('clear',targets);
          const top=state.cards.undo.at(-1);if(top!==before)select.undo=top;
        } else if(what==='keep' || what==='unkeep') {
          // The existing card owner toggles one star. Skip a target already changed (or unstarred) while we awaited it.
          for(const core of targets) {
            const star=state.stars['program:'+core];
            if(star && (star.mark==='keep')!==(what==='keep'))await changeProgramCards('keep',[core]);
          }
        } else if(what==='star') {
          const op=await starWrite(()=>marks.stars.setMany(Object.fromEntries(targets.map(core=>['program:'+core,{}]))));
          if(op?.ok){void list();void ocList();}
          inventory();void loadProgramCards(true);
        } else if(what==='pin' || what==='unpin') {
          await marks.showcase.setMany(Object.fromEntries(targets.map(core=>['program:'+core,what==='pin'?{}:null])));inventory(true);
        } else {
          const releasing=what==='release' || what==='release_revoke';
          const data=await sealPost({action:releasing?what:'seal',via:select.host?.dataset.sealVia || SEAL_VIA,batch:true,
            items:targets.map(({core,outcome})=>releasing?{core}:{core,outcome,clear_star:false})},targets.map(item=>item.core));
          const batch=data?.queued?.find(e=>e.batch)?.batch;if(batch)select.batch=batch;
        }
      } finally {select.busy='';paintSelectBar();}
    }
    // The selection bar above the list (beside the seal queue's paused bar), rebuilt only when what it says changes and
    // never under its own open Actions menu, so a tap is never rebuilt away. Also keeps global ⋯'s ☑ item current.
    function paintSelectBar() {
      const select=state.select,old=select.bar || $('sessions-select-bar'),anchor=select.host || $('sessions-notice'),toggle=$('sessions-select-mode');
      if(toggle){toggle.hidden=!!state.archive || !marks;toggle.dataset.menuLabel=select.on?'Stop selecting programs':'Select programs';toggle.setAttribute('aria-pressed',String(select.on));}
      if(!select.on || state.archive || !anchor){old?.remove();select.bar=null;return;}
      const plan=bulkPlan(),entries=(state.seals.data?.queue?.entries || []).filter(e=>!!select.batch && e.batch===select.batch && e.state!=='cancelled');
      const undo=select.undo && state.cards.undo.includes(select.undo)?select.undo:null,drawn=select.host?select.hostDrawn:select.drawn;
      const hidden=[...select.cores].filter(core=>!drawn.has(core)).length;
      const sourceNotice=$('sessions-notice'),problem=select.host && sourceNotice && !sourceNotice.hidden && sourceNotice.dataset.error==='true'?sourceNotice.textContent:'';
      const kinds=['unstar','star','keep','unkeep','pin','unpin','seal','release','release_revoke','accept'];
      const signature=JSON.stringify([plan.total,hidden,kinds.map(k=>plan[k].length),plan.busy,select.busy,entries.map(e=>e.state),undo?.length || 0,state.cards.undoBusy,state.seals.data?.queue?.paused,problem]);
      if(old && (old.dataset.signature===signature || state.actionMenu && old.contains(state.actionMenu.home)))return;
      const bar=element('div',undefined,'program-select-bar');bar.id='sessions-select-bar';bar.dataset.signature=signature;
      bar.setAttribute('role','region');bar.setAttribute('aria-label','Selected programs');
      const line=element('div',undefined,'select-bar-line');bar.append(line);
      line.append(element('span',plan.total+' selected','select-bar-count'));
      if(hidden)line.append(element('span',hidden+' not shown here','select-bar-hidden'));
      // Each item says how many of the selected programs it changes: a mixed selection offers Pin 5 of 8 and Unpin 3 of 8.
      const items=[],item=(what,glyph,words,title)=>{
        const n=plan[what].length;if(!n)return;
        const button=cardButton(glyph,'select-bulk-'+what,()=>void bulkRun(what));button.dataset.bulk=what;button.disabled=!!select.busy;
        button.dataset.menuLabel=words+' '+n+(n<plan.total?' of '+plan.total:'');button.title=title;items.push(button);
      };
      item('unstar','☆','Unstar','Remove these programs from Favorite programs (★ off). Undo, here, puts every star back whole.');
      item('star','★','Star','Add these programs to Favorite programs (★ on)');
      item('keep','✓','Keep',KEEP_TITLE);
      item('unkeep','↩','Remove Keep',UNKEEP_TITLE);
      item('pin','📌','Pin','Pin these programs to 📌 Pinned · visual only; stars and cards stay unchanged');
      item('unpin','📌','Unpin','Unpin these programs from 📌 Pinned · visual only');
      item('seal','🔒','Seal','Seal each as stopped (no verdict): its legs stop, and its live conversations trim from 7 days on. One at a time on the server; Undo is each row’s ⋯ → 🔓 Unseal.');
      item('release','📤','Release',RELEASE_TITLE);
      item('release_revoke','↩','Revoke release',REVOKE_RELEASE_TITLE);
      item('accept','✓','Seal and accept','Seal each as completed: its record says finished. Only the programs whose card says done with nothing owed, or whose status scan says finished. Undo is each row’s ⋯ → 🔓 Unseal.');
      if(items.length) {
        const menu=overflowMenu(items,'Actions for the selected programs','select-bar-menu');
        menu.querySelector('.sidebar-menu-toggle').textContent=select.busy?'Working…':'Actions ▾';line.append(menu);
      } else if(plan.total)line.append(element('span',plan.busy?'already queued or running on the server':'no action applies to them','select-bar-hint'));
      if(plan.total)line.append(cardButton('Select none','select-bar-none',()=>selectTick([...select.cores],false)));
      line.append(cardButton('Done','select-bar-done',()=>selectMode(false)));
      if(entries.length) {
        const row=element('div',undefined,'select-bar-line select-bar-progress'),open=entries.filter(e=>e.state==='queued' || e.state==='running');
        const action=entries[0].action,releasing=action==='release',revoking=action==='release_revoke',
          working=releasing?'Releasing':revoking?'Revoking release':'Sealing',
          done=releasing?'Released':revoking?'Revoked release':'Sealed',failed=releasing?'not released':revoking?'not revoked':'not sealed';
        if(open.length) {
          const started=entries.filter(e=>e.state!=='queued').length,batch=select.batch;
          row.append(element('span',started?working+' '+started+' of '+entries.length:'Queued '+entries.length),
            cardButton('Cancel','select-bar-cancel',()=>void sealPost({action:'cancel',batch})));
        } else {
          const refused=entries.filter(e=>e.state==='refused' || e.state==='uncertain').length;
          row.append(element('span',done+' '+(entries.length-refused)+' of '+entries.length+(refused?' · '+refused+' '+failed+': each says why on its row':'')),
            cardButton('✕','select-bar-dismiss',()=>{select.batch=null;paintSelectBar();}));
        }
        bar.append(row);
      }
      if(undo) {
        const row=element('div',undefined,'select-bar-line select-bar-undo');
        const button=cardButton('Undo','select-bar-undo-button',()=>{
          if(state.cards.undoBusy)return;state.cards.undoBusy=true;button.disabled=true;
          void changeProgramCards('restore',undo.map(p=>p.core),undo).then(()=>{select.undo=null;paintSelectBar();});
        });
        button.disabled=state.cards.undoBusy;row.append(element('span','Unstarred '+undo.length),button);bar.append(row);
      }
      if(select.host){const paused=sealPausedBar();if(paused)bar.append(paused);}
      if(problem){const row=element('div',problem,'select-bar-problem');row.setAttribute('role','status');bar.append(row);}
      old?.remove();if(select.host)anchor.append(bar);else anchor.after(bar);select.bar=bar;
    }
    // An OpenCode tree row (an /api/opencode/programs row, or its 📦 History copy) is outlined by its own ses_ id.
    function ocSelected(id) { return (isOpenCode(state.session) || state.session?.archivedBackend==='opencode') && state.session.id===id; }
    function managerNames(row) { return isOpenCode(row)?[row.title]:[row?.sessionLabel,row?.title]; }
    function isManagerRow(row) {
      return !!row && !archived(row) && (isOpenCode(row)?!row.parentId && openCodeManagerClaim(row):roleFactsOf(row).isManager && role(row)!=='subagent');
    }
    function managerRows() {
      return [...state.inventory,...state.oc.rows,...(state.managerFamilyRows?.claude || []),...(state.managerFamilyRows?.opencode || [])];
    }
    function compareManagerRows(a,b) {
      const key=r=>({names:managerNames(r),created:r.createdAt,id:identityOf(r)}),compare=globalThis.opcManagerOrder?.compare;
      return compare?compare(key(a),key(b)):(b.createdAt || 0)-(a.createdAt || 0);
    }
    // The newest Manager by the one Manager order, chosen once per render (inventory clears it): every new
    // inventory can improve it.
    function newestManagerRow() {
      if(state.archive)return null;
      if(state.fallbackManager)return state.fallbackManager;
      const rows=managerRows().filter(isManagerRow).sort(compareManagerRows);
      return state.fallbackManager=rows[0] || null;
    }
    // One Manager's conversation opened and selected, as a deliberate click on its row does: the validated Send / Refine path.
    function openManagerRow(row) { deliberateOpen(()=>{showPane('conversation');if(isOpenCode(row))void openOpenCode(row);else void browse(row);}); }
    // @beacon[
    //   id=opc-pane@currentManager,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The editor's read-only lookup for the banner and for Reply: the current Manager is Programs' top row, never reconnect's writable-first alternative. The banner asks about its selected target. Reply asks about the exact replied-in Manager and gets both registry hints without choosing a row or granting Send authority. History has no live list.,
    // ]
    function currentManager(target, forReply = false) {
      const row=newestManagerRow();if(!row)return null;
      const same=r=>isOpenCode(r)?r.id===target?.sessionId:!!target?.executionId && r.executionId===target.executionId;
      const listed=managerRows().find(same);
      if(forReply) {
        const registered=r=>isManagerRow(r) && (isOpenCode(r) || role(r)==='manager' && !!r.targetRef);
        const here=[listed,state.session].find(r=>registered(r) && same(r));
        const choice=r=>({session:isOpenCode(r)?'opencode:'+r.id:(isAntigravity(r)?'antigravity:':'claude:')+r.executionId,names:managerNames(r),row:r});
        return here && registered(row) ? {here:choice(here),current:choice(row)} : null;
      }
      return {id:isOpenCode(row)?row.id:row.executionId,backend:isOpenCode(row)?'opencode':hostBackend(row),names:managerNames(row),
        sendable:isOpenCode(row) || row.source==='host' && (!ended(row) || reconnectable(row)),targetNames:listed?managerNames(listed):null};
    }
    // The banner's tap: that same Manager, if it still is the current one, through its row's own path.
    function openCurrentManager(id) {
      const row=newestManagerRow();
      if(!row || (isOpenCode(row)?row.id:row.executionId)!==id)return false;
      openManagerRow(row);return true;
    }
    // The top group is a browsing preference, never the editor's Send target. Explicit Manager choices
    // stick until another Manager is chosen; with none, the newest Manager's family stands in.
    function selectedManager() {
      if(state.archive)return null;
      const row=sidebarOnly?state.sidebarManager:state.session;
      if(isManagerRow(row))state.topManager=row;
      return state.topManager || newestManagerRow();
    }
    function sameManagerFamily(row,selected=selectedManager()) {
      if(!selected)return false;
      const parse=globalThis.opcManagerOrder?.parse,a=parse?.(...managerNames(row)),b=parse?.(...managerNames(selected));
      return a && b?a.index===b.index:identityOf(row)===identityOf(selected);
    }
    function inventoryCreated(row) { return typeof row.createdAt==='number' && Number.isFinite(row.createdAt)?row.createdAt:0; }
    function compareClaudeInventoryRows(a,b) { return Number(writable(b))-Number(writable(a)) || inventoryCreated(b)-inventoryCreated(a); }
    // In Programs' inventory order, the first non-host primary sharing a host UUID is its native transcript.
    function hostTranscriptTwins(primaries) {
      const hostUuids=new Set(primaries.filter(r=>r.source==='host' && r.uuid).map(r=>r.uuid)),twins=new Map();
      for(const row of primaries)if(row.source!=='host' && row.uuid && hostUuids.has(row.uuid) && !twins.has(row.uuid))twins.set(row.uuid,row);
      return twins;
    }
    let managerFamilyPressOpen=false;
    // @beacon[
    //   id=opc-pane@paintManagerFamily,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Desktop name drop-down offers the newest Manager's family from any live conversation, followed by the viewed older Manager's family across a divider; the current family's own menu stays unchanged. Uses Programs' sameManagerFamily, inventory-first identity precedence over summaries and the viewed fallback, shared host-UUID native-twin exclusion in inventory order and opcManagerOrder within each family. A mounted popover keeps its entry nodes keyed by identity, so a family read or name update during a press never replaces the pressed entry, and a window resize closes an open menu; same-name members show their backend hint. The checked entry only closes it, other choices call openManagerRow. No reads, pane changes or phone control; archived names stay plain.,
    // ]
    function paintManagerFamily(name,row) {
      const menu=$('history-manager-family');if(!menu)return;
      const current=sidebarOnly || archived(row)?null:newestManagerRow(),viewed=isManagerRow(row);
      if(sidebarOnly || !row || !viewed && !current) {
        menu.ontoggle=null;menu.hidePopover();
        for(const attr of ['role','tabindex','aria-haspopup','aria-expanded','aria-controls'])name.removeAttribute(attr);
        name.onclick=null;name.onkeydown=null;name.onpointerdown=null;name.onpointercancel=null;managerFamilyPressOpen=false;return;
      }
      const known=new Map();
      for(const candidate of [...managerRows(),row])if(!known.has(identityOf(candidate)))known.set(identityOf(candidate),candidate);
      const candidates=[...known.values()],twins=hostTranscriptTwins(candidates.filter(r=>!isOpenCode(r) && role(r)!=='subagent').sort(compareClaudeInventoryRows));
      const families=current?[current]:[];
      if(viewed && !sameManagerFamily(row,current))families.push(row);
      const groups=families.map(family=>candidates.filter(r=>isManagerRow(r) && sameManagerFamily(r,family) && twins.get(r.uuid)!==r).sort(compareManagerRows));
      const rows=groups.flat(),divider=groups.length>1?groups[0].length:-1;
      const signature=JSON.stringify(rows.map(r=>[identityOf(r),sessionName(r)]));
      if(menu.dataset.signature!==signature) {
        const byIdentity=new Map([...menu.children].map(button=>[button.dataset.identity,button]));
        const wanted=new Set(rows.map(identityOf));
        for(const button of [...menu.children])if(!button.dataset.identity || !wanted.has(button.dataset.identity))button.remove();
        rows.forEach((r,i)=>{
          const backend=isOpenCode(r)?'OpenCode':isAntigravity(r)?'Neon':'Claude',shared=rows.filter(x=>sessionName(x)===sessionName(r)).length>1,label=sessionName(r)+'|'+(shared?backend:'');
          let button=byIdentity.get(identityOf(r));
          if(!button){button=element('button',sessionName(r));button.type='button';button.setAttribute('role','menuitemradio');button.dataset.identity=identityOf(r);}
          if(button.dataset.label!==label){
            button.textContent=sessionName(r);
            if(shared)button.append(element('span',' · '+backend,'manager-family-hint'));
            button.title=sessionName(r)+' · '+backend;button.dataset.label=label;
          }
          if(menu.children[i]!==button)menu.insertBefore(button,menu.children[i] || null);
        });
        menu.dataset.signature=signature;
      }
      for(const [i,button] of [...menu.children].entries()) {
        const checked=identityOf(rows[i])===identityOf(row);
        button.classList.toggle('manager-family-start',i===divider && i>0);
        button.setAttribute('aria-checked',String(checked));
        button.onclick=()=>{menu.hidePopover();name.focus();if(!checked)openManagerRow(rows[i]);};
      }
      name.setAttribute('role','button');name.setAttribute('tabindex','0');name.setAttribute('aria-haspopup','menu');name.setAttribute('aria-controls',menu.id);
      name.setAttribute('aria-expanded',String(menu.matches(':popover-open')));
      menu.ontoggle=()=>name.setAttribute('aria-expanded',String(menu.matches(':popover-open')));
      // Native auto-popover light-dismiss can close it on pointerup, before this same name's click.
      // Remember pointerdown across clock repaints so that click closes, rather than reopening it.
      name.onpointerdown=()=>{managerFamilyPressOpen=menu.matches(':popover-open');};
      name.onpointercancel=()=>{managerFamilyPressOpen=false;};
      name.onclick=()=>{
        const close=managerFamilyPressOpen || menu.matches(':popover-open');managerFamilyPressOpen=false;
        if(close){menu.hidePopover();return;}
        const box=name.getBoundingClientRect();menu.style.left=box.left+'px';menu.style.top=box.bottom+4+'px';
        menu.style.maxHeight=Math.max(80,doc.documentElement.clientHeight-box.bottom-12)+'px';
        menu.showPopover({source:name});
        menu.style.left=Math.max(4,Math.min(box.left,doc.documentElement.clientWidth-menu.offsetWidth-4))+'px';
        (menu.querySelector('[aria-checked="true"]') || menu.firstElementChild)?.focus();
      };
      name.onkeydown=event=>{if(['Enter',' ','ArrowDown','ArrowUp'].includes(event.key)){event.preventDefault();managerFamilyPressOpen=false;name.onclick();if(event.key==='ArrowUp')menu.lastElementChild?.focus();}};
      menu.onkeydown=event=>{
        if(!['ArrowDown','ArrowUp','Home','End'].includes(event.key))return;
        event.preventDefault();const buttons=[...menu.children],at=buttons.indexOf(doc.activeElement);
        buttons[event.key==='Home'?0:event.key==='End'?buttons.length-1:(at+(event.key==='ArrowDown'?1:-1)+buttons.length)%buttons.length]?.focus();
      };
    }
    // @beacon[
    //   id=opc-pane@inTopSection,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Who the always-visible top section holds. Desktop: the opened Manager's family and always the newest Manager's family (newestManagerRow), so opening an older Manager never sends the newest down to Running now or home; Manager order draws the newest first. Phone Programs: the selected family alone, because the phone reaches Managers through the /m chip strip, whose first chip is always the newest.,
    // ]
    function inTopSection(row) { return sameManagerFamily(row) || !sidebarOnly && sameManagerFamily(row,newestManagerRow()); }
    function familyRows(rows,opencode=false) {
      return (rows || []).filter(row=>(opencode?openCodeManagerClaim(row):realRole(row)==='manager' && role(row)!=='subagent') && inTopSection(row));
    }
    // @beacon[
    //   id=opc-pane@paintPinnedFold,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Phone Programs: the pinned Manager family's one-line fold (m-programs.html #sessions-pinned-fold) above its rows. It says what it holds (how many Managers, their names as room allows), the family's unread rounds (its rows' unreadOf counts summed, read through this bar so a folded family is counted too; hidden at 0) and the hidden rows' ⛔ and busy/waiting count; a tap shows or folds the family, folded by default and remembered on this device (pane_sidebar_pinned_open). m-programs.css folds phone-sized frames only, so an iPad and the desktop keep the family as it was. Repaints only when what it says changes, so a tap is never rebuilt under the finger.,
    // ]
    function paintPinnedFold(entries) {
      const bar=$('sessions-pinned-fold'),box=$('sessions-pinned');
      if(!sidebarOnly || !bar || !box)return;
      const open=state.pinnedOpen,names=entries.map(entry=>entry.node?nodeName(entry.node):displayName(entry.row));
      const own=entries.map(entry=>activityOf(entry.key).own),busy=own.filter(s=>s==='busy').length,waiting=own.filter(s=>s==='waiting').length;
      const halted=entries.map(entry=>haltOf(entry.row || entry.node.row)?.line).filter(Boolean);
      const doing=[busy?busy+' busy':null,waiting?waiting+' waiting':null].filter(Boolean).join(' · ');
      // The family's unread rounds, its rows' counts summed (unreadOf; read through this bar, which stays in view folded).
      const unread=entries.reduce((sum,entry)=>{const row=entry.row || entry.node.row,oc=entry.node?.backend==='opencode',n=unreadOf(row,unreadKey(row,oc),oc,[bar],activityOf(entry.key).any);return sum+(Number.isSafeInteger(n)?n:0);},0);
      box.dataset.folded=String(!open);bar.hidden=!entries.length;
      const signature=JSON.stringify([open,names,doing,halted,unread]);if(signature===state.pinnedFold)return;
      state.pinnedFold=signature;
      const word=element('span',(names.length>1?names.length+' Managers':'Manager')+':','role-word');word.dataset.role='manager';
      bar.replaceChildren(element('span',open?'▾':'▸','pinned-fold-toggle'),word,element('span',names.join(', '),'pinned-fold-names'));
      const count=unreadBadge(unread);if(count){count.title=unread+(unread===1?' finished round':' finished rounds')+' unread in this Manager family';bar.append(count);}
      if(halted.length){const flag=element('span','⛔','halt-flag');flag.setAttribute('aria-label',halted.join('\n'));bar.append(flag);}
      if(doing){const badge=element('span',doing,'rollup-badge');badge.dataset.state=waiting?'waiting':'busy';bar.append(badge);}
      bar.setAttribute('aria-expanded',String(open));
      bar.title=(open?'Fold the pinned Manager family into this line':'Show the pinned Manager family')+': '+names.join(', ');
      bar.setAttribute('aria-label',bar.title+(unread?' · '+unread+' unread':'')+(halted.length?' · ⛔ usage limit':'')+(doing?' · '+doing:''));
    }
    function togglePinned() {
      state.pinnedOpen=!state.pinnedOpen;
      try{doc.defaultView?.localStorage?.setItem(PINNED_OPEN,String(state.pinnedOpen));}catch(_){/* display preference only */}
      inventory(true);
    }
    // @beacon[
    //   id=opc-pane@selectManagerFamily,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Phone Programs keeps the last chosen Manager family while reading other sessions; the already-read full picker supplies every sibling and the newest-index fallback when no Manager is chosen. No extra reads, targeting, draft, star or fold changes.,
    // ]
    function selectManagerFamily(row,rows=[]) {
      if(!sidebarOnly)return;
      const signature=JSON.stringify([row,rows]);if(signature===state.sidebarManagerSignature)return;
      state.sidebarManagerSignature=signature;
      if(isManagerRow(row))state.sidebarManager=row;
      state.managerFamilyRows={claude:rows.filter(r=>!isOpenCode(r) && isManagerRow(r)),opencode:rows.filter(r=>isOpenCode(r) && isManagerRow(r))};
      inventory();
    }
    // @beacon[
    //   id=opc-pane@loadManagerFamily,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Desktop follows unwindowed Claude Manager summaries by version on the separate ten-second sidebar cycle; a full walk sends no since and publishes only when complete. OpenCode's Manager read remains independent. Both keep every numbered family including closed siblings; failed or superseded reads keep the last family without changing targeting.,
    // ]
    async function loadManagerFamily() {
      if(sidebarOnly || state.archive)return;
      const source=state.sourceGeneration,key='all';
      if(state.familyLoad?.key===key)return; // the independent sidebar cycle owns the ten-second cadence
      const load={key};state.familyLoad=load;
      const current=()=>!state.archive && source===state.sourceGeneration;
      const previous=state.managerFamilyRows || {claude:[],opencode:[]};
      await Promise.all([
        (async()=>{try {
          const rows=[],seen=new Set();let cursor=null,version=null,delta=false;
          do {
            const data=await json('/api/claude/sessions?details=0&native=0&role=Manager'+
              (cursor?'&cursor='+encodeURIComponent(cursor):state.familyVersion?'&since='+encodeURIComponent(state.familyVersion):''));envelope(data);
            if(!current())return;
            if(!Array.isArray(data.sessions) || data.hasMore && (!ref(data.nextCursor) || seen.has(data.nextCursor)))throw new Error('invalid Manager inventory');
            delta=data.delta===true;
            if(!delta)state.familyVersion=null; // a fallback full answer starts a walk, never since + cursor
            rows.push(...data.sessions);cursor=data.hasMore?data.nextCursor:null;if(cursor)seen.add(cursor);
            version=data.version;
            if(delta) {
              const held=new Map((state.managerFamilyRows?.claude || previous.claude).map(row=>[row.executionId,row]));
              for(const sid of data.removed || [])held.delete(sid);
              for(const row of rows)held.set(row.executionId,row);
              rows.splice(0,rows.length,...held.values());
            }
          } while(cursor);
          if(current()){
            state.familyVersion=typeof version==='string'?version:null;
            const next=rows.filter(isManagerRow),changed=JSON.stringify(next)!==JSON.stringify(state.managerFamilyRows?.claude || previous.claude);
            state.managerFamilyRows={...(state.managerFamilyRows || previous),claude:next};if(changed)inventory();
          }
        } catch(e){if(current() && e.code===409)state.familyVersion=null;/* Next ten-second cycle starts the walk; no immediate retry. */}})(),
        (async()=>{try {
          // Its Manager rows alone (role=Manager), never the whole list; a server without that query answers 400.
          let data;
          try {data=await json('/api/opencode/programs?role=Manager');}
          catch(e) {if(e.code!==400)throw e;data=await json('/api/opencode/programs');}
          if(current() && data.status==='complete' && Array.isArray(data.sessions)){
            state.managerFamilyRows={...(state.managerFamilyRows || previous),opencode:data.sessions.filter(isManagerRow)};inventory();}
        } catch(_){/* An unavailable backend must not hide the other half of the family. */}})()
      ]);
      if(current()){state.familyRead={key,at:Date.now()};if(!state.topManager)state.topManager=selectedManager();}
      if(state.familyLoad===load)state.familyLoad=null;
    }
    // @beacon[
    //   id=opc-pane@loadTrimmed,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=On the live list cycle (at most once a minute; a server without the route, 404, again in five minutes) reads GET /api/history/trimmed, History's {program core: count} of conversations its trim removed from the live stores, into state.trimmed for lineageTree's p.trimmed: the program row's '(N trimmed into 📦 History)'. Never in 📦 History; a failure keeps the last counts.,
    // ]
    async function loadTrimmed() {
      const t=state.trimmed ??= {byCore:new Map(),busy:false,at:0,available:null},now=Date.now();
      if(state.archive || t.busy || now-t.at<(t.available===false?300000:60000))return;
      t.busy=true;t.at=now;const source=state.sourceGeneration;
      try {
        const data=await json('/api/history/trimmed',{},Infinity);
        if(data?.schemaVersion!==1 || data.backend!=='history' || !['complete','empty'].includes(data.status) ||
          !data.trimmed || typeof data.trimmed!=='object' || Array.isArray(data.trimmed))throw Error('invalid trimmed schema');
        t.available=true;
        if(state.archive || source!==state.sourceGeneration)return;
        const byCore=new Map(Object.entries(data.trimmed).filter(([core,n])=>/^[A-Z0-9]{6}$/.test(core) && Number.isSafeInteger(n) && n>0));
        const changed=byCore.size!==t.byCore.size || [...byCore].some(([core,n])=>t.byCore.get(core)!==n);
        t.byCore=byCore;if(changed)inventory();
      } catch(e) {if(e.code===404)t.available=false;/* keep the last counts */}
      finally {t.busy=false;}
    }
    function programStarred(entry) { return !state.archive && entry.key.startsWith('p:') && Object.hasOwn(state.stars,'program:'+entry.core); }
    // @beacon[
    //   id=opc-pane@placeOf,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The sole whole-entry placement decision: live visual pins in Pinned first then the top section (inTopSection: the sticky Manager family and on desktop always the newest Manager's family, ahead of activity) active/pointer-held work in Running now starred programs in Favorites else home. Section/Pinned filters project the same placement with stubs; History ignores live pins and stars. Roles stay flattened.,
    // ]
    function placeOf(entry) {
      const whole=wholeFilter($('sessions-role').value || 'all');
      if(!state.archive && whole && Object.hasOwn(state.showcase,showcaseKey(entry)))return 'showcase';
      if(whole && entry.node?.backend==='opencode' && !entry.node.parent && entry.node.lin.kind==='manager' && inTopSection(entry.node.row))return 'pinned';
      if(whole && entry.key.startsWith('r:') &&
        realRole(entry.row)==='manager' && role(entry.row)!=='subagent' && inTopSection(entry.row))return 'pinned';
      if(activityOf(entry.key).any)return 'running';
      if(state.sidebarHover && state.placed.get(entry.key)==='running')return 'running';
      if(whole && programStarred(entry))return 'favorite';
      return 'home';
    }
    // @beacon[
    //   id=opc-pane@setSidebarHover,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Holds running placements while the pointer is inside the list; leaving releases that hold and requests a rebuild through inventory, which waits for an open actions menu. The phone page wires it for a mouse only so a touch lift cannot swallow its tap.,
    // ]
    function setSidebarHover(on) { state.sidebarHover=!!on;if(!on)inventory(); }
    // ---- the editor's Running strip (running-strip.js): what Running now holds, minus Managers, read from this list
    // A session counts as active when its own turn is open or it waits, or native subagents of its own are running.
    function ownActive(it) { const a=activityOf(it.key);return a.own==='busy' || a.own==='waiting' || a.agents>0; }
    // One hover line per active session: its role and name, what it is doing, and the waits the Programs row names.
    function stripSession(it) {
      const a=activityOf(it.key),doing=a.own==='busy'?'busy':a.own==='waiting'?(a.inferred?'waiting (best guess)':'waiting'):a.agents+' subagent'+(a.agents===1?'':'s')+' running';
      const waits=[...(it.backend==='opencode'?blockingWaits(it.row):[]),...(a.own==='waiting'?waitsOf(it.row):[])].filter(w=>w.recogniser).map(waitDescription);
      return {key:it.key,text:(ROLE_BADGE[nodeRole(it)] || 'Session')+': '+handleName(nodeName(it),treeHandle(it))+' · '+doing,waits};
    }
    // A session's own hover lines, as its Programs row's line 2 and hover say them.
    function stripRowLines(it) {
      const row=it.row,claude=it.backend==='claude',facts=claude?factsParts(row.turnFacts):null;
      return [(ROLE_BADGE[nodeRole(it)] || 'Session')+' · '+backendName(rowBackend(it))+(treeHandle(it)?' · '+treeHandle(it):'')+(typeof row.managerSession==='string'?' · for Manager-Session-'+row.managerSession:''),
        claude?sessionStatus(row,false):[shortModel(row.model),dollars(row.cost)].filter(Boolean).join(' · ') || null,
        facts?facts.models+(facts.levels.length?' · '+facts.levels.join(', '):''):null,
        ...(claude?claudeTurnTimes(row):ocTurnLine(row)).split('\n')].filter(Boolean);
    }
    // @beacon[
    //   id=opc-pane@runningItems,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The shared Running strip's plain-data projection of active full and quick programs then freestanding workers forks and forklifts; Managers stay out. Existing activity counts facts hover lines activity spans and ledger identities stay intact. Programs carry card progress and structured Reports items from the existing card requests. A strip read keeps the hidden Programs activity lane alive; no new read store or timer. The snapshot's source/error/observation carry the merged feed status: live while no feed is stale or unknown; stale while rows are held under a degraded feed or the App's own 15 s local evidence has expired (host inventory age, a host row's unknown/stale activity, or a stale OpenCode observation); unavailable when nothing is cached and both feeds are unknown. An absent server observation with fresh local evidence stays live.,
    // ]
    function runningItems() {
      state.stripReadAt=Date.now();
      const tree=state.tree,now=Date.now()/1000;
      if(sidebarOnly)return {schemaVersion:1,source:'unavailable',items:[]};
      if(state.archive)return {schemaVersion:1,source:'history',items:[]};
      // One feed-status merge: an explicit server observation from either reader outranks local age, and the
      // App's own expired evidence still degrades the snapshot; absent observation with fresh evidence stays live.
      const claudeObs=state.claudeObservation,ocObs=state.opencodeObservation;
      const hostFail=!!(state.hostActivityFailure && state.hostActivityFailure.at>(state.inventoryAt || 0));
      // Local evidence ages out even when no server observation names it: the same 15 s rule the row helpers
      // use (hostActivityFailure / sidebarActivity / ocEvidence) applies to the whole Running snapshot.
      const nowMs=Date.now(),local=[];
      if(state.inventoryAt>0 && nowMs-state.inventoryAt>OC_EVIDENCE_MS)local.push('last observation stale; refreshing');
      else {
        const hostRows=[...(tree?tree.byId.values():[])].filter(it=>it.backend==='claude' && it.row?.source==='host').map(it=>it.row)
          .concat((state.sidebarRoots || []).filter(row=>row?.source==='host'));
        if(hostRows.some(row=>hostActivityFailure(row)) || (state.activity instanceof Map && [...state.activity.values()].some(entry=>entry.unknown===true)))
          local.push('last observation stale; refreshing');
      }
      const ocAt=[state.ocActivity?.observedAt,state.oc?.observedAt].filter(v=>typeof v==='number' && Number.isFinite(v));
      if(state.oc.rows.length>0 && (!ocAt.length || nowMs-Math.max(...ocAt)>OC_EVIDENCE_MS))
        local.push('last observation stale; refreshing');
      let combinedObs=null;
      if(claudeObs || ocObs || hostFail || local.length) {
        const coverage={...(claudeObs?.coverage || {}),...(ocObs?.coverage || {})};
        const times=[claudeObs?.asOf,ocObs?.asOf].filter(v=>typeof v==='number' && Number.isFinite(v));
        const reasons=[...new Set([...(Array.isArray(claudeObs?.reasons)?claudeObs.reasons:[]),
          ...(Array.isArray(ocObs?.reasons)?ocObs.reasons:[]),
          ...(hostFail && state.hostActivityFailure?.error?[state.hostActivityFailure.error]:[]),
          ...local])]
          .filter(reason=>typeof reason==='string' && reason);
        const status=claudeObs?.status==='unknown' || ocObs?.status==='unknown'?'unknown':
          claudeObs?.status==='stale' || ocObs?.status==='stale' || hostFail || local.length?'stale':
          typeof claudeObs?.status==='string' || typeof ocObs?.status==='string'?'current':null;
        if(status)combinedObs={status,asOf:times.length?Math.max(...times):
          (state.inventoryAt?state.inventoryAt/1000:null),coverage,reasons};
      }
      const error=combinedObs?combinedObs.reasons.join('; ') || state.hostActivityFailure?.error || 'Room observation degraded':null;
      const noCachedData=!state.inventoryAt && !state.inventory.length && !state.oc.rows.length;
      const bothUnknown=state.claudeObservation?.status==='unknown' && state.opencodeObservation?.status==='unknown';
      const unknownSettled=combinedObs?.status==='unknown' && !state.inventoryBusy && state.oc.status!=='loading';
      if(noCachedData && (bothUnknown || unknownSettled))
        return {schemaVersion:1,source:'unavailable',error:error || 'Room observation degraded',observation:combinedObs,items:[]};
      if(!tree)return {schemaVersion:1,source:'loading',items:[]};
      const counts=a=>({busy:Number(a.own==='busy')+a.kids.busy+a.agents,waiting:Number(a.own==='waiting')+a.kids.waiting});
      const programs=tree.programs.filter(p=>activityOf(p.key).any).sort((a,b)=>Number(a.kind==='quick')-Number(b.kind==='quick') || b.newest-a.newest).map(p=>{
        const facts=p.facts,active=p.members.filter(ownActive).sort((a,b)=>a.created-b.created),starts=p.members.map(m=>m.created).filter(v=>v>0),started=starts.length?Math.min(...starts):null;
        return {key:p.key,kind:p.kind==='quick'?'quick':'full',name:p.title,handle:'[ap:'+p.core+']',...counts(activityOf(p.key)),
          progress:state.cards.progress.get(p.core) || null,reports:state.cards.reports?.get(p.core) || null,
          ledger:{program:'[ap:'+p.core+']'},started,firstAt:facts.firstAt ?? started,lastAt:facts.activityAt,
          title:p.title,lines:['[ap:'+p.core+'] · '+(p.kind==='quick'?'quick program':'full program')+(p.managerSession?' · from Manager-Session-'+p.managerSession:'')+' · '+p.count+' session'+(p.count===1?'':'s')+(p.conductorListed?'':' · Conductor not listed'),
            ...turnTimes(facts.firstAt,facts.lastAt,facts.why).split('\n'),'Duration '+facts.durationLabel+' · started '+facts.ageLabel],
          sessions:active.map(stripSession),opens:active.length===1?'its one active session':'its Conductor'};
      });
      const rank={forklift:2,fork:1,'quick-worker':0},freestanding=[];
      for(const it of tree.forest?.top || []) {
        if(!activityOf(it.key).any)continue;
        const section=forestSection(it);if(section===MANAGER_SECTION)continue;
        const members=subtree(it),active=members.filter(ownActive),title=it.backend==='claude'?it.lin.title || it.row.title:it.row.title;
        const facts=programFacts(members.map(n=>({backend:n.backend,row:n.row})),now,state.listWindowDays);
        const kind=section===FORKLIFT_SECTION?'forklift':shortTitle(title).startsWith('🍴')?'fork':'quick-worker';
        freestanding.push({key:it.key,kind,name:nodeName(it),handle:treeHandle(it),created:it.created,...counts(activityOf(it.key)),
          ledger:{sessions:members.map(node=>node.id)},started:it.created || null,firstAt:facts.firstAt ?? (it.created || null),lastAt:facts.activityAt,
          title:nodeName(it),lines:stripRowLines(it),sessions:active.map(stripSession),opens:active.length===1?'its one active session':'it'});
      }
      // A quick worker or helper the launch tree does not hold (no lineage stamped): its flat row, as Programs lists it.
      for(const row of state.sidebarRoots || []) {
        const key='r:'+identityOf(row),a=activityOf(key);
        if(!a.any || role(row)==='subagent' || groupOf(row)!==QUICK_SECTION)continue;
        const doing=a.own==='quiet'?a.agents+' subagent'+(a.agents===1?'':'s')+' running':a.own;
        const ledgerId=isOpenCode(row)?row.id:typeof row.executionId==='string'?row.executionId:CLAUDE_UUID.test(row.uuid || '')?'cc-'+row.uuid:null;
        const started=inventoryCreated(row) || null,facts=programFacts([{backend:isOpenCode(row)?'opencode':'claude',row}],now,state.listWindowDays);
        freestanding.push({key,kind:'quick-worker',name:displayName(row),handle:typeof row.socket==='string' && row.socket.trim()?row.socket.trim():null,created:inventoryCreated(row),...counts(a),
          ledger:{sessions:typeof ledgerId==='string' && ledgerId?[ledgerId]:[]},started,firstAt:facts.firstAt ?? started,lastAt:facts.activityAt,
          title:displayName(row),lines:[roleLabel(row),sessionStatus(row,false),...claudeTurnTimes(row).split('\n')],
          sessions:[{key,text:roleLabel(row)+': '+displayName(row)+' · '+doing,waits:a.own==='waiting'?waitsOf(row).filter(w=>w.recogniser).map(waitDescription):[]}],opens:'it'});
      }
      freestanding.sort((a,b)=>rank[a.kind]-rank[b.kind] || b.created-a.created);
      const items=[...programs,...freestanding.map(({created,...item})=>item)];
      if(combinedObs && (combinedObs.status==='stale' || combinedObs.status==='unknown'))
        return {schemaVersion:1,source:'stale',error,observation:combinedObs,items};
      return {schemaVersion:1,source:'live',...(combinedObs?{observation:combinedObs}:{}),items};
    }
    // @beacon[
    //   id=opc-pane@openRunning,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=A Running entry's one active session, else its newest Conductor or freestanding lead: desktop opens through browse/openOpenCode as before; an optional openSession callback receives the phone Read descriptor instead, without opening a hidden desktop conversation. Selection and returned key/role/name are unchanged; null when gone. The phone reuses this small adapter from its lazy desktop-inventory frame, leaving the phone Programs sidebar and its own mode untouched.,
    // ]
    function openRunning(key,openSession=null) {
      const tree=state.tree;if(sidebarOnly || state.archive || !tree || typeof key!=='string')return null;
      const open=it=>{
        if(openSession)openSession(it.backend==='opencode'?{backend:'opencode',id:it.row.id,title:nodeName(it),label:ROLE_BADGE[nodeRole(it)] || 'OpenCode',program:sessionProgram(it.row),
          kind:it.row.kind || null,role:typeof it.row.role==='string'?it.row.role:null,ocRole:nodeRole(it)}:claudeOpen(it.row,nodeName(it)));
        else {showPane('conversation');if(it.backend==='opencode')void openOpenCode(it.row);else void browse(it.row);}
        return {key:it.key,role:nodeRole(it),name:nodeName(it)};};
      const p=tree.programs.find(x=>x.key===key);
      if(p) {
        const active=p.members.filter(ownActive),lead=[...p.slots.values()].sort((a,b)=>b.slot-a.slot)[0] ||
          p.members.filter(m=>m.lin.kind==='conductor').sort((a,b)=>a.created-b.created).at(-1);
        const pick=active.length===1?active[0]:lead || active[0];return pick?open(pick):null;
      }
      const it=[...tree.byId.values()].find(x=>x.key===key);
      if(it){const active=subtree(it).filter(ownActive);return open(active.length===1?active[0]:it);}
      const row=(state.sidebarRoots || []).find(r=>'r:'+identityOf(r)===key);
      if(!row)return null;
      if(openSession)openSession(claudeOpen(row,displayName(row)));else {showPane('conversation');void browse(row);}
      return {key,role:realRole(row),name:displayName(row)};
    }
    // @beacon[
    //   id=opc-pane@runningEntry,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Running-entry adapter over the loaded Programs tree and marks: canonical star/pin keys, program selection and exact lead notes (programs have no separate note store). runningAction delegates to toggleStar, toggleShowcase, openSessionNote and the existing sealControl / selectItem callbacks. runningControls lends those same seal controls, status lines and selectBox; runningSelection hosts the one paintSelectBar. No server read, poll, store or second action path.,
    // ]
    function runningEntry(key) {
      const tree=state.tree;if(state.archive || !tree || typeof key!=='string')return null;
      const p=tree.programs.find(p=>p.key===key),it=!p && key.startsWith('s:')?tree.byId.get(key.slice(2)):null;
      const row=it?.row || (!p && (state.sidebarRoots || []).find(row=>'r:'+identityOf(row)===key));
      const markKey=p?'program:'+p.core:row && showcaseKey({key,node:it,row});if(!markKey)return null;
      return {markKey,core:p?.core || null,canSelect:!!p && !!marks,selected:!!p && state.select.cores.has(p.core),
        starred:Object.hasOwn(state.stars,markKey),pinned:Object.hasOwn(state.showcase,markKey),
        canStar:state.starsAvailable===true,canPin:!!marks && !marks.showcase.gone(),
        noteKey:row && state.sessionNotesAvailable===true?markKey:null,note:row?sessionNote(markKey):'',
        title:p?.title || (it?nodeName(it):displayName(row)),revealKey:key.startsWith('r:')?null:key};
    }
    async function runningAction(key,action,editor=null,host=null) {
      const entry=runningEntry(key);if(!entry)throw Error('That entry is not listed any more');
      if(action==='note')return entry.noteKey?openSessionNote(entry.noteKey,entry.title,editor || noteEditor()):false;
      if(entry.core && (action==='select' || action.startsWith('program-'))) {
        const controls=runningControls(key,'menu',host),control=controls.find(node=>action==='select'?node.classList.contains('program-select-item'):node.dataset.sealAction===action);
        if(!control || control.disabled)return false;
        const answer=await control.onclick();
        if(action!=='select' && !answer)throw Error('Seal request was not saved');
        return true;
      }
      const star=action==='star',before=star?entry.starred:entry.pinned;
      if(star)await toggleStar(entry.markKey);else if(action==='pin')await toggleShowcase(entry.markKey);else return false;
      const after=runningEntry(key);
      if(after && (star?after.starred:after.pinned)===before)throw Error((star?marks?.stars:marks?.showcase)?.error() || 'The change was not saved');
      return true;
    }
    // DOM controls are lent, not reimplemented: their original callbacks still belong to Programs.
    function runningControls(key,place='menu',host=null) {
      const entry=runningEntry(key);if(!entry?.core)return place==='menu'?[]:null;
      if(place==='box')return selectBox(entry.core);
      const controls=sealControl(entry.core,place==='line'?'line':'menu',undefined,false,host?.dataset.sealVia || SEAL_VIA);
      return place==='line'?controls:[...controls,selectItem(entry.core,host)].filter(Boolean);
    }
    function runningSelection(host,keys=[],shown=true) {
      const select=state.select,on=select.on && select.host===host && !state.archive;
      if(on && !shown){if(state.actionMenu && select.bar?.contains(state.actionMenu.home))closeActionMenu();return {on};}
      if(on){select.hostDrawn=new Set(keys.map(key=>runningEntry(key)?.core).filter(Boolean));paintSelectBar();}
      return {on};
    }
    // @beacon[
    //   id=opc-pane@recentItems,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Recently finished programs and freestanding workers forks and forklifts from the loaded tree, merged newest known activity first. Whole-tree spans ledger identities hover lines and card progress remain; programs also carry structured Reports items from the same card requests. The strip owns its window and count; History pauses it. No new read store poll or server source.,
    // ]
    function recentItems() {
      const tree=state.tree;
      if(sidebarOnly)return {schemaVersion:1,source:'unavailable',items:[]};
      if(state.archive)return {schemaVersion:1,source:'history',items:[]};
      if(!tree)return {schemaVersion:1,source:'loading',items:[]};
      const items=recentPrograms().map(p=>{
        const facts=p.facts,starts=p.members.map(m=>m.created).filter(v=>v>0),started=starts.length?Math.min(...starts):null;
        return {key:p.key,kind:p.kind==='quick'?'quick':'full',name:p.title,handle:'[ap:'+p.core+']',endedAt:facts.activityAt,
          ledger:{program:'[ap:'+p.core+']'},started,firstAt:facts.firstAt ?? started,lastAt:facts.activityAt,
          progress:state.cards.progress.get(p.core) || null,reports:state.cards.reports?.get(p.core) || null,title:p.title,
          lines:['[ap:'+p.core+'] · '+(p.kind==='quick'?'quick program':'full program')+(p.managerSession?' · from Manager-Session-'+p.managerSession:'')+' · '+p.count+' session'+(p.count===1?'':'s')+(p.conductorListed?'':' · Conductor not listed'),
            ...turnTimes(facts.firstAt,facts.activityAt,facts.why).split('\n'),'Duration '+facts.durationLabel+' · started '+facts.ageLabel],
          opens:'its Conductor'};
      });
      const now=Date.now()/1000;
      for(const it of tree.forest?.top || []) {
        if(activityOf(it.key).any)continue;
        const section=forestSection(it);if(section===MANAGER_SECTION)continue;
        const members=subtree(it),title=it.backend==='claude'?it.lin.title || it.row.title:it.row.title;
        const facts=programFacts(members.map(n=>({backend:n.backend,row:n.row})),now,state.listWindowDays);
        if(facts.activityAt===null)continue;
        const kind=section===FORKLIFT_SECTION?'forklift':shortTitle(title).startsWith('🍴')?'fork':'quick-worker';
        items.push({key:it.key,kind,name:nodeName(it),handle:treeHandle(it),busy:0,waiting:0,
          ledger:{sessions:members.map(node=>node.id)},started:it.created || null,firstAt:facts.firstAt ?? (it.created || null),lastAt:facts.activityAt,endedAt:facts.activityAt,
          title:nodeName(it),lines:stripRowLines(it),sessions:[],opens:'it'});
      }
      // The same no-lineage quick rows runningItems lists, using only the already loaded row.
      for(const row of state.sidebarRoots || []) {
        const key='r:'+identityOf(row);
        if(activityOf(key).any || role(row)==='subagent' || groupOf(row)!==QUICK_SECTION)continue;
        const ledgerId=isOpenCode(row)?row.id:typeof row.executionId==='string'?row.executionId:CLAUDE_UUID.test(row.uuid || '')?'cc-'+row.uuid:null;
        const started=inventoryCreated(row) || null,facts=programFacts([{backend:isOpenCode(row)?'opencode':'claude',row}],now,state.listWindowDays);
        if(facts.activityAt===null)continue;
        items.push({key,kind:'quick-worker',name:displayName(row),handle:typeof row.socket==='string' && row.socket.trim()?row.socket.trim():null,busy:0,waiting:0,
          ledger:{sessions:typeof ledgerId==='string' && ledgerId?[ledgerId]:[]},started,firstAt:facts.firstAt ?? started,lastAt:facts.activityAt,endedAt:facts.activityAt,
          title:displayName(row),lines:[roleLabel(row),sessionStatus(row,false),...claudeTurnTimes(row).split('\n')],sessions:[],opens:'it'});
      }
      return {schemaVersion:1,source:'live',items:items.sort((a,b)=>b.endedAt-a.endedAt)};
    }
    // The loaded programs with nothing busy or waiting now, newest last activity first: the strip filters before its visible count; loadProgramProgress keeps its own request limit.
    function recentPrograms() {
      const tree=state.tree;if(!tree)return [];
      return tree.programs.filter(p=>typeof p.facts?.activityAt==='number' && !activityOf(p.key).any).sort((a,b)=>b.facts.activityAt-a.facts.activityAt);
    }
    function childButton(row,parent) {
      const tail=typeof row.title==='string' && row.title.includes(' ▸ ') ? row.title.slice(row.title.indexOf(' ▸ ')+3) : row.title;
      const type=row.agentType || String(tail || 'subagent').split(' · ')[0],desc=row.description || String(tail || '').split(' · ').slice(1).join(' · ');
      // What the subagent is doing leads (bright); dim below, its agent name and the model and thinking
      // level its own turns recorded (manager-quick-high → "manager-quick · Opus 5.5 · high": the name's
      // level suffix goes only when it is exactly the one level recorded). Nothing recorded: the name alone.
      const facts=factsParts(row.turnFacts),levels=facts?.levels || [];
      const base=levels.length===1 && type.endsWith('-'+levels[0])?type.slice(0,-(levels[0].length+1)):type;
      const sub=facts?[desc?base:null,facts.models,levels.join(', ')].filter(Boolean).join(' · '):desc?type:'';
      const button=element(sidebarOnly?'div':'button',undefined,sidebarOnly?'sidebar-child':undefined);button.type='button';button.append(element('span',desc || type,'child-title'));
      if(sub)button.append(element('span',sub,'child-sub'));
      const times=rowTimes(row.turnFacts?.firstAt,row.turnFacts?.lastAt,claudeTurnTimes(row));
      if(times){times.classList.add('child-times');button.append(times);}
      button.title=claudeTurnTimes(row)+'\n'+(row.title || type)+(facts?'\n'+facts.title:'')+' · native subagent · view-only; transcript growth is not task acceptance';
      button.setAttribute('aria-pressed',String(isSelected(row)));
      if(activityOf('a:'+identityOf(parent)+':'+row.agentId).own==='busy'){button.classList.add('active');button.title+=' · running now';}
      button.dataset.anchor='a:'+identityOf(parent)+':'+(row.agentId || row.sessionRef);
      const star=sessionStar(button.children[0],starKey(row),button);
      // Native subagents have no children here: only their icon opens the desktop conversation.
      if(!sidebarOnly)button.append(conversationChip(()=>{showPane('conversation');void browse(row);},isSelected(row)));
      const copy=element('span','⧉','session-copy');copy.title='Copy session ID';pressable(copy,()=>copyText(copy,row.uuid || row.agentId || row.sessionRef));
      button.append(overflowMenu([readable(row)?readChip(claudeOpen(row,desc || type)):null,star,noteButton(starKey(row),desc || type),copy],'Subagent actions','session-menu'));
      // Its note sits beside the row, never inside its button.
      const note=noteBlock(starKey(row),button.dataset.anchor,desc || type);if(!note)return button;
      const both=doc.createDocumentFragment();both.append(button,note);return both;
    }
    // Phone Programs only: the row menu's Read › (or a glance/wait link) asks the phone page around this frame to open the session read-only
    // in its Chat (m.js accepts it only from this frame and origin). The desktop sidebar never shows it.
    function readChip(session,label='Read ›',cls='session-read') {
      const chip=element('span',cls==='session-read'?'▤':label,cls);if(cls==='session-read')chip.dataset.menuLabel=label;
      chip.title='Read this conversation in Chat (read-only)';chip.setAttribute('aria-label',chip.title);
      pressable(chip,()=>{if(view?.parent && view.parent!==view)view.parent.postMessage({type:'open-session',schemaVersion:1,session:historyOpen(session) || session},origin);});
      return chip;
    }
    function claudeOpen(row,title) {
      const sub=role(row)==='subagent';
      return {backend:hostBackend(row),sessionRef:row.sessionRef,scopeRef:(row.scopes.find(s=>s.label==='main') || row.scopes[0]).scopeRef,
        executionId:typeof row.executionId==='string'?row.executionId:null,uuid:row.uuid || null,source:row.source || null,
        parentUuid:sub?row.parentUuid || null:null,agentId:sub && typeof row.agentId==='string'?row.agentId:null,title,label:ROLE_BADGE[realRole(row)] || 'Session',
        program:sessionProgram(row),role:typeof row.role==='string'?row.role:null,displayRole:realRole(row),roleSource:typeof row.roleSource==='string'?row.roleSource:null};  // recorded role and program for the phone's read eligibility and a star set in that view; the label is display only
    }
    // The 📦 History row a sidebar descriptor or a glance id names (a Claude sessionRef or uuid, an OpenCode ses_ id) while
    // History is the list's source; null otherwise.
    function historyRow(id) {
      if(!state.archive || typeof id!=='string' || !id)return null;
      return (id.startsWith('ses_')?state.oc.rows.find(r=>r.id===id):state.inventory.find(r=>r.sessionRef===id || (r.uuid===id && role(r)!=='subagent'))) || null;
    }
    // Phone Read ›: an archived row opens read-only through the History reader (m.js READERS.history), never a live one.
    function historyOpen(session) {
      const row=historyRow(session?.backend==='opencode'?session.id:session?.sessionRef),key=row?.archived?.key;
      if(!archived(row) || typeof key!=='string' || !ref(row.sessionRef) || !ref(row.scopes?.[0]?.scopeRef))return null;
      const oc=key.startsWith('opencode:');
      const program=sessionProgram(row) || (/^[A-Z0-9]{6}$/.test(session?.program || '')?session.program:null);
      // Recorded role facts for read eligibility. The label is display only; manager/managerClaim are not sent (no History Send target).
      return {backend:'history',key,sessionRef:row.sessionRef,scopeRef:row.scopes[0].scopeRef,title:session.title || displayName(row),label:session.label || 'History',program,
        archivedBackend:oc?'opencode':'claude',role:typeof row.role==='string'?row.role:null,displayRole:typeof row.displayRole==='string'?row.displayRole:null,
        roleSource:typeof row.roleSource==='string'?row.roleSource:null,ocRole:oc && typeof row.ocRole==='string'?row.ocRole:null,kind:typeof row.kind==='string'?row.kind:null};
    }
    function readable(row) { return sidebarOnly && ref(row?.sessionRef) && Array.isArray(row.scopes) && !!row.scopes[0]?.scopeRef; }
    function pressable(node,action) {
      node.setAttribute('role','button');node.setAttribute('tabindex','0');
      node.onclick=event=>{event?.stopPropagation?.();return action();};
      node.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault?.();event.stopPropagation?.();action();}};
    }
    // @beacon[
    //   id=opc-pane@overflowMenu,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One shared Programs actions menu, including its selection bar hosted in the Running strip. Moves original controls into their owning document's fitted body portal, preserving callbacks and identities. A cross-document host uses that document's outside / Escape / Tab / resize listeners and active element; closing removes those temporary listeners. Touch scrolling and the held-list rule stay unchanged.,
    // ]
    function overflowMenu(controls,label,cls='') {
      const home=element('span',undefined,'sidebar-overflow'+(cls?' '+cls:'')),button=element('span','⋯','sidebar-menu-toggle'),panel=element('div',undefined,'sidebar-menu-panel');
      button.title=label;button.setAttribute('aria-label',label);button.setAttribute('aria-haspopup','menu');button.setAttribute('aria-expanded','false');
      panel.hidden=true;panel.setAttribute('role','menu');panel.setAttribute('aria-label',label);
      for(const control of controls.filter(Boolean)){
        const labels={'session-rename':'Rename session','session-copy':'Copy session summary / ID','session-glance-chip':'Open / close glance','oc-glance-chip':'Open / close glance',
          'session-fold':'Collapse / show running descendants','session-expand':'Expand all descendants','program-collapse':'Collapse everything','program-expand':'Expand everything',
          'program-auto':'Auto-fold to running','program-heading-toggle':'One-line sticky heading','session-star':'Star / unstar program','session-showcase':'Pin / unpin in Pinned','program-card-open':'Purpose · Result · Owed'};
        control.dataset.menuLabel=control.dataset.menuLabel || Object.entries(labels).find(([cls])=>control.classList.contains(cls))?.[1] || control.getAttribute('aria-label') || control.title || control.textContent;
        control.setAttribute('role','menuitem');panel.append(control);
      }
      const show=()=>{if(state.actionMenu?.button===button){closeActionMenu();return;}closeActionMenu();
        const owner=home.ownerDocument || doc,win=owner.defaultView || view;
        state.actionMenu={home,button,panel};button.setAttribute('aria-expanded','true');panel.hidden=false;owner.body.append(panel);
        if(owner!==doc) {
          panel.classList.add('rs-bulk-menu');
          const outside=event=>{if(!panel.contains(event.target) && !home.contains(event.target))closeActionMenu();};
          const key=event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeActionMenu(true);}else if(event.key==='Tab')closeActionMenu();};
          const resize=()=>closeActionMenu();
          owner.addEventListener('pointerdown',outside,true);owner.addEventListener('keydown',key,true);win?.addEventListener('resize',resize);
          state.actionMenu.release=()=>{owner.removeEventListener('pointerdown',outside,true);owner.removeEventListener('keydown',key,true);win?.removeEventListener('resize',resize);};
        }
        const r=button.getBoundingClientRect(),width=win?.innerWidth || 400,height=win?.innerHeight || 600,p=panel.getBoundingClientRect();
        panel.style.setProperty('left',Math.max(6,Math.min(r.right-p.width,width-p.width-6))+'px');
        panel.style.setProperty('top',Math.max(6,Math.min(r.bottom+4,height-p.height-6))+'px');
      };
      pressable(button,show);
      button.addEventListener?.('keydown',event=>{if(event.key==='ArrowDown'){event.preventDefault();show();panel.children[0]?.focus?.();}});
      panel.addEventListener?.('click',()=>closeActionMenu(true),true);
      panel.addEventListener?.('keydown',event=>{if(event.key==='Enter' || event.key===' ')closeActionMenu(true);},true);
      panel.addEventListener?.('keydown',event=>{const items=[...panel.children].filter(n=>!n.disabled && !n.hidden),at=items.indexOf((panel.ownerDocument || doc).activeElement);
        if(['ArrowDown','ArrowUp','Home','End'].includes(event.key)){event.preventDefault();event.stopPropagation();
          items[event.key==='Home'?0:event.key==='End'?items.length-1:(at+(event.key==='ArrowUp'?-1:1)+items.length)%items.length]?.focus?.();}
      });
      home.append(button,panel);return home;
    }
    function closeActionMenu(focus=false) {
      const menu=state.actionMenu;if(!menu)return;state.actionMenu=null;
      menu.release?.();
      menu.panel.hidden=true;menu.home.append(menu.panel);menu.button.setAttribute('aria-expanded','false');if(focus)menu.button.focus?.();
      if(state.inventoryDirty)settleList();
    }
    // Keep only the desktop conversation opener on the action rail; Read and Star/Unstar join ⋯.
    function sessionActions(actions) {
      const rare=[...actions.children].filter(n=>n.className!=='session-conversation');
      actions.append(overflowMenu(rare,'Session actions','session-menu'));
    }
    // A deliberate open (▤, a desktop Manager row click): a conversation the ★ list showed view-only targets as usual again (browse).
    function deliberateOpen(action) { state.viewOnly=null;action(); }
    function conversationChip(action,selected,manager=false) {
      const chip=element('span','▤','session-conversation');
      chip.title='Open conversation'+(manager?' and select this Manager as the validated Send / Refine target':'');
      chip.setAttribute('aria-label',chip.title);chip.setAttribute('aria-pressed',String(selected));pressable(chip,()=>deliberateOpen(action));return chip;
    }
    // A desktop Manager's children: its row click opens the conversation, so this rail chip beside ▤ folds them. Only a Manager with children draws one.
    function managerFoldChip(open,toggle) {
      const chip=element('span',open?'▾':'▸','session-children-fold');chip.title=(open?'Hide':'Show')+' the sessions under this Manager';
      chip.setAttribute('aria-label',chip.title);chip.setAttribute('aria-expanded',String(open));pressable(chip,toggle);return chip;
    }
    // Copy the text already drawn, including late-arriving times and each telemetry line, not another read.
    function sessionSummary(id,line,meta,tele) {
      const parts=(node,omit)=>[...(node?.children || [])].filter(n=>n.className!==omit && n.className!=='session-star-mark' && n.className!=='session-kids' && !String(n.className).split(' ').includes('session-showcase')).map(n=>n.textContent).join(' ').replace(/\s+/g,' ').trim();
      return [id+' '+parts(line,'session-star'),parts(meta,'session-child-controls'),...[...(tele?.children || [])].map(n=>n.textContent)].filter(Boolean).join('\n');
    }
    function copyText(node,value) {
      const done=ok=>{node.classList.toggle('copied',ok);text(node,ok?'✓':'!');setTimeout(()=>{node.classList.toggle('copied',false);text(node,'⧉');},1200);};
      const fallback=()=>{try{const area=doc.createElement('textarea');area.value=value;doc.body.append(area);area.select();const ok=doc.execCommand('copy');area.remove();done(ok);}catch(_){done(false);}};
      try{const clip=view?.navigator?.clipboard;if(clip?.writeText)clip.writeText(value).then(()=>done(true),fallback);else fallback();}catch(_){fallback();}
    }
    // @beacon[
    //   id=opc-pane@peekChildren,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Discover a visible capable row's native children through the optional-detail queue (or refresh on deliberate expansion), so a capability alone never draws an empty expander. Explicit ⊞ follows every discovery page into one full list; ordinary discovery still reads one page. Parent-scoped summaries only, never a poll or target; errors keep known children.,
    // ]
    async function peekChildren(row,all=state.nativeAll.has(row.sessionRef)) {
      if(archived(row))return; // its archived children are already on its page, nested under it by parentUuid
      const key=row.sessionRef,prior=state.childCache.get(key);state.childCache.set(key,{...prior,rows:prior?.rows || [],loading:true});inventory();
      try {
        const rows=[],seen=new Set();let cursor=null,data;
        do {
          data=await json('/api/claude/subagents?'+new URLSearchParams({sessionRef:key,...(cursor?{cursor}:{})}));envelope(data);
          if(!Array.isArray(data.sessions) || data.sessions.some(r=>!ref(r.sessionRef)||!r.parentUuid||r.role!=='subagent'||!Array.isArray(r.scopes)) ||
            all && data.hasMore && (!ref(data.nextCursor) || seen.has(data.nextCursor)))throw new Error('invalid subagent inventory schema');
          rows.push(...data.sessions);cursor=all && data.hasMore?data.nextCursor:null;if(cursor)seen.add(cursor);
        } while(cursor);
        state.childCache.set(key,{rows,more:!!data.hasMore,all});
      } catch(e) {state.childCache.set(key,{...prior,rows:prior?.rows || [],error:e.message});}
      inventory();
    }
    // ------------------------------------------------------------- program tree (lineage)
    // @beacon[
    //   id=opc-pane@programFacts,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One fresh program aggregate from listed members only: honest Claude/OpenCode turn endpoints for duration, and one activity time for the Last parenthetical and Favorite recency (completed turn, else host last_activity_at, else an OpenCode updated/idle stamp). A missing scan or one absent endpoint does not erase the others; unknown means no evidence. The name fades by days since any member's latest known moment over the host-reported list window. No reads or carried state.,
    // ]
    function programFacts(members,now,listWindowDays) {
      const stamp=v=>typeof v==='number' && Number.isFinite(v) && v>0 && Number.isFinite(new Date(v*1000).getTime())?v:null;
      let first=Infinity,last=-Infinity,active=-Infinity,activity=-Infinity,activityExact=true,hostFallbacks=0,estimateFallbacks=0,missingStarts=0,missingEnds=0,scanning=0,claude=0,createdStarts=0,opencode=0;
      for(const {backend,row} of members) {
        let start,end,seen=null;
        if(backend==='claude') {
          claude++;start=stamp(row.turnFacts?.firstAt);
          if(start===null){start=stamp(row.createdAt);if(start!==null)createdStarts++;}
          end=row.turnFacts?.status==='complete'?stamp(row.turnFacts.lastAt):null;
          if(end===null && row.turnFacts?.status==='scanning')scanning++;
          seen=stamp(row.liveState?.last_activity_at);
        } else {
          opencode++;start=stamp(row.createdAt);
          const ends=[stamp(row.updatedAt),stamp(row.idleAt)].filter(v=>v!==null);
          end=ends.length?Math.max(...ends):null;
        }
        // Last and Favorite recency: latest real activity, never a start, a seal or now. A missing
        // turn scan does not erase host last_activity_at, and one member without an endpoint does
        // not erase the others. An inverted stamp is not an end. OpenCode updated/idle stay estimates.
        const usable=v=>v!==null && !(start!==null && v<start);
        const ocTurn=backend==='opencode' && row.turnFacts?.status==='complete'?stamp(row.turnFacts.lastAt):null;
        let memberAt=null,memberExact=false,memberSource=null;
        if(backend==='claude') {
          if(usable(end) && (seen===null || end>=seen)){memberAt=end;memberExact=true;memberSource='turn';}
          else if(seen!==null){memberAt=seen;memberExact=false;memberSource='host';}
          else if(usable(end)){memberAt=end;memberExact=true;memberSource='turn';}
        } else {
          const turn=usable(ocTurn)?ocTurn:null,estimate=usable(end)?end:null;
          if(turn!==null && (estimate===null || turn>=estimate)){memberAt=turn;memberExact=true;memberSource='turn';}
          else if(estimate!==null){memberAt=estimate;memberExact=false;memberSource='estimate';}
          else if(turn!==null){memberAt=turn;memberExact=true;memberSource='turn';}
        }
        if(memberAt!==null) {
          if(memberAt>activity){activity=memberAt;activityExact=memberExact;}
          else if(memberAt===activity && !memberExact)activityExact=false;
          if(memberSource==='host')hostFallbacks++;
          if(memberSource==='estimate')estimateFallbacks++;
        }
        // The name's clock: this member's latest known moment (its host activity, its latest turn, else its start).
        const moments=[seen,end,start].filter(v=>v!==null);if(moments.length)active=Math.max(active,...moments);
        // Missing starts/ends cannot be silently omitted from a min/max across the whole program.
        if(start===null)missingStarts++;else first=Math.min(first,start);
        if(end!==null && start!==null && end<start)end=null;
        if(end===null)missingEnds++;else last=Math.max(last,end);
      }
      const firstAt=missingStarts?null:first,lastAt=missingEnds?null:last,activityAt=activity===-Infinity?null:activity;
      if(activityAt===null)activityExact=false;
      const duration=firstAt!==null && lastAt!==null?lastAt-firstAt:null;
      // The existing 18px track: at least 2px when known, square-root growth through four days.
      const durationFraction=duration===null?0:Math.max(1/9,Math.sqrt(Math.min(duration,4*86400)/(4*86400)));
      const short=n=>n.toFixed(1).replace(/\.0$/,'');
      const durationLabel=duration===null?'—':duration<60?'<1m':duration<3600?Math.floor(duration/60)+'m':duration<86400?short(duration/3600)+'h':short(duration/86400)+'d';
      // Eastern calendar days, not 24-hour spans: yesterday stays yesterday over a DST change.
      const day=seconds=>{const parts={};for(const p of new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'numeric',day:'numeric'}).formatToParts(new Date(seconds*1000)))parts[p.type]=p.value;return Date.UTC(Number(parts.year),Number(parts.month)-1,Number(parts.day))/86400000;};
      const ageDays=firstAt===null || firstAt>now?null:day(now)-day(firstAt);
      // The name fades by days since the last activity, not by age: a month-old program still at work stays bright.
      // A moment past now counts as now; the name keeps its own colour only when no member has any time at all.
      const activeAt=Number.isFinite(active)?Math.min(active,now):null,activeDays=activeAt===null?null:day(now)-day(activeAt);
      const nameFade=activeDays===null || typeof listWindowDays!=='number' || !Number.isFinite(listWindowDays) || listWindowDays<=0?null:Math.min(1,activeDays/listWindowDays);
      const ageLabel=ageDays===null?'—':ageDays===0?'today':ageDays<7?ageDays+'d':Math.floor(ageDays/7)+'w';
      const ageBucket=ageDays===null?'unknown':ageDays===0?'today':ageDays===1?'yesterday':ageDays<7?'recent':'old';
      const why='unknown'+(scanning?' ('+scanning+' transcript'+(scanning===1?'':'s')+' still being read)':'');
      const basis=[claude?'Claude Code: own first/latest turn ledger'+(createdStarts?'; creation stamp used for '+createdStarts+' missing first turn'+(createdStarts===1?'':'s')+' (estimate)':'')+'; an unread or missing end stays unknown.':null,
        opencode?'OpenCode: session creation to max(updated, idle) stamps — estimates of turns, not exact message times.':null,
        missingStarts?missingStarts+' member start(s) unknown.':null,missingEnds?missingEnds+' member end(s) '+why+'.':null,
        'Listed sessions only; duration ends at latest turn, never the seal or the current time.',
        activityAt===null?'Last activity unknown: no completed turn, host last_activity_at or session stamp.':
          (activityExact && !hostFallbacks && !estimateFallbacks?'Last activity is a completed turn ledger.':
            'Last activity'+(activityExact?' includes a completed turn;':' is not only a completed turn ledger:')+
            (hostFallbacks?' '+hostFallbacks+' host last_activity_at'+(hostFallbacks===1?' stamp':' stamps')+' where a turn ledger was missing or older.':'')+
            (estimateFallbacks?' '+estimateFallbacks+' OpenCode updated/idle stamp'+(estimateFallbacks===1?'':'s')+' (estimates).':'')+
            ' Never a seal time or the current time.')].filter(Boolean).join('\n');
      return {firstAt,lastAt,duration,durationFraction,durationLabel,ageDays,ageLabel,ageBucket,activeAt,activeDays,nameFade,activityAt,activityExact,why,basis};
    }

    // @beacon[
    //   id=opc-pane@lineageTree,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Both backends' launch-edge trees: program Conductors → seats → helpers plus freestanding roots, nested by three facts the server's adapters take from Meta (spec VXED27 §5 M13; without Meta, the stamp by Meta's rules): program, conductorN (a Conductor's slot) and parent (who started it: lead, native parent, else its Conductor); with no listed parent and no number a row sits at its program's level, said, never placed by a guess. A Conductor fork (lin.conductorFork) sits beneath its base by its parent or number, never in a slot and never naming the program. A host row carrying a direct typed Room marker (lineage.isConductor or tenure.role='conductor') with no nested kind is read as a Conductor through a non-mutating per-item copy, its number from lineage.conductorN then tenure.number; a Conductor fork is never promoted. Program names use the newest Conductor's stored label directly, with the existing orphan label/core fallback and no title enrichment; actual OpenCode Managers keep their own home. Each node is marked launched when a listed Conductor's launchedBy names it (forestSection, shortTitle). Unlisted parents never hide a row; facts/activity keep their source basis. p.count counts listed sessions; p.trimmed is History's trimmed count for the core (loadTrimmed), 0 in 📦 History.,
    // ]
    function lineageTree(claudeRows,ocRows=[],listWindowDays=null) {
      const programs=new Map(),byId=new Map(),items=[],coreOf=value=>/^[A-Z0-9]{6}$/.test(value || '')?value:null,slotNumber=v=>Number.isSafeInteger(v) && v>=1 && v<=999?v:null;
      const program=core=>{if(!programs.has(core))programs.set(core,{core,key:'p:'+core,slots:new Map(),top:[],members:[]});return programs.get(core);};
      // The freestanding forest's pseudo-home: no program row of its own; its roots sit in their section.
      const forest={key:'forest',forest:true,groupKey:QUICK_SECTION.key,slots:new Map(),top:[],members:[]};
      // Claude: a program's lineage, or a freestanding one (labels quick, no program). OpenCode: the server
      // lists program sessions, freestanding quick ones and actual Manager roots; their no-program trees are freestanding.
      for(const row of claudeRows)if(row?.source==='host' && role(row)!=='subagent' && typeof row.executionId==='string' &&
          (coreOf(row.lineage?.program) || (row.lineage && !row.lineage.program && row.lineage.quick===true))) {
        let lin=row.lineage;
        // A typed Room marker in its direct form is the same identity as the nested one: promote a copy, never the row's lineage, never a self-fork.
        if(lin && lin.kind!=='conductor' && lin.conductorFork!==true && (lin.isConductor===true || row.tenure?.role==='conductor')) {
          const n=[lin.conductorN,row.tenure?.number].map(slotNumber).find(v=>v!==null);
          lin={...lin,kind:'conductor'};if(n!==undefined)lin.conductorN=n;else delete lin.conductorN;
        }
        items.push({backend:'claude',row,lin,id:row.executionId});
      }
      for(const row of ocRows)if(typeof row?.id==='string' && (coreOf(row.program) || !row.program))items.push({backend:'opencode',row,lin:row,id:row.id});
      for(const it of items){if(byId.has(it.id))continue;byId.set(it.id,it);
        Object.assign(it,{key:'s:'+it.id,children:[],parent:null,note:null,created:typeof it.row.createdAt==='number'&&Number.isFinite(it.row.createdAt)?it.row.createdAt:0});
        it.home=coreOf(it.lin.program)?program(it.lin.program):forest;it.home.members.push(it);}
      const nodes=[...byId.values()],number=v=>Number.isSafeInteger(v) && v>0?v:null,byCreated=(a,b)=>a.created-b.created;
      // Launched = a listed Conductor names the session its launched_by ([ap:NO3P6I] §2.2): a fork that did is a forklift.
      const launchers=new Set(nodes.filter(x=>x.lin.kind==='conductor' && typeof x.lin.launchedBy==='string').map(x=>x.lin.launchedBy));
      for(const it of nodes)it.launched=launchers.has(it.id);
      const label=n=>'Conductor -'+String(n).padStart(3,'0'),short=id=>String(id).startsWith('cc-')?String(id).slice(0,11):String(id).slice(0,16)+'…';
      for(const it of nodes.filter(x=>x.lin.kind==='conductor').sort((a,b)=>(number(a.lin.conductorN)||1e9)-(number(b.lin.conductorN)||1e9) || byCreated(a,b))) {
        const n=number(it.lin.conductorN);
        if(n && !it.home.slots.has(n)){it.home.slots.set(n,it);it.slot=n;}else if(!n)it.note='Conductor number not recorded';
      }
      for(const it of nodes) {
        if(it.lin.kind==='conductor')continue;
        const lin=it.lin,p=it.home,pid=lin.parent;
        // The direct-id edge: who started it (Meta's answer, else its stamp by Meta's rule): its lead, its native
        // parent, else the Conductor its start named.
        if(pid){const up=byId.get(pid);if(up && up!==it && up.home===p){it.parent=up;continue;}}
        const unlisted=pid?'started by '+short(pid)+', not listed':null;
        if(p.forest){it.note=unlisted;continue;} // outside a program there are no Conductor edges
        // Else its Conductor's slot by number; none known: at its program's level, said, never placed by a guess.
        const n=number(lin.conductorN),slot=n?p.slots.get(n):null;
        if(slot){it.parent=slot;it.note=unlisted;continue;}
        it.note=n?'started by '+label(n)+(pid?' ('+short(pid)+')':'')+', not listed':unlisted || 'Conductor number not recorded';
      }
      // A chain must end at its program: a loop (never stamped by the scripts) is cut, not followed.
      for(const it of nodes){let at=it.parent,steps=0;while(at && at!==it && steps<12){at=at.parent;steps++;}if(at){it.parent=null;it.note='lineage loop: shown at program level';}}
      for(const it of nodes)(it.parent?it.parent.children:it.home.top).push(it);
      for(const it of nodes)it.children.sort(byCreated);
      const titleOf=it=>it.backend==='claude'?(it.lin.title || it.row.title):it.row.title,now=Date.now()/1000;
      for(const p of programs.values()) {
        p.top.sort((a,b)=>(a.slot?0:1)-(b.slot?0:1) || (a.slot||0)-(b.slot||0) || byCreated(a,b));
        const newest=[...p.slots.values()].sort((a,b)=>b.slot-a.slot)[0] || p.members.filter(m=>m.lin.kind==='conductor').sort(byCreated).at(-1);
        const first=[...p.members].sort(byCreated).find(m=>m.lin.kind!=='conductor' && m.lin.conductorFork!==true);
        p.conductorListed=!!newest;
        p.title=shortTitle(newest?titleOf(newest):first?titleOf(first):'').replace(/^⚡\s*/,'') || '[ap:'+p.core+']';
        const flag=p.members.map(m=>m.lin.quickProgram).find(v=>typeof v==='boolean');
        p.kind=flag!==undefined?(flag?'quick':'full'):newest?(/^⚡/.test(shortTitle(titleOf(newest)))?'quick':'full'):p.members.some(m=>m.lin.quick===true)?'quick':'full';
        p.managerSession=newest?.lin.managerSession || p.members.map(m=>m.lin.managerSession).find(v=>typeof v==='string') || null;
        p.newest=Math.max(0,...p.members.map(m=>m.created));p.count=p.members.length;
        p.trimmed=state.archive?0:state.trimmed?.byCore.get(p.core) || 0; // History's count (loadTrimmed); never in 📦 History
        p.facts=programFacts(p.members,now,listWindowDays);
      }
      // Ancestors are the expanders above a node: its program row, then its tree parents (a forest node: parents only).
      const ancestors=new Map();
      for(const it of nodes){const keys=[];for(let at=it.parent;at;at=at.parent)keys.unshift(at.key);if(!it.home.forest)keys.unshift(it.home.key);ancestors.set(it.key,keys);}
      return {programs:[...programs.values()],forest,byId,ancestors};
    }
    // A tree node and every node under it.
    function subtree(it) { const out=[it];for(const child of it.children)out.push(...subtree(child));return out; }
    // Program liveness stays distinct from activity: Claude not ended, OpenCode busy in this render's map.
    function memberLive(it) { return it.backend==='opencode' ? activityOf(it.key).own==='busy' : !ended(it.row) && !hostActivityFailure(it.row); }
    function nodeRole(it) {
      if((it.lin || it.row)?.conductorFork===true)return 'conductor-fork'; // a Conductor's fork of itself: never a Manager, a Conductor or a worker
      if(it.backend==='claude')return realRole(it.row);
      const r=it.row;
      return r.kind==='manager'?'manager':r.kind==='conductor'?'conductor':r.kind==='helper'?'helper':r.kind==='subagent'?(it.parent?.lin.kind==='conductor'?'worker':'subagent'):
        r.quick===true?'quick-worker':r.seatRole==='lead'?'lead-seat':'worker';
    }
    function nodeName(it) {
      if(it.lin.kind==='conductor' && !(it.backend==='claude' && it.row.nameSource==='chosen'))
        return conductorName(it.lin.conductorN,it.backend==='claude'?(it.lin.title || it.row.title):it.row.title,it.home.title,it.lin.entryAction);
      return it.backend==='claude'?displayName(it.row,it.launched):shortTitle(it.row.title,it.launched) || it.row.title || it.row.id;
    }
    // One line under a filtered (flattened) row: where it sits in its program, or in the freestanding forest.
    function breadcrumb(it) {
      const chain=[];for(let at=it.parent;at;at=at.parent)chain.unshift(at);
      const home=it.home.forest?({managers:'Manager Sessions','folder:forklifts':'Forklifts'}[forestSection(it).key] || 'Quick workers'):'';
      return [it.home.forest?home:'[ap:'+it.home.core+']',...chain.map(a=>a.lin.kind==='conductor'?'-'+String(a.lin.conductorN || '?').padStart(3,'0'):
        (ROLE_BADGE[nodeRole(a)] || 'Session')+' '+nodeName(a).slice(0,40))].join(' ▸ ')+' ▸';
    }
    // A tree row's own handle: a seat's or helper's socket, a Conductor's program core with its number ([ap:CORE]-NNN:
    // a Conductor has no socket; it works on its program's root).
    function treeHandle(it) {
      if(it.lin.kind==='conductor'){if(it.home.forest)return null;const n=Number.isSafeInteger(it.lin.conductorN) && it.lin.conductorN>0?'-'+String(it.lin.conductorN).padStart(3,'0'):'';return '[ap:'+it.home.core+']'+n;}
      return typeof it.row.socket==='string' && it.row.socket.trim()?it.row.socket.trim():null;
    }
    // Line 1's name with that handle at its left, where the name does not already carry it: Dan's flow starts from a tap on it.
    function handleName(name,handle) {
      if(!handle || String(name).includes(handle))return name;
      const number=/^\[ap:[A-Z0-9]+\](-\d{3})$/.exec(handle)?.[1];
      if(number && String(name).startsWith(number))return handle+String(name).slice(number.length);
      return handle+' · '+name;
    }
    // ---- where a socket sits (View's root widget asks; the tree is the sidebar's own, nothing is read for it)
    // One identity for a handle: an Anchor Point by its core, a UUID by its first 8 hex (a socket is stored either way).
    function handleKey(handle) {
      const text=String(handle || '').trim(),ap=/^\[ap:([A-Za-z0-9]{3,16})\]$/.exec(text);if(ap)return 'ap:'+ap[1].toUpperCase();
      const hex=/^([0-9a-f]{8})(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$/i.exec(text);return hex?'hex:'+hex[1].toLowerCase():null;
    }
    function positionLine(it) {
      const handle=treeHandle(it),own=activityOf(it.key).own;let name=nodeName(it);
      const number=handle && /-(\d{3})$/.exec(handle)?.[0];
      if(number && name.startsWith(number))name=name.slice(number.length);else if(handle && name.startsWith(handle))name=name.slice(handle.length);
      name=name.replace(/^\s*·\s*/,'').trim();
      const models=it.backend==='claude'?factsParts(it.row.turnFacts)?.models:shortModel(it.row.model);
      return {id:it.id,key:it.key,role:ROLE_BADGE[nodeRole(it)] || 'Session',handle,name:name.slice(0,300),
        status:[backendName(rowBackend(it)),own==='busy'?'running now':own==='waiting'?'waiting':null,models].filter(Boolean).join(' · ')};
    }
    function positionProgram(home,it=null) {
      if(home.forest)return {key:null,forest:true,title:it?forestSection(it).label:'Quick workers and helpers'};
      return {key:home.key,core:home.core,title:home.title,kind:home.kind,managerSession:home.managerSession,count:home.count,
        conductors:home.members.filter(m=>m.lin.kind==='conductor').length};
    }
    // @beacon[
    //   id=opc-pane@programPosition,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Where a handle sits in the sidebar's own tree for View: socket matches and program Conductors retain their branch and role facts, including a freestanding Manager tree's actual home section rather than a quick-worker label. Active first, then newest Conductor; at most 12 cards (8 for a program root), null without a match; no reads.,
    // ]
    function programPosition(handle,active=null) {
      const key=handleKey(handle),tree=state.tree;if(!key || !tree)return null;
      const nodes=[...tree.byId.values()],sessions=nodes.filter(it=>it.lin.kind!=='conductor' && handleKey(it.row.socket)===key);
      const program=key.startsWith('ap:')?tree.programs.find(p=>'ap:'+p.core===key) || null:null;
      const members=[...new Set([...sessions,...(program?program.members.filter(it=>it.lin.kind==='conductor'):[])])];
      if(!members.length)return null;
      const conductorOf=it=>{for(let at=it;at;at=at.parent)if(at.lin.kind==='conductor')return Number.isSafeInteger(at.lin.conductorN)?at.lin.conductorN:0;return 0;};
      members.sort((a,b)=>Number(b.id===active)-Number(a.id===active) || conductorOf(b)-conductorOf(a) || b.created-a.created);
      const chain=it=>{const lines=[];for(let at=it;at;at=at.parent)lines.unshift(positionLine(at));return lines;};
      return {handle:String(handle),kind:sessions.length?'socket':'program',program:program?positionProgram(program):null,total:members.length,
        cards:members.slice(0,sessions.length?12:8).map(it=>({id:it.id,active:it.id===active,program:positionProgram(it.home,it),
          manager:it.lin.managerSession || it.row.managerSession || null,chain:chain(it)}))};
    }
    // The same, once the list can answer: at once when it already holds the tapped session (or any match with none
    // tapped), else after the first complete walk of both backends (at most waitMs), then whatever it holds.
    async function positionWhenReady(handle,active=null,waitMs=25000) {
      const started=Date.now();
      for(;;) {
        const found=programPosition(handle,active),ready=!!state.tree && !!state.inventoryAt && state.oc.status!=='loading';
        if(ready || (found && (!active || found.cards.some(c=>c.id===active))) || Date.now()-started>waitMs)return found;
        await new Promise(resolve=>setTimeout(resolve,250));
      }
    }
    // ---- "show it in Programs / the sidebar": open only its ancestors, scroll it into view, flash it (never its glance)
    const REVEAL_MS=20000,FLASH_MS=2400;
    const revealing=key=>!!state.reveal?.keys?.has(key) && Date.now()-state.reveal.at<REVEAL_MS;
    const flashing=key=>state.reveal?.key===key && Date.now()-state.reveal.at<FLASH_MS;
    function revealOpen() {
      const r=state.reveal,tree=state.tree;if(!r || !tree)return false;
      const it=r.key.startsWith('s:')?tree.byId.get(r.key.slice(2)):null,p=!it && r.key.startsWith('p:')?tree.programs.find(x=>x.key===r.key):null;
      if(!it && !p)return false;
      const home=it?it.home:p,ancestors=it?tree.ancestors.get(it.key) || []:[];
      r.keys=new Set([r.key,...ancestors]);
      // A freestanding forest is a grouping, not a program entry; only a program home has a Favorite programs placement.
      for(const g of [home.forest?forestSection(it).key:'programs:'+home.kind,'programs:running','programs:showcase',...(!home.forest && placeOf(home)==='favorite'?['programs:favorite']:[])])state.sections.collapsed.delete(g);
      storeSections();
      // A forest tree's own key is its top session's; a program's is the program row.
      const top=it?(home.forest?[...ancestors,it.key][0]:home.key):p.key;
      if(ancestors.length)setLineageOpen(ancestors,true);
      for(const overlay of state.activeOnly.values()){overlay.shown.add(top);for(const k of ancestors)overlay.open.set(k,true);}
      r.opened=true;return true;
    }
    function revealScroll() {
      const r=state.reveal,scroller=$('sessions-scroll'),list=$('sessions-list');if(!r || r.done || !scroller?.clientHeight || !list)return false;
      const nodes=[...list.querySelectorAll('[data-anchor]')].filter(n=>n.dataset.anchor===r.key);
      const node=nodes.find(n=>n.closest('.session-group')?.dataset.group==='programs:running') || nodes[0];if(!node)return false;
      const box=(node.closest('.session-item') || node).getBoundingClientRect(),top=scroller.getBoundingClientRect().top;
      scroller.scrollTop=Math.max(0,Math.round(scroller.scrollTop+box.top-top-(scroller.clientHeight-box.height)/2));
      r.done=true;rememberList();return true;
    }
    // @beacon[
    //   id=opc-pane@revealInList,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Shows one session or program for View: every-session filter, its own home (a freestanding forest is not a favorite-program entry) and actual Running now or Favorite programs section unfolded, ancestors opened and active-only/page limits bypassed, then scrolled and flashed without a glance or conversation change. Later inventory arrivals can complete the reveal within 20 s.,
    // ]
    function revealInList(key) {
      if(typeof key!=='string' || !/^[sp]:/.test(key))return false;
      state.reveal={key,at:Date.now(),keys:new Set([key]),opened:false,done:false};
      if(($('sessions-role').value || 'all')!=='all')$('sessions-role').value='all';
      revealOpen();inventory(true);  // its redraw scrolls to the row once it is drawn (revealScroll)
      return state.reveal.done || revealScroll();
    }
    // A handle tapped on this page (handle-links.js): where it came from, for View. A session row's own handle (its socket,
    // a Conductor's [ap:CORE]-NNN, a program row's [ap:CORE]) is a Programs root with that session active and its
    // position already worked out; a handle in the desktop conversation roots View at the turn it was tapped in; any
    // other handle here is a root from elsewhere.
    function originOf(handle,node) {
      const where=sidebarOnly?'Programs':node?.closest?.('#history, #oc-header')?'the conversation':'the sidebar';
      const anchor=node?.closest?.('[data-anchor]')?.dataset.anchor || '',key=handleKey(handle),tree=state.tree;
      const id=/^s:(.+?)(?::glance|:tele)?$/.exec(anchor)?.[1],it=id?tree?.byId.get(id):null;
      if(it && key && handleKey(String(treeHandle(it) || '').replace(/-\d{3}$/,''))===key)return {from:'programs',active:it.id,where,position:programPosition(handle,it.id)};
      const core=/^p:([A-Z0-9]{6})$/.exec(anchor)?.[1];
      if(core && key==='ap:'+core)return {from:'programs',active:null,where,position:programPosition(handle,null)};
      const turn=sidebarOnly?null:turnAt(node);
      return turn?{from:'outside',where,turn}:{from:'outside',where};
    }
    // The conversation turn a handle was tapped in (the desktop's turnAt; the phone's is m.js's): this session, the row's
    // position (seq) and UUID, user / assistant / thinking / tool and, on a tool bar, its call. View keeps it on its root.
    function turnAt(node) {
      const article=node?.closest?.('#history-events article.history-event'),s=state.session;if(!article || !s)return null;
      const row=rowView(rowIdsByNode.get(article));if(!row || !Number.isSafeInteger(row.seq))return null;
      const call=row.calls.find(c=>c.node?.contains?.(node) || c.child?.contains?.(node)),thinking=row.thinking.some(b=>b.node?.contains?.(node));
      const oc=isOpenCode(s),kind=row.facts?.kind || 'assistant';
      const descriptor={backend:oc?'opencode':'claude',identity:identityOf(s),id:oc?s.id:null,sessionRef:s.sessionRef || null,scopeLabel:state.scope?.label || null,fileEpoch:state.epoch,
        source:s.source || null,uuid:s.uuid || null,executionId:s.executionId || null,parentUuid:s.parentUuid || null,agentId:s.agentId || null};
      return {session:{kind:!oc && realRole(s)==='manager'?'manager':'viewer',executionId:s.executionId || null,title:displayName(s),label:roleLabel(s),descriptor},
        seq:row.seq,uuid:rowUuid(row),role:kind,kind:call?'tool':thinking?'thinking':kind,call:call?.id || null,tool:call?.name || null,part:null,
        time:Number.isFinite(row.time)?row.time:null};
    }
    function rowUuid(row) { const uuid=model.lookupRow(row?.key)?.event.uuid;return typeof uuid==='string' && uuid?uuid:null; }
    // The one binding identity a conversation on screen declares: its viewer projection, C1 session key and scope label,
    // for the owner's viewId and the server's binding grammar (P4/P6/P8 build their targets from it).
    // @beacon[
    //   id=opc-pane@bindingIdentity,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=One binding identity for a conversation (viewBinding, descriptorOf, browse): the projection by archived, OpenCode, host or native; the C1 conversationKey; and the scope label of the given scope, else the session's main scope, else its first, else main. Never an adapter identity, a title or a label.,
    // ]
    function bindingIdentity(session, scope = null, leaf = null) {
      const scopes=session?.scopes, chosen=scope || scopes?.find(s=>s.label==='main') || scopes?.[0];
      return {projection:archived(session)?'history':isOpenCode(session)?'opencode':session?.source==='host'?'host':'native',
        sessionKey:conversationKey(session),scope:chosen?.label || 'main',leaf};
    }
    function descriptorOf(s) { return {backend:isOpenCode(s)?'opencode':hostBackend(s),history:archived(s),...(s?(s.descriptor || describe(s,bindingIdentity(s))):{})}; }
    // @beacon[
    //   id=opc-pane@callTurn,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The conversation turn of one tool call, by its callRef (the inspector's held call): its bar on screen now gives the turn (turnAt, and it is remembered, bounded CALL_TURNS), else the turn remembered when that call was on screen (Inspect remembers it at the click), else null. The editor's inspector uses it so a handle there roots View at the held call's turn, as one in the conversation does.,
    // ]
    function callTurn(callRef) {
      if(!ref(callRef))return null;
      const call=[...state.rows.values()].flatMap(r=>r.calls).find(c=>c.callRef===callRef),turn=call?turnAt(call.node):null;
      if(!turn)return state.callTurns.get(callRef) || null;
      state.callTurns.delete(callRef);state.callTurns.set(callRef,turn);
      while(state.callTurns.size>CALL_TURNS)state.callTurns.delete(state.callTurns.keys().next().value);
      return state.callTurns.get(callRef);
    }
    // The current server-stamped star {key, ref} of the call with this callRef (the inspector's held call), from the row's projected facts, also while its paint is held, or null:
    // the editor's tool column paints its head-row ☆ from it through this page's own item-stars client.
    function callStar(callRef) {
      if(!ref(callRef))return null;
      for(const row of state.rows.values()){const c=row.facts?.callItems?.find(c=>c.callRef===callRef);if(c)return c.star || null;}
      return null;
    }
    // ☆ display hints a star made on this page carries (item-stars.js setContext; this page's one provider): the conversation's
    // name and role (Manager for a Manager), its program core (sessionProgram, as the ★ list's This program compares it) and
    // Manager-Session (a Manager's own number from its name, else the Manager-Session the row was launched for), for the
    // ★ list's labels and its This program view. Never part of a key.
    // @beacon[
    //   id=opc-pane@managerConversation,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=D1's one condition on the desktop: is this conversation a Manager's? roleFactsOf's single recorded-role rule decides, on a delivered descriptor's roleFacts or on the session's own recorded role, so a live OpenCode conversation, a 📦 History copy and a Claude row all answer from recorded facts, never a title, label, claim, display hint, Send capability or CSS class, and a recorded child is never the main Manager. The ★ list's role hint and the rounds' read/unread (roundReads) both ask it; a conversation whose kind cannot be told is not a Manager (no dots, nothing unread).,
    // ]
    function recordedOpenCodeManager(s) { return managerConversation(s); }
    function managerConversation(s) { return !!s && roleFactsOf(s.descriptor ? {roleFacts:s.descriptor.roleFacts} : s).isManager; }
    function starContext() {
      const s=state.session;if(!s)return null;
      const manager=managerConversation(s);
      const managerSession=[manager?globalThis.opcManagerOrder?.index?.(...managerNames(s)):null,s.managerSession,s.lineage?.managerSession].find(v=>typeof v==='string' && v) || null;
      return {title:displayName(s),role:manager?'Manager':roleLabel(s) || null,program:sessionProgram(s),managerSession};
    }
    // @beacon[
    //   id=opc-pane@sidebarOpenInView,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=This page's Open in View (handle-links.js calls it with the element pressed): works out where the tap came from (originOf: a session row's socket or a Conductor's or program row's core → a Programs root, that session active, its position attached; a handle in the conversation → the turn it was tapped in; anything else → from elsewhere). The desktop opens it in this page's own View pane (openView); the phone's sidebar page hands it to /m around its frame; a sidebar page on its own, with no View around it, falls back to one reused View tab.,
    // ]
    function openInView(handle,context=null) {
      const origin=originOf(handle,context?.node || null);
      if(openView(handle,origin))return;
      try{const up=view?.parent && view.parent!==view?view.parent.opcOpenInView:null;if(typeof up==='function')return void up(handle,origin);}catch(_){/* not our origin */}
      view?.open?.('/glimpse.html?handle='+encodeURIComponent(handle),'opc-view');
    }
    // ---- the desktop View pane (not on the phone's sidebar page): a column of its own right of the conversation, shown
    // while this page's root carries view-on. The editor around this frame owns that mark, as it does the other panes'
    // (its header pane toggles, app.js paneToggles, remembered there); a page on its own marks itself with its 📄 View.
    // Hidden, View is only hidden, never reloaded; it never covers the conversation.
    function viewApi() { try{return $('desktop-view-frame')?.contentWindow?.opcGlimpseView || null;}catch(_){return null;} }
    function viewShown() { return !!doc.documentElement?.classList?.contains('view-on'); }
    // A pane the editor's toggles hid ('view', 'stars', 'conversation') shown again through the editor, so its toggle and
    // saved layout follow; a page on its own has only View and ★ Starred to show, by their own marks.
    function revealPane(pane) {
      let up=null;try{up=view?.parent && view.parent!==view?view.parent.opcRevealPane:null;}catch(_){up=null;}
      if(typeof up==='function')return void up(pane);
      if(pane==='view'){doc.documentElement?.classList?.add('view-on');viewChanged();}
      if(pane==='stars'){doc.documentElement?.classList?.add('stars-on');starsChanged();}
    }
    // Called whenever view-on may have changed (the editor calls it after every pane toggle): View coming on screen loads
    // on first use, or a View already loaded picks up a history another desktop View changed (resume).
    // @beacon[
    //   id=opc-view@desktop-view-visibility,
    //   slice_labels=opc-pane,opc-view,
    //   kind=ast,
    //   comment=Notifies the one shared View controller of current pane visibility on each toggle and late frame load; lazy loading and history resume retain their owners and no captured shown state render token or observer lives in this adapter.,
    // ]
    function viewChanged(resume=true) {
      const on=viewShown(),was=!!state.viewOn,frame=$('desktop-view-frame');state.viewOn=on;
      $('pane-view')?.setAttribute('aria-pressed',String(on));
      const notify=()=>viewApi()?.shown?.(viewShown());
      if(frame && !frame._opcRefreshVisibility){
        frame._opcRefreshVisibility=true;frame.addEventListener?.('load',notify);
      }
      notify();
      if(!on || was || sidebarOnly || !frame?.setAttribute)return;
      if(!frame.getAttribute('src'))frame.src=(view?.opcSource?.frameUrl || globalThis.opcSource?.frameUrl)?.('/glimpse.html') ?? '/glimpse.html';
      else if(resume)void viewApi()?.resume?.();
    }
    // @beacon[
    //   id=opc-pane@desktopShowPane,
    //   slice_labels=opc-pane,opc-view,
    //   kind=ast,
    //   comment=Shows the desktop View through its existing visibility owner and shared shown notification; first show loads glimpse.html and later show can resume changed history. openView suppresses duplicate resume; conversation and phone sidebar stay unchanged with no host-owned status observer.,
    // ]
    function showPane(pane,resume=true) {
      if(sidebarOnly || !$('desktop-view') || !$('desktop-view-frame')?.setAttribute)return false;
      if(pane!=='view')return true;
      if(!resume)state.viewOn=true; // openView renders its own root: no resume on top of it
      if(viewShown())viewChanged(resume);else revealPane('view');
      return true;
    }
    // A handle for View (this page's own taps, or the editor around this frame): a fresh root in the View pane, which is
    // shown. A frame not loaded yet starts at /glimpse.html?handle=…&from=…&active=…&where=…&turn=…, a loaded one gets
    // opcGlimpseView.openHandle, one still loading gets it on load.
    // @beacon[
    //   id=opc-pane@desktopOpenView,
    //   slice_labels=opc-pane,opc-view,
    //   kind=ast,
    //   comment=Desktop conversation and sidebar handle ingress: lazily load the shared View URL with its origin or pass it to the mounted controller then reveal that column without a second history resume. The shared controller owns the pending render and latest-reply fence; conversation and Send stay separate.,
    // ]
    function openView(handle,origin={from:'outside'}) {
      const frame=$('desktop-view-frame');if(sidebarOnly || !frame?.setAttribute || !$('desktop-view'))return false;
      if(!frame.getAttribute('src')) {
        const query=new URLSearchParams({handle});
        for(const key of ['from','active','where'])if(typeof origin?.[key]==='string' && origin[key])query.set(key,origin[key]);
        if(origin?.turn)query.set('turn',JSON.stringify(origin.turn));
        const viewUrl='/glimpse.html?'+query;
        frame.src=(view?.opcSource?.frameUrl || globalThis.opcSource?.frameUrl)?.(viewUrl) ?? viewUrl;
      } else if(viewApi())void viewApi().openHandle(handle,'node',origin);
      else frame.addEventListener('load',()=>void viewApi()?.openHandle(handle,'node',origin),{once:true});
      showPane('view',false);
      return true;
    }
    // @beacon[
    //   id=opc-pane@desktopShowTurn,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One read-only Show adapter for View, Find the writer, Rounds and stars. Reject older press stamps before beginning either intent, leaving a newer pending jump current, and fence every continuation with the selection and navigation intents. Resident rows open without discovery; a cold Claude or History target uses its exact binding, never an inventory gate. Only a current landing scrolls and flashes; failed acquisition keeps the current view and reports why. Send and drafts stay untouched.,
    // ]
    async function showTurn(turn, intent=null, viewIntent=null) {
      const d=turn?.session?.descriptor;if(sidebarOnly || !d || typeof d.identity!=='string' || !Number.isSafeInteger(turn.seq))return false;
      if(Number.isFinite(turn.pressedAt) && turn.pressedAt<selection.snapshot().lastPressAt)return false;
      intent ??= beginReadingNavigation();
      viewIntent ||= selection.begin('show');
      if(!selection.current(viewIntent))return false;
      const key=typeof turn.key==='string'?turn.key:null,readOnly=true;
      const current=()=>selection.current(viewIntent) && model.isCurrentNavigation(intent);
      const sameView=()=>identityOf(state.session)===d.identity && (!d.scopeLabel || state.scope?.label===d.scopeLabel);
      if(!current())return false;
      const positional=!key && !turn.uuid, wantedEpoch=turn.epoch ?? (positional?d.fileEpoch:null);
      const exactRow=({epoch,coverage:{lo},rowsById,order})=>{
        if(wantedEpoch!=null && epoch!==wantedEpoch)return;
        if(key)return model.lookupItem(key);
        const at=lo==null?null:rowsById.get(order[turn.seq-lo]);
        const hinted=at?.seq===turn.seq?at:null;
        if(positional)return hinted;
        const named=model.lookupRow(turn.uuid),matches=row=>row &&
          (row.key===turn.uuid || row.ownNames.includes(turn.uuid) || row.event.uuid===turn.uuid);
        return matches(named)?named:matches(hinted)?hinted:undefined;
      };
      // Freeze residency in the addressed view at entry, not after this Show's
      // own open. A caller that already opened that view has handed it to us.
      const resident=sameView() && !!exactRow(snapshot());
      if(doc.documentElement?.classList?.contains('hide-conversation'))revealPane('conversation');
      if(!sameView()) {
        let opening,exact=false;
        const history=d.identity.startsWith('history:') || d.backend==='history';
        if(!history && d.backend==='opencode'){if(typeof d.id!=='string' || !d.id.startsWith('ses_')){notice('That conversation cannot be opened from here.',true);return false;}opening=openOpenCode(d.id,{readOnly,intent:viewIntent});}
        else {
          const supports=r=>identityOf(r)===d.identity && Array.isArray(r?.scopes) && (!d.scopeLabel || r.scopes.some(s=>s.label===d.scopeLabel));
          const row=supports(state.session)?state.session:state.inventory.find(supports);
          if(row) {
            const scope=d.scopeLabel?row.scopes.find(s=>s.label===d.scopeLabel):null;
            opening=browse(row,scope,null,{readOnly,intent:viewIntent});
          } else {
            const projection=history?'history':d.source==='host'?'host':'native';
            const isAgy=d.backend==='antigravity' || (typeof d.executionId==='string' && d.executionId.startsWith('agy-')) || (typeof d.identity==='string' && d.identity.startsWith('host:agy-'));
            const sessionKey=history?(typeof d.key==='string'?d.key:d.identity.slice(8)):
              isAgy?'antigravity:agy-'+d.uuid:
              'claude:cc-'+(d.agentId?d.parentUuid:d.uuid)+(d.agentId?'/agent-'+d.agentId:'');
            const identity={projection,sessionKey,scope:d.scopeLabel || 'main',leaf:null};
            exact=true;
            opening=selection.chooseView({...identity,viewId:globalThis.opcConversationSelection.viewIdOf(identity),facts:d},{readOnly,intent:viewIntent});
          }
        }
        // Resident opens install synchronously; an exact open acquires its binding
        // first, so its navigation intent must follow the completed open.
        if(!exact)intent=beginReadingNavigation();
        const out=await opening;
        if(!selection.current(viewIntent))return false;
        if(exact) {
          if(out.outcome==='missing'){notice('That conversation is not available any more.',true);return false;}
          if(out.outcome==='unavailable'){notice('That conversation could not be opened: '+out.error,true);return false;}
          if(out.outcome==='superseded')return false;
          intent=beginReadingNavigation();
        }
        if(!current() || !sameView())return false;
      }
      const {epoch,bindingRevision}=snapshot(), viewport=$('history-viewport');
      const paintedTarget=record=>{
        if(!record)return null;
        const row=rowView(record.key);
        const starCall=key?(record.event.calls || []).find(c=>(c.item?.key || c.star?.key)===key):null;
        const call=starCall?row?.calls.find(c=>c.id===starCall.id && c.block===starCall.block):turn.call?row?.calls.find(c=>c.id===turn.call):null;
        if(!row || ((starCall || turn.call) && !call))return null;
        if(turn.kind==='thinking')for(const block of row.thinking)if(!block.node.classList.contains('thinking-empty'))block.node.open=true;
        return call?.node || row.node;
      };
      const placement=target=>{
        const r=target.getBoundingClientRect(),v=viewport.getBoundingClientRect(),height=viewport.clientHeight;
        const top=viewport.scrollTop+(r.top-v.top-Math.max(8,(height-Math.min(r.height,height))/2));
        return {top,measurable:height>0 && r.height>0 && Number.isFinite(top)};
      };
      const options={active:sameView,canRead:()=>!state.blocked};
      if(!resident)options.needsEarlier=record=>{
        const target=paintedTarget(record); // the model's synchronous subscriber has already painted this page
        if(!target?.isConnected)return false;
        const {top,measurable}=placement(target);
        return measurable && top < -2;
      };
      const result=await model.ensureRow({itemKey:key,rowId:key?null:turn.uuid || {seq:turn.seq},seqHint:turn.seq,
        epoch:wantedEpoch ?? epoch},intent,options);
      if(!current() || !sameView() || result.outcome==='superseded')return false;
      ribbon();
      const published=snapshot();
      if(published.bindingRevision!==bindingRevision || (epoch!=null && published.epoch!==epoch))return false;
      const target=result.outcome==='landed'?paintedTarget(exactRow(published)):null;
      if(!target){
        if(result.outcome==='unavailable')notice('That turn could not be loaded. The last visible rows are still here.',true);
        else if(key)starNotice('That starred item is not in this conversation any more; its saved copy stays in the ★ list.');
        else notice('That turn is not in this conversation any more.',true);
        return false;
      }
      const requested=placement(target).top;
      viewport.scrollTop=requested;
      rememberReading({landed:true,requested,intent});
      target.classList.remove('reveal-flash');void target.offsetWidth;target.classList.add('reveal-flash');
      setTimeout(()=>target.classList.remove('reveal-flash'),2600);
      if(key)starNotice('');
      return true;
    }
    // ---- ★ Starred (item-stars.js): the conversation's canonical session key (starKey's grammar without 'session:', an
    // archived one its key) and its program core, for the list's This conversation / This program and a star's label.
    function conversationKey(session=state.session) {
      if(!session)return null;
      if(archived(session))return HISTORY_KEY.test(session.key || '')?session.key:null;
      const key=starKey(session);return key?key.slice('session:'.length):null;
    }
    function sessionProgram(session=state.session) {
      if(!session)return null;
      const listed=isOpenCode(session)?state.oc.rows.find(r=>r.id===session.id)?.program:null;
      const core=[listed,session.program,session.lineage?.program].find(v=>/^[A-Z0-9]{6}$/.test(v || ''));
      return core || null;
    }
    // The list's here(): the conversation on screen in this viewer (a view-only one included), never the Send target, and
    // its name as the ribbon shows it, for This conversation's second line (display only).
    function starsHere() { return {session:conversationKey(),program:sessionProgram(),title:state.session?sessionName(state.session):null}; }
    function starsShown() { return !!doc.documentElement?.classList?.contains('stars-on'); }
    // @beacon[
    //   id=opc-pane@desktopStarsPane,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The desktop ★ Starred pane, a column of its own right of the conversation and left of View, shown while this page's root carries stars-on (the editor's ★ Starred pane toggle, app.js paneToggles, or on a page on its own its own button): called whenever that may have changed, it mounts the shared list (item-stars.js openList) on first show, in #stars-list under the pane's title (#stars-pane) with #item-stars as the large reader's overlay, and otherwise tells it the pane left or came back (listShown). Hidden, it is only hidden, never remounted. This conversation and This program are the conversation on screen (ribbon repaints the list as that changes); Show in conversation is showStar.,
    // ]
    function starsChanged() {
      const on=starsShown(),was=!!state.starsOn,stars=globalThis.opcItemStars;
      $('pane-stars')?.setAttribute('aria-pressed',String(on));
      if(on && $('stars-list') && stars?.available && stars.openList && !stars.listOpen()) {
        state.starsOn=on;
        return void stars.openList({host:$('stars-list'),overlay:$('item-stars'),here:starsHere,show:(key,entry)=>showStar(key,entry)});
      }
      if(on===was)return;
      state.starsOn=on;stars?.listShown?.(on);
    }
    // @beacon[
    //   id=opc-pane@desktopOpenStars,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Opens ★ Starred on the desktop at This conversation from the ribbon or All from the global menu. On the phone's Programs page the global menu asks /m for its Starred view. The notes pill goes to Rounds instead.,
    // ]
    function openStars(scope,kind='starred') {
      if(sidebarOnly){try{view.parent?.opcStarredList?.('all');}catch(_){/* not this origin's page */}return false;}
      if(!$('stars-pane') || !globalThis.opcItemStars?.available)return false;
      if(!starsShown())revealPane('stars');
      starsChanged();
      return opcItemStars.aimList({scope,kind});
    }
    // Show feedback belongs to the Starred list even while Programs is hidden.
    function starNotice(text) {
      const line=$('star-notice');if(!line)return;
      line.textContent=text;line.hidden=!text;
    }
    // @beacon[
    //   id=opc-pane@desktopShowStar,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One selection-owned starred Show: use a resident exact key without discovery, otherwise locate in the shown copy then the live OpenCode or exact Claude binding then History before opening read-only and landing through showTurn under the same intent. The live candidates are searched while Programs shows 📦 History too, so an exact star opens its live conversation instead of refusing for the list's mode. Saved program facts survive an unknown binding; no inventory walk or late Show can reopen a departed conversation. Failure reports under the Starred list; forget tombstones never open live and Send and drafts stay untouched.,
    // ]
    async function showStar(key,entry) {
      let where,missing=false,failure=null;
      const title=entry?.label?.title || null;
      const savedProgram=/^[A-Z0-9]{6}$/.test(entry?.label?.program || '') ? entry.label.program : null;
      const readerOf=(session,scope)=>archived(session)?{backend:'history',address:[session.key]}:
        isOpenCode(session)?{backend:'opencode',address:[session.id]}:{backend:hostBackend(session),address:[session.sessionRef,scope?.scopeRef]};
      const out=await selection.showItem({
        resident:()=>state.session && model.lookupItem(key)?{session:state.session,scope:state.scope,seq:model.lookupItem(key).seq}:null,
        locate:async intent=>{
          const current=()=>selection.current(intent),attempted=new Set();
          try{where=await opcItemStars.resolve(key);}catch(e){failure=e.message;return null;}
          if(!current())return null;
          const turn=async(session,scope=null)=>{
            if(!current())return null;
            scope=scope || session.scopes?.find(s=>s.label==='main') || session.scopes?.[0];
            const reader=readerOf(session,scope),address=JSON.stringify(reader);if(attempted.has(address))return null;attempted.add(address);
            let found;
            try{found=await opcItemStars.resolve(key,reader);}catch(e){failure=e.message;return null;}
            if(!current())return null;
            if(!Number.isSafeInteger(found.seq)){
              if(found.available && found.complete)missing=true;
              else if(found.available || (found.error && !['missing','stale','stale-epoch','stale-generation'].includes(found.status)))failure=found.error || 'the conversation reader has not supplied its whole history';
              return null;
            }
            return {session,scope,seq:found.seq};
          };
          let found;
          if(where.session && where.session===conversationKey() && (!where.trimmed || archived(state.session)))
            if(found=await turn(state.session,state.scope))return found;
          const live=where.live;
          if(current() && live?.backend==='opencode')
            if(found=await turn({...openCodeSession(live.id),program:savedProgram}))return found;
          if(current() && (live?.backend==='claude' || live?.backend==='antigravity')) {
            const isAgy=live.backend==='antigravity';
            const target={projection:isAgy || live.executionId?'host':'native',
              sessionKey:isAgy?'antigravity:agy-'+live.uuid:'claude:cc-'+live.uuid+(live.agentId?'/agent-'+live.agentId:''),
              scope:'main',facts:{program:savedProgram,...(isAgy?{backend:'antigravity'}:{})}};
            try {
              const r=await selection.resolveExact(target,{intent});
              if(!current())return null;
              if(r.outcome==='ok') {
                if(found=await turn(sessionFromBinding(target,r.binding,r.descriptor)))return found;
              } else if(r.outcome!=='missing' && r.error)failure=r.error;
            } catch(e){failure=e.message;}
          }
          if(current() && where.history) {
            try {
              const data=await json('/api/history/sessions?'+new URLSearchParams({keys:where.history.key}),{},Infinity);
              if(!current())return null;
              const row=[...(data?.claude || []),...(data?.opencode || [])].find(r=>archived(r) && r.archived?.key===where.history.key && ref(r.sessionRef) && Array.isArray(r.scopes) && r.scopes.length);
              if(row && (found=await turn({...historySession(row),program:sessionProgram(row) || savedProgram})))return found;
            } catch(e){if(e.code!==404)failure=e.message;}
          }
          return null;
        },
        open:(found,intent)=>{
          showPane('conversation');
          // A host and its native transcript share a key but not addresses or row numbers.
          if(JSON.stringify(readerOf(state.session || {},state.scope))!==JSON.stringify(readerOf(found.session,found.scope)))
            return browse(found.session,found.scope,null,{readOnly:true,intent});
        },
        land:(found,intent)=>{
          showPane('conversation');
          return showTurn({session:{title,descriptor:{identity:identityOf(found.session),scopeLabel:found.scope?.label}},
            seq:found.seq,key,readOnly:true},beginReadingNavigation(),intent);
        }
      });
      if(out.outcome==='attached')return true;
      if(out.outcome==='superseded')return false;
      if(selection.current(out.intent))starNotice(failure?'Cannot find that starred item: '+failure:missing?
        'That starred item is not in this conversation any more; its saved copy stays in the ★ list.':
        'That conversation is not available any more; its saved copy stays in the ★ list.');
      return false;
    }
    function lineageOpen(key,fallback) { return state.foldOpen.has(key)?state.foldOpen.get(key):state.lineageOpen.has(key)?state.lineageOpen.get(key):fallback; }
    // @beacon[
    //   id=opc-pane@programHeading,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Program-root-only one-line sticky heading toggle: remembers its own key in the existing fold store, hides metadata/meters and splits the full name into flex-fitted beginning/end halves for a middle ellipsis. Session folds and stars stay untouched.,
    // ]
    function programHeading(p,head,name) {
      const key='heading:'+p.key,compact=lineageOpen(key,false);
      head.classList.toggle('heading-compact',compact);
      if(compact){const chars=Array.from(p.title),at=Math.ceil(chars.length/2),end=element('span',undefined,'program-name-end'),text=element('bdi',chars.slice(at).join(''));
        text.setAttribute('dir','ltr');end.append(text);name.replaceChildren(element('span',chars.slice(0,at).join(''),'program-name-start'),end);}
      const button=element('span','↔','program-heading-toggle');button.setAttribute('aria-pressed',String(compact));
      button.title=compact?'Expand this sticky program heading: show its full name and metadata':'Make this sticky program heading one line (middle ellipsis; sessions stay as they are)';
      button.setAttribute('aria-label',button.title);pressable(button,()=>{setLineageOpen(key,!compact);inventory(true);});return button;
    }
    function setLineageOpen(key,open,whole=false) {
      for(const k of typeof key==='string'?[key]:key){const value=!!(typeof open==='function'?open(k):open);
        state.lineageOpen.delete(k);state.lineageOpen.set(k,value);
        if(!value)state.foldRoots.delete(k);
        // The existing remembered-preference bound must not truncate an explicit whole-subtree click.
        // Later row/global/auto writes still replace that key through this same owner.
        if(whole || state.foldOpen.has(k))state.foldOpen.set(k,value);}
      while(state.lineageOpen.size>LINEAGE_OPEN_MAX)state.lineageOpen.delete(state.lineageOpen.keys().next().value);
      try{doc.defaultView?.localStorage?.setItem(LINEAGE_OPEN,JSON.stringify([...state.lineageOpen]));}catch(_){/* display preference only */}
    }
    // @beacon[
    //   id=opc-pane@minimalOpen,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The one minimal-path predicate: busy/waiting descendants by default for ◉/auto/active-only; an explicit session-favorite leaf index opens only its ancestor paths and marks those rows outside quiet bars. Program stars never become session leaves; activity semantics stay unchanged.,
    // ]
    function minimalOpen(key,leaves=null) {
      if(key.startsWith('leaf:'))return !!leaves?.shown.has(key.slice(5));
      if(key.startsWith('fold:'))return false;
      if(leaves)return leaves.open.has(key);
      const entry=activityOf(key);return key.startsWith('p:')?entry.any:entry.kids.busy+entry.kids.waiting>0;
    }
    function nativeFavorites(row) {
      if(role(row)==='subagent')return false;
      const key=starKey(row);return !!key && Object.keys(state.stars).some(star=>star.startsWith(key+'/agent-'));
    }
    // @beacon[
    //   id=opc-pane@favoritePaths,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Derives transient session-star paths from canonical SessionPins keys and existing launch ancestors, including native subagents through their parent. The global fold alone adds bookmarked program roots as shown but collapsed; per-program paths ignore bookmarks. Native lists retain the existing detail lane.,
    // ]
    function favoritePaths(includeBookmarks=false) {
      const leaves={shown:new Set(),open:new Set(),native:new Set()},tree=state.tree;
      const take=(key,row,parents,star=starKey(row))=>{
        const native=nativeFavorites(row);if(!Object.hasOwn(state.stars,star) && !native)return;
        leaves.shown.add(key);for(const at of parents){leaves.shown.add(at);leaves.open.add(at);}
        if(native){leaves.native.add(row.sessionRef);leaves.open.add(key);}
      };
      if(tree)for(const it of tree.byId.values())take(it.key,it.row,tree.ancestors.get(it.key) || [],it.backend==='opencode'?'session:opencode:'+it.id:starKey(it.row));
      for(const row of state.sidebarRoots || [])take('r:'+identityOf(row),row,[]);
      if(includeBookmarks && tree)for(const p of tree.programs)if(Object.hasOwn(state.bookmarks,'program:'+p.core))leaves.shown.add(p.key);
      return leaves;
    }
    // @beacon[
    //   id=opc-pane@foldFavorites,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Shared program/global ★ paths through foldSubtree and minimalOpen. Either ★ is one tap: its scope folds to exactly the starred-session paths (anything else closes); the phone toggle then reads Collapse and that ★ stays lit until the folds move (starredView, starredProgram). The global one spans every scope, folds sections without a starred session and shows bookmarked roots collapsed; a program ★ with none just closes its program, unlit. History reads marked keys/ancestors and whole units through existing routes before folding, including unpaged bookmarks. Source switches discard late reads; no mark or target mutation.,
    // ]
    async function foldFavorites(root=null,entry=root) {
      if(!state.tree)return;
      const reset=!root && ($('sessions-role').value || 'all')!=='all';
      if(reset){$('sessions-role').value='all';inventory(true);}
      const h=state.archive;
      if(h) {
        // A page holds only the newest units. Read the marked conversations and then their units,
        // not the whole archive. Transient sets are one click's work, never a cache or mark cleanup.
        const units=new Set(root?['program:'+root.core]:[]),requested=new Set(),pending=[];
        const enqueue=key=>{if(HISTORY_KEY.test(key || '') && !requested.has(key)){requested.add(key);pending.push(key);}};
        const read=async query=>{
          const data=await json('/api/history/sessions?'+new URLSearchParams(query),{signal:h.abort.signal},Infinity);
          if(state.archive!==h)return null;
          historyRows(data,query.unit?[{unit:query.unit}]:[]);return data;
        };
        if(!root)for(const key of Object.keys(state.stars))if(key.startsWith('session:'))enqueue(key.slice(8));
        if(!root)for(const key of Object.keys(state.bookmarks))if(/^program:[A-Z0-9]{6}$/.test(key))units.add(key);
        try {
          while(pending.length) {
            // Both existing route bounds apply: 80 keys and 4096 decoded query characters.
            const batch=[];let length=0;
            while(pending.length && batch.length<80 && length+pending[0].length+(batch.length?1:0)<=4096){const key=pending.shift();length+=key.length+(batch.length?1:0);batch.push(key);}
            const data=await read({keys:batch.join(',')});if(!data)return;
            for(const row of [...data.claude,...data.opencode]) {
              const lin=row.lineage || row,core=lin.program;
              if(/^[A-Z0-9]{6}$/.test(core || '')){units.add('program:'+core);continue;}
              const parent=role(row)==='subagent'?'cc-'+row.parentUuid:lin.parentSeat || lin.parentId;
              if(parent){const key=parent.startsWith('cc-')?'claude:'+parent:'opencode:'+parent;enqueue(key);}
              else units.add('session:'+row.archived.key);
            }
            // An archived child can name an absent root; its whole unit is still addressable by that key.
            for(const key of data.missing || [])units.add('session:'+key);
          }
          for(const unit of units)if(!await read({unit}))return;
          if(state.archive!==h)return;
          inventory(true);
          if(root){root=state.tree.programs.find(p=>p.key===root.key);if(!root)return;entry={...root,groupKey:entry.groupKey};}
        } catch(e) {if(state.archive===h)notice('Cannot show starred sessions: '+e.message,true);return;}
      }
      const leaves=favoritePaths(!root),open=key=>minimalOpen(key,leaves),groups=new Set();
      const apply=(scope,where)=>{foldSubtree(scope,where,open,{leaves,render:false});
        if(leaves.shown.has(scope.key)){groups.add(where.groupKey);activeOverlay(where)?.shown.add(scope.key);}};
      if(root){apply(root,entry);if(leaves.shown.has(root.key)){state.treeCycle='running';cycleLabel();}}
      else {
        for(const p of state.tree.programs){const place=placeOf(p),groupKey=['running','favorite','showcase'].includes(place)?'programs:'+place:'programs:'+p.kind;apply(p,{...p,groupKey});}
        for(const it of state.tree.forest.top){const place=placeOf({key:it.key,node:it}),groupKey=['running','showcase'].includes(place)?'programs:'+place:forestSection(it).key;apply(it,{key:it.key,node:it,groupKey});}
        for(const row of state.sidebarRoots || []){const key='r:'+identityOf(row),place=placeOf({key,row}),groupKey=['running','showcase'].includes(place)?'programs:'+place:groupOf(row).key;
          apply({key,members:[{key,backend:'claude',row,children:[]}],top:[]},{groupKey});
          if(place==='pinned' && leaves.shown.has(key)){state.pinnedOpen=true;try{view?.localStorage?.setItem(PINNED_OPEN,'true');}catch(_){/* display preference only */}}
        }
        for(const key of state.groupKeys || [])if(groups.has(key))state.sections.collapsed.delete(key);else state.sections.collapsed.add(key);
        state.sections.collapsed.delete('programs:running');state.sections.collapsed.delete('programs:showcase');
        // The phone's Collapse / Show running says what its next tap does: Collapse while anything starred is shown.
        state.treeCycle=leaves.shown.size?'running':'collapsed';cycleLabel();
      }
      for(const key of groups)state.sections.collapsed.delete(key);storeSections();inventory(true);
      if(!root || leaves.shown.has(root.key)){state.starredView=foldSignature();state.starredProgram=root?root.key:null;favoritesLabel();}
    }
    // @beacon[
    //   id=opc-pane@foldSignature,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The ★ buttons' lit state: one string of everything that decides which rows are open (remembered and overlay folds, section folds, native lists, each program root as drawn, filter, source, stars and bookmarks). foldFavorites keeps it as state.starredView, with state.starredProgram naming the program ★ it belongs to (none: the global ★); favoritesLabel lights that ★ only while it still matches, so any later fold, Collapse / Show running or auto opening unlights it.,
    // ]
    function foldSignature() {
      const list=items=>[...items].map(String).sort(),pairs=map=>list([...map].map(([key,open])=>key+'='+open));
      return JSON.stringify([state.view,!!state.archive,$('sessions-role').value || 'all',pairs(state.lineageOpen),pairs(state.foldOpen),
        list(state.sections.collapsed),list(state.sections.activeOnly),[...state.activeOnly].filter(([,o])=>o.open.size).map(([key,o])=>[key,pairs(o.open)]).sort(),
        list(state.expanded),list(state.collapsed),!!state.pinnedOpen,(state.tree?.programs || []).filter(p=>viewOpen(p.key,p.live || p.active,p)).map(p=>p.key).sort(),
        Object.keys(state.stars).sort(),Object.keys(state.bookmarks).sort()]);
    }
    function activeOverlay(entry) {
      if(!entry)return null;
      const place=entry.groupKey==null?placeOf(entry):null,groupKey=entry.groupKey ?? (['running','favorite','showcase'].includes(place)?'programs:'+place:'programs:'+entry.kind);
      if(groupKey==='programs:running' || groupKey==='programs:showcase' || !state.sections.activeOnly.has(groupKey))return null;
      if(!state.activeOnly.has(groupKey))state.activeOnly.set(groupKey,{shown:new Set(),open:new Map()});
      return state.activeOnly.get(groupKey);
    }
    // @beacon[
    //   id=opc-pane@viewOpen,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The sole program-tree open-state router: active-only sections use their page-only overlay, otherwise the bounded remembered store plus exact in-page whole-subtree choices (no expansion cap). Paired setViewOpen batches a toggle into one stored write; later row/global/auto writes replace the same keys.,
    // ]
    function viewOpen(key,fallback,entry) {
      const overlay=activeOverlay(entry);return overlay?(overlay.open.has(key)?overlay.open.get(key):minimalOpen(key)):lineageOpen(key,fallback);
    }
    function setViewOpen(key,open,entry,whole=false) {
      const overlay=activeOverlay(entry);
      if(!overlay){setLineageOpen(key,open,whole);return;}
      for(const k of typeof key==='string'?[key]:key){const value=!!(typeof open==='function'?open(k):open);overlay.open.set(k,value);if(!value)state.foldRoots.delete(k);}
    }
    // @beacon[
    //   id=opc-pane@quietRuns,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One tree level's quiet runs: consecutive quiet unselected children fold into numbered Conductor blocks or role bars, a session with a note (or one under it) never among them; explicit minimal-leaf paths stay outside them until another scoped fold clears those display keys. Hover holds and explicit ⊞ roots retain their existing rules.,
    // ]
    // A tree node holding the conversation on screen (or its selected native child, or a reveal) at any depth: never folded
    // into a quiet run, and never closed by auto (autoFold).
    function holdsSelection(it) {
      return (it.backend==='claude' && (isSelected(it.row) || (state.session && role(state.session)==='subagent' && state.childParent && identityOf(state.childParent)===identityOf(it.row)))) ||
        (it.backend==='opencode' && ocSelected(it.row.id)) || revealing(it.key) || it.children.some(holdsSelection);
    }
    // A tree node with a note, on itself, on a native subagent of its own or on a session under it: never folded into a quiet
    // run, or the note would go with it. A closed parent still hides what is under it.
    function holdsNote(it) {
      const key=it.backend==='opencode'?'session:opencode:'+it.id:starKey(it.row);
      return !!sessionNote(key) || !!key && Object.keys(state.sessionNotes).some(note=>note.startsWith(key+'/agent-')) || it.children.some(holdsNote);
    }
    // Fresh runs, never retained: activity/selection split them. Under the pointer,
    // preserve shown rows AND their open ribbon, rather than dissolving the ribbon
    // because its own members were drawn. An explicit fold click releases just its own held rows.
    function quietRuns(list,entry) {
      const numbered=it=>it.lin.kind==='conductor' && Number.isSafeInteger(it.lin.conductorN) && it.lin.conductorN>0;
      const block=it=>Math.floor((it.lin.conductorN-1)/25); // Conductors -001 – -025, -026 – -050, …
      const runs=[];let run=[],expanded=false;
      const flush=()=>{if(run.length>1)runs.push({key:'fold:'+run[0].key,members:run,conductors:numbered(run[0])});run=[];expanded=false;};
      for(const it of list) {
        if(activityOf(it.key).any || holdsSelection(it) || holdsNote(it) || viewOpen('leaf:'+it.key,false,entry) || state.foldRoots.has(it.key) && state.foldRoots.get(it.key)===activeOverlay(entry) && viewOpen(it.key,true,entry)){flush();continue;}
        if(run.length && (numbered(run[0])!==numbered(it) || numbered(it) && block(run[0])!==block(it)))flush();
        const opensRibbon=state.sidebarHover && viewOpen('fold:'+it.key,false,entry);
        // A newly quiet predecessor must not swallow an already open ribbon into a
        // different (closed) key while hovered. No prior-run cache is needed.
        if(state.sidebarHover && opensRibbon && !expanded && run.length)flush();
        if(!run.length)expanded=opensRibbon;
        if(state.sidebarHover && state.unfolded.has(it.key) && !expanded)flush();
        else run.push(it);
      }
      flush();return runs;
    }
    function programKeys(p,runs) { return [p.key,...p.members.filter(it=>it.children.length).map(it=>it.key),...runs.map(run=>run.key)]; }
    // A scope's fold controls reach every expander and open run bar; whole includes every possible run key,
    // even beneath a closed row or held under the pointer, so ⊞ cannot miss a bar on the next draw.
    function foldKeys(p,runs,entry,whole=false) { const keys=programKeys(p,runs);return [...new Set([...keys,'leaf:'+p.key,...p.members.map(it=>'leaf:'+it.key),...p.members.filter(it=>it.key!==p.key).map(it=>'fold:'+it.key).filter(key=>whole || viewOpen(key,false,entry))])]; }
    // @beacon[
    //   id=opc-pane@foldSubtree,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One scoped close/minimal/expand-all/favorite-leaf owner through setViewOpen: clears prior leaf display keys and reaches every run bar. ⊞ or a starred native descendant exhausts discovery through the existing queue. Optional batching avoids one redraw per tree; auto acknowledgment stays scoped.,
    // ]
    function foldSubtree(root,entry,open,{leaves=null,render=true}={}) {
      const members=root.members || subtree(root),all=open===true,scope={key:root.key,members},top=root.top || root.children;
      for(const it of members){if(root.members || it!==root)state.unfolded.delete(it.key);state.foldRoots.delete(it.key);if(it.backend==='claude'){
        const key=it.row.sessionRef;
        if(all || leaves?.native.has(key)){state.expanded.add(key);state.collapsed.delete(key);state.nativeAll.add(key);
          const cached=state.childCache.get(key);if(cached?.error)state.childCache.set(key,{...cached,error:null});}
        else{state.expanded.delete(key);state.collapsed.add(key);state.nativeAll.delete(key);}
      }}
      setViewOpen(foldKeys(scope,quietRuns(top,entry),entry,true),key=>key.startsWith('leaf:')?!!leaves?.shown.has(key.slice(5)):typeof open==='function'?open(key):open,entry,true);
      if(all && !root.members)state.foldRoots.set(root.key,activeOverlay(entry));
      // Auto may have deferred a close while hovered/selected. This deliberate open supersedes that
      // old transition, not just its saved fold bit; unrelated branches keep their pending changes.
      if(all){const home=root.members?root:root.home,seen=state.autoSeen.get(home.key);
        if(seen){seen.set(home.key,minimalOpen(home.key));
          for(const it of members){seen.set(it.key,activityOf(it.key).any);if(it.children.length)seen.set('under:'+it.key,minimalOpen(it.key));}
          for(let at=root.parent;at;at=at.parent)seen.set('under:'+at.key,minimalOpen(at.key));}}
      if(render)inventory(true);
    }
    // The same scoped actions on desktop and phone, now in their row's menu.
    function sessionFoldControls(actions,open,fold,expand) {
      const toggle=element('span','◉','session-fold');toggle.title=open?'Collapse everything beneath this session':
        'Show what is running beneath this session: open only what shows every busy or waiting session (leave it collapsed if none)';
      toggle.setAttribute('aria-label',toggle.title);toggle.setAttribute('aria-expanded',String(open));pressable(toggle,fold);
      const all=element('span','⊞','session-expand');all.title='Expand everything beneath this session, including every quiet-session bar';
      all.setAttribute('aria-label',all.title);pressable(all,expand);actions.append(toggle,all);
    }
    // The list's ⊞ (open) opens programs/tree nodes/current folds only, never sections. Closed, it
    // shuts every program and known home section but keeps Running now open (⊟ is now foldTree's two-state toggle).
    // Active-only entries keep expander writes in their overlay; its filter is untouched.
    function setAllPrograms(open) {
      const tree=state.tree;if(!tree)return;
      const stored=[];
      for(const p of tree.programs){const keys=open?programKeys(p,quietRuns(p.top,p)):[p.key];
        if(activeOverlay(p))setViewOpen(keys,open,p);else stored.push(...keys);}
      // Freestanding trees have no program row: ⊞ opens their nodes, ⊟ closes their section.
      if(open)for(const it of tree.forest.top){
        const keys=subtree(it).filter(node=>node.children.length).map(node=>node.key),entry={...tree.forest,groupKey:forestSection(it).key};
        if(keys.length){if(activeOverlay(entry))setViewOpen(keys,true,entry);else stored.push(...keys);}
      }
      if(stored.length)setLineageOpen(stored,open);
      if(!open){
        for(const p of tree.programs)state.sections.collapsed.add('programs:'+p.kind);
        state.sections.collapsed.add('programs:favorite');
        for(const it of tree.forest.top)state.sections.collapsed.add(forestSection(it).key);
        for(const row of state.inventory)state.sections.collapsed.add(groupOf(row).key);
        state.sections.collapsed.delete('programs:running');storeSections();
      }
      inventory();
    }
    // @beacon[
    //   id=opc-pane@foldTree,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Shared phone/desktop two-state activity fold and fresh-view default: close top-level trees/home sections retaining inner states and Pinned/Running now; otherwise open only busy/waiting paths. A reset seeds each arriving root/section once through this same owner without reclosing hand choices during a paged load; phone mirrors overlays into saved keys.,
    // ]
    function foldTree(collapse,mirror,{render=true,unseen=null}={}) {
      const tree=state.tree;if(!tree)return;
      const firstSeed=unseen && unseen.size===0;
      let changed=false;
      const take=key=>{if(!unseen)return true;if(unseen.has(key))return false;unseen.add(key);changed=true;return true;};
      const closeSection=key=>{if(take('section:'+key))state.sections.collapsed.add(key);};
      // A freestanding node's entry follows its top's placement (Running now or its section), as reveal() does.
      const forestEntry=it=>{const place=state.placed.get(tree.ancestors.get(it.key)?.[0] || it.key);return mirror?{...tree.forest,groupKey:forestSection(it).key}:{groupKey:['running','showcase'].includes(place)?'programs:'+place:forestSection(it).key};};
      const stored=[],overlaid=[],open=collapse?false:minimalOpen;
      const route=(keys,entry)=>{if(!keys.length)return;const overlay=activeOverlay(entry);if(mirror || !overlay || unseen)stored.push(...keys);if(overlay)overlaid.push([keys,entry]);};
      const routeForest=members=>{const by=new Map();for(const it of members){const entry=forestEntry(it);if(!by.has(entry.groupKey))by.set(entry.groupKey,[[],entry]);by.get(entry.groupKey)[0].push(it.key);}for(const [keys,entry] of by.values())route(keys,entry);};
      if(collapse) {
        for(const p of tree.programs)if(take('root:'+p.key))route([p.key],p);
        routeForest(tree.forest.top.filter(it=>it.children.length && take('root:'+it.key)));
        const inner=new Set([...tree.programs.flatMap(p=>p.members),...tree.forest.members.filter(it=>it.parent)].filter(it=>it.backend==='claude').map(it=>it.row.sessionRef));
        if(unseen){for(const row of state.inventory)if(!inner.has(row.sessionRef) && take('native:'+identityOf(row)))state.expanded.delete(row.sessionRef);}
        else for(const key of [...state.expanded])if(!inner.has(key))state.expanded.delete(key);
        for(const p of tree.programs)closeSection('programs:'+p.kind);
        closeSection('programs:favorite');
        for(const it of tree.forest.top)closeSection(forestSection(it).key);
        for(const row of state.inventory)closeSection(groupOf(row).key);
      } else {
        for(const p of tree.programs){
          const runs=quietRuns(p.top,p);
          for(const it of p.members)state.unfolded.delete(it.key);
          route(foldKeys(p,runs,p),p);
        }
        routeForest(tree.forest.members.filter(it=>it.children.length));
        for(const it of tree.forest.members)setViewOpen('leaf:'+it.key,false,forestEntry(it));
        for(const key of state.groupKeys || [])if(state.activeGroups?.has(key))state.sections.collapsed.delete(key);else state.sections.collapsed.add(key);
      }
      if(unseen && !changed)return;
      // Exact page-local root choices also cover a load larger than the saved-preference bound.
      if(stored.length)setLineageOpen(stored,open,!!unseen);
      for(const [keys,entry] of overlaid)setViewOpen(keys,open,entry);
      if(!unseen || firstSeed){state.sections.collapsed.delete('programs:running');state.sections.collapsed.delete('programs:showcase');}storeSections();
      if(render)inventory();
    }
    // @beacon[
    //   id=opc-pane@programsShown,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Programs visibility boundary shared by phone tabs desktop pane toggles and browser lifecycle: ten continuous minutes away resets via foldTree; a shorter trip keeps every fold. Auto pauses off screen and takes a new activity baseline on return; no stored visit history or new timer.,
    // ]
    function programsShown(on) {
      if(typeof on==='boolean')state.programsPaneShown=on;
      const visible=state.programsPaneShown && !doc.hidden && !state.programsPageHidden;
      if(visible===state.programsVisible)return;
      const was=state.programsVisible;state.programsVisible=visible;
      if(!visible){state.programsAwayAt=Date.now();return;}
      // Changes while it was off screen must not undo either the reset or a short trip's exact folds.
      state.autoSeen.clear();
      if(was===false && Date.now()-state.programsAwayAt>=PROGRAMS_AWAY_MS){
        state.collapseSeeded.clear();state.treeCycle='collapsed';inventory(true);cycleLabel();
      }
      state.programsAwayAt=null;
    }
    // @beacon[
    //   id=opc-pane@autoFold,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=A program's remembered auto toggle acts only on on-screen activity transitions; returning or loading takes a baseline so no reset or short trip is undone. New busy/waiting paths open and quiet paths close/refold; explicit ⊞ stands until its own next transition. Pointer selection and unknown activity still defer closes.,
    // ]
    function autoFold(tree) {
      if(!state.programsVisible)return;
      for(const key of [...state.autoSeen.keys()])if(!state.auto.has(key))state.autoSeen.delete(key);
      const unsure=it=>it.backend==='opencode'?ocEvidence(it.row).busy==null:!!hostActivityFailure(it.row);
      for(const p of tree.programs) {
        if(!state.auto.has(p.key) || state.listPartial || state.oc.status==='loading' || p.members.some(unsure))continue;
        // What auto watches: each expander's "busy or waiting beneath" (minimalOpen), each session's own "anything active".
        const seen=new Map([[p.key,minimalOpen(p.key)]]);
        for(const it of p.members){seen.set(it.key,activityOf(it.key).any);if(it.children.length)seen.set('under:'+it.key,minimalOpen(it.key));}
        const was=state.autoSeen.get(p.key);state.autoSeen.set(p.key,seen);
        if(!was)continue; // the first look (auto just turned on, or a page load): a baseline, no action
        const opens=[],shuts=[],retry=key=>seen.set(key,was.get(key)),turned=key=>was.has(key) && was.get(key)!==seen.get(key);
        for(const it of p.members)if(turned(it.key) || turned('under:'+it.key))state.foldRoots.delete(it.key);
        const follow=(key,watched,holds)=>{
          if(!turned(watched))return;
          if(seen.get(watched))opens.push(key);else if(state.sidebarHover || holds())retry(watched);else shuts.push(key);
        };
        follow(p.key,p.key,()=>revealing(p.key) || p.top.some(holdsSelection));
        for(const it of p.members)if(it.children.length)follow(it.key,'under:'+it.key,()=>holdsSelection(it));
        for(const it of p.members)if(was.get(it.key)===true && seen.get(it.key)===false) {
          if(state.sidebarHover){retry(it.key);continue;}
          const run=quietRuns(it.parent?it.parent.children:p.top,p).find(r=>r.members.includes(it));if(run)shuts.push(run.key);
        }
        if(opens.length)setViewOpen(opens,true,p);
        if(shuts.length)setViewOpen(shuts,false,p);
      }
    }
    // @beacon[
    //   id=opc-pane@cyclePhoneTree,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The phone Programs view's one two-tap control, stepped by its remembered state.treeCycle: first tap foldTree's collapse (top-level rows close, inner state kept, home sections fold, Running now stays), second tap its fold-to-active (only busy or waiting work opens, only the sections that draw it).,
    // ]
    function cyclePhoneTree() {
      if(!state.tree)return;
      const collapse=state.treeCycle!=='collapsed';
      state.treeCycle=collapse?'collapsed':'running';
      foldTree(collapse,true);cycleLabel();
    }
    // @beacon[
    //   id=opc-pane@treeExpanded,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The desktop ⊟ state from actually open program/freestanding trees judged at their placement through viewOpen and saved section folds; section and Pinned-only projections count only included entries. No remembered toggle flag.,
    // ]
    function treeExpanded() {
      const tree=state.tree;if(!tree)return false;
      const shown=(key,home)=>{const place=state.placed.get(key),groupKey=['running','favorite','showcase'].includes(place)?'programs:'+place:home;
        return state.visibleEntries && !state.visibleEntries.has(key) || state.sections.collapsed.has(groupKey)?null:groupKey;};
      for(const p of tree.programs){const groupKey=shown(p.key,'programs:'+p.kind);if(groupKey && viewOpen(p.key,p.live || p.active,{...p,groupKey}))return true;}
      for(const it of tree.forest.top)if(it.children.length){const groupKey=shown(it.key,forestSection(it).key);if(groupKey && viewOpen(it.key,true,{key:it.key,node:it,groupKey}))return true;}
      return false;
    }
    // The desktop ⊟ says what its next click does.
    function collapseLabel() {
      const button=$('sessions-collapse');if(!button || sidebarOnly)return;
      const collapse=treeExpanded();button.dataset.next=collapse?'collapse':'running';
      button.title=collapse?COLLAPSE_TITLE:'Open only what is busy or waiting: each running program and tree folds to its active and waiting sessions, and only the sections that draw them open';
      button.setAttribute('aria-label',collapse?'Collapse programs and home sections':'Show only running work');
    }
    function cycleLabel() {
      const button=$('sessions-cycle');if(!button)return;
      const running=state.treeCycle==='collapsed';
      button.textContent=running?'Show running':'Collapse';button.dataset.next=running?'running':'collapse';
      button.title=running?'Open only what is busy or waiting: the smallest tree that shows it':'Close every top-level row and fold the home sections (Running now stays); inner rows keep their state';
    }
    // A program ★ tells the same story as the global one, on the program foldFavorites last folded.
    function programStarLabel(star,key) {
      const lit=!!state.starredView && state.starredProgram===key;star.setAttribute('aria-pressed',String(lit));
      star.title=lit?'Showing this program\'s starred sessions: only the paths to them are open. Any fold or expand turns this off; tap ★ again to come back':
        'Show starred sessions: one tap closes everything else in this program and opens only the minimal paths to its starred sessions (its program star does not count)';
      star.setAttribute('aria-label',star.title);
    }
    // A ★ is lit while the list still shows exactly what its last tap folded to (foldSignature).
    function favoritesLabel() {
      const button=$('sessions-favorites');if(!button)return;
      button.hidden=false;
      if(state.starredView && state.starredView!==foldSignature())state.starredView=null;
      const lit=!!state.starredView && !state.starredProgram;button.setAttribute('aria-pressed',String(lit));
      button.title=lit?'Showing starred sessions: only the paths to them are open, bookmarked programs collapsed. Any fold or expand turns this off; tap ★ again to come back':
        'Show starred sessions and bookmarked programs: one tap closes everything else and opens only the minimal paths to starred sessions, with bookmarked programs as collapsed roots, including unpaged History units (program stars do not count)';
      button.setAttribute('aria-label',lit?'Showing starred sessions':'Show starred sessions');button.dataset.next=lit?'shown':'favorites';
      for(const [key,star] of state.programStars || [])programStarLabel(star,key);
    }
    // Selecting a session opens its program, Conductor and lead seat (a remembered choice, like a click);
    // a freestanding one opens its lead, in the view (its section or Running now) where its tree is drawn.
    // An OpenCode conversation is found by its ses_ id; an unlisted one reveals nothing (no host execution is invented).
    function reveal(row) {
      const key=isOpenCode(row) || row?.archivedBackend==='opencode'?row.id:row?.executionId;
      const it=state.tree?.byId.get(key),keys=state.tree?.ancestors.get('s:'+(key || ''));
      const place=state.placed.get(keys?.[0] || it?.key),home=it?.home.forest?{groupKey:['running','showcase'].includes(place)?'programs:'+place:it.home.groupKey}:it?.home;
      for(const key of keys || [])if(!viewOpen(key,state.treeDefaults.get(key) ?? true,home))setViewOpen(key,true,home);
    }
    // @beacon[
    //   id=opc-pane@listOpenCodePrograms,
    //   slice_labels=opc-pane,opc-programs,
    //   kind=ast,
    //   comment=View-bound OpenCode tree metadata with stored session titles on its independent 15 s cadence, without a conversation-page byte cap or title-enrichment reads. Old-server view 400 retries without it; superseded views cannot publish; a complete answer records its view in state.oc.view. Keep source observedAt and last-known rows on failure; inventory and optional details never gate fast activity. Its answer's observation is stored as state.opencodeObservation; a failed read stores an explicit unknown reason.,
    // ]
    async function ocList() {
      if(state.ocBusy || state.archive)return;state.ocBusy=true; // never while 📦 History is the list's source

      const generation=++state.ocGeneration,selectedView=setView();state.ocAbort?.abort();state.ocAbort=new AbortController();
      try {
        let data;
        // This endpoint is deliberately unpaged/uncapped. Conversation and
        // detail reads still use json's ordinary per-page byte allowance.
        try {data=await json('/api/opencode/programs'+(state.viewSupported.opencode?'?view='+selectedView:''),{signal:state.ocAbort.signal},Infinity);}
        catch(e) {if(e.code!==400 || !state.viewSupported.opencode)throw e;state.viewSupported.opencode=false;data=await json('/api/opencode/programs',{signal:state.ocAbort.signal},Infinity);}
        if(generation!==state.ocGeneration)return;
        if(!data || data.schemaVersion!==1 || data.backend!=='opencode' || !Array.isArray(data.sessions))throw new Error('invalid OpenCode program list');
        if(data.status!=='complete')throw new Error(typeof data.error==='string' && data.error?data.error:'status '+data.status);
        if(data.observation && typeof data.observation==='object' && typeof data.observation.status==='string')
          state.opencodeObservation=data.observation;
        else state.opencodeObservation=null; // no observation = an older server: not degraded evidence, never a stale unknown kept alive
        state.oc={rows:data.sessions.filter(r=>r && typeof r.id==='string' && /^ses_[A-Za-z0-9]{8,64}$/.test(r.id)),status:'complete',error:null,stale:false,
          observedAt:typeof data.observedAt==='number' && data.observedAt>0?data.observedAt*1000:null,view:selectedView};
      } catch(e) {if(generation===state.ocGeneration){
        // A failed OpenCode read is an explicit unknown feed state, never a silent live one.
        state.opencodeObservation={status:'unknown',reasons:[String(e?.message || e || 'OpenCode programs unavailable')]};
        state.oc={rows:state.oc.rows,status:'unavailable',error:String(e.message || e).slice(0,200),stale:state.oc.rows.length>0};}}
      finally {if(generation===state.ocGeneration){state.ocBusy=false;state.ocNextPoll=Date.now()+OC_POLL_MS;}}
      if(generation===state.ocGeneration)inventory();
    }
    // @beacon[
    //   id=opc-pane@pollOpenCodeActivity,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Poll independent native activity and canonical Room projections every two seconds while Programs or Running is visible; projection-only changes redraw the tree without a slow inventory read. Separate shell clocks, stale and failure disclosures and one replay of an in-flight Refresh remain intact.,
    // ]
    async function pollOpenCodeActivity(force=false) {
      if(state.ocActivityBusy){if(force)state.ocActivityAgain=true;return;}
      state.ocActivityBusy=true;
      const signature=()=>JSON.stringify(state.oc.rows.map(r=>{const f=ocEvidence(r),live=liveOf(r);return [r.id,live.projected,live.phase,live.turn_live,f.busy,f.calls,f.toolStatus,f.error || null,f.shells,f.shellError];}));
      const before=state.ocActivityShown ?? signature(),source=state.sourceGeneration;
      try {
        const data=await json('/api/opencode/activity');
        if(source!==state.sourceGeneration)return; // the list's source changed (📦 History): this observation is superseded
        if(data?.schemaVersion!==1 || data.backend!=='opencode' || data.status!=='complete' || !Array.isArray(data.active) ||
            !Array.isArray(data.sessions) || !Number.isFinite(data.observedAt))throw new Error(data?.error || 'OpenCode activity unavailable');
        const at=data.observedAt*1000;
        if(!state.ocActivity || at>=state.ocActivity.observedAt)state.ocActivity={active:new Set(data.active),
          sessions:new Map(data.sessions.filter(r=>typeof r?.id==='string').map(r=>[r.id,r])),
          projections:data.projections && typeof data.projections==='object'?data.projections:null,
          shellLocations:Array.isArray(data.shellLocations)?new Map(data.shellLocations.map(r=>[r.directory,r])):null,
          observedAt:at,error:data.stale?(data.error || 'OpenCode activity refresh failed'):null};
      } catch(e) {
        state.ocActivity={...(state.ocActivity || {active:new Set(),sessions:new Map(),observedAt:0}),error:String(e.message || e)};
      } finally {
        state.ocActivityBusy=false;state.ocActivityNextPoll=Date.now()+OC_ACTIVITY_MS;
        const after=signature();state.ocActivityShown=after;if(force || before!==after)inventory();
        if(state.ocActivityAgain){state.ocActivityAgain=false;void pollOpenCodeActivity();}
      }
    }
    // @beacon[
    //   id=opc-pane@openCodeGlance,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=A session row's 💬 chip (on the phone, a row tap with nothing under it) opens or closes an inline glance under it, the same for both backends: the newest text messages (clipped), the running tool call or else the latest one (the conversation's own compact preview and its time: glanceCall) and its id with copy; an OpenCode glance (/api/opencode/glance) also shows status, outcome, model and cost, a Claude glance (/api/claude/glance: its transcript's tail only) the row's busy/idle, model and newest record. Read when it opens and every GLANCE_POLL_MS while open (pollGlances), never with the list; it never selects, browses or targets anything in the conversation view. On the desktop the row itself opens the whole conversation; on the phone the glance's Read conversation › opens it read-only in the phone's Chat, and its ⤢ Large shows it as a large-type sheet (openLargeGlance), which closes with the glance.,
    // ]
    async function toggleGlance(id,cwd=null) {
      if(state.glances.has(id)){state.glances.delete(id);if(state.glanceLarge?.id===id)closeLargeGlance();inventory();return;}
      state.glances.set(id,{loading:true,cwd});state.glanceNextPoll=Date.now()+GLANCE_POLL_MS;inventory();await loadGlance(id);
    }
    // One read of an open glance: an OpenCode ses_ id, or a Claude session UUID (its folder only as the server's lookup
    // hint). quiet (the open glances' refresh): no loading state, and a redraw only when what the glance shows changed.
    async function loadGlance(id,quiet=false) {
      const prior=state.glances.get(id);if(!prior || state.glanceBusy.has(id))return;
      // 📦 History: the archived row's glance, by its archive key (/api/history/glance answers key, not uuid/id).
      const claude=!id.startsWith('ses_'),key=historyRow(id)?.archived?.key,backend=key?'history':claude?'claude':'opencode';let next;
      state.glanceBusy.add(id);
      if(!quiet){state.glances.set(id,{...prior,loading:true});inventory();}
      try {
        const data=await json(key?'/api/history/glance?'+new URLSearchParams({key}):claude?'/api/claude/glance?'+new URLSearchParams({uuid:id,...(prior.cwd?{cwd:prior.cwd}:{})}):'/api/opencode/glance?'+new URLSearchParams({id}));
        if(!data || data.schemaVersion!==1 || data.backend!==backend || (key?data.key!==key:(claude?data.uuid:data.id)!==id) || (data.status==='complete' && !Array.isArray(data.messages)))throw new Error('invalid '+(key?'History':claude?'Claude':'OpenCode')+' glance');
        next=data.status==='complete'?{data,readAt:Date.now()}:{data:prior.data,readAt:prior.readAt,error:data.error || 'unavailable'};
      } catch(e) {next={data:prior.data,readAt:prior.readAt,error:e.message};}
      finally {state.glanceBusy.delete(id);}
      const current=state.glances.get(id);if(!current)return; // closed meanwhile
      next.cwd=prior.cwd;state.glances.set(id,next);
      if(!quiet || glanceShown(current)!==glanceShown(next))inventory();
      if(state.glanceLarge?.id===id)paintLargeGlance();
    }
    // What a glance shows (its error and data, never how it was read): a quiet re-read that changes none of it redraws nothing.
    function glanceShown(g) { return JSON.stringify([g.error || null,g.data?{...g.data,read:undefined}:null]); }
    // @beacon[
    //   id=opc-pane@pollGlances,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The open glances' own refresh (desktop and phone, while the page is visible): every GLANCE_POLL_MS, one read at a time, at most GLANCE_POLL_MAX of them, each redrawing the list only when what it shows changed. Closed glances are never read; nothing here touches the inventory, activity or telemetry reads.,
    // ]
    async function pollGlances() {
      if(state.glancePolling)return;
      state.glancePolling=true;state.glanceNextPoll=Date.now()+GLANCE_POLL_MS;
      try {for(const id of [...state.glances.keys()].slice(0,GLANCE_POLL_MAX))await loadGlance(id,true);}
      finally {state.glancePolling=false;state.glanceNextPoll=Date.now()+GLANCE_POLL_MS;}
    }
    // who: {title,label} of the row; a Claude row adds its activity (busy decides "running") and its Read › session.
    // large: the same glance inside its large-type sheet (paintLargeGlance).
    function glanceBox(id,who=null,large=false) {
      const claude=!id.startsWith('ses_'),g=state.glances.get(id) || {},d=g.data;
      const box=element('div',undefined,claude?'claude-glance':'oc-glance'),head=element('div',undefined,'glance-head');
      // Phone: ⤢ Large (floated beside the head line) shows this glance as a large-type sheet; an open sheet follows this
      // row's latest who (busy/idle, title).
      if(sidebarOnly && !large) {
        const big=element('span','⤢ Large','glance-large-open');big.title='Show this glance large: big bright text, every message whole';
        big.setAttribute('aria-label',big.title);pressable(big,()=>openLargeGlance(id,who));box.append(big);
        if(state.glanceLarge?.id===id){state.glanceLarge.who=who;Promise.resolve().then(()=>paintLargeGlance());}
      }
      if(g.error)head.append(element('span',(claude?'Transcript unavailable: ':'OpenCode unavailable: ')+g.error+(d?' · showing the last glance':''),'glance-error'));
      else if(g.loading && !d)head.append(element('span','loading …'));
      const current=!claude && state.ocActivity?ocEvidence({id}):null;
      const busy=!g.error && (claude?who?.activity==='busy':current?current.busy===true:d?.busy===true);
      if(d)head.append(element('span',(claude?[who?.activity==='quiet' || !who?.activity?'idle':who.activity,modelName(d.model),d.lastAt?'latest record '+clock(d.lastAt):null]:
        [d.busy?'busy':'idle',d.outcome?'outcome '+d.outcome:null,d.agent,shortModel(d.model),dollars(d.cost),d.idleAt && !d.busy?'idle since '+clock(d.idleAt):null]).filter(Boolean).join(' · ')));
      box.append(head);
      if(claude && who?.halt)box.append(element('div',who.halt,'glance-halt'));
      if(d) {
        const list=element('div',undefined,'glance-messages');
        for(const m of d.messages) {
          const line=element('div',undefined,'glance-msg');line.dataset.role=m.role;
          line.append(element('span',(m.role==='user'?'prompt':m.role==='assistant'?'said':String(m.role))+(clock(m.time)?' · '+clock(m.time):''),'glance-who'),element('span',String(m.text),'glance-text'));
          line.title=(Number.isSafeInteger(m.chars)?m.chars.toLocaleString('en-US')+' characters':'')+(String(m.text).endsWith('…')?(sidebarOnly?' (shortened here; Read conversation › shows it whole)':' (shortened here; click ▤ for the whole conversation)'):'');list.append(line);
        }
        if(!d.messages.length)list.append(element('div','(no text messages yet)','glance-who'));
        if(d.partial)list.append(element('div','(any earlier ones lie further back than a glance reads)','glance-who'));
        box.append(list);
        const currentCalls=!claude && current?current.calls:!claude && Array.isArray(d.runningCalls)?d.runningCalls:null;
        const calls=currentCalls?.length?currentCalls.map(c=>({...c,open:true})):d.call?[d.call]:[];
        for(const call of calls)box.append(glanceCall(call,busy && (current?Array.isArray(currentCalls) && currentCalls.length>0:currentCalls===null || currentCalls.length>0),current?.at ?? g.readAt,id,!!current));
        if(current?.toolStatus==='unavailable')box.append(element('div','Running tool details unavailable · busy/idle was read separately','glance-error'));
      }
      if(!sidebarOnly && !claude)box.append(focusLine(id,d));
      const foot=element('div',undefined,'glance-foot'),copy=element('span','⧉','glance-copy'),refresh=element('button','refresh','link');
      copy.title='Copy '+id;copy.setAttribute('aria-label',claude?'Copy the session UUID':'Copy the OpenCode session id');pressable(copy,()=>copyText(copy,id));
      refresh.type='button';refresh.onclick=event=>{event?.stopPropagation?.();void loadGlance(id);};
      // Phone: the whole conversation opens read-only in Chat; desktop: the row's ▤ icon opens it.
      const read=!sidebarOnly?element('span','· whole conversation: click ▤','glance-who'):
        claude?(who?.open?readChip(who.open,'Read conversation ›','glance-read'):null):
        readChip({backend:'opencode',id,title:who?.title || d?.title || id,label:who?.label || 'OpenCode',program:who?.program || null,
          kind:who?.kind || null,role:who?.role || null,ocRole:who?.ocRole || null,displayRole:who?.displayRole || null},'Read conversation ›','glance-read');
      foot.append(element('span',id,'glance-id'),copy,refresh);if(read)foot.append(read);box.append(foot);
      if(read && large)read.addEventListener('click',closeLargeGlance); // off to Chat: the sheet is done
      return box;
    }
    // @beacon[
    //   id=opc-pane@openLargeGlance,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Phone Programs only: an open glance's ⤢ Large shows that same glance (glanceBox, large) as a sheet over the whole frame, in large bright type with every message whole and the tool call's preview unclipped. It reads nothing itself: it repaints from the glance's own reads (loadGlance, pollGlances) and its row's latest busy/idle and halt line, only when what it shows changed, keeping the reading position (the newest end while there). Close, Read conversation › or closing the glance closes it.,
    // ]
    function openLargeGlance(id,who) {state.glanceLarge={id,who,shown:null};paintLargeGlance(true);}
    function closeLargeGlance() {state.glanceLarge=null;$('glance-large')?.remove();doc.removeEventListener?.('keydown',largeGlanceKey,true);}
    function largeGlanceKey(event) {if(event.key==='Escape' && state.glanceLarge){event.preventDefault?.();closeLargeGlance();}}
    function paintLargeGlance(opening=false) {
      const large=state.glanceLarge,g=large && state.glances.get(large.id);
      if(!large)return;
      if(!g){closeLargeGlance();return;}
      let sheet=$('glance-large');
      if(!sheet) {
        sheet=element('div',undefined,'glance-large');sheet.id='glance-large';sheet.setAttribute('role','dialog');sheet.setAttribute('aria-modal','true');
        const top=element('div',undefined,'glance-large-top'),title=element('div',undefined,'glance-large-title'),x=element('button','✕','glance-large-x');
        const body=element('div',undefined,'glance-large-body'),foot=element('div',undefined,'glance-large-foot'),close=element('button','Close','glance-large-close');
        title.id='glance-large-title';sheet.setAttribute('aria-labelledby',title.id);x.type=close.type='button';x.setAttribute('aria-label','Close the large glance');
        x.onclick=close.onclick=event=>{event?.stopPropagation?.();closeLargeGlance();};
        top.append(title,x);foot.append(close);sheet.append(top,body,foot);doc.body.append(sheet);
        doc.addEventListener?.('keydown',largeGlanceKey,true);
      }
      const shown=JSON.stringify([glanceShown(g),large.who?.activity || null,large.who?.title || null,large.who?.label || null,large.who?.halt || null]);
      if(!opening && shown===large.shown)return;
      large.shown=shown;
      const title=$('glance-large-title');text(title,(large.who?.label?large.who.label+' · ':'')+(large.who?.title || large.id));
      const body=sheet.querySelector('.glance-large-body'),atEnd=opening || body.scrollHeight-body.scrollTop-body.clientHeight<40,top=body.scrollTop;
      body.replaceChildren(glanceBox(large.id,large.who,true));
      body.scrollTop=atEnd?body.scrollHeight:top;
    }
    // The glance's tool call, either backend: the running one, else the latest; its name, the conversation row's own compact
    // preview (opcToolPreview) and its time as the row says it (opcToolReading.callDuration): the total for a finished
    // call, the time so far for one running now (no result yet while the session is busy), nothing when unknown.
    function glanceCall(c,busy,readAt=Date.now(),glanceId=null,activity=false) {
      const box=element('div',undefined,'glance-call'),running=c.open===true && busy;
      const start=Number.isFinite(c.time)?c.time*1000:NaN,end=running?Date.now():Number.isFinite(c.resultTime)?c.resultTime*1000:NaN;
      const took=(running?globalThis.opcToolReading?.elapsedText?.(start,end):globalThis.opcToolReading?.callDuration?.(start,end)) || '',error=c.status==='error';
      box.dataset.state=running?'running':c.open?'open':error?'error':'done';
      box.append(element('span',(running?'tool call running':'latest tool call')+(clock(c.time)?' · '+clock(c.time):''),'glance-who'));
      const bar=element('span',undefined,'glance-call-bar');bar.append(element('span',String(c.name || 'tool'),'glance-call-name'));
      const time=running?(took?took+' so far':''):c.open?'no result yet':[error?'error':null,took].filter(Boolean).join(' · ');
      if(time) {
        const label=element('span',time,'glance-call-time');
        if(running){label.dataset.start=String(start);label.dataset.readAt=String(readAt);if(glanceId)label.dataset.glanceId=glanceId;label.dataset.activity=String(activity);}
        bar.append(label);
      }
      box.append(bar);
      let preview='';try{preview=globalThis.opcToolPreview?.preview?.(c.previewData,c.name,{descriptor:true}) || '';}catch(_){preview='';}
      if(preview)box.append(element('span',preview,'glance-call-preview'));
      box.title=running?'Running now: '+(took?took+' so far, ':'')+'from the call to this read':c.open?'No result recorded yet':
        took?'Took '+took+': from the call to its stored result':'Its time is not recorded';
      return box;
    }
    function tickGlanceTimes(now=Date.now()) {
      for(const node of doc.querySelectorAll?.('.glance-call-time[data-start]') || []) {
        const g=state.glances.get(node.dataset.glanceId),a=node.dataset.activity==='true'?ocEvidence({id:node.dataset.glanceId}):null;
        const start=Number(node.dataset.start),at=a?.at ?? g?.readAt ?? Number(node.dataset.readAt),fresh=!(a?.error || g?.error) && Number.isFinite(at) && now-at<=OC_EVIDENCE_MS;
        text(node,fresh?(globalThis.opcToolReading?.elapsedText?.(start,now) || '')+' so far':'last observation stale');
      }
    }
    // The glance's "Open in CodeNomad" button and what became of the latest request for this session.
    function focusLine(id,d) {
      const row=state.oc.rows.find(r=>r.id===id),directory=d?.directory || row?.directory || null;
      const line=element('div',undefined,'glance-focus'),button=element('button','Open in CodeNomad','focus-open');button.type='button';
      const f=state.focus?.sessionId===id?state.focus:null,busy=!!f && !FOCUS_FINAL.includes(f.state);
      button.disabled=!directory || busy;
      button.title=directory?'Show this session in the CodeNomad page beside the pane: its workspace tab for '+directory+', then its row in the session list':'OpenCode did not say which folder this session runs in';
      button.onclick=event=>{event?.stopPropagation?.();void openInCodeNomad(id,{directory,title:d?.title || row?.title || null,parentId:d?.parentId || row?.parentId || null});};
      line.append(button);
      if(f){const status=element('span',focusText(f),'focus-status');status.dataset.state=f.state;if(f.missingTab)status.dataset.missingTab='true';line.append(status);}
      return line;
    }
    function focusText(f) {
      if(f.state==='posting')return 'asking CodeNomad …';
      if(f.state==='pending')return f.missingTab?(f.missingTab.message?'✗ '+f.missingTab.message:'Open the CodeNomad tab for '+f.directory+': this finishes by itself once it is open (waiting up to a minute)'):
        f.noPage?'No CodeNomad page is answering yet: is the CodeNomad tab open and the extension loaded? (still waiting)':'waiting for CodeNomad …';
      if(f.state==='claimed')return 'CodeNomad is switching to it …';
      if(f.state==='done')return '✓ shown in CodeNomad';
      return '✗ '+(f.outcome?.message || f.error || f.state);
    }
    // @beacon[
    //   id=opc-pane@openInCodeNomad,
    //   slice_labels=opc-pane,opc-codenomad-tools,
    //   kind=ast,
    //   comment=Open in CodeNomad, from a desktop glance or the OpenCode conversation header: posts one focus request (session id, folder, title) to the pane server, then follows it (pending → claimed → done / failed / expired; a missing workspace tab says which folder to open and waits) and shows its state in both places; never browses, targets or changes the held tool.,
    // ]
    async function openInCodeNomad(id,{directory,title=null,parentId=null}) {
      if(!directory)return;
      const nonce=globalThis.crypto?.randomUUID?.() || ('focus-'+Date.now()+'-'+Math.random().toString(36).slice(2));
      state.focus={sessionId:id,nonce,directory,state:'posting'};inventory();header();
      try {
        const data=await json('/api/focus-request',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({sessionId:id,directory,title:title?String(title).slice(0,400):null,parentId,nonce})});
        focusAccept(data,nonce);
      } catch(e) {if(state.focus?.nonce===nonce)state.focus={...state.focus,state:'failed',error:'the pane server refused: '+e.message};}
      state.focusNextPoll=Date.now()+FOCUS_POLL_MS;inventory();header();
    }
    function focusAccept(data,nonce) {
      const r=data?.request;
      if(!data || data.schemaVersion!==1 || !r || r.nonce!==nonce)throw new Error('the pane server no longer holds this request');
      if(state.focus?.nonce!==nonce)return false;
      const missingTab=r.missingTab && typeof r.missingTab==='object'?{message:typeof r.missingTab.message==='string'?r.missingTab.message:null}:null;
      const next={...state.focus,state:String(r.state),missingTab,noPage:r.noPage===true,outcome:r.outcome || null},changed=focusText(next)!==focusText(state.focus);
      state.focus=next;return changed;
    }
    async function focusPoll() {
      const f=state.focus;if(!f || state.focusBusy || f.state==='posting' || FOCUS_FINAL.includes(f.state))return;
      state.focusBusy=true;let changed=false;
      try {changed=focusAccept(await json('/api/focus-request'),f.nonce);}
      catch(e) {if(state.focus?.nonce===f.nonce){state.focus={...state.focus,state:'failed',error:e.message};changed=true;}}
      finally {state.focusBusy=false;state.focusNextPoll=Date.now()+FOCUS_POLL_MS;}
      if(changed){inventory();header();}
    }
    // An OpenCode row's turn times are read when the row is first drawn (one small server read, at most
    // in the viewport-only optional lane, cached per session) and kept while the row's own stamps (updated, idle, busy)
    // stand; a busy row re-reads after 10 s. The row's times parenthetical and its hover share them.
    const ocTurnSig=r=>[r.updatedAt,r.idleAt,r.busy===true].join('|');
    const OC_TURN_SLOTS=1,ocTurnWaiting=[];let ocTurnRunning=0;
    function ocTurnSlot(task) {
      return new Promise((resolve,reject)=>{
        const run=()=>{ocTurnRunning++;task().then(resolve,reject).finally(()=>{ocTurnRunning--;ocTurnWaiting.shift()?.();});};
        if(ocTurnRunning<OC_TURN_SLOTS)run();else ocTurnWaiting.push(run);
      });
    }
    function ocTurnLine(r) {
      const t=state.ocTurns.get(r.id);
      if(!t || t.sig!==ocTurnSig(r))return turnTimes(null,null,'unknown (turn times still being read)');
      if(t.error)return turnTimes(null,null,'unknown (OpenCode did not answer)');
      return turnTimes(t.data.firstAt,t.data.lastAt);
    }
    function ocTurns(r) {
      const t=state.ocTurns.get(r.id),sig=ocTurnSig(r);
      if(t?.loading)return t.loading;
      if(t && t.sig===sig && (t.error?Date.now()-t.at<30000:r.busy!==true || Date.now()-t.at<10000))return Promise.resolve();
      const loading=(async()=>{
        let next;
        try {
          const data=await ocTurnSlot(()=>json('/api/opencode/turns?'+new URLSearchParams({id:r.id})));
          if(!data || data.schemaVersion!==1 || data.backend!=='opencode' || data.id!==r.id)throw new Error('invalid OpenCode turn times');
          next=data.status==='complete'?{data,sig,at:Date.now()}:{error:data.error || 'unavailable',sig,at:Date.now()};
        } catch(e) {next={error:e.message,sig,at:Date.now()};}
        state.ocTurns.set(r.id,next);
      })();
      state.ocTurns.set(r.id,{...t,loading});
      return loading;
    }
    // ------------------------------------------------------------- telemetry (oc.sh telemetry) on tree rows
    // Each program (or freestanding quick-worker tree) with a viewport row reads its numbers through /api/telemetry:
    // again when its drawn rows' own stamps move, every 15 s while something in it is busy or waiting, 5 s
    // after "computing", 30 s after a failure. The server recomputes only when a session's records changed.
    const TELE_ACTIVE_MS=15000,TELE_MIN_MS=5000,TELE_RETRY_MS=30000,TELE_SIDS=40;
    function teleStamp(it) {
      const r=it.row;
      return it.id+'='+(it.backend==='claude'?[r.turnFacts?.lastAt,r.turnFacts?.status]:[r.updatedAt,r.idleAt,r.busy===true]).join(',');
    }
    // A drawn tree row (by its session id) joins its program's read, or its freestanding tree's.
    function teleWant(id,node) {
      const it=state.tree?.byId.get(id),wanted=state.teleWanted;
      if(!it || !wanted)return;
      let root=it;while(root.parent)root=root.parent;
      const key=it.home.forest?'f:'+root.id:'p:'+it.home.core;
      let w=wanted.get(key);
      if(!w){w={program:it.home.forest?null:it.home.core,sids:new Set(),stamps:new Set(),nodes:[],active:activityOf(it.home.forest?root.key:it.home.key).any};wanted.set(key,w);}
      w.sids.add(it.id);w.stamps.add(teleStamp(it));if(node)w.nodes.push(node);
    }
    function teleFlush() {
      const wanted=state.teleWanted,now=Date.now();state.teleWanted=null;
      for(const [key,w] of wanted || []) {
        const sig=[...w.stamps].sort().join('|'),r=state.teleReads.get(key);
        if(r?.loading || (r && now-r.at<(r.error?TELE_RETRY_MS:TELE_MIN_MS)))continue;
        if(r && !r.error && r.sig===sig && !(w.active && now-r.at>=TELE_ACTIVE_MS))continue;
        detailWant('tele:'+key,w.nodes,w.active,0,()=>teleRead(key,w,sig));
      }
      detailFlush();
    }
    // @beacon[
    //   id=opc-pane@sidebarDetails,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Two optional sidebar detail reads at most: visible pinned Managers qualify above the scroller, other rows inside its viewport. Active/newest work leads; queued collapsed/offscreen work is discarded on redraw. Turns, child discovery and telemetry share these slots; inventory/activity never wait for them.,
    // ]
    function detailFlush() {
      // Every queued read here is live (turns, child discovery, telemetry); 📦 History brings its own facts.
      if(state.archive || doc.hidden || doc.defaultView?.frameElement?.closest?.('[hidden]'))return;
      const onScreen=node=>{
        if(!node || node.isConnected===false)return false;
        if(typeof node.getBoundingClientRect!=='function')return true;
        const r=node.getBoundingClientRect(),scroll=node.closest?.('#sessions-pinned')?null:$('sessions-scroll')?.getBoundingClientRect?.();
        return r.bottom>Math.max(0,scroll?.top || 0) && r.top<Math.min(view?.innerHeight || 1000,scroll?.bottom || Infinity);
      };
      const pending=[...state.detailWanted].filter(([key,w])=>!state.detailRunning.has(key) && w.nodes.some(onScreen))
        .sort((a,b)=>Number(b[1].active)-Number(a[1].active) || b[1].recent-a[1].recent);
      while(state.detailRunning.size<2 && pending.length){
        const [key,w]=pending.shift();state.detailWanted.delete(key);state.detailRunning.add(key);
        Promise.resolve().then(w.read).catch(()=>{}).finally(()=>{state.detailRunning.delete(key);detailFlush();});
      }
    }
    function detailWant(key,nodes,active,recent,read) {state.detailWanted.set(key,{nodes:Array.isArray(nodes)?nodes:[nodes],active,recent:recent || 0,read});}
    async function claudeTurns(row) {
      const old=state.claudeTurns.get(row.uuid),now=Date.now();
      if(old?.loading || old && old.generation===row.generation && now-old.at<(old.error?30000:old.data?.status==='scanning'?5000:ended(row)?Infinity:10000))return;
      state.claudeTurns.set(row.uuid,{...old,loading:true});
      try {
        const data=await json('/api/claude/turns?'+new URLSearchParams({uuid:row.uuid,...(row.cwd?{cwd:row.cwd}:{})}));envelope(data);
        if(data.uuid!==row.uuid)throw new Error('invalid Claude turn facts');
        state.claudeTurns.set(row.uuid,{data:data.turnFacts,generation:row.generation,at:Date.now()});
        if(JSON.stringify(old?.data)!==JSON.stringify(data.turnFacts))inventory();
      } catch(e) {state.claudeTurns.set(row.uuid,{...old,generation:row.generation,loading:false,error:String(e.message || e),at:Date.now()});}
    }
    // ------------------------------------------------------------- unread counts on Manager rows
    // How many finished rounds of each visible Manager conversation are unread, by the Rounds pill's own rule and engine
    // (seen-latest.js unread over the conversation's lean outline, marks.js's peek of its round-reads shard). Display only:
    // nothing here changes a read state. Kept per conversation by its permanent key in a Rounds owner (rowRounds); see unreadOf.
    // D1: a live Manager conversation's row only (isManagerRow: never a worker, Conductor, seat, helper or subagent; an
    // OpenCode row as the program tree lists it, by its root Manager claim), named by its permanent session key.
    function unreadKey(row,oc=isOpenCode(row)) {
      if(!row || state.archive || archived(row))return null;
      const live=oc && !isOpenCode(row)?{...row,backend:'opencode'}:row;
      if(!isManagerRow(live))return null;
      if(oc)return /^ses_[A-Za-z0-9]{8,64}$/.test(row.id || '')?'opencode:'+row.id:null;
      const key=starKey(row);return key?key.slice('session:'.length):null;
    }
    // A conversation's last activity in seconds from the activity stamps the list already carries (a Claude row's host
    // activity or last turn, an OpenCode row's update or idle time; never its creation, which says nothing about later
    // rounds); null unknown.
    function unreadActivity(row,oc) {
      const stamps=oc?[row.updatedAt,row.idleAt]:[liveOf(row).last_activity_at,row.turnFacts?.lastAt];
      const known=stamps.filter(n=>typeof n==='number' && Number.isFinite(n) && n>0).map(n=>n>100000000000?n/1000:n);
      return known.length?Math.max(...known):null;
    }
    // What moves a conversation's rounds: its file (Claude: generation and epoch) and its activity.
    function unreadSig(row,oc) {
      return JSON.stringify(oc?[row.updatedAt,row.idleAt,row.busy===true]:[row.generation,row.fileEpoch,liveOf(row).last_activity_at,liveOf(row).state,row.turnFacts?.lastAt]);
    }
    // The page around the phone's Programs frame: the pill of the Manager conversation its Chat shows ({key, total}).
    function outerPill() {
      try{return sidebarOnly && view.parent!==view?view.parent?.opcPillUnread?.() || null:null;}catch(_){return null;}
    }
    // One Rounds owner in Programs mode per Manager row's count (conversation-rounds.js), by its permanent key; the
    // row object is refreshed on every count so a re-issued handle is read.
    const rowsRounds=new Map();
    function rowRounds(row,key,oc) {
      let entry=rowsRounds.get(key);
      if(!entry) {
        const make=globalThis.opcConversationRounds?.createConversationRounds;if(!make)return null;  // without the module a row counts nothing, as the viewer's owner is then null
        entry={row};
        const scopeOf=()=>oc?null:(entry.row.scopes || []).find(s=>s.label==='main');
        entry.owner=make({
          descriptor:()=>({key:[key,'live','main'],projection:descriptorOf(oc?{...entry.row,backend:'opencode'}:entry.row),archive:null,manager:true}),
          marks:()=>globalThis.opcMarks?.kind?.('round-reads') || null,
          host:{readPage:async({fromSeq,fileEpoch,lean})=>{
            const r=entry.row,scope=scopeOf();
            if(!oc && (!ref(r.sessionRef) || !ref(scope?.scopeRef)))throw new Error('no conversation handle');
            const q=oc?new URLSearchParams({id:r.id}):new URLSearchParams({sessionRef:r.sessionRef,scopeRef:scope.scopeRef});
            if(fileEpoch)q.set('fileEpoch',fileEpoch);q.set('fromSeq',String(fromSeq));if(lean)q.set('lean','1');
            const data=await json((oc?'/api/opencode/events?':'/api/claude/events?')+q);envelope(data,oc?'opencode':hostBackend(r));return data;},
            validPage:(data,epoch)=>Array.isArray(data?.events) && (!epoch || data.fileEpoch===epoch) && (oc || data.sessionRef===entry.row.sessionRef && data.scopeRef===scopeOf()?.scopeRef),
            changed:()=>inventory()}});
        rowsRounds.set(key,entry);
      }
      entry.row=row;return entry.owner;
    }
    // @beacon[
    //   id=opc-pane@unreadOf,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=A Manager row's unread count (desktop sidebar and the phone's Programs alike; null = not known yet, 0 = none): the conversation on screen takes its own Rounds pill's total once that is complete (desktop state.pillUnread; the phone's Chat through opcPillUnread only while this row's own count is not complete); any other one its Rounds owner's total in Programs mode (rowRounds), recounted through the sidebar's detail slots when the owner says a count is due. Display only.,
    // ]
    function unreadOf(row,key,oc,nodes,active) {
      if(!key)return null;
      if(!sidebarOnly && state.pillUnread?.key===key && isSelected(row))return state.pillUnread.total;
      const owner=rowRounds(row,key,oc);if(!owner)return null;
      const total=owner.total(),sig=unreadSig(row,oc);
      // The phone Chat's pill is taken only while this row's own count is not complete: it carries no completeness.
      if(!total.complete){const outer=outerPill();if(outer?.key===key && Number.isSafeInteger(outer.total))return outer.total;}
      if(owner.due({sig}))detailWant('unread:'+key,nodes,active,unreadActivity(row,oc) ?? row.createdAt ?? 0,()=>unreadRead(row,key,oc,sig));
      return total.unread;
    }
    // @beacon[
    //   id=opc-pane@unreadRead,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=One Manager row's count: its Rounds owner's refresh (conversation-rounds.js: the round-reads peek, the zero shortcut, the whole outline with no page cap, the shared engine's unread).,
    // ]
    async function unreadRead(row,key,oc,sig) { return rowRounds(row,key,oc)?.refresh({sig,activity:unreadActivity(row,oc),epoch:oc?null:row.fileEpoch || null}); }
    // A Manager row's count beside its name: red, hidden at 0 and while not known yet.
    function unreadBadge(count) {
      if(!Number.isSafeInteger(count) || count<=0)return null;
      const badge=element('span',String(count),'unread-count');
      badge.title=count+(count===1?' finished round':' finished rounds')+' unread in this conversation (its Rounds pill counts the same; marking reads changes it, opening does not)';
      badge.setAttribute('aria-label',count+' unread');
      return badge;
    }
    function sidebarFreshness() {
      const node=$('sessions-freshness');if(!node)return;
      const h=state.archive;
      if(h) {
        // 📦 History's own quiet line (an empty archive says so here): what is loaded, never live activity.
        const total=h.total?.units,swept=h.lastSweepAt?clock(h.lastSweepAt):null;
        node.textContent=h.error?'📦 History unavailable: '+h.error+' · ⟳ reads it again':h.status==='empty'?'📦 History is empty: nothing has been archived yet':
          !h.status?'📦 History · loading…':'📦 History · '+h.units.length+(Number.isSafeInteger(total)?' of '+total:'')+' units, newest first'+
          (h.more?' · Show more loads older ones':' · the whole archive')+(swept?' · last archived '+swept:'');
        node.title='📦 History: every archived conversation, read from the archive only; nothing live is read while it is shown. Another view returns to the live list.';
        return;
      }
      const oc=state.ocActivity,host=state.hostActivityAt;
      const ocFresh=!!oc && !oc.error && Date.now()-oc.observedAt<=OC_EVIDENCE_MS;
      const hostFresh=!!host && !state.hostActivityFailure && Date.now()-host<=OC_EVIDENCE_MS;
      const text=hostFresh && ocFresh?'Current activity checked'+(state.inventoryBusy?' · session list loading':''):
        'Updating current activity… '+[!hostFresh?'Claude Code / Neon':null,!ocFresh?'OpenCode':null].filter(Boolean).join(' · ')+
        (state.hostActivityFailure || oc?.error?' (unavailable; retrying)':'');
      node.textContent=text;node.title='Running marks require an activity observation less than 15 seconds old. Session history and telemetry load separately, only visible row details are read.';
      const signature=[hostFresh,ocFresh].join('|');
      if(state.freshnessSignature!==signature){state.freshnessSignature=signature;inventory();}
    }
    // @beacon[
    //   id=opc-pane@teleRead,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One /api/telemetry read (a program, or one freestanding tree's sessions): keeps each session's entry (oc_telemetry's row texts per job segment, flags, notes, live) and redraws only when one changed; "computing" asks again in 5 s, a failure in 30 s and keeps the rows' last numbers. When the open conversation's own entry changed it repaints the ribbon's context gauge (contextGauge).,
    // ]
    async function teleRead(key,w,sig) {
      state.teleReads.set(key,{...state.teleReads.get(key),loading:true});
      const query=w.program?new URLSearchParams({program:w.program}):new URLSearchParams([...w.sids].slice(0,TELE_SIDS).map(sid=>['sid',sid]));
      let next,changed=false,contextChanged=false;
      try {
        const data=await json('/api/telemetry?'+query);
        if(!data || data.schemaVersion!==1 || data.backend!=='telemetry' || !data.sessions || typeof data.sessions!=='object')throw new Error('invalid telemetry answer');
        if(data.status==='unavailable')throw new Error(data.error || 'unavailable');
        for(const [sid,entry] of Object.entries(data.sessions))
          if(entry && Array.isArray(entry.segments) && JSON.stringify(state.tele.get(sid))!==JSON.stringify(entry)){state.tele.set(sid,entry);changed=true;if(sid===state.session?.id)contextChanged=true;}
        next={sig:data.status==='complete'?sig:null,at:Date.now()};
      } catch(e) {next={sig,error:String(e.message || e).slice(0,200),at:Date.now()};}
      state.teleReads.set(key,next);
      if(changed)inventory();
      if(contextChanged)contextGauge();
    }
    const ROLE_TITLE=role=>String(role).toLowerCase().replace(/^./,c=>c.toUpperCase());
    // A phase line's legend, per backend. The OpenCode (GPT) text is unchanged; a Claude run's line comes from its host's
    // own stream records, so its labels are the host's honest clocks, and the last sentence names what may be a bound.
    const STREAM_LEGEND_GPT='GPT · each run\'s second line = minutes and shares of wall time (oc.sh telemetry --phases over that run alone): wait = for the first output · think = thinking · write = writing tool calls · tools = own tool execution · helpers = blocking seat waits + idle gaps tied to a helper-wait completion · idle = unmatched gaps · other = inside-step text, tails and unknown time (idle/other shown from 5%). Active shares below exclude helpers and idle; concurrent own work is never helper idle.';
    const STREAM_LEGEND_CLAUDE='Claude · each run\'s second line = minutes and shares of wall time from the host\'s retained stream records over that run alone: wait = the successful attempt\'s first output (retries separate) · think = the native thinking window (a thinking block\'s open to close, narration excluded: a span, not pure compute) · write = observed tool-block start to input stop (a buffered burst can hide earlier generation) · tools = tool dispatch to result, not tool-body-only · helpers = blocking seat waits + idle gaps tied to a successful native task/run completion · idle = unmatched gaps · other = inside-step text, tails and unknown time (idle/other shown from 5%). Active shares below exclude helpers and idle; concurrent own work is never helper idle. The long form names buffering, missing clocks and native-versus-arrival clock disagreements; a run with no host stream recording says so in place of the line. Resume generations have separate phase lines.';
    const STREAM_TOOLS_NOTE='Tools split: tests = blocking executed test-runner time; refresh = blocking map refreshes and their job-status calls; other = other tool elapsed time. Tests + refresh + other equals the tools union (overlap disclosed), not CPU time. Tests in background and refreshes in background are separate concurrent clocks, not blocking cost. A later explicit wait/poll on that job moves just its waited interval into blocking tools. Mixed test/work shells stay other tools and are flagged; refresh/work mixtures do too. Unmatched/unfinished background runs are never extrapolated. Helper suites count on the helper, not again on its parent.';
    const teleStreams=seg=>Array.isArray(seg.stream?.runs)&&seg.stream.runs.length?seg.stream.runs:seg.stream?[seg.stream]:[];
    function teleText(entry,live) {
      const lines=['Telemetry · oc.sh telemetry --sid '+entry.sid+' (--full for message indexes) · context in KT (kilo-tokens)'+
        (live?'\nso far: running now, or active in the last 15 minutes; these numbers can still grow':'')];
      const resumed=entry.segments.some(seg=>seg.kind==='follow_up')?' · a follow-up\'s carried = the context it already held when it arrived, src@ = at its first source read':'';
      lines.push(entry.phases?(entry.unit?entry.unit+' · ':'')+'implementer · start-up = context at the first source read · edit@ = at the first edit · report@ = at the first own-socket write after the last edit · end = at the last response'+resumed+' · minutes = loading/recon/implementation/finalization · ⚑ = review flags (listed below)':
        (entry.role==='unknown'?'No role named in its records':ROLE_TITLE(entry.role))+': phases are not classified for this role yet; context at its first and last response and the wall clock only');
      if(entry.streamPhases)lines.push(entry.backend==='claude'?STREAM_LEGEND_CLAUDE:entry.role==='HELPER'?STREAM_LEGEND_GPT.replace(/^GPT/,'OpenCode helper'):STREAM_LEGEND_GPT);
      if(entry.streamPhases)lines.push(STREAM_TOOLS_NOTE);
      for(const seg of entry.segments){
        if(seg.line)lines.push(seg.line);
        // A run the agent compacted (oc_telemetry basic_records: compactions, peakTokens) says what the row's ⚡ stands for.
        if(Number.isSafeInteger(seg.compactions) && seg.compactions>0 && Number.isSafeInteger(seg.endTokens))
          lines.push('  · ⚡ '+(Number.isSafeInteger(seg.peakTokens) && Number.isSafeInteger(seg.startTokens) && seg.peakTokens>seg.startTokens
            ? 'peak '+tokenCount(seg.peakTokens)+' tokens before '+seg.compactions+' native compaction'+(seg.compactions===1?'':'s')+' · '+tokenCount(seg.endTokens)+' after'
            : seg.compactions+' native compaction'+(seg.compactions===1?'':'s')+' before this run\'s first recorded response · '+tokenCount(seg.endTokens)+' after'));
        for(const stream of teleStreams(seg))if(stream.full)lines.push('  '+stream.full);for(const f of seg.flags || [])lines.push('  ⚑ '+f);for(const n of seg.notes || [])lines.push('  · '+n);}
      return lines.join('\n');
    }
    // @beacon[
    //   id=opc-pane@teleSpan,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Shared gray telemetry grid: context moments per job plus GPT/Claude phase lines (native resume generations separately), with tests/other tools, helper waits and honest recording-unavailable lines. Phase chips wrap from the moments' column; hover/tap preserves each exact run's active shares, clock/buffering/mixed-work flags, CLI command, and a compacted run's peak, compaction count and the context after it.,
    // ]
    function teleSpan(sid,busy) {
      const entry=state.tele.get(sid),segs=Array.isArray(entry?.segments)?entry.segments:[];
      const block=element('span',undefined,'session-tele');let live=false,cols=0;
      segs.forEach((seg,n)=>{
        const text=[seg?.short,seg?.full].find(t=>typeof t==='string' && t);
        if(!text)return;
        const now=n===segs.length-1 && (seg.live===true || busy),resumed=seg.kind==='follow_up';live=live || now;
        const run=element('span',undefined,'tele-run'+(resumed?' tele-resumed':''));run.dataset.run=String(seg.segment ?? n);
        // Cells: the mark, each moment, each arrow and the ⚑, one grid column each across the row's runs. A moment and the
        // arrow (or ⚑) after it are one unit, so a row too narrow for the grid wraps between moments (teleFit).
        const flag=/^(.*?)( ⚑\d+)$/.exec(text),moments=(flag?flag[1]:text).split(' → '),body=element('span',undefined,'tele-body');
        run.append(element('span',(resumed?'↪️':'▶️')+' ','tele-mark'),body);
        moments.forEach((moment,i)=>{
          const unit=element('span',undefined,'tele-unit');unit.append(element('span',moment,'tele-cell'));
          if(i<moments.length-1)unit.append(element('span',' → ','tele-arrow'));else if(flag)unit.append(element('span',flag[2],'tele-flag'));
          body.append(unit);
        });
        if(now){const unit=element('span',undefined,'tele-unit');unit.append(element('span',' so far','tele-tail'));body.append(unit);}
        cols=Math.max(cols,2*moments.length+(flag?1:0));
        block.append(run);
        // A GPT or Claude run's phase line (oc_telemetry pane_stream_phases) under its own line, from the moments'
        // column to the row's end; it wraps between its parts, never inside one.
        for(const stream of teleStreams(seg))if(typeof stream.line==='string' && stream.line) {
          const phases=element('span',undefined,'tele-phases');phases.dataset.run=run.dataset.run;
          if(stream.available===false)phases.dataset.available='false';
          if(stream.generation!=null)phases.dataset.generation=String(stream.generation);
          stream.line.split(' · ').forEach((part,i)=>{if(i)phases.append(element('span',' · ','tele-sep'));phases.append(element('span',part,'tele-phase'));});
          block.append(phases);
        }
      });
      if(!block.children.length)return null;
      block.style.setProperty('--tele-cols',String(cols));
      block.title=teleText(entry,live);
      if(sidebarOnly){
        block.setAttribute('aria-expanded',String(state.teleOpen.has(sid)));
        pressable(block,()=>{if(state.teleOpen.has(sid))state.teleOpen.delete(sid);else state.teleOpen.add(sid);inventory();});
      }
      return block;
    }
    // @beacon[
    //   id=opc-pane@teleFit,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Fits each drawn row's telemetry grid (teleSpan) to its row: a grid wider than the row wraps instead (tele-wrap: each run's moments flow onto the lines they need, between moments, every cell keeping its grid column's width, so the runs still line up), and goes back to the grid once the row is wide enough (a GPT or Claude run's phase line is indented by the mark column's width). Reads, then writes; run on every list redraw before the reading position is restored, and when the list's width changes; a list not laid out (the phone's hidden Programs frame) is fitted on its first frame on screen (an animation frame, or the width observer).,
    // ]
    function teleFit(retry=false) {
      // A list not laid out (the phone's Programs frame hidden behind Chat) cannot be measured. It is fitted on its first
      // frame on screen: by an animation frame where the browser holds a hidden frame's back until it shows, else by the
      // width observer (wire), which saw the list at zero width and sees it come back.
      const scroller=$('sessions-scroll');
      if(scroller && !scroller.clientWidth) {
        if(!retry && !state.teleRetry && typeof view?.requestAnimationFrame==='function'){state.teleRetry=true;view.requestAnimationFrame(()=>{state.teleRetry=false;teleFit(true);});}
        return;
      }
      const blocks=[],changes=[],leaves=run=>[...run.querySelectorAll('.tele-mark,.tele-cell,.tele-arrow,.tele-flag')];
      for(const box of [$('sessions-pinned'),$('sessions-list')])if(box?.querySelectorAll)blocks.push(...box.querySelectorAll('.session-tele'));
      for(const block of blocks) {
        const room=block.clientWidth;if(!room)continue;
        if(block.classList.contains('tele-wrap')){if(Number(block.dataset.gridWidth)<=room)changes.push({block});continue;}
        if(block.scrollWidth<=room)continue;
        const widest=[...block.children].map(leaves).reduce((a,b)=>b.length>a.length?b:a,[]);
        changes.push({block,grid:block.scrollWidth,widths:widest.map(n=>n.getBoundingClientRect().width)});
      }
      for(const {block,grid,widths} of changes) {
        block.classList.toggle('tele-wrap',!!widths);
        if(widths)block.dataset.gridWidth=String(grid);else delete block.dataset.gridWidth;
        for(const run of block.children)leaves(run).forEach((n,i)=>{n.style.minWidth=widths?.[i]?widths[i]+'px':'';});
        // A GPT or Claude run's phase line starts where the moments do: past the mark column's width.
        for(const phases of block.querySelectorAll('.tele-phases'))phases.style.paddingLeft=widths?.[0]?widths[0]+'px':'';
      }
    }
    // The plain-words key to the rows' telemetry, in each page's "list info" block (desktop sidebar and phone Programs).
    // A paragraph is a string or a list of runs; a run is a string or [tag, text] (b, code).
    const TELE_KEY=[
      ['h','Key to the telemetry data'],
      ['p','The gray lines under each session\'s times show how much the agent was holding in its memory (its context) at four moments of its job, in thousands of tokens (KT), and how long each stretch took.'],
      ['p',[['b','Each run gets its own line'],', oldest first, opened by a mark: ▶️ the agent\'s first run, ↪️ each follow-up message that resumed it (one more line per follow-up): the four moments of that run alone, its first bracket the time from the follow-up\'s arrival to its first read of the code. The numbers line up in columns from line to line, and ',['b','so far'],' ends the line of a run still going.']],
      ['h','The four numbers, in order:'],
      ['ol',[['Start-up:',' the context when the agent first read source code. Everything before this was loading: its instructions, the job and its materials.'],
        ['First edit:',' the context when it first changed the code (or, for a writing job, the page it is producing).'],
        ['Report:',' the context when it started writing its report, after its last edit.'],
        ['End:',' the context at its last reply.']]],
      ['p',[['b','The minutes in brackets'],' belong to the stretch that ends at that column\'s moment, always in the same column: the first is loading, the second reading the code, the third making the changes, the fourth writing the report. A 0 means under half a minute.']],
      ['p',[['b','A dash'],' means that moment hasn\'t happened yet (or never did).']],
      ['p',[['b','Parentheses around a whole cell'],' mean that stretch is still running: the agent is in it right now, and the cell shows its context so far and its minutes so far, both still growing. For example ',['code','343 (0) → 376 (3) → (419 KT, 8 min) → —'],': the agent has been making changes for 8 minutes, is at 419 KT, and hasn\'t started its report.']],
      ['p',[['b','A finished run'],' whose agent never edited (or never reported) keeps that stretch\'s minutes beside the dash in its own column: ',['code','62 (0) → — (11 min) → — → 186 KT'],'.']],
      ['p',[['b','⚑ and a number:'],' how many of these moments were placed by a best guess rather than read straight off a clear step. Tap the line (phone) or point at it (computer) to see which, and why.']],
      ['p',[['b','The long form'],' (in that same tap or pointer view) says the same thing with labels: ',['code','start-up 50.3 KT · edit@57.2 KT · report@427 KT · end 481 KT · 0/0/96/14 min'],'. Its minutes come as one group, in order: loading, reading the code, making the changes, writing the report; a dash there means that stretch never began, and the one before it ran on.']],
      ['p',[['b','GPT sessions'],' have a second line under each run: minutes and shares of ',['b','wall time'],', e.g. ',['code','wall · wait 2.4m 7% · think 1.6m 5% · write 2.5m 8% · tools 1.4m 4% · helpers 24m 75%'],'. ',['b','wait'],' is waiting for the model\'s first output, ',['b','think'],' its thinking, ',['b','write'],' writing its tool calls, ',['b','tools'],' its own tools running. ',['b','helpers'],' separates blocking seat waits and idle gaps tied by shell ID to a successful background seat-wait completion; concurrent own work is never helper idle. ',['b','idle'],' (unmatched gaps) and ',['b','other'],' (inside-step text, tails, unknown time) appear from 5%. Hover/tap adds shares of ',['b','active time'],' (wall minus helpers and idle, including inside-step other), the blocking/background split and the exact ',['code','oc.sh telemetry --sid … --phases'],' command. Mixed wait/work shells cannot be split and remain tools with a flag; missing completion receipts stay idle. Running steps are not extrapolated.']],
      ['p',[['b','Claude sessions'],' have the same second line, measured from retained host streams: ',['b','wait'],' is the successful attempt\'s first output, with retries separate; ',['b','think window'],' is the native thinking-block interval, excluding witnessed narration, not pure compute; ',['b','write stream'],' is observed tool-block start to input stop (buffering can hide earlier generation); ',['b','tools elapsed'],' is dispatch to result, not tool-body-only. Resume generations have separate lines. Missing host recordings show ',['code','phases unavailable · no host stream recording'],'. Hover/tap names native/arrival clock disagreements and other ambiguities.']],
      ['p',[['b','Tests and other tools'],': ',STREAM_TOOLS_NOTE]],
      ['p',[['b','Other roles'],' (Conductors, recons, helpers, auditors) show ',['code','context A → B KT · N min'],' on each run\'s context line. Their worker job-context phases are not classified; supported GPT/Claude and OpenCode-helper stream timing is the second line. A fork starts at its own launch message: A includes the base material it inherited, but its minutes and growth exclude the base\'s work.']],
      ['p',[['b','A peak in that line'],' (',['code','context 36.5 → peak 509 ⚡ → 121 KT · 18 min'],'): the context rose to the peak before it came down to the last figure. ',['b','⚡'],' marks a compaction the agent itself recorded (Gemini 4 Neon\'s does this near 512 KT, whatever window it reports), so the last figure is what remained afterwards and is no measure of how full the run was; without ⚡ the drop was seen but no compaction was recorded. The tap or pointer view gives the peak, the count and the context after it.']]];
    function teleKey() {
      const box=$('telemetry-key');if(!box || box.children?.length)return;
      const runs=(node,parts)=>{for(const part of typeof parts==='string'?[parts]:parts)node.append(typeof part==='string'?element('span',part):element(part[0],part[1]));return node;};
      for(const [kind,body] of TELE_KEY) {
        if(kind==='ol'){const list=element('ol');for(const [term,text] of body)list.append(runs(element('li'),[['b',term],text]));box.append(list);}
        else box.append(runs(element(kind==='h'?'h4':'p'),body));
      }
    }
    // Phone: the whole account under the row, opened by a tap on its telemetry.
    function teleDetail(sid,busy) {
      const entry=state.tele.get(sid);
      if(!sidebarOnly || !entry || !state.teleOpen.has(sid))return null;
      return element('div',teleText(entry,entry.segments.at(-1)?.live===true || busy),'tele-detail');
    }
    // A tree row's yellow ▸ children/descendants at the right end of its name line, just left of its controls: display only
    // (the row click opens them; on a desktop Manager, its ▸ chip), left out of ⧉'s copy; a row with nothing under it shows none.
    function kidsMark(it) {
      if(!it?.children.length)return null;
      const all=subtree(it).length-1,mark=element('span',undefined,'session-kids');
      mark.append(element('span','▸','kids-arrow'),element('span',it.children.length+'/'+all,'kids-count'));
      mark.title=it.children.length+' session'+(it.children.length===1?'':'s')+' directly under it · '+all+' in all beneath it';mark.setAttribute('aria-label',mark.title);
      return mark;
    }
    // A desktop Manager row's own tooltip line, on both backends.
    function managerClickHow(history,children) {
      return 'Click to open this conversation'+(history?' (read-only).':' and select the validated Manager for Send/Refine.')+(children?' ▸ at the right opens or closes its children.':'')+' 💬 opens a quick glance under this row.';
    }
    // @beacon[
    //   id=opc-pane@ocItem,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Shared desktop/phone OpenCode rows show owned-shell waiting and background doorbells separately from busy foreground waits and inferred ancestor waits; source failures stay unknown. A root Manager's row shows its unread rounds after its name (unreadOf); a worker's launch row is the line under its name (launchLine). A session note sits under the row. On desktop a row click folds its children and ▤ opens the conversation, reversed on a Manager entry alone (History's read-only copy included): its click takes ▤'s path and ▸ on the rail folds. Existing inline counts stars menus conversation icons History and detail lanes remain intact.,
    // ]
    function ocItem(it,crumb=null,treeHidden=false,tap=null,under=null) {
      const r=it.row,roleName=nodeRole(it),open=state.glances.has(r.id),entry=activityOf(it.key),fact=ocEvidence(r),blocking=blockingWaits(r),background=waitsOf(r),waits=[...blocking,...background];
      const item=element('div',undefined,'session-item oc-item');item.classList.toggle('active',entry.own==='busy');item.classList.toggle('glancing',open);
      const button=element('button',undefined,'session-open');button.type='button';button.dataset.anchor=it.key;
      const shellLines=background.map(wait=>wait.recogniser?waitDescription(wait):
        (globalThis.opcToolPreview?.preview(wait.task.tool_input,'shell') || 'running shell (command not recorded)')+
        ' · since '+(clock(wait.task.started_at) || 'not recorded'));
      const waitText=[blocking.length?blocking.map(waitDescription).join('\n'):null,
        background.length?'Waiting on '+background.length+' running shell'+(background.length===1?'':'s')+' (waiting, not blocked). Shell completion notifies its owner; a remote job is observed only through that shell.\n'+shellLines.join('\n'):null,
        entry.inferred?'Waiting (best effort): '+OC_WAITING_NOTE:null].filter(Boolean).join('\n') || null;
      const recognised=background[0]?.recogniser,backgroundFlag=recognised && background.every(w=>w.recogniser===recognised)?recognised.flag:'waiting';
      item.classList.toggle('reveal-flash',flashing(it.key));
      const line=nameLine(roleName,handleName(nodeName(it),treeHandle(it)),waitText,blocking.length?(blocking.some(w=>w.recogniser.kind==='doorbell')?'🔔 Waiting on helper':'🗺️ Map refresh'):backgroundFlag,under);
      // A root OpenCode Manager's unread rounds right after its name (unreadOf; hidden at 0).
      const unread=unreadBadge(unreadOf(r,unreadKey(r,true),true,button,entry.any));if(unread)line.querySelector('.name-text')?.after(unread);
      const badge=rollupBadge(entry,{treeHidden,agentsHidden:false});if(badge)line.append(badge);button.append(line);
      const launch=launchLine(r.launchRow,roleName);if(launch)button.append(launch); // the role line, right under the name
      item.classList.toggle('in-active-program',!!crumb && it.home.active===true);
      const meta=element('span',undefined,'session-meta');
      // A freestanding row has no program row above it to name its Manager Session, so it names it itself.
      const forManager=it.home.forest && typeof r.managerSession==='string'?'for Manager-Session-'+r.managerSession:null;
      const status=fact.busy===null?(state.oc.stale?'OpenCode unavailable (last known) · ':'')+'activity unknown (last observation stale/unavailable)':
        entry.own==='busy'?'busy':entry.own==='waiting'?'waiting':fact.shellError?'activity unknown (shell activity unavailable)':'idle';
      const statusNode=element('span',' '+[status,fact.toolStatus==='unavailable'?'running tool details unavailable':null,r.outcome,shortModel(r.model),dollars(r.cost),forManager,roleName==='manager'?'Manager · select to Send':null].filter(Boolean).join(' · '),'meta-status');
      statusNode.title=[fact.at?'Busy/idle observed '+clock(fact.at/1000):'Busy/idle from the session inventory',fact.error,
        fact.shellAt?'Owned shells observed '+clock(fact.shellAt/1000):null,fact.shellError,
        state.oc.stale?'Session names/metadata are last known; inventory unavailable':null].filter(Boolean).join('\n');
      meta.append(backendChip('opencode'),statusNode);
      const liveMark=!crumb && it.home.forest && !it.parent?alsoLive('session:opencode:'+r.id):null;if(liveMark)meta.append(liveMark);
      // Its own first and latest turn last on the line, once read (the same read as the hover); its telemetry under it.
      teleWant(r.id,button);
      const tele=teleSpan(r.id,entry.own!=='quiet');
      let shown=null;
      const showTimes=()=>{
        const reading=button.isConnected?listAnchor():null;
        const t=state.ocTurns.get(r.id),d=t && t.sig===ocTurnSig(r) && !t.error?t.data:null;
        const times=d?rowTimes(d.firstAt,d.lastAt,ocTurnLine(r)):null;
        for(const node of shown || [])node.remove();
        shown=times?[element('span',' '),times]:null;
        meta.classList.toggle('meta-times',!!times);for(const node of shown || [])meta.append(node);
        if(reading){restoreList(reading);rememberList();}
      };
      showTimes();
      button.append(meta);
      if(tele)button.append(tele);
      if(it.note)button.append(element('span',it.note,'session-note'));
      if(crumb)button.append(element('span',crumb,'session-crumb'));
      // Only a Manager entry reverses the desktop click: never its forks, workers or subagents.
      const managerClick=!sidebarOnly && roleName==='manager' && !r.parentId;
      const how=sidebarOnly?(tap?'Tap to open or close the sessions it started; 💬 opens a glance.':'Tap for a glance under this row; its Read conversation › opens the whole conversation in Chat.'):
        managerClick?managerClickHow(archived(r),!!tap):
        'Click to open or close its immediate children (no action if it has none). ▤ opens its conversation'+(roleName==='manager'?' and selects the validated Manager for Send/Refine':' (view only)')+'; 💬 opens a quick glance under this row.';
      const title=()=>[ocTurnLine(r),r.title,r.id,'OpenCode · '+(r.agent || 'agent unknown')+(r.model?' · '+r.model:''),it.note,how].filter(Boolean).join('\n');
      button.title=title();
      const hover=()=>{detailWant('turn:'+r.id,button,entry.any,r.updatedAt || r.createdAt,()=>ocTurns(r).then(()=>{button.title=title();showTimes();}));detailFlush();};
      button.onpointerenter=hover;button.onfocus=hover;
      detailWant('turn:'+r.id,button,entry.any,r.updatedAt || r.createdAt,()=>ocTurns(r).then(()=>{button.title=title();showTimes();}));
      const actions=element('span',undefined,'session-actions'),copy=element('span','⧉','session-copy');
      copy.title=(sidebarOnly?'Copy session ID ':'Copy session summary · ')+r.id;copy.setAttribute('aria-label',sidebarOnly?'Copy session ID':'Copy session summary');
      pressable(copy,()=>copyText(copy,sidebarOnly?r.id:sessionSummary(r.id,line,meta,tele)));actions.append(copy);
      const glanceChip=()=>{
        const chip=element('span','💬','oc-glance-chip');chip.title=(open?'Close':'Open')+' a glance at this OpenCode session';
        chip.setAttribute('aria-label',chip.title);chip.setAttribute('aria-expanded',String(open));pressable(chip,()=>void toggleGlance(r.id));return chip;
      };
      if(sidebarOnly) {
        // Phone: a row tap is a glance (or its tree, below); the glance's Read conversation › opens it in Chat.
        button.setAttribute('aria-expanded',String(open));
        button.onclick=()=>void toggleGlance(r.id);
        item.append(button);
        // Phone: a row with sessions under it opens or closes them; its glance moves to a small chip.
        if(tap){button.onclick=tap.toggle;button.setAttribute('aria-expanded',String(tap.open));}
        actions.append(readChip({backend:'opencode',id:r.id,title:r.title || r.id,label:ROLE_BADGE[roleName] || 'OpenCode',program:sessionProgram(r),
          kind:r.kind || null,role:typeof r.role==='string'?r.role:null,ocRole:roleName || null}));
      } else {
        // Desktop: row = children, ▤ = conversation/validated Manager target, 💬 = glance. A Manager entry: row = ▤, ▸ = children.
        const selected=ocSelected(r.id),openConversation=()=>{showPane('conversation');void openOpenCode(r);};item.classList.toggle('selected',selected);
        if(tap && !managerClick)button.setAttribute('aria-expanded',String(tap.open));
        button.onclick=managerClick?()=>deliberateOpen(openConversation):()=>tap?.toggle();
        actions.append(conversationChip(openConversation,selected,roleName==='manager'));
        item.append(button);
      }
      actions.append(glanceChip());if(tap)sessionFoldControls(actions,tap.open,tap.fold,tap.expand);
      const pin=!crumb && it.home.forest && !it.parent?showcaseButton('session:opencode:'+r.id):null;if(pin)actions.append(pin);
      const star=sessionStar(line,'session:opencode:'+r.id,item);if(star)actions.append(star);
      const noteTitle=shortTitle(r.title) || r.title || r.id,noteEdit=/^ses_[A-Za-z0-9]+$/.test(r.id || '')?noteButton('session:opencode:'+r.id,noteTitle):null;if(noteEdit)actions.append(noteEdit);
      sessionActions(actions);if(managerClick && tap)actions.append(managerFoldChip(tap.open,tap.toggle));item.append(actions);
      const note=noteBlock('session:opencode:'+r.id,it.key,noteTitle);if(note)item.append(note);
      const links=waitLinks(waits);if(links)item.append(links);
      const detail=teleDetail(r.id,entry.own!=='quiet');if(detail){detail.dataset.anchor=it.key+':tele';item.append(detail);}
      if(open){const glance=glanceBox(r.id,{title:shortTitle(r.title) || r.title || r.id,label:ROLE_BADGE[roleName] || 'OpenCode',program:sessionProgram(r),
        kind:r.kind || null,role:typeof r.role==='string'?r.role:null,ocRole:roleName || null});glance.dataset.anchor=it.key+':glance';item.append(glance);}
      return item;
    }
    // ------------------------------------------------------------- the list's reading position
    // Every redraw replaces the whole list, which leaves the browser's own scroll anchoring nothing to hold
    // (and iOS WebKit, Chrome on iOS included, has none), so the list keeps its own: rows carry data-anchor
    // keys that survive redraws and section moves. Prefer rows whose starts are readable BELOW the sticky
    // program header: an earlier partly covered row can grow at its bottom and push the row being read
    // away without moving its own top. Partial rows remain fallbacks, not the first anchor. A stuck
    // program head itself is never passive; a deliberate tap still anchors it under the finger.
    const LIST_ANCHORS=6,LIST_SETTLE_MS=300,LIST_HOLD_MS=6000,LIST_SELECTED_HOLD_MS=60000;
    function anchorBox(node) { return node.classList.contains('program-head')?node.parentNode:node; }
    // @beacon[
    //   id=opc-pane@listAnchor,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Explicit desktop/phone reading anchors: first prefer row starts below the sticky program header, with partially covered rows only as fallbacks, so late sibling/telemetry growth cannot pin an obscured predecessor and push the reader away. Stable keys/offsets survive redraws; tapped heads, whole-pixel WebKit slack and touch-scroll holds are retained.,
    // ]
    function listAnchor() {
      const scroller=$('sessions-scroll'),list=$('sessions-list');
      // At the very top, nothing is held: new rows simply appear above, as before.
      if(!scroller?.getBoundingClientRect || !list?.querySelectorAll || !scroller.clientHeight || !(scroller.scrollTop>0))return null;
      const top=scroller.getBoundingClientRect().top,bottom=top+scroller.clientHeight,rows=[],partial=[];
      const nodes=list.querySelectorAll('[data-anchor]');let readableTop=top;
      for(const node of nodes)if(node.classList.contains('program-head')){
        const r=node.getBoundingClientRect();
        if(r.top<=top+0.5 && r.bottom>top && anchorBox(node).getBoundingClientRect().top<r.top-0.5)
          readableTop=Math.max(readableTop,r.bottom);
      }
      // What the last restore could not place (whole-pixel scroll positions: restoreList) is taken off while the list is
      // still where it put it, so each redraw aims at the place Dan was reading, never at the last rounding of it.
      const slack=state.listSlackTop===scroller.scrollTop?state.listSlack:0;
      for(const node of nodes) {
        const r=node.getBoundingClientRect();if(!r.height || r.bottom<=readableTop)continue;
        if(r.top>=bottom)break;
        const y=anchorBox(node).getBoundingClientRect().top;if(r.top>y+0.5)continue; // a stuck head
        (r.top>=readableTop-0.5?rows:partial).push({key:node.dataset.anchor,group:node.closest('.session-group')?.dataset.group,y:y-top-slack});
      }
      const anchors=[...rows,...partial].slice(0,LIST_ANCHORS);
      return anchors.length?anchors:null;
    }
    // Remembered while the list is on screen (a hidden list keeps the last one for when it shows again).
    function rememberList() { if($('sessions-scroll')?.clientHeight)state.listAnchor=listAnchor(); }
    // The first anchor still drawn goes back to its distance from the top; a stub that gave way to its
    // entry is found as the entry. A tapped row (state.listHint) goes first: it stays under the finger.
    function restoreList(rows) {
      const scroller=$('sessions-scroll'),list=$('sessions-list');
      if(!rows || !scroller?.getBoundingClientRect || !list?.querySelectorAll || !scroller.clientHeight)return;
      const drawn=new Map();
      for(const node of list.querySelectorAll('[data-anchor]')){const key=node.dataset.anchor;if(!drawn.has(key))drawn.set(key,[]);drawn.get(key).push(node);}
      for(const want of rows) {
        const nodes=drawn.get(want.key) || (want.key.startsWith('stub:')?drawn.get(want.key.slice(5)):null);
        const node=nodes?.find(n=>n.closest('.session-group')?.dataset.group===want.group) || nodes?.[0];
        if(!node)continue;
        const top=scroller.getBoundingClientRect().top,delta=anchorBox(node).getBoundingClientRect().top-top-want.y;
        // WebKit (iOS) keeps whole-pixel scroll positions and drops the fraction of any it is given, so each correction
        // landed up to a pixel low and the next capture started from there: a creep. The position set is rounded, and
        // what is left over at it (under a pixel) is remembered for the next capture (listAnchor).
        if(Math.abs(delta)>=0.5){scroller.scrollTop=Math.round(scroller.scrollTop+delta);state.listOwnTop=scroller.scrollTop;}
        const left=anchorBox(node).getBoundingClientRect().top-top-want.y;
        state.listSlack=Math.abs(left)<1?left:0;state.listSlackTop=scroller.scrollTop;
        return;
      }
    }
    function tappedAnchor(target) {
      const scroller=$('sessions-scroll'),node=target?.closest?.('#sessions-list [data-anchor]');
      if(!node || !scroller?.getBoundingClientRect)return null;
      return {key:node.dataset.anchor,group:node.closest('.session-group')?.dataset.group,y:node.getBoundingClientRect().top-scroller.getBoundingClientRect().top};
    }
    // A finger or a held mouse button on the list, or a scroll still moving (a flick's momentum), holds background
    // redraws back, but never for long: a lost touch end or mouse release must not freeze the list. A touch or press
    // with no movement for LIST_HOLD_MS counts as lifted, and a redraw held for LIST_HOLD_MS goes ahead whatever the
    // flags say. A mouse press is held too: a redraw between button-down and button-up replaces the row under the
    // pointer, and the browser delivers no click to it (the press would do nothing). Text selected in the list holds them
    // too, or a redraw would drop it mid-copy, for LIST_SELECTED_HOLD_MS: a selection left behind must not freeze the list.
    function listSelected() {
      const selection=doc.getSelection?.();
      return !!selection && !selection.isCollapsed && ['sessions-list','sessions-pinned'].some(id=>$(id)?.contains?.(selection.anchorNode));
    }
    function listBusy() {
      if(state.actionMenu)return true;
      const now=Date.now();
      if((!state.listHeldAt || now-state.listHeldAt<LIST_SELECTED_HOLD_MS) && listSelected())return true;
      if(state.listHeldAt && now-state.listHeldAt>=LIST_HOLD_MS)return false;
      return ((state.listTouch && now-state.listTouchAt<LIST_HOLD_MS) || (state.listPress && now-state.listPressAt<LIST_HOLD_MS)) || now-state.listScrolledAt<LIST_SETTLE_MS;
    }
    function settleList() {
      if(state.listSettle || state.actionMenu)return;
      state.listSettle=setTimeout(()=>{state.listSettle=null;if(!state.inventoryDirty || state.renaming)return;if(listBusy())settleList();else inventory();},LIST_SETTLE_MS);
    }
    // @beacon[
    //   id=opc-pane@renderClaudeInventory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Rebuild shared sidebar trees with collapsed fresh-view defaults and shared family order, filters, marks, anchors and detail lanes. Favorite programs order by latest activity, full and quick together, unknown below; other sections keep their placement. The live Running filter shows only the existing Running now group, with the same placements and folds. While selecting (selectMode), each program section's heading gets Select all N shown over the program rows it draws, and the selection bar is repainted after the swap. An open actions menu holds background replacements even during its opening click: a viewport-fitted body portal can cause pointerleave before the click's list hint clears. Explicit actions and History authority stay unchanged.,
    // ]
    function inventory(now=false) {
      state.fallbackManager=null; // one fallback choice per render, shared by every family's membership test
      if(!sidebarOnly && !state.session)activity(); // the offer follows arriving inventories, even with Programs hidden
      if(state.archive && ['showcase',RUNNING_FILTER,'seal:unfinished','seal:finished'].includes($('sessions-role').value))$('sessions-role').value='all';
      const reading=state.listHint?.row?[state.listHint.row,...(listAnchor() || [])]:listAnchor();
      for(const row of state.inventory){const facts=state.claudeTurns.get(row.uuid);if(facts?.data && facts.generation===row.generation)row.turnFacts=facts.data;}
      const fragment=doc.createDocumentFragment(),pinned=doc.createDocumentFragment(),groups=new Map(),placements=new Map(),unfolded=new Set(),filter=$('sessions-role').value || 'all';let shown=0,matching=0;
      const whole=wholeFilter(filter),section=sectionKey(filter),narrowed=whole && filter!=='all',sealView=Object.hasOwn(SEAL_FILTERS,filter)?filter:null;
      const runningOnly=filter===RUNNING_FILTER;
      // Open (live, writable) sessions first, then everything newest created first: the
      // creation stamp is the transcript's first record (server-supplied), never the name.
      const created=inventoryCreated;
      const extra=state.archive?[]:familyRows(state.managerFamilyRows?.claude),known=new Set(state.inventory.map(identityOf));
      const rows=[...state.inventory,...extra.filter(row=>!known.has(identityOf(row)))].sort(compareClaudeInventoryRows),primaries=rows.filter(r=>role(r)!=='subagent');
      const parentOf=child=>primaries.find(p=>p.uuid===child.parentUuid),nested=new Map();
      if(whole || sealView)for(const row of rows)if(role(row)==='subagent'){const p=parentOf(row);if(p){if(!nested.has(p.sessionRef))nested.set(p.sessionRef,[]);nested.get(p.sessionRef).push(row);}}
      // A host session's own native transcript ("Native history boundary") is the same
      // conversation: it is offered under its host row, never listed as a second session.
      const twins=hostTranscriptTwins(primaries);
      // By handle, else by UUID: a pane-server restart re-issues every handle, and a watched parent
      // matched by neither shows its children twice (nested AND in the detached block).
      const watched=state.childParent,watchedRow=!watched?null:role(watched)==='subagent'?parentOf(watched):
        primaries.find(p=>p.sessionRef===watched.sessionRef) || primaries.find(p=>p.uuid && p.uuid===watched.uuid) || null;
      const block=$('subagents-block');let placed=false;
      // Sessions with launch edges (Claude host rows, OpenCode's rows) form one tree per program, plus the
      // freestanding forest of quick workers and helpers outside any program.
      const ocKnown=new Set(state.oc.rows.map(row=>row.id)),ocFamily=state.archive?[]:familyRows(state.managerFamilyRows?.opencode,true);
      const tree=lineageTree(primaries,[...state.oc.rows,...ocFamily.filter(row=>!ocKnown.has(row.id))],state.listWindowDays),inTree=new Set();state.tree=tree;state.treeDefaults=new Map();
      for(const it of tree.byId.values())if(it.backend==='claude')inTree.add(it.row);
      const roots=rows.filter(row=>!inTree.has(row) && !(whole && role(row)==='subagent' && parentOf(row)) && twins.get(row.uuid)!==row);
      state.sidebarRoots=roots;
      state.activity=sidebarActivity(tree,roots);
      for(const p of tree.programs){p.live=p.members.some(memberLive);p.active=activityOf(p.key).any;}
      // Fresh-load/reset bookkeeping, not visit history: seed each key once as asynchronous inventories arrive.
      // A row opened while a later page is loading is never closed again by that page.
      foldTree(true,sidebarOnly,{render:false,unseen:state.collapseSeeded});
      if(state.reveal && !state.reveal.opened && Date.now()-state.reveal.at<REVEAL_MS)revealOpen();
      renderChildren();
      if(state.renaming){state.inventoryDirty=true;return;} // never rebuild the DOM under a rename in progress
      // Nor under a finger on the list or a moving scroll (a tap is never held back): settleList redraws once it rests,
      // or once it has been held LIST_HOLD_MS.
      // A portal fitted over its opener can trigger pointerleave during that SAME click. The click's anchoring hint
      // permits its own deliberate redraw, not a hover-exit redraw that would immediately tear down the open menu.
      if(now!==true && (state.actionMenu || !state.listHint && listBusy())){state.inventoryDirty=true;if(!state.listHeldAt)state.listHeldAt=Date.now();settleList();return;}
      closeActionMenu();
      state.inventoryDirty=false;state.listHeldAt=0;state.teleWanted=new Map();state.detailWanted=new Map();
      // Selecting: the cores this render draws with a tick box, and each program section's own (its Select all N shown).
      state.select.drawn=new Set();const sectionCores=new Map(),selecting=state.select.on && !state.archive;
      autoFold(tree); // before the runs and the open states are read for this draw
      const folds=new Map(tree.programs.map(p=>[p.key,quietRuns(p.top,p)]));
      const programGroup=kind=>kind==='showcase'?{key:'programs:showcase',label:'📌 Pinned',programs:true,
        title:'Visually pinned entries, running or quiet, all listed here without Show more. 📌 unpins; ★ favorites and 📇 cards are independent.'}:kind==='running'?{key:'programs:running',label:'Running now',programs:true,
        title:'Everything active now: programs, Manager Sessions and other sessions with something busy (the yellow spinner) or waiting, in them or under them. Each keeps a dim stub at its usual place.'}:
        kind==='favorite'?{key:'programs:favorite',label:'Favorite programs',programs:true,
        title:'Programs starred with ★, most recent activity first, full and quick together; a time not known sits below. Running programs stay in Running now, with yellow stubs here in that same order. Every favorite is listed, without Show more; session stars do not add favorites.'}:
        {key:'programs:'+kind,label:kind==='quick'?'Quick programs':'Full programs',programs:true,
        title:(kind==='quick'?'Quick programs (Conductor-based)':'Full programs')+': each program → its Conductor sessions by number → the seats each one started → their helpers, Claude Code and OpenCode together. A session whose parent is not listed sits one level higher, with a note.'};
      // A group holds programs (program groups) and entries, backend-neutral: a flat root row
      // {key:'r:…',row}, a freestanding tree {key:'s:…',node} or, under a filter, one flattened tree
      // node {key:'s:…',node,crumb}. size = the sessions an entry stands for (its group's count).
      const groupFor=g=>{let group=groups.get(g.key);if(!group){group={...g,entries:[],programs:g.programs ? [] : null};groups.set(g.key,group);}return group;};
      const sessionsIn=entries=>entries.reduce((sum,entry)=>sum+entry.size,0);
      if(whole) {
        if(filter==='showcase')groupFor(programGroup('showcase'));
        if(!state.archive)groupFor(programGroup('favorite'));
        for(const p of tree.programs){const group=groupFor(programGroup(p.kind)),place=placeOf(p);placements.set(p.key,place);
          group.programs.push(p);matching+=p.count;
          if(programStarred(p))groupFor(programGroup('favorite')).programs.push(p);
          if(place==='running' || place==='showcase')groupFor(programGroup(place)).programs.push(p);}
        for(const it of tree.forest.top){const entry={key:it.key,node:it,created:it.created,size:subtree(it).length},place=placeOf(entry);
          placements.set(entry.key,place);groupFor(forestSection(it)).entries.push(entry);matching+=entry.size;
          if(place==='running' || place==='showcase')groupFor(programGroup(place)).entries.push(entry);}
      } else {
        // Flattened with a breadcrumb: a program's node in its program group (Running now while the program is
        // active), a freestanding node in its home section (filtered views ignore Running now, like flat roots).
        for(const it of tree.byId.values())if(nodeRole(it)===filter){
          const group=groupFor(it.home.forest?forestSection(it):programGroup(activityOf(it.home.key).any?'running':it.home.kind));
          group.entries.push({key:it.key,node:it,crumb:breadcrumb(it),created:it.created,size:1});matching++;}
      }
      for(const row of rows) {
        if(inTree.has(row))continue; // listed in its tree
        if(!whole && realRole(row)!==filter)continue;
        if(whole && role(row)==='subagent' && parentOf(row))continue; // shown under its parent
        if(twins.get(row.uuid)===row)continue; // shown under its host row
        const entry={key:'r:'+identityOf(row),row,created:created(row),size:1};
        groupFor(groupOf(row)).entries.push(entry);matching++;
        if(whole) {
          const place=placeOf(entry);placements.set(entry.key,place);
          if(place==='running' || place==='showcase')groupFor(programGroup(place)).entries.push(entry);
        }
      }
      // Project the chosen section from the ordinary whole view. Running keeps just its group;
      // other sections retain their members' destinations and home stubs. No placement is recomputed.
      let visibleEntries=null;
      if(narrowed){
        const selected=groupFor(filter==='showcase'?programGroup('showcase'):
          [MANAGER_SECTION,QUICK_SECTION,FORKLIFT_SECTION,MANAGER_FOLDER_SECTION,OTHER_SECTION].find(g=>g.key===section) || programGroup(section.slice(9)));
        visibleEntries=new Set([...selected.entries,...(selected.programs || [])].map(entry=>entry.key));
        matching=sessionsIn(selected.entries)+(selected.programs || []).reduce((n,p)=>n+p.count,0);
        if(runningOnly){groups.clear();groups.set(selected.key,selected);}
        else for(const group of groups.values()){
          group.entries=group.entries.filter(entry=>visibleEntries.has(entry.key));
          if(group.programs)group.programs=group.programs.filter(p=>visibleEntries.has(p.key));
        }
      }
      // A seal filter is one flat list of program rows (sealGroup), with no other section; flat role matching found nothing.
      state.sealStatus=null;
      if(sealView){groups.clear();const group=sealGroup(sealView,tree);groups.set(group.key,group);
        visibleEntries=new Set(group.programs.map(p=>p.key));matching=group.programs.reduce((sum,p)=>sum+p.count,0);}
      state.visibleEntries=visibleEntries;
      // Program groups newest first; home sections keep open (writable: the green dot) sessions first, then newest
      // first, freestanding trees by their root's creation among the flat rows. Manager Sessions orders by number
      // instead (manager-order.js: Manager-Session number highest first, each primary followed by its sub-sessions,
      // both backends together; a green dot never moves a row). A page without manager-order.js keeps newest first.
      const liveEntry=entry=>!!entry.row && writable(entry.row),managerOrder=globalThis.opcManagerOrder?.compare;
      const managerKey=entry=>{const row=entry.row || entry.node.row;
        return {names:entry.node?.backend==='opencode'?[row.title]:[row.sessionLabel,row.title],created:entry.created,id:entry.key};};
      const homeOrder=group=>group.key===MANAGER_SECTION.key && managerOrder?(a,b)=>managerOrder(managerKey(a),managerKey(b)):(a,b)=>Number(liveEntry(b))-Number(liveEntry(a)) || b.created-a.created;
      for(const group of groups.values())group.entries.sort(group.programs?(a,b)=>b.created-a.created:homeOrder(group));
      // Pin in the SAME Manager order as home, not in backend/read/creation order; the selected sub-session never
      // jumps ahead of its primary, and a closed sibling never falls back into the lists below.
      const pinnedEntries=whole?(groups.get(MANAGER_SECTION.key)?.entries || []).filter(entry=>placements.get(entry.key)==='pinned'):[];
      for(const entry of pinnedEntries)pinned.append(entry.node?treeNode(entry.node,{...entry,groupKey:MANAGER_SECTION.key}):item(entry.row));
      // The listed Managers' names, for the editor's ↳ New sub-session (opcSidebar.managerNames); a view filtered to
      // another role keeps the last full list.
      if(groups.has(MANAGER_SECTION.key) && (['all','manager'].includes(filter) || section===MANAGER_SECTION.key))state.managerNames=groups.get(MANAGER_SECTION.key).entries.map(entry=>managerKey(entry).names);
      // Active work leads in Running now; home sections have the fixed structural order.
      // Favorite programs is the one flat section between Running now and all the homes.
      const rank=g=>g.key==='programs:showcase'?-2:g.key==='programs:running'?-1:g.key==='programs:favorite'?-.5:g.key==='managers'?0:g.key==='programs:full'?1:g.key==='programs:quick'?2:g.key==='folder:quick-worker'?3:g.key==='folder:forklifts'?3.5:g.key==='folder:manager-sessions'?4:5;
      const ordered=[...groups.values()].filter(g=>!narrowed || g.key===(section || 'programs:showcase') || g.entries.length || g.programs?.length).sort((a,b)=>rank(a)-rank(b));
      // foldTree's fold-to-active (phone "Show running", desktop ⊟'s second click) opens exactly the
      // sections that draw active work in full (everything else has a stub at home while Running now shows it).
      state.groupKeys=ordered.map(g=>g.key);
      state.activeGroups=new Set(ordered.filter(g=>whole?g.key==='programs:running' || g.key==='programs:showcase':
        g.entries.some(e=>activityOf(e.key).any) || (g.programs || []).some(p=>activityOf(p.key).any)).map(g=>g.key));
      // freestanding: a node outside any program (no program row above it names its Manager Session).
      // tap: {open,toggle} of the launch tree under this row, shared by desktop clicks and phone taps.
      function item(row,{node=null,crumb=null,inActive=false,activityKey=node?.key || 'r:'+identityOf(row),treeHidden=false,freestanding=!!node?.home.forest,tap=null,under=null,foldEntry=null}={}) {
        const item=element('div',undefined,'session-item'),key=row.sessionRef,isWatched=watchedRow===row,twin=row.source==='host'?twins.get(row.uuid):null;
        const entry=activityOf(activityKey),kids=nested.get(key) || [],cached=state.childCache.get(key),wantAll=state.nativeAll.has(key),allNative=wantAll && cached?.all;
        const nativeKids=allNative?[...cached.rows,...kids,...(isWatched?state.children:[])]:isWatched && state.childLoaded?state.children:[...(cached?.rows || []),...kids];
        const canExpand=role(row)!=='subagent' && nativeKids.length>0;
        const expanded=!!canExpand && (!sidebarOnly && tap?tap.open:isWatched?!state.collapsed.has(key):state.expanded.has(key));
        item.classList.toggle('selected',isSelected(row));item.classList.toggle('live',writable(row));item.classList.toggle('active',entry.own==='busy');
        item.classList.toggle('in-active-program',inActive);
        const open=element(sidebarOnly?'div':'button',undefined,'session-open');open.type='button';
        // Only a Manager entry reverses the desktop click: never its forks, workers or subagents.
        const managerClick=!sidebarOnly && realRole(row)==='manager' && role(row)!=='subagent' && !node?.parent,openConversation=()=>{showPane('conversation');void browse(row);};
        item.classList.toggle('reveal-flash',flashing(activityKey));
        const name=handleName(node?nodeName(node):displayName(row),node?treeHandle(node):typeof row.socket==='string'?row.socket.trim():null),background=backgroundCount(row);
        const waits=entry.own==='waiting'?waitsOf(row):[],recogniser=waits[0]?.recogniser;
        const waitingText=recogniser && waits.every(w=>w.recogniser===recogniser)?recogniser.flag:'waiting';
        const waitLines=waits.map(wait=>{
          const {task,recogniser}=wait;
          if(recogniser)return waitDescription(wait);
          if(task?.tool_input && typeof task.tool_input==='object') {
            const {command,description,name}=task.tool_input;
            return globalThis.opcToolPreview.preview({command,description},name);
          }
          return (task?.subagent_type || task?.task_type || 'unknown')+': '+(task?.description || 'description not recorded')+
            (task?.task_type==='local_bash'?' (command not recorded)':'');
        });
        const waiting=entry.own==='waiting'?'Waiting (waiting, not blocked): its turn is closed; it is woken when '+
          (background===null?'its background tasks complete':'one of its '+background+' background task'+(background===1?'':'s')+' completes')+'.'+
          (waitLines.length?'\n'+waitLines.join('\n'):''):null;
        const line=nameLine(realRole(row),name,waiting,waitingText,under),halted=haltOf(row);
        // A Manager conversation's unread rounds right after its name (unreadOf; none on any other row, hidden at 0).
        const unread=unreadBadge(unreadOf(row,unreadKey(row),false,open,entry.any));if(unread)line.querySelector('.name-text')?.after(unread);
        // A Claude Manager's context gauge replaces the green live dot (CSS drops the dot for .has-gauge).
        if(!isOpenCode(row) && row.source==='host' && role(row)==='manager'){line.append(managerGauge(row));item.classList.add('has-gauge');}
        // ⛔ a usage-limit halt (haltOf): the whole line on hover and in its glance.
        if(halted){const flag=element('span','⛔','halt-flag');flag.title=halted.line;flag.setAttribute('aria-label',halted.line);line.append(flag);item.classList.add('halted');}
        const badge=rollupBadge(entry,{treeHidden,agentsHidden:!expanded});if(badge)line.append(badge);open.append(line);
        const launch=launchLine(row.launchRow,realRole(row));if(launch)open.append(launch); // the role line, right under the name
        if(row.sessionLabel && !node && typeof row.title==='string' && row.title && row.title!==row.uuid && row.title!==row.sessionLabel)open.append(element('span',row.title,'session-meta'));
        const meta=element('span',undefined,'session-meta');
        const liveMark=!crumb && (!node || node.home.forest && !node.parent)?alsoLive(starKey(row)):null;
        if(node || crumb)meta.append(backendChip(hostBackend(row)));
        meta.append(element('span',(node || crumb?' ':'')+sessionStatus(row,!!(node || crumb) && !freestanding),'meta-status'));
        // The models and thinking levels its own turns recorded, on the same line: "(Opus 5.5 · high)",
        // then its own first and latest turn: "(first … ET · last … ET)", each its own wrap unit.
        const facts=factsParts(row.turnFacts);
        if(row.account?.label)meta.append(element('span',' · login '+row.account.label+(row.account.identity?.email?' ('+row.account.identity.email+')':''),'session-account'));
        if(facts){const used=element('span',' ('+facts.models+(facts.levels.length?' · '+facts.levels.join(', '):'')+')','session-models');used.title=facts.title;meta.append(used);}
        const times=rowTimes(row.turnFacts?.firstAt,row.turnFacts?.lastAt,claudeTurnTimes(row));
        if(times){meta.classList.add('meta-times');meta.append(element('span',' '),times);}
        if(liveMark)meta.append(liveMark);
        // More is real paging; Refresh is needed to return from a later page or retry discovery. Ordinary
        // first-page refresh is redundant with the three-second watch, so it takes no space on the row.
        if(isWatched){const controls=element('span',undefined,'session-child-controls');
          for(const [id,show] of [['refresh',state.childPaged || !!state.childError],['more',!!state.childNext]]){
            const control=childControls[id];if(control){control.hidden=!show;control.disabled=state.childBusy || id==='more' && !state.childNext;if(show)controls.append(control);}
          }
          if(controls.children.length)meta.prepend(controls); // useful controls precede any clipped status text
        }
        // A tree row's telemetry (oc.sh telemetry) on its own lines under that one, one line per run.
        const treeRow=!!(node || crumb) && typeof row.executionId==='string',tele=treeRow?teleSpan(row.executionId,entry.own!=='quiet'):null;
        if(treeRow)teleWant(row.executionId,open);
        if(row.source==='host' && CLAUDE_UUID.test(row.uuid || ''))detailWant('turn:'+row.uuid,open,entry.any,row.turnFacts?.lastAt || row.createdAt,()=>claudeTurns(row));
        if(role(row)!=='subagent' && (wantAll && !allNative && !cached?.loading && !cached?.error && (canExpand || row.capabilities?.subagents===true || nativeFavorites(row)) ||
          !wantAll && !isWatched && row.capabilities?.subagents===true && !cached && !kids.length))
          detailWant('children:'+identityOf(row),open,entry.any,row.createdAt,()=>peekChildren(row));
        open.append(meta);
        if(tele)open.append(tele);
        if(node?.note)open.append(element('span',node.note,'session-note'));
        if(crumb)open.append(element('span',crumb,'session-crumb'));
        if(background && !ended(row))open.append(element('span','◌ '+background+' in background','session-bg'));
        open.title=[halted?.line,claudeTurnTimes(row),name,'UUID '+(row.uuid || 'unknown'),row.title && row.title!==row.uuid && row.title!==name?row.title:null,row.cwd,roleLabel(row)+' · '+roleSource(row),node?.note,hostActivityFailure(row)?'Activity last known: '+hostActivityFailure(row):null].filter(Boolean).join('\n');
        open.dataset.role=role(row);open.dataset.anchor=activityKey;
        if(sidebarOnly)open.setAttribute('aria-pressed',String(isSelected(row)));item.append(open);
        const noteTitle=node?nodeName(node):displayName(row),note=noteBlock(starKey(row),activityKey,noteTitle);if(note)item.append(note);
        const star=sessionStar(line,starKey(row),item);
        const visualPin=!crumb && (!node || node.home.forest && !node.parent)?showcaseButton(starKey(row)):null;
        const links=waitLinks(waits);if(links)item.append(links);
        const detail=treeRow?teleDetail(row.executionId,entry.own!=='quiet'):null;if(detail){detail.dataset.anchor=activityKey+':tele';item.append(detail);}
        const actions=element('span',undefined,'session-actions');
        if(readable(row))actions.append(readChip(claudeOpen(row,displayName(row))));
        if(star)actions.append(star);
        const noteEdit=noteButton(starKey(row),noteTitle);if(noteEdit)actions.append(noteEdit);
        if(!state.archive && !archived(row) && !sidebarOnly && role(row)!=='subagent' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(row.uuid || '')) {
          const pencil=element('span','✎','session-rename');pencil.title='Rename this session (display name only; an empty name restores the automatic one)';
          pencil.setAttribute('aria-label','Rename session');pressable(pencil,()=>startRename(row,open));actions.append(pencil);
        }
        if(typeof row.uuid==='string' && row.uuid){const copy=element('span','⧉','session-copy');copy.title=(sidebarOnly?'Copy session UUID ':'Copy session summary · ')+row.uuid;copy.setAttribute('aria-label',sidebarOnly?'Copy session UUID':'Copy session summary');pressable(copy,()=>copyText(copy,sidebarOnly?row.uuid:sessionSummary(row.uuid,line,meta,tele)));actions.append(copy);}
        if(!sidebarOnly)actions.append(conversationChip(openConversation,isSelected(row),role(row)==='manager'));
        if(twin) {
          const link=element('span','↳ its native transcript','session-twin');link.title='The same conversation as Claude Code stored it (may hold history from before the host owned it). View only.';
          link.setAttribute('aria-pressed',String(isSelected(twin)));if(!sidebarOnly)pressable(link,()=>{showPane('conversation');void browse(twin);});item.append(link);
        }
        // Its glance (toggleGlance), as on an OpenCode row: the 💬 chip, or on the phone a tap on a row with nothing under it.
        const glanceId=role(row)!=='subagent' && CLAUDE_UUID.test(row.uuid || '')?row.uuid:null,glancing=!!glanceId && state.glances.has(glanceId);
        const glanceTap=!!glanceId && sidebarOnly && !(tap || canExpand);item.classList.toggle('glancing',glancing);
        if(glanceId) {
          const chip=element('span','💬','session-glance-chip');chip.title=(glancing?'Close':'Open')+' a glance at this session: its latest messages and tool call';
          chip.setAttribute('aria-label',chip.title);chip.setAttribute('aria-expanded',String(glancing));pressable(chip,()=>void toggleGlance(glanceId,row.cwd || null));
          item.classList.add('has-glance-chip');actions.append(chip);
        }
        if(tap)sessionFoldControls(actions,tap.open,tap.fold,tap.expand);
        else if(canExpand)sessionFoldControls(actions,expanded,()=>toggleNative('running'),()=>toggleNative('all'));
        if(visualPin)actions.append(visualPin);sessionActions(actions);
        if(managerClick && (tap || canExpand))actions.append(managerFoldChip(tap?tap.open:expanded,tap?tap.toggle:toggleNative));
        if(actions.children.length)item.append(actions);
        if(glancing) {
          const glance=glanceBox(glanceId,{title:name,label:ROLE_BADGE[realRole(row)] || 'Session',activity:entry.own,open:readable(row)?claudeOpen(row,displayName(row)):null,halt:halted?.line || null});
          glance.dataset.anchor=activityKey+':glance';item.append(glance);
        }
        function toggleNative(mode=null) {
          // The same native-list owner handles its new scoped buttons, not a second fold path.
          if(mode){const all=mode==='all',show=all || !expanded && entry.agents>0;
            if(show){state.expanded.add(key);state.collapsed.delete(key);}else{state.expanded.delete(key);state.collapsed.add(key);}
            if(all){state.nativeAll.add(key);if(cached?.error)state.childCache.set(key,{...cached,error:null});
              if(node && foldEntry)state.foldRoots.set(node.key,activeOverlay(foldEntry));}
            else{state.nativeAll.delete(key);if(node)state.foldRoots.delete(node.key);}
            inventory(true);return;
          }
          if(isWatched){if(state.collapsed.has(key))state.collapsed.delete(key);else state.collapsed.add(key);}
          else if(state.expanded.has(key))state.expanded.delete(key);else{state.expanded.add(key);void peekChildren(row);}
          inventory();
        }
        if(managerClick) {
          open.onclick=()=>deliberateOpen(openConversation);
          open.title+='\n'+managerClickHow(archived(row),!!(tap || canExpand));
        } else if(!sidebarOnly) {
          open.onclick=()=>{if(tap)tap.toggle();else if(canExpand)toggleNative();};
          if(tap || canExpand)open.setAttribute('aria-expanded',String(tap?tap.open:expanded));
          open.title+='\nClick to open or close its immediate children (no action if it has none). ▤ opens the conversation; 💬 opens a glance.';
        }
        // Phone: the whole row opens or closes what is under it (its tree first, else its native subagents, else its glance).
        if(sidebarOnly && (tap || canExpand)){pressable(open,tap?tap.toggle:toggleNative);open.setAttribute('aria-expanded',String(tap?tap.open:expanded));}
        else if(glanceTap){pressable(open,()=>void toggleGlance(glanceId,row.cwd || null));open.setAttribute('aria-expanded',String(glancing));}
        if(canExpand) {
          if(sidebarOnly) {
            const known=new Set(nativeKids.map(r=>r.sessionRef)).size;
            const toggle=element('span',expanded?'▾':'▸','session-toggle');toggle.title=(expanded?'Hide':'Show')+' native subagents';
            toggle.setAttribute('aria-expanded',String(expanded));if(known)toggle.title+=' ('+known+')';
            pressable(toggle,toggleNative);item.append(toggle);
          }
          if(expanded && isWatched && state.childLoaded && block && !allNative){block.hidden=false;delete block.dataset.detached;item.append(block);placed=true;}
          else if(expanded) {
            const box=element('div',undefined,'session-children'),list=element('div',undefined,'child-list'),seen=new Set();
            for(const child of nativeKids)if(!seen.has(child.sessionRef)){seen.add(child.sessionRef);list.append(childButton(child,row));}
            box.append(list);
            const notice=cached?.error?'unavailable: '+cached.error:cached?.more?'more on the parent page':'';
            if(notice)box.append(element('div',notice,'children-foot'));item.append(box);
          }
        }
        // A discovery error must not force known children back open after a desktop row click.
        if(isWatched && state.childError && !placed && block && (sidebarOnly || !canExpand || expanded)){block.hidden=false;delete block.dataset.detached;item.append(block);placed=true;}
        shown++;
        return item;
      }
      // One session of a tree (a program's or a freestanding one) and, when open, the sessions it started.
      function treeNode(it,entry) {
        const box=element('div',undefined,'tree-node'),kids=it.children,open=kids.length?viewOpen(it.key,true,entry):false;
        unfolded.add(it.key); // drawn: held under the pointer (quietRuns)
        const tap=kids.length?{open,toggle:()=>{setViewOpen(it.key,!open,entry);inventory();},
          fold:()=>foldSubtree(it,entry,open?false:minimalOpen),expand:()=>foldSubtree(it,entry,true)}:null;
        if(kids.length) {
          state.treeDefaults.set(it.key,true);
          if(sidebarOnly) {
            const toggle=element('span',open?'▾':'▸','tree-toggle');toggle.title=(open?'Hide':'Show')+' the '+kids.length+' session'+(kids.length===1?'':'s')+' it started';
            toggle.setAttribute('aria-expanded',String(open));pressable(toggle,tap.toggle);box.append(toggle);
          }
        }
        const mark=kidsMark(it);
        box.append(it.backend==='claude'?item(it.row,{node:it,treeHidden:!!kids.length && !open,tap,under:mark,foldEntry:entry}):(shown++,ocItem(it,null,!!kids.length && !open,tap,mark)));
        if(open){const sub=element('div',undefined,'tree-children');drawLevel(sub,kids,entry);box.append(sub);}
        return box;
      }
      // One level of a tree (a program's first level, or the sessions one session started): each quiet run (quietRuns) is one
      // bar, ▸ Conductors -001 – -025 for numbered Conductors, else ▸ 6 inactive quick workers; a click shows or folds its members.
      const RUN_WORDS={conductor:'Conductors','conductor-fork':'Conductor forks','lead-seat':'lead seats','quick-worker':'quick workers',helper:'helpers',worker:'workers',manager:'Managers',subagent:'subagents'};
      function drawLevel(container,list,entry,runs=quietRuns(list,entry)) {
        const byFirst=new Map(runs.map(run=>[run.members[0].key,run]));
        for(let i=0;i<list.length;i++){
          const it=list[i],run=byFirst.get(it.key);
          if(!run){container.append(treeNode(it,entry));continue;}
          const expanded=viewOpen(run.key,false,entry),first=run.members[0],last=run.members.at(-1),n=run.members.length,roles=new Set(run.members.map(nodeRole));
          const what=run.conductors?'Conductors -'+String(first.lin.conductorN).padStart(3,'0')+' – -'+String(last.lin.conductorN).padStart(3,'0'):
            n+' inactive '+(roles.size===1?RUN_WORDS[[...roles][0]] || 'sessions':'agents');
          const bar=element('div',(expanded?'▾ ':'▸ ')+what,run.conductors?'conductor-fold':'quiet-fold');bar.setAttribute('aria-expanded',String(expanded));bar.dataset.anchor=run.key;
          bar.title=(expanded?'Fold these '+n+' quiet sessions':'Show these '+n+' quiet sessions')+': none is busy or waiting, nor anything under them';
          pressable(bar,()=>{if(expanded)for(const member of run.members)state.unfolded.delete(member.key);setViewOpen(run.key,!expanded,entry);inventory();});container.append(bar);
          if(expanded)for(const member of run.members)container.append(treeNode(member,entry));i+=n-1;
        }
      }
      // @beacon[
      //   id=opc-pane@programBlock,
      //   slice_labels=opc-pane,opc-history,
      //   kind=ast,
      //   comment=One desktop and phone program row with its stored age-toned title activity facts meters shared folds bookmark and a Reports icon when its local card has report items. The icon opens the one report list and never folds the row. Existing seal selection and menu owners remain; History keeps read-only cards and reports with its seal marker while hiding live-only writes.,
      // ]
      function programBlock(p,groupKey) {
        const entry={...p,groupKey},runs=folds.get(p.key),keys=programKeys(p,runs);
        state.treeDefaults.set(p.key,p.live || p.active);
        const open=viewOpen(p.key,p.live || p.active,entry),box=element('div',undefined,'program'),head=element('div',undefined,'program-head');
        box.classList.toggle('live',p.live);box.classList.toggle('active-program',p.active); // CSS paints its rectangle above the sticky head, including when collapsed
        const toggle=element('span',open?'▾':'▸','tree-toggle'),title=element('span',undefined,'program-title');
        const facts=p.facts,name=element('span',p.title,'name-text'),fade=facts.nameFade===null?null:p.active?0:facts.nameFade;
        if(fade!==null){name.classList.add('program-name-age');name.setAttribute('style','--program-name-fade:'+fade*100+'%');}
        title.append(name);
        // Selecting (selectMode): its tick box leads the title, and its section's Select all N shown counts it.
        if(state.select.on && !state.archive){title.prepend(selectBox(p.core));title.classList.add('with-select');
          box.classList.toggle('program-selected',state.select.cores.has(p.core));sectionCores.get(groupKey)?.push(p.core);}
        if(Object.hasOwn(state.bookmarks,'program:'+p.core)){const mark=element('span','🔖','program-bookmark-mark');
          mark.title='Bookmarked program · Remove bookmark in ⋯';mark.setAttribute('aria-label','Bookmarked program');title.append(mark);}
        const reports=state.cards.reports ? state.cards.reports.get(p.core) : state.cards.byCore.get(p.core)?.reports?.items;
        if(reports?.length) {
          const button=cardButton('📑','program-reports-open',()=>programReports(reports,button));let timer;
          button.title='HTML reports';button.setAttribute('aria-label','HTML reports for '+p.title);
          button.setAttribute('aria-haspopup','dialog');button.setAttribute('aria-expanded','false');
          button.onpointerenter=event=>{if(event.pointerType==='mouse')timer=setTimeout(()=>programReports(reports,button),120);};
          button.onpointerleave=()=>clearTimeout(timer);button.onpointerdown=()=>clearTimeout(timer);title.append(button);
        }
        const badge=rollupBadge(activityOf(p.key),{treeHidden:!open,agentsHidden:false});if(badge)title.append(badge);
        // The same scoped owner as the session controls: ◉ is always minimal, ⊟ closes everything,
        // and ⊞ explicitly opens every descendant and quiet bar. Auto remains program-only.
        const foldTo=open=>foldSubtree(p,entry,open);
        const fold=element('span','◉','program-fold');fold.title='Show what is running: close everything in this program, then open only what shows each busy or waiting session';
        pressable(fold,()=>foldTo(minimalOpen));
        const favorites=element('span','★','program-favorites');programStarLabel(favorites,p.key);(state.programStars??=new Map()).set(p.key,favorites);
        pressable(favorites,()=>foldFavorites(p,entry));
        const shut=element('span','⊟','program-collapse');shut.title='Collapse everything: close this program and everything beneath it (opening it again shows only its first level)';
        pressable(shut,()=>foldTo(false));
        const expand=element('span','⊞','program-expand');expand.title='Expand everything: open this program, every session beneath it and every quiet-session bar';
        expand.setAttribute('aria-label',expand.title);pressable(expand,()=>foldTo(true));
        // A toggle remembered in this browser: auto keeps the program folded to what is running (autoFold).
        // Turning it on is one ◉; from then on only activity changes move anything.
        const autoOn=state.auto.has(p.key),auto=element('span','auto','program-auto');auto.setAttribute('aria-pressed',String(autoOn));
        auto.title=(autoOn?'Auto is on':'Auto (off)')+': keep this program folded to what is running by itself. As work comes and goes, the path to new busy or waiting work opens, '+
          'a row closes once nothing busy or waiting is left beneath it, and a session gone quiet folds back into its bar; never under the mouse pointer or over the conversation on screen. '+
          'What you open or close by hand stays as you left it until its own activity changes.\n'+(autoOn?'Click to turn auto off (nothing moves).':'Click to turn it on: it first shows what is running now, as ◉ does.');
        pressable(auto,()=>{
          if(autoOn)state.auto.delete(p.key);else{state.auto.delete(p.key);state.auto.add(p.key);state.autoSeen.delete(p.key);}
          const kept=[...state.auto].slice(-PROGRAM_AUTO_MAX);state.auto=new Set(kept);storeList(PROGRAM_AUTO,kept);
          if(autoOn)inventory();else foldTo(minimalOpen);
        });
        title.append(fold,favorites);
        const rare=[shut,expand,auto,programHeading(p,head,name),starButton('program:'+p.core,true),showcaseButton('program:'+p.core),bookmarkButton('program:'+p.core)];
        if(state.cards.cores.has(p.core)) {const card=cardButton('📇','program-card-open',()=>openProgramCards(p.core));
          card.setAttribute('aria-label','Open program card');card.title='Purpose, Result and Owed · quick glance';rare.push(card);}
        rare.push(...sealControl(p.core,'menu'),selectItem(p.core));
        const meters=element('span',undefined,'program-meters');
        const count=element('span',undefined,'program-meter-count'),blocks=element('span',undefined,'program-count-blocks');
        const countBucket=1+[4,8,16,32,64].filter(edge=>p.count>=edge).length;count.dataset.bucket=String(countBucket);
        blocks.setAttribute('aria-hidden','true');for(let i=0;i<countBucket;i++)blocks.append(element('span',undefined,'program-count-block'));
        count.append(blocks,element('span',String(p.count),'program-meter-value'));count.title=p.count+' listed sessions · count blocks: 1–3 / 4–7 / 8–15 / 16–31 / 32–63 / 64+.';
        const duration=element('span',undefined,'program-meter-duration'),track=element('span',undefined,'program-duration-track'),bar=element('span',undefined,'program-duration-bar');
        bar.setAttribute('style','--program-duration-fraction:'+facts.durationFraction);track.setAttribute('aria-hidden','true');track.append(bar);duration.append(track,element('span',facts.durationLabel,'program-duration-label'));
        const basis=facts.basis+(state.oc.stale && p.members.some(m=>m.backend==='opencode')?'\nOpenCode unavailable: its stamps are last known.':'');
        duration.title='Duration: '+(facts.duration===null?facts.why:facts.durationLabel)+' · first to latest turn. Bar: square-root scale, capped at 4 days; known durations fill at least 2 of 18 px.\n'+basis;
        const age=element('span',facts.ageLabel,'program-meter-age');age.dataset.age=facts.ageBucket;
        age.title='Age from program start: '+(facts.ageDays===null?'unknown':facts.ageDays+' Eastern calendar day(s)')+'; later follow-ups do not reset it.\n'+basis;
        meters.append(count,duration,age);title.append(meters);
        // Reserve the live dot's existing width on quiet roots too, without restyling that dot.
        if(!p.live){const tail=element('span',undefined,'program-meter-tail');tail.setAttribute('aria-hidden','true');title.append(tail);}
        title.append(overflowMenu(rare,'Program actions','program-menu'));
        // The meta line, then the program's first and latest turn as on a session row: the hover's own
        // facts (no read), so it fills in on the refresh that completes them and is absent while neither is known.
        const meta=element('span',undefined,'program-meta'),hover=turnTimes(facts.firstAt,facts.activityAt,facts.why);
        const trimmed=p.trimmed?' ('+p.trimmed+' trimmed into 📦 History)':'';
        const status=element('span',['[ap:'+p.core+']',p.managerSession?'from Manager-Session-'+p.managerSession:null,p.count+' session'+(p.count===1?'':'s')+trimmed,p.conductorListed?null:'Conductor not listed'].filter(Boolean).join(' · '),'meta-status');
        if(trimmed)status.title=p.trimmed+' of this program’s conversations were trimmed from the live stores; each is kept in 📦 History (Show → 📦 History). A trimmed session still listed here says so on its own row.';
        meta.append(status);
        const liveMark=alsoLive('program:'+p.core);if(liveMark)meta.append(liveMark);
        const times=rowTimes(facts.firstAt,facts.activityAt,hover,'The earliest first turn and the latest activity across its listed sessions, Eastern time\n'+basis);
        if(times){meta.classList.add('meta-times');meta.append(element('span',' '),times);}
        head.append(toggle,title,meta);
        head.title=hover+'\n'+p.title+'\n[ap:'+p.core+'] · '+(p.kind==='quick'?'quick program':'full program')+(p.active?' · active now (a session in it has its turn open or is waiting)':p.live?' · running':' · ended')+(p.managerSession?' · launched from Manager-Session-'+p.managerSession:'')+'\nClick to '+(open?'close':'open')+' it';
        head.setAttribute('aria-expanded',String(open));head.dataset.anchor=p.key;head.classList.toggle('reveal-flash',flashing(p.key));pressable(head,()=>{setViewOpen(p.key,!open,entry);inventory();});
        box.append(head);
        const sealLine=sealControl(p.core,'line',undefined,true);if(sealLine)box.append(sealLine); // outside the head's tap target
        if(open){const kids=element('div',undefined,'tree-children');drawLevel(kids,p.top,entry,runs);box.append(kids);}
        return box;
      }
      const memberSelected=it=>it.backend==='claude'?isSelected(it.row):ocSelected(it.row.id);
      const selectedIn=p=>revealing(p.key) || viewOpen('leaf:'+p.key,false,p) || p.members.some(it=>memberSelected(it) || revealing(it.key));
      const entrySelected=entry=>viewOpen('leaf:'+entry.key,false,entry) || (entry.row?isSelected(entry.row):(entry.crumb?[entry.node]:subtree(entry.node)).some(it=>memberSelected(it) || revealing(it.key)));
      function foot(group,total,limit,page,unit) {
        // 📦 History: the archive's next page loads behind this same foot once the loaded entries run out.
        const older=!!state.archive?.more && !state.archive.error;
        if(!(total>limit || limit>page || older))return null;
        const node=element('div',undefined,'group-foot'),hidden=Math.max(0,total-limit);node.dataset.anchor='foot:'+group.key;
        if(hidden || older){const more=element('button',hidden?'Show '+Math.min(page,hidden)+' more of '+hidden+' older '+(unit?unit+' ':'')+'in this group':'Show more · older '+(unit || 'sessions')+' from 📦 History','link');more.type='button';
          more.onclick=()=>{state.groupShown.set(group.key,limit+page);if(older && limit+page>=total)void historyPage();inventory();};node.append(more);}
        if(limit>page){const fewer=element('button','Show only the newest '+page,'link');fewer.type='button';
          fewer.onclick=()=>{state.groupShown.delete(group.key);inventory();};node.append(fewer);}
        return node;
      }
      // Stubs are plain text only: the entry's sole interactive row is drawn in its destination.
      const stub=(name,place,key)=>{const node=element('div','↑ '+name+' · '+(place==='showcase'?'shown in Pinned':place==='favorite'?'in Favorite programs':(place==='pinned'?'pinned':'shown')+' at top'),'session-stub');node.dataset.anchor='stub:'+key;return node;};
      // One entry: a flattened node under its breadcrumb, a freestanding tree, or a flat root row. At home, an
      // entry drawn in Running now (or pinned) leaves its stub instead.
      const drawEntry=(entry,groupKey)=>{
        const it=entry.node;
        if(entry.crumb){if(it.lin.kind==='conductor')unfolded.add(it.key);
          return it.backend==='claude'?item(it.row,{crumb:entry.crumb,inActive:it.home.active===true,activityKey:it.key,freestanding:!!it.home.forest}):(shown++,ocItem(it,entry.crumb));}
        if(whole && groupKey!=='programs:running' && groupKey!=='programs:showcase' && placements.get(entry.key)!=='home')return stub(it?nodeName(it):displayName(entry.row),placements.get(entry.key),entry.key);
        return it?treeNode(it,{...entry,groupKey}):item(entry.row);
      };
      for(const group of ordered) {
        const box=element('div',undefined,'session-group'),heading=element('h3'),running=group.key==='programs:running' && whole,favorite=group.key==='programs:favorite',showcase=group.key==='programs:showcase';
        box.dataset.group=group.key;heading.dataset.anchor='h:'+group.key;
        const sessions=sessionsIn(group.entries);
        const count=running || showcase?[group.programs.length?group.programs.length+' program'+(group.programs.length===1?'':'s'):null,
          sessions?sessions+' session'+(sessions===1?'':'s'):null].filter(Boolean).join(' · '):
          group.seal ? group.shown.length+' program'+(group.shown.length===1?'':'s') :
          group.programs?.length ? group.programs.length+' program'+(group.programs.length===1?'':'s') : group.programs ? String(group.entries.length) : String(sessions);
        const collapsed=state.sections.collapsed.has(group.key),sectionToggle=element('span',collapsed?'▸':'▾','section-toggle');
        sectionToggle.title=collapsed?'Show this section':'Collapse this section';sectionToggle.setAttribute('aria-expanded',String(!collapsed));
        const toggleSection=()=>{if(collapsed)state.sections.collapsed.delete(group.key);else state.sections.collapsed.add(group.key);storeSections();inventory();};
        pressable(sectionToggle,toggleSection);heading.onclick=toggleSection;heading.append(sectionToggle);
        heading.append(element('span',group.label));if(count)heading.append(element('span',' · '+count,'group-count'));heading.title=group.title;
        if(group.key!=='programs:running' && !showcase && !group.seal){
          const on=state.sections.activeOnly.has(group.key),active=element('span','active only','section-active');active.setAttribute('aria-pressed',String(on));
          active.title='Show only entries with something busy or waiting; once shown, an entry stays until you turn this off';
          pressable(active,()=>{if(on){state.sections.activeOnly.delete(group.key);state.activeOnly.delete(group.key);}else{state.sections.activeOnly.add(group.key);state.activeOnly.set(group.key,{shown:new Set(),open:new Map()});}storeSections();inventory();});heading.append(active);
        }
        // Selecting: Select all N shown for the program rows drawn below (filled by programBlock; painted once they are).
        const picks=[],selectAll=selecting && (group.programs || group.seal)?sectionSelect(picks):null;
        if(selectAll){sectionCores.set(group.key,picks);heading.append(selectAll);}
        box.append(heading);
        if(collapsed){fragment.append(box);continue;}
        if(group.seal) {
          // A seal filter: its header, then every member unpaged (Seal all shown means exactly these rows); 📦 History pages on.
          box.append(sealHead(group));
          for(const p of group.programs)box.append(programBlock(p,group.key));
          for(const row of group.scanOnly){box.append(scanProgramRow(row));if(selectAll)picks.push(row.core);}
          if(!group.shown.length)box.append(element('div',state.archive?'No sealed program among the loaded History units.':'Nothing here.','showcase-empty'));
          if(state.archive){const more=foot(group,group.programs.length,group.programs.length,Infinity,'programs');if(more)box.append(more);}
          selectAll?.paint();fragment.append(box);continue;
        }
        const includeEntry=entry=>{
          const overlay=activeOverlay({...entry,groupKey:group.key});if(!overlay)return true;
          if(!overlay.shown.has(entry.key) && !activityOf(entry.key).any)return false;
          overlay.shown.add(entry.key);
          const keys=entry.key.startsWith('p:')?programKeys(entry,folds.get(entry.key)):entry.node && !entry.crumb?subtree(entry.node).filter(it=>it.children.length).map(it=>it.key):[];
          for(const key of keys)if(!overlay.open.has(key))overlay.open.set(key,minimalOpen(key));
          return true;
        };
        // Every section that lists OpenCode rows says so when OpenCode does not answer.
        if((group.programs && (!favorite && !showcase || group.programs.length) || group.key===QUICK_SECTION.key || group.key===MANAGER_SECTION.key && group.entries.some(e=>e.node?.backend==='opencode')) && state.oc.status==='unavailable')
          box.append(element('div','OpenCode unavailable: '+state.oc.error+(state.oc.stale?' · OpenCode rows show their last known state':' · Claude Code sessions only')+' · retrying','oc-unavailable'));
        const isManager=entry=>entry.node?.lin.kind==='manager' || !!entry.row && realRole(entry.row)==='manager';
        if(running)for(const entry of group.entries)if(isManager(entry))box.append(entry.node?drawEntry(entry,group.key):item(entry.row));
        if(group.programs && whole) {
          // A starred program's home stub keeps its chronological position, even while running.
          // Unstarred live programs retain their old boost. Favorites follow latest activity
          // (programFacts.activityAt), full and quick and their stubs together; unknown sits below.
          const homeOrder=(a,b)=>Number(b.live && !programStarred(b))-Number(a.live && !programStarred(a)) || b.newest-a.newest;
          const programActivityAt=p=>p.facts && typeof p.facts.activityAt==='number'?p.facts.activityAt:null;
          const byCore=(a,b)=>a.core<b.core?-1:a.core>b.core?1:0;
          const favoriteOrder=(a,b)=>{
            const aa=programActivityAt(a),bb=programActivityAt(b);
            if(aa===null || bb===null)return Number(bb!==null)-Number(aa!==null) || b.newest-a.newest || byCore(a,b);
            return bb-aa || b.newest-a.newest || byCore(a,b);
          };
          const programs=group.programs.sort(running?(a,b)=>Number(b.live)-Number(a.live) || b.newest-a.newest:favorite?favoriteOrder:homeOrder);
          const limit=favorite || showcase?programs.length:Math.max(PROGRAM_PAGE,state.groupShown.get(group.key) || 0);
          programs.forEach((p,i)=>{if((i<limit || selectedIn(p)) && includeEntry(p)){
            const place=placements.get(p.key),here=showcase || running || (favorite?place==='favorite':place==='home');
            // Two stubs for a running favorite need distinct reading anchors; its home anchor stays unchanged.
            box.append(here?programBlock(p,group.key):stub(p.title,place,favorite?group.key+':'+p.key:p.key));}});
          if(!favorite && !showcase){const more=foot(group,programs.length,limit,PROGRAM_PAGE,'programs');if(more)box.append(more);}
        } else {
          const list=group.entries,limit=Math.max(GROUP_PAGE,state.groupShown.get(group.key) || 0);
          // The session on screen stays listed even beyond its group's limit.
          list.forEach((entry,i)=>{if((i<limit || entrySelected(entry)) && includeEntry(entry))box.append(drawEntry(entry,group.key));});
          const more=foot(group,list.length,limit,GROUP_PAGE,'');if(more)box.append(more);
        }
        if(running)for(const entry of group.entries)if(!isManager(entry))box.append(drawEntry(entry,group.key));
        if(runningOnly && !group.programs.length && !group.entries.length)
          box.append(element('div','No running programs or sessions in the current list.','showcase-empty'));
        if(showcase){for(const entry of group.entries)box.append(drawEntry(entry,group.key));
          if(!group.programs.length && !group.entries.length)box.append(element('div','Nothing pinned yet. Use 📌 beside an entry in Show: every session to pin it.','showcase-empty'));}
        selectAll?.paint();fragment.append(box);
      }
      // The rows being read keep their place on screen across the swap (listAnchor), whatever moved above them.
      $('sessions-pinned').replaceChildren(pinned);$('sessions-pinned').hidden=!$('sessions-pinned').children.length;
      paintPinnedFold(pinnedEntries); // before the telemetry fit and the detail reads measure the rows it may hide
      const nativeHistory=$('sessions-native-history');if(nativeHistory)nativeHistory.hidden=narrowed;
      const standingAgents=$('standing-agents');if(standingAgents)standingAgents.hidden=runningOnly;
      $('sessions-list').replaceChildren(fragment);
      teleFit();restoreList(reading);rememberList();
      if(state.reveal?.opened && !state.reveal.done && Date.now()-state.reveal.at<REVEAL_MS)revealScroll();
      if(block && !placed){block.hidden=narrowed || !watched || !!watchedRow || !(state.children.length || state.childError);block.dataset.detached='true';const aside=$('sessions-list').parentNode;if(aside && block.parentNode!==aside)aside.append(block);}
      if(!state.listPartial){state.placed=placements;state.unfolded=unfolded;}
      collapseLabel();
      favoritesLabel();
      paintSelectBar(); // its "N not shown here" reads this render's tick boxes
      $('sessions-filter-status').textContent=`${shown} shown · ${matching} ${filter==='all'?'listed':'match the filter'} · ${state.inventory.length} in the whole inventory${state.listPartial?' (still loading)':''} · OpenCode: ${state.oc.status==='complete'?state.oc.rows.length+' sessions':state.oc.status+(state.oc.error?' ('+state.oc.error+')':'')}`;
      teleFlush();
    }
    // @beacon[
    //   id=opc-pane@renameSession,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Live-sidebar rename only; History and archived rows cannot start or save a rename. Enter or leaving saves Escape cancels and empty restores the automatic name in New Manager's display-only name store; never identity or Send authority.,
    // ]
    function startRename(row,open) {
      if(state.archive || archived(row) || state.renaming || !open.parentNode)return;
      const current=sessionName(row),automatic=current===row.uuid || /^Session [0-9a-f]{8}$/.test(current);
      const input=element('input',undefined,'session-rename-input');input.type='text';input.maxLength=80;input.spellcheck=false;
      input.value=automatic?'':current;input.placeholder='Manager-Session-NNN';input.setAttribute('aria-label','New name for '+current);
      state.renaming={uuid:row.uuid};open.parentNode.insertBefore(input,open);open.hidden=true; // an input inside a button would not type
      let done=false;
      const finish=async save=>{
        if(done)return;done=true;
        const value=input.value.trim();
        if(save && !state.archive && !archived(row) && value!==(automatic?'':current)) {
          notice('Renaming …');
          try {
            const reqBackend=hostBackend(row);
            const data=await json('/api/claude/rename',{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify({schemaVersion:1,backend:reqBackend,uuid:row.uuid,name:value})});envelope(data,reqBackend);
            for(const r of [...state.inventory,state.session,state.childParent])if(r && r.uuid===row.uuid && role(r)!=='subagent'){
              if(data.name){r.sessionLabel=data.name;r.nameSource='chosen';}else if(r.nameSource==='chosen'){delete r.sessionLabel;delete r.nameSource;}}
            notice(data.name?'Renamed: '+data.name+' (display name only)':'Name cleared: the automatic name returns with the next list refresh');
            state.inventoryNextPoll=0;
          } catch(e) {notice('Rename failed: '+e.message+' · the name is unchanged',true);}
        }
        state.renaming=null;inventory();
        if(state.session?.uuid===row.uuid){$('history-title').textContent=sessionName(state.session)+(state.session.uuid?' · '+state.session.uuid:'');ribbon();}
      };
      input.onkeydown=event=>{if(event.key==='Enter'){event.preventDefault?.();void finish(true);}else if(event.key==='Escape'){event.preventDefault?.();void finish(false);}event.stopPropagation?.();};
      input.onblur=()=>void finish(true);
      input.onclick=event=>event.stopPropagation?.();
      input.focus?.();input.select?.();
    }
    // A short visible line under the list controls (rename results); it fades after a while.
    function notice(text,error=false) {
      const node=$('sessions-notice');if(!node)return;
      clearTimeout(state.noticeTimer);node.hidden=!text;message('sessions-notice',text,error);
      if(text && !/…$/.test(text))state.noticeTimer=setTimeout(()=>{node.hidden=true;},error?15000:6000);
    }
    // Shared-module failures land on this page's own line (Dan, 2026-11-21: no floating toast anywhere): item-star and
    // note saves, marks writes, the marks-unavailable condition, background RA&S outcomes.
    globalThis.opcItemStars?.setNotifier?.((text,error)=>notice(text,error));
    globalThis.opcMarksNote=(text,error)=>notice(text,error);
    if (globalThis.opcNoteEditor?.configure) globalThis.opcNoteEditor.configure({notify:(text,error)=>notice(text,error)});
    function readoutField(value) {
      if(!value || typeof value!=='object' || typeof value.state!=='string')return null;
      return value;
    }
    function progressField(value) {
      if(!value || typeof value!=='object' || !Number.isSafeInteger(value.indexedBytes) || value.indexedBytes<0)return null;
      return value;
    }
    // The OpenCode conversation header (hidden for Claude): OpenCode, its role and recorded title (else the
    // bare id), the ses_ id with Copy, and Open in CodeNomad through the glance's focus request and status.
    // Rebuilt only when what it shows changes, so a focused button or copy survives the polls.
    function header() {
      const box=$('oc-header');if(!box)return;
      const s=state.session;
      if(!isOpenCode(s)){if(!box.hidden){box.hidden=true;box.replaceChildren();delete box.dataset.signature;}return;}
      const f=state.focus?.sessionId===s.id?state.focus:null,manager=s.manager||null,model=openCodeManagerModel(manager?.model) || s.model;
      const signature=JSON.stringify([s.id,s.title,s.ocRole,s.agent,model,s.directory,s.parentId,f?focusText(f):null,
        manager?[manager.target?.witness,manager.busy,manager.context?.status,manager.context?.usedTokens,manager.context?.window,manager.context?.measuredAt,s.managerIdentityChanged,s.managerError,s.managerReadError]:null]);
      box.hidden=false;if(box.dataset.signature===signature)return;box.dataset.signature=signature;
      const top=element('div',undefined,'oc-header-line'),facts=element('div',undefined,'oc-header-facts');
      const chip=element('span','OpenCode','backend-chip');chip.dataset.backend='opencode';
      chip.title=manager?'A server-validated OpenCode Manager: selecting it targets Send/Refine in the editor':'An OpenCode conversation: view only here';
      const name=element('span',displayName(s),'oc-header-title');name.title=s.title || s.id;
      const copy=element('span','⧉','oc-header-copy');copy.title='Copy '+s.id;copy.setAttribute('aria-label','Copy the OpenCode session id');pressable(copy,()=>copyText(copy,s.id));
      top.append(chip,element('span',roleLabel(s)+':','oc-header-role'),name,element('span',s.id,'oc-header-id'),copy,focusLine(s.id,{directory:s.directory,title:s.title,parentId:s.parentId}));
      if(!s.directory)top.append(element('span','folder not recorded · Open in CodeNomad unavailable','oc-header-missing'));
      text(facts,[manager?'Manager · select to Send/Refine':'view only',s.agent?'agent '+s.agent:'agent unknown',model?'model '+(manager?model:shortModel(model)):'model unknown',s.directory || 'folder unknown',s.parentId?'started by '+s.parentId:null].filter(Boolean).join(' · '));
      facts.title=model || '';
      box.replaceChildren(top,facts);
    }
    // An OpenCode page's display facts only: its busy fact and the same-id sessionInfo (which gives an
    // unlisted child its title and folder); there is no host, incident, target or context state to keep.
    function ocDisclosure(data) {
      const s=state.session,manager=s.manager||null;
      if(Object.hasOwn(data,'busy')){state.ocBusyFact=data.busy===true?true:data.busy===false?false:null;state.ocObservedAt=Number.isFinite(data.observedAt)?data.observedAt*1000:Date.now();s.busy=state.ocBusyFact;}
      if(Object.hasOwn(data,'runningCalls'))state.ocRunningCalls=Array.isArray(data.runningCalls)?data.runningCalls:null;
      const current=ocEvidence(s);runningStrip?.update(current.calls,current.busy,current.at,current.error);
      const info=data.sessionInfo;
      if(info && typeof info==='object' && info.id===s.id) {
        const fact=v=>typeof v==='string' && v?v:null;
        if(fact(info.title) && (info.title!==s.id || !s.title))s.title=info.title;
        for(const key of ['agent','model','directory','parentId'])if(fact(info[key]))s[key]=info[key];
      }
      const model=openCodeManagerModel(manager?.model) || s.model || 'unknown';
      $('history-title').textContent=(manager?'OpenCode Manager · ':'OpenCode · ')+sessionName(s)+(sessionName(s)!==s.id?' · '+s.id:'');
      $('history-source').textContent=`${manager?'OpenCode Manager':'OpenCode'} · ${roleLabel(s)} · ${s.id} · ${s.directory || 'folder unknown'} · agent ${s.agent || 'unknown'} · model ${model}${s.parentId?' · started by '+s.parentId:''}`;
      if(manager) {
        $('history-capabilities').textContent='OpenCode Manager · this row is a root Manager the server validated by its full session id (creation and folder witness); selecting it targets Send/Refine in the editor and your draft stays. Send goes directly to this Manager — its model and context readback are per-Manager, not the global OpenCode quota. Text and thinking appear as each block is stored; tool states follow live. Browsing never sends, launches or resumes anything.'+
          (s.managerIdentityChanged?' The Manager identity changed; select it again before sending.':'')+(s.managerError?' Manager validation failed: '+s.managerError:'');
      } else {
        $('history-capabilities').textContent='View only · an OpenCode conversation is never a Send, Refine or control target here (OpenCode Send mode in the editor is unchanged). Text and thinking appear as each block is stored; tool states follow live. Browsing never sends, launches or resumes anything.'+
          (!manager && s.managerClaim==='row' && s.managerError?' This listed Manager did not validate: '+s.managerError:'');
      }
      const link=$('history-successor');if(link){link.hidden=true;link.textContent='';link.onclick=null;}
      const live=manager?'OpenCode Manager evidence: the server validated this root Manager (creation + folder witness) and reads its busy/idle separately; no Claude host evidence or incidents exist for this backend.':
        'OpenCode reports only busy or idle: no host evidence, ownership or incidents exist for this backend.';
      if($('history-live').textContent!==live)$('history-live').textContent=live;
      $('history-observation').textContent=(manager?'OpenCode Manager · ':'OpenCode · ')+(state.ocBusyFact===true?'busy':state.ocBusyFact===false?'idle':'activity unknown')+
        (manager?' · '+openCodeContextText(manager.context)+' · target '+(openCodeManagerTarget(s)?'validated':'withheld')+(s.managerReadError?' · last read failed: '+s.managerReadError:''):
          ' · read-only')+'; Inspect selects one call in the shared inspector and never changes the target.';
      header();ribbon();controls();activity();
    }
    // A 📦 History conversation's display facts only (its page's same-id sessionInfo fills an OpenCode one's title and
    // folder): read-only by nature, so there is no live, host, incident, target or context state to keep.
    function historyDisclosure(data) {
      const s=state.session,oc=s.archivedBackend==='opencode',info=data.sessionInfo,name=sessionName(s);
      if(oc && info && typeof info==='object' && info.id===s.id)for(const key of ['title','agent','model','directory','parentId'])
        if(typeof info[key]==='string' && info[key] && !(key==='title' && info.title===s.id && s.title))s[key]=info[key];
      header();
      const id=oc?s.id:s.uuid,label=oc?ROLE_BADGE[s.ocRole] || 'OpenCode session':roleLabel(s);
      $('history-title').textContent='📦 '+sessionName(s)+(id && sessionName(s)!==id?' · '+id:'');
      $('history-source').textContent=`📦 History · ${oc?'OpenCode':'Claude'} · ${label} · ${id || name} · ${(oc?s.directory:s.cwd) || 'folder not recorded'}`+
        (s.archived?.archivedAt?' · archived '+clock(s.archived.archivedAt):'');
      $('history-capabilities').textContent='Archived conversation · read-only: its prompts, answers and a one-line preview of each tool call, as archived (no thinking). It is never a Send, Refine or Inspect target and has no context figure.';
      const link=$('history-successor');if(link){link.hidden=true;link.textContent='';link.onclick=null;}
      const live='Read from the 📦 History archive: no live, host or OpenCode evidence applies to it.';
      if($('history-live').textContent!==live)$('history-live').textContent=live;
      $('history-observation').textContent='📦 History · read-only · nothing live is read for this conversation.';
      activity();
    }
    function disclosure(data={}) {
      if(archived(state.session))return historyDisclosure(data);
      if(isOpenCode(state.session))return ocDisclosure(data);
      header();
      const previousState=state.liveState?.state || state.session?.state;
      if(data.hostLaunch || (['launching','initializing'].includes(previousState) && data.liveState?.state==='ready') ||
          Array.isArray(data.incidents) && data.incidents.some(i=>['session_launched','launch','launch_ready'].includes(i?.category)))state.inventoryNextPoll=0;
      if(Object.hasOwn(data,'targetInfo'))state.targetInfo=data.targetInfo;
      if(Object.hasOwn(data,'liveState')){state.liveState=data.liveState;state.liveStateAt=Date.now();}
      if(Object.hasOwn(data,'liveState') && state.session?.source==='host' && role(state.session)==='manager'){state.parentLive=data.liveState;state.parentLiveAt=Date.now();}
      if(state.session) {
        const marks=JSON.stringify([activeNow(state.session),backgroundCount(state.session),[...runningAgents(state.childParent || state.session)]]);
        if(marks!==state.sidebarMarks){state.sidebarMarks=marks;inventory();renderChildren();}
      }
      if(Object.hasOwn(data,'contextReadout')){state.contextReadout=readoutField(data.contextReadout);contextGauge();}
      if(Object.hasOwn(data,'sourceProgress'))state.sourceProgress=progressField(data.sourceProgress);
      if(Object.hasOwn(data,'incidents')){
        const incidents=listField(data.incidents,'incidents').filter(i=>i&&typeof i==='object').slice(-100);
        if(incidents.length!==data.incidents?.length)warn('incidents');
        const incidentKey=i=>JSON.stringify([i.execution_id,i.generation,i.incident_id || i.cursor || JSON.stringify(i)]);
        const seen=new Map(state.incidents.map(i=>[incidentKey(i),i]));
        for(const i of incidents)seen.set(incidentKey(i),i);
        state.incidentOverflow ||= seen.size>100;state.incidents=[...seen.values()].slice(-100);state.incidentsKnown=true;
      }
      const row=state.session || {},info=state.targetInfo || row,host=row.source==='host';
      $('history-source').textContent=`${isAntigravity(row)?'Neon (Antigravity)':'Claude'} · ${roleLabel(row)} · ${row.uuid || 'unknown'} · ${row.source || 'unknown'} · ${row.cwd || 'unknown'}${host?` · ${info.executionId || row.executionId || 'execution unknown'} · generation ${info.generation ?? row.generation ?? 'unknown'}`:''}`;
      $('history-capabilities').textContent=(ended(row)?endedText(row)+' Archived, fully witnessed prose can still be used for Refine.'+(reconnectable(row)?' Send reconnects the conversation.':''):writable(info)?
        (parentEditor?'Live Manager · selecting this row targets Send/Refine in the editor. ':'Live Manager · open the integrated pane to select it for Send. '):host && role(row)==='manager'?
        'Connecting · readiness is checked automatically; your draft stays in the editor. ':'History / context only · no live input authority. ')+
        'Browsing never launches or resumes a process. Inspector, subagent and context-readout notices do not revoke a live Manager’s Send authority.';
      const liveManager=ended(row)?successor(row):null,link=$('history-successor');
      if(link){link.hidden=!liveManager;link.textContent=liveManager?'Select live Manager: '+(liveManager.title || liveManager.executionId):'';
        link.onclick=()=>{const intent=selection.begin('manager'),full=state.inventory.find(r=>r.executionId===liveManager?.executionId) || liveManager;
          if(full.scopes)void browse(full,null,null,{intent});else void list().then(()=>{if(!selection.current(intent))return;const row=state.inventory.find(r=>r.executionId===liveManager?.executionId);if(row)void browse(row,null,null,{intent});});};}
      const text=host?`Host evidence (not inferred busy/idle): ${evidence(state.liveState ?? row.state)}\nIncidents (last 100 observed; earlier evidence remains paged${state.incidentOverflow?'; older observed entries evicted':''}): ${evidence(state.incidents)}`:'Stored history · no host live-state evidence.';
      if($('history-live').textContent!==text)$('history-live').textContent=text;
      const live=state.liveState ?? row.liveState ?? {};
      $('history-observation').textContent=host ? `Host transport: ${evidence(live.state ?? row.state)} · owner: ${evidence(live.owner)} · native retry: ${evidence(live.native_retry_active)} · background unsettled: ${evidence(live.background_unsettled)} · silence: ${evidence(live.silence_observation ?? live.silence)} · incidents shown: ${state.incidentsKnown ? state.incidents.length : 'unknown'}${state.incidentsKnown && state.incidents.length ? ' · '+state.incidents.slice(-3).map(i=>i.category || 'unknown').join(', ') : ''} · task acceptance: unjudged` : 'Stored transcript · live activity and ownership unknown; browsing grants no input authority.';
      activity();
    }
    // The target the selected conversation offers right now: its server witness for a validated OpenCode
    // Manager, else the Claude page's targetRef. Browsing an ordinary OpenCode row never inherits one.
    function selectionTarget() {
      if(isOpenCode(state.session))return openCodeManagerTarget(state.session);
      return state.target;
    }
    function controls() {
      if(sidebarOnly)return;
      $('history-target').disabled=!selectionTarget() || state.blocked;
      $('history-reload').disabled=!state.session;
      const run=snapshot();
      $('history-more').disabled=!run.next || run.loading || state.blocked || !!snapshot().renewal;
      $('history-older').disabled=!state.session || atStart() || state.blocked || !!snapshot().renewal;
      $('history-latest').disabled=!state.session || state.loading || state.blocked || !!snapshot().renewal;
      ribbon();edge();
      // `state.used` is the viewer's resident-row memory (twice the UTF-8 bytes of each
      // mounted row's signature, bounded at 16 MiB) — not the session's context.
      const source=sourceText();
      $('history-window').textContent=`${run.accounting.residentRows} resident events · viewer memory ${run.accounting.residentBytes} bytes (resident rows, not context)${source?' · viewer source '+source:''} · bounded by 16 MiB, no row limit. ${atStart()?'The conversation’s first message is loaded. ':'Scroll up (or ↑ / Load earlier messages) for earlier messages; ⤒ First opens the very start. '}Eviction never changes the held call.`;
    }
    // @beacon[
    //   id=opc-pane@listClaudeInventory,
    //   slice_labels=opc-pane,opc-programs,
    //   kind=ast,
    //   comment=Read the page-local Claude view once, painting the first page at once and the whole list when the walk completes, then follow since every three seconds. Deltas replace executionIds and remove departed rows; every answer renews all held activity observations from rowsAsOf. Full fallback walks never send since; an expired cursor restarts only at the next poll. Native history stays on demand and local cards/family/trimmed keep a separate ten-second cycle. Every accepted page stores the server's observation as state.claudeObservation; a failed read stores an explicit unknown reason.,
    // ]
    async function list(withHistory=false) {
      if(withHistory)return loadNativeHistory();
      if(state.archive)return; // never while 📦 History is the list's source (a resync of a live conversation waits)
      if(state.inventoryBusy)return;
      state.inventoryBusy=true;
      // Bootstrap the independent sidebar cycle once. Later list/delta answers never start these reads.
      if(!state.sidebarStarted){
        state.sidebarStarted=true;state.sidebarNextPoll=Date.now()+10000;
        void loadProgramCards();void loadManagerFamily();void loadTrimmed();
      }
      const selectedView=setView();
      const generation=++state.listGeneration; state.listAbort?.abort(); state.listAbort=new AbortController();
      let since=state.listView===selectedView?state.listVersion:null;
      const rows=[],seen=new Set(),diagnostics=[],first=!state.inventory.length,requestedAt=Date.now();let cursor=null,pages=0,status='',listWindowDays=null,last=null,delta=false;
      // A fallback full answer matches each page against one key set (known) for the list it last read (knownOf): each page is matched against
      // the list as it stands, including the sessions this walk's earlier pages added.
      const key=row=>(row.source || '')+':'+(row.executionId || row.uuid || row.sessionRef);let known=null,knownOf=null;
      try {
        do {
          const route='/api/claude/sessions?details=0&native=0'+
            (cursor?'&cursor='+encodeURIComponent(cursor):since?'&since='+encodeURIComponent(since):'');let data;
          try {data=await json(route+(state.viewSupported.claude?'&view='+selectedView:''),{signal:state.listAbort.signal});}
          catch(e) {if(e.code!==400 || !state.viewSupported.claude)throw e;state.viewSupported.claude=false;data=await json(route,{signal:state.listAbort.signal});}
          if(generation!==state.listGeneration)return; envelope(data);
          if(data.observation && typeof data.observation==='object' && typeof data.observation.status==='string')
            state.claudeObservation=data.observation;
          else state.claudeObservation=null; // no observation = an older server: not degraded evidence, never a stale unknown kept alive
          last=data;delta=data.delta===true;
          // Foreign/expired versions and oversized deltas become full lists. Their next pages use only cursor.
          if(!delta){since=null;state.listVersion=null;}
          // A page may hold any number of rows (the server chooses its page size; pageTransport's byte limit still applies).
          if(!Array.isArray(data.sessions) || (data.hasMore && !ref(data.nextCursor)))throw new Error('invalid inventory page');
          if(data.hasMore && (data.nextCursor===cursor || seen.has(data.nextCursor)))throw new Error('inventory cursor did not advance; refresh scan');
          for(const row of data.sessions) {
            if(!ref(row.sessionRef) || !Array.isArray(row.scopes))throw new Error('invalid session identity');
          }
          if(pages===0){paintHostLoad(data.hostLoad);paintReaping(data.reaping);}
          if(pages===0)listWindowDays=typeof data.listWindowDays==='number' && Number.isFinite(data.listWindowDays) && data.listWindowDays>0?data.listWindowDays:null;
          rows.push(...data.sessions);diagnostics.push(...(Array.isArray(data.diagnostics)?data.diagnostics:[]));status=data.status;
          if(first && !delta){
            const observed=typeof data.host?.rowsAsOf==='number'?data.host.rowsAsOf*1000:requestedAt,note=listHostText(data.host);
            for(const row of data.sessions)if(row.source==='host')state.hostActivity.set(row.executionId,{row,at:observed});
            state.hostActivityAt=observed;state.hostActivityFailure=note?{at:Date.now(),error:note}:null;
          }
          cursor=data.hasMore?data.nextCursor:null;if(cursor)seen.add(cursor);
          pages++;
          if(delta)break; // deltas are one answer, never a paged walk
          // The first scan paints its first page at once (highest-priority rows first), then collects the remaining
          // pages without mid-walk rebuilds and paints the whole list when the walk completes (or fails). A refresh
          // replaces it only when complete, but a session it has not listed yet is added as soon as its page arrives:
          // nothing is removed or replaced until the walk completes.
          if(first && cursor && pages===1) {
            state.inventory=rows.slice();state.listWindowDays=listWindowDays;state.listPartial=true;inventory();
          }
          else if(!first && cursor) {
            if(knownOf!==state.inventory){known=new Set(state.inventory.map(key));knownOf=state.inventory;}
            const fresh=data.sessions.filter(row=>!known.has(key(row)));
            if(fresh.length){state.inventory=[...state.inventory,...fresh];knownOf=state.inventory;for(const row of fresh)known.add(key(row));inventory();}
          }
          if(cursor)await new Promise(resolve=>setTimeout(resolve,0));
        } while(cursor);
        let changed=!delta || rows.length>0;
        if(delta) {
          const held=new Map(state.inventory.filter(row=>row.source==='host').map(row=>[row.executionId,row]));
          for(const sid of last.removed || [])if(held.delete(sid))changed=true;
          for(const row of rows)held.set(row.executionId,row);
          state.inventory=[...held.values(),...state.nativeHistory];
        } else {
          const ids=new Set(rows.map(row=>row.sessionRef));
          state.inventory=[...rows,...state.nativeHistory.filter(row=>!ids.has(row.sessionRef))];
        }
        state.listWindowDays=listWindowDays;state.listPartial=false;
        state.listVersion=typeof last?.version==='string'?last.version:null;state.listHostGapSince=null;
        changed=observeHostList(last,state.inventory,requestedAt) || changed;
        state.listView=selectedView;if(changed)inventory();
        const note=listHostText(last?.host);
        message('sessions-status',note || `${status} · ${state.inventory.length} sessions · host inventory; stored native history loads on request (${delta?'following changes':pages+' server page'+(pages===1?'':'s')})\n`+diagnostics.map(x=>x.status||x.error).join('\n'),!!note);
      } catch(e) {if(generation===state.listGeneration){
        // A failed read is an explicit unknown feed state, never a silent live one.
        state.claudeObservation={status:'unknown',reasons:[String(e?.message || e || 'Claude inventory unavailable')]};
        if(pages===0){paintHostLoad(null);paintReaping(null);}
        if(first && rows.length){state.inventory=rows;state.listWindowDays=listWindowDays;inventory();}
        state.hostActivityFailure={at:Date.now(),error:'List read: '+String(e.message || e)};inventory();
        if(e.code===409)state.listVersion=null; // only the ordinary next poll may restart an expired walk
        const gap=slowRead(e)==='host';
        if(gap)state.listHostGapSince ??= Date.now();
        const reason=gap?'Claude host not answering since '+clock(state.listHostGapSince/1000)+' (a restart takes about 10 s)':'List read: '+e.message;
        message('sessions-status',reason+(state.inventoryAt?' · showing the list as of '+clock(state.inventoryAt/1000):' · no earlier complete list read')+' · ⟳ starts a new scan.',true);}}
      if(generation===state.listGeneration){
        state.inventoryBusy=false;state.inventoryNextPoll=Date.now()+3000;controls();}
    }
    // @beacon[
    //   id=opc-pane@loadNativeHistory,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=The deliberate native transcript scan is a separate source from the host store walk. One native scan at a time joins only its transcript rows into the current live list, so three-second host deltas keep running and a slow native answer never replaces fresher host facts. A source/view switch cancels the scan; no native retry or background scan is added.,
    // ]
    async function loadNativeHistory() {
      if(state.archive || state.nativeScan)return;
      const scan={abort:new AbortController(),source:state.sourceGeneration,view:state.view};state.nativeScan=scan;
      const current=()=>state.nativeScan===scan && scan.source===state.sourceGeneration && !state.archive && scan.view===state.view;
      const rows=[],seen=new Set();let cursor=null;
      try {
        do {
          const data=await json('/api/claude/sessions?details=0&native=1&view='+scan.view+
            (cursor?'&cursor='+encodeURIComponent(cursor):''),{signal:scan.abort.signal});
          if(!current())return;
          envelope(data);
          if(!Array.isArray(data.sessions) || data.hasMore && (!ref(data.nextCursor) || seen.has(data.nextCursor)))
            throw new Error('invalid native inventory page');
          rows.push(...data.sessions.filter(row=>row.source!=='host'));
          cursor=data.hasMore?data.nextCursor:null;if(cursor)seen.add(cursor);
          if(cursor)await new Promise(resolve=>setTimeout(resolve,250));
        } while(cursor);
        if(!current())return;
        state.nativeHistory=rows;state.nativeHistoryLoaded=true;
        state.inventory=[...state.inventory.filter(row=>row.source==='host'),...rows];inventory();
      }catch(e){if(current())message('sessions-status','Stored native history: '+e.message+' · last rows retained',true);}
      finally{if(state.nativeScan===scan)state.nativeScan=null;}
    }
    function listHostText(host) {
      const at=clock(host?.rowsAsOf);
      if(host?.state==='not-answering')return 'Claude host not answering since '+clock(host.since)+' (a restart takes about 10 s) · showing the list as of '+at;
      if(host?.state==='filling')return 're-reading the Claude list · showing the list as of '+at;
      if(host?.state==='stalled')return "list as of "+at+" · the App's reader is behind";
      return '';
    }
    // @beacon[
    //   id=opc-pane@observeHostList,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Adopt the follower observation from the list answer for every held host row, not just changed rows. A host gap/refill or the App's stalled reader makes running claims unknown with the contract's words; no activity request or guessed live fact.,
    // ]
    function observeHostList(data,rows,fallbackAt) {
      const error=listHostText(data?.host),previous=state.hostActivityFailure?.error || '';
      const at=typeof data?.host?.rowsAsOf==='number'?data.host.rowsAsOf*1000:fallbackAt;
      state.hostActivityFailure=error?{at:Date.now(),error}:null;
      state.hostActivityAt=at;state.inventoryAt=at;
      const held=new Map();
      for(const row of rows)if(row.source==='host')held.set(row.executionId,{row,at});
      state.hostActivity=held;
      return previous!==error;
    }
    // @beacon[
    //   id=opc-pane@setView,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The sole page-local view setter/readback: week/month/all, or 📦 History (its one branch, first: the archive becomes the list's source through useSource and page 1 is read again); reload defaults to week, no URL/storage/server preference. A switch supersedes old reads and starts the two live inventories independently (leaving History empties the archive's rows first); the conversation and Send target never change.,
    // ]
    function setView(next) {
      if(next===undefined)return state.view;
      if(next==='history'){state.view=next;if($('sessions-view'))$('sessions-view').value=next;useSource(true);return historyPage();}
      if(!['week','month','all'].includes(next))return Promise.resolve(false);
      if(state.archive)useSource(false); // back from 📦 History: the live list fills as its first pages arrive
      state.view=next;if($('sessions-view'))$('sessions-view').value=next;
      state.nativeScan?.abort.abort();state.nativeScan=null;
      state.listAbort?.abort();state.listGeneration++;state.inventoryBusy=false;state.listVersion=null;
      state.ocAbort?.abort();state.ocGeneration++;state.ocBusy=false;
      state.groupShown.clear();state.inventoryNextPoll=0;state.ocNextPoll=0;
      return Promise.all([list(),ocList()]);
    }
    // @beacon[
    //   id=opc-pane@useSource,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=The ONE live/History source switch freezes also-live identities supersedes reads and clears row/detail caches and open menus/cards. History shares session stars, session notes and bookmarks but hides Running, Pinned only and the ⏳/🔓 seal filters (History keeps its read-only 🔒 Sealed). Program stars, Undo and the seal paused bar stay live-only; cards stay read-only. Marks and local cards refresh without live reads. Conversation/Send unchanged.,
    // ]
    function useSource(history) {
      closeActionMenu();closeProgramCards();
      const liveUnits=state.archive?.liveUnits || new Set([
        ...(state.tree?.programs || []).map(p=>'program:'+p.core),
        ...state.inventory.map(starKey).filter(Boolean),...state.oc.rows.map(row=>'session:opencode:'+row.id)]);
      state.listAbort?.abort();state.listGeneration++;state.inventoryBusy=false;state.listVersion=null;state.familyVersion=null;
      state.nativeScan?.abort.abort();state.nativeScan=null;
      state.ocAbort?.abort();state.ocGeneration++;state.ocBusy=false;
      state.archive?.abort.abort();state.sourceGeneration++;
      Object.assign(state,{inventory:[],nativeHistory:[],nativeHistoryLoaded:false,listWindowDays:null,inventoryAt:0,listPartial:false,listView:null,
        oc:{rows:[],status:'loading',error:null,stale:false},hostActivity:new Map(),hostActivityAt:0,hostActivityFailure:null,ocActivity:null,ocActivityShown:null});
      for(const cache of [state.glances,state.claudeTurns,state.ocTurns,state.tele,state.teleReads,state.groupShown])cache.clear();
      if(state.glanceLarge)closeLargeGlance();
      state.archive=history?{units:[],seen:new Set(),liveUnits,next:null,more:false,busy:false,error:null,total:null,status:null,lastSweepAt:null,abort:new AbortController()}:null;
      for(const button of doc.querySelectorAll('.program-cards-open'))button.hidden=!!history;
      // 📦 History hides live-only filters and keeps the read-only 🔒 Sealed choice.
      for(const value of ['showcase',RUNNING_FILTER,'seal:unfinished','seal:finished']){const option=$('sessions-role').querySelector('option[value="'+value+'"]');if(option){option.hidden=!!history;option.disabled=!!history;}}
      state.seals.preview=null;
      paintProgramCards(true);paintSealPaused();favoritesLabel();
      paintHostLoad(null);paintReaping(null);
      const native=$('sessions-native-history');if(native)native.hidden=!!history; // unmanaged transcripts of the live stores only
      inventory();sidebarFreshness();
      if(history)void loadProgramCards();
    }
    // @beacon[
    //   id=opc-pane@historyRows,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=The one archived-row ingestion for paged units and show-starred key/unit reads: validate the History envelope deduplicate canonical keys and fill the existing telemetry/turn caches. Full-unit identities join the existing page inventory without moving its cursor; no live reads or mark writes.,
    // ]
    function historyRows(data,units=data?.units || []) {
      const h=state.archive;
      if(!h || data?.schemaVersion!==1 || data.backend!=='history' || !['complete','empty'].includes(data.status) ||
          !Array.isArray(data.claude) || !Array.isArray(data.opencode))throw Error('invalid History rows');
      const now=Date.now(),have=new Set([...state.inventory,...state.oc.rows].map(r=>r.archived?.key));
      const fresh=units.filter(u=>typeof u?.unit==='string' && !h.seen.has(u.unit));for(const u of fresh)h.seen.add(u.unit);
      const claude=data.claude.filter(r=>archived(r) && ref(r.sessionRef) && Array.isArray(r.scopes) && !have.has(r.archived?.key));
      const opencode=data.opencode.filter(r=>archived(r) && /^ses_[A-Za-z0-9]{8,64}$/.test(r.id || '') && !have.has(r.archived?.key));
      for(const r of [...claude,...opencode]){const sid=r.executionId || r.id;if(typeof sid==='string' && Array.isArray(r.telemetry?.segments))state.tele.set(sid,r.telemetry);}
      for(const r of opencode){const f=r.turnFacts;if(f?.status==='complete')state.ocTurns.set(r.id,{data:{firstAt:f.firstAt,lastAt:f.lastAt},sig:ocTurnSig(r),at:now});}
      if(data.claude.length || data.opencode.length)h.units.push(...fresh);
      state.inventory=[...state.inventory,...claude];state.oc={rows:[...state.oc.rows,...opencode],status:'complete',error:null,stale:false,observedAt:now};
      state.inventoryAt=now;state.listWindowDays=null;
    }
    // @beacon[
    //   id=opc-pane@historyPage,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=Reads the next whole-unit History page newest first and joins it through historyRows, deduplicating units or rows already reached by show-starred without skipping unmarked members or moving the page cursor. Stored detail caches only; no live reads and a source switch drops late answers.,
    // ]
    async function historyPage() {
      const h=state.archive;if(!h || h.busy || (h.status && !h.more))return false;
      h.busy=true;h.error=null;sidebarFreshness();
      try {
        const data=await json('/api/history/programs'+(h.next?'?'+new URLSearchParams({before:h.next}):''),{signal:h.abort.signal},Infinity);
        if(state.archive!==h)return false;
        if(!data || data.schemaVersion!==1 || data.backend!=='history' || !['complete','empty'].includes(data.status) || !Array.isArray(data.units) ||
          !Array.isArray(data.claude) || !Array.isArray(data.opencode) || (data.hasMore && !ref(data.nextBefore)))throw new Error('invalid History page');
        historyRows(data);
        Object.assign(h,{next:data.hasMore?data.nextBefore:null,more:!!data.hasMore,status:data.status,total:data.total || null,lastSweepAt:data.archive?.lastSweepAt ?? null});
        message('sessions-status','📦 History · '+data.status+' · '+h.units.length+' of '+(data.total?.units ?? '?')+' units loaded · '+(data.total?.sessions ?? '?')+' sessions archived · newest first');
        return true;
      } catch(e) {if(state.archive===h)h.error=String(e.message || e).slice(0,200);return false;}
      finally {if(state.archive===h){h.busy=false;inventory();sidebarFreshness();}}
    }
    function reset() {
      clearTimeout(state.targetAction?.timer);state.targetAction=null;
      state.generation++;model.close();state.blocked=false;
      state.leaf=null;state.target=null;
      state.warnings.clear();roundsOwner?.reset();state.newCount=0;state.accepted=null;state.pending=null;state.failed=null;state.queued=null;
      state.failures=0;state.nextPoll=0;
      state.liveState=null;state.incidents=[];state.incidentsKnown=false;state.incidentOverflow=false;state.targetInfo=null;state.observationError=null;
      state.sessionCard=null;state.cardEventsDue=false;
      state.contextReadout=null;state.sourceProgress=null;state.indexLimit=null;state.blockedReason=null;
      state.ocBusyFact=null;state.ocObservedAt=null;state.ocRunningCalls=null;state.ocManagerBusy=false;state.ocManagerNextPoll=0;runningStrip?.update(null,false,null,null);
      state.renewalSince=null;state.resyncWarn=null;state.catchingUp=null;state.rowsUnreadable=false;
      state.subagentActivity.clear();state.agents.clear();state.runs.clear();state.lastJump=null;roundsPanel(false);
      state.readingWidth=0;state.readingOwnTop=null;pendingReadingWrite=null; // model.close already discarded the old reading point
      if(anchorResidual){anchorResidual=0;$('history-events').style.marginTop='';}
      state.scrollIntent=0;
      $('history-events').replaceChildren();$('history-viewport').scrollTop=0; controls();
    }
    function viewIdOfSession(session,scope,leaf) {
      return globalThis.opcConversationSelection.viewIdOf(bindingIdentity(session,scope,leaf));
    }
    function autoTargets(session,scope) {
      scope=scope || session.scopes?.find(x=>x.label==='main') || session.scopes?.[0];
      return (!isOpenCode(session) && !archived(session) && parentEditor && !!scope && scope.label==='main' &&
        session.source==='host' && role(session)==='manager' && (!ended(session) || reconnectable(session))) ||
        (isOpenCode(session) && !!session.managerClaim);
    }
    function chooseTarget({target,intent,selectionRevision}) {
      // The deliberate choice reaches the editor in this same click task, before either backend's validation
      // await: the editor retires the older Manager for new Sends now and records this choice (E1, E6).
      const intended=isOpenCode(target.session)?{backend:'opencode',sessionId:target.session.id}:
        ref(target.session.targetRef)?{backend:hostBackend(target.session),targetRef:target.session.targetRef}:null;
      if(intended && Number.isSafeInteger(selectionRevision)) {
        clearTimeout(state.targetAction?.timer);state.targetAction=null; // an earlier choice's action never posts after this press
        targetIntent(selectionRevision,intended);
      }
      if(isOpenCode(target.session)) {
        // Attachment idles the presenter, not a deliberate Manager choice's existing validation.
        // Validate the mounted session, which need not be the fresh object made by openOpenCode.
        if(selection.attached(target.viewId) && viewIdOfSession(state.session,state.scope,state.leaf)===target.viewId)
          void validateOpenCodeManager(state.session,state.generation,{autoTarget:true,intent});
      } else if(ref(target.session.targetRef))useTarget(target.session.targetRef,true);
    }
    function settleTarget({target}) {
      if(!isOpenCode(target.session) && state.session===target.session && !target.session.targetRef && state.target && !state.targetAction)useTarget(state.target,true);
    }
    // @beacon[
    //   id=opc-pane@browse,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The desktop open adapter: reject a superseded supplied intent before any shell change, preserve History conversion and the view-only mark, and give cached recorded facts the target's current canonical view identity. Auto-targeting Managers use the owner's target handoff; read-only opens never do. Same-view reselect keeps the loaded model and a deliberate OpenCode Manager choice still validates its Send handoff without presenting again; explicit Reload opens anew. No browsing wakes a process.,
    // ]
    function browse(session, scope=null, leaf=null, {readOnly=false,intent=null,reload=false}={}) {
      if(intent && !selection.current(intent))return Promise.resolve({outcome:'superseded',intent});
      if(archived(session) && session.backend!=='history')session=historySession(session);
      const identity=identityOf(session);
      if(readOnly)state.viewOnly=identity;else if(state.viewOnly && state.viewOnly!==identity)state.viewOnly=null;
      const viewOnly=state.viewOnly===identity;
      const s=scope || session.scopes?.find(x=>x.label==='main') || session.scopes?.[0];
      const target={...bindingIdentity(session,s,leaf),viewId:viewIdOfSession(session,s,leaf),session,shellScope:s,facts:session};
      // Cached descriptors retain recorded facts across scope changes, not the old scope's view identity.
      target.facts={...session,descriptor:{...describe(session,target),viewId:target.viewId,sessionKey:target.sessionKey}};
      return !viewOnly && autoTargets(session,s) ? selection.chooseManager(target,{intent,reload}) :
        selection.chooseView(target,{readOnly:viewOnly,intent,reload});
    }
    // @beacon[
    //   id=opc-pane@presentSelection,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=The selection owner's presentation adapter: resident opens enter the viewer synchronously; successful exact bindings build the addressed session and mark read-only views before presentation. Refreshed descriptor facts repaint the ribbon only for the same canonical view.,
    // ]
    function presentSelection(p) {
      if(p.phase==='descriptor') {
        if(state.session && viewIdOfSession(state.session,state.scope,state.leaf)===p.target.viewId) {
          state.session.descriptor=p.descriptor;ribbon();
        }
      } else if(p.phase==='open') {
        const session=p.target.session || sessionFromBinding(p.target,p.binding,p.descriptor);
        if(!p.target.session && p.readOnly)state.viewOnly=identityOf(session);
        return presentView(session,p.target.shellScope || session.scopes[0],p.target.leaf,{readOnly:p.readOnly,intent:p.intent});
      }
    }
    // @beacon[
    //   id=opc-pane@sessionFromBinding,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=Builds the exact read-only viewer session from binding handles and recorded descriptor facts. Claude children retain their own structural identity; History goes through historySession, OpenCode keeps its recorded row facts, and a known saved program survives an uninformative binding.,
    // ]
    function sessionFromBinding(target,binding,descriptor) {
      const title=descriptor.title || target.facts?.title || null;
      const program=descriptor.program ?? target.facts?.program ?? null;
      const role=descriptor.roleFacts.role==='unknown'?null:descriptor.roleFacts.role;
      if(target.projection==='opencode')return {...openCodeSession(target.sessionKey.slice(9)),program};
      const scopes=[{label:target.scope || 'main',scopeRef:binding.scopeRef}];
      if(target.projection==='history')return historySession({archived:{key:target.sessionKey},key:target.sessionKey,
        id:target.sessionKey.startsWith('opencode:')?target.sessionKey.slice(9):null,
        sessionRef:binding.sessionRef,scopes,title,role,program,descriptor});
      if(target.sessionKey.startsWith('antigravity:agy-')) {
        const uuid=target.sessionKey.slice('antigravity:agy-'.length);
        return {...(target.facts || {}),backend:'antigravity',sessionRef:binding.sessionRef,scopes,
          source:'host',executionId:binding.executionId ?? target.facts?.executionId ?? ('agy-'+uuid),
          generation:binding.generation ?? null,uuid,parentUuid:null,agentId:null,role,
          roleSource:descriptor.roleFacts.provenance,title,program,descriptor,targetRef:null};
      }
      const key=target.sessionKey.slice('claude:cc-'.length),at=key.indexOf('/agent-');
      const parentUuid=at<0?null:key.slice(0,at),agentId=at<0?null:key.slice(at+7),uuid=at<0?key:null;
      return {...(target.facts || {}),sessionRef:binding.sessionRef,scopes,
        source:target.projection==='host'?'host':target.facts?.source || 'native',
        executionId:binding.executionId ?? target.facts?.executionId ?? null,generation:binding.generation ?? null,
        uuid,parentUuid,agentId,role:agentId?'subagent':role,roleSource:descriptor.roleFacts.provenance,
        title,program,descriptor,targetRef:null};
    }
    // @beacon[
    //   id=opc-pane@presentView,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Presents either backend in the one viewer, newest Following on a switch; preserve the Manager family and clear a different conversation's held tool. The selection owner alone drives Claude automatic targeting; existing OpenCode validation retains its own target path under this open's intent. Detach before reset and attach after the current open, with latest-intent checks before settlement and the Following kick. History stays read-only and no browsing wakes a process.,
    // ]
    async function presentView(session,scope,leaf,{readOnly,intent}) {
      const childGeneration=state.childGeneration;
      // A glance away from the default group remembers that visible group too, not just an explicit Manager click.
      if(!state.topManager)state.topManager=selectedManager();
      const viewOnly=state.viewOnly===identityOf(session);
      if(isOpenCode(session) || archived(session) || isAntigravity(session) || session?.capabilities?.subagents===false) {
        // An OpenCode or archived conversation watches no native subagents: the Claude parent and its in-flight child reads go.
        if(state.childParent){state.childParent=null;state.children=[];state.childNext=null;state.childNextPoll=0;state.childPaged=false;state.childGeneration++;
          state.parentLive=null;state.parentLiveAt=0;renderChildren();}
      } else if(role(session)!=='subagent' && state.childParent?.sessionRef!==session.sessionRef) {
        state.childParent=session;state.children=[];state.childNext=null;state.childNextPoll=0;state.childPaged=false;state.childGeneration++;
        state.parentLive=null;state.parentLiveAt=0;
        renderChildren();
      } else if(role(session)==='subagent' && state.childParent?.uuid!==session.parentUuid) {
        state.childParent=session;state.children=[];state.childNext=null;state.childNextPoll=0;state.childPaged=false;state.childGeneration++;
        state.parentLive=null;state.parentLiveAt=0;
        renderChildren();
      }
      // Opening a different conversation lands on its newest turn, following, whatever the
      // last one was doing; a reload of the same conversation keeps Dan's choice.
      const switched=state.session?.sessionRef!==session.sessionRef || isOpenCode(state.session)!==isOpenCode(session);
      for(const id of selection.snapshot().attached)selection.detach(id);
      reset();state.session=session;state.scope=scope || session.scopes.find(x=>x.label==='main') || session.scopes[0];
      const openedCardId=cardIdOf(session);
      state.sessionCard=openedCardId?(state.cardsById.get(openedCardId) || null):null;
      syncCards();
      if(switched)model.setFollow(true);
      leaveHeld(); // the tool pane's call belongs to the conversation it was clicked in
      $('history-title').textContent=sessionName(session)+(session.uuid && sessionName(session)!==session.uuid?' · '+session.uuid:'');ribbon();
      if(isManagerRow(session))state.topManager=session;
      if(childGeneration!==state.childGeneration){state.childError=null;state.childLoaded=false;message('subagents-status','');}
      reveal(session);disclosure();inventory();renderChildren();
      if(isManagerRow(session) && globalThis.opcManagerOrder?.parse(...managerNames(session)))void loadManagerFamily();
      syncV2Selection();
      const scopes=doc.createDocumentFragment();for(const item of session.scopes){const opt=element('option',item.label);opt.value=item.scopeRef;scopes.append(opt);}
      $('history-scope').replaceChildren(scopes);$('history-scope').value=state.scope?.scopeRef || '';
      if(!state.scope){message('history-status','No supported scope; inspect inventory diagnostics.',true);return {outcome:'unavailable'};}
      state.leaf=leaf;
      // A claimed OpenCode Manager is validated by its full sid in its own GET, beside the history read:
      // an empty or still-loading conversation is still usable as a target.
      const managerCheck=isOpenCode(session) && !!session.managerClaim ? validateOpenCodeManager(session,state.generation,{autoTarget:!viewOnly,intent}) : null;
      await model.open({binding:viewBinding(),viewId:identityOf(session)});
      if(!selection.current(intent))return {outcome:'superseded'};
      selection.attach(viewIdOfSession(session,scope,leaf),model);
      if(managerCheck)await managerCheck;
      if(!selection.current(intent))return {outcome:'superseded'};
      // Following: the next poll tick pages on to the newest turn instead of resting on page one.
      if(state.follow && state.session===session && state.next && !state.indexingContinuation)state.nextPoll=0;
    }
    // @beacon[
    //   id=opc-pane@openCodeSession,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Builds the viewer's OpenCode conversation object from a sidebar row, a bare ses_ id (listed or not) or the conversation on screen: backend and source opencode, one main scope, every Claude capability and identity absent (no targetRef, execution, generation, uuid, parent uuid or agent id), recorded display and role facts only (title else the id; agent/model/folder/parent else null; the listed row's or the given row's role word and kind, and a known program). A row that claims a genuine root Manager (manager:true/kind manager) or a bare sid is marked for the server's full-id validation; the claim never becomes an ocRole or a role fact, manager stays null and every capability stays false until that validation answers.,
    // ]
    function openCodeSession(rowOrId) {
      const given=rowOrId && typeof rowOrId==='object'?rowOrId:null,id=given?given.id:rowOrId;
      if(typeof id!=='string' || !/^ses_[A-Za-z0-9]{8,64}$/.test(id))throw new Error('not an OpenCode session id: '+String(id).slice(0,80));
      const listed=state.oc.rows.find(r=>r.id===id),node=state.tree?.byId.get(id);
      const fact=key=>[listed?.[key],given?.[key]].find(v=>typeof v==='string' && v) || null;
      const busy=[listed?.busy,given?.busy].find(v=>typeof v==='boolean');
      const claimed=openCodeManagerClaim(given || listed),claim=claimed?'row':typeof rowOrId==='string'?'id':given?.managerClaim || null;
      const ocRole=node?.backend==='opencode'?nodeRole(node):typeof given?.ocRole==='string'?given.ocRole:null;
      return {backend:'opencode',source:'opencode',id,sessionRef:id,scopes:[{label:'main',scopeRef:'main'}],
        capabilities:{history:false,nativeInput:false,controls:false,subagents:false,reconnect:false},
        title:fact('title') || id,agent:fact('agent'),model:fact('model'),directory:fact('directory'),parentId:fact('parentId'),busy:busy ?? null,
        program:[listed && sessionProgram(listed),given && sessionProgram(given),given?.program].find(v=>/^[A-Z0-9]{6}$/.test(v || '')) || null,
        role:[listed?.role,given?.role].find(v=>typeof v==='string' && v) || null,
        kind:[listed?.kind,given?.kind].find(v=>typeof v==='string' && v) || null,
        manager:null,target:null,managerClaim:claim,managerError:null,managerIdentityChanged:false,ocRole};
    }
    // @beacon[
    //   id=opc-pane@historySession,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=Build the read-only History conversation for Claude OpenCode or Neon from its permanent archived key and stored handles; preserve the recorded role and program without a live target or Manager claim, and retain the actual backend label while reads stay on the existing History route.,
    // ]
    function historySession(row) {
      // The archived key names the backend; the host-shaped transport lane also carries Neon.
      const oc=String(row.archived?.key || '').startsWith('opencode:'),node=oc?state.tree?.byId.get(row.id):null;
      const program=/^[A-Z0-9]{6}$/.test(row.program || '')?row.program:/^[A-Z0-9]{6}$/.test(row.lineage?.program || '')?row.lineage.program:null;
      return {...row,backend:'history',storeRef:'history',key:row.archived.key,archivedBackend:row.archived.key.split(':')[0],id:oc?row.id:null,
        title:oc?row.title || row.id:row.title,ocRole:oc?(node?.backend==='opencode'?nodeRole(node):row.ocRole || null):null,program,
        targetRef:null,manager:null,managerClaim:null};
    }
    // @beacon[
    //   id=opc-pane@openArchived,
    //   slice_labels=opc-pane,opc-history,
    //   kind=ast,
    //   comment=An archived tool call's ↳ child link: the press takes a selection intent and one GET /api/history/sessions?keys= for that archived key, then the child opens read-only in the same viewer (browse) under that same intent. An answer the press no longer owns returns silently before any notice, and the notice line speaks only while the press is current; a key the archive does not hold says so in the notice line, and nothing live is read.,
    // ]
    async function openArchived(key,{intent=null}={}) {
      if(sidebarOnly || !HISTORY_KEY.test(key || ''))return;
      try {
        const data=await json('/api/history/sessions?'+new URLSearchParams({keys:key}),{},Infinity);
        if(intent && !selection.current(intent))return;
        if(!data || data.schemaVersion!==1 || data.backend!=='history' || !Array.isArray(data.claude) || !Array.isArray(data.opencode))throw new Error('invalid History answer');
        const row=[...data.claude,...data.opencode].find(r=>archived(r) && r.archived?.key===key && ref(r.sessionRef) && Array.isArray(r.scopes) && r.scopes.length);
        if(!row){notice('That child conversation is not in 📦 History ('+key.slice(key.indexOf(':')+1)+').',true);return;}
        showPane('conversation');await browse(historySession(row),null,null,{intent});
      } catch(e) {if(!intent || selection.current(intent))notice('Cannot open that archived conversation: '+e.message,true);}
    }
    // A root-Manager GET is adoption-ready only when it names this exact full sid and witness with Send authority.
    function openCodeManagerData(data,sid) {
      return !!data && data.schemaVersion===1 && data.backend==='opencode' && data.sessionId===sid &&
        data.target?.backend==='opencode' && data.target.sessionId===sid && /^[a-f0-9]{64}$/.test(data.target.witness || '') &&
        data.capabilities?.send===true;
    }
    // A genuine Manager that no longer validates (a replaced identity, or no longer a root Manager) loses
    // Send authority at once; its facts stay visible and a deliberate reselection can validate it again.
    function revokeOpenCodeManager(session,message) {
      session.managerIdentityChanged=true;session.target=null;
      session.capabilities={...session.capabilities,send:false,control:false,context:false};
      session.managerError=String(message || 'OpenCode Manager authority changed').slice(0,200);
    }
    // Adopt one server-validated Manager readback: its witness, model readback, per-Manager context and
    // target capability. A changed witness (a replaced session) never reuses the old target.
    function applyOpenCodeManager(session,data,{autoTarget=false}={}) {
      const prior=session.manager,changed=!!session.managerIdentityChanged || (!!prior?.target && prior.target.witness!==data.target.witness);
      session.managerIdentityChanged=changed;session.target=changed?null:data.target;
      session.manager={...data,context:data.context && typeof data.context==='object'?data.context:null};
      session.capabilities={...session.capabilities,
        send:data.capabilities?.send===true,control:data.capabilities?.control===true,context:data.capabilities?.context===true};
      session.ocRole='manager';session.managerError=null;session.managerReadError=null;session.managerReadAt=Date.now();
      if(typeof data.title==='string' && data.title)session.title=data.title;
      for(const key of ['agent','directory'])if(typeof data[key]==='string' && data[key])session[key]=data[key];
      if(Number.isFinite(data.createdAt))session.createdAt=data.createdAt;
      if(typeof data.busy==='boolean' || data.busy===null)session.busy=data.busy ?? null;
      if(Number.isFinite(data.observedAt)){state.ocObservedAt=data.observedAt*1000;state.ocBusyFact=typeof data.busy==='boolean'?data.busy:null;}
      disclosure();controls();contextGauge();
      if(autoTarget && parentEditor && !state.targetAction && openCodeManagerTarget(session))useTarget(session.target,true);
      return true;
    }
    // @beacon[
    //   id=opc-pane@validateOpenCodeManager,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=GET-only validation of an OpenCode Manager by its full sid, beside a new history read or on a deliberate same-view attachment. Only the current selection intent and mounted session may adopt the witness, model and context or reach the existing parent editor handoff; view-only opens pass autoTarget false. A deliberate choice that finds no Manager, or whose witness changed, is withdrawn through the editor's bridge with its own selectionRevision; other answers and failures keep the editor target untouched. Never launches, resumes, sends or controls anything.,
    // ]
    async function validateOpenCodeManager(session,generation,{autoTarget=true,intent=null}={}) {
      try {
        const data=await json('/api/opencode/manager?'+new URLSearchParams({id:session.id}));
        if(generation!==state.generation || state.session!==session || (intent && !selection.current(intent)))return false;
        if(!openCodeManagerData(data,session.id))throw new Error('OpenCode Manager response schema/identity mismatch');
        const applied=applyOpenCodeManager(session,data,{autoTarget});
        // A changed witness leaves no target: this press's own choice is withdrawn through the bridge.
        if(autoTarget && intent && selection.current(intent) && !openCodeManagerTarget(session))
          targetIntent(selection.snapshot().selectionRevision,null);
        return applied;
      } catch(e) {
        if(generation===state.generation && state.session===session && (!intent || selection.current(intent))) {
          session.managerError=String(e.message || e).slice(0,200);
          const authority=e.code===409 && (e.status==='not-manager' || e.status==='identity');
          if(authority && session.manager)revokeOpenCodeManager(session,e.message);
          // A row that claimed a Manager but did not validate says so; an ordinary bare sid stays plain view-only.
          if(session.managerClaim==='row' || session.manager){disclosure();controls();}
          // The press's choice found no Manager: withdraw it through the bridge, never leave it pending without end.
          if(autoTarget && intent && selection.current(intent))targetIntent(selection.snapshot().selectionRevision,null);
        }
        return false;
      }
    }
    // @beacon[
    //   id=opc-pane@pollOpenCodeManager,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The selected validated OpenCode Manager's own two-second GET: refresh busy/idle, model and the newest measured call's occupancy without another target action or any Claude read; failures keep the last facts and say the read failed, and a changed witness drops Send authority rather than reusing it.,
    // ]
    async function pollOpenCodeManager() {
      const session=state.session,generation=state.generation;
      if(!session || !isOpenCode(session) || !session.manager || state.ocManagerBusy)return;
      state.ocManagerBusy=true;
      try {
        const data=await json('/api/opencode/manager?'+new URLSearchParams({id:session.id}));
        if(generation!==state.generation || state.session!==session)return;
        if(!openCodeManagerData(data,session.id))throw new Error('OpenCode Manager response schema/identity mismatch');
        applyOpenCodeManager(session,data,{autoTarget:false});
      } catch(e) {
        if(generation===state.generation && state.session===session){
          session.managerReadError=String(e.message || e).slice(0,200);
          if(e.code===409 && (e.status==='not-manager' || e.status==='identity')){revokeOpenCodeManager(session,e.message);disclosure();controls();}
          activity();
        }
      } finally {state.ocManagerBusy=false;state.ocManagerNextPoll=Date.now()+OC_MANAGER_MS;}
    }
    // @beacon[
    //   id=opc-pane@openOpenCode,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The desktop OpenCode entry point: pass the caller's selection intent and read-only policy through both live and History browse paths. A genuine root Manager is GET-validated alongside history; read-only Shows never auto-target. History uses its archived reader, never validation. The phone's sidebar-only page never opens one here.,
    // ]
    async function openOpenCode(rowOrId,{readOnly=false,intent=null}={}) {
      if(sidebarOnly)return;
      if(archived(rowOrId))return browse(historySession(rowOrId),null,null,{readOnly,intent}); // a 📦 History row: read-only, never /api/opencode/manager
      let session;
      try{session=openCodeSession(rowOrId);}catch(e){notice('Cannot open that OpenCode conversation: '+e.message,true);return;}
      return browse(session,null,null,{readOnly,intent});
    }
    // How much longer catching up stays silent (≤ 0: its line shows); since is when the first slow read began.
    function catchingUpWait() {
      const episode=state.catchingUp;if(!episode)return 0;
      if(!Number.isFinite(episode.since))episode.since=Date.now();
      return episode.since+CATCHING_UP_SHOW_MS-Date.now();
    }
    // A read can hang with nothing else repainting the edge, so the edge looks again when the silence ends.
    let catchingUpTimer=null;
    function showCatchingUpLater(wait) {
      clearTimeout(catchingUpTimer);
      catchingUpTimer=setTimeout(()=>{catchingUpTimer=null;if(state.catchingUp){edge();ribbon();}},wait+50);
    }
    // @beacon[
    //   id=opc-pane@loadState,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The sole loading-word predicate for the edge and Follow toggle: stale then model renewal then first-page/indexing wait then catching up (a slow or failed read not caught up after CATCHING_UP_SHOW_MS; before that it claims nothing, so the edge stays as it was and the rows never jump) then older read then real newer rows or behind then native index limit; metadata-only paging stays quiet.,
    // ]
    function loadState() {
      if(!state.session)return null;
      if(state.blocked || state.resyncWarn)return 'stale';
      if(snapshot().renewal)return 'reconnecting';
      if(!state.epoch || state.indexingContinuation)return 'still-loading';
      if(state.catchingUp && catchingUpWait()<=0)return 'catching-up';
      if(state.loadingMode==='older')return 'older';
      if(state.next && state.rowsAhead!==false)return state.follow?'newer':'behind';
      if(state.indexLimit)return 'limit';
      return null;
    }
    // @beacon[
    //   id=opc-pane@historyEdge,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The edge line reads loadState only: stopped updating with Reconnect, reconnecting in place, calm first-page/indexing progress, a quiet catching-up note only once a slow or failed read has not caught up for 30 s (shorter ones change nothing on screen; rows stay, clears by itself), older above, real newer loading or behind with its actions, or native history not indexed; metadata-only paging stays hidden. Beside it, a damaged-rows read adds its own quiet line (stored rows unreadable: showing what the raw log allows) without replacing that line or the rows, and with no warning kind or action.,
    // ]
    function edge() {
      const node=$('history-edge');if(!node)return;
      if(state.catchingUp){const wait=catchingUpWait();if(wait>0)showCatchingUpLater(wait);}
      const last=model.lookupRow(snapshot().order.at(-1)),since=last?.time?fullTime(last.time):'';
      const damaged=state.rowsUnreadable?DAMAGED_ROWS:'';
      let kind='',line='',actions=[];
      switch(loadState()) {
      case 'stale':kind='stale';line='⚠ Not updating'+(since?' since '+since:'')+': '+(state.resyncWarn || state.blockedReason || 'the server refused the next read')+
        (state.resyncWarn?' · still retrying by itself':'')+'. Newer messages may exist below this point.';
        actions=[['⟳ Reconnect',()=>void reconnect()]];break;
      case 'reconnecting':kind='loading';line='Reconnecting … the rows on screen stay.';break;
      case 'still-loading': {
        kind='loading';line=writable(state.session)?'Still loading. Feel free to send messages while the load completes.':'Still loading …';
        const source=sourceText();if(source)line+=' · '+source;
        break;
      }
      case 'catching-up':kind='loading';line='Catching up … the rows on screen stay; newer messages follow by themselves.'+
        (writable(state.session)?' Feel free to send messages meanwhile.':'');break;
      case 'older':kind='loading';line='Loading older messages above …';break;
      case 'newer':kind='loading';line='Loading newer messages …';break;
      case 'behind':kind='behind';line='Newer messages are not loaded below this point.';actions=[['↓ Load them',()=>void navigate(loadNewer)],['Jump to latest',()=>setFollow(true)]];break;
      case 'limit':kind='limit';
        const limit=state.indexLimit;
        line=typeof limit.message==='string'&&limit.message?'⚠ '+limit.message:'Later history is not indexed here (the viewer’s index bound was reached): newer messages are not shown.';
        // Native transcripts still report their own contained-reader limit.
        break;
      }
      const signature=kind+'|'+line+'|'+damaged;
      if(node.dataset.signature===signature)return;
      node.dataset.signature=signature;node.dataset.kind=kind || (damaged?'notice':'');node.hidden=!(kind || damaged);
      const parts=kind?[element('span',line,'edge-text')]:[];
      for(const [name,act] of actions){const b=element('button',name,'link edge-action');b.type='button';b.onclick=act;parts.push(b);}
      // A separate quiet line of its own: the load state above keeps its wording, and the rows keep their place.
      if(damaged)parts.push(element('span',damaged,'edge-text edge-damaged'));
      node.replaceChildren(...parts);
    }
    // @beacon[
    //   id=opc-pane@reconnectHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Deliberate Reconnect takes its intent before any await. A shown view with rows loaded renews through model.resync in place, keeping its rows, nodes, coverage, accounting and held Inspect call; success follows newest through the ordinary poll, failure keeps the place and Following choice. An auto-targeting Manager refreshes its Send handoff only by attaching the same view, with one executionId read for targetRef. A shown view with nothing loaded opens fresh under the same intent; with no session shown it opens the newest listed Manager. Every continuation stops under a newer view choice; a navigation press made while the renewal is pending (⤒ First, a ribbon move, Load older or newer, Following off) is not fenced yet, so success still turns Following on (Ledger CV-316). Only ⟳ Reload reopens a loaded view fresh.,
    // ]
    async function reconnect() {
      if(state.reconnecting)return;
      const intent=selection.begin('reconnect');
      state.reconnecting=true;ribbon();
      const was=state.session,scopeLabel=state.scope?.label;
      const shownScope=was?.scopes?.find(s=>s.label===scopeLabel) || null;
      try {
        if(!was) {
          const before=state.inventoryAt;await list();
          if(!selection.current(intent))return;
          if(state.inventoryAt===before){await list();if(!selection.current(intent))return;} // one retry: another tab may hold the scan
          const row=newestManager();
          if(!selection.current(intent))return;
          if(!row){notice('Reconnect: no Manager is listed yet',true);return;}
          state.failed=null;state.pending=null;mark();
          message('inspect-status','Inspect selects one held call in the existing editor.');message('history-status','');
          model.setFollow(true);state.newCount=0;
          await browse(row,row.scopes.find(s=>s.label===scopeLabel) || null,null,{intent});
          if(!selection.current(intent))return;
          notice('Opened the newest Manager: '+sessionName(row)+' · its newest turn');
          return;
        }
        if(!snapshot().binding || !snapshot().order.length){
          if(isOpenCode(was) || archived(was)) {
            const row=archived(was)?was:openCodeSession(was); // an archived one reopens by its key: no list, Manager or subagents read
            state.failed=null;state.pending=null;mark();
            message('inspect-status','Inspect selects one held call in the existing editor.');message('history-status','');
            model.setFollow(true);state.newCount=0;
            await browse(row,null,null,{intent,reload:true});
            if(!selection.current(intent))return;
            notice('Reconnected: '+sessionName(row)+' · its newest turn');
            return;
          }
          const r=await selection.renewCurrentBinding({projection:bindingIdentity(was).projection,sessionKey:conversationKey(was)},
            {scope:scopeLabel || 'main'},{intent});
          if(!selection.current(intent))return;
          if(r.superseded)return;
          if(r.outcome==='missing'){notice('Reconnect: '+sessionName(was)+' is not available any more; choose a session',true);return;}
          if(r.outcome!=='ok'){notice('Reconnect failed: '+(r.error || r.outcome),true);return;}
          // One exact row supplies only the editor's target handle, never conversation identity or scopes.
          let listed=state.inventory.find(s=>identityOf(s)===identityOf(was));
          if(autoTargets(was,shownScope)) {
            try{listed=await hostListRow({executionId:was.executionId}) || listed;}catch(_){/* retain the resident or previous target handle */}
            if(!selection.current(intent))return;
          }
          const fresh=selection.snapshot().descriptor,d=fresh?.sessionKey===conversationKey(was)?fresh:was.descriptor ?? null;
          const row={...was,sessionRef:r.binding.sessionRef,executionId:r.binding.executionId ?? was.executionId,
            generation:r.binding.generation ?? was.generation,
            scopes:(was.scopes || []).map(s=>s.label===(scopeLabel || 'main')?{...s,scopeRef:r.binding.scopeRef}:s),
            targetRef:listed?listed.targetRef:was.targetRef,program:d?.program ?? was.program,descriptor:d};
          // The fold's lines from the old handles start again from neutral; the orange subagent line
          // refreshes by itself once its discovery succeeds.
          state.failed=null;state.pending=null;mark();
          message('inspect-status','Inspect selects one held call in the existing editor.');message('history-status','');
          model.setFollow(true);state.newCount=0;
          await browse(row,row.scopes.find(s=>s.label===scopeLabel) || null,null,{intent,reload:true});
          if(!selection.current(intent))return;
          notice('Reconnected: '+sessionName(row)+' · its newest turn');
          return;
        }
        let r=null;
        if(!isOpenCode(was) && !archived(was)) {
          r=await selection.renewCurrentBinding({projection:bindingIdentity(was).projection,sessionKey:conversationKey(was)},
            {scope:scopeLabel || 'main'},{intent});
          if(!selection.current(intent))return;
          if(r.superseded)return;
          if(r.outcome==='missing'){notice('Reconnect: '+sessionName(was)+' is not available any more; choose a session',true);return;}
          if(r.outcome!=='ok'){notice('Reconnect failed: '+(r.error || r.outcome),true);return;}
        }
        if(!selection.current(intent))return;
        await model.resync('reconnect');
        if(!selection.current(intent))return;
        if(snapshot().renewal)return;
        let row=was;
        if(autoTargets(was,shownScope)) {
          let scope=null;
          if(isOpenCode(was))row=openCodeSession(was);
          else {
            let listed=state.inventory.find(s=>identityOf(s)===identityOf(was));
            try{listed=await hostListRow({executionId:was.executionId}) || listed;}catch(_){/* retain the resident or previous target handle */}
            if(!selection.current(intent))return;
            const fresh=selection.snapshot().descriptor,d=fresh?.sessionKey===conversationKey(was)?fresh:was.descriptor ?? null;
            row={...was,sessionRef:r.binding.sessionRef,executionId:r.binding.executionId ?? was.executionId,
              generation:r.binding.generation ?? was.generation,
              scopes:(was.scopes || []).map(s=>s.label===(scopeLabel || 'main')?{...s,scopeRef:r.binding.scopeRef}:s),
              targetRef:listed?listed.targetRef:was.targetRef,program:d?.program ?? was.program,descriptor:d};
            scope=row.scopes.find(s=>s.label===scopeLabel) || null;
          }
          if(selection.attached(viewIdOfSession(row,scope,null))) {
            await browse(row,scope,null,{intent});
            if(!selection.current(intent))return;
          }
        }
        if(!state.accepted && !state.pending)message('inspect-status','Inspect selects one held call in the existing editor.');
        if(!selection.current(intent))return;
        model.setFollow(true);
        notice('Reconnected: '+sessionName(row)+' · its newest turn');
        return;
      } catch(e) {if(selection.current(intent))notice('Reconnect failed: '+e.message,true);}
      finally {state.reconnecting=false;ribbon();}
    }
    // With nothing selected: the newest Manager (a live one first).
    function newestManager() {
      const created=r=>typeof r.createdAt==='number' && Number.isFinite(r.createdAt)?r.createdAt:0;
      return state.inventory.filter(r=>role(r)!=='subagent' && realRole(r)==='manager' && !r.hostTwin && Array.isArray(r.scopes))
        .sort((a,b)=>Number(writable(b))-Number(writable(a)) || created(b)-created(a))[0] || null;
    }
    // ------------------------------------------------------------- resync in place
    // A read the server refused (identity, schema, a limit), as opposed to one that was slow or went unanswered.
    function refusedRead(e) { return [400,403,404,409,413].includes(e?.code) || /schema|identity|limit/.test(e?.message || ''); }
    // Distinguish an explicit host gap from the App's unanswered request; both remain transient
    // for conversation catching-up. A network failure alone proves nothing about the host.
    function slowRead(e) {
      const text=e?.message || '';
      if(/(?:Claude host(?: reader)? not answering|host unavailable|connection refused)/i.test(text))return 'host';
      if(e?.name==='AbortError' || /(?:the App did not answer|pane host read deadline|timed out)/i.test(text))return 'app';
      return ((Number.isInteger(e?.code) && e.code>=500) || e?.name==='TypeError')?'transport':false;
    }
    // @beacon[
    //   id=opc-pane@resyncHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Thin delegate: a pending model renewal retries at the existing poll through the selection owner's exact binding read and captured press intent, with no list fallback. The model keeps ownership of repair, whole-source proof and the single commit.,
    // ]
    async function resync() {
      if(!snapshot().renewal || state.reconnecting)return;
      return model.resync('poll');
    }
    // @beacon[
    //   id=opc-pane@browseUuid,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Launch-open adapter: allocate the view intent before one UUID row read on a miss, then open only if that press is still current and the host row is not already shown. No whole-list walk or late launch reply can override a newer choice.,
    // ]
    async function browseUuid(uuid) {
      const intent=selection.begin('view');
      const find=()=>state.inventory.find(r=>r.source==='host' && r.uuid===uuid && role(r)!=='subagent');
      let row=find();
      if(!row){row=await hostListRow({uuid});if(!selection.current(intent))return;}
      if(row && state.session?.sessionRef!==row.sessionRef)await browse(row,null,null,{intent});
    }
    // @beacon[
    //   id=opc-pane@hostListRow,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One exact host row for launch-open and Reconnect targetRef recovery. Uses the contract selector instead of asking the Programs view to walk; the caller retains its selection-intent and binding ownership.,
    // ]
    async function hostListRow(selector) {
      const data=await json('/api/claude/sessions?'+new URLSearchParams({details:'0',native:'0',...selector}));envelope(data);
      if(!Array.isArray(data.sessions))throw new Error('invalid session row answer');
      return data.sessions.find(row=>row.source==='host' && role(row)!=='subagent' &&
        (selector.executionId?row.executionId===selector.executionId:row.uuid===selector.uuid)) || null;
    }
    // The page URL by backend, decided first: an archived conversation reads /api/history/events with its key, an
    // OpenCode one /api/opencode/events with its ses_ id; each with the current epoch and exactly one of a server
    // cursor or a position (never scope/leaf/target).
    function viewBinding() {
      const hist=archived(state.session),oc=isOpenCode(state.session),identity=bindingIdentity(state.session,state.scope,state.leaf);
      return {backend:hist?'history':oc?'opencode':hostBackend(state.session),source:hist?'history':oc?'opencode':undefined,
        projection:identity.projection,
        sessionKey:identity.sessionKey,scope:identity.scope,
        key:state.session.key,sessionRef:state.session.sessionRef,scopeRef:state.scope.scopeRef,leafRef:state.leaf};
    }
    function address(cursor) {
      return conversationReader().pageUrl({...viewBinding(),fileEpoch:snapshot().epoch},
        typeof cursor==='object'?{range:cursor}:{cursor});
    }
    const READING_BLOCKS='p,li,pre,table,blockquote,h1,h2,h3,h4,h5,h6,summary,.event-label,.tool-bar';
    function viewMiddle(v) { return v.getBoundingClientRect().top+v.clientTop+v.clientHeight/2; }
    function anchor() {
      const viewport=$('history-viewport'), top=viewport.getBoundingClientRect().top;
      for(const key of snapshot().order){const row=rowView(key);if(row && !row.node.hidden && row.node.getBoundingClientRect().bottom>top)return {key,y:row.node.getBoundingClientRect().top};}
      return null;
    }
    function beginReadingNavigation() {
      pendingReadingWrite=null;
      return model.beginNavigation();
    }
    function recordReadingWrite(viewport,requested,intent) {
      const {viewId,modelId,bindingRevision,epoch}=snapshot();
      const top=viewport.scrollTop, maximum=Math.max(0,viewport.scrollHeight-viewport.clientHeight);
      state.readingOwnTop=top;
      pendingReadingWrite={viewId,modelId,bindingRevision,epoch,intent,requested,top,maximum};
    }
    // @beacon[
    //   id=opc-conversation@restoreAnchor,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Keeps the saved anchor row on its exact client pixel when a paused page arrives: requests the scroll with the current sub-pixel residual folded out, reads the realized scroll, then moves the run by the remaining residual through an inline margin-top on #history-events (under 1 CSS px). No added read in the common case and at most one style write per call; rows, marks and Following untouched.,
    // ]
    function restoreAnchor(saved,intent) {
      const row=saved&&rowView(saved.key);
      if(!row)return;
      const viewport=$('history-viewport'), before=viewport.scrollTop;
      // Requested as if no residual were applied, so each call replaces the residual and never accumulates it.
      const requested=before+(row.node.getBoundingClientRect().top-anchorResidual-saved.y);
      viewport.scrollTop=requested;
      const placed=viewport.scrollTop;
      // Keeping a row in place is our scroll, not a request to resume Following.
      if(placed!==before)recordReadingWrite(viewport,requested,intent);
      // A browser realizes a scroll only on its own grid (whole CSS px in Chrome at scale 1), leaving the row off by
      // placed-requested; shift the run by exactly that. A clamped request keeps the residual it has, and so does a
      // shrink within 1 px of the end, where the shorter run would clamp the scroll again.
      const residual=placed-requested;
      if(Math.abs(residual)>=1 || residual===anchorResidual)return;
      if(residual<anchorResidual && placed>viewport.scrollHeight-viewport.clientHeight-1)return;
      anchorResidual=residual;
      $('history-events').style.marginTop=residual?residual+'px':'';
    }
    // @beacon[
    //   id=opc-pane@readingPoint,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Captures the model's semantic reading point and the desktop's geometry for a width change. The middle's innermost block and row fallback each hold a fraction, plus the pixel gap when the middle falls above that block, so a width change puts the same line back. An explicit landing replaces the point, model close clears it, and Following stays pinned.,
    // ]
    function readingPoint() {
      const v=$('history-viewport');
      if(!(v.scrollTop>0))return null;
      if(v.scrollHeight-v.scrollTop-v.clientHeight<1)return {point:{rowId:null,part:'end',offset:0,edgeAffinity:'end'},geometry:{end:true}};
      const y=viewMiddle(v),row=[...$('history-events').children].find(n=>{const r=n.getBoundingClientRect();return r.height>0 && r.bottom>y;});
      if(!row)return null;
      let block=row;  // the innermost block on that line (a deeper block comes later in document order), else the next one down
      for(const n of row.querySelectorAll(READING_BLOCKS)){
        const r=n.getBoundingClientRect();if(!r.height || r.bottom<=y)continue;
        if(r.top>y){if(block===row)block=n;break;}
        block=n;
      }
      const at=node=>{const r=node.getBoundingClientRect();return {node,fraction:Math.max(0,(y-r.top)/r.height),gap:Math.min(0,y-r.top)};};
      const holds=[at(block),at(row)], rowId=rowIdsByNode.get(row) ?? null;
      return {point:{rowId,part:block===row?'row':block.tagName?.toLowerCase() || 'block',offset:holds[0].fraction,edgeAffinity:'middle'},
        geometry:{holds}};
    }
    // Remembered while the conversation is on screen (a hidden one keeps the last for when it shows again).
    // A deliberate landing owns the current layout now, before a queued scroll event or resize callback can restore
    // the previous place. As with restoreReading, its scroll is ours, not an invitation to follow or load an edge page.
    function rememberReading({landed=false,requested,intent}={}) {
      const v=$('history-viewport');
      if(landed){model.rememberReading(null);state.readingWidth=v.clientHeight?v.clientWidth:0;recordReadingWrite(v,requested,intent);}
      if(v.clientHeight) {
        const sample=readingPoint();
        if(sample)readingGeometry.set(sample.point,sample.geometry);
        model.rememberReading(sample?.point ?? null);
      }
    }
    // The first hold still drawn goes back to the middle, in whole pixels (WebKit drops a scroll position's fraction).
    // The memory itself stays until Dan next scrolls, so a drag's many steps start from what he read, never from a rounding.
    function restoreReading() {
      const v=$('history-viewport'),point=snapshot().reading,saved=readingGeometry.get(point);
      if(!saved)return false;
      let requested;
      if(saved.end)v.scrollTop=requested=v.scrollHeight;
      else {
        const hold=saved.holds.find(h=>h.node.isConnected && h.node.getBoundingClientRect().height);
        if(!hold)return false;
        const r=hold.node.getBoundingClientRect(),move=Math.round(r.top+hold.fraction*r.height+(hold.gap||0)-viewMiddle(v));
        requested=v.scrollTop+move;
        if(move)v.scrollTop=requested;
      }
      recordReadingWrite(v,requested); // also unmoved: the browser's clamp may have got there first
      return true;
    }
    // The ResizeObserver's half: a new width puts the place back, anything else (rows growing, a new height) only remembers it.
    // A hidden conversation counts as width 0, so it comes back through the restore: its scroller was gone with its box.
    function readingResized() {
      const v=$('history-viewport'),width=v.clientHeight?v.clientWidth:0,moved=width!==state.readingWidth;
      state.readingWidth=width;
      if(width && !(moved && !state.follow && restoreReading()))rememberReading();
    }
    // The pop-up Rounds panel ends above the stuck pill strip: a horizontal scrollbar (the fixed rail in a very narrow column) raises it.
    function roundsPillRoom() {
      const v=$('history-viewport'),panel=$('history-rounds'),dock=$('history-latest-dock'),pane=$('history');
      if(!v || !panel || !dock || !pane)return;
      const room=Math.ceil(pane.getBoundingClientRect().bottom-(v.getBoundingClientRect().top+v.clientTop+v.clientHeight)+dock.offsetHeight)+'px';
      if(panel.style.getPropertyValue('--rounds-pill-room')!==room)panel.style.setProperty('--rounds-pill-room',room);
    }
    // Keep the numeric marker's tolerance. A mismatch needs a current write whose resulting top
    // was clipped by a lower maximum, not merely a recent input or a position near the end.
    function readingScrolled() {
      const v=$('history-viewport'),top=v.scrollTop,markerMatch=state.readingOwnTop!==null && Math.abs(top-state.readingOwnTop)<1;
      const pending=pendingReadingWrite;
      state.readingOwnTop=null;pendingReadingWrite=null;
      if(markerMatch || v.clientWidth!==state.readingWidth)return false;
      if(pending){
        const {viewId,modelId,bindingRevision,epoch}=snapshot(), maximum=Math.max(0,v.scrollHeight-v.clientHeight);
        if(pending.viewId===viewId && pending.modelId===modelId && pending.bindingRevision===bindingRevision &&
          pending.epoch===epoch && (!pending.intent || model.isCurrentNavigation(pending.intent)) &&
          top===maximum && maximum<pending.maximum && maximum<pending.top && maximum<pending.requested)return false;
      }
      rememberReading();return true;
    }
    // @beacon[
    //   id=opc-pane@desktopJumpToProse,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=Aligns the resident message prose on a double tap or the assistant card on a third tap to the visible top. Uses the ordinary Following check and records the resulting own scroll and width anchor without reading a page or toggling the message.,
    // ]
    function jumpToProse(target) {
      const v=$('history-viewport'),from=v.scrollTop;
      const requested=Math.round(from+target.getBoundingClientRect().top-v.getBoundingClientRect().top-v.clientTop);
      v.scrollTop=requested;
      const placed=v.scrollTop;
      if(placed!==from){followReadingScroll();rememberReading({landed:true,requested:v.scrollTop===placed?requested:v.scrollHeight});}
    }
    // The Following policy of an ordinary reading scroll, shared with the message-start landing.
    function followReadingScroll() {
      const at=atLatest();
      if(state.follow && !at)setFollow(false,{byScroll:true});
      else if(!state.follow && state.selectionPause && !at){model.setFollow(false,true);ribbon();} // now a reading pause
      else if(!state.follow && state.followPaused && at && snapshot().coverage.atEnd)setFollow(true,{byScroll:true});
    }
    function atLatest() {const v=$('history-viewport');return v.scrollHeight-v.scrollTop-v.clientHeight<24;}
    function stickToLatest() {const v=$('history-viewport'),requested=v.scrollHeight;v.scrollTop=requested;return requested;}
    // The one follow invariant: "Following" lit means pinned to the last pixel. Every path that
    // grows the view pins directly; this check also runs on a clock and after every poll, so
    // a growth path nobody thought of can lag by at most a second, never stay unpinned.
    // A hand scroll in progress (last 1.5 s) is left alone: its own handler decides.
    function enforceFollow() {
      if(!state.follow || !state.session || Date.now()-state.scrollIntent<1500)return;
      const v=$('history-viewport');if(v && v.scrollHeight-v.scrollTop-v.clientHeight>1)stickToLatest();
    }
    // A text selection in the conversation used to hold the view silently while the toggle
    // still read "Following" (and a selection left behind in this frame, when Dan went back
    // to the editor, held it forever). Now selecting text pauses following visibly; the
    // pause ends by itself when the selection is cleared or Dan leaves the conversation.
    function selectionInHistory() {
      const selection=doc.getSelection?.();if(!selection || selection.isCollapsed || !selection.rangeCount)return false;
      return selected($('history-events'));
    }
    function selectionChanged() {
      if(state.follow && state.session && selectionInHistory() && (doc.hasFocus?.() ?? true)) {
        model.setFollow(false,true,true);ribbon();
      } else if(state.selectionPause && !selectionInHistory())setFollow(true,{byScroll:true});
    }
    function leftConversation() {
      if(!state.selectionPause)return;
      // The copy is done; an inactive selection in this frame has no further use and would
      // otherwise keep deferring that row's repaints.
      try{if(selectionInHistory())doc.getSelection().removeAllRanges();}catch(_){/* display only */}
      setFollow(true,{byScroll:true});
    }
    // @beacon[
    //   id=opc-pane@setClaudeFollow,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Follow on delegates to Latest; only reaching that end switches it on. Deliberate Off retires the previous navigation and scroll witness but keeps the reading place. Scroll and selection retain their pause and resume behavior; Following never writes round reads.,
    // ]
    function setFollow(on,{byScroll=false}={}) {
      if(on && !byScroll && state.session)return latest();
      if(!byScroll)beginReadingNavigation();
      model.setFollow(on,!on && byScroll);
      if(on){state.newCount=0;stickToLatest();}
      ribbon();
    }
    const NO_ROUNDS=Object.freeze({above:0,below:0,total:0,streaming:false,working:false,first:null,rounds:[],live:null});
    // The rows' and rounds' seen-ness (seen-latest.js): one tracker for the conversation viewport; nothing becomes seen
    // while the conversation is not on the screen (💬 hidden, the frame hidden, a hidden page). A final reply is turn-final.
    function seen() {
      return state.seen || (state.seen=globalThis.opcSeenLatest?.create($('history-viewport'),{onChange:()=>{state.cueRev=(state.cueRev||0)+1;ribbon()},isFinal:node=>node.classList.contains('turn-final')}) ||
        {enabled:false,track:()=>false,quiet(){},below:()=>0,rounds:()=>NO_ROUNDS});
    }
    // The Rounds owner's view of the conversation on screen: its coverage key (permanent conversation key, live or
    // History projection, scope), the row projection, the archived backend and D1 Manager main-path eligibility.
    function roundsDescriptor() {
      const s=state.session;if(!s)return null;
      return {key:[conversationKey(s),archived(s)?'history':'live',state.scope?.label || ''],projection:descriptorOf(s),
        archive:archived(s)?(s.key.startsWith('opencode:')?'opencode':'claude'):null,
        manager:managerConversation(s) && (!state.scope || state.scope.label==='main')};
    }
    // What the owner asks of this shell: ledger and outline facts, repaint, Undo, exact Show, and the existing whole reader.
    function roundsHostFacts() {
      return {nodeOf:key=>views.get(key)?.node || null,tracker:seen,
        tasks:()=>{const tasks=!isOpenCode(state.session)?state.liveState?.background_tasks:null;return tasks && typeof tasks==='object' && !tasks.status?Object.values(tasks):[];},
        epoch:()=>state.session && state.scope?state.epoch || null:null,
        outlineEnd:()=>archived(state.session) || state.next?Infinity:(roundsOwner?.bounds()?.lowest ?? Infinity),
        readPage:async({fromSeq,lean})=>{const s=state.session,data=await json(address({fromSeq})+(lean?'&lean=1':''));envelope(data,archived(s)?'history':isOpenCode(s)?'opencode':hostBackend(s));return data;},
        validPage:(data,epoch)=>!!state.session && data.sessionRef===state.session.sessionRef && data.scopeRef===state.scope?.scopeRef && data.fileEpoch===epoch && Array.isArray(data.events),
        keepReading:()=>!!state.roundsShown,
        changed:grew=>{latestBadge();if(grew)aimRounds();else if(state.roundsShown)paintRoundsPanel();},
        show:t=>{const own=[...state.rows.values()].find(r=>t.uuid?rowUuid(r)===t.uuid:r.seq===t.seq)?.node,any=own?.isConnected?own:snapshot().order.map(key=>rowView(key)?.node).find(n=>n?.isConnected),turn=any && turnAt(any);return turn?showTurn({...turn,seq:t.seq,uuid:t.uuid || null,call:null,...(t.uuid?{}:{epoch:t.epoch})}).then(r=>r===true):Promise.resolve(false);},
        closePopup:()=>{if(!state.roundsDocked)roundsPanel(false);},
        popup:()=>!state.roundsDocked,
        focusRow:li=>li.querySelector('.round-jump')?.focus?.({preventScroll:true}),
        rememberOpened:id=>{if(id!=='live')state.roundsOpened={key:roundsKey(),id};},
        wholeText:(item,p)=>roundSource(item),
        readWhole:o=>globalThis.opcItemStars?.readWhole?.({host:$('item-stars'),text:o.text,star:o.item.star,entry:{role:o.item.role,time:o.item.time,seq:o.item.seq,uuid:o.item.uuid},back:'Back to the rounds list (Escape)',onClose:o.onClose}),
        specOf:(t,text)=>readAloudSpec(t,t.part || 'text',text),
        open:spec=>globalThis.opcReadAloud?.open(spec),
        offerUndo:(button,o)=>globalThis.opcSeenLatest?.offerUndo?.(doc,button,o) || null};
    }
    // The rounds' read state (marks.js round-reads) for this conversation: only a Manager conversation's main path
    // (managerConversation; D1), watched by the first stamped item key on the page; null anywhere else, so nothing there
    // is unread and no dot shows.
    function roundReads() {
      return roundsOwner?.reads() || null;
    }
    // This conversation's rounds: the Rounds owner's ledger (conversation-rounds.js, seen-latest.js rounds) over its
    // membership, keyed by the conversation's projection and scope, with a Claude host Manager's pending background tasks
    // so a wake-up names its task by run id, and the archived backend's stored/inferred ends; all History rounds are seen.
    function historyRounds() {
      return roundsOwner?.rounds() || NO_ROUNDS;
    }
    // @beacon[
    //   id=opc-pane@historyOutline,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=The rounds panel's whole-conversation outline is the Rounds owner's (conversation-rounds.js start): contiguous coverage of one projection and epoch, lean pages up to the resident window with an ordinary fallback, History through its end on list opening; retained on failure and retried at the next opening; changes no row, scroll or read state.,
    // ]
    async function historyOutline(background=false) {
      return roundsOwner?.start({background});
    }
    // The outline's own repaint identity: both pass keys change whenever its state, end, reach or read progress moves.
    const outlineKey=()=>{const o=roundsOwner?.outline();return o?[o.state,o.end,o.ready,o.tried,o.reading].join(':'):'';};
    const roundsKey=()=>identityOf(state.session)+'|'+(state.scope?.label || '');
    // live: the rows came from the live tail (Following or not); answers whether new material arrived.
    function trackRows(rows,live) {
      let arrived=false;
      for(const row of rows)if(rowView(row.key)===row)arrived=seen().track(row.node,{live,version:row.signature})||arrived;
      return arrived;
    }
    // Registration write phase (U25 P2): after every DOM write of a patch, put each current changed row's end
    // sentinel last, so the page's one geometry step sees final layout and trackRows only reads. A tracker without
    // attach (the desktop fallback in seen()) keeps trackRows' single call.
    function attachRows(rows) {
      const tracker=seen();if(typeof tracker.attach!=='function')return;
      for(const row of rows)if(rowView(row.key)===row)tracker.attach(row.node);
    }
    // Two argument lists equal element for element: the rule the Rounds pass keys compare by.
    function samePass(a,b) { return Array.isArray(a) && Array.isArray(b) && a.length===b.length && a.every((value,i)=>value===b[i]); }
    // @beacon[
    //   id=opc-pane@historyLatestBadge,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=The floating Rounds pill counts unread replies and arrivals through the shared ledger; readReplies supplies the one message-key index for header and bottom read dots, including text beside tools. The notes badge counts noted items. The pill's total reaches its Programs row only when the owner says it is complete; the owner's outline notification recounts it at once, with new rows or none. Each stage runs only when its own inputs changed — the ledger recount on a new window, outline, read or cue revision or the viewport's scroll, content height, size and visibility, the dots on that or a ☆, the pill on that or a hidden change, the notes on their own window, epoch, outline, star revision, geometry and hidden key, the open list on its rounds' version, membership, stars, opened round, staleness, the outline's own state, the conversation or the list's own width and height — so a pass whose inputs all equal the last one's touches no conversation row and no list entry. Repaints the one rounds list only then and reconciles roundsHost, which aims only when the list itself ran.,
    // ]
    function latestBadge() {
      const keys=state.passKeys || (state.passKeys={});
      // The geometry every stage shares: the viewport's scroll, content height and size, and whether the view is on the screen at all.
      const v=$('history-viewport');
      const visible=!doc.hidden && !!v?.getClientRects?.().length && !(view?.frameElement && !view.frameElement.getClientRects().length);
      const geo=[v?.scrollTop,v?.scrollHeight,v?.clientHeight,v?.clientWidth,visible];
      let ledgerRan=false,listRan=false;
      // The ledger: the window, the outline's view and state, epoch, end, task ids, read/cue revisions and geometry historyRounds() itself reads.
      const ledgerKey=()=>[state.session,state.scope,state.roundItems,state.epoch,snapshot().coverage.atEnd,roundsOwner?.outlineView(),roundsOwner?.outline()?.state,
        state.liveState?.background_tasks,outlineKey(),state.readsRev,state.cueRev,...geo];
      if(!samePass(ledgerKey(),keys.ledger)) {
        const rounds=state.rounds=historyRounds(); // also quiets the round under way's rows whose end is on screen now
        state.roundsNote=[rounds.above && '↑'+rounds.above,rounds.below && '↓'+rounds.below].filter(Boolean).join(' ');
        // Each finished round's read state by its reply's item key, for the ● beside that reply's ☆ (paintReads).
        state.readKeys=globalThis.opcSeenLatest?.readReplies?.(rounds) || new Map();
        // A live Manager conversation's pill total is its Programs row's count (unreadOf): a changed number repaints the list.
        // Only once the owner's total is complete: until then the pill counts the loaded window alone and its Programs row keeps its own count.
        const total=roundsOwner?.total(),key=total?.reads && total.complete && !archived(state.session)?conversationKey():null,pill=key?{key,total:rounds.total}:null;
        if(pill?.key!==state.pillUnread?.key || pill?.total!==state.pillUnread?.total){state.pillUnread=pill;inventory();}
        // Saved as the stage leaves it: historyRounds() may have started an outline read, and the pill above was judged in that state.
        keys.ledger=ledgerKey();
        ledgerRan=true;
      }
      // A ☆ set or removed anywhere moves the rows' dots and the open list without recounting the rounds.
      const starsMoved=state.starsRev!==keys.stars;
      if(ledgerRan || starsMoved) { keys.stars=state.starsRev; paintReads(); }
      const badge=$('history-latest-badge');if(typeof badge?.getClientRects!=='function')return; // no layout (a test double): nothing to place
      const hidden=!state.session || !state.order.length;
      if(ledgerRan || hidden!==keys.hidden) {
        keys.hidden=hidden;
        badge.hidden=hidden;
        if(globalThis.opcSeenLatest)opcSeenLatest.paintBadge(badge,badge.hidden?null:state.rounds,'Rounds');
      }
      // The yellow notes badge: the conversation's noted entries by place, over the same window and outline as the rounds.
      // Recounted only when its own inputs move: the window, the outline, the epoch, a ☆, the viewport's geometry or hidden.
      const notesKey=[state.roundItems,roundsOwner?.outlineView(),state.epoch,state.starsRev,...geo,hidden];
      if(!samePass(notesKey,keys.notes)) {
        keys.notes=notesKey;
        const notes=$('history-notes-badge');
        if(notes && globalThis.opcSeenLatest?.paintNotes)opcSeenLatest.paintNotes(notes,badge.hidden?null:seen().noted?.(state.roundItems || [],
          {epoch:state.epoch,outline:roundsOwner?.outlineView(),notes:globalThis.opcItemStars}));
      }
      // The open list is rewritten only when something it shows moved: its rounds' version, membership, stars, the round last
      // opened, a stale or blocked banner, the outline's own state, the conversation itself, its own width or height.
      const list=state.roundsShown?$('history-rounds-list'):null;
      const listKey=[state.rounds?.version,state.roundsShown,state.roundsStarred,state.starsRev,state.roundsOpened?.key,state.roundsOpened?.id,
        !!state.session && (!!state.blocked || !!state.resyncWarn),outlineKey(),state.session,list?.clientWidth,list?.clientHeight];
      if(state.roundsShown && !samePass(listKey,keys.list)) { keys.list=listKey; paintRoundsPanel(); listRan=true; }
      roundsHost(listRan);
    }
    // @beacon[
    //   id=opc-pane@roundsHost,
    //   slice_labels=opc-rounds,opc-pane,
    //   kind=ast,
    //   comment=Re-hosts the one desktop rounds element only on a toggle. Settles the existing width anchor and starts the existing outline when a new conversation's first rows arrive (History and non-Managers included); aims by the pop-up rule as outline/read state arrive until touched. Same-conversation resets and jumps keep nodes and scroll. Uses the existing changed bridge and rounds updates; no phone host or second feeder.,
    // ]
    function roundsHost(aim=true) {
      const panel=$('history-rounds'),pane=$('rounds-pane');if(!panel?.setAttribute || !pane?.append)return;
      const on=!!parentEditor && !sidebarOnly && !!doc.documentElement?.classList?.contains('rounds-on');
      const key=state.session?roundsKey():null,changed=on!==!!state.roundsDocked,switched=on && key!==state.roundsHostKey;
      if(!changed && !switched) {
        // A conversation chosen before its first rows arrive lands once they do. A same-conversation reset never arms this.
        if(on && state.roundsOpening && state.roundItems?.length) {
          state.roundsOpening=false;state.roundsPlace=readingPlace();
          void historyOutline(); // the pane may have opened before any rows existed, including a History/non-Manager view
          globalThis.opcSeenLatest?.placeOpening?.($('history-rounds-list'),state.roundsPlace);roundsHead();
        }
        // A newly selected conversation's read state can arrive after its outline. The existing repaint opportunity
        // completes the opening's aim too; after a touch or jump aimRounds is inert, so neither scroll follows the other.
        if(on && aim)aimRounds();
        return;
      }
      state.roundsDocked=on;state.roundsHostKey=key;
      if(changed){(on?pane:$('history')).append(panel);panel.setAttribute('role',on?'region':'dialog');
        if(on)readingResized();} // the toggle changed the column width: use its settled reading place, not pre-observer geometry
      roundsPanel(on,false,on); // only a toggle re-hosts; only a new host/conversation starts the list afresh
    }
    // @beacon[
    //   id=opc-pane@historyRoundsPanel,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=Opens the one desktop Rounds list in either host, aiming at the earliest unread else reading place else newest. The notes pill instead turns on the star filter and aims at the first listed note. Both aim until touched. The outline starts here and nothing in the head waits for it: Mark all read and Play unread act from the tap. Only the pop-up focuses the placed row or closes on Escape or an outside press; the docked pane never steals focus.,
    // ]
    function roundsPanel(open,back=false,reopen=false,firstNote=false) {
      const panel=$('history-rounds');if(!panel?.setAttribute || !open && state.roundsDocked || open===!!state.roundsShown && !reopen)return;
      if(firstNote)state.roundsStarred=true;
      state.roundsAim=false;
      state.roundsPlace=open?(firstNote?'note':readingPlace()):null;
      panel.hidden=!open;state.roundsShown=open?new Set():null;
      state.roundsOpening=open && !!state.roundsDocked && !state.roundItems?.length;
      const list=$('history-rounds-list');if(open)list.replaceChildren();
      // A ☆ set anywhere (here, on the message, a rollback) repaints the open list (opcItemStars, when there is one).
      state.roundsUnsubscribe?.();state.roundsUnsubscribe=open?globalThis.opcItemStars?.subscribe?.(()=>{if(state.roundsShown)paintRoundsPanel();}) || null:null;
      if(open)void historyOutline();  // the outline starts here; nothing waits for it
      latestBadge();  // paints the open panel; the rounds not on the page join the list as their outline arrives
      if(open) {
        // Place only the list; the pop-up focuses the placed row or Latest if no target was found.
        const placed=globalThis.opcSeenLatest?.placeOpening?.(list,state.roundsPlace);roundsHead();state.roundsAim=true;
        if(!state.roundsDocked)(placed?.querySelector('.round-jump') || $('history-rounds-latest')).focus?.({preventScroll:true});
      }
      else if(back && !$('history-latest-badge').hidden)$('history-latest-badge').focus?.({preventScroll:true});
      return true;
    }
    // The outline's rounds read in above the open panel: while you have not touched the list since it was placed (a press,
    // the wheel, a key, a touch: state.roundsAim), place the first unread round or first note as on opening.
    function aimRounds() {
      const list=$('history-rounds-list');
      if(!state.roundsShown || !state.roundsAim || (state.roundsPlace!=='note' &&
        (!state.rounds?.first || !list?.querySelector?.('[data-state="first"]'))))return;
      const placed=globalThis.opcSeenLatest?.placeOpening?.(list,state.roundsPlace);roundsHead();
      if(placed && $('history-rounds').contains(doc.activeElement))placed.querySelector('.round-jump')?.focus?.({preventScroll:true});
    }
    // Your place in the conversation, where the rounds panel opens (seen-latest.js placeRounds): the row across the middle
    // of the viewport (where showTurn centres a row it shows, so a round just clicked is the place), else the last row
    // above that line, else the first; {seq, epoch}, or null with no row on screen (💬 hidden, no layout).
    function readingPlace() {
      const v=$('history-viewport');if(!state.session || typeof v?.getClientRects!=='function' || !v.getClientRects().length)return null;
      const line=v.getBoundingClientRect().top+v.clientTop+v.clientHeight/2;
      let above=null,below=null;
      for(const row of state.rows.values()) {
        if(!row.node?.isConnected || !Number.isSafeInteger(row.seq))continue;
        const r=row.node.getBoundingClientRect();if(!r.height)continue;  // a row not displayed
        if(r.top<=line){if(!above || row.seq>above.seq)above=row;}else if(!below || row.seq<below.seq)below=row;
      }
      const row=above || below;return row?{seq:row.seq,epoch:state.epoch ?? null}:null;
    }
    // @beacon[
    //   id=opc-pane@desktopPaintRead,
    //   slice_labels=opc-pane,opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=This name delegates to the common presenter's read-slot paint through the row's own presenter handle; it repaints only that row's read slot, never held prose.,
    // ]
    function paintRead(row){return row && row.presenter.paintReadSlot();}
    // @beacon[
    //   id=opc-pane@desktopPlaceReadEnd,
    //   slice_labels=opc-pane,opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=The reply's end room now comes from the common presenter: this name delegates to its placeReadEnd, and the presenter's own read-slot and reply paint place the room.,
    // ]
    function placeReadEnd(row){return opcConversationPresenter.placeReadEnd(row);}
    function readEndHost(prose){return opcConversationPresenter.readEndHost(prose);}
    // Only the rows whose read-dot inputs moved are painted: each row keeps the tuple paintRead reads, and a row whose tuple
    // is unchanged is skipped with no DOM call. The tuple follows the common presenter's paintReadSlot, including the
    // fixed read slot and its star applicability; controls, the rail and the empty span keep their mounted identity.
    function paintReads() {
      const painted=state.readPaint || (state.readPaint=new WeakMap);
      for(const row of state.rows.values()) {
        const key=typeof row.starData?.key==='string'?row.starData.key:null,entry=key?state.readKeys?.get(key):null;
        const tuple=[row.node,row.read,row.readEnd,!!row.readRoom?.isConnected,row.speakEvent,row.copySource,!!row.starData,
          row.star,row.railNode,row.empty?.read,!!entry,
          typeof entry?.read==='boolean'?entry.read:null,!!key && globalThis.opcItemStars?.isStarred?.(key)===true];
        if(samePass(tuple,painted.get(row)))continue;
        painted.set(row,tuple);paintRead(row);
      }
    }
    function toggleRead(row) {
      const reads=roundReads(),key=row.starData?.key,entry=key && state.readKeys?.get(key);
      if(reads && entry)void reads.set(key,!entry.read);
    }
    // The panel's head counts the list itself (seen-latest.js listSummary): its unread rounds above, in and below the list's
    // view, in the pill's look (↑N ●N ↓N), recounted at each paint, at its placing and as the list scrolls.
    function roundsHead(s=state.rounds || NO_ROUNDS) {
      const lib=globalThis.opcSeenLatest,head=$('history-rounds-summary');if(!head)return;
      const said=lib?.listSummary?lib.listSummary($('history-rounds-list'),s):{text:lib?lib.summary(s):'',label:''};
      text(head,said.text);if(typeof head.setAttribute==='function'){if(said.label)head.setAttribute('aria-label',said.label);else head.removeAttribute('aria-label');}
    }
    // @beacon[
    //   id=opc-pane@paintRoundsPanel,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=Paints the existing desktop Rounds host through the shared painter, passing independent OR'd Desk/star/note display choices and keeping the existing unread counts, commands, placement and marks owners. Header controls only change that presentation.,
    // ]
    function paintRoundsPanel() {
      // A different view can temporarily lack rows; do not paint an empty window over the docked list.
      if(state.roundsDocked && !state.roundItems && state.roundsShown?.size)return;
      const s=state.rounds || NO_ROUNDS,lib=globalThis.opcSeenLatest,stale=!!state.session && (state.blocked || !!state.resyncWarn);
      const store=globalThis.opcItemStars?.available?globalThis.opcItemStars:null,only=!!store && !!state.roundsStarred;
      const reads=roundReads(),opened=state.roundsOpened?.key===roundsKey()?state.roundsOpened.id:null;
      const shown=lib?lib.paintRounds($('history-rounds-list'),s,{shown:state.roundsShown,jump:jumpRound,stars:{store,only},desk:!!state.roundsDesk,notedOnly:!!state.roundsNoted,reads,opened,you:role(state.session || {})==='subagent'?'Prompt':'You',
        hold:globalThis.opcItemStars?.readWhole && $('item-stars')?roundWhole:null,onNoteLayout:roundsHead,rowSource:roundSource,
        // B1 listening: each readable row's 🔊 and its ⋯'s first Read aloud open that exact message through the one rounds
        // owner (no mark, no jump). Without the player loaded there is no icon and no menu action.
        aloud:globalThis.opcReadAloud?item=>void roundsOwner?.readAloud({uuid:item.uuid,seq:item.seq,time:item.time,kind:item.role==='user'?'user':'assistant',star:item.star}):null}):0;
      // Mark all read: only with a store; it acts from the tap and never waits for the outline.
      const all=$('history-rounds-seen');if(all){all.hidden=!reads;all.disabled=!reads || !s.total;}
      // Play unread: the earliest unread reply in the ledger, then Next unread. Only with the marks store and the player;
      // never disabled for an outline, a count or a filter — with no unread reply it opens and writes nothing.
      const play=$('history-rounds-play');if(play)play.hidden=!reads || !globalThis.opcReadAloud;
      $('history-rounds-empty').hidden=shown>0;roundsHead(s);
      // Red while any round is unread, and then a click target (Enter too) that brings the first unread round into view.
      const sum=$('history-rounds-summary');if(sum?.dataset){if(s.total)sum.dataset.unseen='true';else delete sum.dataset.unseen;
        if(typeof sum.removeAttribute==='function'){if(s.total){sum.tabIndex=0;sum.title='Show the first unread round';}else{sum.removeAttribute('tabindex');sum.removeAttribute('title');}}}
      text($('history-rounds-empty'),only || state.roundsDesk || state.roundsNoted?'No row matches these choices.':archived(state.session)?'No finished round in this conversation.':'No finished round here yet.');
      const filter=$('history-rounds-starred');if(filter?.setAttribute){filter.hidden=!store;filter.setAttribute('aria-pressed',String(only));}
      $('history-rounds-desk')?.setAttribute('aria-pressed',String(!!state.roundsDesk));
      $('history-rounds-noted')?.setAttribute('aria-pressed',String(!!state.roundsNoted));
      text($('history-rounds-latest'),stale?'⟳ Reconnect':'↓ Latest');
      if(state.roundsPlace==='note')aimRounds();
    }
    // The command owner freezes the row and records ↩ before awaiting Show; only its current landing closes the pop-up.
    // Repaint ↩ in place immediately, retaining the docked list's rows, scroll and focus. No read mark changes.
    function jumpRound(id,message=null,item=null) {
      void roundsOwner?.jump({id,message,item});
      if(state.roundsShown){state.roundsAim=false;paintRoundsPanel();} // ↩ in place, with no rebuild, re-placement or focus change
    }
    // @beacon[
    //   id=opc-pane@historyRoundWhole,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=Delegates the rounds row's hold or right-click to the command owner's Whole: the existing ★ reader over the unchanged list, with current words through roundSource or one ordinary position read checked by uuid. Only a reader close requesting refocus returns focus to a connected pop-up row; the docked pane never takes it.,
    // ]
    function roundWhole(target) {
      roundsOwner?.readWhole({item:target?.item,li:target?.li});
    }
    // The rounds list's Copy text source (seen-latest.js paintRounds' rowSource): that row's whole message by roundWhole's
    // own text rule, the resident row's current event text (never held paint) or one ordinary page read from its position.
    async function roundSource(item) {
      if(!state.session || !item)return null;
      const row=[...state.rows.values()].find(r=>item.uuid?rowUuid(r)===item.uuid:r.seq===item.seq);
      return typeof row?.event?.text==='string'?row.event.text:await wholeText(item);
    }
    // One message's whole text read by its position (one ordinary page from its seq), checked by its uuid (else its seq in
    // the same file epoch): rounds above the loaded window come from the lean outline, which cuts long text.
    async function wholeText(item) {
      const session=state.session,scope=state.scope,epoch=state.epoch;
      const data=await json(address({fromSeq:item.seq}));envelope(data,archived(session)?'history':isOpenCode(session)?'opencode':hostBackend(session));
      const event=data.sessionRef===session.sessionRef && data.scopeRef===scope?.scopeRef && Array.isArray(data.events)?
        data.events.find(e=>item.uuid?e?.uuid===item.uuid:e?.seq===item.seq && data.fileEpoch===epoch):null;
      if(typeof event?.text!=='string')throw new Error('that message is not in this conversation any more');
      return event.text;
    }
    // The CURRENT exact source of one mounted row (Q2): its current model event's text when it has one, else the existing
    // position read (wholeText: one ordinary page from its seq, checked by uuid). Copy text, row Read Aloud and Read & next use it.
    function rowSource(row) {
      const event=row?.event;if(!event)return Promise.resolve(null);
      return typeof event.text==='string'?Promise.resolve(event.text):wholeText({uuid:event.uuid,seq:row.seq,time:event.time});
    }
    function ribbon() {
      const loading=loadState(),again=$('ribbon-reconnect'),stale=loading==='stale',behind=loading==='behind';
      if(again){again.disabled=!!state.reconnecting;again.dataset.attention=String(stale);text(again,state.reconnecting?'⟳ Reconnecting …':'⟳ Reconnect');}
      const button=$('history-follow');if(!button)return;
      latestBadge();
      // ★ Starred's This conversation (and the name under it) and This program follow the conversation on screen.
      const here=Object.values(starsHere()).join('\n');if(here!==state.starsHere){state.starsHere=here;globalThis.opcItemStars?.repaintList?.();}
      // Following lit means pinned to the newest turn the server has: a view that stopped updating
      // (an expired handle, a refused read) never shows it, whatever the toggle was.
      button.setAttribute('aria-pressed',String(state.follow && !stale));
      if(stale)button.dataset.state='stale';else delete button.dataset.state;
      const suffix={newer:' · loading newer',older:' · loading older','still-loading':' · still loading',reconnecting:' · reconnecting'}[loading] || '';
      text($('history-follow-label'),stale?'Not updating':state.follow?'Following'+suffix:
        (state.selectionPause?'Paused · text selected':'Paused')+(state.roundsNote?' · '+state.roundsNote:'')+(behind?' · newer below':''));
      button.title=stale?'This conversation stopped updating: '+(state.resyncWarn || state.blockedReason || 'the server refused the next read')+'. Newer messages may exist. ⟳ Reconnect (right end of this ribbon) renews it in place and follows its newest turn.':
        state.follow?'Following the newest turn. Click (or scroll up) to pause; the view then never moves on its own.':
        'Paused: new turns are added below without moving your view. Click to jump to the newest turn and follow it'+(state.followPaused?'; scrolling to the bottom also resumes.':'.');
      const tools=$('history-tools'),chip=$('ribbon-tools');if(chip&&tools)chip.setAttribute('aria-pressed',String(!!tools.checked));
      const agents=$('ribbon-subagents');if(agents){agents.setAttribute('aria-pressed',String(!state.activityHidden));
        agents.title=state.activityHidden?'Subagent activity folded: each group shows one header line. Click to show every entry.':'Subagent activity shown (one colored group per subagent between your turns). Click to fold each group to one line.';}
      const viewOnly=!!state.session && state.viewOnly===identityOf(state.session);
      if($('ribbon-session')){text($('ribbon-session'),state.session?(state.session.manager?'OpenCode Manager · ':'')+sessionName(state.session)+(viewOnly?' · view only':''):'');
        $('ribbon-session').title=!state.session?'':(viewOnly?'Opened from the ★ list, view only: Send and Refine stay with your Manager (▤ in the list, or Use as Send / Refine target, selects this one)\n':'')+
          (archived(state.session)?'📦 History · '+state.session.key+' · read-only':isOpenCode(state.session)?
          (state.session.manager?'OpenCode Manager '+state.session.id+' · direct Send/Refine target · validated by full id':'OpenCode session '+state.session.id+' · view only'):'UUID '+(state.session.uuid || 'unknown'));}
      for(const id of ['nav-start','nav-user-prev','nav-user-next','nav-final-prev','nav-final-next'])if($(id))$(id).disabled=!state.session;
    }
    // Jump to the previous/next turn of one kind relative to the top of the view.
    const LAND=6;
    // Answers whether it moved; navigate() loads more history when it did not.
    function jump(kind,direction) {
      const viewport=$('history-viewport'),top=viewport.getBoundingClientRect().top;let target=null;
      const last=state.lastJump?.kind===kind?state.lastJump:null;
      for(const key of snapshot().order){const row=rowView(key);if(!row?.node.classList.contains(kind) || row.node.offsetParent===null)continue;
        const y=row.node.getBoundingClientRect().top-top;
        // A jump lands its target 6px below the top: "next" must look past that spot,
        // or it finds the same row again (it used to stick on the first one). Near the
        // bottom the view cannot scroll that far, so the row just jumped to is skipped too.
        const stuck=last && last.key===key && Math.abs(last.y-y)<2;
        if(direction<0 && y<-4 && !(stuck && last.direction<0))target=row;
        else if(direction>0 && y>LAND+4 && !stuck){target=row;break;}}
      if(!target)return false;
      if(state.follow)setFollow(false,{byScroll:true});
      const requested=viewport.scrollTop+(target.node.getBoundingClientRect().top-top-LAND);
      viewport.scrollTop=requested;
      state.lastJump={kind,direction,key:target.key,y:target.node.getBoundingClientRect().top-top};
      rememberReading({landed:true,requested});
      return true;
    }
    function contains(node,child) { for(let at=child;at;at=at.parentNode)if(at===node)return true;return false; }
    function selected(node) {
      const selection=doc.getSelection?.();if(!selection || selection.isCollapsed || !selection.rangeCount)return false;
      if(contains(node,selection.anchorNode)||contains(node,selection.focusNode))return true;
      for(let i=0;i<selection.rangeCount;i++)try{if(selection.getRangeAt(i).intersectsNode(node))return true;}catch(_){/* detached range */}
      return false;
    }
    function protectedRow(row) {return selected(row.node)||contains(row.node,doc.activeElement);}
    function removesFocusedTool(row,event) {return row.calls.some(call=>contains(call.node,doc.activeElement)&&!(event.calls || []).some(c=>c.id===call.id&&c.block===call.block)) ||
      row.thinking.some(block=>contains(block.node,doc.activeElement)&&!listField(event.thinking,'thinking').some(b=>b?.blockIndex===block.blockIndex));}
    function text(node,value) {if(node.textContent!==value)node.textContent=value;}
    function mark() {
      // One page's mark work: only the calls of the rows the page names (classify's roleChanges rows, plus its rebound rows, whose OpenCode call keys presentRun rebinds to the page's epoch), unless the page was a full pass or the marked keys changed.
      const changes=state.markChanges;state.markChanges=null;
      const keys=[state.accepted?.key ?? null,state.pending?.key ?? null,state.failed ?? null];
      const all=!changes || changes.full || !state.markKeys || keys.some((key,i)=>key!==state.markKeys[i]);
      state.markKeys=keys;
      const paint=call=>{
        const key=call.key,node=call.node;
        node.classList.toggle('accepted',state.accepted?.key===key);node.classList.toggle('pending',state.pending?.key===key);node.classList.toggle('failed',state.failed===key);
        node.setAttribute('aria-pressed',String(state.accepted?.key===key));
      };
      if(all){for(const row of state.rows.values())for(const call of row.calls)paint(call);return;}
      const visit=new Set(changes.rows);
      for(const key of changes.rebound){const row=state.rows.get(key);if(row)visit.add(row);}
      for(const row of visit)for(const call of row.calls || [])paint(call);
    }
    // Refresh only an OpenCode button's witness, never its mounted body or disclosure.
    function bindOpenCodeCall(call,epoch) {
      const {sessionRef,scopeRef,recordRef,...identity}=call.openCodeIdentity;
      const key=JSON.stringify([sessionRef,scopeRef,epoch,recordRef,call.block,call.id,identity.callRef]);
      call.key=key;
      call.node.onclick=()=>inspect({key,backend:'opencode',...identity,fileEpoch:epoch});
    }
    function updateRow(row,event,epoch){return desktopPresenter().paintRow(row,event,epoch);}
    // A message the 🔊 can read aloud: a stored record id to key its saved reading by (and cut the context at), and the
    // shared player loaded (read-aloud.js).
    function speakable(event) {return typeof event?.uuid==='string' && /^[A-Za-z0-9_.:-]{1,200}$/.test(event.uuid) && !!globalThis.opcReadAloud;}
    // @beacon[
    //   id=opc-pane@readAloudTurn,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The turn or thinking block's 🔊 delegates exact non-empty words to the Rounds command owner, which captures native identity, context-before and raw time and supplies one rounds playlist for eligible text; the existing player and editor settings remain the host's.,
    // ]
    function readAloud(event,part='text',text=event?.text) {
      if(!event || !speakable(event) || typeof text!=='string' || !text.trim())return;
      if(roundsOwner)void roundsOwner.readAloud({uuid:event.uuid,seq:event.seq,time:event.time,kind:event.kind,part,text});
    }
    // The player's spec for one message (or thinking block); time stays the raw native event fact, not its caption.
    function readAloudSettings() { try { return parentEditor?.opcRefineSettings?.() || null; } catch (_) { return null; } }
    function readAloudThinking() {
      // Don't resolve all prompt parts for each row just to read its warning level.
      try { return parentEditor?.getThink?.() ?? readAloudSettings()?.thinking ?? opcReadAloud.ownThinking(); }
      catch (_) { return opcReadAloud.ownThinking(); }
    }
    function readAloudSpec(event,part,text) {
      const session=state.session,oc=isOpenCode(session),thinking=part!=='text';
      const badge=!oc && session?ROLE_BADGE[realRole(session)]:null;
      const label=(badge && !/^(History|Unknown host role)$/.test(badge)?badge:null) || (session?.label!=='Session'?session?.label:null) ||
        (oc?(session?.manager?'OpenCode Manager':session?.agent || 'OpenCode'):'agent');
      const contextQuery=oc?{backend:'opencode',id:session.id}:ref(state.target)?{backend:hostBackend(session),targetRef:state.target}:null;
      return {doc,backend:oc?'opencode':hostBackend(session),conversation:(oc?session?.id:session?.uuid) || (oc?'opencode':hostBackend(session)),
        message:event.uuid,part,text,time:event.time,
        speaker:event.kind==='user'?'the user':thinking?'the assistant ('+label+'), thinking to itself before it answered':'the assistant ('+label+')',
        title:[session?sessionName(session):'',event.kind==='user'?'You':thinking?label+' · thinking':label,fullTime(event.time)].filter(Boolean).join(' · '),
        contextQuery,contextNote:contextQuery?'':'no conversation context (this view is not a main conversation path)',
        settings:readAloudSettings};
    }
    // @beacon[
    //   id=opc-pane@readAloudNext,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=Compatibility delegate to the Rounds command owner's one live playlist: legacy state and markCurrent map to its captured identity, preparation and single-key explicit mark command. This page owns no second next-unread or late-open decision.,
    // ]
    function readAloudNext(event) {
      return roundsOwner?.readAloudNext({uuid:event.uuid,seq:event.seq,time:event.time,kind:event.kind});
    }
    // The reply view lives in the page around this frame, beside the text box it covers; none there, no ↩.
    function replyView(){try{return globalThis.parent!==globalThis && globalThis.parent?.opcReply?.open?globalThis.parent.opcReply:null;}catch(_){return null;}}
    // The head's ↩ and its twin at the reply's end open the view on the same stamped turn: one path for both.
    function openRowReply(row){const e=row.speakEvent;if(!row.starData)return;replyView()?.open({star:row.starData,archived:archived(state.session),who:e?.kind==='user'?'user':'assistant',speaker:row.role.textContent,time:e?.time,title:state.session?.title || '',text:row.copySource || ''});}
    // @beacon[
    //   id=opc-pane@desktopMakeRow,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=Builds one conversation row through the common presenter: this name only delegates to its mountRow, which builds the row shell, note line and prose and paints it.,
    // ]
    function makeRow(event,epoch,record){return desktopPresenter().mountRow(record,epoch);}
    // The one common presenter for this viewer, built lazily once every page script has loaded: the item facade is
    // read then, the host is this page's own state and device seam, and the rounds adapters are today's read index
    // and toggle. A page without the facade keeps today's no-op actions.
    let commonPresenter=null;
    function desktopPresenter(){
      return commonPresenter || (commonPresenter=globalThis.opcConversationPresenter.createConversationPresenter({host:desktopHost(),
        itemActions:globalThis.opcItemStars,
        replyOpener:openRowReply,
        rounds:{readOf:row=>typeof row.starData?.key==='string'?(state.readKeys?.get(row.starData.key) ?? null):null,toggle:toggleRead}}));
    }
    // This page's host members: a state read for the projection and the call keys, and the device handoffs the
    // common presenter may not make itself.
    function desktopHost() {
      return {
        context() {
          const session=state.session;
          return {descriptor:descriptorOf(session),backend:isOpenCode(session)?'opencode':'claude',archived:archived(session),
            subagent:role(session || {})==='subagent',sessionRef:session?.sessionRef,scopeRef:state.scope?.scopeRef,
            sessionId:isOpenCode(session)?session.id:null,title:session?.title || ''};
        },
        tools:{bind:bindCall,time:call=>paintCallTime(call)},
        geometry:{touch:false},
        focus:null,
        clipboard:{copy:(button,text)=>copyText(button,text),direct:false},
        disclosure:{thinkingOpen:block=>block.streaming===true},
        reader:{speak:(row,part,text)=>readAloud(row.speakEvent,part,text),
          speakWarn:button=>globalThis.opcReadAloud?.warnRewrite(button,readAloudThinking),
          rowSource},
      };
    }
    // Device activation of one call bar, after the common builder set its identity: today's archived preview,
    // Claude Inspect, OpenCode part binding, not-inspectable state and child link.
    function bindCall(call,witness) {
      const button=call.node,hist=archived(state.session),oc=isOpenCode(state.session),sessionId=oc?state.session.id:null,status=callStatus(witness.status);
      button.classList.toggle('archived-call',hist);
      if(hist) {
        // 📦 An archived call is its one-line preview: nothing to inspect, the bar stays as it reads.
        button.onclick=null;button.setAttribute('aria-disabled','true');button.setAttribute('aria-label',witness.name+' · '+status+' · archived preview (no Inspect)');
        button.title='Archived: a one-line preview of this call (no Inspect)';
      } else if(!oc)button.onclick=()=>inspect({key:witness.key,callRef:witness.callRef,fileEpoch:witness.epoch});
      else if(typeof witness.messageId==='string' && witness.messageId && Number.isSafeInteger(witness.partIndex) && witness.partIndex>=0) {
        // The exact OpenCode part, frozen into the click before any await (backend, session, message, part, epoch).
        call.openCodeIdentity={sessionRef:state.session.sessionRef,scopeRef:state.scope.scopeRef,recordRef:witness.recordRef,
          sessionId,messageId:witness.messageId,partIndex:witness.partIndex,partId:witness.id,callRef:witness.callRef};
        button.disabled=false;bindOpenCodeCall(call,witness.epoch);
      } else {call.openCodeIdentity=null;button.onclick=null;button.disabled=true;button.setAttribute('aria-label',witness.name+' · '+status+' · not inspectable: no complete part identity');}
      // A subagent call's child session opens as its own conversation, beside (never inside) the Inspect bar; an
      // archived call's childKey opens the archived child the same way, read-only.
      const child=oc && typeof witness.childSessionId==='string' && /^ses_[A-Za-z0-9]{8,64}$/.test(witness.childSessionId)?witness.childSessionId:null;
      const childKey=hist && typeof witness.childKey==='string' && HISTORY_KEY.test(witness.childKey)?witness.childKey:null,childName=child || childKey?.slice(childKey.indexOf(':')+1);
      if(childName) {
        if(!call.child){call.child=element('button',undefined,'oc-child-link');call.child.type='button';}
        text(call.child,'↳ Open child conversation · '+childName);call.child.setAttribute('aria-label','Open child conversation '+childName);
        call.child.title='Open the session this call started ('+childName+') as its own conversation here'+(childKey?', read-only from 📦 History':'')+'. It does not inspect this call.';
        call.child.onclick=event=>{event?.stopPropagation?.();const intent=selection.begin('view');void (childKey?openArchived(childKey,{intent}):openOpenCode(child,{intent}));};
      } else if(call.child){call.child.remove();call.child=null;}
    }
    const TURNS=['turn-user','turn-final','turn-mid','turn-tools','turn-thinking'];
    // ------------------------------------------------------------- subagent activity
    // One color per subagent, by its index among the Manager's subagents (cycling).
    const PALETTE=['#e6a23c','#4fc3f7','#ce93d8','#81c784','#ff8a65','#f48fb1','#c5e1a5','#9fa8da','#4db6ac','#fff176'];
    const RUNNING=['pending-or-missing','not-final-fragment','streaming'];
    // Host activity states that evidence work actually in flight. Absent/unknown activity is not a
    // running claim: only a recorded working state is (idle never is).
    const WORKING_ACTIVITY=new Set(['thinking','writing','tool','retrying','permission']);
    // An OpenCode busy fact older than this is no longer evidence of anything running (a visible page
    // reads it every second while busy, and a failed read names itself in observationError).
    const BUSY_FACT_MS=15000;
    function agentInfo(agent) {return state.agents.get(agent) || null;}
    function agentColor(agent) {const i=agentInfo(agent)?.index;const n=Number.isSafeInteger(i)?i:[...state.agents.keys()].indexOf(agent);return PALETTE[((n%PALETTE.length)+PALETTE.length)%PALETTE.length];}
    function agentName(agent) {const info=agentInfo(agent);return info?.description || info?.subagentType || 'subagent';}
    function turnRow(row) {return !!row && TURNS.some(name=>row.node.classList.contains(name));}
    // @beacon[
    //   id=opc-pane@ingestSubagentActivity,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Keeps conversation-only subagentActivity entries and per-agent labels (description, color index, running state) keyed for in-place updates; bounded and reset with selection, separate from the sidebar activity map.,
    // ]
    function ingestActivity(data) {
      for(const a of listField(data.subagents,'subagents'))if(a && typeof a.agent==='string')state.agents.set(a.agent,a);
      if(!Array.isArray(data.subagentActivity))return;
      for(const e of data.subagentActivity)if(e && typeof e.key==='string' && typeof e.agent==='string' && Number.isSafeInteger(e.ordinal))state.subagentActivity.set(e.key,e);
      if(state.subagentActivity.size>4000)for(const e of [...state.subagentActivity.values()].sort((a,b)=>a.ordinal-b.ordinal).slice(0,state.subagentActivity.size-4000))state.subagentActivity.delete(e.key);
    }
    function fillEntry(item,e,info) {
      const [time,name,preview]=item.node.children;text(time,clock(e.time));
      const flat=value=>String(value || '').replace(/\s+/g,' ').trim().slice(0,240);
      let running=false;
      if(e.type==='call') {
        let shown='';try{shown=opcToolPreview.preview(e.previewData,e.name,{descriptor:true});}catch(_){shown='';}
        text(name,e.name);text(preview,flat(shown));
        running=RUNNING.includes(e.status) && info?.state==='running';
        item.node.title=e.name+' · '+(running?'running now':callStatus(e.status))+(clock(e.time)?' · '+clock(e.time):'')+' · click to open it in the tool inspector';
        if(ref(e.callRef))pressable(item.node,()=>inspect({key:'activity:'+e.key,callRef:e.callRef,fileEpoch:state.epoch}));
      } else if(e.type==='text') {
        text(name,'wrote');text(preview,flat(e.text));item.node.title='Subagent text (shortened)';
      } else {
        const agentTask=e.taskType==='local_agent';
        text(name,agentTask?(e.status==='task_started'?'started':(e.taskStatus || 'finished')):'background '+(e.taskStatus==='failed'?'✗':e.taskStatus?'✓':'…'));
        text(preview,flat(agentTask && e.status==='task_started'?e.description:(e.summary || e.description)));
        item.node.title=agentTask?'The subagent '+(e.status==='task_started'?'started':'finished'):'A background command the subagent started (run_in_background)';
      }
      item.node.classList.toggle('running',running);item.node.classList.toggle('error',e.status==='error' || e.taskStatus==='failed');
    }
    function groupKey(after,agent) {return (state.session?.uuid || state.session?.sessionRef || '')+'|'+after+'|'+agent;}
    // Expanded by default; a group Dan folds (or reopens) by hand keeps that choice across reloads.
    function rememberGroup(key,closed) {
      state.groupClosed.delete(key);if(closed)state.groupClosed.add(key);
      const kept=[...state.groupClosed].slice(-GROUPS_CLOSED_MAX);state.groupClosed=new Set(kept);storeList(GROUPS_CLOSED,kept);
    }
    function renderGroup(run,after,agent,list) {
      const key=groupKey(after,agent);let g=run.groups.get(agent);
      if(!g) {
        const node=element('details',undefined,'subagent-group'),summary=element('summary'),body=element('div',undefined,'sg-entries');
        summary.append(element('span','⚑','sg-mark'),element('span',undefined,'sg-name'),element('span',undefined,'sg-count'),element('span',undefined,'sg-time'));
        node.append(summary,body);node.open=!state.activityHidden && !state.groupClosed.has(key);
        // Only Dan's own click on the summary records a choice; programmatic opens/folds never do.
        summary.addEventListener?.('click',()=>{if(!state.activityHidden)setTimeout(()=>rememberGroup(key,!node.open),0);});
        g={node,summary,body,entries:new Map()};run.groups.set(agent,g);
      }
      const info=agentInfo(agent),calls=list.filter(e=>e.type==='call').length,first=fullTime(list[0].time);
      const sameDay=new Date(list[0].time*1000).toDateString()===new Date(list.at(-1).time*1000).toDateString(),last=fullTime(list.at(-1).time,{timeOnly:sameDay});
      g.node.style.setProperty('--agent-color',agentColor(agent));
      text(g.summary.children[1],agentName(agent));
      text(g.summary.children[2],calls+' call'+(calls===1?'':'s')+(list.length>calls?' · '+(list.length-calls)+' other':''));
      text(g.summary.children[3],first+(last && !first.endsWith(last)?' – '+last:''));
      g.node.title=(info?.subagentType || 'subagent')+' · '+agentName(agent)+' · '+(info?.state==='running'?'running':info?.state || 'state unknown')+' · subagent activity, display only';
      g.node.classList.toggle('running',info?.state==='running');
      const nodes=[];
      for(const e of list) {
        let item=g.entries.get(e.key);
        if(!item){item={node:element('div',undefined,'sg-entry')};item.node.append(element('span',undefined,'sg-etime'),element('span',undefined,'sg-ename'),element('span',undefined,'sg-epreview'));g.entries.set(e.key,item);}
        const signature=JSON.stringify(e)+'|'+(info?.state || '');if(item.signature!==signature){item.signature=signature;fillEntry(item,e,info);}
        nodes.push(item.node);
      }
      for(const [k,item] of g.entries)if(!nodes.includes(item.node))g.entries.delete(k);
      if(g.body.children.length!==nodes.length || nodes.some((n,i)=>g.body.children[i]!==n))g.body.replaceChildren(...nodes);
      return g.node;
    }
    // @beacon[
    //   id=opc-pane@renderSubagentActivity,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Renders the conversation-only subagentActivity store between primary turns: tiny colored groups, expanded by default or header-only when hidden, after the turn and folded records; entries Inspect their call and nodes move only when misplaced. Each run finds its turn by the model position, as roleChanges does, and scans the resident order only when that position does not hold the turn; a run's placement is read from its own siblings.,
    // ]
    function renderActivity() {
      const host=$('history-events');if(!host)return;
      const runs=new Map(),{order,coverage}=snapshot();
      for(const e of state.subagentActivity.values()){const k=e.after ?? '';if(!runs.has(k))runs.set(k,[]);runs.get(k).push(e);}
      const keep=new Set();
      for(const [after,entries] of runs) {
        let refNode=null;
        if(after) {
          const record=model.lookupRow(after),pos=record?.seq-coverage.lo,at=Number.isSafeInteger(pos) && order[pos]===record.key?pos:order.indexOf(record?.key);if(at<0)continue;
          let j=at+1;while(j<order.length && !turnRow(rowView(order[j])))j++;
          refNode=j<order.length?rowView(order[j]).node:null;
        } else {
          if(!order.length || !coverage.atStart)continue; // the session's start is not resident
          refNode=rowView(order[0]).node;
        }
        let run=state.runs.get(after);
        if(!run){run={after,node:element('div',undefined,'subagent-run'),groups:new Map()};state.runs.set(after,run);}
        keep.add(after);
        const byAgent=new Map();
        for(const e of entries.sort((a,b)=>a.ordinal-b.ordinal)){if(!byAgent.has(e.agent))byAgent.set(e.agent,[]);byAgent.get(e.agent).push(e);}
        const nodes=[...byAgent].map(([agent,list])=>renderGroup(run,after,agent,list));
        for(const agent of [...run.groups.keys()])if(!byAgent.has(agent))run.groups.delete(agent);
        if(run.node.children.length!==nodes.length || nodes.some((n,i)=>run.node.children[i]!==n))run.node.replaceChildren(...nodes);
        const placed=run.node.parentNode===host && run.node.nextElementSibling===(refNode || null);
        if(!placed){if(refNode && host.insertBefore)host.insertBefore(run.node,refNode);else host.append(run.node);}
      }
      for(const [after,run] of state.runs)if(!keep.has(after)){run.node.remove();state.runs.delete(after);}
    }
    function setActivityHidden(hidden) {
      // The chip folds every group for this page view only: a reload starts expanded again.
      state.activityHidden=!!hidden;
      const saved=anchor();
      for(const run of state.runs.values())for(const [agent,g] of run.groups)g.node.open=!state.activityHidden && !state.groupClosed.has(groupKey(run.after,agent));
      if(state.follow)stickToLatest();else restoreAnchor(saved);ribbon();
    }
    // Agent IDs running under this explicit parent, from liveOf's newest native
    // background-task registry only (local_agent or the older untyped task shape).
    function runningAgents(parentRow) {
      if(hostActivityFailure(parentRow))return new Set();
      const ids=new Set(),tasks=liveOf(parentRow).background_tasks;
      if(tasks && typeof tasks==='object' && !tasks.status)for(const [id,t] of Object.entries(tasks))if(!t || t.task_type==='local_agent' || t.task_type===undefined)ids.add(id);
      return ids;
    }

    function roleChanges(patch,order) {
      const child=role(state.session || {})==='subagent',who=isOpenCode(state.session) || state.session?.archivedBackend==='opencode'?'OpenCode':'Claude';
      let full=!patch || state.roleChild!==child || state.roleWho!==who;
      const keys=new Set([...(patch?.head || []),...(patch?.tail || []),...(patch?.paint || [])]);
      for(const key of patch?.rebound || [])
        if(model.lookupRow(key)?.signature!==views.get(key)?.roleSig)keys.add(key);
      if((patch?.remove || []).some(item=>item.side==='tail') && order.length)keys.add(order[order.length-1]);
      const idx=new Set(),rows=[],lo=snapshot().coverage.lo;
      for(const key of keys) {
        const record=model.lookupRow(key),row=views.get(key),at=record?.seq-lo;
        if(row)rows.push(row);
        if(Number.isSafeInteger(lo) && Number.isSafeInteger(record?.seq) && order[at]===record.key)idx.add(at);
        else full=true;
      }
      return {full,idx:[...idx].sort((a,b)=>b-a),rows};
    }
    function roleRegions(changes,order) {
      const n=order.length;
      if(changes.full)return n?[[0,n-1]]:[];
      const boundary=i=>{const f=views.get(order[i])?.facts;return !!f && (f.result || (!f.empty && f.display.role==='user' && f.prose.hasProse));};
      const regions=[];
      for(const at of changes.idx) {
        const next=regions[regions.length-1];
        if(next && at>=next[0])continue;
        let lo=at,hi=at;
        while(lo>0 && !boundary(lo-1))lo--;
        // A changed boundary can join the region already scanned above it; do not scan that round twice.
        while(hi+1<n && (!next || hi+1<next[0]) && !boundary(hi+1))hi++;
        if(next && hi+1===next[0]){next[0]=lo;continue;}
        regions.push([lo,hi]);
      }
      return regions;
    }
    function paintRoles(order,lo,hi,child,who) {
      let toolsAhead=false;
      for(let i=hi;i>=lo;i--) {
        const row=views.get(order[i]),f=row?.facts;if(!f)continue;
        const record=model.lookupRow(order[i]),held=!!record?.deferred;
        row.roleSig=record?.signature;
        if(!held)row.silent=f.empty && f.display.silent;
        let turn=null,label=String(f.kind);
        if(f.result)toolsAhead=false;
        else if(f.empty)label='';
        else if(f.display.role==='user'){if(f.prose.hasProse){turn='turn-user';label=child?'Prompt':'You';toolsAhead=false;}}
        else if(f.display.role==='meta' && f.kind==='user')label='meta message'+(f.originKind?' · '+f.originKind:'');
        else if(f.oc?.quiet)label=f.oc.quiet;
        else if(f.oc?.what){label=who+' · '+f.oc.what;if(f.kind==='shell')turn='turn-tools';}
        else if(f.kind==='assistant') {
          if(f.calls){turn='turn-tools';label=who+' · tools';toolsAhead=true;}
          else if(f.isMeta===true)label=who+' · '+(f.originKind || 'recorded detail');
          else if(f.prose.hasProse){const final=!toolsAhead && !f.partial;turn=final?'turn-final':'turn-mid';label=final?who+' · answer':who;}
          else if(f.thinking){turn='turn-thinking';label=who+' · thinking';}
          else label=who;
        } else if(f.kind==='task')label='Task observation';
        if(!held) {
          for(const name of TURNS)row.node.classList.toggle(name,name===turn);
          row.node.classList.toggle('event-quiet',!f.empty && !!f.oc?.quiet);
          row.node.classList.toggle('event-silent',f.empty && row.silent);row.node.classList.toggle('event-flagged',f.empty && !row.silent);
        }
        if(row.role)text(row.role,label);
        // Claude blocks only (answer, tools, thinking, prose): the model/level recorded on that message.
        if(row.model)text(row.model,f.kind==='assistant' && label && row.turnModel?row.turnModel.text:'');
      }
    }
    // @beacon[
    //   id=opc-pane@classifyClaudeTurns,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=Paints turn roles, labels, captions and flags from each row's C2 facts (display.role and prose, never legacy text), only over a page's changed rows and their round: from the nearest boundary before each change (a user message with prose or a result receipt) to the nearest after it, or to the window's edge where no boundary is resident, so the whole window only when one round fills it or the changes span it. A full pass otherwise happens only when no patch was recorded, a change cannot be placed, or the view's subagent or speaker inputs changed. A row whose newer version is held keeps the turn class and the hiding classes (silent, flagged, quiet) its painted version gave it until release, so a settle never moves selected words; its label and caption follow current facts at once. Rounds membership is the Rounds owner's (conversation-rounds.js), from the same facts.,
    // ]
    function classify() {
      const patch=state.rolePatch;state.rolePatch=null;
      const child=role(state.session || {})==='subagent',who=isOpenCode(state.session) || state.session?.archivedBackend==='opencode'?'OpenCode':'Claude';
      const {order}=snapshot(),changes=roleChanges(patch,order);
      state.markChanges={full:changes.full,rows:changes.rows,rebound:patch?.rebound || []};
      for(const [lo,hi] of roleRegions(changes,order))paintRoles(order,lo,hi,child,who);
      state.roleChild=child;state.roleWho=who;
      markRunning(child,Date.now(),changes.rows);
    }
    // @beacon[
    //   id=opc-pane@paintCallTime,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One conversation call's time cell in place: the stored total (callDuration, from the call's stored time and its result's stored resultTime) once finished, else a whole-second elapsed time ("12s so far", elapsedText) while it is marked running; an unknown start, a clock reading before it or a missing stored end stays blank, never a guessed number. Text and title only, so a once-a-second tick never rebuilds a row, moves scroll or reads anything.,
    // ]
    function paintCallTime(call, now=Date.now()) {
      const node=call.time;if(!node)return;
      const start=Number.isFinite(call.startMs)?call.startMs:null,running=call.running===true;
      const took=running?(start!==null?globalThis.opcToolReading?.elapsedText?.(start,now) || '':''):
        start!==null&&Number.isFinite(call.endMs)?globalThis.opcToolReading?.callDuration?.(start,call.endMs) || '':'';
      // "so far" keeps a live number from reading as a finished duration.
      text(node,running&&took?took+' so far':took);node.hidden=!took;
      node.title=running?(took?'Running for '+took+': from the call to now':start===null?'Running now: its start time is not recorded':'Running now: its elapsed time is unavailable'):
        took?'Took '+took+': from the call to its stored result':'';
      node.dataset.running=String(running);
    }
    // @beacon[
    //   id=opc-pane@tickCallTimers,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Once-a-second running-tool strip and elapsed cells: recheck evidence freshness on every tick (even without a page/classify update), then repaint only classes and time text in place, never bodies, scrolling or requests.,
    // ]
    function tickCallTimers(now=Date.now()) {
      const current=isOpenCode(state.session)?ocEvidence(state.session):null;
      runningStrip?.update(current?.calls,current?.busy,current?.at,current?.error,now);
      markRunning(role(state.session || {})==='subagent',now);
    }
    // @beacon[
    //   id=opc-pane@markRunningCalls,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Yellow conversation call plus its ticking elapsed time, from evidence only: a live Manager's result-less call in its still-open turn (no end-of-turn receipt after it; the host must record a working activity state — unknown, idle or an offline read never claims one), or a subagent's result-less call while its watched parent's host task registry says it runs. An OpenCode call is yellow only while its page says busy (a fresh fact, not a failed read) and it is pending or streaming after the last end-of-turn receipt; idle, unknown and stale busy never mark one, and a background subagent's own status is not consulted. Each pass visits only the changed rows' calls, the calls already marked running, the round under way's calls (rows after the last result receipt) and, in a subagent view, the calls still pending; every other call keeps what its last paint gave it.,
    // ]
    function markRunning(child,now=Date.now(),changed=[]) {
      const session=state.session || {},host=session.source==='host' && role(session)==='manager' && !ended(session);
      let busy=false;
      if(isOpenCode(session)) {
        const at=state.ocObservedAt,age=Number.isFinite(at)?now-at:Infinity;
        busy=state.ocBusyFact===true && !state.observationError && age<=BUSY_FACT_MS;
      } else if(host) busy=!state.observationError && WORKING_ACTIVITY.has(state.liveState?.activity?.state);
      const childRunning=child && typeof session.agentId==='string' && runningAgents(state.childParent).has(session.agentId);
      state.runningCalls ||= new Set();state.pendingCalls ||= new Set();
      const visit=new Set(state.runningCalls),openCalls=new Set();
      for(const row of changed)for(const call of row?.calls || [])visit.add(call);
      if(child)for(const call of state.pendingCalls)visit.add(call);
      else if(busy) {
        const {order}=snapshot();let i=order.length-1;
        while(i>=0) {
          const row=views.get(order[i--]);if(!row?.facts)continue;
          if(row.facts.result)break;
          for(const call of row.calls){openCalls.add(call);visit.add(call);}
        }
      }
      for(const call of visit) {
        if(call.node.isConnected===false){state.runningCalls.delete(call);state.pendingCalls.delete(call);continue;}
        const pending=RUNNING.includes(call.status),open=openCalls.has(call);
        if(pending)state.pendingCalls.add(call);else state.pendingCalls.delete(call);
        const running=pending && (child?childRunning:busy && open);
        call.running=running;call.node.classList.toggle('running',running);
        const title=call.node.children?.[0];
        if(title)text(title,call.name+' · '+(running && call.status==='pending-or-missing'?'running now':callStatus(call.status)));
        paintCallTime(call,now);
        if(running)state.runningCalls.add(call);else state.runningCalls.delete(call);
      }
    }
    // @beacon[
    //   id=opc-pane@flushHistoryRepaints,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Delegates release of held payloads to the conversation model; the desktop paints the released rows and restores its anchor.,
    // ]
    function flushRepaints() {return model.flushRepaints();}
    // @beacon[
    //   id=opc-pane@reconcileHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Compatibility call for direct row updates. Identity, placement and trimming are delegated to the shared model; the presenter receives a patch.,
    // ]
    function reconcile(events,mode,epoch,checkpoint=null,from=null) {
      return model.reconcile(events,mode,epoch,{checkpoint,cursor:from});
    }
    // @beacon[
    //   id=opc-pane@pageHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Forwards one desktop page request to the shared model. A busy read still returns null; the presenter responds to model patches.,
    // ]
    function page(cursor=null,mode='forward',bookmark=null) {
      return state.blocked?0:model.readPage(cursor,mode,bookmark);
    }
    function pageDisclosures(data, activity=true) {
        const flat=isOpenCode(state.session) || archived(state.session);
        state.leaf=flat?null:data.leafRef;state.target=!flat && state.scope.label==='main'?data.targetRef:null;
        // This read's own damage witness (true only when the host's rows answer said unreadable): an ordinary page
        // or an old host clears it, a failed read never touches it, and a conversation switch drops it (reset).
        state.rowsUnreadable=data.rowsUnreadable===true;
        state.observationError=null;disclosure(data);
        const branches=doc.createDocumentFragment(),choose=element('option','Choose an explicit main leaf','');choose.value='';branches.append(choose);
        for(const b of flat?[]:listField(data.branches,'branches')) {if(!b || !ref(b.leafRef)){warn('branch label');continue;}const opt=element('option',b.uuid);opt.value=b.leafRef;branches.append(opt);}
        $('history-leaf').replaceChildren(branches);$('history-leaf').value=flat || data.status==='ambiguous'?'':data.leafRef;
        $('history-leaf').disabled=flat || state.scope.label!=='main';
        if(!flat && activity)ingestActivity(data);
        state.indexLimit=data.indexLimit && typeof data.indexLimit==='object'?data.indexLimit:null;
    }
    // @beacon[
    //   id=opc-conversation@adoptFacts,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Patch-time fact adoption: before presentRun, adopts the current model record of each rebound row the patch did not paint (held by a selection) and, when its signature changed, repaints that row's head, rail states, note line and tool bars from current facts while its prose and thinking stay painted (the one held-row rule); attaches or samples nothing. It also records the patch (state.rolePatch) for the classify that presentRun runs next.,
    // ]
    function adoptFacts(patch) {
      // Records this page's changes for the classify immediately after fact adoption.
      state.rolePatch=patch;
      const painted=new Set(patch.paint || []);
      for(const key of patch.rebound || []) {
        if(painted.has(key))continue;
        const row=views.get(key),record=model.lookupRow(key);
        if(row && record && desktopPresenter().upsertRow(row,record))desktopPresenter().paintRow(row,record.rendered,record.renderedEpoch);
      }
    }
    function presentRun({mode,epoch,head=[],tail=[],order=[],inserted=[],paint,rebound=[],remove,anchorAction,navIntent,phase}) {
      for(const {rowId} of remove) {views.get(rowId)?.node.remove();views.delete(rowId);}
      if(phase==='close')return;
      const host=$('history-events');
      if(isOpenCode(state.session))for(const key of rebound)for(const call of views.get(key)?.calls || [])
        if(call.openCodeIdentity)bindOpenCodeCall(call,epoch);
      const above=[],touched=[];
      for(const key of paint) {
        const row=views.get(key),record=model.lookupRow(key);
        updateRow(row,record.rendered,record.renderedEpoch);touched.push(row);
      }
      const mount=key=>{const record=model.lookupRow(key),row=makeRow(record.rendered,epoch,record);views.set(key,row);rowIdsByNode.set(row.node,key);return row;};
      if (mode === 'renewal') {
        for (const key of inserted) touched.push(mount(key));      // mounted, not yet attached
        const want = order.map(key => views.get(key)?.node).filter(Boolean);
        const have = [...host.children].filter(node => rowIdsByNode.has(node));
        let i = 0; while (i < want.length && have[i] === want[i]) i++;
        if (i < want.length) {
          let j = 0; while (j < want.length - i && have[have.length - 1 - j] === want[want.length - 1 - j]) j++;
          if (want.length - i <= want.length - j) for (let k = i; k < want.length; k++) host.append(want[k]);
          else for (let k = want.length - 1 - j; k >= 0; k--) host.prepend(want[k]);
        }
      }
      for(const key of [...head].reverse()){const row=mount(key);host.prepend(row.node);above.unshift(row);}
      for(const key of tail){const row=mount(key);host.append(row.node);touched.push(row);}
      classify();if(phase==='rows')renderActivity();
      if(mode==='delta' && !state.follow)state.newCount+=tail.length;
      // Read dots are row layout (U25 P2-C2): paint this patch's own rows from the current shared read index before the
      // one geometry step, so restoreAnchor/stickToLatest and the samples see their final heads. controls() below walks
      // no row itself; through ribbon() and U26's keyed latestBadge(), paintReads repaints only rows whose dot inputs
      // moved, so for these rows it changes nothing unless those inputs changed.
      for(const row of [...above,...touched])if(rowView(row.key)===row)paintRead(row);
      attachRows(above);attachRows(touched);  // write phase done: sentinels last before the one geometry step; trackRows then only reads
      if(state.follow)stickToLatest();else restoreAnchor(anchorAction?.anchor,navIntent);
      trackRows(above,false);
      const arrived=trackRows(touched,mode==='delta' || (mode==='summary' && state.loadingMode==='delta'));
      mark();controls();
      const badge=$('history-latest-badge');if(arrived && badge?.dataset.unseen)opcSeenLatest.pulseBadge(badge);
    }
    function pageStatus(data,readStartedAt) {
        state.failures=0;state.nextPoll=state.indexingContinuation?0:readStartedAt+pollDelay();
        if(state.catchingUp){state.catchingUp=null;edge();ribbon();} // caught up: the note clears by itself
        const limit=data.indexLimit;
        const source=sourceText();
        message('history-status',(data.status==='indexing'?`Loading history … ${state.order.length} events${source?' · '+source:''}`:`${data.status} · ${data.change} · ${state.newCount} new events`)+`${data.hasMore && data.rowsAhead!==false?' · Later pages available':''}\n`+
          (limit ? `${limit.message} Indexed ${limit.indexedRecords} records / ${limit.indexedBytes} source bytes of ${limit.sourceBytes}.\n` : '')+
          `Traces: ${listField(data.traces,'traces').join(', ') || 'none'}\n`+listField(data.diagnostics,'diagnostics').map(d=>`${d?.offset}: ${d?.status}`).join('\n')+
          (state.warnings.size?'\nSome display metadata is unknown; history retained.':''),data.status==='ambiguous'||!!limit);
    }
    function pageFailure(e,mode,readStartedAt) {
        const why=e.outcome==='changedBinding' && e.message==='response identity does not match the open conversation'?
          'history identity/FileEpoch changed; reload/reselect':e.message;
        // Void handles (a pane-server restart, an evicted index, a newer generation) start a resync
        // in place; the rows on screen stay and nothing is marked stale unless that really fails.
        if(e.outcome==='changedBinding') {
          void model.resync(why);
          message('history-status','Reconnecting: the server no longer knows this view’s handles ('+why+'; a pane-server restart, or its index was rebuilt) · the rows on screen stay and are checked again; nothing is lost',false);
          return 0;
        }
        state.observationError=e.message;activity();
        if(refusedRead(e)){state.blocked=true;state.blockedReason=e.message;}
        const indexing=(!!state.indexingContinuation || (state.session.source==='host'&&!state.epoch))&&!state.blocked;
        const delay=Math.min(indexing?3000:15000,3000*++state.failures);
        state.nextPoll=Date.now()+delay;
        const stillLoading=(!state.epoch || !!state.indexingContinuation)&&!state.blocked;
        // A slow or unanswered read never blanks the rows on screen: the edge says "Catching up", quietly, and
        // the read is retried by itself (the detail line below keeps its T5.6 wording).
        if(!state.blocked && slowRead(e)){state.catchingUp=state.catchingUp || {since:readStartedAt};edge();ribbon();}
        message('history-status',stillLoading?`Loading history … ${state.order.length} events · Retry in ${delay/1000} s: ${e.message}`:'History unavailable: '+e.message+' · Last visible page retained. Reload/reselect for identity boundaries.',!stillLoading);
    }
    // @beacon[
    //   id=opc-pane@adoptRenewal,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=Adopts the model's single renewal commit into a new session object: fresh handles and host facts, and the binding's recorded descriptor (title, program, role provenance; a missing or bare-id fact keeps the old value; role value and identity never change); empties the native activity store (the old binding's keys and anchors are void) and refills it from every page of the commit (pageResults) for the rows in its committed span, the source start included, through ingestActivity with each page's agent labels; renewal UI clears, the one status line; no paint of its own.,
    // ]
    function adoptRenewal(patch) {
      const was = state.session;
      state.generation++;
      const d = patch.descriptor && typeof patch.descriptor === 'object' ? patch.descriptor : null;
      // A recorded fact replaces the old one; a missing fact, or a title that only repeats the bare id, keeps the old value.
      const recorded = v => typeof v === 'string' && !!v.trim() && v !== was.uuid && v !== was.id;
      const facts = {};
      if (d) {
        facts.descriptor = {...d, ...(d.roleFacts && typeof d.roleFacts === 'object' && {roleFacts: {...d.roleFacts}})};
        if (recorded(d.title)) facts.title = d.title;
        if (recorded(d.label) && typeof was.sessionLabel === 'string' && was.sessionLabel === was.title) facts.sessionLabel = d.label;
        if (typeof d.program === 'string' && /^[A-Z0-9]{6}$/.test(d.program)) facts.program = d.program;
        if (typeof d.roleFacts?.provenance === 'string' && d.roleFacts.provenance) facts.roleSource = d.roleFacts.provenance;
      }
      state.session = {...was, ...facts, sessionRef: patch.binding.sessionRef,
        ...(patch.hostFacts?.executionId != null && {executionId: patch.hostFacts.executionId}),
        ...(patch.hostFacts?.generation != null && {generation: patch.hostFacts.generation})};
      syncCards();
      state.scope = {...state.scope, scopeRef: patch.binding.scopeRef}; state.leaf = null; state.target = null;
      $('history-title').textContent=sessionName(state.session)+(state.session.uuid && sessionName(state.session)!==state.session.uuid?' · '+state.session.uuid:'');
      if(state.childParent){const fresh=identityOf(state.childParent)===identityOf(was)?state.session:state.inventory.find(r=>role(r)!=='subagent' && identityOf(r)===identityOf(state.childParent));if(fresh){state.childParent=fresh;state.childNextPoll=0;state.childPaged=false;state.childGeneration++;}}
      // The old binding's activity keys and anchors are void: empty the store, then take every page of this one commit
      // for the rows in its committed span (the source start included), through the one ordinary ingest.
      state.subagentActivity.clear();
      if(!isOpenCode(state.session) && !archived(state.session)) {
        const {coverage}=snapshot(),inSpan=e=>!!e && (e.after==null?coverage.atStart===true:!!model.lookupRow(e.after));
        for(const page of patch.pageResults || (patch.result?[patch.result]:[])) {
          const data=page?.envelope;if(!data)continue;
          ingestActivity({subagents:data.subagents,subagentActivity:Array.isArray(data.subagentActivity)?data.subagentActivity.filter(inSpan):data.subagentActivity});
        }
      }
      reveal(state.session); inventory();
      state.resyncWarn=null;state.catchingUp=null;state.blocked=false;state.blockedReason=null;state.observationError=null;state.renewalSince=null;
      state.nextPoll=0;state.failures=0;
      message('history-status','Resynced after a pane-server restart: the '+state.order.length+' rows on screen were checked against the server and continue in place (nothing lost or doubled).');
      edge();ribbon();controls();activity();
    }
    let slowReadTimer;
    model.subscribe(patch=>{
      if(patch.phase==='loading') {
        controls();clearTimeout(slowReadTimer);
        slowReadTimer=setTimeout(()=>{if(state.loading && !state.catchingUp){state.catchingUp={since:patch.startedAt};edge();ribbon();}},SLOW_READ_MS);
      } else if(patch.phase==='idle' || patch.phase==='close') {
        clearTimeout(slowReadTimer);if(patch.phase==='idle')controls();else presentRun(patch);
      } else if(patch.phase==='renewal') {
        state.renewalSince ??= Date.now();
        const e=patch.renewal?.lastError;
        if(e && (slowRead(e) || e.resyncWait))state.catchingUp ??= {since:state.renewalSince};
        else if(e && (e.outcome==='missing' || Date.now()-state.renewalSince>=RESYNC_WARN_MS))state.resyncWarn=e.message;
        edge();ribbon();controls();
      } else if(patch.phase==='rows' || patch.phase==='repaint') {
        if(patch.mode==='renewal')adoptRenewal(patch);
        const data=patch.result?.envelope;
        if(data)pageDisclosures(data,patch.mode!=='renewal');
        adoptFacts(patch);
        presentRun(patch);
        if(data && patch.mode!=='renewal')pageStatus(data,patch.startedAt);
      } else if(patch.phase==='error')pageFailure(patch.error,patch.mode,patch.startedAt);
    });
    // @beacon[
    //   id=opc-pane@desktopLatest,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=Latest and Following await any pending model renewal, then delegate the drain and follow decision to the model. A deliberate Latest retires the previous scroll witness. The host records its own pin only on a current successful landing and keeps the reading place when the drain fails.,
    // ]
    async function latest({automatic=false}={}) {
      if(snapshot().renewal)await model.resync('latest');
      if(!automatic)pendingReadingWrite=null;
      const result=await model.latest(undefined,{automatic,active:()=>!state.blocked && (!automatic || state.follow),onStalled:navigationStalled});
      if(result.outcome!=='landed' || !model.isCurrentNavigation(result.navIntent))return result;
      state.newCount=0;
      rememberReading({landed:true,requested:stickToLatest(),intent:result.navIntent});ribbon();
      $('history-status').textContent=$('history-status').textContent.replace(/\b[0-9]+ new events/,'0 new events');
      return result;
    }
    function navigationStalled() {
      message('history-status','Paging did not advance; last visible rows retained.',true);
    }
    // ---------------------------------------------------------- earlier / later history
    // The session's very first record is on screen (or the session has none yet).
    function atStart() {return !!state.session && snapshot().coverage.atStart;}
    // @beacon[
    //   id=opc-pane@loadOlderHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Scroll and button delegate earlier reads to the model. No fresh-window fallback when an earlier read does not reach the seam.,
    // ]
    function loadOlder() {
      return model.pageEarlier({active:()=>!state.blocked,onStalled:navigationStalled});
    }
    // The same mechanism forward: Load later, scrolling to the bottom and ↓ past the newest row.
    function loadNewer() {return model.pageLater({active:()=>!state.blocked,onStalled:navigationStalled});}
    let ribbonIntent;
    // @beacon[
    //   id=opc-pane@navigateHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The ribbon keeps its ordered click queue and retires the old scroll witness when the queue starts a new intent. A view or a deliberate non-queued jump cancels the departed queue; the model owns all page traversal.,
    // ]
    function navigate(task) {
      if(!state.session || state.navPending>=NAV_QUEUE)return state.navQueue;
      if(!model.isCurrentNavigation(ribbonIntent))ribbonIntent=beginReadingNavigation();
      const intent=ribbonIntent;state.navPending++;
      state.navQueue=state.navQueue.then(async()=>{if(model.isCurrentNavigation(intent))await task(intent);})
        .catch(e=>globalThis.console?.warn?.('History navigation: '+e.message)).finally(()=>{state.navPending--;});
      return state.navQueue;
    }
    // @beacon[
    //   id=opc-pane@ribbonJump,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=Supplies the ribbon's existing visible-message geometry to the shared edge walk. One queued move stops at the next matching message and uses its own scroll under that intent, or stops when its edge cannot advance.,
    // ]
    async function jumpLoading(kind,direction,intent=beginReadingNavigation()) {
      let landed=false;
      const options={navIntent:intent,active:()=>model.isCurrentNavigation(intent) && !state.blocked,
        onStalled:navigationStalled,until:()=>{
          if(jump(kind,direction)){
            pendingReadingWrite.intent=intent; // jump just recorded this landing synchronously
            return landed=true;
          }
          if(direction<0 && state.follow)setFollow(false,{byScroll:true});
          return false;
        }};
      await (direction<0?model.pageEarlier(options):model.pageLater(options));
      return landed;
    }
    // @beacon[
    //   id=opc-pane@toFirst,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=First delegates the bridge to row zero to the model. Only a current landing places the viewport at the first prompt with its own scroll and replaces the resize anchor; it never reopens the loaded conversation.,
    // ]
    async function toFirst(intent=beginReadingNavigation()) {
      const result=await model.first(intent,{active:()=>!state.blocked,onStalled:navigationStalled});
      if(result.outcome!=='landed' || !model.isCurrentNavigation(intent))return result;
      // Land on the conversation's first message (Dan's, or a subagent's prompt), else the very top.
      const first=snapshot().order.map(rowView).find(row=>row?.node.classList.contains('turn-user'));
      const viewport=$('history-viewport');
      const requested=first?viewport.scrollTop+first.node.getBoundingClientRect().top-viewport.getBoundingClientRect().top-LAND:0;
      viewport.scrollTop=requested;
      state.lastJump=first?{kind:'turn-user',direction:-1,key:first.key,y:LAND}:null;
      rememberReading({landed:true,requested,intent});ribbon();
      return result;
    }
    // Scrolling near either end loads the next batch that way (one at a time).
    async function edgeLoad(direction) {
      if(state.edgeBusy || state.navPending)return;state.edgeBusy=true;
      try{if(direction<0)await loadOlder();else await loadNewer();}finally{state.edgeBusy=false;}
    }
    async function mailbox() {
      const data=await json('/api/tool-selection');
      if(!ref(data.epoch) || !Number.isSafeInteger(data.revision))throw new Error('invalid mailbox cursor');
      if(state.mailbox?.epoch===data.epoch && data.revision<state.mailbox.revision)return data;
      state.mailbox={epoch:data.epoch,revision:data.revision};
      if(state.accepted && (state.accepted.epoch!==data.epoch || state.accepted.revision!==data.revision || data.selection?.callRef!==state.accepted.callRef)) {state.accepted=null;mark();message('inspect-status','Held call closed or replaced; click deliberately to select again.');}
      return data;
    }
    // @beacon[
    //   id=opc-pane@leaveHeld,
    //   slice_labels=opc-pane,opc-codenomad-tools,
    //   kind=ast,
    //   comment=Desktop tool-pane auto-clear: a held call belongs to the conversation it was inspected in, so once a different conversation shows (identityOf: re-opening or reconnecting the same one never clears) its mailbox selection is compare-and-cleared, which empties the pane in every tab; a newer click or a restart is never touched. This tab's own clicks are known exactly (state.held, kept across a reload); a call the pane holds from elsewhere (the CodeNomad extension, another tab) is judged by its own session: OpenCode by its ses_ id, Claude only against an OpenCode or History conversation.,
    // ]
    function leaveHeld() {
      if(sidebarOnly || !state.session)return;
      const here=identityOf(state.session),own=state.held,gone=[];
      if(own && own.conversation!==here){gone.push(own);holdIn(null);}
      let pane=null;try{pane=doc.defaultView?.parent?.opcToolInspector?.held?.() || null;}catch(_){pane=null;}
      const foreign=pane && !(own && own.epoch===pane.epoch && own.revision===pane.revision);
      if(foreign && (pane.backend==='opencode'?'opencode:'+pane.sessionId!==here:isOpenCode(state.session) || state.session.backend==='history'))gone.push(pane);
      for(const {epoch,revision} of gone)
        void json('/api/tool-selection/clear',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({epoch,revision})}).catch(()=>{/* a newer click or a restart replaced it */});
    }
    // One deliberate click: its backend and exact call identity are frozen here, before any await.
    function inspect(call) {
      const action={...call,backend:call.backend==='opencode'?'opencode':'claude',generation:state.generation,sequence:++state.clickSequence,observedAt:Date.now(),conversation:identityOf(state.session)};
      callTurn(call.callRef);  // remembered now, while its row is on screen: the inspector's handles root View at this turn
      state.queued=action;state.pending=action;state.accepted=null;state.failed=null;mark();
      message('inspect-status','Inspect pending · not yet accepted');void relay();
    }
    // An OpenCode ACK must name exactly the frozen click: backend, session, message, part, call, epoch, selector, sequence.
    function ocAck(data,action) {
      const s=data?.selection;
      return data?.schemaVersion===1 && data.backend==='opencode' && data.ok===true && ref(data.epoch) && Number.isSafeInteger(data.revision) && !!s &&
        s.backend==='opencode' && s.source==='opencode' && s.sessionId===action.sessionId && s.messageId===action.messageId && s.partId===action.partId &&
        s.partIndex===action.partIndex && s.callRef===action.callRef && s.fileEpoch===action.fileEpoch && s.selectorId===clientId && s.sequence===action.sequence;
    }
    // @beacon[
    //   id=opc-pane@relayInspect,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Posts the latest deliberate Inspect click by its frozen backend (Claude callRef/epoch to /api/claude/inspect; an OpenCode part to /api/opencode/inspect), checks the ACK names exactly that click and remembers it as held with the conversation it was clicked in (leaveHeld clears it once another conversation shows, also when the switch beat the ACK), then requires the shared mailbox's epoch, revision and selection to still agree before the accepted highlight; a later click or a browse drops a late ACK; nothing retries by itself.,
    // ]
    async function relay() {
      if(state.posting)return;state.posting=true;
      try {while(state.queued){const action=state.queued;state.queued=null;
        try {
          const oc=action.backend==='opencode';
          const data=oc?await json('/api/opencode/inspect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({schemaVersion:1,backend:'opencode',id:action.sessionId,messageId:action.messageId,partIndex:action.partIndex,callRef:action.callRef,fileEpoch:action.fileEpoch,selectorId:clientId,sequence:action.sequence,observedAt:action.observedAt})}):
            await json('/api/claude/inspect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({schemaVersion:1,backend:'claude',callRef:action.callRef,fileEpoch:action.fileEpoch,selectorId:clientId,sequence:action.sequence,observedAt:action.observedAt})});
          if(oc?!ocAck(data,action):data.selection?.backend!=='claude' || data.selection.callRef!==action.callRef || data.selection.fileEpoch!==action.fileEpoch || data.selection.selectorId!==clientId || data.selection.sequence!==action.sequence)throw new Error('Inspect ACK identity changed');
          holdIn({epoch:data.epoch,revision:data.revision,conversation:action.conversation});
          if(action.generation!==state.generation || action.sequence!==state.clickSequence){leaveHeld();continue;}
          const current=await mailbox();
          if(action.generation!==state.generation || action.sequence!==state.clickSequence)continue;
          if(current.epoch!==data.epoch || current.revision!==data.revision || current.selection?.callRef!==action.callRef ||
            (oc && (current.selection?.backend!=='opencode' || current.selection?.sessionId!==action.sessionId || current.selection?.partId!==action.partId)))throw new Error('Inspect closed or replaced before ACK');
          state.accepted={...action,epoch:data.epoch,revision:data.revision};state.pending=null;
          message('inspect-status','Exact call accepted in the existing inspector; target unchanged');
        } catch(e) {if(action.generation===state.generation&&action.sequence===state.clickSequence){state.pending=null;state.accepted=null;state.failed=action.key;message('inspect-status','Inspect not accepted: '+e.message+' · Click deliberately to retry.',true);}}
        mark();
      }} finally {state.posting=false;}
    }
    function finishTarget(text,error) {clearTimeout(state.targetAction?.timer);state.targetAction=null;message('target-status',text,error);}
    // The click's synchronous choice through the editor's bridge (E1): the frame's own selectionRevision and the
    // backend-qualified Manager. An absent bridge changes nothing, and the choice then reaches the editor by presence.
    function targetIntent(selectionRevision, target) {
      try { return parentEditor?.opcTargetIntent?.({clientId, selectionRevision, target}) === true; } catch (_) { return false; }
    }
    // The first direct parent presence carries the target at once (E3): no discovery wait precedes it, and the
    // action's own 13 s timer bounds the wait for its ACK. A delayed action for another conversation posts nothing.
    function postTarget(a) {
      if(!a.live())return;
      a.sent=true;
      a.timer=setTimeout(()=>finishTarget('Target ACK timed out; application unknown, not claimed. Check this editor before another deliberate action.',true),13000);
      const payload=a.backend==='opencode'?
        {schemaVersion:1,type:'target',clientId,editorId:a.editorId,actionId:a.id,actionRevision:a.sequence,targetRevision:a.targetRevision,backend:'opencode',sessionId:a.target.sessionId,...(a.automatic?{automatic:true}:{})}:
        {schemaVersion:1,type:'target',clientId,editorId:a.editorId,actionId:a.id,actionRevision:a.sequence,targetRevision:a.targetRevision,targetRef:a.target,...(a.automatic?{automatic:true}:{})};
      parentEditor.postMessage(payload,origin);
    }
    function targetMessage(event) {
      const m=event.data,a=state.targetAction;if(!a || !m || m.schemaVersion!==1)return;
      const direct=event.source===parentEditor && parentEditor && event.origin===origin;
      const startup=direct && m.type==='presence' && m.clientId===null && m.requestId===null;
      if(m.clientId!==clientId && !startup)return;
      if(event.source && !direct)return;
      if(m.type==='presence' && (m.requestId===a.id || startup) && typeof m.editorId==='string' && m.editorId.length<=128 && Number.isSafeInteger(m.targetRevision)) {
        a.editors.add(m.editorId);
        if(direct && !a.sent){a.editorId=m.editorId;a.targetRevision=m.targetRevision;postTarget(a);}
      } else if(direct && a.sent && m.type==='ack' && m.editorId===a.editorId && m.actionId===a.id && m.actionRevision===a.sequence && typeof m.applied==='boolean') {
        if(m.pending===true && a.automatic && !m.applied){clearTimeout(a.timer);message('target-status',m.reason || 'Connecting · checking the selected Manager again');return;}
        finishTarget((m.applied?(String(m.reason).startsWith('Ready:')?'':'Ready: '):'Target not applied: ')+(m.reason||'explicit parent editor ACK')+
          (a.editors.size>1?' · another pane tab is open; '+(m.applied?'target applied here only':'no other tab was targeted'):''),!m.applied);
      }
    }
    // @beacon[
    //   id=opc-pane@useClaudeTarget,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Integrated viewer addresses only its actual same-origin parent editor; BroadcastChannel discovers duplicate tabs but never carries target authority, and standalone history remains read-only. The target goes on the first direct presence (or on the editor's start-up presence, whose clientId and requestId are null) with no discovery wait, and the action's own 13 s ACK timer bounds it. A validated OpenCode Manager posts its backend-qualified full-id target form with no targetRef or Claude fields; an ordinary OpenCode conversation posts nothing, and a delayed earlier action for the other backend (or another session) is suppressed before it can replace the editor's target.,
    // ]
    function useTarget(target=selectionTarget(),automatic=false) {
      if(!automatic)state.viewOnly=null; // Use as Send / Refine target: the deliberate end of a ★ view-only open
      const oc=isOpenCode(state.session),manager=oc?openCodeManagerTarget(state.session):null;
      if(oc && !manager){message('target-status','Not a Send/Refine target: an OpenCode conversation is view-only here; the editor keeps its current target (OpenCode Send mode is unchanged).');return;}
      const destination=oc?manager:target;
      if(!destination || (state.blocked && !automatic))return;
      if(!parentEditor){message('target-status','Target not applied: standalone sessions is read-only. Use the sessions panel inside the pane you want to target.',true);return;}
      clearTimeout(state.targetAction?.timer);
      const action={id:id(),sequence:++state.targetSequence,backend:oc?'opencode':'claude',target:destination,identity:identityOf(state.session),automatic,editorId:null,editors:new Set(),sent:false};
      state.targetAction=action;
      // A late timer may only address the conversation and witness it was created for; a browse or a
      // backend switch in between never turns an old Claude action into a target under an OpenCode Manager.
      const live=()=>state.targetAction===action && (action.backend==='opencode'?
        isOpenCode(state.session) && openCodeManagerTarget(state.session)?.sessionId===action.target.sessionId &&
          openCodeManagerTarget(state.session)?.witness===action.target.witness :
        !isOpenCode(state.session) && identityOf(state.session)===action.identity);
      action.live=live;
      message('target-status',automatic?'Connecting to '+(state.session?.title || state.session?.id || state.session?.uuid)+' · checking Send target':'Waiting for this parent editor; target not yet applied');
      const hello={schemaVersion:1,type:'hello',clientId,requestId:action.id};
      parentEditor.postMessage(hello,origin);
      try{state.channel?.postMessage(hello);}catch(_){/* optional duplicate discovery only */}
    }
    function renderChildren() {
      const list=$('subagents-list');if(!list)return;
      // The model/thinking label is part of the signature: a child is first listed before its
      // transcript records a turn, so without it a running child kept its label-less first render.
      const parent=state.childParent,signature=JSON.stringify(state.children.map(row=>{const f=factsParts(row.turnFacts);
        return [row.sessionRef,row.title,activityOf('a:'+identityOf(parent)+':'+row.agentId).own==='busy',f?f.models:null,f?f.levels:null,row.turnFacts?.firstAt ?? null,row.turnFacts?.lastAt ?? null,Object.hasOwn(state.stars,starKey(row)),sessionNote(starKey(row))];}));
      if(signature===state.childSignature) {
        const rows=[...list.children].filter(node=>!node.classList.contains('session-note-block'));
        for(let i=0;i<state.children.length;i++) {
          const node=rows[i],selected=String(isSelected(state.children[i]));node?.setAttribute('aria-pressed',selected);
          for(const chip of node?.children || [])if(chip.className==='session-conversation')chip.setAttribute('aria-pressed',selected);
        }
        if($('subagents-more'))$('subagents-more').disabled=!state.childNext || state.childBusy;
        return;
      }
      state.childSignature=signature;
      const fragment=doc.createDocumentFragment();
      for(const row of state.children)fragment.append(childButton(row,parent));
      list.replaceChildren(fragment);if($('subagents-more'))$('subagents-more').disabled=!state.childNext || state.childBusy;
    }
    // @beacon[
    //   id=opc-pane@pollClaudeSubagents,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Parent-scoped native child pages keep the three-second watch and explicit More/Refresh paging; only actual children draw an expander and successful discovery leaves no empty/view-only footer. Failed discovery keeps its real warning and retry on metadata. OpenCode children stay on their existing inventory tree; no selection/target changes.,
    // ]
    async function children(cursor=null) {
      if(!state.childParent || state.childBusy || isOpenCode(state.childParent) || isOpenCode(state.session))return;
      const parent=state.childParent,generation=state.childGeneration;state.childBusy=true;
      try {
        const data=await json('/api/claude/subagents?'+new URLSearchParams({sessionRef:parent.sessionRef,...(cursor?{cursor}:{})}));
        if(generation!==state.childGeneration)return;envelope(data);
        if(!Array.isArray(data.sessions) || data.sessions.length>8 || data.sessions.some(row=>!ref(row.sessionRef)||!row.parentUuid||row.role!=='subagent'||!Array.isArray(row.scopes)) || (data.hasMore&&!ref(data.nextCursor)))throw new Error('invalid subagent inventory schema');
        state.children=data.sessions;state.childNext=data.hasMore?data.nextCursor:null;state.childPaged=!!cursor;state.childLoaded=true;state.childError=null;
        message('subagents-status','');inventory();
        $('subagents-status').title=`${parent.title || parent.uuid} · transcript growth is not task acceptance`;
        state.childNextPoll=Date.now()+3000;
      } catch(e){if(generation===state.childGeneration){state.childNextPoll=Date.now()+15000;state.childError=e.message;message('subagents-status','Subagent discovery unavailable: '+e.message+' · last page retained',true);inventory();}}
      finally {state.childBusy=false;if(childControls.more)childControls.more.disabled=!state.childNext;if(childControls.refresh)childControls.refresh.disabled=false;}
    }
    // Held /api/cards watch (P3 §5 W2.3): one parked request per desktop page shared by the open conversation
    // and the composer's selected Manager; zero host state polls and events only on turn-in-progress or card move.
    const CARDS_HOLD_SECONDS=25, CARDS_TIMEOUT_MS=35000;
    function cardIdOf(session) {
      if(!session || archived(session))return null;
      if(isOpenCode(session))return typeof session.id==='string' && /^ses_[A-Za-z0-9]{8,64}$/.test(session.id)?session.id:null;
      return session.source==='host' && typeof session.executionId==='string' && session.executionId?session.executionId:null;
    }
    function wantedCardIds() {
      const ids=[];
      const add=v=>{if(typeof v==='string' && v && !ids.includes(v))ids.push(v);};
      add(cardIdOf(state.session));
      add(state.composerCardId);
      return ids;
    }
    function isCardGatedSession() {
      const cid=cardIdOf(state.session);
      if(!cid || !state.cardsActive)return false;
      if(state.session?.source==='host')return true;
      return state.sessionCard?.id===cid;
    }
    function cardTurnInProgress() {
      const cid=cardIdOf(state.session);
      if(!cid || state.sessionCard?.id!==cid)return false;
      const st=state.sessionCard.state, card=state.sessionCard.card;
      return st?.turnInProgress===true || card?.turn?.state==='in_progress';
    }
    function applyCardsPayload(data, initialForIds) {
      if(!data || typeof data!=='object')return;
      if(typeof data.version==='string' && data.version)state.cardsVersion=data.version;
      if(data.reaping && typeof data.reaping==='object')paintReaping(data.reaping);
      const cards=data.cards && typeof data.cards==='object'?data.cards:{};
      const states=data.states && typeof data.states==='object'?data.states:{};
      const sessionId=cardIdOf(state.session);
      for(const [sid,card] of Object.entries(cards)) {
        const cardState=states[sid] || null;
        const entry={id:sid,card,state:cardState};
        state.cardsById.set(sid,entry);
        if(sid===sessionId) {
          state.sessionCard=entry;
          if(cardState && state.session?.source==='host') {
            if(cardState.liveState)state.liveState=cardState.liveState;
            state.session={...state.session,
              ...(cardState.lifecycle?{lifecycle:cardState.lifecycle}:{}),
              ...(cardState.state?{state:cardState.state}:{}),
              ...(cardState.capabilities?{capabilities:cardState.capabilities}:{}),
              phase:cardState.phase ?? state.session.phase,
              closedResumable:cardState.closedResumable===true,
              gone:cardState.gone===true};
            ribbon();controls();activity();
          }
          if(!initialForIds.has(sid) || data.reset===true) {
            state.cardEventsDue=true;
            state.nextPoll=0;
          }
        }
        if(sid===state.composerCardId && typeof state.composerCardListener==='function') {
          try { state.composerCardListener(card,cardState,data); } catch(_) { /* composer listener error never stops card watch */ }
        }
      }
    }
    async function cardsLoop(loopGen, ids) {
      let backoff=1000;
      while(state.cardsActive && state.cardsLoopGen===loopGen) {
        if(doc.hidden || doc.defaultView?.frameElement?.closest?.('[hidden]')) {
          await new Promise(resolve=>{state.cardsTimer=setTimeout(resolve,1000);});
          continue;
        }
        const unseen=ids.filter(v=>!state.cardsById.has(v));
        const useSince=typeof state.cardsVersion==='string' && state.cardsVersion && unseen.length===0;
        const initialForIds=new Set(useSince?[]:unseen);
        const params=new URLSearchParams({ids:ids.join(',')});
        if(useSince){params.set('since',state.cardsVersion);params.set('hold',String(CARDS_HOLD_SECONDS));}
        const ctrl=new AbortController();
        state.cardsAbort=ctrl;
        const timer=setTimeout(()=>ctrl.abort(),CARDS_TIMEOUT_MS);
        try {
          const response=await fetch('/api/cards?'+params,{signal:ctrl.signal,cache:'no-store',headers:{'X-Pane-Tab':PANE_TAB_ID}});
          const raw=await response.text();
          if(state.cardsLoopGen!==loopGen || !state.cardsActive)return;
          if(response.ok) {
            backoff=1000;
            applyCardsPayload(JSON.parse(raw),initialForIds);
            continue;
          }
          // 503 shutting-down / discovering or transient error: retry keeping the same since token.
          await new Promise(resolve=>{state.cardsTimer=setTimeout(resolve,backoff);});
          backoff=Math.min(backoff*2,5000);
        } catch(e) {
          if(state.cardsLoopGen!==loopGen || !state.cardsActive)return;
          if(e?.name==='AbortError' && ctrl.signal.aborted && state.cardsAbort!==ctrl)return;
          await new Promise(resolve=>{state.cardsTimer=setTimeout(resolve,backoff);});
          backoff=Math.min(backoff*2,5000);
        } finally {
          clearTimeout(timer);
          if(state.cardsAbort===ctrl)state.cardsAbort=null;
        }
      }
    }
    function syncCards(force=false) {
      if(sidebarOnly)return;
      const ids=wantedCardIds(), key=ids.join(',');
      if(!state.cardsActive) { state.cardsIdsKey=key; return; }
      if(!force && key===state.cardsIdsKey && (state.cardsAbort || state.cardsTimer || !ids.length))return;
      state.cardsIdsKey=key;
      state.cardsLoopGen++;
      clearTimeout(state.cardsTimer);state.cardsTimer=null;
      const prev=state.cardsAbort;state.cardsAbort=null;prev?.abort();
      if(ids.length)void cardsLoop(state.cardsLoopGen,ids);
    }
    function startCards() {
      if(sidebarOnly)return;
      if(state.cardsActive){syncCards();return;}
      state.cardsActive=true;
      syncCards(true);
    }
    function stopCards() {
      state.cardsActive=false;
      state.cardsLoopGen++;
      clearTimeout(state.cardsTimer);state.cardsTimer=null;
      const prev=state.cardsAbort;state.cardsAbort=null;prev?.abort();
    }
    function watchComposer(executionId, listener) {
      const nextId=typeof executionId==='string' && executionId?executionId:null;
      state.composerCardId=nextId;
      state.composerCardListener=typeof listener==='function'?listener:null;
      if(nextId && state.cardsById.has(nextId) && state.composerCardListener) {
        const held=state.cardsById.get(nextId);
        try { state.composerCardListener(held.card,held.state,{version:state.cardsVersion,reset:false}); } catch(_) {}
      }
      syncCards();
    }
    // Conversation polling cadence. OpenCode first: about 1 s while its page says busy, 3 s idle or unknown
    // (never the native-subagent 600 ms); a host or native subagent conversation 600 ms, else 3 s.
    function pollDelay() {
      if(isOpenCode(state.session))return state.ocBusyFact===true?1000:3000;
      return state.session?.source==='host'||role(state.session || {})==='subagent'?600:3000;
    }
    // @beacon[
    //   id=opc-pane@pollClaudeHistory,
    //   slice_labels=opc-pane,opc-host-callers,opc-programs,
    //   kind=ast,
    //   comment=Schedule visible conversation and list observations independently: held /api/cards drives host conversation and composer state so events pages read on the 600 ms clock only while card.turn is in progress, otherwise once when the card's version moves and then stop. List deltas stay every 3 s and Manager family plus local cards every 10 s; hidden documents or frames pause this clock and History reads no live sidebar data.,
    // ]
    async function poll() {
      if(!sidebarOnly)flushRepaints();
      if(doc.hidden || doc.defaultView?.frameElement?.closest?.('[hidden]'))return;
      // Card files are local and must not wait behind a minutes-long inventory or conversation page.
      if(Date.now()>=state.sidebarNextPoll){
        state.sidebarStarted=true;state.sidebarNextPoll=Date.now()+10000;
        void loadProgramCards();void loadManagerFamily();void loadTrimmed();
      }
      if(Date.now()>=state.cards.progressNextPoll)void loadProgramProgress();
      if(state.pollBusy)return;state.pollBusy=true;
      try {
        // The live sidebar readers below run only while the list's source is live: none while 📦 History is (useSource).
        const live=!state.archive;
        // One list/delta read beside the conversation poll, never in front of it.
        if(live && !state.inventoryBusy && !state.renaming && Date.now()>=state.inventoryNextPoll)void list();
        // OpenCode's program rows on their own cadence: the Claude rows never wait for them.
         if(live && !state.ocBusy && Date.now()>=state.ocNextPoll)void ocList();
         // The selected conversation and Send authority retain their own reads while Programs is hidden.
         // Showing Programs resumes activity on the next existing tick; explicit Refresh keeps its force path.
         // The editor's Running strip reading this list (runningItems, within 5 s) wants it too, Programs shown or not.
         if(live && (state.programsVisible!==false || Date.now()-(state.stripReadAt || 0)<5000) && !state.ocActivityBusy && Date.now()>=state.ocActivityNextPoll)void pollOpenCodeActivity();
         // The selected Manager's model/context/busy readback: its own GET lane, never a Claude read.
         if(live && state.session?.manager && !state.ocManagerBusy && Date.now()>=state.ocManagerNextPoll)void pollOpenCodeManager();
        // Open glances on their own modest cadence, only while open: never part of the reads above.
        if(live && state.glances.size && !state.glancePolling && Date.now()>=state.glanceNextPoll)void pollGlances();
        detailFlush();
        sidebarFreshness();
        if(sidebarOnly)return;
        if(state.v2ConversationOn)return;
        if(state.focus && Date.now()>=state.focusNextPoll)void focusPoll();
        if(!state.childPaged && state.childParent?.capabilities?.subagents===true && Date.now()>=state.childNextPoll)await children();
        if(state.accepted)try{await mailbox();}catch(e){state.accepted=null;mark();message('inspect-status','Mailbox unavailable; accepted highlight withheld: '+e.message,true);}
        // Void handles: the model renews them in place at this existing poll, without a second retry clock.
        if(snapshot().renewal)await resync();
        else if(!state.loading && !state.blocked && Date.now()>=state.nextPoll) {
          // Only the server's tail-only scan witness may auto-continue. Ordinary
          // unloaded conversation pages remain an explicit More/Jump action.
          const generation=state.generation;
          const gated=isCardGatedSession();
          let allowEvents=true;
          if(gated) {
            const due=state.cardEventsDue===true;
            if(!cardTurnInProgress() && !due)allowEvents=false;
            else if(due)state.cardEventsDue=false;
          }
          // Following: ordinary later pages are traversed to the newest turn (Jump to latest).
          // Paused, they remain an explicit Load later / Jump action.
          if(allowEvents) {
            if(state.follow && state.next && !state.indexingContinuation)await latest({automatic:true});
            else if(!state.indexingContinuation && state.delta && !state.next)await page(state.delta,'delta');
            else if(role(state.session || {})==='subagent' && !archived(state.session) && !state.delta && !state.next && !state.loading)await page(null,'initial');
          }
          if(state.indexingContinuation)await model.pageLater({drain:true,indexing:true,
            active:()=>generation===state.generation && !state.loading && !state.blocked && Date.now()>=state.nextPoll &&
              !doc.hidden && !doc.defaultView?.frameElement?.closest?.('[hidden]'),
            onStalled:()=>{warn('indexing cursor did not advance');state.nextPoll=Date.now()+3000;}});
        }
      } finally {state.pollBusy=false;if(!sidebarOnly)enforceFollow();if(state.v2ResumePending && !state.v2ConversationOn){state.v2ResumePending=false;setTimeout(()=>void poll(),0);}}
    }
    // @beacon[
    //   id=opc-pane@sideDivider,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The page's column widths for sideDivider (pointer capture Left/Right Home/End): Programs from the left and Rounds Starred View from the right, each a percent of main in its own CSS variable, clamped and remembered in this browser.,
    // ]
    function setSideWidth(value,save=false,column=COLUMNS.side) {
      const c=column,main=$(c.divider)?.parentNode,width=Math.max(c.min,Math.min(c.max,Number.isFinite(value)?value:c.initial));
      state[c.state]=width;main?.style?.setProperty?.(c.property,width+'%');
      $(c.divider)?.setAttribute?.('aria-valuenow',String(Math.round(width)));
      if(save)try{doc.defaultView?.localStorage?.setItem(c.key,String(Math.round(width*10)/10));}catch(_){/* display preference only */}
      return width;
    }
    function sideDivider(column=COLUMNS.side) {
      const c=column,divider=$(c.divider),sign=c.fromRight?-1:1;if(!divider?.addEventListener)return;
      let stored=null;try{stored=Number(doc.defaultView?.localStorage?.getItem(c.key));}catch(_){stored=null;}
      setSideWidth(stored || c.initial,false,c);
      divider.setAttribute('aria-valuemin',String(c.min));divider.setAttribute('aria-valuemax',String(c.max));
      let drag=null;
      const finish=()=>{if(!drag)return;drag=null;divider.classList.remove('dragging');doc.body?.classList?.remove('side-dragging');setSideWidth(state[c.state],true,c);};
      divider.addEventListener('pointerdown',event=>{
        if(event.button!==0)return;event.preventDefault();divider.focus?.();
        try{divider.setPointerCapture?.(event.pointerId);}catch(_){/* drag still works inside the divider */}
        drag={id:event.pointerId,x:event.clientX,width:state[c.state]};divider.classList.add('dragging');doc.body?.classList?.add('side-dragging');
      });
      divider.addEventListener('pointermove',event=>{
        if(!drag || drag.id!==event.pointerId)return;
        const total=divider.parentNode?.getBoundingClientRect?.().width;if(total)setSideWidth(drag.width+sign*(event.clientX-drag.x)/total*100,false,c);
      });
      divider.addEventListener('pointerup',finish);divider.addEventListener('pointercancel',finish);divider.addEventListener('lostpointercapture',finish);
      divider.addEventListener('keydown',event=>{
        if(event.key==='ArrowLeft' || event.key==='ArrowRight'){event.preventDefault();setSideWidth(state[c.state]+sign*(event.key==='ArrowLeft'?-2:2),true,c);}
        else if(event.key==='Home' || event.key==='End'){event.preventDefault();setSideWidth(event.key==='Home'?c.min:c.max,true,c);}
      });
    }
    // @beacon[
    //   id=opc-pane@compactHeader,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=One compact Programs header mode: desktop remembers it; the phone's maximize synchronizes it through opcSidebar. Hides extras including live scope without remounting forms/sections; phone keeps its tiny status line and a Show-row restore button.,
    // ]
    function compactHeader(compact,save=false) {
      const button=$('sessions-compact-header');if(!button)return;
      doc.body?.classList?.toggle('sessions-compact-header',compact);
      button.setAttribute('aria-pressed',String(compact));button.textContent=compact?'⤡':'⤢';
      button.title=compact?'Restore the full Programs header; list sections, filters and folds stay unchanged':
        'Expand the list area: hide header extras and keep the Show row; list sections, filters and folds stay unchanged';
      if(save)try{doc.defaultView?.localStorage?.setItem(COMPACT_HEADER,String(compact));}catch(_){/* display preference only */}
    }
    // @beacon[
    //   id=opc-pane@wireHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Connects the existing desktop Programs and Conversation controls to the viewer, including the independent Desk/star/note Rounds display toggles on the existing filter seam. Reload reopens through the selection owner. Deliberate scroll input retires the pending owned write before native delivery; shared Rounds pills, badge updates and edge policy keep their existing handlers.,
    // ]
    function wire() {
      programsShown();
      doc.addEventListener?.('visibilitychange',()=>{programsShown();if(!doc.hidden && state.cardsActive)syncCards();});
      view?.addEventListener?.('pagehide',()=>{state.programsPageHidden=true;programsShown();stopCards();});
      view?.addEventListener?.('pageshow',()=>{state.programsPageHidden=false;programsShown();if(!sidebarOnly)startCards();});
      // The phone holds placements only for a real mouse: a touch pointer "leaves" on every lift,
      // and rebuilding the list there replaced the row iOS was about to click (taps did nothing).
      teleKey();
      const hover=on=>event=>{if(!sidebarOnly || event?.pointerType==='mouse')setSidebarHover(on);};
      $('sessions-scroll')?.addEventListener?.('pointerenter',hover(true));
      $('sessions-scroll')?.addEventListener?.('pointerleave',hover(false));
      // The list's own scroll anchoring (listAnchor): remembered on every scroll, background redraws held back
      // under a finger or a moving scroll (settleList), and in-place growth or shrinking (a row's times
      // arriving, a resize) put back by the ResizeObserver before paint.
      const scroller=$('sessions-scroll');
      if(scroller?.addEventListener) {
        scroller.addEventListener('scroll',()=>{
          if(state.listOwnTop===null || Math.abs(scroller.scrollTop-state.listOwnTop)>=1)state.listScrolledAt=Date.now();
          state.listOwnTop=null;rememberList();detailFlush();
        },{passive:true});
        const touched=()=>{state.listTouch=true;state.listTouchAt=Date.now();};
        scroller.addEventListener('touchstart',touched,{passive:true});scroller.addEventListener('touchmove',touched,{passive:true});
        // A mouse press is held exactly like a finger: a redraw between button-down and button-up replaces the row
        // under the pointer, and the browser then delivers no click to it. The release is heard on the whole document
        // (capture) so a release outside the list still lifts the hold, and it only schedules the held redraw
        // (settleList), never runs it: the click must land first. A lost release falls to the LIST_HOLD_MS cap.
        const pressed=event=>{if(event?.button!==0)return;state.listPress=true;state.listPressAt=Date.now();};
        // inventory replaces the sticky Manager family too, although it sits above the scrolling list.
        for(const list of [scroller,$('sessions-pinned')])if(list?.addEventListener){
          list.addEventListener('mousedown',pressed,{passive:true});
          list.addEventListener('pointerdown',event=>{if(event?.pointerType==='mouse')pressed(event);},{passive:true});}
        // The touch's end is heard on the whole document (capture), not only on the list: it may end outside the list,
        // or on a node a redraw replaced (its events never reach the list again). A hidden or left page lifts it too.
        const lift=event=>{
          if(!state.listTouch)return;
          state.listTouch=(event?.touches?.length || 0)>0;
          if(!state.listTouch){state.listScrolledAt=Date.now();if(state.inventoryDirty)settleList();}
        };
        for(const type of ['touchend','touchcancel'])doc.addEventListener?.(type,lift,{capture:true,passive:true});
        const released=()=>{
          if(!state.listPress)return;
          state.listPress=false;state.listScrolledAt=Date.now();if(state.inventoryDirty)settleList();
        };
        for(const type of ['mouseup','pointerup','pointercancel'])doc.addEventListener?.(type,released,{capture:true,passive:true});
        doc.addEventListener?.('visibilitychange',()=>{if(doc.hidden){lift();released();}});
        for(const type of ['pagehide','blur'])view?.addEventListener?.(type,()=>{lift();released();});
        if(typeof view?.ResizeObserver==='function'){const observer=new view.ResizeObserver(()=>{restoreList(state.listAnchor);rememberList();});
          for(const child of scroller.children || [])observer.observe(child);
          // A new list width (a resize, the sidebar dragged, a hidden page shown) fits the rows' telemetry again (teleFit);
          // the rows it changes are deeper than the scroller, so the observer above puts the reading position back.
          new view.ResizeObserver(()=>{if(scroller.clientWidth!==state.teleWidth){state.teleWidth=scroller.clientWidth;teleFit();}}).observe(scroller);}
      }
      // A deliberate action (a tap, a choice, a key) is never held back, and a tapped row is anchored first:
      // it stays under the finger through the redraw it causes. A redraw still held when it is done lands at once,
      // from the latest inventory.
      for(const type of ['click','change','keydown'])doc.addEventListener?.(type,event=>{
        state.listHint={row:tappedAnchor(event.target)};
        setTimeout(()=>{state.listHint=null;if(state.inventoryDirty && !state.renaming && !state.actionMenu)inventory(true);},0);},true);
      doc.addEventListener?.('pointerdown',event=>{const menu=state.actionMenu;if(menu && !menu.panel.contains?.(event.target) && !menu.home.contains?.(event.target))closeActionMenu();},true);
      doc.addEventListener?.('keydown',event=>{if(!state.actionMenu)return;if(event.key==='Escape'){event.preventDefault?.();event.stopPropagation?.();closeActionMenu(true);}else if(event.key==='Tab')closeActionMenu();},true);
      view?.addEventListener?.('resize',()=>{closeActionMenu();const family=$('history-manager-family');if(family?.matches?.(':popover-open'))family.hidePopover();});
      if(childControls.refresh)childControls.refresh.onclick=event=>{event?.stopPropagation?.();state.childPaged=false;void children();};
      if(childControls.more)childControls.more.onclick=event=>{event?.stopPropagation?.();void children(state.childNext);};
      // ⟳ reads the list's own source again: 📦 History from its first page, the live list as before.
      $('sessions-refresh').onclick=()=>{if(state.archive){useSource(true);void historyPage();return;}void list();void ocList();void pollOpenCodeActivity(true);};
      if($('sessions-actions')){
        const cards=cardButton('📇','program-cards-open',()=>openProgramCards());cards.dataset.menuLabel='Favorite program cards';
        // ★ Starred messages and tool calls: the pane at All (the phone's Programs page, /m's ★ view); shown once the server has them.
        const stars=cardButton('★','item-stars-open',()=>openStars('all'));stars.dataset.menuLabel='★ Starred messages and tool calls';stars.hidden=true;
        $('sessions-refresh').dataset.menuLabel='Refresh the session list';
        // ☑ Select programs: selection mode (selectMode), live list only; paintSelectBar keeps its words and hides it in History.
        const choose=cardButton('☑','sessions-select-mode',()=>selectMode(!state.select.on));choose.id='sessions-select-mode';
        choose.title='Select several programs, then apply one action (Unstar, Pin, Seal, Seal and accept …) to all of them';
        $('sessions-actions').append(overflowMenu([$('sessions-refresh'),cards,choose,stars],'Programs actions','global-menu'));
        paintSelectBar();
      }
      void globalThis.opcItemStars?.ready.then(ok=>{for(const node of doc.querySelectorAll('.item-stars-open, #ribbon-stars'))node.hidden=!ok;if(ok)starsChanged();});
      $('sessions-load-history')?.addEventListener?.('click',()=>void list(true));
      $('sessions-native-history')?.addEventListener?.('toggle',()=>{if($('sessions-native-history').open && !state.nativeHistoryLoaded && !state.inventoryBusy)void list(true);});
      compactHeader(!sidebarOnly && storedOpen(COMPACT_HEADER));
      if($('sessions-compact-header'))$('sessions-compact-header').onclick=()=>{
        const next=$('sessions-compact-header').getAttribute('aria-pressed')!=='true';
        if(sidebarOnly && view?.parent!==view && typeof view?.parent?.opcProgramsMaximized==='function')view.parent.opcProgramsMaximized(next);
        else compactHeader(next,true);
      };
      if($('sessions-collapse')){$('sessions-collapse').onclick=()=>foldTree(treeExpanded(),false);collapseLabel();}
      if(sidebarOnly && $('sessions-cycle')){$('sessions-cycle').onclick=cyclePhoneTree;cycleLabel();}
      if($('sessions-favorites')){$('sessions-favorites').onclick=()=>foldFavorites();favoritesLabel();}
      if(sidebarOnly && $('sessions-pinned-fold'))$('sessions-pinned-fold').onclick=togglePinned;
      sideDivider();sideDivider(COLUMNS.view);sideDivider(COLUMNS.stars);sideDivider(COLUMNS.rounds);
      // Choosing a live seal filter reads the latest status scan once (loadSealScan); a change drops an open Seal all preview.
      $('sessions-role').onchange=()=>{state.seals.preview=null;if(!state.archive && ['seal:unfinished','seal:finished','seal:sealed'].includes($('sessions-role').value))void loadSealScan();inventory();};
      if($('sessions-view')){$('sessions-view').value=setView();$('sessions-view').onchange=()=>void setView($('sessions-view').value);}
      // The phone's outdoor glare mode (glare.js) resizes the rows' text: redraw at once, so their telemetry is fitted again.
      if(sidebarOnly)view?.addEventListener?.('opc-glare',()=>inventory(true));
      setInterval(()=>{if(!doc.hidden && !doc.defaultView?.frameElement?.closest?.('[hidden]'))tickGlanceTimes();},1000);
      if(sidebarOnly)return; // This page is the existing sidebar, not a second conversation/editor.
      // 📄 View and ★ Starred on a page on its own (inside the editor its header's pane toggles do this, and the buttons are not shown).
      if($('pane-view'))$('pane-view').onclick=()=>{if(!viewShown())return void showPane('view');doc.documentElement.classList.remove('view-on');viewChanged();};
      if($('pane-stars'))$('pane-stars').onclick=()=>{if(!starsShown())return void revealPane('stars');doc.documentElement.classList.remove('stars-on');starsChanged();};
      $('history-scope').onchange=()=>void browse(state.session,state.session.scopes.find(x=>x.scopeRef===$('history-scope').value));
      $('history-leaf').onchange=()=>void browse(state.session,state.scope,$('history-leaf').value || null);
      // Reload reads the conversation again and lands on its newest turn, Following.
      $('history-reload').onclick=()=>{model.setFollow(true);void browse(state.session,state.scope,null,{reload:true});};
      $('history-target').onclick=()=>{const t=selectionTarget(),intended=isOpenCode(state.session)?(t?{backend:'opencode',sessionId:t.sessionId}:null):(ref(t)?{backend:hostBackend(state.session),targetRef:t}:null);if(intended){selection.begin('manager');targetIntent(selection.snapshot().selectionRevision,intended);}useTarget();};
      $('history-more').onclick=()=>void navigate(loadNewer);
      $('history-older').onclick=()=>void navigate(loadOlder);
      $('history-latest').onclick=()=>void latest();
      // The summary and the docked pill share this one first-unread action. With no unread, the pill uses the opening rule.
      const firstUnseen=()=>{if(state.roundsShown && state.rounds?.total){globalThis.opcSeenLatest?.placeRounds?.($('history-rounds-list'),'first');roundsHead();}};
      if($('history-latest-badge'))$('history-latest-badge').onclick=()=>{
        if(!state.roundsDocked)return roundsPanel(!state.roundsShown);
        state.roundsAim=false;
        if(state.rounds?.total)firstUnseen();
        else{state.roundsPlace=readingPlace();globalThis.opcSeenLatest?.placeOpening?.($('history-rounds-list'),state.roundsPlace);roundsHead();}
      };
      if($('history-notes-badge'))$('history-notes-badge').onclick=()=>roundsPanel(true,false,true,true);
      if($('history-rounds')){
        $('history-rounds-close').onclick=()=>roundsPanel(false,true);
        $('history-rounds-latest').onclick=()=>{roundsPanel(false);if(state.session && (state.blocked || state.resyncWarn))void reconnect();else setFollow(true);};
        // Mark all read keeps the panel open (Dan, 2026-11-21): its Undo stays beside the button while the operation
        // runs and about ten seconds after its last change — no floating toast over the conversation.
        $('history-rounds-seen').onclick=()=>{if(state.session){seen()?.quiet?.();void roundsOwner?.markAllRead({button:$('history-rounds-seen')});}};
        // Play unread: the earliest unread completed reply in the ledger (never the filter's or the list's order), then
        // Next unread; with nothing unread it opens and writes nothing, and the head already reads "Nothing unread".
        $('history-rounds-play').onclick=()=>{if(state.session)void roundsOwner?.playUnread();};
        // The ★-only filter (shown only with an item-stars store): the open list starts over with the starred rounds (and
        // every unseen round, which the filter never hides), or all, placed again as it opened: at the earliest unread
        // round while any is unread, else at your place (seen-latest.js placeOpening).
        for(const [id,key] of [['starred','roundsStarred'],['desk','roundsDesk'],['noted','roundsNoted']]) if($('history-rounds-'+id))$('history-rounds-'+id).onclick=()=>{state[key]=!state[key];
          if(state.roundsPlace==='note')state.roundsPlace=readingPlace();
          if(state.roundsShown){state.roundsShown=new Set();$('history-rounds-list').replaceChildren();paintRoundsPanel();
            globalThis.opcSeenLatest?.placeOpening?.($('history-rounds-list'),state.roundsPlace);roundsHead();state.roundsAim=true;}};
        // Your own hand in the list (a press, the wheel, a key, a touch) ends the opening's aim: an outline arriving later
        // never moves the list from where you took it (aimRounds).
        for(const kind of ['pointerdown','wheel','keydown','touchstart'])$('history-rounds').addEventListener?.(kind,()=>{state.roundsAim=false;},{passive:true,capture:true});
        // The head's red "N unseen": a click (or Enter / Space on it) brings the first unseen round into the list's view.
        // The head counts the list itself, so it follows the list's own scroll.
        $('history-rounds-list').addEventListener?.('scroll',()=>{if(state.roundsShown)roundsHead();},{passive:true});
        if($('history-rounds-summary')){$('history-rounds-summary').onclick=firstUnseen;
          $('history-rounds-summary').onkeydown=event=>{if(event.key==='Enter' || event.key===' '){event.preventDefault?.();firstUnseen();}};}
        // A press in a row's whole-message reader (#item-stars, lent while the panel is open) or the Edit Note window over
        // it is not outside: the panel stays as it was under them.
        doc.addEventListener?.('pointerdown',event=>{if(state.roundsShown && !$('history-rounds').contains(event.target) && !$('history-latest-badge').contains(event.target) &&
          !(globalThis.opcItemStars?.readerOpen?.() && $('item-stars')?.contains(event.target)) && !event.target?.closest?.('.opc-note-editor'))roundsPanel(false);},true);
        doc.addEventListener?.('keydown',event=>{if(state.roundsShown && event.key==='Escape' && roundsPanel(false,true))event.preventDefault?.();});
      }
      $('history-tools').onchange=()=>{const saved=anchor();$('history-events').classList.toggle('tools-only',$('history-tools').checked);if(state.follow)stickToLatest();else restoreAnchor(saved);ribbon();};
      // A view that stopped updating has nothing to follow: the toggle reconnects it instead.
      if($('history-follow'))$('history-follow').onclick=()=>state.session && (state.blocked || state.resyncWarn)?void reconnect():setFollow(!state.follow);
      if($('ribbon-reconnect'))$('ribbon-reconnect').onclick=()=>void reconnect();
      // The ★ Starred pane, at This conversation. (A star's display hints come from starContext.)
      if($('ribbon-stars'))$('ribbon-stars').onclick=()=>openStars('conversation');
      if($('ribbon-subagents'))$('ribbon-subagents').onclick=()=>setActivityHidden(!state.activityHidden);
      if($('ribbon-tools'))$('ribbon-tools').onclick=()=>{$('history-tools').checked=!$('history-tools').checked;$('history-tools').onchange();};
      if($('ribbon-thinking'))$('ribbon-thinking').onclick=()=>{
        const open=$('ribbon-thinking').getAttribute('aria-pressed')!=='true';$('ribbon-thinking').setAttribute('aria-pressed',String(open));
        const saved=anchor();for(const row of state.rows.values())for(const block of row.thinking)if(!block.node.classList.contains('thinking-empty'))block.node.open=open;
        if(state.follow)stickToLatest();else restoreAnchor(saved);
      };
      for(const [id,kind,direction] of [['nav-user-prev','turn-user',-1],['nav-user-next','turn-user',1],['nav-final-prev','turn-final',-1],['nav-final-next','turn-final',1]])
        if($(id))$(id).onclick=()=>void navigate(intent=>jumpLoading(kind,direction,intent));
      if($('nav-start'))$('nav-start').onclick=()=>void navigate(toFirst);
      // Only a deliberate user scroll (wheel, touch, keys, scrollbar drag) pauses or resumes
      // following; the viewer's own scroll writes never do.
      const viewport=$('history-viewport'),intent=()=>{pendingReadingWrite=null;state.scrollIntent=Date.now();};
      viewport.addEventListener?.('wheel',intent,{passive:true});viewport.addEventListener?.('touchmove',intent,{passive:true});
      viewport.addEventListener?.('pointerdown',intent);viewport.addEventListener?.('keydown',e=>{if(['ArrowUp','ArrowDown','PageUp','PageDown','Home','End',' '].includes(e.key))intent();});
      globalThis.opcSeenLatest?.wireMessageDoubleTap?.(viewport,'.history-event','.event-prose',jumpToProse,
        row=>row.matches('.turn-final,.turn-mid,.turn-tools') ? row : null);
      // The view changes height when the expander opens or the window resizes: keep following.
      // So does the content itself: any growth (a new row, a streaming row, a subagent group
      // gaining entries, a disclosure opening) re-pins while following, whatever path caused it.
      // Not following, a new width keeps what was being read (readingPoint); nothing else moves.
      if(typeof view?.ResizeObserver==='function'){const observer=new view.ResizeObserver(()=>{roundsPillRoom();if(state.follow && state.session)stickToLatest();readingResized();});
        observer.observe(viewport);observer.observe($('history-events'));}
      viewport.addEventListener?.('scroll',()=>{
        // The floating Rounds pill (and the notes badge) follows every scroll, the viewer's own included (a few unseen rows measured).
        const note=state.roundsNote;latestBadge();if(state.roundsNote!==note)ribbon();
        if(!readingScrolled() || Date.now()-state.scrollIntent>1500)return;
        followReadingScroll();
        // Like any long page: near the top the earlier messages load, near the bottom the later
        // ones (when the newest are not loaded), keeping the reading position where it is.
        if(viewport.scrollTop<EDGE_PX && !atStart())void edgeLoad(-1);
        else if(!state.follow && state.next && viewport.scrollHeight-viewport.scrollTop-viewport.clientHeight<EDGE_PX)void edgeLoad(1);
      });
      doc.addEventListener?.('selectionchange',selectionChanged);
      view?.addEventListener?.('blur',leftConversation);
      $('history-density').onchange=()=>$('history-events').style.setProperty('--preview-lines',$('history-density').value==='5'?'5':'3');
      $('history-events').classList.toggle('tools-only',$('history-tools').checked);
      doc.addEventListener?.('selectionchange',flushRepaints);
      doc.addEventListener?.('focusout',()=>setTimeout(flushRepaints,0));
      try{if(typeof BroadcastChannel==='function'){state.channel=new BroadcastChannel('pane-target-v1');state.channel.onmessage=targetMessage;}}catch(_){/* visible failure on deliberate action */}
      view?.addEventListener?.('message',targetMessage);
      view?.addEventListener?.('message',event=>{if(event.source===parentEditor && event.origin===origin && event.data?.schemaVersion===1 && event.data?.type==='host-launch')state.inventoryNextPoll=0;});
      // The editor launched a New Manager and selected it: show that conversation here too.
      view?.addEventListener?.('message',event=>{if(event.source===parentEditor && event.origin===origin && event.data?.schemaVersion===1 &&
        event.data?.type==='browse-session' && typeof event.data.uuid==='string'){showPane('conversation');void browseUuid(event.data.uuid);}});
      // The editor adopted a validated OpenCode Manager: open that exact conversation (its full sid is
      // validated again here, GET only) so an empty/new Manager is readable without CodeNomad.
      view?.addEventListener?.('message',event=>{if(event.source===parentEditor && event.origin===origin && event.data?.schemaVersion===1 &&
        event.data?.type==='browse-opencode' && typeof event.data.sessionId==='string' && /^ses_[A-Za-z0-9]{8,64}$/.test(event.data.sessionId)){showPane('conversation');void openOpenCode(event.data.sessionId);}});
    function v2CanonicalId(session) {
      if(!session)return null;
      if(session.backend==='history' && typeof session.key==='string') {
        const idx=session.key.indexOf(':');
        return idx>=0?session.key.slice(idx+1):session.key;
      }
      if(isOpenCode(session) && typeof session.id==='string')return session.id;
      if(isAntigravity(session)) {
        if(typeof session.executionId==='string' && session.executionId.startsWith('agy-'))return session.executionId;
        if(typeof session.uuid==='string' && session.uuid)return 'agy-'+session.uuid;
      }
      if(typeof session.executionId==='string' && /^(cc-|agy-)/.test(session.executionId))return session.executionId;
      if(typeof session.uuid==='string' && session.uuid)return 'cc-'+session.uuid;
      return null;
    }
    function postToV2Frame(frameId, msg) {
      const frame=$(frameId);
      if(!frame?.getAttribute?.('src'))return;
      try { frame.contentWindow?.postMessage({schemaVersion:1,...msg}, origin); } catch(_) {}
    }
    function syncV2Selection(explicitId=null) {
      const sid=explicitId || v2CanonicalId(state.session);
      if(!sid)return;
      state.v2SelectedId=sid;
      postToV2Frame('v2-conversation-frame',{type:'v2-active-session',sessionId:sid});
      postToV2Frame('v2-programs-frame',{type:'v2-active-session',sessionId:sid});
    }
    async function selectFromV2(rawId, {forceReload=false}={}) {
      if(typeof rawId!=='string' || !rawId.trim())return;
      const sid=rawId.trim();
      syncV2Selection(sid);
      if(/^ses_[A-Za-z0-9]{8,64}$/.test(sid)) {
        showPane('conversation');
        if(forceReload && state.session && isOpenCode(state.session) && state.session.id===sid) {
          void browse(state.session,null,null,{reload:true});
        } else {
          void openOpenCode(sid);
        }
        return;
      }
      if(sid.startsWith('agy-')) {
        showPane('conversation');
        const bare=sid.slice(4);
        let row=state.inventory.find(r=>r.executionId===sid || (isAntigravity(r) && r.uuid===bare));
        if(!row) {
          try { row=await hostListRow({executionId:sid}); } catch(_) { row=null; }
        }
        if(row && (forceReload || state.session?.sessionRef!==row.sessionRef || (!snapshot().order.length && !state.loading))) {
          void browse(row,null,null,{reload:forceReload || state.session?.sessionRef===row.sessionRef});
        }
        return;
      }
      const uuid=sid.startsWith('cc-')?sid.slice(3):sid;
      if(CLAUDE_UUID.test(uuid)) {
        showPane('conversation');
        const intent=selection.begin('view');
        let row=state.inventory.find(r=>r.source==='host' && r.uuid===uuid && role(r)!=='subagent');
        if(!row) {
          try { row=await hostListRow({uuid}); } catch(_) { row=null; }
          if(!selection.current(intent))return;
        }
        if(!row)row=state.inventory.find(r=>r.uuid===uuid && role(r)!=='subagent');
        if(row && (forceReload || state.session?.sessionRef!==row.sessionRef || (!snapshot().order.length && !state.loading))) {
          await browse(row,null,null,{intent,reload:forceReload || state.session?.sessionRef===row.sessionRef});
        }
      }
    }
    function resumeV1Conversation() {
      if(state.v2SelectedId && (!state.session || v2CanonicalId(state.session)!==state.v2SelectedId)) {
        void selectFromV2(state.v2SelectedId,{forceReload:true});
        return;
      }
      if(!state.session) {
        activity();
        return;
      }
      state.cardEventsDue=true;
      state.nextPoll=0;
      state.childNextPoll=0;
      if(isOpenCode(state.session) && state.session.manager)state.ocManagerNextPoll=0;
      flushRepaints();
      ribbon();controls();activity();contextGauge();
      const snap=snapshot();
      if(snap.renewal) {
        void resync();
        return;
      }
      if(!snap.binding || (!snap.order.length && !state.loading)) {
        void browse(state.session,state.scope,state.leaf,{readOnly:state.viewOnly===identityOf(state.session),reload:true});
        return;
      }
      if(state.follow) {
        stickToLatest();
        view?.requestAnimationFrame?.(()=>{if(state.follow && state.session && !state.v2ConversationOn)stickToLatest();});
      }
      if(state.pollBusy)state.v2ResumePending=true;
      else void poll();
    }
    // @beacon[
    //   id=opc-v2@wireV2Toggles,
    //   slice_labels=opc-pane,opc-v2,opc-v2-toggle,
    //   kind=ast,
    //   comment=Wires the tiny V1/V2 toggles on the Programs and Conversation panes, lazily mounts /v2/?embed=programs and /v2/?embed=conversation iframes, pauses V1 conversation event polling while V2 Conversation shows, cleanly resumes and repaints V1 (bypassing stale card-gating, reloading empty bindings, and pinning scroll) when toggling back to V1, forwards V2 new-session/sub-session clicks to V1's existing dialogs, and keeps V1's single session selection in lockstep with V2 so Dictation always targets the same conversation.,
    // ]
    function wireV2Toggles() {
      const progToggle=$('v2-programs-toggle'), convToggle=$('v2-conversation-toggle');
      if(!progToggle && !convToggle)return;
      const applyMode=(kind, ver, save)=>{
        const on=ver==='v2';
        const isProg=kind==='programs';
        const toggle=isProg?progToggle:convToggle;
        const container=isProg?doc.querySelector('aside'):$('history');
        const frameId=isProg?'v2-programs-frame':'v2-conversation-frame';
        const frame=$(frameId);
        if(!toggle || !container || !frame)return;
        const wasOn=isProg?!!state.v2ProgramsOn:!!state.v2ConversationOn;
        if(isProg)state.v2ProgramsOn=on; else state.v2ConversationOn=on;
        container.classList.toggle('v2-active',on);
        frame.hidden=!on;
        for(const b of toggle.querySelectorAll('button[data-v2-ver]')) {
          b.setAttribute('aria-pressed', String(b.dataset.v2Ver===(on?'v2':'v1')));
        }
        if(save) {
          try { doc.defaultView?.localStorage?.setItem(isProg?'opc_v2_programs':'opc_v2_conversation', on?'v2':'v1'); } catch(_) {}
        }
        if(on) {
          if(!frame.getAttribute('src'))frame.setAttribute('src', `/v2/?embed=${kind}`);
          postToV2Frame(frameId,{type:'v2-visibility',visible:true});
          syncV2Selection();
        } else {
          postToV2Frame(frameId,{type:'v2-visibility',visible:false});
          if(!isProg && (wasOn || save))resumeV1Conversation();
        }
      };
      for(const [kind, toggle, key] of [['programs',progToggle,'opc_v2_programs'],['conversation',convToggle,'opc_v2_conversation']]) {
        if(!toggle)continue;
        for(const b of toggle.querySelectorAll('button[data-v2-ver]')) {
          b.onclick=()=>applyMode(kind, b.dataset.v2Ver, true);
        }
        let stored='v1';
        try { stored=doc.defaultView?.localStorage?.getItem(key)==='v2'?'v2':'v1'; } catch(_) {}
        applyMode(kind, stored, false);
      }
      view?.addEventListener?.('message', event=>{
        if(event.origin!==origin || !event.data || event.data.schemaVersion!==1)return;
        const pWin=$('v2-programs-frame')?.contentWindow, cWin=$('v2-conversation-frame')?.contentWindow;
        if(event.source!==pWin && event.source!==cWin)return;
        if(event.data.type==='v2-ready') {
          const id=event.data.embed==='programs'?'v2-programs-frame':'v2-conversation-frame';
          const vis=event.data.embed==='programs'?!!state.v2ProgramsOn:!!state.v2ConversationOn;
          postToV2Frame(id,{type:'v2-visibility',visible:vis});
          syncV2Selection(state.v2SelectedId || null);
        } else if(event.data.type==='v2-select-session' && typeof event.data.sessionId==='string') {
          void selectFromV2(event.data.sessionId);
        } else if(event.data.type==='v2-new-session') {
          const btn=$(event.data.kind==='sub'?'history-new-sub':'history-new-manager');
          if(btn && typeof btn.onclick==='function') {
            btn.click();
          } else {
            postToV2Frame('v2-conversation-frame',{type:'v2-new-session-error',message:'New session controls require the Manager App editor (:9911).'});
          }
        }
      });
    }
      controls();activity();wireV2Toggles();
      // Clock-only; polling remains independently throttled and pauses when hidden. The call timers
      // repaint their own time cell in place once a second, never the row bodies.
      setInterval(()=>{if(!doc.hidden && !doc.defaultView?.frameElement?.closest?.('[hidden]')){activity();enforceFollow();tickCallTimers();}},1000);
      // Observe selected/watched-parent mark inputs between list reads; every rebuild derives
      // all sidebar marks from a fresh activity map, never from streamed activity or an age guess.
      setInterval(()=>{
        if(doc.hidden || !state.session)return;
        const marks=JSON.stringify([activeNow(state.session),backgroundCount(state.session),[...runningAgents(state.childParent || state.session)]]);
        if(marks!==state.sidebarMarks){state.sidebarMarks=marks;inventory();renderChildren();}
      },2000);
    }
    globalThis.opcItemStars?.setContext?.(starContext);
    // Read/unread changes (here, on the other device, a rollback) repaint the pill, the open panel and the dots.
    globalThis.opcMarks?.kind?.('round-reads').subscribe(()=>{state.readsRev=(state.readsRev||0)+1;latestBadge();});
    // A note saved, changed or deleted anywhere (the ★ store's own reads and writes) recounts the notes badge.
    globalThis.opcItemStars?.subscribe?.(()=>{state.starsRev=(state.starsRev||0)+1;latestBadge();});
    // Note lines (item-stars.js noteLine) change rows from a store change alone: Following stays pinned to the last pixel,
    // and otherwise the line being read stays put (the module anchors on the innermost block at the viewport's top).
    globalThis.opcItemStars?.holdReading?.({scroller:()=>$('history-viewport'),following:()=>state.follow && !!state.session,pin:stickToLatest});
    wire();return {list,browse,page,latest,inspect,poll,pollDelay,useTarget,targetMessage,state,conversationSnapshot:snapshot,controls,reconcile,flushRepaints,activity,children,setFollow,enforceFollow,selectionChanged,leftConversation,classify,jump,renderActivity,setActivityHidden,clock,fullTime,tickCallTimers,
      inventory,selectManagerFamily,loadManagerFamily,detailFlush,sidebarFreshness,startRename,setView,historyPage,starKey,starButton,loadStars,toggleStar,loadShowcase,toggleShowcase,loadBookmarks,toggleBookmark,bookmarkButton,loadSessionNotes,saveSessionNote,openSessionNote,atStart,loadOlder,loadNewer,navigate,jumpLoading,toFirst,lineageTree,ocList,pollOpenCodeActivity,ocEvidence,blockingWaits,waitDescription,toggleGlance,pollGlances,openInCodeNomad,focusPoll,shortTitle,setSideWidth,
      reconnect,resync,edge,identityOf,isSelected,waitingNow,setAllPrograms,cyclePhoneTree,setSidebarHover,foldFavorites,favoritePaths,openOpenCode,openCodeSession,address,mailbox,header,
      programPosition,positionWhenReady,revealInList,originOf,openInView,handleKey,haltOf,haltBanner,turnAt,callTurn,callStar,showPane,openView,showTurn,viewChanged,starsChanged,roundsHost,runningItems,openRunning,recentItems,runningEntry,runningAction,runningControls,runningSelection,
      compactHeader,programsShown,loadProgramCards,openProgramCards,closeProgramCards,paintProgramCards,changeProgramCards,openStars,showStar,conversationKey,currentManager,openCurrentManager,managerConversation,
      openReports:(core,anchor)=>programReports(state.cards.reports ? state.cards.reports.get(core) : state.cards.byCore.get(core)?.reports?.items,anchor),programShape,
      selectMode,bulkPlan,bulkRun,startCards,stopCards,syncCards,watchComposer,paintReaping};
  }
  globalThis.opcClaudeHistory=Object.freeze({create:createClaudeHistory,limits:Object.freeze({
    PAGE_BYTES:DEFAULT_LIMITS.pageBytes,WINDOW_BYTES:DEFAULT_LIMITS.maxWindowBytes,
    WINDOW_EVENTS:DEFAULT_LIMITS.maxResidentRows ?? Infinity,BOOKMARKS:DEFAULT_LIMITS.checkpoints})});
  if(typeof document!=='undefined' && document.getElementById('sessions-list')) {
    if(globalThis.frameElement?.id==='claude-sessions-frame' || new URLSearchParams(globalThis.location?.search || '').get('embedded')==='1')document.body.classList.add('embedded');
    const history=createClaudeHistory();document.currentScript?.conversationDependencies?.observe?.(history);void history.list();
    if(document.body?.dataset?.view!=='programs')history.startCards();
    (document.currentScript?.conversationDependencies?.clock || globalThis).setInterval(()=>void history.poll(),600);
    // View's root widget asks this list where a socket sits and to show a session (through /m, or the desktop pane);
    // the editor's ↳ New sub-session asks it for the listed Managers' names; the editor's Running strip reads what runs (running)
    // and opens one entry's conversation (openRunning).
    globalThis.opcSidebar=Object.freeze({position:history.programPosition,positionWhenReady:history.positionWhenReady,reveal:history.revealInList,
      selectManager:history.selectManagerFamily,compactHeader:history.compactHeader,shown:history.programsShown,managerNames:()=>(history.state.managerNames || []).map(names=>[...names]),
      running:history.runningItems,openRunning:history.openRunning,recent:history.recentItems,runningEntry:history.runningEntry,runningAction:history.runningAction,runningControls:history.runningControls,runningSelection:history.runningSelection,openReports:history.openReports,programShape:history.programShape});
    globalThis.opcOpenInView=(handle,context)=>history.openInView(handle,context);
    // The desktop page around View's frame (never the phone's sidebar page, whose View is /m's): where a socket sits, a
    // session shown in the list (View stays on screen), a conversation turn shown again, the current Manager (read, open) for the
    // editor's older-Manager banner; the editor around this frame
    // opens handles in View here, tells it when its 📄 View or ★ Starred pane toggle changed (changed), and asks for the inspector's
    // held call's turn (turnOf) and ☆ star (starOf).
    if(document.body?.dataset?.view!=='programs') {
      globalThis.opcProgramPosition=(handle,active)=>history.positionWhenReady(handle,active);
      globalThis.opcRevealSession=key=>history.revealInList(key);
      globalThis.opcShowTurn=turn=>history.showTurn(turn);
      globalThis.opcCurrentManager=Object.freeze({read:history.currentManager,open:history.openCurrentManager});
      globalThis.opcDesktopView=Object.freeze({open:(handle,origin)=>history.openView(handle,origin || {from:'outside'}),show:pane=>history.showPane(pane || 'view'),
        changed:()=>{history.viewChanged();history.starsChanged();history.roundsHost();},turnOf:callRef=>history.callTurn(callRef),starOf:callRef=>history.callStar(callRef),
        watchComposer:(id,listener)=>history.watchComposer(id,listener)});
    }
  }
})();
