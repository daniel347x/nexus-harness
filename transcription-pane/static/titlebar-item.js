/* 🧬 The one compact amber title-bar item (titlebar-item.js): the shared mount behind the Manager App's title-bar
   items — ↻ the old-server/new-page restart notice (page-source.js), 💾 the WSL backup warning (backup-warning.js)
   and 🧬 runtime compatibility (native-warning.js). On desktop it is a compact one-line button right of
   #pane-toggles that expands its row in a fixed overlay, so it takes no vertical space and never pushes the panes
   down; each item inserts after the last title-bar box already there, so mount order is left-to-right order. On /m,
   where there is no #pane-toggles, it mounts the row directly after [data-claude-login-header] for the phone warning
   strip to present in its own overlay; an item that names a button of /m's own (sheetTrigger, away-mode.js) mounts
   its row in a pop-up that button opens instead, and takes no room on the page. This file carries the ONE copy of
   positionPanel, setOpen and the click, pointerdown, Escape, resize, scroll and blur listeners; the items carry only
   what their row says. It never acts, never polls and never mounts itself: each item calls mount() from its own ready
   hook. */
'use strict';

(function (root) {
  // Every box this mount creates carries this empty attribute, which is how a later item finds the column of boxes
  // already in the header: it inserts after the last consecutive one, never between two of them.
  const BOX = 'data-titlebar-item';

  // @beacon[
  //   id=opc-pane@OCTitleBarItem.mount,
  //   slice_labels=opc-pane,opc-backup,opc-runtime-code,opc-runtime-compat,
  //   kind=ast,
  //   comment=The one compact amber title-bar item: a button right of #pane-toggles with a fixed overlay, no vertical space; on /m a row for the phone warning stack, or, when the item names a button of the page (sheetTrigger: the Mail hold item in /m's top ⋯ menu), the same row in a modal that button opens (mountSheet),
  // ]
  function mount(doc, { key, closedText, openText, closedTitle, openTitle, label, sheetTrigger }) {
    const toggles = doc.querySelector('#pane-toggles');
    const anchor = toggles || doc.querySelector('[data-claude-login-header]');
    if (!anchor || doc.querySelector('[data-' + key + ']')) return null;
    const opener = !toggles && sheetTrigger ? doc.querySelector(sheetTrigger) : null;
    if (opener) return mountSheet(doc, opener, { key, label });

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

  // @beacon[
  //   id=opc-pane@OCTitleBarItem.mountSheet,
  //   slice_labels=opc-pane,opc-away,
  //   kind=ast,
  //   comment=The /m form of an item that has its own button there: one native modal dialog on the body holding the item's row, opened by that button and closed by Close, Escape or a tap outside, focus going back to where it was. setCaption writes the item's current words on the button. Nothing sits on the page while it is closed,
  // ]
  function mountSheet(doc, trigger, { key, label }) {
    const box = doc.createElement('dialog');
    box.id = key + '-panel';
    box.className = 'titlebar-sheet';
    box.setAttribute('data-' + key, '');
    box.setAttribute('aria-label', label);
    const head = doc.createElement('div'), title = doc.createElement('strong'), close = doc.createElement('button');
    head.className = 'titlebar-sheet-head';
    title.textContent = label;
    close.type = 'button';
    close.textContent = 'Close';
    close.setAttribute('data-titlebar-sheet-close', '');
    head.append(title, close);
    const panel = doc.createElement('div');
    panel.className = 'titlebar-sheet-body';
    panel.setAttribute('data-' + key + '-panel', '');
    panel.setAttribute('aria-live', 'polite');
    box.append(head, panel);
    doc.body.append(box);
    trigger.setAttribute('aria-controls', box.id);
    trigger.setAttribute('aria-expanded', 'false');

    function setOpen(next) {
      const value = Boolean(next);
      if (value === box.open) return;
      if (value) box.showModal(); else box.close();
      trigger.setAttribute('aria-expanded', String(value));
    }
    trigger.addEventListener('click', () => setOpen(true));
    close.addEventListener('click', () => setOpen(false));
    // The dialog itself has no padding, so a click whose target is the dialog landed on its backdrop.
    box.addEventListener('click', event => { if (event.target === box) setOpen(false); });
    box.addEventListener('close', () => trigger.setAttribute('aria-expanded', 'false'));  // Escape closes it natively

    return {
      box, trigger, panel, setOpen, compact: false,
      show(row) { panel.replaceChildren(row); },
      hide() { setOpen(false); panel.replaceChildren(); },
      setCaption(text) { (trigger.querySelector('[data-titlebar-caption]') || trigger).textContent = text; },
    };
  }

  function indexOf(list, node) {
    for (let i = 0; i < list.length; i++) if (list[i] === node) return i;
    return -1;
  }

  const api = { mount };
  root.OCTitleBarItem = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
