'use strict';

// The ROUNDS of a conversation view (each assistant message with visible text, with or without tool calls) and which
// of them Dan has not dealt with: UNREAD by his own explicit marks (marks.js round-reads, passed in as
// `reads` only in a Manager conversation), counted above or below the reading position for the Rounds pill of the
// phone (m.js) and the desktop viewer (sessions.js) and listed in the rounds pop-up it opens. Scrolling, jumping and
// Following never change a round's state; the row-level tracker only tells which rows of the round under way are new
// (the amber pill and the arrival pulse). See createSeenTracker.
(() => {
  // The server's semantic-kind vocabulary (app_metadata.semantic_kinds), read at call time; this file keeps no copy of it.
  const meta = () => (typeof globalThis.opcAppMetadata?.get === 'function' ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata);
  const semanticKinds = () => meta().semantic_kinds;
  const PULSE_MS = 5000, SLACK = 4, LEDGERS = 8, PEEK = 28, UNDO_MS = 10000, pulses = new WeakMap(), ledgers = new Map();
  const none = Object.freeze({above: 0, below: 0, total: 0, streaming: false, working: false, fresh: false, first: null, rounds: [], live: null});
  const inert = Object.freeze({enabled: false, attach() {}, track: () => false, quiet() {}, isSeen: () => true, below: () => 0,
    tally: () => ({count: 0, final: 0}), rounds: () => none, noted: () => null});
  const said = text => typeof text === 'string' && !!text.trim();
  // Genuine prose of one role. A row carrying C2 facts (a boolean hasProse: desktop and outline items) is judged by
  // semanticKind, hasProse and isMeta — and only for a kind the server declares in opcAppMetadata.semantic_kinds — never
  // by its preview text. One without them (the phone's own items, until U30) keeps the old rules exactly: a reply needs
  // text and no isMeta; Dan's message needs text.
  const typed = row => typeof row?.hasProse === 'boolean';
  const proseOf = (row, role) => !!row && (typed(row)
    ? semanticKinds().includes(row.semanticKind) && row.isMeta !== true && row.semanticKind === role && row.hasProse === true
    : row.kind === role && said(row.text) && (role === 'user' || row.isMeta !== true));
  const assistantText = row => proseOf(row, 'assistant'), userText = row => proseOf(row, 'user');
  const decode = text => text.replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
  // The first readable line of a message: Markdown heading, list and quote marks, bold and code ticks left out. It reads
  // only the text's start (a long reply is recounted at every repaint).
  function firstLine(text) {
    for (const raw of String(text || '').slice(0, 4000).split('\n')) {
      const line = raw.replace(/^\s*(?:#{1,6}\s+|[-*+>]\s+|\d+[.)]\s+)*/, '').replace(/\*\*|`/g, '').trim();
      if (line) return line.length > 160 ? line.slice(0, 159) + '…' : line;
    }
    return '';
  }
  // A background command's label for the pop-up (display only; the sidebar's WAIT_RECOGNISERS judge blocking argv):
  // a seat wait is a doorbell, `oc.sh timer` a timer (its --label), a native subagent a robot, anything else a gear.
  function commandWake(command, description, type) {
    const c = String(command || ''), timer = /\boc\.sh["']?\s+timer\b/.test(c);
    const bell = /\bwait\b/.test(c) && /\boc(?:_seat\.(?:sh|py)|\.sh["']?\s+seat)\b/.test(c);
    const label = description || (timer && /--label[= ]+(?:"([^"]+)"|'([^']+)'|(\S+))/.exec(c)?.slice(1).find(Boolean)) || c;
    return {icon: type === 'local_agent' ? '🤖' : bell ? '🔔' : timer ? '⏱' : '⚙', label: firstLine(label) || 'Background command'};
  }
  // A Claude task row's own label: its description line, else the quoted command its summary names. History keeps
  // the raw notification XML instead of the live reader's labelled lines; only History asks for that form.
  function taskLabel(text, history = false) {
    const lines = String(text || '').split('\n'), field = key => lines.find(l => l.startsWith(key + ': '))?.slice(key.length + 2);
    const summary = field('summary') || (history ? decode(/<summary>([\s\S]*?)<\/summary>/.exec(String(text || ''))?.[1] || '').trim() : '');
    return field('description') || /"([^"]+)"/.exec(summary)?.[1] || summary || '';
  }
  // The identity of a rounds() call's task facts: for each task its run id and the four label values the task loop reads,
  // so a label changed under the same run id is a new call rather than a repeated one.
  function taskKey(tasks) {
    if (!Array.isArray(tasks)) return '';
    const facts = [];
    for (const task of tasks) {
      if (typeof task?.run_id !== 'string' || !task.run_id) continue;
      facts.push([task.run_id, task.description, task.tool_input?.description, task.tool_input?.command, task.task_type]
        .map(value => value == null ? '' : value).join('\u0001'));
    }
    return facts.join('\n');
  }
  // What woke a round, from rows alone: Dan's message, an OpenCode notice (a background shell's command, a subagent's
  // description, a system line) or, on live Claude, the receipt's origin joined to the waking task by its run id.
  // History Claude has the raw task notification at the start instead; null when nothing says.
  function headWake(first, history = false) {
    if (userText(first)) return {icon: '💬', kind: 'you', label: firstLine(first.text)};
    if (history && first?.kind === 'task') return {icon: '⚙', kind: 'task', label: firstLine(taskLabel(first.text, true)) || 'Background task'};
    // Prefer typed wake metadata emitted by opencode_conversation.message_rows; fall back to reduced text only when absent (History).
    const wake = first?.wake;
    if (wake && typeof wake === 'object') {
      if (wake.kind === 'shell') return {...commandWake(wake.command || ''), kind: 'shell'};
      if (wake.kind === 'skill') return {icon: '🧩', kind: 'skill', label: firstLine(wake.name || '') || 'Skill'};
      if (wake.kind === 'subagent') return {icon: '🤖', kind: 'subagent', label: firstLine(wake.description || '') || 'Subagent'};
      if (wake.kind === 'notice') {
        const text = String(first.text || '').replace(/^OpenCode · \w+\n/, '');
        return {icon: 'ⓘ', kind: 'notice', label: firstLine(text) || 'Notice'};
      }
    }
    if (first?.kind === 'shell') return {...commandWake(/^command: (.*)$/m.exec(String(first.text || ''))?.[1] || ''), kind: 'shell'};
    if (first?.kind === 'skill') {
      const text = String(first.text || ''), name = /"name":\s*"([^"]*)"/.exec(text)?.[1] || /"skill":\s*"([^"]*)"/.exec(text)?.[1] || '';
      return {icon: '🧩', kind: 'skill', label: firstLine(name) || 'Skill'};
    }
    if (first?.kind === 'synthetic' || first?.kind === 'system') {
      const text = String(first.text || '').replace(/^OpenCode · \w+\n/, '');
      const agent = /<(?:subagent|background-result\s+kind="subagent")\b[^>]*\bdescription="([^"]*)"/.exec(text);
      const shell = /<(?:shell|background-result\s+kind="shell")\b[^>]*\bcommand="([^"]*)"/.exec(text);
      if (agent) return {icon: '🤖', kind: 'subagent', label: firstLine(decode(agent[1])) || 'Subagent'};
      if (shell) return {...commandWake(decode(shell[1])), kind: 'shell'};
      return {icon: 'ⓘ', kind: 'notice', label: firstLine(text) || 'Notice'};
    }
    return null;
  }
  // The receipt-dependent part is also used to refresh a cached group's wake, without reading its rows.
  function wakeFrom(head, user, end, tasks) {
    if (head) return head;
    const origin = end?.receipt?.origin;
    if (origin?.kind === 'task-notification') {
      const task = tasks.get(origin.runId);
      return {...(task ? commandWake(task.command, task.description, task.type) : {icon: '⚙', label: 'Background task'}), kind: 'task'};
    }
    return user;
  }
  function wakeOf(first, rows, end, tasks, history = false) {
    const user = rows.find(userText);
    return wakeFrom(headWake(first, history), user ? {icon: '💬', kind: 'you', label: firstLine(user.text)} : null, end, tasks);
  }
  // A message's start and end as its row in the rounds list previews them (paintRounds): its first and its last CLIP
  // characters. An item whose text stops short of the message's end carries the end itself (a lean row's textEnd, a
  // desktop row's facts), or end null when that end is unknown (a lean row from a server older than textEnd).
  const CLIP = 600;
  function clip(row) {
    const text = typeof row?.text === 'string' ? row.text : '';
    return {head: text.slice(0, CLIP), tail: row?.end === undefined ? text.slice(-CLIP) : typeof row.end === 'string' ? row.end.slice(-CLIP) : null};
  }
  // One message's reply and read key, shared by the pill, the list and the Programs rows' counts. Tool calls do not
  // disqualify its text. A partial message stays under way until it settles or its run ends. A labelled metadata row
  // (isMeta) is not prose: assistantText excludes it, so it never becomes the reply or the read key.
  function judge(rows, end) {
    // Typed items are content by their facts (shown, or genuine prose whatever the preview), never by a node; the phone's own items as before.
    const content = rows.filter(contentRow);
    const spoke = [...content].reverse().find(assistantText), final = spoke && !(spoke.partial && !end) ? spoke : null;
    const readKey = typeof spoke?.star?.key === 'string' ? spoke.star.key : null;
    return {content, final, spoke, readKey, readTime: readKey && Number.isFinite(spoke.time) ? spoke.time : null};
  }
  const contentRow = row => typed(row) ? row.shown === true || assistantText(row) || userText(row) : !!(row.node || row.shown);
  const outcomeOf = (end, final) => !end ? 'streaming' : final ? 'done' :
    end.turnEnd || end.receipt?.subtype || (end.receipt?.is_error ? 'error' : 'ended');
  const closesBefore = (row, history) => !!history && history !== 'opencode' && (row.kind === 'task' || userText(row));
  const closesAfter = (row, history, exact) => !!history &&
    (exact ? typeof row.turnEnd === 'string' : row.kind === 'assistant' && said(row.text) && !row.calls && !row.partial);
  const replyEnd = (row, closed) => assistantText(row) && (!row.partial || closed);

  // A persistent, height-balanced sequence of facts already read. Branch summaries compose in constant space:
  // lists of nodes and user previews are ropes, not recopied window-sized arrays. A changed range replaces leaves;
  // boundary searches and range summaries never visit an unchanged row or call its node getter.
  const chain = (left, right) => !left ? right : !right ? left : {left, right};
  function flatten(tree) {
    const out = [], stack = tree ? [tree] : [];
    while (stack.length) {
      const part = stack.pop();
      if (part.left) { stack.push(part.right, part.left); } else out.push(part.value);
    }
    return out;
  }
  function rowSummary(row) {
    const content = contentRow(row), spoke = content && assistantText(row) ? row : null, user = userText(row);
    return {first: row, last: row, contentFirst: content ? row : null, contentLast: content ? row : null,
      nonUser: content && row.kind !== 'user' ? row : null, spoke,
      user: user ? {icon: '💬', kind: 'you', label: firstLine(row.text)} : null,
      you: content && user ? {value: {seq: row.seq, uuid: row.uuid || null, time: row.time, star: row.star || null, ...clip(row)}} : null,
      nodes: row.node ? {value: row.node} : null, tools: row.calls || 0,
      min: Number.isFinite(row.time) ? row.time : Infinity, max: Number.isFinite(row.time) ? row.time : -Infinity};
  }
  function combine(a, b) {
    if (!a) return b; if (!b) return a;
    return {first: a.first, last: b.last, contentFirst: a.contentFirst || b.contentFirst,
      contentLast: b.contentLast || a.contentLast, nonUser: a.nonUser || b.nonUser, spoke: b.spoke || a.spoke,
      user: a.user || b.user, you: chain(a.you, b.you), nodes: chain(a.nodes, b.nodes), tools: a.tools + b.tools,
      min: Math.min(a.min, b.min), max: Math.max(a.max, b.max)};
  }
  function summaryOf(a, end, whole, tasks, history = false) {
    const spoke = a?.spoke, final = spoke && !(spoke.partial && !end) ? spoke : null;
    const readKey = typeof spoke?.star?.key === 'string' ? spoke.star.key : null;
    return {final, target: final || (end ? a?.contentLast : a?.nonUser || a?.contentFirst) || null, whole,
      readKey, readTime: readKey && Number.isFinite(spoke.time) ? spoke.time : null,
      you: flatten(a?.you), reply: spoke ? {...clip(spoke), seq: spoke.seq, uuid: spoke.uuid || null,
        time: spoke.time ?? null, star: spoke.star || null} : null,
      wake: wakeFrom(headWake(whole ? a?.first : null, history), a?.user, end, tasks),
      tools: a?.tools || 0, start: a && a.min !== Infinity ? a.min : null,
      end: Number.isFinite(end?.time) ? end.time : a && a.max !== -Infinity ? a.max : null,
      outcome: outcomeOf(end, final)};
  }
  function summarize(rows, end, whole, tasks, history = false) {
    return summaryOf(rows.reduce((a, row) => combine(a, rowSummary(row)), null), end, whole, tasks, history);
  }
  const sizeOf = tree => tree?.size || 0, heightOf = tree => tree?.height || 0;
  const flags = ['pre', 'post', 'reply', 'settled', 'partial', 'user', 'marker', 'task'];
  function leaf(item, history, exact) {
    const row = {...item}, reply = assistantText(row);
    return {row, size: 1, height: 1, summary: rowSummary(row), pre: +closesBefore(row, history),
      post: +(row.kind === 'result' || closesAfter(row, history, exact)), reply: +reply,
      settled: +(reply && !row.partial), partial: +(reply && !!row.partial), user: +userText(row),
      marker: +(typeof row.turnEnd === 'string'), task: +(row.kind === 'task')};
  }
  function branch(left, right) {
    if (!left) return right; if (!right) return left;
    const tree = {left, right, size: left.size + right.size, height: Math.max(left.height, right.height) + 1,
      summary: combine(left.summary, right.summary)};
    for (const flag of flags) tree[flag] = left[flag] + right[flag];
    return tree;
  }
  function joinTree(left, right) {
    if (!left) return right; if (!right) return left;
    if (heightOf(left) > heightOf(right) + 1) {
      const r = joinTree(left.right, right);
      if (heightOf(r) > heightOf(left.left) + 1)
        return branch(branch(left.left, r.left), r.right);
      return branch(left.left, r);
    }
    if (heightOf(right) > heightOf(left) + 1) {
      const l = joinTree(left, right.left);
      if (heightOf(l) > heightOf(right.right) + 1)
        return branch(l.left, branch(l.right, right.right));
      return branch(l, right.right);
    }
    return branch(left, right);
  }
  function cutTree(tree, at) {
    if (!tree) return [null, null];
    if (at <= 0) return [null, tree];
    if (at >= tree.size) return [tree, null];
    const n = sizeOf(tree.left);
    if (at < n) { const [a, b] = cutTree(tree.left, at); return [a, joinTree(b, tree.right)]; }
    if (at === n) return [tree.left, tree.right];
    const [a, b] = cutTree(tree.right, at - n); return [joinTree(tree.left, a), b];
  }
  function sliceTree(tree, from, to) { return cutTree(cutTree(tree, to)[0], from)[1]; }
  function spliceTree(tree, from, to, replacement) {
    const [prefix, rest] = cutTree(tree, from), suffix = cutTree(rest, to - from)[1];
    return joinTree(joinTree(prefix, replacement), suffix);
  }
  function makeTree(items, history, exact) {
    const leaves = Array.from(items, item => leaf(item, history, exact));
    const build = (from, to) => to <= from ? null : to - from === 1 ? leaves[from] :
      branch(build(from, (from + to) >>> 1), build((from + to) >>> 1, to));
    return build(0, leaves.length);
  }
  function atTree(tree, at) {
    if (!tree || at < 0 || at >= tree.size) return null;
    while (!tree.row) {
      const n = tree.left.size;
      if (at < n) tree = tree.left; else { at -= n; tree = tree.right; }
    }
    return tree.row;
  }
  function rowsOf(tree) {
    const out = [], stack = tree ? [tree] : [];
    while (stack.length) {
      const part = stack.pop();
      if (part.row) out.push(part.row); else stack.push(part.right, part.left);
    }
    return out;
  }
  // The first/last flagged position in a range. Unchanged branches are skipped by their cached count.
  function seekTree(tree, flag, from = 0, to = sizeOf(tree), backwards = false, base = 0) {
    if (!tree || !tree[flag] || to <= base || from >= base + tree.size) return -1;
    if (tree.row) return base;
    const n = base + tree.left.size;
    const a = backwards ? seekTree(tree.right, flag, from, to, true, n) : seekTree(tree.left, flag, from, to, false, base);
    return a >= 0 ? a : backwards ? seekTree(tree.left, flag, from, to, true, base) : seekTree(tree.right, flag, from, to, false, n);
  }
  function rankOf(tree, seq) {
    if (!tree) return 0;
    let rank = 0;
    while (!tree.row) {
      if (tree.left.summary.last.seq >= seq) tree = tree.left;
      else { rank += tree.left.size; tree = tree.right; }
    }
    return rank + (tree.row.seq < seq ? 1 : 0);
  }
  function runOf(tree, at) {
    const n = sizeOf(tree);
    at = Math.max(0, Math.min(at, n - 1));
    const pre = seekTree(tree, 'pre', 0, at + 1, true), post = seekTree(tree, 'post', 0, at, true);
    const from = Math.max(0, pre, post + 1);
    const before = seekTree(tree, 'pre', at + 1), after = seekTree(tree, 'post', at);
    if (before >= 0 && (after < 0 || before <= after))
      return {from, to: before, next: before, closeAt: before - 1, end: atTree(tree, before - 1)};
    if (after >= 0) {
      const row = atTree(tree, after);
      return {from, to: row.kind === 'result' ? after : after + 1, next: after + 1, closeAt: after, end: row};
    }
    return {from, to: n, next: n, closeAt: n, end: null};
  }
  function tailOf(tree) {
    const n = sizeOf(tree);
    if (!n || tree.summary.last.kind === 'result') return {from: n, whole: true};
    const run = runOf(tree, n - 1);
    if (run.end) return {from: n, whole: true};
    const reply = seekTree(tree, 'settled', run.from, n, true);
    return {from: reply >= 0 ? reply + 1 : run.from, whole: run.from > 0 || reply >= 0 || tree.summary.first.seq === 0};
  }
  // Both full and seam regrouping use these same run/reply boundaries and summaries. A group's trailing non-prose
  // rows can lie beyond a seam's reply boundary; its cached range summary composes them without rereading the rows.
  function groupsOf(tree, from = 0, through = sizeOf(tree) - 1) {
    const groups = [], n = sizeOf(tree);
    let cursor = from;
    const add = (start, stop, boundary, end, whole, run) => {
      const part = sliceTree(tree, start, stop), a = part?.summary;
      if (!a) return;
      const group = {first: a.first.seq, last: a.last.seq, boundary: atTree(tree, boundary)?.seq ?? end.seq,
        end, whole, aggregate: a, close: run.end, runFrom: atTree(tree, run.from)?.seq,
        head: headWake(whole ? a.first : null), user: a.user};
      Object.defineProperty(group, 'rows', {get: () => rowsOf(part)});
      groups.push(group);
    };
    while (cursor < n && cursor <= through) {
      const run = runOf(tree, cursor);
      if (atTree(tree, cursor).kind === 'result') { cursor++; continue; }
      const flag = run.end ? 'reply' : 'settled';
      let start = cursor, reply = seekTree(tree, flag, cursor, run.to);
      let whole = run.from > 0 || tree.summary.first.seq === 0 || seekTree(tree, flag, run.from, cursor, true) >= 0;
      while (reply >= 0 && reply <= through) {
        const row = atTree(tree, reply), next = seekTree(tree, flag, reply + 1, run.to);
        const tailUser = next < 0 && run.end && seekTree(tree, 'user', reply + 1, run.to) >= 0;
        const stop = next < 0 && run.end && !tailUser ? run.to : reply + 1;
        add(start, stop, reply, {...row, receipt: run.end?.receipt}, whole, run);
        start = reply + 1; whole = true; reply = next;
        if (stop === run.to) start = stop;
      }
      if (reply >= 0) break;
      if (run.end && run.closeAt <= through && start < run.to && seekTree(tree, 'user', start, run.to) >= 0)
        add(start, run.to, run.closeAt, run.end, whole, run);
      if (!run.end || run.closeAt > through) break;
      cursor = run.next;
    }
    return groups;
  }
  function lowerGroup(groups, seq, field = 'boundary') {
    let lo = 0, hi = groups.length;
    while (lo < hi) { const mid = (lo + hi) >>> 1; if (groups[mid][field] < seq) lo = mid + 1; else hi = mid; }
    return lo;
  }
  function insertGroup(groups, group) { groups.splice(lowerGroup(groups, group.boundary), 0, group); }
  function dropGroup(groups, group) {
    let at = lowerGroup(groups, group.boundary);
    while (at < groups.length && groups[at].boundary === group.boundary) {
      if (groups[at] === group) { groups.splice(at, 1); return; } at++;
    }
  }
  const taskOrigin = group => !group.head && group.close?.receipt?.origin?.kind === 'task-notification' ?
    group.close.receipt.origin.runId : null;
  function indexGroup(memo, group, add) {
    const alter = (map, key) => {
      if (key == null) return;
      let set = map.get(key);
      if (add) { if (!set) map.set(key, set = new Set()); set.add(group); }
      else { set?.delete(group); if (!set?.size) map.delete(key); }
    };
    alter(memo.carriers, group.id); alter(memo.taskGroups, taskOrigin(group));
    if (!group.head || !group.facts.final) {
      if (add) insertGroup(memo.closeGroups, group); else dropGroup(memo.closeGroups, group);
    }
  }
  function prepareGroup(group, ledger, history, epoch) {
    group.facts = summaryOf(group.aggregate, group.end, group.whole, ledger.tasks, history);
    group.head = headWake(group.whole ? group.aggregate.first : null, history);
    group.id = group.facts.readKey || group.end.uuid || 'seq:' + epoch + ':' + group.end.seq;
    group.node = group.facts.target?.node || null; group.nodes = flatten(group.aggregate.nodes);
    return group;
  }
  function compositeTree(window, outline, lo, hi) {
    if (!outline) return {tree: window, offset: 0};
    const prefix = cutTree(outline, rankOf(outline, lo))[0], suffix = cutTree(outline, rankOf(outline, hi + 1))[1];
    return {tree: joinTree(joinTree(prefix, window), suffix), offset: sizeOf(prefix)};
  }
  const closeKey = run => {
    const r = run?.end, origin = r?.receipt?.origin;
    return [!!r, origin?.kind, origin?.runId, r?.turnEnd, r?.receipt?.subtype, !!r?.receipt?.is_error].join('\u0001');
  };
  function boundaryAfter(tree, from) {
    const n = sizeOf(tree), at = Math.max(0, Math.min(from, n - 1)), run = runOf(tree, at);
    const reply = seekTree(tree, run.end ? 'reply' : 'settled', at, run.to);
    return reply >= 0 ? reply : run.end ? run.closeAt : n - 1;
  }
  // Only changed stretches are read here. The old/new trees locate boundaries, removed groups and the run-close
  // dependencies by cached positions. History's removed resident stretch is now the outline's node-less stretch.
  function seamPlan(memo, items, seam, history, exact, joined) {
    let window = memo.window;
    for (const stretch of [...seam.stretches].reverse())
      window = spliceTree(window, stretch.oldStart, stretch.oldEnd, makeTree(items.slice(stretch.start, stretch.end), history, exact));
    let combined = compositeTree(window, joined ? memo.outlineTree : null, seam.bounds.lowest, seam.bounds.highest);
    let tree = combined.tree;
    if (!tree) return null;
    const regions = [], dependencies = [], anchors = new Set();
    const n = sizeOf(tree);
    const preceding = seq => {
      const at = lowerGroup(memo.groups, seq) - 1;
      return at >= 0 ? rankOf(tree, memo.groups[at].first) : 0;
    };
    for (const stretch of seam.stretches) {
      const oldFirst = atTree(memo.window, stretch.oldStart), oldLast = atTree(memo.window, stretch.oldEnd - 1);
      const first = atTree(window, stretch.start), last = atTree(window, stretch.end - 1);
      const starts = [oldFirst?.seq, first?.seq].filter(Number.isSafeInteger);
      const ends = [stretch.oldEnd > stretch.oldStart ? oldLast?.seq : null,
        stretch.end > stretch.start ? last?.seq : null].filter(Number.isSafeInteger);
      if (!starts.length) starts.push(tree.summary.last.seq + 1);
      const a = Math.min(...starts), b = ends.length ? Math.max(...ends) : a;
      let from = Math.min(n - 1, preceding(a)), through = boundaryAfter(tree, rankOf(tree, b));
      // An added reply boundary can split the memo group containing the replacement. Keep its other half in
      // the region too, through the first new boundary at or beyond that group's former end.
      const containing = memo.groups[lowerGroup(memo.groups, b)];
      if (containing && containing.first <= b)
        through = Math.max(through, boundaryAfter(tree, rankOf(tree, containing.boundary)));
      // A new head changes the old first group's whole fact too: a prepend reaches the first boundary after
      // the old head, even when the prepended page itself contains a receipt.
      if (stretch.oldStart === 0 && stretch.oldEnd === 0 && stretch.end > stretch.start)
        through = Math.max(through, boundaryAfter(tree, combined.offset + stretch.end));
      for (const [root, at] of [[memo.window, stretch.oldStart], [memo.window, stretch.oldEnd],
        [window, stretch.start], [window, stretch.end]]) {
        const row = atTree(root, at), before = atTree(root, at - 1);
        if (row) anchors.add(row.seq); if (before) anchors.add(before.seq);
      }
      regions.push({from, through, oldLo: a, oldHi: b});
    }
    for (const seq of anchors) {
      const oldAt = Math.min(sizeOf(memo.tree) - 1, rankOf(memo.tree, seq));
      const newAt = Math.min(n - 1, rankOf(tree, seq));
      const oldRun = runOf(memo.tree, oldAt), newRun = runOf(tree, newAt);
      if (closeKey(oldRun) !== closeKey(newRun)) {
        dependencies.push({lo: Math.min(atTree(memo.tree, oldRun.from)?.seq ?? seq, atTree(tree, newRun.from)?.seq ?? seq),
          hi: Math.max(atTree(memo.tree, Math.max(oldRun.from, oldRun.to - 1))?.seq ?? seq,
            atTree(tree, Math.max(newRun.from, newRun.to - 1))?.seq ?? seq)});
      }
      if (!!oldRun.end !== !!newRun.end) {
        const oldPartial = seekTree(memo.tree, 'partial', oldRun.from, oldRun.to);
        const newPartial = seekTree(tree, 'partial', newRun.from, newRun.to);
        const partialSeqs = [oldPartial >= 0 ? atTree(memo.tree, oldPartial).seq : null,
          newPartial >= 0 ? atTree(tree, newPartial).seq : null].filter(Number.isSafeInteger);
        if (partialSeqs.length) {
          const from = preceding(Math.min(...partialSeqs));
          // The affected close belongs to the region nearest this changed anchor.
          const region = regions.find(r => seq >= r.oldLo && seq <= r.oldHi + 1) || regions.at(-1);
          if (region) region.from = Math.min(region.from, from);
        }
      }
    }
    regions.sort((a, b) => a.from - b.from);
    const merged = [];
    for (const region of regions) {
      const prev = merged.at(-1);
      if (prev && region.from <= prev.through + 1) {
        prev.through = Math.max(prev.through, region.through);
        prev.oldLo = Math.min(prev.oldLo, region.oldLo); prev.oldHi = Math.max(prev.oldHi, region.oldHi);
      } else merged.push({...region});
    }
    // Refresh region leaves through the actual resident items, never through an unchanged neighbour's getter.
    for (const region of merged) {
      const from = Math.max(0, region.from - combined.offset), to = Math.min(items.length, region.through + 1 - combined.offset);
      if (to > from) window = spliceTree(window, from, to, makeTree(items.slice(from, to), history, exact));
    }
    combined = compositeTree(window, joined ? memo.outlineTree : null, seam.bounds.lowest, seam.bounds.highest); tree = combined.tree;
    return {tree, window, regions: merged, dependencies};
  }
  // @beacon[
  //   id=opc-pane@splitRounds,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The one round definition for both devices and unread counts: the indexed run and reply boundaries shared with seam regrouping give every genuine prose reply its own round, even beside calls. Receipts and History markers settle runs; partial replies end groups only in closed runs. Cached range summaries retain trailing tools and ordered user messages. C2 facts decide prose; untyped phone items keep their text rule; native shell and skill notices name their wake.,
  // ]
  function split(all, history, exact) {
    const tree = makeTree(all, history, exact), tail = tailOf(tree);
    return {groups: groupsOf(tree), rows: rowsOf(sliceTree(tree, tail.from, sizeOf(tree))), whole: tail.whole};
  }
  // @beacon[
  //   id=opc-pane@unreadRounds,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Counts unread assistant messages through the pill's own split and judge over a whole node-less outline: text beside tool calls counts too, metadata and textless rows do not, and a metadata row never supplies the read key. Each distinct existing message item key uses its latest represented time with reads.isRead, exactly as the shared ledger; partial tails and messages without keys never count. Equals the Rounds pill for the same rows and marks. No ledger or request of its own.,
  // ]
  function unread(items, {history = null, reads = null} = {}) {
    if (typeof reads?.isRead !== 'function' || !Array.isArray(items)) return 0;
    const exact = history === 'opencode' && items.some(item => typeof item.turnEnd === 'string');
    const replies = new Map();
    for (const group of split(items, history, exact).groups) {
      const {readKey, readTime} = judge(group.rows, group.end);
      if (readKey) replies.set(readKey, readTime);
    }
    let total = 0;
    for (const [key, time] of replies) if (reads.isRead(key, time) === false) total++;
    return total;
  }
  // One conversation's rounds, kept by its existing message item key, else its row uuid (never result_index),
  // in this page's memory only: a handful of conversations, the least recent forgotten first.
  function ledgerOf(key) {
    let ledger = ledgers.get(key);
    if (ledger) ledgers.delete(key); else ledger = {entries: new Map(), tasks: new Map(), epochs: []};
    ledgers.set(key, ledger);
    while (ledgers.size > LEDGERS) ledgers.delete(ledgers.keys().next().value);
    return ledger;
  }
  // @beacon[
  //   id=opc-pane@createSeenTracker,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The shared rounds and read state for both devices' pills: each assistant message with text is a round, even with calls. Explicit marks alone decide each completed message's read state by its existing item key; scrolling, jumping, Following and reloads never mark it. The row-level observer tracks only new arrivals in the unfinished tail for the amber cue and pulse; quiet clears that cue. Node-less outlines feed the same ledger. Without IntersectionObserver it is inert. Rows register in two synchronous phases: attach(node) only writes (it creates or re-appends the row's end sentinel and observes it once, reading no geometry and changing no seen state); track(node) attaches if needed and then samples exactly as the single call always did. A row attached but not yet tracked is untracked for isSeen and round positions.,
  // ]
  function createSeenTracker(viewport, {onChange, isFinal, displayed} = {}) {
    const IO = viewport?.ownerDocument?.defaultView?.IntersectionObserver;
    if (typeof IO !== 'function') return inert;
    const doc = viewport.ownerDocument, win = doc.defaultView, records = new WeakMap(), owners = new WeakMap(), unseen = new Set();
    // The conversation is on the screen: the page visible, the scroller rendered (not a maximized panel's hidden chat,
    // another tab, the desktop's hidden 💬), in a frame the frame rendered, and nothing of the page's own over it
    // (displayed: the phone's rounds sheet). Nothing becomes seen otherwise.
    const rendered = () => !doc.hidden && viewport.getClientRects().length > 0 &&
      !(win.frameElement && !win.frameElement.getClientRects().length);
    const shown = displayed ? () => rendered() && !!displayed() : rendered;
    function endInView(record) {
      const end = record.end;
      if (!end.isConnected || !end.getClientRects().length) return false;
      const r = end.getBoundingClientRect(), v = viewport.getBoundingClientRect();
      return r.top <= v.bottom + SLACK && r.bottom >= v.top;
    }
    // Where a tracked row's end is now: above, below or in the viewport; null when it is not rendered, or when the row
    // is attached but not yet sampled (an attached-only row is untracked here, and its sentinel is not read).
    function where(node) {
      const record = node.isConnected && records.get(node), end = record?.sampled && record.end;
      if (!end || !end.getClientRects().length) return null;
      const r = end.getBoundingClientRect(), v = viewport.getBoundingClientRect();
      return r.top > v.bottom + SLACK ? 'below' : r.bottom < v.top ? 'above' : 'in';
    }
    function markSeen(node) {
      const record = records.get(node);
      record.height = node.offsetHeight; record.viewed = true;
      return unseen.delete(node);
    }
    // A queued entry can be older than the row's latest growth: the end must still be in view.
    const observer = new IO(entries => {
      let changed = false;
      if (!shown()) return;
      for (const entry of entries) {
        const node = entry.isIntersecting ? owners.get(entry.target) : null;
        if (node && unseen.has(node) && endInView(records.get(node))) changed = markSeen(node) || changed;
      }
      if (changed) onChange?.();
    }, {root: viewport, rootMargin: `0px 0px ${SLACK}px 0px`});
    // Attach a row node after it is written (and again after any write that may displace its sentinel): DOM writes
    // only. The first call creates the row's zero-height end sentinel, records it and observes it once; a later call
    // only re-appends that same sentinel when it is no longer last. It reads no geometry and changes no seen state, so
    // an attached row stays untracked until its first track.
    function attach(node) {
      const record = records.get(node);
      if (!record) {
        const end = node.ownerDocument.createElement('i');
        end.className = 'seen-end'; end.setAttribute('aria-hidden', 'true');
        records.set(node, {end, version: null, height: 0, viewed: false, sampled: false}); owners.set(end, node);
        node.append(end); observer.observe(end);
        return;
      }
      if (node.lastChild !== record.end) node.append(record.end);
    }
    // Sample a row node after it is rendered (and again after every repaint of it): attaches it if needed, then
    // answers whether the row has just become unseen (new material arrived). live: it arrived from the live tail; it is
    // new unless its end is on a displayed screen now (viewed). Anything else a read brings is born seen (not viewed).
    // A row's first track is its first sample whatever its version (sampled, not version, decides); later ones compare.
    function track(node, {live = false, version = ''} = {}) {
      attach(node);
      const record = records.get(node);
      if (!record.sampled) {
        record.sampled = true; record.version = version;
        if (live && !(shown() && endInView(record))) { unseen.add(node); return true; }
        record.height = node.offsetHeight; record.viewed = live;
        return false;
      }
      if (version === record.version) return false;
      record.version = version;
      if (unseen.has(node)) return false;
      if (live && node.offsetHeight > record.height + 1 && !(shown() && endInView(record))) { unseen.add(node); record.viewed = false; return true; }
      record.height = node.offsetHeight;
      return false;
    }
    // The row-level cue of the round under way goes quiet (Mark all read): every new row counts as seen. No round's
    // read state is touched here: only reads.set / setMany change that.
    function quiet() {
      for (const node of unseen) if (node.isConnected) markSeen(node);
      unseen.clear();
    }
    const isSeen = node => !!records.get(node)?.sampled && !unseen.has(node);  // an attached-only row is not seen yet
    // Unseen rows whose end is still under the viewport (count), and how many of those are final replies (the page's
    // own classification, read now); a hidden row is not counted, and a row no longer in the page is dropped. An unseen
    // row whose end is on a displayed screen right now is marked seen here too, so a frame the observer has not
    // reported yet (or a browser that throttles it) never leaves a seen row counted. Cost: the unseen rows only.
    function tally() {
      if (!unseen.size) return {count: 0, final: 0};
      const v = viewport.getBoundingClientRect(), bottom = v.bottom + SLACK, on = shown();
      let count = 0, final = 0;
      for (const node of unseen) {
        if (!node.isConnected) { unseen.delete(node); continue; }
        const end = records.get(node).end;
        if (!end.getClientRects().length) continue;
        const r = end.getBoundingClientRect();
        if (r.top > bottom) { count++; if (isFinal?.(node)) final++; } else if (on && r.bottom >= v.top) markSeen(node);
      }
      return {count, final};
    }
    const below = () => tally().count;
    // @beacon[
    //   id=opc-pane@seenRounds,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=The one message-round ledger for desktop and phone, live and History. Explicit marks alone determine unread positions and controls follow the represented reply. Exact repeats regroup nothing, and neither does a usable seam with no stretch (a rebuilt membership that changed nothing): it reuses the memo, and version moves by one. An ascending patch seam reads only its previous-group-to-next-boundary regions; persistent row summaries reuse the rest, with indexed run-close, task-wake and shared-entry refreshes. Cleanup reaches removed carriers and retained entries at newly present positions through the ledger's epoch and position index. Join transitions, live joins, new outlines, changed task or History modes and unusable seams regroup fully. Every nonrepeat advances version; repeats advance it only when the listed read state or live round changes.,
    // ]
    // end: the items reach the conversation's newest row; a window that stops short (⤒ First, a turn or round read around
    // its position) has no round under way, its last rows' receipt being beyond it. outline: {epoch, end, items}, the
    // conversation's rows from its first up to end (exclusive) as node-less items (the page's own item shape, shown on a
    // displayed row), read from lean pages (History: ordinary pages); once per live outline object, on every History
    // recount, and only when it reaches the window (no gap). Its rows outside the window join the window's in order.
    // history: null for live readers, otherwise the archived backend (claude/opencode). Stored OpenCode end markers
    // delimit run metadata; marker-less bodies use the old run heuristic. Each message is a round in either case.
    // reads: the round-reads client (marks.js) for a Manager conversation, else null (nothing is unread).
    function rounds(key, items, {epoch = null, tasks = [], end = true, outline = null, history = null, reads = null,
      seam = null, membership = items} = {}) {
      tally();  // the round under way: whatever of it is on screen now is no longer new
      const ledger = ledgerOf(key), on = shown(), store = reads && !reads.gone?.() && (reads.available || reads.status?.() === 'error' || reads.status?.() === 'unavailable') ? reads : null;
      // An exact repeat (the same window array and element references, outline object, epoch, end, History mode and
      // task facts) regroups nothing: callers replace their items array when the conversation grows, so the window,
      // its grouping and the task labels are the same. Only the read marks are judged again, over the memoized list.
      const ids = taskKey(tasks), input = ledger.input;
      const repeat = !!input && input.items === items && input.epoch === epoch &&
        input.end === end && input.history === history && input.outline === outline &&
        input.tasks === ids && input.length === items.length &&
        input.elements.every((element, i) => element === items[i]);
      // A rebuilt membership that changed nothing (a usable seam with no stretch over the memo call's own membership,
      // at the same epoch, end, History mode, outline object and task facts, joining as the memo call did) reuses the
      // memo as a repeat does: it reads no item and records the new array; version moves by one below.
      const unchanged = !repeat && !!input && !!ledger.memo && !!seam && seam.previous === input.membership &&
        seam.stretches.length === 0 && items.length === input.length && input.epoch === epoch && input.end === end &&
        input.history === history && input.outline === outline && input.tasks === ids &&
        (!!outline && (history || outline !== ledger.outline) && outline.epoch === epoch && outline.end >= ledger.memo.lo) ===
          ledger.memo.joined && !(ledger.memo.joined && !history);
      let list, lo, hi;
      if (repeat || unchanged) ({list, lo, hi} = ledger.memo);
      if (unchanged) ledger.input = {...input, items, membership, elements: items.slice(), length: items.length};
      else if (!repeat) {
        const prior = ledger.memo;
        let incremental = !!input && !!prior && !!seam?.bounds?.ascending && seam.previous === input.membership &&
          seam.stretches.length > 0 && input.epoch === epoch && input.history === history && input.outline === outline &&
          input.tasks === ids && items.length > 0 && prior.ascending;
        let joined, plan;
        if (incremental) {
          lo = seam.bounds.lowest; hi = seam.bounds.highest;
          joined = !!outline && (history || outline !== ledger.outline) && outline.epoch === epoch && outline.end >= lo;
          incremental = joined === prior.joined && !(joined && !history);
          if (incremental) {
            plan = seamPlan(prior, items, seam, history, !!ledger.historyExact, joined);
            if (history === 'opencode' && !ledger.historyExact && plan?.tree?.marker) incremental = false;
            if (input.end !== end && !plan?.regions.some(region => region.through === sizeOf(plan.tree) - 1 &&
              region.from <= tailOf(plan.tree).from)) incremental = false;
          }
        }
        if (history && ledger.historyEpoch !== epoch) {
          ledger.entries.clear(); ledger.at = new Map(); ledger.historyEpoch = epoch; ledger.historyExact = false;
        }
        if (epoch !== null && !ledger.epochs.includes(epoch)) ledger.epochs.push(epoch);
        for (const task of tasks) if (typeof task?.run_id === 'string' && task.run_id)
          ledger.tasks.set(task.run_id, {description: task.description || task.tool_input?.description || '', command: task.tool_input?.command || '', type: task.task_type});
        ledger.orders ||= new WeakMap(); ledger.nextOrder ||= 0; ledger.at ||= new Map();
        // Every info write and deletion keeps the retained population indexed by epoch and position, in both paths.
        const placeKey = entry => entry.info.epoch + ':' + entry.info.seq;
        const place = entry => {
          const key = placeKey(entry); let entries = ledger.at.get(key);
          if (!entries) ledger.at.set(key, entries = new Set());
          entries.add(entry);
        };
        const unplace = entry => {
          if (!entry?.info) return;
          const key = placeKey(entry), entries = ledger.at.get(key);
          entries?.delete(entry); if (entries && !entries.size) ledger.at.delete(key);
        };
        const entryFor = id => {
          let entry = ledger.entries.get(id);
          if (!entry) {
            ledger.entries.set(id, entry = {id, read: null, info: null});
            ledger.orders.set(entry, ledger.nextOrder++);
          }
          return entry;
        };
        const write = group => {
          const facts = group.facts, entry = entryFor(group.id);
          if (!entry.info || group.whole || !entry.info.whole) {
            unplace(entry);
            entry.info = {...facts, final: !!facts.final, target: undefined, star: facts.reply?.star || null,
              seq: facts.target?.seq ?? group.end.seq, uuid: facts.target?.uuid || null, receipt: group.end.seq, epoch};
            place(entry);
          }
          entry.node = group.node; entry.nodes = group.nodes;
          // A finished round's rows are no longer the round under way's: their row-level cue ends with it.
          for (const node of entry.nodes) if (unseen.has(node)) markSeen(node);
          return entry;
        };
        const compare = (a, b) => ledger.epochs.indexOf(a.info.epoch) - ledger.epochs.indexOf(b.info.epoch) ||
          a.info.receipt - b.info.receipt || ledger.orders.get(a) - ledger.orders.get(b);
        const addTasks = (tree, added) => {
          for (let at = seekTree(tree, 'task'); at >= 0; at = seekTree(tree, 'task', at + 1)) {
            const row = atTree(tree, at);
            if (typeof row.runId === 'string' && row.runId && !ledger.tasks.has(row.runId)) {
              ledger.tasks.set(row.runId, {description: taskLabel(row.text), command: '', type: null});
              added?.add(row.runId);
            }
          }
        };
        let memo;
        if (!incremental || !plan) {
          const windowRows = Array.from(items, item => ({...item})), seqs = windowRows.map(item => item.seq).filter(Number.isSafeInteger);
          lo = seqs.length ? Math.min(...seqs) : Infinity; hi = seqs.length ? Math.max(...seqs) : -Infinity;
          let all = windowRows, outlineRows = null;
          joined = !!outline && (history || outline !== ledger.outline) && outline.epoch === epoch && outline.end >= lo;
          if (joined) {
            ledger.outline = outline; outlineRows = Array.from(outline.items, item => ({...item}));
            all = [...outlineRows.filter(item => item.seq < lo || item.seq > hi), ...windowRows].sort((a, b) => a.seq - b.seq);
          }
          const exact = history === 'opencode' && (ledger.historyExact || all.some(item => typeof item.turnEnd === 'string'));
          if (exact && !ledger.historyExact) { ledger.entries.clear(); ledger.at = new Map(); ledger.historyExact = true; }
          const tree = makeTree(all, history, exact), window = makeTree(windowRows, history, exact);
          addTasks(tree);
          const groups = groupsOf(tree).map(group => prepareGroup(group, ledger, history, epoch));
          memo = {tree, window, outlineTree: outlineRows && makeTree(outlineRows, history, exact), groups,
            carriers: new Map(), closeGroups: [], taskGroups: new Map(), joined,
            ascending: windowRows.every((row, i) => Number.isSafeInteger(row.seq) && (!i || row.seq > windowRows[i - 1].seq))};
          const loaded = new Set(), present = new Set(all.map(item => item.seq));
          for (const group of groups) { indexGroup(memo, group, true); loaded.add(write(group)); }
          for (const [id, entry] of ledger.entries) if (!loaded.has(entry)) {
            if (entry.info.epoch === epoch && present.has(entry.info.seq)) { unplace(entry); ledger.entries.delete(id); }
            else { entry.node = null; entry.nodes = []; }
          }
          list = [...ledger.entries.values()].filter(entry => entry.info).sort(compare);
        } else {
          memo = {...prior, tree: plan.tree, window: plan.window, joined, ascending: true};
          const touched = new Set(), removedGroups = new Set(), newGroups = [], addedTasks = new Set();
          for (const region of plan.regions) {
            const low = Math.min(region.oldLo, atTree(plan.tree, region.from).seq);
            const high = Math.max(region.oldHi, atTree(plan.tree, region.through).seq);
            // Groups are ordered by their boundary; their cached first/last positions include trailing carriers.
            let at = Math.max(0, lowerGroup(memo.groups, low) - 1);
            for (; at < memo.groups.length && memo.groups[at].first <= high; at++) {
              const group = memo.groups[at];
              if (group.last >= low || group.boundary >= low) removedGroups.add(group);
            }
            const part = sliceTree(plan.tree, region.from, region.through + 1);
            addTasks(part, addedTasks);
            newGroups.push(...groupsOf(plan.tree, region.from, region.through));
          }
          // Indexes are retained and only their changed groups are altered.
          memo.groups = prior.groups.slice();
          for (const group of removedGroups) {
            touched.add(group.id); indexGroup(memo, group, false); dropGroup(memo.groups, group);
          }
          for (const group of newGroups) {
            prepareGroup(group, ledger, history, epoch); touched.add(group.id);
            indexGroup(memo, group, true); insertGroup(memo.groups, group);
          }
          const refresh = new Set();
          for (const range of plan.dependencies) {
            for (let at = lowerGroup(memo.closeGroups, range.lo); at < memo.closeGroups.length &&
              memo.closeGroups[at].first <= range.hi; at++) refresh.add(memo.closeGroups[at]);
          }
          for (const id of addedTasks) for (const group of memo.taskGroups.get(id) || []) refresh.add(group);
          const sameWake = (a, b) => a === b || !!a && !!b && a.icon === b.icon && a.kind === b.kind && a.label === b.label;
          for (const group of refresh) {
            const run = runOf(plan.tree, rankOf(plan.tree, group.first));
            const wake = wakeFrom(group.head, group.aggregate.user, {receipt: run.end?.receipt}, ledger.tasks);
            const outcome = group.facts.final ? group.facts.outcome : outcomeOf(run.end, null);
            const moved = !sameWake(group.facts.wake, wake) || group.facts.outcome !== outcome;
            indexGroup(memo, group, false); group.close = run.end; indexGroup(memo, group, true);
            if (moved) { group.facts = {...group.facts, wake, outcome}; touched.add(group.id); }
          }
          list = prior.list.slice();
          const position = entry => {
            let a = 0, b = list.length;
            while (a < b) { const m = (a + b) >>> 1; if (compare(list[m], entry) < 0) a = m + 1; else b = m; }
            return a;
          };
          // Replay every carrying group in order, including untouched carriers of a shared native item key.
          for (const id of touched) {
            const was = ledger.entries.get(id);
            if (was?.info) { const at = position(was); if (list[at] === was) list.splice(at, 1); }
            const carriers = [...(memo.carriers.get(id) || [])].sort((a, b) => a.boundary - b.boundary);
            if (carriers.length) for (const group of carriers) write(group);
            else if (was) {
              const at = rankOf(plan.tree, was.info.seq);
              if (was.info.epoch === epoch && atTree(plan.tree, at)?.seq === was.info.seq) { unplace(was); ledger.entries.delete(id); }
              else { was.node = null; was.nodes = []; }
            }
            const entry = ledger.entries.get(id);
            if (entry?.info) list.splice(position(entry), 0, entry);
          }
          // Invariant I already excludes unproduced entries at positions in the memo's all. Set (B) therefore
          // probes only changed-stretch positions newly in all, reaching retained entries with no former carrier.
          for (const stretch of seam.stretches) for (let at = stretch.start; at < stretch.end; at++) {
            const seq = atTree(plan.window, at)?.seq;
            if (!Number.isSafeInteger(seq) || atTree(prior.tree, rankOf(prior.tree, seq))?.seq === seq) continue;
            for (const entry of [...(ledger.at.get(epoch + ':' + seq) || [])]) {
              if (touched.has(entry.id) || memo.carriers.get(entry.id)?.size) continue;
              const index = position(entry); if (list[index] === entry) list.splice(index, 1);
              unplace(entry); ledger.entries.delete(entry.id);
            }
          }
        }
        const tailRange = tailOf(memo.tree), tailTree = sliceTree(memo.tree, tailRange.from, sizeOf(memo.tree));
        const retainedTail = incremental && plan && input.end === end &&
          !plan.regions.some(region => region.through >= tailRange.from) && prior.tailFirst === tailTree?.summary.first.seq;
        const tail = retainedTail ? prior.tail : !history && end && tailTree ?
          summaryOf(tailTree.summary, null, tailRange.whole, ledger.tasks) : null;
        const live = tail?.target ? tail : null;
        memo.list = list; memo.lo = lo; memo.hi = hi; memo.tail = tail; memo.tailFirst = tailTree?.summary.first.seq;
        memo.tailNodes = retainedTail ? prior.tailNodes : flatten(tailTree?.summary.nodes);
        memo.liveOut = retainedTail ? prior.liveOut : live && {...live, final: !!live.final, target: undefined,
          node: live.target.node, seq: live.target.seq, uuid: live.target.uuid || null, epoch};
        ledger.input = {items, membership, elements: items.slice(), length: items.length, epoch, end, history, outline, tasks: ids};
        ledger.memo = memo;
      }
      let above = 0, below = 0, total = 0, first = null; const loose = [];
      for (const entry of list) {
        // Dan's explicit marks alone decide (the store's default rule for a round he never marked).
        entry.read = store && entry.info.readKey ? store.isRead(entry.info.readKey, entry.info.readTime) : null;
        if (entry.read !== false) continue;
        total++; first = first || entry;
        const at = entry.node ? where(entry.node) : null;
        if (at === 'above') above++; else if (at === 'below') below++;
        else if (!entry.node) (entry.info.epoch !== epoch || entry.info.seq < lo ? above++ : below++);
        else if (at !== 'in') loose.push(entry);  // loaded but not on a displayed screen (a hidden view, Tools only); on screen: neither
      }
      if (loose.length && on) {
        const v = viewport.getBoundingClientRect();
        const top = rowsOf(ledger.memo.window).find(({node}) => node?.isConnected && node.getClientRects().length && node.getBoundingClientRect().bottom > v.top);
        for (const entry of loose) if (top && entry.info.seq < top.seq) above++; else below++;
      }
      const live = ledger.memo.liveOut, judged = ledger.judged;
      const fresh = !!live && ledger.memo.tailNodes.some(node => unseen.has(node));
      const working = fresh && ledger.memo.tailNodes.some(node => unseen.has(node) && where(node) === 'below');
      // The list version moves on a new or regrouped call, and on a repeat only when the listed rounds could have changed.
      const moved = !repeat || !judged || (first?.id ?? null) !== judged.first || !!live !== judged.live ||
        list.some(entry => !judged.reads.has(entry) || judged.reads.get(entry) !== entry.read);
      if (moved) ledger.version = (ledger.version || 0) + 1;
      ledger.judged = {first: first?.id ?? null, live: !!live, reads: new Map(list.map(entry => [entry, entry.read]))};
      return {above, below, total, streaming: !!live, working, fresh, first: first?.id ?? null, rounds: list, version: ledger.version,
        live};
    }
    // @beacon[
    //   id=opc-pane@notedPlaces,
    //   slice_labels=opc-pane,opc-rounds,
    //   kind=ast,
    //   comment=The pill's yellow notes badge counts (both pages): how many of the conversation's entries (messages and tool calls) carry an item note (notes: opcItemStars, starred or not, its noted() list), above the conversation's screen, on it and below it. An entry is the conversation's when its item key's session part is one the window or the outline carries; it is placed by its row on the page (by layout; one not laid out, by position against the first row on screen), else by its row in the outline (by position against the window), else, known only to the ★ store (an outline not read yet, a conversation that reads none), by its time against the window's first row. A message spread over several rows counts once (on screen when any part is or it spans the screen). Display only: no request, no read state; null without a notes store.,
    // ]
    function noted(items, {epoch = null, outline = null, notes = null} = {}) {
      if (!notes?.available || typeof notes.noted !== 'function' || typeof notes.noteOf !== 'function') return null;
      const index = outlineIndex(outline && outline.epoch === epoch ? outline : null), prefixes = new Set(index.prefixes);
      let lo = Infinity, hi = -Infinity, start = Infinity;
      for (const item of items) {
        if (Number.isSafeInteger(item.seq)) { lo = Math.min(lo, item.seq); hi = Math.max(hi, item.seq); }
        if (Number.isFinite(item.time)) start = Math.min(start, item.time);
        for (const key of keysOf(item)) prefixes.add(sessionOf(key));
      }
      const listed = [...notes.noted()].filter(entry => prefixes.has(sessionOf(entry.key)));
      const counts = {above: 0, here: 0, below: 0, total: listed.length};
      if (!listed.length) return counts;
      const v = viewport.getBoundingClientRect(), wanted = new Set(listed.map(entry => entry.key)), placed = new Map();
      let top;  // the first row on screen's position (loose rows are placed against it), read once when needed
      const placeOf = item => {
        const node = item.node;
        if (node?.isConnected && node.getClientRects().length) {
          const r = node.getBoundingClientRect();
          return r.bottom <= v.top + 1 ? 'above' : r.top >= v.bottom - 1 ? 'below' : 'in';
        }
        if (top === undefined) top = items.find(each => each.node?.isConnected && each.node.getClientRects().length &&
          each.node.getBoundingClientRect().bottom > v.top + 1)?.seq ?? null;
        return top === null || !Number.isSafeInteger(item.seq) ? 'in' : item.seq < top ? 'above' : 'below';
      };
      for (const item of items) for (const key of keysOf(item)) if (wanted.has(key)) {
        const at = placeOf(item), was = placed.get(key);
        placed.set(key, !was || was === at ? at : 'in');  // parts above and below: it spans the screen
      }
      for (const {key, time} of listed) {
        const range = index.at.get(key);
        const at = placed.get(key) || (range ? (range.lo < lo ? 'above' : 'below') : Number.isFinite(time) && Number.isFinite(start) && time >= start ? 'below' : 'above');
        if (at === 'above') counts.above++; else if (at === 'below') counts.below++; else counts.here++;
      }
      return counts;
    }
    return Object.freeze({enabled: true, attach, track, quiet, isSeen, below, tally, rounds, noted});
  }
  // A row's item keys (its own message's and its tool calls'), and the session part of a key ("item:<session>@").
  const keysOf = item => Array.isArray(item?.keys) ? item.keys : typeof item?.star?.key === 'string' ? [item.star.key] : [];
  const sessionOf = key => typeof key === 'string' ? key.slice(0, key.indexOf('@') + 1) : '';
  // An outline's keyed rows, once per outline object (a new one comes with each growth): every key's first and last
  // position and the session parts its keys carry.
  const indexes = new WeakMap(), NO_INDEX = Object.freeze({prefixes: [], at: new Map()});
  function outlineIndex(outline) {
    if (!outline || !Array.isArray(outline.items)) return NO_INDEX;
    let index = indexes.get(outline);
    if (!index) {
      const at = new Map(), prefixes = new Set();
      for (const item of outline.items) for (const key of keysOf(item)) {
        prefixes.add(sessionOf(key));
        const range = at.get(key);
        if (!range) at.set(key, {lo: item.seq, hi: item.seq}); else { range.lo = Math.min(range.lo, item.seq); range.hi = Math.max(range.hi, item.seq); }
      }
      indexes.set(outline, index = {prefixes: [...prefixes], at});
    }
    return index;
  }
  // The pill's lit states, per ROUND: red (data-unseen="final") while any completed round is unread (D2: wherever it
  // is), the accent amber (data-unseen="true") while none is unread but the streaming round has new rows below, else
  // plain (the pages' grey "Rounds": the pill stays on screen to open the rounds list). Its label counts unread completed
  // rounds above (↑N), on screen (●N) and below (↓N), and ⋯ while a round streams in; compact (no layout: the phone's
  // maximized text box, the conversation not on screen) counts them all as "N unread", ⋯ while one streams in, amber while
  // only that round has new rows. Turning red pulses on its own. aria-label and title say the counts and that a tap opens
  // the rounds list. The click (opening the rounds list) is the page's.
  const onScreen = s => Math.max(0, s.total - s.above - s.below);
  function paintBadge(button, rounds, plain, {compact = false} = {}) {
    const s = rounds || none, done = s.total, here = onScreen(s), parts = [];
    if (compact) { if (s.total) parts.push(s.total + ' unread'); }
    else { if (s.above) parts.push('↑' + s.above); if (here) parts.push('●' + here); if (s.below) parts.push('↓' + s.below); }
    if (s.streaming) parts.push(parts.length || compact ? '⋯' : '⋯ ↓');
    const label = parts.length ? parts.join(' ') : plain, lit = done > 0 ? 'final' : (compact ? s.fresh : s.working) ? 'true' : '';
    const was = button.dataset.unseen;
    if (button.textContent !== label) button.textContent = label;
    if (lit) button.dataset.unseen = lit; else { delete button.dataset.unseen; stopPulse(button); }
    if (lit === 'final' && was !== 'final') pulseBadge(button);
    const say = n => n + (n === 1 ? ' unread round' : ' unread rounds');
    const where = compact ? (s.total ? [say(s.total)] : []) : [s.above && say(s.above) + ' above', here && say(here) + ' on screen', s.below && say(s.below) + ' below'].filter(Boolean);
    const said = [...where, s.streaming && 'a round under way'].filter(Boolean).join(', ');
    button.setAttribute('aria-label', said + (said ? ': ' : '') + 'open the rounds list');
    const title = (said ? said[0].toUpperCase() + said.slice(1) + '. ' : '') + 'Tap for the rounds list';
    if (button.title !== title) button.title = title;
  }
  // The yellow notes badge beside the pill (both pages; seen-latest.js noted counts it): the conversation's entries that
  // carry a note, above the screen (↑N), on it (●N) and below it (↓N), after a 📝; hidden while it has none. aria-label and
  // title say the counts and that a tap opens the starred Rounds list at its first note.
  function paintNotes(button, counts) {
    const s = counts || {above: 0, here: 0, below: 0, total: 0};
    if (button.hidden !== !s.total) button.hidden = !s.total;
    if (!s.total) return;
    const label = '📝 ' + [s.above && '↑' + s.above, s.here && '●' + s.here, s.below && '↓' + s.below].filter(Boolean).join(' ');
    if (button.textContent !== label) button.textContent = label;
    const say = n => n + (n === 1 ? ' noted entry' : ' noted entries');
    const said = [s.above && say(s.above) + ' above', s.here && say(s.here) + ' on screen', s.below && say(s.below) + ' below'].filter(Boolean).join(', ');
    button.setAttribute('aria-label', said + ': open starred Rounds at the first note');
    const title = said[0].toUpperCase() + said.slice(1) + '. Tap for starred Rounds at the first note';
    if (button.title !== title) button.title = title;
  }
  // A short attention pulse (about 5 s), restarted each time new material arrives.
  function pulseBadge(button) {
    clearTimeout(pulses.get(button));
    delete button.dataset.pulse; void button.offsetWidth; button.dataset.pulse = 'on';
    pulses.set(button, setTimeout(() => stopPulse(button), PULSE_MS));
  }
  function stopPulse(button) { clearTimeout(pulses.get(button)); pulses.delete(button); delete button.dataset.pulse; }
  const clock = t => Number.isFinite(t) ? new Date(t * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : '';
  // The conversation's unread rounds in one line, by the pill's places: "2 unread below · one under way", "2 unread ·
  // ↑1 ●1"… or "Nothing unread". (The rounds list's head counts the list itself: listSummary.)
  function summary(rounds) {
    const s = rounds || none, here = onScreen(s), kinds = [s.above && '↑' + s.above, here && '●' + here, s.below && '↓' + s.below].filter(Boolean);
    const where = kinds.length > 1 ? ' · ' + kinds.join(' ') : s.above ? ' above' : s.below ? ' below' : here ? ' on screen' : '';
    return [s.total ? s.total + ' unread' + where : 'Nothing unread', s.streaming && 'one under way'].filter(Boolean).join(' · ');
  }
  // @beacon[
  //   id=opc-pane@listSummary,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The rounds list's own head line (phone sheet and desktop panel alike): its unread rounds counted against the LIST's visible area, never the conversation's (the Rounds pill keeps those): ↑N above the list's view, ●N in view, ↓N below, in the pill's look; "Nothing unread" with none; ⋯ while a round is under way. A round counts by its rows (Dan's message rows and its reply row: in view when any of them is). Each counted entry's place is remembered in content coordinates (its rectangle less the list's own top plus its scroll), and read afresh only when the list's children, its width or a note fold or a saved note moved; otherwise only the entries the last pass inserted or rewrote are read, and their height change moves every entry below them as each sat before the pass, so a list scroll or one changed mark reads no other entry. The pages recount it at each paint, at the list's placing and on its scroll. Without layout (a hidden list, a test double) it says "N unread". Answers {text, label}.,
  // ]
  function listSummary(list, rounds) {
    const s = rounds || none, v = typeof list?.getBoundingClientRect === 'function' ? list.getBoundingClientRect() : null;
    const counted = li => li.dataset.state === 'first' || li.dataset.state === 'unread' || li.dataset.unread;
    const scroll = v ? (list.scrollTop ?? 0) : 0;
    let spans = new Map();
    if (v && v.height > 0) {
      const width = list.clientWidth, children = list.children.length;
      const place = li => { const r = li.getBoundingClientRect(); return {top: r.top - v.top + scroll, bottom: r.bottom - v.top + scroll}; };
      if (!(list._roundSpans instanceof Map) || list._roundSpansStale || width !== list._roundSpansWidth || children !== list._roundSpansLength) {
        // A full measure: no place is known yet, or the list's structure or width moved, or a note fold or saved note did.
        list._roundSpans = spans; list._roundSpansWidth = width; list._roundSpansLength = children; list._roundSpansStale = false; list._roundsRewritten = [];
        for (const li of list.children) if (counted(li)) spans.set(li, place(li));
      } else {
        // Only the entries the last pass inserted or rewrote are read. Each height change moves the entries that sat
        // below that entry before the pass, judged by their places as stored, never by a place already moved here.
        spans = list._roundSpans;
        const moves = [], measured = [];
        for (const {li, before} of list._roundsRewritten || []) {
          if (!li.isConnected) continue;
          const now = place(li);
          if (before) { const d = (now.bottom - now.top) - (before.bottom - before.top); if (d) moves.push([before.bottom, d]); }
          measured.push([li, now]);
        }
        if (moves.length) for (const span of spans.values()) {
          let d = 0;
          for (const [at, by] of moves) if (span.top >= at) d += by;
          if (d) { span.top += d; span.bottom += d; }
        }
        for (const [li, now] of measured) if (counted(li)) spans.set(li, now); else spans.delete(li);
        list._roundsRewritten = [];
      }
    }
    const byRound = new Map();
    for (const [li, r] of spans) {
      const span = byRound.get(li.dataset.round);
      byRound.set(li.dataset.round, span ? {top: Math.min(span.top, r.top), bottom: Math.max(span.bottom, r.bottom)} : r);
    }
    const viewBottom = scroll + (v ? v.height : 0);
    let above = 0, here = 0, below = 0;
    for (const r of byRound.values()) if (r.bottom <= scroll + 1) above++; else if (r.top >= viewBottom - 1) below++; else here++;
    const parts = [above && '↑' + above, here && '●' + here, below && '↓' + below].filter(Boolean), say = n => n + (n === 1 ? ' unread round' : ' unread rounds');
    const text = (parts.length ? parts.join(' ') : s.total ? s.total + ' unread' : 'Nothing unread') + (s.streaming ? ' ⋯' : '');
    const where = parts.length ? [above && say(above) + ' above in this list', here && say(here) + ' in view', below && say(below) + ' below in this list'].filter(Boolean) :
      [s.total ? say(s.total) : 'Nothing unread'];
    return {text, label: [...where, s.streaming && 'a round under way'].filter(Boolean).join(', ')};
  }
  // Mark all read's Undo (Dan, 2026-11-21: no floating rounds toast — it sat over the phone's view buttons and the
  // desktop's conversation): a small inline Undo control right beside the command's own button, inside the rounds
  // surface the press happened in. One offer per button; a later offer closes the one it replaces.
  // @beacon[
  //   id=opc-rounds@offerUndo,
  //   slice_labels=opc-pane,opc-rounds,opc-marks,
  //   kind=ast,
  //   comment=The inline Undo offer beside a rounds command's own button (no floating toast): one row per button, no close timer while the operation can still change marks (settled false), and one UNDO_MS close timer from its last settled call; Undo closes it and runs its captured action once. Both the phone's Mark all read and the desktop's boundary operation draw it.,
  // ]
  function offerUndo(doc, button, { text, undo, settled = true } = {}) {
    if (!button || !button.isConnected) return null;
    try { button._opcRoundsUndo?.(); } catch (_) { /* a replaced page */ }
    const row = doc.createElement('span');
    row.className = 'rounds-undo-row'; row.setAttribute('role', 'status');
    const label = doc.createElement('span'); label.textContent = text;
    const act = doc.createElement('button'); act.type = 'button'; act.textContent = 'Undo'; act.className = 'rounds-undo-act';
    let timer = null, closed = false;
    const stop = () => { if (timer !== null) { clearTimeout(timer); timer = null; } };
    const close = () => {
      if (closed) return;
      closed = true; stop(); row.remove();
      if (button._opcRoundsUndo === close) button._opcRoundsUndo = null;
    };
    // Each settled call clears any timer and starts the one close timer; an unsettled one only clears it.
    const arm = isSettled => { stop(); if (isSettled) timer = setTimeout(close, UNDO_MS); };
    act.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); close(); void undo(); });
    row.append(label, act);
    button.after(row);
    button._opcRoundsUndo = close;
    arm(settled);
    return {
      say(next, { settled: still = true } = {}) { if (closed) return; label.textContent = next; arm(still); },
      close,
    };
  }
  // The ten-second row the phone's Mark all read and today's desktop one keep: one settled offer.
  function armUndoRow(doc, button, text, undo) { return offerUndo(doc, button, { text, undo }); }
  // @beacon[
  //   id=opc-rounds@markAllRead,
  //   slice_labels=opc-pane,opc-rounds,opc-marks,
  //   kind=ast,
  //   comment=The phone's known-keys Mark all read command: it captures the unread keys the ledger already knows in the one marks client. Its Undo is an inline control beside the command's own button in the rounds sheet for ten seconds (armUndoRow; no floating toast), closing over the owner-bound receipt and restoring previous bool/null values even from another conversation; the sheet stays open so it is in reach. Partial and uncertain completions retain Undo and are labelled honestly. It is not outline-through-boundary discovery; the desktop's Mark all read is the rounds coordinator's boundary operation (conversation-rounds.js markAllRead).,
  // ]
  async function markAllRead(doc, rounds, reads, tracker, button = null) {
    const keys = (rounds?.rounds || []).filter(entry => entry.read === false && entry.info.readKey).map(entry => entry.info.readKey);
    tracker?.quiet?.();
    if (!reads || reads.gone?.() || !(reads.available || reads.status?.() === 'error' || reads.status?.() === 'unavailable') || !keys.length) return 0;
    const receipt = await reads.setMany(Object.fromEntries(keys.map(key => [key, true])));
    if (!receipt) return 0;
    const confirmed = receipt.chunks.filter(chunk => chunk.state === 'confirmed').reduce((n, chunk) => n + chunk.keys.length, 0);
    const uncertain = receipt.disposition === 'uncertain';
    if (confirmed || uncertain) armUndoRow(doc, button, receipt.ok ? 'Marked ' + confirmed + ' read' :
      'Marked ' + confirmed + ' read; ' + (uncertain ? 'completion uncertain' : 'remaining changes not saved'), () => reads.undo(receipt));
    return confirmed;
  }
  // @beacon[
  //   id=opc-pane@readReplies,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The shared conversation-widget index: finished replies with explicit read state, keyed by the ledger's existing message read key. Desktop and phone use this same answer for header and bottom circles, independent of tool/final display classes. It projects the current ledger only; no round definition, mark, request or extra state owner.,
  // ]
  function readReplies(rounds) {
    return new Map((rounds?.rounds || []).filter(entry => typeof entry.read === 'boolean' && typeof entry.info?.readKey === 'string')
      .map(entry => [entry.info.readKey, entry]));
  }
  // The finished round (an entry of rounds().rounds) a message belongs to: by its uuid, the round's reply, its judged row
  // or one of Dan's messages in it; else by its row on the page (node), one of the round's rows. Null for the round under
  // way and for a message the ledger does not hold.
  function roundOf(rounds, {uuid = null, node = null} = {}) {
    for (const entry of rounds?.rounds || []) {
      const info = entry.info || {};
      if (uuid && (info.reply?.uuid === uuid || info.uuid === uuid || (info.you || []).some(message => message.uuid === uuid))) return entry;
      if (node && (entry.nodes || []).includes(node)) return entry;
    }
    return null;
  }
  // @beacon[
  //   id=opc-pane@nextUnread,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Read Aloud's next unread round (✓ Read & next, Next unread; both pages), over the one rounds ledger in conversation order: the first unread finished round after round id, else the oldest unread before it (wrapped: true), else null. Only Dan's marks make a round unread (entry.read === false); the round under way is never in the list, and openable(entry) skips a round whose reply the page cannot open.,
  // ]
  function nextUnread(rounds, id, openable = () => true) {
    const list = rounds?.rounds || [], at = list.findIndex(entry => entry.id === id);
    const unread = entry => entry.id !== id && entry.read === false && openable(entry);
    const after = list.slice(at + 1).find(unread);
    if (after) return {entry: after, wrapped: false};
    const before = at > 0 ? list.slice(0, at).find(unread) : null;
    return before ? {entry: before, wrapped: true} : null;
  }
  // @beacon[
  //   id=opc-pane@unreadBelow,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Read Aloud's spoken lead-in count (both pages): how many unread finished rounds come after round id in the one rounds ledger's conversation order, by the Rounds pill's own definitions (entry.read === false; the round under way is never in the list). Never the ones above it, and not the screen's ↑/↓ split. Null when the ledger does not hold round id.,
  // ]
  function unreadBelow(rounds, id) {
    const list = rounds?.rounds || [], at = list.findIndex(entry => entry.id === id);
    return at < 0 ? null : list.slice(at + 1).filter(entry => entry.read === false).length;
  }
  // A message as its preview shows it: a line for each of its lines, blank lines, code fences and rules dropped, Markdown's
  // heading and quote marks, bold, code ticks and link targets left out, a list bullet as •.
  const RULE = /^[\s|:-]*-{3,}[\s|:-]*$|^\s*(?:[*_]\s*){3,}$/;
  const plain = text => String(text || '').split('\n').filter(line => !/^\s*(?:```|~~~)/.test(line) && !RULE.test(line))
    .map(line => line.replace(/^\s*(?:#{1,6}\s+|>\s?)+/, '').replace(/^\s*[-*+]\s+/, '• ').replace(/\[([^\]\n]*)\]\([^)\s]*\)/g, '$1').replace(/\*\*|__|`/g, '').trim())
    .filter(Boolean).join('\n');
  // A row's preview text with a note line before it (a round with no final reply: "⚠ interrupted").
  const noted = (note, said) => !said ? {head: note, tail: note} : {head: note + '\n' + said.head, tail: said.tail === said.head ? note + '\n' + said.head : said.tail};
  // One row's preview (box: .round-text): a short message whole; a longer one, or one taking more than six lines at this
  // width (the measure pass, after layout), as its first three lines, a very small ⋯ row and its last three (data-clip
  // split); an end not known (end null), its start and the ⋯ (open). Rewritten only when its text changed, measured again
  // only when its text or the list's width did.
  function fill(box, said, width, measure) {
    const [line, , end] = box.children, known = said.tail !== null, short = said.tail === said.head, was = said.head + '\u0000' + (said.tail ?? '\u0001');
    if (box.said !== was) {
      box.said = was; box.width = null;
      const head = plain(said.head);
      if (line.textContent !== (head || '—')) line.textContent = head || '—';
      const tail = !known ? '' : short ? head : plain(said.tail);
      if (end.firstChild.textContent !== tail) end.firstChild.textContent = tail;
    }
    if (!known) box.dataset.clip = 'open';
    else if (!short) box.dataset.clip = 'split';
    else if (box.width !== width) { box.width = width; box.dataset.clip = 'whole'; measure.push(box); }
  }
  // @beacon[
  //   id=opc-pane@roundNoteFolds,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Owns note disclosure for one Rounds or Starred list: a bulk default and per-item overrides live only on this page. Pinned buttons fold or unfold mounted notes without repainting entries and keep the first visible row in view. The list delegates double taps on open notes to the same per-note toggle while leaving controls and native selection alone.,
  // ]
  function roundNoteFolds(list) {
    if (list.roundNoteFolds) return list.roundNoteFolds;
    const actions = list.parentElement?.querySelector?.('.round-note-actions');
    if (!actions) return null;
    const folds = list.roundNoteFolds = {actions, open: true, overrides: new Map(), onLayout: null};
    folds.unwire = wireNearbyTaps(list, target => target.closest?.('.opc-note-fold[open]'), fold => {
      fold.toggleNote();
      // A long note can close several screens above the tap. Bring its preview back into view.
      const top = list.getBoundingClientRect().top, y = fold.getBoundingClientRect().top;
      if (y < top) list.scrollTop -= Math.ceil(top - y);
      folds.onLayout?.();
    });
    for (const button of actions.querySelectorAll('[data-note-fold]')) button.addEventListener('click', () => {
      const top = list.getBoundingClientRect().top;
      const anchor = [...list.children].find(row => row.getBoundingClientRect().bottom > top);
      const y = anchor?.getBoundingClientRect().top;
      folds.open = button.dataset.noteFold === 'expand';
      folds.overrides.clear();
      for (const row of list.children) if (row.noteFold) row.noteFold.open = folds.open;
      if (anchor) {
        const box = anchor.getBoundingClientRect();
        // If the viewport began deep inside a note that is now gone, show the note's turn instead.
        const target = y + box.height <= top ? top : y;
        const move = Math.round(box.top - target);
        if (move) list.scrollTop += move;
      }
      folds.onLayout?.();
    });
    return folds;
  }
  // A note's opening summary: its text up to the first section break (a line of three or more -, * or _: ✍️ joins the
  // blocks it keeps with ---), outside code fences and once some words came before it. A line of dashes right under a
  // text line underlines that line as a heading in the open note, so it is no break here either. A note with no break
  // is all summary, cut only at a blank line past SUMMARY_MAX, a length the six-line clamp never shows.
  const BREAK = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/, UNDERLINE = /^ {0,3}-+[ \t]*$/, FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
  const BLOCK_START = /^ {0,3}(?:[-*+][ \t]|\d{1,9}[.)][ \t]|#{1,6}(?:[ \t]|$)|>)/, SUMMARY_MAX = 2000;
  // @beacon[
  //   id=opc-pane@noteSummary,
  //   slice_labels=opc-app-surface,opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Extract a note opening summary up to the first unfenced Markdown horizontal rule (BREAK) or SUMMARY_MAX for the Rounds and Starred 6-line fold preview.,
  // ]
  function noteSummary(text) {
    const source = String(text || '').replace(/\r\n?/g, '\n'), lines = source.split('\n');
    let fence = '', words = false, size = 0;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i], blank = !line.trim(), mark = FENCE.exec(line);
      if (fence) { if (mark && mark[1][0] === fence[0] && mark[1].length >= fence.length && !mark[2].trim()) fence = ''; }
      else if (mark && !(mark[1][0] === '`' && mark[2].includes('`'))) fence = mark[1];
      else if (words && BREAK.test(line)) {
        const above = lines[i - 1];
        if (!(UNDERLINE.test(line) && above.trim() && !BLOCK_START.test(above))) return lines.slice(0, i).join('\n').trimEnd();
      } else if (blank && size > SUMMARY_MAX) return lines.slice(0, i).join('\n').trimEnd();
      if (!blank) words = true;
      size += line.length + 1;
    }
    return source;
  }
  // The summary drawn by the open note's own renderer (Markdown, dictated line breaks kept), its links plain text: a press
  // anywhere on it toggles the note and nothing in it takes focus. Without the renderer, the exact text.
  function paintSummary(preview, source) {
    if (preview._noteSummary === source) return;
    preview._noteSummary = source;
    const md = globalThis.opcMessageMarkdown;
    if (!source || !md?.render) { preview.textContent = source; preview.dataset.rendering = 'text'; return; }
    md.render(preview, source, true, {breaks: true});
    for (const link of preview.querySelectorAll('a')) link.replaceWith(...link.childNodes);
    if (!preview.title) preview.removeAttribute('title');
  }
  // @beacon[
  //   id=opc-pane@noteDisclosure,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=One note disclosure for the Rounds and Starred lists. Collapsed it shows the note's opening summary (noteSummary: up to its first section break) as Markdown clamped to six lines with its links plain text so a press toggles the note. paintNoteFold paints synchronously and changes nothing when called again with the same text.,
  // ]
  function noteDisclosure(folds, node, keyOf, className) {
    const doc = node.ownerDocument, fold = doc.createElement('details'), summary = doc.createElement('summary');
    const label = doc.createElement('span'), preview = doc.createElement('div');
    fold.className = 'opc-note-fold ' + className;
    label.className = 'opc-note-fold-label'; label.textContent = 'Note';
    preview.className = 'opc-note-preview';
    preview.setAttribute('data-opc-no-handles', '');
    let painted = null;
    fold.paintNoteFold = text => {
      if (text !== painted) { painted = text; paintSummary(preview, noteSummary(text)); }
      const title = fold.open ? 'Collapse note' : 'Expand note';
      if (summary.title !== title) summary.title = title;
    };
    fold.toggleNote = () => {
      const key = keyOf(), open = !fold.open;
      if (open === folds.open) folds.overrides.delete(key); else folds.overrides.set(key, open);
      fold.open = open;
    };
    fold.addEventListener('toggle', () => { summary.title = fold.open ? 'Collapse note' : 'Expand note'; });
    summary.addEventListener('click', event => {
      event.preventDefault();
      fold.toggleNote();
      folds.onLayout?.();
    });
    summary.append(label, preview); fold.append(summary, node);
    return fold;
  }
  // Phone sheet only. A classic document scrollbar narrows #m-rounds-list by its own width; Edit Note's overflow:hidden
  // removes it and the list widens, which unwraps a preview that was within that width of a line break. Pin each preview
  // box to the width it has without that scrollbar, so the line count does not change when the scrollbar comes or goes.
  // The jump's content width is the measure (a pinned line must not be read as the natural width). A paint while the
  // scrollbar is already gone keeps the classic width in the pin, so the scrollbar's return does not rewrap either.
  // An overlay scrollbar is 0 and, never having been seen, pins nothing: a real iPhone is unchanged. Desktop lists are
  // not this id, and are not touched. A pass whose scrollbar width is what the last pin used pins only the entries it
  // rewrote or created (changed); any other pass pins every entry it was given.
  function pinPhoneRoundLines(list, nodes, changed) {
    if (list.id !== 'm-rounds-list') return;
    const view = list.ownerDocument.defaultView, root = list.ownerDocument.documentElement;
    const bar = view && root ? Math.max(0, Math.round(view.innerWidth - root.clientWidth)) : 0;
    const classic = Math.max(bar, list._roundBar || 0);
    if (!classic) return;
    const lines = [], ends = [];
    for (const li of (classic === list._roundBar ? changed : nodes)) {
      const text = li.jumpButton?.querySelector('.round-text');
      if (!text) continue;
      const line = text.querySelector('.round-line'), end = text.querySelector('.round-end');
      if (line) lines.push(line);
      if (end) ends.push(end);
    }
    const jump = lines[0]?.closest('.round-jump');
    if (!view || !jump) return;
    const pad = view.getComputedStyle(jump);
    const natural = jump.clientWidth - parseFloat(pad.paddingLeft) - parseFloat(pad.paddingRight);
    if (!(natural > 0)) return;
    const cap = (natural + bar) + 'px', barPx = classic + 'px';
    for (const el of lines) { el.style.setProperty('--round-bar', barPx); el.style.setProperty('--round-line-cap', cap); }
    for (const el of ends) { el.style.width = 'calc(100% + ' + barPx + ')'; el.style.maxWidth = cap; }
    list._roundBar = classic;
  }
  // Two paint keys equal element for element: the rule the Rounds pass keys compare by (sessions.js samePass).
  function samePaint(a, b) { return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((value, i) => value === b[i]); }
  // Everything one Rounds-list entry is drawn from: the row and its round, the message or reply text and place, the wake
  // label, the tools and times, the opened round, its ☆, and the store, marks, menus, hold, width and note the body reads.
  // ROW_PAINT_WIDTH is where the list's width sits in the result (the painter's aloud slot sits right after the width,
  // and ROW_PAINT_NOTE is the note-text slot compared by step 7's noteChanged check).
  const ROW_PAINT_WIDTH = 39;
  const ROW_PAINT_NOTE = ROW_PAINT_WIDTH + 3;
  function rowPaintKey(row, ctx) {
    const {round: {id, info, state, read}, message, key, item, whole} = row;
    return [key, id, state, read,
      message?.seq, message?.uuid, message?.time, message?.head, message?.tail,
      info.wake?.icon, info.wake?.label, info.wake?.kind, info.you?.length || 0,
      info.whole, !!info.final, info.outcome,
      info.reply?.head, info.reply?.tail, info.reply?.seq, info.reply?.uuid, info.reply?.time,
      info.tools, info.start, info.end, info.readKey, info.epoch, info.seq,
      item?.key, whole?.seq, whole?.uuid, whole?.role,
      ctx.opened != null && ctx.opened === id,
      !!ctx.store && !!item && ctx.store.isStarred(item.key),
      !!ctx.store, ctx.notes, ctx.menus, !!ctx.marks, !!ctx.press.open, ctx.you, ctx.width,
      ctx.aloud,
      ctx.tags && item ? ctx.tags.appearance(item.key) : '',
      ctx.notes && item ? (ctx.store.noteOf?.(item.key) || '') : null,
      row.decisions?.map(entry => [entry.id, entry.title, entry.program, entry.outcome, entry.state].join('|')).join('\n') || '',
      !!ctx.tags?.offered?.()];
  }
  // @beacon[
  //   id=opc-pane@paintRounds,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=The shared keyed desktop and phone Rounds painter: Desk summaries use the existing stamp parser and sibling View links, with blue-orange presentation. Desk/star/note choices OR over existing rows and always retain unread rounds. Desktop rows gain a sibling click-to-tag icon; phone menus and holds stay unchanged. Item keys facts marks jump and whole-message commands keep their owners. Unchanged paint keys touch no row and batched geometry preserves the reading place; no body read is owned here.,
  // ]
  function paintRounds(list, rounds, {shown, jump, stars = null, desk = false, notedOnly = false, reads = null, opened = null, you = 'You', hold = null, onNoteLayout = null, rowSource = null, aloud = null}) {
    const s = rounds || none, doc = list.ownerDocument, had = [...list.children], keep = new Map(had.map(li => [li.dataset.key, li]));
    const usable = kind => kind && !kind.gone?.() && (kind.available || kind.status?.() === 'error' || kind.status?.() === 'unavailable');
    const store = usable(stars?.store) ? stars.store : null, only = !!(store && stars.only), marks = usable(reads) ? reads : null;
    const notes = !!store && typeof store.noteLine === 'function' && typeof store.noteButton === 'function', menus = !!store && typeof store.itemMenu === 'function';
    const tags = globalThis.opcItemTags || null;
    tags?.attach(list, {
      key: li => li.noteItem?.key, title: li => li.what || 'this turn', phone: list.id === 'm-rounds-list',
      changed(keys, all) {
        if (!all && ![...list.children].some(li => keys.has(li.noteItem?.key))) return;
        paintRounds(list, rounds, {shown, jump, stars, desk, notedOnly, reads, opened, you, hold, onNoteLayout, rowSource, aloud});
        onNoteLayout?.();
      },
    });
    const folds = notes ? roundNoteFolds(list) : list.roundNoteFolds;
    if (folds) { folds.actions.hidden = !notes; folds.onLayout = (...args) => { list._roundSpansStale = true; return onNoteLayout?.(...args); }; }
    const press = wireHold(list); press.open = typeof hold === 'function' ? li => hold({round: li.dataset.round, message: li.message, item: li.whole, what: li.what, li}) : null;
    const listed = s.rounds.map(entry => ({id: entry.id, info: entry.info, read: entry.read,
      state: entry.id === s.first ? 'first' : entry.read === false ? 'unread' : 'read'}));
    if (s.live) listed.push({id: 'live', info: s.live, state: 'live'});
    // Each round's rows: Dan's messages in it, then its reply (for the round under way, what it is doing). whole: where
    // the row's message is, for a hold to read it whole (Dan's message, or the reply's final, else last, prose).
    const wholeAt = (said, role) => said && Number.isSafeInteger(said.seq) ? {seq: said.seq, uuid: said.uuid || null, time: said.time ?? null, star: said.star || null, role} : null;
    const rows = listed.flatMap(round => [
      ...(round.info.you || []).map(message => ({round, message, item: message.star, whole: wholeAt(message, 'user'),
        key: 'you:' + (message.uuid || round.info.epoch + ':' + message.seq)})),
      ...(round.info.reply ? [{round, key: round.id, item: round.state !== 'live' ? round.info.star : null, whole: wholeAt(round.info.reply, 'assistant')}] : [])
    ]);
    for (const row of rows) {
      const message = row.message;
      row.decisions = message ? globalThis.opcMessageMarkdown?.deskMessageEntries?.(
        message.head + (message.tail && message.tail !== message.head ? '\n' + message.tail : '')) || [] : [];
    }
    // Admission and open-list retention are per ROW: a starred reply must not keep an unstarred question listed. An
    // unread round is always listed whole: the ★ view must never hide what the Rounds pill counts (open threads).
    const fresh = state => state === 'first' || state === 'unread';
    const filtering = only || desk || notedOnly;
    for (const row of rows) if (!filtering || only && row.item && store.isStarred(row.item.key) ||
      desk && row.decisions.length || notedOnly && row.item && !!store?.noteOf?.(row.item.key) || fresh(row.round.state)) shown.add(row.key);
    // The pass's plan, from the paint keys alone: an entry whose key is unchanged is reused with no DOM call of any kind.
    const view = list.getBoundingClientRect?.(), width = list.clientWidth, measure = [];
    const text = (node, value) => { if (node.textContent !== value) node.textContent = value; };
    const ctx = {store, notes, menus, marks, press, opened, you, width, tags, aloud: !!aloud};
    const plan = rows.filter(row => shown.has(row.key)).map(row => {
      const li = keep.get(row.key) || null, sig = rowPaintKey(row, ctx);
      return {row, li, sig, reuse: !!li && samePaint(li.paintKey, sig)};
    });
    const planned = new Set(); for (const step of plan) if (step.li) planned.add(step.li);
    const removed = [...keep.values()].filter(li => !planned.has(li));
    const retained = plan.filter(step => step.li);
    let moved = false;
    for (let i = 0, at = 0; i < had.length && !moved; i++) if (planned.has(had[i]) && had[i] !== retained[at++].li) moved = true;
    const structural = plan.some(step => !step.li) || removed.length > 0 || moved;
    // The pass's geometry, read before its first write: on a structural pass the first entry crossing the list's view
    // (and where it sat), and every entry about to be rewritten, its box in content coordinates to keep the reading place.
    const scrollBefore = list.scrollTop;
    const anchor = structural && view ? had.find(li => li.getBoundingClientRect().bottom > view.top) : null;
    const anchorTop = anchor?.getBoundingClientRect().top;
    let noteChanged = false, shift = 0;
    const above = [];
    for (const step of plan) if (step.li && !step.reuse && view) {
      const box = step.li.getBoundingClientRect();
      step.before = {top: box.top - view.top + scrollBefore, bottom: box.bottom - view.top + scrollBefore};
      if (!anchor && step.before.bottom <= scrollBefore) above.push(step);
    }
    const starts = [], rewritten = [];
    const nodes = plan.map(({row: {round: {id, info, state, read}, message, key, item, whole, decisions}, li: kept, sig, reuse, before}, i) => {
      if (reuse) return kept;
      starts.push([measure.length, i]);
      let li = kept;
      if (!li) {
        li = doc.createElement('li'); li.dataset.key = key;
        const button = doc.createElement('button'); button.type = 'button'; button.className = 'round-jump';
        const head = doc.createElement('span'), wake = doc.createElement('span'), meta = doc.createElement('span');
        const body = doc.createElement('span'), line = doc.createElement('span'), gap = doc.createElement('span'), end = doc.createElement('span');
        head.className = 'round-head'; wake.className = 'round-wake'; meta.className = 'round-meta';
        body.className = 'round-text'; line.className = 'round-line'; gap.className = 'round-gap'; end.className = 'round-end';
        gap.textContent = '⋯'; gap.setAttribute('aria-hidden', 'true'); end.append(doc.createElement('span'));
        head.append(wake, meta); body.append(line, gap, end); button.append(head, body); li.append(button); li.jumpButton = button;
        // The click a hold already answered (it opened the whole message) jumps nowhere.
        button.addEventListener('click', () => { if (!held(list)) jump(li.dataset.round, li.message || null, li.whole); });
      }
      li.dataset.round = id; li.at = {seq: message ? message.seq : info.seq, epoch: info.epoch ?? null}; li.whole = whole;
      const button = li.jumpButton, [wake, meta] = button.firstChild.children, unread = fresh(state);
      if (!message && typeof read === 'boolean') {
        const value = String(read); if (li.dataset.messageRead !== value) li.dataset.messageRead = value;
      } else delete li.dataset.messageRead;
      li.toggleAttribute('data-message-starred', !message && !!store && !!item && store.isStarred(item.key));
      // The round Dan last jumped to in this conversation (page memory): its rows carry a thin edge and ↩ before the time.
      const last = opened != null && opened === id;
      if (last) li.dataset.opened = 'true'; else delete li.dataset.opened;
      let what, said, called = '';
      if (message) {
        what = '💬 ' + you; said = message;
        text(meta, (last ? '↩ ' : '') + clock(message.time));
        li.dataset.wake = 'you'; delete li.dataset.state; li.message = {seq: message.seq, uuid: message.uuid};
        if (unread) { li.dataset.unread = state === 'first' ? 'first' : 'true'; called = 'In an unread round: '; } else delete li.dataset.unread;
      } else {
        const replying = info.wake?.kind === 'you' && !!info.you?.length;
        what = info.wake && !replying ? info.wake.icon + ' ' + info.wake.label : state === 'live' ? '⋯ Under way' : replying ? '↳ Reply' :
          info.whole ? '⚙ Round' : '⚙ Round (its start is earlier)';
        said = state === 'live' ? info.reply || {head: 'working…', tail: 'working…'} : info.final ? info.reply : noted('⚠ ' + info.outcome, info.reply);
        const tools = info.tools + (info.tools === 1 ? ' tool' : ' tools') + (info.whole ? '' : '+');
        text(meta, (last ? '↩ ' : '') + [tools, state === 'live' ? 'since ' + clock(info.start) : clock(info.end)].filter(Boolean).join(' · '));
        li.dataset.state = state; delete li.dataset.wake; delete li.dataset.unread; li.message = null;
        called = ({live: 'Round under way', read: 'Read round', first: 'First unread round'}[state] || 'Unread round') + ': ';
      }
      const isDesk = decisions.length > 0;
      if (isDesk) { li.dataset.desk = 'true'; what = '⚖️ Desk'; } else delete li.dataset.desk;
      const summary = isDesk ? decisions.map(entry => (entry.outcome === 'to-dan' && entry.state === 'active' ? '✋ ' : 'ℹ️ ') +
        (entry.title || entry.id) + (entry.program ? ' · ' + entry.program : '')).join('\n') : null;
      text(wake, what); fill(button.lastChild, isDesk ? {head: summary, tail: summary} : said, width, measure); li.what = what;
      // View is a sibling of the jump button: no nested controls and no change to the row's tap or hold.
      if (isDesk) {
        if (!li.deskLinks) { li.deskLinks = doc.createElement('div'); li.deskLinks.className = 'round-desk-links'; li.append(li.deskLinks); }
        const linksKey = decisions.map(entry => entry.id).join('|');
        if (li.deskLinks.dataset.ids !== linksKey) {
          li.deskLinks.dataset.ids = linksKey;
          li.deskLinks.replaceChildren(...decisions.map(entry => {
            const link = doc.createElement('a'); link.className = 'opc-desk-view'; link.textContent = 'View ↗';
            link.href = '/glimpse.html?handle=' + encodeURIComponent(entry.id); link.title = 'Open ' + entry.id + ' in View';
            link.addEventListener('click', event => {
              event.stopPropagation();
              if (event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
              const win = doc.defaultView || globalThis, open = win.opcHandleLinks?.openInView || win.opcOpenInView;
              if (open) { event.preventDefault(); open(entry.id, {node: link}); }
            });
            return link;
          }));
        }
      } else if (li.deskLinks) { li.deskLinks.remove(); li.deskLinks = null; }
      button.setAttribute('aria-label', called + what + '. ' + (firstLine(said.head) || '—') + '. ' + meta.textContent + '. Jump to it' +
        (press.open && whole ? '; press and hold (or the context menu) to read it whole' : ''));
      // The read dot, a sibling in a left gutter before the jump (never inside it): with a store, on a finished round's
      // reply row with a read key, ● while unread and ○ while read, one tap toggling it; every other row keeps an empty
      // gutter so the rows stay aligned. Without a store, no gutter at all.
      let dot = li.querySelector(':scope > .round-read');
      const toggle = !!marks && !message && state !== 'live' && !!info.readKey && typeof read === 'boolean';
      if (!marks || (dot && (dot.tagName === 'BUTTON') !== toggle)) { dot?.remove(); dot = null; }
      if (marks && !dot) {
        dot = doc.createElement(toggle ? 'button' : 'span'); dot.className = 'round-read'; li.insertBefore(dot, button);
        if (toggle) { dot.type = 'button'; dot.addEventListener('click', () => toggleRead(dot)); } else dot.setAttribute('aria-hidden', 'true');
      }
      if (toggle) {
        text(dot, read ? '○' : '●'); dot.setAttribute('aria-pressed', String(read));
        dot.setAttribute('aria-label', (read ? 'Mark unread: ' : 'Mark read: ') + what);
        dot.title = read ? 'Read: tap to mark it unread' : 'Unread: tap to mark it read';
        dot.readKey = info.readKey; dot.read = read; dot.store = marks;
      }
      // The row's own ☆ (a sibling, never inside the jump): only with a store, and only for a settled, starrable item.
      let star = li.querySelector('.round-star');
      if (store && item) {
        if (!star) {
          star = doc.createElement('button'); star.type = 'button'; star.className = 'round-star'; li.append(star);
          star.addEventListener('click', () => toggleStar(star));
        }
        const on = store.isStarred(item.key);
        text(star, on ? '★' : '☆'); star.setAttribute('aria-pressed', String(on));
        star.setAttribute('aria-label', (on ? 'Unstar' : 'Star') + (message ? ' this message: ' : ' this reply: ') + what);
        star.item = item; star.store = store;
      } else star?.remove();
      // The note of that same item, as the conversation shows it under the item (item-stars.js noteLine: yellow, whole,
      // Markdown, its ✎ to the Edit Note window), and while the item is starred with no note yet its 📝 under the ☆
      // (noteButton); siblings of the jump, never inside it, so their taps never jump. Each repaints itself from the
      // store by its key; only the real store has them (a store without notes shows neither). The note's handles are live
      // (data-opc-handles inside the list's data-opc-no-handles): a tap opens View, a hold their menu, as everywhere else.
      // What the row knows of its item, for an item the store does not hold (its record: the Edit Note window's title, the
      // ⋯'s Copy and ↩ Reply): who said it, when, and the start of its text.
      if (item) { li.noteItem = item; li.noteHint = {kind: 'message', role: message ? 'user' : 'assistant', time: whole?.time ?? null, excerpt: said.head}; }
      else li.noteItem = null;
      const tagBox = item ? tags?.chips(item.key, li.tagBox || null, doc) || null : null;
      if (tagBox) { tagBox.classList.add('round-tags'); if (tagBox !== li.tagBox) li.append(tagBox); }
      if (li.tagBox && li.tagBox !== tagBox) li.tagBox.remove();
      li.tagBox = tagBox;
      const tagOpen = item && list.id !== 'm-rounds-list' ? tags?.button?.(item.key, doc, li.tagOpen || null, what) || null : null;
      if (tagOpen) { tagOpen.classList.add('round-tags-open'); if (tagOpen !== li.tagOpen) li.append(tagOpen); }
      if (li.tagOpen && li.tagOpen !== tagOpen) li.tagOpen.remove();
      li.tagOpen = tagOpen;
      if (notes && item) {
        if (!li.noteLine) {
          li.noteAdd = store.noteButton(() => li.noteItem, () => li.noteHint, 'opc-item-note-add round-note-add');
          li.noteLine = store.noteLine(() => li.noteItem, () => li.noteHint, 'round-note');
          li.noteLine.setAttribute('data-opc-handles', '');
          li.append(li.noteAdd);
          if (folds) {
            li.noteFold = noteDisclosure(folds, li.noteLine, () => li.noteItem.key, 'round-note-fold');
            li.append(li.noteFold);
          } else li.append(li.noteLine);
        } else { store.paintNote?.(li.noteAdd); store.paintNote?.(li.noteLine); }
        if (li.noteFold) {
          li.noteFold.open = folds.overrides.get(item.key) ?? folds.open;
          li.noteFold.paintNoteFold(store.noteOf?.(item.key) || '');
        }
      } else if (li.noteLine) {
        li.noteAdd.remove(); (li.noteFold || li.noteLine).remove();
        li.noteAdd = li.noteLine = li.noteFold = null;
      }
      // The row's ⋯ (item-stars.js itemMenu): the ★ list's own entry menu for this row's item, at the jump's top right, a
      // sibling never inside it (a press on it is never the row's hold or jump): its note, its star (the ☆'s own toggle,
      // never asked: one conversation's view), 🔊 Read aloud first where the host supplies the aloud callback and this row's
      // whole message is readable, ↩ Reply, Copy, ⤢ Large view (this row's own press-and-hold reader) and Delete note. Only
      // with the real store, on a row with a starrable item, as its ☆.
      if (menus && item) {
        if (!li.more) { li.more = store.itemMenu(() => li.noteItem, () => li.noteHint, {className: 'round-more', tags: true, large: press.open ? () => press.open?.(li) : null, aloud: aloud ? () => (li.whole?.uuid ? () => aloud(li.whole) : null) : null, copyText: rowSource ? () => (li.whole ? rowSource(li.whole) : Promise.resolve(null)) : null}); li.append(li.more); }
        else store.paint?.(li.more, li.noteItem);
      } else if (li.more) { li.more.remove(); li.more = null; }
      // The row's 🔊 (the host's aloud callback): reads this exact whole message through the page's one rounds command
      // owner, a sibling like the ⋯ (never inside the jump), immediately before the ⋯ or where it would sit. One button
      // per row, kept by this painter: a repaint rewrites, moves or removes it and never adds a second. Only a row whose
      // whole message carries a string uuid gets one; a press is never the row's hold or jump and writes no mark.
      if (typeof aloud === 'function' && whole && typeof whole.uuid === 'string' && whole.uuid) {
        if (!li.aloud) {
          li.aloud = doc.createElement('button');
          li.aloud.type = 'button'; li.aloud.className = 'round-aloud';
          li.aloud.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); li.aloudFn?.(li.whole); });
        }
        li.aloudFn = aloud;
        li.aloud.title = 'Read this message aloud'; li.aloud.setAttribute('aria-label', 'Read this message aloud');
        text(li.aloud, '🔊');
        const at = li.more || null;
        if (at ? li.aloud.nextSibling !== at : li.lastChild !== li.aloud) li.insertBefore(li.aloud, at);
      } else if (li.aloud) { li.aloud.remove(); li.aloud = null; li.aloudFn = null; }
      if (li.paintKey && li.paintKey[ROW_PAINT_NOTE] !== sig[ROW_PAINT_NOTE]) noteChanged = true;
      li.paintKey = sig;
      rewritten.push({li, before: before || null});
      return li;
    });
    const used = new Set(nodes);
    for (const li of keep.values()) if (!used.has(li)) li.remove();
    // Placement by cursor: a retained entry is moved only when its order actually changed, never to seat a new one.
    let cursor = list.firstChild;
    for (const li of nodes) { if (li === cursor) cursor = cursor.nextSibling; else list.insertBefore(li, cursor); }
    pinPhoneRoundLines(list, nodes, rewritten.map(entry => entry.li));
    // A short message takes its start-and-end form only when more than six lines of it would show here (one layout read).
    // The phone pin, when it applies, is already on the line, so this reads the stable width rather than the scrollbar-narrow one.
    const over = measure.map(box => box.firstChild.scrollHeight > box.firstChild.clientHeight + 1);
    // The width the entries are actually laid out at: an empty list gains its scrollbar as this pass fills it, so the
    // width read before the writes is not the one the clips below are measured in. That settled width is what the keys
    // remember, so the next pass reuses these entries instead of repainting the whole list for a bar it drew itself.
    const settled = list.clientWidth;
    // A clip written above the reading position moves it: only then is the shift read again, after that write.
    const owner = k => { let j = -1; for (const [at, index] of starts) { if (at > k) break; j = index; } return j; };
    const anchorAt = anchor ? nodes.indexOf(anchor) : -1;
    const late = over.some((yes, k) => yes && (anchor ? owner(k) < anchorAt : above.some(step => step.li === nodes[owner(k)])));
    const measureShift = () => {
      if (anchor) return anchor.isConnected ? anchor.getBoundingClientRect().top - anchorTop : 0;
      if (!rewritten.length) return 0;
      let sum = 0;
      for (const step of above) if (step.li.isConnected) {
        const box = step.li.getBoundingClientRect();
        sum += (box.bottom - box.top) - (step.before.bottom - step.before.top);
      }
      // The browser may already have anchored this growth: correct only the scroll it has not supplied.
      return scrollBefore + sum - list.scrollTop;
    };
    if (!late) shift = measureShift();
    measure.forEach((box, i) => { if (over[i]) box.dataset.clip = 'split'; });
    if (late) shift = measureShift();
    if (Math.abs(shift) >= 1) list.scrollTop += Math.round(shift);
    // For the list's head: the entries this pass rewrote (with where each sat before) and whether its spans are stale.
    list._roundsRewritten = rewritten;
    list._roundSpansStale = structural || noteChanged || !!list._roundSpansStale;
    if (settled !== width) for (const {li} of rewritten) li.paintKey[ROW_PAINT_WIDTH] = settled;
    // A pass that changed entries ends by running handle-links' debounced scan of them now, so the decoration of
    // these entries lands in the pass that made them, never as visits during a later, unrelated one. The microtask runs
    // after the page's own mutation records are delivered, which is what fills the scanner's pending set.
    if (structural || rewritten.length) queueMicrotask(() => globalThis.opcHandleLinks?.flush?.());
    return nodes.length;
  }
  // A row's ☆ tapped: its own item (Dan's message, or the round's final reply) is starred, or unstarred if it is. The store
  // answers at once (optimistic) and tells its subscribers; the page repaints.
  function toggleStar(button) {
    const {item, store} = button; if (!item || !store?.available) return;
    void store.set(item, !store.isStarred(item.key));
  }
  // A row's read dot tapped: that round is marked read, or unread if it is; the store answers at once and the page
  // repaints from its notice. Nothing else in the list or the conversation moves.
  function toggleRead(dot) {
    const {readKey, read, store} = dot; if (!readKey || !store?.available) return;
    void store.set(readKey, !read);
  }
  const HOLD_MS = 450, SLOP = 10, SWALLOW_MS = 500;  // handle-links.js's hold, finger slop and swallowed click
  // @beacon[
  //   id=opc-pane@wireHold,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Press-and-hold on a rounds-list row (phone sheet and desktop panel alike), wired once per list: handle-links.js's proven gesture. A primary press on a row's jump (a mouse with no modifier) arms a HOLD_MS timer; for a finger, that one button's text selection and iOS callout are off for the press only (data-round-press; nothing blocked on touchstart, so a scroll that starts on a row still scrolls). Movement past SLOP, pointercancel (a scroll) or the list itself moving past SLOP under the press cancels; fired, it calls the page's open(li) (paintRounds' hold: the row's whole message), and the click that ends the press is swallowed (held) so the row never also jumps. A right-click, Android's long-press menu or the context-menu key on a row opens the same (its browser menu held back). A row with nothing to read whole (the round under way before any prose) is never armed.,
  // ]
  function wireHold(list) {
    if (list.roundsHold) return list.roundsHold;
    const doc = list.ownerDocument, win = doc.defaultView, h = list.roundsHold = {press: null, until: 0, open: null};
    const rowOf = target => { const button = target?.closest?.('.round-jump'); return button && list.contains(button) && button.parentElement?.whole ? button.parentElement : null; };
    const release = () => {
      const p = h.press; if (!p) return;
      clearTimeout(p.timer); p.button.removeAttribute('data-round-press'); h.press = null;
      if (p.fired) h.until = performance.now() + SWALLOW_MS;  // the click this press still ends in
    };
    list.addEventListener('pointerdown', event => {
      release();
      const li = h.open && event.isPrimary && event.button === 0 && !(event.pointerType === 'mouse' && (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)) ? rowOf(event.target) : null;
      if (!li) return;
      const p = h.press = {id: event.pointerId, x: event.clientX, y: event.clientY, touch: event.pointerType !== 'mouse', button: li.jumpButton, li, fired: false, scroll: list.scrollTop};
      if (p.touch) p.button.setAttribute('data-round-press', '');
      p.timer = setTimeout(() => {
        if (h.press !== p || !h.open) return;
        p.fired = true; h.until = performance.now() + SWALLOW_MS;
        if (p.touch) { try { win.navigator.vibrate?.(10); } catch (_) { /* optional */ } doc.getSelection?.()?.removeAllRanges(); }
        h.open(p.li);
      }, HOLD_MS);
    });
    win.addEventListener('pointermove', event => {
      const p = h.press; if (p && event.pointerId === p.id && !p.fired && Math.hypot(event.clientX - p.x, event.clientY - p.y) > SLOP) release();
    }, true);
    for (const type of ['pointerup', 'pointercancel']) win.addEventListener(type, event => { if (h.press && event.pointerId === h.press.id) release(); }, true);
    // The list moving under the press (not a scroll event left over from before it) cancels it.
    list.addEventListener('scroll', () => { const p = h.press; if (p && !p.fired && Math.abs(list.scrollTop - p.scroll) > SLOP) release(); }, {passive: true});
    list.addEventListener('contextmenu', event => {
      const li = h.open ? rowOf(event.target) : null; if (!li) return;
      event.preventDefault();
      if (h.press?.fired) return;  // the hold still down already opened it (Android's own long-press menu)
      release(); h.until = 0; h.open(li);
    });
    return h;
  }
  // Whether a row's click is the end of a hold that already opened its whole message (then it jumps nowhere).
  function held(list) {
    const h = list.roundsHold;
    if (!h || performance.now() >= h.until) return false;
    h.until = 0; return true;
  }
  // @beacon[
  //   id=opc-pane@placeRounds,
  //   slice_labels=opc-pane,opc-rounds,
  //   kind=ast,
  //   comment=Places the phone or desktop Rounds list without moving the conversation: the nearest listed row to a sequence and epoch, the earliest unread round from its first row for 'first', or the first listed note for 'note'. The target sits near the list top; the newest is the fallback for ordinary placement, and a notes opening with no listed note starts at the top. Answers the row placed.,
  // ]
  function placeRounds(list, at) {
    const rows = [...list.children];
    let row = null, target = null;
    if (at === 'note') {
      const note = list.querySelector('.round-note:not([hidden]):not([data-versions-only])');
      target = note?.closest('.round-note-fold')?.querySelector('summary') || note;
      row = note?.closest('li');
    } else if (at === 'first') {
      const first = list.querySelector('[data-state="first"]');
      row = first && (rows.find(li => li.dataset.round === first.dataset.round) || first);
    } else if (at && Number.isSafeInteger(at.seq)) {
      const below = rows.findIndex(li => li.at?.epoch === at.epoch && li.at.seq > at.seq);
      row = below < 0 ? rows.at(-1) : rows[Math.max(0, below - 1)];
    }
    if (!row) { list.scrollTop = at === 'note' ? 0 : list.scrollHeight; return null; }
    const peek = Math.min(PEEK, list.clientHeight / 8);
    const to = Math.max(0, Math.round(list.scrollTop + (target || row).getBoundingClientRect().top - list.getBoundingClientRect().top - peek));
    if (Math.abs(list.scrollTop - to) >= 1) list.scrollTop = to;
    return row;
  }
  // The list's place as the pill opens it and at each ★ tap (both pages, both list modes): the earliest unread round
  // while the list holds one (paintRounds' data-state="first"; the ★ view never hides an unread round), else Dan's place.
  function placeOpening(list, at) {
    return placeRounds(list, at !== 'note' && list.querySelector('[data-state="first"]') ? 'first' : at);
  }
  // @beacon[
  //   id=opc-pane@wireMessageDoubleTap,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Two nearby short taps on a visible message immediately land its prose. An optional assistant-card target lets a third tap in the same screen position continue to the card top even after the prose jump. Controls, scrolls, holds and active selections stay native. The same press recognizer serves note disclosure.,
  // ]
  function wireMessageDoubleTap(scroller, card, body, land, topOf = null) {
    const proseAt = target => {
      const row = target.closest?.(card);
      const prose = row && scroller.contains(row) ? row.querySelector(':scope > ' + body) : null;
      return prose?.getBoundingClientRect().height ? prose : null;
    };
    wireNearbyTaps(scroller, proseAt, prose => {
      const top = topOf?.(prose.parentElement);
      land(prose);  // Never wait for the third tap.
      return top ? () => land(top) : null;
    });
  }
  function wireNearbyTaps(scroller, pick, doubleTap) {
    const doc = scroller.ownerDocument, gap = 350, hold = 275, slop = 10;
    const controls = 'summary,button,a,input,textarea,select,label,[role="button"],[role="link"],[contenteditable]';
    const listeners = new AbortController(), signal = listeners.signal;
    const on = (node, event, fn, passive = false) => node.addEventListener(event, fn, {passive, signal});
    let press = null, first = null, lastTouch = -Infinity;
    const clear = () => { press = first = null; };
    const selected = () => doc.getSelection()?.isCollapsed === false;
    const blocked = target => !scroller.contains(target) || target.closest?.(controls);
    const distance = (x, y, p) => Math.hypot(x - p.x, y - p.y);
    const down = (event, point, kind) => {
      const previous = first;
      clear();
      if (selected() || blocked(event.target)) return;
      const target = pick(event.target);
      const {clientX: x, clientY: y} = point, top = scroller.scrollTop;
      const nearby = previous?.kind === kind &&
        event.timeStamp - previous.at <= gap && distance(x, y, previous) <= 24 && Math.abs(top - previous.top) <= slop;
      // The second tap can move content under a stationary finger. Keep the original card, not the new hit target.
      const third = nearby && previous.next && scroller.contains(previous.target) &&
        (previous.target === target || previous.jumped) ? previous.next : null;
      if (!target && !third) return;
      const second = nearby && !previous.next && previous.target === target;
      press = {target, x, y, kind, id: point.identifier, at: event.timeStamp, second, third, top};
      // Mouse word selection starts at the second down, not at dblclick. Leave the first down and ordinary drag alone.
      if (kind === 'mouse' && (third || second && event.detail === 2)) event.preventDefault();
    };
    const move = point => {
      if (press && distance(point.clientX, point.clientY, press) > slop) clear();
    };
    const up = (event, point, kind) => {
      const p = press;
      clear();
      if (!p || p.kind !== kind || p.id !== point.identifier || selected() ||
          event.timeStamp - p.at > hold || distance(point.clientX, point.clientY, p) > slop ||
          Math.abs(scroller.scrollTop - p.top) > slop || blocked(event.target) || pick(event.target) !== p.target) return;
      if (!p.second && !p.third) { first = {...p, at: event.timeStamp}; return; }
      if (kind === 'touch' && !event.cancelable) return;
      event.preventDefault();
      if (p.third) { p.third(); return; }
      const next = doubleTap(p.target);
      if (next) first = {...p, next, at: event.timeStamp, top: scroller.scrollTop, jumped: Math.abs(scroller.scrollTop - p.top) > slop};
    };
    const noteTouch = event => { lastTouch = event.timeStamp; };
    on(scroller, 'touchstart', event => {
      noteTouch(event);
      if (event.touches?.length === 1) down(event, event.touches[0], 'touch'); else clear();
    }, true);
    on(scroller, 'touchmove', event => {
      if (press?.kind === 'touch' && event.touches?.length === 1) move(event.touches[0]); else clear();
    }, true);
    on(scroller, 'touchend', event => {
      noteTouch(event);
      if (event.touches?.length === 0 && event.changedTouches?.length === 1) up(event, event.changedTouches[0], 'touch'); else clear();
    });
    on(scroller, 'touchcancel', clear, true);
    const realMouse = event => !(event.sourceCapabilities?.firesTouchEvents ?? (event.timeStamp - lastTouch < gap));
    on(scroller, 'mousedown', event => {
      if (!realMouse(event)) return;
      if (event.button || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) clear();
      else down(event, event, 'mouse');
    });
    on(scroller, 'mousemove', event => { if (press?.kind === 'mouse') move(event); }, true);
    on(doc, 'mouseup', event => {
      if (press?.kind === 'mouse' && realMouse(event)) up(event, event, 'mouse');
    });
    on(scroller, 'contextmenu', clear);
    return () => listeners.abort();
  }
  globalThis.opcSeenLatest = Object.freeze({create: createSeenTracker, unread, paintBadge, paintNotes, pulseBadge, paintRounds, placeRounds, placeOpening, summary, listSummary, markAllRead, offerUndo, firstLine,
    readReplies, roundOf, nextUnread, unreadBelow, wireMessageDoubleTap, roundNoteFolds, noteDisclosure, noteSummary, PULSE_MS, UNDO_MS});
})();
