/* Display only. Stored prose, Refine context and inspector snapshots stay exact. */
(() => {
  'use strict';
  const escape = value => value.replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let parser, noteParser;  // messages: GFM as written; notes (breaks): dictated lines kept as lines
  const tags = ['p','br','h1','h2','h3','h4','h5','h6','strong','em','del','ul','ol','li',
    'blockquote','pre','code','hr','table','thead','tbody','tr','th','td','a'];

  // Game boards: a fenced block whose language names a renderer below is drawn as
  // a static board, built after sanitization from DOM nodes and text only (never
  // markup). A renderer returns null for a block it cannot read, which then stays
  // the ordinary code block. Another game is one more entry (e.g. sgf for Go).
  const boards = {fen: chessBoard};
  const glyphs = {k:'♚', q:'♛', r:'♜', b:'♝', n:'♞', p:'♟'};
  const boardCss = `
.opc-chess{margin:.5em 0;width:min(100%,22rem)}
.opc-chess-grid{display:grid;grid-template:repeat(8,minmax(0,1fr))/repeat(8,minmax(0,1fr));aspect-ratio:1;border:1px solid #6b5641;border-radius:3px;overflow:hidden;container-type:inline-size;-webkit-user-select:none;user-select:none}
.opc-chess-grid>span{position:relative;display:flex;align-items:center;justify-content:center;min-width:0;min-height:0;overflow:hidden;font:28px/1 "Segoe UI Symbol","Apple Symbols","DejaVu Sans",sans-serif;font-size:10cqw}
.opc-chess .lt{background:#f0d9b5}.opc-chess .dk{background:#b58863}
.opc-chess .lt.last{background:#cdd26a}.opc-chess .dk.last{background:#aaa23a}
.opc-chess .pw{color:#fff;text-shadow:1px 0 #000,-1px 0 #000,0 1px #000,0 -1px #000}
.opc-chess .pb{color:#111;text-shadow:0 0 1px rgba(255,255,255,.5)}
.opc-chess i{position:absolute;font:600 9px/1 system-ui,sans-serif;font-size:2.5cqw;font-style:normal;text-shadow:none}
.opc-chess i.rk{top:2px;left:2px}.opc-chess i.fl{right:2px;bottom:2px}
.opc-chess .lt i{color:#b58863}.opc-chess .dk i{color:#f0d9b5}
.opc-chess figcaption{margin-top:4px;font-size:.85em;opacity:.75}`;
  const styled = new WeakSet();

  // @beacon[
  //   id=opc-pane@chessBoard,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A ```fen block (one FEN line, optional second line the last move as e7e5) drawn as a static 8x8 board with Unicode pieces, White at the bottom; null for anything else.,
  // ]
  function chessBoard(text, doc) {
    const lines = text.trim().split(/\s*\n\s*/);
    const [placement, side] = lines[0].split(/\s+/), ranks = placement.split('/');
    const last = lines[1] && /^([a-h][1-8])([a-h][1-8])[qrbn]?$/i.exec(lines[1]);
    if (lines.length > 2 || ranks.length !== 8 || (lines[1] && !last) || (side && !/^[wb]$/.test(side))) return null;
    const cells = [];
    for (const rank of ranks) {
      const row = [];
      for (const c of rank) {
        if (/[1-8]/.test(c)) row.push(...Array(+c).fill(''));
        else if (/[kqrbnp]/i.test(c)) row.push(c);
        else return null;
      }
      if (row.length !== 8) return null;
      cells.push(...row);
    }
    const lit = last ? [last[1].toLowerCase(), last[2].toLowerCase()] : [];
    const make = (tag, cls, content) => {
      const el = doc.createElement(tag);
      if (cls) el.className = cls;
      if (content) el.textContent = content;
      return el;
    };
    const figure = make('figure', 'opc-board opc-chess'), grid = make('div', 'opc-chess-grid');
    const toMove = side === 'w' ? 'White to move' : side === 'b' ? 'Black to move' : '';
    figure.setAttribute('role', 'img');
    figure.setAttribute('aria-label', `Chess position${toMove ? ', ' + toMove : ''}: ${lines[0]}`);
    figure.title = lines[0];
    cells.forEach((piece, i) => {
      const file = i % 8, row = Math.floor(i / 8), square = 'abcdefgh'[file] + (8 - row);
      const cell = make('span', ((file + row) % 2 ? 'dk' : 'lt') + (lit.includes(square) ? ' last' : ''));
      // U+FE0E keeps iOS from drawing the pawn as an emoji.
      if (piece) cell.append(make('b', piece === piece.toUpperCase() ? 'pw' : 'pb', glyphs[piece.toLowerCase()] + '︎'));
      if (file === 0) cell.append(make('i', 'rk', String(8 - row)));
      if (row === 7) cell.append(make('i', 'fl', 'abcdefgh'[file]));
      grid.append(cell);
    });
    figure.append(grid);
    const caption = [toMove, last ? `last move ${lit[0]}–${lit[1]}` : ''].filter(Boolean).join(' · ');
    if (caption) figure.append(make('figcaption', '', caption));
    if (!styled.has(doc)) {
      (doc.head || doc.documentElement).append(make('style', '', boardCss));
      styled.add(doc);
    }
    return figure;
  }

  // @beacon[
  //   id=opc-pane@drawBoards,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Swaps each sanitized fenced block whose language is a key of the boards map (fen today; sgf for Go would be one more renderer) for its board; unreadable blocks stay code.,
  // ]
  function drawBoards(fragment, doc) {
    for (const code of fragment.querySelectorAll('pre > code[class^="language-"]')) {
      const draw = Object.hasOwn(boards, code.className.slice(9)) && boards[code.className.slice(9)];
      const board = draw && draw(code.textContent, doc);
      if (board) code.parentNode.replaceWith(board);
    }
  }
  const deskStyled = new WeakSet();
  // @beacon[
  //   id=opc-conversation@deskMessageEntries,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=Reads one compact identity per Desk stamp using the record parser's numeric id suffix grammar; a numeric Attention header adds its integer without changing older entry shapes. Recognizes older Desk-only notices but not Inbox messages or incidental ids; the full labels are read fresh per render. Stored text and model input stay exact.,
  // ]
  function deskMessageEntries(source) {
    if (typeof source !== 'string') return [];
    const entries = [], seen = new Set();
    const add = (id, body, fallback = {}) => {
      if (seen.has(id)) return;
      seen.add(id);
      const field = name => new RegExp('^' + name + ': ([^\\r\\n]*)', 'm').exec(body)?.[1]?.trim() || '';
      const entry = {id, title:field('Title'), program:field('Program'), outcome:field('Outcome') || fallback.outcome || '',
        state:field('State') || fallback.state || '', legacy:!field('Title')};
      const attention = /^(\d+)/.exec(field('Attention'));
      if (attention) entry.attention = Number(attention[1]);
      entries.push(entry);
    };
    const stamps = /\[desk:(DR-\d{8}-\d+)\]([\s\S]*?)(?:\[\/desk:\1\]|(?=\[desk:DR-\d{8}-\d+\])|$)/g;
    for (const match of source.matchAll(stamps)) {
      const outcome = /Passed up to the Manager/.test(match[2]) ? 'to-manager' :
        /Decided by the Desk/.test(match[2]) ? 'decided' : /Going ahead/.test(match[2]) ? 'going-ahead' : '';
      add(match[1], match[2], {outcome});
    }
    // Before stamped batch notices, these rows had only an id, program and question.
    // Match their own sender / batch envelope, not DR ids quoted by Dan or an Inbox urgent copy.
    if (!entries.length && /^\s*Desk-\d+ writes:/.test(source) && /🃏 From Desk-\d+, batch B\d+/.test(source)) {
      let outcome = '';
      for (const line of source.split('\n')) {
        if (/^For Dan to decide/.test(line)) outcome = 'to-dan';
        if (/^Done by the Desk; Dan should see/.test(line)) outcome = '';
        const row = /^· (DR-\d{8}-\d+) · (\[ap:[A-Za-z0-9]+\]|none)\s/.exec(line);
        if (row) add(row[1], '', {outcome, state:outcome === 'to-dan' ? 'active' : ''});
      }
    }
    return entries;
  }
  // The Desk's own rulings list, read fresh for this render: no page-wide copy outlives a render, so a ruling
  // settled since the last paint is never shown as it was. A reply that is not a rulings list is an error with the
  // server's own words, never an empty list.
  function readDeskLabels(win) {
    if (!win || typeof win.fetch !== 'function') return Promise.reject(new Error('this page has no fetch to read the Desk history'));
    return win.fetch('/api/desk/history?since=all', {cache: 'no-store', headers: {Accept: 'application/json'}})
      .then(response => response.text().then(text => {
        let data = null;
        try { data = text ? JSON.parse(text) : null; } catch (_) { data = null; }
        if (!response.ok) throw new Error((data && (data.error || data.message)) || 'HTTP ' + response.status);
        if (!data || data.ok !== true || !Array.isArray(data.rulings))
          throw new Error((data && data.error) || 'the Desk history reply carried no rulings list');
        return new Map(data.rulings.map(ruling => [ruling.id, ruling]));
      }));
  }
  // @beacon[
  //   id=opc-conversation@renderDeskMessage,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=The display-only Desk painter for desktop and phone: sender then compact ruling rows with a title clamped to three whole-word lines and its full tooltip. Only high-attention information gets the orange ring; a current integer record overrides the stamp and can clear it. The full labels come from one fresh history read taken for this render, and a failed read is said in place beside the ruling rows (the ids still open in View); delayed labels wait while selected. Copy and model input stay exact.,
  // ]
  function renderDeskMessage(node, source, entries) {
    const doc = node.ownerDocument, win = doc.defaultView || globalThis;
    const el = (tag, cls, text) => {const n = doc.createElement(tag); n.className = cls; if (text) n.textContent = text; return n;};
    if (!deskStyled.has(doc)) {
      const style = el('style', '');
      style.textContent = `
.opc-desk-sender{font-size:.85em;opacity:.8;margin-bottom:.3em;white-space:normal}
.opc-desk-entry{display:grid;grid-template-columns:auto minmax(0,1fr) auto auto;align-items:baseline;gap:.45em;min-width:0;line-height:1.6}
.opc-desk-title{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;line-clamp:3;overflow:hidden;text-overflow:ellipsis;white-space:normal;overflow-wrap:normal;word-break:normal;min-width:0}
.opc-desk-nature[data-attention="high"]{outline:2px solid #ff9f1a;outline-offset:1px;border-radius:50%}
.opc-desk-program{font-size:.8em;white-space:nowrap}
.opc-desk-view{font:inherit;white-space:nowrap;text-decoration:underline;cursor:pointer}
.opc-desk-cut{font-size:.85em;white-space:normal;margin-top:.4em}`;
      (doc.head || doc.documentElement).append(style); deskStyled.add(doc);
    }
    const sender = /\bDesk-\d+\b/.exec(source)?.[0] || 'The Desk', batch = /\bbatch (B\d+)\b/.exec(source)?.[1];
    const parts = [el('div','opc-desk-sender',sender + (batch ? ' · batch ' + batch : '') + ' · not Dan')], rows = [];
    for (const entry of entries) {
      const line = el('div','opc-desk-entry'), mark = el('span','opc-desk-nature'), title = el('span','opc-desk-title'),
        program = el('span','opc-desk-program'), link = el('a','opc-desk-view','View ↗');
      line.dataset.ruling = entry.id; link.href = '/glimpse.html?handle=' + encodeURIComponent(entry.id);
      link.setAttribute('aria-label','Open ' + entry.id + ' in View');
      link.addEventListener('click',event => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
        if (doc.getSelection?.()?.isCollapsed === false) {event.preventDefault(); return;}
        const links = win.opcHandleLinks;
        if (links?.openInView) {event.preventDefault(); event.stopPropagation(); links.openInView(entry.id,{node:link.firstChild});}
        else if (typeof win.opcOpenInView === 'function') {event.preventDefault(); event.stopPropagation(); win.opcOpenInView(entry.id,{node:link});}
      });
      const label = record => {
        const outcome = record?.outcome || entry.outcome, state = record?.state || entry.state;
        const hand = outcome === 'to-dan' && state === 'active';
        mark.textContent = hand ? '✋' : 'ℹ️';
        mark.title = hand ? 'For Dan to decide' : 'Information from the Desk';
        const attention = Number.isInteger(record?.attention) ? record.attention : entry.attention;
        if (!hand && attention === 3) {
          mark.dataset.attention = 'high';
          mark.title = 'Information from the Desk: worth your attention; no decision needed';
        } else delete mark.dataset.attention;
        title.textContent = record?.title || entry.title || entry.id; title.title = title.textContent;
        program.textContent = record?.item?.program || entry.program || 'no program';
        link.title = 'Open ' + entry.id + ' · ' + title.textContent + ' in View';
      };
      label(null); line.append(mark,title,program,link); parts.push(line); rows.push({entry,label});
    }
    for (const line of source.split('\n').filter(line => /✂️|^Cut at [\d,]+ characters/.test(line))) parts.push(el('div','opc-desk-cut',line));
    node.replaceChildren(...parts);
    if (entries.some(entry => entry.legacy || entry.outcome === 'to-dan')) void readDeskLabels(win).then(records => {
      if (node._messageSource !== source || node.dataset.rendering !== 'desk') return;
      const update = () => {
        if (node._messageSource !== source || node.dataset.rendering !== 'desk') {doc.removeEventListener('selectionchange',update); return;}
        const selection = doc.getSelection?.();
        if (selection && !selection.isCollapsed && (node.contains(selection.anchorNode) || node.contains(selection.focusNode))) {
          doc.addEventListener('selectionchange',update); return;
        }
        doc.removeEventListener('selectionchange',update);
        for (const {entry,label} of rows) if (entry.legacy || entry.outcome === 'to-dan') label(records.get(entry.id));
      };
      update();
    }, error => {
      // Said beside the ruling rows it belongs to, never swallowed: the ids still open in View; only the labels are missing.
      if (node._messageSource !== source || node.dataset.rendering !== 'desk') return;
      node.append(el('div','opc-desk-cut','History labels unavailable: ' + (error?.message || String(error)) + ' · each ruling id still opens in View'));
    });
  }
  // @beacon[
  //   id=opc-pane@renderMessageMarkdown,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Renders final prose and notes through local GFM with escaped HTML sanitized links and game boards; the conversation-only desk option paints stamped Desk rulings as compact View links, retaining exact source and Copy. Note displays hide only their reserved checksum header while retaining the exact source for identity and copying.,
  // ]
  function render(node, source, markdown, options = {}) {
    const available = globalThis.marked?.Marked && globalThis.DOMPurify?.isSupported;
    const desk = options?.desk === true ? deskMessageEntries(source) : [];
    const mode = desk.length ? 'desk' : markdown && available ? 'markdown' : 'text', breaks = options?.breaks === true;
    if (node._messageSource === source && node.dataset.rendering === mode && !!node._messageBreaks === breaks) return;
    node._messageBreaks = breaks;
    // This one reserved note envelope is metadata, not source HTML to render.
    // Keep the original source for cache identity and the caller's exact Copy.
    const visible = breaks ? String(source ?? '').replace(/^<!-- app-note-parts:v1 sha256=[a-f0-9]{64} -->\n/, '') : source;
    if (mode === 'desk') renderDeskMessage(node,source,desk);
    else if (mode === 'markdown') {
      try {
        const make = lineBreaks => new marked.Marked({gfm:true, breaks:lineBreaks, async:false, renderer:{
          // Never let source HTML become markup, even before sanitization.
          html: token => escape(token.text),
          // No remote image loading/tracking from a conversation.
          image: token => escape(token.text || '')
        }});
        const chosen = breaks ? (noteParser ||= make(true)) : (parser ||= make(false));
        const fragment = DOMPurify.sanitize(chosen.parse(visible), {
          ALLOWED_TAGS:tags, ALLOWED_ATTR:['href','title','start','align','class'],
          ALLOW_DATA_ATTR:false, ALLOW_ARIA_ATTR:false, RETURN_DOM_FRAGMENT:true
        });
        for (const link of fragment.querySelectorAll('a')) {
          const href = link.getAttribute('href');
          let safe = false;
          try {
            const url = new URL(href, node.ownerDocument.baseURI);
            safe = href !== null && ['http:','https:','mailto:'].includes(url.protocol);
          } catch (_) { /* malformed destinations become ordinary text */ }
          if (safe) { link.setAttribute('target','_blank'); link.setAttribute('rel','noopener noreferrer'); }
          else link.removeAttribute('href');
        }
        drawBoards(fragment, node.ownerDocument);
        node.replaceChildren(fragment);
      } catch (_) {
        // A library/load failure cannot lose a message or insert unsanitized HTML.
        node.textContent = visible;
        node.dataset.rendering = 'text';
        node.title = 'Markdown unavailable; complete source text shown.';
        node._messageSource = source;
        return;
      }
    } else node.textContent = visible;
    node.dataset.rendering = mode;
    node.title = markdown && !available ? 'Markdown unavailable; complete source text shown.' : '';
    node._messageSource = source;
  }
  globalThis.opcMessageMarkdown = Object.freeze({render,deskMessageEntries});
})();
