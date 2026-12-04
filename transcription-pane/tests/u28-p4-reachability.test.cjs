/* U28 P4 · static ownership and reachability over the production desktop files.
 *
 * These checks read the actual bytes of static/sessions.js, static/sessions.html and
 * static/index.html. A comment, an export's existence or a call to anything named like the
 * owner is not evidence: the bodies below are extracted and their statements inspected.
 * There is no JS parser in this tree, so extraction is a small lexical scanner that blanks
 * comments, strings, template literals and regex literals before matching braces, then reads
 * the real slice for the reported text.
 *
 * Plan: [ap:VGXNT2] rev 1 F3 §3 (adapter bodies and their mechanical rule, writer sets), P4,
 * §5 P4 static rows (T2, T3, T6), with the F5 nothing-loaded guard (T13, T15).
 * Base: 2ce2a885 (tree a3013e73).
 * The reset/reconnect row is red at the base; the other five rows are preserved behaviour.
 */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const STATIC = path.join(__dirname, '..', 'static');
const read = name => fs.readFileSync(path.join(STATIC, name), 'utf8');
const sessionsSource = read('sessions.js');
const sessionsHtml = read('sessions.html');
const indexHtml = read('index.html');

// ---------------------------------------------------------------- lexical extraction
// Blank out comments, quoted strings, template literals and regex literals, keeping every
// offset and newline so brace matching and line numbers stay true to the file.
function mask(source) {
  const out = source.split('');
  const length = source.length;
  const blank = (from, to) => { for (let i = from; i < to; i++) if (out[i] !== '\n') out[i] = ' '; };
  let i = 0, previous = '';
  const regexAfter = new Set(['', '(', ',', '=', ':', '[', '!', '&', '|', '?', '{', '}', ';',
    '+', '-', '*', '%', '<', '>', '~', '^']);
  while (i < length) {
    const c = source[i];
    if (c === '/' && source[i + 1] === '/') {
      const end = source.indexOf('\n', i);
      blank(i, end < 0 ? length : end);
      i = end < 0 ? length : end;
      continue;
    }
    if (c === '/' && source[i + 1] === '*') {
      const end = source.indexOf('*/', i + 2);
      const stop = end < 0 ? length : end + 2;
      blank(i, stop);
      i = stop;
      continue;
    }
    if (c === '"' || c === "'") {
      let j = i + 1;
      while (j < length) {
        if (source[j] === '\\') { j += 2; continue; }
        if (source[j] === c) { j++; break; }
        if (source[j] === '\n') break;
        j++;
      }
      blank(i, j);
      i = j;
      continue;
    }
    if (c === '`') {
      let j = i + 1;
      while (j < length) {
        if (source[j] === '\\') { j += 2; continue; }
        if (source[j] === '`') { j++; break; }
        if (source[j] === '$' && source[j + 1] === '{') {
          let depth = 0;
          while (j < length) {
            if (source[j] === '\\') { j += 2; continue; }
            if (source[j] === '{') depth++;
            else if (source[j] === '}') { depth--; if (!depth) { j++; break; } }
            else if (source[j] === '`') {
              j++;
              while (j < length && source[j] !== '`') { if (source[j] === '\\') j += 2; else j++; }
            }
            j++;
          }
          continue;
        }
        j++;
      }
      blank(i, j);
      i = j;
      continue;
    }
    if (c === '/' && regexAfter.has(previous)) {
      let j = i + 1, inClass = false;
      while (j < length) {
        if (source[j] === '\\') { j += 2; continue; }
        if (source[j] === '[') inClass = true;
        else if (source[j] === ']') inClass = false;
        else if (source[j] === '/' && !inClass) { j++; break; }
        else if (source[j] === '\n') break;
        j++;
      }
      while (j < length && /[a-z]/i.test(source[j])) j++;
      blank(i, j);
      i = j;
      previous = '/';
      continue;
    }
    if (!/\s/.test(c)) previous = c;
    i++;
  }
  return out.join('');
}

const maskedSource = mask(sessionsSource);

function closingBrace(masked, open) {
  let depth = 0;
  for (let i = open; i < masked.length; i++) {
    if (masked[i] === '{') depth++;
    else if (masked[i] === '}') { depth--; if (!depth) return i; }
  }
  return -1;
}

function functionDefinitions() {
  const found = [];
  const pattern = /\bfunction\s+([A-Za-z_$][\w$]*)\s*\(/g;
  let match;
  while ((match = pattern.exec(maskedSource))) {
    let j = match.index + match[0].length, depth = 1;
    while (j < maskedSource.length && depth > 0) {
      if (maskedSource[j] === '(') depth++;
      else if (maskedSource[j] === ')') depth--;
      j++;
    }
    while (j < maskedSource.length && maskedSource[j] !== '{') j++;
    if (j >= maskedSource.length) continue;
    const end = closingBrace(maskedSource, j);
    if (end < 0) continue;
    found.push({name:match[1], at:match.index, bodyStart:j, bodyEnd:end});
  }
  return found;
}

const definitions = functionDefinitions();
const definitionsOf = name => definitions.filter(definition => definition.name === name);

function body(name) {
  const list = definitionsOf(name);
  assert.equal(list.length, 1,
    'Expected exactly one definition of ' + name + ', found ' + list.length);
  const definition = list[0];
  return {
    masked: maskedSource.slice(definition.bodyStart + 1, definition.bodyEnd),
    text: sessionsSource.slice(definition.bodyStart + 1, definition.bodyEnd),
    start: definition.bodyStart + 1,
    end: definition.bodyEnd,
  };
}

function enclosingDefinition(offset) {
  let best = null;
  for (const definition of definitions)
    if (definition.bodyStart < offset && offset < definition.bodyEnd)
      if (!best || (definition.bodyEnd - definition.bodyStart) < (best.bodyEnd - best.bodyStart))
        best = definition;
  return best;
}

function lineOf(offset) { return sessionsSource.slice(0, offset).split('\n').length; }

function rangeOf(text, masked, openPattern) {
  const match = openPattern.exec(masked);
  if (!match) return null;
  const open = masked.indexOf('{', match.index + match[0].length - 1);
  if (open < 0) return null;
  const close = closingBrace(masked, open);
  if (close < 0) return null;
  return {open, close, text:text.slice(open + 1, close)};
}

// The mechanical rule plan §3 gives the three adapter bodies.
function assertAdapterRule(name, extracted) {
  const where = name + '(' + lineOf(extracted.start) + ')';
  assert.doesNotMatch(extracted.masked, /\bfetch\s*\(|\bpageReader\b|\breader\s*\.\s*\w+\s*\(|\bconversationReader\s*\(|\benvelope\s*\(/,
    where + ' calls no transport or reader');
  assert.doesNotMatch(extracted.masked, /(^|[^.\w$])json\s*\(/,
    where + ' has no transport read of its own');
  assert.doesNotMatch(extracted.masked, /\bsetTimeout\s*\(|\bsetInterval\s*\(/,
    where + ' starts no timer');
  assert.doesNotMatch(extracted.masked, /\bawait\s+(?!model\.)/,
    where + ' awaits only model.* operations');
  for (const match of extracted.masked.matchAll(/\b(?:for|while|do)\b/g)) {
    let at = match.index + match[0].length;
    while (/\s/.test(extracted.masked[at] || '')) at++;
    if (extracted.masked[at] === '(') {
      let depth = 1;
      for (at++; at < extracted.masked.length && depth; at++) {
        if (extracted.masked[at] === '(') depth++;
        else if (extracted.masked[at] === ')') depth--;
      }
    }
    while (/\s/.test(extracted.masked[at] || '')) at++;
    const end = extracted.masked[at] === '{' ? closingBrace(extracted.masked, at) :
      extracted.masked.indexOf(';', at);
    const loop = extracted.masked.slice(match.index, end < 0 ? undefined : end + 1);
    assert.doesNotMatch(loop,
      /\bmodel\.(?:resync|latest|first|readPage|pageEarlier|pageLater)\s*\(/,
      where + ' has no loop that reads');
  }
}

const READ_THROUGH = ['order', 'identities', 'pages', 'pageAt', 'delta', 'next', 'rowsAhead',
  'indexingContinuation', 'epoch', 'loading', 'loadingMode', 'dropped', 'tailEvicted'];
const ASSIGN = '\\s*(?:=(?![=>])|\\+\\+|--|\\*\\*=|>>>=|>>=|<<=|\\+=|-=|\\*=|/=|%=|\\|\\|=|&&=|\\?\\?=|[&|^]=)';

test('U28 P4 C3 replacement names are absent or thin delegates', () => {
  const thin = [
    ['page', /return[^;]*model\.readPage\s*\(/],
    ['reconcile', /return[^;]*model\.reconcile\s*\(/],
    ['loadOlder', /return[^;]*model\.pageEarlier\s*\(/],
    ['loadNewer', /return[^;]*model\.pageLater\s*\(/],
    ['resync', /return\s+model\.resync\s*\(/],
    ['historyRounds', /return\s+roundsOwner\?\.rounds\s*\(/],
  ];
  for (const [name, ownerCall] of thin) {
    const extracted = body(name);
    assertAdapterRule(name, extracted);
    assert.doesNotMatch(extracted.masked, /\bfor\s*\(|\bwhile\s*\(|\bdo\s*\{/,
      name + ' is a thin delegate, with no loop');
    assert.doesNotMatch(extracted.masked,
      /(^|[^=!<>])=(?!=|>)|\+\+|--|(?:\+|-|\*|\/|%|&|\||\^|<|>|\?)=/,
      name + ' assigns no state of its own');
    assert.doesNotMatch(extracted.masked,
      /\bstate\.[\w$]+\.(?:set|add|delete|clear|push|pop|splice|sort|reverse|unshift|shift)\s*\(/,
      name + ' mutates no run, row, cursor, mark or draft collection');
    assert.match(extracted.masked, ownerCall,
      name + ' is a thin delegate to its owner, not a second implementation');
    assert.doesNotMatch(extracted.masked, /localStorage|sessionStorage|pane_draft|pane_originals/,
      name + ' owns no mark or draft store');
    assert.doesNotMatch(extracted.masked,
      new RegExp('\\bstate\\.(?:' + READ_THROUGH.join('|') + ')' + ASSIGN),
      name + ' writes no read-through key of its own');
  }

  const adapters = ['latest', 'toFirst', 'reset'];
  for (const name of adapters) {
    const extracted = body(name);
    assertAdapterRule(name, extracted);
    assert.doesNotMatch(extracted.masked, /localStorage|sessionStorage|pane_draft|pane_originals/,
      name + ' owns no mark or draft store');
    assert.doesNotMatch(extracted.masked,
      new RegExp('\\bstate\\.(?:' + READ_THROUGH.join('|') + ')' + ASSIGN),
      name + ' writes no read-through key of its own');
  }
  // reset's one owner call is model.close; it never opens a run of its own.
  const reset = body('reset');
  assert.equal((reset.masked.match(/\bmodel\.close\s*\(/g) || []).length, 1,
    'reset calls model.close exactly once');
  assert.doesNotMatch(reset.masked, /\bmodel\.open\s*\(|model\.resync\s*\(|model\.readPage\s*\(/,
    'reset is presentation only');

  // The names C3 replaces are absent as definitions, members and properties.
  for (const name of ['placeNew', 'trim', 'olderBySeq', 'fromStart', 'adopt', 'rekey', 'firstCursor']) {
    assert.equal(new RegExp('\\b(?:function|class|const|let|var)\\s+' + name + '\\b').test(maskedSource), false,
      'No second implementation is defined: ' + name);
    assert.equal(new RegExp('(^|[^.\\w$])' + name + '\\s*\\(', 'm').test(maskedSource), false,
      'No retired standalone implementation is called: ' + name);
    assert.equal(new RegExp('\\b(?:state|model|view|selection|reader)\\s*\\.\\s*' + name + '\\b').test(maskedSource), false,
      'No writable owner/member exists for: ' + name);
    assert.equal(new RegExp('\\b' + name + '\\s*:').test(maskedSource), false,
      'No property re-declares: ' + name);
  }
});

test('U28 P4 reset is confined to presentation and Reconnect cannot reload', () => {
  // Executable reset() calls only: declarations and member resets are not call sites.
  const calls = [];
  const pattern = /(^|[^.\w$])reset\s*\(\s*\)/g;
  let match;
  while ((match = pattern.exec(maskedSource))) {
    const at = match.index + match[1].length;
    if (/function\s+$/.test(maskedSource.slice(Math.max(0, at - 40), at))) continue;
    const owner = enclosingDefinition(at);
    calls.push({line:lineOf(at), owner:owner ? owner.name : '(top of createClaudeHistory)'});
  }
  assert.deepEqual(calls.map(call => call.owner), ['presentView'],
    'reset() has one call site, inside presentView: ' + JSON.stringify(calls));

  // Every reload:true inside reconnect is nested in its nothing-loaded branch.
  const reconnect = body('reconnect');
  assert.doesNotMatch(reconnect.masked, /\bpresentView\s*\(/,
    'Reconnect never reaches the presentation adapter directly');
  const reloads = [...reconnect.masked.matchAll(/reload\s*:\s*true/g)]
    .map(match => ({at:match.index, line:lineOf(reconnect.start + match.index)}));
  const guardPattern = /if\s*\(\s*!\s*snapshot\s*\(\s*\)\s*\.\s*binding\s*\|\|\s*!\s*snapshot\s*\(\s*\)\s*\.\s*order\s*\.\s*length\s*\)\s*\{/g;
  const guards = [];
  let guard;
  while ((guard = guardPattern.exec(reconnect.masked))) {
    const open = guard.index + guard[0].length - 1;
    const close = closingBrace(reconnect.masked, open);
    guards.push({open, close, line:lineOf(reconnect.start + guard.index)});
  }
  if (reloads.length) {
    assert.ok(guards.length,
      'Reconnect confines fresh opens to if(!snapshot().binding || !snapshot().order.length){ ... } ' +
      'for a shown conversation with nothing loaded ' +
      '(reload:true at ' + reloads.map(reload => 'line ' + reload.line).join(', ') + ')');
    for (const reload of reloads)
      assert.ok(guards.some(branch => reload.at > branch.open && reload.at < branch.close),
        'reload:true at line ' + reload.line +
        ' sits inside if(!snapshot().binding || !snapshot().order.length){ ... }');
  }
  // The reconnect body may not reach a fresh presentation by any other reload spelling.
  assert.doesNotMatch(reconnect.masked, /\breload\s*:\s*(?:1|!0)\b/,
    'Reconnect uses no other true reload spelling');
});

test('U28 P4 production documents load the shared owners before their callers', () => {
  const scripts = html => [...html.matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)]
    .map(match => match[1].split('/').pop());
  const page = scripts(sessionsHtml), editor = scripts(indexHtml);
  const at = (list, name) => list.indexOf(name);
  const owners = ['conversation-row.js', 'conversation-reader.js', 'conversation.js',
    'conversation-selection.js', 'conversation-rounds.js', 'conversation-presenter.js'];
  assert.ok(at(page, 'sessions.js') >= 0, 'sessions.html loads the desktop shell');
  for (const owner of owners) {
    assert.ok(at(page, owner) >= 0, 'sessions.html loads ' + owner);
    assert.ok(at(page, owner) < at(page, 'sessions.js'),
      owner + ' loads before its caller sessions.js');
    assert.equal(page.filter(name => name === owner).length, 1,
      'sessions.html loads one copy of ' + owner);
  }
  assert.equal(page.filter(name => name === 'sessions.js').length, 1,
    'sessions.html loads one desktop shell');
  assert.ok(at(editor, 'conversation-reader.js') >= 0, 'index.html loads the reader before app.js');
  assert.ok(at(editor, 'conversation-reader.js') < at(editor, 'app.js'),
    'conversation-reader.js loads before app.js');
  assert.equal(editor.filter(name => name === 'conversation-reader.js').length, 1,
    'index.html loads one reader');
  assert.equal(editor.filter(name => name === 'app.js').length, 1,
    'index.html loads one editor');
  assert.equal(editor.filter(name => name === 'sessions.js').length, 0,
    'The editor never loads the sessions shell as a second engine');
});

test('U28 P4 compatibility facades forward to the frame owner', () => {
  // The one factory and the created shell's own member list (the return object after wire()).
  const exported = rangeOf(sessionsSource, maskedSource, /wire\(\);return\s*\{/);
  assert.ok(exported, 'The desktop export seam exists');
  const members = new Set();
  let depth = 0, current = '';
  for (const character of exported.text) {
    if ('[{('.includes(character)) depth++;
    else if (']})'.includes(character)) depth--;
    if (character === ',' && depth === 0) { members.add(current.trim()); current = ''; }
    else current += character;
  }
  members.add(current.trim());
  const named = new Set([...members].map(member => member.split(':')[0].trim()));
  assert.ok(named.has('showTurn') && named.has('openView') && named.has('programPosition') &&
    named.has('viewChanged') && named.has('roundsHost') && named.has('callTurn'),
  'The created shell owns the facade targets');

  const factory = /globalThis\.opcClaudeHistory\s*=\s*Object\.freeze\(\{\s*create\s*:\s*createClaudeHistory\b/;
  assert.match(sessionsSource, factory, 'opcClaudeHistory.create stays the one factory');
  assert.equal(definitionsOf('createClaudeHistory').length, 1, 'One desktop shell factory is defined');
  assert.equal((body('createClaudeHistory').masked.match(/\bcreateConversation\s*\(/g) || []).length, 1,
    'The factory creates the one conversation model');

  const sidebar = rangeOf(sessionsSource, maskedSource, /globalThis\.opcSidebar\s*=\s*Object\.freeze\(\{/);
  assert.ok(sidebar, 'The opcSidebar facade exists');
  const mapping = {
    position:'programPosition', positionWhenReady:'positionWhenReady', reveal:'revealInList',
    selectManager:'selectManagerFamily', compactHeader:'compactHeader', shown:'programsShown',
    running:'runningItems', openRunning:'openRunning', recent:'recentItems',
    runningEntry:'runningEntry', runningAction:'runningAction', runningControls:'runningControls',
    runningSelection:'runningSelection', openReports:'openReports', programShape:'programShape',
  };
  for (const [member, target] of Object.entries(mapping))
    assert.match(sidebar.text, new RegExp('\\b' + member + '\\s*:\\s*history\\.' + target + '\\b'),
      'opcSidebar.' + member + ' forwards to history.' + target);
  assert.match(sidebar.text, /\bmanagerNames\s*:\s*\(\)\s*=>\s*\(history\.state\.managerNames/,
    'opcSidebar.managerNames adapts the frame state');

  assert.match(sessionsSource, /globalThis\.opcShowTurn\s*=\s*turn\s*=>\s*history\.showTurn\(turn\)/,
    'opcShowTurn forwards to the frame owner');
  const currentManager = rangeOf(sessionsSource, maskedSource, /globalThis\.opcCurrentManager\s*=\s*Object\.freeze\(\{/);
  assert.ok(currentManager, 'The opcCurrentManager facade exists');
  assert.match(currentManager.text, /\bread\s*:\s*history\.currentManager\b/);
  assert.match(currentManager.text, /\bopen\s*:\s*history\.openCurrentManager\b/);
  const desktopView = rangeOf(sessionsSource, maskedSource, /globalThis\.opcDesktopView\s*=\s*Object\.freeze\(\{/);
  assert.ok(desktopView, 'The opcDesktopView facade exists');
  assert.match(desktopView.text, /history\.openView\s*\(/);
  assert.match(desktopView.text, /history\.showPane\s*\(/);
  assert.match(desktopView.text, /history\.viewChanged\s*\(\s*\)\s*;\s*history\.starsChanged\s*\(\s*\)\s*;\s*history\.roundsHost\s*\(\s*\)/,
    'opcDesktopView.changed keeps its View, Starred and roundsHost bridge');
  assert.match(desktopView.text, /history\.callTurn\s*\(/);
  assert.match(desktopView.text, /history\.callStar\s*\(/);

  // Every facade reference names a member the created shell actually returns.
  for (const [label, block] of [['opcSidebar', sidebar], ['opcCurrentManager', currentManager],
    ['opcDesktopView', desktopView]]) {
    for (const match of block.text.matchAll(/\bhistory\.([A-Za-z_$][\w$]*)/g))
      assert.ok(named.has(match[1]),
        label + ' forwards to a created-shell member: history.' + match[1]);
  }
});

test('U28 P4 continuation queries read the model snapshot', () => {
  const loop = /for\s*\(\s*const\s+key\s+of\s*\[([^\]]*)\]\s*\)\s*Object\.defineProperty\(state\s*,\s*key\s*,\s*\{\s*get\s*:\s*\(\)\s*=>\s*snapshot\s*\(\s*\)\s*\[\s*key\s*\]\s*\}\s*\)/;
  const match = loop.exec(maskedSource);
  assert.ok(match, 'The compatibility-query loop defines getters onto snapshot()[key]');
  // The quoted key list is blanked in the mask; read the same loop from the real bytes.
  const realLoop = /for\s*\(\s*const\s+key\s+of\s*\[([^\]]*)\]/.exec(sessionsSource.slice(match.index, match.index + 800));
  assert.ok(realLoop, 'The compatibility-query key list is readable');
  const realKeys = [...realLoop[1].matchAll(/'([^']+)'/g)].map(item => item[1]);
  assert.deepEqual(realKeys, READ_THROUGH,
    'The read-through keys are exactly the plan §3 list');
  for (const key of READ_THROUGH)
    assert.doesNotMatch(maskedSource, new RegExp('\\bstate\\.' + key + ASSIGN),
      'No writable cursor or coverage exists for: ' + key);

  const queries = rangeOf(sessionsSource, maskedSource, /Object\.defineProperties\(state\s*,\s*\{/);
  assert.ok(queries, 'The separate query getters are declared together');
  for (const name of ['used', 'readError', 'reading', 'follow', 'followPaused', 'selectionPause']) {
    const getter = new RegExp('\\b' + name + '\\s*:\\s*\\{\\s*get\\s*:\\s*\\(\\)\\s*=>\\s*([^}]*)\\}');
    const found = getter.exec(queries.text);
    assert.ok(found, name + ' is a read-only getter');
    assert.match(found[1], /\bsnapshot\s*\(\s*\)/,
      name + ' observes the model snapshot');
    assert.doesNotMatch(queries.text, new RegExp('\\b' + name + '\\s*:\\s*\\{[^}]*\\bset\\s*:'),
      name + ' has no writable setter');
  }
  for (const name of ['firstCursor', 'olderBySeq', 'fromStart', 'placeNew', 'rekey'])
    assert.equal(new RegExp('\\b' + name + '\\b').test(maskedSource), false,
      'The retired continuation name stays absent: ' + name);
});

test('U28 P4 status and cadence state has only its declared writers', () => {
  const cadence = ['nextPoll', 'failures', 'pollBusy', 'generation', 'blocked', 'blockedReason'];
  const status = ['catchingUp', 'renewalSince', 'resyncWarn', 'rowsUnreadable', 'observationError'];
  const writers = {
    cadence: ['state', 'reset', 'presentView', 'pageStatus', 'pageFailure', 'adoptRenewal', 'poll', 'model.subscribe'],
    status: ['state', 'reset', 'pageStatus', 'pageFailure', 'pageDisclosures', 'adoptRenewal', 'model.subscribe'],
  };
  // The model.subscribe callback is a declared writer of both families.
  const subscribeAt = maskedSource.indexOf('model.subscribe(');
  assert.ok(subscribeAt >= 0, 'The model subscription callback exists');
  const arrow = maskedSource.indexOf('=>', subscribeAt);
  const subscribeOpen = maskedSource.indexOf('{', arrow);
  const subscribeClose = closingBrace(maskedSource, subscribeOpen);
  assert.ok(subscribeOpen > 0 && subscribeClose > subscribeOpen,
    'The subscription callback has an inspectable body');

  const fields = [...cadence, ...status];
  const pattern = new RegExp('(?:\\+\\+|--)?\\s*\\bstate\\.(' + fields.join('|') + ')' + ASSIGN +
    '|(?:\\+\\+|--)\\s*state\\.(' + fields.join('|') + ')\\b', 'g');
  const hits = [];
  let match;
  while ((match = pattern.exec(maskedSource))) {
    hits.push({field:match[1] || match[2], at:match.index, line:lineOf(match.index),
      writer:enclosingDefinition(match.index)?.name || '(top of createClaudeHistory)',
      inSubscribe:match.index > subscribeOpen && match.index < subscribeClose});
  }
  assert.ok(hits.length > 0, 'The shell writes its status and cadence fields');
  for (const hit of hits) {
    const family = cadence.includes(hit.field) ? 'cadence' : 'status';
    const owner = hit.inSubscribe ? 'model.subscribe' : hit.writer;
    assert.ok(writers[family].includes(owner),
      hit.field + ' is written only by its declared ' + family + ' writers (line ' + hit.line + ': ' + owner + ')');
  }
  // Every family member is actually a field of the shell's own state object.
  const initializer = rangeOf(sessionsSource, maskedSource, /const\s+state\s*=\s*\{/);
  assert.ok(initializer, 'The shell state initializer exists');
  for (const field of fields)
    if (field !== 'blockedReason')
      assert.match(initializer.text, new RegExp('\\b' + field + '\\s*:'),
        'The state initializer declares: ' + field);

  // Reconnect writes none of them; the renewal commit clears a refusal through adoptRenewal.
  const reconnect = body('reconnect');
  const written = [...reconnect.masked.matchAll(new RegExp('\\bstate\\.(' + fields.join('|') + ')' + ASSIGN, 'g'))];
  assert.deepEqual(written.map(item => item[1]), [],
    'reconnect writes no status or cadence field of its own');
});
