'use strict';

// ❓ Help, on the desktop header and the /m top row: one button ([data-opc-help]) opens one modal with tabs, each tab a
// list of expanders whose rows are short labelled fields. The content is data (help-content.js, window.opcHelpContent);
// this file only renders it, so a new tab or entry is a content edit, not code. Escape, Close or the backdrop closes it.
const managerHelp = (() => {
  let overlay = null, current = null, opener = null;

  // `code`, **bold** and *italic* on escaped text: the content's only markup. Code spans are set aside first, so bold may
  // wrap one and an asterisk inside one stays literal.
  function inline(text) {
    const codes = [];
    return String(text ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]))
      .replace(/`([^`]+)`/g, (_, code) => `\u0000${codes.push(code) - 1}\u0000`)
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>').replace(/\*([^*\s][^*]*)\*/g, '<em>$1</em>')
      .replace(/\u0000(\d+)\u0000/g, (_, n) => `<code>${codes[n]}</code>`);
  }

  function el(tag, cls, html) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (html != null) node.innerHTML = html;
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

  function entry(item) {
    const box = el('details', 'opc-help-entry');
    box.open = !!item.open;
    const head = box.appendChild(el('summary'));
    head.appendChild(el('span', 'opc-help-name', inline(item.name)));
    head.appendChild(el('span', 'opc-help-summary', inline(item.summary)));
    const body = box.appendChild(el('div', 'opc-help-body'));
    if ((item.fields || []).length) {
      const grid = body.appendChild(el('dl', 'opc-help-fields'));
      for (const [label, text] of item.fields) {
        grid.appendChild(el('dt', '', inline(label)));
        grid.appendChild(el('dd', '', inline(text)));
      }
    }
    body.appendChild(blocks(item.more));
    return box;
  }

  function showTab(id) {
    const tabs = (window.opcHelpContent || {}).tabs || [];
    const tab = tabs.find(t => t.id === id) || tabs[0];
    if (!overlay || !tab) return;
    current = tab.id;
    for (const b of overlay.querySelectorAll('[role="tab"]')) b.setAttribute('aria-selected', String(b.dataset.tab === tab.id));
    const panel = overlay.querySelector('.opc-help-panel');
    panel.replaceChildren();
    if (tab.intro) panel.appendChild(el('p', 'opc-help-intro', inline(tab.intro)));
    for (const item of tab.entries || []) panel.appendChild(entry(item));
    const checked = (window.opcHelpContent || {}).checked;
    if (checked) panel.appendChild(el('p', 'opc-help-checked', 'Checked ' + inline(checked)));
    panel.scrollTop = 0;
  }

  function build() {
    const content = window.opcHelpContent || {tabs: []};
    overlay = el('div', 'opc-help-overlay');
    overlay.hidden = true;
    // Its handles are plain text: a tap there opens View behind this modal (handle-links.js), so they stay unlinked.
    overlay.setAttribute('data-opc-no-handles', '');
    const box = overlay.appendChild(el('div', 'opc-help-box'));
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.setAttribute('aria-label', 'Help');
    const bar = box.appendChild(el('div', 'opc-help-bar'));
    const tabs = bar.appendChild(el('div', 'opc-help-tabs'));
    tabs.setAttribute('role', 'tablist');
    for (const tab of content.tabs || []) {
      const b = tabs.appendChild(el('button', '', inline(tab.title)));
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.dataset.tab = tab.id;
      b.addEventListener('click', () => showTab(tab.id));
    }
    const close = bar.appendChild(el('button', 'opc-help-close', 'Close'));
    close.type = 'button';
    close.addEventListener('click', hideHelp);
    box.appendChild(el('div', 'opc-help-panel')).setAttribute('role', 'tabpanel');
    overlay.addEventListener('click', e => { if (e.target === overlay) hideHelp(); });
    overlay.addEventListener('keydown', e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); hideHelp(); } });
    document.body.appendChild(overlay);
  }

  // @beacon[
  //   id=opc-pane@openHelp,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Opens the ❓ Help modal (desktop header and /m top row): built once from window.opcHelpContent (help-content.js, data only), its tabs and expanders rendered fresh at each open, focus on Close; Escape, Close or the backdrop hides it and returns focus to the button.,
  // ]
  function openHelp(tabId) {
    if (!overlay) build();
    opener = document.activeElement;
    showTab(tabId || current);
    overlay.hidden = false;
    document.documentElement.classList.add('opc-help-open');
    for (const b of document.querySelectorAll('[data-opc-help]')) b.setAttribute('aria-expanded', 'true');
    overlay.querySelector('.opc-help-close').focus({preventScroll: true});
  }

  function hideHelp() {
    if (!overlay || overlay.hidden) return;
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
  return Object.freeze({open: openHelp, hide: hideHelp, mount, isOpen: () => !!overlay && !overlay.hidden});
})();
window.managerHelp = managerHelp;
