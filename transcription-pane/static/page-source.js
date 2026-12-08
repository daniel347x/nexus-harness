/* ↻ Manager App published-source runtime helper (page-source.js):
   1. Exports opcSource.frameUrl(url) so embedded iframes pin the host document's stamped
      <meta name="opc-companion-commit"> and <meta name="opc-nexus-commit"> via ?_c=&_n=
      (keeping one generation per post-activation tab across browser-only pushes).
   2. When the server holds an older startup page because server-executing Python and
      browser/NEXUS assets both changed (<meta name="opc-page-restart-required" content="1">),
      renders a compact expandable amber title-bar item right of #pane-toggles on desktop
      (reusing style.css .backup-warning-* overlay, zero vertical space) or an amber row
      inside #m-warning-list on /m (folded automatically by phone-warning-stack.js).
   Zero polling timers, zero extra HTTP requests; clears on the first reload after restart. */
'use strict';

(function (root) {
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
  //   comment=Mounts the Manager App old-server/new-page restart notice from stamped <meta> tags with zero polling timers or HTTP calls: on desktop (#pane-toggles present), inserts a compact amber toggle button right of #pane-toggles expanding a fixed overlay (click again, outside click, iframe focus, or Escape closes); on /m (no #pane-toggles), mounts an amber .claude-login-warning[data-login-mode="app-restart"] row after [data-claude-login-header] inside #m-warning-list; iframes have neither anchor so render no duplicate notice.,
  // ]
  function mount(doc) {
    const info = readMeta(doc);
    if (!info.restartRequired) return null;
    const toggles = doc.querySelector('#pane-toggles');
    const anchor = toggles || doc.querySelector('[data-claude-login-header]');
    if (!anchor || doc.querySelector('[data-page-source-warning]')) return null;

    const compact = Boolean(toggles);
    const box = doc.createElement('div');
    box.className = compact ? 'backup-warning backup-warning-bar' : 'claude-login-header backup-warning';
    box.setAttribute('data-page-source-warning', '');
    box.setAttribute('aria-live', 'polite');
    anchor.after(box);

    const row = buildRow(doc, info);
    if (!compact) {
      box.append(row);
      return { box, info };
    }

    let open = false;
    const win = doc.defaultView || (typeof window !== 'undefined' ? window : null);
    const panelId = 'page-source-panel';
    const trigger = doc.createElement('button');
    trigger.type = 'button';
    trigger.className = 'mini backup-warning-toggle';
    trigger.setAttribute('data-page-source-toggle', '');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.setAttribute('aria-haspopup', 'true');
    trigger.setAttribute('aria-controls', panelId);
    trigger.textContent = '↻ App restart needed ▾';
    trigger.title = 'Show changed server files and Manager App restart command';

    const panel = doc.createElement('div');
    panel.id = panelId;
    panel.className = 'backup-warning-panel';
    panel.setAttribute('data-page-source-panel', '');
    panel.setAttribute('role', 'region');
    panel.setAttribute('aria-label', 'Manager App restart details');
    panel.hidden = true;
    panel.append(row);
    box.append(trigger, panel);

    function positionPanel() {
      if (!open || typeof trigger.getBoundingClientRect !== 'function') return;
      const rect = trigger.getBoundingClientRect();
      const vw = doc.documentElement?.clientWidth || win?.innerWidth || 0;
      const vh = doc.documentElement?.clientHeight || win?.innerHeight || 0;
      const margin = 12;
      const top = Math.max(4, Math.round(rect.bottom + 4));
      panel.style.top = top + 'px';
      if (vh > top + 40) panel.style.maxHeight = Math.round(vh - top - margin) + 'px';
      if (vw > 0) {
        const width = Math.min(560, Math.max(200, vw - margin * 2));
        const left = Math.max(margin, Math.min(Math.round(rect.left), Math.round(vw - width - margin)));
        panel.style.left = left + 'px';
        panel.style.width = width + 'px';
      }
    }

    function setOpen(next, { focusTrigger = false } = {}) {
      const value = Boolean(next) && !box.hidden;
      if (open === value && panel.hidden === !value) return;
      open = value;
      trigger.setAttribute('aria-expanded', String(open));
      trigger.textContent = open ? '↻ App restart needed ▴' : '↻ App restart needed ▾';
      trigger.title = open ? 'Hide Manager App restart details' : 'Show changed server files and Manager App restart command';
      panel.hidden = !open;
      if (open) positionPanel();
      if (!open && focusTrigger) trigger.focus?.({ preventScroll: true });
    }

    trigger.addEventListener?.('click', event => {
      event?.stopPropagation?.();
      setOpen(!open);
    });
    const closeIfOutside = event => {
      if (!open) return;
      const target = event?.target;
      if (target && typeof box.contains === 'function' && box.contains(target)) return;
      if (target && (target === box || target === trigger || target === panel)) return;
      setOpen(false);
    };
    doc.addEventListener?.('pointerdown', closeIfOutside, true);
    doc.addEventListener?.('click', closeIfOutside, true);
    doc.addEventListener?.('keydown', event => {
      if (open && event?.key === 'Escape') {
        event.preventDefault?.();
        event.stopPropagation?.();
        setOpen(false, { focusTrigger: true });
      }
    }, true);
    win?.addEventListener?.('resize', positionPanel);
    win?.addEventListener?.('scroll', positionPanel, { passive: true });
    win?.addEventListener?.('blur', () => {
      if (open && doc.activeElement?.tagName === 'IFRAME') setOpen(false);
    });

    return { box, trigger, panel, setOpen, info };
  }

  const api = { readMeta, frameUrl, mount, RESTART_COMMAND };
  root.opcSource = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mount(document));
    else mount(document);
  }
})(typeof window !== 'undefined' ? window : globalThis);
