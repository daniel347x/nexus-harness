/* Manager App v2 direct-mount unified Rounds + Starred pane.
 * Mounts directly into desktop #rounds-pane, /v2/, and phone /m #m-rounds.
 * Preserves V1's exact Desk-stamped turn filter (⚖️ + on-demand /api/v2/decisions/<id>), shared OR/AND/NOT tag filtering,
 * page-local note folds with 6-line collapsed summary, All-scope unstar confirmation + dim-in-place, on-demand saved body expansion
 * via GET /api/v2/notes/turn/<id>, and Conversation-only read dots + Mark all read with 10 s inline Undo.
 */
(() => {
  'use strict';

  const UNTAGGED_KEY = '__untagged__';
  const filterReady = import(new URL('tag-filter.js', document.currentScript?.src || new URL('/v2/v2-rounds-pane.js', document.baseURI)));
  const UNDO_MS = 10000;

  function loadStoredJson(key, fallback) {
    try {
      const raw = globalThis.localStorage?.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (_) {
      return fallback;
    }
  }

  function saveStoredJson(key, value) {
    try { globalThis.localStorage?.setItem(key, JSON.stringify(value)); } catch (_) {}
  }

  function renderMd(text) {
    if (typeof globalThis.v2RenderMarkdown === 'function') return globalThis.v2RenderMarkdown(text);
    return String(text || '').replace(/[&<>]/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[ch]));
  }

  // @beacon[
  //   id=opc-v2@deskEntriesFor,
  //   slice_labels=opc-v2,opc-v2-rounds,
  //   kind=ast,
  //   comment=Extracts Desk ruling stamp entries (DR-YYYYMMDD-NNN) from a round item's desk_source or excerpt using opcMessageMarkdown.deskMessageEntries (or its pure standalone fallback), powering V1-parity ⚖️ Desk-turn filtering across both This conversation and All scopes.,
  // ]
  function deskEntriesFor(item) {
    if (!item || typeof item !== 'object') return [];
    const M = globalThis.opcV2Marks;
    if (!M) return [];
    const src = typeof item.desk_source === 'string' && item.desk_source
      ? item.desk_source
      : [item.excerpt || '', item.excerpt_tail || ''].filter(Boolean).join('\n');
    return M.deskMessageEntries(src);
  }

  function sortAllItems(items, sortMode) {
    const M = globalThis.opcV2Marks;
    const list = [...items];
    if (sortMode === 'date') {
      list.sort((a, b) => {
        const ta = Math.max(Number(a.noted_at || 0), Number(a.set_at || 0), Number(a.ts || 0) / 1000);
        const tb = Math.max(Number(b.noted_at || 0), Number(b.set_at || 0), Number(b.ts || 0) / 1000);
        if (tb !== ta) return tb - ta;
        return String(a.subject || '').localeCompare(String(b.subject || ''));
      });
      return list;
    }
    // Default 'manager': group by session; newest Manager session first (then other sessions newest first),
    // items earliest-first within each session.
    const sessStats = new Map();
    for (const it of list) {
      const sid = it.session_id || '';
      const cur = sessStats.get(sid) || {
        mgr: M ? (M.parseManagerNumber(it.manager_session || it.session_name) || null) : null,
        maxTs: 0,
      };
      const t = Math.max(Number(it.noted_at || 0), Number(it.set_at || 0), Number(it.ts || 0) / 1000);
      if (t > cur.maxTs) cur.maxTs = t;
      sessStats.set(sid, cur);
    }
    list.sort((a, b) => {
      if (a.session_id !== b.session_id) {
        const sa = sessStats.get(a.session_id || '');
        const sb = sessStats.get(b.session_id || '');
        const ma = sa?.mgr, mb = sb?.mgr;
        if (ma && !mb) return -1;
        if (!ma && mb) return 1;
        if (ma && mb) {
          if (mb.num !== ma.num) return mb.num - ma.num;
          if (mb.sub !== ma.sub) return mb.sub - ma.sub;
        }
        if ((sb?.maxTs || 0) !== (sa?.maxTs || 0)) return (sb?.maxTs || 0) - (sa?.maxTs || 0);
        return String(a.session_id || '').localeCompare(String(b.session_id || ''));
      }
      const saSeq = typeof a.seq === 'number' ? a.seq : Infinity;
      const sbSeq = typeof b.seq === 'number' ? b.seq : Infinity;
      if (saSeq !== sbSeq) return saSeq - sbSeq;
      return Number(a.ts || 0) - Number(b.ts || 0);
    });
    return list;
  }

  function isManagerRoundItem(it) {
    return !!it && typeof it.read === 'boolean' && typeof it.subject === 'string' && !!it.subject;
  }

  function isSpeakableStarredItem(it) {
    return !!it && typeof it.subject === 'string' && it.subject.startsWith('turn:') && it.kind !== 'call';
  }

  // @beacon[
  //   id=opc-read-aloud@v2RoundsPlaylist,
  //   slice_labels=opc-pane,opc-v2,opc-v2-rounds,opc-read-aloud,
  //   kind=span,
  //   comment=Immutable per-reading V2 playlists (buildRoundsPlaylist, buildItemsPlaylist) exported on opcV2Rounds and consumed identically by phone m.js and desktop sessions.js: capture sessionId/currentSubject or displayed Starred entries at open, never read mutable v2RoundsCtrl state, construct a fresh per-reading playlist closure anchored to next.subject on every go() advance (R2.1), warm next via pure buildTurnSpec without calling open() (R2.2), compute below-only unread counts for lead-ins ([ap:A8GTE6]), load full Starred text via fetchNote with zero read marks, and reject loudly on mark/rounds/note failure (C6).,
  // ]
  function buildRoundsPlaylist({ marksClient, sessionId, currentSubject, initialItems, onJumpTurn, buildTurnSpec } = {}) {
    const capturedSessionId = typeof sessionId === 'string' ? sessionId.trim() : '';
    const capturedSubject = typeof currentSubject === 'string' ? currentSubject.trim() : '';
    if (!capturedSessionId || !capturedSubject || typeof buildTurnSpec !== 'function') return null;

    let snapshot = Array.isArray(initialItems)
      ? initialItems.map(it => (it && typeof it === 'object' ? { ...it } : null)).filter(Boolean)
      : [];
    const cur0 = snapshot.find(it => it && it.subject === capturedSubject) || null;
    if (!isManagerRoundItem(cur0)) return null;

    const roundsOnly = list => list.filter(isManagerRoundItem);
    const readingKeyOf = item => {
      if (!item) return null;
      try {
        const spec = buildTurnSpec(item, { sourceKind: 'conversation', sessionId: capturedSessionId, playlist: null });
        if (!spec || !spec.backend || !spec.conversation || !spec.message) return null;
        return { backend: spec.backend, conversation: spec.conversation, message: spec.message, part: spec.part || 'text' };
      } catch (_) {
        return null;
      }
    };
    const nextUnreadFrom = (rounds, subject) => {
      const curIdx = rounds.findIndex(it => it.subject === subject);
      if (curIdx >= 0) {
        for (let i = curIdx + 1; i < rounds.length; i++) {
          if (rounds[i].read === false) return { item: rounds[i], wrapped: false };
        }
        for (let i = 0; i < curIdx; i++) {
          if (rounds[i].read === false) return { item: rounds[i], wrapped: true };
        }
        return null;
      }
      for (let i = 0; i < rounds.length; i++) {
        if (rounds[i].read === false) return { item: rounds[i], wrapped: false };
      }
      return null;
    };

    const selfKey = readingKeyOf(cur0);
    const selfTsNum = Number(cur0.ts);
    const selfTime = Number.isFinite(selfTsNum) && selfTsNum > 0 ? Math.floor(selfTsNum / 1000) : null;
    let lastWrappedKey = null;

    const applyTurnsMap = turns => {
      if (!turns || typeof turns !== 'object') return;
      for (const it of snapshot) {
        if (!isManagerRoundItem(it)) continue;
        const entry = turns[it.subject];
        if (entry && typeof entry.read === 'boolean') it.read = entry.read;
      }
    };

    const unsub = typeof marksClient?.subscribe === 'function'
      ? marksClient.subscribe(ev => {
        if (!ev) return;
        if (ev.type === 'session_marks' && (ev.sessionId || ev.data?.session_id) === capturedSessionId) {
          applyTurnsMap(ev.data?.turns);
        } else if (ev.type === 'marks') {
          if (ev.result?.session_marks?.turns && (ev.result.session_marks.session_id || ev.sessionId) === capturedSessionId) {
            applyTurnsMap(ev.result.session_marks.turns);
          }
          const p = ev.payload;
          if (p && p.kind === 'read' && p.action === 'set' && typeof p.value === 'boolean' && p.subject) {
            const hit = snapshot.find(it => it.subject === p.subject);
            if (hit && isManagerRoundItem(hit)) hit.read = p.value;
          } else if (p && p.action === 'batch_read' && p.session === capturedSessionId && p.items && typeof p.items === 'object') {
            for (const [subj, val] of Object.entries(p.items)) {
              if (typeof val !== 'boolean') continue;
              const hit = snapshot.find(it => it.subject === subj);
              if (hit && isManagerRoundItem(hit)) hit.read = val;
            }
          }
        }
      })
      : null;

    const playlist = {
      kind: 'rounds',
      state() {
        const rounds = roundsOnly(snapshot);
        const curIdx = rounds.findIndex(it => it.subject === capturedSubject);
        const found = nextUnreadFrom(rounds, capturedSubject);
        let otherUnreadCount = 0;
        let unreadBelowCount = 0;
        for (let i = 0; i < rounds.length; i++) {
          if (rounds[i].read !== false) continue;
          if (i !== curIdx) otherUnreadCount += 1;
          if (curIdx >= 0 && i > curIdx) unreadBelowCount += 1;
        }
        return {
          position: null,
          count: null,
          previous: false,
          next: !!found,
          more: otherUnreadCount,
          below: unreadBelowCount,
          upcoming: found ? readingKeyOf(found.item) : null,
          labels: {
            previous: null,
            markNext: '✓ Read & next',
            // This list is a copy; go() asks the server, so the label never claims there is nothing newer.
            next: otherUnreadCount > 0 ? 'Next unread · ' + otherUnreadCount + ' more' : 'Next unread',
          },
        };
      },
      prepare() {
        const found = nextUnreadFrom(roundsOnly(snapshot), capturedSubject);
        if (!found) return null;
        return buildTurnSpec(found.item, { sourceKind: 'conversation', sessionId: capturedSessionId, playlist: null });
      },
      async go({ direction = 'next', mark = false, open } = {}) {
        if (direction === 'previous') return null;
        const curBefore = snapshot.find(it => it && it.subject === capturedSubject) || null;
        const wasUnread = curBefore ? curBefore.read === false : false;
        if (mark) {
          if (typeof marksClient?.postMark !== 'function') {
            throw new Error('Marks client is unavailable.');
          }
          await marksClient.postMark({ subject: capturedSubject, kind: 'read', action: 'set', value: true });
          if (curBefore && isManagerRoundItem(curBefore)) curBefore.read = true;
        }
        if (typeof marksClient?.fetchRounds !== 'function') {
          throw new Error('Rounds reader is unavailable.');
        }
        const fresh = await marksClient.fetchRounds('conversation', capturedSessionId);
        if (!fresh || !Array.isArray(fresh.items)) {
          throw new Error('Could not read conversation rounds.');
        }
        snapshot = fresh.items.map(it => (it && typeof it === 'object' ? { ...it } : null)).filter(Boolean);
        const found = nextUnreadFrom(roundsOnly(snapshot), capturedSubject);
        if (!found) return 'All read';
        const nextPlaylist = buildRoundsPlaylist({
          marksClient,
          sessionId: capturedSessionId,
          currentSubject: found.item.subject,
          initialItems: snapshot,
          onJumpTurn,
          buildTurnSpec,
        });
        const nextSpec = buildTurnSpec(found.item, {
          sourceKind: 'conversation',
          sessionId: capturedSessionId,
          playlist: nextPlaylist,
        });
        if (!nextSpec) throw new Error('Next unread reading could not be built.');
        lastWrappedKey = found.wrapped ? readingKeyOf(found.item) : null;
        const notice = [
          mark && wasUnread ? '✓ Marked the last one read' : null,
          found.wrapped ? 'No more after this one: going back to the oldest unread' : null,
        ].filter(Boolean).join(' · ');
        if (typeof open === 'function' && open(nextSpec, notice)) {
          try {
            onJumpTurn?.({
              sessionId: capturedSessionId,
              subject: found.item.subject,
              seq: typeof found.item.seq === 'number' ? found.item.seq : null,
            });
          } catch (_) {}
        }
        return '';
      },
      leadIn(next) {
        const other = next || {};
        const nextKey = other.native?.key || other;
        const same = !!selfKey
          && nextKey.backend === selfKey.backend
          && nextKey.conversation === selfKey.conversation
          && nextKey.message === selfKey.message
          && (nextKey.part || 'text') === (selfKey.part || 'text');
        const rawT = other.native?.time ?? other.time;
        const nextTime = typeof rawT === 'number' && Number.isFinite(rawT) ? rawT : null;
        let below = null;
        try {
          const owner = other.playlist || (same ? playlist : null);
          const st = owner?.state?.();
          below = typeof st?.below === 'number' ? st.below : null;
        } catch (_) {}
        let transition = 'start';
        if (!same) {
          if (lastWrappedKey
            && nextKey.backend === lastWrappedKey.backend
            && nextKey.conversation === lastWrappedKey.conversation
            && nextKey.message === lastWrappedKey.message) {
            transition = 'wrapped';
          } else if (nextTime !== null && selfTime !== null && nextTime < selfTime) {
            transition = 'wrapped';
          } else {
            transition = 'next';
          }
        }
        return {
          time: nextTime,
          conversation: null,
          document: null,
          modifiedAt: null,
          section: null,
          transition,
          below,
        };
      },
      dispose() {
        try { unsub?.(); } catch (_) {}
      },
    };
    return playlist;
  }

  function buildItemsPlaylist({ marksClient, entries, currentSubject, buildTurnSpec } = {}) {
    const capturedSubject = typeof currentSubject === 'string' ? currentSubject.trim() : '';
    if (!capturedSubject || typeof buildTurnSpec !== 'function') return null;
    const capturedEntries = Array.isArray(entries)
      ? entries.filter(isSpeakableStarredItem).map(it => ({ ...it }))
      : [];
    const curIdx = capturedEntries.findIndex(it => it.subject === capturedSubject);
    if (curIdx < 0) return null;
    const curEntry = capturedEntries[curIdx];

    const readingKeyOf = item => {
      if (!item) return null;
      try {
        const spec = buildTurnSpec(item, { sourceKind: 'starred', sessionId: item.session_id || null, playlist: null });
        if (!spec || !spec.backend || !spec.conversation || !spec.message) return null;
        return { backend: spec.backend, conversation: spec.conversation, message: spec.message, part: spec.part || 'text' };
      } catch (_) {
        return null;
      }
    };
    const selfKey = readingKeyOf(curEntry);

    return {
      kind: 'items',
      state() {
        const prev = curIdx > 0 ? capturedEntries[curIdx - 1] : null;
        const next = curIdx + 1 < capturedEntries.length ? capturedEntries[curIdx + 1] : null;
        return {
          position: curIdx + 1,
          count: capturedEntries.length,
          previous: !!prev,
          next: !!next,
          more: null,
          below: null,
          upcoming: next ? readingKeyOf(next) : null,
          labels: {
            previous: '◂ Previous',
            next: next ? 'Next ▸' : 'End of the list',
            markNext: null,
          },
        };
      },
      prepare() {
        const next = curIdx + 1 < capturedEntries.length ? capturedEntries[curIdx + 1] : null;
        if (!next) return null;
        return buildTurnSpec(next, { sourceKind: 'starred', sessionId: next.session_id || null, playlist: null });
      },
      async go({ direction = 'next', open } = {}) {
        const prev = direction === 'previous';
        const target = prev
          ? (curIdx > 0 ? capturedEntries[curIdx - 1] : null)
          : (curIdx + 1 < capturedEntries.length ? capturedEntries[curIdx + 1] : null);
        if (!target) return prev ? '' : 'End of the list';
        let loadedText = typeof target.text === 'string' && target.text.trim() ? target.text : '';
        let loadedBackend = null;
        if (!loadedText) {
          const noteId = target.subject.slice('turn:'.length);
          let res;
          if (typeof marksClient?.fetchNote === 'function') {
            res = await marksClient.fetchNote('turn', noteId);
          } else if (typeof marksClient?.fetchJson === 'function') {
            const encodedId = String(noteId).split('/').map(encodeURIComponent).join('/');
            res = await marksClient.fetchJson('/api/v2/notes/turn/' + encodedId + '?include_captured=1');
          } else {
            throw new Error('Starred note reader is unavailable.');
          }
          const body = res?.note?.captured_body?.text;
          if (typeof body !== 'string' || !body.trim()) {
            throw new Error('Read Aloud: saved text unavailable for this starred item.');
          }
          loadedText = body;
          const nb = res?.note?.meta?.backend || res?.note?.captured_body?.source?.backend;
          if (typeof nb === 'string' && nb.trim()) loadedBackend = nb.trim();
        }
        const targetItem = {
          ...target,
          text: loadedText,
          ...(!target.runtime && loadedBackend ? { runtime: loadedBackend } : {}),
        };
        const nextPlaylist = buildItemsPlaylist({
          marksClient,
          entries: capturedEntries,
          currentSubject: target.subject,
          buildTurnSpec,
        });
        const nextSpec = buildTurnSpec(targetItem, {
          sourceKind: 'starred',
          sessionId: target.session_id || null,
          playlist: nextPlaylist,
        });
        if (!nextSpec) throw new Error('Next starred reading could not be built.');
        if (typeof open === 'function') open(nextSpec, '');
        return '';
      },
      leadIn(next) {
        const other = next || {};
        const nextKey = other.native?.key || other;
        const same = !!selfKey
          && nextKey.backend === selfKey.backend
          && nextKey.conversation === selfKey.conversation
          && nextKey.message === selfKey.message
          && (nextKey.part || 'text') === (selfKey.part || 'text');
        const rawT = other.native?.time ?? other.time;
        const nextTime = typeof rawT === 'number' && Number.isFinite(rawT) ? rawT : null;
        let matched = same ? curEntry : null;
        if (!matched) {
          matched = capturedEntries.find(e => {
            const k = readingKeyOf(e);
            return k && k.backend === nextKey.backend && k.conversation === nextKey.conversation && k.message === nextKey.message;
          }) || null;
        }
        const convName = matched && typeof matched.session_name === 'string' && matched.session_name.trim()
          ? matched.session_name.trim()
          : (matched && typeof matched.session_id === 'string' && matched.session_id.trim() ? matched.session_id.trim() : null);
        return {
          time: nextTime,
          conversation: convName,
          document: null,
          modifiedAt: null,
          section: null,
          transition: same ? 'start' : 'next',
          below: null,
        };
      },
    };
  }
  // @beacon-close[
  //   id=opc-read-aloud@v2RoundsPlaylist,
  // ]

  // @beacon[
  //   id=opc-v2@mountV2Rounds,
  //   slice_labels=opc-v2,opc-v2-rounds,
  //   kind=ast,
  //   comment=Direct-mount unified V2 Rounds and Starred pane controller: mounts scoped .v2-rounds-mount with This conv vs All scopes, Manager-session vs Date sort, ★/📝/⚖️ Desk-turn filter + on-demand /api/v2/decisions/<id> disclosure (labelling retired Docket D-<n> rows historical), dynamically loaded shared OR/AND/NOT filter and chip gestures, page-local note folds with 6-line summary, All-scope unstar confirmation + dim-in-place, on-demand saved body expansion via GET /api/v2/notes/turn/<id>, Conversation-only read dots + Mark all read with 10 s inline Undo, header ▶ Play unread / ▶ Play and row 🔊 opening immutable per-reading playlist snapshots, and calm HTTP 503 degradation.,
  // ]
  function mountV2Rounds(hostEl, options = {}) {
    if (!hostEl) throw new Error('mountV2Rounds requires a host element');
    const doc = hostEl.ownerDocument || document;
    const win = doc.defaultView || globalThis;
    const M = globalThis.opcV2Marks;
    if (!M) throw new Error('v2-marks-client.js must load before v2-rounds-pane.js');

    const marksClient = options.marksClient || M.createMarksClient({ doc });
    const callbacks = options.callbacks || {};
    const pollIntervalMs = Number(options.pollIntervalMs) > 0 ? Number(options.pollIntervalMs) : 3000;

    const initialScope = (() => {
      if (options.defaultScope === 'all' || options.defaultScope === 'conversation') return options.defaultScope;
      try { return win.localStorage?.getItem('v2_rounds_scope') === 'all' ? 'all' : 'conversation'; }
      catch (_) { return 'conversation'; }
    })();
    const initialSort = (() => {
      try { return win.localStorage?.getItem('v2_rounds_sort') === 'date' ? 'date' : 'manager'; }
      catch (_) { return 'manager'; }
    })();

    const storedTags = loadStoredJson('v2_rounds_tags', []);
    let tagFilter = null;
    const state = {
      sessionId: options.sessionId ? M.extractId(options.sessionId) : null,
      scope: initialScope,
      sortMode: initialSort, // 'manager' | 'date' (used in All scope)
      filterStar: false,
      filterNote: false,
      filterDesk: false,
      search: '',
      notesCollapsedAll: false,
      noteFoldOverrides: new Map(), // subject -> boolean (true = collapsed)
      dimmedUnstarred: new Map(), // subject -> item snapshot kept dimmed in All scope until scope/filter changes
      expandedBodies: new Map(), // subject -> { loading, text, error }
      expandedDecisions: new Map(), // `${subject}:${rulingId}` -> { loading, data, error }
      visible: options.visible !== false,
      busy: false,
      data: null,
      revSig: null,
      renderDeferred: false,
      destroyed: false,
      undoTimer: null,
    };

    // Build scoped DOM.
    const root = doc.createElement('div');
    root.className = 'v2-mount v2-rounds-mount';

    const head = doc.createElement('div');
    head.className = 'v2-rounds-head';

    const row1 = doc.createElement('div');
    row1.className = 'v2-rounds-row';

    const scopeGroup = doc.createElement('div');
    scopeGroup.className = 'v2-rounds-scopes';
    scopeGroup.setAttribute('role', 'radiogroup');
    scopeGroup.setAttribute('aria-label', 'Rounds scope');
    const btnConv = doc.createElement('button');
    btnConv.type = 'button';
    btnConv.className = 'v2-scope-btn';
    btnConv.dataset.roundsScope = 'conversation';
    btnConv.setAttribute('role', 'radio');
    btnConv.textContent = 'This conv';
    btnConv.title = 'All prose rounds, stars, notes, and tags in the current conversation';
    const btnAll = doc.createElement('button');
    btnAll.type = 'button';
    btnAll.className = 'v2-scope-btn';
    btnAll.dataset.roundsScope = 'all';
    btnAll.setAttribute('role', 'radio');
    btnAll.textContent = 'All';
    btnAll.title = 'All starred, noted, and tagged turns across every conversation';
    scopeGroup.append(btnConv, btnAll);

    const toggles = doc.createElement('div');
    toggles.className = 'v2-rounds-toggles';
    toggles.setAttribute('role', 'group');
    toggles.setAttribute('aria-label', 'Filter rounds');

    const btnStar = doc.createElement('button');
    btnStar.type = 'button';
    btnStar.className = 'v2-mini';
    btnStar.textContent = '★';
    btnStar.title = 'Show starred items (combinable with 📝 and ⚖️)';
    btnStar.setAttribute('aria-pressed', 'false');

    const btnNote = doc.createElement('button');
    btnNote.type = 'button';
    btnNote.className = 'v2-mini';
    btnNote.textContent = '📝';
    btnNote.title = 'Show items with notes (combinable with ★ and ⚖️)';
    btnNote.setAttribute('aria-pressed', 'false');

    const btnDesk = doc.createElement('button');
    btnDesk.type = 'button';
    btnDesk.className = 'v2-mini';
    btnDesk.textContent = '⚖️';
    btnDesk.title = 'Show Desk-stamped turns (combinable with ★ and 📝)';
    btnDesk.setAttribute('aria-pressed', 'false');

    const btnCollapse = doc.createElement('button');
    btnCollapse.type = 'button';
    btnCollapse.className = 'v2-mini';
    btnCollapse.textContent = 'Collapse all';
    btnCollapse.title = 'Collapse or expand all notes on this page';
    btnCollapse.setAttribute('aria-pressed', 'false');

    const btnRefresh = doc.createElement('button');
    btnRefresh.type = 'button';
    btnRefresh.className = 'v2-mini';
    btnRefresh.textContent = '⟳';
    btnRefresh.title = 'Refresh rounds';

    toggles.append(btnStar, btnNote, btnDesk, btnCollapse, btnRefresh);
    row1.append(scopeGroup, toggles);

    const searchRow = doc.createElement('div');
    searchRow.className = 'v2-rounds-search-row';
    const searchInput = doc.createElement('input');
    searchInput.type = 'search';
    searchInput.spellcheck = false;
    searchInput.autocomplete = 'off';
    searchInput.placeholder = 'Filter rounds, notes, sessions, DR-…';
    searchInput.setAttribute('aria-label', 'Filter rounds and starred items');

    const sortSelect = doc.createElement('select');
    sortSelect.className = 'v2-rounds-sort';
    sortSelect.setAttribute('aria-label', 'Sort order in All scope');
    sortSelect.hidden = state.scope !== 'all';
    const optMgr = doc.createElement('option');
    optMgr.value = 'manager';
    optMgr.textContent = 'Manager session';
    const optDate = doc.createElement('option');
    optDate.value = 'date';
    optDate.textContent = 'Date · newest';
    sortSelect.append(optMgr, optDate);
    sortSelect.value = state.sortMode;
    searchRow.append(searchInput, sortSelect);

    const tagsBar = doc.createElement('div');
    tagsBar.className = 'v2-rounds-tags-bar';
    tagsBar.setAttribute('role', 'group');
    tagsBar.setAttribute('aria-label', 'Tag filter (click for OR; right-click or press and hold for AND or NOT)');
    tagsBar.hidden = true;

    const metaRow = doc.createElement('div');
    metaRow.className = 'v2-rounds-meta';
    const summaryEl = doc.createElement('span');
    summaryEl.className = 'v2-dim';
    const spacer = doc.createElement('span');
    spacer.className = 'v2-spacer';
    const undoHost = doc.createElement('span');
    undoHost.className = 'v2-undo-inline';
    undoHost.hidden = true;
    const btnPlay = doc.createElement('button');
    btnPlay.type = 'button';
    btnPlay.className = 'v2-mini v2-play-unread-btn';
    btnPlay.hidden = true;
    btnPlay.textContent = '▶ Play unread';
    btnPlay.title = 'Play the earliest unread reply aloud, then Next unread';
    const btnMarkAll = doc.createElement('button');
    btnMarkAll.type = 'button';
    btnMarkAll.className = 'v2-mini v2-mark-all-btn';
    btnMarkAll.hidden = true;
    btnMarkAll.textContent = '✓ Mark all read';
    btnMarkAll.title = 'Mark all unread assistant rounds in this conversation read';
    const btnLatest = doc.createElement('button');
    btnLatest.type = 'button';
    btnLatest.className = 'v2-mini';
    btnLatest.textContent = '↓ Latest';
    btnLatest.title = 'Jump to latest turn';
    metaRow.append(summaryEl, spacer, undoHost, btnPlay, btnMarkAll, btnLatest);
    let lastSpeakableAll = [];

    head.append(row1, searchRow, tagsBar, metaRow);

    const banner = doc.createElement('div');
    banner.className = 'v2-rounds-banner';
    banner.setAttribute('role', 'status');
    banner.hidden = true;

    const scrollEl = doc.createElement('div');
    scrollEl.className = 'v2-rounds-scroll';
    const listEl = doc.createElement('div');
    listEl.className = 'v2-rounds-list';
    scrollEl.append(listEl);

    root.append(head, banner, scrollEl);
    hostEl.replaceChildren(root);

    // --------------------------------------------------------- Helpers
    function setBanner(text) {
      banner.textContent = text || '';
      banner.hidden = !text;
    }

    function clearDimmedUnstarred() {
      state.dimmedUnstarred.clear();
    }

    function clearUndoOffer() {
      if (state.undoTimer) {
        win.clearTimeout(state.undoTimer);
        state.undoTimer = null;
      }
      undoHost.hidden = true;
      undoHost.replaceChildren();
    }

    function showUndoOffer(label, onUndo) {
      clearUndoOffer();
      const txt = doc.createElement('span');
      txt.textContent = label;
      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = 'v2-mini';
      btn.textContent = 'Undo';
      btn.onclick = async e => {
        e.stopPropagation();
        clearUndoOffer();
        try { await onUndo(); } catch (err) { setBanner('Undo failed: ' + err.message); }
      };
      undoHost.append(txt, btn);
      undoHost.hidden = false;
      state.undoTimer = win.setTimeout(() => clearUndoOffer(), UNDO_MS);
    }

    function isNoteCollapsed(subject) {
      if (subject && state.noteFoldOverrides.has(subject)) {
        return !!state.noteFoldOverrides.get(subject);
      }
      return !!state.notesCollapsedAll;
    }

    function saveTagSel() {
      saveStoredJson('v2_rounds_tags', [...tagFilter.selection]);
    }

    function pruneDeletedTagSel() {
      if (tagFilter.prune(marksClient.getTagDefsMap())) saveTagSel();
    }

    function tagFilterChanged() {
      clearDimmedUnstarred();
      saveTagSel();
      render({ forceDom: true });
    }

    function renderTagBar(poolItems) {
      pruneDeletedTagSel();
      const defs = marksClient.getTagDefs();
      const defsMap = marksClient.getTagDefsMap();
      if (!defs.length) {
        tagsBar.hidden = true;
        tagsBar.replaceChildren();
        return;
      }
      tagsBar.hidden = false;
      const counts = new Map();
      let untagged = 0;
      for (const it of poolItems) {
        let any = false;
        for (const tid of (it.tags || [])) {
          if (defsMap.has(tid)) {
            any = true;
            counts.set(tid, (counts.get(tid) || 0) + 1);
          }
        }
        if (!any) untagged += 1;
      }
      const frag = doc.createDocumentFragment();
      const mkChip = (id, label, color, count, baseTitle) => {
        const btn = doc.createElement('button');
        btn.type = 'button';
        const mode = tagFilter.modeOf(id), excluded = mode === 'not', required = mode === 'and';
        const active = id === '' ? tagFilter.selection.size === 0 : !!mode;
        btn.className = `v2-tag-chip${color ? ' v2-tag-' + color : ''}`;
        btn.dataset.tag = id;
        btn.dataset.excluded = String(excluded);
        btn.dataset.required = String(required);
        btn.setAttribute('aria-pressed', excluded ? 'mixed' : String(active));
        btn.textContent = (excluded ? '− NOT ' : required ? '+ AND ' : '') + label + (count !== '' ? ` · ${count}` : '');
        btn.setAttribute('aria-label', (excluded ? 'NOT ' : required ? 'AND ' : '') + label + (count !== '' ? ` · ${count}` : ''));
        btn.title = excluded
          ? `NOT "${label}": hiding all items with this tag. Click to make it OR; choose NOT again to clear.`
          : required ? `AND "${label}": required alongside every other AND tag. Click to make it OR; choose AND again to clear.`
          : baseTitle + (id && id !== UNTAGGED_KEY ? ' · Right-click or press and hold for + AND or − NOT.' : '');
        tagFilter.wire(btn, id, {name: () => label, changed: tagFilterChanged});
        frag.append(btn);
      };
      mkChip('', 'All', '', '', 'Show items with any tags');
      mkChip(UNTAGGED_KEY, 'Untagged', 'gray', untagged, 'Show only untagged items');
      for (const def of defs) {
        mkChip(def.tag_id, def.name, def.color || 'gray', counts.get(def.tag_id) || 0, `Include "${def.name}" (multi-select OR)`);
      }
      tagsBar.replaceChildren(frag);
    }

    function hasActiveSelectionInList() {
      if (!doc || typeof doc.getSelection !== 'function') return false;
      const sel = doc.getSelection();
      if (!sel || sel.isCollapsed) return false;
      try {
        return (sel.anchorNode && listEl.contains(sel.anchorNode)) || (sel.focusNode && listEl.contains(sel.focusNode));
      } catch (_) {
        return false;
      }
    }

    function hasOpenInlineEditorInList() {
      return !!listEl.querySelector?.('.v2-round-note-editor');
    }

    function liveTagsForSubject(subject, sessionId) {
      if (!subject) return [];
      const liveItem = (state.data && Array.isArray(state.data.items))
        ? state.data.items.find(x => x && x.subject === subject)
        : null;
      if (liveItem && Array.isArray(liveItem.tags)) return liveItem.tags;
      const tm = sessionId ? marksClient.getTurnMarks(sessionId)?.[subject] : null;
      return (tm && Array.isArray(tm.tags)) ? tm.tags : [];
    }

    function openInlineNoteEditor(card, item) {
      M.openInlineNoteEditor({
        doc,
        containerEl: card,
        marksClient,
        subject: item.subject,
        existingNote: item.note || '',
        onError: (err, label) => setBanner(`Note ${label === 'delete' ? 'delete' : 'save'} failed: ${err.message}`),
        onNotice: msg => setBanner(msg),
        onClose: () => {
          if (state.renderDeferred) render();
        },
      });
    }

    async function toggleDecisionDisclosure(subject, rulingId) {
      const key = `${subject || ''}:${rulingId}`;
      if (state.expandedDecisions.has(key)) {
        state.expandedDecisions.delete(key);
        render({ forceDom: true });
        return;
      }
      state.expandedDecisions.set(key, { loading: true, data: null, error: null });
      render({ forceDom: true });
      try {
        const data = await marksClient.fetchDecision(rulingId);
        if (!state.expandedDecisions.has(key)) return;
        state.expandedDecisions.set(key, { loading: false, data, error: null });
        if (typeof callbacks.onOpenDecision === 'function') {
          callbacks.onOpenDecision(rulingId, data);
        }
        render({ forceDom: true });
      } catch (err) {
        if (!state.expandedDecisions.has(key)) return;
        state.expandedDecisions.set(key, { loading: false, data: null, error: err?.message || String(err) });
        render({ forceDom: true });
      }
    }

    async function toggleSavedBody(item) {
      const subj = item.subject;
      if (!subj || !subj.startsWith('turn:')) return;
      if (state.expandedBodies.has(subj)) {
        state.expandedBodies.delete(subj);
        render({ forceDom: true });
        return;
      }
      state.expandedBodies.set(subj, { loading: true, text: '', error: null });
      render({ forceDom: true });
      try {
        const noteId = subj.slice('turn:'.length);
        const res = await marksClient.fetchNote('turn', noteId);
        if (!state.expandedBodies.has(subj)) return;
        const noteObj = res.note || {};
        const capBody = noteObj.captured_body;
        const fullText = (capBody && typeof capBody.text === 'string' && capBody.text)
          || (typeof noteObj.captured === 'string' && noteObj.captured)
          || [item.excerpt || '', item.excerpt_tail || ''].filter(Boolean).join('\n');
        state.expandedBodies.set(subj, { loading: false, text: fullText, error: null });
        render({ forceDom: true });
      } catch (err) {
        if (!state.expandedBodies.has(subj)) return;
        state.expandedBodies.set(subj, { loading: false, text: '', error: err?.message || String(err) });
        render({ forceDom: true });
      }
    }

    function confirmAllScopeUnstar(item) {
      if (state.scope !== 'all') return true;
      if (typeof win.confirm !== 'function') return true;
      const who = item.session_name || item.session_id || 'this conversation';
      const when = item.ts ? new Date(item.ts).toLocaleString() : '';
      const excerpt = String(item.excerpt || '').replace(/\s+/g, ' ').trim();
      return win.confirm(
        'Remove this star?\n\n' +
        who + (when ? ' · ' + when : '') +
        (excerpt ? '\n“' + (excerpt.length > 90 ? excerpt.slice(0, 89) + '…' : excerpt) + '”' : '') +
        '\n\nIt stays here, dimmed, until you change scope or filters: ☆ Star again restores it.'
      );
    }

    function buildDecisionDisclosure(rec) {
      const box = doc.createElement('div');
      box.className = 'v2-desk-disclosure';
      if (rec.loading) {
        box.textContent = 'Loading ruling from Room…';
        return box;
      }
      if (rec.error) {
        box.textContent = 'Ruling lookup failed: ' + rec.error;
        return box;
      }
      const d = rec.data || {};
      if (!d.available) {
        box.textContent = d.error || 'Decision data unavailable from Room.';
        return box;
      }
      const ruling = (Array.isArray(d.rulings) && d.rulings.find(r => r && r.id === d.id)) || (d.rulings && d.rulings[0]) || null;
      const dec = d.decision || null;
      const dhead = doc.createElement('div');
      dhead.className = 'v2-desk-disc-head';
      const idEl = doc.createElement('strong');
      idEl.textContent = [d.id, dec && dec.id !== d.id ? dec.id : null].filter(Boolean).join(' · ');
      dhead.append(idEl);
      const isHistoricalDocket = Boolean(d.historical || /^D-\d+$/i.test(String(d.id || '')));
      for (const chipText of [
        isHistoricalDocket ? 'historical (Docket retired at C7)' : null,
        ruling?.outcome,
        ruling?.state || dec?.state,
        ruling?.item?.program || dec?.program,
        d.card_open ? 'card open' : null,
        d.resume_owed ? 'resume owed' : null,
      ].filter(Boolean)) {
        const ch = doc.createElement('span');
        ch.className = 'v2-meta-chip';
        ch.textContent = String(chipText);
        dhead.append(ch);
      }
      box.append(dhead);

      const titleText = ruling?.title || ruling?.question || '';
      if (titleText) {
        const t = doc.createElement('div');
        t.style.fontWeight = '650';
        t.textContent = titleText;
        box.append(t);
      }
      const bodyText = ruling?.ruling || ruling?.recommend || (d.effective && d.effective.body) || '';
      if (bodyText) {
        const b = doc.createElement('div');
        b.className = 'v2-desk-disc-body';
        b.textContent = bodyText.length > 1000 ? bodyText.slice(0, 999) + '…' : bodyText;
        box.append(b);
      }
      return box;
    }

    function render({ forceDom = false } = {}) {
      if (!tagFilter || state.destroyed) return;
      btnConv.classList.toggle('active', state.scope === 'conversation');
      btnConv.setAttribute('aria-checked', String(state.scope === 'conversation'));
      btnAll.classList.toggle('active', state.scope === 'all');
      btnAll.setAttribute('aria-checked', String(state.scope === 'all'));
      sortSelect.hidden = state.scope !== 'all';

      btnStar.setAttribute('aria-pressed', String(state.filterStar));
      btnNote.setAttribute('aria-pressed', String(state.filterNote));
      btnDesk.setAttribute('aria-pressed', String(state.filterDesk));
      btnCollapse.setAttribute('aria-pressed', String(state.notesCollapsedAll));
      btnCollapse.textContent = state.notesCollapsedAll ? 'Expand all' : 'Collapse all';

      const data = state.data;
      let rawItems = (data && Array.isArray(data.items)) ? [...data.items] : [];

      // Keep dimmed unstarred items visible in place in All scope until scope/filter changes for one-tap restore.
      if (state.scope === 'all' && state.dimmedUnstarred.size > 0) {
        const present = new Set(rawItems.map(it => it.subject));
        for (const [subj, snap] of state.dimmedUnstarred.entries()) {
          if (!present.has(subj)) {
            rawItems.push({ ...snap, starred: false, _dimmed: true });
          } else {
            const idx = rawItems.findIndex(it => it.subject === subj);
            if (idx >= 0 && !rawItems[idx].starred) {
              rawItems[idx] = { ...rawItems[idx], _dimmed: true };
            } else if (idx >= 0 && rawItems[idx].starred) {
              state.dimmedUnstarred.delete(subj);
            }
          }
        }
      }

      const filterKinds = state.filterStar || state.filterNote || state.filterDesk;
      const q = (state.search || '').trim().toLowerCase();

      const pool = rawItems.filter(it => {
        const dEntries = deskEntriesFor(it);
        it._deskEntries = dEntries;
        if (filterKinds) {
          const hitStar = state.filterStar && (!!it.starred || !!it._dimmed);
          const hitNote = state.filterNote && !!(it.note && it.note.trim());
          const hitDesk = state.filterDesk && dEntries.length > 0;
          const keepUnread = state.scope === 'conversation' && it.read === false;
          if (!hitStar && !hitNote && !hitDesk && !keepUnread) return false;
        }
        if (q) {
          const dHay = dEntries.map(e => `${e.id} ${e.title} ${e.program}`).join(' ');
          const hay = `${it.session_name || ''} ${it.excerpt || ''} ${it.excerpt_tail || ''} ${it.note || ''} ${it.program || ''} ${dHay}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      renderTagBar(pool);
      let items = pool.filter(it => tagFilter.matches(it.tags));
      if (state.scope === 'all') {
        items = sortAllItems(items, state.sortMode);
      }

      const unreadCount = state.scope === 'conversation' ? Number((data && data.unread_count) || 0) : 0;
      const speakableAll = state.scope === 'all' ? items.filter(isSpeakableStarredItem) : [];
      lastSpeakableAll = speakableAll;
      const hasUnreadRound = state.scope === 'conversation' && rawItems.some(it => isManagerRoundItem(it) && it.read === false);
      if (typeof callbacks.onReadAloud === 'function') {
        if (state.scope === 'conversation') {
          btnPlay.textContent = '▶ Play unread';
          btnPlay.title = 'Play the earliest unread reply aloud, then Next unread';
          btnPlay.hidden = !(unreadCount > 0 && hasUnreadRound);
        } else {
          btnPlay.textContent = '▶ Play';
          btnPlay.title = 'Play the visible starred items aloud in order';
          btnPlay.hidden = speakableAll.length === 0;
        }
      } else {
        btnPlay.hidden = true;
      }
      btnMarkAll.hidden = !(state.scope === 'conversation' && unreadCount > 0);
      const parts = [`${items.length}${items.length !== rawItems.length ? '/' + rawItems.length : ''} items`];
      if (state.scope === 'conversation' && unreadCount > 0) parts.push(`${unreadCount} unread`);
      summaryEl.textContent = parts.join(' · ');

      // Never wipe an open inline note editor or active user text selection on a background 3 s poll.
      if (!forceDom && (hasOpenInlineEditorInList() || hasActiveSelectionInList())) {
        state.renderDeferred = true;
        return;
      }
      state.renderDeferred = false;

      const frag = doc.createDocumentFragment();
      let lastGroupSid = null;
      const tagDefsMap = marksClient.getTagDefsMap();
      const convSnapshot = state.scope === 'conversation' ? rawItems.map(x => ({ ...x })) : null;
      const starredSnapshot = state.scope === 'all' ? speakableAll.map(x => ({ ...x })) : null;

      for (const it of items) {
        if (state.scope === 'all' && state.sortMode === 'manager' && it.session_id !== lastGroupSid) {
          lastGroupSid = it.session_id;
          const ghead = doc.createElement('div');
          ghead.className = 'v2-round-group-head';
          ghead.append(M.runtimeBadge(doc, it.runtime));
          const gname = doc.createElement('span');
          gname.textContent = it.session_name || it.session_id;
          ghead.append(gname);
          frag.append(ghead);
        }

        const dEntries = it._deskEntries || deskEntriesFor(it);
        const card = doc.createElement('article');
        card.className = `v2-round-card v2-round-card-${it.role === 'user' ? 'user' : 'assistant'}` + (dEntries.length ? ' v2-round-desk' : '');
        if (it.subject) card.dataset.subject = it.subject;
        if (state.scope === 'conversation' && it.read === false) card.dataset.unread = 'true';
        if (it._dimmed) card.dataset.dimmed = 'true';

        const chead = doc.createElement('div');
        chead.className = 'v2-round-card-head';

        // Strict predicate: read dots ONLY in This conversation on Manager assistant prose rounds.
        if (state.scope === 'conversation' && typeof it.read === 'boolean' && it.subject) {
          const rbtn = doc.createElement('button');
          rbtn.type = 'button';
          rbtn.className = 'v2-read-btn';
          rbtn.dataset.read = String(it.read);
          rbtn.textContent = it.read ? '○' : '●';
          rbtn.title = it.read ? 'Read — click to mark unread' : 'Unread — click to mark read';
          rbtn.onclick = async e => {
            e.stopPropagation();
            try { await marksClient.postMark({ subject: it.subject, kind: 'read', action: 'set', value: !it.read }); }
            catch (err) { setBanner('Read mark failed: ' + err.message); }
          };
          chead.append(rbtn);
        }

        const roleSpan = doc.createElement('span');
        roleSpan.className = 'v2-role';
        roleSpan.textContent = dEntries.length ? '⚖️ Desk' : (it.role === 'user' ? 'You' : 'Assistant');
        chead.append(roleSpan);

        if (state.scope === 'all' && state.sortMode === 'date') {
          chead.append(M.runtimeBadge(doc, it.runtime));
          const sname = doc.createElement('span');
          sname.className = 'v2-round-sess';
          sname.textContent = it.session_name || it.session_id;
          sname.title = `${it.session_name || it.session_id}\n${it.session_id}`;
          chead.append(sname);
        }

        if (it.ts) {
          const clk = doc.createElement('span');
          clk.textContent = state.scope === 'all' ? M.fmtRelTime(it.ts) : M.fmtClock(it.ts);
          clk.title = new Date(it.ts).toLocaleString();
          chead.append(clk);
        }

        if (it.subject) {
          const acts = doc.createElement('span');
          acts.className = 'v2-round-actions';

          if (state.scope === 'all') {
            const wbtn = doc.createElement('button');
            wbtn.type = 'button';
            wbtn.className = 'v2-mark-btn' + (state.expandedBodies.has(it.subject) ? ' active' : '');
            wbtn.textContent = '⤢';
            wbtn.title = 'Expand saved turn body (Room.note include_captured)';
            wbtn.onclick = e => {
              e.stopPropagation();
              void toggleSavedBody(it);
            };
            acts.append(wbtn);
          }

          if (typeof callbacks.onReadAloud === 'function' && (state.scope !== 'all' || isSpeakableStarredItem(it))) {
            const capturedSid = state.scope === 'all' ? (it.session_id || null) : (state.sessionId || it.session_id || null);
            const rowReadAloudOpts = {
              sourceKind: state.scope === 'all' ? 'starred' : 'conversation',
              sessionId: capturedSid,
              playlistSpec: state.scope === 'all'
                ? { kind: 'items', entries: starredSnapshot, currentSubject: it.subject }
                : (isManagerRoundItem(it)
                  ? { kind: 'rounds', sessionId: capturedSid, currentSubject: it.subject, initialItems: convSnapshot }
                  : null),
            };
            const abtn = doc.createElement('button');
            abtn.type = 'button';
            abtn.className = 'v2-mark-btn';
            abtn.textContent = '🔊';
            abtn.title = 'Read aloud';
            abtn.onclick = e => {
              e.stopPropagation();
              callbacks.onReadAloud(it, rowReadAloudOpts);
            };
            acts.append(abtn);
          }

          const sbtn = doc.createElement('button');
          sbtn.type = 'button';
          sbtn.className = 'v2-mark-btn' + (it.starred ? ' active v2-star-on' : '');
          sbtn.textContent = it.starred ? '★' : '☆';
          sbtn.title = it.starred ? 'Unstar turn' : (it._dimmed ? 'Restore star' : 'Star turn');
          sbtn.onclick = async e => {
            e.stopPropagation();
            if (it.starred && state.scope === 'all') {
              if (!confirmAllScopeUnstar(it)) return;
              state.dimmedUnstarred.set(it.subject, { ...it, starred: false });
            } else if (!it.starred && it._dimmed) {
              state.dimmedUnstarred.delete(it.subject);
            }
            try {
              await marksClient.postMark({ subject: it.subject, kind: 'star', action: it.starred ? 'clear' : 'set' });
            } catch (err) {
              state.dimmedUnstarred.delete(it.subject);
              setBanner('Star update failed: ' + err.message);
            }
          };

          const nbtn = doc.createElement('button');
          nbtn.type = 'button';
          nbtn.className = 'v2-mark-btn' + (it.note && it.note.trim() ? ' active' : '');
          nbtn.textContent = '📝';
          nbtn.title = it.note && it.note.trim() ? 'Edit note' : 'Add note';
          nbtn.onclick = e => {
            e.stopPropagation();
            if (typeof callbacks.onEditNote === 'function') {
              callbacks.onEditNote(it);
            } else {
              openInlineNoteEditor(card, it);
            }
          };

          const tbtn = doc.createElement('button');
          tbtn.type = 'button';
          tbtn.className = 'v2-mark-btn' + ((it.tags && it.tags.length) ? ' active' : '');
          tbtn.textContent = '🏷';
          tbtn.title = 'Tag turn';
          tbtn.onclick = e => {
            e.stopPropagation();
            marksClient.openTagPopover(tbtn, it.subject, 'Turn tags', {
              getTags: () => liveTagsForSubject(it.subject, it.session_id),
              capture: { role: it.role, text: it.excerpt || '', ts: it.ts, seq: it.seq },
              onError: err => setBanner('Tag write failed: ' + err.message),
            });
          };

          acts.append(sbtn, nbtn, tbtn);
          chead.append(acts);
        }

        card.append(chead);

        // Desk-stamped turn chips (DR-… / historical D-… clickable for on-demand /api/v2/decisions/<id> + View ↗).
        if (dEntries.length) {
          const chips = doc.createElement('div');
          chips.className = 'v2-desk-chips';
          for (const entry of dEntries) {
            const drow = doc.createElement('div');
            drow.className = 'v2-desk-chip-row';
            const chipBtn = doc.createElement('button');
            chipBtn.type = 'button';
            chipBtn.className = 'v2-desk-chip-btn';
            const hand = entry.outcome === 'to-dan' && entry.state === 'active';
            chipBtn.textContent = (hand ? '✋ ' : 'ℹ️ ') + entry.id;
            chipBtn.title = `Inspect live Room ruling ${entry.id}`;
            chipBtn.onclick = e => {
              e.stopPropagation();
              void toggleDecisionDisclosure(it.subject, entry.id);
            };
            const dtitle = doc.createElement('span');
            dtitle.className = 'v2-desk-chip-title';
            dtitle.textContent = entry.title || entry.id;
            drow.append(chipBtn, dtitle);
            if (entry.program) {
              const pr = doc.createElement('span');
              pr.className = 'v2-meta-chip';
              pr.textContent = entry.program;
              drow.append(pr);
            }
            if (typeof callbacks.onOpenView === 'function') {
              const viewBtn = doc.createElement('button');
              viewBtn.type = 'button';
              viewBtn.className = 'v2-desk-view-link';
              viewBtn.textContent = 'View ↗';
              viewBtn.title = `Open ${entry.id} in View`;
              viewBtn.onclick = e => {
                e.stopPropagation();
                callbacks.onOpenView(entry.id, { from: 'rounds' });
              };
              drow.append(viewBtn);
            }
            chips.append(drow);

            const discKey = `${it.subject || ''}:${entry.id}`;
            if (state.expandedDecisions.has(discKey)) {
              chips.append(buildDecisionDisclosure(state.expandedDecisions.get(discKey)));
            }
          }
          card.append(chips);
        }

        const bodyBtn = doc.createElement('button');
        bodyBtn.type = 'button';
        bodyBtn.className = 'v2-round-body';
        bodyBtn.setAttribute('data-opc-no-handles', '');
        bodyBtn.title = state.scope === 'all' ? `Jump to ${it.session_name || it.session_id}` : 'Jump to this turn';
        bodyBtn.textContent = it.excerpt || (it.note ? '(noted turn)' : '(empty turn)');
        if (it.excerpt_tail) {
          const tail = doc.createElement('span');
          tail.className = 'v2-round-tail';
          tail.textContent = '… ' + it.excerpt_tail;
          bodyBtn.append(tail);
        }
        bodyBtn.onclick = () => {
          if (state.scope === 'all' && it.session_id !== state.sessionId) {
            callbacks.onSelectSession?.(it.session_id);
          }
          callbacks.onJumpTurn?.({ sessionId: it.session_id, subject: it.subject || null, seq: typeof it.seq === 'number' ? it.seq : null });
          callbacks.onAfterJump?.(it);
        };
        card.append(bodyBtn);

        // On-demand expanded saved body (All scope).
        if (it.subject && state.expandedBodies.has(it.subject)) {
          const sb = state.expandedBodies.get(it.subject);
          const sbox = doc.createElement('div');
          sbox.className = 'v2-round-saved-body v2-prose';
          if (sb.loading) sbox.textContent = 'Loading saved turn body from Room…';
          else if (sb.error) sbox.textContent = 'Saved body unavailable: ' + sb.error;
          else sbox.innerHTML = renderMd(sb.text || '(empty)');
          card.append(sbox);
        }

        if (it.tags && it.tags.length) {
          const pills = doc.createElement('div');
          pills.className = 'v2-tags-inline';
          M.renderTagPills(doc, pills, it.tags, tagDefsMap);
          card.append(pills);
        }

        if (it.note && it.note.trim()) {
          const collapsed = isNoteCollapsed(it.subject);
          const nbox = doc.createElement('div');
          nbox.className = 'v2-round-note';
          const nhead = doc.createElement('button');
          nhead.type = 'button';
          nhead.className = 'v2-round-note-head';
          nhead.setAttribute('aria-expanded', String(!collapsed));
          const arrow = doc.createElement('span');
          arrow.textContent = collapsed ? '▸ 📝 Note' : '▾ 📝 Note';
          nhead.append(arrow);

          const nsum = doc.createElement('div');
          nsum.className = 'v2-round-note-summary';
          nsum.hidden = !collapsed;
          nsum.textContent = M.noteSummary(it.note);

          const nbody = doc.createElement('div');
          nbody.className = 'v2-round-note-body v2-prose';
          nbody.hidden = collapsed;
          nbody.innerHTML = renderMd(M.stripNoteHeader(it.note));

          const toggleFold = e => {
            e.stopPropagation();
            const nextCollapsed = !isNoteCollapsed(it.subject);
            state.noteFoldOverrides.set(it.subject, nextCollapsed);
            nhead.setAttribute('aria-expanded', String(!nextCollapsed));
            arrow.textContent = nextCollapsed ? '▸ 📝 Note' : '▾ 📝 Note';
            nsum.hidden = !nextCollapsed;
            nbody.hidden = nextCollapsed;
          };
          nhead.onclick = toggleFold;
          nsum.onclick = toggleFold;
          nbody.ondblclick = e => {
            if (doc.getSelection?.()?.isCollapsed === false) return;
            toggleFold(e);
          };

          nbox.append(nhead, nsum, nbody);
          card.append(nbox);
        }

        frag.append(card);
      }

      if (!items.length) {
        const empty = doc.createElement('div');
        empty.className = 'v2-dim';
        empty.style.padding = '8px 4px';
        empty.textContent = state.scope === 'conversation'
          ? (state.sessionId ? 'No matching rounds in this conversation.' : 'Select a conversation to see its rounds, or switch to All.')
          : 'No matching starred, noted, or tagged turns.';
        frag.append(empty);
      }
      listEl.replaceChildren(frag);
    }

    async function poll(force = false) {
      if (state.destroyed) return;
      if (!force && (doc.hidden || !state.visible || state.busy)) return;
      state.busy = true;
      try {
        const data = await marksClient.fetchRounds(state.scope, state.sessionId);
        if (state.destroyed) return;
        setBanner('');
        const readDigest = (data.items || [])
          .map(it => (it.read === true ? '1' : it.read === false ? '0' : '.'))
          .join('');
        const sig = `${data.scope}:${data.session_id || ''}:${data.rev}:${data.unread_count}:${(data.items || []).length}:${readDigest}`;
        if (force || sig !== state.revSig) {
          state.revSig = sig;
          state.data = data;
          render();
          marksClient.refreshTagPopover();
        }
      } catch (err) {
        if (state.destroyed) return;
        if (err && err.unavailable) {
          setBanner(M.UNAVAIL_MSG);
        } else {
          setBanner('Rounds read error: ' + (err?.message || String(err)));
        }
      } finally {
        state.busy = false;
      }
    }

    // Wire controls.
    const setScope = next => {
      const clean = next === 'all' ? 'all' : 'conversation';
      if (state.scope === clean) return;
      state.scope = clean;
      try { win.localStorage?.setItem('v2_rounds_scope', clean); } catch (_) {}
      clearDimmedUnstarred();
      clearUndoOffer();
      state.revSig = null;
      void poll(true);
    };
    btnConv.onclick = () => setScope('conversation');
    btnAll.onclick = () => setScope('all');
    sortSelect.onchange = () => {
      state.sortMode = sortSelect.value === 'date' ? 'date' : 'manager';
      try { win.localStorage?.setItem('v2_rounds_sort', state.sortMode); } catch (_) {}
      render({ forceDom: true });
    };
    btnStar.onclick = () => { state.filterStar = !state.filterStar; clearDimmedUnstarred(); render({ forceDom: true }); };
    btnNote.onclick = () => { state.filterNote = !state.filterNote; clearDimmedUnstarred(); render({ forceDom: true }); };
    btnDesk.onclick = () => { state.filterDesk = !state.filterDesk; clearDimmedUnstarred(); render({ forceDom: true }); };
    btnCollapse.onclick = () => {
      state.notesCollapsedAll = !state.notesCollapsedAll;
      state.noteFoldOverrides.clear();
      render({ forceDom: true });
    };
    btnRefresh.onclick = () => void poll(true);
    searchInput.addEventListener('input', () => { state.search = searchInput.value; clearDimmedUnstarred(); render({ forceDom: true }); });

    btnPlay.onclick = () => {
      if (typeof callbacks.onReadAloud !== 'function') return;
      if (state.scope === 'conversation') {
        const convItems = (state.data && Array.isArray(state.data.items))
          ? state.data.items.map(x => ({ ...x }))
          : [];
        const firstUnread = convItems.find(it => isManagerRoundItem(it) && it.read === false);
        if (!firstUnread) return;
        const sid = state.sessionId || firstUnread.session_id || null;
        callbacks.onReadAloud(firstUnread, {
          sourceKind: 'conversation',
          sessionId: sid,
          playlistSpec: {
            kind: 'rounds',
            sessionId: sid,
            currentSubject: firstUnread.subject,
            initialItems: convItems,
          },
        });
      } else {
        const entries = lastSpeakableAll.map(x => ({ ...x }));
        if (!entries.length) return;
        callbacks.onReadAloud(entries[0], {
          sourceKind: 'starred',
          sessionId: entries[0].session_id || null,
          playlistSpec: {
            kind: 'items',
            entries,
            currentSubject: entries[0].subject,
          },
        });
      }
    };

    btnMarkAll.onclick = async () => {
      if (!state.sessionId || !state.data) return;
      const items = {};
      const restore = {};
      const tm = marksClient.getTurnMarks(state.sessionId);
      for (const it of (state.data.items || [])) {
        if (it.read === false && it.subject) {
          items[it.subject] = true;
          const prevExplicit = tm[it.subject]?.read;
          restore[it.subject] = typeof prevExplicit === 'boolean' ? prevExplicit : null;
        }
      }
      const count = Object.keys(items).length;
      if (!count) return;
      const sidSnap = state.sessionId;
      try {
        await marksClient.postMark({ action: 'batch_read', session: sidSnap, items });
        showUndoOffer(`Marked ${count} read`, async () => {
          await marksClient.postMark({ action: 'batch_read', session: sidSnap, items: restore });
        });
      } catch (err) {
        setBanner('Mark all read failed: ' + err.message);
      }
    };

    btnLatest.onclick = () => {
      callbacks.onJumpLatest?.({ sessionId: state.sessionId });
    };

    const applySessionTurnsSnapshot = (sid, turns) => {
      if (!turns || !state.data || !Array.isArray(state.data.items)) return;
      const prefix = sid ? `turn:${sid}@` : null;
      for (const it of state.data.items) {
        if (!it || !it.subject) continue;
        if (turns[it.subject]) {
          it.tags = [...(turns[it.subject].tags || [])];
          it.starred = !!turns[it.subject].starred;
        } else if (sid && (it.session_id === sid || (prefix && it.subject.startsWith(prefix)))) {
          it.tags = [];
          it.starred = false;
        }
      }
    };

    const unsubMarks = marksClient.subscribe(ev => {
      if (state.destroyed) return;
      if (ev.type === 'availability') {
        if (ev.unavailable) setBanner(ev.message || M.UNAVAIL_MSG);
        else setBanner('');
      } else if (ev.type === 'session_marks' && ev.data?.turns) {
        applySessionTurnsSnapshot(ev.sessionId || ev.data.session_id || null, ev.data.turns);
        marksClient.refreshTagPopover();
      } else if (ev.type === 'marks') {
        if (ev.result?.session_marks?.turns) {
          applySessionTurnsSnapshot(
            ev.result.session_marks.session_id || ev.sessionId || null,
            ev.result.session_marks.turns,
          );
          marksClient.refreshTagPopover();
        }
        void poll(true);
      }
    });

    const onSelectionChange = () => {
      if (state.destroyed || !state.renderDeferred) return;
      if (!hasActiveSelectionInList() && !hasOpenInlineEditorInList()) {
        render();
      }
    };
    doc.addEventListener('selectionchange', onSelectionChange);

    const onVisChange = () => {
      if (!doc.hidden && state.visible && !state.destroyed) void poll(true);
    };
    doc.addEventListener('visibilitychange', onVisChange);

    const timer = win.setInterval(() => {
      if (!state.destroyed && state.visible && !doc.hidden) void poll(false);
    }, pollIntervalMs);

    filterReady.then(({createTagFilter}) => {
      if (state.destroyed) return;
      tagFilter = createTagFilter(Array.isArray(storedTags) ? storedTags : [], {untagged: UNTAGGED_KEY});
      if (state.data) render({ forceDom: true });
    }).catch(error => { if (!state.destroyed) setBanner('Tag filter could not load: ' + error.message); });
    if (state.visible) void poll(true);

    return {
      root,
      listEl,
      setSession(rawId) {
        const canonical = rawId ? M.extractId(rawId) : null;
        if (canonical === state.sessionId) return;
        state.sessionId = canonical;
        clearUndoOffer();
        if (state.scope === 'conversation') {
          state.revSig = null;
          if (state.visible) void poll(true);
        }
      },
      setScope,
      setVisible(vis) {
        state.visible = !!vis;
        if (state.visible && !state.destroyed) void poll(true);
      },
      refresh: (force = true) => poll(force),
      getState: () => ({
        scope: state.scope,
        sessionId: state.sessionId,
        filterDesk: state.filterDesk,
        itemCount: (state.data && state.data.items) ? state.data.items.length : 0,
      }),
      destroy() {
        state.destroyed = true;
        tagFilter?.dispose();
        clearUndoOffer();
        win.clearInterval(timer);
        unsubMarks();
        doc.removeEventListener('selectionchange', onSelectionChange);
        doc.removeEventListener('visibilitychange', onVisChange);
        root.remove();
      },
    };
  }

  globalThis.opcV2Rounds = Object.freeze({
    mountV2Rounds,
    deskEntriesFor,
    sortAllItems,
    buildRoundsPlaylist,
    buildItemsPlaylist,
  });
})();
