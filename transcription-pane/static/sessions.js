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

  const CLAUDE_UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
  const HOST_EXEC_ID = /^(?:cc|agy)-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
  const OPENCODE_ID = /^ses_[A-Za-z0-9]{8,64}$/;
  const HISTORY_KEY = /^(?:claude:cc-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:\/agent-[A-Za-z0-9_-]{1,256})?|antigravity:agy-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|opencode:ses_[A-Za-z0-9]{8,64})$/;
  const SIDE_WIDTH = 'pane_sidebar_width', SIDE_DEFAULT = 34, SIDE_MIN = 16, SIDE_MAX = 70;
  // The page's column dividers (sideDivider): Programs from the left, and Rounds/View measured from the right.
  const COLUMNS = Object.freeze({
    side: { divider: 'sessions-divider', property: '--side-width', key: SIDE_WIDTH, initial: SIDE_DEFAULT, min: SIDE_MIN, max: SIDE_MAX, state: 'sideWidth' },
    view: { divider: 'view-divider', property: '--view-width', key: 'pane_view_width_v1', initial: 40, min: 16, max: 70, state: 'viewWidth', fromRight: true },
    rounds: { divider: 'rounds-divider', property: '--rounds-width', key: 'pane_rounds_width_v1', initial: 34, min: 16, max: 70, state: 'roundsWidth', fromRight: true },
  });
  // This tab's last accepted Inspect and the conversation it was clicked in (sessionStorage: survives a reload, not the tab).
  const HELD_CALL = 'pane_tool_held';
  const CARDS_HOLD_SECONDS = 25, CARDS_TIMEOUT_MS = 35000, V2_HOST_AUTHORITY_TTL_MS = 30000;

  const ref = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(value);
  const bytes = value => new TextEncoder().encode(value).length;
  const id = () => globalThis.crypto?.randomUUID?.() || ('history-' + Date.now() + '-' + Math.random().toString(36).slice(2));
  const PANE_TAB_ID = globalThis.opcPaneTabId ??= id(); // diagnostics only, one id per page load, never stored

  // @beacon[
  //   id=opc-pane@createClaudeHistory,
  //   slice_labels=opc-pane,opc-codenomad-tools,opc-v2,opc-v2-programs,
  //   kind=ast,
  //   comment=Excised desktop V2 direct-mount shell adapter (Programs, Conversation, unified Rounds+Starred) with on-demand /api/claude/target?executionId= & /api/opencode/manager Send/Refine target handoff, synchronous opcCurrentManager.open pending-target bridge, composer-only single-session /api/cards watch for app.js applyClaudeCard, View/Dictation/Reply/Read-Aloud/Note-Editor/Tool-Inspector callbacks, restored #quota-bar/#standing-agents/#sessions-notice seams, and zero V1 sidebar/inventory/marks/list polling.,
  // ]
  function createClaudeHistory(doc = document, { reader, clock: timers } = doc.currentScript?.conversationDependencies || {}) {
    const hostClock = timers || globalThis, Date = hostClock.Date || globalThis.Date;
    const selLib = selectionLib();
    const { roleFactsOf, describe, viewIdOf } = selLib;
    const fetch = reader ? reader.fetch.bind(reader) : (...args) => globalThis.fetch(...args);
    const setTimeout = timers ? timers.setTimeout?.bind(timers) : (...args) => globalThis.setTimeout(...args),
      clearTimeout = timers ? timers.clearTimeout?.bind(timers) : (...args) => globalThis.clearTimeout(...args),
      setInterval = timers ? timers.setInterval?.bind(timers) : (...args) => globalThis.setInterval(...args),
      clearInterval = timers ? timers.clearInterval?.bind(timers) : (...args) => globalThis.clearInterval(...args);
    const $ = name => doc.getElementById(name), clientId = id();
    const v2Direct = !!$('v2-programs-host') || !!$('v2-conv-host') || !!$('v2-rounds-host');
    let v2MarksClient = null, v2ProgramsCtrl = null, v2ConvCtrl = null, v2RoundsCtrl = null, v2BootTimer = null;
    const v2HostAuthority = new Map();
    const v2HostAuthorityInFlight = new Map();
    const v2HostAuthorityLatest = new Map();
    let v2HostAuthoritySeq = 0;
    const replyWarming = new Set();
    const view = doc.defaultView, parentEditor = view?.frameElement?.id === 'claude-sessions-frame' && view.parent !== view ? view.parent : null;
    const origin = view?.origin || view?.location?.origin;

    const state = {
      session: null, scope: null, leaf: null, target: null, generation: 0,
      held: storedHeld(), callTurns: new Map(),
      targetAction: null, targetSequence: 0, channel: null, blocked: false,
      viewOnly: null, viewOn: false,
      v2SelectedId: null, v2PendingJump: null,
      noticeTimer: null,
      programsVisible: null, programsPageHidden: false,
      programsPaneShown: !doc.documentElement?.classList?.contains('hide-sidebar') && !view?.frameElement?.closest?.('[hidden]'),
    };
    let lastTargetIntentOk = false;

    const selection = selLib.createConversationSelection({
      present: presentSelection,
      targetOwner: { choose: chooseTarget, settle: settleTarget },
    });

    function message(name, text, error = false) {
      const n = $(name);
      if (!n) return;
      n.textContent = text;
      n.dataset.error = String(error);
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
      let timedOut = false;
      const ctrl = new AbortController(), abort = () => ctrl.abort(), { budgetMs = 12000, ...fetchOptions } = options;
      options.signal?.addEventListener('abort', abort, { once: true });
      if (options.signal?.aborted) ctrl.abort();
      const timer = setTimeout(() => { timedOut = true; abort(); }, budgetMs);
      try {
        const response = await fetch(url, { ...fetchOptions, signal: ctrl.signal, cache: 'no-store' });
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
          } catch (e) { await rdr.cancel().catch(() => {}); throw e; }
        } else {
          text = await response.text();
          if (bytes(text) > responseLimit) throw new Error('history response limit; not cropped');
        }
        if (ctrl.signal.aborted) throw Object.assign(new Error('history request cancelled'), { name: 'AbortError' });
        return { ok: response.ok, status: response.status, text: () => text };
      } catch (e) {
        if (timedOut) throw Object.assign(new Error('the App did not answer in ' + budgetMs / 1000 + ' s'), { name: 'AbortError' });
        throw e;
      } finally { clearTimeout(timer); options.signal?.removeEventListener('abort', abort); }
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
        const e = new Error(data.error || ('HTTP ' + response.status));
        e.code = classified.httpStatus; e.status = classified.serverStatus;
        e.httpStatus = classified.httpStatus; e.serverStatus = classified.serverStatus; e.outcome = classified.outcome;
        throw e;
      }
      return data;
    }

    function isOpenCode(row) { return row?.backend === 'opencode'; }
    function isAntigravity(row) {
      return !!row && (row.backend === 'antigravity' || (typeof row.executionId === 'string' && row.executionId.startsWith('agy-')) || (typeof row.key === 'string' && row.key.startsWith('antigravity:')));
    }
    function hostBackend(row) { return isAntigravity(row) ? 'antigravity' : 'claude'; }
    function archived(row) { return row?.storeRef === 'history'; }
    function openCodeManagerClaim(row) {
      return !!row && !archived(row) && (row.manager === true || String(row.role || '').toLowerCase() === 'manager' || String(row.kind || '').toLowerCase() === 'manager');
    }
    function openCodeManagerTarget(row) {
      return isOpenCode(row) && !row.managerIdentityChanged && row.target?.backend === 'opencode' &&
        row.target.sessionId === row.id && /^[a-f0-9]{64}$/.test(row.target.witness || '') &&
        row.capabilities?.send === true ? row.target : null;
    }
    function role(row) {
      return row?.parentUuid && row.role === 'subagent' ? 'subagent' :
        row?.source !== 'host' ? 'history' :
        ['manager', 'conductor', 'worker', 'helper', 'base'].includes(String(row.role).toLowerCase()) ? String(row.role).toLowerCase() : 'unknown';
    }
    function ended(row) {
      return !isOpenCode(row) && (row?.lifecycle === 'ended' || row?.lifecycle === 'sleeping' ||
        ['exited', 'exited_draining', 'launch_failed', 'setup_failed', 'setup failed', 'stopped', 'collected'].includes(row?.state));
    }
    function goneRow(row) { return !isOpenCode(row) && (row?.gone === true || row?.cardPhase === 'gone' || row?.phase === 'gone'); }
    function reconnectable(row) {
      return !isOpenCode(row) && !goneRow(row) && row?.source === 'host' && row.trimmed !== true &&
        role(row) === 'manager' && ended(row) && row.capabilities?.reconnect === true;
    }
    function identityOf(row) {
      if (!row) return null;
      if (row.backend === 'history') return 'history:' + row.key;
      if (isOpenCode(row)) return 'opencode:' + row.id;
      if (role(row) === 'subagent') return typeof row.agentId === 'string' ? 'sub:' + row.parentUuid + ':' + row.agentId : 'ref:' + row.sessionRef;
      return row.source === 'host' && typeof row.executionId === 'string' ? 'host:' + row.executionId : 'native:' + row.source + ':' + row.uuid;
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

    // ---- On-demand :9911 Send/Refine authority for V2 Claude/Neon Managers (control_lock only, zero list walk)
    function invalidateV2HostAuthority(sid) {
      if (!sid) return;
      v2HostAuthority.delete(sid);
      v2HostAuthorityLatest.set(sid, ++v2HostAuthoritySeq);
    }
    function refreshReplyDestination() {
      try { parentEditor?.opcReply?.refreshDestination?.(); } catch (_) {}
    }
    function isHostAuthorityGenStale(cached, mgrEntry) {
      return !!cached && Number.isSafeInteger(mgrEntry?.generation) &&
        (!Number.isSafeInteger(cached.generation) || cached.generation < mgrEntry.generation);
    }
    function warmForReply(sid, minGeneration = null) {
      if (!sid || replyWarming.has(sid)) return;
      replyWarming.add(sid);
      void ensureV2HostAuthority(sid, { force: Number.isSafeInteger(minGeneration) }).then(row => {
        replyWarming.delete(sid);
        if (row && ref(row.targetRef) &&
            (!Number.isSafeInteger(minGeneration) || (Number.isSafeInteger(row.generation) && row.generation >= minGeneration))) {
          refreshReplyDestination();
        }
      }, () => {
        replyWarming.delete(sid);
      });
    }
    function isHostAuthorityFresh(cached, mgrEntry = null) {
      if (!cached || !ref(cached.targetRef)) return false;
      if ((Date.now() - (cached._fetchedAt || 0)) >= V2_HOST_AUTHORITY_TTL_MS) return false;
      if (isHostAuthorityGenStale(cached, mgrEntry)) return false;
      return true;
    }
    async function ensureV2HostAuthority(executionId, { force = false } = {}) {
      const sid = typeof executionId === 'string' ? executionId.trim() : '';
      if (!HOST_EXEC_ID.test(sid)) return null;
      if (!force && v2HostAuthority.has(sid)) {
        const cached = v2HostAuthority.get(sid);
        if (isHostAuthorityFresh(cached)) return cached;
      }
      if (!force && v2HostAuthorityInFlight.has(sid)) return v2HostAuthorityInFlight.get(sid);
      const reqSeq = ++v2HostAuthoritySeq;
      v2HostAuthorityLatest.set(sid, reqSeq);
      const run = (async () => {
        try {
          const data = await json('/api/claude/target?' + new URLSearchParams({ executionId: sid }));
          if (!data || !ref(data.targetRef) || !ref(data.sessionRef) || !ref(data.scopeRef)) {
            if (v2HostAuthorityLatest.get(sid) === reqSeq) v2HostAuthority.delete(sid);
            return null;
          }
          const info = data.targetInfo && typeof data.targetInfo === 'object' ? data.targetInfo : {};
          const backend = data.backend === 'antigravity' || sid.startsWith('agy-') ? 'antigravity' : 'claude';
          const isArchivedHost = info.archived === true;
          const row = {
            backend,
            source: 'host',
            executionId: data.executionId || sid,
            generation: data.generation ?? null,
            uuid: info.uuid || sid.slice(sid.indexOf('-') + 1),
            parentUuid: null,
            agentId: null,
            role: info.role || 'Manager',
            title: info.title || data.executionId || sid,
            lifecycle: info.lifecycle || (isArchivedHost ? 'sleeping' : 'live'),
            capabilities: info.capabilities || { nativeInput: !isArchivedHost, controls: backend !== 'antigravity', reconnect: isArchivedHost },
            targetRef: data.targetRef,
            sessionRef: data.sessionRef,
            scopes: [{ label: 'main', scopeRef: data.scopeRef }],
            _fetchedAt: Date.now(),
          };
          if (v2HostAuthorityLatest.get(sid) === reqSeq) v2HostAuthority.set(sid, row);
          return row;
        } catch (_) {
          if (force && v2HostAuthorityLatest.get(sid) === reqSeq) v2HostAuthority.delete(sid);
          return null;
        } finally {
          if (v2HostAuthorityInFlight.get(sid) === run) v2HostAuthorityInFlight.delete(sid);
        }
      })();
      v2HostAuthorityInFlight.set(sid, run);
      return run;
    }
    function v2ManagerNamesOf(m) {
      return [m?.display_name, m?.manager_session, m?.tenure_title, m?.title].filter(Boolean);
    }
    function syncV2HostAuthorityWithManagers() {
      const mgrs = v2MarksClient?.getManagers?.() || [];
      const byId = new Map();
      for (const m of mgrs) if (m?.id) byId.set(m.id, m);
      for (const [sid, cached] of v2HostAuthority.entries()) {
        const m = byId.get(sid);
        if (!m) continue;
        if ((m.state === 'ended' && cached.lifecycle === 'live') || isHostAuthorityGenStale(cached, m)) {
          invalidateV2HostAuthority(sid);
        }
      }
    }
    function prefetchTopV2Manager() {
      syncV2HostAuthorityWithManagers();
      const mgrs = v2MarksClient?.getManagers?.() || [];
      const top = mgrs.find(m => m.is_primary) || mgrs[0] || null;
      if (top && top.state !== 'ended' && HOST_EXEC_ID.test(top.id || '')) {
        const cached = v2HostAuthority.get(top.id);
        if (!isHostAuthorityFresh(cached, top)) {
          void ensureV2HostAuthority(top.id, { force: !!cached }).then(row => {
            if (row && ref(row.targetRef)) refreshReplyDestination();
          });
        }
      }
    }

    // @beacon[
    //   id=opc-pane@currentManager,
    //   slice_labels=opc-pane,opc-v2,
    //   kind=ast,
    //   comment=Read-only lookup for the older-Manager banner and desktop Reply backed by V2/Room managers (v2MarksClient.getManagers()) plus on-demand cached /api/claude/target authority. Warms host authority in the background when absent and calls parentEditor.opcReply.refreshDestination() when a Reply warm lookup resolves; never walks V1 session lists.,
    // ]
    function currentManager(target, forReply = false) {
      const mgrs = v2MarksClient?.getManagers?.() || [];
      const top = mgrs.find(m => m.is_primary) || mgrs[0] || null;
      if (!top) return null;
      const topIsHost = HOST_EXEC_ID.test(top.id || '');
      if (!forReply && topIsHost && top.state !== 'ended' && !isHostAuthorityFresh(v2HostAuthority.get(top.id), top)) {
        void ensureV2HostAuthority(top.id, { force: v2HostAuthority.has(top.id) });
      }
      const match = mgrs.find(m => m.id === target?.sessionId || m.id === target?.executionId) || null;
      if (forReply) {
        const toChoice = m => {
          if (!m || m.state === 'ended') return null;
          if (OPENCODE_ID.test(m.id || '')) {
            return { session: 'opencode:' + m.id, names: v2ManagerNamesOf(m), row: { backend: 'opencode', id: m.id, title: v2ManagerNamesOf(m)[0] || m.id } };
          }
          if (HOST_EXEC_ID.test(m.id || '')) {
            const auth = v2HostAuthority.get(m.id);
            const genStale = isHostAuthorityGenStale(auth, m);
            if (!auth || !ref(auth.targetRef) || genStale) {
              if (genStale) invalidateV2HostAuthority(m.id);
              warmForReply(m.id, genStale ? m.generation : null);
              return null;
            }
            if (!isHostAuthorityFresh(auth, m) && !v2HostAuthorityInFlight.has(m.id)) {
              void ensureV2HostAuthority(m.id, { force: true });
            }
            return { session: hostBackend(auth) + ':' + auth.executionId, names: v2ManagerNamesOf(m), row: auth };
          }
          return null;
        };
        const here = toChoice(match), current = toChoice(top);
        return here && current ? { here, current } : null;
      }
      return {
        id: top.id,
        backend: top.runtime || v2SessionBackend(top.id),
        names: v2ManagerNamesOf(top),
        sendable: top.state !== 'ended',
        targetNames: match ? v2ManagerNamesOf(match) : null,
      };
    }

    // Synchronous handoff for app.js:1354-1356 (moveToCurrentManager): sets pendingTarget synchronously via
    // browse -> selection.chooseManager -> chooseTarget -> opcTargetIntent before returning true, or returns false
    // cleanly so app.js keeps its error path and user draft untouched.
    function openCurrentManager(id) {
      const mgrs = v2MarksClient?.getManagers?.() || [];
      const top = mgrs.find(m => m.is_primary) || mgrs[0] || null;
      if (!top || top.id !== id || top.state === 'ended') return false;
      if (OPENCODE_ID.test(id)) {
        lastTargetIntentOk = false;
        showPane('conversation');
        syncV2Selection(id);
        const session = openCodeSession({ id, title: v2ManagerNamesOf(top)[0] || id, role: 'manager', manager: true });
        void browse(session);
        return parentEditor ? lastTargetIntentOk : true;
      }
      if (HOST_EXEC_ID.test(id)) {
        const auth = v2HostAuthority.get(id);
        const genStale = isHostAuthorityGenStale(auth, top);
        if (!auth || !ref(auth.targetRef) || !autoTargets(auth) || genStale) {
          if (genStale) invalidateV2HostAuthority(id);
          void ensureV2HostAuthority(id, { force: true });
          return false;
        }
        lastTargetIntentOk = false;
        showPane('conversation');
        syncV2Selection(id);
        void browse(auth);
        return parentEditor ? lastTargetIntentOk : true;
      }
      return false;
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
      if (isOpenCode(session) && OPENCODE_ID.test(session.id || '')) return 'opencode:' + session.id;
      const uuid = role(session) === 'subagent' ? session.parentUuid : session.uuid;
      if (!CLAUDE_UUID.test(uuid || '')) return null;
      if (isAntigravity(session)) return 'antigravity:agy-' + uuid;
      if (role(session) === 'subagent') return /^[A-Za-z0-9_-]+$/.test(session.agentId || '') ? 'claude:cc-' + uuid + '/agent-' + session.agentId : null;
      return 'claude:cc-' + uuid;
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
    //   comment=Notifies the one shared View controller of current pane visibility on each toggle and late frame load; lazy loading and history resume retain their owners and no captured shown state render token or observer lives in this adapter.,
    // ]
    function viewChanged(resume = true) {
      const on = viewShown(), was = !!state.viewOn, frame = $('desktop-view-frame'); state.viewOn = on;
      $('pane-view')?.setAttribute('aria-pressed', String(on));
      const notify = () => viewApi()?.shown?.(viewShown());
      if (frame && !frame._opcRefreshVisibility) {
        frame._opcRefreshVisibility = true; frame.addEventListener?.('load', notify);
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
    //   comment=Desktop conversation and sidebar handle ingress: lazily load the shared View URL with its origin or pass it to the mounted controller then reveal that column without a second history resume. The shared controller owns the pending render and latest-reply fence; conversation and Send stay separate.,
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
    async function showTurn(turn) {
      if (!v2Direct) return false;
      const d = turn?.session?.descriptor;
      const sid = d ? (d.backend === 'opencode' ? d.id : (d.backend === 'antigravity' || String(d.executionId || '').startsWith('agy-')) ? (d.executionId || (d.uuid ? 'agy-' + d.uuid : null)) : (d.uuid ? 'cc-' + d.uuid : null)) : null;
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
      clearTimeout(state.targetAction?.timer); state.targetAction = null;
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
        clearTimeout(state.targetAction?.timer); state.targetAction = null;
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
      leaveHeld();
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
    //   comment=Builds the viewer's OpenCode session object from a bare ses_ id or row descriptor: one main scope, zero Claude identity fields, and managerClaim marked only for claimed root Managers or bare ids awaiting GET /api/opencode/manager validation.,
    // ]
    function openCodeSession(rowOrId) {
      const given = rowOrId && typeof rowOrId === 'object' ? rowOrId : null, sid = given ? given.id : rowOrId;
      if (typeof sid !== 'string' || !OPENCODE_ID.test(sid)) throw new Error('not an OpenCode session id: ' + String(sid).slice(0, 80));
      const fact = key => typeof given?.[key] === 'string' && given[key] ? given[key] : null;
      const claimed = openCodeManagerClaim(given), claim = claimed ? 'row' : typeof rowOrId === 'string' ? 'id' : given?.managerClaim || null;
      return {
        backend: 'opencode', source: 'opencode', id: sid, sessionRef: sid, scopes: [{ label: 'main', scopeRef: 'main' }],
        capabilities: { history: false, nativeInput: false, controls: false, subagents: false, reconnect: false },
        title: fact('title') || sid, agent: fact('agent'), model: fact('model'), directory: fact('directory'), parentId: fact('parentId'),
        busy: typeof given?.busy === 'boolean' ? given.busy : null,
        program: /^[A-Z0-9]{6}$/.test(given?.program || '') ? given.program : null,
        role: typeof given?.role === 'string' && given.role ? given.role : null,
        kind: typeof given?.kind === 'string' && given.kind ? given.kind : null,
        manager: null, target: null, managerClaim: claim, managerError: null, managerIdentityChanged: false,
        ocRole: typeof given?.ocRole === 'string' ? given.ocRole : null,
      };
    }
    function openCodeManagerData(data, sid) {
      return !!data && data.schemaVersion === 1 && data.backend === 'opencode' && data.sessionId === sid &&
        data.target?.backend === 'opencode' && data.target.sessionId === sid && /^[a-f0-9]{64}$/.test(data.target.witness || '') &&
        data.capabilities?.send === true;
    }
    function revokeOpenCodeManager(session, msg) {
      session.managerIdentityChanged = true; session.target = null;
      session.capabilities = { ...session.capabilities, send: false, control: false, context: false };
      session.managerError = String(msg || 'OpenCode Manager authority changed').slice(0, 200);
    }
    function applyOpenCodeManager(session, data, { autoTarget = false } = {}) {
      const prior = session.manager, changed = !!session.managerIdentityChanged || (!!prior?.target && prior.target.witness !== data.target.witness);
      session.managerIdentityChanged = changed; session.target = changed ? null : data.target;
      session.manager = { ...data, context: data.context && typeof data.context === 'object' ? data.context : null };
      session.capabilities = {
        ...session.capabilities,
        send: data.capabilities?.send === true,
        control: data.capabilities?.control === true,
        context: data.capabilities?.context === true,
      };
      session.ocRole = 'manager'; session.managerError = null; session.managerReadError = null; session.managerReadAt = Date.now();
      if (typeof data.title === 'string' && data.title) session.title = data.title;
      for (const key of ['agent', 'directory']) if (typeof data[key] === 'string' && data[key]) session[key] = data[key];
      if (Number.isFinite(data.createdAt)) session.createdAt = data.createdAt;
      if (typeof data.busy === 'boolean' || data.busy === null) session.busy = data.busy ?? null;
      if (autoTarget && parentEditor && !state.targetAction && openCodeManagerTarget(session)) useTarget(session.target, true);
      return true;
    }
    // @beacon[
    //   id=opc-pane@validateOpenCodeManager,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=GET-only validation of an OpenCode Manager by its full sid: only the current selection intent and mounted session may adopt the witness or reach the parent editor handoff; a deliberate choice that finds no Manager withdraws through opcTargetIntent with its own selectionRevision.,
    // ]
    async function validateOpenCodeManager(session, generation, { autoTarget = true, intent = null } = {}) {
      try {
        const data = await json('/api/opencode/manager?' + new URLSearchParams({ id: session.id }));
        if (generation !== state.generation || state.session !== session || (intent && !selection.current(intent))) return false;
        if (!openCodeManagerData(data, session.id)) throw new Error('OpenCode Manager response schema/identity mismatch');
        const applied = applyOpenCodeManager(session, data, { autoTarget });
        if (autoTarget && intent && selection.current(intent) && !openCodeManagerTarget(session))
          targetIntent(selection.snapshot().selectionRevision, null);
        return applied;
      } catch (e) {
        if (generation === state.generation && state.session === session && (!intent || selection.current(intent))) {
          session.managerError = String(e.message || e).slice(0, 200);
          const authority = e.code === 409 && (e.status === 'not-manager' || e.status === 'identity');
          if (authority && session.manager) revokeOpenCodeManager(session, e.message);
          if (autoTarget && intent && selection.current(intent)) targetIntent(selection.snapshot().selectionRevision, null);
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
    //   id=opc-pane@leaveHeld,
    //   slice_labels=opc-pane,opc-codenomad-tools,
    //   kind=ast,
    //   comment=Desktop tool-pane auto-clear: once a different conversation shows, compare-and-clears any held tool mailbox selection belonging to the previous conversation without touching a newer click or restart.,
    // ]
    function leaveHeld() {
      if (!state.session) return;
      const here = identityOf(state.session), own = state.held, gone = [];
      if (own && own.conversation !== here) { gone.push(own); holdIn(null); }
      let pane = null; try { pane = doc.defaultView?.parent?.opcToolInspector?.held?.() || null; } catch (_) { pane = null; }
      const foreign = pane && !(own && own.epoch === pane.epoch && own.revision === pane.revision);
      if (foreign && (pane.backend === 'opencode' ? 'opencode:' + pane.sessionId !== here : isOpenCode(state.session) || state.session.backend === 'history')) gone.push(pane);
      for (const { epoch, revision } of gone)
        void json('/api/tool-selection/clear', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ epoch, revision }) }).catch(() => {});
    }

    function finishTarget(text, error) { clearTimeout(state.targetAction?.timer); state.targetAction = null; message('target-status', text, error); }
    function targetIntent(selectionRevision, target) {
      try { return parentEditor?.opcTargetIntent?.({ clientId, selectionRevision, target }) === true; } catch (_) { return false; }
    }
    function postTarget(a) {
      if (!a.live()) return;
      a.sent = true;
      a.timer = setTimeout(() => finishTarget('Target ACK timed out; application unknown, not claimed. Check this editor before another deliberate action.', true), 13000);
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
        if (!m.applied && a.backend !== 'opencode') {
          invalidateV2HostAuthority(a.executionId || state.session?.executionId);
        }
        if (m.pending === true && a.automatic && !m.applied) { clearTimeout(a.timer); message('target-status', m.reason || 'Connecting · checking the selected Manager again'); return; }
        finishTarget((m.applied ? (String(m.reason).startsWith('Ready:') ? '' : 'Ready: ') : 'Target not applied: ') + (m.reason || 'explicit parent editor ACK') +
          (a.editors.size > 1 ? ' · another pane tab is open; ' + (m.applied ? 'target applied here only' : 'no other tab was targeted') : ''), !m.applied);
      }
    }
    // @beacon[
    //   id=opc-pane@useClaudeTarget,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Integrated viewer addresses only its actual same-origin parent editor; BroadcastChannel discovers duplicate tabs without carrying target authority. Posts the target on the first direct presence under a 13 s ACK timeout, keeping Claude/Neon targetRef and OpenCode full-id witnesses strictly separated.,
    // ]
    function useTarget(target = selectionTarget(), automatic = false, forSession = state.session) {
      if (!automatic) state.viewOnly = null;
      const oc = isOpenCode(forSession), manager = oc ? openCodeManagerTarget(forSession) : null;
      if (oc && !manager) { message('target-status', 'Not a Send/Refine target: an OpenCode conversation is view-only here; the editor keeps its current target (OpenCode Send mode is unchanged).'); return; }
      const destination = oc ? manager : target;
      if (!destination || (state.blocked && !automatic)) return;
      if (!parentEditor) { message('target-status', 'Target not applied: standalone sessions is read-only. Use the sessions panel inside the pane you want to target.', true); return; }
      clearTimeout(state.targetAction?.timer);
      const action = { id: id(), sequence: ++state.targetSequence, backend: oc ? 'opencode' : hostBackend(forSession), target: destination, identity: identityOf(forSession), executionId: oc ? null : (forSession?.executionId || null), automatic, editorId: null, editors: new Set(), sent: false };
      state.targetAction = action;
      const live = () => state.targetAction === action && (action.backend === 'opencode' ?
        isOpenCode(state.session) && openCodeManagerTarget(state.session)?.sessionId === action.target.sessionId &&
          openCodeManagerTarget(state.session)?.witness === action.target.witness :
        !isOpenCode(state.session) && identityOf(state.session) === action.identity);
      action.live = live;
      message('target-status', automatic ? 'Connecting to ' + (forSession?.title || forSession?.id || forSession?.uuid) + ' · checking Send target' : 'Waiting for this parent editor; target not yet applied');
      const hello = { schemaVersion: 1, type: 'hello', clientId, requestId: action.id };
      parentEditor.postMessage(hello, origin);
      try { state.channel?.postMessage(hello); } catch (_) { /* optional duplicate discovery only */ }
    }

    // ---- Composer-only single-session /api/cards hold (P3 W2.3, Option A)
    // Starts ONLY when app.js calls watchComposer(executionId, listener) with a non-null id; strictly one
    // parked GET /api/cards?ids=<id>&since=V&hold=25 at a time (no interval, no second timer); stops cleanly on
    // watchComposer(null), pagehide, unload, or stopComposerWatch().
    const composerWatch = { id: null, listener: null, version: null, seededId: null, last: null, gen: 0, abort: null, timer: null };
    function stopComposerWatch(clearTarget = false) {
      composerWatch.gen++;
      clearTimeout(composerWatch.timer); composerWatch.timer = null;
      const prev = composerWatch.abort; composerWatch.abort = null; prev?.abort();
      if (clearTarget) {
        composerWatch.id = null; composerWatch.listener = null;
        composerWatch.seededId = null; composerWatch.last = null;
      }
    }
    async function composerCardsLoop(gen, sid) {
      let backoff = 1000;
      while (composerWatch.gen === gen && composerWatch.id === sid && typeof composerWatch.listener === 'function') {
        if (doc.hidden || view?.frameElement?.closest?.('[hidden]')) return;
        const useSince = typeof composerWatch.version === 'string' && !!composerWatch.version && composerWatch.seededId === sid;
        const params = new URLSearchParams({ ids: sid });
        if (useSince) { params.set('since', composerWatch.version); params.set('hold', String(CARDS_HOLD_SECONDS)); }
        const ctrl = new AbortController();
        composerWatch.abort = ctrl;
        const timeout = setTimeout(() => ctrl.abort(), CARDS_TIMEOUT_MS);
        try {
          const response = await fetch('/api/cards?' + params, { signal: ctrl.signal, cache: 'no-store', headers: { 'X-Pane-Tab': PANE_TAB_ID } });
          const raw = await response.text();
          if (composerWatch.gen !== gen || composerWatch.id !== sid) return;
          if (response.ok) {
            backoff = 1000;
            composerWatch.seededId = sid;
            const data = JSON.parse(raw);
            if (data && typeof data === 'object') {
              if (typeof data.version === 'string' && data.version) composerWatch.version = data.version;
              const card = data.cards && typeof data.cards === 'object' ? data.cards[sid] : undefined;
              const cardState = data.states && typeof data.states === 'object' ? (data.states[sid] || null) : null;
              if (card !== undefined) {
                composerWatch.last = { id: sid, card, state: cardState };
                if (typeof composerWatch.listener === 'function') {
                  try { composerWatch.listener(card, cardState, data); } catch (_) { /* listener error never kills watch */ }
                }
              }
            }
            continue;
          }
          await new Promise(resolve => { composerWatch.timer = setTimeout(resolve, backoff); });
          backoff = Math.min(backoff * 2, 5000);
        } catch (e) {
          if (composerWatch.gen !== gen || composerWatch.id !== sid) return;
          if (e?.name === 'AbortError' && ctrl.signal.aborted && composerWatch.abort !== ctrl) return;
          await new Promise(resolve => { composerWatch.timer = setTimeout(resolve, backoff); });
          backoff = Math.min(backoff * 2, 5000);
        } finally {
          clearTimeout(timeout);
          if (composerWatch.abort === ctrl) composerWatch.abort = null;
        }
      }
    }
    function startComposerWatch() {
      if (!composerWatch.id || typeof composerWatch.listener !== 'function') return;
      if (doc.hidden || view?.frameElement?.closest?.('[hidden]')) return;
      const sid = composerWatch.id;
      stopComposerWatch(false);
      void composerCardsLoop(composerWatch.gen, sid);
    }
    // @beacon[
    //   id=opc-pane@watchComposer,
    //   slice_labels=opc-pane,opc-v2,
    //   kind=ast,
    //   comment=Composer-only single-session /api/cards hold for desktop app.js applyClaudeCard: starts strictly when app.js registers a non-null executionId, compares composerWatch.id === nextId so fresh listener closures never abort/re-park a same-id hold, holds at most one parked /api/cards?ids=<id>&since=V&hold=25 request at a time, and stops cleanly on watchComposer(null), pagehide, or unload.,
    // ]
    function watchComposer(executionId, listener) {
      const nextId = typeof executionId === 'string' && executionId ? executionId : null;
      const nextListener = typeof listener === 'function' ? listener : null;
      if (!nextId || !nextListener) { stopComposerWatch(true); return; }
      const same = composerWatch.id === nextId;
      composerWatch.id = nextId;
      composerWatch.listener = nextListener;
      if (composerWatch.last?.id === nextId) {
        try { nextListener(composerWatch.last.card, composerWatch.last.state, { version: composerWatch.version, reset: false }); } catch (_) {}
      } else {
        composerWatch.last = null;
        composerWatch.seededId = null;
      }
      if (!same || (!composerWatch.abort && !composerWatch.timer)) startComposerWatch();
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

    // ---- Wire page lifecycle, dividers, editor messages, and V2 direct mounts
    // @beacon[
    //   id=opc-pane@wireHistory,
    //   slice_labels=opc-pane,opc-v2,opc-v2-programs,
    //   kind=ast,
    //   comment=Connects the desktop split dividers, page lifecycle visibility/composer-watch boundaries, parent editor message bridge, and wireV2Direct direct-mounted V2 Programs, Conversation, and Rounds controllers with zero V1 sidebar DOM or capture listeners.,
    // ]
    function wire() {
      programsShown();
      doc.addEventListener?.('visibilitychange', () => {
        programsShown();
        if (doc.hidden) stopComposerWatch(false);
        else if (composerWatch.id && composerWatch.listener && !composerWatch.abort && !composerWatch.timer) startComposerWatch();
      });
      view?.addEventListener?.('pagehide', () => { state.programsPageHidden = true; programsShown(); stopComposerWatch(false); });
      view?.addEventListener?.('beforeunload', () => stopComposerWatch(false));
      view?.addEventListener?.('unload', () => stopComposerWatch(false));
      view?.addEventListener?.('pageshow', () => {
        state.programsPageHidden = false; programsShown();
        if (composerWatch.id && composerWatch.listener && !composerWatch.abort && !composerWatch.timer) startComposerWatch();
      });
      sideDivider(); sideDivider(COLUMNS.view); sideDivider(COLUMNS.rounds);
      if ($('pane-view')) $('pane-view').onclick = () => { if (!viewShown()) return void showPane('view'); doc.documentElement.classList.remove('view-on'); viewChanged(); };
      try { if (typeof BroadcastChannel === 'function') { state.channel = new BroadcastChannel('pane-target-v1'); state.channel.onmessage = targetMessage; } } catch (_) { /* visible failure on deliberate action */ }
      view?.addEventListener?.('message', targetMessage);
      view?.addEventListener?.('message', event => {
        if (event.source === parentEditor && event.origin === origin && event.data?.schemaVersion === 1 && event.data?.type === 'host-launch') {
          void v2MarksClient?.fetchManagers?.(true)?.catch?.(() => {});
          v2ProgramsCtrl?.refresh?.(true);
        }
      });
      view?.addEventListener?.('message', event => {
        if (event.source === parentEditor && event.origin === origin && event.data?.schemaVersion === 1 &&
          event.data?.type === 'browse-session' && typeof event.data.uuid === 'string') {
          showPane('conversation');
          const uid = event.data.uuid;
          const mgr = (v2MarksClient?.getManagers?.() || []).find(m => m.id === 'agy-' + uid || m.id === 'cc-' + uid);
          void selectFromV2(mgr ? mgr.id : 'cc-' + uid, { forceTarget: true, fallbackAgyUuid: mgr ? null : uid });
        }
      });
      view?.addEventListener?.('message', event => {
        if (event.source === parentEditor && event.origin === origin && event.data?.schemaVersion === 1 &&
          event.data?.type === 'browse-opencode' && typeof event.data.sessionId === 'string' && OPENCODE_ID.test(event.data.sessionId)) {
          showPane('conversation');
          void selectFromV2(event.data.sessionId, { forceTarget: true });
        }
      });
      wireV2Direct();
    }

    // ---- Direct-mounted V2 Programs, Conversation, and Rounds
    function v2CanonicalId(session) {
      if (!session) return null;
      if (session.backend === 'history' && typeof session.key === 'string') {
        const idx = session.key.indexOf(':');
        return idx >= 0 ? session.key.slice(idx + 1) : session.key;
      }
      if (isOpenCode(session) && typeof session.id === 'string') return session.id;
      if (isAntigravity(session)) {
        if (typeof session.executionId === 'string' && session.executionId.startsWith('agy-')) return session.executionId;
        if (typeof session.uuid === 'string' && session.uuid) return 'agy-' + session.uuid;
      }
      if (typeof session.executionId === 'string' && /^(cc-|agy-)/.test(session.executionId)) return session.executionId;
      if (typeof session.uuid === 'string' && session.uuid) return 'cc-' + session.uuid;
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
    function v2SubjectToItemKey(subject) {
      if (typeof subject !== 'string' || !subject.startsWith('turn:')) return null;
      const rest = subject.slice(5), at = rest.indexOf('@');
      if (at <= 0) return null;
      const sid = rest.slice(0, at), msg = rest.slice(at + 1);
      if (sid.startsWith('cc-')) return 'item:claude:' + sid + '@' + msg;
      if (sid.startsWith('agy-')) return 'item:antigravity:' + sid + '@' + msg;
      if (sid.startsWith('ses_')) return 'item:opencode:' + sid + '@' + msg;
      return null;
    }
    function v2SessionBackend(sid) {
      if (typeof sid !== 'string') return 'claude';
      if (sid.startsWith('ses_')) return 'opencode';
      if (sid.startsWith('agy-')) return 'antigravity';
      return 'claude';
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
      state.generation++;
      state.session = session;
      state.scope = session.scopes?.[0] || null;
      leaveHeld();
    }
    async function selectFromV2(rawId, { forceReload = false, readOnly = false, forceTarget = false, fallbackAgyUuid = null } = {}) {
      if (typeof rawId !== 'string' || !rawId.trim()) return;
      const sid = rawId.trim();
      syncV2Selection(sid);
      showPane('conversation');
      if (readOnly) {
        const backend = v2SessionBackend(sid);
        setReadOnlySession(backend === 'opencode'
          ? { backend: 'opencode', source: 'opencode', id: sid, sessionRef: sid, scopes: [{ label: 'main', scopeRef: 'main' }] }
          : { backend, source: 'host', executionId: sid, uuid: sid.replace(/^(?:cc-|agy-)/i, ''), role: 'worker', scopes: [{ label: 'main', scopeRef: 'main' }] });
        return;
      }
      const mgrList = () => v2MarksClient?.getManagers?.() || [];
      let mgrEntry = mgrList().find(m => m.id === sid) || null;
      if (!mgrEntry && !forceTarget && !isKnownNonManager(sid) && !mgrList().length && v2MarksClient?.fetchManagers) {
        const lookupIntent = selection.begin('view');
        try { await v2MarksClient.fetchManagers(false); } catch (_) {}
        if (!selection.current(lookupIntent)) return;
        mgrEntry = mgrList().find(m => m.id === sid) || null;
      }
      if (OPENCODE_ID.test(sid)) {
        if (!forceTarget && !mgrEntry) {
          setReadOnlySession(openCodeSession({ id: sid, managerClaim: null }));
          return;
        }
        const intent = selection.begin('manager');
        if (forceReload && state.session && isOpenCode(state.session) && state.session.id === sid) {
          await browse(state.session, null, null, { intent, reload: true });
        } else {
          await openOpenCode(mgrEntry ? { id: sid, title: v2ManagerNamesOf(mgrEntry)[0] || sid, role: 'manager', manager: true } : sid, { intent });
        }
        return;
      }
      const canonicalHostId = HOST_EXEC_ID.test(sid) ? sid : (CLAUDE_UUID.test(sid) ? 'cc-' + sid : null);
      if (canonicalHostId) {
        if (!forceTarget && !mgrEntry) {
          const backend = v2SessionBackend(canonicalHostId);
          setReadOnlySession({ backend, source: 'host', executionId: canonicalHostId, uuid: canonicalHostId.slice(canonicalHostId.indexOf('-') + 1), role: 'worker', scopes: [{ label: 'main', scopeRef: 'main' }] });
          return;
        }
        const intent = selection.begin('manager');
        const cached = v2HostAuthority.get(canonicalHostId) || null;
        const staleCache = !isHostAuthorityFresh(cached, mgrEntry) || state.session?.executionId === canonicalHostId;
        const forceFetch = forceReload || forceTarget || staleCache;
        let row = await ensureV2HostAuthority(canonicalHostId, { force: forceFetch });
        if (!row && fallbackAgyUuid && CLAUDE_UUID.test(fallbackAgyUuid) && selection.current(intent)) {
          row = await ensureV2HostAuthority('agy-' + fallbackAgyUuid, { force: forceFetch });
          if (!selection.current(intent)) return;
          if (row) syncV2Selection('agy-' + fallbackAgyUuid);
        }
        if (!selection.current(intent)) return;
        if (row) {
          await browse(row, null, null, { intent, reload: forceReload || state.session?.sessionRef === row.sessionRef });
        }
      }
    }
    function desktopV2EditNote(item) {
      const editor = noteEditor();
      if (!editor || !item?.subject || !v2MarksClient) return false;
      const itemKey = v2SubjectToItemKey(item.subject);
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
    function replyView() { try { return globalThis.parent !== globalThis && globalThis.parent?.opcReply?.open ? globalThis.parent.opcReply : null; } catch (_) { return null; } }
    function desktopV2Reply(turn) {
      const rv = replyView();
      if (!rv || !turn?.subject) return false;
      const itemKey = v2SubjectToItemKey(turn.subject);
      if (!itemKey) return false;
      const sid = turn.session_id || state.v2SelectedId || '';
      const backend = v2SessionBackend(sid);
      const refObj = backend === 'opencode' ? { backend, id: sid } : { backend, uuid: sid.replace(/^(?:cc-|agy-)/, '') };
      return rv.open({
        star: { key: itemKey, ref: refObj },
        archived: archived(state.session),
        who: turn.role === 'user' ? 'user' : 'assistant',
        speaker: turn.role === 'user' ? 'You' : 'Assistant',
        time: turn.ts ? new Date(turn.ts).toISOString() : null,
        title: state.session ? sessionName(state.session) : (turn.session_name || sid),
        text: turn.text || turn.excerpt || '',
      });
    }
    function desktopV2ReadAloud(turnOrItem) {
      if (!globalThis.opcReadAloud?.open || !turnOrItem) return false;
      const textBody = String(turnOrItem.text || turnOrItem.excerpt || '').trim();
      if (!textBody) return false;
      const sid = turnOrItem.session_id || state.v2SelectedId || '';
      const backend = v2SessionBackend(sid);
      const convId = backend === 'opencode' ? sid : sid.replace(/^(?:cc-|agy-)/, '');
      const msgId = (typeof turnOrItem.subject === 'string' && turnOrItem.subject.includes('@')) ? turnOrItem.subject.split('@').slice(1).join('@') : String(turnOrItem.seq ?? '');
      const curSid = v2CanonicalId(state.session);
      const sameHostManager = !!state.session && !isOpenCode(state.session) && !archived(state.session)
        && state.session.source === 'host' && role(state.session) === 'manager'
        && ref(state.target) && state.session.targetRef === state.target
        && !!sid && curSid === sid && hostBackend(state.session) === backend;
      const contextQuery = backend === 'opencode' ? { backend: 'opencode', id: sid } : sameHostManager ? { backend, targetRef: state.target } : null;
      const who = turnOrItem.role === 'user' ? 'user' : 'assistant';
      const sessionLabel = (state.session && (!sid || curSid === sid)) ? sessionName(state.session) : (turnOrItem.session_name || sid);
      const title = [sessionLabel, who === 'user' ? 'You' : 'Assistant', turnOrItem.ts ? fullTime(Math.floor(turnOrItem.ts / 1000)) : ''].filter(Boolean).join(' · ');
      return globalThis.opcReadAloud.open({
        doc,
        backend,
        conversation: convId || backend,
        message: msgId,
        part: 'text',
        text: textBody,
        time: turnOrItem.ts ? new Date(turnOrItem.ts).toISOString() : null,
        speaker: who === 'user' ? 'the user' : 'the assistant',
        title,
        contextQuery,
        contextNote: contextQuery ? '' : 'no conversation context (this view is not a main conversation path)',
        settings: readAloudSettings,
      });
    }
    function desktopV2InspectTool({ sessionId, turn, tool }) {
      const insp = parentEditor?.opcToolInspector;
      if (!insp || typeof insp.showV2Tool !== 'function' || !v2MarksClient || !sessionId || !tool?.id) return false;
      const sessionTitle = state.session ? sessionName(state.session) : sessionId;
      const runtime = v2SessionBackend(sessionId);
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

    // @beacon[
    //   id=opc-v2@wireV2Direct,
    //   slice_labels=opc-pane,opc-v2,opc-v2-toggle,opc-v2-programs,opc-v2-conversation,opc-v2-rounds,
    //   kind=ast,
    //   comment=Direct-mounts shared V2 Programs, Conversation, and unified Rounds+Starred modules into desktop #v2-programs-host, #v2-conv-host, and #v2-rounds-host (zero iframes, zero V1/V2 toggle) sharing one opcV2Marks client, wires desktop callbacks (onInspectTool, onEditNote -> opcNoteEditor, onReply -> reply.js, onReadAloud -> read-aloud.js, onOpenView/onOpenProgram/onOpenReport -> View, onSelectSession -> Dictation target sync, onNewSession -> V1 dialog overlay), prefetches on-demand /api/claude/target authority for the primary Manager, and handles :9912-down HTTP 503 bootstrap recovery via /api/v2/health retry + dynamic asset injection.,
    // ]
    function wireV2Direct() {
      const programsHost = $('v2-programs-host'), convHost = $('v2-conv-host'), roundsHostEl = $('v2-rounds-host');
      const roundsPaneVisible = () => !parentEditor || !!doc.documentElement?.classList?.contains('rounds-on');
      const programsPaneVisible = () => !parentEditor || !doc.documentElement?.classList?.contains('hide-sidebar');

      const showBootUnavailable = msg => {
        const textMsg = msg || 'Manager App V2 unavailable (restarting?) — retrying…';
        for (const host of [programsHost, convHost, roundsHostEl]) {
          if (!host) continue;
          let box = host.querySelector('.v2-boot-unavail');
          if (!box) { box = doc.createElement('div'); box.className = 'v2-boot-unavail'; box.setAttribute('role', 'status'); host.replaceChildren(box); }
          box.textContent = textMsg;
        }
      };
      const loadScriptSequential = src => new Promise((resolve, reject) => {
        const s = doc.createElement('script');
        s.src = src;
        s.onload = () => resolve();
        s.onerror = () => reject(new Error('Failed to load ' + src));
        (doc.head || doc.body || doc.documentElement).append(s);
      });
      const ensureV2Stylesheet = () => {
        const href = '/v2/v2-widgets.css';
        const existing = [...doc.querySelectorAll('link[rel="stylesheet"]')].find(l => (l.getAttribute('href') || '').split('?')[0] === href);
        if (existing) existing.remove();
        const link = doc.createElement('link');
        link.rel = 'stylesheet';
        link.href = href + '?r=' + Date.now();
        (doc.head || doc.documentElement).append(link);
      };
      const openNewDialog = kind => {
        const btn = $(kind==='sub'?'history-new-sub':'history-new-manager');
        if (btn && typeof btn.onclick === 'function') btn.click();
        else v2ConvCtrl?.setStatus('New session controls require the Manager App editor (:9911).');
      };

      const mountDirectModules = () => {
        if (!v2Direct || !globalThis.opcV2Marks || !globalThis.opcV2Conversation || !globalThis.opcV2Rounds) return false;
        if (programsHost && !globalThis.opcV2Programs) return false;
        if (v2BootTimer) { clearInterval(v2BootTimer); v2BootTimer = null; }
        if (!v2MarksClient) {
          v2MarksClient = globalThis.opcV2Marks.createMarksClient({ doc });
          v2MarksClient.subscribe?.(ev => {
            if (ev?.type === 'managers') {
              prefetchTopV2Manager();
              refreshReplyDestination();
            }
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
              onReadAloud: globalThis.opcReadAloud?.open ? desktopV2ReadAloud : null,
              onOpenView: (handle, orig) => openView(handle, orig || { from: 'programs' }),
            },
          });
          void v2MarksClient.fetchManagers(true).then(() => prefetchTopV2Manager()).catch(() => {});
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
              onReadAloud: globalThis.opcReadAloud?.open ? desktopV2ReadAloud : null,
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
              onReadAloud: globalThis.opcReadAloud?.open ? desktopV2ReadAloud : null,
              onOpenView: (handle, orig) => openView(handle, orig || { from: 'rounds' }),
            },
          });
        }
        return true;
      };

      if (v2Direct) {
        if (!mountDirectModules()) {
          showBootUnavailable();
          let loadingAssets = false;
          v2BootTimer = setInterval(async () => {
            if (loadingAssets || doc.hidden) return;
            try {
              const resp = await fetch('/api/v2/health', { cache: 'no-store' });
              if (!resp.ok) return;
              loadingAssets = true;
              ensureV2Stylesheet();
              const bust = '?r=' + Date.now();
              for (const path of ['/v2/markdown.js', '/v2/v2-marks-client.js', '/v2/v2-programs-pane.js', '/v2/v2-conversation-core.js', '/v2/v2-rounds-pane.js']) {
                await loadScriptSequential(path + bust);
              }
              mountDirectModules();
            } catch (_) {
              showBootUnavailable();
            } finally {
              loadingAssets = false;
            }
          }, 3000);
        }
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
      revealInList, originOf, openInView, callTurn, callStar, showPane, openView, showTurn, viewChanged, roundsHost,
      programsShown, conversationKey, currentManager, openCurrentManager,
      watchComposer, stopComposerWatch, ensureV2HostAuthority, selectFromV2,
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
      turnOf: callRef => history.callTurn(callRef),
      starOf: callRef => history.callStar(callRef),
      watchComposer: (execId, listener) => history.watchComposer(execId, listener),
    });
  }
})();
