// The standalone sectioner, offline: real Markdown structure, exact DP oracle, fake note-writer/storage/clock.
// No page, browser, provider request, key or production server. Five measured documents are stripped recipes.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto, createHash } = require('node:crypto');
const { load, loadText, FILES } = require('./fixtures/read-aloud-doc/reconstruct.cjs');
const source = fs.readFileSync(path.join(__dirname, '../static/read-aloud-doc.js'), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));
const sha = text => createHash('sha256').update(text).digest('hex');

function boot(globals = {}) {
  const context = vm.createContext({ crypto: webcrypto, TextEncoder, AbortController, setTimeout, clearTimeout, ...globals });
  vm.runInContext(source, context, { filename: 'read-aloud-doc.js' });
  return context.opcReadAloudDoc;
}
function storage() {
  const values = new Map();
  return { values, getItem: key => values.get(key) || null, setItem: (key, value) => values.set(key, value) };
}
const response = text => ({ ok: true, json: async () => ({ schemaVersion: 1, text }) });
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
}
function body(text, chars) { return text + ' word'.repeat(Math.ceil(chars / 5)).slice(0, Math.max(0, chars - text.length)); }
function topicDoc(count = 4, size = 23000) {
  return Array.from({ length: count }, (_, i) => `# Topic ${i + 1}\n\n` + body(`First words for topic ${i + 1}. `, size) + '\n\n').join('');
}
function checkPlan(plan, input, max = 48000) {
  const text = input.replace(/\r\n?/g, '\n');
  assert.equal(plan.text, text);
  assert.equal(plan.sections.map(s => s.text).join(''), text);
  let end = 0;
  for (const s of plan.sections) {
    assert.equal(s.start, end);
    assert.equal(s.text, text.slice(s.start, s.end));
    assert.equal(s.chars, s.end - s.start);
    assert.equal(s.oversized, s.chars > max);
    assert.equal(s.minutes, Math.ceil(s.chars / 1200));
    assert.ok(s.title.length <= 70);
    end = s.end;
  }
  assert.equal(end, text.length);
}

test('bare load needs no DOM, storage, player, hashing or page integration', () => {
  const context = vm.createContext({});
  vm.runInContext(source, context);
  assert.deepEqual(Object.keys(context.opcReadAloudDoc).sort(), ['constants', 'prepare', 'section', 'sectionKey', 'units']);
  assert.equal(context.opcReadAloudDoc.section('Plain text.').sections[0].text, 'Plain text.');
  assert.doesNotMatch(fs.readFileSync(path.join(__dirname, '../static/glimpse.html'), 'utf8'), /read-aloud(-doc)?\.js/);
  // Piece (b): index.html is the sole desktop opcReadAloud owner (loads read-aloud-doc.js before read-aloud.js);
  // m.html owns /m and sessions.html keeps its pair for standalone /sessions fallback only.
  for (const page of ['index.html', 'm.html', 'sessions.html']) {
    const html = fs.readFileSync(path.join(__dirname, '../static', page), 'utf8');
    const docMatch = /<script\s+src="\/?read-aloud-doc\.js"/.exec(html);
    const playerMatch = /<script\s+src="\/?read-aloud\.js"/.exec(html);
    assert.ok(docMatch && playerMatch && docMatch.index < playerMatch.index, page + ' loads read-aloud-doc.js before read-aloud.js');
  }
});

test('units keep exact canonical offsets, heading adjacency, fences, tables and top-level list items', () => {
  const api = boot();
  const text = '\n# Heading\r\nParagraph without a blank.\r\n\r\n- First item\r\n  - Nested item\r\n  Continuation.\r\n\r\n  Still in the first item.\r\n- Second item\r\n\r\n```md\r\n# Not a heading\r\n\r\n- Not a list\r\n```\r\n\r\n| A | B |\r\n|---|---|\r\n| C | D |\r\n\r\n---\r\n\r\nTail.';
  const canonical = text.replace(/\r\n?/g, '\n');
  const blocks = api.units(text);
  assert.deepEqual(plain(blocks.map(u => u.kind)), ['heading', 'para', 'item', 'item', 'code', 'table', 'rule', 'para']);
  let end = 0;
  for (const u of blocks) {
    assert.ok(u.start >= end);
    assert.equal(u.text, canonical.slice(u.start, u.end));
    end = u.end;
  }
  assert.match(blocks[2].text, /Nested item[\s\S]*Still in the first item/);
  assert.match(blocks[4].text, /# Not a heading[\s\S]*- Not a list/);
  assert.equal(blocks[4].text.match(/```/g).length, 2);
});

test('ordered and nested lists, nested fences, setext headings and no-leading-pipe tables stay structured', () => {
  const api = boot();
  const text = 'Title\n=====\n\nA | B\n---|---\n1 | 2\n\n1. First\n   1. Nested\n   ```md\n# In code\n- In code too\n   ```\n2. Second\n\n~~~text\n# Unclosed code';
  const blocks = api.units(text);
  assert.deepEqual(plain(blocks.map(u => [u.kind, u.level])), [['heading', 1], ['table', 0], ['item', 0], ['item', 0], ['code', 0]]);
  assert.match(blocks[2].text, /# In code[\s\S]*- In code too/);
  assert.equal(blocks.at(-1).text, '~~~text\n# Unclosed code');
  assert.equal(api.units('- ```md\n  # In the item fence\n  ```\n- Next').length, 2);
});

test('final sizing constants, inclusive DOC_ONE and square-root target are the written design, not the prototype', () => {
  const api = boot();
  assert.deepEqual(plain(api.constants), { SECTION_MAX: 48000, DOC_ONE: 24000 });
  for (const [n, target] of [[0, 16000], [48000, 16000], [200000, Math.sqrt(800000000)], [400000, 40000], [1000000, 40000]]) {
    assert.equal(api.section('x'.repeat(n)).target, target);
  }
  for (const n of [23289, 24000]) {
    const text = ('# Heading\n\n' + 'A sentence.\n\n'.repeat(3000)).slice(0, n), plan = api.section(text);
    assert.equal(plan.sections.length, 1);
    checkPlan(plan, text);
  }
  const text = topicDoc(2, 12000), plan = api.section(text);
  assert.ok(plan.chars > 24000);
  checkPlan(plan, text);
});

// Exhaustive oracle on a small candidate set. Its only inputs are the documented costs and unit starts.
function optimum(blocks, length, factor = 1) {
  const target = Math.max(16000, Math.min(40000, Math.sqrt(length * 4000)));
  const starts = blocks.map(u => u.start).concat(length); starts[0] = 0;
  const cutCost = u => u.kind === 'heading' ? [0, 0, 0.3, 1, 2, 3, 3][u.level] : u.kind === 'rule' ? 3 : 6;
  let best = Infinity, cuts;
  function walk(i, score, ends) {
    if (i === blocks.length) { if (score < best) { best = score; cuts = ends; } return; }
    for (let j = i + 1; j <= blocks.length; j++) {
      const size = starts[j] - starts[i];
      if (size > 48000 && j - i > 1) break;
      const dev = (size - target) / target;
      const cost = factor * dev * dev * (dev < 0 ? 3 : 1) + (size < 4000 ? 6 : 0) + (j < blocks.length ? cutCost(blocks[j]) : 0);
      walk(j, score + cost, ends.concat(starts[j]));
    }
  }
  walk(0, 0, []);
  return { cost: best, ends: cuts };
}
test('DP minimizes the stated cut and section costs, including rule=3 and no undocumented times-four', () => {
  const api = boot();
  let differentFromPrototype = false;
  for (let variant = 0; variant < 20; variant++) {
    const text = Array.from({ length: 5 }, (_, i) => {
      const prefix = i === 2 ? '---\n\n' : '#'.repeat(1 + (i + variant) % 6) + ` Topic ${i}\n\n`;
      return prefix + body('Words. ', 3500 + ((variant * 4137 + i * 7119) % 11000)) + '\n\n';
    }).join('');
    const blocks = api.units(text), expected = optimum(blocks, text.length), prototype = optimum(blocks, text.length, 4);
    const plan = api.section(text);
    assert.deepEqual(plain(plan.sections.map(s => s.end)), expected.ends);
    differentFromPrototype ||= JSON.stringify(expected.ends) !== JSON.stringify(prototype.ends);
    checkPlan(plan, text);
  }
  assert.ok(differentFromPrototype, 'the oracle includes a load-bearing multiplier regression');
});

test('oversized prose gains sentence cuts, keeps every character and never cuts at Dr. or inside a nested fence', () => {
  const api = boot();
  const text = 'Dr. Smith explains this point in an ordinary sentence. '.repeat(2500);
  const plan = api.section(text);
  checkPlan(plan, text);
  assert.ok(plan.sections.length >= 3);
  assert.ok(plan.sections.every(s => !s.oversized));
  assert.ok(plan.sections.every(s => !/Dr\.\s*$/.test(s.text)));
  const nested = '- Introductory sentence.\n  ```text\n' + 'Code. Not a prose boundary.\n'.repeat(2400) + '  ```\n- Next item.';
  const nestedPlan = api.section(nested);
  checkPlan(nestedPlan, nested);
  assert.ok(nestedPlan.sections.some(s => s.oversized));
  for (const s of nestedPlan.sections) assert.notEqual((s.text.match(/```/g) || []).length, 1);
});

test('a single oversized fence/table/unbreakable sentence uses the explicit indivisible-unit exception, never a refusal', () => {
  const api = boot();
  for (const text of ['```text\n' + 'X'.repeat(60000) + '\n```', '| A | B |\n|---|---|\n| ' + 'X'.repeat(60000) + ' | Y |', 'X'.repeat(60000)]) {
    const plan = api.section(text);
    checkPlan(plan, text);
    assert.equal(plan.sections.length, 1);
    assert.equal(plan.sections[0].oversized, true);
  }
});

test('oversized list items never split their first-line fence or a nested table, including no-leading-pipe tables', () => {
  const api = boot();
  for (const prefix of ['- ', '1. ', '  + ']) {
    const text = prefix + '```text\n' + 'Code sentence one. '.repeat(3500) + '\n```\n- tail\n';
    const plan = api.section(text);
    checkPlan(plan, text);
    assert.ok(plan.sections[0].oversized);
    assert.equal((plan.sections[0].text.match(/```/g) || []).length, 2);
    assert.ok(plan.sections.every(s => (s.text.match(/```/g) || []).length !== 1));
  }
  for (const [heading, row] of [['  | A | B |\n  |---|---|\n', '  | cell one. cell two. | more. text. here. |\n'],
    ['  A | B\n  ---|---\n', '  cell one. cell two. | more. text. here.\n']]) {
    const text = '- Intro.\n' + heading + row.repeat(1400) + '- tail\n';
    const plan = api.section(text);
    checkPlan(plan, text);
    assert.ok(plan.sections[0].oversized);
    assert.ok(plan.sections[0].text.includes(row.repeat(1400)));
    assert.equal(plan.sections[1].text, '- tail\n');
  }
});

test('deterministic titles clean headings, name continuations and keep a real first bold lead-in or sentence', () => {
  const api = boot();
  assert.equal(api.section('# [ap:ABC123] 🔊 **The** `plan` [a926e7b7] #topic\n\nWords.').sections[0].title, 'The plan');
  assert.equal(api.section('**The first point** is this.').sections[0].title, 'The first point');
  assert.equal(api.section('The opening sentence. More follows.').sections[0].title, 'The opening sentence.');
  assert.equal(api.section('1. The first step. Another sentence.').sections[0].title, 'The first step.');
  assert.equal(api.section('> A quoted opening. More follows.').sections[0].title, 'A quoted opening.');
  assert.equal(api.section('> **The bold lead-in** is this.').sections[0].title, 'The bold lead-in');
  assert.ok(api.section('# ' + 'A long heading '.repeat(12) + '\n\nWords.').sections[0].title.length <= 70);
  const text = '# Book\n\n## Active topic\n\n' + Array.from({ length: 4 }, (_, i) => body(`**Point ${i + 1}** More words. `, 20000) + '\n\n').join('');
  const plan = api.section(text);
  assert.equal(plan.sections.length, 2);
  assert.equal(plan.sections[0].title, 'Book');
  assert.equal(plan.sections[1].title, 'Active topic · Point 3');
  const continued = api.section(text.replace(/\*\*Point \d\*\*/g, 'Plain words'));
  assert.equal(continued.sections[1].title, 'Active topic (continued)');
  assert.deepEqual(plain(api.section(text)), plain(plan));
});

test('raw text is readable; empty, image-only and gathered-tags results explicitly have nothing to play', () => {
  const api = boot();
  for (const text of ['', '  \n\t', '![](file:///image.png)', '# Gallery\n\n![A photo](file:///a.png)\n\n<img src="b.png">', '- #one\n- #two']) {
    const plan = api.section(text);
    assert.equal(plan.empty, true, text);
    assert.equal(plan.message, 'Nothing to read aloud here');
    assert.equal(plan.sections.length, 0);
  }
  assert.equal(api.section('# Gathered vocabulary\n\n#one 4 nodes', { gatheredTags: true }).empty, true);
  assert.equal(api.section('A raw text document.').empty, false);
});

test('numeric-only prose, dates and numeric list items remain readable, even beside a tag', () => {
  const api = boot();
  for (const text of ['42', '- 42\n- 7', '2026-11-06', '3.14159', '- #topic\n- 42']) {
    const plan = api.section(text);
    assert.equal(plan.empty, false, text);
    checkPlan(plan, text);
  }
  assert.equal(api.section('- #first (42)\n- #second (7)').empty, true);
});

test('Unicode tags are removed and long continuation titles retain their distinguishing suffix', () => {
  const api = boot();
  assert.equal(api.section('# The plan #日本語 #café\n\nWords.').sections[0].title, 'The plan');
  assert.equal(api.section('- #日本語\n- #café').empty, true);
  const prefix = '# ' + 'A descriptive heading '.repeat(5) + '\n\n';
  const text = prefix + Array.from({ length: 4 }, (_, i) => body(`**Point ${i + 1}** More words. `, 20000) + '\n\n').join('');
  const plan = api.section(text);
  assert.match(plan.sections[1].title, / · Point 3$/);
  assert.ok(plan.sections[1].title.length <= 70);
  const continued = api.section(text.replace(/\*\*Point \d\*\*/g, 'Plain words'));
  assert.match(continued.sections[1].title, / \(continued\)$/);
  assert.ok(continued.sections[1].title.length <= 70);
});

test('image-only detection handles reference images and balanced/escaped image targets without hiding real prose', () => {
  const api = boot();
  for (const text of ['![Photo][p]\n\n[p]: image.png', '![Photo][]\n\n[Photo]: image.png',
    '![Photo]\n\n[Photo]: image.png', '![](image(one).png)', '![](image(one(two)).png)', '![](image\\(one\\).png)']) {
    assert.equal(api.section(text).empty, true, text);
  }
  assert.equal(api.section('A caption to read.\n\n![Photo][p]\n\n[p]: image.png').empty, false);
  assert.equal(api.section('![Unfinished](image.png').empty, false);
});

test('section keys hash stable identity separately from canonical text, exactly matching the server View grammar', async () => {
  const api = boot(), identity = 'subtree:stable-root', text = '## Words\r\n\r\nRead this.';
  const key = await api.sectionKey(identity, text);
  assert.deepEqual(plain(key), { backend: 'view', conversation: 'doc-' + sha(identity).slice(0, 16),
    message: 'sec-' + sha(text.replace(/\r\n/g, '\n')).slice(0, 24), part: 'text' });
  assert.equal((await api.sectionKey(identity, 'Changed.')).conversation, key.conversation);
  assert.notEqual((await api.sectionKey(identity, 'Changed.')).message, key.message);
  assert.notEqual((await api.sectionKey('other identity', text)).conversation, key.conversation);
});

test('prepare returns deterministic sections immediately and makes one progressive skeleton-only sealed titling call', async () => {
  const api = boot(), held = deferred(), calls = [], store = storage(), text = topicDoc();
  const plan = await api.prepare({ identity: 'doc identity', text }, { storage: store, fetch: (...args) => { calls.push(args); return held.promise; } });
  assert.equal(plan.titlesStatus, 'pending');
  assert.equal(calls.length, 1);
  assert.equal(plan.sections[0].title, 'Topic 1');
  const boundaries = plain(plan.sections.map(({ start, end, chars, key, sourceHash }) => ({ start, end, chars, key, sourceHash })));
  const [url, request] = calls[0], payload = JSON.parse(request.body);
  assert.equal(url, '/api/note-writer');
  assert.equal(request.method, 'POST');
  assert.deepEqual(Object.keys(payload).sort(), ['effort', 'model', 'schemaVersion', 'system', 'user']);
  assert.equal(payload.model, 'claude-haiku-5-5');
  assert.equal(payload.effort, 'low');
  assert.match(payload.system, /WHOLE section, not just its first heading/);
  assert.ok(payload.user.length < text.length / 10);
  held.resolve(response(plan.sections.map((_, i) => `${i + 1} | A whole topic | Covers all of this section.`).join('\n')));
  assert.equal(await plan.titled, plan);
  assert.equal(plan.titlesStatus, 'model');
  assert.ok(plan.sections.every(s => s.title === 'A whole topic'));
  assert.deepEqual(plain(plan.sections.map(({ start, end, chars, key, sourceHash }) => ({ start, end, chars, key, sourceHash }))), boundaries);
  assert.equal(store.values.size, 1);
  assert.ok([...store.values.keys()][0].endsWith(sha(text)));
  const serialized = [...store.values.values()][0];
  assert.doesNotMatch(serialized, /word word word/);  // only boundaries/titles, never another document copy
});

test('a skeleton has only the first 14 headings and first 220 prose characters per section, never the tail', async () => {
  const api = boot();
  const text = Array.from({ length: 30 }, (_, i) => `### Heading ${i}\n\n` + (i ? '' : 'EARLY SAMPLE ' + 'e'.repeat(300)) + '\n').join('') + 'TAIL MUST NEVER BE SENT';
  let payload;
  const plan = await api.prepare({ identity: 'skeleton', text }, { storage: null,
    fetch: async (_, request) => { payload = JSON.parse(request.body); return response('1 | The entire section | All headings.'); } });
  await plan.titled;
  assert.equal((payload.user.match(/^\s*- Heading /gm) || []).length, 14);
  assert.match(payload.user, /and 16 more headings/);
  assert.doesNotMatch(payload.user, /TAIL MUST NEVER BE SENT/);
  assert.equal(payload.user.match(/first words: (.*)/)[1].length, 220);
  assert.match(payload.user, /    - Heading 0/); // h3 retains its level indentation
});

test('partial and malformed titles leave deterministic rows intact and can never move a section', async () => {
  const api = boot();
  const text = topicDoc(), base = api.section(text);
  const plan = await api.prepare({ identity: 'partial', text }, { storage: null,
    fetch: async () => response('1 | The first topic | A useful line.\n2 | One | Invalid short title.\n999 | No such section | Invalid.\n1 | A duplicate title | Not used.\nnot a title') });
  await plan.titled;
  assert.equal(plan.sections[0].title, 'The first topic');
  assert.equal(plan.sections[1].title, base.sections[1].title);
  assert.deepEqual(plain(plan.sections.map(s => s.end)), plain(base.sections.map(s => s.end)));
});

test('HTTP, network, JSON and malformed-output failures keep deterministic titles without retries', async () => {
  const failures = [async () => ({ ok: false, status: 409 }), async () => { throw new Error('offline'); },
    async () => ({ ok: true, json: async () => { throw new Error('bad JSON'); } })];
  for (const fetch of failures) {
    const api = boot(), text = topicDoc(2), expected = api.section(text);
    let calls = 0;
    const plan = await api.prepare({ identity: 'failure', text }, { fetch: () => { calls++; return fetch(); }, storage: null });
    await plan.titled;
    assert.equal(plan.titlesStatus, 'error');
    assert.ok(plan.titlesError.length > 0);
    assert.equal(calls, 1);
    assert.deepEqual(plain(plan.sections.map(s => [s.title, s.covers])), plain(expected.sections.map(s => [s.title, s.covers])));
  }
  let malformedCalls = 0;
  const api = boot(), text = topicDoc(2), expected = api.section(text);
  const plan = await api.prepare({ identity: 'failure', text },
    { fetch: async () => { malformedCalls++; return response('not the requested lines'); }, storage: null });
  await plan.titled;
  assert.equal(plan.titlesStatus, 'fallback');
  assert.equal(malformedCalls, 1);
  assert.deepEqual(plain(plan.sections.map(s => [s.title, s.covers])), plain(expected.sections.map(s => [s.title, s.covers])));
});

test('the titling call has no client-side timer or abort signal, and an error status is reported without caching', async () => {
  const api = boot(), store = storage(), held = deferred();
  let signal, timers = 0;
  const plan = await api.prepare({ identity: 'no timer', text: topicDoc(2) }, { storage: store,
    timers: { setTimeout: () => { timers++; return 1; }, clearTimeout: () => { timers++; } },
    fetch: (_, request) => { signal = request.signal; return held.promise; } });
  const titles = plain(plan.sections.map(s => s.title));
  assert.equal(timers, 0);
  assert.equal(signal, undefined);
  held.resolve({ ok: false, status: 503 });
  await plan.titled;
  assert.equal(plan.titlesStatus, 'error');
  assert.match(plan.titlesError, /note writer answered HTTP 503/);
  assert.deepEqual(plain(plan.sections.map(s => s.title)), titles);
  assert.equal(JSON.parse([...store.values.values()][0]).titlesStatus, 'pending',
    'a failed titling is never cached as an answer: the cache keeps only the deterministic pending state');
});

test('per-device document-hash cache reuses boundaries/titles but keys always use the current identity', async () => {
  const api = boot(), store = storage(), text = topicDoc(2);
  let calls = 0;
  const options = { storage: store, fetch: async () => { calls++; return response('1 | Cached whole topic | Whole section.'); } };
  const first = await api.prepare({ identity: 'first root', text }, options); await first.titled;
  // A fresh module stands in for a page reload on the same device.
  const next = await boot().prepare({ identity: 'second root', text }, options); await next.titled;
  assert.equal(calls, 1);
  assert.equal(next.hash, first.hash);
  assert.deepEqual(plain(next.sections.map(s => s.title)), plain(first.sections.map(s => s.title)));
  assert.notEqual(next.sections[0].key.conversation, first.sections[0].key.conversation);
  assert.equal(next.sections[0].key.message, first.sections[0].key.message);
  const changed = text.replace('First words for topic 2', 'Other words for topic 2'); // same length, one section only
  const edit = await api.prepare({ identity: 'first root', text: changed }, options); await edit.titled;
  assert.equal(calls, 2);
  assert.notEqual(edit.hash, first.hash);
  assert.equal(edit.sections[0].key.message, first.sections[0].key.message);
  assert.notEqual(edit.sections[1].key.message, first.sections[1].key.message);
  assert.equal(edit.sections[1].key.conversation, first.sections[1].key.conversation);
});

test('concurrent opens share one titling call; unavailable/corrupt storage cannot block sections or titles', async () => {
  const api = boot(), held = deferred(), text = topicDoc(2), store = storage();
  let calls = 0;
  const options = { storage: store, fetch: () => { calls++; return held.promise; } };
  const one = await api.prepare({ identity: 'one', text }, options);
  const two = await api.prepare({ identity: 'two', text }, options);
  assert.equal(calls, 1);
  held.resolve(response('1 | A shared title | First section.'));
  await Promise.all([one.titled, two.titled]);
  assert.equal(one.sections[0].title, two.sections[0].title);
  for (const saved of [{ getItem: () => '{not JSON', setItem: () => { throw new Error('full'); } },
    { getItem: () => { throw new Error('denied'); }, setItem: () => { throw new Error('denied'); } }]) {
    const plan = await boot().prepare({ identity: 'unavailable storage', text }, { storage: saved, fetch: async () => response('1 | A valid title | First section.') });
    await plan.titled;
    assert.equal(plan.sections[0].title, 'A valid title');
  }
  const empty = await api.prepare({ identity: 'empty', text: '![](a.png)' }, { storage: null, fetch: () => assert.fail('nothing to title') });
  await empty.titled;
  assert.equal(empty.empty, true);
});

test('five stripped measured documents preserve coverage, bounds, deterministic cuts and the long-list regression', t => {
  const api = boot();
  const counts = { 'master-spec-subtree': 14, 'manager-sessions-instructions': 22, 'manager-app-dock': 6, categorization: 2, skyview: 1 };
  for (const name of Object.keys(FILES)) {
    const text = loadText(name), recipe = load(name), began = performance.now(), plan = api.section(text), elapsed = performance.now() - began;
    assert.equal(text.length, recipe.source.chars);
    assert.equal(plan.sections.length, counts[name]);
    checkPlan(plan, text);
    assert.ok(plan.sections.every(s => !s.oversized));
    assert.deepEqual(plain(api.section(text).sections), plain(plan.sections));
    t.diagnostic(`${name}: ${text.length} characters, ${plan.sections.length} sections, ${elapsed.toFixed(1)} ms`);
  }
  const recipe = load('manager-app-dock'), text = loadText('manager-app-dock'), blocks = api.units(text);
  assert.equal(recipe.observed.longest_list_block.chars, 80317);
  const line = recipe.observed.longest_list_block.first_line - 1;
  const start = text.split('\n').slice(0, line).join('\n').length + 1;
  assert.equal(blocks.filter(u => u.kind === 'item' && u.start >= start && u.start < start + 80317).length, 26);
});

test('a million-character structured document sections without a whole-document model call or long pause', t => {
  const api = boot();
  const text = topicDoc(100, 9990).slice(0, 1000000);
  api.section(text); // warm the VM for a timing observation, not a device-performance claim
  const began = performance.now(), plan = api.section(text), elapsed = performance.now() - began;
  checkPlan(plan, text);
  assert.ok(elapsed < 1000, `unexpected algorithmic slowdown: ${elapsed} ms`);
  t.diagnostic(`million-character fixture: ${elapsed.toFixed(1)} ms, ${plan.sections.length} sections (Node, not an iPhone measurement)`);
});
