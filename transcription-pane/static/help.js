'use strict';

// ❓ Help, on the desktop header and in the /m top row's ⋯ menu: one button ([data-opc-help]) opens one wide modal. At its top, always,
// an organizing table (At a glance): the Help's own (three kinds, one rule each, and why), or the open tab's own when that
// tab carries one. Below it the tabs: any tab with sections (a table of contents on the left, one section on the right
// whose expandable rows repeat that tab's three columns; in a tab that asks for it, a row of chips that jump to the
// section's group headings) and the Glossary. The content is data (help-content.js,
// window.opcHelpContent); this file only renders it, so a new entry, section, tab or term is a content edit, not code.
// A link in the text ({{id|words}}) opens another section, or one entry in it, in whichever tab holds it.
// Escape, Close or the backdrop closes it.
const managerHelp = (() => {
  const GLANCE_KEY = 'pane_help_glance_v1';
  // The current rendering only; saved choices are keyed by tab in GLANCE_KEY.
  let overlay = null, opener = null, terms = null, tip = null, pinned = null, glanceOpen = true;
  const content = () => window.opcHelpContent || {tabs: []};
  const plain = text => String(text).replace(/[`*]/g, '').trim().toLowerCase();
  const esc = text => String(text ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));

  // The Glossary's terms by name and alias, lower-cased: what a [[term]] anywhere in the content points at.
  function glossary() {
    if (terms) return terms;
    terms = new Map();
    for (const tab of content().tabs || []) for (const group of tab.glossary || []) for (const item of group.terms || [])
      for (const key of [item.term, ...(item.also || [])]) terms.set(plain(key), item);
    return terms;
  }

  // A section by its id, in whichever tab holds it (ids are unique across tabs).
  const sectionById = id => (content().tabs || []).flatMap(tab => tab.sections || []).find(sec => sec.id === id);

  // `code`, **bold**, *italic*, [[term]] (or [[term|shown]]: a Glossary term, defined on hover or tap) and {{id|shown}}
  // (or {{id/entry|shown}}: a link to that section, or to one entry in it; without `shown`, the section's title) on
  // escaped text: the content's only markup. Code spans are set aside first, so bold may wrap one and an asterisk inside
  // one stays literal. A link to a section that does not exist is plain text (tests/help-modal.html fails it).
  function inline(text) {
    const codes = [], code = s => s.replace(/\u0000(\d+)\u0000/g, (_, n) => `<code>${codes[n]}</code>`);
    return code(esc(text)
      .replace(/`([^`]+)`/g, (_, c) => `\u0000${codes.push(c) - 1}\u0000`)
      .replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, key, shown) => {
        const name = plain(key.replace(/\u0000(\d+)\u0000/g, (__, n) => codes[n]).replace(/&(amp|lt|gt|quot);/g, (__, c) => ({amp: '&', lt: '<', gt: '>', quot: '"'}[c])));
        return glossary().has(name) ? `<span class="opc-help-term" data-term="${esc(name)}">${shown || key}</span>` : shown || key;
      })
      .replace(/\{\{([\w-]+)(?:\/([\w-]+))?(?:\|([^}]+))?\}\}/g, (_, id, item, shown) => {
        const sec = sectionById(id);
        return sec ? `<a class="opc-help-go" href="#" data-go="${id}"${item ? ` data-entry="${item}"` : ''}>${shown || esc(sec.title)}</a>` : shown || id;
      })
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>').replace(/\*([^*\s][^*]*)\*/g, '<em>$1</em>'));
  }

  function el(tag, cls, html) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (html != null) node.innerHTML = html;
    return node;
  }

  function button(cls, html, onClick) {
    const node = el('button', cls, html);
    node.type = 'button';
    node.addEventListener('click', onClick);
    return node;
  }

  // Paragraphs, with consecutive "- " lines gathered into one list.
  function blocks(lines) {
    const out = document.createDocumentFragment();
    let list = null;
    for (const line of lines || []) {
      if (String(line).startsWith('- ')) {
        list = list || out.appendChild(el('ul', 'opc-help-list'));
        list.appendChild(el('li', '', inline(String(line).slice(2))));
      } else {
        list = null;
        out.appendChild(el('p', 'opc-help-more', inline(line)));
      }
    }
    return out;
  }

  // {columns, rows: [[cell …] …]}: a plain table; on the phone each cell carries its column's name (data-label).
  function table(data, cls) {
    const node = el('table', cls), head = node.appendChild(el('thead')).appendChild(el('tr')), body = node.appendChild(el('tbody'));
    for (const name of data.columns) head.appendChild(el('th', '', inline(name))).scope = 'col';
    for (const cells of data.rows) {
      const row = body.appendChild(el('tr'));
      cells.forEach((cell, i) => { row.appendChild(el('td', '', inline(cell))).dataset.label = data.columns[i]; });
    }
    return node;
  }

  // Command or example lines as one block; a line starting "# " is a remark. Each line carries its own indent (--i, at
  // most 12), so that a section's worked example can hang a wrapped line under its start (help.css).
  function pre(lines) {
    const node = el('pre', 'opc-help-run');
    for (const line of lines)
      node.appendChild(el('span', line.startsWith('# ') ? 'opc-help-rem' : '', esc(line) + '\n')).style.setProperty('--i', Math.min(line.search(/\S|$/), 12));
    return node;
  }

  // The top of the Help: an organizing table and the reasons beneath it. A row's kind opens its section. `tabId` names
  // the tab the table belongs to; the Help's own (no tab) shows above every tab that carries none.
  function glance(data, tabId) {
    const box = el('div', 'opc-help-glance');
    box.id = 'opc-help-glance' + (tabId ? '-' + tabId : '');
    box.dataset.tab = tabId || '';
    box.dataset.title = data.title;
    box.dataset.sub = data.sub || '';
    const node = box.appendChild(table({columns: data.columns, rows: data.rows.map(row => ['', ...row.cells])}, 'opc-help-kinds'));
    [...node.tBodies[0].rows].forEach((row, i) => {
      const kind = data.rows[i], cell = el('th', 'opc-help-kind');
      cell.scope = 'row';
      row.dataset.section = kind.section;
      cell.appendChild(button('', inline(kind.kind), () => showSection(kind.section)));
      cell.appendChild(el('span', '', inline(kind.sub)));
      row.replaceChild(cell, row.cells[0]);
    });
    const why = box.appendChild(el('div', 'opc-help-why'));
    why.appendChild(el('h3', '', inline(data.whyTitle)));
    const list = why.appendChild(el('ul'));
    for (const line of data.why) list.appendChild(el('li', '', inline(line)));
    return box;
  }

  // @beacon[
  //   id=opc-pane@helpEntry,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One expandable row of the ❓ Help from one content entry. Closed: its name (command and tag under it) and the three cells every row answers (the prompt goes in · the long answer lives · what comes back). Open: the brief (why or the trade-off) then the command (under runLabel when the entry gives one - a worked example rather than a command) and the labelled fields then the fine print folded. Its category picks its colour (data-cat).,
  // ]
  function entry(item, columns) {
    const box = el('details', 'opc-help-entry' + (item.small ? ' opc-help-small' : ''));
    box.id = 'opc-help-e-' + item.id;
    box.dataset.cat = item.cat || '';
    const head = box.appendChild(el('summary')), name = head.appendChild(el('span', 'opc-help-name'));
    name.appendChild(el('span', 'opc-help-label', inline(item.name)));
    if (item.cmd) name.appendChild(el('span', 'opc-help-cmd', inline('`' + item.cmd + '`')));
    if (item.tag) name.appendChild(el('span', 'opc-help-tag', inline(item.tag)));
    [item.in, item.lives, item.back].forEach((text, i) => { head.appendChild(el('span', 'opc-help-cell', inline(text))).dataset.label = columns[i]; });
    const body = box.appendChild(el('div', 'opc-help-ebody'));
    if ((item.brief || []).length) {
      const brief = body.appendChild(el('div', 'opc-help-brief'));
      brief.dataset.blocks = item.brief.length;
      for (const part of item.brief) {
        const block = brief.appendChild(el('section', 'opc-help-block'));
        if (part.title) block.appendChild(el('h4', '', inline(part.title)));
        block.appendChild(blocks(part.lines));
      }
    }
    if (item.run || (item.fields || []).length) {
      const grid = body.appendChild(el('dl', 'opc-help-fields'));
      if (item.run) {
        grid.appendChild(el('dt', '', inline(item.runLabel || 'The command')));
        grid.appendChild(el('dd')).appendChild(pre(item.run));
      }
      for (const [label, text] of item.fields || []) {
        grid.appendChild(el('dt', '', inline(label)));
        grid.appendChild(el('dd', '', inline(text)));
      }
    }
    if ((item.fine || []).length) {
      const fine = body.appendChild(el('details', 'opc-help-fine'));
      fine.appendChild(el('summary', '', 'Fine print'));
      fine.appendChild(blocks(item.fine));
    }
    return box;
  }

  // One section's page: its definition, then its rows in order: entries (under the column header, which starts at the
  // first group that holds one), group headings, plain notes (a `mark` puts a badge on one: Today, Not yet, Not
  // settled), tables, lists and worked examples (code). When the tab asks for it (`jump`), a section with several group
  // headings gets a row of chips under its definition, one a heading, that jump to them: on the phone, where a long
  // section is one scroll, that row stays in view under the tabs.
  function section(sec, columns, jump) {
    const page = el('div', 'opc-help-page'), groups = [];
    page.dataset.section = sec.id;
    const head = page.appendChild(el('div', 'opc-help-sec-head'));
    head.appendChild(el('h2', '', inline(sec.title) + (sec.sub ? `<span>${inline(sec.sub)}</span>` : '')));
    head.appendChild(blocks(sec.lead));
    if ((sec.cards || []).length) {
      const cards = head.appendChild(el('div', 'opc-help-cards'));
      for (const card of sec.cards) {
        const box = cards.appendChild(el('section', 'opc-help-card'));
        box.dataset.cat = card.cat || '';
        box.appendChild(el('h3', '', inline(card.title)));
        box.appendChild(blocks(card.lines));
      }
    }
    // The column header sits above the first group that holds a row (above that row when no heading leads it), so what
    // a section says before its rows (a table of its own, notes) is never under it.
    const items = sec.items || [], row = items.findIndex(item => item.id);
    let colsAt = row;
    for (let at = row - 1; at >= 0; at--) if (items[at].group) { colsAt = at; break; }
    for (const [at, item] of items.entries()) {
      if (at === colsAt) {
        const cols = page.appendChild(el('div', 'opc-help-cols'));
        cols.appendChild(el('span'));
        for (const name of columns) cols.appendChild(el('span', '', inline(name)));
      }
      if (item.group) {
        const group = page.appendChild(el('h3', 'opc-help-group', inline(item.group) + (item.sub ? `<span>${inline(item.sub)}</span>` : '')));
        group.dataset.cat = item.cat || '';
        groups.push([group, item.group]);
      } else if (item.note) {
        const note = page.appendChild(el('p', 'opc-help-note', (item.mark ? `<b class="opc-help-mark">${esc(item.mark)}</b>` : '') + inline(item.note)));
        if (item.mark) note.dataset.mark = plain(item.mark).replace(/\s+/g, '-');
      } else if (item.table) page.appendChild(table(item.table, 'opc-help-table'));
      else if (item.text) page.appendChild(el('div', 'opc-help-text')).appendChild(blocks(item.text));
      else if (item.code) page.appendChild(pre(item.code));
      else if (item.list) {
        const list = page.appendChild(el('dl', 'opc-help-cases'));
        for (const [name, text] of item.list) {
          list.appendChild(el('dt', '', inline(name)));
          list.appendChild(el('dd', '', inline(text)));
        }
      } else page.appendChild(entry(item, columns));
    }
    if (jump && groups.length > 1) {
      const nav = el('nav', 'opc-help-jump');
      nav.setAttribute('aria-label', 'On this page');
      nav.appendChild(el('span', 'opc-help-jump-label', 'On this page'));
      for (const [group, title] of groups) nav.appendChild(button('', inline(title), () => group.scrollIntoView({block: 'start'}))).dataset.cat = group.dataset.cat;
      page.insertBefore(nav, head.nextSibling);
      page.classList.add('opc-help-jumps');
    }
    return page;
  }

  // The kinds tab: the table of contents (sections; the open section lists its entries) and the pages beside it.
  function kinds(tab) {
    const pane = el('div', 'opc-help-pane opc-help-kinds-pane'), toc = pane.appendChild(el('nav', 'opc-help-toc')), main = pane.appendChild(el('div', 'opc-help-main'));
    toc.setAttribute('aria-label', 'Sections');
    for (const sec of tab.sections) {
      if (sec.aside && !toc.querySelector('.opc-help-toc-rule')) toc.appendChild(el('div', 'opc-help-toc-rule'));
      const head = toc.appendChild(button('opc-help-toc-sec' + (sec.aside ? ' opc-help-aside' : ''),
        `<b>${inline(sec.title)}</b>` + (sec.sub ? `<span>${inline(sec.sub)}</span>` : ''), () => showSection(sec.id)));
      head.dataset.section = sec.id;
      const items = toc.appendChild(el('div', 'opc-help-toc-items'));
      items.dataset.section = sec.id;
      for (const item of sec.items || []) {
        if (!item.id) continue;
        const link = items.appendChild(button('opc-help-toc-item' + (item.small ? ' opc-help-small' : ''), inline(item.toc || item.name), () => showSection(sec.id, item.id)));
        link.dataset.cat = item.cat || '';
      }
      main.appendChild(section(sec, tab.columns || [], tab.jump));
    }
    return pane;
  }

  // The Glossary tab: every term in groups, with a box that narrows them as you type.
  function glossaryPane(tab) {
    const pane = el('div', 'opc-help-pane opc-help-glossary'), find = pane.appendChild(el('input', 'opc-help-find'));
    find.type = 'search';
    find.placeholder = 'Find a term…';
    find.setAttribute('aria-label', 'Find a term');
    if (tab.intro) pane.appendChild(el('p', 'opc-help-gloss-intro', inline(tab.intro)));
    const groups = pane.appendChild(el('div', 'opc-help-gloss-groups'));
    for (const group of tab.glossary) {
      const box = groups.appendChild(el('section', 'opc-help-gloss-group'));
      box.appendChild(el('h3', '', inline(group.title)));
      const list = box.appendChild(el('dl'));
      for (const item of group.terms) {
        const row = list.appendChild(el('div', 'opc-help-gloss-term'));
        row.dataset.find = plain([item.term, ...(item.also || []), item.text].join(' '));
        row.appendChild(el('dt', '', inline(item.term)));
        row.appendChild(el('dd', '', inline(item.text)));
      }
    }
    const none = pane.appendChild(el('p', 'opc-help-gloss-none', 'No term matches.'));
    none.hidden = true;
    find.addEventListener('input', () => {
      const words = plain(find.value).split(/\s+/).filter(Boolean);
      let shown = 0;
      for (const box of groups.children) {
        let any = false;
        for (const row of box.querySelectorAll('.opc-help-gloss-term')) {
          row.hidden = !words.every(word => row.dataset.find.includes(word));
          any = any || !row.hidden;
          shown += row.hidden ? 0 : 1;
        }
        box.hidden = !any;
      }
      none.hidden = shown > 0;
    });
    return pane;
  }

  // The organizing table above a tab: the tab's own, else the Help's.
  function glanceOf(tabId) {
    const boxes = [...overlay.querySelectorAll('.opc-help-glance')];
    return boxes.find(box => box.dataset.tab === tabId) || boxes.find(box => !box.dataset.tab);
  }

  // Marks one section of one tab as the one on show: in that tab's contents, among its pages and in its organizing table.
  function place(tab, sec) {
    const pane = overlay.querySelector('.opc-help-kinds-pane[data-tab="' + tab.id + '"]'), box = glanceOf(tab.id);
    for (const head of pane.querySelectorAll('.opc-help-toc-sec')) head.setAttribute('aria-current', String(head.dataset.section === sec.id));
    for (const items of pane.querySelectorAll('.opc-help-toc-items')) items.hidden = items.dataset.section !== sec.id;
    for (const page of pane.querySelectorAll('.opc-help-page')) page.hidden = page.dataset.section !== sec.id;
    for (const row of box ? box.querySelectorAll('tr[data-section]') : []) row.classList.toggle('opc-help-here', row.dataset.section === sec.id);
    return pane;
  }

  // @beacon[
  //   id=opc-pane@helpShowSection,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Shows one section of the ❓ Help beside its table of contents (managerHelp.show) - in whichever tab holds that section id (section ids are unique across tabs) and switching to that tab: marks it current and lists its entries in the contents and marks its row in that tab's organizing table. With an entry id it opens that entry and brings it to the top; without one the section starts at its top (in a window that scrolls the Help as one - back under the tabs).,
  // ]
  function showSection(id, entryId) {
    const tabs = (content().tabs || []).filter(t => t.sections), tab = tabs.find(t => t.sections.some(s => s.id === id)) || tabs[0];
    if (!overlay || !tab) return;
    const pane = place(tab, tab.sections.find(s => s.id === id) || tab.sections[0]), main = pane.querySelector('.opc-help-main');
    if (pane.hidden) showTab(tab.id);
    const target = entryId && main.querySelector('#opc-help-e-' + entryId);
    if (target) {
      target.open = true;
      target.scrollIntoView({block: 'start'});
    } else if (main.scrollHeight > main.clientHeight) main.scrollTop = 0;
    else {
      // The Help scrolls as one (a short window, the phone): bring the new section's top back under the tabs.
      const body = overlay.querySelector('.opc-help-body'), glance = body.querySelector('.opc-help-glance:not([hidden])');
      const top = glance ? glance.offsetHeight : 0;
      if (body.scrollTop > top) body.scrollTop = top;
    }
  }

  function showTab(id) {
    const tabs = content().tabs || [], tab = tabs.find(t => t.id === id) || tabs[0];
    if (!overlay || !tab) return;
    hideTip();
    for (const b of overlay.querySelectorAll('[role="tab"]')) b.setAttribute('aria-selected', String(b.dataset.tab === tab.id));
    for (const pane of overlay.querySelectorAll('.opc-help-pane')) pane.hidden = pane.dataset.tab !== tab.id;
    overlay.querySelector('.opc-help-box').dataset.tab = tab.id;
    setGlance();
  }

  // Shows or folds the current tab's organizing table (its own, else the Help's), and names it in the bar. No argument
  // reads that tab's saved choice, unfolded if untouched; an explicit toggle saves only that tab, preserving the others.
  function setGlance(open) {
    const tabId = overlay.querySelector('.opc-help-box').dataset.tab, toggle = overlay.querySelector('.opc-help-glance-toggle'), mine = glanceOf(tabId);
    let saved = {};
    try {
      const value = JSON.parse(localStorage.getItem(GLANCE_KEY));
      if (value && typeof value === 'object' && !Array.isArray(value)) saved = value;
    } catch (_) { /* A display preference: unavailable or unreadable storage starts unfolded. */ }
    if (typeof open === 'boolean') {
      saved[tabId] = open;
      try { localStorage.setItem(GLANCE_KEY, JSON.stringify(saved)); } catch (_) { /* The fold still works without storage. */ }
    } else open = saved[tabId] !== false;
    glanceOpen = open;
    for (const box of overlay.querySelectorAll('.opc-help-glance')) box.hidden = !open || box !== mine;
    if (!toggle) return;
    toggle.hidden = !mine;
    if (!mine) return;
    toggle.innerHTML = `<b>${inline(mine.dataset.title)}</b><span>${inline(mine.dataset.sub)}</span>`;
    toggle.setAttribute('aria-controls', mine.id);
    toggle.setAttribute('aria-expanded', String(open));
  }

  // A Glossary term's definition beside the term, inside the window; `pin` keeps it until the next tap.
  function showTip(node, pin) {
    const item = glossary().get(node.dataset.term);
    if (!item) return;
    tip.innerHTML = `<b>${inline(item.term)}</b>${inline(item.text)}`;
    tip.hidden = false;
    pinned = pin ? node : null;
    const at = node.getBoundingClientRect(), width = tip.offsetWidth, height = tip.offsetHeight;
    const below = at.bottom + 6 + height <= window.innerHeight - 6;
    tip.style.left = Math.max(6, Math.min(at.left, window.innerWidth - width - 6)) + 'px';
    tip.style.top = Math.max(6, below ? at.bottom + 6 : at.top - height - 6) + 'px';
  }

  function hideTip() {
    if (tip) tip.hidden = true;
    pinned = null;
  }

  function build() {
    const data = content();
    overlay = el('div', 'opc-help-overlay');
    overlay.hidden = true;
    // Its handles are plain text: a tap there opens View behind this modal (handle-links.js), so they stay unlinked.
    overlay.setAttribute('data-opc-no-handles', '');
    const box = overlay.appendChild(el('div', 'opc-help-box'));
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.setAttribute('aria-label', 'Help');
    const bar = box.appendChild(el('div', 'opc-help-bar'));
    bar.appendChild(el('span', 'opc-help-title', '❓ Help'));
    // The Help's own organizing table, then each tab's own: one shows at a time (setGlance).
    const glances = [[data.glance, '']].concat((data.tabs || []).map(tab => [tab.glance, tab.id])).filter(pair => pair[0]);
    if (glances.length) bar.appendChild(button('opc-help-glance-toggle', '', () => setGlance(!glanceOpen)));
    bar.appendChild(button('opc-help-close', 'Close', hideHelp));
    const body = box.appendChild(el('div', 'opc-help-body'));
    for (const [table, tabId] of glances) body.appendChild(glance(table, tabId));
    const tabs = body.appendChild(el('div', 'opc-help-tabs'));
    tabs.setAttribute('role', 'tablist');
    const panel = body.appendChild(el('div', 'opc-help-panel'));
    panel.setAttribute('role', 'tabpanel');
    for (const tab of data.tabs || []) {
      const b = tabs.appendChild(button('', inline(tab.title), () => showTab(tab.id)));
      b.setAttribute('role', 'tab');
      b.dataset.tab = tab.id;
      const pane = panel.appendChild(tab.glossary ? glossaryPane(tab) : kinds(tab));
      pane.dataset.tab = tab.id;
      if (data.checked) (pane.querySelector('.opc-help-main') || pane).appendChild(el('p', 'opc-help-checked', 'Checked ' + inline(data.checked)));
    }
    tip = overlay.appendChild(el('div', 'opc-help-tip'));
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    // A tap on a term shows its definition and never folds the row it sits in; a tap on a link opens its section (and
    // entry) the same way, never following its href; a tap anywhere else puts a definition away.
    overlay.addEventListener('click', e => {
      const term = e.target.closest('.opc-help-term'), go = e.target.closest('.opc-help-go');
      if (go) {
        e.preventDefault();
        hideTip();
        showSection(go.dataset.go, go.dataset.entry);
      } else if (term) {
        e.preventDefault();
        if (pinned === term) hideTip(); else showTip(term, true);
      } else {
        hideTip();
        if (e.target === overlay) hideHelp();
      }
    });
    overlay.addEventListener('pointerover', e => {
      const term = e.pointerType === 'mouse' && e.target.closest('.opc-help-term');
      if (term && !pinned) showTip(term);
    });
    overlay.addEventListener('pointerout', e => { if (e.pointerType === 'mouse' && !pinned && e.target.closest('.opc-help-term')) hideTip(); });
    overlay.addEventListener('scroll', hideTip, true);
    overlay.addEventListener('keydown', e => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      e.stopPropagation();
      if (tip.hidden) hideHelp(); else hideTip();
    });
    document.body.appendChild(overlay);
    showTab();
    for (const tab of data.tabs || []) if (tab.sections) place(tab, tab.sections[0]);
  }

  // @beacon[
  //   id=opc-pane@openHelp,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the ❓ Help modal (desktop header, and /m's top ⋯ menu): built once from window.opcHelpContent (help-content.js, data only) and kept as left (tab, each tab's section, open entries). Its organizing table (the open tab's own - else the Help's) restores that tab's browser-local fold across closes and reloads; untouched tabs start unfolded. Focus on Close; Escape, Close or the backdrop hides it and returns focus to the button. A tab id opens that tab.,
  // ]
  function openHelp(tabId) {
    if (!overlay) build();
    opener = document.activeElement;
    if (tabId) showTab(tabId);
    setGlance();
    overlay.hidden = false;
    document.documentElement.classList.add('opc-help-open');
    for (const b of document.querySelectorAll('[data-opc-help]')) b.setAttribute('aria-expanded', 'true');
    overlay.querySelector('.opc-help-close').focus({preventScroll: true});
  }

  function hideHelp() {
    if (!overlay || overlay.hidden) return;
    hideTip();
    overlay.hidden = true;
    document.documentElement.classList.remove('opc-help-open');
    for (const b of document.querySelectorAll('[data-opc-help]')) b.setAttribute('aria-expanded', 'false');
    if (opener && typeof opener.focus === 'function') opener.focus({preventScroll: true});
    opener = null;
  }

  function mount() {
    for (const b of document.querySelectorAll('[data-opc-help]')) {
      if (b.dataset.opcHelpWired) continue;
      b.dataset.opcHelpWired = '1';
      b.addEventListener('click', () => (overlay && !overlay.hidden ? hideHelp() : openHelp()));
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, {once: true});
  else mount();
  return Object.freeze({open: openHelp, hide: hideHelp, mount, show: showSection, isOpen: () => !!overlay && !overlay.hidden});
})();
window.managerHelp = managerHelp;
