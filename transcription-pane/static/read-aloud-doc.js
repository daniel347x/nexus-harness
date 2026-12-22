/* Read Aloud's document foundation. Loaded by m.html and sessions.html (not index.html or glimpse.html); no DOM, player or shell ownership lives here.
 * section(text) is synchronous. prepare({identity, text}) adds content-addressed keys and a device cache,
 * then returns without waiting for its .titled promise. Only titles/covers change when that promise settles.
 * Offsets, hashes and section text all use LF-normalized Markdown. Identity is the caller's stable document
 * identity (not its content hash). See README's Read Aloud API for the public shape and oversize exception.
 */
(() => {
  'use strict';
  const g = globalThis;
  const SECTION_MAX = 48000, DOC_ONE = 24000;
  const CACHE = 'pane_read_aloud_doc_v1:', VERSION = 1;
  const HEADING = /^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$/;
  const FENCE = /^( *)(`{3,}|~{3,})(.*)$/;
  const LIST = /^( {0,3})(?:[-*+]|\d{1,9}[.)])[ \t]+/;
  const RULE = /^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$/;
  const TABLE_SEP = /^ {0,3}\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)+\|?[ \t]*$/;
  const titleFlights = new Map();

  const canonical = text => String(text ?? '').replace(/\r\n?/g, '\n');
  const targetSize = n => Math.max(16000, Math.min(40000, Math.sqrt(n * 4000)));
  const closes = (line, mark) => {
    const m = FENCE.exec(line);
    return m && m[2][0] === mark[0] && m[2].length >= mark.length && !m[3].trim();
  };
  const fenceAt = line => { const m = FENCE.exec(line); return m && m[1].length <= 3 ? m[2] : null; };

  // Every unit is an exact slice; blank-line gaps stay in the section preceding the next unit.
  function units(text) {
    const lines = text.split('\n'), at = [], out = [];
    let pos = 0;
    for (const line of lines) { at.push(pos); pos += line.length + 1; }
    const add = (kind, level, i, j) => {
      const start = at[i], end = j < lines.length ? at[j] : text.length;
      out.push({ kind, level, start, end, text: text.slice(start, end) });
    };
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      const first = i, head = HEADING.exec(line), fence = fenceAt(line), list = LIST.exec(line);
      if (fence) {
        i++;
        while (i < lines.length && !closes(lines[i], fence)) i++;
        if (i < lines.length) i++;
        add('code', 0, first, i);
      } else if (head) {
        add('heading', head[1].length, i, ++i);
      } else if (!RULE.test(line) && i + 1 < lines.length && /^ {0,3}(?:=+|-+)[ \t]*$/.test(lines[i + 1])) {
        i += 2;
        add('heading', lines[first + 1].trim()[0] === '=' ? 1 : 2, first, i);
      } else if (RULE.test(line)) {
        add('rule', 0, i, ++i);
      } else if (/^ {0,3}\|/.test(line) || (i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]))) {
        i++;
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) i++;
        add('table', 0, first, i);
      } else if (list) {
        const indent = list[1].length;
        let innerFence = fenceAt(line.slice(list[0].length)), blank = false;
        i++;
        while (i < lines.length) {
          const next = lines[i], mark = FENCE.exec(next), nextList = LIST.exec(next);
          if (innerFence) {
            if (closes(next, innerFence)) innerFence = null;
          } else {
            if (nextList && nextList[1].length <= indent) break;
            const spaces = next.match(/^ */)[0].length;
            if (next.trim() && spaces <= indent && (blank || HEADING.test(next) || RULE.test(next) || fenceAt(next))) break;
            if (mark && mark[1].length > indent) innerFence = mark[2];
          }
          blank = !next.trim();
          i++;
        }
        add('item', 0, first, i);
      } else {
        i++;
        while (i < lines.length && lines[i].trim() && !HEADING.test(lines[i]) && !fenceAt(lines[i]) &&
               !LIST.test(lines[i]) && !RULE.test(lines[i]) && !/^ {0,3}\|/.test(lines[i]) &&
               !(i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]))) i++;
        add('para', 0, first, i);
      }
    }
    return out;
  }

  function headingText(unit) {
    const first = unit.text.split('\n', 1)[0];
    return HEADING.exec(first)?.[2] || first;
  }

  function cleanTitle(text, width = 70) {
    let s = text.replace(/\[ap:[A-Za-z0-9]+\]/g, '').replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
      .replace(/\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b/gi, '')
      .replace(/\[?\b[0-9a-f]{8,}\b\]?/gi, '').replace(/(^|\s)#[\p{L}\p{N}_-]+/gu, '$1')
      .replace(/[0-9#*]\ufe0f?\u20e3|\p{Extended_Pictographic}|\p{Regional_Indicator}|\p{Emoji_Modifier}|[\u200d\ufe0f\u20e3]/gu, '')
      .replace(/<[^>]*>/g, '').replace(/[*`_~#\[\]]/g, '').replace(/\s+/g, ' ').trim().replace(/^[ ·:—–-]+|[ ·:—–-]+$/g, '');
    if (s.length > width) {
      s = s.slice(0, width - 1).replace(/\s+\S*$/, '').trimEnd() + '…';
    }
    return s || '(untitled)';
  }

  function firstSentence(text) {
    const end = /[.!?…]['"”’)\]]*(?:\s|$)/.exec(text);
    return end ? text.slice(0, end.index + end[0].trimEnd().length) : text;
  }

  function titleOf(blocks, i, j, chain) {
    const first = blocks[i];
    const opening = first.text.replace(/^\s*(?:>\s*)*(?:(?:[-*+]|\d{1,9}[.)])\s+)?/, '');
    const bold = opening.match(/^(?:\*\*|__)(.+?)(?:\*\*|__)/)?.[1];
    // A continuation is named for its active heading, not a later heading that happens to be in this section.
    if (first.kind !== 'heading' && chain.length) {
      // Leave room for the distinguishing lead-in/continued marker even under a long source heading.
      return bold ? `${cleanTitle(chain.at(-1), 35)} · ${cleanTitle(bold, 30)}` : `${cleanTitle(chain.at(-1), 58)} (continued)`;
    }
    const inside = blocks.slice(i, j).filter(u => u.kind === 'heading');
    if (inside.length) {
      const level = Math.min(...inside.map(u => u.level));
      return cleanTitle(headingText(inside.find(u => u.level === level)));
    }
    return cleanTitle(bold || firstSentence(opening.trim()));
  }

  // Only oversized prose gains internal cut points. Like today's cutAt, a structured unit containing a
  // fence/table/quote remains whole, including a fence opened on the list item's own first line.
  function sentenceUnits(block) {
    if (block.end - block.start <= SECTION_MAX || block.kind === 'code' || block.kind === 'table') return [block];
    if (block.text.split('\n').some(raw => {
      const line = raw.replace(/^ *(?:[-*+]|\d{1,9}[.)])[ \t]+/, '').trimStart();
      return FENCE.test(line) || /^[|>]/.test(line) || TABLE_SEP.test(line);
    })) return [block];
    const out = [];
    let start = 0, lineStart = 0, nextLine = block.text.indexOf('\n');
    for (const m of block.text.matchAll(/[.!?…]['"”’)\]]*\s+/g)) {
      const cut = m.index + m[0].length;
      const before = block.text.slice(Math.max(0, m.index - 12), m.index + 1);
      if (/(?:^|\s)(?:e\.g|i\.e|vs|etc|cf|Mr|Mrs|Ms|Dr|St|No)\.$/i.test(before)) continue;
      const end = m.index + m[0].trimEnd().length;
      while (nextLine >= 0 && nextLine < end) { lineStart = nextLine + 1; nextLine = block.text.indexOf('\n', lineStart); }
      const lastLine = block.text.slice(lineStart, end);
      if (HEADING.test(lastLine) || lastLine.endsWith(':')) continue;
      out.push({ ...block, kind: start ? 'para' : block.kind, start: block.start + start,
                 end: block.start + cut, text: block.text.slice(start, cut) });
      start = cut;
    }
    if (start < block.text.length) out.push({ ...block, kind: start ? 'para' : block.kind,
      start: block.start + start, text: block.text.slice(start) });
    return out.length ? out : [block];
  }

  const boundaryCost = u => u.kind === 'heading' ? [0, 0, 0.3, 1, 2, 3, 3][u.level] : u.kind === 'rule' ? 3 : 6;
  function cutsFor(text, blocks) {
    const n = text.length, k = blocks.length, target = targetSize(n);
    if (n <= DOC_ONE) return [[0, k]];
    const starts = blocks.map(u => u.start).concat(n);
    starts[0] = 0;
    const best = new Float64Array(k + 1).fill(Infinity), back = new Int32Array(k + 1);
    best[0] = 0;
    for (let j = 1; j <= k; j++) {
      const cutCost = j < k ? boundaryCost(blocks[j]) : 0;
      for (let i = j - 1; i >= 0; i--) {
        const size = starts[j] - starts[i];
        if (size > SECTION_MAX && j - i > 1) break;
        const dev = (size - target) / target;
        const sectionCost = dev * dev * (dev < 0 ? 3 : 1) + (size < 4000 ? 6 : 0);
        const total = best[i] + sectionCost + cutCost;
        if (total < best[j]) { best[j] = total; back[j] = i; }
      }
    }
    const cuts = [];
    for (let j = k; j > 0;) { const i = back[j]; cuts.push([i, j]); j = i; }
    return cuts.reverse();
  }

  function withoutImages(text) {
    const reference = s => s.trim().replace(/\s+/g, ' ').toLowerCase();
    const definitions = new Set([...text.matchAll(/^ {0,3}\[([^\]]+)\]:[ \t]*\S.*$/gm)].map(m => reference(m[1])));
    const used = new Set(), ranges = [];
    const images = /!\[([^\]\n]*)\](?:\[([^\]\n]*)\])?/g;
    for (let m; (m = images.exec(text));) {
      let end = images.lastIndex;
      if (text[end] === '(' && m[2] === undefined) {
        let depth = 1, i = end + 1;
        for (; i < text.length && depth; i++) {
          if (text[i] === '\\') i++;
          else if (text[i] === '(') depth++;
          else if (text[i] === ')') depth--;
        }
        if (depth) break; // unfinished target is prose; later images cannot make this image-only
        end = i;
      } else {
        const ref = reference(m[2] || m[1]);
        if (!definitions.has(ref)) continue;
        used.add(ref);
      }
      ranges.push([m.index, end]);
      images.lastIndex = end;
    }
    let out = '', start = 0;
    for (const [a, b] of ranges) { out += text.slice(start, a); start = b; }
    return (out + text.slice(start)).replace(/<img\b[^>]*>/gi, '')
      .replace(/^ {0,3}\[([^\]]+)\]:[ \t]*\S.*$/gm, (line, ref) => used.has(reference(ref)) ? '' : line);
  }

  function nothingToRead(text, gatheredTags) {
    if (gatheredTags || !text.trim()) return true;
    const noImages = withoutImages(text);
    if (noImages !== text && !noImages.replace(/^ {0,3}#{1,6}\s.*$/gm, '').replace(/^\s*[-*_]{3,}\s*$/gm, '').trim()) return true;
    const tagLines = text.replace(/^ {0,3}#{1,6}\s+(?:Gathered )?Tags\s*$/gim, '').split('\n').filter(line => line.trim());
    return tagLines.length > 0 && tagLines.every(line => {
      let hasTag = false;
      const rest = line.replace(/(^|\s)#[\p{L}\p{N}_-]+/gu, (_, space) => { hasTag = true; return space; });
      return hasTag && !rest.replace(/[\s*+·,;|`\-\d()[\]]/g, '');
    });
  }

  // @beacon[
  //   id=opc-pane@readAloudDoc.section,
  //   slice_labels=opc-pane,opc-read-aloud,
  //   kind=ast,
  //   comment=Standalone View and oversized-native sectioner: exact LF Markdown units with top-level list items and intact fences/tables, including oversized structured list items; plain oversized prose gains sentence cuts. Dynamic programming uses the written square-root target and costs. Cleaned titles retain continuation labels; image-only and tag inventories are empty, numeric prose is not. Only one indivisible unit may exceed the cap. Loaded in index.html, m.html, and standalone sessions.html (never glimpse.html).,
  // ]
  function section(input, { gatheredTags = false } = {}) {
    const text = canonical(input), plan = { text, chars: text.length, target: targetSize(text.length), sections: [],
      empty: nothingToRead(text, gatheredTags), message: '', titlesStatus: 'deterministic' };
    if (plan.empty) { plan.message = 'Nothing to read aloud here'; return plan; }
    const blocks = units(text).flatMap(sentenceUnits), chain = [];
    for (const [i, j] of cutsFor(text, blocks)) {
      const start = i ? blocks[i].start : 0, end = j < blocks.length ? blocks[j].start : text.length;
      const chars = end - start;
      plan.sections.push({ index: plan.sections.length, start, end, chars, text: text.slice(start, end),
        title: titleOf(blocks, i, j, chain.filter(Boolean)), covers: '', minutes: Math.ceil(chars / 1200),
        oversized: chars > SECTION_MAX });
      for (let b = i; b < j; b++) if (blocks[b].kind === 'heading') {
        chain.length = blocks[b].level;
        chain[blocks[b].level - 1] = headingText(blocks[b]);
      }
    }
    return plan;
  }

  async function sha256(text) {
    const bytes = new TextEncoder().encode(text);
    return [...new Uint8Array(await g.crypto.subtle.digest('SHA-256', bytes))].map(x => x.toString(16).padStart(2, '0')).join('');
  }
  async function sectionKey(identity, text) {
    if (typeof identity !== 'string') throw new TypeError('Read Aloud needs a stable document identity string');
    const [doc, part] = await Promise.all([sha256(identity), sha256(canonical(text))]);
    return { backend: 'view', conversation: `doc-${doc.slice(0, 16)}`, message: `sec-${part.slice(0, 24)}`, part: 'text' };
  }

  function skeleton(plan) {
    return plan.sections.map(s => {
      const blocks = units(s.text), heads = blocks.filter(u => u.kind === 'heading');
      const lines = [`## Section ${s.index + 1} · ${s.chars} characters`];
      for (const h of heads.slice(0, 14)) lines.push('  '.repeat(h.level - 1) + '- ' + cleanTitle(headingText(h), 90));
      if (heads.length > 14) lines.push(`  … and ${heads.length - 14} more headings`);
      const prose = blocks.find(u => u.kind === 'para' || u.kind === 'item') || blocks.find(u => u.kind !== 'heading');
      if (prose) lines.push('  first words: ' + prose.text.replace(/\s+/g, ' ').trim().slice(0, 220));
      return lines.join('\n');
    }).join('\n\n');
  }

  const TITLE_PROMPT = `You write a TABLE OF CONTENTS for a document heard read aloud, section by section, on a phone.
You receive only its SKELETON: numbered contiguous sections, each one's size, first headings indented by level,
and first words. The boundaries are already fixed. For EACH section output exactly one line: N | TITLE | COVERS
TITLE: 2 to 6 plain words covering the WHOLE section, not just its first heading. If it spans several units or
topics, name that whole range; do not title a section covering U07 through U12 as Unit U07. Distinguish sections
sharing a theme. No numbering, ids, hashes, emoji, quotes or Markdown in titles.
COVERS: at most 14 words saying what the listener will hear across the WHOLE section.
Output only those lines, in section order, nothing else. Do not regroup, move, add or remove sections.`;

  async function titleSections(plan, options) {
    try {
      const response = await (options.fetch || g.fetch.bind(g))('/api/note-writer', { method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ schemaVersion: 1, system: TITLE_PROMPT, user: 'SKELETON:\n\n' + skeleton(plan),
                               model: 'claude-haiku-5-5', effort: 'low' }) });
      if (!response.ok) throw new Error('the note writer answered HTTP ' + response.status);
      let data;
      try { data = await response.json(); } catch (_) { throw new Error('the note writer answered with no JSON'); }
      const titles = new Map();
      for (const line of String(data.text || '').split('\n')) {
        const m = /^\s*(\d+)\s*\|\s*([^|]+)\|\s*([^|]+)\s*$/.exec(line);
        if (!m) continue;
        const index = Number(m[1]) - 1, title = cleanTitle(m[2]), covers = m[3].trim().replace(/\s+/g, ' ');
        const words = title.split(' ').length;
        if (index >= 0 && index < plan.sections.length && words >= 2 && words <= 6 && covers.split(' ').length <= 14 && !titles.has(index)) {
          titles.set(index, { title, covers });
        }
      }
      return { titles, status: titles.size ? 'model' : 'fallback' };
    } catch (error) {
      // The call failed, so no titles were made: the deterministic headings stand, the error is kept for the player's
      // status line, and the failure is never written to the cache as an answer.
      return { titles: new Map(), status: 'error', error };
    }
  }

  function deviceStorage(options) { try { return options.storage === undefined ? g.localStorage : options.storage; } catch (_) { return null; } }
  function cachedPlan(storage, hash, text) {
    try {
      const saved = JSON.parse(storage?.getItem(CACHE + hash) || 'null');
      if (saved?.version !== VERSION || saved.chars !== text.length || !Array.isArray(saved.sections) || !saved.sections.length) return null;
      let end = 0;
      for (const s of saved.sections) {
        if (s.start !== end || !Number.isSafeInteger(s.end) || s.end <= end || s.end > text.length ||
            typeof s.title !== 'string' || typeof s.covers !== 'string') return null;
        end = s.end;
      }
      if (end !== text.length) return null;
      return { text, chars: text.length, target: targetSize(text.length), empty: false, message: '',
        titlesStatus: saved.titlesStatus, sections: saved.sections.map((s, index) => ({ ...s, index,
          text: text.slice(s.start, s.end), chars: s.end - s.start, minutes: Math.ceil((s.end - s.start) / 1200),
          oversized: s.end - s.start > SECTION_MAX })) };
    } catch (_) { return null; }
  }
  function cachePlan(storage, hash, plan) {
    try { storage?.setItem(CACHE + hash, JSON.stringify({ version: VERSION, chars: plan.chars, titlesStatus: plan.titlesStatus,
      sections: plan.sections.map(({ start, end, title, covers }) => ({ start, end, title, covers })) })); } catch (_) { /* storage is optional */ }
  }

  // @beacon[
  //   id=opc-pane@readAloudDoc.prepare,
  //   slice_labels=opc-pane,opc-read-aloud,
  //   kind=ast,
  //   comment=View and oversized-native section preparation: await only hashing/cache lookup then paint deterministic sections at once; .titled updates titles/covers from one Haiku low skeleton-only note-writer call, and a failed call keeps the deterministic headings and reports its error to the player without caching it. Cache boundaries/titles by document-content SHA-256 on this device; section keys use caller-supplied stable document identity plus section text, shared across devices. Loaded in index.html, m.html, and standalone sessions.html (never glimpse.html).,
  // ]
  async function prepare({ identity, text: input, gatheredTags = false }, options = {}) {
    if (typeof identity !== 'string') throw new TypeError('Read Aloud needs a stable document identity string');
    const text = canonical(input), storage = deviceStorage(options), hash = await sha256(text);
    const plan = nothingToRead(text, gatheredTags) ? section(text, { gatheredTags }) : cachedPlan(storage, hash, text) || section(text);
    plan.hash = hash;
    const doc = (await sha256(identity)).slice(0, 16);
    await Promise.all(plan.sections.map(async s => {
      s.sourceHash = await sha256(s.text);
      s.key = { backend: 'view', conversation: `doc-${doc}`, message: `sec-${s.sourceHash.slice(0, 24)}`, part: 'text' };
    }));
    if (plan.empty || ['model', 'fallback'].includes(plan.titlesStatus)) {
      plan.titled = Promise.resolve(plan);
      return plan;
    }
    plan.titlesStatus = 'pending';
    cachePlan(storage, hash, plan);
    if (!titleFlights.has(hash)) {
      titleFlights.set(hash, titleSections(plan, options).finally(() => titleFlights.delete(hash)));
    }
    plan.titled = titleFlights.get(hash).then(({ titles, status, error }) => {
      for (const [index, words] of titles) Object.assign(plan.sections[index], words);
      plan.titlesStatus = status;
      plan.titlesError = status === 'error' ? String(error?.message || error) : '';
      // A failed titling is not cached: the next open asks again, and the deterministic headings served meanwhile.
      if (status !== 'error') cachePlan(storage, hash, plan);
      return plan;
    });
    return plan;
  }

  g.opcReadAloudDoc = Object.freeze({ section, prepare, sectionKey, units: input => units(canonical(input)),
    constants: Object.freeze({ SECTION_MAX, DOC_ONE }) });
})();
