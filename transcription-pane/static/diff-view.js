'use strict';
(() => {
  const INITIAL_LINES = 2000, BATCH_LINES = 500;
  function effectiveLayout(layout, width) {
    return layout === 'auto' ? (width >= 900 ? 'split' : 'inline') : layout;
  }
  function lineModel(hunk) {
    let old = hunk.oldStart, next = hunk.newStart;
    return hunk.lines.map(raw => {
      const kind = raw[0], marker = kind === '\\';
      return {kind, text: marker ? raw : raw.slice(1),
        old: kind === ' ' || kind === '-' ? old++ : null,
        next: kind === ' ' || kind === '+' ? next++ : null};
    });
  }
  // Pair adjacent change runs by position, never by invented context or numbers.
  function pairLines(lines) {
    const rows = [];
    for (let i = 0; i < lines.length;) {
      const line = lines[i];
      if (line.kind === ' ' || line.kind === '\\') {
        rows.push({left: line, right: line.kind === ' ' ? line : null, count: 1}); i++; continue;
      }
      const removed = [], added = [];
      while (i < lines.length && lines[i].kind === '-') removed.push(lines[i++]);
      while (i < lines.length && lines[i].kind === '+') added.push(lines[i++]);
      for (let j = 0; j < Math.max(removed.length, added.length); j++)
        rows.push({left: removed[j] || null, right: added[j] || null, count: Number(!!removed[j]) + Number(!!added[j])});
    }
    return rows;
  }
  function languageForPath(path, highlighter) {
    const base = String(path).split(/[\\/]/).pop().toLowerCase();
    const ext = base.split('.').pop();
    const aliases = {js:'javascript',jsx:'javascript',mjs:'javascript',cjs:'javascript',ts:'typescript',tsx:'typescript',
      py:'python',pyw:'python',rb:'ruby',rs:'rust',sh:'bash',zsh:'bash',h:'c',hpp:'cpp',cc:'cpp',cs:'csharp',
      yml:'yaml',md:'markdown',htm:'xml',html:'xml',svg:'xml',vue:'xml',svelte:'xml',kt:'kotlin',kts:'kotlin',
      dockerfile:'dockerfile',makefile:'makefile'};
    const language = aliases[ext] || ext;
    return highlighter?.getLanguage(language) ? language : null;
  }
  // Walk highlight.js's pinned token tree, carrying scopes across physical newlines.
  // Code itself is always ordinary textContent; no HTML parser or second lexer.
  function highlightSide(texts, language, highlighter) {
    const plain = () => texts.map(text => [{text, classes: ''}]);
    if (!texts.length || !language || !highlighter) return {lines: plain(), colored: false};
    try {
      const result = highlighter.highlight(texts.join('\n'), {language, ignoreIllegals: true});
      const root = result._emitter.rootNode, lines = [[]];
      function walk(node, classes) {
        if (typeof node === 'string') {
          const parts = node.split('\n');
          parts.forEach((text, index) => {
            if (index) lines.push([]);
            if (text) lines[lines.length - 1].push({text, classes});
          });
        } else {
          const scope = node.scope?.split('.').map((part, index) => index ? part + '_'.repeat(index) : 'hljs-' + part).join(' ');
          for (const child of node.children) walk(child, [classes, scope].filter(Boolean).join(' '));
        }
      }
      walk(root, '');
      return {lines, colored: true};
    } catch (_) { return {lines: plain(), colored: false}; }
  }
  globalThis.opcDiffView = Object.freeze({effectiveLayout, lineModel, pairLines, languageForPath, highlightSide,
    INITIAL_LINES, BATCH_LINES});
})();
