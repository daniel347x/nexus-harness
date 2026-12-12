/* Manager App v2 thin standalone shell (:9912).
 * Programs, Conversation, and Rounds mount the exact shared direct-mount modules
 * (v2-marks-client.js, v2-programs-pane.js, v2-conversation-core.js, v2-rounds-pane.js)
 * with zero duplicated pane code and zero embed iframes.
 */
(() => {
  'use strict';

  const M = globalThis.opcV2Marks;
  if (!M) return;

  const $ = id => document.getElementById(id);
  const params = new URLSearchParams(location.search);
  const marksClient = M.createMarksClient({ doc: document });

  let programsCtrl = null;
  let convCtrl = null;
  let roundsCtrl = null;

  const state = {
    selectedId: null,
    roundsOpen: false,
  };

  function setStatus(msg) {
    if (convCtrl && msg) convCtrl.setStatus(msg);
  }

  function chooseSession(rawId) {
    const sid = M.extractId(rawId);
    if (!sid) return;
    state.selectedId = sid;
    if (programsCtrl) programsCtrl.setActiveSession(sid);
    if (convCtrl) convCtrl.setSession(sid);
    if (roundsCtrl) roundsCtrl.setSession(sid);
    if (location.hash !== '#' + sid) {
      try { history.replaceState(null, '', '#' + sid); } catch (_) {}
    }
  }

  function setStandaloneRoundsOpen(on) {
    state.roundsOpen = !!on;
    const pane = $('v2-rounds-pane');
    if (pane) pane.hidden = !state.roundsOpen;
    document.body.classList.toggle('rounds-open', state.roundsOpen);
    if (convCtrl) convCtrl.setRoundsOpenState(state.roundsOpen);
    if (roundsCtrl) roundsCtrl.setVisible(state.roundsOpen);
  }

  function wire() {
    const notifyNewSession = kind => {
      const target = location.port === '9911' ? '/' : 'http://127.0.0.1:9911/';
      setStatus(`New ${kind === 'sub' ? 'sub-session' : 'Manager session'} creation runs through the Manager App (${target}).`);
    };

    if (globalThis.opcV2Programs && $('v2-programs-host')) {
      programsCtrl = globalThis.opcV2Programs.mountV2Programs($('v2-programs-host'), {
        marksClient,
        mode: 'standalone',
        showPasteForm: true,
        showNewButtons: false,
        callbacks: {
          onSelectSession: sid => chooseSession(sid),
          onNewSession: notifyNewSession,
        },
      });
    }

    if (globalThis.opcV2Conversation && $('v2-conv-host')) {
      convCtrl = globalThis.opcV2Conversation.mountV2Conversation($('v2-conv-host'), {
        marksClient,
        showManagersDropdown: true,
        showPasteForm: false,
        showNewButtons: true,
        showRoundsToggle: true,
        callbacks: {
          onSelectSession: sid => chooseSession(sid),
          onToggleRounds: () => setStandaloneRoundsOpen(!state.roundsOpen),
          onNewSession: notifyNewSession,
        },
      });
    }

    if (globalThis.opcV2Rounds && $('v2-rounds-host')) {
      roundsCtrl = globalThis.opcV2Rounds.mountV2Rounds($('v2-rounds-host'), {
        marksClient,
        visible: false,
        callbacks: {
          onJumpTurn: ({ sessionId, subject, seq }) => {
            if (sessionId) chooseSession(sessionId);
            if (convCtrl) convCtrl.jumpToTurn({
              sessionId: sessionId || state.selectedId,
              subject: subject || null,
              seq: typeof seq === 'number' ? seq : null,
            });
          },
          onJumpLatest: () => {
            if (convCtrl) convCtrl.jumpLatest();
          },
        },
      });
    }

    const initialSid = params.get('sid') || (location.hash ? location.hash.slice(1) : '');
    if (initialSid) chooseSession(initialSid);
    window.addEventListener('hashchange', () => {
      const h = location.hash ? location.hash.slice(1) : '';
      if (h) chooseSession(h);
    });
  }

  wire();
})();
