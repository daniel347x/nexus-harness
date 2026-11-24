// 🧱 The background structure pass (Leg 5 of the 🎙 program, spec [ap:I6TF1F]): while Dan dictates in chunks, idle-time
// passes over the whole SETTLED draft add or remove headings and fix structure as targeted edits that never rewrite his
// words. Two lanes on disjoint text: the chunk lane (deliverDictated → the ordinary Refine of the newest chunk) is
// untouched; this lane reads the draft only while no chunk or Refine is running on it, and applies its edits only then.
//
// A pass is ONE call to the Refine provider with the standard system prompt (Dan's own, saved or default: the same rules,
// so the two modes cannot drift) and the conversation as context, then a fixed STRUCTURE MODE block, the draft and a fixed
// final fence (refine-defaults.js REFINE_STRUCTURE_*; opcRefineCore.buildRequest assembles it, unchanged). The model
// answers a JSON array of operations, each {op, find, replace}: `find` an exact passage of the draft, `replace` that
// passage restructured. In code, before anything is applied, every operation must pass:
//   - the anchor: `find` (at least MIN_FIND_WORDS words) occurs exactly once in the live draft (whitespace-tolerant), and
//     does not overlap an operation already taken;
//   - the wording guard: the words of the passage before and after are identical, ignoring heading lines, emoji-only
//     lines, line breaks, list markers, Markdown marks, punctuation and case; only an op 'fix' may change one span of at
//     most FIX_MAX_WORDS words each way (at most MAX_FIXES per pass): a misheard AP-ID or symbol name;
//   - an op 'refine' (Leg 11, Dan: text that clearly never went through a cleanup, its AP-IDs spelled out, symbol names
//     spoken, one big paragraph, obvious tics) may clean a whole passage as normal mode would, under its own looser check
//     (refineCheck): at least REFINE_KEEP of his content words kept in order (fillers and single letters aside), at most
//     REFINE_NEW new words, and refine passages together at most REFINE_SHARE of the draft per pass. An AP-ID he spelled
//     ("anchor point kilo mike romeo alpha bravo nine", NATO words, spoken digits, letters) or a symbol he spoke ("build
//     context") counts on neither side when the replacement writes that exact handle ([ap:KMRAB9]) or `symbol` (Leg 13,
//     spoken). Every other op keeps the strict guard.
// Anything else is skipped and counted. Applied edits keep the caret; one ↶ restores the text from before the last pass
// (chunks appended since are kept). The gate is the wait before a Send that this lane's passes cause, with Send now and
// ✕ Cancel send (Leg 8).
(function () {
  'use strict';
  const MIN_FIND_WORDS = 4;             // an anchor shorter than this is too likely to be ambiguous or to drift
  const MAX_OPS = 16;                   // a pass applies at most this many operations
  const FIX_MAX_WORDS = 4, MAX_FIXES = 3;
  const IDLE_MS = 9000;                 // a pass starts this long after the last chunk or Refine landed
  const MIN_NEW = 250;                  // and only with this many characters of new settled text since the last pass
  const MAX_PASSES = 10;                // idle passes per draft (the final pass is never refused by it)
  const POLL_MS = 300;                  // how often a returned pass checks whether the chunk lane is idle again
  const HEAD = 64;                      // a draft no longer starting with these characters of the last pass's text was replaced
  const GUARD_MS = 500;                 // ✕ Cancel send ignores a press this soon after it appeared (gate)
  const KINDS = new Set(['heading', 'paragraph', 'format', 'emoji', 'fix', 'refine']);
  // An op 'refine' (unrefined text cleaned as a whole passage): its own looser check, and a bound on how much of the draft.
  const REFINE_MIN_WORDS = 8;           // a passage, not a phrase
  const REFINE_KEEP = 0.85;             // at least this share of his content words stays, in order (the meaning kept)
  const REFINE_NEW = 0.15;              // at most this share of new words (a written AP-ID, a symbol in backticks), plus 3
  const REFINE_SHARE = 0.5;             // refine passages together cover at most this share of the draft's characters per pass
  // Not content: the spoken fillers normal mode removes (single letters, as in a spelled-out ID, count as none either).
  const FILLERS = new Set(['um', 'uh', 'uhm', 'er', 'erm', 'ah', 'like', 'just', 'so', 'you', 'know', 'mean', 'okay', 'ok', 'well',
    'basically', 'actually', 'literally', 'dot']);
  // Spelling tokens (Leg 13: Dan spells AP-IDs in the NATO alphabet): one character per spoken word. A single letter or a
  // number stands for itself, "x ray" for x.
  const SPELLED = new Map(Object.entries({ alpha: 'a', alfa: 'a', bravo: 'b', charlie: 'c', delta: 'd', echo: 'e', foxtrot: 'f',
    golf: 'g', hotel: 'h', india: 'i', juliet: 'j', juliett: 'j', kilo: 'k', lima: 'l', mike: 'm', november: 'n', oscar: 'o',
    papa: 'p', quebec: 'q', romeo: 'r', sierra: 's', tango: 't', uniform: 'u', victor: 'v', whiskey: 'w', whisky: 'w', xray: 'x',
    yankee: 'y', zulu: 'z', zero: '0', one: '1', two: '2', three: '3', four: '4', five: '5', six: '6', seven: '7', eight: '8',
    nine: '9', niner: '9' }));
  // Spoken between the parts of a symbol name ("m dot js" for `m.js`).
  const JOINERS = new Set(['dot', 'underscore', 'dash', 'hyphen', 'slash']);

  // ---- The wording guard
  const PICTO = /\p{Extended_Pictographic}/u;
  function emojiOnly(line) {
    const rest = line.replace(/[\s‍️⃣\u{1F3FB}-\u{1F3FF}\u{1F1E6}-\u{1F1FF}\u{E0020}-\u{E007F}]/gu, '');
    return !!rest && PICTO.test(rest) && [...rest].every(ch => PICTO.test(ch));
  }
  // The words of a passage as the guard compares them.
  function words(text) {
    const kept = String(text ?? '').split('\n')
      .filter(line => !/^\s{0,3}#{1,6}(?:\s|$)/.test(line) && !emojiOnly(line))
      .map(line => line.replace(/^\s*(?:>\s*)*(?:[-*+]|\d{1,3}[.)])\s+/, ' '));
    return kept.join(' ').toLowerCase().match(/[\p{L}\p{N}]+/gu) || [];
  }
  // 'same' | 'fix' (one span of at most FIX_MAX_WORDS words changed each way) | 'changed'
  function compare(before, after) {
    const a = words(before), b = words(after);
    let i = 0; while (i < a.length && i < b.length && a[i] === b[i]) i++;
    let j = 0; while (j < a.length - i && j < b.length - i && a[a.length - 1 - j] === b[b.length - 1 - j]) j++;
    const removed = a.length - i - j, added = b.length - i - j;
    if (!removed && !added) return 'same';
    return removed <= FIX_MAX_WORDS && added <= FIX_MAX_WORDS ? 'fix' : 'changed';
  }
  // The longest common subsequence of two word lists (his words kept, in order); null when too long to check here.
  function lcs(a, b) {
    if (a.length * b.length > 16e6) return null;
    let prev = new Uint32Array(b.length + 1), row = new Uint32Array(b.length + 1);
    for (let i = 1; i <= a.length; i++) {
      for (let j = 1; j <= b.length; j++) row[j] = a[i - 1] === b[j - 1] ? prev[j - 1] + 1 : Math.max(prev[j], row[j - 1]);
      [prev, row] = [row, prev];
    }
    return prev[b.length];
  }
  // What a refine wrote as one that Dan spoke out loud (Leg 13): each AP-ID handle in `after` ([ap:KMRAB9]) whose
  // characters the passage's words `a` spell in order ("kilo mike romeo alpha bravo nine", "K M R A B 9", or already
  // "KMRAB9"), with the words announcing it just before ("anchor point" or "ap", then "id"), and each `symbol` in
  // backticks the words say part by part ("build context" for `buildContext`, "m dot js" for `m.js`). Returns the
  // indexes of `a` so spoken (each handle or symbol matches its first free spelling) and `after` without them.
  function spoken(a, after) {
    const skip = new Set(), free = (i, j) => { for (let k = i; k < j; k++) if (skip.has(k)) return false; return true; };
    const take = (i, j) => { for (let k = i; k < j; k++) skip.add(k); return ' '; };
    const char = i => a[i] === 'x' && a[i + 1] === 'ray' ? ['x', 2] : SPELLED.has(a[i]) ? [SPELLED.get(a[i]), 1]
      : /^(?:\p{L}|\p{N}+)$/u.test(a[i] ?? '') ? [a[i], 1] : null;
    const spells = (i, core) => {  // the index after the words from i that spell `core` exactly, else -1
      let got = '';
      while (got.length < core.length) { const c = char(i); if (!c || !core.startsWith(got + c[0])) return -1; got += c[0]; i += c[1]; }
      return i;
    };
    const rest = String(after ?? '').replace(/\[ap:([a-z0-9]+)\]/gi, (handle, core) => {
      core = core.toLowerCase();
      for (let i = 0; i < a.length; i++) {
        const end = a[i] === core ? i + 1 : spells(i, core);  // already one word ("anchor point KMRAB9"), else spelled
        if (end < 0 || !free(i, end)) continue;
        let from = i;
        if (a[from - 1] === 'id') from--;
        if (a[from - 2] === 'anchor' && a[from - 1] === 'point') from -= 2; else if (a[from - 1] === 'ap') from--;
        return take(free(from, i) ? from : i, end);
      }
      return handle;
    }).replace(/`([^`\n]+)`/g, (symbol, name) => {
      const whole = (name.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []).join('');
      for (let i = 0; whole && i < a.length; i++) {
        if (skip.has(i) || !whole.startsWith(a[i])) continue;
        let got = a[i], j = i + 1;
        for (; got.length < whole.length && j < a.length && !skip.has(j); j++) {
          if (whole.startsWith(got + a[j])) got += a[j]; else if (!JOINERS.has(a[j])) break;
        }
        if (got === whole) return take(i, j);
      }
      return symbol;
    });
    return { skip, rest };
  }
  // An op 'refine': 'ok', 'too long', or 'changed' (his content words not kept in order, or too many new words). A handle or
  // symbol he spoke out loud and the replacement writes (spoken) counts on neither side: its spelled words are not content to
  // keep, and the handle or symbol is not a new word; a handle whose characters do not match what he spelled counts as ever.
  function refineCheck(before, after) {
    const all = words(before), { skip, rest } = spoken(all, after);
    const a = all.filter((w, i) => !skip.has(i)), b = words(rest), content = a.filter(w => w.length > 1 && !FILLERS.has(w));
    const kept = lcs(content, b), same = lcs(a, b);
    if (kept == null || same == null) return 'too long';
    return kept >= REFINE_KEEP * content.length && b.length - same <= REFINE_NEW * a.length + 3 ? 'ok' : 'changed';
  }

  // ---- The model's answer
  function parseOps(text) {
    const s = String(text ?? ''), from = s.indexOf('['), to = s.lastIndexOf(']');
    if (from < 0 || to <= from) return null;
    let list; try { list = JSON.parse(s.slice(from, to + 1)); } catch (_) { return null; }
    if (!Array.isArray(list)) return null;
    return list.filter(o => o && typeof o.find === 'string' && typeof o.replace === 'string' && o.find !== o.replace)
      .map(o => ({ op: KINDS.has(o.op) ? o.op : 'format', find: o.find, replace: o.replace })).slice(0, MAX_OPS);
  }

  // ---- Anchors: exactly once in text[0, limit), else whitespace-tolerant, else not at all.
  const escape = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  function locate(text, find, limit = text.length) {
    const region = text.slice(0, limit), hits = [];
    for (let at = region.indexOf(find); at >= 0 && hits.length < 2; at = region.indexOf(find, at + 1)) hits.push([at, at + find.length]);
    if (hits.length === 1) return { start: hits[0][0], end: hits[0][1] };
    if (hits.length > 1) return { why: 'not unique' };
    const pattern = new RegExp(find.split(/(\s+)/).map(p => /^\s+$/.test(p) ? '\\s+' : escape(p)).join(''), 'g');
    const loose = [...region.matchAll(pattern)].slice(0, 2);
    if (loose.length === 1) return { start: loose[0].index, end: loose[0].index + loose[0][0].length };
    return { why: loose.length ? 'not unique' : 'passage changed' };
  }

  // Which operations can apply to `text` now: anchored, guarded, non-overlapping, within the settled `limit`.
  function plan(text, ops, limit = text.length) {
    const edits = [], skipped = [];
    let fixes = 0, refined = 0;
    for (const o of ops || []) {
      const refine = o.op === 'refine';
      if (words(o.find).length < (refine ? REFINE_MIN_WORDS : MIN_FIND_WORDS)) { skipped.push({ ...o, why: 'anchor too short' }); continue; }
      const at = locate(text, o.find, limit);
      if (at.why) { skipped.push({ ...o, why: at.why }); continue; }
      if (refine) {
        // Its own looser check, never the strict guard's silent drop: kept meaning, few new words, a bounded share.
        const verdict = refineCheck(text.slice(at.start, at.end), o.replace);
        if (verdict !== 'ok') { skipped.push({ ...o, why: verdict === 'too long' ? 'refine too long to check' : 'refine changed too much' }); continue; }
        if (refined + (at.end - at.start) > REFINE_SHARE * text.length) { skipped.push({ ...o, why: 'refine over its share of the draft' }); continue; }
      } else {
        const verdict = compare(text.slice(at.start, at.end), o.replace);
        if (verdict === 'changed' || (verdict === 'fix' && (o.op !== 'fix' || ++fixes > MAX_FIXES))) {
          skipped.push({ ...o, why: 'would change words' }); continue;
        }
      }
      if (edits.some(e => at.start < e.end && e.start < at.end)) { skipped.push({ ...o, why: 'overlaps another' }); continue; }
      if (refine) refined += at.end - at.start;
      edits.push({ op: o.op, start: at.start, end: at.end, before: text.slice(at.start, at.end), after: o.replace });
    }
    edits.sort((x, y) => x.start - y.start);
    return { edits, skipped };
  }
  // The edits applied (from the end, so offsets hold), and a mapper for a caret or selection offset.
  function apply(text, edits) {
    let out = text;
    for (const e of [...edits].sort((x, y) => y.start - x.start)) out = out.slice(0, e.start) + e.after + out.slice(e.end);
    const map = pos => {
      let shift = 0;
      for (const e of edits) {
        if (pos <= e.start) break;
        if (pos < e.end) return e.start + shift + e.after.length;
        shift += e.after.length - (e.end - e.start);
      }
      return pos + shift;
    };
    // Where each edit now sits in the new text (for the flash).
    let shift = 0;
    const ranges = edits.map(e => { const start = e.start + shift; shift += e.after.length - (e.end - e.start); return { start, end: start + e.after.length, op: e.op }; });
    return { text: out, map, ranges };
  }
  // ↶: the text before the pass, keeping what came after it (a chunk appended below); null once that is not clear.
  function undo(current, record) {
    if (!record) return null;
    if (current === record.after) return record.before;
    if (current.startsWith(record.after)) return record.before + current.slice(record.after.length);
    return null;
  }
  function summary(edits) {
    const n = k => edits.filter(e => e.op === k).length, parts = [];
    for (const [k, one, many] of [['heading', 'heading', 'headings'], ['paragraph', 'paragraph break', 'paragraph breaks'],
      ['format', 'format', 'formats'], ['emoji', 'emoji', 'emojis'], ['fix', 'term fixed', 'terms fixed'],
      ['refine', 'unrefined passage refined', 'unrefined passages refined']])
      if (n(k)) parts.push(n(k) + ' ' + (n(k) === 1 ? one : many));
    return parts.join(' · ');
  }

  // The pass's request, through the unchanged opcRefineCore.buildRequest: the parts the normal mode resolves (its system
  // prompt, a saved override included, and its chat-history preamble: the same rules and the same cached prefix), the
  // history, STRUCTURE MODE as a stable block (cached with the history), the draft and the structure final fence.
  function request({ core = globalThis.opcRefineCore, parts, history = '', historyBoundaries = [], draft }) {
    return core.buildRequest({ transcription: draft, history, historyBoundaries: history.trim() ? historyBoundaries : [],
      parts: { ...parts, transcription: REFINE_STRUCTURE_DRAFT_PREAMBLE, finalfence: REFINE_STRUCTURE_FINAL_FENCE },
      between: [{ text: REFINE_STRUCTURE_MODE_PREAMBLE, stable: true }] });
  }

  // @beacon[
  //   id=opc-pane@opcStructure.lane,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The structure lane for one page's drafts (m.js on /m; app.js on the desktop): idle passes (IDLE_MS after the last chunk or region Refine landed, with MIN_NEW new settled characters, MAX_PASSES per draft, one in flight, never restarted; rescheduled after applying when new text came; a draft found shorter than at its last pass, or no longer starting as it did, was cleared or replaced by hand and counts its new text and passes afresh) and the final pass (finalPass: at 🎙 Finish, over the whole draft, after any pass in flight; Send waits for it through hold, sendNow ends the wait). A pass reads the draft only while o.busy(id) is false and applies its anchored, wording-guarded edits (plan/apply) only while it is false again, synchronously in that moment, so a chunk's own Refine never sees its draft change and never parks; skipped operations are counted. Each applied pass keeps one ↶ record (undo); o.applied reports it for the flash and the bar.,
  // ]
  function lane(o) {
    const timers = o.timers || globalThis, now = o.now || (() => Date.now()), say = o.say || (() => {});
    const per = new Map();  // draft id → { passes, lastLen, head, landedAt, record, doneText }
    const durations = [];
    let running = null, timer = null;
    const of = id => { if (!per.has(id)) per.set(id, { passes: 0, lastLen: 0, head: null, landedAt: 0, record: null, doneText: null }); return per.get(id); };
    // New settled text is counted from here: `len` characters of `text`, the text a pass read or left.
    const base = (p, text, len = text.length) => { p.lastLen = len; p.head = text.slice(0, HEAD); };
    function estimate() { return durations.length ? durations.reduce((a, b) => a + b, 0) / durations.length : 8000; }
    function schedule(ms = IDLE_MS) { timers.clearTimeout(timer); timer = timers.setTimeout(tick, ms); }

    // A chunk (or a region Refine) landed in draft `id`, and its lane is idle for this instant: a pass that came back
    // meanwhile applies now, synchronously, before the next chunk can start; else a pass may follow once things are quiet.
    // A draft shorter than at its last pass, or no longer starting as it did, was cleared or replaced by hand: what is in it
    // now counts as new, and its passes start again from none.
    function landed(id) {
      const p = of(id), text = o.text(id);
      if (text != null && p.head != null && (text.length < p.lastLen || !text.startsWith(p.head))) Object.assign(p, { passes: 0, lastLen: 0, head: null });
      p.landedAt = now(); if (held) attempt(); if (!running) schedule();
    }
    function tick() {
      timer = null;
      if (running || o.enabled?.() === false) return;
      const id = o.active?.();
      if (id === undefined) return;
      const p = of(id), text = o.text(id);
      if (text == null || p.passes >= MAX_PASSES || text.length - p.lastLen < MIN_NEW) return;
      if (o.busy(id)) return schedule(1000);
      const wait = p.landedAt + IDLE_MS - now();
      if (wait > 0) return schedule(wait);
      p.passes++;
      void run(id, false);
    }

    // One pass over draft `id`'s text as it is now (the lane is idle). Resolves when applied, skipped or failed.
    async function run(id, final) {
      const p = of(id), text = o.text(id), controller = new AbortController(), started = now();
      const job = running = { id, final, controller, started, done: null };
      job.done = (async () => {
        try {
          base(p, text);
          const result = await o.request(id, text, controller.signal);
          if (controller.signal.aborted) return { outcome: 'cancelled' };
          durations.push(now() - started); if (durations.length > 3) durations.shift();
          const ops = parseOps(result?.text);
          if (!ops) { say('🧱 Structure pass: the answer was not a list of edits; nothing changed.', false); return { outcome: 'failed' }; }
          // Never apply while a chunk or Refine runs on this draft: its own Refine applies only to the text it started on.
          // Held until the lane is idle: landed() (the chunk lane's own moment of idleness) or a poll applies it, at once.
          return await new Promise(resolve => {
            held = { id, ops, text, result, final, controller, resolve };
            attempt();
          });
        } catch (error) {
          if (controller.signal.aborted) return { outcome: 'cancelled' };
          say('🧱 Structure pass failed: ' + (error?.message || error) + '. The draft is as it was.', !!final);
          return { outcome: 'failed', error };
        } finally {
          if (running === job) running = null;
          const after = o.text(id);
          if (!final && after != null && after.length - of(id).lastLen >= MIN_NEW) schedule();
        }
      })();
      return job.done;
    }

    // Apply the held pass if its draft is idle now (synchronously), else look again shortly.
    let held = null;
    function attempt() {
      const h = held;
      if (!h) return;
      if (h.controller.signal.aborted) { held = null; return h.resolve({ outcome: 'cancelled' }); }
      if (o.busy(h.id)) { timers.clearTimeout(h.poll); h.poll = timers.setTimeout(attempt, POLL_MS); return; }
      held = null; timers.clearTimeout(h.poll);
      const p = of(h.id), current = o.text(h.id);
      if (current == null) return h.resolve({ outcome: 'gone' });
      const { edits, skipped } = plan(current, h.ops, current.length);
      if (!edits.length) {
        if (current === h.text) p.doneText = current;
        say('🧱 Structure pass: nothing to change' + (skipped.length ? ' (' + skipped.length + ' skipped)' : '') + '.', false, true);
        return h.resolve({ outcome: 'none', skipped, result: h.result });
      }
      const out = apply(current, edits);
      o.write(h.id, out.text, out.map);
      p.record = { before: current, after: out.text }; p.doneText = current === h.text ? out.text : null;
      base(p, out.text, out.text.length - Math.max(0, current.length - h.text.length));  // text after the pass's input still counts as new
      o.applied?.(h.id, { edits, skipped, ranges: out.ranges, summary: summary(edits), result: h.result, final: h.final });
      h.resolve({ outcome: 'applied', edits, skipped, result: h.result });
    }

    // 🎙 Finish (and Finish and send): one pass over the whole draft once every chunk is in, after any pass in flight.
    async function finalPass(id) {
      const mine = of(id);
      if (running) await running.done;
      if (per.get(id) !== mine) return { outcome: 'cancelled' };  // Send now (forget) while it waited
      const p = mine, text = o.text(id);
      timers.clearTimeout(timer); timer = null;
      if (text == null || !text.trim() || text === p.doneText) return { outcome: 'current' };
      return run(id, true);
    }
    // A Send of draft `id` waits for the pass running on it (sendNow() ends the wait; the pass still lands).
    function hold(id) {
      if (!running || running.id !== id) return null;
      const job = running, left = Math.max(1000, estimate() - (now() - job.started));
      let release;
      const wait = new Promise(done => { release = done; job.done.then(() => done('done')); });
      return { wait, left, sendNow: () => release('now') };
    }
    function undoLast(id) {
      const p = of(id), back = undo(o.text(id) ?? '', p.record);
      if (back == null) return false;
      o.write(id, back, null); p.record = null; base(p, back);
      return true;
    }
    function forget(id) { per.delete(id); if (running?.id === id) { running.controller.abort(); attempt(); } }
    return { landed, finalPass, hold, undo: undoLast, canUndo: id => !!per.get(id)?.record, running: () => running && { id: running.id, final: running.final },
      estimate, forget, tick };
  }

  // @beacon[
  //   id=opc-pane@opcStructure.gate,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The wait before a Send or Save (m.js on /m; app.js on the desktop), over one lane: 🎙's Finish and send (dictated: the final pass once every chunk is in, then send()) and the row's Send (send: it waits for a pass running on its draft; a second Send of that draft meanwhile is Send now, a Send of another draft goes at once) show their wait (o.bar 'Structuring the draft … ~N s' with Send now) and ✕ Cancel send (o.show(pending)), as does the wait for 🎙's last chunks before it (chunks, from dictation.js options.pending, whose cancel makes the finish a plain Finish). Send now ends the wait and drops the pass (nothing lands on a draft being sent); Cancel send ends it with nothing sent, the pass still landing as at a plain Finish. A press on ✕ in its first GUARD_MS (the finger that just tapped 📤, or iOS's late click) is ignored.,
  // ]
  function gate(o) {
    const timers = o.timers || globalThis, now = o.now || (() => Date.now());
    let pending = null, sendNow = null;
    function show(p) { pending = p ? { ...p, since: pending && pending.id === p.id ? pending.since : now() } : null; o.show?.(pending); }
    // Resolves 'done' (the pass landed, or there was none to wait for), 'now' (Send now) or 'cancel' (✕ Cancel send).
    async function wait(id, pass = null) {
      const held = pass ? null : o.lane.hold(id), until = pass || held?.wait;
      if (!until) return 'done';
      const started = now(), left = () => Math.max(1, Math.round(((held?.left ?? o.lane.estimate()) - (now() - started)) / 1000));
      let skipNow, skipCancel; const skip = new Promise(done => { skipNow = () => done('now'); skipCancel = () => done('cancel'); });
      const paint = () => o.bar?.('🧱 Structuring the draft … ~' + left() + ' s', { now: skipNow });
      paint(); const ticker = timers.setInterval(paint, 1000); sendNow = skipNow;
      show({ id, phase: 'structure', cancel: skipCancel });
      try {
        const how = await Promise.race([Promise.resolve(until).then(() => 'done'), skip]);
        if (how === 'now') o.lane.forget(id);
        if (how === 'cancel') o.say?.('📤 Send cancelled: nothing was sent; the draft stays, and its structure pass still lands.');
        return how;
      } finally { timers.clearInterval(ticker); sendNow = null; o.bar?.(''); if (pending?.phase === 'structure') show(null); }
    }
    // 🎙's Finish and send, once every chunk is in and refined: the final pass over the whole draft, then send().
    async function dictated(id, send) {
      const how = await wait(id, o.lane.finalPass(id));
      if (pending?.phase === 'chunks') show(null);  // the last chunks' wait, when no pass needed waiting for
      return how === 'cancel' ? 'cancelled' : send();
    }
    // The row's Send of draft `id`: after a pass running on it (a second Send of that draft meanwhile is Send now; a Send of
    // another draft goes its own way: no pass runs on it, so it sends at once).
    async function sendDraft(id, send) {
      if (sendNow && pending?.id === id) { sendNow(); return 'now'; }
      return await wait(id) === 'cancel' ? 'cancelled' : send();
    }
    // 🎙's Finish and send while its last chunks come in (dictation.js options.pending): ✕ calls `cancel` (its cancelSend).
    function chunks(id, on, cancel) { if (on) show({ id, phase: 'chunks', cancel }); else if (pending?.phase === 'chunks') show(null); }
    // ✕ pressed: cancel the waiting Send, unless it appeared only just now.
    function cancel() { const p = pending; if (!p || now() - p.since < GUARD_MS) return false; p.cancel(); return true; }
    return { dictated, send: sendDraft, chunks, cancel, pending: () => pending, waiting: () => !!sendNow };
  }

  globalThis.opcStructure = Object.freeze({ lane, gate, request, plan, apply, undo, parseOps, words, compare, refineCheck, locate, summary, emojiOnly,
    IDLE_MS, MIN_NEW, MAX_PASSES, MAX_OPS, FIX_MAX_WORDS, MAX_FIXES, MIN_FIND_WORDS, GUARD_MS, REFINE_KEEP, REFINE_NEW, REFINE_SHARE, REFINE_MIN_WORDS });
})();
