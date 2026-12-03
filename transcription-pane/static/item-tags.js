// 🏷 Shared tags in Rounds, ★ Starred and View's ★ Saved list, on desktop and phone: colour-coded
// tags on permanent item or view entity keys, catalogue-local filters, and the one panel that tags an entry and manages the
// tags (new, rename, recolour, delete, tag or untag the picked entries or everything the list shows). State, order, optimistic paint and the
// refresh cadence are opcMarks.kind('item-tags') — the one marks client over /api/marks/item-tags (marks.py
// ItemTagsKind, one Library document). Nothing is kept here but that kind's last answer and a catalogue display preference
// (positive and NOT chips, per device); picked entry keys and an interacted hover card are transient. A tag is tag:<id> → {name, color}; an item's tags are item:<item key> → {tags:
// [ids]}; saved views use the existing view:<root key> with that same value. No entity is copied. Each list consults this module where
// the page loads it (opcItemTags); without it, or on a pane server from before the kind (404: gone for good), the list
// is exactly as it was. Interface for the list: bar(doc, hooks), admits(key), signature(), chips(key, box, doc),
// edit(key, anchor, title), attach(list, hooks), decorate(key, node, slots), appearance(key), row(key, node), clearFilter(), offered().
(function () {
  'use strict';
  const KIND = 'item-tags', SELECT_KEY = 'pane_stars_tags_v1', STYLE_ID = 'opc-item-tags-style';
  const UNTAGGED = '-';  // the Untagged chip's place in the selection: never a tag id (ids are [a-z0-9]{4,24})
  // The palette, as marks.py ItemTagsKind.COLORS names it; the hues are this page's (one dark theme, glare included).
  const COLORS = [['red', '#ff6b61'], ['orange', '#ff9f43'], ['amber', '#ffd75e'], ['green', '#3fcf7a'], ['teal', '#2ec4b6'],
    ['cyan', '#4cc9f0'], ['blue', '#5b9dff'], ['purple', '#b48cff'], ['pink', '#ff7eb6'], ['gray', '#9aa5b5']];
  const NAME_MAX = 40;
  const entityKey = key => typeof key === 'string' && (key.startsWith('item:') || key.startsWith('view:'));
  const subjectOf = key => key?.startsWith('view:') ? 'saved view' : 'item';
  const defs = new Map();    // tag id → {id, name, color}
  const tagged = new Map();  // item or view entity key → tag ids; undefined ids are ignored by every reader
  const usage = new Map();   // tag id → how many items carry it, in every scope
  let ordered = [];          // the tags by name: the order of the bar, the panel and each row's chips
  let kind = null, wasUsable = false, wasOffered = false;
  let mount = null;          // this document's catalogue bar and transient picks; the caller owns its existing list
  const surfaces = new Map(); // existing rounds lists and their presentation callbacks, never another item index
  let opening = 0;           // the newest opener of the one panel, including one waiting for the kind's first read
  let panel = null;          // the one panel of this document, built on first use
  let entryMenu = null;      // the catalogue's ⋯ entrance, not another editor
  let editing = null;        // the panel's item stays under positive filters until Close; NOT always wins
  let pool = [], counts = new Map(), untagged = 0;  // pool: the keys the list's scope, kinds and text filter last admitted; the chips count from it
  let preferenceKey = SELECT_KEY;
  let selection = new Set(remembered());

  function remembered() {
    try { const kept = JSON.parse(localStorage.getItem(preferenceKey || SELECT_KEY)); return Array.isArray(kept) ? kept.filter(id => typeof id === 'string') : []; } catch (_) { return []; }
  }
  function recorded() { try { return localStorage.getItem(preferenceKey) !== null; } catch (_) { return false; } }
  function remember() {
    try { localStorage.setItem(preferenceKey, JSON.stringify([...selection])); } catch (_) { /* a display preference only */ }
  }
  // The kind joins the page's one marks cadence when either list mounts, or an item is edited directly.
  // A device that has shown tags before (its chip choice is on record, lit or not) asks as
  // this module loads instead, so the list's first paint already carries the chips and the filter: one pass, not two.
  // offered: asked for and not an older server; usable: a read has also succeeded (the tags are known).
  function marks() {
    if (!kind && globalThis.opcMarks?.kind) { kind = globalThis.opcMarks.kind(KIND); kind.subscribe(adopt); adopt(); }
    return kind;
  }
  const offered = () => !!kind && !kind.gone();
  const usable = () => offered() && kind.listKnown();
  const fold = text => String(text ?? '').split(/\s+/).filter(Boolean).join(' ').slice(0, NAME_MAX);
  const same = (a, b) => a.localeCompare(b, undefined, {sensitivity: 'base'}) === 0;
  const tagsOf = key => ordered.filter(tag => (tagged.get(key) || []).includes(tag.id));
  const filtering = () => usable() && selection.size > 0;

  // @beacon[
  //   id=opc-pane@opcItemTags.adopt,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Projects the one mixed item/view tags document and notifies existing catalogue and rounds painters by changed entity key. A definition change reaches every assignment carrying it. Catalogue counts and positive/NOT choices are local to that mount; rounds keep chronological membership. Deleted definitions prune both filter states. A 404 removes optional tagging presentation; transient failure keeps last-good tags.,
  // ]
  function adopt() {
    if (!kind) return;
    const wasFiltering = wasUsable && selection.size > 0;
    const entries = kind.gone() ? {} : kind.entries() || {};
    const nextDefs = new Map(), nextTagged = new Map(), changedTags = new Set(), changed = new Set();
    for (const [key, value] of Object.entries(entries)) {
      if (key.startsWith('tag:')) { if (value && typeof value.name === 'string') nextDefs.set(key.slice(4), {id: key.slice(4), name: value.name, color: value.color}); }
      else if (entityKey(key) && Array.isArray(value?.tags)) nextTagged.set(key, value.tags);
    }
    for (const id of new Set([...defs.keys(), ...nextDefs.keys()])) {
      const was = defs.get(id), now = nextDefs.get(id);
      if (!was || !now || was.name !== now.name || was.color !== now.color) changedTags.add(id);
    }
    for (const key of new Set([...tagged.keys(), ...nextTagged.keys()])) {
      const was = tagged.get(key) || [], now = nextTagged.get(key) || [];
      if (was.join() !== now.join() || was.some(id => changedTags.has(id))) changed.add(key);
    }
    defs.clear(); tagged.clear(); usage.clear();
    for (const [id, tag] of nextDefs) defs.set(id, tag);
    for (const [key, ids] of nextTagged) { tagged.set(key, ids); for (const id of ids) if (defs.has(id)) usage.set(id, (usage.get(id) || 0) + 1); }
    ordered = [...defs.values()].sort((a, b) => a.name.localeCompare(b.name, undefined, {sensitivity: 'base', numeric: true}) || a.id.localeCompare(b.id));
    const now = usable(), turned = now !== wasUsable, open = offered(), swung = open !== wasOffered;
    wasUsable = now; wasOffered = open;
    if (now) {
      let pruned = false;
      for (const id of [...selection]) if (id !== UNTAGGED && !defs.has(id.startsWith('!') ? id.slice(1) : id)) { selection.delete(id); pruned = true; }
      if (pruned || !recorded()) remember();  // the first usable answer puts this device's choice on record (marks, above)
    }
    if (!changed.size && !changedTags.size && !turned && !swung) return;
    // The list first: it reads its reading anchor before it writes, so the bar and the panel are written after it and
    // no layout is forced twice.
    recount();
    if (mount) mount.hooks.repaint(swung ? mount.hooks.shown() : [...changed], filtering() || wasFiltering);
    for (const owner of [...surfaces.values()]) {
      if (!owner.node.isConnected) { owner.dispose(); continue; }
      owner.hooks.changed(changed, turned || swung);
    }
    paintBar(); paintPanel();
  }

  // ---- the list's side: its filter, its bar and each row's chips
  // Any NOT tag wins, even over an open editor. With no positive chip, everything else is admitted. Untagged is
  // another positive alternative; undefined tag ids count as no tag, as they do everywhere in this module.
  function admits(key) {
    if (!filtering()) return true;
    let any = false, positive = false;
    for (const id of tagged.get(key) || []) if (defs.has(id)) {
      if (selection.has('!' + id)) return false;
      if (selection.has(id)) positive = true;
      any = true;
    }
    if (key === editing || positive || (!any && selection.has(UNTAGGED))) return true;
    for (const id of selection) if (!id.startsWith('!')) return false;
    return true;
  }
  // Changes exactly when the lit chips do (and '' while nothing filters), so the list knows to reconcile its membership.
  function signature() { return filtering() ? [...selection].sort().join(' ') : ''; }
  function appearance(key) { return usable() ? tagsOf(key).map(tag => tag.id + '\n' + tag.color + '\n' + tag.name).join('\n\n') : ''; }
  function ownerOf(anchor) {
    if (anchor && mount && (mount.node.contains(anchor) || mount.hooks.items.contains(anchor))) return mount;
    for (const owner of surfaces.values()) if (anchor && owner.node.contains(anchor)) return owner;
    return null;
  }
  // @beacon[
  //   id=opc-pane@opcItemTags.attach,
  //   slice_labels=opc-pane,opc-marks,opc-rounds,
  //   kind=ast,
  //   comment=Attaches another existing item list to the same tags kind and explicit click entrances. The caller keeps its stamped keys row painting membership and geometry. No hover opens a panel and no bar filter picker item index or transport is created. The one panel stays inside this surface's host so using it is not an outside press on Rounds.,
  // ]
  function attach(items, hooks) {
    let owner = surfaces.get(items);
    if (owner) { owner.hooks = {...owner.hooks, ...hooks}; return owner; }
    style(items.ownerDocument);
    marks();
    owner = {node: items, hooks: {items, ...hooks}, popupHost: items.parentElement};
    surfaces.set(items, owner);
    const unbind = bindEntries(owner);
    owner.dispose = () => {
      cancelHover(owner); unbind();
      if (panel?.owner === owner) closePanel();
      surfaces.delete(items);
    };
    return owner;
  }
  function clearFilter() {
    if (!selection.size) return false;
    selection.clear(); remember(); paintBar();
    return true;
  }
  function make(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    if (tag === 'button') node.type = 'button';
    return node;
  }
  const textOf = (node, value) => { if (node.textContent !== value) node.textContent = value; };
  const attrOf = (node, name, value) => { if (node.getAttribute(name) !== value) node.setAttribute(name, value); };
  // One tag as a pill: its colour dot, its name and, where given, a count or state after it.
  function pill(doc, cls, tagName = 'span') {
    const node = make(doc, tagName, 'opc-tag ' + cls);
    node.append(make(doc, 'span', 'opc-tag-dot'), make(doc, 'span', 'opc-tag-name'), make(doc, 'span', 'opc-tag-n'));
    return node;
  }
  function paintPill(node, name, color, n = '') {
    attrOf(node, 'data-tag-color', color || 'gray');
    textOf(node.children[1], name);
    textOf(node.children[2], n === '' ? '' : String(n));
  }
  // @beacon[
  //   id=opc-pane@opcItemTags.bar,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Mounts the shared catalogue bar and transient picker for Starred or saved views. Optional row/key/title getters adapt existing cards; a preference key isolates each catalogue's device choices. Positive chips OR and NOT wins; zero-count definitions stay visible in name order. Picked or shown keys feed the same partial bulk command and inverse Undo. The caller owns painting and membership. Disposal releases only this mount's listeners picks menus and card.,
  // ]
  function bar(doc, hooks) {
    style(doc);
    const choice = hooks.preferenceKey || SELECT_KEY;
    if (preferenceKey !== choice) { preferenceKey = choice; selection = new Set(remembered()); }
    if (usable()) {
      for (const id of [...selection]) if (id !== UNTAGGED && !defs.has(id.startsWith('!') ? id.slice(1) : id)) selection.delete(id);
      remember();
    }
    const node = make(doc, 'div', 'opc-tags-bar'), manage = make(doc, 'button', 'opc-tags-manage', '🏷 Tags'), chips = make(doc, 'div', 'opc-tags-chips');
    const select = make(doc, 'button', 'opc-tags-select', '☑ Select'), pickedBar = make(doc, 'div', 'opc-tags-picked');
    const pickedCount = make(doc, 'span', 'opc-tags-picked-count'), pickedEdit = make(doc, 'button', 'opc-tags-picked-edit', 'Tag picked');
    const clear = make(doc, 'button', 'opc-tags-picked-clear', 'Clear'), done = make(doc, 'button', 'opc-tags-picked-done', 'Done');
    pickedBar.setAttribute('role', 'group'); pickedBar.setAttribute('aria-label', 'Picked entries');
    pickedBar.append(pickedCount, pickedEdit, clear, done); pickedBar.hidden = true;
    node.setAttribute('role', 'group'); node.setAttribute('aria-label', 'Tags: filter the list, or manage them');
    manage.title = 'Tags: add, rename, recolour or delete them, and tag everything the list shows';
    manage.addEventListener('click', () => openPanel(null, manage));
    select.title = 'Pick entries one by one to add or remove a tag, with Undo';
    select.addEventListener('click', () => setPicking(!mount.picking));
    pickedEdit.addEventListener('click', () => openPanel(null, pickedEdit));
    clear.addEventListener('click', () => { mount.picked.clear(); paintPicked(); });
    done.addEventListener('click', () => setPicking(false));
    node.append(manage, chips, select, pickedBar);
    marks();  // before this mount exists: the list is still being built, and paints itself once it is
    mount = {hooks, node, chips, select, pickedBar, pickedCount, pickedEdit, picked: new Set(), picking: false, chipOf: new Map()}; pool = [];
    recount(); paintBar();
    const mine = mount;
    const unbind = bindEntries(mine);
    return {node, counted, dispose() { if (mount === mine) { cancelHover(mine); unbind(); if (panel?.owner === mine) closePanel(); if (entryMenu?.owner === mine) { entryMenu.node.remove(); entryMenu = null; } mine.notMenu?.node.remove(); mount = null; pool = []; } }};
  }
  function counted(keys) { pool = keys; recount(); paintBar(); paintPanel(); }
  function recount() {
    counts = new Map(); untagged = 0;
    for (const key of pool) {
      let any = false;
      for (const id of tagged.get(key) || []) if (defs.has(id)) { any = true; counts.set(id, (counts.get(id) || 0) + 1); }
      if (!any) untagged++;
    }
  }
  function choose(id) {
    if (id === '') selection.clear();
    else { selection.delete('!' + id); if (!selection.delete(id)) selection.add(id); }
    remember(); paintBar();
    mount?.hooks.refilter();
  }
  // A chip's second gesture offers NOT; its hold opens on lift and consumes only that hold's click.
  function wireFilter(button, id) {
    let hold = null, swallow = false;
    const cancel = () => { if (hold) button.ownerDocument.defaultView.clearTimeout(hold.timer); hold = null; };
    button.addEventListener('click', event => {
      if (swallow) { swallow = false; event.preventDefault(); event.stopPropagation(); return; }
      choose(id);
    });
    if (!id || id === UNTAGGED) return;
    button.addEventListener('contextmenu', event => { event.preventDefault(); if (!hold) openNot(id, button); });
    button.addEventListener('pointerdown', event => {
      swallow = false;
      if (event.pointerType === 'mouse' || event.button > 0) return;
      cancel();
      hold = {x: event.clientX, y: event.clientY, ready: false};
      hold.timer = button.ownerDocument.defaultView.setTimeout(() => { if (hold) hold.ready = true; }, 500);
    });
    button.addEventListener('pointermove', event => { if (hold && Math.hypot(event.clientX - hold.x, event.clientY - hold.y) > 10) cancel(); });
    button.addEventListener('pointercancel', cancel);
    button.addEventListener('pointerup', event => {
      const ready = hold?.ready; cancel();
      if (ready) { swallow = true; event.preventDefault(); openNot(id, button); }
    });
  }
  function openNot(id, anchor) {
    if (!mount || !defs.has(id)) return;
    const doc = anchor.ownerDocument;
    if (!mount.notMenu) {
      const node = make(doc, 'div', 'opc-tags-not-menu'), toggle = make(doc, 'button', 'opc-tags-not-toggle');
      node.setAttribute('popover', 'auto'); node.setAttribute('role', 'dialog'); node.setAttribute('aria-label', 'Exclude a tag');
      node.append(toggle); doc.body.append(node);
      mount.notMenu = {node, toggle, id: null, anchor: null};
      toggle.addEventListener('click', () => {
        const menu = mount.notMenu, token = '!' + menu.id;
        selection.delete(menu.id);
        if (!selection.delete(token)) selection.add(token);
        menu.node.hidePopover(); remember(); paintBar(); mount.hooks.refilter();
      });
    }
    const menu = mount.notMenu;
    Object.assign(menu, {id, anchor});
    textOf(menu.toggle, (selection.has('!' + id) ? 'Stop excluding “' : '− NOT “') + defs.get(id).name + '”');
    menu.toggle.title = 'Hide every item carrying this tag, whatever other tags it has; no tag assignment changes';
    if (!menu.node.matches(':popover-open')) menu.node.showPopover({source: anchor});
    place(menu);
  }
  function paintBar() {
    if (!mount) return;
    const {node, chips, chipOf} = mount, doc = node.ownerDocument;
    node.hidden = !usable();
    if (node.hidden) return;
    const wanted = [];
    const chip = (id, name, color, n, title) => {
      let button = chipOf.get(id);
      if (!button) {
        button = pill(doc, 'opc-tag-chip', 'button'); button.dataset.tag = id;
        wireFilter(button, id);
        chipOf.set(id, button);
      }
      paintPill(button, name, color, n);
      const excluded = !!id && selection.has('!' + id);
      attrOf(button, 'aria-pressed', excluded ? 'mixed' : String(id === '' ? !selection.size : selection.has(id)));
      attrOf(button, 'data-excluded', String(excluded));
      attrOf(button, 'aria-label', (excluded ? 'NOT ' : '') + name + (n === '' ? '' : ' · ' + n));
      attrOf(button, 'title', (excluded ? 'NOT: hide every item tagged “' + name + '”. Click to make it positive. ' : title + '. ') +
        (id && id !== UNTAGGED ? 'Right-click or press and hold for NOT.' : ''));
      wanted.push(button);
    };
    if (ordered.length || mount.hooks.emptyChips) {
      chip('', 'All', 'gray', '', 'Every item, tagged or not');
      chip(UNTAGGED, 'Untagged', 'gray', untagged, 'Only the items that carry no tag yet');
      for (const tag of ordered) chip(tag.id, tag.name, tag.color, counts.get(tag.id) || 0, 'Only the items tagged “' + tag.name + '” (several lit chips: any of them)');
    }
    for (const [id, button] of chipOf) if (!wanted.includes(button)) { button.remove(); chipOf.delete(id); }
    wanted.forEach((button, at) => { if (chips.children[at] !== button) chips.insertBefore(button, chips.children[at] || null); });
    paintPickedBar();
  }
  // The picked entries are page state, not marks. The same bulk command reads these keys or the list's shown keys.
  function targets() {
    const owner = panel?.owner || mount;
    return owner === mount ? (mount?.picking ? [...mount.picked] : mount?.hooks.shown() || []) : [];
  }
  function setPicking(on) {
    if (!mount) return;
    mount.picking = on;
    if (!on) mount.picked.clear();
    cancelHover();
    if (panel?.hover && !panel.sticky) closePanel();
    paintPicked();
  }
  function paintPickedBar() {
    if (!mount) return;
    const {select, pickedBar, pickedCount, pickedEdit, picking, picked, hooks} = mount;
    attrOf(select, 'aria-pressed', String(picking)); pickedBar.hidden = !picking;
    if (!picking) return;
    const shown = new Set(hooks.shown()), hidden = [...picked].filter(key => !shown.has(key)).length;
    textOf(pickedCount, picked.size + ' picked' + (hidden ? ' · ' + hidden + ' hidden by filters' : ''));
    pickedEdit.disabled = !picked.size;
  }
  function paintPicked() {
    if (!mount) return;
    for (const li of mount.hooks.items.children) {
      const key = mount.hooks.key ? mount.hooks.key(li) : li.dataset.key;
      if (key) row(key, li);
    }
    paintPickedBar(); paintPanel();
  }
  // @beacon[
  //   id=opc-pane@opcItemTags.row,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Patches the picker and desktop tag-icon entrance of one existing catalogue row using its supplied entity key. Checkboxes remain lazy transient picks. The Starred heading gains a sibling click icon without changing its tap hold or menus; saved-view actions use decorate. Done or disposal forgets picks, never marks.,
  // ]
  function row(key, li) {
    if (!mount) return;
    const heading = li.querySelector(':scope > .opc-stars-heading');
    if (heading && !li.closest('#m-stars,#m-starred')) {
      const icon = tagButton(key, li.ownerDocument, heading.querySelector(':scope > .opc-tags-entry-open'), mount.hooks.label(key));
      if (icon && icon.parentNode !== heading) heading.append(icon);
    }
    let button = li.querySelector(':scope > .opc-tags-entry-pick');
    if (mount.picking && usable()) {
      if (!button) {
        button = make(li.ownerDocument, 'button', 'opc-tags-entry-pick');
        button.setAttribute('role', 'checkbox');
        button.addEventListener('click', event => {
          event.stopPropagation();
          if (!mount?.picking) return;
          if (!mount.picked.delete(key)) mount.picked.add(key);
          row(key, li); paintPickedBar(); paintPanel();
        });
        li.append(button);
      }
      const picked = mount.picked.has(key);
      button.hidden = false;
      attrOf(li, 'data-tag-picking', 'true'); attrOf(li, 'data-tag-picked', String(picked));
      attrOf(button, 'aria-checked', String(picked));
      attrOf(button, 'aria-label', (picked ? 'Unpick ' : 'Pick ') + (mount.hooks.label(key) || 'this entry'));
      textOf(button, picked ? '☑' : '☐');
    } else {
      if (button) button.hidden = true;
      li.removeAttribute('data-tag-picking'); li.removeAttribute('data-tag-picked');
    }
  }
  // @beacon[
  //   id=opc-pane@opcItemTags.decorate,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Adds shared chips picking and explicit tag entrances to an existing saved-view card. Desktop actions gain a small tag icon beside the unchanged menu; phone chips and menus stay as before. The caller supplies its exact key and slots, with no new card identity transport or saved-value writer. Repeated calls retain controls.,
  // ]
  function decorate(key, node, {actions, before = null} = {}) {
    const had = node.querySelector(':scope > .opc-stars-tags'), box = chips(key, had, node.ownerDocument);
    if (box && box !== had) node.insertBefore(box, before);
    else if (!box && had) had.remove();
    row(key, node);
    if (actions && !ownerOf(node)?.hooks.phone) {
      const icon = tagButton(key, node.ownerDocument, actions.querySelector('.opc-tags-entry-open'), mount?.hooks.title?.(node) || mount?.hooks.label?.(key));
      if (icon && icon.parentNode !== actions) actions.append(icon);
    }
    let more = actions?.querySelector('.opc-tags-entry-more');
    if (offered() && actions && !more) {
      more = make(node.ownerDocument, 'button', 'opc-tags-entry-more', '⋯');
      more.setAttribute('aria-label', 'Saved view actions'); more.title = 'Saved view actions: 🏷 Tags';
      more.setAttribute('aria-haspopup', 'menu');
      more.addEventListener('click', event => {
        event.preventDefault(); event.stopPropagation();
        openEntryMenu(key, more, mount?.hooks.title?.(node) || mount?.hooks.label?.(key) || '');
      });
      actions.append(more);
    } else if (!offered() && more) more.remove();
  }
  function openEntryMenu(key, anchor, title) {
    const doc = anchor.ownerDocument, owner = ownerOf(anchor);
    if (!entryMenu || entryMenu.node.ownerDocument !== doc) {
      entryMenu?.node.remove();
      const node = make(doc, 'div', 'opc-tags-entry-menu'), button = make(doc, 'button', 'opc-tags-entry-action', '🏷 Tags');
      node.setAttribute('popover', 'auto'); node.setAttribute('role', 'menu'); button.setAttribute('role', 'menuitem');
      node.setAttribute('aria-label', 'Saved view actions');
      button.addEventListener('click', event => {
        event.stopPropagation();
        const {key, anchor, title} = entryMenu;
        node.hidePopover(); void edit(key, anchor, title);
      });
      node.addEventListener('keydown', event => {
        if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); node.hidePopover(); entryMenu.anchor?.focus?.(); }
      });
      node.append(button); doc.body.append(node); entryMenu = {node, button};
    }
    Object.assign(entryMenu, {key, anchor, title, owner});
    if (!entryMenu.node.matches(':popover-open')) entryMenu.node.showPopover({source: anchor});
    place(entryMenu); entryMenu.button.focus({preventScroll: true});
  }
  function cancelHover(only = null) {
    for (const owner of only ? [only] : [mount, ...surfaces.values()].filter(Boolean)) {
      const win = owner.node.ownerDocument.defaultView;
      win.clearTimeout(owner.hoverTimer); win.clearTimeout(owner.hoverClose);
      owner.hoverTimer = owner.hoverClose = null;
    }
  }
  function dismissHover() {
    cancelHover();
    for (const owner of [mount, ...surfaces.values()].filter(Boolean)) owner.hoverRow = null;
    if (panel?.hover && !panel.sticky) closePanel();
  }
  function leaveHover(related) {
    cancelHover();
    if (!panel?.hover || panel.sticky || panel.node.contains(related) || panel.anchor?.contains(related)) return;
    const owner = panel.owner;
    if (owner) owner.hoverClose = owner.node.ownerDocument.defaultView.setTimeout(() => {
      if (panel?.hover && !panel.sticky) closePanel();
    }, 120);
  }
  // @beacon[
  //   id=opc-pane@opcItemTags.bindEntries,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Retains the existing list binding lifecycle without any mouse-dwell listeners. Tag buttons chips and menus open the one persistent editor explicitly. Ordinary row taps and existing phone or Rounds holds remain owned by their painters.,
  // ]
  function bindEntries(owner) {
    return () => {};
  }
  // @beacon[
  //   id=opc-pane@opcItemTags.tagButton,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Paints a small explicit tag button for an existing item or saved-view key. Its click opens the same persistent editor and never reaches the row tap or hold; no hover listener, store or transport is added. Callers keep the sibling button in their own action rail.,
  // ]
  function tagButton(key, doc, held = null, title = '') {
    if (!offered()) { held?.remove(); return null; }
    const button = held || make(doc, 'button', 'opc-tags-entry-open', '🏷');
    if (!held) button.addEventListener('click', event => {
      event.preventDefault(); event.stopPropagation();
      edit(button.dataset.tagKey, button, button.tagTitle || 'this entry');
    });
    button.dataset.tagKey = key; button.tagTitle = title || 'this entry';
    button.title = 'Tag ' + button.tagTitle; button.setAttribute('aria-label', button.title);
    button.setAttribute('aria-haspopup', 'dialog');
    return button;
  }

  // A row's chips, painted into its own box (made on its first tag; null while the item carries none, so an untagged
  // row gains no element). A press on them opens that item's tags and never opens or closes the entry.
  function chips(key, box, doc) {
    const tags = usable() ? tagsOf(key) : [];
    if (!tags.length) return null;
    if (!box) {
      box = make(doc, 'div', 'opc-stars-tags'); box.tabIndex = 0; box.setAttribute('role', 'button');
      const open = event => {
        event.preventDefault(); event.stopPropagation();
        const owner = ownerOf(box), li = box.closest(owner?.hooks.rowSelector || (owner === mount ? '.opc-stars-item' : 'li'));
        edit(box.dataset.key, box, owner?.hooks.title?.(li) || owner?.hooks.label?.(box.dataset.key) || '');
      };
      box.addEventListener('click', open);
      box.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') open(event); });
    }
    box.dataset.key = key;
    const said = appearance(key);
    if (box.dataset.said !== said) {
      box.dataset.said = said;
      box.replaceChildren(...tags.map(tag => { const node = pill(doc, 'opc-tag-on'); paintPill(node, tag.name, tag.color); return node; }));
      box.title = 'Tags: ' + tags.map(tag => tag.name).join(', ') + ' — press to change them';
      box.setAttribute('aria-label', box.title);
    }
    return box;
  }

  // ---- writes: every one a command through the one marks client (its queue, optimistic paint, failure note and re-read)
  function newId() {
    const bytes = new Uint8Array(8);
    try { globalThis.crypto.getRandomValues(bytes); } catch (_) { for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256); }
    return Array.from(bytes, byte => (byte % 36).toString(36)).join('');
  }
  // The palette colour the fewest tags use, earliest first: a new tag stands apart from the ones already there.
  function nextColor() {
    const used = new Map(COLORS.map(([name]) => [name, 0]));
    for (const tag of ordered) used.set(tag.color, (used.get(tag.color) || 0) + 1);
    return COLORS.map(([name]) => name).filter(name => name !== 'gray').sort((a, b) => used.get(a) - used.get(b))[0];
  }
  function assign(key, id, on) { return marks().set(key, on ? {add: [id]} : {remove: [id]}); }
  // A new tag (on the panel's item too, when it has one) in one command; a name already there is that tag.
  function create(raw, item) {
    const name = fold(raw);
    if (!name || !usable()) return null;
    const have = ordered.find(tag => same(tag.name, name));
    if (have) { if (item && !(tagged.get(item) || []).includes(have.id)) void assign(item, have.id, true); return have.id; }
    const id = newId(), changes = {['tag:' + id]: {name, color: nextColor()}};
    if (item) changes[item] = {add: [id]};
    void marks().setMany(changes);
    return id;
  }
  // Tag or untag the picked keys, or everything shown when not selecting. Capture targets before any optimistic
  // filter change; one marks receipt identifies attempted chunks for inverse Undo of this tag alone.
  async function tagShown(id, on) {
    const tag = defs.get(id), keys = targets(), changes = {};
    if (!tag) return;
    for (const key of keys) if ((tagged.get(key) || []).includes(id) !== on) changes[key] = on ? {add: [id]} : {remove: [id]};
    const n = Object.keys(changes).length, items = n === 1 ? ' item' : ' items';
    if (!n) return say(!keys.length && mount?.picking ? 'Pick entries first.' :
      on ? 'Every ' + (mount?.picking ? 'picked' : 'shown') + ' item already has “' + tag.name + '”.' :
        'No ' + (mount?.picking ? 'picked' : 'shown') + ' item has “' + tag.name + '”.');
    say((on ? 'Tagging ' : 'Untagging ') + n + items + '…');
    const receipt = await marks().setMany(changes);
    if (!receipt) return say('Not saved.');
    say((receipt.ok ? '' : 'Not all saved: ') + (on ? 'Tagged ' : 'Untagged ') + n + items + (on ? ' “' : ' from “') + tag.name + '”.',
      () => {
        // Undo only this tag on attempted keys, never a stale whole list that can erase another device's tags.
        const attempted = receipt.chunks.filter(chunk => ['confirmed', 'uncertain'].includes(chunk.state)).flatMap(chunk => chunk.keys);
        const inverse = Object.fromEntries(attempted.map(key => [key, on ? {remove: [id]} : {add: [id]}]));
        say('Undoing…');
        void marks().setMany(inverse).then(undone => say(undone?.ok ? 'Undone.' : 'Undo not saved.'));
      });
  }
  function rename(id, raw) {
    const tag = defs.get(id), name = fold(raw);
    if (!tag || !name || name === tag.name) return false;
    if (ordered.some(other => other.id !== id && same(other.name, name))) { say('A tag named “' + name + '” already exists.'); return false; }
    void marks().set('tag:' + id, {name});
    return true;
  }
  function recolor(id, color) { if (defs.get(id) && defs.get(id).color !== color) void marks().set('tag:' + id, {color}); }
  function remove(id) {
    const tag = defs.get(id);
    let items = 0, views = 0;
    for (const [key, ids] of tagged) if (ids.includes(id)) { if (key.startsWith('view:')) views++; else items++; }
    if (!tag || !globalThis.confirm('Delete the tag “' + tag.name + '”?\n\nIt comes off ' + items + (items === 1 ? ' item' : ' items') +
      ' (chat messages or calls) and ' + views + (views === 1 ? ' saved view. ' : ' saved views. ') +
      'The items, stars, saved views, notes and versions stay as they are.')) return;
    const positive = selection.delete(id), negative = selection.delete('!' + id);
    if (positive || negative) { remember(); mount?.hooks.refilter(); }
    if (panel?.current === id) panel.current = null;
    void marks().remove('tag:' + id);
  }

  // ---- the panel: one native popover for this document. With an item it tags that item (a press on a tag puts it on or
  // takes it off, at once); without one it manages the tags (a press opens that tag: its name, colour, everything shown,
  // delete). A new name is a new tag in either.
  function ensurePanel(doc) {
    if (panel?.node.ownerDocument === doc && panel.node.isConnected) return panel;
    style(doc);
    const node = make(doc, 'div', 'opc-tags-panel'), win = doc.defaultView;
    node.setAttribute('popover', 'auto'); node.setAttribute('role', 'dialog');
    const head = make(doc, 'div', 'opc-tags-panel-head'), title = make(doc, 'span', 'opc-tags-panel-title'), mode = make(doc, 'button', 'opc-tags-panel-mode'), close = make(doc, 'button', 'opc-tags-panel-close', 'Close');
    close.title = 'Close (Escape)'; close.setAttribute('aria-label', 'Close');
    head.append(title, mode, close);
    const pills = make(doc, 'div', 'opc-tags-pills'), hint = make(doc, 'p', 'opc-tags-hint'), backlog = make(doc, 'p', 'opc-tags-hint');
    backlog.textContent = 'Tagging does not star this turn or save a copy. ★ Starred lists starred turns and kept notes; tagging alone does not include a turn.';
    const editor = make(doc, 'div', 'opc-tags-editor'), name = make(doc, 'input', 'opc-tags-rename'), swatches = make(doc, 'div', 'opc-tags-swatches');
    name.type = 'text'; name.maxLength = NAME_MAX; name.autocomplete = 'off'; name.spellcheck = false; name.setAttribute('aria-label', 'Tag name');
    swatches.setAttribute('role', 'group'); swatches.setAttribute('aria-label', 'Tag colour');
    for (const [color] of COLORS) {
      const swatch = make(doc, 'button', 'opc-tags-swatch'); swatch.dataset.tagColor = color; swatch.title = color; swatch.setAttribute('aria-label', color);
      swatch.addEventListener('click', () => { if (panel.current) recolor(panel.current, color); });
      swatches.append(swatch);
    }
    const bulk = make(doc, 'div', 'opc-tags-bulk'), all = make(doc, 'button', 'opc-tags-all'), none = make(doc, 'button', 'opc-tags-none'), drop = make(doc, 'button', 'opc-tags-delete', 'Delete tag');
    all.addEventListener('click', () => { if (panel.current) void tagShown(panel.current, true); });
    none.addEventListener('click', () => { if (panel.current) void tagShown(panel.current, false); });
    drop.title = 'Delete this tag and take it off every item (asked first); the items, stars and notes stay';
    drop.addEventListener('click', () => { if (panel.current) remove(panel.current); });
    bulk.append(all, none, drop);
    editor.append(name, swatches, bulk);
    const commit = () => { if (panel.current && !rename(panel.current, name.value)) name.value = defs.get(panel.current)?.name || ''; };
    name.addEventListener('change', commit);
    name.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); name.blur(); } });
    const form = make(doc, 'form', 'opc-tags-new'), fresh = make(doc, 'input', 'opc-tags-new-name'), add = make(doc, 'button', 'opc-tags-new-add', 'Add');
    fresh.type = 'text'; fresh.maxLength = NAME_MAX; fresh.autocomplete = 'off'; fresh.spellcheck = false; fresh.enterKeyHint = 'done';
    add.type = 'submit';
    form.append(fresh, add);
    form.addEventListener('submit', event => {
      event.preventDefault();
      const id = create(fresh.value, panel.item);
      if (!id) return;
      fresh.value = '';
      if (!panel.item) panel.current = id;
      say(''); paintPanel();
    });
    const status = make(doc, 'p', 'opc-tags-status'), said = make(doc, 'span'), undo = make(doc, 'button', 'opc-tags-undo', 'Undo');
    status.setAttribute('role', 'status'); undo.hidden = true;
    undo.addEventListener('click', () => { const again = panel.undo; panel.undo = null; again?.(); });
    status.append(said, undo);
    node.append(head, pills, hint, backlog, editor, form, status);
    close.addEventListener('click', closePanel);
    mode.addEventListener('click', () => { leaveItem(); panel.current = null; say(''); paintPanel(); place(); });
    const pin = () => {
      if (!panel?.hover || panel.sticky) return;
      cancelHover(); panel.sticky = true; attrOf(node, 'data-sticky', 'true');
    };
    for (const type of ['pointerdown', 'click', 'focusin', 'keydown']) node.addEventListener(type, pin, true);
    node.addEventListener('pointerenter', cancelHover);
    node.addEventListener('pointerleave', event => { if (panel?.hover && !panel.sticky) leaveHover(event.relatedTarget); });
    node.addEventListener('toggle', event => {
      if (event.newState !== 'open' && !node.matches(':popover-open')) {
        win?.visualViewport?.removeEventListener('resize', place); win.removeEventListener('keydown', escape, true); cancelHover(); leaveItem();
        panel.owner = panel.anchor = null;
      }
    });
    const escape = event => {
      if (event.key !== 'Escape' || !node.matches(':popover-open')) return;
      event.preventDefault(); event.stopPropagation();
      const anchor = panel.anchor;
      closePanel(); anchor?.focus?.({preventScroll: true});
    };
    doc.body.append(node);
    panel = {node, title, mode, pills, hint, backlog, editor, name, swatches, all, none, form, fresh, said, escape, undo: null, undoButton: undo, pillOf: new Map(), item: null, itemTitle: '', current: null, anchor: null, owner: null};
    return panel;
  }
  // The panel's item is done with: it may now leave a filtered list it no longer belongs to.
  function leaveItem() {
    const key = panel?.item;
    if (panel) panel.item = null;
    if (editing === null && !key) return;
    editing = null;
    if (key && panel?.owner === mount) mount?.hooks.repaint([key], filtering());
  }
  function say(text, undo = null) {
    if (!panel) return;
    textOf(panel.said, text); panel.undo = undo; panel.undoButton.hidden = !undo;
  }
  function paintPanel() {
    if (!panel || !panel.node.matches(':popover-open')) return;
    const doc = panel.node.ownerDocument, item = panel.item, subject = subjectOf(item), wanted = [];
    const bulk = panel.owner === mount && !!mount, picking = bulk && mount.picking;
    panel.backlog.hidden = !panel.owner || panel.owner === mount;
    if (panel.current && !defs.has(panel.current)) panel.current = null;
    textOf(panel.title, item ? '🏷 Tags · ' + (panel.itemTitle || 'this item') : '🏷 Tags');
    panel.node.setAttribute('aria-label', item ? 'Tags of this ' + subject : 'Tags');
    panel.mode.hidden = !item || !ordered.length;
    textOf(panel.mode, '✎ Edit tags');
    panel.mode.title = 'Rename, recolour or delete tags' + (bulk ? ', or tag the ' + (picking ? 'picked' : 'shown') + ' entries' : '');
    const mine = item ? tagged.get(item) || [] : [];
    for (const tag of ordered) {
      let button = panel.pillOf.get(tag.id);
      if (!button) {
        button = pill(doc, 'opc-tag-pick', 'button'); button.dataset.tag = tag.id;
        button.addEventListener('click', () => {
          if (panel.item) return void assign(panel.item, tag.id, !(tagged.get(panel.item) || []).includes(tag.id));
          panel.current = panel.current === tag.id ? null : tag.id; say(''); paintPanel();
        });
        panel.pillOf.set(tag.id, button);
      }
      const on = item ? mine.includes(tag.id) : panel.current === tag.id;
      paintPill(button, tag.name, tag.color, item ? (on ? '✓' : '') : usage.get(tag.id) || 0);
      attrOf(button, 'aria-pressed', String(on));
      attrOf(button, 'title', item ? (on ? 'On this ' + subject + ': press to take it off' : 'Press to put it on this ' + subject) :
          '“' + tag.name + '” is on ' + (usage.get(tag.id) || 0) + ' entries: press to edit it' + (bulk ? ' or tag the ' + (picking ? 'picked' : 'shown') + ' entries' : ''));
      wanted.push(button);
    }
    for (const [id, button] of panel.pillOf) if (!wanted.includes(button)) { button.remove(); panel.pillOf.delete(id); }
    wanted.forEach((button, at) => { if (panel.pills.children[at] !== button) panel.pills.insertBefore(button, panel.pills.children[at] || null); });
    panel.pills.hidden = !ordered.length;
    textOf(panel.hint, !ordered.length ? 'No tags yet. Name the first one below' + (item ? ': it goes on this ' + subject + '.' : '.') :
      item ? 'Press a tag to put it on this ' + subject + ', or to take it off.' : panel.current ? '' :
        'Press a tag to edit it' + (bulk ? ' or add or remove it on the ' + (picking ? 'picked entries (hidden picks included).' : 'items shown.') : '.'));
    panel.hint.hidden = !panel.hint.textContent;
    const tag = item ? null : defs.get(panel.current);
    panel.editor.hidden = !tag;
    panel.all.hidden = panel.none.hidden = !bulk;
    if (tag) {
      if (doc.activeElement !== panel.name || panel.name.dataset.tag !== tag.id) panel.name.value = tag.name;
      panel.name.dataset.tag = tag.id;
      for (const swatch of panel.swatches.children) attrOf(swatch, 'aria-pressed', String(swatch.dataset.tagColor === tag.color));
      const keys = targets(), have = keys.filter(key => (tagged.get(key) || []).includes(tag.id)).length, subject = mount?.picking ? 'picked' : 'shown';
      textOf(panel.all, '＋ Tag all ' + keys.length + ' ' + subject); panel.all.disabled = have === keys.length;
      panel.all.title = 'Put “' + tag.name + '” on every ' + subject + ' item (' + (keys.length - have) + ' to add); Undo is offered';
      textOf(panel.none, '− Untag the ' + have + ' ' + subject); panel.none.disabled = !have;
      panel.none.title = 'Take “' + tag.name + '” off the ' + subject + ' items that carry it; Undo is offered';
    }
    panel.fresh.placeholder = item ? 'New tag for this ' + subject + '…' : 'New tag…';
    panel.fresh.setAttribute('aria-label', item ? 'A new tag for this ' + subject : 'A new tag');
  }
  // Beside its anchor, inside the visible screen (the phone's keyboard included: it follows the visual viewport).
  function place(state = panel) {
    if (!state?.node) state = panel;  // visualViewport listeners pass their event, not a panel
    if (!state?.node.matches(':popover-open')) return;
    const {node, anchor} = state, doc = node.ownerDocument, win = doc.defaultView, viewport = win.visualViewport;
    const left = viewport?.offsetLeft || 0, top = viewport?.offsetTop || 0;
    const width = viewport?.width || doc.documentElement.clientWidth, height = viewport?.height || win.innerHeight;
    node.style.maxHeight = Math.max(160, height - 16) + 'px';
    const r = anchor?.isConnected ? anchor.getBoundingClientRect() : {left, right: left + width, top, bottom: top}, p = node.getBoundingClientRect();
    node.style.left = Math.round(Math.max(left + 8, Math.min(r.left, left + width - p.width - 8))) + 'px';
    const below = r.bottom + 4, above = r.top - p.height - 4;
    node.style.top = Math.round(Math.max(top + 8, Math.min(below + p.height <= top + height - 8 ? below : above, top + height - p.height - 8))) + 'px';
  }
  function openPanel(item, anchor, title = '', hover = false) {
    const doc = anchor?.ownerDocument || mount?.node.ownerDocument;
    if (!doc) return false;
    const intent = ++opening, source = marks();
    if (!usable()) {
      if (!source || source.gone()) { globalThis.opcItemStars?.report?.('Tags are not available: reload after the pane server has restarted'); return false; }
      // Join the kind's initial read instead of starting a second full-document GET. An initial failure
      // settles this opener; a later explicit attempt uses the core's ordinary refresh and order fence.
      const ready = source.status() === 'loading' ? new Promise(resolve => {
        const off = source.subscribe(() => {
          if (source.status() !== 'loading') { off(); resolve(); }
        });
      }) : source.refresh();
      return ready.then(() => {
        if (intent !== opening || !anchor?.isConnected || anchor.getClientRects && !anchor.getClientRects().length) return false;
        if (!usable()) { globalThis.opcItemStars?.report?.('Tags could not be read. Try Tags again.'); return false; }
        return openPanel(item, anchor, title, hover);
      });
    }
    ensurePanel(doc);
    cancelHover();
    const owner = ownerOf(anchor), parent = owner?.popupHost || doc.body;
    if (panel.item && (panel.item !== item || panel.owner !== owner)) leaveItem();
    if (panel.node.parentElement !== parent) {
      if (panel.node.matches(':popover-open')) panel.node.hidePopover();
      parent.append(panel.node);
    }
    Object.assign(panel, {owner, item: item || null, itemTitle: title, anchor, hover, sticky: !hover, current: item ? null : panel.current});
    attrOf(panel.node, 'data-hover', String(hover)); attrOf(panel.node, 'data-sticky', String(!hover));
    editing = owner === mount ? item || null : null;
    say('');
    if (!panel.node.matches(':popover-open')) {
      try { panel.node.showPopover({source: anchor}); } catch (_) { try { panel.node.showPopover(); } catch (__) { return false; } }
      doc.defaultView?.visualViewport?.addEventListener('resize', place);
    }
    doc.defaultView.addEventListener('keydown', panel.escape, true);
    paintPanel(); place();
    return true;
  }
  function closePanel() {
    opening++;
    if (panel) panel.node.ownerDocument.defaultView.removeEventListener('keydown', panel.escape, true);
    if (panel?.node.matches(':popover-open')) panel.node.hidePopover(); else leaveItem();
  }
  // @beacon[
  //   id=opc-pane@opcItemTags.edit,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Opens the one persistent tags panel from an explicit icon chip or menu. Cold entrances await the same marks kind; partial commands never write a star saved trail note or version. Catalogue owners keep their positive-filter editing exception and bulk targets; NOT always wins. Rounds stay bulk-free with their backlog explanation and unchanged membership.,
  // ]
  function edit(key, anchor, title = '') {
    return entityKey(key) ? openPanel(key, anchor, title) : false;
  }

  // ---- the look, once per document: the pills and the panel are the same on both devices; only where the bar stands
  // and how large a finger's target is differ (the phone's bar slides sideways on one line, the desktop's wraps).
  function style(doc) {
    if (doc.getElementById(STYLE_ID)) return;
    const sheet = doc.createElement('style'); sheet.id = STYLE_ID;
    const hues = COLORS.map(([name, hue]) => '[data-tag-color="' + name + '"]{--tag:' + hue + '}').join('');
    sheet.textContent = hues + `
.opc-tag{display:inline-flex;align-items:center;gap:5px;min-width:0;max-width:100%;margin:0;padding:1px 9px 1px 7px;border:1px solid color-mix(in srgb,var(--tag) 55%,transparent);border-radius:999px;
  background:color-mix(in srgb,var(--tag) 20%,transparent);color:color-mix(in srgb,var(--tag) 30%,#fff);font:inherit;font-size:12px;font-weight:500;line-height:1.5;white-space:nowrap;text-align:left}
.opc-tag-dot{flex:none;width:8px;height:8px;border-radius:50%;background:var(--tag)}
.opc-tag-name{min-width:0;overflow:hidden;text-overflow:ellipsis}
.opc-tag-n{flex:none;opacity:.8;font-variant-numeric:tabular-nums}
.opc-tag-n:empty{display:none}
:is(#item-stars,#stars-pane,#m-stars,#m-starred,.opc-tags-bar,.opc-tags-panel) button.opc-tag{cursor:pointer;border:1px solid color-mix(in srgb,var(--tag) 55%,transparent);border-radius:999px;
  background:transparent;color:color-mix(in srgb,var(--tag) 45%,#fff)}
:is(#item-stars,#stars-pane,#m-stars,#m-starred,.opc-tags-bar,.opc-tags-panel) button.opc-tag[aria-pressed="true"]{background:color-mix(in srgb,var(--tag) 48%,transparent);border-color:var(--tag);color:#fff;font-weight:650}
:is(#item-stars,#stars-pane,#m-stars,#m-starred,.opc-tags-bar) button.opc-tag[data-excluded="true"]{border:2px dashed #ff938c;background:#5c242c;color:#fff}
button.opc-tag[data-excluded="true"]::before{content:"− NOT";color:#ffb5af;font-weight:750;font-size:.9em}
button.opc-tag:focus-visible,.opc-stars-tags:focus-visible,.opc-tags-swatch:focus-visible{outline:2px solid #9ac3ff;outline-offset:1px}
.opc-tags-bar{flex:none;display:flex;flex-wrap:wrap;align-items:flex-start;gap:6px;min-width:0}
.opc-tags-bar[hidden],.opc-tags-panel [hidden]{display:none}
.opc-tags-manage{flex:none;white-space:nowrap}
.opc-tags-select{flex:none;white-space:nowrap}
.opc-tags-picked{flex:1 0 100%;display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:12px}
.opc-tags-picked[hidden]{display:none}
.opc-tags-picked-count{flex:1}
.opc-tags-picked button,.opc-tags-select{padding:3px 7px;font:inherit;color:inherit;background:transparent;border:1px solid var(--line-strong,#59667d);border-radius:7px;cursor:pointer}
.opc-tags-select[aria-pressed="true"]{border-color:#9ac3ff;color:#c9e0ff;background:#254261}
[data-tag-picking="true"]{position:relative;padding-left:42px}
[data-tag-picked="true"]{outline:1px solid #9ac3ff;outline-offset:-1px}
.opc-tags-entry-pick{position:absolute;left:4px;top:8px;width:32px;min-height:32px;padding:0;border:0;background:transparent;color:#bed8ff;font:22px system-ui;cursor:pointer}
.opc-tags-entry-pick[hidden]{display:none}
.opc-tags-chips{flex:1 1 0;display:flex;align-items:center;gap:5px;min-width:0}
.opc-stars-tags{display:flex;flex-wrap:wrap;gap:4px;margin-top:4px;cursor:pointer;border-radius:6px}
:is(#history-rounds-list,#m-rounds-list) > li > .round-tags{grid-column:2 / span 2;grid-row:2;margin:4px 0 1px 8px;min-width:0}
:is(#history-rounds-list,#m-rounds-list) > li:has(> .round-tags) > :is(.round-note-fold,.round-note-add){grid-row:3}
#m-rounds-list .round-tags .opc-tag{font-size:12.5px;min-height:28px}
:is(#item-stars,#stars-pane) .opc-tags-chips{flex-wrap:wrap}
:is(#item-stars,#stars-pane) button.opc-tag{padding:1px 9px 1px 7px;font-size:12px}
:is(#m-stars,#m-starred) .opc-tags-bar{align-items:center}
:is(#m-stars,#m-starred) .opc-tags-chips{overflow-x:auto;overscroll-behavior-x:contain;scrollbar-width:none;-webkit-overflow-scrolling:touch;padding-block:2px}
:is(#m-stars,#m-starred) .opc-tags-chips::-webkit-scrollbar{display:none}
:is(#m-stars,#m-starred) button.opc-tag{flex:none;min-height:38px;padding:4px 12px 4px 10px;font-size:14px}
:is(#m-stars,#m-starred) .opc-tags-manage{min-height:38px;padding:4px 10px;font-size:14px;border-radius:10px}
:is(#m-stars,#m-starred) .opc-tags-select{min-height:38px;padding:4px 7px;font-size:13px}
:is(#m-stars,#m-starred) .opc-tags-picked button{min-height:38px}
:is(#m-stars,#m-starred) .opc-tags-entry-pick{min-height:38px}
:is(#m-stars,#m-starred) .opc-stars-tags .opc-tag{font-size:12.5px}
.opc-tags-panel,.opc-tags-not-menu,.opc-tags-entry-menu{position:fixed;inset:auto;margin:0;box-sizing:border-box;width:min(380px,calc(100vw - 16px));padding:10px;overflow-y:auto;overscroll-behavior:contain;
  border:1px solid var(--line-strong,var(--control-border,#59667d));border-radius:10px;background:var(--surface-3,var(--control,#202837));color:var(--text,#e4e8ef);
  box-shadow:0 6px 24px #0009;font:400 14px/1.4 system-ui,-apple-system,sans-serif;text-align:left}
.opc-tags-panel:popover-open{display:flex;flex-direction:column;gap:9px}
.opc-tags-not-menu{width:max-content;max-width:calc(100vw - 16px)}
.opc-tags-entry-menu{width:max-content;max-width:calc(100vw - 16px);padding:4px}
.opc-tags-entry-action,.opc-tags-entry-more{min-height:34px;padding:2px 10px;background:transparent;color:inherit;border:1px solid var(--line-strong,var(--control-border,#59667d));border-radius:7px;cursor:pointer;font:inherit}
.opc-tags-entry-more{flex:none}
html[data-view-embed] .opc-tags-chips{flex-wrap:wrap}
html[data-view-embed="phone"] .opc-tags-bar{align-items:center}
html[data-view-embed="phone"] .opc-tags-chips{flex-wrap:nowrap;overflow-x:auto;overscroll-behavior-x:contain;scrollbar-width:none;padding-block:2px}
html[data-view-embed="phone"] .opc-tags-chips .opc-tag{flex:none;min-height:38px;font-size:14px;padding:4px 12px}
html[data-view-embed="phone"] :is(.opc-tags-manage,.opc-tags-select,.opc-tags-picked button,.opc-tags-entry-more,.opc-tags-entry-action){min-height:38px}
html[data-view-embed="desktop"] .opc-tags-entry-more{min-height:26px;font-size:13px}
.opc-tags-not-toggle{min-height:38px;padding:4px 10px;background:transparent;border:1px dashed #ff938c;border-radius:8px;color:#ffb5af;font:inherit;cursor:pointer}
.opc-tags-panel[data-hover="true"][data-sticky="false"]{border-style:dashed}
.opc-tags-panel-head{display:flex;align-items:center;gap:8px}
.opc-tags-panel-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:650}
.opc-tags-panel :is(.opc-tags-panel-mode,.opc-tags-panel-close,.opc-tags-bulk button,.opc-tags-new-add,.opc-tags-undo){flex:none;min-height:34px;padding:4px 10px;border:1px solid var(--line-strong,var(--control-border,#59667d));border-radius:8px;
  background:transparent;color:inherit;font:inherit;font-size:13px;cursor:pointer;white-space:nowrap}
.opc-tags-panel button:disabled{opacity:.45;cursor:default}
.opc-tags-pills{display:flex;flex-wrap:wrap;gap:7px}
.opc-tags-panel button.opc-tag{min-height:36px;padding:4px 12px 4px 10px;font-size:14px}
.opc-tags-hint,.opc-tags-status{margin:0;font-size:12.5px;color:var(--text-dim,var(--dim,#b8c2d4))}
.opc-tags-status{display:flex;align-items:center;gap:8px;min-height:0}
.opc-tags-status span:empty{display:none}
.opc-tags-editor{display:flex;flex-direction:column;gap:8px;padding:9px;border:1px solid var(--line,#394254);border-radius:8px}
.opc-tags-panel input{box-sizing:border-box;min-width:0;min-height:38px;padding:5px 9px;border:1px solid var(--line-strong,var(--control-border,#59667d));border-radius:8px;background:#0e1219;color:inherit;font:inherit;font-size:16px}
.opc-tags-swatches{display:flex;flex-wrap:wrap;gap:7px}
.opc-tags-swatch{box-sizing:border-box;width:26px;height:26px;padding:0;border:2px solid transparent;border-radius:50%;background:var(--tag);cursor:pointer}
@media (pointer:coarse){.opc-tags-swatches{display:grid;grid-template-columns:repeat(5,36px);gap:10px 14px}.opc-tags-swatch{width:36px;height:36px}}
.opc-tags-swatch[aria-pressed="true"]{border-color:#fff;box-shadow:0 0 0 2px var(--tag)}
.opc-tags-bulk{display:flex;flex-wrap:wrap;gap:6px}
.opc-tags-panel .opc-tags-bulk button.opc-tags-delete{margin-left:auto;color:#ffbdad}
.opc-tags-new{display:flex;gap:6px;margin:0}
.opc-tags-new-name{flex:1}
.opc-tags-entry-open{flex:none;width:24px;min-height:24px;margin:0;padding:1px 2px;border:0;border-radius:5px;background:transparent;color:var(--link,#9ac3ff);font:15px system-ui;cursor:pointer}
.opc-tags-entry-open:is(:hover,:focus-visible){background:#29405a;outline:1px solid #719bc6}
:is(#item-stars,#stars-pane) .opc-stars-heading:has(>.opc-tags-entry-open){grid-template-columns:minmax(0,1fr) auto auto auto}
:is(#item-stars,#stars-pane) .opc-stars-heading:has(>.opc-tags-entry-open)>.opc-stars-head{grid-area:1/1/4/5}
:is(#item-stars,#stars-pane) .opc-stars-heading:has(>.opc-tags-entry-open)>.opc-tags-entry-open{grid-area:1/3;align-self:center;z-index:1}
:is(#item-stars,#stars-pane) .opc-stars-heading:has(>.opc-tags-entry-open)>.opc-stars-entry-more{grid-area:1/4}
:is(#item-stars,#stars-pane) .opc-stars-heading:has(>.opc-tags-entry-open):has(>.opc-stars-entry-listen:not([hidden])){grid-template-columns:minmax(0,1fr) auto auto auto auto}
:is(#item-stars,#stars-pane) .opc-stars-heading:has(>.opc-tags-entry-open):has(>.opc-stars-entry-listen:not([hidden]))>.opc-stars-head{grid-area:1/1/4/6}
:is(#item-stars,#stars-pane) .opc-stars-heading:has(>.opc-tags-entry-open):has(>.opc-stars-entry-listen:not([hidden]))>.opc-tags-entry-open{grid-area:1/4}
:is(#item-stars,#stars-pane) .opc-stars-heading:has(>.opc-tags-entry-open):has(>.opc-stars-entry-listen:not([hidden]))>.opc-stars-entry-more{grid-area:1/5}
#history-rounds-list>li>.round-tags-open{grid-column:2;grid-row:1;justify-self:end;align-self:start;z-index:1;margin-right:52px}
#history-rounds-list>li:has(>.round-tags-open) .round-head{padding-right:78px}
`;
    (doc.head || doc.documentElement).append(sheet);
  }

  globalThis.opcItemTags = Object.freeze({bar, admits, signature, appearance, attach, chips, decorate, edit, row, button:tagButton, clearFilter, offered, usable,
    tagsOf: key => (usable() ? tagsOf(key) : []).map(tag => ({...tag})), all: () => ordered.map(tag => ({...tag})), COLORS: COLORS.map(([name]) => name)});
  if (recorded()) marks();
})();
