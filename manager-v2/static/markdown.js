/* Lean, XSS-safe GFM Markdown renderer for Manager App v2 (zero external dependencies). */
(() => {
  'use strict';

  function esc(s) {
    return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function safeUrl(raw) {
    const u = String(raw || '').trim();
    if (/^(https?:|mailto:|\/|#)/i.test(u)) return esc(u);
    return '';
  }

  function inlineMd(raw) {
    const codeSpans = [];
    let s = String(raw || '').replace(/`([^`\n]+)`/g, (_, body) => {
      const idx = codeSpans.length;
      codeSpans.push('<code>' + esc(body) + '</code>');
      return `\u0000CODE${idx}\u0000`;
    });
    s = esc(s);
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, label, url) => {
      const href = safeUrl(url);
      return href ? `<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>` : label;
    });
    s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
    s = s.replace(/(^|[^\w])\*([^*\n]+)\*(?!\w)/g, '$1<em>$2</em>');
    s = s.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeSpans[Number(idx)] || '');
    return s;
  }

  function isTableSep(line) {
    return /^\s*\|?(\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/.test(line);
  }

  function splitTableRow(line) {
    return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
  }

  // @beacon[
  //   id=opc-v2@renderMarkdown,
  //   slice_labels=opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Renders escaped GFM Markdown (headings, fenced code blocks, lists, blockquotes, horizontal rules, inline emphasis/links, and scrollable tables with GOTCHA #20 cell floors) into sanitized HTML strings.,
  // ]
  function renderMarkdown(src) {
    const lines = String(src || '').replace(/\r\n/g, '\n').split('\n');
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }

      // Fenced code block
      const fence = /^(`{3,}|~{3,})\s*([^\s`]*)\s*$/.exec(line);
      if (fence) {
        const mark = fence[1][0], minLen = fence[1].length, lang = esc(fence[2] || '');
        const body = [];
        i++;
        while (i < lines.length && !(lines[i].trim().startsWith(mark.repeat(minLen)) && lines[i].trim().replace(new RegExp(mark, 'g'), '') === '')) {
          body.push(lines[i]);
          i++;
        }
        if (i < lines.length) i++;
        out.push(`<pre class="v2-code"${lang ? ` data-lang="${lang}"` : ''}><code>${esc(body.join('\n'))}</code></pre>`);
        continue;
      }

      // Heading
      const head = /^(#{1,6})\s+(.+)$/.exec(line);
      if (head) {
        const lvl = head[1].length;
        out.push(`<h${lvl}>${inlineMd(head[2].trim())}</h${lvl}>`);
        i++;
        continue;
      }

      // Horizontal rule
      if (/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
        out.push('<hr>');
        i++;
        continue;
      }

      // GFM Table
      if (line.includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        const headers = splitTableRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
          rows.push(splitTableRow(lines[i]));
          i++;
        }
        const thead = '<thead><tr>' + headers.map(h => `<th>${inlineMd(h)}</th>`).join('') + '</tr></thead>';
        const tbody = '<tbody>' + rows.map(r => '<tr>' + headers.map((_, ci) => `<td>${inlineMd(r[ci] || '')}</td>`).join('') + '</tr>').join('') + '</tbody>';
        out.push(`<div class="v2-table-wrap"><table class="v2-table">${thead}${tbody}</table></div>`);
        continue;
      }

      // Blockquote
      if (/^\s*>\s?/.test(line)) {
        const bq = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          bq.push(lines[i].replace(/^\s*>\s?/, ''));
          i++;
        }
        out.push(`<blockquote>${renderMarkdown(bq.join('\n'))}</blockquote>`);
        continue;
      }

      // Unordered / ordered list
      if (/^\s*[-*+]\s+/.test(line) || /^\s*\d+\.\s+/.test(line)) {
        const ordered = /^\s*\d+\.\s+/.test(line);
        const tag = ordered ? 'ol' : 'ul';
        const items = [];
        const pat = ordered ? /^\s*\d+\.\s+(.*)$/ : /^\s*[-*+]\s+(.*)$/;
        while (i < lines.length && pat.test(lines[i])) {
          items.push(`<li>${inlineMd(pat.exec(lines[i])[1])}</li>`);
          i++;
        }
        out.push(`<${tag}>${items.join('')}</${tag}>`);
        continue;
      }

      // Paragraph
      const para = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^(`{3,}|~{3,})/.test(lines[i]) &&
        !/^#{1,6}\s+/.test(lines[i]) &&
        !/^\s*>\s?/.test(lines[i]) &&
        !/^\s*[-*+]\s+/.test(lines[i]) &&
        !/^\s*\d+\.\s+/.test(lines[i]) &&
        !(lines[i].includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1]))
      ) {
        para.push(inlineMd(lines[i]));
        i++;
      }
      out.push(`<p>${para.join('<br>')}</p>`);
    }
    return out.join('');
  }

  globalThis.v2RenderMarkdown = renderMarkdown;
})();
