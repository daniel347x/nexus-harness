/* One presentation owner for the phone header's existing warning rows. Warning modules still own
   their conditions, grace periods, text and actions. Mount a .claude-login-warning anywhere inside
   data-phone-warning-list to join; source hidden attributes, not the stack's CSS, decide membership. */
'use strict';

(() => {
  // @beacon[
  //   id=opc-pane@mountPhoneWarningStack,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Owns the phone header warning disclosure over the existing live rows without cloning or moving their actions. Two or more start as the newest warning's single headline and a counted bell; expansion scrolls every row. Credential keys retain arrival order across source repaints and cleared warnings leave immediately. Private renewal forms remain reachable independently of the fold.,
  // ]
  function mountPhoneWarningStack(root) {
    const list = root.querySelector('[data-phone-warning-list]');
    const toggle = root.querySelector('[data-phone-warning-toggle]');
    if (!list || !toggle) return;
    let expanded = false, serial = 0;
    const arrivals = new Map();

    function sourceVisible(node) {
      for (; node && node !== list; node = node.parentElement) {
        if (node.hidden) return false;
      }
      return true;
    }

    function paint() {
      const rows = [...list.querySelectorAll('.claude-login-warning')].filter(sourceVisible);
      const keys = new Set();
      let newest = null, newestAt = -1;
      for (const row of rows) {
        // Monthly and annual warnings repaint together. Keep an existing credential's place rather
        // than treating its new DOM node as a new warning. Other warning types can use their own mode.
        const mode = row.getAttribute('data-login-mode');
        const key = mode ? mode + ':' + (row.getAttribute('data-login-label') || '') : row;
        keys.add(key);
        if (!arrivals.has(key)) arrivals.set(key, ++serial);
        if (arrivals.get(key) > newestAt) {
          newest = row;
          newestAt = arrivals.get(key);
        }
      }
      for (const key of arrivals.keys()) if (!keys.has(key)) arrivals.delete(key);
      const multiple = rows.length > 1;
      if (!multiple) expanded = false;
      root.dataset.multiple = String(multiple);
      root.dataset.expanded = String(expanded);
      rows.forEach(row => row.classList.toggle('phone-warning-covered', multiple && !expanded && row !== newest));
      toggle.hidden = !multiple;
      toggle.textContent = '🔔 ' + rows.length + (expanded ? ' ▴' : ' ▾');
      toggle.setAttribute('aria-label', (expanded ? 'Collapse ' : 'Expand ') + rows.length + ' warnings');
      toggle.setAttribute('aria-expanded', String(expanded));
      // The private form is not itself a warning and must survive even if its warning clears.
      root.hidden = !rows.length && ![...list.querySelectorAll('.claude-renewal-panel')].some(sourceVisible);
    }

    toggle.addEventListener('click', () => {
      expanded = !expanded;
      paint();
      list.scrollTop = 0;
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
