'use strict';

// @beacon[
//   id=opc-pane@phoneManager,
//   slice_labels=opc-pane,opc-v2,opc-v2-toggle,
//   kind=ast,
//   comment=Phone /m direct-mount shell on Destination 2 routes: one POST /api/send with explicit target from #m-send-target (current primary defaults to role:primary for handover carry; former primaries and sub-sessions default to exact session:<id>; manual choices stick; delivery defaults to steer with explicit queue only, zero turnLive inference), New Manager and ↳ New sub-session through one POST /api/launch-manager carrying name and rendered opening as M1, Reconnect through POST /api/claude/reconnect, controls through POST /api/claude/control (interrupt, apply_effort, resume_model), Close through POST /api/session/close, live Room reads from GET /api/v2/managers and GET /api/v2/sessions/<sid> (using Room holds_seat/is_primary directly, fresh reads winning on merge), dynamic model lists from GET /api/app/metadata (Neon labelled confirmed at setup), and V2 modules loaded from the same published snapshot. No browser delivery journal, engine id guess, timer budget, or automatic retry; failures surface visibly beside live Room state.,
// ]
const phoneManager = (({reader,clock:timers,limits={}} = {}) => {
  const hostClock=timers || globalThis, Date=hostClock.Date || globalThis.Date, performance=hostClock.performance || globalThis.performance;
  // Default lookup remains late; only explicit fixture dependencies are captured.
  const fetch=reader ? reader.fetch.bind(reader) : (...args)=>globalThis.fetch(...args);
  const setTimeout=timers ? timers.setTimeout?.bind(timers) : (...args)=>globalThis.setTimeout(...args),
    clearTimeout=timers ? timers.clearTimeout?.bind(timers) : (...args)=>globalThis.clearTimeout(...args),
    setInterval=timers ? timers.setInterval?.bind(timers) : (...args)=>globalThis.setInterval(...args),
    clearInterval=timers ? timers.clearInterval?.bind(timers) : (...args)=>globalThis.clearInterval(...args);
  const requestAnimationFrame=timers ? timers.requestAnimationFrame?.bind(timers) : (...args)=>globalThis.requestAnimationFrame(...args),
    cancelAnimationFrame=timers ? timers.cancelAnimationFrame?.bind(timers) : (...args)=>globalThis.cancelAnimationFrame(...args);
  const $ = id => document.getElementById('m-' + id);
  const runningStrip=globalThis.opcToolReading?.runningTools?.($('running-tools'),document);
  const NS = 'pane_m_v1:';
  const KEYS = {target:NS+'target', noContext:NS+'no_context', selectionEpoch:NS+'selection_epoch', selectionMarker:NS+'selection_marker', thinkingRound:NS+'thinking_current_round', thinkingFull:NS+'thinking_full_height'};
  // The text box's own Send state (status-toast.js): on while a Send to the selected Manager is on its way (renderJournals,
  // from Send's own hold), "delivered" a moment on its receipt. Absent with an older status-toast.js: no cue, as before.
  const sendCue = globalThis.opcStatusToast?.sendCue?.($('draft')) || null;

  // The engine is what the Room/session object itself states (runtime, engine or backend), never guessed from an id's shape.
  function engineOf(row) {
    if (!row || typeof row !== 'object') return null;
    for (const key of ['runtime','engine','backend']) {
      const value=row[key];
      if (typeof value === 'string' && value) return value;
    }
    return null;
  }
  function engineLabel(engine) {
    return engine === 'claude' ? 'Claude' : engine === 'antigravity' ? 'Neon' : engine === 'opencode' ? 'OpenCode' : 'engine not recorded';
  }
  function isHost(row) { const e=engineOf(row); return e === 'claude' || e === 'antigravity'; }
  function mid(row) {
    if (typeof row === 'string') return row || null;
    if (!row || typeof row !== 'object') return null;
    return row.id || row.sessionId || row.sessionRef || row.executionId || null;
  }
  function noContext() { return setting(KEYS.noContext,'false') === 'true'; }
  function formatModelLabel(model, engineOrRuntime) {
    const label=String(model || '').trim();
    if (!label) return 'model not known';
    const eng=String(engineOrRuntime || '').toLowerCase();
    if ((eng === 'antigravity' || eng === 'neon') && !/confirmed at setup/i.test(label)) return label+' (confirmed at setup)';
    return label;
  }
  function epochMs(value) {
    if (typeof value === 'number' && Number.isFinite(value) && value > 0) return value < 1e11 ? value*1000 : value;
    if (typeof value === 'string' && value) { const parsed=Date.parse(value); return Number.isFinite(parsed) ? parsed : 0; }
    return 0;
  }
  function createdMs(row) {
    return row ? epochMs(row.createdAt ?? row.created_at ?? row.startedAt ?? row.started_at ?? row.recency ?? null) : 0;
  }
  // Display names used by the older-Manager banner and name formatting, never pills membership.
  function managerNames(row) { return [row?.sessionLabel || null, row?.title || row?.displayName || null]; }
  // Display-name comparator exposed to existing name-formatting consumers; the pills do not sort with it.
  function managerOrder(a,b) {
    const compare=globalThis.opcManagerOrder?.compare;
    if (!compare) return createdMs(b)-createdMs(a) || String(mid(a)).localeCompare(String(mid(b)));
    const key=row=>({names:managerNames(row), created:createdMs(row), id:mid(row)});
    return compare(key(a),key(b));
  }
  // Open: a Room manager session whose recorded state is open (no close requested).
  function openManager(row) { return row?.state === 'open'; }
  // Room owns the pills population and order. Exact-id selection outside it never inserts another chip.
  function stripRows() {
    return state.managers;
  }
  const state = {managers:[], target:null, selected:null, selectedLookup:null, selectionRevision:0, selectionEpoch:0, selectionMarker:null, draftRevision:0, page:crypto.randomUUID(),
    listBusy:false, pollBusy:false, managersError:null, roomSession:null, roomSessionError:null,
    stripDriving:false, stripConvAt:null, scrollIntent:-Infinity, scrollMoved:-Infinity, nextList:0, config:new Map(), view:'chat', maximized:null, refineViewMode:'context', refineViewSeq:0,
    launch:null,
    usage:null, usageError:null, usageBusy:false, usageNext:0, stripUsageNext:0,
    // A non-Manager session opened read-only from Programs or V2 Rounds All: it owns the conversation panel
    // while open; state.selected/target, the draft, Refine and Re-check stay with the selected Manager.
    viewing:null,
    // Press and hold a Manager chip: its model/thinking sheet (tune) reads the live Room session.
    tune:null,
    // Dynamic model lists from GET /api/app/metadata through opcAppMetadata; an unavailable catalog reads models not known.
    catalog:null, catalogError:null, companionCommit:null,
    // Direct-mounted V2 runtime state (marks client, conversation, rounds+starred sheet).
    v2Unavailable:false, v2Unread:0, v2LastError:null};
  let v2MarksClient=null, v2ConvCtrl=null, v2RoundsCtrl=null, v2ProgramsCtrl=null;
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

  // One JSON call to a locked Destination 2 route. The server's own status word and message are kept in the Error;
  // nothing retries, nothing times out in the browser and no refused or unreadable answer is treated as success.
  function apiErrorText(status, data, fallback) {
    const code=typeof data?.status === 'string' && data.status ? data.status : null;
    const raw=data && typeof data.error === 'string' ? data.error : data && typeof data.message === 'string' ? data.message : null;
    const message=raw || (data && data.error && typeof data.error === 'object' ? JSON.stringify(data.error) : null);
    if (code && message) return code+': '+message+' (HTTP '+status+')';
    if (message) return message+' (HTTP '+status+')';
    if (code) return code+' (HTTP '+status+')';
    return fallback || ('HTTP '+status);
  }
  async function apiJson(url, body, {signal}={}) {
    const options={method:body === undefined ? 'GET' : 'POST',cache:'no-store',credentials:'same-origin',
      ...(body === undefined ? {} : {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}),
      ...(signal ? {signal} : {})};
    let response;
    try { response=await fetch(url,options); }
    catch (e) { if (e?.name === 'AbortError') throw e; throw new Error('Network error: '+(e?.message || String(e))); }
    let data=null;
    try { data=await response.json(); } catch (_) { data=null; }
    if (!response.ok || (data && typeof data === 'object' && data.ok === false))
      throw new Error(apiErrorText(response.status, data, 'HTTP '+response.status));
    if (data === null || typeof data !== 'object')
      throw new Error('The pane server answered HTTP '+response.status+' without readable JSON');
    return data;
  }

  function selectedSendableManager() {
    const t=state.target;
    if (!t || typeof t !== 'object') return null;
    const id=(typeof t.id === 'string' && t.id) || (typeof t.sessionId === 'string' && t.sessionId) || state.selected || mid(t);
    // Only purged deletion or an archived copy ends Send (§5.1, §6.2): stopped Managers resume on Send.
    if (!id || t.purgeState === 'purged' || t.archived === true) return null;
    return {id, title:t.title || id, isPrimary:t.isPrimary === true};
  }
  function shortSessionId(id) {
    const s=String(id || '');
    const bare=s.replace(/^(?:cc-|agy-|ses_)/,'');
    return (bare || s).slice(0,8);
  }
  function sessionTargetOptionLabel(selected) {
    if (!selected || !selected.id) return 'session:';
    const title=typeof selected.title === 'string' && selected.title.trim() ? selected.title.trim() : '';
    if (!title || title === selected.id) return 'session:'+selected.id;
    return title+' ('+shortSessionId(selected.id)+')';
  }
  let lastBoundTargetSid=null, lastAutoDefault=null;
  // @beacon[
  //   id=opc-pane@phoneEnsureSendTargetOptions,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Populate phone #m-send-target with role:primary, role:inbox, role:desk plus readable <title> (<short>) for selectedSendableManager() (ignoring read-only state.viewing and excluding closed/archived targets): current primary defaults to role:primary (preserving handover carry), open former primary/sub-session defaults to exact session:<sid>, manual overrides stick while selection is unchanged, same-session primary demotion advances an untouched default to session:<sid>, and deselection resets stale session:* to role:primary.,
  // ]
  function ensureSendTargetOptions() {
    const sel=$('send-target'); if (!sel) return;
    const selected=selectedSendableManager();
    const sid=selected ? selected.id : null;
    const wanted=[
      {value:'role:primary', label:'role:primary'},
      {value:'role:inbox', label:'role:inbox'},
      {value:'role:desk', label:'role:desk'},
      ...(sid ? [{value:'session:'+sid, label:sessionTargetOptionLabel(selected)}] : []),
    ];
    const wantedValues=wanted.map(o=>o.value);
    const autoDefault=selected ? (selected.isPrimary === true ? 'role:primary' : 'session:'+sid) : 'role:primary';
    const prevValue=sel.value;
    const hadSession=typeof prevValue === 'string' && prevValue.startsWith('session:');
    const curOpts=[...(sel.options || [])];
    const changed=curOpts.length !== wanted.length ||
      wanted.some((w,i)=>curOpts[i].value !== w.value || (curOpts[i].text || curOpts[i].textContent || '') !== w.label);
    if (changed && typeof sel.replaceChildren === 'function') {
      sel.replaceChildren(...wanted.map(item=>{ const o=element('option',item.label); o.value=item.value; o.text=item.label; return o; }));
    }
    if (sid !== lastBoundTargetSid) {
      lastBoundTargetSid=sid;
      lastAutoDefault=autoDefault;
      if (sid) sel.value=autoDefault;
      else sel.value=hadSession ? 'role:primary' : (wantedValues.includes(prevValue) ? prevValue : 'role:primary');
    } else if (sid && autoDefault !== lastAutoDefault) {
      const prevDefault=lastAutoDefault;
      lastAutoDefault=autoDefault;
      sel.value=prevValue === prevDefault ? autoDefault : (wantedValues.includes(prevValue) ? prevValue : autoDefault);
    } else {
      sel.value=wantedValues.includes(prevValue) ? prevValue : autoDefault;
    }
    if (!sel.value) sel.value='role:primary';
  }
  function sendTargetValue() {
    ensureSendTargetOptions();
    const sel=$('send-target');
    const value=sel && sel.value;
    return value || 'role:primary';
  }
  function sendTargetLabel() {
    ensureSendTargetOptions();
    const sel=$('send-target');
    if (!sel) return 'role:primary';
    const picked=[...(sel.options || [])].find(o=>o.value === sel.value);
    return (picked && (picked.text || picked.textContent)) || sel.value || 'role:primary';
  }
  function deliveryTargetOf(to) {
    const valid=value=>typeof value === 'string' && (/^role:(?:primary|inbox|desk)$/.test(value) || /^session:.+$/.test(value));
    if (valid(to)) return to;
    if (!to || typeof to !== 'object') return null;
    if (valid(to.target)) return to.target;
    const sid=mid(to);
    return sid ? 'session:'+sid : null;
  }
  // @beacon[
  //   id=opc-pane@sendBodyFor,
  //   slice_labels=opc-pane,opc-composer,opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=Build one phone Mail Send with its retained id, explicit target, original/submitted words and captured native delivery plus emergency choice; no hold, count or lifecycle inference.,
  // ]
  function sendBodyFor(context) {
    const target=deliveryTargetOf(context.to);
    if (!target) throw new Error('Choose a Send target first; words stay.');
    if (typeof context.sendId !== 'string' || !context.sendId) throw new Error('A Send needs its retained send id; words stay.');
    if (typeof context.text !== 'string') throw new Error('A Send needs the text it carries; words stay.');
    const body = {
      target,
      messageUuid:context.sendId,
      original:context.text,
      submitted:context.text.trim(),
      reply_segments:Array.isArray(context.replySegments) ? context.replySegments : null,
      delivery:typeof context.delivery === 'string' && context.delivery ? context.delivery : 'steer',
    };
    const emergency = typeof context.emergency === 'boolean' ? context.emergency : context.to?.emergency;
    if (typeof emergency === 'boolean') body.emergency = emergency;
    return body;
  }
  // @beacon[
  //   id=opc-pane@phoneSendDelivery,
  //   slice_labels=opc-pane,opc-composer,opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=One phone POST /api/send keeps the captured target, retained id, full words, provenance segments, native delivery and explicit emergency choice. A committed reply forwards its real release receipt/error to the shared away display without undoing Mail acceptance; refusals keep words. No retry, journal or guessed engine.,
  // ]
  async function phoneSendDelivery(context) {
    const body=sendBodyFor(context);
    const reply=await apiJson('/api/send', body, {signal:context.signal});
    if (reply.schemaVersion !== 1 || !reply.message || typeof reply.message !== 'object')
      throw new Error('Send reply schema mismatch; words stay.');
    globalThis.OCAwayMode?.receivedSend(document, reply);
    const releaseNote=globalThis.OCAwayMode?.sendSummary(reply);
    if (releaseNote) notice(releaseNote);
    if (body.target.startsWith('session:')) await refreshRoomState(body.target.slice('session:'.length));
    return {acknowledged:true, sendId:context.sendId, reply};
  }
  // @beacon[
  //   id=opc-pane@capturedSendTarget,
  //   slice_labels=opc-pane,opc-composer,opc-away,
  //   kind=ast,
  //   comment=Capture the main target, Refine Manager and explicit emergency choice. Only a Send press passes forSend to consume the phone's one-time checkbox immediately, before queued Refine, structure or dictation work; a general context capture never consumes it. No receipt wait or persistence.,
  // ]
  function capturedSendTarget(forSend=false) {
    const to={target:sendTargetValue(), manager:capturedManager(), emergency:globalThis.OCAwayMode?.captureEmergency(document)};
    if (forSend) {
      const choice=document.querySelector('[data-away-emergency]');
      if (choice) choice.checked=false;
      $('more').dataset.emergency='false';
    }
    return to;
  }

  // @beacon[
  //   id=opc-pane@phoneComposerPorts,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Bind phone composer Refine and structure to existing settings context and the shared inference owner. Claude uses Max without a browser key; routers retain their keys. Captured context cancellation counters thinking feedback and zero-edit presentation stay unchanged, including quiet background passes between chunks. No words work list recorder or Send slot lives here.,
  // ]
  function phoneComposerPorts() {
    const ports=opcPhoneComposer.create({
      resolve:phoneResolved,target:capturedManager,noContext,
      refineTarget:context=>context.to?.launch ? context.to.manager : (context.to?.manager || context.to || capturedManager()),
      key:p=>{if (p==='anthropic') return '';const key=setting('refine_'+p+'_api_key','').trim();if (!key) throw new Error('Enter your Refine provider key. Reading and Send need no key.');return key;},
      context:(target,settings,context)=>refineContext(target,state.selectionRevision,context.signal,settings.budget*1024),
      validatePin:async (target,history,context)=>{ if (context.signal?.aborted) throw new Error('Refine cancelled'); },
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
      // A background pass between chunks stays quiet when it finds nothing; an explicit pass says so.
      if (!context.job.background && p?.text===context.text && p.work[0]?.id===context.job.id && !composer.storageError()) {
        const {edits,skipped}=opcStructure.plan(context.text,ops);
        if (!edits.length) notice('🧱 Structure pass: nothing to change'+(skipped.length ? ' ('+skipped.length+' skipped)' : '')+'.');
      }
      return ops;
    }};
  }
  // @beacon[
  //   id=opc-pane@registerPhoneComposers,
  //   slice_labels=opc-pane,opc-composer,opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=Bind the phone context, delivery and launch adapters once. Main Send and dictated finish capture the target and one-time emergency choice at the press, resetting the checkbox before queued work; Refine alone does not use this Send capture port. Launch boxes keep their runtime, model, thinking and opening text. Existing core structure and retained-id ownership remain unchanged; no second queue or word store.,
  // ]
  function registerPhoneComposers() {
    const ports=phoneComposerPorts();
    // Dan, 2026-12-13: structure while no chunk is en route; later chunks follow its completion.
    composer.register('main',{...ports,capture:()=>capturedSendTarget(true),backgroundStructure:true,
      refine:ports.refine,structure:ports.structure,send:phoneSendDelivery});
    for (const which of Object.keys(ADDED)) composer.register(which,{...ports,capture:()=>captureLaunch(which),
      refine:ports.refine,structure:ports.structure,
      send:async context=>phoneLaunchManager({...context.to,sendId:context.sendId,added:context.text})});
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
    return composer.dispatch({type:'structure',pill:mainPill(),send,...(send ? {to:capturedSendTarget(true)} : {})});
  }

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
  // View's Expand / Contract (setViewExpanded): diagonal arrows, so it never reads as the corner-bracket Maximize.
  const EXPAND='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const CONTRACT='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 10h-6V4M14 10l7-7M4 14h6v6M10 14l-7 7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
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
  async function structureRequest(id, text, signal, binding=null) {
    await globalThis.opcModelDescriptors?.ready?.();
    const resolved=phoneResolved(), p=resolved.provider, apiKey=setting('refine_'+p+'_api_key','').trim(),
      t=binding ? binding.target : state.target;
    if (!resolved.model) throw new Error('Structure pass unavailable: no model and no catalog (/api/app/metadata) · Retry the catalog in Refine setup');
    if (p!=='anthropic' && !apiKey) throw new Error('no Refine key on this phone');
    const omit=noContext() || !t || !engineOf(t);
    const ctx=omit ? null : await refineContext(t,state.selectionRevision,signal,resolved.budget*1024);
    const request=opcStructure.request({ parts:shapedParts(resolved), history:ctx ? ctx.text : '', historyBoundaries:ctx ? historyBoundaries(ctx) : [], draft:text });
    return opcRefineCore.callWithRetry({provider:p,model:resolved.model,apiKey,thinking:resolved.thinking,outputTokens:resolved.outputTokens,
      system:request.system,user:request.user,anthropicUser:request.anthropicUser,routerCache:true,signal});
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
  function haltLine(row,manager) {
    const words=globalThis.opcQuotaHalt; if (!words) return '';
    const live=row?.liveState || (row?.display?.quota_halt ? {quota_halt:row.display.quota_halt} : null);
    const halt=words.active(live,Number.isSafeInteger(row?.generation) ? row.generation : null);
    return halt ? words.line(halt,{manager}) : '';
  }
  function renderHalt(line) {
    const node=$('halt'); if (!node) return;
    if (node.textContent !== line) node.textContent=line;
    node.hidden=!line;
  }
  // One line of chips in Room's selected order, with context gauges and full names on hover.
  // @beacon[
  //   id=opc-pane@phoneRenderList,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Draws exactly Room's selected pills in returned order, reusing chips by recorded session id with local gauges and halt flags. No age filter, name sort or extra selected pill; Programs shares the returned summaries without targeting or draft changes.,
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
      button.dataset.backend=engineOf(row) || 'not recorded';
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
  }
  // @beacon[
  //   id=opc-pane@phoneRenderTarget,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Show a non-primary Send target on the existing Refine setup toggle, with the full label on hover. The draft-row target chip displays the selected Manager outside Chat or while viewing another session; its tooltip keeps the exact Send target, Refine Manager and recorded engine size. Tap goes to Chat or leaves the viewer; display only.,
  // ]
  function renderTarget() {
    renderOlder();
    const target=sendTargetValue(), label=sendTargetLabel(), setup=$('setup-toggle');
    if (setup) {
      text(setup,'Refine setup'+(target === 'role:primary' ? '' : ' · '+label));
      setup.title='Refine setup · Send to '+label;
    }
    const chip=$('target'); if (!chip) return;
    const row=!state.selected ? null : state.managers.find(t=>mid(t) === state.selected) || (state.target && mid(state.target) === state.selected ? state.target : null);
    chip.hidden=!row || (state.view === 'chat' && !state.viewing);
    if (chip.hidden) return;
    if (!chip.firstChild) {
      const index=element('span',undefined,'m-index'); index.setAttribute('aria-hidden','true');
      chip.append(element('span',undefined,'m-dot'),index,element('span',undefined,'m-halt-flag'),element('span',undefined,'m-name'));
    }
    markManager(chip,row);
    const name=row.title || mid(row), back=state.view === 'chat', recorded=chipContext(row)?.recorded;
    chip.title='Send → '+sendTargetLabel()+' · Refine context: '+name+
      (recorded ? ' · recorded engine size '+recorded.toLocaleString('en-US') : '')+
      ' · tap: '+(back ? 'show its conversation' : 'Chat');
    chip.setAttribute('aria-label',chip.title);
  }
  // Can the composer's Send reach this Manager: any listed Room session (open, or a recorded older/closed session id).
  function takesSend(t) { return !!t && typeof mid(t) === 'string' && !!mid(t); }
  // @beacon[
  //   id=opc-pane@phoneOlderView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The older-Manager banner's read-only facts follow the selected Send target rather than Read view. The current Manager is the strip's first in Programs order; pending Send Refine or selection offers nothing; otherwise only the unsent draft or navigation is offered and delivered-message text is never read.,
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
  // A chip's context share from the live Room row's own formatter-projected context figure: {tokens,percent,recorded} or null. Never a fetch.
  function chipContext(row) {
    const c=row?.context;
    if (!c || c.state !== 'measured' || !Number.isSafeInteger(c.occupancy_tokens) || c.occupancy_tokens < 0) return null;
    const window=Number.isSafeInteger(c.window_tokens) && c.window_tokens > 0 ? c.window_tokens : null;
    const recorded=Number.isSafeInteger(c.recorded_window_tokens) && c.recorded_window_tokens > 0 ? c.recorded_window_tokens : null;
    return {tokens:c.occupancy_tokens,percent:window ? Math.min(100,100*c.occupancy_tokens/window) : null,recorded:recorded !== null && recorded !== window ? recorded : null};
  }
  // Claude chips use their actual generation's login, never the new-work default's quota. GPT retains its plan reading.
  // The weekly window is 0 below QUOTA_SHADE_FROM % used, rising smoothly to 1 at QUOTA_SHADE_FULL %.
  const QUOTA_SHADE_FROM=65, QUOTA_SHADE_FULL=95;
  // @beacon[
  //   id=opc-pane@phoneQuotaShade,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Display-only weekly quota shading reads the generation Claude registry id or active ChatGPT registry id from the default usage reply. Weekly identity uses saved typed columns or the live window description; percent_used stays visible after reset. No account-controller cache or per-chip read.,
  // ]
  function quotaShade(row) {
    const provider=row?.model && typeof row.model === 'object' ? row.model.providerID : row?.providerID;
    const engine=engineOf(row);
    const family=engine === 'opencode' ? (provider === 'openai' ? 'chatgpt' : null) : engine === 'claude' ? 'claude' : null;
    if (!family) return null;
    const label=row?.account?.label;
    const id=family === 'claude' ? (label ? 'claude:'+label : null) : state.usage?.providers?.find(p=>p.provider === 'chatgpt')?.active;
    const reading=id && state.usage?.accounts?.find(r=>r.id === id);
    const current=reading?.status === 'ok' ? reading : reading?.saved;
    if (!current) return null;
    const windows=current.windows || [];
    const level=w => {
      if (!w || !Number.isFinite(w.percent_used)) return null;
      return Math.max(0,Math.min(1,(w.percent_used-QUOTA_SHADE_FROM)/(QUOTA_SHADE_FULL-QUOTA_SHADE_FROM)));
    };
    const window=windows.find(w=>{const raw=w.raw?.window || w;return (w.budget_period_kind === 'weekly' && w.rollup_kind === 'general') ||
      raw.kind === 'weekly_all' || raw.kind === 'seven_day' || (raw.kind === 'weekly' && raw.scope !== 'model');});
    const weekly=level(window);
    const clock=reading.status === 'ok' ? reading.observed_at : window?.observed_at ?? window?.last_sampled_at;
    const history=(reading.status === 'ok' ? '' : 'saved · '+(Number.isFinite(window?.observed_at) ? 'read ' : 'sampled ')+
      (Number.isFinite(clock) ? new Date(clock*1000).toLocaleString() : 'time not known')+
      (Number.isFinite(window?.resets_at) && window.resets_at <= Date.now()/1000 ? ' before the reset; has not been read since' : ''))+
      (state.usage?.saved_error ? ' · saved readings unavailable: '+state.usage.saved_error : '');
    return weekly === null ? null : {family,weekly,history};
  }
  // @beacon[
  //   id=opc-pane@phoneMarkManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Manager chip context gauge index weekly quota shading name and halt with its actual generation login on hover; never infer login from the new-work default. A distinct recorded_window_tokens is labelled recorded engine size in the chip title against the window_tokens denominator; existing open/closed context and quota shading remain display only.,
  // ]
  function markManager(button,row) {
    const engine=engineOf(row), opencode=engine === 'opencode';
    const life=engine || 'engine not recorded', name=row.title || mid(row);
    const halt=haltLine(row,true);
    const open=openManager(row), context=chipContext(row), percent=context?.percent ?? null;
    const statusWord=open ? (row.turnLive === true ? 'working' : row.turnLive === false ? 'idle' : 'open · activity unknown') :
      row.state === 'closed' ? (row.resumable === true || row.canReceiveNow?.resume === true ? 'closed · resumable' : 'closed') :
      (row.state || 'state not recorded');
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
    button.title=(halt ? halt+'\n' : '')+name+' · '+words+' · '+engineLabel(engine)+
      (context?.recorded ? ' · recorded engine size '+context.recorded.toLocaleString('en-US') : '')+
      ' · press and hold: model and thinking';
    if(row.account?.label)button.title+=' · actual login '+row.account.label+(row.account.identity?.email?' ('+row.account.identity.email+')':'');
    if (shade?.history) button.title+=' · '+shade.history;
    void opencode;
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
    const v=state.viewing, working=typeof v.turnLive === 'boolean' ? v.turnLive : null;
    $('title').textContent=v.title; $('state').dataset.busy=String(working === true);
    const engine=engineOf(v);
    // The chip is narrow on a phone; the state line carries the whole name.
    $('state').textContent='Read-only · '+v.label+': '+v.title+(v.backend === 'history' ? ' · 📦 archived' : v.state === 'closed' ? ' · closed' : working === true ? ' · Working' : working === false ? ' · idle' : ' · activity unknown')+
      (engine ? ' · '+engineLabel(engine) : '')+(v.model ? ' · '+formatModelLabel(v.model,engine) : '');
    renderHalt(haltLine(v,v.label === 'Manager'));
  }
  function renderState() {
    renderInterrupt(); renderTarget();
    if (state.viewing) { renderViewerState(); $('read-status').textContent=''; renderComposerSend(); return; }
    const t=state.target, engine=engineOf(t), working=t ? (t.turnLive === true ? true : t.turnLive === false ? false : null) : null;
    $('title').textContent=t?.title || (state.selected ? 'Manager unavailable' : 'Choose a Manager');
    $('state').dataset.busy=String(working === true);
    const parts=!t ? [] : [
      engineLabel(engine),
      t.purgeState === 'purged' ? 'deleted' :
        (t.liveState === 'stopped' || t.state === 'closed') ? 'stopped' :
        (t.liveState === 'running' || t.state === 'open') ? (working === true ? 'Working' : working === false ? 'idle' : 'activity unknown') :
        (t.state || 'state not recorded'),
      t.process ? 'process '+t.process : null,
      Number.isSafeInteger(t.generation) ? 'generation '+t.generation : null,
      t.model ? formatModelLabel(t.model,engine) : null,
    ].filter(Boolean);
    $('state').textContent=!t ? (state.selected ? 'Manager unavailable' : 'Tap a Manager to read it') : parts.join(' · ');
    renderHalt(t ? haltLine(t,true) : '');
    const chip=t && $('managers').querySelector('[data-execution-id="'+mid(t)+'"]');
    const listed=chip && state.managers.find(row=>mid(row) === mid(t)); if (listed) markManager(chip,listed);
    text($('read-status'), state.roomSessionError ? 'Room session read failed: '+state.roomSessionError : '');
    renderComposerSend();
  }

  // ---- Room session rows, the live selected Manager, and direct-mounted V2 canonical identity ----
  // A fresh GET /api/v2/managers row mapped as it stands: the runtime is the row's own recorded engine, its
  // context is the row's recorded measurement, and nothing is merged from an older RAM copy.
  function managerRow(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const id=typeof raw.id === 'string' ? raw.id.trim() : ''; if (!id) return null;
    const engine=engineOf(raw);
    const display=raw.display && typeof raw.display === 'object' ? raw.display : null;
    const title=String(raw.display_name ?? raw.title ?? raw.tenure_title ?? raw.manager_session ?? id);
    const sessionLabel=typeof raw.tenure_title === 'string' && raw.tenure_title ? raw.tenure_title
      : typeof raw.title === 'string' && raw.title ? raw.title : null;
    const createdAt=createdMs(raw);
    const updatedAt=Number.isFinite(raw.recency) ? epochMs(raw.recency) : createdAt;
    const c=raw.context && typeof raw.context === 'object' ? raw.context : null;
    const measured=c && c.state === 'measured' && Number.isSafeInteger(c.occupancy_tokens) && c.occupancy_tokens >= 0;
    const context=c ? {
      state:c.state || 'unknown',
      occupancy_tokens:measured ? c.occupancy_tokens : null,
      window_tokens:measured && Number.isSafeInteger(c.window_tokens) && c.window_tokens > 0 ? c.window_tokens : null,
      recorded_window_tokens:measured && Number.isSafeInteger(c.recorded_window_tokens) && c.recorded_window_tokens > 0 ? c.recorded_window_tokens : null,
      measured_at:c.measured_at ?? null,
      model:c.model || null,
      reason:c.reason ?? null,
    } : null;
    const model=context?.model || (display && typeof display.actual_model === 'string' && display.actual_model ? display.actual_model : null) || null;
    return {
      source:'room', id, engine,
      title, sessionLabel, managerSession:raw.manager_session || null,
      seat:typeof raw.seat === 'string' && raw.seat ? raw.seat : null,
      holdsSeat:typeof raw.holds_seat === 'boolean' ? raw.holds_seat : null,
      isPrimary:raw.is_primary === true,
      liveState:typeof raw.live_state === 'string' && raw.live_state ? raw.live_state : null,
      endedByAct:typeof raw.ended_by_act === 'boolean' ? raw.ended_by_act : null,
      purgeState:typeof raw.purge_state === 'string' && raw.purge_state ? raw.purge_state : null,
      state:typeof raw.state === 'string' && raw.state ? raw.state : null,
      generation:Number.isSafeInteger(raw.generation) ? raw.generation : null,
      turnLive:typeof raw.turn_live === 'boolean' ? raw.turn_live : null,
      shows:raw.shows ?? null, process:raw.process ?? null,
      resumable:raw.resumable === true, canReceiveNow:raw.can_receive_now ?? null,
      context, model, account:raw.account && typeof raw.account === 'object' ? raw.account : null,
      createdAt, updatedAt, display,
    };
  }
  // A fresh GET /api/v2/sessions/<sid> session object mapped directly from Room facts (seat, holds_seat, is_primary with honest null absence on archived rows; zero seat-string primary inference).
  function sessionTarget(meta) {
    if (!meta || typeof meta !== 'object') return null;
    const id=typeof meta.id === 'string' && meta.id ? meta.id : null; if (!id) return null;
    const engine=engineOf(meta);
    const c=meta.context && typeof meta.context === 'object' ? meta.context : null;
    const measured=c && c.state === 'measured' && Number.isSafeInteger(c.occupancy_tokens) && c.occupancy_tokens >= 0;
    const context=c ? {
      state:c.state || 'unknown',
      occupancy_tokens:measured ? c.occupancy_tokens : null,
      window_tokens:measured && Number.isSafeInteger(c.window_tokens) && c.window_tokens > 0 ? c.window_tokens : null,
      recorded_window_tokens:measured && Number.isSafeInteger(c.recorded_window_tokens) && c.recorded_window_tokens > 0 ? c.recorded_window_tokens : null,
      measured_at:c.measured_at ?? null,
      model:c.model || null,
      reason:c.reason ?? null,
    } : null;
    const title=String(meta.display_name || meta.title || meta.label || id);
    const sessionLabel=typeof meta.label === 'string' && meta.label ? meta.label : typeof meta.title === 'string' && meta.title ? meta.title : null;
    return {
      source:'room', id, engine,
      title, sessionLabel, managerSession:meta.manager_session || meta.marks?.manager_session || null,
      role:meta.role || null,
      seat:typeof meta.seat === 'string' && meta.seat ? meta.seat : null,
      holdsSeat:typeof meta.holds_seat === 'boolean' ? meta.holds_seat : null,
      isPrimary:typeof meta.is_primary === 'boolean' ? meta.is_primary : null,
      archived:meta.copy === 'historical' || meta.archived === true,
      liveState:typeof meta.live_state === 'string' && meta.live_state ? meta.live_state : null,
      endedByAct:typeof meta.ended_by_act === 'boolean' ? meta.ended_by_act : null,
      purgeState:typeof meta.purge_state === 'string' && meta.purge_state ? meta.purge_state : null,
      state:typeof meta.state === 'string' && meta.state ? meta.state : null,
      generation:Number.isSafeInteger(meta.generation) ? meta.generation : null,
      turnLive:typeof meta.turn_live === 'boolean' ? meta.turn_live : null,
      turn:meta.turn ?? null, process:meta.process ?? null, shows:meta.shows ?? null,
      context, model:meta.model || context?.model || null, requestedModel:meta.requested_model || null,
      isManager:meta.is_manager === true || meta.role === 'manager' || meta.role === 'manager_sub',
      account:null, display:null,
    };
  }
  function bindManager(row) {
    if (!row) return;
    state.target={...row, scope:'main'};
    if (!state.viewing) syncV2ActiveSession();
    ensureSendTargetOptions();
    renderState();
  }
  // @beacon[
  //   id=opc-pane@phoneRefreshRoomState,
  //   slice_labels=opc-pane,opc-v2,
  //   kind=ast,
  //   comment=Read live GET /api/v2/sessions/<sid> (cache no-store), map via sessionTarget, and bind into state.target when still selected (surfacing errors visibly); fresh Room isPrimary and holdsSeat win unconditionally over older listed manager rows while keeping display-label fallbacks.,
  // ]
  async function refreshRoomState(sid=null) {
    const id=sid || state.selected || (state.target ? mid(state.target) : null);
    if (!id) return;
    let fresh;
    try {
      const data=await apiJson('/api/v2/sessions/'+encodeURIComponent(id));
      if (!data.session || typeof data.session !== 'object') throw new Error('session reply has no session object');
      fresh=sessionTarget(data.session);
      if (!fresh) throw new Error('session reply named no session id');
      if (fresh.id !== id) throw new Error('session reply named another session ('+fresh.id+')');
    } catch (e) {
      if (state.selected === id) {
        state.roomSessionError=e.message;
        if (state.target && mid(state.target) === id) {
          state.target={...state.target, roomError:e.message};
          renderState();
        }
      }
      notice('Room session read failed: '+e.message, true, 'read-status');
      return;
    }
    if (state.selected !== id) return;
    state.roomSession=fresh; state.roomSessionError=null;
    const listed=state.managers.find(r=>mid(r) === id);
    const merged={...fresh};
    if (listed) {
      merged.title=listed.title || fresh.title; merged.sessionLabel=listed.sessionLabel || fresh.sessionLabel;
      merged.managerSession=listed.managerSession || fresh.managerSession;
    }
    bindManager(merged);
    renderList();
  }
  async function bindSelectedSession(sid) {
    if (!sid || state.selected !== sid) return;
    try {
      const data=await apiJson('/api/v2/sessions/'+encodeURIComponent(sid));
      if (!data.session || data.session.id !== sid) throw new Error('session reply named another session');
      const target=sessionTarget(data.session); if (!target) throw new Error('session reply named no session id');
      if (state.selected !== sid) return;
      state.roomSession=target; state.roomSessionError=null;
      bindManager(target);
      notice('Selected Manager is not listed among open Managers; showing its recorded Room session.', false, 'list-status');
    } catch (e) {
      if (state.selected !== sid) return;
      state.target=null; state.roomSessionError=e.message;
      renderState();
      notice('Selected Manager is unavailable: '+e.message, true, 'list-status');
    }
  }
  // @beacon[
  //   id=opc-pane@phoneSelectManager,
  //   slice_labels=opc-pane,opc-v2-toggle,
  //   kind=ast,
  //   comment=Selects a Manager chip synchronously: leaves any read-only viewer, persists the selection and draft, switches direct-mounted V2 Conversation and Rounds to that session id, binds the row as state.target (calling ensureSendTargetOptions to default current primary to role:primary and open former primary/sub-session to exact session:<sid>), and reads its live Room session once via refreshRoomState (no timer, no retry).,
  // ]
  async function selectManager(executionId) {
    const row=state.managers.find(t=>mid(t) === executionId); if (!row) return;
    if (state.viewing && executionId === state.selected) return leaveViewer();
    state.viewing=null;
    state.selected=executionId;
    state.selectedLookup=null;
    state.selectionRevision=(state.selectionRevision || 0)+1;
    state.selectionEpoch=(state.selectionEpoch || 0)+1;
    state.selectionMarker=crypto.randomUUID();
    try { write(KEYS.target,executionId); write(KEYS.selectionEpoch,String(state.selectionEpoch)); write(KEYS.selectionMarker,state.selectionMarker); saveDraft(); }
    catch (e) { notice('Selection/draft only on this page: '+e.message,true); }
    bindManager(row);
    renderList();
    $('managers').querySelector('[aria-pressed="true"]')?.scrollIntoView?.({block:'nearest',inline:'nearest'});
    await refreshRoomState(executionId);
  }
  // @beacon[
  //   id=opc-pane@phoneLoadManagers,
  //   slice_labels=opc-pane,opc-v2,opc-v2-toggle,
  //   kind=ast,
  //   comment=Loads Room's selected pills in returned order through GET /api/v2/managers, preserving seat facts and exact-id lookup of an unlisted selection without inserting it as a pill. Fresh listed facts win over older roomSession data; errors are visible and drafts stay untouched.,
  // ]
  async function phoneLoadManagers() {
    if (state.listBusy) return;
    state.listBusy=true;
    try {
      let data;
      try { data=await apiJson('/api/v2/managers'); }
      catch (e) {
        state.managersError=e.message;
        notice('Managers read failed: '+e.message, true, 'list-status');
        return;
      }
      if (!Array.isArray(data.managers)) throw new Error('/api/v2/managers reply has no managers array');
      state.managersError=null;
      const rows=[];
      for (const raw of data.managers) { const mapped=managerRow(raw); if (mapped) rows.push(mapped); }
      state.managers=rows;
      renderList();
      if (state.selected) {
        const row=state.managers.find(r=>mid(r) === state.selected);
        if (row) {
          state.selectedLookup=null;
          const merged=state.roomSession && state.roomSession.id === row.id
            ? {...row,...state.roomSession,isPrimary:row.isPrimary,holdsSeat:row.holdsSeat,seat:row.seat ?? state.roomSession.seat,state:row.state ?? state.roomSession.state}
            : row;
          bindManager(merged);
        } else if (state.selectedLookup !== state.selected) {
          state.selectedLookup=state.selected;
          await bindSelectedSession(state.selected);
        }
      }
      notice(state.managers.length ? '' : 'No Managers found.', false, 'list-status');
    } catch (e) {
      state.managersError=e.message;
      notice('Managers read failed: '+e.message, true, 'list-status');
    } finally { state.listBusy=false; }
  }
  // Wake-time resilience: visibilitychange (visible) and online refresh the live Room state once, never retrying by itself.
  async function refreshAfterWake() {
    state.nextList=0;
    await phoneLoadManagers();
    if (state.selected) await refreshRoomState(state.selected);
    v2ConvCtrl?.refresh?.(true);
    if (state.view === 'programs') v2ProgramsCtrl?.refresh?.(true);
  }
  function v2CanonicalId(rowOrId) {
    if (!rowOrId) return null;
    if (typeof rowOrId === 'string') { const s=rowOrId.trim(); return s || null; }
    if (typeof rowOrId !== 'object') return null;
    if (rowOrId.backend === 'history' && typeof rowOrId.key === 'string' && rowOrId.key) return rowOrId.key;
    const id=rowOrId.id || rowOrId.sessionRef || rowOrId.executionId || null;
    return typeof id === 'string' && id.trim() ? id.trim() : null;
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
    v2ProgramsCtrl?.setActiveSession?.(sid);
    updatePhoneRoundsPill();
  }
  // The Programs view's open-session message, checked field by field before it addresses anything. The engine is
  // the descriptor's own explicit backend/engine field; nothing is inferred from an id.
  function viewerSession(d) {
    const s=d?.session, str=(v,max=4096)=>typeof v === 'string' && !!v && v.length <= max, opt=k=>str(s[k]) ? s[k] : null;
    if (d?.type !== 'open-session' || d.schemaVersion !== 1 || !s || typeof s !== 'object') return null;
    const title=str(s.title,400) ? s.title : null, label=str(s.label,40) ? s.label : null;
    const program=/^[A-Z0-9]{6}$/.test(s.program || '') ? s.program : null;
    const facts={};
    for (const [name,max] of [['role',40],['displayRole',40],['roleSource',80],['ocRole',40],['kind',40]]) {
      if (str(s[name],max)) facts[name]=s[name];
    }
    if (s.archivedBackend === 'opencode' || s.archivedBackend === 'claude' || s.archivedBackend === 'antigravity') facts.archivedBackend=s.archivedBackend;
    if (s.backend === 'opencode') {
      const id=opt('id') || opt('sessionRef');
      return id ? {backend:'opencode',engine:'opencode',id,sessionRef:id,scopeRef:'main',title:title || id,label:label || 'OpenCode',program,...facts} : null;
    }
    if (s.backend === 'history') return opt('key') ?
      {backend:'history',key:s.key,sessionRef:opt('sessionRef') || s.key,scopeRef:opt('scopeRef') || 'main',title:title || s.key,label:label || 'History',program,...facts} : null;
    if (s.backend !== 'claude' && s.backend !== 'antigravity') return null;
    const execId=opt('executionId'), uid=opt('uuid'), id=opt('id') || opt('sessionRef') || execId;
    if (!execId && !uid && !id) return null;
    return {backend:s.backend,engine:s.backend,id,sessionRef:opt('sessionRef') || id,scopeRef:opt('scopeRef') || 'main',executionId:execId,uuid:uid,
      title:title || 'Session '+String(uid || execId || id).slice(0,8),label:label || 'Session',program,...facts};
  }
  function recordedManager(s) {
    if (!s || typeof s !== 'object') return false;
    return s.role === 'Manager' || s.role === 'manager' || s.kind === 'manager' || s.manager === true || s.isManager === true;
  }
  function managerChat() { return recordedManager(state.viewing || state.target || null); }
  async function loadViewerSession(sid) {
    try {
      const data=await apiJson('/api/v2/sessions/'+encodeURIComponent(sid));
      if (!data.session || data.session.id !== sid) throw new Error('session reply named another session');
      const fresh=sessionTarget(data.session); if (!fresh) throw new Error('session reply named no session id');
      if (!state.viewing || v2CanonicalId(state.viewing) !== sid) return;
      Object.assign(state.viewing,{title:fresh.title || state.viewing.title,label:state.viewing.label || 'Session',engine:fresh.engine,model:fresh.model,
        turnLive:fresh.turnLive,state:fresh.state,liveState:fresh.liveState,endedByAct:fresh.endedByAct,purgeState:fresh.purgeState,generation:fresh.generation,process:fresh.process});
      renderList(); renderState();
    } catch (e) {
      if (!state.viewing || v2CanonicalId(state.viewing) !== sid) return;
      notice('Viewed session read failed: '+e.message, true, 'read-status');
    }
  }
  // @beacon[
  //   id=opc-pane@phoneOpenSession,
  //   slice_labels=opc-pane,opc-v2-toggle,
  //   kind=ast,
  //   comment=Opens a Programs or Running session descriptor read-only into the direct-mounted V2 Conversation while leaving the selected Manager, draft, Refine, and Send untouched. Tapping the already-selected Manager leaves the viewer; an unlisted session reads its Room session row once for its title and recorded engine,
  // ]
  function phoneOpenSession(message, {readOnly=false}={}) {
    let s=viewerSession(message); if (!s) return;
    const sid=v2CanonicalId(s);
    const manager=readOnly ? null : state.managers.find(t=>mid(t) === sid);
    showPhoneView('chat');
    if (manager) {
      if (mid(manager) === state.selected) { if (state.viewing) void leaveViewer(); return; }
      s={...manager,backend:engineOf(manager),sessionRef:mid(manager),scopeRef:'main',title:manager.title || mid(manager),label:'Manager',role:'Manager',program:knownProgram(manager)};
    }
    state.viewing=s;
    renderList(); renderState(); syncV2ActiveSession();
    $('managers').querySelector('.m-viewer')?.scrollIntoView?.({block:'nearest',inline:'nearest'});
    if (!manager && sid) void loadViewerSession(sid);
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
    state.viewing={id:canonical,sessionRef:canonical,scopeRef:'main',title:listed?.title || canonical,
      label:listed ? 'Manager' : 'Session',role:listed ? 'Manager' : null,engine:listed ? engineOf(listed) : null};
    renderList(); renderState(); syncV2ActiveSession();
    if (!listed) void loadViewerSession(canonical);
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
  async function phoneProgramPosition(handle) {
    const st=v2ProgramsCtrl?.getState?.();
    if (!st || !Array.isArray(st.programs) || !handle) return null;
    const hit=st.programs.find(p=>p.handle === handle || p.handle === `[ap:${handle}]`);
    return hit ? {program:hit.handle,name:hit.name,status:hit.status,sessions:hit.sessions || []} : null;
  }
  // @beacon[
  //   id=opc-pane@phoneRevealSession,
  //   slice_labels=opc-pane,opc-v2-programs,
  //   kind=ast,
  //   comment=View's root widget: a line tapped (not its handle) shows that session or program in the direct-mounted V2 Programs tab (zero iframe); View stays as it was for the way back.,
  // ]
  async function phoneRevealSession(key) {
    showPhoneView('programs');
    return !!v2ProgramsCtrl?.revealSession?.(key);
  }
  // Conversation turn provenance when a Workflowy handle is tapped inside the direct-mounted V2 Conversation.
  function turnAt(node) {
    const article=node?.closest?.('article.v2-turn'); if (!article) return null;
    const seq=Number(article.dataset.seq); if (!Number.isSafeInteger(seq)) return null;
    const sid=activeV2SessionId(); if (!sid) return null;
    const v=state.viewing, manager=!v && state.managers.find(t=>mid(t) === state.selected);
    const session=v ? {kind:'viewer',title:v.title,label:v.label,descriptor:{backend:v.backend,engine:engineOf(v),id:v.sessionRef || mid(v),sessionRef:v.sessionRef || mid(v),scopeRef:v.scopeRef || 'main',title:v.title,label:v.label}} :
      manager ? {kind:'manager',id:mid(manager),engine:engineOf(manager),title:manager.title || mid(manager),label:'Manager'} : null;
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
    const rawId=turn.sessionId || s?.id || s?.sessionRef || s?.descriptor?.id || s?.descriptor?.sessionRef || activeV2SessionId();
    const canonical=v2CanonicalId(rawId);
    if (!canonical) { notice('That conversation cannot be opened from here.',true,'read-status'); return false; }
    if (canonical !== activeV2SessionId()) selectManagerOrViewFromV2(canonical,{keepComposerTarget:true});
    const seq=Number.isSafeInteger(turn.seq) ? turn.seq : null;
    const subject=typeof turn.subject === 'string' && turn.subject ? turn.subject : null;
    if (v2ConvCtrl) {
      v2ConvCtrl.jumpToTurn({sessionId:canonical,subject,seq});
      thumbStrip?.reading?.();
      return true;
    }
    notice('Manager App V2 unavailable: the conversation module is not mounted.',true,'read-status');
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
  function conversationKey() { return activeV2SessionId(); }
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
  //   comment=Inline expandable <details> tool-card inspector for phone /m direct-mounted V2 Conversation: fetches GET /api/v2/sessions/<id>/tools/<call_id> strictly on tap, refreshes <summary> from server-returned tool.name, surfaces available: false cleanly, formats Input/Output via display-only opcToolReading.prettyJSON while keeping unmodified raw Copy, and provides calm 503/unavailable error recovery.,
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
        if (typeof callData.name === 'string' && callData.name.trim()) {
          text(sum, callData.name + ' · details');
        }
        body.replaceChildren();
        const bar=element('div',undefined,'v2-phone-tool-bar');
        const st=element('span',callData.status || tool.status || 'stored','v2-phone-tool-status');
        const refreshBtn=element('button','Refresh','v2-mini'); refreshBtn.type='button';
        refreshBtn.addEventListener('click',e=>{ e.preventDefault(); e.stopPropagation(); void load(); });
        bar.append(st,refreshBtn);
        body.append(bar);
        if (callData.available === false) {
          body.append(element('div', callData.reason || 'Native tool body unavailable.', 'v2-phone-tool-error'));
          return;
        }
        for (const [label,rawVal] of [['Input',callData.input ?? callData.arguments ?? null],['Output',callData.output ?? callData.result ?? null]]) {
          const rawText=rawVal === null || rawVal === undefined ? ''
            : typeof rawVal === 'string' ? rawVal
            : (()=>{ try { return JSON.stringify(rawVal,null,2); } catch (_) { return String(rawVal); } })();
          const displayText=rawText
            ? (globalThis.opcToolReading?.prettyJSON?.(rawText, 8 * 1024 * 1024)?.text ?? rawText)
            : '';
          const hdr=element('div',undefined,'v2-phone-tool-io-head');
          const lbl=element('span',label+(rawText ? ' · '+rawText.length+' chars' : ' · empty'),'v2-phone-tool-io-label');
          const copyBtn=copyButton('Copy',()=>rawText,'Copy tool '+label.toLowerCase());
          copyBtn.disabled=!rawText;
          hdr.append(lbl,copyBtn);
          const pre=element('pre',displayText || '(empty)','v2-phone-tool-io');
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
  //   comment=Bridges V2 Conversation and Rounds 📝/✎ clicks onto the phone's shared opcNoteEditor with the API-supplied core item_key (preserving dictation, Refine, Refine-and-Save, and C8 base/merge/displaced semantics — omitting expected_version when base is supplied, sending action set on base clear, and surfacing merged/displaced via afterSave) persisting through v2MarksClient.postMark.,
  // ]
  function phoneV2EditNote(item) {
    const editor=globalThis.opcNoteEditor;
    if (!editor || !item?.subject || !v2MarksClient) return false;
    const itemKey=item.item_key;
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
  //   comment=Opens Reply only with the clicked response's core item_key, known archive/title projection, and recorded message sender/sender_label from V2 turns. Absent or unknown source metadata cannot open an unarchived Reply; no shell fallback, prefix parsing, or browser-made reference.,
  // ]
  function phoneV2Reply(turn) {
    const rv=globalThis.opcReply;
    if (!rv || !turn?.subject) return false;
    const itemKey=turn.item_key;
    if (!itemKey) return false;
    if (typeof turn.reply_source?.archived !== 'boolean') return false;
    return rv.open({
      star:{key:itemKey},
      archived:turn.reply_source.archived,
      who:turn.role === 'user' ? 'user' : 'assistant',
      speaker:turn.role === 'user' ? 'You' : 'Assistant',
      ...(typeof turn.sender === 'string' ? {sender:turn.sender} : {}),
      ...(typeof turn.sender_label === 'string' ? {senderLabel:turn.sender_label} : {}),
      time:turn.ts ? new Date(turn.ts).toISOString() : null,
      title:turn.reply_source.title,
      text:turn.text || turn.excerpt || '',
    });
  }

  function phoneReadAloudSettings() {
    const r = phoneResolved();
    return { provider: r.provider, model: r.model,
      apiKey: (setting('refine_' + r.provider + '_api_key', '') || '').trim(),
      thinking: r.thinking, historyMode: r.historyMode, budgetKb: r.budget };
  }
  function phoneV2JumpTurnIfShowing({sessionId,subject,seq}={}) {
    const canonical=v2CanonicalId(sessionId);
    if (!canonical || canonical !== activeV2SessionId()) return;
    v2ConvCtrl?.jumpToTurn?.({sessionId:canonical,subject:subject || null,seq:typeof seq === 'number' ? seq : null});
    thumbStrip?.reading?.();
  }
  // @beacon[
  //   id=opc-pane@phoneV2ReadAloud,
  //   slice_labels=opc-pane,opc-v2,opc-v2-conversation,opc-read-aloud,
  //   kind=ast,
  //   comment=Thin phone V2 host adapter delegating Conversation, thinking-block, Rounds and Starred clicks to shared opcReadAloud.openV2Turn with immutable opcV2Rounds playlists (buildRoundsPlaylist / buildItemsPlaylist over pure buildV2TurnSpec), canonical conversationKey, unified {session} context, explicit sourceKind, full-text loadText, and phoneReadAloudSettings.,
  // ]
  function phoneV2ReadAloud(turnOrItem, opts = {}) {
    const owner = globalThis.opcReadAloud;
    if (!owner?.openV2Turn || !turnOrItem) return false;
    const activeSid = activeV2SessionId();
    const capturedSid = String(turnOrItem.session_id || opts.sessionId || activeSid || '').trim();
    const lookupEngine = sid => (state.target && mid(state.target) === sid ? engineOf(state.target)
      : state.viewing && v2CanonicalId(state.viewing) === sid ? engineOf(state.viewing) : null);
    const lookupTitle = (it, sid) => (state.viewing && v2CanonicalId(state.viewing) === sid ? state.viewing.title
      : state.target && mid(state.target) === sid ? state.target.title
      : it?.session_name || state.viewing?.title || state.target?.title || 'Manager');
    const capturedEngine = lookupEngine(capturedSid);
    const capturedTitle = lookupTitle(turnOrItem, capturedSid);
    const host = {
      doc: document,
      marksClient: v2MarksClient,
      activeSessionId: activeSid,
      engineFor: sid => (sid === capturedSid && capturedEngine) || lookupEngine(sid),
      titleFor: (it, sid) => it?.session_name || (sid === capturedSid && capturedTitle) || lookupTitle(it, sid),
      settings: phoneReadAloudSettings,
    };
    const buildTurnSpec = (item, extraOpts = {}) => owner.buildV2TurnSpec(item, host, extraOpts);
    let playlist = opts.playlist !== undefined ? opts.playlist : null;
    if (playlist === null && opts.playlist !== null && opts.playlistSpec && globalThis.opcV2Rounds) {
      const ps = opts.playlistSpec;
      if (ps.kind === 'rounds' && typeof globalThis.opcV2Rounds.buildRoundsPlaylist === 'function') {
        playlist = globalThis.opcV2Rounds.buildRoundsPlaylist({
          marksClient: v2MarksClient,
          sessionId: ps.sessionId || capturedSid,
          currentSubject: ps.currentSubject || turnOrItem.subject,
          initialItems: ps.initialItems,
          onJumpTurn: typeof phoneV2JumpTurnIfShowing === 'function' ? phoneV2JumpTurnIfShowing : null,
          buildTurnSpec,
        });
      } else if (ps.kind === 'items' && typeof globalThis.opcV2Rounds.buildItemsPlaylist === 'function') {
        playlist = globalThis.opcV2Rounds.buildItemsPlaylist({
          marksClient: v2MarksClient,
          entries: ps.entries,
          currentSubject: ps.currentSubject || turnOrItem.subject,
          buildTurnSpec,
        });
      }
    }
    const openOpts = playlist ? { ...opts, playlist } : opts;
    try { return owner.openV2Turn(turnOrItem, host, openOpts); }
    catch (e) { if (e?.reason === 'engine_not_known') { notice(e.message, true); return false; } throw e; }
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
  //   slice_labels=opc-pane,opc-v2,opc-v2-toggle,opc-v2-programs,opc-v2-conversation,opc-v2-rounds,
  //   kind=ast,
  //   comment=Direct-mounts shared V2 Programs into #m-programs-host, Conversation into #m-messages (showManagersDropdown:false, zero iframes), and unified Rounds+Starred into #m-rounds-host sharing one opcV2Marks client, wires wireThumbStrip beforePatch/afterPatch + viewport attachment and phone callbacks. Missing V2 modules load once from the same published snapshot (/src/companion/<commit>/v2/... when the page carries its companion-commit meta, else /v2/...); a load or mount failure is surfaced visibly in the hosts with no timer, retry loop, health poll or browser cache.,
  // ]
  function wirePhoneV2Direct() {
    const convHost=$('messages'), roundsHost=$('rounds-host'), programsHost=$('programs-host');
    const showBootUnavailable=(msg)=>{
      const textMsg=msg || 'Manager App V2 unavailable';
      for (const host of [convHost,roundsHost,programsHost]) {
        if (!host) continue;
        let box=host.querySelector('.v2-boot-unavail');
        if (!box) { box=element('div',textMsg,'v2-boot-unavail'); box.setAttribute('role','status'); host.replaceChildren(box); }
        else text(box,textMsg);
      }
    };
    const loadScript=(src)=>new Promise((resolve,reject)=>{
      const s=document.createElement('script');
      s.src=src;
      s.onload=()=>resolve();
      s.onerror=()=>reject(new Error('Failed to load '+src));
      (document.head || document.body || document.documentElement).append(s);
    });
    const companionCommit=()=>{
      const meta=document.querySelector?.('meta[name="opc-companion-commit"]');
      const value=meta && typeof meta.content === 'string' ? meta.content.trim() : '';
      return /^[0-9a-f]{40}$/.test(value) ? value : null;
    };
    const v2AssetUrl=(rel)=>{
      const commit=companionCommit();
      return commit ? '/src/companion/'+commit+'/'+rel : '/'+rel;
    };
    const missingV2=()=>{
      const out=[];
      if (typeof globalThis.v2RenderMarkdown !== 'function') out.push('v2/markdown.js');
      if (!globalThis.opcV2Marks) out.push('v2/v2-marks-client.js');
      if (programsHost && !globalThis.opcV2Programs) out.push('v2/v2-programs-pane.js');
      if (!globalThis.opcV2Conversation) out.push('v2/v2-conversation-core.js');
      if (!globalThis.opcV2Rounds) out.push('v2/v2-rounds-pane.js');
      return out;
    };
    const mountDirect=()=>{
      if (!globalThis.opcV2Marks || !globalThis.opcV2Conversation || !globalThis.opcV2Rounds) return false;
      if (programsHost && !globalThis.opcV2Programs) return false;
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
      if (programsHost && !v2ProgramsCtrl && globalThis.opcV2Programs) {
        programsHost.replaceChildren();
        v2ProgramsCtrl=globalThis.opcV2Programs.mountV2Programs(programsHost,{
          marksClient:v2MarksClient,
          mode:'phone',
          sessionId:activeV2SessionId(),
          visible:state.view === 'programs',
          showPasteForm:false,
          callbacks:{
            onSelectSession:sid=>{
              showPhoneView('chat');
              selectManagerOrViewFromV2(sid);
            },
            onNewSession:kind=>{
              showPhoneView('chat');
              if (kind === 'sub') { void phoneOpenNewSub(); return; }
              void phoneOpenNewManager();
            },
            onOpenProgram:handle=>phoneOpenInView(handle,{from:'programs',where:'Programs'}),
            onOpenReport:(report)=>{
              if (report?.report_ap) phoneOpenInView(report.report_ap,{from:'programs',where:'Programs'});
            },
            onEditNote:phoneV2EditNote,
            onReadAloud:globalThis.opcReadAloud?.open ? phoneV2ReadAloud : null,
            onOpenView:(handle,orig)=>phoneOpenInView(handle,orig || {from:'programs',where:'Programs'}),
          },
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
      const missing=missingV2();
      if (!missing.length) {
        const msg='Manager App V2 modules did not initialise';
        state.v2LastError=msg; showBootUnavailable(msg); notice(msg,true,'read-status');
        return;
      }
      showBootUnavailable('Loading Manager App V2…');
      void (async()=>{
        try {
          for (const rel of missing) await loadScript(v2AssetUrl(rel));
          if (mountDirect()) { state.v2Unavailable=false; state.v2LastError=null; state.nextList=0; await phoneLoadManagers(); }
          else {
            const msg='Manager App V2 modules are loaded but did not initialise';
            state.v2LastError=msg; showBootUnavailable(msg); notice(msg,true,'read-status');
          }
        } catch (e) {
          state.v2LastError=e.message;
          showBootUnavailable('Manager App V2 unavailable: '+e.message);
          notice('Manager App V2 unavailable: '+e.message,true,'read-status');
        }
      })();
    }
  }

  // @beacon[
  //   id=opc-pane@phoneHoldManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Press and hold (480 ms, finger still) on a Manager chip opens its model/thinking sheet without selecting it: the chip's following tap is swallowed, a scroll or lift cancels, iOS callout/selection is off in CSS; a right-click or Android long-press contextmenu opens it too.,
  // ]
  function phoneHoldManager(button) {
    const HOLD_MS=480, HOLD_SLOP=10;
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

  function modelName(id) {
    if (!id) return 'Model not known';
    const box=$('tune-models');
    const option=box ? [...box.children].find(b=>b.dataset?.value === id) : null;
    return option ? option.textContent : id;
  }
  // Model choices from the one app metadata catalog (GET /api/app/metadata models): Claude launch suggestions, or the
  // Neon models with their confirmed at setup label. OpenCode model choices are not recorded in app metadata.
  function catalogModels(engine) {
    const models=state.catalog; if (!models) return null;
    if (engine === 'claude') {
      const list=models.claude_max?.launch_suggestions;
      if (!Array.isArray(list) || !list.length) return null;
      return list.map(row=>({id:String(row.id),label:String(row.label || row.id)}));
    }
    if (engine === 'antigravity') {
      const map=models.antigravity?.models;
      if (!map || typeof map !== 'object' || !Object.keys(map).length) return null;
      return Object.entries(map).map(([id,row])=>({id,label:formatModelLabel(row?.label || id,'antigravity')}));
    }
    return null;
  }
  function tuneRow(tune=state.tune) {
    if (!tune) return null;
    return state.managers.find(t=>mid(t) === tune.executionId) || (state.target && mid(state.target) === tune.executionId ? state.target : null);
  }
  function renderTuneModels(engine, appliedModel) {
    const models=$('tune-models'); if (!models) return;
    const status=$('tune-models-status');
    const key=(engine || 'engine not recorded')+'|'+(state.catalog ? 'ready' : state.catalogError || 'loading')+'|'+(appliedModel || '');
    if (models.dataset.renderKey !== key) {
      const list=catalogModels(engine);
      const nodes=[];
      if (!list) {
        const why=state.catalogError ? 'models not known — '+state.catalogError : 'models not known';
        nodes.push(element('span',why,'m-tune-hint'));
      } else {
        for (const m of list) {
          const b=element('button',m.label); b.type='button'; b.setAttribute('role','radio'); b.dataset.value=m.id; nodes.push(b);
        }
      }
      if (typeof models.replaceChildren === 'function') models.replaceChildren(...nodes);
      models.dataset.renderKey=key;
      if (status) text(status, list ? '' : 'models not known');
    }
    if (appliedModel && ![...models.children].some(b=>b.dataset?.value === appliedModel)) {
      const extra=element('button',formatModelLabel(appliedModel,engine)); extra.type='button'; extra.setAttribute('role','radio'); extra.dataset.value=appliedModel; models.append(extra);
    }
  }
  function tunePlan(tune=state.tune) {
    const row=tuneRow(tune);
    const data=tune?.data && typeof tune.data === 'object' ? tune.data : null;
    const engine=(data && engineOf(data)) || (row && engineOf(row)) || tune?.engine || null;
    const appliedModel=(data && typeof data.model === 'string' && data.model) || (row && row.model) || null;
    const appliedEffort=(data && typeof data.effort === 'string' && data.effort) || null;
    const block=!row ? 'This Manager is no longer listed.' :
      engine === 'opencode' ? 'Model and thinking changes are not offered for an OpenCode Manager.' :
      engine !== 'claude' && engine !== 'antigravity' ? 'The Manager names no engine.' : '';
    const changes=[];
    if (tune?.pick.model && tune.picked.model && tune.pick.model !== appliedModel) changes.push({operation:'resume_model',model:tune.pick.model});
    if (tune?.pick.effort && tune.picked.effort && tune.pick.effort !== appliedEffort) changes.push({operation:'apply_effort',effort:tune.pick.effort});
    return {row,engine,appliedModel,appliedEffort,block,changes};
  }
  function renderTune() {
    const tune=state.tune; if (!tune) return;
    const plan=tunePlan(tune), engine=plan.engine, opencode=engine === 'opencode';
    text($('tune-for'),plan.row?.title || tune.executionId);
    const line=$('tune-now');
    text(line,tune.readError ? 'Settings unavailable: '+tune.readError :
      (plan.appliedModel ? formatModelLabel(plan.appliedModel,engine) : 'model not recorded')+' · thinking '+(plan.appliedEffort || 'not recorded')+
      ' · '+(engine ? engineLabel(engine) : 'engine not recorded')+(opencode ? ' · live runtime' : ''));
    line.dataset.state=tune.readError ? 'pending' : 'ok';
    $('tune-efforts').hidden=opencode; $('tune-model-box').hidden=opencode; $('tune-effort-label').hidden=opencode;
    const ocBox=$('tune-oc'); if (ocBox) ocBox.hidden=!opencode;
    text($('tune-oc-note'),opencode ? 'OpenCode model and thinking changes are not offered on these routes; use Interrupt or Close session.' : '');
    if (!opencode) {
      renderTuneModels(engine,plan.appliedModel);
      const efforts=$('tune-efforts');
      for (const b of efforts.children) {
        b.setAttribute('aria-checked',String(b.dataset.value === (tune.pick.effort || plan.appliedEffort)));
        b.dataset.current=String(b.dataset.value === plan.appliedEffort);
        b.disabled=!!tune.busy;
      }
      const models=$('tune-models');
      for (const b of models.children) {
        if (!b.dataset?.value) continue;
        b.setAttribute('aria-checked',String(b.dataset.value === (tune.pick.model || plan.appliedModel)));
        b.dataset.current=String(b.dataset.value === plan.appliedModel);
        b.disabled=!!tune.busy;
      }
      text($('tune-model-name'),plan.appliedModel ? formatModelLabel(tune.pick.model || plan.appliedModel,engine) : (tune.pick.model ? formatModelLabel(tune.pick.model,engine) : 'model not recorded'));
    }
    const apply=$('tune-apply'), model=plan.changes.find(c=>c.operation === 'resume_model'), effort=plan.changes.find(c=>c.operation === 'apply_effort');
    text(apply,tune.busy ? 'Applying…' : opencode ? 'Nothing to apply' :
      model && effort ? 'Apply model, then thinking' :
      model ? 'Apply model · '+modelName(model.model) :
      effort ? 'Apply thinking · '+effort.effort : 'Nothing to apply');
    apply.disabled=tune.busy || !!plan.block || !plan.changes.length;
    notice(plan.block,false,'tune-note');
    notice(tune.status,tune.error,'tune-status');
  }
  function pickTune(key, value) {
    const tune=state.tune; if (!tune || tune.busy || !value) return;
    tune.pick[key]=value; tune.picked[key]=true; tune.status=''; tune.error=false; renderTune();
  }
  function phoneOpenTune(executionId) {
    const row=state.managers.find(t=>mid(t) === executionId) || (state.target && mid(state.target) === executionId ? state.target : null); if (!row) return;
    setMoreMenu(false); setChatMenu(false); setNewForm(false); $('draft').blur();
    state.tune={executionId,engine:engineOf(row),data:null,readError:null,
      pick:{model:null,effort:null},picked:{model:false,effort:false},reading:false,busy:false,status:''};
    $('tune').hidden=false; document.body.classList.add('m-tune-open');
    renderTune(); void readTune();
  }
  function closeTune() { state.tune=null; $('tune').hidden=true; document.body.classList.remove('m-tune-open'); }
  async function readTune() {
    const tune=state.tune; if (!tune) return;
    const sid=tune.executionId; tune.reading=true;
    try {
      const data=await apiJson('/api/v2/sessions/'+encodeURIComponent(sid));
      if (state.tune !== tune) return;
      if (!data.session || data.session.id !== sid) throw new Error('session reply named another session');
      tune.data=data.session; tune.readError=null; tune.engine=engineOf(data.session) || tune.engine;
    } catch (e) {
      if (state.tune === tune) tune.readError=e.message;
    } finally { tune.reading=false; }
    if (state.tune === tune) renderTune();
  }
  // @beacon[
  //   id=opc-pane@phoneApplyTune,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The model and thinking sheet's Apply for a Claude or Neon Manager: the changed model and/or thinking go out as POST /api/claude/control with the selected targetRef and recorded generation, operation resume_model (the model change, never an in-place setter) or apply_effort, each surfacing the server's own words; then live Room state is read once from GET /api/v2/sessions/<sid> and /api/v2/managers. An OpenCode Manager is read-only here. No journal, receipt poll or automatic retry.,
  // ]
  async function phoneApplyTune() {
    const tune=state.tune; if (!tune) return;
    const plan=tunePlan(tune), row=plan.row;
    if (!row) { tune.status=plan.block; tune.error=true; return renderTune(); }
    if (plan.block) { tune.status=plan.block; tune.error=true; return renderTune(); }
    const ref=mid(row);
    const generation=Number.isSafeInteger(tune.data?.generation) ? tune.data.generation : row.generation;
    if (!Number.isSafeInteger(generation)) { tune.status='Control unavailable: the Manager names no recorded generation.'; tune.error=true; return renderTune(); }
    if (!plan.changes.length) return renderTune();
    const label=change=>change.operation === 'resume_model' ? 'model '+modelName(change.model) : 'thinking '+change.effort;
    tune.busy=true; tune.status='Applying '+plan.changes.map(label).join(', then ')+'…'; tune.error=false; renderTune();
    try {
      for (const change of plan.changes) {
        const body={targetRef:ref, generation, operation:change.operation,
          ...(change.operation === 'resume_model' ? {model:change.model} : {effort:change.effort})};
        await apiJson('/api/claude/control', body);
        tune.picked[change.operation === 'resume_model' ? 'model' : 'effort']=false;
      }
      tune.status='Applied: '+plan.changes.map(label).join(', ')+'.'; tune.error=false;
      await refreshRoomState(ref);
      await phoneLoadManagers();
    } catch (e) {
      tune.status='Control failed: '+e.message+' · nothing further was sent.'; tune.error=true;
    } finally { tune.busy=false; }
    if (state.tune === tune) { renderTune(); void readTune(); }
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
  //   comment=The chat row's ⋯ between ⤒ First and maximize: New Manager, New sub-session, Reconnect and Close session last. Launches and confirmed controls close this menu; outside tap, Escape, a view change or the model sheet close it too.,
  // ]
  function setChatMenu(open) {
    $('chat-menu').hidden=!open; $('chat-more').setAttribute('aria-expanded',String(open));
  }
  // @beacon[
  //   id=opc-pane@setTopMenu,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The top row's ⋯ (right end, every view and width), the chat row ⋯'s look and closing rules: Context (showPhoneView), Bright sunlight (glare.js), Help (help.js), Pair device (pairing.js) and the Mail hold item, labelled with the current state, which opens its pop-up (away-mode.js). Every choice closes it first; so do an outside tap, a tap in a frame, Escape and a view change. A closing menu that held the focus hands it to ⋯, so a pop-up it opened gives focus back there. ⋯ is lit while Context, which has no tab of its own, is showing (m.css).,
  // ]
  function setTopMenu(open) {
    const menu=$('top-menu'), more=$('top-more'); if (!menu || !more) return;
    if (!open && !menu.hidden && menu.contains?.(document.activeElement)) more.focus({preventScroll:true});
    menu.hidden=!open; more.setAttribute('aria-expanded',String(open));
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

  // New Manager and ↳ New sub-session on the locked Destination 2 route: POST /api/launch-manager with the composer's
  // retained send id as operationId and the explicit engine/model/effort (plus subSessionOf/name/opening for ↳), then
  // live Room state reads. No launch journal, watch timer or retry.
  const ADDED={sub:{what:'the reason',start:'Send',send:'sub-send',status:'sub-status'},new:{what:'your paragraphs',start:'Start',send:'new-start',status:'new-status'}};
  // The choices stay in the launch's box after it closes; its status lives outside the box.
  function newStatus(value, error=false) { notice(value,error,$('new-choices')?.parentNode === $('sub-choices-slot') ? 'sub-status' : 'new-status'); }
  function subStatus(value, error=false) { notice(value,error,'sub-status'); }
  function placeChoices(slot) {
    const choices=$('new-choices'), home=$(slot);
    if (choices && home && choices.parentNode !== home) home.append(choices);
  }
  function newRuntime() {
    const v=$('new-runtime')?.value;
    return v === 'opencode' ? 'opencode' : v === 'antigravity' ? 'antigravity' : 'claude';
  }
  // Launch defaults for the New Manager form come from the one app metadata catalog (opcAppMetadata.models):
  // claude_max.launch_default / launch_suggestions, or antigravity.launch_default / antigravity.models.
  function phoneLaunchDefaults(runtime) {
    const models=state.catalog;
    if (!models) return {model:null,effort:null,models:[],efforts:[]};
    if (runtime === 'antigravity') {
      const block=models.antigravity && typeof models.antigravity === 'object' ? models.antigravity : {};
      const map=block.models && typeof block.models === 'object' ? block.models : {};
      const defaults=block.launch_default && typeof block.launch_default === 'object' ? block.launch_default : {};
      const model=typeof defaults.model === 'string' ? defaults.model : null;
      return {model,effort:typeof defaults.effort === 'string' ? defaults.effort : null,
        models:Object.keys(map),efforts:model && Array.isArray(map[model]?.efforts) ? map[model].efforts : []};
    }
    const block=models.claude_max && typeof models.claude_max === 'object' ? models.claude_max : {};
    const defaults=block.launch_default && typeof block.launch_default === 'object' ? block.launch_default : {};
    return {model:typeof defaults.model === 'string' ? defaults.model : null,effort:typeof defaults.effort === 'string' ? defaults.effort : null,
      models:Array.isArray(block.launch_suggestions) ? block.launch_suggestions.map(s=>s.id) : [],
      efforts:Array.isArray(models.efforts?.canonical) ? models.efforts.canonical : []};
  }
  function paintEffortOptions(runtime, wanted) {
    const sel=$('new-effort'); if (!sel) return;
    const models=state.catalog;
    const canonical=Array.isArray(models?.efforts?.canonical) ? models.efforts.canonical : [];
    const labels=models?.efforts?.labels && typeof models.efforts.labels === 'object' ? models.efforts.labels : {};
    const defaults=phoneLaunchDefaults(runtime);
    const levels=runtime === 'antigravity' && defaults.efforts.length ? defaults.efforts : canonical;
    if (sel.dataset.options !== levels.join('|')) {
      if (typeof sel.replaceChildren === 'function') sel.replaceChildren(...levels.map(v=>{ const o=element('option',labels[v] || v); o.value=v; return o; }));
      sel.dataset.options=levels.join('|');
    }
    const current=sel.value;
    if (wanted && levels.includes(wanted)) sel.value=wanted;
    else if (current && levels.includes(current)) sel.value=current;
    else sel.value=levels.includes(defaults.effort || '') ? defaults.effort : levels[0] || '';
  }
  // @beacon[
  //   id=opc-pane@applyPhoneNativeChoices,
  //   slice_labels=opc-agents-prompts,
  //   kind=ast,
  //   comment=Populates the New Manager datalist #m-new-models and thinking choices from the one app metadata models catalog (claude_max or antigravity, every Neon model label stating confirmed at setup); when the catalog failed the datalist stays empty and models not known is written visibly beside it, and typed values remain the only values used.,
  // ]
  function applyPhoneNativeChoices(runtime) {
    const modelEl=$('new-model'), effortEl=$('new-effort'), listEl=$('new-models'), statusEl=$('new-models-status');
    const options=catalogModels(runtime);
    if (listEl && typeof listEl.replaceChildren === 'function') {
      listEl.replaceChildren(...(options || []).map(m=>{ const o=element('option',m.label); o.value=m.id; return o; }));
    }
    if (statusEl) text(statusEl, state.catalogError ? 'models not known — '+state.catalogError : (!options ? 'models not known' : ''));
    const d=phoneLaunchDefaults(runtime);
    if (modelEl) {
      if (modelEl.dataset.runtime !== runtime) {
        modelEl.dataset.runtime=runtime; delete modelEl.dataset.chosen;
        modelEl.value=d.model || '';
      } else if (!modelEl.value.trim() && !modelEl.dataset.chosen && d.model) modelEl.value=d.model;
    }
    if (effortEl) {
      if (effortEl.dataset.runtime !== runtime) { effortEl.dataset.runtime=runtime; delete effortEl.dataset.chosen; paintEffortOptions(runtime, d.effort || ''); }
      else paintEffortOptions(runtime, null);
    }
    paintModelCatalogHint($('new-form'));
  }
  function newChoice() {
    const rt=newRuntime();
    if (rt === 'opencode') { text($('new-choice'),'OpenCode · no model catalog in app metadata'); return; }
    const d=phoneLaunchDefaults(rt);
    text($('new-choice'),($('new-model').value.trim() || d.model || '—')+' · '+($('new-effort').value || d.effort || '—'));
  }
  // Runtime choice: native host fields for Claude or Neon (model suggestions from app metadata), or the OpenCode
  // launch note (POST /api/launch-manager takes the runtime; no OpenCode model list is recorded in app metadata).
  function showRuntimePanels() {
    const rt=newRuntime(), open=rt === 'opencode';
    $('new-claude-fields').hidden=open; $('new-oc-fields').hidden=!open;
    if (!open) applyPhoneNativeChoices(rt);
    if (state.launch) renderNewManager();
    newChoice();
  }
  function setNewForm(open) {
    $('new-form').hidden=!open; $('new').setAttribute('aria-expanded',String(open));
    if (!open && $('new-status').dataset.error !== 'true') notice('',false,'new-status');
    if (open) composer.openBox('new','new',null);
    else if (composer.state().stack.includes('new')) composer.closeBox('new');
  }
  function setSubForm(open) {
    if (!$('sub-form')) return;
    $('sub-form').hidden=!open; $('new-sub')?.setAttribute('aria-expanded',String(open));
    if (!open && $('sub-status').dataset.error !== 'true') subStatus('');
    if (open) composer.openBox('sub','sub',null);
    else if (composer.state().stack.includes('sub')) composer.closeBox('sub');
  }
  function renderNewManager() {
    const launching=state.launch?.phase === 'launching';
    // Refine and Start share the core's list; a running Refine does not block the Start tap.
    $('new-start').disabled=launching || !composer.state().owner; text($('new-start'),launching ? 'Starting…' : 'Start');
    if ($('sub-send')) { $('sub-send').disabled=launching || !composer.state().owner; text($('sub-send'),launching ? 'Starting…' : 'Send'); }
    $('new').dataset.busy=String(!!state.launch);
    if ($('new-sub')) $('new-sub').dataset.busy=String(!!state.launch);
    $('chat-more').dataset.busy=String(!!state.launch);  // ＋ and ↳ pulse inside ⋯, so ⋯ does too
    for (const which of Object.keys(ADDED)) paintAdded(which);
  }
  async function phoneOpenNewManager() {
    const form=$('new-form'), nameEl=$('new-name'), wasHidden=!!form?.hidden;
    setMoreMenu(false); setChatMenu(false); setSubForm(false); placeChoices('new-choices-slot'); setNewForm(true); showRuntimePanels();
    void loadFirstMessages(true).catch(e=>newStatus('Default first messages unavailable ('+e.message+'); a launch now sends none.',true));
    if (state.launch) return; // its own status line is already saying how the launch goes
    if (wasHidden) {
      if (nameEl) nameEl.value='';
      if (form?.dataset) form.dataset.managerSession='';
    }
    const nameBefore=nameEl ? nameEl.value : '';
    newStatus('A fresh conversation with today’s Manager prompt; its first message goes out when it is ready.'+(state.target ? ' '+state.target.title+' keeps running untouched.' : ''));
    try {
      const d=await apiJson('/api/claude/launch-defaults');
      if (nameEl && nameEl.value === nameBefore && !nameBefore && typeof d.name === 'string') {
        nameEl.value=d.name;
        if (form?.dataset) form.dataset.managerSession=typeof d.managerSession === 'string' ? d.managerSession : '';
      }
      const defaults=phoneLaunchDefaults(newRuntime());
      if (typeof defaults.model === 'string' && !$('new-model').dataset.chosen) $('new-model').value=defaults.model;
      if (typeof defaults.effort === 'string' && !$('new-effort').dataset.chosen) $('new-effort').value=defaults.effort;
    } catch (e) { if (!nameEl?.value) newStatus('Suggested name unavailable ('+e.message+'); type one, e.g. Manager-Session-183.',true); }
    newChoice();
  }
  // @beacon[
  //   id=opc-pane@phoneOpenNewSub,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone sub-session naming uses Room's primary_seat_number and label-only sub_session_labels, including siblings omitted from pills. manager-order.js only suggests a display letter; the saved opening, runtime controls and reason composer stay unchanged.,
  // ]
  async function phoneOpenNewSub() {
    setMoreMenu(false); setChatMenu(false); setNewForm(false); placeChoices('sub-choices-slot'); setSubForm(true); subStatus(''); showRuntimePanels();
    notice('',false,'new-status');
    const order=globalThis.opcManagerOrder, form=$('sub-form'), previousName=form.dataset.name;
    const box=$('sub-text'), before=box.value;
    form.dataset.name=''; form.dataset.managerSession=''; form.dataset.subSessionOf='';
    let data;
    try { data=await apiJson('/api/v2/managers'); }
    catch (e) { return subStatus('Sub-session primary read failed: '+e.message,true); }
    const subSessionOf=data.primary_seat_number;
    if (!Number.isInteger(subSessionOf) || subSessionOf <= 0) {
      text($('sub-title'),'New sub-session');
      return subStatus('Room reports no primary seat number: nothing to start a sub-session of.',true);
    }
    const names=data.sub_session_labels.map(label=>['Manager-Session-'+label]);
    const suggestion=order?.nextSub?.([...names,['Manager-Session-'+subSessionOf]]);
    if (!suggestion) return subStatus('No suggested sub-session letter is available; check manager-order.js and the listed names.',true);
    const number=String(subSessionOf).padStart(3,'0'), id=number+'-'+suggestion.letter;
    const next={id,parent:'Manager-Session-'+number,name:'Manager-Session-'+id};
    text($('sub-title'),'Sub-session '+next.id+' of '+next.parent);
    if (previousName !== next.name || !box.value.trim()) {
      try {
        const opening=order.opening((await loadFirstMessages()).subSession,next.name);
        if (box.value === before) box.value=opening;
      }
      catch (e) { return subStatus('Sub-session first message unavailable: '+e.message,true); }
    }
    form.dataset.name=next.name; form.dataset.managerSession=next.id; form.dataset.subSessionOf=String(subSessionOf);
    if ($('sub-status').dataset.error !== 'true')
      subStatus('Say the reason in its own box (Refine, After --- and RA&S work there as in the text box), choose the runtime, model and thinking, then Send: it starts '+next.name+' with the first message and your reason after it.');
    const words=$('sub-added') || box;
    words.focus(); try { words.setSelectionRange(words.value.length,words.value.length); } catch (_) { /* focus is enough */ }
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchNewSub,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Phone ↳ New sub-session Send captures the named sub-session, editable opening, runtime, model and effort at the tap and submits through the shared composer onto phoneLaunchManager (POST /api/launch-manager with subSessionOf and opening).,
  // ]
  async function phoneLaunchNewSub() {
    return submitLaunch('sub');
  }
  // @beacon[
  //   id=opc-pane@phoneLaunchManager,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=New Manager and sub-session use one POST /api/launch-manager with retained operationId, explicit runtime choices, name, opening as M1 and Dan's original/reply segments. Sub-session parent is the captured Room seat number, never a parsed name. Accepted launches select the returned session and refresh Room, clearing the temporary status on success; an unavailable or absent first message remains explicit. Refusals reopen the form with name and words kept. No follow-up Send, launch journal, watch timer or automatic retry.,
  // ]
  async function phoneLaunchManager(given={}) {
    const isSub=!!given.sub;
    const setForm=isSub ? setSubForm : setNewForm;
    const sayStatus=isSub ? subStatus : newStatus;
    const label=isSub ? 'New sub-session' : 'New Manager';
    const runtime=given.runtime || newRuntime();
    const name=String(given.name ?? (isSub ? $('sub-form')?.dataset?.name : $('new-name').value) ?? '').trim();
    const subSessionOf=isSub ? ('subSessionOf' in given ? given.subSessionOf : Number($('sub-form')?.dataset?.subSessionOf)) : null;
    const defaults=runtime === 'opencode' ? {model:null,effort:null} : phoneLaunchDefaults(runtime);
    const model=String(given.model ?? $('new-model').value ?? '').trim() || defaults.model || '';
    const effort=String(given.effort ?? $('new-effort').value ?? '').trim() || defaults.effort || '';
    if (!globalThis.crypto?.randomUUID) { sayStatus('This browser cannot allocate an operation id; nothing was launched.',true); throw new Error('operation id unavailable'); }
    if (isSub && (!name || !Number.isInteger(subSessionOf) || subSessionOf <= 0)) { sayStatus('Room reports no primary seat number: open ↳ New sub-session again; nothing was launched.',true); throw new Error('no primary seat number'); }
    if (runtime !== 'opencode' && !model) { sayStatus('Nothing started: no model is typed and the model catalog (/api/app/metadata) gave no launch default · type the model and thinking, or Retry the catalog in Refine setup.',true); throw new Error('no model'); }
    if (runtime !== 'opencode' && !effort) { sayStatus('Nothing started: no thinking level is chosen and the model catalog gave no default.',true); throw new Error('no effort'); }
    const operationId=typeof given.sendId === 'string' && given.sendId ? given.sendId : crypto.randomUUID();
    const added=typeof given.added === 'string' ? given.added : '';
    let parts={text:'',original:null,replySegments:null}, firstMessageWarning='';
    if (isSub) {
      const tpl=typeof given.opening === 'string' ? given.opening : ($('sub-text')?.value || '');
      parts=firstOpeningParts(tpl, added, true);
      if (!parts.text.trim()) { sayStatus('The first message is empty; nothing was started.',true); throw new Error('empty opening'); }
    } else if (given.defaultOpening === false) {
      parts=firstOpeningParts('', added);
    } else {
      try {
        const order=globalThis.opcManagerOrder; if (!order?.opening) throw new Error('manager-order.js is not loaded');
        const template=order.opening((await loadFirstMessages()).manager, name);
        parts=firstOpeningParts(template, added);
      } catch (e) {
        firstMessageWarning='First message unavailable ('+e.message+'); '+(name || 'the new Manager')+
          (added.trim() ? ' received your paragraphs alone.' : ' has no opening message.');
        parts=firstOpeningParts('', added);
      }
    }
    let opening=parts.text && parts.text.trim() ? parts.text : null;
    const original=opening && typeof parts.original === 'string' && parts.original.trim() ? parts.original : null;
    const replySegments=original && Array.isArray(parts.replySegments) ? parts.replySegments : null;
    setForm(false);
    if (!isSub) $('new-name').blur();
    state.launch={phase:'launching',runtime,engine:runtime,name,operationId,started:Date.now()};
    renderNewManager();
    sayStatus('Starting '+(name || label)+' · '+engineLabel(runtime)+(runtime === 'opencode' ? '…' : ' · '+model+' · thinking '+effort+'…')+(state.target ? ' '+state.target.title+' keeps running untouched.' : ''));
    let data;
    try {
      const body={
        operationId,
        engine:runtime,
        ...(runtime === 'opencode' ? {} : {model,effort}),
        ...(name ? {name} : {}),
        ...(opening ? {opening} : {}),
        ...(original ? {original} : {}),
        ...(replySegments ? {reply_segments:replySegments} : {}),
        ...(subSessionOf !== null ? {subSessionOf} : {}),
      };
      data=await apiJson('/api/launch-manager', body);
    } catch (e) {
      state.launch=null; setForm(true); renderNewManager();
      sayStatus(label+' not started: '+e.message+' · nothing changed; your draft and current Manager are kept.',true);
      throw new Error(label+' not started: '+e.message);
    }
    const sid=typeof data.sid === 'string' && data.sid ? data.sid : (typeof data.session_id === 'string' && data.session_id ? data.session_id : (typeof data.session === 'string' && data.session ? data.session : null));
    if (!sid) {
      state.launch=null; renderNewManager();
      sayStatus(label+' reply named no sid; check Manager Sessions before sending.',true);
      throw new Error('launch-manager replied without sid');
    }
    if (isSub && $('sub-form')) {
      if ($('sub-text')) $('sub-text').value='';
      $('sub-form').dataset.name=''; $('sub-form').dataset.managerSession=''; $('sub-form').dataset.subSessionOf='';
    } else if (!isSub) {
      if ($('new-name')) $('new-name').value='';
      if ($('new-form')?.dataset) $('new-form').dataset.managerSession='';
    }
    state.launch={...state.launch,sid,phase:'waiting'}; renderNewManager();
    // Select the returned session and read live Room state fresh; no timer or retry.
    state.selected=sid; state.selectedLookup=null; state.viewing=null;
    state.selectionRevision=(state.selectionRevision || 0)+1;
    state.selectionEpoch=(state.selectionEpoch || 0)+1;
    state.selectionMarker=crypto.randomUUID();
    try { write(KEYS.target,sid); write(KEYS.selectionEpoch,String(state.selectionEpoch)); write(KEYS.selectionMarker,state.selectionMarker); }
    catch (e) { notice('Selection only on this page: '+e.message,true); }
    await phoneLoadManagers();
    await refreshRoomState(sid);
    state.launch=null; renderNewManager();
    sayStatus(firstMessageWarning || (opening ? '' : 'No first message was sent to '+(name || label)+'.'),!!firstMessageWarning || !opening);
    notice((name || label)+' is selected'+(opening ? ' · its first message was sent.' : '.'),false,'status');
    return {acknowledged:true, sid};
  }
  function firstOpening(text, added, sub=false) {
    const order=globalThis.opcManagerOrder;
    if (order?.firstMessage) return order.firstMessage(text,added,sub);
    return added.trim() ? (text.trim() ? text.replace(/\s+$/,'')+'\n\n' : '')+added.trim() : text;
  }
  function firstOpeningParts(text, added, sub=false) {
    const order=globalThis.opcManagerOrder;
    if (order?.firstMessageParts) return order.firstMessageParts(text,added,sub);
    const combined=firstOpening(text,added,sub), words=String(added ?? '').trim(), quote=String(text ?? '').trim();
    if (!words) return {text:combined,original:null,replySegments:null};
    return {text:combined,original:combined,replySegments:quote ? [{kind:'quote',text:quote},{kind:'dan',text:words}] : null};
  }
  function captureLaunch(which) {
    const sub=which === 'sub', form=$(sub ? 'sub-form' : 'new-form'), name=String((sub ? form?.dataset?.name : $('new-name').value) || '').trim(), runtime=newRuntime();
    const managerSession=String(form?.dataset?.managerSession || '').trim() || undefined;
    const template=sub ? ($('sub-text')?.value || '') : null, defaults=runtime === 'opencode' ? null : phoneLaunchDefaults(runtime);
    return {launch:true,title:name,name,sub,runtime,opening:template,defaultOpening:!sub && $('new-opening')?.checked !== false,
      ...(managerSession ? {managerSession} : {}), ...(sub ? {subSessionOf:Number(form?.dataset?.subSessionOf)} : {}),
      manager:capturedManager(),
      ...(runtime === 'opencode' ? {} : {model:$('new-model').value.trim() || defaults?.model || '',effort:$('new-effort').value || defaults?.effort || ''})};
  }
  function addedSay(which, value, error=false) { notice(value,error,ADDED[which].status); }
  function setAddedMenu(which, open=null) {
    for (const name of ['more','ras']) {
      const menu=$(which+'-'+name+'-menu'); if (menu) menu.hidden=open !== name;
      $(which+'-'+name)?.setAttribute('aria-expanded',String(open === name));
    }
  }
  function submitLaunch(which, {refineFirst=false,afterBreak=false}={}) {
    if (!globalThis.crypto?.randomUUID) {
      const why='This browser cannot allocate an operation id; nothing was launched.';
      addedSay(which,why,true);
      return Promise.resolve({reason:why});
    }
    if (!composer.state().boxes[which]) composer.openBox(which,which,null);
    const pill=composer.state().shown[which], box=$(which+'-added'), to=captureLaunch(which);
    const out=composer.send(pill,{to,refineFirst,afterBreak,selectionStart:box.selectionStart,selectionEnd:box.selectionEnd});
    if (out.refused) { addedSay(which,out.refused,true);return Promise.resolve({reason:out.refused}); }
    if (!out.state.stack.includes(which)) (which === 'sub' ? setSubForm : setNewForm)(false);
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
  async function phoneLaunchNewBox() { return submitLaunch('new'); }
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
  // Dan's default first messages (GET /api/claude/first-messages): one saved copy for the phone and the desktop,
  // always read fresh (cache no-store) for every launch; a failed read surfaces visibly, never as stale RAM.
  async function loadFirstMessages(fill=false) {
    const data=await apiJson('/api/claude/first-messages');
    if (typeof data.manager !== 'string' || typeof data.subSession !== 'string') throw new Error('first-message reply schema invalid');
    if (fill && $('first-manager')) { $('first-manager').value=data.manager; $('first-sub').value=data.subSession; }
    return data;
  }
  async function saveFirstMessages(restore) {
    try {
      const body=restore ? {manager:'',subSession:''} : {manager:$('first-manager').value,subSession:$('first-sub').value};
      const data=await apiJson('/api/claude/first-messages',{schemaVersion:1,backend:'claude',...body});
      if (typeof data.manager !== 'string' || typeof data.subSession !== 'string') throw new Error('first-message reply schema invalid');
      $('first-manager').value=data.manager; $('first-sub').value=data.subSession;
      newStatus(restore ? 'Default first messages restored.' : 'Default first messages saved, for the phone and the desktop.');
    } catch (e) { newStatus('Default first messages not saved: '+e.message,true); }
  }
  function closeRefineView() {
    state.refineViewSeq++; $('refine-sheet').hidden=true; document.body.classList.remove('m-sheet-open');
  }
  // @beacon[
  //   id=opc-pane@phoneRefineView,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The phone Refine-context View (⋯ → What Refine sends): a full-screen sheet drawn by the shared refine-view.js over this Manager's fresh context read from the locked Room context route, or the same full prompt with no history under an explicit no-context choice; a failed read shows why and offers no prompt; opens at the end and sends nothing. The detail line shows the resolved model and thinking, and any substitution the resolver made.,
  // ]
  async function phoneRefineView() {
    setMoreMenu(false);
    const box=$('draft'), passage=refinePassage(box), t=state.target, resolved=phoneResolved(), p=resolved.provider;
    const sub=opcRefineResolver.substitutionNote(resolved);
    $('refine-sheet').hidden=false; document.body.classList.add('m-sheet-open'); box.blur(); // reading, not typing
    text($('rv-for'),t?.title || '');
    const label=$('provider').querySelector('option[value="'+p+'"]')?.textContent || p;
    const paint=(ctx, note, omitted=false)=>{
      if (seqMismatch()) return;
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
    const seq=++state.refineViewSeq;
    const seqMismatch=()=>seq !== state.refineViewSeq;
    if (noContext()) return paint(null,'Conversation context omitted by explicit choice; Close returns to the same draft.',true);
    if (!t || !engineOf(t)) return paint(null,'Choose a Manager: Refine reads its conversation as context.');
    paint(null,'Reading this Manager’s context…');
    try { paint(await refineContext({...t},state.selectionRevision)); }
    catch (e) { paint(null,'Context not read: '+e.message+'. Refine does not run without it; close and open this view to read again, or choose Refine without conversation context in Refine setup.'); }
  }
  function renderInterrupt() {
    const t=state.target;
    const has=!!t && !!mid(t) && Number.isSafeInteger(t.generation);
    $('interrupt').disabled=!has;
    text($('interrupt-caption'), !t ? 'Choose a Manager first' :
      !Number.isSafeInteger(t.generation) ? 'Interrupt needs the recorded generation' : "Stop the Manager's current turn now");
  }
  // @beacon[
  //   id=opc-pane@phoneInterrupt,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The composer menu's no-confirm emergency Interrupt: one synchronous POST /api/claude/control with the selected targetRef, recorded generation and operation interrupt (the server handles Claude, Neon and OpenCode), then a live Room state read from GET /api/v2/sessions/<sid> and /api/v2/managers. No journal, preflight poll, receipt loop, confirmation dialog or automatic retry; the server's refusal is shown as its own words.,
  // ]
  async function phoneInterrupt() {
    setMoreMenu(false);
    const t=state.target;
    if (!t || !mid(t)) return notice('Choose a Manager to interrupt.',true);
    const ref=mid(t);
    if (!Number.isSafeInteger(t.generation)) return notice('Interrupt unavailable: the selected Manager names no recorded generation.',true);
    try {
      await apiJson('/api/claude/control',{targetRef:ref,generation:t.generation,operation:'interrupt'});
      notice('Interrupt requested for '+(t.title || ref)+'. Your draft stays.');
      await refreshRoomState(ref); await phoneLoadManagers();
    } catch (e) { notice('Interrupt failed: '+e.message+' · nothing was changed',true); }
  }
  // @beacon[
  //   id=opc-pane@phoneReconnect,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Reconnect from the Chat row's menu closes that menu, then a native confirm names the selected Manager before one POST /api/claude/reconnect with its targetRef and recorded generation. Live Room reads follow. No browser polling or automatic retry; a refusal is surfaced visibly.,
  // ]
  async function phoneReconnect() {
    setChatMenu(false);
    const t=state.target;
    if (!t || !mid(t)) return notice('Choose a Manager to reconnect.',true);
    const ref=mid(t);
    if (!Number.isSafeInteger(t.generation)) return notice('Reconnect unavailable: the selected Manager names no recorded generation.',true);
    if (!window.confirm('Reconnect '+(t.title || ref)+'?')) return;
    try {
      await apiJson('/api/claude/reconnect',{targetRef:ref,generation:t.generation});
      notice('Reconnect requested for '+(t.title || ref)+' · live Room state refreshed.');
      await refreshRoomState(ref); await phoneLoadManagers();
    } catch (e) { notice('Reconnect failed: '+e.message,true); }
  }
  // @beacon[
  //   id=opc-pane@phoneCloseSession,
  //   slice_labels=opc-pane,opc-session-lifecycle,
  //   kind=ast,
  //   comment=Close session, last in the Chat row's menu, closes that menu and keeps the native confirm naming the selected session before one POST /api/session/close with its targetRef. Live Room reads follow; refusals and already_stopped answers surface visibly. No journal, poll or retry.,
  // ]
  async function phoneCloseSession() {
    setChatMenu(false);
    const t=state.target;
    if (!t || !mid(t)) return notice('Choose a Manager to close.',true);
    const ref=mid(t);
    if (!window.confirm('Close session '+(t.title || ref)+'? This stops it.')) return;
    try {
      const data=await apiJson('/api/session/close',{targetRef:ref});
      notice((data.status === 'already_stopped' ? 'Session already stopped: ' : 'Stopped ')+(t.title || ref)+' · live Room state refreshed.');
      await refreshRoomState(ref); await phoneLoadManagers();
    } catch (e) { notice('Close failed: '+e.message,true); }
  }

  async function phoneSend(id=mainPill(), to=undefined) {
    const out=composer.send(id,to === undefined ? {} : {to});
    if (out.refused) { notice(out.refused,true);return {reason:out.refused}; }
    return waitCorePill(id);
  }
  // @beacon[
  //   id=opc-pane@receiveMainPill,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Hand a Reply section or a kept opening to a real main core pill without moving the pill in front or replacing Dan's words. The core's receive event owns this transfer and its optional retained opening id. Captured delivery uses the same adapter and page Send slot; no legacy draft facade or second words owner.,
  // ]
  function receiveMainPill(text,to,{send=false,sendId=null}={}) {
    const out=composer.receive(text,{box:'main',to,send,sendId});
    if (out.refused) throw new Error(out.refused);
    const id=out.pill;
    return {id,composer,...(send ? {outcome:waitCorePill(id)} : {})};
  }

  // Thin delegates to the one resolver (refine-settings.js): the names and return shapes
  // stay, so the passage (refineContext/phoneRefine and its own reads) needs no edit.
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
    const p=provider(); $('provider').value=p || ''; $('model').value=model(p) || '';
    $('key').disabled=p==='anthropic';
    $('key').value=p==='anthropic' ? '' : setting('refine_'+p+'_api_key','');
    $('key').placeholder=p==='anthropic' ? 'Claude Max · no API key' : '';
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
    if (box && button) button.setAttribute('aria-disabled',String(box.selectionEnd > box.selectionStart));
  }
  // A core job keeps the Manager it began on: selecting another never stops it. If that same Manager is still
  // selected, its recorded Room generation must still hold.
  function originHolds(t) {
    if (state.selected !== mid(t)) return true;
    return !!state.target && mid(state.target) === mid(t) && state.target.generation === t.generation;
  }
  // One fresh context read at the point of use from the locked Room context route: /api/claude/context?session=<sid>
  // for Claude or Neon and /api/opencode/context?id=<sid> for OpenCode, whole or explicitly budgeted. No cached
  // snapshot, no observer timer and no fallback text: a refusal or unreadable reply throws with text kept.
  async function refineContext(t, revision, signal, budgetBytes=null) {
    const bytes=budgetBytes == null ? opcRefineResolver.budgetFor(resolverStorage).budget * 1024 : budgetBytes;
    const engine=engineOf(t); if (!engine) throw new Error('Selected Manager names no engine; text kept');
    const sid=mid(t); if (!sid) throw new Error('Selected Manager names no session id; text kept');
    const mode=contextMode();
    const params=new URLSearchParams();
    if (engine === 'opencode') params.set('id',sid); else params.set('session',sid);
    params.set('historyMode',mode);
    if (mode === 'budgeted') params.set('budgetBytes',String(bytes));
    const path=engine === 'opencode' ? '/api/opencode/context' : '/api/claude/context';
    let response, data;
    try { response=await fetch(path+'?'+params.toString(),{cache:'no-store',credentials:'same-origin',...(signal ? {signal} : {})}); }
    catch (e) { if (e?.name === 'AbortError') throw e; throw new Error('Conversation context read failed: '+(e?.message || String(e))+' · text kept'); }
    try { data=await response.json(); } catch (_) { data=null; }
    if (!response.ok || !data || data.ok === false) {
      const why=data && (data.error || data.status || data.message) || ('HTTP '+response.status);
      throw new Error('Conversation context read failed: '+why+' · text kept');
    }
    if (data.historyMode !== mode || typeof data.history !== 'string') throw new Error('Conversation context reply schema mismatch; text kept');
    if (signal?.aborted) throw new Error('Refine cancelled');
    if (revision !== undefined && revision !== state.selectionRevision) throw new Error('Selected Manager changed; text kept');
    if (!originHolds(t)) throw new Error('Selected Manager changed; text kept');
    return {text:data.history,historyBoundaries:Array.isArray(data.historyBoundaries) ? data.historyBoundaries : [],
      turns:Number.isSafeInteger(data.historyTurns) ? data.historyTurns : null,users:Number.isSafeInteger(data.users) ? data.users : null,
      bytes:Number.isFinite(data.historyBytes) ? data.historyBytes : null,historyMode:data.historyMode,backend:engine};
  }
  // The shared history setting: whole conversation unless Budgeted history was explicitly chosen. Reads the one
  // resolver, so an invalid saved value reads as the default rather than blocking Refine.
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
  //   comment=One fresh live Room read of the selected Manager (GET /api/v2/sessions/<sid>, cache no-store) reports the recorded model and context state in the status line; no setter, Send or settings write is used.,
  // ]
  async function phoneRecheck() {
    setMoreMenu(false);
    const t=state.target;
    if (!t || !mid(t)) return notice('Choose a Manager to re-check.',true);
    await refreshRoomState(mid(t));
    const fresh=state.roomSession && state.roomSession.id === mid(t) ? state.roomSession : null;
    if (!fresh || state.roomSessionError) return notice('Settings re-check failed: '+(state.roomSessionError || 'session not read'),true);
    const engine=engineOf(fresh);
    const ctx=fresh.context;
    notice('Settings re-checked: '+(fresh.model ? formatModelLabel(fresh.model,engine) : 'model not recorded')+' · context '+
      (ctx?.state === 'measured' ? tokenCount(ctx.occupancy_tokens)+' / '+(ctx.window_tokens ? tokenCount(ctx.window_tokens) : '?') : (ctx?.state || 'not recorded')));
  }
  // Context view: each Manager's recorded context reading from GET /api/v2/managers (and the selected one), and
  // Dan's subscription allotments from GET /api/usage.
  const USAGE_MS=15000, STRIP_USAGE_MS=90000;
  // Tokens as the desktop's context line reads them: 294246 -> 294K, 1000000 -> 1M.
  const tokenCount=value => value >= 1000000 ? (Math.round(value/100000)/10)+'M' : value >= 1000 ? Math.round(value/1000)+'K' : String(value);
  function contextRows() {
    return state.managers.filter(t=>engineOf(t) !== 'opencode' && (mid(t) === state.selected || openManager(t)))
      .sort((a,b)=>Number(mid(b) === state.selected)-Number(mid(a) === state.selected));
  }
  // OpenCode Managers have their own measured native readout, kept in its own section and never mixed with Claude's
  // gauge or the account allotments.
  function ocContextRows() {
    return state.managers.filter(t=>engineOf(t) === 'opencode')
      .sort((a,b)=>Number(mid(b) === state.selected)-Number(mid(a) === state.selected));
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
  const BANKED_SOURCES=[{name:'Claude (active account)',reading:u=>{
    const id=u?.providers?.find(p=>p.provider === 'claude')?.active;
    return id && u.accounts?.find(r=>r.id === id);
  }}];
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
  //   comment=Formats banked_resets from the active Claude account in the one usage reply with the reading time and each grant expiry; no retired cache clock or provider scheduling field is read.,
  // ]
  function bankedResetNodes(u, now, waiting) {
    const nodes=[], at=c=>Number.isFinite(c?.expires_at) ? c.expires_at : Infinity, count=c=>Number.isInteger(c.count) && c.count > 0 ? c.count : 1;
    for (const source of BANKED_SOURCES) {
      const r=source.reading(u), credits=r?.banked_resets;
      if (!r) { nodes.push(noteNode(source.name+': '+waiting)); continue; }
      if (!Array.isArray(credits)) {
        nodes.push(noteNode(source.name+': banked resets not known · '+r.status+(r.error ? ': '+r.error : '')));
        continue;
      }
      const bankedAt=Number.isFinite(r.observed_at) ? r.observed_at : null;
      const bankedAge=bankedAt !== null ? Math.max(0, u.generated_at-bankedAt) : null;
      const ageNote=bankedAge !== null && bankedAge >= 60 ? ' · banked list read '+ago(bankedAge) : '';
      const live=credits.filter(c=>c && at(c) > now).sort((a,b)=>at(a)-at(b)), total=live.reduce((n,c)=>n+count(c),0);
      nodes.push(noteNode(source.name+' · '+(total ? total+' available' : 'none banked')+ageNote));
      for (const c of live) {
        const known=at(c) !== Infinity, left=known ? at(c)-now : null, urgent=known && left < 86400;
        const clears=Array.isArray(c.clears) && c.clears.length ? 'clears '+c.clears.map(k=>CLEARS[k] || String(k).replace(/_/g,' ')).join(' + ') : '';
        const held=c.paused || c.usable_now === false ? 'held · not usable right now' : '';
        nodes.push(meterNode({dot:urgent ? 'urgent' : true,label:(count(c) > 1 ? count(c)+'× ' : '')+(known ? minuteStamp(at(c)) : 'expiry unknown'),
          percent:known ? 'in '+span(left) : '',
          sub:[urgent ? '⚠ use it within 24 h or lose it' : '',clears,held],flag:urgent ? 'urgent' : '',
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
  //   comment=Context view's OpenCode Manager meter: the newest measured assistant call's input + cache read + cache write + output + reasoning against that model's window, read from the live Room manager row's recorded context, with its basis and as-of time; unknown never becomes zero or a blocker, and it is a separate row from Claude's gauge and the account allotments.,
  // ]
  function ocManagerMeter(t) {
    const c=t.context, selected=mid(t) === state.selected, label=t.title || mid(t);
    if (!c || c.state !== 'measured' || !Number.isSafeInteger(c.occupancy_tokens) || c.occupancy_tokens < 0)
      return meterNode({known:'false',label,selected,percent:'—',sub:c ? 'context '+c.state+(c.reason ? ': '+String(c.reason).slice(0,120) : '') : 'context not recorded'});
    const used=c.occupancy_tokens, window=c.window_tokens, share=window ? Math.min(100,100*used/window) : null;
    const at=Number.isFinite(c.measured_at) && c.measured_at > 0 ? ' · as of '+clockTime(c.measured_at) : '';
    return meterNode({known:used === null ? 'false' : window ? 'true' : 'tokens',fill:share,label,selected,
      percent:share === null ? '—' : Math.round(share)+'%',
      amount:tokenCount(used)+' / '+(window ? tokenCount(window) : '?'),
      sub:'OpenCode · newest recorded call',
      title:'OpenCode context '+used.toLocaleString('en-US')+' tokens'+
        (window ? ' of '+window.toLocaleString('en-US')+(share !== null ? ' ('+share.toFixed(1)+'%)' : '') : ' · window unknown')+at});
  }
  function managerMeter(t) {
    const c=t.context, selected=mid(t) === state.selected;
    const engine=engineOf(t), label=(t.title || mid(t))+(t.account?.label ? ' · login '+t.account.label : '');
    const stateWord=openManager(t) ? '' : t.state ? t.state+' · ' : '';
    if (!c || c.state !== 'measured' || !Number.isSafeInteger(c.occupancy_tokens) || c.occupancy_tokens < 0)
      return meterNode({known:'false',label,selected,percent:'—',sub:stateWord+(c && c.state !== 'measured' ? 'context '+c.state+(c.reason ? ': '+String(c.reason).slice(0,120) : '') : 'context not recorded')});
    const tokens=c.occupancy_tokens, window=c.window_tokens, share=window ? Math.min(100,100*tokens/window) : null;
    const at=Number.isFinite(c.measured_at) && c.measured_at > 0 ? ' · as of '+clockTime(c.measured_at) : '';
    return meterNode({known:window ? 'true' : 'tokens',fill:share,label,selected,percent:share === null ? '—' : Math.round(share)+'%',
      amount:tokenCount(tokens)+' / '+(window ? tokenCount(window) : '?'),
      sub:stateWord+(engine === 'antigravity' ? 'Neon' : engine === 'claude' ? 'Claude' : engineLabel(engine)),
      title:'Context '+tokens.toLocaleString('en-US')+' tokens'+(window ? ' of '+window.toLocaleString('en-US')+' ('+share.toFixed(1)+'%)' : ' · window unknown')+at+
        ' · newest recorded call'});
  }
  // @beacon[
  //   id=opc-pane@renderPhoneContext,
  //   slice_labels=opc-pane,opc-neon-usage,
  //   kind=ast,
  //   comment=Phone Context composes live Room Manager meters and the default normalized usage reply including all Neon accounts and active Claude banked resets while the account controllers retain their viewed quota. Saved figures and named read failures stay visible without any selection or native action.,
  // ]
  function renderContext() {
    if (state.view !== 'context') return;
    fillMeters($('context-managers'),contextRows().map(managerMeter));
    const ocSection=$('context-opencode'); if (ocSection) fillMeters(ocSection,ocContextRows().map(ocManagerMeter));
    const u=state.usage, now=Date.now()/1000;
    const neonSection=$('neon');
    if (neonSection) fillMeters(neonSection, window.OCAccounts?.neonRows ? window.OCAccounts.neonRows(u,now) :
      [noteNode('Neon: unknown — this page has no Neon renderer; reload the App.')]);
    const waiting=!u ? (state.usageError ? 'Allotments unavailable: '+state.usageError : 'Reading allotments…') : 'Reading allotments…';
    // Both subscription controllers own their viewed login; no default/late poll can repaint it.
    window.OCAccounts?.get($('account'))?.paintQuota();
    window.OCChatGPTAccounts?.get($('chatgpt-account'))?.paintQuota();
    fillMeters($('banked'),bankedResetNodes(u,now,waiting));
    const failed=state.usageError;
    $('usage-status').parentNode.dataset.stale=String(!!failed);
    text($('usage-status'),(failed ? 'Last refresh failed: '+failed+' · ' : '')+
      (u ? 'Usage reply at '+new Date(u.generated_at*1000).toLocaleString() : 'Reading the providers…')+
      (u?.saved_error ? ' · saved readings unavailable: '+u.saved_error : ''));
  }
  // @beacon[
  //   id=opc-pane@phoneReadUsage,
  //   slice_labels=opc-pane,opc-neon-usage,
  //   kind=ast,
  //   comment=Requests the default normalized usage reply for phone Context and Manager chips validating version and backend. Accepted replies remain visible after named HTTP failures and the next poll or click retries without a retired refresh query.,
  // ]
  async function phoneReadUsage(force=false) {
    if (state.usageBusy || (!force && Date.now() < (state.usageNext || 0))) return;
    state.usageBusy=true;
    try {
      const response=await fetch('/api/usage',{cache:'no-store',credentials:'same-origin'});
      let data=null; try { data=JSON.parse(await response.text()); } catch (_) { data=null; }
      if (!response.ok || !data || data.schemaVersion !== 1 || data.backend !== 'usage')
        throw new Error((data && (data.error || data.status)) || ('HTTP '+response.status));
      state.usage={...data,receivedAt:Date.now()}; state.usageError=null;
    } catch (e) { state.usageError=e.message; notice('Usage read failed: '+e.message,true,'usage-status'); }
    finally { state.usageBusy=false; state.usageNext=Date.now()+USAGE_MS; }
    renderContext(); renderList(); // the chips' quota shading follows the same reading
  }
  async function phoneReadContexts() {
    await phoneLoadManagers();
    renderContext();
  }


  // @beacon[
  //   id=opc-host-callers@phoneManager.poll,
  //   slice_labels=opc-host-callers,opc-v2-toggle,
  //   kind=ast,
  //   comment=Phone poll clock: refreshes #m-managers from GET /api/v2/managers (5 s cadence), re-reads the selected Manager's live Room session from GET /api/v2/sessions/<sid> (cache no-store), refreshes usage/context meters on their existing cadence; V2 Programs, Conversation, and Rounds run their own direct-mount pollers. No retired route, no RAM freshness gate and no timer budget is consulted.,
  // ]
  async function poll() {
    if (state.pollBusy) return;
    state.pollBusy=true;
    try {
      if (Date.now() >= (state.nextList || 0)) {
        state.nextList=Date.now()+5000;
        await phoneLoadManagers();
      }
      if (state.view === 'programs' || state.view === 'glimpse') return;
      if (state.selected) await refreshRoomState(state.selected);
      if (state.view === 'context') {
        if (Date.now() >= (state.usageNext || 0)) void phoneReadUsage();
        renderContext();
        return;
      }
      if (state.view === 'chat' && Date.now() >= (state.stripUsageNext || 0)) { state.stripUsageNext=Date.now()+STRIP_USAGE_MS; void phoneReadUsage(); }
    } finally { state.pollBusy=false; }
  }
  const PHONE_VIEWS=['chat','programs','context','glimpse'];
  // The composer (and Refine setup below it) stays under every view; body[data-view] lets the keyboard shell lay out as Chat's
  // or as the dock (m.css). Switching to another view lowers the keyboard, whichever view it goes to (Wispr keeps listening;
  // ⌨ brings it back); Chat asked for while it is already showing (Read ›, Show in conversation) keeps it, as before.
  // @beacon[
  //   id=opc-pane@showPhoneView,
  //   slice_labels=opc-pane,opc-view,opc-v2-programs,
  //   kind=ast,
  //   comment=The phone view switch preserves Manager draft and existing keyboard controls across Chat, direct-mounted V2 Programs, Context (opened from the top ⋯ menu), and View, whose expand button shows only there and whose expanded state ends as View is left, attaching m.html's single opcReadAloud.openViewDocument to #m-glimpse-frame beside shown() and updating V2 Programs and Conversation visibility cleanly with zero iframes for Programs.,
  // ]
  function showPhoneView(view) {
    if (!PHONE_VIEWS.includes(view)) view='chat';
    stripLog?.record('view-request:'+view);
    setMaximized(null); setMoreMenu(false); setChatMenu(false); setTopMenu(false); closeTune(); setRounds(false);
    if (view !== state.view) $('draft').blur();
    state.view=view; document.body.dataset.view=view;
    if (view !== 'glimpse') setViewExpanded(false);
    if ($('view-expand')) $('view-expand').hidden=view !== 'glimpse';
    $('chat-view').hidden=view !== 'chat'; $('programs').hidden=view !== 'programs'; $('context').hidden=view !== 'context';
    $('glimpse').hidden=view !== 'glimpse';
    for (const name of PHONE_VIEWS) $('view-'+name)?.setAttribute('aria-pressed',String(view === name));
    $('view-'+view)?.scrollIntoView?.({block:'nearest',inline:'nearest'});
    v2ConvCtrl?.setVisible?.(view === 'chat');
    v2ProgramsCtrl?.setVisible?.(view === 'programs');
    renderTarget();
    const attachViewReadAloud=()=>{
      try {
        const win=$('glimpse-frame')?.contentWindow;
        win?.opcAppMetadata?.scriptsReady?.().then(()=>{
          try {
            if (win.opcGlimpseView?.attachReadAloud && globalThis.opcReadAloud?.openViewDocument) {
              win.opcGlimpseView.attachReadAloud(docSpec=>
                globalThis.opcReadAloud.openViewDocument(docSpec,{doc:document,settings:phoneReadAloudSettings}));
            }
          } catch (_) { /* report navigation */ }
        });
      } catch (_) { /* report navigation */ }
    };
    if (view === 'programs') {
      v2ProgramsCtrl?.setActiveSession?.(activeV2SessionId());
    } else if (view === 'glimpse') {
      const frame=$('glimpse-frame');
      if (!frame._opcRefreshVisibility) {
        frame._opcRefreshVisibility=true;
        frame.addEventListener('load',()=>{
          try{frame.contentWindow?.opcGlimpseView?.shown?.(state.view==='glimpse');}catch(_){/* report navigation */}
          attachViewReadAloud();
        });
        attachViewReadAloud();
      }
      if (!frame.getAttribute('src')) frame.src=globalThis.opcSource?.frameUrl?.('/glimpse.html') ?? '/glimpse.html';
    } else if (view === 'context') {
      state.nextList=0; state.usageNext=0; renderContext();
      void phoneReadUsage();
      void window.OCAccounts?.get($('account'))?.refresh(false);
      void window.OCChatGPTAccounts?.get($('chatgpt-account'))?.refresh();
      void poll();
    } else { state.nextList=0; void poll(); }
    try { $('glimpse-frame').contentWindow?.opcGlimpseView?.shown?.(view==='glimpse'); } catch (_) { /* lazy frame or report */ }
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
  //   comment=Owns the phone keyboard shell and strip, in every view: in Chat as before, outside Chat as the dock (m.css: the same lifecycle, the page keeps its width with no strip, the view's panel exactly filling the screen above the composer at home from the composer block fit() publishes, ⌄ blurring; no strip drag, reading-line hold or frame scroll writes there). ⌨ (resume, synchronously inside its tap's own trusted pointerup and click, its pointerdown cancelled so the draft keeps any focus it has): never a blur, the caret and the box's inner scroll go to the draft's end, then focus() for WebKit to raise the keyboard; the shell follows the measured keyboard, not any focus (the dismissal stays remembered, so iOS's own refocus at the tap moves nothing, until fit() sees the visual viewport shrink below its height at the tap, then opens at home with the end pinned), so a tap that brings no keyboard leaves ⌨ and no strip. Focus opens at the draft's existing position without rewrapping its text; measured viewport contraction brings it home. Home reached with the keyboard (an opening at home, ⌨'s included, or a tap's shell meeting it as the frame resizes) holds through the keyboard's settling until Dan's own press, wheel or touch (homePin): a scroll of the frame he did not make (iOS's own as the keyboard rises) no longer takes it off home, so every later resize brings the box home, as the reply sheet follows the visual viewport. After contraction, FULL viewport height ends the shell even if activeElement stays the draft; that dismissal survives late focus notifications until a fresh draft press or measured keyboard reopening. Viewport-only reopening keeps the prior reading line and the last unobscured document position, not the keyboard-panned window. No guessed keyboard height, timer or forced focus/blur. stripScroll joins frame, conversation and rows above, downward flicks resting at home; native lower-row slides still reveal the views. Independently preserves the conversation's current top reading line at every shell boundary and after fit/viewport/page-scroll, with visualViewport.pageTop less window.scrollY for WebKit and Chrome; real intent releases it and Following pins the end. Draft end-pin only follows actual size/pan changes, never the focus tap; navigation, scrolling, selection, mid-text input or blur releases it, and earlier carets in tall editors stay native. Composer/top-row (its ⋯ menu's items too)/Latest/rounds-sheet presses, a conversation ☆ or ● and the ★ sheet's keep geometry through blur and viewport changes until their tap is done, and whatever ends the tap always ends the press: its click (heard in the capture phase, before a handler such as ●'s or ☆'s can stop it), the action row's lift (wireTapOnLift acts there or declines it, and a declined lift gets no click), any touch lift beyond a tap's slop (liftStayed, the keyboard's pan reset allowed for), cancellation or the next press elsewhere; so a press whose click never comes no longer holds the keyboard-up frame after the keyboard has gone. A blur during the press that no focus followed ends the shell at its release, even with the draft still reported active. wireTapOnLift alone owns action-row lift activation. No synthetic view activation or iOS scroll reversal. A change of the page's own width (a rotation, an iPad's window; never a height, never the shell's narrowing) makes the line last remembered as the conversation scrolled the held line (widthChanged), kept through every later resize with no timer, unless Following or Dan's own scroll is moving (nothing written then); a conversation off the screen waits for Chat's return. Its handle gives the part of the conversation on the screen and retakes the held reading line after a deliberate jump (phoneShowTurn). Diagnostics expose measured keyboard dismissal plus press (its control and age)/home/hold and scroll writers.,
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
    // A finger on a text-box button (or its release link), a top-row button (its ⋯ menu's items too), Latest or the rounds sheet holds the shell until that tap is done: no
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
      if (shell && event.target.closest?.('#m-composer button, #m-composer a, .m-top-nav button, #m-latest, #m-rounds, #m-messages .v2-mark-btn, #m-messages .v2-read-btn, #m-messages .v2-reply-btn, #m-messages .m-reply, #m-messages .m-star, #m-messages .m-read')) {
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
    for (const node of [$('composer'),$('top'),$('latest'),$('rounds'),$('messages')].filter(Boolean)) node.addEventListener('pointercancel',letGo);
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
  //   id=opc-pane@setViewExpanded,
  //   slice_labels=opc-pane,opc-view,
  //   kind=ast,
  //   comment=The top row's Expand / Contract button, shown only in View: body data-view-expand hides everything under the top row but View (the text box, its buttons, the draft chips, Refine setup; m.css) and lowers the keyboard, with the top row kept; the same button puts it all back, the draft untouched. The opposite of View's own Maximize (phoneViewMaximized: the top row away, the text box kept); with both on the document has the whole screen. Not kept: leaving View ends it (showPhoneView).,
  // ]
  function setViewExpanded(on) {
    const now=!!on && state.view === 'glimpse', was=document.body.dataset.viewExpand === 'true', button=$('view-expand');
    if (now) document.body.dataset.viewExpand='true'; else delete document.body.dataset.viewExpand;
    if (button) {
      const label=now ? 'Contract View' : 'Expand View';
      button.innerHTML=now ? CONTRACT : EXPAND;
      button.setAttribute('aria-pressed',String(now)); button.setAttribute('aria-label',label);
      button.title=label+(now ? ': bring the text box back' : ': hide the text box, so the document fills the page under this row');
    }
    if (now === was) return now;
    if (now) $('draft').blur();
    updatePhoneViewport(); thumbStrip?.sync(); fitDraft();
    return now;
  }
  // @beacon[
  //   id=opc-pane@phoneViewMaximized,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=View maximized by its own button (its frame calls parent.opcViewMaximized): body data-view-max, so while View is the tab the top bar and tabs go (m.css) and View takes their room, with the text box and its buttons kept under it, Dan's dictation box while reading (the top row's Expand, setViewExpanded, is the other way round). Not a panel maximize (setMaximized): the page keeps its ordinary layout and keyboard shell. The lightbox's whole screen (opcViewImmersive) may take over meanwhile; View asks again when it closes and whenever the View tab is shown.,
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

  async function loadModelCatalog() {
    try {
      const metadata=globalThis.opcAppMetadata;
      if (!metadata || typeof metadata.ready !== 'function') throw new Error('opcAppMetadata is not loaded (app-metadata.js)');
      const payload=await metadata.ready();
      if (!payload || typeof payload !== 'object' || !payload.models || typeof payload.models !== 'object') throw new Error('GET /api/app/metadata answered no models');
      state.catalog=payload.models; state.catalogError=null;
      if (typeof payload.commit === 'string' && /^[0-9a-f]{40}$/.test(payload.commit)) state.companionCommit=payload.commit;
    } catch (e) { state.catalog=null; state.catalogError=e?.message || String(e); }
    paintModelCatalog();
  }
  function paintModelCatalog() {
    const runtime=newRuntime();
    applyPhoneNativeChoices(runtime);
    if ($('tune-models')) renderTuneModels('claude',null);
    newChoice();
  }
  // @beacon[
  //   id=opc-pane@phoneStart,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Start the phone's one composer, shared V2 views and live Room loop. Restore selection, draft and settings; fill models from metadata. Wire the existing menus and View expansion, with the native emergency checkbox change projecting its armed state on the Send row's ⋯. Reply keeps its explicit-target delivery; conversation and keyboard owners stay unchanged.,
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
    showSetup(); fitDraft(); setMaximized(null);
    compactDraft.addEventListener('change',fitDraft);
    if (new URLSearchParams(location.search).get('thumbdebug') === '1') startStripLog();
    wirePasteSelection();
    $('paste').addEventListener('click',()=>{const pasting=phonePaste(); setMoreMenu(false); return pasting;}); // the clipboard read starts first
    for (const key of Object.keys(EXTRAS)) $(key+'-toggle').addEventListener('click',()=>setExtra($(EXTRAS[key]).hidden ? key : null));
    $('original-copy').addEventListener('click',()=>void copyOriginal());
    for (const view of PHONE_VIEWS) $('view-'+view).addEventListener('click',()=>showPhoneView(view));
    // ⋯ at the top row's right end (setTopMenu): a choice closes the menu first (capture), then runs its own handler.
    $('top-more')?.addEventListener('click',()=>setTopMenu($('top-menu').hidden));
    $('top-menu')?.addEventListener('click',event=>{ if (event.target.closest?.('button')) setTopMenu(false); },true);
    // A tap inside View's frame never reaches this page's own pointerdown: the frame taking the focus closes the menu.
    window.addEventListener('blur',()=>{ if (document.activeElement?.tagName === 'IFRAME') setTopMenu(false); });
    $('view-expand')?.addEventListener('click',()=>setViewExpanded(document.body.dataset.viewExpand !== 'true'));
    setViewExpanded(false);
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
    // as each Refine button's did. A choice closes the menu first (capture), then runs.
    $('refine-menu').addEventListener('click',()=>refiningPill() ? void phoneRefine() : setRefineMenu($('refine-choices').hidden));
    $('refine-choices').addEventListener('click',()=>setRefineMenu(false),true);
    $('refine').addEventListener('click',()=>void phoneRefine());
    $('refine-break').addEventListener('click',()=>void phoneRefine('break'));
    $('send').addEventListener('click',()=>void phoneSend());
    $('send-target')?.addEventListener('change',()=>renderTarget());
    for (const [id,mode] of [['ras-refine','refine'],['ras-break','break']])
      $(id).addEventListener('click',()=>{ if (!$(id).disabled) return phoneRefineAndSend(mode); });
    $('structure-pass').addEventListener('click',()=>coreStructure());
    $('structure-send').addEventListener('click',()=>coreStructure(true));
    $('more').addEventListener('click',()=>setMoreMenu($('more-menu').hidden));
    document.querySelector('[data-away-emergency]')?.addEventListener('change',event=>{
      $('more').dataset.emergency=String(event.target.checked);
    });
    // ⋯ → ★ Rounds & Starred opens the unified V2 Rounds+Starred bottom sheet at All scope.
    $('stars-open')?.addEventListener('click',()=>phoneStarred('all'));
    // The Edit Note window (note-editor.js; the Programs frame and V2 Conversation/Rounds open it here).
    globalThis.opcNoteEditor?.configure({sheet:true,setup:'Chat → Refine setup (under the text box)',awake:holdScreenAwake,
      notify:(text,error)=>notice(text,error)});
    globalThis.opcMarksNote=(text,error)=>notice(text,error);
    // Reply owns pills on this same page core. Its adapter goes directly to the explicit-target phone Send.
    const replySession=t=>{ const id=mid(t), e=engineOf(t); return id ? (e ? e+':'+id : id) : null; };
    globalThis.opcReply?.configure({sheet:true,setup:'Chat → Refine setup (under the text box)',prefix:NS+'replies:',host:{
      target:()=>{ const t=state.target; if (!t) return null; return {session:replySession(t),name:t.title || 'the Manager'}; },
      origin:()=>state.target ? {...state.target} : null,
      managerPair(session) {
        const bare=typeof session === 'string' && session.includes(':') ? session.split(':',2)[1] : session;
        const row=state.managers[0], here=state.managers.find(t=>replySession(t) === session || mid(t) === bare) ||
          (state.target && (replySession(state.target) === session || mid(state.target) === bare) ? state.target : null);
        const choice=t=>({session:replySession(t),names:managerNames(t),row:t});
        return here && row ? {here:choice(here),current:choice(row)} : null;
      },
      async managerOrigin(row) { return {...row,scope:'main'}; },
      deliver:phoneSendDelivery}});
    $('interrupt').addEventListener('click',()=>void phoneInterrupt());
    $('older-move').addEventListener('click',()=>void phoneMoveToCurrent());
    $('status-history').addEventListener('click',()=>setMoreMenu(false)); // status-toast.js opens the log without changing the draft
    $('recheck').addEventListener('click',()=>{setMoreMenu(false); void phoneRecheck();});
    $('refine-view').addEventListener('click',()=>void phoneRefineView());
    $('teams').addEventListener('click',()=>setMoreMenu(false));  // teams-break.js opens its popover
    $('rv-close').addEventListener('click',closeRefineView);
    $('pair-device').addEventListener('click',()=>{
      globalThis.opcPairing?.openPairingModal();
      if (typeof globalThis.opcPairing?.openPairingModal !== 'function') notice('Device pairing is unavailable: pairing.js did not load.',true);
    });
    $('reconnect-btn').addEventListener('click',()=>void phoneReconnect());
    $('close-session-btn').addEventListener('click',()=>void phoneCloseSession());
    // The model/thinking sheet: a fresh touch outside it (not the hold's own lift) or Close dismisses it.
    $('tune-close').addEventListener('click',closeTune);
    $('tune-backdrop').addEventListener('pointerdown',event=>{event.preventDefault(); closeTune();});
    $('tune-apply').addEventListener('click',()=>void phoneApplyTune());
    for (const [group,key] of [['tune-efforts','effort'],['tune-models','model']])
      $(group).addEventListener('click',event=>pickTune(key,event.target.closest?.('button')?.dataset.value));
    // ⋯ in the chat row (setChatMenu): its launch items close it as they open (or close) their forms.
    $('chat-more').addEventListener('click',()=>setChatMenu($('chat-menu').hidden));
    $('new').addEventListener('click',()=>{ setChatMenu(false); return $('new-form').hidden ? void phoneOpenNewManager() : setNewForm(false); });
    $('new-sub')?.addEventListener('click',()=>{ setChatMenu(false); return $('sub-form').hidden ? void phoneOpenNewSub() : setSubForm(false); });
    $('new-close').addEventListener('click',()=>setNewForm(false));
    $('sub-close')?.addEventListener('click',()=>setSubForm(false));
    $('first-save').addEventListener('click',()=>void saveFirstMessages(false));
    $('first-restore').addEventListener('click',()=>void saveFirstMessages(true));
    $('new-form').addEventListener('submit',event=>{event.preventDefault(); void phoneLaunchNewBox();});
    $('sub-form')?.addEventListener('submit',event=>{event.preventDefault(); void phoneLaunchNewSub();});
    mountLaunchComposers();
    $('new-runtime').addEventListener('change',()=>{showRuntimePanels();});
    for (const id of ['new-model','new-effort']) for (const kind of ['input','change'])
      $(id).addEventListener(kind,()=>{$(id).dataset.chosen='1'; newChoice();});
    // The menu closes on any tap outside it; Escape closes the menu, then the View, then New Manager.
    document.addEventListener('pointerdown',event=>{if (!$('more-menu').hidden && !event.target.closest?.('#m-more-menu, #m-more')) setMoreMenu(false);},true);
    document.addEventListener('pointerdown',event=>{if (!$('refine-choices').hidden && !event.target.closest?.('#m-refine-choices, #m-refine-menu')) setRefineMenu(false);},true);
    document.addEventListener('pointerdown',event=>{if (!$('chat-menu').hidden && !event.target.closest?.('#m-chat-menu, #m-chat-more')) setChatMenu(false);},true);
    document.addEventListener('pointerdown',event=>{if ($('top-menu')?.hidden === false && !event.target.closest?.('#m-top-menu, #m-top-more')) setTopMenu(false);},true);
    document.addEventListener('keydown',event=>{
      if (event.key !== 'Escape') return;
      const addedMenu=Object.keys(ADDED).find(which=>$(which+'-more-menu')?.hidden === false || $(which+'-ras-menu')?.hidden === false);
      if (addedMenu) setAddedMenu(addedMenu); else if (roundsOpen()) setRounds(false); else if (!$('more-menu').hidden) setMoreMenu(false); else if (!$('refine-choices').hidden) setRefineMenu(false); else if (!$('chat-menu').hidden) setChatMenu(false); else if ($('top-menu')?.hidden === false) setTopMenu(false); else if (!$('tune').hidden) closeTune(); else if (!$('refine-sheet').hidden) closeRefineView(); else if (!$('new-form').hidden) setNewForm(false); else if ($('sub-form') && !$('sub-form').hidden) setSubForm(false);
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
    document.addEventListener('visibilitychange',()=>{
      if (!document.hidden) void refreshAfterWake();
    });
    window.addEventListener('online',()=>void refreshAfterWake());
    setInterval(()=>{if (!document.hidden) { void poll(); renderOlder(); }},1000);
    await loadModelCatalog();
    ensureSendTargetOptions();
    await poll();
  }
  registerPhoneComposers();
  composer.subscribe(()=>composerProblem(null,mainPill(),'paint'));
  return {start:phoneStart,loadManagers:phoneLoadManagers,selectManager,bindManager,readChat:()=>v2ConvCtrl?.refresh?.(true),observeState:()=>refreshRoomState(state.selected),refreshRoomState,
    paste:phonePaste,refine:()=>phoneRefine(),refineBreak:()=>phoneRefine('break'),send:()=>phoneSend(),refineSend:phoneRefineAndSend,interrupt:phoneInterrupt,reconnect:phoneReconnect,closeSession:phoneCloseSession,recheck:phoneRecheck,refineView:phoneRefineView,closeRefineView,poll,showView:showPhoneView,
    readContexts:phoneReadContexts,readUsage:phoneReadUsage,quotaShade,openNewManager:phoneOpenNewManager,launchManager:phoneLaunchNewBox,openNewSub:phoneOpenNewSub,launchNewSub:phoneLaunchNewSub,first:phoneFirst,latest:phoneLatest,
    openSession:phoneOpenSession,openInView:phoneOpenInView,programPosition:phoneProgramPosition,revealSession:phoneRevealSession,turnAt,showTurn:phoneShowTurn,rounds:setRounds,
    leaveViewer,openTune:phoneOpenTune,closeTune,applyTune:phoneApplyTune,readTune,maximize:setMaximized,viewImmersive:phoneViewImmersive,viewMaximized:phoneViewMaximized,viewExpanded:setViewExpanded,state,
    starred:phoneStarred,showItem:phoneShowItem,conversationKey,pillUnread,
    v2Direct:()=>({marks:v2MarksClient,conv:v2ConvCtrl,rounds:v2RoundsCtrl,programs:v2ProgramsCtrl}),
    // Pure rules for the targeted Node checks: engine identity, Room row mapping, send target and control evidence.
    rules:{engineOf,mid,formatModelLabel,createdMs,managerOrder,managerNames,viewerSession,recordedManager,managerChat,managerRow,sessionTarget,v2CanonicalId,selectedSendableManager,ensureSendTargetOptions,sendBodyFor,sendTargetValue,sendTargetLabel,deliveryTargetOf,phoneDiagnosticReport}};
})(document.currentScript?.conversationDependencies);
document.currentScript?.conversationDependencies?.observe?.(phoneManager);
// handle-links.js: a handle tapped here (Chat) opens in the View tab, its conversation turn the root.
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
// Global Starred shortcut opens the unified V2 Rounds & Starred bottom sheet at All.
globalThis.opcStarredList=scope=>phoneManager.starred(scope || 'all');
globalThis.opcPillUnread=()=>phoneManager.pillUnread();

phoneManager.start();
