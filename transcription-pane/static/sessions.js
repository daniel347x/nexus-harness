/* Desktop V2 direct-mount shell adapter (Programs, Conversation, unified Rounds+Starred).
 * One editor/target receiver and one server mailbox remain authoritative. */
(() => {
  'use strict';
  const DEFAULT_LIMITS = Object.freeze({ pageBytes: 65536, maxWindowBytes: 2097152, maxResidentRows: null, checkpoints: 32 });
  const SELECTION_ROLE_FIELDS = ['role', 'displayRole', 'ocRole', 'kind'];
  const SELECTION_PROG_RE = /^[A-Z0-9]{6}$/;
  function selectionLib() {
    const plain = v => !!v && typeof v === 'object' && !Array.isArray(v);
    const txt = v => typeof v === 'string' && v !== '' ? v : null;
    const viewIdOf = id => { const s = plain(id) ? id : {}; return txt(s.projection) && txt(s.sessionKey) ? s.projection + ':' + s.sessionKey + ':' + (s.scope || '') + ':' + (s.leaf || '') : null; };
    const roleFactsOf = facts => {
      if (!plain(facts)) return { role: 'unknown', provenance: null, isManager: false, isMain: false };
      const rec = plain(facts.roleFacts) ? facts.roleFacts : null;
      let r = null, prov = null;
      if (rec && txt(rec.role) && rec.role !== 'unknown') { r = rec.role; prov = typeof rec.provenance === 'string' ? rec.provenance : null; }
      else { for (const f of SELECTION_ROLE_FIELDS) { if (txt(facts[f]) && facts[f] !== 'unknown') { r = facts[f]; prov = typeof facts.roleSource === 'string' ? facts.roleSource : f; break; } } }
      if (r === null) r = 'unknown';
      if (txt(facts.agentId) || r.toLowerCase() === 'subagent') r = 'subagent';
      const sl = facts.scopeLabel;
      return { role: r, provenance: prov, isManager: r.toLowerCase() === 'manager', isMain: rec && typeof rec.isMain === 'boolean' ? rec.isMain : !txt(facts.agentId) && (sl === undefined || sl === null || sl === 'main') };
    };
    const describe = (facts, identity = {}) => {
      const s = plain(facts) ? facts : {}, g = plain(s.descriptor) ? s.descriptor : null;
      if (g && txt(g.sessionKey)) return { viewId: g.viewId ?? null, sessionKey: g.sessionKey, roleFacts: roleFactsOf({ roleFacts: g.roleFacts }), program: g.program ?? null, title: g.title ?? null, label: g.label ?? null };
      const w = plain(identity) ? identity : {};
      return { viewId: viewIdOf(w), sessionKey: w.sessionKey !== undefined ? w.sessionKey : null, roleFacts: roleFactsOf(s), program: typeof s.program === 'string' && SELECTION_PROG_RE.test(s.program) ? s.program : null, title: txt(s.title), label: txt(s.label) };
    };
    const createConversationSelection = ({ present, targetOwner } = {}) => {
      let seq = 0, rev = 0, lastPressAt = 0;
      const attached = new Map();
      const begin = (kind = 'view') => { seq++; if (kind === 'manager') rev++; lastPressAt = Date.now(); return { id: seq, kind, selectionRevision: rev, at: lastPressAt }; };
      const current = intent => !intent || intent.id === seq;
      const openTarget = async (target, { readOnly = false, intent = null, manager = false, reload = false } = {}) => {
        const useIntent = intent || begin(manager ? 'manager' : 'view');
        if (!current(useIntent)) return { outcome: 'superseded', intent: useIntent };
        let selectionRevision = useIntent.selectionRevision;
        if (manager && (!Number.isSafeInteger(selectionRevision) || selectionRevision < 1 || useIntent.kind !== 'manager')) {
          rev++;
          selectionRevision = rev;
          useIntent.selectionRevision = selectionRevision;
        }
        const opening = present?.({ phase: 'open', target, readOnly, intent: useIntent, reload });
        if (manager && current(useIntent) && targetOwner?.choose) {
          targetOwner.choose({ target, intent: useIntent, selectionRevision });
        }
        const out = await opening;
        if (manager && current(useIntent) && (!out || out.outcome !== 'superseded') && targetOwner?.settle) {
          targetOwner.settle({ target, intent: useIntent, selectionRevision });
        }
        return out ?? { outcome: 'presented', intent: useIntent };
      };
      return {
        begin, current,
        snapshot: () => ({ intent: { id: seq, selectionRevision: rev }, selectionRevision: rev, lastPressAt, attached: [...attached.keys()] }),
        attached: id => attached.has(id), attach: (id, m) => attached.set(id, m), detach: id => attached.delete(id),
        chooseManager: (t, o = {}) => openTarget(t, { ...o, readOnly: false, manager: true }),
        chooseView: (t, o = {}) => openTarget(t, { ...o, manager: false }),
      };
    };
    return { viewIdOf, roleFactsOf, describe, createConversationSelection };
  }

  const HOST_EXEC_ID = /^(?:cc|agy)-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
  const OPENCODE_ID = /^ses_[A-Za-z0-9]{8,64}$/;
  const HISTORY_KEY = /^(?:claude:cc-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:\/agent-[A-Za-z0-9_-]{1,256})?|antigravity:[a-z]+-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|opencode:ses_[A-Za-z0-9]{8,64})$/;
  // Same-snapshot V2 module list: loaded once from /src/companion/<commit>/v2/ when the page carries the
  // companion commit meta, else directly from /v2/. Module global checked before loading its script.
  const V2_SCRIPTS = Object.freeze([
    ['markdown.js', 'v2RenderMarkdown'],
    ['v2-marks-client.js', 'opcV2Marks'],
    ['v2-programs-pane.js', 'opcV2Programs'],
    ['v2-conversation-core.js', 'opcV2Conversation'],
    ['v2-rounds-pane.js', 'opcV2Rounds'],
  ]);
  const SIDE_WIDTH = 'pane_sidebar_width', SIDE_DEFAULT = 34, SIDE_MIN = 16, SIDE_MAX = 70;
  // The page's column dividers (sideDivider): Programs from the left, and Rounds/View measured from the right.
  const COLUMNS = Object.freeze({
    side: { divider: 'sessions-divider', property: '--side-width', key: SIDE_WIDTH, initial: SIDE_DEFAULT, min: SIDE_MIN, max: SIDE_MAX, state: 'sideWidth' },
    view: { divider: 'view-divider', property: '--view-width', key: 'pane_view_width_v1', initial: 40, min: 16, max: 70, state: 'viewWidth', fromRight: true },
    rounds: { divider: 'rounds-divider', property: '--rounds-width', key: 'pane_rounds_width_v1', initial: 34, min: 16, max: 70, state: 'roundsWidth', fromRight: true },
  });
  // This tab's last accepted Inspect and the conversation it was clicked in (sessionStorage: survives a reload, not the tab).
  const HELD_CALL = 'pane_tool_held';
  // Visibility-gated UI display-refresh cadence for the selected target's Room session read (the same 3 s cadence
  // the direct-mounted V2 panes use); it is a display refresh only, never a state clock or retry loop.
  const TARGET_DISPLAY_REFRESH_MS = 3000;

  const ref = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(value);
  const bytes = value => new TextEncoder().encode(value).length;
  const id = () => globalThis.crypto?.randomUUID?.() || ('history-' + Date.now() + '-' + Math.random().toString(36).slice(2));
  const PANE_TAB_ID = globalThis.opcPaneTabId ??= id(); // diagnostics only, one id per page load, never stored

  // @beacon[
  //   id=opc-pane@createClaudeHistory,
  //   slice_labels=opc-pane,opc-codenomad-tools,opc-v2,opc-v2-programs,
  //   kind=ast,
  //   comment=Desktop V2 direct-mount shell adapter (Programs, Conversation, unified Rounds+Starred) reading each selected session and Manager target fresh from Room (GET /api/v2/sessions/<exact id>, cache no-store): same-snapshot V2 module loading, Desktop Send/Refine target handoff that ends solely by its own ACK, transport error or newer selection, visibility-gated periodic UI display refresh of the selected target's Room session, pure local tool unhold, dynamic model catalog population from opcAppMetadata, View/Dictation/Reply/Read-Aloud/Note-Editor/Tool-Inspector callbacks, restored #quota-bar/#standing-agents/#sessions-notice seams, visible read errors, and zero V1 sidebar/inventory/marks/list polling or retired target-authority calls.,
  // ]
  function createClaudeHistory(doc = document, { reader, clock: timers } = doc.currentScript?.conversationDependencies || {}) {
    const hostClock = timers || globalThis, Date = hostClock.Date || globalThis.Date;
    const selLib = selectionLib();
    const { roleFactsOf, describe, viewIdOf } = selLib;
    const fetch = reader ? reader.fetch.bind(reader) : (...args) => globalThis.fetch(...args);
    const setTimeout = timers ? timers.setTimeout?.bind(timers) : (...args) => globalThis.setTimeout(...args),
      clearTimeout = timers ? timers.clearTimeout?.bind(timers) : (...args) => globalThis.clearTimeout(...args),
      setInterval = timers ? timers.setInterval?.bind(timers) : (...args) => globalThis.setInterval(...args);
    const $ = name => doc.getElementById(name), clientId = id();
    const v2Direct = !!$('v2-programs-host') || !!$('v2-conv-host') || !!$('v2-rounds-host');
    let v2MarksClient = null, v2ProgramsCtrl = null, v2ConvCtrl = null, v2RoundsCtrl = null;
    const view = doc.defaultView, parentEditor = view?.frameElement?.id === 'claude-sessions-frame' && view.parent !== view ? view.parent : null;
    const origin = view?.origin || view?.location?.origin;

    const state = {
      session: null, scope: null, leaf: null, target: null, generation: 0,
      held: storedHeld(), callTurns: new Map(),
      targetAction: null, targetSequence: 0, targetRoomId: null, channel: null, blocked: false,
      viewOnly: null, viewOn: false,
      v2SelectedId: null, v2PendingJump: null,
      noticeTimer: null,
      programsVisible: null, programsPageHidden: false,
      programsPaneShown: !doc.documentElement?.classList?.contains('hide-sidebar') && !view?.frameElement?.closest?.('[hidden]'),
    };
    let lastTargetIntentOk = false;
    let targetDisplayBusy = false;

    const selection = selLib.createConversationSelection({
      present: presentSelection,
      targetOwner: { choose: chooseTarget, settle: settleTarget },
    });

    function message(name, text, error = false) {
      const n = $(name);
      if (!n) return;
      n.textContent = text;
      n.dataset.error = String(error);
      if (name === 'target-status') n.hidden = !text;
    }
    function reportSessionError(text) {
      const msg = String(text || 'session read failed');
      notice(msg, true);
      try { v2ConvCtrl?.setStatus?.(msg); } catch (_) { /* conversation pane not mounted yet */ }
      message('target-status', msg, true);
    }
    function reportManagersError(err) {
      reportSessionError('Managers read failed (/api/v2/managers): ' + (err?.message || String(err)));
    }
    function storedHeld() {
      try {
        const v = JSON.parse(doc.defaultView?.sessionStorage?.getItem(HELD_CALL) || 'null');
        return v && ref(v.epoch) && Number.isSafeInteger(v.revision) && typeof v.conversation === 'string' ? v : null;
      } catch (_) { return null; }
    }
    function holdIn(held) {
      state.held = held;
      try {
        const s = doc.defaultView?.sessionStorage;
        if (held) s?.setItem(HELD_CALL, JSON.stringify(held));
        else s?.removeItem(HELD_CALL);
      } catch (_) { /* this tab only; a reload forgets it */ }
    }
    function clock(seconds) {
      if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) return '';
      const d = new Date(seconds * 1000), hms = d.toTimeString().slice(0, 8);
      return d.toDateString() === new Date(Date.now()).toDateString() ? hms : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) + ' ' + hms.slice(0, 5);
    }
    // Dan's full turn time: "Mon, Dec 4th, 2026 3:07 PM ET" in the browser's zone.
    function fullTime(seconds, { timeOnly = false, timeZone } = {}) {
      if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) return '';
      try {
        const parts = {};
        for (const p of new Intl.DateTimeFormat('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit', hour12: true, timeZoneName: 'short', ...(timeZone ? { timeZone } : {}) }).formatToParts(new Date(seconds * 1000))) parts[p.type] = p.value;
        const day = Number(parts.day), suffix = day % 100 >= 11 && day % 100 <= 13 ? 'th' : ['th', 'st', 'nd', 'rd'][day % 10] || 'th';
        const zone = String(parts.timeZoneName || '').replace(/^([ECMP])[SD]T$/, '$1T');
        const time = parts.hour + ':' + parts.minute + ' ' + String(parts.dayPeriod || '').toUpperCase() + (zone ? ' ' + zone : '');
        return timeOnly ? time : `${parts.weekday}, ${parts.month} ${day}${suffix}, ${parts.year} ${time}`;
      } catch (_) { return clock(seconds); }
    }
    async function pageTransport(url, options = {}, responseLimit = DEFAULT_LIMITS.pageBytes) {
      const response = await fetch(url, { ...options, cache: 'no-store' });
      let text = '';
      if (response.body?.getReader) {
        const rdr = response.body.getReader(), decoder = new TextDecoder('utf-8', { fatal: true }); let total = 0;
        try {
          while (true) {
            const part = await rdr.read(); if (part.done) break; total += part.value.byteLength;
            if (total > responseLimit) throw new Error('history response limit; not cropped');
            text += decoder.decode(part.value, { stream: true });
          }
          text += decoder.decode();
        } catch (e) {
          try { await rdr.cancel(); } catch (_) { /* the stream is already closed by the failed read */ }
          throw e;
        }
      } else {
        text = await response.text();
        if (bytes(text) > responseLimit) throw new Error('history response limit; not cropped');
      }
      return { ok: response.ok, status: response.status, text: () => text };
    }
    function classifyTransport(httpStatus, body) {
      const http = Number.isInteger(httpStatus) ? httpStatus : 0;
      const plain = !!body && typeof body === 'object' && !Array.isArray(body);
      if (body != null && !plain) return { outcome: 'unavailable', httpStatus: http, serverStatus: null, error: 'invalid protocol data' };
      const serverStatus = plain && typeof body.status === 'string' ? body.status : null;
      const error = plain && typeof (body.error || body.message) === 'string' ? (body.error || body.message) : null;
      const changed = new Set(['stale', 'stale-epoch', 'stale-generation', 'gap', 'reload-required', 'changed-index', 'generation', 'target-mismatch', 'view-only', 'exit']);
      let outcome = 'unavailable';
      if (serverStatus === 'missing' || http === 404) outcome = 'missing';
      else if (changed.has(serverStatus)) outcome = 'changedBinding';
      else if (http >= 200 && http < 300) outcome = 'ok';
      return { outcome, httpStatus: http, serverStatus, error };
    }
    async function json(url, options, responseLimit) {
      const response = await pageTransport(url, options, responseLimit), data = JSON.parse(await response.text());
      if (!response.ok) {
        const classified = classifyTransport(response.status, data && typeof data === 'object' ? data : null);
        const e = new Error((data && (data.error || data.message)) || ('HTTP ' + response.status));
        e.code = classified.httpStatus; e.status = classified.serverStatus;
        e.httpStatus = classified.httpStatus; e.serverStatus = classified.serverStatus; e.outcome = classified.outcome;
        throw e;
      }
      return data;
    }
    async function readRoomSession(sid) {
      if (typeof sid !== 'string' || !sid) throw new Error('an exact Room session id is required');
      const data = await json('/api/v2/sessions/' + encodeURIComponent(sid), { method: 'GET' });
      if (!data || data.ok !== true || !data.session || typeof data.session !== 'object') throw new Error('session read malformed for ' + sid);
      if (data.session.id !== sid) throw new Error('session read identity mismatch for ' + sid);
      return data;
    }

    // The engine is the explicit recorded field (Room session/manager rows carry engine or runtime; internal rows
    // carry backend/engine). Never guessed from an id prefix.
    function engineOf(row) {
      const raw = typeof row?.engine === 'string' ? row.engine : typeof row?.backend === 'string' ? row.backend : typeof row?.runtime === 'string' ? row.runtime : null;
      if (raw === null) return null;
      const e = raw.toLowerCase();
      if (e === 'neon') return 'antigravity';
      return e === 'opencode' || e === 'claude' || e === 'antigravity' ? e : null;
    }
    function isOpenCode(row) { return engineOf(row) === 'opencode'; }
    function isAntigravity(row) { return engineOf(row) === 'antigravity'; }
    function hostBackend(row) { return isAntigravity(row) ? 'antigravity' : 'claude'; }
    function archived(row) { return row?.storeRef === 'history' || row?.backend === 'history' || row?.copy === 'historical' || row?.archived === true; }
    function isManagerMeta(meta) {
      const r = String(meta?.role || '').toLowerCase();
      const k = String(meta?.kind || '').toLowerCase();
      return !!meta && (meta.is_manager === true || r === 'manager' || r === 'manager_sub' || k === 'manager');
    }
    function managerSendable(m) { return !!m && m.purge_state !== 'purged' && m.state !== 'ended'; }
    function openCodeManagerClaim(row) {
      return !!row && !archived(row) && (row.manager === true || row.is_manager === true || String(row.role || '').toLowerCase() === 'manager' || String(row.role || '').toLowerCase() === 'manager_sub' || String(row.kind || '').toLowerCase() === 'manager');
    }
    function openCodeManagerTarget(row) {
      return isOpenCode(row) && !row.managerIdentityChanged && row.target?.backend === 'opencode' &&
        row.target.sessionId === row.id && row.capabilities?.send === true ? row.target : null;
    }
    function role(row) {
      if (row?.parentUuid && row.role === 'subagent') return 'subagent';
      if (row?.source !== 'host') return 'history';
      const r = String(row.role || '').toLowerCase();
      if (r === 'manager' || r === 'manager_sub' || row.is_manager === true) return 'manager';
      return ['conductor', 'worker', 'helper', 'base'].includes(r) ? r : 'unknown';
    }
    function ended(row) {
      return !isOpenCode(row) && (row?.lifecycle === 'ended' || row?.lifecycle === 'sleeping' || row?.state === 'closed' ||
        ['exited', 'exited_draining', 'launch_failed', 'setup_failed', 'setup failed', 'stopped', 'collected'].includes(row?.state));
    }
    function goneRow(row) { return !isOpenCode(row) && (row?.gone === true || row?.cardPhase === 'gone' || row?.phase === 'gone'); }
    function reconnectable(row) {
      return !isOpenCode(row) && !goneRow(row) && row?.source === 'host' && row.trimmed !== true &&
        role(row) === 'manager' && ended(row) && row.capabilities?.reconnect === true;
    }
    function identityOf(row) {
      if (!row) return null;
      if (archived(row)) return 'history:' + row.key;
      if (isOpenCode(row)) return 'opencode:' + row.id;
      if (role(row) === 'subagent') return typeof row.agentId === 'string' ? 'sub:' + (row.parentUuid || row.parent) + ':' + row.agentId : 'ref:' + row.sessionRef;
      return row.source === 'host' && typeof row.executionId === 'string' ? 'host:' + row.executionId : 'native:' + row.source + ':' + (row.native_id || row.uuid || row.id);
    }
    function sessionName(row) { return row?.title || row?.sessionLabel || row?.id || row?.executionId || row?.uuid || ''; }

    function noteEditor() {
      if (globalThis.opcNoteEditor?.open) return globalThis.opcNoteEditor;
      try { return view?.parent && view.parent !== view && view.parent.opcNoteEditor?.open ? view.parent.opcNoteEditor : null; } catch (_) { return null; }
    }
    function notice(text, error = false) {
      const node = $('sessions-notice'); if (!node) return;
      clearTimeout(state.noticeTimer); node.hidden = !text; message('sessions-notice', text, error);
      if (text && !/…$/.test(text)) state.noticeTimer = setTimeout(() => { node.hidden = true; }, error ? 15000 : 6000);
    }
    if (globalThis.opcNoteEditor?.configure) globalThis.opcNoteEditor.configure({ notify: (text, error) => notice(text, error) });

    // ---- Fresh Room reads and Send/Refine target handoff (no browser authority cache)
    function refreshReplyDestination() {
      try { parentEditor?.opcReply?.refreshDestination?.(); } catch (_) { /* optional parent Reply pane */ }
    }
    function v2ManagerNamesOf(m) {
      return [m?.display_name, m?.manager_session, m?.tenure_title, m?.title].filter(Boolean);
    }
    // Room session meta (GET /api/v2/sessions/<sid>) -> the shell's session object. Engine is the explicit recorded
    // runtime and targetRef is the exact Room session id; anything Room does not carry stays null (never guessed).
    function sessionFromRoom(meta, { managerClaim = null, readOnly = false, copy = null } = {}) {
      if (!meta || typeof meta !== 'object') return null;
      const eng = engineOf(meta), sid = typeof meta.id === 'string' ? meta.id : '';
      if (!sid) return null;
      const isArchived = copy === 'historical' || meta.copy === 'historical' || meta.archived === true;
      if (eng === 'opencode') {
        const given = { ...meta, id: sid, engine: 'opencode', ...(isArchived ? { copy: 'historical', archived: true } : {}) };
        if (typeof managerClaim === 'string') given.managerClaim = managerClaim;
        else if (readOnly || isArchived) given.managerClaim = null;
        const session = openCodeSession(given);
        if (given.managerClaim === null) session.managerClaim = null;
        return session;
      }
      if (eng === 'claude' || eng === 'antigravity') {
        const purged = meta.purge_state === 'purged';
        const stopped = meta.live_state === 'stopped' || meta.ended_by_act === true || meta.state === 'closed';
        const processGone = meta.process === 'gone';
        const isMgr = isManagerMeta(meta);
        const lifecycle = purged ? 'ended' : processGone ? (isMgr ? 'sleeping' : 'ended') : stopped ? 'pending' : (meta.live_state === 'running' || meta.state === 'open') ? 'live' : null;
        const canTarget = !readOnly && !isArchived && isMgr;
        return {
          backend: eng, engine: eng, source: 'host', id: sid, executionId: sid,
          uuid: typeof meta.native_id === 'string' && meta.native_id ? meta.native_id : null,
          native_id: typeof meta.native_id === 'string' && meta.native_id ? meta.native_id : null,
          parentUuid: null, agentId: null,
          role: typeof meta.role === 'string' ? meta.role : null,
          kind: typeof meta.kind === 'string' ? meta.kind : null,
          is_manager: isMgr,
          title: meta.display_name || meta.title || meta.label || sid,
          sessionLabel: typeof meta.title === 'string' ? meta.title : (typeof meta.label === 'string' ? meta.label : null),
          lifecycle,
          liveState: typeof meta.live_state === 'string' ? meta.live_state : null,
          endedByAct: typeof meta.ended_by_act === 'boolean' ? meta.ended_by_act : null,
          purgeState: typeof meta.purge_state === 'string' ? meta.purge_state : null,
          state: typeof meta.state === 'string' ? meta.state : null,
          generation: Number.isSafeInteger(meta.generation) ? meta.generation : null,
          process: meta.process ?? null, shows: meta.shows ?? null, turn: meta.turn ?? null, turn_live: meta.turn_live === true,
          archived: isArchived,
          copy: isArchived ? 'historical' : 'live',
          capabilities: {
            nativeInput: canTarget && !purged && !stopped && !processGone,
            controls: canTarget && eng === 'claude' && !purged && !stopped,
            reconnect: canTarget && !purged && processGone,
          },
          scopes: [{ label: 'main', scopeRef: 'main' }],
          targetRef: canTarget ? sid : null,
          sessionRef: sid,
          managerClaim: null,
          roomMeta: meta,
        };
      }
      return null;
    }

    // @beacon[
    //   id=opc-pane@currentManager,
    //   slice_labels=opc-pane,opc-v2,
    //   kind=ast,
    //   comment=Read-only lookup for the older-Manager banner and desktop Reply over the fresh Room manager list already read by v2MarksClient.getManagers() (picks first m.is_primary else the first listed row, matching target sessionId/executionId): returns {id, backend, names, sendable, targetNames, isPrimary} for the banner, or {here, current} sendable choices for Reply; no authority cache and no session-list walk.,
    // ]
    function currentManager(target, forReply = false) {
      const mgrs = v2MarksClient?.getManagers?.() || [];
      const top = mgrs.find(m => m.is_primary) || mgrs[0] || null;
      if (!top) return null;
      const match = mgrs.find(m => m.id === target?.sessionId || m.id === target?.executionId) || null;
      if (forReply) {
        const toChoice = m => {
          if (!managerSendable(m)) return null;
          const eng = engineOf(m);
          if (eng === 'opencode') return { session: 'opencode:' + m.id, names: v2ManagerNamesOf(m), row: { backend: 'opencode', engine: 'opencode', id: m.id, title: v2ManagerNamesOf(m)[0] || m.id } };
          if (eng === 'claude' || eng === 'antigravity') return { session: eng + ':' + m.id, names: v2ManagerNamesOf(m), row: m };
          return null;
        };
        const here = toChoice(match), current = toChoice(top);
        return here && current ? { here, current } : null;
      }
      return {
        id: top.id,
        backend: engineOf(top),
        names: v2ManagerNamesOf(top),
        sendable: managerSendable(top),
        targetNames: match ? v2ManagerNamesOf(match) : null,
        isPrimary: top.is_primary === true,
      };
    }

    // Deliberate handoff to the current Manager (app.js moveToCurrentManager): an OpenCode Manager hands off
    // synchronously from the fresh Room manager list row (its validateOpenCodeManager and app.js's accept read
    // GET /api/v2/sessions/<sid> fresh); a Claude/Neon Manager returns a Promise<boolean> awaiting one fresh
    // GET /api/v2/sessions/<sid> Room read (no cached authority and no retired target route).
    function openCurrentManager(id) {
      const mgrs = v2MarksClient?.getManagers?.() || [];
      const top = mgrs.find(m => m.is_primary) || mgrs[0] || null;
      if (!top || top.id !== id || !managerSendable(top)) return false;
      lastTargetIntentOk = false;
      const eng = engineOf(top);
      if (eng === 'opencode') {
        showPane('conversation');
        syncV2Selection(id);
        const session = openCodeSession({ id, engine: 'opencode', title: v2ManagerNamesOf(top)[0] || id, role: 'manager', manager: true, is_manager: true });
        void browse(session);
        return parentEditor ? lastTargetIntentOk : true;
      }
      if (eng !== 'claude' && eng !== 'antigravity') return false;
      return (async () => {
        let room;
        try { room = await readRoomSession(id); }
        catch (e) { reportSessionError('Cannot open ' + id + ': ' + (e.message || e)); return false; }
        const meta = room.session;
        if (engineOf(meta) !== eng) { reportSessionError('Cannot open ' + id + ': recorded engine changed'); return false; }
        const row = sessionFromRoom(meta, { copy: room.copy });
        if (!row || !autoTargets(row)) return false;
        showPane('conversation');
        syncV2Selection(id);
        await browse(row);
        return parentEditor ? lastTargetIntentOk : true;
      })();
    }

    // ---- View, reveal, and pane visibility
    // @beacon[
    //   id=opc-pane@revealInList,
    //   slice_labels=opc-pane,opc-v2-programs,
    //   kind=ast,
    //   comment=Shows one session or program in the direct-mounted V2 Programs pane for View, unhiding the desktop sidebar when collapsed.,
    // ]
    function revealInList(key) {
      if (!v2ProgramsCtrl) return false;
      if (doc.documentElement?.classList?.contains('hide-sidebar')) revealPane('sidebar');
      return !!v2ProgramsCtrl.revealSession(key);
    }
    function originOf(handle, node) {
      const where = node?.closest?.('#history') ? 'the conversation' : 'the sidebar';
      return { from: 'outside', where };
    }
    function conversationKey(session = state.session) {
      if (!session) return null;
      if (archived(session)) return HISTORY_KEY.test(session.key || '') ? session.key : null;
      const eng = engineOf(session);
      if (eng === 'opencode') return OPENCODE_ID.test(session.id || '') ? 'opencode:' + session.id : null;
      const sid = typeof session.id === 'string' ? session.id : (typeof session.executionId === 'string' ? session.executionId : null);
      if (!sid || !HOST_EXEC_ID.test(sid)) return null;
      if (role(session) === 'subagent') {
        const prefix = eng === 'antigravity' ? 'antigravity:' : 'claude:';
        return /^[A-Za-z0-9_-]+$/.test(session.agentId || '') ? prefix + sid + '/agent-' + session.agentId : null;
      }
      if (eng === 'antigravity') return 'antigravity:' + sid;
      if (eng === 'claude') return 'claude:' + sid;
      return null;
    }
    // @beacon[
    //   id=opc-pane@bindingIdentity,
    //   slice_labels=opc-pane,opc-conversation,
    //   kind=ast,
    //   comment=One binding identity for a conversation (descriptorOf, browse): the projection by archived, OpenCode, host or native; the C1 conversationKey; and the scope label of the given scope, else the session's main scope, else its first, else main.,
    // ]
    function bindingIdentity(session, scope = null, leaf = null) {
      const scopes = session?.scopes, chosen = scope || scopes?.find(s => s.label === 'main') || scopes?.[0];
      return {
        projection: archived(session) ? 'history' : isOpenCode(session) ? 'opencode' : session?.source === 'host' ? 'host' : 'native',
        sessionKey: conversationKey(session),
        scope: chosen?.label || 'main',
        leaf,
      };
    }
    function descriptorOf(s) { return { backend: isOpenCode(s) ? 'opencode' : hostBackend(s), history: archived(s), ...(s ? (s.descriptor || describe(s, bindingIdentity(s))) : {}) }; }
    function callTurn(callRef) { return ref(callRef) ? (state.callTurns.get(callRef) || null) : null; }
    function callStar() { return null; }

    // @beacon[
    //   id=opc-pane@sidebarOpenInView,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=This page's Open in View (handle-links.js calls it with the element pressed): opens the handle in this page's own View pane, falling back to parent opcOpenInView or one reused View tab.,
    // ]
    function openInView(handle, context = null) {
      const orig = originOf(handle, context?.node || null);
      if (openView(handle, orig)) return;
      try { const up = view?.parent && view.parent !== view ? view.parent.opcOpenInView : null; if (typeof up === 'function') return void up(handle, orig); } catch (_) { /* not our origin */ }
      view?.open?.('/glimpse.html?handle=' + encodeURIComponent(handle), 'opc-view');
    }
    function viewApi() { try { return $('desktop-view-frame')?.contentWindow?.opcGlimpseView || null; } catch (_) { return null; } }
    function viewShown() { return !!doc.documentElement?.classList?.contains('view-on'); }
    function revealPane(pane) {
      let up = null; try { up = view?.parent && view.parent !== view ? view.parent.opcRevealPane : null; } catch (_) { up = null; }
      if (typeof up === 'function') return void up(pane);
      if (pane === 'view') { doc.documentElement?.classList?.add('view-on'); viewChanged(); }
    }
    // @beacon[
    //   id=opc-view@desktop-view-visibility,
    //   slice_labels=opc-pane,opc-view,
    //   kind=ast,
    //   comment=Notifies the one shared View controller of current pane visibility and attaches the desktop Read Aloud owner on each toggle and late frame load; lazy loading and history resume retain their owners and no captured shown state render token or observer lives in this adapter.,
    // ]
    function viewChanged(resume = true) {
      const on = viewShown(), was = !!state.viewOn, frame = $('desktop-view-frame'); state.viewOn = on;
      $('pane-view')?.setAttribute('aria-pressed', String(on));
      const notify = () => viewApi()?.shown?.(viewShown());
      if (frame && !frame._opcRefreshVisibility) {
        frame._opcRefreshVisibility = true;
        frame.addEventListener?.('load', () => { notify(); attachDesktopViewReadAloud(); });
        attachDesktopViewReadAloud();
      }
      notify();
      if (!on || was || !frame?.setAttribute) return;
      if (!frame.getAttribute('src')) frame.src = (view?.opcSource?.frameUrl || globalThis.opcSource?.frameUrl)?.('/glimpse.html') ?? '/glimpse.html';
      else if (resume) void viewApi()?.resume?.();
    }
    // @beacon[
    //   id=opc-pane@desktopShowPane,
    //   slice_labels=opc-pane,opc-view,
    //   kind=ast,
    //   comment=Shows the desktop View through its existing visibility owner and shared shown notification; first show loads glimpse.html and later show can resume changed history. openView suppresses duplicate resume; conversation stays unchanged with no host-owned status observer.,
    // ]
    function showPane(pane, resume = true) {
      if (!$('desktop-view') || !$('desktop-view-frame')?.setAttribute) return false;
      if (pane !== 'view') return true;
      if (!resume) state.viewOn = true;
      if (viewShown()) viewChanged(resume); else revealPane('view');
      return true;
    }
    // @beacon[
    //   id=opc-pane@desktopOpenView,
    //   slice_labels=opc-pane,opc-view,
    //   kind=ast,
    //   comment=Desktop conversation and sidebar handle ingress: lazily load the shared View URL with its origin or pass it to the mounted controller then reveal that column (attaching the desktop Read Aloud owner via viewChanged) without a second history resume. The shared controller owns the pending render and latest-reply fence; conversation and Send stay separate.,
    // ]
    function openView(handle, orig = { from: 'outside' }) {
      const frame = $('desktop-view-frame'); if (!frame?.setAttribute || !$('desktop-view')) return false;
      if (!frame.getAttribute('src')) {
        const query = new URLSearchParams({ handle });
        for (const key of ['from', 'active', 'where']) if (typeof orig?.[key] === 'string' && orig[key]) query.set(key, orig[key]);
        if (orig?.turn) query.set('turn', JSON.stringify(orig.turn));
        const viewUrl = '/glimpse.html?' + query;
        frame.src = (view?.opcSource?.frameUrl || globalThis.opcSource?.frameUrl)?.(viewUrl) ?? viewUrl;
      } else if (viewApi()) void viewApi().openHandle(handle, 'node', orig);
      else frame.addEventListener('load', () => void viewApi()?.openHandle(handle, 'node', orig), { once: true });
      showPane('view', false);
      return true;
    }
    // @beacon[
    //   id=opc-pane@desktopShowTurn,
    //   slice_labels=opc-pane,opc-v2-conversation,
    //   kind=ast,
    //   comment=One read-only Show adapter for View and Find the writer: resolves the session id and delegates directly to v2ConvCtrl.jumpToTurn({ sessionId, subject, seq }) (or queues v2PendingJump until V2 mounts) without changing Send targets or drafts.,
    // ]
    function exactSessionIdOfDescriptor(d) {
      if (!d || typeof d !== 'object') return null;
      for (const key of ['sessionId', 'session_id', 'id', 'executionId']) {
        const value = d[key];
        if (typeof value === 'string' && (OPENCODE_ID.test(value) || HOST_EXEC_ID.test(value))) return value;
      }
      if (typeof d.key === 'string' && HISTORY_KEY.test(d.key)) {
        const fromKey = d.key.slice(d.key.indexOf(':') + 1);
        if (OPENCODE_ID.test(fromKey) || HOST_EXEC_ID.test(fromKey)) return fromKey;
      }
      return null;
    }
    async function showTurn(turn) {
      if (!v2Direct) return false;
      const sid = exactSessionIdOfDescriptor(turn?.session?.descriptor);
      if (!sid) return false;
      if (doc.documentElement?.classList?.contains('hide-conversation')) revealPane('conversation');
      void selectFromV2(sid, { readOnly: true });
      const subj = typeof turn.key === 'string' && turn.key.startsWith('turn:') ? turn.key : null;
      const seq = Number.isSafeInteger(turn.seq) ? turn.seq : null;
      if (v2ConvCtrl) v2ConvCtrl.jumpToTurn({ sessionId: sid, subject: subj, seq });
      else state.v2PendingJump = { sessionId: sid, subject: subj, seq };
      return true;
    }
    // @beacon[
    //   id=opc-pane@programsShown,
    //   slice_labels=opc-pane,opc-v2-programs,
    //   kind=ast,
    //   comment=Programs pane visibility boundary shared by desktop pane toggles, standing-agents.js (checks === false), and V2 Programs setVisible: updates stored pane state when given a boolean, notifies v2ProgramsCtrl, and returns the current boolean visibility.,
    // ]
    function programsShown(on) {
      if (typeof on === 'boolean') state.programsPaneShown = on;
      const visible = Boolean(state.programsPaneShown && !doc.hidden && !state.programsPageHidden);
      state.programsVisible = visible;
      if (v2ProgramsCtrl) v2ProgramsCtrl.setVisible(visible);
      return visible;
    }

    // ---- Selection & parent editor Send/Refine target handoff
    function selectionTarget() {
      if (isOpenCode(state.session)) return openCodeManagerTarget(state.session);
      return state.target;
    }
    function reset() {
      state.targetAction = null;
      state.targetRoomId = null;
      state.generation++; state.blocked = false;
      state.leaf = null; state.target = null;
    }
    function viewIdOfSession(session, scope, leaf) { return viewIdOf(bindingIdentity(session, scope, leaf)); }
    function autoTargets(session, scope) {
      scope = scope || session.scopes?.find(x => x.label === 'main') || session.scopes?.[0];
      return (!isOpenCode(session) && !archived(session) && parentEditor && !!scope && scope.label === 'main' &&
        session.source === 'host' && role(session) === 'manager' && (!ended(session) || reconnectable(session))) ||
        (isOpenCode(session) && !!session.managerClaim);
    }
    function chooseTarget({ target, intent, selectionRevision }) {
      const intended = isOpenCode(target.session) ? { backend: 'opencode', sessionId: target.session.id } :
        ref(target.session.targetRef) ? { backend: hostBackend(target.session), targetRef: target.session.targetRef } : null;
      if (intended && Number.isSafeInteger(selectionRevision)) {
        state.targetAction = null;
        lastTargetIntentOk = targetIntent(selectionRevision, intended);
      } else {
        lastTargetIntentOk = false;
      }
      if (isOpenCode(target.session)) {
        if (selection.attached(target.viewId) && viewIdOfSession(state.session, state.scope, state.leaf) === target.viewId)
          void validateOpenCodeManager(state.session, state.generation, { autoTarget: true, intent });
      } else if (ref(target.session.targetRef)) {
        useTarget(target.session.targetRef, true, target.session);
      }
    }
    function settleTarget({ target }) {
      if (!isOpenCode(target.session) && state.session === target.session && !target.session.targetRef && state.target && !state.targetAction)
        useTarget(state.target, true);
    }
    // @beacon[
    //   id=opc-pane@browse,
    //   slice_labels=opc-pane,opc-v2,
    //   kind=ast,
    //   comment=Desktop selection adapter: rejects superseded intents, hands auto-targeting Managers to the parent editor synchronously via selection.chooseManager -> opcTargetIntent + useTarget, and keeps read-only opens separate from Send targets.,
    // ]
    function browse(session, scope = null, leaf = null, { readOnly = false, intent = null, reload = false } = {}) {
      if (intent && !selection.current(intent)) return Promise.resolve({ outcome: 'superseded', intent });
      const identity = identityOf(session);
      if (readOnly) state.viewOnly = identity; else if (state.viewOnly && state.viewOnly !== identity) state.viewOnly = null;
      const viewOnly = state.viewOnly === identity;
      const s = scope || session.scopes?.find(x => x.label === 'main') || session.scopes?.[0];
      const target = { ...bindingIdentity(session, s, leaf), viewId: viewIdOfSession(session, s, leaf), session, shellScope: s, facts: session };
      target.facts = { ...session, descriptor: { ...describe(session, target), viewId: target.viewId, sessionKey: target.sessionKey } };
      return !viewOnly && autoTargets(session, s) ? selection.chooseManager(target, { intent, reload }) :
        selection.chooseView(target, { readOnly: viewOnly, intent, reload });
    }
    function presentSelection(p) {
      if (p.phase === 'descriptor') {
        if (state.session && viewIdOfSession(state.session, state.scope, state.leaf) === p.target.viewId) {
          state.session.descriptor = p.descriptor;
        }
      } else if (p.phase === 'open') {
        return presentView(p.target.session, p.target.shellScope || p.target.session.scopes?.[0], p.target.leaf, { readOnly: p.readOnly, intent: p.intent });
      }
    }
    // @beacon[
    //   id=opc-pane@presentView,
    //   slice_labels=opc-pane,opc-v2,
    //   kind=ast,
    //   comment=Presents a selected Claude, Neon, or OpenCode session in the direct-mounted V2 modules, clearing held tools, syncing V2 selection, and running OpenCode Manager Send validation when claimed — with zero V1 sidebar or Manager-family list polling.,
    // ]
    async function presentView(session, scope, leaf, { intent }) {
      const viewOnly = state.viewOnly === identityOf(session);
      for (const attachedId of selection.snapshot().attached) selection.detach(attachedId);
      reset();
      state.session = session;
      state.scope = scope || session.scopes?.find(x => x.label === 'main') || session.scopes?.[0] || null;
      if (ref(session.targetRef)) state.target = session.targetRef;
      unhold();
      syncV2Selection();
      state.leaf = leaf;
      const managerCheck = isOpenCode(session) && !!session.managerClaim ? validateOpenCodeManager(session, state.generation, { autoTarget: !viewOnly, intent }) : null;
      if (managerCheck) await managerCheck;
      if (!selection.current(intent)) return { outcome: 'superseded' };
    }

    // @beacon[
    //   id=opc-pane@openCodeSession,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Builds the viewer's OpenCode session object from an exact Room ses_ id or Room-derived row descriptor: explicit opencode engine, one main scope, zero Claude identity fields, and managerClaim from the caller or the row's recorded Manager facts (validated by a fresh GET /api/v2/sessions/<sid> read).,
    // ]
    function openCodeSession(rowOrId) {
      const given = rowOrId && typeof rowOrId === 'object' ? rowOrId : null, sid = given ? given.id : rowOrId;
      if (typeof sid !== 'string' || !OPENCODE_ID.test(sid)) throw new Error('not an OpenCode session id: ' + String(sid).slice(0, 80));
      const fact = key => typeof given?.[key] === 'string' && given[key] ? given[key] : null;
      const claimed = openCodeManagerClaim(given);
      const claim = typeof given?.managerClaim === 'string' || given?.managerClaim === null ? given.managerClaim
        : claimed ? 'row' : typeof rowOrId === 'string' ? 'id' : null;
      return {
        backend: 'opencode', engine: 'opencode', source: 'opencode', id: sid, sessionRef: sid, scopes: [{ label: 'main', scopeRef: 'main' }],
        capabilities: { history: false, nativeInput: false, controls: false, subagents: false, reconnect: false },
        title: fact('display_name') || fact('title') || sid, agent: fact('agent'), model: fact('model'), directory: fact('directory'), parentId: fact('parentId') || fact('parent'),
        busy: typeof given?.busy === 'boolean' ? given.busy : null,
        program: /^[A-Z0-9]{6}$/.test(given?.program || '') ? given.program : null,
        role: typeof given?.role === 'string' && given.role ? given.role : null,
        kind: typeof given?.kind === 'string' && given.kind ? given.kind : null,
        manager: null, target: null, managerClaim: claim, managerError: null, managerIdentityChanged: false,
        ocRole: typeof given?.ocRole === 'string' ? given.ocRole : null,
      };
    }
    function openCodeManagerData(room, sid) {
      const meta = room?.session;
      return !!meta && room.ok === true && engineOf(meta) === 'opencode' && meta.id === sid;
    }
    function applyOpenCodeManager(session, meta, { autoTarget = false } = {}) {
      const managerRow = isManagerMeta(meta);
      // Send to a stopped unpurged OpenCode Manager resumes it through POST /api/send (spec [ap:40QKKD] §4.3);
      // only purge_state === 'purged' refuses Send, while controls need a running row.
      const purged = meta.purge_state === 'purged';
      const stopped = meta.live_state === 'stopped' || meta.state === 'closed';
      const resumable = managerRow && !purged;
      const running = resumable && !stopped;
      session.manager = { ...meta };
      session.liveState = typeof meta.live_state === 'string' ? meta.live_state : null;
      session.purgeState = typeof meta.purge_state === 'string' ? meta.purge_state : null;
      session.target = resumable ? { backend: 'opencode', sessionId: session.id } : null;
      session.capabilities = {
        ...session.capabilities,
        send: resumable,
        control: running,
        context: false,
      };
      session.ocRole = managerRow ? 'manager' : session.ocRole;
      session.managerError = null; session.managerReadError = null; session.managerReadAt = Date.now();
      if (typeof meta.display_name === 'string' && meta.display_name) session.title = meta.display_name;
      else if (typeof meta.title === 'string' && meta.title) session.title = meta.title;
      if (typeof meta.model === 'string' && meta.model) session.model = meta.model;
      if (typeof meta.agent === 'string' && meta.agent) session.agent = meta.agent;
      if (typeof meta.directory === 'string' && meta.directory) session.directory = meta.directory;
      if (Number.isFinite(meta.created_at)) session.createdAt = meta.created_at;
      if (autoTarget && parentEditor && !state.targetAction && openCodeManagerTarget(session)) useTarget(session.target, true);
      return true;
    }
    // @beacon[
    //   id=opc-pane@validateOpenCodeManager,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Fresh Room-session validation of an OpenCode Manager by its exact Room id (GET /api/v2/sessions/<sid>, cache no-store): only the current selection intent and mounted session may adopt the recorded Manager facts or reach the parent editor handoff; a deliberate choice that finds no Manager withdraws through opcTargetIntent with its own selectionRevision and reports the read error visibly.,
    // ]
    async function validateOpenCodeManager(session, generation, { autoTarget = true, intent = null } = {}) {
      try {
        const room = await readRoomSession(session.id);
        if (generation !== state.generation || state.session !== session || (intent && !selection.current(intent))) return false;
        if (!openCodeManagerData(room, session.id)) throw new Error('OpenCode session identity mismatch');
        const meta = room.session;
        if (!isManagerMeta(meta)) {
          session.managerError = 'not a Manager session';
          session.target = null;
          session.capabilities = { ...session.capabilities, send: false, control: false, context: false };
          if (autoTarget && intent && selection.current(intent)) targetIntent(selection.snapshot().selectionRevision, null);
          return false;
        }
        const applied = applyOpenCodeManager(session, meta, { autoTarget });
        if (autoTarget && intent && selection.current(intent) && !openCodeManagerTarget(session))
          targetIntent(selection.snapshot().selectionRevision, null);
        return applied;
      } catch (e) {
        if (generation === state.generation && state.session === session && (!intent || selection.current(intent))) {
          session.managerError = String(e.message || e).slice(0, 200);
          session.managerReadError = session.managerError;
          if (autoTarget && intent && selection.current(intent)) targetIntent(selection.snapshot().selectionRevision, null);
          reportSessionError('OpenCode Manager read failed: ' + (e.message || e));
        }
        return false;
      }
    }
    // @beacon[
    //   id=opc-pane@openOpenCode,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Desktop OpenCode entry point: builds an OpenCode session object and routes through browse with the caller's read-only and intent policy.,
    // ]
    async function openOpenCode(rowOrId, { readOnly = false, intent = null } = {}) {
      let session;
      try { session = openCodeSession(rowOrId); } catch (e) { notice('Cannot open that OpenCode conversation: ' + e.message, true); return; }
      return browse(session, null, null, { readOnly, intent });
    }

    // @beacon[
    //   id=opc-pane@roundsHost,
    //   slice_labels=opc-rounds,opc-pane,opc-v2,opc-v2-toggle,
    //   kind=ast,
    //   comment=Updates direct-mounted V2 Rounds pane visibility on desktop pane toggles (zero iframe, zero V1 rounds outline work).,
    // ]
    function roundsHost() {
      const on = !!parentEditor && !!doc.documentElement?.classList?.contains('rounds-on');
      if (v2Direct) {
        if (v2RoundsCtrl) v2RoundsCtrl.setVisible(on);
        if (on) syncV2Selection();
      }
    }

    // @beacon[
    //   id=opc-pane@unhold,
    //   slice_labels=opc-pane,opc-codenomad-tools,
    //   kind=ast,
    //   comment=Pure local tool unhold: once a different conversation shows, clears this tab's stored held-call record for the previous conversation and, when a parent tool inspector exposes a local unhold, releases its held call; zero network requests.,
    // ]
    function unhold() {
      if (!state.session) return;
      const here = identityOf(state.session), own = state.held;
      if (own && own.conversation !== here) holdIn(null);
      let pane = null;
      try { pane = doc.defaultView?.parent?.opcToolInspector || globalThis.opcToolInspector || null; } catch (_) { pane = null; }
      if (!pane) return;
      const held = typeof pane.held === 'function' ? pane.held() : null;
      const heldId = held && typeof held.sessionId === 'string' ? held.sessionId : null;
      if (!heldId) return;
      const heldConversation = held.backend === 'opencode' ? 'opencode:' + heldId : 'host:' + heldId;
      if (heldConversation !== here && typeof pane.unhold === 'function') pane.unhold();
    }

    function finishTarget(text, error) { state.targetAction = null; message('target-status', text, error); }
    function targetIntent(selectionRevision, target) {
      try { return parentEditor?.opcTargetIntent?.({ clientId, selectionRevision, target }) === true; } catch (_) { return false; }
    }
    function postTarget(a) {
      if (!a.live()) return;
      a.sent = true;
      const payload = a.backend === 'opencode' ?
        { schemaVersion: 1, type: 'target', clientId, editorId: a.editorId, actionId: a.id, actionRevision: a.sequence, targetRevision: a.targetRevision, backend: 'opencode', sessionId: a.target.sessionId, ...(a.automatic ? { automatic: true } : {}) } :
        { schemaVersion: 1, type: 'target', clientId, editorId: a.editorId, actionId: a.id, actionRevision: a.sequence, targetRevision: a.targetRevision, targetRef: a.target, ...(a.backend === 'antigravity' ? { backend: 'antigravity' } : {}), ...(a.automatic ? { automatic: true } : {}) };
      parentEditor.postMessage(payload, origin);
    }
    function targetMessage(event) {
      const m = event.data, a = state.targetAction; if (!a || !m || m.schemaVersion !== 1) return;
      const direct = event.source === parentEditor && parentEditor && event.origin === origin;
      const startup = direct && m.type === 'presence' && m.clientId === null && m.requestId === null;
      if (m.clientId !== clientId && !startup) return;
      if (event.source && !direct) return;
      if (m.type === 'presence' && (m.requestId === a.id || startup) && typeof m.editorId === 'string' && m.editorId.length <= 128 && Number.isSafeInteger(m.targetRevision)) {
        a.editors.add(m.editorId);
        if (direct && !a.sent) { a.editorId = m.editorId; a.targetRevision = m.targetRevision; postTarget(a); }
      } else if (direct && a.sent && m.type === 'ack' && m.editorId === a.editorId && m.actionId === a.id && m.actionRevision === a.sequence && typeof m.applied === 'boolean') {
        if (m.pending === true && a.automatic && !m.applied) { message('target-status', m.reason || 'Connecting · checking the selected Manager again'); return; }
        finishTarget((m.applied ? (String(m.reason).startsWith('Ready:') ? '' : 'Ready: ') : 'Target not applied: ') + (m.reason || 'explicit parent editor ACK') +
          (a.editors.size > 1 ? ' · another pane tab is open; ' + (m.applied ? 'target applied here only' : 'no other tab was targeted') : ''), !m.applied);
        void refreshTargetDisplay();
      }
    }
    // @beacon[
    //   id=opc-pane@useClaudeTarget,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Integrated viewer addresses only its actual same-origin parent editor; BroadcastChannel discovers duplicate tabs without carrying target authority. Posts the target on the first direct presence; the handoff ends solely by its own ACK, a transport error, or a newer selection (no timer), keeping Claude/Neon targetRef and OpenCode full ids strictly separated.,
    // ]
    function useTarget(target = selectionTarget(), automatic = false, forSession = state.session) {
      if (!automatic) state.viewOnly = null;
      const oc = isOpenCode(forSession), manager = oc ? openCodeManagerTarget(forSession) : null;
      if (oc && !manager) { message('target-status', 'Not a Send/Refine target: an OpenCode conversation is view-only here; the editor keeps its current target (OpenCode Send mode is unchanged).'); return; }
      const destination = oc ? manager : target;
      if (!destination || (state.blocked && !automatic)) return;
      if (!parentEditor) { message('target-status', 'Target not applied: standalone sessions is read-only. Use the sessions panel inside the pane you want to target.', true); return; }
      const action = { id: id(), sequence: ++state.targetSequence, backend: oc ? 'opencode' : hostBackend(forSession), target: destination, identity: identityOf(forSession), executionId: oc ? null : (forSession?.executionId || null), automatic, editorId: null, editors: new Set(), sent: false };
      state.targetAction = action;
      state.targetRoomId = oc ? destination.sessionId : (forSession?.id || forSession?.executionId || null);
      const live = () => state.targetAction === action && (action.backend === 'opencode' ?
        isOpenCode(state.session) && openCodeManagerTarget(state.session)?.sessionId === action.target.sessionId :
        !isOpenCode(state.session) && identityOf(state.session) === action.identity);
      action.live = live;
      message('target-status', automatic ? 'Connecting to ' + (forSession?.title || forSession?.id || forSession?.uuid) + ' · checking Send target' : 'Waiting for this parent editor; target not yet applied');
      const hello = { schemaVersion: 1, type: 'hello', clientId, requestId: action.id };
      parentEditor.postMessage(hello, origin);
      try { state.channel?.postMessage(hello); } catch (_) { /* optional duplicate discovery only */ }
      void refreshTargetDisplay();
    }

    // ---- Visibility-gated UI display refresh of the selected target's Room session (Desk D-628)
    // While the page is visible and a target is selected, reads GET /api/v2/sessions/<exact id> (cache no-store)
    // directly from Room on the same 3 s UI display-refresh cadence the V2 panes use, on visibilitychange -> visible,
    // on target change and after any press/ACK. No long-poll hold, no cursor/since parameter and no backoff loop; a
    // failed read is shown in the target status line.
    function cardStateFromRoom(meta) {
      const purged = meta.purge_state === 'purged';
      const stopped = meta.live_state === 'stopped' || meta.ended_by_act === true || meta.state === 'closed';
      const isMgr = isManagerMeta(meta);
      const lifecycle = purged ? 'ended' : meta.process === 'gone' ? (isMgr ? 'sleeping' : 'ended') : stopped ? 'pending' : (meta.live_state === 'running' || meta.state === 'open') ? 'live' : null;
      return {
        generation: Number.isSafeInteger(meta.generation) ? meta.generation : null,
        role: typeof meta.role === 'string' ? meta.role : null,
        gone: false,
        lifecycle,
        state: typeof meta.shows === 'string' ? meta.shows : null,
        liveState: { process: meta.process ?? null, turn: meta.turn ?? null, shows: meta.shows ?? null, live_state: meta.live_state ?? null, ended_by_act: meta.ended_by_act ?? null, purge_state: meta.purge_state ?? null, context_tokens: meta.context?.occupancy_tokens ?? null, context_window: meta.context?.window_tokens ?? null, context_at: meta.context?.measured_at ?? null },
      };
    }
    function deliverTargetSession(room) {
      const meta = room.session, host = parentEditor;
      if (!host || !meta) return;
      if (typeof host.opcApplyTargetSession === 'function') { host.opcApplyTargetSession(room); return; }
      if (typeof host.applyClaudeCard === 'function') host.applyClaudeCard({ ...meta }, cardStateFromRoom(meta), room);
    }
    async function refreshTargetDisplay() {
      const sid = state.targetRoomId;
      if (!sid || doc.hidden || targetDisplayBusy) return;
      targetDisplayBusy = true;
      try {
        if (parentEditor && typeof parentEditor.refreshRoomState === 'function') {
          // The host composer's own visibility-gated display refresh: it reads GET /api/v2/sessions/<sid>
          // (cache no-store) and /api/v2/managers from Room and repaints its target card (renderTarget).
          const res = await parentEditor.refreshRoomState(sid);
          if (state.targetRoomId !== sid) return;
          if (res && res.ok === false) message('target-status', 'Target session read failed: ' + ((res.errors && res.errors.join(' · ')) || 'unknown error'), true);
          else { const node = $('target-status'); if (node && /^Target session read failed/.test(node.textContent || '')) message('target-status', '', false); }
          return;
        }
        const room = await readRoomSession(sid);
        if (state.targetRoomId !== sid) return;
        deliverTargetSession(room);
      } catch (e) {
        if (state.targetRoomId === sid) message('target-status', 'Target session read failed: ' + (e.message || e), true);
      } finally { targetDisplayBusy = false; }
    }

    // ---- Desktop column dividers
    // @beacon[
    //   id=opc-pane@sideDivider,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The page's column widths for sideDivider (pointer capture, Left/Right, Home/End): Programs from the left and Rounds/View from the right, each a percent of main in its own CSS variable, clamped and remembered in this browser.,
    // ]
    function setSideWidth(value, save = false, column = COLUMNS.side) {
      const c = column, main = $(c.divider)?.parentNode, width = Math.max(c.min, Math.min(c.max, Number.isFinite(value) ? value : c.initial));
      state[c.state] = width; main?.style?.setProperty?.(c.property, width + '%');
      $(c.divider)?.setAttribute?.('aria-valuenow', String(Math.round(width)));
      if (save) try { doc.defaultView?.localStorage?.setItem(c.key, String(Math.round(width * 10) / 10)); } catch (_) { /* display preference only */ }
      return width;
    }
    function sideDivider(column = COLUMNS.side) {
      const c = column, divider = $(c.divider), sign = c.fromRight ? -1 : 1; if (!divider?.addEventListener) return;
      let stored = null; try { stored = Number(doc.defaultView?.localStorage?.getItem(c.key)); } catch (_) { stored = null; }
      setSideWidth(stored || c.initial, false, c);
      divider.setAttribute('aria-valuemin', String(c.min)); divider.setAttribute('aria-valuemax', String(c.max));
      let drag = null;
      const finish = () => { if (!drag) return; drag = null; divider.classList.remove('dragging'); doc.body?.classList?.remove('side-dragging'); setSideWidth(state[c.state], true, c); };
      divider.addEventListener('pointerdown', event => {
        if (event.button !== 0) return; event.preventDefault(); divider.focus?.();
        try { divider.setPointerCapture?.(event.pointerId); } catch (_) { /* drag still works inside the divider */ }
        drag = { id: event.pointerId, x: event.clientX, width: state[c.state] }; divider.classList.add('dragging'); doc.body?.classList?.add('side-dragging');
      });
      divider.addEventListener('pointermove', event => {
        if (!drag || drag.id !== event.pointerId) return;
        const total = divider.parentNode?.getBoundingClientRect?.().width; if (total) setSideWidth(drag.width + sign * (event.clientX - drag.x) / total * 100, false, c);
      });
      divider.addEventListener('pointerup', finish); divider.addEventListener('pointercancel', finish); divider.addEventListener('lostpointercapture', finish);
      divider.addEventListener('keydown', event => {
        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') { event.preventDefault(); setSideWidth(state[c.state] + sign * (event.key === 'ArrowLeft' ? -2 : 2), true, c); }
        else if (event.key === 'Home' || event.key === 'End') { event.preventDefault(); setSideWidth(event.key === 'Home' ? c.min : c.max, true, c); }
      });
    }

    // ---- Launch model suggestions from the one App metadata payload (GET /api/app/metadata -> models)
    function modelCatalogSlice() {
      const meta = globalThis.opcAppMetadata;
      if (!meta || typeof meta.get !== 'function') throw new Error('opcAppMetadata is unavailable');
      const payload = meta.get();
      const models = payload && typeof payload === 'object' ? payload.models : null;
      if (!models || typeof models !== 'object') throw new Error('GET /api/app/metadata carries no models catalog');
      return models;
    }
    function neonModelLabel(label) {
      const text = String(label || '').trim();
      if (!text) return '';
      return /confirmed at setup/i.test(text) ? text : text + ' (confirmed at setup)';
    }
    function populateLaunchModels(runtime) {
      const listEl = $('claude-new-models'), noteEl = $('claude-new-models-note'), modelEl = $('claude-new-model'), effortEl = $('claude-new-effort');
      const showNote = (text, error = false) => { if (!noteEl) return; noteEl.textContent = text; noteEl.dataset.error = String(error); };
      if (listEl && typeof listEl.replaceChildren === 'function') listEl.replaceChildren();
      let catalog;
      try { catalog = modelCatalogSlice(); }
      catch (e) {
        if (modelEl?.dataset) modelEl.dataset.runtime = runtime;
        showNote('models not known', true);
        notice('models not known: the model catalog (/api/app/metadata) did not answer — ' + (e.message || String(e)), true);
        return;
      }
      if (runtime === 'opencode') { showNote(''); return; }
      const addOption = (value, label) => {
        if (!value || !listEl) return;
        const option = doc.createElement('option');
        option.value = value;
        option.textContent = label || value;
        listEl.append(option);
      };
      const setDefaults = block => {
        if (modelEl && !modelEl.dataset?.chosen && modelEl.dataset?.runtime !== runtime && typeof block?.launch_default?.model === 'string' && block.launch_default.model) modelEl.value = block.launch_default.model;
        if (modelEl?.dataset) modelEl.dataset.runtime = runtime;
        if (effortEl && !effortEl.dataset?.chosen && effortEl.dataset?.runtime !== runtime && typeof block?.launch_default?.effort === 'string' && block.launch_default.effort) effortEl.value = block.launch_default.effort;
        if (effortEl?.dataset) effortEl.dataset.runtime = runtime;
      };
      if (runtime === 'antigravity') {
        const block = catalog.antigravity;
        const models = block && typeof block === 'object' ? block.models : null;
        if (!models || typeof models !== 'object' || !Object.keys(models).length) { showNote('models not known', true); return; }
        for (const [modelId, spec] of Object.entries(models)) {
          const label = spec && typeof spec.label === 'string' && spec.label ? spec.label : modelId;
          addOption(modelId, neonModelLabel(label));
        }
        setDefaults(block);
        showNote('Neon models: confirmed at setup');
        return;
      }
      const block = catalog.claude_max;
      if (!block || typeof block !== 'object') { showNote('models not known', true); return; }
      const suggestions = Array.isArray(block.launch_suggestions) ? block.launch_suggestions : [];
      for (const suggestion of suggestions) {
        if (typeof suggestion === 'string') addOption(suggestion, suggestion);
        else if (suggestion && typeof suggestion.id === 'string' && suggestion.id) addOption(suggestion.id, typeof suggestion.label === 'string' && suggestion.label ? suggestion.label : suggestion.id);
      }
      setDefaults(block);
      showNote(suggestions.length ? '' : 'models not known', !suggestions.length);
    }
    function wireModelCatalog() {
      const select = $('manager-new-runtime');
      const current = () => (select?.value || 'claude');
      populateLaunchModels(current());
      if (select?.addEventListener) select.addEventListener('change', () => {
        const runtime = current();
        populateLaunchModels(runtime);
        queueMicrotask(() => { if (current() === runtime) populateLaunchModels(runtime); });
      });
    }

    // ---- Wire page lifecycle, dividers, editor messages, and V2 direct mounts
    // @beacon[
    //   id=opc-pane@wireHistory,
    //   slice_labels=opc-pane,opc-v2,opc-v2-programs,
    //   kind=ast,
    //   comment=Connects the desktop split dividers, page visibility boundaries (programs visibility and target display refresh when visible), parent editor message bridge, dynamic model catalog suggestions, and wireV2Direct direct-mounted V2 Programs, Conversation, and Rounds controllers with zero V1 sidebar DOM or capture listeners.,
    // ]
    function wire() {
      programsShown();
      doc.addEventListener?.('visibilitychange', () => {
        programsShown();
        if (!doc.hidden) void refreshTargetDisplay();
      });
      view?.addEventListener?.('pagehide', () => { state.programsPageHidden = true; programsShown(); });
      view?.addEventListener?.('pageshow', () => {
        state.programsPageHidden = false; programsShown();
        if (!doc.hidden) void refreshTargetDisplay();
      });
      sideDivider(); sideDivider(COLUMNS.view); sideDivider(COLUMNS.rounds);
      if ($('pane-view')) $('pane-view').onclick = () => { if (!viewShown()) return void showPane('view'); doc.documentElement.classList.remove('view-on'); viewChanged(); };
      try { if (typeof BroadcastChannel === 'function') { state.channel = new BroadcastChannel('pane-target-v1'); state.channel.onmessage = targetMessage; } } catch (_) { /* visible failure on deliberate action */ }
      view?.addEventListener?.('message', targetMessage);
      view?.addEventListener?.('message', event => {
        if (event.source === parentEditor && event.origin === origin && event.data?.schemaVersion === 1 && event.data?.type === 'host-launch') {
          const pending = v2MarksClient?.fetchManagers?.(true);
          if (pending && typeof pending.then === 'function') pending.then(() => refreshReplyDestination(), err => reportManagersError(err));
          v2ProgramsCtrl?.refresh?.(true);
        }
      });
      view?.addEventListener?.('message', event => {
        if (event.source === parentEditor && event.origin === origin && event.data?.schemaVersion === 1 && event.data?.type === 'browse-session') {
          let sid = typeof event.data.sessionId === 'string' ? event.data.sessionId : (typeof event.data.id === 'string' ? event.data.id : null);
          if (!sid && typeof event.data.uuid === 'string') {
            const matches = (v2MarksClient?.getManagers?.() || []).filter(m => (m.native_id === event.data.uuid || m.nativeId === event.data.uuid || m.uuid === event.data.uuid) && typeof m.id === 'string');
            if (matches.length === 1) sid = matches[0].id;
          }
          if (!sid) { reportSessionError('browse-session requires the exact Room session id (sessionId)'); return; }
          showPane('conversation');
          void selectFromV2(sid, { forceTarget: true });
        }
      });
      view?.addEventListener?.('message', event => {
        if (event.source === parentEditor && event.origin === origin && event.data?.schemaVersion === 1 &&
          event.data?.type === 'browse-opencode' && typeof event.data.sessionId === 'string' && OPENCODE_ID.test(event.data.sessionId)) {
          showPane('conversation');
          void selectFromV2(event.data.sessionId, { forceTarget: true });
        }
      });
      wireModelCatalog();
      wireV2Direct();
      setInterval(() => { if (!doc.hidden && state.targetRoomId) void refreshTargetDisplay(); }, TARGET_DISPLAY_REFRESH_MS);
    }

    // ---- Direct-mounted V2 Programs, Conversation, and Rounds
    function v2CanonicalId(session) {
      if (!session) return null;
      if (archived(session) && typeof session.key === 'string') {
        const idx = session.key.indexOf(':');
        return idx >= 0 ? session.key.slice(idx + 1) : session.key;
      }
      if (typeof session.id === 'string' && session.id) return session.id;
      if (typeof session.executionId === 'string' && session.executionId) return session.executionId;
      return null;
    }
    function syncV2Selection(explicitId = null) {
      const sid = explicitId || v2CanonicalId(state.session);
      if (!sid) return;
      state.v2SelectedId = sid;
      if (v2ProgramsCtrl) v2ProgramsCtrl.setActiveSession(sid);
      if (v2ConvCtrl) v2ConvCtrl.setSession(sid);
      if (v2RoundsCtrl) v2RoundsCtrl.setSession(sid);
    }
    function isKnownNonManager(sid) {
      const programs = v2ProgramsCtrl?.getState?.()?.programs;
      if (!Array.isArray(programs)) return false;
      for (const p of programs) {
        for (const s of (p.sessions || [])) {
          if (s?.id === sid && typeof s.role === 'string' && s.role.toLowerCase() !== 'manager') return true;
        }
      }
      return false;
    }
    function setReadOnlySession(session) {
      selection.begin('view');
      state.target = null;
      state.leaf = null;
      state.targetRoomId = null;
      state.generation++;
      state.session = session;
      state.scope = session.scopes?.[0] || null;
      unhold();
    }
    async function selectFromV2(rawId, { forceReload = false, readOnly = false, forceTarget = false } = {}) {
      if (typeof rawId !== 'string' || !rawId.trim()) return;
      const sid = rawId.trim();
      syncV2Selection(sid);
      showPane('conversation');
      let room;
      try { room = await readRoomSession(sid); }
      catch (e) { reportSessionError('Cannot read session ' + sid + ': ' + (e.message || e)); return; }
      const meta = room.session, engine = engineOf(meta);
      if (readOnly) {
        const session = sessionFromRoom(meta, { readOnly: true });
        if (!session) { reportSessionError('Session ' + sid + ' has no recorded engine'); return; }
        setReadOnlySession(session);
        return;
      }
      const mgrList = () => v2MarksClient?.getManagers?.() || [];
      let mgrEntry = mgrList().find(m => m.id === sid) || null;
      if (!mgrEntry && !forceTarget && !isKnownNonManager(sid) && !mgrList().length && v2MarksClient?.fetchManagers) {
        const lookupIntent = selection.begin('view');
        try { await v2MarksClient.fetchManagers(false); }
        catch (e) { reportManagersError(e); return; }
        if (!selection.current(lookupIntent)) return;
        mgrEntry = mgrList().find(m => m.id === sid) || null;
      }
      if (engine === 'opencode') {
        if (!forceTarget && !mgrEntry) {
          setReadOnlySession(sessionFromRoom(meta, { readOnly: true, managerClaim: null }));
          return;
        }
        const intent = selection.begin('manager');
        if (forceReload && state.session && isOpenCode(state.session) && state.session.id === sid) {
          await browse(state.session, null, null, { intent, reload: true });
        } else {
          const claim = mgrEntry ? 'row' : (forceTarget ? 'id' : null);
          const session = sessionFromRoom(meta, { managerClaim: claim });
          if (!session) { reportSessionError('Session ' + sid + ' could not be opened'); return; }
          await browse(session, null, null, { intent });
        }
        return;
      }
      if (engine === 'claude' || engine === 'antigravity') {
        if (!forceTarget && !mgrEntry && !isManagerMeta(meta)) {
          setReadOnlySession(sessionFromRoom(meta, { readOnly: true, copy: room.copy }));
          return;
        }
        const row = sessionFromRoom(meta, { copy: room.copy });
        if (!row) { reportSessionError('Session ' + sid + ' has no recorded host engine'); return; }
        if (!autoTargets(row)) {
          setReadOnlySession(sessionFromRoom(meta, { readOnly: true, copy: room.copy }));
          return;
        }
        const intent = selection.begin('manager');
        await browse(row, null, null, { intent, reload: forceReload || state.session?.sessionRef === row.sessionRef });
        return;
      }
      reportSessionError('Session ' + sid + ' has no recorded engine');
    }
    function desktopV2EditNote(item) {
      const editor = noteEditor();
      if (!editor || !item?.subject || !v2MarksClient) return false;
      const itemKey = item.item_key;
      const existingNote = typeof item.note === 'string' ? item.note : '';
      const title = '📝 Note · ' + (item.role === 'user' ? 'You' : 'Assistant') + (item.session_name ? ' · ' + item.session_name : '');
      const subtitle = item.session_name || item.session_id || item.subject;
      return editor.open({
        title,
        subtitle,
        text: existingNote,
        base: existingNote,
        key: itemKey || item.subject,
        context: itemKey ? { item: itemKey } : null,
        message: { text: item.text || '', excerpt: item.excerpt || '' },
        save: async (noteText, capture) => {
          const cap = (capture && typeof capture === 'object' && typeof capture.text === 'string')
            ? capture
            : { text: String(noteText ?? ''), base: existingNote };
          const bodyText = String(cap.text ?? '');
          const hasBase = typeof cap.base === 'string';
          // Omit expected_version when base is supplied so MarkStore.put_note runs C8 3-way merge,
          // 'displaced' keep-both, retry=true idempotency, and repeat saves without HTTP 409.
          const payload = {
            subject: item.subject,
            kind: 'note',
            action: (!bodyText.trim() && !hasBase) ? 'clear' : 'set',
            value: bodyText,
            ...(hasBase ? { base: cap.base } : {}),
            ...(typeof cap.operationId === 'string' && cap.operationId ? { operation_id: cap.operationId } : {}),
            ...(cap.retry === true ? { retry: true } : {}),
            ...(Array.isArray(cap.parts) && cap.parts.length ? { parts: cap.parts } : {}),
          };
          const res = await v2MarksClient.postMark(payload);
          return res || true;
        },
        afterSave: res => {
          if (res?.outcome === 'merged') {
            notice('Note merged with a concurrent edit (prior version kept in Room).');
          } else if (res?.outcome === 'displaced' || res?.kept_version_id) {
            notice('Note saved; a concurrent edit was kept as a version in Room.');
          }
        },
      });
    }
    function readAloudSettings() { try { return parentEditor?.opcRefineSettings?.() || null; } catch (_) { return null; } }
    // One desktop Read Aloud owner: when embedded in index.html, strictly use the injected owner (never this frame's own
    // opcReadAloud); fall back to this page's opcReadAloud only when /sessions is opened standalone (window.parent === window).
    let injectedReadAloud = null;
    function isEmbeddedSessions() {
      try { return Boolean(view && view.parent && view.parent !== view); } catch (_) { return true; }
    }
    function readAloudOwner() {
      if (isEmbeddedSessions()) return injectedReadAloud;
      return injectedReadAloud || globalThis.opcReadAloud || null;
    }
    function attachDesktopViewReadAloud() {
      try {
        const win = $('desktop-view-frame')?.contentWindow;
        win?.opcAppMetadata?.scriptsReady?.().then(() => {
          try {
            const v = win.opcGlimpseView;
            if (!v?.attachReadAloud) return;
            const owner = readAloudOwner();
            if (!owner?.openViewDocument) { v.attachReadAloud(null); return; }
            v.attachReadAloud(docSpec => {
              const active = readAloudOwner();
              return active?.openViewDocument
                ? active.openViewDocument(docSpec, { doc, settings: readAloudSettings })
                : false;
            });
          } catch (_) { /* navigated or cross-origin */ }
        });
      } catch (_) { /* not loaded or cross-origin */ }
    }
    function attachReadAloud(owner) {
      injectedReadAloud = owner && typeof owner.open === 'function' ? owner : null;
      attachDesktopViewReadAloud();
      return !!injectedReadAloud;
    }
    function replyView() { try { return globalThis.parent !== globalThis && globalThis.parent?.opcReply?.open ? globalThis.parent.opcReply : null; } catch (_) { return null; } }
    // @beacon[
    //   id=opc-pane@desktopV2Reply,
    //   slice_labels=opc-pane,opc-v2,opc-v2-conversation,
    //   kind=ast,
    //   comment=Opens Reply only with the clicked response's core item_key, known archive/title projection, and recorded message sender/sender_label from V2 turns. Absent or unknown source metadata cannot open an unarchived Reply; no shell fallback, prefix parsing, or browser-made reference.,
    // ]
    function desktopV2Reply(turn) {
      const rv = replyView();
      if (!rv || !turn?.subject) return false;
      const itemKey = turn.item_key;
      if (!itemKey) return false;
      if (typeof turn.reply_source?.archived !== 'boolean') return false;
      return rv.open({
        star: { key: itemKey },
        archived: turn.reply_source.archived,
        who: turn.role === 'user' ? 'user' : 'assistant',
        speaker: turn.role === 'user' ? 'You' : 'Assistant',
        ...(typeof turn.sender === 'string' ? { sender: turn.sender } : {}),
        ...(typeof turn.sender_label === 'string' ? { senderLabel: turn.sender_label } : {}),
        time: turn.ts ? new Date(turn.ts).toISOString() : null,
        title: turn.reply_source.title,
        text: turn.text || turn.excerpt || '',
      });
    }
    function desktopV2JumpTurnIfShowing({ sessionId, subject, seq } = {}) {
      const cur = state.v2SelectedId || v2CanonicalId(state.session);
      if (!sessionId || sessionId !== cur) return;
      v2ConvCtrl?.jumpToTurn?.({ sessionId, subject: subject || null, seq: typeof seq === 'number' ? seq : null });
    }
    // @beacon[
    //   id=opc-read-aloud@desktopV2ReadAloud,
    //   slice_labels=opc-pane,opc-v2,opc-v2-conversation,opc-read-aloud,
    //   kind=ast,
    //   comment=Thin desktop V2 host adapter delegating Conversation, thinking-block, Rounds and Starred clicks to the single desktop opcReadAloud owner (injected index.html owner when embedded, standalone local fallback only when window.parent === window) via openV2Turn with immutable opcV2Rounds playlists (buildRoundsPlaylist / buildItemsPlaylist over readAloudOwner().buildV2TurnSpec), canonical conversationKey, unified {session} context, epoch-second time, explicit sourceKind, and full-text loadText.,
    // ]
    function desktopV2ReadAloud(turnOrItem, opts = {}) {
      const owner = readAloudOwner();
      if (!owner?.openV2Turn || !turnOrItem) return false;
      const curSid = v2CanonicalId(state.session);
      const activeSid = state.v2SelectedId || curSid || '';
      const capturedSid = String(turnOrItem.session_id || opts.sessionId || activeSid || '').trim();
      const capturedEngine = state.session && curSid === capturedSid ? engineOf(state.session) : null;
      const capturedTitle = state.session && (!capturedSid || curSid === capturedSid) ? sessionName(state.session) : (turnOrItem.session_name || capturedSid);
      const host = {
        doc,
        marksClient: v2MarksClient,
        activeSessionId: activeSid,
        engineFor: sid => (sid === capturedSid && capturedEngine) || (state.session && v2CanonicalId(state.session) === sid ? engineOf(state.session) : null),
        titleFor: (it, sid) => it?.session_name || (sid === capturedSid && capturedTitle) || (state.session && (!sid || v2CanonicalId(state.session) === sid) ? sessionName(state.session) : (it?.session_name || sid)),
        settings: readAloudSettings,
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
            onJumpTurn: typeof desktopV2JumpTurnIfShowing === 'function' ? desktopV2JumpTurnIfShowing : null,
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
    function desktopV2InspectTool({ sessionId, turn, tool }) {
      const insp = parentEditor?.opcToolInspector;
      if (!insp || typeof insp.showV2Tool !== 'function' || !v2MarksClient || !sessionId || !tool?.id) return false;
      const sessionTitle = state.session ? sessionName(state.session) : sessionId;
      const runtime = state.session && state.session.id === sessionId ? engineOf(state.session) : (turn?.runtime || turn?.engine || null);
      if (!runtime) { notice('Tool inspection: session engine not known for ' + sessionId, true); return false; }
      insp.showV2Tool({
        sessionId,
        sessionTitle,
        runtime,
        turn,
        tool,
        fetchDetail: () => v2MarksClient.fetchJson(`/api/v2/sessions/${encodeURIComponent(sessionId)}/tools/${encodeURIComponent(tool.id)}`),
      });
      return true;
    }

    function v2ScriptBase() {
      const meta = doc.querySelector?.('meta[name="opc-companion-commit"]');
      const raw = meta ? (typeof meta.getAttribute === 'function' ? meta.getAttribute('content') : meta.content) : '';
      const commit = typeof raw === 'string' ? raw.trim() : '';
      return /^[0-9a-f]{40}$/.test(commit) ? '/src/companion/' + commit + '/v2/' : '/v2/';
    }
    function v2ModulesReady(needPrograms) {
      return !!(globalThis.opcV2Marks && globalThis.opcV2Conversation && globalThis.opcV2Rounds && (!needPrograms || globalThis.opcV2Programs));
    }
    function loadV2ScriptsDirect() {
      const base = v2ScriptBase();
      let chain = Promise.resolve();
      for (const [file, globalName] of V2_SCRIPTS) {
        chain = chain.then(() => {
          if (globalThis[globalName]) return null;
          return new Promise((resolve, reject) => {
            const s = doc.createElement('script');
            s.src = base + file;
            s.onload = () => resolve();
            s.onerror = () => reject(new Error('Failed to load ' + s.src));
            (doc.head || doc.body || doc.documentElement).append(s);
          });
        });
      }
      return chain;
    }

    // @beacon[
    //   id=opc-v2@wireV2Direct,
    //   slice_labels=opc-pane,opc-v2,opc-v2-toggle,opc-v2-programs,opc-v2-conversation,opc-v2-rounds,
    //   kind=ast,
    //   comment=Direct-mounts shared V2 Programs, Conversation, and unified Rounds+Starred modules into desktop #v2-programs-host, #v2-conv-host, and #v2-rounds-host (zero iframes, zero V1/V2 toggle) sharing one opcV2Marks client; loads every V2 module once directly from the same-snapshot /src/companion/<commit>/v2/ base when the companion commit meta is present (else /v2/), showing a visible error if a script fails and never retrying on a timer; wires desktop callbacks (onInspectTool, onEditNote -> opcNoteEditor, onReply -> reply.js, onReadAloud -> read-aloud.js, onOpenView/onOpenProgram/onOpenReport -> View, onSelectSession -> Dictation target sync, onNewSession -> V1 dialog overlay) and reports a failed /api/v2/managers read visibly.,
    // ]
    function wireV2Direct() {
      const programsHost = $('v2-programs-host'), convHost = $('v2-conv-host'), roundsHostEl = $('v2-rounds-host');
      const roundsPaneVisible = () => !parentEditor || !!doc.documentElement?.classList?.contains('rounds-on');
      const programsPaneVisible = () => !parentEditor || !doc.documentElement?.classList?.contains('hide-sidebar');

      const showBootUnavailable = msg => {
        const textMsg = msg || 'Manager App V2 is unavailable: its scripts could not be loaded';
        for (const host of [programsHost, convHost, roundsHostEl]) {
          if (!host) continue;
          let box = host.querySelector('.v2-boot-unavail');
          if (!box) { box = doc.createElement('div'); box.className = 'v2-boot-unavail'; box.setAttribute('role', 'status'); host.replaceChildren(box); }
          box.textContent = textMsg;
        }
      };
      const openNewDialog = kind => {
        const btn = $(kind==='sub'?'history-new-sub':'history-new-manager');
        if (btn && typeof btn.onclick === 'function') btn.click();
        else v2ConvCtrl?.setStatus('New session controls require the Manager App editor (:9911).');
      };

      const mountDirectModules = () => {
        if (!v2Direct || !v2ModulesReady(!!programsHost)) return false;
        if (!v2MarksClient) {
          v2MarksClient = globalThis.opcV2Marks.createMarksClient({ doc });
          v2MarksClient.subscribe?.(ev => {
            if (ev?.type === 'managers') refreshReplyDestination();
            else if (ev?.type === 'managers_error') reportSessionError(ev.message || 'Managers refresh failed');
          });
        }
        if (programsHost && !v2ProgramsCtrl && globalThis.opcV2Programs) {
          programsHost.replaceChildren();
          v2ProgramsCtrl = globalThis.opcV2Programs.mountV2Programs(programsHost, {
            marksClient: v2MarksClient,
            mode: 'desktop',
            sessionId: state.v2SelectedId || v2CanonicalId(state.session) || null,
            visible: programsPaneVisible(),
            showPasteForm: false,
            showNewButtons: true,
            callbacks: {
              onSelectSession: sid => void selectFromV2(sid),
              onNewSession: openNewDialog,
              onOpenProgram: handle => openView(handle, { from: 'programs' }),
              onOpenReport: report => {
                if (report?.report_ap) openView(report.report_ap, { from: 'programs' });
              },
              onEditNote: desktopV2EditNote,
              onReadAloud: (readAloudOwner()?.open || isEmbeddedSessions()) ? desktopV2ReadAloud : null,
              onOpenView: (handle, orig) => openView(handle, orig || { from: 'programs' }),
            },
          });
          const managersRead = v2MarksClient.fetchManagers(true);
          managersRead.then(() => refreshReplyDestination(), err => reportManagersError(err));
        }
        if (convHost && !v2ConvCtrl) {
          convHost.replaceChildren();
          v2ConvCtrl = globalThis.opcV2Conversation.mountV2Conversation(convHost, {
            marksClient: v2MarksClient,
            sessionId: state.v2SelectedId || v2CanonicalId(state.session) || null,
            showManagersDropdown: true,
            showPasteForm: true,
            showNewButtons: true,
            showRoundsToggle: false,
            callbacks: {
              onSelectSession: sid => void selectFromV2(sid),
              onNewSession: openNewDialog,
              onInspectTool: desktopV2InspectTool,
              onEditNote: desktopV2EditNote,
              onReply: replyView() ? desktopV2Reply : null,
              onReadAloud: (readAloudOwner()?.open || isEmbeddedSessions()) ? desktopV2ReadAloud : null,
              onOpenView: (handle, orig) => openView(handle, orig || { from: 'conversation' }),
            },
          });
          if (state.v2PendingJump) {
            const pj = state.v2PendingJump; state.v2PendingJump = null;
            v2ConvCtrl.jumpToTurn({ sessionId: pj.sessionId, subject: pj.subject, seq: pj.seq });
          }
        }
        if (roundsHostEl && !v2RoundsCtrl) {
          roundsHostEl.replaceChildren();
          v2RoundsCtrl = globalThis.opcV2Rounds.mountV2Rounds(roundsHostEl, {
            marksClient: v2MarksClient,
            sessionId: state.v2SelectedId || v2CanonicalId(state.session) || null,
            visible: roundsPaneVisible(),
            callbacks: {
              onJumpTurn: ({ sessionId, subject, seq }) => {
                if (doc.documentElement?.classList?.contains('hide-conversation')) revealPane('conversation');
                if (sessionId && sessionId !== state.v2SelectedId) void selectFromV2(sessionId, { readOnly: true });
                v2ConvCtrl?.jumpToTurn({ sessionId: sessionId || state.v2SelectedId, subject: subject || null, seq: typeof seq === 'number' ? seq : null });
              },
              onJumpLatest: () => v2ConvCtrl?.jumpLatest(),
              onEditNote: desktopV2EditNote,
              onReadAloud: (readAloudOwner()?.open || isEmbeddedSessions()) ? desktopV2ReadAloud : null,
              onOpenView: (handle, orig) => openView(handle, orig || { from: 'rounds' }),
            },
          });
        }
        return true;
      };

      if (v2Direct && !mountDirectModules()) {
        loadV2ScriptsDirect().then(() => {
          if (!mountDirectModules()) showBootUnavailable('Manager App V2 unavailable: required V2 modules did not load from ' + v2ScriptBase());
        }).catch(err => showBootUnavailable('Manager App V2 scripts failed to load: ' + (err.message || err)));
      }
    }

    function desktopV2ManagerNames() {
      const mgrs = v2MarksClient?.getManagers?.() || [];
      return mgrs.map(v2ManagerNamesOf).filter(list => list.length > 0);
    }

    wire();
    return {
      browse, useTarget, targetMessage, state, clock, fullTime, notice,
      setSideWidth, identityOf, openOpenCode, openCodeSession,
      revealInList, originOf, openInView, callTurn, callStar, showPane, openView, showTurn, viewChanged, roundsHost, attachReadAloud,
      programsShown, conversationKey, currentManager, openCurrentManager,
      selectFromV2, refreshTargetDisplay,
      v2Direct: () => ({ marks: v2MarksClient, programs: v2ProgramsCtrl, conv: v2ConvCtrl, rounds: v2RoundsCtrl }),
      desktopV2ManagerNames,
      openRunning: key => {
        const sid = typeof key === 'string' && key.startsWith('s:') ? key.slice(2).trim() : '';
        if (!sid) return null;
        void selectFromV2(sid, { readOnly: true });
        return { key: 's:' + sid, id: sid };
      },
    };
  }

  globalThis.opcClaudeHistory = Object.freeze({
    create: createClaudeHistory,
    limits: Object.freeze({
      PAGE_BYTES: DEFAULT_LIMITS.pageBytes,
      WINDOW_BYTES: DEFAULT_LIMITS.maxWindowBytes,
      WINDOW_EVENTS: DEFAULT_LIMITS.maxResidentRows ?? Infinity,
      BOOKMARKS: DEFAULT_LIMITS.checkpoints,
    }),
  });

  if (typeof document !== 'undefined' && (document.getElementById('v2-programs-host') || document.getElementById('v2-conv-host') || document.getElementById('v2-rounds-host'))) {
    if (globalThis.frameElement?.id === 'claude-sessions-frame') document.body.classList.add('embedded');
    const history = createClaudeHistory();
    document.currentScript?.conversationDependencies?.observe?.(history);
    globalThis.opcSidebar = Object.freeze({
      reveal: history.revealInList,
      shown: history.programsShown,
      managerNames: history.desktopV2ManagerNames,
      openRunning: history.openRunning,
    });
    globalThis.opcOpenInView = (handle, context) => history.openInView(handle, context);
    globalThis.opcRevealSession = key => history.revealInList(key);
    globalThis.opcShowTurn = turn => history.showTurn(turn);
    globalThis.opcCurrentManager = Object.freeze({ read: history.currentManager, open: history.openCurrentManager });
    globalThis.opcDesktopView = Object.freeze({
      open: (handle, orig) => history.openView(handle, orig || { from: 'outside' }),
      show: pane => history.showPane(pane || 'view'),
      changed: () => { history.viewChanged(); history.roundsHost(); },
      attachReadAloud: owner => history.attachReadAloud(owner),
      turnOf: callRef => history.callTurn(callRef),
      starOf: callRef => history.callStar(callRef),
      refreshTarget: () => history.refreshTargetDisplay(),
    });
  }
})();
