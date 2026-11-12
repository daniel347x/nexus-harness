/* 📄 Paste MD: the clipboard into the dictation box as Markdown, ported from the TypingMind widget's "📄 Paste MD"
 * (pasteMarkdown / htmlToMarkdownText) for what Microsoft Teams puts on the clipboard: Dan drafts in Teams and wants the
 * bullets and bold to survive the copy.
 *
 * The clipboard's text/html (navigator.clipboard.read) becomes Markdown: `- ` and `1. ` lists, nested ones indented four
 * spaces a level (a list inside an <li> or, as Teams' editor writes it, straight inside the parent list), **bold**,
 * *italic*, ~~strike~~, `code`, [text](url) links, # headings, > quotes, fenced <pre> blocks, simple tables and ---.
 * Bold and italic come from the tags and from the inline styles a browser's copy carries (font-weight 600 or more,
 * font-style italic; Google Docs' <b style="font-weight:normal"> stays plain). Head, style and script never paste;
 * an emoji <img> pastes its alt text. Line spacing: where the copy marks blank lines with empty paragraphs
 * (<p>&nbsp;</p>, <div><br></div>, as Teams does) each paragraph is one line and the empty ones are the blank lines;
 * otherwise paragraphs are Markdown paragraphs, a blank line between. With no HTML the plain text pastes as it is.
 *
 * The insertion is the box's ordinary input (execCommand insertText, undoable), so the page's draft saving and
 * Refine/Send state run exactly as for typing. Self-contained: the page calls opcPasteMarkdown.paste(box, {status}).
 */
'use strict';

const opcPasteMarkdown = (() => {
  // Never pasted: the document head and anything that is not text the reader saw.
  const SKIP = new Set(['head', 'style', 'script', 'noscript', 'template', 'title', 'meta', 'link', 'svg', 'math', 'iframe',
    'object', 'canvas', 'video', 'audio', 'select', 'button', 'input', 'textarea']);
  const BLOCKS = new Set(['address', 'article', 'aside', 'blockquote', 'body', 'center', 'dd', 'details', 'dialog', 'div', 'dl',
    'dt', 'fieldset', 'figcaption', 'figure', 'footer', 'form', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'header', 'html', 'main',
    'nav', 'p', 'section', 'summary']);
  const INDENT = '    ';  // one list level, as the widget had it
  const name = node => node.nodeName.toLowerCase();
  const styleOf = (node, prop) => new RegExp('(?:^|;)\\s*' + prop + '\\s*:\\s*([^;!]+)', 'i').exec(node.getAttribute?.('style') || '')?.[1].trim().toLowerCase();

  // A blank line the way Teams writes one: an empty paragraph or line holding only &nbsp;, a zero-width space or <br>.
  function isSpacer(node) {
    const text = node.textContent;
    return /^(p|div)$/.test(name(node)) && !text.replace(/[​﻿]/g, '').trim() && !node.querySelector('img') &&
      (/[ ​﻿]/.test(text) || !!node.querySelector('br'));
  }
  // A Windows CF_HTML header (Version:0.9 StartHTML:… EndHTML:…) before the markup, when a source hands it over whole.
  function stripHeader(html) {
    if (!/^\s*Version:\s*\d/.test(html)) return html;
    const at = html.indexOf('<');
    return at === -1 ? '' : html.slice(at);
  }
  // An http(s), mailto, tel or ftp link, an Outlook Safe Links wrapper opened to its own address; anything else is no link.
  function linkUrl(raw) {
    let url = String(raw || '').trim();
    try {
      const parsed = new URL(url);
      if (/\.safelinks\.protection\.outlook\.com$/i.test(parsed.hostname) && parsed.searchParams.get('url')) url = parsed.searchParams.get('url');
    } catch (_) { return null; }
    return /^(https?|mailto|tel|ftp):/i.test(url) ? url : null;
  }
  function link(text, href) {
    const bare = s => s.replace(/[*~`]/g, '').trim().replace(/^(mailto|tel):/i, '').replace(/^https?:\/\//i, '').replace(/^www\./i, '').replace(/\/$/, '').toLowerCase();
    if (bare(text) === bare(href)) return /^(mailto|tel):/i.test(href) ? text : href;  // the address itself, shown whole
    return '[' + text.replace(/[[\]]/g, '\\$&') + '](' + href.replace(/ /g, '%20').replace(/\(/g, '%28').replace(/\)/g, '%29') + ')';
  }
  function emojiAlt(img) {
    const alt = (img.getAttribute('alt') || '').trim();
    return alt && alt.length <= 16 && !/[A-Za-z0-9]/.test(alt) ? alt : '';
  }
  function ticks(text) {
    const longest = Math.max(0, ...(text.match(/`+/g) || []).map(run => run.length)), fence = '`'.repeat(longest + 1);
    return fence + (/^`|`$/.test(text) ? ' ' + text + ' ' : text) + fence;
  }

  // ---------------------------------------------------------------- inline runs → Markdown
  // A line is a list of runs {text, b, i, s, href, code}. Markers nest by kind (bold outside italic outside strike
  // outside a link outside code), each around the longest stretch that shares it, white space kept outside the markers.
  const KINDS = ['b', 'i', 's', 'href', 'code'];
  function wrap(kind, value, inner) {
    const lead = /^\s*/.exec(inner)[0], trail = /\s*$/.exec(inner.slice(lead.length))[0];
    const core = inner.slice(lead.length, inner.length - trail.length);
    if (!core) return inner;
    const marked = kind === 'b' ? '**' + core + '**' : kind === 'i' ? '*' + core + '*' : kind === 's' ? '~~' + core + '~~'
      : kind === 'code' ? ticks(core) : link(core, value);
    return lead + marked + trail;
  }
  function group(runs, k = 0) {
    if (k === KINDS.length) return runs.map(run => run.text).join('');
    let out = '';
    for (let a = 0; a < runs.length;) {
      let z = a + 1;
      while (z < runs.length && runs[z][KINDS[k]] === runs[a][KINDS[k]]) z++;
      const inner = group(runs.slice(a, z), k + 1), value = runs[a][KINDS[k]];
      out += value ? wrap(KINDS[k], value, inner) : inner;
      a = z;
    }
    return out;
  }
  // HTML white space: spaces, tabs and newlines are one space, and none at a line's ends; &nbsp; is an ordinary space;
  // zero-width characters go.
  function inline(list) {
    const runs = [];
    let space = true;
    for (const run of list) {
      let text = run.text.replace(/[​﻿]/g, '').replace(/[ \t\n\r\f]+/g, ' ');
      if (space) text = text.replace(/^ /, '');
      text = text.replace(/ /g, ' ');
      if (!text) continue;
      space = text.endsWith(' ');
      runs.push({...run, text});
    }
    return group(runs).trim();
  }

  // ---------------------------------------------------------------- the document → lines
  function render(root, spacers) {
    const lines = [], frames = [];  // frames: the line prefixes in force (a quote's '> ', a list item's marker then its indent)
    let runs = [], gap = 0;         // gap 2: the next line needs a blank line before it
    const want = n => { gap = Math.max(gap, n); };
    function push(text) {
      if (lines.length && gap === 2 && lines[lines.length - 1] !== '') lines.push('');
      lines.push((frames.map(f => f.used ? f.rest : f.first).join('') + text).trimEnd());
      for (const f of frames) f.used = true;
      gap = 0;
    }
    function blank() { if (lines.length && lines[lines.length - 1] !== '') lines.push(''); gap = 0; }
    function flush(force = false) {
      const text = inline(runs); runs = [];
      if (text) push(text); else if (force) blank();
    }
    function format(node, tag, fmt) {
      const f = {...fmt};
      if (tag === 'b' || tag === 'strong') f.b = true;
      if (tag === 'i' || tag === 'em') f.i = true;
      if (tag === 's' || tag === 'strike' || tag === 'del') f.s = true;
      if (tag === 'code' || tag === 'kbd' || tag === 'samp' || tag === 'tt') f.code = true;
      if (tag === 'a' && node.hasAttribute('href')) f.href = linkUrl(node.getAttribute('href'));
      const weight = styleOf(node, 'font-weight');
      if (/^(bold|bolder|normal|lighter|\d+)$/.test(weight || '')) f.b = weight === 'bold' || weight === 'bolder' || parseInt(weight, 10) >= 600;
      const slant = styleOf(node, 'font-style');
      if (/^(italic|oblique|normal)/.test(slant || '')) f.i = slant !== 'normal';
      if ((styleOf(node, 'text-decoration-line') || styleOf(node, 'text-decoration') || '').includes('line-through')) f.s = true;
      return f;
    }
    function walk(node, fmt) {
      if (node.nodeType === 3) { runs.push({text: node.data, b: fmt.b && !fmt.heading, i: fmt.i, s: fmt.s, href: fmt.href, code: fmt.code}); return; }
      if (node.nodeType !== 1) return;
      const tag = name(node);
      if (SKIP.has(tag) || styleOf(node, 'display') === 'none') return;
      const f = format(node, tag, fmt);
      if (tag === 'br') return flush(true);
      if (tag === 'img') { const alt = emojiAlt(node); if (alt) runs.push({text: alt, b: false, i: false, s: false, href: null, code: false}); return; }
      if (tag === 'hr') { flush(); want(2); push('---'); want(2); return; }
      if (tag === 'pre') return pre(node);
      if (tag === 'table') return table(node, f);
      if (tag === 'ul' || tag === 'ol') return list(node, tag, f);
      if (tag === 'li') { item(node, f, '-'); return; }  // an item outside any list
      if (BLOCKS.has(tag)) return block(node, tag, f);
      for (const child of node.childNodes) walk(child, f);
    }
    function block(node, tag, f) {
      const level = /^h([1-6])$/.exec(tag)?.[1], g = tag === 'p' || tag === 'blockquote' || level ? (spacers ? 1 : 2) : 1;
      flush(); want(g);
      const start = lines.length, frame = level ? {first: '#'.repeat(+level) + ' ', rest: '', used: false}
        : tag === 'blockquote' ? {first: '> ', rest: '> ', used: false} : null;
      if (frame) frames.push(frame);
      for (const child of node.childNodes) walk(child, level ? {...f, heading: true} : f);
      flush();
      if (frame) frames.pop();
      if (lines.length === start && isSpacer(node)) blank();
      want(g);
    }
    function list(node, tag, f) {
      const top = !frames.some(fr => fr.item);
      flush(); want(top ? (spacers ? 1 : 2) : 1);
      const first = parseInt(node.getAttribute('start'), 10);
      let n = Number.isFinite(first) ? first : 1;
      for (const child of node.childNodes) {
        const t = child.nodeType === 1 ? name(child) : '';
        if (t === 'li') {
          const value = parseInt(child.getAttribute('value'), 10);
          if (tag === 'ol' && Number.isFinite(value)) n = value;
          if (item(child, f, tag === 'ol' ? n + '.' : '-') && tag === 'ol') n++;
        } else if (t === 'ul' || t === 'ol') {
          // A list straight inside a list (Teams' editor nests this way): one level under the item before it.
          frames.push({first: INDENT, rest: INDENT, used: false, item: true});
          list(child, t, f);
          frames.pop();
        } else walk(child, f);
      }
      flush(); want(top ? 2 : 1);
    }
    // One item: its marker on its first line, its later lines and nested lists indented under it. An item with nothing
    // of its own (only a nested list, as some editors write a deeper level) shows no empty marker. Answers whether it showed one.
    function item(li, f, marker) {
      flush(); want(1);
      const own = ownContent(li), pad = INDENT.length > marker.length ? INDENT : ' '.repeat(marker.length + 1);
      frames.push({first: own ? marker + ' ' : pad, rest: pad, used: !own, item: true});
      for (const child of li.childNodes) walk(child, f);
      flush();
      frames.pop();
      want(1);
      return own;
    }
    function ownContent(node) {
      for (const child of node.childNodes) {
        if (child.nodeType === 3 && child.data.replace(/[​﻿]/g, '').trim()) return true;
        if (child.nodeType !== 1 || SKIP.has(name(child)) || /^(ul|ol)$/.test(name(child))) continue;
        if (name(child) === 'img' ? emojiAlt(child) : ownContent(child)) return true;
      }
      return false;
    }
    function pre(node) {
      flush(); want(2);
      const text = preText(node).replace(/\n$/, '');
      const lang = /(?:^|\s)lang(?:uage)?-([\w+#.-]+)/.exec((node.querySelector('code')?.className || '') + ' ' + node.className)?.[1] || '';
      const fence = '`'.repeat(Math.max(3, ...(text.match(/`+/g) || []).map(run => run.length + 1)));
      push(fence + lang);
      for (const line of text.split('\n')) push(line);
      push(fence); want(2);
    }
    function preText(node) {
      let text = '';
      for (const child of node.childNodes) {
        if (child.nodeType === 3) text += child.data;
        else if (child.nodeType === 1 && name(child) === 'br') text += '\n';
        else if (child.nodeType === 1 && !SKIP.has(name(child))) {
          if (BLOCKS.has(name(child)) && text && !text.endsWith('\n')) text += '\n';
          text += preText(child);
        }
      }
      return text.replace(/ /g, ' ');
    }
    // A table of two columns or more is a Markdown table (its first row the header, each cell one line); a layout table
    // of single cells is its contents.
    function table(node, f) {
      const rows = [...node.rows];
      if (rows.every(row => row.cells.length <= 1)) { for (const row of rows) for (const cell of row.cells) block(cell, 'div', f); return; }
      flush(); want(2);
      const cells = rows.map(row => [...row.cells].map(cell => render(cell, spacers).split('\n').map(s => s.trim()).filter(Boolean).join(' ').replace(/\|/g, '\\|')));
      const width = Math.max(...cells.map(row => row.length));
      const line = row => '| ' + Array.from({length: width}, (_, i) => row[i] || '').join(' | ') + ' |';
      cells.forEach((row, i) => { push(line(row)); if (i === 0) push('|' + ' --- |'.repeat(width)); });
      want(2);
    }
    walk(root, {b: false, i: false, s: false, href: null, code: false, heading: false});
    flush();
    return lines.join('\n').replace(/\n{3,}/g, '\n\n').replace(/^\n+|\n+$/g, '');
  }

  // @beacon[
  //   id=opc-pane@opcPasteMarkdown.htmlToMarkdown,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=📄 Paste MD's converter (the TypingMind widget's htmlToMarkdownText, sturdier): clipboard HTML (a CF_HTML header stripped, parsed inert by DOMParser, head/style/script skipped) → Markdown: - and 1. lists nested four spaces a level (also a list straight inside a list, as Teams writes it), **bold**, *italic* and ~~strike~~ from tags and inline font-weight or font-style, `code`, [text](url) (Safe Links unwrapped), # headings, > quotes, fenced pre, tables, emoji alt text. Teams-style empty paragraphs (&nbsp;, <br>) make paragraphs single lines with those as the blank lines; otherwise a blank line between paragraphs.,
  // ]
  function htmlToMarkdown(html) {
    const doc = new DOMParser().parseFromString(stripHeader(String(html || '')), 'text/html');
    const spacers = [...doc.body.querySelectorAll('p, div')].some(isSpacer);
    return render(doc.body, spacers);
  }

  // ---------------------------------------------------------------- the clipboard and the box
  async function readClipboard() {
    const clip = globalThis.navigator?.clipboard;
    if (typeof clip?.read === 'function') {
      let html = '', text = '';
      for (const item of await clip.read()) {
        if (!html && item.types.includes('text/html')) html = await (await item.getType('text/html')).text();
        if (!text && item.types.includes('text/plain')) text = await (await item.getType('text/plain')).text();
      }
      return {html, text};
    }
    if (typeof clip?.readText === 'function') return {html: '', text: await clip.readText()};
    throw new Error('this browser gives the page no clipboard access');
  }
  const letters = text => (text.match(/[\p{L}\p{N}]/gu) || []).length;
  // The last clipboard read and what it became, in memory only: a copy that pastes oddly can be kept as a test fixture
  // from DevTools (copy(opcPasteMarkdown.last().html)).
  let last = null;
  // What to paste: the formatted copy as Markdown, else the plain text. A safety net: Markdown that lost half the plain
  // text's letters (an unusual source the converter misreads) pastes the plain text instead, and says so.
  function choose({html = '', text = ''} = {}) {
    const plain = String(text || '').replace(/\r\n?/g, '\n');
    if (html) {
      const markdown = htmlToMarkdown(html);
      if (markdown && (letters(markdown) >= letters(plain) / 2 || !plain.trim())) return {text: markdown, formatted: true};
      if (plain.trim()) return {text: plain, formatted: false, why: 'the formatted copy lost words, so the plain text'};
    }
    return {text: plain, formatted: false, why: 'no formatting on the clipboard'};
  }
  // The box's ordinary input at [start, end): undoable, and the page's input handling runs as for typing.
  function insert(box, start, end, text) {
    const value = box.value, a = Math.min(start, value.length), z = Math.min(Math.max(end, a), value.length);
    const expected = value.slice(0, a) + text + value.slice(z);
    box.focus(); box.setSelectionRange(a, z);
    let typed = false;
    try { typed = document.execCommand('insertText', false, text); } catch (_) {}
    if (!typed || box.value !== expected) { box.value = expected; box.dispatchEvent(new Event('input', {bubbles: true})); }
    box.setSelectionRange(a + text.length, a + text.length);
  }

  // @beacon[
  //   id=opc-pane@opcPasteMarkdown.paste,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=📄 Paste MD (the desktop ⋯ menu under the dictation box): starts the clipboard read inside the click, prefers text/html converted by htmlToMarkdown (plain text when there is none, or when the conversion lost half the words), and inserts it at the box's selection (replacing it; the range read when the click began, unless the box changed meanwhile) as ordinary undoable input, caret after it; status says what pasted or why nothing did.,
  // ]
  async function paste(box, {status = () => {}} = {}) {
    if (!box) return false;
    const before = {value: box.value, start: box.selectionStart ?? box.value.length, end: box.selectionEnd ?? box.value.length};
    let got;
    try { got = await readClipboard(); }  // the read starts here, inside the click, before any other await
    catch (e) {
      status('📄 Paste MD: the clipboard could not be read (' + (e?.message || e) + '). Allow clipboard access for this page ' +
        '(the icon at the left of the address bar), or paste plain text with Ctrl+V.', 'err');
      return false;
    }
    let chosen;
    try { chosen = choose(got); last = {...got, markdown: chosen.text}; } catch (e) { status('📄 Paste MD: the formatting could not be read (' + (e?.message || e) + '); nothing pasted', 'err'); return false; }
    if (!chosen.text.trim()) { status('📄 Paste MD: the clipboard holds no text', 'err'); return false; }
    const same = box.value === before.value;
    insert(box, same ? before.start : box.selectionStart, same ? before.end : box.selectionEnd, chosen.text);
    const lines = chosen.text.split('\n').length;
    status(chosen.formatted ? '📄 Pasted as Markdown · ' + lines + (lines === 1 ? ' line' : ' lines')
      : '📄 Pasted as plain text (' + chosen.why + ')', chosen.formatted ? 'ok' : 'info');
    return true;
  }

  return {paste, htmlToMarkdown, choose, linkUrl, last: () => last};
})();
