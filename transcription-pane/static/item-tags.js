// 🏷 Tags for the ★ Starred list (item-stars.js), on the desktop's ★ Starred pane and the phone's ★ tab alike: colour-coded
// tags Dan puts on starred and noted items, the list's tag filter, and the one panel that tags an item and manages the
// tags (new, rename, recolour, delete, tag or untag everything the list shows). State, order, optimistic paint and the
// refresh cadence are opcMarks.kind('item-tags') — the one marks client over /api/marks/item-tags (marks.py
// ItemTagsKind, one Library document). Nothing is kept here but that kind's last answer and one display preference
// (which chips are lit, per device). A tag is tag:<id> → {name, color}; an item's tags are item:<item key> → {tags:
// [ids]}, keyed by the ★ list's own permanent item key, never a copy of the item. The ★ list consults this module where
// the page loads it (opcItemTags); without it, or on a pane server from before the kind (404: gone for good), the list
// is exactly as it was. Interface for the list: bar(doc, hooks), admits(key), signature(), chips(key, box, doc),
// edit(key, anchor, title), clearFilter(), offered().
(function () {
  'use strict';
  const KIND = 'item-tags', SELECT_KEY = 'pane_stars_tags_v1', STYLE_ID = 'opc-item-tags-style';
  const UNTAGGED = '-';  // the Untagged chip's place in the selection: never a tag id (ids are [a-z0-9]{4,24})
  // The palette, as marks.py ItemTagsKind.COLORS names it; the hues are this page's (one dark theme, glare included).
  const COLORS = [['red', '#ff6b61'], ['orange', '#ff9f43'], ['amber', '#ffd75e'], ['green', '#3fcf7a'], ['teal', '#2ec4b6'],
    ['cyan', '#4cc9f0'], ['blue', '#5b9dff'], ['purple', '#b48cff'], ['pink', '#ff7eb6'], ['gray', '#9aa5b5']];
  const NAME_MAX = 40;
  const defs = new Map();    // tag id → {id, name, color}
  const tagged = new Map();  // item key → its tag ids, as stored (an id no tag defines is skipped wherever it is read)
  const usage = new Map();   // tag id → how many items carry it, in every scope
  let ordered = [];          // the tags by name: the order of the bar, the panel and each row's chips
  let kind = null, wasUsable = false, wasOffered = false;
  let mount = null;          // the open ★ list: {hooks, node, chips, chipOf}
  let panel = null;          // the one panel of this document, built on first use
  let editing = null;        // the item whose panel is open: it stays listed under any tag filter until the panel closes
  let pool = [], counts = new Map(), untagged = 0;  // pool: the keys the list's scope, kinds and text filter last admitted; the chips count from it
  let selection = new Set(remembered());

  function remembered() {
    try { const kept = JSON.parse(localStorage.getItem(SELECT_KEY)); return Array.isArray(kept) ? kept.filter(id => typeof id === 'string') : []; } catch (_) { return []; }
  }
  function recorded() { try { return localStorage.getItem(SELECT_KEY) !== null; } catch (_) { return false; } }
  function remember() {
    try { localStorage.setItem(SELECT_KEY, JSON.stringify([...selection])); } catch (_) { /* a display preference only */ }
  }
  // The kind joins the page's one marks cadence when the ★ list first mounts its bar, so a page that never shows the
  // list asks nothing. A device that has shown the tagged list before (its chip choice is on record, lit or not) asks as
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
  //   comment=Copies the item-tags kind's current document into this module's maps and tells the open ★ list which item keys changed (a tag's own change is every item carrying it) so only those rows repaint. While a chip is lit the list also reconciles its membership; with none lit a tag change cannot move an item so its rows are patched in place and the chips recount from the list's last admitted keys. A lit chip whose tag no longer exists goes out. When an older server answers 404 every shown row repaints once so its menu loses 🏷 Tags.,
  // ]
  function adopt() {
    if (!kind) return;
    const entries = kind.gone() ? {} : kind.entries() || {};
    const nextDefs = new Map(), nextTagged = new Map(), changedTags = new Set(), changed = new Set();
    for (const [key, value] of Object.entries(entries)) {
      if (key.startsWith('tag:')) { if (value && typeof value.name === 'string') nextDefs.set(key.slice(4), {id: key.slice(4), name: value.name, color: value.color}); }
      else if (key.startsWith('item:') && Array.isArray(value?.tags)) nextTagged.set(key, value.tags);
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
      for (const id of [...selection]) if (id !== UNTAGGED && !defs.has(id)) { selection.delete(id); pruned = true; }
      if (pruned || !recorded()) remember();  // the first usable answer puts this device's choice on record (marks, above)
    }
    if (!changed.size && !changedTags.size && !turned && !swung) return;
    // The list first: it reads its reading anchor before it writes, so the bar and the panel are written after it and
    // no layout is forced twice.
    recount();
    if (mount) mount.hooks.repaint(swung ? mount.hooks.shown() : [...changed], filtering());
    paintBar(); paintPanel();
  }

  // ---- the list's side: its filter, its bar and each row's chips
  // Whether the list shows this item under the lit chips: any lit tag it carries, or Untagged when it carries none.
  function admits(key) {
    if (!filtering() || key === editing) return true;
    let any = false;
    for (const id of tagged.get(key) || []) if (defs.has(id)) { if (selection.has(id)) return true; any = true; }
    return !any && selection.has(UNTAGGED);
  }
  // Changes exactly when the lit chips do (and '' while nothing filters), so the list knows to reconcile its membership.
  function signature() { return filtering() ? [...selection].sort().join(' ') : ''; }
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
  //   comment=The ★ list's tag bar for one mount on either device: 🏷 Tags (the panel) then All, Untagged and one chip per tag with its count among the items the list's scope kinds and text filter admit. Lit chips filter the list to items carrying any of them (All puts every chip out); the choice is remembered per device and a way in drops it. Hidden while the tags are not known. hooks are the list's own repaint(keys, structure) refilter() shown() and label(key); counted(pool) repaints the counts after each reconcile; dispose leaves the list as it was.,
  // ]
  function bar(doc, hooks) {
    style(doc);
    const node = make(doc, 'div', 'opc-tags-bar'), manage = make(doc, 'button', 'opc-tags-manage', '🏷 Tags'), chips = make(doc, 'div', 'opc-tags-chips');
    node.setAttribute('role', 'group'); node.setAttribute('aria-label', 'Tags: filter the list, or manage them');
    manage.title = 'Tags: add, rename, recolour or delete them, and tag everything the list shows';
    manage.addEventListener('click', () => openPanel(null, manage));
    node.append(manage, chips);
    marks();  // before this mount exists: the list is still being built, and paints itself once it is
    mount = {hooks, node, chips, chipOf: new Map()}; pool = [];
    recount(); paintBar();
    const mine = mount;
    return {node, counted, dispose() { if (mount === mine) { closePanel(); mount = null; pool = []; } }};
  }
  function counted(keys) { pool = keys; recount(); paintBar(); }
  function recount() {
    counts = new Map(); untagged = 0;
    for (const key of pool) {
      let any = false;
      for (const id of tagged.get(key) || []) if (defs.has(id)) { any = true; counts.set(id, (counts.get(id) || 0) + 1); }
      if (!any) untagged++;
    }
  }
  function choose(id) {
    if (id === '') selection.clear(); else if (!selection.delete(id)) selection.add(id);
    remember(); paintBar();
    mount?.hooks.refilter();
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
        button.addEventListener('click', () => choose(id));
        chipOf.set(id, button);
      }
      paintPill(button, name, color, n);
      attrOf(button, 'aria-pressed', String(id === '' ? !selection.size : selection.has(id)));
      attrOf(button, 'title', title);
      wanted.push(button);
    };
    if (ordered.length) {
      chip('', 'All', 'gray', '', 'Every item, tagged or not');
      chip(UNTAGGED, 'Untagged', 'gray', untagged, 'Only the items that carry no tag yet');
      for (const tag of ordered) chip(tag.id, tag.name, tag.color, counts.get(tag.id) || 0, 'Only the items tagged “' + tag.name + '” (several lit chips: any of them)');
    }
    for (const [id, button] of chipOf) if (!wanted.includes(button)) { button.remove(); chipOf.delete(id); }
    wanted.forEach((button, at) => { if (chips.children[at] !== button) chips.insertBefore(button, chips.children[at] || null); });
  }
  // A row's chips, painted into its own box (made on its first tag; null while the item carries none, so an untagged
  // row gains no element). A press on them opens that item's tags and never opens or closes the entry.
  function chips(key, box, doc) {
    const tags = usable() ? tagsOf(key) : [];
    if (!tags.length) return null;
    if (!box) {
      box = make(doc, 'div', 'opc-stars-tags'); box.tabIndex = 0; box.setAttribute('role', 'button');
      const open = event => { event.preventDefault(); event.stopPropagation(); edit(box.dataset.key, box, mount?.hooks.label(box.dataset.key) || ''); };
      box.addEventListener('click', open);
      box.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') open(event); });
    }
    box.dataset.key = key;
    const said = tags.map(tag => tag.id + '\n' + tag.color + '\n' + tag.name).join('\n\n');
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
  // Tag or untag everything the list shows now, as one operation the panel can undo exactly (each item's list as it was).
  async function tagShown(id, on) {
    const tag = defs.get(id), keys = mount?.hooks.shown() || [], changes = {};
    if (!tag) return;
    for (const key of keys) if ((tagged.get(key) || []).includes(id) !== on) changes[key] = on ? {add: [id]} : {remove: [id]};
    const n = Object.keys(changes).length, items = n === 1 ? ' item' : ' items';
    if (!n) return say(on ? 'Every item shown already has “' + tag.name + '”.' : 'No item shown has “' + tag.name + '”.');
    say((on ? 'Tagging ' : 'Untagging ') + n + items + '…');
    const receipt = await marks().setMany(changes);
    if (!receipt) return say('Not saved.');
    say((receipt.ok ? '' : 'Not all saved: ') + (on ? 'Tagged ' : 'Untagged ') + n + items + (on ? ' “' : ' from “') + tag.name + '”.',
      () => { say('Undoing…'); void marks().undo(receipt).then(undone => say(undone?.ok ? 'Undone.' : 'Undo not saved.')); });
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
    const tag = defs.get(id), n = usage.get(id) || 0;
    if (!tag || !globalThis.confirm('Delete the tag “' + tag.name + '”?\n\n' + (n ? 'It comes off ' + n + (n === 1 ? ' item. ' : ' items. ') : 'No item carries it. ') +
      'The items, their stars and their notes stay as they are.')) return;
    if (selection.delete(id)) remember();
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
    const head = make(doc, 'div', 'opc-tags-panel-head'), title = make(doc, 'span', 'opc-tags-panel-title'), mode = make(doc, 'button', 'opc-tags-panel-mode'), close = make(doc, 'button', 'opc-tags-panel-close', '✕');
    close.title = 'Close (Escape)'; close.setAttribute('aria-label', 'Close');
    head.append(title, mode, close);
    const pills = make(doc, 'div', 'opc-tags-pills'), hint = make(doc, 'p', 'opc-tags-hint');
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
    node.append(head, pills, hint, editor, form, status);
    close.addEventListener('click', closePanel);
    mode.addEventListener('click', () => { leaveItem(); panel.current = null; say(''); paintPanel(); place(); });
    node.addEventListener('toggle', event => { if (event.newState !== 'open') { win?.visualViewport?.removeEventListener('resize', place); leaveItem(); } });
    doc.body.append(node);
    panel = {node, title, mode, pills, hint, editor, name, swatches, all, none, form, fresh, said, undo: null, undoButton: undo, pillOf: new Map(), item: null, itemTitle: '', current: null, anchor: null};
    return panel;
  }
  // The panel's item is done with: it may now leave a filtered list it no longer belongs to.
  function leaveItem() {
    const key = panel?.item;
    if (panel) panel.item = null;
    if (editing === null && !key) return;
    editing = null;
    if (key) mount?.hooks.repaint([key], true);
  }
  function say(text, undo = null) {
    if (!panel) return;
    textOf(panel.said, text); panel.undo = undo; panel.undoButton.hidden = !undo;
  }
  function paintPanel() {
    if (!panel || !panel.node.matches(':popover-open')) return;
    const doc = panel.node.ownerDocument, item = panel.item, wanted = [];
    if (panel.current && !defs.has(panel.current)) panel.current = null;
    textOf(panel.title, item ? '🏷 Tags · ' + (panel.itemTitle || 'this item') : '🏷 Tags');
    panel.node.setAttribute('aria-label', item ? 'Tags of this item' : 'Tags');
    panel.mode.hidden = !item || !ordered.length;
    textOf(panel.mode, '✎ Edit tags');
    panel.mode.title = 'Rename, recolour or delete tags, or tag everything the list shows';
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
      attrOf(button, 'title', item ? (on ? 'On this item: press to take it off' : 'Press to put it on this item') :
        '“' + tag.name + '” is on ' + (usage.get(tag.id) || 0) + ' item(s): press to rename, recolour or delete it, or tag everything shown');
      wanted.push(button);
    }
    for (const [id, button] of panel.pillOf) if (!wanted.includes(button)) { button.remove(); panel.pillOf.delete(id); }
    wanted.forEach((button, at) => { if (panel.pills.children[at] !== button) panel.pills.insertBefore(button, panel.pills.children[at] || null); });
    panel.pills.hidden = !ordered.length;
    textOf(panel.hint, !ordered.length ? 'No tags yet. Name the first one below' + (item ? ': it goes on this item.' : '.') :
      item ? 'Press a tag to put it on this item, or to take it off.' : panel.current ? '' : 'Press a tag to rename, recolour or delete it, or to tag everything the list shows.');
    panel.hint.hidden = !panel.hint.textContent;
    const tag = item ? null : defs.get(panel.current);
    panel.editor.hidden = !tag;
    if (tag) {
      if (doc.activeElement !== panel.name || panel.name.dataset.tag !== tag.id) panel.name.value = tag.name;
      panel.name.dataset.tag = tag.id;
      for (const swatch of panel.swatches.children) attrOf(swatch, 'aria-pressed', String(swatch.dataset.tagColor === tag.color));
      const shown = mount?.hooks.shown() || [], have = shown.filter(key => (tagged.get(key) || []).includes(tag.id)).length;
      textOf(panel.all, '＋ Tag all ' + shown.length + ' shown'); panel.all.disabled = have === shown.length;
      panel.all.title = 'Put “' + tag.name + '” on every item the list shows now (' + (shown.length - have) + ' to add); Undo is offered';
      textOf(panel.none, '− Untag the ' + have + ' shown'); panel.none.disabled = !have;
      panel.none.title = 'Take “' + tag.name + '” off every item the list shows now; Undo is offered';
    }
    panel.fresh.placeholder = item ? 'New tag for this item…' : 'New tag…';
    panel.fresh.setAttribute('aria-label', item ? 'A new tag for this item' : 'A new tag');
  }
  // Beside its anchor, inside the visible screen (the phone's keyboard included: it follows the visual viewport).
  function place() {
    if (!panel?.node.matches(':popover-open')) return;
    const {node, anchor} = panel, doc = node.ownerDocument, win = doc.defaultView, viewport = win.visualViewport;
    const left = viewport?.offsetLeft || 0, top = viewport?.offsetTop || 0;
    const width = viewport?.width || doc.documentElement.clientWidth, height = viewport?.height || win.innerHeight;
    node.style.maxHeight = Math.max(160, height - 16) + 'px';
    const r = anchor?.isConnected ? anchor.getBoundingClientRect() : {left, right: left + width, top, bottom: top}, p = node.getBoundingClientRect();
    node.style.left = Math.round(Math.max(left + 8, Math.min(r.left, left + width - p.width - 8))) + 'px';
    const below = r.bottom + 4, above = r.top - p.height - 4;
    node.style.top = Math.round(Math.max(top + 8, Math.min(below + p.height <= top + height - 8 ? below : above, top + height - p.height - 8))) + 'px';
  }
  function openPanel(item, anchor, title = '') {
    const doc = anchor?.ownerDocument || mount?.node.ownerDocument;
    if (!doc) return false;
    if (!usable()) { globalThis.opcItemStars?.report?.('Tags are not available yet: reload once the pane server has restarted'); return false; }
    ensurePanel(doc);
    if (panel.item && panel.item !== item) leaveItem();
    Object.assign(panel, {item: item || null, itemTitle: title, anchor, current: item ? null : panel.current});
    editing = item || null;
    say('');
    if (!panel.node.matches(':popover-open')) {
      try { panel.node.showPopover({source: anchor}); } catch (_) { try { panel.node.showPopover(); } catch (__) { return false; } }
      doc.defaultView?.visualViewport?.addEventListener('resize', place);
    }
    paintPanel(); place();
    return true;
  }
  function closePanel() {
    if (panel?.node.matches(':popover-open')) panel.node.hidePopover(); else leaveItem();
  }
  // @beacon[
  //   id=opc-pane@opcItemTags.edit,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Opens the one tags panel on one ★ list item by its permanent item key (the entry's 🏷 Tags action or a press on its chips; title is the list's own label for it). A press on a tag puts it on or takes it off at once through the marks client and a new name makes a tag and puts it on. While the panel is open the item stays listed under any tag filter; it leaves the list only when the panel closes. False while the tags are not usable.,
  // ]
  function edit(key, anchor, title = '') {
    return typeof key === 'string' && key.startsWith('item:') ? openPanel(key, anchor, title) : false;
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
:is(#item-stars,#stars-pane,#m-stars,#m-starred,.opc-tags-panel) button.opc-tag{cursor:pointer;border:1px solid color-mix(in srgb,var(--tag) 55%,transparent);border-radius:999px;
  background:transparent;color:color-mix(in srgb,var(--tag) 45%,#fff)}
:is(#item-stars,#stars-pane,#m-stars,#m-starred,.opc-tags-panel) button.opc-tag[aria-pressed="true"]{background:color-mix(in srgb,var(--tag) 48%,transparent);border-color:var(--tag);color:#fff;font-weight:650}
button.opc-tag:focus-visible,.opc-stars-tags:focus-visible,.opc-tags-swatch:focus-visible{outline:2px solid #9ac3ff;outline-offset:1px}
.opc-tags-bar{flex:none;display:flex;align-items:flex-start;gap:6px;min-width:0}
.opc-tags-bar[hidden],.opc-tags-panel [hidden]{display:none}
.opc-tags-manage{flex:none;white-space:nowrap}
.opc-tags-chips{flex:1 1 auto;display:flex;align-items:center;gap:5px;min-width:0}
.opc-stars-tags{display:flex;flex-wrap:wrap;gap:4px;margin-top:4px;cursor:pointer;border-radius:6px}
:is(#item-stars,#stars-pane) .opc-tags-chips{flex-wrap:wrap}
:is(#item-stars,#stars-pane) button.opc-tag{padding:1px 9px 1px 7px;font-size:12px}
:is(#m-stars,#m-starred) .opc-tags-bar{align-items:center}
:is(#m-stars,#m-starred) .opc-tags-chips{overflow-x:auto;overscroll-behavior-x:contain;scrollbar-width:none;-webkit-overflow-scrolling:touch;padding-block:2px}
:is(#m-stars,#m-starred) .opc-tags-chips::-webkit-scrollbar{display:none}
:is(#m-stars,#m-starred) button.opc-tag{flex:none;min-height:38px;padding:4px 12px 4px 10px;font-size:14px}
:is(#m-stars,#m-starred) .opc-tags-manage{min-height:38px;padding:4px 10px;font-size:14px;border-radius:10px}
:is(#m-stars,#m-starred) .opc-stars-tags .opc-tag{font-size:12.5px}
.opc-tags-panel{position:fixed;inset:auto;margin:0;box-sizing:border-box;width:min(380px,calc(100vw - 16px));padding:10px;overflow-y:auto;overscroll-behavior:contain;
  border:1px solid var(--line-strong,var(--control-border,#59667d));border-radius:10px;background:var(--surface-3,var(--control,#202837));color:var(--text,#e4e8ef);
  box-shadow:0 6px 24px #0009;font:400 14px/1.4 system-ui,-apple-system,sans-serif;text-align:left}
.opc-tags-panel:popover-open{display:flex;flex-direction:column;gap:9px}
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
`;
    (doc.head || doc.documentElement).append(sheet);
  }

  globalThis.opcItemTags = Object.freeze({bar, admits, signature, chips, edit, clearFilter, offered, usable,
    tagsOf: key => (usable() ? tagsOf(key) : []).map(tag => ({...tag})), all: () => ordered.map(tag => ({...tag})), COLORS: COLORS.map(([name]) => name)});
  if (recorded()) marks();
})();
