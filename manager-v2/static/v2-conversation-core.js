/* Manager App v2 direct-mount shared conversation core.
 * Mounts directly into desktop sessions.html, /v2/ index.html, and phone /m #m-messages.
 * Uses keyed in-place DOM patching (never replacing unchanged turns or destroying active selections / open details).
 */
(() => {
  'use strict';

  function renderProseHtml(text) {
    if (typeof globalThis.v2RenderMarkdown === 'function') {
      return globalThis.v2RenderMarkdown(text);
    }
    return String(text || '').replace(/[&<>]/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[ch]));
  }

  function hasSelectionInside(doc, node) {
    if (!doc || !node || typeof doc.getSelection !== 'function') return false;
    const sel = doc.getSelection();
    if (!sel || sel.isCollapsed) return false;
    try {
      return (sel.anchorNode && node.contains(sel.anchorNode)) || (sel.focusNode && node.contains(sel.focusNode));
    } catch (_) {
      return false;
    }
  }

  function paintProseSlot(doc, proseEl, text, { onOpenView, onOpenDecision } = {}) {
    if (!proseEl) return;
    if (proseEl._v2RawText === text) return;
    if (hasSelectionInside(doc, proseEl)) {
      proseEl._v2DeferredText = text;
      return;
    }
    delete proseEl._v2DeferredText;
    proseEl._v2RawText = text;

    const M = globalThis.opcV2Marks;
    const deskEntries = M ? M.deskMessageEntries(text) : [];
    const parentTurn = proseEl.closest?.('.v2-turn');
    if (parentTurn) parentTurn.classList.toggle('v2-turn-desk', deskEntries.length > 0);

    if (deskEntries.length > 0 && typeof globalThis.opcMessageMarkdown?.render === 'function') {
      globalThis.opcMessageMarkdown.render(proseEl, text, true, { desk: true });
      return;
    }
    if (deskEntries.length > 0) {
      // Pure Desk-stamped turn presentation when message-markdown.js is not loaded.
      const frag = doc.createDocumentFragment();
      const sender = /\bDesk-\d+\b/.exec(text)?.[0] || 'The Desk';
      const batch = /\bbatch (B\d+)\b/.exec(text)?.[1];
      const hdr = doc.createElement('div');
      hdr.className = 'v2-dim';
      hdr.textContent = sender + (batch ? ' · batch ' + batch : '') + ' · not Dan';
      frag.append(hdr);
      const chips = doc.createElement('div');
      chips.className = 'v2-desk-chips';
      for (const entry of deskEntries) {
        const row = doc.createElement('div');
        row.className = 'v2-desk-chip-row';
        const btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'v2-desk-chip-btn';
        const hand = entry.outcome === 'to-dan' && entry.state === 'active';
        btn.textContent = (hand ? '✋ ' : 'ℹ️ ') + entry.id;
        btn.onclick = () => onOpenDecision?.(entry.id, row);
        const title = doc.createElement('span');
        title.className = 'v2-desk-chip-title';
        title.textContent = entry.title || entry.id;
        row.append(btn, title);
        if (entry.program) {
          const pr = doc.createElement('span');
          pr.className = 'v2-meta-chip';
          pr.textContent = entry.program;
          row.append(pr);
        }
        if (onOpenView) {
          const vw = doc.createElement('button');
          vw.type = 'button';
          vw.className = 'v2-desk-view-link';
          vw.textContent = 'View ↗';
          vw.onclick = () => onOpenView(entry.id, { from: 'conversation' });
          row.append(vw);
        }
        chips.append(row);
      }
      frag.append(chips);
      proseEl.replaceChildren(frag);
      return;
    }
    proseEl.innerHTML = renderProseHtml(text);
  }

  function makeToolCard(doc, sid, tool, ctx) {
    const M = globalThis.opcV2Marks;
    const card = doc.createElement('div');
    card.className = 'v2-tool-card';
    card.dataset.toolId = String(tool.id || '');

    const btn = doc.createElement('button');
    btn.type = 'button';
    btn.className = 'v2-tool-head';

    const name = doc.createElement('span');
    name.className = 'v2-tool-name';
    const st = doc.createElement('span');
    st.className = 'v2-tool-status';
    const prev = doc.createElement('span');
    prev.className = 'v2-tool-preview';
    const bytes = doc.createElement('span');
    bytes.className = 'v2-tool-bytes';

    btn.append(name, st, prev, bytes);
    card.append(btn);
    card._v2ToolSlots = { btn, name, st, prev, bytes };
    card._v2ToolData = tool;

    btn.onclick = () => {
      const latestTool = card._v2ToolData || tool;
      if (typeof ctx.onInspectTool === 'function') {
        const handled = ctx.onInspectTool({ sessionId: sid, turn: card._v2TurnData, tool: latestTool, card });
        if (handled !== false) return;
      }
      void ctx.toggleInlineToolDetail(card, sid, latestTool);
    };

    patchToolCard(card, tool, M);
    return card;
  }

  function patchToolCard(card, tool, M) {
    card._v2ToolData = tool;
    const s = card._v2ToolSlots;
    if (!s) return;
    const toolName = tool.name || 'tool';
    if (s.name.textContent !== toolName) s.name.textContent = toolName;
    const stName = tool.status || 'unknown';
    const stCls = `v2-tool-status v2-tool-status-${stName}`;
    if (s.st.className !== stCls) s.st.className = stCls;
    if (s.st.textContent !== stName) s.st.textContent = stName;
    const prevText = tool.in_preview || tool.out_preview || '';
    if (s.prev.textContent !== prevText) s.prev.textContent = prevText;
    const bytesText = `↑${M.fmtBytes(tool.in_bytes)} ↓${M.fmtBytes(tool.out_bytes)}`;
    if (s.bytes.textContent !== bytesText) s.bytes.textContent = bytesText;
  }

  // @beacon[
  //   id=opc-v2@patchTurnNode,
  //   slice_labels=opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Keyed in-place turn DOM builder and patcher: never replaces an unchanged turn element, patches streaming prose/thinking/tools/marks in place without collapsing open thinking details or open tool drawers, defers prose replacement while text is selected, passes explicit sourceKind:'conversation' and immutable rounds snapshots on turn 🔊 plus thinking-block 🔊 (part:'thinking:0', text:turn.thinking, playlist:null) inside <details class="v2-thinking"><summary>, and renders Desk-stamped turns via renderDeskMessage.,
  // ]
  function patchTurnNode(existingEl, sid, turn, ctx) {
    const doc = ctx.doc;
    const M = globalThis.opcV2Marks;
    let el = existingEl;

    if (!el) {
      el = doc.createElement('article');
      el.className = `v2-turn v2-turn-${turn.role || 'assistant'}`;
      el.dataset.seq = String(turn.seq);
      if (turn.subject) el.dataset.subject = turn.subject;

      const head = doc.createElement('div');
      head.className = 'v2-turn-head';
      const roleEl = doc.createElement('span');
      roleEl.className = 'v2-role';
      const modelEl = doc.createElement('span');
      modelEl.className = 'v2-turn-model';
      modelEl.hidden = true;
      const clockEl = doc.createElement('span');
      clockEl.className = 'v2-turn-clock';
      const tokEl = doc.createElement('span');
      tokEl.className = 'v2-turn-tokens';
      tokEl.hidden = true;
      const marksWrap = doc.createElement('span');
      marksWrap.className = 'v2-turn-marks';
      marksWrap.hidden = true;

      head.append(roleEl, modelEl, clockEl, tokEl, marksWrap);
      el.append(head);

      const thinkSlot = doc.createElement('div');
      thinkSlot.className = 'v2-thinking-slot';
      thinkSlot.hidden = true;

      const proseEl = doc.createElement('div');
      proseEl.className = 'v2-prose';
      proseEl.hidden = true;

      const toolsWrap = doc.createElement('div');
      toolsWrap.className = 'v2-tools';
      toolsWrap.hidden = true;

      const noteSlot = doc.createElement('div');
      noteSlot.className = 'v2-turn-note-slot';
      noteSlot.hidden = true;

      el.append(thinkSlot, proseEl, toolsWrap, noteSlot);
      el._v2Slots = {
        head,
        roleEl,
        modelEl,
        clockEl,
        tokEl,
        marksWrap,
        thinkSlot,
        thinkDet: null,
        thinkSum: null,
        thinkBody: null,
        proseEl,
        toolsWrap,
        toolCards: new Map(),
        noteSlot,
        marksBuiltFor: null,
      };
    }

    el._v2TurnData = turn;
    if (turn.subject && el.dataset.subject !== turn.subject) {
      el.dataset.subject = turn.subject;
    }
    const baseRoleCls = `v2-turn-${turn.role || 'assistant'}`;
    if (!el.classList.contains(baseRoleCls)) {
      el.classList.remove('v2-turn-user', 'v2-turn-assistant', 'v2-turn-system');
      el.classList.add(baseRoleCls);
    }

    const s = el._v2Slots;
    const roleText = turn.role === 'user' ? 'You' : turn.role === 'system' ? 'System' : 'Assistant';
    if (s.roleEl.textContent !== roleText) s.roleEl.textContent = roleText;

    if (turn.model) {
      const modelLabel = M.formatModelLabel(turn.model, ctx.engine?.() || turn.engine || turn.runtime);
      s.modelEl.hidden = false;
      if (s.modelEl.textContent !== modelLabel) s.modelEl.textContent = modelLabel;
    } else {
      s.modelEl.hidden = true;
    }

    const clkText = M.fmtClock(turn.ts);
    if (s.clockEl.textContent !== clkText) s.clockEl.textContent = clkText;

    if (turn.input_tokens || turn.output_tokens) {
      const tokText = `in:${turn.input_tokens || 0} out:${turn.output_tokens || 0}` + (turn.cache_read_tokens ? ` cache:${turn.cache_read_tokens}` : '');
      s.tokEl.hidden = false;
      if (s.tokEl.textContent !== tokText) s.tokEl.textContent = tokText;
    } else {
      s.tokEl.hidden = true;
    }

    // Build turn action buttons once per subject/markable state so clicks & classes stay stable.
    const markable = ctx.isMarkableTurn(turn);
    const proseRound = ctx.isProseRound(turn);
    const marksKey = markable ? `${turn.subject}|${proseRound ? 'r' : 'n'}` : '';
    if (markable) {
      s.marksWrap.hidden = false;
      if (s.marksBuiltFor !== marksKey) {
        s.marksBuiltFor = marksKey;
        s.marksWrap.replaceChildren();

        if (proseRound) {
          const readBtn = doc.createElement('button');
          readBtn.type = 'button';
          readBtn.className = 'v2-read-btn';
          readBtn.onclick = async () => {
            const curTurn = el._v2TurnData || turn;
            const currentlyRead = ctx.isTurnRead(curTurn.subject, curTurn.ts);
            try {
              await ctx.postMark({ subject: curTurn.subject, kind: 'read', action: 'set', value: !currentlyRead });
            } catch (err) {
              ctx.setStatus('Read mark failed: ' + err.message);
            }
          };
          s.marksWrap.append(readBtn);
        }

        const starBtn = doc.createElement('button');
        starBtn.type = 'button';
        starBtn.className = 'v2-mark-btn v2-star-btn';
        starBtn.onclick = async () => {
          const curTurn = el._v2TurnData || turn;
          try {
            await ctx.postMark({ subject: curTurn.subject, kind: 'star', action: 'toggle' });
          } catch (err) {
            ctx.setStatus('Star failed: ' + err.message);
          }
        };

        const noteBtn = doc.createElement('button');
        noteBtn.type = 'button';
        noteBtn.className = 'v2-mark-btn v2-note-btn';
        noteBtn.textContent = '📝';
        noteBtn.title = 'Add or edit turn note';
        noteBtn.onclick = e => {
          e.stopPropagation();
          ctx.openNoteForTurn(el, el._v2TurnData || turn);
        };

        const tagBtn = doc.createElement('button');
        tagBtn.type = 'button';
        tagBtn.className = 'v2-mark-btn v2-tag-btn';
        tagBtn.textContent = '🏷';
        tagBtn.title = 'Tag turn';
        tagBtn.onclick = e => {
          e.stopPropagation();
          const curTurn = el._v2TurnData || turn;
          ctx.openTagPopover(tagBtn, curTurn.subject, 'Turn tags', curTurn);
        };

        s.marksWrap.append(starBtn, noteBtn, tagBtn);

        if (typeof ctx.onReply === 'function') {
          const replyBtn = doc.createElement('button');
          replyBtn.type = 'button';
          replyBtn.className = 'v2-reply-btn';
          replyBtn.textContent = '↩';
          replyBtn.title = 'Reply to this turn';
          replyBtn.onclick = e => {
            e.stopPropagation();
            ctx.onReply(el._v2TurnData || turn, { sessionId: sid, archived: ctx.isHistoricalCopy?.() === true });
          };
          s.marksWrap.append(replyBtn);
        }

        if (typeof ctx.onReadAloud === 'function') {
          const aloudBtn = doc.createElement('button');
          aloudBtn.type = 'button';
          aloudBtn.className = 'v2-mark-btn v2-aloud-btn';
          aloudBtn.textContent = '🔊';
          aloudBtn.title = 'Read turn aloud';
          aloudBtn.onclick = e => {
            e.stopPropagation();
            const curTurn = el._v2TurnData || turn;
            const roundsItems = typeof ctx.buildRoundsSnapshot === 'function' ? ctx.buildRoundsSnapshot(curTurn) : null;
            ctx.onReadAloud(curTurn, {
              sessionId: sid,
              sourceKind: 'conversation',
              ...(roundsItems ? {
                playlistSpec: {
                  kind: 'rounds',
                  sessionId: sid,
                  currentSubject: curTurn.subject,
                  initialItems: roundsItems,
                },
              } : {}),
            });
          };
          s.marksWrap.append(aloudBtn);
        }

        if (typeof ctx.onItemMenu === 'function') {
          const menuBtn = doc.createElement('button');
          menuBtn.type = 'button';
          menuBtn.className = 'v2-mark-btn v2-menu-btn';
          menuBtn.textContent = '⋯';
          menuBtn.title = 'More turn actions';
          menuBtn.onclick = e => {
            e.stopPropagation();
            ctx.onItemMenu(el._v2TurnData || turn, menuBtn, { sessionId: sid });
          };
          s.marksWrap.append(menuBtn);
        }

        const pills = doc.createElement('span');
        pills.className = 'v2-tags-inline v2-turn-tags';
        s.marksWrap.append(pills);
      }
    } else {
      s.marksWrap.hidden = true;
    }

    // Thinking slot: patch text in place, NEVER clobbering user's open/closed <details> state!
    if (turn.thinking) {
      s.thinkSlot.hidden = false;
      if (!s.thinkDet) {
        const det = doc.createElement('details');
        det.className = 'v2-thinking';
        det.open = !!ctx.thinkingAllOpen();
        const sum = doc.createElement('summary');
        const sumLabel = doc.createElement('span');
        sumLabel.className = 'v2-thinking-label';
        sum.append(sumLabel);
        let thinkAloudBtn = null;
        if (typeof ctx.onReadAloud === 'function') {
          thinkAloudBtn = doc.createElement('button');
          thinkAloudBtn.type = 'button';
          thinkAloudBtn.className = 'v2-mark-btn v2-thinking-aloud';
          thinkAloudBtn.textContent = '🔊';
          thinkAloudBtn.title = 'Read thinking aloud';
          thinkAloudBtn.setAttribute('aria-label', 'Read thinking aloud');
          thinkAloudBtn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            const curTurn = el._v2TurnData || turn;
            if (!curTurn || !curTurn.thinking) return;
            ctx.onReadAloud(curTurn, {
              sessionId: sid,
              sourceKind: 'conversation',
              part: 'thinking:0',
              text: curTurn.thinking,
              playlist: null,
            });
          };
          sum.append(thinkAloudBtn);
        }
        const body = doc.createElement('div');
        body.className = 'v2-thinking-body';
        det.append(sum, body);
        s.thinkSlot.append(det);
        s.thinkDet = det;
        s.thinkSum = sum;
        s.thinkSumLabel = sumLabel;
        s.thinkAloudBtn = thinkAloudBtn;
        s.thinkBody = body;
      }
      const sumText = `Thinking (${M.fmtBytes(turn.thinking.length)})`;
      if (s.thinkSumLabel.textContent !== sumText) s.thinkSumLabel.textContent = sumText;
      if (s.thinkBody.textContent !== turn.thinking) s.thinkBody.textContent = turn.thinking;
    } else {
      s.thinkSlot.hidden = true;
    }

    // Prose slot: selection-guarded + Desk rendering.
    if (turn.text) {
      s.proseEl.hidden = false;
      paintProseSlot(doc, s.proseEl, turn.text, {
        onOpenView: ctx.onOpenView,
        onOpenDecision: ctx.onOpenDecision,
      });
    } else {
      s.proseEl.hidden = true;
      s.proseEl._v2RawText = '';
    }

    // Tool cards slot: keyed by tool.id, preserving open inline detail drawers!
    const tools = Array.isArray(turn.tools) ? turn.tools : [];
    if (tools.length) {
      s.toolsWrap.hidden = false;
      const keepIds = new Set();
      let prevCard = null;
      for (let idx = 0; idx < tools.length; idx++) {
        const tool = tools[idx];
        const key = String(tool.id || `idx:${idx}`);
        keepIds.add(key);
        let card = s.toolCards.get(key);
        if (!card) {
          card = makeToolCard(doc, sid, tool, ctx);
          s.toolCards.set(key, card);
        } else {
          patchToolCard(card, tool, M);
        }
        card._v2TurnData = turn;
        const expectedNext = prevCard ? prevCard.nextSibling : s.toolsWrap.firstChild;
        if (card !== expectedNext) {
          s.toolsWrap.insertBefore(card, expectedNext);
        }
        prevCard = card;
      }
      for (const [k, card] of [...s.toolCards.entries()]) {
        if (!keepIds.has(k)) {
          card.remove();
          s.toolCards.delete(k);
        }
      }
    } else {
      s.toolsWrap.hidden = true;
      if (s.toolCards.size) {
        s.toolsWrap.replaceChildren();
        s.toolCards.clear();
      }
    }

    ctx.paintTurnMarkControls(el, turn);
    return el;
  }

  // @beacon[
  //   id=opc-v2@mountV2Conversation,
  //   slice_labels=opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Direct-mount shared V2 conversation controller: per-engine read positions (Claude last_uuid, Neon last_step_index, OpenCode whole read with no saved position, 409 position_unknown whole reload), keyed in-place item replacement by subject, explicit historical copy badge and Reply archived flag, Neon confirmed-at-setup model label, loud marks and managers read error reporting, and HTTP 503 resilience.,
  // ]
  function mountV2Conversation(hostEl, options = {}) {
    if (!hostEl) throw new Error('mountV2Conversation requires a host element');
    const doc = hostEl.ownerDocument || document;
    const win = doc.defaultView || globalThis;
    const M = globalThis.opcV2Marks;
    if (!M) throw new Error('v2-marks-client.js must load before v2-conversation-core.js');

    const marksClient = options.marksClient || M.createMarksClient({ doc });
    const callbacks = options.callbacks || {};
    const showManagersDropdown = options.showManagersDropdown !== false;
    const showPasteForm = !!options.showPasteForm;
    const showNewButtons = options.showNewButtons !== false;
    const showRoundsToggle = !!options.showRoundsToggle;
    const showUnreadControls = options.showUnreadControls !== false;
    const pollIntervalMs = Number(options.pollIntervalMs) > 0 ? Number(options.pollIntervalMs) : 3000;
    const UNDO_MS = 10000;
    const NON_MANAGER_ROLES = new Set(['worker', 'subagent', 'conductor', 'helper', 'quick', 'tower', 'seat', 'planner', 'auditor', 'scout', 'desk', 'optimizer']);

    const state = {
      selectedId: null,
      selectedSession: null,
      engine: null,
      copy: null,
      readPosition: null,
      reloadingAfter409: false,
      rev: 0,
      resetEpoch: null,
      lastSeq: -1,
      turnsByKey: new Map(),
      turnDataByKey: new Map(),
      nodesByKey: new Map(),
      turnsBySeq: new Map(),
      turnDataBySeq: new Map(),
      nodesBySeq: new Map(),
      follow: true,
      programmaticScroll: false,
      progScrollTimer: null,
      thinkingAllOpen: false,
      visible: options.visible !== false,
      marksTick: 0,
      convBusy: false,
      activePollSid: null,
      pollSeq: 0,
      pendingJump: null,
      destroyed: false,
      roundsOpen: false,
      sessionMarksLoadedFor: null,
      undoTimer: null,
    };

    // Build scoped mount DOM (no global IDs so multiple mounts never collide).
    const root = doc.createElement('div');
    root.className = 'v2-mount v2-conv-mount';

    const head = doc.createElement('div');
    head.className = 'v2-conv-head';

    // Optional Room-backed Recent Managers dropdown (pinned at top on desktop/standalone; hidden on /m).
    const mgrBar = doc.createElement('div');
    mgrBar.className = 'v2-mgr-bar';
    mgrBar.hidden = true;
    const mgrLabel = doc.createElement('span');
    mgrLabel.className = 'v2-mgr-label';
    mgrLabel.textContent = 'Managers';
    const mgrSelect = doc.createElement('select');
    mgrSelect.className = 'v2-mgr-select';
    mgrSelect.setAttribute('aria-label', 'Recent Managers');
    mgrBar.append(mgrLabel, mgrSelect);
    if (showManagersDropdown) head.append(mgrBar);

    const titleRow = doc.createElement('div');
    titleRow.className = 'v2-conv-title-row';

    const rtBadge = doc.createElement('span');
    rtBadge.className = 'v2-badge';
    rtBadge.hidden = true;

    const titleEl = doc.createElement('strong');
    titleEl.className = 'v2-conv-title';
    titleEl.textContent = 'Select or paste a session';

    const renameForm = doc.createElement('form');
    renameForm.className = 'v2-rename-form';
    renameForm.hidden = true;
    const renameInput = doc.createElement('input');
    renameInput.type = 'text';
    renameInput.maxLength = 80;
    renameInput.spellcheck = false;
    renameInput.autocomplete = 'off';
    renameInput.placeholder = 'Session display name (empty clears)';
    const renameSave = doc.createElement('button');
    renameSave.type = 'submit';
    renameSave.className = 'v2-mini';
    renameSave.textContent = 'Save';
    const renameCancel = doc.createElement('button');
    renameCancel.type = 'button';
    renameCancel.className = 'v2-mini';
    renameCancel.textContent = '✕';
    renameForm.append(renameInput, renameSave, renameCancel);

    const sessMarksWrap = doc.createElement('div');
    sessMarksWrap.className = 'v2-session-marks';
    sessMarksWrap.hidden = true;
    const renameBtn = doc.createElement('button');
    renameBtn.type = 'button';
    renameBtn.className = 'v2-mark-btn';
    renameBtn.textContent = '✎';
    renameBtn.title = 'Rename session';
    const starBtn = doc.createElement('button');
    starBtn.type = 'button';
    starBtn.className = 'v2-mark-btn';
    starBtn.textContent = '☆';
    starBtn.title = 'Star session';
    const pinBtn = doc.createElement('button');
    pinBtn.type = 'button';
    pinBtn.className = 'v2-mark-btn';
    pinBtn.textContent = '📌';
    pinBtn.title = 'Pin session (showcase)';
    const tagBtn = doc.createElement('button');
    tagBtn.type = 'button';
    tagBtn.className = 'v2-mark-btn';
    tagBtn.textContent = '🏷';
    tagBtn.title = 'Tag session';
    sessMarksWrap.append(renameBtn, starBtn, pinBtn, tagBtn);

    const ctxChip = doc.createElement('span');
    ctxChip.className = 'v2-context-chip';
    ctxChip.hidden = true;
    const progChip = doc.createElement('span');
    progChip.className = 'v2-meta-chip';
    progChip.hidden = true;
    const stateChip = doc.createElement('span');
    stateChip.className = 'v2-meta-chip';
    stateChip.hidden = true;
    const copyChip = doc.createElement('span');
    copyChip.className = 'v2-meta-chip v2-copy-historical';
    copyChip.textContent = 'historical copy';
    copyChip.hidden = true;

    titleRow.append(rtBadge, titleEl, renameForm, sessMarksWrap, ctxChip, progChip, stateChip, copyChip);

    if (showNewButtons) {
      const newBtns = doc.createElement('div');
      newBtns.className = 'v2-new-btns';
      const newMgrBtn = doc.createElement('button');
      newMgrBtn.type = 'button';
      newMgrBtn.className = 'v2-btn v2-new-btn';
      newMgrBtn.textContent = '＋ New';
      newMgrBtn.title = 'Start a new Manager session';
      newMgrBtn.onclick = () => callbacks.onNewSession?.('manager');
      const newSubBtn = doc.createElement('button');
      newSubBtn.type = 'button';
      newSubBtn.className = 'v2-btn v2-new-btn';
      newSubBtn.textContent = '↳ Sub';
      newSubBtn.title = 'Start a new sub-session of the newest Manager-Session';
      newSubBtn.onclick = () => callbacks.onNewSession?.('sub');
      newBtns.append(newMgrBtn, newSubBtn);
      titleRow.append(newBtns);
    }

    const controls = doc.createElement('div');
    controls.className = 'v2-conv-controls';

    const followBtn = doc.createElement('button');
    followBtn.type = 'button';
    followBtn.className = 'v2-btn v2-follow-on';
    followBtn.setAttribute('aria-pressed', 'true');
    followBtn.textContent = 'Following';
    followBtn.title = 'Follow latest turns';

    const firstBtn = doc.createElement('button');
    firstBtn.type = 'button';
    firstBtn.className = 'v2-btn';
    firstBtn.textContent = '⤒ First';
    firstBtn.title = 'Jump to first turn';

    const latestBtn = doc.createElement('button');
    latestBtn.type = 'button';
    latestBtn.className = 'v2-btn';
    latestBtn.textContent = '↓ Latest';
    latestBtn.title = 'Jump to latest turn';

    const thinkBtn = doc.createElement('button');
    thinkBtn.type = 'button';
    thinkBtn.className = 'v2-btn';
    thinkBtn.setAttribute('aria-pressed', 'false');
    thinkBtn.textContent = 'Thinking ▸';
    thinkBtn.title = 'Expand or collapse all thinking blocks';

    controls.append(followBtn, firstBtn, latestBtn, thinkBtn);

    let roundsToggleBtn = null;
    if (showRoundsToggle) {
      roundsToggleBtn = doc.createElement('button');
      roundsToggleBtn.type = 'button';
      roundsToggleBtn.className = 'v2-btn';
      roundsToggleBtn.setAttribute('aria-pressed', 'false');
      roundsToggleBtn.textContent = '🔔 Rounds';
      roundsToggleBtn.title = 'Show or hide unified Rounds & Starred pane';
      roundsToggleBtn.onclick = () => {
        state.roundsOpen = !state.roundsOpen;
        roundsToggleBtn.setAttribute('aria-pressed', String(state.roundsOpen));
        callbacks.onToggleRounds?.(state.roundsOpen);
      };
      controls.append(roundsToggleBtn);
    }

    const unreadPill = doc.createElement('button');
    unreadPill.type = 'button';
    unreadPill.className = 'v2-btn v2-unread-pill';
    unreadPill.hidden = true;
    unreadPill.title = 'Jump to first unread assistant round';

    const markAllBtn = doc.createElement('button');
    markAllBtn.type = 'button';
    markAllBtn.className = 'v2-btn v2-mark-all-btn';
    markAllBtn.hidden = true;
    markAllBtn.textContent = '✓ Mark all read';
    markAllBtn.title = 'Mark all unread assistant rounds read';

    const convUndoHost = doc.createElement('span');
    convUndoHost.className = 'v2-undo-inline';
    convUndoHost.hidden = true;

    if (showUnreadControls) {
      controls.append(unreadPill, convUndoHost, markAllBtn);
    }

    const countsEl = doc.createElement('span');
    countsEl.className = 'v2-dim';
    const sessTagsEl = doc.createElement('span');
    sessTagsEl.className = 'v2-tags-inline';
    const spacer = doc.createElement('span');
    spacer.className = 'v2-spacer';
    controls.append(countsEl, sessTagsEl, spacer);

    if (showPasteForm) {
      const pasteForm = doc.createElement('form');
      pasteForm.className = 'v2-inline-paste';
      const pasteInput = doc.createElement('input');
      pasteInput.type = 'text';
      pasteInput.spellcheck = false;
      pasteInput.autocomplete = 'off';
      pasteInput.placeholder = 'Paste ID…';
      const pasteSubmit = doc.createElement('button');
      pasteSubmit.type = 'submit';
      pasteSubmit.className = 'v2-mini';
      pasteSubmit.textContent = 'Open';
      pasteForm.append(pasteInput, pasteSubmit);
      pasteForm.onsubmit = e => {
        e.preventDefault();
        const id = M.extractId(pasteInput.value);
        if (id) {
          pasteInput.value = '';
          selectSession(id, true);
        }
      };
      controls.append(pasteForm);
    }

    head.append(titleRow, controls);

    const statusBar = doc.createElement('div');
    statusBar.className = 'v2-conv-status';
    statusBar.setAttribute('role', 'status');
    statusBar.hidden = true;

    const viewport = doc.createElement('div');
    viewport.className = 'v2-turns-viewport';
    viewport.tabIndex = 0;
    const turnsList = doc.createElement('div');
    turnsList.className = 'v2-turns-list';
    viewport.append(turnsList);

    root.append(head, statusBar, viewport);
    hostEl.replaceChildren(root);

    // --------------------------------------------------------- Helpers
    function setStatus(text, { unavailable = false } = {}) {
      statusBar.textContent = text || '';
      statusBar.hidden = !text;
      if (unavailable) statusBar.dataset.level = 'unavailable';
      else delete statusBar.dataset.level;
    }

    function clearUndoOffer() {
      if (state.undoTimer) {
        win.clearTimeout(state.undoTimer);
        state.undoTimer = null;
      }
      convUndoHost.hidden = true;
      convUndoHost.replaceChildren();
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
        try { await onUndo(); } catch (err) { setStatus('Undo failed: ' + err.message); }
      };
      convUndoHost.append(txt, btn);
      convUndoHost.hidden = false;
      state.undoTimer = win.setTimeout(() => clearUndoOffer(), UNDO_MS);
    }

    function setScrollTopProgrammatic(value) {
      state.programmaticScroll = true;
      viewport.scrollTop = value;
      if (state.progScrollTimer) win.clearTimeout(state.progScrollTimer);
      state.progScrollTimer = win.setTimeout(() => {
        state.programmaticScroll = false;
        state.progScrollTimer = null;
      }, 80);
    }

    function setFollow(on) {
      state.follow = !!on;
      followBtn.setAttribute('aria-pressed', String(state.follow));
      followBtn.classList.toggle('v2-follow-on', state.follow);
      followBtn.textContent = state.follow ? 'Following' : 'Paused';
      if (state.follow) {
        setScrollTopProgrammatic(viewport.scrollHeight);
      }
    }

    // D1 strict rule: read dots, unread counts, and Mark all read apply ONLY to canonical Manager sessions.
    function isManagerSession() {
      const sess = state.selectedSession;
      if (sess && typeof sess.is_manager === 'boolean') return sess.is_manager;
      const roleL = String(sess?.role || '').trim().toLowerCase();
      const kindL = String(sess?.kind || '').trim().toLowerCase();
      if (NON_MANAGER_ROLES.has(roleL) || NON_MANAGER_ROLES.has(kindL)) return false;
      if (kindL === 'manager' || roleL === 'manager') return true;
      const sm = state.selectedId ? marksClient.getSessionMarks(state.selectedId) : null;
      const ms = sess?.manager_session || sess?.marks?.manager_session || sm?.manager_session;
      return typeof ms === 'string' && ms.trim().length > 0;
    }

    function isProseRound(turn) {
      return !!(isManagerSession() && turn && turn.role === 'assistant' && typeof turn.text === 'string' && turn.text.trim() && turn.subject);
    }

    function isMarkableTurn(turn) {
      return !!(turn && (turn.role === 'assistant' || turn.role === 'user') && typeof turn.text === 'string' && turn.text.trim() && turn.subject);
    }

    function isTurnRead(subject, tsMs) {
      const tm = state.selectedId ? marksClient.getTurnMarks(state.selectedId) : {};
      const entry = subject ? tm[subject] : null;
      if (entry && typeof entry.read === 'boolean') return entry.read;
      const since = marksClient.getRoundReadsSince();
      const timeS = Number(tsMs) / 1000;
      return !(typeof since === 'number' && Number.isFinite(since) && Number.isFinite(timeS) && timeS >= since);
    }

    function paintSessionMarksHeader() {
      const canMark = !!(state.selectedId && state.selectedSession?.can_mark !== false);
      sessMarksWrap.hidden = !canMark;
      const sm = state.selectedId ? marksClient.getSessionMarks(state.selectedId) : { starred: false, pinned: false, name: null, tags: [] };
      if (state.selectedId) {
        const roomName = (typeof sm.name === 'string' && sm.name.trim()) ? sm.name.trim() : '';
        const fallbackName = (state.selectedSession && state.selectedSession.title) || state.selectedId;
        const displayName = roomName || fallbackName;
        titleEl.textContent = displayName;
        titleEl.title = `${displayName}\n${state.selectedId}`;
      }
      renameBtn.classList.toggle('active', !!sm.name);
      renameBtn.title = sm.name ? `Rename session (currently "${sm.name}")` : 'Set session display name';
      starBtn.textContent = sm.starred ? '★' : '☆';
      starBtn.classList.toggle('active', !!sm.starred);
      starBtn.classList.toggle('v2-star-on', !!sm.starred);
      starBtn.title = sm.starred ? 'Unstar session' : 'Star session';
      pinBtn.classList.toggle('active', !!sm.pinned);
      pinBtn.title = sm.pinned ? 'Unpin session' : 'Pin session';
      tagBtn.classList.toggle('active', !!(sm.tags && sm.tags.length));
      M.renderTagPills(doc, sessTagsEl, sm.tags || [], marksClient.getTagDefsMap());
    }

    function updateUnreadSummary() {
      if (!showUnreadControls) return;
      let unreadCount = 0;
      for (const turn of state.turnDataBySeq.values()) {
        if (isProseRound(turn) && !isTurnRead(turn.subject, turn.ts)) {
          unreadCount += 1;
        }
      }
      unreadPill.hidden = unreadCount === 0;
      markAllBtn.hidden = unreadCount === 0;
      if (unreadCount > 0) unreadPill.textContent = `${unreadCount} unread`;
    }

    function paintTurnMarkControls(el, turn) {
      if (!el || !turn) return;
      const subj = turn.subject;
      const tmMap = state.selectedId ? marksClient.getTurnMarks(state.selectedId) : {};
      const tm = (subj && tmMap[subj]) || { read: null, starred: false, tags: [], note: '' };

      if (isProseRound(turn)) {
        const read = isTurnRead(subj, turn.ts);
        el.dataset.unread = read ? 'false' : 'true';
        const rbtn = el.querySelector('.v2-read-btn');
        if (rbtn) {
          rbtn.dataset.read = String(read);
          rbtn.textContent = read ? '○' : '●';
          rbtn.title = read ? 'Read round — click to mark unread' : 'Unread round — click to mark read';
        }
      } else {
        delete el.dataset.unread;
      }

      el.dataset.starred = tm.starred ? 'true' : 'false';
      const sbtn = el.querySelector('.v2-star-btn');
      if (sbtn) {
        sbtn.textContent = tm.starred ? '★' : '☆';
        sbtn.classList.toggle('active', !!tm.starred);
        sbtn.classList.toggle('v2-star-on', !!tm.starred);
        sbtn.title = tm.starred ? 'Unstar turn' : 'Star turn';
      }

      const hasNote = !!(tm.note && tm.note.trim());
      const nbtn = el.querySelector('.v2-note-btn');
      if (nbtn) {
        nbtn.classList.toggle('active', hasNote);
        nbtn.title = hasNote ? 'Edit turn note' : 'Add turn note';
      }

      const tbtn = el.querySelector('.v2-tag-btn');
      if (tbtn) tbtn.classList.toggle('active', !!(tm.tags && tm.tags.length));
      const pills = el.querySelector('.v2-turn-tags');
      if (pills) M.renderTagPills(doc, pills, tm.tags || [], marksClient.getTagDefsMap());

      // Inline turn note line (updated in place only when note text changes).
      const noteSlot = el._v2Slots?.noteSlot;
      if (noteSlot) {
        const cleanNote = hasNote ? tm.note : '';
        if (noteSlot._v2RenderedNote !== cleanNote) {
          noteSlot._v2RenderedNote = cleanNote;
          noteSlot.replaceChildren();
          if (cleanNote) {
            noteSlot.hidden = false;
            const box = doc.createElement('div');
            box.className = 'v2-turn-note';
            const nhead = doc.createElement('div');
            nhead.className = 'v2-turn-note-head';
            const lbl = doc.createElement('span');
            lbl.textContent = '📝 Note';
            const editBtn = doc.createElement('button');
            editBtn.type = 'button';
            editBtn.className = 'v2-mark-btn';
            editBtn.textContent = '✎';
            editBtn.title = 'Edit note';
            editBtn.onclick = e => {
              e.stopPropagation();
              openNoteForTurn(el, el._v2TurnData || turn);
            };
            nhead.append(lbl, editBtn);
            const nbody = doc.createElement('div');
            nbody.className = 'v2-prose';
            nbody.innerHTML = renderProseHtml(M.stripNoteHeader(cleanNote));
            box.append(nhead, nbody);
            noteSlot.append(box);
          } else {
            noteSlot.hidden = true;
          }
        }
      }
    }

    function paintAllTurnMarks() {
      for (const [seq, el] of state.nodesBySeq.entries()) {
        const turn = state.turnDataBySeq.get(seq);
        if (!turn) continue;
        const wantKey = isMarkableTurn(turn) ? `${turn.subject}|${isProseRound(turn) ? 'r' : 'n'}` : '';
        if (el._v2Slots && el._v2Slots.marksBuiltFor !== wantKey) {
          patchTurnNode(el, state.selectedId, turn, patchCtx);
        } else {
          paintTurnMarkControls(el, turn);
        }
      }
      updateUnreadSummary();
    }

    function openNoteForTurn(turnEl, turn) {
      if (!turn || !turn.subject) return;
      const tmMap = state.selectedId ? marksClient.getTurnMarks(state.selectedId) : {};
      const tm = tmMap[turn.subject] || {};
      const existingNote = tm.note || '';
      const existingVersion = typeof tm.note_version === 'number' ? tm.note_version : null;
      if (typeof callbacks.onEditNote === 'function') {
        callbacks.onEditNote({
          subject: turn.subject,
          item_key: turn.item_key,
          session_id: state.selectedId,
          session_name: state.selectedSession?.display_name || state.selectedSession?.title || state.selectedId,
          role: turn.role,
          seq: turn.seq,
          ts: turn.ts,
          text: turn.text || '',
          excerpt: (turn.text || '').slice(0, 220),
          note: existingNote,
          note_version: existingVersion,
        });
        return;
      }
      M.openInlineNoteEditor({
        doc,
        containerEl: turnEl,
        marksClient,
        subject: turn.subject,
        existingNote,
        onError: (err, label) => setStatus(`Note ${label === 'delete' ? 'delete' : 'save'} failed: ${err.message}`),
        onNotice: msg => setStatus(msg),
      });
    }

    async function toggleInlineToolDetail(card, sid, tool) {
      const existing = card.querySelector('.v2-tool-detail');
      if (existing) {
        existing.hidden = !existing.hidden;
        return;
      }
      const detail = doc.createElement('div');
      detail.className = 'v2-tool-detail';
      detail.textContent = 'Fetching full tool call from native store…';
      card.append(detail);
      try {
        const data = await marksClient.fetchJson(`/api/v2/sessions/${encodeURIComponent(sid)}/tools/${encodeURIComponent(tool.id)}`);
        const t = data.tool || {};
        detail.textContent = '';
        if (!t.available) {
          detail.textContent = t.reason || 'Native tool body unavailable.';
          return;
        }
        if (typeof t.name === 'string' && t.name.trim() && card._v2ToolSlots?.name) {
          card._v2ToolSlots.name.textContent = t.name;
        }
        const fmt = raw => (typeof raw === 'string' && raw)
          ? (globalThis.opcToolReading?.prettyJSON?.(raw, 8 * 1024 * 1024)?.text ?? raw)
          : '';
        const inLabel = doc.createElement('div');
        inLabel.className = 'v2-tool-detail-label';
        inLabel.textContent = `Input (${M.fmtBytes(t.input_bytes)}${t.input_truncated ? ' · truncated at 2 MB' : ''})`;
        const inPre = doc.createElement('pre');
        inPre.textContent = fmt(t.input) || '(empty)';
        const outLabel = doc.createElement('div');
        outLabel.className = 'v2-tool-detail-label';
        outLabel.textContent = `Output (${M.fmtBytes(t.output_bytes)}${t.output_truncated ? ' · truncated at 2 MB' : ''})`;
        const outPre = doc.createElement('pre');
        outPre.textContent = fmt(t.output) || '(empty)';
        detail.append(inLabel, inPre, outLabel, outPre);
      } catch (err) {
        detail.textContent = 'Fetch failed: ' + err.message;
      }
    }

    function paintContext(ctx) {
      if (!ctx || typeof ctx !== 'object') {
        ctxChip.hidden = true;
        ctxChip.textContent = '';
        ctxChip.removeAttribute('data-level');
        return;
      }
      const used = (typeof ctx.occupancy_tokens === 'number' && Number.isFinite(ctx.occupancy_tokens) && ctx.occupancy_tokens >= 0) ? ctx.occupancy_tokens : NaN;
      const winTok = (typeof ctx.window_tokens === 'number' && Number.isFinite(ctx.window_tokens) && ctx.window_tokens > 0) ? ctx.window_tokens : NaN;
      const recordedTok = (typeof ctx.recorded_window_tokens === 'number' && Number.isFinite(ctx.recorded_window_tokens) && ctx.recorded_window_tokens > 0) ? ctx.recorded_window_tokens : NaN;
      const cap = Number.isFinite(winTok) ? winTok : 0;
      const recordedLabel = Number.isFinite(recordedTok) && recordedTok !== winTok
        ? `recorded engine size ${recordedTok.toLocaleString()}` : null;
      const measuredLabel = M.fmtMeasuredAt(ctx.measured_at);
      const modelText = ctx.model ? M.formatModelLabel(ctx.model, state.engine || state.selectedSession?.engine || state.selectedSession?.runtime) : null;
      if (ctx.state === 'measured' && Number.isFinite(used)) {
        ctxChip.hidden = false;
        if (cap > 0) {
          const left = Math.max(0, cap - used);
          const leftPct = Math.max(0, Math.round((left / cap) * 100));
          const usedPct = Math.round((used / cap) * 100);
          ctxChip.textContent = `${M.fmtTok(used)} / ${M.fmtTok(cap)} used · ${M.fmtTok(left)} left (${leftPct}%)`;
          ctxChip.dataset.level = usedPct >= 88 ? 'high' : usedPct >= 70 ? 'warn' : 'ok';
          ctxChip.title = [
            `Context used: ${used.toLocaleString()} / ${cap.toLocaleString()} (${usedPct}%)`,
            `Context left: ${left.toLocaleString()} tokens (${leftPct}%)`,
            recordedLabel,
            modelText ? `Model: ${modelText}` : null,
            measuredLabel ? `Measured: ${measuredLabel}` : null,
            ctx.source ? `Source: ${ctx.source}` : null,
          ].filter(Boolean).join('\n');
        } else {
          ctxChip.textContent = `${M.fmtTok(used)} used`;
          ctxChip.dataset.level = 'ok';
          ctxChip.title = [`Context used: ${used.toLocaleString()} tokens`, recordedLabel, modelText ? `Model: ${modelText}` : null, measuredLabel ? `Measured: ${measuredLabel}` : null].filter(Boolean).join('\n');
        }
        return;
      }
      if (ctx.state === 'unknown' && ctx.reason) {
        ctxChip.hidden = false;
        ctxChip.textContent = 'ctx ?';
        ctxChip.removeAttribute('data-level');
        ctxChip.title = [`Context unknown: ${ctx.reason}`, modelText ? `Model: ${modelText}` : null, measuredLabel ? `Measured: ${measuredLabel}` : null].filter(Boolean).join('\n');
        return;
      }
      ctxChip.hidden = true;
      ctxChip.textContent = '';
      ctxChip.removeAttribute('data-level');
    }

    function paintHeader(sess, turnCount, ctx, copyKind) {
      if (!sess) return;
      state.selectedSession = sess;
      const eng = sess.engine || sess.runtime || 'claude';
      state.engine = eng;
      if (copyKind) state.copy = copyKind;
      else if (sess.copy) state.copy = sess.copy;
      rtBadge.hidden = false;
      rtBadge.className = 'v2-badge v2-badge-' + eng;
      rtBadge.textContent = eng === 'antigravity' ? 'Neon' : eng === 'opencode' ? 'OpenCode' : 'Claude';
      progChip.hidden = !sess.program;
      progChip.textContent = sess.program || '';
      stateChip.hidden = !sess.state;
      stateChip.textContent = sess.state || '';
      copyChip.hidden = state.copy !== 'historical';
      countsEl.textContent = `${turnCount} turns`;
      paintContext(ctx !== undefined ? ctx : sess.context);
      paintSessionMarksHeader();
    }

    function paintManagersDropdown() {
      if (!showManagersDropdown) return;
      const list = marksClient.getManagers() || [];
      if (!list.length) {
        mgrBar.hidden = true;
        mgrSelect.replaceChildren();
        return;
      }
      mgrBar.hidden = false;
      const frag = doc.createDocumentFragment();
      const hasSelected = list.some(m => m.id === state.selectedId);
      if (!hasSelected) {
        const ph = doc.createElement('option');
        ph.value = '';
        ph.textContent = `Recent Managers (${list.length})…`;
        ph.selected = true;
        frag.append(ph);
      }
      for (const m of list) {
        const opt = doc.createElement('option');
        opt.value = m.id;
        const eng = m.engine || m.runtime || 'claude';
        const parts = [
          m.is_primary ? '★ ' + (m.display_name || m.id) : (m.display_name || m.id),
          m.is_primary ? 'primary' : null,
          m.turn_live ? '● live' : m.state,
          eng && eng !== 'claude' ? (eng === 'antigravity' ? 'Neon' : eng) : null,
          m.model && eng === 'antigravity' ? M.formatModelLabel(m.model, 'antigravity') : null,
        ].filter(Boolean);
        opt.textContent = parts.join(' · ');
        if (m.id === state.selectedId) opt.selected = true;
        frag.append(opt);
      }
      mgrSelect.replaceChildren(frag);
    }

    async function refreshManagers() {
      if (!showManagersDropdown || state.destroyed) return;
      try {
        await marksClient.fetchManagers();
        paintManagersDropdown();
      } catch (err) {
        if (!state.destroyed) {
          setStatus('Managers read failed (list may be stale): ' + (err?.message || String(err)));
        }
      }
    }

    function performJump({ sessionId, subject, seq } = {}) {
      const canonical = M.extractId(sessionId || state.selectedId);
      if (!canonical) return;
      if (canonical !== state.selectedId) {
        state.pendingJump = { sessionId: canonical, subject: subject || null, seq: typeof seq === 'number' ? seq : null };
        selectSession(canonical, true);
        return;
      }
      if (state.nodesBySeq.size === 0) {
        state.pendingJump = { sessionId: canonical, subject: subject || null, seq: typeof seq === 'number' ? seq : null };
        if (!state.convBusy) void poll(true);
        return;
      }
      let targetNode = null;
      if (subject) {
        for (const [tseq, turn] of state.turnDataBySeq.entries()) {
          if (turn.subject === subject) {
            targetNode = state.nodesBySeq.get(tseq) || null;
            break;
          }
        }
      }
      if (!targetNode && typeof seq === 'number') {
        targetNode = state.nodesBySeq.get(seq) || null;
      }
      if (targetNode) {
        state.pendingJump = null;
        setFollow(false);
        targetNode.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
        targetNode.classList.remove('v2-turn-jump-flash');
        void targetNode.offsetWidth;
        targetNode.classList.add('v2-turn-jump-flash');
        setTimeout(() => targetNode.classList.remove('v2-turn-jump-flash'), 1400);
      }
    }

    const patchCtx = {
      doc,
      engine: () => state.engine || state.selectedSession?.engine || state.selectedSession?.runtime || null,
      isHistoricalCopy: () => state.copy === 'historical',
      isMarkableTurn,
      isProseRound,
      isTurnRead,
      thinkingAllOpen: () => state.thinkingAllOpen,
      postMark: payload => marksClient.postMark(payload),
      setStatus,
      paintTurnMarkControls,
      openNoteForTurn,
      toggleInlineToolDetail,
      onInspectTool: callbacks.onInspectTool || null,
      onReply: callbacks.onReply || null,
      onReadAloud: callbacks.onReadAloud || null,
      buildRoundsSnapshot: curTurn => {
        if (!isProseRound(curTurn) || !state.selectedId) return null;
        const sid = state.selectedId;
        const sess = state.selectedSession || {};
        const sm = marksClient.getSessionMarks(sid);
        const displayName = (typeof sm?.name === 'string' && sm.name.trim()) || sess.title || sid;
        const runtime = state.engine || sess.runtime || sess.engine || null;
        const seqs = [...state.turnDataBySeq.keys()].sort((a, b) => a - b);
        const out = [];
        for (const seq of seqs) {
          const t = state.turnDataBySeq.get(seq);
          if (!isProseRound(t)) continue;
          out.push({
            subject: t.subject,
            session_id: sid,
            session_name: displayName,
            runtime: t.runtime || runtime,
            role: t.role,
            seq: t.seq,
            ts: t.ts,
            read: isTurnRead(t.subject, t.ts),
            item_key: t.item_key || null,
          });
        }
        return out.length ? out : null;
      },
      onOpenView: callbacks.onOpenView || null,
      onItemMenu: callbacks.onItemMenu || null,
      onOpenDecision: callbacks.onOpenDecision || null,
      openTagPopover: (anchorEl, subject, label, turn) => {
        marksClient.openTagPopover(anchorEl, subject, label, {
          getTags: () => (marksClient.getTurnMarks(state.selectedId)[subject]?.tags) || [],
          capture: turn ? { role: turn.role, text: turn.text || '', ts: turn.ts, seq: turn.seq } : null,
          onError: err => setStatus('Tag write failed: ' + err.message),
        });
      },
    };

    async function poll(force = false) {
      if (state.destroyed || !state.selectedId) return;
      if (!force && (doc.hidden || !state.visible || state.convBusy)) return;
      if (force && state.convBusy && state.activePollSid === state.selectedId) return;
      const sid = state.selectedId;
      const mySeq = ++state.pollSeq;
      state.convBusy = true;
      state.activePollSid = sid;
      try {
        const qs = new URLSearchParams({ limit: '500' });
        if (state.engine === 'opencode') {
          // OpenCode views keep no saved position: always read whole conversation.
          qs.set('rev', String(state.rev));
        } else if (state.engine === 'claude' && state.readPosition) {
          qs.set('position', String(state.readPosition));
          qs.set('rev', String(state.rev));
        } else if (state.engine === 'antigravity' && state.readPosition !== null && state.readPosition !== undefined) {
          qs.set('position', String(state.readPosition));
          qs.set('rev', String(state.rev));
        } else {
          qs.set('after_seq', String(state.lastSeq));
          qs.set('rev', String(state.rev));
          if (state.resetEpoch !== null) {
            qs.set('reset_epoch', String(state.resetEpoch));
          }
        }
        const shouldRefreshMarks = force || (state.marksTick % 2 === 0);
        state.marksTick += 1;
        let marksError = null;
        const marksPromise = shouldRefreshMarks
          ? marksClient.fetchSessionMarks(sid).catch(err => { marksError = err; return null; })
          : Promise.resolve(null);
        const data = await marksClient.fetchJson(`/api/v2/sessions/${encodeURIComponent(sid)}/turns?${qs}`);
        if (state.destroyed || sid !== state.selectedId || mySeq !== state.pollSeq) return;
        state.reloadingAfter409 = false;
        setStatus('');
        const respEngine = data.engine || data.session?.engine || data.session?.runtime || state.engine;
        state.engine = respEngine;
        const respCopy = data.copy || data.session?.copy || state.copy || 'live';
        state.copy = respCopy;
        if (respEngine === 'opencode') {
          state.readPosition = null;
        } else if (data.position && typeof data.position === 'object') {
          if (respEngine === 'claude' && data.position.last_uuid) state.readPosition = data.position.last_uuid;
          else if (respEngine === 'antigravity' && data.position.last_step_index !== undefined && data.position.last_step_index !== null) {
            state.readPosition = data.position.last_step_index;
          }
        } else if (respEngine === 'claude' && data.last_uuid) {
          state.readPosition = data.last_uuid;
        } else if (respEngine === 'antigravity' && data.last_step_index !== undefined && data.last_step_index !== null) {
          state.readPosition = data.last_step_index;
        } else if (data.position !== undefined && data.position !== null) {
          state.readPosition = data.position;
        }
        if (Object.prototype.hasOwnProperty.call(data, 'context')) {
          paintContext(data.context);
        }
        const respEpoch = typeof data.reset_epoch === 'number' ? data.reset_epoch : 0;
        const didReset = Boolean(data.reset) || (state.resetEpoch !== null && respEpoch !== state.resetEpoch);
        const isWholeReplace = didReset || respEngine === 'opencode' || data.whole === true;
        state.resetEpoch = respEpoch;
        if (data.changed !== false) {
          state.rev = Number(data.rev || 0);
          paintHeader(data.session, Number(data.turn_count || (data.turns ? data.turns.length : 0)), Object.prototype.hasOwnProperty.call(data, 'context') ? data.context : data.session?.context, respCopy);
          let mutated = false;
          let beforeCalled = false;
          const callBefore = () => {
            if (!beforeCalled) {
              beforeCalled = true;
              try { callbacks.beforePatch?.({ viewport, turnsList, sessionId: sid }); } catch (_) {}
            }
          };
          const incoming = data.turns || [];
          if (isWholeReplace) {
            const incomingKeys = new Set();
            let prevNode = null;
            for (const turn of incoming) {
              const key = turn.subject || `seq:${turn.seq}`;
              incomingKeys.add(key);
              const sig = JSON.stringify(turn);
              const existing = state.nodesByKey.get(key) || null;
              if (!existing || state.turnsByKey.get(key) !== sig) {
                callBefore();
                mutated = true;
                state.turnsByKey.set(key, sig);
                const node = patchTurnNode(existing, sid, turn, patchCtx);
                state.nodesByKey.set(key, node);
              }
              state.turnDataByKey.set(key, turn);
              const node = state.nodesByKey.get(key);
              const expectedNext = prevNode ? prevNode.nextSibling : turnsList.firstChild;
              if (node !== expectedNext) {
                callBefore();
                mutated = true;
                turnsList.insertBefore(node, expectedNext);
              }
              prevNode = node;
            }
            for (const [k, node] of [...state.nodesByKey.entries()]) {
              if (!incomingKeys.has(k)) {
                callBefore();
                mutated = true;
                node.remove();
                state.nodesByKey.delete(k);
                state.turnsByKey.delete(k);
                state.turnDataByKey.delete(k);
              }
            }
            state.turnsBySeq.clear();
            state.turnDataBySeq.clear();
            state.nodesBySeq.clear();
            state.lastSeq = -1;
            for (const turn of incoming) {
              const key = turn.subject || `seq:${turn.seq}`;
              state.turnDataBySeq.set(turn.seq, turn);
              state.turnsBySeq.set(turn.seq, state.turnsByKey.get(key));
              state.nodesBySeq.set(turn.seq, state.nodesByKey.get(key));
              if (typeof turn.seq === 'number' && turn.seq > state.lastSeq) state.lastSeq = turn.seq;
            }
          } else {
            for (const turn of incoming) {
              const key = turn.subject || `seq:${turn.seq}`;
              state.turnDataByKey.set(key, turn);
              state.turnDataBySeq.set(turn.seq, turn);
              const prevSig = state.turnsByKey.get(key);
              const sig = JSON.stringify(turn);
              if (prevSig === sig) continue;
              callBefore();
              mutated = true;
              state.turnsByKey.set(key, sig);
              state.turnsBySeq.set(turn.seq, sig);
              const existing = state.nodesByKey.get(key) || state.nodesBySeq.get(turn.seq) || null;
              const node = patchTurnNode(existing, sid, turn, patchCtx);
              if (!existing) {
                turnsList.append(node);
              }
              state.nodesByKey.set(key, node);
              state.nodesBySeq.set(turn.seq, node);
              if (typeof turn.seq === 'number' && turn.seq > state.lastSeq) state.lastSeq = turn.seq;
            }
          }
          if (state.pendingJump && state.pendingJump.sessionId === sid) {
            performJump(state.pendingJump);
          } else if (state.follow) {
            setScrollTopProgrammatic(viewport.scrollHeight);
          }
          if (mutated) {
            paintAllTurnMarks();
            try {
              callbacks.afterPatch?.({
                viewport,
                turnsList,
                sessionId: sid,
                follow: state.follow,
                followed: state.follow,
              });
            } catch (_) {}
          }
          if (data.has_more && respEngine !== 'opencode') {
            if (mySeq === state.pollSeq) {
              state.convBusy = false;
              state.activePollSid = null;
            }
            void poll(true);
            return;
          }
        }
        await marksPromise;
        if (marksError && !state.destroyed && sid === state.selectedId) {
          setStatus('Marks read failed (displayed marks may be stale): ' + (marksError?.message || String(marksError)));
        }
      } catch (err) {
        if (state.destroyed || sid !== state.selectedId || mySeq !== state.pollSeq) return;
        if (err && err.status === 409 && (err.data?.error === 'position_unknown' || /position_unknown/.test(err.message || ''))) {
          state.readPosition = null;
          state.lastSeq = -1;
          state.resetEpoch = null;
          if (!state.reloadingAfter409) {
            state.reloadingAfter409 = true;
            if (mySeq === state.pollSeq) {
              state.convBusy = false;
              state.activePollSid = null;
            }
            void poll(true);
            return;
          }
          setStatus('Conversation position reset failed: position_unknown');
        } else if (err && err.unavailable) {
          setStatus(M.UNAVAIL_MSG, { unavailable: true });
        } else if (err && err.status === 404) {
          setStatus(`Session ${sid} not found in live stores or archive.`);
        } else {
          setStatus('V2 read error: ' + (err?.message || String(err)));
        }
      } finally {
        if (mySeq === state.pollSeq) {
          state.convBusy = false;
          state.activePollSid = null;
        }
      }
    }

    function closeRename() {
      renameForm.hidden = true;
      titleEl.hidden = false;
    }

    function setSession(rawId, { force = false } = {}) {
      const canonical = M.extractId(rawId);
      if (!canonical) {
        setStatus('Could not find a session ID (cc-…, ses_…, agy-…, or UUID).');
        return;
      }
      if (!force && canonical === state.selectedId) {
        paintManagersDropdown();
        if (!state.convBusy) void poll(true);
        return;
      }
      if (state.pendingJump && state.pendingJump.sessionId !== canonical) {
        state.pendingJump = null;
      }
      clearUndoOffer();
      state.selectedId = canonical;
      state.selectedSession = null;
      state.engine = null;
      state.copy = null;
      state.readPosition = null;
      state.reloadingAfter409 = false;
      state.rev = 0;
      state.resetEpoch = null;
      state.lastSeq = -1;
      state.pollSeq += 1;
      state.convBusy = false;
      state.activePollSid = null;
      state.turnsByKey.clear();
      state.turnDataByKey.clear();
      state.nodesByKey.clear();
      state.turnsBySeq.clear();
      state.turnDataBySeq.clear();
      state.nodesBySeq.clear();
      copyChip.hidden = true;
      state.sessionMarksLoadedFor = null;
      closeRename();
      marksClient.closeTagPopover();
      turnsList.replaceChildren();
      paintContext(null);
      paintSessionMarksHeader();
      updateUnreadSummary();
      setFollow(true);
      paintManagersDropdown();
      setStatus(`Loading ${canonical}…`);
      void poll(true);
    }

    function selectSession(rawId, notifyHost = true) {
      const canonical = M.extractId(rawId);
      if (!canonical) return;
      setSession(canonical);
      if (notifyHost && typeof callbacks.onSelectSession === 'function') {
        callbacks.onSelectSession(canonical);
      }
    }

    // Flush any prose deferred during an active browser text selection once the selection collapses.
    const onSelectionChange = () => {
      if (state.destroyed) return;
      for (const el of state.nodesBySeq.values()) {
        const proseEl = el._v2Slots?.proseEl;
        if (proseEl && Object.prototype.hasOwnProperty.call(proseEl, '_v2DeferredText')) {
          if (!hasSelectionInside(doc, proseEl)) {
            paintProseSlot(doc, proseEl, proseEl._v2DeferredText, {
              onOpenView: callbacks.onOpenView,
              onOpenDecision: callbacks.onOpenDecision,
            });
          }
        }
      }
    };
    doc.addEventListener('selectionchange', onSelectionChange);

    // Re-pin scroll-bottom when outdoor glare mode toggles while Following.
    const onGlare = () => {
      if (!state.destroyed && state.follow) {
        setScrollTopProgrammatic(viewport.scrollHeight);
      }
    };
    win?.addEventListener?.('opc-glare', onGlare);

    // Wire controls.
    followBtn.onclick = () => setFollow(!state.follow);
    firstBtn.onclick = () => { setFollow(false); setScrollTopProgrammatic(0); };
    latestBtn.onclick = () => setFollow(true);
    thinkBtn.onclick = () => {
      state.thinkingAllOpen = !state.thinkingAllOpen;
      thinkBtn.setAttribute('aria-pressed', String(state.thinkingAllOpen));
      thinkBtn.textContent = state.thinkingAllOpen ? 'Thinking ▾' : 'Thinking ▸';
      for (const det of turnsList.querySelectorAll('.v2-thinking')) det.open = state.thinkingAllOpen;
    };

    if (showManagersDropdown) {
      mgrSelect.addEventListener('focus', () => void refreshManagers(false));
      mgrSelect.addEventListener('pointerdown', () => void refreshManagers(false));
      mgrSelect.addEventListener('change', () => {
        if (mgrSelect.value) selectSession(mgrSelect.value, true);
      });
    }

    renameBtn.onclick = () => {
      const sm = state.selectedId ? marksClient.getSessionMarks(state.selectedId) : {};
      titleEl.hidden = true;
      renameForm.hidden = false;
      renameInput.value = sm.name || '';
      renameInput.focus();
      renameInput.select();
    };
    renameCancel.onclick = () => closeRename();
    renameForm.onsubmit = async e => {
      e.preventDefault();
      if (!state.selectedId) return;
      const val = renameInput.value.trim();
      try {
        await marksClient.postMark({ subject: `session:${state.selectedId}`, kind: 'name', action: val ? 'set' : 'clear', value: val || null });
        closeRename();
      } catch (err) {
        setStatus('Rename failed: ' + err.message);
      }
    };
    starBtn.onclick = async () => {
      if (!state.selectedId) return;
      try { await marksClient.postMark({ subject: `session:${state.selectedId}`, kind: 'star', action: 'toggle' }); }
      catch (err) { setStatus('Session star failed: ' + err.message); }
    };
    pinBtn.onclick = async () => {
      if (!state.selectedId) return;
      try { await marksClient.postMark({ subject: `session:${state.selectedId}`, kind: 'showcase', action: 'toggle' }); }
      catch (err) { setStatus('Session pin failed: ' + err.message); }
    };
    tagBtn.onclick = e => {
      e.stopPropagation();
      if (!state.selectedId) return;
      const subj = `session:${state.selectedId}`;
      marksClient.openTagPopover(tagBtn, subj, 'Session tags', {
        getTags: () => marksClient.getSessionMarks(state.selectedId).tags || [],
        onError: err => setStatus('Tag write failed: ' + err.message),
      });
    };

    unreadPill.onclick = () => {
      const seqs = [...state.turnDataBySeq.keys()].sort((a, b) => a - b);
      for (const seq of seqs) {
        const t = state.turnDataBySeq.get(seq);
        if (isProseRound(t) && !isTurnRead(t.subject, t.ts)) {
          const node = state.nodesBySeq.get(seq);
          if (node) {
            setFollow(false);
            node.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
          }
          break;
        }
      }
    };

    markAllBtn.onclick = async () => {
      if (!state.selectedId || !isManagerSession()) return;
      const items = {};
      const restore = {};
      const tm = marksClient.getTurnMarks(state.selectedId);
      for (const t of state.turnDataBySeq.values()) {
        if (isProseRound(t) && !isTurnRead(t.subject, t.ts)) {
          items[t.subject] = true;
          const prevExplicit = tm[t.subject]?.read;
          restore[t.subject] = typeof prevExplicit === 'boolean' ? prevExplicit : null;
        }
      }
      const count = Object.keys(items).length;
      if (!count) return;
      const sidSnap = state.selectedId;
      try {
        await marksClient.postMark({ action: 'batch_read', session: sidSnap, items });
        showUndoOffer(`Marked ${count} read`, async () => {
          await marksClient.postMark({ action: 'batch_read', session: sidSnap, items: restore });
        });
      } catch (err) {
        setStatus('Mark all read failed: ' + err.message);
      }
    };

    const clearProgScrollOnUser = () => {
      if (state.programmaticScroll) {
        state.programmaticScroll = false;
        if (state.progScrollTimer) {
          win.clearTimeout(state.progScrollTimer);
          state.progScrollTimer = null;
        }
      }
    };
    viewport.addEventListener('wheel', clearProgScrollOnUser, { passive: true });
    viewport.addEventListener('touchstart', clearProgScrollOnUser, { passive: true });
    viewport.addEventListener('pointerdown', clearProgScrollOnUser, { passive: true });

    viewport.addEventListener('scroll', () => {
      if (state.programmaticScroll) return;
      const atBottom = viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight <= 24;
      if (state.follow && !atBottom) setFollow(false);
      else if (!state.follow && atBottom) setFollow(true);
    }, { passive: true });

    const unsubMarks = marksClient.subscribe(ev => {
      if (state.destroyed) return;
      if (ev.type === 'availability') {
        if (ev.unavailable) setStatus(ev.message || M.UNAVAIL_MSG, { unavailable: true });
        else if (statusBar.dataset.level === 'unavailable') setStatus('');
      } else if (ev.type === 'managers') {
        paintManagersDropdown();
      } else if (ev.type === 'managers_error') {
        setStatus(ev.message || 'Managers refresh failed.');
      } else if (ev.type === 'session_marks' && ev.sessionId === state.selectedId) {
        paintSessionMarksHeader();
        paintAllTurnMarks();
        marksClient.refreshTagPopover();
      } else if (ev.type === 'marks') {
        if (state.selectedId) {
          paintSessionMarksHeader();
          paintAllTurnMarks();
          marksClient.refreshTagPopover();
        }
      }
    });

    const onVisChange = () => {
      if (!doc.hidden && state.visible && !state.destroyed) {
        void refreshManagers(false);
        if (state.selectedId) void poll(true);
      }
    };
    doc.addEventListener('visibilitychange', onVisChange);

    const timer = win.setInterval(() => {
      if (!state.destroyed && state.visible && !doc.hidden && state.selectedId) {
        void poll(false);
      }
    }, pollIntervalMs);

    if (showManagersDropdown) void refreshManagers(true);
    if (options.sessionId) setSession(options.sessionId);

    return {
      root,
      viewport,
      turnsList,
      setSession,
      jumpToTurn: performJump,
      jumpLatest: () => setFollow(true),
      setFollow,
      setVisible(vis) {
        state.visible = !!vis;
        if (state.visible && !state.destroyed) {
          void refreshManagers(false);
          if (state.selectedId) void poll(true);
        }
      },
      refresh: (force = true) => poll(force),
      refreshManagers,
      setStatus,
      setRoundsOpenState(on) {
        state.roundsOpen = !!on;
        if (roundsToggleBtn) roundsToggleBtn.setAttribute('aria-pressed', String(state.roundsOpen));
      },
      getState: () => ({ selectedId: state.selectedId, follow: state.follow, turnCount: state.turnDataBySeq.size, rev: state.rev }),
      destroy() {
        state.destroyed = true;
        clearUndoOffer();
        if (state.progScrollTimer) {
          win.clearTimeout(state.progScrollTimer);
          state.progScrollTimer = null;
        }
        win.clearInterval(timer);
        unsubMarks();
        doc.removeEventListener('selectionchange', onSelectionChange);
        doc.removeEventListener('visibilitychange', onVisChange);
        win?.removeEventListener?.('opc-glare', onGlare);
        root.remove();
      },
    };
  }

  globalThis.opcV2Conversation = Object.freeze({
    mountV2Conversation,
    patchTurnNode,
  });
})();
