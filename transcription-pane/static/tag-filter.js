// Browser-only tag selections: plain ids are OR, +id is AND, and !id is NOT.
// The caller keeps its existing storage key and its Untagged token; assignments never contain these tokens.

// @beacon[
//   id=opc-marks@createTagFilter,
//   slice_labels=opc-pane,opc-marks,opc-view,opc-v2-rounds,
//   kind=ast,
//   comment=Owns browser tag selection tokens and the sole any-OR all-AND no-NOT predicate for View and Rounds on every host. Retains each caller's legacy Untagged token and storage array. One chip gesture and menu owner offers AND and NOT without writing tag assignments or saved views.,
// ]
export function createTagFilter(tokens = [], {untagged = '-'} = {}) {
  const selection = new Set(tokens);
  let menu = null;
  const token = (id, mode) => (mode === 'not' ? '!' : mode === 'and' ? '+' : '') + id;
  const modeOf = id => selection.has(token(id, 'not')) ? 'not'
    : selection.has(token(id, 'and')) ? 'and' : selection.has(id) ? 'or' : '';
  function remove(id) {
    let changed = false;
    for (const mode of ['or', 'and', 'not']) changed = selection.delete(token(id, mode)) || changed;
    return changed;
  }
  function choose(id, mode = 'or') {
    if (id === '') { selection.clear(); return; }
    const on = selection.has(token(id, mode));
    remove(id);
    if (!on) selection.add(token(id, mode));
  }
  function prune(defs) {
    let changed = false;
    for (const value of selection) {
      const id = value.startsWith('!') || value.startsWith('+') ? value.slice(1) : value;
      if (value !== untagged && !defs.has(id)) { selection.delete(value); changed = true; }
    }
    return changed;
  }
  function matches(tags, {keepOr = false} = {}) {
    const have = new Set(tags || []);
    let hasOr = false, anyOr = false;
    for (const value of selection) {
      if (value.startsWith('!')) {
        if (have.has(value.slice(1))) return false;
      } else if (value.startsWith('+')) {
        if (!have.has(value.slice(1))) return false;
      } else {
        hasOr = true;
        if (value === untagged ? have.size === 0 : have.has(value)) anyOr = true;
      }
    }
    return keepOr || !hasOr || anyOr;
  }
  function openMenu(id, anchor, name, changed) {
    const doc = anchor.ownerDocument, win = doc.defaultView;
    if (!menu || menu.ownerDocument !== doc) {
      menu?.remove();
      menu = doc.createElement('div');
      menu.className = 'opc-tag-filter-menu opc-tags-not-menu';
      menu.setAttribute('popover', 'auto');
      menu.setAttribute('role', 'dialog');
      menu.setAttribute('aria-label', 'Tag filter: AND or NOT');
      Object.assign(menu.style, {position: 'fixed', inset: 'auto', margin: '0', padding: '8px',
        maxWidth: 'calc(100vw - 16px)', boxSizing: 'border-box', border: '1px solid #71819a',
        borderRadius: '10px', background: '#202837', color: '#fff', boxShadow: '0 6px 24px #0009'});
      doc.body.append(menu);
    }
    menu.replaceChildren();
    for (const mode of ['and', 'not']) {
      const button = doc.createElement('button');
      button.type = 'button';
      button.className = mode === 'and' ? 'opc-tags-and-toggle' : 'opc-tags-not-toggle';
      button.dataset.filterMode = mode;
      button.textContent = (modeOf(id) === mode ? (mode === 'and' ? 'Clear AND' : 'Stop excluding')
        : mode === 'and' ? '+ AND' : '− NOT') + ' “' + name + '”';
      button.title = mode === 'and' ? 'Require this tag as well as every other AND tag'
        : 'Hide every item carrying this tag, whatever other tags it has';
      Object.assign(button.style, {display: 'block', width: '100%', minHeight: '38px', padding: '6px 10px',
        margin: '3px 0', border: '1px ' + (mode === 'and' ? 'solid #78dfb3' : 'dashed #ff938c'),
        borderRadius: '8px', background: 'transparent', color: mode === 'and' ? '#a5f1d0' : '#ffb5af',
        font: 'inherit', textAlign: 'left', cursor: 'pointer'});
      button.addEventListener('click', () => { choose(id, mode); menu.hidePopover(); changed(); });
      menu.append(button);
    }
    if (!menu.matches(':popover-open')) menu.showPopover({source: anchor});
    const r = anchor.getBoundingClientRect(), p = menu.getBoundingClientRect();
    const viewport = win.visualViewport, left = viewport?.offsetLeft || 0, top = viewport?.offsetTop || 0;
    const width = viewport?.width || win.innerWidth, height = viewport?.height || win.innerHeight;
    menu.style.left = Math.max(left + 8, Math.min(r.left, left + width - p.width - 8)) + 'px';
    menu.style.top = Math.max(top + 8, Math.min(r.bottom + 4, top + height - p.height - 8)) + 'px';
  }
  function wire(button, id, {name, changed}) {
    let hold = null, swallow = false;
    const win = button.ownerDocument.defaultView;
    const cancel = () => { if (hold) win.clearTimeout(hold.timer); hold = null; };
    button.addEventListener('click', event => {
      if (swallow) { swallow = false; event.preventDefault(); event.stopPropagation(); return; }
      choose(id); changed();
    });
    if (!id || id === untagged) return;
    const open = () => openMenu(id, button, name(), changed);
    button.addEventListener('contextmenu', event => { event.preventDefault(); if (!hold) open(); });
    button.addEventListener('pointerdown', event => {
      swallow = false;
      if (event.pointerType === 'mouse' || event.button > 0) return;
      cancel();
      hold = {x: event.clientX, y: event.clientY, ready: false};
      hold.timer = win.setTimeout(() => { if (hold) hold.ready = true; }, 500);
    });
    button.addEventListener('pointermove', event => {
      if (hold && Math.hypot(event.clientX - hold.x, event.clientY - hold.y) > 10) cancel();
    });
    button.addEventListener('pointercancel', cancel);
    button.addEventListener('pointerup', event => {
      const ready = hold?.ready; cancel();
      if (ready) { swallow = true; event.preventDefault(); open(); }
    });
  }
  return {selection, modeOf, choose, remove, prune, matches, wire,
    dispose() { menu?.remove(); menu = null; }};
}
