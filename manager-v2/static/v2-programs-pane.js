/* Manager App v2 shared direct-mount Programs pane (Room-only).
 * Mounted directly in desktop sessions.html (#v2-programs-host), phone /m (#m-programs-host),
 * and /v2/ (#v2-programs-host) with zero iframes and strictly .v2-mount-scoped DOM.
 *
 * Strictly Room-only (D-63 / D-94):
 * - Programs, card_summary, seat_cards, time_spark, and capabilities from GET /api/v2/programs.
 * - Hover/touch program card detail from GET /api/v2/programs/<handle>/card (fail-closed until Room.card).
 * - ONE universal HTML-reports interface via GET /api/v2/reports (fail-closed until Room.reports).
 * - Token spark fails closed on Ticket [ap:M89373] (zero :9911 /api/tokens, zero open_meta).
 */
(() => {
  'use strict';

  const HOVER_DELAY_MS = 220;
  const HOLD_DELAY_MS = 450;
  const DETAIL_SESSIONS_LIMIT = 300;
  const DETAIL_REFRESH_MS = 60000;
  const SECTION_FOLDS_KEY = 'v2_programs_sections_v1';

  function waitingOnLines(prog) {
    if (!prog || typeof prog !== 'object') return [];
    const raw = (typeof prog.shows === 'string' && prog.shows.trim())
      ? prog.shows.trim()
      : (typeof prog.status === 'string' ? prog.status.trim() : '');
    if (!raw || !/^waiting\b/i.test(raw)) return [];
    if (/^waiting on\s+/i.test(raw)) {
      const rest = raw.replace(/^waiting on\s+/i, '').trim();
      if (!rest) return [raw];
      const items = rest.split(/(?:\r?\n|,\s*|;\s*)/).map(s => s.trim()).filter(Boolean);
      return items.map(item => (/^waiting\b/i.test(item) ? item : `waiting on ${item}`));
    }
    return raw.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  }

  function isRunningProgram(prog) {
    if (!prog || typeof prog !== 'object') return false;
    if (typeof prog.has_running_sessions === 'boolean') return prog.has_running_sessions;
    const openCount = Number.isInteger(prog.open_count) ? prog.open_count : (Array.isArray(prog.sessions) ? prog.sessions.length : 0);
    return openCount > 0;
  }

  function isClosedSession(sess) {
    if (!sess || typeof sess !== 'object') return false;
    return sess.live_state === 'stopped' || sess.state === 'closed' || sess.lifecycle === 'closed';
  }

  function sessionRecencyScore(sess) {
    if (!sess || typeof sess !== 'object') return 0;
    const raw = sess.last_activity_at ?? sess.stopped_at ?? sess.started_at ?? 0;
    const num = Number(raw);
    return Number.isFinite(num) ? num : 0;
  }

  function cmpForestSiblings(a, b) {
    const aClosed = isClosedSession(a);
    const bClosed = isClosedSession(b);
    if (aClosed !== bClosed) return aClosed ? 1 : -1;
    const diff = sessionRecencyScore(b) - sessionRecencyScore(a);
    if (diff !== 0) return diff;
    return String(a.id || '').localeCompare(String(b.id || ''));
  }

  function shortParentId(pid) {
    if (typeof pid !== 'string') return '';
    const trimmed = pid.trim();
    return trimmed.length > 16 ? trimmed.slice(0, 12) + '…' : trimmed;
  }

  // Build a parent -> children forest strictly from each row's recorded `parent`.
  // Any row whose parent is absent, self, or outside the returned set becomes a root
  // (never guessed or fetched); a 4-line visited guard keeps cyclic data safe.
  function buildSessionForest(sessions) {
    const list = Array.isArray(sessions) ? sessions : [];
    const byId = new Map();
    for (const s of list) {
      if (!s || typeof s.id !== 'string' || !s.id || byId.has(s.id)) continue;
      byId.set(s.id, s);
    }
    const childrenByParent = new Map();
    const rawRoots = [];
    for (const s of byId.values()) {
      const p = (typeof s.parent === 'string' && s.parent.trim()) ? s.parent.trim() : null;
      if (p && p !== s.id && byId.has(p)) {
        if (!childrenByParent.has(p)) childrenByParent.set(p, []);
        childrenByParent.get(p).push(s);
      } else {
        rawRoots.push({ sess: s, externalParent: (p && p !== s.id) ? p : null });
      }
    }
    rawRoots.sort((a, b) => cmpForestSiblings(a.sess, b.sess));
    const visited = new Set();
    const buildNode = (sess, externalParent) => {
      visited.add(sess.id);
      const kids = [...(childrenByParent.get(sess.id) || [])].sort(cmpForestSiblings);
      const children = [];
      for (const kid of kids) {
        if (!visited.has(kid.id)) children.push(buildNode(kid, null));
      }
      return { sess, externalParent, children };
    };
    const roots = [];
    for (const entry of rawRoots) {
      if (!visited.has(entry.sess.id)) roots.push(buildNode(entry.sess, entry.externalParent));
    }
    if (visited.size < byId.size) {
      const rest = [...byId.values()].filter(s => !visited.has(s.id)).sort(cmpForestSiblings);
      for (const s of rest) {
        if (!visited.has(s.id)) roots.push(buildNode(s, null));
      }
    }
    return roots;
  }

  function detailCapNoticeText(dl) {
    if (!dl || dl.status !== 'loaded') return '';
    const lim = Number.isInteger(dl.limit) ? dl.limit : DETAIL_SESSIONS_LIMIT;
    if (dl.mode === 'all') {
      if (dl.closedNotLoaded && dl.openCapped) {
        return `Showing the ${dl.openCount} newest open sessions (${lim}-session bound) — more open sessions exist in Room; closed history was not loaded.`;
      }
      if (dl.closedNotLoaded) {
        return `Showing ${dl.openCount} open sessions (${lim}-session bound reached) — closed history was not loaded.`;
      }
      if (dl.closedCapped) {
        return `Showing ${dl.openCount} open and the ${dl.closedCount} newest closed sessions (${lim}-session bound) — older closed sessions exist in Room.`;
      }
      if (dl.openCapped) {
        return `Showing the ${dl.openCount} newest open and ${dl.closedCount} closed sessions (${lim}-session bound) — more open sessions exist in Room.`;
      }
      return '';
    }
    if (dl.openCapped || dl.hasMore) {
      return `Showing the ${dl.openCount} newest open sessions (${lim}-session bound) — more open sessions exist in Room.`;
    }
    return '';
  }

  function fmtDuration(ms) {
    const v = Number(ms);
    if (!Number.isFinite(v) || v <= 0) return '<1m';
    const sec = Math.floor(v / 1000);
    if (sec < 60) return sec + 's';
    const min = Math.floor(sec / 60);
    if (min < 60) return min + 'm';
    const hr = Math.floor(min / 60);
    if (hr < 48) return hr + 'h' + (min % 60 ? ' ' + (min % 60) + 'm' : '');
    const days = Math.floor(hr / 24);
    return days + 'd' + (hr % 24 ? ' ' + (hr % 24) + 'h' : '');
  }

  function fmtTimestamp(val) {
    if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) return '';
    const ms = val < 1e11 ? val * 1000 : val;
    try {
      return new Date(ms).toLocaleString([], {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch (_) {
      return '';
    }
  }

  function formatCardTimestamp(val, fmtRel) {
    const ms = toMs(val);
    if (ms == null) return null;
    const rel = typeof fmtRel === 'function' ? fmtRel(ms) : '';
    const ts = fmtTimestamp(ms);
    const text = [rel ? `${rel} ago` : '', ts].filter(Boolean).join(' · ');
    if (!text) return null;
    return { text, title: new Date(ms).toISOString().replace('T', ' ').replace('Z', ' UTC') };
  }

  function formatCardOwedRow(item) {
    if (!item || typeof item !== 'object') return '';
    const text = typeof item.text === 'string' ? item.text.trim() : '';
    const owners = Array.isArray(item.owners)
      ? item.owners.map(o => String(o || '').trim()).filter(Boolean)
      : [];
    if (owners.length === 1 && text && text.toLowerCase().startsWith(owners[0].toLowerCase() + ':')) {
      return text;
    }
    const prefix = owners.join(' + ');
    if (prefix && text) return `${prefix}: ${text}`;
    return text || prefix || String(item.action_kind || '');
  }

  function formatProgramActivity(prog, nowMs = Date.now()) {
    const ms = toMs(prog.last_active_ms) || toMs(prog.last_active_at);
    if (ms == null) return { text: 'Last active: not recorded', title: 'No session activity is recorded in Room.' };
    const seconds = Math.max(0, Math.floor((nowMs - ms) / 1000));
    const ago = seconds < 60 ? 'just now' : seconds < 3600 ? `${Math.floor(seconds / 60)} min ago`
      : seconds < 86400 ? `${Math.floor(seconds / 3600)} h ago` : `${Math.floor(seconds / 86400)} d ago`;
    return { text: `Last active: ${ago}`, title: `Last active: ${new Date(ms).toISOString().replace('T', ' ').replace('Z', ' UTC')}` };
  }

  function shortModel(raw) {
    if (typeof raw !== 'string') return '';
    const trimmed = raw.trim();
    if (!trimmed) return '';
    const slash = trimmed.indexOf('/');
    return slash >= 0 && slash < trimmed.length - 1 ? trimmed.slice(slash + 1) : trimmed;
  }

  function formatModelEffort(sess) {
    if (!sess || typeof sess !== 'object') return { text: '', title: '' };
    const confirmed = typeof sess.model === 'string' && sess.model.trim() ? sess.model.trim() : null;
    const requested = typeof sess.requested_model === 'string' && sess.requested_model.trim() ? sess.requested_model.trim() : null;
    const effort = typeof sess.effort === 'string' && sess.effort.trim() ? sess.effort.trim() : null;
    const parts = [];
    const tips = [];
    if (confirmed) {
      parts.push(shortModel(confirmed));
      tips.push('Model (confirmed): ' + confirmed);
    } else if (requested) {
      parts.push(shortModel(requested) + ' (req)');
      tips.push('Requested model (not engine-confirmed): ' + requested);
    }
    if (effort) {
      parts.push(effort);
      tips.push((sess.runtime === 'opencode' ? 'Requested effort: ' : 'Effort: ') + effort);
    }
    return { text: parts.join(' · '), title: tips.join(' · ') };
  }

  function basisLabel(basis) {
    const map = {
      context_at: 'ctx',
      last_activity_at: 'activity',
      started_at: 'started',
      program_birth: 'birth',
      stance: 'stance',
      sealed: 'sealed',
      open_session_start: 'session start',
      open_session_stop: 'session stop',
      open_session_context: 'session ctx',
      open_session_activity: 'session activity',
    };
    return map[basis] || basis || '';
  }

  function toMs(val) {
    if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) return null;
    return val < 1e11 ? Math.round(val * 1000) : Math.round(val);
  }

  function formatSessionTimes(sess, fmtRel) {
    const startedMs = toMs(sess.started_ms) || toMs(sess.created_at) || toMs(sess.started_at);
    const lastMs = toMs(sess.last_recorded_ms) || toMs(sess.last_recorded_at);
    const basis = sess.last_recorded_basis || null;
    const parts = [];
    const tips = [];
    if (startedMs) {
      const rel = fmtRel(startedMs);
      if (rel) parts.push('started ' + rel);
      const ts = fmtTimestamp(startedMs);
      if (ts) tips.push('Started: ' + ts);
    }
    if (lastMs && (!startedMs || Math.abs(lastMs - startedMs) >= 60000)) {
      const rel = fmtRel(lastMs);
      // A covering stop's stopped_at is a recorded time, not a turn: neutral prefix, no state word.
      const lbl = basis === 'stopped_at' ? 'recorded' : (basisLabel(basis) || 'recorded');
      if (rel) parts.push(`${lbl} ${rel}`);
      const ts = fmtTimestamp(lastMs);
      if (ts) tips.push(`Last recorded (${basis || 'recorded'}): ${ts}`);
    }
    return { compact: parts.join(' · '), title: tips.join(' · ') };
  }

  // Room's own shown-state word for a live or idle turn, verbatim; anything else
  // (not known, waiting, gone, missing, other case) is absence, never relabeled.
  function shownLiveIdle(sess) {
    const shows = sess ? sess.shows : null;
    if (shows === 'running' || shows === 'idle' || shows === 'prompt open' || shows === 'no prompt open') return shows;
    return '';
  }

  function computeProgramTimeSpan(prog, closedSessions, fmtRel) {
    if (Array.isArray(closedSessions)) {
      const all = [...(prog.sessions || []), ...closedSessions];
      let firstMs = toMs(prog.started_at);
      let firstBasis = firstMs ? 'program_birth' : null;
      let lastMs = null;
      let lastBasis = null;
      const considerMax = (ms, basis) => {
        if (!ms) return;
        if (lastMs == null || ms > lastMs) { lastMs = ms; lastBasis = basis; }
      };
      considerMax(toMs(prog.started_at), 'program_birth');
      considerMax(toMs(prog.stance_at), 'stance');
      considerMax(toMs(prog.sealed_at), 'sealed');
      for (const s of all) {
        const sMs = toMs(s.started_ms) || toMs(s.started_at);
        if (sMs && (firstMs == null || sMs < firstMs)) { firstMs = sMs; firstBasis = 'started_at'; }
        considerMax(toMs(s.last_recorded_ms) || toMs(s.last_recorded_at), s.last_recorded_basis || 'started_at');
        considerMax(toMs(s.last_activity_at), 'last_activity_at');
      }
      if (!firstMs && !lastMs) return { text: '', title: '' };
      const parts = [];
      const tips = [];
      if (firstMs) {
        parts.push('First session: ' + fmtTimestamp(firstMs));
        tips.push(`First recorded (${firstBasis}): ${fmtTimestamp(firstMs)}`);
      }
      if (lastMs) {
        const bLbl = lastBasis === 'stopped_at' ? '' : basisLabel(lastBasis);
        parts.push('Last recorded: ' + fmtTimestamp(lastMs) + (bLbl ? ` (${bLbl})` : ''));
        tips.push(`Last recorded (${lastBasis}): ${fmtTimestamp(lastMs)}`);
      }
      return { text: parts.join(' · '), title: tips.join(' · ') };
    }
    const firstMs = toMs(prog.first_recorded_ms) || toMs(prog.first_recorded_at);
    const lastMs = toMs(prog.last_recorded_ms) || toMs(prog.last_recorded_at);
    if (!firstMs && !lastMs) return { text: '', title: '' };
    const parts = [];
    const tips = [];
    if (firstMs) {
      const rel = fmtRel(firstMs) || fmtTimestamp(firstMs);
      parts.push('Started ' + rel);
      tips.push(`First recorded (${prog.first_recorded_basis || 'recorded'}): ${fmtTimestamp(firstMs)}`);
    }
    if (lastMs) {
      const rel = fmtRel(lastMs) || fmtTimestamp(lastMs);
      const bLbl = prog.last_recorded_basis === 'stopped_at' ? '' : basisLabel(prog.last_recorded_basis);
      parts.push('Last ' + rel + (bLbl ? ` (${bLbl})` : ''));
      tips.push(`Last recorded (${prog.last_recorded_basis || 'recorded'}): ${fmtTimestamp(lastMs)}`);
    }
    tips.push('open/program rows; tap Closed for full session span');
    return { text: parts.join(' · '), title: tips.join(' · ') };
  }

  function normalizeSessionMarks(entry) {
    const src = (entry && typeof entry === 'object' && !Array.isArray(entry)) ? entry : null;
    const name = (typeof src?.name === 'string' && src.name.trim()) ? src.name.trim() : null;
    const managerSession = (typeof src?.manager_session === 'string' && src.manager_session.trim())
      ? src.manager_session.trim()
      : null;
    const tags = Array.isArray(src?.tags)
      ? src.tags.filter(t => typeof t === 'string' && t)
      : [];
    return {
      starred: Boolean(src?.starred),
      pinned: Boolean(src?.pinned),
      name,
      manager_session: managerSession,
      tags,
    };
  }

  function sessionMarksEqual(a, b) {
    if (a.starred !== b.starred || a.pinned !== b.pinned) return false;
    if (a.name !== b.name || a.manager_session !== b.manager_session) return false;
    if (a.tags.length !== b.tags.length) return false;
    for (let i = 0; i < a.tags.length; i += 1) {
      if (a.tags[i] !== b.tags[i]) return false;
    }
    return true;
  }

  function resolveSessionDisplayName(sess, markName) {
    if (markName) return markName;
    const label = (typeof sess.label === 'string' && sess.label.trim())
      ? sess.label.trim()
      : ((typeof sess.title === 'string' && sess.title.trim()) ? sess.title.trim() : null);
    return label || sess.id;
  }

  function safeReportHref(raw) {
    if (typeof raw !== 'string') return null;
    const s = raw.trim();
    if (!s) return null;
    if (/^https?:\/\//i.test(s) || (s.startsWith('/') && !s.startsWith('//'))) return s;
    return null;
  }

  function buildTimeSparkEl(doc, timeSpark) {
    const wrap = doc.createElement('span');
    wrap.className = 'v2-spark v2-spark-time';
    const avail = !!(timeSpark && timeSpark.available && Array.isArray(timeSpark.buckets) && timeSpark.buckets.length);
    wrap.dataset.available = String(avail);
    if (!avail) {
      const reason = (timeSpark && timeSpark.reason) || 'no Room.sessions window';
      wrap.title = `Time activity unavailable (${reason})`;
      wrap.setAttribute('aria-label', wrap.title);
      const track = doc.createElement('span');
      track.className = 'v2-spark-unavail';
      wrap.append(track);
      return wrap;
    }
    const buckets = timeSpark.buckets;
    const maxVal = Math.max(1, ...buckets.map(v => Number(v) || 0));
    const dur = fmtDuration(timeSpark.duration_ms);
    const seats = Number(timeSpark.seat_count || 0);
    const active = Number(timeSpark.active_count || 0);
    wrap.title = `Time window: ${dur} · ${seats} Room seat${seats === 1 ? '' : 's'}${active ? ` (${active} active)` : ''}`;
    wrap.setAttribute('aria-label', wrap.title);

    const bars = doc.createElement('span');
    bars.className = 'v2-spark-bars';
    bars.setAttribute('aria-hidden', 'true');
    for (const raw of buckets) {
      const val = Number(raw) || 0;
      const col = doc.createElement('span');
      col.className = 'v2-spark-bar' + (val > 0 ? ' lit' : '');
      const pct = val > 0 ? Math.max(18, Math.round((val / maxVal) * 100)) : 8;
      col.style.height = pct + '%';
      bars.append(col);
    }
    wrap.append(bars);
    return wrap;
  }

  function buildTokenSparkEl(doc, tokenSpark) {
    const wrap = doc.createElement('span');
    wrap.className = 'v2-spark v2-spark-token';
    const avail = !!(tokenSpark && tokenSpark.available && Array.isArray(tokenSpark.series) && tokenSpark.series.length);
    wrap.dataset.available = String(avail);
    if (!avail) {
      const reason = (tokenSpark && tokenSpark.reason) || 'D-63 · Ticket [ap:M89373] not served';
      wrap.title = `Token spark unavailable (${reason})`;
      wrap.setAttribute('aria-label', wrap.title);
      const track = doc.createElement('span');
      track.className = 'v2-spark-unavail';
      wrap.append(track);
      return wrap;
    }
    const series = tokenSpark.series;
    const maxVal = Math.max(1, ...series.map(v => Number(v) || 0));
    wrap.title = `Token usage (${series.length} buckets)`;
    wrap.setAttribute('aria-label', wrap.title);
    const bars = doc.createElement('span');
    bars.className = 'v2-spark-bars';
    bars.setAttribute('aria-hidden', 'true');
    for (const raw of series) {
      const val = Number(raw) || 0;
      const col = doc.createElement('span');
      col.className = 'v2-spark-bar v2-spark-bar-tok' + (val > 0 ? ' lit' : '');
      const pct = val > 0 ? Math.max(18, Math.round((val / maxVal) * 100)) : 8;
      col.style.height = pct + '%';
      bars.append(col);
    }
    wrap.append(bars);
    return wrap;
  }

  function positionFloating(doc, el, anchorEl, mode) {
    const win = doc.defaultView || globalThis;
    const vw = Number(win.innerWidth || 800);
    const vh = Number(win.innerHeight || 600);
    if (mode === 'phone' || vw <= 640) {
      el.classList.add('v2-float-sheet');
      el.style.left = '';
      el.style.top = '';
      return;
    }
    el.classList.remove('v2-float-sheet');
    const rect = anchorEl?.getBoundingClientRect?.();
    if (!rect) return;
    const width = el.offsetWidth || 340;
    const height = el.offsetHeight || 220;
    let left = rect.right + 8;
    if (left + width > vw - 8) left = Math.max(8, rect.left - width - 8);
    if (left + width > vw - 8) left = Math.max(8, vw - width - 8);
    let top = rect.top;
    if (top + height > vh - 8) top = Math.max(8, vh - height - 8);
    el.style.left = Math.round(left) + 'px';
    el.style.top = Math.round(top) + 'px';
  }

  // @beacon[
  //   id=opc-v2@mountV2Programs,
  //   slice_labels=opc-v2,opc-v2-programs,opc-programs,opc-cards-reports,
  //   kind=ast,
  //   comment=Shared desktop/phone/standalone Programs pane: 24h default with 1h/6h/7d and independent mark pills (no unbounded All) selecting bounded Room views on request, server-owned running-first activity order, full wrapping program titles with waiting-on lines beneath, Last active + open count row, top-level open-root card preview (from existing seat_cards), bottom-row actions/reports/arrow, four persisted expandable sections keeping (none) headers when empty, and honest visible cap notices. Reports popover fetches /api/v2/reports?program=...&include_also=1 with clickable /r/<ID>/ title and HTML ↗ link beside Page ↗; hover card renders Reports (N) links after open Owed. Program detail performs one bounded program-specific Room read on open (open forest from recorded parent only), one bounded open-first combined forest read on Load closed (300 cap with honest cap/unloaded-closed notice), detail-only manual refresh, and a single-shot 60s refresh strictly while one detail view is visible (stopped on close, setVisible(false), doc.hidden, destroy, or stale sequence; zero list polling). Preserve provenance, closed-row mark adoption, reports, lifecycle controls and purged-session calm handling.,
  // ]
  function mountV2Programs(hostEl, options = {}) {
    if (!hostEl) throw new Error('mountV2Programs requires a host element');
    const M = globalThis.opcV2Marks;
    if (!M) throw new Error('opcV2Marks must be loaded before opcV2Programs');

    const doc = hostEl.ownerDocument || document;
    const win = doc.defaultView || globalThis;
    const marksClient = options.marksClient || M.createMarksClient({ doc });
    const mode = options.mode === 'phone' ? 'phone' : options.mode === 'standalone' ? 'standalone' : 'desktop';
    const callbacks = options.callbacks || {};
    const showPasteForm = options.showPasteForm !== undefined ? !!options.showPasteForm : mode === 'standalone';
    const showNewButtons = options.showNewButtons !== undefined ? !!options.showNewButtons : (typeof callbacks.onNewSession === 'function');

    function readSectionFolds() {
      try {
        const raw = win.localStorage?.getItem(SECTION_FOLDS_KEY);
        if (!raw) return {};
        const parsed = JSON.parse(raw);
        return (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ? parsed : {};
      } catch (_) {
        return {};
      }
    }

    const savedFolds = readSectionFolds();
    const state = {
      mode,
      visible: options.visible !== false,
      activeSessionId: options.sessionId ? M.extractId(options.sessionId) : null,
      programsData: null,
      activeProgramHandle: null,
      programFilter: '24h', // Window or independent mark view, selected on the server.
      programsReadSeq: 0,
      busy: false,
      destroyed: false,
      sectionOpen: {
        running_programs: savedFolds.running_programs !== false,
        running_seats: savedFolds.running_seats !== false,
        recent_programs: savedFolds.recent_programs !== false,
        recent_seats: savedFolds.recent_seats !== false,
      },
      hoverEl: null,
      hoverHandle: null,
      hoverTimer: null,
      hoverCloseTimer: null,
      reportsEl: null,
      reportsAnchor: null,
      detailReadSeq: 0,
      detailRefreshTimer: null,
      detailLoad: null, // { handle, mode: 'open'|'all', status: 'loading'|'loaded'|'error', sessions: [], openCount, closedCount, limit, hasMore, openCapped, closedCapped, closedNotLoaded, error, seq }
    };

    function saveSectionFolds() {
      try { win.localStorage?.setItem(SECTION_FOLDS_KEY, JSON.stringify(state.sectionOpen)); } catch (_) {}
    }

    const mkOpId = () => (globalThis.crypto?.randomUUID?.() || (`v2op-${Date.now()}-${Math.random().toString(36).slice(2)}`));

    function describeDoorError(label, err) {
      if (err && (err.status === 403 || err.data?.error === 'dan_door_required')) {
        if (err.data?.error === 'dan_door_required' || /dan_door_required/.test(err.message || '')) {
          return `${label} requires a Dan door (pair this device or use Cloudflare Access).`;
        }
      }
      return `${label} failed: ${err?.message || String(err)}`;
    }

    async function toggleMarkWithFeedback(payload, label) {
      try {
        await marksClient.postMark(payload);
      } catch (err) {
        setStatus(describeDoorError(label, err));
      }
    }

    async function runProgramSealAction(handle, action, label) {
      try {
        await marksClient.fetchJson('/api/program-seal', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ program: handle, action, operationId: mkOpId() }),
        });
        setStatus(`${label} sent for ${handle}.`);
        void readPrograms(true);
      } catch (err) {
        setStatus(describeDoorError(label, err));
      }
    }

    async function runSessionCloseAction(sid) {
      try {
        const res = await marksClient.fetchJson('/api/session/close', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ targetRef: sid }),
        });
        setStatus(res && res.status === 'already_stopped' ? `Session already stopped: ${sid}.` : `Stopped session ${sid}.`);
        void readPrograms(true);
        if (state.activeProgramHandle) {
          void readProgramDetail(state.activeProgramHandle, {
            includeClosed: Boolean(state.detailLoad && state.detailLoad.handle === state.activeProgramHandle && state.detailLoad.mode === 'all'),
            silent: true,
          });
        }
      } catch (err) {
        setStatus(describeDoorError('Session close', err));
      }
    }

    const root = doc.createElement('div');
    root.className = `v2-mount v2-programs-mount v2-programs-mode-${mode}`;
    root.dataset.mode = mode;

    // Optional paste-ID bar (standalone / explicit)
    let pasteIn = null;
    if (showPasteForm) {
      const pasteBar = doc.createElement('div');
      pasteBar.className = 'v2-paste-bar';
      pasteIn = doc.createElement('input');
      pasteIn.type = 'text';
      pasteIn.spellcheck = false;
      pasteIn.autocomplete = 'off';
      pasteIn.placeholder = 'Paste ID (cc-…, ses_…, agy-…, UUID)';
      pasteIn.setAttribute('aria-label', 'Paste session ID');
      const pasteGo = doc.createElement('button');
      pasteGo.type = 'button';
      pasteGo.className = 'v2-mini';
      pasteGo.textContent = 'Go';
      const doPaste = () => {
        const id = M.extractId(pasteIn.value);
        if (id) {
          selectSession(id);
          pasteIn.value = '';
        } else {
          setStatus('Could not find a session ID (cc-…, ses_…, agy-…, or UUID).');
        }
      };
      pasteGo.onclick = doPaste;
      pasteIn.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); doPaste(); }
      });
      pasteBar.append(pasteIn, pasteGo);
      root.append(pasteBar);
    }

    // ---- List view ----
    const listView = doc.createElement('div');
    listView.className = 'v2-programs-view v2-programs-list-view';

    const sideMeta = doc.createElement('div');
    sideMeta.className = 'v2-side-meta';
    const statusEl = doc.createElement('span');
    statusEl.className = 'v2-programs-status';
    statusEl.setAttribute('role', 'status');
    statusEl.textContent = 'Loading…';

    const metaActions = doc.createElement('span');
    metaActions.className = 'v2-side-meta-actions';
    if (showNewButtons && typeof callbacks.onNewSession === 'function') {
      const newMgrBtn = doc.createElement('button');
      newMgrBtn.type = 'button';
      newMgrBtn.className = 'v2-mini';
      newMgrBtn.textContent = '＋ New';
      newMgrBtn.title = 'Start a new Manager session';
      newMgrBtn.onclick = () => callbacks.onNewSession('manager');

      const newSubBtn = doc.createElement('button');
      newSubBtn.type = 'button';
      newSubBtn.className = 'v2-mini';
      newSubBtn.textContent = '↳ Sub';
      newSubBtn.title = 'Start a new sub-session';
      newSubBtn.onclick = () => callbacks.onNewSession('sub');
      metaActions.append(newMgrBtn, newSubBtn);
    }
    const refreshBtn = doc.createElement('button');
    refreshBtn.type = 'button';
    refreshBtn.className = 'v2-mini';
    refreshBtn.textContent = '⟳';
    refreshBtn.title = 'Refresh programs';
    refreshBtn.setAttribute('aria-label', 'Refresh programs');
    refreshBtn.onclick = () => void readPrograms(true);
    metaActions.append(refreshBtn);
    sideMeta.append(statusEl, metaActions);

    const filterBar = doc.createElement('div');
    filterBar.className = 'v2-prog-filters';
    filterBar.setAttribute('role', 'group');
    filterBar.setAttribute('aria-label', 'Filter programs by activity window or mark');
    const filterButtons = new Map();
    for (const [key, label, title] of [
      ['1h', '1 h', 'Active in the last hour, plus running programs'],
      ['6h', '6 h', 'Active in the last six hours, plus running programs'],
      ['24h', '24 h', 'Active in the last 24 hours, plus running programs (default)'],
      ['7d', '1 week', 'Active in the last week, plus running programs'],
      ['starred', '★', 'Starred programs'],
      ['pinned', '📌', 'Pinned programs'],
      ['bookmarked', '🔖', 'Bookmarked programs'],
    ]) {
      const b = doc.createElement('button');
      b.type = 'button';
      b.className = 'v2-filter-btn' + (key === state.programFilter ? ' active' : '');
      b.dataset.filter = key;
      b.textContent = label;
      b.title = title;
      b.onclick = () => {
        state.programFilter = key;
        updateFilterButtons();
        return readPrograms(true);
      };
      filterButtons.set(key, b);
      filterBar.append(b);
    }

    const legend = doc.createElement('div');
    legend.className = 'v2-prog-legend';
    legend.title = 'A yellow border means Room reports an active turn (turn_live) on this program right now.';
    const swatch = doc.createElement('span');
    swatch.className = 'v2-legend-swatch';
    swatch.setAttribute('aria-hidden', 'true');
    const legendTxt = doc.createElement('span');
    legendTxt.textContent = 'Yellow border = active turn right now';
    legend.append(swatch, legendTxt);

    const capNoticeEl = doc.createElement('div');
    capNoticeEl.className = 'v2-prog-cap-notice';
    capNoticeEl.setAttribute('role', 'status');
    capNoticeEl.hidden = true;

    const listScroll = doc.createElement('div');
    listScroll.className = 'v2-programs-scroll';

    function makeSection(key, title, bodyClass) {
      const sec = doc.createElement('section');
      sec.className = 'v2-prog-section';
      sec.dataset.section = key;
      sec.dataset.empty = 'true';

      const toggle = doc.createElement('button');
      toggle.type = 'button';
      toggle.className = 'v2-section-head v2-section-toggle';

      const caret = doc.createElement('span');
      caret.className = 'v2-section-caret';
      caret.setAttribute('aria-hidden', 'true');

      const titleEl = doc.createElement('span');
      titleEl.className = 'v2-section-title';
      titleEl.textContent = title;

      const countEl = doc.createElement('span');
      countEl.className = 'v2-section-count';
      countEl.textContent = '(none)';

      toggle.append(caret, titleEl, countEl);

      const body = doc.createElement('div');
      body.className = `v2-section-body ${bodyClass}`;

      const applyOpen = open => {
        state.sectionOpen[key] = !!open;
        toggle.setAttribute('aria-expanded', String(!!open));
        caret.textContent = open ? '▾' : '▸';
        body.hidden = !open;
      };
      applyOpen(state.sectionOpen[key] !== false);

      toggle.onclick = () => {
        applyOpen(!state.sectionOpen[key]);
        saveSectionFolds();
      };

      sec.append(toggle, body);
      return {
        sec,
        toggle,
        body,
        setOpen: open => { applyOpen(open); saveSectionFolds(); },
        setCount: (n, { capped = false } = {}) => {
          const empty = !n;
          sec.dataset.empty = String(empty);
          sec.dataset.capped = String(Boolean(capped));
          countEl.textContent = empty ? '(none)' : (capped ? `(${n} · capped)` : `(${n})`);
        },
      };
    }

    const runningProgsSec = makeSection('running_programs', 'Running Programs', 'v2-programs-list');
    const runningSeatsSec = makeSection('running_seats', 'Running Seats', 'v2-recent-list');
    const recentProgsSec = makeSection('recent_programs', 'Recent Programs', 'v2-recent-programs-list');
    const recentSeatsSec = makeSection('recent_seats', 'Recent Seats', 'v2-recent-seats-list');
    listScroll.append(runningProgsSec.sec, runningSeatsSec.sec, recentProgsSec.sec, recentSeatsSec.sec);

    listView.append(sideMeta, filterBar, legend, capNoticeEl, listScroll);

    // ---- Program detail view ----
    const detailView = doc.createElement('div');
    detailView.className = 'v2-programs-view v2-program-detail-view';
    detailView.hidden = true;

    const detailNav = doc.createElement('div');
    detailNav.className = 'v2-detail-nav';
    const backBtn = doc.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'v2-btn v2-back-btn';
    backBtn.textContent = '← Programs';
    backBtn.title = 'Back to Programs (Esc)';
    backBtn.onclick = () => closeProgramDetail();

    const detailHandleChip = doc.createElement('button');
    detailHandleChip.type = 'button';
    detailHandleChip.className = 'v2-meta-chip v2-detail-handle-btn';
    detailHandleChip.title = 'Open program in View';
    detailHandleChip.onclick = () => {
      if (!state.activeProgramHandle) return;
      if (typeof callbacks.onOpenProgram === 'function') callbacks.onOpenProgram(state.activeProgramHandle);
      else if (typeof callbacks.onOpenView === 'function') callbacks.onOpenView(state.activeProgramHandle, { from: 'programs' });
    };

    const detailSpacer = doc.createElement('span');
    detailSpacer.className = 'v2-spacer';

    const detailReportsBtn = doc.createElement('button');
    detailReportsBtn.type = 'button';
    detailReportsBtn.className = 'v2-mini v2-prog-reports-btn';
    detailReportsBtn.textContent = '📑';
    detailReportsBtn.title = 'HTML reports (Room.reports)';
    detailReportsBtn.setAttribute('aria-label', 'HTML reports');
    detailReportsBtn.onclick = e => {
      e.stopPropagation();
      if (state.activeProgramHandle) void openReportsPopover(state.activeProgramHandle, detailReportsBtn);
    };

    const detailRefreshBtn = doc.createElement('button');
    detailRefreshBtn.type = 'button';
    detailRefreshBtn.className = 'v2-mini';
    detailRefreshBtn.textContent = '⟳';
    detailRefreshBtn.title = 'Refresh program sessions';
    detailRefreshBtn.setAttribute('aria-label', 'Refresh program detail');
    detailRefreshBtn.onclick = () => {
      if (!state.activeProgramHandle) return;
      const includeClosed = Boolean(
        state.detailLoad && state.detailLoad.handle === state.activeProgramHandle && state.detailLoad.mode === 'all',
      );
      void readProgramDetail(state.activeProgramHandle, { includeClosed });
    };

    detailNav.append(backBtn, detailHandleChip, detailSpacer, detailReportsBtn, detailRefreshBtn);

    const detailHeader = doc.createElement('div');
    detailHeader.className = 'v2-detail-header';

    const detailScroll = doc.createElement('div');
    detailScroll.className = 'v2-programs-scroll';
    const detailSessHead = doc.createElement('div');
    detailSessHead.className = 'v2-section-head';
    detailSessHead.textContent = 'Open sessions';
    const detailCapNoticeEl = doc.createElement('div');
    detailCapNoticeEl.className = 'v2-detail-cap-notice';
    detailCapNoticeEl.setAttribute('role', 'status');
    detailCapNoticeEl.hidden = true;
    const detailSessList = doc.createElement('div');
    detailSessList.className = 'v2-program-sessions-list';
    const detailClosedSection = doc.createElement('div');
    detailClosedSection.className = 'v2-closed-section';
    detailScroll.append(detailSessHead, detailCapNoticeEl, detailSessList, detailClosedSection);

    detailView.append(detailNav, detailHeader, detailScroll);

    root.append(listView, detailView);
    hostEl.replaceChildren(root);

    function setStatus(msg) {
      if (statusEl && msg) statusEl.textContent = msg;
    }

    function capabilities() {
      const caps = state.programsData && state.programsData.capabilities;
      return (caps && typeof caps === 'object') ? caps : {
        card: false,
        program_cards: false,
        reports: false,
        owed: false,
        card_summary: false,
      };
    }

    function currentTagsForSubject(subject) {
      if (!subject || !state.programsData) return [];
      if (subject.startsWith('program:')) {
        const handle = subject.slice('program:'.length);
        const prog = (state.programsData.programs || []).find(p => p.handle === handle);
        return (prog && prog.marks && prog.marks.tags) || [];
      }
      if (subject.startsWith('session:')) {
        const sid = subject.slice('session:'.length);
        const detailHit = ((state.detailLoad && state.detailLoad.sessions) || []).find(s => s.id === sid);
        if (detailHit && detailHit.marks) return detailHit.marks.tags || [];
        for (const p of (state.programsData.programs || [])) {
          const hit = (p.sessions || []).find(s => s.id === sid);
          if (hit && hit.marks) return hit.marks.tags || [];
        }
        const rec = (state.programsData.recent || []).find(s => s.id === sid);
        if (rec && rec.marks) return rec.marks.tags || [];
        const recClosed = (state.programsData.recent_seats || []).find(s => s.id === sid);
        if (recClosed && recClosed.marks) return recClosed.marks.tags || [];
      }
      return [];
    }

    function highlightSelected() {
      for (const el of root.querySelectorAll('.v2-sess-row, .v2-seat-line')) {
        el.classList.toggle('selected', !!state.activeSessionId && el.dataset.sid === state.activeSessionId);
      }
    }

    function selectSession(rawId) {
      const sid = M.extractId(rawId) || (typeof rawId === 'string' && rawId.trim() ? rawId.trim() : null);
      if (!sid) return;
      closeHoverCard();
      closeReportsPopover();
      state.activeSessionId = sid;
      highlightSelected();
      if (typeof callbacks.onSelectSession === 'function') callbacks.onSelectSession(sid);
    }

    // ---- Hover / Touch Program Card (Room.card fail-closed) ----
    function clearHoverTimers() {
      if (state.hoverTimer) { clearTimeout(state.hoverTimer); state.hoverTimer = null; }
      if (state.hoverCloseTimer) { clearTimeout(state.hoverCloseTimer); state.hoverCloseTimer = null; }
    }

    function closeHoverCard() {
      clearHoverTimers();
      if (state.hoverEl) {
        state.hoverEl.remove();
        state.hoverEl = null;
      }
      state.hoverHandle = null;
    }

    function scheduleCloseHoverCard() {
      if (state.mode === 'phone') return;
      if (state.hoverCloseTimer) clearTimeout(state.hoverCloseTimer);
      state.hoverCloseTimer = setTimeout(() => closeHoverCard(), 160);
    }

    async function openHoverCard(prog, anchorEl, { pinned = false } = {}) {
      if (state.destroyed || !prog) return;
      clearHoverTimers();
      closeHoverCard();
      state.hoverHandle = prog.handle;

      const cardEl = doc.createElement('section');
      cardEl.className = 'v2-mount v2-prog-hover-card';
      cardEl.setAttribute('role', pinned || mode === 'phone' ? 'dialog' : 'tooltip');
      cardEl.setAttribute('aria-label', `Program card: ${prog.name || prog.handle}`);
      cardEl.dataset.handle = prog.handle;

      if (mode !== 'phone' && !pinned) {
        cardEl.addEventListener('pointerenter', () => {
          if (state.hoverCloseTimer) { clearTimeout(state.hoverCloseTimer); state.hoverCloseTimer = null; }
        });
        cardEl.addEventListener('pointerleave', () => scheduleCloseHoverCard());
      }

      const head = doc.createElement('div');
      head.className = 'v2-float-head';
      const titleWrap = doc.createElement('div');
      titleWrap.className = 'v2-float-title-wrap';
      const titleEl = doc.createElement('strong');
      titleEl.className = 'v2-float-title';
      titleEl.textContent = prog.name || prog.handle;
      const chip = doc.createElement('span');
      chip.className = 'v2-meta-chip';
      chip.textContent = prog.handle;
      const stChip = doc.createElement('span');
      const progStatus = String(prog.status || 'UNKNOWN');
      stChip.className = 'v2-prog-status v2-prog-status-' + progStatus.toLowerCase();
      stChip.textContent = progStatus;
      titleWrap.append(titleEl, chip, stChip);

      const closeBtn = doc.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'v2-mini v2-float-close';
      closeBtn.textContent = '✕';
      closeBtn.setAttribute('aria-label', 'Close program card');
      closeBtn.onclick = e => { e.stopPropagation(); closeHoverCard(); };
      head.append(titleWrap, closeBtn);

      const body = doc.createElement('div');
      body.className = 'v2-float-body';

      // Always show live card_summary from Room.programs() when present.
      if (prog.card_summary && typeof prog.card_summary.text === 'string' && prog.card_summary.text.trim()) {
        const sumBox = doc.createElement('div');
        sumBox.className = 'v2-card-section';
        const lbl = doc.createElement('div');
        lbl.className = 'v2-card-label';
        lbl.textContent = prog.card_summary.source ? `Summary (${prog.card_summary.source})` : 'Summary';
        const txt = doc.createElement('div');
        txt.className = 'v2-card-text';
        txt.textContent = prog.card_summary.text;
        sumBox.append(lbl, txt);
        body.append(sumBox);
      }

      // Dynamic Room.card detail section (auto-lights when capabilities.card === true, fail-closed otherwise).
      const detailSlot = doc.createElement('div');
      detailSlot.className = 'v2-card-detail-slot';
      const caps = capabilities();
      if (caps.card) {
        const loading = doc.createElement('div');
        loading.className = 'v2-dim';
        loading.textContent = 'Reading program card from Room…';
        detailSlot.append(loading);
      } else {
        const unavail = doc.createElement('div');
        unavail.className = 'v2-dim v2-card-unavail';
        unavail.textContent = 'Full card detail unavailable (Room.card not on the running engine).';
        detailSlot.append(unavail);
      }
      body.append(detailSlot);

      // Show RAM seat lines cleanly.
      const seats = Array.isArray(prog.seat_cards) ? prog.seat_cards : [];
      if (seats.length) {
        const seatsBox = doc.createElement('div');
        seatsBox.className = 'v2-card-section';
        const lbl = doc.createElement('div');
        lbl.className = 'v2-card-label';
        lbl.textContent = `Seats (${Number(prog.seat_count || seats.length)})`;
        seatsBox.append(lbl);
        for (const seat of seats) {
          const sline = doc.createElement('div');
          sline.className = 'v2-card-seat-item';
          sline.append(M.runtimeBadge(doc, seat.runtime));
          const sname = doc.createElement('span');
          sname.className = 'v2-card-seat-name';
          sname.textContent = seat.display_name || seat.name || seat.id;
          const smeta = doc.createElement('span');
          smeta.className = 'v2-dim';
          const modelInfo = formatModelEffort(seat);
          const timeInfo = formatSessionTimes(seat, M.fmtRelTime);
          smeta.textContent = [seat.role, seat.row, seat.state, modelInfo.text, shownLiveIdle(seat), timeInfo.compact].filter(Boolean).join(' · ');
          const tip = [modelInfo.title, timeInfo.title].filter(Boolean).join(' · ');
          if (tip) smeta.title = tip;
          sline.append(sname, smeta);
          seatsBox.append(sline);
        }
        body.append(seatsBox);
      }

      const foot = doc.createElement('div');
      foot.className = 'v2-float-foot';
      const openSessBtn = doc.createElement('button');
      openSessBtn.type = 'button';
      openSessBtn.className = 'v2-mini';
      openSessBtn.textContent = 'Sessions ›';
      openSessBtn.onclick = e => {
        e.stopPropagation();
        closeHoverCard();
        openProgramDetail(prog.handle);
      };
      const repBtn = doc.createElement('button');
      repBtn.type = 'button';
      repBtn.className = 'v2-mini';
      repBtn.textContent = '📑 Reports';
      repBtn.onclick = e => {
        e.stopPropagation();
        closeHoverCard();
        void openReportsPopover(prog.handle, anchorEl);
      };
      foot.append(openSessBtn, repBtn);
      if (typeof callbacks.onOpenProgram === 'function' || typeof callbacks.onOpenView === 'function') {
        const viewBtn = doc.createElement('button');
        viewBtn.type = 'button';
        viewBtn.className = 'v2-mini';
        viewBtn.textContent = 'View ↗';
        viewBtn.onclick = e => {
          e.stopPropagation();
          closeHoverCard();
          if (typeof callbacks.onOpenProgram === 'function') callbacks.onOpenProgram(prog.handle);
          else callbacks.onOpenView(prog.handle, { from: 'programs' });
        };
        foot.append(viewBtn);
      }

      cardEl.append(head, body, foot);
      doc.body.append(cardEl);
      state.hoverEl = cardEl;
      positionFloating(doc, cardEl, anchorEl, mode);

      if (!caps.card) return;
      let res;
      try {
        res = await marksClient.fetchJson(`/api/v2/programs/${encodeURIComponent(prog.handle)}/card`);
      } catch (err) {
        res = { ok: false, available: false, reason: err.message || 'Card read failed', card: null, owed: [], reports: [] };
      }
      if (state.destroyed || state.hoverEl !== cardEl || state.hoverHandle !== prog.handle) return;
      detailSlot.replaceChildren();
      if (!res || !res.available) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim v2-card-unavail';
        msg.textContent = (res && res.reason) || 'Program card unavailable.';
        detailSlot.append(msg);
      } else if (!res.card) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim';
        msg.textContent = 'No typed program card recorded yet.';
        detailSlot.append(msg);
      } else {
        const c = res.card;
        const cardUpdated = formatCardTimestamp(c.updated_at, M.fmtRelTime);
        if (cardUpdated) {
          const meta = doc.createElement('div');
          meta.className = 'v2-dim v2-card-updated';
          meta.textContent = `Card updated ${cardUpdated.text}`;
          meta.title = `Card updated (Room updated_at): ${cardUpdated.title}`;
          detailSlot.append(meta);
        }
        for (const [label, val, at] of [
          ['Purpose', c.purpose_text, c.purpose_at],
          ['Progress', c.progress_text, c.progress_at],
          ['Result', c.result_text || c.result_state, c.result_at],
        ]) {
          if (!val) continue;
          const sec = doc.createElement('div');
          sec.className = 'v2-card-section';
          const lRow = doc.createElement('div');
          lRow.className = 'v2-card-label-row';
          const l = doc.createElement('div');
          l.className = 'v2-card-label';
          l.textContent = label;
          lRow.append(l);
          const secTs = formatCardTimestamp(at, M.fmtRelTime);
          if (secTs) {
            const tsEl = doc.createElement('span');
            tsEl.className = 'v2-dim v2-card-ts';
            tsEl.textContent = secTs.text;
            tsEl.title = `${label} recorded (Room): ${secTs.title}`;
            lRow.append(tsEl);
          }
          const t = doc.createElement('div');
          t.className = 'v2-card-text';
          t.textContent = String(val);
          sec.append(lRow, t);
          detailSlot.append(sec);
        }
        const openOwed = (Array.isArray(res.owed) ? res.owed : [])
          .filter(item => item && typeof item === 'object' && item.state === 'open');
        if (openOwed.length) {
          const sec = doc.createElement('div');
          sec.className = 'v2-card-section';
          const l = doc.createElement('div');
          l.className = 'v2-card-label';
          l.textContent = `Owed (${openOwed.length})`;
          sec.append(l);
          for (const item of openOwed.slice(0, 5)) {
            const line = formatCardOwedRow(item);
            if (!line) continue;
            const row = doc.createElement('div');
            row.className = 'v2-card-owed-row';
            row.textContent = line;
            row.title = line;
            sec.append(row);
          }
          if (openOwed.length > 5) {
            const more = doc.createElement('div');
            more.className = 'v2-dim v2-card-owed-more';
            more.textContent = `+${openOwed.length - 5} more open`;
            sec.append(more);
          }
          detailSlot.append(sec);
        }
        const reports = Array.isArray(res.reports)
          ? res.reports.filter(r => r && typeof r === 'object')
          : [];
        if (reports.length) {
          const sec = doc.createElement('div');
          sec.className = 'v2-card-section';
          const l = doc.createElement('div');
          l.className = 'v2-card-label';
          l.textContent = `Reports (${reports.length})`;
          sec.append(l);
          for (const r of reports) {
            const row = doc.createElement('div');
            row.className = 'v2-card-report-row';
            const titleText = r.title || r.report_ap || 'Untitled report';
            const href = r.state === 'landed' ? safeReportHref(r.address) : null;
            if (href) {
              const link = doc.createElement('a');
              link.className = 'v2-card-report-link';
              link.href = href;
              link.target = '_blank';
              link.rel = 'noopener';
              link.textContent = titleText;
              link.onclick = e => e.stopPropagation();
              row.append(link);
            } else {
              const span = doc.createElement('span');
              span.className = 'v2-card-report-title';
              span.textContent = titleText;
              row.append(span);
              const stateEl = doc.createElement('span');
              stateEl.className = 'v2-dim';
              stateEl.textContent = r.state === 'archived' ? '(archived)' : '(being written)';
              row.append(stateEl);
            }
            if (r.home_program && r.home_program !== prog.handle) {
              const alsoEl = doc.createElement('span');
              alsoEl.className = 'v2-meta-chip';
              alsoEl.textContent = 'also';
              row.append(alsoEl);
            }
            sec.append(row);
          }
          detailSlot.append(sec);
        }
      }
      positionFloating(doc, cardEl, anchorEl, mode);
    }

    // ---- ONE Universal HTML-Reports Popover (strictly GET /api/v2/reports) ----
    function closeReportsPopover() {
      if (state.reportsEl) {
        state.reportsEl.remove();
        state.reportsEl = null;
      }
      if (state.reportsAnchor) {
        state.reportsAnchor.setAttribute('aria-expanded', 'false');
        state.reportsAnchor = null;
      }
    }

    async function openReportsPopover(handle, anchorEl) {
      if (state.destroyed || !handle) return;
      const same = state.reportsEl && state.reportsAnchor === anchorEl;
      closeReportsPopover();
      closeHoverCard();
      if (same) return;

      const pop = doc.createElement('section');
      pop.className = 'v2-mount v2-reports-popover';
      pop.setAttribute('role', 'dialog');
      pop.setAttribute('aria-label', `HTML reports for ${handle}`);
      pop.dataset.handle = handle;

      const head = doc.createElement('div');
      head.className = 'v2-float-head';
      const title = doc.createElement('strong');
      title.className = 'v2-float-title';
      title.textContent = `📑 HTML Reports · ${handle}`;
      const closeBtn = doc.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'v2-mini v2-float-close';
      closeBtn.textContent = '✕';
      closeBtn.setAttribute('aria-label', 'Close HTML reports');
      closeBtn.onclick = e => { e.stopPropagation(); closeReportsPopover(); };
      head.append(title, closeBtn);

      const body = doc.createElement('div');
      body.className = 'v2-float-body v2-reports-body';
      const caps = capabilities();
      if (!caps.reports) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim v2-reports-unavail';
        msg.textContent = 'HTML reports unavailable — Room.reports not on the running engine (D-63 fail-closed).';
        body.append(msg);
      } else {
        const loading = doc.createElement('div');
        loading.className = 'v2-dim';
        loading.textContent = 'Loading HTML reports from Room.reports…';
        body.append(loading);
      }

      pop.append(head, body);
      doc.body.append(pop);
      state.reportsEl = pop;
      state.reportsAnchor = anchorEl || null;
      if (anchorEl) anchorEl.setAttribute('aria-expanded', 'true');
      positionFloating(doc, pop, anchorEl, mode);

      if (!caps.reports) return;
      let res;
      try {
        res = await marksClient.fetchJson(`/api/v2/reports?program=${encodeURIComponent(handle)}&include_also=1`);
      } catch (err) {
        res = { ok: false, available: false, reason: err.message || 'Reports read failed', items: [] };
      }
      if (state.destroyed || state.reportsEl !== pop) return;
      body.replaceChildren();
      if (!res || !res.available) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim v2-reports-unavail';
        msg.textContent = (res && res.reason) || 'HTML reports unavailable.';
        body.append(msg);
      } else if (!Array.isArray(res.items) || !res.items.length) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim';
        msg.textContent = `No HTML reports recorded for ${handle}.`;
        body.append(msg);
      } else {
        const list = doc.createElement('ul');
        list.className = 'v2-reports-list';
        for (const item of res.items) {
          const li = doc.createElement('li');
          li.className = 'v2-report-row';
          const rowTop = doc.createElement('div');
          rowTop.className = 'v2-report-top';

          const href = safeReportHref(item.address);
          const nameEl = doc.createElement(href ? 'a' : 'span');
          nameEl.className = 'v2-report-title';
          nameEl.textContent = item.title || item.report_ap || 'Untitled report';
          if (href) {
            nameEl.href = href;
            nameEl.target = '_blank';
            nameEl.rel = 'noopener';
            nameEl.onclick = e => e.stopPropagation();
          }
          rowTop.append(nameEl);
          if (item.home_program && item.home_program !== handle) {
            const alsoEl = doc.createElement('span');
            alsoEl.className = 'v2-meta-chip';
            alsoEl.textContent = 'also';
            rowTop.append(alsoEl);
          }
          const stEl = doc.createElement('span');
          stEl.className = 'v2-meta-chip';
          stEl.textContent = item.state || 'open';
          rowTop.append(stEl);

          const metaRow = doc.createElement('div');
          metaRow.className = 'v2-report-meta';
          const parts = [
            item.report_ap,
            fmtTimestamp(item.updated_at || item.landed_at || item.created_at),
            item.trigger_kind,
          ].filter(Boolean);
          const metaTxt = doc.createElement('span');
          metaTxt.className = 'v2-dim';
          metaTxt.textContent = parts.join(' · ');
          metaRow.append(metaTxt);

          const actions = doc.createElement('div');
          actions.className = 'v2-report-actions';
          if (href) {
            const htmlLink = doc.createElement('a');
            htmlLink.className = 'v2-mini';
            htmlLink.href = href;
            htmlLink.target = '_blank';
            htmlLink.rel = 'noopener';
            htmlLink.textContent = 'HTML ↗';
            htmlLink.onclick = e => e.stopPropagation();
            actions.append(htmlLink);
          }
          const openBtn = doc.createElement('button');
          openBtn.type = 'button';
          openBtn.className = 'v2-mini';
          openBtn.textContent = 'Page ↗';
          openBtn.onclick = e => {
            e.stopPropagation();
            closeReportsPopover();
            if (typeof callbacks.onOpenReport === 'function') callbacks.onOpenReport(item, item.links || []);
            else if (typeof callbacks.onOpenView === 'function' && item.report_ap) callbacks.onOpenView(item.report_ap, { from: 'programs' });
          };
          actions.append(openBtn);
          metaRow.append(actions);
          li.append(rowTop, metaRow);

          if (typeof item.artifact_path === 'string' && item.artifact_path.trim()) {
            const pathEl = doc.createElement('div');
            pathEl.className = 'v2-dim v2-report-path';
            pathEl.textContent = item.artifact_path.trim();
            pathEl.title = item.artifact_path.trim();
            li.append(pathEl);
          }

          if (Array.isArray(item.links) && item.links.length) {
            const linksRow = doc.createElement('div');
            linksRow.className = 'v2-report-links';
            for (const lk of item.links) {
              if (!lk || !lk.target_ap) continue;
              const lkBtn = doc.createElement('button');
              lkBtn.type = 'button';
              lkBtn.className = 'v2-mini v2-report-link-chip';
              lkBtn.textContent = (lk.link_kind ? `${lk.link_kind}: ` : '') + lk.target_ap;
              lkBtn.onclick = e => {
                e.stopPropagation();
                closeReportsPopover();
                if (typeof callbacks.onOpenView === 'function') callbacks.onOpenView(lk.target_ap, { from: 'programs' });
                else if (typeof callbacks.onOpenReport === 'function') callbacks.onOpenReport(item, item.links);
              };
              linksRow.append(lkBtn);
            }
            if (linksRow.childNodes.length) li.append(linksRow);
          }
          list.append(li);
        }
        body.append(list);
      }
      positionFloating(doc, pop, anchorEl, mode);
    }

    // ---- Session row builder ----
    // @beacon[
    //   id=opc-v2@buildSessionRow,
    //   slice_labels=opc-v2,opc-v2-programs,
    //   kind=ast,
    //   comment=Render one program (open or bounded closed in the unified forest) or recent session row in the V2 Programs pane: displays displayName (name or label or id), .v2-sess-closed styling on closed rows, rename/star/pin/tag/close actions (omitting close on closed/purged rows), a subline showing role, verbatim sessions.row when non-null, state, confirmed vs requested (req) model, effort, Room's shows word when it is exactly running / idle / prompt open / no prompt open (otherwise no turn word), truthful session age / last_recorded basis (never labeling stopped_at as stopped), and an optional plain-fact recorded parent id when a forest root's parent lies outside the returned set.,
    // ]
    function buildSessionRow(sess, opts = {}) {
      const row = doc.createElement('div');
      row.className = 'v2-sess-row'
        + (isClosedSession(sess) ? ' v2-sess-closed' : '')
        + (sess.id === state.activeSessionId ? ' selected' : '');
      row.dataset.sid = sess.id;
      row.tabIndex = 0;
      row.setAttribute('role', 'button');
      const sm = sess.marks || {};
      const displayName = sess.display_name || sm.name || sess.title || sess.id;
      row.title = `${displayName}${sess.title && sess.title !== displayName ? '\nRaw: ' + sess.title : ''}\n${sess.id}`;

      const top = doc.createElement('div');
      top.className = 'v2-sess-top';
      if (sess.state === 'open' || sess.turn_live) {
        const dot = doc.createElement('span');
        dot.className = 'v2-dot-open';
        dot.title = sess.turn_live ? 'Active turn right now' : 'Open session';
        top.append(dot);
      }
      top.append(M.runtimeBadge(doc, sess.runtime));
      const title = doc.createElement('span');
      title.className = 'v2-sess-title';
      title.textContent = displayName;
      top.append(title);

      const actions = doc.createElement('span');
      actions.className = 'v2-sess-actions';

      const renameBtn = doc.createElement('button');
      renameBtn.type = 'button';
      renameBtn.className = 'v2-mark-btn' + (sm.name ? ' active' : '');
      renameBtn.textContent = '✎';
      renameBtn.title = sm.name ? `Rename session (currently "${sm.name}")` : 'Set session display name';
      renameBtn.onclick = e => {
        e.stopPropagation();
        const existing = row.querySelector('.v2-row-rename');
        if (existing) { existing.remove(); return; }
        const form = doc.createElement('form');
        form.className = 'v2-rename-form v2-row-rename';
        const inp = doc.createElement('input');
        inp.type = 'text';
        inp.maxLength = 80;
        inp.value = sm.name || '';
        inp.placeholder = 'Session display name (empty clears)';
        const saveBtn = doc.createElement('button');
        saveBtn.type = 'submit';
        saveBtn.className = 'v2-mini';
        saveBtn.textContent = 'Save';
        const cancelBtn = doc.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'v2-mini';
        cancelBtn.textContent = '✕';
        cancelBtn.onclick = ev => { ev.stopPropagation(); form.remove(); };
        form.onclick = ev => ev.stopPropagation();
        form.onkeydown = ev => {
          ev.stopPropagation();
          if (ev.key === 'Escape') form.remove();
        };
        form.onsubmit = async ev => {
          ev.preventDefault();
          ev.stopPropagation();
          const next = inp.value.trim();
          try {
            await marksClient.postMark({
              subject: `session:${sess.id}`,
              kind: 'name',
              action: next ? 'set' : 'clear',
              value: next || null,
            });
            form.remove();
          } catch (err) {
            setStatus('Rename failed: ' + err.message);
          }
        };
        form.append(inp, saveBtn, cancelBtn);
        row.append(form);
        inp.focus();
        inp.select();
      };

      const starBtn = doc.createElement('button');
      starBtn.type = 'button';
      starBtn.className = 'v2-mark-btn' + (sm.starred ? ' active v2-star-on' : '');
      starBtn.textContent = sm.starred ? '★' : '☆';
      starBtn.title = sm.starred ? 'Unstar session' : 'Star session';
      starBtn.onclick = async e => {
        e.stopPropagation();
        await toggleMarkWithFeedback({ subject: `session:${sess.id}`, kind: 'star', action: 'toggle' }, 'Session star');
      };

      const pinBtn = doc.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'v2-mark-btn' + (sm.pinned ? ' active' : '');
      pinBtn.textContent = '📌';
      pinBtn.title = sm.pinned ? 'Unpin session' : 'Pin session';
      pinBtn.onclick = async e => {
        e.stopPropagation();
        await toggleMarkWithFeedback({ subject: `session:${sess.id}`, kind: 'showcase', action: 'toggle' }, 'Session pin');
      };

      const tagBtn = doc.createElement('button');
      tagBtn.type = 'button';
      tagBtn.className = 'v2-mark-btn' + ((sm.tags && sm.tags.length) ? ' active' : '');
      tagBtn.textContent = '🏷';
      tagBtn.title = 'Tag session';
      tagBtn.onclick = e => {
        e.stopPropagation();
        marksClient.openTagPopover(tagBtn, `session:${sess.id}`, 'Session tags', {
          getTags: () => currentTagsForSubject(`session:${sess.id}`),
          onError: err => setStatus(describeDoorError('Tag write', err)),
        });
      };

      actions.append(renameBtn, starBtn, pinBtn, tagBtn);
      if (!isClosedSession(sess) && sess.purge_state !== 'purged') {
        const closeBtn = doc.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'v2-mark-btn v2-session-close-btn';
        closeBtn.textContent = '⏹';
        closeBtn.title = 'Close session';
        closeBtn.setAttribute('aria-label', `Close session ${sess.id}`);
        closeBtn.onclick = async e => {
          e.stopPropagation();
          await runSessionCloseAction(sess.id);
        };
        actions.append(closeBtn);
      }
      top.append(actions);

      const sub = doc.createElement('div');
      sub.className = 'v2-sess-sub';
      const modelInfo = formatModelEffort(sess);
      const timeInfo = formatSessionTimes(sess, M.fmtRelTime);
      const parts = [sess.role, sess.row, sess.state, modelInfo.text, shownLiveIdle(sess), timeInfo.compact].filter(Boolean);
      const metaSpan = doc.createElement('span');
      metaSpan.textContent = parts.join(' · ');
      const subTip = [modelInfo.title, timeInfo.title].filter(Boolean).join(' · ');
      if (subTip) metaSpan.title = subTip;
      sub.append(metaSpan);
      if (opts && typeof opts.externalParent === 'string' && opts.externalParent) {
        const parentSpan = doc.createElement('span');
        parentSpan.className = 'v2-parent-fact';
        parentSpan.dataset.parentId = opts.externalParent;
        parentSpan.textContent = `· parent ${shortParentId(opts.externalParent)}`;
        parentSpan.title = `Recorded parent (outside view): ${opts.externalParent}`;
        sub.append(parentSpan);
      }
      if (sm.tags && sm.tags.length) {
        const pills = doc.createElement('span');
        pills.className = 'v2-tags-inline';
        M.renderTagPills(doc, pills, sm.tags, marksClient.getTagDefsMap());
        sub.append(pills);
      }

      row.append(top, sub);
      row.onclick = () => selectSession(sess.id);
      row.onkeydown = e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectSession(sess.id); }
      };
      return row;
    }

    function updateFilterButtons(programs) {
      const labels = {
        '1h': '1 h', '6h': '6 h', '24h': '24 h', '7d': '1 week',
        starred: '★', pinned: '📌', bookmarked: '🔖',
      };
      for (const [key, btn] of filterButtons.entries()) {
        btn.textContent = (labels[key] || key) + (programs && state.programFilter === key ? ` (${programs.length})` : '');
        btn.classList.toggle('active', state.programFilter === key);
        btn.setAttribute('aria-pressed', String(state.programFilter === key));
      }
    }

    function renderSessionForestNodes(nodes, depth = 0) {
      const frag = doc.createDocumentFragment();
      for (const node of nodes) {
        const wrap = doc.createElement('div');
        wrap.className = 'v2-tree-node';
        wrap.dataset.sid = node.sess.id;
        wrap.dataset.depth = String(depth);
        wrap.append(buildSessionRow(node.sess, { externalParent: node.externalParent }));
        if (node.children && node.children.length) {
          const kidsEl = doc.createElement('div');
          kidsEl.className = 'v2-tree-children' + (depth >= 5 ? ' v2-tree-children-capped' : '');
          kidsEl.dataset.depth = String(depth + 1);
          kidsEl.append(renderSessionForestNodes(node.children, depth + 1));
          wrap.append(kidsEl);
        }
        frag.append(wrap);
      }
      return frag;
    }

    function stopDetailRefresh() {
      if (state.detailRefreshTimer) {
        clearTimeout(state.detailRefreshTimer);
        state.detailRefreshTimer = null;
      }
    }

    function canRefreshDetail() {
      return Boolean(!state.destroyed && state.activeProgramHandle && state.visible && !doc.hidden && capabilities().program_sessions);
    }

    function scheduleDetailRefresh() {
      stopDetailRefresh();
      if (!canRefreshDetail()) return;
      const handle = state.activeProgramHandle;
      const includeClosed = Boolean(
        state.detailLoad && state.detailLoad.handle === handle && state.detailLoad.mode === 'all',
      );
      state.detailRefreshTimer = setTimeout(() => {
        state.detailRefreshTimer = null;
        if (!canRefreshDetail() || state.activeProgramHandle !== handle) return;
        void readProgramDetail(handle, { includeClosed, silent: true });
      }, DETAIL_REFRESH_MS);
    }

    function clearDetailLoad() {
      stopDetailRefresh();
      state.detailReadSeq += 1;
      state.detailLoad = null;
    }

    function applyMarksToDetailSession(sess, rawEntry) {
      const prevMarks = normalizeSessionMarks(sess.marks);
      const nextMarks = normalizeSessionMarks(rawEntry);
      const nextDisplayName = resolveSessionDisplayName(sess, nextMarks.name);
      const prevDisplayName = sess.display_name || prevMarks.name || sess.label || sess.title || sess.id;
      const prevMgr = (typeof sess.manager_session === 'string' && sess.manager_session.trim())
        ? sess.manager_session.trim()
        : null;
      if (sessionMarksEqual(prevMarks, nextMarks)
        && prevDisplayName === nextDisplayName
        && prevMgr === nextMarks.manager_session) {
        return { sess, changed: false };
      }
      return {
        sess: {
          ...sess,
          manager_session: nextMarks.manager_session,
          marks: nextMarks,
          display_name: nextDisplayName,
        },
        changed: true,
      };
    }

    function adoptDetailMarksFromGlobal(sessionsMap) {
      if (!sessionsMap || typeof sessionsMap !== 'object' || Array.isArray(sessionsMap)) return false;
      const dl = state.detailLoad;
      if (!dl || dl.status !== 'loaded' || !Array.isArray(dl.sessions) || !dl.sessions.length) return false;
      let changed = false;
      const nextSessions = dl.sessions.map(sess => {
        if (!sess || !sess.id) return sess;
        const raw = Object.prototype.hasOwnProperty.call(sessionsMap, sess.id) ? sessionsMap[sess.id] : null;
        const res = applyMarksToDetailSession(sess, raw);
        if (res.changed) changed = true;
        return res.sess;
      });
      if (!changed) return false;
      state.detailLoad = { ...dl, sessions: nextSessions };
      if (state.activeProgramHandle === dl.handle) {
        renderProgramDetail();
      }
      marksClient.refreshTagPopover();
      return true;
    }

    function adoptDetailMarksForSession(sid, rawEntry) {
      if (!sid || !rawEntry || typeof rawEntry !== 'object' || Array.isArray(rawEntry)) return false;
      const dl = state.detailLoad;
      if (!dl || dl.status !== 'loaded' || !Array.isArray(dl.sessions) || !dl.sessions.length) return false;
      let changed = false;
      const nextSessions = dl.sessions.map(sess => {
        if (!sess || sess.id !== sid) return sess;
        const res = applyMarksToDetailSession(sess, rawEntry);
        if (res.changed) changed = true;
        return res.sess;
      });
      if (!changed) return false;
      state.detailLoad = { ...dl, sessions: nextSessions };
      if (state.activeProgramHandle === dl.handle) {
        renderProgramDetail();
      }
      marksClient.refreshTagPopover();
      return true;
    }

    async function readProgramDetail(handle, { includeClosed = false, silent = false } = {}) {
      if (state.destroyed || !handle) return;
      stopDetailRefresh();
      const caps = capabilities();
      const seq = ++state.detailReadSeq;
      const modeWanted = includeClosed ? 'all' : 'open';
      if (!caps.program_sessions) {
        if (includeClosed) {
          state.detailLoad = {
            handle,
            mode: 'all',
            status: 'error',
            sessions: [],
            openCount: 0,
            closedCount: 0,
            limit: DETAIL_SESSIONS_LIMIT,
            hasMore: false,
            openCapped: false,
            closedCapped: false,
            closedNotLoaded: false,
            error: 'Closed session loading unavailable (running server does not advertise program_sessions).',
            seq,
          };
          if (state.activeProgramHandle === handle) renderProgramDetail();
        }
        return;
      }
      const prev = (state.detailLoad && state.detailLoad.handle === handle) ? state.detailLoad : null;
      if (!silent) {
        state.detailLoad = {
          handle,
          mode: modeWanted,
          status: 'loading',
          sessions: prev ? prev.sessions : [],
          openCount: prev ? prev.openCount : 0,
          closedCount: prev ? prev.closedCount : 0,
          limit: DETAIL_SESSIONS_LIMIT,
          hasMore: false,
          openCapped: false,
          closedCapped: false,
          closedNotLoaded: false,
          error: null,
          seq,
        };
        if (state.activeProgramHandle === handle) renderProgramDetail();
      }

      const url = includeClosed
        ? `/api/v2/programs/${encodeURIComponent(handle)}/sessions?scope=all&limit=${DETAIL_SESSIONS_LIMIT}`
        : `/api/v2/programs/${encodeURIComponent(handle)}/sessions?scope=open&limit=${DETAIL_SESSIONS_LIMIT}&newest_first=1`;
      try {
        const res = await marksClient.fetchJson(url);
        if (state.destroyed || seq !== state.detailReadSeq || state.activeProgramHandle !== handle) {
          return;
        }
        if (!res || res.ok !== true || !Array.isArray(res.sessions)) {
          throw new Error((res && res.error) || 'Invalid program sessions response');
        }
        const rows = res.sessions;
        const limit = Number.isInteger(res.limit) ? res.limit : DETAIL_SESSIONS_LIMIT;
        let openCount;
        let closedCount;
        let openCapped;
        let closedCapped;
        let closedNotLoaded;
        let hasMore;
        if (includeClosed) {
          openCount = Number.isInteger(res.open_count) ? res.open_count : rows.filter(s => !isClosedSession(s)).length;
          closedCount = Number.isInteger(res.closed_count) ? res.closed_count : rows.filter(s => isClosedSession(s)).length;
          openCapped = res.open_capped === true;
          closedCapped = res.closed_capped === true;
          closedNotLoaded = res.closed_not_loaded === true;
          hasMore = res.has_more === true || openCapped || closedCapped;
        } else {
          openCount = Number.isInteger(res.open_count) ? res.open_count : rows.length;
          closedCount = 0;
          openCapped = res.has_more === true || res.open_capped === true;
          closedCapped = false;
          closedNotLoaded = false;
          hasMore = openCapped;
        }
        state.detailLoad = {
          handle,
          mode: modeWanted,
          status: 'loaded',
          sessions: rows,
          openCount,
          closedCount,
          limit,
          hasMore,
          openCapped,
          closedCapped,
          closedNotLoaded,
          error: null,
          seq,
        };
        renderProgramDetail();
        scheduleDetailRefresh();
      } catch (err) {
        if (state.destroyed || seq !== state.detailReadSeq || state.activeProgramHandle !== handle) {
          return;
        }
        if (silent && prev && prev.status === 'loaded') {
          setStatus('Program detail refresh failed: ' + (err?.message || String(err)));
          scheduleDetailRefresh();
          return;
        }
        state.detailLoad = {
          handle,
          mode: modeWanted,
          status: 'error',
          sessions: prev ? prev.sessions : [],
          openCount: prev ? prev.openCount : 0,
          closedCount: prev ? prev.closedCount : 0,
          limit: DETAIL_SESSIONS_LIMIT,
          hasMore: false,
          openCapped: false,
          closedCapped: false,
          closedNotLoaded: false,
          error: err?.message || String(err),
          seq,
        };
        renderProgramDetail();
        scheduleDetailRefresh();
      }
    }

    function openProgramDetail(handle, { loadClosed = false } = {}) {
      if (!handle) return;
      closeHoverCard();
      closeReportsPopover();
      marksClient.closeTagPopover();
      if (state.activeProgramHandle !== handle) clearDetailLoad();
      state.activeProgramHandle = handle;
      listView.hidden = true;
      detailView.hidden = false;
      renderProgramDetail();
      void readProgramDetail(handle, { includeClosed: loadClosed });
    }

    function closeProgramDetail() {
      closeHoverCard();
      closeReportsPopover();
      marksClient.closeTagPopover();
      clearDetailLoad();
      state.activeProgramHandle = null;
      detailView.hidden = true;
      listView.hidden = false;
      if (state.programsData) renderPrograms(state.programsData);
    }

    function renderProgramDetail() {
      if (!state.activeProgramHandle || !state.programsData) return;
      const handle = state.activeProgramHandle;
      const prog = (state.programsData.programs || []).find(p => p.handle === handle);
      detailHandleChip.textContent = handle;
      if (!prog) {
        detailHeader.dataset.turnLive = 'false';
        detailHeader.replaceChildren();
        const gone = doc.createElement('div');
        gone.className = 'v2-dim';
        gone.textContent = `Program ${handle} is no longer in the active list (sealed or archived).`;
        detailHeader.append(gone);
        detailCapNoticeEl.textContent = '';
        detailCapNoticeEl.hidden = true;
        detailSessList.replaceChildren();
        detailClosedSection.replaceChildren();
        return;
      }

      const turnLive = prog.turn_live === true;
      const progStatus = String(prog.status || 'UNKNOWN');
      const pm = prog.marks || {};
      const dl = state.detailLoad && state.detailLoad.handle === handle ? state.detailLoad : null;
      const detailLoaded = Boolean(dl && dl.status === 'loaded');
      const combinedLoaded = Boolean(detailLoaded && dl.mode === 'all');
      const displaySessions = (dl && Array.isArray(dl.sessions) && (detailLoaded || (dl.sessions.length > 0 && dl.status === 'loading')))
        ? dl.sessions
        : (prog.sessions || []);
      const openCount = detailLoaded
        ? dl.openCount
        : (Number.isInteger(prog.open_count) ? prog.open_count : (prog.sessions || []).length);
      const closedSessionsInView = combinedLoaded ? displaySessions.filter(isClosedSession) : null;

      detailHeader.dataset.turnLive = String(turnLive);
      detailHeader.replaceChildren();

      const title = doc.createElement('div');
      title.className = 'v2-detail-title';
      title.textContent = prog.name || handle;

      const meta = doc.createElement('div');
      meta.className = 'v2-detail-meta';
      const stChip = doc.createElement('span');
      stChip.className = 'v2-prog-status v2-prog-status-' + progStatus.toLowerCase();
      stChip.textContent = progStatus;
      const countsSpan = doc.createElement('span');
      let countLabel;
      if (combinedLoaded) {
        countLabel = dl.closedNotLoaded
          ? `${openCount} open · closed not loaded`
          : `${openCount} open · ${dl.closedCount} closed`;
      } else {
        countLabel = `${openCount} open`;
      }
      countsSpan.textContent = countLabel + (turnLive ? ' · active turn right now' : '');
      meta.append(stChip, countsSpan);

      const timeSpanInfo = computeProgramTimeSpan(prog, closedSessionsInView, M.fmtRelTime);
      let timeRowEl = null;
      if (timeSpanInfo.text) {
        timeRowEl = doc.createElement('div');
        timeRowEl.className = 'v2-detail-times v2-dim';
        timeRowEl.textContent = timeSpanInfo.text;
        timeRowEl.title = timeSpanInfo.title;
      }

      if (prog.card_summary && typeof prog.card_summary.text === 'string' && prog.card_summary.text.trim()) {
        const sumEl = doc.createElement('div');
        sumEl.className = 'v2-prog-summary';
        sumEl.textContent = prog.card_summary.text;
        sumEl.title = prog.card_summary.source ? `Room card summary (${prog.card_summary.source})` : 'Room card summary';
        detailHeader.append(title, meta, ...(timeRowEl ? [timeRowEl] : []), sumEl);
      } else {
        detailHeader.append(title, meta, ...(timeRowEl ? [timeRowEl] : []));
      }

      const sparksRow = doc.createElement('div');
      sparksRow.className = 'v2-detail-sparks';
      sparksRow.append(
        buildTokenSparkEl(doc, prog.token_spark || state.programsData.token_spark),
        buildTimeSparkEl(doc, prog.time_spark),
      );
      detailHeader.append(sparksRow);

      const marksBar = doc.createElement('div');
      marksBar.className = 'v2-detail-marks';
      const subj = `program:${handle}`;

      const starBtn = doc.createElement('button');
      starBtn.type = 'button';
      starBtn.className = 'v2-mark-btn' + (pm.starred ? ' active v2-star-on' : '');
      starBtn.textContent = pm.starred ? '★ Starred' : '☆ Star';
      starBtn.onclick = async () => { await toggleMarkWithFeedback({ subject: subj, kind: 'star', action: 'toggle' }, 'Program star'); };

      const keepBtn = doc.createElement('button');
      keepBtn.type = 'button';
      keepBtn.className = 'v2-mark-btn' + (pm.keep ? ' active v2-keep-on' : '');
      keepBtn.textContent = pm.keep ? 'Kept ✓' : 'Keep';
      keepBtn.disabled = !pm.starred;
      keepBtn.title = pm.starred ? 'Toggle Keep mark on this starred program' : 'Star the program first (Keep never invents a star)';
      keepBtn.onclick = async () => { await toggleMarkWithFeedback({ subject: subj, kind: 'keep', action: 'toggle' }, 'Program keep'); };

      const pinBtn = doc.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'v2-mark-btn' + (pm.pinned ? ' active' : '');
      pinBtn.textContent = pm.pinned ? '📌 Pinned' : '📌 Pin';
      pinBtn.onclick = async () => { await toggleMarkWithFeedback({ subject: subj, kind: 'showcase', action: 'toggle' }, 'Program pin'); };

      const bmBtn = doc.createElement('button');
      bmBtn.type = 'button';
      bmBtn.className = 'v2-mark-btn' + (pm.bookmarked ? ' active' : '');
      bmBtn.textContent = pm.bookmarked ? '🔖 Bookmarked' : '🔖 Bookmark';
      bmBtn.onclick = async () => { await toggleMarkWithFeedback({ subject: subj, kind: 'bookmark', action: 'toggle' }, 'Program bookmark'); };

      const tagBtn = doc.createElement('button');
      tagBtn.type = 'button';
      tagBtn.className = 'v2-mark-btn' + ((pm.tags && pm.tags.length) ? ' active' : '');
      tagBtn.textContent = '🏷 Tags';
      tagBtn.onclick = e => {
        e.stopPropagation();
        marksClient.openTagPopover(tagBtn, subj, 'Program tags', {
          getTags: () => currentTagsForSubject(subj),
          onError: err => setStatus('Tag write failed: ' + err.message),
        });
      };

      const cardBtn = doc.createElement('button');
      cardBtn.type = 'button';
      cardBtn.className = 'v2-mark-btn';
      cardBtn.textContent = '📇 Card';
      cardBtn.title = 'Open program card details';
      cardBtn.onclick = e => {
        e.stopPropagation();
        void openHoverCard(prog, cardBtn, { pinned: true });
      };

      marksBar.append(starBtn, keepBtn, pinBtn, bmBtn, tagBtn, cardBtn);
      if (pm.tags && pm.tags.length) {
        const pills = doc.createElement('span');
        pills.className = 'v2-tags-inline';
        M.renderTagPills(doc, pills, pm.tags, marksClient.getTagDefsMap());
        marksBar.append(pills);
      }
      detailHeader.append(marksBar);

      const lifecycleBar = doc.createElement('div');
      lifecycleBar.className = 'v2-detail-marks v2-lifecycle-bar';
      const isPaused = Boolean(prog.paused || progStatus.toLowerCase() === 'paused');
      const isSealed = Boolean(prog.lifecycle === 'sealed' || progStatus.toLowerCase() === 'sealed');
      const pauseBtn = doc.createElement('button');
      pauseBtn.type = 'button';
      pauseBtn.className = 'v2-mark-btn';
      pauseBtn.textContent = isPaused ? 'Resume' : 'Pause';
      pauseBtn.onclick = async () => {
        await runProgramSealAction(handle, isPaused ? 'unpause' : 'pause', isPaused ? 'Unpause' : 'Pause');
      };
      lifecycleBar.append(pauseBtn);
      if (isSealed) {
        const unsealBtn = doc.createElement('button');
        unsealBtn.type = 'button';
        unsealBtn.className = 'v2-mark-btn';
        unsealBtn.textContent = 'Unseal';
        unsealBtn.onclick = async () => { await runProgramSealAction(handle, 'unseal', 'Unseal'); };
        const reopenBtn = doc.createElement('button');
        reopenBtn.type = 'button';
        reopenBtn.className = 'v2-mark-btn';
        reopenBtn.textContent = 'Reopen';
        reopenBtn.onclick = async () => { await runProgramSealAction(handle, 'reopen', 'Reopen'); };
        lifecycleBar.append(unsealBtn, reopenBtn);
      } else {
        const sealBtn = doc.createElement('button');
        sealBtn.type = 'button';
        sealBtn.className = 'v2-mark-btn';
        sealBtn.textContent = 'Seal';
        sealBtn.onclick = async () => { await runProgramSealAction(handle, 'seal', 'Seal'); };
        lifecycleBar.append(sealBtn);
      }
      detailHeader.append(lifecycleBar);

      // ---- Session forest header & honest cap notice ----
      if (combinedLoaded) {
        if (dl.closedNotLoaded) {
          detailSessHead.textContent = `Sessions (${dl.openCount} open · closed not loaded)`;
        } else {
          const cappedTag = (dl.closedCapped || dl.openCapped) ? ' · capped' : '';
          detailSessHead.textContent = `Sessions (${dl.openCount} open · ${dl.closedCount} closed${cappedTag})`;
        }
      } else {
        const openCapTag = (detailLoaded && dl.openCapped) ? ' · capped' : '';
        detailSessHead.textContent = `Open sessions (${displaySessions.length}${openCapTag})`;
      }

      const capText = detailCapNoticeText(dl);
      if (capText) {
        detailCapNoticeEl.textContent = capText;
        detailCapNoticeEl.hidden = false;
      } else {
        detailCapNoticeEl.textContent = '';
        detailCapNoticeEl.hidden = true;
      }

      const forest = buildSessionForest(displaySessions);
      const frag = doc.createDocumentFragment();
      if (forest.length) {
        frag.append(renderSessionForestNodes(forest, 0));
      } else {
        const empty = doc.createElement('div');
        empty.className = 'v2-dim';
        empty.style.padding = '8px 4px';
        if (combinedLoaded) {
          empty.textContent = `No sessions recorded in Room for ${handle}.`;
        } else if (prog.conductor_id) {
          empty.textContent = `No open sessions — click to open Conductor ${prog.conductor_id}`;
          empty.style.cursor = 'pointer';
          empty.onclick = () => selectSession(prog.conductor_id);
        } else {
          empty.textContent = 'No open sessions for this program.';
        }
        frag.append(empty);
      }
      detailSessList.replaceChildren(frag);

      // ---- On-demand closed sessions controls & status ----
      detailClosedSection.replaceChildren();
      if (!dl || (dl.mode === 'open' && dl.status !== 'error')) {
        const btnWrap = doc.createElement('div');
        btnWrap.className = 'v2-closed-controls';
        const loadBtn = doc.createElement('button');
        loadBtn.type = 'button';
        loadBtn.className = 'v2-mini v2-load-closed-btn';
        loadBtn.textContent = 'Load closed sessions';
        loadBtn.onclick = e => {
          e.stopPropagation();
          void readProgramDetail(handle, { includeClosed: true });
        };
        btnWrap.append(loadBtn);
        detailClosedSection.append(btnWrap);
      } else if (dl.status === 'loading') {
        const progEl = doc.createElement('div');
        progEl.className = 'v2-dim v2-closed-loading';
        progEl.textContent = dl.mode === 'all'
          ? 'Loading open and closed sessions…'
          : 'Loading open sessions…';
        detailClosedSection.append(progEl);
      } else if (dl.status === 'error') {
        const errBox = doc.createElement('div');
        errBox.className = 'v2-closed-error';
        const errTxt = doc.createElement('span');
        errTxt.textContent = dl.mode === 'all'
          ? `Closed sessions failed to load: ${dl.error || 'unknown error'}`
          : `Program sessions failed to load: ${dl.error || 'unknown error'}`;
        const retryBtn = doc.createElement('button');
        retryBtn.type = 'button';
        retryBtn.className = 'v2-mini v2-closed-retry-btn';
        retryBtn.textContent = 'Retry';
        retryBtn.onclick = e => {
          e.stopPropagation();
          void readProgramDetail(handle, { includeClosed: dl.mode === 'all' });
        };
        errBox.append(errTxt, retryBtn);
        detailClosedSection.append(errBox);
      } else if (dl.mode === 'all' && dl.status === 'loaded') {
        const headRow = doc.createElement('div');
        headRow.className = 'v2-closed-controls v2-closed-head';
        const reloadBtn = doc.createElement('button');
        reloadBtn.type = 'button';
        reloadBtn.className = 'v2-mini v2-reload-closed-btn';
        reloadBtn.textContent = '⟳ Reload closed';
        reloadBtn.title = 'Re-read open and closed sessions from Room';
        reloadBtn.onclick = e => {
          e.stopPropagation();
          void readProgramDetail(handle, { includeClosed: true });
        };
        const openOnlyBtn = doc.createElement('button');
        openOnlyBtn.type = 'button';
        openOnlyBtn.className = 'v2-mini v2-open-only-btn';
        openOnlyBtn.textContent = 'Open only';
        openOnlyBtn.title = 'Show open sessions only';
        openOnlyBtn.onclick = e => {
          e.stopPropagation();
          void readProgramDetail(handle, { includeClosed: false });
        };
        headRow.append(reloadBtn, openOnlyBtn);
        detailClosedSection.append(headRow);
        if (prog.lifecycle == null) {
          const histNote = doc.createElement('div');
          histNote.className = 'v2-dim v2-closed-note';
          histNote.textContent = 'Showing Room-recorded sessions (pre-cutover OpenCode sessions live in History only).';
          detailClosedSection.append(histNote);
        }
        if (dl.closedCount === 0 && !dl.closedNotLoaded) {
          const none = doc.createElement('div');
          none.className = 'v2-dim v2-closed-note';
          none.textContent = `No closed sessions recorded in Room for ${handle}.`;
          detailClosedSection.append(none);
        }
      }
    }

    function buildProgramCard(p, data, caps) {
      const card = doc.createElement('div');
      card.className = 'v2-prog-card';
      card.tabIndex = 0;
      card.setAttribute('role', 'button');
      const turnLive = p.turn_live === true;
      const progStatus = String(p.status || 'UNKNOWN');
      const pm = p.marks || {};
      const openCount = Number.isInteger(p.open_count) ? p.open_count : (p.sessions || []).length;

      card.dataset.turnLive = String(turnLive);
      card.dataset.status = progStatus;
      card.dataset.handle = p.handle;

      // ---- Row 1: Full wrapping program title, uncrowded ----
      const top = doc.createElement('div');
      top.className = 'v2-prog-card-top';
      const name = doc.createElement('span');
      name.className = 'v2-prog-name';
      name.textContent = p.name || p.handle;
      top.append(name);
      card.append(top);

      // ---- Waiting-on lines directly beneath the title (omitted when not waiting) ----
      const waitingLines = waitingOnLines(p);
      if (waitingLines.length) {
        const waitWrap = doc.createElement('div');
        waitWrap.className = 'v2-prog-waiting-lines';
        for (const line of waitingLines) {
          const wEl = doc.createElement('div');
          wEl.className = 'v2-prog-waiting-line';
          wEl.textContent = line;
          waitWrap.append(wEl);
        }
        card.append(waitWrap);
      }

      // ---- Activity row: Last active … • N open ----
      const activity = formatProgramActivity(p);
      const activityRow = doc.createElement('div');
      activityRow.className = 'v2-prog-activity-row v2-dim';
      const activityEl = doc.createElement('span');
      activityEl.className = 'v2-prog-last-active';
      activityEl.textContent = activity.text;
      activityEl.title = activity.title;
      const sepEl = doc.createElement('span');
      sepEl.className = 'v2-prog-meta-sep';
      sepEl.setAttribute('aria-hidden', 'true');
      sepEl.textContent = ' • ';
      const openCntEl = doc.createElement('span');
      openCntEl.className = 'v2-prog-open-count';
      openCntEl.textContent = `${openCount} open`;
      activityRow.append(activityEl, sepEl, openCntEl);
      card.append(activityRow);

      const cardTimes = computeProgramTimeSpan(p, null, M.fmtRelTime);
      if (cardTimes.text) {
        const timesEl = doc.createElement('div');
        timesEl.className = 'v2-prog-times v2-dim';
        timesEl.textContent = cardTimes.text;
        timesEl.title = cardTimes.title;
        card.append(timesEl);
      }

      // ---- Middle: Live Room card_summary + 2–3 Seat cards (Room.sessions RAM projection) ----
      const hasSummary = !!(p.card_summary && typeof p.card_summary.text === 'string' && p.card_summary.text.trim());
      const seats = Array.isArray(p.seat_cards) ? p.seat_cards : [];
      if (hasSummary || seats.length) {
        const mid = doc.createElement('div');
        mid.className = 'v2-prog-mid';
        if (hasSummary) {
          const sumEl = doc.createElement('div');
          sumEl.className = 'v2-prog-summary';
          sumEl.textContent = p.card_summary.text;
          sumEl.title = p.card_summary.source ? `Card ${p.card_summary.source}: ${p.card_summary.text}` : p.card_summary.text;
          mid.append(sumEl);
        }
        if (seats.length) {
          const seatsEl = doc.createElement('div');
          seatsEl.className = 'v2-seat-cards';
          for (const seat of seats) {
            const srow = doc.createElement('button');
            srow.type = 'button';
            srow.className = 'v2-seat-line' + (seat.id === state.activeSessionId ? ' selected' : '');
            srow.dataset.sid = seat.id;
            srow.dataset.turnLive = String(!!seat.turn_live);
            const sDisplayName = seat.display_name || seat.name || seat.id;
            const modelInfo = formatModelEffort(seat);
            const timeInfo = formatSessionTimes(seat, M.fmtRelTime);
            srow.title = [sDisplayName, seat.role || 'seat', seat.row, seat.state, modelInfo.title, timeInfo.title].filter(Boolean).join(' · ');
            if (seat.turn_live || seat.state === 'open') {
              const dot = doc.createElement('span');
              dot.className = 'v2-dot-open';
              srow.append(dot);
            }
            srow.append(M.runtimeBadge(doc, seat.runtime));
            const sname = doc.createElement('span');
            sname.className = 'v2-seat-name';
            sname.textContent = sDisplayName;
            const smeta = doc.createElement('span');
            smeta.className = 'v2-seat-meta';
            smeta.textContent = [seat.role, seat.row, seat.state, modelInfo.text, shownLiveIdle(seat), timeInfo.compact].filter(Boolean).join(' · ');
            srow.append(sname, smeta);
            srow.onclick = e => {
              e.stopPropagation();
              selectSession(seat.id);
            };
            seatsEl.append(srow);
          }
          const extraSeats = Math.max(0, Number(p.seat_count || 0) - seats.length);
          if (extraSeats > 0) {
            const more = doc.createElement('div');
            more.className = 'v2-seat-more';
            more.textContent = `+${extraSeats} more seat${extraSeats === 1 ? '' : 's'}`;
            seatsEl.append(more);
          }
          mid.append(seatsEl);
        }
        card.append(mid);
      }

      // ---- Bottom row: Marks + Closed/Card/Reports buttons (left) + Spark Bars + Chevron (right) ----
      const bottom = doc.createElement('div');
      bottom.className = 'v2-prog-row2';

      const marksRow = doc.createElement('div');
      marksRow.className = 'v2-prog-card-marks';
      const subj = `program:${p.handle}`;

      const starBtn = doc.createElement('button');
      starBtn.type = 'button';
      starBtn.className = 'v2-mark-btn' + (pm.starred ? ' active v2-star-on' : '');
      starBtn.textContent = pm.starred ? '★' : '☆';
      starBtn.title = pm.starred ? 'Unstar program' : 'Star program';
      starBtn.onclick = async e => { e.stopPropagation(); await toggleMarkWithFeedback({ subject: subj, kind: 'star', action: 'toggle' }, 'Program star'); };

      const pinBtn = doc.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'v2-mark-btn' + (pm.pinned ? ' active' : '');
      pinBtn.textContent = '📌';
      pinBtn.title = pm.pinned ? 'Unpin program' : 'Pin program';
      pinBtn.onclick = async e => { e.stopPropagation(); await toggleMarkWithFeedback({ subject: subj, kind: 'showcase', action: 'toggle' }, 'Program pin'); };

      const bmBtn = doc.createElement('button');
      bmBtn.type = 'button';
      bmBtn.className = 'v2-mark-btn' + (pm.bookmarked ? ' active' : '');
      bmBtn.textContent = '🔖';
      bmBtn.title = pm.bookmarked ? 'Remove bookmark' : 'Bookmark program';
      bmBtn.onclick = async e => { e.stopPropagation(); await toggleMarkWithFeedback({ subject: subj, kind: 'bookmark', action: 'toggle' }, 'Program bookmark'); };

      const tagBtn = doc.createElement('button');
      tagBtn.type = 'button';
      tagBtn.className = 'v2-mark-btn' + ((pm.tags && pm.tags.length) ? ' active' : '');
      tagBtn.textContent = '🏷';
      tagBtn.title = 'Tag program';
      tagBtn.onclick = e => {
        e.stopPropagation();
        marksClient.openTagPopover(tagBtn, subj, 'Program tags', {
          getTags: () => currentTagsForSubject(subj),
          onError: err => setStatus('Tag write failed: ' + err.message),
        });
      };

      const closedBtn = doc.createElement('button');
      closedBtn.type = 'button';
      closedBtn.className = 'v2-mark-btn v2-prog-closed-btn';
      closedBtn.textContent = '📜';
      closedBtn.setAttribute('aria-label', `Load closed sessions for ${p.name || p.handle}`);
      closedBtn.title = 'Load closed sessions on demand';
      closedBtn.onclick = e => {
        e.stopPropagation();
        openProgramDetail(p.handle, { loadClosed: true });
      };

      const reportsBtn = doc.createElement('button');
      reportsBtn.type = 'button';
      reportsBtn.className = 'v2-mark-btn v2-prog-reports-btn' + (caps.reports ? '' : ' v2-reports-gated');
      reportsBtn.textContent = '📑';
      reportsBtn.setAttribute('aria-haspopup', 'dialog');
      reportsBtn.setAttribute('aria-expanded', 'false');
      reportsBtn.setAttribute('aria-label', `HTML reports for ${p.name || p.handle}`);
      reportsBtn.title = caps.reports
        ? 'HTML reports (Room.reports)'
        : 'HTML reports unavailable (Room.reports not on running engine)';
      reportsBtn.onclick = e => {
        e.stopPropagation();
        void openReportsPopover(p.handle, reportsBtn);
      };

      marksRow.append(starBtn, pinBtn, bmBtn, tagBtn, closedBtn, reportsBtn);
      if (mode === 'phone') {
        const cardBtn = doc.createElement('button');
        cardBtn.type = 'button';
        cardBtn.className = 'v2-mark-btn v2-prog-card-info-btn';
        cardBtn.textContent = '📇';
        cardBtn.title = 'Open program card';
        cardBtn.setAttribute('aria-label', `Program card for ${p.name || p.handle}`);
        cardBtn.onclick = e => {
          e.stopPropagation();
          void openHoverCard(p, card, { pinned: true });
        };
        marksRow.append(cardBtn);
      }
      if (pm.keep) {
        const keepBadge = doc.createElement('span');
        keepBadge.className = 'v2-keep-pill';
        keepBadge.textContent = 'Keep';
        marksRow.append(keepBadge);
      }
      if (pm.tags && pm.tags.length) {
        const pills = doc.createElement('span');
        pills.className = 'v2-tags-inline';
        M.renderTagPills(doc, pills, pm.tags, marksClient.getTagDefsMap());
        marksRow.append(pills);
      }

      const sparks = doc.createElement('div');
      sparks.className = 'v2-prog-sparks';
      sparks.append(
        buildTokenSparkEl(doc, p.token_spark || data.token_spark),
        buildTimeSparkEl(doc, p.time_spark),
      );

      const chev = doc.createElement('span');
      chev.className = 'v2-prog-chevron';
      chev.setAttribute('aria-hidden', 'true');
      chev.textContent = '›';

      bottom.append(marksRow, sparks, chev);
      card.append(bottom);

      // Hover card on desktop, touch-hold card on phone.
      if (mode !== 'phone') {
        card.addEventListener('pointerenter', ev => {
          if (ev.pointerType !== 'mouse') return;
          clearHoverTimers();
          state.hoverTimer = setTimeout(() => void openHoverCard(p, card, { pinned: false }), HOVER_DELAY_MS);
        });
        card.addEventListener('pointerleave', ev => {
          if (ev.pointerType !== 'mouse') return;
          if (state.hoverTimer) { clearTimeout(state.hoverTimer); state.hoverTimer = null; }
          scheduleCloseHoverCard();
        });
      } else {
        let holdTimer = null;
        let startX = 0;
        let startY = 0;
        let held = false;
        const cancelHold = () => { if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; } };
        card.addEventListener('pointerdown', ev => {
          if (ev.pointerType !== 'touch' && ev.pointerType !== 'pen') return;
          if (ev.target && ev.target.closest && ev.target.closest('button')) return;
          held = false;
          startX = ev.clientX || 0;
          startY = ev.clientY || 0;
          cancelHold();
          holdTimer = setTimeout(() => {
            held = true;
            void openHoverCard(p, card, { pinned: true });
          }, HOLD_DELAY_MS);
        }, { passive: true });
        card.addEventListener('pointermove', ev => {
          if (!holdTimer) return;
          if (Math.hypot((ev.clientX || 0) - startX, (ev.clientY || 0) - startY) > 10) cancelHold();
        }, { passive: true });
        card.addEventListener('pointerup', cancelHold, { passive: true });
        card.addEventListener('pointercancel', cancelHold, { passive: true });
        card.addEventListener('click', ev => {
          if (held) { ev.preventDefault(); ev.stopPropagation(); held = false; }
        }, true);
      }

      card.onclick = () => openProgramDetail(p.handle);
      card.onkeydown = e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openProgramDetail(p.handle); }
      };
      return card;
    }

    function renderPrograms(data) {
      state.programsData = data;
      if (Array.isArray(data.tag_defs)) marksClient.setTagDefs(data.tag_defs);
      if (typeof data.round_reads_since === 'number') marksClient.setRoundReadsSince(data.round_reads_since);

      if (state.activeProgramHandle) renderProgramDetail();

      const allPrograms = data.programs || [];
      const rawRecent = data.recent || [];
      const extraRecentSeats = Array.isArray(data.recent_seats) ? data.recent_seats : [];
      const caps = capabilities();
      updateFilterButtons(allPrograms);

      // Room selected this view; keep its activity order within each section without a browser sort.
      const runningPrograms = [];
      const recentPrograms = [];
      for (const p of allPrograms) {
        if (isRunningProgram(p)) runningPrograms.push(p);
        else recentPrograms.push(p);
      }
      const runningSeats = [];
      const recentSeats = [];
      for (const s of rawRecent) {
        if (isClosedSession(s)) recentSeats.push(s);
        else runningSeats.push(s);
      }
      for (const s of extraRecentSeats) recentSeats.push(s);

      setStatus(`${allPrograms.length} programs · ${runningSeats.length + recentSeats.length} seats`);

      const runProgFrag = doc.createDocumentFragment();
      for (const p of runningPrograms) runProgFrag.append(buildProgramCard(p, data, caps));
      runningProgsSec.setCount(runningPrograms.length);
      runningProgsSec.body.replaceChildren(runProgFrag);

      const runSeatsFrag = doc.createDocumentFragment();
      for (const s of runningSeats) runSeatsFrag.append(buildSessionRow(s));
      runningSeatsSec.setCount(runningSeats.length);
      runningSeatsSec.body.replaceChildren(runSeatsFrag);

      const recProgFrag = doc.createDocumentFragment();
      for (const p of recentPrograms) recProgFrag.append(buildProgramCard(p, data, caps));
      recentProgsSec.setCount(recentPrograms.length);
      recentProgsSec.body.replaceChildren(recProgFrag);

      const capLines = [];
      if (data.programs_capped === true) {
        const lim = Number.isInteger(data.programs_limit) ? data.programs_limit : allPrograms.length;
        capLines.push(`Programs capped at ${lim} — more matching programs exist in this view.`);
      }
      if (data.recent_seats_capped === true) {
        capLines.push(`Recent Seats shows the newest ${recentSeats.length} closed freestanding seats — more exist in this window.`);
      }
      if (capLines.length) {
        capNoticeEl.textContent = capLines.join(' ');
        capNoticeEl.hidden = false;
      } else {
        capNoticeEl.textContent = '';
        capNoticeEl.hidden = true;
      }

      const recSeatsFrag = doc.createDocumentFragment();
      for (const s of recentSeats) recSeatsFrag.append(buildSessionRow(s));
      recentSeatsSec.setCount(recentSeats.length, { capped: data.recent_seats_capped === true });
      recentSeatsSec.body.replaceChildren(recSeatsFrag);
    }

    async function readPrograms(force = false) {
      if (state.destroyed) return;
      if (!force && (doc.hidden || !state.visible || state.busy)) return;
      const seq = ++state.programsReadSeq;
      const view = state.programFilter;
      state.busy = true;
      try {
        const data = await marksClient.fetchJson('/api/v2/programs?view=' + encodeURIComponent(view));
        if (state.destroyed || seq !== state.programsReadSeq) return;
        renderPrograms(data);
      } catch (err) {
        if (!state.destroyed && seq === state.programsReadSeq) {
          setStatus(err && err.unavailable ? M.UNAVAIL_MSG : ('V2 unavailable: ' + (err?.message || 'error')));
        }
      } finally {
        if (seq === state.programsReadSeq) state.busy = false;
      }
    }

    function revealSession(keyOrId) {
      if (!keyOrId || !state.programsData) return false;
      const raw = String(keyOrId).trim();
      const progMatch = /^(?:program:|p:)?(?:\[ap:)?([A-Z0-9]{6})\]?$/.exec(raw);
      if (progMatch) {
        const handle = `[ap:${progMatch[1]}]`;
        const hit = (state.programsData.programs || []).find(p => p.handle === handle);
        if (hit) {
          openProgramDetail(handle);
          return true;
        }
      }
      const sid = M.extractId(raw);
      if (sid) {
        for (const p of (state.programsData.programs || [])) {
          if ((p.sessions || []).some(s => s.id === sid) || p.conductor_id === sid) {
            openProgramDetail(p.handle);
            state.activeSessionId = sid;
            highlightSelected();
            return true;
          }
        }
        const recentHit = (state.programsData.recent || []).find(s => s.id === sid);
        if (recentHit) {
          closeProgramDetail();
          if (isClosedSession(recentHit)) recentSeatsSec.setOpen(true);
          else runningSeatsSec.setOpen(true);
          state.activeSessionId = sid;
          highlightSelected();
          return true;
        }
        if ((state.programsData.recent_seats || []).some(s => s.id === sid)) {
          closeProgramDetail();
          recentSeatsSec.setOpen(true);
          state.activeSessionId = sid;
          highlightSelected();
          return true;
        }
      }
      return false;
    }

    const onKeyDown = e => {
      if (e.key !== 'Escape') return;
      if (state.reportsEl) { e.preventDefault(); closeReportsPopover(); return; }
      if (state.hoverEl) { e.preventDefault(); closeHoverCard(); return; }
      if (state.activeProgramHandle && doc.activeElement?.tagName !== 'INPUT') {
        closeProgramDetail();
      }
    };
    const onDocPointerDown = e => {
      if (state.reportsEl && !state.reportsEl.contains(e.target) && (!state.reportsAnchor || !state.reportsAnchor.contains(e.target))) {
        closeReportsPopover();
      }
      if (state.hoverEl && !state.hoverEl.contains(e.target)) {
        closeHoverCard();
      }
    };
    const onVisChange = () => {
      if (doc.hidden) {
        stopDetailRefresh();
        return;
      }
      if (!state.visible) return;
      if (state.activeProgramHandle) {
        const includeClosed = Boolean(
          state.detailLoad && state.detailLoad.handle === state.activeProgramHandle && state.detailLoad.mode === 'all',
        );
        void readProgramDetail(state.activeProgramHandle, { includeClosed, silent: true });
      } else {
        void readPrograms(false);
      }
    };

    doc.addEventListener('keydown', onKeyDown);
    doc.addEventListener('pointerdown', onDocPointerDown, true);
    doc.addEventListener('visibilitychange', onVisChange);

    const unsubMarks = marksClient.subscribe(ev => {
      if (state.destroyed || !ev) return;
      if (ev.type === 'global_marks') {
        if (ev.data && typeof ev.data.sessions === 'object') {
          adoptDetailMarksFromGlobal(ev.data.sessions);
        }
        return;
      }
      if (ev.type === 'session_marks') {
        const sid = ev.sessionId || ev.data?.session_id || null;
        if (sid && ev.data && ev.data.session && typeof ev.data.session === 'object') {
          adoptDetailMarksForSession(sid, ev.data.session);
        }
        return;
      }
      if (ev.type === 'marks') {
        const res = ev.result;
        if (res && !res.snapshot_error) {
          if (res.marks && typeof res.marks.sessions === 'object') {
            adoptDetailMarksFromGlobal(res.marks.sessions);
          } else if (res.session_marks && res.session_marks.session_id && res.session_marks.session) {
            adoptDetailMarksForSession(res.session_marks.session_id, res.session_marks.session);
          }
        }
        void readPrograms(true);
      }
    });

    if (state.visible) void readPrograms(true);

    return {
      root,
      setActiveSession(id) {
        state.activeSessionId = id ? (M.extractId(id) || String(id)) : null;
        highlightSelected();
      },
      setVisible(on) {
        const next = !!on;
        if (state.visible !== next) {
          state.visible = next;
          if (!next) {
            stopDetailRefresh();
            closeHoverCard();
            closeReportsPopover();
          } else if (state.activeProgramHandle) {
            const includeClosed = Boolean(
              state.detailLoad && state.detailLoad.handle === state.activeProgramHandle && state.detailLoad.mode === 'all',
            );
            void readProgramDetail(state.activeProgramHandle, { includeClosed, silent: true });
          } else {
            void readPrograms(true);
          }
        }
      },
      refresh(force = true) {
        return readPrograms(force);
      },
      openProgram(handle) {
        openProgramDetail(handle);
      },
      closeProgram() {
        closeProgramDetail();
      },
      revealSession,
      getState() {
        return {
          mode: state.mode,
          visible: state.visible,
          activeSessionId: state.activeSessionId,
          activeProgramHandle: state.activeProgramHandle,
          programFilter: state.programFilter,
          capabilities: capabilities(),
          programsCount: (state.programsData?.programs || []).length,
          recentCount: (state.programsData?.recent || []).length,
          programs: state.programsData?.programs || [],
        };
      },
      destroy() {
        state.destroyed = true;
        clearDetailLoad();
        closeHoverCard();
        closeReportsPopover();
        unsubMarks();
        doc.removeEventListener('keydown', onKeyDown);
        doc.removeEventListener('pointerdown', onDocPointerDown, true);
        doc.removeEventListener('visibilitychange', onVisChange);
        root.remove();
      },
    };
  }

  globalThis.opcV2Programs = Object.freeze({
    mountV2Programs,
    buildSessionForest,
    _fmtDuration: fmtDuration,
  });
})();
