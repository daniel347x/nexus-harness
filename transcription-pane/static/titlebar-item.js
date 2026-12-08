/* 🧬 The one compact amber title-bar item (titlebar-item.js): the shared mount behind the Manager App's title-bar
   items — ↻ the old-server/new-page restart notice (page-source.js), 💾 the WSL backup warning (backup-warning.js)
   and 🧬 runtime compatibility (native-warning.js). On desktop it is a compact one-line button right of
   #pane-toggles that expands its row in a fixed overlay, so it takes no vertical space and never pushes the panes
   down; each item inserts after the last title-bar box already there, so mount order is left-to-right order. On /m,
   where there is no #pane-toggles, it mounts the row directly after [data-claude-login-header] for the phone warning
   strip to present in its own overlay. This file carries the ONE copy of positionPanel, setOpen and the click,
   pointerdown, Escape, resize, scroll and blur listeners; the items carry only what their row says. It never acts,
   never polls and never mounts itself: each item calls mount() from its own ready hook. */
'use strict';

(function (root) {
  // Every box this mount creates carries this empty attribute, which is how a later item finds the column of boxes
  // already in the header: it inserts after the last consecutive one, never between two of them.
  const BOX = 'data-titlebar-item';

  // @beacon[
  //   id=opc-pane@OCTitleBarItem.mount,
  //   slice_labels=opc-pane,opc-backup,opc-runtime-code,opc-runtime-compat,
  //   kind=ast,
  //   comment=The one compact amber title-bar item: a button right of #pane-toggles with a fixed overlay, no vertical space; on /m a row for the phone warning stack,
  // ]
  function mount(doc, { key, closedText, openText, closedTitle, openTitle, label }) {
    const toggles = doc.querySelector('#pane-toggles');
    const anchor = toggles || doc.querySelector('[data-claude-login-header]');
    if (!anchor || doc.querySelector('[data-' + key + ']')) return null;

    const compact = Boolean(toggles);
    const box = doc.createElement('div');
    box.className = compact ? 'backup-warning backup-warning-bar' : 'claude-login-header backup-warning';
    box.setAttribute('data-' + key, '');
    box.setAttribute(BOX, '');
    box.setAttribute('aria-live', 'polite');
    box.hidden = true;

    let trigger = null, panel = null, open = false;
    const win = doc.defaultView || (typeof window !== 'undefined' ? window : null);

    // The cursor rule: directly after #pane-toggles when nothing else is there, otherwise after the last box of the
    // column already inserted, so page source → backup → runtime compatibility reads left to right in that order.
    // (`parentNode` is the DOM's; the unit tests' doubles carry `parent`.)
    const parent = anchor.parentNode || anchor.parent || null;
    const siblings = (parent && parent.children) || [];
    let cursor = anchor;
    for (let i = indexOf(siblings, anchor) + 1; i > 0 && i < siblings.length; i++) {
      const node = siblings[i];
      if (!node || typeof node.getAttribute !== 'function' || node.getAttribute(BOX) === null) break;
      cursor = node;
    }
    cursor.after(box);

    function positionPanel() {
      if (!compact || !open || !trigger || !panel || typeof trigger.getBoundingClientRect !== 'function') return;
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
      if (!compact || !trigger || !panel) return;
      const value = Boolean(next) && !box.hidden;
      if (open === value && panel.hidden === !value) return;
      open = value;
      trigger.setAttribute('aria-expanded', String(open));
      trigger.textContent = open ? openText : closedText;
      trigger.title = open ? openTitle : closedTitle;
      panel.hidden = !open;
      if (open) positionPanel();
      if (!open && focusTrigger) trigger.focus?.({ preventScroll: true });
    }

    if (compact) {
      const panelId = key + '-panel';
      trigger = doc.createElement('button');
      trigger.type = 'button';
      trigger.className = 'mini backup-warning-toggle';
      trigger.setAttribute('data-' + key + '-toggle', '');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.setAttribute('aria-haspopup', 'true');
      trigger.setAttribute('aria-controls', panelId);
      trigger.textContent = closedText;
      trigger.title = closedTitle;
      panel = doc.createElement('div');
      panel.id = panelId;
      panel.className = 'backup-warning-panel';
      panel.setAttribute('data-' + key + '-panel', '');
      panel.setAttribute('role', 'region');
      panel.setAttribute('aria-label', label);
      panel.hidden = true;
      box.append(trigger, panel);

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
    }

    // show(row): the item's one row, mounted in the overlay on desktop and directly in the box on /m. replaceChildren,
    // never append: one row per item, whatever a poll paints.
    function show(row) {
      box.hidden = false;
      if (compact) {
        panel.replaceChildren(row);
        if (open) positionPanel();
      } else {
        box.replaceChildren(row);
      }
    }

    // hide(): closed, cleared and out of the title bar again.
    function hide() {
      if (compact) {
        setOpen(false);
        panel.replaceChildren();
      } else {
        box.replaceChildren();
      }
      box.hidden = true;
    }

    return compact
      ? { box, trigger, panel, setOpen, show, hide, compact }
      : { box, setOpen, show, hide, compact };
  }

  function indexOf(list, node) {
    for (let i = 0; i < list.length; i++) if (list[i] === node) return i;
    return -1;
  }

  const api = { mount };
  root.OCTitleBarItem = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
