/* The display-name order used by the desktop sidebar's Manager Sessions and shared Programs view.
   The phone /m chip strip instead preserves Room's selected population and returned order. Dan finds a Manager by its
   number, so the number orders the list, whatever the backend (Claude Code or OpenCode), model or liveness (the
   context gauge shows which are live; it never moves a row):
     1. by Manager-Session number, highest first;
     2. a primary first, then its sub-sessions right after it, a first: 218, 218-a, 218-b, 218-c;
     3. a name with no Manager-Session number at the bottom; ties (no number, or the same name on two backends)
        newest created first.
   The name only orders; it never makes a session a Manager (the pages decide membership by role).
   The same names also give ↳ New sub-session its next name (nextSub) and a launch's first message (opening), and
   a retained legacy recency utility (recent), which no longer selects the phone pills. */
(() => {
  'use strict';
  // Real names: Manager-Session-218, Manager-Session-217-d, and the odd ones (xxx-Manager-Session-184,
  // "Manager-Session-168 Anchor Dock instructions", "Manager Session 157-a Setup"). Any number of digits; a
  // sub-session is one or two letters right after the number, never the start of a longer word.
  const NAME = /Manager[-_ ]Session[-_ ](\d+)(?:-([a-z]{1,2})(?![a-z]))?/i;
  // The first of the names given (e.g. a Claude row's sessionLabel, then its title) that carries a number:
  // {index, sub} (sub '' for a primary), else null.
  function parse(...names) {
    for (const name of names) {
      const match = typeof name === 'string' ? NAME.exec(name) : null;
      if (match) return {index: Number(match[1]), sub: match[2] ? match[2].toLowerCase() : ''};
    }
    return null;
  }
  // a, b: {names: [...], created (any one unit for both), id (a stable last tie-break)}; any open flag is ignored.
  // @beacon[
  //   id=opc-pane@managerOrder,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Display-name comparator for Manager Sessions and shared Programs: number highest first, primary before its sub-sessions, unnumbered names last and creation-time ties. It does not select or reorder the phone pills; liveness, backend and model do not affect name order.,
  // ]
  function compare(a, b) {
    const x = parse(...(a.names || [])), y = parse(...(b.names || []));
    if (x && !y) return -1;
    if (y && !x) return 1;
    if (x && y && x.index !== y.index) return y.index - x.index;
    if (x && y && x.sub !== y.sub) {
      if (!x.sub) return -1;
      if (!y.sub) return 1;
      return x.sub.length - y.sub.length || (x.sub > y.sub ? 1 : -1);
    }
    const created = (Number(b.created) || 0) - (Number(a.created) || 0);
    return created || String(a.id ?? '').localeCompare(String(b.id ?? ''));
  }
  // rows: the names each listed Manager is known by (compare's names; a bare string is one name).
  // @beacon[
  //   id=opc-pane@managerNextSub,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Display-letter suggestion from supplied names, following the highest letter for the supplied primary number. Callers bind parent authority to Room's primary_seat_number and supply its explicit sibling labels; this helper owns naming only. Null with no numbered input or after z.,
  // ]
  function nextSub(rows) {
    const parsed = (rows || []).map(names => parse(...(Array.isArray(names) ? names : [names]))).filter(Boolean);
    if (!parsed.length) return null;
    const index = Math.max(...parsed.map(p => p.index)), subs = parsed.filter(p => p.index === index && p.sub).map(p => p.sub);
    if (subs.some(sub => sub.length > 1 || sub === 'z')) return null;
    const last = subs.sort().pop(), letter = last ? String.fromCharCode(last.charCodeAt(0) + 1) : 'a';
    const number = String(index).padStart(3, '0');  // oc_session.py's own NNN
    return {index, letter, id: number + '-' + letter, parent: 'Manager-Session-' + number, name: 'Manager-Session-' + number + '-' + letter};
  }
  // Retained legacy cutoff, in days of last activity; no longer used for the /m pills.
  const STRIP_DAYS = 7;
  // rows: {names, lastActive (seconds; missing = unknown, never taken for old), open, keep}; returns the rows the
  // legacy utility selects, in their given order.
  // @beacon[
  //   id=opc-pane@managerStripRecent,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Retained legacy recency utility: selects recent, open, kept or highest-numbered rows without reordering. The current phone pills do not call it; their membership and order come from Room.manager_pills.,
  // ]
  function recent(rows, now = Date.now() / 1000, days = STRIP_DAYS) {
    const list = rows || [], parsed = list.map(row => parse(...(row.names || [])));
    const newest = Math.max(-1, ...parsed.filter(Boolean).map(p => p.index)), since = now - days * 86400;
    return list.filter((row, i) => row.open || row.keep || parsed[i]?.index === newest ||
      !(Number.isFinite(row.lastActive) && row.lastActive > 0) || row.lastActive >= since);
  }
  // The short index a chip shows beside its gauge: the first numbered name's Manager-Session number plus any
  // sub-session letter ('219', '219-a'), else null.
  function index(...names) {
    const p = parse(...names);
    return p ? String(p.index) + (p.sub ? '-' + p.sub : '') : null;
  }
  // A launch's first message: Dan's saved template (GET /api/claude/first-messages) with {N} (the name's
  // Manager-Session number as written), {letter} (its sub-session letter, '' for a primary) and {name} filled in; a
  // name without a number fills {N} with the whole name.
  function opening(template, name) {
    const text = String(name ?? ''), match = NAME.exec(text);
    const number = match ? match[1] : text, letter = match?.[2] ? match[2].toLowerCase() : '';
    return String(template ?? '').replace(/\{N\}/g, () => number).replace(/\{letter\}/g, () => letter).replace(/\{name\}/g, () => text);
  }
  // @beacon[
  //   id=opc-pane@managerFirstMessage,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=A launch's first message with the words Dan added in its own box (↳'s reason, ＋'s paragraphs), desktop and phone alike: nothing added is the opening exactly as it is (today's message); a sub-session's one-line reason goes right after its colon (the opening's own trailing space kept, one added when it has none); anything longer (several lines, a heading, a list, a quote, a fence) and ＋'s paragraphs go after a blank line. An empty opening is the added words alone. firstMessageParts records only the composition-time quote/dan split between the opening template box and the dedicated added-words/reason box (empty added words omit original so M1 stays app_notice) with zero text parsing.,
  // ]
  function firstMessage(opening, added, sub = false) {
    const text = String(opening ?? ''), words = String(added ?? '').trim();
    if (!words) return text;
    if (!text.trim()) return words;
    const inline = sub && !words.includes('\n') && !/^(#{1,6}\s|[-*+]\s|\d+[.)]\s|>|```|~~~|\|)/.test(words);
    return inline ? (/\s$/.test(text) ? text : text + ' ') + words : text.replace(/\s+$/, '') + '\n\n' + words;
  }
  function firstMessageParts(opening, added, sub = false) {
    const tpl = String(opening ?? ''), words = String(added ?? '').trim();
    const text = firstMessage(tpl, words, sub);
    if (!words) return { text, original: null, replySegments: null };
    const quote = tpl.trim();
    return {
      text,
      original: text,
      replySegments: quote ? [{ kind: 'quote', text: quote }, { kind: 'dan', text: words }] : null,
    };
  }
  globalThis.opcManagerOrder = Object.freeze({parse, compare, nextSub, opening, firstMessage, firstMessageParts, recent, index, STRIP_DAYS});
})();
