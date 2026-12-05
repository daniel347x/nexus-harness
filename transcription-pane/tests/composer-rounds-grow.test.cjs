'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {read} = require('./dictation-scopes-fixture.cjs');

// Executes the exact production setRounds / fitRounds / aimRounds / growRounds /
// paintRoundsSheet and rounds-list scroll listener from static/m.js over an inert clock & DOM.
const mSource = read('m.js');
const setRoundsStart = mSource.indexOf('  const roundsOpen=()=>$(\'rounds\')?.hidden === false;');
const setRoundsEnd = mSource.indexOf('  // The ★-only filter', setRoundsStart);
assert.ok(setRoundsStart > 0 && setRoundsEnd > setRoundsStart, 'rounds functions located in static/m.js');
const roundsFns = mSource.slice(setRoundsStart, setRoundsEnd);

const scrollStart = mSource.indexOf("    $('rounds-list').addEventListener('scroll',");
const scrollEnd = mSource.indexOf("    $('first').addEventListener('click',", scrollStart);
assert.ok(scrollStart > 0 && scrollEnd > scrollStart, 'rounds-list scroll listener located in static/m.js');
const scrollWire = mSource.slice(scrollStart, scrollEnd);

function roundsFixture() {
  let now = 1000, seq = 0, timers = [];
  const listeners = {};
  const list = {
    scrollTop: 0, scrollHeight: 163, clientHeight: 163, children: [],
    replaceChildren() { this.children = []; this.scrollTop = 0; },
    querySelector() { return null; },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    fireScroll() { for (const fn of listeners.scroll || []) fn(); },
  };
  let naturalHeight = 293;
  const panel = {
    style: {height: ''},
    getBoundingClientRect() {
      const h = panel.style.height ? parseFloat(panel.style.height) : naturalHeight;
      return {height: h};
    },
  };
  const nodes = {
    rounds: {hidden: true},
    'rounds-panel': panel,
    'rounds-list': list,
    'rounds-empty': {hidden: true},
    'rounds-summary': {dataset: {}, textContent: '', setAttribute() {}, removeAttribute() {}},
    'rounds-seen': {hidden: true, disabled: true},
    'rounds-starred': {hidden: false, setAttribute() {}},
    'rounds-desk': {setAttribute() {}},
    'rounds-noted': {setAttribute() {}},
  };
  let prependHeight = 0;
  const ctx = {
    STILL_MS: 150,
    NO_ROUNDS: {rounds: [], total: 0, first: null},
    state: {
      roundsMoved: -Infinity, roundsTouch: false, roundsGrow: null, roundsAim: false, roundsAimDue: false,
      roundsStarred: true, roundsDesk: false, roundsNoted: false, roundsShown: null, rounds: {rounds: [], total: 0},
      roundsSelfScroll: null,
    },
    performance: {now: () => now},
    setTimeout(fn, ms = 0) { const id = ++seq; timers.push({id, at: now + ms, fn}); return id; },
    clearTimeout(id) { timers = timers.filter(t => t.id !== id); },
    $: id => nodes[id] || null,
    text(node, val) { if (node) node.textContent = val; },
    readingPlace: () => null,
    shown: () => ({reader: {backend: 'claude'}}),
    roundReads: () => null,
    thinkingMemory: () => ({conversation: 'conv-1'}),
    outlineSettled: () => true,
    phoneJumpRound() {},
    phoneRoundWhole() {},
    phoneOutline() {},
    offerLatest() { ctx.paintRoundsSheet(); },
    opcItemStars: {available: true, subscribe: () => () => {}},
    opcSeenLatest: {
      placeOpening(l) { l.scrollTop = l.scrollHeight; },
      listSummary: () => ({text: 'Rounds', label: ''}),
      paintRounds(l) {
        if (prependHeight > 0) {
          l.scrollHeight = 664;
          l.clientHeight = 163;
          l.scrollTop += prependHeight;
          prependHeight = 0;
        }
        return 4;
      },
    },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(roundsFns + '\n' + scrollWire + '\nthis.setRounds = setRounds; this.fitRounds = fitRounds; this.growRounds = growRounds; this.paintRoundsSheet = paintRoundsSheet;', ctx);
  const advance = ms => {
    const end = now + ms;
    for (;;) {
      timers.sort((a, b) => a.at - b.at);
      const t = timers[0];
      if (!t || t.at > end) break;
      timers.shift(); now = t.at; t.fn();
    }
    now = end;
  };
  return {ctx, panel, list, advance, setNatural(h) { naturalHeight = h; }, setPrepend(px) { prependHeight = px; }, setNow(t) { now = t; }};
}

test('reopening the starred sheet after a recent previous-sheet scroll grows immediately when outline rows arrive above', () => {
  const f = roundsFixture();
  // Simulate a scroll event from a recently closed sheet 80 ms earlier (< STILL_MS=150).
  f.ctx.state.roundsMoved = 920;
  f.setNatural(293);
  f.ctx.setRounds(true);
  assert.equal(f.panel.style.height, '293px');

  // Outline rows arrive above: natural height grows to 742px and paintRounds shifts scrollTop by 501px.
  f.setNatural(742);
  f.setPrepend(501);
  f.ctx.paintRoundsSheet();
  // Native browser fires the scroll event for paintRounds's programmatic scrollTop write 16 ms later.
  f.advance(16);
  f.list.fireScroll();
  f.advance(184); // 200 ms total (matches rounds-map.html's existing 200 ms window)

  assert.equal(f.panel.style.height, '742px', 'sheet must grow to fit arriving starred rows within 200 ms');
});

test('growRounds still defers during real user touch or scroll and grows once STILL_MS elapses', () => {
  const f = roundsFixture();
  f.setNatural(293);
  f.ctx.setRounds(true);
  assert.equal(f.panel.style.height, '293px');

  // User actively scrolls the open sheet list.
  f.list.scrollTop = 42;
  f.list.fireScroll();

  // Outline rows arrive while Dan's scroll is still moving.
  f.setNatural(742);
  f.list.scrollHeight = 664;
  f.list.clientHeight = 163;
  f.ctx.growRounds();
  assert.equal(f.panel.style.height, '293px', 'must not grow under an active user scroll');

  f.advance(100);
  assert.equal(f.panel.style.height, '293px', 'still within STILL_MS of user scroll');

  f.advance(60);
  assert.equal(f.panel.style.height, '742px', 'grows cleanly once STILL_MS has elapsed after user scroll');
});
