/* One presentation owner for the phone header's existing warning rows. Warning modules still own
   their conditions, grace periods, text and actions. Mount a .claude-login-warning anywhere inside
   data-phone-warning-list to join; source hidden attributes, not the stack's CSS, decide membership. */
'use strict';

(() => {
  // @beacon[
  //   id=opc-pane@mountPhoneWarningStack,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Keeps any number of phone warnings behind one amber count strip. Its fixed scrollable overlay shows the original cards newest first without cloning or moving actions; credential arrivals survive source repaints. A second tap, an outside press, iframe focus or Escape closes it. Private renewal forms open in the same overlay and remain reachable even after every warning clears.,
  // ]
  function mountPhoneWarningStack(root) {
    const list = root.querySelector('[data-phone-warning-list]');
    const toggle = root.querySelector('[data-phone-warning-toggle]');
    if (!list || !toggle) return;
    const doc = root.ownerDocument, win = doc.defaultView;
    let expanded = false, serial = 0;
    let panels = new Set();
    const arrivals = new Map();

    function sourceVisible(node) {
      for (; node && node !== list; node = node.parentElement) {
        if (node.hidden) return false;
      }
      return true;
    }

    function positionList() {
      if (!expanded) return;
      const viewport = win.visualViewport;
      const left = viewport?.offsetLeft || 0, top = viewport?.offsetTop || 0;
      const width = viewport?.width || doc.documentElement.clientWidth;
      const height = viewport?.height || win.innerHeight;
      const rect = toggle.getBoundingClientRect(), margin = 8;
      const panelWidth = Math.min(560, width - margin * 2);
      const panelTop = Math.max(top + margin, Math.min(rect.bottom + 4, top + height - 48));
      list.style.top = panelTop + 'px';
      list.style.left = Math.max(left + margin, Math.min(rect.left, left + width - panelWidth - margin)) + 'px';
      list.style.width = panelWidth + 'px';
      list.style.maxHeight = Math.max(0, Math.min(height * 0.6, top + height - panelTop - margin)) + 'px';
    }

    function paint() {
      const rows = [...list.querySelectorAll('.claude-login-warning')].filter(sourceVisible);
      const keys = new Set();
      for (const row of rows) {
        // Monthly and annual warnings repaint together. Keep an existing credential's place rather
        // than treating its new DOM node as a new warning. Other warning types can use their own mode.
        const mode = row.getAttribute('data-login-mode');
        const key = mode ? mode + ':' + (row.getAttribute('data-login-label') || '') : row;
        keys.add(key);
        if (!arrivals.has(key)) arrivals.set(key, ++serial);
        row.style.order = -arrivals.get(key);
      }
      for (const key of arrivals.keys()) if (!keys.has(key)) arrivals.delete(key);
      // Context's renewal controls use this same private form. Reveal a newly opened form even
      // when no warning is due; folding the overlay never closes or resets its source-owned flow.
      const nextPanels = new Set([...list.querySelectorAll('.claude-renewal-panel')].filter(sourceVisible));
      const openedPanel = [...nextPanels].find(panel => !panels.has(panel));
      if (openedPanel) expanded = true;
      panels = nextPanels;
      root.hidden = !rows.length && !panels.size;
      if (root.hidden) expanded = false;
      root.dataset.expanded = String(expanded);
      toggle.hidden = root.hidden;
      const caption = rows.length ? '⚠️ ' + rows.length + (rows.length === 1 ? ' warning' : ' warnings') : 'Claude renewal';
      toggle.textContent = caption + (expanded ? ' ▴' : ' ▾');
      toggle.setAttribute('aria-label', (expanded ? 'Hide ' : 'Show ') +
        (rows.length ? rows.length + (rows.length === 1 ? ' warning' : ' warnings') : 'Claude renewal'));
      toggle.setAttribute('aria-expanded', String(expanded));
      positionList();
      if (openedPanel) openedPanel.scrollIntoView({ block: 'nearest' });
    }

    function close({ focusToggle = false } = {}) {
      if (!expanded) return;
      const heldFocus = list.contains(doc.activeElement);
      expanded = false;
      paint();
      if (focusToggle || heldFocus) toggle.focus({ preventScroll: true });
    }

    toggle.addEventListener('click', () => {
      expanded = !expanded;
      paint();
      list.scrollTop = 0;
    });
    const closeIfOutside = event => { if (!root.contains(event.target)) close(); };
    doc.addEventListener('pointerdown', closeIfOutside, true);
    doc.addEventListener('click', closeIfOutside, true);
    doc.addEventListener('keydown', event => {
      if (expanded && event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close({ focusToggle: true });
      }
    }, true);
    win.addEventListener('resize', positionList);
    doc.addEventListener('scroll', positionList, { capture: true, passive: true });
    win.visualViewport?.addEventListener('resize', positionList);
    win.visualViewport?.addEventListener('scroll', positionList);
    win.addEventListener('blur', () => {
      if (doc.activeElement?.tagName === 'IFRAME') close();
    });
    // Observe only source membership changes, never the coverage class this owner writes. The
    // observer is scoped to the explicit mount point, not a page-wide warning discovery channel.
    new MutationObserver(paint).observe(list, {
      subtree: true, childList: true, attributes: true, attributeFilter: ['hidden'],
    });
    paint();
  }

  document.querySelectorAll('[data-phone-warning-stack]').forEach(mountPhoneWarningStack);
})();
