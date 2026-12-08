/* ↻ Manager App published-source runtime helper (page-source.js):
   1. Exports opcSource.frameUrl(url) so embedded iframes pin the host document's stamped
      <meta name="opc-companion-commit"> and <meta name="opc-nexus-commit"> via ?_c=&_n=
      (keeping one generation per post-activation tab across browser-only pushes).
   2. When the server holds an older startup page because server-executing Python and
      browser/NEXUS assets both changed (<meta name="opc-page-restart-required" content="1">),
      renders a compact expandable amber title-bar item right of #pane-toggles on desktop
      (through the shared titlebar-item.js mount, reusing style.css .backup-warning-* overlay,
      zero vertical space) or an amber row inside #m-warning-list on /m (folded automatically
      by phone-warning-stack.js).
   Zero polling timers, zero extra HTTP requests; clears on the first reload after restart. */
'use strict';

(function (root) {
  const shared = root.OCTitleBarItem || (typeof require === 'function' ? require('./titlebar-item.js') : null);
  const HEX40 = /^[0-9a-f]{40}$/;
  const RESTART_COMMAND = 'transcription-pane/start.sh restart --max 1800';

  function metaContent(doc, name) {
    if (!doc || typeof doc.querySelector !== 'function') return '';
    const el = doc.querySelector('meta[name="' + name + '"]');
    if (!el) return '';
    const value = typeof el.getAttribute === 'function' ? el.getAttribute('content') : el.content;
    return typeof value === 'string' ? value.trim() : (typeof el.content === 'string' ? el.content.trim() : '');
  }

  function validSha(value) {
    return typeof value === 'string' && HEX40.test(value) ? value : null;
  }

  function readMeta(doc) {
    const companionCommit = validSha(metaContent(doc, 'opc-companion-commit'));
    const nexusCommit = validSha(metaContent(doc, 'opc-nexus-commit'));
    const restartRequired = metaContent(doc, 'opc-page-restart-required') === '1';
    const latestCompanionCommit = validSha(metaContent(doc, 'opc-latest-companion-commit'));
    const latestNexusCommit = validSha(metaContent(doc, 'opc-latest-nexus-commit'));
    const rawFiles = metaContent(doc, 'opc-changed-server-files');
    const changedServerFiles = rawFiles
      ? rawFiles.split(',').map(s => s.trim()).filter(Boolean)
      : [];
    return {
      companionCommit,
      nexusCommit,
      restartRequired,
      latestCompanionCommit,
      latestNexusCommit,
      changedServerFiles,
    };
  }

  function frameUrl(url, doc = typeof document !== 'undefined' ? document : null) {
    if (typeof url !== 'string' || !url) return url;
    const info = readMeta(doc);
    if (!info.companionCommit) return url;
    const hashIdx = url.indexOf('#');
    const hash = hashIdx >= 0 ? url.slice(hashIdx) : '';
    const withoutHash = hashIdx >= 0 ? url.slice(0, hashIdx) : url;
    const qIdx = withoutHash.indexOf('?');
    const base = qIdx >= 0 ? withoutHash.slice(0, qIdx) : withoutHash;
    const params = new URLSearchParams(qIdx >= 0 ? withoutHash.slice(qIdx + 1) : '');
    params.set('_c', info.companionCommit);
    if (info.nexusCommit) params.set('_n', info.nexusCommit);
    return base + '?' + params.toString() + hash;
  }

  function buildRow(doc, info) {
    const row = doc.createElement('div');
    row.className = 'claude-login-warning';
    row.setAttribute('data-login-mode', 'app-restart');
    row.setAttribute('data-flashing', 'false');

    const words = doc.createElement('div');
    const title = doc.createElement('strong');
    title.textContent = '↻ Manager App restart needed';
    words.append(title);

    const summary = doc.createElement('div');
    summary.className = 'claude-login-dates';
    const parts = [];
    if (info.companionCommit && info.latestCompanionCommit) {
      parts.push('App running ' + info.companionCommit.slice(0, 8) + ' · newest ' + info.latestCompanionCommit.slice(0, 8));
    } else if (info.latestCompanionCommit) {
      parts.push('Newest published ' + info.latestCompanionCommit.slice(0, 8));
    }
    if (info.latestNexusCommit && info.nexusCommit && info.latestNexusCommit !== info.nexusCommit) {
      parts.push('NEXUS ' + info.nexusCommit.slice(0, 8) + ' → ' + info.latestNexusCommit.slice(0, 8));
    } else if (info.latestNexusCommit && !info.nexusCommit) {
      parts.push('NEXUS newest ' + info.latestNexusCommit.slice(0, 8));
    }
    summary.textContent = parts.length
      ? parts.join(' · ')
      : 'Server code and browser files both changed; reload after restarting the Manager App.';
    words.append(summary);

    const files = info.changedServerFiles || [];
    for (const file of files.slice(0, 4)) {
      const line = doc.createElement('div');
      line.className = 'claude-login-dates';
      line.textContent = 'Changed server file: ' + file;
      words.append(line);
    }
    if (files.length > 4) {
      const more = doc.createElement('div');
      more.className = 'claude-login-dates';
      more.textContent = 'and ' + (files.length - 4) + ' more';
      words.append(more);
    }

    const actions = doc.createElement('div');
    actions.className = 'claude-login-actions';
    const command = doc.createElement('code');
    command.textContent = RESTART_COMMAND;
    actions.append(command);

    row.append(words, actions);
    return row;
  }

  // @beacon[
  //   id=opc-pane@mountPageSource,
  //   slice_labels=opc-pane,opc-runtime-code,
  //   kind=ast,
  //   comment=Mounts the Manager App old-server/new-page restart notice from stamped <meta> tags with zero polling timers or HTTP calls, through the shared titlebar-item.js mount: on desktop a compact amber toggle button right of #pane-toggles expanding a fixed overlay (click again, outside click, iframe focus, or Escape closes); on /m an amber .claude-login-warning[data-login-mode="app-restart"] row after [data-claude-login-header] inside #m-warning-list; iframes have neither anchor so render no duplicate notice.,
  // ]
  function mount(doc) {
    const info = readMeta(doc);
    if (!info.restartRequired) return null;
    const item = shared.mount(doc, {
      key: 'page-source',
      closedText: '↻ App restart needed ▾',
      openText: '↻ App restart needed ▴',
      closedTitle: 'Show changed server files and Manager App restart command',
      openTitle: 'Hide Manager App restart details',
      label: 'Manager App restart details',
    });
    if (!item) return null;
    item.show(buildRow(doc, info));
    return item.compact
      ? { box: item.box, trigger: item.trigger, panel: item.panel, setOpen: item.setOpen, info }
      : { box: item.box, info };
  }

  const api = { readMeta, frameUrl, mount, RESTART_COMMAND };
  root.opcSource = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mount(document));
    else mount(document);
  }
})(typeof window !== 'undefined' ? window : globalThis);
